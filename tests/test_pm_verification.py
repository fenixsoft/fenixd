"""
Tests for PMEngine verification functionality.

Split from test_core.py as part of refactor-test-structure.
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, PropertyMock, AsyncMock

# Add project root to path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.state_machine import (
    StateMachine,
    StateParser,
    SpecStatus,
    VALID_TRANSITIONS,
    VERIFY_INFRA_ROUNDS_FIELD,
)
from core.pm_engine.verification import VerdictReadResult


class TestVerifierStaleResultGuard(unittest.TestCase):
    """.fenix-run-result.json 为全局共享单文件：verifier 判定消费前必须校验
    新鲜度（mtime ≥ 本次 run 起点）与归属（spec 匹配），否则陈旧重放会把
    旧结论（假 bug-found / 假 verified）套到当前轮次上。2026-08-28 实证：
    improve-failover-model-mapping-ui 的 09:41 旧判定在 12:21 重放。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.engine._enqueue = MagicMock()
        self.engine._on_spec_bug_found = MagicMock()
        # verified 成功路径会经 _task_completion_blocker 读 implementer 结果，
        # 与本守卫正交，隔离之（MagicMock runner 下该链路不 mock 不友好）。
        self.engine._task_completion_blocker = MagicMock(return_value=None)
        self.result_path = Path(self.tmpdir) / ".fenix" / ".fenix-run-result.json"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_impl_spec(self, name="quick-links-folders"):
        self.sm.add_spec(name, {"priority": 5})
        self.sm.transition(name, "ready")
        self.sm.transition(name, "implementing")
        self.sm.transition(name, "implemented")
        self.sm.transition(name, "testing")

    def _run_verify(self, run_epoch):
        from types import SimpleNamespace
        run_id = f"verify-quick-links-folders-{run_epoch}-a1"
        self.engine.agent_runner.run_verifier.return_value = SimpleNamespace(
            success=True, error=None, run_id=run_id,
        )
        self.engine._run_legacy_verification("quick-links-folders")

    def _write_result(self, spec, status, mtime_epoch=None):
        self.result_path.write_text(
            json.dumps({"spec": spec, "status": status, "role": "verifier"}))
        if mtime_epoch:
            import os
            os.utime(self.result_path, (mtime_epoch, mtime_epoch))

    def test_stale_same_spec_bugfound_archived_and_blocked(self):
        """陈旧同 spec bug-found → 归档 .stale-<ts> + blocked fail-closed。

        fix-verify-verdict-run-attribution D2 分支③：陈旧残留不再打回
        implemented 整轮重派（「replayed」归因把当轮验证整体作废的事故
        语义已移除），改归档备份后按「本轮未产出机器可读裁决」blocked。
        """
        self._make_impl_spec()
        now = int(time.time())
        self._write_result("quick-links-folders", "bug-found", mtime_epoch=now - 600)
        self._run_verify(now)  # 本次 run 晚于结果文件 → 陈旧
        e = self.sm.read_one("quick-links-folders")
        self.assertEqual(e["status"], "blocked")
        self.assertIn("本轮未产出机器可读裁决", str(e.get("error")))
        self.assertNotIn("replayed", str(e.get("error")))
        # 残留已留 .stale-<ts> 法证备份；共享文件本身保留原地（cfb586ca6556：
        # 共享收工票据 MUST NOT rename，防并发 spec 读取方按原路径读空）
        stale_backups = list(
            (Path(self.tmpdir) / ".fenix").glob(".fenix-run-result.json.stale-*"))
        self.assertEqual(len(stale_backups), 1)
        self.assertTrue(self.result_path.exists())

    def test_cross_spec_result_archived_and_blocked(self):
        """异 spec 残留（foreign-stamp）→ 归档 + blocked，不消费不重派。"""
        self._make_impl_spec()
        self._write_result("some-other-spec", "success")
        self._run_verify(int(time.time()))
        e = self.sm.read_one("quick-links-folders")
        self.assertEqual(e["status"], "blocked")
        self.assertIn("本轮未产出机器可读裁决", str(e.get("error")))
        self.assertNotIn("replayed", str(e.get("error")))
        stale_backups = list(
            (Path(self.tmpdir) / ".fenix").glob(".fenix-run-result.json.stale-*"))
        self.assertEqual(len(stale_backups), 1)

    def test_missing_result_not_treated_as_verified(self):
        """结果文件缺失 → 不得晋级 verified；legacy 路径按 D5 阻断为 blocked。"""
        self._make_impl_spec()
        self._run_verify(int(time.time()))
        e = self.sm.read_one("quick-links-folders")
        self.assertNotEqual(e["status"], "verified")
        self.assertEqual(e["status"], "blocked")
        self.assertIn("不可读", str(e.get("error")))

    def test_fresh_bugfound_still_counts(self):
        self._make_impl_spec()
        now = int(time.time())
        self._write_result("quick-links-folders", "bug-found", mtime_epoch=now - 5)
        self._run_verify(now)
        e = self.sm.read_one("quick-links-folders")
        self.assertEqual(e["status"], "bug-found")

    def test_fresh_verified_still_counts(self):
        self._make_impl_spec()
        now = int(time.time())
        self._write_result("quick-links-folders", "verified", mtime_epoch=now - 5)
        self._run_verify(now)
        e = self.sm.read_one("quick-links-folders")
        # 门禁放行后会自动推进（verified → done），断言终态即可
        self.assertIn(e["status"], ("verified", "done"))


class TestScenarioNavigateAcceptance(unittest.TestCase):
    """场景验收：navigate 必须绝对 URL + 场景必须含 navigate（2026-08-28 白屏事故）。"""

    def _errs(self, steps, sid="s1"):
        from core.verify_engine.scenarios import TestScenario
        sc = TestScenario.from_dict({"id": sid, "description": "", "steps": steps,
                                     "assertions": []})
        return sc.validate()

    def test_relative_navigate_rejected(self):
        errs = self._errs([{"action": "navigate", "value": "/dashboard"}])
        self.assertTrue(any("绝对" in e for e in errs), errs)

    def test_missing_navigate_rejected(self):
        errs = self._errs([{"action": "wait", "value": "1s"}])
        self.assertTrue(any("缺少 navigate" in e for e in errs), errs)

    def test_absolute_navigate_ok(self):
        errs = self._errs([
            {"action": "navigate", "value": "http://127.0.0.1:8787/dashboard"},
            {"action": "wait", "value": "page loaded"},
        ])
        self.assertFalse([e for e in errs if "navigate" in e], errs)


