"""evo-add-freeze-inflight-repair-mutex 能力测试。

覆盖 spec 全部 Scenario：
- 在飞修复 run（impl 车道 / code-fix 车道任一）抑制冻结落地：本扫描周期不落
  冻结、留痕「升级冻结顺延」并计 spec 级顺延轮次，在飞子进程不被击杀（2.1/2.2）
- 连续顺延达到 2 个扫描周期后强制落地，error 追加「在飞修复等待超限（顺延 N
  轮）」标注（2.1）
- 在飞 run 到达终态后下一扫描周期恢复照常判定（失败/超时 → 冻结正常落地）
  （2.1）
- 无在飞 run 时行为与现状完全一致（error 文案与冻结写形态不变）（2.1）

夹具：真实 StateMachine + FamilyGovernor（门面 pm 桩），对齐
test_fastlane_items_dispatch 的 _mk_governor 风格；在飞形态经 agent_runner
替身的三级判活梯（has_active_worktree / has_live_attempt）与 .fenix/runs
code-fix 流文件种子两路注入。
"""

import json
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.pm_engine.engine import PMEngine
from core.pm_engine.family import (
    ESCALATION_FREEZE_DEFER_MAX_ROUNDS,
    FamilyGovernor,
)
from core.state_machine import (
    ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD,
    StateMachine,
)


class FakeLogger:
    """四方法记录型 logger（断言顺延留痕文案用）。"""

    def __init__(self):
        self.records: list = []

    def _rec(self, level, *a):
        self.records.append((level, " ".join(str(x) for x in a)))

    def debug(self, *a, **k):
        self._rec("DEBUG", *a)

    def info(self, *a, **k):
        self._rec("INFO", *a)

    def warning(self, *a, **k):
        self._rec("WARNING", *a)

    def error(self, *a, **k):
        self._rec("ERROR", *a)

    def messages(self, level=None):
        return [
            m for lv, m in self.records if level is None or lv == level
        ]


def _mk_governor(tmp_path: Path, *, fail_rounds: int = 2,
                 has_active_worktree=False, has_live_attempt=False):
    """构造 FamilyGovernor（真实 StateMachine + 可控在飞形态的 agent_runner 替身）。

    has_active_worktree / has_live_attempt 为布尔在飞注入点（判活梯前两级）；
    pgrep 兜底在夹具中因 worktrees 目录缺席自然判不存活。两级全 False 且无
    code-fix 流种子 = 无在飞形态。
    """
    (tmp_path / ".fenix").mkdir(parents=True, exist_ok=True)
    sm = StateMachine(tmp_path / ".fenix" / "STATE.md", FakeLogger())
    sm.add_spec("spec-a", {
        "status": "bug-found",
        "priority": 5,
        "_verify_fail_rounds": fail_rounds,
    })
    agent_runner = SimpleNamespace(
        worktree_manager=SimpleNamespace(
            has_active_worktree=lambda spec: has_active_worktree,
        ),
        has_live_attempt=lambda spec: has_live_attempt,
    )
    pm = SimpleNamespace(
        project_root=tmp_path,
        logger=FakeLogger(),
        state_machine=sm,
        config={},
        # 替身对齐真实 PMEngine 接口（item b5b47749ecf9 回归修复）：family
        # 冻结复查经 self._pm._frozen_state 复用引擎静态双判据，替身须提供
        _frozen_state=PMEngine._frozen_state,
        agent_runner=agent_runner,
        _verification=None,
        _failed_scenario_ids=lambda spec: ["s0"],
        _append_fail_history=MagicMock(),
        _read_fail_history=lambda spec: [],
        _clear_fail_history=MagicMock(),
        _append_project_log=MagicMock(),
        _enqueue=MagicMock(),
    )
    governor = FamilyGovernor(pm)
    governor._send_human_escalation_alert = MagicMock()
    return governor, pm, sm


def _seed_codefix_stream(tmp_path: Path, spec: str = "spec-a",
                         *, terminal_tail: bool = False, stale: bool = False,
                         lane: str = "prefreeze"):
    """种一个 code-fix 车道 run 流文件（.fenix/runs/）。

    terminal_tail=True 时末行为 result 终态事件（判不在飞）；stale=True 时
    mtime 回拨到回退窗口之外（判不在飞）。默认形态 = 新鲜 + 非终态（判在飞）。
    """
    runs_dir = tmp_path / ".fenix" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    # run_id 形态对齐 fastlane 派发单源（uuid4().hex[:6] 恰 6 hex + unix 秒）
    run_id = f"code-fix-{lane}-{spec}-{uuid.uuid4().hex[:6]}-{int(time.time())}"
    f = runs_dir / f"{run_id}.jsonl"
    lines = [{"type": "system", "subtype": "init"}]
    if terminal_tail:
        lines.append({"type": "result", "subtype": "success"})
    f.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n",
        encoding="utf-8",
    )
    if stale:
        old = time.time() - 3600
        import os

        os.utime(f, (old, old))
    return f


