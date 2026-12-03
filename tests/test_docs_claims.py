"""tests/test_docs_claims.py — 文档行为承诺的可执行断言（docs-claims-tests）。

docs-claims 模式（design D1）：**文档为 fixture，代码为真相源，断言方向单向**
——每次跑测试都从当前两态现场取证（不快照文档、不缓存代码值），任何一侧改动
未同步另一侧，测试直接红。

首批四锚点族（与 spec/knowledge/domains/docs-help/docs-claims.md 登记表
一一对应，扩展新锚点前先读该页棘轮纪律）：

- **A 配置缺省一致性**：docs/help/reference/09-config.md agents 配置键表
  三键「代码缺省 N（模板 M）」单元格 + 漂移表 admin.shutdown_drain_seconds 行
  ↔ 代码缺省（core/pm_engine/budget.py / core/agent_runner/runner.py /
  core/config.py）；
- **B 阅读动线排序**：帮助 README「完整目录」表登记章集合 ↔ HELP_DOC_ORDER
  登记集合（双向不漏不幽灵），加排序兜底语义在场断言。二者**有意不同序**
  （HELP_DOC_ORDER 按阅读动线倒挂，core/dashboard/server.py 注释明示），
  本文件不设「文档目录序 == 排序输出序」断言；
- **C CLI 注册面**：docs/help/reference/04-cli.md「bin/ 辅助脚本」表
  fenix_cli.py 行文档化承诺 ↔ bin/fenix_cli.py 静态扫描注册面；
- **D 冷却期数值承诺**：docs/help/guides/07-governance-safeguards.md 文档化
  冷却期数值 ↔ core/config.py 类级缺省常量（与 docs_lint 哨兵清单同源键
  escalation_cooldown_minutes 亦在断言面）。

D3 flake 防线（纯取证面）：模块常量、模块级登记清单（import 先例
tests/test_help_doc_registry.py）、静态源码扫描。禁止：网络、文件系统时序、
随机、import bin/fenix_cli（模块级副作用风险，静态扫描源码文本足够）、
subprocess、HTTP 层取证。

D4 失败消息三元组契约：每条断言失败消息必含 文档位置 / 代码锚点 / 修复方向
提示（triple_message）；解析故障走 DocsParseError，与断言失败（AssertionError）
消息形态可区分——解析失败引导修解析锚点而非改文档。
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard.server import HELP_DOC_ORDER

REPO_ROOT = Path(__file__).resolve().parents[1]
HELP_DIR = REPO_ROOT / "docs" / "help"

# ── 文档与代码锚点路径常量（分组路径稳定版；键名锚点定位免疫行号漂移）──────
CONFIG_DOC = "reference/09-config.md"
CLI_DOC = "reference/04-cli.md"
SAFEGUARDS_DOC = "guides/07-governance-safeguards.md"
README_DOC = "README.md"

BUDGET_SRC = "core/pm_engine/budget.py"
RUNNER_SRC = "core/agent_runner/runner.py"
CONFIG_SRC = "core/config.py"
CLI_SRC = "bin/fenix_cli.py"
HELP_ROUTES_SRC = "core/dashboard/routes/help_routes.py"


# ══ 解析工具（tasks 1.1）═════════════════════════════════════════════════


class DocsParseError(AssertionError):
    """解析失败类（design D2/D4）：文档结构重排致解析锚点失效。

    与断言失败（值不一致的裸 AssertionError）消息形态可区分——本类消息
    引导修 tests/test_docs_claims.py 的解析锚点，而非改文档凑数。
    """


def locate_table_row(text: str, key: str) -> "str | None":
    """markdown 表格按键名取行：返回含完整单元格 ``| key |`` 的表格行文本。

    键名按**完整单元格**匹配（避免 impl_run_budget 误命中 impl_run_budget_max
    这类前缀键），单元格剥除反引号/加粗强调标记后比较（`` `fenix_cli.py` ``
    与 `` fenix_cli.py `` 等值）；非表格行一律跳过。找不到返回 None
    （调用方用 require_table_row 升格为 DocsParseError）。
    """
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if key in _table_cells(stripped):
            return stripped
    return None


def _table_cells(row: str) -> list:
    """表格行按 | 切单元格（去首尾空单元格与空白，剥强调标记）。"""
    return [c.strip().strip("`*").strip() for c in row.strip().strip("|").split("|")]


def require_table_row(text: str, key: str, doc_pos: str) -> str:
    """定位表格行，失败抛解析失败类（消息引导修解析锚点，D4 可区分形态）。"""
    row = locate_table_row(text, key)
    if row is None:
        raise DocsParseError(
            f"解析失败：{doc_pos} 中未找到含键「{key}」的表格行"
            "（表格结构重排导致解析锚点失效？）——修 tests/test_docs_claims.py "
            "的解析锚点使其匹配新结构，勿改文档措辞凑数"
        )
    return row


def _extract_section(text: str, heading: str) -> str:
    """提取 ``heading``（如 ``## 模板值与代码缺省不一致``）至下一个同级标题前。"""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == heading:
            start = i + 1
            break
    if start is None:
        raise DocsParseError(
            f"解析失败：未找到标题「{heading}」（文档章节重排？）——"
            "修 tests/test_docs_claims.py 的解析锚点，勿改文档凑数"
        )
    level = len(heading) - len(heading.lstrip("#"))
    end = len(lines)
    for j in range(start, len(lines)):
        stripped = lines[j].strip()
        if stripped.startswith("#") and len(stripped) - len(stripped.lstrip("#")) <= level:
            end = j
            break
    return "\n".join(lines[start:end])


