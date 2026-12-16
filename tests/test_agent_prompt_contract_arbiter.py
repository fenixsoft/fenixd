"""agents/arbiter.md（Arbiter 全局决策者 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
枚举值、字段名、数字阈值、章节主题词。覆盖角色与术语、输入（触发信号与
处置链转单上下文）、工作流程、红线、许可清单、处置模式注入段、救回动作
鉴定要点、框架缺口上报、调查报告 JSON 模板、summary 五段模板、resolved
硬门、边界各段，并锁定段落先后与围栏配对。提示词重排结构或改写措辞时，
本测试应不修改即通过；只有契约本身变化（字段、枚举、占位符、路径、
标题模板）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_arbiter.py
"""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "arbiter.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders
# 的 arbiter 分支）。模板不得引入清单之外的 {snake_case} 占位符。
KNOWN_PLACEHOLDERS = {
    "{sig_type}", "{sig_spec}", "{severity}", "{description}",
    "{evidence}", "{recommendation}", "{dash_script}", "{run_id}",
    "{report_path}", "{chain_trail}", "{handoff_reason}",
    "{disposition_mode_section}", "{writable_surface_note}",
}
# 调查报告 JSON 模板顶层键（agents/arbiter.md 报告契约；消费侧
# core/pm_engine/arbiter.py 与 core/agent_runner/maintenance_runs.run_arbiter）
REPORT_TOP_KEYS = {
    "outcome", "spec", "signal_type", "summary", "root_cause",
    "scene_snapshot", "forensic_timeline", "actions_taken", "status_before",
    "status_after", "cleanup_paths", "budget_override", "rescue_evidence",
    "scenario_fixes", "evidence_refs", "escalation_reason",
    "recommended_action", "gaps",
}
# outcome 合法枚举（maintenance_runs.ARBITER_REPORT_OUTCOMES 同源）
OUTCOME_ENUM = ("resolved", "escalate")
# rescue_evidence 键枚举
RESCUE_EVIDENCE_ENUM = (
    "scenario_fix", "probe_transient", "artifact_rescue",
    "counter_reset", "cleanup",
)
# scenario_fixes 条目键（resolved 硬门②逐条复核 prover_verdict）
SCENARIO_FIX_KEYS = ("file", "fix_class", "summary", "justification",
                     "prover_verdict")
