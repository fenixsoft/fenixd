"""spec_review.py — SPEC 方案评审门禁的核心逻辑。

实现评审 run 的派发、结果消费、写入边界校验、故障重试与人工恢复入口。
"""

import hashlib
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

from core.state_machine import (
    SpecStatus,
    FROZEN_FIELD,
    REVIEW_ATTEMPTS_FREEZE_ERROR_PREFIX,
    REVIEW_REJECTED_FREEZE_ERROR_PREFIX,
    _NullLogger,
)
from core.agent_runner.runner import AgentRunner
from core.agent_runner.prompt_builder import (
    spec_review_result_path,
    SPEC_REVIEW_RESULT_STATUS_WHITELIST,
)
from core.pm_engine.spec_integrity import _is_safe_spec_name

_logger = logging.getLogger("fenixd.pm_engine.spec_review")

# 评审尝试上限（首次 + 最多 2 次重试，常量名自解释）
MAX_REVIEW_ATTEMPTS = 3

# content（评审质量）失败重派短退避秒数（evo-fix-spec-review-infra-attribution-
# bridge 3.1）：content 失败的重派原为秒级甚至毫秒级连发（实测失败→重派仅
# 0.05s），批量窗口内同一质量缺陷会瞬间烧光 3 次尝试预算。按
# dispatch/backoff.py _schedule_recovery_timer 范式加一档秒级短延迟；
# 可配 review.content_retry_delay_seconds（0 = 关闭退避立即重派，测试/部署
# 逃生口；负值/非有限浮点回退缺省）。infra 分支不适用——其节奏由熔断冷却
# 负责（两类互不干扰，spec「评审质量失败重派短退避」Requirement）。
REVIEW_CONTENT_RETRY_BACKOFF_SECONDS = 2.0
REVIEW_CONTENT_RETRY_DELAY_CONFIG_KEY = "review.content_retry_delay_seconds"

# 评审否决自动复评上限（2026-09-15 评审误判事故）：`blocking` 由 LLM 自分类，
# 存在把「文档内部矛盾/遗漏」误判为「方向不成立」的残差。首次 rejected 不直接
# 冻结转人工，而是回 reviewing 自动复评；连续达该次数仍 rejected 才认定方向
# 确不成立、冻结转人工。取 2 = 「初次否决 + 1 次复评确认」。
MAX_REJECT_REDO = 2

# 审核收尾回退守卫（evo-spec-concurrency-flight-guard D1）：评审收口
# （approved/repaired → 回退 ready）前重读 spec 当前 status，属这三类说明存在
# 在飞实现 run 或在实现后段（implementer 已派发/合并已推进）——跳过回退，
# 仅清 reviewer_run 锚点 + 落 `_review_skipped_result` 审计侧车。
IN_FLIGHT_IMPL_STATES = ("implementing", "implemented", "testing")

# 写入边界校验：SPEC 目录相对路径前缀
SPEC_CHANGES_PREFIX = "spec/changes/"


def _unquote_porcelain_path(path: str) -> Optional[str]:
    """展开 git porcelain 的 C 风格引号路径（code-review item 663351d7a40a）。

    core.quotePath=false 只放开非 ASCII 高位字节按原样输出；含双引号、反斜杠
    或控制字符的路径仍按 C 风格加引号输出（外层双引号包裹 + 反斜杠转义）。
    去外层引号并反转义 ``\\"``、``\\\\``、git 产出的字母转义（\\t \\n \\r \\a
    \\b \\f \\v）与 ``\\NNN`` 八进制——不展开则路径以带引号字符串形态写入
    dirty_files，指纹键与真实路径失真（脏文件仅作 WARNING 留痕与新增文件
    去重、非硬门，失真只伤可观测性）。多字节 ``\\NNN`` 转义按 git 逐字节
    语义解码：相邻八进制转义累积原始字节、序列收口整段按 UTF-8 解码
    （errors='replace'）还原——quotePath 回归默认 true 时 git 对 UTF-8 多字节
    路径逐字节输出 ``\\NNN``，逐字节 chr() 会拼出 Latin-1 形态乱码键。
    形态不合法（缺收口引号、悬挂反斜杠、
    未知转义序列）返回 None 由调用方按「无路径」跳过，不让失真键入快照。
    """
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return None
    body = path[1:-1]
    out: list = []
    octal_bytes = bytearray()
    i = 0
    n = len(body)
    letter_escapes = {
        "t": "\t", "n": "\n", "r": "\r", "a": "\a",
        "b": "\b", "f": "\f", "v": "\v",
    }

    def _flush_octal() -> None:
        # 相邻 ``\NNN`` 序列收口：整段按 UTF-8 解码（git 对多字节路径逐字节
        # 转义，须累积还原；errors='replace' 恒不抛，真不可解码形态仍由悬挂
        # 反斜杠/未知转义分支返回 None 兜底，fail-closed 口径不变）。
        if octal_bytes:
            out.append(octal_bytes.decode("utf-8", errors="replace"))
            octal_bytes.clear()

    while i < n:
        ch = body[i]
        if ch != "\\":
            _flush_octal()
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            return None  # 悬挂反斜杠（形态不合法）
        nxt = body[i + 1]
        if nxt in ('"', "\\"):
            _flush_octal()
            out.append(nxt)
            i += 2
        elif nxt in letter_escapes:
            _flush_octal()
            out.append(letter_escapes[nxt])
            i += 2
        elif nxt in "01234567":
            digits = ""
            j = i + 1
            while j < n and len(digits) < 3 and body[j] in "01234567":
                digits += body[j]
                j += 1
            octal_bytes.append(int(digits, 8))
            i = j
        else:
            return None  # 未知转义序列（形态不合法）
    _flush_octal()
    return "".join(out) or None


def _find_top_arrow_index(path: str) -> int:
    """定位 R/C 条目路径段中引号包裹段之外的「 -> 」分隔箭头，无则返回 -1。

    porcelain 重命名/拷贝条目恰有一个顶层分隔箭头（XY orig -> new）；引号
    包裹段内的 " -> " 属路径字面（段内 ``\\"`` 为转义引号），不构成分隔箭头。
    字面含 " -> " 的路径因箭头序列含空格必触发 git C 风格引用（两侧各自
    独立加引号），故按「引号外首个箭头」切分对原路径与新路径字面含箭头的
    形态都成立；引号不配对等畸形行扫不出顶层箭头（返回 -1），由调用方
    按畸形处置。
    """
    i = 0
    n = len(path)
    while i < n:
        ch = path[i]
        if ch == '"':
            # 跳过引号包裹段：段内反斜杠连同后一字节整体跨过（转义序列）；
            # 遇不配对引号按行尾收口，不越界（外层 while i < n 兜住）。
            i += 1
            while i < n:
                if path[i] == "\\":
                    i += 2
                    continue
                if path[i] == '"':
                    break
                i += 1
            i += 1
            continue
        if path.startswith(" -> ", i):
            return i
        i += 1
    return -1


def _parse_porcelain_path(line: str) -> Optional[str]:
    """从 `git status --porcelain` 输出行提取文件路径。

    porcelain 固定格式为「两状态符 + 空格 + 原文路径」，路径从 line[3:] 起
    原样截取（可含空格）；不能按空白 split 取 parts[1]——含空格的路径会被
    截断失真（code-review item 27ad5869fb3f）。重命名/拷贝条目（R/C 状态）
    形如「XY orig -> new」，按引号包裹段之外的顶层分隔箭头分段取新路径
    （_find_top_arrow_index，code-review item 96d32d7496dd）；该切分仅对
    R/C 行生效——非 R/C 条目路径字面含 " -> "（空格字面必为引号形态）时
    整段 line[3:] 即路径，不切分、不按畸形丢弃（code-review item
    1227f8e2914f）。路径段以 '"'
    开头（C 风格引号形态，core.quotePath=false 亦只放开非 ASCII 高位字节）
    时做引号展开与反转义（_unquote_porcelain_path，code-review item
    663351d7a40a），其余路径原行为不变。行过短（无路径）、引号路径形态
    不合法或引号形态重命名行无顶层分隔箭头（畸形）返回 None。
    """
    if len(line) < 4:
        return None
    path = line[3:]
    if " -> " in path and ("R" in line[:2] or "C" in line[:2]):
        # 分隔箭头唯独 R/C 条目存在（porcelain v1「orig -> new」形态）；非
        # R/C 行（普通修改/未跟踪）路径字面含 " -> " 时（含空格字面必触发
        # C 风格加引号、引号配对完好，如 MM "a -> b.md"）箭头只是路径字面，
        # 整段 line[3:] 即路径，交由下方引号展开，不按畸形丢弃（code-review
        # item 1227f8e2914f：旧判定仅看行内含箭头，把这类合法行整体丢弃，
        # 不进 dirty_files 留痕）。
        # 取引号包裹段之外的顶层箭头分段（code-review item 96d32d7496dd）：
        # 旧 rsplit 取尾段只修了「原路径字面含箭头」形态（两侧各自独立加引号，
        # 如 R "a -> b" -> new），新路径字面含箭头（如 R orig -> "new -> x"）
        # 时 rsplit 会切进引号内的字面箭头，得到 x" 这类垃圾键，后续
        # full.is_file() 恒 False 被静默丢弃。
        arrow = _find_top_arrow_index(path)
        if arrow >= 0:
            path = path[arrow + 4:]
        elif '"' in path:
            # 含引号却扫不出顶层分隔箭头：引号不配对的畸形行，任何切法都
            # 得到失真键——WARNING 留痕后按「无路径」返回，不让失真键入
            # 快照（与 _unquote_porcelain_path 形态不合法的 fail-closed 口径
            # 一致）。
            _logger.warning(
                "_parse_porcelain_path: 引号形态重命名行无顶层分隔箭头"
                "（畸形行，按无路径丢弃）: %r",
                line,
            )
            return None
        else:
            # 无引号多箭头的防御兜底（真实 porcelain 输出对含空格路径必加
            # 引号，此形态不来自 git）：维持 rsplit 取尾段既有口径。
            path = path.rsplit(" -> ", 1)[-1]
    if path.startswith('"'):
        path = _unquote_porcelain_path(path)
    return path or None


# 脏文件指纹的单文件读入上限（code-review item 217147dfa18a）：dirty_files 仅
# 服务 _verify_snapshot 的 WARNING 留痕与「新增文件」去重（非硬门），旧实现对
# porcelain 列出的每个脏文件 read_bytes 全量读入算 md5，工作区存在大体积未跟踪
# 文件时派发与收工各全量重读一遍，同步阻塞线程做两轮无上界 IO/内存开销——
# 只读头部有限字节参与哈希，配合 stat 大小组成指纹，超限部分不再读入。
_DIRTY_HASH_MAX_BYTES = 1 << 20


def _hash_file_capped(path: Path, cap: int = _DIRTY_HASH_MAX_BYTES) -> Tuple[str, bool]:
    """分块读入文件头部（按 ``cap`` 截断）累积 md5，返回 ``(指纹, True)``。

    公共读入入口（code-review item d11b9a1e3ae2）：「分块读入、按上限截断、
    md5 累积」的循环此前在 _dirty_file_fingerprint 与 _spec_file_fingerprint
    各内联一份逐字同构副本，读入上限或分块大小调整须两处同步——收敛于此
    单源。指纹为 ``"{size}:{头部 md5}"``（截断路径恒降级口径，degraded=True）；
    读失败返回 ``(None, False)``，与两个调用方既有的静默降级口径一致。
    """
    try:
        size = path.stat().st_size
        h = hashlib.md5()
        with path.open("rb") as f:
            remaining = cap
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
        return f"{size}:{h.hexdigest()}", True
    except OSError:
        return None, False


def _snapshot_key_in_scope(rel: object, spec_name: str, *, dirty: bool) -> bool:
    """快照键归属校验（code-review item 6df4693778de），供 _verify_snapshot 的
    spec_files/dirty_files 两处循环复用（单源）。

    snapshot.json 与 STATE.md 同目录、同属人工可编辑的盘上本地数据（本仓威胁
    模型），键未校验即拼 ``project_root / rel`` 做存在性检查/读取——``../x``
    或绝对路径键会落到 SPEC 目录（乃至项目根）之外；spec_files 侧一条指向
    不存在路径的脏键即可触发「SPEC 目录内文件被删除」硬门误判，经
    _handle_review_failure 归 content 白耗重试预算至冻结转人工。判定按写侧
    不变量分两支：spec_files 恒为 ``spec/changes/<spec_name>/`` 内相对路径
    （_take_snapshot 对 spec_dir rglob 取 relative_to），dirty_files 恒为
    SPEC 目录外相对路径（同函数对 SPEC_CHANGES_PREFIX 前缀显式跳过）。非
    str、空串、含 ``..`` 成分、绝对路径、含 NUL 字节或不合写侧前缀的键一律
    非法，由调用方跳过并 WARNING 留痕，不让脏键参与比对。
    """
    if not isinstance(rel, str) or not rel:
        return False
    if "\x00" in rel:
        # 含 NUL 字节的键判非法（code-review item b8a1690318c7）：snapshot.json
        # 属人工可编辑盘上数据（与上方 ``..`` 守卫同一威胁模型），此类键穿过
        # 归属校验后 _verify_snapshot 对 spec_files 侧的 full.stat() 抛
        # ValueError（内嵌 NUL 非 OSError 子类，不被该处 except
        # FileNotFoundError/OSError 与 _check_write_boundary 仅捕 TypeError 的
        # 包装捕获），从 consume_review_result 对 _check_write_boundary 的裸
        # 调用点逃出 dispatch_review——本轮失败不进 _handle_review_failure
        # 分类、不递增尝试计数，锚点残留交 recovery 重派再烧一轮 LLM。对齐
        # repairs 路径侧既有 NUL 拒绝口径（fail-closed 跳过，键回显由调用方
        # WARNING 的 {rel!r} 转义，避免裸 NUL 进日志）。
        return False
    if ".." in rel.split("/"):
        return False
    if rel.startswith("/"):
        return False
    if dirty:
        return not rel.startswith(SPEC_CHANGES_PREFIX)
    return rel.startswith(SPEC_CHANGES_PREFIX + spec_name + "/")


def _dirty_file_fingerprint(path: Path) -> Optional[str]:
    """计算脏文件指纹 ``"{size}:{头部 md5}"``，读失败返回 None。

    对齐 _take_snapshot/_verify_snapshot 两侧既有的读失败降级口径（静默跳过，
    非硬门信号不因 IO 故障放大）；头部读取按 _DIRTY_HASH_MAX_BYTES 截断，分块
    读入避免大文件整体驻留内存（读入循环单源 _hash_file_capped，本函数恒走
    其截断路径）。大小入指纹使头部之外的增长/截断仍可被比对
    检出（同尺寸原地改写超出头部的部分不检出——dirty_files 本就非硬门，仅
    留痕信号，漏报可接受）。
    """
    fp, _ = _hash_file_capped(path)
    return fp


def _spec_file_fingerprint(path: Path) -> tuple:
    """计算 SPEC 目录文件指纹，返回 ``(指纹, 是否超限降级)``；读失败返回 (None, False)。

    code-review item 1088b71b2025：旧实现 _take_snapshot/_verify_snapshot 两侧
    对 SPEC 目录文件 read_bytes 全量读入算 md5，SPEC 目录被误放入大文件（二进制
    产物/日志）时派发与收工各同步全量重读一遍并整体驻留内存。小文件（复用
    _DIRTY_HASH_MAX_BYTES 同款读入上限）仍返回完整内容 md5——与既有快照的纯
    md5 格式完全一致，存量快照不失配；达到上限的大文件读入有界（分块截断），
    指纹退化为 ``"{size}:{头部 md5}"``，degraded=True 供调用方打 WARNING 留痕
    （硬门比对两侧同形即保持可比）。_take_snapshot 与 _verify_snapshot 必须同用
    本函数——指纹同形才可比；读失败对齐两侧既有降级口径（静默跳过）。大文件
    分块截断读入委托 _hash_file_capped（读入循环单源，code-review item
    d11b9a1e3ae2）。
    """
    try:
        if path.stat().st_size < _DIRTY_HASH_MAX_BYTES:
            # 小文件：与原实现逐字同款的全量读入纯 md5。
            return hashlib.md5(path.read_bytes()).hexdigest(), False
    except OSError:
        return None, False
    # 大文件：按 size 分流到公共截断读入入口，指纹 ``"{size}:{头部 md5}"``。
    return _hash_file_capped(path)

