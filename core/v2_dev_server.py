"""
v2_dev_server.py — per-run 隔离测试服务生命周期管理（add-worktree-test-server）。

框架在派发 implementer/verifier 进入 worktree 前，于 worktree 内启动专属测试
服务（dev-server.mjs）：静态资源由 worktree 副本提供，后端 API/SSE 反代至主
服务 8787。端口按确定性策略分配（V2_TEST_PORT_BASE + run序号 mod 区间），冲突
重试；run 终态后框架回收进程。

本模块只负责：端口分配、dev-server.mjs 子进程启停、V2_BASE_URL 注入值计算、
遗留进程清扫（daemon 启动时）。dev-server.mjs 自身实现见 tests/v2/dev-server.mjs。
"""

import json
import logging
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.admin_store import fsync_parent_dir
from core.proc_utils import (
    find_free_port,
    guard_killpg,
    is_claude_process,
    pid_alive_stat,
    proc_start_ticks,
)
from core.platform import api as pal

# ── 端口分配（design D3）──────────────────────────────────────────────
# 确定性端口段：V2_TEST_PORT_BASE 起、连续 V2_TEST_PORT_RANGE 个高位端口。
# 主服务 8787 与常见服务不在该段内；并发运行（并行度 2，预留余量取 20）不冲突。
V2_TEST_PORT_BASE = 19000
V2_TEST_PORT_RANGE = 20

# 子进程命令行标记（D2 清扫依据）：daemon 重启时扫 pgrep 该字面量识别遗留 dev-server。
V2_DEV_SERVER_MARKER = "fenix-v2-dev-server"

# start 的就绪判定窗口（秒，code-review item 76b1c9ed20c1）：_wait_ready 轮询
# 上限。正常负载下余量充足、不放宽（改超时数值属启动时序调整，非本条目范围）；
# 提为常量供就绪超时错误文案引用同一语义值，便于排障按因识别。
V2_READY_TIMEOUT_SECONDS = 5.0

# 端口抢注（身份不符）有界重试次数（code-review item e2e26c2a1a66）：start()
# 检出端口被抢注后换 run_seq+offset 重新 allocate_port 并重启 dev-server 的
# 最大重试轮数（总尝试 = 1 + 此值）。就绪超时不重试，仍按启动失败上抛。
V2_PORT_CONFLICT_RETRIES = 2

# stderr 取证尾部读取上限（字节，code-review item 2a28d6907c79）：够容纳
# 启动即崩类证据（缺依赖栈/参数解析报错输出通常 <2KB），又不至于把失败
# 错误信息撑爆。
V2_STDERR_TAIL_MAX_BYTES = 4096

# stderr 捕获内存缓冲上限（字节，fix 35fc46b19bb4）：drain 线程只保留末尾
# 这么多，stderr 写入量与磁盘/内存占用解耦（dev-server 对每个代理失败请求
# 都写一行 stderr，长生命周期 run 的原 TemporaryFile 形态无上限增长）。
# 64KB 足够容纳启动即崩栈 + 千级代理失败行；取证消费侧仍只取尾部
# V2_STDERR_TAIL_MAX_BYTES。
V2_STDERR_CAPTURE_BUFFER_MAX_BYTES = 64 * 1024

# 不可归因进程记账（fix-v2-devserver-fallback-attribution 2.1）：daemon 进程内
# 状态，重启即失、不持久化——重启后按新进程重放一次首见告警，可接受（重启
# 场景由 reconcile_v2_servers 启动对账兜底）。结构 {pid: 累计扫描见次}：首见
# WARNING 一次，后续静默计数——杜绝同 pid 每个清扫周期（600s）刷一条告警
# （2026-10-02/03 双 daemon 主机同 pid 207 条告警的刷屏形态）。
_unattributed_seen: Dict[int, int] = {}
_unattributed_lock = threading.Lock()


class V2DevServerError(Exception):
    """dev-server 启动/重试耗尽失败。"""


def _dev_server_script() -> Path:
    """dev-server.mjs 绝对路径（tests/v2/dev-server.mjs）。"""
    # 本文件位于 core/，相对上一层 tests/v2/dev-server.mjs
    return Path(__file__).absolute().parent.parent / "tests" / "v2" / "dev-server.mjs"


# 脚本存在性提前探测（code-review item 76b47354cd89）：定位依赖仓库 checkout
# 布局（core 运行时引用 tests/ 夹具目录），site-packages 安装或 tests 裁剪
# 形态下缺失。此前只在 start() 运行期抛 V2DevServerError、能力整体不可用且
# 无预兆——模块加载期显式校验一次并 WARNING 留痕（对齐 proc_utils/config 的
# 模块级 logging 先例），把故障暴露提前到进程启动期；checkout 形态静默无感。
_logger = logging.getLogger("fenixd.v2_dev_server")
_dev_server_script_path = _dev_server_script()
if not _dev_server_script_path.is_file():
    _logger.warning(
        "v2 dev-server script missing: %s — V2 per-run test server will fail "
        "at start() (non-checkout layout or trimmed tests/)",
        _dev_server_script_path,
    )


def _node_bin() -> str:
    """返回 node 可执行文件路径：优先 PATH 中 node，无则回退常见绝对路径。"""
    import shutil

    found = shutil.which("node")
    if found:
        return found
    for cand in ("/usr/bin/node", "/usr/local/bin/node"):
        if Path(cand).exists():
            return cand
    return "node"


def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """TCP 探测端口是否可监听（被占用则 listen 失败）。

    design D5：bind 前设置 SO_REUSEADDR，消除 TIME_WAIT 状态（对端关闭后
    残留等待复用的半开连接）造成的假性占用——否则短轮换的后端会把刚关的
    端口误判为被占、确定性端口段在事故后持续空转。
    """
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def allocate_port(
    run_seq: int,
    used_ports: Optional[set] = None,
    max_retries: int = V2_TEST_PORT_RANGE,
    logger=None,
) -> int:
    """按确定性策略分配一个空闲端口（design D3）。

    Args:
        run_seq: 运行序号（单调递增），决定首选端口；并发运行传入不同序号自然分散。
        used_ports: 本进程已分配、尚在使用的端口集合（避免同 daemon 内重复分配）。
        max_retries: 冲突时向后尝试的最大端口数（默认覆盖整个端口段）。
        logger: 可选日志器（含 info/warning/error）。

    Returns: 空闲端口号。

    design D5：端口段（19000-19019）全部被真实 listener 占满时**不再抛
    V2DevServerError 终止验证**，改为回退系统临时端口（find_free_port）并
    WARNING 留痕。宁用随机端口也绝不静默回退 8787 主树常驻实例——那是
    09-05 已实证的「旧码污染验证」形态。
    """
    used_ports = used_ports or set()
    for offset in range(max_retries):
        port = V2_TEST_PORT_BASE + ((run_seq + offset) % V2_TEST_PORT_RANGE)
        if port in used_ports:
            continue
        if _port_in_use(port):
            continue
        return port
    try:
        fallback = find_free_port()
    except OSError as e:
        # 临时端口申请极端情况下也可抛 OSError（如 fd 耗尽）；包装为契约异常，
        # 避免绕过 start() 声明的 V2DevServerError 契约直抛调用方。
        raise V2DevServerError(f"ephemeral port fallback failed: {e}") from e
    if logger:
        logger.warning(
            "v2_dev_server",
            f"V2 test port segment exhausted: base={V2_TEST_PORT_BASE} "
            f"range={V2_TEST_PORT_RANGE}, used={sorted(used_ports)} — "
            f"falling back to ephemeral port {fallback}. "
            f"既有拦截性回退已封死（绝不回退主树 8787）",
        )
    return fallback


class _StderrCapture:
    """dev-server stderr 有界内存捕获（PIPE + 后台 drain 线程 + 末尾环形缓冲）。

    fix 824ef64eef90：管道是消费性读取，父进程不再与子进程共享文件偏移，
    取证读不回退偏移、不会覆盖子进程尚未消费的写入（原 TemporaryFile 形态
    的 fd 经 dup 共享 OFD 偏移，读取窗口内的子进程 write 会落进被回退的
    偏移处覆盖既有取证内容）。
    fix 35fc46b19bb4：缓冲只保留末尾 V2_STDERR_CAPTURE_BUFFER_MAX_BYTES，
    stderr 写入量与磁盘占用解耦，长生命周期 run 不再无上限累积。
    """

    def __init__(self, stream, max_bytes: int = V2_STDERR_CAPTURE_BUFFER_MAX_BYTES):
        self._stream = stream
        self._max = max_bytes
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._drain, name="v2-stderr-drain", daemon=True
        )
        self._thread.start()

    def _drain(self) -> None:
        # read1 而非 read：read 会阻塞到凑满请求字节数或 EOF，stderr 输出
        # 稀疏时已写入的行会滞留在管道里进不了缓冲，取证窗口内读不到；
        # read1 有可用数据即返回（至多一次底层读），EOF（子进程退出/被杀）
        # 返回空终止循环。读异常（close 竞态等）按放弃增量取证处理。
        try:
            while True:
                chunk = self._stream.read1(4096)
                if not chunk:
                    break
                with self._lock:
                    self._buf.extend(chunk)
                    overflow = len(self._buf) - self._max
                    if overflow > 0:
                        del self._buf[:overflow]
        except (OSError, ValueError):
            pass

    def tail(self, max_bytes: int) -> str:
        """返回缓冲尾部至多 max_bytes 字节的解码文本；max_bytes <= 0 返回空串。

        守卫必须前置：负索引切片在 max_bytes=0 时因 -0 == 0 退化为 [0:]
        返回全量缓冲，会绕过本类的有界性设计。
        """
        if max_bytes <= 0:
            return ""
        with self._lock:
            data = bytes(self._buf[-max_bytes:])
        return data.decode("utf-8", errors="replace").strip()

    def close(self) -> None:
        # 先等 drain 退出、后关流：BufferedReader.close 需抢缓冲内部锁，与
        # 阻塞在 read1 的线程互锁（管道写端未关时 read1 不返回）——先 close
        # 后 join 的旧序在子进程仍持写端时会把主线程永久挂死（实测回归）。
        # 正常收尾路径 _kill 已先终止进程组，EOF 让 read1 立即返回、join
        # 毫秒级成功；join 超时（进程未被杀死的极端路径）则放弃关流——fd
        # 随 daemon 线程在进程收尾时一并消亡，不阻塞主线程。
        self._thread.join(timeout=1.0)
        if self._thread.is_alive():
            return
        try:
            self._stream.close()
        except OSError:
            pass


def _read_stderr_tail(proc: subprocess.Popen) -> str:
    """读取 dev-server 子进程 stderr 捕获缓冲的尾部内容（无句柄/读失败返回空串）。

    句柄由 start() 创建（_StderrCapture：stderr=PIPE + drain 线程维护有界
    末尾缓冲），取证读从内存快照取尾部、不触碰共享偏移（fix 824ef64eef90）。
    仅在失败路径、_kill 关闭句柄之前调用。
    """
    cap = getattr(proc, "_v2_stderr_capture", None)
    if cap is None:
        return ""
    try:
        return cap.tail(V2_STDERR_TAIL_MAX_BYTES)
    except (OSError, ValueError):
        return ""


