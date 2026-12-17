"""regression.py — 全量回归：JUnit XML 解析、结果快照读写、执行调度。

## 背景

全量回归此前只能由 implementer agent 在 run 内手工跑（``bin/run_full_suite.py``，
pytest 专用），没有独立车道、没有历史留存、也没有可观测视图。本次新增独立的回归
执行车道（test-regression-execution 能力），与 code-review 范式完全同构：声明式
执行契约（``verify.yaml regression``）→ daemon 主循环消费文件信号 → 后台 worker
执行 → 结果快照落盘。

## 文件与目录

- 快照：``.fenix/regression/last-run.json``（单文件覆盖式快照，gitignored，
  只留最近一次结果；多轮历史为 Non-Goal，见 design D5/D6）。
- 状态：``.fenix/regression/state.json``（``last_run_date``，同自然日防重，
  MUST NOT 复用自省/code-review 的防重状态——独立防重文件避免互相覆盖，即
  code-review 当年踩过的坑）。
- 信号：``.fenix/regression_request.json``（dashboard 原子写 → daemon
  消费，与 code-review 同构）。

## JUnit XML 宽松解析（design R1）

不同框架的 XML 层级/属性命名略有差异（testsuite 嵌套 vs 平铺、
testcase@classname 语义不同）。解析器按宽松策略：递归找所有
testcase，time 缺失记 0，file 从 file/classname 兜底，
failure/error/skipped 子元素判定分类。MUST NOT 假设被测项目用
Python/pytest——命令形态、测试目录、测试数量均由项目声明。

## 主机级锁互斥（design D7）

回归执行起跑前抢占 bin/run_full_suite.py 的同一把主机级 fcntl
文件锁（.fenix/full-suite.lock，等待上限600s）：同一主机同一时间
只允许一套全量测试（CPU/磁盘/端口不互相干扰）。拿不到锁即放弃
本次并记日志（首版不重试，单快照语义下无历史可查——这与 SuiteLock
的保守语义一致）。

## 设计决策注释

JUnit XML 为跨语言事实标准（pytest --junit-xml、jest-junit、
go-junit-report、maven-surefire 均可产出；testcase@time 承载
单个用例耗时）——框架只写一个 JUnit XML 解析器，避免为每种语言
写解析器。单快照 Non-Goal：首版只需「最近一次结果」，历史多轮留
待后续。进程组杀树形态对齐 core/verify_contract.py 的
kill_process_group 调用点与 core/v2_dev_server.py 的 _kill——
start_new_session=True 创建独立会话组，
超时后 killpg 终止整个森林；仅杀直接子进程会让 shell 形态 cmd
派生的测试进程存活，回归名存实亡且产物锁被占。
"""

import errno
import json
import logging
import math
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from core import timelib
from core.platform import api as pal
from core.fs_utils import atomic_write_text, flock_exclusive, flock_release
from core.log_adapter import StdLoggerAdapter
from core.verify_contract import RegressionSpec
from core.git_base_branch import resolve_base_branch

from core.proc_utils import kill_process_group

_logger = logging.getLogger("fenixd.regression")

# 适配器收口到 core.log_adapter.StdLoggerAdapter（code-review item
# 205eef6ee458）：原与 knowledge_backfill 各持一份同名 _StdLoggerAdapter 且
# 签名语义漂移（本处对多余参数告警丢弃、彼处严格两参 TypeError），单点实现
# 由参数选择形态；本车道沿用告警丢弃形态与既有 ``[component] message`` 格式。
_default_logger = StdLoggerAdapter(_logger)

# ── 主机级锁常量（与 bin/run_full_suite.py SuiteLock 同值）──
# .fenix/ 目录随项目、不入 git——多进程间共享的 fcntl 锁路径。
_LOCK_FILE_REL = ".fenix/full-suite.lock"
_LOCK_WAIT_TIMEOUT_SECONDS = 600


# ── JUnit XML 宽松解析（task 2.1 + design R1）─────────────────────────


def _iter_testcases(root: ET.Element):
    """递归遍历所有 testcase 元素（兼容 testsuite 嵌套/平铺两态）。

    JUnit XML 形态差异（R1）：
    - pytest: testsuites > testsuite > testcase
    - jest-junit: testsuites > testsuite > testcase（多层嵌套）
    - maven-surefire: testsuite 平铺，无包裹 testsuites
    宽松递归即可覆盖。
    """
    for tc in root.iter("testcase"):
        yield tc


def _safe_float(val: Optional[str], default: float = 0.0) -> float:
    """安全浮点转换，缺失/非法/非有限值回退 default。"""
    if val is None:
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    # 非有限数值守卫（code-review item d71d2a2b3e9d）：float('nan')/inf
    # 会穿透上面的类型捕获进入 cases/failures 的 time，json.dumps 默认
    # allow_nan=True 把字面 NaN/Infinity 写进 last-run.json（非合法
    # JSON），dashboard 读侧 JSON.parse 整体失败。XML 属性由项目侧半可信
    # 产出，按既有缺失/非法同款口径回退 default。
    if not math.isfinite(f):
        return default
    return f


def _resolve_file(tc: ET.Element) -> str:
    """从 testcase 元素提取文件路径（file 属性优先，classname 兜底）。

    file/classname 语义因框架而异：
    - pytest: file=源文件路径，classname=模块.类
    - jest-junit: 文件路径在 classname
    - go-junit-report: file 属性
    两者取第一个非空值。
    """
    return tc.get("file") or tc.get("classname") or ""


def _resolve_line(tc: ET.Element) -> int:
    """从 testcase 元素提取行号，缺失返回 0。"""
    raw = tc.get("line") or tc.get("lineno")
    if raw is None:
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


# 实体膨胀守卫（code-review item d25b89a98831）：xml.etree.ElementTree 对
# billion laughs / quadratic blowup 实体膨胀攻击无防护（官方文档明示），而
# 本模块在 daemon 进程内同步解析被测项目侧产出的 XML（verify.yaml 与测试
# 命令均由项目侧 author）。defusedxml 本仓库不可用（无依赖声明、无先例），
# 故解析前扫描 prolog：合法 JUnit XML（pytest/jest-junit/surefire/
# go-junit-report 产出）从不携带 DOCTYPE/ENTITY 声明，命中即拒。
_XML_ENTITY_GUARD_CHUNK_BYTES = 65536
# prolog 扫描上限：XML 规范允许 DOCTYPE 之前放任意数量的注释/处理指令，
# 固定只探头部会被超长前置注释把 <!DOCTYPE 推出探测窗口绕过（item
# 0eb4856d3eef），故分块读至根元素起始标记为止；prolog 超上限仍无根元素
# 起始的病态文件直接拒——合法 JUnit XML 的 prolog 只有 XML 声明，远小于
# 该值。上限防的是被超大 prolog 拖着无界读文件。
_XML_ENTITY_GUARD_MAX_PROLOG_BYTES = 1 << 20
# NUL 剥离后再匹配：UTF-16 编码变体（字符间夹 NUL）同样命中。
_XML_ENTITY_GUARD_RE = re.compile(rb"<!DOCTYPE|<!ENTITY", re.IGNORECASE)
# 根元素起始标记：``<`` 后跟名称首字符；``<?``（处理指令）、``<!``（注释/
# DOCTYPE）、``</``（闭合标签）均不属根元素起始。DOCTYPE 按规范必位于
# 根元素之前，扫到根元素即得完整 prolog 扫描窗口。
_XML_ROOT_START_RE = re.compile(rb"<[A-Za-z_:]")
# 平凡大文件守卫（code-review item 2dbc878d98e5）：实体膨胀守卫只拦
# DOCTYPE/ENTITY 形态，普通形态的超大文件同样会经 ET.parse 把整棵树载入
# daemon 进程内存并膨胀单文件覆盖式快照 last-run.json（junit.xml 由项目侧
# 命令产出，verify.yaml 与测试命令均由项目侧 author，属半可信输入）。超限
# 按既有 parse_error fail-closed 契约归一 ValueError 留 reason。合法 JUnit
# XML（pytest/jest-junit/surefire/go-junit-report 产出）远小于该值。
_XML_MAX_FILE_BYTES = 64 * 1024 * 1024
# failures 条数截断上限（同 item 2dbc878d98e5）：百万级 testcase 的全量
# failures 会把快照写入与 dashboard 读侧一并撑爆——与裁决侧对违规清单的
# 截断纪律同风格，截断后在结果 dict 置 failures_truncated 随快照注明。
_XML_FAILURES_MAX = 1000
# cases 条数截断上限（item c5edcc17c298）：约 22 字节的 `<testcase/>` 解析成
# 含 6 键 dict（数百字节），64MB 文件上限挡不住解析后的内存放大——cases 从不
# 截断可把上限内的 JUnit 膨胀为数百 MB 至 GB 常驻，而解析同步跑在同时服务
# dashboard 的 daemon 进程里。与 failures 同款截断：超限停止收集并置
# cases_truncated，total/分类计数改循环内独立累加保持不失真；截断只影响
# cases/long_tests 的明细覆盖面（计数与状态判定不受影响）。
_XML_CASES_MAX = 1000


