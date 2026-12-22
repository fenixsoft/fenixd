"""
evolution.py — 框架自进化链路（add-framework-self-evolution spec）。

把 `.fenix/todo.md`（每日自省产物）下游补齐：跨项目扫描就绪 → 分析 run →
逐条独立回源复核 → 草稿生成与同源 lint → 接受（人工/自动）/拒绝。

模块职责边界（design D5）：**agent 只产出内容，落盘/校验/注册一律由本模块
及调用方的确定性代码完成**。本模块提供：

- 条目身份键（2.1）与 ``.fenix/evolution/items.jsonl`` 原子读写（2.2）
- 水位 ``.fenix/evolution/state.json`` 读写（2.3）
- 就绪扫描（2.4）与 todo.md 条目解析 / 增量筛选（2.5 / 2.6）
- 草稿落盘 / 同源 lint / 落地单条（3.1-3.3）、SPEC 名冲突消解（3.4）、
  接受 / 拒绝 / 自动接受（3.5-3.7）、契约产物解析（3.8）

硬约束：本模块 MUST NOT 创建 spec/changes 条目或注册 STATE.md 条目——
接受路径是唯一例外，且必须「先提交后注册」（design D6）。
"""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import fs_utils
from core import timelib
from core.fs_utils import with_file_lock as _with_lock  # 锁原语公共归属 fs_utils（item 1a8a9328767b），别名保留内部调用面
# SPEC 名正则单源（code-review item 646ae9d116e4）：本链路引用宽松中间态
# 契约 KEBAB_LOOSE_RE（与 spec_gen/signals 侧权威名 KEBAB_RE 的差异、保留
# 宽松形态的取舍见 core/spec_naming.py 常量注释）。
from core.spec_naming import KEBAB_LOOSE_RE
# SPEC 级产物语言取值白名单单源（add-spec-level-locale-override 3.2）：evo
# 落盘 .spec.yaml 的 locale 行取值校验与读侧（spec_mode.read_spec_locale）、
# 晋升 lint（promotion._lint_locale_dir）同源，MUST NOT 另立同值副本。
from core.spec_mode import VALID_SPEC_LOCALES
# todo.md 结构契约单源（code-review item 8455037f0c1f）：日期/小节标题正则、
# 空小节占位、条目四字段标签统一从 core/todo_format.py 别名导入，本模块
# （解析方）与 core/self_review.py（写入方）同源引用，MUST NOT 另立同值副本。
from core.todo_format import (
    EMPTY_MARKER as _EMPTY_MARKER,
    FIELD_LABELS as _FIELD_LABELS,
    TODO_DATE_RE as _TODO_DATE_RE,
    TODO_SECTION_RE as _TODO_SECTION_RE,
)

_logger = logging.getLogger("fenixd.evolution")

# ── 结构与常量 ──────────────────────────────────────────────────────

# todo.md 小节枚举（与 core/self_review.py 渲染的三小节一一对应）
TODO_SECTIONS = ("浪费", "失误", "可改进")

# 未知小节 WARNING 去重集（进程生命周期每节一次，code-review item
# 437681e0e485）：parse_todo_entries 在就绪巡检热路径上被高频调用，函数局部
# 去重每次调用重建，todo.md 持续存在非法小节时会周期性刷屏；对齐
# core/config.py:_UNKNOWN_AGENT_MODEL_KEYS_WARNED 的模块级生命周期去重范式。
_UNKNOWN_TODO_SECTIONS_WARNED: set = set()

# 孤立处理标记行 WARNING 去重集（进程生命周期每行文本一次，code-review item
# e113b2af9b63）：parse_todo_entries / strip_processed_entries 同在就绪巡检
# 热路径上被高频调用，todo.md 残留孤立标记行时会周期性刷屏；对齐上方
# _UNKNOWN_TODO_SECTIONS_WARNED 的模块级生命周期去重范式。
_ORPHAN_TODO_MARKERS_WARNED: set = set()

# todo.md 结构标题正则：- **标题** 条目（本模块独有；日期/小节正则与空小节
# 占位单源自 core/todo_format.py，经顶部别名导入——code-review item
# 8455037f0c1f，MUST NOT 在本模块另立同值副本）
_TODO_ENTRY_RE = re.compile(r"^-\s+\*\*(.+?)\*\*\s*$")

# 处理标记行（自进化回写）：写在条目标题行正下方的一行人可读记录——
#   - 自进化：问题成立 / 建议合理 / ✓ 值得立项 · 处理：待处理 · 删除：否
# 「— 不需要」的条目只写前三段（无处理/删除段）。带该行的条目视为已处理：
# 解析时整条跳过，且分析 run 拿到的 todo 文本里也不含它们（避免重复处理）。
TODO_MARKER_KEY = "自进化"
_TODO_MARKER_RE = re.compile(r"^ {2,}-\s*" + TODO_MARKER_KEY + "：")
_TODO_MARKER_INDENT = "  - "

# 条目四字段标签单源自 core/todo_format.py（顶部别名导入 _FIELD_LABELS，与
# core/self_review.py:_render_entry_lines 的渲染标签同源——code-review item
# 8455037f0c1f）。
# 标签集合/映射的模块级预计算（code-review item 31af97a4ec41）：
# parse_todo_entries 在就绪巡检热路径上逐条候选字段行引用，_FIELD_LABELS 是
# 模块级不可变常量，循环内重复推导集合/构建字典纯属浪费。
_FIELD_LABEL_SET = frozenset(label for label, _k in _FIELD_LABELS)
_FIELD_LABEL_MAP = dict(_FIELD_LABELS)
_FIELD_RE = re.compile(r"^ {2,}-\s+([^：]+)：(.*)$")

# SPEC 名 / capability 合法性：单源引用 core.spec_naming.KEBAB_LOOSE_RE
# （宽松中间态契约，code-review item 646ae9d116e4 收口）。原「fenix-new
# 同源正则」表述已失真：fenix-new 写入方 spec_gen 现引用权威正则
# KEBAB_RE，与本链路保留的宽松形态（agent 侧契约见 agents/evolution.md）
# 并非同值；两者差异与结尾锚 \Z 而非 $ 的理由（$ 会放行 agent 产出 JSON
# 携带 \n 的尾部换行，以带换行目录名落盘并注册进 STATE，
# bd2227732d7e）见 spec_naming 常量注释。
_KEBAB_RE = KEBAB_LOOSE_RE

# 条目 id 形态即 item_id 产出的 12 位小写 hex：契约层对 agent 产出字符串 id
# 一律摘除、由落库侧按 item_id 复算回落（code-review item 85122b11ef03，
# 身份键单源；原形态白名单校验随采信口径一并移除，批末合并提交
# message_suffix 恒为本形态，不污染按条目 id 对账的审计线索——design D3，
# code-review item 2b0d1be7bb07），id 形态由 item_id 构造保证，无需运行期
# 再校验。

# .spec.yaml 模板（内容 schema/created/mode 三行）
# mode 写 fast-track（2026-11-01 放松，原为 full）：evo spec 出生进快速车道，
# 依赖派发前规模预检（scale > full_threshold → full）与运行期 bug-found
# 升级（_escalate_to_full_mode）两道兜底超限回 full；promotion 侧 evo-
# 前缀评审排除（should_skip_review 条件 4）不受影响，草稿评审门保持。
SPEC_YAML_TEMPLATE = "schema: spec-driven\ncreated: {created}\nmode: fast-track\n"

# title 值以裸文本拼接（``title: <值>`` 无引号包裹），strip 后以这些 YAML
# 指示符开头会使行结构漂移（引号标量/块序列/标签/锚点别名/流程集合等），
# 校验关卡按非法处理省略 title 行，不交给生成纪律（code-review item
# 3bd3a0e05e82）。fc6489d306fb 补 ``#``（值开头即被解析成行尾注释，title
# 为 null）与 ``]``/``}``/`,`（块上下文值开头即 ParserError，实测 PyYAML）。
_YAML_UNSAFE_TITLE_PREFIX = (
    '"',
    "'",
    "#",
    "- ",
    "? ",
    "[",
    "{",
    "]",
    "}",
    ",",
    "&",
    "*",
    "!",
    "|",
    ">",
    "%",
    "@",
    "`",
)


def _valid_title_value(value, min_len: int, max_len: int) -> bool:
    """标题值形态校验（title_cn / title_en 共用关卡）：str、去首尾空白后
    长度落在 [min_len, max_len]、不含换行/回车与易碎 YAML 形态。非法值
    不作废草稿——落盘侧仅省略对应行（读侧全容错，同
    core/dashboard/data/spec_docs.read_spec_titles 口径）。

    换行拒绝（code-review item 4ba0883268c9）：标题源自 agent 产出
    JSON（低信输入），内嵌换行会以「title: 首段\\n注入行」形态写入
    .spec.yaml，第二行可构成合法 YAML 顶层键（行结构注入）；拒绝后与
    非法值同路径静默省略标题行。

    YAML 行结构安全（code-review item 3bd3a0e05e82）：标题行为裸文本
    拼接，值中半角冒号+空白（``: ``/``:\\t``）会在标量中途构成 mapping
    值符号使整份 .spec.yaml 解析失败——read_spec_mode 读侧容错对解析失败
    缺省回退 full，SPEC_YAML_TEMPLATE 刻意写入的 mode: fast-track 随之
    失效（evo spec 被静默切到 full 车道）。故值含 ``: ``、含 `` #``（注释
    引入）、strip 后命中 _YAML_UNSAFE_TITLE_PREFIX 指示符开头的形态同样
    在本校验关卡按非法处理（不再依赖生成纪律），命中走既有「省略
    标题行」路径；不含上述形态的合法标题判定结果不变。

    尾冒号与前导流指示符补齐（code-review item fc6489d306fb，实测 PyYAML）：
    值以半角冒号结尾时标量在行尾冒号处截断，截断后的 ``:``+换行构成第二个
    mapping 值符号（ScannerError「mapping values are not allowed here」，整份
    .spec.yaml 解析失败）；值以 ``#`` 开头被解析成行尾注释（title 为 null），
    以 ``]``/``}``/`,` 开头抛 ParserError。上述形态按非法处理；全角
    「：」「，」等标点不影响解析，合法标题判定结果不变。
    """
    return (
        isinstance(value, str)
        and "\n" not in value
        and "\r" not in value
        and min_len <= len(value.strip()) <= max_len
        and ": " not in value
        and ":\t" not in value
        and " #" not in value.strip()
        and not value.strip().endswith(":")
        and not value.strip().startswith(_YAML_UNSAFE_TITLE_PREFIX)
    )


def _valid_title_cn(value) -> bool:
    """title_cn 形态校验（add-spec-chinese-title）：中文标题 5-25 字，
    共用 _valid_title_value 关卡。"""
    return _valid_title_value(value, 5, 25)


def _valid_title_en(value) -> bool:
    """title_en 形态校验（add-locale-driven-artifacts-and-titles 5.2）：
    英文标题 5-80 字符，共用 _valid_title_value 关卡（换行/易碎 YAML
    形态同关卡拒绝，非法省略该行不作废草稿）。"""
    return _valid_title_value(value, 5, 80)


def spec_yaml_text(created: str, title_cn=None, title_en=None, locale=None) -> str:
    """装配 .spec.yaml 文本：模板三行 + 可选 title / title_en / locale 行。

    title_cn 形态合法（str 且 5-25 字且不含换行/易碎 YAML 形态）时追加
    ``title: <值>`` 行；title_en 形态合法（str 且 5-80 字符，同关卡）时追加
    ``title_en: <值>`` 行（add-locale-driven-artifacts-and-titles 5.2）。
    两行均 strip 后纯文本形态；含半角冒号+空白/`` #``/尾半角
    冒号/引号或 YAML 指示符（含 ``#``/``]``/``}``/`,`）开头等行结构漂移
    形态由 _valid_title_value 校验关卡拒绝（code-review item 3bd3a0e05e82、
    fc6489d306fb），不再依赖生成纪律；非法/缺省省略该行，草稿照常落盘。

    locale 取值合法（在 core.spec_mode.VALID_SPEC_LOCALES 白名单 zh/en 内）时
    追加 ``locale: <值>`` 行（add-spec-level-locale-override 3.2）：落盘侧与
    title / title_en 同一写入点，调用方（materialize_draft）传项目 locale
    （core.i18n.project_locale）——evo 立项的 SPEC 默认携带产物语言字段（design
    D3 产出侧保障）；None / 白名单外缺省省略该行，草稿照常落盘（读侧对缺失
    回退项目 locale，零迁移）。取值域为冻结枚举，无自由文本注入面，无需标题
    同款的 YAML 形态关卡。
    保持 SPEC_YAML_TEMPLATE
    的 str.format 接收者形态（callsite arity guard 白名单键
    ("core/evolution.py", "format", "SPEC_YAML_TEMPLATE") 不含行号），
    标题行在 format 结果后追加而非进模板占位符。
    """
    text = SPEC_YAML_TEMPLATE.format(created=created)
    if _valid_title_cn(title_cn):
        text += f"title: {title_cn.strip()}\n"
    if _valid_title_en(title_en):
        text += f"title_en: {title_en.strip()}\n"
    if locale in VALID_SPEC_LOCALES:
        text += f"locale: {locale}\n"
    return text


def _evo_project_locale(project_root) -> str:
    """evo 落盘侧的项目产物语言读取（add-spec-level-locale-override 3.2）。

    薄包装 core.i18n.project_locale（解析链单源，fail-open 缺省 zh 由其自身
    兜底）；局部导入防环——core.i18n 是依赖图最底层（模块级零 core 导入），
    本模块保持既有导入拓扑不反向穿透（与 prompt_builder 读取器同款先例）。
    """
    try:
        from core.i18n import project_locale
    except ImportError:
        return "zh"
    return project_locale(project_root)


# 条目保留策略常量（保留最近 N 天 ∪ 最近 M 条，取较多数者）
# 超出并集部分硬删（由 daemon 周期执行）；pending 条目另有有界配额保护
# （PENDING_MIN：按创建时间倒序额外保留前 N 名，evo-evolution-item-retention-pending-quota）
ITEM_RETENTION_DAYS = 7  # 保留创建时间在最近 7 天内的条目
ITEM_RETENTION_MIN = 100  # 保留按创建时间倒序的前 100 条
ITEM_RETENTION_PENDING_MIN = 20  # pending 按创建时间倒序额外保留的前 20 名（配额保护）


# ── 任务 2.1：条目身份键 ─────────────────────────────────────────────


def item_id(project: str, date_section: str, section: str, title: str) -> str:
    """条目身份键：``sha1(project|date_section|section|title)[:12]``。

    纯函数、无 IO、与条目在文件中的顺序与行号无关；跨环境（机器/时区/运行
    序）可复算（design D4 去重权威 = items.jsonl 的 id 集合）。
    """
    digest = hashlib.sha1(
        f"{project}\x1f{date_section}\x1f{section}\x1f{title}".encode("utf-8")
    ).hexdigest()
    return digest[:12]


def _resolve_entry_id(item: dict) -> str:
    """条目 id 解析单点：缺失/空回落 ``item_id`` 复算（materialize_draft /
    ingest_item 共用，code-review item 3fa3a1e7625a）——身份键构成字段调整
    只改此处，防两份内联回落改一漏一。"""
    eid = item.get("id") or item_id(
        str(item.get("project", "")),
        str(item.get("date_section", "")),
        str(item.get("section", "")),
        str(item.get("title", "")),
    )
    return str(eid or "")


# ── 任务 2.2：items.jsonl 读写 ──────────────────────────────────────


def evolution_dir(project_root) -> Path:
    """框架侧自进化暂存区根目录（gitignored，非交付物）。"""
    root = Path(project_root)
    return root / ".fenix" / "evolution"


def items_path(project_root) -> Path:
    return evolution_dir(project_root) / "items.jsonl"


def _parse_items_text(text: str) -> Dict[str, dict]:
    """解析 items.jsonl 文本为 ``{id: record}``（read_items / _read_items_unlocked 共用）。

    纯解析、无 IO 无锁（锁语义由各自外层读取函数表达）；单行 JSON 损坏记
    WARNING 后跳过，非 dict / 缺 id 字段的行跳过。锁内/锁外两条读取路径的
    解析口径由此唯一定义，避免两份实现改一漏一。
    """
    out: Dict[str, dict] = {}
    # code-review item 5c34aacdbeec：按 \n 硬分割而非 splitlines()——写侧
    # json.dumps(ensure_ascii=False) 不转义 U+2028/U+2029/NEL，splitlines()
    # 会按其边界拆行，含此类字符的条目裂成两个半行 JSON、双双解析失败被
    # 跳过，读-改-写会把该记录静默永久删除（落盘单行内唯一的真实换行即写
    # 侧追加的 \n，json 对 \r 等控制符恒转义；行尾 .strip() 兜住 \r\n）。
    for lineno, line in enumerate(text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        # 超长整数字面量（3.10.7+ 位数上限）json.loads 抛纯 ValueError，同口径跳过
        except (ValueError, RecursionError) as e:
            # RecursionError 同族防线（code-review item e19e8effc26f，先例
            # hook_engine/integration_verify）：深嵌套手编行 json.loads 抛
            # RecursionError（RuntimeError 系、非 JSONDecodeError 子类），
            # 漏捕令单行冲出逐行循环、整个读取失败，违背「坏行跳过」读侧契约
            _logger.warning("evolution: items.jsonl 第 %s 行 JSON 损坏已跳过: %s", lineno, e)
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("id"), str):
            continue
        out[rec["id"]] = rec
    return out


def read_items(project_root) -> Dict[str, dict]:
    """读取 ``.fenix/evolution/items.jsonl``，按 id 建索引返回 dict。

    文件不存在按空集合处理；单行 JSON 损坏记 WARNING 后跳过（MUST NOT 让
    整个读取失败——dashboard 列表端点依赖此容错）。TODO 2.2。
    """
    path = items_path(project_root)
    # code-review item 00fcaceee0cf：裸 is_file() 把父目录不可执行/权限拒绝等
    # OSError 一并吞成 False，静默返回空集合且无留痕（dashboard 列表端点静默
    # 呈现空台账、known_ids 返回空集合会让已入库条目被重新选中覆盖）。与
    # scan_ready_projects/clear_todo 同口径经 _path_access_error 三态探测，
    # 不可访问时 WARNING 留痕后再按空集合容错返回（容错语义不变，只补留痕）。
    acc_err = _path_access_error(path)
    if acc_err is not None:
        _logger.warning("evolution: items.jsonl 不可访问，按空集合容错返回: %s: %s", path, acc_err)
        return {}
    if not path.is_file():
        return {}
    try:
        # errors="replace"：坏 UTF-8 字节降级为替换符、由逐行 JSON 解析自然
        # 兜底，否则 UnicodeDecodeError 会从全部读写路径穿透（365a1932a94c）
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        _logger.warning("evolution: 读取 items.jsonl 失败: %s", e)
        return {}
    return _parse_items_text(text)


def write_items(project_root, records: Iterable[dict]) -> None:
    """全量写回 items.jsonl（读-改-写 + flock + 原子替换展开见 upsert_items）。

    每条一行 JSON；records MUST 是可迭代的记录（逐条为含 id 字段的 dict），
    MUST NOT 传 id→记录 dict——实现直接遍历 records，传 dict 会把键字符串
    当记录全部丢弃、全量写回空文件（既有条目全部丢失）。同一 id 只保留
    一条（后写覆盖先写）。记录非 dict 或缺字符串 id 时抛 TypeError
    （与 upsert_item 同口径快速失败，不做静默丢弃）；校验在写回前完成，
    异常时 items.jsonl 保持原样不被覆盖。
    """
    # code-review item 0f1a54886379：把 docstring 契约变成运行期保证——
    # 误传 id→记录 dict 时快速失败（TypeError），不留「静默清空全量条目、
    # 既有条目全部丢失」的无告警数据丢失通道。
    if isinstance(records, dict):
        raise TypeError(
            "write_items 期望记录的可迭代对象（逐条为含 id 字段的 dict），"
            "不应传 id→记录 dict；如需全量写回请传 records.values()"
        )
    recs: Dict[str, dict] = {}
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("id"), str):
            # code-review item ded46e2a46f7：与 upsert_item（a820db66d8fa）
            # 同口径快速失败——write_items 是全量覆盖写入口，缺字符串 id 的
            # 记录若被静默丢弃，会在写回结果中无告警丢失。
            raise TypeError(
                "write_items 期望逐条为含字符串 id 字段的 dict，"
                "记录缺 id 无法定位写回键"
            )
        recs[rec["id"]] = rec

    path = items_path(project_root)

    def _do() -> None:
        # 序列化口径（id 升序排序键、json.dumps 参数、逐条一行加换行）收口到
        # _write_items_unlocked 单点定义，不再内联重复——否则改落盘格式需两处
        # 同步，漏改其一即锁内/锁外写出口径分叉；本函数不加锁，锁语义仍由
        # 外层 _with_lock 表达。
        _write_items_unlocked(path, recs)

    _with_lock(path, _do)


def upsert_item(project_root, record: dict) -> None:
    """写回单条条目记录（读-改-写，锁内原子；同 id 更新而非追加）。

    design「daemon 与 Dashboard 同时写同一存储」缓解：flock + tempfile +
    rename 原子替换，单条更新粒度小、无长事务。MUST NOT 在锁内二次加锁。
    """
    rec = dict(record)
    # code-review item a820db66d8fa：入参契约快速失败（与 write_items 同风格）
    # ——记录缺字符串 id 时以裸 KeyError 从 _with_lock 穿透给调用方，难定位。
    if not isinstance(rec.get("id"), str):
        raise TypeError("upsert_item 期望含字符串 id 字段的单条记录，记录缺 id 无法定位写回键")
    path = items_path(project_root)

    def _do() -> None:
        current = _read_items_unlocked(path)
        current[rec["id"]] = rec
        _write_items_unlocked(path, current)

    _with_lock(path, _do)


def known_ids(project_root) -> set:
    """items.jsonl 全量 id 集合（去重权威，design D4）。"""
    return set(read_items(project_root).keys())


