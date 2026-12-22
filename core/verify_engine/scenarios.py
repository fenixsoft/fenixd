"""
scenarios.py — 测试场景数据结构定义与校验

定义了 TestStep、Assertion、TestScenario 三个核心数据类，
以及场景加载/校验/序列化逻辑。
"""

from dataclasses import dataclass, field
from typing import Any, Optional
import json
import logging
import math
import re
from pathlib import Path

from .fs_ops import atomic_write_json
from .regex_safety import (
    compile_regex,
    has_nested_quantifier,
    regex_lib,
)

# 旁路 getLogger 守卫（test_logger_no_bypass）：core/ 内 MUST 用 Fenix Harness.
# 可传播层级字面量（同 verify_engine 既有 judge_files/scenario_static_check
# 口径），getLogger(__name__) 会落 core.* 死层级、告警写丢
logger = logging.getLogger("fenixd.verify_engine.scenarios")

# ── schema 版本标记（frozen-scenario-schema-migration D2）──────────
# 当前场景文件 schema 版本号。写入端恒定写入；读侧按版本路由迁移：
# 无版本=旧 schema 走迁移，当前版本直通，未知版本走迁移尝试+字段差异报错。
SCHEMA_VERSION = 1

# ── 契约版本标记（evo-frozen-scenario-contract-versioning D1）──────
# 场景验收契约规则版本（条目级字段，语义：「本冻结集符合哪个版本的场景
# 验收契约规则」）。v2 = 「web 场景 MUST 含 navigate 步骤（绝对 URL）」。
# 字段缺失或非整型 → 视为 1（存量兼容，与 _schema_version_notes /
# migrate_scenario_schema 的条目级字段口径一致）；< CURRENT_CONTRACT_VERSION
# 的冻结集在加载时经 migrate_frozen_contract 机械迁移（见下方迁移函数）。
CURRENT_CONTRACT_VERSION = 2

CONTRACT_VERSION_FIELD = "contract_version"

# ── step timeout 量级上限（code-review item 9fdde9c28d89）──────────
# 负值/非有限值已有双层拦截，但有限大值（如 planner 以毫秒语义误写
# "600000"≈7 天）能过两道拦截并作为 wait_for/请求超时如实等待，单场景
# 占住并行槽挂起整轮验证，后果与 inf 被拦相同。定义在校验层、运行层
# （cli_runner._execute_run）共用同一常量防口径漂移。
MAX_STEP_TIMEOUT = 1800.0  # 30 分钟

# ── web 无 target wait 步骤毫秒数上限（code-review item b3113c78efad）──
# 单源常量：运行层（browser.py execute_action 的 wait 分支拦截与 drag 三时长
# 钳制，原 browser 本地 _MAX_WAIT_MS，item 03121e3f15f4）与验收层（
# _validate_web 对无 target wait value 的量级预检）共用同一上限防口径漂移，
# 与上方 MAX_STEP_TIMEOUT 同款单源取向。常量本体落本文件（词表/常量权威源，
# browser 侧已 import scenarios，验收层反向 import browser 会成环）。
MAX_WAIT_MS = 600_000  # 10 分钟


# ── 旧 schema 字段迁移（frozen-scenario-schema-migration D1/D2）────
# 冻结文件（frozen test_scenarios.json）可能以旧字段形态生成：
#   - cli run 步骤：value → command
#   - output_match 断言：value → expected
# 迁移仅对「目标字段缺失且旧字段存在」生效（新 schema 字段存在时零干扰）；
# 迁移后经既有校验；无法迁移（字段整体缺失）时在校验报错中附具体字段差异清单。


def migrate_scenario_schema(raw: list) -> list:
    """旧 schema 场景 dict 列表迁移（读侧预校验步骤）。

    识别旧字段形态并映射到新字段（仅当目标字段缺失时迁移，新字段存在零干扰）：
      - run 步骤（cli 场景，action == 'run'）：value → command
      - output_match 断言（type == 'output_match'）：value → expected

    返回迁移后的新列表（浅拷贝，原列表与各 dict 不变——读无副作用）。
    """
    migrated = []
    for item in raw:
        if isinstance(item, dict):
            migrated.append(_migrate_scenario_dict(item))
        else:
            migrated.append(item)
    return migrated


def _migrate_scenario_dict(d: dict) -> dict:
    """单条场景 dict 迁移：按需把旧字段映射到新字段（浅拷贝，原 dict 不变）。"""
    out = dict(d)
    steps = out.get("steps")
    if isinstance(steps, list):
        new_steps = []
        for s in steps:
            if isinstance(s, dict) and s.get("action") == "run":
                # cli run 旧字段：value → command（仅当 command 缺失时迁移）。
                # 迁移即改名（code-review item 0cec4504837b）：命中时同步剔除
                # 旧 value 键——只增不删会写出「value + command + 新版本号」
                # 混排条目，违背 prepare_scenarios_for_write「写盘恒为当前
                # schema 形态」承诺；且残留旧键在分析侧有同名消费语义
                # （scenario_semantics 步骤指纹 _step_text 与 run 探针对比、
                # scenario_static_check 2 汉字选择器扫描均读 value），同一
                # 命令被双计指纹/误判 relax/误报选择器情报。运行层 _execute_run
                # 只读 command，剔除无运行行为影响。
                if "value" in s and "command" not in s:
                    s = {**{k: v for k, v in s.items() if k != "value"},
                         "command": s["value"]}
            new_steps.append(s)
        out["steps"] = new_steps
    assertions = out.get("assertions")
    if isinstance(assertions, list):
        new_asserts = []
        for a in assertions:
            # output_match 断言旧字段：value → expected（仅当 expected 缺失时
            # 迁移）。迁移即改名同步剔除旧 value 键（口径同上方 run 分支，
            # item 0cec4504837b）：断言模型无 value 字段，残留键经 from_dict
            # 落 extra、to_dict 回环原样写回，旧字段在冻结集中长期残留
            if (
                isinstance(a, dict)
                and a.get("type") == "output_match"
                and "value" in a
                and "expected" not in a
            ):
                a = {**{k: v for k, v in a.items() if k != "value"},
                     "expected": a["value"]}
            new_asserts.append(a)
        out["assertions"] = new_asserts
    return out


def _schema_version_notes(raw: list) -> list[str]:
    """未知 schema_version 条目的路由说明（D2：未知版本走迁移尝试+差异报错）。

    返回人类可读注释列表（供 load_scenarios 在校验报错时附加版本上下文）。
    """
    notes = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        ver = item.get("schema_version")
        if ver is None:
            continue
        # 精确类型门槛（type(...) is int，归一口径先例 _entry_contract_version
        # 的 bool 拒绝）：True==1、1.0==1 使裸 != 比较把手工修坏的 true/1.0
        # 版本声明漏过版本注记，非整型声明同样落入下方「未知 schema_version」
        # 注记分支（code-review item dfa18eab780b）
        if ver != SCHEMA_VERSION or type(ver) is not int:
            sid = item.get("id") or f"[{i}]"
            if type(ver) is int and ver > SCHEMA_VERSION:
                # 声明版本新于当前实现（如新版写出的文件被旧版读）：措辞对齐
                # migrate_frozen_contract 对更新版本 fail-closed 的「不降级」
                # 语义（code-review item 02ad2158ef64），不把「更新 schema」
                # 误描述为「旧 schema 迁移尝试」误导 admin 修复方向。
                notes.append(
                    f"场景'{sid}'声明更新 schema_version={ver!r}"
                    f"（当前 {SCHEMA_VERSION}），无降级迁移路径，"
                    f"仍失败则以下为字段差异清单"
                )
            else:
                notes.append(
                    f"场景'{sid}'声明未知 schema_version={ver!r}，已按旧 schema "
                    f"迁移尝试，仍失败则以下为字段差异清单"
                )
    return notes


def prepare_scenarios_for_write(raw: list) -> list:
    """写端归一化（frozen-scenario-schema-migration 2.1）。

    场景补齐写回 / ``_scenarios_full.json`` 备份更新等写盘路径共用：
    旧 schema 字段先迁移（与读侧同源，``migrate_scenario_schema``），
    再恒定写入 ``schema_version`` 标记——写盘文件始终为当前 schema
    形态，读侧版本路由直通，不残留「旧字段 + 新版本号」的不一致组合。

    evo-frozen-scenario-contract-versioning D1：额外恒定盖
    ``contract_version = CURRENT_CONTRACT_VERSION`` 戳（与 schema_version
    盖戳同处）——新建/冻结写回的文件天然是当前契约版本，下轮加载零迁移、
    不产生「新产场景被判旧契约」副作用。
    """
    return [
        {
            **d,
            "schema_version": SCHEMA_VERSION,
            CONTRACT_VERSION_FIELD: CURRENT_CONTRACT_VERSION,
        }
        if isinstance(d, dict)
        else d
        for d in migrate_scenario_schema(raw)
    ]


# ── 契约版本迁移（evo-frozen-scenario-contract-versioning D2）──────
# 冻结集按条目级 contract_version 路由到对应版本迁移函数；迁移是纯函数
# （不读写盘），base_url 由调用方（pipeline）注入——本文件属引擎层，
# MUST NOT import pm_engine。


def _entry_contract_version(item) -> int:
    """单条冻结集条目 ``contract_version`` 的归一（缺失/非整型/非正整型 → 1）。

    条目级「版本归一」的唯一权威实现：frozen_contract_version（min 侧）与
    migrate_frozen_contract 的 max_declared（max 侧）共用，归一式只写这一份，
    防两处内联写法单向漂移（code-review item 9c0145265be7）。

    type(...) is int（code-review item 380e0508406d）：bool 是 int 子类，
    isinstance 会把 contract_version:true 当成 1 放行；精确类型拒绝 bool，
    与「非整型→1」的文档语义一致。max(v, 1)（code-review item 03b0371dc1fb）：
    负/零整型不是合法契约版本号，与「非整型→1」同口径归一为 1；正版本号
    （含新于目标版本的更新声明）原样返回。max 侧沿用同一钳制不影响
    fail-closed 判定：max_declared 只在 min 侧判定 current <= current_version
    之后执行，此时 current_version >= current >= 1，非法值钳到 1 仍不可能
    大于 current_version，正值更新声明不受钳制影响——与不钳的旧内联式
    逐路径等价。
    """
    if not isinstance(item, dict):
        return 1
    v = item.get(CONTRACT_VERSION_FIELD)
    return max(v, 1) if type(v) is int else 1


def frozen_contract_version(scenarios: list) -> int:
    """冻结集条目级 ``contract_version`` 的最小值（缺失/非整型/非正整型视为 1）。

    冻结集按统一生成批次落盘，条目版本不一致本身即异常——取 **min** 保守
    迁移（任一旧条目都走迁移，D1 口径）。空集返回 1（同缺失语义），由
    migrate_frozen_contract 以 ``all_scenarios_stale`` 处置。

    Args:
        scenarios: 场景 dict 列表（根节点 JSON 数组的原始条目）。

    Returns:
        整型版本号（>= 1）。
    """
    # 逐条目归一口径（bool 精确拒绝/负零钳制）单源于 _entry_contract_version
    # （code-review item 9c0145265be7），本函数只保留 min 聚合语义。
    versions = [_entry_contract_version(item) for item in scenarios]
    return min(versions) if versions else 1


def migrate_frozen_contract(
    scenarios: list,
    current_version: int = CURRENT_CONTRACT_VERSION,
    base_url: str = "",
) -> dict:
    """迁移冻结场景集到当前契约版本（纯函数，不读写盘）。

    以集内 ``contract_version`` 最小值（缺失/非整型=1，见
    ``frozen_contract_version``）为起点，经 ``_CONTRACT_MIGRATIONS``
    登记表逐段推进（支持跳版本：v1 直迁当前版 = 依次执行各段逻辑，
    前段产物直接喂后段）。未登记版本段 fail-closed——MUST NOT 猜测或
    跳过版本，返回 ``aborted='no_migration_path'`` 交回既有 corrupt →
    env_blocked 人工通道。集内版本号新于目标版本同理 fail-closed（降级
    部署 / 新 fenix 写出的文件）：旧规则集 MUST NOT 静默校验未知更新
    schema，同以 ``aborted='no_migration_path'`` 交人工通道（code-review
    item c542bb97d171）。

    Args:
        scenarios: 冻结场景 dict 列表（原始 JSON 数组，未过 load_scenarios）。
        current_version: 迁移目标版本（默认当前契约版本常量）。
        base_url: 引擎契约供给的被测实例 base_url（web 场景缺 navigate
            时合成 navigate 步骤的候选 URL；空串 = 无可用基址）。

    Returns:
        dict（D2.1）：
          - migrated: 已迁移（含版本戳）的场景 dict 列表（已剔除无法迁移项）
          - pending_replan: 无法机械迁移的场景 id 列表
          - aborted: 'all_scenarios_stale'（迁移后无任何合法场景 / 空集）
            | 'no_migration_path'（未登记版本段 / 集内版本新于目标版本）
            | ''（正常）
    """
    if not scenarios:
        return {"migrated": [], "pending_replan": [], "aborted": "all_scenarios_stale"}
    current = frozen_contract_version(scenarios)
    if current > current_version:
        # fail-closed：无「降级迁移」概念，不猜不静默放行（c542bb97d171）
        return {
            "migrated": [],
            "pending_replan": [],
            "aborted": "no_migration_path",
        }
    # 混合版本集防线（code-review item 74be485d930f）：min 路由只看集内最小
    # 值，集内同时存在旧条目与声明更新契约版本的条目时（新版 fenix 写出后
    # 又被旧版追加 / 冻结文件被部分改写），后者会被逐段迁移一路盖成目标版本
    # 戳、按旧规则静默校验采纳，旁路上方 min 判定的 fail-closed。版本不一致
    # 本身即异常——补 max 校验：任一条目声明新于目标版本即同款交人工通道
    # （「任一存疑即人工」口径），正常单版本路径行为不变。条目版本归一
    # （含钳制）单源 _entry_contract_version（code-review item 9c0145265be7）：
    # 钳制不改变本判定可达路径行为的理由见其 docstring。
    max_declared = max(_entry_contract_version(item) for item in scenarios)
    if max_declared > current_version:
        # fail-closed：声明更新契约版本的条目不降级不静默放行（c542bb97d171）
        return {
            "migrated": [],
            "pending_replan": [],
            "aborted": "no_migration_path",
        }
    migrated = scenarios
    pending_replan: list = []
    while current < current_version:
        step = current + 1
        fn = _CONTRACT_MIGRATIONS.get(step)
        if fn is None:
            # fail-closed：未登记的版本段不猜不跳过，退回既有人工通道。
            # pending_replan 与 migrated 一致清空：迁移中途回滚 = 已迁移段
            # 产物一并丢弃，保留部分清单会与「全部回滚」事实不匹配
            return {
                "migrated": [],
                "pending_replan": [],
                "aborted": "no_migration_path",
            }
        migrated, pending = fn(migrated, base_url=base_url)
        pending_replan.extend(pending)
        current = step
    if not migrated:
        return {
            "migrated": [],
            "pending_replan": pending_replan,
            "aborted": "all_scenarios_stale",
        }
    return {"migrated": migrated, "pending_replan": pending_replan, "aborted": ""}