def _find_prolog_end(data: bytes) -> Optional[int]:
    """在 data 中定位根元素起始标记（即 prolog 结束处），返回其偏移。

    逐个跳过 prolog 构造：<?...?> 处理指令、<!--...--> 注释、
    <!DOCTYPE ...>（内部子集里的 > 会令此处提前收口，只会多扫不会漏扫，
    方向保守安全）。注释/处理指令内容可含伪标签（如注释里的 <root>），
    若按「首个 ``<``+名称字符」直接截断会把扫描窗口收窄到注释内部、漏掉
    其后真正的 DOCTYPE，故必须按构造边界跳过。构造未闭合（数据不足）
    或未见根元素起始返回 None，由调用方续读；无法识别的 ``<`` 保守前移
    一字节继续扫（宁多扫不漏扫）。
    """
    i = 0
    n = len(data)
    while i < n:
        lt = data.find(b"<", i)
        if lt == -1:
            return None
        if _XML_ROOT_START_RE.match(data, lt):
            return lt
        if data.startswith(b"<?", lt):
            end = data.find(b"?>", lt + 2)
            if end == -1:
                return None
            i = end + 2
        elif data.startswith(b"<!--", lt):
            end = data.find(b"-->", lt + 4)
            if end == -1:
                return None
            i = end + 3
        elif data.startswith(b"<!", lt):
            end = data.find(b">", lt + 2)
            if end == -1:
                return None
            i = end + 1
        else:
            i = lt + 1
    return None


def _scan_xml_prolog(path: Path) -> Optional[bytes]:
    """分块读取 XML prolog（至根元素起始标记为止）供实体守卫匹配。

    返回 NUL 剥离后的待匹配字节（UTF-16 变体同此约定，整体剥离后单次
    匹配，跨块边界不漏）；prolog 超过 _XML_ENTITY_GUARD_MAX_PROLOG_BYTES
    仍未见根元素起始标记的病态文件返回 None（调用方拒解析——固定窗口
    之外仍可能藏 DOCTYPE，故 fail-closed）。
    """
    buf = bytearray()
    with path.open("rb") as f:
        while True:
            chunk = f.read(_XML_ENTITY_GUARD_CHUNK_BYTES)
            if not chunk:
                break
            buf += chunk
            data = bytes(buf).replace(b"\x00", b"")
            end = _find_prolog_end(data)
            if end is not None:
                return data[:end]
            if len(buf) >= _XML_ENTITY_GUARD_MAX_PROLOG_BYTES:
                return None
    return bytes(buf).replace(b"\x00", b"")


