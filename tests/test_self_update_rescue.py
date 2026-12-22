# -*- coding: utf-8 -*-
"""更新救援 agent（core/self_update_rescue.py）与 NSSM fenix-harness-* 服务收编。

2026-11-30 客户端停摆事件兜底：机械编排失败面（swap 败/dashboard 已停/
编排被杀/status 卡死）派全权运维 agent 接管完成更新。本套覆盖：needs
判定、频控守卫、任务书内容锚点、派生装配（不真派生——conftest autouse
FENIX_RESCUE_DISABLE=1，spawn 侧 monkeypatch）、maybe 门禁矩阵、sc
query 解析。
"""
import datetime
import json
import time

import pytest

import core.self_update_rescue as rescue
from core.systemd_hosting import windows_list_services


# ── needs_rescue ─────────────────────────────────────────────────────

def _st(phase="failed", *, local="v0.2.3", remote="v0.2.21",
        started_at=None, stages=None, failed_stage="swap", error="WinError 32"):
    st = {"updates": {"framework": {"local_version": local,
                                    "remote_version": remote},
                      "plugins": {"update_available": False}}}
    if phase is not None:
        seg = {"phase": phase, "failed_stage": failed_stage, "error": error}
        if started_at:
            seg["started_at"] = started_at
        if stages is not None:
            seg["stages"] = stages
        st["apply"] = seg
    return st


class TestNeedsRescue:
    def test_failed_with_pending_update(self):
        r = rescue.needs_rescue(_st())
        assert r is not None
        assert r["reason"] == "apply-failed"
        assert r["failed_stage"] == "swap"

    def test_failed_already_latest_no_rescue(self):
        # 本地已==远端、插件边无待更 → 用户手工解过，无事可做
        assert rescue.needs_rescue(_st(local="v0.2.21")) is None

    def test_running_stale_triggers(self):
        old = "2020-01-01T00:00:00Z"
        r = rescue.needs_rescue(_st("running", started_at=old))
        assert r is not None
        assert "apply-stalled" in r["reason"]

    def test_running_fresh_no_rescue(self):
        fresh = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        assert rescue.needs_rescue(_st("running", started_at=fresh)) is None

    def test_no_apply_segment(self):
        assert rescue.needs_rescue({"updates": {}}) is None

    def test_garbage_status(self):
        assert rescue.needs_rescue("not-a-dict") is None


# ── 频控守卫 ─────────────────────────────────────────────────────────

class TestRescueGuards:
    def test_first_run_allowed(self, tmp_path):
        assert rescue.should_run_rescue(tmp_path) is None

    def test_recent_run_blocked(self, tmp_path):
        now = time.time()
        rescue.record_rescue(tmp_path, now=now)
        skip = rescue.should_run_rescue(tmp_path, now=now + 60)
        assert skip and "recent" in skip

    def test_interval_elapsed_allowed(self, tmp_path):
        now = time.time()
        rescue.record_rescue(tmp_path, now=now)
        assert rescue.should_run_rescue(
            tmp_path, now=now + rescue.RESCUE_MIN_INTERVAL_S + 1) is None

    def test_daily_cap(self, tmp_path):
        # 基准时刻钳到当日 10:00（定向重试轮回归修复）：cap 门校验须把基准
        # 前推 RESCUE_MIN_INTERVAL_S(6h) 以越过 recent 门，真值 now 落在本地
        # 18:00 后运行时 now+6h 必跨自然日 → core 日桶重置（should_run_rescue
        # 的文档化设计「按自然日粗分桶，跨日即重置当日桶」）使 cap 门被合法
        # 绕过，用例按运行时刻确定性失败。钳定后校验时刻与记账同桶，所测
        # 即 cap 门本身。
        now = datetime.datetime.now().replace(
            hour=10, minute=0, second=0, microsecond=0).timestamp()
        for _ in range(rescue.RESCUE_MAX_PER_DAY):
            rescue.record_rescue(tmp_path, now=now)
        skip = rescue.should_run_rescue(
            tmp_path, now=now + rescue.RESCUE_MIN_INTERVAL_S + 1)
        assert skip and "cap" in skip

    def test_success_clears_attempts(self, tmp_path):
        now = time.time()
        rescue.record_rescue(tmp_path, now=now)
        rescue.note_apply_success(update_dir=tmp_path)
        state = rescue.load_rescue_state(tmp_path)
        assert state["attempts"] == 0
        # 计数清零后日桶不再顶 cap
        assert rescue.should_run_rescue(
            tmp_path, now=now + rescue.RESCUE_MIN_INTERVAL_S + 1) is None


