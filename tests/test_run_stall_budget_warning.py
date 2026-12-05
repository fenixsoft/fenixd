"""tests/test_run_stall_budget_warning.py — evo-add-run-stall-budget-warning 2.1

覆盖六例（tasks 2.1）：
- 累计 >300s 触发 warning 信号（绝对值档；signal_type=run_stall_budget_warning、
  severity=warning 不进人工队列、同 run 幂等单条）；
- 占比 >50% 触发（占比档；绝对值档未越线、墙钟由首行/终态行时戳差估算）；
- 低停滞 run 不触发（双档均未命中；存量行缺键按 0 计亦不触发）；
- 60~120 秒轮计入 info 计数且不产生逐轮事件行（真实 _run_agent 驱动，
  run_metrics 行 latency_grade_counts 与汇总行一致）；
- 单轮均 ≤300s 但累计 >300s 仍触发（防既有升级档 latency_max≤300 短路吞
  场景——累计档评估点先于该短路的顺序回归）；
- success 终态且累计越线仍触发（success 豁免不外溢到累计档）。
"""

import io
import json
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import core.agent_runner.runner as runner_mod
from core.admin_monitor import (
    SIGNAL,
    AdminMonitor,
    RUN_STALL_BUDGET_TOTAL_SECONDS,
    RUN_STALL_BUDGET_WALL_RATIO,
    _read_terminal_run_metrics,
)
from core.admin_store import AdminStore, severity_needs_human
from core.agent_runner.runner import AgentRunner
from tests.helpers import make_runner


# ── 夹具工具（admin_monitor 检测面）───────────────────────────────────


class _FakeSM:
    def read_all(self):
        return {}

    def read_one(self, name):
        return None


class _FakeLogger:
    def __init__(self):
        self.infos = []
        self.warnings = []

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        self.infos.append(a)

    def warning(self, *a, **k):
        self.warnings.append(a)

    def error(self, *a, **k):
        pass


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _mk_monitor(root: Path) -> AdminMonitor:
    """真实 AdminMonitor（store 落 tmp 项目，与姊妹面测试同口径）。"""
    return AdminMonitor(
        {},
        _FakeSM(),
        root,
        _FakeLogger(),
        store=AdminStore(root, _FakeLogger()),
        agent_runner=None,
    )


def _write_budget_run(runs_dir: Path, run_id: str, *, stall_total: float,
                      wall: float, latency_max: float,
                      success: bool = False,
                      with_total_key: bool = True) -> Path:
    """写含终态 run_metrics 行 + result 终态行的 run jsonl（检测数据源形态）。

    首行 prompt 与末行 result 均带 ISO 时戳（墙钟估算数据源）；result 行
    时戳 = 首行时戳 + wall（即首行/终态行时戳差 ≈ 墙钟）。转录 run_metrics
    行无 timestamp 键（真实形态）。
    """
    runs_dir.mkdir(parents=True, exist_ok=True)
    base = 1_000_000.0
    row = {
        "type": "run_metrics",
        "run_id": run_id,
        "agent_type": "implementer",
        "turns": 40,
        "latency_rounds": 6,
        "latency_stalls": 3,
        "latency_max": latency_max,
    }
    if with_total_key:
        row["latency_stall_total_seconds"] = stall_total
    rows = [
        {"type": "prompt", "text": "demo", "timestamp": _iso(base)},
        row,
        {
            "type": "result",
            "is_error": not success,
            "subtype": "success" if success else "error",
            "timestamp": _iso(base + wall),
        },
    ]
    p = runs_dir / f"{run_id}.jsonl"
    p.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8")
    return p


def _budget_signals(store: AdminStore) -> list[dict]:
    return [r for r in store.read_records()
            if r.get("kind") == SIGNAL
            and r.get("signal_type") == "run_stall_budget_warning"]


def _escalation_signals(store: AdminStore) -> list[dict]:
    return [r for r in store.read_records()
            if r.get("kind") == SIGNAL
            and r.get("signal_type") == "api_round_stall_escalated"]


# ── 场景 1：累计 >300s 触发 warning 信号（绝对值档）────────────────────


