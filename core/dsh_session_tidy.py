"""dsh_session_tidy.py — dsh web 会话归档投递器（add-dsh-session-title-archive 3.1）。

dsh harness run 终态后，其 dsh 会话仍留在 web 默认视图堆积。本模块把
``archiveSession`` 投递收敛为单一通道：同步子进程调用 dsh-bundle 的
session-tidy-helper（design D2：协议面在 helper 侧，daemon 零帧编解码），
失败转入**持久化重试队列**（JSONL，``<project_root>/.fenix/dsh_session_tidy/
pending.jsonl``——与 ``.fenix/runs``、``.fenix/maintenance_log.jsonl`` 同目录
惯例），daemon 重启后队列仍在，由后续投递事件驱动恢复消费。

退出码三分类（helper 契约，见 dsh-bundle/src/session-tidy-helper.ts 头注）：
  0 = 成功（含已归档幂等 no-op）——按成功，队列若有同 id 条目则移除；
  2 = 可重试（连接失败/超时/session-active/5xx）——入队/累加尝试计数，
      backoff 到期后由后续投递事件重试；放弃阈值（缺省 200 次尝试或
      30 天队龄，先到为准）触顶即移除并 WARN；
  1 = 致命（凭据缺失或形态不符/鉴权被拒/协议错/session-not-found）——
      重试永不成功，移除队列条目（若有）并 WARN 即止，不入队。
子进程自身异常（node 缺失、subprocess 超时、OSError）按可重试同面处置
（环境瞬态，入队兜底；受同一放弃阈值约束，不会无限堆积）。

并发 1：``submit`` 全程持锁串行（含 helper 子进程等待与队列读写）——
submitter 由 run 终态挂接按次新建（threading.Lock 随实例走，仅约束同
实例），队列读改写的跨实例互斥由队列路径 flock 承担
（``core.fs_utils.with_file_lock``，跨进程/跨线程）：队列文件读改写与
helper 调用在并行 run 终态下都不并发交错、依次排队；单次投递同步等待
受 helper ``--timeout``（缺省 10s）+ 子进程宽限约束。

重试消费策略（事件驱动，无后台线程）：每次 ``submit`` 先抽干最多
``drain_limit`` 条到期条目再投递新会话——daemon 重启后第一次新 run 终态
即恢复消费（spec「daemon 重启不丢」）；无新 run 时队列静置，符合「web
恢复后队列清空」的兜底定位而非时效承诺。
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from core.fs_utils import atomic_write_text, with_file_lock

#: 队列目录与文件（相对 <project_root>/.fenix/，对齐 runs/maintenance_log 惯例）。
QUEUE_DIRNAME = "dsh_session_tidy"
QUEUE_FILENAME = "pending.jsonl"

#: helper 产物入口（仓库布局 dsh-bundle/dist/session-tidy-helper.mjs；
#: .mts 直跑不可用故由 build copyFileSync 产出 .mjs 双产物之一）。
HELPER_RELATIVE_PATH = Path("dsh-bundle") / "dist" / "session-tidy-helper.mjs"

#: 单次投递缺省超时（秒；helper 侧同值——子进程宽限另加）。
DEFAULT_TIMEOUT_SECONDS = 10.0

#: 放弃阈值缺省：200 次尝试或 30 天队龄，先到为准。
DEFAULT_MAX_ATTEMPTS = 200
DEFAULT_MAX_AGE_DAYS = 30.0

#: attempts 归一合理界上限（code-review item 25732eb0aa89）：json.loads
#: 任意精度大整数可穿透 int() 可数值化校验原样入库，下游幂运算/比较面
#: 承受不了该量级——装载期越界即跳过该条并 WARN；上限取放弃阈值缺省
#: （200）的宽余量，正常累加路径（触顶即放弃移除）永不触界。
MAX_NORMALIZED_ATTEMPTS = 10_000

#: 单次 submit 抽干的到期条目上限（终态车道同步等待的上界约束）。
DEFAULT_DRAIN_LIMIT = 1

#: backoff 序列基数与上限（秒）：30s 起指数退避，封顶 1h。
BACKOFF_BASE_SECONDS = 30.0
BACKOFF_MAX_SECONDS = 3600.0
#: 退避指数求幂前钳制上限（code-review item 25732eb0aa89）：先全量求
#: 2**(attempts-1) 再 min 封顶时，外部毒化的巨大 attempts 把幂运算放大为
#: 巨型整数（2**(10^12) 位宽 ~125GB）→ MemoryError/OOM；n>=8 退避已超
#: 1h 封顶，20 远超饱和点、不改变任何合法 attempts 的退避值。
BACKOFF_EXPONENT_CAP = 20

#: helper 子进程宽限（秒）：helper 内部已有 --timeout 自截断，进程级宽限
#: 只防 node 卡死不退出（如加载期 hang）——超时即按可重试处置。
SUBPROCESS_GRACE_SECONDS = 5.0

#: 退出码（与 helper EXIT_OK/EXIT_FATAL/EXIT_RETRYABLE 逐字对齐）。
EXIT_OK = 0
EXIT_FATAL = 1
EXIT_RETRYABLE = 2

_logger = logging.getLogger("fenixd.dsh_session_tidy")


def _default_logger() -> Any:
    """runner 未注入 logger 时的独立落盘面（standalone/测试形态）。"""

    class _StdLogger:
        def warning(self, component: str, message: str, context: dict | None = None) -> None:
            _logger.warning("[%s] %s", component, message)

        def info(self, component: str, message: str, context: dict | None = None) -> None:
            _logger.info("[%s] %s", component, message)

    return _StdLogger()


def resolve_dsh_home(dsh_home: str = "") -> Path:
    """dsh home 解析（agent.dsh_home 缺省面复用）：显式配置 > ``$DSH_HOME``
    环境变量 > ``~/.dsh``（dsh 官方缺省）。helper 的 ``--secret-file`` 取
    此处结果拼 ``.credentials.yaml``。"""
    if dsh_home and str(dsh_home).strip():
        return Path(str(dsh_home).strip())
    env_home = os.environ.get("DSH_HOME", "").strip()
    if env_home:
        return Path(env_home)
    return Path.home() / ".dsh"


def default_helper_path() -> Path:
    """helper 产物绝对路径（仓库布局推演：core/ 的上级 + dsh-bundle/dist）。"""
    return Path(__file__).resolve().parent.parent / HELPER_RELATIVE_PATH


class DshSessionTidySubmitter:
    """终态会话归档投递器：helper 同步调用 + 持久化重试队列（并发 1）。"""

    def __init__(
        self,
        project_root: str | Path,
        web_url: str,
        dsh_home: str = "",
        logger: Any = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        max_age_days: float = DEFAULT_MAX_AGE_DAYS,
        drain_limit: int = DEFAULT_DRAIN_LIMIT,
        helper_path: str | Path | None = None,
        node_executable: str = "node",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._project_root = Path(project_root)
        self._web_url = str(web_url)
        self._credentials_file = resolve_dsh_home(dsh_home) / ".credentials.yaml"
        self._logger = logger if logger is not None else _default_logger()
        self._timeout_seconds = float(timeout_seconds)
        self._max_attempts = int(max_attempts)
        self._max_age_seconds = float(max_age_days) * 86400.0
        self._drain_limit = max(1, int(drain_limit))
        self._helper_path = Path(helper_path) if helper_path else default_helper_path()
        self._node = node_executable
        self._clock = clock
        self._lock = threading.Lock()

    # ── 队列文件（JSONL round-trip）─────────────────────────────────────

    @property
    def queue_path(self) -> Path:
        return self._project_root / ".fenix" / QUEUE_DIRNAME / QUEUE_FILENAME

    def _load_entries(self) -> list[dict] | None:
        """读全部待重试条目（崩溃残留半行 JSON 跳过不抛；合法 JSON 但非
        对象的行、缺 session_id 的条目、数值字段非法的条目同样逐条跳过
        并 WARN 留痕（口径一致）——单条损坏不得在 due 过滤/放弃判定处
        抛错扩散到整条投递通道）。

        读失败面区分（code-review item 33c2bf3c7ef8）：OSError（瞬时
        EIO/权限等）返回 ``None`` 标记——消费侧 MUST 据此放弃本轮写回，
        否则读失败降级的空列表经 _save_entries 全量重写会把队列里全部
        待重试条目整体覆盖清空（读失败而写路径放行的组合窗口）；
        FileNotFoundError（队列尚不存在）按空队列 ``[]`` 处理，首次入队
        写回照常建文件；UnicodeDecodeError（外部编辑/盘面损伤混入非法
        UTF-8 字节）与 OSError 同口径返回 ``None``——「内容已读到、仅
        解码失败」只排除了半写形态的不对称窗口，按空队列降级后消费侧
        照常写回同样会把既有待重试条目全量重写清空且无 WARN 留痕
        （code-review item 241b08ac6a3e），两分支读失败处置口径一致。"""
        path = self.queue_path
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except UnicodeDecodeError as e:
            self._logger.warning(
                "dsh_session_tidy",
                f"重试队列文件编码损坏（返回 None 标记，消费侧放弃本轮写回）: {e}")
            return None
        except OSError as e:
            self._logger.warning(
                "dsh_session_tidy",
                f"重试队列读取失败（返回 None 标记，消费侧放弃本轮写回）: {e}")
            return None
        entries: list[dict] = []
        # code-review item 0d1c31de2086：按 \n 硬分割而非 splitlines()——写侧
        # json.dumps(ensure_ascii=False) 不转义 U+2028/U+2029/NEL，splitlines()
        # 会按其边界拆行，含此类字符的条目（last_detail 上游 stdout 文本）裂成
        # 两个半行 JSON、双双解析失败被跳过，下次 _save_entries 全量重写即整体
        # 消失（对齐 maintenance_ledger 先例 item 34ace64df65c；落盘单行内唯一
        # 真实换行即写侧追加的 \n，行尾 .strip() 兜住 \r\n 与空行）。
        for line in text.split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                # 并入 RecursionError（与 deliverables.load_declaration_baseline
                # 四元组口径对齐）：超深嵌套抛 RecursionError 非 ValueError
                # 子类，不接即冲出「单条损坏不得扩散到整条投递通道」契约
                continue
            if not isinstance(entry, dict):
                self._logger.warning(
                    "dsh_session_tidy",
                    f"重试队列损坏行跳过（合法 JSON 但非对象，防单条毒化整通道）: "
                    f"{line[:200]}",
                )
                continue
            if not entry.get("session_id"):
                self._logger.warning(
                    "dsh_session_tidy",
                    f"重试队列损坏条目跳过（缺 session_id，防单条毒化整通道）: "
                    f"{line[:200]}",
                )
                continue
            normalized = self._normalize_entry(entry)
            if normalized is None:
                self._logger.warning(
                    "dsh_session_tidy",
                    f"重试队列损坏条目跳过（数值字段非法，防单条毒化整通道）: "
                    f"session_id={entry.get('session_id')}",
                )
                continue
            entries.append(normalized)
        return entries

    @staticmethod
    def _normalize_entry(entry: dict) -> dict | None:
        """数值字段逐条装载守卫（attempts/enqueued_at/next_attempt_at）：
        存在但不可数值化（外部编辑/写残变体）→ 返回 None（调用方跳过该
        条）；数值字符串容错归一为数值；缺省字段不动（下游 ``.get`` 缺省
        面接管）。

        巨大 int 守卫（code-review item 25732eb0aa89，对齐
        recovery._parse_event_timestamp / family._family_gate_int 先例）：
        json.loads 任意精度大整数穿透 ``int()``/``float()`` 可数值化校验
        原样入库；超 float 量级的整数送 ``float()`` 抛 OverflowError（不在
        原 except 族内，穿透逐条跳过契约扩散到整条投递通道）——OverflowError
        并入跳过面；attempts 另施合理界（负值或 > MAX_NORMALIZED_ATTEMPTS
        越界返回 None），越界条目由调用方逐条跳过并 WARN，正常累加路径
        永不触界。

        非有限浮点守卫（code-review item b25011570e55）：json.loads 默认
        放行 NaN/Infinity/-Infinity 字面量（1e999 溢出同形态归 inf），
        ``float()`` 对其成功返回、穿透 except 跳过面——NaN 使
        ``_should_abandon`` 的队龄判据恒 False、Infinity 使
        ``_drain_due_entries`` 的到期过滤恒 False，生成既不到期也永不
        放弃的僵尸条目（计入 pending_count 且队列无法自愈）；浮点 cast
        结果一律 ``math.isfinite`` 校验，非有限值返回 None 交调用方按
        损坏条目跳过并 WARN。attempts 走 ``int()`` cast，NaN/±inf 在该步
        即抛 ValueError/OverflowError，无需重复校验。"""
        for key, cast in (("attempts", int), ("enqueued_at", float),
                          ("next_attempt_at", float)):
            if key not in entry:
                continue
            try:
                value = cast(entry[key])
            except (TypeError, ValueError, OverflowError):
                return None
            if key == "attempts":
                if not (0 <= value <= MAX_NORMALIZED_ATTEMPTS):
                    return None
            elif not math.isfinite(value):
                # 非有限浮点（NaN/±Infinity）：永不到期也永不放弃的僵尸
                # 条目形态，按损坏条目跳过（调用方 WARN 留痕）。
                return None
            entry[key] = value
        # session_id 类型归一（code-review item 4f4d85acb3df）：装载守卫
        # （_load_entries 真值守卫）只查真值不查类型，外部编辑/写残使
        # session_id 落成 int 等非字符串形态可入库，而 drain 回查/
        # _drop_entry/_process_retryable 均按 == 匹配——int 123 与
        # "123" 恒失配，条目永远落入 current is None 防御分支：attempts
        # 不累加、next_attempt_at 不更新（恒 due）、放弃阈值（200 次/
        # 30 天）永不触顶，成为既不清退也不自愈的僵尸条目，且每次
        # submit 先抽干到期条目（drain_limit 缺省 1）必先命中它、挤占
        # 同轮 drain 预算。装载期统一 str() 归一（真值守卫已保证非空，
        # str 形态原样不动），非字符串 id 经 helper 必得
        # session-not-found 致命处置自然清退，恢复「单条损坏防毒化整
        # 通道、可自愈」契约。
        session_id = entry.get("session_id")
        if not isinstance(session_id, str):
            entry["session_id"] = str(session_id)
        return entry

    def _save_entries(self, entries: list[dict]) -> None:
        """全量原子重写（fs_utils.atomic_write_text：mkstemp 唯一临时名 +
        os.replace；空队列时落空文件等价清空）。固定 ``.tmp`` 临时名在并发
        写者下会互相截断（该原语注释点名要消灭的形态），不复用。"""
        payload = "".join(
            json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries
        )
        atomic_write_text(self.queue_path, payload)

    # ── helper 调用 ─────────────────────────────────────────────────────

    def _invoke_helper(self, session_id: str) -> tuple[int, str]:
        """子进程调用 helper，返回 ``(exit_code, detail)``。子进程级异常
        （node 缺失/超时/OSError）折叠为 ``(EXIT_RETRYABLE, 原因)``——环境
        瞬态入队兜底，受放弃阈值约束。"""
        argv = [
            self._node,
            str(self._helper_path),
            "--url", self._web_url,
            "--secret-file", str(self._credentials_file),
            "--session-id", str(session_id),
            "--timeout", str(max(1, round(self._timeout_seconds))),
        ]
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds + SUBPROCESS_GRACE_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return EXIT_RETRYABLE, f"helper 子进程超时（>{self._timeout_seconds + SUBPROCESS_GRACE_SECONDS:.0f}s）"
        except OSError as e:
            return EXIT_RETRYABLE, f"helper 子进程启动失败: {e}"
        detail = (proc.stdout or "").strip()
        if detail:
            try:
                parsed = json.loads(detail.splitlines()[-1]).get("detail", detail)
                # helper 契约保证 detail: string（session-tidy-helper.ts:64）；
                # 跨仓演进若漂移为非字符串（结构化对象/null），此处归一退回
                # 原始 stdout 文本——防 fatal 分支 detail[:200] 二次 TypeError
                # 经 submit 兜底把致命失败转成可重试入队（分类失真且自我放大）。
                if isinstance(parsed, str):
                    detail = parsed
            except (ValueError, AttributeError, IndexError):
                pass
        if not detail:
            detail = (proc.stderr or "").strip()[:300] or f"helper 退出码 {proc.returncode}（无输出）"
        return proc.returncode, detail

    # ── 投递与重试 ──────────────────────────────────────────────────────

    @staticmethod
    def _backoff_seconds(attempts: int) -> float:
        """第 attempts 次失败后的退避秒数：30s·2^(n-1) 封顶 1h。

        指数先钳制再求幂（code-review item 25732eb0aa89）：``min`` 封顶
        挡不住幂运算自身的求值成本——attempts 被外部毒化为巨大 int 时
        2**(n-1) 先于封顶全量展开（n=10^12 量级位宽 ~125GB）→ MemoryError
        /OOM 直杀 daemon；且 ``_apply_retryable`` 求退避先于放弃判定
        （``_should_abandon``），该幂运算必先引爆。钳制上限远超 1h 饱和点
        （n>=8），合法 attempts 的退避值逐点不变。"""
        exponent = min(max(0, attempts - 1), BACKOFF_EXPONENT_CAP)
        return min(BACKOFF_BASE_SECONDS * (2 ** exponent), BACKOFF_MAX_SECONDS)

    def _should_abandon(self, entry: dict, now: float) -> bool:
        """放弃判据（先到为准）：尝试次数触顶或队龄超限。"""
        attempts = int(entry.get("attempts", 0))
        enqueued_at = float(entry.get("enqueued_at", now))
        return attempts >= self._max_attempts or (now - enqueued_at) >= self._max_age_seconds

    def _abandon(self, entry: dict, now: float) -> None:
        self._logger.warning(
            "dsh_session_tidy",
            f"会话 {entry.get('session_id')} 重试放弃：attempts="
            f"{entry.get('attempts', 0)} 队龄={((now - float(entry.get('enqueued_at', now))) / 86400.0):.1f}天 "
            f"末次 detail={str(entry.get('last_detail', ''))[:200]}",
        )

    def _apply_retryable(self, entry: dict, detail: str, now: float) -> bool:
        """可重试条目累加（单一口径）：attempts+1、last_exit/last_detail/
        next_attempt_at 更新与放弃判定。返回是否触顶放弃——True 时调用方
        负责把条目从队列移除并落盘。"""
        entry["attempts"] = int(entry.get("attempts", 0)) + 1
        entry["last_exit"] = EXIT_RETRYABLE
        entry["last_detail"] = detail
        entry["next_attempt_at"] = now + self._backoff_seconds(entry["attempts"])
        return self._should_abandon(entry, now)

    def _process_retryable(self, session_id: str, detail: str, now: float) -> str:
        """可重试结果处置：入队或累加计数；放弃阈值触顶即移除 + WARN。
        返回处置结果（"queued" | "abandoned" | "error"——队列读失败放弃
        写回，未入队）。"""
        entries = self._load_entries()
        if entries is None:
            # 读失败（code-review item 33c2bf3c7ef8）：放弃本轮写回，保持
            # 旧队列文件原样——空列表降级写回会把原有待重试条目整体清空。
            # 返回 "error" 如实表示未入队（终态侧零动作，此处 WARN 已留痕）。
            self._logger.warning(
                "dsh_session_tidy",
                f"重试队列读取失败，放弃本轮入队写回（保持旧文件原样）: "
                f"session_id={session_id}",
            )
            return "error"
        existing = next((e for e in entries if e.get("session_id") == session_id), None)
        if existing is None:
            entry = {
                "session_id": session_id,
                "enqueued_at": now,
                "attempts": 1,
                "next_attempt_at": now + self._backoff_seconds(1),
                "last_exit": EXIT_RETRYABLE,
                "last_detail": detail,
            }
            # 非缺省阈值（如 max_attempts=1 / max_age_days=0）下首败即触顶：
            # 与 existing 分支对称，不入队直接放弃。
            if self._should_abandon(entry, now):
                self._abandon(entry, now)
                return "abandoned"
            entries.append(entry)
        else:
            if self._apply_retryable(existing, detail, now):
                entries.remove(existing)
                self._save_entries(entries)
                self._abandon(existing, now)
                return "abandoned"
        self._save_entries(entries)
        return "queued"

    def _process_fallback_retryable(self, session_id: str, note: str,
                                    now: float) -> str:
        """submit 异常兜底的可重试判定专用落盘（code-review item
        bd59f0a1a142）：单次尽力写，不重入 _process_retryable。

        重入的缺陷：本轮累加若已随写盘成功落盘（异常抛在写盘之后，如
        _abandon / flock 释放），再入会把 attempts 再累加一次——同一失败
        轮重复计数，加速逼近放弃阈值；且兜底文案整体覆写 last_detail，
        既有排障 detail 失真。此处对已在队列的条目不累加 attempts，仅把
        兜底注记拼接到 last_detail 末尾（本轮计数缺一格由下次 drain 失败
        累加补齐，缺记方向保守）；条目不在队列（首败入队写盘失败，本轮
        累加必然未落盘）按首败形态新建并记本轮一次，放弃判定与
        _process_retryable 的新建分支对齐。返回处置结果（"queued" |
        "abandoned" | "error"——队列读失败放弃写回）。"""
        entries = self._load_entries()
        if entries is None:
            # 读失败（33c2bf3c7ef8）：放弃本轮兜底写回，保持旧文件原样。
            self._logger.warning(
                "dsh_session_tidy",
                f"重试队列读取失败，放弃兜底补写（保持旧文件原样）: "
                f"session_id={session_id}",
            )
            return "error"
        existing = next((e for e in entries if e.get("session_id") == session_id), None)
        if existing is None:
            entry = {
                "session_id": session_id,
                "enqueued_at": now,
                "attempts": 1,
                "next_attempt_at": now + self._backoff_seconds(1),
                "last_exit": EXIT_RETRYABLE,
                "last_detail": note,
            }
            # 非缺省阈值（如 max_attempts=1 / max_age_days=0）下首败即触顶：
            # 与 _process_retryable 新建分支对称，不入队直接放弃。
            if self._should_abandon(entry, now):
                self._abandon(entry, now)
                return "abandoned"
            entries.append(entry)
        else:
            # 不累加 attempts：本轮累加是否已落盘无法从盘面分辨，重复累加
            # 会重复计数；仅拼接兜底注记，保留既有 detail 不覆写。
            existing["last_detail"] = (
                f"{str(existing.get('last_detail', ''))} | {note}")
        self._save_entries(entries)
        return "queued"

    def _drain_due_entries(self, now: float) -> None:
        """抽干到期条目（至多 drain_limit 条）：helper 重调 + 按退出码处置。"""
        entries = self._load_entries()
        if not entries:  # 含读失败 None（33c2bf3c7ef8）：放弃本轮抽干，无写回
            return
        due = [e for e in entries if float(e.get("next_attempt_at", 0)) <= now]
        for entry in due[: self._drain_limit]:
            session_id = str(entry.get("session_id"))
            exit_code, detail = self._invoke_helper(session_id)
            # 单条处置时刻基准（code-review item ec04202d312c）：helper 阻塞
            # 调用（单次至多 timeout+宽限，且可连续多条）返回后重取时钟，
            # 该条目的退避（next_attempt_at）与放弃判定（队龄）按处置真实
            # 时刻记账——不复用 drain 前单一 now，误差不随条目数与调用时长
            # 累积（due 过滤仍用入参 now，语义不变）。
            disposition_now = self._clock()
            fresh = self._load_entries()
            if fresh is None:
                # 读失败（33c2bf3c7ef8）：放弃本轮写回保持旧文件原样，该
                # 条目处置顺延到下一次到期轮。
                continue
            current = next((e for e in fresh if e.get("session_id") == session_id), None)
            if current is None:
                continue  # 并发窗口内已被他处处置（并发 1 下理论不可达，防御）
            if exit_code == EXIT_OK:
                # 「已归档」按成功：队列条目移除（spec：web 恢复后队列清空）。
                fresh.remove(current)
                self._save_entries(fresh)
                self._logger.info(
                    "dsh_session_tidy",
                    f"重试成功：会话 {session_id} 已归档（attempts={current.get('attempts', 0)}）",
                )
            elif exit_code == EXIT_FATAL:
                fresh.remove(current)
                self._save_entries(fresh)
                self._logger.warning(
                    "dsh_session_tidy",
                    f"重试致命放弃：会话 {session_id} detail={detail[:200]}（重试永不成功，不入队）",
                )
            else:
                if self._apply_retryable(current, detail, disposition_now):
                    fresh.remove(current)
                    self._save_entries(fresh)
                    self._abandon(current, disposition_now)
                else:
                    self._save_entries(fresh)

    def submit(self, session_id: str) -> str:
        """投递单会话归档。全程持锁（实例 threading.Lock + 队列路径 flock
        双层，跨实例互斥——submitter 按 run 终态逐次新建，单靠实例锁挡不住
        并行终态的另一实例）；永不抛异常——意外异常把该会话以可重试条目
        落盘重试队列（入队兜底）后返回 "queued"；但 helper 退出码已判定
        （成功/致命）后的收尾写盘失败例外：仅 WARN 即止不再入队（致命会话
        重试永不成功，入队只会按退避空转 helper 至放弃阈值触顶）；入队自身
        失败才降级为仅 WARN 并返回 "error"（未入队），run 主链路不感知。

        返回处置结果字符串："archived"（成功/幂等）|"queued"（入队重试）
        |"abandoned"（放弃阈值触顶）|"fatal"（致命失败不入队）
        |"error"（未入队：意外异常且兜底入队自身失败，或队列读失败轮
        放弃入队写回）。"""
        # session_id str 归一（code-review item c26815c74dcd）：与装载侧
        # （_normalize_entry）及抽干侧（_drain_due_entries）的既有 str()
        # 归一口径对齐——若调用方误传 int 等非字符串，首轮入队条目下次
        # 装载即被归一为 str，同入参后续 submit/_drop_entry 按原始类型
        # == 匹配恒失配，每轮重复新建条目形成永不命中、靠放弃阈值才能
        # 清退的重复堆积；入口统一归一后，队列匹配、落盘与删除三方键
        # 空间一致。None 非合法入参（唯一调用方对未捕获形态已拦截不入
        # 队，_invoke_helper 本就 str() 传参），无条件归一无行为变化。
        session_id = str(session_id)
        # 判定退出码随调用传递（per-call 单元素槽位，code-review item
        # b39ebecae50a）：不经实例共享字段跨临界区传值，异常兜底只读本
        # 调用自己的判定——同实例并发 submit 交错下不存在读到他人判定
        # 或上一轮残留判定的窗口。
        verdict: list[int | None] = [None]
        try:
            with self._lock:
                # flock 以队列路径加锁（.<name>.lock，跨进程/跨线程），补齐
                # 「锁随实例走」留下的跨实例队列读改写交错窗口。
                return with_file_lock(
                    self.queue_path,
                    lambda: self._submit_locked(session_id, verdict))
        except Exception as e:  # noqa: BLE001 — 投递绝不影响 run 主链路
            try:
                self._logger.warning(
                    "dsh_session_tidy",
                    f"会话 {session_id} 投递意外异常（不影响 run 主链路）: {e}",
                )
            except Exception:  # noqa: BLE001 — logger 二次异常静默
                pass
            # 入队兜底落到实处：意外异常下该会话仍按 _process_retryable 的
            # 条目形态落盘重试队列（否则持久化队列「daemon 重启不丢、事件
            # 驱动恢复消费」的兜底对本会话失效）；但退出码已判定（EXIT_OK/
            # EXIT_FATAL）后的收尾写盘失败（如 _drop_entry 盘满 OSError）
            # 不走入队——判定已经落定，按原判定返回；入队自身失败（如
            # _save_entries 盘满 OSError）才降级为仅 WARN，返回 "error"
            # 如实表示未入队，不以 queued 谎报兜底已生效。
            try:
                with self._lock:
                    verdict_code = verdict[0]
                    if verdict_code in (EXIT_OK, EXIT_FATAL):
                        return "archived" if verdict_code == EXIT_OK else "fatal"
                    if verdict_code is None:
                        # 判定未落定（异常先于 helper 退出码写入槽位）：首败
                        # 入队，重入完整 _process_retryable 无重复计数风险，
                        # 行为不变。
                        return with_file_lock(
                            self.queue_path,
                            lambda: self._process_retryable(
                                session_id,
                                f"submit 意外异常兜底: {str(e)[:300]}",
                                self._clock()),
                        )
                    # 可重试族判定（EXIT_RETRYABLE 等）落定后异常冲出：本轮
                    # 累加可能已随写盘成功落盘（抛点在写盘之后，如 _abandon/
                    # flock 释放），重入完整 _process_retryable 会把已落盘的
                    # attempts 再累加一次（同轮重复计数），且以兜底文案整体
                    # 覆写 last_detail——改为单次尽力补写：不累加既有条目
                    # attempts，兜底注记拼接既有 detail 末尾而非覆写
                    # （bd59f0a1a142，见 _process_fallback_retryable）。
                    return with_file_lock(
                        self.queue_path,
                        lambda: self._process_fallback_retryable(
                            session_id, f"submit 意外异常兜底: {str(e)[:300]}",
                            self._clock()),
                    )
            except Exception:  # noqa: BLE001 — 入队自身失败：仅 WARN 即止
                return "error"

    def _submit_locked(self, session_id: str,
                       verdict: list[int | None]) -> str:
        """flock 持有下的投递主链路：先抽干到期重试（事件驱动消费；含
        daemon 重启恢复消费），再投递新会话——旧账不挤占新投递的同步等待
        预算（抽干有 drain_limit 上界）。

        判定退出码写入随调用传入的 ``verdict`` 槽位（per-call 局部值，
        code-review item b39ebecae50a）：submit 异常兜底读同一槽位，不经
        实例共享字段跨临界区传递。"""
        self._drain_due_entries(self._clock())
        exit_code, detail = self._invoke_helper(session_id)
        # 新会话处置时刻基准（code-review item ec04202d312c）：helper 阻塞
        # 调用（单次至多 timeout+子进程宽限，drain 阶段或可连续多条）返回
        # 后重取时钟——enqueued_at/退避/放弃判定按处置真实时刻记账，不复用
        # 调用前时刻（缺省阈值下影响仅为记账轻微前移；drain_limit 调大或
        # helper 频繁逼近超时下误差随条目数累积）。
        now = self._clock()
        # 判定落定即写入槽位：后续收尾写盘（_drop_entry / _process_retryable）
        # 失败冲出到 submit 兜底时，据此绕开可重试入队分支。
        verdict[0] = exit_code
        if exit_code == EXIT_OK:
            # 成功（含已归档幂等）：清队列同 id 残留条目（若有）。
            self._drop_entry(session_id)
            return "archived"
        if exit_code == EXIT_FATAL:
            self._drop_entry(session_id)
            self._logger.warning(
                "dsh_session_tidy",
                f"会话 {session_id} 归档致命失败（不入队）：{detail[:200]}",
            )
            return "fatal"
        return self._process_retryable(session_id, detail, now)

    def _drop_entry(self, session_id: str) -> None:
        """移除同 id 队列条目（成功/致命后的队列卫生；文件缺失视为无队列）。"""
        entries = self._load_entries()
        if entries is None:
            return  # 读失败（33c2bf3c7ef8）：放弃本轮队列卫生写回
        remaining = [e for e in entries if e.get("session_id") != session_id]
        if len(remaining) != len(entries):
            self._save_entries(remaining)

    def pending_count(self) -> int:
        """队列现存条目数（观测面；读失败按 0 降级）。"""
        try:
            with self._lock:
                entries = self._load_entries()
                return len(entries) if entries is not None else 0
        except Exception:  # noqa: BLE001
            return 0