class TestBrowserNavigateBackstop(unittest.TestCase):
    """引擎兜底缺席：web 项目相对 navigate 直接显式失败，禁止默认端口。"""

    def test_relative_url_explicit_failure(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from core.verify_engine.browser import BrowserManager
        bm = BrowserManager(project_root=Path(self.mkdtemp()), logger=MagicMock())
        res = asyncio.run(bm.execute_action(
            AsyncMock(), {"action": "navigate", "value": "/dashboard"}))
        self.assertFalse(res["success"])
        self.assertEqual(res.get("error_type"), "invalid_navigate_url")
        self.assertIn("绝对", res["error"])

    def test_absolute_url_passes_through(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from core.verify_engine.browser import BrowserManager
        bm = BrowserManager(project_root=Path(self.mkdtemp()), logger=MagicMock())
        page = AsyncMock()
        res = asyncio.run(bm.execute_action(
            page, {"action": "navigate", "value": "http://127.0.0.1:8787/dashboard"}))
        self.assertTrue(res["success"])
        page.goto.assert_awaited_once()

    def mkdtemp(self):
        import tempfile
        return tempfile.mkdtemp()


class TestScenarioReloadAfterReachabilityHeal(unittest.TestCase):
    """可达性自愈改写场景端口后，引擎必须拿到改写后的场景。

    2026-08-31 add-v3-spec-detail-page 实证：load_scenarios 先于
    _ensure_app_reachable 执行，自愈把 test_scenarios.json 的场景声明
    端口 8000 → 8787 只落了文件，传入引擎的内存场景仍是 8000 →
    24 场景对失联端口 navigate 整轮伪失败（0.9 秒全灭 ERR_CONNECTION_REFUSED）。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        from types import SimpleNamespace
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.verify_dir = Path(self.tmpdir) / ".fenix" / "verify-progress" / "demo-spec"
        self.verify_dir.mkdir(parents=True)
        self.scenarios_path = self.verify_dir / "test_scenarios.json"
        self.scenarios_path.write_text(json.dumps([
            {
                "id": "scn-a",
                "description": "场景A",
                "steps": [
                    {"action": "navigate", "value": "http://localhost:8000/#/projects/demo"},
                    {"action": "wait", "target": ".x", "description": "等待"},
                ],
                "assertions": [{"type": "element_visible", "selector": ".x", "label": "可见"}],
            },
            {
                "id": "scn-b",
                "description": "场景B",
                "steps": [
                    {"action": "navigate", "value": "http://localhost:8000/#/projects/demo/s"},
                ],
                "assertions": [{"type": "element_visible", "selector": ".y", "label": "可见"}],
            },
        ], ensure_ascii=False), encoding="utf-8")

        self.sm.add_spec("demo-spec", {"priority": 5})
        self.sm.transition("demo-spec", "ready")
        self.sm.transition("demo-spec", "implementing")
        self.sm.transition("demo-spec", "implemented")
        self.sm.transition("demo-spec", "testing")

        self.engine._enqueue = MagicMock()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(success=True, error=None, run_id="planner-plan-demo-spec-1-a1")
        )
        self.engine._verification._read_planner_result = MagicMock(
            return_value=VerdictReadResult.success("plan-ready"))
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)
        # evo-add-scenario-serve-consistency-preflight：契约 serve 一致性门在
        # 本类无 serve 夹具下必打回（行为专属覆盖见 test_scenario_serve_consistency），
        # 此处放行以保持本类原有可达性自愈关注点
        self.engine._verification._run_contract_static_check = MagicMock(return_value=False)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _fake_reachable(self, spec_name):
        """模拟生产自愈：改写场景文件端口 8000 → 8787（与 _rewrite_scenario_port 同语义）。"""
        content = self.scenarios_path.read_text(encoding="utf-8")
        self.scenarios_path.write_text(content.replace(":8000", ":8787"), encoding="utf-8")
        return True, False, (
            "场景声明端口 ['8000'] 与框架分配端口 8787 不符，"
            "已改写场景端口并确认可达"
        )

    def test_engine_receives_rewritten_scenarios(self):
        """自愈改写端口后，传给验证引擎的场景必须是改写后的 URL。"""
        captured = {}

        class FakeEngine:
            def __init__(self, spec_name, project_root, logger=None, config=None,
                         scenario_root=None):
                captured["spec"] = spec_name

            async def run(self, scenarios):
                captured["scenarios"] = scenarios
                return {
                    "spec": captured["spec"],
                    "summary": {
                        "total": 2, "passed": 0, "warnings": 0,
                        "failed": 0, "errors": 0, "blocked_env": 2,
                    },
                    "scenarios": [],
                }

        self.engine._verification._ensure_app_reachable = self._fake_reachable
        # pipeline 开头 importlib.reload 验证引擎模块（常驻进程热更新），
        # 会重建类对象并使模块属性 patch 失效 → 测试内冻结 reload。
        with patch("importlib.reload", lambda m: m), \
                patch("core.verify_engine.VerifyEngine", FakeEngine):
            self.engine._run_three_stage_verification("demo-spec")

        self.assertIn("scenarios", captured)
        # admin 修 2026-12-04：入参契约统一 dict 形态（pipeline 引擎传参
        # to_dict 归一，见 pipeline.py engine.run 调用点 reload 双身份竞态
        # 修复注）——断言同步按 dict 字段读取
        urls = [
            st["value"]
            for scn in captured["scenarios"]
            for st in scn["steps"]
            if st["action"] == "navigate"
        ]
        self.assertEqual(urls, [
            "http://localhost:8787/#/projects/demo",
            "http://localhost:8787/#/projects/demo/s",
        ])

    def test_inconclusive_path_after_heal(self):
        """自愈 + 全 blocked-env 报告 → inconclusive 重验路径，不误判 bug-found。"""
        captured = {}

        class FakeEngine:
            def __init__(self, spec_name, project_root, logger=None, config=None,
                         scenario_root=None):
                pass

            async def run(self, scenarios):
                captured["scenarios"] = scenarios
                return {
                    "spec": "demo-spec",
                    "summary": {
                        "total": 2, "passed": 0, "warnings": 0,
                        "failed": 0, "errors": 0, "blocked_env": 2,
                    },
                    "scenarios": [],
                }

        self.engine._verification._ensure_app_reachable = self._fake_reachable
        with patch("importlib.reload", lambda m: m), \
                patch("core.verify_engine.VerifyEngine", FakeEngine):
            self.engine._run_three_stage_verification("demo-spec")

        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "implemented")
        self.assertIn("环境性失联", str(entry.get("error")))
        self.engine._enqueue.assert_called_once_with("demo-spec", "verifier")


class TestUnreachableFailFast(unittest.TestCase):
    """可达性自愈失败即本轮 fail-fast（add-verify-unreachable-failfast D1-D3）。

    _ensure_app_reachable 返回 (False, False, note)（探针超时 / prepare 失败 /
    契约缺失三个确定性子源）时，阶段2.5 必须短路本轮：不重读场景、不创建/运行
    VerifyEngine（场景执行数=0）、不退回 plan 重排，直接 _escalate_env_blocked
    落 blocked + 自动呼叫 Administrator。reachable=True 与 user_blocked=True
    两个分支验证守卫不误杀。monkeypatch 返回值优先（比构造真实 120s 超时快且稳）。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        from types import SimpleNamespace
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.verify_dir = Path(self.tmpdir) / ".fenix" / "verify-progress" / "demo-spec"
        self.verify_dir.mkdir(parents=True)
        self.scenarios_path = self.verify_dir / "test_scenarios.json"
        self.scenarios_path.write_text(json.dumps([
            {
                "id": "scn-a",
                "description": "场景A",
                "steps": [
                    {"action": "navigate", "value": "http://localhost:8787/#/projects/demo"},
                    {"action": "wait", "target": ".x", "description": "等待"},
                ],
                "assertions": [{"type": "element_visible", "selector": ".x", "label": "可见"}],
            },
        ], ensure_ascii=False), encoding="utf-8")

        self.sm.add_spec("demo-spec", {"priority": 5})
        self.sm.transition("demo-spec", "ready")
        self.sm.transition("demo-spec", "implementing")
        self.sm.transition("demo-spec", "implemented")
        self.sm.transition("demo-spec", "testing")

        self.engine._enqueue = MagicMock()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(
                success=True, error=None, run_id="planner-judge-demo-spec-1-a1")
        )
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)
        # evo-add-scenario-serve-consistency-preflight：契约 serve 一致性门在
        # 本类无 serve 夹具下必打回（行为专属覆盖见 test_scenario_serve_consistency），
        # 此处放行以保持本类原有短路/守卫关注点
        self.engine._verification._run_contract_static_check = MagicMock(return_value=False)
        self.engine._verification._verify_verdict_evidence = MagicMock(return_value={
            "ok": True, "cause": "pass", "violations": [], "dispatch_error": "",
        })
        self.engine._verification._update_warning_streaks = MagicMock(return_value=[])
        # evo-verifier-result-single-source：三阶段裁决读取统一走 _read_verdict
        self.engine._verification._read_verdict = MagicMock(
            return_value=VerdictReadResult.success("verified"))
        # verified 采纳尾段（短路轮不消费，可达轮照常消费）
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        self.engine._verification._ensure_verification_report = MagicMock(return_value=None)
        self.engine._verification._env_whitewash_gate = MagicMock(return_value=True)
        self.engine._verification._render_scenario_change_section_to_report = MagicMock()
        self.engine._on_spec_verified = MagicMock()
        # human 升级告警 mock 掉，避免真实 AdminStore IO；短路链其余副作用保留
        self.engine._send_human_escalation_alert = MagicMock()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _tracking_engine(self, runs):
        """记录 VerifyEngine 构造与 run 的替身：短路轮两者都必须为 0。"""
        class FakeEngine:
            def __init__(self, spec_name, project_root, logger=None, config=None,
                         scenario_root=None):
                runs.append(("__init__", spec_name))

            async def run(self, scenarios):
                runs.append(("run", len(scenarios)))
                return {
                    "spec": "demo-spec",
                    "summary": {
                        "total": 2, "passed": 1, "warnings": 0,
                        "failed": 1, "errors": 0, "blocked_env": 0,
                    },
                    "scenarios": [],
                }
        return FakeEngine

    def _run_pipeline(self, fake_engine):
        with patch("importlib.reload", lambda m: m), \
                patch("core.verify_engine.VerifyEngine", fake_engine):
            self.engine._run_three_stage_verification("demo-spec")

    def test_probe_timeout_failfast_zero_scenarios_redispatch(self):
        """就绪探针超时（reachable=False, user_blocked=False）→ infra-retry 廉价重派。

        evo-verify-infra-retry-lane：fail-fast 短路轮不再直接全价升级
        （blocked + admin 呼叫 + env 冻结轮），改判 infra-retry 限次车道——
        首轮短路失败不计 env 冻结轮、不呼叫 admin，经既有 verifier 派发入口
        廉价重派；超预算后恢复全价（见 test_env_block_frozen_error…）。
        0 场景执行短路语义不变。
        """
        reach_note = (
            "就绪探针超时（120s）: http://127.0.0.1:50555/api/projects — timed out"
        )
        self.engine._verification._ensure_app_reachable = MagicMock(
            return_value=(False, False, reach_note))
        # 短路不得追加 verify_contract_missing 信号（契约缺失子案的信号仍由
        # _ensure_app_reachable 内部唯一写入，本短路只补 _escalate_env_blocked）
        self.engine._verification._write_verify_contract_missing = MagicMock(
            side_effect=AssertionError(
                "短路路径不得再次写入 verify_contract_missing 信号"))
        schedule = MagicMock()
        self.engine._verification._context.schedule_infra_retry_redispatch = schedule
        runs = []
        self._run_pipeline(self._tracking_engine(runs))

        # 场景执行数=0：不创建、不运行 VerifyEngine
        self.assertEqual(runs, [], "自愈失败轮不得创建/运行 VerifyEngine")
        entry = self.sm.read_one("demo-spec")
        # 廉价重试车道：不写 blocked/status、不计 env 冻结轮、不呼叫 admin
        self.assertEqual(entry["status"], "testing")
        self.assertEqual(int(entry.get("_env_block_rounds", 0) or 0), 0)
        self.assertIsNone(entry.get("error"))
        invoke_path = Path(self.tmpdir) / ".fenix" / "admin_invoke_request.json"
        self.assertFalse(invoke_path.exists(), "廉价重试轮不得产生 admin 呼叫请求")
        self.engine._send_human_escalation_alert.assert_not_called()
        # 限内重派已排程（D5：经既有 verifier 派发入口）
        schedule.assert_called_once_with("demo-spec")
        # 专用计数 +1；观测账照常入账（两车道唯一入账点）
        self.assertEqual(int(entry.get("_verify_infra_retry_streak", 0)), 1)
        self.assertEqual(int(entry.get(VERIFY_INFRA_ROUNDS_FIELD, 0)), 1)

    def test_prepare_failure_also_lanes_into_infra_retry(self):
        """契约 prepare 失败（同 (False, False, note)）→ 与探针超时同款廉价重派。"""
        self.engine._verification._ensure_app_reachable = MagicMock(
            return_value=(False, False, "验证契约 prepare 失败: npm ERR! exit 1"))
        schedule = MagicMock()
        self.engine._verification._context.schedule_infra_retry_redispatch = schedule
        runs = []
        self._run_pipeline(self._tracking_engine(runs))
        self.assertEqual(runs, [], "prepare 失败轮不得创建/运行 VerifyEngine")
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "testing", "prepare 失败首轮走廉价重派不升级")
        schedule.assert_called_once_with("demo-spec")
        self.assertEqual(int(entry.get("_verify_infra_retry_streak", 0)), 1)

    def test_env_block_frozen_uses_machine_source_marker(self):
        """预算耗尽后的全价轮达冻结阈值 → frozen，走 freeze_for_human 机器冻结契约。

        回归史一：此前文案写作「用户指令冻结（…」——全角括号，与常量
        「用户指令冻结：」不匹配，实测 ``startswith`` 为 False，导致按文本契约
        判定冻结态的消费方（dashboard spec 冻结态/解冻入口）全部漏判；结构化
        frozen 字段虽已写入，但文本契约断裂本身是陷阱。

        回归史二（evo-add-adjudication-choice-coverage-and-stale-nudge 事故迭代）：
        env 机器冻结此后不再携带 FREEZE_ERROR_PREFIX（人工冻结的判据文案）——
        误用曾令修订重验设计出口被「用户指令冻结须先解冻」前置门拒绝（升级到
        人工后人工点击裁决即报错）、admin_monitor 按「人工有意暂停」终止 admin
        run。机器冻结识别改由 freeze_for_human 成对写入的 machine 来源标记承担。

        evo-verify-infra-retry-lane：预设专用计数已达预算（streak=2，本轮 +1=3>2）
        → 决议 escalate 落穿全价路径，沿既有 _env_block_rounds 计数冻结。
        """
        from core.state_machine import FROZEN_FIELD
        # infra-retry 预算已耗尽（两轮廉价重派已发）+ 上一轮全价 env 阻塞已计 1 轮
        # → 本轮决议 escalate，全价轮 rounds=2 达冻结阈值
        self.sm.update_spec("demo-spec", {"_verify_infra_retry_streak": 2,
                                          "_env_block_rounds": 1})
        self.engine._verification._ensure_app_reachable = MagicMock(
            return_value=(False, False, "就绪探针超时（120s）: http://127.0.0.1:1 — timed out"))
        runs = []
        self._run_pipeline(self._tracking_engine(runs))

        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "blocked")
        self.assertIs(entry[FROZEN_FIELD], True)
        # 往返 int 归一（code-review 491ff5b02dfd）：数值内部字段读回 int。
        self.assertEqual(entry["_env_block_rounds"], 2)
        # 机器冻结结构化标记：machine 来源 + 触发信号类型（取代前缀文案判据）
        self.assertEqual(entry.get("_frozen_source"), "machine")
        self.assertEqual(entry.get("_frozen_signal_type"), "verify_env_blocked")
        err = str(entry["error"])
        self.assertNotIn(
            "用户指令冻结", err,
            "机器冻结不得携带人工冻结前缀——revise_scenario_reverify 等设计出口"
            "依赖自有文案放行，误用前缀会令人工点击裁决即被「须先解冻」门拒绝",
        )
        self.assertIn("冻结转人工", err)
        self.assertIn("验证环境阻塞（应用不可达）", err)
        # 成对人工告警由 freeze_for_human 的 alert_callback 发送（critical 档）
        self.engine._send_human_escalation_alert.assert_called()

    def test_reachable_pass_through_no_short_circuit(self):
        """可达放行：短路点不触发，VerifyEngine 照常运行，行为与现状一致。"""
        self.engine._verification._ensure_app_reachable = MagicMock(
            return_value=(True, False, "已自动启动应用服务"))
        runs = []
        self._run_pipeline(self._tracking_engine(runs))
        self.assertEqual(
            [s for s in runs if s[0] == "run"], [("run", 1)],
            "可达轮须照常创建并运行 VerifyEngine（短路口不触发）")
        self.assertNotEqual(self.sm.read_one("demo-spec")["status"], "blocked")
        self.engine._send_human_escalation_alert.assert_not_called()

    def test_user_blocked_guard_does_not_short_circuit(self):
        """user_blocked=True（需用户参与预留判定位）→ 守卫放行：不短路、不落 blocked。"""
        self.engine._verification._ensure_app_reachable = MagicMock(
            return_value=(False, True, "需用户登录后重试"))
        runs = []
        self._run_pipeline(self._tracking_engine(runs))
        self.assertEqual(
            [s for s in runs if s[0] == "run"], [("run", 1)],
            "user_blocked 守卫：不得进入短路分支，维持既有后续路径")
        self.assertNotEqual(self.sm.read_one("demo-spec")["status"], "blocked")
        self.engine._send_human_escalation_alert.assert_not_called()


