"""tests/test_fastlane_reverify_repair_visibility.py

evo-fix-fastlane-reverify-repair-visibility 回归测试（tasks 2.1/2.2）：

- 2.1 修复分支在场且未合回时执行根指向修复实例（真实 ``_execute_stage2``
  执行根决策点 + 可达性门禁受理重验短路）、重验能观察到修复效果（cli 快照
  基线切修复 tip 的内容级断言）；修复不可见（worktree 被清理且未合回、
  执行根 main）时重验败记「受理重验空转」：不计升级连败（``_verify_fail_
  rounds`` 不动）、不追加 fail_history、不触发升级冻结，顺延滞留 bug-found
  周期重判；修复在执行根可见且仍败则照常计数升级（车道 streak 回落记账）。
- 2.2 清理时序——runner 延迟清理（fastlane 前缀 code-fix run 交接
  handed_off、wt_path 回传受理段）；重验终态后 teardown 照常回收（实例
  拆除 + worktree remove + 分支保留供 merge-back）；无修复分支（台账无
  fixed＝无受理上下文）时执行根与升级计数行为与现状完全一致。
"""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent_runner import AgentRunner
from core.pm_engine.verification import fastlane as fl
from core.pm_engine.verification.pipeline import (
    VerificationPipeline,
    create_exec_snapshot_worktree,
    release_exec_snapshot_worktree,
)
from core.pm_engine.verification.serving import (
    _evict_spec_serving,
    _remove_serving_worktree,
)
from core.state_machine import StateMachine

SPEC = "spec-a"
REPAIR_BRANCH = "fenix/repair-x"
_CLI_STEP = [{"action": "run", "command": "true"}]


# ── 共享替身与夹具 ────────────────────────────────────────────────────────


class _RecordingLogger:
    def __init__(self):
        self.infos = []
        self.warnings = []
        self.errors = []

    def info(self, component, message, context=None):
        self.infos.append(message)

    def warning(self, component, message, context=None):
        self.warnings.append(message)

    def error(self, component, message, context=None):
        self.errors.append(message)

    def debug(self, component, message, context=None):
        pass


def _git(root: Path, *args, check=False):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, timeout=30, check=check,
    )


def _mk_repo_with_repair(tmp_path: Path):
    """主仓 + 已受理修复分支形态（12-03 事故的仓库级还原）：

    - 主 HEAD：``src/flag.txt = "MAIN"``（修复不在主树）
    - 分支 ``fenix/repair-x``：修复提交把 flag 改为 ``"FIX"``（tip 未合回）
    - 修复 worktree 落在该分支（受理段执行根的实体）

    Returns:
        (root, wt, tip)
    """
    root = tmp_path / "proj"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "flag.txt").write_text("MAIN\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    default_branch = _git(
        root, "symbolic-ref", "--short", "HEAD").stdout.strip()
    _git(root, "checkout", "-qb", REPAIR_BRANCH)
    (root / "src" / "flag.txt").write_text("FIX\n", encoding="utf-8")
    _git(root, "commit", "-qam", "repair: fix flag")
    tip = _git(root, "rev-parse", REPAIR_BRANCH).stdout.strip()
    _git(root, "checkout", "-q", default_branch)
    wt = tmp_path / "wt-repair"
    r = _git(root, "worktree", "add", str(wt), REPAIR_BRANCH)
    assert r.returncode == 0, r.stderr
    assert (wt / "src" / "flag.txt").read_text().strip() == "FIX"
    return root, wt, tip


def _mk_sm(tmp_path: Path) -> StateMachine:
    (tmp_path / ".fenix").mkdir(parents=True, exist_ok=True)
    sm = StateMachine(tmp_path / ".fenix" / "STATE.md", _RecordingLogger())
    sm.add_spec(SPEC, {"status": "bug-found", "priority": 5})
    return sm


def _mk_pipeline(root: Path, sm: StateMachine, logger=None):
    """真实 VerificationPipeline（__new__ 绕过 pm 推导）+ 桩 context。

    真实类实例保证 ``__getattr__`` 门面转发与 ``__dict__`` 键控缓存
    （受理上下文/_contract_static_servers/_stage2_user_blocked）走生产路径。
    """
    pipe = VerificationPipeline.__new__(VerificationPipeline)
    pipe._pm = SimpleNamespace(config={})
    pipe._context = SimpleNamespace(
        project_root=root,
        logger=logger or _RecordingLogger(),
        state_machine=sm,
        config_reader=lambda key, default=None: default,
        agent_runner=None,
    )
    return pipe


