"""agents/knowledge-audit.md 提示词契约测试。

该文件由 core/knowledge_audit.py 的 PROMPT_PATH 加载、build_audit_prompt 渲染
后发给 audit 语义转写 run。此前没有任何测试锁定其内容（判定：保护不足）。

锚点一律选与措辞无关的稳定 token：占位符（渲染器 _AUDIT_PROMPT_KEYS 的机器
依赖）、机器可读裁决串 ``AUDIT_VERDICT: no-conflict``、路径、数字阈值
（LINE_CAP）、章节主题关键词。改写提示词措辞时本测试必须不修改即通过；
只有契约本身变化（占位符改名、裁决串变更、行数上限调整）才允许改这里。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROMPT_PATH = REPO_ROOT / "agents" / "knowledge-audit.md"

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
# build_audit_prompt 的 _AUDIT_PROMPT_KEY_RE 只认 \w+ 键；模板里出现任何
# 未登记的 {{键}} 都会触发「模板残缺」WARNING（fail-open 原样保留）。
EXPECTED_PLACEHOLDER_KEYS = frozenset({"FINDING_KIND", "CONTEXT_A", "CONTEXT_B"})

# 与措辞无关的在场锚点：(说明, 必须出现的 token)
ANCHORS = (
    ("占位符：疑点类别", "{{FINDING_KIND}}"),
    ("占位符：上下文甲", "{{CONTEXT_A}}"),
    ("占位符：上下文乙", "{{CONTEXT_B}}"),
    ("机器可读裁决串", "AUDIT_VERDICT: no-conflict"),
    ("车道名（既有测试以「定向转写」识别本提示词）", "定向转写"),
    ("蒸馏契约文件引用", "agents/knowledge-distill.md"),
    ("合并语义 ADDED", "ADDED"),
    ("合并语义 MODIFIED", "MODIFIED"),
    ("合并语义 REMOVED", "REMOVED"),
    ("marker 字段", "marker"),
    ("marker sources 字段", "sources"),
    ("marker rev 递增", "rev"),
    ("溯源段", "溯源"),
    ("真相源目录", "spec/knowledge/"),
    ("归档目录（sources 指向）", "spec/archive/"),
    ("单页行数上限", "150"),
    ("分支主题：矛盾", "矛盾"),
    ("分支主题：跨页重复", "重复"),
    ("重复处置：改为引用", "引用"),
    ("改写后自查", "自查"),
    ("git 操作纪律", "git"),
    ("改写动作", "重写"),
)

# 不得再出现的措辞（统一格式与语言风格的硬性要求）
FORBIDDEN = (
    ("破折号", "——"),
    ("英文强度词", "MUST"),
    ("强制括注", "（强制）"),
    ("SPEC 名标签", r"\b(?:add|evo|fix|move)-[a-z][a-z0-9-]*"),
)

# 文件职责单一（对一处疑点做定向重写），不允许为套模板膨胀
MAX_LINES = 40


def _text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _lines() -> list[str]:
    return _text().splitlines()


class TestKnowledgeAuditPromptContract(unittest.TestCase):
    def test_all_anchor_tokens_present(self):
        """全部锚点 token 在场（锚点数 ≥ 12 是保护下限）。"""
        self.assertGreaterEqual(len(ANCHORS), 12)
        text = _text()
        missing = [label for label, token in ANCHORS if token not in text]
        self.assertEqual(missing, [], f"knowledge-audit.md 缺少锚点：{missing}")

    def test_placeholder_keys_match_renderer(self):
        """模板占位符键集合与渲染器 _AUDIT_PROMPT_KEYS 完全一致，且各出现一次。"""
        from core import knowledge_audit as ka

        keys = _PLACEHOLDER_RE.findall(_text())
        self.assertEqual(set(keys), set(ka._AUDIT_PROMPT_KEYS))
        self.assertEqual(set(keys), set(EXPECTED_PLACEHOLDER_KEYS))
        for key in EXPECTED_PLACEHOLDER_KEYS:
            self.assertEqual(keys.count(key), 1, f"占位符 {{{{{key}}}}} 须恰好出现一次")

    def test_context_placeholders_each_on_own_line_in_order(self):
        """{{CONTEXT_*}} 各独占一行：注入段以「### 页面甲」三级标题开头，
        必须落在行首才能被识别为标题；类别行在前、甲在乙前。"""
        lines = _lines()
        for key in ("CONTEXT_A", "CONTEXT_B"):
            own = [i for i, ln in enumerate(lines) if ln.strip() == "{{" + key + "}}"]
            self.assertEqual(len(own), 1, f"{{{{{key}}}}} 须独占一行")
        pos = {k: next(i for i, ln in enumerate(lines) if ln.strip() == "{{" + k + "}}")
               for k in ("CONTEXT_A", "CONTEXT_B")}
        kind_pos = next(i for i, ln in enumerate(lines) if "{{FINDING_KIND}}" in ln)
        self.assertLess(kind_pos, pos["CONTEXT_A"])
        self.assertLess(pos["CONTEXT_A"], pos["CONTEXT_B"])

    def test_single_h1_title(self):
        """有且仅有一个一级标题（车道名），且不含 SPEC 名标签。"""
        h1 = [ln for ln in _lines() if ln.startswith("# ")]
        self.assertEqual(len(h1), 1, f"须恰有一个 H1：{h1}")
        for label, pat in FORBIDDEN:
            self.assertIsNone(re.search(pat, h1[0]), f"H1 含{label}：{h1[0]!r}")

    def test_no_forbidden_wording(self):
        """不得再出现破折号、MUST、强制括注、SPEC 名标签。"""
        text = _text()
        for label, pat in FORBIDDEN:
            m = re.search(pat, text)
            self.assertIsNone(m, f"仍含{label}：{m.group(0) if m else pat!r}")

    def test_stays_compact(self):
        """文件职责单一，行数不膨胀。"""
        self.assertLessEqual(len(_lines()), MAX_LINES)

    def test_line_cap_matches_renderer_constant(self):
        """提示词声明的单页行数上限与 core/knowledge_audit.LINE_CAP 同值。"""
        from core import knowledge_audit as ka

        self.assertIn(f"{ka.LINE_CAP} 行", _text())

    def test_renders_through_core_without_residual_placeholders(self):
        """经 build_audit_prompt 渲染：占位符全部替换、注入上下文落地、车道名
        与类别值在场（既有 run_audit 测试以这些子串路由 spawn 替身）。"""
        from core import knowledge_audit as ka

        self.assertEqual(ka.PROMPT_PATH.resolve(), PROMPT_PATH.resolve())
        for kind in ("contradiction", "duplicate"):
            rendered = ka.build_audit_prompt(kind, "CTX-甲-<page>", "CTX-乙-<page>")
            self.assertNotIn("{{", rendered)
            self.assertNotIn("}}", rendered)
            self.assertIn("CTX-甲-<page>", rendered)
            self.assertIn("CTX-乙-<page>", rendered)
            self.assertIn(kind, rendered)
            self.assertIn("AUDIT_VERDICT: no-conflict", rendered)
            self.assertIn("定向转写", rendered)

    def test_verdict_line_separate_from_rewrite_contract(self):
        """裁决串只出现在「判无矛盾」分支（零改动收场），该行不得同时承载
        改写分支的契约 token（合并语义 / rev 递增），防两个分支混为一条。"""
        hits = [ln for ln in _lines() if "AUDIT_VERDICT: no-conflict" in ln]
        self.assertEqual(len(hits), 1, f"裁决串须恰好出现一行：{hits}")
        for rewrite_token in ("ADDED", "MODIFIED", "REMOVED", "rev"):
            self.assertNotIn(rewrite_token, hits[0])


if __name__ == "__main__":
    unittest.main()
