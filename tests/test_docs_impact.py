"""docs-impact-declaration 测试。

覆盖（tasks 5.1-5.6）：
- 5.1 extract_docs_impact 正反例：合法三形态（清单/无影响/混合）、缺段、
  缺块、yaml 损坏、多 fenced 块共存的定位正确性。
- 5.2 lint_docs_impact：tmp 项目根构造 SPEC 目录——路径存在性（存在/越界/
  不存在）、三字段全空违规、created 截止豁免与缺失 fail-closed、无
  proposal.md 放行。
- 5.3 晋升集成：经 promotion._lint 执行器形态调用（fn 名解析路径）返回
  一致；真实 promote_drafted 链路违规消息前缀存在性断言。
- 5.4 隔离守卫（design D5）：含声明块的 proposal.md 过 Deliverables 提取器，
  硬组（new/modify/delete）不含块内路径。
- 5.5 模板骨架断言：schemas/spec-driven/templates/proposal.md 含
  ## Docs Impact 与三字段键名（字符串锚点）。
- 5.6 程序化通道补块断言（design D8）：_proposal_md（code_review.py）与
  family fix proposal 生成的产物文本过 extract_docs_impact 返回非 None、
  no_impact 非空、lint_docs_impact 零违规。
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.deliverables import (
    DOCS_IMPACT_CUTOFF,
    DOCS_IMPACT_NO_IMPACT_REASON,
    extract_docs_impact,
    extract_paths_typed,
    lint_docs_impact,
)

_PROPOSAL_WITH_BLOCK = """# Proposal: 示例

## Why

动机正文。

```python
code = "why 段的 python 块，不该被 docs-impact 提取取走"
```

## What Changes

- 新增机制。

## Docs Impact

```yaml
impacted_docs:
  - docs/help/guides/07-governance-safeguards.md
knowledge_pages:
  - spec/knowledge/domains/docs-help/_domain.md
no_impact: ''
```

## Other Section

```yaml
impacted_docs: [should-not-be-taken]
```
"""

_NO_IMPACT_BLOCK = """## Docs Impact

