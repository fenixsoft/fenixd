"""
watcher.py — Dashboard 数据源文件变更监听（VuePress 式推送的前端数据侧）。

把前端从「2 秒轮询」改为「服务端监听 + SSE 推送」：本模块轮询各受管项目
的 Dashboard 数据源文件（STATE.md / tasks.md / 验证产物 / run 产物 / 日志），
检测到变化后重组对应视图数据并交给 SSE Hub 广播。纯标准库，思路与
daemon 侧 event_bus.py 的 checksum 轮询一致。

事件类型（除全局 refresh 外均带 project 字段）：
- {type: "state",   project, specs, details, overview: null}  —— 增量形态
  （dashboard-incremental-watcher D2）：specs 仅列变更 spec 的摘要
  （新增/变更带 summary，删除以 summary:null 标记），details 仅含变更 spec 的详情，
  overview 恒为 null（D3：前端本地归并统计，30s 心跳校准；该 30s 指前端自身
  兜底轮询 refreshPolicy.HEARTBEAT_MS=30s，非下方 2s 的 refresh 心跳）
- {type: "detail",  spec, data}    —— 单个 SPEC 自己的文件变化（保留，兼容详情弹窗）
- {type: "run_meta", run_id, status}           —— run 状态转换（running→done/error）
- {type: "run_events", run_id, status, events[, reset]} —— 被订阅 run 的增量事件
- {type: "admin_activities", project}          —— .fenix/admin_alerts.json 变化
  （add-admin-invoke-dialog：弹窗打开时前端据此重新拉取该 SPEC 的处置记录）
- {type: "refresh"}                            —— 全局刷新心跳（无 project 字段），
  周期广播：daemon 状态/新项目发现等变化不产生数据源文件变更。轻量校准信号：
  前端并非逐事件全量重拉（详情页 500ms 节流 + ETag 条件请求，304 未变零传输；
  overview/列表页不逐事件重拉），全量校准由前端 30s 兜底轮询承担
  （dashboard-sse-refresh 知识库口径）

监视模型（dashboard-incremental-watcher D7，两级签名跳层 + 索引兜底）：
- **一级（顶层源）**：每项目 stat 固定集合（STATE.md、spec/changes、
  .fenix/verify-progress、.fenix/admin_alerts.json），签名变化进入子树枚举。
- **二级（spec 目录）**：每轮对 changes/ 下全部 spec 目录做目录级 stat
  （O(N) 目录 stat，10000 spec ≈ 10ms 页缓存）；目录签名未变则跳过该 spec。
  目录签名含 ctime，能捕获 spec 目录新增/删除/原子替换（os.replace 会更新
  父目录 mtime）。
- **索引兜底（文件级）**：一旦任何粗粒度信号触发，`_handle_state_change` 经
  `SummaryIndex.get()` 做文件级签名比对——未变 spec 直返缓存、变化 spec 只重算，
  再与上次广播基线 diff，specs 只列新增/变更/删除。这覆盖目录级签名对
  write_text 纯净内容改写不敏感的场景（Linux 上 write_text 不更新父目录 mtime，
  但 pm_engine/verify 报告写入与 STATE.md 原子替换会更新目录签名）。
- run/logs 属小集合（活跃 runs 有界性由「终态即移出」保证——daemon 周期保留
  清理移入归档；归档目录由「无主产物天龄兜底 + SPEC 归档即清理」保持有界，
  fix-run-cleanup-attach-spec-archive D1/D2；日志数只 1~3 个），逐文件
  stat 成本恒定；
  spec 树才是 10000 规模下 stat 的大头。
"""

import logging
import threading
import time
from pathlib import Path

from . import data as dashboard_data

# 可传播到 Fenix Harness 已挂载 handler 的结构化日志器（同 registry.py：收敛旁路裸
# getLogger(__name__)，保证 WARNING 落盘）
logger = logging.getLogger("fenixd.dashboard.watcher")

SCAN_INTERVAL = 1.0  # 数据源文件轮询周期（秒）
# 周期性刷新心跳（秒）：daemon 状态/新项目发现不产生文件变更，需周期推送。
# 2s 只是轻量信号广播周期，前端消费侧另有节流与条件请求（详情页 ETag/304，
# overview/列表页不逐事件重拉），全量校准由前端 30s 兜底轮询承担——上方
# docstring「30s 心跳校准」指前端该轮询，与本常量是两个节奏，勿混读。
REFRESH_HEARTBEAT = 2.0
# 失败告警节流窗口（秒）：「首条失败即时留痕，此后每窗至多一条」的低频告警
# 纪律，取时/查写/窗口判定的单一来源在 FileWatcher._warn_throttled。
WARN_THROTTLE_SECONDS = 300
# start() 复用判活的探测 join 超时（秒）：只需覆盖「线程已读到 _running=False、
# 正在退出但尚未终止」的收尾窗（亚毫秒级），取值远大于该窗即可；正常运行的
# 线程不会在窗内退出，超时即按存活复用（code-review item ef54032f6647）。
_REUSE_PROBE_SECONDS = 0.2


def _dir_sig(p: Path):
    """目录签名 (mtime_ns, size, ctime_ns)；缺失返回 None。"""
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ctime_ns)


def _file_sig(p: Path):
    """文件签名 (mtime_ns, size)；缺失返回 None。"""
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _is_dir(p: Path) -> bool:
    """is_dir() 的 OSError 容错版：探测失败（EIO/EACCES 等）按「非目录」处理。

    pathlib 的 is_dir() 只吞 ENOENT/ENOTDIR/EBADF/ELOOP，其余 OSError 直接
    上抛（同 registry.probe_child 记录的结论）；单个不可读目录 MUST NOT 中止
    该项目整轮 spec/runs/logs 扫描通道，故显式吞掉按 False 处理。

    注意：本函数把「探测失败」与「确证缺失」折成同一 False，两态不可分——
    基线清退类分支 MUST NOT 以它做目录缺失判定（单次瞬时探测失败会误清增量
    基线，code-review item da9b16179343），须内联 try/except is_dir() 区分
    两态（见 _scan_runs/_scan_logs）。本函数当前无调用点，仅保留作 pathlib
    探测行为结论的固化锚点（help_routes/deliverables 注释引用）。
    """
    try:
        return p.is_dir()
    except OSError:
        return False