def _read_items_unlocked(path: Path) -> Dict[str, dict]:
    """锁内使用的 items.jsonl 读取（等价 read_items 但路径直传、不加锁）。

    行级解析与 read_items 共用 _parse_items_text（锁内/锁外读取口径不分叉），
    锁语义仍由调用方的外层 _with_lock 表达——本函数 MUST NOT 加锁。
    """
    # code-review item 00fcaceee0cf：与 read_items 同口径经 _path_access_error
    # 三态探测，不可访问（权限/IO 等 OSError 且非不存在类）记 WARNING 留痕后
    # 按空集合容错返回——accept_item/reject_item 锁内读取静默空会误报「条目
    # 不存在」且无日志可定位。探测只 stat 不加锁，不违反本函数 MUST NOT 加锁
    # 约束；「不存在」仍走下方 is_file() 分支按空集合静默返回。
    acc_err = _path_access_error(path)
    if acc_err is not None:
        _logger.warning("evolution: items.jsonl 不可访问，按空集合容错返回: %s: %s", path, acc_err)
        return {}
    if not path.is_file():
        return {}
    try:
        # errors="replace"：与 read_items 同参（365a1932a94c），坏 UTF-8 字节
        # 降级为替换符、由 _parse_items_text 逐行 JSON 解析自然兜底——否则
        # UnicodeDecodeError 会从 accept_item/reject_item/delete_item/upsert_item
        # 的锁内路径穿透（非 OSError、不在捕获列表内），与「单行 JSON 损坏
        # 记 WARNING 后跳过」的容错口径不一致。
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        # code-review item 680591e64e3b：与 read_items 同口径补 WARNING 留痕——
        # 锁内静默空集合会使 accept/ingest 的写回把仅含新记录的 dict 全量写回
        # items.jsonl，短暂 IO 故障下既有台账被单记录覆盖且无日志可定位。
        # 容错语义不变，只补可定位性。
        _logger.warning("evolution: 读取 items.jsonl 失败: %s", e)
        return {}
    return _parse_items_text(text)


def _write_items_unlocked(path: Path, records: Dict[str, dict]) -> None:
    """锁内使用的 items.jsonl 全量写回（读-改-写的写侧收口，与
    _read_items_unlocked 同范式；code-review item 8aa4ff6154be）。

    序列化口径（id 升序排序键、json.dumps 参数、逐条一行 + 换行）与
    write_items/upsert_item 现状逐字一致，MUST NOT 改变落盘格式；锁语义仍由
    调用方的外层 _with_lock 表达——本函数 MUST NOT 加锁。已在锁内的路径
    （upsert_item/accept_item._persist/reject_item/delete_item）MUST NOT 直接
    走 upsert_item/read_items 写回：同进程对同一把 ``.items.jsonl.lock`` 二次
    flock 会自阻塞（见 _with_lock），统一收口到本函数后序列化口径单点化，
    改口径不再四处同步。
    """
    content = "".join(json.dumps(records[k], ensure_ascii=False) + "\n" for k in sorted(records))
    fs_utils.atomic_write_text(path, content)


# ── 任务 2.3：水位 state.json 读写 ──────────────────────────────────


def watermarks_path(project_root) -> Path:
    return evolution_dir(project_root) / "state.json"


def _normalize_watermarks(data: Any) -> Dict[str, dict]:
    """水位字段校验/归一化单点收口，``read_watermarks`` / ``write_watermarks``
    / ``advance_watermark`` 锁内读取共用同一口径（读写往返数据不得分叉，
    item bd65361dc103；advance_watermark 的内联副本已收编至此，code-review
    item c1bd7a65fa15）。

    逐项目校验：``wm`` 非 dict 跳过、``last_analyzed_at`` 须非空字符串、
    ``last_run_id`` 非字符串兜底空串；顶层非 dict 返回空 dict。
    """
    out: Dict[str, dict] = {}
    if not isinstance(data, dict):
        return out
    for proj, wm in data.items():
        if not isinstance(wm, dict):
            continue
        last_at = wm.get("last_analyzed_at")
        if not isinstance(last_at, str) or not last_at:
            continue
        out[proj] = {
            "last_analyzed_at": last_at,
            "last_run_id": (
                wm.get("last_run_id") if isinstance(wm.get("last_run_id"), str) else ""
            ),
        }
    return out


def read_watermarks(project_root) -> Dict[str, dict]:
    """读取水位 ``state.json``：``{project: {last_analyzed_at, last_run_id}}``。

    读取时字段缺失/非法按「从未分析」处理（返回空 dict / 跳过该键），
    不抛异常。2.3。
    """
    path = watermarks_path(project_root)
    # code-review item d580a40d6824：裸 is_file() 把权限拒绝等 OSError 一并吞
    # 成 False，水位被静默按「从未分析」清零且无留痕（state.json 权限异常时
    # 项目被反复全量重分析）。与 read_items 同口径经 _path_access_error 三态
    # 探测，不可访问时 WARNING 留痕后按空水位容错返回（「不存在」路径行为不变）。
    acc_err = _path_access_error(path)
    if acc_err is not None:
        _logger.warning("evolution: 水位 state.json 不可访问，按空水位容错返回: %s: %s", path, acc_err)
        return {}
    if not path.is_file():
        return {}
    try:
        # errors="replace"：坏字节降级为替换符、由 json.loads 判失败走上方容
        # 错分支——UnicodeDecodeError 非 OSError、不在捕获列表内，裸穿透会
        # 掀翻循环外调用方（scan_ready_projects）的整轮就绪扫描（与
        # items.jsonl/todo.md 同口径，code-review 365a1932a94c，item
        # 649eda334961）
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, RecursionError):
        # RecursionError：深嵌套损坏 state.json 与 JSON 语法坏同口径按空水位
        # 容错返回（code-review item e19e8effc26f，与同族先例 hook_engine/
        # integration_verify 对齐），漏捕会掀翻 scan_ready_projects 整轮扫描
        return {}
    return _normalize_watermarks(data)


def write_watermarks(project_root, data: Dict[str, dict]) -> None:
    """全量写回水位 state.json（flock + 原子替换）。"""
    path = watermarks_path(project_root)
    cleaned = _normalize_watermarks(data)
    content = json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n"

    def _do() -> None:
        fs_utils.atomic_write_text(path, content)

    _with_lock(path, _do)


def advance_watermark(project_root, project: str, snapshot_at: str, run_id: str) -> None:
    """推进某项目水位（仅分析 run 成功落地后调用；2.3）。

    snapshot_at MUST 由调用方传入本轮 run 启动时捕获的快照时刻
    （MUST NOT 落地时取 now()——避免漏掉 run 执行期间新写入的条目）。
    锁内读-改-写 + 原子替换。
    """
    path = watermarks_path(project_root)

    def _do() -> None:
        current: Dict[str, dict] = {}
        # code-review item d580a40d6824：锁内读取同 read_watermarks 口径经
        # _path_access_error 三态探测（裸 is_file() 会把权限异常静默吞成
        # 「无既有水位」）；「不存在」路径行为不变。stat 不可访问（item
        # 2e85e6f645c2）与可 stat 但不可读（e3e14d958b9c）同口径放弃推进：
        # 空水位容错推进会把只含本项目的 current 整体写回，抹掉其他项目的
        # 水位（正是 d580a40d6824 要防的形态）。
        acc_err = _path_access_error(path)
        if acc_err is not None:
            _logger.warning(
                "evolution: 水位 state.json 不可访问，放弃本次水位推进（不写回）: %s: %s",
                path, acc_err,
            )
            return
        elif path.is_file():
            try:
                # errors="replace"：坏字节降级为替换符、由 json.loads 判失败走
                # 下方容错分支——UnicodeDecodeError 非 OSError、不在捕获列表
                # 内（与 365a1932a94c 同口径，code-review item 649eda334961）
                loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (ValueError, RecursionError) as e:
                # RecursionError（深嵌套损坏）与 JSON 语法坏同口径：WARNING
                # 留痕后放弃本次推进（code-review item e19e8effc26f）
                # code-review item f207dbabe2ed：JSON 损坏不能静默当空水位——
                # 同下方 OSError 分支口径，空水位容错推进会把只含本项目的
                # current 整体写回，抹掉其他项目的水位（正是 d580a40d6824 要
                # 防的形态，且无任何留痕）。WARNING 留痕后放弃本次推进
                # （不写回），交下一检查点自然重试。
                _logger.warning(
                    "evolution: 水位 state.json JSON 损坏，放弃本次水位推进（不写回）: %s: %s",
                    path, e,
                )
                return
            except OSError as e:
                # code-review item e3e14d958b9c：可 stat 但不可读（如权限 000
                # 而父目录可写、瞬时 EIO）的读取故障不能静默当空水位——空水
                # 位容错推进会把只含本项目的 current 整体写回，抹掉其他项目
                # 的水位（正是 d580a40d6824 要防的形态，且无任何留痕）。
                # WARNING 留痕后放弃本次推进（不写回），下一检查点自然重试。
                _logger.warning(
                    "evolution: 水位 state.json 不可读，放弃本次水位推进（不写回）: %s: %s",
                    path, e,
                )
                return
            # 归一化收口到 _normalize_watermarks（与读写路径同口径防形态漂移，
            # item bd65361dc103；code-review item c1bd7a65fa15 删内联副本）
            current = _normalize_watermarks(loaded)
        current[project] = {
            "last_analyzed_at": snapshot_at,
            "last_run_id": run_id,
        }
        content = json.dumps(current, ensure_ascii=False, indent=2) + "\n"
        fs_utils.atomic_write_text(path, content)

    _with_lock(path, _do)


def _parse_iso(value: str) -> Optional[datetime]:
    """ISO8601 时间解析为时区感知 UTC；失败返回 None（按未就绪/从未分析处理）。

    解析内核收拢至 timelib.parse_ts（add-timelib-consolidation-layer 3.5）：
    naive（无时区）输入按本地时区解读（timelib 唯一策略；原「附本地 tzinfo
    再转 UTC」内联实现删除，语义不变——self_review 写
    ``datetime.now().isoformat()`` 即本地 naive），统一折算 UTC，保证与
    水位（UTC aware）可比。结尾 ``Z`` 后缀同口径归一（Python 3.10 的
    fromisoformat 不认 Z，code-review item 8f824069987d）。
    """
    dt = timelib.parse_ts(value)
    if dt is None:
        return None
    try:
        return dt.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        # 极端偏移时间戳折算 UTC 越界，按不可解析处理（None → 不就绪/保留侧）
        return None


# ── 任务 2.4：就绪扫描 ──────────────────────────────────────────────


def _path_access_error(p: Path) -> Optional[OSError]:
    """区分「不存在」与「不可访问」的 stat 探测（code-review item 5512a028b1d1）。

    ``Path.is_file()`` 把权限不足等 OSError 一并吞成 False，「确实不存在」
    （正常不就绪）与「不可访问」（需留痕）无法区分。返回：``None`` = 不存在
    （含父级非目录）或可正常 stat（后者由调用方用 ``is_file()`` 终判非常规
    文件）；非 ``None`` = 访问被拒/IO 异常的原始 OSError（调用方留痕）。
    """
    try:
        p.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        return e
    return None


def scan_ready_projects(registry_projects, project_root) -> List[dict]:
    """按 registry 项目逐判定就绪，返回就绪项目 [{name, path, todo_md}]。

    就绪判定（spec「自进化触发与就绪扫描」）：
    - ``<proj>/.fenix/self_review_state.json`` 缺失 → 不就绪；
    - ``last_run_at`` 不可解析 → 不就绪（记 DEBUG/INFO，MUST NOT 告警）；
    - ``last_run_at`` 不晚于该项目水位 ``last_analyzed_at`` → 不就绪
      （无水位记录视为从未分析：last_run_at 存在即就绪）；
    - ``<proj>/.fenix/todo.md`` 不存在或去空白后为空 → 不就绪；
    - 其余 → 就绪。

    registry 读取失败 MUST 抛给调用方（检查点统一捕获）。项目内文件「确实
    不存在」按不就绪跳过；「不可访问」（权限/IO 等 OSError 且非不存在类）
    MUST 记 WARNING 留痕后按不就绪跳过——不在本函数静默吞掉，也不因单项目
    IO 异常中断整轮扫描（code-review item 5512a028b1d1 将原「不可访问 MUST
    抛出」契约收窄为留痕）。就绪项目 MUST 携带剥离已处理条目后的 todo.md 可
    用文本（usable_text，不含已处理条目；同轮一个 claude 进程拿到多份
    todo.md）。
    """
    watermarks = read_watermarks(project_root)
    ready: List[dict] = []
    for proj in registry_projects or []:
        if not isinstance(proj, dict):
            continue
        path = proj.get("path")
        name = proj.get("name") or (Path(path).name if path else "")
        if not path:
            continue
        proot = Path(path)

        state_file = proot / ".fenix" / "self_review_state.json"
        acc_err = _path_access_error(state_file)
        if acc_err is not None:
            # code-review item 5512a028b1d1：不可访问（权限/IO）MUST 留痕，
            # 不静默吞成「不存在」；按不就绪跳过、不向调用方抛出——单项目
            # IO 异常不中断整轮扫描。
            _logger.warning(
                "evolution: 项目 %s 的 self_review_state.json 不可访问，按不就绪跳过: %s",
                name,
                acc_err,
            )
            continue
        if not state_file.is_file():
            _logger.debug("evolution: 项目 %s 无 self_review_state.json，不就绪", name)
            continue
        try:
            # errors="replace"：坏 UTF-8 字节降级为替换符、由 json.loads 自然判
            # 失败走下方 INFO 跳过分支——UnicodeDecodeError 非 OSError、不在捕获
            # 列表内，裸穿透会中断整轮扫描（与 items.jsonl/todo.md 同口径，
            # code-review 365a1932a94c）
            state = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError, RecursionError) as e:
            # RecursionError 同族防线（code-review item db156913e5f6）：深嵌套
            # 损坏 state 文件 json.loads 抛 RecursionError（RuntimeError 系、
            # 非 JSONDecodeError 子类），漏捕会冲出本函数中断整轮就绪扫描；
            # 与 read_watermarks/advance_watermark 同口径按「不可读（不就绪）」跳过。
            _logger.info(
                "evolution: 项目 %s 的 self_review_state.json 不可读（不就绪）: %s", name, e
            )
            continue
        if not isinstance(state, dict):
            _logger.debug("evolution: 项目 %s 的 self_review_state.json 顶层不是对象，不就绪", name)
            continue
        last_run_at = _parse_iso(state.get("last_run_at"))
        if last_run_at is None:
            _logger.debug("evolution: 项目 %s 的 last_run_at 缺失或不可解析，不就绪", name)
            continue

        wm = watermarks.get(name)
        if wm:
            last_analyzed = _parse_iso(wm.get("last_analyzed_at"))
            if last_analyzed is not None and last_run_at <= last_analyzed:
                _logger.debug("evolution: 项目 %s 的 last_run_at 不晚于水位，不就绪", name)
                continue

        todo = proot / ".fenix" / "todo.md"
        acc_err = _path_access_error(todo)
        if acc_err is not None:
            _logger.warning(
                "evolution: 项目 %s 的 todo.md 不可访问，按不就绪跳过: %s", name, acc_err
            )
            continue
        if not todo.is_file():
            _logger.debug("evolution: 项目 %s 无 todo.md，不就绪", name)
            continue
        try:
            # errors="replace"：坏字节降级为替换符、由条目解析自然兜底，否则
            # UnicodeDecodeError 会穿透 OSError 捕获掀翻整轮就绪扫描
            # （code-review 365a1932a94c）
            todo_text = todo.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            _logger.info("evolution: 项目 %s 的 todo.md 不可读（不就绪）: %s", name, e)
            continue
        if not todo_text.strip():
            _logger.debug("evolution: 项目 %s 的 todo.md 为空，不就绪", name)
            continue
        # 剥离已处理条目（带处理标记）：分析 run 的输入不含它们，避免重复处理；
        # 剥完一条不剩则本项目不就绪，直接省掉整轮分析
        usable_text = strip_processed_entries(todo_text)
        # [fenix-ignore:ceeb35073a06] 此解析兼任「全部已标记则不就绪」非空门控；编排层（fenixd.py）确会二次解析同一文本，但复用需跨模块改 ready 项契约形状（todo_entries 键），单次小文件解析开销不值该扰动
        if not parse_todo_entries(usable_text):
            _logger.debug("evolution: 项目 %s 无未处理的 todo 条目（全部已标记），不就绪", name)
            continue
        ready.append({"name": name, "path": str(proot), "todo_md": usable_text})
    return ready


# ── 任务 2.5：todo.md 条目解析 ──────────────────────────────────────


def _warn_orphan_todo_marker_once(message: str, line_text: str) -> None:
    """孤立处理标记行告警（按行文本进程生命周期去重，热路径防刷屏）。"""
    if line_text in _ORPHAN_TODO_MARKERS_WARNED:
        return
    _ORPHAN_TODO_MARKERS_WARNED.add(line_text)
    _logger.warning(message, line_text)


def parse_todo_entries(text: str) -> List[dict]:
    """解析 todo.md 为条目列表（2.5）。

    结构：``## YYYY-MM-DD`` 切日期节 → ``### 浪费|失误|可改进`` 切小节 →
    ``- **<标题>**`` 起一条并收集其后的 ``  - 影响：…`` 等四字段嵌套行
    （与 core/self_review.py:_render_entry_lines 的渲染格式对齐）。

    - ``- （当日无）`` 占位与无法归类的行 MUST 跳过且不使解析失败；
    - 小节名不在三值枚举内的条目 MUST 跳过并记一次 WARNING（进程生命周期
      内每节一次，见 _UNKNOWN_TODO_SECTIONS_WARNED）。

    Returns: [{date_section, section, title, impact, evidence, analysis,
    suggestion}]（无 project，由调用方注入）。
    """
    entries: List[dict] = []
    date_section = ""
    current_section = ""
    current_entry: Optional[dict] = None
    current_fields: Dict[str, str] = {}

    def _flush_entry() -> None:
        nonlocal current_entry, current_fields
        if current_entry is not None:
            # 小节名不在三值枚举内的条目 MUST 跳过（含未知小节置空的条目）；
            # 带处理标记的条目（已被自进化处理过）同样 MUST 跳过，避免重复处理
            if (
                current_entry.get("section") in TODO_SECTIONS
                and current_entry.get("title")
                and not current_entry.get("_processed")
            ):
                current_entry.update(current_fields)
                entries.append(current_entry)
        current_entry = None
        current_fields = {}

    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue

        m = _TODO_DATE_RE.match(raw_line)
        if m:
            _flush_entry()
            date_section = m.group(1)
            current_section = ""
            continue

        m = _TODO_SECTION_RE.match(raw_line)
        if m:
            _flush_entry()
            section_name = m.group(1).strip()
            if section_name not in TODO_SECTIONS:
                if section_name not in _UNKNOWN_TODO_SECTIONS_WARNED:
                    _logger.warning(
                        "evolution: todo.md 小节 %r 不在三值枚举 %s 内，" "其下条目跳过",
                        section_name,
                        list(TODO_SECTIONS),
                    )
                    _UNKNOWN_TODO_SECTIONS_WARNED.add(section_name)
                current_section = ""
            else:
                current_section = section_name
            continue

        # 条目标题行：- **<标题>**
        m = _TODO_ENTRY_RE.match(raw_line)
        if m:
            _flush_entry()
            current_entry = {
                "date_section": date_section,
                "section": current_section,
                "title": m.group(1).strip(),
            }
            current_fields = {}
            continue

        # 空小节占位：- （当日无）。按整行精确匹配（写入方 core/self_review.py
        # 唯一渲染形态 f"- {EMPTY_MARKER}"，无缩进、无字段内容）；不用子串包
        # 含——含占位子串的四字段行（如「  - 影响：（当日无）明显异常」）会
        # 在此被提前吞掉、字段值静默丢失（code-review item 109a5b1c4c6c）。
        # 轻微手工变体（无空格「-（当日无）」、裸「（当日无）」）不再命中本
        # 分支，落入后续非字段/非缩进分支被自然忽略，同样不成条、不报错。
        stripped = raw_line.strip()
        if stripped == f"- {_EMPTY_MARKER}":
            continue

        # 处理标记行：仅在其紧跟条目标题行（该条目尚未收集任何字段）时才
        # 生效——整条标记为已处理（flush 时丢弃）；孤立标记行（其标题行已被
        # 手工删除/改写后残留，含当前无任何条目块的形态）只告警并跳过自身，
        # 不连坐其它条目。告警判断先于 current_entry 空判：条目块外的孤立
        # 标记行同样留痕，与 strip_processed_entries 的告警口径对齐
        # （code-review item faa0eae85057）。
        if _TODO_MARKER_RE.match(raw_line):
            if current_entry is not None and not current_fields:
                current_entry["_processed"] = True
            else:
                _warn_orphan_todo_marker_once(
                    "evolution: todo.md 孤立处理标记行（未紧跟条目标题行），已忽略: %s",
                    stripped,
                )
            continue

        if current_entry is None:
            # 无法归类（可能在条目块外）→ 跳过
            continue

        # 四字段嵌套行：  - 影响：…
        m = _FIELD_RE.match(raw_line)
        if m and m.group(1).strip() in _FIELD_LABEL_SET:
            label = m.group(1).strip()
            key = _FIELD_LABEL_MAP.get(label)
            if key:
                if key in current_fields:
                    current_fields[key] += f"\n{m.group(2).strip()}"
                else:
                    current_fields[key] = m.group(2).strip()
            continue

        # 其它带缩进行：当前字段续行（多行值场景），无字段则跳过
        if raw_line.startswith((" ", "\t")) and current_fields:
            last_key = list(current_fields.keys())[-1]
            if stripped and not stripped.startswith("-"):
                current_fields[last_key] += f"\n{stripped}"
            elif stripped:
                # 以「-」开头的续行（字段下的二级列表项、未知标签行等）不并入
                # 字段值：并入会把未知标签/嵌套标题文本混进上一字段的值，污染
                # 四字段结构化契约（规范写入方字段值恒为单行）。此处取「丢弃 +
                # 留痕」而非静默吞掉；用 DEBUG 而非 WARNING——本函数在就绪巡
                # 检热路径上被高频调用，告警级别会刷屏。
                _logger.debug(
                    "evolution: todo.md 字段续行以「-」开头，未并入字段 %s（丢弃）: %s",
                    last_key,
                    stripped,
                )
            continue

    _flush_entry()
    return entries