def _close_stderr_capture(proc: subprocess.Popen) -> None:
    """关闭并摘除子进程的 stderr 捕获句柄（关管道读端 + 收停 drain 线程）。

    _kill/stop 即 dev-server 生命周期终点；对无取证句柄的进程（测试替身、
    外部 spawn 形态）幂等无操作。
    """
    cap = getattr(proc, "_v2_stderr_capture", None)
    if cap is None:
        return
    try:
        cap.close()
    except OSError:
        pass
    proc._v2_stderr_capture = None


def start(
    wt_path: Path, run_seq: int, used_ports: Optional[set] = None, logger=None
) -> Tuple[int, subprocess.Popen]:
    """在 worktree 内启动 dev-server.mjs，返回 (port, proc)。

    Args:
        wt_path: worktree 路径（静态根取 <wt_path>/core/dashboard/static）。
        run_seq: 运行序号，决定首选端口。
        used_ports: 本进程已占用端口集合（in/out：成功分配后写入）。
        logger: 可选日志器（含 info/warning/error）。

    Raises: V2DevServerError: 端口分配或启动失败。
    """
    static_root = Path(wt_path) / "core" / "dashboard" / "static"
    # 归因标记（fix-v2-devserver-fallback-attribution 1.1）：回退形态时置位，
    # 启动时追加到 argv 尾部（见下方回退分支与 cmd 组装处说明）。
    attribution_token: Optional[str] = None
    if not static_root.is_dir():
        # worktree 可能未含 core/dashboard/static：git 不携带构建产物目录，
        # 非框架目标项目（其仓库无 core/dashboard）的 worktree **常态**落此
        # 回退形态；回退主树静态根，保证服务能起，但失去 worktree 隔离意义
        # ——仅作兜底不阻断派发。
        wt_static_root = static_root
        static_root = Path(__file__).absolute().parent.parent / "core" / "dashboard" / "static"
        if not static_root.is_dir():
            # 两处静态根同时缺失（如非常规 checkout 布局）：把失败提前到启动期，
            # 避免服务对任意路径 404、报错推迟到验证场景阶段且与根因脱节。
            raise V2DevServerError(
                f"static root missing in both worktree ({wt_static_root}) "
                f"and main tree ({static_root})"
            )
        if logger:
            logger.warning(
                "v2_dev_server",
                f"worktree static root missing, fallback to main tree: {static_root}",
            )
        # argv 归因标记：回退后 static_root 指向主树（不含 worktree 路径），
        # argv 从此无法被孤儿清扫归因（_dev_server_worktree_root 判 None）→
        # 每 600s 周期性 skip WARNING（2026-10-02/03 potplayer-base 101 条误报
        # 的根因）。此处记下 worktree 侧静态根路径（<wt>/core/dashboard/static，
        # 与 static-root token 同形态），在 cmd 尾部追加，使既有归因/豁免逻辑
        # （_dev_server_worktree_root + _worktree_has_live_referencing_process）
        # 自然生效。
        attribution_token = str(wt_static_root)

    script = _dev_server_script()
    if not script.is_file():
        raise V2DevServerError(f"dev-server.mjs not found: {script}")

    env = dict(os.environ)
    # 先剥离环境中已有的 --max-old-space-size=... 片段再追加，确保内存钳制
    # 取本框架设定值（不依赖 node 对重复选项的取舍行为）。
    env["NODE_OPTIONS"] = (
        re.sub(r"--max-old-space-size=\S+", "", env.get("NODE_OPTIONS", ""))
        + " --max-old-space-size=256"
    ).strip()

    def _log(level, msg):
        if logger:
            getattr(logger, level)("v2_dev_server", msg)

    # 端口抢注有界重试（code-review item e2e26c2a1a66，模块 docstring「冲突
    # 重试」/design D5 语义落地）：allocate_port 的 bind 探测与 node 实际 bind
    # 之间存在竞窗，端口段 19000-19019 为全主机编译期常量、同主机多 daemon
    # （含不同项目）共用且各 daemon 的 run_seq 从同一初值起算，抢注可现实
    # 发生；检出后原样上抛会使唯一消费方（agent_runner.v2_server）仅 WARNING
    # 即放弃注入、测试回退主树 8787 旧码——正是 D5 明言避免的「旧码污染验证」。
    # 此处换 run_seq+offset 重新 allocate_port 并重启 dev-server（重试只包
    # 「身份不符/port conflict」分支；就绪超时维持启动失败上抛），重试耗尽才
    # 按 V2DevServerError 契约上抛。首试 offset=0 保持既有确定性端口序不变；
    # 每轮失败子进程均按 _kill 既有清理语义回收，不残留。
    for attempt in range(V2_PORT_CONFLICT_RETRIES + 1):
        try:
            # design D5：allocate_port 不再抛 V2DevServerError（耗尽回退临时端口）；
            # 保留防御性捕获，覆盖未来新增异常形态。
            port = allocate_port(run_seq + attempt, used_ports, logger=logger)
        except V2DevServerError as e:
            if logger:
                logger.error("v2_dev_server", f"port allocation failed: {e}")
            raise

        # 把标记字面量写入 argv，使 daemon 重启后 pgrep -f 能按完整命令行识别该子进程
        # （标记不写入 .mjs 源码，避免干扰脚本自身参数解析）。见 cleanup_orphans。
        cmd = [
            _node_bin(),
            str(script),
            str(static_root),
            str(port),
            V2_DEV_SERVER_MARKER,
        ]
        if attribution_token:
            # 回退形态归因标记（fix-v2-devserver-fallback-attribution 1.1）：MUST
            # 追加在**尾部**——dev-server.mjs 按位置读 argv[2]=static_root、
            # argv[3]=port（tests/v2/dev-server.mjs:25-26），前插会改变脚本语义；
            # 标记只供清扫 pgrep/argv 解析消费，node 自身不读它。追加不改变既有
            # pgrep 匹配模式（匹配键仍含 dev-server.mjs 路径与 marker 字面量）。
            cmd.append(attribution_token)

        # stderr 取证（code-review item 2a28d6907c79；有界化 fix 35fc46b19bb4 /
        # 偏移竞态 fix 824ef64eef90）：stderr 不再 DEVNULL 丢弃，改走 PIPE +
        # 后台 drain 线程维护「只保留末尾 V2_STDERR_CAPTURE_BUFFER_MAX_BYTES」
        # 的有界内存缓冲——管道消费性读取不与子进程共享文件偏移（原
        # TemporaryFile 形态的取证读回退共享偏移会覆盖子进程写入），且捕获
        # 不落磁盘、写入量与磁盘占用解耦（dev-server 对每个代理失败请求都写
        # 一行 stderr，长生命周期 run 不再无上限增长）。node 自身启动即崩
        # （缺依赖、脚本参数解析 exit(1)、模块不存在）不再只能呈现为就绪超时：
        # 失败上抛前取尾部若干字节拼入错误信息，供排障区分「冷启动慢于就绪
        # 窗口」与「脚本秒级崩溃」。父进程侧捕获随 _kill/stop 统一关闭
        # （_close_stderr_capture），失败/停止路径均无线程/句柄泄漏；正常运行
        # 期间捕获保持开启供失败取证。
        try:
            # design D2（进程组杀树）：start_new_session=True 使 dev-server 独立进程组
            # （setsid），停止时 killpg 杀整棵进程树，杜绝「只杀 shell 不杀孙进程」。
            proc = pal.spawn_detached(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=env,
                new_session=True,
                # 标记写入 argv[0] 不可靠；用 cwd + marker 文件不便，改由 pgrep 匹配
                # 完整 cmdline（含 "fenix-v2-dev-server" 字面量）。见 cleanup_orphans。
            )
        except OSError as e:
            # spawn/管道创建失败包装为契约异常（code-review item de943ea2ed26
            # 口径延续，fd 耗尽等同样命中此处）：避免裸 OSError 绕过 start()
            # 声明的 V2DevServerError 契约直抛调用方；proc 未建成，无子进程/
            # 句柄需要回收。
            raise V2DevServerError(f"failed to spawn dev-server: {e}") from e
        try:
            stderr_capture = _StderrCapture(proc.stderr)
        except Exception as e:
            # drain 线程启动失败（线程资源耗尽等极端场景）：回收已 spawn 的
            # 子进程（_kill 内含 _close_stderr_capture，此时捕获未挂、幂等无
            # 操作），避免进程活着持端口而捕获无人收尾，按契约上抛。
            # 捕获构造失败路径补关 stderr PIPE 读端（code-review item
            # 2b402ef75407）：_close_stderr_capture 对未挂接的捕获（cap 为
            # None）直接返回，proc.stderr 读端无人关闭——长生命周期 daemon
            # 内每次命中泄漏一个 fd 与一条未消费管道。此路径下 drain 线程未
            # 成功启动（start() 抛错即无线程阻塞在 read1），直接 close 无
            # BufferedReader 内部锁互锁风险；_kill 已终止进程组、写端关闭，
            # 收尾安全。
            _kill(proc)
            stderr_stream = getattr(proc, "stderr", None)
            if stderr_stream is not None:
                try:
                    stderr_stream.close()
                except OSError:
                    pass
            raise V2DevServerError(
                f"failed to start stderr capture for dev-server on "
                f"port {port}: {e}"
            ) from e
        proc._v2_stderr_capture = stderr_capture

        # 等待端口就绪（dev-server.mjs 监听后即写 "listening"；不读 stdout 时用探测）。
        # 连通成功后还须做实例身份收口：allocate_port 的 bind 探测与 node 实际 bind
        # 之间存在窗口，端口可能被他方进程抢注——node bind 失败（已退出或僵而未死）
        # 时 connect 握手由他方 listener 应答，仅凭连通会误判就绪、把验证流量打到
        # 异码服务上。同一 addr:port 的 LISTEN socket 唯一（node 未用 SO_REUSEPORT），
        # 核对端口 LISTEN inode 是否归属本进程 /proc/<pid>/fd 即可确定性判定应答者
        # 身份，取代「延迟数百毫秒再看存活」的时长启发式（进程存活≠端口归它）。
        try:
            ready = _wait_ready(port, timeout=V2_READY_TIMEOUT_SECONDS)
            # 身份收口仅在连通后执行（保持原 and 短路语义：超时路径不再核对端口归属）。
            served_by_self = _port_listened_by(port, proc) if ready else False
        except Exception as e:
            # 非预期异常兜底（code-review item 9d7dbce79d6d）：spawn 成功之后
            # 就绪探测/身份核对段的意外异常（如 fd 耗尽场景下 socket 创建抛
            # OSError）不得穿出 start()——否则已启动的 node 子进程继续持端口
            # 运行、stderr 取证捕获（PIPE 读端 + drain 线程）无人关闭。先取
            # stderr 尾部证据，再
            # 按既有清理语义 _kill(proc)（内含 _close_stderr_capture）回收，
            # 包装成 V2DevServerError 上抛，保证任何失败路径子进程与句柄都被
            # 回收、异常契约不被绕过（下方就绪超时/身份不符两条失败路径已
            # 各自完成回收与包装，不经此分支）。
            stderr_tail = _read_stderr_tail(proc)
            _kill(proc)
            msg = f"dev-server readiness probe failed on port {port}: {e}"
            if stderr_tail:
                msg += f"\nstderr tail:\n{stderr_tail}"
            raise V2DevServerError(msg) from e
        if ready and served_by_self:
            break
        # 失败归因二分（code-review item 76b1c9ed20c1）：就绪超时（高载下 node
        # 冷启动超窗）与端口身份不符（allocate_port bind 探测与 node 实际 bind
        # 之间被抢注 / proc 已退出）是两类现场，错误文案区分开供调用方/排障
        # 按因识别；就绪超时维持既有「回收子进程后按启动失败上抛」语义，身份
        # 不符回收后有界重试（item e2e26c2a1a66，见循环上方说明）。
        if not ready:
            # 失败取证（code-review item 2a28d6907c79）：_kill 会关闭 stderr 取证
            # 句柄，尾部内容须先取走——崩溃类现场（脚本秒级崩溃即退）的证据随
            # 错误信息上抛，不再只剩「readiness timeout」单一归因。
            stderr_tail = _read_stderr_tail(proc)
            _log(
                "error",
                f"dev-server on port {port} not ready within "
                f"{V2_READY_TIMEOUT_SECONDS:.0f}s, killing",
            )
            _kill(proc)
            msg = (
                f"dev-server on port {port} not ready within "
                f"{V2_READY_TIMEOUT_SECONDS:.0f}s (readiness timeout)"
            )
            if stderr_tail:
                msg += f"\nstderr tail:\n{stderr_tail}"
            raise V2DevServerError(msg)
        # 身份不符（端口被抢注）：回收本轮子进程（_kill 清理语义不变）后换端口
        # 重试；重试耗尽按原错误文案上抛，消费方捕获/降级形态不变。
        stderr_tail = _read_stderr_tail(proc)
        _kill(proc)
        if attempt < V2_PORT_CONFLICT_RETRIES:
            _log(
                "warning",
                f"dev-server on port {port} listened by another process, "
                f"retrying with next port "
                f"({attempt + 1}/{V2_PORT_CONFLICT_RETRIES})"
                + (f"\nstderr tail:\n{stderr_tail}" if stderr_tail else ""),
            )
            continue
        _log(
            "error",
            f"dev-server on port {port} ready but port not served by it, killing",
        )
        msg = (
            f"dev-server on port {port} listened by another process (port conflict)"
        )
        if stderr_tail:
            msg += f"\nstderr tail:\n{stderr_tail}"
        raise V2DevServerError(msg)

    if used_ports is not None:
        used_ports.add(port)
    _log("info", f"dev-server started pid={proc.pid} port={port} " f"static={static_root}")
    return port, proc


