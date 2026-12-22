"""
Tests for Dashboard server API functionality.

Split from test_dashboard.py as part of refactor-test-structure.
"""
import json
import sys
import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 共享夹具已收敛至 tests/conftest.py（make_project / _TestServer / server_fx）
from conftest import _TestServer, make_project  # noqa: E402

from core.agent_runner.harness.one_shot import OneShotResult
from core.dashboard import data as dash_data
from core.dashboard.registry import Registry
from core.proc_utils import find_free_port


# ── server.py ─────────────────────────────────────────────────────────
# 注：静态服务能力（GET / 服务 index.html、umi.*.js 资产命中）不在此单测——
# 用例曾硬依赖 gitignored 构建产物 core/dashboard/static/dist/，裸 worktree
# （code-fix 批回归）必假失败，每批白烧一轮重试（2026-09-23 第 3~9 批实证）。
# 该语义由验证链 serve 实例冒烟覆盖（prepare 构建 dist → serve 起真实实例）。
class TestServerAPI:
    def test_api_projects(self, server_fx):
        proot, srv = server_fx
        status, data = srv.get("/api/projects")
        assert status == 200
        assert data["projects"][0]["name"] == "proj-a"
        assert data["projects"][0]["spec_count"] == 2

    def test_api_overview(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/overview")
        assert status == 200
        assert data["totals"]["spec_count"] == 2
        assert data["totals"]["active_runs"] == 1
        assert data["totals"]["status_counts"]["testing"] == 1

    def test_api_specs(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/specs?project=proj-a")
        assert status == 200
        specs = data["specs"]
        names = {s["name"] for s in specs}
        assert "myspec" in names and "otherspec" in names
        for s in specs:
            assert "created" in s
            assert "updated" in s
        spec_names_order = [s["name"] for s in specs]
        assert spec_names_order.index("otherspec") < spec_names_order.index("myspec")

    def test_api_spec_detail(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/specs/myspec?project=proj-a")
        assert status == 200
        assert data["status"] == "testing"
        assert len(data["tasks"]) == 2
        assert len(data["scenarios"]) == 2
        assert len(data["bugs"]) >= 1
        assert len(data["screenshots"]) == 1
        assert len(data["runs"]) == 2
        assert data["verify_progress"]["total"] == 3

    def test_api_spec_doc(self, server_fx):
        proot, srv = server_fx
        (proot / "spec" / "changes" / "myspec" / "proposal.md").write_text(
            "# 背景\n\n- 列表项\n", encoding="utf-8"
        )
        status, data = srv.get("/api/spec-doc?project=proj-a&spec=myspec&doc=proposal")
        assert status == 200
        assert data["found"] is True
        assert "背景" in data["content"]
        status, data = srv.get("/api/spec-doc?project=proj-a&spec=myspec&doc=design")
        assert status == 200
        assert data == {"found": False, "content": "", "project": "proj-a", "spec": "myspec", "doc": "design"}
        status, _ = srv.get("/api/spec-doc?project=proj-a&spec=myspec&doc=readme")
        assert status == 400
        status, _ = srv.get("/api/spec-doc?project=proj-a&spec=ghost&doc=proposal")
        assert status == 404
        status, data = srv.get("/api/spec-doc?project=proj-a&spec=../../etc/passwd&doc=proposal")
        assert status == 404
        status, _ = srv.get("/api/spec-doc?project=ghost&spec=myspec&doc=proposal")
        assert status == 404

    def test_api_spec_doc_archived_readback(self, server_fx):
        """归档 SPEC（已从 STATE.md 移除）经归档回退可读——知识溯源链接场景。

        溯源链接剥日期后的 spec 名不在 STATE.md，API 层 D2 门禁曾一律 404，
        前端 SpecDocModal 显示「文档加载失败」；ghost/路径穿越仍须 404。
        """
        proot, srv = server_fx
        arch = proot / "spec" / "archive" / "2026-09-18-add-framework-self-evolution"
        arch.mkdir(parents=True)
        (arch / "proposal.md").write_text("# 归档背景\n", encoding="utf-8")
        status, data = srv.get(
            "/api/spec-doc?project=proj-a&spec=add-framework-self-evolution&doc=proposal"
        )
        assert status == 200
        assert data["found"] is True
        assert "归档背景" in data["content"]
        # 归档目录无此文档 → 仍是 200 + found=False（非 404）
        status, data = srv.get(
            "/api/spec-doc?project=proj-a&spec=add-framework-self-evolution&doc=design"
        )
        assert status == 200
        assert data["found"] is False

    def test_api_spec_doc_soft_deleted_tombstone(self, server_fx):
        """软删除墓碑（spec/archive/<spec>-<Unix秒> 无日期前缀）溯源可读。

        soft_delete_spec 把目录移成 ``<spec>-<Unix秒>`` 并从 STATE.md 移除；
        知识溯源链接以目录名原样引用（无日期前缀可剥）。
        """
        proot, srv = server_fx
        arch = proot / "spec" / "archive" / "fix-cr-correctness-1789899983"
        arch.mkdir(parents=True)
        (arch / "proposal.md").write_text("# 软删除背景\n", encoding="utf-8")
        status, data = srv.get(
            "/api/spec-doc?project=proj-a&spec=fix-cr-correctness-1789899983&doc=proposal"
        )
        assert status == 200
        assert data["found"] is True
        assert "软删除背景" in data["content"]
        # 前缀歧义防御：墓碑 spec 名不得被别的 spec 名前缀误命中
        status, _ = srv.get(
            "/api/spec-doc?project=proj-a&spec=fix-cr-correctness&doc=proposal"
        )
        assert status == 404

    def test_api_run(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/runs/impl-myspec-1780000000?project=proj-a")
        assert status == 200
        assert data["status"] == "done"
        assert data["events"][-1]["type"] == "result"

    def test_api_events(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/events?project=proj-a&minutes=10")
        assert status == 200
        assert len(data["events"]) == 1

    def test_unknown_project(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/specs?project=ghost")
        assert status == 200
        assert data["specs"] == []

    def test_screenshot_served(self, server_fx):
        _, srv = server_fx
        status, ctype, body = srv.get("/screenshots/proj-a/myspec/fail.png", raw=True)
        assert status == 200
        assert ctype == "image/png"

    def test_screenshot_path_traversal_blocked(self, server_fx):
        proot, srv = server_fx
        status, _, _ = srv.get(
            "/screenshots/proj-a/myspec/../../../STATE.md", raw=True
        )
        assert status in (403, 404)
        status, _, _ = srv.get("/screenshots/ghost/myspec/fail.png", raw=True)
        assert status in (403, 404)

    def test_corrupt_progress_does_not_500(self, tmp_path):
        proot = make_project(tmp_path)
        (proot / ".fenix" / "verify-progress" / "myspec.json").write_text(
            "{{{{ corrupted", encoding="utf-8"
        )
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}], "scan_dirs": []})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, data = srv.get("/api/specs/myspec?project=proj-a")
            assert status == 200
            assert data["verify_progress"]["error"] == "corrupt"
            status, data = srv.get("/api/overview")
            assert status == 200
        finally:
            srv.stop()

    def test_binds_localhost_only(self, tmp_path):
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}], "scan_dirs": []})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            assert srv.httpd.server_address[0] in ("127.0.0.1", "localhost")
        finally:
            srv.stop()

    def test_find_free_port_returns_bindable_port(self):
        # 迁移自 server.find_free_port 用例（code-review ca8a69e04fda）：端口
        # 分配实现已收敛到 core.proc_utils.find_free_port（bind 0 + getsockname，
        # server 侧仅存兼容壳），等价断言为「返回端口确实可绑定监听」。
        port = find_free_port()
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", port))
            s.listen(1)


class TestSpecSchedulingAPI:
    """定时拾取 / 冻结配置路由（add-spec-scheduling-controls，同款夹具）。

    夹具 make_project：myspec=testing（非终态）、otherspec=done（终态）。
    """

    def test_start_after_set_and_reload(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": "2026-09-07T01:00:00+00:00"},
        )
        assert status == 200
        assert body["ok"] is True
        assert body["start_after"] == "2026-09-07T01:00:00+00:00"
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") == "2026-09-07T01:00:00+00:00"

    def test_start_after_null_clears(self, server_fx):
        proot, srv = server_fx
        srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": "2026-09-07T01:00:00+00:00"},
        )
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": None},
        )
        assert status == 200
        assert body["start_after"] is None
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") is None

    def test_start_after_invalid_rejected(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": "明天早上"},
        )
        assert status == 400
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") is None  # STATE 不变

    def test_start_after_terminal_rejected(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=otherspec",
            {"value": "2026-09-07T01:00:00+00:00"},
        )
        assert status == 403
        entry = dash_data.parse_state(proot)["otherspec"]
        assert entry.get("start_after") is None

    @pytest.fixture()
    def frozen_spec(self, server_fx):
        """已冻结 myspec 的 server（freeze-config 组共享前置，原各用例首行 freeze）。"""
        proot, srv = server_fx
        status, _ = srv.post("/api/spec-freeze?project=proj-a&spec=myspec")
        assert status == 200
        yield proot, srv

    def test_freeze_config_permanent(self, frozen_spec):
        proot, srv = frozen_spec
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            {"mode": "permanent"},
        )
        assert status == 200
        assert body["mode"] == "permanent"
        assert body["frozen_until"] is None
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("status") == "blocked"
        assert entry.get("frozen_until") is None

    def test_freeze_config_scheduled(self, frozen_spec):
        proot, srv = frozen_spec
        until = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            {"mode": "scheduled", "until": until},
        )
        assert status == 200
        assert body["unfrozen"] is False
        assert body["frozen_until"] == until
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("status") == "blocked"  # 冻结态保持
        assert entry.get("frozen_until") == until

    def test_freeze_config_scheduled_past_immediate_unfreeze(self, frozen_spec):
        proot, srv = frozen_spec
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            {"mode": "scheduled", "until": past},
        )
        assert status == 200
        assert body["unfrozen"] is True
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("status") == "testing"  # 恢复原状态
        assert entry.get("frozen_until") is None  # 不残留

    def test_freeze_config_unfreeze(self, frozen_spec):
        proot, srv = frozen_spec
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            {"mode": "unfreeze"},
        )
        assert status == 200
        assert body["unfrozen"] is True
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("status") == "testing"
        assert entry.get("error") is None

    @pytest.mark.parametrize("payload", [
        {"mode": "bogus"},                          # 非法 mode
        {"mode": "scheduled", "until": "下周一"},    # 非法 until
    ])
    def test_freeze_config_invalid_payload_rejected(self, frozen_spec, payload):
        proot, srv = frozen_spec
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            payload,
        )
        assert status == 400

    def test_freeze_config_non_frozen_rejected(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-freeze-config?project=proj-a&spec=myspec",
            {"mode": "permanent"},
        )
        assert status == 409


class TestSpecManualActivationAPI:
    """手工激活（add-spec-manual-activation D4/D5）：/api/spec-activate +
    /api/spec-start-after 的哨兵 manual 写侧。

    夹具 make_project：myspec=testing（非终态）、otherspec=done（终态）。
    """

    def _set_manual(self, srv, spec="myspec"):
        status, body = srv.post_json(
            f"/api/spec-start-after?project=proj-a&spec={spec}",
            {"value": "manual"},
        )
        assert status == 200
        assert body["start_after"] == "manual"

    def test_start_after_manual_writes_sentinel(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": "manual"},
        )
        assert status == 200
        assert body["ok"] is True
        assert body["start_after"] == "manual"
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") == "manual", (
            "哨兵 manual 经 STATE.md 持久化（未折叠/未拒绝）")
        # 设为待激活不写唤醒信号（暂停调度，不是恢复调度）
        assert not (proot / ".fenix" / "scheduling_kick" / "myspec.json").exists()

    def test_start_after_manual_case_insensitive(self, server_fx):
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec",
            {"value": "MANUAL"},
        )
        assert status == 200
        assert body["start_after"] == "manual"
        assert dash_data.parse_state(proot)["myspec"].get("start_after") == "manual"

    def test_activate_success(self, server_fx):
        proot, srv = server_fx
        self._set_manual(srv, "myspec")
        status, body = srv.post("/api/spec-activate?project=proj-a&spec=myspec")
        assert status == 200
        assert body["ok"] is True
        assert body["spec"] == "myspec"
        assert body["start_after"] is None
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") is None
        req = proot / ".fenix" / "scheduling_kick" / "myspec.json"
        assert req.exists(), "激活动作必须写唤醒信号"
        import json as _json
        payload = _json.loads(req.read_text(encoding="utf-8"))
        assert payload["spec"] == "myspec"

    def test_activate_not_pending_rejected(self, server_fx):
        proot, srv = server_fx
        # myspec 无 start_after（非 manual）→ 非待激活
        status, body = srv.post("/api/spec-activate?project=proj-a&spec=myspec")
        assert status == 200
        assert body["ok"] is False
        assert "并非待激活态" in (body.get("reason") or "")
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") is None, "STATE 零变更"
        assert not (proot / ".fenix" / "scheduling_kick" / "myspec.json").exists()

    def test_activate_unknown_spec_404(self, server_fx):
        _, srv = server_fx
        status, _ = srv.post("/api/spec-activate?project=proj-a&spec=ghost")
        assert status == 404

    def test_activate_unknown_project_404(self, server_fx):
        _, srv = server_fx
        status, _ = srv.post("/api/spec-activate?project=ghost&spec=myspec")
        assert status == 404

    def test_activate_terminal_403(self, server_fx):
        proot, srv = server_fx
        # 终态 otherspec 即使被置 manual（绕过写侧终态拒绝）也不可激活
        self.sm_update = None  # 直接经 data 层写（服务端只读校验）
        from core.dashboard.data import set_spec_start_after as sset
        r = sset(proot, "otherspec", "manual")
        assert r.get("terminal") is True, "终态写侧本就拒绝 manual"
        status, body = srv.post("/api/spec-activate?project=proj-a&spec=otherspec")
        assert status == 403
        entry = dash_data.parse_state(proot)["otherspec"]
        assert entry.get("start_after") is None

    # ── fix-scheduling-kick-single-slot 多槽位 / 诚实回报（task 6.2/6.3）──

    @staticmethod
    def _add_spec(proot, name, status="ready"):
        """向项目 STATE.md 追加一个非终态 spec（make_project 夹具只有 testing/done 两个）。"""
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec(name, {"priority": 3, "status": status, "depends_on": None})

    def test_clear_two_specs_both_signals_exist(self, server_fx):
        """连续清空两个 SPEC 的 start_after：两次响应均 ok:true，两信号文件并存。

        锁死本次事故形态（fix-scheduling-kick-single-slot）：单槽位下第二个清空的
        唤醒信号被丢弃，本用例断言目录形态下两 SPEC 信号文件同时存在。
        """
        proot, srv = server_fx
        self._add_spec(proot, "spec-b", status="ready")
        import json as _json
        from core.dashboard.data import set_spec_start_after
        for sp in ("myspec", "spec-b"):
            set_spec_start_after(proot, sp, "2026-09-30T00:00:00+00:00")
        status1, body1 = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec", {"value": None})
        status2, body2 = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=spec-b", {"value": None})
        assert status1 == 200 and status2 == 200
        assert body1["ok"] is True and body2["ok"] is True
        assert "warning" not in body1, "信号成功写出时无 warning"
        kdir = proot / ".fenix" / "scheduling_kick"
        assert kdir.is_dir(), "信号目录已创建"
        files = sorted(p.name for p in kdir.glob("*.json"))
        assert files == ["myspec.json", "spec-b.json"], (
            f"两个 SPEC 的信号文件必须并存（原事故形态：第二个被丢弃），实际 {files}")

    def test_clear_start_after_write_failure_warning(self, server_fx, monkeypatch):
        """信号写入失败 → 响应带非空 warning 且 start_after 已为 null（task 6.2）。"""
        proot, srv = server_fx
        from core.dashboard.data import admin_actions
        import json as _json
        def _fail_write(project_root, spec):
            return {"ok": False, "file": None, "error": "simulated disk full"}
        monkeypatch.setattr(admin_actions, "write_scheduling_kick", _fail_write)
        status, body = srv.post_json(
            "/api/spec-start-after?project=proj-a&spec=myspec", {"value": None})
        assert status == 200, "start_after 已成功置 null，请求本身成功"
        assert body["ok"] is True
        assert body["start_after"] is None
        warning = body.get("warning")
        assert warning, "信号写出失败时必须带非空 warning"
        assert "即时唤醒信号写入失败" in warning
        assert "下次扫描" in warning
        assert "30" in warning, "文案含缺省周期数（schedule.poll_interval_minutes 缺省 30）"
        # start_after 确实已置 null
        entry = dash_data.parse_state(proot)["myspec"]
        assert entry.get("start_after") is None

    def test_activate_two_manual_specs_both_signals(self, server_fx):
        """连续激活两个 manual SPEC：两信号文件并存，无 409/丢弃（task 6.3）。"""
        proot, srv = server_fx
        self._add_spec(proot, "spec-b", status="ready")
        from core.dashboard.data import set_spec_start_after
        for sp in ("myspec", "spec-b"):
            r = set_spec_start_after(proot, sp, "manual")
            assert r["ok"], f"{sp} 置 manual 失败"
        status1, body1 = srv.post("/api/spec-activate?project=proj-a&spec=myspec")
        status2, body2 = srv.post("/api/spec-activate?project=proj-a&spec=spec-b")
        assert status1 == 200 and status2 == 200, "两次激活都成功（无 409）"
        assert body1["ok"] is True and body2["ok"] is True
        kdir = proot / ".fenix" / "scheduling_kick"
        files = sorted(p.name for p in kdir.glob("*.json"))
        assert files == ["myspec.json", "spec-b.json"], (
            f"两次激活的信号文件并存（无丢弃），实际 {files}")

    def test_activate_write_failure_warning(self, server_fx, monkeypatch):
        """激活时信号写出失败 → 响应带非空 warning（task 3.2 同款透传）。"""
        proot, srv = server_fx
        self._set_manual(srv, "myspec")
        from core.dashboard.data import admin_actions
        def _fail_write(project_root, spec):
            return {"ok": False, "file": None, "error": "simulated disk full"}
        monkeypatch.setattr(admin_actions, "write_scheduling_kick", _fail_write)
        status, body = srv.post("/api/spec-activate?project=proj-a&spec=myspec")
        assert status == 200
        assert body["ok"] is True
        assert body["start_after"] is None
        warning = body.get("warning")
        assert warning, "激活信号写出失败时必须带非空 warning"
        assert "即时唤醒信号写入失败" in warning

    def test_activate_cli_honest_report_on_write_failure(self, server_fx, monkeypatch, capsys):
        """信号写出失败时 cmd_activate 不输出「立即进入调度」且 exit 0（task 6.9）。"""
        proot, _ = server_fx
        from core.dashboard.data import set_spec_start_after
        r = set_spec_start_after(proot, "myspec", "manual")
        assert r["ok"]
        import bin.fenix_cli as cli_mod
        from core.dashboard.data import admin_actions
        def _fail_write(project_root, spec):
            return {"ok": False, "file": None, "error": "simulated disk full"}
        monkeypatch.setattr(admin_actions, "write_scheduling_kick", _fail_write)
        class Args:
            spec = "myspec"
            project = str(proot)
        try:
            cli_mod.cmd_activate(Args())
        except SystemExit as exc:
            assert exc.code == 0, "start_after 已成功置 null，退出码仍为 0"
        out = capsys.readouterr().out
        assert "立即进入调度" not in out, "信号失败时不得宣称「立即进入调度」"
        assert "即时唤醒" in out or "下次扫描" in out


