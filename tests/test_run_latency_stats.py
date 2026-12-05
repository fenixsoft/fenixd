"""run 级 API 延迟统计测试（add-planner-efficiency：run-latency-observability）。

覆盖 spec 全部 Scenario：
- 在线延迟统计与 run 末摘要日志：样本口径（tool_result→assistant）、
  摘要行格式（轮数/中位/p90/max/长尾>60s 计数与占比，含 run_id）；
- 统计不改变流式行为：纯旁路记录，事件处理时序不变（样本计算为纯函数）；
- 失败 run 附延迟证据：错误消息拼入摘要（卡死 vs 慢可判）；
- 事后分析脚本：批量扫描、按 p90 排序、损坏/空文件跳过并报告。
"""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent_runner.latency import entry_is_tool_result
from core.agent_runner.runner import (
    LATENCY_STALL_SECONDS,
    STALL_ROUND_WARN_SECONDS,
    format_latency_summary,
    latency_samples_from_events,
    latency_stats,
)


def _evt(etype: str, ts: float | None) -> dict:
    """构造 stream 事件 dict。"""
    d: dict = {"type": etype}
    if ts is not None:
        d["timestamp"] = ts
    return d


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")


def _user_tool_result_evt(ts: float, n_blocks: int = 1) -> dict:
    """真实 stream-json 形态的 tool_result 承载事件：``user`` 事件包裹
    ``message.content[]`` 里的 ``tool_result`` content block（顶层无
    ``tool_result`` 事件——实测转录 100% 走该形态）。"""
    return {
        "type": "user",
        "timestamp": _iso(ts),
        "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"tu_{i}",
             "content": f"result-{i}"} for i in range(n_blocks)
        ]},
    }


def _user_text_evt(ts: float) -> dict:
    """skill 加载消息形态：``user`` 事件仅含 ``text`` block（非 tool_result）。"""
    return {
        "type": "user",
        "timestamp": _iso(ts),
        "message": {"content": [
            {"type": "text", "text": "Base directory for this skill: ..."},
        ]},
    }


class _RecordingLogger:
    """记录型 logger：捕获 info/warning 调用（FakeLogger 静默，无法断言分级落点）。"""

    def __init__(self):
        self.records = []

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        self.records.append(("info", a, k))

    def error(self, *a, **k):
        pass

    def warning(self, *a, **k):
        self.records.append(("warning", a, k))


# ── 统一 tool_result 识别（tool-result-stream-detection）──────────────


class TestToolResultDetection:
    """Scenario: 流转录 tool_result 事件统一识别（单一真源判定）。"""

    def test_user_wrapped_tool_result_block_true(self):
        assert entry_is_tool_result(_user_tool_result_evt(100.0))

    def test_plain_text_user_event_false(self):
        assert not entry_is_tool_result(_user_text_evt(100.0))

    def test_top_level_tool_result_compat_true(self):
        assert entry_is_tool_result(_evt("tool_result", 100.0))

    def test_multi_block_user_event_true(self):
        assert entry_is_tool_result(_user_tool_result_evt(100.0, n_blocks=3))

    def test_other_event_types_false(self):
        for etype in ("assistant", "system", "result", "tool_progress",
                      "stderr", "provider_marker"):
            assert not entry_is_tool_result(_evt(etype, 100.0))

    def test_string_content_user_event_false(self):
        # message.content 为字符串（非 block 列表）不得误判
        entry = {"type": "user", "timestamp": 100.0,
                 "message": {"content": "plain string"}}
        assert not entry_is_tool_result(entry)


# ── 真实 stream-json 形态样本提取（fix-run-latency-toolresult-parser）──


class TestRealShapeExtraction:
    """Scenario: 真实 stream-json 转录产出非空样本（根治合成自我证明盲区）。"""

    def test_user_wrapped_tool_result_produces_sample(self):
        events = [
            _user_tool_result_evt(100.0),
            _evt("assistant", 104.5),
        ]
        samples = latency_samples_from_events(events)
        assert len(samples) == 1
        assert samples[0] == pytest.approx(4.5)

    def test_user_wrapped_tool_result_multi_round_trips(self):
        events = [
            _user_tool_result_evt(10.0),
            _evt("assistant", 12.0),
            _user_tool_result_evt(20.0),
            _evt("assistant", 80.0),
        ]
        assert latency_samples_from_events(events) == [2.0, 60.0]

    def test_plain_text_user_event_not_sampled(self):
        # 纯 text user 事件（skill 加载消息）不得作为待配对 tool_result
        events = [
            _user_text_evt(0.0),
            _evt("assistant", 5.0),
        ]
        assert latency_samples_from_events(events) == []

    def test_multi_block_user_event_counts_single_roundtrip(self):
        # 一个 user 事件承载 N 个 tool_result block（并行回喂）= 一次 API 往返
        events = [
            _user_tool_result_evt(10.0, n_blocks=2),
            _evt("assistant", 12.0),
        ]
        assert latency_samples_from_events(events) == [2.0]

    def test_no_top_level_tool_result_still_samples(self):
        # 真实转录全程无顶层 tool_result 事件（全部 user 包裹）也能配对出样本
        events = [
            _evt("system", 0.0),
            _user_tool_result_evt(1.0),
            _evt("assistant", 2.5),
        ]
        samples = latency_samples_from_events(events)
        assert len(samples) == 1
        assert samples[0] == pytest.approx(1.5)


