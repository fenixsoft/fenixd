"""core/iv_agent_stream.py — 集成验证 agent 过程采集（纯文本活动流）。

为什么需要（2026-12-14 用户指令「Agent 思考的过程能否也显示出来（纯文本即可）
……与 vnc 窗口并排放置」）：轮次 agent 的叙述此前没有被采集——一次性会话
（harness/one_shot.run_one_shot）以 ``communicate()`` 整体缓冲输出，车道又把
输出格式设成了纯文本。dashboard 的运行记录靠的是 harness 事件流（claude CLI
``--output-format stream-json``，canon 形状），本模块让集成验证会话改走同一事件流：
叙述文本、思考块、工具调用与结果摘要逐行落盘，**实时**可读，且不增加 agent 的
任何工具调用（叙述本来就是 agent 在工具调用之间说的话）。

落盘形态（与判词流 ``round-<n>.progress.jsonl`` 同目录平级）::

    .fenix/iv/<spec>/round-<n>.agent.jsonl
    {"seq": int, "ts": iso8601 UTC, "kind": "start|text|thinking|tool|result|error|final|raw", "text": str}

``kind`` 取值：``text`` 叙述、``thinking`` 思考块、``tool`` 工具调用一行摘要、
``result`` 工具返回摘要、``error`` 出错的工具返回 / 会话异常、``final`` 终态
result、``raw`` 无法解析的输出行、``start`` 车道写入的会话启动标记。各项文本
有截断上限（活动流是给人看的进度，不是转录归档；完整转录在 CLI 自己的会话日志里）。

进程替身（:class:`TeeProcess`）：``run_one_shot`` 的 ``popen`` 注入口本是测试替身
缝，这里借它传一个「边读边产出」的 Popen——后台线程逐行读 stdout（每行一个 canon
事件，经 sink 落盘）与 stderr（防管道写满阻塞子进程），``communicate()`` 等到
stdout EOF、进程退出后返回两管道全文。超时语义与标准库一致（到点抛
TimeoutExpired、不杀进程），``run_one_shot`` 的两段式进程组清场经 ``pid`` /
``wait`` / ``poll`` 原样可用；其余属性一律委托真实 Popen。共享代码零改动。
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# 活动流根（相对项目根；与轮次台账 .fenix/iv 同根，core/integration_verify.py IV_DIRNAME 同值）
_IV_DIRNAME = "iv"
_ACTIVITY_SUFFIX = ".agent.jsonl"

# 各类文本的截断上限（字符）
TEXT_LIMIT = 2000       # 叙述 / 思考块
TOOL_LIMIT = 240        # 工具调用摘要
RESULT_LIMIT = 240      # 工具返回摘要
FINAL_LIMIT = 600       # 终态 result
RAW_LIMIT = 300         # 无法解析的输出行
READ_BATCH_LIMIT = 500  # 单次读取缺省条数

ActivityItem = Tuple[str, str]


# ── 路径与读取 ────────────────────────────────────────────────────────


def agent_activity_path(project_root, spec: str, round_no: int) -> Path:
    """活动流文件 ``<project_root>/.fenix/iv/<spec>/round-<n>.agent.jsonl``。"""
    return (Path(project_root) / ".fenix" / _IV_DIRNAME / str(spec)
            / f"round-{int(round_no)}{_ACTIVITY_SUFFIX}")


def read_agent_activity(project_root, spec: str, round_no: int, *, after: int = 0,
                        limit: int = READ_BATCH_LIMIT) -> Dict[str, Any]:
    """增量读取活动流：返回序号大于 ``after`` 的最早 ``limit`` 条。

    坏行跳过不中断（活动流是纯追加文件，单行损坏不得让读取整体不可用）。
    Returns:
        ``{"lines": [...], "last_seq": <已返回的最后一条序号，无则为 after>, "total": <有效行总数>}``
    """
    path = agent_activity_path(project_root, spec, round_no)
    rows: List[dict] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {"lines": [], "last_seq": after, "total": 0}
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if (isinstance(item, dict) and isinstance(item.get("seq"), int)
                and isinstance(item.get("text"), str)):
            rows.append(item)
    rows.sort(key=lambda r: r["seq"])
    fresh = [r for r in rows if r["seq"] > after][:max(0, int(limit))]
    return {
        "lines": fresh,
        "last_seq": fresh[-1]["seq"] if fresh else after,
        "total": len(rows),
    }


# ── 事件摘要 ──────────────────────────────────────────────────────────


def _collapse(text: Any) -> str:
    return " ".join(str(text if text is not None else "").split())


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _tool_brief(name: Any, data: Any) -> str:
    """工具调用一行摘要：工具名 + 最能说明「在做什么」的那个入参。"""
    data = data if isinstance(data, dict) else {}
    if name in ("Bash", "PowerShell"):
        detail = data.get("command", "")
    elif name in ("Write", "Edit", "Read", "MultiEdit", "NotebookEdit"):
        detail = data.get("file_path") or data.get("notebook_path") or ""
    elif name == "Skill":
        detail = data.get("skill", "")
    elif name in ("Task", "Agent"):
        detail = data.get("description") or data.get("subagent_type") or ""
    elif name in ("Glob", "Grep"):
        detail = data.get("pattern", "")
    elif not data:
        detail = ""
    else:
        detail = json.dumps(data, ensure_ascii=False)
    detail = _collapse(detail)
    return f"{name}: {_cap(detail, TOOL_LIMIT)}" if detail else str(name)


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, list):
        content = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return _cap(_collapse(content), RESULT_LIMIT)


def summarize_event(raw: Any) -> List[ActivityItem]:
    """canon 事件（claude stream-json 形状）→ 活动项列表；无可读内容返回空表。

    ``system`` 事件（init / 状态遥测）不产出；``assistant`` 逐内容块产出
    （thinking / text / tool_use）；``user`` 里的 tool_result 产出返回摘要
    （``is_error`` 归 error）；终态 ``result`` 产出 final。
    """
    if not isinstance(raw, dict):
        return []
    kind = raw.get("type")
    if kind == "assistant":
        items: List[ActivityItem] = []
        for block in (raw.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and _collapse(block.get("text")):
                items.append(("text", _cap(_collapse(block.get("text")), TEXT_LIMIT)))
            elif btype == "thinking" and _collapse(block.get("thinking")):
                items.append(("thinking", _cap(_collapse(block.get("thinking")), TEXT_LIMIT)))
            elif btype == "tool_use":
                items.append(("tool", _tool_brief(block.get("name"), block.get("input"))))
        return items
    if kind == "user":
        return [
            ("error" if block.get("is_error") else "result", _result_text(block))
            for block in (raw.get("message") or {}).get("content") or []
            if isinstance(block, dict) and block.get("type") == "tool_result" and _result_text(block)
        ]
    if kind == "result":
        text = _collapse(raw.get("result"))
        if not text:
            return []
        return [("error" if raw.get("is_error") else "final", _cap(text, FINAL_LIMIT))]
    return []


# ── 落盘 ──────────────────────────────────────────────────────────────


class AgentActivityWriter:
    """活动流追加写：序号单调递增、时间戳取落盘时刻；每批即时 flush（实时可读）。"""

    def __init__(self, path):
        self.path = Path(path)
        self._seq = 0
        self._lock = threading.Lock()

    def append(self, items: Iterable[ActivityItem]) -> int:
        """追加一批活动项；返回写入条数。IO 失败静默（观测面故障不影响轮次）。"""
        rows = []
        with self._lock:
            for kind, text in items:
                self._seq += 1
                rows.append(json.dumps({
                    "seq": self._seq,
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "kind": str(kind),
                    "text": str(text),
                }, ensure_ascii=False))
            if not rows:
                return 0
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write("\n".join(rows) + "\n")
            except OSError:
                return 0
        return len(rows)

    def ingest_line(self, line: str) -> int:
        """会话 stdout 的一行 → 活动项（非 JSON 行按 raw 落盘；空行与无可读内容的事件不落）。"""
        stripped = (line or "").strip()
        if not stripped:
            return 0
        try:
            raw = json.loads(stripped)
        except ValueError:
            return self.append([("raw", _cap(_collapse(stripped), RAW_LIMIT))])
        return self.append(summarize_event(raw))


# ── 进程替身 ──────────────────────────────────────────────────────────


class TeeProcess:
    """``subprocess.Popen`` 替身：后台线程逐行读 stdout 并经 sink 产出，读 stderr 防阻塞。

    ``run_one_shot`` 只用到 ``pid`` / ``wait`` / ``poll`` / ``returncode`` /
    ``communicate``（及收割工具对 pid 的进程组击杀）；这些在此显式实现，其余属性
    （``stdin`` / ``stdout`` / ``send_signal`` …）委托真实 Popen。
    """

    def __init__(self, argv: List[str], sink: Callable[[str], Any], **popen_kwargs: Any):
        self.args = list(argv)
        self._sink = sink
        self._stdout_parts: List[str] = []
        self._stderr_parts: List[str] = []
        self._stdout_eof = threading.Event()
        self._stderr_eof = threading.Event()
        self._proc = subprocess.Popen(self.args, **popen_kwargs)
        threading.Thread(target=self._pump_stdout, name="iv-agent-activity-stdout",
                         daemon=True).start()
        threading.Thread(target=self._pump_stderr, name="iv-agent-activity-stderr",
                         daemon=True).start()

    def _pump_stdout(self) -> None:
        try:
            for line in self._proc.stdout:
                self._stdout_parts.append(line)
                try:
                    self._sink(line)
                except Exception:  # noqa: BLE001 — 观测面故障不外溢到会话采集
                    pass
        except Exception:  # noqa: BLE001 — 读管道失败：按 EOF 收口
            pass
        finally:
            self._stdout_eof.set()

    def _pump_stderr(self) -> None:
        try:
            for line in self._proc.stderr:
                self._stderr_parts.append(line)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._stderr_eof.set()

    def _feed_stdin(self, payload: str) -> None:
        try:
            self._proc.stdin.write(payload)
            self._proc.stdin.flush()
        except (OSError, ValueError):  # 子进程已退出 / 管道已关：与标准库同款吞掉
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                self._proc.stdin.close()

    # ── run_one_shot 用到的面 ───────────────────────────────────────
    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> Optional[int]:
        return self._proc.returncode

    def poll(self) -> Optional[int]:
        return self._proc.poll()

    def wait(self, timeout: Optional[float] = None) -> int:
        return self._proc.wait(timeout=timeout)

    def communicate(self, input: Optional[str] = None,
                    timeout: Optional[float] = None) -> Tuple[str, str]:
        """与标准库语义对齐：写入 stdin、等到 stdout EOF 且进程退出，返回两管道全文。

        到 ``timeout`` 未完成抛 TimeoutExpired（不杀进程——清场由 run_one_shot
        的超时处理负责，之后它会再调一次 communicate 收割全文）。
        """
        def remaining() -> Optional[float]:
            return None if timeout is None else max(0.0, timeout - (time.monotonic() - started))

        started = time.monotonic()
        if input is not None:
            # 写入放线程：子进程不读 stdin 时也不阻塞收尾
            threading.Thread(target=self._feed_stdin, args=(input,), daemon=True).start()
        else:
            with contextlib.suppress(OSError, ValueError):
                self._proc.stdin.close()
        if not self._stdout_eof.wait(remaining()):
            raise subprocess.TimeoutExpired(self.args, timeout)
        self._proc.wait(timeout=remaining())  # 未退出同样抛 TimeoutExpired
        self._stderr_eof.wait(5)
        return "".join(self._stdout_parts), "".join(self._stderr_parts)

    def __getattr__(self, name: str) -> Any:
        if name == "_proc":  # 构造完成前被拷贝/内省：不得递归
            raise AttributeError(name)
        return getattr(self._proc, name)


def tee_popen_factory(sink: Any) -> Callable[..., TeeProcess]:
    """``run_one_shot(popen=…)`` 注入工厂：真实 Popen + 边读边产出的替身。

    ``sink`` 接受「行回调」或带 ``ingest_line`` 的写入器（:class:`AgentActivityWriter`）。
    """
    on_line = getattr(sink, "ingest_line", None)
    if not callable(on_line):
        if not callable(sink):
            raise TypeError("sink 须是行回调或带 ingest_line 的写入器")
        on_line = sink

    def popen(argv: List[str], **popen_kwargs: Any) -> TeeProcess:
        return TeeProcess(argv, on_line, **popen_kwargs)
    return popen