def _wait_ready(port: int, timeout: float = 5.0) -> bool:
    """轮询端口是否可连接（dev-server 监听成功即返回）。"""
    import socket

    # monotonic 而非墙钟：就绪窗口只关心流逝时长，NTP 阶跃回拨/前跳不应
    # 拉长或截短窗口（code-review item 1317dfa903dc）。
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        except OSError:
            # socket 创建失败（如 fd 耗尽，code-review item 9d7dbce79d6d）按
            # 本轮不可达计：继续轮询至超时，异常不穿出本函数——调用方按就绪
            # 超时既有失败路径统一回收子进程与取证句柄。
            time.sleep(0.1)
            continue
        s.settimeout(0.3)
        try:
            s.connect(("127.0.0.1", port))
            return True
        except OSError:
            time.sleep(0.1)
        finally:
            s.close()
    return False


def _listen_inode(port: int) -> List[str]:
    """取 port 当前全部 LISTEN socket 的 inode（/proc/net/tcp[6]；无则空表）。

    add-platform-abstraction 4.1：实现单源 pal.listen_inodes_for_port
    （2.1 自本函数逐字平移：收集全部 LISTEN 条目非首条、畸形行逐行跳过），
    本函数为薄委托，保留既有模块内调用点。
    """
    return pal.listen_inodes_for_port(port)


def _port_listened_by(port: int, proc: subprocess.Popen, timeout: float = 2.0) -> bool:
    """核对 port 上的 LISTEN socket 是否归属 proc（就绪判定的实例身份收口）。

    _wait_ready 只证明「有 listener 应答」；若 allocate_port 的 bind 探测与
    node 实际 bind 之间端口被抢注，应答者是他方进程、验证流量会打到异码服务。
    同一 addr:port 不可能存在两个 LISTEN（node 未用 SO_REUSEPORT），但 wildcard
    与具体地址可被不同进程同时 LISTEN 同一端口，故收集该端口全部 LISTEN
    inode 逐一与 proc 的 /proc/<pid>/fd 比对，任一命中即证明 proc 自身持有
    该端口 LISTEN socket（应答者含本实例），判定与进程退出时机无关。就绪即
    命中通常首轮通过；短暂重试仅覆盖 node 尚在 bind 的窗口与 procfs 目录
    整体不可读（单 fd 瞬时读取失败就地跳过、不弃本轮），proc 已退出（bind
    失败自灭）则立即判负。
    """
    # 同 _wait_ready：身份核对窗口用 monotonic，免受系统时钟跳变失真
    # （code-review item 1317dfa903dc）。
    deadline = time.monotonic() + timeout
    while True:
        if proc.poll() is not None:
            return False
        inodes = _listen_inode(port)
        if inodes:
            targets = {f"socket:[{inode}]" for inode in inodes}
            # 4.1：fd 扫描经 pal.proc_socket_links 单点（单 fd 在遍历间隙
            # 被对端关闭落 ENOENT 就地跳过、procfs 目录整体不可读 → None），
            # 「仅整体不可读才放弃本轮」的语义由 None 判定表达，命中即真。
            links = pal.proc_socket_links(proc.pid)
            if links is not None and not targets.isdisjoint(links):
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def _kill(proc: subprocess.Popen) -> None:
    """终止 dev-server 子进程（进程组 SIGTERM→等待→SIGKILL→单进程兜底）。

    design D2（进程组杀树）：dev-server spawn 于独立进程组（start_new_session），
    停止按 killpg 终止整棵进程树——shell/npm 包装形态下孙进程一并终止，杜绝
    「只杀 shell 不杀孙进程」。全程 try/except 包裹：进程恰好死亡引发
    ProcessLookupError 时按已终止处理（竞态安全）。
    """
    # stderr 取证捕获收尾（code-review item 2a28d6907c79）：kill/stop 即
    # dev-server 生命周期终点，父进程侧捕获（PIPE 读端 + drain 线程）在此
    # 统一关闭。收尾置于杀进程之后（finally）：先终止进程组让管道写端关闭，
    # drain 线程 read1 收到 EOF 退出后流关闭才无锁竞争（捕获若在杀进程前
    # 关闭，BufferedReader.close 与阻塞在 read1 的线程互锁，主线程永久挂死
    # ——实测回归，fix 824ef64eef90 引入形态）。就绪超时/端口冲突等失败
    # 路径已在调用 _kill 前取走尾部内容拼入错误信息（内存快照，与关闭序
    # 无关）。
    if proc.poll() is not None:
        # 已终止：管道 EOF 已送达，drain 线程已退，直接收尾。
        # 组级 SIGKILL 收尾（与存活路径/_kill_pids 口径对称，code-review
        # item 44f20eb5e9c4）：组长自灭≠组清算完毕，忽略 SIGTERM 的组员
        # 可能残留为孤儿组。pgid 直取 proc.pid（spawn 侧 start_new_session
        # 下 pgid==pid，kill_tree 契约的直传型形态）——组长已被 reap，
        # 存活路径的 os.getpgid 解析在此必得 ProcessLookupError 不可复用。
        # 组已空（无孤儿）按已清算静默处理（守卫对 ESRCH/自身组/非正
        # pgid 返回 False 不抛），不改变既有语义。
        guard_killpg(
            proc.pid, signal.SIGKILL, caller="v2_dev_server._kill", resolve=False
        )
        _close_stderr_capture(proc)
        return
    pid = proc.pid
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = None
    try:
        # 1) 进程组 SIGTERM → 等待退出
        if pgid is not None:
            # 击杀最后一跳经自保护守卫（add-killpg-self-guard）：pgid 已解析直传；
            # 守卫拒绝（自身组/非正 pgid）与组已不存在同样静默，序列语义不变。
            guard_killpg(pgid, signal.SIGTERM, caller="v2_dev_server._kill", resolve=False)
            try:
                proc.wait(timeout=5)
                # 组长虽按时退出，组内仍可能有忽略 SIGTERM 的组员（shell/npm 包装
                # 链形态），返回前对进程组补一次 SIGKILL 收尾，确保「杀整棵树」
                # 成立；组已空（全员随 SIGTERM 退出）按已清算静默处理（守卫对
                # ESRCH/自身组/非正 pgid 返回 False 不抛）。
                guard_killpg(pgid, signal.SIGKILL, caller="v2_dev_server._kill", resolve=False)
                return
            except subprocess.TimeoutExpired:
                pass
            except OSError:
                pass
        # 2) 进程组 SIGKILL → 等待退出（宽限期后仍无响应的残留强制终止）
        if pgid is not None:
            guard_killpg(pgid, signal.SIGKILL, caller="v2_dev_server._kill", resolve=False)
            try:
                proc.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
            except OSError:
                return
        # 3) 单进程兜底（进程组判定失败或极端未退净）
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                # SIGKILL 命中后收尾 wait()：否则子进程残留僵尸态，直至下一次
                # spawn 才被 subprocess 的 _active 机制顺带回收。
                try:
                    proc.wait(timeout=1)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            except OSError:
                pass
    finally:
        _close_stderr_capture(proc)


def stop(
    proc: subprocess.Popen,
    port: Optional[int] = None,
    used_ports: Optional[set] = None,
    logger=None,
) -> None:
    """回收一个 dev-server 进程并释放端口（D2 终态回收）。"""
    _kill(proc)
    if port is not None and used_ports is not None:
        used_ports.discard(port)
    if logger:
        logger.info("v2_dev_server", f"dev-server stopped pid={proc.pid} port={port}")


def base_url(port: int) -> str:
    """构造注入 agent 运行环境的 V2_BASE_URL。"""
    return f"http://127.0.0.1:{port}"


