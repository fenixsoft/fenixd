"""test_review_early_exit_takeover.py — 审查早退机械判定与同迭代即时接管测试
（add-review-early-exit-takeover 4.1–4.4）

覆盖：

- 收尾对账：success 终态 + 计划缺批判早退（``CodeReviewResult.early_exit`` /
  ``undispatched_batches`` / 锚 ``gap_kind`` / run_metrics 行）；429 止损标记、
  error、超时（异常折算）收场不判早退；无缺批的其余缺口 gap_kind=other；
  锚 payload 新字段（gap_kind / undispatched_batches）读写原样透传；
  风暴 + 计划缺批强制覆盖缺口降格（缺口低于阈值也不判 success）、止损
  收场自审占比留痕（self_reviewed_rows/shard_rows）、window 档风暴收场
  不写缺口锚不走降格；
- 即时接管：worker 在 run 返回 ``early_exit=True`` 后同迭代调用锚消费并派发
  续审（日志含 ``takeover=early_exit`` 与 ``takeover_latency_s``）；夜窗 /
  单飞 / attempts 耗尽 / 429 归因拒绝时回退 tick 通道且锚在册、不重复派发；
  非早退缺口不触发接管；接管模式续审 run 自身早退不递归接管；
  风暴锚（gap_kind=review_429_storm）不做同迭代即时接管、保持在册沿
  tick 通道续审；
- 计划接管：``write_takeover_plan`` 只含缺批（批文件 ∩ 剩余）+ 尾批；
  origin 计划缺失 / 损坏返回 None 且派发照常（留痕「无计划可接管」）；
  prompt 在 ``takeover_plan_path`` 非空时渲染条款、为空时不渲染且与改动前
  逐字节一致；
- 连续早退信号：连续 2 个 scheduled 早退落一条 info 信号（同日去重）；
  单次不落；非早退 run 清零。

收尾链路驱动形态沿 tests/test_code_review_coverage_gate.py（最小 runner
替身写真实 out 产物，聚合读取/落账/核销/锚/告警全走生产代码）；worker 与
checkpoint 替身注入形态沿 tests/test_code_review_night_resume.py。
"""

import json
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from core.admin_store import AdminStore, SIGNAL
from core.code_review import (
    read_pending_writeoff,
    write_pending_writeoff,
    write_takeover_plan,
)
from core.agent_runner.maintenance_runs import run_code_review


def _make_repo() -> Path:
    root = Path(tempfile.mkdtemp(prefix="cr-early-exit-"))
    (root / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    (root / ".fenix" / "runs").mkdir(parents=True, exist_ok=True)
    return root


def _files(prefix: str, count: int) -> list:
    return [f"{prefix}/f{i}.py" for i in range(count)]


class _FakeLogger:
    def __init__(self):
        self.records = []

    def info(self, tag, message):
        self.records.append(f"INFO {tag} {message}")

    def warning(self, tag, message):
        self.records.append(f"WARNING {tag} {message}")

    def error(self, tag, message):
        self.records.append(f"ERROR {tag} {message}")

    def has(self, needle: str) -> bool:
        return any(needle in r for r in self.records)


# ── 4.1 收尾对账：最小 runner 替身（沿 coverage gate 形态） ─────────────


class _GateRunner:
    """最小 runner 替身：_run_agent 写真实 out 产物后返回（或抛出）。"""

    def __init__(self, proot, run_id, covered_files, *, output="output",
                 run_exc=None):
        self.project_root = Path(proot)
        self.logger = _FakeLogger()
        self.config = {}
        self._run_id = run_id
        self._covered = list(covered_files)
        self._output = output
        self._run_exc = run_exc
        self.metrics = []

    def _unique_code_review_run_id(self):
        return self._run_id

    def _build_prompt(self, run_id, agent_type, detail=None):
        return "prompt"

    def _get_agent_model_assignment(self, name):
        return None

    def _get_admin_model(self):
        return "test-model"

    def _run_agent(self, prompt, root, run_id, model_override, env_overrides,
                   max_turns=None, spec_name=None, agent_type=None):
        if self._run_exc is not None:
            raise self._run_exc
        path = (self.project_root / ".fenix" / "code-review"
                / f"out-{run_id}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(
                json.dumps({"file": f, "findings": []}, ensure_ascii=False) + "\n"
                for f in self._covered),
            encoding="utf-8")
        return (self._output, 3, "session", {}, None)

    def _extract_usage_info(self, x):
        return {}

    def _accumulate_code_review_tokens(self, run_id, usage):
        return None

    def _read_code_review_out(self, project_root, run_id):
        from core.agent_runner import maintenance_runs

        return maintenance_runs._read_code_review_out(self, project_root, run_id)

    # 显式签名镜像生产 _log_run_metrics（替身保真守卫禁 **kwargs 宽容替身）
    def _log_run_metrics(self, *, run_id, spec_name, agent_type,
                         duration_seconds, turns, usage_info, terminal,
                         provider=None, model=None, latency=None,
                         toolface=None, admission=None, early_exit=None):
        row = dict(
            run_id=run_id, spec_name=spec_name, agent_type=agent_type,
            duration_seconds=duration_seconds, turns=turns,
            usage_info=usage_info, terminal=terminal, provider=provider,
            model=model, latency=latency, toolface=toolface,
        )
        if admission is not None:
            row["admission"] = admission
        if early_exit is not None:
            row["early_exit"] = early_exit
        self.metrics.append(row)


