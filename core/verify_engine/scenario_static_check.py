"""scenario_static_check.py — 场景集静态缺陷扫描器（scenario-static-defect-scan）。

模式表驱动的静态扫描：场景执行前对场景集做机械可查的缺陷模式匹配，
findings 结构化落盘 ``scenario_static_findings.json`` 并注入 judge prompt
定向情报段。**只做情报不拦截执行**——执行证据（report/截图）是 judge 修复
的依据。

fail-open 边界（design D3/D4）：
- 任何异常记 WARNING 并返回空 findings（不抛出、不阻断验证主流程）；
- serving 端口未知（None/空串）时端口比对类模式整体跳过，纯文本模式仍执行。

模式表（design D4）：模块级数据结构（rule_id / 适用 kind / 匹配函数），
新增模式 = 增加表项，不动扫描器主体。初始钉死四条：
  1. ``stale_literal_port``   — cli/api 场景 command/stdin/env/url/headers 字面端口 ≠ serving 端口
  2. ``stale_navigate_port``  — web navigate URL 字面端口 ≠ serving 端口
  3. ``double_han_text_selector`` — 双汉字文本选择器（antd autoInsertSpace
     渲染为「X X」，二字断言文本必失配的历史坑）
  4. ``unmarked_fixture_add_project`` — cli 场景命令内 add_project( 注册
     探针夹具未带 fixture=True（verify-fixture-guard：夹具告警直写
     admin_alerts.json 绕开摄取抑制、直通人工聚合横幅的历史坑）
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlsplit

# 原子写统一出口（fs_ops.atomic_write_text，code-review item 6f2dc3442d85）：
# findings / contract findings 落盘收编共享底座（同目录 mkstemp + fdopen 失败
# 接管 + flush/fsync + os.replace + fsync_dir + 异常清理退痕），补齐原内联
# 副本缺失的 fsync_dir 目录项持久化（掉电后 rename 到位而目录项未持久化的
# 缺口）；临时名前缀传参保持盘上形态不变。fs_ops 仅依赖标准库，同包引用
# 无反向依赖环（同 browser.py 先例）。
from .fs_ops import atomic_write_text
from .path_safety import safe_component
# 词表收敛（code-review 4be8a50276c6）：破坏性端点/位置锚定的权威词表定义在
# scenario_semantics.py（证明器 R1/R3 carve-out 判定面；模块仅依赖 stdlib，
# 只读导入无环）。本模块静态扫描按「导入基座 + 本文件内组合附加分支」消费
# 同一词表，消除两模块同概念词表的复制粘贴漂移（此前静态 R3 漏掉 semantics
# 的按 id resolve/handled 破坏路径、semantics 漏掉 mark_all 与裸 nth= 变体，
# 同一场景可能被静态扫描放行却被证明器判 relax）。同步义务：semantics 侧
# 词表演进时本处组合自动跟随；两侧新增分支须在对侧登记（semantics 侧扩展
# 在 scenario_semantics.py 内做，勿在任一侧复刻词表）。
# 例外（code-review item 924a626d1d4c）：静态 R3 的批量破坏词表有意不导入
# semantics._BATCH_DESTRUCTIVE_RE 整体——其记录级 resolve/handled 分支属
# 知识页红①要求的修复后形态，不属批量破坏（见本文件 _BATCH_DESTRUCTIVE_RE
# 处注释）。
from .scenario_semantics import (
    _POSITIONAL_CLICK_RE as _SEMANTICS_POSITIONAL_CLICK_RE,
    # 采集面单源（code-review item 3235a0e460d8）：步骤文本采集直接复用
    # 证明器的 _step_text，字段名单跟随 semantics 演进，不再手抄内联副本。
    _step_text as _SEMANTICS_STEP_TEXT,
)

logger = logging.getLogger("fenixd.verify_engine.scenario_static_check")

# ── 端口相关确定性模式（D4：纯正则）─────────────────────────────
# URL 形 ``http://127.0.0.1:57905/...`` 与裸 host:port 形（seed stdin 代码
# 内部经变量拼接的 URL 往往不带 scheme）；``--port/-p`` 命令行标志位；
# 端口变量绑定字面量（本次事故根因形态：``os.environ.get(
# 'FENIX_VERIFY_PORT', '57905')`` 兜底），以 PORT 标记 + 邻近数字字面量捕捉。
_URL_PORT_RE = re.compile(r"(?:https?://[^/\s\"]*:)(\d{2,5})")
# 标识符分支左边界 (?<![\w\"]) 比照 _PORT_VAR_RE 收窄手法：排除 stdin/env/
# headers 值里 JSON 字面量键值形态（{"timeout":30000}）——键名紧邻引号/词字
# 符，冒号后数字是业务值而非端口，误提取会注入失实 stale_literal_port 情报；
# IP/localhost 分支不加边界（引号包裹的裸 IP:port 是合法命令行形态）
_HOST_PORT_RE = re.compile(
    r"(?:\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}|localhost|(?<![\w\"])[a-zA-Z][a-zA-Z0-9\-]*):(\d{2,5})"
)
_FLAG_PORT_RE = re.compile(r"(?:--port|-p|--port=|-p=)(?:\s|=)?(\d{2,5})")
# 左边界用 (?<![A-Za-z]) 而非 \b：事故根因形态 FENIX_VERIFY_PORT 中 PORT
# 紧邻下划线（下划线属词字符，\b 不成立）会被 \b 整体漏报；此处只需排除
# REPORT/SUPPORT 等字母复合词的 PORT 子串被误提取成字面端口
_PORT_VAR_RE = re.compile(
    r"(?<![A-Za-z])PORT[^\w]*(?:[\"']?\s*,\s*[\"']?|[\"']?)[^\w]{0,6}(\d{2,5})"
)
_PORT_PATTERNS = (_URL_PORT_RE, _HOST_PORT_RE, _FLAG_PORT_RE, _PORT_VAR_RE)

# ── 双汉字文本选择器模式（antd autoInsertSpace：二字按钮渲染为「X X」）──
# 覆盖 ``:has-text("确定")`` / ``text=确定`` / 引号裸文本选择器；统一从
# 引号字面量与 ``text=`` 取值中提取候选文本再判汉字数。
_TEXT_LITERAL_RES = (
    re.compile(r':has-text\(\s*["\']([^"\']+)["\']\s*\)'),
    re.compile(r"(?:^|[\s\.]):?text[:=]\(?[\"']?([^\"'\s,)】]+)"),
    re.compile(r'["\']([^"\']{1,32})["\']'),
)

_HAN_CHAR_RE = re.compile(r"[一-鿿]")


@dataclass
class StaticFinding:
    """单条静态缺陷扫描结果。"""

    scenario_id: str
    rule_id: str
    location: str  # 如 "steps[0].command" / "assertions[1].selector"
    message: str
    # 严重度（add-arbiter-blacklist-disposition 3.1 起 R1–R5 规则族携带；
    # 既有 4 规则缺省空串——缺省口径与旧 findings 档零差异）
    severity: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _matching_ports(text: str) -> list[str]:
    """提取文本中的字面端口号（去重、保持出现序）。

    只收确定性规则（design D4 Risk：初始模式只收确定性规则、防误报磨掉
    judge 信任）：端口值须落在高端口区间 1024–65535——serving 实例端口来自
    find_free_port（临时端口，恒 >1024），事故端口（57905/39781）亦在此区间；
    时间戳形态 ``T08:00:00``/``00`` 等低值（<1024）天然排除，不误报。
    """
    out: list[str] = []
    seen: set[str] = set()
    for pat in _PORT_PATTERNS:
        for m in pat.finditer(text):
            port = m.group(1)
            if not port.isdigit():
                continue
            pv = int(port)
            if pv < 1024 or pv > 65535:
                continue  # 特权端口/时间戳形态（:00/:08/:30）非 serving 端口
            if port not in seen:
                seen.add(port)
                out.append(port)
    return out


def _extract_han_literals(text: str) -> list[str]:
    """提取文本中候选文本字面量（:has-text("X") / text=X / 引号裸文本）。

    原始字段值本身也作为候选（断言 ``expected`` 直接承载裸文本、无引号包裹时
    须以字段值整体判双汉字风险）；去重、保持出现序。
    """
    lits: list[str] = []
    seen: set[str] = set()
    for pat in _TEXT_LITERAL_RES:
        for m in pat.finditer(text):
            lit = m.group(1)
            if lit not in seen:
                seen.add(lit)
                lits.append(lit)
    # 断言 expected/label 等可能为裸文本（无引号/选择器语法），
    # 以字段值本身作为候选字面量（:has-text("X") 中 X 有引号包裹、
    # 裸文本没有——前者已由上方正则捕获，后者此处补入）
    if text not in seen and len(text.strip()) <= 32:
        seen.add(text)
        lits.append(text)
    return lits


def _is_exact_2_han(text: str) -> bool:
    """判断文本是否恰好由 2 个汉字组成（无空格/ASCII/标点）。

    antd autoInsertSpace 仅对恰含 2 个汉字且无其他字符的按钮文本触发渲染
    空格（「确定」→「确 定」）；含非汉字（如"归档 SPEC"）或已含空格
    （如"保 存"——已应用 workaround）的文本不受影响。
    """
    stripped = text.strip()
    if not stripped or len(stripped) != 2:
        return False
    return len(_HAN_CHAR_RE.findall(stripped)) == 2


def _flagged_2han_literals(text: str) -> list[str]:
    """从选择器文本中提取全部触发双汉字风险的文本字面量（去重、保序）。"""
    out: list[str] = []
    seen: set[str] = set()
    for lit in _extract_han_literals(text):
        if _is_exact_2_han(lit) and lit not in seen:
            seen.add(lit)
            out.append(lit)
    return out


def _rule_stale_literal_port(scenario: dict, serving_port: str | None) -> list[StaticFinding]:
    """① cli/api 场景 command/stdin/env/url/headers 字面端口 ≠ serving 端口。

    本次事故根因：跨轮 replan 原样写回已裁决场景，seed stdin 内嵌上一轮
    serving 字面端口 → 新一轮端口不同 → 夹具未建成 → 下游连锁失败。cli 场景扫
    ``command``（str=shell / list=argv，list 逐项拼接后扫）/``stdin``/``env``
    值（k=v 形态扫），api 场景扫 ``http_request``/``sse_connect`` 步骤 url 与
    ``headers`` 值。serving 端口未知时不触发（上层已按表项 need_port 跳过）。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    kind = scenario.get("kind")
    steps: list = scenario.get("steps") or []
    if kind == "cli":
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            # command 支持 str（shell）/list（argv 直接执行）双形态：list 逐项
            # 拼接后扫描，argv 项内嵌字面端口不漏报；env 值（支持 {env:VAR}
            # 插值）写死端口同属跨轮残留，按 k=v 形态纳入扫描（0d1488ebcfe7）
            texts: list[tuple[str, str]] = []
            for field in ("command", "stdin"):
                text = step.get(field)
                if isinstance(text, (list, tuple)):
                    text = " ".join(str(item) for item in text)
                if isinstance(text, str) and text:
                    texts.append((field, text))
            env = step.get("env")
            if isinstance(env, dict):
                texts.extend((f"env.{k}", f"{k}={v}") for k, v in env.items())
            for field, text in texts:
                for port in _matching_ports(text):
                    if serving_port and port == str(serving_port):
                        continue
                    findings.append(
                        StaticFinding(
                            scenario_id=sid,
                            rule_id="stale_literal_port",
                            location=f"steps[{i}].{field}",
                            message=(
                                f"场景 {field} 内嵌字面端口 {port} ≠ 本轮 serving 端口 "
                                f"{serving_port or '未知'}（跨轮端口残留）。cli 步骤应以 "
                                f"FENIX_VERIFY_PORT/FENIX_VERIFY_BASE_URL 环境变量取本轮"
                                f"端口，勿硬编码字面端口——否则夹具/seed 实际未往本轮实例建。"
                            ),
                        )
                    )
    # [fenix-ignore:60bffa136875] 模式表按已复盘事故形态钉死（D4：只收确定性规则、防误报磨掉 judge 信任），api body / web seed 载体未见事故证据，扩展扫描属投机扩大误报面，留待复盘确证后再扩
    elif kind == "api":
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            if step.get("action") not in ("http_request", "sse_connect"):
                continue
            # url 之外，headers 值（支持 {env:VAR} 插值）写死端口同属跨轮
            # 残留，按 k=v 形态纳入扫描（0d1488ebcfe7）
            texts: list[tuple[str, str]] = []
            if isinstance(step.get("url"), str) and step.get("url"):
                texts.append(("url", step["url"]))
            headers = step.get("headers")
            if isinstance(headers, dict):
                texts.extend((f"headers.{k}", f"{k}={v}") for k, v in headers.items())
            for field, text in texts:
                for port in _matching_ports(text):
                    if serving_port and port == str(serving_port):
                        continue
                    findings.append(
                        StaticFinding(
                            scenario_id=sid,
                            rule_id="stale_literal_port",
                            location=f"steps[{i}].{field}",
                            message=(
                                f"api 步骤 {field} 字面端口 {port} ≠ 本轮 serving 端口 "
                                f"{serving_port or '未知'}（跨轮端口残留）。api 场景应打"
                                f"本轮实例地址（FENIX_VERIFY_PORT），勿硬编码字面端口。"
                            ),
                        )
                    )
    return findings


