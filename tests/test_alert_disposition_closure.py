"""evo-alert-disposition-closure-linkage 单测（tasks.md 3.1 七场景）。

覆盖：
① disposition-aging 子集人工清账与非子集只读反例（R1）；
② admin 处置 resolved/partially-resolved 收尾后同 run 组 pending+终态记录
   联动闭合且 close_cause 留痕；调用点在 append_admin_final 之后（R2）；
③ stray_wip 候选收集扩至 disposition 后的关联收口注记（含覆盖提交 SHA），
   及关联不上的条目保留（R3，进程内真实 git 仓库夹具）；
④ 既有滞留对账：resolved 组内 pending 被关闭、failed/escalated 组保留、
   重复执行零写回（R7）；
⑤ aging 终态预检：主体终态跳过并只关 aging 派生的 DISPOSITION 痕迹、源
   告警不动，spec 缺失时维持原行为（R4）；
⑥ archive_spec 联动闭合 escalation/signal 且注记/handled_by 非「已软删除」
   语义（R5）；
⑦ mark_handled 放宽后既有 ESCALATION 调用方行为不变（R1 回归面）。
"""
import inspect
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.admin_auto_exec import AGING_ACTOR, AdminAutoExecEngine  # noqa: E402
from core.admin_store import (  # noqa: E402
    AUTO_RESOLVE_BY,
    CLAIM_RESOLVE_BY,
    CLOSED_BY_DISPOSITION,
    CLOSED_BY_SIBLING_RECONCILE,
    CLOSED_BY_TERMINAL_SPEC,
    DISPOSITION,
    ESCALATION,
    SIGNAL,
    SPEC_ARCHIVED_BY,
    SPEC_SOFT_DELETED_BY,
    AdminStore,
)
from tests.helpers import FakeLogger  # noqa: E402

# /tmp 可能被外部清扫进程周期性清空（test_stray_wip_claim_reconcile 同款
# 规避）：统一用仓库内 .history/tmp（gitignored）。
from tests.test_stray_wip_claim_reconcile import (  # noqa: E402
    _commit,
    _dirty,
    _make_repo,
    _make_sweeper,
)

SIGNAL_TYPE_STRAY = "maintree_stray_wip_stale"


def _iso(minutes_ago: float = 0.0) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    ).isoformat()


def _seed(root, **kw) -> dict:
    entry = {
        "kind": DISPOSITION,
        "signal_type": "blocked_stuck",
        "severity": "major",
        "description": "测试处置记录",
        "result": "pending",
    }
    entry.update(kw)
    rec = AdminStore(root).append(entry)
    assert rec is not None, "夹具记录落盘失败"
    return rec


def _aging_trace(root, alert_id, **kw) -> dict:
    """aging 升级痕迹（_maybe_aging_escalate 写点同形态）。"""
    return _seed(
        root,
        kind=DISPOSITION,
        actor=AGING_ACTOR,
        action_taken="aging-escalated:warning",
        result="aging",
        alert_id=alert_id,
        signal_type="judge_rerun_cap",
        description="告警老化升级（warning）",
        **kw,
    )


def _records(root) -> list:
    return AdminStore(root).read_all()


def _by_id(root, alert_id) -> dict:
    for rec in _records(root):
        if rec.get("id") == alert_id:
            return rec
    raise AssertionError(f"record {alert_id} not found")


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.root = Path(self.tmpdir)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)


# ── ① disposition-aging 子集人工清账与非子集只读反例（R1）──────────────


class TestAgingSubsetMarkHandled(_Base):
    def test_aging_subset_closable_and_non_subset_readonly(self):
        aging = _aging_trace(self.root, alert_id="src-1")
        admin_pending = _seed(self.root, admin_run_id="run-1")
        # 终态 disposition（人工处置留痕本体）：非子集，维持只读
        admin_final = _seed(
            self.root, result="resolved", admin_run_id="run-1",
            action_taken="reset_verification",
        )
        # 前缀不完整形态（缺冒号）不构成子集
        near_prefix = _seed(
            self.root, actor=AGING_ACTOR, action_taken="aging-escalated",
            result="aging", alert_id="src-2",
        )
        esc = _seed(self.root, kind=ESCALATION, result=None)
        store = AdminStore(self.root)

        self.assertTrue(store.mark_handled(aging["id"]))
        self.assertTrue(_by_id(self.root, aging["id"])["handled"])

        for rid in (admin_pending["id"], admin_final["id"], near_prefix["id"]):
            self.assertFalse(store.mark_handled(rid), rid)
            self.assertFalse(_by_id(self.root, rid)["handled"], rid)

        # ⑦ 回归面：ESCALATION 闭环锚点语义不变
        self.assertTrue(store.mark_handled(esc["id"]))
        self.assertTrue(_by_id(self.root, esc["id"])["handled"])
        # 已处理幂等（含 aging 子集）：第二拍返回 False 零写回
        self.assertFalse(store.mark_handled(aging["id"]))


