"""tests/test_iv_agent_stream.py — 集成验证 agent 过程采集（core/iv_agent_stream.py）。

背景（2026-12-14 用户指令「Agent 思考的过程能否也显示出来（纯文本即可）……与
vnc 窗口并排放置」）：轮次 agent 的叙述此前没有被采集——一次性会话以
``communicate()`` 整体缓冲输出，车道又把输出格式设成了纯文本。现在改走 harness
事件流（claude CLI stream-json，与运行记录同一 canon 形状）：叙述、思考块、
工具调用与结果摘要逐行落盘，实时可读，**不增加 agent 的任何工具调用**。

覆盖：
- summarize_event：canon 事件 → 纯文本活动项（截断上限、工具调用摘要）
- AgentActivityWriter / read_agent_activity：落盘、增量读取、坏行容错
- tee_popen_factory：Popen 替身边读边产出；与 run_one_shot 的超时/清场语义兼容
- 车道接线：_spawn_agent 以 stream-json + 替身启动会话
"""

import json
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import integration_verify as iv
from core import iv_agent_stream as stream


# ── 事件摘要 ──────────────────────────────────────────────────────────


def _assistant(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks)}}


def test_summarize_assistant_text_thinking_and_tool_use():
    items = stream.summarize_event(_assistant(
        {"type": "thinking", "thinking": "先探测工位"},
        {"type": "text", "text": "skill 已加载。先执行双面探测："},
        {"type": "tool_use", "name": "Bash", "input": {"command": "cd /root/fenixd-playgroup && python3 -m playgroup describe --json"}},
        {"type": "tool_use", "name": "Write", "input": {"file_path": "/tmp/x/step.ps1", "content": "ignored"}},
        {"type": "tool_use", "name": "Skill", "input": {"skill": "fenix-playgroup"}},
    ))
    assert [(k, t) for k, t in items] == [
        ("thinking", "先探测工位"),
        ("text", "skill 已加载。先执行双面探测："),
        ("tool", "Bash: cd /root/fenixd-playgroup && python3 -m playgroup describe --json"),
        ("tool", "Write: /tmp/x/step.ps1"),
        ("tool", "Skill: fenix-playgroup"),
    ]


def test_summarize_tool_result_and_final_result():
    items = stream.summarize_event({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "已投递: C:/iv/repo.tar (35112960 B, sha256 已校验)\n第二行"},
        {"type": "tool_result", "tool_use_id": "t2", "is_error": True,
         "content": [{"type": "text", "text": "boom: cannot extract"}]},
    ]}})
    assert items[0] == ("result", "已投递: C:/iv/repo.tar (35112960 B, sha256 已校验) 第二行")
    assert items[1] == ("error", "boom: cannot extract")
    final = stream.summarize_event({"type": "result", "subtype": "success", "result": "round-28 双场景全 pass", "num_turns": 30})
    assert final == [("final", "round-28 双场景全 pass")]


def test_summarize_skips_system_events_and_caps_long_text():
    assert stream.summarize_event({"type": "system", "subtype": "init", "session_id": "s"}) == []
    long = "x" * 5000
    (kind, text), = stream.summarize_event(_assistant({"type": "text", "text": long}))
    assert kind == "text" and len(text) < 5000 and text.endswith("…")
    # 未知工具入参给短 JSON 摘要，不原样倾倒
    (kind, text), = stream.summarize_event(_assistant({"type": "tool_use", "name": "Mystery", "input": {"a": 1, "b": "x" * 500}}))
    assert kind == "tool" and text.startswith("Mystery: ") and len(text) <= 300


# ── 活动文件：落盘与增量读取 ──────────────────────────────────────────


def test_writer_ingests_lines_and_reader_returns_incrementally(tmp_path):
    path = stream.agent_activity_path(tmp_path, "demo-spec", 3)
    assert path == tmp_path / ".fenix" / "iv" / "demo-spec" / "round-3.agent.jsonl"
    writer = stream.AgentActivityWriter(path)
    writer.ingest_line(json.dumps(_assistant({"type": "text", "text": "第一步"})) + "\n")
    writer.ingest_line("not json at all\n")
    writer.ingest_line(json.dumps({"type": "garbage"}) + "\n")  # 无可读内容：不落行
    first = stream.read_agent_activity(tmp_path, "demo-spec", 3)
    assert [line["text"] for line in first["lines"]] == ["第一步", "not json at all"]
    assert [line["seq"] for line in first["lines"]] == [1, 2]
    assert [line["kind"] for line in first["lines"]] == ["text", "raw"]
    assert first["last_seq"] == 2 and first["total"] == 2
    assert all(line["ts"].endswith("+00:00") for line in first["lines"])

    writer.ingest_line(json.dumps(_assistant({"type": "text", "text": "第二步"})) + "\n")
    inc = stream.read_agent_activity(tmp_path, "demo-spec", 3, after=first["last_seq"])
    assert [line["seq"] for line in inc["lines"]] == [3]
    assert inc["last_seq"] == 3 and inc["total"] == 3
    # limit 截断：只取最早 limit 条，last_seq 仍推进到已返回的最后一条
    cut = stream.read_agent_activity(tmp_path, "demo-spec", 3, limit=2)
    assert [line["seq"] for line in cut["lines"]] == [1, 2] and cut["last_seq"] == 2
    assert stream.read_agent_activity(tmp_path, "demo-spec", 4)["lines"] == []


