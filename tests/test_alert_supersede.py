"""告警根因标签与 supersede 批量失效（add-provider-validation-alert-governance 4.x）。

覆盖 tasks 4.1 / 4.2 / 4.4 / 4.6（4.3 前端呈现见 dashboard 源码与构建门）：

- cause 字段账本增量：append 带 cause 落库、非法 cause 归一 None；
  _make_signal 按封闭映射注入（verify_contract_missing→contract、
  daemon_errors→daemon-error、映射外→None 不臆造）；_signal_record 透传；
- supersede_by_cause：单事务批量原子（signal+escalation 双 kind 同批）、
  已处置/异根因不波及、unknown 根因硬拒不参与自动失效；
- revert_supersede：仅 superseded 态可人工撤销恢复未处理，其余终态拒回退；
- 触发观测点两半判据（design D5）：校验干净加载 + 派发成功实测（runner
  _maybe_supersede_model_chain_alerts）——校验不干净不触发；账本无目标零写回
  （mtime 不变，幂等可重入）；
- backfill_causes 存量回填：未处理无 cause 按高置信封闭映射推断 + 注记前缀、
  已有 cause/已处置/映射外不动、幂等（daemon 启动首轮一次性语义）。
"""

import tempfile
import unittest
from pathlib import Path

from core.admin_monitor import SIGNAL_CAUSE_MAP, AdminMonitor
from core.admin_store import (
    AUTO_RESOLVE_BY,
    DEFAULT_ALERT_CAUSE,
    ESCALATION,
    SIGNAL,
    SUPERSEDED_BY,
    AdminStore,
)
from core.agent_runner.runner import AgentRunner
from core.alert_lifecycle import (
    BACKFILL_SIGNAL_TYPES,
    CONDITION_INFRA_TRANSIENT_SELF_HEALED,
    CONDITION_SPEC_DELIVERED_ADJUDICATED,
    CONDITION_SPEC_TERMINAL_OR_UNBLOCKED,
    CONDITION_SPEC_VERIFIED,
    _SIGNAL_CONDITIONS,
    build_trigger,
    evaluate_alert,
    find_resolvable,
)

from tests.helpers import FakeLogger
from test_provider_ref_validation import _RunnerStub, _cfg, _providers


def _providers_registry():
    return _providers("bigmodel.cn")