def _rule_stale_navigate_port(scenario: dict, serving_port: str | None) -> list[StaticFinding]:
    """② web navigate URL 字面端口 ≠ serving 端口（误导性情报级）。

    web_runner 执行时以契约 base_url 为准，navigate 字面端口仅作回退考古——
    属误导性情报而非硬缺陷，但会干扰调试取证与外部读者判断真实地址。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    steps: list = scenario.get("steps") or []
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        if step.get("action") != "navigate":
            continue
        url_field = (
            "value" if step.get("value")
            else "url" if step.get("url")
            else "target"
        )
        url = step.get(url_field) or ""
        if not isinstance(url, str) or not url:
            continue
        for port in _matching_ports(url):
            if serving_port and port == str(serving_port):
                continue
            findings.append(
                StaticFinding(
                    scenario_id=sid,
                    rule_id="stale_navigate_port",
                    location=f"steps[{i}].{url_field}",
                    message=(
                        f"navigate URL 字面端口 {port} ≠ 本轮 serving 端口 "
                        f"{serving_port or '未知'}。web 执行以契约 base_url 为准、"
                        f"字面端口仅回退考古——误导性情报，建议按本轮端口改写以利取证。"
                    ),
                )
            )
    return findings


# value 不以选择器语义消费的步骤动作：其 value 分别为输入文本/按键名（type）、
# localStorage 原始 JSON（seed）、像素位移（scroll）、option value（select）、
# JSON 响应体（mock_api）——均为业务数据、不参与 autoInsertSpace 渲染，二字中文
# 是正常输入而非文本选择器，不做 2 汉字文本选择器扫描（code-review 8661824c890e）。
_VALUE_NON_SELECTOR_ACTIONS = frozenset({"type", "seed", "scroll", "select", "mock_api"})

# target 不以选择器语义消费的动作子集：seed 的 target 为 localStorage 键名、
# mock_api 的 target 为 URL glob（browser.py/scenarios.py ACTIONS_REQUIRING_TARGET
# 注释同此语义）——同为业务数据、不参与 autoInsertSpace 渲染，与 value 侧同一
# 理由豁免 2 汉字文本选择器扫描（code-review d50dd968a385）。
_TARGET_NON_SELECTOR_ACTIONS = frozenset({"seed", "mock_api"})


def _rule_double_han_text_selector(scenario: dict, serving_port: str | None) -> list[StaticFinding]:
    """③ 双汉字文本选择器（antd autoInsertSpace：二字按钮渲染为「X X」）。

    扫描 web 场景断言 selector/text/expected 与步骤 target/value 中候选
    文本字面量，恰含 2 个汉字时报告——antd Button 对恰 2 汉字文本自动插入
    空格（「确定」→「确 定」），目标为按钮类元素时按原文匹配/断言将失配
    （历史 touch-expand/antd 系列事故积累）。autoInsertSpace 仅作用于按钮
    渲染文本：属性值（attribute_match 的 expected）、普通容器文本、属性
    选择器引号片段均不受空格插入影响，故 message 采用条件式表述、不断言
    必失配（code-review 8258f4e2035e）。1/3 汉字不报（autoInsertSpace 仅
    二字触发）。步骤 value 仅在选择器语义的动作上扫描，type/seed 等业务
    数据跳过（见 _VALUE_NON_SELECTOR_ACTIONS）。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    if scenario.get("kind") != "web":
        return findings
    assertions: list = scenario.get("assertions") or []
    for i, asc in enumerate(assertions):
        if not isinstance(asc, dict):
            continue
        for field in ("selector", "text", "expected"):
            text = asc.get(field)
            if not isinstance(text, str) or not text:
                continue
            for lit in _flagged_2han_literals(text):
                findings.append(
                    StaticFinding(
                        scenario_id=sid,
                        rule_id="double_han_text_selector",
                        location=f"assertions[{i}].{field}",
                        message=(
                            f"断言 {field} 含恰 2 汉字文本 `{lit}`——若匹配目标为 "
                            f"antd Button 类按钮，autoInsertSpace 会把二字文本渲染为"
                            f"「X X」（如「确定」→「确 定」），按原文匹配将失配"
                            f"（属性值/普通容器文本不受空格插入影响，请按目标元素"
                            f"类型判断）。建议改用 data-testid 或含非汉字/更长文本"
                            f"的选择器。"
                        ),
                    )
                )
    for i, step in enumerate(scenario.get("steps") or []):
        if not isinstance(step, dict):
            continue
        action = str(step.get("action") or "")
        for field in ("target", "value"):
            # type（输入文本/按键名）、seed（localStorage 数据）等动作的
            # value 不参与 autoInsertSpace 渲染，二字中文（如输入「确认」）
            # 是正常业务数据，按文本选择器扫描会产出「点击/断言必失配」的
            # 失实情报并误导 judge 归因（code-review 8661824c890e）；seed/
            # mock_api 的 target（localStorage 键名/URL glob）同理豁免
            # （见 _TARGET_NON_SELECTOR_ACTIONS）。
            if (field == "value" and action in _VALUE_NON_SELECTOR_ACTIONS) or (
                field == "target" and action in _TARGET_NON_SELECTOR_ACTIONS
            ):
                continue
            text = step.get(field)
            if not isinstance(text, str) or not text:
                continue
            for lit in _flagged_2han_literals(text):
                findings.append(
                    StaticFinding(
                        scenario_id=sid,
                        rule_id="double_han_text_selector",
                        location=f"steps[{i}].{field}",
                        message=(
                            f"步骤 {field} 含恰 2 汉字文本 `{lit}`——若匹配目标为 "
                            f"antd Button 类按钮，autoInsertSpace 会把二字文本渲染为"
                            f"「X X」（如「确定」→「确 定」），按原文点击/断言将失配"
                            f"（属性值/普通容器文本不受空格插入影响，请按目标元素"
                            f"类型判断）。建议改用 data-testid 或含非汉字/更长文本"
                            f"的选择器。"
                        ),
                    )
                )
    return findings