# fix_class 取值示例
FIX_CLASS_VALUES = ("robustness-repair", "safety-variant", "compliance-fix")
# gaps 条目四键（arbiter._apply_gaps → todo.md 渲染消费）
GAP_KEYS = ("topic", "evidence", "impact", "candidates")
# summary 五段模板二级标题（顺序固定）
SUMMARY_SECTIONS = (
    "发生了什么", "调查结论", "为什么需要你决策", "处置时间线", "证据回链",
)


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _fenced_blocks(text: str) -> list:
    """按行解析围栏代码块，返回 [(info, body), ...]；未闭合围栏抛 AssertionError。"""
    blocks = []
    info = None
    body = []
    for line in text.splitlines():
        if line.startswith("```"):
            if info is None:
                info = line[3:].strip()
                body = []
            else:
                blocks.append((info, "\n".join(body)))
                info = None
        elif info is not None:
            body.append(line)
    assert info is None, "围栏代码块未闭合（围栏不配对）"
    return blocks


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRoleAndTerms(_AnchorCase):
    """角色与术语：全局决策者、跨车道调查、默认可救+枚举禁项、禁项编号、裁决包。"""

    ANCHORS = (
        "全局决策者",
        "默认可救+枚举禁项",
        "B1", "B2", "B3", "B5", "B1–B5",
        "红线",
        "许可清单",
        "救回",
        "裁决包",
        "resolved", "escalate",
        "留痕",
        "无主坏产物",
        "在飞",
        "处置链", "转单", "handoff",
        "硬门",
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 Fenix Arbiter"), "首行应以角色声明开头")

    def test_no_unknown_snake_case_placeholder(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found - KNOWN_PLACEHOLDERS, set(),
                         f"模板含未知占位符: {sorted(found - KNOWN_PLACEHOLDERS)}")

    def test_all_known_placeholders_used(self):
        """框架为 arbiter 装配的每个占位符都在模板中被引用（缺键即模板漂移）。"""
        text = _load()
        for ph in KNOWN_PLACEHOLDERS:
            self.assertIn(ph, text, f"模板未引用框架注入的占位符: {ph}")


class TestInputContract(_AnchorCase):
    """输入：触发信号八字段、转单上下文两键、dashboard 脚本路径。"""

    ANCHORS = (
        "{sig_type}", "{sig_spec}", "{severity}", "{description}",
        "{evidence}", "{recommendation}", "{run_id}", "{report_path}",
        "{handoff_reason}", "{chain_trail}",
        ".fenix/runs/<run_id>.jsonl",
        "choice_id",
        "{dash_script}",
    )


class TestWorkflow(_AnchorCase):
    """工作流程：知识纪律、读证据、只读核对、任务清单、判定、先写报告。"""

    ANCHORS = (
        "spec/knowledge/index.md",
        "spec/knowledge/domains/<域>/_domain.md",
        ".fenix/STATE.md",
        ".fenix/logs/",
        "TaskCreate",
        "T1", "T2",
        "outcome=resolved", "outcome=escalate",
        "rescue_evidence",
        "python3 {dash_script}",
    )


class TestRedLines(_AnchorCase):
    """红线：证据源只读、禁伪造产出、禁 push/改 main/手工 merge、禁绕锁写 STATE、禁动进程。"""

    ANCHORS = (
        "证据源只读",
        "禁伪造 run 产出形态文件",
        "禁 push", "禁手工 merge",
        "禁绕过 flock 直写 STATE",
        "禁动进程管理面",
        ".fenix/admin_alerts.json",
        "_run_harness",
        "git push",
        "daemon.lock", "supervisor",
        "bypassPermissions",
        "记忆目录",
        "flock",
        "recommended_action",
        "gaps",
        "{writable_surface_note}",
    )


class TestPermissions(_AnchorCase):
    """许可清单六类：显式 status 解冻、端点四步、计数清零、删无主坏产物、复位重派、spec 目录提交。"""

    ANCHORS = (
        "许可清单",
        "显式 status 解冻",
        "端点四步语义直执行",
        "验证计数清零",
        "删除经鉴定无主坏产物",
        "复位重派",
        "主树 spec 目录在飞改动提交",
        "unfreeze_spec(name, status=",
        "status_after",
        "budget_override",
        "cleanup_paths",
        ".fenix/tmp/",
        "evidence_refs",
        "[fenix] arbiter:",
        "git add spec/<spec路径>",
    )


class TestModeSection(_AnchorCase):
    """处置模式：禁项文案由框架单源注入，命中禁项一律只产裁决包。"""

    ANCHORS = (
        "{disposition_mode_section}",
        "禁项判定段",
        "一律只产裁决包",
    )


class TestRescueEssentials(_AnchorCase):
    """救回动作鉴定要点五类：冻结场景文件、verdict 缺失、计数复位、worktree 清扫、WIP 分拣。"""

    ANCHORS = (
        "冻结场景文件拯救",
        "verdict",
        "验证侧计数冻结复位",
        "worktree",
        "WIP",
        "planner",
        "cleanup_paths",
        "status_after",
        "budget_override",
    )


class TestGapReporting(_AnchorCase):
    """框架缺口上报：禁立项、gaps 四键、todo 由框架写。"""

    ANCHORS = (
        "不允许立项",
        "框架缺口上报纪律",
        "topic", "evidence", "impact", "candidates",
        "todo.md",
        "spec/changes",
    )

    def test_retired_throttle_wording_absent(self):
        """退役的立项节流文案不得回流。"""
        text = _load()
        for token in ("立项节流三限", "周配额", "或立项"):
            self.assertNotIn(token, text, f"退役文案回流: {token}")


class TestReportJsonTemplate(_AnchorCase):
    """调查报告契约：{report_path} JSON，outcome 枚举，动作面与证据字段在位。"""

    ANCHORS = (
        "调查报告契约",
        "{report_path}",
        "status_before",
        "forensic_timeline",
        "scene_snapshot",
        "root_cause",
        "actions_taken",
        "escalation_reason",
        '"gaps"',
        "_scenarios_full.json", "test_scenarios.json",
        "scenario_semantics",
    )

    def setUp(self):
        self.text = _load()
        json_blocks = [b for lang, b in _fenced_blocks(self.text) if lang == "json"]
        self.assertEqual(len(json_blocks), 1, "应恰有一个 ```json 报告模板块")
        self.template = json.loads(json_blocks[0])
        self.block = json_blocks[0]

    def test_template_is_valid_json_with_expected_top_level(self):
        self.assertEqual(set(self.template.keys()), REPORT_TOP_KEYS,
                         f"报告模板顶层键漂移: {set(self.template.keys()) ^ REPORT_TOP_KEYS}")

    def test_outcome_enum_in_template(self):
        self.assertEqual(self.template["outcome"], " | ".join(OUTCOME_ENUM))

    def test_signal_placeholders_in_template(self):
        self.assertEqual(self.template["spec"], "{sig_spec}")
        self.assertEqual(self.template["signal_type"], "{sig_type}")

    def test_rescue_evidence_enum_and_keys(self):
        rescue = self.template["rescue_evidence"]
        self.assertIn(" | ".join(RESCUE_EVIDENCE_ENUM), " ".join(rescue.values()))
        for key in ("probe_transient", "artifact_rescue", "counter_reset", "cleanup"):
            self.assertIn(key, rescue, f"rescue_evidence 缺键: {key}")

    def test_scenario_fixes_entry_keys_and_classes(self):
        fixes = self.template["scenario_fixes"]
        self.assertEqual(len(fixes), 1)
        for key in SCENARIO_FIX_KEYS:
            self.assertIn(key, fixes[0], f"scenario_fixes 条目缺键: {key}")
        for value in FIX_CLASS_VALUES:
            self.assertIn(value, fixes[0]["fix_class"], f"fix_class 示例缺: {value}")

    def test_gap_entry_keys_in_template(self):
        gaps = self.template["gaps"]
        self.assertEqual(len(gaps), 1)
        for key in GAP_KEYS:
            self.assertIn(key, gaps[0], f"gaps 条目缺键: {key}")

    def test_action_surface_fields_are_lists_or_scalar(self):
        """硬门扫描的四个动作面字段在模板中形态固定（三列表 + 一标量）。"""
        for key in ("actions_taken", "cleanup_paths", "scenario_fixes"):
            self.assertIsInstance(self.template[key], list, f"{key} 应为数组")
        self.assertIsInstance(self.template["budget_override"], str)

    def test_retired_proposals_field_absent(self):
        self.assertNotIn('"proposals"', self.text)


class TestSummaryTemplate(unittest.TestCase):
    """summary 五段模板：二级标题缺一不可、顺序固定，位于独立围栏块且为最后一段。"""

    def setUp(self):
        self.text = _load()
        self.blocks = _fenced_blocks(self.text)

    def test_fences_paired(self):
        fence_lines = [l for l in self.text.splitlines() if l.startswith("```")]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏行数应为偶数")
        self.assertEqual(len(self.blocks), 2, "应恰有两个围栏块（JSON 报告 + summary 模板）")

    def test_summary_block_has_five_sections_in_order(self):
        plain = [b for lang, b in self.blocks if lang == ""]
        self.assertEqual(len(plain), 1, "应恰有一个无语言标注的 summary 模板块")
        positions = [plain[0].index(f"## {name}") for name in SUMMARY_SECTIONS]
        self.assertEqual(positions, sorted(positions), "五段顺序固定")
        for name in SUMMARY_SECTIONS:
            self.assertIn(f"## {name}", plain[0], f"五段模板缺段: {name}")

    def test_summary_block_is_last(self):
        self.assertEqual(self.blocks[-1][0], "", "summary 模板应为最后一个围栏块")


class TestHardGate(_AnchorCase):
    """resolved 硬门：三级判定，动作面四字段，证明器与证据类校验。"""

    ANCHORS = (
        "resolved 硬门",
        "证明器",
        "probe_transient",
        "scenario_fixes",
        "cleanup_paths",
        "budget_override",
        "actions_taken",
        "status_after",
    )


class TestBoundaries(_AnchorCase):
    """边界：不直接编辑告警账本，报告写完即结束。"""

    ANCHORS = (
        ".fenix/admin_alerts.json",
        "无需额外输出",
    )


class TestSectionOrder(unittest.TestCase):
    """结构顺序：输入 → 红线 → 许可清单 → 处置模式注入 → 救回要点 → 报告契约 → 硬门 → 结束。"""

    @staticmethod
    def _section_pos(text: str, token: str) -> int:
        """段落位置：优先取含该 token 的标题行（术语节的提名不算段落），无标题命中回退首次出现。"""
        m = re.search(rf"(?m)^#{{1,6}}\s[^\n]*{re.escape(token)}", text)
        return m.start() if m else text.index(token)

    def test_sections_in_reader_order(self):
        text = _load()
        order = (
            "{sig_type}",                 # 输入
            "证据源只读",                 # 红线
            "许可清单",                   # 许可清单
            "{disposition_mode_section}",  # 处置模式（框架注入）
            "冻结场景文件拯救",           # 救回要点
            "调查报告契约",               # 报告契约
            "resolved 硬门",              # 硬门
            "无需额外输出",               # 结束
        )
        positions = [self._section_pos(text, token) for token in order]
        self.assertEqual(positions, sorted(positions),
                         f"段落顺序错误: {[t for _, t in sorted(zip(positions, order))]}")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号 / 黑话不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束", "CRITICAL",
                 "IMPORTANT", "MANDATORY")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token!r}")
        self.assertNotRegex(text, r"(?m)^(CRITICAL|IMPORTANT|MANDATORY)\b",
                            "行首强调标签回流")


if __name__ == "__main__":
    unittest.main()