```yaml
impacted_docs: []
knowledge_pages: []
no_impact: 纯内部机制变更，无人类文档面
```
"""


def _mk_project(tmpdir, created="2027-01-01", proposal_text=None, spec_name="myspec"):
    """tmp 项目根 + SPEC 目录夹具（docs/help 与 spec/knowledge 真实文件）。"""
    proot = Path(tmpdir)
    spec_dir = proot / "spec" / "changes" / spec_name
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / ".spec.yaml").write_text(f"created: {created}\n", encoding="utf-8")
    if proposal_text is not None:
        (spec_dir / "proposal.md").write_text(proposal_text, encoding="utf-8")
    # 主树存在性校验用的真实文件
    (proot / "docs" / "help" / "guides").mkdir(parents=True, exist_ok=True)
    (proot / "docs" / "help" / "guides" / "07-governance-safeguards.md").write_text(
        "# 治理与保障\n", encoding="utf-8"
    )
    knowledge_page = (
        proot / "spec" / "knowledge" / "domains" / "docs-help" / "_domain.md"
    )
    knowledge_page.parent.mkdir(parents=True, exist_ok=True)
    knowledge_page.write_text("# 帮助与文档\n", encoding="utf-8")
    return proot, spec_dir


class TestExtractDocsImpact(unittest.TestCase):
    """5.1 extract_docs_impact 正反例。"""

    def test_inventory_form(self):
        """合法清单型：三字段结构化返回，路径数组原样保留。"""
        r = extract_docs_impact(_PROPOSAL_WITH_BLOCK)
        self.assertIsNotNone(r)
        self.assertEqual(
            r["impacted_docs"], ["docs/help/guides/07-governance-safeguards.md"]
        )
        self.assertEqual(
            r["knowledge_pages"], ["spec/knowledge/domains/docs-help/_domain.md"]
        )
        self.assertEqual(r["no_impact"], "")

    def test_no_impact_form(self):
        """合法无影响型：两数组空 + no_impact 非空。"""
        r = extract_docs_impact("# P\n\n" + _NO_IMPACT_BLOCK)
        self.assertIsNotNone(r)
        self.assertEqual(r["impacted_docs"], [])
        self.assertEqual(r["knowledge_pages"], [])
        self.assertEqual(r["no_impact"], "纯内部机制变更，无人类文档面")

    def test_mixed_form(self):
        """合法混合型：数组非空 + no_impact 同时落字。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - docs/help/README.md\n"
            "knowledge_pages: []\n"
            "no_impact: 除 README 外无其他影响\n```\n"
        )
        r = extract_docs_impact(text)
        self.assertIsNotNone(r)
        self.assertEqual(r["impacted_docs"], ["docs/help/README.md"])
        self.assertEqual(r["no_impact"], "除 README 外无其他影响")

    def test_missing_section(self):
        """缺段 → None。"""
        self.assertIsNone(extract_docs_impact("# Proposal\n\n## Why\n\n正文\n"))

    def test_missing_block(self):
        """段存在但无 fenced 块 → None。"""
        self.assertIsNone(
            extract_docs_impact("## Docs Impact\n\n无围栏正文\n")
        )

    def test_yaml_corrupted(self):
        """yaml 损坏 → None。"""
        text = "## Docs Impact\n\n```yaml\n: : :\n  - [unclosed\n```\n"
        self.assertIsNone(extract_docs_impact(text))

    def test_top_level_not_dict(self):
        """块解析为 list（非 dict）→ None。"""
        text = "## Docs Impact\n\n```yaml\n- a\n- b\n```\n"
        self.assertIsNone(extract_docs_impact(text))

    def test_field_type_invalid(self):
        """impacted_docs 为字符串（非数组）→ None。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs: docs/help/README.md\n"
            "no_impact: x\n```\n"
        )
        self.assertIsNone(extract_docs_impact(text))

    def test_locates_first_block_within_section(self):
        """多 fenced 块共存：段内首个块被取，段前/段后块不干扰。"""
        r = extract_docs_impact(_PROPOSAL_WITH_BLOCK)
        self.assertEqual(
            r["impacted_docs"], ["docs/help/guides/07-governance-safeguards.md"]
        )

    def test_second_fence_in_section_not_merged(self):
        """段内闭栏即取完：首个块后的第二个围栏不并入声明块。"""
        text = (
            "## Docs Impact\n\n```yaml\nno_impact: 合法理由\n```\n\n"
            "```yaml\nimpacted_docs: [docs/help/nonexistent.md]\n```\n"
        )
        r = extract_docs_impact(text)
        self.assertIsNotNone(r)
        self.assertEqual(r["impacted_docs"], [])
        self.assertEqual(r["no_impact"], "合法理由")

    def test_other_fences_unaffected(self):
        """段外其他 fenced 块的既有解析行为不受影响（python 块原样存在）。"""
        # 本用例钉住提取的段定位语义：Docs Impact 段之前的 python 围栏块
        # 内容不进入声明提取（若段定位漂移到文档头，python 块行会被误并入
        # yaml 解析并大概率返回 None 或错值）。
        r = extract_docs_impact(_PROPOSAL_WITH_BLOCK)
        self.assertEqual(r["no_impact"], "")

    def test_example_heading_inside_fence_before_section_ignored(self):
        """段前示例围栏内的同名 ``## Docs Impact`` 不参与段定位（item f52e71148e04）。

        真实文档形态（docs-impact-declaration design.md D1 块结构示例：围栏内
        排版 ``## Docs Impact`` 样例）。旧裸行扫描锚进示例围栏，段内 fence-first
        扫描把示例围栏闭合行误当新开栏吞到 EOF——本例锚定的是示例块（返回
        ``impacted_docs: []`` / 示例 no_impact）而非真实声明。修复后标题定位
        fence-aware，锚定围栏外的真实段。
        """
        text = (
            "## Decisions\n\n块结构示例：\n\n"
            "````markdown\n"
            "## Docs Impact\n\n"
            "```yaml\n"
            "impacted_docs: []\n"
            "no_impact: 示例占位\n"
            "```\n"
            "````\n\n"
            "## Docs Impact\n\n"
            "```yaml\n"
            "impacted_docs: [docs/help/README.md]\n"
            "knowledge_pages: []\n"
            "no_impact: ''\n"
            "```\n"
        )
        r = extract_docs_impact(text)
        self.assertIsNotNone(r)
        self.assertEqual(r["impacted_docs"], ["docs/help/README.md"])
        self.assertEqual(r["no_impact"], "")


class TestLintDocsImpact(unittest.TestCase):
    """5.2 lint_docs_impact（tmp 项目根构造）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _mk(self, **kwargs):
        return _mk_project(self.tmpdir, **kwargs)

    def test_valid_block_zero_violations(self):
        """路径存在（全前缀形态）→ 零违规。"""
        _, spec_dir = self._mk(proposal_text=_PROPOSAL_WITH_BLOCK)
        self.assertEqual(lint_docs_impact(spec_dir, self.tmpdir), [])

    def test_d1_relative_form_zero_violations(self):
        """D1 示例形态（docs/help/ 相对路径，不含前缀）→ 零违规。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - guides/07-governance-safeguards.md\n"
            "knowledge_pages:\n  - domains/docs-help/_domain.md\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        self.assertEqual(lint_docs_impact(spec_dir, self.tmpdir), [])

    def test_created_before_cutoff_exempt(self):
        """created 早于截止 → 无块也全数豁免（返回空）。"""
        _, spec_dir = self._mk(created="2026-12-01", proposal_text="# P\n\n无块\n")
        self.assertEqual(lint_docs_impact(spec_dir, self.tmpdir), [])

    def test_created_on_cutoff_not_exempt(self):
        """created 等于截止当日 → 不豁免（缺块违规）。"""
        _, spec_dir = self._mk(created="2026-12-03", proposal_text="# P\n\n无块\n")
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertTrue(violations)
        self.assertIn("缺少 Docs Impact", violations[0])

    def test_created_missing_fail_closed(self):
        """.spec.yaml 缺 created → 按未豁免（fail-closed，缺块违规）。"""
        proot = Path(self.tmpdir)
        spec_dir = proot / "spec" / "changes" / "myspec"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / ".spec.yaml").write_text("title: 测试\n", encoding="utf-8")
        (spec_dir / "proposal.md").write_text("# P\n无块\n", encoding="utf-8")
        violations = lint_docs_impact(spec_dir, proot)
        self.assertTrue(violations)
        self.assertIn("缺少 Docs Impact", violations[0])

    def test_spec_yaml_corrupted_fail_closed(self):
        """.spec.yaml 不可解析 → 按未豁免（fail-closed）。"""
        proot = Path(self.tmpdir)
        spec_dir = proot / "spec" / "changes" / "myspec"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / ".spec.yaml").write_text(": : :\n  - [x\n", encoding="utf-8")
        (spec_dir / "proposal.md").write_text("# P\n无块\n", encoding="utf-8")
        violations = lint_docs_impact(spec_dir, proot)
        self.assertTrue(violations)
        self.assertIn("缺少 Docs Impact", violations[0])

    def test_no_proposal_md_passes(self):
        """无 proposal.md（尚未起草）→ 返回空，非本门职责。"""
        _, spec_dir = self._mk(created="2027-01-01", proposal_text=None)
        self.assertEqual(lint_docs_impact(spec_dir, self.tmpdir), [])

    def test_missing_path_violation(self):
        """声明路径主树不存在 → 逐条违规并列路径。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - docs/help/guides/no-such-page.md\n"
            "knowledge_pages: []\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("docs/help/guides/no-such-page.md", violations[0])
        self.assertIn("不存在", violations[0])

    def test_outside_domain_path_violation(self):
        """impacted_docs 填 docs/help 域外路径（裸形态按 base 相对解释后
        不存在）→ 仍被拦截，消息注明解释基准。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - core/deliverables.py\n"
            "knowledge_pages: []\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("core/deliverables.py", violations[0])
        self.assertIn("不存在", violations[0])

    def test_traversal_violation(self):
        """../ 穿越形态 → 越界违规（不做任意文件存在性检查器）。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - docs/help/../../core/deliverables.py\n"
            "knowledge_pages: []\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("越界", violations[0])

    def test_absolute_path_violation(self):
        """绝对路径 → 越界违规。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - /etc/passwd\n"
            "knowledge_pages: []\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("越界", violations[0])

    def test_knowledge_pages_boundary(self):
        """knowledge_pages 穿越形态脱离 spec/knowledge → 越界违规。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs: []\n"
            "knowledge_pages:\n  - spec/knowledge/../../docs/help/README.md\n"
            "no_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("越界", violations[0])

    def test_all_empty_violation(self):
        """三字段全空 → 违规（无影响也须以 no_impact 落字）。"""
        text = (
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs: []\nknowledge_pages: []\nno_impact: ''\n```\n"
        )
        _, spec_dir = self._mk(proposal_text=text)
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("三字段全空", violations[0])

    def test_no_impact_reason_passes(self):
        """无影响声明（no_impact 非空）→ 零违规。"""
        _, spec_dir = self._mk(proposal_text="# P\n\n" + _NO_IMPACT_BLOCK)
        self.assertEqual(lint_docs_impact(spec_dir, self.tmpdir), [])

    def test_missing_section_violation_with_prescription(self):
        """缺段 → 违规附补块处方指引。"""
        _, spec_dir = self._mk(proposal_text="# P\n\n## Why\n正文\n")
        violations = lint_docs_impact(spec_dir, self.tmpdir)
        self.assertEqual(len(violations), 1)
        self.assertIn("缺少 Docs Impact 声明段", violations[0])
        self.assertIn("处方", violations[0])


class TestPromotionIntegration(unittest.TestCase):
    """5.3 晋升集成（promotion._lint 执行器形态 + 真实 promote_drafted 链）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_lint_executor_shape_consistent(self):
        """_lint 执行器形态调用（fn 名解析）与直接调用返回一致。"""
        from core.pm_engine.promotion import _lint

        _, spec_dir = _mk_project(
            self.tmpdir, proposal_text="# P\n\n无块\n"
        )
        direct = lint_docs_impact(spec_dir, self.tmpdir)
        via_executor = _lint(
            Path(self.tmpdir), "myspec", MagicMock(), "lint_docs_impact", "docs-impact"
        )
        self.assertEqual(direct, via_executor)
        self.assertTrue(direct)  # 缺块夹具须产出违规，证明两条路径都真正执行

    def test_promote_drafted_blocks_with_prefix(self):
        """缺块 SPEC 晋升被拦：ok=False、STATE error 含 docs-impact 前缀。"""
        from core.pm_engine.promotion import (
            DOCS_IMPACT_LINT_MSG_PREFIX,
            promote_drafted,
        )
        from core.state_machine import StateMachine

        # 字面量钉住（EventBus 唤醒匹配敏感面，见 promotion.py 注释）
        self.assertEqual(DOCS_IMPACT_LINT_MSG_PREFIX, "docs-impact 声明 lint 未通过")

        proot, spec_dir = _mk_project(
            self.tmpdir, created="2027-01-01", proposal_text="# P\n\n无块\n"
        )
        (spec_dir / "tasks.md").write_text(
            "## 1. 阶段一\n\n- [x] 1.1 任务一\n", encoding="utf-8"
        )
        (spec_dir / ".spec.yaml").write_text(
            "created: 2027-01-01\ntitle: 测试中文标题\n", encoding="utf-8"
        )
        sm = StateMachine(proot / ".fenix" / "STATE.md", MagicMock())
        sm.add_spec("myspec", {"status": "drafted"})
        logger = MagicMock()
        with patch(
            "core.pm_engine.promotion._lint_deliverable_declarations", return_value=[]
        ), patch(
            "core.pm_engine.promotion._lint_tasks_parseable", return_value=[]
        ), patch(
            "core.pm_engine.promotion._lint_title", return_value=[]
        ):
            result = promote_drafted(proot, "myspec", state_machine=sm, logger=logger)
        self.assertFalse(result["ok"])
        self.assertTrue(result["violations"])
        entry = sm.read_one("myspec")
        self.assertEqual(entry["status"], "drafted")
        self.assertIn(DOCS_IMPACT_LINT_MSG_PREFIX + "：", entry.get("error", ""))

    def test_promote_drafted_pre_cutoff_spec_passes(self):
        """截止前注册的存量 SPEC：无块晋升不受本门影响。"""
        from core.pm_engine.promotion import promote_drafted
        from core.state_machine import StateMachine

        proot, spec_dir = _mk_project(
            self.tmpdir, created="2026-12-01", proposal_text="# P\n\n无块\n"
        )
        (spec_dir / "tasks.md").write_text(
            "## 1. 阶段一\n\n- [x] 1.1 任务一\n", encoding="utf-8"
        )
        (spec_dir / ".spec.yaml").write_text(
            "created: 2026-12-01\ntitle: 测试中文标题\n", encoding="utf-8"
        )
        sm = StateMachine(proot / ".fenix" / "STATE.md", MagicMock())
        sm.add_spec("myspec", {"status": "drafted"})
        with patch(
            "core.pm_engine.promotion._lint_deliverable_declarations", return_value=[]
        ), patch(
            "core.pm_engine.promotion._lint_tasks_parseable", return_value=[]
        ), patch(
            "core.pm_engine.promotion._lint_title", return_value=[]
        ):
            result = promote_drafted(
                proot, "myspec", state_machine=sm, logger=MagicMock()
            )
        self.assertTrue(result["ok"])

    def test_lint_exception_fail_open(self):
        """lint 函数自身抛异常 → _lint fail-open 返回空（WARNING 留痕）。"""
        from core.pm_engine.promotion import _lint_docs_impact

        proot, _ = _mk_project(self.tmpdir, proposal_text="# P\n")
        with patch(
            "core.deliverables.lint_docs_impact",
            side_effect=RuntimeError("boom"),
        ):
            self.assertEqual(_lint_docs_impact(proot, "myspec", MagicMock()), [])

    def test_missing_spec_dir_fail_open(self):
        """SPEC 目录缺失 → _lint 执行器早退返回空。"""
        from core.pm_engine.promotion import _lint_docs_impact

        proot = Path(self.tmpdir)
        self.assertEqual(_lint_docs_impact(proot, "ghost-spec", MagicMock()), [])


class TestExtractorIsolation(unittest.TestCase):
    """5.4 隔离守卫（design D5）：声明块不泄漏进 Deliverables 硬组。"""

    def test_block_paths_stay_out_of_hard_group(self):
        proot, spec_dir = _mk_project(self.tmpdir, proposal_text=None)
        # 含块 proposal：清单型声明 + 叙事交付行并存（守卫面覆盖块内两种
        # 字段的路径形态）
        (spec_dir / "proposal.md").write_text(
            "## What Changes\n\n- 新增 core/bar.py\n\n"
            "## Docs Impact\n\n```yaml\n"
            "impacted_docs:\n  - docs/help/guides/07-governance-safeguards.md\n"
            "knowledge_pages:\n  - spec/knowledge/domains/docs-help/_domain.md\n"
            "no_impact: ''\n```\n",
            encoding="utf-8",
        )
        typed = extract_paths_typed(spec_dir)
        leaked = [
            p
            for p in typed["deliverables"]
            if p.startswith("docs/help/") or p.startswith("spec/knowledge/")
        ]
        self.assertEqual(leaked, [])
        # references 软组允许（缺失仅审计留痕，无害）
        self.assertTrue(
            all(
                p.startswith(("docs/help/", "spec/knowledge/"))
                for p in typed["references"]
                if p.startswith(("docs/", "spec/"))
            )
        )

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)