def extract_default_number(cell: str, doc_pos: str) -> int:
    """从「**代码缺省 N**（模板 M）」承诺单元格提取 N。"""
    m = re.search(r"代码缺省\s*(\d+)", cell)
    if not m:
        raise DocsParseError(
            f"解析失败：{doc_pos} 单元格「{cell}」中未找到「代码缺省 N」形态"
            "（承诺措辞重排？）——修 tests/test_docs_claims.py 的提取正则，"
            "勿改文档凑数"
        )
    return int(m.group(1))


def find_line_matching(text: str, pattern: str, doc_pos: str) -> str:
    """返回第一个匹配 ``pattern`` 的行（键名锚点定位，免疫路径/行号漂移）。"""
    for line in text.splitlines():
        if re.search(pattern, line):
            return line
    raise DocsParseError(
        f"解析失败：{doc_pos} 中未找到匹配「{pattern}」的行（文档措辞重排？）"
        "——修 tests/test_docs_claims.py 的解析锚点，勿改文档凑数"
    )


def code_grep_number(source: str, pattern: str, code_pos: str) -> float:
    """代码源文本按正则提取首个数值（60.0 形态兼容）；未命中抛解析失败类。"""
    m = re.search(pattern, source, re.S)
    if not m:
        raise DocsParseError(
            f"解析失败：代码锚点 {code_pos} 的提取正则未命中（代码形态漂移？）"
            "——修 tests/test_docs_claims.py 的正则，勿改测试期望值凑数"
        )
    return float(m.group(1))


# ══ 失败三元组 helper（tasks 1.2，design D4）═════════════════════════════


def triple_message(doc_pos: str, code_anchor: str, fix_hint: str) -> str:
    """失败三元组（D4 强制模板）：文档位置 / 代码锚点 / 修复方向提示。

    三元组是扩展锚点时的强制模板（纪律段见
    spec/knowledge/domains/docs-help/docs-claims.md）。
    """
    return (
        f"[docs-claims 断言失败]\n"
        f"  文档位置: {doc_pos}\n"
        f"  代码锚点: {code_anchor}\n"
        f"  修复方向: {fix_hint}"
    )


def _read_doc(rel: str) -> str:
    path = HELP_DIR / rel
    assert path.is_file(), (
        f"帮助文档缺失: docs/help/{rel}（文档集结构调整时同步更新 "
        f"tests/test_docs_claims.py 的锚点路径常量）"
    )
    return path.read_text(encoding="utf-8")


def _read_code(rel: str) -> str:
    path = REPO_ROOT / rel
    assert path.is_file(), f"代码锚点文件缺失: {rel}"
    return path.read_text(encoding="utf-8")


# ══ 锚点族 A：配置缺省一致性（tasks 2.1–2.3）═════════════════════════════

# 文档键 → (代码文件, 数值提取正则, 代码锚点描述)
_AGENT_KEY_DEFAULTS = {
    "impl_run_budget": (
        BUDGET_SRC,
        r"DEFAULT_IMPL_RUN_BUDGET\s*=\s*(\d+)",
        "core/pm_engine/budget.py DEFAULT_IMPL_RUN_BUDGET",
    ),
    "max_turns": (
        RUNNER_SRC,
        r"def _clamped_max_turns\(self, default: int = (\d+)\)",
        "core/agent_runner/runner.py _clamped_max_turns 缺省参数",
    ),
    "daily_run_limit": (
        RUNNER_SRC,
        r'_get_config\("agents\.daily_run_limit",\s*(\d+)\)',
        "core/agent_runner/runner.py agents.daily_run_limit 读点缺省",
    ),
}