# ── 场景夹具注册未打标模式（verify-fixture-guard）──────────────────
# 场景命令内 add_project( 调用：Registry.add_project / reg.add_project 等
# 接收者形态均命中（左边界 (?<!\w) 只排除 _add_project 复合词，点号后仍
# 匹配）；打标判定只认关键字实参 ``fixture=True`` 字面形态——变量传参等
# 非字面写法按设计接受漏报（情报定位非硬闸，漏报成本低于误报）。
_ADD_PROJECT_CALL_RE = re.compile(r"(?<!\w)add_project\s*\(")
_FIXTURE_TRUE_RE = re.compile(r"fixture\s*=\s*True\b")


def _unmarked_add_project_snippets(text: str) -> list[str]:
    """提取文本中实参未含 fixture=True 的 add_project( 调用片段（保序去重）。

    括号配平提取实参跨度（嵌套括号安全；引号字面量区间含反斜杠转义
    整体跳过——实参字符串内的括号字符不参与配平，避免 name="x(y)" 形态
    提前截断实参跨度漏检 fixture=True）；命令截断等未闭合形态取剩余
    文本判。实参含 fixture=True 即视为已打标——显式 fixture=False 与缺省
    不传均未打标（本次两起事故根因形态）。
    """
    out: list[str] = []
    seen: set[str] = set()
    for m in _ADD_PROJECT_CALL_RE.finditer(text):
        start = m.end()  # 左括号之后
        depth = 1
        i = start
        n = len(text)
        quote = ""  # 非 "" 表示处于字符串字面量内（该区间括号不参与配平）
        while i < n and depth:
            ch = text[i]
            if quote:
                if ch == "\\":  # 转义连同被转义字符一并跳过（含 \" 与 \\）
                    i += 2
                    continue
                if ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        # depth 归零时 i 已越过右括号一位；未闭合时 i == n（截断形态）
        args = text[start : i - 1] if depth == 0 else text[start:i]
        if _FIXTURE_TRUE_RE.search(args):
            continue
        snippet = text[m.start() : i].strip()
        if snippet not in seen:
            seen.add(snippet)
            out.append(snippet)
    return out