class TestJudgeScenarioRepair(unittest.TestCase):
    """judge-scenario-repair：judge 原地修复场景文件的采纳与预算通道。

    场景文件自身缺陷（夹具未自建/步骤客观错误）由 judge 原地修复并申报
    scenario-repaired：框架冻结记账（无理由移除会被补齐）后有界重入
    阶段2/3 重执行；预算耗尽写 error 停止重入，不误流转 verified/bug-found。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        from types import SimpleNamespace
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.verify_dir = Path(self.tmpdir) / ".fenix" / "verify-progress" / "demo-spec"
        self.verify_dir.mkdir(parents=True)
        self.scenarios_path = self.verify_dir / "test_scenarios.json"
        self.scenarios_path.write_text(json.dumps([
            {
                "id": "scn-a",
                "description": "场景A",
                "steps": [
                    {"action": "navigate", "value": "http://localhost:8787/#/projects/demo"},
                    {"action": "wait", "target": ".x", "description": "等待"},
                ],
                "assertions": [{"type": "element_visible", "selector": ".x", "label": "可见"}],
            },
        ], ensure_ascii=False), encoding="utf-8")

        self.sm.add_spec("demo-spec", {"priority": 5})
        self.sm.transition("demo-spec", "ready")
        self.sm.transition("demo-spec", "implementing")
        self.sm.transition("demo-spec", "implemented")
        self.sm.transition("demo-spec", "testing")

        self.engine._enqueue = MagicMock()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(
                success=True, error=None, run_id="planner-judge-demo-spec-1-a1")
        )
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)
        # evo-add-scenario-serve-consistency-preflight：契约 serve 一致性门在
        # 本类无 serve 夹具下必打回（行为专属覆盖见 test_scenario_serve_consistency），
        # 此处放行以保持本类原有场景修复重入关注点
        self.engine._verification._run_contract_static_check = MagicMock(return_value=False)
        self.engine._verification._verify_verdict_evidence = MagicMock(return_value={
            "ok": True, "cause": "pass", "violations": [], "dispatch_error": "",
        })
        self.engine._verification._update_warning_streaks = MagicMock(return_value=[])
        self.engine._verification._ensure_app_reachable = MagicMock(return_value=(True, False, ""))

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _run_with_report(self, on_execute):
        """冻结复用路径跑通阶段2/3：FakeEngine 每次执行回调 on_execute，
        返回 1 过 1 败报告（避开全败哨/环境失联门，直达阶段3 判定）。"""

        class FakeEngine:
            def __init__(self, spec_name, project_root, logger=None, config=None,
                         scenario_root=None):
                pass

            async def run(self, scenarios):
                on_execute()
                return {
                    "spec": "demo-spec",
                    "summary": {
                        "total": 2, "passed": 1, "warnings": 0,
                        "failed": 1, "errors": 0, "blocked_env": 0,
                    },
                    "scenarios": [],
                }

        with patch("importlib.reload", lambda m: m), \
                patch("core.verify_engine.VerifyEngine", FakeEngine):
            self.engine._run_three_stage_verification("demo-spec")

    def test_repair_reenters_execution_and_budget_exhausts(self):
        """scenario-repaired → 冻结记账 + 重入执行；预算耗尽写 error 停止重入。"""
        from core.pm_engine.verification import _SCENARIO_REPAIR_MAX_ROUNDS
        runs = []
        self.engine._verification._read_verdict = MagicMock(
            return_value=VerdictReadResult.success("scenario-repaired"))
        self._run_with_report(lambda: runs.append(1))
        # 1 次初始 + 2 次修复重入 = 3 轮执行；每次修复采纳先冻结记账
        self.assertEqual(len(runs), 1 + _SCENARIO_REPAIR_MAX_ROUNDS)
        self.assertEqual(
            self.engine._verification._apply_scenario_freeze.call_count,
            _SCENARIO_REPAIR_MAX_ROUNDS)
        entry = self.sm.read_one("demo-spec")
        self.assertIn("预算耗尽", str(entry.get("error")))
        # 停在 testing：修复通道绝不误流转 verified/bug-found
        self.assertEqual(entry["status"], "testing")

    def test_repair_then_verified(self):
        """修复一轮后 judge 判 verified → 正常晋级，冻结记账恰一次。"""
        self.engine._verification._read_verdict = MagicMock(
            side_effect=[VerdictReadResult.success("scenario-repaired"),
                        VerdictReadResult.success("verified")])
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        self.engine._verification._ensure_verification_report = MagicMock(return_value=None)
        self.engine._verification._env_whitewash_gate = MagicMock(return_value=True)
        self.engine._verification._render_scenario_change_section_to_report = MagicMock()
        self.engine._on_spec_verified = MagicMock()
        runs = []
        self._run_with_report(lambda: runs.append(1))
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.engine._verification._apply_scenario_freeze.call_count, 1)
        self.assertEqual(self.sm.read_one("demo-spec")["status"], "verified")


class TestScenarioRepairReverifySchedule(unittest.TestCase):
    """预算耗尽重验日程（fix-recovery-path-blockers D3/D4/D5）。

    首次耗尽 → 计数 1 + 排程重验（_dispatch_backoff_until 已写）+ 不升级人工；
    再次耗尽 → 升级人工不排程；排程幂等；重验轮重新获得完整修复预算；
    计数随 verified 落定 / unfreeze_spec 清零、admin 处置复位（中间转换）不清零。
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.sm.add_spec("demo-spec", {"priority": 5})
        self.sm.transition("demo-spec", "ready")
        self.sm.transition("demo-spec", "implementing")
        self.sm.transition("demo-spec", "implemented")
        self.sm.transition("demo-spec", "testing")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_pipe(self):
        """构造最小 VerificationPipeline 桩（类 test_scenario_reroute_gate._mk_pm）。"""
        from types import SimpleNamespace
        from core.pm_engine.verification import VerificationPipeline
        pm = SimpleNamespace()
        pm.project_root = Path(self.tmpdir)
        pm.logger = MagicMock()
        pm.state_machine = self.sm
        pm.agent_runner = MagicMock()
        pm._send_human_escalation_alert = MagicMock()
        pm._enqueue = MagicMock()
        pm._process_queue = MagicMock()
        return VerificationPipeline(pm)

    def test_first_exhaustion_schedules_reverify_and_counts(self):
        """首次耗尽 → 计数递增 1、_dispatch_backoff_until 已写、error 含重验时刻、不升级人工。"""
        from core.pm_engine.verification import _SCENARIO_REPAIR_MAX_ROUNDS
        pipe = self._make_pipe()
        self.assertTrue(pipe._handle_scenario_repaired(
            "demo-spec", "scenario-repaired", _SCENARIO_REPAIR_MAX_ROUNDS))
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(int(entry.get("_scenario_repair_exhausted_rounds")), 1)
        # 排程生效：_dispatch_backoff_until 已写（退避窗内探测器静默）
        self.assertGreater(int(entry.get("_dispatch_backoff_until") or 0), int(time.time()))
        # error 含「已排程重验」+ 可读 ISO8601 重验时刻，且未被旧文案覆盖
        err = str(entry.get("error") or "")
        self.assertIn("已排程重验", err)
        self.assertRegex(err, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        self.assertNotIn("不再重入", err)
        # 未升级人工
        pipe._pm._send_human_escalation_alert.assert_not_called()
        # 保持 testing（绝不误流转 verified/bug-found）
        self.assertEqual(entry["status"], "testing")

    def test_second_exhaustion_escalates_without_new_schedule(self):
        """再次耗尽（计数 >= 1）→ 升级人工（既有场景缺陷族信号）、不新增排程。"""
        from core.pm_engine.verification import _SCENARIO_REPAIR_MAX_ROUNDS
        pipe = self._make_pipe()
        self.sm.update_spec("demo-spec", {"_scenario_repair_exhausted_rounds": 1})
        self.assertTrue(pipe._handle_scenario_repaired(
            "demo-spec", "scenario-repaired", _SCENARIO_REPAIR_MAX_ROUNDS))
        # 升级人工（signal_type 属既有场景缺陷族）
        calls = pipe._pm._send_human_escalation_alert.call_args_list
        self.assertTrue(calls)
        self.assertEqual(calls[-1].kwargs.get("signal_type"), "scenario_defect_reroute_exhausted")
        # 未新增排程：无 _reverify_timers 或其中不含该 spec
        self.assertNotIn("demo-spec", getattr(pipe, "_reverify_timers", set()))
        # error 不含「已排程重验」（再次态文案不同）
        err = str((self.sm.read_one("demo-spec") or {}).get("error") or "")
        self.assertNotIn("已排程重验", err)
        self.assertEqual((self.sm.read_one("demo-spec") or {}).get("status"), "testing")

    def test_schedule_idempotent_single_timer(self):
        """排程幂等：重复进入排程路径不排第二个定时器。"""
        from core.pm_engine.verification.escalation import _schedule_scenario_repair_reverify
        pipe = self._make_pipe()
        with patch("core.pm_engine.verification.escalation.threading.Timer") as timer_cls:
            _schedule_scenario_repair_reverify(pipe, "demo-spec")
            _schedule_scenario_repair_reverify(pipe, "demo-spec")
        self.assertEqual(timer_cls.call_count, 1)
        self.assertEqual(pipe._reverify_timers, {"demo-spec"})

    def test_reverify_round_resets_repair_budget(self):
        """排程触发的重验轮：入队 verifier（_repair_depth 从 0 起算）+ 触发派发。"""
        from core.pm_engine.verification.escalation import _schedule_scenario_repair_reverify
        pipe = self._make_pipe()
        with patch("core.pm_engine.verification.escalation.threading.Timer") as timer_cls:
            _schedule_scenario_repair_reverify(pipe, "demo-spec")
            cb = timer_cls.call_args[0][1]  # 捕获到期回调并手动触发
            cb()
        # 回调：入队 verifier（新轮验证 _repair_depth=0 起算）→ _process_queue 派发
        pipe._pm._enqueue.assert_called_once_with("demo-spec", "verifier")
        pipe._pm._process_queue.assert_called_once()

    def test_verified_clears_count(self):
        """verified 落定清零耗尽计数（_record_verdict_adoption 内 verified 分支）。"""
        from core.pm_engine.verification.verdict_evidence import _record_verdict_adoption
        pipe = self._make_pipe()
        self.sm.update_spec("demo-spec", {"_scenario_repair_exhausted_rounds": 1})
        with patch("core.verify_report.record_verdict_round"), \
                patch("core.verify_report.verdict_failed_ids", return_value=[]), \
                patch("core.verify_report._sum_verify_chain_tokens", return_value=None):
            _record_verdict_adoption(pipe, "demo-spec", "verified", report={})
        self.assertEqual(
            int((self.sm.read_one("demo-spec") or {}).get("_scenario_repair_exhausted_rounds") or 0), 0)

    def test_unfreeze_clears_count(self):
        """人工 unfreeze_spec 清零耗尽计数（对齐 _env_block_rounds 既有语义）。"""
        pipe = self._make_pipe()
        self.sm.update_spec("demo-spec", {"_scenario_repair_exhausted_rounds": 1})
        self.sm.unfreeze_spec("demo-spec")
        self.assertEqual(
            int((self.sm.read_one("demo-spec") or {}).get("_scenario_repair_exhausted_rounds") or 0), 0)

    def test_admin_reset_does_not_clear_count(self):
        """admin 处置复位（transition_gate(testing) 直通道）不清零——生命周期累计语义。"""
        pipe = self._make_pipe()
        self.sm.update_spec("demo-spec", {"_scenario_repair_exhausted_rounds": 2})
        # 复位直通道：transition_gate(testing) 幂等 + update error=None
        self.sm.update_spec("demo-spec", {
            "status": "testing", "error": None,
            "_dispatch_backoff_until": 0,
        })
        self.assertEqual(
            int((self.sm.read_one("demo-spec") or {}).get("_scenario_repair_exhausted_rounds") or 0), 2)


class TestLocateAppBaseUrlFromError(unittest.TestCase):
    """环境门 _locate_app_base_url 须能从 navigate 失败的 error 文本提取 URL。

    2026-08-31 add-v3-spec-detail-page：24 场景 ERR_CONNECTION_REFUSED 时
    URL 只出现在 step_results[].error（detail 为空）→ 探针找不到入口 →
    保守判健康 → 整轮伪失败未降级 blocked-env。
    """

    def _make_engine(self, tmpdir):
        from core.verify_engine import VerifyEngine
        return VerifyEngine("demo-spec", Path(tmpdir), MagicMock(), {})

    def test_url_extracted_from_error_text(self):
        import shutil as _sh
        tmpdir = tempfile.mkdtemp()
        try:
            eng = self._make_engine(tmpdir)
            candidates = [{
                "step_results": [{
                    "action": "navigate",
                    "detail": "",
                    "error": (
                        'Page.goto: net::ERR_CONNECTION_REFUSED at '
                        'http://localhost:8000/#/projects/test-project\n'
                        'Call log:\n  - navigating to "http://localhost:8000/#/projects/test-project"'
                    ),
                }],
            }]
            self.assertEqual(eng._locate_app_base_url(candidates), "http://localhost:8000")
        finally:
            _sh.rmtree(tmpdir, ignore_errors=True)

    def test_detail_only_still_works(self):
        import shutil as _sh
        tmpdir = tempfile.mkdtemp()
        try:
            eng = self._make_engine(tmpdir)
            candidates = [{
                "step_results": [{
                    "action": "navigate",
                    "detail": "navigated to http://127.0.0.1:8787/#/projects/x",
                    "error": "",
                }],
            }]
            self.assertEqual(eng._locate_app_base_url(candidates), "http://127.0.0.1:8787")
        finally:
            _sh.rmtree(tmpdir, ignore_errors=True)


class TestVerifierCircuitOpenHoldsState(unittest.TestCase):
    """verifier 断路器保持（regression-coverage Requirement「provider 熔断打开时 verifier 状态保持」）。

    背景（c310ee5 refactor-test-structure）：原 TestVerifierCircuitOpenHoldsState 被
    替换为空壳后随清理删除，断言丢失。

    测试从 ProviderCircuit 状态构造出发驱动 verification 层，覆盖两条路径：
    - legacy 路径（run_verifier 返回 circuit open error → _verifier_error_is_infra
      判定 infrastructure failure → 状态保持）
    - new 验证路径（run_planner 返回 circuit open error → hold-state → 状态保持）

    spec Scenario「熔断打开时 verifier 失败不误判 bug-found」：
    - spec 状态保持原状（testing/在跑态），不发生 →bug-found 迁移
    - _verify_fail_rounds 不递增
    - 失败按基础设施口径记录（error 写入基础设施错误文本）
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.engine._enqueue = MagicMock()
        self.engine._on_spec_bug_found = MagicMock()
        self.engine._on_spec_verified = MagicMock()
        self.engine._task_completion_blocker = MagicMock(return_value=None)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_testing_spec(self, name="demo-spec"):
        self.sm.add_spec(name, {"priority": 5})
        self.sm.transition(name, "ready")
        self.sm.transition(name, "implementing")
        self.sm.transition(name, "implemented")
        self.sm.transition(name, "testing")

    def _make_circuit_open_error(self, provider_name="volc"):
        """构造 ProviderCircuit open 时返回的基础设施错误文本。"""
        # 直接从 ProviderCircuit._circuit_open_error 的格式构造，
        # 模拟 runner._execute_agent 熔断拦截时返回的 error。
        return (
            f"provider circuit open: {provider_name} "
            f"(HTTP 429 x 5) — cooldown 300s remaining"
        )

    def test_legacy_circuit_open_holds_testing_not_bugfound(self):
        """legacy 路径：run_verifier 返回 circuit open → 保持 testing，不 bug-found。"""
        self._make_testing_spec()
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="verify-demo-spec-1-a1", cancelled=False,
            ))
        self.engine._run_legacy_verification("demo-spec")
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "testing")
        self.assertNotEqual(entry["status"], "bug-found")
        self.assertIn("provider circuit open", entry.get("error", ""))

    def test_legacy_circuit_open_does_not_increment_fail_rounds(self):
        """legacy 路径：circuit open → _verify_fail_rounds 不递增。"""
        self._make_testing_spec()
        self.sm.update_spec("demo-spec", {"_verify_fail_rounds": 2})
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="verify-demo-spec-2-a1", cancelled=False,
            ))
        self.engine._run_legacy_verification("demo-spec")
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "testing")
        self.assertEqual(int(entry.get("_verify_fail_rounds", 0)), 2)

    def test_legacy_circuit_open_does_not_trigger_bugfound(self):
        """legacy 路径：circuit open → _on_spec_bug_found 未被调用。"""
        self._make_testing_spec()
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="verify-demo-spec-3-a1", cancelled=False,
            ))
        self.engine._run_legacy_verification("demo-spec")
        self.engine._on_spec_bug_found.assert_not_called()

    def test_new_verifier_planner_circuit_open_holds_state(self):
        """new 验证路径：planner plan 阶段返回 circuit open → 保持 testing，不 bug-found。"""
        self._make_testing_spec()
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="planner-plan-demo-spec-1-a1", cancelled=False,
            ))
        self.engine._verification._read_planner_result = MagicMock(
            return_value=VerdictReadResult.success("plan-ready"))
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)

        with patch("importlib.reload", lambda m: m):
            self.engine._run_three_stage_verification("demo-spec")

        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "testing")
        self.assertNotEqual(entry["status"], "bug-found")
        self.assertIn("provider circuit open", entry.get("error", ""))

    def test_new_verifier_planner_circuit_open_no_fail_rounds(self):
        """new 验证路径：planner circuit open → _verify_fail_rounds 不递增。"""
        self._make_testing_spec()
        self.sm.update_spec("demo-spec", {"_verify_fail_rounds": 3})
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="planner-plan-demo-spec-2-a1", cancelled=False,
            ))
        self.engine._verification._read_planner_result = MagicMock(
            return_value=VerdictReadResult.success("plan-ready"))
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)

        with patch("importlib.reload", lambda m: m):
            self.engine._run_three_stage_verification("demo-spec")

        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "testing")
        self.assertEqual(int(entry.get("_verify_fail_rounds", 0)), 3)

    def test_new_verifier_planner_circuit_open_no_bugfound(self):
        """new 验证路径：planner circuit open → _on_spec_bug_found 未被调用。"""
        self._make_testing_spec()
        circuit_err = self._make_circuit_open_error()
        self.engine.agent_runner.run_planner = MagicMock(
            return_value=SimpleNamespace(
                success=False, error=circuit_err,
                run_id="planner-plan-demo-spec-3-a1", cancelled=False,
            ))
        self.engine._verification._read_planner_result = MagicMock(
            return_value=VerdictReadResult.success("plan-ready"))
        self.engine._verification._apply_scenario_freeze = MagicMock(return_value={})
        self.engine._verification._apply_interaction_contract = MagicMock(return_value=None)

        with patch("importlib.reload", lambda m: m):
            self.engine._run_three_stage_verification("demo-spec")

        self.engine._on_spec_bug_found.assert_not_called()


class TestUniformVerifyFailure(unittest.TestCase):
    """验证失败形态归一与轮次计数（spec Requirement「验证失败形态归一与轮次计数」）。

    背景（c310ee5 refactor-test-structure）：原 TestUniformVerifyFailure 被替换为
    空壳（仅断言 status==testing 的恒真）后随清理删除，断言丢失。

    当前源码汇聚点（design D1-3 调查结论）：
    - **verifier run 异常**：``_run_legacy_verification`` 走 success=False 且非
      infra 分支 → ``transition(bug-found)``，此后 event_bus 捕获 STATE 变化补发
      ``spec_bug_found`` 事件 → ``_on_spec_bug_found`` → ``_do_spec_bug_found``
      递增 ``_verify_fail_rounds`` 并原地打回注入「验证修复」任务段。
    - **verdict bug-found**：结果文件 status=bug-found → bug-found 分支显式调用
      ``_on_spec_bug_found`` → 同上递增。
    - **结果文件畸形**：``_read_verifier_result`` 对 status 不在白名单的结果文件
      返回不可读结果（fail-closed，fix-verdict-read-failclosed），legacy 采纳处
      阻断为 **blocked** + 告警——**不产生 bug-found 失败信号、不递增 fail_rounds**，
      与 spec 期望（统一失败信号）不一致，按 design D1 登记为 spec-inconsistency
      发现并以 xfail 呈现（测试锁定当前实际行为 = blocked，供人工裁决是否需要
      实现侧改进）。

    spec 两个 Scenario：
    - 各失败形态统一递增失败轮次（run 异常 / verdict bug-found 各自 +1）
    - 验证通过时失败轮次归零
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.engine._enqueue = MagicMock()
        self.engine._on_spec_verified = MagicMock()
        self.engine._task_completion_blocker = MagicMock(return_value=None)
        self.engine._verification._ensure_verification_report = MagicMock(return_value=None)
        self.engine._verification._env_whitewash_gate = MagicMock(return_value=True)
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        # 修复任务注入依赖 tasks.md（存在即可，_inject_verify_fix_task 幂等追加）
        spec_dir = Path(self.tmpdir) / "spec" / "changes" / "demo-spec"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "tasks.md").write_text(
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_testing_spec(self, name="demo-spec"):
        self.sm.add_spec(name, {"priority": 5})
        self.sm.transition(name, "ready")
        self.sm.transition(name, "implementing")
        self.sm.transition(name, "implemented")
        self.sm.transition(name, "testing")

    def _assert_bug_found_round(self, name="demo-spec", expected=1):
        """断言统一失败信号：fail_rounds 递增 + 原地打回 + 修复任务段注入。"""
        entry = self.sm.read_one(name)
        self.assertEqual(int(entry.get("_verify_fail_rounds", 0)), expected)
        # inplace 打回：testing → implementing，注入「验证修复」任务段
        self.assertEqual(entry["status"], "implementing")
        tasks_text = (
            Path(self.tmpdir) / "spec" / "changes" / name / "tasks.md"
        ).read_text(encoding="utf-8")
        self.assertIn("## 验证修复", tasks_text)
        self.engine._enqueue.assert_called_with(name, "implementer")

    def test_run_exception_unifies_to_bug_found(self):
        """形态 1：verifier run 异常 → bug-found 信号，fail_rounds +1（经 event_bus 补发）。"""
        self._make_testing_spec()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=False, error="Verifier agent crashed",
                run_id="verify-demo-spec-1-a1", cancelled=False,
            ))
        self.engine._run_legacy_verification("demo-spec")
        # run 异常本身立即可见的信号：bug-found 状态 + error 记录
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "bug-found")
        self.assertIn("Verifier agent failed", str(entry.get("error")))
        # event_bus 捕获 STATE 变化补发 spec_bug_found 事件（生产链路）
        self.engine.handle_event("spec_bug_found", "demo-spec", entry)
        self._assert_bug_found_round()

    def test_verdict_bug_found_unifies_to_bug_found(self):
        """形态 2：verdict=bug-found → 统一失败信号，fail_rounds +1。"""
        self._make_testing_spec()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=True, error=None, run_id="verify-demo-spec-2-a1"))
        run_result_path = Path(self.tmpdir) / ".fenix" / ".fenix-run-result.json"
        run_result_path.write_text(json.dumps({
            "spec": "demo-spec", "status": "bug-found", "role": "verifier",
        }), encoding="utf-8")
        import os
        os.utime(run_result_path, (time.time(), time.time()))
        self.engine._run_legacy_verification("demo-spec")
        self._assert_bug_found_round()

    @unittest.expectedFailure
    def test_malformed_result_file_current_behavior(self):
        """形态 3：结果文件畸形—— spec 期望统一归一到失败信号，当前实际 blocked。

        fix-verdict-read-failclosed 后：``_read_verifier_result`` 对不在白名单的
        status 返回不可读结果（fail-closed），legacy 采纳处阻断为 **blocked** + 告警，
        而非 verified（旧 fail-open）也非 bug-found（spec 期望的统一失败信号）。
        此为 design D1 登记的 spec-inconsistency，测试锁定 blocked 行为。
        """
        self._make_testing_spec()
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=True, error=None, run_id="verify-demo-spec-3-a1"))
        run_result_path = Path(self.tmpdir) / ".fenix" / ".fenix-run-result.json"
        run_result_path.write_text(json.dumps({
            "spec": "demo-spec", "status": "garbage-status",
        }), encoding="utf-8")
        import os
        os.utime(run_result_path, (time.time(), time.time()))
        self.engine._run_legacy_verification("demo-spec")
        # spec 期望：统一失败信号 → fail_rounds +1 → 原地打回
        self._assert_bug_found_round()

    def test_verify_pass_resets_fail_rounds(self):
        """Scenario: 验证通过时失败轮次归零。"""
        self._make_testing_spec()
        # 先有一轮失败计数（跨修复周期累计）
        self.sm.update_spec("demo-spec", {"_verify_fail_rounds": 2})
        self.sm.update_spec("demo-spec", {"status": "testing"})
        self.engine.agent_runner.run_verifier = MagicMock(
            return_value=SimpleNamespace(
                success=True, error=None, run_id="verify-demo-spec-4-a1"))
        run_result_path = Path(self.tmpdir) / ".fenix" / ".fenix-run-result.json"
        run_result_path.write_text(json.dumps({
            "spec": "demo-spec", "status": "verified", "role": "verifier",
        }), encoding="utf-8")
        import os
        os.utime(run_result_path, (time.time(), time.time()))
        self.engine._run_legacy_verification("demo-spec")
        entry = self.sm.read_one("demo-spec")
        self.assertEqual(entry["status"], "verified")
        self.assertEqual(int(entry.get("_verify_fail_rounds", 0)), 0)