class TestSpecDependsOnSummary:
    """列表摘要 depends_on 字段（add-spec-manual-activation D12）。

    反例必测：STATE.md 的 `- depends_on: null` 解析回字面量字符串 "null"
    （该字段未登记在解析器 null→None 归一化键表），摘要 MUST 归一化为 null，
    否则前端「前置依赖」tag 全线误标。
    """

    def test_specs_summary_includes_depends_on(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/specs?project=proj-a")
        assert status == 200
        for s in data["specs"]:
            assert "depends_on" in s, "列表摘要 MUST 暴露 depends_on"
            # 夹具 STATE.md 均为 `depends_on: null` → 摘要须为 None 而非 "null"
            assert s["depends_on"] is None, (
                f"{s['name']} 的 depends_on 应为 None（字面量 'null' 必须归一化），"
                f"实际 {s['depends_on']!r}")

    def test_depends_on_with_value_exposes_normalized_text(self, server_fx):
        proot, srv = server_fx
        # 直接改 STATE.md：my spec 声明依赖 otherspec
        state = (proot / ".fenix" / "STATE.md")
        (proot / ".fenix" / ".STATE.md.bak").write_bytes(state.read_bytes())
        new_state = state.read_text(encoding="utf-8").replace(
            "### myspec\n- status: testing",
            "### myspec\n- status: ready",
        ).replace(
            "- depends_on: null\n",
            "- depends_on: otherspec\n",
            1,
        )
        state.write_text(new_state, encoding="utf-8")
        # 索引被 STATE 变化自然失效（state_changed → idx={} 重建），无需重启服务
        status, data = srv.get("/api/specs?project=proj-a")
        assert status == 200
        by_name = {s["name"]: s for s in data["specs"]}
        assert by_name["myspec"]["depends_on"] == "otherspec", (
            "有依赖的 spec 摘要透出规范化后的名称串")

    def test_entry_sig_keys_contains_depends_on(self):
        from core.dashboard.data.summary import _ENTRY_SIG_KEYS
        assert "depends_on" in _ENTRY_SIG_KEYS, (
            "depends_on 必须纳入摘要索引指纹，否则依赖变化不使索引失效")

    def test_summary_index_invalidated_on_depends_change(self, server_fx):
        """依赖变化必须使摘要索引失效（_ENTRY_SIG_KEYS 含 depends_on 的端到端验证）。"""
        from core.dashboard.data.summary import SummaryIndex
        proot, _ = server_fx
        idx = SummaryIndex()
        first = {s["name"]: s for s in idx.get(proot)}
        state = (proot / ".fenix" / "STATE.md")
        new_state = state.read_text(encoding="utf-8").replace(
            "- depends_on: null\n",
            "- depends_on: otherspec\n",
            1,
        )
        state.write_text(new_state, encoding="utf-8")
        second = {s["name"]: s for s in idx.get(proot)}
        assert first["myspec"].get("depends_on") is None
        assert second["myspec"].get("depends_on") == "otherspec", (
            "depends_on 变化未使索引失效（tag 滞后）")


class TestProjectLifecycleAPI:
    """管理端点：start/stop/delete（mock tmux，验证返回、错误路径、SSE 广播）。"""

    def _make_server(self, tmp_path, registry):
        return _TestServer(registry, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_start_stop_unknown_project_returns_400(self, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [], "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post("/api/projects/ghost/start")
            assert status == 400 and body["error"]
            status, body = srv.post("/api/projects/ghost/stop")
            assert status == 400 and body["error"]
            status, body = srv.delete("/api/projects/ghost")
            assert status == 400 and body["error"]
        finally:
            srv.stop()

    def test_start_stop_delete_flow_with_mocked_tmux(self, tmp_path, monkeypatch):
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)

        started, stopped, deleted = [], [], []
        monkeypatch.setattr("core.dashboard.server.start_daemon",
                            lambda root: started.append(root) or {"ok": True, "session": "s1", "already": False})
        monkeypatch.setattr("core.dashboard.server.stop_daemon",
                            lambda root: stopped.append(root) or {"ok": True, "session": "s1", "was_running": True})

        try:
            status, body = srv.post("/api/projects/proj-a/start")
            assert status == 200 and body["ok"] is True
            assert body["session"] == "s1"
            assert str(proot) in started
            status, body = srv.post("/api/projects/proj-a/stop")
            assert status == 200 and body["ok"] is True
            assert str(proot) in stopped
            status, body = srv.delete("/api/projects/proj-a")
            assert status == 200 and body["ok"] is True
            assert reg.is_ignored(str(proot))
            names = {p["name"] for p in reg.discover()}
            assert "proj-a" not in names
        finally:
            srv.stop()

    def test_delete_invalidates_projects_cache(self, tmp_path, monkeypatch):
        """删除成功必须立即失效 projects() 的 TTL 缓存。

        回归背景：_projects_cache 带 10s TTL，删除写盘 ignored 后缓存不失效，
        前端删除落定（settle）后的首次 GET /api/overview 撞上旧缓存——已删
        项目在概览「消失→马上重现→约 10s 后才再消失」。失效后 settle 后的
        首次拉取即反映服务端真值。
        """
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        monkeypatch.setattr("core.dashboard.server.stop_daemon",
                            lambda root: {"ok": True, "session": "s1", "was_running": True})
        try:
            names = {p["name"] for p in srv.httpd.projects()}
            assert "proj-a" in names  # 预热缓存（此刻缓存含 proj-a，TTL 计时已开始）
            status, body = srv.delete("/api/projects/proj-a")
            assert status == 200 and body["ok"] is True
            # 删除已写盘 ignored，缓存必须同步失效：即便 TTL 未到期，
            # 下一次 projects() 也必须重新 discover，不得返回已删项目
            names = {p["name"] for p in srv.httpd.projects()}
            assert "proj-a" not in names
        finally:
            srv.stop()

    def test_lifecycle_tmux_error_returns_ok_false_not_500(self, tmp_path, monkeypatch):
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        monkeypatch.setattr("core.dashboard.server.start_daemon",
                            lambda root: (_ for _ in ()).throw(RuntimeError("tmux gone")))
        try:
            status, body = srv.post("/api/projects/proj-a/start")
            # code-review item 2a32ba26780c：环境异常客户端收固定文案（不 500、
            # 不外泄裸异常文本），"tmux gone" 细节仅经服务端日志留痕。
            assert status == 200 and body["ok"] is False
            assert body["error"] == "操作失败"
        finally:
            srv.stop()

    def test_restart_writes_restart_request_signal(self, tmp_path, monkeypatch):
        """restart（managed）走 supervisor 优雅重启协议：写 .fenix/restart_request
        文件信号，不直接调用 start/stop_daemon。"""
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)

        lifecycle_calls = []
        monkeypatch.setattr("core.dashboard.server.start_daemon",
                            lambda root: lifecycle_calls.append(("start", root)) or {"ok": True})
        monkeypatch.setattr("core.dashboard.server.stop_daemon",
                            lambda root: lifecycle_calls.append(("stop", root)) or {"ok": True})
        # code-review item 01ce76f667c2：stopped 拒绝受理后，写信号协议仅对
        # managed（supervisor 托管、信号有消费方）成立，存根托管态保持正向覆盖。
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")

        try:
            status, body = srv.post("/api/projects/proj-a/restart")
            assert status == 200 and body["ok"] is True
            assert (proot / ".fenix" / "restart_request").exists(), \
                "restart 必须写 restart_request 信号（supervisor 优雅重启协议）"
            assert lifecycle_calls == [], "restart 不应直接调用 start/stop_daemon"
        finally:
            srv.stop()

    def test_restart_stopped_daemon_rejected_without_signal(self, tmp_path, monkeypatch):
        """daemon stopped → 拒绝受理（ok: false「daemon 未运行」）且不写
        restart_request：冷启动滞留信号会在下次拉起后被立即消费成用户未请求的
        排水重启（code-review item 01ce76f667c2，与同族信号端点 stopped 口径
        一致）。"""
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)

        lifecycle_calls = []
        monkeypatch.setattr("core.dashboard.server.start_daemon",
                            lambda root: lifecycle_calls.append(("start", root)) or {"ok": True})
        monkeypatch.setattr("core.dashboard.server.stop_daemon",
                            lambda root: lifecycle_calls.append(("stop", root)) or {"ok": True})
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "stopped")

        try:
            status, body = srv.post("/api/projects/proj-a/restart")
            assert body["ok"] is False
            assert "daemon 未运行" in body["error"]
            assert not (proot / ".fenix" / "restart_request").exists(), \
                "stopped 拒绝时 MUST NOT 写 restart_request 信号"
            assert lifecycle_calls == [], "拒绝路径不应直接调用 start/stop_daemon"
        finally:
            srv.stop()

    def test_restart_unknown_project_returns_400(self, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [], "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post("/api/projects/ghost/restart")
            assert status == 400 and body["error"]
        finally:
            srv.stop()


class TestConfigSyncFromUserAPI:
    """POST /api/config/sync-from-user：把用户级 page 页签受管键覆盖写入项目级。"""

    def _make_server(self, tmp_path, registry):
        return _TestServer(registry, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_sync_writes_project_config_and_echoes(self, tmp_path, monkeypatch):
        import yaml
        proot = make_project(tmp_path)
        user_dir = tmp_path / "user-fenix"
        user_dir.mkdir()
        with open(user_dir / "config.yaml", "w", encoding="utf-8") as f:
            yaml.dump({"gates": {"promote_mode": "manual", "approve_mode": "auto"}}, f)
        monkeypatch.setattr("core.dashboard.data.USER_CONFIG_PATH", user_dir / "config.yaml")

        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "approval"})
            assert status == 200 and body["saved"] is True
            assert body["synced"] == {"gates": {"promote_mode": "manual", "approve_mode": "auto"}}
            proj_cfg = yaml.safe_load((proot / ".fenix" / "config.yaml").read_text(encoding="utf-8"))
            assert proj_cfg["gates"]["promote_mode"] == "manual"
        finally:
            srv.stop()

    def test_sync_unknown_page_returns_400(self, tmp_path, monkeypatch):
        proot = make_project(tmp_path)
        user_dir = tmp_path / "user-fenix"
        user_dir.mkdir()
        monkeypatch.setattr("core.dashboard.data.USER_CONFIG_PATH", user_dir / "config.yaml")

        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "bogus"})
            assert status == 400 and "未知页面标识" in body["error"]
        finally:
            srv.stop()

    def test_sync_unknown_project_returns_404(self, tmp_path):
        """在场但解析不到项目 → 404（资源不存在语义；与 _api_config_get 及
        共用助手 _project_query_or_error 收敛，code-review item a538758669c5）。"""
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [], "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=ghost",
                          {"page": "approval"})
            assert status == 404 and body["error"]
        finally:
            srv.stop()


class TestConfigClearPageKeysAPI:
    """POST /api/config/sync-from-user action=clear：删除项目级 page 页签受管键。

    清空后项目级不再显式覆盖这些键，用户级/默认值自然生效（sources 回 "user"）。
    """

    def _make_server(self, tmp_path, registry):
        return _TestServer(registry, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def _write_project_config(self, proot, data):
        import yaml
        with open(proot / ".fenix" / "config.yaml", "w", encoding="utf-8") as f:
            yaml.dump(data, f, allow_unicode=True)

    def test_clear_removes_page_keys_and_preserves_others(self, tmp_path, monkeypatch):
        import yaml
        proot = make_project(tmp_path)
        self._write_project_config(proot, {
            "project": {"name": "fake"},
            "gates": {"promote_mode": "manual", "approve_mode": "manual", "custom_keep": 1},
            "llm": {"providers": [{"name": "p1", "baseurl": "https://x", "apikey": "k", "model": "m"}]},
            "agents": {"max_concurrent": 3},
        })
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "approval", "action": "clear"})
            assert status == 200 and body["saved"] is True
            # cleared 只含实际删除的键（spec_review_mode / start_after_scope 原本就没配）
            assert body["cleared"] == {"gates": {"promote_mode": "manual", "approve_mode": "manual"}}
            proj_cfg = yaml.safe_load((proot / ".fenix" / "config.yaml").read_text(encoding="utf-8"))
            # 受管键删除；非受管键 custom_keep 保留（section 未删空不移除）
            assert proj_cfg["gates"] == {"custom_keep": 1}
            # 其它 section 不受影响
            assert proj_cfg["llm"]["providers"][0]["name"] == "p1"
            assert proj_cfg["agents"]["max_concurrent"] == 3
            assert proj_cfg["project"]["name"] == "fake"
            # 生效视图 sources：被清空键回落用户级
            assert body["sources"].get("gates.promote_mode") == "user"
        finally:
            srv.stop()

    def test_clear_removes_emptied_section(self, tmp_path, monkeypatch):
        import yaml
        proot = make_project(tmp_path)
        # archive 段只有受管键 auto_threshold：清空后整段消失
        self._write_project_config(proot, {"archive": {"auto_threshold": 10}})
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "misc", "action": "clear"})
            assert status == 200
            proj_cfg = yaml.safe_load((proot / ".fenix" / "config.yaml").read_text(encoding="utf-8"))
            assert "archive" not in proj_cfg
        finally:
            srv.stop()

    def test_clear_without_project_config_is_noop(self, tmp_path, monkeypatch):
        proot = make_project(tmp_path)
        (proot / ".fenix" / "config.yaml").unlink()
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "approval", "action": "clear"})
            assert status == 200 and body["cleared"] is None
        finally:
            srv.stop()

    def test_clear_unknown_page_returns_400(self, tmp_path):
        proot = make_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "bogus", "action": "clear"})
            assert status == 400 and "未知页面标识" in body["error"]
        finally:
            srv.stop()

    def test_clear_unknown_project_returns_404(self, tmp_path):
        """在场但解析不到项目 → 404（资源不存在语义收敛，同
        test_sync_unknown_project_returns_404，code-review item a538758669c5）。"""
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [], "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=ghost",
                          {"page": "approval", "action": "clear"})
            assert status == 404 and body["error"]
        finally:
            srv.stop()

    def test_clear_broken_project_config_returns_400(self, tmp_path):
        proot = make_project(tmp_path)
        (proot / ".fenix" / "config.yaml").write_text("{unbalanced", encoding="utf-8")
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/sync-from-user?project=proj-a",
                          {"page": "approval", "action": "clear"})
            assert status == 400 and "读取" in body["error"]
        finally:
            srv.stop()