def test_reader_tolerates_corrupt_line(tmp_path):
    path = stream.agent_activity_path(tmp_path, "demo-spec", 1)
    path.parent.mkdir(parents=True)
    path.write_text('{"seq": 1, "ts": "t", "kind": "text", "text": "ok"}\n{broken\n', encoding="utf-8")
    got = stream.read_agent_activity(tmp_path, "demo-spec", 1)
    assert [line["text"] for line in got["lines"]] == ["ok"]


# ── 进程替身：边读边产出，且与 run_one_shot 兼容 ──────────────────────


_CHILD = textwrap.dedent("""
    import json, sys, time
    def emit(obj):
        sys.stdout.write(json.dumps(obj) + "\\n"); sys.stdout.flush()
    prompt = sys.stdin.readline()
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "got prompt len=%d" % len(prompt)}]}})
    sys.stderr.write("cli noise\\n"); sys.stderr.flush()
    time.sleep(1.2)
    emit({"type": "result", "subtype": "success", "result": "done"})
""")


def _run_child(tmp_path, *, timeout=None, hold=None):
    path = stream.agent_activity_path(tmp_path, "demo-spec", 1)
    writer = stream.AgentActivityWriter(path)
    script = _CHILD if hold is None else _CHILD.replace("time.sleep(1.2)", f"time.sleep({hold})")
    proc = stream.tee_popen_factory(writer)(
        [sys.executable, "-u", "-c", script],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(tmp_path), start_new_session=True,
    )
    return proc, path


def test_tee_yields_lines_before_process_exit_and_returns_full_pipes(tmp_path):
    proc, path = _run_child(tmp_path)
    stdin_writer = threading.Thread(target=lambda: proc.communicate("提示词", timeout=30), daemon=True)
    stdin_writer.start()
    # 子进程在 1.2 秒后才退出；这里等到首行落盘即断言——证明是边读边产出
    deadline = time.time() + 1.0
    while time.time() < deadline and not path.exists():
        time.sleep(0.02)
    assert path.exists() and "got prompt len=3" in path.read_text(encoding="utf-8"), "首行须在进程退出前落盘"
    stdin_writer.join(timeout=10)
    assert proc.returncode == 0


def test_tee_with_run_one_shot_full_lifecycle(tmp_path):
    from core.agent_runner.harness.one_shot import run_one_shot
    from core.agent_runner.harness.protocol import SpawnRequest

    path = stream.agent_activity_path(tmp_path, "demo-spec", 1)
    calls = []

    class Adapter:
        def build_spawn_spec(self, request):
            calls.append(request.output_format)
            from core.agent_runner.harness.protocol import SpawnSpec
            return SpawnSpec(argv=[sys.executable, "-u", "-c", _CHILD], env=None, stdin_payload="提示词",
                             cwd=str(tmp_path), text=True)

    outcome = run_one_shot(Adapter(), SpawnRequest(prompt="提示词", cwd=str(tmp_path), output_format="stream-json"),
                            timeout=20, popen=stream.tee_popen_factory(stream.AgentActivityWriter(path)))
    assert calls == ["stream-json"]
    assert outcome.timed_out is False and outcome.returncode == 0
    assert '"got prompt len=3"' in outcome.stdout and outcome.stderr == "cli noise\n"
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
    assert [(l["kind"], l["text"]) for l in lines] == [("text", "got prompt len=3"), ("final", "done")]