# ── infra 失败指纹（evo-run-failure-classification-circuitbreaker D1）──────
# 评审 API 批量失败（403 网关拒绝 / 402 余额不足 / 429 限流 / quota/budget 耗尽 /
# rate limit / provider 侧熔断信号 / CLI 进程级崩溃）同属 infra——链路级问题，
# 非 spec 内容问题。指纹匹配大小写不敏感；"Exit code: 1" 不得一律判 infra
# （评审器内容失败同样 exit 1），仅当退出码非 0/1（进程级崩溃）才归 infra。
_INFRA_FINGERPRINTS = (
    "quota",
    "budget",
    "余额",
    "insufficient balance",
    "rate limit",
    "provider circuit open",
    "provider chain exhausted",
    "model_chain_preflight_failed",
)
# 监督超时短语（code-review item 4b0176280b0a）：评审 run 被监督机制因超时或被判
# 停滞而杀时 reason 含以下短语——这类失败是「run 没跑完」而非 provider 侧链路故障，
# MUST NOT 判 infra。尤其 "extension budget exhausted" 含裸指纹 "budget"，会被
# _classify_run_failure 误判 infra → _handle_review_failure 清锚点且不递增
# _review_attempts，再死循环零成本复评、MAX_REVIEW_ATTEMPTS 冻结兜底失效。清单与
# budget.py:_is_exemptable_reason 的「不可豁免」分支逐一对应（该处同样把这几个
# 短语明确划为「监督超时、不可豁免」的非 infra 类），两处口径对齐。
_SUPERVISION_TIMEOUT_PHRASES = (
    "extension budget exhausted",
    "run timeout reached",
    "absolute_max_seconds cap reached",
    "stagnant",
)
# 数字类指纹（402/403/429）不做裸子串匹配（code-review item b4ce03fd99c4）：
# 失败原因文本任意位置出现这些数字（如路径 …-1403.md、行号 "line 4290"、
# exit code 14029）都会被误判 infra——不递增 _review_attempts、计入熔断计数，
# 真实 content 失败的重试预算被悄悄跳过。收紧为「两侧为分隔符」边界：
# 仅当数字串不邻接 ASCII 字母/数字/连字符/下划线（"HTTP 429"、"Error 403"、
# "402 余额不足"、"错误403"）才归 infra——封死 spec 名拼入 reason 的
# 连字符/下划线形态（fix-429-backoff / add-403-retry / fix_429_helper）误判穿透
# （code-review item 80d45b2a5087 / ecec53733c66）。不用 \w/\b——二者视 CJK 为
# word 字符，会漏掉中文紧邻数字的真实指纹，故字符类只收 ASCII 字母数字、连字符
# 与下划线（下划线与连字符同按分隔符语义处理）；路径分隔符 / 同入边界类
# （code-review item 0ac57a39d4bb：整词恰为路径段——失败文案内嵌
# spec/changes/<spec 名>/…、.fenix/spec-review/<spec 名>/… 或 …/403/… 这类段，
# 指纹两侧均为分隔符，原边界照样命中——run error 通路判 infra 不递增
# _review_attempts，MAX_REVIEW_ATTEMPTS 冻结兜底失效）。
_NUMERIC_INFRA_RE = re.compile(r"(?<![0-9A-Za-z_/-])(?:402|403|429)(?![0-9A-Za-z_/-])")
# 词形指纹（quota/budget/余额/rate limit 等）同样不做裸子串匹配（code-review
# item 489d6071b236）：失败原因文本常内嵌 spec 名或产物路径（如
# .fenix/spec-review/add-budget-widget/...、"结果文件读取失败: <spec 目录前缀>…"），
# spec 名含 budget/quota 词根的 content 类失败会被裸子串误判 infra——不递增
# _review_attempts、只清锚点，重试预算被跳过并持续计入熔断。复用
# _NUMERIC_INFRA_RE 的分隔符边界思路：字符类同款只收 ASCII 字母数字、连字符
# 与下划线（code-review item ecec53733c66：词根紧邻下划线的 quota_used 等
# 形态同按分隔符语义处理，不判 infra）；路径分隔符 / 同入边界类（code-review
# item 0ac57a39d4bb：整词恰为路径段——spec 名恰为 budget/quota 时失败文案内嵌
# .fenix/spec-review/<name>/… 或文案含 /403/ 段——两侧均为分隔符照样命中，
# run error 通路判 infra 不递增 _review_attempts，冻结兜底失效）
# （不用 \w/\b——二者视 CJK 为 word 字符，"402 余额不足" 这类中文紧邻形态
# 会漏判；数字串形态仍由 _NUMERIC_INFRA_RE 兜底命中）。"rate limit exceeded"、
# "quota exceeded" 等正常 infra 文案两侧为空格/标点，边界判定不受影响。
_INFRA_FINGERPRINT_RE = re.compile(
    r"(?<![0-9A-Za-z_/-])(?:"
    + "|".join(re.escape(fp) for fp in _INFRA_FINGERPRINTS)
    + r")(?![0-9A-Za-z_/-])"
)
# CLI 进程级崩溃：error 含 "Exit code: <N>" 且 N 非 0/1
_CLI_EXIT_CODE_RE = re.compile(r"Exit code:\s*(-?\d+)")

# 结构化归因的 infra 状态码集（evo-fix-spec-review-infra-attribution-bridge
# 1.3）：与 _NUMERIC_INFRA_RE 的数字词表同源（402 余额不足 / 403 网关拒绝 /
# 429 限流）。结构化字段（AgentRunResult.api_error_status）由 runner 层从
# result 事件挂载、随异常回填，不经 stderr 降噪——是降噪后文本指纹失效时
# 唯一可靠的供给瞬态归因来源；判定优先于文本词表（spec「优先消费结构化
# 归因，文本分类作为回退」）。
_STRUCTURED_INFRA_API_STATUS = frozenset((402, 403, 429))


# spec-review 打回理由结构化分类（add-pipeline-throughput-governance 5.1/5.2）
# 枚举固化：format=草稿结构/契约段/键名等可机械修复问题；substantive=方案、
# 场景覆盖、正确性等实质问题。缺字段/非法值按 unknown 兼容（存量结果零迁移、
# 不因缺该字段被判非法）；通过（approved/repaired）结果不要求该字段。
REJECTION_CLASS_WHITELIST = ("format", "substantive")


def normalize_rejection_class(raw) -> str:
    """rejection_class 归一化：合法枚举原样返回；缺失/非法值按 ``unknown`` 兼容。

    读侧 fail-open：历史打回结果无该字段时解析不失败、不告警升级，统计归入
    unknown 桶（add-pipeline-throughput-governance 5.2 存量零迁移）。
    """
    if not isinstance(raw, str):
        return "unknown"
    value = raw.strip().lower()
    return value if value in REJECTION_CLASS_WHITELIST else "unknown"