def _seed_scenarios(root: Path, spec: str = SPEC):
    vp = root / ".fenix" / "verify-progress" / spec
    vp.mkdir(parents=True, exist_ok=True)
    (vp / "test_scenarios.json").write_text(
        json.dumps([
            {"id": "s0", "kind": "cli", "steps": _CLI_STEP, "assertions": []},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    return vp


def _set_repair_ctx(pipe, root: Path, wt: Path, tip: str, spec: str = SPEC):
    pipe.__dict__.setdefault(fl.FASTLANE_REPAIR_CONTEXT_ATTR, {})[spec] = {
        "branch": REPAIR_BRANCH,
        "wt_path": str(wt),
        "tip": tip,
        "run_id": "code-fix-fastlane-x-1",
        "exec_root_saw_repair": False,
        "serving_note": "",
    }


def _set_repair_serving(pipe, wt: Path, spec: str = SPEC,
                        base_url="http://127.0.0.1:59999"):
    pipe.__dict__["_contract_static_servers"] = {
        spec: {
            "server": SimpleNamespace(ok=True, alive=True, base_url=base_url),
            "wt_path": str(wt),
            "head": "",
            "mode": "static",
            "fastlane_repair": True,
        },
    }


class _FakeEngine:
    """VerifyEngine 替身：捕获执行根构造实参，返回合法全绿报告。

    执行窗内快照捕获（``flag_content_at_run``）：``_execute_stage2`` 返回前
    finally 已释放一次性快照执行根（1.1 契约），执行根内容断言 MUST 在
    ``run`` 执行窗内取证——与真实引擎「执行期读取源码树」的时序一致。
    """

    instances = []

    def __init__(self, spec_name, project_root, logger, config,
                 scenario_root=None):
        self.scenario_root = scenario_root
        self.base_url = ""
        self.max_parallel = None
        self.ran_scenarios = None
        self.flag_content_at_run = None
        _FakeEngine.instances.append(self)

    async def run(self, scenarios):
        self.ran_scenarios = scenarios
        if self.scenario_root is not None:
            p = Path(self.scenario_root) / "src" / "flag.txt"
            if p.exists():
                self.flag_content_at_run = p.read_text().strip()
        return {
            "summary": {"total": len(scenarios), "passed": len(scenarios),
                        "warnings": 0, "failed": 0, "errors": 0,
                        "blocked_env": 0},
            "scenarios": [
                {"scenario_id": "s0", "status": "pass"} for _ in scenarios
            ],
        }


@pytest.fixture()
def fake_engine(monkeypatch):
    _FakeEngine.instances = []
    monkeypatch.setattr("core.verify_engine.VerifyEngine", _FakeEngine)
    return _FakeEngine


# ── 2.1a：执行根决策——修复分支在场时指向修复实例 ─────────────────────────


class TestExecRootAdoptsRepairServing:
    def test_repair_serving_entry_adopted_as_exec_root(self, tmp_path,
                                                       fake_engine):
        """修复 serving 条目在场（fastlane_repair 印记 + 目录存活）→ 执行根
        指向修复 worktree，不再是 main-tree；受理上下文登记
        exec_root_saw_repair 印记；引擎 base_url 取修复实例地址。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        _set_repair_serving(pipe, wt)
        vp = _seed_scenarios(root)
        env_error, report, reachable, _note, aborted = pipe._execute_stage2(
            SPEC, vp, vp / "test_scenarios.json", skip_prune=True,
        )
        assert aborted is False and env_error is None
        assert report["exec_root"] == {
            "kind": "serving-worktree", "path": str(wt),
        }
        engine = _FakeEngine.instances[-1]
        assert engine.scenario_root == Path(wt)
        assert engine.base_url == "http://127.0.0.1:59999"
        rc = pipe.__dict__[fl.FASTLANE_REPAIR_CONTEXT_ATTR][SPEC]
        assert rc["exec_root_saw_repair"] is True

    def test_web_set_shortcircuit_reachable_via_repair_instance(
        self, tmp_path, fake_engine,
    ):
        """含 web 场景集：修复实例在位 → 可达性门禁受理重验短路放行
        （不再走既有契约 serving 路径按主树 HEAD 重建拆掉修复实例）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        _set_repair_serving(pipe, wt)
        vp = root / ".fenix" / "verify-progress" / SPEC
        vp.mkdir(parents=True, exist_ok=True)
        (vp / "test_scenarios.json").write_text(json.dumps([
            {"id": "s0", "kind": "web",
             "steps": [{"action": "navigate", "value": "http://127.0.0.1:59999/"}],
             "assertions": []},
        ], ensure_ascii=False), encoding="utf-8")
        reachable, user_blocked, note = pipe._ensure_app_reachable(SPEC)
        assert reachable is True and user_blocked is False
        assert "受理重验" in note

    def test_dead_repair_entry_not_adopted_snapshot_covers_repair(
        self, tmp_path, fake_engine,
    ):
        """修复条目目录失活（外部清扫竞窗）→ 不收编死路径；cli 集落快照且
        基线切修复 tip（1.4）——修复仍对执行根可见，印记照常登记。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        shutil.rmtree(wt)  # 目录失活（分支仍在）
        _set_repair_serving(pipe, wt)
        vp = _seed_scenarios(root)
        env_error, report, _r, _n, aborted = pipe._execute_stage2(
            SPEC, vp, vp / "test_scenarios.json", skip_prune=True,
        )
        assert aborted is False and env_error is None
        assert report["exec_root"]["kind"] == "snapshot"
        engine = _FakeEngine.instances[-1]
        # 快照基线含修复：执行窗内读到的 flag.txt 是修复版内容
        assert engine.flag_content_at_run == "FIX"
        rc = pipe.__dict__[fl.FASTLANE_REPAIR_CONTEXT_ATTR][SPEC]
        assert rc["exec_root_saw_repair"] is True

    def test_no_repair_context_baseline_unchanged(self, tmp_path, fake_engine):
        """无受理上下文（台账无 fixed）→ 决策与现状完全一致：cli 集落快照
        基线 HEAD，修复不在快照（现状盲区对照），零印记零短路。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        vp = _seed_scenarios(root)
        env_error, report, _r, _n, aborted = pipe._execute_stage2(
            SPEC, vp, vp / "test_scenarios.json", skip_prune=True,
        )
        assert aborted is False and env_error is None
        assert report["exec_root"]["kind"] == "snapshot"
        engine = _FakeEngine.instances[-1]
        assert engine.flag_content_at_run == "MAIN"
        assert fl.FASTLANE_REPAIR_CONTEXT_ATTR not in pipe.__dict__


# ── 2.1b：cli 快照基线切修复分支（1.4）——内容级观察 ──────────────────────


class TestSnapshotBaselineFromRepair:
    def test_snapshot_baseline_repair_tip_content_visible(self, tmp_path):
        """受理上下文在册 → 快照从修复 tip 切：``repair_baseline`` 登记 +
        快照内容为修复版（重验能观察到修复效果的内容级证明）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        logger = _RecordingLogger()
        pipe = SimpleNamespace(_context=SimpleNamespace(
            project_root=root, logger=logger,
            config_reader=lambda key, default=None: default,
        ))
        _set_repair_ctx(pipe, root, wt, tip, spec="snap-spec")
        ctx = create_exec_snapshot_worktree(pipe, "snap-spec")
        try:
            assert ctx["kind"] == "snapshot", ctx["reason"]
            assert ctx["repair_baseline"] == tip
            assert (ctx["root"] / "src" / "flag.txt").read_text().strip() == "FIX"
        finally:
            release_exec_snapshot_worktree(ctx, logger)
        assert not ctx["root"].exists()

    def test_snapshot_baseline_head_without_context(self, tmp_path):
        """无受理上下文 → 基线 HEAD（现状），无 repair_baseline 键。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        logger = _RecordingLogger()
        pipe = SimpleNamespace(_context=SimpleNamespace(
            project_root=root, logger=logger,
            config_reader=lambda key, default=None: default,
        ))
        ctx = create_exec_snapshot_worktree(pipe, "snap-spec0")
        try:
            assert ctx["kind"] == "snapshot", ctx["reason"]
            assert "repair_baseline" not in ctx
            assert (ctx["root"] / "src" / "flag.txt").read_text().strip() == "MAIN"
        finally:
            release_exec_snapshot_worktree(ctx, logger)

    def test_snapshot_baseline_vanished_branch_falls_back_head(self, tmp_path):
        """分支 ref 已消失 → 按 HEAD 回落（零感知，不制造新失败模式）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        logger = _RecordingLogger()
        pipe = SimpleNamespace(_context=SimpleNamespace(
            project_root=root, logger=logger,
            config_reader=lambda key, default=None: default,
        ))
        _set_repair_ctx(pipe, root, wt, tip, spec="snap-spec1")
        # 分支 ref 消失形态：先移除 worktree（分支被其检出时 -D 拒删）再删分支
        _git(root, "worktree", "remove", "--force", str(wt))
        _git(root, "branch", "-D", REPAIR_BRANCH)
        ctx = create_exec_snapshot_worktree(pipe, "snap-spec1")
        try:
            assert ctx["kind"] == "snapshot", ctx["reason"]
            assert "repair_baseline" not in ctx
            assert (ctx["root"] / "src" / "flag.txt").read_text().strip() == "MAIN"
        finally:
            release_exec_snapshot_worktree(ctx, logger)


# ── 2.1c：受理重验空转对账 ────────────────────────────────────────────────


class TestIdleAudit:
    def test_idle_detected_when_repair_invisible(self, tmp_path):
        """三判据全满足：上下文在册 + 执行根未含修复 + 分支在册未合回
        → 判空转（返回诊断载荷）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        audit = fl._repair_reverify_idle_audit(pipe, SPEC)
        assert audit is not None
        assert audit["branch"] == REPAIR_BRANCH
        assert "空转" in audit["reason"]

    def test_not_idle_when_exec_root_saw_repair(self, tmp_path):
        """执行根含修复印记在位 → 修复可见，失败照常计数（audit=None）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        pipe.__dict__[fl.FASTLANE_REPAIR_CONTEXT_ATTR][SPEC][
            "exec_root_saw_repair"] = True
        assert fl._repair_reverify_idle_audit(pipe, SPEC) is None

    def test_not_idle_after_merge_back(self, tmp_path):
        """修复已合回 main（tip 为 HEAD 祖先）→ 修复经 main 域可见，
        失败照常计数（audit=None）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        # 合回：主树 merge 修复分支
        _git(root, "merge", "-q", "--no-edit", REPAIR_BRANCH)
        assert fl._repair_reverify_idle_audit(pipe, SPEC) is None

    def test_not_idle_without_context(self, tmp_path):
        """无受理上下文（无受理事实）→ 不判空转（行为与现状一致）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        assert fl._repair_reverify_idle_audit(pipe, SPEC) is None

    def test_not_idle_when_branch_ref_gone(self, tmp_path):
        """分支 ref 已消失（修复永久丢失）→ 不判空转，照常计数走整轮重修。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        # 分支 ref 消失形态：先移除 worktree（分支被其检出时 -D 拒删）再删分支
        _git(root, "worktree", "remove", "--force", str(wt))
        _git(root, "branch", "-D", REPAIR_BRANCH)
        assert _git(root, "rev-parse", "--verify", REPAIR_BRANCH).returncode != 0
        assert fl._repair_reverify_idle_audit(pipe, SPEC) is None


class TestIdleDeferralAccounting:
    def test_deferral_skips_escalation_counters(self, tmp_path):
        """空转顺延出口：``_verify_fail_rounds`` 不动（升级闸门连败不计）、
        车道 streak 照常递增（防打转）、判定记录带互斥对账键。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        sm.update_spec(SPEC, {"_verify_fail_rounds": 1,
                              fl.FASTLANE_STREAK_FIELD: 0})
        pipe = _mk_pipeline(root, sm)
        outcome = fl._record_reverify_idle_deferral(
            pipe, SPEC,
            {"branch": REPAIR_BRANCH, "tip": tip[:12], "wt_path": str(wt),
             "serving_note": "", "reason": "受理重验空转：测试"},
            failed_id="s0",
        )
        assert outcome["dispatched"] is True
        assert outcome["idle_deferred"] is True
        entry = sm.read_one(SPEC)
        # 升级闸门连败计数不动（1.3 条款核心）
        assert int(entry.get("_verify_fail_rounds", 0)) == 1
        # 车道私有 streak 递增（持久空转的打转熔断口径）
        assert int(entry.get(fl.FASTLANE_STREAK_FIELD, 0)) == 1
        record = json.loads(
            fl.fastlane_decision_path(root, SPEC).read_text(encoding="utf-8"))
        assert record["stage"] == "reverify-idle-deferred"
        assert record["eligible"] is True
        assert record["failed_id"] == "s0"

    def test_idle_record_blocks_pre_freeze_double_dispatch(self, tmp_path):
        """空转判定记录入互斥白名单：同一失败事件冻结前分流不再重复派发。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        fl._record_reverify_idle_deferral(
            pipe, SPEC,
            {"branch": REPAIR_BRANCH, "tip": tip[:12], "wt_path": str(wt),
             "serving_note": "", "reason": "受理重验空转：测试"},
            failed_id="s0",
        )
        assert fl._minor_defect_lane_handled_current_event(pipe, SPEC, ["s0"]) is True
        assert fl._minor_defect_lane_handled_current_event(pipe, SPEC, ["other"]) is False


# ── 2.1d：dispatch 全链——空转顺延 vs 修复可见照常计数 ────────────────────


def _failing_stage2_report():
    return {
        "scenarios": [{"scenario_id": "s0", "status": "failed",
                       "assertions": [{"type": "element_visible", "pass": False,
                                       "message": "仍失败"}]}],
        "summary": {"total": 1, "passed": 0, "warnings": 0, "failed": 1,
                    "errors": 0, "blocked_env": 0},
    }


def _mk_dispatch_pipe(tmp_path: Path, sm: StateMachine, fix_result,
                      stage2_report, *, serving_stub=None):
    """dispatch_minor_defect_fastlane 全链替身（真实 fastlane/serving 函数）。"""
    logger = _RecordingLogger()
    calls = {}

    def _execute_agent(spec, agent_type, run_id, detail=None):
        calls["run_id"] = run_id
        calls["detail"] = detail
        return fix_result

    def _stage2(spec, verify_dir, scenarios_path, skip_prune=False):
        calls["stage2"] = str(scenarios_path)
        # 真实执行根决策的印记行为镜像：修复 serving 条目在场且目录存活
        # → 执行根含修复（生产代码在 pipeline._execute_stage2 决策点回填）
        entry = (pipe.__dict__.get("_contract_static_servers") or {}).get(spec)
        rc = (pipe.__dict__.get(fl.FASTLANE_REPAIR_CONTEXT_ATTR) or {}).get(spec)
        if isinstance(entry, dict) and entry.get("fastlane_repair") and isinstance(rc, dict):
            if entry.get("wt_path") and Path(entry["wt_path"]).is_dir():
                rc["exec_root_saw_repair"] = True
        return None, stage2_report, True, "", False

    ctx = SimpleNamespace(
        project_root=tmp_path,
        state_machine=sm,
        logger=logger,
        agent_runner=SimpleNamespace(_execute_agent=_execute_agent),
    )
    pipe = SimpleNamespace(
        _context=ctx,
        _execute_stage2=_stage2,
        _failed_scenario_ids=lambda spec: ["s0"],
        _apply_verified=lambda spec, jr, rep: sm.update_spec(
            spec, {"status": "verified"}),
        _contract_static_servers={},
    )
    # serving 拆除/回收挂真实 serving 模块函数（teardown 行为可断言）
    pipe._evict_spec_serving = lambda spec_name: _evict_spec_serving(pipe, spec_name)
    pipe._remove_serving_worktree = lambda wt_path: _remove_serving_worktree(pipe, wt_path)
    if serving_stub is not None:
        pipe._serve_repair_branch_instance = serving_stub
    return pipe, calls


DECISION = {
    "eligible": True, "path": "fastlane", "failed_id": "s0",
    "subset_ids": ["s0"], "affected_files": ["core/runner.py"],
}


def _seed_serve_contract(root: Path):
    """仓内最小 serve 契约（供给单点可达形态；无 prepare 段零构建副作用）。"""
    (root / ".fenix").mkdir(parents=True, exist_ok=True)
    (root / ".fenix" / "verify.yaml").write_text(
        "serve:\n  kind: static\n  root: src\n", encoding="utf-8"
    )


class TestDispatchIdleDefer:
    def test_invisible_repair_defers_without_escalation(self, tmp_path):
        """修复不可见（受理上下文在册、执行根 main 域、分支未合回）→ 子集
        重验败记「受理重验空转」：dispatched=True 短路整轮派发、不计升级
        连败、不追加 fail_history；终态后 worktree 回收、分支保留、上下文
        清除（1.2 后半同点断言）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        fix_result = SimpleNamespace(
            success=True, branch=REPAIR_BRANCH, worktree_path=str(wt),
            run_id="code-fix-fastlane-x-1", error="")
        pipe, calls = _mk_dispatch_pipe(root, sm, fix_result,
                                        _failing_stage2_report())
        outcome = fl.dispatch_minor_defect_fastlane(pipe, SPEC, DECISION)
        # 空转顺延：短路整轮派发（dispatched=True），非车道失败回落
        assert outcome["dispatched"] is True
        assert outcome["idle_deferred"] is True
        entry = sm.read_one(SPEC)
        assert int(entry.get("_verify_fail_rounds", 0)) == 0, "升级闸门连败不计"
        assert int(entry.get(fl.FASTLANE_STREAK_FIELD, 0)) == 1, "车道 streak 防打转"
        # fail_history 不追加（verdict-failure-passthrough 豁免形态）
        vp = root / ".fenix" / "verify-progress" / SPEC
        assert not (vp / "fail_history.json").exists()
        record = json.loads(
            fl.fastlane_decision_path(root, SPEC).read_text(encoding="utf-8"))
        assert record["stage"] == "reverify-idle-deferred"
        # 1.2 后半：受理上下文清除 + worktree 回收 + 分支保留
        assert SPEC not in (pipe.__dict__.get(fl.FASTLANE_REPAIR_CONTEXT_ATTR) or {})
        assert not wt.exists(), "重验终态后 worktree 照常回收"
        assert _git(root, "rev-parse", "--verify", REPAIR_BRANCH).returncode == 0
        assert calls["run_id"].startswith(fl.FASTLANE_RUN_ID_PREFIX)


class TestDispatchRepairVisible:
    def test_visible_repair_failure_counts_normally(self, tmp_path):
        """修复在执行根可见（serving 收编 + saw_repair 印记）且仍败 → 照常
        计数升级（车道 streak 回落记账、dispatched=False 交整轮路径）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        # serve 契约在场（供给函数只有契约存在才调 serving 构建单点）；
        # 场景文件在场（subset_reverify 场景缺失门早退会绕过执行根印记）
        _seed_serve_contract(root)
        _seed_scenarios(root)
        fix_result = SimpleNamespace(
            success=True, branch=REPAIR_BRANCH, worktree_path=str(wt),
            run_id="code-fix-fastlane-x-2", error="")

        def _serving_stub(spec_name, wt_path, tip_arg, contract, scenarios_path):
            # 供给成功替身：注册带印记的 serving 条目（静态实例形态）
            pipe.__dict__["_contract_static_servers"][spec_name] = {
                "server": SimpleNamespace(ok=True, alive=True,
                                          base_url="http://127.0.0.1:59998"),
                "wt_path": str(wt_path),
                "head": tip_arg,
                "mode": "static",
                "fastlane_repair": True,
            }
            return True, False, "修复分支实例已就位（替身）"

        pipe, calls = _mk_dispatch_pipe(
            root, sm, fix_result, _failing_stage2_report(),
            serving_stub=_serving_stub)
        outcome = fl.dispatch_minor_defect_fastlane(pipe, SPEC, DECISION)
        assert outcome["dispatched"] is False
        assert outcome.get("idle_deferred") is None
        entry = sm.read_one(SPEC)
        assert int(entry.get(fl.FASTLANE_STREAK_FIELD, 0)) == 1, "修复可见仍败照常计数"
        assert int(entry.get("_verify_fail_rounds", 0)) == 0, (
            "fastlane 车道不递增验证轮预算（单一写点约定不变）")
        # 终态回收照常（可见失败同样走 finally teardown）
        assert not wt.exists()
        assert _git(root, "rev-parse", "--verify", REPAIR_BRANCH).returncode == 0

    def test_converged_repair_clears_context_and_recovers_wt(self, tmp_path):
        """修复可见且重验通过 → 收敛 verified；上下文清除 + worktree 回收 +
        分支保留（merge-back 主线纪律不变）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        _seed_serve_contract(root)
        _seed_scenarios(root)
        fix_result = SimpleNamespace(
            success=True, branch=REPAIR_BRANCH, worktree_path=str(wt),
            run_id="code-fix-fastlane-x-3", error="")

        def _serving_stub(spec_name, wt_path, tip_arg, contract, scenarios_path):
            pipe.__dict__["_contract_static_servers"][spec_name] = {
                "server": SimpleNamespace(ok=True, alive=True,
                                          base_url="http://127.0.0.1:59997"),
                "wt_path": str(wt_path),
                "head": tip_arg,
                "mode": "static",
                "fastlane_repair": True,
            }
            return True, False, "修复分支实例已就位（替身）"

        passing = {
            "scenarios": [{"scenario_id": "s0", "status": "pass"}],
            "summary": {"total": 1, "passed": 1, "warnings": 0, "failed": 0,
                        "errors": 0, "blocked_env": 0},
        }
        pipe, calls = _mk_dispatch_pipe(root, sm, fix_result, passing,
                                        serving_stub=_serving_stub)
        outcome = fl.dispatch_minor_defect_fastlane(pipe, SPEC, DECISION)
        assert outcome["dispatched"] is True
        assert outcome["converged"] is True
        assert sm.read_one(SPEC).get("status") == "verified"
        # 收敛清零车道 streak（既有口径不变）
        assert int(sm.read_one(SPEC).get(fl.FASTLANE_STREAK_FIELD, 0)) == 0
        assert not wt.exists(), "收敛后 worktree 照常回收（分支保留供 merge-back）"
        assert _git(root, "rev-parse", "--verify", REPAIR_BRANCH).returncode == 0
        assert SPEC not in (pipe.__dict__.get(fl.FASTLANE_REPAIR_CONTEXT_ATTR) or {})


# ── 2.2：清理时序（runner 延迟清理 + 终态回收）───────────────────────────


def _mk_finalize_runner(proot: Path, wt: Path, cleaned: list):
    """可跑真实 _finalize_success 的最小 AgentRunner（依赖全部 stub，
    装置对齐 tests/test_host_change_governance.py 先例）。"""
    runner = AgentRunner.__new__(AgentRunner)
    runner.config = {}
    runner.project_root = proot
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    runner.logger = _RecordingLogger()
    runner.worktree_manager = SimpleNamespace(
        cleanup=lambda p, success: (
            cleaned.append((p, success)),
            shutil.rmtree(p, ignore_errors=True),
        ),
        keep_for_reuse=lambda *a, **k: None,
        get_branch_name=lambda p: REPAIR_BRANCH,
    )
    runner.__dict__["_provider_circuit_instance"] = SimpleNamespace(
        provider_circuits={})
    runner.__dict__["_v2_server_instance"] = SimpleNamespace(
        _v2_stop_for_worktree=lambda p: None)
    runner._git_status_porcelain = lambda p: []
    runner._should_keep_worktree_for_partial = lambda s, p: False
    runner._daily_count_lock = threading.Lock()
    runner._daily_run_count = 0
    runner._reset_instant_fail = lambda s: None
    runner._reset_signal_kill = lambda s: None
    runner._accumulate_token_usage = lambda *a, **k: None
    runner._record_verify_progress_tokens = lambda *a, **k: None
    runner._log_run_metrics = lambda *a, **k: None
    runner._cancel_clear = lambda r: None
    runner.state_machine = None
    return runner


class TestDeferredCleanupRunner:
    def test_fastlane_codefix_defers_cleanup(self, tmp_path):
        """fastlane 前缀 code-fix run 成功 → 不即时 cleanup（worktree 保留
        供受理重验）、交接 handed_off、wt_path 回传受理段。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        cleaned = []
        runner = _mk_finalize_runner(root, wt, cleaned)
        result = runner._finalize_success(
            spec_name=SPEC, agent_type="code-fix",
            run_id="code-fix-fastlane-spec-a-abc123-1733000000",
            attempt_run_id="code-fix-fastlane-spec-a-abc123-1733000000-a1",
            attempt=1, start_time=0.0, turns=3, usage_info={},
            provider_name=None, model=None,
            wt_path=wt, output="ok", branch=REPAIR_BRANCH, handed_off=set(),
        )
        assert cleaned == [], "重验窗口内不得即时清理"
        assert wt.exists(), "延迟清理：worktree 保留至重验终态"
        assert result.worktree_path == Path(wt), "wt_path 回传受理段"
        assert result.branch == REPAIR_BRANCH
        assert result.success is True

    def test_regular_codefix_cleanup_unchanged(self, tmp_path):
        """非 fastlane code-fix 载具（code-review-fix 等）照走既有即时
        cleanup 语义，零行为变化。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        cleaned = []
        runner = _mk_finalize_runner(root, wt, cleaned)
        result = runner._finalize_success(
            spec_name="code-review-fix", agent_type="code-fix",
            run_id="code-fix-1733000001",
            attempt_run_id="code-fix-1733000001-a1",
            attempt=1, start_time=0.0, turns=3, usage_info={},
            provider_name=None, model=None,
            wt_path=wt, output="ok", branch=REPAIR_BRANCH, handed_off=set(),
        )
        assert cleaned and cleaned[0][1] is True, "非 fastlane 载具照常清理"
        assert not wt.exists()
        assert result.worktree_path is None

    def test_is_fastlane_repair_run_predicate(self, tmp_path):
        """判据单点：前缀常量消费 + 非 code-fix 载具恒 False。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        runner = _mk_finalize_runner(root, wt, [])
        assert runner._is_fastlane_repair_run(
            "code-fix", "code-fix-fastlane-s-h1-1733000002") is True
        assert runner._is_fastlane_repair_run(
            "code-fix", "code-fix-1733000003") is False
        assert runner._is_fastlane_repair_run(
            "code-fix", "code-fix-prefreeze-s-h2-1733000004") is False
        assert runner._is_fastlane_repair_run(
            "implementer", "code-fix-fastlane-s-h3-1733000005") is False


class TestTeardownRecovers:
    def test_teardown_removes_wt_keeps_branch_clears_ctx(self, tmp_path):
        """重验终态后 teardown：实例条目驱逐 + worktree remove + 分支保留 +
        上下文清除（幂等：重复调用安全空转）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        _set_repair_ctx(pipe, root, wt, tip)
        _set_repair_serving(pipe, wt)
        setup = {"branch": REPAIR_BRANCH, "wt_path": str(wt), "ctx": None,
                 "serving_note": ""}
        fl._teardown_repair_reverify(pipe, SPEC, setup)
        assert not wt.exists(), "重验终态后 worktree 照常回收"
        assert _git(root, "rev-parse", "--verify", REPAIR_BRANCH).returncode == 0, \
            "分支保留供 merge-back（终态与 cleanup(success=True) 一致）"
        assert SPEC not in (pipe.__dict__.get(fl.FASTLANE_REPAIR_CONTEXT_ATTR) or {})
        assert SPEC not in pipe.__dict__.get("_contract_static_servers", {})
        # 幂等：无条目形态安全空转
        fl._teardown_repair_reverify(pipe, SPEC, setup)

    def test_setup_without_wt_path_zero_context(self, tmp_path):
        """实例定位失败（无分支/无 wt_path/目录失联）→ 零上下文零供给，
        重验按既有 main 域执行（1.3 空转对账失败面兜底）。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        pipe = _mk_pipeline(root, sm)
        fix_result = SimpleNamespace(success=True, branch=None,
                                     worktree_path=None, error="")
        setup = fl._setup_repair_reverify(pipe, SPEC, fix_result, "run-1")
        assert setup["ctx"] is None
        assert fl.FASTLANE_REPAIR_CONTEXT_ATTR not in pipe.__dict__
        # 目录失联形态
        fix_result2 = SimpleNamespace(success=True, branch=REPAIR_BRANCH,
                                      worktree_path=str(tmp_path / "gone-wt"),
                                      error="")
        setup2 = fl._setup_repair_reverify(pipe, SPEC, fix_result2, "run-2")
        assert setup2["ctx"] is None
        assert fl.FASTLANE_REPAIR_CONTEXT_ATTR not in pipe.__dict__


class TestNoRepairBaselineUnchanged:
    def test_dispatch_without_repair_falls_back_normally(self, tmp_path):
        """无修复分支（台账无 fixed＝fix_result 无分支现场）→ 行为与现状
        完全一致：零上下文零供给、重验败走既有回落记账（streak 递增、
        dispatched=False 交整轮路径）、升级计数不经 fastlane 递增。"""
        root, wt, tip = _mk_repo_with_repair(tmp_path)
        sm = _mk_sm(tmp_path)
        fix_result = SimpleNamespace(success=True, branch="",
                                     worktree_path="", error="")
        pipe, calls = _mk_dispatch_pipe(root, sm, fix_result,
                                        _failing_stage2_report())
        outcome = fl.dispatch_minor_defect_fastlane(pipe, SPEC, DECISION)
        assert outcome["dispatched"] is False
        assert outcome.get("idle_deferred") is None
        entry = sm.read_one(SPEC)
        assert int(entry.get(fl.FASTLANE_STREAK_FIELD, 0)) == 1, "既有回落记账口径"
        assert int(entry.get("_verify_fail_rounds", 0)) == 0, (
            "升级闸门计数由回落路径单点递增（fastlane 不预记，现状一致）")
        assert fl.FASTLANE_REPAIR_CONTEXT_ATTR not in pipe.__dict__
        record = json.loads(
            fl.fastlane_decision_path(root, SPEC).read_text(encoding="utf-8"))
        assert record["stage"] == "dispatch-failed", "回落留痕 stage 与现状一致"
