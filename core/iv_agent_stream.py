"""core/iv_agent_stream.py — 集成验证轮次会话的事件流落盘（标准 run 记录形态）。

为什么需要（2026-12-14 用户指令）：「显示思考过程……实际上 fenix dashboard 是有
专门的显示控件的……『查看运行记录』功能，他就是用来显示 agent 运行过程的」。
运行记录控件（ClaudeOutputPane）吃的是 run 产物：``run_id`` →
``.fenix/runs/<run_id>.jsonl``（每行一个 canon 事件，末行终态），经 REST 尾读 +
SSE 增量订阅渲染。本模块让轮次会话**原样产出**这样一份事件流，控件零改动复用。

落盘位置与 run_id（见 :func:`round_run_id` / :func:`round_run_path`）::

    run_id = iv-<spec>-<round>
    .fenix/iv/<spec>/round-<n>.run.jsonl

为什么不在 ``.fenix/runs/`` 顶层：liveness 启动补写、归档清理、run 列表与
「活跃 Agent 数」都靠**列目录**发现 run 文件——轮次会话放进去会被补写
interrupted、被归档、被计为一条在飞 run。dashboard 的 run 读路径则按 ``iv-``
前缀把 run_id 解析到轮次目录（core.dashboard.data.runs._resolve_run_file 单点），
读接口对任何 run_id 都安全（不存在的文件回 exists:false）。

文件内容（与普通 run 逐行同形，字段不被摘要化、不被改写）::

    {"type": "prompt", "text": <轮次提示词>, "timestamp": ...}
    {"type": "system", "subtype": "init", ...}              # CLI 原样输出
    {"type": "assistant", "message": {"content": [thinking|text|tool_use …]}, ...}
    {"type": "user", "message": {"content": [tool_result …]}, ...}
    {"type": "result", "subtype": "success", "is_error": false, "result": ...}
    {"type": "error", "error": "…"}                        # 会话异常收尾（保证末行终态）

进程替身（:class:`TeeProcess`）：``run_one_shot`` 的 ``popen`` 注入口本是测试替身
缝，这里借它传一个「边读边落盘」的 Popen——后台线程逐行读 stdout（每行一个 canon
事件，原样追加落盘）与 stderr（防管道写满阻塞子进程），``communicate()`` 等到
stdout EOF、进程退出后返回两管道全文。超时语义与标准库一致（到点抛
TimeoutExpired、不杀进程），``run_one_shot`` 的两段式进程组清场经 ``pid`` /
``wait`` / ``poll`` 原样可用；其余属性一律委托真实 Popen。共享代码零改动。

不增加 agent 的任何工具调用：叙述与思考块本来就在 CLI 的输出里。
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# 活动流根（相对项目根；与轮次台账 .fenix/iv 同根，core/integration_verify.py IV_DIRNAME 同值）
_IV_DIRNAME = "iv"
_RUN_SUFFIX = ".run.jsonl"

# run_id 保留前缀：dashboard 的 run 读路径据此把 run_id 解析到轮次目录
ROUND_RUN_PREFIX = "iv-"

_SPEC_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# 轮次 run_id 白名单（本文件解析唯一入口）：iv-<spec>-<round> 全串字符集与
# 读侧 core.dashboard.data.runs._RUN_ID_RE（^[A-Za-z0-9._-]+\Z）一致
_ROUND_RUN_ID_RE = re.compile(r"^iv-(?P<spec>[A-Za-z0-9][A-Za-z0-9._-]*)-(?P<round>\d{1,9})\Z")

ActivityItem = Tuple[str, str]


# ── run_id 与文件定位 ──────────────────────────────────────────────────


def round_run_id(spec: str, round_no: int) -> str:
    """轮次会话的 run_id：``iv-<spec>-<round>``（落在 run_id 白名单字符集内）。"""
    return f"{ROUND_RUN_PREFIX}{spec}-{int(round_no)}"


def parse_round_run_id(run_id: str) -> Tuple[str, int]:
    """``iv-<spec>-<round>`` → (spec, round)；不是该形态即 ValueError。

    尾部的 ``-<数字>`` 恒按轮次号解析，故 spec 名本身以 ``-<数字>`` 结尾时不可
    用本约定（SPEC 名由 fenix 的 kebab-case 约定约束，轮次台账目录名即 spec 名）。
    """
    match = _ROUND_RUN_ID_RE.match(str(run_id or ""))
    if not match:
        raise ValueError(f"不是轮次会话 run_id: {run_id!r}")
    spec, round_no = match.group("spec"), int(match.group("round"))
    if not _SPEC_NAME_RE.match(spec):
        raise ValueError(f"轮次会话 run_id 的 spec 名非法: {run_id!r}")
    return spec, round_no


def is_round_run_id(run_id: Any) -> bool:
    try:
        parse_round_run_id(run_id)
    except ValueError:
        return False
    return True


def round_run_path(project_root, spec: str, round_no: int) -> Path:
    """轮次会话的事件流文件 ``<project_root>/.fenix/iv/<spec>/round-<n>.run.jsonl``。"""
    return (Path(project_root) / ".fenix" / _IV_DIRNAME / str(spec)
            / f"round-{int(round_no)}{_RUN_SUFFIX}")


# ── 兼容：上一版纯文本活动流的读取（自造文本框已退役，保留读函数一个版本）────


def agent_activity_path(project_root, spec: str, round_no: int) -> Path:
    """已退役的摘要活动流路径（仅用于「不再产出」断言）。"""
    return (Path(project_root) / ".fenix" / _IV_DIRNAME / str(spec)
            / f"round-{int(round_no)}.agent.jsonl")


# ── 落盘 ──────────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunRecordWriter:
    """轮次会话事件流追加写：每行一个 canon 事件、原样透传、即时 flush（实时可读）。

    行内容来自两处——车道自己写的 ``prompt`` / 终态行，与 CLI stdout 的每一行
    （原样落盘，不解析改写：解析失败的非 JSON 行按 ``stderr`` 形态包装，与普通
    run 对 CLI 噪声的处理一致）。IO 失败静默（观测面故障不影响轮次）。
    """

    def __init__(self, path, prompt: Optional[str] = None):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._closed = False
        if prompt is not None:
            self.append({"type": "prompt", "text": prompt, "timestamp": _now_iso()})

    def append(self, event: Dict[str, Any]) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                    fh.flush()
            except OSError:
                return False
        return True

    def ingest_line(self, line: str, adapter: Any = None) -> int:
        """CLI stdout 的一行 → 追加落盘；返回写入的事件条数。

        ``adapter``（harness 适配器，可选）给定 时每个事件先经
        ``adapter.normalize_event``——与普通 run 落盘前同一过滤口径（claude 适配器
        滤掉 system/thinking_tokens 遥测噪声：真机实测一轮 2001 条事件里 1977 条
        是它，运行记录控件只拉末尾 300 条时尾窗被遥测占满、真正的叙述与思考块被
        挤出窗口）。规则只在适配器一处，这里不另抄。非 JSON 行包装为 stderr 事件。
        """
        stripped = (line or "").strip()
        if not stripped:
            return 0
        try:
            event = json.loads(stripped)
        except (ValueError, RecursionError):
            # RecursionError 非 ValueError 子类（RuntimeError 系）：深嵌套畸形行
            # 同样按 stderr 包装（与 knowledge 同族解析防御口径一致，不丢行）
            event = {"type": "stderr", "line": stripped, "timestamp": _now_iso()}
        if not isinstance(event, dict):
            event = {"type": "stderr", "line": stripped, "timestamp": _now_iso()}
        if adapter is None:
            return 1 if self.append(event) else 0
        try:
            events = adapter.normalize_event(event)
        except Exception:  # noqa: BLE001 — 适配器故障不吞事件：按原样落盘
            events = [event]
        if not events:
            return 0
        written = 0
        for item in events:
            if isinstance(item, dict) and self.append(item):
                written += 1
        return written

    def finish(self, kind: str, **fields: Any) -> None:
        """追加终态行并封笔（保证末行终态：运行记录控件据此停止等待）。

        kind ∈ result | error | interrupted | cancelled（与 liveness 的
        RUN_TERMINAL_EVENT_TYPES 同集，dashboard 据此判 done / error / …）。
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
        event = {"type": kind, "timestamp": _now_iso()}
        if kind == "result":
            event.update({"subtype": "success", "is_error": False, "num_turns": 0})
        event.update(fields)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                fh.flush()
        except OSError:
            pass