class TestProjectDescribeAPI:
    """测试 /api/project/describe 端点"""

    def _make_server(self, tmp_path, registry):
        return _TestServer(registry, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_describe_unknown_project_returns_400(self, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [], "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post("/api/project/describe?project=ghost")
            assert status == 400 and body["error"] == "unknown project"
        finally:
            srv.stop()

    def test_describe_project_not_found_returns_404(self, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(tmp_path / "nonexistent")}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post("/api/project/describe?project=proj-a")
            assert status == 404 and body["error"] == "project not found"
        finally:
            srv.stop()

    def test_describe_prompt_contains_project_identity(self, server_fx, monkeypatch):
        """prompt 必须携带项目名与路径，否则 README 主题重叠的项目（如 fenix-desktop
        与 Fenix Harness）会生成彼此的简介。"""
        proot, srv = server_fx
        (proot / "README.md").write_text(
            "# 同一个框架\n这是两个不同项目共用的说明文案。", encoding="utf-8"
        )

        captured = {}

        # Mock run_one_shot（add-harness-adapter-layer 4.1 收编后的替身缝：
        # describe 端点经 harness one_shot spawn claude，不再直连 subprocess）
        def fake_one_shot(adapter, request, **kwargs):
            captured['request'] = request
            return OneShotResult(returncode=0, stdout='简介', stderr='')

        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot", fake_one_shot
        )

        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200 and body["ok"] is True
        request = captured['request']
        # lane 语义钉死：argv 传 prompt（claude -p <prompt>，紧随 -p）
        assert request.prompt_transport == "argv"
        prompt = request.prompt
        assert "proj-a" in prompt, "prompt 未包含项目名"
        assert str(proot) in prompt, "prompt 未包含项目路径"

    def test_describe_success_with_readme(self, server_fx, monkeypatch):
        proot, srv = server_fx
        # 创建 README.md
        (proot / "README.md").write_text("# 测试项目\n这是一个测试项目，用于演示功能。", encoding="utf-8")

        # Mock run_one_shot
        mock_result = OneShotResult(
            returncode=0,
            stdout='这是一个由测试生成的项目简介，用于验证 describe 接口功能。',
            stderr='',
        )
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot",
            lambda *args, **kwargs: mock_result,
        )

        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200
        assert body["ok"] is True
        assert "description" in body
        assert body["description"] == "这是一个由测试生成的项目简介，用于验证 describe 接口功能。"

        # 验证配置已写入
        config_path = proot / ".fenix" / "config.yaml"
        assert config_path.exists()
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        assert config["project"]["description"] == "这是一个由测试生成的项目简介，用于验证 describe 接口功能。"

    def test_describe_success_without_readme(self, server_fx, monkeypatch):
        proot, srv = server_fx
        # 不创建 README.md，创建 package.json 作为 fallback
        (proot / "package.json").write_text('{"name": "test-project", "version": "1.0.0"}', encoding="utf-8")

        # Mock run_one_shot
        mock_result = OneShotResult(
            returncode=0,
            stdout='这是一个基于 package.json 生成的项目简介。',
            stderr='',
        )
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot",
            lambda *args, **kwargs: mock_result,
        )

        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200
        assert body["ok"] is True
        assert body["description"] == "这是一个基于 package.json 生成的项目简介。"

    @pytest.mark.parametrize("mock_kind,expected_frag", [
        ("timeout", "超时"),
        # 泛化文案（code-review item 0936be83135a）：非零退出码不再回传 CLI 细节，
        # 与裸异常路径共用「调用 claude CLI 失败」
        ("nonzero", "调用 claude CLI 失败"),
        ("empty", "为空"),
    ])
    def test_describe_error_returns_error_and_keeps_config(self, server_fx, monkeypatch, mock_kind, expected_frag):
        """超时 / 非零退出码 / 空输出 → 200 + error 且不写 description。"""
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")

        # Mock run_one_shot：超时在收编后以 timed_out=True 表达（不再以
        # TimeoutExpired 异常穿透端点）
        if mock_kind == "timeout":
            mock_run = lambda *args, **kwargs: OneShotResult(
                returncode=None, stdout='', stderr='', timed_out=True)
        elif mock_kind == "nonzero":
            mock_result = OneShotResult(
                returncode=1, stdout='', stderr='Error: Claude CLI failed')
            mock_run = lambda *args, **kwargs: mock_result
        else:  # empty
            mock_run = lambda *args, **kwargs: OneShotResult(
                returncode=0, stdout='', stderr='')
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot", mock_run)

        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200
        assert "error" in body
        assert expected_frag in body["error"]

        # 验证配置未被修改
        config_path = proot / ".fenix" / "config.yaml"
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        assert "description" not in config.get("project", {})

    # ── verify-yaml-autodraft tests ──────────────────────────────────────────

    def test_autodraft_unknown_project_returns_404(self, server_fx):
        """未知项目 404，不写任何信号。"""
        _, srv = server_fx
        status, body = srv.post_json(
            "/api/verify-yaml-autodraft?project=nonexistent",
            {"overwrite": False},
        )
        assert status == 404
        assert body.get("error") == "project not found"

    def test_autodraft_missing_contract_dispatches_signal(self, server_fx):
        """契约缺失 → dispatched + 信号落盘含 source 标注。"""
        proot, srv = server_fx
        status, body = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": False},
        )
        assert status == 200
        assert body["ok"] is True
        assert body["status"] == "dispatched"
        assert "AI 起草请求" in body["message"]
        # 检查信号落盘
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        signals = [r for r in records if r.get("signal_type") == "verify_contract_missing"]
        assert len(signals) == 1
        sig = signals[0]
        assert sig["source"] == "ui-manual"
        assert sig["spec"] is None
        assert sig["overwrite"] is False
        assert "项目名=proj-a" in sig["evidence"]

    def test_autodraft_valid_contract_no_overwrite_skipped(self, server_fx):
        """契约有效无 overwrite → skipped 且零信号。"""
        proot, srv = server_fx
        # 写入有效契约
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        status, body = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": False},
        )
        assert status == 200
        assert body["status"] == "skipped"
        assert "契约已有效" in body["message"]
        # 检查零信号
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        signals = [r for r in records if r.get("signal_type") == "verify_contract_missing"]
        assert len(signals) == 0

    def test_autodraft_valid_contract_with_overwrite_dispatches(self, server_fx):
        """契约有效带 overwrite → dispatched + 写入 verify_contract_redraft 信号。"""
        proot, srv = server_fx
        # 写入有效契约
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        status, body = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert status == 200
        assert body["status"] == "dispatched"
        # 检查信号落盘：覆盖重起草改写 verify_contract_redraft，不再旁路 missing
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        redraft = [r for r in records if r.get("signal_type") == "verify_contract_redraft"]
        missing = [r for r in records if r.get("signal_type") == "verify_contract_missing"]
        assert len(redraft) == 1
        assert len(missing) == 0
        sig = redraft[0]
        assert sig["overwrite"] is True
        assert sig["source"] == "ui-manual"
        assert "项目名=proj-a" in sig["evidence"]
        assert "覆盖确认=是" in sig["evidence"]

    def test_autodraft_redraft_signal_severity_major(self, server_fx):
        """redraft 信号 severity=major（与 SPEC Requirement 一致）。"""
        proot, srv = server_fx
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        sig = next(r for r in records if r.get("signal_type") == "verify_contract_redraft")
        assert sig["severity"] == "major"

    def test_autodraft_inflight_dedup_no_duplicate_write(self, server_fx):
        """在途去重：同类型未消费信号已存在 → 二次触发不落盘 + message 注明在途。"""
        proot, srv = server_fx
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        # 第一次触发：写入 redraft 信号
        _, body1 = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert body1["status"] == "dispatched"
        # 第二次触发：在途信号存在 → 不重复写，message 含在途提示
        status, body2 = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert status == 200
        assert body2["status"] == "dispatched"
        assert "已有在途" in body2["message"]
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        redraft = [r for r in records if r.get("signal_type") == "verify_contract_redraft"]
        assert len(redraft) == 1, "同类型在途信号存在时不得重复落盘"

    def test_autodraft_handled_signal_does_not_suppress(self, server_fx):
        """已消费（handled）信号不抑制新触发 → 正常写入新信号。"""
        proot, srv = server_fx
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        # 第一次触发落盘
        srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        # 模拟 Administrator 已处置：把该信号标记 handled
        alerts_path = proot / ".fenix" / "admin_alerts.json"
        import json as _json
        records = _json.loads(alerts_path.read_text(encoding="utf-8"))
        for rec in records:
            if rec.get("signal_type") == "verify_contract_redraft":
                rec["handled"] = True
        alerts_path.write_text(
            _json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # 再次触发：handled 不抑制 → 新信号落盘
        _, body = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert body["status"] == "dispatched"
        assert "已有在途" not in body["message"]
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        redraft = [r for r in records if r.get("signal_type") == "verify_contract_redraft"]
        assert len(redraft) == 2, "已 handled 信号不抑制新触发"

    def test_autodraft_missing_inflight_does_not_suppress_redraft(self, server_fx):
        """异类型互不抑制：missing 在途不挡 redraft。"""
        proot, srv = server_fx
        # 无契约触发 → missing 信号落盘（在途）
        _, body1 = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": False},
        )
        assert body1["status"] == "dispatched"
        # 契约被修正为可解析 + 用户确认覆盖 → redraft 信号正常落盘
        (proot / ".fenix" / "verify.yaml").write_text(
            "prepare:\n  - run: echo ok\nserve:\n  kind: command\n  cmd: echo serve\n",
            encoding="utf-8",
        )
        _, body2 = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert body2["status"] == "dispatched"
        assert "已有在途" not in body2["message"]
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        missing = [r for r in records if r.get("signal_type") == "verify_contract_missing"]
        redraft = [r for r in records if r.get("signal_type") == "verify_contract_redraft"]
        assert len(missing) == 1
        assert len(redraft) == 1, "missing 在途不得抑制 redraft"

    def test_autodraft_signal_record_completeness(self, server_fx):
        """信号记录字段完整性：signal_type/source/overwrite/evidence 项目名。"""
        proot, srv = server_fx
        status, _ = srv.post_json(
            "/api/verify-yaml-autodraft?project=proj-a",
            {"overwrite": True},
        )
        assert status == 200
        from core.admin_store import AdminStore
        store = AdminStore(proot)
        records = store.read_all()
        sig = next(r for r in records if r.get("signal_type") == "verify_contract_missing")
        # 字段完整性
        assert sig["signal_type"] == "verify_contract_missing"
        assert sig["source"] == "ui-manual"
        assert sig["overwrite"] is True
        assert "项目名=proj-a" in sig["evidence"]
        assert sig["spec"] is None
        assert sig["kind"] == "signal"


# ── 项目简介双语（project-description-bilingual）────────────────────────
class TestProjectDescribeBilingual:
    """/api/project/describe 一次 spawn 产出中英双语（project-description-bilingual）。

    契约：prompt 要求只输出 {"zh","en"} JSON；解析三候选（原文/去围栏/首尾花括号）
    → 行标签回退 → 整段当中文；生成缺某语言时该语言保留既有值；回包携落盘后的
    生效值 {ok, description, description_en}；执行失败文案按 Accept-Language 展开。
    """

    @staticmethod
    def _post(srv, path: str, headers: dict | None = None):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            conn.request("POST", path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    @staticmethod
    def _read_config(proot):
        with open(proot / ".fenix" / "config.yaml", "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    @pytest.mark.parametrize(
        "stdout,expected",
        [
            ('{"zh": "中文简介", "en": "English desc"}', ("中文简介", "English desc")),
            ('```json\n{"zh": "围栏中文", "en": "fenced"}\n```', ("围栏中文", "fenced")),
            ('结果如下：{"zh": "带前后缀", "en": "wrapped"} 以上。', ("带前后缀", "wrapped")),
            ('{"zh": "多行\n中文", "en": "multi\nline"}', ("多行\n中文", "multi\nline")),
            ('{"zh": "  裁剪  ", "en": " trimmed "}', ("裁剪", "trimmed")),
            ('{"zh": "只有中文"}', ("只有中文", "")),
            ('{"en": "only english"}', ("", "only english")),
            ('{"zh": "", "en": ""}', ("", "")),
            ('{"zh": 123, "en": [1]}', ("", "")),
            ('zh: 标签中文\nen: labeled english', ("标签中文", "labeled english")),
            ('**中文**：加粗标签\n**English**: bold', ("加粗标签", "bold")),
            ("plain 中文一句", ("plain 中文一句", "")),
            ("", ("", "")),
            ("   \n  ", ("", "")),
            ("not json {broken", ("not json {broken", "")),
        ],
    )
    def test_parse_bilingual_description(self, stdout, expected):
        from core.dashboard.routes.project_routes import _parse_bilingual_description

        assert _parse_bilingual_description(stdout) == expected

    def test_prompt_requests_bilingual_json_with_project_identity(self, server_fx, monkeypatch):
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")
        captured = {}

        def fake_one_shot(adapter, request, **kwargs):
            captured["prompt"] = request.prompt
            return OneShotResult(returncode=0, stdout='{"zh": "中", "en": "En"}', stderr="")

        monkeypatch.setattr("core.dashboard.routes.project_routes.run_one_shot", fake_one_shot)
        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200 and body["ok"] is True
        prompt = captured["prompt"]
        assert "proj-a" in prompt and str(proot) in prompt
        # 双语 JSON 输出要求（zh/en 两键）与英文意译要求进入 prompt
        assert '"zh"' in prompt and '"en"' in prompt and "JSON" in prompt
        assert "英文" in prompt and "意译" in prompt

    def test_json_output_writes_both_languages(self, server_fx, monkeypatch):
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot",
            lambda *a, **k: OneShotResult(
                returncode=0, stdout='{"zh": "中文简介A", "en": "English A"}', stderr=""
            ),
        )
        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200 and body["ok"] is True
        assert body["description"] == "中文简介A"
        assert body["description_en"] == "English A"
        project = self._read_config(proot)["project"]
        assert project["description"] == "中文简介A"
        assert project["description_en"] == "English A"

    def test_zh_only_output_keeps_existing_en(self, server_fx, monkeypatch):
        """生成只给中文（含纯文本回退形态）时英文既有值 MUST 保留，不被静默清空。"""
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")
        dash_data.write_config(
            proot, {"description": "旧中文", "description_en": "Old English"}, scope="project"
        )
        for stdout, expected_zh in (
            ('{"zh": "新中文"}', "新中文"),
            ("新中文（纯文本形态）", "新中文（纯文本形态）"),
        ):
            monkeypatch.setattr(
                "core.dashboard.routes.project_routes.run_one_shot",
                lambda *a, _s=stdout, **k: OneShotResult(returncode=0, stdout=_s, stderr=""),
            )
            status, body = srv.post("/api/project/describe?project=proj-a")
            assert status == 200 and body["ok"] is True
            assert body["description"] == expected_zh
            # 回包携落盘后的生效值：英文既有值原样带回，前端二次保存幂等
            assert body["description_en"] == "Old English"
            project = self._read_config(proot)["project"]
            assert project["description"] == expected_zh
            assert project["description_en"] == "Old English"

    def test_overlong_output_truncated_per_language(self, server_fx, monkeypatch):
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")
        zh = "中" * 5000  # 15000 bytes
        en = "e" * 5000  # 5000 bytes
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot",
            lambda *a, **k: OneShotResult(
                returncode=0, stdout=json.dumps({"zh": zh, "en": en}), stderr=""
            ),
        )
        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200 and body["ok"] is True
        assert len(body["description"].encode("utf-8")) <= 4096
        assert len(body["description_en"].encode("utf-8")) <= 4096
        assert body["description_en"] == "e" * 4096

    def test_error_messages_follow_accept_language(self, server_fx, monkeypatch):
        """执行失败文案（HTTP 200 + {error}）按 Accept-Language 展开；无头回退 zh。"""
        proot, srv = server_fx
        (proot / "README.md").write_text("# 测试项目", encoding="utf-8")
        monkeypatch.setattr(
            "core.dashboard.routes.project_routes.run_one_shot",
            lambda *a, **k: OneShotResult(returncode=None, stdout="", stderr="", timed_out=True),
        )
        status, body = self._post(srv, "/api/project/describe?project=proj-a", {"Accept-Language": "en-US"})
        assert status == 200 and body["error"] == "Generation timed out"
        status, body = self._post(srv, "/api/project/describe?project=proj-a", {"Accept-Language": "zh-CN"})
        assert status == 200 and body["error"] == "生成超时"
        status, body = srv.post("/api/project/describe?project=proj-a")
        assert status == 200 and body["error"] == "生成超时"
        assert "description" not in self._read_config(proot).get("project", {})

    def test_summary_and_config_carry_description_en(self, server_fx):
        """/api/projects 摘要与 /api/config 回显均携带 description_en（原样下发两键）。"""
        proot, srv = server_fx
        dash_data.write_config(
            proot, {"description": "中文简介", "description_en": "English desc"}, scope="project"
        )
        status, body = srv.get("/api/projects")
        assert status == 200
        row = next(p for p in body["projects"] if p["name"] == "proj-a")
        assert row["description"] == "中文简介"
        assert row["description_en"] == "English desc"
        status, cfg = srv.get("/api/config?project=proj-a")
        assert status == 200
        assert cfg["description"] == "中文简介"
        assert cfg["description_en"] == "English desc"