def rejection_class_stats(project_root) -> dict:
    """按 ``rejection_class`` 分桶统计打回结果（读侧数据层查询函数）。

    扫描 ``.fenix/spec-review/*/.fenix-run-result.json`` 中 ``status=rejected``
    的结果文件，按归一化分类分桶（format/substantive/unknown）。fail-open：
    单文件损坏跳过、MUST NOT 抛异常。返回形状两态（code-review item
    f2a745c96d9c）：目录缺失返回空 dict（无键）；目录存在恒为固定三键
    {format, substantive, unknown} 桶 dict（计数可为零）——调用方按桶键迭代
    或取占比时 MUST 同时兼容两形态。``format`` 桶占比用于评估「机械可预防
    打回」规模。
    """
    buckets = {"format": 0, "substantive": 0, "unknown": 0}
    base = Path(project_root) / ".fenix" / "spec-review"
    if not base.is_dir():
        return {}
    for path in base.glob("*/.fenix-run-result.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            continue
        if not isinstance(data, dict) or data.get("status") != "rejected":
            continue
        buckets[normalize_rejection_class(data.get("rejection_class"))] += 1
    return buckets


def _runner_result_gate(agent_runner):
    """评审结果硬门入口解析（code-review item 9e1197a61f51 契约化）。

    真实 AgentRunner 走公开别名 ``check_result_artifact``（显式契约：runner
    侧重构签名/语义时本文件调用点可被静态检查覆盖，不再依赖下划线私有成员
    构成的事实契约；别名经 ``self.<私有名>`` 委派，实例打桩继续生效）。测试
    替身（MagicMock 属性自动生成、手写 stub 按旧私有名打桩，无法甄别公开
    别名是否真实存在）回退私有名——缺失时 AttributeError 与既有形态一致。
    """
    if isinstance(agent_runner, AgentRunner):
        return agent_runner.check_result_artifact
    # [fenix-ignore:a75a03b14717] 公开别名打桩尚未全仓铺开（多处手写 stub/MagicMock 仍按私有名打桩），删回退分支会破坏既有 stub 测试且迁移超出本文件可改边界
    return agent_runner._check_agent_result_artifact


def _runner_salvage_hook(agent_runner):
    """评审结果捞回入口解析（code-review item 9e1197a61f51 契约化）。

    分流口径同 ``_runner_result_gate``；回退分支保留 ``getattr(..., None)``
    容忍（CLI 形态 agent_runner=None 与不及格替身均返回 None，由调用方
    ``callable`` 判定跳过——沿用旧口径不改变行为）。
    """
    if isinstance(agent_runner, AgentRunner):
        return agent_runner.salvage_spec_review_result
    return getattr(agent_runner, "_salvage_spec_review_result", None)


class SpecReviewManager:
    """评审管理器：负责评审 run 的派发、结果消费、边界校验、重试与恢复。"""

    def __init__(
        self,
        project_root: Path,
        state_machine,
        agent_runner: AgentRunner,
        pm_engine,
        config: dict,
        logger=None,
    ):
        self.project_root = project_root
        self.state_machine = state_machine
        self.agent_runner = agent_runner
        self.pm_engine = pm_engine
        self.config = config
        # logger 缺省时兜底 _NullLogger（同 state_machine/verify_engine 先例）：
        # 本类日志调用均为 (component, message) 两位置参数形态，若兜底 stdlib
        # Logger，首参会被当格式串（"spec_review" % msg）致日志错乱或被
        # handleError 吞掉——模块级 _logger 仅供本文件 stdlib %s 风格调用。
        self.logger = logger if logger is not None else _NullLogger()

    # ── 评审派发 ────────────────────────────────────────────────

    def dispatch_review(self, spec_name: str) -> bool:
        """为指定 SPEC 派发一次评审 run，并在其收工后机械收口。

        本方法是评审的**唯一派发收口点**，「锚点落盘 → 快照 → 阻塞执行 → 消费结果」
        四步全在此闭合（评审门禁接线修复）：

        - **锚点（``reviewer_run``）在 run 启动之前写入**。``run_spec_review`` 为同步
          阻塞（分钟级）；若沿用「run 收工后才写锚点」的旧序，阻塞期间第二条派发通道
          （event_bus 轮询与 ``_on_spec_drafted`` 直调各一）读到锚点为空会再派一次，
          两个评审 Agent 并发改写同一 SPEC 目录（并发写者事故）。
        - **run 收工后立即 ``consume_review_result`` 收口**（approved/repaired → ready、
          rejected → blocked）。此前该消费点在全部生产路径上零调用——评审结果写盘后
          无人读，SPEC 永久停在 reviewing，随 daemon 重启被反复重派。

        Returns: True 表示评审 run 已执行收工；False 表示被拒或 run 执行失败。
        """
        # spec 名路径安全校验（code-review item 8783bd5dca37）：STATE.md 为人工
        # 可编辑数据源（spec_integrity bf17492bd055 同款威胁模型），含 ``..``/
        # 路径分隔符的名字会被下方快照目录拼装（.fenix/spec-review/<spec_name>，
        # mkdir parents=True 逐级越界建目录）、结果文件读写与 _check_write_
        # boundary 的 allowed_dir 拼装直接内插——越界读写 .fenix/spec-review
        # 之外的文件。复用 spec_integrity 既有白名单（合法 kebab 名恒通过），
        # 非法名记 WARNING 拒派，与既有早退分支同形态 return False。
        if not _is_safe_spec_name(spec_name):
            self.logger.warning(
                "spec_review",
                f"spec 名含非法路径成分，拒派评审: {spec_name!r}",
            )
            return False
        # 链路级熔断短路（evo-run-failure-classification-circuitbreaker D2）：
        # spec-review 链路熔断窗口内直接返回不派发；冷却到期自动恢复重试。
        breaker = getattr(self.pm_engine, "infra_breaker", None)
        if breaker is not None:
            # 熔断判定异常 fail-closed 拒派（code-review item 85629a9b4db3）：
            # 与下方 reviewer_in_flight 同款收口——替身缺成员/门面转发断链/
            # 瞬态 IO 时异常若逃出 dispatch_review，不进 _classify_run_failure
            # 也不递增 _review_attempts；评审自身派发宁可不发。
            try:
                cond = breaker.condition("spec-review")
                if cond == "broken":
                    remaining = breaker.cooldown_remaining("spec-review")
                    self.logger.info(
                        "spec_review",
                        f"评审派发熔断短路: {spec_name}，冷却剩余 {remaining}s",
                    )
                    return False
                if cond == "recovered":
                    # 冷却到期自动恢复：落恢复 SIGNAL 记录（D3）
                    self.pm_engine._emit_infra_breaker_event(
                        "recovered", spec_name, "", breaker.get_state("spec-review")
                    )
            except Exception as e:
                self.logger.warning(
                    "spec_review",
                    f"熔断状态判定异常 '{spec_name}'（fail-closed 拒派）: {e}",
                )
                return False
        # 防重派（fix-spec-review-blocking-dispatch 2.4 改口径）：
        # ① ``_active_reviews`` 命中 → 拒绝：覆盖「条目已出队、锚点尚未落盘」
        #    的窗口。异步化后本入口只由 worker（``_run_spec_review_worker``）
        #    调用——worker 在调用前已释放本次登记（释放时点 ≤ 锚点落盘，
        #    design D4 重入安全性），故本判据主要防御其它并发直调通道。
        # ② 锚点非空 → MUST 经 ``reviewer_in_flight`` 取**在飞结论**：
        #    ``in_flight == True`` 拒派；仅 ``reason == "stale"``（陈旧锚点，
        #    run 已终态）才清锚点后继续。MUST NOT 按「锚点非空」直接自清——
        #    ``_should_defer_for_reviewer`` 的判定异常分支为 fail-open
        #    ``(False, None)``，直接自清会在评审仍在跑时放行并发派发。
        #    判定异常 fail-closed 拒派（记 WARNING，recovery 兜底）——评审
        #    自身派发宁可不发，与实现派发侧的 fail-open 取相反保守方向。
        # 重入保护：content 失败重试入队（``_handle_review_failure`` 清锚点后
        # 重新入队 → 新 worker）进入本入口时 ``_active_reviews`` 已被
        # ``_run_spec_review_worker`` 释放、锚点已被收口路径清除——两者皆空
        # 放行，评审不被自己挡住（spec-review-recovery spec Scenario「续
        # attempt 不被自身在飞登记否决」）。
        pm_engine = self.pm_engine
        if pm_engine is not None:
            # 判定异常 fail-closed 拒派（code-review item 85629a9b4db3）：与
            # 下方 reviewer_in_flight 同款收口，避免替身/门面断链异常逃出
            # dispatch_review 绕过尝试计数；与防重派判据同型入口口径统一。
            try:
                in_flight = pm_engine.is_review_in_flight(spec_name)
            except Exception as e:
                self.logger.warning(
                    "spec_review",
                    f"评审队列在飞判定异常 '{spec_name}'（fail-closed 拒派）: {e}",
                )
                return False
            if in_flight:
                self.logger.info(
                    "spec_review", f"评审条目已在飞（队列/未收口）: {spec_name}"
                )
                return False
        entry = self.state_machine.read_one(spec_name)
        if not entry:
            self.logger.warning("spec_review", f"SPEC 不存在: {spec_name}")
            return False
        reviewer_run = entry.get("reviewer_run")
        if reviewer_run:
            try:
                in_flight, reason = self.agent_runner.reviewer_in_flight(
                    spec_name, reviewer_run
                )
            except Exception as e:
                # 判定异常 fail-closed 拒派（不自行清锚点）
                self.logger.warning(
                    "spec_review",
                    f"在飞评审判定异常 '{spec_name}'（fail-closed 拒派）: {e}",
                )
                return False
            if in_flight:
                self.logger.info("spec_review", f"已有在飞评审 run: {spec_name}")
                return False
            if reason == "stale":
                self.logger.warning(
                    "spec_review",
                    f"陈旧评审锚点（run 已终态）清理后继续派发: "
                    f"{spec_name} run={reviewer_run}",
                )
                self.state_machine.update_spec(spec_name, {"reviewer_run": None})
        # 检查评审尝试次数
        # 尝试计数类型守卫（code-review item 16a16fb0b8be）：STATE 被外部写
        # 成 .inf/1e400 形态 float 时 int(inf) 抛 OverflowError（int(nan)
        # 才是 ValueError），异常逃出 dispatch_review 中断评审派发收口；脏
        # 值持久在 STATE 时 recovery 的 reviewing 分支每轮重拾重派每轮同
        # 败，MAX_REVIEW_ATTEMPTS 冻结兜底永不触达，spec 永久卡 reviewing。
        # 补捕回 0（重新计数），与 _content_retry_backoff_seconds（item
        # 851ba3eeed41）、recovery due 守卫及 infra_breaker.threshold（item
        # 8c2855513307）的 OverflowError 补捕同口径。
        try:
            attempts = int(entry.get("_review_attempts", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            attempts = 0
        if attempts >= MAX_REVIEW_ATTEMPTS:
            # 耗尽即转冻结转人工（fix-blocked-freeze-classification 2.2）：
            # freeze_for_human「冻结 + 告警」成对入口，组装收口在
            # _freeze_for_review_exhaustion（code-review item dfe9f3032d06），
            # 本站文案差异经参数传入。
            self._freeze_for_review_exhaustion(
                spec_name,
                entry,
                error_reason=f"评审尝试已达上限（{MAX_REVIEW_ATTEMPTS}）",
                description=(
                    f"'{spec_name}' 评审尝试已达上限（{MAX_REVIEW_ATTEMPTS}），"
                    "评审器连续失败，需人工排查（模型链/配置问题）"
                ),
                recommended_action=(
                    "人工排查评审链路（模型链/配置/结果硬门）；排查后经 "
                    "dashboard/CLI 解冻——解冻恢复原状态 reviewing，daemon "
                    "自动重派评审；或直接撤销该 spec"
                ),
                evidence_tail=f"attempts={MAX_REVIEW_ATTEMPTS}",
            )
            return False

        # ① 锚点先落盘：预生成 run_id，保证 STATE 里的 reviewer_run 与实际 run 一致
        # 随机中缀（code-review item 08fa550ac034）：秒级时间戳在 content 失败
        # 重派（review.content_retry_delay_seconds=0 即立即入队）同秒收口再派发
        # 时会生成与上一轮逐字相同的 run_id，下游以整串 run_id 作锚点/salvage/
        # 在飞关联键，同 id 复用会把上一轮终态 run 的转录/存活状态误关联到本轮。
        # 随机段 MUST 放在 epoch 尾段**之前**：_artifact_landed_valid 的回落
        # 锚点解析按 ``rsplit("-", 1)[-1].isdigit()`` 取尾段秒级 epoch（见该
        # 方法锚点回落解析段），尾段若被非数字后缀占据会让解析静默失效、产物
        # mtime 新鲜度校验被跳过。
        run_id = f"spec-review-{spec_name}-{uuid.uuid4().hex[:6]}-{int(time.time())}"
        # 锚点写失败不派发（code-review item d442f44edd9d）：update_spec 返回
        # False 即锚点未落盘（条目已被并发删除），照旧派发会把分钟级评审 run
        # 的结果整份丢在 consume_review_result 的空锚点拒收上（下轮 recovery
        # 重派再烧一次 LLM）且本方法仍 return True 谎报已收工——把 token 浪费
        # 与假成功挡在派发前。磁盘满/IO 错误在 STATE 原子写路径表现为 OSError
        # 抛出，按快照段落同款 WARNING 口径收口（原子写失败 STATE 未变，锚点
        # 无半写残余，无需清理动作）。
        try:
            anchor_written = self.state_machine.update_spec(
                spec_name, {"reviewer_run": run_id}
            )
        except OSError as e:
            self.logger.warning("spec_review", f"评审锚点写入失败: {spec_name}: {e}")
            return False
        if not anchor_written:
            self.logger.warning(
                "spec_review",
                f"评审锚点写入失败（SPEC 不存在，不派发评审 run）: {spec_name}",
            )
            return False

        # ② 派发前快照（写入边界校验的基线）
        # 快照扫描同纳入异常收口（code-review item 2ca3b606537f）：锚点已在上方
        # ① 落盘，而 _take_snapshot 内 spec_dir.rglob('*') 未包异常（pathlib 扫描
        # 只吞 PermissionError，SPEC 目录在 is_dir 与 rglob 之间被竞态删除时
        # FileNotFoundError 会向外传播）——异常逃出本方法即留下「锚点已落盘、
        # run 未派发」残余，与下方 ③ 自述「派发异常须收口锚点、不得留残余」
        # 不变量相悖。降级为空快照继续派发：消费侧对空 spec_files 的比对为空集
        # （_load_snapshot_or_none 对基线缺失同款跳过比对口径），删除检测随之
        # 失效一轮，属可接受降级；stale 锚点由入口 300-321 行段自愈兜底。
        try:
            snapshot = self._take_snapshot(spec_name)
        except OSError as e:
            self.logger.warning("spec_review", f"快照扫描失败: {spec_name}: {e}")
            snapshot = {"spec_files": {}, "dirty_files": {}}
        snapshot_dir = self.project_root / ".fenix" / "spec-review" / spec_name
        snapshot_path = snapshot_dir / "snapshot.json"
        try:
            # mkdir 同入 try（code-review item 26df83a3df5c）：.fenix/spec-review
            # 不可写（磁盘满/权限）时 OSError 与下方快照写入同口径 WARNING 降级，
            # 不逃出本方法留下「锚点已落盘、run 未派发」的残余（派发异常须收口
            # 锚点、不得留残余的不变量，见下方 ③ 的注释自述）。
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            # 原子写（tempfile + os.replace，同 engine._write_impl_result_snapshot
            # 手法，code-review item f851cefd6aa4）：快照是写入边界校验（SPEC 目录
            # 删除比对）的唯一基线，旧实现直接 write_text，进程中途崩溃/磁盘满会留
            # 下截断 JSON——下游 _check_write_boundary 读失败仅 WARNING 降级、本轮
            # 删除检测静默失效。
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".snapshot.{spec_name}.",
                suffix=".tmp",
                dir=str(snapshot_dir),
            )
            tmp_path = Path(tmp_name)
            # fdopen 失败路径显式接管（同 scenarios.write_scenarios_array /
            # judge_files.save_attribution 的 cbb57806fbfd 口径，code-review item
            # 8d3d45a9b9ab）：with 的 close 只在 fdopen 成功后才生效，fdopen 自身
            # 抛错（fd 非法等罕见路径）时裸 fd 无人关闭，长驻 daemon 进程下泄漏
            # 累积——f 为 None 时兜底 os.close 并吞 OSError。
            f = None
            try:
                try:
                    f = os.fdopen(fd, "w", encoding="utf-8")
                    json.dump(snapshot, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    if f is not None:
                        f.close()
                    else:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                os.replace(str(tmp_path), str(snapshot_path))
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
        except OSError as e:
            # 快照落盘失败须使旧基线失效（code-review item 98b1b56b1eca）：磁盘
            # 残留的上一轮 snapshot.json 会被 _check_write_boundary /
            # _artifact_landed_valid 经 _load_snapshot_or_none 当本轮基线加载
            # （无归属/新鲜度校验），SPEC 目录两轮间有变化时遭陈旧哈希误判
            # （repaired 轮误报「repairs 未实际改动」硬门拦截、或误报 SPEC 内
            # 文件被删除），一次瞬态 IO 故障被放大为重试耗尽冻结转人工。消费侧
            # 对基线缺失已按「跳过比对」降级（_load_snapshot_or_none 对文件不
            # 存在返回 (None, None, None)），删除不制造新失败面；尽力删除即可
            # （mkdir 失败的同因权限场景下删不动属预期，吞 OSError 不掩盖原
            # WARNING；os.replace 成功路径不会进本分支，基线不误删）。
            try:
                snapshot_path.unlink()
            except OSError:
                pass
            self.logger.warning("spec_review", f"快照保存失败: {spec_name}: {e}")

        # ③ 阻塞执行评审 run（正常收工或异常后返回）
        attempt_started_at = time.time()
        result = None  # 异常路径下不绑定（修复验证轮 BUG：UnboundLocalError）
        try:
            result = self.agent_runner.run_spec_review(spec_name, run_id=run_id)
            # `is True` 严格等值（对齐下方 frozen_terminated 先例，code-review
            # item c37e6817f7e5）：MagicMock 等替身在属性访问时自动生成 truthy
            # 子对象，裸布尔会把失败 run 误判成功、绕过 ③0-③ 的失败分类与重试
            # 递增；生产结果 AgentRunResult.success 为显式 bool，不受影响。
            run_ok = getattr(result, "success", False) is True
            run_err = getattr(result, "error", None)
        except Exception as e:  # noqa: BLE001 — 派发异常须收口锚点，不得留残余
            run_ok, run_err = False, str(e)
        if not run_ok:
            # evo-add-review-failure-attribution 1.3：失败行归因括注——形态对齐
            # code-fix 车道（maintenance_runs.py 括注结构与 stderr_tail 位置），
            # 键名用 api_error_status 而非 code-fix 的 api_timeout（评审车道无
            # salvage 语义）。素材读失败结果的结构化字段（runner 桥接 1.1 从
            # 异常回填）；result 为 None 的异常子路径（run_spec_review 抛异常，
            # 上方 429-430）无结构化字段可读，三元全空整体省略不添噪。
            # 属性读回按严格形态校验（与下方 frozen_terminated 的 `is True`
            # 同款纪律）：MagicMock 等替身结果在属性访问时自动生成 truthy
            # 子对象，非预期形态一律按缺省处理，防替身 repr 里的十六进制
            # 地址段被误当归因。
            _api_err = getattr(result, "api_error_status", None)
            if isinstance(_api_err, bool) or not isinstance(_api_err, (int, str)):
                _api_err = None
            _exit_code = getattr(result, "exit_code", None)
            if isinstance(_exit_code, bool) or not isinstance(_exit_code, int):
                _exit_code = None
            _stderr_tail = getattr(result, "stderr_tail", None)
            if not isinstance(_stderr_tail, str):
                _stderr_tail = ""
            _attribution = ""
            if _api_err is not None or _exit_code is not None or _stderr_tail:
                _attribution = (
                    f" [api_error_status={_api_err} exit_code={_exit_code}"
                    + (f" stderr_tail: {_stderr_tail}" if _stderr_tail else "")
                    + "]"
                )
            self.logger.error(
                "spec_review",
                f"评审 run 执行失败: {spec_name}: {run_err}{_attribution}",
            )

            # ③0 add-freeze-stop-inflight-agents 3.5：冻结终止在失败分类之前拦截——
            # 评审 run 因 spec 冻结被终止（frozen_terminated=True）：写
            # _frozen_hold 标记、保持 reviewing、不重派、不递增 _review_attempts、
            # 不触发熔断。MUST NOT 走 _classify_run_failure 的 content/infra
            # 分支（_INFRA_FINGERPRINTS 含 "rate limit" 等指纹、数字指纹
            # 402/403/429 同归 infra，评审 run 的限流/配额类失败重试会被误判
            # infra 而递增计数/熔断）。
            # 判定用 `is True` 严格等值（修复验证轮 BUG）：MagicMock 等替身
            # 在属性访问时自动生成 truthy 子对象，`if getattr(...)` 裸布尔会把
            # 非冻结的替身结果误判为冻结终止、跳过重试递增——生产结果
            # AgentRunResult.frozen_terminated 为显式 bool，严格等值判定不受影响。
            if result is not None and getattr(result, "frozen_terminated", False) is True:
                rev_err = getattr(result, "error", None) or run_err or ""
                frozen_err = (
                    f"评审 run 因 spec 冻结被终止（进度已保全，解冻后续做）"
                    f"{': ' + rev_err if rev_err else ''}"
                )
                # 写点守卫（对齐 queue/fast_track/repair_lane 同族冻结 hold-state 守卫）：瞬时 IO 异常不得逃入 worker 兜底收口覆写冻结 error。
                try:
                    self.state_machine.mark_frozen_hold(spec_name, frozen_err)
                except Exception as fz_e:  # noqa: BLE001 —— 写失败不放大为 worker 兜底收口
                    self.logger.warning(
                        "spec_review",
                        f"冻结 hold-state 写入失败 '{spec_name}'"
                        f"（保留冻结现场早退，不落入 worker 兜底收口）: "
                        f"{type(fz_e).__name__}: {fz_e}",
                    )
                    return False
                self.logger.warning(
                    "spec_review",
                    f"评审 run 因 spec 冻结被终止 — hold-state '{spec_name}'"
                    f"（保持 reviewing，不重派）: {frozen_err}",
                )
                return False

            # ① 结果捞回（run 失败时尝试从转录代写落盘，避免白烧重试）
            # 公开契约解析（code-review item 9e1197a61f51）：不再直取 runner
            # 下划线私有成员形成隐式耦合。
            salvage = _runner_salvage_hook(self.agent_runner)
            if callable(salvage):
                try:
                    salvage(spec_name, run_id)
                except Exception as e:  # noqa: BLE001 — 捞回失败不得阻断判定
                    self.logger.warning("spec_review", f"结果捞回异常: {spec_name}: {e}")

            # ② 产物优先判定（D1）：产物已合法落盘 → 按产物消费，exit code 失败仅
            #    降级 warning 日志留痕，不递增 _review_attempts、不重派
            # 判定异常收口（code-review item 2cdb07ac8761）：_artifact_landed_valid
            # 内锚点回落段的 read_one 原只捕 (TypeError, ValueError)，STATE.md 瞬态
            # IO 异常（OSError 族）会从直调点一路逃出 dispatch_review——本轮失败
            # 不分类、不递增尝试（回落段与 _classify_run_failure 的包装已扩收
            # OSError，code-review item 32b013ebd887）。按 (False, None) 降级走既有
            # _handle_review_failure 重试语义（对齐 _classify_run_failure 调用同
            # 方法的宽包装口径）。
            try:
                artifact_ok, artifact_data = self._artifact_landed_valid(
                    spec_name, run_started_at=attempt_started_at
                )
            except Exception as e:  # noqa: BLE001 — 判定异常按产物不合法降级，不逃出本方法
                artifact_ok, artifact_data = False, None
                self.logger.warning(
                    "spec_review",
                    f"产物落盘判定异常（按产物不合法降级走重试语义）: {spec_name}: {e}",
                )
            if artifact_ok:
                self.logger.warning(
                    "spec_review",
                    f"评审 run exit code 失败但产物已落盘，优先按产物消费"
                    f"（error={run_err}）: {spec_name}",
                )
                # 消费失败留痕（code-review item 010d33da308c）：与主路径
                # （④ 机械收口段）同口径——consume_review_result 在「SPEC
                # 条目已被删除」或「reviewer_run 锚点已被并发清除为空」时
                # 静默 return False，产物优先路径下合法评审产物已落盘但
                # 无人消费，spec 停在 reviewing 由 recovery 重派再烧一轮
                # LLM。补 WARNING 使「结果在但消费被跳过」可从组件日志
                # 直接定位。返回值语义不变：仍按产物消费收工（True）。
                consumed = self.consume_review_result(
                    spec_name, run_started_at=attempt_started_at
                )
                if not consumed:
                    self.logger.warning(
                        "spec_review",
                        f"产物优先路径消费失败（结果已落盘但未消费）: {spec_name} "
                        f"result={spec_review_result_path(self.project_root, spec_name)}；"
                        "子因：SPEC 条目已被删除，或 reviewer_run 锚点已被并发清除为空",
                    )
                return True

            # ③ 产物不合法 → 走既有重试语义（attempt 递增）
            # 结构化归因随结果透传（evo-fix-spec-review-infra-attribution-bridge
            # 1.3）：run 失败结果可能携带 api_error_status / conn_error（runner
            # catch-all 从异常回填），分类层优先消费——异常路径 result=None 时
            # getattr 缺省 None，自然回退文本分类。
            # run_started_at 与上方 _artifact_landed_valid 共用同一强锚点
            # （code-review item 1893aa06aaa7）：本路径恒传 attempt_started_at，
            # artifact 分支回流消费经 run_started_at 透传保留 mtime 新鲜度
            # 校验（_handle_review_failure → consume_review_result）；仅
            # run_started_at=None 的直调/测试形态跳过校验，届时分类器内
            # artifact 复查回落 reviewer_run 尾段 epoch（早于
            # attempt_started_at，判据更宽松）。
            self._handle_review_failure(
                spec_name, f"评审 run 执行失败: {run_err}{_attribution}",
                run_started_at=attempt_started_at,
                api_error_status=getattr(result, "api_error_status", None),
                conn_error=getattr(result, "conn_error", None),
            )
            return False
        self.logger.info("spec_review", f"评审 run 已收工: {spec_name} run_id={run_id}")
        # evo-add-review-failure-attribution 2.2（design D3）：评审 run 跑通即
        # 「链路证明可用」——成功收工路径清零连续 infra 失败计数，恢复
        # 「连续 ≥3 次」语义（陈旧跨周计数不再凭一次真实失败误触熔断）。
        # 落点在 consume 之前：run 跑通但产物不合法、走 content 类重试的分支
        # 同样经过此处——产物质量类失败不影响 infra 计数。熔断短路期间未
        # 实际派发的尝试（dispatch_review 入口 condition()=="broken" 直接
        # 返回）到不了本行，不计成功。
        _breaker = getattr(self.pm_engine, "infra_breaker", None)
        if _breaker is not None:
            _breaker.record_success("spec-review")

        # ③b 结果捞回（2026-09-15 事故修复）：评审 run 正常收工但从未调用 Write，
        # 把结果 JSON 当正文 fenced 代码块吐出。此处从转录代写落盘，避免整轮白烧
        # 重试。抽不出/已存在时不动作，交下方硬门按既有语义处理。
        salvage = _runner_salvage_hook(self.agent_runner)
        if callable(salvage):
            try:
                salvage(spec_name, run_id)
            except Exception as e:  # noqa: BLE001 — 捞回失败不得阻断收口
                self.logger.warning("spec_review", f"结果捞回异常: {spec_name}: {e}")

        # ④ 机械收口：结果缺失/越界由 _handle_review_failure 重试（保持既有语义）
        consumed = self.consume_review_result(spec_name, run_started_at=attempt_started_at)
        if not consumed:
            # 消费失败留痕（code-review item 739073d8c354）：consume_review_result
            # 在「SPEC 条目已被删除」或「reviewer_run 锚点已被并发清除为空」时
            # 静默 return False——合法结果文件已落盘但无人消费，spec 停在
            # reviewing 由 recovery 重派再烧一轮 LLM。此处补 WARNING 使
            # 「结果在但消费被跳过」可从组件日志直接定位（与同方法其余
            # 失败面的 WARNING 口径一致）。返回值语义不变：仍报告评审 run
            # 已执行收工（True）。
            self.logger.warning(
                "spec_review",
                f"评审结果消费失败（结果已落盘但未消费）: {spec_name} "
                f"result={spec_review_result_path(self.project_root, spec_name)}；"
                "子因：SPEC 条目已被删除，或 reviewer_run 锚点已被并发清除为空",
            )
        return True

    # ── 评审结果消费 ────────────────────────────────────────────

    def consume_review_result(
        self, spec_name: str, run_started_at: Optional[float] = None
    ) -> bool:
        """消费评审结果：校验结果硬门与写入边界，按 status 机械收口。

        Args:
            run_started_at: 本轮 attempt 的启动 epoch 秒（供结果文件 mtime 新鲜度
                校验，防上轮残留合法文件替本轮放行——fix-verdict-read-failclosed
                D2 同款）。None 时跳过新鲜度校验（直调/测试兼容）。

        Returns: True 表示消费成功（状态已变更），False 表示消费失败（需重试）。
        """
        entry = self.state_machine.read_one(spec_name)
        if not entry:
            return False
        run_id = entry.get("reviewer_run")
        if not run_id:
            return False

        # 结果硬门校验（复用 _check_agent_result_artifact，spec-review 分支
        # 2026-09-15 已真接线：缺失/空/非白名单 status/陈旧 mtime 均由此拦截）
        # agent_runner 为 None 的 CLI 场景无硬门可复用：与 re_review/复评入队
        # 的 None 降级口径对齐，fail-closed 按硬门失败收口，不裸取属性抛
        # AttributeError 逃出评审收口（code-review item 79306fe3541e）；
        # allow_artifact=False 禁 artifact 回流——回流会递归回本方法再撞同一
        # None 守卫（4b9f59b8717f 同款防递归口径）。
        if self.agent_runner is None:
            err = "agent_runner 未注入（CLI 形态），结果硬门校验不可用"
            self.logger.warning("spec_review", f"结果硬门校验失败: {spec_name}: {err}")
            # content_failure=True（code-review item f74f38902c71）：本方法全部
            # 失败收口通道统一同参形态（allow_artifact=False + run_started_at +
            # content_failure=True）——该文案为本模块自产、不经 run error 通路
            # 携带结构化归因，恒归 content 走重试预算。
            self._handle_review_failure(
                spec_name, err, allow_artifact=False, run_started_at=run_started_at,
                content_failure=True,
            )
            return False
        # 公开契约调用（code-review item 9e1197a61f51）：硬门入口经
        # _runner_result_gate 解析，不再直取 runner 下划线私有方法。
        # 硬门入口异常收口（code-review item 02a009f51047）：同方法其余失败面
        # （结果文件读取/JSON 解析/顶层非对象/写入边界）均收口进
        # _handle_review_failure，硬门调用自身若在 runner 未覆盖路径抛出未预期
        # 异常（瞬态 IO 等）会逃出本方法——锚点保留、不递增尝试、不排重试。
        # 按硬门校验失败同款收口：allow_artifact=False + content_failure=True
        # 恒归 content 走重试预算——分类器不回读产物（spec_name=None）、content
        # 分支只入队重试，不存在「gate 异常 → 分类 → 回读产物 → 再进 gate」的
        # 递归路径（4b9f59b8717f 同形防递归口径，与下方 err 非空分支同参形态）。
        try:
            err = _runner_result_gate(self.agent_runner)(
                spec_name, "spec-review", run_started_at=run_started_at
            )
        except Exception as e:  # noqa: BLE001 — 硬门异常按失败分类收口，不逃出
            err = f"结果硬门校验异常: {type(e).__name__}: {e}"
            self.logger.warning("spec_review", f"结果硬门校验失败: {spec_name}: {err}")
            self._handle_review_failure(
                spec_name, err, allow_artifact=False, run_started_at=run_started_at,
                content_failure=True,
            )
            return False
        if err is not None:
            self.logger.warning("spec_review", f"结果硬门校验失败: {spec_name}: {err}")
            # allow_artifact=False（code-review item 6aca929144e4）：硬门失败本身
            # 已判定产物不可信，artifact 回流无增益；且分类器 _artifact_landed_valid
            # 与 runner 硬门 _check_agent_result_artifact 是两套独立实现，判据
            # 分歧时回流会走 artifact 分类 → 再次 consume → 再次硬门失败 → 无限
            # 递归（4b9f59b8717f 同形防递归口径，与上下两个失败分支同参形态）。
            # content_failure=True（code-review item 4a086cfce2e9）：硬门文案内嵌
            # 产物 status/解析器行号/产物路径（如 "status='429' 不在白名单"），
            # 不可按文本指纹判 infra——硬门失败是产物落盘/格式/取值问题，恒归
            # content 走重试预算。
            self._handle_review_failure(
                spec_name, err, allow_artifact=False, run_started_at=run_started_at,
                content_failure=True,
            )
            return False

        # 读取结果文件
        result_path = spec_review_result_path(self.project_root, spec_name)
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as e:
            # UnicodeDecodeError 非 OSError 子类（与本文件既有同族收口一致，
            # code-review item f818a54f3297）：非 UTF-8/多字节中截断的结果文件
            # 按读取失败走 _handle_review_failure 的分类/重试/冻结收口，不逃出
            # 本方法。
            self.logger.warning("spec_review", f"结果文件读取失败: {spec_name}: {e}")
            # content_failure=True（code-review item 4a086cfce2e9）：异常文案内嵌
            # JSON 解析器行号（"Expecting value: line 429 column 3"），行号随产物
            # 内容变化，不得按文本指纹判 infra。
            # allow_artifact=False + run_started_at（code-review item f74f38902c71）：
            # 与兄弟通道统一同参形态——文件刚读取失败，artifact 复查无增益
            # （_artifact_landed_valid 同样要读该文件），回流反而经
            # run_started_at=None 跳过 mtime 新鲜度校验。
            self._handle_review_failure(
                spec_name, f"结果文件读取失败: {e}", allow_artifact=False,
                run_started_at=run_started_at, content_failure=True,
            )
            return False

        # 顶层非对象守卫（code-review item cbcc18af7f36）：json.loads 成功不代表
        # 产物是对象——data 为 []/123/字符串等合法 JSON 非对象时，下方
        # _check_write_boundary 的 review_data.get(...) 与 data.get("status") 会
        # 抛 AttributeError 逃出本方法，绕过 _handle_review_failure 的分类/重试/
        # 冻结收口。按「结果文件读取失败」同款 content 收口（与
        # _load_snapshot_or_none 的「快照非 JSON 对象」归一先例同口径）。
        if not isinstance(data, dict):
            err = f"结果文件顶层非 JSON 对象: {type(data).__name__}"
            self.logger.warning("spec_review", f"结果文件读取失败: {spec_name}: {err}")
            # allow_artifact=False + run_started_at（code-review item f74f38902c71）：
            # 同参形态统一，与上方读取失败通道同款理由——非对象产物在 artifact
            # 复查处同样不合法，回流无增益且丢失 mtime 新鲜度强锚点。
            self._handle_review_failure(
                spec_name, err, allow_artifact=False,
                run_started_at=run_started_at, content_failure=True,
            )
            return False

        # 写入边界校验。MUST NOT 再走 artifact 分类（code-review item 4b9f59b8717f）：
        # 边界错误（approved 带 repairs / repaired 无 repairs / repairs 路径非法）
        # 的产物在 `_artifact_landed_valid` 眼里是**合法**的（它只看文件可解析 +
        # status 白名单 + mtime + 快照一致性，不看 repairs 与 status 的一致性），
        # 故旧实现会判 artifact → 再次 consume_review_result → 再次命中同一（未被
        # 修正的）边界错误 → 无限递归，最终 RecursionError 被 worker 捕获后重新入队
        # 退化为活锁。显式 forbade_artifact + 透传 run_started_at（旧实现顺带跳过
        # mtime 新鲜度校验）。
        boundary_err = self._check_write_boundary(spec_name, data)
        if boundary_err:
            self.logger.warning("spec_review", f"写入边界校验失败: {spec_name}: {boundary_err}")
            # content_failure=True（code-review item 9cdd0d2fe972）：边界错误文案
            # 内嵌 LLM 产出的不可信内容（repairs 路径回显 / 非对象元素 {repair!r} /
            # repairs 指向文件清单等），垃圾 repairs（如裸字符串 "429"、"rate limit"
            # 词形）会被文本指纹误判 infra——不递增 _review_attempts、只清锚点计
            # 熔断，对确定性 content/格式缺陷形成无预算约束的重派循环（MAX_REVIEW_
            # ATTEMPTS 冻结兜底失效）。与同方法三个兄弟通道（结果硬门失败 / 结果
            # 文件读取失败 / 未知 status，code-review item 4a086cfce2e9）对齐：
            # 写入边界失败恒为产物格式/契约问题归 content；真实链路失败走 run
            # error 通路（带结构化归因）不受影响。
            self._handle_review_failure(
                spec_name, boundary_err, allow_artifact=False, run_started_at=run_started_at,
                content_failure=True,
            )
            return False

        # 按 status 机械收口
        status = data.get("status")
        if status not in SPEC_REVIEW_RESULT_STATUS_WHITELIST:
            self.logger.warning("spec_review", f"未知 status: {status}")
            # content_failure=True（code-review item 4a086cfce2e9）：status 回显值
            # 来自产物 JSON（不可信内容），"未知 status: 429" 形态会被数字指纹
            # 误判 infra——白名单外恒为产物取值问题，归 content。
            # allow_artifact=False + run_started_at（code-review item f74f38902c71）：
            # 同参形态统一——status 白名单外的产物在 _artifact_landed_valid 的
            # status 校验处必然不合法，回流无增益。
            self._handle_review_failure(
                spec_name, f"未知 status: {status}", allow_artifact=False,
                run_started_at=run_started_at, content_failure=True,
            )
            return False

        if status in ("approved", "repaired"):
            # ── 审核收尾回退守卫（evo-spec-concurrency-flight-guard D1）──
            # 评审 run 收尾时，实现 run 可能已在飞（implementer 已派发 →
            # implementing；或已合并 → implemented/testing）。此刻把状态回退到
            # ready 会：① 产生「ready 态残留」→ 后续 merge 收尾 ready→implemented
            # 非法转移 ERROR（16:29:24Z 事故实证）；② ready 残留把同一 spec 拉进
            # 重复派发面。故本分支最前重读 spec 当前 status——属在飞实现状态则
            # 跳过回退，仅清 reviewer_run 锚点 + 落审计侧车。
            current = self.state_machine.read_one(spec_name) or {}
            cur = current.get("status")
            if cur in IN_FLIGHT_IMPL_STATES:
                self.logger.info(
                    "spec_review",
                    f"评审收尾遇在飞实现 run（status={cur}），跳过回退: {spec_name}",
                )
                # 清锚点（否则 reviewer_run 永久残留，与 D2 派发前校验合流后
                # 阻塞后续派发——本 SPEC 自造死锁）；审计侧车留痕本轮评审结论
                # 未被状态机消费（不写 error 字段，防事件总线自触发反馈环，D0）。
                self.state_machine.update_spec(
                    spec_name,
                    {
                        "reviewer_run": None,
                        "_review_attempts": 0,
                        # 本分支消费的同样是 approved/repaired 结果，与其他收口
                        # 分支对齐清零否决计数（code-review item 33fff9e737b3），
                        # 防陈旧计数使下轮 rejected 提前达上限冻结转人工。
                        "_review_rejections": 0,
                        "_review_skipped_result": f"{status}@result-path={result_path}",
                    },
                )
                # 早于下方 approved 收尾分支的 _on_spec_ready 调用返回（MUST NOT 调用它：
                # 此刻无待派发实现 run，且若调用会被 D2 判定为在飞评审而顺延，
                # 语义重复）。
                return True
            # 转 ready 并触发实现调度（fix-observability-gaps 2.2：自动来源标注）
            # transition 返回值校验：入口 read_one 读态守卫与 transition 之间存在
            # TOCTOU 窗口，并发写者可能已把 spec 推进到别的状态（或冻结剥离）
            # 致非法转移返回 False。失败时保留 reviewer_run 锚点与重试计数
            # （交由收口重试/审计），不继续清字段、不触发实现调度——与
            # re_review 的 transition 校验同款。
            success = self.state_machine.transition(
                spec_name, "ready",
                trigger_run_id=run_id, agent_type="spec-review", channel="auto",
            )
            if not success:
                self.logger.warning(
                    "spec_review",
                    f"评审通过但 transition 到 ready 失败，保留锚点待重试: {spec_name}",
                )
                return False
            self.state_machine.update_spec(
                spec_name,
                {
                    "reviewer_run": None,
                    "_review_attempts": 0,
                    # 通过即清零否决计数（含自动复评后通过）：下一次评审从零起算
                    "_review_rejections": 0,
                    "error": None,
                },
            )
            # 触发实现调度（pm_engine None 守卫，code-review item b110838b85e0）：
            # 与 rejected 分支及 responsible_release 的 None 守卫同款——CLI 与
            # Dashboard 均以 SpecReviewManager(proot, sm, None, None, {}, logger)
            # 构造（bin/fenix_cli.py cmd_review、core/dashboard/data/admin_actions.py
            # re_review_spec），缺守卫会在状态已转 ready 后抛 AttributeError，调用方
            # 拿不到结果而状态已变更。此处按 None 跳过派发（状态已在 ready，由
            # daemon full_scan recovery 兜底拾取）。
            if self.pm_engine is not None:
                self.pm_engine._on_spec_ready(spec_name)
            self.logger.info("spec_review", f"评审通过: {spec_name} status={status}")
            return True
        elif status == "rejected":
            # 评审否决 → 冻结转人工（fix-blocked-freeze-classification D3）：
            # admin 对「方案被否」无操作杠杆（2026-09-14 事故：17 分钟 admin
            # run 结论「无需介入」把原样 spec 弹回 reviewing → 下轮评审再次否决，
            # 整轮纯烧 token），故不打裸 blocked 而是 frozen=True + 人工升级
            # 告警，使 admin_monitor 的 blocked_stuck 豁免生效。
            #
            # 有界自动复评（2026-09-15 评审误判事故）：`blocking` 由 LLM 自分类，
            # 存在把「文档内部矛盾/遗漏」误判为「方向不成立」的残差（实证：
            # refactor-agent-runner-module 一轮 rejected→人工修补→复评 repaired）。
            # 故首次 rejected MUST NOT 立刻冻结转人工——改回 reviewing 并重派一次
            # 复评（带上一轮 blocking 摘要），把误判自愈在体系内；连续
            # MAX_REJECT_REDO 次（含首次）仍 rejected 才认定方向确不成立，冻结转人工。
            # 计数存 `_review_rejections`（`_` 前缀随 STATE 往返持久化）；任何一次
            # approved/repaired 收口即清零（见上一分支的 update_spec）。
            findings = data.get("findings") or []
            # findings 元素类型校验（code-review item 29ed238af688）：findings 由
            # LLM 产出，元素非 dict 时旧实现 f.get(...) 抛 AttributeError 逃出
            # consume_review_result，绕过失败分类/重试与冻结路径。非 dict 元素
            # 直接忽略（不进 blocking 摘要）。
            if not isinstance(findings, list):
                findings = []
            blocking = [
                f
                for f in findings
                if isinstance(f, dict) and f.get("severity") == "blocking"
            ]
            # detail 值类型归一（code-review item b2b32a1e6f28）：detail 由 LLM
            # 产出，显式 null/数字/嵌套对象（JSON 合法形态）会让 join 抛
            # TypeError 逃出 consume_review_result，绕过失败分类/重试与冻结路径
            # （get 默认值只兜「键缺失」，兜不住显式 null）。`or ""` 归一 falsy
            # 值、str() 兜底非字符串，与 findings 元素级校验同族收口。
            # blocked_summary 统一截断（code-review item cf117513de9e）：detail 由
            # LLM 产出、长度无上界，未经截断进 STATE error/description/evidence 会
            # 撑爆 STATE 行、影响解析与面板展示；同文件日志侧已有 [:200]、recovery.py
            # 写 evidence 有 [:120] 先例，此处源头统一截断，日志侧 [:200] 保留现状。
            # 兜底按 join 结果判空（code-review item 458c827690de）：旧三元只在
            # blocking 列表本身为空时写「无详情」，blocking 非空但 detail 全缺失/
            # falsy 时 join 结果为空串，冻结 error 与人工告警 description 退化为
            # 空详情、丢失兜底语义；空列表 join 亦为空串，天然覆盖原分支。
            blocked_summary = (
                "; ".join(str(f.get("detail") or "") for f in blocking) or "无详情"
            )[:500]

            # 否决计数走锁内原子递增（bump_counters 返回写后值参与阈值判定，
            # code-review item 40842f773883，与 family._do_spec_bug_found 对
            # _verify_fail_rounds 的同型修复 code-fix dd37a2be6ef6 对齐）：
            # 原先「read_one 读旧值 → 内存 +1 → 下方 update_spec 整体写回」
            # 读与写分处两个 STATE 锁临界区，与并发写者（恢复扫描重置字段、
            # 人工面板写 error 的 update_spec）时间重叠时，读旧值写回会吞掉
            # 对方刚写的增量——少计多烧一轮复评；读到并发方刚写的更大值再
            # +1 落回则多计，提前达上限冻结转人工。
            # [fenix-ignore:de2b49e6a2cf] 非缺陷：STATE.md 经 StateParser 解析只产出 int/str/bool/None（数值内部字段仅整数字面量转 int，其余形态透传 str），float inf 无产生路径，".inf"/"1e400" 脏值经 int(str) 抛 ValueError 已被 bump_counters 归一化的 (TypeError, ValueError) 捕获归 0、返回值恒 int，OverflowError 不可达。
            rejections = self.state_machine.bump_counters(
                spec_name, {"_review_rejections": 1}
            ).get("_review_rejections", 0)
            # rejection_class 结构化打回分类（add-pipeline-throughput-governance
            # 5.2）：缺字段/非法值按 unknown 兼容，读侧解析不失败、不告警升级；
            # 分类随 STATE 持久化供统计分桶（统计查询函数 rejection_class_stats
            # 直接扫结果文件，此处记录为 spec 级可追溯冗余）。
            rejection_class = normalize_rejection_class(data.get("rejection_class"))

            if rejections < MAX_REJECT_REDO:
                # 未达上限：不冻结，回 reviewing 触发复评。
                # transition 返回值校验（与上方 approved 分支的 TOCTOU 口径对称）：
                # 读态与 transition 之间存在并发窗口，写者可能已把 spec 推进到
                # 别的状态（或冻结剥离），reviewing→ 非法/被剥离返回 False。失败时
                # 保留 reviewer_run 锚点，不落打回字段、不入队复评——否则非评审态
                # 的 spec 会被盖上评审打回错误文案并丢失锚点（否决计数已由上方
                # bump_counters 原子落盘：该次否决真实发生，保留计入）。
                success = self.state_machine.transition(
                    spec_name, "reviewing",
                    trigger_run_id=run_id, agent_type="spec-review", channel="auto",
                )
                if not success:
                    self.logger.warning(
                        "spec_review",
                        f"评审否决但 transition 回 reviewing 失败，保留锚点待重试: {spec_name}",
                    )
                    return False
                self.state_machine.update_spec(
                    spec_name,
                    {
                        "reviewer_run": None,
                        "_review_attempts": 0,
                        # _review_rejections 已由上方 bump_counters 原子递增
                        # 落盘，此处不再并写（防覆盖并发写者增量）
                        "_review_rejection_class": rejection_class,
                        "error": (f"spec-review-rejected: {blocked_summary}"),
                    },
                )
                self.logger.warning(
                    "spec_review",
                    f"评审否决（第 {rejections}/{MAX_REJECT_REDO} 次）→ 自动复评"
                    f"（未冻结，避免误判转人工）: {spec_name}；"
                    f"blocking: {blocked_summary[:200]}",
                )
                # 复评派发（fix-spec-review-blocking-dispatch 2.6）：rejected 后
                # 自动复评改为入队 spec-review 由队列接力（不再递归直调
                # dispatch_review——收口线程内递归调用会与在飞判据互相否决）。
                # agent_runner 为 None 的 CLI 场景跳过，由 daemon recovery 的
                # reviewing 分支拾取。上轮 blocking 摘要已写入 error，经
                # _prev_error_section 注入复评 prompt（复评者据此区分
                # 「前提证伪」与「文档不一致」）。
                if self.agent_runner is not None and self.pm_engine is not None:
                    # 守卫入口收敛（code-review item 1284f8171aee）：与
                    # _enqueue_review_now 同口径——缺 _enqueue 成员时 WARNING
                    # 降级交 daemon recovery 兜底，不因 AttributeError 使
                    # 已提交的 transition/字段写拿不到返回值。
                    self._enqueue_review_now(self.pm_engine, spec_name)
                return True

            # 达上限：方向确不成立，冻结转人工（原语义）；评审专用冻结前缀
            # （4.1），「原状态 reviewing」与 spec-review-rejected 标记保留。
            error_msg = (
                f"{REVIEW_REJECTED_FREEZE_ERROR_PREFIX}原状态 reviewing · "
                f"spec-review-rejected: {blocked_summary}"
            )
            self.state_machine.freeze_for_human(
                spec_name,
                error=error_msg,
                signal_type="spec-review-rejected",
                severity="major",
                description=(
                    f"'{spec_name}' 方案连续 {rejections} 次被评审否决"
                    f"（已自动复评 {rejections - 1} 次仍不成立），需人工修订方案"
                    f"或撤销（blocking findings: {blocked_summary}; "
                    f"评审 run={run_id}）"
                ),
                evidence=(
                    f"spec={spec_name}; run_id={run_id}; "
                    f"rejections={rejections}; findings={blocked_summary}"
                ),
                recommended_action=(
                    "人工修订 spec 方案（proposal.md/design.md）后经 dashboard/"
                    "CLI 解冻——解冻恢复原状态 reviewing，daemon 自动重派评审；"
                    "或直接撤销该 spec"
                ),
                # pm_engine None 守卫（同上两处 freeze 站点先例）：CLI 形态
                # pm_engine=None，缺守卫会在冻结前取属性抛 AttributeError。
                alert_callback=(
                    self.pm_engine._send_human_escalation_alert
                    if self.pm_engine is not None
                    else None
                ),
                extra_updates={
                    "reviewer_run": None,
                    "_review_attempts": 0,
                    "_review_rejections": 0,
                    # 最后一次打回的分类留痕（freeze 时保留，unknown 兼容缺字段）
                    "_review_rejection_class": rejection_class,
                },
            )
            self.logger.info(
                "spec_review",
                f"评审否决（第 {rejections}/{MAX_REJECT_REDO} 次，达上限）"
                f"已冻结转人工: {spec_name}",
            )
            return True
        # 无 else 兜底分支（code-review item 633e6e5f6494）：status 已被上方
        # 白名单闸（SPEC_REVIEW_RESULT_STATUS_WHITELIST 恰为
        # approved/repaired/rejected）收口，上方 if/elif 两分支穷尽全部合法
        # 取值，控制流到此处必然已 return——未知 status 的失败收口单源于
        # 1090 行分支，不再复制一份。

    # ── 写入边界校验 ────────────────────────────────────────────

    def _git_porcelain_lines(self) -> Optional[list]:
        """运行 `git status --porcelain` 返回输出行列表，失败返回 None。

        参数完全相同的 subprocess 调用（-C、core.quotePath=false、errors=replace、
        timeout=10）与 except 元组此前在 _take_snapshot 与 _verify_snapshot 各复制
        一份，调整超时或解码策略须两处同步修改（code-review item afe20e9488a4）
        ——抽公共入口集中异常口径，防人肉同步漂移（同族先例
        _load_snapshot_or_none）。

        Returns:
            行列表：git 退出码 0 时的 stdout 按行拆分；
            None：非零退出码或 SubprocessError/OSError 失败（调用方按原口径
            降级跳过，不作硬门）。
        """
        try:
            result = subprocess.run(
                ["git", "-C", str(self.project_root), "-c", "core.quotePath=false",
                 "status", "--porcelain"],
                capture_output=True,
                # errors="replace"（code-review item 2e49d64043c9）：text=True
                # 严格解码下非 UTF-8 文件名（core.quotePath=false 原样输出）抛
                # UnicodeDecodeError（ValueError 族）逃出下方 except 元组——
                # 有损替换解码即可（core/regression.py 加固先例同款）。
                text=True, encoding="utf-8", errors="replace",
                timeout=10,
            )
            if result.returncode != 0:
                return None
            return result.stdout.splitlines()
        except (subprocess.SubprocessError, OSError):
            return None

    def _take_snapshot(self, spec_name: str) -> dict:
        """派发前对 SPEC 目录与工作区脏文件记录快照。

        返回快照 dict，包含：
        - spec_files: {相对路径: 内容指纹}——SPEC 目录完整性硬门依据（删除即越界；
          单文件读入有界，小文件纯 md5、超限退化为 size:头部md5，见
          _spec_file_fingerprint）
        - dirty_files: {相对路径: 大小+头部哈希指纹}（仅 git status --porcelain
          列出的脏文件，单文件读入有界，见 _dirty_file_fingerprint）
          ——仅供 `_verify_snapshot` 记 WARNING 留痕与「新增文件」去重，不作硬门
        """
        spec_dir = self.project_root / "spec" / "changes" / spec_name
        snapshot = {"spec_files": {}, "dirty_files": {}}
        if not spec_dir.is_dir():
            return snapshot
        # 记录 SPEC 目录内所有文件的内容哈希
        for file in spec_dir.rglob("*"):
            if file.is_file():
                # 快照键恒归一为正斜杠形（code-review item 881bf7b2b8ba）：与
                # _check_write_boundary 的 repair_paths（as_posix）及
                # _snapshot_key_in_scope 的 ``spec/changes/`` 前缀判定同形
                # ——Windows 上 str(relative_to) 为反斜杠形，快照键会被按
                # 「键越界」整体跳过，删除检测与 repaired「未实际改动」
                # 硬门静默失效。
                rel = file.relative_to(self.project_root).as_posix()
                # 有界指纹替代无上界全量读入 md5（code-review item 1088b71b2025）：
                # 小文件与原实现的纯 md5 完全一致，超限大文件读入有界并 WARNING
                # 留痕；读失败照旧静默跳过（硬门不因 IO 故障放大）。比对侧
                # _verify_snapshot 用同一助手同口径取指纹，两侧格式对称。
                fp, degraded = _spec_file_fingerprint(file)
                if fp is None:
                    continue
                if degraded:
                    self.logger.warning(
                        "spec_review",
                        f"SPEC 目录内文件超过指纹读入上限 "
                        f"({_DIRTY_HASH_MAX_BYTES} 字节)，降级为 size:头部md5 "
                        f"指纹（IO 开销有界）: {rel}",
                    )
                snapshot["spec_files"][rel] = fp
        # 记录工作区脏文件的内容哈希
        lines = self._git_porcelain_lines()
        if lines is not None:
            for line in lines:
                # 脏文件判定：porcelain 首两字符（index 列/工作区列）任一非
                # 空格即脏——覆盖 ??、MM/AM/MT 组合态，及 index 列 D/R/C 的
                # 暂存删除/重命名/拷贝（code-review item 0e6649a88334：旧判据
                # index 列仅认 M/A，'D ' 两列均不命中、暂存删除漏出快照）。
                # dirty_files 仅作 _verify_snapshot 的 WARNING 留痕、不作硬门，
                # 放宽判据无行为安全风险；'!!'（assume-unchanged/skip-worktree）
                # 默认 porcelain 输出不含，语义不受影响。
                status = line[:2]
                is_dirty = len(status) == 2 and (status[0] != " " or status[1] != " ")
                if not is_dirty:
                    continue
                path = _parse_porcelain_path(line)
                if path is None:
                    continue
                # 忽略 SPEC 目录内的文件（已经单独记录）
                if path.startswith(SPEC_CHANGES_PREFIX):
                    continue
                full = self.project_root / path
                if full.is_file():
                    # 有界指纹替代全量读入 md5（code-review item 217147dfa18a）：
                    # 大体积未跟踪文件不再整体读入，读失败照旧静默跳过（留痕
                    # 信号不因 IO 故障放大）。比对侧 _verify_snapshot 用同一
                    # 助手同口径取指纹，两侧格式对称。
                    fp = _dirty_file_fingerprint(full)
                    if fp is not None:
                        snapshot["dirty_files"][path] = fp
        return snapshot

    def _verify_snapshot(
        self,
        spec_name: str,
        snapshot: dict,
        *,
        status: Optional[str] = None,
        repair_paths: Optional[set] = None,
    ) -> Optional[str]:
        """收工后比对快照，检出越界写入。

        Returns: None 表示通过，否则返回错误信息。

        **只对可归因信号开硬门**（该变动有且仅有「评审者越界」一种解释）：

        - SPEC 目录内文件被删除——评审者只被授权就地修补，删除必为越界。
        - status 为 repaired 时 repairs 条目指向的快照文件哈希未变化——声称的
          修补未实际发生（repairs 由评审器自报，归因明确；code-review item
          d012f86680b9）。

        status 为 approved/rejected 时（契约上 repairs 必为空），SPEC 目录内文件
        哈希变化且未登记对应 repairs 条目属不可归因为合法修补的改动——但并发
        人工编辑同样命中、非归因，不作硬门，记 WARNING 留痕使越界写入可观测
        （code-review item 2ab8c934d277）。

        工作区扫描（既存脏文件被改动、SPEC 目录外新增未跟踪文件）**不作为硬门**：
        评审 run 同步阻塞数分钟且 cwd = 主树，期间任何并发写者（人工编辑、其他
        会话、其他 run）触碰主树都会命中，两者都无法与评审者越界区分。2026-09-14
        evo-item-retention-doc-tracking 因此连丢三份评审结果（约 $25）并空转至尝试
        耗尽。现改为记 WARNING 留痕、放行——评审者的真实写入边界由 repairs 路径
        合法性（`_check_write_boundary` 步骤 1）与结果契约共同钉死。
        """
        spec_dir = self.project_root / "spec" / "changes" / spec_name
        if not spec_dir.is_dir():
            return f"SPEC 目录不存在: {spec_dir}"

        # 检查 SPEC 目录内文件哈希是否变化
        modified_spec = []
        unreadable_spec = []
        for rel, old_hash in snapshot.get("spec_files", {}).items():
            # 键归属校验（code-review item 6df4693778de）：非法键跳过留痕，
            # 不让其拼出 SPEC 目录外路径参与硬门比对。
            if not _snapshot_key_in_scope(rel, spec_name, dirty=False):
                self.logger.warning(
                    "spec_review",
                    f"快照 spec_files 键越界（跳过该键，不参与硬门比对）: "
                    f"{spec_name}: {rel!r}",
                )
                continue
            full = self.project_root / rel
            # 删除判定用 stat 而非 exists()（code-review item 6a57d14d89de）：
            # exists() 对 ENOENT 之外的 OSError（权限抖动、NFS/ESTALE 等下方
            # 9bfd45096446 注释明确列出的真实环境关切）一律吞异常返回 False，
            # 一次瞬态 stat 故障会被伪装成「越界删除」硬门错误，经
            # _check_write_boundary 归 content 重试并递增 _review_attempts，
            # 极端下 3 次耗尽冻结转人工、白耗重试预算。仅 FileNotFoundError 可
            # 归因为删除（存在性以 ENOENT 单一证据钉死）；其余 OSError 与紧随
            # 其后的指纹读失败（9bfd45096446）同款降级：并入 unreadable_spec
            # 记 WARNING 留痕、跳过该文件比对，并同样从下方 repaired「未实际
            # 改动」硬门豁免，不按越界硬失败消耗重试预算。
            try:
                full.stat()
            except FileNotFoundError:
                return f"SPEC 目录内文件被删除: {rel}"
            except OSError:
                unreadable_spec.append(rel)
                continue
            # 有界指纹（code-review item 1088b71b2025）：与 _take_snapshot 同一
            # 助手同口径取指纹——指纹同形才可比，小文件纯 md5 与存量快照一致；
            # 读失败照旧降级跳过。
            new_hash, degraded = _spec_file_fingerprint(full)
            if new_hash is None:
                # 读失败降级跳过（code-review item 9bfd45096446）：瞬态 IO 抖动
                # （NFS/ESTALE、并发截断读）与评审者越界无关，旧口径直接 return
                # 「无法读取文件」经 _check_write_boundary 归为边界错误走
                # content_failure 重试并递增 _review_attempts，极端下 3 次耗尽
                # 冻结转人工——对齐 _take_snapshot 侧读失败静默跳过与下方
                # dirty_files 比对的降级口径，记 WARNING 留痕、不按越界硬失败
                # 消耗重试预算；unreadable 条目同步从下方 repaired「未实际改动」
                # 硬门豁免（无法证实亦无法证伪，保守放行不误伤派发，同
                # spec_integrity 族既定口径）。
                unreadable_spec.append(rel)
                continue
            if degraded:
                self.logger.warning(
                    "spec_review",
                    f"快照比对时 SPEC 文件超过指纹读入上限 "
                    f"({_DIRTY_HASH_MAX_BYTES} 字节)，降级为 size:头部md5 "
                    f"指纹（IO 开销有界）: {rel}",
                )
            if new_hash != old_hash:
                # 文件被修改，这是允许的（repaired 状态）
                modified_spec.append(rel)
        if unreadable_spec:
            self.logger.warning(
                "spec_review",
                f"快照比对时 SPEC 文件读取失败（瞬态 IO，跳过该文件比对，"
                f"不按越界硬失败）: {spec_name}: "
                f"{', '.join(sorted(unreadable_spec))}",
            )

        # repaired 契约上 repairs 须指向实际被修改的文件（code-review item
        # d012f86680b9）：repairs 由评审器自报、归因明确，条目指向快照中存在但
        # 哈希未变化的文件说明声称的修补未实际发生——一份指向未触碰文件的
        # repairs 清单即可按 repaired 收口转 ready，写入边界硬门对该形态失守。
        # 故作硬门（_check_write_boundary 对本函数返回错误按边界错误收口走
        # _handle_review_failure）；快照中不存在的路径（评审期间新增文件）不在
        # 比对范围；快照缺失/损坏时本函数不被调用、检查随之降级跳过（见
        # _check_write_boundary 的读取失败口径）。
        if status == "repaired" and repair_paths is not None:
            unmodified = sorted(
                path for path in repair_paths
                if path in snapshot.get("spec_files", {})
                and path not in modified_spec
                and path not in unreadable_spec
            )
            if unmodified:
                return (
                    "repaired 状态 repairs 指向的文件未发生实际改动: "
                    f"{', '.join(unmodified)}"
                )

        # approved/rejected 契约上 repairs 必为空（_check_write_boundary 步骤 3），
        # 此时 SPEC 目录内文件哈希变化且未登记对应 repairs 条目，不可归因为合法
        # 修补——但并发人工编辑同样命中、非归因，不作硬门，仅 WARNING 留痕使
        # 越界写入可观测（code-review item 2ab8c934d277）。
        if status in ("approved", "rejected") and modified_spec:
            unregistered = [
                rel for rel in modified_spec
                if repair_paths is None or rel not in repair_paths
            ]
            if unregistered:
                self.logger.warning(
                    "spec_review",
                    f"评审结果 {status} 但 SPEC 目录内文件被改动（未登记对应 "
                    f"repairs，非归因可能为并发编辑，留痕放行）: {spec_name}: "
                    f"{', '.join(sorted(unregistered))}",
                )

        # 工作区脏文件变动：非归因，仅留痕。指纹取法与 _take_snapshot 同一
        # 助手同口径（code-review item 217147dfa18a：有界读入，不再全量重读），
        # 读失败返回 None 照旧静默跳过。
        changed_dirty = []
        for rel, old_hash in snapshot.get("dirty_files", {}).items():
            # 键归属校验（code-review item 6df4693778de，单源 _snapshot_key_in_scope）：
            # 非法键跳过留痕，不让其拼出项目根外路径参与留痕比对。
            if not _snapshot_key_in_scope(rel, spec_name, dirty=True):
                self.logger.warning(
                    "spec_review",
                    f"快照 dirty_files 键越界（跳过该键，不参与留痕比对）: "
                    f"{spec_name}: {rel!r}",
                )
                continue
            full = self.project_root / rel
            if not full.exists():
                continue  # 文件被删除，可能不是评审者所为
            fp = _dirty_file_fingerprint(full)
            if fp is not None and fp != old_hash:
                changed_dirty.append(rel)
        if changed_dirty:
            self.logger.warning(
                "spec_review",
                f"评审期间工作区脏文件被改动（非归因，放行）: {spec_name}: "
                f"{', '.join(sorted(changed_dirty))}",
            )

        # SPEC 目录外新增未跟踪文件：非归因（并发写者新建文件同样命中），仅留痕
        added_untracked = []
        lines = self._git_porcelain_lines()
        if lines is not None:
            for line in lines:
                if line.startswith("??"):
                    path = _parse_porcelain_path(line)
                    if path is None:
                        continue
                    if not path.startswith(SPEC_CHANGES_PREFIX):
                        # 检查是否在快照中已存在
                        if path not in snapshot.get("dirty_files", {}):
                            added_untracked.append(path)
        if added_untracked:
            self.logger.warning(
                "spec_review",
                f"评审期间 SPEC 目录外新增未跟踪文件（非归因，放行）: {spec_name}: "
                f"{', '.join(sorted(added_untracked))}",
            )

        return None

    def _check_write_boundary(self, spec_name: str, review_data: dict) -> Optional[str]:
        """校验评审 run 的写入边界：repairs 路径合法性、SPEC 目录完整性、status 与改动一致。

        工作区扫描（脏文件变动 / 目录外新增文件）只留痕不拦截——非归因信号，
        见 `_verify_snapshot`。

        Returns: None 表示通过，否则返回错误信息。
        """
        spec_dir = self.project_root / "spec" / "changes" / spec_name
        if not spec_dir.is_dir():
            return f"SPEC 目录不存在: {spec_dir}"

        # 1. repairs 路径合法性（解析后归属校验，code-review item bdec829dca96）
        # 评审结果 JSON 由 LLM 产出（不可信输入），此处是写入边界的唯一硬门。
        # 旧实现只做字符串前缀 startswith("spec/changes/")：`spec/changes/../foo.txt`
        # 未归一化即可穿过，且 `/` 形态的绝对/跨 spec 路径只要文件存在也能通过。
        # 改为 Path 解析 + 归属校验：归一化后唯一合法落点必须是**本 spec** 目录
        # （spec/changes/<spec_name>/）内的文件。
        spec_root = (self.project_root / "spec" / "changes").resolve()
        allowed_dir = (spec_root / spec_name).resolve()
        # falsy 值仅对 None 兜底（code-review item a83f191215cb）：旧 `or []` 把
        # 0/""/False 等非法形态一并归一为 []，恒通过下方 isinstance 校验、绕过
        # 「repairs 非列表（非法产物）」的 fail-closed 分支，与注释宣称的
        # 「非法形态按非法产物直接判失败」偏差——其余 falsy 非列表值现落入该校验。
        repairs = review_data.get("repairs")
        if repairs is None:
            repairs = []
        # repairs 元素类型校验（code-review item 29ed238af688）：repairs 由 LLM
        # 产出，可能非列表/元素非 dict；旧实现 repair.get(...) 会抛 AttributeError
        # 逃出 consume_review_result，绕过本文件的失败分类/重试与冻结路径。
        # 非法形态按「非法产物」直接判失败（fail-closed），不进 repairs 校验循环。
        if not isinstance(repairs, list):
            return f"repairs 非列表（非法产物）: {type(repairs).__name__}"
        # 归一化后的 repairs 路径集合（快照键同形），供步骤 2 集合比对消费。
        repair_paths: set = set()
        for repair in repairs:
            if not isinstance(repair, dict):
                return f"repairs 元素非对象（非法产物）: {repair!r}"
            path = repair.get("path", "")
            if not isinstance(path, str) or not path:
                # 缺失/空串/非字符串是「契约字段缺失」，非越界写入（code-review
                # item d06e3907b431）：与下方绝对路径、归属越界形态拆独立文案，
                # 拦截行为不变（fail-closed），避免排障时把「模型漏写字段」
                # 误读为「模型试图越界写盘」。
                return f"repairs 路径字段缺失或为空: {path!r}"
            if "\x00" in path:
                # NUL 字节（如 JSON 的 \u0000）会让下方 resolve()（及 exists()/
                # is_file() 底层 os.stat）抛 ValueError 而非返回错误串——异常
                # 逃出本方法与 consume_review_result 的裸调用点，绕过
                # content_failure 收口与 _review_attempts 计数（MAX_REVIEW_
                # ATTEMPTS 冻结兜底失效）。显式拒绝，维持「任何非法产物都按
                # 边界错误收口」的 fail-closed 契约。{path!r} 转义回显，避免
                # 裸 NUL 进日志/状态文件。
                return f"repairs 路径非法（含 NUL 字节）: {path!r}"
            candidate = Path(path)
            if candidate.is_absolute():
                return f"repairs 路径越界（绝对路径）: {path}"
            resolved = (self.project_root / candidate).resolve()
            # 归一化后必须落在本 spec 目录内的文件上（等于目录本身视为越界：
            # 目录 exists() 恒真，一条指向目录自身的伪 repair 即可满足
            # 「repaired 状态无修补清单」硬门，repairs 清单失去指向真实被修补
            # 文件的审计语义——code-review item b497c1b4ebbc）
            if resolved == allowed_dir or allowed_dir not in resolved.parents:
                return f"repairs 路径越界（须落在 {spec_name}/ 内）: {path}"
            if not resolved.exists():
                return f"repairs 路径不存在: {path}"
            # 目录（含 spec 子目录）也不是合法落点（code-review item dd3fd979654d）：
            # 指向 spec/changes/<spec>/ 子目录的伪 repair 同样穿过归属校验与
            # exists()（子目录 exists() 恒真），「repaired 状态无修补清单」检查
            # 被满足而 _verify_snapshot 的快照集合比对因子目录不在文件清单失配
            # ——评审者可声称 repaired 而实际未修改任何文件。b497c1b4ebbc
            # 「目录即伪凭据」的结论从目录本身延伸到子目录：唯一合法落点须是
            # 本 spec 目录内的**文件**。
            if not resolved.is_file():
                return f"repairs 路径不是文件: {path}"
            # 归一化为快照键同形（code-review item 8477caae0977）：快照键是
            # file.relative_to(project_root).as_posix() 规范形（spec/changes/<spec>/a.md），
            # 步骤 1 归属校验只经 resolve() 判合法性——'./spec/...'、冗余分隔符等
            # 形态可通过校验却在 _verify_snapshot 的集合比对中失配，repaired 硬门
            # 误判「未发生实际改动」、approved/rejected 留痕比对同理误报。两侧均
            # 已 resolve，relative_to 纯词法比较口径一致。
            try:
                normalized = resolved.relative_to(
                    self.project_root.resolve()
                ).as_posix()
            except ValueError:
                # 极端布局（spec/ 指向项目根**之外**的符号链接等）致解析后
                # 跑到项目根之外——保留原始字符串，比对口径退回旧行为，不让
                # 归一化自身引入新异常面。
                normalized = None
            if normalized is None:
                repair_paths.add(path)
            else:
                # 树内符号链接守卫（code-review item 43bb28343dc5）：spec/ 指向
                # 项目根**内部**另一位置（如 spec -> docs/spec）时 relative_to
                # 成功、不触发上方 ValueError 兜底，但键前缀被改名
                # （docs/spec/...），与快照键（_take_snapshot 用未 resolve 前缀
                # 的 file.relative_to(project_root) 形，spec/...）失配——
                # repaired「未实际改动」硬门对该文件静默失效。candidate 不含
                # ``..`` 分量时两键不一致只可能源于符号链接改名，回退为未
                # resolve 形态键保持同形；含 ``..`` 的词法噪声仍走 resolved
                # 归一（快照键恒为 rglob 清洁形）。常规布局两键同形，行为不变。
                if ".." not in candidate.parts and normalized != candidate.as_posix():
                    normalized = candidate.as_posix()
                repair_paths.add(normalized)

        # status 提前取出供步骤 2/3 消费（approved/rejected 伴随的 SPEC 目录改动
        # 须留痕，code-review item 2ab8c934d277）；repair_paths 已在步骤 1 归一化
        # 构造（快照键同形，code-review item 8477caae0977）。
        status = review_data.get("status")

        # 2. 快照比对（需要从临时文件加载派发前快照；读取/解析抽公共助手
        # _load_snapshot_or_none 与 _artifact_landed_valid 共用，不再各复制一份
        # ——code-review item ade5d0dfdc2b）
        snapshot, snap_err_type, snap_err_msg = self._load_snapshot_or_none(spec_name)
        if snapshot is not None:
            try:
                snapshot_err = self._verify_snapshot(
                    spec_name, snapshot, status=status, repair_paths=repair_paths
                )
                if snapshot_err:
                    return snapshot_err
            except TypeError as e:
                # 与读取失败同口径降级（沿用抽助手前 verify 位于读取 try 内的
                # 防御行为，不逃出本方法）。
                snap_err_type, snap_err_msg = type(e).__name__, str(e)
        if snap_err_type is not None:
            # 读取失败不再静默放行（code-review item 5d38e8dd6478 / 6a3f77476d0f）：
            # 快照是 SPEC 目录完整性硬门（删除检测）的唯一依据，缺失/损坏时
            # 旧实现 pass 静默放行、且无日志——越界删除将无人发现。Non-UTF8
            # 内容抛 UnicodeDecodeError（非 OSError 子类）此前还会直接逃出本方法。
            # 记 WARNING 明确降级（保留既有放行语义，但使降级可观测）。
            # sink 统一走组件日志（code-review item 1d8a4f709980）：与
            # _artifact_landed_valid 的孪生降级点同款 (component, message)
            # 两位置参数形态——同一事件类（快照缺失 → 删除检测降级）不再
            # 分流 stdlib/组件双 sink，组件日志流观测不到降级的缺口闭合。
            self.logger.warning(
                "spec_review",
                f"快照读取失败 '{spec_name}'（跳过目录完整性比对，"
                f"删除检测降级）: {snap_err_type}: {snap_err_msg}",
            )

        # 3. status 与改动一致性
        if status == "approved" and repairs:
            return "approved 状态伴随文件改动"
        if status == "repaired" and not repairs:
            return "repaired 状态无修补清单"
        # rejected 必须无修补清单：既判「前提/方向不成立」又改了文档属自相矛盾。
        # 判据依据（2026-09-15 评审误判事故）：能落在 SPEC 目录内修复的问题
        # 一律属 repairable（agent prompt 的「severity 判定标准」已固化该口径）；
        # 若评审确实改了文档使方案成立，正确结论是 repaired 而非 rejected。
        if status == "rejected" and repairs:
            return "rejected 状态伴随文件改动"

        return None

    def _load_snapshot_or_none(
        self, spec_name: str
    ) -> Tuple[Optional[dict], Optional[str], Optional[str]]:
        """加载派发前快照 JSON（_check_write_boundary 与 _artifact_landed_valid 共用）。

        「读 snapshot.json → json.loads → 非 dict 抛 TypeError → 降级」此前在两个
        调用点各复制一份，且已为同一缺陷（5d38e8dd6478）两次成对修改（code-review
        item ade5d0dfdc2b）——抽公共入口，后续再补异常类（如 UnicodeDecodeError
        家族）只改一处，防人肉同步漂移。快照可能被外部写成合法但非对象的 JSON
        （如 []），_verify_snapshot 的 .get 会抛 AttributeError 逃出调用方——按
        读取失败同款口径降级：抛 TypeError 归入读取失败。

        Returns:
            (snapshot, None, None)：快照存在且为 JSON 对象；
            (None, None, None)：快照文件不存在（调用方跳过比对）；
            (None, 异常类型名, 异常消息)：读取失败/非 JSON 对象（调用方记
            WARNING 降级）。
        """
        snapshot_path = self.project_root / ".fenix" / "spec-review" / spec_name / "snapshot.json"
        if not snapshot_path.exists():
            return (None, None, None)
        try:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            if not isinstance(snapshot, dict):
                raise TypeError(f"快照非 JSON 对象: {type(snapshot).__name__}")
            # 子字段形态校验（code-review item cd7e15d9b3ac）：顶层是 dict 而
            # spec_files/dirty_files 被外部写成字符串/列表/数字/null 时，
            # _verify_snapshot 的 .get(...).items() 会抛 AttributeError 逃出调用方
            # 仅捕 TypeError 的 except——与顶层非对象同口径抛 TypeError 归入读取
            # 失败；键缺失时 .get 缺省 {}，与 _verify_snapshot 的缺省口径一致。
            for key in ("spec_files", "dirty_files"):
                if not isinstance(snapshot.get(key, {}), dict):
                    raise TypeError(
                        f"快照字段 {key} 非 JSON 对象: {type(snapshot[key]).__name__}"
                    )
            return (snapshot, None, None)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError, RecursionError) as e:
            # Non-UTF8 内容抛 UnicodeDecodeError（非 OSError 子类），显式收口。
            return (None, type(e).__name__, str(e))

    # ── 故障重试 ────────────────────────────────────────────────

    def _artifact_landed_valid(
        self, spec_name: str, run_started_at: Optional[float] = None
    ) -> Tuple[bool, Optional[dict]]:
        """校验评审 run 产物是否已合法落盘（任务 1.1）。

        判定「合法」的条件：
        1. 结果文件存在、非空、可解析为 JSON 对象
        2. status ∈ {approved, repaired}
        3. mtime ≥ 锚点写入时刻（防上轮残留合法文件替本轮放行）
        4. 快照 spec 一致性校验通过（复用 _verify_snapshot）

        Returns:
            (True, data) 如果产物合法，data 为解析后的结果对象。
            (False, None) 如果产物不合法。

        设计依据（D1 产物优先判定）：run 成败由 CLI exit code 一票判定时，
        产物是否已合法落盘不作为判败前置条件——「产物已具备却被退出码一票否决」。
        本方法在 run 失败时前置校验，合法产物优先消费，exit code 失败仅降级
        为 warning 日志并留痕。

        锚点优先级：调用方显式传入的 ``run_started_at`` 优先生效（与
        ``consume_review_result`` 同名单参同口径，code-review item 1ea5bc3bc4b7
        ——旧实现被 run_id 尾段 epoch 无条件覆盖，参数语义失效）；未显式传入时
        才回落解析 entry.reviewer_run 内嵌 epoch 时间戳（dispatch_review 步骤①
        写入 run_id 的时刻，run_id 形如
        ``spec-review-<spec>-<rand>-<ts>``，尾段恒为秒级 epoch）。
        """
        result_path = spec_review_result_path(self.project_root, spec_name)

        # 锚点解析：显式传入的 run_started_at 优先生效；仅未传时回落 reviewer_run
        # 内嵌 epoch 时间戳（run_id 尾部段）——旧实现尾段无条件覆盖显式传参，
        # 参数语义失效（code-review item 1ea5bc3bc4b7）。
        anchor_ts = run_started_at
        if anchor_ts is None:
            try:
                entry = self.state_machine.read_one(spec_name) or {}
                run_id = entry.get("reviewer_run") or ""
                if run_id:
                    tail = str(run_id).rsplit("-", 1)[-1]
                    if tail.isdigit():
                        anchor_ts = float(tail)
            except (TypeError, ValueError, OSError):
                # OSError（code-review item 32b013ebd887）：STATE.md 瞬态 IO 异常
                # 一并收口为无锚点（anchor_ts 保持 None，跳过 mtime 新鲜度校验），
                # 不逃出本方法。
                pass

        try:
            if not result_path.is_file():
                return (False, None)
            if result_path.stat().st_size == 0:
                return (False, None)

            # mtime 新鲜度校验：mtime 早于锚点（宽限 1s 吸收 fs 写入滞后）
            if anchor_ts is not None:
                mtime = result_path.stat().st_mtime
                if mtime < anchor_ts - 1.0:
                    return (False, None)

            # JSON 解析
            try:
                data = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                # UnicodeDecodeError 非 OSError 子类（与本文件既有同族收口一致，
                # code-review item 1bba3286c4fb）：run 中途崩溃留下的多字节中截断
                # 产物按「产物非法」返回 (False, None) 走既有重试语义，不逃出本
                # 方法——dispatch_review 的 run 失败路径直调本方法且无兜底 try。
                return (False, None)

            if not isinstance(data, dict):
                return (False, None)

            # status 白名单校验（仅 approved/repaired 视为合法产物）
            status = data.get("status")
            if status not in ("approved", "repaired"):
                return (False, None)

            # 快照 spec 一致性校验（复用 _verify_snapshot；读取/解析抽公共助手
            # _load_snapshot_or_none 与 _check_write_boundary 共用，不再各复制
            # 一份——code-review item ade5d0dfdc2b）
            snapshot, snap_err_type, snap_err_msg = self._load_snapshot_or_none(spec_name)
            if snapshot is not None:
                try:
                    snapshot_err = self._verify_snapshot(spec_name, snapshot)
                    if snapshot_err:
                        return (False, None)
                except TypeError as e:
                    # 与读取失败同口径降级（沿用抽助手前 verify 位于读取 try 内
                    # 的防御行为，不逃出本方法）。
                    snap_err_type, snap_err_msg = type(e).__name__, str(e)
            if snap_err_type is not None:
                # 与 _check_write_boundary 同款：读取失败记 WARNING 而非静默
                # 放行（code-review item 5d38e8dd6478）。
                self.logger.warning(
                    "spec_review",
                    f"产物判定快照读取失败 '{spec_name}'（跳过一致性校验）: "
                    f"{snap_err_type}: {snap_err_msg}",
                )

            return (True, data)

        except (OSError, AttributeError):
            return (False, None)

    def _classify_run_failure(
        self,
        reason: Optional[str],
        spec_name: Optional[str] = None,
        *,
        api_error_status=None,
        conn_error=None,
        content_failure: bool = False,
    ) -> str:
        """三类失败分类（evo-run-failure-classification-circuitbreaker D1）。

        扩展 evo-run-failure-artifact-first 的同名 `_classify_run_failure`（沿用同名，
        勿另开 `_classify_failure`）为三分 "artifact" | "infra" | "content"：

        - artifact：产物已落盘合法（调用 `_artifact_landed_valid`）；优先级最高；
        - infra：结构化归因命中（api_error_status ∈ {402,403,429} /
          conn_error 显式 True——evo-fix-spec-review-infra-attribution-bridge 1.3，
          优先于文本词表）或指纹匹配（403/402/429/quota/budget/余额/insufficient
          balance/ rate limit / 既有 provider 熔断信号 "provider circuit open" /
          "provider chain exhausted"——runner 的 _resolve_provider_candidate
          circuit/chain_exhausted 分支，供侧熔断同属 infra）
          或 CLI 进程级崩溃（error 含 "Exit code: N" 且 N 非 0/1——"Exit code: 1"
          不得一律判 infra，评审器内容失败同样 exit 1）；或 probe 标记
          model_chain_preflight_failed；
        - content：其余（含空白轮次）。

        Args:
            reason: run 失败原因文本（可为 None）。
            spec_name: 可选；给出时前置校验产物是否已合法落盘，命中则判 artifact。
            api_error_status: 可选结构化归因（单轮 API 错误状态码，来自
                AgentRunResult.api_error_status）；非 None 时优先消费，命中
                _STRUCTURED_INFRA_API_STATUS 即判 infra。
            conn_error: 可选结构化归因（连接类标记，来自
                AgentRunResult.conn_error）；仅显式 True 判 infra（`is True`
                严格等值，防 MagicMock 等替身对象误判，见实现处注释）。
            content_failure: 可选短路标记（code-review item 4a086cfce2e9）——
                本模块自产文案（硬门回显/结果文件读取失败/未知 status）内嵌
                不可信产物内容（解析器行号/回显 status），置 True 跳过文本指纹
                匹配恒归 content；结构化归因优先级不变。

        Returns: "artifact" | "infra" | "content"。
        """
        # artifact 分支优先级最高：产物已落盘合法 → 判别失败，直接消费不重试。
        if spec_name:
            try:
                landed = self._artifact_landed_valid(spec_name)
            except (AttributeError, TypeError, ValueError, OSError, RecursionError):
                # OSError（code-review item 32b013ebd887）：锚点回落段的 read_one
                # 遇 STATE.md 瞬态 IO 异常会从 _artifact_landed_valid 逃出，原包装
                # 只捕 (AttributeError, TypeError, ValueError) 使其穿透本方法 →
                # _handle_review_failure → dispatch_review（调用不在 try 内）直达
                # worker 兜底——失败不分类、_review_attempts 不递增。按产物不合法
                # 降级走既有分类，失败收口不逃出本方法。
                landed = False
            # _artifact_landed_valid 返回 (bool, data) 元组；兼容测试替身返回裸 bool。
            artifact_ok = landed[0] if isinstance(landed, tuple) else bool(landed)
            if artifact_ok:
                return "artifact"
        # 结构化归因优先（evo-fix-spec-review-infra-attribution-bridge 1.3）：
        # stderr 降噪后文本指纹对限流类失败恒 False（只剩 "Exit code: 1"），
        # runner 层挂载的 api_error_status / conn_error 是供给瞬态的第一手证据。
        # 容错非 int 形态（防御性 int() 归一，脏值按未携带处理回退文本分类）。
        if api_error_status is not None:
            try:
                status_code = int(api_error_status)
            except (TypeError, ValueError):
                status_code = None
            if status_code in _STRUCTURED_INFRA_API_STATUS:
                return "infra"
        # 严格等值判定（对齐 dispatch_review frozen_terminated `is True` 先例）：MagicMock
        # 等替身在属性访问时自动生成 truthy 子对象，裸布尔会把无结构化归因的
        # content 失败误判 infra——生产结果该字段为显式 bool/None，不受影响。
        if conn_error is True:
            return "infra"
        # 本模块自产文案短路（code-review item 4a086cfce2e9）：结果文件读取失败/
        # 硬门文案/未知 status 三个通道的 reason 由本模块拼接且内嵌不可信产物
        # 内容——JSON 解析器行号（"Expecting value: line 429 column 3"）与回显
        # 产物 status（"status='429' 不在白名单"）两侧为空格/引号，会被
        # _NUMERIC_INFRA_RE / _INFRA_FINGERPRINT_RE 判 infra，纯 content/格式类
        # 失败由此不递增 _review_attempts、重试预算被跳过并持续计入熔断。这些
        # 通道只反映产物落盘/格式/取值问题——真实链路失败走 run error 通路
        # （dispatch 侧带结构化归因，见上方两检查，优先级不变），不取道于此，
        # 故仅对文本词表短路归 content，infra 判定对真实网络错误文案语义保留。
        if content_failure:
            return "content"
        low = (reason or "").lower()
        # 监督超时前置排除（code-review item 4b0176280b0a）：须在指纹匹配之前——
        # "extension budget exhausted" 含裸指纹 "budget" 会被误判 infra；归 content
        # 走既有重试语义（递增 _review_attempts，挂死超时亦耗尝试预算）。
        for super_phrase in _SUPERVISION_TIMEOUT_PHRASES:
            if super_phrase in low:
                return "content"
        # 词形指纹：与数字指纹同款分隔符边界匹配（code-review item
        # 489d6071b236，见 _INFRA_FINGERPRINT_RE 注释），防 spec 名/路径内嵌
        # 词根被裸子串误判 infra。
        if _INFRA_FINGERPRINT_RE.search(low):
            return "infra"
        # 数字类指纹（402/403/429）：分隔符边界匹配（两侧不邻接 ASCII
        # 字母/数字/连字符/下划线/路径分隔符 /），防任意数字串与 spec 名
        # 连字符/路径段形态误判 infra
        # （见 _NUMERIC_INFRA_RE 注释，code-review item b4ce03fd99c4 /
        # 80d45b2a5087）。
        if _NUMERIC_INFRA_RE.search(low):
            return "infra"
        # CLI 进程级崩溃：exit code 非 0/1（0 正常 / 1 内容失败）
        m = _CLI_EXIT_CODE_RE.search(reason or "")
        if m:
            try:
                code = int(m.group(1))
            except ValueError:
                code = None
            if code not in (None, 0, 1):
                return "infra"
        return "content"

    def _freeze_for_review_exhaustion(
        self,
        spec_name: str,
        entry: dict,
        *,
        error_reason: str,
        description: str,
        recommended_action: str,
        evidence_tail: str,
    ) -> None:
        """评审尝试耗尽 → freeze_for_human「冻结 + 告警」集中组装站点
        （code-review item dfe9f3032d06）。

        dispatch_review 入口闸与 _handle_review_failure content 分支两处
        「attempts 达上限 → 冻结转人工」原为逐字近同构副本，仅文案差异——
        freeze_for_human 的 signal_type/severity/alert_callback/extra_updates
        全部同参，收口到本助手后调整冻结语义只改一处；两站点的文案差异经
        参数传入（error_reason 拼入 error 前缀尾段，evidence_tail 为
        evidence 尾段）。

        - 耗尽即转冻结转人工（fix-blocked-freeze-classification 2.2）：admin
          对「评审器连续失败」无杠杆（模型链/配置问题）；冻结后 admin_monitor
          的 blocked_stuck 豁免生效。
        - 评审专用冻结前缀（evo-fix-spec-review-infra-attribution-bridge
          4.1）：自动冻结不自称「用户指令冻结」；「原状态 reviewing」子串
          与 spec-review-incomplete 标记按红线保留（解冻还原 + 既有契约）。
        - pm_engine None 守卫（code-review item a74a3c85dec1）：CLI 与
          Dashboard 均以 SpecReviewManager(proot, sm, None, None, {},
          logger) 构造（与 approved 收尾/responsible_release 的 None 守卫
          先例同款），缺守卫会在冻结前取属性抛 AttributeError，spec 停在
          reviewing 既不冻结也不告警。freeze_for_human 对 None 回调按静默
          冻结处理（记 ERROR 审计）。
        """
        error_msg = (
            f"{REVIEW_ATTEMPTS_FREEZE_ERROR_PREFIX}原状态 reviewing · "
            f"spec-review-incomplete: {error_reason}"
        )
        self.state_machine.freeze_for_human(
            spec_name,
            error=error_msg,
            signal_type="spec-review-incomplete",
            severity="major",
            description=description,
            evidence=(
                f"spec={spec_name}; run_id={entry.get('reviewer_run') or '无'}; "
                f"{evidence_tail}"
            ),
            recommended_action=recommended_action,
            alert_callback=(
                self.pm_engine._send_human_escalation_alert
                if self.pm_engine is not None
                else None
            ),
            extra_updates={
                "reviewer_run": None,
                "_review_attempts": 0,
                # 与否决冻结站点及四处通过收口对齐清零否决计数（code-review
                # item 10592411f0b1）：冻结前可能已记录 rejected 次数，陈旧
                # 计数会使解冻重走评审时首次否决即达 MAX_REJECT_REDO、跳过
                # 「初次否决 + 复评确认」的有界自动复评直接冻结转人工。
                # _review_rejection_class 按既有清零口径保留作最后打回分类
                # 留痕。
                "_review_rejections": 0,
            },
        )

    def _error_write_frozen_recheck(self, spec_name: str, context_label: str) -> bool:
        """终态 error 写盘前冻结复查（对齐 dispatch 车道 _error_write_frozen_recheck 同族）：已冻结返回 True，调用方放弃本次 error/锚点写，冻结现场保留待人工解冻还原。"""
        try:
            entry = self.state_machine.read_one(spec_name) or {}
        except Exception:  # noqa: BLE001 —— 读侧失败按未冻结继续
            return False
        if not entry.get(FROZEN_FIELD):
            return False
        self.logger.warning(
            "spec_review",
            f"终态 error 写盘放弃 '{spec_name}'（{context_label}）：写盘前复查"
            "发现已冻结——放弃 error/锚点写，冻结现场保留待人工解冻还原",
        )
        return True

    def _handle_review_failure(
        self, spec_name: str, reason: str, *, allow_artifact: bool = True,
        run_started_at: Optional[float] = None,
        api_error_status=None, conn_error=None,
        content_failure: bool = False,
    ):
        """处理评审失败：按失败分类落点（D1/D2）。

        ``allow_artifact=False``（写入边界类失败调用）：禁止 artifact 分类回流
        ——否则 consume → 边界错误 → _handle_review_failure → artifact →
        consume 无限递归（code-review item 4b9f59b8717f）。``run_started_at``
        透传给回流消费，保持 mtime 新鲜度校验。

        ``api_error_status`` / ``conn_error``（evo-fix-spec-review-infra-
        attribution-bridge 1.3）：AgentRunResult 的结构化归因字段原样透传给
        ``_classify_run_failure``——归因桥接的最后一段，缺省 None 时分类走
        既有文本词表回退，既有调用形态（不传这两个关键字）行为不变。

        ``content_failure``（code-review item 4a086cfce2e9）：本模块自产文案
        （硬门回显/结果文件读取失败/未知 status）调用时置 True——reason 内嵌的
        解析器行号与回显产物 status 来自不可信产物内容，分类跳过文本指纹匹配
        恒归 content；真实链路失败（run error 通路，带结构化归因）不传该标志，
        infra 判定语义不受影响。

        - artifact：产物已落盘合法 → 直接消费（不重试，run-failure-artifact-first
          承接；`_artifact_landed_valid` 缺失时回退 content）；
        - infra：熔断计数 + 升级告警；清 reviewer_run、**不递增 _review_attempts**
          （熔断前与冷却期均不计入——infra 属链路级问题而非 spec 内容问题；若递增，
          第 3 次 infra 会同时触 MAX_REVIEW_ATTEMPTS=3 freeze 破坏「冷却后自动
          恢复」；若不清锚点，冷却到期后 dispatch_review 见 reviewer_run 非空拒派
          （其 reviewer_run 在飞判据段），spec 永久卡 reviewing）；
        - content：维持既有重试语义（递增 _review_attempts，达上限转冻结转人工）。

        error 保留 ``spec-review-incomplete:`` 前缀不变（复用 re_review 的
        startswith 契约）。
        """
        failure_type = self._classify_run_failure(
            reason, spec_name if allow_artifact else None,
            api_error_status=api_error_status, conn_error=conn_error,
            content_failure=content_failure,
        )

        if failure_type == "artifact":
            # 判别失败：产物已落盘合法 → 直接消费收口，不重试。
            self.logger.info("spec_review", f"判别失败（产物已落盘）→ 直接消费: {spec_name}")
            # 仅在确有 run_started_at 时才透传该关键字——保持既有调用形态
            # （run_started_at=None 与「不传」语义等价：均跳过 mtime 新鲜度校验），
            # 避免为无意义的 None 改变调用签名（既有测试以位置参数断言）。
            if run_started_at is not None:
                self.consume_review_result(spec_name, run_started_at=run_started_at)
            else:
                self.consume_review_result(spec_name)
            return

        if failure_type == "infra":
            # infra 失败：熔断计数 + 升级告警（触发熔断时恰好落一条 critical）。
            breaker = getattr(self.pm_engine, "infra_breaker", None)
            if breaker is not None:
                triggered = breaker.record_failure("spec-review")
                # record_failure 内部消费掉的到期恢复（返回值只见 triggered
                # 布尔，未达阈值时为 False）经一次性标志补落 recovered 记录
                # （D3，恰好一条；code-review item c3dfbbd563f5）
                if breaker.take_recovery_flag("spec-review"):
                    self.pm_engine._emit_infra_breaker_event(
                        "recovered", spec_name, "", breaker.get_state("spec-review")
                    )
                if triggered:
                    self.pm_engine._emit_infra_breaker_event(
                        "triggered", spec_name, reason, breaker.get_state("spec-review")
                    )
            # 清 reviewer_run、不递增 _review_attempts（保持原值）
            if self._error_write_frozen_recheck(spec_name, "评审 infra 失败收尾"):
                return
            self.state_machine.update_spec(
                spec_name,
                {
                    "reviewer_run": None,
                    "error": f"spec-review-incomplete: infra failure: {reason}",
                },
            )
            self.logger.warning(
                "spec_review", f"评审 infra 失败（熔断计数，不递增尝试）: {spec_name}: {reason}"
            )
            return

        # ── content 分支：重试改为入队（fix-spec-review-blocking-dispatch 2.5）──
        # 原：保持 reviewing + 清 reviewer_run → 由 `dispatch_review` 返回后
        # 调用方重试。改造后：清 reviewer_run → 入队 spec-review → 由队列接力
        # 在独立 worker 线程重试。重试入队前 MUST 已清除 reviewer_run（否则队列
        # 候选筛选判「reviewer_run 非空 + in_flight=True」→ 拒派；任务 2.5 约束）。
        # 本方法在 dispatch_review 栈内执行，worker 的 finally 会兜底调
        # `_process_queue`，所以不需要额外触发。CLI 场景 pm_engine=None 保持原语义
        # （记日志，由 daemon recovery 拾取）。
        entry = self.state_machine.read_one(spec_name)
        if not entry:
            return
        # 尝试计数走锁内原子递增（bump_counters 返回写后值参与阈值判定，
        # code-review item 40842f773883，与 family._do_spec_bug_found /
        # dispatch/queue._merge_streak 的同型修复对齐）：原先「read_one 读
        # 旧值 → 内存 +1 → update_spec 整体写回」读与写分处两个 STATE 锁
        # 临界区，与并发写者（恢复扫描重置字段、人工面板写 error 的
        # update_spec）时间重叠时，读旧值写回会吞掉对方刚加的增量——少计
        # 多烧一轮重试；读到并发方刚写的更大值再 +1 落回则多计，提前达上限
        # 冻结转人工。
        # [fenix-ignore:de2b49e6a2cf] 非缺陷：STATE.md 经 StateParser 解析只产出 int/str/bool/None（数值内部字段仅整数字面量转 int，其余形态透传 str），float inf 无产生路径，".inf"/"1e400" 脏值经 int(str) 抛 ValueError 已被 bump_counters 归一化的 (TypeError, ValueError) 捕获归 0、返回值恒 int，OverflowError 不可达。
        attempts = self.state_machine.bump_counters(
            spec_name, {"_review_attempts": 1}
        ).get("_review_attempts", 0)
        # 严格小于：bump 后恰达 MAX 即落下方 else 就地冻结——终态同
        # dispatch_review 入口闸的 >= MAX 冻结（实际 run 次数不变：首次 +
        # MAX-1 次重试），省去空转一轮入队/出队与短退避等待
        # （code-review item e7bc76108f09）。
        if attempts < MAX_REVIEW_ATTEMPTS:
            # 重试：保持 reviewing 状态，清除 reviewer_run + 入队
            # （_review_attempts 已由上方 bump_counters 原子递增落盘，此处
            # 不再并写，防覆盖并发写者增量）
            if self._error_write_frozen_recheck(spec_name, "评审 content 重试收尾"):
                return
            self.state_machine.update_spec(
                spec_name,
                {
                    "reviewer_run": None,
                    "error": f"spec-review-incomplete: {reason}",
                },
            )
            self.logger.info("spec_review", f"评审失败重试: {spec_name} attempt={attempts}")
            if self.pm_engine is not None:
                # content 失败重派短退避（evo-fix-spec-review-infra-attribution-
                # bridge 3.1）：重派入队前加一档秒级短延迟（判重防重复定时器）。
                self._enqueue_review_retry(spec_name)
        else:
            # 达上限转冻结转人工（fix-blocked-freeze-classification 2.2）：
            # admin 对「评审器连续失败」无操作杠杆（模型链/配置问题），
            # 改走 freeze_for_human「冻结 + 告警」成对入口，使 admin_monitor
            # 的 blocked_stuck 豁免生效。_review_attempts 已由上方
            # bump_counters 写至恰达 MAX（严格小于判据下正常路径即冻结于此），
            # 冻结时 extra_updates 显式清零；组装收口在
            # _freeze_for_review_exhaustion（code-review item dfe9f3032d06）。
            self._freeze_for_review_exhaustion(
                spec_name,
                entry,
                error_reason=reason,
                description=(
                    f"'{spec_name}' 评审器连续失败（模型链/配置问题）至"
                    f"尝试上限（{MAX_REVIEW_ATTEMPTS}），需人工排查"
                ),
                recommended_action=(
                    "人工排查评审链路根因（模型链/配置/结果硬门/写入边界）；"
                    "排查后经 dashboard/CLI 解冻——解冻恢复原状态 reviewing，"
                    "daemon 自动重派评审；或直接撤销该 spec"
                ),
                evidence_tail=f"reason={reason}",
            )
            self.logger.warning("spec_review", f"评审失败达上限: {spec_name}")

    # ── content 重试短退避（evo-fix-spec-review-infra-attribution-bridge 3.1）──

    def _content_retry_backoff_seconds(self) -> float:
        """content 失败重派短退避秒数（``review.content_retry_delay_seconds``）。

        配置容错（对齐 backoff._transient_redispatch_delay 口径）：布尔/非法
        配置值 WARNING 留痕后回退缺省，不中断重试链路；0 = 关闭退避（立即
        重派，既有行为）。
        """
        getter = getattr(self.pm_engine, "_get_config", None)
        if not callable(getter):
            return REVIEW_CONTENT_RETRY_BACKOFF_SECONDS
        raw = getter(
            REVIEW_CONTENT_RETRY_DELAY_CONFIG_KEY,
            REVIEW_CONTENT_RETRY_BACKOFF_SECONDS,
        )
        # bool 显式拒绝（对齐 backoff._delay_config_value，item 88ef37e3e57e）：
        # bool 是 int 子类，float(True)=1.0 会被下方守卫误判为合法延时、
        # float(False)=0.0 直接关闭退避立即重派——恰是本机制治理的秒级连发
        # 烧光重试预算形态。按脏配置 WARNING 留痕回退缺省。
        if isinstance(raw, bool):
            self.logger.warning(
                "spec_review",
                f"配置 {REVIEW_CONTENT_RETRY_DELAY_CONFIG_KEY} 非法"
                f"（布尔不合法），回退缺省 "
                f"{REVIEW_CONTENT_RETRY_BACKOFF_SECONDS:g}s: {raw!r}",
            )
            return REVIEW_CONTENT_RETRY_BACKOFF_SECONDS
        try:
            val = float(raw)
        except (TypeError, ValueError, OverflowError):
            # code-review item 851ba3eeed41：巨大 int（YAML 任意精度）送 float()
            # 抛 OverflowError，同按脏值回退缺省——不拦截会沿 _enqueue_review_retry
            # → _handle_review_failure（content 分支）→ consume_review_result
            # 上抛打断本轮评审失败收口（口径同 infra_breaker threshold，
            # item 8c2855513307）。
            self.logger.warning(
                "spec_review",
                f"配置 {REVIEW_CONTENT_RETRY_DELAY_CONFIG_KEY} 非法，"
                f"回退缺省 {REVIEW_CONTENT_RETRY_BACKOFF_SECONDS:g}s: {raw!r}",
            )
            return REVIEW_CONTENT_RETRY_BACKOFF_SECONDS
        # 负值/非有限浮点（.inf/.nan）按脏值回退缺省——同 backoff.py 对
        # transient_redispatch_delay 的守卫口径（item e2d87491cc64）。
        if not math.isfinite(val) or val < 0:
            self.logger.warning(
                "spec_review",
                f"配置 {REVIEW_CONTENT_RETRY_DELAY_CONFIG_KEY} 非法，"
                f"回退缺省 {REVIEW_CONTENT_RETRY_BACKOFF_SECONDS:g}s: {raw!r}",
            )
            return REVIEW_CONTENT_RETRY_BACKOFF_SECONDS
        return val

    def _enqueue_review_retry(self, spec_name: str) -> None:
        """content 失败重试入队：短退避延迟后入队（3.1）。

        - 退避关闭（delay <= 0）或 pm_engine 未初始化定时器机制（CLI 形态 /
          测试替身缺成员）：立即入队降级——退避属节奏优化非正确性依赖
          （design 风险段），MUST NOT 因退避机制缺失丢失重派；
        - 否则按 backoff._schedule_recovery_timer 范式排程一次性 Timer：
          判重集合 ``_review_content_backoff_timers``（pm_engine 门面持有、
          跨 SpecReviewManager 实例存续——本管理器每次派发重建，实例级集合
          判不住跨派发重复）防重复定时器；到期回调重入队 + 重扫队列。
          Timer 跨重启丢失即退回现状立即重派（recovery reviewing 分支兜底），
          可接受。
        """
        pm = self.pm_engine
        if pm is None:
            # pm_engine None 守卫（code-review item 5f66fe6b16b0）：CLI/Dashboard
            # 形态（SpecReviewManager(proot, sm, None, None, {}, logger)）下
            # 「退避机制缺失立即入队」降级分支会裸调 pm._enqueue 以 AttributeError
            # 打断失败收口链路。与本文件既有触点（通过派发/复评入队/re_review/
            # responsible_release）的 None 守卫同款：按 None 跳过派发，由 daemon
            # full_scan recovery 的 reviewing 分支兜底拾取。
            return
        delay = self._content_retry_backoff_seconds()
        timers = getattr(pm, "_review_content_backoff_timers", None)
        scheduler = getattr(pm, "_schedule_recovery_timer", None)
        if delay <= 0 or not hasattr(timers, "discard") or not callable(scheduler):
            self._enqueue_review_now(pm, spec_name)
            return
        scheduler(
            spec_name,
            timers=timers,
            resolve_delay=lambda _spec: delay,
            min_delay=delay,
            callback=self._fire_content_backoff,
            scheduled_log=(
                "评审质量失败短退避：'{spec_name}' 将在 {delay}s 后重派评审"
                "（review.content_retry_delay_seconds）"
            ),
        )

    def _fire_content_backoff(self, spec_name: str) -> None:
        """短退避到期回调：摘判重标记 → 重入队评审 → 重扫队列。

        对齐 backoff._fire_recovery_callback 范式（摘标记须持 ``_queue_lock``
        ——与 ``_schedule_recovery_timer_locked`` 的锁内 add 同锁互斥）。
        """
        pm = self.pm_engine
        if pm is None:
            # pm_engine None 守卫（code-review item 5f66fe6b16b0）：pm 缺失时
            # 本管理器不可能排程过退避定时器（_schedule_recovery_timer 取自
            # pm），直调/恢复形态兜底跳过，不让 pm._enqueue 的 AttributeError
            # 逃出重派回调。与 _enqueue_review_retry 及本文件既有 None 守卫
            # 同款静默跳过。
            return
        timers = getattr(pm, "_review_content_backoff_timers", None)
        lock = getattr(pm, "_queue_lock", None)
        if timers is not None and lock is not None:
            try:
                with lock:
                    timers.discard(spec_name)
            except Exception:  # noqa: BLE001 — 摘标记失败不得阻断重派
                self.logger.warning(
                    "spec_review", f"短退避判重标记摘除失败: {spec_name}"
                )
        self._enqueue_review_now(pm, spec_name)
        process_queue = getattr(pm, "_process_queue", None)
        if callable(process_queue):
            process_queue()

    def _enqueue_review_now(self, pm, spec_name: str) -> None:
        """评审入队（getattr 守卫，code-review item 23272c7f26bc）。

        ``_enqueue_review_retry`` 降级分支与 ``_fire_content_backoff`` 重入队
        原为裸取 ``pm._enqueue``，而同函数内 ``_process_queue`` 走
        getattr+callable 容错——同函数内一半防御一半裸调口径自相矛盾；测试
        替身/门面缺该成员时 AttributeError 会从 Timer 回调线程逃出，本次重派
        静默中断。统一按 ``_process_queue`` 同款守卫收口：缺失时 WARNING
        留痕，交 daemon recovery 的 reviewing 分支兜底重派。
        """
        enqueue = getattr(pm, "_enqueue", None)
        if callable(enqueue):
            enqueue(spec_name, "spec-review")
        else:
            self.logger.warning(
                "spec_review",
                f"pm_engine 缺少 _enqueue，跳过评审入队（交 daemon recovery "
                f"兜底重派）: {spec_name}",
            )

    # ── 人工恢复入口 ────────────────────────────────────────────

    def re_review(self, spec_name: str) -> Tuple[bool, str]:
        """重新评审入口：对符合开放条件的 blocked SPEC 执行 blocked → reviewing。

        Returns: (success, message)
        """
        entry = self.state_machine.read_one(spec_name)
        if not entry:
            return False, "SPEC 不存在"
        if entry.get("status") != SpecStatus.BLOCKED:
            return False, "SPEC 状态不是 blocked"
        if entry.get(FROZEN_FIELD):
            return False, "SPEC 已冻结"
        error = entry.get("error") or ""
        # 子串包含（code-review item 8fdc700aaec1）：现行评审冻结站点把标记写在
        # 文案中段（REVIEW_REJECTED_FREEZE_ERROR_PREFIX 等中文前缀开头，形如
        # 「评审否决冻结：原状态 reviewing · spec-review-rejected: …」），
        # startswith 恒 False——冻结标记被外部抹掉而 status 仍 blocked 的残留
        # 形态会被误报「SPEC 未因评审进入 blocked」而无法走重评恢复。放宽为
        # 子串包含与现行冻结格式兼容；旧语义裸前缀形态不受影响（两标记本身
        # 仍是评审专属，误放行面不扩大）。
        if not (
            "spec-review-rejected:" in error or "spec-review-incomplete:" in error
        ):
            return False, "SPEC 未因评审进入 blocked"

        # 执行 blocked → reviewing（fix-observability-gaps 2.2：人工重评来源）
        success = self.state_machine.transition(
            spec_name, "reviewing",
            trigger_run_id=entry.get("reviewer_run") or None,
            agent_type="spec-review", channel="manual",
        )
        if not success:
            return False, "状态转移失败"

        # 清零遗留评审尝试计数（code-review item 95dc60d625f3）：经旧语义（尝试
        # 耗尽转 blocked，error=spec-review-incomplete）遗留、attempts 已达
        # MAX_REVIEW_ATTEMPTS 的 spec，人工重评后首次 dispatch_review 即在尝试闸
        # 再次 freeze_for_human，重评动作被吞掉一轮（冻结 extra_updates 会清零、
        # 解冻后自愈，但多一次冻结/解冻往返）。与 responsible_release 的
        # update_spec 清字段口径对齐；须先于下方入队落盘——派发闸按 STATE 计数
        # 判定。
        self.state_machine.update_spec(
            spec_name,
            {
                "_review_attempts": 0,
                # 与 responsible_release 口径对齐清零否决计数（code-review item
                # 8fcf35364432，同 10592411f0b1 各冻结/通过收口站点）：旧语义
                # 遗留的 blocked（error=spec-review-rejected）条目可能带陈旧
                # 否决计数，不清零则重评后首次 rejected 即达 MAX_REJECT_REDO
                # 冻结转人工，跳过「初次否决 + 自动复评确认」的有界契约。
                # _review_rejection_class 按既有口径保留作分类留痕。
                "_review_rejections": 0,
            },
        )

        # 派发新评审（fix-spec-review-blocking-dispatch 2.7：改投队列）——
        # agent_runner 为 None 的 CLI 场景跳过派发，由 daemon full_scan
        # recovery 的 reviewing 分支拾取。in-process（daemon 侧）场景：
        # 入队 spec-review 由队列接力在 worker 线程派发，re_review 立即返回。
        if self.agent_runner is not None and self.pm_engine is not None:
            # 守卫入口收敛（code-review item 1284f8171aee）：与
            # _enqueue_review_now 同口径——上面 blocked→reviewing 与计数清零
            # 已提交，缺 _enqueue 成员时按 WARNING 降级交 daemon recovery
            # 兜底，不因 AttributeError 让调用方拿不到返回值。
            self._enqueue_review_now(self.pm_engine, spec_name)

        return True, "重新评审已触发"

    def responsible_release(self, spec_name: str) -> Tuple[bool, str]:
        """担责放行入口：对 blocked SPEC 执行 blocked → ready（人工裁决）。

        Returns: (success, message)
        """
        entry = self.state_machine.read_one(spec_name)
        if not entry:
            return False, "SPEC 不存在"
        if entry.get("status") != SpecStatus.BLOCKED:
            return False, "SPEC 状态不是 blocked"
        # 冻结前置检查（与 re_review 同款）：frozen-strip 语义下 frozen spec
        # 的 transition 必失败，须明确报冻结而非误导性的「状态转移失败」
        if entry.get(FROZEN_FIELD):
            return False, "SPEC 已冻结（请先解冻）"

        # 执行 blocked → ready（fix-observability-gaps 2.2：人工担责放行来源）
        success = self.state_machine.transition(
            spec_name, "ready",
            trigger_run_id=entry.get("reviewer_run") or None,
            agent_type="spec-review", channel="manual",
        )
        if not success:
            return False, "状态转移失败"

        # 清除评审相关字段
        self.state_machine.update_spec(
            spec_name,
            {
                "reviewer_run": None,
                "_review_attempts": 0,
                # 与本文件四处通过/收口站点对齐清零否决计数（code-review item
                # 10592411f0b1）：曾记录过否决的 spec 担责放行后再次走评审时，
                # 陈旧计数会使首次 rejected 即达 MAX_REJECT_REDO 冻结转人工，
                # 跳过「初次否决 + 复评确认」的有界自动复评契约。
                "_review_rejections": 0,
                "error": None,
            },
        )
        # 触发实现调度（pm_engine None 守卫，code-review item 5ee4abf84768）：
        # CLI（bin/fenix_cli.py: cmd_review）与 Dashboard
        # （core/dashboard/data/admin_actions.re_review_spec）均以
        # SpecReviewManager(proot, sm, None, None, {}, logger) 构造——与 re_review
        # 的 `if self.agent_runner is not None and self.pm_engine is not None` 同款
        # 守卫缺失时，blocked→ready 已提交成功后会在本行抛 AttributeError，调用方
        # 拿不到结果而状态已变更。此处按 None 跳过派发（状态已在 ready，由 daemon
        # full_scan recovery 兜底拾取）。
        if self.pm_engine is not None:
            self.pm_engine._on_spec_ready(spec_name)
        return True, "担责放行已触发"
