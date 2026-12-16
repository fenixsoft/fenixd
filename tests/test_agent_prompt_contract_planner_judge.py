"""agents/planner-judge.md（裁决 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、JSON 键、枚举值、
阈值数字、章节主题关键词、被既有测试锁定的识别短语。覆盖角色、逐场景
checkpoint、归因分类（四分类 + env 双要件 + 排除顺序）、证据结构、逐断言
归因、归因文本契约、归因文件增量落盘、结果文件 JSON 模板、原地修复协议、
写回结构校验、效率与复现预算、跨轮/重试/截断恢复、判定规则各段。提示词
重排结构或改写措辞时，本测试应不修改即通过；只有契约本身变化（字段、
枚举、占位符、阈值、注入段标题）才需要改这里。

运行：python3 -m pytest tests/test_agent_prompt_contract_planner_judge.py
"""

import json
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = ROOT / "agents" / "planner-judge.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders）
KNOWN_PLACEHOLDERS = {"{report_path}", "{result_path}", "{scenarios_path}",
                      "{judge_attribution_path}"}

# 枚举（与 core/verdict_check.py、core/verify_engine/judge_files.py 同源）
CLASSIFICATION_ENUM = ("product-bug", "test-defect", "flaky", "env")
NON_PASS_STATUSES = ("fail", "failed", "error", "warning")
RESULT_STATUS_ENUM = ("verified", "bug-found", "scenario-repaired")
ATTRIBUTION_STATUS_ENUM = ("accept", "requeue")

# 结果文件 .fenix-run-result.json 的 bugs[] 条目键与 severity 枚举
BUG_ENTRY_KEYS = ("severity", "scenario_ids", "assertion_type", "description",
                  "root_cause", "evidence")
SEVERITY_ENUM = ("critical", "major", "minor")
# scenario_repair 段的键
SCENARIO_REPAIR_KEYS = ("repaired_ids", "added_ids", "removed", "summary")

# 模板中以「X」引用的、由框架运行时注入的段落标题（提示词末尾，见
# prompt_builder::_build_prompt 的 planner-judge 分支）。条件注入段在
# _collect_injected_headings 里把触发文件全部备齐后再构建。
INJECTED_HEADINGS_REQUIRED = (
    "跨轮已裁决场景",
    "上一轮裁决已被校验驳回",
    "截断恢复：已归因场景直接沿用",
)


# 三个 ```json 模板块的逐字锁定副本（围栏内容 dedent 后逐字相等）
EVIDENCE_TEMPLATE_CANONICAL = textwrap.dedent("""\
    "evidence": {
      "failed_assertions": [
        {"type": "element_visible", "selector": ".result-item",
        "expected": "可见", "actual": "元素不存在"}
      ],
      "screenshots": ["<截图相对或绝对路径>"],
      "first_failed_step": "步骤3: 点击提交按钮后无响应"
    }
    """)
TRIAGE_TEMPLATE_CANONICAL = textwrap.dedent("""\
    "assertion_triage": [
      {"assertion": "no_click_interception [data-testid='card-link'] 点击跳转",
      "classification": "test-defect",
      "evidence": "选择器含臆测类名，元素从未存在（DOM snapshot 佐证）"}
    ]
    """)
RESULT_TEMPLATE_CANONICAL = textwrap.dedent("""\
    {
      "status": "verified" | "bug-found" | "scenario-repaired",
      "bugs": [
        {
          "severity": "critical" | "major" | "minor",
          "scenario_ids": ["场景ID列表"],
          "assertion_type": "断言类型",
          "description": "Bug的清晰中文描述",
          "root_cause": "推断的根因",
          "evidence": {...}
        }
      ],
      "summary": "验证总结"
    }
    """)


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _fenced_blocks(text: str) -> list:
    """返回 (info, body) 列表；兼容 ``` / ```json / ``` json 三种开围栏。"""
    blocks = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^\s*```\s*(\w*)\s*$", lines[i])
        if m:
            info = m.group(1)
            body = []
            j = i + 1
            while j < len(lines) and not re.match(r"^\s*```\s*$", lines[j]):
                body.append(lines[j])
                j += 1
            if j >= len(lines):
                break  # 未闭合：由 test_fences_paired 报告
            blocks.append((info, textwrap.dedent("\n".join(body))))
            i = j + 1
        else:
            i += 1
    return blocks