# ── todo.md 处理标记（回写与跳过）────────────────────────────────────
#
# 条目被自进化处理过（分析 run 落地、或用户接受/拒绝/删除）后，在其标题行正
# 下方写入一行标记。标记同时是「已处理」的权威信号：解析跳过它、分析 run 的
# 输入文本里也剥离它，从而避免同一 todo 条目被反复分析。


def _verdict_segment(verdict: dict) -> str:
    """AI 结论三段式（措辞与前端 verdictSummary 一致）。"""

    def _tri(value, yes: str, partial: str, no: str) -> str:
        return yes if value == "yes" else partial if value == "partial" else no

    return " / ".join(
        [
            "问题" + _tri(verdict.get("problem_exists"), "成立", "部分成立", "不成立"),
            "建议" + _tri(verdict.get("suggestion_sound"), "合理", "部分合理", "不合理"),
            "✓ 值得立项" if verdict.get("worth_spec") else "— 不需要",
        ]
    )


def _disposition_from_status(status) -> str:
    """条目状态 → 人类处理意见文案。"""
    if status in ("accepted", "auto_accepted"):
        return "接受"
    if status == "rejected":
        return "拒绝"
    return "待处理"


def render_todo_marker(item: dict, disposition: Optional[str] = None, deleted: bool = False) -> str:
    """生成标记行（含缩进）。不需要立项的条目只有 AI 结论，无处理/删除段。"""
    verdict = item.get("verdict") if isinstance(item.get("verdict"), dict) else {}
    line = f"{TODO_MARKER_KEY}：{_verdict_segment(verdict)}"
    if verdict.get("worth_spec"):
        line += f" · 处理：{disposition or '待处理'}" f" · 删除：{'是' if deleted else '否'}"
    return _TODO_MARKER_INDENT + line


def apply_marker_to_lines(lines: List[str], item: dict, marker: str):
    """在 lines 里定位该条目并写入/更新标记行；找不到返回 None（不改动）。

    定位口径与 item_id 同源：``## <date_section>`` → ``### <section>`` →
    ``- **<title>**``，三者缺一不可。已有标记行则原地替换（幂等），否则插到
    标题行正下方。
    """
    date_section = str(item.get("date_section") or "")
    section = str(item.get("section") or "")
    title = str(item.get("title") or "")
    if not (date_section and section and title):
        return None
    in_date = False
    in_section = False
    for i, line in enumerate(lines):
        m = _TODO_DATE_RE.match(line)
        if m:
            in_date = m.group(1) == date_section
            in_section = False
            continue
        m = _TODO_SECTION_RE.match(line)
        if m:
            in_section = in_date and m.group(1).strip() == section
            continue
        if not (in_date and in_section):
            continue
        m = _TODO_ENTRY_RE.match(line)
        if not m or m.group(1).strip() != title:
            continue
        out = list(lines)
        # 既有标记定位与 strip_processed_entries/_flush 同口径（code-review
        # item 3385071fcc54）：条目块内（日期/小节/其他条目标题行即出块终止，
        # 不越块触碰其他条目的标记）自标题行正下方按序扫描，其间全部
        # _ignorable_before_marker 可忽略行（空白行、未知标签行、续行、非缩
        # 进纯文本行）不阻断判定；遇四字段行（唯一不可忽略形态）终止扫描、
        # 维持插入不替换——该形态下旧标记在 strip/parse 侧本应判孤立。此前
        # 仅跳空白行：夹未知标签行/续行/非缩进纯文本行时匹配不到旧标记，每
        # 次写入都再插一行新标记、旧标记连同陈旧处置文案永久滞留（部分形态
        # 还触发孤立标记行 WARNING），违反上方「原地替换（幂等）」承诺。
        j = i + 1
        while j < len(out) and not _TODO_MARKER_RE.match(out[j]):
            blocked = (
                not _ignorable_before_marker(out[j])
                or _TODO_DATE_RE.match(out[j])
                or _TODO_SECTION_RE.match(out[j])
                or _TODO_ENTRY_RE.match(out[j])
            )
            if blocked:
                break
            j += 1
        if j < len(out) and _TODO_MARKER_RE.match(out[j]):
            out[j] = marker
        else:
            out.insert(i + 1, marker)
        return out
    return None


def _ignorable_before_marker(line: str) -> bool:
    """标记行「紧跟标题行」判定中可忽略的行：不写入 current_fields 的行。

    与 parse_todo_entries 的 current_fields 收集口径单源对齐（code-review
    item 066161cd80de / cdc2b0693d6b / 9cd5c32ea758）：parse 侧唯一能让标
    记失效的行形态是四字段行（_FIELD_RE 命中且标签在四字段集合内，写入
    current_fields），它也是此处唯一不可忽略的形态。其余行在 parse 侧均不
    改变 current_fields，strip 侧必须同判——否则同一文件形态下 strip 判标
    记孤立（只剔标记、整块保留进分析输入）、parse 判整条已处理（丢弃），
    条目被重复分析，apply_marker_to_lines 原地插新标记后旧标记沦为孤立告
    警源：

    - 未知标签行（_FIELD_RE 命中但标签不在四字段集合，item 066161cd80de）；
    - 裸缩进续行（无「- 标签：」形态；parse 侧续行分支要求 current_fields
      非空才并入既有字段值，不可能把空集合变非空，item cdc2b0693d6b）；
    - 非缩进纯文本行（既不匹配 _FIELD_RE 也不满足续行缩进谓词，逐分支落
      空，如手工编辑加在标题与标记行之间的正文，item 9cd5c32ea758）。

    已收集四字段之后的行不受此处豁免影响——_flush 按序扫描，四字段行（非
    可忽略行）先阻断，与 parse 侧「有字段后标记即孤立」的口径一致。
    """
    if not line.strip():
        return True
    fm = _FIELD_RE.match(line)
    if fm:
        return fm.group(1).strip() not in _FIELD_LABEL_SET
    # 非字段行（未知标签行已在上方返回）：与 parse 侧一致，均不写入
    # current_fields，不阻断其后标记行的「已处理」判定
    return True


def strip_processed_entries(text: str) -> str:
    """剥离带处理标记的条目整块（标题 + 其缩进行），供分析 run 的输入使用。

    处理标记行仅在其紧跟条目标题行（其间除四字段行外不写入 current_fields
    的行——空白行、未知标签行、续行、非缩进纯文本行——均忽略，四字段行挡
    下判定，与 parse_todo_entries 的字段收集口径一致）时才生效：此时整块
    视为已处理并剥离。孤立标记行（其标题行已被手工删除/改写后残留）不连坐
    所在块，仅剔除标记行本身并记 WARNING。
    """
    out: List[str] = []
    block: List[str] = []

    def _flush() -> None:
        # 块首标题行（block[0]）之后按序扫描：遇到处理标记行即整块已处理；
        # 遇到四字段行（非可忽略行）则标记不生效；其余不写入 current_fields
        # 的行（空白行/未知标签行/续行/非缩进纯文本行）不阻断判定（code-
        # review item 066161cd80de、cdc2b0693d6b、9cd5c32ea758，见
        # _ignorable_before_marker）
        marked = False
        for l in block[1:]:
            if _TODO_MARKER_RE.match(l):
                marked = True
                break
            if not _ignorable_before_marker(l):
                break
        if not marked:
            out.extend(block)
        block.clear()

    for line in text.splitlines():
        if _TODO_DATE_RE.match(line) or _TODO_SECTION_RE.match(line) or _TODO_ENTRY_RE.match(line):
            _flush()
            if _TODO_ENTRY_RE.match(line):
                block.append(line)
            else:
                out.append(line)
            continue
        if _TODO_MARKER_RE.match(line):
            # 标记行仅紧跟标题行（其间只夹不写入 current_fields 的行——空
            # 白行/未知标签行/续行/非缩进纯文本行——与既有标记行，与 _flush
            # 及 parse_todo_entries 口径一致）才生效；孤立标记行不连坐所在
            # 块，仅剔除标记行本身
            if block and all(
                _TODO_MARKER_RE.match(l) or _ignorable_before_marker(l) for l in block[1:]
            ):
                block.append(line)
            else:
                _warn_orphan_todo_marker_once(
                    "evolution: todo.md 孤立处理标记行（未紧跟条目标题行），已剔除: %s",
                    line.strip(),
                )
            continue
        if block:
            block.append(line)
        else:
            out.append(line)
    _flush()
    # code-review item 18b41ba41b91：尾换行按输入保真——输入以换行结尾才补
    # 尾换行，空输入返回空串、无尾换行输入不再被补齐，使「无条目」与「空白」
    # 两形态可区分（判空调用方对空输入不再误读为非空空白文本）
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _resolve_project_path_by_name(project_name: str) -> Optional[Path]:
    """项目名 → 项目根路径（经 dashboard registry 解析，best effort）。

    解析失败（未注册、registry 不可用）返回 None——调用方按「跳过回写」处理，
    MUST NOT 因此影响分析/接受/删除主流程。懒导入避免 core.evolution 与
    core.dashboard 的模块级循环依赖。
    """
    if not project_name:
        return None
    try:
        from core.dashboard.registry import Registry

        for proj in Registry().discover() or []:
            if not isinstance(proj, dict):
                continue
            if (proj.get("name") or "") != project_name:
                continue
            path = proj.get("path")
            return Path(path) if path else None
    except Exception as e:  # noqa: BLE001 —— 解析失败不影响主流程
        _logger.debug("evolution: 项目 %s 路径解析失败: %s", project_name, e)
    return None


def clear_todo(project_path) -> dict:
    """把项目 ``.fenix/todo.md`` 截断为空（自省内容清理，保留文件本体）。

    截断而非删除：todo.md 被各项目 git 追踪，删除会在工作区显示为 deletion
    且要等下一轮自省才重建；空文件对 ``parse_todo_entries`` 等价于无条目，
    diff 也更干净。MUST NOT 触碰 ``.fenix/evolution/`` 下的 items.jsonl /
    草稿 / 水位——清空范围仅限 todo.md 这一个上游输入。

    - 项目无 ``.fenix/`` 目录或 todo.md 本就不存在 → ``existed: False``
      且不创建任何目录（MUST NOT 替无 todo 的项目凭空 mkdir）；
    - todo.md 不可访问（权限/IO 等 OSError 且非不存在类）→ ``ok: False``
      并写 WARNING 留痕（与 ``scan_ready_projects`` 同口径，不静默报成功）；
    - 与每日自省追加（``self_review._append_todo``）及自进化标记回写
      （``write_todo_marker``）共用同一把 flock，避免读-改-写交错；
    - 失败收敛进返回值，MUST NOT 抛异常（调用方为 dashboard 端点，
      多项目逐个清理时单个失败不应中断其余）。

    Returns: ``{ok, path, existed, error}``。
    """
    todo = Path(project_path) / ".fenix" / "todo.md"
    outcome: Dict[str, Any] = {
        "ok": False,
        "path": str(todo),
        "existed": False,
        "error": None,
    }
    # code-review item 893d537894b2：裸 is_file() 把 EACCES 等 OSError 吞成
    # False、按「无 todo.md 无需清理」误报成功；与 scan_ready_projects 同口径
    # 用 _path_access_error 三态探测，不可访问时 ok=False 并留痕。
    acc_err = _path_access_error(todo)
    if acc_err is not None:
        outcome["error"] = f"todo.md 不可访问: {acc_err}"
        _logger.warning("evolution: todo.md 不可访问，跳过清理 %s: %s", todo, acc_err)
        return outcome
    if not todo.is_file():
        # 非错误：无 todo.md 的项目本就无需清理
        outcome["ok"] = True
        return outcome
    outcome["existed"] = True

    def _do() -> None:
        fs_utils.atomic_write_text(todo, "")
        outcome["ok"] = True

    try:
        _with_lock(todo, _do)
    except Exception as e:  # noqa: BLE001 —— 单个项目失败不穿透
        outcome["error"] = str(e)
        _logger.warning("evolution: 清空 todo.md 失败 %s: %s", todo, e)
    return outcome


