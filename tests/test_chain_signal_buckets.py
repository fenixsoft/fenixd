"""add-chain-signal-buckets 全链路测试。

覆盖 tasks.md 2.2（读侧注册表回退六场景）与 3.1（auto-exec 隔离边界）：
- ① 无 choices 存量记录经 alerts_overview 未处理视图带注册表选项，
  /api/alerts 聚合形状（projects/total_unhandled/alerts/resolved）不变形；
- ② 无 choices 存量链终点件经 chain_overview 进 queue 且 choices 非空，
  auto_exec 投影不受注入影响（推荐仍 None）；
- ③ 显式 [] 两视图均不注入，alert-resolve 保持「无合法 choice 集」400；
- ④ 快照与注册表不一致时以快照为准不覆盖；
- ⑤ 注入不落盘（调用前后 admin_alerts.json 原文逐字节一致）；
- ⑥ alert-resolve 对无 choices 存量 verify_repeat_failure 记录提交
  manual_fixed_reverify 不再 400（临时项目隔离，不触真实主树）；
- 3.1 无 choices 快照存量件带 arbiter_upgrade 正向推荐 reversible 选项
  文本，scan_once 不产生自动执行（判据①候选集取记录 choices[] 快照为
  空，宁跳过勿误执行；引擎读路径 AdminStore.read_all 直连不经视图）。
"""
import http.client
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.admin_store import AdminStore, DISPOSITION, ESCALATION  # noqa: E402
from core.dashboard.data.adjudication_choices import choices_for  # noqa: E402
from tests.helpers import FakeLogger  # noqa: E402

VRF = "verify_repeat_failure"
SDR = "scenario_defect_reroute_exhausted"
CHAIN_SIG = "spec-frozen::" + VRF


def _write_state(proot: Path, specs: dict) -> None:
    lines = ["# Fenix Project State", "", "## Specs", ""]
    for name, fields in specs.items():
        lines.append(f"### {name}")
        for k, v in fields.items():
            lines.append(f"- {k}: {v}")
        lines.append("")
    (proot / ".fenix" / "STATE.md").write_text("\n".join(lines), encoding="utf-8")


_STATE_FIELDS = lambda status, error="null": {
    "status": status,
    "priority": 2,
    "created": "2026-01-01T00:00:00+00:00",
    "updated": "2026-01-02T00:00:00+00:00",
    "error": error,
    "depends_on": "null",
}


def _make_proot(tmp_path: Path) -> Path:
    proot = tmp_path / "proj-csb"
    (proot / ".fenix").mkdir(parents=True)
    _write_state(proot, {
        "spec-frozen": _STATE_FIELDS("blocked", "placeholder"),
        "spec-second": _STATE_FIELDS("blocked", "placeholder"),
        "spec-normal": _STATE_FIELDS("implementing"),
    })
    return proot


def _freeze(proot: Path, spec: str, error: str, **extra):
    """模拟 freeze_for_human 冻结形态（blocked + frozen 标记 + 站点 error 文案）。"""
    from core.state_machine import StateMachine, project_state_logger

    sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))
    updates = {"frozen": True, "status": "blocked", "error": error}
    updates.update(extra)
    sm.update_spec(spec, updates)


def _entry(proot: Path, spec: str) -> dict:
    from core.dashboard.data import parse_state

    return parse_state(proot)[spec]


def _seed_verify_progress(proot: Path, spec: str) -> None:
    """reset_verification 执行器依赖的场景/进度运行时文件（成功路径夹具）。"""
    vp = proot / ".fenix" / "verify-progress" / spec
    vp.mkdir(parents=True, exist_ok=True)
    for name in ("test_scenarios.json", "_scenarios_full.json", "tokens.json"):
        (vp / name).write_text("{}", encoding="utf-8")


def _legacy_alert(store: AdminStore, *, signal_type: str, spec: str,
                  chain_sig: str | None = None, choices=None,
                  severity: str = "critical") -> dict:
    """链终点存量滞留件（无 choices 快照键——读侧回退的靶形态）。"""
    entry = {
        "kind": ESCALATION,
        "signal_type": signal_type,
        "spec": spec,
        "severity": severity,
        "description": f"{signal_type} 升级人工裁决（存量件，先于注册落库）",
        "evidence": "chain=stub; rounds=3",
        "recommended_action": "人工裁决",
    }
    if choices is not None:
        entry["choices"] = choices
    if chain_sig:
        entry["chain"] = {"signature": chain_sig, "chain_id": "chain-1"}
    return store.append(entry)


