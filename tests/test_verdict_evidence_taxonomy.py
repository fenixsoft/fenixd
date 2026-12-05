"""add-verdict-evidence-taxonomy 单元测试（任务 4.1 / 4.2）。

覆盖：
  1. verdict_check 纯校验器：分类缺失→不合规；product-bug 误挂 warning 被强制
     failed；evidence 非空校验；旧格式 report.json（无 classification/evidence）
     仍能被 validate_report 标记为不合规（驱动补全）。
  2. pm_engine 采纳处：证据分类校验失败→重试→仍失败→blocked-env + 告警；
     product-bug 误挂 warning 被强制 failed 并标注 status_corrected；
     warning 连续 2 轮→triage 升级告警 + 下一轮优先复核注入（triage_recheck.json）。
  3. 消费方兼容：合成报告引用 evidence 而非重复渲染；parse_bugs 露出 classification；
     旧格式 report.json 解析不崩。
  4. 真实夹具（任务 4.2）：v2-config-page 00:14 报告（11 warning / 3 failed 无证据）
     —— 全部产出分类与证据后，属于产品缺陷的被强制 failed。
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ───────────────────────── verdict_check 纯校验器 ─────────────────────────


class TestVerdictCheck(unittest.TestCase):
    """verdict_check.py 核心校验逻辑（不依赖 pm_engine / 文件 IO 为主）。"""

    def test_whitewash_zero_pass_not_verified(self):
        """洗白不变量：0/15 全失败判 verified = 违规（help-center 事故形态）。"""
        from core.verdict_check import whitewash_violations
        scenarios = [
            {"scenario_id": f"s{i}", "status": "fail", "classification": "env"}
            for i in range(15)
        ]
        v = whitewash_violations(scenarios, "verified")
        self.assertEqual(len(v), 2, "0 通过与 env 失败两条都应命中")
        self.assertIn("0/15", v[0])

    def test_whitewash_env_fail_blocks_even_with_passes(self):
        """洗白不变量：有通过但存在 env 失败 → 仍不得 verified。"""
        from core.verdict_check import whitewash_violations
        scenarios = [
            {"scenario_id": "s1", "status": "pass"},
            {"scenario_id": "s2", "status": "fail", "classification": "env"},
        ]
        v = whitewash_violations(scenarios, "verified")
        self.assertEqual(len(v), 1)
        self.assertIn("s2", v[0])

    def test_whitewash_legit_mix_passes(self):
        """全 PASS 或 bug-found 不受限。"""
        from core.verdict_check import whitewash_violations
        self.assertEqual(
            whitewash_violations(
                [{"scenario_id": "s1", "status": "pass"}], "verified"), [])
        self.assertEqual(
            whitewash_violations(
                [{"scenario_id": "s1", "status": "fail",
                  "classification": "env"}], "bug-found"), [])
        # 非 env 非零通过（如 test-defect 单点失败 + 其余通过）不属洗白，
        # 交既有修复链处理
        self.assertEqual(
            whitewash_violations(
                [{"scenario_id": "s1", "status": "pass"},
                 {"scenario_id": "s2", "status": "fail",
                  "classification": "test-defect"}], "verified"), [])

    def test_env_whitewash_gate_blocks_and_escalates(self):
        """_env_whitewash_gate：0 通过 + verified → 阻塞 + 冻结计数 + admin 呼叫 + 人工告警。"""
        import tempfile
        from pathlib import Path as _Path
        from unittest.mock import MagicMock
        from core.pm_engine.verification import VerificationPipeline

        tmp = _Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        spec_dir = tmp / ".fenix" / "verify-progress" / "s1"
        spec_dir.mkdir(parents=True)
        (spec_dir / "report.json").write_text(json.dumps({
            "summary": {"total": 2, "done": 2},
            "scenarios": [
                {"scenario_id": "s1", "status": "fail", "classification": "env",
                 "evidence": {"failed_assertions": ["x"]}},
                {"scenario_id": "s2", "status": "fail", "classification": "env",
                 "evidence": {"failed_assertions": ["y"]}},
            ],
        }), encoding="utf-8")

        pm = MagicMock()
        pm.project_root = tmp
        pm.state_machine.read_one.return_value = {"status": "testing"}
        # code-review 3a39bcdb19d0 起阻塞轮计数经 state_machine.bump_counters
        # 锁内原子递增并落盘（update_spec 不再回写计数字段）；替身返回递增后
        # 快照，否则 MagicMock 返回值无法参与 >= 比较且升级通道被函数级
        # except 整体吞掉。
        pm.state_machine.bump_counters.return_value = {"_env_block_rounds": 1}
        pipeline = VerificationPipeline.__new__(VerificationPipeline)
        pipeline._pm = pm

        allowed = pipeline._env_whitewash_gate("s1")
        self.assertFalse(allowed, "0 通过 + verified 必须被拦截")
        # 阻塞 + 轮次计数：计数经 bump_counters 原子递增落盘
        pm.state_machine.bump_counters.assert_called_once_with(
            "s1", {"_env_block_rounds": 1}
        )
        entry = pm.state_machine.update_spec.call_args[0]
        self.assertEqual(entry[0], "s1")
        self.assertEqual(entry[1]["status"], "blocked")
        self.assertNotIn(
            "_env_block_rounds", entry[1],
            "计数字段已改由 bump_counters 原子落盘，update_spec 不再回写",
        )
        # admin 呼叫 + 人工告警
        pm._send_human_escalation_alert.assert_called_once()

    def test_env_whitewash_gate_freezes_at_threshold(self):
        """连续第 2 轮 env 阻塞 → frozen 结构化冻结转人工。"""
        import tempfile
        from pathlib import Path as _Path
        from unittest.mock import MagicMock
        from core.pm_engine.verification import VerificationPipeline

        tmp = _Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        spec_dir = tmp / ".fenix" / "verify-progress" / "s1"
        spec_dir.mkdir(parents=True)
        (spec_dir / "report.json").write_text(json.dumps({
            "scenarios": [
                {"scenario_id": "s1", "status": "fail", "classification": "env",
                 "evidence": {"failed_assertions": ["x"]}},
            ],
        }), encoding="utf-8")

        pm = MagicMock()
        pm.project_root = tmp
        pm.state_machine.read_one.return_value = {"status": "blocked",
                                                  "_env_block_rounds": 1}
        # 替身返回递增后快照（读 1 + delta 1 = 2，恰达冻结阈值）；同上，
        # MagicMock 缺省返回值无法参与 >= 比较，升级通道会被整体吞掉。
        pm.state_machine.bump_counters.return_value = {"_env_block_rounds": 2}
        pipeline = VerificationPipeline.__new__(VerificationPipeline)
        pipeline._pm = pm

        self.assertFalse(pipeline._env_whitewash_gate("s1"))
        # 冻结态改走 freeze_for_human 单一入口（machine 来源标记 + 成对
        # 告警），不再 update_spec 直写冻结字段——机器冻结识别由结构化
        # 标记承担，error 不再携带「用户指令冻结」人工前缀（evo-add-…
        # stale-nudge 事故迭代：误用前缀曾令修订重验设计出口被
        # 「用户指令冻结须先解冻」前置门拒绝）。
        pm.state_machine.update_spec.assert_not_called()
        ff = pm.state_machine.freeze_for_human.call_args
        self.assertIsNotNone(ff, "冻结态必须经 freeze_for_human 落盘")
        self.assertEqual(ff.args[0], "s1")
        kw = ff.kwargs
        self.assertEqual(kw["signal_type"], "verify_env_blocked")
        self.assertEqual(kw["severity"], "critical")
        # 成对告警：alert_callback 是 PipelineContext.from_pm 包装的
        # _escalation_notifier（闭包转发到 pm._send_human_escalation_alert），
        # 直呼验证转发链路成立
        self.assertTrue(callable(kw["alert_callback"]))
        kw["alert_callback"](
            spec_name="s1", signal_type="verify_env_blocked", severity="critical",
            description="d", evidence="e", recommended_action="r",
        )
        pm._send_human_escalation_alert.assert_called_once()
        self.assertNotIn("用户指令冻结", kw["error"])
        self.assertIn("冻结转人工", kw["error"])

    def test_env_whitewash_gate_passes_clean_report(self):
        """全 PASS 报告放行。"""
        import tempfile
        from pathlib import Path as _Path
        from unittest.mock import MagicMock
        from core.pm_engine.verification import VerificationPipeline

        tmp = _Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        spec_dir = tmp / ".fenix" / "verify-progress" / "s1"
        spec_dir.mkdir(parents=True)
        (spec_dir / "report.json").write_text(json.dumps({
            "scenarios": [{"scenario_id": "s1", "status": "pass"}],
        }), encoding="utf-8")

        pm = MagicMock()
        pm.project_root = tmp
        pipeline = VerificationPipeline.__new__(VerificationPipeline)
        pipeline._pm = pm
        self.assertTrue(pipeline._env_whitewash_gate("s1"))
        pm.state_machine.update_spec.assert_not_called()

    def test_classification_missing_is_violation(self):
        from core.verdict_check import validate_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "fail", "assertion_results": []},
        ]}
        res = validate_report(report)
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["violations"]), 1)
        self.assertEqual(res["violations"][0]["scenario_id"], "s1")

    def test_classification_illegal_value_is_violation(self):
        from core.verdict_check import validate_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "warning",
             "classification": "bogus", "evidence": {"first_failed_step": "x"}},
        ]}
        res = validate_report(report)
        self.assertFalse(res["ok"])
        self.assertIn("取值非法", res["violations"][0]["reason"])

    def test_pass_scenario_needs_no_classification(self):
        from core.verdict_check import validate_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "pass",
             "assertion_results": [{"type": "step", "pass": True}]},
        ]}
        res = validate_report(report)
        self.assertTrue(res["ok"])
        self.assertEqual(res["classified"], [])

    def test_valid_product_bug_passes(self):
        from core.verdict_check import validate_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "failed",
             "classification": "product-bug",
             "evidence": {"failed_assertions": [
                 {"type": "element_visible", "selector": ".x",
                  "expected": "可见", "actual": "不存在"}]},
             # add-interaction-contract-and-per-assert-triage：逐断言归因
             "assertion_triage": [
                 {"assertion": "element_visible .x",
                  "classification": "product-bug", "evidence": "元素不存在"}]},
        ]}
        res = validate_report(report)
        self.assertTrue(res["ok"])
        self.assertEqual(res["classified"], ["s1"])

    def test_evidence_empty_is_violation(self):
        from core.verdict_check import validate_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "fail",
             "classification": "test-defect", "evidence": {}},
        ]}
        res = validate_report(report)
        self.assertFalse(res["ok"])
        self.assertIn("evidence 为空", res["violations"][0]["reason"])

    def test_enforce_status_mapping_product_bug_mislabeled_warning(self):
        from core.verdict_check import enforce_status_mapping
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "warning",
             "classification": "product-bug",
             "evidence": {"first_failed_step": "x"}},
            {"scenario_id": "s2", "status": "warning",
             "classification": "env",
             "evidence": {"first_failed_step": "y"}},
        ]}
        mapped = enforce_status_mapping(report)
        corrected = {c["scenario_id"]: c["to_status"] for c in mapped["corrected"]}
        # product-bug 误挂 warning → 强制 failed；env 允许 warning 不动
        self.assertEqual(corrected.get("s1"), "failed")
        self.assertNotIn("s2", corrected)
        self.assertEqual(report["scenarios"][0]["status"], "failed")
        self.assertTrue(report["scenarios"][0].get("status_corrected"))
        self.assertEqual(report["scenarios"][1]["status"], "warning")

    def test_old_format_without_classification_fields_is_noncompliant(self):
        """旧格式 report.json（无 classification/evidence）必须被标记不合规，
        驱动框架补全，不能静默放行（spec 兼容性但需补全）。"""
        from core.verdict_check import validate_report
        old = {"scenarios": [
            {"scenario_id": "s1", "status": "fail",
             "assertion_results": [], "screenshots": []},
        ]}
        res = validate_report(old)
        self.assertFalse(res["ok"])


# ─────────────────────── pm_engine 采纳处集成 ───────────────────────


class _PMEngineBase(unittest.TestCase):
    """公共夹具：临时项目根 + PMEngine（不真实派发）。"""

    def setUp(self):
        from core.pm_engine import PMEngine
        from core.state_machine import StateMachine
        from helpers import disable_escalation_chain

        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        self.logger = MagicMock()
        disable_escalation_chain(self.project_root)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.sm = StateMachine(self.project_root / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger)
        # 默认摆一个 testing 中的 spec
        real_handle = self.engine.handle_event
        self.engine.handle_event = MagicMock()
        try:
            self.sm.add_spec("v2-config-page", {"priority": 5})
            self.sm.transition("v2-config-page", "ready")
            self.sm.transition("v2-config-page", "implementing")
            self.sm.transition("v2-config-page", "implemented")
            self.sm.transition("v2-config-page", "testing")
        finally:
            self.engine.handle_event = real_handle

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _seed_report(self, report):
        vdir = self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False), encoding="utf-8")

    def _alerts(self):
        from core.admin_store import AdminStore
        return AdminStore(self.project_root, self.logger).read_all()


class TestVerdictAdoption(_PMEngineBase):
    """采纳处：证据分类校验 / 映射重写 / warning 升级（任务 4.1）。"""

    def test_missing_classification_blocks_to_blocked_env_after_retry(self):
        """分类缺失→judge 重试一次→仍缺→cause=violations（调用方 blocked+告警）。"""
        self._seed_report(_load_fixture("v2-config-page-report-0014.json"))
        # judge 重试仍返回「未补全」报告（与首次一致）
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=type("R", (), {"success": True, "error": None,
                                        "run_id": "j"})())
        ret = self.engine._verification._verify_verdict_evidence("v2-config-page", retry_judge=True)
        # fix-verdict-retry-misattribution：返回语义化结构，真二次违规 → cause=violations
        self.assertFalse(ret["ok"])
        self.assertEqual(ret["cause"], "violations")
        self.assertTrue(isinstance(ret["violations"], list))
        self.assertGreater(len(ret["violations"]), 0)  # 携带 validate_report 原始明细
        # 校验器确实重试了 judge 一次（首次不合规 + 一次重试）
        self.assertEqual(self.engine.agent_runner.run_planner.call_count, 1)

    def test_product_bug_mislabeled_warning_forced_failed(self):
        """product-bug 误挂 warning：采纳处强制 failed + 标注 status_corrected。"""
        report = _load_fixture("v2-config-page-report-0014.json")
        mislabeled = None
        # 注：归因文本须按场景区分（add-verdict-credibility-gate 批量查重门——
        # ≥3 场景归一化后逐字相同会被拒绝落盘）。本测试意图是 enforce_status_mapping
        # 而非批量归因，故 first_failed_step/triage 含场景 id 保持可区分。
        for sc in report["scenarios"]:
            if sc["status"] in ("fail", "warning"):
                scid = sc["scenario_id"]
                sc["classification"] = "test-defect"
                sc["evidence"] = {"first_failed_step": f"x_{scid}"}
                # 逐断言归因（add-interaction-contract-and-per-assert-triage）：
                # 全部失败断言单独归类为非 product-bug，方可被豁免路径放行
                sc["assertion_triage"] = [{
                    "assertion": f"step_failed_{scid}",
                    "classification": "test-defect",
                    "evidence": f"harness 缺陷（{scid}）",
                }]
        # 注入一个 LLM 漂移：product-bug 误挂 warning
        for sc in report["scenarios"]:
            if sc["status"] == "warning":
                sc["classification"] = "product-bug"
                sc["evidence"] = {"first_failed_step": "漂移悬置"}
                mislabeled = sc["scenario_id"]
                break
        assert mislabeled is not None
        self._seed_report(report)
        ret = self.engine._verification._verify_verdict_evidence("v2-config-page", retry_judge=True)
        self.assertTrue(ret["ok"])
        self.assertEqual(ret["cause"], "pass")
        reloaded = json.loads(
            (self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
             / "report.json").read_text(encoding="utf-8"))
        drifted = next(s for s in reloaded["scenarios"]
                       if s.get("classification") == "product-bug")
        self.assertEqual(drifted["status"], "failed")
        self.assertTrue(drifted.get("status_corrected"))

    def test_warning_two_rounds_triggers_triage_alert_and_recheck_injection(self):
        """连续 2 轮 warning → triage 升级告警 + 下一轮优先复核注入（design D4/D5）。"""
        # 第 1 轮：2 个 warning 场景（flaky/env）
        r1 = {"scenarios": [
            {"scenario_id": "w1", "status": "warning", "classification": "flaky",
             "evidence": {"first_failed_step": "s1"}},
            {"scenario_id": "w2", "status": "warning", "classification": "env",
             "evidence": {"first_failed_step": "s2"}},
            {"scenario_id": "p1", "status": "pass",
             "assertion_results": [{"type": "step", "pass": True}]},
        ]}
        self._seed_report(r1)
        triage1 = self.engine._verification._update_warning_streaks("v2-config-page")
        self.assertEqual(triage1, [])  # 第 1 轮不触发
        self.assertEqual(json.loads(
            (self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
             / "warning_streaks.json").read_text())["w1"], 1)
        # 第 2 轮：同样的 warning 场景继续
        r2 = {"scenarios": [
            {"scenario_id": "w1", "status": "warning", "classification": "flaky",
             "evidence": {"first_failed_step": "s1"}},
            {"scenario_id": "w2", "status": "warning", "classification": "env",
             "evidence": {"first_failed_step": "s2"}},
        ]}
        self._seed_report(r2)
        triage2 = self.engine._verification._update_warning_streaks("v2-config-page")
        # 候选为 [(scenario_id, 连续轮数), ...]（code-review 77a49621cfd3：
        # 告警文案取实际 streak）
        self.assertEqual({sid for sid, _ in triage2}, {"w1", "w2"})
        # 触发升级告警
        self.engine._verification._warning_stale_triage_alert("v2-config-page", triage2)
        alerts = [a for a in self._alerts()
                  if a.get("signal_type") == "warning_stale_triage"]
        self.assertEqual(len(alerts), 1)
        self.assertIn("w1", alerts[0]["description"])
        # 下一轮优先复核注入
        recheck = json.loads(
            (self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
             / "triage_recheck.json").read_text())
        self.assertEqual(set(recheck), {"w1", "w2"})

    def test_pass_or_failed_clears_streak(self):
        """PASS / failed 场景清零连续计数（design D4）。"""
        r1 = {"scenarios": [
            {"scenario_id": "w1", "status": "warning", "classification": "flaky",
             "evidence": {"first_failed_step": "s1"}},
        ]}
        self._seed_report(r1)
        self.engine._verification._update_warning_streaks("v2-config-page")  # 第1轮=1
        r2 = {"scenarios": [
            {"scenario_id": "w1", "status": "pass",
             "assertion_results": [{"type": "step", "pass": True}]},
        ]}
        self._seed_report(r2)
        self.engine._verification._update_warning_streaks("v2-config-page")  # 清零
        streaks = json.loads(
            (self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
             / "warning_streaks.json").read_text())
        self.assertEqual(streaks["w1"], 0)


# ─────────────────────── 消费方兼容（任务 3.1 / 4.2） ───────────────────────


class TestConsumerCompat(_PMEngineBase):
    """parse_bugs / 合成报告 引用 evidence（不重复渲染）。"""

    def test_parse_bugs_surfaces_classification(self):
        from core.dashboard.data import parse_bugs
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "fail",
             "classification": "product-bug",
             "evidence": {"failed_assertions": [
                 {"type": "element_visible", "selector": ".x",
                  "expected": "v", "actual": "a"}]},
             "assertion_results": [{"type": "element_visible", "pass": False,
                                    "message": "断言失败"}],
             "screenshots": ["/abs/s1.png"]},
        ]}
        self._seed_report(report)
        bugs = parse_bugs(self.project_root, "v2-config-page")
        self.assertEqual(len(bugs), 1)
        self.assertEqual(bugs[0]["classification"], "product-bug")
        self.assertIn("断言失败", bugs[0]["evidence"])

    def test_synthesized_report_references_evidence_not_rerender(self):
        from core.verify_report import synthesize_verification_report
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "fail", "classification": "product-bug",
             "evidence": {"failed_assertions": [
                 {"type": "element_visible", "selector": ".x",
                  "expected": "可见", "actual": "不存在"}]},
             "assertion_results": [{"type": "element_visible", "pass": False}],
             "screenshots": ["/abs/s1.png"]},
        ]}
        run_result = {"status": "bug-found", "spec": "v2-config-page", "bugs": [
            {"severity": "critical", "scenario_ids": ["s1"],
             "assertion_type": "element_visible",
             "description": "d", "root_cause": "rc",
             "evidence": {"message": "judge 侧稀疏证据"}},
        ]}
        self._seed_report(report)
        (self.project_root / ".fenix" / "verify-progress" / "v2-config-page"
         / ".fenix-run-result.json").write_text(
            json.dumps(run_result, ensure_ascii=False), encoding="utf-8")
        result = synthesize_verification_report(self.project_root, "v2-config-page")
        self.assertTrue(result["ok"])
        content = (self.project_root / "spec" / "changes" / "v2-config-page"
                   / "verification-report.md").read_text(encoding="utf-8")
        # 引用 report.json 的结构化证据（selector/expected/actual），非 judge 稀疏证据
        self.assertIn("## 真实产品 Bug", content)
        self.assertIn(".x", content)
        self.assertIn("可见", content)
        self.assertIn("不存在", content)
        # 场景结果表含分类列
        self.assertIn("| 场景 | 描述 | 状态 | 失败断言 | 分类 |", content)
        self.assertIn("product-bug", content)

    def test_old_format_report_parse_does_not_crash(self):
        """旧格式 report.json（无 classification/evidence）仍可由 parse_bugs 解析。"""
        from core.dashboard.data import parse_bugs
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "fail",
             "assertion_results": [], "screenshots": []},
        ]}
        self._seed_report(report)
        bugs = parse_bugs(self.project_root, "v2-config-page")
        # 旧格式（无 classification/evidence）仍能被解析，不崩溃；
        # 该 fail 场景按旧逻辑产 1 条 bug 行，classification 字段为 None（向后兼容）。
        self.assertEqual(len(bugs), 1)
        self.assertIsNone(bugs[0]["classification"])


class TestParseBugsStatusEnumAndClassification(_PMEngineBase):
    """parse_bugs 状态枚举对齐 + 分类过滤（裁决后失败场景不再从 Bug 列表消失）。

    背景（2026-09-04 排查 add-daily-self-review）：引擎写 status="fail"，
    裁决链 enforce_status_mapping / 裁决 Agent 自写报告产 status="failed"，
    parse_bugs 只认 ("fail", "error") → 裁决后失败场景（含 product-bug）整条
    从 Bug 列表消失，而失败截图 tab（直列目录）照常显示。
    """

    def test_failed_status_product_bug_is_listed(self):
        """status="failed"（裁决链写法）+ product-bug → 记 Bug，severity=major。"""
        from core.dashboard.data import parse_bugs
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "failed",
             "classification": "product-bug", "status_corrected": True,
             "assertion_results": [{"type": "element_visible", "pass": False,
                                    "message": "元素未渲染"}],
             "screenshots": ["/abs/s1_assert_fail.png"]},
        ]}
        self._seed_report(report)
        bugs = parse_bugs(self.project_root, "v2-config-page")
        self.assertEqual(len(bugs), 1)
        self.assertEqual(bugs[0]["severity"], "major")
        self.assertEqual(bugs[0]["classification"], "product-bug")
        self.assertTrue(bugs[0]["status_corrected"])
        self.assertEqual(bugs[0]["screenshots"], ["s1_assert_fail.png"])

    def test_failed_status_without_classification_still_listed(self):
        """status="failed" 且无 classification（裁决 Agent 旧式直写）→ 仍记 Bug。"""
        from core.dashboard.data import parse_bugs
        report = {"scenarios": [
            {"scenario_id": "s1", "status": "failed",
             "assertion_results": [{"type": "step", "pass": False}],
             "screenshots": []},
        ]}
        self._seed_report(report)
        bugs = parse_bugs(self.project_root, "v2-config-page")
        self.assertEqual(len(bugs), 1)
        self.assertIsNone(bugs[0]["classification"])

    def test_non_product_classification_excluded(self):
        """test-defect / flaky / env 归类的失败场景不进 Bug 列表（语义=产品 Bug）。"""
        from core.dashboard.data import parse_bugs
        report = {"scenarios": [
            # add-daily-self-review 真实形态：test-defect + 逐断言归因全非产品缺陷
            {"scenario_id": "s1", "status": "failed",
             "classification": "test-defect", "status_corrected": True,
             "assertion_results": [{"type": "element_visible", "pass": False}],
             "assertion_triage": [
                 {"assertion": "element_visible .x", "classification": "test-defect",
                  "evidence": "选择器不存在于 antd v6"}],
             "screenshots": ["/abs/s1_assert_fail.png"]},
            {"scenario_id": "s2", "status": "fail", "classification": "flaky",
             "assertion_results": [{"type": "step", "pass": False}],
             "screenshots": []},
            {"scenario_id": "s3", "status": "failed", "classification": "env",
             "assertion_results": [], "screenshots": []},
            {"scenario_id": "s4", "status": "failed", "classification": "product-bug",
             "assertion_results": [{"type": "text_contains", "pass": False}],
             "screenshots": []},
        ]}
        self._seed_report(report)
        bugs = parse_bugs(self.project_root, "v2-config-page")
        self.assertEqual([b["scenario_ids"][0] for b in bugs], ["s4"])


# ─────────────────── 真实夹具：v2-config-page 00:14（任务 4.2） ───────────────────


class TestV2ConfigPageFixture(_PMEngineBase):
    """用真实 00:14 报告作夹具：11 warning / 3 failed 无证据 → 补全后产品缺陷被强制 failed。"""

    def test_all_nonpass_get_classified_and_product_bugs_forced_failed(self):
        from core.verdict_check import validate_report, enforce_status_mapping
        raw = _load_fixture("v2-config-page-report-0014.json")
        res = validate_report(raw)
        # 现状：3 failed + 11 warning 全无 classification/evidence → 不合规
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["violations"]), 14)

        # 模拟 judge 补全：给每个非 PASS 场景补 classification + evidence，
        # 其中 3 个 failed 均判为 product-bug（按 spec 现状「属于产品缺陷的被强制 failed」）
        enriched = json.loads(json.dumps(raw))
        for sc in enriched["scenarios"]:
            if sc["status"] in ("fail", "warning"):
                sc["classification"] = "product-bug"
                sc["evidence"] = {"failed_assertions": [
                    {"type": "step", "selector": "", "expected": "通过",
                     "actual": "未通过"}]}
                sc["assertion_results"] = [{"type": "step", "pass": False,
                                            "message": "断言失败"}]
                sc["screenshots"] = ["/abs/err.png"]
                # 逐断言归因（add-interaction-contract-and-per-assert-triage）：
                # 每条失败断言单独归类
                sc["assertion_triage"] = [{
                    "assertion": "step_failed",
                    "classification": "product-bug",
                    "evidence": "产品缺陷",
                }]
        res2 = validate_report(enriched)
        self.assertTrue(res2["ok"])

        mapped = enforce_status_mapping(enriched)
        forced = [c["scenario_id"] for c in mapped["corrected"]]
        # product-bug MUST → failed：原本 3 个 fail + 11 个 warning 共 14 个非 PASS
        # 全判 product-bug → 全部被强制为 failed（warning 也按映射重写）。
        failed = [s for s in enriched["scenarios"] if s["status"] == "failed"]
        self.assertEqual(len(failed), 14)
        self.assertTrue(all(f["classification"] == "product-bug" for f in failed))
        # 3 个原本 fail（非 failed）+ 11 个 warning 全部被强制改状态（corrected=14）
        self.assertEqual(len(forced), 14)


class TestPostReadySettle(unittest.TestCase):
    """探针通过后静置 POST_READY_SETTLE_SECONDS 再放行开跑场景（白屏纵深三）。"""

    def test_probe_pass_sleeps_then_ok(self):
        import tempfile
        from pathlib import Path as _Path
        from unittest.mock import MagicMock, patch
        from core.pm_engine import verification as _vmod
        from core.pm_engine.verification import VerificationPipeline
        from core.verify_contract import ReadyProbe, VerifyContract

        tmp = _Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        scenarios = tmp / "test_scenarios.json"
        scenarios.write_text("[]", encoding="utf-8")

        pipeline = VerificationPipeline.__new__(VerificationPipeline)
        srv = MagicMock()
        srv.base_url = "http://127.0.0.1:1"
        contract = VerifyContract(ready=ReadyProbe(url="/", expect=200, timeout=1))

        # conftest 会话级把该常量置 0（避免各用例白等 10s），此处显式 patch
        # 一个非零哨兵值，保证「按该常量静置」这一接线断言仍然有齿。
        with patch.object(_vmod, "probe_ready",
                          return_value=(True, "就绪探针通过")), \
                patch.object(_vmod, "POST_READY_SETTLE_SECONDS", 7), \
                patch.object(_vmod.time, "sleep") as sleep_mock:
            ok, blocked, note = pipeline._finalize_static(
                srv, contract, scenarios, "主树")

        self.assertTrue(ok)
        self.assertFalse(blocked)
        sleep_mock.assert_called_once_with(7)
        self.assertIn("静置", note)

    def test_probe_fail_returns_without_settle(self):
        import tempfile
        from pathlib import Path as _Path
        from unittest.mock import MagicMock, patch
        from core.pm_engine import verification as _vmod
        from core.pm_engine.verification import VerificationPipeline
        from core.verify_contract import ReadyProbe, VerifyContract

        tmp = _Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        scenarios = tmp / "test_scenarios.json"
        scenarios.write_text("[]", encoding="utf-8")

        pipeline = VerificationPipeline.__new__(VerificationPipeline)
        srv = MagicMock()
        srv.base_url = "http://127.0.0.1:1"
        contract = VerifyContract(ready=ReadyProbe(url="/", expect=200, timeout=1))

        with patch.object(_vmod, "probe_ready",
                          return_value=(False, "就绪探针超时")), \
                patch.object(_vmod.time, "sleep") as sleep_mock:
            ok, blocked, note = pipeline._finalize_static(
                srv, contract, scenarios, "主树")

        self.assertFalse(ok)
        # 探针失败不应发生「静置」等待。patch 的是全局 time.sleep，可能被同进程
        # 其他后台线程调用，故断言「无任一 sleep 达到静置量级（≥1s）」而非
        # assert_not_called（原断言在全量并发下会被无关线程的短 sleep 击穿）。
        self.assertFalse(
            [c for c in sleep_mock.call_args_list
             if c.args and isinstance(c.args[0], (int, float)) and c.args[0] >= 1],
            "探针失败不得触发秒级静置等待")
        self.assertIn("就绪探针超时", note)


if __name__ == "__main__":
    unittest.main()