# ── 绝对 URL 形态判据（code-review item f4bbbcb7f6ab）─────────────
# 契约 v2「web 场景 MUST 含绝对 URL navigate」验收的核心判据，三处共用
# （_find_step_url_candidate 候选判定 / web navigate 验收 / api url 验收），
# 避免同一模式多处内联、后续调整时单处修改漂移。
# scheme 大小写不敏感（code-review item eed5af449735）：RFC 3986 中 scheme
# 大小写等价，运行层 browser.py navigate 判 scheme 已按 IGNORECASE 放行
# HTTPS://EXAMPLE.com（item bbca5c47bea6），验收层同口径——大小写敏感会把
# 合法大写 scheme 绝对地址确定性打回，形成「验收拒、运行层可跑」的整轮
# replan 白耗。
_ABSOLUTE_URL_RE = r"(?i)^https?://\S+$"


def _find_step_url_candidate(steps) -> str:
    """场景内步骤的 ``url`` 字段候选（web 场景 api 形态残留/手写场景）。

    只取步骤顶层 ``url`` 字段、且匹配 ``^https?://\\S+$`` 的首个值——
    MUST NOT 从 steps 文本正则挖 URL：web 场景不含 ``run`` 步骤
    （``CLI_ACTIONS = {"run"}``，web 场景带 run 本身即校验错误），
    navigate 目标 URL 的权威载体是步骤 ``value`` 字段（serving.py:578-579）；
    ``click/type`` 的 ``target``/``value`` 是选择器与输入值，正则命中即为误取。
    """
    if not isinstance(steps, list):
        return ""
    for s in steps:
        if isinstance(s, dict):
            url = s.get("url")
            if isinstance(url, str) and re.match(_ABSOLUTE_URL_RE, url.strip()):
                # 返回 strip 后的值（code-review item 48320e6f6abb）：合成
                # navigate 步骤的 value 不携带首尾空白，避免运行期浏览器以
                # invalid URL 拒绝导航造成场景伪失败。
                return url.strip()
    return ""


def _migrate_contract_to_v2(scenarios: list, base_url: str = ""):
    """契约 1 → 2 迁移段：v2 = 「web 场景 MUST 含 navigate 步骤（绝对 URL）」。

    逐场景处理（migrate_frozen_contract D2.2）：
      1. 非 web 场景（kind ∈ {cli, api}）：无需 navigate 规则 → 原样保留，
         仅盖 contract_version = 2；
      2. web 场景且已有 navigate 步骤：仅盖戳（不重复插入、不改 navigate
         既有字段）；
      3. web 场景缺 navigate：候选 URL 取值顺序——场景内 step 的 ``url``
         字段（``^https?://\\S+$``）> 入参 ``base_url``；命中则合成
         ``{"action": "navigate", "value": <url>, "description": ...}`` 插入
         steps 首位（与「web 场景先打开页面再交互」语义一致）并盖戳；
         两者皆无 → 该场景移入 pending_replan、从迁移结果剔除。
      4. web 场景 ``steps`` 存在但非列表（dict/str/None）：场景文件已损坏
         → 原样透传（不盖版本戳、不合成 navigate），由读端
         ``validate_scenario_dicts`` 以字段级差异报 corrupt → env_blocked
         人工通道（code-review item 73e706677c11：旧实现非空 base_url 下
         静默丢弃原 steps 换成 [nav_step]，把本应报损坏的文件白洗成
         「合法单 navigate 场景」）。

    Returns:
        (migrated, pending)：同一版本段的无副作用迁移结果。
    """
    migrated: list = []
    pending: list = []
    for i, item in enumerate(scenarios):
        if not isinstance(item, dict):
            # 非 dict 条目无字段可操作：原样保留（过不了验收是它自身的
            # 问题，由读端校验在迁移后统一报 corrupt）
            migrated.append(item)
            continue
        sid = item.get("id") or f"[{i}]"
        kind = item.get("kind", "web")
        if kind != "web":
            migrated.append({**item, CONTRACT_VERSION_FIELD: 2})
            continue
        steps = item.get("steps")
        # 损坏 steps 不迁移（见 docstring 4，含缺失/显式 null）：与上方非 dict
        # 条目同款透传，交回读端校验失败通道。
        if not isinstance(steps, list):
            migrated.append(item)
            continue
        has_navigate = any(
            isinstance(s, dict) and s.get("action") == "navigate" for s in steps
        )
        if has_navigate:
            migrated.append({**item, CONTRACT_VERSION_FIELD: 2})
            continue
        url = _find_step_url_candidate(steps)
        if not url:
            url = base_url
        if not url:
            pending.append(sid)
            continue
        nav_step = {
            "action": "navigate",
            "value": url,
            "description": "契约 v2 自动补齐（navigate 绝对 URL）",
        }
        # steps 必为 list（上方 not isinstance(steps, list) 已透传 continue），
        # 无需再防御。
        new_steps = [nav_step] + steps
        migrated.append({**item, "steps": new_steps, CONTRACT_VERSION_FIELD: 2})
    return migrated, pending


# 版本登记表：{目标版本: 迁移函数}。迁移函数签名
# ``fn(scenarios: list, base_url: str) -> (migrated: list, pending: list)``，
# 只负责「N-1 → N」这一步，版本戳由该段自盖。未来新增 v3 只需追加一个
# 函数 + 一个登记项，并递增 CURRENT_CONTRACT_VERSION。
_CONTRACT_MIGRATIONS = {2: _migrate_contract_to_v2}


# ── 常量 ──────────────────────────────────────────────────────────
#
# 多形态验证（add-verify-multi-kind-runner）：场景 kind ∈ web/cli/api，
# 词表按 kind 组织为 per-kind 常量。**本文件是词表唯一权威源**——
# agents/planner-plan.md 只引用摘要并标注本文件为权威源（spec
# multi-kind-planning-guidance：防枚举双源漂移），词表扩展须先改这里。

VALID_KINDS = {"web", "cli", "api"}

# ── web 词表（存量内容，行为不变）────────────────────────────

WEB_ACTIONS = {
    "click",
    "type",
    "clear",
    "select",
    "scroll",
    "hover",
    "wait",
    "navigate",
    "drag",
    "contextmenu",
    "seed",
    "dialog",
    "mock_api",
}

# 交互/非交互步骤显式集（add-mechanical-scenario-refetch-assertion design D3）：
# expect_network 仅允许挂在交互步骤上（监听窗口=该步骤执行起止，交互是请求的
# 归因主体）；非交互步骤（navigate/wait/seed/mock_api）无交互归因语义，携带
# 该字段在验收期拒绝。显式集合消除 spec「click/hover/contextmenu 等」的
# 「等」字歧义，防验收与实现各自解释漂移——收口于本文件（_validate_web 与
# 词表旁），引擎侧（browser.py）经下方 expect_network 单点函数消费同一口径。
INTERACTIVE_WEB_ACTIONS = frozenset(
    {"click", "type", "clear", "select", "scroll", "hover", "drag", "contextmenu", "dialog"}
)

# ── expect_network 形态定义单点（add-mechanical-scenario-refetch-assertion
#    design D3）：验收校验（_validate_web）与引擎断言执行（browser.py）共用
#    下方匹配函数与前缀约定，防校验/执行两处对「什么算匹配」各自漂移。
#    注：本函数不放 assertions.py——assertions.py 顶层 import 本模块
#    （WEB_ASSERTION_LAYERS），反向依赖成环，单点只能落在被依赖侧。

# URL 模式正则前缀：`re:` 开头按正则 search 匹配，否则纯子串（design D2，
# 与既有断言器 contains/regex 风格对齐）
EXPECT_NETWORK_RE_PREFIX = "re:"

# re: 前缀 pattern 编译缓存（code-review item 716220af1d85）：compile_regex 每次构造
# TimeoutRegex 并同时编译 stdlib 与 regex 库两份产物，而 url_matches_network_pattern
# 在引擎断言期（browser._evaluate_expect_network）按 captured URL 列表逐个调用，
# 每 pattern × 每 URL 各编译一次。pattern 来自已过验收的场景文件（数量有界）且
# 编译结果确定（非法正则的失败形态同样确定），模块级缓存编译产物避免逐次重编译。
# 上限口径对齐 browser._GLOB_RE_CACHE（daemon 常驻跨多轮运行 pattern 只增不减，
# 超阈值整表清空，重编译成本可忽略）
_NETWORK_PATTERN_COMPILE_CACHE: dict = {}
_NETWORK_PATTERN_COMPILE_CACHE_MAX = 512


def url_matches_network_pattern(url: str, pattern: str) -> bool:
    """expect_network 的 URL 模式匹配（引擎执行侧单点消费）。

    `re:` 前缀剥前缀后按正则 search；否则纯子串包含。pattern 非法
    （空/非字符串/正则编译失败）一律按不匹配收场——引擎侧永不抛，
    坏档形态应由验收期 ``validate_expect_network_form`` 拦截，此处
    只做防御（漏报方向保守：该过的场景判失败，不产生假通过）。
    """
    if not isinstance(url, str) or not isinstance(pattern, str) or not pattern:
        return False
    if pattern.startswith(EXPECT_NETWORK_RE_PREFIX):
        body = pattern[len(EXPECT_NETWORK_RE_PREFIX):]
        if not body.strip():
            # 裸 `re:` 空模式体：空正则 search 恒命中任意 URL（假通过通道），
            # 与验收期「url_pattern 正则体不得为空」同口径按不匹配收场，
            # 守住本函数 docstring 的漏报保守不变量（code-review item
            # e5a1b4c965da，防验收被绕过时的防御缺口）
            return False
        # 与断言侧同款回溯安全匹配（复用下沉共享层 regex_safety，code-review
        # item ee72d324ea15）：re: 前缀 pattern 由 planner 生成（有幻觉正则
        # 原语前科），裸 stdlib re.search 对嵌套量词类病态模式在长 URL（长
        # query 串等）上可指数回溯，长时间占住引擎事件循环。regex 库可用时
        # search 带按匹配面体积分档的匹配预算（见 regex_safety.
        # _regex_match_budget：基准 1.0s 每 64KB 匹配面线性加成、封顶 8.0s），
        # 超时按不匹配收场；库缺失时回退嵌套量词高危形态预检拒绝（与
        # cli_assertions 同款），再退 stdlib re。
        if regex_lib is None and has_nested_quantifier(body):
            return False
        cached = _NETWORK_PATTERN_COMPILE_CACHE.get(body)
        if cached is None:
            if len(_NETWORK_PATTERN_COMPILE_CACHE) >= _NETWORK_PATTERN_COMPILE_CACHE_MAX:
                _NETWORK_PATTERN_COMPILE_CACHE.clear()
            cached = compile_regex(body)
            _NETWORK_PATTERN_COMPILE_CACHE[body] = cached
        compiled, _regex_error = cached
        if compiled is None:
            # 编译失败（非法正则）：按不匹配收场，引擎侧永不抛（防御契约）
            return False
        try:
            return compiled.search(url)
        except re.error:
            # TimeoutRegexError（re.error 子类，regex 库匹配超时/判定非法）
            # 与 stdlib 回退路径的 re.error 统一按不匹配收场：漏报方向保守，
            # 不产生假通过，也不让病态正则占住事件循环
            return False
    return pattern in url