# ── ② 处置收尾联动闭合 + 调用点次序（R2）──────────────────────────────


class TestRunClosureLinkage(_Base):
    def test_close_dispositions_for_run_closes_pending_and_terminal(self):
        pending = _seed(self.root, admin_run_id="run-9")
        final = _seed(
            self.root, result="resolved", admin_run_id="run-9",
            action_taken="reset_verification",
        )
        aging = _aging_trace(self.root, alert_id="src-x")  # 无 admin_run_id
        other_run = _seed(self.root, admin_run_id="run-8")

        closed = AdminStore(self.root).close_dispositions_for_run("run-9", "注记")

        self.assertEqual(closed, 2)
        for rid in (pending["id"], final["id"]):
            rec = _by_id(self.root, rid)
            self.assertTrue(rec["handled"], rid)
            self.assertEqual(rec["handled_by"], AUTO_RESOLVE_BY)
            self.assertEqual(rec["close_cause"], CLOSED_BY_DISPOSITION)
            self.assertEqual(rec["resolve_note"], "注记")
            self.assertTrue(rec["handled_at"])
        # aging 痕迹（无 admin_run_id）与别 run 记录不纳入
        self.assertFalse(_by_id(self.root, aging["id"])["handled"])
        self.assertFalse(_by_id(self.root, other_run["id"])["handled"])

    def test_empty_run_id_returns_zero(self):
        _seed(self.root, admin_run_id="run-9")
        self.assertEqual(
            AdminStore(self.root).close_dispositions_for_run("", "n"), 0
        )

    def test_invoke_administrator_calls_close_after_final_append(self):
        """② 调用点契约：闭合块位于 append_admin_final 之后（终态记录先落盘，
        闭合才能把同组终态记录一并纳入）。"""
        from core.admin_monitor import AdminMonitor

        src = inspect.getsource(AdminMonitor._invoke_administrator)
        i_final = src.index("self.store.append_admin_final(")
        i_close = src.index("self.store.close_dispositions_for_run(")
        self.assertLess(i_final, i_close)
        # 收尾门与 R2 结果集一致：仅 resolved/partially-resolved 触发
        gate = src.index("if disp.result in (\"resolved\", \"partially-resolved\"):")
        self.assertGreater(gate, i_final)

    def test_run_once_hooks_sibling_reconcile(self):
        from core.admin_monitor import AdminMonitor

        self.assertIn(
            "self.store.close_dispositions_with_resolved_siblings()",
            inspect.getsource(AdminMonitor.run_once),
        )


# ── ③ stray_wip 候选扩 disposition：关联收口注记与保留反例（R3）────────


def _craft_stray_record(repo, *, kind, evidence, files=None, **kw) -> dict:
    entry = {
        "kind": kind,
        "signal_type": SIGNAL_TYPE_STRAY,
        "severity": "major",
        "spec": None,
        "created": _iso(minutes_ago=60),
        "description": "测试条目",
        "evidence": evidence,
        "source": "maintree-stray-wip-sweep",
    }
    if files is not None:
        entry["fingerprint_files"] = list(files)
    entry.update(kw)
    rec = AdminStore(repo).append(entry)
    assert rec is not None
    return rec


