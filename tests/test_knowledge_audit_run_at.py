"""知识审计触发时点门单测（add-knowledge-audit-run-at 任务 2.1）。

覆盖：
- 配置读取：缺省 04:00、显式合法值、非法回退 + _warn_reader_once 留痕；
- 时点门：未到点跳过且不落日戳、到点后执行并落日戳、同日防重不重复、
  显式更早时点生效、audit_enabled=false 零动作；
- 仲裁清单消费段不受时点门影响（未到点照常消费）。

时点 mock 口径：knowledge_daily_check 内 ``time.strftime("%H:%M"）`` 读本地
时刻、``_today()`` 读 ``"%Y-%m-%d"``——按 fmt 参数选择性替换，只固定
``%H:%M`` 分支，日期分支放行真实时钟，保证日戳仍是真实自然日。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from core import knowledge_audit as ka
from core.config import ConfigLoader


class ListLogger:
    def __init__(self):
        self.lines: list[tuple[str, str]] = []

    def info(self, comp, msg):
        self.lines.append(("info", msg))

    def warning(self, comp, msg):
        self.lines.append(("warning", msg))

    def error(self, comp, msg):
        self.lines.append(("error", msg))


def _fake_clock(fake_clock: str):
    """按 fmt 选择性替换 time.strftime：仅固定 %H:%M，日期分支放行。"""
    real = time.strftime

    def fake(fmt, *args, **kwargs):
        if fmt == "%H:%M":
            return fake_clock
        return real(fmt, *args, **kwargs)

    return fake


def _checkpoint(root, clock: str, config=None, logger=None, lane_calls=None):
    """跑一次 300s 检查点（时点固定为 clock）。"""
    calls = lane_calls if lane_calls is not None else []

    def lane(project_root, logger=None, config=None):
        calls.append("audit")
        return {"ok": True}

    with patch(
        "core.knowledge_audit.time.strftime", side_effect=_fake_clock(clock)
    ):
        return ka.knowledge_daily_check(
            root,
            config=config if config is not None else {},
            logger=logger or ListLogger(),
            audit_lane=lane,
        )


# ── 配置读取 ─────────────────────────────────────────────────────────────


def test_config_default_run_at_is_0400():
    """缺省 04:00：无 knowledge 段与空段均取缺省。"""
    assert ConfigLoader.get_knowledge_lane_config({})["audit_run_at"] == "04:00"
    assert ConfigLoader.get_knowledge_lane_config(
        {"knowledge": {}}
    )["audit_run_at"] == "04:00"


def test_config_explicit_run_at_accepted():
    """显式合法值原样生效（含 00:00 / 23:59 边界）。"""
    for value in ("01:30", "00:00", "23:59"):
        assert ConfigLoader.get_knowledge_lane_config(
            {"knowledge": {"audit_run_at": value}}
        )["audit_run_at"] == value


def test_config_illegal_run_at_falls_back_with_warning(caplog):
    """非法值（格式非法 / 非字符串 / 尾随换行）回退缺省 04:00 并留痕。"""
    illegal_values = ["4am", "25:00", 400, "04:00\n"]
    with caplog.at_level(logging.WARNING, logger="fenixd.config"):
        for value in illegal_values:
            effective = ConfigLoader.get_knowledge_lane_config(
                {"knowledge": {"audit_run_at": value}}
            )["audit_run_at"]
            assert effective == "04:00", value
    warns = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "audit_run_at 非法" in r.message
    ]
    assert len(warns) == len(illegal_values)


# ── 时点门 ───────────────────────────────────────────────────────────────


def test_before_run_at_skips_lane_without_stamp(tmp_path):
    """00:01 未到点（缺省 04:00）：体检段跳过、不落日戳、无错误日志。"""
    logger = ListLogger()
    calls: list = []
    result = _checkpoint(tmp_path, "00:01", logger=logger, lane_calls=calls)
    assert result["triggered"] is False
    assert calls == []
    assert ka._read_state(tmp_path).get("last_audit_date") is None
    assert not any(lvl == "error" for lvl, _ in logger.lines)


def test_after_run_at_runs_lane_and_stamps(tmp_path):
    """04:02 到点：体检段执行并在成功后落当日日戳。"""
    calls: list = []
    result = _checkpoint(tmp_path, "04:02", lane_calls=calls)
    assert result["triggered"] is True
    assert calls == ["audit"]
    assert ka._read_state(tmp_path).get("last_audit_date") == ka._today()


def test_at_run_at_boundary_runs(tmp_path):
    """恰在生效时点（04:00 == 04:00，≥ 语义）即执行。"""
    calls: list = []
    _checkpoint(tmp_path, "04:00", lane_calls=calls)
    assert calls == ["audit"]


def test_same_day_later_checkpoint_dedup(tmp_path):
    """同日 04:07 第二检查点：日戳防重，不再执行。"""
    calls: list = []
    _checkpoint(tmp_path, "04:02", lane_calls=calls)
    _checkpoint(tmp_path, "04:07", lane_calls=calls)
    assert calls == ["audit"]


def test_explicit_earlier_run_at_takes_effect(tmp_path):
    """显式 01:30：01:29 跳过、01:31 执行——显式时点生效。"""
    calls: list = []
    cfg = {"knowledge": {"audit_run_at": "01:30"}}
    _checkpoint(tmp_path, "01:29", config=cfg, lane_calls=calls)
    assert calls == []
    assert ka._read_state(tmp_path).get("last_audit_date") is None
    _checkpoint(tmp_path, "01:31", config=cfg, lane_calls=calls)
    assert calls == ["audit"]
    assert ka._read_state(tmp_path).get("last_audit_date") == ka._today()


def test_disabled_zero_action(tmp_path):
    """audit_enabled=false：任意时刻零动作（既有行为不变，时点门不参与）。"""
    cfg = {"knowledge": {"audit_enabled": False}}
    calls: list = []
    result = _checkpoint(tmp_path, "04:02", config=cfg, lane_calls=calls)
    assert result == {"triggered": False, "reason": "disabled"}
    assert calls == []
    assert ka._read_state(tmp_path) == {}


# ── 仲裁清单消费段不受时点门影响 ─────────────────────────────────────────


def test_arbitration_consumed_before_run_at(tmp_path):
    """00:01 未到体检时点：escalated 条目仍被仲裁消费段照常消费（当日生效）。"""
    (tmp_path / ".fenix").mkdir()
    fingerprint = "a" * 64
    (tmp_path / ".fenix" / "knowledge_audit_findings.json").write_text(
        json.dumps(
            {
                fingerprint: {
                    "kind": "contradiction",
                    "pages": ["a.md", "b.md"],
                    "rule": "r",
                    "status": "escalated",
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".fenix" / "knowledge_audit_arbitration.json").write_text(
        json.dumps(
            [
                {
                    "fingerprint": fingerprint,
                    "decision": "no-conflict",
                    "decided_at": "2026-12-21T00:01:00",
                    "note": "人工仲裁",
                }
            ]
        ),
        encoding="utf-8",
    )
    calls: list = []
    result = _checkpoint(tmp_path, "00:01", lane_calls=calls)
    # 体检段未执行，仲裁段消费成功
    assert calls == []
    assert result["results"]["arbitration"]["triggered"] is True
    assert result["results"]["arbitration"]["consumed"] == 1
    ledger = json.loads(
        (tmp_path / ".fenix" / "knowledge_audit_findings.json").read_text(
            encoding="utf-8"
        )
    )
    assert fingerprint not in ledger