def validate_expect_network_form(entries) -> tuple:
    """expect_network 字段形态校验（验收侧单点消费，design D3）。

    Args:
        entries: TestStep.expect_network 原值（应为 list[dict]）。

    Returns:
        (errors, warnings)：errors 为逐条错误消息（每条带条目下标定位，
        调用方补场景/步骤前缀）；warnings 为不拦截验收的提示（当前仅
        min_count > 3 的易碎提示）。两列表均可为空。
    """
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(entries, list):
        return (
            [f"必须为列表（[{{url_pattern, min_count}}]），收到 {type(entries).__name__}"],
            [],
        )
    for j, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(
                f"条目{j}: 须为对象 {{url_pattern, min_count}}，"
                f"收到 {type(entry).__name__}"
            )
            continue
        pattern = entry.get("url_pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            errors.append(f"条目{j}: url_pattern 须为非空字符串，收到 {pattern!r}")
        elif pattern.startswith(EXPECT_NETWORK_RE_PREFIX):
            body = pattern[len(EXPECT_NETWORK_RE_PREFIX):]
            if not body.strip():
                # 裸 `re:` 前缀后空模式体编译必然成功、运行期空正则匹配
                # 任意 URL（假通过通道），与上方 url_pattern 非空检查同级
                # 验收期拦截
                errors.append(f"条目{j}: url_pattern 正则体不得为空，收到 {pattern!r}")
            # `re:` 前缀正则编译预检（坏档验收期前移先例：no_overlap
            # threshold / navigate URL 形态拦截同取向）——编译失败的模式
            # 引擎侧按不匹配收场，放行只会产出「该过判失败」的哑失败
            else:
                # 嵌套量词高危形态预检（坏档验收期前移，与下方编译预检同
                # 取向；code-review item f28027a1b692）：放行后 regex 库在场
                # 每 URL 匹配点仍可烧满 1s 超时（逐 URL 累计拖慢执行）、库
                # 缺失时引擎侧按不匹配收场产出「该过判失败」的哑失败，均
                # 白烧整轮验证；拒绝口径与 cli_assertions regex 断言的运行
                # 期预检一致
                if has_nested_quantifier(body):
                    errors.append(
                        f"条目{j}: url_pattern 含嵌套量词高危形态"
                        f"（灾难性回溯风险），收到 {pattern!r}"
                    )
                else:
                    # [fenix-ignore:434b1d7644e9] 与运行期 compile_regex 的合法性判定同源（regex_safety 刻意以 stdlib re.compile 判非法、regex 库只在其后接管 search 超时），regex 库专属语法在运行期同样编译失败按不匹配收场，不存在「验收拒、运行层可跑」分歧，改用 regex 库判定反而制造该方向真分歧
                    try:
                        re.compile(body)
                    except re.error as e:
                        errors.append(f"条目{j}: url_pattern 正则编译失败: {e}")
        min_count = entry.get("min_count")
        # bool 是 int 子类，显式排除（口径同 _parse_viewport）
        if isinstance(min_count, bool) or not isinstance(min_count, int) or min_count < 1:
            errors.append(f"条目{j}: min_count 须为正整数，收到 {min_count!r}")
        elif min_count > 3:
            # 过严断言易碎提示（design Risks：planner 滥用新字段取向）——
            # WARNING 不拦截验收，经本模块 logger 落验证日志
            warnings.append(
                f"条目{j}: min_count={min_count} > 3，过严的网络断言易碎"
                "（建议端点子串 + min_count: 1）"
            )
    return errors, warnings

WEB_ASSERTIONS = {
    # 第1层：元素存在性（确定性，0误判）
    "element_visible",
    "element_count",
    "element_not_exist",
    "element_focused",
    "element_enabled",
    # 第2层：交互可用性（确定性，0误判）
    "no_click_interception",
    "no_overlap",
    "in_viewport",
    "z_index_order",
    # 第3层：内容正确性（确定性，0误判）
    "text_match",
    "text_contains",
    "attribute_match",
    "no_console_error",
    "no_network_error",
    "no_auth_error",
    "dom_structure",
    # 第4层：布局完整性（启发式，需阈值）
    "no_overflow",
    "alignment",
}

WEB_ASSERTION_LAYERS = {
    "element_visible": 1,
    "element_count": 1,
    "element_not_exist": 1,
    "element_focused": 1,
    "element_enabled": 1,
    "no_click_interception": 2,
    "no_overlap": 2,
    "in_viewport": 2,
    "z_index_order": 2,
    "text_match": 3,
    "text_contains": 3,
    "attribute_match": 3,
    "no_console_error": 3,
    "no_network_error": 3,
    "no_auth_error": 3,
    "dom_structure": 3,
    "no_overflow": 4,
    "alignment": 4,
}

# ── cli 词表（spec multi-kind-scenario-model：CLI 词表与执行语义）────────
# 仅 run 一种步骤；6 种断言。无第 2 层（交互可用性是 DOM 概念）。

CLI_ACTIONS = {"run"}

CLI_ASSERTIONS = {
    # 第1层：存在性/状态（确定性，0误判）
    "exit_code",
    "file_exists",
    "dir_contains",
    # 第3层：内容正确性（确定性，0误判）
    "output_match",
    "file_content",
    "json_output",
}

CLI_ASSERTION_LAYERS = {
    "exit_code": 1,
    "file_exists": 1,
    "dir_contains": 1,
    "output_match": 3,
    "file_content": 3,
    "json_output": 3,
}

# ── api 词表（spec multi-kind-scenario-model：API 词表与响应捕获）──────
# http_request 通常一致；sse_connect 为流式（复杂度高时 fast-follow）。
# 无第 2 层。

API_ACTIONS = {"http_request", "sse_connect"}

API_ASSERTIONS = {
    # 第1层：存在性/状态（确定性，0误判）
    "status_code",
    "sse_event_count",
    # 第3层：内容正确性（确定性，0误判）
    "json_path",
    "response_header",
    "body_contains",
    "json_schema",
    "sse_event_matches",
    # 第4层：启发式阈值（失败=warning，需上下文判定）
    "latency_under",
}

API_ASSERTION_LAYERS = {
    "status_code": 1,
    "sse_event_count": 1,
    "json_path": 3,
    "response_header": 3,
    "body_contains": 3,
    "json_schema": 3,
    "sse_event_matches": 3,
    "latency_under": 4,
}

# ── 按 kind 词表索引（权威源）──────────────────────────────────

KIND_ACTIONS = {"web": WEB_ACTIONS, "cli": CLI_ACTIONS, "api": API_ACTIONS}
KIND_ASSERTIONS = {"web": WEB_ASSERTIONS, "cli": CLI_ASSERTIONS, "api": API_ASSERTIONS}
KIND_ASSERTION_LAYERS = {
    "web": WEB_ASSERTION_LAYERS,
    "cli": CLI_ASSERTION_LAYERS,
    "api": API_ASSERTION_LAYERS,
}

# ── 向后兼容别名（存量引用不变）────────────────────────────────
# web→VALID_ACTIONS：潜在别名与集合方法共存，避免库外引用断裂。

VALID_ACTIONS = WEB_ACTIONS

VALID_ASSERTIONS = WEB_ASSERTIONS

ASSERTION_LAYERS = {
    **WEB_ASSERTION_LAYERS,
    **CLI_ASSERTION_LAYERS,
    **API_ASSERTION_LAYERS,
}

# 需要选择器的断言类型（web 语义；CLI/API 断言不含 selector 概念）
# dom_structure 不在此列：执行器 _assert_dom_structure 只消费 parent/child
# 字段、从不读 selector，其必填规则由 ASSERTION_REQUIRED_FIELDS 单源表登记
# （code-review item b7b59e47a089）。
ASSERTIONS_REQUIRING_SELECTOR = VALID_ASSERTIONS - {
    "text_contains",
    "no_console_error",
    "no_network_error",
    "no_auth_error",
    "dom_structure",
}

# 需要target选择器的操作（web 语义；mock_api 的 target 为 URL 模式，seed 为 localStorage 键）
# wait 刻意不在此列：无 target 的 wait 是合法变体（browser.py 以 value 作为暂停毫秒数）
ACTIONS_REQUIRING_TARGET = {
    "click",
    "type",
    "clear",
    "select",
    "scroll",
    "drag",
    "hover",
    "contextmenu",
    "seed",
    "mock_api",
}


# ── 断言/操作必填字段单源表（evo-planner-scenario-schema-alignment D1）────
# 各类断言与操作的必填字段规则唯一权威表：写端校验（下方 _validate_cli /
# _validate_api 的必填字段分支）与生成侧 prompt 注入（prompt_builder
# _scenario_schema_section 运行时渲染）共用本表。扩展必填字段先改本表，
# 生成侧与校验侧同时生效——消除 2026-09-13 两批 100% 被写端剔除事故
# （agents/planner-plan.md 手写枚举与代码规则手工脱节）的根因。
#
# 条目结构:
#   key:     字段键。顶层键（如 "expected"），或 extra dict 键（前缀
#            "extra."，如 "extra.step" / "extra.path"）。
#   short:   字段短名（校验错误消息与 prompt 渲染共用）。
#   help:    人类可读补充说明（可选，无说明为空串）。
#   example: 合法 JSON 示例片段（prompt 样例渲染用，须为合法 JSON 值片段）。
#   mode:    判空语义（4.3 锁定既有校验细节，行为零变化）：
#              "post" = 缺失/空串/None 均非法（`not v`）；
#              "include_zero" = 仅缺失/空串/None 非法，0 类零值合法
#                （`v in ("", None)`，如 status_code 的 expected=0 是合法码）；
#              "none_only" = 仅 None（「未设置」哨兵）非法，空串/0 类零值
#                合法（`v is None`，如 json_path 的 expected="" 是合法
#                exact 期望）。
#
ASSERTION_REQUIRED_FIELDS: dict = {
    # ── cli 断言 ──
    "exit_code": (),
    "file_exists": (
        {
            "key": "extra.path",
            "short": "path",
            "help": "",
            "example": '"data/output.txt"',
            "mode": "post",
        },
    ),
    "dir_contains": (
        {"key": "extra.glob", "short": "glob", "help": "", "example": '"*.report"', "mode": "post"},
    ),
    "output_match": (
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"期望的输出内容"',
            # include_zero：数值 expected（如 0）按 str() 归一参与匹配，非缺参
            # （code-review item 01754605c87c）
            "mode": "include_zero",
        },
    ),
    "file_content": (
        {
            "key": "extra.path",
            "short": "path",
            "help": "",
            "example": '"data/output.txt"',
            "mode": "post",
        },
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"期望的文件内容"',
            # include_zero：数值 expected（如 0）按 str() 归一参与匹配，非缺参
            # （code-review item 01754605c87c）
            "mode": "include_zero",
        },
    ),
    "json_output": (
        {
            "key": "extra.step",
            "short": "step",
            "help": "指定解析哪个命名结果的 stdout",
            "example": '"<run 步骤的 as 命名>"',
            "mode": "post",
        },
        {
            "key": "extra.path",
            "short": "path",
            "help": "",
            "example": '"data.items.0.name"',
            "mode": "post",
        },
        # expected 必填（include_zero：数值 0 是合法 JSON 期望，与 status_code
        # 同款判空）——缺参时运行期 exact 的 None==None 会产出假通过
        # （code-review item baaae8c599ae）
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"期望的 JSON 值"',
            "mode": "include_zero",
        },
    ),
    # ── api 断言 ──
    "status_code": (
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": "200",
            "mode": "include_zero",
        },
    ),
    "sse_event_count": (
        {
            "key": "extra.min",
            "short": "min",
            "help": "下限",
            "example": "1",
            "mode": "include_zero",
        },
    ),
    "json_path": (
        {
            "key": "extra.path",
            "short": "path",
            "help": "",
            "example": '"data.items.0"',
            "mode": "post",
        },
        # expected 必填（code-review item 2cab94c9b2df）：缺 expected 的场景
        # 须在验收期与其他 api 断言同口径打回，而非耗一轮验证执行后靠运行期
        # fail-closed 才暴露。mode 用 none_only——exact 比对下空串（如
        # 「detail 为空串」，与 Assertion.expected 哨兵及执行侧拦截口径一致）
        # 与 0/False（如 data.code=0）都是合法期望，仅拒 None 哨兵
        # （code-review item a77baf1044ff）
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"data.items.0 的期望值"',
            "mode": "none_only",
        },
    ),
    "response_header": (
        {
            "key": "extra.header",
            "short": "header",
            "help": "",
            "example": '"Content-Type"',
            "mode": "post",
        },
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"application/json"',
            "mode": "post",
        },
    ),
    "body_contains": (
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"期望响应体包含的文本"',
            "mode": "post",
        },
    ),
    "json_schema": (
        {
            "key": "extra.schema",
            "short": "schema",
            "help": "",
            "example": '{"type": "object"}',
            "mode": "post",
        },
    ),
    "sse_event_matches": (
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"匹配事件内容模式"',
            "mode": "post",
        },
    ),
    "latency_under": (
        {
            "key": "expected",
            "short": "expected",
            # 口径注明（code-review item 2b2865714191）：latency_ms 含完整
            # 响应体传输时长，上限须按该口径放宽
            "help": "毫秒上限（含响应体传输时长）",
            "example": "500",
            "mode": "include_zero",
        },
    ),
    # ── web 断言 ──
    # parent/child 均无兜底：执行器以空选择器拼 locator 会在运行期以笼统的
    # 「断言执行异常」失败，故双必填（mode=post）；relation 有默认值
    # "contains"，不登记。
    "dom_structure": (
        {
            "key": "extra.parent",
            "short": "parent",
            "help": "父元素CSS选择器",
            "example": '"#list"',
            "mode": "post",
        },
        {
            "key": "extra.child",
            "short": "child",
            "help": "子元素CSS选择器",
            "example": '".item"',
            "mode": "post",
        },
    ),
    # text_match / attribute_match 必填内容参数（code-review item ea8d6a657ca4）：
    # 缺参在运行期是确定性失败守卫（assertions.py「缺少 expected / attribute
    # 字段」），与 json_output/json_path 先例（baaae8c599ae / 2cab94c9b2df）
    # 同形态——验收期前移打回，不耗一整轮验证。expected 的「未设置」哨兵是
    # None 而非空串（断言「元素文本/属性值为空串」是合法期望，须显式写
    # expected: ""，与 Assertion.expected 哨兵及运行层 `expected is None` 守卫
    # 同口径），故 mode=none_only 仅拒 None。
    "text_match": (
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"期望的元素文本"',
            "mode": "none_only",
        },
    ),
    "attribute_match": (
        {
            "key": "extra.attribute",
            "short": "attribute",
            "help": "要断言的属性名",
            "example": '"href"',
            "mode": "post",
        },
        {
            "key": "expected",
            "short": "expected",
            "help": "",
            "example": '"/docs/getting-started"',
            "mode": "none_only",
        },
    ),
    # text_contains 刻意不在本表登记：text/expected 二选一（运行层
    # `a.get("text") or a.get("expected", "")` 任一非空即合法），表条目是
    # 「逐字段 AND 必填」语义，登记任一字段都会误打回仅带另一字段的存量
    # 场景——按 no_overlap threshold 先例在 _validate_web 加类型专用分支。
}

# 操作必填字段单源表（键 = (kind, action)）。cli 仅 run；api 有
# http_request / sse_connect。web 操作必填字段（target 等）沿用
# ACTIONS_REQUIRING_TARGET 语义，不在此表重复。
ACTION_REQUIRED_FIELDS: dict = {
    ("cli", "run"): (
        {
            "key": "command",
            "short": "command",
            "help": "字符串=经 shell 执行；列表=argv 直接执行",
            "example": '"python3 script.py --flag"',
            "mode": "post",
        },
    ),
    ("api", "http_request"): (
        {"key": "method", "short": "method", "help": "", "example": '"GET"', "mode": "post"},
        {
            "key": "url",
            "short": "url",
            "help": "绝对 URL，origin 由框架改写",
            "example": '"https://<host>:<port>/api/data"',
            "mode": "post",
        },
    ),
    ("api", "sse_connect"): (
        {
            "key": "url",
            "short": "url",
            "help": "SSE 事件流绝对 URL",
            "example": '"https://<host>:<port>/events"',
            "mode": "post",
        },
    ),
}


def _field_missing(value, mode: str) -> bool:
    """必填字段判空语义（单源表锁定，4.3 等价性回归逐字段对齐）。"""
    if mode == "none_only":
        # 仅拒 None（「未设置」哨兵）：空串是 json_path expected 的合法
        # exact 期望（执行侧 _assert_json_path 对 exact 空串放行、仅拦
        # contains/regex 空串，见 api_assertions 同名分支）
        return value is None
    if mode == "include_zero":
        return value in ("", None)
    return not value


def _assert_lookup_value(assertion, key: str):
    """断言对象按单源表字段键取值：'expected' → assertion.expected；
    'extra.<k>' → assertion.extra.get(k)。"""
    if key == "expected":
        return assertion.expected
    if key.startswith("extra."):
        return assertion.extra.get(key[len("extra.") :])
    return None


def _step_lookup_value(step, key: str):
    """步骤对象按单源表字段键取值（operation 字段均为顶层键）。"""
    return getattr(step, key, None)


def _append_required_field_errors(
    errors: list, scenario_id: str, prefix: str, specs: tuple, lookup
) -> list[str]:
    """按单源表校验必填字段并追加错误消息（消息文本由 short/help 派生，
    与单源表改前逐字一致——行为零变化，4.3）。"""
    for spec in specs:
        value = lookup(spec["key"])
        if _field_missing(value, spec.get("mode", "post")):
            msg = f"场景'{scenario_id}'{prefix}: {spec['short']}"
            if spec.get("help"):
                msg += f"（{spec['help']}）"
            errors.append(msg)
    return errors


# ── 数据类 ────────────────────────────────────────────────────────


def _str_field(d: dict, key: str) -> str:
    """步骤字符串字段读入归一（code-review item 057b6e7741a5）：场景 JSON
    写出数字等非字符串形态时归一为 str——原样透传会令词表校验期的
    ``(step.value or "").strip()`` / ``step.url.strip()`` 抛 AttributeError，
    被外层包成不含场景 id 的笼统「解析失败」。归一口径与 browser.py 运行层
    的「仅以 is None 判缺失」（code-review item 205fe924442d）一致：键缺失
    或 null 归一空串，显式 0/False 等假值保留为 str 形态（"0"/"False"），
    不再被当「未提供」清空；不改变 wait 以毫秒数消费 value 等合法形态的
    运行语义；非法形态（如 navigate 收到数字）交词表校验走形态报错的
    字段级路径，不静默吞。"""
    raw = d.get(key)
    return "" if raw is None else str(raw)


def _str_field_strict(d: dict, key: str, hint: str = "") -> str:
    """stdin/body 字段严格直读（code-review item f045b9b58db8）：两字段运行层
    均有「须为字符串」结构化守卫（cli_runner run stdin / api_runner
    http_request body），经 _str_field 的 str() 强转装载后 dict/list 已变
    Python repr（如 "{'a': 1}"），运行层守卫在场景装载路径上永不可达，repr
    被静默注入子进程标准输入/请求体。此处原值直读：None 归一缺省空串（口径
    同 _str_field 的「仅以 is None 判缺失」），非 str 在验收期抛字段级
    ValueError（文案与运行层守卫口径一致以引导修复），异常由
    _parse_and_validate_scenario_dicts 补场景 id 定位；运行层既有守卫不动，
    保留为绕过验收路径（手工构造 TestScenario 直达）的兜底。"""
    raw = d.get(key)
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError(f"步骤 {key} 须为字符串{hint}，收到 {type(raw).__name__}")
    return raw