# 锚点 A 断言基线说明（P0 fix-help-center-delivery 收口后形态）：
# - impl_run_budget / max_turns / daily_run_limit 三键的代码缺省承诺现居
#   agents 配置键表「**代码缺省 N**（模板 M）」单元格（已移出漂移表）；
# - 漂移表「## 模板值与代码缺省不一致」仅剩 admin.shutdown_drain_seconds
#   数值行；「顶层 timeout_supervision」行为键语义指针、非数值承诺，
#   **豁免数值断言**（本注释即豁免登记）。
DRIFT_TABLE_HEADING = "## 模板值与代码缺省不一致"


def test_config_agent_key_defaults_match_code():
    """agents 配置键表三键「代码缺省 N」承诺 ↔ 代码缺省常量。"""
    doc = _read_doc(CONFIG_DOC)
    doc_pos = f"docs/help/{CONFIG_DOC} agents 配置键表"
    for key, (code_file, pattern, code_desc) in _AGENT_KEY_DEFAULTS.items():
        row = require_table_row(doc, key, doc_pos=f"{doc_pos} {key} 行")
        cells = _table_cells(row)
        cell = next((c for c in cells if "代码缺省" in c), None)
        if cell is None:
            raise DocsParseError(
                f"解析失败：{doc_pos} {key} 行各单元格中均无「代码缺省」承诺面"
                f"（行内容: {row}）——修解析锚点，勿改文档凑数"
            )
        doc_value = extract_default_number(cell, f"{doc_pos} {key} 行")
        code_value = code_grep_number(_read_code(code_file), pattern, code_desc)
        assert doc_value == code_value, triple_message(
            f"{doc_pos} {key} 行「代码缺省 {doc_value}」",
            f"{code_desc} = {code_value}",
            "文档值过时则改 09-config.md 键表；代码有意变更缺省则同步更新"
            "文档键表与模板注释",
        )


def test_config_drift_table_shutdown_drain_matches_code():
    """漂移表 admin.shutdown_drain_seconds 行代码缺省列 ↔ config.py 缺省字面量。

    代码侧登记（tasks 2.2 实现时定位）：shutdown_drain_seconds 无具名缺省
    常量——缺省 1800 以字面量形态出现在 core/config.py
    （``shutdown_drain_raw = 1800`` 两处分支，及
    ``_effective_shutdown_drain_seconds`` docstring「缺失/非法回退缺省 1800」）。
    断言取全部字面量命中值集合一致，防止两分支漂移。
    """
    doc = _read_doc(CONFIG_DOC)
    section = _extract_section(doc, DRIFT_TABLE_HEADING)
    doc_pos = f"docs/help/{CONFIG_DOC} {DRIFT_TABLE_HEADING} 漂移表"
    row = require_table_row(section, "admin.shutdown_drain_seconds", doc_pos=f"{doc_pos} 行")
    cells = _table_cells(row)
    # 表头: | 键 | .fenix/config.template.yaml 值 | 代码缺省 | 差异说明 |
    if len(cells) < 3:
        raise DocsParseError(
            f"解析失败：{doc_pos} 行列数不足（缺「代码缺省」列，表格结构重排？）"
            f"——修解析锚点，勿改文档凑数：{row}"
        )
    m = re.search(r"(\d+)", cells[2])
    if not m:
        raise DocsParseError(
            f"解析失败：{doc_pos} 行「代码缺省」列「{cells[2]}」无数值"
            "（timeout_supervision 类语义指针行混入？）——修解析锚点"
        )
    doc_value = int(m.group(1))
    literals = set(re.findall(r"shutdown_drain_raw\s*=\s*(\d+)", _read_code(CONFIG_SRC)))
    assert literals, (
        "解析失败：core/config.py 中 shutdown_drain_raw 字面量缺失"
        "（缺省定义处迁移？）——修 tests/test_docs_claims.py 的代码锚点"
    )
    assert {str(doc_value)} == literals, triple_message(
        f"{doc_pos} admin.shutdown_drain_seconds 行代码缺省列 = {doc_value}",
        f"core/config.py shutdown_drain_raw 字面量集合 = {sorted(literals)}",
        "文档值过时则改漂移表（注意全键参考表同行承诺一并核对）；"
        "代码有意变更缺省则同步更新文档与模板注释",
    )


