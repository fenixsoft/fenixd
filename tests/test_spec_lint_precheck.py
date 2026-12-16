"""SPEC 起草声明 lint 预检强制门测试（evo-add-spec-draft-lint-precheck 4.1）。

背景（proposal）：2026-12-04/05 两个新 SPEC 起草先后触发引擎晋升 lint
ERROR——case1 build-ablation-eval-harness 漏中文标题、case2
add-evaluation-regression-suite kind 写成非法值 modified 且漏 Docs Impact
段，各耗一笔人工补丁提交。本 SPEC 把五项同源 lint 前置到起草收尾：
lint_draft 扩至五项（机器草稿落库闸门）+ fenix_spec.py lint CLI 子命令
（人工/交互起草预检）。

覆盖（对应 tasks.md 4.1 ①-⑤）：
① kind 非法值（modified）草稿被 lint_draft 与 CLI 同时拦下（case2 同型）
② 缺 title 草稿被 1.1 公开包装 lint_title 与 CLI 拦下（case1 回归），
   含 fix-cr- 精确前缀豁免、fix-* 泛前缀不豁免口径
③ 缺 Docs Impact 段被拦下（case2 回归）
④ 零违规目录 CLI 退出码 0 且 JSON 违规清单为空
⑤ 既有合法草稿经五项扩展后 lint_draft 不误报（回归，夹具对齐
   materialize_draft / code_review 草稿落盘形态；参照 tests/test_deliverable_lint.py 惯例）
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.evolution import draft_lint_items, lint_draft
from core.pm_engine.promotion import lint_title

REPO_ROOT = Path(__file__).resolve().parent.parent
FENIX_SPEC = REPO_ROOT / "bin" / "fenix_spec.py"

VALID_TITLE = "测试中文标题"
# ≥ DOCS_IMPACT_CUTOFF（2026-12-03，deliverables.py 棘轮豁免截止）：
# docs-impact lint 对 cutoff 前注册的存量全数豁免，夹具 created 必须落在
# 截止当日及之后才能让 docs-impact 检查真实生效
VALID_CREATED = "2026-12-05"

VALID_DECL = "- path: core/spec_lint_fixture_new.py\n  kind: new"
# case2 原形：kind 写成非法值 modified（合法枚举为 new/modify/delete/reference）
BAD_KIND_DECL = "- path: core/spec_lint_fixture_new.py\n  kind: modified"


def _tasks_md(decl: str) -> str:
    return (
        "# Tasks\n\n## Deliverables\n\n```yaml\n"
        + decl
        + "\n```\n\n## 1. 实现\n\n- [ ] 1.1 落地交付物\n"
    )


def _proposal_md(docs_impact: bool = True) -> str:
    text = "# Proposal\n\n目标：lint 预检测试夹具。\n"
    if docs_impact:
        text += (
            "\n## Docs Impact\n\n```yaml\n"
            "impacted_docs: []\n"
            "knowledge_pages: []\n"
            "no_impact: 测试夹具 SPEC，无文档影响\n"
            "```\n"
        )
    return text


def _spec_yaml(title: bool = True) -> str:
    text = f"schema: spec-driven\ncreated: {VALID_CREATED}\nmode: fast-track\n"
    if title:
        text += f"title: {VALID_TITLE}\n"
    return text


def _write_declared_file(pr: Path) -> None:
    """kind: new 声明路径在主树已存在——lint_declared 规则 13 有意放行
    （零误拦取向），夹具借此拿到零违规基线且不触发规则 11 孤儿拦截。"""
    f = pr / "core" / "spec_lint_fixture_new.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# fixture\n", encoding="utf-8")


def _build_spec(spec_dir: Path, pr: Path, *, title=True, docs_impact=True,
                decl=VALID_DECL, spec_yaml=True) -> Path:
    """装配最小五项零违规 SPEC 目录（可逐项摘除以构造违规形态）。"""
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "tasks.md").write_text(_tasks_md(decl), encoding="utf-8")
    (spec_dir / "proposal.md").write_text(_proposal_md(docs_impact), encoding="utf-8")
    if spec_yaml:
        (spec_dir / ".spec.yaml").write_text(_spec_yaml(title), encoding="utf-8")
    _write_declared_file(pr)
    return spec_dir


def _run_cli(project_root: Path, change: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(FENIX_SPEC), "lint", "--change", change,
         "--project", str(project_root)],
        capture_output=True, text=True, timeout=120,
    )


class _FixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)


class TestKindIllegalValueBlocked(_FixtureTest):
    """① kind 非法值（modified）草稿被 lint_draft 与 CLI 同时拦下（case2 同型）。"""

    def test_lint_draft_blocks_illegal_kind(self):
        d = _build_spec(self.pr / "spec" / "changes" / "demo", self.pr,
                        decl=BAD_KIND_DECL)
        violations = lint_draft(d, self.pr)
        self.assertTrue(violations, "kind 非法值必须产生违规")
        self.assertTrue(any("kind" in v for v in violations), violations)

    def test_cli_blocks_illegal_kind(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr,
                    decl=BAD_KIND_DECL)
        proc = _run_cli(self.pr, "demo")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["violations"], proc.stdout)


class TestMissingTitleBlocked(_FixtureTest):
    """② 缺 title 草稿被 1.1 公开包装与 CLI 拦下（case1 回归）。"""

    def test_public_wrapper_blocks_missing_title_line(self):
        # case1 原形：.spec.yaml 存在但无 title 行（fc98d9db542 补丁前形态）
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr, title=False)
        violations = lint_title(self.pr, "demo")
        self.assertEqual(len(violations), 1, violations)
        self.assertIn("title", violations[0])

    def test_public_wrapper_blocks_missing_spec_yaml(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr, spec_yaml=False)
        self.assertEqual(len(lint_title(self.pr, "demo")), 1)

    def test_public_wrapper_passes_valid_title(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr)
        self.assertEqual(lint_title(self.pr, "demo"), [])

    def test_fix_cr_exact_prefix_exempt_but_generic_fix_not(self):
        # 豁免口径与晋升端一致：精确 fix-cr- 前缀豁免，fix-* 泛前缀不豁免
        _build_spec(self.pr / "spec" / "changes" / "fix-cr-demo", self.pr, title=False)
        self.assertEqual(lint_title(self.pr, "fix-cr-demo"), [])
        _build_spec(self.pr / "spec" / "changes" / "fix-demo", self.pr, title=False)
        self.assertNotEqual(lint_title(self.pr, "fix-demo"), [])

    def test_cli_blocks_missing_title(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr, title=False)
        proc = _run_cli(self.pr, "demo")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertTrue(any("title" in v for v in payload["violations"]), proc.stdout)


class TestMissingDocsImpactBlocked(_FixtureTest):
    """③ 缺 Docs Impact 段被拦下（case2 回归）。"""

    def test_lint_draft_blocks_missing_docs_impact(self):
        d = _build_spec(self.pr / "spec" / "changes" / "demo", self.pr,
                        docs_impact=False)
        violations = lint_draft(d, self.pr)
        self.assertTrue(any("Docs Impact" in v for v in violations), violations)

    def test_cli_blocks_missing_docs_impact(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr,
                    docs_impact=False)
        proc = _run_cli(self.pr, "demo")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertTrue(
            any("Docs Impact" in v for v in payload["violations"]), proc.stdout
        )


class TestCliExitCodeContract(_FixtureTest):
    """④ 零违规目录 CLI 退出码 0 且 JSON 违规清单为空。"""

    def test_cli_zero_violation_exit_0_empty_list(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr)
        proc = _run_cli(self.pr, "demo")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["violations"], [])
        self.assertEqual(payload["violation_count"], 0)
        self.assertTrue(payload["ok"])

    def test_cli_missing_dir_is_usage_error(self):
        # 目录缺失按用法错误处置：五项 lint 对缺失目录均返回空清单，静默
        # 透传会让笔误的 change 名伪装成预检通过
        proc = _run_cli(self.pr, "ghost")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])


class TestValidDraftNoFalsePositive(_FixtureTest):
    """⑤ 既有合法草稿经五项扩展后 lint_draft 不误报（回归）。"""

    def test_valid_evo_style_draft_passes(self):
        # 对齐 materialize_draft 落盘形态：草稿在 .fenix/evolution/drafts/<id>/
        # （非 spec/changes/ 注册位），五项判定全部以目录为锚
        d = self.pr / ".fenix" / "evolution" / "drafts" / "abc123def456"
        d.mkdir(parents=True)
        (d / "tasks.md").write_text(_tasks_md(VALID_DECL), encoding="utf-8")
        (d / "proposal.md").write_text(_proposal_md(True), encoding="utf-8")
        (d / ".spec.yaml").write_text(_spec_yaml(True), encoding="utf-8")
        _write_declared_file(self.pr)
        self.assertEqual(lint_draft(d, self.pr), [])

    def test_codefix_style_draft_dir_title_exempt(self):
        # code-fix 草稿目录名 fix-cr-<slug>.<pid>.<ts> 以 fix-cr- 开头
        # （code_review.generate_fix_spec）：落库闸门 title 豁免与晋升端一致，
        # 其 .spec.yaml 模板无 title 行，不豁免会误杀整条修复管道
        d = self.pr / ".fenix" / "code-review" / "drafts" / (
            "fix-cr-demo.42.202612050000000000"
        )
        d.mkdir(parents=True)
        (d / "tasks.md").write_text(_tasks_md(VALID_DECL), encoding="utf-8")
        (d / "proposal.md").write_text(_proposal_md(True), encoding="utf-8")
        # 对齐 code_review._spec_yaml_content：无 title 行
        (d / ".spec.yaml").write_text(
            f"schema: spec-driven\ncreated: {VALID_CREATED}\nmode: fast-track\n",
            encoding="utf-8",
        )
        _write_declared_file(self.pr)
        self.assertEqual(lint_draft(d, self.pr), [])

    def test_draft_lint_items_assembles_five_items_in_order(self):
        _build_spec(self.pr / "spec" / "changes" / "demo", self.pr)
        items = draft_lint_items(self.pr / "spec" / "changes" / "demo", self.pr)
        self.assertEqual(
            [label for label, _fn in items],
            # 标签单源在 evolution.draft_lint_items；add-locale-driven-artifacts-and-titles
            # 任务 5.1-5.4 已把第三项由「中文标题」更名为「SPEC 标题」（晋升同源）
            ["Deliverables 声明", "tasks.md 可解析性", "SPEC 标题",
             "docs-impact", "integration_verify 声明"],
        )
        # 每项可调用零违规执行（合法夹具）
        for _label, fn in items:
            self.assertEqual(fn(), [])


if __name__ == "__main__":
    unittest.main()