def _write_origin_manifest(proot, run_id, files):
    (proot / ".fenix" / "code-review" / f"manifest-{run_id}.json").write_text(
        json.dumps({"run_id": run_id, "scope": "full", "files": list(files)},
                   ensure_ascii=False),
        encoding="utf-8")


def _write_plan(proot, run_id, batches):
    (proot / ".fenix" / "code-review" / f"plan-{run_id}.json").write_text(
        json.dumps(batches, ensure_ascii=False), encoding="utf-8")


def _read_signals(proot, signal_type=None):
    recs = AdminStore(proot).read_all()
    if signal_type is not None:
        recs = [r for r in recs if r.get("signal_type") == signal_type]
    return recs


class TestEarlyExitDetection(unittest.TestCase):
    """4.1 收尾对账：计划缺批 ∧ 成功终态判早退；非早退收场不判。"""

    def setUp(self):
        self.proot = _make_repo()
        self.manifest = _files("src", 100)

    def tearDown(self):
        shutil.rmtree(str(self.proot), ignore_errors=True)

    def _run(self, run_id, covered, *, output="output", run_exc=None,
             plan=True):
        runner = _GateRunner(self.proot, run_id, covered, output=output,
                             run_exc=run_exc)
        if plan:
            _write_plan(self.proot, run_id, [
                {"batch": "b1", "files": list(self.manifest[0:50])},
                {"batch": "b2", "files": list(self.manifest[50:80])},
                {"batch": "b3", "files": list(self.manifest[80:100])},
            ])
        result = run_code_review(
            runner, list(self.manifest), review_kind="manual_full",
            window_start=None, scope="full")
        return result, runner

    def test_success_with_missing_batches_judged_early_exit(self):
        # 覆盖 b1（前 50），计划 b2/b3 零结果行 → 早退 + 缺批清单 + 锚分类
        covered = self.manifest[:50]
        result, runner = self._run("code-review-2001", covered)
        self.assertTrue(result.early_exit, "计划缺批 ∧ success 终态 → 早退")
        self.assertEqual(result.undispatched_batches, ["b2", "b3"])
        # 终态仍按覆盖缺口降格 partial（早退只追加分类不改变终态判定）
        self.assertFalse(result.success)
        self.assertEqual(runner.metrics[-1].get("terminal"), "partial")
        self.assertEqual(
            runner.metrics[-1].get("early_exit"),
            {"early_exit": True, "undispatched_batches": 2})
        # 锚 payload：gap_kind=early_exit 与未派发批清单
        anchor = read_pending_writeoff(self.proot)
        self.assertEqual(anchor.get("reason"), "coverage_gap")
        self.assertEqual(anchor.get("gap_kind"), "early_exit")
        self.assertEqual(anchor.get("undispatched_batches"), ["b2", "b3"])
        self.assertEqual(anchor.get("attempts"), 0)

    def test_429_storm_marker_not_early_exit(self):
        covered = self.manifest[:50]
        result, runner = self._run(
            "code-review-2002", covered,
            output="100 files reviewed [review_429_storm=true; failed_shards=3]")
        self.assertFalse(result.early_exit, "429 止损标记收场不判早退")
        self.assertTrue(result.review_429_storm)
        anchor = read_pending_writeoff(self.proot)
        self.assertEqual(anchor.get("gap_kind"), "review_429_storm")
        self.assertNotEqual(anchor.get("gap_kind"), "early_exit")

    def test_storm_closeout_self_review_ratio_logged(self):
        # 止损收场必留自审占比：主产物行=编排者自审行、分片行=子代理行
        #（fix-review-429-storm-and-run-at-default 2.1/规格场景「自审占比留痕」）
        covered = self.manifest[:25]
        out = (self.proot / ".fenix" / "code-review"
               / "out-code-review-2010.jsonl")
        out.write_text(
            "".join(json.dumps({"file": f, "findings": []}) + "\n"
                    for f in covered), encoding="utf-8")
        shard = (self.proot / ".fenix" / "code-review"
                 / "out-code-review-2010-b1.jsonl")
        shard.write_text(
            "".join(json.dumps({"file": f, "findings": []}) + "\n"
                    for f in self.manifest[25:]), encoding="utf-8")
        runner = _GateRunner(
            self.proot, "code-review-2010", covered,
            output="100 files reviewed"
                   " [review_429_storm=true; failed_shards=3]")
        _write_plan(self.proot, "code-review-2010", [
            {"batch": "b1", "files": list(self.manifest[0:50])},
            {"batch": "b2", "files": list(self.manifest[50:80])},
            {"batch": "b3", "files": list(self.manifest[80:100])},
        ])
        run_code_review(runner, list(self.manifest),
                        review_kind="manual_full", window_start=None,
                        scope="full")
        self.assertTrue(
            runner.logger.has("self_reviewed_rows=25 shard_rows=75"),
            "止损收场必留 self_reviewed_rows/shard_rows 留痕")
        self.assertTrue(runner.logger.has("429 风暴止损收场"))

    def test_storm_small_gap_still_demoted(self):
        # 风暴 + 计划缺批强制降格：缺口低于阈值（1/100 = 1% ≤ 2%）也走
        # 覆盖缺口降格（partial + 锚），不允许 success 放行止损收场
        covered = self.manifest[:99]
        runner = _GateRunner(
            self.proot, "code-review-2013", covered,
            output="100 files reviewed"
                   " [review_429_storm=true; failed_shards=3]")
        _write_plan(self.proot, "code-review-2013", [
            {"batch": "b1", "files": list(self.manifest[0:50])},
            {"batch": "b2", "files": list(self.manifest[50:99])},
            {"batch": "b3", "files": list(self.manifest[99:100])},
        ])
        result = run_code_review(runner, list(self.manifest),
                                 review_kind="manual_full", window_start=None,
                                 scope="full")
        self.assertFalse(result.success, "风暴止损收场缺口再小不判 success")
        self.assertFalse(result.early_exit, "风暴收场不判早退（排除项保持）")
        anchor = read_pending_writeoff(self.proot)
        self.assertEqual(anchor.get("reason"), "coverage_gap")
        self.assertEqual(anchor.get("gap_kind"), "review_429_storm")
        self.assertEqual(anchor.get("undispatched_batches"), ["b3"])

    def test_non_storm_closeout_no_ratio_log(self):
        # 非止损收场不留自审占比行（无观测价值的日志不做）
        result, runner = self._run("code-review-2011", self.manifest[:50])
        self.assertFalse(runner.logger.has("self_reviewed_rows="),
                         "非止损收场不留自审占比行")

    def test_window_storm_closeout_no_gap_anchor_no_demotion(self):
        # window 档（window_start 非 None）风暴收场：不写缺口锚、不走降格
        # （既有降格分支仅全仓档可达；可见性由 review_429_storm 告警承担）
        covered = self.manifest[:50]
        runner = _GateRunner(
            self.proot, "code-review-2012", covered,
            output="100 files reviewed"
                   " [review_429_storm=true; failed_shards=3]")
        _write_plan(self.proot, "code-review-2012", [
            {"batch": "b1", "files": list(self.manifest[0:50])},
            {"batch": "b2", "files": list(self.manifest[50:80])},
            {"batch": "b3", "files": list(self.manifest[80:100])},
        ])
        result = run_code_review(
            runner, list(self.manifest), review_kind="scheduled",
            window_start=datetime(2026, 12, 20, 12, 0, 0), scope="window")
        self.assertTrue(result.review_429_storm)
        self.assertFalse(result.early_exit)
        self.assertTrue(result.success, "window 档风暴收场不走覆盖缺口降格")
        self.assertFalse(getattr(result, "coverage_partial", False))
        self.assertEqual(read_pending_writeoff(self.proot), {},
                         "window 档不写缺口锚")

    def test_error_terminal_not_early_exit(self):
        result, _ = self._run(
            "code-review-2003", self.manifest[:50],
            run_exc=Exception("provider 429 killed run"))
        self.assertFalse(result.early_exit, "error 收场不判早退")
        self.assertFalse(result.success)

    def test_timeout_terminal_not_early_exit(self):
        # 超时收场折算为异常路径（run_ok=False），与 error 收场同一早退排除面
        result, _ = self._run(
            "code-review-2004", self.manifest[:50],
            run_exc=TimeoutError("run timed out"))
        self.assertFalse(result.early_exit, "超时收场不判早退")

    def test_gate_fail_not_early_exit(self):
        # 产物硬门拦截（零有效行）折算 run_ok=False，不判早退
        result, _ = self._run("code-review-2005", [])
        self.assertFalse(result.early_exit, "产物硬门拦截收场不判早退")

    def test_gap_without_missing_batches_is_other(self):
        # 每批都有命中行（无计划缺批）但覆盖缺口超阈值 → 非早退，gap_kind=other
        covered = (self.manifest[0:25] + self.manifest[34:59]
                   + self.manifest[67:92])
        result, _ = self._run("code-review-2006", covered)
        self.assertFalse(result.early_exit, "无计划缺批不判早退")
        anchor = read_pending_writeoff(self.proot)
        self.assertEqual(anchor.get("gap_kind"), "other")

    def test_anchor_payload_fields_passthrough(self):
        # 1.3：write/read 对 payload 新字段原样透传（不校验、不改既有键）
        write_pending_writeoff(self.proot, {
            "run_id": "code-review-x",
            "reason": "coverage_gap",
            "attempts": 1,
            "gap_kind": "early_exit",
            "undispatched_batches": ["b8", "b9"],
            "gap": {"uncovered": 3, "total": 10},
        })
        anchor = read_pending_writeoff(self.proot)
        self.assertEqual(anchor.get("gap_kind"), "early_exit")
        self.assertEqual(anchor.get("undispatched_batches"), ["b8", "b9"])
        self.assertEqual(anchor.get("attempts"), 1, "既有键不被透传改写")
        self.assertEqual(anchor.get("reason"), "coverage_gap")