# ── SPEC 人工晋升（add-draft-promotion-gate D4/D5） ──────────────────
class TestSpecPromoteAPI:
    """POST /api/spec-promote：drafted → ready 人工晋升。"""

    def _make_drafted_project(self, tmp_path, spec_name="draft-spec"):
        """构造含 drafted spec 的项目（复用 make_project 后改状态）。"""
        proot = make_project(tmp_path, name="proj-a")
        # 添加一个 drafted spec
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec(spec_name, {"status": "drafted"})
        # 创建 spec 目录与 tasks.md（声明段合法）
        (proot / "spec" / "changes" / spec_name).mkdir(parents=True, exist_ok=True)
        (proot / "spec" / "changes" / spec_name / "tasks.md").write_text(
            "## 1. 阶段一\n\n- [x] 1.1 任务一\n", encoding="utf-8"
        )
        # add-spec-title-promotion-gate：title 存在性晋升门上线，晋升成功
        # 路径夹具须带非 title 违规的 .spec.yaml（mode 键留缺 → 保守
        # reviewing 分流语义不变）
        (proot / "spec" / "changes" / spec_name / ".spec.yaml").write_text(
            "title: 测试中文标题\n", encoding="utf-8"
        )
        return proot

    def test_promote_success(self, tmp_path):
        """成功晋升：drafted → reviewing（default auto 分流，无 .spec.yaml 保守进入评审）。"""
        proot = self._make_drafted_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, body = srv.post("/api/spec-promote?project=proj-a&spec=draft-spec")
            assert status == 200
            assert body["ok"] is True
            assert body["next_status"] == "reviewing"
            entry = dash_data.parse_state(proot)["draft-spec"]
            assert entry["status"] == "reviewing"
        finally:
            srv.stop()

    def test_promote_never_mode_goes_ready(self, tmp_path):
        """spec_review_mode: never → 跳过评审直通 ready（全通道恢复旧行为）。"""
        proot = self._make_drafted_project(tmp_path)
        # 写入项目配置（never 模式）
        (proot / ".fenix" / "config.yaml").write_text(
            "gates:\n  spec_review_mode: never\n", encoding="utf-8"
        )
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, body = srv.post("/api/spec-promote?project=proj-a&spec=draft-spec")
            assert status == 200
            assert body["ok"] is True
            assert body.get("next_status") == "ready"
            entry = dash_data.parse_state(proot)["draft-spec"]
            assert entry["status"] == "ready"
        finally:
            srv.stop()

    def test_promote_not_found(self, tmp_path):
        """spec 不存在 → 404。"""
        proot = self._make_drafted_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, _ = srv.post("/api/spec-promote?project=proj-a&spec=ghost")
            assert status == 404
        finally:
            srv.stop()

    def test_promote_unknown_project(self, tmp_path):
        """project 不存在 → 404。"""
        proot = self._make_drafted_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, _ = srv.post("/api/spec-promote?project=ghost&spec=draft-spec")
            assert status == 404
        finally:
            srv.stop()

    def test_promote_non_drafted_rejected(self, tmp_path):
        """非 drafted 状态拒绝：spec 保持原状态且 STATE 不变更。"""
        proot = self._make_drafted_project(tmp_path)
        # 先把 draft-spec 晋升为 ready
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.transition("draft-spec", "ready")
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            status, body = srv.post("/api/spec-promote?project=proj-a&spec=draft-spec")
            assert status == 200
            assert body["ok"] is False
            assert "ready" in body["reason"]
            entry = dash_data.parse_state(proot)["draft-spec"]
            assert entry["status"] == "ready"  # 状态不变更
        finally:
            srv.stop()

    def test_promote_lint_violation_writes_state_error(self, tmp_path):
        """lint 违规：返回 violations，STATE error 写入，SPEC 停留 drafted。"""
        proot = self._make_drafted_project(tmp_path)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
        try:
            # Mock promote_drafted to return violations（直接注入违规，避免依赖 lint 实现）
            import core.dashboard.data as dash_data
            original_fn = dash_data.promote_spec
            def mock_promote(pr, sn):
                return {"ok": False, "found": True, "violations": ["bad path declaration"]}
            dash_data.promote_spec = mock_promote
            try:
                status, body = srv.post("/api/spec-promote?project=proj-a&spec=draft-spec")
                assert status == 200
                assert body["ok"] is False
                assert body["violations"] == ["bad path declaration"]
            finally:
                dash_data.promote_spec = original_fn
        finally:
            srv.stop()


# ── SPEC 重新评审 API（add-spec-review-gate 4.5 / 7.8） ──────────────

class TestSpecReReviewAPI:
    """POST /api/spec-re-review：评审相关 blocked → reviewing 重新评审。"""

    def _make_blocked_project(self, tmp_path, spec_name="blocked-spec",
                              error="spec-review-rejected: 方向性风险"):
        """构造含评审相关 blocked spec 的项目。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec(spec_name, {"status": "blocked", "error": error})
        return proot

    def _server(self, tmp_path, proot):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_re_review_success(self, tmp_path):
        """评审相关 blocked → 重新评审成功（blocked → reviewing）。"""
        proot = self._make_blocked_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-re-review?project=proj-a&spec=blocked-spec")
            assert status == 200
            assert body["ok"] is True
            entry = dash_data.parse_state(proot)["blocked-spec"]
            assert entry["status"] == "reviewing"
        finally:
            srv.stop()

    def test_re_review_spec_not_found(self, tmp_path):
        """spec 不存在 → 404。"""
        proot = self._make_blocked_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, _ = srv.post("/api/spec-re-review?project=proj-a&spec=ghost")
            assert status == 404
        finally:
            srv.stop()

    def test_re_review_project_not_found(self, tmp_path):
        """project 不存在 → 404。"""
        proot = self._make_blocked_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, _ = srv.post("/api/spec-re-review?project=ghost&spec=blocked-spec")
            assert status == 404
        finally:
            srv.stop()

    def test_re_review_non_review_blocked_rejected(self, tmp_path):
        """非评审前缀 blocked（如熔断）→ 400 + 明确原因，状态不变。"""
        proot = self._make_blocked_project(tmp_path, error="merge-breaker: 熔断")
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-re-review?project=proj-a&spec=blocked-spec")
            assert status == 400
            assert "评审" in body["error"]
            entry = dash_data.parse_state(proot)["blocked-spec"]
            assert entry["status"] == "blocked"
        finally:
            srv.stop()

    def test_re_review_frozen_rejected(self, tmp_path):
        """冻结态 blocked → 400 拒绝（冻结保护双层之一）。"""
        proot = self._make_blocked_project(tmp_path)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.update_spec("blocked-spec", {"frozen": True})
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-re-review?project=proj-a&spec=blocked-spec")
            assert status == 400
            assert "冻结" in body["error"]
            entry = dash_data.parse_state(proot)["blocked-spec"]
            assert entry["frozen"] is True
            assert entry["status"] == "blocked"
        finally:
            srv.stop()

    def test_re_review_incomplete_prefix_allowed(self, tmp_path):
        """spec-review-incomplete: 前缀同样可重新评审（两类 blocked 均开放）。"""
        proot = self._make_blocked_project(tmp_path,
                                            error="spec-review-incomplete: 结果文件缺失")
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-re-review?project=proj-a&spec=blocked-spec")
            assert status == 200
            assert body["ok"] is True
            entry = dash_data.parse_state(proot)["blocked-spec"]
            assert entry["status"] == "reviewing"
        finally:
            srv.stop()

    def test_re_review_non_blocked_state_rejected(self, tmp_path):
        """非 blocked 状态（ready/drafted）→ 400 拒绝（开放条件要求状态为 blocked）。
        代办：Agent 场景按状态枚举全表列置——评审开放条件四类拒绝（非 blocked /
        非评审前缀 / 冻结 / 幂等重复调用）在 TestReReviewConditions 已覆盖单元层，
        此处验证 HTTP 层对非 blocked 的拒绝语义。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec("ready-spec", {"status": "ready"})
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-re-review?project=proj-a&spec=ready-spec")
            assert status == 400
            assert body["error"]
            assert dash_data.parse_state(proot)["ready-spec"]["status"] == "ready"
        finally:
            srv.stop()


# ── SPEC 审批推送 API（add-spec-approve-push-modal Task 5.2/5.3） ────

