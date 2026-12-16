"""agents/knowledge-backfill.md 提示词契约测试。

该文件由 core/knowledge_backfill.build_prompt 读取并替换占位符后，按三种
模式（bootstrap / batch / adr）发给存量回填 run。此前没有任何测试锁定其内容
（判定：保护不足）。

锚点一律选与措辞无关的稳定 token：占位符（渲染器登记键的机器依赖）、路径、
marker 格式串、markdown 模板行（盖戳行 / 表头 / 标题）、数字阈值、章节主题词，
以及既有测试（test_knowledge_backfill / test_knowledge_lanes_e2e）用来切分
提示词的清单标题行 ``本批能力清单（共`` / ``本批归档清单（共``。改写提示词
措辞时本测试必须不修改即通过；只有契约本身变化（占位符改名、清单标题变更、
行数上限调整、模式改名）才允许改这里。

unittest 风格，读原文断言；另经 core 三种模式各渲染一遍，核对占位符全部被
替换、动态清单落到对应模式段、模式行指向的模式段标题在原文存在。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import knowledge_backfill as kb  # noqa: E402
from core import knowledge as kcore  # noqa: E402

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "knowledge-backfill.md"
TEXT = PROMPT_PATH.read_text(encoding="utf-8")

# build_prompt 登记的全部占位键（core/knowledge_backfill.py values 字典并集）
REGISTERED_KEYS = {
    "MODE_LINE",
    "CAPABILITY_COUNT",
    "CAPABILITY_LIST",
    "BATCH_SIZE",
    "BATCH_LIST",
    "DOMAIN_MAP_PATH",
    "VIOLATIONS_BLOCK",
    "NOW_LOCAL",
    "NOW_TZ",
}

# 既有测试切分提示词所依赖的清单标题行（test_knowledge_backfill.batch_caps /
# adr_archives、test_knowledge_lanes_e2e.spawn 均 split 于此后取清单段）
BATCH_CAPS_HEAD = "本批能力清单（共"
ADR_BATCH_HEAD = "本批归档清单（共"

# 与措辞无关的稳定锚点： (名称, 正则)。全部须在原文命中。
ANCHORS = [
    # 占位符（由 core 渲染）
    ("占位符 MODE_LINE", r"\{\{MODE_LINE\}\}"),
    ("占位符 CAPABILITY_COUNT", r"\{\{CAPABILITY_COUNT\}\}"),
    ("占位符 CAPABILITY_LIST", r"\{\{CAPABILITY_LIST\}\}"),
    ("占位符 BATCH_SIZE", r"\{\{BATCH_SIZE\}\}"),
    ("占位符 BATCH_LIST", r"\{\{BATCH_LIST\}\}"),
    ("占位符 DOMAIN_MAP_PATH", r"\{\{DOMAIN_MAP_PATH\}\}"),
    ("占位符 VIOLATIONS_BLOCK", r"\{\{VIOLATIONS_BLOCK\}\}"),
    ("占位符 NOW_LOCAL", r"\{\{NOW_LOCAL\}\}"),
    ("占位符 NOW_TZ", r"\{\{NOW_TZ\}\}"),
    # 路径与输入文件
    ("归档目录", r"`spec/archive/`"),
    ("真相源总目录页", r"spec/knowledge/index\.md"),
    ("域导航页路径", r"spec/knowledge/domains/<域>/_domain\.md"),
    ("能力页路径", r"spec/knowledge/domains/<域>/<能力>\.md"),
    ("ADR 条目路径", r"spec/knowledge/adr/ADR-NNN-<标题>\.md"),
    ("ADR 索引页", r"spec/knowledge/adr/index\.md"),
    ("归档 proposal.md", r"`proposal\.md`"),
    ("归档 delta 文件", r"`specs/<能力>/spec\.md`"),
    ("归档 design.md", r"`design\.md`"),
    ("蒸馏契约文件引用", r"agents/knowledge-distill\.md"),
    # marker 格式串
    ("能力页 marker", r"<!-- knowledge: capability=<能力名> rev=<N> sources=spec/archive/<归档名>,\.\.\.> -->"),
    # markdown 模板行
    ("盖戳行", r"> 最后更新：\{\{NOW_LOCAL\}\} \{\{NOW_TZ\}\}"),
    ("index 标题", r"# 知识真相源"),
    ("能力页三列表头", r"\| 能力页 \| 简介 \| 更新时间 \|"),
    # index 能力域表头：五列（含编号首列），与 core.knowledge._INDEX_TABLE_HEADER 一致
    ("能力域表头", r"\| 编号 \| 能力域 \| 简介 \| 能力数量 \| 更新时间 \|"),
    # 域归位清单 JSON 形态
    ("域归位 JSON 形态", r'\{"<能力名>": "<域目录名>", \.\.\.\}'),
    ("域名 kebab-case", r"kebab-case"),
    # ADR 头部与三段式
    ("ADR date 行", r"`date:`"),
    ("ADR status 行", r"`status: accepted`"),
    ("ADR 三段式", r"Context.*Decision.*Consequences"),
    ("ADR Superseded by", r"Superseded by"),
    # 数字阈值与编号
    ("150 行上限", r"150 行"),
    ("ADR 起始编号 001", r"\b001\b"),
    # 溯源与合并语义
    ("REMOVED 废除行", r"已随 <归档名> 废除"),
    ("史前复原行", r"史前复原"),
    ("禁历史措辞·曾经", r"曾经"),
    ("禁历史措辞·后来", r"后来"),
    ("禁历史措辞·当时", r"当时"),
    ("禁历史措辞·最初", r"最初"),
    # 清单标题行（既有测试 split 锚点，后接占位符）
    ("本批能力清单标题行", re.escape(BATCH_CAPS_HEAD) + r" \{\{BATCH_SIZE\}\} 个）"),
    ("本批归档清单标题行", re.escape(ADR_BATCH_HEAD) + r" \{\{BATCH_SIZE\}\} 个）"),
    ("能力清单计数行", r"能力清单（共 \{\{CAPABILITY_COUNT\}\} 个）"),
    # 章节主题词（模式段标题被 MODE_LINE 动态值按名引用，不得改名；前缀匹配）
    ("章节·模式一", r"^#+\s*模式一：聚类自举"),
    ("章节·模式二", r"^#+\s*模式二：能力聚合蒸馏批次"),
    ("章节·模式三", r"^#+\s*模式三：ADR 抽取批次"),
    ("章节·自查", r"自查"),
]

# 改写规则禁止再出现的 token
FORBIDDEN = [
    ("破折号", r"——"),
    ("MUST", r"\bMUST\b"),
    ("（强制）", r"（强制）"),
    ("spec 名标签 add-xxx/fix-xxx", r"\b(?:add|evo|fix|move)-[a-z][a-z0-9]*-[a-z0-9-]+"),
    ("行首强调标签", r"^(?:CRITICAL|IMPORTANT|MANDATORY)\b"),
]

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
# 既有 adr_archives 的取清单正则：清单段内每个「- 单 token」行都被当作归档名
_ADR_ARCHIVES_RE = re.compile(r"^- (\S+)$", re.M)


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(text))


def _lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip()]


class TestStaticAnchors(unittest.TestCase):
    """原文稳定锚点：提示词改写措辞时不得丢失。"""

    def test_all_anchors_present(self):
        missing = [name for name, pat in ANCHORS if not re.search(pat, TEXT, re.M)]
        self.assertEqual(missing, [], f"提示词缺失锚点: {missing}")

    def test_anchor_count_at_least_15(self):
        self.assertGreaterEqual(len(ANCHORS), 15)

    def test_placeholders_all_registered_in_core(self):
        self.assertEqual(_placeholders(TEXT), REGISTERED_KEYS)

    def test_no_forbidden_tokens(self):
        hits = [name for name, pat in FORBIDDEN if re.search(pat, TEXT, re.M)]
        self.assertEqual(hits, [], f"提示词含禁用 token: {hits}")

    def test_single_h1_without_tags(self):
        h1 = [ln for ln in TEXT.splitlines() if ln.startswith("# ")]
        self.assertEqual(len(h1), 1, f"须恰有一个 H1：{h1}")
        for name, pat in FORBIDDEN:
            self.assertIsNone(re.search(pat, h1[0]), f"H1 含{name}：{h1[0]!r}")

    def test_line_cap_matches_core_constant(self):
        self.assertIn(f"{kcore.MAX_PAGE_LINES} 行", TEXT)

    def test_stamp_line_uses_both_time_placeholders(self):
        """盖戳行 = NOW_LOCAL + 空格 + NOW_TZ，至少出现在 index 与 _domain 两处规则里。"""
        self.assertRegex(TEXT, r"> 最后更新：\{\{NOW_LOCAL\}\} \{\{NOW_TZ\}\}")
        self.assertGreaterEqual(TEXT.count("{{NOW_TZ}}"), 2)


class TestDynamicSegmentLayout(unittest.TestCase):
    """动态段位置：清单占位落在各自模式段内，违规反馈段在全部模式段之后。"""

    def test_batch_caps_head_unique_and_precedes_first_batch_list(self):
        """「本批能力清单（共」恰出现一次且紧接模式二的 {{BATCH_LIST}}：
        既有测试 split 于此取模式二清单段，若前面再出现一次会切错段。"""
        self.assertEqual(TEXT.count(BATCH_CAPS_HEAD), 1)
        first = TEXT.index("{{BATCH_LIST}}")
        self.assertLess(TEXT.index(BATCH_CAPS_HEAD), first)
        self.assertLess(first, TEXT.index("{{BATCH_LIST}}", first + 1))

    def test_adr_head_unique_and_precedes_second_batch_list(self):
        self.assertEqual(TEXT.count(ADR_BATCH_HEAD), 1)
        positions = [m.start() for m in re.finditer(r"\{\{BATCH_LIST\}\}", TEXT)]
        self.assertEqual(len(positions), 2)
        self.assertLess(positions[0], TEXT.index(ADR_BATCH_HEAD))
        self.assertLess(TEXT.index(ADR_BATCH_HEAD), positions[1])

    def test_capability_list_in_mode_one_section(self):
        self.assertLess(TEXT.index("模式一：聚类自举"), TEXT.index("{{CAPABILITY_LIST}}"))
        self.assertLess(TEXT.index("{{CAPABILITY_LIST}}"), TEXT.index("模式二：能力聚合蒸馏批次"))

    def test_violations_block_after_all_mode_sections(self):
        last_batch_list = TEXT.rindex("{{BATCH_LIST}}")
        self.assertLess(last_batch_list, TEXT.index("{{VIOLATIONS_BLOCK}}"))
        self.assertLess(TEXT.index("模式三：ADR 抽取批次"), TEXT.index("{{VIOLATIONS_BLOCK}}"))

    def test_adr_list_segment_has_no_stray_single_token_bullets(self):
        """「本批归档清单（共」之后的模板正文不得含「- 单 token」行：
        既有 adr_archives 以 ^- (\\S+)$ 取归档名，会把这类行误当归档。"""
        seg = TEXT.split(ADR_BATCH_HEAD, 1)[1]
        stray = [ln for ln in _ADR_ARCHIVES_RE.findall(seg) if not _PLACEHOLDER_RE.fullmatch("{{" + ln + "}}")]
        self.assertEqual(stray, [], f"清单段之后混入单 token bullet: {stray}")

    def test_mode_line_placeholder_before_mode_sections(self):
        self.assertLess(TEXT.index("{{MODE_LINE}}"), TEXT.index("模式一：聚类自举"))


class TestRenderedByCore(unittest.TestCase):
    """经 build_prompt 三种模式各渲染一遍：占位符全部替换、清单落到对应模式段、
    MODE_LINE 按名引用的模式段标题在原文存在。"""

    def _render(self, mode: str) -> str:
        if mode == "bootstrap":
            return kb.build_prompt(mode, capabilities=["cap-a", "cap-b"])
        if mode == "batch":
            return kb.build_prompt(
                mode,
                batch=["cap-x"],
                chains={"cap-x": ["2026-01-01-arc-a", "2026-01-02-arc-b"]},
                baselines={"cap-x": "史前基线一句。"},
            )
        return kb.build_prompt(mode, batch=["arc-a", "arc-b"])

    def test_prompt_path_is_core_prompt_path(self):
        self.assertEqual(kb.PROMPT_PATH.resolve(), PROMPT_PATH.resolve())

    def test_no_residual_placeholders_in_any_mode(self):
        for mode in ("bootstrap", "batch", "adr"):
            with self.subTest(mode=mode):
                self.assertEqual(_placeholders(self._render(mode)), set())

    def test_mode_line_references_existing_section_heading(self):
        """MODE_LINE 动态值形如「只执行『模式X：…』段」：被引用的段名必须是
        原文里真实存在的标题（渲染器与模板的隐式契约，模板改名即断链）。"""
        for mode in ("bootstrap", "batch", "adr"):
            with self.subTest(mode=mode):
                rendered = self._render(mode)
                m = re.search(r"只执行「([^」]+)」", rendered)
                self.assertIsNotNone(m, "MODE_LINE 未按『模式X：…』段名引用")
                heading = re.escape(m.group(1))
                self.assertIsNotNone(
                    re.search(rf"^#+\s*{heading}", TEXT, re.M),
                    f"MODE_LINE 引用的段名不是原文标题：{m.group(1)}",
                )

    def test_domain_map_path_injected(self):
        for mode in ("bootstrap", "batch", "adr"):
            with self.subTest(mode=mode):
                self.assertIn(kb.DOMAIN_MAP_RELPATH, self._render(mode))

    def test_now_stamp_rendered_in_stamp_line(self):
        rendered = self._render("bootstrap")
        self.assertRegex(rendered, r"> 最后更新：\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC[+-]\d{1,2}(?::\d{2})?")

    def test_bootstrap_capability_list_injected_in_given_order(self):
        """渲染器不重排清单，照入参顺序逐行注入；计数为入参长度。"""
        rendered = kb.build_prompt("bootstrap", capabilities=["cap-a", "cap-b"])
        self.assertIn("能力清单（共 2 个）", rendered)
        self.assertIn("- cap-a\n- cap-b", rendered)

    def test_batch_list_with_chain_and_baseline_injected(self):
        rendered = self._render("batch")
        self.assertIn(BATCH_CAPS_HEAD + " 1 个）", rendered)
        self.assertIn(
            "- cap-x（链 2 份 delta：2026-01-01-arc-a → 2026-01-02-arc-b）",
            rendered,
        )
        self.assertIn("史前基线（链头输入）：史前基线一句。", rendered)

    def test_adr_archive_list_injected_in_given_order(self):
        rendered = kb.build_prompt("adr", batch=["arc-a", "arc-b"])
        self.assertIn(ADR_BATCH_HEAD + " 2 个）", rendered)
        self.assertIn("- arc-a\n- arc-b", rendered)

    def test_violations_block_appended_when_given(self):
        rendered = kb.build_prompt("adr", batch=["arc-a"], violations=["示例违规一条"])
        self.assertIn("上轮校验违规", rendered)
        self.assertIn("- 示例违规一条", rendered)


if __name__ == "__main__":
    unittest.main()
