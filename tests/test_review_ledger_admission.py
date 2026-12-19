"""台账准入门（narrow-review-fix-loop）测试。

覆盖：
1. 准入谓词 finding_admitted（major+ 任意类别、minor 仅 correctness/security、
   info 一律不准入、regression- 豁免、all 档全准入、非 dict 不准入）；
2. upsert_findings 入口过滤（台账无丢弃痕迹、skipped_admission 计数、
   warn 留痕与零丢弃不留痕、all 档恒 0）；
3. 配置读取器（非法值回退缺省 + 告警）与 config_admin 写侧校验（词表外拒绝）；
4. 入账统计（ingest-stats.json 写入、read_progress.ingest_stats 透出、
   损坏回 null、抢救落账路径同样写统计）。

运行：python -m pytest tests/test_review_ledger_admission.py
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _mk_repo() -> Path:
    td = Path(tempfile.mkdtemp(prefix="adm-"))
    (td / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    return td


def _finding(**kw) -> dict:
    base = {
        "file": "core/a.py", "category": "correctness", "title": "问题标题。",
        "severity": "major", "description": "d", "suggestion": "s",
        "evidence": "e", "line": 1,
    }
    base.update(kw)
    return base


def _read_items(repo: Path) -> list:
    from core.code_review import read_items

    return list(read_items(repo).values())


class TestFindingAdmitted(unittest.TestCase):
    """准入谓词纯函数（review-ledger-admission 台账准入谓词场景）。"""

    def test_major_any_category_admitted(self):
        from core.code_review import finding_admitted

        for category in ("robustness", "correctness", "security", "consistency",
                         "maintainability", "perf", "any-future"):
            self.assertTrue(
                finding_admitted(_finding(category=category), "defect"),
                f"major {category} 应准入",
            )

    def test_critical_admitted(self):
        from core.code_review import finding_admitted

        self.assertTrue(finding_admitted(_finding(severity="critical"), "defect"))

    def test_minor_only_correctness_security(self):
        from core.code_review import finding_admitted

        self.assertTrue(finding_admitted(
            _finding(severity="minor", category="correctness"), "defect"))
        self.assertTrue(finding_admitted(
            _finding(severity="minor", category="security"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="minor", category="consistency"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="minor", category="maintainability"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="minor", category=""), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="minor", category=None), "defect"))

    def test_minor_category_normalized(self):
        # 大小写 / 首尾空白归一后命中集合
        from core.code_review import finding_admitted

        self.assertTrue(finding_admitted(
            _finding(severity="minor", category="  Correctness "), "defect"))
        self.assertTrue(finding_admitted(
            _finding(severity="minor", category="SECURITY"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="minor", category=" Consistency "), "defect"))

    def test_info_never_admitted(self):
        from core.code_review import finding_admitted

        self.assertFalse(finding_admitted(
            _finding(severity="info", category="correctness"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="info", category=""), "defect"))

    def test_unknown_severity_not_admitted(self):
        from core.code_review import finding_admitted

        self.assertFalse(finding_admitted(
            _finding(severity="blocker", category="correctness"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="", category="correctness"), "defect"))

    def test_drift_severity_normalized(self):
        # 漂移值域经 normalize_severity 归一参与判别（high/medium→major、low→minor）
        from core.code_review import finding_admitted

        self.assertTrue(finding_admitted(
            _finding(severity="high", category="robustness"), "defect"))
        self.assertTrue(finding_admitted(
            _finding(severity="medium", category="robustness"), "defect"))
        self.assertTrue(finding_admitted(
            _finding(severity="low", category="correctness"), "defect"))
        self.assertFalse(finding_admitted(
            _finding(severity="low", category="consistency"), "defect"))

    def test_regression_prefix_exempt(self):
        # 回归来源豁免：不受档位与类别限制（含 regression-long-test + low）
        from core.code_review import finding_admitted

        self.assertTrue(finding_admitted(
            _finding(category="regression-error", severity="major"), "defect"))
        self.assertTrue(finding_admitted(
            _finding(category="regression-long-test", severity="low"), "defect"))
        self.assertTrue(finding_admitted(
            _finding(category="regression-error", severity="info"), "defect"))

    def test_all_policy_admits_everything(self):
        from core.code_review import finding_admitted

        for f in (
            _finding(severity="info", category="consistency"),
            _finding(severity="minor", category="maintainability"),
            _finding(severity="weird"),
            {"anything": True},
        ):
            self.assertTrue(finding_admitted(f, "all"), f"all 档恒准入: {f}")

    def test_non_dict_not_admitted(self):
        from core.code_review import finding_admitted

        self.assertFalse(finding_admitted("not-a-dict", "defect"))
        self.assertFalse(finding_admitted(None, "defect"))
        self.assertFalse(finding_admitted(["x"], "defect"))
        # 非 dict 在 all 档同样不准入（all 只放宽 dict 发现的档位判别）
        self.assertFalse(finding_admitted("not-a-dict", "all"))

    def test_policy_fallback_defect(self):
        # 词表外 policy 按 defect 档判别（config 读取器已回退，此处兜底同口径）
        from core.code_review import finding_admitted

        self.assertFalse(finding_admitted(
            _finding(severity="info", category="consistency"), "everything"))
        self.assertTrue(finding_admitted(_finding(), "everything"))


class TestUpsertAdmission(unittest.TestCase):
    """upsert_findings 入口过滤（入口丢弃与计数场景）。"""

    def setUp(self):
        self.repo = _mk_repo()

    def tearDown(self):
        shutil.rmtree(str(self.repo.parent), ignore_errors=True)

    def test_dropped_findings_leave_no_trace(self):
        # 100 条发现，80 条不准入：台账新增+更新合计 20、skipped_admission=80、
        # 台账文件中不存在那 80 条的任何痕迹（含 alias_titles）
        from core.code_review import upsert_findings

        findings = []
        for i in range(20):
            findings.append(_finding(
                file=f"core/ok{i}.py", title=f"缺陷 {i}。"))
        for i in range(80):
            findings.append(_finding(
                file=f"core/noise{i}.py", title=f"评判 {i}。",
                severity="info", category="consistency"))
        stats = upsert_findings(self.repo, findings, "code-review-1", "scheduled")
        self.assertEqual(stats["inserted"], 20)
        self.assertEqual(stats["updated"], 0)
        self.assertEqual(stats["skipped_admission"], 80)
        items = _read_items(self.repo)
        self.assertEqual(len(items), 20)
        files = {it["file"] for it in items}
        for i in range(80):
            self.assertNotIn(f"core/noise{i}.py", files)
        raw = (self.repo / ".fenix" / "code-review" / "items.jsonl").read_text(
            encoding="utf-8")
        self.assertNotIn("评判", raw)

    def test_zero_drop_no_warn_log(self):
        from core.code_review import upsert_findings

        with self.assertNoLogs("fenixd.code_review", level="WARNING"):
            stats = upsert_findings(
                self.repo, [_finding()], "code-review-2", "scheduled")
        self.assertEqual(stats["skipped_admission"], 0)

    def test_drop_warn_log_once(self):
        from core.code_review import upsert_findings

        findings = [
            _finding(file="core/ok.py", title="缺陷。"),
            _finding(severity="info", category="consistency", file="core/n1.py", title="评 1。"),
            _finding(severity="info", category="consistency", file="core/n2.py", title="评 2。"),
        ]
        with self.assertLogs("fenixd.code_review", level="WARNING") as cm:
            stats = upsert_findings(findings=findings, project_root=self.repo,
                                    review_id="code-review-3", review_kind="scheduled")
        self.assertEqual(stats["skipped_admission"], 2)
        warns = [m for m in cm.output if "台账准入" in m]
        self.assertEqual(len(warns), 1, "有丢弃时恰一条 warn")
        self.assertIn("code-review-3", warns[0])
        self.assertIn("defect", warns[0])
        self.assertIn("2", warns[0])

    def test_all_policy_constant_zero(self):
        # all 档恒准入：skipped_admission 恒 0
        from core.code_review import upsert_findings

        cfg = self.repo / ".fenix" / "config.yaml"
        cfg.write_text(
            "admin:\n  code_review:\n    ledger_admission: all\n",
            encoding="utf-8")
        findings = [
            _finding(severity="info", category="consistency",
                     file="core/n1.py", title="评 1。"),
            _finding(severity="minor", category="maintainability",
                     file="core/n2.py", title="评 2。"),
        ]
        stats = upsert_findings(self.repo, findings, "code-review-4", "scheduled")
        self.assertEqual(stats["skipped_admission"], 0)
        self.assertEqual(stats["inserted"], 2)
        self.assertEqual(len(_read_items(self.repo)), 2)

    def test_dropped_not_participating_in_similarity(self):
        # 准入不准入的发现不参与相似合并、不写 alias_titles
        from core.code_review import read_items, upsert_findings

        upsert_findings(self.repo, [_finding(title="同函数内未关闭的文件句柄。")],
                        "code-review-1", "scheduled")
        existing = _read_items(self.repo)[0]
        findings = [
            # 不准入：与既有条目同文件邻域、标题高度相似——不得合并进既有条目
            _finding(severity="info", category="consistency",
                     title="同函数内未关闭的文件句柄，应使用上下文管理器。",
                     line=2, file="core/a.py"),
            # 准入：相似命中既有条目
            _finding(title="同函数内未关闭的文件句柄风险。", line=3),
        ]
        stats = upsert_findings(self.repo, findings, "code-review-2", "scheduled")
        self.assertEqual(stats["skipped_admission"], 1)
        self.assertEqual(stats["merged_similar"], 1)
        self.assertEqual(stats["inserted"], 0)
        items = {it["item_id"]: it for it in _read_items(self.repo)}
        self.assertEqual(len(items), 1)
        rec = items[existing["item_id"]]
        self.assertEqual(rec["status"], "open")
        self.assertNotIn("应使用上下文管理器。", (rec.get("alias_titles") or [])[0:1])
        alias_norms = [a for a in (rec.get("alias_titles") or [])]
        self.assertEqual(alias_norms, ["同函数内未关闭的文件句柄风险。"])

    def test_admission_before_fingerprint_all_kinds(self):
        # 准入对所有 review_kind 一致生效（scheduled / manual_full / manual_window）
        from core.code_review import upsert_findings

        for kind in ("scheduled", "manual_full", "manual_window", "impl-ocr",
                     "regression-fix"):
            repo = _mk_repo()
            try:
                stats = upsert_findings(
                    repo,
                    [_finding(severity="info", category="consistency",
                              title=f"评 {kind}。", file=f"core/{kind}.py")],
                    "code-review-k", kind)
                self.assertEqual(stats["skipped_admission"], 1, kind)
                self.assertEqual(len(_read_items(repo)), 0, kind)
            finally:
                shutil.rmtree(str(repo.parent), ignore_errors=True)

    def test_config_reader_invalid_fallback_with_warning(self):
        # 配置读取器：非法值回退 defect 并经告警通道留痕
        from core.config import ConfigLoader

        cfg = ConfigLoader.get_code_review_config(
            {"admin": {"code_review": {"ledger_admission": "everything"}}})
        self.assertEqual(cfg["ledger_admission"], "defect")
        cfg2 = ConfigLoader.get_code_review_config(
            {"admin": {"code_review": {"ledger_admission": 42}}})
        self.assertEqual(cfg2["ledger_admission"], "defect")
        cfg3 = ConfigLoader.get_code_review_config(
            {"admin": {"code_review": {"ledger_admission": None}}})
        self.assertEqual(cfg3["ledger_admission"], "defect")

    def test_config_reader_valid_values(self):
        from core.config import ConfigLoader

        self.assertEqual(
            ConfigLoader.get_code_review_config(
                {"admin": {"code_review": {"ledger_admission": "all"}}}
            )["ledger_admission"],
            "all",
        )
        self.assertEqual(
            ConfigLoader.get_code_review_config({})["ledger_admission"],
            "defect",
        )


class TestConfigAdminValidation(unittest.TestCase):
    """config_admin 写侧校验：词表外 400 拒绝（设置页保存链）。"""

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="adm-cfg-"))
        (self.tmpdir / ".fenix").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(str(self.tmpdir), ignore_errors=True)

    def test_out_of_vocab_rejected(self):
        from core.dashboard.data import write_config

        r1 = write_config(self.tmpdir, {"code_review": {"ledger_admission": "everything"}})
        self.assertFalse(r1["ok"])
        r2 = write_config(self.tmpdir, {"code_review": {"ledger_admission": 42}})
        self.assertFalse(r2["ok"])
        # 合法值放行且回显
        r3 = write_config(self.tmpdir, {"code_review": {"ledger_admission": "all"}})
        self.assertTrue(r3["ok"], r3)
        from core.dashboard.data import read_config

        echoed = read_config(self.tmpdir)
        self.assertEqual(echoed["code_review"]["ledger_admission"], "all")

    def test_default_echo_defect(self):
        from core.dashboard.data import read_config

        echoed = read_config(self.tmpdir)
        self.assertEqual(echoed["code_review"]["ledger_admission"], "defect")


class TestIngestStats(unittest.TestCase):
    """入账统计落盘与读侧透出（入账统计落盘与读侧透出场景）。"""

    def setUp(self):
        self.repo = _mk_repo()

    def tearDown(self):
        shutil.rmtree(str(self.repo.parent), ignore_errors=True)

    def test_write_ingest_stats_and_read_progress(self):
        from core.code_review import read_progress, write_ingest_stats

        write_ingest_stats(self.repo, {
            "run_id": "code-review-1",
            "at": "2026-12-18T00:00:00+00:00",
            "policy": "defect",
            "inserted": 22,
            "updated": 5,
            "merged_similar": 3,
            "skipped_admission": 101,
        })
        p = read_progress(self.repo)
        stats = p.get("ingest_stats")
        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["skipped_admission"], 101)
        self.assertEqual(stats["policy"], "defect")
        self.assertEqual(stats["merged_similar"], 3)
        self.assertEqual(stats["inserted"], 22)
        # flock 原子覆盖写：二次写覆盖
        write_ingest_stats(self.repo, {
            "run_id": "code-review-2", "at": "2026-12-18T01:00:00+00:00",
            "policy": "defect", "inserted": 1, "updated": 0,
            "merged_similar": 0, "skipped_admission": 0,
        })
        self.assertEqual(
            read_progress(self.repo)["ingest_stats"]["run_id"], "code-review-2")

    def test_missing_or_corrupt_returns_none(self):
        from core.code_review import read_progress

        self.assertIsNone(read_progress(self.repo).get("ingest_stats"))
        path = self.repo / ".fenix" / "code-review" / "ingest-stats.json"
        path.write_text("not-json{{", encoding="utf-8")
        self.assertIsNone(read_progress(self.repo).get("ingest_stats"))
        path.write_text('"bare-string"', encoding="utf-8")
        self.assertIsNone(read_progress(self.repo).get("ingest_stats"))

    def test_salvage_path_writes_stats(self):
        # 抢救落账路径同样写统计（error 收场抢救共用 _salvage_upsert_and_writeoff_anchor）
        from core.code_review import read_progress
        from core.agent_runner import maintenance_runs as mr

        runner = type("R", (), {})()
        runner.project_root = self.repo
        runner.logger = None
        findings = [
            _finding(title="抢救缺陷。"),
            _finding(severity="info", category="consistency",
                     file="core/n.py", title="抢救评。"),
        ]
        inserted, updated, skipped, merged, _recurrence = (
            mr._salvage_upsert_and_writeoff_anchor(
                runner, run_id="code-review-9", review_kind="manual_full",
                findings=findings, anchor_reason="error_salvage",
                anchor_fail_label="锚写失败",
            )
        )
        self.assertEqual((inserted, updated, skipped, merged), (1, 0, 1, 0))
        stats = read_progress(self.repo).get("ingest_stats")
        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["run_id"], "code-review-9")
        self.assertEqual(stats["skipped_admission"], 1)
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["policy"], "defect")

    def test_salvage_path_no_anchor_without_ingest(self):
        # 零入账（含零丢弃）不写 pending-writeoff 锚，但统计文件照常覆盖写
        from core.code_review import read_pending_writeoff, read_progress
        from core.agent_runner import maintenance_runs as mr

        runner = type("R", (), {})()
        runner.project_root = self.repo
        runner.logger = None
        inserted, updated, skipped, merged, _recurrence = (
            mr._salvage_upsert_and_writeoff_anchor(
                runner, run_id="code-review-10", review_kind="manual_full",
                findings=[], anchor_reason="error_salvage",
                anchor_fail_label="锚写失败",
            )
        )
        self.assertEqual((inserted, updated, skipped, merged), (0, 0, 0, 0))
        self.assertEqual(read_pending_writeoff(self.repo), {})
        stats = read_progress(self.repo).get("ingest_stats")
        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["run_id"], "code-review-10")


if __name__ == "__main__":
    unittest.main()
