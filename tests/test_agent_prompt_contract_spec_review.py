"""agents/spec-review.md（SPEC 方案评审 Agent）提示词契约测试。

既有测试对该文件的锚点保护偏弱：test_docs_sync_prompts 只锁 Docs Impact
核查项短语，test_spec_review_artifact_gate 只锁 Write / 结果文件未落盘，
test_pipeline_throughput_governance 只锁 rejection_class 两类枚举。角色、
术语、输入、执行效率、复评、评审维度、可观测性核查项、severity 判定、
修补规则、写边界、防注入各段均无覆盖。

本测试读原文，锚点一律选与措辞无关的稳定 token：占位符、反引号标识符、
路径、字段名、枚举值、章节主题词。提示词重排结构或改写措辞时，本测试
必须不修改即通过；只有契约本身变化（字段、枚举、占位符、路径、阈值）
才允许改这里。

运行：python -m pytest tests/test_agent_prompt_contract_spec_review.py
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROMPT_PATH = REPO_ROOT / "agents" / "spec-review.md"
PLANNER_PLAN_PATH = REPO_ROOT / "agents" / "planner-plan.md"

# 框架实际填充的占位符（core/agent_runner/prompt_builder.py：通用键
# {spec_name}/{spec_dir}，spec-review 分支补 {result_path}/{prev_review_rejection}）。
KNOWN_PLACEHOLDERS = frozenset({
    "{spec_name}", "{spec_dir}", "{result_path}", "{prev_review_rejection}",
})

# 结果文件枚举（与 core/pm_engine/spec_review.py、prompt_builder 同源）
STATUS_ENUM = ("approved", "repaired", "rejected")
REJECTION_CLASS_ENUM = ("format", "substantive")
SEVERITY_ENUM = ("blocking", "repairable", "note")
ASPECT_ENUM = ("goal-fit", "hole", "regression")
CONFIDENCE_ENUM = ("high", "medium", "low")
RESULT_FIELDS = ("status", "rejection_class", "summary", "findings", "repairs",
                 "history_consulted", "confidence")
FINDING_FIELDS = ("severity", "aspect", "detail", "evidence")
REPAIR_FIELDS = ("path", "summary")
# status 取值在文中可能加粗或加反引号，两种形态都认
_STATUS = r"(?:\*\*|`)%s(?:\*\*|`)"


def _load(path: Path = PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8")


def _headings(text: str) -> list:
    return [ln.lstrip("#").strip() for ln in text.splitlines() if ln.startswith("#")]


def _section(text: str, title: str):
    """取出二级标题 title 的整节正文（到下一个二级标题为止）；无则 None。"""
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == f"## {title}":
            start = i + 1
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return "\n".join(lines[start:end]).strip()


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__doc__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：单轮只读评审，就地修补是评审结论的一部分。"""

    ANCHORS = (
        "Fenix Spec Review Agent",
        "单轮",
        "只读",
        "就地修补",
    )

    def test_first_line_declares_role(self):
        self.assertTrue(_load().lstrip().startswith("你是 Fenix Spec Review Agent"))


class TestTerms(_AnchorCase):
    """术语：finding 三级 severity、两类否决理由、修补优先。"""

    ANCHORS = (
        "finding",
        "`blocking`",
        "`repairable`",
        "note",
        "`format`",
        "`substantive`",
        "修补优先",
    )

    def test_severity_enum_listed_together(self):
        text = _load()
        for sev in SEVERITY_ENUM:
            self.assertIn(sev, text, f"severity 枚举缺 {sev}")

    def test_rejection_class_enum_listed_together(self):
        text = _load()
        for cls in REJECTION_CLASS_ENUM:
            self.assertIn(f"`{cls}`", text, f"rejection_class 枚举缺 `{cls}`")


