"""agents/knowledge-prehistoric.md 提示词契约测试。

该文件由 core/knowledge_backfill.build_prehistoric_prompt 读取并替换占位符后
发给史前复原 run。本测试锁定与措辞无关的稳定 token（占位符、路径、marker
与溯源行格式串、表格列名、数字阈值、章节主题词），提示词改写措辞时不应
需要修改本文件。

unittest 风格，读原文断言；另经 core 渲染一遍，核对占位符全部被替换、动态
段落在文末。
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import knowledge_backfill as kb  # noqa: E402

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "knowledge-prehistoric.md"
TEXT = PROMPT_PATH.read_text(encoding="utf-8")

# build_prehistoric_prompt 登记的全部占位键（core/knowledge_backfill.py values）
REGISTERED_KEYS = {
    "UNTIL_DATE",
    "FIRST_REF",
    "PREHISTORIC_JSON_PATH",
    "COVERED_CAPS",
    "VIOLATIONS_BLOCK",
    "NOW_LOCAL",
    "NOW_TZ",
}

# 与措辞无关的稳定锚点： (名称, 正则)。全部须在原文命中。
ANCHORS = [
    # 占位符（由 core 渲染）
    ("UNTIL_DATE", r"\{\{UNTIL_DATE\}\}"),
    ("FIRST_REF", r"\{\{FIRST_REF\}\}"),
    ("PREHISTORIC_JSON_PATH", r"\{\{PREHISTORIC_JSON_PATH\}\}"),
    ("COVERED_CAPS", r"\{\{COVERED_CAPS\}\}"),
    ("VIOLATIONS_BLOCK", r"\{\{VIOLATIONS_BLOCK\}\}"),
    ("NOW_LOCAL", r"\{\{NOW_LOCAL\}\}"),
    ("NOW_TZ", r"\{\{NOW_TZ\}\}"),
    # 路径与输入命令
    ("core/ 顶层模块", r"`core/`"),
    ("能力页目录", r"spec/knowledge/domains/<域>/<能力>\.md"),
    ("域导航页文件名", r"`_domain\.md`"),
    ("真相源总目录", r"spec/knowledge/index\.md"),
    ("git log 命令", r"git log --reverse --format='%ad %s' --date=short --until=\{\{UNTIL_DATE\}\} HEAD"),
    ("不要 git commit", r"git commit"),
    # marker 与溯源行格式串
    ("marker 示例", r"<!-- knowledge: capability=<能力名> rev=1 origin=prehistoric sources=git:\{\{FIRST_REF\}\}-\.\.\{\{UNTIL_DATE\}\} -->"),
    ("origin=prehistoric", r"origin=prehistoric"),
    ("git 锚点形态", r"git:\{\{FIRST_REF\}\}-\.\.\{\{UNTIL_DATE\}\}"),
    ("rev=1", r"rev=1"),
    ("史前复原溯源行", r"- \{\{UNTIL_DATE\}\} 史前复原（git:\{\{FIRST_REF\}\}-\.\.\{\{UNTIL_DATE\}\}）：迁移期已存在的基础规则"),
    # 清单 JSON 字段
    ("capability 字段", r'"capability"'),
    ("domain 字段", r'"domain"'),
    ("baseline 字段", r'"baseline"'),
    # markdown 模板行
    ("盖戳行", r"> 最后更新：\{\{NOW_LOCAL\}\} \{\{NOW_TZ\}\}"),
    ("能力页三列表头", r"\| 能力页 \| 简介 \| 更新时间 \|"),
    # index 能力域表头：五列（含编号首列），与 core.knowledge._INDEX_TABLE_HEADER 一致
    ("能力域表头", r"\| 编号 \| 能力域 \| 简介 \| 能力数量 \| 更新时间 \|"),
    # 数字阈值
    ("150 行上限", r"150 行"),
    # 禁用词清单（五词齐备）
    ("禁历史措辞·曾经", r"曾经"),
    ("禁历史措辞·后来", r"后来"),
    ("禁历史措辞·当时", r"当时"),
    ("禁历史措辞·最初", r"最初"),
    ("禁历史措辞·迁移前", r"迁移前"),
    # 章节主题词
    ("章节·输入", r"^## 输入"),
    ("章节·产出", r"^## 产出"),
    ("章节·覆盖清单", r"^## 归档链已覆盖能力全集"),
    ("章节·自查", r"自查"),
    # 术语（任务固有名词）
    ("术语·链头", r"链头"),
    ("术语·聚合", r"聚合"),
    ("术语·求差", r"求差"),
]

# 改写规则禁止再出现的 token
FORBIDDEN = [
    ("破折号", r"——"),
    ("MUST", r"\bMUST\b"),
    ("（强制）", r"（强制）"),
    ("spec 名标签 add-xxx/fix-xxx", r"\b(?:add|fix)-[a-z][a-z0-9]*-[a-z0-9-]+"),
]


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

    def test_violations_block_is_trailing_dynamic_segment(self):
        """{{VIOLATIONS_BLOCK}} 是文末动态段：须为最后一个非空行。"""
        body = [ln for ln in TEXT.splitlines() if ln.strip()]
        self.assertEqual(body[-1].strip(), "{{VIOLATIONS_BLOCK}}")

    def test_covered_caps_before_violations_block(self):
        """覆盖清单占位在违规反馈段之前（文中「见下方」指向成立）。"""
        self.assertLess(TEXT.index("{{COVERED_CAPS}}"), TEXT.index("{{VIOLATIONS_BLOCK}}"))


class TestRenderedByCore(unittest.TestCase):
    """经 build_prehistoric_prompt 渲染：占位符全部替换、动态段注入。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # 非 git 目录：FIRST_REF 回退占位文案，不依赖仓库状态
        self.rendered = kb.build_prehistoric_prompt(
            Path(self.tmp.name), covered_caps=["cap-b", "cap-a"]
        )

    def test_no_residual_placeholders(self):
        self.assertEqual(_placeholders(self.rendered), set())

    def test_values_injected(self):
        self.assertIn(kb.PREHISTORIC_UNTIL, self.rendered)
        self.assertIn(kb.PREHISTORIC_JSON_RELPATH, self.rendered)
        self.assertIn("- cap-a\n- cap-b", self.rendered)  # 排序后的覆盖清单
        self.assertNotIn("{{", self.rendered)

    def test_now_stamp_rendered_in_stamp_line(self):
        # 盖戳行：本地时间 + 时区后缀
        self.assertRegex(self.rendered, r"> 最后更新：\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC[+-]\d{1,2}(?::\d{2})?")

    def test_git_anchor_rendered_in_marker(self):
        # FIRST_REF 在非 git 目录回退占位文案；截止日期来自 PREHISTORIC_UNTIL
        self.assertRegex(
            self.rendered,
            r"<!-- knowledge: capability=<能力名> rev=1 origin=prehistoric "
            r"sources=git:.+-\.\." + re.escape(kb.PREHISTORIC_UNTIL) + r" -->",
        )


if __name__ == "__main__":
    unittest.main()