class _FreezeMutexBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.tmp_path = Path(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _bug_found(self, fail_rounds: int = 2):
        governor, pm, sm = _mk_governor(
            self.tmp_path, fail_rounds=fail_rounds, **self._inflight()
        )
        governor._do_spec_bug_found("spec-a", "product")
        return governor, pm, sm

    def _inflight(self) -> dict:
        """子类覆写：注入在飞形态。"""
        return {}


class TestInflightSuppressesFreeze(_FreezeMutexBase):
    """Scenario: 在飞修复 run 抑制冻结落地（impl 车道，worktree 判活梯命中）。"""

    def _inflight(self) -> dict:
        return {"has_active_worktree": True}

    def test_first_defer_does_not_land_freeze(self):
        """在飞 impl run 时冻结顺延：不落地、计数 +1、在飞子进程不被击杀。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        # 冻结未落地：状态未被拉回 blocked、无 frozen 标记（在飞子进程不进
        # frozen-terminated 终态链路即不被击杀——冻结写是击杀的唯一扳机）
        self.assertEqual(entry["status"], "bug-found")
        self.assertNotEqual(entry["status"], "blocked")
        self.assertFalse(entry.get("frozen"))
        # spec 级顺延计数 +1 落盘（dashboard/STATE 可观测）
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 1
        )
        # 留痕「升级冻结顺延」
        warnings = pm.logger.messages("WARNING")
        self.assertTrue(
            any("升级冻结顺延" in m and "spec-a" in m for m in warnings),
            f"顺延留痕缺失: {warnings}",
        )
        # 人工升级告警未发（冻结未落地）
        governor._send_human_escalation_alert.assert_not_called()

    def test_consecutive_defers_reach_cap_then_land_with_overrun_note(self):
        """连续顺延达上限（2 周期）后强制落地，error 追加「等待超限」标注。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        # 第 1 周期：顺延（计数 1）
        entry = sm.read_one("spec-a")
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 1
        )
        # 第 2 周期（新 bug-found 事件、在飞仍未终态）：顺延计数达上限 → 落地
        sm.update_spec("spec-a", {"status": "bug-found"})
        governor._do_spec_bug_found("spec-a", "product")
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")
        self.assertIs(entry.get("frozen"), True)
        # error 追加「在飞修复等待超限（顺延 N 轮）」标注
        err = str(entry.get("error") or "")
        self.assertIn("在飞修复等待超限", err)
        self.assertIn(
            f"顺延 {ESCALATION_FREEZE_DEFER_MAX_ROUNDS} 轮", err
        )
        # 冻结落地随同一原子写复位顺延计数（「连续」链收口）
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 0
        )
        # 人工升级告警携带超限标注
        governor._send_human_escalation_alert.assert_called_once()
        desc = governor._send_human_escalation_alert.call_args.kwargs.get(
            "description", ""
        )
        self.assertIn("在飞修复等待超限", desc)

    def test_defer_resumes_normal_judgment_after_inflight_terminal(self):
        """在飞 run 终态（失败/超时）后下一周期恢复照常判定：冻结正常落地。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "bug-found")  # 第 1 周期顺延
        # 在飞 run 到达终态（判活梯全 False）→ 第 2 周期冻结正常落地（不带
        # 超限标注——「连续」链未达上限即中断）
        governor.agent_runner_ladder_off = True  # 占位属性（仅可读性，无消费）
        pm.agent_runner.worktree_manager.has_active_worktree = (
            lambda spec: False
        )
        pm.agent_runner.has_live_attempt = lambda spec: False
        sm.update_spec("spec-a", {"status": "bug-found"})
        governor._do_spec_bug_found("spec-a", "product")
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")
        self.assertIs(entry.get("frozen"), True)
        err = str(entry.get("error") or "")
        self.assertNotIn("在飞修复等待超限", err)
        self.assertIn("升级闸门连续失败第", err)
        # 顺延计数随冻结落地复位
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 0
        )


class TestNoInflightUnchanged(_FreezeMutexBase):
    """Scenario: 无在飞 run 时行为与现状完全一致。"""

    def test_freezes_immediately_with_legacy_error_shape(self):
        """无在飞形态：fail_rounds 2→3 即冻结，error 文案与现状逐字一致。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")
        self.assertIs(entry.get("frozen"), True)
        err = str(entry.get("error") or "")
        self.assertIn("升级闸门连续失败第 3 轮，已冻结等待人工裁决。", err)
        self.assertNotIn("在飞修复等待超限", err)
        self.assertIn(
            "详见 `spec/changes/spec-a/verification-report.md`", err
        )
        # 顺延计数保持 0、无顺延留痕
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 0
        )
        self.assertFalse(
            any("升级冻结顺延" in m for m in pm.logger.messages())
        )
        governor._send_human_escalation_alert.assert_called_once()