# ── 进程替身 ──────────────────────────────────────────────────────────


class TeeProcess:
    """``subprocess.Popen`` 替身：后台线程逐行读 stdout 并经 sink 落盘，读 stderr 防阻塞。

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
        threading.Thread(target=self._pump_stdout, name="iv-run-record-stdout",
                         daemon=True).start()
        threading.Thread(target=self._pump_stderr, name="iv-run-record-stderr",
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

    def _close_stdin(self) -> None:
        if self._proc.stdin is not None:  # stdin 非 PIPE（如 DEVNULL）时为 None
            with contextlib.suppress(OSError, ValueError):
                self._proc.stdin.close()

    def _feed_stdin(self, payload: str) -> None:
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.write(payload)
                self._proc.stdin.flush()
        except (OSError, ValueError):  # 子进程已退出 / 管道已关：与标准库同款吞掉
            pass
        finally:
            self._close_stdin()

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
            self._close_stdin()
        if not self._stdout_eof.wait(remaining()):
            raise subprocess.TimeoutExpired(self.args, timeout)
        self._proc.wait(timeout=remaining())  # 未退出同样抛 TimeoutExpired
        self._stderr_eof.wait(5)
        return "".join(self._stdout_parts), "".join(self._stderr_parts)

    def __getattr__(self, name: str) -> Any:
        if name == "_proc":  # 构造完成前被拷贝/内省：不得递归
            raise AttributeError(name)
        return getattr(self._proc, name)


def _make_line_sink(writer: Any, adapter: Any = None) -> Callable[[str], Any]:
    """写入器 → 行回调（经适配器 normalize_event 过滤，见 RunRecordWriter.ingest_line）。"""
    if not hasattr(writer, "ingest_line"):
        raise TypeError("writer 须带 ingest_line")

    def on_line(line: str) -> Any:
        return writer.ingest_line(line, adapter)

    return on_line


def tee_popen_factory(sink: Any, adapter: Any = None) -> Callable[..., TeeProcess]:
    """``run_one_shot(popen=…)`` 注入工厂：真实 Popen + 边读边落盘的替身。

    ``sink`` 接受「行回调」或带 ``ingest_line`` 的写入器（:class:`RunRecordWriter`）。
    ``adapter`` 给定且 ``sink`` 是写入器时，事件先经适配器的 normalize_event 过滤
    （与普通 run 同一口径）；``sink`` 已是行回调时视为调用方自带过滤，原样使用。
    """
    on_line = getattr(sink, "ingest_line", None)
    if not callable(on_line):
        if not callable(sink):
            raise TypeError("sink 须是行回调或带 ingest_line 的写入器")
        on_line = sink
    elif adapter is not None:
        on_line = _make_line_sink(sink, adapter)

    def popen(argv: List[str], **popen_kwargs: Any) -> TeeProcess:
        return TeeProcess(argv, on_line, **popen_kwargs)
    return popen