def _pgrep_dev_servers(pattern: str) -> list:
    """pgrep -f 匹配 cmdline，返回 PID 列表（pgrep 不可用/超时返回空）。"""
    # [fenix-ignore:e2a83fea7d79] 有意不加防护/可观测：pgrep -f 匹配 marker 字面量的
    # 命中数受 dev-server 实际数量约束（个位数），无超大输出风险；pgrep 缺失
    # 被吞为空列表与 docstring 声明的降级口径一致（清扫能力静默退化），不值得
    # 为其新增按进程生命周期去重的告警面（code-review e2a83fea7d79 判 not_worth_fixing）
    try:
        res = subprocess.run(
            ["pgrep", "-f", pattern],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (subprocess.SubprocessError, OSError):
        return []
    if res.returncode != 0 or not res.stdout.strip():
        return []
    return [int(s) for s in res.stdout.split() if s.strip().isdigit()]


def _pid_alive(pid: int) -> bool:
    """进程是否仍存活（/proc 条目存在且非僵尸态；Z 态视同已终止）。

    孤儿 dev-server 的父进程（已死 daemon 的 shell 链）可能不收尸，/proc
    条目以 Z 态残留，须按已终止计，否则误补 SIGKILL 且漏计清理数。

    /proc stat 解析与判定上移 core.proc_utils 单点（consistency：三处探针
    助手收敛），zombie_is_dead=True 显式选择本模块的 Z=死口径。
    """
    return pid_alive_stat(pid, zombie_is_dead=True)


def _pid_recently_started(pid: int, grace_seconds: float = 60.0) -> bool:
    """进程启动时刻距现在是否不足 grace_seconds（/proc 目录 mtime 作近似）。

    Linux /proc/<pid> 目录的 mtime 即该 PID 当前进程的创建时刻，可作启动
    时刻近似（秒级误差可接受）；读取失败（进程已消失等）按不豁免计。
    """
    # 4.1：目录 mtime 经 pal.proc_dir_mtime 单点（读不到 → None 按不豁免计）
    started_at = pal.proc_dir_mtime(pid)
    if started_at is None:
        return False
    return (time.time() - started_at) < grace_seconds


def _pid_cwd(pid: int) -> Optional[Path]:
    """读取 /proc/<pid>/cwd 符号链接目标（读取失败/进程已消亡返回 None）。

    4.1：经 pal.readlink_cwd 单点（空串＝僵尸态原样返回不折算，Path("")
    形态与原 readlink 直读一致）。
    """
    target = pal.readlink_cwd(pid)
    return None if target is None else Path(target)


def _kill_pids(pids: list, logger=None) -> int:
    """对 PID 列表逐个 SIGTERM，短暂轮询 /proc 确认退出，仍存活补 SIGKILL。

    与 _kill 同走信号直发、不经外部 kill 二进制（其缺失会使清扫静默退化
    为空操作）；同守 D2 进程组杀树纪律——pgrep 命中的可能是 shell/npm 包装
    链形态的组长，单 pid 直发杀掉包装 shell 后 node 孙进程仍存活，故先取
    pgid 按组发信号整树终止，取组失败（恰已亡/权限不足）退回单 pid 直发。
    返回确认已终止的进程数（单个 pid 操作失败——权限
    不足/竞态消失——按未终止计，忽略继续）。等待有界：SIGTERM 后至多 ~2s、
    SIGKILL 后至多 ~1s，不阻塞调用方（启动清扫/周期清扫均可容忍秒级）。
    """
    killed = 0
    for pid in pids:
        try:
            pgid = os.getpgid(pid)
        except ProcessLookupError:
            continue  # 恰已退出（竞态），按未终止计
        except (PermissionError, OSError):
            pgid = None  # 取组失败：退回单 pid 直发（同 _kill 兜底口径）
        try:
            if pgid is not None:
                # 自保护守卫（add-killpg-self-guard）：拒绝（自身组/非正 pgid）
                # 与组已不存在同样按竞态消失计，不得降级单 pid 直发（os.kill(0)
                # 经折算同为调用者自身组广播）。
                if not guard_killpg(
                    pgid, signal.SIGTERM, caller="v2_dev_server._kill_pids", resolve=False
                ):
                    continue
            else:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue  # 恰已退出（竞态），按未终止计
        except OSError as e:
            if logger:
                logger.warning(
                    "v2_dev_server",
                    f"orphan sweep: SIGTERM pid={pid} failed ({e}) — skipped",
                )
            continue
        for _ in range(20):  # ~2s 上限等待 SIGTERM 生效
            if not _pid_alive(pid):
                break
            time.sleep(0.1)
        else:  # 仍存活（如 node 卡死不响应 SIGTERM）→ SIGKILL 兜底
            try:
                if pgid is not None:
                    if not guard_killpg(
                        pgid, signal.SIGKILL, caller="v2_dev_server._kill_pids", resolve=False
                    ):
                        continue
                else:
                    os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass  # 竞态消失/权限不足，交由末尾 _pid_alive 判定
            for _ in range(10):  # ~1s 上限等待 SIGKILL 生效
                if not _pid_alive(pid):
                    break
                time.sleep(0.1)
        # 组级 SIGKILL 收尾（与 _kill 的收尾口径对称，0b5d32a67584）：组长
        # （受检 pid）消亡≠组清算完毕——忽略 SIGTERM 的组员（node 卡死的
        # 孙进程形态）会残留为孤儿，无条件对已解析 pgid 补一次 SIGKILL；
        # 组已空（全员随 SIGTERM 退出）按已清算静默处理（守卫对 ESRCH/
        # 自身组/非正 pgid 返回 False 不抛）。pgid 解析失败的单 pid 直发
        # 路径无组可补。
        if pgid is not None:
            guard_killpg(
                pgid, signal.SIGKILL, caller="v2_dev_server._kill_pids", resolve=False
            )
        if not _pid_alive(pid):
            killed += 1
    return killed


def _worktree_base_seg(worktree_base) -> str:
    """argv 归属判定段名：调用方传入的 worktree.base_dir 末段目录名。

    base_dir 是可配置项（fenixd.py 构造 WorktreeManager 时经
    ConfigLoader.get(config, "worktree.base_dir", ".claude/worktrees") 读取），
    归属解析与 pgrep 模式不得硬编码「worktrees」段名（code-review item
    e2e0562e6e09）：用户把 base_dir 配成不含 worktrees 段的目录（如
    .claude/wt）后，硬编码形态会使本项目 dev-server 的 argv 归属恒返回
    None，周期清扫退化为「不可归因记账、永不清扫」且告警文案带偏排障方向。
    段名取末段目录名动态构造；base_dir 退化成根路径等末段为空的形态时回退
    缺省段名 worktrees（即缺省 base_dir 末段，既有调用/测试形态兼容）。
    """
    seg = Path(worktree_base).name if worktree_base is not None else ""
    return seg or "worktrees"


def _dev_server_worktree_root(tokens: list, worktree_base=None) -> Optional[Path]:
    """从 dev-server argv 解析其归属 worktree 根；不携带 worktree 路径返回 None。

    argv 形如 ``[node, dev-server.mjs, <wt>/core/dashboard/static, <port>, ...]``。
    以静态根 token（含 ``/core/dashboard/static`` 尾缀）为**权威归属**：脚本自身
    路径在框架运行于 worktree 内时（本仓库以 worktree 为开发态时）同样含
    归属段（``/<base_seg>/``），若按首个命中会误把脚本路径解析为归属 worktree。

    归属段名按 worktree_base（worktree.base_dir，可配置项）末段动态构造
    （e2e0562e6e09），未传默认 worktrees（缺省 base_dir 末段）。

    取**末个**命中而非首个（fix-v2-devserver-fallback-attribution 1.1）：回退
    形态会在 argv 尾部追加归属标记 token（<wt>/core/dashboard/static）；框架
    自身运行于 worktree（开发态）时，回退用的主树静态根 token 同样含
    归属段且位置在前——归属语义必须让位于显式追加的标记 token（它承载
    run 的真实归属 worktree，而非被服务静态内容的来源）。常态形态只有静态根
    一个命中 token，末个==首个，行为不变；token 内多段归属段仍按
    rsplit 末段归属（下方注释，回归守卫不变）。
    """
    seg = _worktree_base_seg(worktree_base)
    sep = f"/{seg}/"
    found = None
    for t in tokens:
        if not t.startswith("/") or "/core/dashboard/static" not in t:
            continue
        if sep not in t:
            continue
        # rsplit 取末段（修复验证轮 BUG）：框架 worktree 内跑 pytest 时
        # basetemp 位于 <framework-wt>/.fenix/pytest-basetemp，测试 worktree
        # 的静态根路径含两段归属段（框架段 + 测试段），split 取首段会
        # 把归属误判为框架 worktree 自身（其含存活 claude 进程 → 误豁免，
        # 孤儿判定落空）。worktree 名以路径末段为准。
        prefix, rest = t.rsplit(sep, 1)
        wt_name = rest.split("/", 1)[0]
        if wt_name:
            found = Path(prefix) / seg / wt_name
    return found


def _worktree_has_live_referencing_process(wt_root: Path, exclude_pid: int,
                                           worktree_base=None) -> bool:
    """进程表中是否存在（除 dev-server 自身外）引用该 worktree 的**存活进程**。

    argv 维度：attempt 的 claude 进程经 --add-dir 引用 worktree 目录，cmdline
    携带路径 token；dev-server 自身 cmdline 也含该路径，需排除，否则永远
    「存活」。pgrep 匹配段名按 worktree_base（worktree.base_dir，可配置项）
    末段动态构造（e2e0562e6e09），未传默认 worktrees（缺省 base_dir 末段）——
    base_dir 配成不含 worktrees 段的目录时硬编码段名会使 argv 维度豁免整体
    失配（cwd 维度与登记对账仍兜底）。

    cwd 维度（code-review item 9cf345f60aee）：dsh 通道 agent 的 argv 仅含
    dsh/--profile/--patch/--json，worktree 只落在 cwd、cmdline 不含路径
    token，argv 维度探测结构性落空——在服 run 的 dev-server 会被误判孤儿
    遭周期清扫/reconcile 击杀（V2_BASE_URL 悬挂）。故补 /proc/<pid>/cwd ==
    wt_root 判定，使豁免判据与 harness 的 argv 形态解耦（claude 经
    --add-dir、dsh 经 cwd，形态随 harness 漂移，argv 识别名集合不可依赖）。

    design D4（豁免过滤修复）：argv 维度的有效豁免**必须**以 agent 可执行名
    为锚——否则同一 worktree 的两个孤儿 dev-server 互为"存活引用"互相豁免、
    永不清扫（09-04/05 事故根因之一）。cwd 维度无此隐患：dev-server 的 cwd
    继承 daemon（项目根）而非 worktree，同 wt 孤儿互不构成 cwd 引用，D4
    防线仍成立；与 worktree_manager._worktree_has_live_process 的 argv 维度
    同判定。
    """
    # 尾边界防串扰：pgrep -f 按子串 ERE 匹配，worktree 名 foo 会连引用
    # worktrees/foo-bar 的进程一并命中（跨 worktree 误豁免）；须后随
    # /、空白或行尾才算引用本 worktree。名含正则元字符时 re.escape
    # 免被当作模式语法解释。pgrep 调用与解析复用 _pgrep_dev_servers
    # （pgrep 不可用/超时/无命中返回空列表 → any 恒 False，与原内联
    # 实现的错误语义等价）。
    # [fenix-ignore:d60a0053fec3] 裸 name 匹配系有意取舍：全路径收窄（re.escape(str(wt_root))）与豁免替身的裸 token 契约冲突，且引用 argv 路径形态漂移时豁免落空＝误杀在服 run，代价高于本条 info 级漏清（ppid 自灭兜底仍在）。
    pids = _pgrep_dev_servers(
        rf"{re.escape(_worktree_base_seg(worktree_base))}/"
        rf"{re.escape(wt_root.name)}(/|[[:space:]]|$)"
    )
    if any(
        pid != exclude_pid and is_claude_process(str(pid)) for pid in pids
    ):
        return True
    # cwd 维度扫描（harness 无关）：cwd 直接落在该 worktree 的存活进程即归属
    # 引用，不再锚可执行名。方向性取舍：旁观进程（人工 shell 停在 wt 内）
    # 命中造成的是漏清一轮，远低于误杀在服 run（V2_BASE_URL 悬挂、验证伪
    # 失败）；僵尸态按已亡不计（_pid_alive 口径）。realpath 兜底：argv token
    # 可经未解析软链（tmp 软链等），内核 cwd 恒为解析后路径，直接相等失配
    # 时按归一路径再比对一次，防维度结构性落空。
    wt_real = os.path.realpath(wt_root)
    # 4.1：成员枚举经 pal.proc_pids 单点（业务代码零 /proc 字面量；win32
    # 后端 psutil 枚举、cwd 探针 procfs 形态恒 None，循环空转同归 False）。
    # OSError 降级方向保持既有 return False（procfs 不可用按无 cwd 引用计，
    # 交 argv 维度与登记对账兜底）。
    try:
        proc_ids = pal.proc_pids()
    except OSError:
        return False
    for name in proc_ids:
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == exclude_pid or not _pid_alive(pid):
            continue
        cwd = _pid_cwd(pid)
        if cwd is not None and (
            cwd == wt_root or os.path.realpath(cwd) == wt_real
        ):
            return True
    return False


def _argv_touches_worktree_base(tokens: list, worktree_base: Path) -> bool:
    """argv 是否携带本项目 worktree 基路径的绝对路径 token（项目收窄判据）。

    整路径前缀匹配（非裸子串，避免同主机相似路径误命中）：正常形态
    dev-server 的 static-root token 与回退形态追加的归因标记 token 均携带
    ``<worktree_base>/`` 前缀。两者皆无（旧版回退形态存量进程/他项目进程）
    判 False 进收窄分支；其中本项目旧版存量（静态根剥壳恰等 project_root）
    经收窄分支内放行窄门进记账（code-review 79b340f2bcd9，见
    _dev_server_orphan_pids），他项目进程维持不记账不告警不清扫。
    """
    prefix = str(worktree_base).rstrip("/") + "/"
    return any(t.startswith(prefix) for t in tokens if t.startswith("/"))


def _argv_is_own_fallback_static_root(tokens: list, project_root) -> bool:
    """argv 静态根 token 剥壳后是否恰为本项目根（旧版回退形态存量判据）。

    旧版主树静态根回退形态 argv 携带 ``<PROJECT_ROOT>/core/dashboard/static``
    token、无 ``<worktree_base>/`` 前缀 token，被 2.1 项目收窄分支吞掉。本判据
    从 argv 侧剥去静态根尾缀还原其归属根，与调用方显式传入的 project_root 做
    realpath 精确等值比对（非前缀包含——嵌套项目/他项目根被精确排除，不引入
    误记账）。project_root 未传入（既有调用/测试形态）恒 False，收窄口径不变。
    """
    if project_root is None:
        return False
    suffix = "/core/dashboard/static"
    want = os.path.realpath(str(project_root))
    return any(
        t.startswith("/") and t.endswith(suffix)
        and os.path.realpath(t[: -len(suffix)]) == want
        for t in tokens
    )


def _is_dev_server_argv(tokens: list) -> bool:
    """argv 是否为本框架 node 起停形态（marker 裸子串命中的旁观进程过滤）。

    dev-server 由本模块以 ``node <dev-server.mjs> ...`` 起停；pgrep -f 按
    marker 裸子串匹配全系统 cmdline，排障类命令（grep/tail 的参数同时含
    marker 字面量与 worktree 静态根路径）会被收进候选，若放行会被归因/
    归属判定收进孤儿分类遭误杀。argv[0] 非 node、或 node 后既非脚本路径也
    非选项的命中不是本框架起停的 dev-server，直接排除：
    - 常态/回退形态 ``[node, <script>, <static_root>, <port>, marker, ...]``：
      argv[1] 即脚本路径（脚本路径只比对文件名，跨 worktree 形态同样命中）；
    - node 选项形态（-c/--inspect 等）：argv[1] 以 ``-`` 开头。
    """
    if len(tokens) < 2 or Path(tokens[0]).name != "node":
        return False
    second = tokens[1]
    return second.startswith("-") or Path(second).name == _dev_server_script().name


def _dev_server_orphan_pids(logger=None, worktree_base=None,
                            project_root=None) -> list:
    """识别孤儿 dev-server PID：worktree 已消失，或无任何存活进程归属。

    背景（admin 处置 v2-alerts-activities）：孤儿 dev-server 的 argv 残留已删除
    worktree 的路径，被 worktree_manager 的 pgrep 存活探测误判为持锁 attempt
    → spec 锁永不释放 → 派发滞留（dispatch_stalled）。反向缺陷同样要防：
    无差别按标记清理会误杀 daemon 重启时仍在服务的活跃 run dev-server。
    故以「worktree 存在 且 有存活归属进程」为豁免条件，两条都检查。
    另设启动宽限豁免：启动不足 60s 的 dev-server 本轮一律跳过（派发先启
    dev-server、再 spawn claude 的秒级窗口内归属探测必然落空，防周期清扫
    TOCTOU 误杀在服 run）。

    fix-v2-devserver-fallback-attribution：worktree_base 传入时扫描面按项目
    收窄（2.1）——argv 不携带本项目 worktree 基路径的进程不记账不告警不清扫
    （双 daemon 主机各管各的，不互刷）；不可归因进程（旧版回退形态存量）按
    pid 记账，首见告警一次、后续静默计数（2.1），处置以「无引用进程」为前提
    （2.2 文案联动），不按裸存活时长自动 kill。收窄与记账承诺的交汇
    （code-review 79b340f2bcd9）：旧版存量 argv 只携带
    ``<PROJECT_ROOT>/core/dashboard/static``、无 worktree 基路径 token，单按
    2.1 收窄会被吞掉（零记账零告警，与本段前述记账承诺矛盾）——project_root
    显式传入时，静态根剥壳恰等本项目根的进程放行进记账分支（仅记账告警、
    仍不清扫，精确等值排除他项目/嵌套项目，不引入误记账）；未传则维持
    纯 worktree_base 收窄口径（旧版存量同被吞掉）。

    Args:
        worktree_base: 本项目 worktree 基目录（2.1 项目收窄判据，语义见上方
            fix-v2-devserver-fallback-attribution 段）；None 保持全局扫描
            （既有调用/测试形态兼容）。
        project_root: 本项目根（旧版回退形态存量放行判据）。传入且进程 argv
            静态根剥壳恰等该根时，即使 argv 不携带 worktree 基路径也放行进
            下方「不可归因」记账分支（首见告警一次、后续静默计数、不清扫）；
            None 不放行（既有调用/测试形态兼容）。
    """
    out = []
    seen_unattributed = set()
    for pid in _pgrep_dev_servers(V2_DEV_SERVER_MARKER):
        # 4.1：cmdline 经 pal.cmdline_argv 单点（NUL 切分 + replace 解码 +
        # 空段丢弃，读不到 → None 按不可归因跳过）
        tokens = pal.cmdline_argv(int(pid))
        if tokens is None:
            continue
        if not _is_dev_server_argv(tokens):
            # marker 裸子串 pgrep 会命中 cmdline 恰携带 marker 字面量与
            # worktree 静态根路径的旁观进程（code-review item 0eb953af2d11，
            # 排障类 grep/tail 参数形态）：非 node 起停形态不是本框架的
            # dev-server，不记账不告警不清扫——放行会被下方归因/归属判定
            # 收进孤儿分类，cleanup_orphans 对无关进程组发 SIGTERM/SIGKILL。
            continue
        if worktree_base is not None and not _argv_touches_worktree_base(
            tokens, Path(worktree_base)
        ):
            # 扫描面按项目收窄（fix-v2-devserver-fallback-attribution 2.1）：
            # pgrep -f 全局匹配会命中同主机其他项目 daemon 的 dev-server，同
            # pid 在两份日志各刷一条（2026-10-02/03 双 daemon 207 条告警）。
            # 他项目进程不记账、不告警、不清扫——归属与豁免判据（worktree
            # 基路径、存活 claude 引用）本就以本项目为界，越界判定无意义。
            # 放行窄门（code-review 79b340f2bcd9）：旧版主树静态根回退形态
            # 存量 argv 无 worktree 基路径 token，纯收窄口径会把它一并吞掉
            # （零记账零告警，与函数头记账承诺矛盾）；project_root 传入时对
            # 「静态根剥壳恰等本项目根」的进程放行——放行后走下方 wt_root
            # 归因判定，旧版存量无 /worktrees/ token 落「不可归因」记账分支
            # （仅记账告警、仍不清扫），新形态回退进程由标记 token 正常归因。
            if not _argv_is_own_fallback_static_root(tokens, project_root):
                continue
        # 归属解析消费调用方传入的 worktree_base（e2e0562e6e09）：段名随
        # base_dir 配置动态构造，不再假设目录名恒为 worktrees。
        wt_root = _dev_server_worktree_root(tokens, worktree_base)
        if wt_root is None:
            # 不携带 worktree 路径（旧版主树静态根回退形态存量进程）：argv 无
            # 归属可探测，按虚构路径反查 pgrep 恒落空（恒判孤儿、误杀在服 run）。
            # 归属 attempt 的 claude 进程经 --add-dir 引用 worktree 路径，无法从
            # argv 反推，故无安全探测面——保守跳过清扫，按 pid 记账（2.1）：
            # 首见告警一次、后续静默计数（该形态对非框架目标项目的存量进程
            # 是常态，且 dev-server 仍有 ppid 绑定自灭兜底）。处置前提：确认
            # 无存活进程引用其来源 worktree 后方可人工处置——禁止按裸存活
            # 时长自动 kill，在服 run 可合法长持（实测 4.2h），误杀会打断
            # 验证（V2_BASE_URL 悬挂）。
            with _unattributed_lock:
                first_seen = pid not in _unattributed_seen
                _unattributed_seen[pid] = _unattributed_seen.get(pid, 0) + 1
            seen_unattributed.add(pid)
            if logger and first_seen:
                static_root = next(
                    (t for t in tokens if "/core/dashboard/static" in t), "")
                logger.warning(
                    "v2_dev_server",
                    f"orphan sweep skipped for pid={pid}: argv carries no "
                    f"worktree path (static_root={static_root or 'unknown'}) "
                    f"— 不可归因残留 dev-server（主树静态根回退形态存量），"
                    f"归属无法安全判定：在服 run 可合法长持，误杀会打断验证"
                    f"（V2_BASE_URL 悬挂）。已按 pid 记账，本告警首见一次、"
                    f"后续静默计数；仅当确认无存活进程引用其来源 worktree 后"
                    f"方可人工处置，勿按存活时长直接 kill",
                )
            continue
        if wt_root.is_dir() and _worktree_has_live_referencing_process(
            wt_root, pid, worktree_base
        ):
            continue  # 归属存活 attempt，保留
        # 启动宽限豁免（TOCTOU 防误杀）：框架派发先启 dev-server、再 spawn
        # claude（agent_runner D2），dev-server 落地到 claude 进程以 --add-dir
        # 形式出现在 pgrep 结果存在秒级窗口；周期清扫（fenixd.py 每 600s 一次）
        # 恰落该窗口时归属探测落空 → 误杀在服 run 的 dev-server（已注入的
        # V2_BASE_URL 指向死端口，验证轮伪失败）。故启动不足 60s 的进程本轮
        # 一律跳过，交由下一轮周期清扫再判：漏清代价仅为短暂延迟（dev-server
        # 另有 ppid 绑定自灭兜底），远低于误杀在服 run。
        if _pid_recently_started(pid):
            if logger:
                logger.info(
                    "v2_dev_server",
                    f"orphan sweep skipped for pid={pid}: started <60s ago "
                    f"（派发启动窗口豁免，防归属探测 TOCTOU 误杀）",
                )
            continue
        out.append(pid)
    # 记账簿瘦身：本轮未见且已消亡的 pid 移除（防 dict 随历史 pid 无界增长，
    # 也让 pid 复用后能重放首见告警）；仍存活但本轮 pgrep 未命中的保留计数，
    # 避免瞬时 pgrep 抖动重放首见告警。
    with _unattributed_lock:
        for stale in [
            p for p in _unattributed_seen
            if p not in seen_unattributed and not _pid_alive(p)
        ]:
            _unattributed_seen.pop(stale, None)
    return out


def cleanup_orphans(logger=None, worktree_base=None, project_root=None) -> int:
    """daemon 启动与周期清扫共用的孤儿回收入口（D2）：无存活归属的 dev-server 进程。

    调用方两处：fenixd.py 启动序列与每 600s 周期清扫（verify-process-lifecycle
    D4，孤儿泄漏可见窗口 ≤ 一个周期）；启动宽限豁免正是为周期清扫的
    TOCTOU 窗口设计。

    判定（admin 处置 v2-alerts-activities 加固，取代纯标记匹配）：
    dev-server argv 携带 worktree 路径，据此判断其归属——worktree 已消失、
    或进程表中无该 worktree 的存活归属进程（attempt 已死而 server 残留）→
    孤儿，回收；归属存活 attempt → 保留（daemon 重启可能先于子进程结束）。
    防止残留进程被 worktree_manager 的 pgrep 存活探测误判为持锁 attempt。
    argv 不携带 worktree 路径（主树静态根回退形态存量）→ 无归属可探测，保守
    跳过并按 pid 记账留痕（首见 WARNING 一次、后续静默计数，fix-v2-devserver-
    fallback-attribution 2.1/2.2；误杀在服 run 比漏清罕见残留代价更高）。
    worktree_base 收窄下该记账承诺对旧版存量仍成立（code-review
    79b340f2bcd9）：project_root 传入时，静态根剥壳恰等本项目根的旧版存量
    放行进记账分支（仅记账告警、仍不清扫），不因收窄被吞；未传则按纯收窄
    口径（旧版存量零观测面）。

    Args:
        worktree_base: 本项目 worktree 基目录（2.1 项目收窄判据）。传入时仅
            考量 argv 携带该基路径的 dev-server（本项目旧版回退存量除外，
            见 project_root），同主机多 daemon（多项目）互不记账互不清扫；
            None 保持全局扫描（既有调用/测试形态兼容）。
        project_root: 本项目根（旧版回退形态存量放行判据），语义见
            _dev_server_orphan_pids；None 不放行（既有调用/测试形态兼容）。

    Returns: 被终止的进程数。
    """
    pids = sorted(
        set(_dev_server_orphan_pids(
            logger=logger, worktree_base=worktree_base,
            project_root=project_root,
        ))
    )
    if not pids:
        return 0
    # 击杀前身份复核（code-review item f9d80df0bc48）：探测判定与投递信号
    # 之间隔着归属探测 + 击杀的长窗口（击杀至多 ~3s/条），pid 若恰在窗口内
    # 死亡并被系统复用，SIGTERM/SIGKILL 会误投给无关的新进程组——对齐
    # reconcile 收割路径的 cbfe7d6e89f6 复核范式：紧接探测返回取
    # proc_start_ticks 快照锚定探测时点身份，逐 pid 投递前复核，失配或读取
    # 失败（proc_start_ticks 对 /proc 不可读返回 None）则跳过击杀并留痕。
    # 快照点即探测时点的近似（_dev_server_orphan_pids 逐 pid 判定后此处立即
    # 读取，残余「判定→快照」微窗口与 reconcile 的「复核→投递」同量级，
    # 见其 a9776777a028 竞态复查口径）。
    tick_snapshots = {pid: proc_start_ticks(pid) for pid in pids}
    killed = 0
    for pid in pids:
        ticks_snapshot = tick_snapshots[pid]
        if ticks_snapshot is None:
            # 快照读取失败：多数是探测→快照窗口内恰已消亡（竞态消失即期望
            # 结果，静默跳过，同 _kill_pids 的 ProcessLookupError 口径）；
            # 仍存活则 /proc 异常——无身份锚不投递，留痕后跳过（宁漏清
            # 不误杀）。
            if _pid_alive(pid) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"orphan sweep skip kill pid={pid}: start_ticks "
                    f"unreadable while process alive — no identity anchor, "
                    f"skipping without killing",
                )
            continue
        if proc_start_ticks(pid) != ticks_snapshot:
            # 竞态复查（对齐 reconcile 收割路径 c5c01487138f/a9776777a028
            # 口径）：探测→快照→复核窗口内进程自然消亡时 proc_start_ticks
            # 返回 None、同样命中失配——那是期望结果而非 pid 复用，静默
            # 跳过；仅复查仍存活才留痕 pid reused。
            if _pid_alive(pid) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"orphan sweep skip kill pid={pid}: start_ticks changed "
                    f"between probe and kill — pid likely reused; skipping "
                    f"without killing",
                )
            continue
        killed += _kill_pids([pid], logger=logger)
    if killed and logger:
        logger.warning("v2_dev_server", f"cleaned up {killed} orphan dev-server(s)")
    return killed