class TestServingRegistry(unittest.TestCase):
    """verify-process-lifecycle D6：servers.json 登记制 + spec 终局驱逐 + 收割。"""

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix" / "verify-serving").mkdir(
            parents=True, exist_ok=True)
        self.state_path = Path(self.tmpdir) / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger,
        )
        self.engine._task_completion_blocker = MagicMock(return_value=None)
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        from core.serving_registry import ServingRegistry
        self.reg = ServingRegistry(Path(self.tmpdir), self.logger)

    def tearDown(self):
        import shutil as _sh
        _sh.rmtree(self.tmpdir, ignore_errors=True)

    def _spawn_sleep(self, seconds: float = 30):
        import subprocess as _sp
        return _sp.Popen(
            ["python3", "-c", f"import time; time.sleep({seconds})"],
            stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
            start_new_session=True,
        )

    class FakeCommandServer:
        """CommandVerifyServer 的最小替身（pid/port/stop 契约同构）。"""

        def __init__(self, proc, stopped=None):
            self._proc = proc
            self._port = 18881
            self.ok = True
            self.stopped = stopped if stopped is not None else []

        @property
        def port(self):
            return self._port

        @property
        def pid(self):
            return self._proc.pid

        def stop(self):
            self.stopped.append(self._proc.pid)
            self.ok = False

    def test_register_remove_roundtrip(self):
        proc = self._spawn_sleep(30)
        try:
            from core.serving_registry import servers_path
            assert servers_path(self.tmpdir).name == "servers.json"
            self.reg.register(proc.pid, 18881, "spec-a", "")
            entries = self.reg.entries()
            assert any(e["pid"] == proc.pid and e["spec"] == "spec-a"
                       for e in entries)
            # 幂等：同 (pid,spec) 不重复登记
            self.reg.register(proc.pid, 18881, "spec-a", "")
            assert len(self.reg.entries()) == 1
            # 移除
            assert self.reg.remove(proc.pid, "spec-a") is True
            assert self.reg.entries() == []
            assert self.reg.remove(proc.pid, "spec-a") is False  # 无匹配幂等
        finally:
            proc.kill()
            proc.wait()

    def test_register_serving_instance_helper(self):
        """_ensure_app_reachable 兜底 spawn 的登记路径（Popen 直接登记）。"""
        proc = self._spawn_sleep(30)
        try:
            self.engine._verification._register_serving_instance(
                "spec-y", proc, hint_port=8888)
            entries = self.reg.entries()
            assert any(e["pid"] == proc.pid and e["spec"] == "spec-y"
                       and e["port"] == 8888 for e in entries)
            self.engine._verification._unregister_serving_instance(
                "spec-y", proc)
            assert self.reg.entries() == []
        finally:
            proc.kill()
            proc.wait()

    def test_sweep_harvests_orphan_without_inflight_spec(self):
        """周期清扫：进程仍存活但属主 spec 不在飞 → 收割并移除登记。"""
        proc = self._spawn_sleep(30)
        self.reg.register(proc.pid, 18882, "spec-orphan", "")
        try:
            from core.serving_registry import sweep
            n = sweep(Path(self.tmpdir), is_spec_in_flight=lambda s: False)
            assert n >= 1
            assert self.reg.entries() == []
            assert proc.wait(timeout=10) is not None, "收割应终止进程"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_sweep_keeps_inflight_spec(self):
        """在飞 spec（testing）的登记实例不被收割。"""
        proc = self._spawn_sleep(30)
        self.reg.register(proc.pid, 18883, "spec-live", "")
        try:
            from core.serving_registry import sweep
            n = sweep(Path(self.tmpdir),
                      is_spec_in_flight=lambda s: s == "spec-live")
            assert n == 0
            assert any(e["pid"] == proc.pid for e in self.reg.entries())
            assert proc.poll() is None
        finally:
            proc.kill()
            proc.wait()

    def test_evict_spec_serving_stops_and_evicts(self):
        """spec 终局驱逐：stop 登记服务、移除 servers.json、驱逐缓存、移除 worktree。"""
        proc = self._spawn_sleep(30)
        try:
            fake = self.FakeCommandServer(proc)
            cache = self.engine._verification.__dict__.setdefault(
                "_contract_static_servers", {})
            cache["spec-evict"] = {
                "server": fake, "wt_path": "/w/verify-spec-evict",
                "head": "h", "mode": "command",
            }
            self.reg.register(proc.pid, 18884, "spec-evict",
                              "/w/verify-spec-evict")
            self.engine._verification._remove_serving_worktree = MagicMock()
            self.engine._verification._evict_spec_serving("spec-evict")
            assert fake.stopped == [proc.pid], "登记服务应被 stop"
            assert self.reg.entries() == [], "servers.json 条目应移除"
            assert "spec-evict" not in cache, "缓存条目应驱逐"
            self.engine._verification._remove_serving_worktree.assert_called_once_with(
                "/w/verify-spec-evict")
        finally:
            proc.kill()
            proc.wait()

    def test_on_spec_verified_wires_eviction(self):
        """_on_spec_verified（done 落定）同步驱逐登记服务（D6 3.3 挂钩）。"""
        proc = self._spawn_sleep(30)
        try:
            fake = self.FakeCommandServer(proc)
            cache = self.engine._verification.__dict__.setdefault(
                "_contract_static_servers", {})
            cache["spec-verified-evict"] = {
                "server": fake, "wt_path": "/w/verify-spec-verified-evict",
                "head": "h", "mode": "command",
            }
            self.reg.register(proc.pid, 18885, "spec-verified-evict", "/w/x")
            self.engine._verification._remove_serving_worktree = MagicMock()
            self.engine._on_spec_done = MagicMock()
            with patch.object(self.engine.state_machine, "transition",
                              return_value=True):
                self.engine._on_spec_verified("spec-verified-evict")
            assert fake.stopped == [proc.pid]
            assert self.reg.entries() == []
            assert "spec-verified-evict" not in cache
        finally:
            proc.kill()
            proc.wait()

    def test_current_instance_base_url_skips_harvested_server(self):
        """收割后已死实例不得返回 base_url（fix-dashboard-fault-isolation 实证）。

        serving_registry 周期清扫会在 spec 轮间回 implementing 时收割
        「无在飞 spec」的命令实例（杀进程+移除登记），但 daemon 内存缓存
        _contract_static_servers 仍持有该实例——_current_instance_base_url
        若不检查 liveness 会把已死 URL 供给契约轻量自证/探针，导致
        永久 Connection refused 的 env_block 死循环。
        """
        proc = self._spawn_sleep(30)
        try:
            fake = self.FakeCommandServer(proc)
            fake.base_url = "http://127.0.0.1:18886"
            fake.ok = False  # 模拟已收割：进程已死 / 已 stop
            cache = self.engine._verification.__dict__.setdefault(
                "_contract_static_servers", {})
            cache["spec-harvested"] = {
                "server": fake, "wt_path": "/w/verify-spec-harvested",
                "head": "h", "mode": "command",
            }
            url = self.engine._verification._current_instance_base_url(
                "spec-harvested")
            assert url == "", "已死实例不得作为现存可达实例返回"
            # 对照：存活实例正常返回
            fake.ok = True
            url = self.engine._verification._current_instance_base_url(
                "spec-harvested")
            assert url == fake.base_url
        finally:
            proc.kill()
            proc.wait()

    def test_command_worktree_reuse_failure_keeps_cache_entry(self):
        """code-review 7f9ab73f07e0：复用态失败分支不驱逐缓存条目。

        _serve_command_in_worktree 四条失败分支 evict=created（f7001bc72d4c
        意图拨正）：created=True 时 _ensure_serving_worktree 已驱逐旧条目
        （old 恒 None、收尾调用不可达）；created=False（复用态）失败早退
        须保留条目作下轮 _ensure_serving_worktree 复用门 old_wt 清理锚点
        （对齐 static 路径 10894ed107e8 口径）——驱逐会令下轮缓存 miss
        另建 worktree（全量重跑 provision+prepare）、旧目录滞留到
        serving_reclaim 600s 周期兜底。
        """
        proc = self._spawn_sleep(30)
        try:
            fake = self.FakeCommandServer(proc)
            wt_dir = (
                Path(self.tmpdir) / ".fenix" / "verify-serving"
                / "spec-reuse-fail-1"
            )
            wt_dir.mkdir(parents=True, exist_ok=True)
            cache = self.engine._verification.__dict__.setdefault(
                "_contract_static_servers", {})
            cache["spec-reuse-fail"] = {
                "server": fake, "wt_path": str(wt_dir),
                "head": "h1", "mode": "command",
            }
            contract = SimpleNamespace(
                serve=SimpleNamespace(cmd="", port=None, root="."),
                ready=SimpleNamespace(timeout=None),
            )
            pipeline = self.engine._verification
            # 复用态（created=False）：旧条目缺 serve_cmd 键判复用门不匹配，
            # 落到失败分支；端口分配失败为最早一条失败早退路径
            with patch.object(pipeline, "_ensure_serving_worktree",
                              return_value=(str(wt_dir), "h1", None, False)), \
                 patch("core.pm_engine.verification.serving.hold_free_port",
                       side_effect=OSError("port exhausted")), \
                 patch.object(pipeline, "_remove_serving_worktree") as rm_wt:
                ok, _rerun, err = pipeline._serve_command_in_worktree(
                    "spec-reuse-fail", contract, [])
            self.assertFalse(ok)
            self.assertIn("端口分配失败", err)
            # 核心断言：复用态失败早退保留条目（old_wt 清理锚点）、目录不动
            self.assertIn("spec-reuse-fail", cache,
                          "复用态失败分支不得驱逐缓存条目")
            self.assertEqual(cache["spec-reuse-fail"]["wt_path"], str(wt_dir))
            rm_wt.assert_not_called()
            # 判死旧实例的 stop 收尾仍执行（非 CommandVerifyServer 跳过登记
            # 移除，stop 照常）
            self.assertEqual(fake.stopped, [proc.pid])
        finally:
            proc.kill()
            proc.wait()