# ── 样本口径（tool_result → assistant 间隔）─────────────────────────


class TestSampleExtraction:
    """Scenario: 样本口径与 timestamp 缺失容错。"""

    def test_tool_result_followed_by_assistant_is_sample(self):
        events = [
            _evt("tool_result", 100.0),
            _evt("assistant", 104.5),
        ]
        samples = latency_samples_from_events(events)
        assert samples == [4.5]

    def test_non_api_events_not_sampled(self):
        # 无 tool_result 的 assistant 不进样本
        events = [
            _evt("system", 0.0),
            _evt("assistant", 1.0),
            _evt("user", 2.0),
            _evt("result", 3.0),
        ]
        assert latency_samples_from_events(events) == []

    def test_missing_timestamp_skipped(self):
        events = [
            _evt("tool_result", None),   # 无 ts 不记录待配对
            _evt("assistant", 5.0),      # 无待配对 → 不进样本
            _evt("tool_result", 10.0),
            _evt("assistant", None),     # 无 ts → 不进样本
        ]
        assert latency_samples_from_events(events) == []

    def test_multiple_round_trips(self):
        events = [
            _evt("tool_result", 10.0),
            _evt("assistant", 12.0),   # sample 2
            _evt("tool_result", 20.0),
            _evt("assistant", 80.0),   # sample 60 (长尾==阈值不含)
            _evt("tool_result", 100.0),
            _evt("assistant", 200.0),  # sample 100 (长尾)
        ]
        assert latency_samples_from_events(events) == [2.0, 60.0, 100.0]

    def test_iso_timestamp_parsed(self):
        events = [
            {"type": "tool_result", "timestamp": _iso(100.0)},
            {"type": "assistant", "timestamp": _iso(104.5)},
        ]
        assert latency_samples_from_events(events) == [4.5]


# ── 摘统计与摘要行格式 ─────────────────────────────────────────────


class TestStatsAndSummary:
    """Scenario: 摘要日志可检索（含 run_id；口径与设计示例一致）。"""

    def test_stats_rounds_and_percentiles(self):
        # samples: [2,60,100] → median=60, p90 线性插值=92, max=100, stalls(>60)=1
        stats = latency_stats([2.0, 60.0, 100.0])
        assert stats["rounds"] == 3
        assert stats["median"] == 60.0
        assert stats["p90"] == pytest.approx(92.0)
        assert stats["max"] == 100.0
        assert stats["stalls"] == 1
        assert stats["stall_ratio"] == pytest.approx(1 / 3)

    def test_stats_empty_samples(self):
        stats = latency_stats([])
        assert stats["rounds"] == 0
        assert stats["median"] is None
        assert stats["stalls"] == 0
        assert stats["stall_ratio"] == 0.0

    def test_summary_line_design_example_shape(self):
        stats = latency_stats([3.2, 78.0, 185.0] + [10.0] * 12)  # 15 rounds
        line = format_latency_summary("planner-plan-xxx-a1", stats)
        assert "run planner-plan-xxx-a1" in line
        assert "rounds" in line
        assert "median" in line and "p90" in line and "max" in line
        assert "stalls>60s=" in line and "%" in line

    def test_summary_empty_sample_notes_rounds_zero(self):
        line = format_latency_summary("impl-x-a1", latency_stats([]))
        assert "impl-x-a1" in line
        assert "0 rounds" in line

    def test_stall_threshold_matches_spec(self):
        assert LATENCY_STALL_SECONDS == 60.0


# ── _run_agent 旁路摘要日志与失败证据 ─────────────────────────────