# ══ 锚点族 B：阅读动线排序（tasks 3.1–3.3）═══════════════════════════════

# README 目录表比对特例（豁免登记）：
# - README.md 自身：目录索引不登记自身，HELP_DOC_ORDER 侧豁免；
# - CHANGELOG.md 无豁免：它在目录表附录区登记、也在 HELP_DOC_ORDER 登记
#   （expand-help-docs-coverage-ux 2.1 附录位锚，test_help_doc_registry
#   显式锚定其清单位），两侧一致。
_CATALOG_EXEMPT = {"README.md"}


def test_readme_catalog_matches_help_doc_order():
    """README「完整目录」表登记章集合 ↔ HELP_DOC_ORDER 集合双向不漏不幽灵。

    有意不同序（禁序相等断言）：HELP_DOC_ORDER 按阅读动线倒挂
    （06 前置 05、16 前置 15 等，core/dashboard/server.py 注释明示），
    README 目录表按章节编号序——本测试只比对集合，不断言两序相等。
    """
    readme = _read_doc(README_DOC)
    catalog = _extract_section(readme, "## 目录")
    # 只取目录段表格行内的链接（剔除尾部「> 以代码为准」引用块）
    paths = set()
    for line in catalog.splitlines():
        if not line.strip().startswith("|"):
            continue
        paths.update(re.findall(r"\]\(([^)]+\.md)\)", line))
    if not paths:
        raise DocsParseError(
            "解析失败：docs/help/README.md「## 目录」段表格行内未提取到任何 "
            ".md 链接（目录表结构重排？）——修解析锚点，勿改文档凑数"
        )
    doc_pos = "docs/help/README.md「完整目录」表"
    code_anchor = "core/dashboard/server.py HELP_DOC_ORDER"
    fix_hint = (
        "README 目录表增删章节时同步登记/移除 HELP_DOC_ORDER（反之亦然）；"
        "两集合特例豁免见本测试 _CATALOG_EXEMPT 注释"
    )
    expected = set(HELP_DOC_ORDER) - _CATALOG_EXEMPT
    effective = paths
    missing = sorted(expected - effective)
    ghost = sorted(effective - expected)
    assert not missing and not ghost, triple_message(
        f"{doc_pos} 登记路径集合（缺失: {missing} / 幽灵: {ghost}）",
        f"{code_anchor}（{len(HELP_DOC_ORDER)} 条登记）",
        fix_hint,
    )


def test_help_routes_sort_key_semantics_present():
    """排序兜底语义在场：help_routes 排序键「清单序 + 名称次键」表达式静态扫描。

    排序逻辑是 handler 实例方法（含 docs/help 目录枚举，非纯函数），
    「抽出可注入测试」式改造会触碰 core/dashboard，超出本 SPEC Impact
    声明面——禁止。故取证面 = import HELP_DOC_ORDER + 静态扫描排序键
    表达式 + 测试内复刻执行自证（design D3）。**同步义务登记**：排序实现
    变更（如新增分组排序层）时 MUST 同步更新本断言正则与
    docs/help/README.md 对排序行为的描述。
    """
    src = _read_code(HELP_ROUTES_SRC)
    pattern = (
        r"\.sort\(key=lambda d:\s*\(order\.get\(d\[\"name\"\],\s*len\(order\)\),"
        r"\s*d\[\"name\"\]\)\)"
    )
    if not re.search(pattern, src):
        raise AssertionError(triple_message(
            "docs/help/README.md 目录承诺的阅读动线排序（含未登记兜底）",
            f"{HELP_ROUTES_SRC} docs.sort(key=...) 排序键表达式未命中"
            "（排序实现变更？）",
            "排序实现变更时更新本断言与帮助文档排序描述，保持「清单序 + "
            "未登记字典序追加」语义或显式修订文档",
        ))
    # 复刻排序键执行自证：登记文档按 HELP_DOC_ORDER 清单序（动线倒挂原样保留）
    order_map = {name: i for i, name in enumerate(HELP_DOC_ORDER)}
    sort_key = lambda name: (order_map.get(name, len(order_map)), name)  # noqa: E731
    ranked = sorted(HELP_DOC_ORDER, key=sort_key)
    assert ranked == list(HELP_DOC_ORDER), triple_message(
        "README 目录承诺的阅读动线排序",
        "core/dashboard/server.py HELP_DOC_ORDER 清单序",
        "清单序复刻执行不成立说明 HELP_DOC_ORDER 存在重复条目（守卫测试"
        " test_help_doc_registry 会同时失败），核对登记清单",
    )