class SupersedeStoreTest(unittest.TestCase):
    """supersede_by_cause / revert_supersede 存储层语义（tasks 4.2 / 4.4）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proot = Path(tmp.name) / "proj"
        self.proot.mkdir()
        self.store = AdminStore(self.proot, FakeLogger())

    def _seed(self, cause=None, signal_type="provider_ref_invalid", kind=SIGNAL,
              fingerprint=None, spec=None, severity="major"):
        entry = {
            "kind": kind,
            "signal_type": signal_type,
            "spec": spec,
            "severity": severity,
            "description": "d",
            "evidence": "e",
        }
        if cause:
            entry["cause"] = cause
        if fingerprint:
            entry["fingerprint"] = fingerprint
        rec = self.store.append(entry)
        self.assertIsNotNone(rec)
        return rec

    def test_supersede_batch_is_atomic_across_kinds(self):
        mc1 = self._seed(cause="model-chain")
        mc2 = self._seed(cause="model-chain", kind="escalation")
        other = self._seed(cause="contract", signal_type="verify_contract_missing")
        nocause = self._seed()
        handled = self._seed(cause="model-chain")
        self.assertTrue(self.store.mark_signal_handled(handled["id"]))

        note = "模型链修复生效（观测点 model-chain：校验干净加载 + 派发成功）"
        count = self.store.supersede_by_cause("model-chain", note)
        # 双 kind 同批、已处置不重复计入
        self.assertEqual(count, 2)

        by_id = {r["id"]: r for r in self.store.read_all()}
        for rid in (mc1["id"], mc2["id"]):
            rec = by_id[rid]
            self.assertTrue(rec["handled"])
            self.assertEqual(rec["handled_by"], SUPERSEDED_BY)
            self.assertEqual(rec["resolve_note"], note)
            self.assertTrue(rec.get("handled_at"))
        # 异根因 / 无 cause / 已有终态不波及
        self.assertFalse(by_id[other["id"]]["handled"])
        self.assertFalse(by_id[nocause["id"]]["handled"])
        got = by_id[handled["id"]]
        self.assertTrue(got["handled"])
        self.assertNotEqual(got.get("handled_by"), SUPERSEDED_BY)

    def test_supersede_unknown_cause_hard_rejected(self):
        mc = self._seed(cause="model-chain")
        # unknown（DEFAULT_ALERT_CAUSE）与空值硬拒不参与自动失效（误归因防呆）
        self.assertEqual(self.store.supersede_by_cause(DEFAULT_ALERT_CAUSE, "n"), 0)
        self.assertEqual(self.store.supersede_by_cause("", "n"), 0)
        self.assertEqual(self.store.supersede_by_cause(None, "n"), 0)
        rec = {r["id"]: r for r in self.store.read_all()}[mc["id"]]
        self.assertFalse(rec["handled"])

    def test_revert_supersede_restores_unhandled(self):
        mc = self._seed(cause="model-chain")
        self.assertEqual(self.store.supersede_by_cause("model-chain", "note-x"), 1)

        self.assertTrue(self.store.revert_supersede(mc["id"]))
        rec = {r["id"]: r for r in self.store.read_all()}[mc["id"]]
        self.assertFalse(rec["handled"])
        self.assertIsNone(rec["handled_by"])
        self.assertIsNone(rec["handled_at"])
        self.assertIn("人工撤销", rec["resolve_note"])

    def test_revert_only_applies_to_superseded_state(self):
        # 其余终态（人工 resolved / auto-resolve）MUST NOT 经撤销入口回退
        resolved = self._seed(cause="contract")
        self.assertTrue(self.store.mark_signal_handled(resolved["id"]))
        auto = self._seed(signal_type="provider_ref_invalid", fingerprint="r:bad")
        self.store.auto_resolve_by_type_fingerprint(
            "provider_ref_invalid", set(), "n"
        )
        self.assertFalse(self.store.revert_supersede(resolved["id"]))
        self.assertFalse(self.store.revert_supersede(auto["id"]))
        self.assertFalse(self.store.revert_supersede("no-such-id"))
        by_id = {r["id"]: r for r in self.store.read_all()}
        self.assertEqual(by_id[auto["id"]]["handled_by"], AUTO_RESOLVE_BY)


class ObservationGateTest(unittest.TestCase):
    """_maybe_supersede_model_chain_alerts 触发观测点两半判据（task 4.2，D5）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proot = Path(tmp.name) / "proj"
        self.proot.mkdir()
        self.store = AdminStore(self.proot, FakeLogger())
        self.stub = _RunnerStub(_cfg(_providers_registry()))
        self.stub.project_root = self.proot

    def _seed_model_chain(self, n=2):
        for i in range(n):
            self.store.append(
                {
                    "kind": SIGNAL,
                    "signal_type": "provider_ref_invalid",
                    "spec": None,
                    "severity": "major",
                    "cause": "model-chain",
                    "fingerprint": f"implementer:ghost-{i}",
                    "description": "d",
                    "evidence": "e",
                }
            )

    def _handled_ids(self):
        return {
            r["id"]: r
            for r in self.store.read_all()
            if r.get("handled_by") == SUPERSEDED_BY
        }

    def test_clean_config_and_ledger_triggers_supersede(self):
        self._seed_model_chain()
        self.stub._maybe_supersede_model_chain_alerts()
        self.assertEqual(len(self._handled_ids()), 2)

    def test_dirty_config_blocks_trigger(self):
        # 观测点不全（校验不干净：配置仍有未注册引用）→ 不触发，防误失效
        self._seed_model_chain()
        self.stub.config = {
            "llm": {"providers": _providers_registry()},
            "agents": {"models": {"implementer": {"provider": "ghost-x"}}},
        }
        self.stub._maybe_supersede_model_chain_alerts()
        self.assertEqual(len(self._handled_ids()), 0)
        unhandled = [
            r for r in self.store.read_all()
            if r.get("cause") == "model-chain" and not r.get("handled")
        ]
        self.assertEqual(len(unhandled), 2)

    def test_empty_ledger_zero_writeback(self):
        # 账本无目标记录：零写回（mtime 不变）——幂等可重入
        self.stub._maybe_supersede_model_chain_alerts()
        path = self.proot / ".fenix" / "admin_alerts.json"
        self.assertFalse(path.exists())

        self._seed_model_chain()
        self.stub._maybe_supersede_model_chain_alerts()
        mtime1 = path.stat().st_mtime_ns
        self.stub._maybe_supersede_model_chain_alerts()
        self.assertEqual(path.stat().st_mtime_ns, mtime1)

    def test_unknown_cause_records_survive_clean_dispatch(self):
        # unknown 根因记录不参与自动失效（4.4 防呆；即便观测点全通过）
        self.store.append(
            {
                "kind": SIGNAL,
                "signal_type": "verify_regression_missing",
                "spec": "spec-a",
                "severity": "major",
                "description": "d",
                "evidence": "e",
            }
        )
        self.stub._maybe_supersede_model_chain_alerts()
        rec = self.store.read_all()[0]
        self.assertFalse(rec["handled"])