def test_tee_timeout_kills_process_and_keeps_partial_activity(tmp_path):
    from core.agent_runner.harness.one_shot import run_one_shot
    from core.agent_runner.harness.protocol import SpawnRequest, SpawnSpec

    path = stream.agent_activity_path(tmp_path, "demo-spec", 1)
    script = _CHILD.replace("time.sleep(1.2)", "time.sleep(60)")
    reaped = []

    class Adapter:
        def build_spawn_spec(self, request):
            return SpawnSpec(argv=[sys.executable, "-u", "-c", script], env=None, stdin_payload="提示词",
                             cwd=str(tmp_path), text=True)

    outcome = run_one_shot(Adapter(), SpawnRequest(prompt="提示词", cwd=str(tmp_path)),
                            timeout=3, popen=stream.tee_popen_factory(stream.AgentActivityWriter(path)),
                            on_spawn=lambda proc: reaped.append(proc))
    assert outcome.timed_out is True
    # 超时前已产出的行保留；进程组被清场
    assert "got prompt len=3" in path.read_text(encoding="utf-8")
    assert reaped and reaped[0].poll() is not None


# ── 车道接线 ──────────────────────────────────────────────────────────


class TestLaneWiring:
    def test_spawn_agent_uses_stream_json_and_activity_tee(self, tmp_path, monkeypatch):
        captured = {}

        def fake_run_one_shot(adapter, request, *, timeout=None, on_spawn=None, **kw):
            captured.update(output_format=request.output_format, popen=kw.get("popen"),
                            prompt_head=request.prompt[:12], timeout=timeout, on_spawn=on_spawn)
            from core.agent_runner.harness.one_shot import OneShotResult
            # 会话留下判词（否则车道按「零判词零结果」判会话失败，与本用例无关）
            iv.append_progress_lines(tmp_path, "demo-spec", 7,
                                     [{"scenario": 1, "status": "pass", "note": "ok", "ts": "t"}])
            return OneShotResult(returncode=0, stdout="", stderr="", timed_out=False)

        import core.agent_runner.harness.one_shot as one_shot
        monkeypatch.setattr(one_shot, "run_one_shot", fake_run_one_shot)
        lane = iv.IntegrationVerifyLane(tmp_path)
        assert lane._spawn_agent("你是集成验证执行 agent…", "demo-spec", 7) == "ok"
        assert captured["output_format"] == "stream-json"
        assert callable(captured["popen"]) and captured["timeout"] == lane.round_timeout
        path = stream.agent_activity_path(tmp_path, "demo-spec", 7)
        assert captured["prompt_head"] == "你是集成验证执行 agent…"[:12]
        # 替身确实把会话输出落到本轮的活动文件
        child = captured["popen"](
            [sys.executable, "-u", "-c",
             "import json; print(json.dumps({'type': 'assistant', 'message': {'content': "
             "[{'type': 'text', 'text': 'hello'}]}}), flush=True)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=str(tmp_path))
        out, _ = child.communicate("p", timeout=20)
        assert "hello" in out
        assert "hello" in path.read_text(encoding="utf-8")

    def test_agent_activity_path_lives_beside_round_ledger(self, tmp_path):
        assert stream.agent_activity_path(tmp_path, "s", 2).parent == iv.iv_dir(tmp_path, "s")


    def test_spawn_agent_notes_failure_kinds_in_activity(self, tmp_path, monkeypatch):
        from core.agent_runner.harness import one_shot
        from core.agent_runner.harness.one_shot import OneShotResult

        def make(result, exc=None):
            def fake(adapter, request, *, timeout=None, on_spawn=None, **kw):
                if exc is not None:
                    raise exc
                return result
            monkeypatch.setattr(one_shot, "run_one_shot", fake)

        lane = iv.IntegrationVerifyLane(tmp_path)
        path = stream.agent_activity_path(tmp_path, "demo-spec", 1)
        make(OneShotResult(returncode=3, stdout="", stderr="", timed_out=False))
        assert lane._spawn_agent("p", "demo-spec", 1) == "error"
        texts = [line["text"] for line in stream.read_agent_activity(tmp_path, "demo-spec", 1)["lines"]]
        assert texts[0] == "agent 会话已启动" and "agent 会话以退出码 3 结束" in texts

        make(None, exc=one_shot.OneShotCommunicateError(OSError("pipe closed")))
        assert lane._spawn_agent("p", "demo-spec", 2) == "error"
        kinds = [line["kind"] for line in stream.read_agent_activity(tmp_path, "demo-spec", 2)["lines"]]
        assert kinds == ["start", "error"]

        make(OneShotResult(returncode=None, stdout="", stderr="", timed_out=True))
        assert lane._spawn_agent("p", "demo-spec", 3) == "timeout"
        texts = [line["text"] for line in stream.read_agent_activity(tmp_path, "demo-spec", 3)["lines"]]
        assert texts[-1] == "agent 会话超时，已终止"
