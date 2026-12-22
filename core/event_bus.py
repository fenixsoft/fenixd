"""
event_bus.py — File-system event monitoring for Fenix Harness.

Watches STATE.md for changes using a checksum polling loop (2s tick,
exponential backoff on persistent read failures) and dispatches internal
events to the PM Engine. Includes periodic full-scan fallback.
"""

import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Dict, Optional

# 依赖闸门接受态（fix-dispatch-wakeup-gap D2 单点口径）：与
# PMEngine._dependencies_satisfied 共用同一常量，杜绝「闸门说满足、唤醒说
# 不够」的双口径漂移——EventBus 仅据此识别「转入接受态」这一事实。
from core.pm_engine.engine import DEPENDENCY_ACCEPTED_STATUSES  # noqa: E402
from core.pm_engine.promotion import TASKS_LINT_MSG_PREFIX  # noqa: E402
from core.state_machine import (  # noqa: E402
    PUSH_BACKOFF_NEXT_RETRY_AT_FIELD,
    PUSH_NA_FIELD,
)
from core.verify_engine.path_safety import safe_component  # noqa: E402

# ── admin run id 的 spec 段全等判定（code-review item 91607da92bcd）──────────
# run id 由 maintenance_runs._unique_admin_run_id 构造为 ``admin-<spec>-<epoch>``
# （epoch = 纯数字秒级时间戳，现 10 位；撞名退避追加 ``-<n>``；在跑进程表键还
# 可能带 ``-a<n>``/``-r<n>`` attempt/瞬态重试后缀）。spec 名可含连字符且互为
# 前缀（fix-x 与 fix-x-2），``startswith("admin-<spec>-")`` 会把 fix-x-2 的
# run 记到 fix-x 头上，令 fix-x 的 verifier 重验派发被错误互斥且无自愈；故以
# 「epoch 段 ≥10 位数字」锚定 id 边界、贪婪取最长 spec 段后做**全等**比较
# （spec 名自身以连字符+数字结尾，如 fix-2，不会被误剥进 id 段）。
_ADMIN_RUN_ID_RE = re.compile(
    r"^admin-(?P<spec>.+)-\d{10,}(?:-\d+)*(?:-[a-z]\d+)*$"
)


def _admin_run_id_matches_spec(run_id, spec: str) -> bool:
    """run id 是否为该 spec 的 admin run（解析 spec 段全等，非前缀匹配）。"""
    m = _ADMIN_RUN_ID_RE.match(str(run_id))
    return m is not None and m.group("spec") == spec


# ── poll_interval 数值归一单点实现（code-review item b0d3b024cb79）──────────
# start() 启动基准与 _periodic_scan_loop 热读此前各持一份同构归一（仅靠注释
# 互指声明同口径，异常捕获族已差异化演进），抽到模块级单点维护：后续新增
# 归一规则（如上限钳制）只改这里，不再人工同步两处。差异化的告警行为不绑死
# 在助手里——start() 的一次性 warning 由调用方归一后对比原值自行补充。
def _normalize_poll_interval(raw, default: float = 30.0) -> float:
    """schedule.poll_interval_minutes 数值归一（启动基准与热读共用口径）。

    - bool 短路（code-review dad135f3082a）：bool 是 int 子类，float(True)=1.0
      且通过 isfinite，YAML ``poll_interval_minutes: true`` 会以 1 分钟间隔
      跑周期扫描而非回缺省——加载层（config._validate）对该键硬拒 bool，
      此处兜住绕过加载校验直改 config dict 的旁路，与 fast_track_result /
      config 层的既有 bool 拒绝口径对齐；
    - float 转换 + isfinite 校验（code-review 67c654146188）：拒绝 nan
      （.nan 经 float() 解析为 nan、比较恒 False 穿透 max()，sleep(nan) 抛
      ValueError）与 ±inf（YAML .inf / 1e400 溢出字面量），与 config.py
      既有 isfinite 防御范式同口径；
    - 非正回退（code-review 8b55132344f1）：负值/0 可过 float/isfinite，
      加载层对该键 must be positive 硬拒 <=0——否则热读 sleep 下限兜成
      30 秒一轮全扫、启动日志还会打印误导间隔；
    - 异常捕获族取两处实现并集：TypeError/ValueError（值非数值，如手改
      YAML 写成 "abc"，原样透传 max()/sleep() 同样抛）、AttributeError
      （热读 .get 链遇段级损坏；start() 处 schedule 先经 isinstance dict
      降级不会触发，并入无害）、OverflowError（超出 float 表示范围的整数
      如 400 位数字，math.isfinite 对同形态 int 同样抛）。

    失效形态统一回退 ``default``（两处调用均取缺省 30.0）；缺失键的回退
    （热读为启动透传的 interval_minutes）由调用方经 dict .get 预先施加，
    不进本助手。返回恒为正有限 float，调用方透传 sleep() 无再抛风险。
    """
    try:
        if isinstance(raw, bool):
            return default
        value = float(raw)
        if math.isfinite(value) and value > 0:
            return value
    except (TypeError, ValueError, AttributeError, OverflowError):
        pass
    return default


# ── 线程复用守卫的有界 join 探测窗（code-review item 6b19b00fad85）──────────
# 对齐姊妹文件 core/dashboard/watcher.py 的同名先例（_REUSE_PROBE_SECONDS，
# 其注释引用 code-review item ef54032f6647）：is_alive() 命中后先做一次有界
# join 探测，垂死线程（已读到 _running=False、正处退出收尾）在窗内真正终止
# 则落到新建分支，超时才按存活复用。只需覆盖「正在退出但尚未终止」的亚毫秒
# 级收尾窗，取值远大于该窗即可；正常运行的线程不会在窗内退出。不跨模块导入
# dashboard 层常量（core 不反向依赖 dashboard），与先例同值同义、两侧取值
# 须同改。
_REUSE_PROBE_SECONDS = 0.2


# tasks.md 即时唤醒的识别短语（evo-promotion-lint-wakeup 2.1）：全库唯一
# 生成点为 core/pm_engine/promotion.py 的 tasks 段 lint 消息前缀。STATE error
# 是三类 lint 消息按固定顺序「；」join 的拼接串（Deliverables 段恒居首、
# tasks 段第二），「Deliverables+tasks」双违规 spec 的 error 以 Deliverables
# 段开头——识别必须用子串匹配而非前缀匹配，否则恰属人工起草高发形态的
# 组合违规 spec 会漏纳；子串亦不误纳其他 drafted 错误（短语唯一生成点）。
# 单源化（code-review item 96cf07eec4a5）：字面已收敛为 promotion.py 导出的
# TASKS_LINT_MSG_PREFIX（生成点与消费点共用同一常量，措辞漂移不再使唤醒
# 通道静默失效），本名保留为模块内消费别名，上方子串匹配口径注释仍适用。
_TASKS_LINT_WAKE_PHRASE = TASKS_LINT_MSG_PREFIX