# ── 在册登记持久化与重启对账（fix-v2-devserver-fallback-attribution 2.3）──────
# _v2_servers 是 daemon 进程内状态（core/agent_runner/v2_server.py:37-48），daemon
# 重启后归零：重启窗口内仍在服的 dev-server 归属从此无人能判定（泄漏盲区，
# 端口池被永久占用）。登记制让启动对账按「pid 存活 + 身份核对 + 归属引用
# 判定」只收割无主进程（形态参照 core/serving_registry.py:351-394 sweep）。
# 登记制是兜底增强而非唯一防线：dev-server 仍有 marker pgrep 扫描路径
# （cleanup_orphans）与 ppid 绑定自灭；json 写入失败仅损失对账覆盖，不制造
# 新失败。文件属运行时状态（.fenix/ 不入库，非仓库交付物）。单写者：文件按
# 项目根隔离，每项目仅一个 daemon 写（原子写 last-writer-wins，并发窗口最坏
# 丢条目＝损失对账覆盖，不损坏文件），进程内以 _registry_io_lock 串行化
# 读改写即可，无需跨进程 fcntl。
V2_SERVERS_FILENAME = "v2_servers.json"

_registry_io_lock = threading.Lock()


def v2_servers_registry_path(project_root) -> Path:
    """登记文件绝对路径：<project_root>/.fenix/v2-serving/v2_servers.json。"""
    return Path(project_root) / ".fenix" / "v2-serving" / V2_SERVERS_FILENAME