def _json_blocks(text: str) -> list:
    return [body for info, body in _fenced_blocks(text) if info.lower() == "json"]


def _block_containing(text: str, marker: str) -> str:
    for body in _json_blocks(text):
        if marker in body:
            return body
    raise AssertionError(f"缺少含 {marker!r} 的 ```json 模板块")


def _heading_name(name: str) -> str:
    """标题归一：去掉括注与行首装饰符号 / emoji。

    ♻️ 跨轮已裁决场景（断言指纹一致，免复现）→ 跨轮已裁决场景
    """
    name = re.sub(r"（[^）]*）", "", name).strip()
    return re.sub(r"^[^\w\u4e00-\u9fff]+", "", name).strip()


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：读报告、逐个非 PASS 场景裁决归因并写回，不改 .fenix/STATE.md。"""

    ANCHORS = (
        "Fenix Planner Agent",
        "{report_path}",
        ".fenix/STATE.md",
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")

    def test_no_unknown_snake_case_placeholder(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合变化: 多出 {sorted(found - KNOWN_PLACEHOLDERS)}，"
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")


class TestPerScenarioCheckpoint(_AnchorCase):
    """逐场景 checkpoint：非 PASS 场景原位补三字段，每归因一个即原子写回。"""

    ANCHORS = (
        "`classification`",
        "`evidence`",
        "`assertion_triage`",
        "原子覆盖写回",
        "temp + rename",
    )

    def test_all_non_pass_statuses_named(self):
        text = _load()
        for status in NON_PASS_STATUSES:
            self.assertIn(f"`{status}`", text, f"非 PASS 状态 {status} 未逐字出现")


class TestClassification(_AnchorCase):
    """归因分类：四选一、状态映射、env 双要件、排除顺序。"""

    ANCHORS = (
        "分类定义（classification 取值限四选一）",
        "`status=failed`",
        "已修正",
        "可复核环境量测",
        "验证窗口外的对照样本",
        "`measurement_refs`",
        "`control_samples`",
        "不构成对照",
        "load1=5.07",
        "mock_api",
        "seed",
    )

    def test_four_classes_listed_under_definition(self):
        text = _load()
        header = text.find("分类定义（classification 取值限四选一）")
        self.assertGreater(header, -1)
        tail = text[header:]
        positions = [tail.find(f"`{c}`") for c in CLASSIFICATION_ENUM]
        self.assertTrue(all(p >= 0 for p in positions), f"四分类未齐全: {positions}")

    def test_env_requires_both_ingredients_before_scenario_defect_exclusion(self):
        """env 双要件先于「归 env 前先排除场景文件缺陷」出现（排除顺序）。"""
        text = _load()
        dual = text.find("可复核环境量测")
        exclusion = text.find("排除场景文件缺陷")
        self.assertGreater(dual, -1)
        self.assertGreater(exclusion, -1, "缺少「归 env 前先排除场景文件缺陷」规则")
        self.assertLess(dual, exclusion, "env 双要件应先于排除规则出现")


class TestEvidence(_AnchorCase):
    """证据结构：三维度、步骤失败型必填清单、文本长度、证据形态中立。"""

    ANCHORS = (
        "failed_assertions",
        "screenshots",
        "first_failed_step",
        "element_visible",
        "**步骤失败型场景必填清单**",
        "step_error",
        "步骤成功",
        "命令输出",
        "HTTP 响应体",
        "无截图属合法形态",
    )

    def test_evidence_template_verbatim(self):
        block = _block_containing(_load(), '"first_failed_step"')
        self.assertEqual(block, EVIDENCE_TEMPLATE_CANONICAL.rstrip("\n"))

    def test_text_length_cap_300(self):
        self.assertRegex(_load(), r"≤\s*300")


class TestAssertionTriage(_AnchorCase):
    """逐断言归因：每条失败断言一条归因，三字段齐全。"""

    ANCHORS = (
        "逐断言归因",
        "assertion_triage",
        "no_click_interception",
    )

    def test_triage_template_verbatim(self):
        block = _block_containing(_load(), '"assertion_triage"')
        self.assertEqual(block, TRIAGE_TEMPLATE_CANONICAL.rstrip("\n"))

    def test_triage_entry_fields(self):
        block = _block_containing(_load(), '"assertion_triage"')
        for key in ('"assertion"', '"classification"', '"evidence"'):
            self.assertIn(key, block)


class TestAttributionTextContract(_AnchorCase):
    """归因文本契约：逐场景可区分，批量同文（≥3）被拒。"""

    ANCHORS = (
        "归因文本契约",
        "禁止把 error 截断成同一段",
        "逐场景引用局部数据代价为零",
        "≥3",
    )


class TestAttributionFile(_AnchorCase):
    """归因文件 {judge_attribution_path}：逐场景增量落盘，accept/requeue 两态。"""

    ANCHORS = (
        "归因逐场景增量落盘",
        "{judge_attribution_path}",
        '{"id": "<场景ID>"',
        "format_version",
        "attribution",
        "timestamp",
    )

    def test_attribution_entry_shape(self):
        text = _load()
        self.assertIn('{"id": "<场景ID>", "attribution"', text)
        self.assertIn('"status": "accept"', text)
        self.assertRegex(text, r"≤\s*200")
        for status in ATTRIBUTION_STATUS_ENUM:
            self.assertIn(f'"{status}"', text, f"归因条目状态 {status} 未出现")


class TestResultFile(_AnchorCase):
    """结果文件 {result_path}：三种 status，bugs 条目字段，合法 JSON。"""

    ANCHORS = (
        "{result_path}",
        "json.dump",
        "bug-found",
        "scenario-repaired",
    )

    def test_result_template_verbatim(self):
        block = _block_containing(_load(), '"assertion_type"')
        self.assertEqual(block, RESULT_TEMPLATE_CANONICAL.rstrip("\n"))

    def test_result_enum_and_keys(self):
        block = _block_containing(_load(), '"assertion_type"')
        self.assertEqual(block.splitlines()[1].strip(),
                         '"status": "' + '" | "'.join(RESULT_STATUS_ENUM) + '",')
        for key in BUG_ENTRY_KEYS:
            self.assertIn(f'"{key}"', block, f"bugs 条目缺键: {key}")
        self.assertEqual('"severity": "' + '" | "'.join(SEVERITY_ENUM) + '",',
                         block.splitlines()[4].strip())


class TestScenarioRepair(_AnchorCase):
    """原地修复协议：路由、申报 scenario-repaired、remove_reason、修复合法。"""

    ANCHORS = (
        "{scenarios_path}",
        "场景文件缺陷路由",
        "必须按下方「原地修复协议」申报",
        "修复已裁决场景合法",
        "不视为冻结违规",
        "原地修复",
        "test-defect",
        "场景文件缺陷：",
        "scenario_repair",
        "remove_reason",
        "depends_on",
        "夹具",
    )

    def test_scenario_repair_keys(self):
        text = _load()
        self.assertIn('"status": "scenario-repaired", "scenario_repair"', text)
        for key in SCENARIO_REPAIR_KEYS:
            self.assertIn(f'"{key}"', text, f"scenario_repair 段缺键: {key}")

    def test_repair_protocol_is_below_its_reference(self):
        """「按下方「原地修复协议」」：协议正文（标题或行首标签行）必须在该
        引用之后，术语段的提前点名不算。"""
        text = _load()
        protocol = re.search(r"(?m)^(?:#{2,3}\s+)?原地修复协议", text)
        self.assertIsNotNone(protocol, "缺少「原地修复协议」标题或标签行")
        self.assertLess(text.find("必须按下方「原地修复协议」申报"), protocol.start())


class TestWritebackGate(_AnchorCase):
    """写回结构校验：整批 validate_scenario_dicts，per-kind 词表，申报前自校验。"""

    ANCHORS = (
        "validate_scenario_dicts",
        "http_request",
        "sse_connect",
        "navigate",
        "json.load",
        "纯数组",
    )


class TestEfficiency(_AnchorCase):
    """效率纪律、复现预算分级、重试定向、跨轮复用、截断恢复。"""

    ANCHORS = (
        "效率纪律",
        "最终回复 ≤10 行",
        "不写 verification-report.md",
        "复现预算分级",
        "Bash 复现 ≤3 次",
        "重试定向纪律",
        "跨轮已裁决场景",
        "截断恢复",
        "上一轮裁决已被校验驳回",
        "先落盘再深入",
    )


class TestJudgementRules(_AnchorCase):
    """判定规则：断言层级、no_auth_error / no_console_error 特判、聚合规则。"""

    ANCHORS = (
        "no_auth_error",
        "SignatureDoesNotMatch",
        "no_console_error",
        "filtered_network",
        "SSIM",
        "click_intercepted",
        "exit_code",
        "FileNotFoundError",
        "系统性问题",
    )

    def test_assertion_layers_mentioned(self):
        text = _load()
        for layer in (1, 3, 4):
            self.assertRegex(text, rf"第\s*{layer}(?:\s*[-、到]\s*{layer + 1})?\s*层",
                             f"未提及第 {layer} 层断言")


class TestFences(unittest.TestCase):
    """围栏配对：开闭数量相等，JSON 块恰三个。"""

    def test_fences_paired(self):
        fence_lines = [ln for ln in _load().splitlines()
                       if re.match(r"^\s*```", ln)]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏开闭不成对")
        self.assertGreaterEqual(len(fence_lines), 6)

    def test_exactly_three_json_blocks(self):
        self.assertEqual(len(_json_blocks(_load())), 3, "应恰有三个 JSON 模板块")


class TestSectionReferences(unittest.TestCase):
    """「X」指向必须可解析：本文标题 / 行首标签、注入段标题；上下指向正确。"""

    @classmethod
    def setUpClass(cls):
        cls.text = _load()
        cls.local_targets = {}   # 归一名称 → 在文中的起始位置
        for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$", cls.text):
            cls.local_targets.setdefault(_heading_name(m.group(1)), m.start())
        # 行首标签行：形如「原地修复协议（…）：」的段落起始标签
        for m in re.finditer(r"(?m)^(\*{0,2}[^#`\-\s「」\d*][^：:（(\n*]{1,30}\*{0,2})(（[^）]*）)?：", cls.text):
            cls.local_targets.setdefault(m.group(1).strip(), m.start())
        cls.injected_headings = cls._collect_injected_headings()

    @staticmethod
    def _collect_injected_headings() -> set:
        """把条件注入段的触发文件全部备齐后构建 planner-judge 提示词，
        收集模板之外的 ## 标题（即注入段）。"""
        from core.verdict_check import scenario_fingerprint
        from test_agent_runner import make_runner

        tmp = Path(tempfile.mkdtemp(prefix="pj-contract-"))
        try:
            proot = tmp / "proj"
            spec_dir = proot / "spec" / "changes" / "demo"
            spec_dir.mkdir(parents=True)
            (spec_dir / "tasks.md").write_text(
                "# Tasks\n\n- [ ] 1.1 do it\n\n## 验证修复\n\n- 修复断言\n",
                encoding="utf-8")
            vp = proot / ".fenix" / "verify-progress" / "demo"
            vp.mkdir(parents=True)
            failed = {"scenario_id": "s1", "status": "fail",
                      "assertion_results": [{"type": "exit_code", "pass": False,
                                             "expected": 0, "actual": 1}]}
            classified = {"scenario_id": "s0", "status": "fail",
                          "classification": "product-bug",
                          "evidence": {"first_failed_step": "步骤1"},
                          "assertion_results": [{"type": "exit_code", "pass": False,
                                                 "expected": 0, "actual": 1}]}
            (vp / "report.json").write_text(json.dumps(
                {"spec": "demo", "scenarios": [failed, classified]}), encoding="utf-8")
            (vp / "verdict_cache.json").write_text(json.dumps({
                "s1": {"classification": "product-bug", "fingerprint": scenario_fingerprint(failed),
                       "evidence": {}, "assertion_triage": []}}), encoding="utf-8")
            (vp / "verdict_violations.json").write_text(json.dumps([
                {"scenario_id": "s1", "status": "fail", "reason": "evidence 为空"}]),
                encoding="utf-8")
            (vp / "dedup_resynthesis_directive.json").write_text(json.dumps({
                "violations": [{"scenario_ids": ["s1"], "reason": "3 个场景归因文本完全相同"}],
                "scenarios": [{"scenario_id": "s1", "classification": "product-bug",
                               "status": "fail", "first_failed_step": "步骤1: 初始化失败",
                               "failed_step_number": "1", "assertion_labels": ["应用可访问"]}]}),
                encoding="utf-8")
            (vp / "requeue_manifest.json").write_text(json.dumps(
                {"requeue_scenario_ids": ["s1"]}), encoding="utf-8")
            (vp / "scenario_static_findings.json").write_text(json.dumps([
                {"scenario_id": "s1", "rule_id": "r1", "location": "steps[0]",
                 "message": "示例情报"}]), encoding="utf-8")
            (vp / "scenario_reroute_directive.json").write_text(json.dumps(
                {"failed_ids": ["s1"], "counts": {"test-defect": 1}}), encoding="utf-8")
            (vp / "triage_recheck.json").write_text(json.dumps(["s1"]), encoding="utf-8")
            (vp / "scenarios.json").write_text(json.dumps(
                {"scenarios": [{"id": "s1", "kind": "web", "steps": [], "assertions": []}]}),
                encoding="utf-8")
            prompt = make_runner(proot)._prompt_builder._build_prompt("demo", "planner-judge")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", prompt)
        }

    # 只把带指向词的「X」当作章节引用：见「X」/ 按「X」/ 注入了「X」/ 段「X」/
    # 对「X」/ 同「X」。「无需改写」「已修正」这类普通引号短语不在此列。
    REF = re.compile(r"(?:(?:见|按|注入了?|同)[^「」\n]{0,6}?|[段对])「([^」]+)」")
    DIRECTION = re.compile(r"(上方|上文|下方|下文|文末)")

    def _references(self):
        """yield (名称, 指向词, 引用起始位置)。指向词取「前 10 字内的方位词。"""
        for m in self.REF.finditer(self.text):
            name = m.group(1)
            bracket = m.end() - len(name) - 1
            prefix = self.text[max(0, bracket - 10):bracket]
            d = self.DIRECTION.search(prefix)
            yield name, (d.group(1) if d else None), m.start()

    def test_internal_references_resolve(self):
        unresolved = [
            name for name, _d, _pos in self._references()
            if name not in self.local_targets and name not in self.injected_headings
        ]
        self.assertEqual(unresolved, [], f"无法解析的「X」指向: {unresolved}")

    def test_reference_direction_consistent(self):
        for name, direction, pos in self._references():
            if not direction or name not in self.local_targets:
                continue
            target = self.local_targets[name]
            if direction in ("下方", "下文"):
                self.assertGreater(target, pos, f"「{name}」标注在下方，实际在上方")
            if direction in ("上方", "上文"):
                self.assertLess(target, pos, f"「{name}」标注在上方，实际在下方")

    def test_required_injected_sections_are_referenced(self):
        """共享注入段只引用不复述：文件中必须按标题点名引用。"""
        for heading in INJECTED_HEADINGS_REQUIRED:
            self.assertIn(f"「{heading}」", self.text, f"缺少对注入段「{heading}」的引用")

    def test_referenced_injected_headings_exist_in_built_prompt(self):
        for heading in INJECTED_HEADINGS_REQUIRED:
            self.assertIn(heading, self.injected_headings,
                          f"构建后的提示词缺少注入段「{heading}」（builder 标题已变？）")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号 / spec 代号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束",
                 "CRITICAL", "IMPORTANT", "MANDATORY")
    SPEC_TAG = re.compile(r"(?<!-)\b(?:add|fix|evo)-[a-z][a-z-]+")
    EMOJI = re.compile(r"[\u2600-\u27bf\U0001f300-\U0001faff]")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")
        tags = sorted(set(m.group(0) for m in self.SPEC_TAG.finditer(text)))
        self.assertEqual(tags, [], f"SPEC 代号标签回流: {tags}")

    def test_no_line_initial_emphasis_labels(self):
        for line in _load().splitlines():
            self.assertNotRegex(line.strip(), r"^(CRITICAL|IMPORTANT|MANDATORY)\b",
                                f"行首强调标签: {line[:40]}")

    def test_headings_carry_no_labels_or_emoji(self):
        for line in _load().splitlines():
            if line.startswith("#"):
                for token in ("CRITICAL", "（强制）", "IMPORTANT", "MANDATORY"):
                    self.assertNotIn(token, line)
                self.assertIsNone(self.EMOJI.search(line), f"标题含 emoji: {line}")


if __name__ == "__main__":
    unittest.main()
