"""tests/test_integration_verify.py — 集成验证车道核心契约测试（add-integration-verify 1.4）。

覆盖：
- 轮次台账生命周期与判词写入（create/read/update/finish/实时判词流合并/
  终态采纳 adopt_verdicts）
- 声明值布尔校验（validate_declaration_value + 提升 precheck lint 拒绝非法值）
- 探测双面承接（registry + describe 双面命中；任一面未命中统一未安装）
- 缺席 infra 失败（工位未安装 → 轮次 failed(infra) 落账、零容器、零未捕获异常）
- 并发排队上限（iv.max_parallel 默认 2；第 3 轮排队、槽位释放后排水）
- done SPEC 追加轮不改变既有状态与结论（gate=False、STATE 零写）
- 孤儿端点收敛（iv- 前缀且无活跃轮对应 → 销毁；活跃轮端点保留）
- 终止轮销毁容器（用户终止 → stopped + destroy 调用 + 判词不被采纳覆写）
- 解耦守卫（design D7）：core/ 树内 -m playgroup CLI 字面量仅车道本体；
  daemon/验证/派发车道零 import

探测与 CLI 调用全部经参数注入 fake（probe_fn/create_fn/destroy_fn/spawn_fn），
测试不依赖真实 playgroup（缺席机器同样全绿）。
"""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import integration_verify as iv


# ── 测试基建 ────────────────────────────────────────────────────────────


class _StubSM:
    """最小 STATE 桩：read_one 按注册表返回条目。"""

    def __init__(self, entries: dict | None = None):
        self.entries = entries or {}

    def read_one(self, spec):
        return self.entries.get(spec)


def _make_lane(tmp_path, *, installed=True, sm=None, spawn_fn=None,
               max_parallel=2, scenarios=None, create_fn=None, destroy_fn=None):
    """构造注入 fake 的车道；返回 (lane, calls)。calls 记录容器操作调用。"""
    calls = {"create": [], "destroy": [], "spawn": []}
    probe = {"installed": installed,
             "endpoints": [{"id": "win11", "kind": "container",
                            "health": "healthy", "viewer": True}]} if installed else \
            {"installed": False, "endpoints": []}

    def _probe():
        return probe

    def _create(spec, round_no):
        calls["create"].append((spec, round_no))
        return (iv.expected_endpoint(spec, round_no), "")

    def _destroy(endpoint):
        calls["destroy"].append(endpoint)
        return (True, "")

    if spawn_fn is None:
        def _default_spawn(prompt, timeout):
            calls["spawn"].append(prompt[:50])
            return "ok"

        spawn_fn = _default_spawn
    else:
        orig = spawn_fn

        def _wrap(prompt, timeout):
            calls["spawn"].append(prompt[:50])
            return orig(prompt, timeout)

        spawn_fn = _wrap
    if create_fn is not None:
        orig_c = create_fn

        def _c(spec, round_no):
            calls["create"].append((spec, round_no))
            return orig_c(spec, round_no)

        create_fn = _c
    else:
        create_fn = _create
    if destroy_fn is not None:
        orig_d = destroy_fn

        def _d(endpoint):
            calls["destroy"].append(endpoint)
            return orig_d(endpoint)

        destroy_fn = _d
    else:
        destroy_fn = _destroy

    lane = iv.IntegrationVerifyLane(
        tmp_path, config={"iv.max_parallel": max_parallel},
        probe_fn=_probe, create_fn=create_fn, destroy_fn=destroy_fn,
        spawn_fn=spawn_fn, repo_dir=str(tmp_path / "pg-repo"),
    )
    lane.set_state_machine(sm or _StubSM())
    return lane, calls


def _write_spec_scenarios(tmp_path, spec="demo-spec", scenarios=3):
    """写 SPEC 目录 tasks.md 集成场景声明。"""
    d = tmp_path / "spec" / "changes" / spec
    d.mkdir(parents=True, exist_ok=True)
    items = "\n".join(f"- 场景{i}：验证交付物 {i}" for i in range(1, scenarios + 1))
    (d / "tasks.md").write_text(
        f"# 任务\n\n## 集成场景\n\n{items}\n\n## 其他\n\n- 无关条目\n",
        encoding="utf-8",
    )
    return d