# ── 任务书 ───────────────────────────────────────────────────────────

class TestBuildRescueTask:
    def test_task_anchors(self, tmp_path):
        text = rescue.build_rescue_task(tmp_path / "fenix-harness-v0.2.3",
                                        {"reason": "apply-failed",
                                         "failed_stage": "swap",
                                         "error": "WinError 32"}, _st())
        # 任务书按平台分支生成（b2b02ba21d68）：公共锚点 + 平台专属承载/排查段
        common = (
            "--framework-root",        # 父目录 cwd 直调编排入口
            "--source", "rescue",
            "desktop-rebind",
            "fenix-harness-update-staging",
            "rescue-result.md",
            "WinError 32",
        )
        windows = (
            ".fenix\\stop",            # 旗标停树（无提权）
            "nssm start fenix-dashboard",
        )
        posix = (
            ".fenix/stop",             # 旗标停树（无提权）
            "journalctl",
        )
        for anchor in common + (windows if rescue.pal.IS_WINDOWS else posix):
            assert anchor in text, anchor


# ── 派生装配（不真派生） ─────────────────────────────────────────────

class TestSpawnRescueAgent:
    def _patch(self, monkeypatch, tmp_path, captured):
        monkeypatch.setattr(rescue, "_resolve_dsh", lambda: ["dsh"])
        monkeypatch.setattr(rescue, "sys_executable", lambda: "py")
        monkeypatch.setattr(rescue.pal, "spawn_detached",
                            lambda cmd, cwd=None, env=None: captured.update(
                                cmd=cmd, cwd=cwd, env=env) or type(
                                "P", (), {"pid": 4321})())

    def test_spawn_assembly(self, monkeypatch, tmp_path):
        captured = {}
        self._patch(monkeypatch, tmp_path, captured)
        r = rescue.spawn_rescue_agent(tmp_path / "fenix-harness-v0.2.3",
                                      {"reason": "apply-failed",
                                       "failed_stage": "swap", "error": "x"},
                                      _st(), update_dir=tmp_path)
        assert r["ok"] is True and r["pid"] == 4321
        cmd, env = captured["cmd"], captured["env"]
        assert cmd[0] == "py" and cmd[1] == "-c"
        assert "headless" in cmd and "danger-full-access" in cmd
        assert captured["cwd"] == str((tmp_path / "fenix-harness-v0.2.3").parent)
        assert env["FENIX_RESCUE_CWD"] == str((tmp_path / "fenix-harness-v0.2.3").parent)
        assert env["FENIX_RESCUE_TASK"] == r["task_path"]
        assert env["FENIX_RESCUE_LOG"] == r["log_path"]
        # 任务书落盘且含全权标记
        task = open(r["task_path"], encoding="utf-8").read()
        assert "danger-full-access" in task or "全权" in task
        # launcher 代码弹 env 键（子进程环境干净）
        assert "FENIX_RESCUE_CWD" in cmd[2] and "os._exit(0)" in cmd[2]

    def test_dsh_missing_degrades_with_task_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(rescue, "_resolve_dsh", lambda: None)
        r = rescue.spawn_rescue_agent(tmp_path / "fenix-harness",
                                      {"reason": "apply-failed",
                                       "failed_stage": "swap", "error": ""},
                                      _st(), update_dir=tmp_path)
        assert r["ok"] is False and "dsh" in r["error"]
        assert r["task_path"] and open(r["task_path"], encoding="utf-8").read()


# ── maybe_spawn 总门禁 ───────────────────────────────────────────────