def _num_field(d: dict, key: str, strict: bool = True) -> Optional[float]:
    """步骤数值字段读入守卫（code-review item a0ba40d463e1）：timeout/duration
    写出 "30s" 等非数值串时 float() 强转抛 ValueError，被外层包成不含场景 id
    的笼统「解析失败」，与 _str_field 的字段级差异报错设计目标漂移。此处先做
    可转性守卫：非数值形态报字段级错误（字段名 + 原值，场景 id 由
    _parse_and_validate_scenario_dicts 的 except 分支补齐）；键缺失/null 返回
    None 作 has-value 标记（code-review item b52d4d781214：显式 0 须与缺省
    可区分才能穿过 to_dict 序列化，null 归一缺省与 depends_on 的 or [] 同款），
    数值 0 / 合法数字串照常 float() 归一，不静默吞。

    strict=False（解析层消费面守卫，code-review item 32fd915a6dc9）：两字段
    运行期消费点仅在 cli/api（timeout：cli run / api http_request；duration：
    api sse_connect），web 链路零消费且数值形态历来静默放行——web kind 的
    非数值形态同款降级 None 缺省，消除「数值放行 / 非数值废整场景」的误拒
    不对称，避免幻觉字段白耗一轮重排；消费方 kind 仍 strict 打回保持既有
    校验强度。"""
    raw = d.get(key)
    if raw is None:
        return None
    # type(...) is bool 拦截（code-review item 8b5db019accf）：float(True/False)
    # 合法（1.0/0.0），"timeout": true 会被静默归一成 1.0 秒而非走字段级报错；
    # 精确类型拒绝与 _parse_viewport / frozen_contract_version 的 bool 口径对齐。
    if type(raw) is bool:
        if not strict:
            return None
        raise ValueError(f"步骤 {key} 须为数值（秒），收到 {raw!r}") from None
    try:
        return float(raw)
    except (TypeError, ValueError, OverflowError):
        if not strict:
            return None
        raise ValueError(f"步骤 {key} 须为数值（秒），收到 {raw!r}") from None


@dataclass
class TestStep:
    """单个测试操作步骤。

    Attributes:
        action: 操作类型（web: click/type/clear/select/scroll/wait/navigate/
            dialog…；cli: run；api: http_request/sse_connect）
        target: CSS选择器（优先data-testid，其次语义选择器）
        value: 输入值（type/select/navigate/dialog使用）
        screenshot: 操作后是否截图
        description: 人类可读描述
        dialog: 点击触发的浏览器对话框处理（accept | dismiss）
        status: mock 响应状态码（mock_api 分支）
        prompt_text: prompt 对话框 accept 时提交的文本
        # cli run 字段
        command: 命令（字符串=shell / 列表=argv），见 prepare 解析约定
        cwd: 相对验证树根的工作目录
        env: 环境变量（值支持 {env:VAR} 插值）
        stdin: 注入标准输入
        timeout: 超时秒数（CLI 超时强杀=步骤失败；API 请求超时）
        as_: 命名结果（CLI run 命名输出；api http_request 命名响应，
            sse_connect 命名事件流）
        # api http_request / sse_connect 字段
        method: HTTP 方法（GET/POST/…）
        url: 绝对 URL（origin 由框架改写，路径保留）
        headers: 请求头（值支持 {env:VAR} 插值）
        body: 请求体
        body_type: 请求体类型（json/text）
        duration: sse_connect 收集窗口秒数（最多收集 100 个事件，触顶即截断）
        expect_network: 交互步骤网络请求断言期望（web，add-mechanical-
            scenario-refetch-assertion）：[{"url_pattern": <子串或 "re:" 前缀
            正则>, "min_count": <正整数>}]。挂交互步骤上与操作同对象（design
            D1），监听窗口=该步骤执行起止；非交互步骤携带在验收期拒绝。
    """

    action: str
    target: str = ""
    value: str = ""
    screenshot: bool = False
    description: str = ""
    dialog: str = ""
    # admin 修 2026-08-29（族谱爆炸根因之一）：mock 响应状态码（409/500 分支
    # 场景必需）与 prompt 对话框提交文本。此前 TestStep 序列化丢弃这两个键，
    # 引擎侧 mock_api/click 拿不到，4xx/5xx 场景全部按 200 成功返回、prompt
    # 场景拿到空串 → 断言系统性伪失败。
    status: int = 0
    prompt_text: str = ""
    # 多形态验证字段（add-verify-multi-kind-runner）
    command: object = None  # str 或 list
    cwd: str = ""
    env: dict = field(default_factory=dict)
    stdin: str = ""
    # 缺省 None 而非 0.0（code-review item b52d4d781214）：0.0 缺省与显式 0
    # 不可区分，to_dict 真值过滤会把显式 0（立即超时）静默丢成键缺失，runner
    # 回退 60s/30s 缺省——「runner 尊重 0、序列化丢 0」的单点矛盾在此消除
    timeout: Optional[float] = None
    as_: str = ""
    method: str = ""
    url: str = ""
    headers: dict = field(default_factory=dict)
    body: str = ""
    body_type: str = ""
    duration: Optional[float] = None  # has-value 标记，口径同上方 timeout
    # 交互步骤网络请求断言期望（add-mechanical-scenario-refetch-assertion）：
    # from_dict 显式构造、to_dict 回环序列化——TestStep 无 extra 字段机制，
    # 不补模型字段则该键在解析层被静默丢弃、引擎不可见（评审实测）。
    expect_network: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d: dict = {"action": self.action}
        if self.target:
            d["target"] = self.target
        if self.value:
            d["value"] = self.value
        if self.screenshot:
            d["screenshot"] = True
        if self.description:
            d["description"] = self.description
        if self.dialog:
            d["dialog"] = self.dialog
        if self.status:
            d["status"] = self.status
        if self.prompt_text:
            d["prompt_text"] = self.prompt_text
        if self.command not in (None, ""):
            d["command"] = self.command
        if self.cwd:
            d["cwd"] = self.cwd
        if self.env:
            d["env"] = self.env
        if self.stdin:
            d["stdin"] = self.stdin
        # 非 None 即写（code-review item b52d4d781214）：真值过滤会把显式 0
        # 丢成键缺失，cli/api runner「缺省仅在键缺失时生效」的立即超时语义
        # 被静默改写成 60s/30s 缺省
        if self.timeout is not None:
            d["timeout"] = self.timeout
        if self.as_:
            d["as"] = self.as_
        if self.method:
            d["method"] = self.method
        if self.url:
            d["url"] = self.url
        if self.headers:
            d["headers"] = self.headers
        if self.body:
            d["body"] = self.body
        if self.body_type:
            d["body_type"] = self.body_type
        # 非 None 即写（口径同上方 timeout，code-review item b52d4d781214）
        if self.duration is not None:
            d["duration"] = self.duration
        # 原样回写（形态校验在验收期 validate_expect_network_form，序列化层
        # 不清洗，坏档经 to_dict 回环后仍可被验收逐条定位）
        if self.expect_network:
            d["expect_network"] = self.expect_network
        return d

    @classmethod
    def from_dict(cls, d: dict, kind: Optional[str] = None) -> "TestStep":
        # kind：场景级 kind 透传（TestScenario.from_dict 传入），仅驱动
        # timeout/duration 的 strict 判定——零消费面（timeout：web；duration：
        # web 与 cli，见 _num_field 注释）非数值形态放行，消费方 kind strict。
        value = _str_field(d, "value")
        if d.get("action") == "navigate":
            # navigate URL strip 归一（code-review item 80d3812803c5）：
            # _validate_web 以 strip 后的值做 ^https?:// 形态判据，运行层
            # browser 消费的却是 value 本体——带首尾空白的 URL 可过验收、
            # 运行期被浏览器以 invalid URL 拒绝导航造成场景伪失败。与
            # _find_step_url_candidate 的 strip 先例（item 48320e6f6abb）
            # 同口径：校验判据与运行期实际消费值一致。仅 navigate 收口，
            # type/select 等输入值的首尾空白语义不变。
            value = value.strip()
        return cls(
            action=d["action"],
            # 字符串字段统一经 _str_field 归一（code-review item 33c887286b3d）：
            # 除参与词表校验的 target/value/url 外，description/dialog/
            # prompt_text/cwd/as/method/body_type 同为运行层字符串
            # 消费字段（runner 统一经 to_dict 回环消费），数字/布尔/对象等非
            # 字符串形态（如 cwd: 123、body_type: {}）原样透传会穿透验收期、
            # 拖到 cli_runner/api_runner/browser 运行层才失败，错误定位质量差；
            # 归一后形态偏差在验收期以 str 形态进入词表/必填校验或运行层字段级
            # 报错，与 _str_field 的字段级报错设计目标一致，不制造校验期
            # AttributeError。command（str|list）与 env/headers（dict）形态
            # 不同，保持原样直读。stdin/body 例外走 _str_field_strict（item
            # f045b9b58db8）：str() 强转会令 dict/list 变 Python repr 静默
            # 注入，运行层「须为字符串」守卫在装载路径上永不可达。
            target=_str_field(d, "target"),
            value=value,
            # 严格 bool 归一（口径对齐 external_net_errors_ok）：真值字符串
            # （"false"/"0" 等非空串）按 d.get 原样放行会意外启用截图，且经
            # to_dict 真值过滤（if self.screenshot → d["screenshot"] = True）
            # 回写后被静默改写成 true，坏档形态被抹掉，故仅接受布尔 True
            screenshot=d.get("screenshot") is True,
            description=_str_field(d, "description"),
            dialog=_str_field(d, "dialog"),
            # [fenix-ignore:56c49c2fafae] 唯一消费点 browser.py mock_api 已对 status 做 int() 强转+非法值结构化失败（不静默回退 200），数字字符串运行期可正常 mock，所述伪失败不存在；按建议回退 0 反而复活已修复的「4xx mock 静默变 200」缺陷
            # [fenix-ignore:5a8a2db866a5] or 兜底混同显式 0/None 属纯风格提示且行为无害：status 语义与 timeout/duration 的 has-value 口径不同——0 非合法 mock 状态码且 to_dict 对 status 走真值过滤（显式 0 本就不参与序列化），唯一消费点已 int() 强转兜底，改写收益低于扰动受守卫行的风险
            status=d.get("status", 0) or 0,
            prompt_text=_str_field(d, "prompt_text"),
            command=d.get("command"),
            cwd=_str_field(d, "cwd"),
            env=d.get("env") or {},
            # 严格直读非 str 验收期字段级打回（_str_field_strict，item
            # f045b9b58db8），repr 不再静默注入子进程标准输入
            stdin=_str_field_strict(d, "stdin"),
            # timeout/duration 可转性守卫（_num_field）：非数值串报字段级错误。
            # 解析层消费面守卫（code-review item 32fd915a6dc9）：两字段运行期
            # 消费点仅在 cli/api（timeout：cli run / api http_request；
            # duration：api sse_connect），web 链路零消费且数值形态历来静默
            # 放行——非数值形态对 web kind 降级 None 缺省与数值形态对齐，
            # 避免「幻觉字段废掉整场景」白耗一轮重排；消费方 kind（duration：仅 api）保持 strict
            # 打回，验收层 _validate_typed 的既有拦截强度不降级。kind 非 str
            # 手坏档落 timeout strict 侧、duration 缺省侧（kind 形态仍被验收拦截）。
            timeout=_num_field(d, "timeout", strict=kind != "web"),
            as_=_str_field(d, "as"),
            method=_str_field(d, "method"),
            url=_str_field(d, "url"),
            headers=d.get("headers") or {},
            # hint 与 api_runner 运行层守卫文案口径一致（item f045b9b58db8）
            body=_str_field_strict(d, "body", "（结构化对象请写成 JSON 文本）"),
            body_type=_str_field(d, "body_type"),
            duration=_num_field(d, "duration", strict=kind == "api"),
            # 原样透传（list 归一缺省）：形态校验在验收期
            # validate_expect_network_form 逐条报错，解析层不清洗不丢键
            expect_network=d.get("expect_network") or [],
        )


# Assertion 规范键单源表（code-review item b44af2c3e74a）：to_dict 写入侧据此
# 过滤 extra 中的冲突键，from_dict 读入侧据此把同名键归入 extra 之外的规范
# 字段——两处共享同一集合，新增规范字段只改本表，防「往返不对称」复发
# （item 7743535e64de）。
ASSERTION_CANONICAL_KEYS = frozenset(
    {"type", "selector", "label", "expected", "threshold"}
)


@dataclass
class Assertion:
    """单个断言定义。

    Attributes:
        type: 断言类型（对应 assertions.py 中的方法名）
        selector: 目标元素CSS选择器
        label: 人类可读标签（用于报告）
        expected: 期望值（text_match/attribute_match等使用）
        threshold: 阈值（overlap检测的容差等）
        layer: 断言层级（1-4），自动从 type 推导
        extra: 额外参数（如 compare_selector / operator / axis 等）
    """

    type: str
    selector: str = ""
    label: str = ""
    # expected 的「未设置」哨兵是 None 而非空串：空串是 json_path / text_match
    # 等断言的合法期望值（如「detail 为空串」）。曾以 str = "" 兼作哨兵，to_dict
    # 按 `!= ""` 丢键，合法空串期望经 from_dict→to_dict 往返后被丢、运行时按
    # None 比较——合法断言确定性误判失败，且路径缺失时 None==None 误判通过
    # （add-impl-selfcheck-model-probe 验证修复轮 BUG-01）。
    expected: Any = None
    threshold: float = 0.2
    extra: dict = field(default_factory=dict)

    @property
    def layer(self) -> int:
        return ASSERTION_LAYERS.get(self.type, 0)

    def to_dict(self) -> dict:
        # extra 不得覆盖规范键（code-review item 7743535e64de）：旧实现
        # `d.update(self.extra)` 在写入 type/selector/expected 之后执行，extra 里
        # 含同名键会覆盖基础字段；而 from_dict 侧以 known_keys 剔除同名键，往返
        # 不对称。改为 extra 中与规范键冲突的条目一律忽略（规范字段优先）；
        # 规范键集合收敛为下方模块级单源表 ASSERTION_CANONICAL_KEYS
        # （code-review item b44af2c3e74a），写入侧过滤与读入侧剔除同一口径。
        d: dict = {"type": self.type}
        if self.selector:
            d["selector"] = self.selector
        if self.label:
            d["label"] = self.label
        if self.expected is not None:
            d["expected"] = self.expected
        if self.threshold != 0.2:
            d["threshold"] = self.threshold
        for k, v in (self.extra or {}).items():
            if k not in ASSERTION_CANONICAL_KEYS:
                d[k] = v
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Assertion":
        extra = {k: v for k, v in d.items() if k not in ASSERTION_CANONICAL_KEYS}
        return cls(
            type=d["type"],
            # selector/label 字符串归一（code-review item 10fa002b3b8e）：原样
            # 透传（d.get 默认空串）让 dict/数字等非 str 形态（冻结文件被手工
            # 修坏成 {"selector": {"css": "#x"}}）以真值形态穿过 validate 的
            # selector 必填检查，拖到运行期浏览器断言才以笼统异常失败，归因
            # 质量差。复用 _str_field 归一，口径与 TestStep.target 等
            # 步骤字符串字段一致（item 33c887286b3d）：归一后以 str 形态进
            # 必填/词表校验与运行层字段级报错。expected（未设置哨兵是 None、
            # 空串是合法期望）与 threshold（float 消费、形态验收在 no_overlap
            # 专用分支 77ee8f1bc273）语义不同，保持原样直读。
            selector=_str_field(d, "selector"),
            label=_str_field(d, "label"),
            expected=d.get("expected"),
            threshold=d.get("threshold", 0.2),
            extra=extra,
        )