class TestStrayWipDispositionFollow(unittest.TestCase):
    FP_TOKEN = "指纹=0123abcd"
    EVIDENCE = f"项目名=proj; first_seen=x; {FP_TOKEN}; 归因证据: 测试"

    def setUp(self):
        self.repo = _make_repo()

    def tearDown(self):
        import shutil

        shutil.rmtree(self.repo.parent, ignore_errors=True)

    def _seed_family(self, token=EVIDENCE):
        sig = _craft_stray_record(
            self.repo, kind=SIGNAL, evidence=token, files=["f1.tsx", "f2.tsx"],
        )
        esc = _craft_stray_record(
            self.repo, kind=ESCALATION, evidence=token,
        )
        linked = _seed(
            self.repo, kind=DISPOSITION, signal_type=SIGNAL_TYPE_STRAY,
            actor=AGING_ACTOR, action_taken="aging-escalated:warning",
            result="aging", alert_id=esc["id"],
            description="告警老化升级（warning）",
        )
        unlinked = _seed(
            self.repo, kind=DISPOSITION, signal_type=SIGNAL_TYPE_STRAY,
            actor=AGING_ACTOR, action_taken="aging-escalated:warning",
            result="aging", alert_id="esc-missing",
            description="告警老化升级（warning）",
        )
        return sig, esc, linked, unlinked

    def test_aging_trace_follows_claim_hit(self):
        sig, esc, linked, unlinked = self._seed_family()
        _dirty(self.repo, ["f1.tsx", "f2.tsx"])
        sha = _commit(self.repo, ["f1.tsx", "f2.tsx"], "human claim wave")

        result = _make_sweeper(self.repo).sweep()

        self.assertEqual(result["status"], "clean")
        # 源 signal 核销（既有面）
        sig2 = _by_id(self.repo, sig["id"])
        self.assertTrue(sig2["handled"])
        self.assertEqual(sig2["handled_by"], CLAIM_RESOLVE_BY)
        # aging 痕随指纹收编收口：注记含覆盖提交 SHA 与人工追认位
        linked2 = _by_id(self.repo, linked["id"])
        self.assertTrue(linked2["handled"])
        self.assertEqual(linked2["handled_by"], CLAIM_RESOLVE_BY)
        self.assertIn(sha, linked2["resolve_note"])
        self.assertIn("待人工追认", linked2["resolve_note"])
        # 关联不上（alert_id 无对应 escalation）逐位保留
        self.assertFalse(_by_id(self.repo, unlinked["id"])["handled"])

    def test_unhit_signal_keeps_disposition(self):
        """源 signal 未命中（集合内仍脏）→ aging 痕逐位保留。"""
        _sig, _esc, linked, _unlinked = self._seed_family()
        _dirty(self.repo, ["f1.tsx", "f2.tsx"])

        result = _make_sweeper(self.repo).sweep()

        self.assertEqual(result["status"], "alerted")
        self.assertFalse(_by_id(self.repo, linked["id"])["handled"])

    def test_auto_resolve_claim_kind_gate_keeps_escalation(self):
        """⑦ 回归面：auto_resolve_claim 批内 escalation 条目仍被 kind 门排除
        （escalation 收口走 demote 面，不随批 handled）。"""
        esc = _craft_stray_record(
            self.repo, kind=ESCALATION, evidence=self.EVIDENCE,
        )
        store = AdminStore(self.repo)
        n = store.auto_resolve_claim(
            SIGNAL_TYPE_STRAY,
            [{"id": esc["id"], "resolve_note": "误入批"}],
        )
        self.assertEqual(n, 0)
        self.assertFalse(_by_id(self.repo, esc["id"])["handled"])


# ── ④ 既有滞留幂等对账（R7）───────────────────────────────────────────


class TestSiblingReconcile(_Base):
    def _seed_group(self):
        pending = _seed(self.root, admin_run_id="run-9")
        final = _seed(
            self.root, result="resolved", admin_run_id="run-9",
            action_taken="reset_verification",
        )
        failed = _seed(
            self.root, result="failed", admin_run_id="run-9",
            action_taken="retry",
        )
        handled = _seed(
            self.root, result="resolved", admin_run_id="run-9",
            action_taken="reset_verification", handled=True,
            handled_by="human", handled_at=_iso(),
        )
        return pending, final, failed, handled

    def test_resolved_group_closed_failed_only_and_inflight_kept(self):
        pending, final, failed, handled = self._seed_group()
        # failed/escalated-only 组：整组保留（人工仍需知情）
        f_pending = _seed(self.root, admin_run_id="run-f")
        f_final = _seed(
            self.root, result="failed", admin_run_id="run-f",
            action_taken="retry",
        )
        # 在飞组（无终态兄弟）：保留
        i_pending = _seed(self.root, admin_run_id="run-i")
        # 无 admin_run_id 的 aging 痕：不参与对账
        aging = _aging_trace(self.root, alert_id="src-x")

        closed = AdminStore(self.root).close_dispositions_with_resolved_siblings()

        self.assertEqual(closed, 3)  # pending + resolved final + 组内 failed
        for rid in (pending["id"], final["id"], failed["id"]):
            rec = _by_id(self.root, rid)
            self.assertTrue(rec["handled"], rid)
            self.assertEqual(rec["close_cause"], CLOSED_BY_SIBLING_RECONCILE)
            self.assertEqual(rec["handled_by"], AUTO_RESOLVE_BY)
            self.assertIn("滞留对账", rec["resolve_note"])
        for rid in (f_pending["id"], f_final["id"], i_pending["id"], aging["id"]):
            self.assertFalse(_by_id(self.root, rid)["handled"], rid)
        # 已 handled 条目逐位不动（人工历史不可覆盖）
        h = _by_id(self.root, handled["id"])
        self.assertEqual(h["handled_by"], "human")
        self.assertNotIn("close_cause", h)

    def test_repeated_run_zero_writeback(self):
        self._seed_group()
        store = AdminStore(self.root)
        alerts_path = self.root / ".fenix" / "admin_alerts.json"
        self.assertGreater(store.close_dispositions_with_resolved_siblings(), 0)
        mtime_before = alerts_path.stat().st_mtime_ns

        self.assertEqual(
            store.close_dispositions_with_resolved_siblings(), 0
        )
        self.assertEqual(alerts_path.stat().st_mtime_ns, mtime_before)