class TestMaybeSpawnRescue:
    def _write_status(self, tmp_path):
        sp = tmp_path / "status.json"
        sp.write_text(json.dumps(_st()), encoding="utf-8")
        return sp

    def test_env_disable_short_circuits(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FENIX_RESCUE_DISABLE", "1")
        called = []
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda *a, **k: called.append(1) or {"ok": True})
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=self._write_status(tmp_path),
            update_dir=tmp_path) is None
        assert not called

    def test_disabled_config_skips(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        monkeypatch.setattr(rescue, "load_update_config",
                            lambda: type("C", (), {"enabled": False})())
        called = []
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda *a, **k: called.append(1) or {"ok": True})
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=self._write_status(tmp_path),
            update_dir=tmp_path) is None
        assert not called

    def test_no_failure_no_spawn(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        sp = tmp_path / "status.json"
        fresh = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        sp.write_text(json.dumps(_st("running", started_at=fresh)),
                      encoding="utf-8")
        called = []
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda *a, **k: called.append(1) or {"ok": True})
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=sp,
            update_dir=tmp_path) is None
        assert not called

    def test_failure_spawns_and_records(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        monkeypatch.setattr(rescue, "load_update_config",
                            lambda: type("C", (), {"enabled": True})())
        seen = {}
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda root, reason, st, update_dir=None:
                            seen.update(root=root, reason=reason) or
                            {"ok": True, "task_path": "t", "log_path": "l"})
        r = rescue.maybe_spawn_rescue(
            framework_root=tmp_path / "fenix-harness-v0.2.3",
            status_path=self._write_status(tmp_path), update_dir=tmp_path)
        assert r and r["ok"] is True
        assert seen["root"] == tmp_path / "fenix-harness-v0.2.3"
        assert seen["reason"]["reason"] == "apply-failed"
        state = rescue.load_rescue_state(tmp_path)
        assert state["attempts"] == 1 and state["last_rescue_ts"]

    def test_frequency_gate_blocks_second(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        monkeypatch.setattr(rescue, "load_update_config",
                            lambda: type("C", (), {"enabled": True})())
        calls = []
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda *a, **k: calls.append(1) or {"ok": True})
        sp = self._write_status(tmp_path)
        first = rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=sp, update_dir=tmp_path)
        second = rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=sp, update_dir=tmp_path)
        assert first and first.get("ok") is True
        assert second is not None and "skipped" in second and not calls.count(2)
        assert len(calls) == 1

    def test_reason_hint_overrides_needs(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        monkeypatch.setattr(rescue, "load_update_config",
                            lambda: type("C", (), {"enabled": True})())
        seen = {}
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda root, reason, st, update_dir=None:
                            seen.update(reason=reason) or {"ok": True})
        sp = tmp_path / "status.json"
        sp.write_text("{}", encoding="utf-8")  # 无 apply 段，needs 返回 None
        rescue.maybe_spawn_rescue(framework_root=tmp_path, status_path=sp,
                                  update_dir=tmp_path,
                                  reason_hint={"reason": "manual"})
        assert seen["reason"] == {"reason": "manual"}

    def test_reason_hint_cannot_bypass_failed_gates(self, monkeypatch, tmp_path):
        # 门禁总口径单源（code-review 3fe28b312e69）：reason_hint 只替代
        # needs_rescue 的「是否需要」判定，form=source 豁免与 failed_stage
        # 白名单两道结构门仍按快照复算——命中任一门时不派生。
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        monkeypatch.setattr(rescue, "load_update_config",
                            lambda: type("C", (), {"enabled": True})())
        called = []
        monkeypatch.setattr(rescue, "spawn_rescue_agent",
                            lambda *a, **k: called.append(1) or {"ok": True})
        st_source = _st()
        st_source["updates"]["framework"]["form"] = rescue.FORM_SOURCE
        sp = tmp_path / "status-source.json"
        sp.write_text(json.dumps(st_source), encoding="utf-8")
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=sp, update_dir=tmp_path,
            reason_hint={"reason": "apply-failed"}) is None
        sp2 = tmp_path / "status-preflight.json"
        sp2.write_text(json.dumps(_st(failed_stage="preflight")),
                       encoding="utf-8")
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path, status_path=sp2, update_dir=tmp_path,
            reason_hint={"reason": "apply-failed"}) is None
        assert not called

    def test_never_raises_on_garbage(self, monkeypatch, tmp_path):
        monkeypatch.delenv("FENIX_RESCUE_DISABLE", raising=False)
        # status 路径不存在 / 垃圾内容 → 不抛、不派生
        assert rescue.maybe_spawn_rescue(
            framework_root=tmp_path,
            status_path=tmp_path / "absent.json",
            update_dir=tmp_path) is None