class TestCumulativeTotalTriggers:
    """Scenario: stall_total>300s 绝对值档越线 → run_stall_budget_warning。"""

    def test_cumulative_over_300s_fires_warning(self, tmp_path):
        """累计 386.1s（绝对值档越线；墙钟 2000s 占比 19% 不越线，单档归因）。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-total-1", stall_total=386.1,
                          wall=2000.0, latency_max=120.0)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        sigs = _budget_signals(mon.store)
        assert len(sigs) == 1, f"应恰一条累计越线信号；records={mon.store.read_records()}"
        rec = sigs[0]
        assert rec["severity"] == "warning"
        # warning 不进人工队列（HUMAN_SEVERITIES 仅 critical/major）
        assert not severity_needs_human(rec["severity"])
        # 携带 run id、stall_total、墙钟占比
        assert "impl-budget-total-1" in rec["description"]
        assert "386" in rec["description"]
        assert "19" in rec["description"]  # 占比 ≈19.3%
        assert "latency_stall_total_seconds=386.1" in rec["evidence"]
        # 同 run 幂等：重复扫描仅 merge 刷 last_seen，不新增记录
        mon._check_api_round_stall_escalated()
        assert len(_budget_signals(mon.store)) == 1


# ── 场景 2：占比 >50% 触发（占比档）───────────────────────────────────


class TestWallRatioTriggers:
    """Scenario: 停滞占墙钟 >50% 且绝对值档未越线 → 占比档触发。"""

    def test_wall_ratio_over_50pct_fires(self, tmp_path):
        """stall_total=100s（<300）、墙钟 150s → 占比 66.7% > 50% 触发。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-ratio-1", stall_total=100.0,
                          wall=150.0, latency_max=100.0)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        sigs = _budget_signals(mon.store)
        assert len(sigs) == 1, f"占比档应触发；records={mon.store.read_records()}"
        rec = sigs[0]
        assert rec["severity"] == "warning"
        assert "66.7%" in rec["description"]
        assert "stall_wall_ratio=0.66" in rec["evidence"]


# ── 场景 3：低停滞 run 不触发 ──────────────────────────────────────────


class TestLowStallNoSignal:
    """Scenario: 双档均未命中（低停滞/存量行缺键）不落信号。"""

    def test_low_stall_run_no_signal(self, tmp_path):
        """stall_total=50s、墙钟 1000s（占比 5%）→ 零信号 + 判负登记。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-low-1", stall_total=50.0,
                          wall=1000.0, latency_max=100.0)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        assert _budget_signals(mon.store) == []
        assert _escalation_signals(mon.store) == []
        # 负例判后登记（重复扫描零 IO 跳过），重复巡检不产生信号
        assert "impl-budget-low-1" in mon._run_stall_budget_seen
        mon._check_api_round_stall_escalated()
        assert _budget_signals(mon.store) == []

    def test_legacy_row_without_total_key_no_signal(self, tmp_path):
        """存量行缺 latency_stall_total_seconds 键按 0 计 → 零信号。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-legacy-1", stall_total=0.0,
                          wall=300.0, latency_max=200.0, with_total_key=False)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        assert _budget_signals(mon.store) == []


# ── 场景 4：60~120 秒轮计入 info 计数且不产生逐轮事件行 ────────────────


class _RecordingLogger:
    def __init__(self):
        self.records = []

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        self.records.append(("info", a, k))

    def error(self, *a, **k):
        self.records.append(("error", a, k))

    def warning(self, *a, **k):
        self.records.append(("warning", a, k))


def _fake_subprocess(events, returncode=3):
    class _FakeProc:
        def __init__(self):
            self.stdout = io.StringIO(
                "".join(json.dumps(e) + "\n" for e in events))
            self.stderr = io.StringIO("")
            self.stdin = io.StringIO()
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


def _stall_event_records(logger, kind):
    """提取逐轮停滞事件日志记录（event=api_round_stall，按级别过滤）。"""
    return [
        (a, k) for (k2, a, k) in logger.records
        if k2 == kind and len(a) >= 3
        and isinstance(a[2], dict)
        and a[2].get("event") == "api_round_stall"
    ]