def _registry_pid_valid(pid) -> bool:
    """登记 pid 形状校验：真整型（显式排除 bool）且 >0。

    bool 是 int 子类：手改 v2_servers.json 写入的 ``{"pid": true}`` 在纯
    isinstance/>0 检查下会被当作 pid=1 走判活路径（True > 0，os.kill(1, 0)
    探的是 pid 1）——对齐 serving_registry.sweep 的显式加固口径。
    """
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def _registry_pid_eq(stored, pid) -> bool:
    """登记 pid 严格比对：双侧都须为真整型才允许值比较。

    纯 ``==`` 下 True == 1 与整型 pid=1 互相匹配（register 幂等误命中），
    形态同 serving_registry._pid_eq。
    """
    return (
        _registry_pid_valid(stored)
        and _registry_pid_valid(pid)
        and stored == pid
    )


def load_v2_server_entries(project_root, logger=None) -> list:
    """读登记条目（文件缺失/损坏返回空；非 dict 条目剔除并留痕）。

    文件缺失（从未登记）与内容损坏同返回空，但对账语义不同：损坏＝重启前
    在册条目的收割线索丢失（对账覆盖缺口），传 logger 时输出 WARNING 留痕
    （e0a3a75d196f，不传保持静默、既有调用形态兼容）；下次 register 重写
    文件自愈。条目级损坏（合法 JSON list 中混入非 dict 元素）同样不静默，
    逐条 WARNING 留痕（8815f0169338，口径同 recovery.py b54edc068ab7）。
    """
    path = v2_servers_registry_path(project_root)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []  # 缺失/不可读：非损坏，无需留痕
    except UnicodeDecodeError as exc:
        # 坏字节与非法 JSON 同口径（UnicodeDecodeError 是 ValueError 子类、
        # 非 OSError，不接住会打断「下次 register 重写自愈」闭环，形态同
        # serving_registry._read_unlocked）：WARNING 留痕后返回空列表。
        if logger:
            logger.warning(
                "v2_dev_server",
                f"v2 server registry file corrupt (invalid UTF-8: {exc}), "
                f"treating as empty: {path} — 重启前在册条目线索丢失，"
                f"对账覆盖缺口留痕（下次 register 重写自愈）",
            )
        return []
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    except RecursionError:
        # 深嵌套 JSON 的 json.loads 抛 RecursionError（RuntimeError 系、不在
        # ValueError 捕获面内；item 7df9f3198c89，同仓 verdict_check.load_report
        # /load_verdict_cache 对深嵌套载荷的 fail-open 同款先例）：docstring
        # 「损坏返回空」契约不被 best-effort 调用方兜底依赖，WARNING 留痕后
        # 按损坏口径返回空表（下次 register 重写自愈）。
        if logger:
            logger.warning(
                "v2_dev_server",
                f"v2 server registry file corrupt (deeply nested JSON: "
                f"RecursionError), treating as empty: {path} — 重启前在册条目"
                f"线索丢失，对账覆盖缺口留痕（下次 register 重写自愈）",
            )
        return []
    if not isinstance(data, list):
        if logger:
            logger.warning(
                "v2_dev_server",
                f"v2 server registry file corrupt (invalid JSON/list), "
                f"treating as empty: {path} — 重启前在册条目线索丢失，"
                f"对账覆盖缺口留痕（下次 register 重写自愈）",
            )
        return []
    # 条目级损坏不静默（8815f0169338）：合法 JSON list 中混入的非 dict
    # 元素此前被 comprehension 直接过滤——无任何日志、被丢弃内容不留存，
    # 与上方文件级损坏/非 list 顶层结构「记 WARNING 留痕」口径不一致，
    # 手工编辑或部分损坏的登记文件走此路径时现场无从排查。对被剔除条目
    # 逐条记 WARNING（含索引、类型与原值 repr 摘要，超长截断，形态同
    # recovery.py _load_recovery_watch 的 b54edc068ab7）。
    kept = []
    for idx, e in enumerate(data):
        if isinstance(e, dict):
            kept.append(e)
            continue
        if logger:
            preview = repr(e)
            if len(preview) > 200:
                preview = preview[:200] + "...<truncated>"
            logger.warning(
                "v2_dev_server",
                f"v2 server registry entry #{idx} is not a dict "
                f"(type={type(e).__name__}), dropped from registry read "
                f"— 条目级损坏留痕，重启前该条目线索丢失"
                f"（原值: {preview}；下次 register 重写自愈）",
            )
    return kept