# ── 4.2/4.3/4.4：worker 与记账替身（沿 night_resume 形态） ───────────────

_ANCHOR_RUN = "code-review-900"


def _local(h, m, s=0):
    """注入用本地时刻 struct（2026-10-11 周日，午后恒窗外，沿 night_resume）。"""
    return time.struct_time((2026, 10, 11, h, m, s, 6, 284, -1))


class _TakeoverResult:
    """run_code_review 返回替身：early_exit 标记可配。"""

    def __init__(self, run_id="code-review-live", early_exit=False):
        self.run_id = run_id
        self.success = True
        self.inserted = 0
        self.updated = 0
        self.snapshot_closed = 0
        self.fixed = 0
        self.error = ""
        self.output = ""
        self.shards = 1
        self.early_exit = early_exit
        self.undispatched_batches = ["b2", "b3"] if early_exit else None


class _CaptureRunner:
    """fake agent_runner：捕获 run_code_review 实参。"""

    _running_agents = {}

    def __init__(self, results=None):
        self.calls = []
        self._results = list(results or [])

    def run_code_review(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        if self._results:
            return self._results.pop(0)
        return _TakeoverResult()

    def _unique_code_review_run_id(self):
        return f"code-review-{1900000000 + len(self.calls)}"


class _MonitorHarness:
    """AdminMonitor + 核心替身注入（沿 night_resume _CheckpointHarness）。"""

    def __init__(self, manifest, results=None):
        from core.admin_monitor import AdminMonitor

        self.repo = _make_repo()
        self.logger = _FakeLogger()
        self.runner = _CaptureRunner(results)
        self.mon = AdminMonitor(
            {
                "admin": {
                    "code_review": {"enabled": True},
                    "self_review": {"enabled": True, "run_at": "00:00"},
                    "code_review_fix": {"night_quiet_window": "off"},
                }
            },
            None,
            str(self.repo),
            self.logger,
            agent_runner=self.runner,
            code_review_executor=None,
        )
        self._manifest = list(manifest)
        self._patches = [
            mock.patch("core.code_review.compute_window",
                       return_value=(datetime(2026, 10, 11, 2, 0, 0),
                                     "self_review")),
            mock.patch("core.code_review.collect_manifest",
                       return_value=list(manifest)),
            # 注意：read_code_review_state 不 mock（连续早退记账与防重写入
            # 走真实状态文件；checkpoint 路径不在本文件覆盖面）。
            # 午后时刻注入（沿 night_resume checkpoint 形态）：夜窗顺延判定
            # 恒窗外，接管守卫链不被缺省静默窗拦截（夜窗拒绝分支单测显式
            # mock _code_review_night_window_defer_note）。
            mock.patch("core.admin_monitor.time.localtime",
                       return_value=_local(14, 0)),
        ]
        self.mocks = [p.start() for p in self._patches]

    def dispose(self):
        for p in self._patches:
            p.stop()
        shutil.rmtree(str(self.repo), ignore_errors=True)

    def write_anchor_run(self, manifest_files, covered_files):
        """写主 run 现场：manifest + 已落分片（覆盖 covered_files）。"""
        cr_dir = self.repo / ".fenix" / "code-review"
        (cr_dir / f"manifest-{_ANCHOR_RUN}.json").write_text(
            json.dumps({"run_id": _ANCHOR_RUN, "scope": "full",
                        "files": list(manifest_files)}, ensure_ascii=False),
            encoding="utf-8")
        shard = cr_dir / f"out-{_ANCHOR_RUN}-b1.jsonl"
        shard.write_text(
            "".join(
                json.dumps({"file": f, "findings": []}, ensure_ascii=False)
                + "\n"
                for f in covered_files),
            encoding="utf-8")

    def write_early_exit_anchor(self):
        write_pending_writeoff(self.repo, {
            "run_id": _ANCHOR_RUN,
            "reason": "coverage_gap",
            "gap_kind": "early_exit",
            "undispatched_batches": ["b2", "b3"],
            "attempts": 0,
            "at": "2026-12-20T12:00:00+00:00",
        })

    def dispatch_scheduled_worker(self, *, early_exit=True,
                                  takeover_on_early_exit=True):
        """以 scheduled 全仓形态直调共享 worker（executor None 同步执行）。"""
        result = _TakeoverResult(early_exit=early_exit)
        self.runner._results.append(result)
        self.mon._dispatch_code_review_checkpoint_worker(
            manifest=list(self._manifest),
            window_start=None,
            review_scope="full",
            resume_of=None,
            takeover_on_early_exit=takeover_on_early_exit,
            complete_label="code-review 周期审查完成",
            error_label="code-review 周期审查异常",
            storm_scope_note="run 收尾不受影响",
            submit_fail_label="code-review 周期审查后台投递失败，回退同步执行",
        )


class TestImmediateTakeover(unittest.TestCase):
    """4.2 即时接管：同迭代派发、守卫回退、不重复派发、不递归。"""

    HARNESS_MANIFEST = ["src/a.py", "src/b.py", "src/c.py", "src/d.py"]

    def setUp(self):
        self.h = _MonitorHarness(self.HARNESS_MANIFEST)

    def tearDown(self):
        self.h.dispose()

    def test_early_exit_triggers_same_iteration_resume_dispatch(self):
        # 主 run 早退收场 + coverage_gap 锚在册 → 同迭代派发续审（共 2 次调用）
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 2, "同迭代派发续审")
        resume = self.h.runner.calls[1]
        self.assertEqual(resume["kwargs"].get("redispatch_of"), _ANCHOR_RUN)
        self.assertEqual(resume["kwargs"].get("redispatch_reason"),
                         "writeoff_resume")
        self.assertEqual(resume["args"][0], ["src/c.py", "src/d.py"],
                         "续审只派剩余清单")
        joined = "\n".join(self.h.logger.records)
        self.assertIn("takeover=early_exit", joined)
        self.assertIn("takeover_latency_s=", joined)
        self.assertIn("reason=writeoff_resume", joined)
        self.assertFalse(self.h.mon._code_review_in_flight, "单飞标志已复位")

    def test_takeover_prewrites_plan_when_origin_plan_present(self):
        # origin 计划写定缺批 → 派发 kwargs 带预写计划路径（绝对路径）
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        _write_plan(self.h.repo, _ANCHOR_RUN, [
            {"batch": "b1", "files": ["src/a.py", "src/b.py"]},
            {"batch": "b2", "files": ["src/c.py"]},
            {"batch": "b3", "files": ["src/d.py"]},
        ])
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 2)
        resume = self.h.runner.calls[1]
        plan_path = resume["kwargs"].get("takeover_plan_path")
        self.assertTrue(plan_path, "接管派发带预写计划路径")
        self.assertTrue(Path(plan_path).is_absolute())
        resume_run_id = resume["kwargs"].get("resume_run_id")
        self.assertEqual(Path(plan_path).name, f"plan-{resume_run_id}.json")
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        self.assertEqual(
            plan, [{"batch": "b2", "files": ["src/c.py"]},
                   {"batch": "b3", "files": ["src/d.py"]}],
            "预写计划只含缺批（批号与文件一致）")

    def test_missing_origin_plan_still_dispatches(self):
        # origin 计划缺失 → 留痕「无计划可接管」，派发照常（kwargs 无路径）
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 2, "无计划不阻断派发")
        resume = self.h.runner.calls[1]
        self.assertIsNone(resume["kwargs"].get("takeover_plan_path"))
        joined = "\n".join(self.h.logger.records)
        self.assertIn("无计划可接管", joined)

    def test_night_window_rejection_falls_back_to_tick(self):
        # 夜窗顺延拒绝：不派发、锚保持在册、留痕回退巡检通道
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        with mock.patch.object(
                self.h.mon, "_code_review_night_window_defer_note",
                return_value="夜间静默窗顺延"):
            self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 1, "守卫拒绝不派发")
        joined = "\n".join(self.h.logger.records)
        self.assertIn("即时接管被拒", joined)
        self.assertIn("回退巡检通道", joined)
        anchor = read_pending_writeoff(self.h.repo)
        self.assertEqual(anchor.get("run_id"), _ANCHOR_RUN, "锚保持在册")
        self.assertFalse(self.h.mon._code_review_in_flight)

    def test_single_flight_rejection_falls_back_to_tick(self):
        # 单飞闸拒绝：直调锚消费共享入口（worker finally 已复位自身旗标，
        # 此处模拟的是与 tick / 下一轮检查点并发的在途形态）
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.mon._code_review_in_flight = True
        result = self.h.mon._consume_writeoff_anchor(
            reason_hint="early_exit", takeover_t0=time.time())
        self.assertEqual(result["reason"], "already_running")
        self.assertEqual(result.get("takeover"), "early_exit")
        self.assertEqual(len(self.h.runner.calls), 0, "守卫拒绝不派发")
        joined = "\n".join(self.h.logger.records)
        self.assertIn("即时接管被拒", joined)
        anchor = read_pending_writeoff(self.h.repo)
        self.assertEqual(anchor.get("run_id"), _ANCHOR_RUN, "锚保持在册")

    def test_attempts_exhausted_rejection_clears_anchor(self):
        # 非 coverage_gap 锚 + attempts 达上限 → 认领拒绝（清锚升级）不派发
        write_pending_writeoff(self.h.repo, {
            "run_id": _ANCHOR_RUN,
            "reason": "error_salvage",
            "attempts": 2,  # 达 CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME
            "at": "2026-12-20T12:00:00+00:00",
        })
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 1)
        joined = "\n".join(self.h.logger.records)
        self.assertIn("即时接管被拒", joined)

    def test_escalated_rejection_for_non_coverage_gap_anchor(self):
        # 429 归因拒绝（零产物升级标记在册）：error_salvage 锚被拒
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        write_pending_writeoff(self.h.repo, {
            "run_id": _ANCHOR_RUN,
            "reason": "error_salvage",
            "at": "2026-12-20T12:00:00+00:00",
        })
        self.h.mon._code_review_redispatch_escalated = True
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 1)
        joined = "\n".join(self.h.logger.records)
        self.assertIn("即时接管被拒", joined)

    def test_coverage_gap_anchor_bypasses_escalated_gate(self):
        # coverage_gap 锚豁免 429 归因拒绝（自带 attempts 收口）→ 照常接管
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.mon._code_review_redispatch_escalated = True
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 2, "coverage_gap 锚放行")

    def test_non_early_exit_result_no_takeover(self):
        # 非早退缺口（结果不带 early_exit）不触发即时接管（锚消费留给 tick）
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.dispatch_scheduled_worker(early_exit=False)
        self.assertEqual(len(self.h.runner.calls), 1, "非早退不接管")
        joined = "\n".join(self.h.logger.records)
        self.assertNotIn("takeover=early_exit", joined)

    def test_storm_anchor_not_same_iteration_takeover(self):
        # 风暴锚（gap_kind=review_429_storm）不做同迭代即时接管：刚遇风暴
        # 等一个巡检周期是自然退避，续审沿 tick 通道派发（
        # fix-review-429-storm-and-run-at-default 2.2）——锚保持在册
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        write_pending_writeoff(self.h.repo, {
            "run_id": _ANCHOR_RUN,
            "reason": "coverage_gap",
            "gap_kind": "review_429_storm",
            "undispatched_batches": ["b2", "b3"],
            "attempts": 0,
            "at": "2026-12-20T12:00:00+00:00",
        })
        self.h.dispatch_scheduled_worker(early_exit=False)
        self.assertEqual(len(self.h.runner.calls), 1, "风暴锚不即时接管")
        joined = "\n".join(self.h.logger.records)
        self.assertNotIn("takeover=early_exit", joined)
        anchor = read_pending_writeoff(self.h.repo)
        self.assertEqual(anchor.get("gap_kind"), "review_429_storm",
                         "风暴锚保持在册，留给 tick 通道消费")

    def test_no_anchor_idle_takeover(self):
        # 锚不在册（缺口未超阈值未落锚）：锚消费空转、不派发、不另写锚
        self.h.dispatch_scheduled_worker(early_exit=True)
        self.assertEqual(len(self.h.runner.calls), 1)
        anchor = read_pending_writeoff(self.h.repo)
        self.assertEqual(anchor, {}, "不另写锚")

    def test_resume_run_early_exit_no_recursion(self):
        # 接管模式续审轮（takeover_on_early_exit=False）自身早退不递归接管
        self.h.write_anchor_run(self.HARNESS_MANIFEST[:2],
                                self.HARNESS_MANIFEST[:2])
        self.h.write_early_exit_anchor()
        self.h.dispatch_scheduled_worker(
            early_exit=True, takeover_on_early_exit=False)
        self.assertEqual(
            len(self.h.runner.calls), 1,
            "续审 run 自身早退走 tick 通道与 attempts 上限，不递归接管")