class TestTemplateSkeleton(unittest.TestCase):
    """5.5 模板骨架断言（字符串锚点）。"""

    def test_template_contains_skeleton(self):
        template = (
            Path(__file__).resolve().parent.parent
            / "schemas" / "spec-driven" / "templates" / "proposal.md"
        )
        text = template.read_text(encoding="utf-8")
        self.assertIn("## Docs Impact", text)
        self.assertIn("impacted_docs", text)
        self.assertIn("knowledge_pages", text)
        self.assertIn("no_impact", text)
        # 骨架为 fenced yaml 形态
        self.assertIn("```yaml", text)
        # 四段既有结构仍在（追加而非替换）
        for section in ("## Why", "## What Changes", "## Capabilities", "## Impact"):
            self.assertIn(section, text)


class TestProgrammaticChannels(unittest.TestCase):
    """5.6 程序化通道补块断言（design D8）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _assert_compliant(self, proposal_text, proot, spec_dir):
        """产物过 extract 非 None、no_impact 非空、lint 零违规。"""
        (spec_dir / ".spec.yaml").write_text(
            "created: 2027-01-01\ntitle: 测试中文标题\n", encoding="utf-8"
        )
        (spec_dir / "proposal.md").write_text(proposal_text, encoding="utf-8")
        declaration = extract_docs_impact(proposal_text)
        self.assertIsNotNone(declaration, "程序化 proposal 须含可解析声明块")
        self.assertEqual(declaration["no_impact"], DOCS_IMPACT_NO_IMPACT_REASON)
        self.assertTrue(declaration["no_impact"])
        self.assertEqual(lint_docs_impact(spec_dir, proot), [])

    def test_code_review_channel(self):
        """code_review._proposal_md 产物自带合规声明块。"""
        from core.code_review import _proposal_md

        items = [
            {
                "severity": "major",
                "title": "示例问题",
                "category": "correctness",
                "file": "core/x.py",
                "line": 10,
                "description": "描述",
                "suggestion": "建议",
                "evidence": "证据",
            }
        ]
        text = _proposal_md("fix-cr-demo", items)
        proot, spec_dir = _mk_project(self.tmpdir, proposal_text=None)
        self._assert_compliant(text, proot, spec_dir)

    def test_family_channel(self):
        """family._do_legacy_fix_spec_bug_found 模板产物自带合规声明块。"""
        from core.pm_engine.family import FamilyGovernor

        proot, _ = _mk_project(self.tmpdir, proposal_text=None)
        pm = MagicMock()
        pm.project_root = proot
        pm.logger = MagicMock()
        governor = FamilyGovernor(pm)
        ok = governor._ensure_fix_spec_files("fix-myparent", "myparent")
        self.assertTrue(ok)
        # fix SPEC 落在自己的目录（spec/changes/fix-myparent/）
        fix_spec_dir = proot / "spec" / "changes" / "fix-myparent"
        text = (fix_spec_dir / "proposal.md").read_text(encoding="utf-8")
        self._assert_compliant(text, proot, fix_spec_dir)

    def test_cutoff_constant_semantics(self):
        """截止常量为 date 类型且落值为本 SPEC 合并当日（棘轮豁免锚点）。"""
        import datetime

        self.assertIsInstance(DOCS_IMPACT_CUTOFF, datetime.date)
        self.assertEqual(DOCS_IMPACT_CUTOFF, datetime.date(2026, 12, 3))


if __name__ == "__main__":
    unittest.main()