@dataclass
class TestScenario:
    """完整的测试场景。

    Attributes:
        id: 唯一标识（kebab-case）
        description: 人类可读中文描述
        steps: 操作步骤列表
        assertions: 断言列表
        visual_baseline: 视觉对比基线名称（可选，用于截图SSIM对比）
        depends_on: 依赖的场景ID列表（这些场景必须先执行完成）
        external_net_errors_ok: 场景是否允许「外部 API 网络类控制台错误」。
            涉及外部 API（如 timeapi.io / open-meteo）真实请求的场景置 True，
            no_console_error 断言将过滤 net::ERR_ 等网络层错误（视为环境因素），
            其余控制台错误（含签名/认证类）仍严格失败。
        resource_group: 资源组标记（可选，缺省空串=不受限）。并行执行时同组
            场景在飞互斥——组内已有场景在飞时，同组其余场景顺延到下一批
            （evo-add-verify-scenario-resource-mutex：重型场景如交叉构建/
            模拟器/全量 ctest 同批并行会互相挤占资源，2026-10-05 potplayer-base
            高负载下 mp4 缺 moov atom 误判失败根因）。
    """

    id: str
    description: str = ""
    steps: list[TestStep] = field(default_factory=list)
    assertions: list[Assertion] = field(default_factory=list)
    visual_baseline: str = ""
    depends_on: list[str] = field(default_factory=list)
    external_net_errors_ok: bool = False
    # 场景 kind（web/cli/api，缺省 web）。kind 是场景级字段：混合 spec =
    # 场景集混排 + depends_on 跨 kind 编排；单场景内不混排步骤类型。
    kind: str = "web"
    # 场景级视口（admin 修 2026-09-07，fix-mobile-touch-disclosure 验证阻塞根因）。
    # 此前本模型无此字段，场景声明的 {"width":390,"height":844} 被 from_dict
    # 静默丢弃、browser.new_context 硬编码 1280×800 桌面视口——useIsMobile
    # 门控的移动端条件渲染（渐进披露等）在验证中永不出现，断言必然超时的
    # 伪失败被误判为产品缺陷。None = 沿用桌面缺省，存量场景行为不变。
    viewport: Optional[dict] = None
    # 资源组标记（evo-add-verify-scenario-resource-mutex 1.1，沿 viewport 可选
    # 字段扩展先例）：缺省空串=不受限，未标记场景调度行为零变化。版本评估结论：
    # 纯可选字段加法、缺省值语义为「不受限」，新引擎读旧文件（缺键→空串）与
    # 老引擎读新文件（未知键被 from_dict 忽略）双向兼容——不递增
    # SCHEMA_VERSION/CURRENT_CONTRACT_VERSION（递增会让存量冻结场景集在下次
    # 加载时触发无谓迁移），冻结场景集（test_scenarios.json/_scenarios_full.json）
    # 无需同步变更（当前无场景需要标记组，字段缺省即既有行为）。
    resource_group: str = ""

    def validate(self) -> list[str]:
        """验证场景定义的合法性，返回错误列表。

        按场景 kind 校验：web 用 web 词表（navigate 硬要求等存量规则），
        cli/api 用各自词表与必填字段。空列表表示场景定义完全合法。
        词表校验的权威源是本模块 per-kind 常量（KIND_ACTIONS /
        KIND_ASSERTIONS），planner 提示词只做摘要并标注此处为权威源。
        """
        return validate_scenario(self)

    def to_dict(self) -> dict:
        d: dict = {
            "id": self.id,
            "description": self.description,
            "kind": self.kind,
            # frozen-scenario-schema-migration D2：写入端恒定写 schema 版本标记，
            # 读侧按版本路由迁移（无版本=旧 schema 走迁移，当前版本直通）。
            "schema_version": SCHEMA_VERSION,
            # evo-frozen-scenario-contract-versioning：contract_version 与
            # schema_version 两戳一起盖（同 prepare_scenarios_for_write 口径）。
            # 此前本方法漏盖 contract_version，经 to_dict() 序列化的写路径
            # （save_scenarios 等）产出的文件被 frozen_contract_version 读成
            # v1，下次加载不必要触发契约迁移（code-review item 8e30615ecdd4）。
            CONTRACT_VERSION_FIELD: CURRENT_CONTRACT_VERSION,
            "steps": [s.to_dict() for s in self.steps],
            "assertions": [a.to_dict() for a in self.assertions],
        }
        if self.visual_baseline:
            d["visual_baseline"] = self.visual_baseline
        if self.depends_on:
            d["depends_on"] = self.depends_on
        if self.external_net_errors_ok:
            d["external_net_errors_ok"] = True
        if self.viewport:
            d["viewport"] = self.viewport
        if self.resource_group:
            d["resource_group"] = self.resource_group
        return d

    @staticmethod
    def _parse_viewport(raw) -> Optional[dict]:
        """顶层 viewport 字段解析：仅接受 {width:int, height:int} 正值，
        其余形态一律忽略（回退桌面缺省），不制造新的验收失败模式。"""
        if not isinstance(raw, dict):
            return None
        # 精确 int（code-review item 380e0508406d）：bool 是 int 子类，
        # isinstance + int(...) 强转会让 {'width': true, 'height': true}
        # 静默变成 1×1 viewport 而非回退桌面缺省；type(...) is int 拒绝 bool。
        if type(raw.get("width")) is not int or type(raw.get("height")) is not int:
            return None
        w, h = raw["width"], raw["height"]
        if w <= 0 or h <= 0 or w > 3840 or h > 2160:
            return None
        return {"width": w, "height": h}

    @classmethod
    def from_dict(cls, d: dict) -> "TestScenario":
        # 损坏 steps 归一（code-review item 1bc2dac98c6e）：steps 存在但非列表
        # （dict/str/None）时，推导式对 dict 键/str 字符迭代会让 TestStep.from_dict
        # 直接抛 TypeError，被外层包成不含场景 id 的笼统「解析失败」，与契约
        # 迁移 docstring「由读端以字段级差异报 corrupt」的承诺漂移。置空交
        # 词表校验报字段级错误（web 缺 navigate / cli/api steps 不得为空），
        # 错误带场景 id 定位。
        steps = d.get("steps", [])
        if not isinstance(steps, list):
            steps = []
        # 损坏 assertions 归一（code-review item 26e726d6b099）：口径对齐上方
        # steps——非列表形态（null/dict/标量）原样迭代会让 None 抛 TypeError、
        # dict 迭代出键后喂给 Assertion.from_dict 抛错，均被外层包成笼统
        # 「[i]解析失败」，与 steps/depends_on 的显式归一漂移。置空交词表
        # 校验断言循环逐条走字段级报错路径，错误带场景 id 定位。
        assertions = d.get("assertions", [])
        if not isinstance(assertions, list):
            assertions = []
        # 顶层字符串字段归一（code-review item e3d586852810）：description/
        # visual_baseline 直取原值且 validate_scenario 及 per-kind 校验均不查
        # 其类型，冻结文件被手工修坏成 dict/数值等非字符串形态可穿透验收：
        # description 以 dict/数值原样进 report 正文（cli/web/api runner 与
        # engine 直接回填），visual_baseline 以 repr 串参与基线文件命名污染
        # 取证路径。口径沿 _parse_resource_group 的顶层可选字符串字段严格
        # 读法：非 str（含显式 null，原 d.get(…, "") 会透传 None）一律归一
        # 空串=字段未提供，不制造新验收失败模式；不采用 str(raw) 强转——
        # repr 串仍会进 report/基线命名，所述危害不消除。
        description = d.get("description")
        if not isinstance(description, str):
            description = ""
        visual_baseline = d.get("visual_baseline")
        if not isinstance(visual_baseline, str):
            visual_baseline = ""
        # kind 先取（TestStep.from_dict 须透传驱动 timeout/duration 的 strict
        # 判定，code-review item 32fd915a6dc9）；非 str 手坏档落 timeout
        # strict 侧、duration 缺省侧，坏档 kind 形态仍被验收层 kind 守卫拦截。
        kind = d.get("kind", "web")
        return cls(
            id=d["id"],
            description=description,
            steps=[TestStep.from_dict(s, kind=kind) for s in steps],
            assertions=[Assertion.from_dict(a) for a in assertions],
            visual_baseline=visual_baseline,
            # 显式 null 归一空列表（与 env/headers 的 or {} 同款，code-review
            # item 301443cb108c）：None 会存活到 engine 编排期迭代才 TypeError。
            depends_on=d.get("depends_on") or [],
            # 严格 bool 归一（口径对齐 _parse_viewport / depends_on 归一）：
            # 真值字符串（"false"/"0" 等非空串）按 d.get 原样放行会意外启用
            # 外部网络错误豁免、漏报真实故障，故仅接受布尔 True
            external_net_errors_ok=(
                d.get("external_net_errors_ok") is True
            ),
            kind=kind,
            viewport=cls._parse_viewport(d.get("viewport")),
            resource_group=cls._parse_resource_group(d.get("resource_group")),
        )

    @staticmethod
    def _parse_resource_group(raw) -> str:
        """顶层 resource_group 字段解析（沿 _parse_viewport 严格口径）：
        仅接受字符串形态，非 str（dict/bool/数字/null）一律归一空串=不受限，
        不制造新验收失败模式——错误形态的组名按「未标记」放行而非打回。"""
        if not isinstance(raw, str):
            return ""
        return raw.strip()


# ── per-kind 场景验收校验 ─────────────────────────────────────────
# 各 Runner 的 validate 委托本函数（WebRunner/CliRunner/ApiRunner 一致入口，
# 词表权威源唯一）。验收错误消息带「支持: …」词表速查（spec
# multi-kind-planning-guidance 打回路径：plan 侧无需查询源码即可修正）。


def _supported_actions(kind: str) -> str:
    return ", ".join(sorted(KIND_ACTIONS.get(kind, set())))


def _supported_assertions(kind: str) -> str:
    return ", ".join(sorted(KIND_ASSERTIONS.get(kind, set())))