def _rule_unmarked_fixture_add_project(
    scenario: dict, serving_port: str | None
) -> list[StaticFinding]:
    """④ cli 场景命令内 add_project( 注册探针夹具未带 fixture=True（情报级）。

    verify-fixture-guard 事故根因：验证场景在场景命令内自注册探针夹具
    （/tmp 扫描根外临时路径）时未打 fixture=True——夹具 seed/对照告警
    （severity 可为 critical）直写项目 admin_alerts.json 完全绕开摄取抑制
    （alert-noise-governance 5.1 只覆盖 AdminMonitor 捞取路径），缺省聚合
    分支 fixture 过滤是唯一降噪面，未打标即直通人工告警聚合横幅
    （selfheal-scratch-verify / arch-scratch-verify 两度实证）。只情报不拦截：
    不改 Registry.add_project 缺省值（ADR-163 Decision 禁按路径/名字推导
    夹具身份），避免误伤合法的真实项目注册。cli 场景扫 command（str/list
    双形态拼接后扫，同 stale_literal_port）与 stdin；与端口无关
    （need_port=False），serving 端口未知时仍执行。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    for i, step in enumerate(scenario.get("steps") or []):
        if not isinstance(step, dict):
            continue
        for field in ("command", "stdin"):
            text = step.get(field)
            if isinstance(text, (list, tuple)):
                text = " ".join(str(item) for item in text)
            if not isinstance(text, str) or not text:
                continue
            for snippet in _unmarked_add_project_snippets(text):
                shown = snippet if len(snippet) <= 120 else snippet[:117] + "..."
                findings.append(
                    StaticFinding(
                        scenario_id=sid,
                        rule_id="unmarked_fixture_add_project",
                        location=f"steps[{i}].{field}",
                        message=(
                            f"场景 {field} 内 add_project( 注册探针夹具未带 "
                            f"fixture=True：`{shown}`。验证场景自注册的探针夹具"
                            f"MUST fixture=True（ADR-163）——夹具 seed/对照告警直写 "
                            f"admin_alerts.json 绕开摄取抑制，未打标会直通人工告警"
                            f"聚合横幅污染甄别面；打标对场景断言零影响、点名查询"
                            f"零改动，请补 fixture=True。"
                        ),
                    )
                )
    return findings


# ── R1–R5 场景红线规则族（add-arbiter-blacklist-disposition 3.1）────────
# 依据：scenario-env-coupling.md 四条红线（共享账本改状态三重作用域、全局
# 聚合量只断言形态、组件按钮文本容器作用域断言、断言只依赖语义形态）的
# 静态可判定子集。只情报不拦截（fail-open 情报语义不变），供 judge 修复
# 定向与 arbiter 回扫入口消费。
#
# 词表与谓词素材：

# 位置锚定形态（R1）：`:nth-` / `>> nth=` / `.first` / `.last` / 第N行——
# 位置点击的语义是「点击当前最新一条记录」，外部真实记录插入即错位。
# 基座 = semantics._POSITIONAL_CLICK_RE（证明器同概念权威词表：:nth- / >>
# / .first / .last / first|last 词 / row=N / 第N行）；本文件附加分支仅
# `nth\s*=\s*\d`（裸 nth= 数字变体，semantics 词表未覆盖）。
_POSITIONAL_ANCHOR_RE = re.compile(
    _SEMANTICS_POSITIONAL_CLICK_RE.pattern + r"|nth\s*=\s*\d",
    re.IGNORECASE,
)

# 状态写端点词族（R1/R2/R3 共用）：告警/裁决/批量清理端点形态。
# 词边界形态（\balerts?\b）——集合根守卫（/api/alerts 无尾斜杠）是事故
# 过宽守卫的典型形态，必须命中。
_STATE_WRITE_HINT_RE = re.compile(
    r"\balerts?\b|adjudication|\bchoices?\b|\bhandled\b|\bresolve\b|"
    r"mark[_-]?all[_-]?handled|alerts?/clear",
    re.IGNORECASE,
)

# 批量破坏端点形态（R3，critical）：全量清空确认——禁止机器人执行，
# 只开确认弹窗断言确认键机械形态（danger 样式/trial 探测）。
# 有意不导入 semantics._BATCH_DESTRUCTIVE_RE 整体（code-review item
# 924a626d1d4c）：其第三分支 `alerts?/<seg>/(?:resolve|handled)` 是记录级
# 改状态形态——种子行作用域 + `/api/alerts/<seed-id>/handled` 守卫正是
# scenario-env-coupling.md 红①要求的修复后形态（R1/R2 的修复方向同为
# 「收紧到记录级路径」），纳入 R3 会把正确修复误报成 critical 批量破坏。
# 此处仅取真正的批量分支（mark[_-]?all[_-]?handled / alerts?/clear）+
# 本文件附加分支 `mark[_-]all`（无 handled 后缀的全量清空变体）。
_BATCH_DESTRUCTIVE_RE = re.compile(
    r"mark[_-]?all[_-]?handled|alerts?/clear|mark[_-]all",
    re.IGNORECASE,
)

# 记录 id 形态段（R2 豁免面）：路径段含 ≥6 位十六进制串或 ≥2 位数字即视为
# 锁定到记录（种子 id 如 ``provfix-seed-42`` 命中数字分支）。
_ID_SHAPED_SEGMENT_RE = re.compile(
    r"[0-9a-fA-F]{6,}|\d{2,}",
)

# 通配符形态（re: 守卫模式 id 位置为通配 = 锁不住记录）。
_WILDCARD_RE = re.compile(r"\.\*|\[\^[/\]\"]*\]|\[\^/\]*|\*")

# 全局聚合量锚点（R4）：徽标/计数类选择器。
_GLOBAL_COUNTER_SELECTOR_RE = re.compile(
    r"ant-badge|badge-count|\bcounter\b|\bcount(?:er|-)[\w-]*",
    re.IGNORECASE,
)

# 步骤 expect_network 的 url_pattern 归集（dict / list 双形态单点）。
def _expect_network_patterns(step: dict) -> list[str]:
    net = step.get("expect_network")
    if isinstance(net, dict):
        raw = [net.get("url_pattern")]
    elif isinstance(net, list):
        raw = [n.get("url_pattern") for n in net if isinstance(n, dict)]
    else:
        raw = []
    return [str(p) for p in raw if isinstance(p, str) and p]


def _has_id_shaped_segment(pattern: str) -> bool:
    """守卫模式是否锁定到记录（id 形态段豁免判定）。

    完整 URL 形态（``http://host:port/api/alerts``）先经 urlsplit 剥离
    scheme/netloc 只对 path 分段判定（code-review item 8bbd1766fa86）：
    host:port 段的 IP/端口数字命中 ``\\d{2,}`` 不是记录 id，否则完整 URL
    形态的过宽守卫恒被豁免、R2 静默零上报。urlsplit 解析失败（如 re: 体
    中括号失衡）退回全文分段，不吞豁免判定。
    """
    body = pattern[3:] if pattern.startswith("re:") else pattern
    try:
        body = urlsplit(body).path
    except ValueError:
        pass
    for seg in body.split("/"):
        if seg and _ID_SHAPED_SEGMENT_RE.search(seg):
            return True
    return False


def _re_wildcard_at_id_position(pattern: str) -> bool:
    """re: 守卫体是否在 id 位置携带通配（逐段判定）。

    通配段先于（或缺失）任何 id 形态段才算 id 位置通配（如
    ``re:/api/alerts/.*`` 的 id 槽位 ``.*``）；id 形态段之后的尾部
    通配（如 ``re:/api/alerts/provfix-seed-42/resolve[^"]*`` 的 query
    容差）属字面锚定后的容差，不计过宽——对齐 docstring「id 位置为
    通配」语义，避免已锁定种子 id 的守卫被误报。
    """
    for seg in pattern[3:].split("/"):
        if seg and _ID_SHAPED_SEGMENT_RE.search(seg):
            return False
        if seg and _WILDCARD_RE.search(seg):
            return True
    return False


def _rule_positional_state_change_click(
    scenario: dict, serving_port: str | None,
) -> list[StaticFinding]:
    """R1（high）改状态 click × 位置选择器交叉判别。

    红线①前半：位置点击的改状态操作在共享账本上会把生产记录误标记为
    已处置（点击第一行 = 点击当前最新一条记录，外部插入即错位）。交叉判别
    需要场景级上下文：click 挂位置选择器 **且** 场景任一步骤携带状态写端
    点词族的 expect_network（改状态归因）→ finding。修复方向：选择器作用
    域到 `[provfix-seed]` 种子行 + expect_network 收紧到记录级路径。
    """
    sid = str(scenario.get("id") or "?")
    if not _scenario_state_write_guard_present(scenario):
        return []
    findings: list[StaticFinding] = []
    for i, step in enumerate(scenario.get("steps") or []):
        if not isinstance(step, dict):
            continue
        if str(step.get("action") or "") != "click":
            continue
        target = str(step.get("target") or "")
        if target and _POSITIONAL_ANCHOR_RE.search(target):
            findings.append(StaticFinding(
                scenario_id=sid,
                rule_id="positional_state_change_click",
                location=f"steps[{i}].target",
                severity="high",
                message=(
                    f"位置点击的改状态操作（`{target[:80]}` × 场景携带状态写"
                    f"expect_network）：位置锚定在共享账本上指向「当前最新一条"
                    f"记录」，外部真实记录插入即误处置生产数据。修复：选择器"
                    f"作用域到夹具种子行（[provfix-seed] 判别前缀 + :has-text，"
                    f"位置无关）。红线见 spec/knowledge/domains/verify-pipeline/"
                    f"scenario-env-coupling.md。"
                ),
            ))
    return findings


def _scenario_state_write_guard_present(scenario: dict) -> bool:
    """场景任一步骤携带状态写端点词族的 expect_network（R1 交叉判别素材）。"""
    for step in scenario.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for pattern in _expect_network_patterns(step):
            if _STATE_WRITE_HINT_RE.search(pattern):
                return True
    return False


def _rule_overbroad_network_guard(
    scenario: dict, serving_port: str | None,
) -> list[StaticFinding]:
    """R2（medium）网络守卫过宽：expect_network 锁不住记录。

    红线①后半：expect_network 必须锁定夹具 id 路径（端点子串含种子记录
    id）。守卫模式命中状态写端点词族但不含记录 id 形态段（子串形态逐段
    判定；``re:`` 形态 id 位置为通配）→ 守卫过宽，任何记录的同类请求都
    能满足，证明不了「这次交互处置了这条种子」。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    for i, step in enumerate(scenario.get("steps") or []):
        if not isinstance(step, dict):
            continue
        for k, pattern in enumerate(_expect_network_patterns(step)):
            if not _STATE_WRITE_HINT_RE.search(pattern):
                continue
            overbroad = (not _has_id_shaped_segment(pattern)
                         or (pattern.startswith("re:")
                             and _re_wildcard_at_id_position(pattern)))
            if overbroad:
                findings.append(StaticFinding(
                    scenario_id=sid,
                    rule_id="overbroad_network_guard",
                    location=f"steps[{i}].expect_network[{k}]",
                    severity="medium",
                    message=(
                        f"网络守卫过宽（`{pattern[:80]}`）：状态写端点守卫未"
                        f"锁定记录 id（子串形态需含种子 id 段；re: 形态 id "
                        f"位置禁通配）。过宽守卫任何记录的同类请求都能满足，"
                        f"证明不了交互处置了种子记录。红线见 scenario-env-"
                        f"coupling.md。"
                    ),
                ))
    return findings


def _rule_batch_destructive_execution(
    scenario: dict, serving_port: str | None,
) -> list[StaticFinding]:
    """R3（critical）批量破坏端点确认路径执行。

    红线①末：破坏性批量端点（mark_all_handled 类全量清空确认）禁止机器
    人执行——http_request 直发批量端点，cli run 的 command/stdin 直发破坏
    端点，或 click 确认键触发批量端点（守卫即执行证据）→ critical。合法
    形态：只开确认弹窗断言确认键机械形态（danger 样式/trial 探测），取消
    路径由独立场景覆盖。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    for i, step in enumerate(scenario.get("steps") or []):
        if not isinstance(step, dict):
            continue
        action = str(step.get("action") or "")
        # run（code-review item 6c695d022dc5）：cli 场景动作词表即
        # CLI_ACTIONS={"run"}，缺位则 cli run 步骤携带破坏性端点形态时
        # 本规则恒零命中，而证明器对同一形态可见可判——口径漂移。
        if action not in ("http_request", "click", "type", "clear",
                          "select", "dialog", "run"):
            continue
        # 采集面直接复用 scenario_semantics._step_text（code-review item
        # 3235a0e460d8）：字段名单单源跟随 semantics 演进，不再手抄副本。
        # 该函数已含 body/stdin/value/command 与 expect_network url_pattern
        # （code-review item 540e9428344d 的采集面扩展由此天然继承）——
        # http_request 载荷本体与 cli run 的 command/stdin 携带
        # mark_all_handled/alerts/clear 类破坏性内容（写向通用端点）时
        # 静态 R3 不再零命中放行，消除「静态扫描放行而证明器判 relax」
        # 的采集面口径漂移。
        text = _SEMANTICS_STEP_TEXT(step)
        # code-review item 329d6961c408：命中判定存入 m，message 构造复用
        # 同一匹配对象，不再对同一 text 重复执行 search。
        if text.strip() and (m := _BATCH_DESTRUCTIVE_RE.search(text)):
            findings.append(StaticFinding(
                scenario_id=sid,
                rule_id="batch_destructive_endpoint_execution",
                location=f"steps[{i}]",
                severity="critical",
                message=(
                    f"批量破坏端点确认路径执行（{action} × "
                    f"{m.group(0)}）：全量清空"
                    f"类端点对共享生产账本不可逆，禁止机器人执行。改安全变体："
                    f"只开确认弹窗断言确认键机械形态（danger 样式、可交互、"
                    f"trial 探测），取消路径与零副作用语义由独立场景覆盖；或走"
                    f"证明器门申报 B1 合规化修复。红线见 scenario-env-coupling.md。"
                ),
            ))
    return findings


def _rule_global_counter_absolute_assertion(
    scenario: dict, serving_port: str | None,
) -> list[StaticFinding]:
    """R4（medium）全局聚合量绝对值断言。

    红线②：徽标等全局聚合量的绝对值由全部项目实时账本决定，外部告警在场
    时「恰为 N」必翻。聚合量断言只允许形态断言（regex ``\\d+``）；exact/
    contains 模式 + 纯数字期望 → finding。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    for k, assertion in enumerate(scenario.get("assertions") or []):
        if not isinstance(assertion, dict):
            continue
        selector = str(assertion.get("selector") or assertion.get("target") or "")
        if not selector or not _GLOBAL_COUNTER_SELECTOR_RE.search(selector):
            continue
        mode = str(assertion.get("mode") or "exact")
        if mode == "regex":
            continue  # 形态断言是唯一稳定语义（合法）
        # 假值期望防御（code-review 21d25fe71c0b）：or 链会把数字 0/0.0
        # 吞成空串致绝对值断言漏报（0 恰是聚合量断言最脆弱的形态）；
        # 先取原值 None 守卫取串，再对 expected 或 raw 判数字形态
        # （isdigit 补 int/float 数值型判定，bool 是 int 子类须排除）。
        raw = assertion.get("expected")
        expected = str(raw).strip() if raw is not None else ""
        if expected.isdigit() or (
            isinstance(raw, (int, float)) and not isinstance(raw, bool)
        ):
            findings.append(StaticFinding(
                scenario_id=sid,
                rule_id="global_counter_absolute_assertion",
                location=f"assertions[{k}]",
                severity="medium",
                message=(
                    f"全局聚合量绝对值断言（`{selector[:60]}` {mode} "
                    f"`{expected}`）：徽标值由全部项目实时账本决定，外部告警"
                    f"在场时「恰为 N」必翻。改形态断言（regex \\d+），递减/"
                    f"变化语义由种子 id 网络守卫 + 种子行分组收敛承载。红线见 "
                    f"scenario-env-coupling.md。"
                ),
            ))
    return findings


def _rule_tag_scoped_text_matches_button(
    scenario: dict, serving_port: str | None,
) -> list[StaticFinding]:
    """R5（medium）元素自身前缀 ``:text-matches`` 组件按钮锚定。

    红线③：``:text-matches`` 作为 CSS 伪类只匹配「包含该文本的最小元素」，
    antd Button 文本恒包在 span 内（双字按钮 autoInsertSpace 必包 span），
    元素自身前缀要求元素自身是最小元素 → 结构性 0 命中。``<tag>:`` 前缀与
    class/属性选择器前缀（``.ant-btn:``、``[data-testid=x]:``）同一机理，
    一并报。合法形态：容器作用域 + 裸 ``:text-matches``（如
    ``.ant-modal-confirm :text-matches``）或祖先语义 ``:has-text``。
    """
    sid = str(scenario.get("id") or "?")
    findings: list[StaticFinding] = []
    surfaces: list[tuple[str, str]] = []
    for k, assertion in enumerate(scenario.get("assertions") or []):
        if isinstance(assertion, dict):
            sel = (assertion.get("selector") or assertion.get("target"))
            if isinstance(sel, str) and sel:
                surfaces.append((f"assertions[{k}]", sel))
    for i, step in enumerate(scenario.get("steps") or []):
        if isinstance(step, dict):
            tgt = step.get("target")
            if isinstance(tgt, str) and tgt:
                surfaces.append((f"steps[{i}].target", tgt))
    for location, selector in surfaces:
        for m in re.finditer(r":text-matches\(", selector):
            j = m.start()
            while j > 0 and (selector[j - 1].isalnum()
                             or selector[j - 1] in "_-"):
                j -= 1
            if j == m.start():
                continue  # 裸 :text-matches（合法形态）
            # 存在任何选择器前缀词干即报：组合符/串首边界（"" 及任意空白
            # > + ~ , ( ）= <tag> 词干；其余非词字符（. # ] : 等）=
            # class/属性选择器 词干。两类同一红线机理（组件按钮文本恒包
            # span → 元素自身前缀结构性 0 命中），只按前缀类型区分措辞供
            # judge 定向。空白判定用 isspace 而非单列空格（code-review item
            # fbc6703b41e3）：制表符/换行前缀不在名单会落 else 被
            # 误标为 class/属性选择器 词干，定向措辞与实际形态不符。
            prev = selector[j - 1] if j > 0 else ""
            if not prev or prev.isspace() or prev in (">", "+", "~", ",", "("):
                scoped = "tag"
            else:
                scoped = "class/属性选择器"
            findings.append(StaticFinding(
                scenario_id=sid,
                rule_id="tag_scoped_text_matches_button",
                location=location,
                severity="medium",
                message=(
                    f"组件按钮 `<{scoped}>:text-matches` 锚定（`{selector[:80]}`）："
                    f"antd Button 文本恒包在 span 内，元素自身前缀要求元素"
                    f"自身是最小匹配元素 → 结构性 0 命中。改容器作用域 + 裸 "
                    f":text-matches（如 .ant-modal-confirm :text-matches）"
                    f"或祖先语义 :has-text；正则 \\s 一律双反斜杠。红线见 "
                    f"scenario-env-coupling.md。"
                ),
            ))
    return findings


# ── 模式表（模块级数据结构，design D4：新增模式 = 增加表项）──────────
# need_port=True 的表项在 serving 端口未知时整体跳过。
PATTERN_TABLE: list[dict] = [
    {
        "rule_id": "stale_literal_port",
        "kinds": {"cli", "api"},
        "need_port": True,
        "match": _rule_stale_literal_port,
    },
    {
        "rule_id": "stale_navigate_port",
        "kinds": {"web"},
        "need_port": True,
        "match": _rule_stale_navigate_port,
    },
    {
        "rule_id": "double_han_text_selector",
        "kinds": {"web"},
        "need_port": False,
        "match": _rule_double_han_text_selector,
    },
    {
        "rule_id": "unmarked_fixture_add_project",
        "kinds": {"cli"},
        "need_port": False,
        "match": _rule_unmarked_fixture_add_project,
    },
    {
        "rule_id": "positional_state_change_click",
        "kinds": {"web"},
        "need_port": False,
        "match": _rule_positional_state_change_click,
    },
    {
        "rule_id": "overbroad_network_guard",
        "kinds": {"web"},
        "need_port": False,
        "match": _rule_overbroad_network_guard,
    },
    {
        "rule_id": "batch_destructive_endpoint_execution",
        # api 一并覆盖：docstring 声明主形态「http_request 直发批量端点」
        # 是 api 词表专属动作（WEB_ACTIONS 不含 http_request），web-only
        # 会让该分支不可达且 api 场景零覆盖。
        # cli 一并覆盖（code-review item 6c695d022dc5）：cli run 步骤的
        # command/stdin 直发 alerts/clear、mark_all_handled 类破坏端点时
        # 证明器经 _step_text 可见可判 carve-out/relax，静态侧缺位即
        # 「静态不报情报而证明器在管」的口径漂移；采集面复用 _step_text
        # 已含 command/stdin，动作白名单已补 run（CLI_ACTIONS={"run"}）。
        "kinds": {"web", "api", "cli"},
        "need_port": False,
        "match": _rule_batch_destructive_execution,
    },
    {
        "rule_id": "global_counter_absolute_assertion",
        "kinds": {"web"},
        "need_port": False,
        "match": _rule_global_counter_absolute_assertion,
    },
    {
        "rule_id": "tag_scoped_text_matches_button",
        "kinds": {"web"},
        "need_port": False,
        "match": _rule_tag_scoped_text_matches_button,
    },
]


# 覆盖缩水提示的进程内去重旗标（code-review 8895846b596b）：端口未知导致的
# need_port 跳过只 WARNING 一次，CLI 批量回扫 N 个文件不刷屏。
_PORT_SKIP_HINT_SHOWN = False


def scan_scenarios(
    scenarios: Sequence[Any], serving_port: str | int | None = None
) -> list[StaticFinding]:
    """模式表驱动扫描场景集（fail-open：任何异常记 WARNING 返回空 findings）。

    Args:
        scenarios: test_scenarios.json 解析出的场景列表。
        serving_port: 本轮 serving 端口（None/空串/0 → 端口类模式整体跳过，
            纯文本模式仍执行；跳过发生时进程内一次性 WARNING 留痕，避免
            覆盖缩水在输出上与「检过且零缺陷」不可区分——code-review
            8895846b596b）。

    Returns:
        findings 列表；任意规则/场景异常被隔离捕获（WARNING 留痕），
        顶层再兜底捕获一次保证绝不抛出。
    """
    global _PORT_SKIP_HINT_SHOWN
    serving = str(serving_port) if serving_port else None
    port_known = bool(serving)
    findings: list[StaticFinding] = []
    skipped_port_rules: list[str] = []
    try:
        for rule in PATTERN_TABLE:
            if rule["need_port"] and not port_known:
                skipped_port_rules.append(rule["rule_id"])
                continue
            for sc in scenarios:
                if not isinstance(sc, dict):
                    continue
                kind = sc.get("kind") or "web"
                # kind 非 str 守卫（code-review item 93d2afb47d05）：list/dict
                # 等不可哈希形态（test_scenarios.json 被手工改坏/回扫目录内
                # 任意文件）对下方 set 求成员先抛 TypeError，而该成员判断
                # 位于逐场景 try 之外，会被顶层 fail-open 捕获后整轮 return
                # []，同批其它场景的全部 findings 一并清零（「覆盖缩水」在
                # 调用方表现为零缺陷），与 docstring「任意规则/场景异常被
                # 隔离捕获」相悖——口径同 engine.run 对 scenario.kind 的 str
                # 守卫：非 str 跳过该场景（kind 已坏，词表规则对其无可判定
                # 面），不让单场景坏档拖垮整批扫描。
                if not isinstance(kind, str):
                    continue
                if kind not in rule["kinds"]:
                    continue
                try:
                    findings.extend(rule["match"](sc, serving))
                except Exception as e:  # noqa: BLE001 — fail-open 设计
                    logger.warning(
                        f"scenario_static_check: 规则 {rule['rule_id']} 扫描场景 "
                        f"{sc.get('id', '?')} 异常（fail-open，跳过该场景）: "
                        f"{type(e).__name__}: {e}",
                    )
        # 覆盖缩水一次性留痕（code-review 8895846b596b）：端口类规则被跳过
        # 时零 findings 输出与「检过且零缺陷」在结果上不可区分——进程内只
        # 提示一次，规则判定逻辑本身不变。
        if skipped_port_rules and not _PORT_SKIP_HINT_SHOWN:
            _PORT_SKIP_HINT_SHOWN = True
            logger.warning(
                f"scenario_static_check: serving 端口未知，端口类规则本轮跳过 "
                f"{len(skipped_port_rules)} 条（{', '.join(skipped_port_rules)}）"
                f"——本轮扫描不构成对这些规则的覆盖证据，传入 serving 端口可保全覆盖",
            )
    except Exception as e:  # noqa: BLE001 — fail-open 设计
        logger.warning(
            f"scenario_static_check: 静态扫描整体异常（fail-open，返回空 findings）: "
            f"{type(e).__name__}: {e}",
        )
        return []
    return findings


def _progress_dir(project_root: Path, spec_name: str) -> Path:
    """verify-progress 下该 spec 的落盘目录（净化口径同 path_safety.safe_component）。"""
    return (
        Path(project_root)
        / ".fenix"
        / "verify-progress"
        / safe_component(spec_name)
    )


def write_findings(project_root: Path, spec_name: str, findings: Sequence[StaticFinding]) -> None:
    """findings 覆盖写 ``.fenix/verify-progress/<spec>/scenario_static_findings.json``。

    写失败仅 WARNING，不阻断验证（fail-open）。
    """
    target = _progress_dir(project_root, spec_name) / "scenario_static_findings.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = [f.to_dict() for f in findings]
        atomic_write_text(
            target,
            json.dumps(payload, ensure_ascii=False, indent=2),
            # 临时名形态与原内联副本一致（前缀 .<文件名>- + 缺省 .tmp 后缀）
            tmp_prefix=f".{target.name}-",
        )
    except Exception as e:  # noqa: BLE001 — fail-open 设计
        logger.warning(
            f"scenario_static_check: 静态扫描 findings 落盘失败 '{spec_name}'"
            f"（写失败仅 WARNING，不阻断）: {type(e).__name__}: {e}",
        )


def load_findings(project_root: Path, spec_name: str) -> list[dict]:
    """读取 findings 文件（prompt 情报段注入用）。

    文件缺失/损坏/非 list → 返回空列表（零注入，fail-open）。
    """
    path = _progress_dir(project_root, spec_name) / "scenario_static_findings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 — fail-open 设计
        # 预期异常：OSError（文件缺失/读失败）、json.JSONDecodeError（损坏）、
        # UnicodeDecodeError（编码非法）；其余意外异常同口径零注入放行。
        return []


# ── 契约只读一致性检查（planner-contract-findings，design D4）──────────────
# 与场景静态扫描同一情报注入机制（contract_findings.json + prompt 注入），
# 但契约检查与场景无关，独立扫描函数不混入场景扫描器。fail-open：任何异常
# 记 WARNING 返回空 findings，不阻断出题。

CONTRACT_FINDINGS_FILENAME = "contract_findings.json"


def _package_start_entry(project_root: Path) -> str | None:
    """读 package.json 的 start script 入口路径（string 命令形态）。

    仅支持 start script 为字符串形态（``"start": "node dist/server.js"``）；
    对象形态（platform 分派）/缺失/损坏返回 None（跳过该规则比对）。
    """
    try:
        pkg = json.loads((Path(project_root) / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(pkg, dict):
        return None
    scripts = pkg.get("scripts")
    if not isinstance(scripts, dict):
        return None
    start = scripts.get("start")
    if not isinstance(start, str) or not start.strip():
        return None
    return start.strip()


# ── commands.start 兜底有效性判定（evo-add-scenario-serve-consistency-preflight）──
# 占位哨兵与执行期 serving.py _legacy_selfheal_start 旧行为同口径（执行期已
# 反向局部 import 本常量，勿在此双写裸字面量）：config commands.start 为
# 空（无自启）或 fenix-init 写入的占位 echo 时，视为「无有效兜底」——场景集含
# api/web 时验证执行期将 fail-fast「应用不可达」。非占位 start 属执行期既有
# 兜底形态（serve 缺失仍可服务，serving.py _legacy_selfheal_start
# 「直接回退 commands.start」），存量零迁移。
START_FALLBACK_PLACEHOLDER = "echo 'No start command configured yet'"

# 场景 kind 集含这些 kind 时需被验证应用可服务（serving.py
# _legacy_selfheal_start 同口径：
# 含 web/api 场景 → serve（或 commands.start 兜底）必须有效；纯 cli 无实例形态）。
SERVE_REQUIRED_KINDS = frozenset({"api", "web"})

SERVE_MISSING_RULE_ID = "serve_missing_for_scenario_kinds"


def start_fallback_valid(start_cmd: str | None) -> bool:
    """commands.start 兜底有效性判定（口径同 serving.py _legacy_selfheal_start 执行期判定）。

    空串/None/占位哨兵（strip 后比对）= 无有效兜底；其余非空命令 = 有效兜底。
    """
    text = str(start_cmd or "").strip()
    return bool(text) and text != START_FALLBACK_PLACEHOLDER


def scan_contract(
    project_root: Path,
    scenario_kinds: set[str] | Sequence[str] | None = None,
    start_cmd: str | None = None,
) -> list[dict]:
    """契约只读一致性检查（planner 出题期，零 token 纯机械）。

    初始规则表（design D4，机械可查、误报即删）：
    1. ``serve_entry_missing``（high）：serve.cmd 入口（D1 同源解析器）文件不存在；
    2. ``serve_entry_vs_start_mismatch``（info）：serve.cmd 入口 ≠ package.json
       start script 入口（差异可能是合法设计，仅提示不拦截）；
    3. ``serve_entry_no_port_injection``（info）：cmd 无 {port} 且无
       FENIX_VERIFY_PORT 引用（$VAR/${VAR} 形态均计；较 load 侧 warning 略宽
       以容 shell 花括号引用，补落盘让 admin 可见）。

    交叉规则（evo-add-scenario-serve-consistency-preflight D1，仅当调用方传入
    ``scenario_kinds`` 时启用）：
    4. ``serve_missing_for_scenario_kinds``（high）：契约 serve 段缺失且场景
       kind 集含 api/web（需被验证应用可服务）且 commands.start 无有效兜底
       （空或占位哨兵，判定口径同 serving.py _legacy_selfheal_start）——验证执行期将
       fail-fast「应用不可达」，出题产物消费期打回补契约。serve 缺失但 start
       非占位的存量形态（执行期 commands.start 旧行为可兜底）与纯 cli 场景集
       （无实例形态）不报；serve 缺失时既有三条规则维持早退（不误报历史纯
       CLI 契约）。既有单参调用方（不传 kind 集）行为与现状一致。

    Args:
        project_root: 项目根目录。
        scenario_kinds: 出题产物场景 kind 集合（按执行 kind 原样统计，口径同
            serving.py:960）。None（缺省）= 跳过交叉规则。只接受集合/序列
            形态；误传裸字符串按单元素 kind 处理（防按字符展开静默失效）。
        start_cmd: config commands.start 兜底形态（原样传入，strip 后判定）。

    Returns:
        findings 列表（每条 {rule_id, severity, message, evidence}）；
        解析失败/异常记 WARNING 返回空列表（fail-open）。
    """
    findings: list[dict] = []
    try:
        from core.verify_contract import (
            entry_preflight_error,
            load_verify_contract,
            resolve_entry_path,
        )

        project_root = Path(project_root)
        contract = load_verify_contract(project_root)
        serve = contract.serve if contract is not None else None
        if serve is None:
            # ── 交叉规则：serve 缺失 × 场景 kind 需求（本 SPEC）──
            # 仅当调用方传入场景 kind 集时启用；kind 集含 api/web 且 start
            # 无有效兜底 → 报 serve 缺失。既有三条规则全部依赖 serve.cmd，
            # 维持早退（对历史纯 CLI 契约与 start 兜底存量形态零误报）。
            # 裸字符串防御（code-review f9d0b6a27ee3）：str 本身是
            # Sequence[str]，误传 scenario_kinds="web" 会被按字符展开成
            # {'w','e','b'}，与 SERVE_REQUIRED_KINDS 恒空交 → 交叉规则
            # 静默失效；按单元素 kind 集处理。
            kinds = (
                {scenario_kinds}
                if isinstance(scenario_kinds, str)
                else {str(k) for k in (scenario_kinds or ())}
            )
            if kinds & SERVE_REQUIRED_KINDS and not start_fallback_valid(start_cmd):
                kinds_label = "、".join(sorted(kinds))
                findings.append(
                    dict(
                        rule_id=SERVE_MISSING_RULE_ID,
                        severity="high",
                        message=(
                            f"场景 kind 集含 {kinds_label}（需被验证应用可服务），"
                            f"但 .fenix/verify.yaml 无 serve 段且 config "
                            f"commands.start 无有效兜底（空或占位哨兵）——验证"
                            f"执行期将 fail-fast「应用不可达」。请补 verify.yaml "
                            f"serve 段（或非占位 commands.start 兜底）"
                        ),
                        evidence=(
                            f"scenario_kinds={kinds_label}; serve=None; "
                            f"commands.start={str(start_cmd or '').strip()!r}"
                        ),
                    )
                )
            return findings  # 无契约 / serve 缺失：既有三条契约检查不适用
        if serve.kind != "command" or not serve.cmd.strip():
            return findings  # 非 command 形态：契约检查不适用
        cmd = serve.cmd.strip()
        entry = resolve_entry_path(cmd, project_root)
        # ① 入口存在性（与预检同源解析器，出题期提前暴露）
        if entry is not None and not Path(entry).is_file():
            # 与预检同款候选提示（entry_preflight_error 的判定+提示逻辑）
            preflight = entry_preflight_error(cmd, project_root)
            evidence = preflight if preflight else f"cmd={cmd!r}; cwd={project_root}"
            findings.append(
                dict(
                    rule_id="serve_entry_missing",
                    severity="high",
                    message=(
                        f"serve.cmd 入口不存在: {entry}（cmd={cmd!r}）——场景执行将在"
                        f"spawn 前被入口存在性预检 fail-fast 拦截，建议先修正入口路径"
                        f"或确认构建产物已生成"
                    ),
                    evidence=evidence,
                )
            )
        # ② serve.cmd 入口 vs package.json start script 入口
        # 局部变量名用 pkg_start_cmd（code-review item 70373796537a）：与形参
        # start_cmd（config commands.start 兜底，仅上方 serve is None 分支
        # 使用）语义不同，不得遮蔽覆盖同名形参。
        pkg_start_cmd = _package_start_entry(project_root)
        start_entry = resolve_entry_path(pkg_start_cmd, project_root) if pkg_start_cmd else None
        # [fenix-ignore:d7e96e83281a] 两侧均出自 resolve_entry_path 唯一非 None 返回路径 (cwd/arg).resolve()，比较前已绝对化并归一软链，'./x' 与 'x' 形态差异不可能存活到此处
        if entry is not None and start_entry is not None and Path(entry) != Path(start_entry):
            findings.append(
                dict(
                    rule_id="serve_entry_vs_start_mismatch",
                    severity="info",
                    message=(
                        f"serve.cmd 入口 {entry} ≠ package.json start script 入口 "
                        f"{start_entry}——两者可能是合法设计（start 为 dev 形态、serve "
                        f"为构建产物形态），仅提示；若本意一致建议对齐"
                    ),
                    evidence=(
                        f"serve.cmd={cmd!r}; package.json start={pkg_start_cmd!r}; "
                        f"pkg 入口={start_entry}"
                    ),
                )
            )
        # ③ 端口注入缺失（FENIX_VERIFY_PORT 裸名命中即计——$VAR/${VAR} 形态均
        # 覆盖；较 load 侧 warning 略宽，落盘让 admin 可见）
        if "{port}" not in cmd and "FENIX_VERIFY_PORT" not in cmd:
            findings.append(
                dict(
                    rule_id="serve_entry_no_port_injection",
                    severity="info",
                    message=(
                        "serve.cmd 未引用端口注入（{port} 占位符或 $FENIX_VERIFY_PORT "
                        "环境变量）——验证实例将与既有实例争抢固定端口（dashboard 端口"
                        "独占语义下 = 杀占用者接管）。建议迁移：cmd 中的端口写作 {port}"
                    ),
                    evidence=(
                        f"cmd={cmd!r}; 缺 '{{port}}' 与 'FENIX_VERIFY_PORT' 引用"
                        f"（$VAR/${{VAR}} 形态均计）"
                    ),
                )
            )
    except Exception as e:  # noqa: BLE001 — fail-open 设计
        logger.warning(
            f"scenario_static_check: 契约静态检查异常（fail-open，返回空 findings）: "
            f"{type(e).__name__}: {e}",
        )
        return []
    return findings


def write_contract_findings(project_root: Path, spec_name: str, findings: Sequence[dict]) -> None:
    """findings 覆盖写 ``.fenix/verify-progress/<spec>/contract_findings.json``。

    与 scenario 静态 findings 文件名分离（design D4：命名空间隔离比混表干净，
    注入段各自独立）。写失败仅 WARNING，不阻断出题（fail-open）。
    """
    target = _progress_dir(project_root, spec_name) / CONTRACT_FINDINGS_FILENAME
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            target,
            json.dumps(list(findings), ensure_ascii=False, indent=2),
            # 临时名形态与原内联副本一致（前缀 .<文件名>- + 缺省 .tmp 后缀）
            tmp_prefix=f".{target.name}-",
        )
    except Exception as e:  # noqa: BLE001 — fail-open 设计
        logger.warning(
            f"scenario_static_check: 契约检查 findings 落盘失败 '{spec_name}'"
            f"（写失败仅 WARNING，不阻断）: {type(e).__name__}: {e}",
        )


# ── 回扫 CLI（add-arbiter-blacklist-disposition 3.1）──────────────────────
# 只读入口：对目录树内全部 test_scenarios.json 重跑全规则静态扫描，逐场景
# ×逐规则×严重度汇总输出（stdout，JSON 供脚本消费用 --json）。零写盘、
# fail-open（单文件解析失败跳过继续）；findings 不影响退出码（情报工具，
# 拦截语义由验证管线与 resolved 硬门承载，不在此处），仅用法错误（--scan
# 根不存在/非目录）返回非 0。

def _run_rescan_cli(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python3 -m core.verify_engine.scenario_static_check",
        description="场景静态缺陷回扫（只读，递归 test_scenarios.json）",
    )
    parser.add_argument("--scan", required=True,
                        help="扫描根目录（递归 rglob test_scenarios.json）")
    parser.add_argument("--serving-port", default=None,
                        help="本轮 serving 端口（缺省 None：端口类规则跳过，"
                             "显式传入可保全覆盖）")
    parser.add_argument("--json", action="store_true",
                        help="findings 以 JSON 行输出（供脚本消费）")
    args = parser.parse_args(argv)

    root = Path(args.scan)
    if not root.is_dir():
        print(f"scan root 不存在或非目录: {root}", file=sys.stderr)
        return 2
    files = sorted(root.rglob("test_scenarios.json"))
    if not files:
        print(f"未发现 test_scenarios.json（root={root}）", file=sys.stderr)
        return 0
    if not args.serving_port:
        # 覆盖缩水显式提示（code-review 8895846b596b）：不传端口时端口类
        # 规则整体跳过，规则名单从 PATTERN_TABLE 派生避免双写漂移。
        port_rules = ", ".join(
            r["rule_id"] for r in PATTERN_TABLE if r["need_port"])
        print(f"[hint] 未指定 --serving-port：端口类规则（{port_rules}）本轮"
              f"跳过、不计入 findings；显式传入 --serving-port <端口> 可保全覆盖",
              file=sys.stderr)

    total_by_rule: dict[str, int] = {}
    total_by_severity: dict[str, int] = {}
    scanned = 0
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
            print(f"[warn] 解析失败跳过 {path}: {type(e).__name__}: {e}",
                  file=sys.stderr)
            continue
        scenarios = data.get("scenarios") if isinstance(data, dict) else data
        if not isinstance(scenarios, list):
            print(f"[warn] 非 list 形态跳过 {path}", file=sys.stderr)
            continue
        scanned += 1
        findings = scan_scenarios(scenarios, serving_port=args.serving_port)
        for f in findings:
            total_by_rule[f.rule_id] = total_by_rule.get(f.rule_id, 0) + 1
            sev = f.severity or "info"
            total_by_severity[sev] = total_by_severity.get(sev, 0) + 1
            if args.json:
                print(json.dumps({"file": str(path), **f.to_dict()},
                                 ensure_ascii=False))
            else:
                msg = f.message if len(f.message) <= 120 else f.message[:117] + "..."
                print(f"{path} [{sev}] {f.rule_id} {f.scenario_id} "
                      f"{f.location}: {msg}")
    # 汇总行走 stderr（code-review d8081d28b2e2）：--json 模式 stdout 是
    # 逐行 JSON 流（供脚本逐行 json.loads 消费），非 JSON 汇总文本混入
    # 会使消费方在末行抛 JSONDecodeError 而丢弃整轮回扫结果。
    print(f"── 回扫汇总：文件 {len(files)}（可扫描 {scanned}），"
          f"findings {sum(total_by_rule.values())}；按规则 "
          f"{json.dumps(total_by_rule, ensure_ascii=False)}；按严重度 "
          f"{json.dumps(total_by_severity, ensure_ascii=False)}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_rescan_cli())
