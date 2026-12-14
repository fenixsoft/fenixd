"""tests/test_iv_run_record.py — 集成验证轮次会话以「标准 run 记录」呈现 agent 过程。

用户指令（2026-12-14）：「显示思考过程……实际上 fenix dashboard 是有专门的显示
控件的……时间轴 agent 节点中的『查看运行记录』功能，他就是用来显示 agent 运行
过程的」。此前车道把会话输出摘要成一份自造的纯文本活动流（round-<n>.agent.jsonl
+ 自造文本框），运行记录控件读不了它。

现在轮次会话落一份**与普通 run 同形**的事件流（CLI 原样输出的 canon 事件逐行），
并以保留前缀的 run_id 暴露给运行记录的读路径：

- run_id 形如 ``iv-<spec>-<round>``（白名单 ``^[A-Za-z0-9._-]+$`` 内）；
- 文件落 ``.fenix/iv/<spec>/round-<n>.run.jsonl``——**不在** ``.fenix/runs/`` 顶层：
  liveness 启动补写 / 归档清理 / run 列表都靠列目录发现 run，轮次会话不该被
  当成一条在飞 run（会被补写 interrupted、计入活跃 Agent 数）；
- dashboard 的 run 读路径（REST 尾读、增量读、watcher 扫描与推送）按前缀把
  ``iv-`` run_id 解析到该文件——运行记录控件（ClaudeOutputPane）与其 SSE 增量
  订阅零改动即可复用。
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
from core import iv_agent_stream as stream
from core.dashboard import data as dash_data
from core.dashboard import watcher as dash_watcher


def _event(kind, **fields):
    base = {"type": kind, "uuid": f"u-{kind}-{fields.get('n', 0)}", "session_id": "s-1",
            "timestamp": "2026-12-14T06:00:00.000Z"}
    base.update(fields)
    base.pop("n", None)
    return base


def _canon_events():
    return [
        _event("system", subtype="init", n=1),
        {"type": "assistant", "uuid": "a-1", "session_id": "s-1", "timestamp": "t",
         "message": {"content": [
             {"type": "thinking", "thinking": "先探测工位", "signature": "sig"},
             {"type": "text", "text": "skill 已加载"},
             {"type": "tool_use", "id": "tu-1", "name": "Bash", "input": {"command": "hostname"}}]}},
        {"type": "user", "uuid": "r-1", "session_id": "s-1", "timestamp": "t",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "tu-1", "content": "WIN-X"}]}},
        {"type": "result", "uuid": "z-1", "subtype": "success", "is_error": False,
         "result": "双场景通过", "num_turns": 3},
    ]


# ── run_id 约定与文件定位 ──────────────────────────────────────────────


class TestRunIdConvention:
    def test_round_run_id_is_whitelisted_and_derivable(self):
        assert iv.round_run_id("evo-code-fix-wave-precommit-gate", 43) == "iv-evo-code-fix-wave-precommit-gate-43"
        spec, rnd = stream.parse_round_run_id("iv-evo-code-fix-wave-precommit-gate-43")
        assert (spec, rnd) == ("evo-code-fix-wave-precommit-gate", 43)
        # 不在白名单字符集内的 spec 名不得产生可解析的 run_id（宁可读不到，不可越界）
        for bad in ("iv-../etc-1", "impl-foo-1797000000", "iv-spec-x", "iv-", "iv-spec-01x"):
            with pytest.raises(ValueError):
                stream.parse_round_run_id(bad)
        # spec 名以 -<数字> 结尾时尾部数字恒按轮次号解析（约定限制，如实钉住）
        assert stream.parse_round_run_id("iv-a-2-3") == ("a-2", 3)

    def test_record_lives_beside_round_ledger_not_in_runs_dir(self, tmp_path):
        path = iv.round_run_path(tmp_path, "demo-spec", 7)
        assert path == tmp_path / ".fenix" / "iv" / "demo-spec" / "round-7.run.jsonl"
        assert tmp_path / ".fenix" / "runs" not in path.parents

    def test_resolve_run_file_routes_iv_prefix_outside_runs_dir(self, tmp_path):
        path = iv.round_run_path(tmp_path, "demo-spec", 7)
        path.parent.mkdir(parents=True)
        path.write_text('{"type": "result", "result": "done"}\n', encoding="utf-8")
        assert dash_data._resolve_run_file(tmp_path, "iv-demo-spec-7") == path
        # 普通 run 的定位逐字节不变（文件不存在时既有行为即回 archive 路径）
        assert dash_data._resolve_run_file(tmp_path, "impl-foo-1") == (
            tmp_path / ".fenix" / "runs" / "archive" / "impl-foo-1.jsonl")
        assert dash_data._resolve_run_file(tmp_path, "iv-demo-spec-8") == (
            path.parent / "round-8.run.jsonl")
        # 形态非法的 iv- run_id 落哨兵路径，不拼出任何可命中的轮次文件
        assert dash_data._resolve_run_file(tmp_path, "iv-").name == ".invalid-run-id"
        assert dash_data._resolve_run_file(tmp_path, "iv-a-b").name == ".invalid-run-id"


# ── 读路径：REST 尾读 / 增量读 / 状态判定 ──────────────────────────────


class TestReadPaths:
    def _seed(self, tmp_path, events=None, terminal=True):
        events = list(events if events is not None else _canon_events())
        if not terminal:
            events = events[:-1]
        path = iv.round_run_path(tmp_path, "demo-spec", 7)
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
        return path

    def test_get_run_events_reads_round_record_with_tail_and_status(self, tmp_path):
        self._seed(tmp_path)
        got = dash_data.get_run_events(tmp_path, "iv-demo-spec-7", tail=300)
        assert got["exists"] is True and got["status"] == "done"
        assert got["total_events"] == 4
        assert [e["type"] for e in got["events"]] == ["system", "assistant", "user", "result"]
        # 控件需要的原始字段原样在（thinking / tool_use / tool_result 不被摘要化）
        blocks = got["events"][1]["message"]["content"]
        assert [b["type"] for b in blocks] == ["thinking", "text", "tool_use"]
        assert blocks[2]["input"] == {"command": "hostname"}
        assert got["events"][2]["message"]["content"][0]["content"] == "WIN-X"

    def test_get_run_events_tail_window_and_missing(self, tmp_path):
        self._seed(tmp_path)
        got = dash_data.get_run_events(tmp_path, "iv-demo-spec-7", tail=2)
        assert [e["type"] for e in got["events"]] == ["user", "result"]
        assert got["total_events"] == 4
        missing = dash_data.get_run_events(tmp_path, "iv-demo-spec-9", tail=5)
        assert missing["exists"] is False and missing["status"] == "missing"

    def test_running_round_record_is_not_terminal(self, tmp_path):
        self._seed(tmp_path, terminal=False)
        got = dash_data.get_run_events(tmp_path, "iv-demo-spec-7", tail=10)
        assert got["status"] == "running" and got["total_events"] == 3

    def test_read_run_events_between_incremental(self, tmp_path):
        path = self._seed(tmp_path)
        first = dash_data.read_run_events_between(tmp_path, "iv-demo-spec-7", 0)
        assert first is not None
        events, end = first
        assert [e["type"] for e in events] == ["system", "assistant", "user", "result"]
        assert end == path.stat().st_size
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "x", "uuid": "late"}) + "\n")
        events2, end2 = dash_data.read_run_events_between(tmp_path, "iv-demo-spec-7", end)
        assert [e["uuid"] for e in events2] == ["late"] and end2 == path.stat().st_size

    def test_get_run_prompt_reads_prompt_event(self, tmp_path):
        path = self._seed(tmp_path)
        lines = path.read_text(encoding="utf-8").splitlines()
        lines.insert(1, json.dumps({"type": "prompt", "text": "你是集成验证执行 agent…",
                                    "timestamp": "2026-12-14T06:00:00Z"}, ensure_ascii=False))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        got = dash_data.get_run_prompt(tmp_path, "iv-demo-spec-7")
        assert got["prompt"] == "你是集成验证执行 agent…"
        assert got["recorded_at"] == "2026-12-14T06:00:00Z"


# ── watcher：轮次记录的发现与增量推送 ──────────────────────────────────


class TestWatcher:
    """轮次会话记录的发现与增量推送：走真实的 FileWatcher（非 __new__ 绕构造）。"""

    def _watcher(self, tmp_path):
        class Hub:
            def __init__(self): self.sent = []; self.watched = set()
            def broadcast(self, msg): self.sent.append(msg)
            def is_watched(self, run_id): return run_id in self.watched
            def watch(self, cid, run_id): self.watched.add(run_id); return True
            def unwatch(self, cid, run_id): self.watched.discard(run_id)

        hub = Hub()
        w = dash_watcher.FileWatcher(
            lambda: [{"name": "proj-a", "path": str(tmp_path), "exists": True}], hub)
        return w, hub

    def _seed(self, tmp_path, body):
        path = iv.round_run_path(tmp_path, "demo-spec", 7)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_scan_finds_round_record_and_pushes_incremental_events(self, tmp_path):
        w, hub = self._watcher(tmp_path)
        path = self._seed(tmp_path, json.dumps(_event("system", subtype="init")) + "\n")
        # 首轮：建立基线（既有语义——首次见到不推送，弹窗初载走 REST）
        assert w._scan_iv_runs(tmp_path) == {"iv-demo-spec-7"}
        w._handle_run_change("proj-a", tmp_path, "iv-demo-spec-7")
        assert hub.sent == []
        assert w._run_base[(tmp_path.as_posix(), "iv-demo-spec-7")]["status"] == "running"

        hub.watched.add("iv-demo-spec-7")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_event("assistant", message={"content": []})) + "\n")
        assert w._scan_iv_runs(tmp_path) == {"iv-demo-spec-7"}
        w._handle_run_change("proj-a", tmp_path, "iv-demo-spec-7")
        pushed = [m for m in hub.sent if m["type"] == "run_events" and m.get("events")]
        assert pushed and [e["type"] for e in pushed[-1]["events"]] == ["assistant"]
        assert pushed[-1]["run_id"] == "iv-demo-spec-7" and pushed[-1]["status"] == "running"

        # 终态行：推增量 + 状态转换 run_meta
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "result", "result": "ok", "is_error": False}) + "\n")
        hub.sent.clear()
        assert w._scan_iv_runs(tmp_path) == {"iv-demo-spec-7"}
        w._handle_run_change("proj-a", tmp_path, "iv-demo-spec-7")
        kinds = [(m["type"], m.get("status")) for m in hub.sent]
        assert ("run_events", "done") in kinds and ("run_meta", "done") in kinds

    def test_unchanged_and_removed_records(self, tmp_path):
        """与普通 run 同一分工：_scan_* 只比对、_handle_run_change 落基线。"""
        w, hub = self._watcher(tmp_path)
        path = self._seed(tmp_path, json.dumps({"type": "result", "result": "ok"}) + "\n")
        assert w._scan_iv_runs(tmp_path) == {"iv-demo-spec-7"}
        w._handle_run_change("proj-a", tmp_path, "iv-demo-spec-7")  # 首见：建基线不推送
        assert w._run_base[(tmp_path.as_posix(), "iv-demo-spec-7")]["status"] == "done"
        assert hub.sent == []
        assert w._scan_iv_runs(tmp_path) == set()  # size 未变
        path.unlink()
        assert w._scan_iv_runs(tmp_path) == set()
        assert (tmp_path.as_posix(), "iv-demo-spec-7") not in w._run_base  # 基线清退

    def test_normal_runs_are_untouched_by_round_scan(self, tmp_path):
        """普通 run 仍只由 _scan_runs 发现；轮次扫描不碰 runs 目录。"""
        w, _ = self._watcher(tmp_path)
        runs = tmp_path / ".fenix" / "runs"
        runs.mkdir(parents=True)
        (runs / "impl-foo-1.jsonl").write_text('{"type": "result"}\n', encoding="utf-8")
        assert w._scan_iv_runs(tmp_path) == set()
        assert w._scan_runs(tmp_path) == {"impl-foo-1"}


# ── 写入端：原始事件落盘 + 终态行 + 不污染 runs 目录 ────────────────────


_CHILD = r"""
import json, sys
def emit(o):
    sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