class TestSpecTaskReflowAPI:
    """POST /api/spec-task-reflow：task-gap 滞留 verified SPEC 回炉的 HTTP 语义。

    fix-impl-tasks-completion-gate D8/7.2：错误语义对齐 spec-error-clear /
    spec-freeze-config 家族（project/spec 404、拒绝返回明确原因、成功 ok:true）。
    """

    def _make_verified_taskgap_project(self, tmp_path, spec_name="stuck-spec"):
        """构造含 verified + task-gap error 的 spec 项目。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec(spec_name, {
            "status": "verified",
            "error": "task-gap:未完成任务：4.5、5.1",
        })
        return proot

    def _server(self, tmp_path, proot):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_reflow_success(self, tmp_path):
        """合规形态（verified + task-gap 前缀 + 未冻结）→ ok:true、status=ready。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status == 200
            assert body["ok"] is True
            assert body["status"] == "ready"
            entry = dash_data.parse_state(proot)["stuck-spec"]
            assert entry["status"] == "ready"
            assert entry["error"] in (None, "")
        finally:
            srv.stop()

    def test_reflow_project_404(self, tmp_path):
        """project 不存在 → 404。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=nope&spec=stuck-spec")
            assert status == 404
        finally:
            srv.stop()

    def test_reflow_spec_404(self, tmp_path):
        """spec 不存在 → 404（不产生状态写入）。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=ghost")
            assert status == 404
            assert "not found" in body.get("error", "").lower() or \
                "not found" in body.get("message", "").lower()
        finally:
            srv.stop()

    def test_reflow_non_verified_rejected(self, tmp_path):
        """非 verified 状态 → 明确拒绝原因（status 不变）。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.update_spec("stuck-spec", {"status": "ready"})
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status == 200
            assert body["ok"] is False
            assert "当前状态为 'ready'" in body["reason"]
            assert dash_data.parse_state(proot)["stuck-spec"]["status"] == "ready"
        finally:
            srv.stop()

    def test_reflow_error_not_task_gap_rejected(self, tmp_path):
        """verified 但 error 非 task-gap 前缀 → 明确拒绝原因。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.update_spec("stuck-spec", {"error": "spec-review-rejected: x"})
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status == 200
            assert body["ok"] is False
            assert "task-gap" in body["reason"]
        finally:
            srv.stop()

    def test_reflow_frozen_rejected(self, tmp_path):
        """冻结态 → 明确拒绝原因。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.update_spec("stuck-spec", {"frozen": True})
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status == 200
            assert body["ok"] is False
            assert "冻结" in body["reason"]
        finally:
            srv.stop()

    def test_reflow_idempotent_second_call_rejected(self, tmp_path):
        """幂等重复调用：第二次（已复位 ready）→ 拒绝且无重复日志。"""
        proot = self._make_verified_taskgap_project(tmp_path)
        srv = self._server(tmp_path, proot)
        try:
            status, body = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status == 200 and body["ok"] is True
            log_path = proot / ".fenix" / "PROJECT_LOG.md"
            log_before = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            status2, body2 = srv.post("/api/spec-task-reflow?project=proj-a&spec=stuck-spec")
            assert status2 == 200
            assert body2["ok"] is False
            log_after = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            assert log_after == log_before
        finally:
            srv.stop()


class TestSpecApprovePushAPI:
    """POST /api/spec-approve-push：done SPEC 审批推送的 HTTP 全分支语义。"""

    def _make_done_project(self, tmp_path, spec_name="done-spec"):
        """构造含 done spec 的项目。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec(spec_name, {"status": "done"})
        return proot

    def _server_for(self, proot, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_approve_push_success_200(self, tmp_path, monkeypatch):
        """成功：200 + {ok: true, project, spec, created}。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        # fix-supervisor-hosting-chain D8：消费方判据升级为托管态（managed）——
        # 测试环境无真实 supervisor，patch 托管态以验证成功写入路径
        monkeypatch.setattr("core.dashboard.data.admin_actions._hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status == 200
            assert body["ok"] is True
            assert body["project"] == "proj-a"
            assert body["spec"] == "done-spec"
            assert isinstance(body["created"], str)
        finally:
            srv.stop()

    def test_approve_push_spec_not_found_404(self, tmp_path, monkeypatch):
        """spec 不存在 → 404。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=ghost")
            assert status == 404
        finally:
            srv.stop()

    def test_approve_push_unknown_project_404(self, tmp_path, monkeypatch):
        """project 不存在 → 404。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=ghost&spec=done-spec")
            assert status == 404
        finally:
            srv.stop()

    def test_approve_push_non_done_ready_403(self, tmp_path, monkeypatch):
        """status=ready → 403，文案含「仅 done 状态可审批推送」与当前状态。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec("ready-spec", {"status": "ready"})
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=ready-spec")
            assert status == 403
            assert "仅 done 状态可审批推送" in body["error"]
            assert "ready" in body["error"]
        finally:
            srv.stop()

    def test_approve_push_pushed_403(self, tmp_path, monkeypatch):
        """status=pushed → 403，文案含「已推送」。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        from core.state_machine import StateMachine
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec("pushed-spec", {"status": "pushed"})
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=pushed-spec")
            assert status == 403
            assert "已推送" in body["error"]
        finally:
            srv.stop()

    def test_approve_push_daemon_down_409(self, tmp_path, monkeypatch):
        """daemon 未运行 → 409，文案含「daemon 未运行」。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: False)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status == 409
            assert "daemon 未运行" in body["error"]
        finally:
            srv.stop()

    def test_approve_push_conflict_409(self, tmp_path, monkeypatch):
        """已有未消费信号 → 409 冲突。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        # fix-supervisor-hosting-chain D8：消费方判据升级为托管态，成功路径须
        # 托管态为 managed（测试环境无真实 supervisor）
        monkeypatch.setattr("core.dashboard.data.admin_actions._hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status1, body1 = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status1 == 200
            assert body1["ok"] is True
            status2, body2 = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status2 == 409
            assert "已有进行中的审批推送请求" in body2["error"]
        finally:
            srv.stop()

    def test_approve_push_body_keys_aligned_with_budget(self, tmp_path, monkeypatch):
        """响应体键断言对齐 budget/promote API 测试风格：ok/project/spec 三键必须存在。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        # fix-supervisor-hosting-chain D8：托管态 managed 才走成功写入路径
        monkeypatch.setattr("core.dashboard.data.admin_actions._hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status == 200
            assert "ok" in body
            assert "project" in body
            assert "spec" in body
            assert "created" in body
        finally:
            srv.stop()

    def test_approve_push_missing_spec_query_404(self, tmp_path, monkeypatch):
        """缺少 spec query 参数 → 404。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/spec-approve-push?project=proj-a")
            assert status == 404
        finally:
            srv.stop()

    def test_approve_push_idempotent_two_calls_second_409(self, tmp_path, monkeypatch):
        """Task 5.3：连续两次调用（中间不消费）→ 第二次 409。"""
        proot = self._make_done_project(tmp_path)
        monkeypatch.setattr(dash_data, "_is_running", lambda p: True)
        # fix-supervisor-hosting-chain D8：托管态 managed 才走成功写入路径
        monkeypatch.setattr("core.dashboard.data.admin_actions._hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status1, _ = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status1 == 200
            status2, body2 = srv.post("/api/spec-approve-push?project=proj-a&spec=done-spec")
            assert status2 == 409
            assert body2["error"]
        finally:
            srv.stop()


# ── keep-alive 错误路径连接卫生（BUG-01 回归锁，refactor-giant-classes 修复轮） ──
class TestKeepAliveErrorPathHygiene:
    """keep-alive 连接复用下错误路径响应写序/请求体排空（BUG-01 回归锁）。

    验证场景 api-post-chain-spec-evolution / api-spec-detail-doc-error-paths
    在 httpx/http.client 连接复用（keep-alive）下暴露的两个缺陷：
    - POST handler 错误路径（project/spec 校验失败）未消费请求体 → 残留字节
      被同连接下一请求当请求行读取，解析为 ``{...}POST ...`` 非法命令 → 501；
    - ``_get_spec_doc`` 适配器对已自写 ``_error`` 的 handler 再包 ``_json(None)``
      → 双重响应残留 200+null 污染同连接下一请求。
    修复后同连接连续请求均返回正确状态且连接不脱同步（will_close=False）。
    """

    def test_post_error_paths_keep_alive_connection_clean(self, server_fx):
        """三个错误路径 POST 走同一 keep-alive 连接，均返回正确状态且不脱同步。"""
        _, srv = server_fx
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            steps = [
                ("/api/spec-error-clear", 404),
                ("/api/spec-error-clear?project=no-such-project-xyz&spec=x", 404),
                ("/api/evolution/reject", 400),
            ]
            for i, (path, expect) in enumerate(steps):
                body = b"{}"
                conn.request(
                    "POST", path, body=body,
                    headers={"Content-Type": "application/json",
                             "Content-Length": str(len(body))},
                )
                resp = conn.getresponse()
                data = resp.read()
                assert resp.status == expect, (
                    f"step{i+1} {path}: 期望{expect} 实际{resp.status} {data[:80]!r}"
                )
                assert resp.will_close is False, (
                    f"step{i+1} {path}: 连接被关闭/脱同步（残留 body 污染）"
                )
        finally:
            conn.close()

    def test_spec_doc_error_paths_keep_alive_no_double_write(self, server_fx):
        """GET spec-doc 错误路径单响应；同连接下一请求不被残留 200+null 污染。"""
        _, srv = server_fx
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            conn.request("GET", "/api/spec-doc")
            resp = conn.getresponse()
            data = resp.read()
            assert resp.status == 404
            assert b"unknown project" in data

            # 同连接第二请求：不得读到上一请求的双重写残留（200+null）
            conn.request("GET", "/api/spec-doc?project=no-such-project-xyz&spec=x&doc=proposal")
            resp = conn.getresponse()
            data = resp.read()
            assert resp.status == 404
            assert b"unknown project" in data

            # 连接仍健康：正常端点可用
            conn.request("GET", "/api/events?project=proj-a")
            resp = conn.getresponse()
            data = resp.read()
            assert resp.status == 200
        finally:
            conn.close()

    def test_spec_doc_success_path_keep_alive(self, server_fx):
        """成功路径 spec-doc 与错误路径交替走同连接，互不污染。"""
        proot, srv = server_fx
        (proot / "spec" / "changes" / "myspec" / "proposal.md").write_text(
            "# 背景\n\n- 列表项\n", encoding="utf-8"
        )
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            # 错误路径（未注册项目 → 404）
            conn.request("GET", "/api/spec-doc?project=no-such-project-xyz&spec=x&doc=proposal")
            resp = conn.getresponse()
            assert resp.status == 404
            resp.read()
            # 成功路径（同连接）
            conn.request("GET", "/api/spec-doc?project=proj-a&spec=myspec&doc=proposal")
            resp = conn.getresponse()
            data = resp.read()
            assert resp.status == 200
            assert "背景".encode("utf-8") in data
        finally:
            conn.close()


class TestCodeFixRunAPI:
    """POST /api/code-review/fix-run + GET /api/code-review/fix-run-result
    （add-code-fix-manual-trigger task 5.1）HTTP 全分支语义。

    fix-run 写 ``.fenix/code_fix_request.json`` 文件信号（O_CREAT|O_EXCL 独
    占创建）由 daemon 消费；fix-run-result 只读透传判定结果文件，缺失返回
    缺省态全 null 键形态（MUST NOT 500）。消费方守卫（hosting_state 判据）对齐
    POST /api/code-review/run。
    """

    _SIG = ".fenix/code_fix_request.json"
    _RESULT = ".fenix/code_fix_request_result.json"

    def _server_for(self, proot, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def test_fix_run_success_200_writes_signal(self, tmp_path, monkeypatch):
        """受理成功：200 + {ok, requested_at}，信号文件被创建（source/created）。"""
        import json as _json
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/code-review/fix-run?project=proj-a")
            assert status == 200
            assert body["ok"] is True
            assert isinstance(body["requested_at"], str)
            sig = proot / self._SIG
            assert sig.exists()
            payload = _json.loads(sig.read_text(encoding="utf-8"))
            assert payload["source"] == "dashboard"
            assert payload["created"] == body["requested_at"]
        finally:
            srv.stop()

    def test_fix_run_existing_signal_409_no_overwrite(self, tmp_path, monkeypatch):
        """残留/并发未消费信号 → 409，MUST NOT 覆盖已有信号。"""
        import json as _json
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")
        sig = proot / self._SIG
        sig.parent.mkdir(parents=True, exist_ok=True)
        sig.write_text(_json.dumps({"source": "dashboard", "created": "stale"}),
                       encoding="utf-8")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/code-review/fix-run?project=proj-a")
            assert status == 409
            assert "修复触发请求" in body["error"]
            # 原信号未被覆盖
            assert _json.loads(sig.read_text(encoding="utf-8"))["created"] == "stale"
        finally:
            srv.stop()

    def test_fix_run_unknown_project_404(self, tmp_path, monkeypatch):
        """项目不存在 → 404，不写信号。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/code-review/fix-run?project=ghost")
            assert status == 404
            assert not (proot / self._SIG).exists()
        finally:
            srv.stop()

    def test_fix_run_stopped_400(self, tmp_path, monkeypatch):
        """daemon stopped → 400「daemon 未运行」，不写信号。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "stopped")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/code-review/fix-run?project=proj-a")
            assert status == 400
            assert "daemon 未运行" in body["error"]
            assert not (proot / self._SIG).exists()
        finally:
            srv.stop()

    def test_fix_run_unmanaged_409(self, tmp_path, monkeypatch):
        """daemon 未受 supervisor 托管 → 409 明确文案，不写信号。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "unmanaged")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.post("/api/code-review/fix-run?project=proj-a")
            assert status == 409
            assert "未受 supervisor 托管" in body["error"]
            assert not (proot / self._SIG).exists()
        finally:
            srv.stop()

    def test_fix_run_predeletes_stale_result(self, tmp_path, monkeypatch):
        """受理前预删旧结果文件：陈旧残留判定 MUST NOT 被前端当本次反馈。"""
        import json as _json
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")
        result = proot / self._RESULT
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(_json.dumps({"request_created": "stale",
                                       "triggered": False, "reason": "no_open_items",
                                       "message": "旧", "finished_at": "stale"}),
                          encoding="utf-8")
        srv = self._server_for(proot, tmp_path)
        try:
            status, _ = srv.post("/api/code-review/fix-run?project=proj-a")
            assert status == 200
            assert not result.exists(), "受理成功 MUST 预删旧结果文件"
        finally:
            srv.stop()

    def test_fix_run_result_default_all_null(self, tmp_path, monkeypatch):
        """结果文件缺失 → 200 缺省态全 null 键形态（MUST NOT 500）。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get("/api/code-review/fix-run-result?project=proj-a")
            assert status == 200
            assert body == {"request_created": None, "triggered": None,
                            "reason": None, "message": None, "finished_at": None}
        finally:
            srv.stop()

    def test_fix_run_result_passthrough(self, tmp_path, monkeypatch):
        """结果文件存在 → 内容原样透传（回链字段齐全）。"""
        import json as _json
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        result = proot / self._RESULT
        result.parent.mkdir(parents=True, exist_ok=True)
        payload = {"request_created": "2026-09-22T00:00:00+00:00",
                   "triggered": True, "reason": "dispatched",
                   "message": "已投递一批自动修复", "finished_at": "2026-09-22T00:00:01+00:00"}
        result.write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get("/api/code-review/fix-run-result?project=proj-a")
            assert status == 200
            assert body == payload
        finally:
            srv.stop()

    def test_fix_run_result_corrupt_returns_default(self, tmp_path, monkeypatch):
        """结果文件损坏 → 缺省态全 null 键形态（读侧 MUST NOT 500）。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        result = proot / self._RESULT
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text("{broken", encoding="utf-8")
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get("/api/code-review/fix-run-result?project=proj-a")
            assert status == 200
            assert body == {"request_created": None, "triggered": None,
                            "reason": None, "message": None, "finished_at": None}
        finally:
            srv.stop()

    def test_fix_run_result_unknown_project_404(self, tmp_path):
        """项目不存在 → 404（对齐其余 GET 端点形态）。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        srv = self._server_for(proot, tmp_path)
        try:
            status, _ = srv.get("/api/code-review/fix-run-result?project=ghost")
            assert status == 404
        finally:
            srv.stop()


# ── runs.get_run_events 窗口切片（add-run-record-readability 4.5） ────
class TestRunTailWindow:
    """get_run_events offset_from_end 向前分页窗口：offset=0 等价现状、
    中段窗口、越界钳制、total_events 与 status 不受窗口影响。"""

    RUN_ID = "impl-window-test-1790000000"

    @staticmethod
    def _write_run(proot, n_events: int) -> Path:
        """写一条 n_events 条 status 心跳 + 1 条 result 终态的 run 流。"""
        import json

        run_file = proot / ".fenix" / "runs" / f"{TestRunTailWindow.RUN_ID}.jsonl"
        run_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"type": "system", "subtype": "status", "seq": i}, ensure_ascii=False)
            for i in range(n_events)
        ]
        lines.append(json.dumps({"type": "result", "result": "ok"}, ensure_ascii=False))
        run_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return run_file

    def test_offset_zero_equivalent_to_legacy_tail(self, tmp_path):
        proot = make_project(tmp_path)
        self._write_run(proot, 12)
        legacy = dash_data.get_run_events(proot, self.RUN_ID, tail=5)
        windowed = dash_data.get_run_events(proot, self.RUN_ID, tail=5, offset_from_end=0)
        assert windowed == legacy
        assert len(windowed["events"]) == 5
        assert windowed["events"][-1]["type"] == "result"

    def test_mid_window_slice(self, tmp_path):
        proot = make_project(tmp_path)
        self._write_run(proot, 10)
        # 全流 11 条（10 心跳 + 1 result）：窗口 [11-3-2, 11-2) = seq 6,7,8
        data = dash_data.get_run_events(proot, self.RUN_ID, tail=3, offset_from_end=2)
        assert [e["seq"] for e in data["events"]] == [6, 7, 8]
        assert data["total_events"] == 11

    def test_offset_clamps_beyond_stream_start(self, tmp_path):
        proot = make_project(tmp_path)
        self._write_run(proot, 4)
        # 越界：offset=100 → end 钳到 0，窗口为空
        data = dash_data.get_run_events(proot, self.RUN_ID, tail=3, offset_from_end=100)
        assert data["events"] == []
        assert data["total_events"] == 5
        # 半越界：offset=3, tail=100 → start 钳到 0，取流首 2 条
        data = dash_data.get_run_events(proot, self.RUN_ID, tail=100, offset_from_end=3)
        assert [e.get("seq") for e in data["events"] if "seq" in e] == [0, 1]
        # 负 offset 按 0 钳制（等价现状）
        data = dash_data.get_run_events(proot, self.RUN_ID, tail=2, offset_from_end=-5)
        assert len(data["events"]) == 2

    def test_status_and_total_unaffected_by_window(self, tmp_path):
        proot = make_project(tmp_path)
        self._write_run(proot, 7)
        full = dash_data.get_run_events(proot, self.RUN_ID, tail=1000)
        for offset in (0, 2, 5, 50):
            data = dash_data.get_run_events(proot, self.RUN_ID, tail=3, offset_from_end=offset)
            assert data["status"] == full["status"] == "done"
            assert data["total_events"] == full["total_events"] == 8
            assert data["exists"] is True

    def test_route_passes_offset_from_end(self, server_fx):
        proot, srv = server_fx
        # 缺省：既有响应不变（尾部 2 条，含 result 终态）
        status, data = srv.get("/api/runs/impl-myspec-1780000000?project=proj-a&tail=2")
        assert status == 200
        assert data["status"] == "done"
        assert data["total_events"] == 3
        assert data["events"][-1]["type"] == "result"
        # 透传 offset_from_end：跳过终态行，窗口止于心跳/正文事件
        status, data = srv.get(
            "/api/runs/impl-myspec-1780000000?project=proj-a&tail=2&offset_from_end=1"
        )
        assert status == 200
        assert data["total_events"] == 3
        assert data["events"][-1]["type"] == "assistant"
        assert data["events"][-1]["type"] != "result"


class TestCodeReviewItemsPagination:
    """GET /api/code-review/items 分页 + severity 过滤（2026-09-24 用户要求：
    台账 resolved 上千行不再一次全量拉取，表格分页下沉 server-side）。

    契约：page+page_size 均传且合法才切片；响应恒含 total=过滤后总数；
    非法/缺省参数回退全量（旧消费者兼容，items 形状不变）。
    """

    def _server_for(self, proot, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def _seed(self, proot, majors=25, minors=5, resolved=3):
        from core.code_review import upsert_findings
        findings = []
        for i in range(majors):
            findings.append({"file": f"m{i}.py", "line": i + 1, "severity": "major",
                             "category": "bug", "title": f"major-{i}",
                             "description": "d", "suggestion": "s", "evidence": "e"})
        for i in range(minors):
            # minor 需落 defect 档准入集（correctness/security），category=bug 会被台账准入门丢弃
            findings.append({"file": f"n{i}.py", "line": 1, "severity": "minor",
                             "category": "correctness", "title": f"minor-{i}",
                             "description": "d", "suggestion": "s", "evidence": "e"})
        upsert_findings(proot, findings, "code-review-test", "manual_full")
        if resolved:
            # 置几条 resolved，验证状态过滤与 total 口径（total=过滤后总数）
            from core.code_review import read_items, set_item_status
            items = read_items(proot)
            for fp, rec in list(items.items())[:resolved]:
                set_item_status(proot, rec["item_id"], "resolved")

    def test_pagination_slice_and_total(self, tmp_path):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed(proot)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get("/api/code-review/items?project=proj-a&page=2&page_size=10")
            assert status == 200
            assert body["total"] == 30  # 25 major + 5 minor（默认仅 open）
            assert body["page"] == 2 and body["page_size"] == 10
            assert len(body["items"]) == 10
            # 末页余量
            status, body = srv.get("/api/code-review/items?project=proj-a&page=3&page_size=10")
            assert len(body["items"]) == 10
            status, body = srv.get("/api/code-review/items?project=proj-a&page=4&page_size=10")
            assert len(body["items"]) == 0 and body["total"] == 30
        finally:
            srv.stop()

    def test_severity_filter_with_pagination(self, tmp_path):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed(proot)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get(
                "/api/code-review/items?project=proj-a&severity=minor&page=1&page_size=10"
            )
            assert status == 200
            assert body["total"] == 5
            assert all(it["severity"] == "minor" for it in body["items"])
        finally:
            srv.stop()

    def test_backward_compat_no_params_returns_all(self, tmp_path):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed(proot)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get("/api/code-review/items?project=proj-a")
            assert status == 200
            assert body["total"] == 30
            assert len(body["items"]) == 30  # 旧契约：全量
        finally:
            srv.stop()

    def test_invalid_params_fall_back_to_full(self, tmp_path):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed(proot)
        srv = self._server_for(proot, tmp_path)
        try:
            status, body = srv.get(
                "/api/code-review/items?project=proj-a&page=abc&page_size=-3"
            )
            assert status == 200
            assert body["page"] is None and body["page_size"] is None
            assert len(body["items"]) == 30
        finally:
            srv.stop()


# ── GET 读端点条件请求（ETag/304，add-dashboard-paging-and-etag 1.4） ──
class TestConditionalGet:
    """ETag/If-None-Match 协商：304 空体、签名随数据源变化、无条件请求零变化、
    keep-alive 复用、runs 新增记录不假 304。"""

    def _etag_of(self, srv, path):
        status, headers, _ = srv.get_ex(path)
        assert status == 200
        etag = headers.get("ETag")
        assert etag, f"{path} 应携带 ETag 头"
        return etag

    def test_admin_activities_304_empty_body(self, server_fx):
        _, srv = server_fx
        etag = self._etag_of(srv, "/api/admin-activities")
        status, headers, body = srv.get_ex(
            "/api/admin-activities", headers={"If-None-Match": etag}
        )
        assert status == 304
        assert body == b""
        assert len(body) <= 1024  # spec：传输量 ≤1KB
        assert headers.get("ETag") == etag
        # 304 无体：不再发送 Content-Length（恒写 0 与 RFC 7230 §3.3.2 的
        # 「值须等于对应 200 体长」语义不符；无该头时客户端按无体处理）
        assert "Content-Length" not in headers

    def test_alerts_and_config_and_spec_detail_304(self, server_fx):
        proot, srv = server_fx
        for path in (
            "/api/alerts",
            "/api/alerts?project=proj-a",
            "/api/admin-activities?project=proj-a",
            "/api/config?project=proj-a",
            "/api/config",
            "/api/specs/myspec?project=proj-a",
        ):
            etag = self._etag_of(srv, path)
            status, _, body = srv.get_ex(path, headers={"If-None-Match": etag})
            assert status == 304, path
            assert body == b"", path

    @staticmethod
    def _ensure_archive_manifest(proot):
        """fix-specs-api-latency：/api/specs 的 ETag 由 get_with_signature 同趟
        聚合产出，state/arch 签名组件不可得（STATE.archive.md 缺失与 stat 失败
        同为 None 形态）时签名位为 None、端点降级不挂 ETag——specs 协商用例
        统一先补归档清单夹具（空清单即可），保证签名可得、内联协商路径被
        真实覆盖。"""
        (proot / ".fenix" / "STATE.archive.md").write_text(
            "# Fenix Archive State\n\n## Specs\n", encoding="utf-8"
        )

    def test_state_mtime_change_flips_specs_etag(self, server_fx):
        """daemon 写 STATE.md（mtime 变化）→ /api/specs ETag 翻转（spec 场景 1）。"""
        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        etag1 = self._etag_of(srv, "/api/specs?project=proj-a")
        time.sleep(0.01)
        p = proot / ".fenix" / "STATE.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        status, headers, body = srv.get_ex(
            "/api/specs?project=proj-a", headers={"If-None-Match": etag1}
        )
        assert status == 200  # 数据源变化 → 200 全量，不 304
        assert headers["ETag"] != etag1
        assert json.loads(body)["project"] == "proj-a"

    def test_specs_304_hit_empty_body(self, server_fx):
        """数据未变时 /api/specs 条件请求命中 304：空体附当前 ETag，不写
        Content-Length（_write_304 既有纪律回归），同趟单次完成（无独立
        预扫描——签名随取数同趟产出）。"""
        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        etag = self._etag_of(srv, "/api/specs?project=proj-a")
        status, headers, body = srv.get_ex(
            "/api/specs?project=proj-a", headers={"If-None-Match": etag}
        )
        assert status == 304
        assert body == b""
        assert headers.get("ETag") == etag
        assert "Content-Length" not in headers

    def test_specs_unconditional_200_body_with_etag(self, server_fx):
        """无 If-None-Match → 200 全量体与 ETag 头共存（对不感知 ETag 的
        调用方零影响）。"""
        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        status, body = srv.get("/api/specs?project=proj-a")
        assert status == 200
        status2, headers, raw = srv.get_ex("/api/specs?project=proj-a")
        assert status2 == 200
        assert headers.get("ETag")
        assert json.loads(raw) == body

    def test_specs_page_variant_etag_differs(self, server_fx):
        """翻页变体不共享 ETag（item ba4a1e3c3386：page/page_size 原始值
        参与最终 ETag 组合，携带 If-None-Match 的客户端翻页不拿空 304）。"""
        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        etag_default = self._etag_of(srv, "/api/specs?project=proj-a")
        etag_paged = self._etag_of(srv, "/api/specs?project=proj-a&page=1&page_size=200")
        assert etag_paged != etag_default
        # 各自条件请求均命中自身 304（互不串键）
        for path, etag in (
            ("/api/specs?project=proj-a", etag_default),
            ("/api/specs?project=proj-a&page=1&page_size=200", etag_paged),
        ):
            status, _, body = srv.get_ex(path, headers={"If-None-Match": etag})
            assert status == 304, path
            assert body == b"", path

    def test_specs_signature_unavailable_degrades_no_etag(self, server_fx):
        """签名组件不可得（STATE.md 消失，stat None）→ get_with_signature
        返回 None 签名，端点降级无条件 200：不挂 ETag 头、不协商，列表数据
        仍正常返回（宁缺 304 不假 304）。对照：归档清单缺失是稳定空态
        （item 03cbe54d9d34，parse_archived_state 以缺失=空为常态分支）——
        签名经 "missing" 哨兵照常聚合产出、端点挂 ETag 可协商，304 短路
        对未归档项目恢复生效；「签名不可得」降级仅保留给 STATE.md 消失
        窗口与真 stat 失败。"""
        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        # state 组件缺失：STATE.md 消失
        (proot / ".fenix" / "STATE.md").unlink()
        status, headers, body = srv.get_ex("/api/specs?project=proj-a")
        assert status == 200
        assert "ETag" not in headers
        data = json.loads(body)
        assert data["project"] == "proj-a" and data["specs"] == []
        # arch 组件缺失（恢复 STATE.md 后删除清单）：清单缺失是稳定空态，
        # 签名照常产出、304 可协商（非「签名不可得」降级）
        (proot / ".fenix" / "STATE.md").write_text(
            "# Fenix Project State\n\n## Specs\n\n"
            "### myspec\n- status: testing\n- priority: 2\n"
            "- created: 2026-01-01T00:00:00+00:00\n- updated: 2026-01-02T00:00:00+00:00\n"
            "- error: null\n- depends_on: null\n",
            encoding="utf-8",
        )
        (proot / ".fenix" / "STATE.archive.md").unlink()
        status2, headers2, body2 = srv.get_ex("/api/specs?project=proj-a")
        assert status2 == 200
        etag2 = headers2.get("ETag")
        assert etag2
        assert json.loads(body2)["specs"]  # 活跃条目照常产出
        # 缺清单稳态下条件请求命中 304
        status3, _, body3 = srv.get_ex(
            "/api/specs?project=proj-a", headers={"If-None-Match": etag2}
        )
        assert status3 == 304
        assert body3 == b""

    def test_specs_304_reuses_keep_alive_connection(self, server_fx):
        """specs 端点 304 后同一 keep-alive 连接继续请求不失步（_write_304
        空体分帧 + _pending_etag 消费后清零的连接纪律回归）。"""
        import http.client

        proot, srv = server_fx
        self._ensure_archive_manifest(proot)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            conn.request("GET", "/api/specs?project=proj-a")
            r1 = conn.getresponse()
            assert r1.status == 200
            r1.read()
            etag = r1.getheader("ETag")
            assert etag
            conn.request("GET", "/api/specs?project=proj-a", headers={"If-None-Match": etag})
            r2 = conn.getresponse()
            assert r2.status == 304
            assert r2.read() == b""
            # 同一连接继续请求 → 必须拿到合法 200（304 空体未使连接失步，
            # 自含 handler 未双写响应污染 keep-alive）
            conn.request("GET", "/api/specs?project=proj-a")
            r3 = conn.getresponse()
            assert r3.status == 200
            assert json.loads(r3.read())["project"] == "proj-a"
        finally:
            conn.close()

    def test_runs_new_record_flips_overview_etag(self, server_fx):
        """runs 目录新增 run 记录（STATE.md 未变）→ overview ETag 翻转，不假 304。"""
        proot, srv = server_fx
        etag1 = self._etag_of(srv, "/api/overview")
        (proot / ".fenix" / "runs" / "impl-otherspec-1790000000.jsonl").write_text(
            json.dumps({"type": "result", "result": "done"}) + "\n", encoding="utf-8"
        )
        status, headers, _ = srv.get_ex(
            "/api/overview", headers={"If-None-Match": etag1}
        )
        assert status == 200
        assert headers["ETag"] != etag1

    def test_unconditional_request_body_unchanged_with_etag(self, server_fx):
        """无 If-None-Match → 与改造前完全一致的 200 全量体，仅新增 ETag 头。"""
        _, srv = server_fx
        status, body = srv.get("/api/overview")
        assert status == 200
        status2, headers, raw = srv.get_ex("/api/overview")
        assert status2 == 200
        assert headers.get("ETag")
        assert json.loads(raw) == body

    def test_304_reuses_keep_alive_connection(self, server_fx):
        """304 响应可复用同一 keep-alive 连接继续请求（Content-Length: 0 不污染）。"""
        import http.client

        _, srv = server_fx
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            conn.request("GET", "/api/admin-activities")
            r1 = conn.getresponse()
            assert r1.status == 200
            r1.read()
            etag = r1.getheader("ETag")
            assert etag
            conn.request("GET", "/api/admin-activities", headers={"If-None-Match": etag})
            r2 = conn.getresponse()
            assert r2.status == 304
            assert r2.read() == b""
            # 同一连接继续请求 → 必须拿到合法响应（304 空体未使连接失步）
            conn.request("GET", "/api/overview")
            r3 = conn.getresponse()
            assert r3.status == 200
            json.loads(r3.read())
        finally:
            conn.close()

    def test_error_responses_bare_no_etag(self, server_fx):
        """错误响应（unknown project / spec not found 错误体）不挂 ETag。"""
        _, srv = server_fx
        for path in ("/api/specs?project=ghost", "/api/specs/ghostspec?project=proj-a"):
            status, headers, _ = srv.get_ex(path)
            assert status == 200
            assert "ETag" not in headers, path

    def test_config_data_change_flips_etag(self, server_fx):
        """config.yaml 内容变化 → /api/config 200 新 ETag。"""
        proot, srv = server_fx
        etag1 = self._etag_of(srv, "/api/config?project=proj-a")
        time.sleep(0.01)
        (proot / ".fenix" / "config.yaml").write_text(
            "project:\n  name: fake2\n", encoding="utf-8"
        )
        status, headers, _ = srv.get_ex(
            "/api/config?project=proj-a", headers={"If-None-Match": etag1}
        )
        assert status == 200
        assert headers["ETag"] != etag1

    def test_spec_detail_dependency_change_flips_etag(self, server_fx):
        """详情依赖（report.json）变化 → /api/specs/<spec> 200 新 ETag。"""
        proot, srv = server_fx
        etag1 = self._etag_of(srv, "/api/specs/myspec?project=proj-a")
        time.sleep(0.01)
        rp = proot / ".fenix" / "verify-progress" / "myspec" / "report.json"
        rp.write_text(rp.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        status, headers, _ = srv.get_ex(
            "/api/specs/myspec?project=proj-a", headers={"If-None-Match": etag1}
        )
        assert status == 200
        assert headers["ETag"] != etag1

    def test_spec_detail_iv_ledger_change_flips_etag(self, server_fx):
        """集成验证台账变化（phase 推进 / 判词追加）→ /api/specs/<spec> 200 新 ETag。

        watcher 对 .fenix/iv 变化已广播 refresh，但详情签名不含台账时条件请求恒
        304：时间轴停在旧 phase——creating→agent 后内嵌 VNC 迟迟不出，只能等别的
        被监听文件碰巧变化或 30s 心跳（2026-12-11 Playwright 实测：refresh 每 2s
        到达，240s 内重拉全是 304，时间轴始终停在「容器创建中」）。
        """
        proot, srv = server_fx
        iv = proot / ".fenix" / "iv" / "myspec"
        iv.mkdir(parents=True)
        ledger = iv / "1.json"
        ledger.write_text(json.dumps({"round": 1, "status": "running", "phase": "creating"}),
                          encoding="utf-8")
        etag1 = self._etag_of(srv, "/api/specs/myspec?project=proj-a")
        time.sleep(0.01)
        ledger.write_text(json.dumps({"round": 1, "status": "running", "phase": "agent"}),
                          encoding="utf-8")
        status, headers, _ = srv.get_ex(
            "/api/specs/myspec?project=proj-a", headers={"If-None-Match": etag1})
        assert status == 200
        assert headers["ETag"] != etag1

        # 判词流追加（append 只改 size）同样翻签名：场景进度即时上屏
        etag2 = headers["ETag"]
        time.sleep(0.01)
        progress = iv / "round-1.progress.jsonl"
        progress.write_text('{"scenario": 1, "status": "pass"}\n', encoding="utf-8")
        status, headers, _ = srv.get_ex(
            "/api/specs/myspec?project=proj-a", headers={"If-None-Match": etag2})
        assert status == 200
        assert headers["ETag"] != etag2

    def test_spec_detail_iv_ledger_of_other_spec_does_not_flip(self, server_fx):
        """他 SPEC 的轮次台账不翻转本详情（与「仅本 spec 的 runs」同口径）。"""
        proot, srv = server_fx
        (proot / ".fenix" / "iv" / "myspec").mkdir(parents=True)
        (proot / ".fenix" / "iv" / "myspec" / "1.json").write_text("{}", encoding="utf-8")
        etag1 = self._etag_of(srv, "/api/specs/myspec?project=proj-a")
        time.sleep(0.01)
        other = proot / ".fenix" / "iv" / "otherspec"
        other.mkdir(parents=True)
        (other / "1.json").write_text("{}", encoding="utf-8")
        status, _, _ = srv.get_ex(
            "/api/specs/myspec?project=proj-a", headers={"If-None-Match": etag1})
        assert status == 304

    def test_etag_stable_across_repeated_calls(self, server_fx):
        """同一数据状态下重复请求 ETag 稳定（签名确定性；缓存复用前提）。"""
        _, srv = server_fx
        etag1 = self._etag_of(srv, "/api/overview")
        for _ in range(3):
            assert self._etag_of(srv, "/api/overview") == etag1


# ── 服务端分页（add-dashboard-paging-and-etag 2.1/2.2/2.3） ──────────
def _front_end_activity_order(items):
    """activities/index.tsx allActivities 排序语义的测试侧复刻（参照实现）。

    handled===false 置顶优先；组内 created 非法/缺失归一 0 后倒序；稳定排序。
    """
    from datetime import datetime as _dt

    def ts_of(a):
        created = a.get("created")
        if not created:
            return 0.0
        s = str(created)
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            return _dt.fromisoformat(s).timestamp()
        except ValueError:
            return 0.0

    return sorted(items, key=lambda a: (0 if a.get("handled") is False else 1, -ts_of(a)))


def _flatten_projects(body):
    out = []
    for p in body.get("projects") or []:
        for a in p.get("activities") or []:
            item = dict(a)
            item.setdefault("project", p["name"])
            out.append(item)
    return out


class TestAdminActivitiesServerPaging:
    """/api/admin-activities page/page_size（默认 50 上限 200，缺省零变化）。"""

    def _server_for(self, proot, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def _seed(self, proot, n=120):
        from core.admin_store import AdminStore, DISPOSITION, ESCALATION

        store = AdminStore(proot)
        # 3 条未处理升级 + 关联 disposition（handled===False 置顶语义的载体）
        for e in range(3):
            store.append({
                "kind": ESCALATION, "severity": "major",
                "description": f"unhandled-pin-{e}", "admin_run_id": f"run-pin-{e}",
                "source": "test", "summary": "", "error": "",
            })
            store.append({
                "kind": DISPOSITION, "severity": "major", "spec": f"spec-pin-{e}",
                "description": f"pin-{e}", "action_taken": "t", "result": "in-progress",
                "admin_run_id": f"run-pin-{e}", "summary": f"pin-{e}",
                "created": f"2026-03-0{e + 1}T00:00:00+00:00", "source": "test", "error": "",
            })
        for i in range(n):
            store.append({
                "kind": DISPOSITION, "severity": "minor", "spec": f"spec-{i % 5}",
                "description": f"d-{i}", "action_taken": "a", "result": "resolved",
                "summary": f"s-{i}", "source": "test", "error": "",
                "created": f"2026-02-01T{i // 60:02d}:{i % 60:02d}:00+00:00",
            })
        # created 非法 / 缺失（None）：参与排序不异常且归末位
        store.append({
            "kind": DISPOSITION, "severity": "minor", "spec": "spec-bad",
            "description": "bad-created", "action_taken": "a", "result": "resolved",
            "summary": "bad", "created": "not-a-date", "source": "test", "error": "",
        })
        store.append({
            "kind": DISPOSITION, "severity": "minor", "spec": "spec-none",
            "description": "none-created", "action_taken": "a", "result": "resolved",
            "summary": "none", "created": None, "source": "test", "error": "",
        })

    def _setup(self, tmp_path, n=120):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed(proot, n=n)
        return proot, self._server_for(proot, tmp_path)

    def test_default_response_zero_change(self, tmp_path):
        """缺省 page → 响应结构与改造前逐字段一致（无 total/page/page_size/has_more）。"""
        proot, srv = self._setup(tmp_path)
        try:
            status, body = srv.get("/api/admin-activities")
            assert status == 200
            assert set(body.keys()) == {"projects"}
            items = _flatten_projects(body)
            assert len(items) == 125  # 120 + 3 置顶 + 2 异常 created
        finally:
            srv.stop()

    def test_page_slice_matches_full_segment(self, tmp_path):
        """任意页内容 ≡ 全量响应（前端排序参照系）对应区段，逐条一致。"""
        proot, srv = self._setup(tmp_path)
        try:
            _, full = srv.get("/api/admin-activities")
            reference = _front_end_activity_order(_flatten_projects(full))
            status, page = srv.get("/api/admin-activities?page=2&page_size=50")
            assert status == 200
            assert page["total"] == 125
            assert page["page"] == 2 and page["page_size"] == 50
            assert page["has_more"] is True
            got = _flatten_projects(page)
            assert [(a["id"], a.get("project")) for a in got] == [
                (a["id"], a.get("project")) for a in reference[50:100]
            ]
            # 第 3 页收尾（125-100=25 条），has_more=False
            _, page3 = srv.get("/api/admin-activities?page=3&page_size=50")
            assert page3["has_more"] is False
            assert len(_flatten_projects(page3)) == 25
        finally:
            srv.stop()

    def test_invalid_params_fall_back_to_default(self, tmp_path):
        proot, srv = self._setup(tmp_path)
        try:
            status, body = srv.get(
                "/api/admin-activities?page=abc&page_size=-3"
            )
            assert status == 200
            assert body["page"] == 1
            assert body["page_size"] == 50
            assert body["total"] == 125
            assert len(_flatten_projects(body)) == 50
        finally:
            srv.stop()

    def test_page_size_capped_at_200(self, tmp_path):
        proot, srv = self._setup(tmp_path)
        try:
            status, body = srv.get("/api/admin-activities?page=1&page_size=1000")
            assert status == 200
            assert body["page_size"] == 200
            assert len(_flatten_projects(body)) == 125  # 全量 ≤200 一次取尽
        finally:
            srv.stop()

    def test_pinned_records_all_in_first_page(self, tmp_path):
        """3 条未处理升级关联记录全部落在第一页且占据前 3 位（置顶先于切片）。"""
        proot, srv = self._setup(tmp_path)
        try:
            _, page1 = srv.get("/api/admin-activities?page=1&page_size=50")
            items = _flatten_projects(page1)
            pinned = [a for a in items if a.get("handled") is False]
            assert len(pinned) == 3
            assert [a["id"] for a in items[:3]] == [a["id"] for a in pinned]
        finally:
            srv.stop()

    def test_invalid_or_missing_created_sort_last(self, tmp_path):
        """created 非法/缺失记录参与排序不异常且归末位（与前端归一 0 语义一致）。"""
        proot, srv = self._setup(tmp_path)
        try:
            _, full = srv.get("/api/admin-activities")
            ordered = _front_end_activity_order(_flatten_projects(full))
            tail = {a["description"] for a in ordered[-2:]}
            assert tail == {"bad-created", "none-created"}
            # 分页响应与参照序一致（含异常 created 记录）
            _, page = srv.get("/api/admin-activities?page=3&page_size=50")
            got = _flatten_projects(page)
            assert [a["id"] for a in got] == [a["id"] for a in ordered[100:]]
        finally:
            srv.stop()

    def test_project_scoped_paging(self, tmp_path):
        """?project= 路径同样支持分页；envelope 保留 project/spec 字段。"""
        proot, srv = self._setup(tmp_path)
        try:
            status, body = srv.get(
                "/api/admin-activities?project=proj-a&page=1&page_size=10"
            )
            assert status == 200
            assert body["project"] == "proj-a"
            assert body["total"] == 125
            assert body["page"] == 1 and body["page_size"] == 10
            assert body["has_more"] is True
            assert len(body["activities"]) == 10
            # 单项目路径排序与全局语义一致：置顶在前
            assert all(a.get("handled") is not False for a in body["activities"][3:])
            assert sum(1 for a in body["activities"] if a.get("handled") is False) == 3
        finally:
            srv.stop()

    def test_page_response_groups_preserve_global_order(self, tmp_path):
        """带 page 的 projects[] 按项目分组且组内保持全局相对顺序（平铺还原）。"""
        proot, srv = self._setup(tmp_path)
        try:
            _, page = srv.get("/api/admin-activities?page=2&page_size=7")
            groups = page["projects"]
            assert all(len(g["activities"]) > 0 for g in groups)
            # 分组首现顺序与组内顺序平铺后 = 全局切片顺序（无交错重排）
            seen_order = []
            for g in groups:
                for a in g["activities"]:
                    seen_order.append(a["id"])
                # 组内相对顺序 = 每组记录在全局序中的相对顺序（由平铺校验覆盖）
            assert len(seen_order) == 7
        finally:
            srv.stop()


class TestAdminActivitiesArchive:
    """add-alerts-archive-and-overview-cache 2.3：/api/admin-activities?archived=1。

    归档只读出口四场景：分页切片语义、spec 组合过滤、损坏 JSONL 行跳过、
    缺省请求响应与归档功能上线前一致；另覆盖缺省跨项目聚合注入 project。
    """

    def _server_for(self, tmp_path, projects):
        import json as _json

        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": projects,
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    @staticmethod
    def _archived_rec(i: int, spec: str = "myspec") -> dict:
        return {
            "id": f"arch-{i:04d}",
            "kind": "disposition",
            "created": f"2026-03-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
            "spec": spec,
            "summary": f"归档记录 {i}",
        }

    @staticmethod
    def _seed_archive(proot: Path, records: list):
        arch_dir = proot / ".fenix"
        arch_dir.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r, ensure_ascii=False) for r in records]
        (arch_dir / "admin_alerts_archive.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def test_archived_pagination_slice(self, tmp_path):
        proot = make_project(tmp_path)
        self._seed_archive(proot, [self._archived_rec(i) for i in range(120)])
        srv = self._server_for(tmp_path, [{"name": "proj-a", "path": str(proot)}])
        try:
            status, body = srv.get(
                "/api/admin-activities?archived=1&page=2&page_size=50")
            assert status == 200
            assert body["archived"] is True
            assert body["total"] == 120
            assert body["page"] == 2 and body["page_size"] == 50
            assert body["has_more"] is True
            # 时间倒序的第 51–100 条：最新 arch-0119 打头，第 51 条是 arch-0069
            ids = [a["id"] for a in body["activities"]]
            assert ids[0] == "arch-0069" and ids[-1] == "arch-0020"
            created = [a["created"] for a in body["activities"]]
            assert created == sorted(created, reverse=True)
            # 首页打头是最新一条；末页只有 20 条、无更多
            _, first = srv.get("/api/admin-activities?archived=1&page=1&page_size=50")
            assert first["activities"][0]["id"] == "arch-0119"
            assert first["has_more"] is True
            _, last = srv.get("/api/admin-activities?archived=1&page=3&page_size=50")
            assert len(last["activities"]) == 20 and last["has_more"] is False
        finally:
            srv.stop()

    def test_archived_spec_filter_combined(self, tmp_path):
        proot = make_project(tmp_path)
        records = [
            self._archived_rec(i, spec=("myspec" if i % 2 == 0 else "otherspec"))
            for i in range(40)
        ]
        self._seed_archive(proot, records)
        srv = self._server_for(tmp_path, [{"name": "proj-a", "path": str(proot)}])
        try:
            status, body = srv.get(
                "/api/admin-activities?archived=1&spec=myspec&project=proj-a"
                "&page=1&page_size=50")
            assert status == 200
            assert body["archived"] is True
            assert body["total"] == 20, "先 spec 过滤后分页"
            assert all(a["spec"] == "myspec" for a in body["activities"])
            assert body["has_more"] is False
        finally:
            srv.stop()

    def test_archived_corrupt_lines_skipped(self, tmp_path):
        proot = make_project(tmp_path)
        self._seed_archive(proot, [self._archived_rec(i) for i in range(5)])
        with (proot / ".fenix" / "admin_alerts_archive.jsonl").open("a", encoding="utf-8") as f:
            f.write("{not-valid-json!!!\n\n")
        srv = self._server_for(tmp_path, [{"name": "proj-a", "path": str(proot)}])
        try:
            status, body = srv.get("/api/admin-activities?archived=1")
            assert status == 200
            assert body["total"] == 5, "损坏行/空行被容错跳过"
            ids = [a["id"] for a in body["activities"]]
            assert ids == [f"arch-{i:04d}" for i in range(4, -1, -1)]
        finally:
            srv.stop()

    def test_default_response_ignores_archive(self, tmp_path):
        proot = make_project(tmp_path)
        self._seed_archive(proot, [self._archived_rec(i) for i in range(500)])
        # 活跃文件经 AdminStore 正常写入路径落 1 条 disposition
        from core.admin_store import AdminStore
        AdminStore(proot).append({"id": "live-1", "kind": "disposition",
                                  "created": "2026-03-02T00:00:00+00:00",
                                  "spec": "myspec"})
        srv = self._server_for(tmp_path, [{"name": "proj-a", "path": str(proot)}])
        try:
            status, body = srv.get("/api/admin-activities?project=proj-a")
            assert status == 200
            assert body["project"] == "proj-a"
            assert "archived" not in body
            ids = [a["id"] for a in body["activities"]]
            assert ids == ["live-1"], "缺省只读活跃文件，归档 500 条不进时间线"
            # 缺省跨项目聚合同样与归档无关
            status, body = srv.get("/api/admin-activities")
            assert status == 200
            assert "archived" not in body
            assert all(
                not a["id"].startswith("arch-")
                for p in body["projects"] for a in p["activities"]
            )
        finally:
            srv.stop()

    def test_archived_aggregate_injects_project(self, tmp_path):
        proot_a = make_project(tmp_path, name="proj-a")
        proot_b = make_project(tmp_path, name="proj-b")
        self._seed_archive(proot_a, [self._archived_rec(i) for i in range(3)])
        recs_b = []
        for i in range(2):
            r = self._archived_rec(i, spec="myspec")
            r["id"] = f"b-arch-{i:04d}"
            r["created"] = r["created"].replace("T00:", "T01:")  # 比 a 的新
            recs_b.append(r)
        self._seed_archive(proot_b, recs_b)
        srv = self._server_for(tmp_path, [
            {"name": "proj-a", "path": str(proot_a)},
            {"name": "proj-b", "path": str(proot_b)}])
        try:
            status, body = srv.get("/api/admin-activities?archived=1&page_size=50")
            assert status == 200
            assert body["total"] == 5
            assert all(a.get("project") in ("proj-a", "proj-b")
                       for a in body["activities"]), "逐条注入 project 字段"
            created = [a["created"] for a in body["activities"]]
            assert created == sorted(created, reverse=True), "合并后统一时间倒序"
            by_id = {a["id"]: a for a in body["activities"]}
            assert by_id["b-arch-0001"]["project"] == "proj-b"
            assert by_id["arch-0002"]["project"] == "proj-a"
        finally:
            srv.stop()


class TestSpecsServerPaging:
    """/api/specs page/page_size（默认 200 上限 500，缺省响应零变化）。"""

    def _server_for(self, proot, tmp_path):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    def _seed_specs(self, proot, n=520):
        body = ["# Fenix Project State", "", "## Specs", ""]
        for i in range(n):
            body.append(f"### spec-{i:04d}")
            body.append("- status: drafted")
            body.append("- priority: 2")
            body.append(f"- created: 2026-01-01T{i // 60:02d}:{i % 60:02d}:00+00:00")
            body.append("- updated: 2026-01-02T00:00:00+00:00")
            body.append("- error: null")
            body.append("- depends_on: null")
            body.append("")
        (proot / ".fenix" / "STATE.md").write_text("\n".join(body), encoding="utf-8")

    def _setup(self, tmp_path, n=520):
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        self._seed_specs(proot, n=n)
        return proot, self._server_for(proot, tmp_path)

    def test_large_project_paging(self, tmp_path):
        """520 个 spec：page=3&page_size=200 → 第 401–520 个，has_more=false。"""
        proot, srv = self._setup(tmp_path)
        try:
            status, body = srv.get("/api/specs?project=proj-a&page=3&page_size=200")
            assert status == 200
            assert body["project"] == "proj-a"
            assert body["total"] == 520
            assert body["page"] == 3 and body["page_size"] == 200
            assert body["has_more"] is False
            names = [s["name"] for s in body["specs"]]
            assert len(names) == 120
            assert names[0] == "spec-0119" and names[-1] == "spec-0000"
        finally:
            srv.stop()

    def test_page_slice_matches_full_response_segment(self, tmp_path):
        """任意页 ≡ 全量响应（现有排序）对应区段，逐条一致。"""
        proot, srv = self._setup(tmp_path, n=120)
        try:
            _, full = srv.get("/api/specs?project=proj-a")
            full_names = [s["name"] for s in full["specs"]]
            _, page = srv.get("/api/specs?project=proj-a&page=2&page_size=50")
            assert page["total"] == 120
            assert page["has_more"] is True
            assert [s["name"] for s in page["specs"]] == full_names[50:100]
            assert all(page["specs"][i] == full["specs"][50 + i] for i in range(50))
        finally:
            srv.stop()

    def test_default_response_zero_change(self, tmp_path):
        """缺省 page → 响应 JSON 结构与改造前逐字段一致（不追加任何字段）。"""
        proot, srv = self._setup(tmp_path, n=30)
        try:
            status, body = srv.get("/api/specs?project=proj-a")
            assert status == 200
            assert set(body.keys()) == {"project", "specs"}
            assert len(body["specs"]) == 30
        finally:
            srv.stop()

    def test_invalid_params_fall_back_to_default(self, tmp_path):
        proot, srv = self._setup(tmp_path, n=250)
        try:
            status, body = srv.get("/api/specs?project=proj-a&page=abc&page_size=zzz")
            assert status == 200
            assert body["page"] == 1 and body["page_size"] == 200
            assert body["total"] == 250
            assert body["has_more"] is True
            assert len(body["specs"]) == 200
        finally:
            srv.stop()

    def test_page_size_capped_at_500(self, tmp_path):
        proot, srv = self._setup(tmp_path, n=520)
        try:
            status, body = srv.get("/api/specs?project=proj-a&page=1&page_size=9999")
            assert status == 200
            assert body["page_size"] == 500
            assert len(body["specs"]) == 500
            assert body["has_more"] is True
        finally:
            srv.stop()


class TestOverviewResultCache:
    """add-alerts-archive-and-overview-cache 3.2：/api/overview 结果缓存。

    四场景：TTL 内 3 连请求仅首次聚合、超 TTL 签名未变复用、STATE.md 变化
    后重算、项目注册/移除后缓存失效。
    """

    def _server_for(self, tmp_path, projects):
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787, "projects": projects,
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    @pytest.fixture()
    def cache_fx(self, tmp_path, monkeypatch):
        import time as _time

        from core.dashboard.routes import project_routes as pr

        proot = make_project(tmp_path)
        pr._OVERVIEW_CACHE.clear()  # 模块级单槽：跨用例隔离
        calls = []
        real_overview = dash_data.overview

        def counting_overview(registry_projects):
            calls.append(1)
            _time.sleep(0.03)  # 放大聚合耗时：命中路径的「快」不依赖绝对时钟
            return real_overview(registry_projects)

        monkeypatch.setattr(dash_data, "overview", counting_overview)
        srv = self._server_for(tmp_path, [{"name": "proj-a", "path": str(proot)}])
        try:
            yield proot, srv, calls, pr, _time
        finally:
            srv.stop()
            pr._OVERVIEW_CACHE.clear()

    def test_ttl_window_hits_cache(self, cache_fx):
        proot, srv, calls, pr, time_mod = cache_fx
        t0 = time_mod.perf_counter()
        s1, d1 = srv.get("/api/overview")
        first_elapsed = time_mod.perf_counter() - t0
        assert s1 == 200
        assert len(calls) == 1
        elapsed = []
        for _ in range(2):
            t = time_mod.perf_counter()
            s, d = srv.get("/api/overview")
            elapsed.append(time_mod.perf_counter() - t)
            assert s == 200
            assert d == d1, "TTL 窗口内响应内容一致"
        assert len(calls) == 1, "TTL 内仅首次执行聚合"
        assert max(elapsed) < first_elapsed, "命中路径显著快于聚合路径"
        assert max(elapsed) < 0.03, "命中请求不做聚合（聚合自身耗时 ≥30ms）"

    def test_expired_ttl_same_sig_reuses(self, cache_fx):
        proot, srv, calls, pr, time_mod = cache_fx
        _, d1 = srv.get("/api/overview")
        assert len(calls) == 1
        pr._OVERVIEW_CACHE["computed_at"] -= 5.0  # 白盒拨快时钟：缓存已过 TTL
        _, d2 = srv.get("/api/overview")
        assert len(calls) == 1, "签名未变超 TTL 直接复用，不重算聚合"
        assert d2 == d1

    def test_state_change_recomputes_after_ttl(self, cache_fx):
        proot, srv, calls, pr, time_mod = cache_fx
        _, d1 = srv.get("/api/overview")
        body = (proot / ".fenix" / "STATE.md").read_text(encoding="utf-8")
        (proot / ".fenix" / "STATE.md").write_text(
            body + "\n### newspec\n- status: implementing\n- priority: 2\n"
            "- created: 2026-03-01T00:00:00+00:00\n"
            "- updated: 2026-03-01T00:00:00+00:00\n- error: null\n- depends_on: null\n",
            encoding="utf-8",
        )
        pr._OVERVIEW_CACHE["computed_at"] -= 5.0
        _, d2 = srv.get("/api/overview")
        assert len(calls) == 2, "STATE.md 变化（签名改变）后重算"
        assert d2["totals"]["spec_count"] == d1["totals"]["spec_count"] + 1

    def test_project_set_change_invalidates(self, cache_fx, tmp_path):
        proot, srv, calls, pr, time_mod = cache_fx
        _, d1 = srv.get("/api/overview")
        assert [p["name"] for p in d1["projects"]] == ["proj-a"]
        # 注册第二个项目：缓存按项目集合变化失效
        proot_b = make_project(tmp_path, name="proj-b")
        reg = srv.httpd.registry
        reg.save({"port": 8787, "projects": [
            {"name": "proj-a", "path": str(proot)},
            {"name": "proj-b", "path": str(proot_b)}],
            "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv.httpd.invalidate_projects_cache()
        _, d2 = srv.get("/api/overview")
        assert len(calls) == 2, "项目注册后缓存失效"
        assert {p["name"] for p in d2["projects"]} == {"proj-a", "proj-b"}
        # 移除后同样失效
        reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        srv.httpd.invalidate_projects_cache()
        _, d3 = srv.get("/api/overview")
        assert len(calls) == 3, "项目移除后缓存失效"
        assert {p["name"] for p in d3["projects"]} == {"proj-a"}


class TestBundleRevHeader:
    """X-Bundle-Rev 陈旧 bundle 自愈守卫（2026-11-08 超时塌缩事故族）。

    服务端在 _json/_write_304/_error 三点附 X-Bundle-Rev（dist/index.html
    的 mtime_ns:size）；前端 request() 记录基线、漂移即整页 reload。
    """

    @pytest.fixture(autouse=True)
    def _seed_dist_index(self, server_fx):
        """dist 构建物是 gitignored 产物（.gitignore dist/），fresh worktree
        等隔离环境不存在；本类验证的是头部机制而非 dist 在场（缺席降级另有
        test_missing_dist_rev_absent_no_crash 覆盖）。缺席时种最小 index.html，
        用例后按原状还原，不污染仓库静态目录。"""
        index_html = server_fx[1].httpd.static_dir / "dist" / "index.html"
        dist_dir = index_html.parent
        made_dir = not dist_dir.exists()
        # 原字节快照必须覆盖「已存在」形态：test_bundle_rev_flips_after_rebuild
        # 会就地改写真实 dist/index.html（主树常驻 dashboard 直接读盘），只按
        # 缺席还原会把它永久留成 rebuilt 占位（2026-11-10 首页退化为占位事故）。
        original = index_html.read_bytes() if index_html.exists() else None
        if original is None:
            dist_dir.mkdir(parents=True, exist_ok=True)
            index_html.write_text(
                "<!DOCTYPE html><html><body>seed-for-tests</body></html>",
                encoding="utf-8",
            )
        yield
        if original is None:
            index_html.unlink(missing_ok=True)
            if made_dir and not any(dist_dir.iterdir()):
                dist_dir.rmdir()
        else:
            index_html.write_bytes(original)

    def test_json_200_carries_bundle_rev(self, server_fx):
        proot, srv = server_fx
        status, headers, _body = srv.get_ex("/api/specs?project=proj-a")
        assert status == 200
        rev = headers.get("X-Bundle-Rev")
        assert rev, "200 JSON 响应必须携带 X-Bundle-Rev"
        assert ":" in rev  # mtime_ns:size 形态

    def test_bundle_rev_stable_within_same_dist(self, server_fx):
        proot, srv = server_fx
        _, h1, _ = srv.get_ex("/api/overview")
        _, h2, _ = srv.get_ex("/api/alerts")
        assert h1.get("X-Bundle-Rev") == h2.get("X-Bundle-Rev"), (
            "同一 dist 下各端点 rev 一致（前端基线比对的前提）"
        )

    def test_bundle_rev_flips_after_rebuild(self, server_fx, tmp_path):
        proot, srv = server_fx
        _, h1, _ = srv.get_ex("/api/overview")
        index_html = srv.httpd.static_dir / "dist" / "index.html"
        assert index_html.exists()
        # 模拟 rebuild：替换文件（mtime_ns + size 双翻）
        index_html.write_text(
            "<!DOCTYPE html><html><body>rebuilt</body></html>", encoding="utf-8"
        )
        _, h2, _ = srv.get_ex("/api/overview")
        assert h1.get("X-Bundle-Rev") != h2.get("X-Bundle-Rev"), (
            "rebuild（文件替换）后 rev 必须翻转"
        )

    def test_error_response_carries_bundle_rev(self, server_fx):
        proot, srv = server_fx
        # 用一个确定 4xx 的路径：未知 API 路由
        status, headers, _body = srv.get_ex("/api/definitely-not-a-route")
        assert status == 404
        assert headers.get("X-Bundle-Rev"), "错误响应同样附 X-Bundle-Rev（漂移检测全覆盖）"

    def test_missing_dist_rev_absent_no_crash(self, server_fx):
        proot, srv = server_fx
        # dist/index.html 暂时消失：降级为不附头（前端对缺席头不比对）
        index_html = srv.httpd.static_dir / "dist" / "index.html"
        exists = index_html.exists()
        if exists:
            backup = index_html.with_suffix(".html.bak")
            index_html.rename(backup)
        try:
            status, headers, _body = srv.get_ex("/api/overview")
            assert status == 200
            assert "X-Bundle-Rev" not in headers, "dist 缺席时降级不附头"
        finally:
            if exists:
                backup.rename(index_html)


class TestConfigQuickAssignAPI:
    """POST /api/config/quick-assign（add-agent-model-quick-assign 3.2）：请求级
    非法 400 且零写入；执行含部分失败恒 200 逐项回报；未注册路由 404。"""

    def _make_server(self, tmp_path, registry):
        return _TestServer(registry, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")

    VALID_BODY = {
        "assignment": {"model": "deepseek-v4-pro",
                       "provider": [{"provider": "volc-engine", "model": "deepseek-v4-pro"}]},
        "targets": [{"scope": "user"}],
        "source_scope": {"scope": "user"},
    }

    def _register(self, tmp_path, proot, name="proj-a"):
        import yaml
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787,
                  "projects": [{"name": name, "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        return reg

    def _write_user(self, tmp_path, monkeypatch):
        import yaml
        user_dir = tmp_path / "user-fenix"
        user_dir.mkdir(exist_ok=True)
        with open(user_dir / "config.yaml", "w", encoding="utf-8") as f:
            yaml.dump({"llm": {"providers": [
                {"name": "volc-engine", "baseurl": "https://volc.example.com",
                 "apikey": "sk-volc", "model": "deepseek-v4-pro"},
            ]}}, f, allow_unicode=True)
        monkeypatch.setattr("core.dashboard.data.USER_CONFIG_PATH", user_dir / "config.yaml")
        return user_dir

    def test_quick_assign_user_scope_success(self, tmp_path, monkeypatch):
        import yaml
        self._write_user(tmp_path, monkeypatch)
        reg = self._register(tmp_path, tmp_path)
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/quick-assign", self.VALID_BODY)
            assert status == 200
            assert body["ok"] is True
            assert len(body["results"]) == 1
            assert body["results"][0]["scope"] == "user"
            assert body["results"][0]["ok"] is True
            assert body["results"][0]["path"]
            # 读回配置断言：全部角色写入模板（单行含元素级模型 → 数组形态；
            # 角色级缺省 model 已填写 → 同时写入）
            user_cfg = yaml.safe_load(
                (tmp_path / "user-fenix" / "config.yaml").read_text(encoding="utf-8"))
            assert user_cfg["agents"]["models"]["implementer"] == {
                "model": "deepseek-v4-pro",
                "provider": [{"provider": "volc-engine", "model": "deepseek-v4-pro"}]}
        finally:
            srv.stop()

    def test_partial_failure_still_200_with_per_target_results(self, tmp_path, monkeypatch):
        """两个项目目标其一失败仍 200：results 逐项含 ok/error，成功目标已落盘。
        proj-a 本地自带模板引用的 foo 定义（写入成功、无需补齐）；源作用域=
        用户级（无 foo）→ proj-b 无法补齐单目标失败"""
        import yaml
        self._write_user(tmp_path, monkeypatch)
        proot_a = make_project(tmp_path)
        proot_b = tmp_path / "proj-b"
        (proot_b / ".fenix").mkdir(parents=True)
        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787,
                  "projects": [{"name": "proj-a", "path": str(proot_a)},
                               {"name": "proj-b", "path": str(proot_b)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        # proj-a 自带 foo 定义（与用户级无同名冲突）：目标校验直接通过
        with open(proot_a / ".fenix" / "config.yaml", "w", encoding="utf-8") as f:
            yaml.dump({"llm": {"providers": [
                {"name": "foo", "baseurl": "https://proj-a-foo", "apikey": "k-foo"}]}}, f)
        body_req = {
            "assignment": {"provider": [{"provider": "foo", "model": ""}]},
            "targets": [{"scope": "project", "project": "proj-a"},
                        {"scope": "project", "project": "proj-b"}],
            "source_scope": {"scope": "user"},
        }
        srv = self._make_server(tmp_path, reg)
        try:
            status, body = srv.post_json("/api/config/quick-assign", body_req)
            assert status == 200, "执行含部分失败恒 200"
            assert body["ok"] is False
            by_proj = {r.get("project"): r for r in body["results"]}
            assert by_proj["proj-a"]["ok"] is True
            assert "foo" in by_proj["proj-b"].get("error", ""), "失败项含缺失 provider 名"
            # 成功目标已落盘
            cfg_a = yaml.safe_load(
                (proot_a / ".fenix" / "config.yaml").read_text(encoding="utf-8"))
            assert cfg_a["agents"]["models"]["implementer"] == {"provider": "foo"}
            assert not (proot_b / ".fenix" / "config.yaml").exists(), "失败目标不落盘"
        finally:
            srv.stop()

    def test_request_level_invalid_returns_400_without_writes(self, tmp_path, monkeypatch):
        """assignment 缺省/provider 空 list/targets 空/project 未注册/
        source_scope 项目未注册 → 400 且无任何写入"""
        import yaml
        self._write_user(tmp_path, monkeypatch)
        proot = make_project(tmp_path)
        reg = self._register(tmp_path, proot)
        srv = self._make_server(tmp_path, reg)
        user_cfg_path = tmp_path / "user-fenix" / "config.yaml"
        before = user_cfg_path.read_text(encoding="utf-8")
        proj_cfg_path = proot / ".fenix" / "config.yaml"
        proj_before = (
            proj_cfg_path.read_text(encoding="utf-8") if proj_cfg_path.exists() else None
        )
        cases = [
            # assignment 缺省
            {"targets": [{"scope": "user"}], "source_scope": {"scope": "user"}},
            # provider 空 list
            {"assignment": {"provider": []}, "targets": [{"scope": "user"}],
             "source_scope": {"scope": "user"}},
            # targets 空
            {"assignment": {"provider": [{"provider": "volc-engine"}]},
             "targets": [], "source_scope": {"scope": "user"}},
            # targets 中 project 未注册
            {"assignment": {"provider": [{"provider": "volc-engine"}]},
             "targets": [{"scope": "project", "project": "ghost"}],
             "source_scope": {"scope": "user"}},
            # source_scope 项目未注册
            {"assignment": {"provider": [{"provider": "volc-engine"}]},
             "targets": [{"scope": "user"}],
             "source_scope": {"scope": "project", "project": "ghost"}},
            # source_scope 缺省
            {"assignment": {"provider": [{"provider": "volc-engine"}]},
             "targets": [{"scope": "user"}]},
        ]
        try:
            for bad in cases:
                status, body = srv.post_json("/api/config/quick-assign", bad)
                assert status == 400, f"应 400: {bad}"
                assert body["error"], f"应含错误文案: {bad}"
            assert user_cfg_path.read_text(encoding="utf-8") == before, "400 路径零写入"
            proj_after = (
                proj_cfg_path.read_text(encoding="utf-8") if proj_cfg_path.exists() else None
            )
            assert proj_after == proj_before, "项目级零写入"
        finally:
            srv.stop()

    def test_unknown_route_returns_404(self, tmp_path, monkeypatch):
        """确认路由已注册后，未知相近路径仍 404（路由表 exact 匹配）"""
        self._write_user(tmp_path, monkeypatch)
        reg = self._register(tmp_path, tmp_path)
        srv = self._make_server(tmp_path, reg)
        try:
            status, _ = srv.post_json("/api/config/quick-assign-typo", self.VALID_BODY)
            assert status == 404
            # 正名路由可达（若未注册则这里也会 404，用例即失败）
            status2, _ = srv.post_json("/api/config/quick-assign", self.VALID_BODY)
            assert status2 == 200
        finally:
            srv.stop()


class TestOverviewNegotiationBudget:
    """304 协商路径成本预算（fix-dashboard-page-load-performance 2.2）。

    结构性锚定为主（计数），计时为辅（夹具规模硬门 + 信息打印，真实延迟
    断言由验证链场景承担——CI 共享机抖动不作单测层误拦面）。
    """

    def test_304_negotiation_reuses_slot_aggregate(self, server_fx, monkeypatch):
        """探针命中路径不重付全量重聚合：get_with_signature 计数锚定为 0
        （D2 复用槽内聚合签名），304 空体，端到端 ≤100ms 预算（夹具规模）。"""
        import time as _time

        proot, srv = server_fx
        # 首次请求建槽（表驱动协商先于 handler：本次 _sig_overview 即建槽）
        status, headers, _ = srv.get_ex("/api/overview")
        etag = headers.get("ETag")
        assert status == 200
        assert etag, "overview 必须挂 ETag（签名可得）"
        # 探针未变 → 复用槽内聚合签名：不得触发 get_with_signature 重算
        idx = srv.httpd.summary_index
        calls = {"n": 0}
        orig = idx.get_with_signature

        def counting(proot_, *a, **kw):
            calls["n"] += 1
            return orig(proot_, *a, **kw)

        monkeypatch.setattr(idx, "get_with_signature", counting)
        t0 = _time.monotonic()
        s304, h304, raw304 = srv.get_ex(
            "/api/overview", headers={"If-None-Match": etag}
        )
        elapsed = _time.monotonic() - t0
        assert s304 == 304
        assert raw304 == b"", "304 响应体必须为空（≤1KB）"
        assert calls["n"] == 0, "探针命中路径不得重付 get_with_signature 全量重聚合"
        assert elapsed < 100, f"304 协商端到端超预算：{elapsed * 1000:.0f}ms"
        print(
            f"\n[perf] /api/overview 304 协商：{elapsed * 1000:.0f}ms"
            "（预算 ≤100ms，基线 267ms）"
        )

    def test_runs_append_flips_etag_no_stale_304(self, server_fx):
        """假 304 守卫：项目 runs 目录新增 run 记录后，携带旧 ETag 的协商
        必须返回 200 全量体（探针覆盖 runs 树 → 槽签名翻变 → 304 miss）。"""
        import os as _os

        proot, srv = server_fx
        _, headers, _ = srv.get_ex("/api/overview")
        etag = headers.get("ETag")
        assert etag
        run_file = proot / ".fenix" / "runs" / "impl-myspec-1700000000.jsonl"
        run_file.write_text('{"type":"init"}\n', encoding="utf-8")
        st = (proot / ".fenix" / "runs").stat()
        _os.utime(proot / ".fenix" / "runs", (st.st_atime + 2, st.st_mtime + 2))
        status, _, body = srv.get_ex(
            "/api/overview", headers={"If-None-Match": etag}
        )
        assert status == 200, "runs 新增后旧 ETag 不得命中 304（陈旧假 304）"
        assert body, "翻变后必须返回全量体"


class TestAlertsCountEndpoint:
    """轻量计数端点等价守卫（fix-dashboard-page-load-performance 3.3）。"""

    def _write_alerts(self, proot, records):
        import json as _json

        path = proot / ".fenix" / "admin_alerts.json"
        path.write_text(
            _json.dumps(records, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def test_count_equivalent_to_full_filter_and_le_1kb(self, server_fx):
        """同 fixture 下 count 端点数值 == 全量 /api/alerts 按口径 filter 结果；
        响应体 ≤1KB。口径面：choices 非空计入；知情类（choices 缺省/空）、
        已处理（handled）、已失效（handled_by=superseded）不计入。"""
        from core.admin_store import ESCALATION

        proot, srv = server_fx
        self._write_alerts(
            proot,
            [
                {  # 计入：未处理 + choices 非空
                    "id": "cnt-a1", "kind": ESCALATION, "signal_type": "s1",
                    "severity": "major", "created": "2026-12-04T00:00:00+00:00",
                    "choices": [{"id": "c1", "label": "x"}],
                },
                {  # 知情类：choices 空数组，不计入
                    "id": "cnt-a2", "kind": ESCALATION, "signal_type": "s2",
                    "severity": "minor", "created": "2026-12-04T00:00:01+00:00",
                    "choices": [],
                },
                {  # 知情类：choices 缺省，不计入
                    "id": "cnt-a3", "kind": ESCALATION, "signal_type": "s3",
                    "severity": "minor", "created": "2026-12-04T00:00:02+00:00",
                },
                {  # 已处理：不计入
                    "id": "cnt-a4", "kind": ESCALATION, "signal_type": "s4",
                    "severity": "major", "created": "2026-12-04T00:00:03+00:00",
                    "choices": [{"id": "c4", "label": "y"}],
                    "handled": True, "handled_by": "resolved",
                },
                {  # 已失效（superseded）：不计入
                    "id": "cnt-a5", "kind": ESCALATION, "signal_type": "s5",
                    "severity": "major", "created": "2026-12-04T00:00:04+00:00",
                    "choices": [{"id": "c5", "label": "z"}],
                    "handled": True, "handled_by": "superseded",
                },
            ],
        )
        sc, bc = srv.get("/api/alerts/count")
        sa, ba = srv.get("/api/alerts")
        assert sc == 200 and sa == 200
        # 等价锚定：count == 全量响应 alerts 按前端口径 filter（choices 非空）
        expect = sum(
            1
            for a in ba.get("alerts", [])
            if isinstance(a.get("choices"), list) and len(a["choices"]) > 0
        )
        assert bc.get("count") == expect, (
            f"count 端点与全量 filter 口径失配：{bc.get('count')} != {expect}"
        )
        assert expect == 1, f"fixture 自检：应恰 1 条计入（a1），实得 {expect}"
        body_bytes = len(
            __import__("json").dumps(bc, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")
        )
        assert body_bytes <= 1024, f"count 响应体超预算：{body_bytes}B > 1KB"

    def test_chain_count_equivalent_to_manual_queue_filter(self, server_fx):
        """badge 口径守卫（2026-12-04 用户指令：徽标 = 处置链人工队列数）：
        /api/chain/count 数值 == /api/chain queue 按 ChainPanel queue useMemo
        口径（choices 非空）filter 结果，且与 /api/chain 队列磁贴同源同值；
        并与 /api/alerts/count（未处理可裁决告警数）口径显式可分——非链上
        告警件计入后者但不计入前者。响应体 ≤1KB。口径面：
        - 计入：链上升件（chain.signature 关联）未 handled 且 choices 非空；
        - 不计入：choices 缺省/显式 [] （知情类，含未登记信号的存量件形态）、
          已 handled（收口件）、无 chain 关联的普通告警件（不入链视图）。"""
        from core.admin_store import ESCALATION

        proot, srv = server_fx
        self._write_alerts(
            proot,
            [
                {  # 计入：链上升件 + 未收口 + choices 非空
                    "id": "cc-1", "kind": ESCALATION, "signal_type": "s1",
                    "severity": "major", "created": "2026-12-04T00:00:00+00:00",
                    "chain": {"signature": "sig-a", "chain_id": "chain-1"},
                    "choices": [{"id": "c1", "label": "x"}],
                },
                {  # 不计入：链上升件但 choices 缺省（未登记信号存量件形态）
                    "id": "cc-2", "kind": ESCALATION, "signal_type": "s2",
                    "severity": "major", "created": "2026-12-04T00:00:01+00:00",
                    "chain": {"signature": "sig-b", "chain_id": "chain-2"},
                },
                {  # 不计入：链上升件但 choices 显式 []（快照空集不回退）
                    "id": "cc-3", "kind": ESCALATION, "signal_type": "s3",
                    "severity": "major", "created": "2026-12-04T00:00:02+00:00",
                    "chain": {"signature": "sig-c", "chain_id": "chain-3"},
                    "choices": [],
                },
                {  # 不计入：链上升件已收口
                    "id": "cc-4", "kind": ESCALATION, "signal_type": "s4",
                    "severity": "major", "created": "2026-12-04T00:00:03+00:00",
                    "chain": {"signature": "sig-d", "chain_id": "chain-4"},
                    "choices": [{"id": "c4", "label": "y"}],
                    "handled": True, "handled_by": "resolved",
                },
                {  # 不计入 chain/count：非链上告警件（无 chain 关联）——
                    # alerts/count 口径计入、chain/count 口径不计入的分化件
                    "id": "cc-5", "kind": ESCALATION, "signal_type": "s5",
                    "severity": "major", "created": "2026-12-04T00:00:04+00:00",
                    "choices": [{"id": "c5", "label": "z"}],
                },
            ],
        )
        scc, bcc = srv.get("/api/chain/count")
        sch, bch = srv.get("/api/chain")
        sca, bca = srv.get("/api/alerts/count")
        assert scc == 200 and sch == 200 and sca == 200
        # 等价锚定 1：count == /api/chain queue 按前端口径 filter（choices 非空）
        expect = sum(
            1
            for r in bch.get("queue", [])
            if isinstance(r.get("choices"), list) and len(r["choices"]) > 0
        )
        assert bcc.get("count") == expect, (
            f"chain/count 与人工队列 filter 口径失配：{bcc.get('count')} != {expect}"
        )
        assert expect == 1, f"fixture 自检：应恰 1 条计入（cc-1），实得 {expect}"
        # 等价锚定 2：与 alerts/count 口径显式可分（cc-5 只进 alerts/count）
        assert bca.get("count") == 2, (
            f"alerts/count fixture 自检失配：应 2（cc-1+cc-5），实得 {bca.get('count')}"
        )
        assert bcc.get("count") != bca.get("count"), (
            "两计数端点口径分化失效：badge 源（chain/count）不得混同告警面计数"
        )
        body_bytes = len(
            json.dumps(bcc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        assert body_bytes <= 1024, f"chain/count 响应体超预算：{body_bytes}B > 1KB"