# ═══════════════════════════════════════════════════════════════════
# fix-verified-gate-evidence-race：per-spec 快照 + 门禁证据源 + fail-closed
# ═══════════════════════════════════════════════════════════════════


class TestVerifiedGateEvidenceRace(unittest.TestCase):
    """fix-verified-gate-evidence-race：per-spec 快照 + 门禁 fail-closed + 兼容矩阵。

    覆盖 spec/changes/fix-verified-gate-evidence-race/specs/verified-gate-evidence
    的全部 Scenario（事故回归、兼容矩阵、快照写点、人工补勾闭环、恢复尊重）。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        from core.pm_engine import TASK_GAP_ERROR_PREFIX
        self.TASK_GAP = TASK_GAP_ERROR_PREFIX
        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = self.project_root / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger,
        )
        self.engine._enqueue = MagicMock()
        self.engine._on_spec_done = MagicMock()
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        # Mock worktree 查找让 _read_implementer_result 走主树根回退
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=None)
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_spec(self, name, with_impl_run=True):
        self.sm.add_spec(name, {"priority": 5})
        for st in ("ready", "implementing", "implemented", "testing", "verified"):
            self.sm.transition(name, st)
        if with_impl_run:
            self.sm.update_spec(name, {"implementer_run": f"impl-{name}-1-a1"})

    def _write_tasks(self, spec_name, content):
        spec_dir = self.project_root / "spec" / "changes" / spec_name
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "tasks.md").write_text(content, encoding="utf-8")

    def _write_snapshot(self, spec_name, status="success"):
        """写 per-spec 快照 .fenix/verify-progress/<spec>/impl-result.json。"""
        vp = self.project_root / ".fenix" / "verify-progress" / spec_name
        vp.mkdir(parents=True, exist_ok=True)
        (vp / "impl-result.json").write_text(
            json.dumps({"spec": spec_name, "status": status}),
            encoding="utf-8",
        )

    def _write_shared_result(self, spec_name, status="success"):
        """写共享文件 .fenix/.fenix-run-result.json（主树根）。"""
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(
            json.dumps({"spec": spec_name, "status": status}),
            encoding="utf-8",
        )

    # ── 4.1 事故回归测试 ──────────────────────────────────────────────

    def test_accident_regression_shared_overwrite_robust(self):
        """事故时序复现：门禁首次拦截 → 共享文件被其它 spec 覆盖 →
        re-trigger 重评仍拦截（从快照读取），维护 verified。

        对齐 2026-09-07 fix-mobile-breakpoint-hook-tables 事故实证：
        共享文件 stamp 被覆盖 → 门禁「无法证伪即放行」导致静默推送。
        """
        spec = "fix-mobile-breakpoint-hook-tables"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 4. 实现\n\n"
            "- [x] 4.1 done\n"
            "- [ ] 4.2 unchecked\n"
            "- [ ] 4.3 unchecked\n"
        ))
        self._write_snapshot(spec, "success")
        self._write_shared_result(spec, "success")

        # 首次拦截：snapshot 存在且有缺口 → task-gap error
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertIn("4.2", blocker)
        self.assertIn("4.3", blocker)
        self.assertTrue(blocker.startswith(self.TASK_GAP))

        # 调用门禁走 verified→done 路径：被拦截，error 落 STATE
        self.engine._on_spec_verified(spec)
        entry = self.sm.read_one(spec)
        self.assertEqual(entry["status"], "verified")
        self.assertIn("4.2", entry.get("error", ""))

        # 模拟其它 spec 的成功覆盖共享文件（stamp 不同）
        self._write_shared_result("some-other-spec", "success")

        # re-trigger 重评：从 snapshot 读取，缺口仍在 → 再次拦截
        blocker2 = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker2)
        self.assertIn("4.2", blocker2)
        self.assertTrue(blocker2.startswith(self.TASK_GAP))
        self.engine._on_spec_verified(spec)
        entry2 = self.sm.read_one(spec)
        self.assertEqual(entry2["status"], "verified")

    # ── 4.2 兼容矩阵测试（对齐 design D4 六行）───────────────────────

    def test_compat_snapshot_all_checked_pass(self):
        """D4 行 1：快照存在 + 全勾 → 放行。"""
        spec = "snap-pass"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n"
            "- [x] 1.1 done\n- [x] 1.2 done\n"
        ))
        self._write_snapshot(spec, "success")
        self.assertIsNone(self.engine._task_completion_blocker(spec))

    def test_compat_snapshot_gap_blocks(self):
        """D4 行 2：快照存在 + 有缺口 → 拦截。"""
        spec = "snap-block"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n"
            "- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        self._write_snapshot(spec, "success")
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertIn("1.2", blocker)
        self.assertTrue(blocker.startswith(self.TASK_GAP))

    def test_compat_shared_file_fallback(self):
        """D4 行 3：快照缺失 + 共享文件 stamp=本 spec → 按共享文件评估。"""
        spec = "shared-fallback"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n"
            "- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        # 不写快照，写共享文件
        self._write_shared_result(spec, "success")
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertIn("1.2", blocker)
        self.assertTrue(blocker.startswith(self.TASK_GAP))

    def test_compat_both_missing_impl_run_fail_closed(self):
        """D4 行 4：两者皆缺失 + implementer_run 在场 → fail-closed 拦截。"""
        spec = "fail-closed"
        self._make_spec(spec, with_impl_run=True)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n"
            "- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        # 不写快照，不写共享文件
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertTrue(blocker.startswith(self.TASK_GAP))
        self.assertIn("证据缺失", blocker)

    def test_compat_both_missing_no_impl_run_pass(self):
        """D4 行 5：无 implementer_run（legacy/手工）→ 放行。"""
        spec = "legacy-spec"
        self._make_spec(spec, with_impl_run=False)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [ ] 1.1 unchecked\n"
        ))
        self.assertIsNone(self.engine._task_completion_blocker(spec))

    def test_compat_tasks_md_no_numeric_pass(self):
        """D4 行 6：tasks.md 无数字编号任务 → 放行。"""
        spec = "no-numeric"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [ ] 实现功能\n- [ ] 写测试\n"
        ))
        self._write_snapshot(spec, "success")
        self.assertIsNone(self.engine._task_completion_blocker(spec))

    # ── 4.4 人工补勾闭环 + 恢复尊重测试 ──────────────────────────────

    def test_human_checkoff_clears_gap_and_passes(self):
        """人工补勾闭环：task-gap 拦截 → 人工在 tasks.md 补勾 → re-trigger
        门禁放行 → task-gap error 被清除 → verified→done → auto-approve 正常。
        """
        spec = "human-checkoff"
        self._make_spec(spec)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n"
            "- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        self._write_snapshot(spec, "success")

        # 首次拦截
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertTrue(blocker.startswith(self.TASK_GAP))
        self.engine._on_spec_verified(spec)
        entry = self.sm.read_one(spec)
        self.assertEqual(entry["status"], "verified")
        self.assertIn("1.2", entry.get("error", ""))

        # 人工补勾 1.2
        tasks_path = (self.project_root / "spec" / "changes"
                      / spec / "tasks.md")
        text = tasks_path.read_text(encoding="utf-8")
        tasks_path.write_text(
            text.replace("- [ ] 1.2 unchecked", "- [x] 1.2 unchecked"),
            encoding="utf-8",
        )

        # re-trigger 重评：无缺口 → 放行 → error 被清除
        blocker2 = self.engine._task_completion_blocker(spec)
        self.assertIsNone(blocker2)
        entry2 = self.sm.read_one(spec)
        self.assertIsNone(entry2.get("error"))

    def test_blocker_check_respects_task_gap_no_autorecover(self):
        """BLOCKER CHECK：task-gap 前缀 spec → 不 auto-recover，reason 为待人工裁决形态。"""
        spec = "tg-blocker"
        self._make_spec(spec, with_impl_run=True)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [ ] 1.1 unchecked\n"
        ))
        # 写 task-gap error 到 state（模拟门禁拦截后的状态）
        self.sm.update_spec(spec, {"error": f"{self.TASK_GAP}run 证据缺失"})

        # 检查 check_blockers 行为
        result = self.engine.check_blockers()
        blockers = result["blockers"]
        tg_blockers = [
            b for b in blockers
            if b["spec"] == spec and b["status"] == "verified"
        ]
        self.assertTrue(len(tg_blockers) >= 1)
        reason = tg_blockers[0]["reason"]
        self.assertIn("任务缺口待人工裁决", reason)
        # 验证不 auto-recover：verified 状态保持不变（不会被 reset）
        entry = self.sm.read_one(spec)
        self.assertEqual(entry["status"], "verified")

    def test_event_bus_retrigger_not_suppressed(self):
        """event_bus re-trigger：task-gap 拦截生效期间不被抑制，仍然
        调用 handle_event → _on_spec_verified → 门禁重评。"""
        spec = "retrigger-spec"
        self._make_spec(spec, with_impl_run=True)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [ ] 1.1 unchecked\n"
        ))
        self._write_snapshot(spec, "success")
        self.sm.update_spec(spec, {"error": f"{self.TASK_GAP}缺口任务"})

        entry = self.sm.read_one(spec)
        # 模拟 event_bus._recover_one 的 verified 分支
        self.engine.handle_event("spec_verified", spec, entry)
        # re-trigger 应正常调用 _on_spec_verified（不被抑制）
        # 门禁重评后仍有缺口 → error 维持
        entry2 = self.sm.read_one(spec)
        self.assertEqual(entry2["status"], "verified")
        self.assertIn("1.1", entry2.get("error", ""))


class TestImplPartialConsumption(unittest.TestCase):
    """fix-impl-tasks-completion-gate D6/9.5：partial 消费点一致性。

    覆盖 spec「partial 状态的消费点一致性」Scenario：
    - partial 不放行到 implemented（dispatch 主路径 is_success 假）；
    - partial 的归因非空且含缺口任务 id（MUST NOT 为 None/空串）；
    - partial 走消耗实现尝试预算的失败/重派通道；
    - partial 轮之后 _task_completion_blocker 不放行到 done（fail-closed）。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.state_path = self.project_root / ".fenix" / "STATE.md"
        self.logger = MagicMock()
        self.sm = StateMachine(self.state_path, self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger,
        )
        self.engine._enqueue = MagicMock()
        self.engine._enqueue_front = MagicMock()
        self.engine._on_spec_done = MagicMock()
        self.engine._verification._check_verification_gate = MagicMock(return_value=None)
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=None)
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_impl_spec(self, name="partial-spec"):
        self.sm.add_spec(name, {"priority": 5})
        for st in ("ready", "implementing"):
            self.sm.transition(name, st)
        return name

    def _write_tasks(self, spec_name, content):
        spec_dir = self.project_root / "spec" / "changes" / spec_name
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "tasks.md").write_text(content, encoding="utf-8")

    def _write_partial_result(self, spec_name):
        """写共享文件（partial 形态，含 unfinished 缺口）。"""
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps({
            "spec": spec_name,
            "status": "partial",
            "completed_tasks": ["1.1"],
            "unfinished": ["1.2"],
        }, ensure_ascii=False), encoding="utf-8")

    # ── partial 归因非空且含缺口 id ──────────────────────────────

    def test_partial_attribution_nonempty_with_gap_ids(self):
        """partial 归因非空且由 unfinished 清单构成（MUST NOT 为 None/空串）。"""
        spec = self._make_impl_spec()
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        self._write_partial_result(spec)
        impl_result = self.engine._read_implementer_result(spec)
        self.assertEqual(impl_result["status"], "partial")
        attribution = self.engine._partial_attribution(spec, impl_result)
        self.assertTrue(attribution)
        self.assertIn("1.2", attribution)
        self.assertIn("partial", attribution)

    def test_partial_attribution_fallback_to_tasks_md_gap(self):
        """unfinished 缺失时回退 tasks.md 未勾 id（兜底不产出空壳归因）。"""
        spec = self._make_impl_spec()
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps({
            "spec": spec, "status": "partial", "completed_tasks": ["1.1"],
        }), encoding="utf-8")
        impl_result = self.engine._read_implementer_result(spec)
        attribution = self.engine._partial_attribution(spec, impl_result)
        self.assertTrue(attribution)
        self.assertIn("1.2", attribution)

    # ── partial 不放行到 done（_task_completion_blocker fail-closed）──

    def test_task_completion_blocker_blocks_partial(self):
        """partial 轮之后门禁 fail-closed：带 TASK_GAP_ERROR_PREFIX 拦截，不放行 done。"""
        from core.pm_engine import TASK_GAP_ERROR_PREFIX
        spec = self._make_impl_spec()
        # 状态推进到 verified（partial 轮不可能到 verified，这里模拟残留竞态：
        # 快照/共享文件为 partial 而 spec 处于 verified 的防御形态）
        for st in ("implemented", "testing", "verified"):
            self.sm.transition(spec, st)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        self._write_partial_result(spec)
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertTrue(blocker.startswith(TASK_GAP_ERROR_PREFIX))
        self.assertIn("partial", blocker)
        self.assertIn("1.2", blocker)

    def test_task_completion_blocker_blocks_partial_empty_gap_fallback(self):
        """partial 但 unfinished 缺失（防御形态）→ 回退任务书未勾 id 拦截。"""
        from core.pm_engine import TASK_GAP_ERROR_PREFIX
        spec = self._make_impl_spec()
        for st in ("implemented", "testing", "verified"):
            self.sm.transition(spec, st)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 1.2 unchecked\n"
        ))
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps({
            "spec": spec, "status": "partial", "completed_tasks": ["1.1"],
        }), encoding="utf-8")
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertTrue(blocker.startswith(TASK_GAP_ERROR_PREFIX))
        self.assertIn("1.2", blocker)

    # ── 诚实退出：缺口全部 unattainable 申报 → 放行到 done（改进②）──

    def test_task_completion_blocker_partial_all_unattainable_passes(self):
        """partial 的缺口**全部** ⊆ unattainable 申报 → 放行（不再 task-gap 拦截）。

        2026-09-16 改进②：实现者机械声明「确实无法由 agent 完成」的任务
        （如 7.3 人工运维门控）不再把 spec 永久卡在 verified。
        """
        spec = self._make_impl_spec()
        for st in ("implemented", "testing", "verified"):
            self.sm.transition(spec, st)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 7.3 人工重启\n"
        ))
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps({
            "spec": spec, "status": "partial", "completed_tasks": ["1.1"],
            "unfinished": ["7.3"],
            "unattainable": [{"task": "7.3",
                              "reason": "人工运维门控：需用户手动重启 daemon"}],
        }, ensure_ascii=False), encoding="utf-8")
        self.assertIsNone(self.engine._task_completion_blocker(spec))

    def test_task_completion_blocker_partial_partially_unattainable_blocks(self):
        """仅部分缺口申报 unattainable → 仍按 fail-closed 拦截（未申报的仍算缺口）。"""
        from core.pm_engine import TASK_GAP_ERROR_PREFIX
        spec = self._make_impl_spec()
        for st in ("implemented", "testing", "verified"):
            self.sm.transition(spec, st)
        self._write_tasks(spec, (
            "# Tasks\n\n## 1. 实现\n\n- [x] 1.1 done\n- [ ] 1.2 todo\n- [ ] 7.3 人工\n"
        ))
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps({
            "spec": spec, "status": "partial", "completed_tasks": ["1.1"],
            "unfinished": ["1.2", "7.3"],
            "unattainable": [{"task": "7.3", "reason": "人工门控"}],
        }, ensure_ascii=False), encoding="utf-8")
        blocker = self.engine._task_completion_blocker(spec)
        self.assertIsNotNone(blocker)
        self.assertTrue(blocker.startswith(TASK_GAP_ERROR_PREFIX))
        self.assertIn("1.2", blocker)


