"""docs-sync-gates 提示词守卫测试。

两个独立扫描面（design D5）：

1. **锚点组断言**：只读文件断言三生效点的稳定语义短语——SKILL 起草义务条目、
   spec-review 评审核查项、prompt_builder 注入哨兵短语。不 import / 不构造运行
   时对象，故对提示词措辞回归提供最小但确定性的防漂移；任一片语被移除或改写即
   测试红，失败消息列出期望锚点。
2. **条件注入行为**：临时项目根构造最小 PromptBuilder，验证
   ``scripts/docs_lint.py`` 在场注入、缺席零注入（空串，逐字节不变）。
"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent_runner.prompt_builder import PromptBuilder

ROOT = Path(__file__).resolve().parent.parent

# 三生效点锚点（design D5：取条目中最稳定的语义短语，非整句）
SKILL_ANCHORS = (
    "涉及帮助文档或知识面的 SPEC 必须认真填写 `## Docs Impact` 声明块",
    "`no_impact` 也必须落字",
    "tasks 必须拆出对应文档",
    "格式契约见 docs-impact-declaration SPEC",
    "任务行 MUST 指向 `/fenix-docs`",  # 2026-12-18 写作入口 skill 接线
)
SPEC_REVIEW_ANCHORS = (
    "注册日期晚于 `DOCS_IMPACT_CUTOFF`",
    "`## Docs Impact` 声明块存在且所列路径真实存在",
    "声明与 tasks 一致",
    "早于 `DOCS_IMPACT_CUTOFF`",
    "机制性缺失",
    "须指向 `/fenix-docs` 写作入口 skill",  # 2026-12-18 写作入口 skill 接线
)
PROMPT_BUILDER_ANCHORS = (
    "帮助文档自检",
    "python3 scripts/docs_lint.py",
    "非零退出不得收工",
    "写作标准以 `/fenix-docs` skill 为准",  # 2026-12-18 写作入口 skill 接线
    "英文稿**同批交付**",
    "scripts/gen_help_manifest.py",
)

# 注入哨兵短语（行为用例与锚点用例共用，单一来源）
SENTINEL = PROMPT_BUILDER_ANCHORS[0]


def _read_normalized(rel_path: str) -> str:
    """读取文本并折叠空白：锚点可跨源码换行/缩进，比较时不敏感空白形态。"""
    text = (ROOT / rel_path).read_text(encoding="utf-8")
    return " ".join(text.split())


class _AnchorAssertions(unittest.TestCase):
    def assert_anchors(self, rel_path: str, anchors) -> None:
        haystack = _read_normalized(rel_path)
        missing = [anchor for anchor in anchors if anchor not in haystack]
        self.assertFalse(
            missing,
            msg=(
                f"{rel_path} 缺少期望锚点 {missing!r}；"
                "anchor 漂移会让对应生效点失守（design D5）。"
            ),
        )


class TestAnchorGroups(_AnchorAssertions):
    """5.1 三锚点组断言（独立扫描面：只读文件，不构造运行时对象）。"""

    def test_skill_drafting_obligation(self):
        """起草义务条目锚点：docs-map / no_impact 落字 / 声明→tasks 联动 / 契约引用。"""
        self.assert_anchors("skills/fenix-new/SKILL.md", SKILL_ANCHORS)

    def test_spec_review_check(self):
        """评审核查项锚点：截止常量、路径真实、声明↔tasks 一致、豁免与处置。"""
        self.assert_anchors("agents/spec-review.md", SPEC_REVIEW_ANCHORS)

    def test_prompt_builder_sentinel(self):
        """收尾注入哨兵短语：标题哨兵、命令、强制措辞。"""
        self.assert_anchors("core/agent_runner/prompt_builder.py", PROMPT_BUILDER_ANCHORS)


class TestDocsLintInjection(_AnchorAssertions):
    """5.2 条件注入行为：临时项目根在有/无 docs_lint.py 两态。"""

    def _builder(self, root) -> PromptBuilder:
        return PromptBuilder(SimpleNamespace(project_root=root))

    def test_absent_script_zero_injection(self):
        """脚本缺席：返回空串（与未注入逐字节一致，收尾 prompt 不变）。"""
        with tempfile.TemporaryDirectory() as tmp:
            section = self._builder(Path(tmp))._docs_lint_section()
        self.assertEqual(section, "")
        self.assertEqual(section.encode("utf-8"), b"")

    def test_present_script_injects(self):
        """脚本在场：注入自检条目（哨兵 + 命令 + 非零不得收工）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "docs_lint.py").write_text("", encoding="utf-8")
            section = self._builder(root)._docs_lint_section()
        self.assertIn(SENTINEL, section)
        self.assertIn("python3 scripts/docs_lint.py", section)
        self.assertIn("非零退出不得收工", section)
        self.assertIn("quality-gates.json", section)
        self.assertIn("不是** `quality-gates.json` 的 gate-id", section)

    def test_project_root_str_accepted(self):
        """project_root 为字符串（测试/异常构建路径）时同判定，不依赖 cwd。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "docs_lint.py").write_text("", encoding="utf-8")
            section = self._builder(str(root))._docs_lint_section()
        self.assertIn(SENTINEL, section)

    def test_injection_stable_across_rebuild(self):
        """同一在场态重复构建逐字节稳定（防条件注入引入非确定内容）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "docs_lint.py").write_text("", encoding="utf-8")
            first = self._builder(root)._docs_lint_section()
            second = self._builder(root)._docs_lint_section()
        self.assertEqual(first.encode("utf-8"), second.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
