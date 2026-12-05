"""tests/test_adjudication_choice_coverage_stale_nudge.py —
evo-add-adjudication-choice-coverage-and-stale-nudge 3.1 全覆盖。

覆盖块：
1. registered_signal_types / choices_for 两类新信号（env_fix_receipt_unverified
   二选 spec 作用域；verify_regression_missing 三选全局作用域，desc 注明
   过渡 shim 让位关系）；import 期 _assert_registry_consistency 一致性；
2. 三个新 action 执行器成功与失败路径（marker 原子写 / escalated 单条清除 /
   失败 ok=False 不误关告警）；
3. marker 缺失/disabled/waived 三态下 code-fix 既有行为不回归
   （缺失=发射+阻断逐字原行为；disabled=只跳过发射仍阻断；waived=不发射
   不阻断、收尾回归零调用）；
4. 24h 附载与 5 条上限（拷贝不就地改写、chain_choices 不覆盖、未注册只附
   摘要、handled/亚龄期不附载）；
5. 72h 升档恰一次（marker 防重复）与 critical/低档位不升；
6. 既有 17 类注册一致性与 admin_auto_exec 档位不回归（新选项全
   state-advance，天然不进 reversible-experiment 自动执行）。
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.admin_store import SIGNAL, AdminStore, ESCALATION
from core.dashboard.data.adjudication_choices import (
    ADMIN_CHAIN_EXCLUDED_CHOICE_IDS,
    SIGNAL_CHANNEL_SIGNAL_TYPES,
    _assert_registry_consistency,
    choice_risk_tier,
    choices_for,
    choices_for_admin_chain,
    is_adjudicable,
    is_human_exclusive_choice,
    registered_signal_types,
)
from tests.helpers import FakeLogger

# 复用同目录既有测试的夹具助手（模块级函数，import 不触发用例执行）
from tests.test_adjudication_choices import _entry, _freeze, _make_proot  # noqa: E402

# 既有 17 类基线（evo-add-adjudication-choice-coverage-and-stale-nudge 之前的
# 注册全集，非作用域扩容不改变既有桶——一致性钉死）
_LEGACY_17_SIGNAL_TYPES = frozenset({
    "impl_budget_exhausted", "judge_rerun_cap", "verify_fail_escalation",
    "redispatch_loop_detected", "spec-review-rejected", "spec-review-incomplete",
    "token_budget", "build_artifact_paths_missing", "inconclusive_loop",
    "maintree_stray_wip_stale", "maintree_untracked_stray_escalated",
    "manual-intervention", "verify_env_blocked", "warning_stale_triage",
    "blocked_stuck", "verify_repeat_failure", "scenario_defect_reroute_exhausted",
})


def _make_store(tmp_path: Path) -> tuple:
    proot = tmp_path / "proj-nudge"
    (proot / ".fenix").mkdir(parents=True)
    return proot, AdminStore(proot, FakeLogger())


def _append_aged(store: AdminStore, kind: str, stype: str, hours: float,
                 severity: str = "major", spec=None, handled=False,
                 description="") -> dict:
    now = datetime.now(timezone.utc)
    return store.append({
        "kind": kind, "signal_type": stype, "spec": spec,
        "severity": severity, "description": description or f"desc-{stype}",
        "created": (now - timedelta(hours=hours)).isoformat(),
        **({"handled": True} if handled else {}),
    })


def _monitor(store: AdminStore):
    from core.admin_monitor import AdminMonitor

    mon = AdminMonitor.__new__(AdminMonitor)
    mon.store = store
    mon.logger = FakeLogger()
    return mon


# ── 1. 两类新信号注册与查询 ──────────────────────────────────────────────


class TestNewBucketRegistration:
    def test_registered_and_consistent_at_import(self):
        """import 期一致性自检通过（模块已导入即已执行）；两类新信号在册。"""
        _assert_registry_consistency()  # 漂移即 AssertionError
        assert "env_fix_receipt_unverified" in registered_signal_types()
        assert "verify_regression_missing" in registered_signal_types()
        assert is_adjudicable("env_fix_receipt_unverified")
        assert is_adjudicable("verify_regression_missing")

    def test_env_bucket_choices_exact(self):
        by_id = {c["id"]: c for c in choices_for("env_fix_receipt_unverified")}
        assert set(by_id) == {"env_fix_confirm_resolved", "env_fix_reenv_reverify"}
        confirm = by_id["env_fix_confirm_resolved"]
        assert confirm["action"] == "ignore"
        assert confirm["spec_scoped"] is True
        assert confirm.get("destructive", False) is False
        assert confirm["risk_tier"] == "state-advance"
        reenv = by_id["env_fix_reenv_reverify"]
        assert reenv["action"] == "reset_verification"
        assert reenv["spec_scoped"] is True
        assert reenv.get("destructive", False) is False
        assert reenv["risk_tier"] == "state-advance"
        # 终态宿主指路文案（SPEC：终态 spec 用前者收口）
        assert "终态" in reenv["desc"]

    def test_regression_bucket_choices_exact_and_shim_note(self):
        by_id = {c["id"]: c for c in choices_for("verify_regression_missing")}
        assert set(by_id) == {
            "disable_regression_lane", "draft_minimal_regression",
            "waive_regression_missing",
        }
        for cid, c in by_id.items():
            assert c["action"] == cid, f"{cid} action 与 id 同名"
            assert c["spec_scoped"] is False, "全局信号 spec_scoped=False 硬约束"
            assert c["risk_tier"] == "state-advance"
            assert "过渡 shim" in c["desc"], f"{cid} desc 须注明过渡 shim"
            assert "根治件" in c["desc"], f"{cid} desc 须注明根治件落地后摘除"
            assert c.get("requires_payload", False) is False

    def test_signal_channel_and_verify_chain_gates(self):
        assert "verify_regression_missing" in SIGNAL_CHANNEL_SIGNAL_TYPES
        from core.dashboard.data.admin_actions import VERIFY_CHAIN_SIGNAL_TYPES

        assert "env_fix_receipt_unverified" in VERIFY_CHAIN_SIGNAL_TYPES, (
            "缺位则 env_fix_reenv_reverify（reset_verification）在显式 "
            "signal_type 分支被拒，选项接线形同虚设"
        )

    def test_admin_chain_face_converged(self):
        got = {c["id"] for c in choices_for_admin_chain("verify_regression_missing")}
        assert got == {"draft_minimal_regression"}
        assert is_human_exclusive_choice("disable_regression_lane")
        assert is_human_exclusive_choice("waive_regression_missing")
        assert not is_human_exclusive_choice("draft_minimal_regression")
        assert {"disable_regression_lane", "waive_regression_missing"} <= (
            set(ADMIN_CHAIN_EXCLUDED_CHOICE_IDS)
        )

    def test_legacy_17_types_intact(self):
        """既有 17 类注册一致性：非作用域扩容不改变既有桶集合。"""
        assert _LEGACY_17_SIGNAL_TYPES <= set(registered_signal_types())
        assert len(registered_signal_types()) == 19


# ── 2. 三个新执行器 成功/失败路径 ────────────────────────────────────────


class TestRegressionLaneExecutors:
    def test_disable_and_waive_write_marker(self, tmp_path):
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot, store = _make_store(tmp_path)
        esc = store.append({"kind": ESCALATION, "signal_type": "token_budget",
                            "spec": "spec-x", "severity": "warning"})
        r = execute_adjudication_choice(str(proot), None, "disable_regression_lane",
                                        note="噪音过多", signal_type="verify_regression_missing")
        assert r["ok"] is True and r["error"] is None
        marker = json.loads((proot / ".fenix" / "regression_lane.json").read_text(encoding="utf-8"))
        assert marker["mode"] == "disabled"
        assert marker["reason"] == "噪音过多"
        assert marker["created"]
        assert any("regression_lane.json" in s for s in r["steps"])
        r2 = execute_adjudication_choice(str(proot), None, "waive_regression_missing",
                                         signal_type="verify_regression_missing")
        assert r2["ok"] is True
        marker2 = json.loads((proot / ".fenix" / "regression_lane.json").read_text(encoding="utf-8"))
        assert marker2["mode"] == "waived"
        # 未附 note 的 reason 兜底非空（留痕可审计）
        assert marker2["reason"]

    def test_marker_write_failure_returns_ok_false(self, tmp_path, monkeypatch):
        """写盘失败如实 ok=False（调用方据此保持告警未处理，不误关）。"""
        import core.dashboard.data.admin_actions as aa

        proot, _store = _make_store(tmp_path)
        monkeypatch.setattr(
            "core.fs_utils.atomic_write_text",
            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
        )
        r = aa.execute_adjudication_choice(str(proot), None, "disable_regression_lane",
                                           signal_type="verify_regression_missing")
        assert r["ok"] is False
        assert r["error"]
        assert not (proot / ".fenix" / "regression_lane.json").exists()

    def test_illegal_mode_fail_closed(self, tmp_path):
        from core.dashboard.data.admin_actions import _write_regression_lane_marker

        proot, _store = _make_store(tmp_path)
        r = _write_regression_lane_marker(str(proot), "bogus", "")
        assert r["ok"] is False
        assert not (proot / ".fenix" / "regression_lane.json").exists()

    def test_draft_clears_latest_unhandled_only(self, tmp_path):
        """清 created 最新一条未 handled 记录的 escalated；历史记录不批量清。"""
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot, store = _make_store(tmp_path)
        proj = proot.name
        now = datetime.now(timezone.utc)
        _old = store.append({
            "kind": SIGNAL, "signal_type": "verify_regression_missing",
            "spec": None, "severity": "major", "escalated": True,
            "evidence": f"项目名={proj}; batch#1", "description": "旧",
            "created": (now - timedelta(hours=48)).isoformat(),
        })
        _new = store.append({
            "kind": SIGNAL, "signal_type": "verify_regression_missing",
            "spec": None, "severity": "major", "escalated": True,
            "evidence": f"项目名={proj}; batch#2", "description": "新",
            "created": (now - timedelta(hours=10)).isoformat(),
        })
        r = execute_adjudication_choice(str(proot), None, "draft_minimal_regression",
                                        signal_type="verify_regression_missing")
        assert r["ok"] is True
        assert r["escalated_cleared"] is True
        assert r["record_id"] == _new["id"], "取 created 最新一条"
        recs = {x["id"]: x for x in store.read_all()}
        assert recs[_old["id"]].get("escalated") is True, "历史记录 MUST NOT 批量清"
        assert recs[_new["id"]].get("escalated") is False, "仅最新一条被清"

    def test_draft_failure_no_matching_record(self, tmp_path):
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot, store = _make_store(tmp_path)
        # 无任何记录 → ok=False
        r = execute_adjudication_choice(str(proot), None, "draft_minimal_regression",
                                        signal_type="verify_regression_missing")
        assert r["ok"] is False and r["error"]
        # 记录已 handled → 不在候选集 → ok=False
        _append_aged(store, SIGNAL, "verify_regression_missing", 30, handled=True)
        r2 = execute_adjudication_choice(str(proot), None, "draft_minimal_regression",
                                         signal_type="verify_regression_missing")
        assert r2["ok"] is False
        # evidence 项目名不匹配 → 不跨项目误清
        rec = store.append({"kind": SIGNAL, "signal_type": "verify_regression_missing",
                            "spec": None, "severity": "major", "escalated": True,
                            "evidence": "项目名=other-project; x"})
        r3 = execute_adjudication_choice(str(proot), None, "draft_minimal_regression",
                                         signal_type="verify_regression_missing")
        assert r3["ok"] is False
        still = [x for x in store.read_all() if x["id"] == rec["id"]][0]
        assert still.get("escalated") is True


# ── 3. env 两选项执行（终态收口 / 非冻结拒绝） ───────────────────────────


class TestEnvFixChoiceExecution:
    def test_terminal_host_confirm_resolved_closes(self, tmp_path):
        """终态宿主 spec（done）一键收口：action=ignore 成功、spec 状态不变。"""
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot = _make_proot(tmp_path)
        assert _entry(proot, "spec-done")["status"] == "done"
        r = execute_adjudication_choice(proot, "spec-done", "env_fix_confirm_resolved",
                                        signal_type="env_fix_receipt_unverified")
        assert r["ok"] is True
        assert _entry(proot, "spec-done")["status"] == "done", "spec 状态不变"

    def test_reenv_reverify_rejects_non_frozen(self, tmp_path):
        """非冻结/blocked 宿主拒绝：ok=False + 原因；告警由调用方保持未处理。"""
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot = _make_proot(tmp_path)
        r = execute_adjudication_choice(proot, "spec-normal", "env_fix_reenv_reverify",
                                        signal_type="env_fix_receipt_unverified")
        assert r["ok"] is False
        assert "未处于冻结/blocked" in r["error"]
        assert _entry(proot, "spec-normal")["status"] == "implementing"

    def test_reenv_reverify_rejects_terminal_host(self, tmp_path):
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot = _make_proot(tmp_path)
        r = execute_adjudication_choice(proot, "spec-done", "env_fix_reenv_reverify",
                                        signal_type="env_fix_receipt_unverified")
        assert r["ok"] is False
        assert _entry(proot, "spec-done")["status"] == "done"

    def test_reenv_reverify_succeeds_on_frozen_host(self, tmp_path):
        """冻结/blocked 宿主放行：reset_verification 全链路成功（→ready）。"""
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot = _make_proot(tmp_path)
        vp = proot / ".fenix" / "verify-progress" / "spec-frozen"
        vp.mkdir(parents=True)
        (vp / "test_scenarios.json").write_text("{}", encoding="utf-8")
        (vp / "_scenarios_full.json").write_text("{}", encoding="utf-8")
        (vp / "tokens.json").write_text("{}", encoding="utf-8")
        _freeze(proot, "spec-frozen", "env_fix_receipt_unverified: 回执校验失败")
        r = execute_adjudication_choice(proot, "spec-frozen", "env_fix_reenv_reverify",
                                        note="环境仍阻塞", signal_type="env_fix_receipt_unverified")
        assert r["ok"] is True, r.get("error")
        assert _entry(proot, "spec-frozen")["status"] == "ready"
        assert not (vp / "test_scenarios.json").exists()

    def test_global_spec_scoped_choices_rejected(self, tmp_path):
        """env 两选项均 spec 作用域：全局信号（spec=None）被作用域守卫拒。"""
        from core.dashboard.data.admin_actions import execute_adjudication_choice

        proot, _store = _make_store(tmp_path)
        for cid in ("env_fix_confirm_resolved", "env_fix_reenv_reverify"):
            r = execute_adjudication_choice(str(proot), None, cid,
                                            signal_type="env_fix_receipt_unverified")
            assert r["ok"] is False
            assert "不可执行 spec 作用域动作" in r["error"]


# ── 4. code-fix 回归契约守卫三态（marker 缺失/disabled/waived） ──────────


class TestCodeFixRegressionLaneGuard:
    def _orch(self, proot: Path):
        from core.code_fix import CodeFixOrchestrator
        from tests.test_code_fix import _CFG_ON, _FakeRunner, _item, _write_items, _write_verify_yaml

        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=False)  # 契约有效仅缺段
        # 四探针正向证据（merge main 带入 no_test_system 豁免口，口径同
        # test_code_fix.py）：探针命中才可达 lane marker 判读。
        (proot / "requirements.txt").write_text("pytest\n", encoding="utf-8")
        runner = _FakeRunner(proot)
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
        return runner, orch

    def _reg_signal_count(self, proot: Path) -> int:
        store = AdminStore(proot, logger=None)
        return sum(
            1 for r in store.read_all()
            if r.get("signal_type") == "verify_regression_missing"
        )

    def test_marker_missing_keeps_legacy_behavior(self, tmp_path):
        """无 marker：发射 + 阻断（引入前逐字原行为）。"""
        from core.code_fix import read_progress

        proot, _store = _make_store(tmp_path)
        runner, orch = self._orch(proot)
        res = orch.checkpoint()
        assert res == {"triggered": False, "reason": "regression_section_missing"}
        assert runner.fix_calls == []
        prog = read_progress(proot)
        assert prog["phase"] == "blocked"
        assert prog["reason"] == "regression_section_missing"
        assert self._reg_signal_count(proot) == 1

    def test_disabled_skips_emission_keeps_fail_closed(self, tmp_path):
        """disabled：只跳过信号发射，守卫 fail-closed 语义不变（仍阻断）。"""
        from core.code_fix import read_progress

        proot, _store = _make_store(tmp_path)
        (proot / ".fenix" / "regression_lane.json").write_text(
            json.dumps({"mode": "disabled", "reason": "t"}), encoding="utf-8")
        runner, orch = self._orch(proot)
        res = orch.checkpoint()
        assert res == {"triggered": False, "reason": "regression_section_missing"}
        assert runner.fix_calls == []
        prog = read_progress(proot)
        assert prog["phase"] == "blocked"
        assert self._reg_signal_count(proot) == 0, "disabled 不再发 verify_regression_missing"

    def test_corrupt_marker_fails_open_to_legacy(self, tmp_path):
        """损坏 marker fail-open：按未配置走原行为（发射 + 阻断）。"""
        proot, _store = _make_store(tmp_path)
        (proot / ".fenix" / "regression_lane.json").write_text("{bad", encoding="utf-8")
        runner, orch = self._orch(proot)
        res = orch.checkpoint()
        assert res == {"triggered": False, "reason": "regression_section_missing"}
        assert self._reg_signal_count(proot) == 1

    def test_waived_unblocks_and_skips_regression(self, tmp_path):
        """waived：不发射、不阻断批次，批照常派发且收尾回归零调用。"""
        from core.code_fix import read_progress

        proot, _store = _make_store(tmp_path)
        (proot / ".fenix" / "regression_lane.json").write_text(
            json.dumps({"mode": "waived", "reason": "t"}), encoding="utf-8")
        runner, orch = self._orch(proot)
        res = orch.checkpoint()
        assert res == {"triggered": True, "reason": "dispatched"}, res
        assert len(runner.fix_calls) == 1, "批次照常投递"
        assert runner.regression_calls == [], "收尾回归对豁免批 MUST 零调用"
        assert self._reg_signal_count(proot) == 0
        prog = read_progress(proot)
        assert prog["reason"] != "regression_section_missing"


# ── 5. 24h 附载与 5 条上限 ───────────────────────────────────────────────


class TestStaleNudgeAttachment:
    def test_attach_with_choices_and_copy_semantics(self, tmp_path):
        proot, store = _make_store(tmp_path)
        _append_aged(store, ESCALATION, "impl_budget_exhausted", 30, spec="spec-a")
        _append_aged(store, SIGNAL, "verify_regression_missing", 25, spec=None)
        _append_aged(store, ESCALATION, "env_fix_receipt_unverified", 26, spec="spec-b")
        _append_aged(store, ESCALATION, "stuck", 50, spec="spec-c")  # 未注册：只附摘要
        mon = _monitor(store)
        sig = {"signal_type": "blocked_stuck", "spec": "spec-x",
               "evidence": "base-ev", "chain_choices": [{"id": "manual_fixed_reverify"}]}
        out = mon._attach_stale_alert_nudge(sig)
        # 拷贝语义：调用方 dict 未被就地改写、chain_choices 不覆盖
        assert out is not sig
        assert sig["evidence"] == "base-ev"
        assert out["chain_choices"] == sig["chain_choices"]
        ev = out["evidence"]
        assert ev.startswith("base-ev")
        assert "【24h 超龄催办】" in ev
        # 注册信号带各自裁决选项
        assert "env_fix_confirm_resolved" in ev and "env_fix_reenv_reverify" in ev
        assert "disable_regression_lane" in ev and "draft_minimal_regression" in ev
        assert "waive_regression_missing" in ev
        assert "continue_auto_fix（继续自动修复）" in ev
        # 未注册信号只附摘要（无「可选裁决」字样在该行）
        stuck_line = next(ln for ln in ev.splitlines() if "/stuck]" in ln)
        assert "可选裁决" not in stuck_line

    def test_cap_five_and_age_desc_order(self, tmp_path):
        proot, store = _make_store(tmp_path)
        for i in range(6):
            _append_aged(store, ESCALATION, f"stuck{i}", 24 + i, spec=f"s{i}")
        mon = _monitor(store)
        ev = mon._attach_stale_alert_nudge({"signal_type": "blocked_stuck"})["evidence"]
        body = ev.split("【24h 超龄催办】", 1)[1]
        assert "以下 5 条告警" in body, "单次附载至多 5 条"
        # 按龄期降序：最老（stuck5=29h）在前，最年轻（stuck0=24h）被截去
        positions = [body.find(f"stuck{i}]") for i in range(6)]
        assert positions[0] == -1, "第 6 条（最年轻）不附载"
        assert positions[5] < positions[4] < positions[3] < positions[2] < positions[1]

    def test_fresh_or_handled_not_attached(self, tmp_path):
        proot, store = _make_store(tmp_path)
        _append_aged(store, ESCALATION, "stuck", 2)                       # 亚龄期
        _append_aged(store, ESCALATION, "judge_rerun_cap", 48, handled=True)  # 已处理
        mon = _monitor(store)
        sig = {"signal_type": "blocked_stuck", "evidence": "ev"}
        out = mon._attach_stale_alert_nudge(sig)
        assert out["evidence"] == "ev", "无满足龄期条目时 evidence 原样（不附载）"

    def test_created_missing_or_unparseable_skipped(self, tmp_path):
        proot, store = _make_store(tmp_path)
        store.append({"kind": ESCALATION, "signal_type": "stuck",
                      "spec": "s", "severity": "major"})  # created 由 append 补 now（亚龄期）
        mon = _monitor(store)
        out = mon._attach_stale_alert_nudge({"signal_type": "blocked_stuck", "evidence": "e"})
        assert out["evidence"] == "e"

    def test_no_evidence_key_signal(self, tmp_path):
        """signal 无 evidence 键时附载创建该键（拷贝上）。"""
        proot, store = _make_store(tmp_path)
        _append_aged(store, ESCALATION, "stuck", 30)
        mon = _monitor(store)
        out = mon._attach_stale_alert_nudge({"signal_type": "blocked_stuck"})
        assert "【24h 超龄催办】" in out["evidence"]

    def test_nudge_failure_fail_open(self, tmp_path, monkeypatch):
        """store 读取异常 fail-open 原样派发，不阻断唤起。"""
        proot, store = _make_store(tmp_path)
        _append_aged(store, ESCALATION, "stuck", 30)
        mon = _monitor(store)
        monkeypatch.setattr(store, "read_all",
                            lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        sig = {"signal_type": "blocked_stuck", "evidence": "e"}
        out = mon._attach_stale_alert_nudge(sig)
        assert out is sig or out == sig


# ── 6. 72h severity 升档 ─────────────────────────────────────────────────


class TestStaleSeverityBump:
    def test_bump_major_once_with_marker(self, tmp_path):
        proot, store = _make_store(tmp_path)
        esc = _append_aged(store, ESCALATION, "verify_fail_escalation", 73, severity="major")
        sig_rec = _append_aged(store, SIGNAL, "verify_regression_missing", 80, severity="major")
        mon = _monitor(store)
        n = mon._bump_stale_severity()
        assert n == 2
        recs = {r["id"]: r for r in store.read_all()}
        assert recs[esc["id"]]["severity"] == "critical"
        assert recs[esc["id"]]["stale_severity_bumped_at"]
        assert recs[sig_rec["id"]]["severity"] == "critical"
        # 第二次巡检：marker 防重复，恰一次
        assert mon._bump_stale_severity() == 0
        recs2 = {r["id"]: r for r in store.read_all()}
        assert recs2[esc["id"]]["stale_severity_bumped_at"] == (
            recs[esc["id"]]["stale_severity_bumped_at"]
        )

    def test_critical_and_low_tiers_untouched(self, tmp_path):
        proot, store = _make_store(tmp_path)
        crit = _append_aged(store, ESCALATION, "impl_budget_exhausted", 90, severity="critical")
        warn = _append_aged(store, ESCALATION, "token_budget", 90, severity="warning")
        minor = _append_aged(store, SIGNAL, "build_artifact_paths_missing", 90, severity="minor")
        info = _append_aged(store, ESCALATION, "stuck", 90, severity="info")
        under = _append_aged(store, ESCALATION, "verify_fail_escalation", 71.9, severity="major")
        mon = _monitor(store)
        assert mon._bump_stale_severity() == 0
        recs = {r["id"]: r for r in store.read_all()}
        for rec in (crit, warn, minor, info, under):
            got = recs[rec["id"]]
            assert got["severity"] == rec["severity"], f"{rec['id']} severity 不动"
            assert not got.get("stale_severity_bumped_at"), "不写升档 marker"
        assert recs[crit["id"]]["severity"] == "critical", "critical 保持不变"

    def test_handled_excluded(self, tmp_path):
        proot, store = _make_store(tmp_path)
        _append_aged(store, ESCALATION, "verify_fail_escalation", 80,
                     severity="major", handled=True)
        mon = _monitor(store)
        assert mon._bump_stale_severity() == 0


# ── 7. 口径单源与档位不回归 ──────────────────────────────────────────────


class TestAgingHelperSingleSource:
    def test_default_kind_escalation_unchanged(self):
        """缺省 kind 只收 ESCALATION（自省摘要渲染口径不变）。"""
        from core.self_review import (
            UNHANDLED_ESCALATION_AGING_HOURS,
            _unhandled_escalation_aging,
        )

        assert UNHANDLED_ESCALATION_AGING_HOURS == 24
        now = datetime.now(timezone.utc)
        records = [
            {"kind": ESCALATION, "handled": False,
             "created": (now - timedelta(hours=30)).isoformat()},
            {"kind": SIGNAL, "handled": False,
             "created": (now - timedelta(hours=30)).isoformat()},
            {"kind": ESCALATION, "handled": False,
             "created": (now - timedelta(hours=2)).isoformat()},
        ]
        aged = _unhandled_escalation_aging(records, now)
        assert len(aged) == 1, "缺省口径只收 ESCALATION（SIGNAL 类由 monitor 补扫）"
        assert aged[0][1]["kind"] == ESCALATION
        sig_aged = _unhandled_escalation_aging(records, now, kind=SIGNAL)
        assert len(sig_aged) == 1 and sig_aged[0][1]["kind"] == SIGNAL

    def test_new_choices_all_state_advance(self):
        """admin_auto_exec 档位不回归：五项新选项全 state-advance（判据②
        仅 reversible-experiment 自动执行——新选项天然不进自动执行）。"""
        for sig in ("env_fix_receipt_unverified", "verify_regression_missing"):
            for c in choices_for(sig):
                assert choice_risk_tier(c) == "state-advance"

    def test_auto_exec_projection_not_reversible(self, tmp_path):
        proot, store = _make_store(tmp_path)
        rec = store.append({
            "kind": ESCALATION, "signal_type": "verify_regression_missing",
            "spec": None, "severity": "major",
            "recommended_action": "建议执行 draft_minimal_regression 补最小测试体系",
            "choices": list(choices_for("verify_regression_missing")),
        })
        from core.admin_auto_exec import auto_exec_projection

        proj = auto_exec_projection(dict(rec), grace_minutes=30)
        assert proj["recommended_choice"] == "draft_minimal_regression"
        assert proj["risk_tier"] == "state-advance", (
            "state-advance 档不进 reversible-experiment 自动执行面"
        )
