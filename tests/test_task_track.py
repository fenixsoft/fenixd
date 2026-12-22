"""task-track 三层治理测试（tasks-md-tracking）：

R1 写入端格式契约：schema tasks instruction 的 MUST 约定（编号 + 点号）
R2 晋升 lint：lint_tasks_parseable 单元行为 + engine 并列调用语义
R3 解析端显式提示：CLI 警告行 + dashboard tasks_note 字段
附带：存量 spec tasks.md 零误拔回归（spec/changes/ 含 archive 全量枚举）。
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.deliverables import lint_tasks_parseable
from core.spec_gen import instructions, new_change, status

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _mk_change(root: Path, name: str) -> Path:
    new_change(root, name)
    return root / "spec" / "changes" / name


def _write_tasks(spec_dir: Path, text: str) -> None:
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "tasks.md").write_text(text, encoding="utf-8")
    # add-spec-title-promotion-gate：title 存在性晋升门上线，晋升链夹具须带
    # 非 title 违规的 .spec.yaml（mode 键留缺 → 保守 reviewing 语义不变）
    (spec_dir / ".spec.yaml").write_text("title: 测试中文标题\n", encoding="utf-8")


# ── R0 任务 id 语法（字母后缀为正形态）─────────────────────────────────


class TestTaskIdSyntax(unittest.TestCase):
    """任务 id 语法 = ``<组号>.<任务号>[可选小写字母后缀]``。

    2026-09-15 事故回归：只认 ``x.y`` 的解析/判定口径会把 planner 合法产出的
    ``1.2b`` / ``4.6b`` 判为「非数字 id」——勾选行被正则截断成 ``1.2``，产物
    硬门又整体拒绝 ``1.2b``，实现者如实上报反被拒（一轮完整成功的交付被误拦，
    并误标 provider-transient 原地重试烧穿预算）。本组锁定三处同源口径。
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        self.spec = "demo"

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _tasks(self, text: str):
        from core.run_task_track import parse_tasks_md
        _write_tasks(self.pr / "spec" / "changes" / self.spec, text)
        return parse_tasks_md(self.pr, self.spec)

    def test_suffix_not_truncated_in_ids(self):
        """字母后缀必须整体纳入 id（不得截断成 1.2）。"""
        all_ids, checked = self._tasks(
            "## 1. 阶段\n\n- [x] 1.1 a\n- [x] 1.2b b\n- [ ] 2.1c c\n")
        self.assertEqual(all_ids, ["1.1", "1.2b", "2.1c"])
        self.assertEqual(checked, {"1.1", "1.2b"})

    def test_multi_letter_suffix_line_not_truncated(self):
        """多字母后缀/子编号行（非法 id 形态）不得截断撞号成合法 id。

        item 1ca13787fcb4：``- [x] 1.2bc foo`` 曾被勾选行正则截断解析成
        ``1.2b``（与真实 ``1.2b`` 任务撞号）、``- [x] 1.2.3 foo`` 截断成
        ``1.2``；右边界 lookahead 上线后此类行整体不参与勾选解析。
        """
        all_ids, checked = self._tasks(
            "## 1. 阶段\n\n- [x] 1.2b b\n- [x] 1.2bc foo\n- [x] 1.2.3 foo\n")
        self.assertEqual(all_ids, ["1.2b"])
        self.assertEqual(checked, {"1.2b"})

    def test_is_task_id_accepts_suffixed(self):
        """is_task_id 与解析口径同源：接受后缀、拒绝非法形态。"""
        from core.run_task_track import is_task_id
        for ok in ("1.1", "1.2b", "4.6b", "12.34z"):
            self.assertTrue(is_task_id(ok), ok)
        for bad in ("abc", "1.2b3", "1.2B", "1", "1.2.3", "", None, 12, "1."):
            self.assertFalse(is_task_id(bad), bad)

    def test_task_create_subject_id_keeps_suffix(self):
        """run 产物 TaskCreate subject 的 id 提取同样保留字母后缀。"""
        from core.run_task_track import parse_run_task_done
        runs = self.pr / ".fenix" / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        lines = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "TaskCreate",
                 "input": {"subject": "Task 1.2b: 补 patch 语义锁定测试"}},
                {"type": "tool_use", "name": "TaskCreate",
                 "input": {"subject": "Task 4.6b: D8 patch 语义落地"}},
                {"type": "tool_use", "name": "TaskUpdate",
                 "input": {"taskId": 1, "status": "completed"}},
                {"type": "tool_use", "name": "TaskUpdate",
                 "input": {"taskId": 2, "status": "completed"}},
            ]}},
        ]
        run_file = runs / "impl-demo-1780000000.jsonl"
        run_file.write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n",
            encoding="utf-8")
        rd = parse_run_task_done(run_file)
        self.assertEqual(rd["done_ids"], {"1.2b", "4.6b"})

    def test_task_gap_extraction_keeps_suffix(self):
        """task-gap 文案的缺口 id 反解保留字母后缀（人工回炉清单不丢条目）。"""
        from core.pm_engine.task_reflow import _extract_gap_tasks
        self.assertEqual(
            _extract_gap_tasks("task-gap:未完成任务：1.2b、4.6、5.1a。"),
            ["1.2b", "4.6", "5.1a"],
        )

    def test_writeback_checks_suffixed_lines(self):
        """任务进度回写按 done_ids 精确对齐时认字母后缀行（不误当无关行）。"""
        from core.pm_engine.engine import PMEngine
        self.assertIsNotNone(
            PMEngine._TASK_LINE_RE.match("- [ ] 1.2b 补测试"),
            "回写行正则必须匹配字母后缀任务行",
        )
        m = PMEngine._TASK_LINE_RE.match("- [ ] 1.2b 补测试")
        self.assertEqual(m.group(4), "1.2b")


