"""
Tests for SPEC 审批推送（add-spec-approve-push-modal）。

Task 5.1：request_spec_approve_push 全分支 + _check_approve_push_requests 消费逻辑。
Task 5.3：幂等与竞态核对（连续两次 409、spec 已 pushed 后消费无 ERROR）。
move-distill-trigger-to-push 1.3：approve_push 成功转移后的蒸馏派发契约。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard import data as dash_data
from conftest import make_project  # noqa: E402
import fenixd as _fenixd_mod
from core.state_machine import StateMachine


# ── FakeLogger / FakeDaemon（复用 test_run_cancel.py 模式） ────────

class FakeLogger:
    def __init__(self):
        self.warnings = []
        self.infos = []
        self.errors = []

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        self.infos.append(a)

    def warning(self, *a, **k):
        self.warnings.append(a)

    def error(self, *a, **k):
        self.errors.append(a)


class _FakeDaemon(_fenixd_mod.FenixDaemon):
    """FenixDaemon 子类替身：复用真实 _check_approve_push_requests，注入 pm_engine/logger。"""

    def __init__(self, project_root, pm_engine, logger):
        super().__init__()
        self.running = True
        self.pm_engine = pm_engine
        self.logger = logger


# ── 夹具 ─────────────────────────────────────────────────────────

def _make_done_project(tmp_path, spec_name="done-spec"):
    """构造含 done spec 的项目（用于 request_spec_approve_push 测试）。"""
    proot = make_project(tmp_path, name="proj-a", otherspec=False)
    sm = StateMachine(proot / ".fenix" / "STATE.md", None)
    sm.add_spec(spec_name, {"status": "done"})
    return proot, sm


def _make_pushed_project(tmp_path, spec_name="pushed-spec"):
    """构造含 pushed spec 的项目（用于 pushed 幂等拒绝测试）。"""
    proot = make_project(tmp_path, name="proj-a", otherspec=False)
    sm = StateMachine(proot / ".fenix" / "STATE.md", None)
    sm.add_spec(spec_name, {"status": "pushed"})
    return proot, sm


def _patch_hosting(monkeypatch, state):
    """patch 消费方判据（fix-supervisor-hosting-chain D8）。

    `request_spec_approve_push` 的放行条件已从「daemon 进程存活」（
    `dash_data._is_running`）升级为「受 supervisor 托管的活跃 daemon」
    （`hosting_state(proot) == "managed"`）——测试环境的
    临时项目没有任何 supervisor，不 patch 则恒判 stopped。函数使用模块顶层
    可 patch 绑定，须 patch `admin_actions._hosting_state`（与
    test_delete_stop_inflight_agents.py 同款处方）。
    """
    monkeypatch.setattr("core.dashboard.data.admin_actions._hosting_state",
                        lambda root=None, _state=state: _state)


# ── request_spec_approve_push 全分支 ──────────────────────────────

class TestRequestSpecApprovePush:
    """request_spec_approve_push 单元测试：校验→信号写入各分支。"""

    def test_spec_not_found(self, tmp_path):
        """spec 不在 STATE.md → {ok: False, found: False}。"""
        proot, _ = _make_done_project(tmp_path)
        result = dash_data.request_spec_approve_push(proot, "ghost")
        assert result["ok"] is False
        assert result["found"] is False
        assert "not found" in result["error"]

    def test_non_done_ready_rejected(self, tmp_path):
        """status=ready（非 done）→ 403/terminal 拒绝，文案区分 pushed 与其它非 done 状态。"""
        proot = make_project(tmp_path, name="proj-a", otherspec=False)
        sm = StateMachine(proot / ".fenix" / "STATE.md", None)
        sm.add_spec("ready-spec", {"status": "ready"})
        result = dash_data.request_spec_approve_push(proot, "ready-spec")
        assert result["ok"] is False
        assert result["terminal"] is True
        assert "仅 done 状态可审批推送" in result["error"]
        assert "ready" in result["error"]

    def test_pushed_idempotent_rejected(self, tmp_path):
        """status=pushed → terminal 拒绝，文案为「已推送无需审批」。"""
        proot, _ = _make_pushed_project(tmp_path)
        result = dash_data.request_spec_approve_push(proot, "pushed-spec")
        assert result["ok"] is False
        assert result["terminal"] is True
        assert "已推送" in result["error"]

    def test_daemon_down_returns_409(self, tmp_path, monkeypatch):
        """daemon 未受托管（stopped）→ {ok: False, daemon_down: True}，信号文件不写入。"""
        proot, _ = _make_done_project(tmp_path)
        _patch_hosting(monkeypatch, "stopped")
        result = dash_data.request_spec_approve_push(proot, "done-spec")
        assert result["ok"] is False
        assert result["daemon_down"] is True
        assert result["unmanaged"] is False
        assert not (proot / dash_data.APPROVE_PUSH_REQUEST).exists()

    def test_unmanaged_returns_409_with_install_hint(self, tmp_path, monkeypatch):
        """daemon 在跑但无 supervisor（unmanaged）→ unmanaged 拒绝，信号不写入。

        fix-supervisor-hosting-chain D8 事故面：进程存活 ≠ 有人消费文件信号，
        放行会写出一条永久滞留、锁死该项目后续审批推送的信号。
        """
        proot, _ = _make_done_project(tmp_path)
        _patch_hosting(monkeypatch, "unmanaged")
        result = dash_data.request_spec_approve_push(proot, "done-spec")
        assert result["ok"] is False
        assert result["unmanaged"] is True
        assert result["daemon_down"] is False
        assert "未受 supervisor 托管" in result["error"]
        assert not (proot / dash_data.APPROVE_PUSH_REQUEST).exists()

    def test_conflict_returns_existing_created(self, tmp_path, monkeypatch):
        """已有未消费信号 → conflict，读既有 created 供返回。"""
        proot, _ = _make_done_project(tmp_path)
        _patch_hosting(monkeypatch, "managed")
        # 先写一条合法信号
        first_result = dash_data.request_spec_approve_push(proot, "done-spec")
        assert first_result["ok"] is True
        first_created = first_result["created"]
        # 第二次调用 → conflict
        second_result = dash_data.request_spec_approve_push(proot, "done-spec")
        assert second_result["ok"] is False
        assert second_result["conflict"] is True
        assert second_result["created"] == first_created

    def test_success_writes_payload_with_three_keys(self, tmp_path, monkeypatch):
        """校验通过 → 原子写入信号，payload 含 spec/source/created 三键，无 tmp 残留。"""
        proot, _ = _make_done_project(tmp_path)
        _patch_hosting(monkeypatch, "managed")
        result = dash_data.request_spec_approve_push(proot, "done-spec")
        assert result["ok"] is True
        assert result["found"] is True
        req_path = proot / dash_data.APPROVE_PUSH_REQUEST
        assert req_path.exists()
        payload = json.loads(req_path.read_text(encoding="utf-8"))
        assert payload["spec"] == "done-spec"
        assert payload["source"] == "dashboard"
        assert isinstance(payload["created"], str) and len(payload["created"]) > 10
        # 无 .tmp 残留
        tmp_files = list(proot.glob(".fenix/.approve_push_request.*.tmp"))
        assert not tmp_files


# ── _check_approve_push_requests 消费逻辑 ─────────────────────────

class TestCheckApprovePushRequests:
    """daemon 主循环消费 approve_push_request.json 信号的各分支。"""

    def _write_signal(self, proot, spec="done-spec", source="dashboard"):
        """写入审批推送信号文件。"""
        req_path = proot / ".fenix" / "approve_push_request.json"
        req_path.parent.mkdir(parents=True, exist_ok=True)
        req_path.write_text(json.dumps({
            "spec": spec, "source": source,
            # item 69d57b48a605 引入 created 时效分档后，写死的历史时间戳会被判
            # 陈旧（仅消费不执行推送）——夹具须写入当前时刻模拟「新鲜审批」
            "created": datetime.now(timezone.utc).isoformat(),
        }), encoding="utf-8")
        return req_path

    def _pickup(self, monkeypatch, proot, daemon, hosting="managed"):
        """设置 PROJECT_ROOT 后触发消费。

        消费侧 hosting_state 守卫（code-review item 7d89c15b0bee）在 stopped/
        unmanaged 时丢弃信号不执行推送；测试环境临时项目无 supervisor，真实
        探测恒判 stopped。对齐兄弟车道测试口径（test_dashboard_api.py 经
        core.fenix_session 绑定 patch），缺省注入 managed 形态；守卫拒绝
        用例经 hosting 形参注入 stopped/unmanaged。
        """
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: hosting)
        monkeypatch.setattr(_fenixd_mod, "PROJECT_ROOT", proot)
        daemon._check_approve_push_requests()

    def test_success_consumed_and_approve_push_called(self, tmp_path, monkeypatch):
        """成功消费：调用 pm_engine.approve_push 且信号文件已删。"""
        proot, _ = _make_done_project(tmp_path)
        # 替身签名须含 source 形参（unfreeze-retry-counter-reset 2.2 起
        # _execute_approve_push 以 approve_push(spec, source="manual") 调用，
        # 对齐 PMEngine.approve_push 既有缺省 source="auto"）；窄签名会被
        # TypeError 命中 worker 兜底 except 静默吞掉，断言面全数失真
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": True})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        req = self._write_signal(proot, "done-spec")
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()
        assert any("审批推送成功" in str(a) for a in logger.infos)

    def test_approve_push_returns_false_logs_warning(self, tmp_path, monkeypatch):
        """approve_push 返回 False → WARNING 日志，不重试（design D3）。"""
        proot, _ = _make_done_project(tmp_path)
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": False})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        req = self._write_signal(proot)
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()
        assert any("审批推送未成功" in str(a) for a in logger.warnings)

    def test_corrupt_json_deleted_without_exception(self, tmp_path, monkeypatch):
        """损坏 JSON → 删除信号文件，不抛异常，不调 approve_push。"""
        proot = tmp_path / "proj"
        (proot / ".fenix").mkdir(parents=True, exist_ok=True)
        req = proot / ".fenix" / "approve_push_request.json"
        req.write_text("{ invalid json !!!", encoding="utf-8")
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": True})()
        daemon = _FakeDaemon(proot, mock_engine, FakeLogger())
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()

    def test_missing_spec_in_payload_ignored(self, tmp_path, monkeypatch):
        """payload 缺 spec → 删除信号，WARNING 日志，不调 approve_push。"""
        proot = tmp_path / "proj"
        (proot / ".fenix").mkdir(parents=True, exist_ok=True)
        req = proot / ".fenix" / "approve_push_request.json"
        req.write_text(json.dumps({"source": "dashboard"}), encoding="utf-8")
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": True})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()
        assert any("缺少 spec" in str(a) for a in logger.warnings)

    def test_stopped_hosting_guard_discards_signal_without_push(self, tmp_path, monkeypatch):
        """消费侧 hosting_state 守卫（item 7d89c15b0bee）：stopped → 信号已消费
        丢弃、不执行推送、落 WARNING（对齐 code_review 兄弟车道守卫语义）。"""
        proot, _ = _make_done_project(tmp_path)
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": True})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        req = self._write_signal(proot, "done-spec")
        self._pickup(monkeypatch, proot, daemon, hosting="stopped")
        assert not req.exists()
        assert not any("消费审批推送信号" in str(a) for a in logger.infos)
        assert any("被丢弃" in str(a) for a in logger.warnings)

    def test_pm_engine_none_discards_request(self, tmp_path, monkeypatch):
        """pm_engine 未初始化 → WARNING，丢弃，文件已删。"""
        proot = tmp_path / "proj"
        (proot / ".fenix").mkdir(parents=True, exist_ok=True)
        req = self._write_signal(proot)
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, None, logger)
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()
        assert any("pm_engine 未初始化" in str(a) for a in logger.warnings)

    def test_stale_created_signal_consumed_without_push(self, tmp_path, monkeypatch):
        """陈旧 created（超阈值）→ 信号已消费但不执行推送（item 69d57b48a605）。

        时效分档：daemon 停机期间积压的旧审批重启后仅消费不执行（WARNING
        留痕），approve_push 不被调用。
        """
        proot = tmp_path / "proj"
        (proot / ".fenix").mkdir(parents=True, exist_ok=True)
        req = proot / ".fenix" / "approve_push_request.json"
        req.write_text(json.dumps({
            "spec": "done-spec", "source": "dashboard",
            "created": "2020-01-01T00:00:00+00:00",
        }), encoding="utf-8")
        stale_calls = []

        def fake_approve_push(self, spec_name, source="auto"):
            stale_calls.append(spec_name)
            return True

        mock_engine = type("MockEngine", (), {"approve_push": fake_approve_push})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()
        assert stale_calls == []
        assert any("陈旧信号" in str(a) for a in logger.warnings)

    def test_atomic_consume_failure_keeps_signal_next_cycle_retries(self, tmp_path, monkeypatch):
        """原子消费（os.replace 占位）失败 → 信号保留本轮跳过，下一轮再消费。

        code-review item 0e1eafada5d6：消费统一走 _consume_request_file 原子
        模式（rename 占位后读私有副本），旧的「先读后 unlink 失败下轮再试」
        窗口被 replace 失败重试取代——失败时信号文件原样保留、未调 approve_push。
        """
        import os as _os

        proot = _make_done_project(tmp_path)[0]
        mock_engine = type("MockEngine", (), {"approve_push": lambda self, spec, source="auto": True})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        req = self._write_signal(proot)
        # 模拟原子占位失败
        original_replace = _os.replace
        call_count = [0]
        def failing_replace(src, dst, *args, **kwargs):
            if "approve_push_request" in str(src):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise OSError("simulated replace failure")
            return original_replace(src, dst, *args, **kwargs)
        monkeypatch.setattr(_os, "replace", failing_replace)
        # 第一轮：占位失败，信号保留、未消费
        self._pickup(monkeypatch, proot, daemon)
        assert req.exists()
        assert not any("审批推送成功" in str(a) for a in logger.infos)
        # 第二轮：占位成功，正常消费
        self._pickup(monkeypatch, proot, daemon)
        assert not req.exists()


# ── Task 5.3：幂等与竞态核对 ─────────────────────────────────────

class TestApprovePushIdempotency:
    """并发/幂等场景：连续两次写入第二次 409；pushed 后消费无 ERROR。"""

    def test_two_requests_without_consumption_second_conflict(self, tmp_path, monkeypatch):
        """连续两次调用（中间不消费）→ 第二次 conflict。"""
        proot, _ = _make_done_project(tmp_path)
        _patch_hosting(monkeypatch, "managed")
        r1 = dash_data.request_spec_approve_push(proot, "done-spec")
        assert r1["ok"] is True
        r2 = dash_data.request_spec_approve_push(proot, "done-spec")
        assert r2["ok"] is False
        assert r2["conflict"] is True

    def test_approve_push_called_on_pushed_spec_returns_true_no_error(self, tmp_path, monkeypatch):
        """spec 已 pushed 后消费信号 → approve_push 幂等返回 True，不产生 pushed→pushed ERROR。"""
        proot, _ = _make_pushed_project(tmp_path)
        req_path = proot / ".fenix" / "approve_push_request.json"
        req_path.parent.mkdir(parents=True, exist_ok=True)
        req_path.write_text(json.dumps({
            "spec": "pushed-spec", "source": "dashboard",
            # 同 _write_signal：时效分档下夹具须写新鲜 created，否则被判陈旧不执行
            "created": datetime.now(timezone.utc).isoformat(),
        }), encoding="utf-8")
        # mock pm_engine.approve_push 返回 True（模拟已 pushed 幂等跳过）
        # 注意：经实例属性访问时 self 自动传入，且产品侧带 source 关键字
        # 调用（见 TestCheckApprovePushRequests 首例注记），签名须为
        # (self, spec_name, source)
        approve_push_called = []
        def fake_approve_push(self, spec_name, source="auto"):
            approve_push_called.append(spec_name)
            return True
        mock_engine = type("MockEngine", (), {"approve_push": fake_approve_push})()
        logger = FakeLogger()
        daemon = _FakeDaemon(proot, mock_engine, logger)
        # 消费侧 hosting_state 守卫（item 7d89c15b0bee）同 _pickup 口径注入 managed
        monkeypatch.setattr("core.fenix_session.hosting_state", lambda p: "managed")
        monkeypatch.setattr(_fenixd_mod, "PROJECT_ROOT", proot)
        daemon._check_approve_push_requests()
        # approve_push 被调用且返回 True（不触发 error 路径）
        assert approve_push_called == ["pushed-spec"]
        assert not req_path.exists()
        assert not logger.errors


# ── move-distill-trigger-to-push 1.3：approve_push 蒸馏派发 ──────────────

class TestApprovePushDistillDispatch(unittest.TestCase):
    """approve_push 成功转移（done→pushed 落账后）的蒸馏派发契约。

    - 成功转移 → dispatch_distill 以该 SPEC 名被调用恰一次；
    - 幂等回放 / 非 done / 退避期 / SPEC 不存在 → 不派发；
    - 派发抛异常 → approve_push 返回值与状态转移不变（fail-open）。
    """

    def setUp(self):
        from core.pm_engine import PMEngine

        self.tmpdir = tempfile.mkdtemp()
        (Path(self.tmpdir) / ".fenix").mkdir(parents=True, exist_ok=True)
        self.logger = MagicMock()
        self.sm = StateMachine(Path(self.tmpdir) / ".fenix" / "STATE.md", self.logger)
        self.engine = PMEngine(self.sm, MagicMock(), {}, Path(self.tmpdir), self.logger)
        # 隔离 push 内外部链路（对齐 test_daemon_lifecycle_races 同款口径）
        self.engine._is_push_backoffed = MagicMock(return_value=False)
        self.engine._resolve_push_branch = MagicMock(return_value="fenix/spec-a")
        self.engine._push_branch_best_effort = MagicMock()
        self.engine._archive_auto_commit = MagicMock()
        self.engine._append_project_log = MagicMock()
        self.engine._git_push_ref = MagicMock(return_value=(True, ""))
        # tip 前进断言（wrapup-push-branch-guard 1.2）基线打桩：基线在场 + 推送后
        # 前进的确定性成功形态。3ea9824403a6 后基线缺席（None）不再无条件放行——
        # 需与本地分支 SHA 复核，而本类 tmpdir 非 git 仓库取不到本地 SHA，旧
        # 「远端分支新建形态」打桩（side_effect=[None, ...]）会误入推送失败路径
        # （本类契约面是蒸馏派发，非 tip 守卫边界，故取规范成功形态出题）。
        self.engine._remote_branch_sha = MagicMock(side_effect=["0" * 40, "f" * 40])

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_spec(self, status="done", name="spec-a"):
        self.sm.add_spec(name, {"status": status, "branch": f"fenix/{name}"})

    def test_success_transition_dispatches_once_with_spec_name(self):
        """done→pushed 成功 → distill 以 (project_root, spec 名) 被调用恰一次。"""
        self._make_spec()
        calls = []

        def fake_distill(proot, name):
            calls.append((Path(proot).resolve(), name))
            return {"dispatched": True, "reason": None}

        ok = self.engine.approve_push("spec-a", distill=fake_distill)
        self.assertTrue(ok)
        self.assertEqual(
            calls, [(Path(self.tmpdir).resolve(), "spec-a")]
        )
        self.assertEqual(self.sm.read_one("spec-a")["status"], "pushed")

    def test_dispatch_after_transition_accounted(self):
        """派发点在状态转移落账之后：distill 执行时 spec 已是 pushed。"""
        self._make_spec()
        seen = {}

        def fake_distill(proot, name):
            seen["status"] = self.sm.read_one(name)["status"]

        self.engine.approve_push("spec-a", distill=fake_distill)
        self.assertEqual(seen["status"], "pushed")

    def test_idempotent_replay_no_dispatch(self):
        """已 pushed 幂等回放 → 早退分支不派发（同一 pushed 生命周期至多一次）。"""
        self._make_spec(status="pushed")
        calls = []
        ok = self.engine.approve_push("spec-a", distill=lambda p, n: calls.append(n))
        self.assertTrue(ok)
        self.assertEqual(calls, [])
        self.engine._git_push_ref.assert_not_called()

    def test_non_done_no_dispatch(self):
        """非 done 状态（转移被拒）→ 不派发。"""
        self._make_spec(status="ready")
        calls = []
        ok = self.engine.approve_push("spec-a", distill=lambda p, n: calls.append(n))
        self.assertFalse(ok)
        self.assertEqual(calls, [])

    def test_backoff_active_no_dispatch(self):
        """push 退避期内跳过 → 不派发。"""
        self._make_spec()
        self.engine._is_push_backoffed = MagicMock(return_value=True)
        calls = []
        ok = self.engine.approve_push("spec-a", distill=lambda p, n: calls.append(n))
        self.assertFalse(ok)
        self.assertEqual(calls, [])

    def test_spec_not_found_no_dispatch(self):
        """SPEC 不存在 → 不派发。"""
        calls = []
        ok = self.engine.approve_push("ghost", distill=lambda p, n: calls.append(n))
        self.assertFalse(ok)
        self.assertEqual(calls, [])

    def test_transition_rejected_no_dispatch(self):
        """transition 被外部状态变化拒绝 → 不派发。"""
        self._make_spec()
        self.sm.transition = MagicMock(return_value=False)
        calls = []
        ok = self.engine.approve_push("spec-a", distill=lambda p, n: calls.append(n))
        self.assertFalse(ok)
        self.assertEqual(calls, [])
        self.assertEqual(self.sm.read_one("spec-a")["status"], "done")

    def test_dispatch_exception_fail_open(self):
        """派发抛异常 → approve_push 返回值与状态转移不变，仅告警留痕。"""

        def boom(proot, name):
            raise RuntimeError("蒸馏网关不可用")

        self._make_spec()
        ok = self.engine.approve_push("spec-a", distill=boom)
        self.assertTrue(ok)  # fail-open：主流程返回值不变
        self.assertEqual(self.sm.read_one("spec-a")["status"], "pushed")
        warn_texts = " ".join(str(c) for c in self.logger.warning.call_args_list)
        self.assertIn("知识蒸馏派发异常", warn_texts)
        self.assertIn("spec-a", warn_texts)


# ── _git_push_ref 环境注入与凭证 helper（fix-push-credential-env-and-retry-rearm 2.2）──

class TestGitPushRefEnvInjection(unittest.TestCase):
    """推送 git 子进程的环境与凭证双腿。

    - daemon env 无 HOME → 子进程 env 显式注入解析后 HOME；
    - 凭证文件在场 → 命令含单元素 ``-c credential.helper=store --file=…``；
    - 凭证文件缺席 → 不含 helper 参数（不产生「有凭证」假象）；
    - env 解析失败 → 安全回退现状行为（裸继承 env、无 helper）不中断推送。
    """

    def setUp(self):
        from core.pm_engine import PMEngine

        self.tmpdir = tempfile.mkdtemp()
        self.logger = MagicMock()
        self.engine = PMEngine(
            MagicMock(), MagicMock(), {}, Path(self.tmpdir), self.logger
        )
        # 捕获 subprocess.run 的实参（args/env），不真跑 git
        self.run_calls = []
        self._orig_run = sys.modules["subprocess"].run

        def fake_run(cmd, **kwargs):
            self.run_calls.append({"cmd": cmd, "kwargs": kwargs})
            r = MagicMock()
            r.returncode = 0
            r.stderr = ""
            # 预检命令分流（evo-add-push-git-env-precheck 4.2）：本类以 mock
            # 捕获 subprocess.run、无真实 git 仓，「补挂本地 bare remote」不
            # 可达（真实 git 命令不会执行），等价形态 = fake_run 对预检命令
            # 返回放行响应——git remote 报告存在 origin、rev-parse 报告目标
            # 分支存在；预检放行后 push 子命令照常被捕获，argv/env 断言持续
            # 有效。push argv 不含 "remote"/"rev-parse"/"symbolic-ref" 元素，
            # 按元素精确分流互不误伤。
            args = [str(a) for a in cmd]
            if "remote" in args:
                r.stdout = "origin\n"
            elif "rev-parse" in args:
                r.stdout = "0" * 40
            elif "symbolic-ref" in args:
                r.stdout = "main\n"
            else:
                r.stdout = ""
            return r

        sys.modules["subprocess"].run = fake_run

    def tearDown(self):
        sys.modules["subprocess"].run = self._orig_run
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _push_call(self):
        """返回 push 子进程调用。

        预检命令（git remote / rev-parse）先于 push 执行且同走
        subprocess.run——env/argv 断言 MUST 按 argv 含 "push" 定位，不能用
        run_calls[0]（那现在是预检调用）。
        """
        return next(c for c in self.run_calls if "push" in c["cmd"])

    def test_no_home_env_gets_injected_home(self):
        """daemon env 无 HOME → 子进程 env 含解析后 HOME（pwd 兜底）。"""
        import core.git_env as ge

        class _FakePwd:
            pw_dir = "/pwd/injected"

        orig_getpwuid = ge.pwd.getpwuid
        ge.pwd.getpwuid = lambda uid: _FakePwd()
        orig_home = os.environ.pop("HOME", None)
        try:
            ok, err = self.engine._git_push_ref("main")
        finally:
            ge.pwd.getpwuid = orig_getpwuid
            if orig_home is not None:
                os.environ["HOME"] = orig_home
        self.assertTrue(ok)
        passed_env = self._push_call()["kwargs"]["env"]
        self.assertEqual(passed_env.get("HOME"), "/pwd/injected")
        # 显式 env= 注入（非裸继承）：传入的是独立 dict
        self.assertIsNotNone(passed_env)

    def test_env_home_passed_through_when_present(self):
        """daemon env 有 HOME → 子进程 env 原样带该 HOME。"""
        orig_home = os.environ.get("HOME")
        os.environ["HOME"] = "/daemon/home"
        try:
            ok, err = self.engine._git_push_ref("main")
        finally:
            if orig_home is not None:
                os.environ["HOME"] = orig_home
            else:
                os.environ.pop("HOME", None)
        self.assertTrue(ok)
        self.assertEqual(
            self._push_call()["kwargs"]["env"].get("HOME"), "/daemon/home"
        )

    def test_credential_file_present_adds_single_element_helper(self):
        """凭证文件在场 → 命令含单元素 -c helper 参数（位于 push 子命令前）。"""
        cred = Path(self.tmpdir) / ".git-credentials"
        cred.write_text("https://user:tok@example.com\n", encoding="utf-8")
        orig_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmpdir
        try:
            ok, err = self.engine._git_push_ref("main")
        finally:
            if orig_home is not None:
                os.environ["HOME"] = orig_home
            else:
                os.environ.pop("HOME", None)
        self.assertTrue(ok)
        cmd = self._push_call()["cmd"]
        idx = cmd.index("-c")
        # 单元素形态：--file= 与 helper 配置串同元素（MUST NOT 拆多元素）
        self.assertEqual(
            cmd[idx + 1], f"credential.helper=store --file={cred}"
        )
        # git 全局选项在 push 子命令之前
        self.assertLess(idx, cmd.index("push"))

    def test_credential_file_absent_no_helper_arg(self):
        """凭证文件缺席 → 命令不含 helper 参数。"""
        orig_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmpdir  # tmpdir 下无 .git-credentials
        try:
            ok, err = self.engine._git_push_ref("main")
        finally:
            if orig_home is not None:
                os.environ["HOME"] = orig_home
            else:
                os.environ.pop("HOME", None)
        self.assertTrue(ok)
        self.assertNotIn("-c", self._push_call()["cmd"])

    def test_resolve_failure_falls_back_and_push_continues(self):
        """env 解析失败 → 裸继承（env=None）、无 helper、WARNING、推送照常。"""
        import core.git_env as git_env_mod

        orig_resolve = git_env_mod.resolve_git_env
        git_env_mod.resolve_git_env = MagicMock(
            side_effect=RuntimeError("resolver down")
        )
        try:
            ok, err = self.engine._git_push_ref("main")
        finally:
            git_env_mod.resolve_git_env = orig_resolve
        self.assertTrue(ok)
        call = self._push_call()
        self.assertIsNone(call["kwargs"]["env"])  # 裸继承现状行为
        self.assertNotIn("-c", call["cmd"])
        warn_texts = " ".join(str(c) for c in self.logger.warning.call_args_list)
        self.assertIn("git 环境解析失败", warn_texts)
