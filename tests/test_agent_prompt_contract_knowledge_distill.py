"""agents/knowledge-distill.md 提示词契约测试。

该文件由 core/knowledge.load_distill_prompt 读原文，两种拼装方式都不做占位符
替换，模板里出现的任何 {{键}} 都会原样发给 agent：
- build_distill_prompt：模板全文 + 置底的「## 本次任务（动态段）」（SPEC 蒸馏轮）；
- build_inbox_fold_prompt：置顶的「## 本轮模式：inbox 折叠前置段」+ 模板全文（折叠轮）。

本测试锁定与措辞无关的稳定 token（路径、模板行、表头、marker 字段、数字阈值、
章节主题词），并与 core 常量交叉核对（表头、行数上限、收尾标记、ADR 正文切分点）。
提示词改写措辞时不应需要修改本文件。

unittest 风格，读原文断言；另经 core 两种拼装各渲染一遍，核对模板位置、无残留
占位符，以及折叠动态段点名的模板章节确实存在。
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import knowledge as k  # noqa: E402
from core.i18n import t  # noqa: E402

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "knowledge-distill.md"
TEXT = PROMPT_PATH.read_text(encoding="utf-8")

# build_distill_prompt / build_inbox_fold_prompt 不做占位符替换：登记键集合为空，
# 模板不得含任何 {{键}}。
REGISTERED_KEYS: set[str] = set()

# 与措辞无关的稳定锚点： (名称, 正则)。全部须在原文命中。
ANCHORS = [
    # 路径与目录
    ("真相源目录", r"spec/knowledge/"),
    ("能力页目录", r"spec/knowledge/domains/<域>/<能力>\.md"),
    ("域导航页文件名", r"`_domain\.md`"),
    ("真相源总目录", r"spec/knowledge/index\.md"),
    ("README 骨架", r"README\.md"),
    ("候选区目录", r"_inbox/"),
    ("候选溯源保留区", r"`done/`"),
    ("SPEC 两态目录 changes", r"spec/changes/<SPEC名>/"),
    ("SPEC 两态目录 archive", r"spec/archive/<"),
    ("SPEC 输入 delta 文件", r"specs/<capability>/spec\.md"),
    ("SPEC 输入摘要文件", r"proposal\.md"),
    ("SPEC 输入设计文件", r"design\.md"),
    ("设计决策段", r"## Decisions"),
    # delta 三节
    ("delta·ADDED", r"## ADDED Requirements"),
    ("delta·MODIFIED", r"## MODIFIED Requirements"),
    ("delta·REMOVED", r"## REMOVED Requirements"),
    # 能力页模板行（围栏块内逐字）
    ("页面模板 H1", r"# <能力名（项目 locale 语言）>"),
    ("marker 示例首行", r"<!-- knowledge: capability=<能力kebab名> rev=<整数>"),
    ("marker 示例 sources", r"sources=spec/changes/<SPEC名1>\[,spec/changes/<SPEC名2>\.\.\.\] -->"),
    ("页面模板 规则段", r"^## 规则$"),
    ("页面模板 关键行为段", r"^## 关键行为$"),
    ("页面模板 溯源段", r"^## 溯源$"),
    ("溯源行示例", r"- <日期> <SPEC名>（spec/changes/<SPEC名>/）："),
    ("marker rev 字段", r"rev="),
    ("marker sources 字段", r"sources"),
    ("marker 分片字段", r"part=2"),
    ("从页 H1", r"（续 N）"),
    ("代码锚点段标题", r"## 代码锚点"),
    ("无实现载体占位", r"无独立实现载体"),
    # 导航层模板行
    ("index 标题", r"# 知识真相源"),
    ("盖戳行前缀", r"> 最后更新："),
    ("时间格式", r"YYYY-MM-DD HH:MM"),
    ("能力页三列表头", r"\| 能力页 \| 简介 \| 更新时间 \|"),
    # index 能力域表头：五列（含编号首列），与 core.knowledge._INDEX_TABLE_HEADER 一致
    ("能力域表头", r"\| 编号 \| 能力域 \| 简介 \| 能力数量 \| 更新时间 \|"),
    # ADR 模板行
    ("ADR 文件名形态", r"ADR-NNN-<标题>\.md"),
    ("ADR 模板 H1", r"# ADR-NNN：<标题>"),
    ("ADR 头部 date", r"^date: <YYYY-MM-DD>$"),
    ("ADR 头部 status", r"^status: accepted$"),
    ("ADR 三段·Context", r"^## Context$"),
    ("ADR 三段·Decision", r"^## Decision$"),
    ("ADR 三段·Consequences", r"^## Consequences$"),
    ("ADR superseded 状态", r"status: superseded"),
    ("ADR Superseded by 行", r"Superseded by: ADR-NNN"),
    ("ADR 索引表头", r"\| 编号 \| 状态 \| 摘要 \|"),
    ("ADR 索引文件", r"adr/index\.md"),
    # 数字阈值
    ("150 行上限", r"150 行"),
    ("总结行数建议", r"20 行"),
    # 禁用历史叙述措辞（五词齐备）
    ("禁历史措辞·本 SPEC 新增了", r"本 SPEC 新增了"),
    ("禁历史措辞·修复了", r"修复了"),
    ("禁历史措辞·原先是", r"原先是"),
    ("禁历史措辞·之前", r"之前"),
    ("禁历史措辞·改为", r"改为"),
    ("溯源行纯文本", r"纯文本"),
    ("sources 真实存在", r"真实存在"),
    ("拆主从分片", r"拆主从分片"),
    ("kebab-case", r"kebab"),
    # 收尾标记与校验入口
    ("收尾标记", r"KNOWLEDGE_DISTILL_DONE"),
    ("机器校验入口", r"validate_knowledge"),
    # 章节主题词（折叠动态段按这些名字点名模板段落）
    ("章节·能力页契约", r"能力页契约"),
    ("章节·合并语义", r"合并语义"),
    ("章节·ADR 抽取", r"ADR 抽取"),
    ("章节·首跑自举", r"首跑自举"),
    ("章节·原料缺失降级", r"原料缺失降级"),
    ("章节·完成标准", r"完成标准"),
    ("章节·折叠", r"折叠"),
]

# 改写规则禁止再出现的 token
FORBIDDEN = [
    ("破折号", r"——"),
    ("MUST", r"\bMUST\b"),
    ("（强制）", r"（强制）"),
    ("标签词 铁律/硬约束", r"铁律|硬约束"),
    ("spec 名标签 add-xxx/fix-xxx", r"\b(?:add|evo|fix|move)-[a-z][a-z0-9]*-[a-z0-9-]+"),
]

# 模板内不得出现 markdown 链接形态的 spec/ 路径（校验器按页面相对路径解析必然死链）
FORBIDDEN_LINK_FORM = r"\]\(spec/"

# 折叠动态段（core/knowledge.build_inbox_fold_prompt）点名「对本轮不适用」或
# 「照常约束」的模板段落，模板内须有同名标题。
FOLD_DYNAMIC_REFERENCED_SECTIONS = (
    "合并语义",
    "ADR 抽取",
    "首跑自举",
    "原料缺失降级",
    "完成标准",
    "能力页契约",
)


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{\{(\w+)\}\}", text))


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
        hits = [name for name, pat in FORBIDDEN if re.search(pat, TEXT)]
        self.assertEqual(hits, [], f"提示词含禁用 token: {hits}")

    def test_no_markdown_link_to_spec_paths(self):
        for m in re.finditer(FORBIDDEN_LINK_FORM, TEXT):
            self.fail(f"模板引入 markdown 链接形态的 spec 路径: {m.group(0)}")


class TestCoreConstantsCrossCheck(unittest.TestCase):
    """模板与 core/knowledge.py 校验常量同源：改常量须同步改模板。"""

    def test_domain_table_header_matches_core(self):
        self.assertIn(k._DOMAIN_TABLE_HEADER, TEXT)

    def test_index_table_header_tail_matches_core(self):
        # 表头尾四列与 core 一致（首列「编号」由上方锚点锁定）
        cells = [c.strip() for c in k._INDEX_TABLE_HEADER.strip("|").split("|")]
        self.assertIn("| " + " | ".join(cells[1:]) + " |", TEXT)

    def test_index_title_matches_core(self):
        self.assertIn(f"# {k._INDEX_TITLE}", TEXT)

    def test_page_line_limit_matches_core(self):
        self.assertIn(f"{k.MAX_PAGE_LINES} 行", TEXT)

    def test_done_marker_matches_core(self):
        self.assertIn(k._DISTILL_SUMMARY_MARKER, TEXT)

    def test_adr_body_split_matches_core(self):
        self.assertRegex(TEXT, rf"(?m)^{re.escape(k._ADR_BODY_SPLIT)}$")

    def test_knowledge_dirs_in_template(self):
        for const in (k.KNOWLEDGE_DIR, k.ARCHIVE_DIR, k.CHANGES_DIR, k.INBOX_DIRNAME):
            self.assertIn(const, TEXT)


class TestRenderedByCore(unittest.TestCase):
    """经 core 两种拼装渲染：模板位置正确、无残留占位符、点名章节存在。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_distill_prompt_template_first_dynamic_segment_last(self):
        rendered = k.build_distill_prompt(self.root, ["demo-spec"])
        self.assertTrue(rendered.startswith(TEXT))
        self.assertEqual(_placeholders(rendered), set())
        self.assertNotIn("{{", rendered)
        self.assertIn("## 本次任务（动态段）", rendered)
        self.assertGreater(
            rendered.index("## 本次任务（动态段）"), rendered.index(TEXT)
        )

    def test_fold_prompt_dynamic_segment_first_template_last(self):
        rendered = k.build_inbox_fold_prompt(self.root, "raw-note.md")
        self.assertTrue(rendered.startswith("## 本轮模式：inbox 折叠前置段"))
        # 产物语言注入段殿后（add-locale-driven-artifacts-and-titles 1.3）：
        # 模板全文仍是最后一个内容块，其后只允许追加同款注入段。
        locale_tail = "\n\n" + t("prompt.locale_artifact_language", "zh")
        self.assertTrue(rendered.endswith(TEXT + locale_tail))
        self.assertEqual(_placeholders(rendered), set())
        self.assertNotIn("{{", rendered)

    def test_fold_dynamic_referenced_sections_exist_as_headings(self):
        missing = [
            name
            for name in FOLD_DYNAMIC_REFERENCED_SECTIONS
            if not re.search(rf"(?m)^#{{2,3}} .*{re.escape(name)}", TEXT)
        ]
        self.assertEqual(missing, [], f"折叠动态段点名的模板章节缺失: {missing}")


if __name__ == "__main__":
    unittest.main()