class _CsbTestServer:
    """真实 DashboardHTTPServer + JSON GET/POST 助手（对齐
    test_adjudication_choices._AdjTestServer，临时项目注册隔离）。"""

    def __init__(self, proot: Path, tmp_path: Path, name: str = "proj-csb"):
        from core.dashboard.registry import Registry
        from core.dashboard.server import DashboardHTTPServer, find_free_port

        cfg = tmp_path / "dashboard-csb.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787,
                  "projects": [{"name": name, "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        static_dir = Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static"
        self.port = find_free_port(30000)
        self.httpd = DashboardHTTPServer(("127.0.0.1", self.port), reg, static_dir)
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()

    def _request(self, method: str, path: str, payload: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        try:
            conn.request(method, path, body=body,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def get_json(self, path: str):
        return self._request("GET", path)

    def post_json(self, path: str, payload: dict):
        return self._request("POST", path, payload)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def csb_srv(tmp_path):
    proot = _make_proot(tmp_path)
    srv = _CsbTestServer(proot, tmp_path)
    try:
        yield proot, srv
    finally:
        srv.stop()


# ── 2.2：读侧注册表回退六场景 ───────────────────────────────────────────


class TestReadSideRegistryFallback:
    """渲染读侧双通道补全（spec「渲染读侧注册表回退（双通道补全）」）。"""

    def test_1_alerts_overview_injects_for_legacy_records(self, tmp_path):
        """① 无 choices 存量记录经未处理视图带注册表选项。"""
        from core.dashboard.data import alerts_overview

        proot = _make_proot(tmp_path)
        store = AdminStore(proot, FakeLogger())
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen")
        view = alerts_overview(proot)
        assert view["summary"]["unhandled_count"] == 1
        item = view["unhandled"][0]
        assert [c["id"] for c in item["choices"]] == [
            c["id"] for c in choices_for(VRF)
        ]
        # 注入的是注册表副本：选项含完整 label/desc/action 声明
        assert item["choices"][0]["label"] == choices_for(VRF)[0]["label"]

    def test_1b_api_alerts_aggregate_shape_unchanged(self, csb_srv):
        """① 后半：/api/alerts 聚合其余形状不变形（projects/total_unhandled/
        resolved 既有字段不变，alerts 条目带注册表选项）。"""
        proot, srv = csb_srv
        store = AdminStore(proot, FakeLogger())
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen")
        status, data = srv.get_json("/api/alerts")
        assert status == 200
        assert set(data) == {"total_unhandled", "projects", "alerts", "resolved"}
        assert data["total_unhandled"] == 1
        assert data["resolved"] == []
        assert data["projects"][0]["name"] == "proj-csb"
        assert data["projects"][0]["unhandled_count"] == 1
        item = data["alerts"][0]
        assert item["project"] == "proj-csb"
        assert [c["id"] for c in item["choices"]] == [
            c["id"] for c in choices_for(VRF)
        ]

    def test_2_chain_overview_queue_includes_legacy_endpoint(self, tmp_path):
        """② 无 choices 存量链终点件经 chain_overview 进 queue 且 choices
        非空；auto_exec 投影不受注入影响（推荐仍 None——观测与策略一致）。"""
        from core.dashboard.data import chain_overview

        proot = _make_proot(tmp_path)
        store = AdminStore(proot, FakeLogger())
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen",
                      chain_sig=CHAIN_SIG)
        view = chain_overview(proot)
        assert view["summary"]["queue"] == 1
        queued = view["queue"][0]
        assert [c["id"] for c in queued["choices"]] == [
            c["id"] for c in choices_for(VRF)
        ]
        # 同对象子集：escalations 全量视图同带注入
        assert view["escalations"][0]["choices"] == queued["choices"]
        # 注入发生在 auto_exec 投影之后：投影读无快照原记录，推荐恒 None
        proj = queued.get("auto_exec") or {}
        assert proj.get("recommended_choice") is None

    def test_3_explicit_empty_list_never_injected(self, csb_srv):
        """③ 显式 [] 两视图均不注入；alert-resolve 保持「无合法 choice 集」
        400（显式空快照=本意不可裁决，后注册不追溯放行）。"""
        proot, srv = csb_srv
        store = AdminStore(proot, FakeLogger())
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen", choices=[])
        _legacy_alert(store, signal_type=SDR, spec="spec-second", choices=[])

        from core.dashboard.data import alerts_overview, chain_overview

        view = alerts_overview(proot)
        assert all(rec.get("choices") == [] for rec in view["unhandled"])
        cview = chain_overview(proot)
        assert all(
            rec.get("choices") == []
            for rec in cview["escalations"] + cview["queue"]
        )
        # alert-resolve：显式空快照不回退注册表 → 「无合法 choice 集」400
        esc_id = [r["id"] for r in store.read_all() if r.get("signal_type") == VRF][0]
        status, data = srv.post_json("/api/alert-resolve", {
            "project": "proj-csb", "alert_id": esc_id,
            "choice_id": "manual_fixed_reverify", "note": "",
        })
        assert status == 400
        assert "无合法" in data["error"]
        alert = [r for r in store.read_all() if r["id"] == esc_id][0]
        assert not alert.get("handled")  # 告警保持未处理

    def test_4_snapshot_wins_over_registry(self, tmp_path):
        """④ 快照与注册表不一致时以快照为准，不注入不覆盖（design D5：
        发射时刻裁决空间不漂移）。"""
        from core.dashboard.data import alerts_overview, chain_overview

        proot = _make_proot(tmp_path)
        store = AdminStore(proot, FakeLogger())
        stale_snapshot = [{"id": "manual_fixed_reverify", "label": "旧版标签",
                           "desc": "发射时刻旧文案", "action": "reset_verification",
                           "spec_scoped": True, "risk_tier": "reversible-experiment"}]
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen",
                      choices=list(stale_snapshot))
        view = alerts_overview(proot)
        assert view["unhandled"][0]["choices"] == stale_snapshot
        # chain_overview 同口径
        _legacy_alert(store, signal_type=SDR, spec="spec-second",
                      chain_sig="spec-second::" + SDR, choices=list(stale_snapshot))
        cview = chain_overview(proot)
        sdr_row = [r for r in cview["escalations"]
                   if r.get("signal_type") == SDR][0]
        assert sdr_row["choices"] == stale_snapshot

    def test_5_injection_never_persists_storage(self, tmp_path):
        """⑤ 注入不落盘：两视图调用前后 admin_alerts.json 逐字节一致。"""
        from core.dashboard.data import alerts_overview, chain_overview

        proot = _make_proot(tmp_path)
        store = AdminStore(proot, FakeLogger())
        _legacy_alert(store, signal_type=VRF, spec="spec-frozen",
                      chain_sig=CHAIN_SIG)
        path = proot / ".fenix" / "admin_alerts.json"
        before = path.read_bytes()
        assert before, "存储文件应已落盘"
        alerts_overview(proot)
        chain_overview(proot)
        # 再读一次视图（读侧注入不因二次调用累积/写穿）
        alerts_overview(proot)
        assert path.read_bytes() == before
        # 存储记录本体无 choices 键（视图级注入不写回）
        rec = [r for r in store.read_all() if r.get("signal_type") == VRF][0]
        assert "choices" not in rec

    def test_6_alert_resolve_legacy_record_executes(self, csb_srv):
        """⑥ 存量 verify_repeat_failure 无快照件提交 manual_fixed_reverify
        不再 400：注册表回退校验合法并按动作语义执行（reset_verification
        解冻重置 → ready；临时项目隔离，不触真实主树）。"""
        proot, srv = csb_srv
        _seed_verify_progress(proot, "spec-frozen")
        _freeze(proot, "spec-frozen",
                "verify_repeat_failure: 连续 2 轮同签名验证失败（原状态 testing）",
                _verify_fail_rounds=2)
        store = AdminStore(proot, FakeLogger())
        esc = _legacy_alert(store, signal_type=VRF, spec="spec-frozen")
        status, data = srv.post_json("/api/alert-resolve", {
            "project": "proj-csb", "alert_id": esc["id"],
            "choice_id": "manual_fixed_reverify", "note": "人工链外合回完成",
        })
        # 不再 400（既非「不可人工裁决」也非「无合法 choice 集」）：注册表
        # 回退校验合法、动作执行成功闭环
        assert status == 200
        assert data["ok"] is True
        assert data["action"] == "reset_verification"
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "ready" and not entry.get("frozen")
        alert = [r for r in store.read_all() if r["id"] == esc["id"]][0]
        assert alert["handled"] is True
        disps = [r for r in store.read_all()
                 if r.get("kind") == DISPOSITION and r.get("source") == "alert-resolve"]
        assert len(disps) == 1 and disps[0]["choice_id"] == "manual_fixed_reverify"


# ── 3.1：auto-exec 隔离边界（design D2） ────────────────────────────────


def _iso(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


class TestAutoExecIsolationBoundary:
    """最坏用例：存量滞留件带 arbiter 正向推荐 reversible 选项文本，策略
    引擎 MUST NOT 自动执行（判据①候选集取记录 choices[] 快照，无快照即
    候选空——宁跳过勿误执行；读侧注入只存在于视图，永不到达引擎）。"""

    def _legacy_with_upgrade(self, store: AdminStore, *, signal_type: str,
                             spec: str, recommended: str) -> str:
        entry = {
            "kind": ESCALATION,
            "signal_type": signal_type,
            "spec": spec,
            "severity": "critical",
            "description": f"{signal_type} 升级人工裁决（存量件）",
            "evidence": "chain=stub",
            "created": _iso(60.0),
            "arbiter_upgrade": {
                "summary": "arbiter 调查完成",
                "recommended_action": recommended,
                "run_id": "run-arb-1",
                "upgraded_at": _iso(31.0),  # grace 缺省 30 分钟已满
            },
            # 有意无 choices 快照键：存量滞留件形态
        }
        return store.append(entry)["id"]

    def test_scan_once_never_auto_executes_snapshotless_records(self, tmp_path):
        from core.admin_auto_exec import AUTO_POLICY_ACTOR, AdminAutoExecEngine

        proot = _make_proot(tmp_path)
        # 两 spec 均处冻结态：若引擎误执行 reversible 选项会解冻推进——
        # 状态不变即「零自动执行」的最强反证
        _freeze(proot, "spec-frozen",
                "verify_repeat_failure: 连续 2 轮同签名验证失败（原状态 testing）",
                _verify_fail_rounds=2)
        _freeze(proot, "spec-second",
                "scenario_defect_reroute_exhausted: 改道预算耗尽（原状态 testing）")
        store = AdminStore(proot, FakeLogger())
        self._legacy_with_upgrade(
            store, signal_type=VRF, spec="spec-frozen",
            recommended="唯一收敛动作：人工链外合回已验证修复分支，"
                        "推荐 manual_fixed_reverify（重置验证重跑）",
        )
        self._legacy_with_upgrade(
            store, signal_type=SDR, spec="spec-second",
            recommended="确认为真产品缺陷，推荐 continue_auto_fix "
                        "打回 implementer 续做",
        )
        engine = AdminAutoExecEngine(
            {"auto_exec": {"enabled": True}}, proot, FakeLogger(), store=store,
        )
        assert engine.scan_once() == 0
        # 零自动执行留痕、零状态推进、告警保持未处理
        disps = [r for r in store.read_all()
                 if r.get("kind") == DISPOSITION
                 and r.get("actor") == AUTO_POLICY_ACTOR]
        assert disps == []
        assert _entry(proot, "spec-frozen")["status"] == "blocked"
        assert _entry(proot, "spec-frozen").get("frozen")
        assert _entry(proot, "spec-second")["status"] == "blocked"
        assert _entry(proot, "spec-second").get("frozen")
        pending = [r for r in store.read_all()
                   if r.get("kind") == ESCALATION and not r.get("handled")]
        assert len(pending) == 2