class CauseFieldTest(unittest.TestCase):
    """cause 字段账本增量与产生方注入（tasks 4.1 / 4.6）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.proot = self.tmp / "proj"
        self.proot.mkdir()

    def test_append_persists_cause_and_sanitizes_illegal(self):
        store = AdminStore(self.proot, FakeLogger())
        rec = store.append(
            {
                "kind": SIGNAL,
                "signal_type": "provider_ref_invalid",
                "severity": "major",
                "cause": "model-chain",
                "description": "d",
                "evidence": "e",
            }
        )
        self.assertEqual(rec["cause"], "model-chain")
        bad = store.append(
            {
                "kind": SIGNAL,
                "signal_type": "x",
                "severity": "info",
                "cause": "bogus-cause",
                "description": "d",
                "evidence": "e",
            }
        )
        # 封闭枚举外的非法值归 None（读侧容错 unknown，不臆造枚举值）
        self.assertIsNone(bad["cause"])

    def test_make_signal_injects_cause_from_closed_map(self):
        from test_admin import make_monitor

        _, mon = make_monitor(self.tmp, {})
        sig = mon._make_signal(
            "verify_contract_missing", "spec-a", "d", "e"
        )
        self.assertEqual(sig["cause"], "contract")
        sig = mon._make_signal("daemon_errors", None, "d", "e")
        self.assertEqual(sig["cause"], "daemon-error")
        # 映射外类型 cause=None（读侧容错 unknown）
        sig = mon._make_signal("repeated_failures", "spec-a", "d", "e")
        self.assertIsNone(sig["cause"])
        # 权威映射 sanity：契约族三类型全归 contract
        self.assertEqual(SIGNAL_CAUSE_MAP["verify_contract_redraft"], "contract")
        self.assertEqual(SIGNAL_CAUSE_MAP["verify_regression_missing"], "contract")

    def test_signal_record_passes_cause_through(self):
        from test_admin import make_monitor

        _, mon = make_monitor(self.tmp, {})
        signal = {
            "signal_type": "daemon_errors",
            "spec": None,
            "severity": "major",
            "cause": "daemon-error",
            "description": "d",
            "evidence": "e",
            "recommended_action": "a",
        }
        record = mon._signal_record(signal, escalated=False)
        self.assertEqual(record.get("cause"), "daemon-error")


class CauseBackfillTest(unittest.TestCase):
    """backfill_causes 存量账本回填（task 4.6，daemon 启动首轮一次性）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proot = Path(tmp.name) / "proj"
        self.proot.mkdir()
        self.store = AdminStore(self.proot, FakeLogger())

    def _seed(self, signal_type, handled=False, cause=None, note=None):
        rec = self.store.append(
            {
                "kind": SIGNAL,
                "signal_type": signal_type,
                "spec": None,
                "severity": "major",
                "description": "d",
                "evidence": "e",
                **({"cause": cause} if cause else {}),
                **({"resolve_note": note} if note else {}),
            }
        )
        if handled:
            self.store.mark_signal_handled(rec["id"])
        return rec

    def test_backfill_maps_known_types_and_prefixes_notes(self):
        plain = self._seed("verify_contract_missing")
        errs = self._seed("daemon_errors")
        withnote = self._seed("verify_contract_missing", note="先前人工注记")
        done = self._seed("verify_contract_missing", handled=True)  # 已处置不回填
        withcause = self._seed("verify_contract_missing", cause="contract")  # 已有 cause 不动
        self._seed("repeated_failures")  # 映射外不回填（保持无 cause=unknown）

        n = self.store.backfill_causes(SIGNAL_CAUSE_MAP)
        self.assertEqual(n, 3)

        by_id = {r["id"]: r for r in self.store.read_all()}
        got = by_id[plain["id"]]
        self.assertEqual(got["cause"], "contract")
        self.assertIn("存量回填", got["resolve_note"])
        self.assertEqual(by_id[errs["id"]]["cause"], "daemon-error")
        # 已有注记前缀追加（不覆盖人工历史）
        got = by_id[withnote["id"]]
        self.assertEqual(got["cause"], "contract")
        self.assertEqual(got["resolve_note"], "存量回填：先前人工注记")
        # 已处置不旁路改写（handled 历史保持）；已有 cause 不重复回填
        self.assertTrue(by_id[done["id"]]["handled"])
        self.assertIsNone(by_id[done["id"]].get("resolve_note"))
        self.assertEqual(by_id[withcause["id"]]["cause"], "contract")
        self.assertIsNone(by_id[withcause["id"]].get("resolve_note"))
        self.assertFalse(by_id[plain["id"]]["handled"])
        mapped = [r for r in self.store.read_all() if r.get("cause") == "model-chain"]
        self.assertEqual(mapped, [])
        outsider = [
            r for r in self.store.read_all() if r.get("signal_type") == "repeated_failures"
        ][0]
        self.assertIsNone(outsider.get("cause"))

    def test_backfill_is_idempotent(self):
        self._seed("verify_contract_missing")
        self.assertEqual(self.store.backfill_causes(SIGNAL_CAUSE_MAP), 1)
        self.assertEqual(self.store.backfill_causes(SIGNAL_CAUSE_MAP), 0)

    def test_non_dict_mapping_rejected(self):
        self._seed("verify_contract_missing")
        self.assertEqual(self.store.backfill_causes(None), 0)
        self.assertEqual(self.store.backfill_causes("contract"), 0)