def test_unregistered_doc_sorts_after_registered_lexicographically():
    """未登记文档兜底行为（tasks 3.3）：order.get(name, len(order)) 语义——
    未登记名以 len(order) 兜底排在全部登记文档之后，未登记相互按字典序。"""
    order_map = {name: i for i, name in enumerate(HELP_DOC_ORDER)}
    sort_key = lambda name: (order_map.get(name, len(order_map)), name)  # noqa: E731
    # 纯内存合成名（不落盘、无文件系统参与，design D3 取证面）
    synth_a, synth_z = "aaa-synthetic-unregistered.md", "zzz-synthetic-unregistered.md"
    ranked = sorted([synth_z, *HELP_DOC_ORDER, synth_a], key=sort_key)
    assert ranked == [*HELP_DOC_ORDER, synth_a, synth_z], triple_message(
        "docs/help 帮助中心目录对未登记文档的显示承诺（可见、追加末尾）",
        f"{HELP_ROUTES_SRC} order.get(name, len(order)) 兜底排序键",
        "排序键语义变更（如兜底值改组内序）时更新本断言与帮助文档描述",
    )


# ══ 锚点族 C：CLI 注册面（tasks 4.1–4.2）═════════════════════════════════


def _static_cli_registry() -> tuple:
    """静态扫描 bin/fenix_cli.py 源码文本（tasks 4.1）。

    返回 (子命令集, 旗标集)。**不 import、不 subprocess**（design D3 副作用
    防线）；旗标按文件级字面量集合入集即可（⊆ 方向无需按子命令归属——
    循环内统一 add_argument 如 --lang 以字面量入集）。
    """
    src = _read_code(CLI_SRC)
    subcommands = set(re.findall(r"add_parser\(\s*[\"']([A-Za-z][\w-]*)[\"']", src, re.S))
    flags = set(re.findall(r"add_argument\(\s*[\"'](-[\w-]+)[\"']", src, re.S))
    if not subcommands:
        raise DocsParseError(
            f"解析失败：{CLI_SRC} 中 add_parser 子命令字面量提取为空"
            "（注册形态变更？）——修 tests/test_docs_claims.py 的扫描正则"
        )
    return subcommands, flags


def test_cli_doc_row_within_registered_surface():
    """04-cli.md「bin/ 辅助脚本」表 fenix_cli.py 行承诺 ⊆ 静态扫描注册面。

    断言面 MUST 限定该表格行：04-cli.md 其余部分是 /fenix-* skill 与其他
    bin/ 脚本条目（如 fenix_spec.py 的 new/status 子命令），不在
    fenix_cli.py 注册面内，全文比对必红。
    """
    doc = _read_doc(CLI_DOC)
    doc_pos = f"docs/help/{CLI_DOC}「bin/ 辅助脚本」表 fenix_cli.py 行"
    row = require_table_row(doc, "fenix_cli.py", doc_pos=doc_pos)
    mentioned_cmds, mentioned_flags = set(), set()
    for token in re.findall(r"`([^`]+)`", row):
        head = token.split()[0]  # `--project <path>` → --project
        if head.startswith("-"):
            mentioned_flags.add(head)
        elif re.fullmatch(r"[a-z][\w-]*", head) and "." not in head:
            mentioned_cmds.add(head)  # 排除 fenix_cli.py 自身（含 .）
    subcommands, flags = _static_cli_registry()
    unknown_cmds = sorted(mentioned_cmds - subcommands)
    unknown_flags = sorted(mentioned_flags - flags)
    assert not unknown_cmds and not unknown_flags, triple_message(
        f"{doc_pos} 文档化名（命令 {mentioned_cmds} / 旗标 {mentioned_flags}，"
        f"未注册: {unknown_cmds + unknown_flags}）",
        f"{CLI_SRC} 静态扫描注册面（命令 {sorted(subcommands)} / "
        f"旗标 {sorted(flags)}）",
        "文档提及未注册名则改 04-cli.md 该行；注册面有意新增则同步文档行",
    )


# ══ 锚点族 D：冷却期数值承诺（tasks 5.1–5.2）═════════════════════════════