# ── ⑤ aging 终态预检（R4）────────────────────────────────────────────


def _write_state(proot: Path, specs: dict) -> None:
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    lines = ["# Fenix Project State", "", "## Specs", ""]
    for name, fields in specs.items():
        lines.append(f"### {name}")
        for k, v in fields.items():
            lines.append(f"- {k}: {v}")
        lines.append("")
    (proot / ".fenix" / "STATE.md").write_text("\n".join(lines), encoding="utf-8")


def _make_engine(proot, store):
    cfg = {"auto_exec": {}}
    return AdminAutoExecEngine(cfg, proot, FakeLogger(), store=store)


def _human_only_alert(store, spec, minutes_ago=130.0) -> str:
    from core.dashboard.data.adjudication_choices import choices_for

    rec = {
        "kind": ESCALATION,
        "signal_type": "judge_rerun_cap",
        "spec": spec,
        "severity": "major",
        "description": "judge 重跑达上限（原状态 testing）",
        "created": _iso(minutes_ago),
        "choices": [dict(c) for c in choices_for("judge_rerun_cap")],
        "arbiter_upgrade": {
            "summary": "arbiter 调查完成",
            "recommended_action": "推荐 force_advance",
            "run_id": "run-arb-1",
            "upgraded_at": _iso(31.0),
        },
    }
    return store.append(rec)["id"]


def _aging_records(store):
    return [
        r for r in store.read_all()
        if r.get("kind") == DISPOSITION and r.get("actor") == AGING_ACTOR
    ]


class TestAgingTerminalPrecheck(_Base):
    def test_terminal_spec_skips_and_closes_traces(self):
        _write_state(self.root, {"spec-term": {"status": "done"}})
        store = AdminStore(self.root, FakeLogger())
        alert_id = _human_only_alert(store, "spec-term")
        trace = _aging_trace(self.root, alert_id=alert_id)

        engine = _make_engine(self.root, store)
        engine.scan_once()

        # 跳过升级：不新增 aging 记录
        aging = _aging_records(store)
        self.assertEqual(len(aging), 1)
        # 既有痕迹被静默闭合（close_cause 留痕）
        t = _by_id(self.root, trace["id"])
        self.assertTrue(t["handled"])
        self.assertEqual(t["close_cause"], CLOSED_BY_TERMINAL_SPEC)
        self.assertEqual(t["handled_by"], AUTO_RESOLVE_BY)
        # 源 escalation/signal 不动：告警保持未处理
        self.assertFalse(_by_id(self.root, alert_id)["handled"])
        # 幂等：重复轮零写回
        self.assertEqual(
            store.close_aging_disposition_traces(alert_id, "n"), 0
        )

    def test_spec_missing_keeps_existing_behavior(self):
        _write_state(self.root, {"spec-other": {"status": "implementing"}})
        store = AdminStore(self.root, FakeLogger())
        alert_id = _human_only_alert(store, "spec-ghost")  # 不在状态表

        engine = _make_engine(self.root, store)
        engine.scan_once()

        # 无法确认终态 → 维持既有升级行为：写 aging 痕、告警保持未处理
        aging = _aging_records(store)
        self.assertEqual(len(aging), 1)
        self.assertEqual(aging[0]["alert_id"], alert_id)
        self.assertEqual(aging[0]["action_taken"], "aging-escalated:warning")
        self.assertFalse(_by_id(self.root, alert_id)["handled"])


# ── ⑥ archive 通道联动（R5）──────────────────────────────────────────