class FileWatcher:
    def __init__(
        self,
        projects_fn,
        hub,
        interval: float = SCAN_INTERVAL,
        heartbeat: float | None = None,
        summary_index=None,
    ):
        """projects_fn: 无参可调用，返回 [{"name", "path", "exists", ...}]。
        summary_index: 可选，共享的 SummaryIndex（与 server 同实例）；缺省自建。
        """
        self.projects_fn = projects_fn
        self.hub = hub
        # interval 下限归一（code-review item 8a050eb32a77）：非正值会让 _loop
        # 的心跳判据 tick * self.interval >= self.heartbeat 恒为 False（refresh
        # 心跳永不广播），且 time.sleep(非正值) 立即返回、循环退化成无间隔忙
        # 轮询持续耗 CPU。0.05s 远小于默认 SCAN_INTERVAL=1.0，只拦病态入参、
        # 不改变正常调用方行为；非数值入参在构造期即抛错（比运行时静默忙转
        # 更可排查）。
        self.interval = max(float(interval), 0.05)
        self.heartbeat = heartbeat if heartbeat is not None else REFRESH_HEARTBEAT
        self.summary_index = summary_index or dashboard_data.SummaryIndex()

        self._running = False
        self._thread = None
        # start()/stop() 生命周期互斥锁（code-review item 0ff8a8b9beb9）：把
        # 「判活 + join 探测 + _thread 赋值/换装」包成原子段，防两个调用方并发
        # start() 同时通过 is_alive()==False 判定、各自新建 _loop 形成双监听
        # 线程。_running 是 GIL 原子的布尔标志、_loop 读它不持锁；锁保护
        # 上述复合判定与 start()/stop() 双方的 _running 置位/复位（置位移入
        # 锁内为 item 81d5aa0975c8、复位移入锁内为 item cff3713d1bbe）。
        # 锁内 join 的有界等待（复用探测 0.2s / stop
        # 至多 5s）在并发调用时表现为后到者串行等先到者完成——正是复用语义
        # 所需，且 _loop 自身不获取该锁，无死锁路径。
        self._lifecycle_lock = threading.Lock()
        # 项目级缓存统一以项目路径（proot.as_posix()）为键，见 _prune_stale_caches
        self._top_sigs = {}  # project path -> {kind: sig}（state/vp/admin）
        self._spec_dirs = {}  # project path -> {spec_name: 目录签名}
        self._last_summaries = {}  # project path -> {spec_name: summary dict}（增量 diff 基线）
        self._run_base = {}  # (project path, run_id) -> {"size": int, "status": str}
        self._log_sigs = {}  # project path -> {log_path: (mtime_ns, size)}
        self._iv_sigs = {}  # project path -> {spec: signature}（集成验证台账，_scan_iv）
        # project path -> 上次扫描失败告警时刻（monotonic 秒；缺键 = 从未告警，
        # 首条失败即时留痕，此后 5 分钟节流）
        self._proj_scan_warn = {}

    # ── 生命周期 ─────────────────────────────────────────────

    def start(self):
        # 重入守卫：已在运行（或 stop() join 超时后旧线程仍在跑）时不得再起
        # 第二个 _loop，否则两线程并发 scan_once 互踩基线并各自广播，前端收到
        # 双份事件、增量漏推/重推。守卫只看线程存活、不看 _running：stop() 的
        # join 超时分支会把 _running 置 False 而 _thread 仍指向存活线程，若叠加
        # _running 条件，此时 start() 会放行另起第二个 _loop，且旧线程的
        # while self._running 又随 _running 复位继续跑，恰好落入本守卫要防的
        # 双线程并发形态（code-review item 7de4656dfa6f）。
        # is_alive() 判活后仍有 TOCTOU 窗（code-review item ef54032f6647）：
        # 旧线程可能已读到 _running=False、正要退出但尚未终止——此刻 is_alive()
        # 仍为真，若直接按「复用存活线程」返回，随后旧线程退出，_loop 无人
        # 运行而调用方以为已启动（dashboard 推送静默停摆）。故复用前先做一次
        # 有界 join 探测：垂死线程会在窗内真正终止（join 提前返回，落到下方
        # 新建）；正常运行的线程不可能在探测窗内退出，join 超时后仍按存活
        # 复用——「已在跑时 no-op」语义不变，代价仅一次 _REUSE_PROBE_SECONDS
        # 的有界等待。
        # 上述「判活 + join 探测 + _thread 赋值/启动」整段持 _lifecycle_lock：
        # 两个调用方并发 start() 时被串行化，后到者持锁必见先到者已启动的
        # 存活线程并按复用返回，不会各自通过 is_alive()==False 判定、各建一个
        # _loop 形成双监听线程并发 scan_once（code-review item 0ff8a8b9beb9；
        # 此前注释只论证了单调用方视角的两类 TOCTOU，未覆盖此形态）。
        with self._lifecycle_lock:
            # _running=True 置位与线程换装同锁原子（code-review item 81d5aa0975c8）：
            # 原先写在锁外，start 写入 True 后、拿锁前插入的完整 stop()（置
            # False、join 并清空 _thread）会让下方新建线程的 _loop 首次判
            # while self._running 即 False 退出，start() 返回后监听无人运行、
            # 推送静默停摆；置位移入锁内与 stop() 的 join/清空互斥后该交错
            # 不再可能，幂等/判活语义不变。
            self._running = True
            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=_REUSE_PROBE_SECONDS)
                if self._thread.is_alive():
                    # 复用存活旧线程：_running 已置回 True，旧线程继续循环。
                    return
            self._thread = threading.Thread(
                target=self._loop, name="fenix-harness-dashboard-watcher", daemon=True
            )
            self._thread.start()

    def stop(self):
        # _running 复位与 join、_thread 清空持同一把 _lifecycle_lock（与 start()
        # 的置位同锁互斥）：复位原先在锁外，若此刻并发 start() 先拿到锁、把
        # _running 置回 True 并按存活复用旧线程返回，本方法随后拿锁只能对仍在
        # 循环的线程 join——5s 超时后仅留 warning，「尽力停止」被静默架空。复位
        # 移入锁内后与 start() 的置位串行化：start 先拿锁则 stop 的复位必然
        # 晚于其置位生效（线程随 while self._running 退出）；stop 先拿锁则
        # 其后到 start() 属显式重启语义，行为不变（code-review item
        # cff3713d1bbe；join 清空互斥原为 item 0ff8a8b9beb9）。
        with self._lifecycle_lock:
            self._running = False
            if self._thread:
                self._thread.join(timeout=5)
                if self._thread.is_alive():
                    # join 超时 = 单轮 scan_once 尚未完成（万级 spec 树上可能超 5s），
                    # 线程会继续完成本轮扫描（含广播）后才退出。stop() 是非阻塞尽力
                    # 停止，「返回即已停」在此分支不成立，留 warning 供日志反推。
                    logger.warning("dashboard watcher stop() join 超时（5s），扫描线程仍在运行")
                else:
                    self._thread = None

    # ── 告警节流（低频留痕纪律单一来源） ─────────────────────

    @staticmethod
    def _warn_throttled(store: dict, key, msg: str, *args) -> None:
        """失败告警的 5 分钟节流（code-review item 457b7e24c7e5 收敛点）。

        store[key] 记上次告警时刻（monotonic 秒）：缺键 = 从未告警，首条失败
        即时留痕，此后每 WARN_THROTTLE_SECONDS 窗口至多记一条。取时、查写与
        窗口判定此前在十余个失败点逐处复制、仅日志文案不同（调整窗口或键
        口径需同步改多处，已现漂移风险），收敛于此；各失败点只传记账 store、
        键与文案。store 两种用法：per-project 失败统一记 self._proj_scan_warn
        （键为项目路径，随 _prune_stale_caches 一并清退）；_loop 内全局失败
        用线程局部 dict（随监听线程生灭，不进清理、不与项目键混记）。
        """
        now = time.monotonic()
        last_warn = store.get(key)
        if last_warn is None or now - last_warn >= WARN_THROTTLE_SECONDS:
            store[key] = now
            logger.warning(msg, *args)

    def _loop(self):
        tick = 0
        # 本线程级节流账本（'scan'/'hb' -> 上次告警 monotonic 秒）：随监听
        # 线程生灭，有意不记 _proj_scan_warn——那会被 _prune_stale_caches 当
        # 失效项目键当轮清退，节流失效。
        loop_warn = {}
        while self._running:
            try:
                self.scan_once()
            except Exception as e:  # 监听绝不崩溃：单轮失败下轮重试
                self._warn_throttled(
                    loop_warn, "scan",
                    "dashboard watcher scan_once 失败: %s: %s",
                    type(e).__name__, e,
                )
            # 周期性心跳：daemon 健康状态 / 新项目发现等变化不产生数据源文件变更，
            # scan_once 感知不到，需周期广播 refresh 让前端在心跳周期内反映
            tick += 1
            if tick * self.interval >= self.heartbeat:
                tick = 0
                try:
                    self.hub.broadcast({"type": "refresh"})
                except Exception as e:
                    self._warn_throttled(
                        loop_warn, "hb",
                        "dashboard watcher 心跳广播失败: %s: %s",
                        type(e).__name__, e,
                    )
            time.sleep(self.interval)

    # ── 主扫描 ───────────────────────────────────────────────

    def scan_once(self):
        projects = self.projects_fn()
        for proj in projects:
            if not isinstance(proj, dict):
                # 条目形态异常（如字符串/None）：记节流告警后只跳过该条目，
                # 不让 AttributeError 逃出循环拖垮本轮剩余项目扫描与 stale
                # 清退（与下方异常分支的 isinstance 防御同口径；键不在 live
                # 路径集、当轮被 _prune_stale_caches 清退，每轮留痕一条，属
                # 配置形态异常持续可见，同下方 key 退化记账的既有预期）。
                self._warn_throttled(
                    self._proj_scan_warn, repr(proj),
                    "dashboard watcher 跳过非 dict 项目条目: %r", proj,
                )
                continue
            if not proj.get("exists"):
                continue
            try:
                self._scan_project(proj["name"], Path(proj["path"]))
            except Exception as e:  # 单项目失败不拖垮整轮；低频节流告警（同 _loop 5 分钟纪律）
                # 键统一为项目路径（同 _prune_stale_caches 口径）；path 缺失/非法
                # 时退化用 name 记账并照常告警（MUST NOT 把本项目异常吞成静默，
                # 同本文件「瞬时失败不再静默」纪律）。name 键不在 live 路径集、
                # 当轮即被 _prune_stale_caches 清退不残留，故此形态每轮留痕一条——
                # 属配置形态异常，持续可见符合预期。
                try:
                    key = Path(proj["path"]).as_posix()
                except Exception:
                    # 兜底链最后一级：name 也缺（或为空/None）时再退化以
                    # repr(proj) 作记账键（与非 dict 条目分支同口径），保证
                    # 本异常分支自身永不静默。
                    key = proj.get("name") or repr(proj)
                if key:
                    self._warn_throttled(
                        self._proj_scan_warn, key,
                        "dashboard watcher 扫描项目 %s 失败: %s: %s",
                        # 条目形态异常（如缺 name 的 dict）正是进入本分支的常见
                        # 原因，日志参数不得再直接索引 proj["name"] 让错误处理
                        # 自身二次抛错、冒泡到 _loop 并拖垮本轮剩余项目扫描
                        # （code-review item 54720ac04b7f）；与上方 key 的兜底
                        # 口径对齐，异常处理分支自身不可抛。
                        proj.get("name") if isinstance(proj, dict) else proj,
                        type(e).__name__, e,
                    )
                continue
        # 项目集变化后剔除消失项目的缓存（长驻进程防无界累积）
        self._prune_stale_caches(projects)

    def _prune_stale_caches(self, projects: list):
        """projects_fn 返回集变化后，剔除已消失项目的全部缓存条目。

        全部项目级缓存统一以项目路径为键：项目从 registry 删除或更名（路径
        变化）后旧键不再残留，同目录更名也不会导致基线失效重建。仍在 registry
        但 exists=False 的项目保留缓存，路径恢复后基线继续有效。
        """
        live = set()
        for p in projects:
            # 非 dict 条目同下方异常 path 口径：跳过出 live 集（视同失效项，
            # 缓存照常清退），不让 AttributeError 逃出 scan_once 中断整轮清退
            if not isinstance(p, dict) or not p.get("path"):
                continue
            try:
                live.add(Path(p["path"]).as_posix())
            except Exception:  # path 非字符串真值等异常形态：跳过出 live 集即
                continue       # 可（同 scan_once 记账键的退化口径），不让单条
                               # 异常 path 逃出 scan_once 中断整轮清退
        for cache in (
            self._top_sigs,
            self._spec_dirs,
            self._last_summaries,
            self._log_sigs,
            self._iv_sigs,
            self._proj_scan_warn,
        ):
            for k in [k for k in cache if k not in live]:
                del cache[k]
        for k in [k for k in self._run_base if k[0] not in live]:
            del self._run_base[k]

    def _scan_project(self, name: str, proot: Path):
        skey = proot.as_posix()
        top_sigs = self._top_sigs.setdefault(skey, {})
        # 分发前基线快照（code-review item c7a66eed1049）：下方基线都是「先
        # 提交、后分发」，若签名提交、各扫描调用与 _handle_state_change 等
        # 处理器任一环节抛异常（由 scan_once 捕获、本轮分发终止），留在本轮
        # 新值的基线会让下轮签名比对不再触发、该轮变更就此丢失——与 run 通道
        # 「先读增量、成功后才推进基线」（item 522789f55ab8）的纪律不一致。
        # 异常时按快照回滚（见分发段 except），成功路径不进该分支、行为不变；
        # spec_dirs 快照同覆盖 _scan_spec_dirs 内逐 spec 的目录签名提交与删除。
        prev_top_sigs = dict(top_sigs)
        spec_dirs = self._spec_dirs.setdefault(skey, {})
        prev_spec_dirs = dict(spec_dirs)
        # 初始化轮标记（code-review item 430b112e9e99）：prev 快照为空 = 本项目
        # 尚无 spec 目录基线（daemon 启动或项目后挂载的首轮）。此轮 _scan_spec_dirs
        # 会因 prev_dsig 缺失把全部 spec 目录判为 changed，详情已随 _handle_state_change
        # 的 state 事件一次性下发（details 全量随事件携带）；再逐 spec 推 detail 是
        # O(N) 次文件级解析 + N 次广播，且首轮通常尚无 SSE 订阅者、事件多被丢弃
        # （前端初始全量本就走 REST）。初始化轮跳过逐 spec detail 广播；目录签名
        # 基线在 _scan_spec_dirs 内照常提交、摘要基线由 _handle_state_change 照常
        # 落盘，下轮起恢复正常逐 spec detail 推送。
        first_spec_scan = not prev_spec_dirs
        prev_summaries = self._last_summaries.get(skey)
        admin_changed = False

        # 签名提交与扫描段也纳入分发段同一 try（code-review item aa5a37ef177d）：
        # _scan_logs/_scan_runs/_scan_spec_dirs 内部只对 OSError 兜底，若在顶层
        # 签名已无条件提交之后抛出其他异常（MemoryError、_warn_throttled 内部
        # bug 等），异常虽被 scan_once 捕获留痕，已提交的顶层签名却不回滚——
        # 下轮签名比对不再触发，本轮 STATE.md/verify-progress/admin_alerts.json
        # 的变更既不广播也不会重推，直到文件再次变化。整段收进 try 后与下方
        # 回滚意图一致，扫描阶段的非 OSError 异常同样落回滚。
        try:
            # ── 第一级：顶层数据源签名（O(少数) stat） ──
            state_path = proot / ".fenix" / "STATE.md"
            sig = _file_sig(state_path)
            state_changed = sig != top_sigs.get("state")
            top_sigs["state"] = sig

            vp_changed = False
            vp_path = proot / ".fenix" / "verify-progress"
            vsig = _dir_sig(vp_path)
            if vsig != top_sigs.get("vp"):
                vp_changed = True
                top_sigs["vp"] = vsig

            admin_path = proot / ".fenix" / "admin_alerts.json"
            asig = _file_sig(admin_path)
            if asig != top_sigs.get("admin"):
                admin_changed = True
                top_sigs["admin"] = asig

            # 日志追加：fenix-harness.log append-only，目录签名不变但文件签名变，逐文件比对
            logs_changed = self._scan_logs(proot)

            # run 产物：小集合逐文件 size 比对（增量推送基线）
            run_changed = self._scan_runs(proot)

            # 集成验证台账（用户指令 m02998）：轮创建/phase/进度变化即时广播，
            # 时间轴节点不再等 30s 心跳
            iv_changed = self._scan_iv(proot)

            # 集成验证轮次会话的 run 记录（.fenix/iv/<spec>/round-<n>.run.jsonl）：
            # 与普通 run 同一 size 基线机制、同一 _handle_run_change——被订阅时推
            # run_events 增量，运行记录控件（ClaudeOutputPane）零改动复用
            run_changed |= self._scan_iv_runs(proot)

            # ── 第二级：spec 目录级签名（每轮 O(N) 目录 stat，不做文件级） ──
            spec_dir_changed, spec_removed = self._scan_spec_dirs(proot)

            # 汇总分发
            #   集成验证台账变化 → refresh（详情页节流重拉，时间轴节点即时上屏）。
            #   先于下方可抛异常的 _handle_state_change 广播（code-review item
            #   4d6e91f7e684）：_scan_iv 已提交 _iv_sigs 基线且该通道豁免回滚
            #   （见分发段 except 注释），广播若排在其后，异常轮既不广播、基线
            #   也不回滚，本轮 iv 变化就此静默丢失。仅 iv refresh 前移；日志
            #   空增量留在 handler 之后（见下方其门槛注释）。
            if iv_changed:
                self.hub.broadcast({"type": "refresh"})
            #   spec 内容/存在相关信号 → SummaryIndex 文件级 diff（新增/变更/删除）
            cur = None
            state_event_pushed = False
            if state_changed or vp_changed or spec_dir_changed or spec_removed:
                cur = self._handle_state_change(name, proot, removed=spec_removed)
                state_event_pushed = True
            #   仅日志变化 → 轻量空增量（前端不刷新列表；跑马灯等靠心跳校准）。
            #   MUST 留在 _handle_state_change 之后并沿用「本轮未推 state 事件」
            #   显式门槛（state_event_pushed）：log+state 同轮变化（如归档：
            #   项目日志追加 + STATE 条目迁出）时若抢先广播 specs=[] 空增量，
            #   前端会把列表刷空——上一轮 4d6e91f7e684 修复误将本段与 iv 广播
            #   一起前移引发回归（test_archive_state_migration evict 用例）。
            #   不以 cur 真值为门槛（code-review item a2714592d391）：
            #   parse_state 在无活跃 spec 时返回空 dict，空 dict 为 falsy，
            #   会把「已推 state 事件」误判为未推。空增量广播自身不可抛，排在
            #   handler 之后不影响上方 iv 广播的时序前提。
            if logs_changed and not state_event_pushed:
                self.hub.broadcast(
                    {
                        "project": name,
                        "type": "state",
                        "specs": [],
                        "details": {},
                        "overview": None,
                    }
                )
            # spec 目录变化额外推详情（列表摘要归 state 事件；详情供详情弹窗刷新）；
            # 传入本轮 _handle_state_change 已解析的 cur 复用（spec_dir_changed 非空
            # 时该 handler 必已执行，cur 非 None），避免 O(N) 次全量重解析。
            # 初始化轮（first_spec_scan）跳过：详情已随 state 事件一次性下发，
            # 逐 spec detail 广播在无基线首轮无消费价值（item 430b112e9e99）。
            if not first_spec_scan:
                for spec in spec_dir_changed:
                    self._handle_spec_change(name, proot, spec, cur=cur)
            for run_id in run_changed:
                self._handle_run_change(name, proot, run_id)
            if admin_changed:
                self._handle_admin_change(name)
        except Exception:
            # 回滚本轮已提交的基线（code-review item c7a66eed1049）：否则下轮
            # 签名与已提交基线相同、不再触发，本轮未推送成功的变更就此丢失。
            # 回滚覆盖从顶层签名提交、三个扫描调用到分发处理器全程（item
            # aa5a37ef177d）：各扫描函数内部只对 OSError 兜底，其余异常同样
            # 落进本 except 按快照回滚再上抛。
            # 连带回滚 _last_summaries（_handle_state_change 内先提交 diff 基线
            # 后广播，只回滚签名的话重触发轮会 diff 出空集、变更内容仍丢）。
            # 异常原样上抛，留痕与节流仍归 scan_once 的「瞬时失败不再静默」
            # 通道；已成功推送的通道被连带回滚时下轮重推同内容，前端本地归并
            # 幂等。
            # _log_sigs 有意豁免回滚（code-review item e16e86a9c266）：日志通道
            # 是轻量空增量广播（前端不刷新列表，跑马灯等靠心跳校准），回滚须在
            # _scan_logs 前多备一份逐项目快照并连带 stale 删除分支，复杂度不成
            # 比例；广播失败仅丢一次跑马灯刷新，心跳全量校准兜底。
            # _run_base 同样有意豁免回滚（code-review item 485a68e5452f）：基线
            # 推进严格后置于 _handle_run_change 内 read_run_events_between 成功
            # 之后（先读增量后推进基线），且 hub.broadcast 经 conn.send 全容错
            # 不抛错——「基线推进即事件已成功送达」的回滚安全前提由该时序固化；
            # 改动 _handle_run_change 的推进时序或 broadcast 异常面时须同步复核
            # 此前提，否则 run 增量事件会静默丢失。
            # _iv_sigs 同样有意豁免回滚（code-review item 0941d97452f4）：与
            # _log_sigs 同为轻量 refresh 信号通道（iv 变化只广播 refresh，详情
            # 页节流重拉），_scan_iv 先提交基线再返回，refresh 广播紧随其后、
            # 先于可抛异常的 _handle_state_change（item 4d6e91f7e684：广播原排
            # 在状态处理之后，异常轮基线已推进而广播被吞，iv 增量静默丢失，故
            # 前移），回滚安全前提与 _run_base 同构——hub.broadcast 经 conn.send
            # 全容错不抛错，基线推进即送达；改动 broadcast 异常面、_scan_iv 提交
            # 时序或该广播在分发段的位置时须同步复核此前提，否则 iv 时间轴增量
            # 会静默丢失。
            top_sigs.clear()
            top_sigs.update(prev_top_sigs)
            spec_dirs.clear()
            spec_dirs.update(prev_spec_dirs)
            if prev_summaries is None:
                self._last_summaries.pop(skey, None)
            else:
                self._last_summaries[skey] = prev_summaries
            raise

    # ── 第二级：spec 目录签名跳层 ────────────────────────────

    def _scan_spec_dirs(self, proot: Path) -> tuple:
        """枚举 changes/ 下全部 spec 目录，目录级签名跳层。

        返回 (changed: set[str], removed: set[str])。目录签名未变 → 跳过该 spec
        的文件级 stat（跳层核心）。文件级最终判定交给 _handle_state_change 经
        SummaryIndex 完成（文件级签名 + 只重算变化 spec）。
        """
        changes = proot / "spec" / "changes"
        spec_dirs = self._spec_dirs.setdefault(proot.as_posix(), {})
        changed = set()
        removed = set()

        seen = set()
        try:
            entries = list(changes.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            # 目录确实不存在（ENOENT/ENOTDIR，含 changes 路径是文件）：seen 空
            # 集触发全量 removed 是正确语义，MUST NOT 进下方「探测失败」分支。
            entries = []
        except OSError as e:
            # 探测/枚举瞬时失败（EACCES/EMFILE 等）MUST NOT 等同「目录被清空/
            # 移除」：seen 为空会把缓存里全部 spec 误判成 removed、广播整表
            # summary:null 删除行，下轮恢复又全量推回。跳过本轮删除判定
            # （缓存原样保留），告警经 _warn_throttled 节流。注意此处 MUST NOT
            # 经 _is_dir 判断 changes：那会把探测失败也按「非目录」吞成 seen
            # 空集，绕开本守卫（同 iterdir 瞬时失败形态）。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 枚举项目 %s spec/changes 目录失败，"
                "跳过本轮删除判定: %s: %s",
                proot, type(e).__name__, e,
            )
            return set(), set()
        for d in entries:
            try:
                is_dir = d.is_dir()
            except OSError as e:
                # 条目级探测失败（EIO/EACCES 等）MUST NOT 等同「非目录」（code-review
                # item 723e418a95ab）：按 False 吞掉会让该条目进不了 seen，下方
                # stale 清理随之误判该 spec 被删除并广播 summary:null 删除行、
                # 下轮恢复又全量推回——与上方 iterdir OSError 守卫同族形态。此处
                # 区分「探测失败」与「确实非目录」：补齐 seen（缓存原样保留、
                # 跳过本轮删除判定，语义同 iterdir 分支），告警经 _warn_throttled
                # 节流。
                seen.add(d.name)
                self._warn_throttled(
                    self._proj_scan_warn, proot.as_posix(),
                    "dashboard watcher 项目 %s spec 条目 %s 探测失败，"
                    "跳过本轮删除判定: %s: %s",
                    proot, d.name, type(e).__name__, e,
                )
                continue
            if not is_dir:
                continue
            sname = d.name
            seen.add(sname)
            dsig = _dir_sig(d)
            if dsig is None:
                continue
            prev_dsig = spec_dirs.get(sname)
            spec_dirs[sname] = dsig
            if prev_dsig is None or prev_dsig != dsig:
                changed.add(sname)
        for stale in [k for k in spec_dirs if k not in seen]:
            del spec_dirs[stale]
            removed.add(stale)
        return changed, removed

    # ── runs / logs / admin（小集合逐文件比对） ──────────────

    def _scan_runs(self, proot: Path) -> set:
        """run 产物：沿用既有 size 基线机制，返回应触发 _handle_run_change 的 run_id。

        活跃 runs 目录有界性由「终态即移出」保证（daemon 周期保留清理把终态
        移入归档）；归档目录由「无主产物天龄兜底 + SPEC 归档即清理」保持有界
        （fix-run-cleanup-attach-spec-archive D1/D2）——逐文件 stat 成本恒定。
        """
        runs_dir = proot / ".fenix" / "runs"
        try:
            runs_dir_present = runs_dir.is_dir()
        except OSError as e:
            # 探测瞬时失败（EACCES/EIO 等）MUST NOT 等同「目录被清空/移除」
            # （code-review item da9b16179343）：单次探测失败即清零本项目全部
            # _run_base 基线，目录恢复可读后被订阅 run 在不可读窗口内追加的
            # 事件字节既不推增量也不发 reset（基线按 prev is None 在当前 size
            # 重建），订阅端静默漏事件直至重开面板走 REST 重拉。基线原样保留、
            # 跳过本轮 run 比对（语义同 _scan_spec_dirs 的 iterdir OSError 守卫
            # 与下方 glob OSError 分支），告警经 _warn_throttled 节流。此处
            # MUST NOT 经 _is_dir 判断：那会把探测失败也吞成「确证缺失」绕开
            # 本守卫。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 探测项目 %s runs 目录失败，跳过本轮 run 比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return set()
        if not runs_dir_present:
            # 目录整体缺失（is_dir() 返回 False = 确证不存在，ENOENT/ENOTDIR
            # 已被 pathlib 内部吞掉）= 其中全部 run 文件已消失（code-review
            # item 4cbe9b92ade6）：先清掉本项目 _run_base 基线再返回，键口径同
            # 末尾 stale 清理与 _prune_stale_caches；否则目录被整体删除（手工
            # 清理/项目重置）而项目仍在 registry 时，旧 run_id 基线无主残留。
            # 目录重建后同名 run 首见（prev is None）仅建立基线、不推送事件；
            # 既有内容靠前端 REST 重拉/心跳校准兜底（code-review item 085777adc01e）。
            for k in [k for k in self._run_base if k[0] == proot.as_posix()]:
                del self._run_base[k]
            return set()
        run_changed = set()
        try:
            run_files = list(runs_dir.glob("*.jsonl"))
        except OSError as e:
            # 瞬时失败（EACCES/EMFILE 等）不再静默（code-review item e2decbb39a72）：
            # 「本轮无变化」与「扫描失败」必须可从日志区分，否则瞬时故障导致该轮
            # run 变化漏检且无从排查。直接返回、不动 _run_base 基线（基线保留即
            # 不会把已有 run 误判清退，语义同 _scan_spec_dirs 跳过本轮删除判定）；
            # 告警经 _warn_throttled 节流（键为项目路径，随 _prune_stale_caches
            # 清退）。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 枚举项目 %s runs 目录失败，跳过本轮 run 比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return set()
        active = set()
        for p in run_files:
            run_id = p.stem
            active.add(run_id)
            try:
                size = p.stat().st_size
            except FileNotFoundError:
                # ENOENT = 文件被并发删除（daemon 周期清理移入归档等）属正常
                # 竞态噪音，保持静默 continue（改动前语义不变）。
                continue
            except OSError as e:
                # 非 ENOENT 的 stat 失败（EACCES/EIO 等持续性异常）不再静默
                # （code-review item 99bf72d2f32d）：该 run 的增量事件会持续
                # 漏检且无从排查，告警经 _warn_throttled 节流（键为项目路径，
                # 对齐同函数探测/glob 分支口径，随 _prune_stale_caches 清退）。
                self._warn_throttled(
                    self._proj_scan_warn, proot.as_posix(),
                    "dashboard watcher stat 项目 %s run 文件 %s 失败，跳过本轮该 run 比对: %s: %s",
                    proot, p, type(e).__name__, e,
                )
                continue
            key = (proot.as_posix(), run_id)
            prev = self._run_base.get(key)
            if prev is None or size != prev["size"]:
                run_changed.add(run_id)
        for k in [k for k in self._run_base if k[0] == proot.as_posix() and k[1] not in active]:
            del self._run_base[k]
        return run_changed

    def _scan_iv_runs(self, proot: Path) -> set:
        """集成验证轮次会话的 run 记录：size 基线比对，返回应触发 _handle_run_change
        的 run_id（``iv-<spec>-<round>``）。

        与 _scan_runs 同一机制，只是枚举范围换成轮次目录：每 spec 子目录下的
        ``round-<n>.run.jsonl``。文件不在 .fenix/runs 顶层（避免被 liveness 补写、
        归档与 run 列表当成在飞 run），故 _scan_runs 看不到它。轮次目录随 SPEC
        归档被清理时文件消失——基线按「本轮未出现即清退」口径同步。
        """
        iv_dir = proot / ".fenix" / "iv"
        try:
            if not iv_dir.is_dir():
                for k in [k for k in self._run_base
                          if k[0] == proot.as_posix() and k[1].startswith("iv-")]:
                    del self._run_base[k]
                return set()
            records = []
            for spec_d in sorted(iv_dir.iterdir()):
                if spec_d.is_dir():
                    records.extend(spec_d.glob("round-*.run.jsonl"))
        except OSError as e:
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 枚举项目 %s 集成验证轮次记录失败，跳过本轮比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return set()
        changed = set()
        active = set()
        for p in records:
            run_id = f"iv-{p.parent.name}-{p.name[len('round-'):-len('.run.jsonl')]}"
            active.add(run_id)
            try:
                size = p.stat().st_size
            except FileNotFoundError:
                continue  # 并发清理（SPEC 归档）属正常竞态噪音
            except OSError as e:
                self._warn_throttled(
                    self._proj_scan_warn, proot.as_posix(),
                    "dashboard watcher stat 项目 %s 轮次记录 %s 失败，跳过本轮该记录比对: %s: %s",
                    proot, p, type(e).__name__, e,
                )
                continue
            key = (proot.as_posix(), run_id)
            prev = self._run_base.get(key)
            if prev is None or size != prev["size"]:
                changed.add(run_id)
        for k in [k for k in self._run_base
                  if k[0] == proot.as_posix() and k[1].startswith("iv-") and k[1] not in active]:
            del self._run_base[k]
        return changed

    def _scan_iv(self, proot: Path) -> bool:
        """集成验证轮台账（.fenix/iv/**）签名比对；任一变化返回 True。

        用户指令（2026-12-06 m02998 追加）：触发集成验证后时间轴节点必须
        即时出现——车道台账（轮创建/phase 推进/progress.jsonl 追加）不在
        既有数据源集合内，变化只能靠 30s 心跳兜底才上屏。两级轻指纹：
        .fenix/iv 顶层 + 每 spec 子目录（原子替换更新目录 mtime，可捕获
        轮创建/台账更新）；spec 目录内逐文件签名捕获 progress.jsonl 追加
        （append 不更新目录 mtime）。iv 树有界（每 spec 轮次数十个文件），
        每秒 stat 成本可忽略。变化广播 refresh（详情页 500ms 节流重拉 +
        ETag，时间轴节点/phase 即时上屏）。
        """
        iv_dir = proot / ".fenix" / "iv"
        try:
            if not iv_dir.is_dir():
                # 整目录缺失 = 本项目无集成验证轮：清基线（口径同 _scan_logs
                # 的目录消失分支），恢复后按新增处理
                if self._iv_sigs.pop(proot.as_posix(), None) is not None:
                    return True
                return False
            sigs = {}
            for spec_d in sorted(iv_dir.iterdir()):
                if not spec_d.is_dir():
                    sigs[spec_d.name] = _dir_sig(spec_d)
                    continue
                inner = [_dir_sig(spec_d)]
                for f in sorted(spec_d.iterdir()):
                    fsig = _file_sig(f)
                    inner.append((f.name, fsig))
                sigs[spec_d.name] = tuple(inner)
        except OSError as e:
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 扫描项目 %s 集成验证台账失败，跳过本轮比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return False
        key = proot.as_posix()
        if sigs != self._iv_sigs.get(key):
            self._iv_sigs[key] = sigs
            return True
        return False

    def _scan_logs(self, proot: Path) -> bool:
        """fenix-harness*.log 文件签名比对；任一变化（追加/轮转）返回 True。"""
        logs_dir = proot / ".fenix" / "logs"
        try:
            logs_dir_present = logs_dir.is_dir()
        except OSError as e:
            # 探测瞬时失败（EACCES/EIO 等）MUST NOT 等同「目录被清空/移除」
            # （code-review item da9b16179343）：单次探测失败即 pop 整张
            # _log_sigs 子表，目录恢复可读后下轮按全量未知文件误报 changed、
            # 多发一次空增量广播。签名缓存原样保留、跳过本轮 log 比对（语义同
            # _scan_spec_dirs 的 iterdir OSError 守卫与下方 glob OSError 分支），
            # 告警经 _warn_throttled 节流。此处 MUST NOT 经 _is_dir 判断：那会
            # 把探测失败也吞成「确证缺失」绕开本守卫。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 探测项目 %s logs 目录失败，跳过本轮 log 比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return False
        if not logs_dir_present:
            # 目录整体缺失（is_dir() 返回 False = 确证不存在，ENOENT/ENOTDIR
            # 已被 pathlib 内部吞掉）= 其中全部日志已消失（code-review item
            # 4cbe9b92ade6）：先清掉本项目 _log_sigs 整张子表再返回，键口径同
            # 末尾 stale 清理与 _prune_stale_caches；否则目录被整体删除后旧
            # 日志路径签名无主残留。下轮目录恢复由下方 setdefault 重建空子表。
            self._log_sigs.pop(proot.as_posix(), None)
            return False
        cache = self._log_sigs.setdefault(proot.as_posix(), {})
        changed = False
        try:
            log_files = list(logs_dir.glob("fenix-harness*.log"))
        except OSError as e:
            # 瞬时失败（EACCES/EMFILE 等）不再静默（code-review item e2decbb39a72）：
            # 「本轮无变化」与「扫描失败」必须可从日志区分，否则瞬时故障导致该轮
            # log 变化漏检且无从排查。签名缓存原样保留，下轮恢复后变化照常补检；
            # 告警经 _warn_throttled 节流（键为项目路径，随 _prune_stale_caches
            # 清退）。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 枚举项目 %s logs 目录失败，跳过本轮 log 比对: %s: %s",
                proot, type(e).__name__, e,
            )
            return False
        seen = set()
        for p in log_files:
            pkey = str(p)
            seen.add(pkey)
            sig = _file_sig(p)
            if sig is None:
                continue
            if cache.get(pkey) != sig:
                cache[pkey] = sig
                changed = True
        for stale in [k for k in cache if k not in seen]:
            del cache[stale]
            changed = True
        return changed

    # ── 变化处理 ─────────────────────────────────────────────

    def _handle_state_change(self, name: str, proot: Path, removed: set | None = None):
        """增量 state 事件（dashboard-incremental-watcher D2/D3）。

        变化发生后经 SummaryIndex.get() 做文件级签名比对（未变直返缓存、变化只
        重算），再把新摘要与上次广播基线 diff——specs 只列新增/变更/删除。
        overview 不再由 watcher 计算下发（D3：前端本地归并统计，30s 心跳校准）。
        返回本次解析的 parse_state 结果，供同轮 _handle_spec_change 复用，
        避免每个变更 spec 各自重跑一次全量解析（item fd29e3eecc0d）。
        """
        removed = removed or set()
        cur = dashboard_data.parse_state(proot)

        state_sig = _file_sig(proot / ".fenix" / "STATE.md")
        try:
            summaries = self.summary_index.get(proot, cur, state_sig=state_sig)
        except Exception as e:
            # 索引兜底失败不再静默（code-review item 9c261607b08d）：回退全量
            # 重算的降级语义保留，但「索引故障退化为 O(N) 重算」与「索引正常
            # 命中」必须可从日志区分（口径同下方详情组装失败 item 74be430c66cb），
            # 否则索引持续抛错时每轮静默退化、扫描成本上升且无从排查。告警经
            # _warn_throttled 节流（键为项目路径，随 _prune_stale_caches 清退）。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 索引摘要失败（回退全量重算）: %s: %s",
                type(e).__name__, e,
            )
            summaries = [dashboard_data.spec_summary(proot, s, e) for s, e in cur.items()]
        new_map = {s.get("name"): s for s in summaries}
        prev_map = self._last_summaries.get(proot.as_posix(), {})

        specs_out = []
        details = {}
        # 变更/新增：specs 只列与上次基线不同的 spec（携带实时摘要），
        # details 仅含变更 spec 的详情（D2：只带变更 spec）
        for spec in sorted(new_map):
            if prev_map.get(spec) == new_map[spec]:
                continue  # 未变：不推
            specs_out.append({"spec": spec, "summary": new_map[spec]})
            entry = cur.get(spec)
            if entry is not None:
                try:
                    d = dashboard_data.spec_detail(proot, spec, entry)
                    d["project"] = name
                    details[spec] = d
                except Exception as e:
                    # 详情组装失败不再静默（code-review item 74be430c66cb）：
                    # 按空 detail 降级继续的语义保留，但「解析失败」与「确实无
                    # 详情」必须可区分（口径同 event_bus.py item 586896a04cd5），
                    # 否则仪表盘数据异常无从从日志反推原因（避免 STATE.md
                    # 频繁变更且某 spec 详情持续失败时每轮刷屏——与
                    # _handle_spec_change 同款失败处理对齐，item c6c944d1a694）。
                    # 告警经 _warn_throttled 节流。
                    self._warn_throttled(
                        self._proj_scan_warn, proot.as_posix(),
                        "dashboard watcher 组装 spec %s 详情失败（详情缺省继续）: %s: %s",
                        spec, type(e).__name__, e,
                    )
        # 删除：上次基线有、合并基线（SummaryIndex D4 活跃 ∪ 清单）无的 spec
        # → summary:null 标记。目录级 removed 信号（spec/changes/<name>/ 被移入
        # 归档目录）只在合并基线不含该 spec 时才算删除——迁出后基线已含归档
        # 摘要，上方变更循环会以 archived 行推送，目录级信号再推 null 会覆盖
        # 刚合并的行、前端本地表把它删到下次全量加载才恢复（验证轮 BUG-01：
        # web-ui-archive-evict-archived-view；与 summary.py 合并单点注释的约定
        # 「watcher 的 diff 基线不再把迁出误判为删除行」对齐）。
        deleted = (set(prev_map) - set(new_map)) | {s for s in removed if s not in new_map}
        for spec in sorted(deleted):
            specs_out.append({"spec": spec, "summary": None})

        self._last_summaries[proot.as_posix()] = new_map
        self.hub.broadcast(
            {
                "project": name,
                "type": "state",
                "specs": specs_out,
                "details": details,
                "overview": None,
            }
        )
        return cur

    def _handle_spec_change(self, name: str, proot: Path, spec: str, cur: dict | None = None):
        """单个 SPEC 自己的文件变化：推送该 SPEC 详情（detail 事件）。

        cur: 同轮 _handle_state_change 已解析的 parse_state 结果（复用避免每个
        变更 spec 各自重跑一次 O(全树) 全量解析，item fd29e3eecc0d）；None
        （无基线可复用）时才兜底自解析一次。
        """
        if cur is None:
            cur = dashboard_data.parse_state(proot)
        entry = cur.get(spec)
        if entry is None:
            return
        try:
            d = dashboard_data.spec_detail(proot, spec, entry)
        except Exception as e:
            # 详情组装失败不再静默（code-review item f8e2f0e599a7）：与
            # _handle_state_change 的详情失败留痕（item 74be430c66cb）同口径，
            # 「解析失败」与「确实无详情」必须可区分，否则 detail 通道持续失败
            # 时前端详情弹窗静默不刷新、无从从日志反推原因。告警经
            # _warn_throttled 节流。
            self._warn_throttled(
                self._proj_scan_warn, proot.as_posix(),
                "dashboard watcher 组装 spec %s 详情失败（detail 事件跳过推送）: %s: %s",
                spec, type(e).__name__, e,
            )
            return
        d["project"] = name
        self.hub.broadcast({"project": name, "type": "detail", "spec": spec, "data": d})

    def _handle_run_change(self, name: str, proot: Path, run_id: str):
        """run 产物文件变化：状态转换推 run_meta；被订阅的 run 推增量事件。

        文件定位经 data 层单点 ``resolve_run_file``：普通 run 在 .fenix/runs（或
        archive），集成验证轮次会话（``iv-`` 前缀）在其轮次目录——两者同一基线、
        同一广播形态。
        """
        run_file = dashboard_data.resolve_run_file(proot, run_id)
        try:
            size = run_file.stat().st_size
        except OSError:
            return
        key = (proot.as_posix(), run_id)
        prev = self._run_base.get(key)

        if prev is None:
            # 首次见到：仅建立基线（含状态），不推送（弹窗初始已通过 REST 拉到尾部）
            self._run_base[key] = {"size": size, "status": self._classify(run_file)}
            return

        prev_size = prev["size"]
        if size == prev_size:
            return
        if size < prev_size:
            # 文件被截断/轮转：重置基线；订阅方收到 reset 后应重新拉取尾部
            status = self._classify(run_file)
            self._run_base[key] = {"size": size, "status": status}
            if self.hub.is_watched(run_id):
                self.hub.broadcast(
                    {
                        "project": name,
                        "type": "run_events",
                        "run_id": run_id,
                        "status": status,
                        "reset": True,
                    }
                )
            return

        # 正常增长：基线对所有活跃 run 持续维护（status 转换广播不依赖订阅，
        # 且未订阅 run 也需跟踪 size，保证订阅后首轮增量起点正确）
        status = self._classify(run_file)
        advanced = False
        # 预置空列表：订阅 run 增量读取失败（read_run_events_between 返回
        # None）时安静保留旧基线不推送、下轮重读同一区间，避免下方
        # if new_events: 引用未绑定名中断本轮项目扫描（code-review item 62a3aadf31f2）。
        new_events = []

        if self.hub.is_watched(run_id):
            # 仅被订阅的 run 才读取新增字节并解析事件。先读增量、成功后才推进
            # 基线：read_run_events_between 读失败（并发归档/移除等 OSError）
            # 返回 None 区别于「无新增」的 []，此时保留旧基线，下一轮扫描
            # 重读同一区间，避免这段事件被永久跳过（item 522789f55ab8）。
            # 基线推进用读取返回的实际终止偏移而非本轮 stat 的 size：读取完成
            # 晚于 stat，stat 与读完成之间追加的字节本轮已解析推送，若基线停在
            # stat 值，下轮扫描会重读同一区间造成重复事件（item 098ae174254b）。
            result = dashboard_data.read_run_events_between(proot, run_id, prev_size)
            if result is not None:
                new_events, read_end = result
                advanced = True
                self._run_base[key] = {"size": read_end, "status": status}
        else:
            new_events = []
            advanced = True
            self._run_base[key] = {"size": size, "status": status}

        if new_events:
            self.hub.broadcast(
                {
                    "project": name,
                    "type": "run_events",
                    "run_id": run_id,
                    "status": status,
                    "events": new_events,
                }
            )
        if advanced and status != prev["status"]:
            # 状态转换（running→done/error）：run 元数据/时间轴需刷新。
            # 与基线推进绑定：读取失败窗口内保留旧基线，不重复广播同一转换，
            # 待下轮重读成功、基线推进后补发一次。
            self.hub.broadcast(
                {
                    "project": name,
                    "type": "run_meta",
                    "run_id": run_id,
                    "status": status,
                }
            )

    def _handle_admin_change(self, name: str):
        """admin_alerts.json 变化（add-admin-invoke-dialog）：广播轻量通知。"""
        self.hub.broadcast({"project": name, "type": "admin_activities"})

    @staticmethod
    def _classify(run_file: Path) -> str:
        """按产物最后几行判定运行终态（与 data.get_runs 一致，只读尾部 4KB）。"""
        lines = dashboard_data.read_run_lines(run_file, max_lines=3)
        return dashboard_data.classify_run(lines)
