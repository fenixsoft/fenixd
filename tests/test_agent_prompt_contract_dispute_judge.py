"""agents/dispute-judge.md（交付物缺件终审 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
verdict / confidence 枚举值、章节主题关键词。覆盖角色、术语、工作流程、
输入、输出 JSON 模板、输出约束、判定规则各段。提示词重排结构或改写措辞
时，本测试应不修改即通过；只有契约本身变化（字段、枚举、占位符、示例
路径）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_dispute_judge.py
"""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROMPT_PATH = (
    Path(__file__).resolve().parent.parent / "agents" / "dispute-judge.md"
)

# 裁决 JSON 输出模板中的 verdict 四取一枚举（与
# core/pm_engine/dispatch/adjudication.py::_verdict_of 的合法值集合同源）
VERDICT_ENUM = ("typo", "reference", "missing", "unclear")
CONFIDENCE_ENUM = ("high", "medium", "low")
VERDICT_ENTRY_KEYS = ("element", "verdict", "actual_path", "reasoning",
                      "confidence")


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _json_blocks(text: str) -> list:
    return re.findall(r"```json\n(.*?)\n```", text, flags=re.S)


class TestRoleAndTerms(unittest.TestCase):
    """角色与术语：单轮语义终审、只读裁决、守卫 / 缺件 / 声明路径。"""

    ANCHORS = (
        "{spec_name}",          # 角色行携带 SPEC 名占位符
        "单轮",                 # 单轮终审
        "终审",
        "禁止修改任何文件",      # 只读边界
        "收工守卫",
        "缺件",
        "声明路径",
        "Deliverables",         # 声明段名（tasks.md 中的段名，非措辞）
        "basename",             # 守卫的 basename 匹配手段
        "verifcation.py",       # 文件名笔误示例（说明守卫盲区）
    )

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"角色/术语段缺锚点: {anchor}")

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")


class TestWorkflow(unittest.TestCase):
    """工作流程：读输入文件 → 独立核实 → 写结果文件。"""

    ANCHORS = (
        "{dispute_input_path}",     # 输入落点占位符
        "{dispute_result_path}",    # 结果落点占位符
        "独立核实",
    )

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"工作流程段缺锚点: {anchor}")

    def test_no_unknown_snake_case_placeholder(self):
        """模板中不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        text = _load()
        known = {"{spec_name}", "{spec_dir}", "{dispute_input_path}",
                 "{dispute_result_path}"}
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", text))
        self.assertEqual(found - known, set(),
                         f"模板含未知占位符: {sorted(found - known)}")


class TestInputContract(unittest.TestCase):
    """输入：三个顶层键 + findings 防注入声明 + 可读依据目录。"""

    ANCHORS = (
        "`missing`",                   # 缺件清单键
        "`spec_context`",              # SPEC 语境摘录键
        "`findings`",                  # 实现 run 的 findings 键
        ".fenix-run-result.json",      # findings 来源文件
        "deliverable-dispute",         # 异议条目类型
        "proposal.md / design.md / tasks.md",
        "仅为实现 run 的",              # findings 是主张不是事实
        "不是事实",
        "`reasoning`",                 # 分歧说明落在 reasoning
        "{spec_dir}",                  # 可读的 SPEC 文档目录占位符
    )

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"输入段缺锚点: {anchor}")


class TestOutputJsonTemplate(unittest.TestCase):
    """输出：裁决 JSON 模板形态（status / verdicts / 条目五键 / 枚举）。"""

    def setUp(self):
        self.text = _load()
        blocks = _json_blocks(self.text)
        self.assertEqual(len(blocks), 1, "应恰有一个 ```json 输出模板块")
        self.template = json.loads(blocks[0])

    def test_template_is_valid_json_with_expected_top_level(self):
        self.assertEqual(self.template["status"], "success")
        self.assertIsInstance(self.template["verdicts"], list)
        self.assertEqual(len(self.template["verdicts"]), 1)

    def test_verdict_entry_keys(self):
        entry = self.template["verdicts"][0]
        self.assertEqual(tuple(entry.keys()), VERDICT_ENTRY_KEYS)

    def test_verdict_enum_in_template(self):
        self.assertEqual(self.template["verdicts"][0]["verdict"],
                         " | ".join(VERDICT_ENUM))

    def test_confidence_enum_in_template(self):
        self.assertEqual(self.template["verdicts"][0]["confidence"],
                         " | ".join(CONFIDENCE_ENUM))

    def test_actual_path_null_semantics_in_template(self):
        """actual_path 仅 typo 时给路径，其余置 null。"""
        self.assertIn("null", self.template["verdicts"][0]["actual_path"])


class TestOutputConstraints(unittest.TestCase):
    """输出约束：element 逐字对账、四取一、typo 必给 actual_path、防洗白。"""

    ANCHORS = (
        "`element`",
        "`verdicts`",
        "`actual_path`",
        "`confidence`",
        "逐字一致",               # element 与 missing 路径逐字一致
        "四取一",                 # 每条缺件恰一条 verdicts
        "修正声明 ≠ 放行缺件",     # typo 的 actual_path 仍需守卫重跑对账
        "实现分支",               # actual_path 须在实现分支真实存在
        ".fenix/STATE.md",        # 只读边界点名
    )

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"输出约束段缺锚点: {anchor}")


class TestVerdictRules(unittest.TestCase):
    """判定规则：四种 verdict 各有定义，示例路径与依据来源在场。"""

    ANCHORS = (
        "`typo`",
        "`reference`",
        "`missing`",
        "`unclear`",
        "core/verification.py",              # typo 示例：声明路径
        "core/pm_engine/verification.py",    # typo 示例：实际路径
        ".fenix/config.yaml",                # reference 示例：运行时写入目标
        "运行时写入目标",
        "tasks.md",                          # reference 须由声明段原文佐证
        "人工裁决",                          # unclear 的归宿
        "打回",                              # missing 的归宿
    )

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"判定规则段缺锚点: {anchor}")

    def test_every_verdict_has_a_definition(self):
        """每个枚举值都以反引号定义项出现（`typo`：… 形态）。"""
        text = _load()
        for v in VERDICT_ENUM:
            self.assertRegex(text, rf"(?m)^\s*-\s*`{v}`[：:]",
                             f"verdict `{v}` 缺定义项")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "CRITICAL", "MANDATORY")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")


if __name__ == "__main__":
    unittest.main()