class TestRunClaudeIntegration:
    """Scenario: 摘要日志 / 统计不改变行为 / 失败附证据。"""

    def _make_runner(self, proot):
        import threading

        from test_agent_runner import make_runner
        runner = make_runner(proot)
        runner.config = {"agents": {"run_timeout_seconds": 3600}}
        # 轮询环取消旗标所需最小实例状态（make_runner 跳过 __init__ 未初始化）
        runner._cancel_requested = set()
        runner._cancel_requested_lock = threading.Lock()
        runner._cancel_meta = {}
        return runner

    @staticmethod
    def _fake_subprocess(events, returncode=3):
        """Popen 替身：stdout 产出 stream-json 事件行，进程随即以 rc 退出。"""
        import io
        from types import SimpleNamespace

        class _FakeProc:
            def __init__(self):
                self.stdout = io.StringIO(
                    "".join(json.dumps(e) + "\n" for e in events))
                self.stderr = io.StringIO("")
                self.returncode = returncode
                self.pid = 4242

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

            def terminate(self):
                pass

            def kill(self):
                pass

        proc = _FakeProc()
        ns = SimpleNamespace(
            Popen=lambda *a, **k: proc,
            PIPE=subprocess.PIPE,
            TimeoutExpired=subprocess.TimeoutExpired,
        )
        return ns, proc

    def test_latency_functions_pure(self):
        """统计为纯旁路：同一事件序列重复计算结果一致、不修改输入。"""
        events = [_evt("tool_result", 1.0), _evt("assistant", 3.0)]
        before = [dict(e) for e in events]
        latency_samples_from_events(events)
        assert events == before

    def test_failure_error_appends_latency_summary(self, tmp_path):
        """失败 run（rc!=0）的 RuntimeError 真实拼入「| latency:」摘要。

        驱动真实 _run_agent：fake Popen 产出一轮 tool_result→assistant
        事件（间隔 4.5s）后以 rc=3 退出，断言异常文本含延迟摘要、
        error 终态行落盘为最后一行（原用例自拼字符串自证，未触达
        runner.py 的拼接路径）。
        """
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        events = [
            {"type": "tool_result", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 104.5},
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-x-1")
        err = str(cm.value)
        assert "claude CLI failed" in err
        assert "Exit code: 3" in err
        # 失败上下文附延迟证据：摘要含 run_id 与口径字段（卡死 vs 慢可判）
        assert " | latency: " in err
        assert "run impl-x-1" in err
        assert "rounds" in err and "median" in err and "stalls>60s=" in err
        # 真实路径副作用：error 终态行落盘为文件最后一行
        run_file = proot / ".fenix" / "runs" / "impl-x-1.jsonl"
        lines = [l for l in run_file.read_text(encoding="utf-8").splitlines()
                 if l.strip()]
        assert json.loads(lines[-1])["type"] == "error"

    def test_latency_self_check_warns_on_blind_run(self, tmp_path):
        """有 assistant 轮次却配不出样本 → WARNING 含「失明」/latency_rounds=0。

        驱动真实 _run_agent：fake Popen 产出仅 assistant 事件、无任何
        tool_result 形态，rc=3 退出 → finally 延迟自检命中（rounds=0
        且 turn_count>0），发出 WARNING 日志。
        """
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec_logger = _RecordingLogger()
        runner.logger = rec_logger
        events = [
            {"type": "assistant", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 200.0},
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-blind-1")
        # WARNING 中含「失明」/「latency_rounds=0」且 turn_count=2
        # logger.warning("component", msg, {extra_dict}) → a = (component, msg, extra)
        blind_warns = [
            a[2] for (kind, a, _) in rec_logger.records
            if kind == "warning"
            and "失明" in str(a)
            and (a[2] if len(a) >= 3 else {}).get("latency_rounds") == 0
        ]
        assert len(blind_warns) >= 1, f"未检测到失明自检 WARNING；records={rec_logger.records}"
        extra = blind_warns[0]
        assert extra.get("turn_count") == 2
        assert extra.get("run_id") == "impl-blind-1"

    def test_latency_self_check_no_warn_when_vacuum_run(self, tmp_path):
        """真空跑（rounds=0 且 turn_count=0）→ 不触发失明告警。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec_logger = _RecordingLogger()
        runner.logger = rec_logger
        # 无 assistant 事件（真空跑）→ turn_count 始终为 0
        fake_ns, _proc = self._fake_subprocess([])
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-vacuum-1")
        blind_warns = [
            a[2] for (kind, a, _) in rec_logger.records
            if kind == "warning"
            and "失明" in str(a)
            and (a[2] if len(a) >= 3 else {}).get("latency_rounds") == 0
        ]
        assert len(blind_warns) == 0, f"真空跑不应触发失明告警；records={rec_logger.records}"


# ── dsh 事件流延迟配对（evo-add-dsh-events-latency-timestamps 2.2）──────


class _FakeDshClock:
    """dsh_adapter.time 替身：``time()`` 按预定刻度序列逐次推进（模拟事件
    到达时刻），``monotonic`` 委托真身（adapter 其他路径不受影响）。"""

    def __init__(self, ticks):
        import time as _time_mod

        self._ticks = list(ticks)
        self._i = 0
        self._monotonic = _time_mod.monotonic

    def time(self):
        tick = self._ticks[min(self._i, len(self._ticks) - 1)]
        self._i += 1
        return tick

    def monotonic(self):
        return self._monotonic()


class TestDshEventLatencyPairing:
    """Scenario: 投影事件带时间戳 + 延迟配对出样本。

    dsh 事件流夹具经真实 DshEventProjector 投影（到达时刻由 _FakeDshClock
    注入），投影产出事件经 latency_samples_from_events 产出与注入间隔
    一致的延迟样本（rounds>0、stalls 与 >60s 注入间隔数一致）。
    """

    def test_dsh_projected_stream_yields_latency_samples(self, tmp_path):
        import core.agent_runner.harness.dsh_adapter as dsh_mod
        from core.agent_runner.harness.dsh_adapter import DshEventProjector

        # 两轮 API 往返夹具：tool_result→assistant 注入间隔 4.5s（正常）
        # 与 75.0s（>60s 停滞）。
        lines = [
            json.dumps({"type": "session", "sessionId": "session-lat",
                        "cwd": str(tmp_path)}),
            json.dumps({"type": "text", "text": "开始"}),
            json.dumps({"type": "tool_call", "callId": "tc-1",
                        "tool": "bash", "input": {"command": "ls"}}),
            json.dumps({"type": "tool_result", "callId": "tc-1",
                        "status": "completed", "result": "ok"}),
            json.dumps({"type": "text", "text": "继续"}),
            json.dumps({"type": "tool_call", "callId": "tc-2",
                        "tool": "bash", "input": {"command": "ls"}}),
            json.dumps({"type": "tool_result", "callId": "tc-2",
                        "status": "completed", "result": "ok"}),
            json.dumps({"type": "text", "text": "完成"}),
            json.dumps({"type": "final", "text": "done",
                        "reason": {"kind": "completed"}}),
        ]
        # 逐行到达时刻：line3 tool_result@100.0 → line4 assistant@104.5
        # （样本 4.5s）；line6 tool_result@112.0 → line7 assistant@187.0
        # （样本 75.0s，停滞）。
        clock = _FakeDshClock([
            90.0, 91.0, 92.0, 100.0, 104.5, 110.0, 112.0, 187.0, 188.0])
        projector = DshEventProjector("dsh-lat", str(tmp_path))
        projected = []
        with mock.patch.object(dsh_mod, "time", clock):
            for line in lines:
                projected.extend(projector.ingest(line, json.loads(line)))
        # Scenario「投影事件带时间戳」：每条投影事件含 timestamp 字段
        assert all(
            isinstance(e.get("timestamp"), float) and e["timestamp"] > 0
            for e in projected)
        user_events = [e for e in projected if e["type"] == "user"]
        assert len(user_events) == 2
        assert user_events[0]["timestamp"] == pytest.approx(100.0)
        assert user_events[1]["timestamp"] == pytest.approx(112.0)
        # Scenario「延迟配对出样本」：>0 延迟样本，间隔与注入一致
        samples = latency_samples_from_events(projected)
        assert samples == pytest.approx([4.5, 75.0])
        stats = latency_stats(samples)
        assert stats["rounds"] == 2
        assert stats["stalls"] == 1
        assert stats["max"] == pytest.approx(75.0)


# ── 失明 WARNING 去重与文案契约（evo-add-dsh-events-latency-timestamps
#    2.3 / spec「不再逐 run 刷屏」）────────────────────────────────────


class TestLatencyBlindWarnDedup:
    """失明 WARNING 按（harness,事件形态）实例级一次性去重；文案如实归因
    时间戳缺失/无法配对（保留「失明」标记与 latency_rounds/turn_count/
    run_id extra 锚点——既有两用例 :354/:387 断言零改动即应继续通过）。"""

    def _make_runner(self, proot):
        import threading

        from test_agent_runner import make_runner
        runner = make_runner(proot)
        runner.config = {"agents": {"run_timeout_seconds": 3600}}
        # 轮询环取消旗标所需最小实例状态（make_runner 跳过 __init__ 未初始化）
        runner._cancel_requested = set()
        runner._cancel_requested_lock = threading.Lock()
        runner._cancel_meta = {}
        return runner

    _fake_subprocess = staticmethod(TestRunClaudeIntegration._fake_subprocess)

    @staticmethod
    def _blind_warns(logger):
        """提取失明 WARNING 记录（与既有两用例同一过滤口径）。"""
        return [
            a for (kind, a, _) in logger.records
            if kind == "warning"
            and "失明" in str(a)
            and (a[2] if len(a) >= 3 else {}).get("latency_rounds") == 0
        ]

    def test_same_instance_second_blind_run_silent(self, tmp_path):
        """同实例两连盲 run → 恰 1 条 WARNING（同（harness,形态）键去重），
        且首条文案契约成立（如实归因 + 三 extra 锚点保留）。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec_logger = _RecordingLogger()
        runner.logger = rec_logger
        events = [
            {"type": "assistant", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 200.0},
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-blind-d1")
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-blind-d2")
        blind_warns = self._blind_warns(rec_logger)
        assert len(blind_warns) == 1, (
            f"同（harness,形态）应恰告警一次；records={rec_logger.records}")
        _comp, msg, extra = blind_warns[0]
        # 文案契约：如实归因（缺时间戳/无法配对），删「请检查 tool_result
        # 事件识别」误归因；「失明」标记已由 _blind_warns 过滤保证。
        assert "缺时间戳" in msg or "无法配对" in msg
        assert "请检查 tool_result 事件识别" not in msg
        assert extra.get("turn_count") == 2
        assert extra.get("run_id") == "impl-blind-d1"
        # 去重键 =（harness, 事件形态）：claude 流有 ts 无 tool_result 锚点
        assert ("claude", "no_tool_result") in runner._latency_blind_warned_keys

    def test_new_instance_warns_again(self, tmp_path):
        """新 runner 实例 → 去重登记随实例丢弃、再次告警（pytest 每用例
        新建 runner 天然隔离的机制对账；MUST NOT 模块级集合）。"""
        events = [
            {"type": "assistant", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 200.0},
        ]
        import core.agent_runner.runner as rmod
        warns_total = 0
        for idx in ("i1", "i2"):
            proot = tmp_path / f"p-{idx}"
            runner = self._make_runner(proot)
            rec_logger = _RecordingLogger()
            runner.logger = rec_logger
            fake_ns, _proc = self._fake_subprocess(events)
            with mock.patch.object(rmod, "subprocess", fake_ns):
                with pytest.raises(RuntimeError):
                    runner._run_agent("prompt", proot, f"impl-blind-{idx}")
            warns_total += len(self._blind_warns(rec_logger))
        assert warns_total == 2, "新实例应各自告警一次（实例级隔离）"

    def test_missing_timestamp_shape_key(self, tmp_path):
        """assistant 事件缺 timestamp 的失明 → 形态键 missing_timestamp，
        与 no_tool_result 形态互不 primed（形态半边参与去重键）。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec_logger = _RecordingLogger()
        runner.logger = rec_logger
        events = [{"type": "assistant"}, {"type": "assistant"}]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-blind-nots")
        blind_warns = self._blind_warns(rec_logger)
        assert len(blind_warns) == 1
        assert "形态=missing_timestamp" in blind_warns[0][1]
        assert (
            "claude", "missing_timestamp"
        ) in runner._latency_blind_warned_keys


# ── 期内停滞 WARNING（evo-add-api-stall-observability 1.1/1.2）──────


class TestStallRoundWarn:
    """Scenario: 超阈值样本期内 WARNING / 阈值内静默 / 无效测量双静默 /
    纯读侧（stats 不因告警改变）。"""

    def _make_runner(self, proot):
        import threading

        from test_agent_runner import make_runner
        runner = make_runner(proot)
        runner.config = {"agents": {"run_timeout_seconds": 3600}}
        runner._cancel_requested = set()
        runner._cancel_requested_lock = threading.Lock()
        runner._cancel_meta = {}
        return runner

    _fake_subprocess = staticmethod(TestRunClaudeIntegration._fake_subprocess)

    @staticmethod
    def _stall_warns(logger):
        """提取停滞 WARNING 记录（event=api_round_stall）。"""
        return [
            (a, k) for (kind, a, k) in logger.records
            if kind == "warning" and len(a) >= 3
            and isinstance(a[2], dict)
            and a[2].get("event") == "api_round_stall"
        ]

    @staticmethod
    def _stall_infos(logger):
        """提取 info 级停滞日志记录（event=api_round_stall，分级降级）。"""
        return [
            (a, k) for (kind, a, k) in logger.records
            if kind == "info" and len(a) >= 3
            and isinstance(a[2], dict)
            and a[2].get("event") == "api_round_stall"
        ]

    def test_stall_round_warn_constant_value(self):
        """常量值 120.0；与既有常量各自独立、既有常量未被改动。"""
        from core.agent_runner import latency as latency_mod
        from core.agent_runner.runner import RUN_STALL_ROUND_SECONDS
        assert STALL_ROUND_WARN_SECONDS == 120.0
        # 单源：runner re-export 与 latency.py 模块属性同值（不另立常量）
        assert latency_mod.STALL_ROUND_WARN_SECONDS == 120.0
        # 统计口径（60.0）与判停计入线（120.0）未被本能力改动
        assert LATENCY_STALL_SECONDS == 60.0
        assert RUN_STALL_ROUND_SECONDS == 120.0

    def test_isolated_single_stall_info_graded(self, tmp_path):
        """251.1s 孤立单轮（120-300s、连续第 1 轮）：分级降级 INFO 只计数。

        evo-api-stall-signal-grading 1.2 分级语义（原「单轮 >120s 必打
        WARNING」断言随新语义更新）：不打 WARNING；事件名仍 api_round_stall、
        context 增 grade="info"；样本照常进入既有样本序列。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec = _RecordingLogger()
        runner.logger = rec
        events = [
            {"type": "tool_result", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 351.1},  # 251.1s：孤立单轮
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError):
                runner._run_agent("prompt", proot, "impl-stall-info-1")
        # 新语义：无任何停滞 WARNING（120-300s 孤立单轮降级 INFO）
        assert self._stall_warns(rec) == []
        # INFO 级落日志：事件仍 api_round_stall，context 增 grade="info"
        infos = self._stall_infos(rec)
        assert len(infos) == 1, f"应恰一条 info 级停滞日志；records={rec.records}"
        a, _k = infos[0]
        assert a[0] == "agent_runner"
        assert "run impl-stall-info-1" in a[1]
        assert "251.1" in a[1]  # 样本秒数（:.1f 格式）
        extra = a[2]
        assert extra["run_id"] == "impl-stall-info-1"
        assert extra["grade"] == "info"
        assert extra["latency_round"] == 1  # 有效样本序列中的序数（1 基）
        assert extra["latency_max"] == pytest.approx(251.1)

    def test_boundary_and_below_threshold_silent(self, tmp_path):
        """119.9s 边界内与恰 120.0s（严格 > 比较）样本全 run 静默，
        且样本照常入序列（静默不等于丢样本）。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec = _RecordingLogger()
        runner.logger = rec
        events = [
            {"type": "tool_result", "timestamp": 0.0},
            {"type": "assistant", "timestamp": 119.9},   # 边界内
            {"type": "tool_result", "timestamp": 1000.0},
            {"type": "assistant", "timestamp": 1120.0},  # 恰等于阈值
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-stall-quiet-1")
        assert self._stall_warns(rec) == []
        # 两个样本照常进 stats（error 摘要 2 rounds）
        assert "run impl-stall-quiet-1: 2 rounds" in str(cm.value)

    def test_invalid_measurement_no_sample_no_warn(self, tmp_path):
        """timestamp 缺失/负差值无效测量：既不产样本也不触发 WARNING。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec = _RecordingLogger()
        runner.logger = rec
        events = [
            {"type": "tool_result"},                    # 缺 timestamp：不记录待配对
            {"type": "assistant", "timestamp": 300.0},  # 无待配对 → 无样本
            {"type": "tool_result", "timestamp": 400.0},
            {"type": "assistant", "timestamp": 350.0},  # 负差值 → 无效测量
        ]
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-stall-invalid-1")
        assert self._stall_warns(rec) == []
        # 无有效样本（error 摘要 0 rounds）
        assert "0 rounds" in str(cm.value)

    def test_stats_unchanged_by_grading(self, tmp_path):
        """纯读侧：分级落日志不改变 stats——与纯函数对同一事件序列的计算
        逐字段一致（样本序列未被告警/分级改变）；汇总行附分级计数
        warning=0 info=2（孤立 251.1s 单轮降级 info；119.9s 轮自
        evo-add-run-stall-budget-warning 1.2 起落入 60~120s 旁路计数区间，
        仍静默无逐轮事件行但计入 info 计数）。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec = _RecordingLogger()
        runner.logger = rec
        events = [
            {"type": "tool_result", "timestamp": 0.0},
            {"type": "assistant", "timestamp": 119.9},   # ≤120s：旁路计数 info、无事件行
            {"type": "tool_result", "timestamp": 1000.0},
            {"type": "assistant", "timestamp": 1251.1},  # 251.1s：孤立单轮 → info
        ]
        expected = latency_stats(latency_samples_from_events(events))
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-stall-pure-1")
        # 无 WARNING；仅 251.1s 孤立单轮产生一条 info 级分级日志（119.9s
        # 轮保持零事件行），序数为第 2 个有效样本
        assert self._stall_warns(rec) == []
        infos = self._stall_infos(rec)
        assert len(infos) == 1
        assert infos[0][0][2]["latency_round"] == 2
        assert infos[0][0][2]["grade"] == "info"
        # run 末摘要与纯函数结果逐字段一致（拼入 error 上下文的同一文本，
        # 行尾附分级计数 warning=0 info=2）。evo-add-api-stall-request-
        # detail 1.5：run 侧 stats 在收尾块附着 latency_stall_bytes_total
        # （停滞轮 request_bytes 求和），汇总行于 stalls 段后、分级计数段
        # 前追加 stall_bytes 段——纯函数既有键不变，expected 补同一附着键
        # 即复现行内位置（逐字段一致断言意图不变）。
        expected["latency_stall_bytes_total"] = 171.0
        expected_text = format_latency_summary(
            "impl-stall-pure-1", expected, {"warning": 0, "info": 2})
        assert f" | latency: {expected_text}" in str(cm.value)


# ── 单 run 收尾盲区档（evo-add-api-stall-blindzone-closeout-signal 2.1）──


class TestBlindzoneCloseoutVisibility:
    """Scenario: 盲区形态（多轮 64~118 秒停滞、无单轮 ≥120 秒分级样本）——
    60~120s 轮计入 info 桶且零逐轮事件行；汇总行行尾恰追加 stall_wall
    占墙钟比段（位置锁定：分级计数段之后，append-only）；admin 收尾盲区
    档 warning 照发（payload 含停滞轮清单与终态时长来源标注）。"""

    def _make_runner(self, proot):
        import threading

        from test_agent_runner import make_runner
        runner = make_runner(proot)
        runner.config = {"agents": {"run_timeout_seconds": 3600}}
        runner._cancel_requested = set()
        runner._cancel_requested_lock = threading.Lock()
        runner._cancel_meta = {}
        return runner

    _fake_subprocess = staticmethod(TestRunClaudeIntegration._fake_subprocess)

    @staticmethod
    def _read_metrics_row(run_file):
        """读 run jsonl 内最近一条 run_metrics 转录行（检测数据源形态）。"""
        found = None
        for line in run_file.read_text(encoding="utf-8").splitlines():
            if '"type": "run_metrics"' not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(entry, dict) and entry.get("type") == "run_metrics":
                found = entry
        return found

    def test_blindzone_shape_info_counting_and_wall_ratio_segment(
            self, tmp_path):
        """6 轮 64~118s 停滞（无 ≥120s 轮）：零 WARNING、零逐轮事件行；
        汇总行 warning=0 info=6 且 stall_wall 段恰在分级计数段之后追加；
        run_metrics 行分级计数与逐停滞明细同落（盲区形态全留痕）。"""
        proot = tmp_path / "proj"
        runner = self._make_runner(proot)
        rec = _RecordingLogger()
        runner.logger = rec
        stall_durs = [64.5, 76.3, 88.1, 99.7, 108.4, 117.5]  # 合计 554.5s
        events = []
        t = 0.0
        for d in stall_durs:
            events.append({"type": "tool_result", "timestamp": t})
            t += d
            events.append({"type": "assistant", "timestamp": t})
            t += 1.0
        fake_ns, _proc = self._fake_subprocess(events)
        import core.agent_runner.runner as rmod
        with mock.patch.object(rmod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-blindzone-shape-1")
        # 零 WARNING（无 ≥120s 分级样本）、零逐轮停滞事件行（60~120s
        # 旁路计数区间保持静默）
        assert TestStallRoundWarn._stall_warns(rec) == []
        assert TestStallRoundWarn._stall_infos(rec) == []
        text = str(cm.value)
        assert "warning=0 info=6" in text
        assert "stall_total=554.5s" in text
        # evo-add-api-stall-blindzone-closeout-signal 1.2：stall_wall 段
        # 恰在分级计数段之后追加（位置锁定；占比为真实墙钟比值，合成快
        # 跑下分母极小、仅断言段形态不锁数值）。
        assert "warning=0 info=6, stall_wall=" in text, text
        # run_metrics 转录行：分级计数与逐停滞明细同落
        run_file = proot / ".fenix" / "runs" / "impl-blindzone-shape-1.jsonl"
        row = self._read_metrics_row(run_file)
        assert row is not None, "失败路径应落终态 run_metrics 行"
        assert row["latency_grade_counts"] == {"warning": 0, "info": 6}
        assert row["latency_stall_total_seconds"] == pytest.approx(554.5)
        details = row["stall_details"]
        assert len(details) == 6
        assert [round(_d["duration_s"], 1) for _d in details] == stall_durs
        assert all(60.0 < _d["duration_s"] <= 120.0 for _d in details)

    def test_blindzone_shape_closeout_warning_fires(self, tmp_path):
        """盲区形态 run 收尾（11-29 实证形态 480.7s/86.6%、6 轮 64~118s、
        无单轮 ≥120s）：admin 收尾盲区档 warning 照发，payload 含停滞轮
        清单与终态时长来源标注；同 run 复检去重至多一条。"""
        from core.admin_monitor import SIGNAL, AdminMonitor
        from core.admin_store import AdminStore, severity_needs_human

        class _FakeSM:
            def read_all(self):
                return {}

            def read_one(self, name):
                return None

        class _MonLogger:
            def debug(self, *a, **k):
                pass

            def info(self, *a, **k):
                pass

            def warning(self, *a, **k):
                pass

            def error(self, *a, **k):
                pass

        runs_dir = tmp_path / ".fenix" / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        stall_durs = [64.5, 72.4, 80.3, 88.2, 96.1, 79.2]  # 合计 480.7s
        stall_details = [
            {"round": i + 1, "ts": 1000.0 + i * 90.0, "duration_s": d,
             "request_bytes": None, "input_tokens": None,
             "cache_read_input_tokens": None, "usage_source": "unavailable"}
            for i, d in enumerate(stall_durs)
        ]
        rows = [
            {"type": "run_metrics", "run_id": "impl-blindzone-admin-1",
             "agent_type": "implementer", "duration_s": 555.3,
             "turns": 30, "latency_rounds": 8, "latency_stalls": 6,
             "latency_max": 117.5,  # ≤300：既有升级档不触发
             "latency_stall_total_seconds": 480.7,
             "stall_details": stall_details},
        ]
        f = runs_dir / "impl-blindzone-admin-1.jsonl"
        f.write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        mon_logger = _MonLogger()
        mon = AdminMonitor(
            {}, _FakeSM(), tmp_path, mon_logger,
            store=AdminStore(tmp_path, mon_logger), agent_runner=None)
        mon._check_api_round_stall_escalated()
        sigs = [r for r in mon.store.read_records()
                if r.get("kind") == SIGNAL
                and r.get("signal_type") == "run_stall_budget_warning"]
        assert len(sigs) == 1, (
            f"收尾盲区档应发 warning；records={mon.store.read_records()}")
        rec_sig = sigs[0]
        assert rec_sig["severity"] == "warning"
        assert not severity_needs_human(rec_sig["severity"])
        assert "impl-blindzone-admin-1" in rec_sig["description"]
        assert "481" in rec_sig["description"]  # {480.7:.0f} 渲染
        assert "86.6%" in rec_sig["description"]  # 480.7/555.3 ≈ 86.6%
        # payload 停滞轮清单（stall_details「轮次:时长」）与终态时长来源
        assert (
            "stall_rounds=1:64.5s|2:72.4s|3:80.3s|4:88.2s|5:96.1s|6:79.2s"
            in rec_sig["evidence"]), rec_sig["evidence"]
        assert "duration_source=run_metrics.duration_s" in rec_sig["evidence"]
        # 同 run 复检去重：至多一条
        mon._check_api_round_stall_escalated()
        assert len([
            r for r in mon.store.read_records()
            if r.get("kind") == SIGNAL
            and r.get("signal_type") == "run_stall_budget_warning"]) == 1


# ── 事后分析脚本（bin/analyze_run_latency.py）──────────────────────


class TestAnalyzeScript:
    """Scenario: 历史转录可追溯（批量 / 排序 / 损坏容错）。"""

    @staticmethod
    def _script() -> Path:
        return Path(__file__).resolve().parent.parent / "bin" / "analyze_run_latency.py"

    def _write_run(self, runs_dir: Path, run_id: str, events: list):
        runs_dir.mkdir(parents=True, exist_ok=True)
        p = runs_dir / f"{run_id}.jsonl"
        with p.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return p

    def test_script_batch_and_p90_sort(self, tmp_path):
        runs_dir = tmp_path / "runs"
        # 两条转录：B 长尾更重（p90 更高），应排前
        self._write_run(runs_dir, "planner-plan-a-1",
                        [_evt("tool_result", 1.0), _evt("assistant", 3.0)])
        self._write_run(runs_dir, "planner-plan-b-1",
                        [_evt("tool_result", 1.0), _evt("assistant", 80.0),
                         _evt("tool_result", 2.0), _evt("assistant", 90.0)])
        res = subprocess.run(
            [sys.executable, str(self._script()), str(runs_dir / "*.jsonl")],
            capture_output=True, text=True, timeout=60,
        )
        assert res.returncode == 0, res.stderr
        out = res.stdout
        assert "planner-plan-b-1" in out
        assert "planner-plan-a-1" in out
        # p90 排序：B（p90 高）在 A 之前
        assert out.index("planner-plan-b-1") < out.index("planner-plan-a-1")
        assert "stalls>60s=" in out

    def test_script_skips_corrupt_and_empty(self, tmp_path):
        runs_dir = tmp_path / "runs"
        good = self._write_run(runs_dir, "planner-plan-ok-1",
                               [_evt("tool_result", 1.0), _evt("assistant", 3.0)])
        # 损坏文件：一行非 JSON
        bad = runs_dir / "planner-plan-bad-1.jsonl"
        bad.write_text('{"type": "system"}\nNOT JSON\n', encoding="utf-8")
        # 空文件
        empty = runs_dir / "planner-plan-empty-1.jsonl"
        empty.touch()
        res = subprocess.run(
            [sys.executable, str(self._script()), str(runs_dir / "*.jsonl")],
            capture_output=True, text=True, timeout=60,
        )
        assert res.returncode == 0
        assert "跳过" in res.stdout  # 损坏/空被跳过并报告
        # 完好的那条输出摘要
        assert "planner-plan-ok-1" in res.stdout

    def test_script_analyzes_empty_sample_run(self, tmp_path):
        """无 timestamp 的转录（旧文件）：摘要标注 0 rounds，不报错。"""
        runs_dir = tmp_path / "runs"
        self._write_run(runs_dir, "planner-plan-note-1",
                        [_evt("tool_result", None), _evt("assistant", 5.0)])
        res = subprocess.run(
            [sys.executable, str(self._script()), str(runs_dir / "*.jsonl")],
            capture_output=True, text=True, timeout=60,
        )
        assert res.returncode == 0
        assert "0 rounds" in res.stdout