def _validate_web(scenario: TestScenario) -> list[str]:
    """web 词表校验（存量规则，navigate 硬要求 + target/selector 必填）。"""
    errors: list[str] = []

    for i, step in enumerate(scenario.steps):
        # action 非 str 守卫（code-review item c5e8a8168a26）：from_dict 对
        # action 原样直读，dict/list 等不可哈希形态（冻结文件被手工修坏）对
        # 词表 set 求成员先抛 TypeError，穿出 validate() 被外层包成不含字段
        # 定位的笼统「解析失败」，拿不到「未知操作」字段级定位——口径同
        # kind 守卫（c74c42575c7c，消息保留原值）。非 str 一律报同款「未知
        # 操作」并 continue：下方 ACTIONS_REQUIRING_TARGET /
        # INTERACTIVE_WEB_ACTIONS 分支同样对 set 求成员，不跳过会二次抛
        # TypeError；可哈希的非 str 形态（数字等）也在此收口，不再落入
        # 下方词表检查重复报错。
        if not isinstance(step.action, str):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: 未知操作 '{step.action}'，"
                f"支持: {_supported_actions('web')}"
            )
            continue
        if step.action not in WEB_ACTIONS:
            errors.append(
                f"场景'{scenario.id}'步骤{i}: 未知操作 '{step.action}'，"
                f"支持: {_supported_actions('web')}"
            )
        if step.action in ACTIONS_REQUIRING_TARGET and not step.target:
            errors.append(f"场景'{scenario.id}'步骤{i}: 操作 '{step.action}' 需要 target 选择器")
        # wait 无 target 毫秒值形态/量级预检（code-review item b3113c78efad）：
        # 运行层 browser.py 对无 target wait 的 value 设 float 可转 + 非负有限
        # + MAX_WAIT_MS 上限三道拦截（invalid_wait_value 结构化失败），坏档
        # （毫秒/秒混写 "6000000"、"1e9"、非数值）此前过验收白烧一轮验证后才
        # 在运行期失败——与 command/env/headers/url/threshold 确立的「坏档
        # 验收期前移」同口径。判据逐字对齐运行层：value 缺省/空串经运行层
        # falsy 归一为默认 1000 毫秒（合法缺省，不打回）；下界取闭区间——
        # 运行层仅拦负值，0 毫秒是合法 no-op，收成开区间会新造「验收拒、
        # 运行层可跑」误杀通道（即 eed5af449735 要消除的类）；上限 MAX_WAIT_MS
        # 与 browser 单源共用。带 target 的 wait 走元素等待分支、value 不是
        # 毫秒数，不纳入检查。
        if step.action == "wait" and not step.target:
            if step.value is None or step.value == "":
                pass  # 运行层 falsy 默认 1000 毫秒，合法缺省
            else:
                try:
                    wait_ms = float(str(step.value))
                except (TypeError, ValueError):
                    wait_ms = None
                if wait_ms is None or not math.isfinite(wait_ms):
                    errors.append(
                        f"场景'{scenario.id}'步骤{i}: wait 值非法"
                        f"（应为有限毫秒数）: {step.value!r}"
                    )
                elif wait_ms < 0 or wait_ms > MAX_WAIT_MS:
                    errors.append(
                        f"场景'{scenario.id}'步骤{i}: wait 值非法"
                        f"（毫秒数须为 0~{MAX_WAIT_MS:g}）: {step.value!r}"
                    )
        # dialog 模式词验收期预检（code-review item d61f7bf36126）：运行层
        # browser.py 对 action=dialog 的 value 与 click 步骤 dialog 字段均有
        # invalid_dialog_mode 结构化失败，坏模式词（拼错/中文文案）此前可过
        # 验收、白烧一轮验证后才在运行期单步骤失败——与 command/env/headers/
        # url/threshold/wait 确立的「坏档验收期前移」同口径。判据逐字对齐
        # 运行层：dialog 的 value 仅以 is None 判缺省 accept，验收层空串 ⇔
        # to_dict 真值过滤丢键 ⇔ 运行层 None 缺省，故空串放行；非空须 lower
        # 后落在词表（运行层 .lower() 比对，大写形态合法）；click 的 dialog
        # 字段 falsy 跳过，且仅 click 步骤消费该字段——其余动作静默忽略，
        # 一并拦截会新造「验收拒、运行层可跑」的误杀通道。
        if (
            step.action == "dialog"
            and step.value
            and step.value.lower() not in ("accept", "dismiss")
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: dialog 模式无效: {step.value!r}"
                f"（支持: accept, dismiss）"
            )
        if (
            step.action == "click"
            and step.dialog
            and step.dialog.lower() not in ("accept", "dismiss")
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: click dialog 模式无效: "
                f"{step.dialog!r}（支持: accept, dismiss）"
            )
        # expect_network 验收（add-mechanical-scenario-refetch-assertion 2.1）：
        # 仅交互步骤可携带（design D3 显式集合），形态逐条校验（url_pattern
        # 非空 / re: 正则可编译 / min_count 正整数）；min_count > 3 落 WARNING
        # 不拒绝（经本模块 logger 落验证日志，验收错误通道只承载拦截项）。
        if not step.expect_network:
            continue
        if step.action not in INTERACTIVE_WEB_ACTIONS:
            errors.append(
                f"场景'{scenario.id}'步骤{i}: 非交互操作 '{step.action}' 不支持 "
                f"expect_network（仅交互步骤可携带: "
                f"{', '.join(sorted(INTERACTIVE_WEB_ACTIONS))}）"
            )
            continue
        entry_errors, entry_warnings = validate_expect_network_form(step.expect_network)
        # 冒号分隔对齐同循环其余「步骤{i}: xxx」前缀（code-review item
        # fd044cd6edb6）：同通道两种前缀格式并存，admin 依差异清单修冻结
        # 文件时易漏看。
        errors.extend(
            f"场景'{scenario.id}'步骤{i}: expect_network {msg}" for msg in entry_errors
        )
        for msg in entry_warnings:
            logger.warning(
                "场景'%s'步骤%d expect_network 验收 WARNING: %s", scenario.id, i, msg
            )

    for i, a in enumerate(scenario.assertions):
        # type 非 str 守卫（code-review item c5e8a8168a26）：dict/list 等不可
        # 哈希形态对 set 求成员先抛 TypeError，被外层包成不含字段定位的笼统
        # 「解析失败」——口径同上方 action 守卫与 kind 守卫（c74c42575c7c），
        # 非 str 一并报「未知类型」，沿用既有 continue 跳过后续必填字段校验
        # （b6c4516d120e，后续 ASSERTION_REQUIRED_FIELDS.get 对不可哈希键同样
        # 抛 TypeError）。
        if not isinstance(a.type, str) or a.type not in WEB_ASSERTIONS:
            errors.append(
                f"场景'{scenario.id}'断言{i}: 未知类型 '{a.type}'，"
                f"支持: {_supported_assertions('web')}"
            )
            # 未知类型跳过后续必填字段校验（code-review item b6c4516d120e）：
            # 口径与 _validate_typed 一致，不混入跨 kind 的必填提示误导修文件
            continue
        if a.type in ASSERTIONS_REQUIRING_SELECTOR and not a.selector:
            errors.append(f"场景'{scenario.id}'断言{i}: 类型 '{a.type}' 需要 selector")
        # web 断言必填字段与 cli/api 同源：查 ASSERTION_REQUIRED_FIELDS 单源表
        # （dom_structure 的 parent/child 必填，code-review item b7b59e47a089）。
        specs = ASSERTION_REQUIRED_FIELDS.get(a.type, ())
        _append_required_field_errors(
            errors,
            scenario.id,
            f"断言{i}: {a.type} 需要",
            specs,
            lambda key, a=a: _assert_lookup_value(a, key),
        )
        # text_contains 必填内容验收（code-review item ea8d6a657ca4）：text/
        # expected 二选一（运行层 `a.get("text") or a.get("expected", "")` 任一
        # 非空即合法，双缺才命中「缺少 text/expected 字段」确定性失败），与
        # 单源表「逐字段 AND 必填」条目语义不匹配，故不入 ASSERTION_REQUIRED_
        # FIELDS（登记任一字段都会误打回仅带另一字段的存量场景），按 no_overlap
        # threshold 先例在此加类型专用分支；判据逐字对齐运行层缺参守卫的
        # truthiness（text 与 expected 双空串/双缺失同款打回）。
        if a.type == "text_contains" and not (a.extra.get("text") or a.expected):
            errors.append(
                f"场景'{scenario.id}'断言{i}: 类型 'text_contains' 需要 text"
                " 或 expected 至少一项（二选一）"
            )
        # no_overlap threshold 形态验收（code-review item 77ee8f1bc273）：
        # from_dict 对 threshold 原样透传（d.get("threshold", 0.2)），词表
        # 校验零形态检查，坏档（"20%"、null、对象等）过验收白烧一轮验证后，
        # 才在运行期 _assert_no_overlap 以「非法 threshold」结构化失败——
        # 与 command/env/headers/url 形态拦截（071b40c06e33 / ed59b43fbd40 /
        # cf81feeaec37）确立的「坏档验收期前移」对齐。判据逐字同运行层
        # assertions.py（float() 可转 + (0,1) 开区间，数值串 "0.5" 运行期
        # 合法消费故不收紧）；threshold 仅 no_overlap 消费，其余断言类型无
        # 运行期失败面，不扩大拦截范围（消费面对齐先例 ed59b43fbd40）。
        if a.type == "no_overlap":
            try:
                t = float(a.threshold)
            except (TypeError, ValueError, OverflowError):
                t = None
            if t is None or not 0 < t < 1:
                errors.append(
                    f"场景'{scenario.id}'断言{i}: 类型 'no_overlap' 的 threshold "
                    f"须为 (0,1) 开区间内数值，收到 {a.threshold!r}"
                )
        # element_count count/expected 形态验收（code-review item 2a9c08d81271）：
        # from_dict 对 count（非规范键落 extra，透传不丢键）与 expected 原样
        # 透传、词表校验零形态检查，坏档（count: "two" / 2.5 / true）过验收
        # 白烧一整轮验证后，才在运行期 _assert_element_count 以「非法 count」
        # 结构化失败——与同处 no_overlap threshold（77ee8f1bc273）确立的
        # 「坏档验收期前移」同型缺口，且 element_count 是使用面最大的 web
        # 断言。判据逐字对齐运行层 _int_or_none：bool 显式排除（int 子类否则
        # 被静默折算成 1）、int() 可转（含 OverflowError：int(float('inf'))）、
        # 非整数值 float（2.5）拒绝不予截断放行（整数值 float 300.0 合法）；
        # import 方向是 assertions → scenarios（断言层读词表单源），运行层
        # _int_or_none 无法反向复用，故比照 77ee8f1bc273 / 393e9d4cbfc3 先例
        # 内联逐字镜像。字段消费口径同运行层：count 声明即独占（"count" in a
        # 优先、不回读 expected），expected 仅在 count 缺席时消费，双缺省合法
        # （运行层缺省 1；expected=None ⇔ to_dict 丢键 ⇔ 缺省，故 None 放行）
        # 不拦；count/expected 均仅 element_count 消费，不扩大拦截范围（消费
        # 面对齐先例 ed59b43fbd40）。
        if a.type == "element_count":
            count_declared = "count" in (a.extra or {})
            raw = a.extra.get("count") if count_declared else a.expected
            if count_declared or raw is not None:
                if isinstance(raw, bool):
                    coerced = None
                else:
                    try:
                        coerced = int(raw)
                    except (TypeError, ValueError, OverflowError):
                        coerced = None
                    else:
                        if isinstance(raw, float) and coerced != raw:
                            coerced = None
                if coerced is None:
                    field_name = "count" if count_declared else "expected"
                    errors.append(
                        f"场景'{scenario.id}'断言{i}: 类型 'element_count' 的 "
                        f"{field_name} 须为数值（可 int 化，非整数值浮点拒绝），"
                        f"收到 {raw!r}"
                    )

    # navigate URL 验收（2026-08-28：相对路径导致浏览器白屏、整轮断言全灭）
    nav_steps = [s for s in scenario.steps if s.action == "navigate"]
    if not nav_steps:
        errors.append(
            f"场景'{scenario.id}'缺少 navigate 步骤" f"（web 场景必须以绝对 URL 打开被测页面）"
        )
    for i, step in enumerate(scenario.steps):
        if step.action == "navigate" and not re.match(
            _ABSOLUTE_URL_RE, (step.value or "").strip()
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: navigate URL 必须为绝对地址"
                f"（http://或https://开头，含主机与端口），收到 '{step.value}'"
                f"——相对路径会被验收拒绝并退回 plan 阶段"
            )
    return errors


def _ms_unit_hint(value: float) -> str:
    """超上限毫秒误写嫌疑提示（scenario-timeout-unit-contract 2.1）。

    超上限且值恰为 1000 整数倍时附加换算嫌疑线索——11-08 m0-a2a
    （180000.0/1800000.0）与 11-10 m3-audio（60000.0~1800000.0）两次整批
    退回的被拒值全为毫秒形态，原报错只回显数值与上限、无单位提示，两轮
    重排均靠规划器自行诊断出根因。非阻断建议：「恰好可被 1000 整除的秒
    值」（如 2000 秒）会被误提示，概率低且不改变拦截结果（design.md
    Risks）。消费方为退回重排回路的验收层报错；运行层镜像拦截
    （cli_runner/api_runner）文案保持现状。
    """
    if value % 1000 == 0:
        return "（疑似毫秒，建议除以 1000 后重写为秒）"
    return ""