class TestReadImplementerResultStampGuard(unittest.TestCase):
    """fix-fasttrack-resultfile-missing-redispatch 3.3：_read_implementer_result
    stamp 守卫 fail-closed 收紧（spec 字段非严格等于当前 spec 一律 ignore）。

    覆盖 shared-result-file-integrity spec 的「stamp 不符则 ignore /
    无 stamp 残留同样 ignore（关闭 fail-open 洞）/ stamp 匹配则采信」三态，
    并验证 worktree 文件同规则收紧。
    """

    def setUp(self):
        from core.pm_engine import PMEngine
        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.logger = MagicMock()
        self.sm = StateMachine(
            self.project_root / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger,
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_shared(self, payload):
        path = self.project_root / ".fenix" / ".fenix-run-result.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_stamp_mismatch_ignored(self):
        """stamp=其它 spec（跨 spec 残留）→ ignore 返回 None。"""
        self._write_shared({"spec": "other-spec", "status": "success"})
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=None))
        self.assertIsNone(self.engine._read_implementer_result("demo"))
        self.engine.logger.warning.assert_called()

    def test_stamp_missing_ignored_fail_closed(self):
        """无 stamp 残留（spec 缺失）→ ignore 返回 None（fail-open 洞关闭）。"""
        self._write_shared({"status": "success"})
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=None))
        self.assertIsNone(self.engine._read_implementer_result("demo"))

    def test_stamp_empty_and_non_string_ignored(self):
        """spec 为空字符串/非字符串 → 一律 ignore（fail-closed）。"""
        for bad in ("", None, 123, ["demo"]):
            payload = {"spec": bad, "status": "success"}
            self._write_shared(payload)
            self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
                MagicMock(return_value=None))
            self.assertIsNone(
                self.engine._read_implementer_result("demo"),
                f"spec={bad!r} 应被 fail-closed 拒绝",
            )

    def test_stamp_match_adopted(self):
        """spec 严格等于当前 spec → 采信并归一化 status。"""
        self._write_shared({"spec": "demo", "status": "success"})
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=None))
        ft = self.engine._read_implementer_result("demo")
        self.assertIsNotNone(ft)
        self.assertEqual(ft["status"], "success")

    def test_worktree_file_stamp_missing_ignored(self):
        """worktree 文件同样 fail-closed：无 stamp → ignore（worktree 复用
        也可能带旧 spec 残留）。"""
        wt = self.project_root / "worktree"
        wt.mkdir(exist_ok=True)
        (wt / ".fenix-run-result.json").write_text(
            json.dumps({"status": "success"}), encoding="utf-8")
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=wt))
        self.assertIsNone(self.engine._read_implementer_result("demo"))

    def test_worktree_file_stamp_match_adopted(self):
        """worktree 文件 stamp 严格匹配 → 采信。"""
        wt = self.project_root / "worktree"
        wt.mkdir(exist_ok=True)
        (wt / ".fenix-run-result.json").write_text(
            json.dumps({"spec": "demo", "status": "verified"}),
            encoding="utf-8")
        self.engine.agent_runner.worktree_manager.find_implementer_worktree = (
            MagicMock(return_value=wt))
        ft = self.engine._read_implementer_result("demo")
        self.assertIsNotNone(ft)
        self.assertEqual(ft["status"], "success")  # verified 归一化为 success