class PanelViewTest(unittest.TestCase):
    """面板呈现数据面（task 4.3 后端半边）：resolved 视图扩 superseded 口径。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proot = Path(tmp.name) / "proj"
        self.proot.mkdir()
        self.store = AdminStore(self.proot, FakeLogger())

    def _seed_signal(self, handled_by=None, fingerprint=None):
        rec = self.store.append(
            {
                "kind": SIGNAL,
                "signal_type": "provider_ref_invalid",
                "spec": None,
                "severity": "major",
                "cause": "model-chain",
                "description": "d",
                "evidence": "e",
                **({"fingerprint": fingerprint} if fingerprint else {}),
            }
        )
        if handled_by == SUPERSEDED_BY:
            self.store.supersede_by_cause("model-chain", "note")
        elif handled_by == AUTO_RESOLVE_BY:
            self.store.auto_resolve_by_type_fingerprint(
                "provider_ref_invalid", set(), "n"
            )
        elif handled_by == "human":
            self.store.mark_signal_handled(rec["id"])
        return rec

    def _resolved_ids(self) -> set:
        from core.dashboard.data.admin_alerts import (
            _resolved_records,
            revert_superseded_alert,
        )

        self._revert_fn = revert_superseded_alert
        records = AdminStore(self.proot, FakeLogger()).read_all()
        return {r["id"] for r in _resolved_records(records)}

    def test_resolved_view_includes_superseded_and_selfheal_signals(self):
        sup = self._seed_signal(handled_by=SUPERSEDED_BY)
        auto = self._seed_signal(fingerprint="implementer:ghost-a")
        self.store.auto_resolve_by_type_fingerprint(
            "provider_ref_invalid", set(), "n"
        )
        got = self._resolved_ids()
        self.assertIn(sup["id"], got)  # 4.3：已失效进已处理折叠区（可纠错可见）
        # auto-resolve 的 signal 不进本视图（5.3 既有口径只认 auto-self-heal，
        # 本任务仅扩 superseded、不扩自动化词表其余成员）
        self.assertNotIn(auto["id"], got)

    def test_resolved_view_still_excludes_manual_and_unhandled_signals(self):
        manual = self._seed_signal(handled_by="human")
        fresh = self._seed_signal()
        got = self._resolved_ids()
        self.assertNotIn(manual["id"], got)  # 人工 mark 的信号不进本视图（既有口径）
        self.assertNotIn(fresh["id"], got)

    def test_revert_alert_data_fn_passthrough(self):
        rec = self._seed_signal(handled_by=SUPERSEDED_BY)
        from core.dashboard.data.admin_alerts import revert_superseded_alert

        self.assertTrue(revert_superseded_alert(self.proot, rec["id"]))
        got = {r["id"]: r for r in AdminStore(self.proot, FakeLogger()).read_all()}
        self.assertFalse(got[rec["id"]]["handled"])
        # 非 superseded 终态不可回退（判定单点在 store）
        done = self.store.append(
            {
                "kind": SIGNAL,
                "signal_type": "x",
                "spec": None,
                "severity": "info",
                "description": "d",
                "evidence": "e",
            }
        )
        self.store.mark_signal_handled(done["id"])
        self.assertFalse(revert_superseded_alert(self.proot, done["id"]))

    def test_revert_fn_reachable_via_facade(self):
        # BUG-01 回归（验证报告 alert-panel-undo-supersede-restore，第 1 轮
        # 打回）：路由 _api_alert_revert_supersede 经 ``dashboard_data.<name>``
        # 属性访问调用，门面 __init__ 漏 re-export 时 AttributeError → 撤销
        # 端点恒 500。本测试穿透门面属性访问（既有用例直从 admin_alerts
        # 导入、绕过门面），封堵该漏测缺口。
        import core.dashboard.data as dashboard_data

        rec = self._seed_signal(handled_by=SUPERSEDED_BY)
        self.assertTrue(dashboard_data.revert_superseded_alert(self.proot, rec["id"]))
        got = {r["id"]: r for r in AdminStore(self.proot, FakeLogger()).read_all()}
        self.assertFalse(got[rec["id"]]["handled"])

    def test_revert_supersede_route_registered(self):
        # 撤销端点路由注册（regex 参数化，与 /handled 同款形态）
        from core.dashboard.routes import base as routes_base

        patterns = [p for kind, p, *_ in routes_base._API_POST_ROUTES if kind == "regex"]
        self.assertTrue(
            any("revert-supersede" in p for p in patterns),
            f"revert-supersede 路由未注册: {patterns}",
        )


# ═════════════════════════════════════════════════════════════════
# evo-escalation-terminal-supersede-coverage：env_fix_receipt_unverified
# 终态自动收口扩容（tasks 1.1 / 2.1）
# ═════════════════════════════════════════════════════════════════

_DONE_AT = "2026-12-05T03:00:00+00:00"
_EFR_SIGNAL = "env_fix_receipt_unverified"


class EnvFixReceiptTerminalCloseoutTest(unittest.TestCase):
    """处置回执未验证升级告警挂 terminal-only 族自动收口。

    - 注册进 _SIGNAL_CONDITIONS（spec_delivered_adjudicated）并扩进
      BACKFILL_SIGNAL_TYPES（存量无 trigger 条目回填）；
    - 诉求 SPEC 终态（done/pushed/archived）→ 自动收口且留痕
      （handled_by=auto-resolve、注记含终态与状态变更时刻）；
    - 在途态不提前收口（R4）；spec=None 收敛升级族不注册不收口（R3）；
    - backfill=False 常规巡检轮对无 trigger 存量条目不收口
      （design D2 回填一次性语义负例锚）；
    - 既有九类注册条目条件与评估结果不回归。
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proot = Path(tmp.name) / "proj"
        self.proot.mkdir()
        self.store = AdminStore(self.proot, FakeLogger())

    def _seed(self, spec="website-home", trigger=True):
        """台账落一条 env_fix_receipt_unverified 升级告警（4d9d041fd54c 同型）。"""
        entry = {
            "kind": ESCALATION,
            "signal_type": _EFR_SIGNAL,
            "spec": spec,
            "severity": "major",
            "description": "处置回执落地校验失败：判定窗内既无 STATE 迁移亦无预期类型 run 派发",
            "evidence": "expected_status=testing; expected_run_type=code-fix; window_minutes=180",
        }
        if trigger:
            entry["trigger"] = build_trigger(_EFR_SIGNAL, spec)
        return self.store.append(entry)

    def _alert(self, spec="website-home", trigger=True) -> dict:
        alert = {
            "id": "efr-1",
            "kind": ESCALATION,
            "signal_type": _EFR_SIGNAL,
            "spec": spec,
            "handled": False,
            "description": "处置回执落地校验失败",
            "evidence": "expected_status=testing; window_minutes=180",
        }
        if trigger:
            alert["trigger"] = build_trigger(_EFR_SIGNAL, spec)
        return alert

    # ── 1.1 注册表与埋点 ────────────────────────────────────

    def test_registry_registration_and_trigger_shape(self):
        self.assertEqual(
            _SIGNAL_CONDITIONS.get(_EFR_SIGNAL),
            CONDITION_SPEC_DELIVERED_ADJUDICATED,
        )
        self.assertIn(_EFR_SIGNAL, BACKFILL_SIGNAL_TYPES)
        # 写入点埋点推导同一条件（attach_trigger 经注册表统一出口，
        # admin_monitor env_fix_receipt 核验失败升级点已调 attach_trigger）
        self.assertEqual(
            build_trigger(_EFR_SIGNAL, "website-home"),
            {
                "type": _EFR_SIGNAL,
                "spec": "website-home",
                "condition": CONDITION_SPEC_DELIVERED_ADJUDICATED,
            },
        )

    # ── 2.1 终态收口与留痕 ──────────────────────────────────

    def test_terminal_done_auto_resolves_with_trace(self):
        rec = self._seed()
        specs = {"website-home": {"status": "done", "updated": _DONE_AT}}
        resolvable = find_resolvable(self.store.read_all(), specs)
        self.assertEqual(len(resolvable), 1)
        self.assertEqual(self.store.auto_resolve(resolvable), 1)
        after = {r["id"]: r for r in self.store.read_all()}[rec["id"]]
        self.assertTrue(after["handled"])
        self.assertEqual(after["handled_by"], AUTO_RESOLVE_BY)
        self.assertTrue(after["handled_at"])
        # 留痕不删 + 注记含 spec 名、终态、状态变更时刻、signal_type
        self.assertIn("website-home", after["resolve_note"])
        self.assertIn("终态 done", after["resolve_note"])
        self.assertIn(_DONE_AT, after["resolve_note"])
        self.assertIn(_EFR_SIGNAL, after["resolve_note"])
        # 本体字段不被伪造
        self.assertEqual(after["signal_type"], _EFR_SIGNAL)
        self.assertTrue(after["description"].startswith("处置回执落地校验失败"))

    def test_terminal_pushed_and_archived_also_resolve(self):
        for status in ("pushed", "archived"):
            note = evaluate_alert(self._alert(), {"website-home": {"status": status}})
            self.assertIsNotNone(note, status)
            self.assertIn(f"终态 {status}", note)

    def test_inflight_statuses_not_resolved(self):
        """R4 负例锚：在途态一律保持原状（MUST NOT 挂宽松 unblocked 条件）。"""
        alert = self._alert()
        for status in ("drafted", "ready", "implementing", "implemented",
                       "testing", "blocked", ""):
            self.assertIsNone(
                evaluate_alert(alert, {"website-home": {"status": status}}),
                f"status={status!r} 在途态不得提前收口",
            )

    # ── R3 收敛升级族豁免 ───────────────────────────────────

    def test_convergence_escalation_family_stays_manual(self):
        """spec=None 的孤儿处置收敛核查升级族（verify_regression_missing）
        不注册：不埋点、不回填、保持人工三选一裁决出口（fail-closed）。"""
        self.assertNotIn("verify_regression_missing", _SIGNAL_CONDITIONS)
        self.assertNotIn("verify_regression_missing", BACKFILL_SIGNAL_TYPES)
        self.assertIsNone(build_trigger("verify_regression_missing", None))
        legacy = {
            "id": "vr-1", "kind": ESCALATION,
            "signal_type": "verify_regression_missing", "spec": None,
            "handled": False,
        }
        self.assertEqual(find_resolvable([legacy], {}, backfill=True), [])
        # 本类型自身 spec=None 形态无法关联主体，同样保持原状
        self.assertIsNone(evaluate_alert(self._alert(spec=None), {}))

    # ── 2.1 存量回填（D2 两半）──────────────────────────────

    def test_backfill_resolves_triggerless_legacy_when_terminal(self):
        legacy = self._seed(trigger=False)
        specs = {"website-home": {"status": "done", "updated": _DONE_AT}}
        resolvable = find_resolvable(self.store.read_all(), specs, backfill=True)
        self.assertEqual(len(resolvable), 1)
        self.assertEqual(self.store.auto_resolve(resolvable), 1)
        after = {r["id"]: r for r in self.store.read_all()}[legacy["id"]]
        self.assertTrue(after["handled"])
        self.assertEqual(after["handled_by"], AUTO_RESOLVE_BY)
        self.assertTrue(after["resolve_note"].startswith("存量回填"))
        self.assertIn("终态 done", after["resolve_note"])
        self.assertIn(_DONE_AT, after["resolve_note"])

    def test_backfill_non_terminal_stays(self):
        """回填同走严格分支：诉求 SPEC 在途（testing）不收口。"""
        self._seed(trigger=False)
        specs = {"website-home": {"status": "testing"}}
        self.assertEqual(
            find_resolvable(self.store.read_all(), specs, backfill=True), [])

    def test_regular_scan_without_backfill_leaves_legacy(self):
        """D2 一次性语义负例锚：backfill=False 的常规巡检轮对无 trigger
        存量条目不收口（即便诉求 SPEC 已终态——收口只发生在启动首轮回填）。"""
        legacy = self._seed(trigger=False)
        specs = {"website-home": {"status": "done"}}
        self.assertEqual(
            find_resolvable(self.store.read_all(), specs, backfill=False), [])
        rec = {r["id"]: r for r in self.store.read_all()}[legacy["id"]]
        self.assertFalse(rec["handled"])

    # ── 既有九类不回归 ──────────────────────────────────────

    def test_preexisting_registry_conditions_unchanged(self):
        expected = {
            "verify_fail_escalation": CONDITION_SPEC_TERMINAL_OR_UNBLOCKED,
            "blocked_stuck": CONDITION_SPEC_TERMINAL_OR_UNBLOCKED,
            "spec_content_missing": CONDITION_SPEC_TERMINAL_OR_UNBLOCKED,
            "spec_delivered_no_content": CONDITION_SPEC_DELIVERED_ADJUDICATED,
            "instant_fail_storm": CONDITION_SPEC_DELIVERED_ADJUDICATED,
            "inconclusive_loop": CONDITION_SPEC_VERIFIED,
        }
        for sig, cond in expected.items():
            self.assertEqual(_SIGNAL_CONDITIONS.get(sig), cond, sig)
        # 自愈族三类型条件不变（安静判定通道，非 spec 附着终态判定）
        for sig in ("daemon_errors", "run_infra_failure", "self-evolution"):
            self.assertEqual(
                _SIGNAL_CONDITIONS.get(sig),
                CONDITION_INFRA_TRANSIENT_SELF_HEALED,
                sig,
            )
        # 既有九类 + 本次恰好一类新注册（不多不少，防止顺手扩面）
        self.assertEqual(len(_SIGNAL_CONDITIONS), 10)

    def test_preexisting_evaluation_behavior_unchanged(self):
        """评估行为抽样：三条件族既有语义逐位不动。"""
        # 宽松族：离开 blocked（testing 在途）仍收口（中性解除表述）
        vf = {
            "id": "vf-1", "kind": ESCALATION,
            "signal_type": "verify_fail_escalation", "spec": "s",
            "handled": False,
            "trigger": build_trigger("verify_fail_escalation", "s"),
        }
        note = evaluate_alert(vf, {"s": {"status": "testing"}})
        self.assertIsNotNone(note)
        self.assertIn("已非 blocked", note)
        # terminal-only 既有条目：spec_delivered_no_content 在途不收口
        dnc = {
            "id": "dnc-1", "kind": ESCALATION,
            "signal_type": "spec_delivered_no_content", "spec": "s",
            "handled": False,
            "trigger": build_trigger("spec_delivered_no_content", "s"),
        }
        self.assertIsNone(evaluate_alert(dnc, {"s": {"status": "ready"}}))
        note = evaluate_alert(dnc, {"s": {"status": "done"}})
        self.assertIsNotNone(note)
        # 翻绿族：verified 收口、implemented 不收口
        icl = {
            "id": "icl-1", "kind": ESCALATION,
            "signal_type": "inconclusive_loop", "spec": "s",
            "handled": False,
            "trigger": build_trigger("inconclusive_loop", "s"),
        }
        self.assertIsNotNone(evaluate_alert(icl, {"s": {"status": "verified"}}))
        self.assertIsNone(evaluate_alert(icl, {"s": {"status": "implemented"}}))


if __name__ == "__main__":
    unittest.main()