def _make_project(root: Path, specs: dict) -> Path:
    (root / "spec" / "changes").mkdir(parents=True, exist_ok=True)
    (root / ".fenix").mkdir(parents=True, exist_ok=True)
    lines = ["# Fenix Project State", "", "## Specs", ""]
    for name, entry in specs.items():
        (root / "spec" / "changes" / name).mkdir(exist_ok=True)
        (root / "spec" / "changes" / name / "tasks.md").write_text(
            "# T", encoding="utf-8")
        lines.append(f"### {name}")
        lines.append(f"- status: {entry['status']}")
        lines.append("- updated: 2026-01-01T00:00:00+00:00")
        lines.append("")
    (root / ".fenix" / "STATE.md").write_text("\n".join(lines), encoding="utf-8")
    return root


class TestArchiveChannelLinkage(_Base):
    def test_archive_spec_closes_alerts_with_archive_semantics(self):
        from core.dashboard.data.spec_archive import archive_spec

        _make_project(self.root, {"spec-done": {"status": "done"}})
        esc = _seed(self.root, kind=ESCALATION, spec="spec-done", result=None)
        sig = _seed(
            self.root, kind=SIGNAL, spec="spec-done",
            signal_type="blocked_stuck",
        )
        other = _seed(self.root, kind=ESCALATION, spec="spec-keeper", result=None)

        result = archive_spec(self.root, "spec-done")

        self.assertTrue(result["ok"])
        self.assertEqual(result.get("alerts_closed"), 2)
        self.assertNotIn("alert_link_error", result)
        for rid in (esc["id"], sig["id"]):
            rec = _by_id(self.root, rid)
            self.assertTrue(rec["handled"], rid)
            self.assertEqual(rec["handled_by"], SPEC_ARCHIVED_BY)
            self.assertIn("已归档", rec["resolve_note"])
            self.assertIn("spec/archive/", rec["resolve_note"])
            # R5 红线：归档通道 MUST NOT 复用「已软删除」文案
            self.assertNotIn("已软删除", rec["resolve_note"])
            self.assertNotEqual(rec["handled_by"], SPEC_SOFT_DELETED_BY)
        self.assertFalse(_by_id(self.root, other["id"])["handled"])

    def test_softdelete_channel_semantics_unchanged(self):
        """回归面：软删除通道缺省署名/注记不变（handled_by 参数缺省值）。"""
        store = AdminStore(self.root)
        esc = _seed(self.root, kind=ESCALATION, spec="spec-a", result=None)
        closed = store.close_alerts_for_deleted_spec("spec-a", "已软删除注记")
        self.assertEqual(closed, 1)
        rec = _by_id(self.root, esc["id"])
        self.assertEqual(rec["handled_by"], SPEC_SOFT_DELETED_BY)
        self.assertIn("已软删除", rec["resolve_note"])

    def test_fenix_archive_cli_links_alerts(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
        try:
            import importlib

            fenix_archive = importlib.import_module("fenix_archive")
        finally:
            sys.path.pop(0)
        _make_project(self.root, {"spec-cli": {"status": "pushed"}})
        esc = _seed(self.root, kind=ESCALATION, spec="spec-cli", result=None)

        result = fenix_archive.archive_change(self.root, "spec-cli")

        self.assertEqual(result["from"], str(self.root / "spec" / "changes" / "spec-cli"))
        self.assertEqual(result.get("alerts_closed"), 1)
        rec = _by_id(self.root, esc["id"])
        self.assertTrue(rec["handled"])
        self.assertEqual(rec["handled_by"], SPEC_ARCHIVED_BY)
        note = rec["resolve_note"]
        self.assertIn("已归档", note)
        self.assertIn("spec/archive/", note)
        self.assertNotIn("已软删除", note)


# ── ⑦ mark_handled 放宽后既有调用方回归面 ─────────────────────────────


class TestEscalationCallersUnchanged(_Base):
    def test_escalation_still_closable_and_idempotent(self):
        store = AdminStore(self.root)
        esc = _seed(self.root, kind=ESCALATION, result=None,
                    signal_type="self_review_findings")
        self.assertTrue(store.mark_handled(esc["id"]))
        self.assertTrue(_by_id(self.root, esc["id"])["handled"])
        self.assertFalse(store.mark_handled(esc["id"]))
        # aging 判定谓词对 escalation 恒 False（放宽面不越 kind）
        from core.admin_store import is_aging_disposition

        self.assertFalse(is_aging_disposition(_by_id(self.root, esc["id"])))


if __name__ == "__main__":
    unittest.main()