def _wait_terminal(tmp_path, spec, round_no, timeout=5.0):
    """轮询至轮次终态（执行线程异步收尾；5s 上限适配 10s 单用例硬门）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = iv.read_round(tmp_path, spec, round_no)
        if r and r.get("status") in iv.ROUND_TERMINAL_STATUSES:
            return r
        time.sleep(0.05)
    raise AssertionError(f"轮次未在 {timeout}s 内落终态: {iv.read_round(tmp_path, spec, round_no)}")


# ── 轮次台账生命周期与判词写入 ──────────────────────────────────────────


class TestRoundLedger:
    def test_create_read_update_finish_round(self, tmp_path):
        rec = iv.create_round(tmp_path, "demo", iv.TRIGGER_DECLARED, True,
                              [{"id": "1", "name": "场景1"}], "spec声明")
        assert rec["round"] == 1
        assert rec["status"] == iv.ROUND_QUEUED
        assert rec["expected_endpoint"] == "iv-demo-1"
        assert rec["gate"] is True
        # 读回一致
        got = iv.read_round(tmp_path, "demo", 1)
        assert got["trigger"] == iv.TRIGGER_DECLARED
        # 第二轮号递增
        rec2 = iv.create_round(tmp_path, "demo", iv.TRIGGER_USER_RESEND, True, [], "")
        assert rec2["round"] == 2
        # update 合并写
        upd = iv.update_round(tmp_path, "demo", 1, {"endpoint": "iv-demo-1"})
        assert upd["endpoint"] == "iv-demo-1"
        # finish 落终态 + duration
        fin = iv.finish_round(tmp_path, "demo", 1, iv.ROUND_PASSED)
        assert fin["status"] == "passed"
        assert fin["finished_at"]
        assert fin["duration_seconds"] is not None
        assert fin["failure_kind"] is None
        # 缺失条目 update 返回 None
        assert iv.update_round(tmp_path, "demo", 99, {"x": 1}) is None

    def test_corrupt_round_file_skipped(self, tmp_path):
        d = iv.iv_dir(tmp_path, "demo")
        d.mkdir(parents=True)
        (d / "1.json").write_text("{broken json", encoding="utf-8")
        (d / "2.json").write_text(json.dumps({"round": 2, "status": "passed"}), encoding="utf-8")
        (d / "3.json").write_text(json.dumps(["not", "dict"]), encoding="utf-8")
        rounds = iv.read_rounds(tmp_path, "demo")
        assert [r["round"] for r in rounds] == [2]  # 损坏条目跳过不中断

    def test_progress_stream_and_merged_view(self, tmp_path):
        iv.create_round(tmp_path, "demo", iv.TRIGGER_DONE_APPEND, False,
                        [{"id": "1", "name": "场景1"}, {"id": "2", "name": "场景2"}], "")
        p = iv._progress_path(tmp_path, "demo", 1)
        lines = [
            json.dumps({"scenario": 1, "name": "场景1", "status": "pass", "note": "ok", "ts": "t1"}),
            "not json",  # 坏行跳过
            json.dumps({"scenario": 2, "name": "场景2", "status": "fail", "note": "句柄定位超时", "ts": "t2"}),
        ]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        view = iv.merged_round_view(tmp_path, "demo", 1)
        assert view["progress"] == {"done": 2, "total": 2}
        assert len(view["verdicts"]) == 2
        assert view["verdicts"][1]["status"] == "fail"
        # 文件缺失（空判词流）→ 台账原值
        assert iv.merged_round_view(tmp_path, "demo", 2) is None

    def test_adopt_verdicts_fail_wins(self, tmp_path):
        iv.create_round(tmp_path, "demo", iv.TRIGGER_DONE_APPEND, False,
                        [{"id": "1", "name": "场景1"}], "")
        p = iv._progress_path(tmp_path, "demo", 1)
        p.write_text(
            json.dumps({"scenario": 1, "status": "fail", "note": "超时"}) + "\n",
            encoding="utf-8",
        )
        status, verdicts = iv.adopt_verdicts(tmp_path, "demo", 1)
        assert status == iv.ROUND_FAILED
        assert verdicts[0]["status"] == "fail"
        # result.json 兜底（判词流缺失时）
        p.unlink()
        rd = iv.iv_dir(tmp_path, "demo")
        (rd / "round-1.result.json").write_text(json.dumps({
            "status": "failed", "summary": "场景1失败",
            "scenarios": [{"scenario": 1, "status": "fail", "note": "超时"}],
        }), encoding="utf-8")
        status, verdicts = iv.adopt_verdicts(tmp_path, "demo", 1)
        assert status == iv.ROUND_FAILED and len(verdicts) == 1

    def test_extract_integration_scenarios_spec_declared(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        items, source = iv.extract_integration_scenarios(tmp_path, "demo-spec")
        assert source == "spec声明"
        assert len(items) == 3
        assert "场景1" in items[0]["name"]

    def test_extract_scenarios_fallback_deliverables(self, tmp_path):
        d = tmp_path / "spec" / "changes" / "demo"
        d.mkdir(parents=True)
        (d / "tasks.md").write_text(
            "## Deliverables\n\n```yaml\n- path: core/foo.py\n  kind: new\n- path: core/bar.py\n  kind: modify\n```\n",
            encoding="utf-8",
        )
        items, source = iv.extract_integration_scenarios(tmp_path, "demo")
        assert source == "交付物冒烟清单"
        assert len(items) == 2 and "core/foo.py" in items[0]["name"]


# ── 声明值校验（提升预检布尔门）─────────────────────────────────────────


class TestDeclarationValidation:
    def test_bool_and_missing_legal(self, tmp_path):
        assert iv.validate_declaration_value(None) == ""
        assert iv.validate_declaration_value(True) == ""
        assert iv.validate_declaration_value(False) == ""

    def test_illegal_values_rejected(self):
        for bad in ("yes", "true", 1, ["true"], {"v": True}):
            msg = iv.validate_declaration_value(bad)
            assert msg and "布尔" in msg

    def test_promotion_lint_rejects_illegal(self, tmp_path):
        from core.pm_engine.promotion import _lint_integration_verify

        d = tmp_path / "spec" / "changes" / "demo"
        d.mkdir(parents=True)
        logger = type("L", (), {"warning": staticmethod(lambda *a, **k: None)})
        (d / ".spec.yaml").write_text("integration_verify: 'yes'\n", encoding="utf-8")
        v = _lint_integration_verify(tmp_path, "demo", logger)
        assert v and "布尔" in v[0]
        (d / ".spec.yaml").write_text("integration_verify: true\n", encoding="utf-8")
        assert _lint_integration_verify(tmp_path, "demo", logger) == []
        (d / ".spec.yaml").write_text("title: x\n", encoding="utf-8")
        assert _lint_integration_verify(tmp_path, "demo", logger) == []

    def test_spec_declares_strict_true(self, tmp_path):
        d = tmp_path / "spec" / "changes" / "demo"
        d.mkdir(parents=True)
        (d / ".spec.yaml").write_text("integration_verify: 'true'\n", encoding="utf-8")
        assert iv.spec_declares_integration_verify(tmp_path, "demo") is False
        (d / ".spec.yaml").write_text("integration_verify: true\n", encoding="utf-8")
        assert iv.spec_declares_integration_verify(tmp_path, "demo") is True


# ── 探测双面承接 ────────────────────────────────────────────────────────


class TestProbe:
    def test_double_face_install(self, tmp_path, monkeypatch):
        monkeypatch.setattr(iv, "read_registry", lambda home=None: {"endpoints": []})
        monkeypatch.setattr(
            iv, "describe_workstation",
            lambda repo_dir=None: {"installed": True,
                                   "endpoints": [{"id": "win11", "health": "healthy",
                                                  "kind": "container", "viewer": "http://x"}]},
        )
        probe = iv.probe_workstation()
        assert probe["installed"] is True
        assert probe["endpoints"][0]["id"] == "win11"

    def test_any_face_miss_maps_not_installed(self, tmp_path, monkeypatch):
        # registry 面：缺失（read_registry None）→ 未安装且零 describe
        calls = []
        monkeypatch.setattr(iv, "read_registry", lambda home=None: None)
        monkeypatch.setattr(
            iv, "describe_workstation",
            lambda repo_dir=None: calls.append(1) or (_ for _ in ()).throw(AssertionError("不应 spawn")),
        )
        assert iv.probe_workstation() == {
            "installed": False, "endpoints": [], "capabilities": None}
        assert calls == []
        # describe 面：installed:false → 未安装
        monkeypatch.setattr(iv, "read_registry", lambda home=None: {"endpoints": []})
        monkeypatch.setattr(iv, "describe_workstation", lambda repo_dir=None: {"installed": False})
        assert iv.probe_workstation()["installed"] is False
        # describe 面：超时形态（None）→ 未安装
        monkeypatch.setattr(iv, "describe_workstation", lambda repo_dir=None: None)
        assert iv.probe_workstation()["installed"] is False

    def test_probe_exception_folded(self, tmp_path, monkeypatch):
        def _boom():
            raise RuntimeError("probe exploded")

        monkeypatch.setattr(iv, "read_registry", lambda home=None: _boom())
        assert iv.probe_workstation()["installed"] is False


# ── 缺席 infra 失败（缺席降级，design D7）──────────────────────────────


class TestAbsentInfraFailure:
    def test_start_round_infra_failed_without_container(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(tmp_path, installed=False)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        assert result["ok"] is False
        assert result["reason"] == "工位未安装"
        rec = iv.read_round(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_FAILED
        assert rec["failure_kind"] == "infra"
        assert "工位未安装" in rec["reason"]
        # 零容器操作、零 agent 会话
        assert calls["create"] == [] and calls["spawn"] == []
        # 终态钩子被触发（状态机流转入口）
        # （回调为模块级 None——此处仅断言落账，回调流转由 pm_engine 侧测试覆盖）

    def test_probe_exception_maps_infra_failure(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(tmp_path, installed=True)

        def _boom():
            raise RuntimeError("x")

        lane._probe_fn = _boom
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        assert result["ok"] is False
        rec = iv.read_round(tmp_path, "demo-spec", result["round"])
        assert rec["failure_kind"] == "infra"


# ── 并发排队上限（iv.max_parallel 默认 2）──────────────────────────────


class TestParallelQueue:
    def test_third_round_queued_then_drained(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        release = threading.Event()
        started = threading.Event()

        def _spawn(prompt, timeout):
            started.set()
            release.wait(10)
            return "ok"

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn, max_parallel=2)
        r1 = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        # 每 SPEC 轮互斥（round 26/27 实证）：同 SPEC 第二触发被拒，不建台账
        r_dup = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        assert r_dup["ok"] is False and r_dup["round"] is None
        assert "已有进行中的轮次" in r_dup["reason"]
        # 跨 SPEC 不受限（全局并发仍归 max_parallel）
        _write_spec_scenarios(tmp_path, spec="other-spec")
        r2 = lane.start_round("other-spec", iv.TRIGGER_DONE_APPEND)
        assert r2["ok"] is True
        # 等两轮进入执行（spawn 已被调用）
        deadline = time.time() + 5
        while time.time() < deadline and lane.active_count() < 2:
            time.sleep(0.02)
        assert lane.active_count() == 2
        _write_spec_scenarios(tmp_path, spec="third-spec")
        r3 = lane.start_round("third-spec", iv.TRIGGER_DONE_APPEND)
        assert r3["queued"] is True
        rec3 = iv.read_round(tmp_path, "third-spec", r3["round"])
        assert rec3["status"] == iv.ROUND_QUEUED
        # 槽位释放 → 排水启动第 3 轮（fail-closed 契约 item 882ccf57203d：
        # 排水前为 third-spec 轮补写 pass 判词，零产物不再假阳性 passed）
        iv.append_progress_lines(tmp_path, "third-spec", r3["round"], [
            {"scenario": 1, "name": "场景1", "status": "pass", "ts": "t"},
        ])
        release.set()
        rec3 = _wait_terminal(tmp_path, "third-spec", r3["round"])
        assert rec3["status"] == iv.ROUND_PASSED
        # 执行线程退出（含 finally 簿记清理）后 active_count 归零
        deadline = time.time() + 3
        while time.time() < deadline and lane.active_count() > 0:
            time.sleep(0.02)
        assert lane.active_count() == 0

    def test_default_max_parallel_is_two(self, tmp_path):
        lane = iv.IntegrationVerifyLane(tmp_path)
        assert lane.max_parallel == 2
        lane2 = iv.IntegrationVerifyLane(tmp_path, config={"iv.max_parallel": "bad"})
        assert lane2.max_parallel == 2
        lane3 = iv.IntegrationVerifyLane(tmp_path, config={"iv.max_parallel": 0})
        assert lane3.max_parallel == 2


# ── done SPEC 追加轮（不改变既有状态与结论）────────────────────────────


class TestDoneAppendRound:
    def test_trigger_signal_creates_non_gate_round(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        sm = _StubSM({"demo-spec": {"status": "done"}})

        def _spawn(prompt, timeout):
            # 会话写一条 pass 判词后收尾（fail-closed 契约，item 882ccf57203d：
            # 零产物不再假阳性 passed，替身需产出合法判词）
            p = iv._progress_path(tmp_path, "demo-spec", 1)
            p.write_text(
                json.dumps({"scenario": 1, "name": "场景1", "status": "pass",
                            "ts": "t"}) + "\n",
                encoding="utf-8",
            )
            return "ok"

        lane, calls = _make_lane(tmp_path, sm=sm, spawn_fn=_spawn)
        assert iv.write_trigger_request(tmp_path, "demo-spec") is True
        lane.consume_pending_requests()
        # 信号已消费删除
        assert not (iv._requests_dir(tmp_path) / iv.TRIGGER_REQUEST_FILENAME).exists()
        rec = _wait_terminal(tmp_path, "demo-spec", 1)
        assert rec["status"] == iv.ROUND_PASSED
        assert rec["gate"] is False  # done SPEC 的追加轮非 gate 轮
        assert rec["trigger"] == iv.TRIGGER_DONE_APPEND
        # STATE 桩零写（追加轮不触碰 SPEC 状态）
        assert sm.entries["demo-spec"]["status"] == "done"

    def test_trigger_signal_rejects_non_terminal(self, tmp_path):
        sm = _StubSM({"demo-spec": {"status": "implementing"}})
        lane, calls = _make_lane(tmp_path, sm=sm)
        iv.write_trigger_request(tmp_path, "demo-spec")
        lane.consume_pending_requests()
        # 非终态 SPEC：信号丢弃、零轮次零容器
        assert iv.read_rounds(tmp_path, "demo-spec") == []
        assert calls["create"] == []

    def test_second_signal_conflict(self, tmp_path):
        assert iv.write_trigger_request(tmp_path, "a") is True
        assert iv.write_trigger_request(tmp_path, "a") is False  # 单槽占用


# ── 孤儿端点收敛 ────────────────────────────────────────────────────────


class TestOrphanSweep:
    def test_orphan_destroyed_active_kept(self, tmp_path, monkeypatch):
        # 活跃轮持端点 iv-live-1；registry 有孤儿 iv-orphan-9 与非 iv 端点 win11
        rec = iv.create_round(tmp_path, "live", iv.TRIGGER_DECLARED, True, [], "")
        iv.update_round(tmp_path, "live", rec["round"], {
            "status": iv.ROUND_RUNNING, "endpoint": "iv-live-1",
        })
        monkeypatch.setattr(iv, "probe_workstation", lambda repo_dir=None: {
            "installed": True,
            "endpoints": [
                {"id": "iv-live-1", "kind": "container", "health": "healthy", "viewer": True},
                {"id": "iv-orphan-9", "kind": "container", "health": "stopped", "viewer": True},
                {"id": "win11", "kind": "container", "health": "healthy", "viewer": True},
            ],
        })
        destroyed = []
        swept = iv.sweep_orphan_endpoints(
            tmp_path, destroy_fn=lambda ep: destroyed.append(ep) or True
        )
        assert destroyed == ["iv-orphan-9"]
        assert swept == ["iv-orphan-9"]

    def test_not_installed_no_sweep(self, tmp_path, monkeypatch):
        monkeypatch.setattr(iv, "probe_workstation", lambda repo_dir=None: {
            "installed": False, "endpoints": [],
        })
        destroyed = []
        assert iv.sweep_orphan_endpoints(
            tmp_path, destroy_fn=lambda ep: destroyed.append(ep) or True
        ) == []
        assert destroyed == []  # 未安装不销毁（防「全部孤儿」误判）

    def test_startup_reconcile_marks_stale_rounds_stopped(self, tmp_path):
        rec = iv.create_round(tmp_path, "stale", iv.TRIGGER_DECLARED, True, [], "")
        iv.update_round(tmp_path, "stale", rec["round"], {
            "status": iv.ROUND_RUNNING, "endpoint": "iv-stale-1",
        })
        destroyed = []
        iv.reconcile_interrupted_rounds(
            tmp_path, destroy_fn=lambda ep: destroyed.append(ep) or True
        )
        got = iv.read_round(tmp_path, "stale", rec["round"])
        assert got["status"] == iv.ROUND_STOPPED
        assert got["operator"] == "system"
        assert destroyed == ["iv-stale-1"]


# ── 轮执行与终止 ────────────────────────────────────────────────────────


class TestRoundExecutionAndStop:
    def test_round_pass_flow_destroys_container(self, tmp_path):
        _write_spec_scenarios(tmp_path)

        def _spawn(prompt, timeout):
            # 会话写一条 pass 判词后收尾（fail-closed 契约，item 882ccf57203d）
            p = iv._progress_path(tmp_path, "demo-spec", 1)
            p.write_text(
                json.dumps({"scenario": 1, "name": "场景1", "status": "pass",
                            "ts": "t"}) + "\n",
                encoding="utf-8",
            )
            return "ok"

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn)
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_PASSED
        assert calls["create"] == [("demo-spec", 1)]
        assert calls["destroy"] == ["iv-demo-spec-1"]
        assert rec["endpoint"] == "iv-demo-spec-1"
        assert calls["spawn"] != []  # agent 会话已 spawn

    def test_scenario_fail_round_failed(self, tmp_path):
        _write_spec_scenarios(tmp_path, scenarios=2)

        def _spawn(prompt, timeout):
            # 会话写一条 fail 判词后收尾
            p = iv._progress_path(tmp_path, "demo-spec", 1)
            p.write_text(
                json.dumps({"scenario": 2, "name": "场景2", "status": "fail",
                            "note": "句柄定位超时", "ts": "t"}) + "\n",
                encoding="utf-8",
            )
            return "ok"

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn)
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_FAILED
        assert rec["failure_kind"] == "scenario"
        assert "句柄定位超时" in rec["reason"]

    def test_user_stop_destroys_container_and_stays_stopped(self, tmp_path):
        """用户终止：stopped + 容器销毁；采纳路径不覆写终态（竞态守卫）。"""
        _write_spec_scenarios(tmp_path)
        release = threading.Event()

        def _spawn(prompt, timeout):
            release.wait(10)
            return "ok"  # 会话最终「成功」——但轮已被终止，MUST NOT 覆写 passed

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn)
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        # 等执行线程进入 spawn（容器已建）；线程句柄先于 stop 取（stop 路径
        # 会从 _threads 摘除）
        deadline = time.time() + 5
        while time.time() < deadline and not calls["create"]:
            time.sleep(0.02)
        executor = lane._threads.get(r["round"])
        res = lane.stop_round("demo-spec", r["round"], operator="user")
        assert res["ok"] is True
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_STOPPED
        assert rec["operator"] == "user"
        assert "iv-demo-spec-1" in calls["destroy"]
        # 放开会话；采纳路径被竞态守卫拦截，终态不被覆写
        release.set()
        if executor is not None:
            executor.join(5)
        assert iv.read_round(tmp_path, "demo-spec", r["round"])["status"] == iv.ROUND_STOPPED

    def test_stop_queued_round_directly(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        release = threading.Event()

        def _spawn(prompt, timeout):
            release.wait(10)
            return "ok"

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn, max_parallel=1)
        r1 = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        deadline = time.time() + 5
        while time.time() < deadline and lane.active_count() < 1:
            time.sleep(0.02)
        _write_spec_scenarios(tmp_path, spec="other-spec")
        r2 = lane.start_round("other-spec", iv.TRIGGER_DECLARED)
        assert r2["queued"] is True
        res = lane.stop_round("other-spec", r2["round"], operator="user")
        assert res["ok"] is True
        rec = iv.read_round(tmp_path, "other-spec", r2["round"])
        assert rec["status"] == iv.ROUND_STOPPED
        assert calls["create"] == [("demo-spec", 1)]  # 排队轮从未建容器
        release.set()
        _wait_terminal(tmp_path, "demo-spec", r1["round"])

    def test_stop_terminal_round_idempotent_reject(self, tmp_path):
        rec = iv.create_round(tmp_path, "demo", iv.TRIGGER_DONE_APPEND, False, [], "")
        iv.finish_round(tmp_path, "demo", rec["round"], iv.ROUND_PASSED)
        lane, _ = _make_lane(tmp_path)
        res = lane.stop_round("demo", rec["round"])
        assert res["ok"] is False and "终态" in res["reason"]
        assert lane.stop_round("demo", 99)["ok"] is False

    def test_timeout_spawn_marks_stopped(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(tmp_path, spawn_fn=lambda p, t: "timeout")
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_STOPPED
        assert rec["operator"] == "timeout"
        assert calls["destroy"] == ["iv-demo-spec-1"]  # 超时轮容器销毁

    def test_stop_reaping_running_session_is_recorded_as_stopped(self, tmp_path):
        """用户终止杀掉在跑会话（exit 143、零判词）→ stopped（用户终止），不得记成会话失败。

        实证（2026-12-11 round 31/32）：stop_round 置旗标后由 3s 看门狗收割并落账，
        被杀会话却先一步让执行线程拿到 outcome=error（零判词）→ 抢先落 failed
        「agent 会话调用失败」。会话失败判定必须让位于已请求的终止。
        """
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(tmp_path)
        stopping = threading.Event()

        def _spawn(prompt, timeout):
            stopping.wait(10)  # 会话运行中用户点终止
            return "error"     # 会话被 SIGTERM（exit=143）且尚无任何判词

        lane._spawn_fn = _spawn
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        deadline = time.time() + 5
        while time.time() < deadline and not calls["spawn"]:
            time.sleep(0.02)
        assert lane.stop_round("demo-spec", r["round"], operator="user")["ok"] is True
        stopping.set()  # 看门狗 3s 窗口内，会话先被杀返回
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_STOPPED
        assert rec["operator"] == "user"
        assert rec["failure_kind"] is None
        assert "iv-demo-spec-1" in calls["destroy"]

    def test_spawn_error_marks_failed(self, tmp_path):
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(tmp_path, spawn_fn=lambda p, t: "error")
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_FAILED
        assert rec["failure_kind"] == "agent"

    def test_endpoint_mapping_fallback(self, tmp_path):
        """CLI 不支持自定义 id：实际端点 ≠ 期望名时台账映射兜底。"""
        _write_spec_scenarios(tmp_path)
        lane, calls = _make_lane(
            tmp_path,
            create_fn=lambda spec, n: ("pg-random-abc", ""),
        )
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["endpoint"] == "pg-random-abc"
        assert rec["endpoint_mapped"] is True
        assert rec["expected_endpoint"] == "iv-demo-spec-1"


# ── 终态回调（状态机流转解耦）───────────────────────────────────────────


class TestTerminalHook:
    def test_hook_invoked_on_terminal(self, tmp_path, monkeypatch):
        _write_spec_scenarios(tmp_path)
        seen = []
        monkeypatch.setattr(iv, "get_terminal_hook", lambda: (
            lambda proot, spec, rec: seen.append((spec, rec["round"], rec["status"]))
        ))

        def _spawn(prompt, timeout):
            # 会话写一条 pass 判词后收尾（fail-closed 契约，item 882ccf57203d）
            p = iv._progress_path(tmp_path, "demo-spec", 1)
            p.write_text(
                json.dumps({"scenario": 1, "name": "场景1", "status": "pass",
                            "ts": "t"}) + "\n",
                encoding="utf-8",
            )
            return "ok"

        lane, _ = _make_lane(tmp_path, spawn_fn=_spawn)
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        _wait_terminal(tmp_path, "demo-spec", r["round"])
        # 回调在 finish_round 之后由执行线程触发：轮询等（终态先于回调可见）
        deadline = time.time() + 3
        while time.time() < deadline and not seen:
            time.sleep(0.02)
        assert seen and seen[0][2] == "passed"

    def test_hook_exception_swallowed(self, tmp_path, monkeypatch):
        _write_spec_scenarios(tmp_path)

        def _boom(*a):
            raise RuntimeError("hook")

        monkeypatch.setattr(iv, "get_terminal_hook", lambda: _boom)

        def _spawn(prompt, timeout):
            # 会话写一条 pass 判词后收尾（fail-closed 契约，item 882ccf57203d）
            p = iv._progress_path(tmp_path, "demo-spec", 1)
            p.write_text(
                json.dumps({"scenario": 1, "name": "场景1", "status": "pass",
                            "ts": "t"}) + "\n",
                encoding="utf-8",
            )
            return "ok"

        lane, _ = _make_lane(tmp_path, spawn_fn=_spawn)
        r = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", r["round"])
        assert rec["status"] == iv.ROUND_PASSED  # 回调异常不阻断车道


# ── 解耦守卫（design D7，镜像 test_core_playgroup_decoupling_guard 白名单）──


class TestIntegrationVerifyDecouplingGuard:
    def test_cli_literal_only_in_lane_module(self):
        """``-m playgroup`` CLI 子进程字面量在 core/ 树内仅允许出现在
        集成验证车道本体与 dashboard 集成面家族（design D7）。"""
        repo = Path(__file__).resolve().parents[1]
        allowed = {
            "core/integration_verify.py",
            "core/dashboard/data/playgroup.py",
            "core/dashboard/routes/playgroup_routes.py",
            "core/dashboard/server.py",
        }
        violations = []
        for p in sorted((repo / "core").rglob("*.py")):
            rel = p.relative_to(repo).as_posix()
            if rel in allowed:
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except OSError:
                continue
            if "-m playgroup" in text:
                violations.append(rel)
        assert not violations, f"playgroup CLI 字面量越出白名单: {violations}"

    def test_core_lanes_do_not_import_lane_module(self):
        """核心车道（daemon 主链 pm_engine/verify_engine/dispatch）不得直接
        import core.integration_verify 的执行面——衔接仅经 engine 的事件回调
        与守卫白名单内的衔接点（_maybe_start_integration_verify / PMEngine
        装配段），防止验证管线对车道执行体的面状依赖。"""
        repo = Path(__file__).resolve().parents[1]
        # 衔接白名单：engine（事件回调+装配）、promotion（声明 lint）、
        # dashboard 数据面（summary/timeline）、dashboard 路由
        allowed_prefixes = (
            "core/pm_engine/engine.py",
            "core/pm_engine/promotion.py",
            "core/dashboard/",
        )
        violations = []
        for p in sorted((repo / "core").rglob("*.py")):
            rel = p.relative_to(repo).as_posix()
            if rel.startswith(allowed_prefixes) or rel == "core/integration_verify.py":
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except OSError:
                continue
            if "integration_verify" in text and ("import" in text):
                for line in text.splitlines():
                    if line.strip().startswith(("import", "from")) and "integration_verify" in line:
                        violations.append(f"{rel}: {line.strip()}")
        assert not violations, f"integration_verify import 越出衔接白名单: {violations}"


class _Completed:
    """subprocess.run 结果 stub（仅 returncode 形状，测试不需 stdout/stderr）。"""

    def __init__(self, returncode):
        self.returncode = returncode
        self.stdout = b""
        self.stderr = b""


class _PopenCompleted(_Completed):
    """create_container 自管超时循环用的 Popen stub（item 32b1185b2731 改造
    后 create 走 Popen + communicate 轮询；communicate 即返零字节输出）。"""

    def communicate(self, timeout=None):
        return b"", b""

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


class TestContainerProjectMode:
    """轮次容器 CLI 项目模式（修复：create 位置参数不被旧 CLI 接受；
    共享 compose 项目下第二轮会重建常规工位容器——必须 -p 项目隔离）。"""

    @staticmethod
    def _fake_run(monkeypatch, calls, returncode=0):
        # create（pal.spawn_detached 独立进程组形态，item 32b1185b2731）与
        # destroy/收尸/prune/banner（item 2dcd2c494ecd 起统一走 _cli_run_locked_safe
        # 的 spawn 缝）分别打桩——spawn 缝打 pal 门面（后端实现注入 api 模块
        # 命名空间，monkeypatch 作用域内替换并恢复）；run 缝仅余探测面 --json
        def fake_spawn(argv, cwd=None, env=None, *, new_session=True, **kw):
            calls.append(list(argv))
            return _PopenCompleted(returncode)

        def fake_run(argv, **kw):
            calls.append(list(argv))
            return _Completed(returncode)

        monkeypatch.setattr(iv.pal, "spawn_detached", fake_spawn)
        monkeypatch.setattr(iv.subprocess, "run", fake_run)

    def test_create_uses_name_and_project_flags(self, tmp_path, monkeypatch):
        """create 以 --name/--project/独立端口/--base-image 传参（不再位置传名）。"""
        calls = []
        self._fake_run(monkeypatch, calls)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        endpoint, err = iv.create_container("evo-code-fix-wave-precommit-gate", 1)
        assert err == ""
        assert endpoint == "iv-evo-code-fix-wave-precommit-gate-1"
        argv = calls[0]
        assert argv[1:4] == ["-m", "playgroup", "create"]
        assert "iv-evo-code-fix-wave-precommit-gate-1" in argv
        i = argv.index("--project")
        assert argv[i + 1] == "iv-evo-code-fix-wave-precommit-gate-1"
        for flag in ("--ssh-port", "--viewer-port", "--rdp-port"):
            assert flag in argv
        assert "--wait-timeout" in argv
        # 端口三者互不相同（内核分配）
        ports = [int(argv[argv.index(f) + 1])
                 for f in ("--ssh-port", "--viewer-port", "--rdp-port")]
        assert len(set(ports)) == 3

    def test_create_passes_base_image(self, tmp_path, monkeypatch):
        calls = []
        self._fake_run(monkeypatch, calls)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        iv.create_container("spec-a", 1, base_image="playgroup-windows:demo")
        assert "playgroup-windows:demo" in calls[0]
        assert calls[0][calls[0].index("--base-image") + 1] == "playgroup-windows:demo"

    def test_create_failure_sweeps_project(self, tmp_path, monkeypatch):
        """create 非零退出 → 项目收尸（destroy --project）+ infra 错误回传。"""
        calls = []
        self._fake_run(monkeypatch, calls, returncode=2)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        swept = []
        monkeypatch.setattr(iv, "_destroy_project_quiet",
                            lambda project, repo_dir=None: swept.append(project) or True)
        endpoint, err = iv.create_container("spec-a", 1)
        assert endpoint is None
        assert "非零退出" in err
        assert swept == ["iv-spec-a-1"]

    def test_destroy_iv_endpoint_passes_project(self, tmp_path, monkeypatch):
        """iv- 前缀端点销毁必须附 --project（防共享项目无差别 down 连坐）。"""
        calls = []
        self._fake_run(monkeypatch, calls)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        ok, err = iv.destroy_container("iv-spec-a-1")
        assert ok is True
        argv = calls[0]
        assert argv[1:4] == ["-m", "playgroup", "destroy"]
        assert argv[argv.index("--project") + 1] == "iv-spec-a-1"

    def test_destroy_non_iv_endpoint_no_project(self, tmp_path, monkeypatch):
        """常规端点（win11）销毁保持旧形态（无 --project）。"""
        calls = []
        self._fake_run(monkeypatch, calls)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        iv.destroy_container("win11")
        assert "--project" not in calls[0]

    def test_lane_default_create_carries_base_image(self, tmp_path, monkeypatch):
        """车道缺省 create 注入 iv.base_image 配置（缺省 dockurr/windows:latest 运行时基座）。"""
        captured = {}

        def fake_create(spec, round_no, repo_dir=None, base_image=None, **kw):
            captured["base_image"] = base_image
            return "iv-x-1", ""

        monkeypatch.setattr(iv, "create_container", fake_create)
        lane = iv.IntegrationVerifyLane(tmp_path)
        lane._create_fn("x", 1)
        assert captured["base_image"] == iv.DEFAULT_IV_BASE_IMAGE

    def test_compose_project_name_sanitized(self):
        assert iv._compose_project_name("iv-a-b-1") == "iv-a-b-1"
        assert iv._compose_project_name("IV Spec.1") == "iv-spec-1"
        assert iv._compose_project_name("") == "iv-round"


class TestSpawnAgentImportRobustness:
    """_spawn_agent 的 import 必须置于 try 之外（round 4 回归）：

    except OneShotCommunicateError 子句引用的符号若在 try 内导入失败，
    求值时名字未绑定，真实 ImportError 会被掩埋成 UnboundLocalError。
    """

    def test_import_failure_surfaces_import_error(self, tmp_path, monkeypatch):
        lane = iv.IntegrationVerifyLane(tmp_path)  # spawn_fn=None → 走 harness 路径
        import builtins

        real_import = builtins.__import__

        def broken(name, *args, **kwargs):
            if name.startswith("core.agent_runner.harness"):
                raise ImportError("simulated harness missing")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", broken)
        with pytest.raises(ImportError):
            lane._spawn_agent("提示词", "spec-a", 1)


# ── 孤儿自动销毁接线（2026-12-06 用户指令「孤儿卷要被自动销毁」）──────

@pytest.fixture(autouse=True)
def _no_real_prune(monkeypatch):
    """全模块缺省掐断 prune 后台线程的 subprocess（既有测试保持密闭）；
    接线测试自行覆写为记录桩。"""
    monkeypatch.setattr(iv.IntegrationVerifyLane, "_prune_orphans_async",
                        lambda self: None)


_ORIG_PRUNE = iv.IntegrationVerifyLane.__dict__["_prune_orphans_async"]


def _join_prune_thread(timeout=5.0):
    for t in threading.enumerate():
        if t.name == "iv-prune":
            t.join(timeout)


class TestOrphanPruneWiring:
    def test_start_round_triggers_prune(self, tmp_path, monkeypatch):
        lane, _calls = _make_lane(tmp_path, installed=False)
        seen = []

        def _rec(self, _seen=seen):
            _seen.append(True)

        monkeypatch.setattr(iv.IntegrationVerifyLane,
                            "_prune_orphans_async", _rec)
        lane.start_round("demo-spec", "user")
        assert seen == [True]

    def test_startup_reconcile_triggers_prune(self, tmp_path, monkeypatch):
        lane, _calls = _make_lane(tmp_path)
        seen = []

        def _rec(self, _seen=seen):
            _seen.append(True)

        monkeypatch.setattr(iv.IntegrationVerifyLane,
                            "_prune_orphans_async", _rec)
        lane.startup_reconcile()
        assert seen == [True]

    def test_prune_thread_invokes_cli_with_guard(self, tmp_path, monkeypatch):
        lane, _calls = _make_lane(tmp_path)
        monkeypatch.setattr(iv.IntegrationVerifyLane,
                            "_prune_orphans_async", _ORIG_PRUNE)
        seen = []

        def fake_run(argv, cwd=None, timeout=None, caller=None):
            # 替身缝随 item 2dcd2c494ecd 收敛：prune 已改走 _cli_run_locked_safe
            # 单点（pal.spawn_detached 进程组形态），打桩须打该缝而非 subprocess.run
            seen.append((list(argv), cwd, timeout))
            return subprocess.CompletedProcess(
                argv, 0, stdout=b'{"projects_removed": []}', stderr=b"")

        monkeypatch.setattr(iv, "_cli_run_locked_safe", fake_run)
        lane._prune_orphans_async()
        _join_prune_thread()
        assert seen, "prune 线程未执行 CLI"
        argv, cwd, timeout = seen[0]
        assert argv[:4] == [sys.executable, "-m", "playgroup", "prune"]
        assert "--max-age" in argv and "3600" in argv
        assert cwd == str(tmp_path / "pg-repo")
        assert timeout == 600.0

    def test_prune_thread_swallows_timeout(self, tmp_path, monkeypatch):
        lane, _calls = _make_lane(tmp_path)
        monkeypatch.setattr(iv.IntegrationVerifyLane,
                            "_prune_orphans_async", _ORIG_PRUNE)
        logs = []

        class _Logger:
            def warning(self, tag, msg):
                logs.append(("warning", msg))

            def info(self, tag, msg):
                logs.append(("info", msg))

        lane.logger = _Logger()

        def boom(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="prune", timeout=600)

        monkeypatch.setattr(iv, "_cli_run_locked_safe", boom)
        lane._prune_orphans_async()
        _join_prune_thread()
        assert any(lv == "warning" and "prune" in msg for lv, msg in logs)

    def test_prune_thread_logs_nonzero_rc_as_warning(self, tmp_path, monkeypatch):
        lane, _calls = _make_lane(tmp_path)
        monkeypatch.setattr(iv.IntegrationVerifyLane,
                            "_prune_orphans_async", _ORIG_PRUNE)
        logs = []

        class _Logger:
            def warning(self, tag, msg):
                logs.append(("warning", msg))

            def info(self, tag, msg):
                logs.append(("info", msg))

        lane.logger = _Logger()
        monkeypatch.setattr(
            iv.subprocess, "run",
            lambda *a, **k: subprocess.CompletedProcess(a[0], 1,
                                                        stdout=b"[]",
                                                        stderr=b"down rc=1"))
        lane._prune_orphans_async()
        _join_prune_thread()
        assert any(lv == "warning" for lv, _ in logs)


# ── 探测瘦身 / 运行时基座 / 台账计时字段 ────────────────────────────────
# （playgroup-overlay-round-storage：轮次工位改金盘 + overlay 后的车道侧适配）

class TestShallowProbeAndLedgerTiming:
    def test_describe_workstation_uses_shallow(self, monkeypatch):
        """车道探测只要「是否安装 + 端点清单」：describe 走 --shallow。

        深探测对每个不可达端点各等一次 TCP 超时（physical + img-verify 双不可达
        ≈6s+），每次触发与 create/destroy 前后映射都要付这份钱。
        """
        captured = {}
        monkeypatch.setattr(iv, "read_registry", lambda home=None: {"endpoints": []})

        def fake_cli_run(args, repo_dir=None, timeout=iv.PROBE_TIMEOUT_SECONDS):
            captured["args"] = list(args)
            return {"installed": True,
                    "endpoints": [{"id": "win11", "kind": "container"}]}

        monkeypatch.setattr(iv, "_cli_run", fake_cli_run)
        assert iv.probe_workstation()["installed"] is True
        assert captured["args"] == ["describe", "--shallow"]

    def test_default_base_image_is_dockur_runtime(self):
        """系统盘由金盘提供，车道缺省运行时基座是 dockurr/windows:latest（非烘焙镜像）。"""
        assert iv.DEFAULT_IV_BASE_IMAGE == "dockurr/windows:latest"

    def test_round_ledger_records_phase_at(self, tmp_path):
        """台账记录各阶段时刻：creating → agent 即轮次启动耗时，不必再从外部日志反推。"""
        lane, _ = _make_lane(tmp_path)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND,
                                  requested_at="2026-12-11T00:00:00+00:00")
        assert result["ok"] is True
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["requested_at"] == "2026-12-11T00:00:00+00:00"
        assert set(rec["phase_at"]) == {"creating", "agent"}
        from core.timelib import parse_ts
        creating, agent = parse_ts(rec["phase_at"]["creating"]), parse_ts(rec["phase_at"]["agent"])
        assert creating is not None and agent is not None and agent >= creating
        assert rec["endpoint"] == iv.expected_endpoint("demo-spec", result["round"])

    def test_round_ledger_requested_at_absent_without_signal(self, tmp_path):
        lane, _ = _make_lane(tmp_path)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["requested_at"] is None

    def test_trigger_signal_requested_at_reaches_ledger(self, tmp_path):
        """dashboard 触发信号的 requested_at 透传进台账（触发→建账的探测耗时可见）。"""
        lane, _ = _make_lane(tmp_path, sm=_StubSM({"demo-spec": {"status": "pushed"}}))
        lane._handle_trigger_signal({"spec": "demo-spec",
                                     "requested_at": "2026-12-11T01:02:03+00:00"})
        rec = _wait_terminal(tmp_path, "demo-spec", 1)
        assert rec["requested_at"] == "2026-12-11T01:02:03+00:00"

    def test_create_timeout_covers_playgroup_create_budget_chain(self):
        """车道 create 子进程超时须覆盖 playgroup create 的最坏等待链。

        链 = 跨进程串行锁等待（PLAYGROUP_CREATE_LOCK_TIMEOUT 缺省 900s）+ IO 压力
        预检（PLAYGROUP_IO_PRESSURE_WAIT 缺省 60s）+ compose up 预算（2400s）+ SSH
        就绪等待（IV_ROUND_SSH_WAIT_SECONDS）。链长于超时会把仍在排队/引导的
        create 误杀成 infra 失败（playgroup 侧缺省值变更时同步本哨兵）。
        """
        chain = 900 + 60 + 2400 + iv.IV_ROUND_SSH_WAIT_SECONDS
        assert iv.CONTAINER_CREATE_TIMEOUT_SECONDS >= chain


class TestVerdictReceiptTimestamps:
    """判词接收时刻由车道记录（round 28 实证：agent 自填的判词 ts 比实际晚 25
    分钟，耗时分析只能靠外部日志反推）。台账 ``verdict_received_at`` 记录车道
    首次见到某场景判词的时刻：只增不改、非法判词行不计、终态轮不再写。"""

    WRONG_TS = "2099-01-01T00:00:00Z"

    def _round(self, tmp_path, scenarios=2):
        iv.create_round(tmp_path, "demo-spec", iv.TRIGGER_DONE_APPEND, False,
                        [{"id": str(i), "name": f"场景{i}"} for i in range(1, scenarios + 1)],
                        "交付物冒烟清单")

    def test_new_round_ledger_initializes_receipt_map(self, tmp_path):
        self._round(tmp_path)
        assert iv.read_round(tmp_path, "demo-spec", 1)["verdict_received_at"] == {}

    def test_receipt_records_first_seen_time_once(self, tmp_path):
        self._round(tmp_path)
        iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                 [{"scenario": 1, "status": "pass", "ts": self.WRONG_TS}])
        got = iv.record_verdict_receipts(tmp_path, "demo-spec", 1)
        assert set(got) == {"1"}
        assert got["1"] != self.WRONG_TS
        from core.timelib import parse_ts
        assert abs(time.time() - parse_ts(got["1"]).timestamp()) < 60
        time.sleep(0.02)
        assert iv.record_verdict_receipts(tmp_path, "demo-spec", 1)["1"] == got["1"]
        iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                 [{"scenario": 2, "status": "fail", "ts": self.WRONG_TS}])
        got2 = iv.record_verdict_receipts(tmp_path, "demo-spec", 1)
        assert set(got2) == {"1", "2"} and got2["1"] == got["1"]
        assert iv.read_round(tmp_path, "demo-spec", 1)["verdict_received_at"] == got2

    def test_receipt_skips_invalid_lines_and_terminal_rounds(self, tmp_path):
        self._round(tmp_path)
        iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                 [{"scenario": 1, "status": "bogus", "ts": "x"},
                                  {"status": "pass"},
                                  {"scenario": "abc", "status": "pass"}])
        assert iv.record_verdict_receipts(tmp_path, "demo-spec", 1) == {}
        # passed 变体与台账判词同一套归一：合法判词行照记
        iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                 [{"scenario": 1, "status": "passed", "ts": "x"}])
        assert set(iv.record_verdict_receipts(tmp_path, "demo-spec", 1)) == {"1"}
        iv.finish_round(tmp_path, "demo-spec", 1, iv.ROUND_PASSED)
        iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                 [{"scenario": 2, "status": "pass", "ts": "x"}])
        assert "2" not in iv.read_round(tmp_path, "demo-spec", 1)["verdict_received_at"]

    def test_lane_stamps_verdict_written_mid_session(self, tmp_path, monkeypatch):
        """会话中途写入的判词由看门狗在会话内打戳（早于轮次 finished_at）。"""
        monkeypatch.setattr(iv.VerdictReceiptWatcher, "POLL_SECONDS", 0.05)
        written = {}
        wrong = self.WRONG_TS

        def _spawn(prompt, timeout):
            iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                     [{"scenario": 1, "name": "场景1", "status": "pass",
                                       "note": "ok", "ts": wrong}])
            written["at"] = time.time()
            time.sleep(0.6)
            return "ok"

        lane, _ = _make_lane(tmp_path, spawn_fn=_spawn)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_PASSED
        assert set(rec["verdict_received_at"]) == {"1"}
        assert rec["verdict_received_at"]["1"] != wrong
        from core.timelib import parse_ts
        stamped = parse_ts(rec["verdict_received_at"]["1"]).timestamp()
        # 戳记落在写入之后的一个轮询间隔内（50ms 轮询 + 调度余量），且早于会话结束
        assert 0 <= stamped - written["at"] < 0.5

    def test_final_sweep_covers_verdict_written_at_session_end(self, tmp_path):
        """会话返回前一刻写入的判词（看门狗来不及轮询）由收尾补扫打戳。"""

        def _spawn(prompt, timeout):
            iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                     [{"scenario": 1, "name": "场景1", "status": "pass",
                                       "note": "ok", "ts": TestVerdictReceiptTimestamps.WRONG_TS}])
            return "ok"

        lane, _ = _make_lane(tmp_path, spawn_fn=_spawn)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_PASSED
        assert set(rec["verdict_received_at"]) == {"1"}


    def test_receipt_key_rejects_non_integral_scenario(self):
        """序号只接受可无损转整数的形态：2.5 不得截断成 "2" 抢占场景 2 的首次见到时刻。"""
        assert iv._receipt_key({"scenario": 2}) == "2"
        assert iv._receipt_key({"scenario": 2.0}) == "2"
        assert iv._receipt_key({"scenario": "2"}) == "2"
        assert iv._receipt_key({"scenario": 2.5}) is None
        assert iv._receipt_key({"scenario": True}) is None
        assert iv._receipt_key({"scenario": None}) is None

    def test_watcher_start_failure_does_not_break_round(self, tmp_path, monkeypatch):
        """看门狗启动失败（如 can't start new thread）属观测面故障：轮次照常执行、
        落终态并销毁容器，不得误判为 agent 会话失败。"""

        def _boom(self):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(iv.VerdictReceiptWatcher, "start", _boom)

        def _spawn(prompt, timeout):
            iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                     [{"scenario": 1, "name": "场景1", "status": "pass",
                                       "note": "ok", "ts": "2026-12-11T00:00:00Z"}])
            return "ok"

        lane, calls = _make_lane(tmp_path, spawn_fn=_spawn)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_PASSED
        assert rec.get("failure_kind") is None
        assert calls["spawn"] and calls["destroy"]

    def test_watcher_reports_sweep_error_and_exits(self, tmp_path, monkeypatch):
        """看门狗轮询体异常：上报一次后退出（不静默、不外溢到轮次）。"""
        reported = []

        def _raise(*args, **kwargs):
            raise OSError("progress stream unreadable")

        monkeypatch.setattr(iv, "record_verdict_receipts", _raise)
        iv.create_round(tmp_path, "demo-spec", iv.TRIGGER_DONE_APPEND, False, [], "缺省冒烟")
        watcher = iv.VerdictReceiptWatcher(
            tmp_path, "demo-spec", 1,
            on_error=lambda msg: reported.append(msg))
        watcher.POLL_SECONDS = 0.01
        watcher.start()
        watcher.join(timeout=2)  # 轮询体异常后线程须自行退出
        assert not watcher.is_alive()
        assert len(reported) == 1 and "OSError" in reported[0]


class TestRoundBanner:
    """轮次开始的可见横幅：工位创建完成、agent 会话启动前，车道在工位桌面留一个
    「集成验证 round N 已开始」的说明窗口（run-visible --keep）。

    背景（round 37/38 实证）：观察者进入桌面后，agent 加载规范、探测工位、投递的
    头一两分钟里桌面上没有任何窗口——正是「VNC 进入桌面后完全看不到任何操作」的
    那一段。横幅是纯观测面：命令缺失（旧版 playgroup）或任何失败都不得影响轮次。
    """

    def _lane_with_recorded_calls(self, tmp_path, run_result):
        order = []
        monkey_calls = []

        def fake_run(argv, **kw):
            monkey_calls.append({"argv": list(argv), "kw": {k: v for k, v in kw.items()
                                                           if k in ("cwd", "timeout")}})
            order.append("banner")
            script = Path(argv[argv.index("--script") + 1])
            monkey_calls[-1]["script"] = script.read_text(encoding="utf-8")
            if isinstance(run_result, Exception):
                raise run_result
            return run_result

        def _spawn(prompt, timeout):
            order.append("spawn")
            iv.append_progress_lines(tmp_path, "demo-spec", 1,
                                     [{"scenario": 1, "name": "场景1", "status": "pass",
                                       "note": "ok", "ts": "2026-12-14T00:00:00Z"}])
            return "ok"

        return order, monkey_calls, fake_run, _spawn

    def test_banner_is_shown_between_create_and_session(self, tmp_path, monkeypatch):
        order, calls, fake_run, _spawn = self._lane_with_recorded_calls(
            tmp_path, subprocess.CompletedProcess([], 0, stdout=b"", stderr=b""))
        # 替身缝随 item 2dcd2c494ecd 收敛：banner 已改走 _cli_run_locked_safe 单点
        monkeypatch.setattr(iv, "_cli_run_locked_safe",
                            lambda argv, **kw: fake_run(argv, **kw))
        lane, lane_calls = _make_lane(tmp_path, spawn_fn=_spawn)
        result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_PASSED
        # 顺序：create（容器就绪）→ 横幅 → agent 会话
        assert lane_calls["create"] and order == ["banner", "spawn"]
        argv = calls[0]["argv"]
        endpoint = iv.expected_endpoint("demo-spec", result["round"])
        assert argv[:5] == [sys.executable, "-m", "playgroup", "run-visible", endpoint]
        assert "--keep" in argv and argv[argv.index("--script") + 1].endswith("banner.ps1")
        assert calls[0]["kw"]["cwd"] == str(tmp_path / "pg-repo")
        # 横幅文案交代轮次与 SPEC，并说明头一两分钟桌面无动作是正常的
        assert f"round {result['round']}" in calls[0]["script"] and "demo-spec" in calls[0]["script"]

    def test_banner_failure_or_missing_command_does_not_break_round(self, tmp_path, monkeypatch):
        for index, outcome in enumerate((
                subprocess.CompletedProcess([], 2, stdout=b"", stderr=b"unrecognized"),
                OSError("No such file"),
                subprocess.TimeoutExpired(["playgroup"], 90))):
            root = tmp_path / f"case{index}"
            root.mkdir()
            order, calls, fake_run, _spawn = self._lane_with_recorded_calls(root, outcome)
            monkeypatch.setattr(iv, "_cli_run_locked_safe",
                                lambda argv, **kw: fake_run(argv, **kw))
            lane, lane_calls = _make_lane(root, spawn_fn=_spawn)
            result = lane.start_round("demo-spec", iv.TRIGGER_DONE_APPEND)
            rec = _wait_terminal(root, "demo-spec", result["round"])
            assert rec["status"] == iv.ROUND_PASSED, outcome
            assert lane_calls["spawn"] and lane_calls["destroy"]


# ── 工位形态与能力门控（add-iv-workstation-flavors 1.1）────────────────


class TestFlavorNormalization:
    """形态常量、归一助手与能力门控判据。"""

    def test_flavor_constants_are_single_source(self):
        assert iv.IV_FLAVORS == ("windows", "windows-ssh", "linux-ssh", "android")
        assert iv.IV_DEFAULT_FLAVOR == "windows"
        assert iv.IV_FLAVOR_CAPABILITY == {
            "windows-ssh": "windows_ssh",
            "linux-ssh": "linux_ssh",
            "android": "android",
        }

    def test_normalize_legal_and_fallback(self):
        for flavor in iv.IV_FLAVORS:
            assert iv.normalize_iv_flavor(flavor) == flavor
        assert iv.normalize_iv_flavor(None) == "windows"
        assert iv.normalize_iv_flavor("") == "windows"
        assert iv.normalize_iv_flavor("  ") == "windows"
        assert iv.normalize_iv_flavor("macos") == "windows"
        assert iv.normalize_iv_flavor(123) == "windows"

    def test_resolve_priority_signal_over_config(self):
        # 显式信号形态 > 配置 > windows；信号非法回退配置
        assert iv.resolve_round_flavor("android", "linux-ssh") == "android"
        assert iv.resolve_round_flavor(None, "linux-ssh") == "linux-ssh"
        assert iv.resolve_round_flavor("", "linux-ssh") == "linux-ssh"
        assert iv.resolve_round_flavor("macos", "linux-ssh") == "linux-ssh"
        assert iv.resolve_round_flavor("macos", "macos") == "windows"
        assert iv.resolve_round_flavor(None, None) == "windows"
        assert iv.is_valid_iv_flavor("android") is True
        assert iv.is_valid_iv_flavor("macos") is False

    def test_availability_and_new_cli_detection(self):
        caps = {"windows_ssh": True, "linux_ssh": False, "android": True,
                "terminal": True}
        assert iv.flavor_available("windows", None) is True
        assert iv.flavor_available("windows-ssh", caps) is True
        assert iv.flavor_available("linux-ssh", caps) is False
        assert iv.flavor_available("android", caps) is True
        assert iv.flavor_available("linux-ssh", None) is False
        # 键存在即新版 CLI（值可为 false），不是能力值为真
        assert iv.has_new_capability_keys({"linux_ssh": False}) is True
        assert iv.has_new_capability_keys({}) is False
        assert iv.has_new_capability_keys(None) is False

    def test_probe_carries_capabilities(self, monkeypatch):
        monkeypatch.setattr(iv, "read_registry", lambda home=None: {"endpoints": []})
        monkeypatch.setattr(
            iv, "describe_workstation",
            lambda repo_dir=None: {
                "installed": True, "endpoints": [],
                "capabilities": {"windows_ssh": True, "terminal": True},
            },
        )
        probe = iv.probe_workstation()
        assert probe["capabilities"] == {"windows_ssh": True, "terminal": True}
        # 旧版 describe 无 capabilities → None（等价仅 windows）
        monkeypatch.setattr(
            iv, "describe_workstation",
            lambda repo_dir=None: {"installed": True, "endpoints": []},
        )
        assert iv.probe_workstation()["capabilities"] is None


class TestCreateContainerFlavors:
    """create 调用序列按形态表驱动；旧版 playgroup windows 逐字节不变。"""

    @staticmethod
    def _capture(monkeypatch):
        calls = []

        def fake_spawn(argv, cwd=None, env=None, *, new_session=True, **kw):
            calls.append(list(argv))
            return _PopenCompleted(0)

        monkeypatch.setattr(iv.pal, "spawn_detached", fake_spawn)
        monkeypatch.setattr(iv, "list_endpoints", lambda repo_dir=None: set())
        return calls

    @staticmethod
    def _flags(argv):
        # 仅参数名（跳过值），用于断言序列结构
        return [a for a in argv[4:] if a.startswith("--")]

    def test_legacy_windows_sequence_unchanged(self, monkeypatch):
        calls = self._capture(monkeypatch)
        endpoint, err = iv.create_container("spec-a", 1)
        assert err == "" and endpoint == "iv-spec-a-1"
        argv = calls[0]
        assert argv[1:4] == ["-m", "playgroup", "create"]
        assert self._flags(argv) == [
            "--name", "--project", "--ssh-port", "--viewer-port", "--rdp-port",
            "--wait-timeout",
        ]
        assert "--flavor" not in argv
        ports = [int(argv[argv.index(f) + 1])
                 for f in ("--ssh-port", "--viewer-port", "--rdp-port")]
        assert len(set(ports)) == 3

    def test_windows_new_cli_adds_flavor(self, monkeypatch):
        calls = self._capture(monkeypatch)
        iv.create_container("spec-a", 1, flavor="windows", flavor_supported=True)
        argv = calls[0]
        assert argv[argv.index("--flavor") + 1] == "windows"
        for flag in ("--ssh-port", "--viewer-port", "--rdp-port"):
            assert flag in argv

    def test_windows_ssh_only_ssh_port(self, monkeypatch):
        calls = self._capture(monkeypatch)
        iv.create_container("spec-a", 1, flavor="windows-ssh",
                            flavor_supported=True)
        argv = calls[0]
        assert argv[argv.index("--flavor") + 1] == "windows-ssh"
        assert "--ssh-port" in argv
        assert "--viewer-port" not in argv and "--rdp-port" not in argv

    def test_linux_ssh_only_ssh_port(self, monkeypatch):
        calls = self._capture(monkeypatch)
        iv.create_container("spec-a", 1, flavor="linux-ssh",
                            flavor_supported=True)
        argv = calls[0]
        assert argv[argv.index("--flavor") + 1] == "linux-ssh"
        assert "--ssh-port" in argv
        assert "--viewer-port" not in argv and "--rdp-port" not in argv
        assert "--adb-port" not in argv

    def test_android_uses_adb_and_viewer_ports(self, monkeypatch):
        calls = self._capture(monkeypatch)
        iv.create_container("spec-a", 1, flavor="android", flavor_supported=True)
        argv = calls[0]
        assert argv[argv.index("--flavor") + 1] == "android"
        assert "--adb-port" in argv and "--viewer-port" in argv
        assert "--ssh-port" not in argv and "--rdp-port" not in argv
        adb = int(argv[argv.index("--adb-port") + 1])
        viewer = int(argv[argv.index("--viewer-port") + 1])
        assert adb != viewer

    def test_non_windows_always_passes_flavor(self, monkeypatch):
        calls = self._capture(monkeypatch)
        iv.create_container("spec-a", 1, flavor="android", flavor_supported=False)
        assert calls[0][calls[0].index("--flavor") + 1] == "android"


class TestLaneFlavorGating:
    """车道形态解析、能力门控与台账字段。"""

    def _lane(self, tmp_path, probe, config=None, spawn_fn=None):
        lane = iv.IntegrationVerifyLane(
            tmp_path, config=config or {"iv.max_parallel": 2},
            probe_fn=lambda: probe,
            spawn_fn=spawn_fn or (lambda prompt, timeout: "ok"),
            repo_dir=str(tmp_path / "pg-repo"),
        )
        lane.set_state_machine(_StubSM())
        return lane

    def test_auto_round_uses_config_flavor(self, tmp_path, monkeypatch):
        captured = {}

        def fake_create(spec, round_no, repo_dir=None, base_image=None,
                        flavor=None, flavor_supported=False):
            captured.update(flavor=flavor, flavor_supported=flavor_supported)
            return iv.expected_endpoint(spec, round_no), ""

        monkeypatch.setattr(iv, "create_container", fake_create)
        lane = self._lane(
            tmp_path,
            {"installed": True, "endpoints": [],
             "capabilities": {"linux_ssh": True}},
            config={"iv.max_parallel": 2, "iv.flavor": "linux-ssh"},
        )
        result = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert captured == {"flavor": "linux-ssh", "flavor_supported": True}
        assert rec["flavor"] == "linux-ssh"

    def test_auto_round_unready_flavor_infra_fails(self, tmp_path, monkeypatch):
        called = []
        monkeypatch.setattr(
            iv, "create_container",
            lambda *a, **kw: called.append(1) or ("x", ""))
        lane = self._lane(
            tmp_path,
            {"installed": True, "endpoints": [],
             "capabilities": {"linux_ssh": False}},
            config={"iv.max_parallel": 2, "iv.flavor": "linux-ssh"},
        )
        result = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        assert result["ok"] is False
        rec = iv.read_round(tmp_path, "demo-spec", result["round"])
        assert rec["status"] == iv.ROUND_FAILED
        assert rec["failure_kind"] == "infra"
        assert rec["reason"] == "工位形态未就绪"
        assert rec["flavor"] == "linux-ssh"
        assert called == []

    def test_explicit_signal_flavor_overrides_config(self, tmp_path, monkeypatch):
        captured = {}

        def fake_create(spec, round_no, repo_dir=None, base_image=None,
                        flavor=None, flavor_supported=False):
            captured.update(flavor=flavor, flavor_supported=flavor_supported)
            return iv.expected_endpoint(spec, round_no), ""

        monkeypatch.setattr(iv, "create_container", fake_create)
        lane = self._lane(
            tmp_path,
            {"installed": True, "endpoints": [],
             "capabilities": {"android": True}},
            config={"iv.max_parallel": 2, "iv.flavor": "windows"},
        )
        result = lane.start_round(
            "demo-spec", iv.TRIGGER_DONE_APPEND, flavor="android")
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert captured["flavor"] == "android"
        assert rec["flavor"] == "android"

    def test_illegal_signal_flavor_falls_back_to_config(self, tmp_path, monkeypatch):
        captured = {}

        def fake_create(spec, round_no, repo_dir=None, base_image=None,
                        flavor=None, flavor_supported=False):
            captured.update(flavor=flavor)
            return iv.expected_endpoint(spec, round_no), ""

        monkeypatch.setattr(iv, "create_container", fake_create)
        lane = self._lane(
            tmp_path,
            {"installed": True, "endpoints": [],
             "capabilities": {"linux_ssh": True}},
            config={"iv.max_parallel": 2, "iv.flavor": "linux-ssh"},
        )
        result = lane.start_round(
            "demo-spec", iv.TRIGGER_DONE_APPEND, flavor="macos")
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert captured["flavor"] == "linux-ssh"
        assert rec["flavor"] == "linux-ssh"

    def test_legacy_cli_windows_round_has_flavor_field_without_new_cli(self,
                                                                       tmp_path):
        lane = self._lane(
            tmp_path, {"installed": True, "endpoints": [],
                       "capabilities": None})
        result = lane.start_round("demo-spec", iv.TRIGGER_DECLARED)
        rec = _wait_terminal(tmp_path, "demo-spec", result["round"])
        assert rec["flavor"] == "windows"


class TestRoundPromptFlavors:
    """工位指引按轮次形态分支（只注入当前形态段落）。"""

    def _prompt(self, flavor):
        record = {
            "spec": "demo-spec", "round": 1, "flavor": flavor,
            "scenarios": [{"id": "1", "name": "场景1"}],
        }
        return iv.build_round_prompt(record, Path("/tmp/iv-prompt"), "iv-demo-spec-1")

    def test_windows_prompt_keeps_desktop_guidance(self):
        prompt = self._prompt("windows")
        assert "playgroup drive iv-demo-spec-1" in prompt
        assert "playgroup run-visible iv-demo-spec-1" in prompt

    def test_windows_ssh_prompt_has_no_drive_or_run_visible(self):
        prompt = self._prompt("windows-ssh")
        assert "Windows SSH" in prompt
        assert "playgroup exec iv-demo-spec-1" in prompt
        assert "playgroup push iv-demo-spec-1" in prompt
        assert "playgroup drive iv-demo-spec-1" not in prompt
        assert "run-visible iv-demo-spec-1" not in prompt

    def test_linux_ssh_prompt_has_bash_workspace_and_boundaries(self):
        prompt = self._prompt("linux-ssh")
        assert "Linux SSH" in prompt
        assert "/workspace" in prompt
        assert "bash" in prompt
        assert "playgroup drive iv-demo-spec-1" not in prompt
        assert "run-visible iv-demo-spec-1" not in prompt

    def test_android_prompt_has_adb_channel(self):
        prompt = self._prompt("android")
        assert "Android" in prompt
        assert "playgroup adb iv-demo-spec-1" in prompt
        assert "input" in prompt and "uiautomator" in prompt
        assert "playgroup drive iv-demo-spec-1" not in prompt
        assert "kit install iv-demo-spec-1" not in prompt