# ── R1 写入端格式契约 ──────────────────────────────────────────────────


class TestInstructionContract(unittest.TestCase):
    """tasks 生成指引必须固化 `## <编号>. <标题>` MUST 约定（task-track R1）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        self.change = "demo"
        _mk_change(self.pr, self.change)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _ins(self):
        return instructions(self.pr, "tasks", self.change)

    def test_instruction_contains_must_number_dot(self):
        ins = self._ins()
        text = ins["instruction"]
        self.assertIn("MUST", text)
        self.assertIn("编号", text)
        self.assertIn("点号", text)
        self.assertIn("## 1.", text)

    def test_template_group_headings_are_numbered_dotted(self):
        template = self._ins()["template"]
        headings = [
            line for line in template.split("\n") if line.startswith("## ")
        ]
        self.assertTrue(headings, "template 应含分组标题示例")
        for line in headings:
            self.assertRegex(line, r"^## \d+\. ")

    def test_instructions_and_status_zero_regression(self):
        # 存量契约：字段结构与既有调用方（fenix_spec.py CLI / fenix-new skill）不变
        ins = self._ins()
        for key in ("changeName", "artifactId", "outputPath", "instruction",
                    "template", "dependencies", "unlocks"):
            self.assertIn(key, ins)
        self.assertEqual(ins["outputPath"], "tasks.md")
        self.assertEqual(ins["changeName"], self.change)
        st = status(self.pr, self.change)
        self.assertIn("artifacts", st)
        ids = {a["id"] for a in st["artifacts"]}
        self.assertIn("tasks", ids)


# ── R2 晋升 lint ───────────────────────────────────────────────────────


class TestLintTasksParseable(unittest.TestCase):
    """lint_tasks_parseable 单元行为（与下游解析正则同源，点号可选双格式）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        self.spec_dir = self.pr / "spec" / "changes" / "demo"

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_missing_tasks_md_passes(self):
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_unnumbered_group_is_violation(self):
        _write_tasks(self.spec_dir, "# Tasks\n\n## 事项\n\n- [ ] 1.1 do it\n")
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("tasks.md", violations[0])

    def test_empty_file_is_violation(self):
        _write_tasks(self.spec_dir, "")
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("tasks.md", violations[0])

    def test_prose_only_is_violation(self):
        _write_tasks(self.spec_dir, "# Tasks\n\n随便写点说明，没有分组标题。\n")
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)

    def test_dotted_historical_format_passes(self):
        _write_tasks(
            self.spec_dir,
            "## 1. Setup\n\n- [ ] 1.1 a\n\n## 2. Core\n\n- [ ] 2.1 b\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_undotted_historical_format_passes(self):
        _write_tasks(
            self.spec_dir,
            "## 1 Setup\n\n- [ ] 1.1 a\n\n## 2 Core\n\n- [ ] 2.1 b\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_damaged_prefix_with_valid_groups_is_violation(self):
        """分组存在但任务行全部带损伤前缀（^- [x]）应触发违规（task-track R2 relint）。"""
        _write_tasks(
            self.spec_dir,
            "# Tasks\n\n## 1. Setup\n\n^- [x] 1.1 a\n^- [x] 1.2 b\n\n"
            "## 2. Core\n\n^- [x] 2.1 c\n",
        )
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("tasks.md", violations[0])
        self.assertIn("任务分组", violations[0])
        # 修正处方须提及 `- [ ]` 或 `- [x]` 行首形态
        self.assertIn("- [ ]", violations[0])
        self.assertIn("- [x]", violations[0])
        # 点名损伤特征 `^-`
        self.assertIn("^-", violations[0])

    def test_damaged_prefix_no_tasks_is_violation(self):
        """分组存在但任务行为空（无 checkbox）也应触发违规。"""
        _write_tasks(
            self.spec_dir,
            "# Tasks\n\n## 1. Setup\n\nsome prose\n\n## 2. Core\n\nmore prose\n",
        )
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("tasks.md", violations[0])

    def test_deliverables_block_with_numbered_groups_passes(self):
        # 本仓库 tasks.md 既有形态：## Deliverables 声明段 + 编号分组
        _write_tasks(
            self.spec_dir,
            "# Tasks\n\n## Deliverables\n\n```yaml\n"
            "- path: core/x.py\n  kind: new\n```\n\n## 1. 实现\n\n- [ ] 1.1 a\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_all_unnumbered_task_lines_are_violation(self):
        """2026-11-12 windows-native-support 事故形态：分组完好、任务行全部缺编号。

        宽松 checkbox 计数全命中、dashboard 展示解析器全不识别 → 任务清单
        显示为空。lint MUST 拦截（lint_tasks_text 新增缺编号违规分支）。
        """
        _write_tasks(
            self.spec_dir,
            "## 1. Setup\n\n- [ ] do a\n- [ ] do b\n\n## 2. Core\n\n- [ ] do c\n",
        )
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("tasks.md", violations[0])
        self.assertIn("任务分组", violations[0])
        # 点名缺编号行数与补编号处方
        self.assertIn("3 条", violations[0])
        self.assertIn("编号", violations[0])

    def test_partial_unnumbered_task_line_is_violation(self):
        """分组内混入缺编号行（其余带编号）同样拦截——下游按 id 静默丢弃该行。"""
        _write_tasks(
            self.spec_dir,
            "## 1. Setup\n\n- [ ] 1.1 a\n- [ ] stray line without id\n\n"
            "## 2. Core\n\n- [ ] 2.1 b\n",
        )
        violations = lint_tasks_parseable(self.spec_dir, self.pr)
        self.assertEqual(len(violations), 1)
        self.assertIn("1 条", violations[0])
        self.assertIn("stray line without id", violations[0])

    def test_verify_fix_section_unnumbered_lines_pass(self):
        """`## 验证修复` 段的无编号修复步是既有惯例（分组语境之外），不拦。"""
        _write_tasks(
            self.spec_dir,
            "## 1. Setup\n\n- [ ] 1.1 a\n\n## 验证修复\n\n"
            "- [x] 先复核失败有效性\n- [x] 按复核结论修复\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_h3_acceptance_subsection_unnumbered_lines_pass(self):
        """H3 装饰小节（register-revise-scenario 存量惯例：组内 `### Acceptance`
        验收勾选清单）同样豁免——任何层级非分组标题都退出分组语境。"""
        _write_tasks(
            self.spec_dir,
            "## 3. 回归验收\n\n- [x] 3.1 a\n\n### Acceptance\n\n"
            "- [x] `resolve_choice(\"x\", \"y\")` 命中\n- [x] 全量通过\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])

    def test_letter_suffix_task_ids_pass(self):
        """字母后缀 id（`1.2b`）是 run_task_track 单源语法的合法形态，不拦。"""
        _write_tasks(
            self.spec_dir,
            "## 1. Setup\n\n- [ ] 1.1a a\n- [x] 1.1b b\n",
        )
        self.assertEqual(lint_tasks_parseable(self.spec_dir, self.pr), [])


class TestPromotionLintTasks(unittest.TestCase):
    """engine._on_spec_drafted 并列调用 tasks.md 可解析性 lint（task-track R2）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        from core.pm_engine import PMEngine
        from core.state_machine import StateMachine
        self.logger = MagicMock()
        (self.pr / ".fenix").mkdir(parents=True, exist_ok=True)
        self.sm = StateMachine(self.pr / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(self.sm, MagicMock(), {"gates": {"promote_mode": "auto", "spec_review_mode": "never"}}, self.pr, self.logger)
        self.engine._on_spec_ready = MagicMock()
        self.spec_dir = self.pr / "spec" / "changes" / "demo"
        self.sm.add_spec("demo", {"priority": 5})

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _entry(self):
        return self.sm.read_one("demo")

    def test_unparseable_tasks_md_blocks_promotion(self):
        _write_tasks(self.spec_dir, "# Tasks\n\n## 事项\n\n- [ ] 1.1 x\n")

        self.engine._on_spec_drafted("demo")

        entry = self._entry()
        self.assertEqual(entry["status"], "drafted")
        self.assertIn("tasks.md", entry["error"])
        self.engine._on_spec_ready.assert_not_called()

    def test_dual_historical_formats_promote(self):
        # 点号可选双历史格式均不拦（分两个 change 验证）
        for name, heading in (("demo-dotted", "## 1. 标题"),
                              ("demo-undotted", "## 1 标题")):
            self.sm.add_spec(name, {"priority": 5})
            _write_tasks(self.pr / "spec" / "changes" / name,
                         f"{heading}\n\n- [ ] 1.1 a\n")
            self.engine._on_spec_drafted(name)
            self.assertEqual(self.sm.read_one(name)["status"], "ready", name)

    def test_fix_then_repromote_succeeds(self):
        _write_tasks(self.spec_dir, "## 事项\n\n- [ ] 1.1 x\n")
        self.engine._on_spec_drafted("demo")
        self.assertEqual(self._entry()["status"], "drafted")

        _write_tasks(self.spec_dir, "## 1. 修正后\n\n- [ ] 1.1 x\n")
        self.engine._on_spec_drafted("demo")
        self.assertEqual(self._entry()["status"], "ready")
        self.engine._on_spec_ready.assert_called_once_with("demo")

    def test_lint_crash_fails_open(self):
        _write_tasks(self.spec_dir, "## 事项\n")
        with patch("core.deliverables.lint_tasks_parseable",
                   side_effect=OSError("disk gone")):
            self.engine._on_spec_drafted("demo")
        self.assertEqual(self._entry()["status"], "ready")
        self.engine._on_spec_ready.assert_called_once_with("demo")
        self.logger.warning.assert_called()

    def test_missing_tasks_md_promotes(self):
        # tasks.md 缺失不拦晋升（fast-track 前置 spec 允许后补，core.deliverables
        # lint_tasks_parseable 契约）；目录须存在——目录整体缺失是另一独立判定
        # （code-review item aea24eef0e8e），见 test_missing_spec_dir_blocks_promotion
        self.spec_dir.mkdir(parents=True, exist_ok=True)
        (self.spec_dir / ".spec.yaml").write_text(
            "title: 测试中文标题\n", encoding="utf-8"
        )
        self.engine._on_spec_drafted("demo")
        self.assertEqual(self._entry()["status"], "ready")

    def test_missing_spec_dir_blocks_promotion(self):
        # SPEC 目录缺失（STATE 残留/归档竞态遗留）：两项 lint 门禁对缺失目录
        # fail-open 空转，晋升入口显式合成违规拦截并写 STATE error
        # （code-review item aea24eef0e8e）
        self.engine._on_spec_drafted("demo")
        entry = self._entry()
        self.assertEqual(entry["status"], "drafted")
        self.assertIn("目录缺失", entry["error"])
        self.engine._on_spec_ready.assert_not_called()


class TestExistingSpecsZeroMisfire(unittest.TestCase):
    """存量 spec tasks.md 全量回归：lint 零误拦（task-track 2.4）。

    预期违规集合（「该拦」的事故真阳性，非「误拦」；实现期 MUST NOT 改写
    事故 SPEC 文件，故按先例登记为预期违规而非修文件）：

    - ``fix-verify-serving-disk-reclaim``：任务 6.2 损伤形态
      （add-task-artifact-ownership-gate 判据命中历史事故，design
      「唯一预期违规」先例）；
    - ``windows-native-support``：全文件任务行缺数字编号
      （2026-11-12 事故本尊，lint_tasks_text 缺编号判据的真阳性；用户裁决
      「改 task.md 不重要，改 lint」——文件保持事故原样作活体回归样本，
      该 SPEC 收口重派时按 relint 门走人工修复，届时删除本豁免）；
    - ``add-distill-run-work-summary``：任务行 id 后直接接反引号
      （`- [x] 1.1\`_spawn_once\`...`，id 与描述间无空格）——dashboard
      严格解析器 `^- \[(x| )\] (\d+\.\d+) (.+)$` 同样不匹配，属同事故类
      潜伏实例（任务清单同样显示为空），真阳性非误拦。

    其余任何文件出现违规即判误拦失败。
    """

    _EXPECTED_VIOLATIONS = frozenset(
        {
            "spec/changes/fix-verify-serving-disk-reclaim/tasks.md",
            "spec/changes/windows-native-support/tasks.md",
            "spec/changes/add-distill-run-work-summary/tasks.md",
        }
    )

    def test_all_existing_tasks_md_pass_lint(self):
        changes_dir = PROJECT_ROOT / "spec" / "changes"
        tasks_files = sorted(changes_dir.rglob("tasks.md"))
        self.assertTrue(tasks_files, "仓库应存在存量 tasks.md")
        misfired = []
        for tf in tasks_files:
            violations = lint_tasks_parseable(tf.parent, PROJECT_ROOT)
            if violations:
                rel = str(tf.relative_to(PROJECT_ROOT))
                if rel in self._EXPECTED_VIOLATIONS:
                    # 事故真阳性：新判据命中历史事故任务行，非误拦
                    continue
                misfired.append((rel, violations))
        self.assertEqual(
            misfired, [],
            f"存量 spec 存在 lint 误拦: {misfired}",
        )


# ── R3 解析端显式提示 ──────────────────────────────────────────────────


class TestCliWarning(unittest.TestCase):
    """fenix_process.py CLI 三态：正常解析 / 空解析警告 / 无文件静默。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        # fenix_process.py 的 PROJECT_ROOT 按 `.fenix/bin/` 部署布局推断
        # （__file__.parent.parent.parent），夹具复刻同构布局。
        # tui-triage-revamp 起脚本复用 core/dashboard/data.py 数据层——
        # 真实部署每个项目都有 .fenix/core（agent-config 部署），夹具同构补齐。
        (self.pr / ".fenix" / "bin").mkdir(parents=True)
        shutil.copy(PROJECT_ROOT / "bin" / "fenix_process.py",
                    self.pr / ".fenix" / "bin" / "fenix_process.py")
        # 软链源按所在检出形态解析：主树有 .fenix/core 部署软链；裸 worktree /
        # CI 检出无该运行时软链（.fenix/* 被 gitignore，不随建树产生）——
        # symlink_to 对悬空目标不报错，夹具会静默产出不可导入的坏链接，
        # 故缺失时回退仓库根 core/ 包（与部署软链指向同一份代码）。
        core_src = PROJECT_ROOT / ".fenix" / "core"
        if not core_src.exists():
            core_src = PROJECT_ROOT / "core"
        try:
            (self.pr / ".fenix" / "core").symlink_to(
                core_src, target_is_directory=True)
        except OSError:
            shutil.copytree(core_src,
                            self.pr / ".fenix" / "core",
                            ignore=shutil.ignore_patterns("__pycache__"))
        (self.pr / ".fenix" / "STATE.md").write_text(
            "# Fenix Harness State\n\n## Specs\n\n"
            "### cli-a\n\n- status: drafted\n- priority: 5\n\n"
            "### cli-b\n\n- status: drafted\n- priority: 5\n\n"
            "### cli-c\n\n- status: drafted\n- priority: 5\n",
            encoding="utf-8",
        )
        changes = self.pr / "spec" / "changes"
        _write_tasks(changes / "cli-a",
                     "## 1. 分组\n\n- [ ] 1.1 任务项\n")
        _write_tasks(changes / "cli-b",
                     "# Tasks\n\n## 事项\n\n- [ ] 1.1 任务项\n")
        # cli-c：无 tasks.md

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _run(self, spec: str) -> str:
        result = subprocess.run(
            [sys.executable, str(self.pr / ".fenix" / "bin" / "fenix_process.py"), spec],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_unparseable_tasks_md_prints_warning(self):
        out = self._run("cli-b")
        self.assertIn("tasks.md", out)
        self.assertIn("未解析出任务", out)
        # 其余区块不受影响
        self.assertIn("下一步", out)

    def test_parseable_tasks_md_no_warning(self):
        out = self._run("cli-a")
        self.assertIn("tasks.md 进展", out)
        self.assertNotIn("未解析出任务", out)

    def test_missing_tasks_md_silent(self):
        out = self._run("cli-c")
        self.assertNotIn("tasks.md 进展", out)
        self.assertNotIn("未解析出任务", out)

    def test_undotted_format_still_parses(self):
        # 点号可选兼容：无点号分组正常展示任务区块（不触发警告）
        _write_tasks(self.pr / "spec" / "changes" / "cli-a",
                     "## 1 分组\n\n- [ ] 1.1 任务项\n")
        out = self._run("cli-a")
        self.assertIn("tasks.md 进展", out)
        self.assertNotIn("未解析出任务", out)


class TestDashboardTasksNote(unittest.TestCase):
    """dashboard tasks_note 字段：三态（正常 None / 空解析提示 / 无文件 None）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pr = Path(self.tmpdir)
        (self.pr / ".fenix").mkdir(parents=True, exist_ok=True)
        changes = self.pr / "spec" / "changes"
        _write_tasks(changes / "a",
                     "## 1. 分组\n\n- [ ] 1.1 任务项\n")
        _write_tasks(changes / "b",
                     "# Tasks\n\n## 事项\n\n- [ ] 1.1 任务项\n")
        _write_tasks(changes / "d",
                     "## 1 分组\n\n- [ ] 1.1 任务项\n")
        # c：无 tasks.md

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _note(self, spec: str):
        from core.dashboard.data import tasks_note
        return tasks_note(self.pr, spec)

    def test_parseable_is_none(self):
        self.assertIsNone(self._note("a"))

    def test_unparseable_gets_note(self):
        note = self._note("b")
        self.assertIsNotNone(note)
        self.assertIn("未解析出任务", note)

    def test_missing_is_none(self):
        self.assertIsNone(self._note("c"))

    def test_undotted_format_is_none(self):
        self.assertIsNone(self._note("d"))

    def test_spec_detail_includes_tasks_note(self):
        from core.dashboard.data import spec_detail
        from core.state_machine import StateMachine
        sm = StateMachine(self.pr / ".fenix" / "STATE.md", MagicMock())
        sm.add_spec("b", {"priority": 5})
        entry = sm.read_one("b")
        detail = spec_detail(self.pr, "b", entry)
        self.assertIn("tasks_note", detail)
        self.assertIn("未解析出任务", detail["tasks_note"])
        self.assertEqual(detail["tasks"], [])


if __name__ == "__main__":
    unittest.main()