def _validate_typed(scenario: TestScenario, kind: str) -> list[str]:
    """cli/api 共用的 typed 词表校验（code-review item 2d3c0e0c4387：
    原 _validate_cli/_validate_api 逐行副本合并为按 kind 参数化的单一实现）。

    步骤循环：未知操作报错（附 kind 词表速查），已知操作查单源表
    ACTION_REQUIRED_FIELDS 的 (kind, action) 键补必填字段错误；断言循环
    同构，查 ASSERTION_REQUIRED_FIELDS。
    """
    errors: list[str] = []

    # 空 steps 词表拦截（code-review item fac3eaecdde6 / 890e16b33275）：web
    # 场景有 navigate 硬要求兜住空步骤，cli/api 无对应约束——steps=[] 且
    # assertions=[] 的场景会经 determine_scenario_status([], []) 空转判
    # pass，零证据计入整轮裁决。验收期打回，不留运行期假通过通道。
    if not scenario.steps:
        errors.append(
            f"场景'{scenario.id}'steps 不得为空（{kind} 场景至少需要一个步骤）"
        )

    for i, step in enumerate(scenario.steps):
        # action 非 str 守卫（code-review item c5e8a8168a26）：dict/list 等
        # 不可哈希形态（冻结文件被手工修坏）对 set 求成员先抛 TypeError，
        # 穿出 validate() 被外层包成不含字段定位的笼统「解析失败」——口径
        # 同 kind 守卫（c74c42575c7c，消息保留原值），非 str 一并报「未知
        # 操作」，沿用既有 continue 跳过后续必填字段校验。
        if (
            not isinstance(step.action, str)
            or step.action not in KIND_ACTIONS.get(kind, set())
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: 未知操作 '{step.action}'，"
                f"支持: {_supported_actions(kind)}"
            )
            continue
        specs = ACTION_REQUIRED_FIELDS.get((kind, step.action), ())
        _append_required_field_errors(
            errors, scenario.id, f"步骤{i}", specs, lambda key, s=step: _step_lookup_value(s, key)
        )
        # expect_network 消费面验收（code-review item 66e03b6e5ff9）：该字段
        # 的执行唯一消费点是 web 交互步骤窗口（browser.py），cli/api runner
        # 零引用——验收放行则 planner 幻觉写入在运行期无声蒸发，预期断言从未
        # 执行而场景照常判通过。本能力设计明文不给「断言未执行 = 通过」留假
        # 通过通道（knowledge scenario-network-assertion），口径对齐
        # _validate_web 非交互步骤拒绝分支。与同函数 duration 消费面守卫
        # （13a357379929，幻觉字段运行层不消费则不打回以免白耗重排）取向
        # 差异：duration 是惰性配置、无验证语义可损；expect_network 是断言
        # 语义、静默丢弃即确认面收窄。scenario_semantics 成对比较为该形状
        # 定义的三分类是修订配对的容错机制、非有效性契约；契约面（planner
        # 契约段与 knowledge 页）均只登记 web 交互步骤可携带。
        if step.expect_network:
            errors.append(
                f"场景'{scenario.id}'步骤{i}: 非 web 操作 '{step.action}' 不支持 "
                f"expect_network（该字段仅 web 交互步骤可携带）"
            )
        # cli run command 形态验收（code-review item 071b40c06e33）：必填检查
        # 仅判空（_field_missing 的 not value），dict/数字等真值非法形态可通过
        # 验收，运行期 cli_runner 以 use_shell = not isinstance(cmd, list) 把
        # 非 list 一律当 shell 字符串消费才失败，场景定义错误拖到运行期、归因
        # 质量差。缺失/空值已由必填检查报告，此处仅拦形态非法（help 惯例：
        # 字符串=经 shell 执行；列表=argv 直接执行）。
        if (
            kind == "cli"
            and step.action == "run"
            and step.command
            and not isinstance(step.command, (str, list))
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: command 须为字符串（经 shell 执行）"
                f"或列表（argv 直接执行），收到 {type(step.command).__name__}"
            )
        # command 列表条目形态验收（code-review item 003087e7f107）：上方顶层
        # 形态检查只拦「真值且非 str/list」，list 内部条目不查类型——
        # `["python3", 3, null]` 这类坏档可通过验收，运行期 subprocess 的 argv
        # 要求 str/bytes，非 str 条目拖到 spawn 时才抛 TypeError，以单步骤失败
        # 收场，与同函数 env/headers/url 形态拦截（ed59b43fbd40 / cf81feeaec37）
        # 确立的「坏档验收期前移」同口径。静态扫描器对 list command 逐项拼接
        # 扫描（scenario_static_check），list 形态属受支持的合法输入，条目类型
        # 属可验收面。逐条校验并附条目下标（口径同 depends_on 条目守卫
        # 10bc32b28d05）。
        if kind == "cli" and step.action == "run" and isinstance(step.command, list):
            for j, arg in enumerate(step.command):
                if not isinstance(arg, str):
                    errors.append(
                        f"场景'{scenario.id}'步骤{i}: command 列表条目{j}须为"
                        f"字符串（argv），收到 {type(arg).__name__}"
                    )
        # env/headers 形态验收（code-review item ed59b43fbd40）：from_dict 对
        # env/headers 仅做 or {} 判空归一、真值非 dict 形态原样存活，而运行层
        # 均已按「非 dict 即本步骤结构化失败」消费（cli_runner env 分支
        # 345415c58ac8 / api_runner headers 分支）——坏档先过验收、白烧一轮
        # 验证才在单个步骤失败，与 command 形态拦截（071b40c06e33）同根因，
        # 验收期前移同口径。缺失/空值已被 or {} 归一为合法缺省，仅拦真值非
        # dict 形态；消费面对齐：env 仅 cli run 消费、headers 仅 api
        # http_request 消费，其余 kind/action 无运行期失败面，不扩大拦截范围。
        if (
            kind == "cli"
            and step.action == "run"
            and step.env
            and not isinstance(step.env, dict)
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: env 须为 object（键值表），"
                f"收到 {type(step.env).__name__}"
            )
        if (
            kind == "api"
            and step.action == "http_request"
            and step.headers
            and not isinstance(step.headers, dict)
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: headers 须为 object（键值映射），"
                f"收到 {type(step.headers).__name__}"
            )
        # api 步骤 url 绝对地址验收（code-review item cf81feeaec37）：对齐
        # web navigate 同款 ^https?:// 校验——rewrite_origin 对无 scheme/netloc
        # 的 URL 原样透传，相对 URL 会拖到运行期 httpx 请求时才失败。缺失
        # 已由必填检查报告，此处仅拦形态非法。
        if (
            kind == "api"
            and step.action in ("http_request", "sse_connect")
            and step.url
            and not re.match(_ABSOLUTE_URL_RE, step.url.strip())
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: url 必须为绝对地址"
                f"（http://或https://开头，含主机与端口），收到 '{step.url}'"
                f"——相对路径会被验收拒绝并退回 plan 阶段"
            )
        # 消费面守卫（口径对齐下方 duration 分支）：timeout 运行期仅 cli run / api http_request 消费，其余 kind/action 携带无运行期效果，不扩大拦截
        timeout_consumed = (kind, step.action) in (("cli", "run"), ("api", "http_request"))
        # 非正 timeout 词表拦截（code-review item bf2ffeded38c 拦负值；item
        # 6cc59ec66a46 补显式 0）：负值能过 from_dict 的 float() 归一，显式 0
        # 还恰好穿过本链真值判定与下两支 elif（非有限值/量级），放行到运行层
        # 才被 cli_runner 的 timeout<=0 判 error，白耗一次场景派发，在校验层
        # 提前拦下（口径对齐运行层 <= 0）
        if timeout_consumed and step.timeout is not None and step.timeout <= 0:
            errors.append(
                f"场景'{scenario.id}'步骤{i}: timeout 须为正数（秒），收到 {step.timeout}"
            )
        # 非有限值同款拦截（code-review item bc3618ffb8f5）：_num_field 的
        # float() 归一放行 "inf"/"nan"/"1e999"，负值拦截覆盖不到；cli_runner
        # 运行层有 math.isfinite 兜底，api 的 sse_connect duration=inf 时收集
        # 窗口 deadline 落在无穷远、事件不触顶即无限等待，单场景挂起整轮验证。
        # 口径对齐运行层（timeout 须为有限数字（秒）），负值已由上方分支报告，
        # elif 只补 inf/nan 剩余形态，不重复报错。
        elif (
            timeout_consumed
            and step.timeout is not None
            and not math.isfinite(step.timeout)
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: timeout 须为有限数字（秒），收到 {step.timeout}"
            )
        # 有限大值量级拦截（code-review item 9fdde9c28d89）：负值/非有限值
        # 拦截覆盖不到毫秒语义误写（"600000"≈7 天），运行层 wait_for 会如实
        # 等待、单场景占住并行槽挂起整轮验证。口径对齐上方 timeout 分支：
        # elif 只补超过 MAX_STEP_TIMEOUT 的有限大值，不重复报错。None 守卫
        # 必须保留：timeout 缺省（None）时前两支均不命中，无守卫会在
        # `None > float` 上抛 TypeError（回归 2026-10-07，8 例全量失败根因）
        elif (
            timeout_consumed
            and step.timeout is not None
            and step.timeout > MAX_STEP_TIMEOUT
        ):
            errors.append(
                f"场景'{scenario.id}'步骤{i}: timeout 超过上限"
                f" {MAX_STEP_TIMEOUT:g} 秒（{MAX_STEP_TIMEOUT / 60:g} 分钟），收到 {step.timeout}"
                + _ms_unit_hint(step.timeout)
            )
        # sse_connect duration 三段拦截（code-review item c0d449652c16 负值 /
        # bc3618ffb8f5 非有限 / ee8105751ecb 量级）——消费面守卫（code-review
        # item 13a357379929）：duration 的运行期唯一消费点是 api 的 sse_connect
        # （api_runner._execute_sse_connect），cli run 与 api http_request 步骤
        # 携带该字段运行层零效果。按同函数 env/headers 形态检查确立的消费面
        # 对齐原则（ed59b43fbd40：其余 kind/action 无运行期失败面，不扩大拦截
        # 范围）仅对 api sse_connect 步骤执行三段拦截，避免 planner 幻觉出带
        # duration 的 cli run 步骤时被一个运行期根本不消费的字段打回、白耗一
        # 轮重排。
        if kind == "api" and step.action == "sse_connect":
            # 零/负值拦截：零窗口 deadline 落在当下（负窗口落过去）、首行即
            # break，场景以 0 事件失败收场，报错只剩事件数下限不满足，judge
            # 归因不到「窗口秒数为零/负」的配置根因。口径对齐上方 timeout
            # 分支与运行层（api_runner / cli_runner 同款 <= 0 拦截），复用其
            # 「须为正数」文案（code-review item 9fa28eedf4ec；此前
            # 0d416560c9a9 视 0 为合法配置的决定锚定运行层旧 < 0 口径，已随
            # 运行层同步收紧一并推翻）
            if step.duration is not None and step.duration <= 0:
                errors.append(
                    f"场景'{scenario.id}'步骤{i}: duration 须为正数（秒），收到 {step.duration}"
                )
            # 非有限值同款拦截（口径同上方 timeout 分支，code-review item
            # bc3618ffb8f5）：duration=inf 的收集窗口 deadline 落在无穷远是
            # 本条拦截的主通道
            elif step.duration is not None and not math.isfinite(step.duration):
                errors.append(
                    f"场景'{scenario.id}'步骤{i}: duration 须为有限数字（秒），收到 {step.duration}"
                )
            # 有限大值量级拦截（code-review item ee8105751ecb）：负值/非有限
            # 值拦截覆盖不到毫秒语义误写（"600000"≈7 天），运行层 sse_connect
            # 的收集窗口 deadline 与 httpx read 超时均由 duration 派生，会如实
            # 等待整个窗口、单场景占住并行槽挂起整轮验证，与 timeout 防线后果
            # 相同。口径对齐上方 timeout 分支：elif 只补超过 MAX_STEP_TIMEOUT
            # 的有限大值，复用同一常量防口径漂移，不重复报错。
            elif step.duration is not None and step.duration > MAX_STEP_TIMEOUT:
                errors.append(
                    f"场景'{scenario.id}'步骤{i}: duration 超过上限"
                    f" {MAX_STEP_TIMEOUT:g} 秒（{MAX_STEP_TIMEOUT / 60:g} 分钟），收到 {step.duration}"
                    + _ms_unit_hint(step.duration)
                )

    for i, a in enumerate(scenario.assertions):
        # type 非 str 守卫（code-review item c5e8a8168a26）：dict/list 等不可
        # 哈希形态对 set 求成员先抛 TypeError，被外层包成不含字段定位的笼统
        # 「解析失败」——口径同上方 action 守卫与 kind 守卫（c74c42575c7c），
        # 非 str 一并报「未知类型」，沿用既有 continue 跳过后续必填字段校验。
        if (
            not isinstance(a.type, str)
            or a.type not in KIND_ASSERTIONS.get(kind, set())
        ):
            errors.append(
                f"场景'{scenario.id}'断言{i}: 未知类型 '{a.type}'，"
                f"支持: {_supported_assertions(kind)}"
            )
            continue
        specs = ASSERTION_REQUIRED_FIELDS.get(a.type, ())
        _append_required_field_errors(
            errors,
            scenario.id,
            f"断言{i}: {a.type} 需要",
            specs,
            lambda key, a=a: _assert_lookup_value(a, key),
        )
        # sse_event_count min 形态验收（code-review item 393e9d4cbfc3）：单源表
        # 对 extra.min 仅登记必填存在性（include_zero 只拦缺失/空串），min=0 /
        # -1 / "abc" / true 均能过验收，白烧一轮场景执行后才在运行期
        # _assert_sse_event_count 被 fail-closed 拦截（min<=0 恒真假绿已按配置
        # 错误显式拒绝，820f6cc34f42）——与 no_overlap threshold 同型缺口（该处
        # 运行期同样有定向 error，仍被前移）。判据逐字对齐运行层 invalid_min
        # 口径：bool 显式排除（int 子类否则被静默折算成 1）、int() 可转、>0；
        # 数值串 "2" 运行期合法消费故不收紧。min 仅 sse_event_count 消费，其余
        # 断言类型无此运行期失败面，不扩大拦截范围（消费面对齐先例
        # ed59b43fbd40）。缺失/空串已由上方必填检查报告，此处不重复报错。
        if a.type == "sse_event_count":
            raw_min = a.extra.get("min")
            if raw_min not in ("", None):
                if isinstance(raw_min, bool):
                    minimum = None
                else:
                    try:
                        minimum = int(raw_min)
                    # inf 的 int() 抛 OverflowError，不在运行层
                    # except (TypeError, ValueError) 覆盖内（被包成笼统执行
                    # 异常）——验收期按「不可 int 转换」同款拦截，判据不放宽
                    except (TypeError, ValueError, OverflowError):
                        minimum = None
                if minimum is None or minimum <= 0:
                    errors.append(
                        f"场景'{scenario.id}'断言{i}: 类型 'sse_event_count' 的 min "
                        f"须为正整数（事件数下限），收到 {raw_min!r}"
                    )
        # status_code / latency_under expected 形态验收（code-review item
        # 854b4d90016e）：单源表对两者 expected 仅登记 include_zero 存在性，
        # "abc"/200.0/true 等不可整型形态均能过验收，白烧一整轮验证后才在
        # 运行期 _assert_status_code 的 invalid_expected / _assert_latency_under
        # 的 limit=None 分支以确定性配置失败收场——与同函数 no_overlap
        # threshold、element_count、sse_event_count 已确立的「坏档验收期
        # 前移」同口径（运行期均有定向 error）。判据逐字镜像运行层，缺失/
        # 空串已由上方必填检查报告，此处不重复报错。
        elif a.type == "status_code":
            raw = a.expected
            if raw not in ("", None):
                # _numeric 同款归一（int(str().strip())）：200.0 float 经
                # str 转 "200.0" 归一失败原值保留，与运行层 invalid_expected
                # 同判非法（bool 经 str 转 "True" 同样归一失败）
                try:
                    norm = int(str(raw).strip())
                except (TypeError, ValueError):
                    norm = raw
                if not isinstance(norm, int) or isinstance(norm, bool):
                    errors.append(
                        f"场景'{scenario.id}'断言{i}: 类型 'status_code' 的 expected "
                        f"须为整型状态码（不支持通配形态），收到 {raw!r}"
                    )
        elif a.type == "latency_under":
            raw = a.expected
            if raw not in ("", None):
                # bool 显式排除（int 子类否则被静默折算成 1 毫秒上限，口径
                # 同 sse_event_count 的 min）；数字串运行层经 int() 合法消费
                # 故不收紧；非整数值 float 的 int() 截断会静默放宽上限，
                # 与运行层同款拒绝（整数值 float 放行）；<=0 上限对非负
                # latency_ms 恒假，与运行层 non_positive_limit 同款拦截。
                if isinstance(raw, bool):
                    problem = "非数字（毫秒），无法与延迟上限对比"
                else:
                    try:
                        limit = int(raw)
                    # inf 的 int() 抛 OverflowError（expected 经 JSON 1e999/
                    # Infinity 解析为浮点无穷），漏收会穿出 validate_scenario
                    # 使整场景降级为无字段定位的「解析失败」；口径与上方
                    # element_count / sse_event_count 兄弟分支逐字对齐
                    # （code-review item e444adf66fd5）
                    except (TypeError, ValueError, OverflowError):
                        problem = "非数字（毫秒），无法与延迟上限对比"
                    else:
                        if isinstance(raw, float) and limit != raw:
                            problem = ("须为整数毫秒（延迟上限），"
                                       "非整数值浮点会被 int() 截断放宽上限")
                        elif limit <= 0:
                            problem = "须为正整数毫秒（延迟上限）"
                        else:
                            problem = None
                if problem:
                    errors.append(
                        f"场景'{scenario.id}'断言{i}: 类型 'latency_under' 的 expected "
                        f"{problem}，收到 {raw!r}"
                    )
    return errors


def _validate_cli(scenario: TestScenario) -> list[str]:
    """cli 词表校验：仅 run 步骤 + CLI 断言必填字段。

    run 步骤必填 command（字符串=shell/列表=argv）；cwd 相对验证树根、
    env 值支持 {env:VAR} 插值、stdin/timeout/as 可选。断言必填字段见
    spec multi-kind-scenario-model「CLI 词表与执行语义」；必填字段规则
    单源表 ASSERTION_REQUIRED_FIELDS / ACTION_REQUIRED_FIELDS（1.2 改读
    单源，行为零变化）。
    """
    return _validate_typed(scenario, "cli")


def _validate_api(scenario: TestScenario) -> list[str]:
    """api 词表校验：http_request/sse_connect 步骤 + API 断言必填字段。

    http_request 必填 method/url（绝对 URL，origin 由框架改写）；断言必填
    字段见 spec multi-kind-scenario-model「API 词表与响应捕获」。必填字段
    规则单源表 ASSERTION_REQUIRED_FIELDS / ACTION_REQUIRED_FIELDS
    （1.2 改读单源，行为零变化）。
    """
    return _validate_typed(scenario, "api")