class EventBus:
    """
    Monitor STATE.md for changes and dispatch events to PM Engine.

        Uses polling + checksum comparison (2s tick) for cross-platform
    compatibility — no inotify, pure polling on all platforms.
    """

    def __init__(
        self, state_path: Path, state_machine, pm_engine, config, logger, hook_dispatcher=None
    ):
        self.state_path = Path(state_path)
        self.state_machine = state_machine
        self.pm_engine = pm_engine
        self.config = config
        self.logger = logger
        # add-spec-hooks D1/D8：可选 hook 分发回调（HookEngine.dispatch）。
        # 未注入则行为与现状一致——状态机与 EventBus 不产生对 hook 引擎的硬依赖。
        self.hook_dispatcher = hook_dispatcher

        self._running = False
        self._watch_thread = None
        self._scan_thread = None
        self._initial_scan_thread = None
        # start()/stop()/start_initial_scan() 生命周期互斥锁（code-review item
        # b132dba07358）：把「判活 + 有界 join 探测 + _running 置位/复位 + 线程
        # 换装」包成原子段，防两个调用方并发 start() 同时通过「thread 为 None/
        # 已退出」判定、各自新建 watch/scan/初扫线程并发双跑（重复派发/双倍清
        # 扫）。对齐姊妹类 dashboard/watcher.py 的同名先例（其注释引用
        # code-review item 0ff8a8b9beb9/81d5aa0975c8/cff3713d1bbe）。_running
        # 是 GIL 原子的布尔标志、三条循环线程读它不持锁；锁只保护上述复合判定
        # 与生命周期双方的置位/复位。锁内 join 的有界等待（复用探测 0.2s /
        # stop 至多 2+0.5+1s）在并发调用时表现为后到者串行等先到者完成——正是
        # 复用语义所需，且三条循环线程自身不获取该锁（只取 _state_lock，持本锁
        # 取 _state_lock 方向单一、无锁序环），无死锁路径。
        self._lifecycle_lock = threading.Lock()
        self._last_checksum = None
        self._known_specs: Dict[str, str] = {}  # spec_name → status (last known)
        # 并发保护（code-review item c076ad6c840c）：``_known_specs`` 的
        # 「读旧值 → diff → 整体重写」是一段 read-modify-write 临界区，由三条
        # 线程共享——``_watch_loop``、``_periodic_scan_loop``（→ _dispatch_changes）、
        # ``fenix-harness-initial-scan``。无锁时两个重叠轮次会（a）读到同一 old_status 而
        # **重复派发**同一状态迁移（重复 spec_* 事件 / hook 回调），或（b）一方的
        # ``_update_known_state`` 重写覆盖另一方刚建立的快照，使迁移双方都观测不到、
        # 事件被静默丢弃到下一轮全扫。``_dispatch_changes`` 对 PM Engine 非幂等，
        # 故整段临界区持锁（见 _state_lock）。
        # 锁内取读数（code-review item 8780d9734a12）：diff 所依据的盘上读数
        # 同样须在临界区内取得（_dispatch_changes 持锁后重读、_update_known_state
        # 直接锁内 read_all）——锁外预读的快照可能被另一线程的整轮派发甩开，
        # 对陈旧读数 diff 会产生「快照新 → 读数旧」的逆向迁移事件。
        self._state_lock = threading.RLock()
        # 回缩守卫的「上一轮读数」锚（code-review item 9065a4c92064）：最近一次
        # 非空读数的条目数，由 _build_known_snapshot 每次调用刷新（含守卫触发
        # 轮）。与 ``_known_specs`` 同由 _state_lock 串行化（两条调用链均持锁）。
        # 仅存内存：daemon 重启后 start() 以空 prev_known 冷启动重建基线，守卫
        # 天然旁路、读数即真相，持久化该计数无收益。
        self._last_read_specs_count = 0
        # 残缺读回缩守卫的「连续两轮一致」确认锚（code-review item
        # 88ef661cbf0b）：上一次被守卫拦截轮的读数条目数（None=上一轮不处于
        # 收缩区间）。守卫判据要求连续两轮读数一致处于同一收缩区间才放行
        # 收敛，只由 ``_build_known_snapshot`` 写（名单侧经共用判据助手只读，
        # 调用序契约见 ``_dispatch_changes``）；与读数锚同由 _state_lock
        # 串行化（两条调用链均持锁），仅存内存，重启后随守卫冷启动旁路。
        self._shrink_pending_count = None
        # tasks.md 变化即时唤醒面（evo-promotion-lint-wakeup 2.1/2.2）：
        # ``_tasks_wake_list`` 为「drafted 且 STATE error 含 tasks.md lint
        # 短语」的 spec 名单（name → 最近一次读到的 entry），由
        # _dispatch_changes 随每轮 diff 整体刷新——监视面按名单预过滤，2 秒
        # 轮询只对至多个位数 spec 做 tasks.md 读，不对全量 spec 目录常驻扫描。
        # ``_tasks_wake_checksums`` 记录名单内 spec 的 tasks.md 最近 checksum：
        # 首见只登记不触发（当前文件内容正是 STATE error 所载 lint 拒绝的
        # 成因），此后 checksum 变化才触发重评；lint 仍败重写同值 error 时
        # checksum 未变，联合（error 值 + checksum）去重即同值抑制——不重复
        # 触发、不重复打日志。并发契约（code-review item 2514651f9ade，原
        # 「写侧全由 _state_lock 串行化」表述失真已修正）：写侧两条路——
        # _dispatch_changes 对 _tasks_wake_list 整体替换字典对象（_state_lock
        # 串行化）；_check_tasks_wakeup（watch 线程单写者）对
        # _tasks_wake_checksums 首见登记/变更更新与 _tasks_wake_read_failed
        # 增删为无锁单操作写，依赖 GIL 单操作原子性与单写线程前提。读侧对
        # 旧字典快照迭代，无锁安全。勿据「写侧全锁」旧注释在本表上加无锁
        # 读改写逻辑——跨操作读改写不受 GIL 原子性保护。
        self._tasks_wake_list: Dict[str, dict] = {}
        self._tasks_wake_checksums: Dict[str, str] = {}
        # tasks.md 读/checksum 连续失败中的 spec 名集：仅状态翻转沿记 WARNING
        # （进入失败记一条、恢复成功清出），持续失败每 2s 重复告警会刷屏——
        # 隔离语义不变（不进 fail_backoff），只压重复日志。
        self._tasks_wake_read_failed: set = set()

    def _probe_thread_reusable(self, thread) -> bool:
        """is_alive() 复用守卫的有界 join 探测（code-review item 6b19b00fad85）。

        对齐 dashboard/watcher.start() 先例（其注释引用 item ef54032f6647）：
        is_alive() 为真只说明线程尚未终止——旧线程可能已读到 _running=False、
        正处退出收尾，此刻直接按「复用存活线程」返回，随后旧线程终止，
        watch/scan/初扫循环无人运行而调用方以为已启动。故复用前先做一次
        ``_REUSE_PROBE_SECONDS`` 有界 join：垂死线程在窗内真正终止 → 返回
        False，调用方落到新建分支照常补起；正常运行的线程不可能在探测窗内
        退出（watch 2s 一轮、scan 睡满整段 poll_interval、初扫为整轮扫描），
        join 超时后仍按存活复用。``thread`` 为 None 或已退出 → 返回 False。
        三处复用守卫（start 的 _watch_thread/_scan_thread 与
        start_initial_scan 的 _initial_scan_thread）单点共用本判定，防口径漂移。
        """
        if thread is None or not thread.is_alive():
            return False
        thread.join(timeout=_REUSE_PROBE_SECONDS)
        return thread.is_alive()

    def start(self):
        """Start monitoring STATE.md for changes."""
        # 整段持 _lifecycle_lock（code-review item b132dba07358，对齐姊妹类
        # dashboard/watcher.start() 先例 0ff8a8b9beb9）：「_running 置位 + 基线
        # 快照 + watch/scan 判活探测与线程换装」为原子段——两个调用方并发
        # start() 被串行化，后到者持锁必见先到者已起的存活线程并按复用返回，
        # 不会各自通过「thread 为 None/已退出」判定各建一条线程并发双跑（重复
        # 派发/双倍清扫）。置位必须与换装同锁（watcher.py item 81d5aa0975c8 同
        # 论证：锁外的 _running=True 与持锁换装之间插入的完整 stop() 会让随后
        # 新建线程的循环首次判 while self._running 即 False 退出，start() 返回
        # 后无人运行）；基线段随段收入锁内是为保序——D5 不变量要求基线 MUST
        # 先于任何扫描建立，换装不得越过它（基线段最长约数百毫秒：空段短窗
        # 重试 3×0.2s + 同步读盘，持锁有界）。三条循环线程只读 _running、不取
        # 本锁（另取 _state_lock，持本锁取 _state_lock 方向单一、无锁序环），
        # 无死锁路径。
        with self._lifecycle_lock:
            self._running = True

            # Record initial state
            # 启动 fail-fast 有意为之（code-review item 82f6eee18b79）：此处刻意
            # 不对 _update_known_state 做 try/except 降级。基线快照是 D5 不变量
            # （MUST 同步建立于任何扫描之前），吞异常按空基线继续会让紧随的初扫
            # 线程（start_initial_scan → _run_full_scan_body，刻意不做二次
            # baseline）把全部存量 SPEC 判为「新出现」并全量重放 hook 事件
            # （2026-09-07 事故）——「空基线由后台扫描兜底」在本路径不成立，后台
            # 初扫不做基线重建。瞬时读盘故障（并发撕裂/EIO）在此向上传播至
            # fenixd.main() 的 try/except（FATAL + exit 1），由重启兜底，重启后
            # 瞬时故障通常已消。运行期同源读取的容错口径见 _periodic_scan_loop
            # 与 _run_full_scan_body（彼时旧基线在手，降级不丢基线）——启动期无
            # 旧基线可依，口径不同属有意区分。
            # 冷启动空段短窗重试（code-review item 9d5342f91f03）：_update_known_state
            # 的空读守卫机制是「保留既有快照」，但冷启动时 _known_specs 本就是空
            # dict、无快照可保——STATE.md 恰在截断/清空窗口内完成基线解析时
            # （解析成功返回空段、不抛错，上方 fail-fast 只拦异常），基线以空收场
            # 且无自愈：initial scan 刻意不做二次 baseline，周期 full_scan 的
            # _snapshot_baseline 判空重建最快也要等一个 poll_interval（缺省 30
            # 分钟），watcher 每 2 秒轮询必然先感知文件恢复，把全部存量 SPEC 判为
            # 「新出现」并重放 hook 事件（2026-09-07 事故形态）。截断窗口通常极短，
            # 故对「解析成功但读出空段」做数百毫秒短窗重试（异常仍按上方 fail-fast
            # 口径向上传播，不在本重试覆盖范围内）；重试耗尽仍为空则按空基线继续
            # （真实空项目/超长截断窗）并留一行 warning 留痕。
            for _baseline_attempt in range(3):
                if _baseline_attempt:
                    time.sleep(0.2)
                self._update_known_state(warn_on_empty=_baseline_attempt == 0)
                if self._known_specs:
                    break
            else:
                self.logger.warning(
                    "event_bus",
                    "启动基线读出空段（数百毫秒短窗重试后仍为空，可能处于截断窗口"
                    "或项目确为空）：按空基线继续，存量 SPEC 将由后续扫描重新登记",
                )

            # Start the checksum polling watcher
            # 线程存活复用守卫（code-review item de45aae4e422）：对齐姊妹类
            # dashboard/watcher.start() 的同族防线（其注释引用 code-review item
            # 7de4656dfa6f）。stop() 对 _scan_thread 仅 join(timeout=0.5)，扫描线程
            # 通常正睡在 poll_interval 长 sleep 中、join 必超时且线程仍存活；此时
            # 同一实例再次 start() 若无条件再起新线程，旧线程睡醒后随 _running 复位
            # 继续各自的 while self._running 循环，与新线程并发双跑（周期全扫、
            # 恢复链、悬空清扫翻倍）。守卫只看线程存活、不看 _running（与 watcher
            # 先例同口径：stop() 已把 _running 置 False 而旧线程仍指向存活线程，若
            # 叠加 _running 条件会恰好放行双跑形态）；两条线程独立判定，仅存活者
            # 复用，已退出的一条照常补起。
            if self._watch_thread and self._probe_thread_reusable(self._watch_thread):
                # 复用存活旧线程：_running 已置回 True，旧线程继续循环。is_alive()
                # 命中后已经 _probe_thread_reusable 有界 join 探测收窄 TOCTOU 窗
                # （code-review item 6b19b00fad85，先例 watcher.py item
                # ef54032f6647）：垂死线程在探测窗内终止则落新建分支照常补起。
                self.logger.info("event_bus", "Watcher thread still alive, reusing it")
            else:
                self._watch_thread = threading.Thread(
                    target=self._watch_loop,
                    name="fenix-harness-watcher",
                    daemon=True,
                )
                self._watch_thread.start()
                self.logger.info("event_bus", "File watcher started")

            # Start periodic full scan
            # 非 dict 按空段降级（code-review item 762ab9cd9ab7）：``or {}`` 只兜住
            # YAML 空值（None），手改 YAML 使整段为列表/标量（``schedule: [1]``）时
            # 真值非 dict，对其 .get 抛 AttributeError 冲出 start() 使 daemon 启动
            # 失败。config._validate 的 _segment_or_empty 只在局部降级、不修正
            # effective dict，故读取方自防——与 _periodic_scan_loop 对同源读取的
            # 容错口径一致（段级类型损坏按段降级），回退默认 30 分钟。
            schedule = self.config.get("schedule")
            if not isinstance(schedule, dict):
                schedule = {}
            raw_poll_interval = schedule.get("poll_interval_minutes", 30)
            # 数值归一（code-review 67c654146188）走模块级单点助手
            # _normalize_poll_interval（code-review b0d3b024cb79）：bool 短路、
            # float 转换、isfinite 校验、非正回退与异常捕获族单点维护，启动基准
            # 与 _periodic_scan_loop 热读不再双写漂移，脏值不再以 None/字符串
            # 原样进入启动日志文案与兜底参数。
            poll_interval = _normalize_poll_interval(raw_poll_interval)
            # 一次性告警留调用方（code-review 8b55132344f1，归一后对比原值自行
            # 判断）：仅当原值可转成有限数值且 <=0 时告警——负值/0 可过
            # float/isfinite，加载层对该键 must be positive 硬拒 <=0，此处对齐
            # 口径回缺省 30.0，否则 _periodic_scan_loop 的 sleep 下限兜成 30 秒
            # 一轮全扫，下方启动日志还会打印误导间隔；bool/不可转换/非有限值仍
            # 静默回缺省（既有口径不含告警），归一助手本身不绑日志行为。
            try:
                numeric = (
                    None if isinstance(raw_poll_interval, bool)
                    else float(raw_poll_interval)
                )
            except (TypeError, ValueError, OverflowError):
                numeric = None
            if numeric is not None and math.isfinite(numeric) and numeric <= 0:
                self.logger.warning(
                    "event_bus",
                    "schedule.poll_interval_minutes must be positive, got "
                    f"{numeric!r}; falling back to default 30.0",
                )
            # 同上存活复用守卫（code-review item de45aae4e422）：join 超时后仍存活
            # 的旧扫描线程复用，不再另起第二条。is_alive() 命中后同样经
            # _probe_thread_reusable 有界 join 探测收窄 TOCTOU 窗（code-review
            # item 6b19b00fad85）。
            if self._scan_thread and self._probe_thread_reusable(self._scan_thread):
                # 复用存活旧线程：_running 已置回 True，旧线程睡醒后继续循环。
                self.logger.info("event_bus", "Scanner thread still alive, reusing it")
            else:
                self._scan_thread = threading.Thread(
                    target=self._periodic_scan_loop,
                    args=(poll_interval,),
                    name="fenix-harness-scanner",
                    daemon=True,
                )
                self._scan_thread.start()
                self.logger.info("event_bus", f"Periodic scanner started (interval: {poll_interval}m)")

    def stop(self):
        """Stop monitoring."""
        # _running 复位与 join 收口持同一把 _lifecycle_lock（code-review item
        # b132dba07358，对齐 watcher.stop() 先例 cff3713d1bbe：复位原先在锁外，
        # 若此刻并发 start() 先拿到锁、把 _running 置回 True 并按存活复用旧线
        # 程返回，本方法随后只能对仍在循环的线程做有界 join，「尽力停止」被静
        # 默架空；复位移入锁内后与 start() 的置位串行化——start 先拿锁则本方
        # 法的复位必然晚于其置位生效，本方法先拿锁则其后到 start() 属显式重启
        # 语义）。join 留在锁内照搬 watcher.py 实际形态：三条循环线程自身不取
        # 本锁，持锁 join 无死锁路径；有界超时（2+0.5+1s）在并发调用时表现为
        # 后到者串行等先到者收口完成。
        with self._lifecycle_lock:
            self._running = False
            # 收口加速（fix-supervisor-hosting-chain 验证修复 BUG-01）：两线程均为
            # daemon 线程（进程退出由 OS 兜底回收），join(timeout) 仅作为「放过当前
            # 轮」的宽容窗。旧值 5s 对分钟级轮询的 scan 线程是纯白等（线程正睡在
            # poll_interval 长 sleep 中），累计再叠加 admin 线程 join 使非计划 SIGTERM
            # 快速停机实测 10s+——逼近 dashboard stop/install 端点 30s 超时线并直接
            # 击穿 12s 安装托管等待窗。watch 2s 一轮保留 2s 宽容；scan 长 sleep 只需
            # 极短等待（其当前轮要么已回到循环头部检查 _running，要么本就在 sleep）。
            if self._watch_thread:
                self._watch_thread.join(timeout=2)
            if self._scan_thread:
                self._scan_thread.join(timeout=0.5)
            # 启动期初扫线程（fix-spec-review-blocking-dispatch 4.3）：daemon=True，
            # 收口语义快速 join 放过当前轮（不阻塞 shutdown；进程退出由 OS 兜底）。
            if self._initial_scan_thread and self._initial_scan_thread.is_alive():
                self._initial_scan_thread.join(timeout=1)
            self.logger.info("event_bus", "Stopped")

    def _snapshot_baseline(self):
        """基线快照：仅 ``_update_known_state``（同步、毫秒级）。

        fix-spec-review-blocking-dispatch 4.1：``full_scan`` 拆分为「基线快照」
        与「扫描主体」两段。基线快照 MUST 在 ``event_bus.start()`` 之后、任何
        后台扫描之前**同步**完成——``_update_known_state`` 建立 ``_known_specs``
        基线，否则后台首扫 / watcher 的 ``_dispatch_changes`` 会把全部存量 SPEC
        判为「新出现」并重放 hook 事件（2026-09-07 事故：15+ pushed spec 的
        commit-push hook 连环触发）。``event_bus.start()`` 本身已同步调用
        ``_update_known_state()``，本方法属**显式化该不变量**的
        冗余加固（design D5），不是唯一保障。

        仅快照缺失时重建（code-review item c29817a6d528）：稳态下快照恒由
        watcher（2 秒轮询）维护，周期全扫若在此整体重置 ``_known_specs``，恰落
        在基线读盘之后、watcher diff 之前的状态写入会两边都不派发（old==new、
        hook 回调同样缺失），该次迁移只能等下一轮全扫 recovery 兜底——hook
        消费方丢一次通知。基线的唯一必要场景是快照缺失（空 dict），与
        ``start_initial_scan`` 刻意不做二次 baseline 同理；判空与重建同持
        ``_state_lock``，消除「判空后快照被并发清空」的检查-执行缝隙。
        """
        with self._state_lock:
            if self._known_specs:
                return
            self._update_known_state()

    def start_initial_scan(self):
        """把初扫主体提交到后台线程（fix-spec-review-blocking-dispatch 4.2/4.3）。

        fenixd.start() 在 ``event_bus.start()``（基线快照 + watcher/scanner 启动）
        之后调用：扫描主体在独立 daemon 线程执行（命名对齐 ``fenix-harness-*`` 同族），
        立即返回，MUST NOT 阻塞调用方进入主循环。扫描异常由 ``_run_full_scan_body``
        内部逐段捕获（单条 SPEC 失败只跳过该条），线程级异常不向上冒泡。
        线程句柄由 EventBus 持有（``_initial_scan_thread``），``stop()`` 收口语义
        覆盖它。
        """
        # 线程存活复用守卫（code-review item 3d35d7b0be10）：对齐 start() 中
        # _watch_thread/_scan_thread 的同族防线（item de45aae4e422）。stop() 对
        # 初扫线程仅 join(timeout=1)，长扫描下 join 超时后线程仍存活；同一实例
        # stop() 后再 start()+start_initial_scan() 若无条件另起，会与旧初扫线程
        # 并发双跑 _run_full_scan_body（dispatch + recovery 翻倍）。守卫只看线程
        # 存活、不看 _running（与 start() 先例同口径）。is_alive() 命中后同样
        # 经 _probe_thread_reusable 有界 join 探测收窄 TOCTOU 窗（code-review
        # item 6b19b00fad85）：垂死线程在探测窗内终止则落到下方新建分支。
        # 判活 + 换装持 _lifecycle_lock（code-review item b132dba07358，与
        # start()/stop() 同一把锁）：防并发调用方同时通过「None/已退出」判定、
        # 各建一条初扫线程并发双跑 _run_full_scan_body（dispatch/recovery 翻
        # 倍），并与 stop() 对本线程的 join 收口同锁互斥（watcher.py item
        # 0ff8a8b9beb9 同构论证）。
        with self._lifecycle_lock:
            if self._initial_scan_thread and self._probe_thread_reusable(
                self._initial_scan_thread
            ):
                self.logger.info("event_bus", "Initial scan thread still alive, reusing it")
                return
            self._initial_scan_thread = threading.Thread(
                target=self._run_full_scan_body,
                name="fenix-harness-initial-scan",
                daemon=True,
            )
            self._initial_scan_thread.start()
            self.logger.info("event_bus", "Initial async scan started")

    def full_scan(self):
        """Perform a complete scan of STATE.md, dispatch events, and run blocker check.

        同步入口（fix-spec-review-blocking-dispatch 4.1 兼容契约）：「基线快照 +
        扫描主体」两段顺序执行。既有调用方语义逐字不变——``_periodic_scan_loop``
        继续整调用同步版；``fenixd.start()`` MUST NOT 调用异步版
        （否则后台扫描线程永被同步等待吞掉）；启动初扫请用 ``start_initial_scan``。

        韧性（fix-dispatch-orphan D3/D4）：单条 SPEC 的处理异常只跳过该条并记日志，
        不中止整轮扫描；扫描末尾输出 handled/failed 统计。
        """
        self._snapshot_baseline()
        self._run_full_scan_body()

    def _run_full_scan_body(self):
        """full_scan 扫描主体（fix-spec-review-blocking-dispatch 4.1/4.2）。

        从 ``full_scan``（同步入口）中抽取为独立方法，由 ``start_initial_scan``
        提交到后台 daemon 线程异步执行（不阻塞 fenixd.start() 进入主循环）。
        ``_periodic_scan_loop`` 继续整调用同步版 ``full_scan``（= 基线快照 +
        扫描主体），无二次异步（4.5）。

        韧性（fix-dispatch-orphan D3/D4）：单条 SPEC 的处理异常只跳过该条并记
        日志，不中止整轮扫描；扫描末尾输出 handled/failed 统计。
        """
        self.logger.debug("event_bus", "Performing full scan...")
        # 此处锁外预读仅作读取失败闸与下方 recovery/统计的数据源；diff 不再
        # 消费它——_dispatch_changes 持锁后重读盘上最新状态再 diff（code-review
        # item 8780d9734a12），避免陈旧读数对已推进的快照产生逆向迁移事件。
        try:
            current_specs = self.state_machine.read_all()
        except Exception as e:
            # 读取阶段异常：无论如何不得静默中止（事故家族 Full scan failed）
            self.logger.error("event_bus", f"Full scan read failed: {e}")
            return

        # dispatch_changes 内部已逐条捕获 PM Engine 异常，此处整体包裹兜底
        try:
            self._dispatch_changes(current_specs)
        except Exception as e:
            self.logger.error("event_bus", f"Full scan dispatch failed: {e}")

        # Recovery：逐条隔离，单条异常只跳过该条并记 error，其余 SPEC 继续
        handled = 0
        failed = 0
        for name, entry in current_specs.items():
            if not isinstance(entry, dict):
                # 解析层已规范化（1.2），此处双保险：非 dict 条目直接跳过
                self.logger.warning(
                    "event_bus",
                    f"Recovery 跳过非法条目 '{name}'（非 dict），以防扫描崩溃",
                )
                failed += 1
                continue
            ok = self._recover_one(name, entry)
            if ok:
                handled += 1
            else:
                failed += 1

        # blocker 检测同样整体包裹，单条异常不影响 recovery 已完成的动作
        try:
            self.pm_engine.check_blockers()
        except Exception as e:
            self.logger.error("event_bus", f"Blocker check failed: {e}")

        # 扫描统计可观测：handled = 成功处理的条目数，failed = 跳过/失败的条目数
        self.logger.info(
            "event_bus",
            f"Full scan complete: handled={handled}, failed={failed}, "
            f"total={len(current_specs)}",
        )

        # 自动修复周期兜底激活（add-code-review-auto-fix，task 7.2 / design D4
        # 路径二）：每轮 full scan 末尾触发一次编排检查点，覆盖 daemon 重启、
        # 异常中断后的续做。经可选的 code_fix_orchestrator（未装配时静默跳过，
        # 形态对齐既有可选组件调用）；异常记 WARNING 不阻断扫描。
        # 装配契约（code-review item b8d495e5fc74）：code_fix_orchestrator 不在
        # __init__ 参数/属性中声明，由 fenixd.py 启动序列事后挂载
        # （``self.event_bus.code_fix_orchestrator = ...``）。测试或第二实例
        # 未挂载时本检查点静默跳过（getattr 缺省 None），属预期降级非错误。
        _fix_orch = getattr(self, "code_fix_orchestrator", None)
        if _fix_orch is not None:
            try:
                _fix_orch.checkpoint()
            except Exception as e:  # noqa: BLE001 — 兜底激活失败不影响扫描
                self.logger.warning("event_bus", f"code-fix checkpoint failed: {e}")

    def _recover_one(self, name: str, entry: dict) -> bool:
        """对单个 SPEC 执行 recovery 动作；返回 True 表示处理成功（含有意跳过）。

        单条异常在此捕获并记 error（含 spec 名），调用方据此计入 failed 统计，
        但不中止整轮扫描。
        """
        try:
            status = entry.get("status", "")
            if status == "drafted":
                # add-start-after-scope-config 2.4：start_after 定时拾取早退
                # （与 _recover_ready 既有早退同源）——本分支受
                # gates.start_after_scope 条件约束：full 时未到期/哨兵的 SPEC 不被
                # 恢复路径晋升（否则每轮扫描生产「re-triggering promote」噪音事件并
                # 提前拾取，实证 add-project-detail-tabs 提前 42 分钟）；dispatch 时
                # 回到旧行为（照常恢复晋升）。
                # 级别偏离登记：_recover_ready 同类跳过现为 info，本处取
                # debug 是为避免每个定时 SPEC 每 60s 一条噪音；_recover_ready 保持
                # 不动（Non-Goals，本 SPEC 不顺带改）。
                if self._start_after_blocks(name, entry, "drafted"):
                    return True
                self.logger.info("event_bus", f"Recovery: re-triggering promote for '{name}'")
                self.pm_engine.handle_event("spec_drafted", name, entry)
            elif status == "reviewing":
                # add-start-after-scope-config 2.5：同源早退（reviewing 分支，受
                # scope 条件约束），措辞复用 _recover_ready 既有串 + 分支后缀，
                # debug 级，MUST NOT 打「re-triggering spec_reviewing」日志、
                # 不写 STATE。
                if self._start_after_blocks(name, entry, "reviewing"):
                    return True
                self.logger.info(
                    "event_bus", f"Recovery: re-triggering spec_reviewing for '{name}'"
                )
                self.pm_engine.handle_event("spec_reviewing", name, entry)
            elif status == "implemented":
                # Skip if already had a tester run (already verified, avoid re-trigger loop)
                if entry.get("tester_run"):
                    self.logger.debug(
                        "event_bus", f"Skipping recovery for '{name}': already verified"
                    )
                    return True
                # B6（fenixd-registry-ignored-false-attribution-loop 后续）：
                # inconclusive 暂停期（_handle_env_blocked_inconclusive /
                # judge 自述环境暂停）写 _inconclusive_attempts 暂停自动重验，
                # 暂停时 tester_run 恰被置 None——本分支若只查 tester_run 会在
                # 每个扫描周期无视暂停标记强行 re-trigger（add-spec-status-
                # modal-budget 实证每小时重验 9 轮）。暂停唯一出路是人工处置后
                # 解冻/清计数，与「暂停自动重验」语义一致。
                if self._inconclusive_paused(name, entry):
                    return True
                self.logger.info("event_bus", f"Recovery: re-triggering verify for '{name}'")
                self.pm_engine.handle_event("spec_implemented", name, entry)
            elif status == "testing":
                self._recover_testing(name, entry)
            elif status == "ready":
                # 取消保持 / 派发退避两道有意等待早退（code-review item
                # 8bfa3244d4ec，与 recover_orphan_ready 入口共用单点判定）：
                # 缺此闸时 ready+_cancelled_hold 组合经本 30 分钟兜底清 error
                # 并重派，打穿精触发的取消语义。有意跳过计入 handled（既有口径）。
                if self._ready_hold_blocks(name, entry):
                    return True
                self._recover_ready(name, entry)
            elif status == "bug-found":
                self.logger.info("event_bus", f"Recovery: re-triggering bug_found for '{name}'")
                self.pm_engine.handle_event("spec_bug_found", name, entry)
            elif status == "verified":
                # 无 skip 判定：已迁移者 status 已是 done 不会进入本分支；
                # 滞留 verified 者有意每轮心跳重评门禁（见下方 D3 注释），
                # 不得在此加防重入闸。
                # ── fix-verified-gate-evidence-race D3：re-trigger 心跳保留 ──
                # task-gap 拦截生效期间，re-trigger 每 30 分钟重评门禁——快照持久
                # 后重评是确定性的（有缺口幂等再拦、人工补勾后放行 + 清 error），
                # 不触发状态突变。re-trigger 是人工修复的感知心跳，不是危害源；
                # 不因 task-gap 前缀抑制，否则人工补勾后 spec 永远卡在 verified。
                self.logger.info("event_bus", f"Recovery: re-triggering verified→done for '{name}'")
                self.pm_engine.handle_event("spec_verified", name, entry)
            elif status == "done":
                # done 态推送退避续推（fix-push-credential-env-and-retry-rearm
                # 5.1 / design D4）：周期扫描即退避到期消费通道（跨重启天然
                # 存活，对齐 scheduled-reverify-restart-durability 既有纪律，
                # 不引入内存定时器）。四重门 + 非阻塞投递见单点方法。
                self._recover_done_push_retry(name, entry)
            return True
        except Exception as e:
            self.logger.error(
                "event_bus",
                f"Recovery failed for spec '{name}': {type(e).__name__}: {e}",
            )
            return False

    def _recover_done_push_retry(self, name: str, entry: dict) -> bool:
        """done 态推送退避到期续推（fix-push-credential-env-and-retry-rearm 5.1）。

        design D4 四重门 + 审批/环境两门（evo-add-push-git-env-precheck
        2.1/2.2）全与才投递（任一不满足为有意跳过、计入 handled）：

        1. N/A 终局门：entry 已含 push=N/A 持久字段（``_push_na``，预检
           短路留痕）→ 终局跳过（跨重启幂等——字段随 STATE 持久化，重启
           后零重投递；不推进重试计数、不产生新失败记录）；
        2. 审批门：``get_approve_mode`` 生效 manual（含配置缺省回退 manual
           的未显式配置项目）**且 spec 无推送记账**（push_attempts/退避
           字段双源皆缺 = 未经人工批准）→ 跳过（零记账 done spec 的续推
           投递即绕过审批语义）；有记账的 manual spec 放行（有记账 =
           人工已批准推送的退避重试，续推语义与 push-retry-recovery 兼容）；
        3. 耗尽升级门：error 文本含 ``[push_failed`` 升级标记 → 终局跳过
           （STATE 可读面判定，MUST NOT 查询 admin store）；
        4. 计数门：``_get_push_retry_count >= pm.push.max_retries`` → 不再
           自动续推（防死循环烧凭证，人工收敛出口）；
        5. 退避门：``_is_push_backoffed`` True（next_retry 未到）→ debug 级
           跳过，下一轮扫描重判（读侧复用 ReportBuilder 单点，禁裸解析）；
        6. executor 门：``_admin_executor`` 未挂载（未装配 / admin.workers=0）
           → debug 级跳过、下一轮扫描重判，MUST NOT 内联同步调用
           （扫描主循环不承担 120s git 超时；恒定配置下该形态每轮全扫
           重复命中，WARNING 档会成永久刷屏噪音，与门 1-5 跳过同档——
           code-review item 88a4fe936e17）。

        新增两门置于既有四重门之前短路（行为等价且省无效投递）。

        投递形态对齐 fenixd.py ``_check_approve_push_requests`` 既有实现
        （``_admin_executor.submit`` + RuntimeError 回滚口径）：executor 引用
        由 fenixd.py 启动序列事后挂载（同 code_fix_orchestrator 装配契约）。
        续推语义完全复用 approve_push 既有单飞锁 / pushed 幂等跳过 / SHA
        去重，本方法不新增任何推送语义。投递拒绝/异常按既有车道口径降级
        （WARNING 留痕），MUST NOT 因投递失败中断整轮扫描。
        """
        # ── 门 1：N/A 终局（跨重启幂等，字段持久化于 STATE）──
        if str(entry.get(PUSH_NA_FIELD) or "").strip().upper() == "N/A":
            self.logger.debug(
                "event_bus",
                f"Recovery: skip '{name}' — push N/A 终局标记在案"
                f"（环境不可达，零重投递、不推进重试计数）",
            )
            return True

        # ── 门 2：审批门（approve_mode=manual 且零推送记账 → 不自动补投）──
        from core.config import ConfigLoader

        if ConfigLoader.get_approve_mode(self.config) == "manual" and not (
            # [fenix-ignore:2b38c8e415c1] 跨模块私有判据直调与事后挂载属性（code_fix_orchestrator/_admin_executor）均属仓库既有被审计模式：PMEngine 以 staticmethod 别名委托并被 test_facade_delegation_contract 契约锁定，挂载点为 b8d495e5fc74 既有装配契约、多处注释跨模块互引。
            self.pm_engine._get_push_retry_count(entry) > 0
            or self._has_push_backoff_bookkeeping(entry)
        ):
            self.logger.debug(
                "event_bus",
                f"Recovery: skip '{name}' — approve_mode=manual 且无推送"
                f"记账（未经人工批准），续推通道不自动补投推送",
            )
            return True

        # ── 门 3：耗尽升级终局（STATE 可读面）──
        error_text = str(entry.get("error") or "")
        if "[push_failed" in error_text:
            self.logger.debug(
                "event_bus",
                f"Recovery: skip '{name}' — push 耗尽已升级 push_failed "
                f"（人工收敛出口），不再自动续推",
            )
            return True

        # ── 门 4：重试计数上限 ──
        max_retries = self._get_push_max_retries()
        if self.pm_engine._get_push_retry_count(entry) >= max_retries:
            self.logger.debug(
                "event_bus",
                f"Recovery: skip '{name}' — push 重试计数已达上限 "
                f"（{max_retries}），不再自动续推",
            )
            return True

        # ── 门 5：退避期 ──
        if self.pm_engine._is_push_backoffed(entry):
            self.logger.debug(
                "event_bus",
                f"Recovery: skip '{name}' — push 退避期内（到期后下一轮扫描拾取）",
            )
            return True

        # ── 门 6：executor 非阻塞投递（fail-open）──
        executor = getattr(self, "_admin_executor", None)
        if executor is None:
            self.logger.debug(
                "event_bus",
                f"Push retry: admin executor 未挂载（未装配/admin.workers=0），"
                f"跳过 '{name}' 续推（下一轮扫描重判，不内联同步）",
            )
            return True
        try:
            executor.submit(self.pm_engine.approve_push, name)
        except Exception as e:  # noqa: BLE001 — 投递拒绝（RuntimeError 等）降级
            # 不中断整轮扫描：下轮重判，退避字段仍在（未到到期时间不受影响）
            self.logger.warning(
                "event_bus",
                f"Push retry 投递被拒绝 '{name}': {type(e).__name__}: {e}"
                f"（不中断扫描，下一轮重判）",
            )
            return True
        self.logger.info(
            "event_bus",
            f"Push retry: '{name}' 退避已到期/无需退避，已投递 approve_push 续推"
            f"（后台执行）",
        )
        return True

    @staticmethod
    def _has_push_backoff_bookkeeping(entry: dict) -> bool:
        """退避记账字段**存在性**判定（不看时刻）——审批门记账双源之一。

        与门 5（``_is_push_backoffed``，时刻判定）正交：退避字段唯一写点是
        engine ``_handle_push_failure`` 的失败记账，存在即证明该 spec 经历过
        一次推送失败记账（= 人工已批准推送后的退避重试）。过期字段若按
        时刻判定会在审批门被拦、在门 5 放行——两门口径矛盾会让「过期退避
        +零 attempts」组合永无续推出口，故此处仅判存在性；STATE 序列化
        roundtrip 读回的字符串形态同样认账。
        """
        raw = entry.get(PUSH_BACKOFF_NEXT_RETRY_AT_FIELD)
        return raw is not None and str(raw).strip() != ""

    def _get_push_max_retries(self) -> int:
        """``pm.push.max_retries`` 读取守卫（对齐 engine._handle_push_failure
        守卫形态：bool/负值/非法回退默认 3），供 done 分支计数门使用。"""
        from core.config import ConfigLoader

        raw = ConfigLoader.get(self.config, "pm.push.max_retries", 3)
        try:
            value = 3 if raw is None else int(raw)
        except (TypeError, ValueError, OverflowError):
            # OverflowError 同族防线（code-review item f5fdfdef5c69）：YAML
            # ``.inf`` 解析为 float inf，int(inf) 抛 OverflowError 而非
            # ValueError，漏捕会冲出到 _recover_one 的 catch 把 done 分支
            # 恢复计为 failed、每轮全扫恒定复发；与 _periodic_scan_loop /
            # start() 的脏值归一口径对齐（后者均显式含 OverflowError）。
            return 3
        if isinstance(raw, bool) or value < 0:
            return 3
        return value

    def _start_after_blocks(self, name: str, entry: dict, status_label: str) -> bool:
        """start_after 定时拾取早退判定（_recover_one drafted/reviewing 单点共用）。

        惰导入 ``start_after_blocks_promotion``（导入失败同样 fail-open）→ 命中
        记 debug 级跳过日志（含状态标签后缀）并返回 True（调用方早退、计入
        handled）；判定异常记 warning 后返回 False（调用方继续既有恢复路径）。
        返回 True 表示「须早退」。
        """
        try:
            from core.state_machine import start_after_blocks_promotion

            if start_after_blocks_promotion(entry, self.config):
                self.logger.debug(
                    "event_bus",
                    f"Recovery: skip '{name}' — start_after scheduled pickup "
                    f"pending（{status_label}）",
                )
                return True
        except Exception as e:
            # fail-open：无法判定时不阻塞既有恢复路径，记日志（2.3）
            self.logger.warning(
                "event_bus",
                f"start_after 判定异常 '{name}'（fail-open 放行）: {e}",
            )
        return False

    def _inconclusive_paused(self, name: str, entry: dict) -> bool:
        """inconclusive 暂停自动重验守卫，两恢复出口单点共用（B6 语义）。

        code-review item 363eadbaf5b4：``_recover_one`` implemented 分支与
        ``_recover_testing`` 原各持一份逐字重复的「解析 ``_inconclusive_attempts``
        + attempts>0 记 info 跳过」逻辑，下沉为本单点（与 ``_ready_hold_blocks``
        先例同口径，防恢复行为漂移）。

        解析容错（TypeError/ValueError/OverflowError → 0；OverflowError 为
        .inf 形态同族防线，code-review item f5fdfdef5c69/5b5d01e0f313，见
        _get_push_max_retries 同款注释）；attempts>0 视为处于暂停期，记
        info 级跳过日志并返回 True，调用方早退（implemented 分支 ``return
        True`` 计入 handled，testing 出口直接 ``return``）。返回 True 表示
        「须跳过自动重验」。
        """
        try:
            attempts = int(entry.get("_inconclusive_attempts", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            attempts = 0
        if attempts > 0:
            self.logger.info(
                "event_bus",
                f"Skipping recovery for '{name}': inconclusive 暂停自动重验中"
                f"（_inconclusive_attempts={attempts}），等待人工处置",
            )
            return True
        return False

    def _recover_testing(self, name: str, entry: dict):
        """testing 无驱动恢复出口（add-control-plane-silent-failure-guards 4.3）。

        事故根因（proposal.md §Why）：spec 落入 testing 后 verifier 入队静默
        丢失（handle_event 实参不符 TypeError），运行期无人驱动、只能等 daemon
        重启回退 ready——testing 态在 recovery 分支中无任何出口。本方法补齐：

        - 复用 implemented 分支的防重入守卫（单点 ``_inconclusive_paused``）：
          `_inconclusive_attempts > 0`（暂停自动重验）跳过；`tester_run` 的
          重验风暴防护由无驱动判定的
          「run 文件活跃度 + 存活子进程」检查吸收——verifier 在跑 = 该 spec
          有近期写活动的 run 文件/存活子进程 → 非无驱动 → 跳过（等效于
          implemented 分支「已有 tester run 即跳过」）。注意不可按 implemented
          分支原样查 tester_run 硬挡：env 阻塞会写入 tester_run="blocked:app-
          unreachable" 标记，硬挡会让事故形态（复位后 testing 无驱动）永不恢复。
        - 无驱动判定与 admin_monitor._detect_orphaned_state 共用
          `spec_is_undriven` 同一口径（R1 三条件 + 2026-09-18 补的条件 ④
          「无排队中的派发条目」），防止双路径重复触发；pm_engine 注入见调用点。
          纯归因停泊态（evo-pure-attribution-parking-recovery-guard 1.2）经
          同一判定单点的停泊检查在此上游早退——停泊不发无驱动重派。
        - 防重放守卫（evo-pure-attribution-parking-recovery-guard 2.1）：
          重派前置检查「场景集+产物指纹未变 + 末轮归因含未修复 test-defect
          + 该结论已复核重验至少一次」，命中跳过执行、沿用既有归因、不递增
          judge rerun 计数（见 _replay_guard_should_skip）。
        """
        if self._inconclusive_paused(name, entry):
            return
        project_root = getattr(self.pm_engine, "project_root", None)
        if project_root is None:
            self.logger.debug(
                "event_bus",
                f"Skipping recovery for '{name}': 无 project_root，无法判定无驱动",
            )
            return
        from core.admin_monitor import spec_is_undriven

        # 注入 pm_engine（2026-09-18）：条件 ④「无排队中的派发条目」——本恢复
        # 出口同样受「已入队待槽」盲区影响（该出口的 `spec_implemented` 重派会被
        # `_enqueue` 去重吸收、队列非空时 `_process_queue` 直接返回，于是同一 spec
        # 每 12 分钟被重复 re-trigger 一次刷日志）。判定口径与 admin_monitor
        # 孤儿探测共用同一函数，勿在此另写一份。
        if not spec_is_undriven(project_root, name, entry, pm_engine=self.pm_engine):
            self.logger.debug(
                "event_bus",
                f"Skipping recovery for '{name}': testing 有驱动/有意等待中",
            )
            return
        # fix-recovery-path-blockers D2：verifier 重验派发与在飞 admin run 互斥。
        # admin 正在写 STATE/场景文件（test_scenarios.json）时重验会读半成品产物；
        # 守卫覆盖该 spec 的**任意** signal_type 处置。在飞判定为真 → 跳过本次
        # 重验派发（spec 保持 testing 原样）并记 INFO。
        if self._admin_inflight_guard(name):
            self.logger.info(
                "event_bus",
                f"Skipping recovery for '{name}': admin 处置在飞，"
                f"verifier 重验派发互斥（fix-recovery-path-blockers D2）",
            )
            return
        # ── Recovery 重派防重放守卫（evo-pure-attribution-parking-recovery-
        # guard 2.1）：re-triggering verify 前检查「场景集+产物指纹未变且末轮
        # judge 归因含未修复 test-defect」——命中且该失败结论已复核重验至少
        # 一次 → 跳过执行、沿用既有归因、不递增 judge rerun 计数（上游拦截，
        # judge_gate 派发判定处 delta=+1 的计数逻辑原样不触碰）。首次情形
        # 不沿用、照常复核一次；指纹变化守卫不命中，重派行为与现状一致。
        if self._replay_guard_should_skip(name):
            return
        self.logger.info(
            "event_bus",
            f"Recovery: re-triggering verify for undriven testing '{name}'",
        )
        self.pm_engine.handle_event("spec_implemented", name, entry)

    @staticmethod
    def _prev_attribution_has_test_defect(data) -> bool:
        """末轮 judge 归因是否含未修复 test-defect（防重放守卫判据之一）。

        数据源 = prev-judge-result.json（planner-judge 结果文件派发前留档，
        runner._archive_prev_judge_result 单一实现落盘）——run-result 形态，
        失败场景归因在 ``verification.scenarios[].classification``（顶层
        ``scenarios`` 为读侧既有回退形态，同款兼容）。无修复纯归因模式下
        修复申报一律拒收，场景集出现 test-defect 归因即未修复。

        脏形态防御：非 dict / 场景明细非 list / 元素非 dict 一律按「不含」
        处理（调用方 fail-open 放行重派）。
        """
        if not isinstance(data, dict):
            return False
        verification = data.get("verification")
        scenarios = None
        if isinstance(verification, dict):
            scenarios = verification.get("scenarios")
        if not isinstance(scenarios, list):
            scenarios = data.get("scenarios")
        if not isinstance(scenarios, list):
            return False
        for sc in scenarios:
            if not isinstance(sc, dict):
                continue
            if str(sc.get("status") or "") in ("pass", "passed"):
                continue
            if str(sc.get("classification") or "") == "test-defect":
                return True
        return False

    def _replay_guard_should_skip(self, spec: str) -> bool:
        """Recovery 重派防重放守卫（evo-pure-attribution-parking-recovery-guard 2.1）。

        三判据全命中且该失败结论已复核重验至少一次 → True（调用方跳过本次
        re-triggering verify，沿用既有归因——prev-judge-result.json 不被
        消费、judge rerun 计数不动、不因重放再次触顶冻结）：

        ① 末轮 judge 归因含未修复 test-defect（prev-judge-result.json，
           planner_result_path 单源重建路径，与 runner 归档侧同源）；
        ② 场景集+产物指纹未变（现有基建单源：spec 戳=spec.md+scenarios.json
           哈希 compute_spec_stamp，产物=构建清单哈希 compute_build_fingerprint，
           与 verdict 稳定性/跨轮缓存四元组同族基建）；
        ③ 该失败结论已复核重验至少一次——以跨轮持久 STATE 字段记账
           （_replay_guard_fp + _replay_guard_reverified，bump/update 同款
           基建，跨 daemon 重启持久；进程内变量不满足）。首次情形不沿用：
           首见指纹即记账本轮为首次复核重验（reverified=1）并放行派发；
           人工解冻清零重开（unfreeze_spec 同款「人工处置重开预算」语义）。

        指纹变化 → 守卫不命中，重新记账，重派行为与现状一致（Scenario:
        指纹变化不命中守卫）。判据不可得（prev 归因缺失/非 test-defect/
        指纹计算失败/STATE 读取失败）一律 fail-open 返回 False 放行既有
        重派——守卫故障不得把可恢复 spec 推进永久停泊面。
        """
        project_root = getattr(self.pm_engine, "project_root", None)
        if project_root is None:
            return False
        # ① 末轮归因：prev-judge-result.json（路径经 planner_result_path
        #    单源重建——与 runner 归档侧/产物硬门校验侧同源，不从文案解析）
        try:
            from core.agent_runner.prompt_builder import planner_result_path

            prev_path = (
                planner_result_path(project_root, spec, "planner-judge").parent
                / "prev-judge-result.json"
            )
            prev_data = json.loads(prev_path.read_text(encoding="utf-8"))
        except (
            OSError, ValueError, UnicodeDecodeError, TypeError, RecursionError
        ):
            # RecursionError 同族防线（code-review item 7b66ad4c5645，对齐
            # deliverables.load_declaration_baseline 含 RecursionError 的四元组
            # 口径）：超深嵌套 JSON 抛 RecursionError（非 ValueError 子类），
            # 不接会冲出守卫、经 _recover_testing 上抛按「该条恢复失败」处置，
            # 该 spec 的 re-triggering verify 每轮扫描都被跳过——恰是本守卫
            # fail-open 契约要避免的永久停泊形态。判据不可得照旧放行重派。
            return False
        if not self._prev_attribution_has_test_defect(prev_data):
            return False
        # ② 场景集+产物指纹（任一不可得 → 无法刻画「未变」，不拦截）
        try:
            from core.verify_report import compute_spec_stamp
            from core.verdict_check import compute_build_fingerprint

            stamp = compute_spec_stamp(project_root, spec)
            build = compute_build_fingerprint(project_root)
        except Exception as e:
            self.logger.warning(
                "event_bus",
                f"防重放守卫指纹计算异常 '{spec}'（fail-open 放行重派）: "
                f"{type(e).__name__}: {e}",
            )
            return False
        if not stamp or not build:
            return False
        # ③ STATE 记账比对（fresh read——扫描期 entry 快照可能已陈旧）
        from core.state_machine import (
            REPLAY_GUARD_FP_FIELD,
            REPLAY_GUARD_REVERIFIED_FIELD,
        )

        try:
            fresh = self.state_machine.read_one(spec) or {}
        except Exception as e:
            # STATE 读取异常同族防线（code-review item ec21d7164c6c）：守卫
            # fail-open 语义要求判据不可得一律放行重派（对齐上方指纹段
            # 同款形态），守卫读故障不得中止本轮 re-triggering verify。
            self.logger.warning(
                "event_bus",
                f"防重放守卫 STATE 读取异常 '{spec}'（fail-open 放行重派）: "
                f"{type(e).__name__}: {e}",
            )
            return False
        stored = None
        raw = fresh.get(REPLAY_GUARD_FP_FIELD)
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    stored = parsed
            except (ValueError, RecursionError):
                # RecursionError 同族防线（code-review item 7b66ad4c5645）：
                # 超深嵌套指纹串解析失败同按「判据不可得」fail-open——stored
                # 保持 None → 指纹不匹配 → 走下方首见/变化分支照常重派复核，
                # 异常不得冲出守卫使本轮 re-triggering verify 被跳过。
                stored = None
        try:
            reverified = int(fresh.get(REPLAY_GUARD_REVERIFIED_FIELD, 0) or 0)
        except (TypeError, ValueError, OverflowError):
            # OverflowError 同族防线（.inf → int(inf) 抛 OverflowError，
            # code-review item 5b5d01e0f313）：守卫 fail-open 语义要求判据
            # 不可得一律放行复核，异常不得冲出本守卫（对齐
            # _get_push_max_retries:701 同款防线）。
            reverified = 0
        matched = (
            isinstance(stored, dict)
            and stored.get("stamp") == stamp
            and stored.get("build") == build
        )
        if matched and reverified >= 1:
            self.logger.info(
                "event_bus",
                f"Recovery: 防重放守卫命中 '{spec}'（场景集+产物指纹未变、"
                f"末轮归因含未修复 test-defect、该结论已复核重验 "
                f"{reverified} 次）— 跳过重派、沿用既有归因，judge rerun "
                f"计数不动",
            )
            return True
        if matched:
            # 防御分支：指纹在记但复核记账缺失（跨版本残留/手清）——补记后
            # 照常复核一次，不沿用（与首次情形同语义）。
            try:
                self.state_machine.bump_counters(
                    spec, {REPLAY_GUARD_REVERIFIED_FIELD: 1}
                )
            except Exception as e:
                self.logger.warning(
                    "event_bus",
                    f"防重放守卫记账补记失败 '{spec}'（fail-open 放行重派）: "
                    f"{type(e).__name__}: {e}",
                )
            return False
        # 首见 / 指纹变化：记账本轮为首次复核重验，放行派发（不沿用）。
        try:
            self.state_machine.update_spec(
                spec,
                {
                    REPLAY_GUARD_FP_FIELD: json.dumps(
                        {"stamp": stamp, "build": build},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    REPLAY_GUARD_REVERIFIED_FIELD: 1,
                },
            )
            self.logger.info(
                "event_bus",
                f"Recovery: 防重放守卫记账 '{spec}'（首见指纹，本轮为首次"
                f"复核重验）— 照常重派复核",
            )
        except Exception as e:
            self.logger.warning(
                "event_bus",
                f"防重放守卫首见记账失败 '{spec}'（fail-open 放行重派）: "
                f"{type(e).__name__}: {e}",
            )
        return False

    def _admin_inflight_guard(self, spec: str) -> bool:
        """verifier 派发前置守卫：该 spec 是否有在飞/待派发的 Administrator run。

        fix-recovery-path-blockers D2：派发互斥守卫，取用面按 design D2——
        PMEngine/PipelineContext 均**不持有** admin_monitor 引用，守卫经两条
        **无需新注入**的通路探测并联：

          (a) ``AdminStore(project_root, logger)`` 纯路径构造（admin_store.py），
              读 ``read_all()`` 后套模块级 ``_spec_has_active_admin_run`` 归并
              判定（与 AdminMonitor._has_active_admin_run_for_spec 同源，勿二次
              漂移）——覆盖「pending 但进程已死」的残骸形态；
          (b) ``agent_runner.running_run_ids()`` 中存在 spec 段与该 spec
              **全等**的 ``admin-<spec>-<epoch>`` run（``_admin_run_id_matches_spec``
              解析判定，前缀匹配在 spec 名互为前缀时会记错账）——admin run 经
              ``_run_agent`` 注册进 ``_running_agents``，本通路只覆盖**进程
              存活**的 admin run。

        任一成立 → 返回 True（调用方跳过本次重验派发）；两路皆异常 → fail-open
        返回 False 放行并记 WARNING（守卫故障不阻断恢复路径）。
        """
        project_root = getattr(self.pm_engine, "project_root", None)
        admin_found = False
        # 通路 (a)：AdminStore 纯路径构造 + 同源归并判定
        if project_root is not None:
            try:
                from core.admin_store import AdminStore
                from core.admin_monitor import _spec_has_active_admin_run

                store = AdminStore(project_root, self.logger)
                admin_found = _spec_has_active_admin_run(store, spec, logger=self.logger)
            except Exception as e:
                self.logger.warning(
                    "event_bus",
                    f"admin 在飞判定通路(a)异常 fail-open '{spec}': "
                    f"{type(e).__name__}: {e}",
                )
        # 通路 (b)：进程表侧口径（互补：只含进程存活的 admin run）
        if not admin_found:
            agent_runner = getattr(self.pm_engine, "agent_runner", None)
            if agent_runner is not None:
                try:
                    running = agent_runner.running_run_ids()
                    admin_found = any(
                        _admin_run_id_matches_spec(rid, spec) for rid in running
                    )
                except Exception as e:
                    self.logger.warning(
                        "event_bus",
                        f"admin 在飞判定通路(b)异常 fail-open '{spec}': "
                        f"{type(e).__name__}: {e}",
                    )
        return admin_found

    def _recover_ready(self, name: str, entry: dict):
        """recovery 的 ready 分支（fix-dispatch-orphan D4 白名单）。

        存活判定（有存活 agent 子进程 / 未超时活跃 worktree 锁）由
        ``_ready_has_live_child`` 给出；存活则跳过并记「skip: live child present」，
        不重置状态、不清字段；否则重新派发前清 error、保留 implementer_run。

        frozen 复核（alert-noise-governance 2.1）：frozen=True 的条目在读到后、
        清 error 前直接跳过（INFO 留痕、零 STATE 写入）——外部回置把冻结 spec
        的 status 打回 ready 时，恢复链不得清 error/重派（见方法体内注释）。
        """
        # frozen 复核（alert-noise-governance 2.1，frozen-replay-escalation-guard
        # 登记链）：外部 STATE 回置可能只改 status 不动 frozen 字段（「部分回
        # 置」腿），冻结 spec 被打回 ready 后若无此守卫，本恢复路径每 60s 清
        # error 并重派，同日重放「就绪→派发→闸门拦截→冻结」循环（2026-09-22
        # 实证：9 轮重放、18 条闸门 ERROR）。命中即 INFO 跳过（含 spec 名与
        # 原因）；早退路径零 STATE 写入（本函数仅在 error 非空时写 STATE）。
        # 复用 pm_engine._frozen_state 保持 legacy 文本契约兼容（recovery.py
        # in-place redispatch 同款先例）；判定异常 fail-open 不阻塞既有恢复。
        try:
            # 真值判断（code-review item e4fc828f2714）：与 engine.py 派发链对
            # 同一助手的消费口径一致（``if self._frozen_state(spec):``）。
            # 助手契约 -> bool，若未来演进为返回真值非布尔，本恢复路径的
            # frozen 守卫不得因 ``is True`` 身份比较静默失效。Mock 替身的适配
            # 留在测试层——替身实现返回真实 bool 的 _frozen_state（见
            # tests/test_startup_full_scan_async.py 的 pm_engine 替身）。
            frozen = bool(self.pm_engine._frozen_state(entry))
        except Exception:
            frozen = False
        if frozen:
            self.logger.info(
                "event_bus",
                f"Recovery: skip '{name}' — frozen spec awaiting manual "
                f"unfreeze (frozen-replay guard, zero STATE write)",
            )
            return

        # start_after 定时拾取门未到期的 spec（scheduled-spec-pickup）：不是孤儿
        # ——daemon 每轮 dispatch 已按 start_after_pending 正确 skip，recovery 再
        # 重触发只会生产噪音事件（实证 2026-09-11 add-main-tree-deps-provision 每
        # 30 分钟被误标孤儿 ready 重触发一次）。未到期直接跳过，到期后自然拾取。
        try:
            from core.state_machine import start_after_pending

            if start_after_pending(entry):
                self.logger.info(
                    "event_bus",
                    f"Recovery: skip '{name}' — start_after scheduled pickup pending",
                )
                return
        except Exception:
            pass  # 无法判定时不阻塞既有恢复路径（fail-open）

        # 白名单判定：存在存活 agent 子进程 → 视为正在工作，跳过并保留状态
        if self._ready_has_live_child(name):
            self.logger.info(
                "event_bus",
                f"Recovery: skip '{name}' — live child present",
            )
            return
        # 无存活子进程：孤儿 ready 必须重新派发。重派发前清 error 字段
        # （避免旧 error 一直阻塞），但保留 implementer_run 作为历史记录（D2）。
        # 关键：error 清空必须写回 STATE.md，否则下轮 full_scan 仍读到此 error，
        # 该孤儿每 30 分钟被重复重置派发（事故家族「孤儿滞留」的直接成因，
        # 与白名单反转想消除的盲区同源）。dispatch 只消费内存副本 updated，
        # 不会回写，因此此处显式持久化 error=None（补 D4 遗漏点）。
        # 该写回仅在 error **非空**时执行（fix-orphan-ready-recovery-liveness D4）：
        # 对已为 None 的字段写 None 本即空操作，但按 60 秒精触发粒度重复执行
        # 会让每个健康 ready SPEC 每 60 秒产生一次 STATE.md 全量重写 + 一条
        # Updated SPEC 日志——「error 清空必须写回」的论证只对 error 非空成立，
        # 稳态（error 已空）应零写入。
        updated = {k: v for k, v in entry.items() if k != "error"}
        updated["error"] = None
        if entry.get("error") is not None:
            try:
                self.state_machine.update_spec(name, {"error": None})
            except Exception as e:
                # 写回失败不阻断派发：本就靠后续扫描兜底，仅记日志
                self.logger.error(
                    "event_bus",
                    f"Recovery: failed to persist error-clear for orphan '{name}': {e}",
                )
        self.logger.info(
            "event_bus",
            f"Recovery: re-triggering implement for orphan ready '{name}' "
            f"(error cleared, implementer_run preserved)",
        )
        self.pm_engine.handle_event("spec_ready", name, updated)

    def _ready_hold_blocks(self, name: str, entry: dict) -> bool:
        """ready 恢复入口两道「有意等待」早退闸（取消保持 / 派发退避）单点共用。

        code-review item 8bfa3244d4ec：两道闸原只加在 ``recover_orphan_ready``
        入口，full_scan 恢复链的 ``_recover_one`` ready 分支直达
        ``_recover_ready``——ready + ``_cancelled_hold`` 组合一经出现（外部直改
        STATE.md、不带 status 的 update_spec 等路径），30 分钟兜底全扫会清
        error 并重派，绕过 60 秒精触发的取消语义；取消动作只写
        ``_cancelled_hold`` + error、不写 ``_dispatch_backoff_until``，派发侧
        退避闸同样拦不住。两道闸下沉为单点，两入口共用、防判据漂移。

        - ``_cancelled_hold`` 为真（人工取消保持）→ 须早退；
        - ``self.pm_engine._dispatch_backoffed(entry)`` 为真
          （``_dispatch_backoff_until`` 未到期）→ 须早退。

        判定异常按「不早退」fail-open（保底恢复不被闸门吞掉），记日志后返回
        False。返回 True 表示「须早退」。
        """
        try:
            # 有意等待早退 ①：人工取消保持（_cancelled_hold）
            if entry.get("_cancelled_hold"):
                return True
            # 有意等待早退 ②：派发退避期（_dispatch_backoff_until 未到期）。
            # 读既有判据 _dispatch_backoffed，异常 fail-open 到「不早退」。
            if self.pm_engine._dispatch_backoffed(entry):
                return True
        except Exception as e:
            self.logger.error(
                "event_bus",
                f"Ready recovery early-exit gate failed for '{name}' "
                f"(fail-open, proceeding with recovery): {e}",
            )
        return False

    def recover_orphan_ready(self):
        """孤儿 ready 短周期精触发（fix-orphan-ready-recovery-liveness D3/D4）。

        逐条扫描 ``ready`` 态 SPEC，对确无驱动的条目走与既有 full_scan 恢复
        **完全同源**的 ``_recover_ready`` 处理路径——不复制判据、不新增第二
        实现点，恢复延迟从「最坏一个扫描周期（30 分钟）」降到「最坏一个精触发
        周期（60 秒）」。full_scan 仍为兜底，``schedule.poll_interval_minutes``
        语义不变。

        入口先过两道「有意等待」早退（design D3），二者 MUST 零 STATE 写入、
        MUST NOT 打印「re-triggering implement for orphan ready」日志：

        - ``_cancelled_hold`` 为真（人工取消保持）→ 跳过；
        - ``self.pm_engine._dispatch_backoffed(entry)`` 为真（``_dispatch_backoff_until``
          未到期）→ 跳过——``error`` 承载退避原因（``_handle_dispatch_lock_conflict``
          写入的「backoff until」），精触发不得抹掉它。

        任一闸门判定异常 MUST 按「不早退」fail-open（保底恢复不被新闸门吞掉），
        记日志后继续走既有恢复路径。

        **核对结论（2026-09-17，以代码为准）——精触发未绕过任何闸门**：
        恢复侧既有门 = ``start_after_pending``（本文件 ``_recover_ready`` 内）、
        存活子进程（``_ready_has_live_child``）与 frozen 复核（alert-noise-
        governance 2.1：frozen=True 跳过恢复、零 STATE 写入——有意等待态，
        冻结 spec 的唯一出路是补内容后人工 unfreeze_spec）；派发侧既有门（``_on_spec_ready``）
        = 关闭中 / 10 秒冷却 / 单飞 /
        ``has_active_worktree`` / ``_dispatch_backoffed`` / ``start_after`` / 依赖，
        精触发经 ``_on_spec_ready → _enqueue → _process_queue`` 全链路生效。
        方位校正：``_instant_fail_cooled`` 与并发闸 ``max_concurrent`` 不在
        ``_on_spec_ready`` 内、而在 ``_process_queue`` 的候选筛选与调度处，经上述链路
        同样生效，判定为「未被绕过」。另须纠正的原表述：``_recover_ready`` 与
        ``_on_spec_ready`` 均**不读** ``_cancelled_hold``，故该守卫即本入口的
        早退闸门（复用既有标记，非新判据）。

        单点化（code-review item 8bfa3244d4ec）：两道有意等待早退下沉为
        ``_ready_hold_blocks``，由本入口与 full_scan 恢复链（``_recover_one``
        ready 分支）共用——full_scan 侧同样尊重取消保持/派发退避，30 分钟
        兜底不再打穿取消语义。命中早退不计数（``handled`` 口径不变）。

        **有界性核对（design D4，真实吸收点是队列去重而非冷却窗口）**：重复
        恢复尝试由 ``_enqueue`` 按 ``(spec_name, agent_type)`` 去重吸收——已入队等待并发槽的 SPEC
        不会被 60 秒重试重复入队。``_pending_dispatches`` 单飞与 ``_last_dispatch_at``
        10 秒冷却（``DISPATCH_COOLDOWN_SECONDS = 10``）
        只吸收**秒级**重复触发，**不足以**吸收 60 秒间隔的重试——故有界性依赖
        队列去重与本入口的两道有意等待早退闸门，MUST NOT 依赖冷却窗口（后续
        删去重或误以为冷却兜住都会破坏有界性）。

        稳态（error 为空、无存活子进程）经 ``_recover_ready`` 零 STATE 写入
        （D4），不会产生「写 error → 触发 spec_ready 事件」的自激。

        统计口径（code-review item 42bc50bb86b2）：``handled`` 沿用
        ``_recover_one``/``_run_full_scan_body`` 既有语义——**含有意跳过**：
        进入 ``_recover_ready`` 后因 frozen / start_after 未到期 / 存活子进程
        零动作早退的条目同样计入 handled（``_recover_one`` docstring 明示
        「True 表示处理成功（含有意跳过）」），故 handled>0 不等于「发生了
        恢复动作」；入口两道有意等待早退（取消保持 / 派发退避）则不计数。
        """
        try:
            current_specs = self.state_machine.read_all()
        except Exception as e:
            self.logger.error(
                "event_bus",
                f"Orphan ready recovery read failed: {e}",
            )
            return
        handled = 0
        failed = 0
        for name, entry in current_specs.items():
            if not isinstance(entry, dict):
                # 与 _run_full_scan_body 双保险分支同口径：跳过留痕不静默
                self.logger.warning(
                    "event_bus",
                    f"Orphan ready recovery 跳过非法条目 '{name}'（非 dict），"
                    f"以防恢复崩溃",
                )
                failed += 1
                continue
            if entry.get("status") != "ready":
                continue
            # 入口两道「有意等待」早退（code-review item 8bfa3244d4ec）：单点
            # 判定 _ready_hold_blocks 与 full_scan 恢复链（_recover_one ready
            # 分支）共用，异常 fail-open 在 helper 内处理；命中不计数。
            if self._ready_hold_blocks(name, entry):
                continue
            try:
                self._recover_ready(name, entry)
                handled += 1
            except Exception as e:
                self.logger.error(
                    "event_bus",
                    f"Orphan ready recovery failed for '{name}': {e}",
                )
                failed += 1
        if handled or failed:
            self.logger.info(
                "event_bus",
                f"Orphan ready recovery complete: handled={handled}, "
                f"failed={failed}, total={len(current_specs)}",
            )

    def _ready_has_live_child(self, spec_name: str) -> bool:
        """判定 SPEC 是否仍有存活的 agent 子进程（D4 白名单存活依据）。

        接口选型（fix-dispatch-orphan 5.1）：优先复用姊妹变更
        improve-run-lifecycle-governance 落地的 ``agent_runner.has_live_attempt(spec)``。

        兜底实现（fix-orphan-ready-recovery-liveness 补丁）：曾以纯 mtime 回退
        （run 文件 mtime < 120s → 视为活跃）；该兜底不检查末行终态，导致 daemon
        主动 SIGTERM 杀掉的 run（流文件新鲜但末行已是 error 终态）被误判为存活，
        阻塞恢复（2026-09-17 事故）。现兜底 ③ 已加入 ``_file_tail_is_terminal``
        判定——末行已为终态的文件不得作为存活依据（与 ``has_live_attempt``
        的 ``_stream_recent`` 修正同口径，共用 ``RUN_TERMINAL_EVENT_TYPES`` 单源）。

        不重复造锁机制（锁归姊妹变更）；此处仅做「进程表 + run 文件存活判定」的
        轻量存活探测，与姊妹变更语义一致即满足白名单需求。
        """
        # 1) 优先：若姊妹变更已落地 has_live_attempt，直接复用
        agent_runner = getattr(self.pm_engine, "agent_runner", None)
        if agent_runner is not None and hasattr(agent_runner, "has_live_attempt"):
            try:
                if agent_runner.has_live_attempt(spec_name):
                    return True
            except Exception as e:
                # 探测异常不再静默（code-review item 586896a04cd5）：探测坏掉时
                # 静默降级到更弱的兜底，可能把真有驱动的 ready/testing 误判为
                # 无驱动（或反之），且无任何「为何卡在恢复路径」的痕迹。
                self.logger.warning(
                    "event_bus",
                    f"has_live_attempt 探测异常 '{spec_name}'（降级兜底）: "
                    f"{type(e).__name__}: {e}",
                )

        # 2) 兜底：pgrep 匹配 worktree 下的 claude 进程
        if self._pgrep_live_worktree(spec_name):
            return True

        # 3) 兜底：implementer_run 指向的最新 run 文件 mtime < 120s 且末行非终态
        #    （fix-orphan-ready-recovery-liveness：曾仅判 mtime，导致 daemon 主动
        #    SIGTERM 补写的终态 run 在 120s 窗口内被误判为存活；现已加入
        #    ``_file_tail_is_terminal`` 判定，与 ``has_live_attempt`` 的
        #    ``_stream_recent`` 修正同口径）
        run_file = self._latest_impl_run_file(spec_name)
        if run_file is not None and self._run_file_recent(run_file, 120):
            from core.agent_runner.liveness import _file_tail_is_terminal
            if not _file_tail_is_terminal(run_file):
                return True

        return False

    @staticmethod
    def _pgrep_live_worktree(spec_name: str) -> bool:
        """pgrep 匹配 ``.claude/worktrees/{impl,verify,repair}-<spec>-*`` 的 claude 进程。

        orphaned-state-probe-calibration 1.4：从「同语义孪生」改为直接复用
        admin_monitor._pgrep_live_worktree——修复 repair- 前缀失明时只改一处，
        避免孪生漂移（实测：admin_monitor 曾先行补 repair 而本处遗漏会
        造成恢复链与检测链口径不一致）。行为与 admin_monitor 完全一致：
        pgrep -f "{impl,verify,repair}-<spec>-" 任一命中即判存活。
        add-harness-adapter-layer 5.1：patterns 源头改经 current adapter
        （worktree_pgrep_patterns），本处经上述委托同源生效，不再双写。

        处置记录（书面 defer，fix-robustness-edge-cases 1.1）：cmdline 子串
        匹配在 spec 名互为前缀时误判活性，判定对象是 worktree 目录名而非 run
        流文件，不在本 SPEC 字面范围；误判方向 fail-open 不误杀。承接方：待
        worktree 活性 SPEC。
        """
        from core.admin_monitor import _pgrep_live_worktree as _impl

        return _impl(spec_name)

    def _latest_impl_run_file(self, spec_name: str) -> Optional[Path]:
        """STATE.md implementer_run 指向的最新 run 文件（复用 dashboard 解析）。

        解析失败记 WARNING 后返回 None（code-review item 586896a04cd5）：旧实现
        静默吞异常，「探测坏掉」（API 改名/run 文件损坏/权限）与「确实无 run」
        不可区分，使判定静默降级而无迹可查。
        """
        try:
            from core.run_task_track import find_impl_run_file

            project_root = getattr(self.pm_engine, "project_root", None)
            if project_root is None:
                return None
            return find_impl_run_file(Path(project_root), spec_name)
        except Exception as e:
            self.logger.warning(
                "event_bus",
                f"_latest_impl_run_file 解析异常 '{spec_name}'（按无 run 处理）: "
                f"{type(e).__name__}: {e}",
            )
            return None

    @staticmethod
    def _run_file_recent(run_file: Path, seconds: int) -> bool:
        """run 文件 mtime 在 seconds 内视为活跃。"""
        try:
            mtime = run_file.stat().st_mtime
            return (time.time() - mtime) < seconds
        except OSError:
            return False

    # ── Internal ──────────────────────────────────────────────────

    def _watch_loop(self):
        """Poll STATE.md for changes using checksum comparison.

        持续失败退避（code-review item 2f1dd6067c88）：STATE.md 长期不可读
        （权限损坏/磁盘故障）时，read_all/dispatch 异常仅记日志、`_last_checksum`
        保持旧值（事件不丢，该设计保留），但固定 2s 重试会各刷一条 error
        （约 1800 条/小时）。连续失败按 2→4→…→60s 指数退避（封顶 60s），
        任一轮正常走完（含 checksum 未变化的空轮）即复位。
        """
        fail_backoff = 2.0
        while self._running:
            try:
                if not self.state_path.exists():
                    time.sleep(2)
                    # 文件缺失视为正常空轮，同样复位退避（与 docstring「任一
                    # 轮正常走完即复位」口径一致）：本分支固定睡 2s、不消费
                    # fail_backoff，不复位会把残留高退避沿用到文件恢复后的
                    # 首个真实失败轮。
                    fail_backoff = 2.0
                    continue

                current_hash = self._file_checksum()
                if current_hash != self._last_checksum:
                    self.logger.debug("event_bus", "STATE.md changed, dispatching...")
                    # `_last_checksum` MUST 在 read_all/dispatch **成功之后**才提交
                    # （code-review item d7151c041831 / 15f8ddcb4713）：旧实现先提交
                    # checksum 再读盘/派发，若读盘抛异常（外层 except 只记日志），
                    # 该次状态变化事件被静默丢弃、且下轮 checksum 已相同不再触发
                    # ——一次变更永久丢失（仅 30 分钟全扫兜底）。改为成功后提交：
                    # 失败时 checksum 保持旧值，下一 tick 自然重试。
                    # 此处预读仅作读取失败闸（失败则不提交 checksum）；diff 由
                    # _dispatch_changes 持锁重读盘上最新状态承担（code-review
                    # item 8780d9734a12），锁外读数不进 diff。
                    current_specs = self.state_machine.read_all()
                    self._dispatch_changes(current_specs)
                    self._last_checksum = current_hash
            except Exception as e:
                self.logger.error("event_bus", f"Watch error: {e}")
                # 连续失败拉长重试间隔（见 docstring 说明），避免长期故障下的
                # 重试风暴；事件不丢语义不变——失败轮 checksum 保持旧值。
                time.sleep(min(fail_backoff, 60.0))
                fail_backoff = min(fail_backoff * 2, 60.0)
                continue

            # tasks.md 变化即时唤醒巡检（evo-promotion-lint-wakeup 2.1）：整体
            # 再兜一层——本巡检的任何异常 MUST NOT 汇入上方 fail_backoff 通道
            # （设计「边界与护栏」：单个 tasks.md 不可读不得把全局 STATE.md
            # watch 拖进 2→60s 退避、延迟全量状态事件），失败由 30 分钟
            # full scan 兜底重试。
            try:
                self._check_tasks_wakeup()
            except Exception as e:
                self.logger.warning(
                    "event_bus",
                    f"tasks.md 唤醒巡检异常（已隔离，不进 watch 退避）: "
                    f"{type(e).__name__}: {e}",
                )

            fail_backoff = 2.0
            time.sleep(2)  # Poll every 2 seconds

    def _periodic_scan_loop(self, interval_minutes: float):
        """Periodic full scan as fallback. 每轮热读 poll_interval（配置热更新生效）。"""
        while self._running:
            # 非数值/非有限脏值统一回退缺省 30.0（code-review items
            # 0033524fcb73 / 0f030f51ed6f）——归一口径走模块级单点助手
            # _normalize_poll_interval（code-review b0d3b024cb79，与 start()
            # 启动基准共用，bool 短路 / float 转换 / isfinite / 非正回退 /
            # 异常捕获族两处并集不再双写）。此处静默归一不打告警——热读每轮
            # 命中会随归一后的 30 分钟周期重复刷屏（start() 已留一次性
            # warning）。归一结果恒为正有限 float，透传下方 max()/sleep()
            # 无再抛风险——否则异常冲出 while 杀死扫描线程，周期兜底全扫、
            # 悬空 run 清扫与 code-fix checkpoint 全部静默失效。
            schedule = self.config.get("schedule", {})
            if isinstance(schedule, dict):
                interval = _normalize_poll_interval(
                    schedule.get("poll_interval_minutes", interval_minutes))
            else:
                # 段级类型损坏（schedule 键值为 null/列表/标量）按缺省 30.0
                # 回退——既有实现经 .get 链 AttributeError 捕获落到同一值；
                # 缺失键走上方 {} 默认、仍回退启动透传的 interval_minutes。
                interval = 30.0
            time.sleep(max(float(interval), 0.5) * 60)
            if self._running:
                self.logger.debug("event_bus", "Periodic scan triggered")
                # ── 运行期悬空 run 清扫（add-runtime-run-sweeper 3.1/3.2）──
                # 每轮 full_scan() **前**调用：先扫后 scan，让当轮 full_scan
                # 消费最新终态事实。经既有 pm_engine → agent_runner 引用，
                # 无新增构造参数。异常降级 WARNING 不阻断当轮扫描。
                # 级别偏离登记（code-review item 2f038f160eed）：与下方 full_scan
                # 失败的 error 有意分档——清扫失败只令悬空 run 滞留一个周期
                # （下轮自动重试，当轮扫描不受影响）；full_scan 失败则整轮恢复
                # 链失效，故取 error。
                try:
                    # 与 _admin_inflight_guard / _ready_has_live_child 同口径
                    # （code-review item d6bd0da27b69）：agent_runner 未装配时
                    # 属性链直访每周期抛 AttributeError 刷 warning 噪音、清扫
                    # 静默失效——debug 留痕跳过。
                    agent_runner = getattr(self.pm_engine, "agent_runner", None)
                    if agent_runner is None:
                        self.logger.debug(
                            "event_bus",
                            "Runtime dangling-run sweep skipped: "
                            "agent_runner not available",
                        )
                    else:
                        agent_runner.sweep_dangling_runs()
                except Exception as e:
                    self.logger.warning(
                        "event_bus",
                        f"Runtime dangling-run sweep failed (scan continues): "
                        f"{type(e).__name__}: {e}",
                    )
                # 基线快照段（_update_known_state → read_all）无异常保护，STATE.md
                # 并发撕裂/瞬时 I/O 故障抛 OSError 等会冲出循环杀死扫描线程，
                # 30 分钟兜底全扫、悬空清扫与 code-fix checkpoint 全部失效——
                # 对齐 _run_full_scan_body 读取阶段「不得静默中止」口径降级记 error。
                try:
                    self.full_scan()
                except Exception as e:
                    self.logger.error(
                        "event_bus",
                        f"Periodic full scan failed (scan continues): "
                        f"{type(e).__name__}: {e}",
                    )

    def _file_checksum(self) -> str:
        """Compute MD5 checksum of STATE.md.

        读取失败记 WARNING 并返回 ``""``（code-review item 6070d3553ede）：旧实现
        静默吞异常且与「文件缺失」共用 ``""`` 哨兵，使不可读/半写的 STATE.md 与
        被删除无法区分、I/O 故障无任何诊断，且瞬态失败会造成 hash 抖动让 watcher
        误判文件变更。此处留痕异常类型（哨兵语义保持不变——文件确实缺失时
        调用方按空内容处理是正确的）。
        """
        if not self.state_path.exists():
            return ""
        try:
            content = self.state_path.read_bytes()
            return hashlib.md5(content).hexdigest()
        except Exception as e:
            self.logger.warning(
                "event_bus",
                f"STATE.md 校验和读取失败（按空内容处理）: {type(e).__name__}: {e}",
            )
            return ""

    def _shrink_guard_triggered(self, current_count: int, snapshot_size: int) -> bool:
        """非空残缺读回缩守卫判据（快照侧与唤醒名单侧共用单点，须同步演进）。

        MUST 在 ``_state_lock`` 内调用（两条调用链均持锁）。判据三要素
        （code-review item 88ef661cbf0b 修订 9065a4c92064 的锚定口径）：

        - 收缩对照锚取「上一轮读数」``_last_read_specs_count`` 与既有快照
          规模 ``snapshot_size`` 的较大者：读数锚在守卫触发轮会被刷新为
          本轮残缺读数，仅以它为判据时，第二次不同规模的残缺读（仍不足
          既有快照一半、但已达上次残缺读一半以上）会被误判权威读数而放行
          收缩；并入快照规模（只在被接受的读数轮重写、守卫轮不缩）使对照
          锚在残缺写窗口内保持事前规模。
        - 连续两轮确认：上一轮也被守卫拦截且读数与本轮一致
          （``_shrink_pending_count == current_count``，该锚仅由
          ``_build_known_snapshot`` 写）才放行收敛——持续性收缩（人工批量
          归档过半等）在第二轮读数持平时确认，残缺写窗口内逐轮增长的读数
          与拦截轮读数不相等、始终拦截。
        - 冷启动旁路：``snapshot_size`` 为 0（无既有快照可保）时不判收缩，
          读数即真相（b5a3c198c9c3 同口径）。对照锚并入快照规模后不再单设
          「读数锚为 0」旁路——快照非空而读数锚尚为 0 的轮次同样须受守卫
          保护，否则首轮残缺读直接重写快照（回归用例
          test_two_different_partial_reads_then_recovery_keeps_snapshot 钉住）。

        返回 True 表示本轮读数疑似残缺收缩，调用方应跳过重写/重建并保留
        既有状态待下一轮确认。
        """
        authority = max(self._last_read_specs_count, snapshot_size)
        return (
            bool(snapshot_size)
            and current_count * 2 < authority
            and self._shrink_pending_count != current_count
        )

    def _refresh_tasks_wake_list(self, current_specs: dict):
        """重建 tasks.md 即时唤醒名单（evo-promotion-lint-wakeup 2.1）。

        MUST 在 ``_state_lock`` 内调用（调用方 ``_dispatch_changes`` 已持锁），
        与 ``_known_specs`` 共用同一轮读数。名单判据：status=drafted（None
        归一口径同 ``_diff_specs``）且 STATE error 含
        ``_TASKS_LINT_WAKE_PHRASE``（子串匹配，见常量注释）。整体替换字典
        对象——status 推进/错误清除的 spec 自然出名单；空读降级分档（与
        ``_diff_specs`` 空读守卫同口径）：疑似截断/清空保留既有名单待下一轮
        确认（有意保守）；非空残缺读同守卫（code-review item f9f8ee35506c，
        快照侧 5ce21736ef35 的名单侧对齐）：本轮读数较收缩对照锚骤减过半时
        保留既有名单待下一轮确认（88ef661cbf0b 修订：判据单点
        ``_shrink_guard_triggered``——对照锚并入既有快照规模、连续两轮读数
        一致才放行收敛，与快照侧同步演进），否则残缺读中消失的 lint 拒绝
        drafted spec 会被移出名单并摘除 checksum 登记，文件恢复后再次入名单
        按「首见登记不触发」处理——人工修复 tasks.md 的即时唤醒通道对该
        spec 静默失效；
        ``_empty_changes_registry()`` 判定合法空态（全新
        空项目/全部 SPEC 已归档，code-review item f00dbaa944ac）时收敛清空
        三表——此刻已无任何非空 diff 轮可刷新名单，滞留名单会使 watch 每
        2s 对已归档 spec 持续做 tasks.md checksum 巡检（对齐快照守卫
        「读数确认后放行收敛」语义）。

        调用方 MUST 先于 ``_diff_specs`` 调用本方法（同一锁、同一轮读数）：
        收缩判据单点 ``_shrink_guard_triggered``（与 ``_build_known_snapshot``
        共用），消费「上一轮读数」锚 ``_last_read_specs_count`` 与「连续两轮
        一致」确认锚 ``_shrink_pending_count``——二者均由守卫轮尾的
        ``_build_known_snapshot`` 写；而后于 diff 调用则锚已被本轮刷新/改写、
        骤减判据恒为假、守卫永不触发。
        """
        if not current_specs:
            if self._empty_changes_registry():
                # 合法空态收敛：_tasks_wake_list 整体替换空字典（写侧既有
                # 契约同形）；checksums/read_failed 用 clear() 就地清空——
                # 单操作 C 级原子调用，不与 watch 单写线程的无锁单操作写
                # （登记/更新/增删）交错产生读改写竞态，表对象身份不变。
                self._tasks_wake_list = {}
                self._tasks_wake_checksums.clear()
                self._tasks_wake_read_failed.clear()
            return
        # 非空残缺读守卫（code-review item f9f8ee35506c，判据单点
        # _shrink_guard_triggered，88ef661cbf0b 修订：对照锚并入既有快照
        # 规模 + 连续两轮读数一致才放行收敛，与 _build_known_snapshot 同步
        # 演进）：本轮读数较收缩对照锚骤减过半视为外部残缺写中间态而非权威
        # 删除——照常重建会移出既有名单条目并摘除其 checksum 登记（恢复后
        # 按「首见」重新登记不触发），保留既有名单待下一轮确认。快照规模取
        # _known_specs（仅在被接受的读数轮重写、守卫轮不缩），与快照侧守卫
        # 同锚同判据；锚由本方法调用后的 _diff_specs 内刷新（调用序契约见
        # docstring），本方法不自行维护锚。
        if self._tasks_wake_list and self._shrink_guard_triggered(
            len(current_specs), len(self._known_specs)
        ):
            self.logger.warning(
                "event_bus",
                f"STATE.md 读出条目数骤减（对照锚 "
                f"{max(self._last_read_specs_count, len(self._known_specs))} → "
                f"{len(current_specs)}，可能为外部残缺写中间态）：跳过本轮"
                f"唤醒名单重建，保留既有名单待下一轮确认",
            )
            return
        wake: Dict[str, dict] = {}
        for name, entry in current_specs.items():
            if not isinstance(entry, dict):
                # 非 dict 条目跳过（与 _diff_specs 的 d392b921a012 双保险同口径）
                continue
            if (entry.get("status") or "drafted") != "drafted":
                continue
            if _TASKS_LINT_WAKE_PHRASE not in str(entry.get("error") or ""):
                continue
            wake[name] = entry
        self._tasks_wake_list = wake
        # 出名单的 spec 同步摘除 checksum 登记与失败态标记：再次入名单按
        # 「首见」重新登记（期间的 checksum 变化由 30 分钟 full scan 兜底，
        # 与首见不触发语义一致）。
        # [fenix-ignore:8c1293853c04] GIL 下 set()/dict() 对精确 dict 是整段持
        # 锁 C 调用、不与写线程交错（实测并发插入 5 万轮零 RuntimeError，
        # Python 层活字典迭代对照组可复现），本行 Python 层迭代的只是线程本地
        # 差集，对两表的跨线程访问全为单操作原子，所称 RuntimeError 不可达；
        # 残留登记由下一轮 diff 自清（本段上方注释即此设计）。
        # 差集须并入未登记 checksum 的失败/不安全名标记（安全分量校验未过与
        # 首次读取失败先于登记即 add），否则其 read_failed 条目永不清理、
        # 再入名单时首见失败 WARNING 被静默吞掉。
        for stale in (set(self._tasks_wake_checksums) | set(self._tasks_wake_read_failed)) - set(wake):
            self._tasks_wake_checksums.pop(stale, None)
            self._tasks_wake_read_failed.discard(stale)

    def _check_tasks_wakeup(self):
        """tasks.md 变化即时唤醒巡检（evo-promotion-lint-wakeup 2.1/2.2）。

        由 ``_watch_loop`` 每个健康 tick 调用（2 秒粒度）。只对唤醒名单
        （``_refresh_tasks_wake_list`` 维护）内的 spec 计算 tasks.md
        checksum，名单外零文件扫描。checksum 变化 → 复用 spec_drafted 恢复
        出口（同 ``_recover_one`` drafted 分支：start_after 门与
        promote_mode=manual 短路在 ``_on_spec_drafted`` 入口天然生效）。

        同值抑制（设计 B.3）：lint 仍败时 STATE error 重写为同值——STATE
        checksum 变化刷新名单，但 tasks.md checksum 未变 → 不重复触发、
        不重复打日志；文件内容确实变化（checksum 变了）→ 再评，即使 error
        终值相同。

        异常面（设计「边界与护栏」）：单条 tasks.md 读取/checksum 异常只记
        WARNING 并跳过该条（持续失败仅状态翻转沿记一条，防 2s 粒度告警
        风暴），MUST NOT 汇入 ``_watch_loop`` 既有 fail_backoff 通道；调用
        方对整体再兜一层 try。派发失败同样单条捕获记 WARNING（对齐
        →testing 即时派发先例），full scan 兜底重试。
        """
        wake_list = dict(self._tasks_wake_list)
        if not wake_list:
            return
        project_root = getattr(self.pm_engine, "project_root", None)
        if project_root is None:
            return
        for name, entry in wake_list.items():
            # spec 名分量校验（code-review item 8f73f7c717e1，serving.
            # _spec_name_path_error 同款「拼点前按分量拒绝」纪律）：read_all
            # 解析出的 spec 名直接内插 spec/changes/<名>/tasks.md，含路径
            # 分隔符或 '..' 分量的病理名会把读取引出 spec/changes。净化比对
            # 口径——名字经 safe_component 改写即视为病理，WARNING 沿记一条
            # （复用 _tasks_wake_read_failed 防 2s 告警风暴，退场清理同读取
            # 失败通道）后跳过该条巡检，fail-open 不阻断 watch 循环。
            if safe_component(name) != name:
                if name not in self._tasks_wake_read_failed:
                    self._tasks_wake_read_failed.add(name)
                    self.logger.warning(
                        "event_bus",
                        f"tasks.md 唤醒巡检跳过路径不安全 spec 名 '{name}'"
                        f"（分量校验未过，不进 watch 退避）",
                    )
                continue
            try:
                tasks_path = (
                    Path(project_root) / "spec" / "changes" / name / "tasks.md"
                )
                digest = hashlib.md5(tasks_path.read_bytes()).hexdigest()
            except Exception as e:
                if name not in self._tasks_wake_read_failed:
                    self._tasks_wake_read_failed.add(name)
                    self.logger.warning(
                        "event_bus",
                        f"tasks.md checksum 读取失败（跳过该条，不进 watch "
                        f"退避）'{name}': {type(e).__name__}: {e}",
                    )
                continue
            self._tasks_wake_read_failed.discard(name)
            last = self._tasks_wake_checksums.get(name)
            if last is None:
                # 首见登记不触发：当前 checksum 对应的文件内容正是 STATE
                # error 所载 lint 拒绝的成因，此刻触发只会原样重跑一次失败
                # lint（人工尚未修复）。
                self._tasks_wake_checksums[name] = digest
                continue
            if digest == last:
                # 同值抑制：lint 仍败重写同值 error（STATE checksum 变化刷新
                # 了名单与 entry），tasks.md 内容未变 → 不重复触发、不重复
                # 打日志。
                continue
            self._tasks_wake_checksums[name] = digest
            self.logger.info(
                "event_bus",
                f"tasks.md changed for lint-failed drafted spec '{name}', "
                f"re-triggering promote wakeup",
            )
            try:
                self.pm_engine.handle_event("spec_drafted", name, entry)
            except Exception as e:
                self.logger.warning(
                    "event_bus",
                    f"tasks.md 即时唤醒派发失败（full_scan 兜底重试）"
                    f"'{name}': {type(e).__name__}: {e}",
                )

    def _build_known_snapshot(self, specs: dict, prev_known: dict) -> dict:
        """构造下一轮已知状态快照（``_known_specs`` 重写的单点实现）。

        供 ``_update_known_state`` 与 ``_diff_specs`` 尾部共用（code-review
        item 15846c8f8c49）：归一规则演进时只改此处，避免两份同构拷贝漏改
        一处造成快照口径漂移。

        - status None 归一（code-review item a1210ff24c15）：.get 默认值只兜
          键缺失，手改 STATE.md 写出显式 null（YAML 空值）时返回 None 原样
          入快照；``or "drafted"`` 形态与 _diff_specs diff 循环的 new_status
          取值同口径（该处为 diff 语义消费点、不收编进本助手），两处须
          同步演进。
        - 非 dict 条目沿用旧已知状态（无则不登记），与 recovery 段/
          _find_dependents 的 isinstance 双保险同口径（code-review item
          609c98e20eff）：read_all 契约已剔除坏条目，此处为解析层回归时的
          双保险；``elif name in`` 而非 .get 缺省 None，避免把 None 引入
          快照（a1210ff24c15 归一口径）。
        - 回缩守卫（code-review 5ce21736ef35，空段守卫 3838697ca747 /
          601892dd73ec 的非空残缺变体；锚定修正 9065a4c92064、二次残缺读
          修订 88ef661cbf0b）：判据单点 ``_shrink_guard_triggered``——本轮
          条目数较收缩对照锚（「上一轮读数」与既有快照规模的较大者）骤减
          过半视为异常残缺读而非权威删除，原样返回既有快照（缺失条目不剔
          除）；且须连续两轮读数一致处于同一收缩区间才放行收敛——对照锚若
          只取守卫触发轮刚刷新的残缺读数，第二次不同规模的残缺读（仍不足
          既有快照一半）会被误当权威读数收缩快照。持续性收缩（人工批量归
          档过半等）在第二轮读数持平时确认放行；文件在中间态窗口后恢复则
          读数回升放行、快照从未收缩——两种走向都不会把存量 SPEC 误判
          「新出现」重放 hook 事件。
        """
        # 非原子外部写者（手工编辑器 truncate+write 中间态、第三方工具）的
        # truncate 后 write 前中间态可产出「可解析但残缺」的非空读数：部分
        # 条目从本轮消失，照常重写快照会剔除它们——文件恢复后 watcher 感知
        # checksum 变化，这些条目 old_status=None 被判「新出现」，hook 事件
        # （from=None）被重放（PM 队列侧有 status 过滤兜底，hook 无吸收）。
        # 本轮条目数较收缩对照锚骤减过半即跳过重写并留痕（单次读数间隔内
        # 合法删除不会消失过半；锚随每轮读数刷新——含守卫触发轮——人工批量
        # 清理属低频显式动作，连续两轮读数持平即放行收敛确认；
        # code-review item 9065a4c92064：旧实现较快照比较、锚永不收缩，
        # 永久性收缩无收敛路径、warning 每轮重刷。88ef661cbf0b：对照锚须
        # 并入既有快照规模并要求连续两轮一致，否则守卫触发轮刷新的残缺锚
        # 会让第二次不同规模的残缺读绕过守卫收缩快照、恢复后把存量 SPEC
        # 误判「新出现」重放 hook 事件）。
        # 冷启动残余窗口（code-review item b5a3c198c9c3）：本守卫要求
        # bool(prev_known) 为真，冷启动基线（prev_known 空）天然旁路——
        # start() 的三次短窗重试只拦「解析成功但读出空段」与异常，基线窗口
        # 内若恰读得 truncate+write 中间态的「非空但残缺」读数（如 100 条只
        # 解析出 3 条），基线以残缺集收场且 _snapshot_baseline 因快照非空
        # 不再重建，首轮 diff 会把其余存量 SPEC 判「新出现」并重放 hook
        # 事件（2026-09-07 事故同族：PM 侧有 status 过滤兜底、hook 无吸收）。
        # 与 _update_known_state 已登记的空基线残余窗口同属启动期未覆盖面，
        # 实际概率未核实，留待后续治理排期（如首轮/次轮读数稳定比对后再落
        # 基线）。
        # 判据须先于读数锚刷新计算（守卫触发轮锚会被改写为本轮残缺读数，
        # 后算则骤减判据恒为假）；warning 文案复用刷新前的锚值，与判据
        # 所示对照锚一致。
        prev_read_count = self._last_read_specs_count
        shrinking = self._shrink_guard_triggered(len(specs), len(prev_known))
        self._last_read_specs_count = len(specs)
        if shrinking:
            # 登记本轮拦截读数供下一轮「连续两轮一致」确认（确认锚唯一写点
            # 在本方法，名单侧只读——调用序契约见 _refresh_tasks_wake_list
            # docstring 与 _dispatch_changes 注释）。
            self._shrink_pending_count = len(specs)
            self.logger.warning(
                "event_bus",
                f"STATE.md 读出条目数骤减（对照锚 "
                f"{max(prev_read_count, len(prev_known))} → "
                f"{len(specs)}，可能为外部残缺写中间态）：跳过本轮快照重写，"
                f"保留既有快照；连续两轮读数一致才放行收敛",
            )
            return dict(prev_known)
        # 非收缩轮（含确认放行轮）清空确认锚：收缩序列一旦被正常读数打断，
        # 下一次收缩须重新积累连续两轮一致，不沿用旧拦截轮的读数。
        self._shrink_pending_count = None
        next_known = {}
        for name, entry in specs.items():
            if isinstance(entry, dict):
                next_known[name] = entry.get("status") or "drafted"
            elif name in prev_known:
                next_known[name] = prev_known[name]
        return next_known

    def _update_known_state(self, warn_on_empty: bool = True):
        """Update internal snapshot of known SPEC states（持 _state_lock 串行化）。

        ``warn_on_empty=False`` 供 start() 冷启动空段短窗重试的后续尝试静默
        复用（code-review item 9d5342f91f03）：空读守卫的 warning 每次空读
        各刷一条，重试循环内由 start() 统一收口为至多一行，避免启动期噪音。
        """
        # 读快照必须在临界区内取得（0d392c7aaec3）：「锁外 read_all → 锁内整体
        # 重写」存在窗口，窗口内另一线程经 _diff_specs 刚写入的快照会被本线程
        # 用旧快照整体覆盖（更新丢失），违背 ``__init__`` 中 ``_known_specs``
        # 并发保护注释块声明的读-改-写原子不变式。read_all 为纯盘读解析、不持其他锁，锁内调用无死锁风险
        # （RLock 亦允许既有持锁调用方重入）。
        with self._state_lock:
            specs = self.state_machine.read_all()
            # 空读视为异常读而非权威删除（code-review 601892dd73ec，与
            # _diff_specs 的 3838697ca747 空读守卫同口径）：STATE.md 被外部
            # 截断/清空时若照常重写快照，``_known_specs`` 会被整体清空——
            # 截断窗口内重启则 start() 建立空基线（解析成功不抛错），文件恢复
            # 后 watcher 的 checksum 变化会把全部存量 SPEC 判为「新出现」并
            # 重放 hook 事件（_snapshot_baseline 判空重建恰好使该形态持续存在
            # 而非自愈）。保留既有快照并跳过重写，待下一轮读数确认。冷启动
            # 一腿（本守卫无既有快照可保）由 start() 的短窗重试收窄
            # （code-review item 9d5342f91f03）：重试耗尽仍空时按空基线继续，
            # 属已知残余窗口。
            if not specs:
                if warn_on_empty:
                    # 空态二义消解（code-review item 755406bad371）：读出空段
                    # 既可能是外部截断/清空事故，也可能是合法空态（全新空项目
                    # /全部 SPEC 已归档后 STATE.md 本就是空段）——后者下
                    # _known_specs 恒为空，_snapshot_baseline 的判空重建门每轮
                    # full_scan 都放行本方法，下方 warning 以 poll_interval 节奏
                    # 重复重刷（稳态噪音、文案与真实原因相反，稀释真实截断
                    # 事故的信噪比）。复核 spec/changes 目录消歧：确无在册
                    # SPEC 按合法空态降 debug；目录非空而读数为空才按截断/
                    # 清空告警；复核自身异常时保守维持既有告警口径
                    # （_empty_changes_registry fail-soft）。
                    if self._empty_changes_registry():
                        # 复位口径同 _diff_specs 合法空态分支（快照与收缩锚
                        # 一并复位，复建 SPEC 不被陈旧锚拦、from 不取陈旧值）。
                        self._known_specs = {}
                        self._last_read_specs_count = 0
                        self._shrink_pending_count = None
                        self.logger.debug(
                            "event_bus",
                            "STATE.md 读出空段：spec/changes 无在册 SPEC，"
                            "按合法空态处理（复位快照与锚，守卫口径不变）",
                        )
                    else:
                        self.logger.warning(
                            "event_bus",
                            "STATE.md 读出空段（可能被外部截断/清空）：跳过快照重写，"
                            "保留既有 _known_specs 待下一轮确认",
                        )
                return
            # 609c98e20eff 双保险的本调用点后果：稳态快照缺失时
            # _snapshot_baseline 走此处重建，若坏条目直接 .get 抛
            # AttributeError 会被 _periodic_scan_loop 记 error 并跳过整轮
            # full_scan（恢复链、悬空清扫、code-fix checkpoint 一并损失），
            # 违反「单条坏条目只损失自身事件」的双保险意图。快照构造规则
            # （status 归一、非 dict 沿用旧值）单点见 _build_known_snapshot。
            self._known_specs = self._build_known_snapshot(specs, self._known_specs)

    def _empty_changes_registry(self) -> bool:
        """空读二义复核：spec/changes 目录是否确无在册 SPEC（合法空态判据）。

        合法空态（code-review item 755406bad371）：全新空项目（spec/changes
        骨架未播种或为空）与全部 SPEC 已归档（条目已迁出至 spec/archive）下
        STATE.md 本就是空段，空读守卫的截断/清空告警对二者属误报。项目根
        解析与 state_machine 同口径（``state_path.parent.parent``，STATE.md
        位于 ``<project_root>/.fenix/STATE.md``）。fail-soft：目录不存在按
        无在册 SPEC 处理（合法空态）；遍历异常（权限等 OSError）返回 False
        维持既有截断/清空告警行为，复核自身故障不吞真事故告警。调用方在
        ``_state_lock`` 临界区内调用：纯盘读、不持其他锁，与 read_all 同
        口径无死锁风险。
        """
        try:
            changes_dir = self.state_path.parent.parent / "spec" / "changes"
            if not changes_dir.is_dir():
                return True
            return not any(p.is_dir() for p in changes_dir.iterdir())
        except OSError:
            return False

    def _dispatch_changes(self, current_specs: dict):
        """Compare current state against known state and dispatch events.

        「读盘 → 读快照 → diff → 重写快照」整段持 ``_state_lock``（RLock 允许
        重入：收尾阶段的 ``pm_engine`` 回调若再读 ``_known_specs`` 不会自锁）。
        PM Engine 处理、hook 分发与依赖唤醒放在锁外执行——它们可能耗时且会
        回调状态机，不应阻塞 watch/scan 的另一条线程超过必要时间。hook 分发
        同属此类回调（code-review item 592f948a8b25）：HookEngine.dispatch 的
        all-done 评估会同步读盘解析 STATE.md，留在临界区内会拉长锁持有时长。

        入参 ``current_specs`` 仅为既有签名兼容（调用方预读的快照）；diff 一律
        以临界区内**重读**的盘上最新状态为准（code-review item 8780d9734a12）：
        锁外预读与持锁 diff 之间，另一线程（watch 与 scan 互为对方的「另一
        线程」）可能已完成整轮派发并把 ``_known_specs`` 推进到更新状态，此时
        对陈旧读数 diff 会得到「快照新 → 读数旧」的逆向迁移——向 PM Engine
        派发逆序事件（如 implemented→ready 触发 spec_ready 重派）、按逆向
        状态对触发一次 hook 回调、快照被回写为旧态，下一轮再补一发正向
        事件，形成一对冗余事件。持锁重读与 ``_update_known_state`` 的
        0d392c7aaec3 同口径（read_all 为纯盘读解析、不持其他锁，锁内调用
        无死锁风险）；重读失败按异常上抛（watch 侧不提交 checksum、下一
        tick 重试；full_scan 侧走既有 dispatch 兜底），不回退到陈旧读数；
        重读为空走 ``_diff_specs`` 的空读降级。重读结果同时供锁外依赖唤醒的
        ``_find_dependents`` 复用，与事件同源。
        """
        with self._state_lock:
            # 持锁重读盘上最新状态再 diff（见 docstring，code-review item
            # 8780d9734a12），避免调用方锁外预读的陈旧快照产生逆向迁移事件。
            current_specs = self.state_machine.read_all()
            # tasks.md 唤醒名单随每轮 diff 刷新（evo-promotion-lint-wakeup
            # 2.1）：与 _known_specs 同一读数、同一临界区，整体替换名单；
            # 空读降级轮不按读数刷新（_refresh_tasks_wake_list 自守卫：
            # 疑似截断保留名单待下一轮确认、合法空态收敛清空，口径同
            # _diff_specs 空读守卫）。先于 _diff_specs 调用（code-review
            # item f9f8ee35506c）：名单的残缺读守卫与快照侧共用判据单点
            # _shrink_guard_triggered（消费「上一轮读数」锚
            # _last_read_specs_count 与确认锚 _shrink_pending_count，二者
            # 均由守卫轮尾的 _build_known_snapshot 写），若后于 diff 调用
            # 则锚已被本轮刷新/改写、骤减判据恒为假——先消费后刷新，名单
            # 与快照两侧对同一轮残缺读数守卫口径一致。
            self._refresh_tasks_wake_list(current_specs)
            events, accepted_names, hook_events, testing_transitions = (
                self._diff_specs(current_specs)
            )

        # Hook 分发（锁外，code-review item 592f948a8b25）：锁内只采集事件，
        # 此处按采集顺序逐条派发。保持原相对顺序——diff 循环内 hook 原本即
        # 先于全部 PM Engine 事件执行。
        for hook_spec, hook_old, hook_new, hook_entry in hook_events:
            self._dispatch_hook(hook_spec, hook_old, hook_new, hook_entry)

        # [fenix-ignore:c1490e8e6250] watch/全扫两线程锁外派发的跨线程乱序已被消费侧
        # 既有迁移守卫吸收，过期事件无实害出口：队列层单一落点 _queue_entry_ready
        # （dispatch/queue.py:579-597）按 STATE 当前 status 过滤车道（implementer/
        # fast-track 限 ready/implementing、verifier 限 implemented/testing），判 False
        # 即条目保留队列待重判、不派发不写 STATE；写入层 transition/transition_gate 受
        # VALID_TRANSITIONS（state_machine.py:181-200，:2373-2378 原子校验）拒绝逆序
        # 迁移；hook 侧（hook_engine.py:580-604）每 hook 一线程异步执行 + 按 hook_id
        # 在飞去重，本就不承诺全序。且 _recover_one（:278 起）每轮 full_scan 本就按盘上
        # 当前 status 例行重放同类事件，消费侧守卫正是为吸收多通道重复/过期事件而设。
        # Dispatch events to PM Engine
        for event_kind, spec_name, spec_entry in events:
            self.logger.info(
                "event_bus",
                f"Event: {event_kind} for '{spec_name}'",
            )
            try:
                self.pm_engine.handle_event(event_kind, spec_name, spec_entry)
            except Exception as e:
                self.logger.error(
                    "event_bus",
                    f"PM Engine failed to handle {event_kind}: {e}",
                )

        # 外部 →testing 跃迁即时派发（add-adjudication-auto-exec 4.1，
        # specs/testing-dispatch-liveness）：testing 不产生 PM 事件
        # （_status_to_event 返回空），dashboard/admin 直写解冻进 testing 后
        # verifier 派发原本只能等 30 分钟 full_scan 的 _recover_testing 兜底。
        # watch 通道 diff 出「既有 SPEC 跃迁进入 testing」即刻复用同一恢复
        # 出口（无驱动判定 + admin 在飞互斥 + 队列去重全在
        # _recover_testing/下游守卫内，不新增 PM 事件类型）；有驱动件
        # （在飞 run/已排队）在 spec_is_undriven 判定处自然跳过。派发失败
        # 单条捕获记 WARNING——无状态损坏，full_scan 兜底网照常补派。
        for testing_name, testing_entry in testing_transitions:
            try:
                self._recover_testing(testing_name, testing_entry)
            except Exception as e:
                self.logger.warning(
                    "event_bus",
                    f"→testing 即时派发失败（full_scan 兜底重试）"
                    f"'{testing_name}': {type(e).__name__}: {e}",
                )

        # 1.1/1.2/1.5：依赖定向唤醒——为每个转入接受态的 SPEC 反查 dependents
        # 并经 PMEngine 门面触发重评（D5：EventBus 只识别事实，派发决策留在
        # PMEngine；复用已读入的 current_specs 字典，不额外读盘的百量级遍历）。
        for accepted_name in accepted_names:
            try:
                dependents = EventBus._find_dependents(
                    current_specs, accepted_name, self.logger
                )
                if dependents:
                    self.pm_engine._wakeup_dependents(accepted_name, dependents)
                # 无 dependents → 零副作用、零日志（Task 1.4）
            except Exception as e:
                # 1.5 异常隔离：单条异常本轮内捕获降级为 WARNING，MUST NOT 中断
                # 其他事件派发（full-scan-resilience 同口径）。
                self.logger.warning(
                    "event_bus",
                    f"Dependency wakeup skipped for '{accepted_name}': " f"{type(e).__name__}: {e}",
                )

    def _diff_specs(self, current_specs: dict):
        """纯函数段：与已知快照 diff 出事件与依赖唤醒候选，并原子重写快照。

        MUST 在 ``_state_lock`` 内调用（调用方 ``_dispatch_changes`` 已持锁）。
        Returns: ``(events, accepted_names, hook_events, testing_transitions)``；
        ``hook_events`` 为待派发的 hook 事件 (spec, old, new, entry) 列表，
        ``testing_transitions`` 为跃迁进入 testing 的 (spec, entry) 列表，
        均由调用方在锁外派发（code-review item 592f948a8b25：锁外回调可能
        同步读盘，不留在临界区内）。
        """
        events = []
        # 依赖唤醒候选（dispatch-dependency-wakeup 1.1/1.2）：本轮转入依赖闸门
        # 接受态的 SPEC 名列表（old → new 变化者，且 new ∈ 接受态集合）。
        accepted_names = []
        # hook 事件采集（add-spec-hooks D1）：锁内只记录不派发，见 docstring。
        hook_events = []
        # →testing 跃迁采集（add-adjudication-auto-exec 4.1）：testing 不产
        # PM 事件，锁内只记录，调用方锁外经 _recover_testing 即时派发。
        # 只采集「既有 SPEC 的真实跃迁」——新出现（old=None）不算：基线
        # 重建/外部重写窗口内全量 SPEC 判新出现时，逐个即时派发会对全部
        # testing 态 SPEC 形成派发风暴（2026-09-07 hook 重放同型），新出现件
        # 沿用 full_scan 的 _recover_one 兜底节奏。
        testing_transitions = []

        # 空读视为异常读而非权威删除（code-review item 3838697ca747）：
        # current_specs 为空（STATE.md 被外部截断/清空、解析层对损坏内容宽松
        # 返回空 dict）时若照常走下方快照重写，``_known_specs`` 会被整体清空
        # ——删除不派发事件故当轮无感，但文件恢复后、下一次 full_scan 的
        # ``_snapshot_baseline`` 介入前（最坏一个 poll_interval），watcher 的
        # checksum 变更会把全部存量 SPEC 判为「新出现」并重放 hook 事件
        # （_snapshot_baseline docstring 记录的 2026-09-07 连环触发事故形态）。
        # 此处保留既有快照、跳过本轮 diff 与快照重写，待下一轮读数确认。
        if not current_specs:
            # 空态二义消解（code-review item 0faeabb6ae06）：与
            # _update_known_state 的 755406bad371 同款口径，复用
            # _empty_changes_registry() 区分合法空态（全新空项目/全部 SPEC
            # 已归档，debug 降级）与疑似截断/清空（维持 warning）——消歧助手
            # 已在场却只被两条空读路径之一消费，会让 STATE 恒为空的项目每轮
            # 全扫重复重刷文案与真实原因相反的误导告警。
            if self._empty_changes_registry():
                # 合法空态下同步复位快照与收缩锚（与 _refresh_tasks_wake_list
                # 三表清空同轮同口径）：滞留快照会让复建 SPEC 以陈旧 from 状态
                # 发 hook、以陈旧大锚触发回缩守卫拒绝落快照（事件每轮重放）。
                self._known_specs = {}
                self._last_read_specs_count = 0
                self._shrink_pending_count = None
                self.logger.debug(
                    "event_bus",
                    "STATE.md 读出空段：spec/changes 无在册 SPEC，"
                    "按合法空态处理（复位快照与锚，守卫口径不变）",
                )
            else:
                self.logger.warning(
                    "event_bus",
                    "STATE.md 读出空段（可能被外部截断/清空）：跳过本轮 diff，"
                    "保留既有快照待下一轮确认",
                )
            return [], [], [], []

        # Check for new or changed SPECs
        for name, entry in current_specs.items():
            if not isinstance(entry, dict):
                # 非 dict 条目跳过（code-review item d392b921a012，与
                # _find_dependents / full_scan recovery 段双保险同口径）：坏条目
                # 只损失自身事件，不再中止整轮 diff 并令 watch 通道每 2s 重复失败
                continue
            # status None 归一（code-review item a1210ff24c15）：显式 null 经
            # .get 默认值路径原样返回 None 时，快照也存 None → 下一轮
            # old_status 恒为 None、恒走「New SPEC appeared」分支，hook 事件
            # 每轮重放、快照永不收敛；归一为 "drafted" 与 _recover_one 侧
            # status 为 None 时不匹配任何分支的静默跳过口径对齐。
            new_status = entry.get("status") or "drafted"
            old_status = self._known_specs.get(name)

            if old_status is None:
                # New SPEC appeared — dispatch event based on its current status
                # （add-spec-hooks D1：新 spec 进入状态同样产生 hook 事件，from=None；
                # 锁内只采集，派发在调用方锁外，code-review item 592f948a8b25）
                hook_events.append((name, None, new_status, entry))
                event_kind = self._status_to_event(new_status)
                if event_kind:
                    events.append((event_kind, name, entry))
                # 1.1：新 SPEC 以接受态初次出现（登记时即 done/pushed/...，如
                # 合并入树/存量规格）同样视为「转入接受态」，触发 dependents 重评。
                if new_status in DEPENDENCY_ACCEPTED_STATUSES:
                    accepted_names.append(name)
            elif old_status != new_status:
                # Status changed
                # （hook 锁内只采集，派发在调用方锁外，code-review item 592f948a8b25）
                hook_events.append((name, old_status, new_status, entry))
                event_kind = self._status_to_event(new_status)
                if event_kind:
                    events.append((event_kind, name, entry))
                # 4.1：跃迁进入 testing → 即时派发候选（锁外 _recover_testing）
                if new_status == "testing":
                    testing_transitions.append((name, entry))
                # 1.1：转入依赖接受态 → 候选触发 dependents 重评
                if new_status in DEPENDENCY_ACCEPTED_STATUSES:
                    accepted_names.append(name)

        # Update known state：非 dict 条目沿用旧已知状态（无则不登记），与上方
        # 循环的跳过口径一致，避免快照重写处对坏条目二次引爆
        # （code-review item d392b921a012）；构造规则单点见 _build_known_snapshot。
        self._known_specs = self._build_known_snapshot(current_specs, self._known_specs)
        return events, accepted_names, hook_events, testing_transitions

    @staticmethod
    def _find_dependents(current_specs: dict, dep_name: str, logger=None) -> list:
        """反查 dependents（dispatch-dependency-wakeup 1.2）。

        遍历本轮已读入的 ``current_specs`` 字典，匹配 ``depends_on`` 字段含
        ``dep_name`` 的条目（复用内存字典，无额外 IO；百量级规模不建索引）。
        非 dict 条目直接跳过。

        ``depends_on`` 的规范形态是逗号分隔的 SPEC 名列表（见
        PMEngine._dependencies_satisfied 的解析口径）；此处沿用逐名解析做
        **精确匹配**，避免「B」被「B2」子串误配。

        形态归一（code-review item 248d00806e40）：``depends_on`` 为
        list/tuple 时按元素 str() 展开——``str()`` 直接作用于列表会得到
        ``"['a', 'b']"``，split(",") 产出脏名使精确匹配恒失败，依赖定向
        唤醒对该 spec 静默失效；归一同时留 WARNING 指明书写形态非法。
        dict 映射形态（手改 STATE.md 写成 ``depends_on: {a: 1}``）同款
        「告警+归一」防御（code-review 5e15fc65cd8b）：按 keys() 展开，
        与 list 形态口径一致，不再落入 str(deps).split(",") 的静默脏名路径。
        ``logger`` 可选注入（调用方传 ``self.logger``），缺省 None 时静默
        归一，保持 staticmethod 无副作用契约。
        """
        dependents = []
        for name, entry in current_specs.items():
            if name == dep_name or not isinstance(entry, dict):
                continue
            deps = entry.get("depends_on")
            # "null" 字面量已在 StateParser.parse 归一为 None
            # （code-review 56f1aefd2823），此处只需判空。
            if not deps:
                continue
            if isinstance(deps, (list, tuple)):
                # YAML 列表形态非法（code-review item 248d00806e40）：按元素
                # str() 归一，与逗号串形态同一逐名解析口径。
                if logger is not None:
                    logger.warning(
                        "event_bus",
                        f"SPEC '{name}' 的 depends_on 是 {type(deps).__name__} 列表形态，"
                        f"规范形态为逗号分隔 SPEC 名字符串：{deps!r}（已按元素归一处理）",
                    )
                dep_names = [d.strip() for d in map(str, deps) if d.strip()]
            elif isinstance(deps, dict):
                # YAML 映射 dict 形态（手改 STATE.md，code-review 5e15fc65cd8b）：
                # 与 list 形态同款「告警+归一」防御——原 else 分支的
                # str(deps).split(",") 会产出脏名片段使精确匹配恒失败、依赖
                # 定向唤醒对该 spec 静默失效且无任何留痕；按 keys() 归一。
                if logger is not None:
                    logger.warning(
                        "event_bus",
                        f"SPEC '{name}' 的 depends_on 是 dict 映射形态，"
                        f"规范形态为逗号分隔 SPEC 名字符串：{deps!r}"
                        f"（已按 keys() 归一处理）",
                    )
                dep_names = [d.strip() for d in map(str, deps.keys()) if d.strip()]
            else:
                dep_names = [d.strip() for d in str(deps).split(",") if d.strip()]
            if dep_name in dep_names:
                dependents.append(name)
        return dependents

    @staticmethod
    def _status_to_event(status: str) -> str:
        """Map a SPEC status to an internal event type."""
        mapping = {
            "drafted": "spec_drafted",
            "ready": "spec_ready",
            "implemented": "spec_implemented",
            "verified": "spec_verified",
            "bug-found": "spec_bug_found",
            "done": "spec_done",
            "reviewing": "spec_reviewing",
        }
        return mapping.get(status, "")

    def _dispatch_hook(self, spec_name: str, old_status, new_status: str, entry: dict) -> None:
        """状态 diff → hook 分发（add-spec-hooks D1）。

        与 PM Engine 事件并列的独立通道：hook 订阅任意状态（含 PM Engine
        不关心 implementing/testing/blocked/pushed 等中间态），因此每条
        old_status != new_status 都调用。未注入 hook_dispatcher 时零开销。
        hook 引擎抛异常不得影响状态机写入路径（单条捕获，只记日志）。
        """
        if self.hook_dispatcher is None:
            return
        try:
            self.hook_dispatcher(spec_name, old_status, new_status, entry)
        except Exception as e:
            self.logger.error(
                "event_bus",
                f"Hook dispatch failed for '{spec_name}' "
                f"{old_status} → {new_status}: {type(e).__name__}: {e}",
            )