def _rewrite_v2_server_entries(project_root, entries: list) -> bool:
    """原子重写登记文件（临时文件 + replace）。OSError 返回 False 不抛。"""
    path = v2_servers_registry_path(project_root)
    tmp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".v2_servers.", suffix=".tmp", dir=str(path.parent)
        )
        tmp_path = Path(tmp_name)
        f = None
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
            with f:
                json.dump(entries, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
        finally:
            # fdopen 自身抛错时 with 未绑定文件、裸 fd 无人关闭——daemon
            # 长生命周期内描述符泄漏，兜底 os.close（对齐
            # write_narrative_sidecar / regression._atomic_write 口径）。
            if f is None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        os.replace(str(tmp_path), str(path))
        tmp_path = None
        # code-review item 15e48e7b31e6：rename 后补父目录 fsync（复用
        # admin_store.fsync_parent_dir，内部吞 EINVAL 等目录 fsync 不支持的
        # OSError、永不上抛），防掉电后 rename 已生效而目录项未持久；与本仓
        # 其余原子写（state_machine/serving_registry/verdict_check 等）口径拉齐。
        fsync_parent_dir(path)
        return True
    except OSError:
        return False
    finally:
        # 单次 unlink(missing_ok=True) 收口（code-review 3489ffb507e1，对齐
        # serving_registry._write_unlocked / systemd_hosting._atomic_write_file）：
        # exists() 与 unlink() 双探测窗口内他进程 mkstemp 复用同名临时文件
        # 会被误删。
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def register_v2_server(project_root, wt_path, pid: int, port: int, logger=None) -> None:
    """登记一条在册 dev-server（launch 成功时调用，best-effort 不阻断派发）。

    带 /proc starttime 快照：pid + starttime 唯一确定进程实例，重启对账据此
    做 pid 复用防误杀（纪律同 serving_registry._harvest_identity_ok）。同
    (wt_path, pid) 已登记时幂等刷新快照；追加新条目前顺带剔除同 wt_path 下
    pid 已消亡的陈旧条目（bf367d5f331c，防异常重启轮次在 daemon 生命周期内
    线性累积滞留）。写失败仅 WARNING（调用方 logger 可为 None 时静默）。
    """

    def _upsert(entries: list) -> None:
        for e in entries:
            if _registry_pid_eq(e.get("pid"), pid) and e.get("wt_path") == str(wt_path):
                e["port"] = port
                # 幂等刷新只在读取成功时覆写快照（code-review item
                # f2c152aa173c）：/proc stat 瞬时不可读时 proc_start_ticks
                # 返回 None，直接覆写会把在服实例的有效身份锚洗成 None，
                # 下次 reconcile_v2_servers 对快照缺失一律走「身份无法核实：
                # 摘登记不杀」把仍在服实例摘出登记制收割面。读取失败保留
                # 原快照（与 reconcile 的「保留条目留待下次对账重试」分支
                # 同口径），WARNING 留痕（logger None 时静默）。
                ticks = proc_start_ticks(pid)
                if ticks is not None:
                    e["start_ticks"] = ticks
                elif logger is not None:
                    # 双参契约（code-review item 529ad3567f75）：全仓 logger
                    # 契约要求 warning(component, message) 两个位置参数，单参
                    # 自拼通道名形态会抛 TypeError 中断整个登记/写盘路径。
                    logger.warning(
                        "v2_dev_server",
                        f"register 幂等刷新 start_ticks 读取失败（pid={pid}），"
                        f"保留既有快照待下次对账重试",
                    )
                e["registered_at"] = int(time.time())
                # 登记序号锚点（code-review 1dbf3346b98d）：纳秒级每次写入
                # 取新值，供 reconcile 摘登记锚点复核区分「快照所指条目」与
                # 「期间被刷新的新登记」（同 serving_registry.register 先例）。
                e["reg_seq"] = time.time_ns()
                return
        # 条目瘦身（code-review item bf367d5f331c）：追加新条目前剔除同 wt_path
        # 下 pid 已消亡的陈旧条目——dev-server 崩溃/异常后同 worktree 换 pid 重新
        # launch 时，旧条目只能滞留到 daemon 重启 reconcile_v2_servers 才按 pid
        # 消亡摘除（周期清扫不触登记面），长生命周期 daemon 内登记随异常重启
        # 次数线性增长；对齐 _unattributed_seen 的记账瘦身纪律。只摘死条：存活
        # 条目与形态非法条目（pid 形状不合法，身份无从判定，交由 reconcile 既有
        # 分支处置）一律不动，防误删在服登记；判活口径与 reconcile 的消亡分支
        # 一致（_pid_alive，Z 态视同已终止）。
        entries[:] = [
            e
            for e in entries
            if not (
                e.get("wt_path") == str(wt_path)
                and _registry_pid_valid(e.get("pid"))
                and not _pid_alive(e["pid"])
            )
        ]
        entries.append(
            {
                "wt_path": str(wt_path),
                "pid": pid,
                "port": port,
                "start_ticks": proc_start_ticks(pid),
                "registered_at": int(time.time()),
                # 登记序号锚点（同上刷新分支注记；旧格式条目缺此字段读侧
                # 按 None 回退，见 reconcile 锚点复核）
                "reg_seq": time.time_ns(),
            }
        )

    with _registry_io_lock:
        # 传 logger 留痕（code-review item 112bbf35e7a6）：登记文件损坏时
        # 本函数读出空表、随即整表覆写——与 reconcile 及下方写失败告警
        # 同口径，覆盖缺口 WARNING 留痕，不静默吞掉。
        entries = load_v2_server_entries(project_root, logger=logger)
        _upsert(entries)
        if not _rewrite_v2_server_entries(project_root, entries) and logger:
            logger.warning(
                "v2_dev_server",
                f"v2 server registry write failed (non-blocking): "
                f"{v2_servers_registry_path(project_root)}",
            )


def unregister_v2_server(project_root, wt_path, pid=None, logger=None) -> None:
    """移除登记（终态回收时调用，best-effort）。

    pid 传入时按 (wt_path, pid) 精确匹配；未传按 wt_path 匹配全部条目。
    """
    with _registry_io_lock:
        # 传 logger 留痕（code-review item 112bbf35e7a6）：同 register，
        # 损坏场景与 reconcile 的留痕口径拉齐，不静默。
        entries = load_v2_server_entries(project_root, logger=logger)
        kept = [
            e for e in entries
            if not (
                e.get("wt_path") == str(wt_path)
                and (pid is None or _registry_pid_eq(e.get("pid"), pid))
            )
        ]
        if len(kept) != len(entries):
            if not _rewrite_v2_server_entries(project_root, kept) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"v2 server registry write failed (non-blocking): "
                    f"{v2_servers_registry_path(project_root)}",
                )


