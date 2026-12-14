"""tests/test_dashboard_integration_verify.py — 集成验证 dashboard 面契约测试（add-integration-verify 3.3）。

覆盖：
- rounds/trigger/stop API 语义（受理/拒绝/幂等/信号文件落盘与单槽冲突）
- 未安装降级：rounds 恒 200；trigger 200 + {ok:false, installed:false}（非 5xx）
- 时间轴节点字段与多轮并列（kind="integration-verify"）；台账损坏容错
- integrating 状态 SPEC 在既有数据面（timeline/spec_detail）读取不报错
  的回归断言

探测与 daemon 托管状态全部经 monkeypatch 注入（probe_workstation /
hosting_state），测试不依赖真实 playgroup 与 daemon（缺席机器同样全绿）。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import integration_verify as iv
from core.dashboard import server as server_mod
from core.dashboard.data.timeline import get_spec_timeline
from core.dashboard.registry import Registry
from conftest import _TestServer

_STATE_TEMPLATE = (
    "# Fenix Project State\n\n## Specs\n\n"
    "### {spec}\n- status: {status}\n- priority: 1\n"
    "- created: 2026-01-01T00:00:00+00:00\n- updated: 2026-01-02T00:00:00+00:00\n"
    "- error: null\n- depends_on: null\n"
)


def _make_project(tmp_path, spec="demo-spec", status="done"):
    proot = tmp_path / "proj-a"
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    (proot / ".fenix" / "STATE.md").write_text(
        _STATE_TEMPLATE.format(spec=spec, status=status), encoding="utf-8"
    )
    reg = Registry(config_path=tmp_path / "dashboard.yaml")
    reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
              "scan_dirs": []})
    srv = _TestServer(reg, server_mod.STATIC_DIR)
    return proot, srv


@pytest.fixture()
def server_fx(tmp_path):
    proot, srv = _make_project(tmp_path)
    yield proot, srv
    srv.stop()


@pytest.fixture(autouse=True)
def _isolated_iv(monkeypatch, tmp_path):
    """探测面缺省未安装（缺席基线）；触发用例自行覆盖为已安装。"""
    monkeypatch.setattr(iv, "probe_workstation", lambda home=None, repo_dir=None: {
        "installed": False, "endpoints": [],
    })
    yield


def _seed_round(proot, spec="demo-spec", round_no=1, **over):
    rec = iv.create_round(proot, spec, iv.TRIGGER_DECLARED, True,
                          [{"id": "1", "name": "场景1"}], "spec声明")
    assert rec["round"] == round_no
    updates = {
        "status": iv.ROUND_RUNNING,
        "endpoint": f"iv-{spec}-{round_no}",
        "trigger": iv.TRIGGER_DECLARED,
    }
    updates.update(over)
    iv.update_round(proot, spec, round_no, updates)
    return rec


# ── rounds API ─────────────────────────────────────────────────────────


class TestRoundsApi:
    def test_no_rounds_empty_payload(self, server_fx):
        proot, srv = server_fx
        status, data = srv.get("/api/integration-verify/specs/demo-spec/rounds?project=proj-a")
        assert status == 200
        assert data["installed"] is False
        assert data["rounds"] == []

    def test_rounds_merged_view_fields(self, server_fx):
        proot, srv = server_fx
        _seed_round(proot)
        iv.append_progress_lines(proot, "demo-spec", 1, [
            {"scenario": 1, "name": "场景1", "status": "pass", "note": "ok", "ts": "t1"},
        ])
        status, data = srv.get("/api/integration-verify/specs/demo-spec/rounds?project=proj-a")
        assert status == 200
        assert data["installed"] is False  # 探测未安装不影响历史轮呈现
        assert len(data["rounds"]) == 1
        r = data["rounds"][0]
        assert r["round"] == 1
        assert r["status"] == "running"
        assert r["endpoint"] == "iv-demo-spec-1"
        assert r["trigger"] == iv.TRIGGER_DECLARED
        assert r["progress"] == {"done": 1, "total": 1}
        assert r["verdicts"][0]["status"] == "pass"

    def test_unknown_project_404(self, server_fx):
        _, srv = server_fx
        status, _ = srv.get("/api/integration-verify/specs/demo-spec/rounds?project=ghost")
        assert status == 404

    def test_agent_activity_incremental_tail(self, server_fx):
        """agent 过程尾读：after 增量、last_seq 推进；无活动文件回空表。"""
        from core import iv_agent_stream as stream

        proot, srv = server_fx
        _seed_round(proot)
        url = "/api/integration-verify/specs/demo-spec/rounds/1/agent?project=proj-a"
        status, data = srv.get(url)
        assert status == 200
        assert data == {"round": 1, "spec": "demo-spec", "lines": [], "last_seq": 0, "total": 0,
                        "truncated": False, "more": False}

        writer = stream.AgentActivityWriter(stream.agent_activity_path(proot, "demo-spec", 1))
        for text in ("第一步", "第二步", "第三步"):
            writer.append([("text", text)])
        status, data = srv.get(url)
        assert status == 200
        assert [line["text"] for line in data["lines"]] == ["第一步", "第二步", "第三步"]
        assert data["last_seq"] == 3 and data["total"] == 3 and data["more"] is False

        status, data = srv.get(url + "&after=2")
        assert [line["seq"] for line in data["lines"]] == [3] and data["last_seq"] == 3

        status, data = srv.get(url + "&limit=2")
        assert [line["seq"] for line in data["lines"]] == [1, 2] and data["last_seq"] == 2
        assert data["more"] is True and data["truncated"] is True

    def test_agent_activity_rejects_bad_params(self, server_fx):
        _, srv = server_fx
        base = "/api/integration-verify/specs/demo-spec/rounds/1/agent?project=proj-a"
        assert srv.get(base + "&after=abc")[0] == 400
        assert srv.get(base + "&limit=0")[0] == 400
        assert srv.get(base + "&limit=99999")[0] == 400
        # 非数字轮次号不匹配本路由（404），不被当成合法轮次处理
        assert srv.get("/api/integration-verify/specs/demo-spec/rounds/x/agent?project=proj-a")[0] == 404


# ── trigger API（done 追加；未安装 200+标志）───────────────────────────


class TestTriggerApi:
    def test_not_installed_200_flag_no_signal(self, server_fx):
        proot, srv = server_fx
        status, data = srv.post(
            "/api/integration-verify/specs/demo-spec/trigger?project=proj-a"
        )
        assert status == 200  # 未安装恒 200（非 5xx）
        assert data["ok"] is False
        assert data["installed"] is False
        # 零信号文件、零轮次
        assert not (iv._requests_dir(proot) / iv.TRIGGER_REQUEST_FILENAME).exists()
        assert iv.read_rounds(proot, "demo-spec") == []

    def test_spec_not_found_404(self, server_fx):
        _, srv = server_fx
        status, _ = srv.post(
            "/api/integration-verify/specs/ghost/trigger?project=proj-a"
        )
        assert status == 404

    def test_non_terminal_spec_403(self, tmp_path):
        proot, srv = _make_project(tmp_path, status="implementing")
        try:
            status, _ = srv.post(
                "/api/integration-verify/specs/demo-spec/trigger?project=proj-a"
            )
            assert status == 403
        finally:
            srv.stop()

    def test_accepted_writes_signal(self, server_fx, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(iv, "probe_workstation", lambda home=None, repo_dir=None: {
            "installed": True, "endpoints": [],
        })
        import core.fenix_session as fenix_session

        monkeypatch.setattr(fenix_session, "hosting_state", lambda root=None: "managed")
        status, data = srv.post(
            "/api/integration-verify/specs/demo-spec/trigger?project=proj-a"
        )
        assert status == 200
        assert data["ok"] is True and data["requested"] is True
        payload = json.loads(
            (iv._requests_dir(proot) / iv.TRIGGER_REQUEST_FILENAME).read_text(encoding="utf-8")
        )
        assert payload["spec"] == "demo-spec"

    def test_unmanaged_daemon_409(self, server_fx, monkeypatch):
        _, srv = server_fx
        monkeypatch.setattr(iv, "probe_workstation", lambda home=None, repo_dir=None: {
            "installed": True, "endpoints": [],
        })
        import core.fenix_session as fenix_session

        monkeypatch.setattr(fenix_session, "hosting_state", lambda root=None: "stopped")
        status, _ = srv.post(
            "/api/integration-verify/specs/demo-spec/trigger?project=proj-a"
        )
        assert status == 409

    def test_signal_conflict_409(self, server_fx, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(iv, "probe_workstation", lambda home=None, repo_dir=None: {
            "installed": True, "endpoints": [],
        })
        import core.fenix_session as fenix_session

        monkeypatch.setattr(fenix_session, "hosting_state", lambda root=None: "managed")
        assert iv.write_trigger_request(proot, "demo-spec") is True
        status, _ = srv.post(
            "/api/integration-verify/specs/demo-spec/trigger?project=proj-a"
        )
        assert status == 409


# ── stop API ───────────────────────────────────────────────────────────


class TestStopApi:
    def test_round_missing_404(self, server_fx):
        _, srv = server_fx
        status, _ = srv.post(
            "/api/integration-verify/specs/demo-spec/rounds/3/stop?project=proj-a"
        )
        assert status == 404

    def test_terminal_round_idempotent_no_signal(self, server_fx):
        proot, srv = server_fx
        _seed_round(proot)
        iv.finish_round(proot, "demo-spec", 1, iv.ROUND_PASSED)
        status, data = srv.post(
            "/api/integration-verify/specs/demo-spec/rounds/1/stop?project=proj-a"
        )
        assert status == 200
        assert data["ok"] is False and "终态" in data["reason"]
        assert not (iv._requests_dir(proot) / iv.STOP_REQUEST_FILENAME).exists()

    def test_active_round_accepted(self, server_fx):
        proot, srv = server_fx
        _seed_round(proot)
        status, data = srv.post(
            "/api/integration-verify/specs/demo-spec/rounds/1/stop?project=proj-a"
        )
        assert status == 200
        assert data["ok"] is True and data["requested"] is True
        payload = json.loads(
            (iv._requests_dir(proot) / iv.STOP_REQUEST_FILENAME).read_text(encoding="utf-8")
        )
        assert payload == {
            "spec": "demo-spec", "round": 1, "operator": "user",
            "requested_at": payload["requested_at"],
        }

    def test_second_stop_signal_conflict_409(self, server_fx):
        proot, srv = server_fx
        _seed_round(proot)
        assert iv.write_stop_request(proot, "demo-spec", 1) is True
        status, _ = srv.post(
            "/api/integration-verify/specs/demo-spec/rounds/1/stop?project=proj-a"
        )
        assert status == 409

    def test_invalid_round_path_not_routed(self, server_fx):
        """非数字轮次号不达 handler（regex \d+ 限定）→ 400 参数错误兜底非 500。"""
        _, srv = server_fx
        status, _ = srv.post(
            "/api/integration-verify/specs/demo-spec/rounds/abc/stop?project=proj-a"
        )
        assert status in (400, 404, 405)


# ── 时间轴节点（字段 + 多轮并列 + 损坏容错）────────────────────────────


class TestTimelineNodes:
    def test_node_fields(self, tmp_path):
        proot, _ = _make_project(tmp_path)
        try:
            _seed_round(proot)
            iv.update_round(proot, "demo-spec", 1, {
                "status": iv.ROUND_FAILED,
                "finished_at": "2026-01-02T03:00:00+00:00",
                "duration_seconds": 363.0,
                "failure_kind": "scenario",
                "reason": "句柄定位超时",
                "progress": {"done": 2, "total": 5},
            })
            nodes = get_spec_timeline(proot, "demo-spec")
            iv_nodes = [n for n in nodes if n.get("kind") == "integration-verify"]
            assert len(iv_nodes) == 1
            node = iv_nodes[0]
            assert node["round"] == 1
            assert node["endpoint"] == "iv-demo-spec-1"
            assert node["trigger"] == iv.TRIGGER_DECLARED
            assert node["status"] == "failed"
            assert node["elapsed"] == 363.0
            assert node["progress"] == {"done": 2, "total": 5}
            assert node["reason"] == "句柄定位超时"
        finally:
            pass

    def test_multi_rounds_parallel_sorted(self, tmp_path):
        proot, _ = _make_project(tmp_path)
        r1 = iv.create_round(proot, "demo-spec", iv.TRIGGER_DECLARED, True, [], "")
        iv.update_round(proot, "demo-spec", r1["round"], {"started_at": "2026-01-02T01:00:00+00:00"})
        r2 = iv.create_round(proot, "demo-spec", iv.TRIGGER_USER_RESEND, True, [], "")
        iv.update_round(proot, "demo-spec", r2["round"], {"started_at": "2026-01-02T02:00:00+00:00"})
        nodes = get_spec_timeline(proot, "demo-spec")
        iv_nodes = [n for n in nodes if n.get("kind") == "integration-verify"]
        assert [n["round"] for n in iv_nodes] == [1, 2]  # 按时间并列
        assert iv_nodes[1]["trigger"] == iv.TRIGGER_USER_RESEND

    def test_corrupt_ledger_fail_open(self, tmp_path):
        """台账损坏容错：坏条目跳过，时间轴照常渲染（不抛错、不丢好节点）。"""
        proot, _ = _make_project(tmp_path)
        d = iv.iv_dir(proot, "demo-spec")
        d.mkdir(parents=True)
        (d / "1.json").write_text("{broken", encoding="utf-8")
        (d / "2.json").write_text(json.dumps({"round": 2, "status": "passed",
                                              "started_at": "2026-01-02T01:00:00+00:00",
                                              "progress": {"done": 1, "total": 1}}),
                                  encoding="utf-8")
        nodes = get_spec_timeline(proot, "demo-spec")
        iv_nodes = [n for n in nodes if n.get("kind") == "integration-verify"]
        assert [n["round"] for n in iv_nodes] == [2]

    def test_integrating_status_reads_clean(self, tmp_path):
        """integrating 状态 SPEC 在既有数据面（timeline + spec_detail）读取
        不报错的回归断言（未声明/声明 SPEC 均零异常）。"""
        proot, _ = _make_project(tmp_path, status="integrating")
        nodes = get_spec_timeline(proot, "demo-spec")
        assert isinstance(nodes, list)
        from core.dashboard.data.summary import spec_detail

        entry = {"name": "demo-spec", "status": "integrating",
                 "created": "2026-01-01T00:00:00+00:00"}
        detail = spec_detail(proot, "demo-spec", entry)
        assert isinstance(detail.get("timeline"), list)
        # 声明徽标字段在位（fail-open 读取）
        assert detail["integration_verify_declared"] is False
        d = proot / "spec" / "changes" / "demo-spec"
        d.mkdir(parents=True)
        (d / ".spec.yaml").write_text("integration_verify: true\n", encoding="utf-8")
        detail = spec_detail(proot, "demo-spec", entry)
        assert detail["integration_verify_declared"] is True

    def test_no_ledger_no_nodes_no_error(self, tmp_path):
        proot, _ = _make_project(tmp_path)
        nodes = get_spec_timeline(proot, "demo-spec")
        assert [n for n in nodes if n.get("kind") == "integration-verify"] == []