def parse_junit_xml(path: Union[str, Path]) -> Dict[str, Any]:
    """宽松递归解析 JUnit XML，返回结构化结果 dict。

    返回格式（对齐 design D6）：

    - total / passed / failed / errors / skipped: 计数
    - failures: 失败/错误用例列表（name/file/line/time/kind/message），
      超过 _XML_FAILURES_MAX 条截断并置 failures_truncated（item
      2dbc878d98e5）
    - cases: 用例明细（供 extract_long_tests 消费），超过 _XML_CASES_MAX
      条截断并置 cases_truncated（item c5edcc17c298；计数不受截断影响）

    文件缺失抛出 FileNotFoundError；其余解析期文件异常（XML 存在但
    打开/读取失败等）与格式错误均归一为 ValueError（调用方据此归为
    parse_error）。含 DOCTYPE/ENTITY 声明的 XML 在解析前即拒绝（同样
    归一 ValueError，防实体膨胀，code-review item d25b89a98831）；
    文件大小超过 _XML_MAX_FILE_BYTES 同样解析前拒绝（防平凡大文件
    撑爆内存，code-review item 2dbc878d98e5）。
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"JUnit XML 不存在: {path}")

    # 文件大小守卫（item 2dbc878d98e5，纵深防御）：实体膨胀守卫只拦
    # DOCTYPE/ENTITY 形态，平凡的超大文件不在其覆盖面。超限在解析前即拒
    # （归一 ValueError，调用方走既有 parse_error fail-closed 路径留 reason），
    # FileNotFoundError 保持原契约不归一。
    try:
        xml_size = path.stat().st_size
    except OSError as e:
        raise ValueError(f"JUnit XML 无法读取: {e}") from e
    if xml_size > _XML_MAX_FILE_BYTES:
        _logger.warning(
            f"regression: JUnit XML 超过大小上限"
            f"（{_XML_MAX_FILE_BYTES} 字节，实际 {xml_size}），拒绝解析: {path}"
        )
        raise ValueError(
            f"JUnit XML 大小 {xml_size} 字节超过上限 {_XML_MAX_FILE_BYTES}"
            " 字节，已拒绝解析（防超大产物撑爆 daemon 内存）"
        )

    # 实体膨胀守卫（item d25b89a98831，纵深防御）：分块读至根元素起始
    # 标记为止再整体匹配——DOCTYPE 按规范必位于根元素之前，超长前置
    # 注释/处理指令无法把声明推出扫描窗口（item 0eb4856d3eef）；prolog
    # 超上限仍无根元素起始的病态文件同样拒。命中即拒并留 WARNING。
    # FileNotFoundError 保持原契约不归一。
    try:
        prolog = _scan_xml_prolog(path)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise ValueError(f"JUnit XML 无法读取: {e}") from e
    if prolog is None:
        _logger.warning(
            f"regression: JUnit XML prolog 超限未见根元素，拒绝解析"
            f"（防实体膨胀）: {path}"
        )
        raise ValueError(
            "JUnit XML prolog 超限且未见根元素起始标记，已拒绝解析"
            "（防实体膨胀攻击）"
        )
    if _XML_ENTITY_GUARD_RE.search(prolog):
        _logger.warning(
            "regression: JUnit XML 含 DOCTYPE/ENTITY 声明，拒绝解析"
            f"（防实体膨胀）: {path}"
        )
        raise ValueError(
            "JUnit XML 含 DOCTYPE/ENTITY 声明，已拒绝解析（防实体膨胀攻击）"
        )

    try:
        tree = ET.parse(str(path))
    except ET.ParseError as e:
        raise ValueError(f"JUnit XML 解析失败: {e}") from e
    except FileNotFoundError:
        # 缺失契约保持 FileNotFoundError（测试与调用方分别断言），不归一
        raise
    except OSError as e:
        # code-review item e78e0a401797：文件存在但打开/读取失败（权限、
        # 被测命令写一半的竞态等）同样归一为 ValueError，否则 OSError
        # 炸穿 run_regression 捕获元组，整轮回归蒸发且无 parse_error 留痕
        raise ValueError(f"JUnit XML 无法读取: {e}") from e

    root = tree.getroot()
    failures: List[Dict[str, Any]] = []
    cases: List[Dict[str, Any]] = []
    failures_truncated = False
    cases_truncated = False
    # 计数累加变量（item c5edcc17c298）：与 cases 收集解耦——cases 超限截断
    # 后计数仍按全部 testcase 独立累计不失真。
    total = failed = errors = skipped = 0

    for tc in _iter_testcases(root):
        name = tc.get("name") or tc.get("classname") or "unnamed"
        tc_file = _resolve_file(tc)
        tc_line = _resolve_line(tc)
        tc_time = _safe_float(tc.get("time"))
        tc_classname = tc.get("classname") or ""

        case_info: Dict[str, Any] = {
            "name": name,
            "file": tc_file,
            "line": tc_line,
            "time": tc_time,
            "classname": tc_classname,
        }

        # 分类判定：failure / error / skipped 子元素
        failure_el = tc.find("failure")
        error_el = tc.find("error")
        skipped_el = tc.find("skipped")

        # failure 与 error 两个分类分支除 kind 外完全一致，合并为单循环
        # 避免字段集/截断长度双处维护漂移（item 72536d64a662）。
        # 顺序保持 failure 在前：与旧 elif 链一致，两者并存时只记 failure。
        for el, kind in ((failure_el, "failure"), (error_el, "error")):
            if el is None:
                continue
            # message 属性与 text 兜底统一截断（jest-junit 等会把整段堆栈
            # 塞进 message，超长原文会撑爆单文件覆盖式快照 last-run.json）
            msg = (el.get("message") or (el.text or "").strip())[:500]
            case_info["kind"] = kind
            case_info["message"] = msg
            if len(failures) < _XML_FAILURES_MAX:
                failures.append({
                    "name": name,
                    "file": tc_file,
                    "line": tc_line,
                    "time": tc_time,
                    "kind": kind,
                    "message": msg,
                    # classname（add-codefix-targeted-retry 1.1）：失败用例 nodeid
                    # 重构的映射源——pytest junitxml 不产 file 属性，nodeid 以
                    # classname 主导重构（tests.test_x.TestFoo → tests/test_x.py
                    # ::TestFoo::<name>）。cases 侧本就携带，failures 侧补齐对齐。
                    "classname": tc_classname,
                })
            else:
                # 条数截断（item 2dbc878d98e5）：不再收集 failures，cases/计数
                # 照常累计（total 与 failed/errors 分类数不失真），快照经
                # failures_truncated 注明截断。
                failures_truncated = True
            break
        else:
            if skipped_el is not None:
                case_info["kind"] = "skipped"
            else:
                case_info["kind"] = "passed"

        # 计数独立累加（item c5edcc17c298）：cases 超限截断后 len(cases) 不再
        # 等于用例总数，total 与分类计数在循环内累计、与收集解耦保持不失真。
        total += 1
        if case_info["kind"] == "failure":
            failed += 1
        elif case_info["kind"] == "error":
            errors += 1
        elif case_info["kind"] == "skipped":
            skipped += 1

        if len(cases) < _XML_CASES_MAX:
            cases.append(case_info)
        else:
            # 条数截断（item c5edcc17c298）：与 failures 同款——不再收集
            # cases（内存放大面），计数照常累计，快照经 cases_truncated
            # 注明截断。
            cases_truncated = True

    passed = total - failed - errors - skipped

    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "failures": failures,
        # failures 条数截断标记（item 2dbc878d98e5）：True 时 failures 已按
        # _XML_FAILURES_MAX 截断，调用方透传进结果/快照注明
        "failures_truncated": failures_truncated,
        # cases 条数截断标记（item c5edcc17c298）：True 时 cases 已按
        # _XML_CASES_MAX 截断（计数不失真），调用方透传进结果/快照注明
        "cases_truncated": cases_truncated,
        "cases": cases,
    }


# ── 长耗时用例抽取（task 2.2）─────────────────────────────────────────


def extract_long_tests(
    cases: List[Dict[str, Any]], threshold: float
) -> List[Dict[str, Any]]:
    """从用例列表抽取 time > threshold 的用例（含通过的），返回 long_tests。

    对齐 design D6：long_tests 独立于 failures——一个慢但通过的用例也
    在其中（名称、文件:行、耗时）。

    classname（add-regression-issues-rerun 1.1）：对齐 failures 侧
    add-codefix-targeted-retry 1.1 的补齐做法——cases 侧本就携带，此侧
    原样透传，作为定向子集回归 nodeid 映射源；缺 classname 的存量快照
    读侧宽松（映射判失败回退全量，不影响展示）。
    """
    return [
        {
            "name": c["name"],
            "file": c["file"],
            "line": c["line"],
            "time": c["time"],
            "classname": c.get("classname", ""),
        }
        for c in cases
        if c["time"] > threshold
    ]


# ── 快照读写（task 2.3）────────────────────────────────────────────────


def regression_dir(project_root) -> Path:
    """返回 .fenix/regression/ 目录路径（gitignored 运行时产物）。"""
    return Path(project_root) / ".fenix" / "regression"


def _result_path(project_root) -> Path:
    """last-run.json 路径（单文件覆盖式快照，design D5）。"""
    return regression_dir(project_root) / "last-run.json"


def _atomic_write(path: Path, content: str) -> None:
    """原子写：薄委托 core.fs_utils.atomic_write_text 收口单点
    （code-review item e9311f1be2ee，对齐 escalation/infra_classify 等
    兄弟模块口径，不再手写第二套 mkstemp 实现）。

    mkstemp 唯一临时名 + fsync + os.replace + 权限修复（新文件 0644，
    对非 root 辅助进程/人工其它账号可读，旧实现恒 0600）+ 尽力而为
    目录 fsync 的纪律单点维护于 fs_utils；mkdir 与失败清理临时文件
    由助手内建，调用点行为保持不变。
    """
    atomic_write_text(path, content)


def current_repo_fingerprint(project_root) -> Dict[str, Any] | None:
    """采集当前仓库指纹 ``(branch, merge_base, head_commit)``（3.2）。

    读侧（quality-gates full-suite 门）据此判定框架侧回归产物是否对应当前
    仓库状态：快照指纹与当前指纹**完全一致**才可见；HEAD / merge-base 移动
    即判陈旧。git 子进程采集，任一步失败返回 None（fail-open：调用方照常
    落盘快照、读侧按不可见逐级回落，MUST NOT 抛异常阻断写/读路径）。
    project_root 非 git 仓库 / 裸目录同样 fail-open。

    ``merge_base`` 取 ``git merge-base HEAD <基线>``，基线分支经
    core.git_base_branch.resolve_base_branch 单点解析（origin/HEAD → main →
    master → 回退 main，item 3bc5dc1d3314，不再本地硬编码 "main"——master
    主干仓库 merge-base 不再恒失败退化为空串）；基线不可解析或 merge-base
    失败仍置空串（读写两侧同式采集，比较仍自洽）。
    """
    root = str(project_root)

    def _git(*args: str) -> subprocess.CompletedProcess:
        # errors="replace"（code-review item 330c2eb6fdeb）：text=True 严格解码，
        # git 输出含非 UTF-8 字节（如 locale 不符时的分支名）会抛
        # UnicodeDecodeError 逃出下方兜底、违背本函数 fail-open 契约——有损
        # 替换解码即可（指纹只做等值比较，不消费字节语义）。
        return subprocess.run(
            ["git", "-C", root, *args],
            capture_output=True, text=True, errors="replace", timeout=10,
        )

    try:
        head = _git("rev-parse", "HEAD")
        if head.returncode != 0:
            return None
        branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        # 基线分支经 core.git_base_branch 单点解析（potplayer-base 收口纪律，
        # item 3bc5dc1d3314）：MUST NOT 本地硬编码。解析失败仅回退常量
        # "main"（该模块契约：吞异常、不抛出、恒非空 str），退化路径下
        # merge-base 对不存在的 main 仍失败 → merge_base 置空串，与原
        # 硬编码行为逐字兼容，不引入新崩溃面。timeout=10 与本函数其余
        # git 子进程同预算；探测成功结果由该模块按 project_root 进程内
        # 缓存，读侧 TTL memo 之上不新增每调用的子进程放大。
        base_branch = resolve_base_branch(root, timeout=10)
        merge_base = _git("merge-base", "HEAD", base_branch)
        return {
            "head_commit": head.stdout.strip(),
            "branch": branch.stdout.strip() if branch.returncode == 0 else "",
            "merge_base": merge_base.stdout.strip() if merge_base.returncode == 0 else "",
        }
    except (OSError, subprocess.SubprocessError, ValueError):
        # SubprocessError 覆盖 TimeoutExpired 及其余子进程异常；ValueError 兜
        # 解码残面（与 errors="replace" 双保险）。一律 fail-open 返回 None。
        return None


def write_result(project_root, result: Dict[str, Any]) -> None:
    """原子写入 .fenix/regression/last-run.json（单快照覆盖式）。

    写坏在系统层面不可能出现（atomic_write 同式）。

    add-impl-selfcheck-model-probe 3.2：落盘前 stamp 仓库指纹
    ``repo_fingerprint = {branch, merge_base, head_commit}``，读侧
    quality-gates 据此校验产物新鲜度（指纹陈旧/存量无指纹按不可见）。
    指纹采集失败 fail-open：快照照常落盘，仅缺该字段（读侧按存量快照
    处置）。不改写调用方传入的 dict。
    """
    path = _result_path(project_root)
    stamp = current_repo_fingerprint(project_root)
    if stamp is not None:
        result = {**result, "repo_fingerprint": stamp}
    _atomic_write(path, json.dumps(result, ensure_ascii=False, indent=2))


def read_result(project_root) -> Dict[str, Any]:
    """读取 last-run.json 快照；缺失返回 never_run，损坏/根非对象返回 parse_error。

    对齐 test-regression-execution 读侧契约：快照缺失/损坏不报 500。
    """
    path = _result_path(project_root)
    if not path.is_file():
        return {"status": "never_run"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as e:
        # UnicodeDecodeError（code-review item 2ad57cac768d）属 ValueError 族、
        # 非 OSError 子类：非 UTF-8 快照（外部写手）原本会穿出本函数、违背
        # docstring「损坏返回 parse_error」契约。与 is_regression_running/
        # read_progress 捕 ValueError 的口径对齐，在源头归一损坏降级。
        # RecursionError 并入容错口径（code-review item fe9e1a35c0ee）：
        # 深嵌套损坏快照 json.loads 递归爆栈（RuntimeError 系、非 OSError
        # 子类），不拦会击穿「损坏返回 parse_error」契约（同 signals.py/
        # maintenance_ledger 先例口径）。
        return {"status": "parse_error", "reason": str(e)}
    # code-review item 222752de454d：合法 JSON 但根非对象（null/[]/字符串，
    # 外部写手可产生此形态）原样外溢非 dict 值，防御责任会外溢到每个消费方
    # 各自补 try/isinstance 守卫。与 _read_json_file（item 10dcd2a6d170）的
    # 归一口径对齐，读取侧统一归一为 parse_error；消费方既有守卫保持不作
    # 纵深防御。
    if not isinstance(data, dict):
        return {"status": "parse_error", "reason": "快照根非对象"}
    return data


# ── 状态文件读写（task 2.4）───────────────────────────────────────────


def _state_path(project_root) -> Path:
    """regression state.json 路径（独立于自省/code-review 防重状态）。"""
    return Path(project_root) / ".fenix" / "regression" / "state.json"


def _read_json_file(path: Path) -> Dict[str, Any]:
    """通用 JSON 读取：缺失/损坏/根非对象返回空 dict（非对象记日志）。"""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
        # 同 read_result（code-review item 2ad57cac768d）：补捕非 UTF-8 文件的
        # UnicodeDecodeError，归一为空 dict，不让异常穿破「损坏返回空 dict」
        # 契约（坏档 state.json 曾令 admin_monitor 回归检查点每周期报错）。
        # RecursionError 并入容错口径（code-review item fe9e1a35c0ee）：深嵌套
        # 损坏文件 json.loads 递归爆栈（RuntimeError 系），同口径归一空 dict。
        return {}
    # code-review item 10dcd2a6d170：合法 JSON 但根非对象（[]/字符串/null，
    # 外部写手）没有 .get，消费侧（admin_monitor 同日防重 state.get）会
    # AttributeError 中断回归车道周期检查点；与 marker 读取侧的 isinstance
    # 防御（item 1e2951cac732/63b7d232dd9e）同口径，归一为空 dict。
    if not isinstance(data, dict):
        _logger.warning("regression: %s 为合法 JSON 但根非对象，按空状态处理", path)
        return {}
    return data


def read_state(project_root) -> Dict[str, Any]:
    """读取 .fenix/regression/state.json（last_run_date，同日防重）。"""
    return _read_json_file(_state_path(project_root))


def save_state(project_root, date_str: str) -> None:
    """写入 .fenix/regression/state.json 的 last_run_date。

    独立于自省/code-review 的防重状态文件——同自然日防重，
    复用会被同轮自省检查点写为今天导致本车道永不派发
    （code-review 踩过的坑）。
    """
    path = _state_path(project_root)
    try:
        # 原子写（_atomic_write 自带 mkdir），截断的 state.json 会让
        # _read_json_file 回退 {} 使同自然日防重失效。
        _atomic_write(
            path,
            json.dumps(
                {
                    "last_run_date": date_str,
                    "updated_at": timelib.to_storage(timelib.now_utc()),
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
    except OSError as e:
        _logger.warning("regression: state.json 写入失败: %s", e)


# ── 本日日期字符串（与 code_review/local_today_str 同语义）──────────


def local_today_str() -> str:
    """本地自然日字符串 YYYY-MM-DD（同自然日防重基准）。"""
    return timelib.now_local().date().isoformat()  # SPEC-B 批④收拢


# ── 运行中标记（POST /api/regression/run 的 409 守卫）─────────────


def _running_marker_path(project_root) -> Path:
    """运行中标记文件：.fenix/regression/.running（gitignored 运行时产物）。

    回归可跑 1800s（远超 HTTP 请求生命周期），POST /api/regression/run 的
    「已有回归在跑 → 409」若靠前端本地计时（跨刷新丢失）或 daemon 进程内
    标志（HTTP 线程不可达）都不成立。落盘 marker + 新鲜度判定的形态让任何
    读侧（dashboard HTTP 进程）都能独立判定运行态。
    """
    return regression_dir(project_root) / ".running"


def mark_running(project_root, timeout_seconds: int = 1800) -> None:
    """写运行中标记（started_at + timeout，供新鲜度判定）。"""
    path = _running_marker_path(project_root)
    try:
        # 原子写，截断的 marker 会被 is_regression_running 视为 stale
        # 使 POST 409 守卫误放行第二个并发触发。
        _atomic_write(
            path,
            json.dumps(
                {
                    "started_at": timelib.to_storage(timelib.now_utc()),
                    "timeout_seconds": int(timeout_seconds),
                }
            ),
        )
    except OSError as e:
        _logger.warning("regression: .running marker 写入失败: %s: %s", path, e)


def clear_running(project_root) -> None:
    """清除运行中标记（回归收尾调用；崩溃残留由新鲜度判定兜底）。"""
    try:
        _running_marker_path(project_root).unlink()
    except OSError:
        pass


def _read_running_meta(project_root) -> Optional[Tuple[datetime, int]]:
    """读运行中标记并归一解析（is_regression_running / read_progress 单点共用）。

    两侧此前各自实现「读 marker → json.loads → isinstance dict 守卫 →
    parse_ts → 异常元组归一」的同一套防御口径，靠双侧 except 注释互相
    引用维持同步（code-review item 26ff96843020：漏改一侧会让 409 守卫
    与进度读取对同一 marker 得出不一致判断）。历次修补一并收口至此单点
    演进：1e2951cac732 非 dict 守卫、fe9e1a35c0ee RecursionError、
    f6953bd28581 OverflowError、1871b0d97a49 timeout 上限截断。

    marker 缺失 / 非法 JSON / 非 dict / 不可解析时间戳 / timeout 写坏 /
    读取 IO 异常一律返回 None，由消费方各自决定处置（409 守卫按 stale
    放行；进度读取按空态降级）——本助手只归一「可判读与否」。

    返回 (started_at, timeout_seconds)：started_at 经 timelib.parse_ts
    （naive 无偏移按本地时区解读的唯一策略——add-timelib-consolidation-layer
    3.3 收拢原 astimezone() 的 naive 语义：外部写手多为本地
    now().isoformat()，按 UTC 解释会让东侧时区的陈旧 marker 多锁一个
    时区偏移）；timeout_seconds 已做
    86400s 上限截断（外部写手/写坏的超大值如 10**9 会让新鲜度判定永不
    超窗、409 守卫被长期锁死，硬超时 D8 保证进程不会活过声明窗口，
    超限截断由消费方按各自窗口语义处置）。
    """
    path = _running_marker_path(project_root)
    if not path.is_file():
        return None
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        # 畸形 marker 防御（code-review item 1e2951cac732）：合法 JSON 非对象
        # （null/[]/字符串）没有 .get，AttributeError 不在捕获元组——
        # 非 dict / 不可解析时间戳一律返回 None（原子写截断的 marker 落入
        # 下方 JSONDecodeError 同型归一）。
        if not isinstance(meta, dict):
            return None
        started = timelib.parse_ts(str(meta.get("started_at", "")))
        if started is None:
            return None
        timeout_seconds = min(int(meta.get("timeout_seconds", 1800)), 86400)
    except (
        json.JSONDecodeError, ValueError, TypeError, OSError, RecursionError,
        OverflowError,
    ):
        # RecursionError（code-review item fe9e1a35c0ee）：深嵌套损坏 marker
        # json.loads 递归爆栈（RuntimeError 系）。OverflowError（code-review
        # item f6953bd28581）：极端 naive started_at（外部写手/手工改档）的
        # astimezone 本地折算越界异常（非 ValueError 子类；parse_ts naive
        # 分支已加折算兜底返回 None 根修，此处 defense-in-depth 收口同型
        # 输入）。两者不拦会渗入消费方的 409 守卫或击穿进度读取「读侧
        # MUST NOT 抛异常」契约，统一按 None（不可判读）归一。
        return None
    return started, timeout_seconds


def is_regression_running(project_root) -> bool:
    """判定是否有回归在跑（marker 新鲜度判定）。

    marker 的存活窗口 = timeout_seconds + 30s 宽限：超窗视为崩溃/断电残留
    （回归进程已死但 marker 未清），不阻塞后续触发（防 409 恒真锁死）。
    无法解析的 marker 同样视为 stale（不误判运行中）。
    """
    # marker 读取与畸形防御（非 dict / 不可解析时间戳 / 极端折算越界等，
    # naive 按本地时区解读的 parse_ts 唯一策略、timeout 上限截断）收口
    # _read_running_meta 单点共用；此处只保留窗口判定。None 一律视为
    # stale（不误判运行中），不渗入 HTTP 409 守卫。
    meta_pair = _read_running_meta(project_root)
    if meta_pair is None:
        return False
    started, timeout_seconds = meta_pair
    life = timelib.now_utc() - started
    life_seconds = life.total_seconds()
    # 未来起点容差（code-review item 042c481a0f42）：NTP 校时回拨/外部
    # 写手/手工改档会让 started_at 晚于当前时间，life 为负恒小于窗口、
    # 函数持续返回 True，POST 409 守卫被锁死到系统时钟追上该未来时刻
    # ——与上方 timeout_seconds 超限截断（item 1871b0d97a49）同向输入，
    # 同样与本函数防锁死目标相悖。超出小容差按 stale 处置；容差取 -30s
    # （对齐窗口的宽限量级，容忍亚秒级时钟抖动）。
    if life_seconds < -30:
        return False
    return life_seconds < timeout_seconds + 30


# ── 运行中进度读取（dashboard 进度条数据源）──────────────────────────

# tail 窗口：pytest 进度标记集中在输出尾部（行满换行 + [ NN%]），8KB 足以
# 覆盖最近数百个用例的进度行，无需整文件读。
_PROGRESS_TAIL_BYTES = 8192
# pytest terminal reporter 的进度标记（-q 与默认模式均为 [ NN%] 形态；
# 其他测试框架无此标记 → 自然落入耗时估算/未知口径）
_PROGRESS_MARKER_RE = re.compile(r"\[\s*(\d+)%\]")


def _progress_log_path(project_root, output_rel: str) -> Path:
    """stdout 进度日志路径：``<output>.log``（resolve 后的绝对路径构造）。

    写侧（run_regression）与读侧（read_progress）共用同一构造口
    （code-review item dec73e92402f）：resolve 在拼 ``.log`` 后缀之前执行，
    output_rel 含符号链接目录或 ``..`` 分量（乃至绝对路径整体替换根）时
    两侧仍解析到同一物理路径，避免真实进度静默退化为估算口径。resolve
    幂等且非严格（目标不存在同样可调用），对既有绝对路径零变化。
    """
    return Path(str((Path(project_root) / str(output_rel)).resolve()) + ".log")


def _resolve_output_paths(project_root, output_rel: str) -> Optional[Tuple[Path, Path]]:
    """resolve 回归产物路径并校验包含于 project_root（写读两侧单点收口）。

    code-review item 2a2702ee5ad2：``output`` 一字两用——run_regression 写侧
    （XML 落盘/清理、进度日志 open）与 read_progress 读侧（进度日志 tail），
    且取值与 spec/last-run.json 快照同源、项目侧可篡改，两侧必须同一防御
    口径：绝对路径会整体替换根、``..`` 可越出项目目录，故 resolve 后做
    ``is_relative_to(root_abs)`` 包含校验，任一路径越界返回 None（读侧按
    无真实进度回落，写侧按 skipped 放弃本次回归）。resolve 幂等且非严格
    （目标不存在同样可调用）。
    """
    root_abs = Path(project_root).resolve()
    output_abs = (Path(project_root) / str(output_rel)).resolve()
    log_abs = _progress_log_path(project_root, output_rel)
    if not (output_abs.is_relative_to(root_abs) and log_abs.is_relative_to(root_abs)):
        return None
    return output_abs, log_abs


def read_progress(project_root) -> Dict[str, Any]:
    """读取运行中回归的执行进度（GET /api/regression/result 透出 progress）。

    三级口径（框架无关——模块头 MUST NOT 假设 pytest，只是真实进度源
    恰好是 pytest 终端标记时精度最高）：

    - 真实进度：tail 本次 stdout 日志（``<output>.log``），取最后一个
      pytest 终端进度标记 ``[ NN%]``；
    - 估算进度：无标记（非 pytest / 输出尚未刷新）时用
      已耗时 ÷ 上次快照总耗时 合成近似百分比（estimated=True）；
    - 未知：marker 不可读或无上次耗时 → percent=None，前端渲染
      不确定动画条。

    返回 {elapsed_seconds, percent, estimated, total_estimate,
    last_duration_seconds}。读侧 MUST NOT 抛异常（dashboard data 层不设防
    二次兜底）。
    """
    info: Dict[str, Any] = {
        "elapsed_seconds": None,
        "percent": None,
        "estimated": False,
        "total_estimate": None,
        "last_duration_seconds": None,
    }
    # 新鲜度闸门（code-review item f79722e0dc8f）：本函数只读 marker 取
    # elapsed 并 tail 日志找进度标记，marker 过期（超窗/崩溃残留）或缺失
    # 时若被直接消费（CLI/新路由绕过运行态闸门），会把已结束的回归误渲染
    # 为「运行中 99%」——clear_running 删 marker 后 output 日志仍在盘且尾部
    # 含 [100%]。复用 is_regression_running 同一判定，过期/缺失按未知口径
    # 返回；唯一现存调用侧（dashboard data 层）已先以同款判定闸门，此处
    # 对其零行为变化，仅闭合未来绕闸门的消费方。
    if not is_regression_running(project_root):
        return info
    # marker 已耗时（started_at 起算）；marker 解析与畸形防御（item
    # 63b7d232dd9e 非 dict 守卫、fe9e1a35c0ee RecursionError、f6953bd28581
    # OverflowError 等，口径详见 _read_running_meta）收口单点共用。
    # None（缺失/非法 JSON/非 dict/不可解析时间戳）按空态降级——与原非
    # dict / parse_ts None 的显式 return 同型，且不击穿本函数 docstring
    # 「读侧 MUST NOT 抛异常」契约（dashboard data 层不设防二次兜底；
    # 正常路径已过上方闸门，None 仅 marker 在闸门后 TOCTOU 被删/改坏时
    # 可达，全空态降级比沿用旧 elapsed 继续渲染更保守）。
    meta_pair = _read_running_meta(project_root)
    if meta_pair is None:
        return info
    started = meta_pair[0]
    info["elapsed_seconds"] = round(
        max(
            0.0,
            (timelib.now_utc() - started).total_seconds(),
        ),
        1,
    )
    # 上次快照：分母（total）、估算基准（duration）、stdout 日志路径（output）
    output_rel: Optional[str] = None
    try:
        last = read_result(project_root)
        if isinstance(last, dict) and last.get("status") not in ("never_run", "parse_error"):
            # code-review item 800c5ab1da3c：定向子集（run_scope=issues）结果
            # 同样覆盖写 last-run.json（design D5 单快照），其 total/duration
            # 是子集量级——拿来做全量运行的估算分母会把估算百分比提前冲顶、
            # total_estimate 显示子集量级。run_scope 非 None 时跳过估算回填
            # （估算与真实进度自然回落未知口径）；真实进度 tail 不受影响：
            # output 指向的日志路径各轮共用，当前轮的真实进度标记照常可读。
            if last.get("run_scope") is None:
                info["total_estimate"] = last.get("total")
                info["last_duration_seconds"] = last.get("duration_seconds")
            output_rel = last.get("output")
    except Exception:
        pass
    # 真实进度：tail stdout 日志找最后一个 [ NN%]
    percent_real: Optional[int] = None
    try:
        if output_rel:
            # code-review item cb9951c9fc1b：output 取自 last-run.json 快照
            # （外部可篡改），读取前校验其解析后仍位于 project_root 内——
            # 绝对路径会整体替换根、``..`` 可越出项目目录；不合规按无真实
            # 进度处理（percent_real 保持 None，照常回落估算/未知口径）。
            # item 2a2702ee5ad2：包含校验收口 _resolve_output_paths 单点
            # 助手，与 run_regression 写侧共用同一防御口径。
            resolved = _resolve_output_paths(project_root, output_rel)
            if resolved is not None:
                log_abs = resolved[1]
                if log_abs.is_file():
                    with log_abs.open("rb") as f:
                        f.seek(0, os.SEEK_END)
                        size = f.tell()
                        f.seek(max(0, size - _PROGRESS_TAIL_BYTES))
                        chunk = f.read().decode("utf-8", "replace")
                    marks = _PROGRESS_MARKER_RE.findall(chunk)
                    if marks:
                        percent_real = int(marks[-1])
    except Exception:
        pass
    if percent_real is not None:
        # 运行中恒封顶 99（收尾统计行 [100%] 出现即命令已近结束，但快照
        # 尚未写盘——显示 99% 比假 100% 诚实）
        info["percent"] = min(99, percent_real)
    else:
        last_dur = info.get("last_duration_seconds")
        elapsed = info.get("elapsed_seconds")
        if (
            isinstance(last_dur, (int, float)) and last_dur > 0
            and isinstance(elapsed, (int, float))
        ):
            info["percent"] = min(99, int(elapsed / last_dur * 100))
            info["estimated"] = True
    return info


# ── 主机级全量套件互斥锁（task 2.7 + design D7）─────────────────────


class _SuiteLock:
    """主机级全量套件互斥（.fenix/full-suite.lock fcntl 文件锁）。

    与 bin/run_full_suite.py SuiteLock 同一路径、同一等待上限（600s）。
    拿不到锁即放弃本次并记日志（设计 D7：首版不重试，单快照语义）。
    命令形态无法在锁内执行时（无锁文件权限等）记 WARNING 后继续
    ——与 SuiteLock「等不到也继续执行」同款保守语义。
    """

    def __init__(self, project_root, log_fn=None):
        self._lock_path = Path(project_root) / _LOCK_FILE_REL
        self._log = log_fn or (lambda msg: _logger.warning(msg))
        self._file = None

    def __enter__(self):
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            # [fenix-ignore:017ff9adf2fd] 锁文件仅作 fcntl 锚点、无内容语义，"w" 截断无害；
            # 与 bin/run_full_suite.py SuiteLock（同 "w" 打开同一路径）行为一致，均不写诊断内容
            self._file = self._lock_path.open("w")
        except OSError as e:
            # 锁文件无法创建（权限问题等）——保守继续，不阻断回归。
            # code-review item 138d7e3202e6：旧实现只记 WARNING 即 return、
            # `_acquired` 未置位，acquired=False 使 run_regression 短路成
            # skipped/full_suite_lock_not_acquired——本分支声称容忍的降级
            # 场景被静默丢弃（且无快照落盘）。显式标记 bypassed，调用方
            # 据此继续执行（无串行保证，与类注释的保守语义一致）。
            self._bypassed = True
            self._log(f"regression: 无法创建主机级锁文件（跳过锁，无串行保证）: {e}")
            return self
        # 锁等待计时用单调时钟（code-review item a20ba5748fdf）：对齐姊妹实现
        # verify_contract._PrepareHostLock（item ee14c2595f61 同款收口）——墙上
        # 时钟在 NTP 校时回拨时会拉长/骤缩锁等待窗、误判「锁等待超时」。
        start = time.monotonic()
        acquired = False
        # code-review item 5e3a2fc706bf：open 之后到 __enter__ 返回之间是最长
        # 600s 的等待循环，期间被非 OSError 异常打断（KeyboardInterrupt/
        # SystemExit/MemoryError 等）时 with 语句不会调用 __exit__，self._file
        # 句柄无人释放——反复触发即句柄泄漏。等待路径上 flock 必然尚未持有
        # （flock_exclusive 成功即 break 返回；失败路径均为 OSError 已被内层
        # 捕获），flock_release 未持锁时为无害 no-op，fd 实际由 close 释放；
        # 整理后原样重抛，不改变调用方可见的异常面。
        try:
            while time.monotonic() - start < _LOCK_WAIT_TIMEOUT_SECONDS:
                try:
                    flock_exclusive(self._file.fileno(), nonblocking=True)
                    acquired = True
                    break
                except OSError as e:
                    # code-review item 599356fb5fa1：仅「锁被占」类 errno 值得
                    # 空转重试（EACCES 保守纳入——flock 文档虽只列 EWOULDBLOCK，
                    # 但不确定现网实现差异，宁可多试不误杀）。其余 errno
                    # （ENOLCK、EBADF 等）是持久性基础设施故障，按 2s 间隔
                    # 空转满 600s 只会把故障误报成「锁等待超时」，带偏排障
                    # 方向——记 WARNING 后立即放弃。放弃路径与超时放弃同构
                    # （acquired=False，调用方照旧走 skipped 分支），仅日志与
                    # 时机不同。
                    if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                        self._log(
                            f"regression: 主机级锁不可用（errno={e.errno}: "
                            f"{e.strerror}），放弃本次回归（供复盘）"
                        )
                        self._acquired = False
                        return self
                    time.sleep(2)
            waited = round(time.monotonic() - start, 1)
            if acquired:
                self._log(f"regression: 主机级锁获取成功（wait={waited}s）")
            else:
                self._log(
                    f"regression: 主机级锁等待超时（>{_LOCK_WAIT_TIMEOUT_SECONDS}s），"
                    "放弃本次回归（供复盘）"
                )
                # 标记未拿到锁，调用方据此放弃
                self._acquired = False
                return self
        except BaseException:
            try:
                flock_release(self._file.fileno())
            except OSError:
                pass
            try:
                self._file.close()
            except OSError:
                pass
            raise
        self._acquired = acquired
        return self

    @property
    def acquired(self) -> bool:
        """锁是否成功获取（文件句柄不可用时也返回 False）。

        bypassed（锁文件不可用而按无锁继续）不改变本属性——「拿到锁」与
        「绕过锁」是两个维度，调用方以 ``acquired or bypassed`` 判定可否执行。
        """
        return getattr(self, "_acquired", False)

    @property
    def bypassed(self) -> bool:
        """锁文件不可用而按「无锁继续」降级（区别于等待超时的放弃执行）。"""
        return getattr(self, "_bypassed", False)

    def __exit__(self, *exc):
        try:
            if self._file is not None:
                flock_release(self._file.fileno())
                self._file.close()
        except OSError:
            pass
        self._file = None
        return False


# ── 进程组杀树（task 2.8 + design D8）─────────────────────────────────


def _kill_process_group(proc: subprocess.Popen) -> None:
    """中止整个进程组（start_new_session 创建的独立会话组）。

    进程组清扫纪律（SIGTERM → wait 宽限 → SIGKILL 补刀）收口于
    core/proc_utils.kill_process_group 单点实现（item 21d8a42c21c1 收口、
    item b090579ac5a0 把本车道变体并入单点）：本函数只是调用适配，本车道
    既有的「SIGKILL 前先探活整组、组仍有成员才补刀」口径（item
    72a90eb6cb2e：兜底不以直接子进程超时为前提）经
    ``sigkill_only_if_group_alive=True`` 表达；caller 回传自身标识，保留
    守卫告警的取证锚点。

    仅杀直接子进程会让 shell 形态 cmd 派生的测试进程存活，回归名存实亡
    且产物锁被占——故必须按整组收口。
    """
    kill_process_group(
        proc,
        sigkill_only_if_group_alive=True,
        caller="regression._kill_process_group",
    )
    # 收尸留调用方（单点实现约定的差异化收尾）：SIGKILL 补刀（若发生）后
    # 留收尾窗口；未补刀（组已清空/守卫拒绝）时进程已被单点内 wait 回收，
    # 立即返回。
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


# ── 回归执行（task 2.5 + 2.7 + 2.8）──────────────────────────────────


def _result_frame(
    *,
    status: str = "parse_error",
    # passed/failed 路径无归因主句（原手写 dict 无此键），缺省空串保持
    # 全部落盘快照形状统一（item 8d5cc8d00a93 补修）
    reason: str = "",
    cmd: str,
    output: str,
    started_at: str,
    finished_at: str,
    duration_seconds: float,
    long_test_threshold_seconds: float,
    total: int = 0,
    passed: int = 0,
    failed: int = 0,
    errors: int = 0,
    skipped: int = 0,
    failures: Optional[List[Any]] = None,
    failures_truncated: bool = False,
    cases_truncated: bool = False,
    long_tests: Optional[List[Any]] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """run_regression return 路径的公共字段集单源。

    code-review item 3a14460fa289：launch_error、空结果 fail-closed、
    stale_xml、XML 不可解析四条路径此前各自手写字段近同的 dict（status 恒
    parse_error、计数恒 0、failures/long_tests 恒空），已出现漂移痕迹
    （launch_error/stale 路径无 exit_code 而空结果路径有）。公共字段在此
    统一维护；差异字段经 ``extra`` 表达（launch_error=True、exit_code 等），
    各路径对外字段集不回归。

    code-review item 8d5cc8d00a93：timeout 与 passed/failed 终态路径此前
    也各手写 16 键结果 dict 与本单源平行维护，``failures_truncated`` 键仅
    手写侧携带、frame 侧快照形状按状态分叉。现 status/计数/failures/
    failures_truncated/cases_truncated/long_tests 全部可参数化，
    timeout/passed/failed 一并收编进本单源；``failures_truncated``/
    ``cases_truncated`` 缺省 False，全部落盘快照字段形状一致，后续新增公共
    字段只改此处一处。
    """
    frame: Dict[str, Any] = {
        "status": status,
        "cmd": cmd,
        "output": output,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "total": total, "passed": passed, "failed": failed,
        "errors": errors, "skipped": skipped,
        "failures": failures if failures is not None else [],
        "failures_truncated": failures_truncated,
        # cases 条数截断标记（item c5edcc17c298，随快照注明）
        "cases_truncated": cases_truncated,
        "long_tests": long_tests if long_tests is not None else [],
        "long_test_threshold_seconds": long_test_threshold_seconds,
        "reason": reason,
    }
    frame.update(extra)
    return frame


def run_regression(
    project_root,
    spec: RegressionSpec,
    logger=None,
    lock_root=None,
) -> Dict[str, Any]:
    """执行一次全量回归：加锁 → spawn cmd → 超时中止 → 解析 XML → 写盘。

    对齐 test-regression-execution 执行契约：
    - shell 字符串 / argv 列表两态（VerifyContract.spec.cmd 形态）；
    - 硬超时 spec.timeout_seconds 中止整个进程组（D8）；
    - 非零退出但 XML 可解析时以解析结果为准（XML 有失败/错误 → status:
      failed；XML 全绿仍 status: passed，不因非零退出降级，但结果附
      exit_code 字段并以 WARNING 留痕——非零退出不静默蒸发）；
    - XML 不可解析 → status: parse_error（附非空 reason）；
    - 空结果 fail-closed（evo-add-regression-empty-result-failclosed 1.1；
      code-review item 7ff3e746ecc3 收紧：判据不依赖退出码）：解析
      total=0（usage error exit=4 落 0 例 XML、零收集 exit=5，以及 go test
      无匹配用例退出 0 报 no tests to run、maven-surefire 零测试构建成功等
      「退出码 0 且 0 用例」跨语言形态）→ status: parse_error（附
      exit_code + reason，不判 passed）；
    - 结果新鲜度（同 SPEC 1.2）：拟判 passed 前 junit.xml mtime 早于本次命令
      started_at（或 mtime 不可取得）→ status: parse_error（stale_xml 留痕），
      不采信非本次执行产出的结果；
    - 命令启动失败（Popen OSError，argv 形态可执行文件缺失等）→ status 同为
      parse_error，附 ``launch_error: True`` 结构化判别（「未起跑」≠「跑完产
      不出 XML」，code-review item 1cc2d91268e4）；不新增状态枚举，消费侧对
      parse_error 的保守回落语义不变。
    - 主机级锁互斥（D7）；拿不到锁即放弃并记日志。

    lock_root（add-code-review-auto-fix D10）：主机级锁锚定根。缺省 None
    回落 project_root（既有调用点零迁移）；非 None 时锁文件取
    ``lock_root/.fenix/full-suite.lock`` 而 cwd 与产物仍取 project_root——
    供 worktree 内回归（执行根=worktree）与主树共用同一把锁，串行化
    同一主机的全量测试。

    返回值包含 status（passed/failed/timeout/parse_error）+ 计数 +
    时间 + failures + long_tests（design D6）。
    """
    log = logger or _default_logger
    now_iso = lambda: timelib.to_storage(timelib.now_utc())
    cmd_display = spec.cmd if isinstance(spec.cmd, str) else " ".join(str(s) for s in spec.cmd)
    output_rel = str(spec.output)
    # code-review item 2a2702ee5ad2：output_rel 与 spec/last-run.json 快照
    # 同源、项目侧可篡改，写侧在清理旧产物/落盘进度日志前做与 read_progress
    # 读侧同款的 resolve 后包含校验（单点助手两侧共用，纵深口径一致）——
    # 越出 project_root 的路径不 mkdir/open/unlink，本次回归按 skipped 放弃
    # （与主机级锁未获取同形的返回，不落快照）。
    resolved = _resolve_output_paths(project_root, output_rel)
    if resolved is None:
        log.warning(
            "regression",
            f"回归产物路径越出项目根，放弃本次回归: {output_rel}",
        )
        return {"status": "skipped", "reason": "output_path_outside_project_root"}
    output_abs, log_abs = resolved
    # stdout 进度日志（与 XML 同名 + .log，junit.xml → junit.xml.log）：运行中
    # 由 read_progress tail 提取 pytest 终端进度标记 [ NN%]（junit XML 9.x 是
    # sessionfinish 一次性写盘，运行中不可读，进度只能来自 stdout）。
    # code-review item dec73e92402f：log_abs 经单点助手统一以 resolve 后的
    # 绝对路径拼 .log 后缀（output_rel 含符号链接/.. 分量时写读两侧仍解析到
    # 同一物理路径）。

    # D7: 主机级锁互斥——同一主机只允许一套全量测试（D10：锁根可锚定主树）
    lock = _SuiteLock(
        lock_root if lock_root is not None else project_root,
        log_fn=lambda m: log.info("regression", m),
    )
    with lock:
        if not lock.acquired and not lock.bypassed:
            # 放弃本次（D7：首版不重试，单快照语义下无历史可查）。
            # bypassed（锁文件不可用）不在此列：按「跳过锁，无串行保证」继续
            # 执行（item 138d7e3202e6——旧实现把该降级也短路成 skipped）。
            log.warning("regression", "主机级锁未获取，放弃本次回归")
            return {"status": "skipped", "reason": "full_suite_lock_not_acquired"}
        if lock.bypassed:
            log.warning(
                "regression",
                "主机级锁不可用，按无锁继续执行本次回归（无串行保证）",
            )

        # 清理旧产物（确保解析的是本次执行产出，不是上次残留）
        if output_abs.is_file():
            try:
                output_abs.unlink()
            except OSError:
                pass
        if log_abs.is_file():
            try:
                log_abs.unlink()
            except OSError:
                pass

        started_at = now_iso()
        started_mono = time.monotonic()
        timed_out = False

        # D8: start_new_session=True 创建独立进程组，超时后 killpg
        use_shell = isinstance(spec.cmd, str)
        # stdout 落进度日志；打开失败回退 DEVNULL（进度退化为耗时估算，
        # 执行本身不受影响）。Popen 成功 dup2 到子进程后父进程侧即可关闭。
        # stderr 并入 stdout（code-review item e1f50794bdfd）：旧实现
        # stderr=PIPE 且全程无人排空（等 wait 而非 communicate），杂谈命令
        # 写满约 64KB 内核管道缓冲后阻塞写入直到硬超时——本可完成的 run 被
        # 报成 status: timeout（常伴 XML 缺失）。STDOUT 随 stdout 落同一进度
        # 日志（无管道可填满，诊断信息仍在 .log 里可查）；stdout 回退 DEVNULL
        # 时一并丢弃，不引入新泄漏面。
        try:
            log_abs.parent.mkdir(parents=True, exist_ok=True)
            log_fh = log_abs.open("wb")
        except OSError:
            log_fh = None
        try:
            proc = pal.spawn_detached(
                spec.cmd,
                shell=use_shell,
                cwd=str(project_root),
                stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                new_session=True,
            )
        # ValueError 与 OSError 同捕（code-review item 1e5efe06fb2e，对齐
        # verify_contract c9a11de9d009 同型收口）：cmd 含空字节（YAML 双引号
        # ``\0`` 转义可过 loader _prepare_run_valid 的形态守卫）时 Popen 抛
        # ValueError 而非 OSError，不拦会冲出 run_regression、拿不到
        # launch_error=True 的结构化 parse_error 快照。
        except (OSError, ValueError) as e:
            elapsed = round(time.monotonic() - started_mono, 2)
            return _result_frame(
                cmd=cmd_display,
                output=output_rel,
                started_at=started_at,
                finished_at=now_iso(),
                duration_seconds=elapsed,
                long_test_threshold_seconds=spec.long_test_threshold_seconds,
                reason=f"回归命令启动失败: {e}",
                # 启动失败子语义（code-review item 1cc2d91268e4）：与「跑完产
                # 不出 XML」同归 parse_error（不新增状态枚举，read_progress /
                # 质量门的保守回落语义不变）；本字段供消费侧结构化判别「未起跑」。
                launch_error=True,
            )
        finally:
            if log_fh is not None:
                log_fh.close()

        # 等待完成或超时
        try:
            proc.wait(timeout=spec.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            log.warning(
                "regression",
                f"回归命令超时（>{spec.timeout_seconds}s），中止进程组: {cmd_display}",
            )
            _kill_process_group(proc)

        elapsed = round(time.monotonic() - started_mono, 2)
        finished_at = now_iso()
        returncode = proc.returncode

        # 解析 JUnit XML
        parse_result: Optional[Dict[str, Any]] = None
        parse_error_reason: Optional[str] = None
        if not output_abs.is_file():
            # code-review item 25a2c6b9c43b：超时中止后收尸窗口内 leader 仍未
            # 被 reap 时 returncode 为 None——文案退化为「退出码不可知」，
            # 不落「退出码 None」字样随 timeout/parse_error reason 误导排障。
            exit_code_text = (
                "退出码不可知（进程组被强制中止且未及收尸）"
                if returncode is None
                else f"命令退出码 {returncode}"
            )
            parse_error_reason = (
                f"{exit_code_text}，但 JUnit XML 产物不存在: {output_rel}"
            )
        else:
            try:
                parse_result = parse_junit_xml(output_abs)
            except (ValueError, FileNotFoundError) as e:
                parse_error_reason = str(e)

        # 超时判定优先（design/执行契约：硬超时中止 → 整体 timeout，
        # 即使 XML 未产出/不可解析也不降级为 parse_error——命令根本没跑完，
        # 归因应是「未完成」而非「产不出 XML」；failed/parse_error 同列带
        # reason 供分面展示）
        if timed_out:
            # code-review item 8d5cc8d00a93：终态结果 dict 收编进 _result_frame
            # 公共字段单源（与 parse_error 族同源维护，不再平行手写）
            return _result_frame(
                status="timeout",
                cmd=cmd_display,
                output=output_rel,
                started_at=started_at,
                finished_at=finished_at,
                duration_seconds=elapsed,
                long_test_threshold_seconds=spec.long_test_threshold_seconds,
                # 超时中止后 XML 可能已产出且可解析：计数取解析结果（不可解析
                # 时恒 0），failures/long_tests 同源透传
                total=parse_result["total"] if parse_result else 0,
                passed=parse_result["passed"] if parse_result else 0,
                failed=parse_result["failed"] if parse_result else 0,
                errors=parse_result["errors"] if parse_result else 0,
                skipped=parse_result["skipped"] if parse_result else 0,
                failures=(parse_result or {}).get("failures", []),
                # failures 条数截断标记透传（item 2dbc878d98e5，随快照注明）
                failures_truncated=bool(
                    (parse_result or {}).get("failures_truncated")
                ),
                # cases 条数截断标记透传（item c5edcc17c298，随快照注明）
                cases_truncated=bool(
                    (parse_result or {}).get("cases_truncated")
                ),
                long_tests=(
                    extract_long_tests(
                        (parse_result or {}).get("cases", []),
                        spec.long_test_threshold_seconds,
                    )
                    if parse_result
                    else []
                ),
                # code-review item 384a3007b9ba：归因主句恒为超时（与上方注释
                # 「未完成」口径一致），XML 缺失/不可解析仅作补充附于其后
                reason=(
                    f"回归命令超过硬超时（>{spec.timeout_seconds}s）被中止，本次回归未完成"
                    + (f"；{parse_error_reason}" if parse_error_reason else "")
                ),
            )

        if parse_result is not None:
            cases = parse_result["cases"]
            long_tests = extract_long_tests(cases, spec.long_test_threshold_seconds)

            # 空结果 fail-closed（evo-add-regression-empty-result-failclosed
            # 1.1，主判据；code-review item 7ff3e746ecc3 收紧为不依赖退出码）：
            # total=0 → 命令没真实跑出任何用例，按 parse_error/infra 失败处置，
            # MUST NOT 判 passed——除 pytest usage error exit=4 落 0 例 XML、
            # 零收集 exit=5 等既有形态外，跨语言 runner 还有「退出码 0 且
            # 0 用例」形态（go test 无匹配用例退出 0 报 no tests to run、
            # maven-surefire 零测试构建成功——模块头 MUST NOT 假设被测项目用
            # Python/pytest），旧判据 `returncode != 0 and` 会把这部分伪绿面
            # 放行为 passed。2026-10-24 链 A 批 1 伪绿合回事故（targets 混入
            # .pyc → exit=4 + 可解析 0 例 XML → 旧判定只看解析结果仍 passed）
            # 的在案先例收口。置于状态判定之前：与在案「runner sessionfinish
            # 崩溃」豁免形态（下方）无交集——豁免的前提是 XML 可解析且无失败
            # 且 total>0，与 total=0 天然互斥；skip-all（全部跳过）也不在拦截
            # 面——skipped 用例仍占 testcase、计入 total>0，归既有 passed。
            if parse_result["total"] == 0:
                reason = (
                    f"空结果 fail-closed（empty_result）: JUnit XML 用例总数为 "
                    f"0（回归命令退出码 {returncode}），命令未真实跑出用例"
                    f"——含退出码 0 且 0 用例形态（go test no tests to run、"
                    f"maven-surefire 零测试构建成功等），不采信该结果"
                    f"（按 parse_error 处置）"
                )
                log.warning("regression", f"{reason}: {cmd_display}")
                return _result_frame(
                    cmd=cmd_display,
                    output=output_rel,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_seconds=elapsed,
                    long_test_threshold_seconds=spec.long_test_threshold_seconds,
                    reason=reason,
                    # 退出码结构化留痕（与既有 exit_code 字段同形；收紧判据
                    # 后 0 也会留痕），供消费侧判别「命令没跑成」的具体形态
                    exit_code=returncode,
                )

            # 状态判定：timeout 优先；否则按解析结果（退出码不改判——XML 全绿
            # 仍 passed，非零退出经下方 exit_code 留痕，不静默蒸发）
            if parse_result["failed"] > 0 or parse_result["errors"] > 0:
                status = "failed"
            else:
                # 结果新鲜度（evo-add-regression-empty-result-failclosed 1.2，
                # 叠加维度）：拟判 passed 前校验 junit.xml mtime 不早于本次
                # 命令 started_at——覆盖 spawn 前预清理（上方 unlink）OSError
                # 被吞后遗留旧 XML 被采信的残余洞。started_at 为 now_iso 存储
                # 串，比较前经 timelib.parse_ts 转时间戳；stat 失败（无法确立
                # 新鲜度）同按 fail-closed 处置。
                try:
                    xml_mtime = output_abs.stat().st_mtime
                    # code-review item ac46efd91832：parse_ts 契约是失败返回
                    # None 不抛异常，链式 .timestamp() 会在 None 上抛
                    # AttributeError 且不被下方 except OSError 捕获——与
                    # is_regression_running/read_progress 的同源消费点口径
                    # 对齐：解析失败按 fail-closed 处置（防御纵深，当前
                    # started_at 为自产 ISO 串恒可解析）。
                    parsed_started = timelib.parse_ts(started_at)
                    if parsed_started is None:
                        stale = True
                        stale_reason = (
                            f"陈旧结果 fail-closed（stale_xml）: 本次命令 "
                            f"started_at（{started_at}）时间戳解析失败，"
                            f"无法确立结果新鲜度（按 parse_error 处置）"
                        )
                    else:
                        started_ts = parsed_started.timestamp()
                        # 文件系统时间粒度容差（code-review item 208a541a1fa4）：
                        # started_at 为带微秒小数秒的 ISO 串，而 st_mtime 的
                        # 粒度取决于文件系统（ext4/xfs 纳秒；FAT/部分 NFS/CIFS
                        # 等整秒截断）。整秒粒度上同秒内完成并写出 XML 时
                        # st_mtime 被截到该秒起点，恒小于带小数秒的 started_ts，
                        # 会把真实新鲜的结果误判 stale_xml（fail-closed 错误
                        # 否决合法 run）。容差取 1.0s：恰好覆盖最粗的整秒截断
                        # （截断损失 <1s）并留少量时钟偏移余量，又远小于测试
                        # run 实际时长量级——mtime 仍早于 started_ts-1s 的结果
                        # 不可能出自本次命令，fail-closed 语义保留。
                        stale_reason = (
                            f"陈旧结果 fail-closed（stale_xml）: JUnit XML mtime "
                            f"（{xml_mtime:.3f}）早于本次命令 started_at"
                            f"（{started_ts:.3f}，已扣 1s 文件系统时间粒度容差），"
                            f"不采信非本次执行产出的结果"
                            f"（按 parse_error 处置）"
                        )
                        stale = xml_mtime < started_ts - 1.0
                except OSError as e:
                    stale = True
                    stale_reason = (
                        f"陈旧结果 fail-closed（stale_xml）: JUnit XML mtime "
                        f"不可取得（{e}），无法确立结果新鲜度"
                        f"（按 parse_error 处置）"
                    )
                if stale:
                    log.warning("regression", f"{stale_reason}: {cmd_display}")
                    return _result_frame(
                        cmd=cmd_display,
                        output=output_rel,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_seconds=elapsed,
                        long_test_threshold_seconds=spec.long_test_threshold_seconds,
                        reason=stale_reason,
                        # 退出码结构化留痕（code-review item e707654109a0，
                        # 与空结果 fail-closed 路径同形；进程未及收尸时为
                        # null——reason 文案按既有「退出码不可知」口径），
                        # 供消费侧对全部 parse_error 路径统一按结构化字段
                        # 判别退出码形态
                        exit_code=returncode,
                    )
                status = "passed"
            # code-review item 8d5cc8d00a93：终态结果 dict 收编进 _result_frame
            # 公共字段单源（与 parse_error 族同源维护，不再平行手写）
            result = _result_frame(
                status=status,
                cmd=cmd_display,
                output=output_rel,
                started_at=started_at,
                finished_at=finished_at,
                duration_seconds=elapsed,
                long_test_threshold_seconds=spec.long_test_threshold_seconds,
                total=parse_result["total"],
                passed=parse_result["passed"],
                failed=parse_result["failed"],
                errors=parse_result["errors"],
                skipped=parse_result["skipped"],
                failures=parse_result["failures"],
                # failures 条数截断标记透传（item 2dbc878d98e5，随快照注明）
                failures_truncated=parse_result["failures_truncated"],
                # cases 条数截断标记透传（item c5edcc17c298，随快照注明）
                cases_truncated=parse_result["cases_truncated"],
                long_tests=long_tests,
            )
            # 非零退出但 XML 全绿（如 runner 在 sessionfinish 收尾阶段崩溃、
            # 命令含测试后处理步骤失败）：status 仍按解析结果 passed（不新增
            # 状态枚举，quality_gates 等消费侧的白名单回落语义不变），附
            # exit_code 结构化留痕 + WARNING——退出码异常不因解析全绿被吞掉。
            if status == "passed" and returncode != 0:
                result["exit_code"] = returncode
                log.warning(
                    "regression",
                    f"回归命令非零退出（exit={returncode}）但 JUnit XML 可解析且无失败，"
                    f"按解析结果判 {status}（exit_code 已附入结果/快照留痕）: {cmd_display}",
                )
            return result

        # parse_error 路径：XML 不可解析
        return _result_frame(
            cmd=cmd_display,
            output=output_rel,
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=elapsed,
            long_test_threshold_seconds=spec.long_test_threshold_seconds,
            reason=parse_error_reason or "JUnit XML 不可解析",
            # 退出码结构化留痕（code-review item e707654109a0，与空结果
            # fail-closed 路径同形；进程未及收尸时为 null——XML 缺失子案
            # 的 reason 文案已按「退出码不可知」口径），供消费侧对全部
            # parse_error 路径统一按结构化字段判别退出码形态
            exit_code=returncode,
        )


def run_and_write_regression(
    project_root,
    spec: RegressionSpec,
    logger=None,
    lock_root=None,
    run_scope: Optional[str] = None,
) -> Dict[str, Any]:
    """执行回归并写入快照盘（write_result），返回结果 dict。

    供 maintenance_runs.run_regression / admin_monitor checkpoint 调用。
    起跑前写运行中标记（供 POST /api/regression/run 的 409 守卫与分面
    「运行中」判定），收尾 finally 清除——崩溃残留由新鲜度判定兜底。

    lock_root（add-code-review-auto-fix D10）：透传给 run_regression 的
    主机级锁锚定根（缺省 None 回落 project_root，既有调用点零迁移）。
    worktree 内回归传 ``lock_root=<主树根>`` 使其与主树共用同一把锁。

    run_scope（add-regression-issues-rerun 1.2）：定向子集标记，缺省 None
    （既有调用点零迁移，真全量不落标记）。非 None 时在 write_result 前
    stamp 进结果 dict（单点覆盖全部状态路径——passed/failed/timeout/
    parse_error 同一写盘口）；仅子集改写实际生效时由门面传 ``"issues"``，
    full-suite 质量门据此判子集产物不可见（防白洗通道）。
    """
    log = logger or _default_logger
    # 声明窗口计入锁等待预算（code-review item 652febabc458）：run_regression
    # 在计时命令启动前先在 _SuiteLock.__enter__ 中阻塞多达
    # _LOCK_WAIT_TIMEOUT_SECONDS（600s）——marker 若只声明 spec.timeout_seconds，
    # 锁等待耗尽新鲜度窗口后 is_regression_running 已报 False，POST
    # /api/regression/run 的 409 守卫放行第二个并发触发。声明窗口 =
    # timeout + 锁等待上限（+ 既有 30s 宽限在读取侧）；正常收尾 finally 仍
    # 清 marker，仅崩溃残留的兜底窗口变长，代价可忽略。
    mark_running(project_root, spec.timeout_seconds + _LOCK_WAIT_TIMEOUT_SECONDS)
    try:
        result = run_regression(project_root, spec, logger=log, lock_root=lock_root)
        if result.get("status") != "skipped":
            # run_scope 单点 stamp（add-regression-issues-rerun 1.2）：write_result
            # 之前统一盖章，覆盖 passed/failed/timeout/parse_error 全部落盘路径；
            # write_result 不改写调用方传入的 dict（{**result, ...} 拷贝式）
            if run_scope is not None:
                result = {**result, "run_scope": run_scope}
            try:
                # code-review item c567b861a566：快照写盘失败（磁盘满/权限）
                # 与同函数 mark_running/clear_running 的吞错降级同口径——回归
                # 已实际跑完，OSError 不外溢中断收尾日志/向上传播，WARNING 留痕。
                write_result(project_root, result)
            except OSError as e:
                log.warning(
                    "regression",
                    f"回归快照写入失败（last-run.json 未更新，"
                    f"本轮结果仅本日志可查）: {e}",
                )
            log.info(
                "regression",
                f"回归完成: status={result['status']}, "
                f"total={result.get('total', 0)}, "
                f"duration={result.get('duration_seconds', 0)}s",
            )
        else:
            log.info("regression", f"回归已跳过: {result.get('reason', '')}")
    finally:
        # 清除运行中标记（任务 5.6 判据：分面以快照 started_at 是否推进判定
        # 运行中，POST 409 守卫以 marker 判定；崩溃残留由新鲜度判定兜底）
        clear_running(project_root)
    return result