# ── sc query 解析（windows_list_services） ───────────────────────────

_SC_SAMPLE = """SERVICE_NAME: fenix-dashboard
DISPLAY_NAME: fenix-dashboard
STATE              : 4  RUNNING

SERVICE_NAME: fenix-harness-myproj-a1b2c3
STATE              : 4  RUNNING

SERVICE_NAME: fenix-harness-old-9z
STATE              : 1  STOPPED

SERVICE_NAME: kubelet
STATE              : 4  RUNNING
"""


class TestWindowsListServices:
    def test_parse_and_prefix_filter(self, monkeypatch):
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh.pal, "IS_WINDOWS", True)
        monkeypatch.setattr(sh, "_run_sc", lambda args, timeout=15: type(
            "R", (), {"returncode": 0, "stdout": _SC_SAMPLE, "stderr": ""})())
        out = windows_list_services("fenix-harness")
        assert out == {"fenix-harness-myproj-a1b2c3": "RUNNING",
                       "fenix-harness-old-9z": "STOPPED"}

    def test_non_windows_empty(self, monkeypatch):
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh.pal, "IS_WINDOWS", False)
        assert windows_list_services("fenix-harness") == {}

    def test_sc_failure_empty(self, monkeypatch):
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh.pal, "IS_WINDOWS", True)
        monkeypatch.setattr(sh, "_run_sc", lambda args, timeout=15: type(
            "R", (), {"returncode": 1060, "stdout": "", "stderr": "err"})())
        assert windows_list_services("fenix-harness") == {}


# ── 停/起面收编（Windows 分支，非 Windows 回归由既有套覆盖） ─────────

class TestStopStartUnitsFenixdSweep:
    def test_stop_sweeps_running_fenixd_services(self, monkeypatch):
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        monkeypatch.setattr(sua.pal, "IS_WINDOWS", True)
        monkeypatch.setattr(sh, "windows_list_services", lambda prefix: {
            "fenix-harness-myproj-a1": "RUNNING", "fenix-harness-idle-b2": "STOPPED"})
        stopped = []
        monkeypatch.setattr(sh, "windows_service_stop",
                            lambda service="fenix-dashboard": stopped.append(service))
        monkeypatch.setattr(sh, "windows_service_wait_stopped", lambda **k: True)
        # dashboard 未承载（False）→ 只走 fenix-harness-* 收编面
        result = sua._default_stop_units([], False)
        assert stopped == ["fenix-harness-myproj-a1"]
        assert result["errors"] == []

    def test_start_revives_stopped_fenixd_services(self, monkeypatch):
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        monkeypatch.setattr(sua.pal, "IS_WINDOWS", True)
        monkeypatch.setattr(sh, "windows_list_services", lambda prefix: {
            "fenix-harness-myproj-a1": "STOPPED", "fenix-harness-live-b2": "RUNNING"})
        started = []

        def _start(service="fenix-dashboard"):
            if service == "fenix-harness-already":
                raise sh.SystemdHostingError("sc start 失败: ... 1056 ...")
            started.append(service)

        monkeypatch.setattr(sh, "windows_service_start", _start)
        result = sua._default_start_units([], False)
        assert started == ["fenix-harness-myproj-a1"]
        assert result["errors"] == []

    def test_stop_sweep_error_collected(self, monkeypatch):
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        monkeypatch.setattr(sua.pal, "IS_WINDOWS", True)
        monkeypatch.setattr(sh, "windows_list_services", lambda prefix: {
            "fenix-harness-stuck": "RUNNING"})

        def _boom(service="fenix-dashboard"):
            raise sh.SystemdHostingError("sc stop 失败: access denied")

        monkeypatch.setattr(sh, "windows_service_stop", _boom)
        monkeypatch.setattr(sh, "windows_service_wait_stopped", lambda **k: True)
        result = sua._default_stop_units([], False)
        assert any("fenix-harness-stuck" in e for e in result["errors"])