def validate_scenario(scenario: TestScenario) -> list[str]:
    """按场景 kind 分派 per-kind 词表校验（Runner.validate 与
    TestScenario.validate 的公共入口，词表权威源唯一）。"""
    errors: list[str] = []
    # 场景 id 非字符串形态守卫（code-review item 1e73e60d5260）：from_dict 对
    # id 原样透传（d["id"] 无 str 归一），冻结文件被手工修坏成 dict/数字等
    # 真值非法形态时，id.strip() 抛 AttributeError，被 _parse_and_validate_
    # scenario_dicts 包成不含字段定位的笼统「解析失败」，与 kind 的非 str
    # 守卫（c74c42575c7c）口径漂移。非 str 一律字段级报错后立即返回（id 已坏
    # 时下游错误消息无法用其定位），字符串路径不变；None 同样走本分支（与
    # engine 验收门「场景 id 必须为字符串」同口径）。
    if not isinstance(scenario.id, str):
        errors.append(f"场景ID必须为字符串，收到 {type(scenario.id).__name__}")
        return errors
    if not scenario.id.strip():
        errors.append("场景ID不能为空")
    # depends_on 列表类型验收（code-review item 301443cb108c）：非列表形态
    # （str/dict）会被逐字符/逐键迭代，原样放行要拖到 engine 编排期才暴露。
    # None 不豁免（code-review item d47577e9058f）：数据类缺省与 from_dict
    # 读端均归一空列表，None 只能来自直构实例显式置空——engine 验收门对非
    # list 一律跳过（其注释假定本函数已报「必须为场景ID列表」），None 漏报
    # 会放行到 _execute_parallel 迭代 None 抛 TypeError 穿出 run()。
    if not isinstance(scenario.depends_on, list):
        errors.append(
            f"场景'{scenario.id}': depends_on 必须为场景ID列表，"
            f"收到 {type(scenario.depends_on).__name__}"
        )
    else:
        # depends_on 条目形态验收（code-review item 10bc32b28d05）：条目为
        # dict/list 等 unhashable 形态（冻结文件被手工修坏）时，engine 悬空
        # 依赖检查的 dep in seen_ids 对 set 求成员先抛 TypeError，穿出 run()
        # 验收门、不落「场景验收失败」报告，与 kind/steps 的手坏防线口径漂移。
        # 逐条校验并附条目下标，验收期打回。
        for i, dep in enumerate(scenario.depends_on):
            if not isinstance(dep, str):
                errors.append(
                    f"场景'{scenario.id}': depends_on[{i}] 必须为场景ID字符串，"
                    f"收到 {type(dep).__name__}"
                )
    # steps 形态守卫（code-review item d47577e9058f None 守卫、3544bfd68ff0
    # 升级为非 list 形态守卫）：数据类缺省与 from_dict 读端均归一空列表，
    # 非 list 只能来自直构实例显式置空/修坏——None 时下方 per-kind 词表校验
    # 的 enumerate(scenario.steps) 抛 TypeError，dict/str 时迭代键/字符后取
    # .action 抛 AttributeError，均穿出 run() 验收门、不落「场景验收失败」
    # 报告。非 list 一律字段级报错后立即返回（口径同 depends_on 的
    # 301443cb108c；code-review item d2631ff09933：缺提前 return 时守卫承诺
    # 的出口实际不生效）。
    if not isinstance(scenario.steps, list):
        errors.append(
            f"场景'{scenario.id}': steps 必须为步骤列表，"
            f"收到 {type(scenario.steps).__name__}"
        )
        return errors
    # assertions 形态守卫（code-review item 3544bfd68ff0）：from_dict 读端
    # 归一空列表，非 list 只能来自直构实例——dict/str 会在下方 per-kind
    # 词表校验的 enumerate(scenario.assertions) 迭代键/字符后取属性抛
    # AttributeError 穿出 run() 验收门。与 steps/depends_on 防线同口径：
    # 非 list 一律字段级报错后立即返回，走「场景验收失败」出口落报告。
    if not isinstance(scenario.assertions, list):
        errors.append(
            f"场景'{scenario.id}': assertions 必须为断言列表，"
            f"收到 {type(scenario.assertions).__name__}"
        )
        return errors
    # kind 形态守卫（code-review item c74c42575c7c）：kind 为 dict/list 等不
    # 可哈希形态（冻结文件被手工修坏）时，对 set 求成员先抛 TypeError，被
    # 外层包成不含场景 id 的「解析失败」，拿不到「未知 kind」字段级定位。
    # 非 str 一律走同款「未知 kind」报错（消息保留原值），字符串路径不变。
    if not isinstance(scenario.kind, str) or scenario.kind not in VALID_KINDS:
        errors.append(
            f"场景'{scenario.id}'未知 kind '{scenario.kind}'，"
            f"支持: {', '.join(sorted(VALID_KINDS))}"
        )
        return errors
    if scenario.kind == "web":
        errors.extend(_validate_web(scenario))
    elif scenario.kind == "cli":
        errors.extend(_validate_cli(scenario))
    elif scenario.kind == "api":
        errors.extend(_validate_api(scenario))
    return errors


# ── 场景加载 ──────────────────────────────────────────────────────


def validate_scenario_dicts(raw: list) -> list[str]:
    """结构校验场景 dict 列表（scenario-write-schema-gate 单一来源）。

    读端 ``load_scenarios`` 与全部写端（planner 产物收编、补齐写回、
    ``save_scenario_set``、``_scenarios_full.json`` 备份更新）共用同一
    校验：输入 dict 列表，逐条经 ``TestScenario.from_dict`` +
    ``validate()`` 校验，返回逐条错误清单。空列表表示全部合法；本函数
    不抛异常，拒绝/剔除策略由调用方决定。

    frozen-scenario-schema-migration D1：校验前先做读侧旧 schema 迁移
    （value→command / value→expected，仅目标字段缺失时生效），与
    ``load_scenarios`` 版本路由后的形态一致——迁移零干扰新 schema 路径。

    Args:
        raw: 场景 dict 列表。

    Returns:
        错误清单（人类可读，含场景 id / 下标定位）；全部合法时为空列表。
    """
    if not isinstance(raw, list):
        return [f"场景数据格式错误: 期望数组，实际为 {type(raw).__name__}"]
    # 旧 schema 前置迁移（读侧同样靠本函数做最终校验，迁移须先于校验执行；
    # 迁移为幂等操作，load_scenarios 已迁移时此处零干扰）
    raw = migrate_scenario_schema(raw)
    _, all_errors = _parse_and_validate_scenario_dicts(raw)
    return all_errors


def _parse_and_validate_scenario_dicts(raw: list) -> tuple:
    """逐条 from_dict+validate（validate_scenario_dicts / load_scenarios 共用）。

    返回 (成功且通过校验的场景列表, 错误清单)。同一 JSON 只解析一遍：
    validate_scenario_dicts 只消费错误清单；load_scenarios 在错误为空时
    直接复用场景列表，避免二次 from_dict（code-review 91d7507f957d）。
    """
    scenarios: list = []
    all_errors: list[str] = []
    for i, item in enumerate(raw):
        try:
            scenario = TestScenario.from_dict(item)
            errors = scenario.validate()
            if errors:
                all_errors.extend(errors)
            else:
                scenarios.append(scenario)
        except Exception as e:
            # 场景 id 定位（code-review item a0ba40d463e1）：解析期异常（如
            # _num_field 字段级报错）本不含场景 id，从原始条目补齐，admin 依
            # 差异清单精准修冻结文件。
            sid = item.get("id") if isinstance(item, dict) else ""
            prefix = f"场景'{sid}'" if sid else f"场景[{i}]"
            # 下标由 prefix 统一携带（无 id 分支），此处不再重复拼接，避免
            # 「场景[3][3]解析失败」式双重定位
            all_errors.append(f"{prefix}解析失败: {e}")
    return scenarios, all_errors


def _read_scenario_json(path: Path) -> Any:
    """读入并解析场景文件 JSON（load_scenarios / salvage_scenarios_file 共用读取段）。

    解析失败（JSON 语法损坏 / 非 UTF-8 字节）统一包装为
    「场景文件格式错误: JSON 解析失败: …」的 ValueError（code-review item
    6154dbe841df）：同一场景文件的两种读入口报错文案逐字一致，admin 排障
    口径不漂移。

    Raises:
        ValueError: JSON 解析失败（含 UTF-8 解码错误）
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError(f"场景文件格式错误: JSON 解析失败: {e}") from e


def load_scenarios(filepath) -> list[TestScenario]:
    """从JSON文件加载场景列表，并校验合法性。

    Args:
        filepath: test_scenarios.json 的路径（Path 对象或字符串）

    Returns:
        TestScenario 列表

    Raises:
        ValueError: 场景文件格式错误或场景定义不合法
    """
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"场景文件不存在: {path}")

    # 解析失败与 salvage 读入口同款包装（共用 helper，code-review item
    # 6154dbe841df），损坏 JSON 不再以英文定位消息裸穿
    raw = _read_scenario_json(path)

    if not isinstance(raw, list):
        raise ValueError(f"场景文件格式错误: 期望JSON数组，实际为 {type(raw).__name__}")

    # ── 校验段提取为 validated_scenarios_from_array（evo-scenario-product-
    #    toplevel-contract 2.1）：load_scenarios 与顶层拯救助手共用同一校验链
    #    （schema 版本迁移 + 条目解析校验，报错格式不变），本体语义不变——
    #    顶层非数组仍在此处直接抛，拯救由验收路径显式调用（单点接入
    #    pipeline._salvage_top_level_dict），其余读端不接助手。
    return validated_scenarios_from_array(raw)


def validated_scenarios_from_array(raw: list) -> list[TestScenario]:
    """对已解包的纯数组执行既有全部场景校验（evo-scenario-product-toplevel-contract 2.1）。

    load_scenarios 校验段原样提取（行为零变化）：schema 版本路由迁移
    （frozen-scenario-schema-migration D2）+ 条目解析校验（读端与写端 schema
    门同源，fix-frozen-scenario-orphan-reservoir D1）。顶层拯救助手复用本函数
    ——解包后必须重过既有全部校验才可落地（design D1：等价于零成本重验）。

    Raises:
        ValueError: 场景定义不合法（报错格式「场景文件包含 N 个错误」不变）
    """
    # ── schema 版本路由迁移（frozen-scenario-schema-migration D2）──
    # 无版本字段 → 旧 schema 走迁移（value→command / value→expected）；
    # 当前版本 → 迁移天然零干扰（目标字段已存在，直通语义）；
    # 未知版本 → 仍走迁移尝试，校验失败时附版本上下文与字段差异清单。
    version_notes = _schema_version_notes(raw)
    raw = migrate_scenario_schema(raw)

    # 读端校验与写端 schema 门同源（fix-frozen-scenario-orphan-reservoir D1）：
    # 校验逻辑提取为 validate_scenario_dicts 独立可调用（行为零变化，
    # 报错格式「场景文件包含 N 个错误」不变）；此处走共用解析 helper，
    # 校验通过后直接复用解析结果，免二次 from_dict。
    parsed, all_errors = _parse_and_validate_scenario_dicts(raw)
    if all_errors:
        # 迁移后仍失败 → 报字段级差异清单（场景 id/下标/缺失字段），不吞为
        # 笼统 corrupt：admin 处置（frozen-scenario-schema-migration 1.2）
        # 可凭差异清单精准修复冻结文件。
        detail = "\n".join(f"  - {e}" for e in all_errors)
        if version_notes:
            detail += "\n" + "\n".join(f"  # {n}" for n in version_notes)
        raise ValueError(f"场景文件包含 {len(all_errors)} 个错误:\n" + detail)

    return parsed


def unwrap_scenarios_dict(raw) -> list:
    """顶层拯救助手（evo-scenario-product-toplevel-contract 2.1）：dict 包裹形态解包。

    入参顶层为 dict 且含非空 ``scenarios`` 数组时解包返回该数组——round-3
    实锤的唯一无歧义形态（{"spec":…,"scenarios":[…]} 包裹）；其余形态原样
    报 ValueError，拯救助手不扩大拯救面（design D1：字符串/数字/列表套列表、
    dict 缺 scenarios 键、scenarios 非数组或为空均照常拒收）。解包仅做形状
    归位，不代替内容校验（重验见 validated_scenarios_from_array）。

    Raises:
        ValueError: 顶层非 dict，或不含非空 scenarios 数组
    """
    if not isinstance(raw, dict):
        raise ValueError(
            f"场景文件格式错误: 期望JSON数组，实际为 {type(raw).__name__}"
            "（非 dict 包裹形态，无 scenarios 解包面）"
        )
    entries = raw.get("scenarios")
    if not isinstance(entries, list) or not entries:
        keys = "、".join(str(k) for k in sorted(raw.keys(), key=str)) or "<空>"
        raise ValueError(
            "场景文件格式错误: 顶层 dict 但不含非空 scenarios 数组"
            f"（顶层键: {keys}），不可解包"
        )
    return entries


def write_scenarios_array(entries: list, filepath) -> None:
    """把原始场景条目数组原子写回 JSON 文件（save_scenarios 的 raw 版）。

    顶层拯救助手落地用（evo-scenario-product-toplevel-contract 2.2）：写
    解包后的原始条目而非 to_dict 回环——未知顶层字段零丢失、schema 迁移
    保持读时行为；原子写正文下沉共享实现 fs_ops.atomic_write_json
    （code-review item d1a142dccb99，消除第四份样板复刻与对 judge_files
    私有符号 _fsync_dir 的反向知识耦合——fs_ops 与本模块同属
    verify_engine、只依赖标准库，模块顶部导入无反向依赖），进程写入中途
    被杀不会留下截断的场景 JSON。``os.replace`` 后对父目录 fsync（掉电
    持久化纪律，code-review item 3816bf5a4005）：POSIX 语义下落盘数据不等
    于目录项已持久化，场景文件是冻结验证权威源，掉电丢失/回退旧版会触发
    整轮 replan。
    """
    path = Path(filepath)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, entries, tmp_prefix=f".{path.name}-", tmp_suffix=".tmp")


def salvage_scenarios_file(filepath) -> tuple[list[TestScenario], dict]:
    """顶层 dict 包裹形态机械拯救（evo-scenario-product-toplevel-contract 2.2）。

    仅拯救「顶层 dict 且含非空 scenarios 数组」唯一无歧义形态（design D1
    round-3 实锤形态）：解包（unwrap_scenarios_dict）→ 重过既有全部场景校验
    （validated_scenarios_from_array，与 load_scenarios 同源）→ 通过则以解包后
    的纯数组原子重写原文件（落地非仅内存采纳——fastlane.py:429/466、
    verdict_evidence.py:1310、pipeline.py:1619/2150 等其余 load_scenarios 读端
    与冻结层顶层读端按既有语义自然恢复，故其余读端不接助手）。

    Returns:
        (scenarios, info)：scenarios 为重验通过的 TestScenario 列表；info 含
        留痕字段 top_keys（解包前顶层键）/ entry_count（解包条目数）/ rewritten。

    Raises:
        FileNotFoundError: 场景文件不存在（同 load_scenarios）
        ValueError: 不可拯救形态，或解包后未通过既有全部校验（不落地）
    """
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"场景文件不存在: {path}")

    raw = _read_scenario_json(path)

    entries = unwrap_scenarios_dict(raw)
    info = {"top_keys": sorted((str(k) for k in raw.keys())), "entry_count": len(entries)}

    # 解包后重过既有全部校验：仍不合法 → 原样上抛，不落地（design D1：
    # 「解包后仍不合法 MUST 照常拒收」，调用方按原错误进入 replan）。
    scenarios = validated_scenarios_from_array(entries)

    # 刻意 raw 落地、不走 prepare_scenarios_for_write（code-review item
    # 7808da60b983）：salvage 是「顶层形状归位」的最小干预救援，只解包不改写
    # 条目内容——条目重验已在此处完成（能落地的 web 场景必已带合法 navigate，
    # 不存在「下次加载重复合成 navigate」情形），原始条目经既有读端（schema
    # 迁移对当前字段形态零干扰直通 + pipeline 契约迁移纯内存幂等盖戳）读时
    # 行为不变，未知顶层字段零丢失（write_scenarios_array docstring 同口径）。
    # 已知代价：能过重验但缺版本戳的条目落盘后仍无戳，下次加载重复走零干扰
    # 迁移，无正确性危害；写端归一化（旧字段迁移 + 恒盖 schema_version/
    # contract_version 双戳）由 save_scenarios / 场景补齐写回路径承担，两条
    # 写路径的口径差异在此显式登记。
    write_scenarios_array(entries, path)
    info["rewritten"] = True
    return scenarios, info


def save_scenarios(scenarios: list[TestScenario], filepath) -> None:
    """将场景列表序列化为JSON文件。

    委托 write_scenarios_array 的同一原子写正文（code-review item
    13031ed2d0bf）：先 ``to_dict()`` 序列化再落盘，与原内联实现字节等价
    （``json.dump(..., ensure_ascii=False, indent=2)``）。原子写惯例（同
    目录临时文件 + ``os.replace`` + 父目录 fsync 掉电持久化纪律，code-review
    item 3816bf5a4005）详见 write_scenarios_array docstring——场景文件是
    冻结验证权威源，掉电丢失/回退旧版会触发整轮 replan。

    Args:
        scenarios: TestScenario 列表
        filepath: 目标文件路径
    """
    write_scenarios_array([s.to_dict() for s in scenarios], filepath)