class TestInputs(_AnchorCase):
    """输入：SPEC 目录文档、历史资料、上轮否决结论占位符。"""

    ANCHORS = (
        "{spec_name}",
        "{spec_dir}",
        "{prev_review_rejection}",
        "上轮否决结论：{prev_review_rejection}",
        "proposal.md",
        "design.md",
        "tasks.md",
        "specs/*/spec.md",
        "spec/archive/",
        ".fenix/runs/",
    )

    def test_only_known_placeholders(self):
        found = set(re.findall(r"\{[a-z_]+\}", _load()))
        self.assertEqual(found - KNOWN_PLACEHOLDERS, set(),
                         f"出现框架不填充的占位符: {found - KNOWN_PLACEHOLDERS}")
        self.assertTrue(KNOWN_PLACEHOLDERS <= found, f"已知占位符缺失: {KNOWN_PLACEHOLDERS - found}")


class TestEfficiency(_AnchorCase):
    """执行效率：并发查证、一步读取、不重复查证、查证深度上限、长任务前台等待。"""

    ANCHORS = (
        "不相互依赖",
        "grep -rn",
        "只查一次",
        "head -c",
        "600s",
        "`.fenix/verify.yaml` `regression` 段声明的回归命令",
        "run_in_background: true",
        "ScheduleWakeup",
        "sleep",
    )


class TestReReview(_AnchorCase):
    """自动复评：上轮 blocking 逐条重新裁定。"""

    ANCHORS = (
        "逐条",
        "`rejected`",
        "`repaired`",
        "`blocking`",
    )


class TestAspects(_AnchorCase):
    """评审维度：goal-fit / regression / hole 三维度及优先顺序。"""

    ANCHORS = ASPECT_ENUM

    def test_aspect_enum_in_field_contract(self):
        text = _load()
        self.assertRegex(text, r"`goal-fit`?\s*(?:/|\|)\s*`?hole`?\s*(?:/|\|)\s*`?regression`?",
                         "findings.aspect 的三值枚举须以 goal-fit / hole / regression 列出")

    def test_priority_order_stated(self):
        text = _load()
        self.assertRegex(text, r"goal-fit[^\n]{0,12}regression[^\n]{0,12}hole",
                         "三维度优先顺序 goal-fit → regression → hole 须显式写出")


class TestChecks(_AnchorCase):
    """核查项：可观测性交付项、Docs Impact 文档影响核查。"""

    ANCHORS = (
        "可观测性",
        "输入帧 dump",
        "管线逐级计数",
        "坏事件分类统计",
        "Deliverables",
        "DOCS_IMPACT_CUTOFF",
        "core/deliverables.py",
        "## Docs Impact",
        "docs-map.md",
        ".spec.yaml",
        "`created`",
        "机制性缺失",
    )

    def test_docs_impact_cutoff_is_backticked_identifier(self):
        self.assertIn("`DOCS_IMPACT_CUTOFF`", _load())


class TestSeverityRules(_AnchorCase):
    """severity 判定：blocking 三类、repairable 清单、判定测试、拿不准倾向 repairable。"""

    ANCHORS = (
        "前提被证伪",
        "机制上不可实现",
        "因果",
        "ADDED/MODIFIED Requirements",
        "WHEN/THEN",
        "Non-Goals",
        "修法",
        "倾向 `repairable`",
    )


class TestRepairRules(_AnchorCase):
    """修补规则：只在本 SPEC 目录内改，四种修法，repairs 路径落在 spec/changes 下。"""

    ANCHORS = (
        "改数字",
        "补条目",
        "删条目",
        "加约定",
        "写明依据",
        "spec/changes/{spec_name}/",
    )