class TestZeroChangeConfirmationPath(unittest.TestCase):
    """零变更哨放行通道：验证确认型 no-op 不重派，直接进验证（2026-09-11 原地修）。

    2026-09-10 fenix-server add-web-ui 事故（impl-add-web-ui-1789053420-a1，
    $1.42 + r1 重建 $1.30）：admin 把 env-blocked 的 spec 复位 ready，但实现分支
    已 merge 进 main——agent 正确验证确认「全部绿、无需改动」报成功，被零变更
    哨误判空转重派，第二轮重蹈覆辙被 admin 亲手 kill。收尾报告已声明零变更原因，
    交付物 19/19 在分支上——哨兵触发时先对账交付物：齐备且分支已并入 main =
    合法确认完成，走正常成功收口（implemented → verifier），不再烧一轮重派。
    """

    def setUp(self):
        import subprocess as sp
        from core.pm_engine import PMEngine
        self.sp = sp
        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.logger = MagicMock()
        self.sm = StateMachine(
            self.project_root / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger,
        )
        # 真实 git 仓库：main 一个提交，分支 fenix/demo 从 main 同点创建（零新提交）
        def git(*a):
            r = sp.run(["git", "-C", str(self.project_root), *a],
                       capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            return r.stdout
        self.git = git
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (self.project_root / "f.txt").write_text("x", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "init")
        git("branch", "fenix/demo")
        # SPEC 声明交付物 web/main.tsx（Deliverables 声明段）
        spec_dir = self.project_root / "spec" / "changes" / "demo"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "tasks.md").write_text(
            "# Tasks: demo\n\n## Deliverables\n\n```yaml\n"
            "- path: web/main.tsx\n  kind: new\n```\n\n"
            "## 1. 实现\n\n- [x] 1.1 done\n",
            encoding="utf-8",
        )
        # 状态：implementing（零变更哨触发时 spec 的真实状态）
        self.sm.add_spec("demo", {"priority": 5})
        self.sm.transition("demo", "ready")
        self.sm.transition("demo", "implementing")
        self.sm.update_spec("demo", {"_zero_change_attempts": 1})
        # 空 run 转录（无 Edit/Write 工具调用 = 哨兵判定第二条件成立；
        # 缺文件会让 _implementer_zero_change 因 OSError fail-open 返回 False）
        runs_dir = self.project_root / ".fenix" / "runs"
        runs_dir.mkdir(exist_ok=True)
        (runs_dir / "impl-demo-1-a1.jsonl").write_text("", encoding="utf-8")
        # 分支 HEAD 补上交付物（零提交不变——文件在 main 上就有，分支同点）
        git("add", ".")  # no-op，仅保证干净

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_deliverable_on_branch(self):
        """在 main 上落交付物（分支同点继承）——模拟「实现已合并」场景。"""
        web = self.project_root / "web"
        web.mkdir(exist_ok=True)
        (web / "main.tsx").write_text("// impl\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "[fenix] impl")

    def _result(self, run_id="impl-demo-1-a1"):
        return SimpleNamespace(
            success=True, error=None, run_id=run_id, branch="fenix/demo",
            worktree_dirty=[], cancelled=False,
        )

    def _drive_worker(self, file_on_branch=False):
        """驱动 _run_agent_worker 的 implementer 零变更哨分支。

        file_on_branch 模拟 file_exists_on_branch 的返回（交付物守卫校验基准
        为实现分支 HEAD）；真实存在性由真实 git 仓库覆盖（merge-base 判据）。
        """
        # 观察点下移到 dispatcher 级（refactor-giant-classes 3.8 消解回引后
        # dispatcher 直接 self._enqueue/_enqueue_front，不再经 engine 门面）
        self.engine._dispatcher._enqueue = MagicMock()
        self.engine._dispatcher._enqueue_front = MagicMock()
        self.engine._write_impl_result_snapshot = MagicMock()
        self.engine._reconcile_impl_budget = MagicMock()
        self.engine._sync_task_progress = MagicMock()
        self.engine._clear_dispatch_conflict = MagicMock(return_value={})
        wm = MagicMock()
        wm.find_implementer_worktree = MagicMock(return_value=None)
        # 19a447af3bfc 后零变更哨补查 worktree git status：本夹具分支经
        # `git branch` 创建、未注册 worktree，真实 find_worktree_path 返回
        # None（无匹配）→ 哨兵跳过该检查；未 stub 会拿到真值 MagicMock 使
        # git status 失败误判「非零变更」，零变更哨不触发、走错收口路径。
        wm.find_worktree_path = MagicMock(return_value=None)
        wm.merge_back_from_branch.return_value = (True, "")
        wm.last_stash_pop_conflicts = []
        wm.consume_legacy = MagicMock()
        wm.file_exists_on_branch = MagicMock(return_value=file_on_branch)
        self.engine.agent_runner.worktree_manager = wm
        self.engine.agent_runner.run_implementer = MagicMock(
            return_value=self._result())
        self.engine._dispatcher._run_agent_worker("demo", "implementer", 5)

    def test_confirmed_noop_advances_to_verification(self):
        """交付物齐备 + 分支已并入 main → 确认型 no-op：转 implemented 入队
        verifier，不重派 implementer，零变更计数清零。"""
        self._write_deliverable_on_branch()
        self._drive_worker(file_on_branch=True)
        entry = self.sm.read_one("demo")
        self.assertEqual(entry["status"], "implemented")
        # 正常成功收口语义：verifier 排队（队列头）、run 字段落定、error 清、计数清零
        self.engine._dispatcher._enqueue_front.assert_called_once_with("demo", "verifier")
        impl_calls = [
            c for c in self.engine._dispatcher._enqueue_front.call_args_list
            if c.args[1] == "implementer"
        ]
        self.assertEqual(impl_calls, [])
        self.assertIsNone(entry["error"])
        self.assertEqual(int(entry.get("_zero_change_attempts", 0) or 0), 0)
        self.assertEqual(entry["implementer_run"], "impl-demo-1-a1")

    def test_missing_deliverables_still_redispatches(self):
        """交付物缺件（分支上没有声明的路径）→ 真空转，维持既有重派路径。"""
        # 分支已并入 main（同点）但 main 上没有 web/main.tsx → 缺件
        self._drive_worker()
        entry = self.sm.read_one("demo")
        self.assertEqual(entry["status"], "ready")
        self.assertIn("零变更", entry["error"])
        self.assertEqual(int(entry["_zero_change_attempts"]), 2)
        self.engine._dispatcher._enqueue_front.assert_called_once_with("demo", "implementer")

    def test_branch_gone_fails_open_to_redispatch(self):
        """分支不存在（rev-list 失败）→ 哨兵判定 fail-open 返回 False，
        零变更哨不触发；结果文件 status=success 时按正常成功路径走
        （implemented），不误派。锁定既有 fail-open 语义不被放行通道破坏。"""
        self._write_deliverable_on_branch()
        self.git("branch", "-D", "fenix/demo")
        r = self._result()
        self.assertFalse(self.engine._implementer_zero_change("demo", r))


class TestImplementationBranchHasCommits(unittest.TestCase):
    """fix-fasttrack-resultfile-missing-redispatch 1.3：_implementation_branch_has_commits
    四态单测（真实 git 仓库，与零变更哨共用 rev-list 判定单一来源）。

    覆盖 design D1 的 conservative fail-open 语义：
    - 分支有提交 → True；
    - 分支零提交 / result.branch 为空 / rev-list 失败 → False（一律走重派，不吞风险）。
    """

    def setUp(self):
        import subprocess as sp
        from core.pm_engine import PMEngine
        self.sp = sp
        self.tmpdir = tempfile.mkdtemp()
        self.project_root = Path(self.tmpdir)
        (self.project_root / ".fenix").mkdir(parents=True, exist_ok=True)
        self.logger = MagicMock()
        self.sm = StateMachine(
            self.project_root / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(
            self.sm, MagicMock(), {}, self.project_root, self.logger,
        )

        def git(*a):
            r = sp.run(["git", "-C", str(self.project_root), *a],
                       capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            return r.stdout
        self.git = git
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (self.project_root / "f.txt").write_text("x", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "init")
        git("branch", "fenix/demo")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _result(self, branch="fenix/demo"):
        return SimpleNamespace(success=True, error=None, run_id="r1", branch=branch)

    def test_branch_with_commits_returns_true(self):
        """分支相对 main 已有提交 → True。"""
        (self.project_root / "work.txt").write_text("impl", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "[fenix] impl")
        self.git("checkout", "-q", "fenix/demo")
        (self.project_root / "work.txt").write_text("impl2", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "[fenix] impl2")
        self.git("checkout", "-q", "main")
        self.assertTrue(self.engine._implementation_branch_has_commits(
            self._result()))

    def test_branch_zero_commits_returns_false(self):
        """分支与 main 同点（零新提交）→ False。"""
        self.assertFalse(self.engine._implementation_branch_has_commits(
            self._result()))

    def test_empty_branch_returns_false(self):
        """result.branch 为空（失败/中断 run 不填分支）→ False。"""
        self.assertFalse(self.engine._implementation_branch_has_commits(
            self._result(branch=None)))
        self.assertFalse(self.engine._implementation_branch_has_commits(
            self._result(branch="")))

    def test_rev_list_failure_returns_false(self):
        """分支被删除（rev-list 失败）→ False（fail-open，不吞风险）。"""
        self.git("branch", "-D", "fenix/demo")
        self.assertFalse(self.engine._implementation_branch_has_commits(
            self._result()))

    def test_zero_change_reuses_helper_semantics(self):
        """零变更哨与 helper 共用判定：分支有提交 → 零变更哨判 False。"""
        (self.project_root / "work.txt").write_text("impl", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "[fenix] impl")
        self.git("checkout", "-q", "fenix/demo")
        (self.project_root / "work.txt").write_text("impl2", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "[fenix] impl2")
        self.git("checkout", "-q", "main")
        self.assertFalse(self.engine._implementer_zero_change(
            "demo", self._result()))


class TestBranchNonEmptyNotMergedAssumption(unittest.TestCase):
    """9.11/verify: branch 非空但未合并进 main 时，verification 不断言
    「branch 非空 ⇒ 已合并」（固化 verification.py:5248 的假设）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.proot = Path(self.tmpdir) / "repo"
        self.proot.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q")
        self.git("config", "user.email", "test@fenix.local")
        self.git("config", "user.name", "Fenix Test")
        self.git("config", "commit.gpgsign", "false")
        (self.proot / "base.py").write_text("BASE\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("branch", "-M", "main")
        self.logger = MagicMock()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def git(self, *args, check=True):
        r = subprocess.run(
            ["git", "-C", str(self.proot), *args],
            capture_output=True, text=True,
        )
        if check and r.returncode != 0:
            raise RuntimeError(f"git {args} failed: {r.stderr}")
        return r

    def test_unmerged_branch_not_duplicate_verification(self):
        """branch 非空 + 未合并 main：verification 以 git 事实判定
        （_branch_merged_into_tree），不读字段值，不重复认证为「已合并」。"""
        from core.pm_engine.verification import _branch_merged_into_tree
        # 创建实现分支但不合并进 main
        self.git("checkout", "-q", "-b", "fenix/feat-1234567890")
        (self.proot / "feat.py").write_text("IMPL\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "[fenix] impl")
        self.git("checkout", "-q", "main")
        # _branch_merged_into_tree 应返回 False（git 事实：未合并）
        merged = _branch_merged_into_tree("fenix/feat-1234567890", self.proot)
        self.assertFalse(merged,
                         "未合并分支 MUST NOT 被判定为已合并（git 事实为准）")
        # branch 非空但未合并 → 验证路径问 git 而非字段值
        # 验证后仍然返回 ready（不触发 testing），与 branch 为空等价
        merged2 = _branch_merged_into_tree("fenix/feat-1234567890", self.proot)
        self.assertFalse(merged2,
                         "重复调用结论一致（git 为单一事实源）")


if __name__ == "__main__":
    unittest.main()