def write_todo_marker(
    item: dict,
    disposition: Optional[str] = None,
    deleted: bool = False,
    project_path=None,
    commit: bool = True,
) -> bool:
    """把该条目的处理标记写入其项目 ``.fenix/todo.md``。

    幂等：已有标记行则原地更新，不追加第二行。定位不到条目（用户改过标题 /
    删过条目）、项目路径解析失败、todo.md 不可读一律返回 False 并记 WARNING，
    MUST NOT 抛异常——回写是附带的记录动作，失败不得影响分析/处置主流程。

    写入成功后对 tracked 的 todo.md 就地 git add + commit + push（ADR-060
    即时提交原则：tracked 文件的未提交改动滞留主树会触发滞留盘点 major 告警
    并消耗 admin 车道代提交）。``commit=False`` 关闭逐条提交——ingest_item
    批量路径传 False，由编排层批末按项目调用 ``commit_todo_marker`` 合并提交。
    """
    proot = (
        Path(project_path)
        if project_path
        else _resolve_project_path_by_name(str(item.get("project") or ""))
    )
    if proot is None:
        _logger.warning("evolution: 条目标记回写跳过——项目路径未解析: %s", item.get("project"))
        return False
    todo = Path(proot) / ".fenix" / "todo.md"
    marker = render_todo_marker(item, disposition, deleted)
    outcome = {"ok": False}

    def _do() -> None:
        try:
            # errors="replace"：坏字节降级为替换符，避免 UnicodeDecodeError
            # 穿透（回写失败不得影响主流程，code-review 365a1932a94c）
            text = todo.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            _logger.warning("evolution: todo.md 不可读，标记回写跳过: %s", e)
            return
        lines = apply_marker_to_lines(text.splitlines(), item, marker)
        if lines is None:
            _logger.warning(
                "evolution: todo.md 中未找到条目 %r（%s/%s），" "标记回写跳过",
                item.get("title"),
                item.get("date_section"),
                item.get("section"),
            )
            return
        # 尾换行按输入保真，与 strip_processed_entries 同口径（item
        # 18b41ba41b91：输入以换行结尾才补尾换行）——text.splitlines() 已丢
        # 失原文件尾换行信息，须按原文本 endswith 回判，避免无尾换行文件被
        # 静默补齐（code-review item 03484257076d）
        fs_utils.atomic_write_text(
            todo, "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        )
        outcome["ok"] = True

    try:
        _with_lock(todo, _do)
    except Exception as e:  # noqa: BLE001 —— 回写失败不穿透
        _logger.warning("evolution: 标记回写异常（已跳过）: %s", e)
    if outcome["ok"] and commit:
        # 提交动作在 todo.md 的 flock 释放后执行：git 子命令不得放入锁内，
        # 避免拉长持锁窗口阻塞 code_fix / self_review 的并发追加。
        commit_todo_marker(project_path=proot)
    return outcome["ok"]


def _git_c_env() -> dict:
    """git 子进程环境：合并 ``os.environ`` 并强制 ``LC_ALL=C``。

    单点实现收口于 ``core.fs_utils.git_c_env``：本模块原私有实现与
    ``deliverables._git_c_env`` 逐字重复，环境口径演进存在两处漏改面
    （code-review item 7ceb4ed0fe0f）。本壳仅薄委托，保留既有调用面；合并
    而非整体替换，保留调用方的 PATH 等既有环境。历史动机留档：消除
    ``_commit_todo_marker`` 良性无变更文案（``nothing to commit`` /
    ``nothing added to commit``）匹配对运行环境本地化的依赖（code-review
    item 9a333cd43cd0）。
    """
    return fs_utils.git_c_env()


# ── 回写 push 前探测与恒失败聚合（evo-fix-evolution-push-remote-probe-skip）──
# 进程内聚合状态：项目根字符串 → {"consecutive": int, "alerted_on": str}。
# 仅进程内存活，重启归零（与 config 线协议守卫告警同款限制）；连续失败计数
# 自最近一次成功 push 起累计、成功清零；当日已告警标记跨日重置（计数不清零）。
_push_aggr_state: Dict[str, Dict[str, Any]] = {}

# push 失败后的冷却登记：项目根字符串 → 最近一次 push 失败/超时的单调时刻
# （time.monotonic()）。冷却期内新 push 请求直接跳过（DEBUG 留痕）——已知
# 挂死的 remote 不逐条重烧 30s timeout（2026-11-16 批量同意事故实证：
# /root/cloud-phone push 超时，逐条 accept 各阻塞 ~30s）。成功 push 清除
# 冷却。仅进程内存活，重启归零——重启后首轮仍会真试一次。
_push_cooldown: Dict[str, float] = {}
_PUSH_COOLDOWN_SEC = 300.0

# 上述两组进程内状态的串行化锁（code-review item a8f65012b577）：主线程
# （``_push_todo_background`` 的冷却检查）与每次 push 派生的 daemon worker
# 线程（``_todo_push_fail_note`` 的 ``consecutive += 1`` 读-改-写 / 冷却登记
# / ``_todo_push_fail_reset`` 清零）并发访问，无锁存在丢失更新竞态（计数偶发
# 少计、同仓同日可能多发一条聚合 WARNING）。锁只护 dict 读写点，git push
# 子进程调用与日志发射不持锁；``_todo_push_fail_note`` / ``_todo_push_fail_reset``
# 内部自行取锁，调用方 MUST NOT 已持本锁（threading.Lock 不可重入）。
_push_state_lock = threading.Lock()

# 在飞 push 后台线程登记：daemon=True 不阻塞进程退出，集合仅用于测试观测
# （_wait_push_threads 等待 note/reset/冷却登记落定后再断言）与未来优雅关停
# 的观测面。线程结束自行 discard（_run 的 finally）。
_push_threads: set = set()


def _wait_push_threads(timeout: float = 5.0) -> bool:
    """等待全部在飞 push 后台线程结束（测试观测用，生产链路不 join）。

    push 后台化后 ``_todo_push_fail_note`` / 冷却登记 / 计数清零都在 worker
    线程完成，主线程调用方立即返回——测试直接断言日志与状态会竞态。返回
    是否全部线程在时限内结束。
    """
    # code-review item 8d5201e8be71：末尾判定复用 join 循环已取的快照——直接
    # 迭代活集合会与 worker finally 的 _push_threads.discard 并发，join 超时窗
    # 内仍有线程收尾时抛「Set changed size during iteration」穿透到测试调用方。
    snapshot = list(_push_threads)
    deadline = time.monotonic() + timeout
    for t in snapshot:
        t.join(max(0.0, deadline - time.monotonic()))
    return all(not t.is_alive() for t in snapshot)


def _git_has_remote(git: List[str]) -> bool:
    """探测目标仓 remote 配置：零 remote 返回 False（push 应跳过）。

    evolution todo 回写与 self_review ``_commit_todo`` 两车道共用本探测
    助手（单点收口避免实现漂移；knowledge_backfill 的 append/upsert 写入
    链经延迟导入共享 ``_commit_todo_marker`` 自动获得同一语义）。``git``
    为含 ``-C <repo>`` 的命令前缀。

    受管仓零 remote 时 push 结构性必败（``fatal: No configured push
    destination.``），调用方据 False 跳过 push。探测自身故障（git 异常/
    超时/非零退出）按「有 remote」保守处理——不因探测故障改变 push 语义，
    失败仍走既有 push 降级路径。
    """
    try:
        probe = subprocess.run(
            git + ["remote"],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if probe.returncode != 0:
        return True
    return bool(probe.stdout.strip())


def _todo_push_fail_reset(proot) -> None:
    """push 成功：清零该项目根的连续失败计数。

    当日已告警标记不动——同仓同日 WARNING 至多一条，成功后再失败仍等次日
    才再聚合（标记只跨日重置）。
    """
    with _push_state_lock:
        state = _push_aggr_state.get(str(proot))
        if state is not None:
            state["consecutive"] = 0


def _todo_push_fail_note(proot, detail: str) -> None:
    """evolution 车道 push 失败聚合记录：同仓同日 WARNING 至多一条。

    当日首败发一条聚合 WARNING（含项目根路径、连续失败计数、stderr 尾部）；
    当日后续失败不再记常规 WARNING，仅递增计数并降级记 DEBUG（含 stderr
    尾部，诊断细节不丢失）。零 remote 的结构性必败在 push 之前已被
    ``_git_has_remote`` 探测跳过，不进本函数。

    计数递增与「当日已告警」判定置位在 ``_push_state_lock`` 内原子完成
    （code-review item a8f65012b577：并发 worker 线程下 ``+= 1`` 的丢失更新
    与同日双 WARNING 竞态）；日志发射不持锁——当日首败标记已锁内置位，
    并发方锁内即见 today 判同日，WARNING 至多一条的聚合语义不变。
    """
    with _push_state_lock:
        state = _push_aggr_state.setdefault(
            str(proot), {"consecutive": 0, "alerted_on": ""}
        )
        state["consecutive"] += 1
        consecutive = state["consecutive"]
        today = timelib.now_local().strftime("%Y-%m-%d")
        first_of_day = state["alerted_on"] != today
        if first_of_day:
            # 当日首败（含跨日首败）：发聚合 WARNING 并重置当日已告警标记
            # （连续失败计数不清零，跨日累计）
            state["alerted_on"] = today
    if first_of_day:
        _logger.warning(
            "evolution: todo.md git push 失败（降级 WARNING，commit 已产生；"
            "连续第 %d 次失败）: %s: %s",
            consecutive,
            proot,
            detail[-200:],
        )
    else:
        _logger.debug(
            "evolution: todo.md git push 失败（当日已告警，降级 DEBUG；"
            "连续失败计数 %d）: %s: %s",
            consecutive,
            proot,
            detail[-200:],
        )


def _push_todo_background(proot, git: List[str]) -> None:
    """后台 daemon 线程执行 todo.md 提交后的 push，不阻塞 accept 主链路。

    - 冷却期内（该项目根最近一次 push 失败/超时不足 ``_PUSH_COOLDOWN_SEC``
      秒）直接跳过并 DEBUG 留痕——远端已知挂死时不再逐条 accept 各烧一次
      30s timeout（2026-11-16 批量同意 5 条超时/502 事故的延迟根因）；
    - 其余情况派 daemon 线程真跑 push（30s timeout）：成功清冷却并
      ``_todo_push_fail_reset``；失败/超时登记冷却并 ``_todo_push_fail_note``
      （同仓同日聚合 WARNING 语义不变）。线程不 join、进程退出不等待
      （daemon=True）；push 结果只影响远端同步，不影响调用方的「commit
      已产生」成功语义（与本函数前置的 remote 探测同口径）。
    """
    key = str(proot)
    # code-review item a8f65012b577：冷却读点经 _push_state_lock 与 worker
    # 线程的冷却登记/清除同步，主线程不再读到无锁中间态。
    with _push_state_lock:
        last_fail = _push_cooldown.get(key)
    if last_fail is not None:
        remain = _PUSH_COOLDOWN_SEC - (time.monotonic() - last_fail)
        if remain > 0:
            _logger.debug(
                "evolution: todo.md push 冷却期内跳过（还需 %.0fs）: %s",
                remain,
                proot,
            )
            return

    def _run() -> None:
        try:
            push = subprocess.run(
                git + ["push"],
                capture_output=True,
                text=True,
                timeout=30,
                env=_git_c_env(),
            )
            if push.returncode != 0:
                with _push_state_lock:
                    _push_cooldown[key] = time.monotonic()
                # note/reset 内部自行取锁，MUST NOT 在已持 _push_state_lock
                # 时调用（threading.Lock 不可重入）
                _todo_push_fail_note(proot, push.stderr.strip())
            else:
                with _push_state_lock:
                    _push_cooldown.pop(key, None)
                _todo_push_fail_reset(proot)
        except (OSError, subprocess.TimeoutExpired) as e:
            with _push_state_lock:
                _push_cooldown[key] = time.monotonic()
            _todo_push_fail_note(proot, str(e))
        finally:
            _push_threads.discard(threading.current_thread())

    t = threading.Thread(target=_run, name="evolution-todo-push", daemon=True)
    _push_threads.add(t)
    try:
        t.start()
    except RuntimeError:
        # code-review item 083e2d76fb49：start 失败（系统线程资源耗尽）时线程
        # 不会执行 _run 的 finally discard，死对象滞留集合（_wait_push_threads
        # 对未启动线程 join 会抛 RuntimeError）——失败即摘除并 DEBUG 留痕。
        _push_threads.discard(t)
        _logger.debug(
            "evolution: todo.md push 后台线程启动失败，已从观测集合摘除",
            exc_info=True,
        )


def _commit_todo_marker(
    proot,
    message_suffix: Optional[str] = None,
    subject: Optional[str] = None,
) -> bool:
    """对项目 ``.fenix/todo.md`` 的标记改动就地 add + commit + push（ADR-060）。

    命令形态与 ``self_review._commit_todo`` 一致（``git add -- .fenix/todo.md``
    与同样带 pathspec 限定的 ``git commit -- .fenix/todo.md``）：commit 不带
    pathspec 会把索引里并发暂存的其他内容（merge-back、交付物守卫等自动化
    产物）卷进本提交并随 push 外泄。git 子命令各 30s 超时。

    ``message_suffix``：非空时作为提交消息正文附在固定主题行之后（空行分隔，
    主题行保持不变）——批末合并提交用其携带本批条目 id 明细（design D3），
    使合并提交的 git 历史仍可对账到逐条条目。

    ``subject``：非空时替换缺省主题行（``[fenix] todo: <来源摘要>`` 形态）——
    knowledge_backfill 的 todo.md 写后就地提交（append/upsert）经延迟导入
    复用本助手但需要自己的主题行（同族先例 _commit_todo 的
    ``[fenix] daily self-review``）；缺省 None 维持 evolution 标记回写主题行
    （向后兼容，既有调用方零改动）。

    - todo.md 未被 git 跟踪（含 ls-files 非零退出——目录非 git 仓库）→ 跳过
      提交，行为与不提交时一致，不报错；
    - push 前探测 remote（``_git_has_remote``，与 self_review 车道共用）：
      零 remote 记 DEBUG（含项目根路径）跳过 push，commit 语义不变（commit
      已产生是既有行为）；
    - push 经 ``_push_todo_background`` 后台 daemon 线程执行，不阻塞调用方
      （commit 已产生，函数成功语义不变）：失败降级为聚合告警不重试——同仓
      同日 WARNING 至多一条（``_todo_push_fail_note``），文案含项目根路径与
      stderr 尾部；失败后该项目根 300s 冷却，冷却期内新 push 请求直接跳过；
    - 提交失败（含 index.lock 竞争）降级为日志留痕，不抛错、不回滚已写入
      内容、不做自动重试（下一次写入自然再试）。返回是否完成 commit。
    """
    proot = Path(proot)
    todo_rel = ".fenix/todo.md"
    git = ["git", "-C", str(proot)]
    try:
        ls = subprocess.run(
            git + ["ls-files", "--", todo_rel],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        _logger.warning("evolution: todo.md git ls-files 失败，跳过提交: %s", e)
        return False
    if ls.returncode != 0 or not ls.stdout.strip():
        # 未 tracked / 非 git 仓库：按现状不提交，debug 留痕即可（不报错）
        _logger.debug(
            "evolution: todo.md 未被 git 跟踪，跳过提交 %s: %s",
            proot,
            ls.stderr.strip()[:120],
        )
        return False
    try:
        add = subprocess.run(
            git + ["add", "--", todo_rel],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        _logger.warning("evolution: todo.md git add 失败（跳过提交）: %s", e)
        return False
    if add.returncode != 0:
        _logger.warning(
            "evolution: todo.md git add 失败（跳过提交，写入不回滚）: %s",
            add.stderr.strip()[:200],
        )
        return False
    msg = (
        subject
        if subject
        else f"[fenix] evolution: 自进化标记回写 {timelib.now_local().strftime('%Y-%m-%d')}"
    )
    if message_suffix:
        msg = f"{msg}\n\n{message_suffix}"
    try:
        commit = subprocess.run(
            git + ["commit", "-m", msg, "--", todo_rel],
            capture_output=True,
            text=True,
            timeout=30,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        _logger.warning("evolution: todo.md git commit 失败: %s", e)
        return False
    if commit.returncode != 0:
        output = f"{commit.stdout.strip()}\n{commit.stderr.strip()}".strip()
        # 良性无变更三形态：「nothing to commit, working tree clean」（树干净）、
        # 「nothing added to commit but untracked files present」（树上有未跟踪
        # 文件但本 pathspec 无变更——批末合并提交的常态，items.jsonl 等
        # gitignored 外文件在场）与「no changes added to commit」（树上另有已
        # 修改未暂存文件但本 pathspec 无变更；Fenix Harness 托管仓运行期常有 STATE.md
        # 等在场）——三形态统一收敛为 INFO（code-review item 7f8f1d250d44）。
        if (
            "nothing to commit" in output
            or "nothing added to commit" in output
            or "no changes added to commit" in output
        ):
            _logger.info("evolution: todo.md 提交无变更: %s", output[:200])
        else:
            _logger.warning(
                "evolution: todo.md git commit 失败（降级留痕，写入不回滚）: %s",
                output[:200],
            )
        return False
    # push 前探测 remote（evo-fix-evolution-push-remote-probe-skip）：零
    # remote 仓 push 结构性必败（fatal: No configured push destination.），
    # 跳过 push 记 DEBUG（含项目根路径），commit 语义不变（commit 已产生
    # 是既有行为，函数仍报成功）
    if not _git_has_remote(git):
        _logger.debug("evolution: todo.md 零 remote，跳过 push: %s", proot)
        return True
    # push 后台化（2026-11-16 批量同意超时事故）：push 结果只影响远端同步，
    # commit 已产生、函数「提交完成」语义不变；失败后 300s 冷却防逐条 accept
    # 重烧 30s timeout。失败聚合告警语义经 _push_todo_background 保持不变。
    _push_todo_background(proot, git)
    return True


def commit_todo_marker(
    project_path=None,
    project_name=None,
    message_suffix=None,
    subject=None,
) -> bool:
    """按项目触发一次 todo.md 标记合并提交（编排层批末入口）。

    ingest_item 批量路径的标记回写不逐条 commit（避免提交风暴），由编排层在
    一轮 ingest 循环结束后对本轮涉及的每个项目各调用一次本函数合并提交；
    自动接受批路径（``auto_accept_pending``）逐条 defer 后同样经本入口对本
    批涉及的每个源项目各合并提交一次，``message_suffix`` 携带该项目本批条目
    id 明细。仅 dashboard
    手动单条接受与单点写路径（reject / delete）经 ``write_todo_marker`` 的
    缺省提交开关即时提交，不走本入口。

    ``subject``：非空时替换缺省主题行（透传 ``_commit_todo_marker``，供
    knowledge_backfill 写后就地提交复用）；缺省维持 evolution 标记回写
    主题行。

    ``project_path`` 与 ``project_name`` 均未提供、或名称经 registry 解析
    失败时返回 False。提交失败降级日志，不向调用方抛错。
    """
    if project_path is not None:
        proot = Path(project_path)
    else:
        proot = _resolve_project_path_by_name(str(project_name or ""))
    if proot is None:
        _logger.warning("evolution: todo.md 批量提交跳过——项目路径未解析: %s", project_name)
        return False
    try:
        return _commit_todo_marker(proot, message_suffix=message_suffix, subject=subject)
    except Exception as e:  # noqa: BLE001 —— 提交失败不向调用方抛错
        _logger.warning("evolution: todo.md 提交异常（已跳过，写入不回滚）: %s", e)
        return False


# ── 任务 2.6：增量筛选 ──────────────────────────────────────────────


def select_pending_entries(entries, known_ids_: set, limit: int) -> List[dict]:
    """过滤已入库条目后按 limit 截断，保持 todo.md 原始顺序（2.6）。

    - 过滤掉 ``known_ids``（items.jsonl 全量 id）中已存在的条目；
    - 同一条目在同一批内 MUST NOT 重复（按 id 去重）；
    - 截断后的未被处理条目 id 未入库，下一轮自然被再次选中（design D4）。
    """
    limit = max(0, int(limit))
    if limit == 0:
        return []
    out: List[dict] = []
    seen: set = set()
    for entry in entries:
        if len(out) >= limit:
            break
        if not isinstance(entry, dict):
            continue
        project = entry.get("project", "")
        date_section = entry.get("date_section", "")
        section = entry.get("section", "")
        title = entry.get("title", "")
        if not (project and date_section and section and title):
            continue
        eid = item_id(project, date_section, section, title)
        if eid in known_ids_ or eid in seen:
            continue
        seen.add(eid)
        out.append({**entry, "id": eid})
    return out


# ── 任务 3.1：草稿落盘 ──────────────────────────────────────────────


def draft_dir(project_root, item_id_: str) -> Path:
    """单条目草稿根目录（gitignored 暂存区，design D2）。"""
    return evolution_dir(project_root) / "drafts" / item_id_


def materialize_draft(item: dict, project_root) -> Tuple[Optional[Path], str]:
    r"""把 agent 给出的 ``spec`` 全套文本落盘到 ``.fenix/evolution/drafts/<id>/``。

    落盘前 MUST 完整校验：``spec`` 缺任一必备文档（proposal_md / design_md /
    spec_md / tasks_md）、``capability`` / ``name`` 非法（``^[a-z0-9][a-z0-9-]*\Z``）
    → 返回 ``(None, 原因)`` 且 MUST NOT 半写文件。校验全部通过后才依次写
    ``proposal.md`` / ``specs/<capability>/spec.md`` / ``design.md`` /
    ``tasks.md`` / ``.spec.yaml``（``schema: spec-driven`` + ``created:
    <YYYY-MM-DD>`` + ``mode: fast-track`` + 可选 ``title`` 行）。

    ``title_cn`` 为可选展示名（add-spec-chinese-title）：str 且 5-25 字时
    写入 title 行，非法/缺省仅省略该行、不作废草稿。``title_en`` 为可选
    英文展示名（add-locale-driven-artifacts-and-titles 5.2）：str 且 5-80
    字符时写入 title_en 行，非法/缺省同款省略该行、不作废草稿。

    Returns: ``(draft_dir, "")`` 成功；``(None, 原因)`` 失败。3.1
    """
    spec = item.get("spec") if isinstance(item, dict) else None
    if not isinstance(spec, dict):
        return None, "条目缺 spec 内容（worth_spec 为真时必填）"
    name = spec.get("name")
    capability = spec.get("capability")
    if not isinstance(name, str) or not _KEBAB_RE.match(name):
        return None, f"spec.name 非法（应满足 {_KEBAB_RE.pattern}）: {name!r}"
    if not isinstance(capability, str) or not _KEBAB_RE.match(capability):
        return None, (f"spec.capability 非法（应满足 {_KEBAB_RE.pattern}）: {capability!r}")
    missing = [
        doc
        for doc in ("proposal_md", "design_md", "spec_md", "tasks_md")
        if not isinstance(spec.get(doc), str) or not spec.get(doc)
    ]
    if missing:
        return None, f"spec 内容缺必备文档: {', '.join(missing)}"

    eid = _resolve_entry_id(item)
    # 路径越界校验（code-review item 79a8a0a141f5，与 reject_item/delete_item
    # 同款防护）：eid 源自 agent 产出 JSON（契约层已一律摘除代理回传 id 由
    # 落库侧复算，code-review item 85122b11ef03；非契约入口/历史库内条目
    # 仍可能携带任意形态 id），可携带
    # ``..`` 或路径分隔符——直接拼草稿路径可写出 drafts 基目录。越界拒绝落盘
    # （调用方置 draft_failed）。
    d = _safe_draft_dir(project_root, eid)
    if d is None:
        return None, f"条目 id 非法（草稿路径越界风险）: {eid!r}"
    # code-review item 20c3b66a2507：唯一临时目录写满 → 原子 rename 顶替。
    # 此前「rmtree 整体删除重建 + 逐文件写入」全程在 items.jsonl 锁外，并发
    # ingest 同一 eid（多 daemon 实例 / 落库重放窗口）时一方 rmtree 会删掉
    # 另一方正在写入的目录，对方 write_text 抛 FileNotFoundError 被归因
    # 「草稿落盘失败」置终态 draft_failed（不在 auto_accept_pending 受理面、
    # known_ids 又挡住重分析，无自动恢复），失败清理还会互删对方已写文件。
    # 改为先写 drafts 基目录下 mkdtemp 唯一临时目录（同父保证 rename 同文件
    # 系统原子），写满再把旧目录原子挪到同父唯一路径后顶入：各方只写自己的
    # 临时目录互不触碰，d 路径上要么缺位要么完整，accept 的 copytree 不再见
    # 半写目录；85e167859717 的「旧 capability 子目录/杂散文件不混存」语义
    # 由整体顶替保持。临时/挪出目录用点前缀命名，不被按 eid 寻址的草稿消费
    # 方（accept/reject/delete 的 _safe_draft_dir 路径）误认。
    tmp: Optional[Path] = None
    old: Optional[Path] = None
    # 挪出成功标记：except 分支据此区分失败来源——挪出阶段（old.rmdir /
    # os.replace(d, old)）失败时 old 只是本进程 mkdtemp 出的空壳或已随
    # rmdir 消失，与「顶入失败、old 持上一份完整草稿」的归位语义不同
    # （code-review item 38ac3294291e）。
    moved_out = False
    try:
        d.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(
            tempfile.mkdtemp(prefix=f".{d.name}.", suffix=".tmp", dir=str(d.parent))
        )
        spec_sub = tmp / "specs" / capability
        spec_sub.mkdir(parents=True, exist_ok=True)
        (tmp / "proposal.md").write_text(spec["proposal_md"], encoding="utf-8")
        (spec_sub / "spec.md").write_text(spec["spec_md"], encoding="utf-8")
        (tmp / "design.md").write_text(spec["design_md"], encoding="utf-8")
        (tmp / "tasks.md").write_text(spec["tasks_md"], encoding="utf-8")
        (tmp / ".spec.yaml").write_text(
            spec_yaml_text(
                # created 属渲染/对账面：本地日期与 fix-cr 草稿（code_review
                # _spec_yaml_content，SPEC-B 批④收拢）及 todo 日期段同口径
                # （code-review item d5d52cddf5d6），不用 UTC 日期。
                timelib.now_local().strftime("%Y-%m-%d"),
                spec.get("title_cn"),
                spec.get("title_en"),
                # locale 与 title / title_en 同一写入点（add-spec-level-locale-
                # override 3.2 / design D3）：evo 立项的 SPEC 默认携带产物语言
                # 字段，值取「当时的项目 locale」。局部导入防环（core.i18n 依赖
                # 图最底层零模块级 core 导入，与 prompt_builder 同款先例）。
                _evo_project_locale(project_root),
            ),
            encoding="utf-8",
        )
        # 顶替：os.replace 的目标名须不存在，旧目录先原子挪到唯一 old 路径。
        # 并发窗口如实标注（code-review item ec10e5b2fd65）：挪走与顶入之间
        # 的相邻 rename 窗口内 d 瞬时缺位，并发输家的 os.replace(tmp, d) 撞上
        # 已占位即 ENOTEMPTY 落 draft_failed（与此前整段逐文件写入的暴露窗口
        # 相比可忽略）；且 is_dir 观测与 os.replace(d, old) 之间若并发赢家
        # 恰好整体顶入，old 里装的就是赢家的完整草稿，其后的 rmtree(old) 会
        # 把它一并删除——「输家清理只触自己的临时/挪出目录、不损赢家完整
        # 落盘」在该交错下不成立。终态不受损：d 恒为后写入者的完整草稿（同
        # eid 两方内容一致），单槽位语义下被顶替方必然超车删除，无法在不改
        # 后写者胜出的前提下保留；赢家侧 accept 撞上瞬时缺位由 accept_item
        # copytree 的 FileNotFoundError 一次性重试兜底。
        if d.is_dir():
            old = Path(
                tempfile.mkdtemp(
                    prefix=f".{d.name}.old.", suffix=".tmp", dir=str(d.parent)
                )
            )
            old.rmdir()
            os.replace(d, old)
            moved_out = True
        # code-review item 5f3ba473f872：mkdtemp 恒 0700，直接顶替会让草稿
        # 目录顶层携带 0700，accept_item 的 copytree（copystat）再把该 mode
        # 传播为 spec/changes 下 evo SPEC 目录顶层 0700（归档迁移同样携带），
        # 与 fs_utils.atomic_write_text「新产物放宽到与 umask 缺省一致」的
        # 权限纪律不符（specs/ 子目录与文档文件由 mkdir/write_text 缺省
        # umask 生成，本就不受影响）。落盘前归一为 0755（常规 mkdir 口径）；
        # chmod 与 atomic_write_text 同为尽力而为的附属属性，失败记 DEBUG
        # 不阻断落盘。
        try:
            os.chmod(tmp, 0o755)
        except OSError as e:
            _logger.debug("evolution: 草稿目录 chmod 0755 跳过（尽力而为）: %s", e)
        os.replace(tmp, d)
    except (OSError, UnicodeEncodeError) as e:
        # UnicodeEncodeError 非 OSError：spec 文本来自 agent 产出 JSON，可含
        # \ud800 类孤立代理转义，write_text 编码时抛出——裸穿透会跳过清理
        # 分支残留半写草稿，条目无标记下轮重试同一异常（a1e2bb031dae）。
        # 清理面＝自己的临时目录与已挪出的旧目录（tmp 顶入成功路径不会进
        # 本分支）；d 路径上不再有半写残留，与旧实现的 rmtree(d) 清理等价。
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        if old is not None and moved_out:
            # 串行故障窗口（最终 os.replace(tmp, d) 失败进本分支）old 里是
            # 上一份完整草稿（code-review item 186cb1b672f0）：直接 rmtree
            # 会把它一并销毁——条目自此无草稿可接受且无自动恢复通路
            # （accept_item 依赖草稿目录在场、ingest_item 已写处理标记不再
            # 重物化）。尽力归位：os.replace(old, d) 成功即恢复旧草稿继续
            # 可接受；归位失败（如并发赢家草稿已占 d）保留 old 目录原位，
            # draft_failed_reason 附路径提示人工恢复，不再静默销毁。
            try:
                os.replace(old, d)
            except OSError as restore_err:
                return None, (
                    f"草稿落盘失败: {e}；旧草稿归位亦失败"
                    f"（{restore_err}），完整旧草稿已保留待人工恢复：{old}"
                )
        elif old is not None:
            # 挪出阶段（old.rmdir / os.replace(d, old)）即失败（code-review
            # item 38ac3294291e）：replace 未成功挪入任何内容，old 只是本进程
            # mkdtemp 出的空壳或已随 rmdir 消失——走上方归位必然
            # FileNotFoundError，且失败文案会把该空壳包装成「完整旧草稿已
            # 保留待人工恢复」，指向不存在的路径、与事实相反，误导人工排查
            # 方向。旧草稿未被本进程挪动（replace 原子、失败即未改 d），清掉
            # 空壳后按普通落盘失败返回即可，不做必然失败的归位尝试。
            shutil.rmtree(old, ignore_errors=True)
        return None, f"草稿落盘失败: {e}"
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)
    return d, ""


def _spec_summary(spec: dict) -> str:
    """agent 原始 spec 内容摘要（供 draft_failed 条目记录，3.3）。"""
    if not isinstance(spec, dict):
        return ""
    return json.dumps(
        {
            "name": spec.get("name"),
            "capability": spec.get("capability"),
            "proposal_len": len(str(spec.get("proposal_md") or "")),
            "spec_len": len(str(spec.get("spec_md") or "")),
            "design_len": len(str(spec.get("design_md") or "")),
            "tasks_len": len(str(spec.get("tasks_md") or "")),
        },
        ensure_ascii=False,
    )


# ── 任务 3.2：同源 lint 预检 ────────────────────────────────────────


def draft_lint_items(spec_dir: Path, project_root) -> List[Tuple[str, Any]]:
    """五项晋升同源 lint 装配（evo-add-spec-draft-lint-precheck 1.2 单源）。

    返回 ``[(标签, 零参可调用)]``：调用方逐项执行 ``fn()`` 得 ``List[str]``
    违规清单。五项与 promote_drafted 组合段（core/pm_engine/promotion.py
    晋升 lint 组合）同序同源：① Deliverables 声明（lint_declared）
    ② tasks 可解析（lint_tasks_parseable）③ SPEC 标题
    （promotion.lint_title_dir，含 fix-cr- 目录名豁免）④ docs-impact
    （lint_docs_impact）⑤ integration_verify 声明值
    （promotion.lint_integration_verify_dir）。

    导入失败显式上抛（框架安装残缺 / ``sys.path`` 错是确定性环境故障而非
    lint 抖动，沿用 lint_draft 既有口径）；单项执行异常的处置策略
    （fail-open 跳过 vs CLI lint-error 条目）由调用方决定，本函数不做合并。

    ``spec_dir`` 形态：已注册 SPEC 目录（spec/changes/<name>）或未注册草稿
    目录（.fenix/evolution/drafts/<id>/ 等）皆可——五项判定全部以目录为锚，
    title 与 integration_verify 走 promotion 目录形态公开包装（1.1）。
    """
    from core.deliverables import (
        lint_declared,
        lint_docs_impact,
        lint_tasks_parseable,
    )
    from core.pm_engine.promotion import (
        lint_integration_verify_dir,
        lint_title_dir,
    )

    d = Path(spec_dir)
    return [
        ("Deliverables 声明", lambda: lint_declared(d, project_root)),
        ("tasks.md 可解析性", lambda: lint_tasks_parseable(d, project_root)),
        ("SPEC 标题", lambda: lint_title_dir(d)),
        ("docs-impact", lambda: lint_docs_impact(d, project_root)),
        ("integration_verify 声明", lambda: lint_integration_verify_dir(d)),
    ]


def lint_draft(draft_dir_: Path, project_root) -> List[str]:
    """对草稿目录执行与 daemon 晋升同源的 lint 预检（3.2；1.2 扩至五项）。

    ``sys.path`` 指向项目 ``.fenix/`` 后经 draft_lint_items 五项装配调用
    ``core.deliverables`` 与 ``core.pm_engine.promotion`` 目录形态公开包装
    （与 fenixd.py 启动时同款 sys.path 注入），返回合并后的 violation 清单。
    MUST NOT 自实现第二套声明解析。

    五项覆盖（evo-add-spec-draft-lint-precheck 1.2）：Deliverables 声明形态
    （kind 枚举）、tasks 可解析、SPEC 标题、docs-impact、integration_verify
    声明值——此前仅前两项，title/docs-impact/integration-verify 违规的机器
    生成草稿要晚到晋升端才暴露（2026-12-04/05 两例各耗一笔人工补丁提交
    即此白跑一轮）。

    两级失败语义（code-review item 2beb5528e1b9 收拢后口径）：lint 函数
    自身故障（单项 lint 内部异常）fail-open——记 WARNING 跳过该项，不阻塞
    其余项；框架模块导入失败（框架安装残缺 / sys.path 错，确定性环境故障
    而非 lint 抖动）显式上抛——门禁静默放行会让带缺陷草稿照常立项，代价
    是一轮完整 run 后才在晋升/守卫暴露。本函数是唯一实现（机器草稿落库
    闸门与 code_review._lint_draft 薄委托至此），单点演进防再漂移。

    注入的实际解析范围（如实标注）：常驻进程（daemon）中顶层包 ``core`` 早已
    进 ``sys.modules``，``from core.deliverables import ...`` 的子模块解析走已
    缓存 core 包的 ``__path__``（daemon 自身安装根），插入 ``sys.path[0]`` 并
    不改变解析目标；注入只在 core 尚未导入的裸进程（独立 CLI/测试）生效。
    两种形态下 lint 结果一致；注入项在 lint 结束后恢复，不长期驻留 sys.path。
    """
    proot = Path(project_root)
    fenix_dir = str(proot / ".fenix")
    injected = fenix_dir not in sys.path
    if injected:
        sys.path.insert(0, fenix_dir)
    try:
        items = draft_lint_items(draft_dir_, proot)

        violations: List[str] = []
        for _label, fn in items:
            try:
                violations.extend(fn() or [])
            except Exception as e:
                _logger.warning("evolution: 草稿 lint 异常（非阻塞放行）: %s", e)
        return violations
    finally:
        if injected:
            # code-review item 14a703dcb5c9：常驻进程两个线程并发进入本函数时
            # 可能同时判 injected=True 各插一次，先收尾者 remove 后，后收尾者的
            # remove 会因条目已不在 sys.path 抛 ValueError 穿透 ingest_item。
            # 防御式移除（尽力移除、缺席不报错）而非模块级锁：注入唯一生效的
            # 裸进程形态单线程无竞态，daemon 内注入本就无解析效果（见函数
            # docstring），不值得为竞态再引入全局锁。
            try:
                sys.path.remove(fenix_dir)
            except ValueError:
                pass


# ── 任务 3.3：落地单条复核结果 ─────────────────────────────────────


def _sanitize_lone_surrogates(value: Any) -> Any:
    """递归消毒孤立代理（code-review item 4fd8e7935e49）：str 值经
    ``encode("utf-8", errors="replace").decode("utf-8")`` 往返，``\\ud800``
    类孤立代理转义（agent 产出 JSON 可含，materialize_draft 的捕获防御
    同源实证 a1e2bb031dae）降级为 U+FFFD 替换符，其余字符不变；dict/list
    逐层下钻（dict 键同消毒），其余类型原样返回。

    消毒必须在 ingest_item 一切下游消费之前整条执行：身份键复算（item_id
    的 sha1 前置 ``encode("utf-8")``）、items.jsonl 写回（_write_items_
    unlocked → atomic_write_text 文本模式）、todo.md 标记渲染、草稿文档
    落盘任一环节遇到孤立代理都会以 UnicodeEncodeError（非 OSError）穿透
    逐条落地边界——调用方（maintenance_runs ingest 循环）仅记 WARNING
    跳过，条目既不入台账（known_ids 不含其 id）也无 todo.md 处理标记，
    下轮就绪扫描重新选中、再次分析再次失败，形成每轮烧一次分析 run 的
    毒条目循环；draft_failed 的失败记录落库同样被该异常阻断，失败原因
    无法留痕。落库内容降级为替换符可接受：条目生命周期（台账/标记/立项）
    完整走通优先于文本保真。
    """
    if isinstance(value, str):
        return value.encode("utf-8", errors="replace").decode("utf-8")
    if isinstance(value, dict):
        return {
            _sanitize_lone_surrogates(k): _sanitize_lone_surrogates(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_lone_surrogates(v) for v in value]
    return value


def ingest_item(item: dict, project_root) -> str:
    """落地单条复核结果到 items.jsonl，返回条目状态（3.3）。

    - ``verdict.worth_spec`` 非真 → 入库置 ``analyzed``（不建草稿目录）；
    - 为真 → 落盘 → lint → 有 violation/内容缺失则删除草稿目录、置
      ``draft_failed`` 并记录 violation 原文与 spec 摘要；通过置 ``pending``。

    写入条目 MUST 保留 todo.md 原文四字段（impact/evidence/analysis/suggestion）。

    标记回写 MUST NOT 显式传 project_path（code-review item 8e29b50298c7）：
    write_todo_marker 按条目 project 名经 registry 解析源项目 todo.md；钉死框架
    根会使多项目部署下非框架项目条目的标记在框架 todo.md 里落空（或误标同名条目）。

    标记回写传 ``commit=False`` 关闭逐条提交（evo-add-todo-marker-commit-on-write）：
    一轮批量落多条目时逐条 commit 会退化为提交风暴，由编排层（maintenance_runs
    一轮 ingest 循环结束后）对本轮涉及的项目集合按项目各触发一次合并提交。
    """
    # code-review item 4fd8e7935e49：agent 产出 JSON 可含孤立代理转义，先
    # 整条递归消毒再取 verdict/title/复算 eid（动机与覆盖面见
    # _sanitize_lone_surrogates docstring——身份键哈希、台账写回、标记
    # 渲染、草稿落盘任一环节先行触雷都会造成毒条目循环）。
    item = _sanitize_lone_surrogates(item)
    verdict = item.get("verdict") if isinstance(item, dict) else None
    worth_spec = bool(isinstance(verdict, dict) and verdict.get("worth_spec"))
    title = str(item.get("title", ""))
    eid = _resolve_entry_id(item)

    # code-review item b595e581dbe0：终态重入库守卫。双防线（select_pending_
    # entries 按 known_ids 过滤分析输入 / strip_processed_entries 剥离已处理
    # 条目）都依赖 todo.md 处理标记或 items.jsonl 记录在场：标记回写失败仅记
    # WARNING 不阻断，记录又被保留策略清理后，条目文本仍留在 todo.md，分析
    # 代理再次上报同一四字段身份即走到这里。upsert_item 按 eid 无条件覆盖，
    # 会把 accepted/auto_accepted 的 decided_at/decided_by/spec_name 冲掉、
    # created_at 重置；更重的是 rejected 条目被重置回 pending 后经
    # auto_accept_pending 重新走 materialize/接受路径——B2 同名在途闸门只挡
    # spec/changes/evo-<name> 已存在，被拒条目从未建过目录不会命中，用户的
    # 显式拒绝被静默反转。故终态（accepted/auto_accepted/rejected）记录跳过
    # 重入库、原样保留台账字段，只按原记录刷新 todo.md 处理标记（补齐缺失
    # 标记、断掉重报循环；失败仍仅 WARNING，不影响守卫主流程）。本守卫在
    # 锁外读快照仅作快速路径，判定到最终写回之间的并发窗口由下方
    # _guarded_write 锁内重读兜住（code-review item 34c87888f256），此处
    # 漏判不再回退已落定的终态。
    existing = read_items(project_root).get(eid)
    if existing is not None and existing.get("status") in (
        "accepted",
        "auto_accepted",
        "rejected",
    ):
        _logger.warning(
            "evolution: 条目 %s 已是终态 %s，跳过重入库（保留原 created_at/"
            "decided_at/decided_by/spec_name）",
            eid,
            existing.get("status"),
        )
        write_todo_marker(
            existing,
            disposition=_disposition_from_status(existing.get("status")),
            commit=False,
        )
        return str(existing.get("status") or "")

    def _guarded_write(record: dict, marker_disposition: Optional[str] = None) -> str:
        """终态守卫与单条写回收进同一把 items.jsonl flock（code-review item
        34c87888f256）：此前各回写点走 upsert_item 无条件覆盖，与上方锁外
        快照终态判定之间无锁覆盖——判定后台账被并发接受/拒绝终态化时，陈旧
        pending/analyzed 记录会覆盖 accepted/auto_accepted/rejected，STATE
        已注册在途而台账状态回退。现复用 accept_item/reject_item 的锁内
        _read_items_unlocked + _write_items_unlocked compare-and-set 范式
        （fba717748316/7d60d7df0370）：锁内重读该条目状态，非终态才写，使
        ingest 写回与并发处置串行化；锁内读到并发终态则跳过写回、台账原样
        保留，只按原记录刷新 todo.md 标记（与上方守卫同口径）。标记回写放
        锁外（不参与 CAS，c3bd82b14eed），恒传 commit=False（批量路径由编排
        层批末合并提交）。MUST NOT 在已持 items.jsonl 锁的上下文调用（同进程
        二次 flock 自阻塞）。

        Returns: 条目状态——正常写回为本条写入状态；并发终态为既有终态。
        """
        path = items_path(project_root)

        def _do() -> Tuple[str, Optional[dict]]:
            items = _read_items_unlocked(path)
            existing = items.get(eid)
            if existing is not None and existing.get("status") in (
                "accepted",
                "auto_accepted",
                "rejected",
            ):
                return str(existing.get("status") or ""), existing
            items[record["id"]] = record
            _write_items_unlocked(path, items)
            return str(record.get("status") or ""), None

        status, terminal = _with_lock(path, _do)
        if terminal is not None:
            _logger.warning(
                "evolution: 条目 %s 写回前已被并发置终态 %s，跳过重入库"
                "（保留原 created_at/decided_at/decided_by/spec_name）",
                eid,
                status,
            )
            write_todo_marker(
                terminal,
                disposition=_disposition_from_status(status),
                commit=False,
            )
        else:
            write_todo_marker(record, disposition=marker_disposition, commit=False)
        return status

    base = {
        "id": eid,
        "project": str(item.get("project", "")),
        "date_section": str(item.get("date_section", "")),
        "section": str(item.get("section", "")),
        "title": title,
        "impact": str(item.get("impact") or ""),
        "evidence": str(item.get("evidence") or ""),
        "analysis": str(item.get("analysis") or ""),
        "suggestion": str(item.get("suggestion") or ""),
        "verdict": verdict,
        "analysis_md": item.get("analysis_md") or "",
        "spec": item.get("spec") if isinstance(item.get("spec"), dict) else None,
        "spec_summary": _spec_summary(
            item.get("spec") if isinstance(item.get("spec"), dict) else None
        ),
        "degraded": item.get("degraded"),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "decided_at": None,
        "decided_by": None,
        "spec_name": None,
        "violations": None,
        "draft_failed_reason": None,
        "worth_gate_reason": None,
    }

    if not worth_spec:
        base["status"] = "analyzed"
        return _guarded_write(base)

    # ── 立项价值闸门（2026-10-11 判定收紧，用户定调 A+B）──────────────
    # B1 verdict 一致性：worth_spec=true 的必要条件 = problem_exists=yes
    # 且 suggestion_sound=yes。分析侧提示词（agents/evolution.md）同款收紧
    # （A 层）；此处机械校验防提示词漂移——partial 组合（问题/建议只部分
    # 成立）2026-10-04~10 一周 50 条自动接受里占 80%，事后实证含负价值
    # 样本（anomaly-redispatch-budget 熔断放大）与方案和用户意图相反
    # 样本（severity-batch-gate 被迫缺省翻转）。字段缺失按 partial 同拦
    #（fail-closed）。拦截置 analyzed（非 draft_failed——这是设计内过滤
    # 而非故障），记 worth_gate_reason 供前端/日志呈现。
    v = verdict if isinstance(verdict, dict) else {}
    if v.get("problem_exists") != "yes" or v.get("suggestion_sound") != "yes":
        base["status"] = "analyzed"
        base["worth_gate_reason"] = (
            "verdict 闸门：worth_spec=true 要求 problem_exists=yes 且 "
            "suggestion_sound=yes（双 yes），实得 "
            f"problem_exists={v.get('problem_exists')!r} / "
            f"suggestion_sound={v.get('suggestion_sound')!r}——问题或建议"
            "只部分成立的不自动立项"
        )
        _logger.info(
            "evolution: 条目 %s 被立项价值闸门拦下（verdict 非双 yes）: %s",
            eid, base["worth_gate_reason"],
        )
        # 处置文案可区分（code-review item 82c54e2f68ac）：闸门拦下即终态
        # analyzed（accept_item 只受理 pending/accept_failed），todo.md 标记
        # 不得再渲染「处理：待处理」误导人类读者以为框架仍将立项
        return _guarded_write(base, marker_disposition="闸门拦下")

    # B2 同名在途：spec/changes/evo-<name>/ 已存在 → 同一问题域重复立项
    # （曾以 -<6hex> 后缀照样立项，一周内散件族 8 个、codefix 族 10 个）
    # → analyzed 记原因。归档同名不挡（修复无效场景重新立项合法）；
    # STATE 在途同名由接受路径 resolve_spec_name 既有防御兜底。
    # 探测经 _path_access_error 三态口径（code-review item 0b1797d603b1）：
    # 裸 is_dir() 会把 EACCES/EIO 等访问异常上抛冲出 ingest_item（本函数
    # 无 try 覆盖），条目当轮既无台账记录也无 todo.md 标记，下轮就绪扫描
    # 重新选中、同一异常复发——正是本模块要消灭的毒条目循环。不可访问时
    # WARNING 留痕后保守按在途拦下（fail-closed，与 _conflicted 的 STATE/
    # 归档读取故障同口径）；「不存在」路径行为不变。
    spec_obj = item.get("spec") if isinstance(item.get("spec"), dict) else {}
    spec_name = str(spec_obj.get("name") or "")
    if _KEBAB_RE.match(spec_name):
        inflight = f"evo-{spec_name}"
        inflight_dir = Path(project_root) / "spec" / "changes" / inflight
        acc_err = _path_access_error(inflight_dir)
        if acc_err is not None:
            base["status"] = "analyzed"
            base["worth_gate_reason"] = (
                f"同名 SPEC 在途探测不可访问，保守按在途拦下："
                f"spec/changes/{inflight}: {acc_err}"
            )
            _logger.warning(
                "evolution: 条目 %s 同名在途探测不可访问，保守按在途拦下: %s: %s",
                eid, inflight, acc_err,
            )
            return _guarded_write(base, marker_disposition="闸门拦下")
        if inflight_dir.is_dir():
            base["status"] = "analyzed"
            base["worth_gate_reason"] = (
                f"同名 SPEC 在途：spec/changes/{inflight} 已存在——"
                "同主题重复立项被闸门拦下，先观察在途 SPEC 的效果"
            )
            _logger.info(
                "evolution: 条目 %s 被同名在途闸门拦下: spec/changes/%s",
                eid, inflight,
            )
            return _guarded_write(base, marker_disposition="闸门拦下")

    # 处置文案可区分（code-review item 81a8f25c4d76，同 82c54e2f68ac 先例）：
    # draft_failed 是终态失败（accept_item 只受理 pending/accept_failed，全
    # 仓无重置回 pending 通路，框架不会再对该条目立项），下两个分支的 todo.md
    # 标记不得缺省渲染「处理：待处理」误导人类读者以为框架仍将立项
    d, reason = materialize_draft(base, project_root)
    if d is None:
        base["status"] = "draft_failed"
        base["draft_failed_reason"] = reason
        _logger.warning("evolution: 条目 %s 草稿落盘失败: %s", eid, reason)
        return _guarded_write(base, marker_disposition="立项失败")

    violations = lint_draft(d, project_root)
    if violations:
        shutil.rmtree(d, ignore_errors=True)
        base["status"] = "draft_failed"
        base["violations"] = violations
        base["draft_failed_reason"] = "；".join(violations)
        _logger.warning(
            "evolution: 条目 %s 草稿 lint 未通过（已删除草稿）: %s",
            eid,
            base["draft_failed_reason"],
        )
        return _guarded_write(base, marker_disposition="立项失败")

    base["status"] = "pending"
    # pending 是 ingest_item 批量路径的收口回写：helper 恒传 commit=False，
    # 由编排层批末 commit_todo_marker 合并提交（避免逐条提交风暴）
    status = _guarded_write(base)
    if status in ("accepted", "auto_accepted", "rejected"):
        # code-review item 48637b34a200：写回前已被并发置终态（helper 的
        # terminal 分支跳过写回）时，刚物化的草稿目录不再有人认领——与
        # lint 违规分支同口径清理（gitignored 暂存区，ignore_errors 尽力
        # 删除；接受/拒绝路径自身通常已删草稿，此处兜底残余交错窗口）。
        shutil.rmtree(d, ignore_errors=True)
    return status


# ── 任务 3.4：SPEC 名生成与冲突消解 ────────────────────────────────


def resolve_spec_name(name: str, item_id_: str, project_root, state_machine) -> Optional[str]:
    """生成并消解接受路径的 SPEC 名（3.4）。

    基名 ``evo-<name>``；与 ``spec/changes/<candidate>``、STATE.md 既有条目名、
    ``spec/archive/`` 既有归档（归档名以 ``-<candidate>`` 结尾，或按
    ``_archive_name_candidates`` 归一化候选集与 candidate 全等比较命中）任一
    冲突时追加 ``-<item_id 前 6 位>`` 并重新校验全部三处；仍冲突返回 None
    （调用方置 draft_failed 并告警）。
    ``name`` 非法（非 kebab-case）直接返回 None。
    """
    if not isinstance(name, str) or not _KEBAB_RE.match(name):
        return None
    proot = Path(project_root)

    def _conflicted(candidate: str) -> bool:
        changes_dir = proot / "spec" / "changes" / candidate
        acc_err = _path_access_error(changes_dir)
        if acc_err is not None:
            # 探测访问故障保守判冲突（fail-closed，code-review item
            # 0b1797d603b1）：裸 is_dir() 会把 EACCES/EIO 上抛冲出
            # ingest_item 毒条目循环，与下方 STATE/归档读取故障同口径。
            _logger.warning(
                "evolution: 探测 spec/changes/%s 失败，保守按冲突处理: %s",
                candidate, acc_err,
            )
            return True
        if changes_dir.is_dir():
            return True
        try:
            if state_machine is not None and candidate in state_machine.read_all():
                return True
        except Exception as e:
            # STATE 读取故障保守判冲突（fail-closed，code-review item
            # bc6af1b9fe13）：视为已占用，走加后缀重试 / 返回 None 立项失败的
            # 路径，而非放行后 add_spec 覆盖既有同名 STATE 条目的状态。
            _logger.warning("evolution: 读取 STATE 判定重名失败，保守按冲突处理: %s", e)
            return True
        # 归档清单并入撞名检查（add-archive-state-migration 3.3）：条目已迁出
        # 的 SPEC 名同样不可复用——复用会与 spec/archive/ 下既有归档目录产生
        # 归属歧义（resolve_spec_dir 归档回退按名解析）。
        try:
            from core.dashboard.data.state import parse_archived_state

            if candidate in parse_archived_state(proot):
                return True
        except Exception as e:
            # 归档台账读取故障与上方 STATE 读取、下方 spec/archive 目录遍历
            # 同口径保守判冲突（fail-closed，code-review item f2d40aa919ee）：
            # 对仅在台账中登记、目录名归一化候选集不命中的形态，瞬时故障静默
            # 放行会放过撞名候选，立项后产生归属歧义。
            _logger.warning("evolution: 读取归档清单判定重名失败，保守按冲突处理: %s", e)
            return True
        arch_root = proot / "spec" / "archive"
        acc_err = _path_access_error(arch_root)
        if acc_err is not None:
            # 归档根探测访问故障保守判冲突（fail-closed，code-review item
            # 0b1797d603b1，同上方 STATE/归档清单读取口径）。
            _logger.warning(
                "evolution: 探测 spec/archive 失败，保守按冲突处理: %s", acc_err
            )
            return True
        if arch_root.is_dir():
            try:
                for archived in arch_root.iterdir():
                    if not archived.is_dir():
                        continue
                    # 归档名以 ``-<candidate>`` 结尾（如 ``add-<name>`` 前缀
                    # 形态）或其归一化候选集含 candidate（覆盖
                    # ``YYYY-MM-DD-<name>-<n>`` / ``<name>-<epoch>`` 形态，
                    # 见 code-review item c99fdc8e6c0c）均判冲突。
                    if (archived.name.endswith("-" + candidate)
                            or candidate in _archive_name_candidates(
                                archived.name)):
                        return True
            except OSError as e:
                # 归档目录遍历失败与上方 STATE 读取失败同口径保守判冲突
                # （fail-closed，code-review item f02edb677a23）：瞬时 IO 故障
                # 静默放行会放过与既有归档撞名的候选名，立项后产生归属歧义。
                _logger.warning("evolution: 遍历 spec/archive 判定重名失败，保守按冲突处理: %s", e)
                return True
        return False

    candidate = f"evo-{name}"
    if _conflicted(candidate):
        candidate = f"evo-{name}-{str(item_id_)[:6]}"
        # code-review item b702f0107c52：item_id 形态不受控（历史库内条目仍
        # 可能携带任意形态 id，accept_item 的 _safe_draft_dir 校验在调用之后
        # 才生效），后缀候选名须先过 _KEBAB_RE 再探测——含 NUL 的脏 id 会让
        # _conflicted 的 Path.stat 抛 ValueError（"embedded null byte"，非
        # OSError、不被 _path_access_error 捕获）直接穿出 _with_lock；含
        # ``/``、``..`` 的脏 id 也会以候选路径形态探测 spec/changes。非法即
        # 走既有「SPEC 名无法消解冲突」返回 None 路径。
        if not _KEBAB_RE.match(candidate) or _conflicted(candidate):
            return None
    return candidate


# ── 任务 3.5：接受路径 ─────────────────────────────────────────────


def _git_commit(project_root, spec_name: str) -> Tuple[bool, str]:
    """仅 add 目标 spec 目录后路径限定提交（MUST NOT ``git add -A`` / ``git add .``）。

    commit 同样以 ``spec/changes/<name>`` 为 pathspec，确保索引中残留的
    其他暂存内容不会被裹挟进本条提交。

    本函数是唯一实现（code_review._git_commit 薄委托至此，code-review item
    2beb5528e1b9），单点演进防再漂移。

    git 子进程统一 ``env=_git_c_env()`` 强制 LC_ALL=C（与同模块
    ``_commit_todo_marker`` 环境口径一致，code-review item c37e746a71d7）：
    失败 stderr 免按运行 locale 本地化即进入 draft_failed_reason 与 admin
    告警文案。

    Returns: ``(ok, error)``；ok=False 时调用方负责清理未跟踪副本（含
    撤回 pathspec 暂存项——error 前缀区分 ``git add 失败`` / ``git commit
    失败`` 阶段，调用方可据此判断脏索引形态）。
    """
    git = ["git", "-C", str(project_root)]
    try:
        add = subprocess.run(
            git + ["add", "--", f"spec/changes/{spec_name}"],
            capture_output=True,
            text=True,
            timeout=60,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git add 失败: {e}"
    if add.returncode != 0:
        return False, f"git add 失败: {add.stderr.strip()[:300]}"
    try:
        commit = subprocess.run(
            git + ["commit", "-m", f"[fenix] spec: {spec_name}", "--", f"spec/changes/{spec_name}"],
            capture_output=True,
            text=True,
            timeout=60,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git commit 失败: {e}"
    if commit.returncode != 0:
        return False, f"git commit 失败: {commit.stderr.strip()[:300]}"
    return True, ""


def _git_remove_committed_dir(project_root, rel_path: str) -> Tuple[bool, str]:
    """rm 已提交的目录副本并路径限定提交（注册失败回滚专用）。

    ``git rm -r`` + 仅含该路径的 commit（MUST NOT ``git add -A``／裹挟索引中
    其他暂存内容）。任一步失败返回 ``(False, 错误)``，由调用方降级为告警
    说明残留目录，MUST NOT 让清理失败掩盖注册失败本身。

    git 子进程统一 ``env=_git_c_env()``（LC_ALL=C，与 accept 链路其余
    git 调用同口径；code-review item c37e746a71d7）。
    """
    git = ["git", "-C", str(project_root)]
    try:
        rm = subprocess.run(
            git + ["rm", "-r", "-q", "--", rel_path],
            capture_output=True,
            text=True,
            timeout=60,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git rm 失败: {e}"
    if rm.returncode != 0:
        return False, f"git rm 失败: {rm.stderr.strip()[:300]}"
    try:
        commit = subprocess.run(
            git + ["commit", "-m", f"[fenix] spec: remove {rel_path}", "--", rel_path],
            capture_output=True,
            text=True,
            timeout=60,
            env=_git_c_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"git commit 失败: {e}"
    if commit.returncode != 0:
        return False, f"git commit 失败: {commit.stderr.strip()[:300]}"
    return True, ""


def _write_admin_warning(project_root, message: str) -> None:
    """写一条 admin WARNING 告警（AdminStore escalation，major 级）。

    写失败静默降级（观测增强，不阻断接受/拒绝主流程）。
    """
    try:
        from core.admin_store import AdminStore, ESCALATION
        # AdminStore 失败路径以两参形态（tag, msg）调用注入 logger（同
        # event_bus/deliverables 注入口径），裸 stdlib Logger 会被当 format
        # string 插值触发 logging error、恰在审计留痕时刻丢日志
        # （item 739be7b39b9c）：复用 deliverables 的 lenient 适配器包装
        # （deliverables 不反向依赖 evolution，惰性 import 无环风险）。
        from core.deliverables import _LenientLogAdapter

        store = AdminStore(project_root, logger=_LenientLogAdapter(_logger))
        store.append(
            {
                "kind": ESCALATION,
                "severity": "major",
                "signal_type": "self-evolution",
                "spec": None,
                "description": message,
                # 本函数仅收到 message（接受失败的因果文本），故 evidence 以
                # 告警正文为据；recommended_action 按调用方语境（accept_failed
                # 台账 + spec/changes 残留目录）给出人工跟进口径，
                # 与 self_review.py 等其他 escalation 写入点形态对齐。
                "evidence": message,
                "recommended_action": (
                    "人工核对自进化台账对应条目的 accept_failed 原因与 "
                    "spec/changes 残留目录，按告警正文的后续处理说明"
                    "（后缀重试/清理残留）跟进或人工接手"
                ),
            }
        )
    except Exception as e:
        _logger.warning("evolution: admin 告警写入失败（降级）: %s", e)


def next_spec_run_at(run_at, now=None) -> Optional[str]:
    """每日执行时刻 → 下一次到期的 UTC ISO8601（``self_evolution.spec_run_at``）。

    ``run_at`` 为 ``"HH:mm"``（按**本地时区**解释，与 ``admin.self_review.run_at``
    同一口径），返回该时刻下一次到达的 UTC ISO——STATE.md 的 ``start_after`` 全链
    UTC，转换在此一次完成，消费方（``start_after_pending``）不做时区判断。

    规则：取本地当日该时刻；已过或恰好等于 now 则取次日。``run_at`` 为
    None/非法（非字符串、格式不符、越界）返回 None = 不设门（立项后立即执行），
    脏值 fail-open 与 ``start_after_pending`` 的容错同型。合法性判定复用
    ``ConfigLoader.is_valid_hhmm``——HH:mm 规则不在本模块另立一份。
    """
    from core.config import ConfigLoader  # 局部导入：避免 core.config ↔ 本模块的导入顺序耦合

    if not ConfigLoader.is_valid_hhmm(run_at):
        return None
    hh, mm = (int(x) for x in run_at.split(":"))
    # naive 视为本地时间（datetime.astimezone 的既有语义），aware 则换算到本地：
    # 两种情况下一行收敛，调用方传 UTC 或本地 now 都得到同一结果
    now_local = (now if now is not None else timelib.now_local()).astimezone()  # SPEC-B 批④收拢
    target = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now_local:
        target += timedelta(days=1)
    return target.astimezone(timezone.utc).isoformat()


def accept_item(
    item_id_: str,
    project_root,
    state_machine,
    decided_by: str = "manual",
    start_after: Optional[str] = None,
    defer_commit: bool = False,
    allow_draft_failed_retry: bool = False,
) -> dict:
    """接受路径（人工同意与自动接受共用实现，design D6；3.5）。

    ``defer_commit``：置真时接受成功的标记回写不触发 git 提交（
    ``write_todo_marker`` 以 ``commit=False`` 落写），由批循环消费方在批末
    对本项目调 ``commit_todo_marker`` 合并提交一次（evo-evolution-accept-
    marker-batching design D2，当前唯一消费方 ``auto_accept_pending``）；
    缺省 False 保持「写后即提交」（dashboard 手动单条路径语义不变）。

    ``allow_draft_failed_retry``：置真时 draft_failed 条目允许原地重入——
    锁内清 ``draft_failed_reason`` 置回 pending 后走正常接受链（dashboard
    失败明细「重试」按钮专用；缺省 False 保持 draft_failed 幂等返回现状，
    daemon auto_accept 车道不可见此参数、行为不变）。draft_failed 是「立项
    前置检查未过」（无 spec 内容 / 名非法 / 名冲突无法消解 / 草稿 lint 未
    通过），底层根因（如 STATE 读取故障、冲突窗口）消失后重试即成；无
    spec 内容/名非法类重试仍会再置 draft_failed 并带回同因错误，语义自洽。
    草稿 lint 未通过类（code-review item 2a3c84c77b10）例外：落库时草稿
    目录已删除、接受链只从暂存草稿复制不按台账 spec 重建，机械重试必以
    「暂存草稿目录缺失」accept_failed 收场并覆盖原 lint 违规原因——该类
    重试在入口被直接拒绝（状态与 draft_failed_reason 原样保留），须修正
    spec 内容后重新落库分析。

    带 ``residue`` 归属标记的条目重试被硬门拒绝（code-review item
    82ce54a5044a）：标记即归属未核实（81177d6a2495 在途窗口形态 /
    afe111a45d02 清理失败残留），机械重试必换 -<id6> 后缀立项、产出同内容
    双份在途 SPEC——重试直接返回错误，须先人工核对归属并清除标记后方可重入。

    顺序固定：前置状态校验（含草稿目录路径越界校验，code-review item
    b702f0107c52 将其前置到名消解之前）→ resolve_spec_name → 复制到
    spec/changes → 仅 add 该目录并提交 → add_spec(drafted, priority=5[,
    start_after]) → 删暂存草稿 → 标 accepted/auto_accepted。校验到写回全程持 items.jsonl
    同一把 flock（compare-and-set，code-review item fba717748316）：daemon
    自动接受与 dashboard 人工同意并发时只有先到者通过 pending 校验并立项，
    后到者锁内重读即见最终状态、按幂等语义返回现状。失败分支：
    - 目标名已存在且该名已在 STATE 注册在途、本条目无归属标记（本条目
      此前注册成功后台账写回失败的窗口形态，code-review item
      81177d6a2495）→ 按 afe111a45d02 的 residue 语义形态持久化
      spec_name/residue 归属标记，不删不动、置 accept_failed + 告警；
      该名在途期间不指引换后缀重立项（会产生同内容双份在途 SPEC），
      须先人工核对归属；
    - 目标名已存在、未在 STATE 注册在途且非本条目此前失败残留（冲突
      检查后窗口期被外部参与者创建）→ 不删不动、保留暂存草稿、置
      accept_failed + 告警，重试经 resolve_spec_name 换后缀名立项；
    - 提交失败 → 删除 spec/changes 副本（避免主树未跟踪文件）、保留暂存
      草稿、置 accept_failed + 告警；
    - 注册失败 → 清理已提交的 spec/changes 副本（git rm + 路径限定提交，
      使重试可复用原名；清理失败则保留副本并在告警中说明残留与重试
      后缀策略）、保留暂存草稿、置 accept_failed + 告警。

    ``start_after``：UTC ISO8601，非空则写进新 SPEC 的 STATE 条目，dispatch
    在到点前静默跳过（定时拾取，add-spec-scheduling-controls D2）；None 表示
    立项后立即进入调度（缺省，原行为）。调用方负责把 ``spec_run_at`` 配置经
    ``next_spec_run_at`` 换算成本参数。

    Returns: ``{"ok", "status", "spec_name", "error"}``；非 pending /
    accept_failed 状态幂等返回现状（不重复提交或注册）。
    """
    now = datetime.now(timezone.utc).isoformat()
    path = items_path(project_root)
    marker_item: Dict[str, Any] = {}

    def _do() -> dict:
        # [fenix-ignore:17b84b130a08] 整体持锁（含 copytree 与 git 子进程）是
        # compare-and-set 的既定取舍（见下注释）：拆锁会让并发接受者看到中间态；
        # git 子进程已有 timeout=60 兜底、失败路径均有告警留痕，收敛锁窗的收益
        # 不抵拆 CAS 结构的风险。
        # 「状态校验 → 复制/提交/注册 → 写回」整体持 items.jsonl flock 构成
        # compare-and-set（code-review item fba717748316）：daemon 自动接受与
        # dashboard 人工同意并发时，后到者在锁内重读必见先到者写回的最终状态，
        # 走幂等分支返回现状，不再各自立项出两份 spec 目录与两次 STATE 注册。
        items = _read_items_unlocked(path)

        def _persist(rec: dict) -> None:
            # 锁内单条写回收口到 _write_items_unlocked；MUST NOT 再走
            # upsert_item/read_items——锁内二次 flock 自阻塞（见 helper 说明）。
            # 直接复用 _do 开头读取的 items dict——持锁期间合作写者均被 flock
            # 排除，锁内重读必然返回同一内容，纯属重复 IO（与 reject_item/
            # delete_item 同口径，code-review item 05ecd61b5e37）。
            items[rec["id"]] = rec
            _write_items_unlocked(path, items)

        rec = items.get(item_id_)
        if rec is None:
            return {"ok": False, "status": None, "spec_name": None, "error": f"条目不存在: {item_id_}"}
        status_retriable = rec.get("status") in ("pending", "accept_failed")
        if (
            not status_retriable
            and allow_draft_failed_retry
            and rec.get("status") == "draft_failed"
        ):
            # code-review item 2a3c84c77b10：草稿 lint 未通过类失败（判别字段
            # = 台账留有非空 violations，落库时草稿目录已删除）不可机械重试——
            # 接受链只从暂存草稿 copytree、不按台账 rec["spec"] 重建，重置回
            # pending 后 src.is_dir() 恒假，必以「暂存草稿目录缺失」accept_failed
            # 收场并覆盖原 lint 违规原因、误导排查方向。入口直接拒绝重入，
            # 状态与 draft_failed_reason 原样保留。
            if isinstance(rec.get("violations"), list) and rec.get("violations"):
                err = (
                    f"条目 {item_id_} 属草稿 lint 未通过类失败，重试已拒绝："
                    "此类失败落库时草稿目录已删除且无法按台账 spec 重建，"
                    "机械重试只会以「暂存草稿目录缺失」告终并覆盖原违规原因；"
                    "请依据 violations 修正 spec 内容后重新落库分析"
                )
                _logger.warning("evolution: %s", err)
                return {
                    "ok": False,
                    "status": rec.get("status"),
                    "spec_name": rec.get("spec_name"),
                    "error": err,
                }
            # 显式重试（dashboard 失败明细「重试」按钮）：锁内清失败原因置回
            # pending 走正常接受链，重置+重试一次原子完成，无中间可见窗口。
            rec.pop("draft_failed_reason", None)
            rec["status"] = "pending"
            _persist(rec)
            status_retriable = True
        if not status_retriable:
            # 其它状态幂等返回现状（accepted/auto_accepted/rejected/analyzed/
            # draft_failed 均不重复提交或注册；draft_failed 仅在显式重试时
            # 经上方分支原地重入）
            return {
                "ok": True,
                "status": rec.get("status"),
                "spec_name": rec.get("spec_name"),
                "error": None,
            }
        # code-review item 82ce54a5044a：residue 归属标记条目的重试硬门，在
        # resolve_spec_name / 复制 / 注册等机械动作之前生效。带标记条目重试
        # 时原名必因目录在途判冲突，机械换出 -<id6> 后缀候选后照常复制提交
        # 注册——恰好产出 81177d6a2495 告警明言要防的同内容双份在途 SPEC；
        # 归属安全不能只依赖人工读到告警后自觉不重试，重试直接拒绝。
        if rec.get("residue"):
            err = (
                f"条目 {item_id_} 带残留归属标记"
                f"（spec/changes/{rec.get('spec_name')} 归属未核实），重试已拒绝："
                "请先人工核对该名在 STATE 与 spec/changes 的归属，处理残留并"
                "清除 residue 标记后方可重试"
            )
            _logger.warning("evolution: %s", err)
            return {
                "ok": False,
                "status": rec.get("status"),
                "spec_name": rec.get("spec_name"),
                "error": err,
            }

        spec = rec.get("spec") if isinstance(rec.get("spec"), dict) else None
        if spec is None:
            rec["status"] = "draft_failed"
            rec["draft_failed_reason"] = "条目无 spec 内容，无法接受"
            _persist(rec)
            return {
                "ok": False,
                "status": "draft_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        # spec.name 缺失/非法须在消解冲突前先行校验（code-review item
        # 18ad1ef05d99）：materialize_draft 的 name 校验只在落盘路径生效，接受
        # 路径不会再经过；resolve_spec_name 对非法名同样返回 None，不预检会把
        # 「spec 内容缺 name 字段」误记成下方「SPEC 名无法消解冲突」，误导排查
        # 方向。报因文案与 materialize_draft 的校验口径对齐。
        raw_name = spec.get("name")
        if not isinstance(raw_name, str) or not _KEBAB_RE.match(raw_name):
            rec["status"] = "draft_failed"
            rec["draft_failed_reason"] = (
                f"spec.name 缺失或非法（应满足 {_KEBAB_RE.pattern}）: {raw_name!r}"
            )
            _persist(rec)
            return {
                "ok": False,
                "status": "draft_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        # 路径越界校验（code-review item 79a8a0a141f5）：eid 可携 ``..``/分隔符
        # （agent 产出 JSON 未校验 id），拼路径可越出 drafts 基目录——成功后
        # ``shutil.rmtree(src)`` 会删任意目录。与 reject_item/delete_item 同款
        # _safe_draft_dir 防护，越界置 accept_failed 并告警。
        # 前置到 resolve_spec_name 之前（code-review item b702f0107c52）：脏
        # id 不得在校验前经后缀候选名进入 spec/changes 路径探测——NUL 会让
        # _conflicted 的 Path.stat 抛 ValueError（非 OSError）穿出 _with_lock，
        # auto_accept 逐条捕获后条目不落终态、每轮复现。
        src = _safe_draft_dir(project_root, str(item_id_ or ""))
        if src is None:
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = "草稿目录路径非法或越界"
            _persist(rec)
            _write_admin_warning(project_root, f"自进化条目 {item_id_} 接受失败：草稿目录路径非法或越界")
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        name = resolve_spec_name(spec.get("name"), item_id_, project_root, state_machine)
        if name is None:
            rec["status"] = "draft_failed"
            rec["draft_failed_reason"] = "SPEC 名无法消解冲突"
            _persist(rec)
            _write_admin_warning(project_root, f"自进化条目 {item_id_} 接受失败：SPEC 名冲突无法消解")
            return {
                "ok": False,
                "status": "draft_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        dest = Path(project_root) / "spec" / "changes" / name
        # 探测经 _path_access_error 三态口径（code-review item d74262af79fb，
        # 同 resolve_spec_name._conflicted / resolve_accepted_spec_dir 既有口径）：
        # 裸 exists() 只吞 ENOENT/ENOTDIR 类，EACCES/EIO 会直接上抛冲出 _do 与
        # _with_lock——auto_accept 车道仅以原始异常计入 failed 并告警，台账记录
        # 保持 pending、下轮重试复现同一异常。不可访问时 WARNING 留痕后
        # fail-closed（置 accept_failed + 告警）；可访问时保持原存在性语义。
        dest_acc_err = _path_access_error(dest)
        if dest_acc_err is not None:
            _logger.warning(
                "evolution: 条目 %s 探测 spec/changes/%s 失败，保守按接受失败处理: %s",
                item_id_, name, dest_acc_err,
            )
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = f"spec/changes/{name} 探测不可访问: {dest_acc_err}"
            _persist(rec)
            _write_admin_warning(
                project_root,
                f"自进化条目 {item_id_} 接受失败：探测 spec/changes/{name} 不可访问"
                f"（{dest_acc_err}），保守按接受失败处理，本条目未做任何改动",
            )
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        if dest.exists():
            # code-review item 41d71f597331：resolve_spec_name 的冲突检查与本点
            # 之间无锁覆盖 items.jsonl 之外的外部写入者（人工 fenix-new 立项等），
            # MUST NOT 无条件 rmtree——窗口内他方新建的同名目录会被整体删除，再被
            # 本条目草稿顶替，两个不同来源的逻辑 spec 混淆。dest 已存在时一律
            # 不删不动（code-review item e49021a9a9a4）：带 residue 标记的重试
            # 条目已在上方硬门（82ce54a5044a）被拒，此处不存在「清理后按原名
            # 重试」通路，一律置 accept_failed + 告警，重试经 resolve_spec_name
            # 换 -<id6> 后缀立项或由人工处理残留。spec_name 判等不构成残留证据
            # （code-review item afe111a45d02）：注册失败分支无论清理成败都
            # 持久化 spec_name，清理成功后磁盘已无残留，窗口内外部新建的同名
            # 目录会被误判为本条目残留而整体删除（未提交内容不可恢复）。
            # 该名是否已注册在途（code-review item 81177d6a2495）：与
            # resolve_spec_name 的 _conflicted 同口径读 STATE（bc6af1b9fe13
            # 同款 fail-closed 保守判），把「本条目注册成功后 _persist 写回
            # 失败」的窗口形态纳入残留归属判定——此时台账条目已无
            # spec_name/residue，单靠标记会误判「非本条目残留」并以换后缀
            # 重立项收场，在原名已注册在途的情况下产出同内容双份在途 SPEC。
            state_registered = False
            if state_machine is not None:
                try:
                    state_registered = name in state_machine.read_all()
                except Exception as e:
                    _logger.warning(
                        "evolution: 读取 STATE 判定 %s 归属失败，"
                        "保守按已注册在途处理: %s",
                        name,
                        e,
                    )
                    state_registered = True
            if state_registered:
                # 已注册在途：按本条目残留归属处理（afe111a45d02 语义形态——
                # 持久化 spec_name + residue 归属标记），不删不动（STATE
                # 条目无 item 关联，归属无法确证，删除不可恢复）；告警不再
                # 指引 -<id6> 后缀重立项。
                rec["status"] = "accept_failed"
                rec["spec_name"] = name
                rec["residue"] = True
                rec["draft_failed_reason"] = (
                    f"spec/changes/{name} 已存在且该名已在 STATE 注册在途"
                    "（疑似本条目此前注册成功后台账写回失败，已按本条目残留"
                    "归属标记，需人工核对）"
                )
                _persist(rec)
                _write_admin_warning(
                    project_root,
                    f"自进化条目 {item_id_} 接受失败：spec/changes/{name} 已存在"
                    "且该名已在 STATE 注册在途（疑似本条目此前注册成功后台账写回"
                    f"失败的窗口形态，已按本条目残留归属标记），本条目未做任何"
                    f"改动；该名在途期间请勿以 -{str(item_id_)[:6]} 后缀重立项"
                    "（会产生同内容双份在途 SPEC），请先人工核对 STATE 归属",
                )
                return {
                    "ok": False,
                    "status": "accept_failed",
                    "spec_name": name,
                    "error": rec["draft_failed_reason"],
                }
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = (
                f"spec/changes/{name} 已存在且非本条目残留（名字被占用）"
            )
            _persist(rec)
            _write_admin_warning(
                project_root,
                f"自进化条目 {item_id_} 接受失败：spec/changes/{name} 已存在且查非"
                "本条目此前残留（疑似冲突检查窗口期被外部立项占用），本条目未做"
                f"任何改动；重试将改用 -{str(item_id_)[:6]} 后缀名立项",
            )
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        try:
            # ec10e5b2fd65：src 是 materialize_draft 的顶替对象，输家把旧目录
            # 挪到唯一 old 路径与顶入自己 tmp 之间的相邻 rename 窗口内 src
            # 瞬时缺位——is_dir False 与 copytree 半途 FileNotFoundError 是
            # 同一窗口的两种形态。窗口纳秒级且终态必回完整草稿（后写者胜出），
            # 一次性重试兜底；重试仍失败交回下方既有分支处置，不掩盖真实故障。
            for _race_retry in range(2):
                try:
                    # 草稿面探测同口径经 _path_access_error 三态探测（code-review
                    # item d74262af79fb）：不可访问（EACCES/EIO）时 WARNING 留痕后
                    # fail-closed 置 accept_failed + 告警，不误报「目录缺失」也不
                    # 上抛冲出 _do；不存在类（含顶替窗口瞬时缺位）仍返回 None，
                    # 由下方 is_dir/重试分支按原语义处置。
                    src_acc_err = _path_access_error(src)
                    if src_acc_err is not None:
                        _logger.warning(
                            "evolution: 条目 %s 草稿目录 %s 不可访问，保守按接受失败处理: %s",
                            item_id_, src, src_acc_err,
                        )
                        rec["status"] = "accept_failed"
                        rec["draft_failed_reason"] = f"暂存草稿目录不可访问: {src_acc_err}"
                        _persist(rec)
                        _write_admin_warning(
                            project_root,
                            f"自进化条目 {item_id_} 接受失败：暂存草稿目录不可访问"
                            f"（{src_acc_err}），保守按接受失败处理",
                        )
                        return {
                            "ok": False,
                            "status": "accept_failed",
                            "spec_name": None,
                            "error": rec["draft_failed_reason"],
                        }
                    if src.is_dir():
                        shutil.copytree(src, dest)
                        break
                    if not _race_retry:
                        # 首次缺位可能是顶替窗口瞬时形态：重看一次再落缺失终态
                        continue
                    rec["status"] = "accept_failed"
                    rec["draft_failed_reason"] = "暂存草稿目录缺失"
                    _persist(rec)
                    _write_admin_warning(project_root, f"自进化条目 {item_id_} 接受失败：暂存草稿目录缺失")
                    return {
                        "ok": False,
                        "status": "accept_failed",
                        "spec_name": None,
                        "error": rec["draft_failed_reason"],
                    }
                except FileNotFoundError:
                    # 半写副本清掉再重试（copytree 默认要求 dest 不存在）；
                    # 第二次仍失败时向上抛给 OSError 分支按复制失败处置
                    shutil.rmtree(dest, ignore_errors=True)
                    if _race_retry:
                        raise
        except FileExistsError:
            # code-review item 8b7c78717b19：dest.exists() 预检（41d71f597331）
            # 与 copytree 之间的窗口期被外部新建同名目录时，copytree 顶层
            # makedirs(exist_ok=False) 即以 FileExistsError 失败、未写入任何
            # 文件，dest 内容全部来自外部——MUST NOT rmtree（会整体删除外部
            # 目录，未提交内容不可恢复）。按上方预检分支同款处置：保留现场、
            # 置 accept_failed + 告警，重试经 resolve_spec_name 换后缀名立项。
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = f"spec/changes/{name} 已存在且非本条目残留（名字被占用）"
            _persist(rec)
            _write_admin_warning(
                project_root,
                f"自进化条目 {item_id_} 接受失败：spec/changes/{name} 在冲突检查后的"
                "复制窗口期被外部新建（copytree 未写入任何文件，外部目录原样保留，"
                f"未做任何改动）；重试将改用 -{str(item_id_)[:6]} 后缀名立项",
            )
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }
        except OSError as e:
            # 复制失败：清理半写副本（对齐下方提交失败分支的清理纪律），
            # 否则残留目录永久占用原名，重试被迫换后缀立项
            shutil.rmtree(dest, ignore_errors=True)
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = f"草稿复制失败: {e}"
            _persist(rec)
            _write_admin_warning(project_root, f"自进化条目 {item_id_} 接受失败：{e}")
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": None,
                "error": rec["draft_failed_reason"],
            }

        ok, err = _git_commit(project_root, name)
        if not ok:
            # code-review item 397de4b415ba：add 已写入索引而 commit 失败
            # （hook 拒绝 / index.lock 竞争 / 缺 identity 等）时，先撤回
            # pathspec 暂存项再删工作树副本，避免留下「索引暂存新文件 +
            # 工作树已删」的脏索引阻塞/污染后续 merge-back（与
            # code_review.generate_fix_spec 的提交失败分支同款）。add 阶段
            # 失败时索引也可能已部分暂存，故无条件 reset（幂等）；撤回失败
            # 只留痕，不掩盖提交失败本因。
            try:
                undo = subprocess.run(
                    [
                        "git", "-C", str(project_root),
                        "reset", "-q", "--", f"spec/changes/{name}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=_git_c_env(),
                )
                if undo.returncode != 0:
                    _logger.warning(
                        "evolution: 撤回暂存 spec/changes/%s 失败（退出码 %s）: %s",
                        name,
                        undo.returncode,
                        (undo.stderr or "").strip()[:200],
                    )
            except (OSError, subprocess.TimeoutExpired) as e:
                _logger.warning("evolution: 撤回暂存 spec/changes/%s 失败: %s", name, e)
            # 提交失败：删除副本（主树无未跟踪文件），保留暂存草稿可重试
            shutil.rmtree(dest, ignore_errors=True)
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = err
            _persist(rec)
            _write_admin_warning(project_root, f"自进化条目 {item_id_} 接受失败（提交失败）: {err}")
            return {"ok": False, "status": "accept_failed", "spec_name": name, "error": err}

        # 提交成功 → 注册；start_after 非空 = 定时拾取（到点前 dispatch 门控跳过），
        # 为空则 drafted 立即进入调度（原行为）。
        # 哨兵字符串 "manual"（add-spec-manual-activation D5，evo 同意立项的「手工
        # 激活」档）原样落入 entry：MUST NOT 在此引入 parse_utc 时间换算——哨兵
        # 不是时间，经 start_after_pending 显式判等后即「永不到期、待人工激活」。
        registered = False
        entry = {"status": "drafted", "priority": 5}
        if start_after:
            entry["start_after"] = start_after
        try:
            if state_machine is not None:
                registered = state_machine.add_spec(name, entry)
            else:
                registered = True  # state_machine 缺失（如纯路径测试）视为注册成功
        except Exception as e:
            _logger.warning("evolution: 条目 %s 注册 %s 失败: %s", item_id_, name, e)
            registered = False
            err = str(e)

        if not registered:
            # 注册失败：清理已提交的 spec/changes/<name> 副本（code-review item
            # 9d550ea7ac1c）——否则重试时 resolve_spec_name 判该名冲突换后缀
            # 立项，主树留下两份同一逻辑 spec 的目录、前一份成无主残留。清理
            # 失败（git 状态不确定）不掩盖注册失败本身，降级为在告警中说明
            # 残留目录与重试后缀策略。
            rel_dir = f"spec/changes/{name}"
            cleaned, clean_err = _git_remove_committed_dir(project_root, rel_dir)
            # 残留归属显式化（code-review item afe111a45d02）：仅清理失败（副本
            # 可能仍在盘上、git 状态不确定）才置 residue 标记，供重试时
            # dest.exists() 分支判定归属；清理成功即复位（磁盘已无残留）。
            if cleaned:
                rec.pop("residue", None)
            else:
                rec["residue"] = True
            rec["status"] = "accept_failed"
            rec["draft_failed_reason"] = err or "STATE 注册失败"
            rec["spec_name"] = name
            _persist(rec)
            if cleaned:
                residue_note = f"已清理 {rel_dir} 副本，重试可复用原名"
            else:
                residue_note = (
                    f"{rel_dir} 副本残留未清理: {clean_err}；重试将改用"
                    f" -{str(item_id_)[:6]} 后缀立项，残留目录需人工处理"
                )
            _write_admin_warning(
                project_root,
                f"自进化条目 {item_id_} 接受失败（注册失败）: "
                f"{rec['draft_failed_reason']}（{residue_note}）",
            )
            return {
                "ok": False,
                "status": "accept_failed",
                "spec_name": name,
                "error": rec["draft_failed_reason"],
            }

        # 注册成功 → 删暂存草稿 + 更新状态
        shutil.rmtree(src, ignore_errors=True)
        rec["status"] = "auto_accepted" if decided_by == "auto" else "accepted"
        rec["decided_by"] = decided_by
        rec["decided_at"] = now
        rec["spec_name"] = name
        rec.pop("residue", None)  # 立项成功复位残留标记（code-review item afe111a45d02）
        _persist(rec)
        marker_item.update(rec)
        return {"ok": True, "status": rec["status"], "spec_name": name, "error": None}

    outcome = _with_lock(path, _do)
    # 标记回写移到 items.jsonl 锁释放之后（code-review item c3bd82b14eed，与
    # reject_item/delete_item 同纪律）：compare-and-set 的状态写回已在锁内完成，
    # todo.md 写入与 git 提交子进程不参与 CAS，放锁内只会无谓拉长持锁窗口
    # （与 write_todo_marker 自身「git 子命令不得放入锁内」的纪律一致）。
    if outcome.get("ok") and marker_item:
        try:
            write_todo_marker(
                marker_item,
                disposition=_disposition_from_status(outcome["status"]),
                commit=not defer_commit,
            )
        except Exception as e:  # noqa: BLE001 —— 回写失败不影响已成功的接受
            _logger.warning("evolution: 标记回写异常（已跳过）: %s", e)
    return outcome


# ── 任务 3.6：拒绝路径 ─────────────────────────────────────────────


def _safe_draft_dir(project_root, item_id_: str) -> Optional[Path]:
    """解析草稿目录并校验其位于 drafts 基目录之内（符号链接越界拒绝）。

    item_id 含路径分隔符或 ``..``，或 resolve() 后不在 drafts 基目录内 →
    返回 None（调用方报错且不删除任何文件）。3.6
    """
    if (
        not item_id_
        or item_id_ in (".", "..")
        or "/" in item_id_
        or "\\" in item_id_
        or "\x00" in item_id_
    ):
        return None
    base = (evolution_dir(project_root) / "drafts").resolve()
    candidate = (base / item_id_).resolve()
    if not candidate.is_relative_to(base):
        return None
    return candidate


def reject_item(item_id_: str, project_root) -> dict:
    """拒绝路径（3.6）：删除该条目草稿目录并置 ``rejected``。

    仅 ``pending`` / ``draft_failed`` / ``accept_failed`` 可拒绝；
    ``accepted`` / ``auto_accepted`` / ``rejected`` 返回错误且不改动任何
    文件。删除前经 ``_safe_draft_dir`` 校验路径（符号链接解析后越界拒绝）。

    「状态校验 → 删草稿目录 → 写回」整体持 items.jsonl 同一把 flock 构成
    compare-and-set（与 ``accept_item`` 同范式，code-review item
    7d60d7df0370）：拒绝与 daemon 自动接受并发时，后到者在锁内重读必见
    先到者写回的最终状态、按幂等语义报错返回现状，不再以锁外读取的旧
    记录无条件覆盖——避免出现台账 ``rejected`` 而 STATE 仍挂 drafted SPEC
    且目录已提交的两存储矛盾。
    """
    now = datetime.now(timezone.utc).isoformat()
    path = items_path(project_root)
    marker_item: Dict[str, Any] = {}

    def _do() -> dict:
        items = _read_items_unlocked(path)
        rec = items.get(item_id_)
        if rec is None:
            return {"ok": False, "status": None, "error": f"条目不存在: {item_id_}"}
        status = rec.get("status")
        if status not in ("pending", "draft_failed", "accept_failed"):
            # 并发自动接受/拒绝先到并已写回最终状态：锁内重读即见，报错
            # 返回现状（幂等），MUST NOT 用锁外旧记录覆盖
            return {
                "ok": False,
                "status": status,
                "error": f"状态 {status} 不可拒绝（已决定条目不可拒绝）",
            }

        target = _safe_draft_dir(project_root, item_id_)
        if target is None:
            return {"ok": False, "status": status, "error": "草稿目录路径非法或越界，拒绝删除"}
        if target.is_dir():
            try:
                # 越界/符号链接校验已由 _safe_draft_dir 完成（resolve +
                # is_relative_to，两次 resolve 间无文件系统变更），不再重复
                # 判定（code-review item 1c78b6735e1c）
                shutil.rmtree(target)
            except OSError as e:
                return {"ok": False, "status": status, "error": f"草稿删除失败: {e}"}

        rec["status"] = "rejected"
        rec["decided_at"] = now
        # 锁内单条写回收口到 _write_items_unlocked（MUST NOT 再走
        # upsert_item/read_items，理由见 helper 说明）；直接复用 _do 开头
        # 读取的 items dict——持锁期间合作写者均被 flock 排除，锁内重读
        # 必然返回同一内容，纯属重复 IO（code-review item 05ecd61b5e37）。
        items[rec["id"]] = rec
        _write_items_unlocked(path, items)
        marker_item.update(rec)
        return {"ok": True, "status": "rejected", "error": None}

    outcome = _with_lock(path, _do)
    # 标记回写移到 items.jsonl 锁释放之后（code-review item c3bd82b14eed）：
    # compare-and-set 的状态写回已在锁内完成，todo.md 写入与 git 提交子进程
    # 不参与 CAS，放锁内只会无谓拉长持锁窗口（与 write_todo_marker 自身
    # 「git 子命令不得放入锁内」的纪律一致）。
    if outcome.get("ok") and marker_item:
        try:
            write_todo_marker(marker_item, disposition="拒绝")
        except Exception as e:  # noqa: BLE001 —— 回写失败不影响已成功的拒绝
            _logger.warning("evolution: 标记回写异常（已跳过）: %s", e)
    return outcome


def delete_item(item_id_: str, project_root, defer_commit: bool = False) -> dict:
    """删除路径：把条目记录移出 ``items.jsonl`` 并清理其草稿目录（硬删）。

    语义（用户确认）：
    - **任意状态均可删**（不设状态门，`accepted` / `auto_accepted` 亦允许）；
    - **硬删**：记录从 items.jsonl 移除，不写墓碑。已知后果——该 id 不再出现在
      ``known_ids()`` 中，todo.md 里同名记录会在下一轮分析 run 重新入库；
      前端确认弹窗须向用户明示此后果。
    - 草稿目录存在则一并删除（路径经 ``_safe_draft_dir`` 校验；符号链接越界
      拒绝并保持记录不动），避免留下无主目录。

    ``defer_commit``：置真时删除成功的标记回写不触发 git 提交（
    ``write_todo_marker`` 以 ``commit=False`` 落写），由批循环消费方在批末
    按项目调 ``commit_todo_marker`` 合并提交（当前唯一消费方 ``prune_items``，
    code-review item 15c9a7b72fbe）；缺省 False 保持「写后即提交」（dashboard
    手动单条删除路径语义不变）。

    读-改-写在同一把 flock 内完成（与 ``upsert_item`` 同范式），避免与 daemon
    侧写入交错。返回 ``{"ok", "status", "error"}``；``status`` 为删除前状态。
    """
    path = items_path(project_root)
    outcome: Dict[str, Any] = {}
    marker_item: Dict[str, Any] = {}

    def _do() -> None:
        current = _read_items_unlocked(path)
        rec = current.get(item_id_)
        if rec is None:
            outcome.update({"ok": False, "status": None, "error": f"条目不存在: {item_id_}"})
            return
        status = rec.get("status")

        target = _safe_draft_dir(project_root, item_id_)
        if target is None:
            outcome.update(
                {"ok": False, "status": status, "error": "草稿目录路径非法或越界，拒绝删除"}
            )
            return
        if target.is_dir():
            try:
                # 越界/符号链接校验已由 _safe_draft_dir 完成，不再重复判定
                # （code-review item 1c78b6735e1c）
                shutil.rmtree(target)
            except OSError as e:
                outcome.update({"ok": False, "status": status, "error": f"草稿删除失败: {e}"})
                return

        current.pop(item_id_, None)
        _write_items_unlocked(path, current)
        marker_item.update(rec)
        outcome.update({"ok": True, "status": status, "error": None})

    try:
        _with_lock(path, _do)
    except Exception as e:  # noqa: BLE001 —— 存储异常收敛为错误对象，不抛穿
        return {"ok": False, "status": None, "error": f"条目删除失败: {e}"}
    # 删除成功后回写标记（保留删除前的处理意见 + 删除：是）；回写失败不影响
    # 删除。移到 items.jsonl 锁释放之后（code-review item c3bd82b14eed）：
    # todo.md 写入与 git 提交子进程不参与 compare-and-set，放锁内只会无谓
    # 拉长持锁窗口。
    if outcome.get("ok") and marker_item:
        try:
            write_todo_marker(
                marker_item,
                disposition=_disposition_from_status(outcome["status"]),
                deleted=True,
                commit=not defer_commit,
            )
        except Exception as e:  # noqa: BLE001 —— 回写失败不影响已成功的删除
            _logger.warning("evolution: 标记回写异常（已跳过）: %s", e)
    return outcome


# ── 条目保留与自动清理（evo-item-retention-doc-tracking D1-D3）─────


def prune_items(project_root, now: Optional[datetime] = None) -> dict:
    """按保留策略清理 items.jsonl：保留最近 N 天 ∪ 最近 M 条并集，其余硬删。

    保留判据（design D1）：删除条件为「不在最近 ITEM_RETENTION_DAYS 天窗口
    内」AND「不在按创建时间倒序的前 ITEM_RETENTION_MIN 名内」——保留两者
    并集（数量较多者）。排序键 ``(_parse_iso(created_at), id)`` 倒序——解析
    归一 UTC 后按时刻比较（与窗口判定同一解析口径，混排非 UTC 偏移的 ISO
    串不依赖字典序），``id`` 作
    确定性兜底（等时条目在多次运行间稳定）。创建时间缺失或无法解析 MUST 判
    为保留（fail-open，D3：年龄不可知不得误删新条目）。analyzed 等条目清理
    不设状态门；pending 条目另有有界配额保护（R2，
    evo-evolution-item-retention-pending-quota）：按 created_at 倒序额外保留
    前 ITEM_RETENTION_PENDING_MIN 名，超配额最老 pending 仍按常规策略淘汰
    （修订 2026-09-19-evo-item-retention-doc-tracking 的「一刀切全状态」决策
    ——其前提「未决条目不会滞留出保留窗」已因人工接受闸门长期零消费失效；
    取配额而非无条件豁免：人工永不消费时队列仍可有界收缩，截断安全属性不破）。

    删除复用既有 ``delete_item``（D2：记录移出 items.jsonl + 草稿目录删除含
    越界校验 + todo.md 标记幂等回写，读-改-写在 flock 内），逐条 try/except
    ——单条异常计入 failed 不中断其余（spec「单条删除失败不中断其余清理」）。
    逐条以 ``defer_commit=True`` 关闭标记回写的即时提交，批末对本批删出的
    每个项目各调一次 ``commit_todo_marker`` 合并提交（``message_suffix`` 携带
    被清理条目明细）——与 ``auto_accept_pending`` 的批处理纪律对齐，避免
    首次清理历史积压时逐条 ls-files + add + commit + push 的提交风暴与单条
    push 失败的重复尝试（code-review item 15c9a7b72fbe）。

    计数口径：``delete_item`` 以返回值（非异常）表达预期失败——ok=False（条目
    已被并发删除 / 草稿路径越界 / 草稿删除 OSError）时该记录 MUST NOT 计入
    deleted，MUST 计入 failed 与 details，且 MUST NOT 从 kept 中移除（记录
    仍在 items.jsonl；kept = total - deleted 天然满足）。

    Returns: ``{"total", "kept", "deleted", "deleted_pending", "failed",
    "details"}``——``deleted_pending`` 为删除成功条目中 status=='pending' 的
    条数（与 ``deleted`` 同口径在删除循环内累加；零删除为 0，调用方以 ``.get``
    容错读取）。无受害者时 MUST 直接返回、不触发任何写。``now`` 为时区感知
    datetime，缺省 ``datetime.now(timezone.utc)``。
    """
    items = read_items(project_root)
    if not items:
        return {"total": 0, "kept": 0, "deleted": 0, "deleted_pending": 0,
                "failed": 0, "details": []}
    if now is None:
        now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=ITEM_RETENTION_DAYS)

    # 确定性次序：创建时间倒序 + id 兜底。解析经 _parse_iso 归一 aware UTC
    # 后按时刻比较（与窗口判定同一解析口径）；不可解析兜底极小哨兵置最旧侧，
    # 该类条目仍由下方 fail-open 分支保留，不影响保留判定。
    ordered = sorted(
        items.values(),
        key=lambda r: (
            _parse_iso(r.get("created_at")) or datetime(1, 1, 1, tzinfo=timezone.utc),
            str(r.get("id") or ""),
        ),
        reverse=True,
    )

    # 保留集 = 前 ITEM_RETENTION_MIN 名 ∪ 最近 ITEM_RETENTION_DAYS 天 ∪
    # 创建时间缺失/非法（年龄不可知 → 保留侧） ∪ pending 配额集
    keep_ids = {r["id"] for r in ordered[:ITEM_RETENTION_MIN]}
    for r in ordered:
        if r["id"] in keep_ids:
            continue
        created = _parse_iso(r.get("created_at"))
        if created is None or created >= cutoff:
            keep_ids.add(r["id"])

    # pending 配额保护（R2）：status=='pending' 的条目按 created_at 倒序额外
    # 保留前 ITEM_RETENTION_PENDING_MIN 名——与既有并集同构的有界配额，配额
    # 内 pending 不进清理候选，超配额最老 pending 仍被淘汰（队列有界）。
    # ordered 已按 created_at 倒序，直接顺取前 N 名即最新 N 条 pending。
    pending_ordered = [
        r["id"] for r in ordered
        if str(r.get("status") or "") == "pending"
    ]
    keep_ids.update(pending_ordered[:ITEM_RETENTION_PENDING_MIN])

    victims = [r for r in ordered if r["id"] not in keep_ids]
    if not victims:
        return {"total": len(items), "kept": len(items), "deleted": 0,
                "deleted_pending": 0, "failed": 0, "details": []}

    deleted = 0
    deleted_pending = 0
    failed = 0
    details: List[dict] = []
    # 生产者-scoped 收集：本循环真正删出的条目 id 按其项目名分组，供批末
    # 合并提交的 message_suffix 明细（与 auto_accept_pending 同纪律）。标记
    # 回写项目由 delete_item 内部按 rec["project"] 经 registry 解析，批末
    # 提交按同名项目收口，与写入口径对称。
    deleted_by_project: Dict[str, List[str]] = {}
    for rec in victims:
        eid = rec.get("id")
        try:
            result = delete_item(eid, project_root, defer_commit=True)
        except Exception as e:  # noqa: BLE001 —— 单条异常不中断其余清理
            failed += 1
            details.append({"id": eid, "ok": False, "error": str(e)})
            continue
        if result.get("ok"):
            deleted += 1
            if str(rec.get("status") or "") == "pending":
                deleted_pending += 1
            project_name = str(rec.get("project") or "")
            if project_name:
                deleted_by_project.setdefault(project_name, []).append(str(eid))
        else:
            # 预期失败（并发删除/越界/OSError）：记录仍在 items.jsonl
            failed += 1
            details.append(
                {
                    "id": eid,
                    "ok": False,
                    "status": result.get("status"),
                    "error": result.get("error"),
                }
            )
    # 批末合并提交：每个涉及项目各一次（无变更时 _commit_todo_marker 按
    # 「nothing to commit」info 收敛，不告警）
    for project_name, ids in sorted(deleted_by_project.items()):
        detail = "\n".join(f"- {eid}" for eid in ids)
        commit_todo_marker(
            project_name=project_name,
            message_suffix=f"保留策略清理条目（{len(ids)} 条）:\n{detail}",
        )
    return {
        "total": len(items),
        "kept": len(items) - deleted,
        "deleted": deleted,
        "deleted_pending": deleted_pending,
        "failed": failed,
        "details": details,
    }


# ── SPEC 位置解析（evo-item-retention-doc-tracking D5）────────────────

# 日期前缀正则：YYYY-MM-DD-<name>
_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
# 数字后缀正则：<name>-<digits>
_NUM_SUFFIX_RE = re.compile(r"-\d+$")


def _archive_name_candidates(dirname: str) -> List[str]:
    """对归档目录名生成全部归一化候选集（含原样）。

    覆盖三类归档命名：
    - ``YYYY-MM-DD-<name>``（标准归档，剥前缀）
    - ``YYYY-MM-DD-<name>-<n>``（冲突后缀，剥前缀+剥后缀）
    - ``<name>-<epoch>``（非标准形态，剥后缀）
    归一化 = 依次剥掉可选日期前缀与可选数字后缀后的若干候选形态（含原样），
    供全等比较。
    """
    candidates = {dirname}
    stripped_prefix = _DATE_PREFIX_RE.sub("", dirname, count=1)
    if stripped_prefix != dirname:
        candidates.add(stripped_prefix)
    stripped_suffix = _NUM_SUFFIX_RE.sub("", dirname, count=1)
    if stripped_suffix != dirname:
        candidates.add(stripped_suffix)
    stripped_both = _DATE_PREFIX_RE.sub("", _NUM_SUFFIX_RE.sub("", dirname, count=1), count=1)
    if stripped_both != dirname:
        candidates.add(stripped_both)
    return list(candidates)


def resolve_accepted_spec_dir(
    project_root, spec_name: str, archive_dirs_cache: Optional[List] = None
) -> Optional[Path]:
    """以条目记录中 ``spec_name`` 为权威名解析 SPEC 当前位置（D5）。

    1. ``spec_name`` 不满足 ``_KEBAB_RE``（含 ``..``/``/`` 穿越）→ 返回
       ``None``；
    2. ``spec/changes/<spec_name>/`` 是目录 → 返回（活跃优先）；
    3. 否则遍历 ``spec/archive/``，对每个目录名生成归一化候选集并判定
       ``spec_name`` **全等**比较，命中多个取 ``sorted()[-1]``；
    4. 无命中返回 ``None``。

    ``archive_dirs_cache``：可选的单元素缓存盒（调用方持 ``[None]`` 传入），
    到达步骤 3 的归档扫描时盒内仍为 ``None`` 则扫描 ``spec/archive/`` 子目
    录清单并回填，同盒后续调用直接复用——dashboard 列表端点据此让 N 条目
    共享一次扫描（item 13574ce93f9b 读放大治理），活跃/全等墓碑命中不触扫
    描仍零扫描；``None``（默认）＝每次调用自行扫描，既有行为不变。布尔判
    定方与目录解析共用本函数单一实现，MUST NOT 再派生平行判定副本。

    **MUST NOT 使用前缀匹配**：本仓库存在互为前缀的 spec 名
    （``evo-add-fast-track-scale-precheck`` 与
    ``evo-add-fast-track-scale-precheck-4afdbe``），前缀匹配会把后者的
    目录误归属给前者。

    不改动既有 ``resolve_spec_dir`` 语义：该函数按设计排除无日期前缀的
    软删除命名（服务于 STATE.md 无条目的场景），与本函数的 ``spec_name``
    权威入口前提不同。
    """
    if not isinstance(spec_name, str) or not _KEBAB_RE.match(spec_name):
        return None
    proot = Path(project_root)

    # 2. 活跃目录优先（探测经 _path_access_error 三态口径，code-review
    # item 0b1797d603b1：裸 is_dir() 会把 EACCES/EIO 上抛给调用方；不可
    # 访问时 WARNING 留痕后按「此层未命中」继续归档回退，同下方
    # _scan_archive_dirs 的故障口径）
    active = proot / "spec" / "changes" / spec_name
    acc_err = _path_access_error(active)
    if acc_err is not None:
        _logger.warning(
            "evolution: 解析 SPEC 目录探测 %s 不可访问，按未命中继续: %s",
            active, acc_err,
        )
    elif active.is_dir():
        return active

    # 3. spec/archive/ 遍历（全等比较，多个取 sorted 最后）
    archive_root = proot / "spec" / "archive"
    acc_err = _path_access_error(archive_root)
    if acc_err is not None:
        _logger.warning(
            "evolution: 解析归档根探测 %s 不可访问，按未命中返回 None: %s",
            archive_root, acc_err,
        )
        return None
    if not archive_root.is_dir():
        return None
    # 目录名与 spec_name 全等的候选优先：合法 spec 名本身允许数字结尾，
    # 归档名剥数字后缀可能把独立 spec（如 ``evo-foo`` 与 ``evo-foo-2`` 并存）
    # 误判命中，sorted 兜底会解析到错误目录。
    exact = archive_root / spec_name
    acc_err = _path_access_error(exact)
    if acc_err is not None:
        _logger.warning(
            "evolution: 解析归档目录探测 %s 不可访问，按未命中继续: %s",
            exact, acc_err,
        )
    elif exact.is_dir():
        return exact
    def _scan_archive_dirs() -> List[Path]:
        """归档子目录清单快照（IO/权限错误 → 空清单，同无归档命中口径）。"""
        try:
            return [child for child in archive_root.iterdir() if child.is_dir()]
        except OSError:
            return []

    if archive_dirs_cache is None:
        children = _scan_archive_dirs()
    else:
        if archive_dirs_cache[0] is None:
            archive_dirs_cache[0] = _scan_archive_dirs()
        children = archive_dirs_cache[0]
    hits = [
        child
        for child in children
        if spec_name in _archive_name_candidates(child.name)
    ]
    if not hits:
        return None
    # 归一化命中多个取 sorted()[-1]（目录名字典序）
    return sorted(hits)[-1]


# ── 任务 3.7：自动接受 ─────────────────────────────────────────────


def auto_accept_pending(project_root, state_machine, spec_run_at=None) -> dict:
    """对全部 ``pending`` 条目逐个走接受路径（``decided_by="auto"``，3.7）。

    逐条独立捕获异常：单条失败置 ``accept_failed`` 并写告警，不影响其余。
    MUST NOT 触碰 ``analyzed`` / ``draft_failed`` / 已决定条目。

    批末合并提交（evo-evolution-accept-marker-batching design D1/D3）：逐条
    接受以 ``defer_commit=True`` 关闭标记回写的即时提交。标记回写由
    ``write_todo_marker`` 按条目 project 字段经 registry 解析落到各源项目的
    ``.fenix/todo.md``，循环结束后对本批涉及的每个源项目各调一次
    ``commit_todo_marker``（``project_name=``）合并提交，消息附该项目本批
    接受条目的 id 明细——与 ``prune_items`` 同纪律，MUST NOT 钉死框架根
    ``project_path``（多项目部署下源项目标记改动会滞留未提交，框架根若恰有
    滞留改动反被卷进内容与消息不符的提交）。生产者-scoped 收集（只合并本循
    环自己的写入），不做文件级时间窗去抖——
    ``.fenix/todo.md`` 另有 self_review 生产者，时间窗会把对方滞留改动卷进
    错误消息的提交。

    ``spec_run_at``：``self_evolution.spec_run_at`` 配置原值（"HH:mm" 或 None），
    经 ``next_spec_run_at`` 换算为 UTC ISO 的 ``start_after``。同一批条目共用
    一次换算结果——它们是同一次巡检同时立项的，排到同一时刻才对得上「每日该
    时刻执行」的语义。None = 立项后立即执行。

    Returns: 汇总 ``{"total", "accepted", "failed", "details"}``。
    """
    items = read_items(project_root)
    pending = [rec for rec in items.values() if rec.get("status") == "pending"]
    start_after = next_spec_run_at(spec_run_at)
    summary = {"total": len(pending), "accepted": 0, "failed": 0, "details": []}
    accepted_by_project: Dict[str, List[str]] = {}
    for rec in pending:
        try:
            result = accept_item(
                rec["id"],
                project_root,
                state_machine,
                decided_by="auto",
                start_after=start_after,
                defer_commit=True,
            )
        except Exception as e:
            _logger.error("evolution: 自动接受条目 %s 异常: %s", rec["id"], e)
            _write_admin_warning(project_root, f"自进化条目 {rec['id']} 自动接受异常: {e}")
            summary["failed"] += 1
            summary["details"].append({"id": rec["id"], "ok": False, "error": str(e)})
            continue
        if result.get("ok"):
            # accepted 只计真正走完立项成功分支的 auto_accepted：幂等返回的
            # 现状条目（并发下已被他方接受/拒绝/分析等）不算本方接受，否则
            # 双消费者竞态下汇总虚报、极端时把 rejected 计成 accepted
            # （code-review item 9b358fdd4d78）。只有这些条目写了标记，明细
            # 同口径只收这些 id；标记回写按条目 project 字段经 registry 解析，
            # 批末提交按同名项目收口，与写入口径对称
            if result.get("status") == "auto_accepted":
                summary["accepted"] += 1
                project_name = str(rec.get("project") or "")
                if project_name:
                    accepted_by_project.setdefault(project_name, []).append(rec["id"])
        else:
            summary["failed"] += 1
        summary["details"].append(
            {
                "id": rec["id"],
                "ok": result.get("ok"),
                "status": result.get("status"),
                "spec_name": result.get("spec_name"),
                "error": result.get("error"),
            }
        )
    # 批末合并提交：每个涉及项目各一次（与 prune_items 同纪律；无变更时
    # _commit_todo_marker 按「nothing to commit」info 收敛，不告警）
    for project_name, ids in sorted(accepted_by_project.items()):
        detail = "\n".join(f"- {eid}" for eid in ids)
        commit_todo_marker(
            project_name=project_name,
            message_suffix=f"接受条目（{len(ids)} 条）:\n{detail}",
        )
    return summary


# ── 任务 3.8：契约产物解析 ─────────────────────────────────────────


class ContractError(ValueError):
    """分析 run 契约产物不合法（调用方判整轮失败，3.8）。"""


def read_contract(path, lenient: bool = False) -> Dict[str, Any]:
    """解析分析 run 契约产物 JSON（3.8）。

    任一不满足 MUST 抛 ``ContractError`` 判整轮失败（不产生任何条目）：
    - 文件存在（缺失报「产物文件未写出」，存在但不可读取报「产物文件不可
      读取」）且以 UTF-8 可解码（坏字节报
      「产物文件非 UTF-8 编码」）且 JSON 可解析（非法报「产物 JSON 不可解析」，
      可判别归因）；
    - JSON 可解析且为 dict；
    - 含 ``items`` 数组；
    - 每条含 ``project`` / ``date_section`` / ``title`` / ``verdict``(dict)
      且 ``section`` ∈ {浪费, 失误, 可改进}；
    - ``id`` 若提供必须为字符串。非字符串真值 id 直达 ``upsert_item`` 会使
      ``sorted()`` 混排 str/int 键抛 TypeError，该条目每轮复现同一异常成
      永久阻塞（code-review item a29d89428f7f），故在契约层整轮拒绝。通过
      校验的字符串 id 一律摘除（code-review item 85122b11ef03）：身份键单源，
      恒由落库侧 ``_resolve_entry_id`` 复算，与选批层 select_pending_entries
      的复算键、known_ids 比对键同口径——采信代理自拟合规 id 会使条目以与
      复算值不同的 id 落库、下一轮失配重分析；摘除亦保证批末合并提交
      message_suffix 恒为 item_id 的 12 位 hex 形态，不污染按条目 id 对账的
      git commit 审计线索（design D3，code-review item 2b0d1be7bb07）。

    单条目契约错误（上面后三条）默认（``lenient=False``）保持整份拒绝，
    既有调用方行为不变；``lenient=True``（evo-add-evolution-contract-
    partial-accept 1.1，仅 evolution 落库链路启用）改为收集该条错误并跳过、
    合法条目照常通过——拒绝粒度从「整份」细化到「单条」，与输入侧
    todo.md 未知小节「跳过+WARNING」宽口径对齐。文件级错误与「全部条目
    非法」（模型大面积跑偏，D3）仍整体抛 ContractError。

    解析成功后由调用方删除产物文件。返回 {"run_id", "degraded", "items",
    "errors"}：``items`` 为通过校验的条目；``errors`` 为
    ``[{"index", "message"}]`` 逐条错误记录（严格口径恒为空列表）。
    """
    # 失败归因分级（evo-add-evolution-product-salvage）：「产物文件未写出」
    # 与「产物 JSON 不可解析」拆成两个可判别的 ContractError 文案——告警与
    # 日志可直接判别失败面（前者是子代理从未写出/被清理，后者是半写截断
    # 或内容损坏，处置不同）。「文件存在但不可读取」（PermissionError 等
    # 其余 OSError）另列「产物文件不可读取」（code-review item
    # afdd01955451），归因精度与该拆分动机一致。
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise ContractError(f"产物文件未写出: {e}") from e
    except OSError as e:
        # 「文件存在但不可读」形态（权限拒绝/路径是目录等）单列归因（code-
        # review item afdd01955451）：真实故障在读取侧权限/路径形态，不归入
        # 「未写出」误导告警消费方向子代理产出环节排查
        raise ContractError(f"产物文件不可读取: {e}") from e
    except UnicodeDecodeError as e:
        # 坏 UTF-8 字节（如子代理以非 UTF-8 编码写出产物）既非 OSError 也非
        # JSONDecodeError，裸穿透会击穿「任一不满足 MUST 抛 ContractError」的
        # 契约；单列第三条文案，与「未写出 / JSON 语法坏」可判别归因（处置不同）。
        raise ContractError(f"产物文件非 UTF-8 编码（含坏字节）: {e}") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ContractError(f"产物 JSON 不可解析: {e}") from e
    except RecursionError as e:
        # 深嵌套产物（低信 agent 产出）json.loads 抛 RecursionError，非
        # JSONDecodeError 子类，裸穿透会以裸异常而非 ContractError 判轮
        # 失败（code-review item e19e8effc26f，与 hook_engine/
        # integration_verify 同族先例对齐）
        raise ContractError(f"产物 JSON 不可解析（深嵌套超限）: {e}") from e
    if not isinstance(data, dict):
        raise ContractError("产物顶层不是对象")
    items = data.get("items")
    if not isinstance(items, list):
        raise ContractError("产物缺 items 数组")

    def _validate_item(item, idx: int):
        """单条目契约校验：通过返回 None，否则返回可归因错误文案。"""
        if not isinstance(item, dict):
            return f"items[{idx}] 不是对象"
        for field in ("project", "date_section", "title"):
            if not isinstance(item.get(field), str) or not item.get(field):
                return f"items[{idx}] 缺必填字段 {field}"
        if item.get("section") not in TODO_SECTIONS:
            return f"items[{idx}].section 不在三值枚举内: {item.get('section')!r}"
        verdict = item.get("verdict")
        if not isinstance(verdict, dict):
            return f"items[{idx}] 缺 verdict 对象"
        if "worth_spec" not in verdict or not isinstance(verdict.get("worth_spec"), bool):
            return f"items[{idx}].verdict.worth_spec 非法"
        # code-review item a29d89428f7f：缺失/空串回落 item_id 复算；非字符串
        # 真值 id（如数字）会在 upsert_item 锁内 sorted() 混排 str/int 键抛
        # TypeError，条目永久落不了库（调用方逐条跳过 → 每轮重试同一异常）。
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, str):
            return f"items[{idx}].id 非字符串: {raw_id!r}"
        return None

    valid_items: list = []
    item_errors: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        msg = _validate_item(item, idx)
        if msg is None:
            # 条目 id 单源（code-review item 85122b11ef03）：代理回传的 id
            # 一律摘除，身份键恒由落库侧 _resolve_entry_id 按 (project,
            # date_section, section, title) 复算，与选批层
            # select_pending_entries 的复算键、known_ids 比对键同口径。原
            # 白名单口径（code-review item 2b0d1be7bb07：不合规形态摘除、
            # 合规形态采信）会放行代理自拟但与复算值不同的合规 id——条目以
            # 该 id 落库后，下一轮 known_ids 按复算值比对必然失配，同一
            # todo 条目跨轮重复分析（仅剩 todo.md 标记兜底）；摘除后批末
            # 合并提交的 message_suffix（``- {eid}``）也恒为 item_id 的
            # 12 位 hex 形态，不污染按条目 id 对账的 git commit 审计线索
            # （design D3）。
            item.pop("id", None)
            valid_items.append(item)
        elif lenient:
            # 宽口径：单条非法只牺牲该条，错误清单随返回值上交落库侧归因。
            item_errors.append({"index": idx, "message": msg})
        else:
            raise ContractError(msg)

    if lenient and items and not valid_items:
        # D3 全非法仍 fail-closed：单条跳过的宽口径不适用于「模型大面积
        # 跑偏」，防坏数据入库的原始动机保留，整份拒绝。
        raise ContractError(
            f"产物全部 {len(items)} 条条目契约非法，整份拒绝"
            f"（首条: {item_errors[0]['message']}）"
        )

    return {
        "run_id": data.get("run_id"),
        "degraded": data.get("degraded"),
        "items": valid_items,
        "errors": item_errors,
    }