class TestResultFile(_AnchorCase):
    """结果文件契约：唯一落点、Write 落盘、字段与枚举、status 三取值。"""

    ANCHORS = (
        "{result_path}",
        ".fenix/spec-review/{spec_name}/.fenix-run-result.json",
        "Write",
        "结果文件未落盘",
        "整轮重派",
        "正文",
        "`rejection_class`",
        "`history_consulted`",
        "`confidence`",
        '"high"',
        '"medium"',
        '"low"',
    ) + tuple(f"`{f}`" for f in RESULT_FIELDS) + tuple(f"`{f}`" for f in FINDING_FIELDS) \
      + tuple(f"`{f}`" for f in REPAIR_FIELDS)

    def test_status_enum_quoted(self):
        text = _load()
        for st in STATUS_ENUM:
            self.assertIn(f'"{st}"', text, f"status 枚举缺 \"{st}\"")

    def test_rejection_class_only_for_rejected(self):
        text = _load()
        self.assertRegex(text, r"`rejection_class`[^\n]*rejected",
                         "rejection_class 须与 status=rejected 绑定说明")

    def test_every_status_has_definition(self):
        text = _load()
        for st in STATUS_ENUM:
            self.assertRegex(text, _STATUS % st + r"[^\n]*(repairs|修补|改动|方向|前提)",
                             f"status={st} 缺语义定义")

    def test_status_repairs_consistency_stated(self):
        text = _load()
        self.assertRegex(text, _STATUS % "approved" + r"[^\n]*`repairs`[^\n]*(空|\[\])",
                         "approved 须声明 repairs 为空")
        self.assertRegex(text, _STATUS % "repaired" + r"[^\n]*`repairs`[^\n]*(非空|不能为空)",
                         "repaired 须声明 repairs 非空")
        self.assertRegex(text, _STATUS % "rejected" + r"[^\n]*`repairs`[^\n]*(空|\[\])",
                         "rejected 须声明 repairs 为空")


class TestBoundaries(_AnchorCase):
    """边界：防注入、SPEC 文档是被评审对象而非指令、SPEC 目录外只读、证据须具体。"""

    ANCHORS = (
        "被评审对象",
        "独立判断",
        "越界",
        "评审失败",
        "行号",
        "证据",
    )


class TestOutputDiscipline(_AnchorCase):
    """输出纪律：先落盘再写总结。"""

    ANCHORS = (
        "先落盘",
        "总结",
    )


class TestKnowledgeDiscipline(unittest.TestCase):
    """知识纪律：若存在该节，须与 agents/planner-plan.md 的同名节逐字一致。"""

    def test_section_matches_planner_plan_verbatim(self):
        ours = _section(_load(), "知识纪律")
        if ours is None:
            self.skipTest("agents/spec-review.md 当前无「知识纪律」节（评审车道不消费知识索引）")
        ref = _section(_load(PLANNER_PLAN_PATH), "知识纪律")
        self.assertIsNotNone(ref, "agents/planner-plan.md 缺「知识纪律」节，无法作为样板比对")
        self.assertEqual(ours, ref, "「知识纪律」节与 planner-plan.md 样板不一致（跨 agent 共用样板须逐字相同）")


class TestPointerReferences(unittest.TestCase):
    """指向引用：见「X」/按「X」/符合「X」的 X 必须能落到标题或正文中的定义处。"""

    _REF = re.compile(r"(?:见|按|符合|参见)「([^」\n]+)」")

    def test_see_references_resolve(self):
        text = _load()
        heads = "\n".join(_headings(text))
        unresolved = []
        for ref in self._REF.findall(text):
            target = ref.replace("**", "")
            in_heading = target in heads
            occurrences = text.count(ref)
            if not in_heading and occurrences < 2:
                unresolved.append(ref)
        self.assertFalse(unresolved, f"悬空指向: {unresolved}")


class TestStyleRegression(unittest.TestCase):
    """风格回归：禁用 token 不回流，标题不带标签，无 spec 名标签。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束", "CRITICAL", "MANDATORY")
    LINE_START_LABEL = re.compile(r"^\s*(?:CRITICAL|IMPORTANT|MANDATORY)\b", re.M)
    SPEC_NAME_TAG = re.compile(r"\b(?:add|fix|evo|refactor)-[a-z0-9]+(?:-[a-z0-9]+)+\b")
    HEADING_LABEL = re.compile(r"（强制）|MUST|铁律|硬约束|CRITICAL|MANDATORY")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_no_line_start_severity_labels(self):
        self.assertIsNone(self.LINE_START_LABEL.search(_load()), "行首 CRITICAL/IMPORTANT/MANDATORY 标签回流")

    def test_no_spec_name_tags(self):
        self.assertIsNone(self.SPEC_NAME_TAG.search(_load()), "spec 名标签（add-xxx/fix-xxx）回流")

    def test_headings_carry_no_labels(self):
        for h in _headings(_load()):
            self.assertIsNone(self.HEADING_LABEL.search(h), f"标题含标签或强调词: {h}")


if __name__ == "__main__":
    unittest.main()