prompt = sys.stdin.readline()
emit({"type": "assistant", "uuid": "a1", "session_id": "s", "timestamp": "t",
      "message": {"content": [{"type": "thinking", "thinking": "think"},
                              {"type": "text", "text": "got len=%d" % len(prompt)}]}})
sys.stderr.write("noise\n"); sys.stderr.flush()
emit({"type": "result", "uuid": "z1", "subtype": "success", "is_error": False, "result": "done"})
"""


class TestLaneWritesRunRecord:
    def test_spawn_writes_raw_canon_events_and_terminal_line(self, tmp_path, monkeypatch):
        """车道接线：stream-json + 落盘替身；文件内容是 CLI 原样事件 + 首行 prompt。"""
        from core.agent_runner.harness import one_shot

        captured = {}

        def fake(adapter, request, *, timeout=None, on_spawn=None, **kw):
            captured.update(output_format=request.output_format, popen=kw.get("popen"),
                            prompt=request.prompt)
            return one_shot.OneShotResult(returncode=0, stdout="", stderr="", timed_out=False)

        monkeypatch.setattr(one_shot, "run_one_shot", fake)
        lane = iv.IntegrationVerifyLane(tmp_path)
        iv.append_progress_lines(tmp_path, "demo-spec", 7,
                                 [{"scenario": 1, "status": "pass", "note": "ok", "ts": "t"}])
        assert lane._spawn_agent("你是集成验证执行 agent", "demo-spec", 7) == "ok"
        assert captured["output_format"] == "stream-json"
        path = iv.round_run_path(tmp_path, "demo-spec", 7)
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
        assert [r["type"] for r in rows] == ["prompt"]
        assert rows[0]["text"] == "你是集成验证执行 agent" and rows[0]["timestamp"]

        # 替身把 CLI 原样事件逐行追加（不经摘要化）：直接拿它跑一段真实输出
        child = captured["popen"](
            [sys.executable, "-u", "-c", _CHILD.replace("sys.stdin.readline()", "'提示词'")],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=str(tmp_path))
        out, err = child.communicate(timeout=20)
        assert child.returncode == 0 and "noise" in err
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
        assert [r["type"] for r in rows] == ["prompt", "assistant", "result"]
        assert rows[1]["uuid"] == "a1"
        assert rows[1]["message"]["content"][0] == {"type": "thinking", "thinking": "think"}
        assert rows[1]["message"]["content"][1]["text"] == "got len=3"
        got = dash_data.get_run_events(tmp_path, "iv-demo-spec-7", tail=50)
        assert got["exists"] and got["status"] == "done" and got["total_events"] == 3
        assert [e["type"] for e in got["events"]] == ["prompt", "assistant", "result"]
        # runs 目录没有被创建/污染
        assert not (tmp_path / ".fenix" / "runs").exists()

    def test_failures_append_terminal_line_so_pane_stops_waiting(self, tmp_path, monkeypatch):
        from core.agent_runner.harness import one_shot
        from core.agent_runner.harness.one_shot import OneShotResult

        lane = iv.IntegrationVerifyLane(tmp_path)
        for rnd, (result, exc) in {
            1: (None, OSError("cli missing")),
            2: (None, one_shot.OneShotCommunicateError(OSError("pipe"))),
            3: (OneShotResult(returncode=None, stdout="", stderr="", timed_out=True), None),
            4: (OneShotResult(returncode=3, stdout="", stderr="", timed_out=False), None),
        }.items():
            def fake(adapter, request, *, timeout=None, on_spawn=None, _r=result, _e=exc, **kw):
                if _e is not None:
                    raise _e
                return _r
            monkeypatch.setattr(one_shot, "run_one_shot", fake)
            assert lane._spawn_agent("p", "demo-spec", rnd) == (
                "timeout" if result is not None and result.timed_out else "error")
            got = dash_data.get_run_events(tmp_path, "iv-demo-spec-%d" % rnd, tail=50)
            assert got["exists"] and got["status"] in ("error", "interrupted"), (rnd, got["status"])
            # 末行终态后不再追加（封笔）
            last = dash_data.read_run_lines(dash_data._resolve_run_file(
                tmp_path, "iv-demo-spec-%d" % rnd), max_lines=1)
            assert last and last[-1]["type"] in ("error", "interrupted")

    def test_telemetry_noise_is_filtered_by_the_adapter(self, tmp_path):
        """CLI 的 system/thinking_tokens 遥测不落盘——与普通 run 同一过滤口径
        （adapter.normalize_event），不在替身里另抄规则。

        真机实证（round 45）：2001 条事件里 1977 条是遥测，运行记录控件默认只拉
        末尾 300 条，尾窗被遥测占满、真正的叙述与思考块被挤出窗口——显示「有事件、
        没有消息」。
        """
        from core.agent_runner.harness import ClaudeAdapter

        path = iv.round_run_path(tmp_path, "demo-spec", 1)
        w = stream.RunRecordWriter(path, prompt="p")
        sink = stream._make_line_sink(w, ClaudeAdapter())  # 车道接线用的同一工厂
        for i in range(5):
            sink(json.dumps({"type": "system", "subtype": "thinking_tokens", "n": i}) + "\n")
        sink(json.dumps({"type": "system", "subtype": "init", "session_id": "s"}) + "\n")
        sink(json.dumps({"type": "assistant", "uuid": "a", "session_id": "s", "timestamp": "t",
                         "message": {"content": [{"type": "thinking", "thinking": "real"}]}}) + "\n")
        sink("not json\n")  # 非 JSON 行仍按 stderr 事件落盘（过滤只针对已解析事件）
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
        assert [r["type"] + ("/" + r["subtype"] if r.get("subtype") else "") for r in rows] == [
            "prompt", "system/init", "assistant", "stderr"]

    def test_without_adapter_events_pass_through_unchanged(self, tmp_path):
        """不给适配器 = 原样落盘（调用方自带过滤或只想留全量转录）。"""
        path = iv.round_run_path(tmp_path, "demo-spec", 1)
        w = stream.RunRecordWriter(path)
        assert w.ingest_line(json.dumps({"type": "system", "subtype": "thinking_tokens"}) + "\n") == 1
        assert w.ingest_line("   \n") == 0
        assert [json.loads(l)["subtype"] for l in path.read_text(encoding="utf-8").splitlines()] == ["thinking_tokens"]

    def test_lane_uses_adapter_filtered_sink(self, tmp_path, monkeypatch):
        """车道把适配器交给替身工厂：经该工厂落盘时遥测被滤掉（不起子进程）。"""
        from core.agent_runner.harness import ClaudeAdapter, one_shot

        captured = {}

        def fake(adapter, request, *, timeout=None, on_spawn=None, popen=None, **kw):
            captured.update(adapter=adapter, popen=popen)
            from core.agent_runner.harness.one_shot import OneShotResult
            return OneShotResult(returncode=0, stdout="", stderr="", timed_out=False)

        monkeypatch.setattr(one_shot, "run_one_shot", fake)
        lane = iv.IntegrationVerifyLane(tmp_path)
        iv.append_progress_lines(tmp_path, "demo-spec", 1, [{"scenario": 1, "status": "pass", "note": "ok", "ts": "t"}])
        assert lane._spawn_agent("p", "demo-spec", 1) == "ok"
        assert isinstance(captured["adapter"], ClaudeAdapter)
        assert callable(captured["popen"])
        # 工厂产出的替身，其落盘口径即车道的：遥测不落、正文落
        record = stream.RunRecordWriter(iv.round_run_path(tmp_path, "demo-spec", 2), prompt="p")
        tee = stream.tee_popen_factory(record, captured["adapter"])
        assert hasattr(tee, "__call__")
        sink = stream._make_line_sink(record, captured["adapter"])
        sink(json.dumps({"type": "system", "subtype": "thinking_tokens"}) + "\n")
        sink(json.dumps({"type": "assistant", "uuid": "x", "session_id": "s", "timestamp": "t",
                         "message": {"content": [{"type": "text", "text": "kept"}]}}) + "\n")
        rows = [json.loads(l) for l in iv.round_run_path(tmp_path, "demo-spec", 2).read_text(encoding="utf-8").splitlines()]
        assert [r["type"] for r in rows] == ["prompt", "assistant"]

    def test_no_summary_activity_file_is_written_anymore(self, tmp_path, monkeypatch):
        """自造的纯文本活动流退役：只落标准 run 记录。"""
        from core.agent_runner.harness import one_shot
        monkeypatch.setattr(one_shot, "run_one_shot", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
        lane = iv.IntegrationVerifyLane(tmp_path)
        lane._spawn_agent("p", "demo-spec", 1)
        assert not stream.agent_activity_path(tmp_path, "demo-spec", 1).exists()


# ── 时间轴节点 / 轮次视图下发 run_id ────────────────────────────────────


class TestTimelineCarriesRunId:
    """时间轴的轮次节点下发 run_id：前端据此直接复用「查看运行记录」控件。"""

    def test_iv_events_node_carries_run_id_and_harness(self, tmp_path):
        from core.dashboard.data.timeline import _iv_events_for_spec

        iv.create_round(tmp_path, "demo-spec", iv.TRIGGER_DONE_APPEND, False, [], "缺省冒烟")
        nodes = _iv_events_for_spec(tmp_path, "demo-spec")
        assert len(nodes) == 1
        assert nodes[0]["run_id"] == "iv-demo-spec-1"
        assert nodes[0]["harness"] == "claude"
        assert nodes[0]["kind"] == "integration-verify"

    def test_merged_round_view_exposes_run_id(self, tmp_path):
        iv.create_round(tmp_path, "demo-spec", iv.TRIGGER_DONE_APPEND, False, [], "缺省冒烟")
        view = iv.merged_round_view(tmp_path, "demo-spec", 1)
        assert view["run_id"] == "iv-demo-spec-1"
        assert view["run_harness"] == "claude"
