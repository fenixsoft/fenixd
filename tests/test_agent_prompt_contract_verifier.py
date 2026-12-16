"""agents/verifier.md（验证者 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
status / kind 枚举值、状态字符串、章节主题关键词。覆盖角色、真实环境、
点击遍历、执行场景、选择器实测、进度文件、报告文件、结果文件、清理各段。
提示词重排结构或改写措辞时，本测试应不修改即通过；只有契约本身变化
（字段、枚举、占位符、示例路径、阈值）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_verifier.py
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "verifier.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders）
KNOWN_PLACEHOLDERS = {
    "{spec_name}", "{spec_dir}", "{scenarios_path}",
    "{result_path}", "{report_path}", "{progress_path}",
}
# 场景状态枚举（report.json scenarios[].status）
STATUS_ENUM = ("pass", "fail", "error", "warning")
# 场景类型枚举（report.json scenarios[].kind，透传自场景定义）
KIND_ENUM = ("web", "cli", "api")
# report.json 顶层键
REPORT_TOP_KEYS = ("spec", "timestamp", "summary", "scenarios")
# report.json summary 计数键
SUMMARY_KEYS = ("total", "passed", "warnings", "failed", "errors")
# report.json 场景条目键
SCENARIO_KEYS = ("scenario_id", "kind", "description", "status",
                 "assertion_results", "screenshots")


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _json_blocks(text: str) -> list:
    return re.findall(r"```\n(.*?)\n\s*```", text, flags=re.S)


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：真实环境独立验证，不改 .fenix/STATE.md。"""

    ANCHORS = (
        "Fenix Verifier Agent",   # 角色名
        "{spec_dir}",             # 被验证的 SPEC 目录
        ".fenix/STATE.md",        # 只读边界
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")

    def test_no_unknown_snake_case_placeholder(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found - KNOWN_PLACEHOLDERS, set(),
                         f"模板含未知占位符: {sorted(found - KNOWN_PLACEHOLDERS)}")


class TestRealEnvironment(_AnchorCase):
    """真实环境：真实运行时、playwright-cli、CLI/API 真实执行、代码分析即失败。"""

    ANCHORS = (
        "playwright-cli",        # 浏览器测试工具
        "真实运行时",            # 测试环境
        "代码分析",              # 仅靠代码分析 = 失败
        "命令",                  # CLI 交付真实执行
        "端点",                  # API 交付真实请求
        "启动",                  # 无法启动被测项目按失败上报
    )


class TestClickThrough(_AnchorCase):
    """点击遍历：遍历每个主要界面、可交互元素、可见结果、BLOCKING BUG。"""

    ANCHORS = (
        "点击遍历被测应用的每个主要界面",
        "按钮、输入框、表单、开关",
        "BLOCKING BUG",
        "可见结果",
        "截图",                  # web 证据形态
        "命令输出",              # CLI 证据形态
        "HTTP 响应体",           # API 证据形态
    )


class TestExecuteScenarios(_AnchorCase):
    """执行场景：playwright-cli 动作、CLI/API 无截图合法、边界情况。"""

    ANCHORS = (
        "navigate", "click", "type", "scroll",   # playwright-cli 动作名
        "无截图",                                 # CLI/API 无截图合法
        "空输入", "超长输入", "窗口缩放", "快速连点",  # 边界情况清单
    )


class TestSelectorRule(_AnchorCase):
    """选择器实测：断言选择器先经 playwright 实测 DOM，不凭训练知识。"""

    ANCHORS = (
        "test_scenarios.json",
        "element_visible", "text_contains", "attribute_match",
        "实测 DOM",
        "训练知识",
        "框架类名",
        ".ant-collapse-content",   # antd 旧类名
        ".ant-collapse-body",      # antd v6 新类名
        ".ant-collapse-panel",     # antd v6 新类名
        "antd v6",
    )


class TestProgressFile(_AnchorCase):
    """进度文件：{progress_path}，total / done / current 三键。"""

    ANCHORS = (
        "{progress_path}",
        '"total"', '"done"', '"current"',
        "初始化",
    )

    def test_progress_format_is_three_keys(self):
        text = _load()
        m = re.search(r'\{"total": N, "done": D, "current": "场景描述"\}', text)
        self.assertIsNotNone(m, "进度文件格式示例 total/done/current 缺失")


class TestReportFile(_AnchorCase):
    """报告文件：verification-report.md + {report_path}（report.json）结构。"""

    ANCHORS = (
        "{spec_dir}/verification-report.md",
        "{report_path}",
        "report.json",
        "Dashboard",
    )

    def setUp(self):
        self.text = _load()
        blocks = _json_blocks(self.text)
        self.assertEqual(len(blocks), 1, "应恰有一个 report.json 结构示例块")
        keys = re.findall(r'"([a-z_]+)":', blocks[0])
        self.keys = set(keys)

    def test_report_top_level_keys(self):
        for key in REPORT_TOP_KEYS:
            self.assertIn(key, self.keys, f"report.json 示例缺顶层键: {key}")

    def test_report_summary_keys(self):
        for key in SUMMARY_KEYS:
            self.assertIn(key, self.keys, f"report.json 示例 summary 缺键: {key}")

    def test_report_scenario_keys(self):
        for key in SCENARIO_KEYS:
            self.assertIn(key, self.keys, f"report.json 示例场景条目缺键: {key}")

    def test_report_enums_in_template(self):
        block = _json_blocks(self.text)[0]
        self.assertIn(" | ".join(STATUS_ENUM), block)
        self.assertIn(" | ".join(KIND_ENUM), block)
        self.assertIn("{spec_name}", block)
        self.assertIn("ISO8601", block)

    def test_kind_passthrough_from_scenarios(self):
        """kind 透传自场景定义 {scenarios_path}。"""
        self.assertIn("{scenarios_path}", self.text)

    def test_every_status_has_definition(self):
        for s in STATUS_ENUM:
            self.assertRegex(self.text, rf"(?m)^\s*-\s*`?{s}`?\s*[=＝:：]",
                             f"status `{s}` 缺判定说明")


class TestResultFile(_AnchorCase):
    """结果文件：{result_path}，verified / bug-found 两态，覆盖 dispatched 预写。"""

    ANCHORS = (
        "{result_path}",
        ".fenix-run-result.json",
        "dispatched",
        "worktree",
    )

    def test_verified_shape(self):
        self.assertIn('{"status":"verified","spec":"{spec_name}","bugs":[]}', _load())

    def test_bug_found_shape(self):
        self.assertIn('{"status":"bug-found","spec":"{spec_name}","bugs":[', _load())


class TestCleanup(_AnchorCase):
    """清理：删临时目录 / 进程 / 脚本，保留报告与结果文件，不删项目文件。"""

    ANCHORS = (
        "/tmp/fenix-verify-*",
        "/tmp/verify-*",
        "mock",
        "被测项目",
    )

    def test_retained_artifacts_listed_after_cleanup(self):
        """清理段必须列出保留的四个产物占位符。"""
        text = _load()
        tail = text[text.index("/tmp/fenix-verify-*"):]
        for token in ("verification-report.md", "{report_path}",
                      "{result_path}", "{progress_path}"):
            self.assertIn(token, tail, f"清理段未列出保留产物: {token}")


class TestSectionOrder(unittest.TestCase):
    """结构顺序：结果文件契约在清理规则之前（清理是最后一步）。"""

    def test_result_file_before_cleanup(self):
        text = _load()
        self.assertLess(text.index("{result_path}"), text.index("/tmp/fenix-verify-*"))


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "CRITICAL", "IMPORTANT")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")


if __name__ == "__main__":
    unittest.main()