class TestInfoBandCounting:
    """Scenario: 60~120s 轮旁路计入 info 计数、无逐轮事件行（不进
    classify_round_stall，既有 streak/分级口径零改动）。"""

    def test_band_round_counts_info_without_event_line(self, tmp_path):
        """90s 单轮（60~120 区间）：info 计数 +1、零逐轮事件行、无 warning。"""
        proot = tmp_path / "proj"
        runner = make_runner(proot)
        runner.config = {"agents": {"run_timeout_seconds": 3600}}
        runner._cancel_requested = set()
        runner._cancel_requested_lock = threading.Lock()
        runner._cancel_meta = {}
        rec = _RecordingLogger()
        runner.logger = rec
        events = [
            {"type": "tool_result", "timestamp": 100.0},
            {"type": "assistant", "timestamp": 190.0},  # 90s：60~120 区间
            {"type": "tool_result", "timestamp": 191.0},
            {"type": "assistant", "timestamp": 200.0},  # 9s 快轮
        ]
        fake_ns, _proc = _fake_subprocess(events, returncode=3)
        with mock.patch.object(runner_mod, "subprocess", fake_ns):
            with pytest.raises(RuntimeError) as cm:
                runner._run_agent("prompt", proot, "impl-band-info-1",
                                  spec_name="demo", agent_type="implementer")
        # 零逐轮事件行（info 级与 warning 级均无 api_round_stall 记录）
        assert _stall_event_records(rec, "warning") == []
        assert _stall_event_records(rec, "info") == []
        # 汇总行 warning=0 info=1（60~120s 轮计入 info）
        assert "warning=0 info=1" in str(cm.value)
        # run_metrics 转录行与汇总行一致（latency_grade_counts 同源透传）
        run_file = proot / ".fenix" / "runs" / "impl-band-info-1.jsonl"
        row = _read_terminal_run_metrics(run_file)
        assert row is not None, "失败路径应落终态 run_metrics 行"
        assert row["latency_grade_counts"] == {"warning": 0, "info": 1}
        assert row["latency_stall_total_seconds"] == pytest.approx(90.0)

    def test_band_boundaries_60_and_120(self, tmp_path):
        """区间边界：恰 60.0s 不计（统计线严格 >）、恰 120.0s 计入。"""
        from core.agent_runner.latency import in_round_stall_info_band

        assert in_round_stall_info_band(60.0) is False
        assert in_round_stall_info_band(60.1) is True
        assert in_round_stall_info_band(120.0) is True
        assert in_round_stall_info_band(120.1) is False
        assert in_round_stall_info_band(59.9) is False


# ── 场景 5：单轮均 ≤300s 但累计 >300s 仍触发（防升级档短路吞场景）──────


class TestCumulativeEscapesEscalationShortCircuit:
    """Scenario: latency_max≤300 既有升级档短路不吞累计档（评估点顺序）。"""

    def test_all_rounds_under_300_but_cumulative_over(self, tmp_path):
        """latency_max=200（≤300 → 既有升级档短路 mark seen+continue）、
        累计 360s → 累计档仍触发；且既有升级档零信号（语义不变）。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-short-1", stall_total=360.0,
                          wall=600.0, latency_max=200.0)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        sigs = _budget_signals(mon.store)
        assert len(sigs) == 1, (
            f"累计档应在升级档短路之前独立判读触发；"
            f"records={mon.store.read_records()}")
        assert sigs[0]["severity"] == "warning"
        # 既有升级档行为不变：latency_max≤300 短路 → 零升级信号
        assert _escalation_signals(mon.store) == []


# ── 场景 6：success 终态且累计越线仍触发（success 豁免不外溢）──────────


class TestSuccessTerminalNotExempt:
    """Scenario: success 豁免只属既有单轮 >300s 升级档，不外溢到累计档。"""

    def test_success_terminal_with_budget_breach_still_fires(self, tmp_path):
        """latency_max=400（>300）+ success 终态豁免 → 零升级信号；累计
        360s → 累计档仍触发（豁免不外溢）。"""
        runs_dir = tmp_path / ".fenix" / "runs"
        _write_budget_run(runs_dir, "impl-budget-success-1", stall_total=360.0,
                          wall=600.0, latency_max=400.0, success=True)
        mon = _mk_monitor(tmp_path)
        mon._check_api_round_stall_escalated()
        # 既有升级档：success 终态豁免保留（零升级信号，语义不变）
        assert _escalation_signals(mon.store) == []
        # 累计档：success 不豁免，照落 warning
        sigs = _budget_signals(mon.store)
        assert len(sigs) == 1, (
            f"success 终态不应豁免累计档；records={mon.store.read_records()}")
        assert sigs[0]["severity"] == "warning"
        assert "impl-budget-success-1" in sigs[0]["description"]


# ── 常量与阈值语义 ──────────────────────────────────────────────────────


class TestThresholdConstants:
    """Scenario: 阈值常量取值与占位（design 阈值依据）锁定。"""

    def test_thresholds(self):
        assert RUN_STALL_BUDGET_TOTAL_SECONDS == 300.0
        assert RUN_STALL_BUDGET_WALL_RATIO == 0.5