def reconcile_v2_servers(project_root, logger=None, worktree_base=None) -> int:
    """daemon 启动对账：按登记收割无主 dev-server（2.3），返回收割数。

    daemon 重启后 _v2_servers 进程内状态归零，登记文件是重启前在册实例的
    唯一线索。逐条判定（「记账 + 身份核对 + 收割」形态参照
    core/serving_registry.py:351-394）：

    - pid 已消亡 → 仅摘登记（自然消亡/自灭，无进程可收割）；
    - pid 存活但 starttime 快照失配 → 先复查判活（a9776777a028）：判活与
      starttime 读取窗口内进程恰好退出属竞态消失，静默摘登记；复查仍存活
      才是 pid 已被复用，告警留痕后仅摘登记**不杀**（误杀无关进程的代价
      远高于漏清，同 serving_registry 身份核对纪律）；「复查仍存活」中
      starttime 读取瞬时失败（proc_start_ticks 对 /proc stat 不可读/畸形
      一律返回 None，item 47d198ff1e2e）的情形单独处置——既未消亡也无复用
      证据，保留登记条目留待下次对账重试，独立文案告警（不断言 pid 复用、
      不杀）；仅读到有效值且与快照不同才判定 pid 复用并摘登记；
    - pid 存活但快照缺失/非法（如 register 时 proc 刚 spawn 即死，
      proc_start_ticks 返回 None）→ 身份无法核实，仅摘登记**不杀**（同上
      纪律，防 pid 复用后误杀无关进程）；
    - pid 存活且身份匹配 → 按登记 wt_path 判归属引用：worktree 已消失、或
      无存活引用进程 → 无主，收割进程并摘登记；有存活引用进程 → 在服 run
      跨重启存活，保留进程与登记（归因标记形态另受周期清扫 argv 判据保护，
      终态回收后条目由下次对账按 pid 消亡摘除）。

    锁分段（2e23776e7c27）：持锁段只做登记读与摘登记回写（文件 I/O），
    身份/归属判定与 _kill_pids 均在锁外执行——单 pid 击杀最长约 3s
    （SIGTERM 等 2s + SIGKILL 等 1s）、pgrep 归属探测每次至多 5s，多无主
    条目时持锁时间线性放大并阻塞派发/终态回收路径的 register/unregister。
    回写以重读登记为基线仅剔除已判定摘除的条目键，锁外窗口内并发 register
    落入的新条目不丢；键命中另按 start_ticks/registered_at/reg_seq 锚点复核（范式同
    serving_registry.sweep._purge），防击杀窗口内 pid 复用后同键新登记被
    stale 名单连带误删。

    与 cleanup_orphans 互补：本函数覆盖「argv 不可归因但登记在册」的存量
    回退形态进程——登记 wt_path 补上了 argv 缺失的归属线索。启动宽限豁免
    （<60s）同样适用：引用进程可能在 dev-server 落地后才 spawn（TOCTOU 防
    误杀，同 _dev_server_orphan_pids）。

    worktree_base（worktree.base_dir，可配置项）传入时，归属引用判定的
    argv 维度 pgrep 模式按其末段目录名动态构造（e2e0562e6e09）；None 时
    默认 worktrees 段（缺省 base_dir 末段，既有调用/测试形态兼容）。
    """
    killed = 0
    with _registry_io_lock:
        entries = load_v2_server_entries(project_root, logger=logger)
    if not entries:
        return 0
    # 身份/归属判定在锁外执行（锁分段，2e23776e7c27）：只读 /proc 与 pgrep
    # 探测，不触登记文件，无需占锁。
    kept = []
    harvest = []
    for entry in entries:
        pid = entry.get("pid")
        wt_text = str(entry.get("wt_path") or "")
        if not _registry_pid_valid(pid):
            # 形状非法条目（含 bool 形态）：丢弃——旧实现同型静默丢弃不留痕
            #（8815f0169338），本分支改为留痕，与本函数其余摘登记分支及
            # load_v2_server_entries 条目级留痕口径对齐。
            if logger:
                preview = repr(entry)
                if len(preview) > 200:
                    preview = preview[:200] + "...<truncated>"
                logger.warning(
                    "v2_dev_server",
                    f"reconcile drop registry entry with invalid pid "
                    f"shape (pid type={type(pid).__name__}, "
                    f"wt={wt_text or '-'}) — removed registry entry "
                    f"without killing (original entry: {preview})",
                )
            continue  # 形状非法条目（含 bool 形态）：丢弃
        if not _pid_alive(pid):
            continue  # 已消亡：摘登记
        snapshot = entry.get("start_ticks")
        # bool 显式排除（code-review 6c9a404d284f）：bool 是 int 子类，手改
        # v2_servers.json 写 true 会以 True>0 通过纯 isinstance/>0 形状检查，
        # 随后恒与真实 start_ticks 失配被误判 pid 复用——复用 _registry_pid_valid
        # 与 pid 校验口径对齐（命中走下方「快照缺失/非法」摘登记不杀分支）。
        if not _registry_pid_valid(snapshot):
            # 快照缺失/非法：身份无法核实（eecd5c191ad7），与 pid 复用同
            # 语义——摘登记不杀，防 pid 被复用后误杀无关进程。
            if logger:
                logger.warning(
                    "v2_dev_server",
                    f"reconcile skip pid={pid} (wt={wt_text or '-'}) "
                    f"start_ticks snapshot missing — identity "
                    f"unverifiable; removed registry entry without "
                    f"killing",
                )
            continue  # 身份无法核实：摘登记不杀
        ticks = proc_start_ticks(pid)
        if ticks is None and _pid_alive(pid):
            # 读取瞬时失败（code-review item 47d198ff1e2e）：proc_start_ticks
            # 对 /proc stat 不可读/畸形一律返回 None，进程仍存活且确为登记
            # 进程时 None != snapshot 同样命中失配分支——但此刻既未消亡也无
            # 复用证据，摘登记会丢掉本函数自称覆盖的这条唯一归属线索（后续
            # 孤儿清扫无法经登记收割），「pid likely reused」文案亦会带偏
            # 排障方向。保留条目留待下次对账重试，以独立文案告警留痕
            #（不断言 pid 复用、不杀）。
            if logger:
                logger.warning(
                    "v2_dev_server",
                    f"reconcile keep pid={pid} (wt={wt_text or '-'}) "
                    f"start_ticks read failed while process alive — "
                    f"keeping registry entry for next reconcile",
                )
            kept.append(entry)
            continue  # 身份待下次对账复核：保留登记不杀
        if ticks != snapshot:
            # 竞态复查（a9776777a028）：判活（上方 _pid_alive）与 starttime
            # 读取之间的窗口内进程恰好退出时读取返回 None（与快照失配），
            # 真实根因是进程消失而非 pid 复用——复查已消亡则静默摘登记
            # （与上方已消亡分支同口径），仅复查仍存活才报 pid reused，
            # 避免告警文案把按指纹排障的方向带偏。「仍存活但读取失败」的
            # None 已由上方分支先行处置：走到这里要么读到有效值且与快照
            # 不同（pid 确被复用），要么读取 None 且复查已消亡（竞态消失，
            # 静默摘登记）。
            if _pid_alive(pid) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"reconcile skip pid={pid} (wt={wt_text or '-'}) "
                    f"start_ticks mismatch — pid likely reused; removed "
                    f"registry entry without killing",
                )
            continue  # pid 复用/竞态消失：摘登记不杀
        wt_root = Path(wt_text) if wt_text else None
        owned = (
            wt_root is not None
            and wt_root.is_dir()
            and _worktree_has_live_referencing_process(
                wt_root, pid, worktree_base
            )
        )
        if owned or _pid_recently_started(pid):
            # 有主（在服 run 跨重启存活）或启动宽限窗内：保留进程与登记
            kept.append(entry)
            continue
        # 无主：worktree 已消失 / 无引用进程 / 登记无 wt_path → 待收割（在
        # 锁外执行）。杀失败（权限/竞态）也摘登记：保留条目只会每轮重试
        # 同一失败，摘除后交由周期清扫的 argv 判据兜底。判定时 start_ticks
        # 快照随条目带出，供击杀前复核（防击杀窗口内 pid 复用误杀）。
        harvest.append((pid, wt_text, snapshot))
    # 击杀在锁外执行（锁分段，2e23776e7c27）：单 pid 最长约 3s，不占
    # register/unregister 的登记临界区；逐条收割保留单 pid 告警语义。
    for pid, wt_text, ticks_snapshot in harvest:
        # 击杀前身份复核（code-review item cbfe7d6e89f6）：身份判定与投递
        # 信号之间隔着归属探测 + 逐条击杀的长窗口（pgrep 至多 5s/条 + 击杀
        # 约 3s/条），pid 若恰在窗口内死亡并被系统复用，SIGTERM/SIGKILL 会
        # 误投给无关的新进程组——把 serving_registry.sweep 的「核对即杀」
        # 时序在本函数内复现：复核失配或读取失败（proc_start_ticks 对
        # /proc 不可读返回 None）则跳过击杀，仅按判定摘登记（下方回写段
        # 统一处理）；失配分支内再复查判活区分自然消亡（静默）与 pid 复用
        # （留痕），见下方。
        if proc_start_ticks(pid) != ticks_snapshot:
            # 竞态复查（同本函数决策循环 a9776777a028 与 cleanup_orphans
            # 口径，code-review item c5c01487138f）：决策→击杀窗口内进程
            # 自然消亡时 proc_start_ticks 返回 None，必与快照失配——那是
            # 期望结果而非 pid 复用，静默交由摘登记回写；仅复查仍存活才
            # 留痕「pid likely reused」。
            if _pid_alive(pid) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"reconcile skip kill pid={pid} (wt={wt_text or '-'}) "
                    f"start_ticks changed between decision and kill — pid "
                    f"likely reused; removing registry entry without "
                    f"killing",
                )
            continue
        if _kill_pids([pid], logger=logger) >= 1:
            killed += 1
            if logger:
                logger.warning(
                    "v2_dev_server",
                    f"reconcile harvested unowned dev-server pid={pid} "
                    f"(wt={wt_text or '-'}) — left unowned across daemon "
                    f"restart",
                )
        elif logger:
            # 击杀失败仍摘登记（交由周期清扫 argv 判据兜底）：补一条告警
            # 留痕，便于排障时识别「登记已摘但进程仍在」的形态。
            logger.warning(
                "v2_dev_server",
                f"reconcile kill failed for unowned dev-server pid={pid} "
                f"(wt={wt_text or '-'}) — registry entry removed; process "
                f"may linger until periodic sweep",
            )
    # 摘登记回写（重新持锁）：以重读登记为基线仅剔除已判定摘除的条目键，
    # 不整表覆写判定时快照——击杀窗口内并发 register 落入的新条目不丢
    # （last-writer-wins 下整表覆写会吞并发登记）。pid 分量取 repr：畸形
    # 条目的 pid 可能是 dict/list 等不可哈希值，repr 恒可哈希且 int/str
    # 形态不混同。键命中另须锚点复核（范式同 serving_registry.sweep._purge）：
    # 随键携带判定时 start_ticks/registered_at 快照——击杀窗口（单 pid 最长
    # 约 3s）内旧 pid 被系统复用且同 worktree 重新 launch 时，register 会以
    # 同 (wt_path, pid) 幂等键就地刷新该条目身份快照，仅按键剔除会把新登记
    # 一并误删、使新实例脱离登记制收割面；fresh 条目锚点仍等于快照才摘，
    # 已刷新（同键新登记）则保留。
    removed_anchors = {
        (str(e.get("wt_path") or ""), repr(e.get("pid"))): {
            "start_ticks": e.get("start_ticks"),
            "registered_at": e.get("registered_at"),
            # 第三锚（code-review 1dbf3346b98d，对齐 serving_registry.sweep
            # _purge 先例）：非 Linux/旧格式条目 start_ticks 恒 None、
            # registered_at 是整秒精度，同秒窄窗两字段可双双相等而误删新
            # 登记；旧格式条目两侧均缺此字段（None == None）回退同现状。
            "reg_seq": e.get("reg_seq"),
        }
        for e in entries
    }
    for e in kept:
        removed_anchors.pop(
            (str(e.get("wt_path") or ""), repr(e.get("pid"))), None
        )
    # 锚点已刷新而保留的条目：键在锁内比对，留痕统一放锁外（持锁窗口不含
    # 日志，同 serving_registry.sweep 范式）
    anchor_kept = []
    with _registry_io_lock:
        # 传 logger 与同函数首段读取的损坏留痕口径一致（code-review item
        # 022230e96ed9）：击杀窗口内文件恰损坏（读出空表）时，本轮「摘登记」
        # 回写被静默跳过也须有 WARNING 留痕。
        fresh = load_v2_server_entries(project_root, logger=logger)
        merged = []
        for e in fresh:
            anchor = removed_anchors.get(
                (str(e.get("wt_path") or ""), repr(e.get("pid")))
            )
            if anchor is None:
                merged.append(e)  # 非本次判定摘除（含并发新登记）：保留
                continue
            if all(
                e.get(f) == anchor.get(f)
                for f in ("start_ticks", "registered_at", "reg_seq")
            ):
                continue  # 锚点未变：即判定时快照所指条目，按判定摘除
            merged.append(e)  # 锚点已刷新：pid 复用后同键新登记，保留
            anchor_kept.append(e)
        if len(merged) != len(fresh):
            if not _rewrite_v2_server_entries(project_root, merged) and logger:
                logger.warning(
                    "v2_dev_server",
                    f"v2 server registry write failed (non-blocking): "
                    f"{v2_servers_registry_path(project_root)}",
                )
    for e in anchor_kept:
        if logger:
            logger.warning(
                "v2_dev_server",
                f"reconcile skip removal pid={e.get('pid')} "
                f"(wt={str(e.get('wt_path') or '-')}) entry anchor "
                f"refreshed since reconcile snapshot (pid reused by new "
                f"register?) — keeping refreshed entry",
            )
    if killed and logger:
        logger.warning(
            "v2_dev_server",
            f"v2 server reconcile harvested {killed} unowned dev-server(s)",
        )
    return killed