# 文档键 → (文档数值形态正则, 代码文件, 代码提取正则, 代码锚点描述)
# 与 docs_lint 哨兵清单同源键 escalation_cooldown_minutes 亦在断言面
# （tasks 5.2「与哨兵清单同源键」；三 stale_code_selfheal 键为 SPEC 点名的
# 键名锚点）。
_COOLDOWN_DEFAULTS = [
    (
        "cooldown_window_seconds",
        r"`cooldown_window_seconds`[（(，]缺省\s*(\d+)s?",
        CONFIG_SRC,
        r"STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT\s*=\s*(\d+)",
        "core/config.py STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT",
    ),
    (
        "cooldown_threshold",
        r"`cooldown_threshold`[（(，]缺省\s*(\d+)s?",
        CONFIG_SRC,
        r"STALE_CODE_SELFHEAL_COOLDOWN_THRESHOLD_DEFAULT\s*=\s*(\d+)",
        "core/config.py STALE_CODE_SELFHEAL_COOLDOWN_THRESHOLD_DEFAULT",
    ),
    (
        "cooldown_duration_seconds",
        r"`cooldown_duration_seconds`[（(，]缺省\s*(\d+)s?",
        CONFIG_SRC,
        r"STALE_CODE_SELFHEAL_COOLDOWN_DURATION_SECONDS_DEFAULT\s*=\s*(\d+)",
        "core/config.py STALE_CODE_SELFHEAL_COOLDOWN_DURATION_SECONDS_DEFAULT",
    ),
    (
        "admin.escalation_cooldown_minutes",
        r"`admin\.escalation_cooldown_minutes` 默认\s*(\d+)\s*分钟",
        CONFIG_SRC,
        r'escalation_cooldown_minutes"\),\s*([\d.]+),\s*float',
        "core/config.py escalation_cooldown_minutes 读点缺省（_num ... float）",
    ),
]


def test_safeguards_cooldown_values_match_code():
    """保障章节冷却期秒数承诺 ↔ core/config.py 类级缺省常量（键名锚点定位，
    免疫文档路径/行号漂移）。映射登记见 docs-claims.md 锚点登记表。"""
    doc = _read_doc(SAFEGUARDS_DOC)
    doc_pos = f"docs/help/{SAFEGUARDS_DOC} 冷却期承诺"
    for key, doc_pat, code_file, code_pat, code_desc in _COOLDOWN_DEFAULTS:
        line = find_line_matching(doc, doc_pat, doc_pos=f"{doc_pos}（键 {key}）")
        doc_value = float(re.search(doc_pat, line).group(1))
        code_value = code_grep_number(_read_code(code_file), code_pat, code_desc)
        assert doc_value == code_value, triple_message(
            f"{doc_pos}（键 {key}）承诺 {doc_value:g}",
            f"{code_desc} = {code_value:g}",
            "文档值过时则改保障章节承诺；代码有意变更缺省则同步文档与"
            "docs_lint 哨兵口径",
        )


# ══ 解析失败场景自测（tasks 2.3，design D2/D4 可区分形态）═════════════════


def test_parse_failure_distinguishable_from_assertion_failure():
    """表格缺行/缺列 → 解析失败类（DocsParseError），与断言失败可区分。"""
    table = "| 键 | 值 |\n|----|----|\n| other_key | 1 |"
    # 缺行：键不在任何表格行 → DocsParseError（消息含「解析失败」前缀）
    with pytest.raises(DocsParseError) as exc_info:
        require_table_row(table, "impl_run_budget", doc_pos="自测样例文档")
    assert "解析失败" in str(exc_info.value)
    # 缺列：单元格在但无「代码缺省」承诺面 → DocsParseError
    with pytest.raises(DocsParseError) as exc_info:
        extract_default_number("6", "自测样例单元格")
    assert "解析失败" in str(exc_info.value)
    # 断言失败（值不一致）走裸 AssertionError + 三元组头，与解析失败可区分
    msg = triple_message("doc.md 某行", "code.py:1 X = 1", "改文档或改代码")
    assert "[docs-claims 断言失败]" in msg
    assert "解析失败" not in msg


def test_section_heading_missing_is_parse_failure():
    """章节标题缺失（结构重排）→ 解析失败类。"""
    with pytest.raises(DocsParseError) as exc_info:
        _extract_section("# 样例\n正文", "## 不存在的标题")
    assert "解析失败" in str(exc_info.value)