class TestTakeoverPlan(unittest.TestCase):
    """4.3 计划接管：只含缺批 + 尾批；缺失/损坏返回 None；prompt 条件渲染。"""

    def setUp(self):
        self.repo = _make_repo()
        self.plan_dir = self.repo / ".fenix" / "code-review"

    def tearDown(self):
        shutil.rmtree(str(self.repo), ignore_errors=True)

    def _write_origin_products(self, covered):
        (self.plan_dir / "out-origin-1.jsonl").write_text(
            "".join(
                json.dumps({"file": f, "findings": []}, ensure_ascii=False)
                + "\n"
                for f in covered),
            encoding="utf-8")

    def test_plan_contains_missing_batches_plus_tail(self):
        _write_plan(self.repo, "origin-1", [
            {"batch": "b1", "files": ["a.py", "b.py"]},
            {"batch": "b2", "files": ["c.py", "d.py"]},
            {"batch": "b3", "files": ["e.py"]},
            {"batch": "b22", "files": ["f.py", "g.py"]},
        ])
        # b1 已有结果行（部分落盘形态）；f.py 已被链上其他 run 覆盖 → b22
        # 不进接管计划；x.py 不属于任何缺批 → 尾批 b23
        self._write_origin_products(["a.py", "f.py"])
        plan_path = write_takeover_plan(
            self.repo, "resume-1", "origin-1",
            ["b.py", "c.py", "d.py", "e.py", "x.py", "f.py"])
        self.assertIsNotNone(plan_path)
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan, [
            {"batch": "b2", "files": ["c.py", "d.py"]},
            {"batch": "b3", "files": ["e.py"]},
            {"batch": "b23", "files": ["b.py", "x.py", "f.py"]},
        ], "缺批按原批号保留（文件 ∩ 剩余）；有结果行的 b22 与无主残余都归尾批")

    def test_missing_or_corrupt_origin_plan_returns_none(self):
        self.assertIsNone(write_takeover_plan(
            self.repo, "resume-1", "no-such-run", ["a.py"]))
        (self.plan_dir / "plan-broken.json").write_text(
            "{broken json", encoding="utf-8")
        self.assertIsNone(write_takeover_plan(
            self.repo, "resume-1", "broken", ["a.py"]))
        (self.plan_dir / "plan-notlist.json").write_text(
            json.dumps({"batch": "b1"}), encoding="utf-8")
        self.assertIsNone(write_takeover_plan(
            self.repo, "resume-1", "notlist", ["a.py"]))

    def test_prompt_conditional_rendering_byte_identity(self):
        """空 takeover_plan_path 的 prompt 与「物理删除接管段的模板」渲染逐字节一致；非空渲染条款。

        （fix-review-429-storm-and-run-at-default：原实现钉死
        ``git show HEAD~4`` 的历史模板，任何后续提示词演进都会误伤本测；
        改为对当前模板按标题标记独立物理删除接管段后对比——条件渲染
        逐字节透明的回归语义不变，且不再随无关段落演进而失效。）
        """
        import core.agent_runner.prompt_builder as pb

        template = (Path(__file__).resolve().parent.parent
                    / "agents" / "code-review.md").read_text(encoding="utf-8")
        start = template.index("\n\n### 续审接管（条件式）")
        end = template.index("\n\n### ", start + 10)
        stripped_template = template[:start] + template[end:]
        self.assertNotIn("续审接管", stripped_template)
        tmp = Path(tempfile.mkdtemp(prefix="cr-takeover-prompt-"))
        try:
            pm = type("P", (), {"project_root": tmp, "config": {}})()
            detail = {
                "manifest": ["core/a.py"],
                "review_window": "（全仓）",
                "out_path": "/tmp/o.jsonl",
            }
            new_plain = pb.PromptBuilder(pm)._build_code_review_prompt(
                "code-review-1", detail)
            orig_dir = pb.AGENT_PROMPT_DIR
            (tmp / "agents").mkdir(exist_ok=True)
            (tmp / "agents" / "code-review.md").write_text(
                stripped_template, encoding="utf-8")
            pb.AGENT_PROMPT_DIR = tmp / "agents"
            try:
                old_plain = pb.PromptBuilder(pm)._build_code_review_prompt(
                    "code-review-1", detail)
            finally:
                pb.AGENT_PROMPT_DIR = orig_dir
            self.assertEqual(
                new_plain, old_plain,
                "空接管路径 prompt 必须与无接管段模板逐字节一致")
            self.assertNotIn("续审接管", new_plain)
            takeover = pb.PromptBuilder(pm)._build_code_review_prompt(
                "code-review-1",
                dict(detail, takeover_plan_path="/x/plan-r.json"))
            self.assertIn("### 续审接管（条件式）", takeover)
            self.assertIn("/x/plan-r.json", takeover)
            self.assertIn("run_in_background: false", takeover)
            self.assertIn("不允许", takeover)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestConsecutiveEarlyExitSignal(unittest.TestCase):
    """4.4 连续早退信号：连续 2 落一条 info（同日去重）；单次不落；非早退清零。"""

    def setUp(self):
        self.h = _MonitorHarness(["src/a.py", "src/b.py"])

    def tearDown(self):
        self.h.dispose()

    def _signals(self):
        return _read_signals(self.h.repo, "code_review_early_exit")

    def test_single_early_exit_no_signal(self):
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-301", early_exit=True, missing_batches=2)
        self.assertEqual(self._signals(), [], "单次早退不落信号")
        state = json.loads(
            (self.h.repo / ".fenix" / "code_review_state.json").read_text(
                encoding="utf-8"))
        self.assertTrue(state["last_scheduled_early_exit"]["early_exit"])

    def test_two_consecutive_emit_one_info_signal(self):
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-401", early_exit=True, missing_batches=15)
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-402", early_exit=True, missing_batches=14)
        signals = self._signals()
        self.assertEqual(len(signals), 1)
        sig = signals[0]
        self.assertEqual(sig.get("severity"), "info")
        self.assertIn("code-review-401", sig.get("evidence"))
        self.assertIn("code-review-402", sig.get("evidence"))
        self.assertIn("15", sig.get("evidence"))
        self.assertIn("14", sig.get("evidence"))

    def test_same_day_dedup(self):
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-501", early_exit=True, missing_batches=3)
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-502", early_exit=True, missing_batches=3)
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-503", early_exit=True, missing_batches=3)
        self.assertEqual(len(self._signals()), 1, "同日去重只落一条")

    def test_non_early_exit_resets_chain(self):
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-601", early_exit=True, missing_batches=2)
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-602", early_exit=False, missing_batches=0)
        self.h.mon._record_scheduled_early_exit_review(
            run_id="code-review-603", early_exit=True, missing_batches=2)
        self.assertEqual(self._signals(), [], "非早退 run 清零后再单次不落")
        state = json.loads(
            (self.h.repo / ".fenix" / "code_review_state.json").read_text(
                encoding="utf-8"))
        self.assertEqual(
            state["last_scheduled_early_exit"]["run_id"], "code-review-603")
        self.assertTrue(state["last_scheduled_early_exit"]["early_exit"])


if __name__ == "__main__":
    unittest.main()