class TestCodeFixLaneInflight(_FreezeMutexBase):
    """Scenario: code-fix 车道（fastlane run）在飞同样触发顺延（2.2 双车道）。"""

    def _inflight(self) -> dict:
        # 判活梯两级全 False（impl 车道无在飞），在飞形态经 code-fix 流
        # 新鲜度探针注入（setUp 后种流文件——借 _bug_found 前钩子）
        return {}

    def setUp(self):
        super().setUp()
        self._stream = _seed_codefix_stream(self.tmp_path, "spec-a")

    def test_codefix_stream_inflight_defers(self):
        """fastlane code-fix run 流新鲜+非终态 → 顺延且计数 +1。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "bug-found")
        self.assertFalse(entry.get("frozen"))
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 1
        )
        warnings = pm.logger.messages("WARNING")
        self.assertTrue(
            any("升级冻结顺延" in m and "code-fix-stream" in m
                for m in warnings),
            f"code-fix 车道顺延留痕缺失: {warnings}",
        )
        governor._send_human_escalation_alert.assert_not_called()

    def test_terminal_tail_does_not_defer(self):
        """code-fix 流末行终态（run 已收口）→ 不顺延，冻结照常落地。"""
        self._stream.unlink()
        _seed_codefix_stream(self.tmp_path, "spec-a", terminal_tail=True)
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")
        self.assertNotIn("在飞修复等待超限", str(entry.get("error") or ""))

    def test_stale_stream_does_not_defer(self):
        """code-fix 流过期（超出回退窗口）→ 不顺延，冻结照常落地。"""
        self._stream.unlink()
        _seed_codefix_stream(self.tmp_path, "spec-a", stale=True)
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")

    def test_prefreeze_lane_stream_also_defers(self):
        """冻结前分流载具（code-fix-prefreeze-）同样命中顺延。"""
        self._stream.unlink()
        _seed_codefix_stream(self.tmp_path, "spec-a", lane="fastlane")
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "bug-found")
        self.assertFalse(entry.get("frozen"))

    def test_prefix_collision_spec_not_attributed(self):
        """spec 名互为前缀不过配：他 spec（spec-a-b）的流不使 spec-a 顺延。"""
        self._stream.unlink()
        _seed_codefix_stream(self.tmp_path, "spec-a-b")
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")


class TestImplLaneInflight(_FreezeMutexBase):
    """Scenario: impl 车道（bug-found 打回链 impl run）在飞触发顺延（2.2）。"""

    def _inflight(self) -> dict:
        return {"has_live_attempt": True}

    def test_impl_lane_live_attempt_defers(self):
        """has_live_attempt 判活梯命中（impl run 子进程存活）→ 顺延。"""
        governor, pm, sm = self._bug_found(fail_rounds=2)
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "bug-found")
        self.assertFalse(entry.get("frozen"))
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 1
        )

    def test_worktree_lock_rung_defers(self):
        """has_active_worktree 判活梯首级命中（impl/code-fix 锁登记）→ 顺延。"""
        governor, pm, sm = _mk_governor(
            self.tmp_path, fail_rounds=2, has_active_worktree=True
        )
        governor._do_spec_bug_found("spec-a", "product")
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "bug-found")
        self.assertFalse(entry.get("frozen"))
        self.assertEqual(
            int(entry.get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)), 1
        )


class TestMagicMockFixtureParity(unittest.TestCase):
    """夹具免疫回归：MagicMock agent_runner（test_inplace_bug_repair 等既有
    测试的替身形态）不得被判活梯误判为在飞（is True 严格判定口径）。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.tmp_path = Path(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_magicmock_agent_runner_does_not_defer(self):
        from unittest.mock import MagicMock as _MM

        (self.tmp_path / ".fenix").mkdir(parents=True, exist_ok=True)
        sm = StateMachine(self.tmp_path / ".fenix" / "STATE.md", FakeLogger())
        sm.add_spec("spec-a", {
            "status": "bug-found", "priority": 5, "_verify_fail_rounds": 2,
        })
        pm = SimpleNamespace(
            project_root=self.tmp_path,
            logger=FakeLogger(),
            state_machine=sm,
            config={},
            # 同上：替身须提供真实 _frozen_state（item b5b47749ecf9 回归修复）
            _frozen_state=PMEngine._frozen_state,
            agent_runner=_MM(),  # 裸 MagicMock（bool 恒真替身）
            _verification=None,
            _failed_scenario_ids=lambda spec: ["s0"],
            _append_fail_history=MagicMock(),
            _read_fail_history=lambda spec: [],
            _clear_fail_history=MagicMock(),
            _append_project_log=MagicMock(),
            _enqueue=MagicMock(),
        )
        governor = FamilyGovernor(pm)
        governor._do_spec_bug_found("spec-a", "product")
        entry = sm.read_one("spec-a")
        self.assertEqual(entry["status"], "blocked")
        self.assertNotIn("在飞修复等待超限", str(entry.get("error") or ""))


if __name__ == "__main__":
    unittest.main()
