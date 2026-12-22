"""queue.py — Q 队列核心/worker（refactor-giant-classes D1/D3/D5）。

原为 Dispatcher 的 8 个方法（含 `__init__` 与 742 行 `_run_agent_worker`
枢纽，`core/pm_engine/dispatch/_legacy.py`），原样搬移为 mixin。
宿主实例化时按 MRO 命中本 mixin 的 `__init__`，实例属性初始化语义不变。

`_run_agent_worker` 扇出到 B/F/P/V 各组的协作全部经宿主实例
`self.<method>`（搬移后仍是同一类的方法，只是文件不同）。

D3 patch 缝隙：本组使用 `time` 模块（入队时刻/老化计时），经模块顶部
导入即可——测试 ``patch.object(_dispatch_mod.time, "time", _tick)``
修改的是 time 模块对象（即 `core.pm_engine.dispatch.time`）的 `time`
属性，全进程共享，patch 依旧生效。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict

from core.archive_commit import (
    ArchiveResidueScan,
    assess_archive_residue_selfheal,
    scan_archive_residue,
)
from core.state_machine import (
    FROZEN_FIELD,
    TASK_GATE_REJECTIONS_FIELD,
    start_after_blocks_promotion,
    start_after_pending,
)
# add-dispatch-precheck-true-fallback 2.3：harness binary 缺失终态同享
# 「确定性环境缺陷不自动重派」豁免面（与模型链不可用同款）。
from core.agent_runner.harness import HARNESS_CLI_UNAVAILABLE_MARKER
# evo-quota-reset-dispatch-freeze 2.1：配额冻结汇总告警落盘（AdminStore）与
# 时间序列化（写侧唯一序列化口径）。
from core.admin_store import AdminStore, ESCALATION
from core.timelib import from_epoch, now_utc, to_storage
# A4 确定性 spawn 缺件终态标记（fix-spawn-attribution-hardening D2）：
# 错误分类表挂 core/agent_runner 失败建模处，dispatch 消费同一标记路由持态分支。
from core.agent_runner.failure_model import (
    INFRA_DETERMINISTIC_ERROR_MARKER,
    latest_transcript_for_run,
    result_missing_attribution,
)
from core.agent_runner.provider_circuit import (
    MODEL_CHAIN_UNAVAILABLE_MARKER,
    PROVIDER_CIRCUIT_ERROR_MARKER,
)
# 零变更成功哨熔断阈值自包门面导入（code-review item 2e698b1a6352）：full 车道
# 零变更哨的冻结/重派判定与 fast_track 车道同款哨共用此常量（原 full 侧以
# 字面量 3 硬编码、与 fast_track.ZERO_CHANGE_BREAKER_ATTEMPTS 手工双维护）；
# __init__ 内常量定义先于子模块接入行，导入无环（backoff.py 先例）。
from core.pm_engine.dispatch import (  # noqa: E402
    ZERO_CHANGE_BREAKER_ATTEMPTS,
)
from core.pm_engine.dispatch.repair_lane import _max_retries, _merge_breaker_threshold

# ── WIP 延迟合回预算（evo-add-wip-defer-merge-retry-consumer 2.1/2.3）────────
# 等待窗口（分钟，自首阻时刻起算）与自动 merge-only 重试轮数上限，对齐
# code-fix defer D6 范式（90 分钟/6 次）。模块常量、**不新增配置键**（规避
# dashboard UI 联动义务，MAX_REPAIR_ROUNDS_PER_FAILURE 先例）。超任一上限即
# 停止自动重试、降级人工处置告警；orphaned_state 探测的豁免判据
# （admin_monitor 2.3）从本模块导入同一常量，保证「豁免失效」与「停止重试」
# 单一口径。
WIP_DEFER_WINDOW_MINUTES = 90.0
WIP_DEFER_MAX_ROUNDS = 6

# ── 秒挂闸门覆盖车道（evo-add-instant-fail-cooldown-full-lane-gate 1.1）──────
# 秒挂冷却（连续秒挂达阈值 → spec 维度冷却）在队列派发面的过闸车道全集：
# implementer/fast-track 既有过闸 + planner-plan/verifier 新纳管。以代码内
# 常量集合表达，与 run_id 前缀表解耦；repair 不在本集合（repair run 由
# repair_lane._dispatch_repair_lane 自起线程执行、不经队列，其冷却在
# repair_lane 内直查 _instant_fail_cooled，见下方闸门注释）。
INSTANT_FAIL_GATED_ATYPES = frozenset(
    {"implementer", "fast-track", "planner-plan", "verifier"}
)

# ── run 终态失败四段分类（code-review item c1856fddf96c 单一落点）────────────
# full 车道（`_run_agent_worker` implementer 失败处置链）与 fast-track 车道
# （fast_track.py `_handle_fast_track_failure`）的「终态错误分类→处置动作」
# 四段判定此前两处手工双维护（0caca76e37b1「MUST 同步」注释 + AST 结构契约
# 测试约束），fast-track 侧历史上曾多次缺失、事后补齐。现把分类判定提取为
# 本模块级纯函数：判据字符串与先后顺序逐段保持等价（行为等价重构），两车道
# 消费同一实现，仅保留各自车道特有的处置动作（重派入队、计数封顶、STATE
# 写点等）。终态类别常量供两车道分支消费同一对象；新增终态分支只需改下方
# 分类器与两侧处置段。
RUN_TERMINAL_PROVIDER_CIRCUIT = "provider_circuit"
RUN_TERMINAL_PROVIDER_TRANSIENT = "provider_transient"
RUN_TERMINAL_MODEL_CHAIN = "model_chain"
RUN_TERMINAL_INFRA_DETERMINISTIC = "infra_deterministic"
RUN_TERMINAL_GENERIC_RETRY = "generic_retry"

# ── provider 配额冻结闸门与汇总告警（evo-quota-reset-dispatch-freeze 2.1）──
# 候选链无可用候选（全链冻结/冷却）且含配额冻结（重置时刻已知）候选时，
# 派发廉价失败（条目回滚入队等待重置时刻，不计失败重试与预算计数），并经
# infra breaker 通道维护单条汇总告警——复用 breaker 的 link 维度（link 为
# 运行时字符串键，core/pm_engine/infra_breaker.py 零改动）；link 命名常量
# 落本模块（本文件在 SPEC deliverables 清单内，不新增文件）。链上存在可用
# 候选时 MUST 维持既有链前进语义，MUST NOT 因单一候选冻结拦截整个派发。
QUOTA_FREEZE_ALERT_SIGNAL_TYPE = "provider_quota_freeze"
QUOTA_FREEZE_BREAKER_LINK_PREFIX = "quota-freeze:"


def _classify_run_terminal_failure(error_attribution) -> str:
    """run 终态失败五段分类单一落点（code-review item c1856fddf96c 单源）。

    纯函数无副作用：输入错误归因字符串（full 车道传 ``final_error``；
    fast-track 车道传 ``run_reason or final_error``——归因选择是其车道特有
    判据，code-review item a67c798e5e9c），按源序逐段匹配返回终态类别
    常量：确定性 spawn 缺件（[infra-deterministic]，A4 一跳终态）→
    provider 熔断 → [provider-transient] → 模型链不可用 → 通用重试。
    空/None 归因按通用重试处理，与原「error_attribution and
    ``<标记>`` in error_attribution」守卫等价（None/空串永不命中任何
    指纹段）。
    """
    if not error_attribution:
        return RUN_TERMINAL_GENERIC_RETRY
    if INFRA_DETERMINISTIC_ERROR_MARKER in error_attribution:
        return RUN_TERMINAL_INFRA_DETERMINISTIC
    if PROVIDER_CIRCUIT_ERROR_MARKER in error_attribution:
        return RUN_TERMINAL_PROVIDER_CIRCUIT
    if "[provider-transient]" in error_attribution:
        return RUN_TERMINAL_PROVIDER_TRANSIENT
    if (
        MODEL_CHAIN_UNAVAILABLE_MARKER in error_attribution
        or HARNESS_CLI_UNAVAILABLE_MARKER in error_attribution
    ):
        return RUN_TERMINAL_MODEL_CHAIN
    return RUN_TERMINAL_GENERIC_RETRY


def freeze_counter_note(retries: int, max_r: int) -> str:
    """冻结转人工 error 文案的计数片段单一落点（unfreeze-retry-counter-reset 2.1）。

    形如 ``3/3 轮``；已试次数取真实计数器值 ``retries``，MUST NOT 硬编码为
    上限（used 与 max 同槽位硬编码）——恒显上限值会在计数漂移越限时误导
    人工裁决（2026-11-08~10 cloud-phone 越限 4/3、5/3 形态实证）。越限形态
    （retries > max_r，解冻未清零残留等历史成因）如实显示并在保留上限值
    展示的前提下注明「已越限」，与同事件 ERROR 日志的
    ``retries={retries}/{max_r}`` 口径一致。full 与 fast-track 两车道五处
    冻结文案共用本函数。
    """
    base = f"{retries}/{max_r} 轮"
    return f"{base}，已越限" if retries > max_r else base


def _clip_failure_text(text, limit: int = 600) -> str:
    """失败归因文本有界截断单一落点（code-review item 0ffcb8c1c584）。

    对齐既有截断先例口径（本文件 _record_wip_defer_retry_failure 的
    ``[:160]``、repair_lane._fallback_after_repair 的 ``[:300]``/``[:600]``）：
    final_error 在 partial 归因形态下由 unfinished 任务清单与缺口 id 构成，
    任务面大时可很长，内插 STATE error 字段与告警 evidence 前统一截断，
    防单条写入显著超长（逐轮覆写不无限增长，但单条膨胀可读性差）。None/空
    归因返回空串——非空兜底语义由写点负责（如 ready 重派写点的
    「未知失败」回退）。
    """
    return str(text or "")[:limit]


def agent_worker_thread_name(spec_name: str, agent_type: str) -> str:
    """agent worker 线程命名的**单点**（evo-inprocess-verify-activity-signal 1.1）。

    形如 ``fenix-{agent_type}-{spec_name}``（本文件 _process_queue 的 Thread
    构造处）。抽函数而非两处硬编码字面量：admin_monitor 的 in-process 验证
    活性探测（``inprocess_verify_active`` 线程臂）按 ``threading.enumerate()``
    匹配同名活线程，判定读侧与命名写侧必须同一来源，防止命名漂移使探测
    静默失效。
    """
    return f"fenix-{agent_type}-{spec_name}"


def _prewrite_verifier_dispatch_stamp(pm, spec_name: str) -> None:
    """verifier 派发侧归属戳预写（fix-verify-verdict-run-attribution 1.1/D1）。

    verifier 出队派发单点（transition 成功后、worker 线程启动前）把 per-spec
    primary 裁决文件 ``.fenix/verify-progress/<spec>/.fenix-run-result.json``
    原子覆写为三键归属戳 ``{"role": "verifier", "spec": <spec>,
    "status": "dispatched"}``：既有跨 run 残留（如上一轮 in-chain planner 的
    plan-ready）在派发时刻即被覆盖，消费侧据此可判「文件仍为预写戳原样 =
    本轮未产出裁决」。不含 run_id：run/attempt id（``<run>-a<n>[-r<m>]``）在
    runner attempt 环内才生成且逐 attempt 变化，派发点不可得。

    原子写（tmp + ``os.replace``）；任何 OSError 仅 WARNING 留痕、**不阻断
    派发**——预写失败窗口内残留可能在消费时出现，消费侧按陈旧/异归属残留
    归档 + fail-closed 兜底，不因预写失败停止验证。
    """
    from core.verify_engine.path_safety import safe_component

    stamp = {"role": "verifier", "spec": spec_name, "status": "dispatched"}
    target = (
        Path(pm.project_root) / ".fenix" / "verify-progress"
        / safe_component(spec_name) / ".fenix-run-result.json"
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(
            f".{target.name}.dispatch-stamp-{os.getpid()}-{threading.get_ident()}.tmp"
        )
        try:
            tmp.write_text(
                json.dumps(stamp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            os.replace(tmp, target)
        finally:
            # 失败路径清理残留 tmp（code-review item 920be9bcc760，对齐
            # _write_ocr_findings_directive 的清理范式）：replace 成功后 tmp
            # 已不存在（exists 判空跳过，成功路径零开销）；写/replace 抛
            # OSError 时 unlink 残留，二次 OSError 忽略不放大——预写失败
            # 仍只 WARNING 留痕、不阻断派发。
            if tmp.exists():
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    except OSError as e:
        # 预写失败不阻断派发（spec 需求「预写失败不阻断」）：WARNING 留痕，
        # 派发流程照常继续。
        pm.logger.warning(
            "pm_engine",
            f"verifier 归属戳预写失败（不阻断派发）'{spec_name}': "
            f"path={target}, err={e}",
        )


def _normalized_int_value(cfg, key: str, default: int, logger=None) -> int:
    """整型配置值归一（值级单一落点，code-review item f863e2bbcc3d）。

    口径（config._normalize_transient_seconds 归一先例）：None 判空回缺省
    （合法配置 0 不被 ``or`` 吞成缺省）→ bool 显式拒绝（裸 ``int()`` 把
    ``true`` 折成 1、``false`` 折成 0，并发/上限被静默改写且无留痕）→
    整值浮点按整数接受、非整值浮点拒绝（裸 ``int()`` 截断静默采信）→
    其余非法值 WARNING 留痕回缺省。下限/非正语义由调用方按各配置键
    既有行为处置（本读取器不做收敛），归一规则调整只改此处。

    供两种读取形态共用：``_normalized_int_config``（pm 级整键读取）与
    ``_process_queue`` 的 ``agents.max_concurrent`` 直读点——后者保留
    ``_get_config("agents.max_concurrent", 5)`` 源码形态（吞吐治理测试
    test_default_is_5_without_explicit_config 以该字面量钉死代码缺省 5），
    取回的原始值交本函数归一。logger 缺省 None（调用方 getattr 守卫传入，
    兼容仅注入 _get_config 的测试替身）。
    """
    if cfg is None:
        return default
    illegal = False
    if isinstance(cfg, bool):
        illegal = True
    elif isinstance(cfg, int):
        return cfg
    elif isinstance(cfg, float):
        if cfg.is_integer():
            return int(cfg)
        illegal = True
    else:
        try:
            return int(str(cfg).strip())
        except (TypeError, ValueError):
            illegal = True
    if illegal and logger is not None:
        logger.warning(
            "pm_engine",
            f"配置 {key} 非法（应为整数，布尔/小数/非数字均不合法）: "
            f"{cfg!r}，回退缺省 {default}",
        )
    return default


def _normalized_int_config(pm, key: str, default: int) -> int:
    """整型配置归一读取（pm 级读取 + 值级归一组合，code-review item f863e2bbcc3d）。

    与 repair_lane._merge_breaker_threshold / _max_retries 读取器同款归一
    口径：``pm._get_config`` 读取（TypeError/ValueError 兜底为 None）后交
    ``_normalized_int_value`` 值级归一，WARNING 经 ``pm.logger``（getattr
    守卫）留痕。归一口径细则见值级函数 docstring。
    """
    try:
        cfg = pm._get_config(key, default)
    except (TypeError, ValueError):
        cfg = None
    return _normalized_int_value(cfg, key, default, getattr(pm, "logger", None))


def _normalized_float_config(pm, key: str, default: float) -> float:
    """浮点配置归一读取（``_normalized_int_config`` 的 float 同构版）。

    口径仅一处差异：数值分支接受 int/float（时间窗/节拍类键允许整写秒数）；
    bool 仍显式拒绝（``float(True)`` 会把 ``true`` 折成 1.0 静默改写窗口），
    NaN/±inf 一并拒绝（code-review item 514374e976b8，与 rollback.py
    _dispatch_rollback_backoff_seconds 同口径：消费点普遍以 ``max(下限, ·)``
    收口，而 ``max(0.0, nan)`` 返回 0.0 会把顺延窗口静默归零、inf 则使窗口
    永不超限，均与熔断意图相反），巨大 int 转 float 的 OverflowError 同按
    非法值处置（code-review item c0363624663a，与 rollback.py
    _normalized_positive_float_value 的 f785f777dac2 兜底同口径），其余
    非法值 WARNING 留痕回缺省。
    """
    try:
        cfg = pm._get_config(key, default)
    except (TypeError, ValueError):
        cfg = None
    if cfg is None:
        return default
    illegal = False
    if isinstance(cfg, bool):
        illegal = True
    elif isinstance(cfg, (int, float)):
        try:
            v = float(cfg)
        except (TypeError, ValueError, OverflowError):
            # 巨大 int（合法 JSON/YAML 任意精度，如 10**400）送 float() 抛
            # OverflowError，同按非法值处置（code-review item c0363624663a，
            # 口径对齐 rollback.py _normalized_positive_float_value 的
            # f785f777dac2 兜底）：否则异常逃出本归一助手，击穿「非法值
            # WARNING 留痕回缺省」契约、其后的 NaN/inf 守卫对该形态不可达，
            # 经 _aging_bonus（_process_queue 持锁扫描）与 merge grace 分钟/
            # 秒读取链放大为派发轮次中断或失败分类回滚。
            illegal = True
        else:
            if v != v or v in (float("inf"), float("-inf")):
                # NaN/inf 拒绝（code-review item 514374e976b8，与 rollback.py:140
                # 的 _dispatch_rollback_backoff_seconds 判式统一口径）。
                illegal = True
            else:
                return v
    else:
        try:
            v = float(str(cfg).strip())
        except (TypeError, ValueError):
            illegal = True
        else:
            # 字符串形态（"nan"/"inf"）float() 可成功转换，转换值同判
            if v != v or v in (float("inf"), float("-inf")):
                illegal = True
            else:
                return v
    if illegal:
        logger = getattr(pm, "logger", None)
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（应为数值，布尔/NaN/inf/巨大整数/非数字均不合法）: "
                f"{cfg!r}，回退缺省 {default}",
            )
    return default


class QQQueueMixin:
    """Q 队列核心/worker（design D1 表 B Q 组）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

        # 队列与并发状态（design D3 规则 1：_queue_lock 与被保护的
        # _run_queue/_active_runs/_active_priorities 整体同迁，单锁语义不变）。
        # fix-spec-review-blocking-dispatch BUG-01：engine.is_review_in_flight
        # 的锁读段与 _process_queue 的外层 with self._queue_lock: 同线程嵌套，
        # threading.Lock 非可重入 → 永久阻塞。改为 RLock 使同线程可重入，
        # 不影响既有语义。
        self._queue_lock = threading.RLock()
        self._active_runs = 0
        # 评审在飞集合（fix-spec-review-blocking-dispatch D3）：spec 名集合，
        # 评审条目独立登记、不占 _active_runs/_active_priorities（评审是晋升
        # 前置门，占实现槽位会把「先审后跑」退化为「审等实现跑完」）。生命周期
        # 与设计 D4 重入安全性对齐：出队时置位、worker 调 dispatch_review 前
        # 释放（MUST NOT 晚于锚点 reviewer_run 落盘），锚点落盘后由 reviewer_run
        # 判据接力；finally 幂等兜底释放（异常路径也释放）。
        self._active_reviews: set = set()
        # 评审 worker 过渡在飞集合（code-review item e3d1d53906cb）：spec 名
        # 集合，覆盖「_active_reviews 已释放、四步链锚点 reviewer_run 尚未落盘」
        # 的过渡窗口——该窗口内 reviewer_in_flight 判「无在飞评审」，外部通道
        # （admin re_review / rejected 复评）为同一 spec 新入队的评审条目会被
        # 放行，产生同 spec 两个并发 dispatch_review。worker 释放 _active_reviews
        # 的同一锁段内置位、收尾 finally 幂等释放；判据消费点仅
        # _review_entry_ready。MUST NOT 并入 _active_reviews：dispatch_review
        # 入口防重派判据（is_review_in_flight）与 D4 重入安全性共用该集合，
        # 过渡登记并入会让重试接力的新 worker 被本 worker 的登记挡住。
        self._reviews_dispatching: set = set()
        # 并行出题在飞集合（add-verify-lane-throughput 2.1）：spec 名集合，
        # planner-plan 并行条目独立登记、不占 _active_runs/_active_priorities
        # （出题与实现并行，占实现槽位会抵消并行收益）。生命周期对齐评审条目：
        # 出队时置位、worker 收尾 finally 幂等释放（异常路径也释放）。
        # 在飞数即豁免上限计量（_PARALLEL_PLAN_INFLIGHT_CAP），与
        # agents.max_concurrent 解耦（调大实现并发不放大豁免上限）。
        self._active_parallel_plans: set = set()
        # verify 车道同 spec 单飞在飞集合（evo-add-verify-dispatch-single-flight
        # 1.1）：spec 名集合，键=spec_name。verifier 条目占实现槽位（_active_runs，
        # 出队分流 else 分支照常递增），本集合只做同 spec 防双路验证的守卫判据，
        # 不参与槽位计量。生命周期对齐 _active_reviews：入队去重（_enqueue/
        # _enqueue_front 扩展为「未派发队列∪在飞」双查）＋出队分流锁内置位
        # （与 pop 同 _queue_lock 锁段，MUST NOT 延后到线程启动的「派发成功」点
        # ——neutralize-pack 事故第一路入队到派发仅约 13ms，登记晚于出队则
        # 「已出队未登记」窗口内第二路入队双查落空）＋worker finally 幂等摘除
        # （异常路径也摘除）。
        self._active_verifies: set = set()
        # Pending (priority, spec_name, agent_type, enqueued_at) tuples。
        # enqueued_at 为入队时刻 time.time()，仅供内存态老化计时（design D3）：
        # 不持久化，daemon 重启重建队列即视为等待清零。
        self._run_queue = []
        self._active_priorities = set()  # 当前活动 priority 集合（宽松优先级下可含多个档）
        self._active_priority_counts: Dict[int, int] = {}  # priority → 活动 run 数
        # 派发锁冲突退避定时器（_schedule_backoff_retry 维护，死定时器惰性清理）。
        self._backoff_timers: list = []
        # 退避通道 spec 判重登记表（BBackoffMixin._schedule_backoff_retry 维护）：
        # {spec_name: threading.Timer}，与上表同批构造期建齐（code-review item
        # b5275c14411d，对齐 _merge_retry_timer_specs 的 19ce372be8d3 队列状态
        # 纪律），读写两侧直读，不再 getattr 惰性建表/防御。
        self._backoff_timer_specs: Dict[str, threading.Timer] = {}
        # 秒挂冷却恢复定时器（cli-retry-backoff 2.2）：{spec_name}，幂等排程防重复。
        # 冷却到期由定时器重入 _on_spec_ready，不依赖 30 分钟全量扫描兜底。
        self._instant_fail_timers: set = set()
        # 信号死法冷却恢复定时器（evo-sigterm-source-tracking-cooldown）：
        # {spec_name}，幂等排程防重复。与 _instant_fail_timers 独立——两条冷却
        # 通道各自排程恢复，互不覆盖冷却截止（取更晚者生效）。
        self._signal_kill_timers: set = set()
        # evo-add-instant-fail-cooldown-full-lane-gate 2.3：恢复定时器截止对账
        # 表与在飞 Timer 句柄表（秒挂/信号死法两通道各自独立）。判重放宽为
        # 「截止时刻变化即按新截止重排」：复诵翻倍/续写冷却后旧定时器按旧截止
        # 排程，须 cancel 后按新截止重排，否则翻倍窗无对应定时器、恢复只能靠
        # 周期扫描兜底。{spec_name: 排程时所依据的冷却截止单调秒}。
        self._instant_fail_timer_deadlines: Dict[str, float] = {}
        self._instant_fail_timer_handles: Dict[str, threading.Timer] = {}
        self._signal_kill_timer_deadlines: Dict[str, float] = {}
        self._signal_kill_timer_handles: Dict[str, threading.Timer] = {}
        # fix-provider-transient-backoff（D4）：transient 恢复排程定时器：{spec_name}。
        # 瞬断终态触发后按 `transient_redispatch_delay_seconds`（缺省 600s）延迟重入
        # _on_spec_ready，同 instant_fail_timers 同款幂等去重。
        self._transient_timers: set = set()
        # evo-verify-infra-retry-lane（D5）：infra-retry 廉价重派定时器判重集合：
        # {spec_name}。prepare 失败/可达性 fail-fast 短路轮经 infra-retry 车道
        # 决议 "redispatch" 后，按 `verify.infra_retry_redispatch_delay_seconds`
        # （缺省 5s、下限 2s）延迟经既有 verifier 派发入口重新入队（延迟盖过
        # worker finally 摘除 _active_verifies 单飞登记的窗口）。与
        # _transient_timers 独立——两条恢复通道各自排程，互不覆盖。
        self._infra_retry_timers: set = set()
        # evo-quota-reset-dispatch-freeze 2.1：配额冻结汇总告警在册表与命中
        # 计数。{provider_name: reset_wall（epoch 秒）}——闸门查询处到期翻转
        # 收口的 watch 表（冻结真源仍是 provider_circuit 进程内存态，本表只
        # 承载「哪些 provider 有活跃汇总告警待收口」）；{provider_name: int}
        # 为本冻结周期的派发拦截命中计数（随命中次数更新进告警，收口时清除）。
        # 跨线程：_process_queue 可被事件环/定时器/入队回调并发进入，读写经
        # _quota_freeze_lock 串行化（AdminStore check-then-act 序列的原子性
        # 也由该锁承接——本模块是 QUOTA_FREEZE_ALERT_SIGNAL_TYPE 条目的唯一
        # 写者，进程内互斥即足）。
        self._quota_freeze_watch: Dict[str, float] = {}
        self._quota_freeze_hit_counts: Dict[str, int] = {}
        self._quota_freeze_lock = threading.Lock()
        # 评审 content 失败重派短退避定时器判重集合（evo-fix-spec-review-
        # infra-attribution-bridge 3.1）：{spec_name}，幂等排程防重复定时器。
        # 由 SpecReviewManager._enqueue_review_retry 经 _schedule_recovery_timer
        # 排程（集合挂门面存续——SpecReviewManager 每次派发重建，实例级集合
        # 判不住跨派发重复）；到期回调重入队评审条目并重扫队列。
        self._review_content_backoff_timers: set = set()
        # merge-only 顺延重试定时器判重登记表（_schedule_merge_retry 维护）：
        # {spec_name: threading.Timer}，与退避通道的 ``_backoff_timer_specs``
        # 形态对齐、相互独立（merge-only 专用，不与退避判重共表）。构造期
        # 一次建齐（code-review item 19ce372be8d3，对齐 _backoff_timers 等
        # 队列状态纪律），读写两侧直读，不再 getattr 惰性建表/防御。
        self._merge_retry_timer_specs: Dict[str, threading.Timer] = {}
        # add-impl-ocr-parallel-lane（任务 4.1/4.2）：ocr 审查车道在飞登记
        # {spec_name: True} + 专锁。单飞去重判据（join 侧幂等触发与 merge-back
        # 时点启动共用）；车道线程完成回调经同锁摘除登记。
        self._ocr_lane_lock = threading.Lock()
        self._ocr_lane_inflight: Dict[str, bool] = {}
        # WIP 等待超限降级告警去重集合：{spec_name}，daemon 生命周期内每条目
        # 至多告警一次（_report_wip_defer_stuck_once 的幂等去重判据；daemon 主
        # 循环复查与重试失败 Timer 两条触发路径共用，故 __init__ 统一初始化，
        # 避免两线程各自惰性建集合）。
        self._wip_defer_degrade_notified: set = set()
        # spec 目录在飞编辑顺延超限降级告警去重集合：{spec_name}，daemon
        # 生命周期内每条目至多告警一次（code-review item 820ca0230859，
        # _defer_merge_back 超限分支的幂等去重判据；与 _wip_defer_degrade_notified
        # 同款范式——merge-only 重试 Timer 链与实现 run 失败链双路并发时，
        # 防超限后重复发 major 告警）。
        self._spec_dir_inflight_stuck_notified: set = set()
        # 归档残留自愈单次尝试记账（evo-mergeback-archive-residue-selfheal 1.1）：
        # {spec_name}，daemon 生命周期内每条目至多自动尝试一次（对齐
        # _spec_dir_inflight_stuck_notified 范式；重启后至多再试一次），避免
        # 与归档自身重试互相踩踏。
        self._archive_residue_selfheal_attempted: set = set()
        # 自愈重放在飞守卫：{spec_name}，重放体（_retry_merge_back_only）失败链
        # 会再入 _defer_merge_back 熔断分支，重入帧据此直接返回——告警与熔断
        # 收口由外层自愈帧统一处置（防嵌套告警/递归）。
        self._archive_selfheal_active: set = set()
        # 上两集合的专用互斥锁（code-review item b42b89e806e5）：_defer_merge_
        # back 可从实现 worker 失败链与 merge-only Timer/周期消费者线程并发
        # 进入，attempted 的「检查+占位」与 active 的重入判定/登记/归还须同
        # 锁原子完成，否则两条链可同时通过守卫、各自执行一遍 scan/补提交/
        # 重放（重复 git 操作 + 熔断告警噪声）。锁内仅集合读写，git 子进程
        # IO 一律留在锁外。
        self._archive_selfheal_lock = threading.Lock()
        # spec_dir_inflight 顺延周期消费者接手记账（本 SPEC 1.3）：{spec_name}，
        # 每条目接手重试至多一次，失败维持既有熔断告警与人工通道，不无限节拍
        # 重试。
        self._inflight_defer_recheck_attempted: set = set()
        # 评审在飞达上限顺延留痕去重集合（code-review item 5b303fdcd1fb）：
        # {spec_name}，daemon 生命周期内每条目至多 INFO 一次（对齐
        # _wip_defer_degrade_notified 范式）——批量晋升多条评审条目且在飞达
        # 上限时，_process_queue 每轮扫描都会对每个滞留条目各打一条 INFO，
        # 不去重会以条目数×扫描轮数刷屏；重复滞留降 DEBUG，首条 INFO 保留
        # 闸门可见性。
        self._review_inflight_cap_notified: set = set()
        # 瞬断/解封闸门 hold 期留痕去重集合（code-review item 1c2c1ae0c9b9，
        # 对齐 _review_inflight_cap_notified 范式）：{gate 态}，解封唤醒链以
        # 0.5s 间隔重入 _process_queue 直至硬过期、hold/observe 窗口可达分钟级
        # （冻结期则由 full_scan/定时器周期触发），不去重则逐拍同文案 INFO 刷屏
        # 稀释事件信号——按 gate 态去重，首拍 INFO、重复拍降 DEBUG；态切换以
        # 集合整体替换重置，新态保留首条可见性。
        self._transient_unseal_gate_notified: set = set()

    # ── 验证车道槽位豁免（add-verify-lane-throughput 2.1）──────────────────
    # 槽位豁免车道全集：spec-review（既有先例，fix-spec-review-blocking-dispatch）
    # + planner-plan（本 SPEC 新增的并行出题条目）。planner-judge 维持验证管线内
    # 同步派发（随 verifier 条目 worker 执行、不过派发队列），本期不建独立队列
    # 条目；若后续 judge 独立成队列条目，沿用同模式豁免与上限（design D4）。
    _SLOT_EXEMPT_LANE_TYPES = ("spec-review", "planner-plan")
    # 并行 planner-plan 独立在飞上限（design D4）：同时最多 1 个并行出题 run，
    # 防出题分片（低优先级任务 5.1）挤占网关。独立常量、不走 agents.max_concurrent
    # ——调大实现并发不放大豁免上限（spec Scenario: 实现并发上调不放大豁免）。
    _PARALLEL_PLAN_INFLIGHT_CAP = 1
    # 评审车道在飞上限（evo-fix-spec-review-infra-attribution-bridge 2.1）：
    # 批量晋升的评审条目并发无上限（_SLOT_EXEMPT_LANE_TYPES 豁免实现槽位），
    # 短窗口批量晋升即并发风暴（实证：8 个 spec 4.58 秒内同时派评审撞账户级
    # 429）。达上限时候选评审条目保留队列不 pop（条目不丢，下轮补位）。
    # 可配 review.max_inflight（缺省 3；非法/非正值回退缺省），独立常量、
    # 不走 agents.max_concurrent——同 _PARALLEL_PLAN_INFLIGHT_CAP 范式，
    # 调大实现并发不放大评审豁免上限。
    _REVIEW_INFLIGHT_CAP = 3
    _REVIEW_INFLIGHT_CAP_CONFIG_KEY = "review.max_inflight"
    # 并行出题条目可派发的 spec 状态集：ready（触发时刻）/ implementing /
    # implemented（impl 先完成、出题仍在排队的追平窗口）。drafted/blocked（含
    # 冻结——freeze_spec 置 blocked）等回退态一律不可派发（任务 1.2：回退即停）。
    _PARALLEL_PLAN_DISPATCHABLE_STATUS = ("ready", "implementing", "implemented")

    def _parallel_plan_cap_reached(self) -> bool:
        """并行 planner-plan 豁免上限判定（在飞 ≥1 即达上限）。"""
        return len(self._active_parallel_plans) >= self._PARALLEL_PLAN_INFLIGHT_CAP

    def _review_inflight_cap(self) -> int:
        """评审车道在飞上限（evo-fix-spec-review-infra-attribution-bridge 2.1）。

        配置键 ``review.max_inflight``，缺省 ``_REVIEW_INFLIGHT_CAP``（3）。
        配置容错（code-review item f863e2bbcc3d：与 agents.max_concurrent
        读取点同走 _normalized_int_config 共享归一——bool/非整值浮点显式
        拒绝并 WARNING 留痕，不再被裸 int() 静默折算）；非正值回退缺省，
        不中断候选扫描。
        """
        val = _normalized_int_config(
            self._pm, self._REVIEW_INFLIGHT_CAP_CONFIG_KEY, self._REVIEW_INFLIGHT_CAP
        )
        if val <= 0:
            return self._REVIEW_INFLIGHT_CAP
        return val

    def _review_inflight_count(self) -> int:
        """评审车道当前占用数（evo-fix-spec-review-infra-attribution-bridge 2.1）。

        计量集 = ``_active_reviews``（已出队、锚点未落盘）∪
        ``_reviews_dispatching``（worker 已释放前者、dispatch_review 未收工——
        真正的在飞评审 run 都在这段窗口内）。两集合按生命周期互斥（worker 在
        同一锁段内释放前者、置位后者），并集即「已占用评审车道」的完整计数；
        成员读不加锁（对齐 engine.is_review_in_flight 的裸读先例）。
        """
        return len(self._active_reviews) + len(self._reviews_dispatching)

    def _parallel_plan_entry_ready(self, spec: dict) -> bool:
        """并行出题条目候选可派发判定（对齐 _review_entry_ready 单一落点范式）。

        供 ``_process_queue`` 的 best_valid_prio 扫描与 dispatch_idx 扫描两处
        共用：状态合法（_PARALLEL_PLAN_DISPATCHABLE_STATUS）且豁免上限未满。
        状态非法（打回 drafted / 冻结 blocked / spec 已删除）→ False（条目
        滞留队列不再派发，半成品产物由消费侧校验兜底，任务 1.2）。

        签名不含 ``sname``（与 ``_review_entry_ready`` 的唯一差异）：本判定
        无需按 spec 查在飞评审——豁免上限是全局集合计数，spec 名仅调用方
        扫描上下文自持（code-review item fe5e723fcfb3：形参不落即删，不留
        未读参数）。
        """
        if (spec or {}).get("status") not in self._PARALLEL_PLAN_DISPATCHABLE_STATUS:
            return False
        return not self._parallel_plan_cap_reached()

    def _get_spec_priority(self, spec_name: str) -> int:
        """读取 SPEC 的 priority，缺省为 5。"""
        # 入队优先级读取守卫（code-review item 10e127178964，对齐同文件
        # a79f230f331a / de82b1cb7b15 读取守卫同款口径）：read_one 是 flock+
        # read_all 真实文件 IO（可抛 OSError），此前裸调——rollback/repair_lane/
        # adjudication/fast_track/queue 内部与 escalation 的入队点虽已逐点包裹
        # （2958ab6db4da / 3169b21378c1 等），但 engine._on_spec_ready 末段与
        # _on_spec_drafted 晋升直调段的入队无逐点包裹，瞬时 IO 异常沿
        # handle_event 的 handler 调用（仅 finally 无 except）外溢到 EventBus
        # 调用方。单点收口替代逐点包裹：本函数消费面只有队列排序
        # （_enqueue/_enqueue_front），失败回缺省 5 不丢条目不误车道——条目
        # 仍入队照常派发，仅排序档位临时降级，且有派发队列老化
        # （_aging_bonus 等待等效提级）兜底防饿死，比逐点窄捕的「不入队等
        # 周期扫描兜底」更即时。WARNING 留痕。
        try:
            spec = self._pm.state_machine.read_one(spec_name)
        except Exception as prio_e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"SPEC priority 读取失败 '{spec_name}'"
                f"（回缺省 P5 继续入队，交派发主链照常消费）: "
                f"{type(prio_e).__name__}: {prio_e}",
            )
            return 5
        raw = spec.get("priority") if spec else None
        # bool 是 int 子类（code-review item ad674a33a659，对齐模块级
        # _normalized_int_value 刻意拒绝 bool 的归一口径）：STATE priority 误写
        # 布尔 true 按 1 折算会以最高优先档提权派发，非法回缺省 5。
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return 5

    def _rollback_dispatch_slot(self, base_prio, entry_to_dispatch=None):
        """回滚一次已 pop 的派发占用（可选重新入队 + 释放槽位计数）。

        调用方 MUST 持有 ``_queue_lock``。统一各闸门（预算耗尽 / 内容缺失 /
        同源收敛 / 守卫三）触发的记账（code-review item 25e5ba1febfc：旧实现
        六处复制同一段逻辑、微差易漂移），并统一「仅当该档计数归零才移出
        ``_active_priorities``」的口径——修复 code-review item 5eab0a6c324d：
        旧预算/内容闸门无条件 ``discard(base_prio)``，在同档仍有活动 run
        （cnt > 0）时会移除一个仍活跃的档位，破坏
        「priority ∈ _active_priorities ⟺ _active_priority_counts[priority] > 0」
        不变量，使宽松优先级闸门 ``min(self._active_priorities)`` 取值错误。
        """
        if entry_to_dispatch is not None:
            # 去重：回滚闸门在锁外判定，窗口内其他线程可能已 _enqueue 同
            # (spec, agent) 条目（此刻队列已无被 pop 条目，其去重落空）——
            # 先摘除同键条目再插回同档队首，与 _enqueue/_enqueue_front 的
            # 「按 (spec, type) 去重，无双派」契约一致
            # （code-review item 862c77bb4acf）。
            self._run_queue = [
                e for e in self._run_queue
                if not (e[1] == entry_to_dispatch[1]
                        and e[2] == entry_to_dispatch[2])
            ]
            # code-review item 335bc27adb77：原 insert(0, ...) 是整条队列绝对
            # 队首，同档内存在更早入队条目时二次扫描按队头顺序会命中回滚
            # 条目、颠倒同档 FCFS——对齐 _enqueue_front 的档首插入语义，
            # 插回同优先级档首。
            self._insert_at_bucket_front(entry_to_dispatch)
        self._active_runs -= 1
        cnt = self._active_priority_counts.get(base_prio, 0) - 1
        if cnt <= 0:
            self._active_priority_counts.pop(base_prio, None)
            self._active_priorities.discard(base_prio)
        else:
            self._active_priority_counts[base_prio] = cnt

    def _requeue_exempt_entry(self, entry_to_dispatch):
        """豁免车道（spec-review/planner-plan）条目重入队（code-review item
        bcd672009e41）。调用方 MUST 持有 ``_queue_lock``。

        豁免车道从不递增 ``_active_runs``，线程启动失败等兜底 MUST NOT 走
        ``_rollback_dispatch_slot``（会把 _active_runs 反向减成负数）——但只
        摘在飞登记、已 pop 条目直接丢弃又与同段「保留条目」日志承诺相悖。
        此助手复用 _rollback_dispatch_slot 的重入队半段（同键去重 + 同档队
        首插入），不动槽位记账。
        """
        if entry_to_dispatch is None:
            return
        self._run_queue = [
            e for e in self._run_queue
            if not (e[1] == entry_to_dispatch[1]
                    and e[2] == entry_to_dispatch[2])
        ]
        self._insert_at_bucket_front(entry_to_dispatch)

    def _insert_at_bucket_front(self, entry):
        """把条目插入 _run_queue 同优先级档的最前面（调用方须持 _queue_lock）。

        _enqueue_front 与 _rollback_dispatch_slot 共享的档首定位单一落点
        （code-review item 335bc27adb77：回滚重入队此前是 insert(0, ...) 绝对
        队首，与队首重入队路径的档内顺序语义漂移，统一为同款档首插入）。

        方向词表（code-review item 4f4cac27e20b）：priority 数值越小 = 越高
        优（见 _aging_bonus docstring）。本插入**跳过队头连续的更高优条目**
        （e[0] < priority），落在首个同档或更低优（e[0] >= priority）条目
        **之前**——不是落在更高优条目之前。取舍：档首插入的插队语义**优先
        于同档 FCFS**——队列不按优先级有序（_enqueue 恒 append），若队列
        前部已存在更早入队的同档条目（如被在飞评审顺延的兄弟条目），本插入
        会插到其之前，不保回滚/重入队条目的原 FCFS 位次（条目不丢与宽松
        优先级闸门不受影响，仅残余同档顺序公平性差异）。
        """
        priority = entry[0]
        # 插入到同优先级档的最前面：跳过数值更小（按本文件词表即更高优）
        # 的条目，落在首个同档/更低优条目之前（code-review item 80516624eaa2：
        # 原 ==/＞ 两分支动作逐字相同，合并为一个 >= 判断，语义不变；
        # item 4f4cac27e20b：方向表述与插队取舍见 docstring）。
        insert_idx = 0
        for i, e in enumerate(self._run_queue):
            if e[0] >= priority:
                insert_idx = i
                break
            insert_idx = i + 1
        self._run_queue.insert(insert_idx, entry)

    def _enqueue(self, spec_name: str, agent_type: str):
        """Add a run request to the queue (thread-safe).

        条目结构：(priority, spec_name, agent_type, enqueued_at)。
        priority 从 STATE.md 读取（缺省 5）；enqueued_at = time.time() 供
        派发队列老化计时（design D3，内存态、不持久化）。
        """
        priority = self._pm._get_spec_priority(spec_name)
        entry = (priority, spec_name, agent_type, time.time())
        with self._queue_lock:
            # verify 单飞守卫（evo-add-verify-dispatch-single-flight 1.1）：同 spec
            # 已有在飞验证 run → 拒绝＋结构化留痕，不排队（design 决策 2：拒绝优于
            # 排队——「在飞即排队」需引入延迟派发语义，而在飞 run 收工自有终态
            # 收口，重复条目只会派出第二个并发验证；对齐
            # fix-admin-cross-type-duplicate-dispatch 先例）。
            if agent_type == "verifier" and spec_name in self._active_verifies:
                self._pm.logger.warning(
                    "pm_engine",
                    f"verify 单飞守卫：'{spec_name}' 已有在飞验证，拒绝重复入队"
                    f" ({agent_type})",
                    {"spec": spec_name, "agent_type": agent_type,
                     "guard": "verify_single_flight", "path": "enqueue"},
                )
                return
            # 去重：忽略 priority 差异，只看 (spec, agent)
            if not any(e[1] == spec_name and e[2] == agent_type for e in self._run_queue):
                self._run_queue.append(entry)
                self._pm.logger.debug(
                    "pm_engine", f"Queued: {spec_name} ({agent_type}, P{priority})"
                )

    def _remove_queued_entry(self, spec_name: str, agent_type: str) -> bool:
        """按 (spec, agent_type) 摘除队列条目（线程安全）。

        供车道停止路径消费（add-verify-lane-throughput 1.2：spec 状态回退时
        摘除在队并行出题条目）。返回是否实际摘除。
        """
        with self._queue_lock:
            before = len(self._run_queue)
            self._run_queue = [
                e for e in self._run_queue
                if not (e[1] == spec_name and e[2] == agent_type)
            ]
            return len(self._run_queue) < before

    def _enqueue_front(self, spec_name: str, agent_type: str):
        """Insert a run request at the front of its priority bucket (thread-safe).

        在优先级调度下，「队首」语义改为同档优先：verifier 与 implementer
        属于同一 SPEC、同一 priority，插入后落回同一档的档首（同档 FCFS
        在队列前部已有更早入队同档条目时不保——插队语义取舍见
        _insert_at_bucket_front docstring，code-review item 4f4cac27e20b）。
        """
        priority = self._pm._get_spec_priority(spec_name)
        entry = (priority, spec_name, agent_type, time.time())
        with self._queue_lock:
            # verify 单飞守卫（evo-add-verify-dispatch-single-flight 1.1）：同 spec
            # 已有在飞验证 → 拒绝＋结构化留痕（repair 链成功/异常尾段
            # _enqueue_front 与 admin 复位直通道均汇聚本入口，命中即不插队不排队）。
            if agent_type == "verifier" and spec_name in self._active_verifies:
                self._pm.logger.warning(
                    "pm_engine",
                    f"verify 单飞守卫：'{spec_name}' 已有在飞验证，拒绝队首重入队"
                    f" ({agent_type})",
                    {"spec": spec_name, "agent_type": agent_type,
                     "guard": "verify_single_flight", "path": "enqueue_front"},
                )
                return
            # Remove existing duplicate (ignoring priority)
            self._run_queue = [
                e for e in self._run_queue if not (e[1] == spec_name and e[2] == agent_type)
            ]
            # 插入到同优先级档的最前面（保持同一档内的顺序）：落在同档队首/
            # 更高档之前。档首定位与 _rollback_dispatch_slot 共享单一落点
            # （code-review item 335bc27adb77）。
            self._insert_at_bucket_front(entry)
            self._pm.logger.debug(
                "pm_engine", f"Queued at front of P{priority}: {spec_name} ({agent_type})"
            )

    def _aging_bonus(self, enqueued_at: float, now: float) -> int:
        """队列等待老化收益：条目等待越久，参与比较的优先级档越高。

        方向说明：本项目 priority 数值越小代表越重要、越早派发。放宽规则为
        「任务 X 可派发当且仅当 min(active_priorities) >= X」——因此等待条目的
        *比较档位* 必须随等待降低（effective = base - bonus）才能在 P4/P5 家族
        持续占用下给 P6 打开派发窗口（spec Scenario: P6 条目获得窗口）。设计
        文档中的字面 `base + …` 公式与自身 Scenario 相悖（只会让 P6 更晚派发），
        本实现以行为需求为准：effective = max(0, base - bonus)。

        config: pm.dispatch.aging.
            enabled (默认 false) —— 关闭时恒返回 0，行为与现状完全一致；
            initial_wait_minutes (默认 30) —— 等待不足此值不老化的零窗口；
            step_down_minutes (默认 15) —— 每满一档老化时间降一级比较；
            floor_levels (默认 4) —— 单条目等效降级总量上限（P6 最低可比至 P2，
              仍天然低于新到的 P1，高优家族先占）。
        """
        # 配置读取/归一统一口径（code-review item ee231cfc12f6）：与
        # _merge_retry_* 读取器同款走 _normalized_*_config 严格归一——原裸
        # 真值判定/float()/int() 直转会把带引号的 "false" 误开启老化、把
        # true 折成 1、非整值浮点静默截断采信。enabled 非布尔 fail-closed
        # 回缺省关闭；数值非法 WARNING 留痕回缺省。
        # enabled 读取独立包 try（code-review item be649b434782）：读取抛
        # TypeError/ValueError 时按缺省布尔继续判定会等效把 enabled 当 true
        # 处理，与「enabled 非布尔 fail-closed 回缺省关闭」方向相反。异常时
        # 与非法布尔同向直接 return 0（写法对齐 _normalized_int_config/
        # _normalized_float_config 的读取 try 形态）。
        try:
            enabled = self._pm._get_config("pm.dispatch.aging.enabled", False)
        except (TypeError, ValueError):
            return 0
        if not isinstance(enabled, bool) or not enabled:
            return 0
        # 数值键无外层 try/except 兜底（code-review item ff957ff057be）：
        # _normalized_float_config/_normalized_int_config 内部已对
        # TypeError/ValueError 全量归一（WARNING 留痕回缺省、不外抛），原
        # except 分支不可达且其缺省字面量与下方读取器调用点双份维护——缺省
        # 唯一定义收口到各读取器调用的 default 实参。
        # 注意：数值键不能用 `or 默认值` 取参 —— 0（initial_wait/
        # step_down）合法且常见，0 为假值会被误替换为默认值（归一读取器
        # None 判空回缺省同口径）。
        initial_wait = (
            max(0.0, _normalized_float_config(
                self._pm, "pm.dispatch.aging.initial_wait_minutes", 30
            )) * 60.0
        )
        step_down = (
            max(0.0, _normalized_float_config(
                self._pm, "pm.dispatch.aging.step_down_minutes", 15
            )) * 60.0
        )
        floor_levels = max(
            0,
            _normalized_int_config(
                self._pm, "pm.dispatch.aging.floor_levels", 4
            ),
        )
        elapsed = max(0.0, now - (enqueued_at or now))
        if step_down <= 0 or elapsed < initial_wait:
            return 0
        steps = int((elapsed - initial_wait) // step_down)
        return min(floor_levels, max(0, steps))

    def _effective_priority(self, base: int, enqueued_at: float, now: float) -> int:
        """条目参与优先级判定时的有效档位（activity 追踪仍用 base，活动任务不老化）。"""
        return max(0, base - self._pm._aging_bonus(enqueued_at, now))

    def _should_defer_for_reviewer(self, spec: dict, sname: str) -> bool:
        """派发前在飞评审校验（evo-spec-concurrency-flight-guard D2）**单一落点**。

        `_process_queue` 的候选筛选（best_valid_prio 扫描）与档位对齐（dispatch_idx
        扫描）两处需同口径顺延（覆盖 family 修复重派 `_enqueue`、adjudication
        裁决重派 `_enqueue_front`、本文件 `_enqueue`/`_enqueue_front` 等绕过
        `_on_spec_ready` 的直入队列路径）。提取为本方法避免
        两处 26 行重复守卫漂移：日志文案 / fail-open 策略 / stale 处理只在此改一处。

        - ``spec``：``state_machine.read_one(sname)`` 结果；``reviewer_run`` 为空
          **且**该 spec 不在 ``_active_reviews`` 中 → 无在飞评审（放行）。
          （fix-spec-review-blocking-dispatch 3.4：前置条件由「reviewer_run 非空」
          放宽为「reviewer_run 非空 或 _active_reviews 命中」——「锚点尚未落盘、
          但评审条目已在 _active_reviews」的窗口必须进入在飞判定，正是
          reviewer_in_flight 新增 ``"queued"`` 前置判据要覆盖的窗口。）
        - ``reviewer_in_flight`` 分层判定：进程表 → 流文件 → ``_active_reviews``
          前置判据（"queued"）→ 陈旧锚点 fail-open。
        - 判定异常 fail-open（D0 第 5 条，对齐 engine 落点容错）。
        - 返回 True = 应顺延（调用方 MUST ``continue``：条目保留队列、不 pop、
          不消耗 attempt，待 review 收尾后由既有重触发通道重判）。
        """
        reviewer_run = spec.get("reviewer_run")
        if reviewer_run or self._pm.is_review_in_flight(sname):
            try:
                in_flight, reason = self._pm.agent_runner.reviewer_in_flight(
                    sname, reviewer_run
                )
            except Exception as e:
                # 判定异常 fail-open（D0 第 5 条）
                self._pm.logger.warning(
                    "pm_engine",
                    f"在飞评审判定异常 '{sname}'（fail-open 放行）: {e}",
                )
                in_flight, reason = False, None
            if in_flight:
                self._pm.logger.info(
                    "pm_engine",
                    f"在飞评审 run，派发顺延: {sname} run={reviewer_run}",
                )
                return True
            if reason == "stale":
                self._pm.logger.warning(
                    "pm_engine",
                    f"陈旧评审锚点（run 已终态）按无在飞评审放行; "
                    f"待既有恢复路径清理: {sname} run={reviewer_run}",
                )
        return False

    def _review_entry_ready(self, spec: dict, sname: str) -> bool:
        """评审条目候选可派发判定（fix-spec-review-blocking-dispatch 1.2）。

        供 ``_process_queue`` 的 best_valid_prio 扫描与 dispatch_idx 扫描两处
        共用（对齐 ``_should_defer_for_reviewer`` 的单一落点范式，避免守卫
        漂移）：

        - 状态 MUST 为 ``reviewing``（晋升链已置位，派发处不再 transition）；
        - 无在飞评审才可派发：经 ``reviewer_in_flight`` 取**在飞结论**
          （``in_flight`` 为 False 才放行）。判据 MUST NOT 按「锚点非空即拒」
          ——本 SPEC 新增的「锚点写入在 dispatch_review 内、异常后不再清除」
          路径会让锚点残留的条目被永久静默跳过（design D4 重入安全性）。
          ``_active_reviews`` 前置判据（``"queued"``）同样经 reviewer_in_flight
          命中：空锚点 + 已出队未收口 → 判在飞 → 本条目不派发。
        - worker 过渡在飞判据（code-review item e3d1d53906cb）：``_active_reviews``
          已被 worker 释放（MUST NOT 晚于锚点落盘，design D4）、锚点尚未落盘的
          过渡窗口内，reviewer_in_flight 会判「无在飞评审」；``_reviews_dispatching``
          命中（同 spec 评审 worker 已出队未收工）→ 判在飞顺延，堵住同 spec
          第二条评审条目在窗口内被并发派发的窗口。重试接力条目不受影响：
          worker 收尾先摘登记、``_run_agent_worker`` finally 的 ``_process_queue``
          再重扫派发。
        - 判定异常 fail-open 放行（保守不阻塞候选扫描，与其它候选闸门一致）。
        """
        if spec.get("status") != "reviewing":
            return False
        # 评审在飞上限（evo-fix-spec-review-infra-attribution-bridge 2.1）：达
        # 上限时候选条目保留队列不 pop（条目不丢，下轮 worker finally 重扫补位
        # ——同 _process_queue 候选扫描「在飞即跳过候选、条目保留」先例）。
        # 置最前（status 校验后）：
        # 廉价集合计数短路，超载时不做后续 reviewer_in_flight 进程表/流文件探测。
        # INFO 留痕（生产日志全库 0 条 DEBUG，闸门静默不可见曾是事故复盘要点）。
        if self._review_inflight_count() >= self._review_inflight_cap():
            # 去重留痕（code-review item 5b303fdcd1fb，对齐
            # _wip_defer_degrade_notified 范式，集合见 __init__）：每条目至多
            # INFO 一次，重复滞留降 DEBUG——批量晋升多条评审条目滞留时防
            # 周期扫描逐条目×逐轮刷屏，闸门可见性由首条 INFO 保留。
            if sname in self._review_inflight_cap_notified:
                self._pm.logger.debug(
                    "pm_engine",
                    f"评审在飞达上限（{self._review_inflight_count()} ≥ "
                    f"{self._review_inflight_cap()}），派发顺延（条目保留队列）: {sname}",
                )
            else:
                self._review_inflight_cap_notified.add(sname)
                self._pm.logger.info(
                    "pm_engine",
                    f"评审在飞达上限（{self._review_inflight_count()} ≥ "
                    f"{self._review_inflight_cap()}），派发顺延（条目保留队列）: {sname}",
                )
            return False
        # 过渡在飞判据（code-review item e3d1d53906cb）：见 docstring。成员读
        # 不加锁（对齐 engine.is_review_in_flight 对 _active_reviews 的裸读先例）。
        if sname in self._reviews_dispatching:
            self._pm.logger.debug(
                "pm_engine",
                f"评审 worker 过渡在飞（已出队未收口），派发顺延: {sname}",
            )
            return False
        try:
            in_flight, _reason = self._pm.agent_runner.reviewer_in_flight(
                sname, spec.get("reviewer_run")
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"评审条目在飞判定异常 '{sname}'（fail-open 放行）: {e}",
            )
            return True
        return not in_flight

    def _start_after_blocks_entry(self, spec: dict, sname: str, atype: str) -> bool:
        """队列 start_after 门控（按 agent_type 分流）**单一落点**。

        `_process_queue` 的 best_valid_prio 扫描与 dispatch_idx 扫描两处须同口径
        顺延，提取为本方法避免两处重复守卫漂移（对齐 ``_review_entry_ready`` /
        ``_should_defer_for_reviewer`` 的单一落点范式）。

        **分流依据（2026-09-21 事故）**：队列在
        ``fix-spec-review-blocking-dispatch``（评审派发异步化）之后**同时承载
        ``spec-review`` 条目**，不再是纯实现派发口。旧实现两处均裸调无条件谓词
        ``start_after_pending(spec)``，对评审条目也开火——``start_after=manual``
        的 SPEC 其评审条目**入队后永久滞留**（无日志、无派发、无评审 run），
        dispatch 档（缺省）被静默抬高成 full 档行为，与
        ``add-start-after-scope-config`` 的「dispatch 档下 reviewing SPEC 照常
        派发评审」契约矛盾。

        - **实现车道**（implementer / fast-track / verifier / repair 等）：保持
          无条件 ``start_after_pending``——「到点才实现」是 start_after 的无条件
          本职语义，与 scope 取值无关（scope 只控制「是否提前晋升/评审」）。
        - **``spec-review`` 条目**：改经 scope 感知的 ``start_after_blocks_promotion``
          ——与 ``_on_spec_reviewing`` 入口守卫同谓词、同 config 口径（dispatch
          档放行、full 档拦截），杜绝入口放行 / 队列二次拦截的口径分裂。
        - 判定异常 fail-open 放行（不阻塞候选扫描，与其它候选闸门一致）。
        """
        # 判定异常 fail-open 覆盖两车道（code-review item 67471ee7b96e）：
        # 单一 try 包住实现车道与 spec-review 分支，保护对称——实现车道原裸调
        # ``start_after_pending``，未来该谓词引入可抛实现时异常会沿
        # _process_queue 扫描链逃逸且无日志。
        try:
            if atype != "spec-review":
                return start_after_pending(spec)
            return start_after_blocks_promotion(spec, getattr(self._pm, "config", None))
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"start_after 门控判定异常 '{sname}'（fail-open 放行）: {e}",
            )
            return False

    def _queue_entry_ready(self, spec: dict, sname: str, atype: str) -> bool:
        """队列条目状态守卫与闸门链候选判定**单一落点**。

        供 ``_process_queue`` 的 best_valid_prio 扫描与 dispatch_idx 扫描两处
        共用（对齐 ``_review_entry_ready`` / ``_parallel_plan_entry_ready`` /
        ``_start_after_blocks_entry`` 的单一落点范式；code-review item
        409a6ced70ce：两处约 80 行守卫链手工同步已发生日志漂移——秒挂冷却
        命中第一处记 debug、第二处静默跳过，提取后统一日志口径）。判定顺序
        与提取前两处扫描逐字一致，对合法条目的判定结果不变：

        - 车道分流状态合法性：并行出题（``_parallel_plan_entry_ready``）、
          评审（``_review_entry_ready``）、implementer/fast-track（ready/
          implementing）、verifier（implemented/testing）；
        - 派发退避（``_dispatch_backoffed``）；
        - start_after 门控（``_start_after_blocks_entry``，debug 留痕）；
        - 秒挂冷却（implementer/fast-track/planner-plan/verifier，INFO 留痕
          并排程到期恢复）/ 信号死法冷却（全部 agent 类型，同款）——两处扫描
          经本落点统一留痕（判定不变，仅日志口径统一）；
        - 在飞评审校验（``_should_defer_for_reviewer``，仅实现车道，置于
          退避/start_after/冷却之后避免无谓进程表判定）。

        返回 False = 本轮不可派发（条目保留队列待重判）；调用方 MUST
        ``continue``。
        """
        status = spec.get("status")
        if atype == "planner-plan":
            # 并行出题条目候选判定（2.1）：状态合法且豁免上限未满。
            if not self._parallel_plan_entry_ready(spec):
                return False
        elif atype == "spec-review":
            # 评审条目候选判定（1.2/1.3/1.4）：状态必须 reviewing 且无在飞评审。
            if not self._review_entry_ready(spec, sname):
                return False
        elif atype == "implementer" and status not in ("ready", "implementing"):
            # implementing 允许派发 = 原地打回的修复重派（热修 2026-08-29）：
            # 打回处置 _enqueue 时状态为 implementing，旧条件 status != "ready"
            # 导致修复条目被永久静默跳过、链路停摆。入队点均在 run 终止后
            # （打回处理器/零变更重试）且 _enqueue 按 (spec,type) 去重，无双派。
            return False
        if atype == "fast-track" and status not in ("ready", "implementing"):
            # fast-track：ready 正常派发；implementing 允许 = 失败打回后的修复重派
            # （入队点均在 run 终止后，与 implementer 同语义，无双派）。
            return False
        if atype == "verifier" and status not in ("implemented", "testing"):
            # testing 允许派发 = 重验车道出口（fix-robustness-edge-cases
            # 孤儿信号根因）：无驱动 testing 的三条恢复车道
            # （event_bus._recover_testing / admin_monitor 孤儿复位 /
            # env 阻塞复位直通道）都按重验语义入队 verifier，而 spec
            # 已在 testing——旧守卫 status != "implemented" 让条目永久
            # 滞留队列（无日志、无派发），testing 只能等 stuck 阈值兜底。
            # 派发处 transition(testing) 为幂等自迁移，语义不变。
            return False
        if self._pm._dispatch_backoffed(spec):
            return False
        # add-spec-scheduling-controls D2：start_after 未到期静默跳过
        # （不写 error 不翻状态，对齐退避门控的防自触发设计）；到期后由
        # 60s 定时唤起 / full_scan 兜底恢复调度。
        # 分流落点见 _start_after_blocks_entry：实现车道无条件，
        # spec-review 条目走 scope 感知谓词（dispatch 档放行）。
        if self._start_after_blocks_entry(spec, sname, atype):
            self._pm.logger.debug(
                "pm_engine",
                f"start_after 未到期，跳过 {atype} 派发 '{sname}'（定时拾取）",
            )
            return False
        # cli-retry-backoff 2.2：秒挂冷却期内跳过派发（不耗预算、不起进程），
        # 并排程到期自动恢复。evo-add-instant-fail-cooldown-full-lane-gate 1.1：
        # 门控面从 implementer/fast-track 白名单扩为按故障面覆盖——planner-plan
        # 与 verifier 派发同过闸（2026-10-14 dsh 补丁互踩事故：非门控车道在
        # 冷却窗内实新派 6 次、全部 3 attempt 秒死 0 token 空转，且把连续秒挂
        # 计数推高反向延长门控面车道停摆）。命中保留既有队列语义：返回 False、
        # 条目保留队列不 pop、attempt 预算不消耗，冷却到期由恢复定时器重判。
        # （code-review item 634bc08048e4：repair 不在集合内——repair run 由
        # repair_lane._dispatch_repair_lane 自起线程执行、不经队列（其冷却在
        # repair_lane 内直查 _instant_fail_cooled），全仓无 "repair" 入队路径
        # ——防误入队条目经闸门放行后被 worker 静默吞掉。）
        # evo-add-instant-fail-cooldown-full-lane-gate 1.2：跳过留痕从 DEBUG
        # 升 INFO（spec 名、被拦车道、剩余冷却秒数）——生产日志零 DEBUG，
        # 旧口径下门控是否生效只能靠行为反推；对齐同文件 transient 首道闸
        # 的 INFO 先例。
        if atype in INSTANT_FAIL_GATED_ATYPES and self._pm._instant_fail_cooled(sname):
            remaining = max(
                0,
                int(round(
                    self._pm._instant_fail_cooldown_until(sname) - time.monotonic()
                )),
            )
            self._pm.logger.info(
                "pm_engine",
                f"秒挂冷却中，跳过 {atype} 派发 '{sname}'"
                f"（剩余 {remaining}s，到期自动重判）",
            )
            self._schedule_instant_fail_recovery(sname, lock_held=True)
            return False
        # evo-sigterm-source-tracking-cooldown：信号死法冷却期内跳过
        # 该 spec 的**全部** agent 类型重派（含 admin/impl 处置 run
        # 路由；不耗预算、不起进程），并排程到期自动恢复。与秒挂冷却
        # 并存：两条通道各自独立，取更晚的冷却截止生效。
        if self._pm._signal_kill_cooled(sname):
            # code-review item 38e3e0158227：留痕升 INFO（spec 名 + 剩余冷却
            # 秒数），对齐上方秒挂冷却 1.2 口径——生产日志零 DEBUG，同函数内
            # 两道同构冷却闸门观测口径须一致，信号死法冷却导致的车道停摆
            # 在生产日志同样可见（到期自动重判语义不变）。
            remaining = max(
                0,
                int(round(
                    self._pm._signal_kill_cooldown_until(sname) - time.monotonic()
                )),
            )
            self._pm.logger.info(
                "pm_engine",
                f"信号死法冷却中，跳过 {atype} 派发 '{sname}'"
                f"（剩余 {remaining}s，到期自动重判）",
            )
            self._schedule_signal_kill_recovery(sname, lock_held=True)
            return False
        # 派发前在飞评审校验（evo-spec-concurrency-flight-guard D2）：
        # 存在在飞 spec-review run 时跳过候选（条目保留队列、不 pop、
        # 不消耗 attempt），待 review 收尾重判。本落点覆盖 family 修复重派
        # `_enqueue`、adjudication 裁决重派 `_enqueue_front`、本文件
        # `_enqueue`/`_enqueue_front` 等绕过 `_on_spec_ready` 的
        # 直入队列路径（与 engine 落点同口径）。陈旧锚点（run 已终态）判为
        # 无在飞评审放行并记 WARNING（D0）。位置：置于退避/start_after/
        # 冷却闸门之后、派发判定之前（D2 任务 2.4：避免在无谓路径上做
        # 进程表判定）。
        if atype in ("implementer", "fast-track") and self._should_defer_for_reviewer(
            spec, sname
        ):
            return False
        return True

    def _rollback_dispatch_failure(
        self, spec_name: str, agent_type: str, base_prio,
        entry_to_dispatch, warn_label: str,
    ) -> None:
        """派发失败分流回滚单一落点（code-review item 8f2dc1722b31，收敛
        ``_process_queue`` 出锁段异常兜底 / 派发日志·归属戳预写段 / worker
        线程启动段三处逐字重复块——微差仅日志文案，新增或调整豁免车道登记
        时极易漏改一处；与 25e5ba1febfc 收敛六处回滚、87b65fe8c1fd 收敛
        bump 兜底的单一落点方向一致）。

        锁内退还准入 + 按 agent_type 分流摘在飞登记/回滚槽位/豁免条目重入
        队，回滚与前置登记严格互逆（与原三处同一分流口径）。caller 负责
        ``suppressed.add`` 与 continue；warn_label 为完整 WARNING 文案（各
        调用点自含异常细节，保留原三处日志口径）。

        本助手对内自持窄捕、不向 caller 抛异常（code-review item
        e65b5db0cc89，对齐同文件 finally 窄捕范式 581b09e1159c）：回滚点
        或位于 caller 的 except 处理段（出锁段闸门兜底/派发日志段/线程启
        动段，处理段内再抛无外层捕获、直接穿出 _process_queue），或位于
        caller 外层 try 受保护段（配额冻结分支——其外层兜底会再次调用本
        助手，而助手不幂等，二次回滚把 _active_runs/档位计数重复递减成负
        数、slots_full 判定失真）。故锁内记账段异常 WARNING 留痕后照常返
        回（不重抛、不再补发「已回滚」文案——记账抛点后回滚未完成，账面
        以抛点前状态为准），收尾告警异常静默；正常回滚语义不变。
        """
        try:
            with self._queue_lock:
                self._pm._transient_unseal_recredit()
                if agent_type in ("implementer", "fast-track", "verifier"):
                    if agent_type == "verifier":
                        # verify 单飞在飞摘除（evo-add-verify-dispatch-single-
                        # flight 1.1）：闸门异常/线程启动失败路径与前置登记
                        # 严格互逆（对齐 _active_reviews 分流回滚处置）。
                        self._active_verifies.discard(spec_name)
                    self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
                elif agent_type == "spec-review":
                    self._active_reviews.discard(spec_name)
                    # 豁免车道条目保留（重入队待下轮重派，与闸门段/线程启动段
                    # 及「保留条目」日志承诺一致；code-review item
                    # 52ad4dab7c31 / bcd672009e41）
                    self._requeue_exempt_entry(entry_to_dispatch)
                elif agent_type == "planner-plan":
                    self._active_parallel_plans.discard(spec_name)
                    self._requeue_exempt_entry(entry_to_dispatch)
                else:
                    # 未识别 agent_type 兜底（code-review item 61f42460cf05）：出队
                    # 分流 else 支对任意非豁免类型（含未识别类型）照常递增
                    # _active_runs/档位计数，本助手若无缺省分支则回滚与前置登记
                    # 不互逆——条目已 pop 即丢失、槽位永久泄漏（max_concurrent
                    # 逐次侵蚀至派发停摆）。按出队 else 支的递增口径走
                    # _rollback_dispatch_slot 回滚槽位并重入队条目。
                    self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
        except Exception as e:  # noqa: BLE001 — 记账失败不重抛（见 docstring）
            # caller 外层兜底（出锁段闸门 except）不再重入本助手触发二次回
            # 滚；无外层兜底的调用点（派发日志段/线程启动段 except 处理段）
            # 也不再被放大为穿出 _process_queue 的调度故障。
            self._pm.logger.warning(
                "pm_engine",
                f"派发失败回滚记账异常 '{spec_name}' ({agent_type}) — 已停止"
                f"回滚避免二次记账（条目/槽位以抛点前状态为准）: "
                f"{type(e).__name__}: {e}",
            )
            return
        try:
            self._pm.logger.warning("pm_engine", warn_label)
        except Exception:  # noqa: BLE001 — 收尾告警失败不重抛（见 docstring）
            pass

    def _enforce_impl_lane_gates(self, spec_name: str, agent_type: str,
                                 base_prio, entry_to_dispatch) -> bool:
        """实现车道（implementer / fast-track）派发前闸门单一落点（code-review
        item 1022e2dd6c28）。

        预算闸门 + 内容完整性闸门 + transition 到 implementing 返回值校验——
        两车道逐字同构（历史差异仅 agent_type 字面量与日志文案），收敛单一
        落点防一侧改守卫/回滚口径另一侧漏改（56f9ada1dd67、d2e6133109ff 等
        修复即需两处同步）。

        任一闸门命中/校验失败：锁内退还准入并回滚槽位记账，返回 False——
        caller MUST ``suppressed.add`` 抑制本调用内重选并 continue；返回
        True 放行派发。调用点位于出锁段受保护段内，助手内异常沿原路径由
        caller 的闸门异常兜底分流回滚，与提取前行为一致。
        """
        # add-fail-counter-budget D2：派发前预算闸门。
        # 已启动（_run_agent_worker 内已自增计数）的 run 不受此处影响，
        # 仍会跑完 merge；本闸门只在「即将开启新一轮」时校验，避免无限重派。
        # 闸门触发 → 不派发、状态置 blocked + 人工裁决告警，并回滚队列占用。
        # 1.7：spec-review 不经本闸门（评审不消耗实现预算）；1.10：回滚
        # 点只对实现车道可达，不会误减评审的 _active_reviews。
        if self._pm._check_impl_budget_exhausted(spec_name):
            with self._queue_lock:
                # 准入已在本拍 pop 前消费（code-review item
                # d2e6133109ff）：条目回滚即零 run 启动，MUST 退还
                # （探针名额/错峰节拍），否则空烧至观察窗空过/硬过期。
                self._pm._transient_unseal_recredit()
                self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
            # 命中即本调用抑制该条目重选（与内容完整性闸门同款防御，
            # code-review item 56f9ada1dd67）：常态下闸门经
            # freeze_for_human 置 blocked 后由状态守卫拦截不热旋，
            # 但冻结写盘失败路径不抛异常、闸门仍判耗尽——无抑制时
            # 同一调用内 pop→命中→回滚入队→再 pop 热旋。
            return False
        # add-spec-content-integrity-gate：派发前内容完整性闸门。
        # 空 spec 目录（无 proposal/design/tasks/specs）冻结派发，
        # 不烧预算；与预算闸门同层并列，复用回滚范式。
        if self._pm._check_spec_content_missing(spec_name):
            with self._queue_lock:
                # 准入已在本拍 pop 前消费（code-review item
                # d2e6133109ff）：条目回滚即零 run 启动，MUST 退还
                # （探针名额/错峰节拍），否则空烧至观察窗空过/硬过期。
                self._pm._transient_unseal_recredit()
                self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
            # 命中即本调用抑制该条目重选（守卫三同款，抑制自己 ≠
            # 阻塞他人）。「已交付未落盘」形态不冻结 spec（仍 ready），
            # 无抑制时同一调用内 pop→命中→回滚入队→再 pop 无限热旋，
            # 调用方线程挂死（code-review item ff79ebdb12d6）。
            return False
        # 修复重派时状态已是 implementing（同态转换非法），跳过 transition。
        # fix-observability-gaps 2.2：自动派发来源（run 尚未派发，
        # trigger_run_id 暂无，派发完成后由收口路径写 run context）
        # transition 返回值校验（code-review item 7493ec682a9b，
        # 对齐既有收口 f3a8a1249ede/a5e1c9319ad4 同型守卫）：读态
        # 与转移之间被并发冻结/推进时返回 False——失败即不再启动
        # run（否则只靠 frozen_terminated 监督兜底，白烧一轮 run
        # 加一轮异常收尾），条目回滚重新入队待下轮重派，状态守卫
        # 自然拦截（与出锁段异常兜底同款分流回滚）。
        cur_status = (self._pm.state_machine.read_one(spec_name) or {}).get("status")
        if cur_status != "implementing":
            if not self._pm.state_machine.transition(
                spec_name, "implementing",
                trigger_run_id=None, agent_type=agent_type, channel="auto",
            ):
                self._pm.logger.warning(
                    "pm_engine",
                    f"{agent_type} 派发 transition 到 implementing 失败"
                    f"（并发写者已推进/冻结），回滚槽位保留条目: "
                    f"{spec_name}",
                )
                with self._queue_lock:
                    self._pm._transient_unseal_recredit()
                    self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
                return False
        return True

    # ── provider 配额冻结闸门与汇总告警（evo-quota-reset-dispatch-freeze 2.1）──

    def _quota_frozen_candidates(self, spec_name: str, agent_type: str):
        """provider 配额冻结闸门判定：返回配额冻结候选画像清单或 None。

        候选链无可用候选（全链冻结/冷却）且冷却候选中存在配额冻结（重置时刻
        已知，provider_circuit 记账自限流报文重置时间戳）→ 返回配额冻结候选
        清单（廉价失败依据）；空链（无 provider 分配，默认网关路径）/ 链上
        存在可用候选（MUST 维持既有链前进，不因单一候选冻结拦截整个派发）/
        全链冷却但无配额冻结（普通 switch 冷却走既有 chain_exhausted 语义）
        → None 放行。判定链异常 fail-open 放行（对齐其它派发前闸门口径——
        闸门故障 MUST NOT 阻塞派发主链）。
        """
        runner = getattr(self._pm, "agent_runner", None)
        if runner is None:
            return None
        try:
            # 候选链取公开门面 provider_chain_assignment（code-review item
            # 6a442ce3f62c）：不穿透私有链，与下方 provider_chain_freeze_report
            # 同为 runner 门面单跳调用——私有实现重命名/调整签名时本闸门的
            # 唯一防线不再是 fail-open except。
            chain = runner.provider_chain_assignment(agent_type) or []
            if not chain:
                return None
            # 冻结画像单源在 provider_circuit.chain_freeze_report（与链选择
            # 跳过语义同一判据，经门面 provider_chain_freeze_report 委托）；
            # 画像消费同在临界区内——报告形态异常（非 int available / 非字典
            # 条目）按判定异常同判 fail-open，不得在 try 外击穿放行保证
            report = runner.provider_chain_freeze_report(chain)
            if int(report.get("available", 0) or 0) > 0:
                return None
            quota = [
                f for f in (report.get("switch_frozen") or [])
                if isinstance(f, dict) and f.get("reset_wall")
            ]
            return quota or None
        except Exception as e:  # noqa: BLE001 — 闸门判定 fail-open 放行
            self._pm.logger.warning(
                "pm_engine",
                f"provider 配额冻结闸门判定异常 '{spec_name}' ({agent_type})"
                f"（fail-open 放行）: {e}",
            )
            return None

    def _record_quota_freeze_hits(self, frozen: list, spec_name: str) -> None:
        """冻结期派发命中的告警记账（evo-quota-reset-dispatch-freeze 2.1）。

        对每个配额冻结候选：① infra breaker 通道 link 维度记账（link=
        quota-freeze:<provider>，运行时字符串键）；② 单条汇总告警 upsert
        （同一冻结周期只维护一条 ESCALATION，重复命中只更新计数与证据，
        MUST NOT 逐 run 新建）。
        """
        for item in frozen or []:
            name = str(item.get("name") or "")
            if not name:
                continue
            reset_wall = float(item.get("reset_wall") or 0.0)
            link = f"{QUOTA_FREEZE_BREAKER_LINK_PREFIX}{name}"
            breaker = getattr(self._pm, "infra_breaker", None)
            if breaker is not None:
                try:
                    breaker.record_failure(link)
                except Exception as e:  # noqa: BLE001 — 通道记账 fail-open
                    self._pm.logger.warning(
                        "pm_engine",
                        f"quota freeze breaker 记账失败 link={link}"
                        f"（告警主链不受影响）: {e}",
                    )
            with self._quota_freeze_lock:
                count = self._quota_freeze_hit_counts.get(name, 0) + 1
                self._quota_freeze_hit_counts[name] = count
                self._quota_freeze_watch[name] = reset_wall
                # upsert（update_records→append 的 AdminStore check-then-act）
                # 整体置于锁内（code-review item 17161edcada3，对齐 __init__
                # 声明的锁语义）：锁外调用时两并发 _process_queue 线程可同时
                # 通过 mutate 存在性检查各 append 一条 ESCALATION，产生重复
                # 汇总告警。
                self._upsert_quota_freeze_alert(
                    name, link, count, reset_wall, spec_name
                )

    def _upsert_quota_freeze_alert(self, name: str, link: str, count: int,
                                   reset_wall: float, spec_name: str) -> None:
        """配额冻结单条汇总告警 upsert（含重置时刻；重复命中只更新计数）。

        告警落盘整体 fail-open（对齐 engine._emit_infra_breaker_event：报告
        可丢，闸门主链不可断）。条目匹配键 = signal_type + evidence 内
        ``link=<link>;`` 锚——按带边界全等段匹配（``(?:^|;)link=<link>;
        (?=\s|$)``，code-review item 0304bcc2c27b：裸子串包含在两个 provider
        名呈 ``<短名>;<…>`` 前缀包含关系时会把长名条目误认作短名，跨条目
        误更新；字段分隔符 ``; `` 与名字内裸 ``;`` 以前/后边界区分，provider
        名来自用户可配置模型链键，须 re.escape 后锚定）。
        provider 级汇总，spec 恒 None 不绑定主体。
        """
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            reset_iso = from_epoch(reset_wall).isoformat()
            evidence = (
                f"link={link}; provider={name}; count={count}; "
                f"reset_at={reset_iso}; latest_spec={spec_name}"
            )
            description = (
                f"provider '{name}' 配额冻结：{count} 次派发被拦截"
                f"（候选链无可用候选），冻结至 {reset_iso}（报文重置时刻）；"
                f"到期后自动恢复派发并收口本告警"
            )

            # 带边界全等段锚（code-review item 0304bcc2c27b）：裸子串包含在
            # provider 名呈 <短名>;<…> 前缀包含关系时会把长名条目误认短名。
            # 字段分隔符是 ``; ``（分号+空格）、名字内部分号是裸 ``;``——前缘
            # (?:^|;) 锚 link 字段起点、后缘 (?=\s|$) 锚字段分隔符，re.escape
            # 防 provider 名注入正则元字符，短名锚不再命中长名 evidence 前缀
            link_anchor = re.compile(rf"(?:^|;)link={re.escape(link)};(?=\s|$)")

            def mutate(records: list) -> bool:
                for rec in reversed(records):
                    if rec.get("signal_type") != QUOTA_FREEZE_ALERT_SIGNAL_TYPE:
                        continue
                    if rec.get("handled"):
                        continue
                    if link_anchor.search(str(rec.get("evidence") or "")) is None:
                        continue
                    rec["count"] = count
                    rec["evidence"] = evidence
                    rec["description"] = description
                    return True
                return False

            if store.update_records(mutate):
                return
            entry = {
                "kind": ESCALATION,
                "signal_type": QUOTA_FREEZE_ALERT_SIGNAL_TYPE,
                "spec": None,
                "severity": "critical",
                "description": description,
                "evidence": evidence,
                "recommended_action": (
                    "重置时刻到期后闸门查询自动收口本告警并恢复派发，无需人工干预；"
                    "若重置后仍持续 429 请检查 provider 配额/余额"
                ),
            }
            written = store.append(entry)
            if written is None:
                self._pm.logger.warning(
                    "pm_engine",
                    f"quota freeze 汇总告警未落盘（下限保护拒写）: link={link}",
                )
        except Exception as e:  # noqa: BLE001 — 告警写失败降级不阻断闸门
            self._pm.logger.warning(
                "pm_engine",
                f"quota freeze 汇总告警写入失败（闸门主链不受影响）: {e}",
            )

    def _sweep_expired_quota_freeze_alerts(self) -> int:
        """闸门查询处到期翻转收口（evo-quota-reset-dispatch-freeze 2.1）。

        本代码库无到期事件分发机制（provider_circuit 先例明示核销 MUST 复用
        查询侧过期分支、不做轮询/异步扫描）——本方法挂在配额冻结闸门查询
        路径上：watch 表内 provider 已不在 switch 冷却（冻结到期翻转）即收口
        其汇总告警（handled + resolve_note）并复位 breaker link 状态（未来
        再冻结重新起算）。返回本调用收口的 provider 数（watch 空表零开销）。
        """
        if not self._quota_freeze_watch:
            return 0
        runner = getattr(self._pm, "agent_runner", None)
        if runner is None:
            return 0
        expired: list = []
        with self._quota_freeze_lock:
            for name in list(self._quota_freeze_watch.keys()):
                try:
                    still_frozen = runner.is_switch_cooldown(name)
                except Exception:  # noqa: BLE001 — 查询失败留待下次收口
                    continue
                if not still_frozen:
                    expired.append(name)
        breaker = getattr(self._pm, "infra_breaker", None)
        closed = 0
        for name in expired:
            # 收口原子段（code-review item 21a9cadde175）：pop 记账 / breaker
            # link 复位 / 告警收口收紧到同一 _quota_freeze_lock 锁段，并在锁内
            # 复核 is_switch_cooldown 仍为 False。此前的两段式（首段锁内判
            # expired、此处锁外收口）与 _record_quota_freeze_hits 的写入交错时
            # （provider 在「检查结果=未冻结」之后、pop 之前重新进入冻结并
            # 重新记账 upsert 未收口告警），新冻结周期的汇总告警会被误置
            # handled、命中计数清零、breaker link 误复位。锁内复核对齐方法
            # 首段的锁内查询先例；close 的 AdminStore IO 置于锁内对齐
            # _record_quota_freeze_hits 的 upsert 锁内先例（update_records→
            # append check-then-act 整体在临界区内）。复核仍冻结、查询异常或
            # 收口写回被拒（code-review item 5ca064af7635）的 provider 不 pop
            # 不收口，留待下次闸门查询再收口（自愈有界）。
            with self._quota_freeze_lock:
                try:
                    still_frozen = runner.is_switch_cooldown(name)
                except Exception:  # noqa: BLE001 — 查询失败留待下次收口
                    continue
                if still_frozen:
                    continue
                count = self._quota_freeze_hit_counts.get(name, 0)
                if breaker is not None:
                    try:
                        breaker.reset(f"{QUOTA_FREEZE_BREAKER_LINK_PREFIX}{name}")
                    except Exception as e:  # noqa: BLE001 — 复位 fail-open
                        self._pm.logger.warning(
                            "pm_engine",
                            f"quota freeze breaker link 复位失败 provider={name}: {e}",
                        )
                # 写回返回值收口（code-review item 5ca064af7635）：
                # update_records corrupt 拒写返回 None——告警并未被置 handled。
                # 原实现先 pop watch/命中计数再收口、且无视返回值照常 closed/INFO
                # 「已收口」：拒写后既无重试路径（watch 已清）、日志又与实际
                # 不符，告警永不闭环持续召唤 admin。改为收口成功才 pop——写回
                # 失败保留 watch 与计数，下次闸门查询重试（自愈有界，与上方
                # 「复核仍冻结不 pop 不收口」同款语义）。
                if not self._close_quota_freeze_alert(name, count):
                    continue
                self._quota_freeze_watch.pop(name, None)
                self._quota_freeze_hit_counts.pop(name, None)
            closed += 1
            self._pm.logger.info(
                "pm_engine",
                f"provider '{name}' 配额冻结已解除（重置时刻已过，冻结期 "
                f"{count} 次派发被拦截）——汇总告警收口，恢复派发",
            )
        return closed

    def _close_quota_freeze_alert(self, name: str, count: int) -> bool:
        """收口某 provider 的配额冻结汇总告警（既有生命周期：handled 族字段）。

        返回是否实际收口（code-review item 5ca064af7635）：True = update_records
        写回成功（含 mutate 命中 0 条——告警本已 handled 或本周期从未 upsert，
        无账可收即视同闭环）；False = corrupt 拒写（update_records 返回 None，
        告警未被置 handled）或写回抛异常——交调用方保留 watch 下次闸门查询重试。
        """
        link = f"{QUOTA_FREEZE_BREAKER_LINK_PREFIX}{name}"
        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            handled_at = to_storage(now_utc())
            note = (
                f"冻结已解除：provider '{name}' 配额重置时刻已过（冻结期 "
                f"{count} 次派发被拦截），派发恢复，本告警到期收口"
            )

            # 带边界全等段锚（code-review item 0304bcc2c27b，与 _upsert_
            # quota_freeze_alert 同口径）：裸子串包含在 provider 名呈
            # <短名>;<…> 前缀包含关系时会把长名条目误认短名、提前收口他人
            # 告警。字段分隔符是 ``; ``（分号+空格）、名字内部分号是裸 ``;``
            # ——前缘 (?:^|;) 锚 link 字段起点、后缘 (?=\s|$) 锚字段分隔符，
            # re.escape 防 provider 名注入正则元字符，短名锚不再命中长名
            # evidence 前缀
            link_anchor = re.compile(rf"(?:^|;)link={re.escape(link)};(?=\s|$)")

            def mutate(records: list) -> int:
                changed = 0
                for rec in records:
                    if rec.get("signal_type") != QUOTA_FREEZE_ALERT_SIGNAL_TYPE:
                        continue
                    if rec.get("handled"):
                        continue
                    if link_anchor.search(str(rec.get("evidence") or "")) is None:
                        continue
                    rec["handled"] = True
                    rec["handled_by"] = "auto-resolve"
                    rec["handled_at"] = handled_at
                    rec["resolve_note"] = note
                    changed += 1
                return changed

            write_result = store.update_records(mutate)
            # corrupt 拒写返回 None（core/admin_store.update_records 契约
            # refuse_returns_none=True，item 2b5f3ceb9ba4）——此时告警未被置
            # handled，按未收口处置返回 False，MUST NOT 伪装成功（code-review
            # item 5ca064af7635）。
            return write_result is not None
        except Exception as e:  # noqa: BLE001 — 收口写失败降级不阻断派发
            self._pm.logger.warning(
                "pm_engine",
                f"quota freeze 汇总告警收口写回失败 provider={name}: {e}",
            )
            return False

    def _process_queue(self):
        """Process the run queue — relaxed-priority parallel scheduling.

        调度规则（宽松优先级并行，fix-fenix-token-waste 后按用户要求调整）：
        - 任务 X 可派发当且仅当没有比 X 更重要的活动任务
          （即 min(active_priorities) >= X）：有 P6 在跑时 P5 可并发、P7 不行。
        - 同一档内多个任务可并行至 max_concurrent；不同档可并发（只要满足上述规则）。
        - 不抢占：已在运行的任务不会被新到的高优先级中断。
        - 每轮派发队列中最高优先级的合法就绪条目。
        - 槽满豁免边界（fix-spec-review-blocking-dispatch 1.5b / add-verify-
          lane-throughput 2.1，code-review item 64394b92e9ef）：槽位占满时
          评审 / 并行出题豁免车道照常扫描派发（不计入实现槽位、但受各自独立
          在飞上限约束：评审缺省 3，可配 review.max_inflight；出题恒为 1），
          但该豁免只作用于实现槽位闸门而非全部并发限制；宽松优先级闸门
          （上方第一条）对所有车道
          统一生效——豁免车道条目在存在数值更小的活动任务（更高优）时同样
          顺延，不因槽满豁免而例外。

        队列老化（dispatch-queue-aging / design D3）：比较用 effective 档位
        （base - 等待老化收益）；派发后活动集合 _active_priorities 记 base 原值
        —— 活动任务不参与老化降级（spec Scenario: 持久运行的 P4 不会被降级）；
        同级（effective 相等）条目保持「先入队先派发」的队首顺序（先入队者
        老化收益 ≥ 后入队者，队首扫描天然保持同级 FCFS，spec Scenario: 同级
        顺序稳定）。老化仅内存态 —— enqueued_at 随进程存活，daemon 重启重建
        队列即从零计时。
        """
        # 优雅关闭期间不再派发（fix-admin-self-heal）
        if self._pm.shutting_down:
            self._pm.logger.debug("pm_engine", "Shutting down — dispatch paused")
            return
        # fix-provider-transient-backoff D4 + evo-fix-transient-break-unseal-backoff
        # 1.2：首道闸按 冻结 > post-unseal hold > 探针观察窗 > 错峰放行 态序扩展
        # 消费（短路顺序即优先级；冻结期重触发则 hold 作废重计——gate 查询先查
        # 冻结即天然满足）。与 instant_fail_cooled 同构：各态到期自动恢复；在飞
        # run 不受影响。队列里已有条目被闸门挡下时以 INFO 留痕（2026-09-22 事故：
        # 解冻后的 spec_ready 已入队，但熔断闸门只在 debug 级留痕、生产日志全库
        # 0 条 DEBUG——「ready 却 4 分钟不派发」在日志里完全不可见）。积压条目的
        # 最终放出由解封节奏定时器链主动唤醒兜底（ProviderCircuit._schedule_
        # unseal_wake → _process_queue 首道闸查询即推进态机）。
        gate = self._pm._transient_unseal_gate()
        if gate == "frozen":
            with self._queue_lock:
                held = len(self._run_queue)
            if held:
                # 去重留痕（code-review item 1c2c1ae0c9b9，对齐
                # _review_inflight_cap_notified 范式，集合见 __init__）：
                # 冻结期由 full_scan/定时器周期重入 _process_queue，逐拍同文案
                # INFO 刷屏——按 gate 态去重，首拍 INFO、重复拍降 DEBUG。
                if gate in self._transient_unseal_gate_notified:
                    self._pm.logger.debug(
                        "pm_engine",
                        f"Global transient break active — {held} queued dispatch(es) "
                        f"held (fix-provider-transient-backoff D4)",
                    )
                else:
                    self._transient_unseal_gate_notified = {gate}
                    self._pm.logger.info(
                        "pm_engine",
                        f"Global transient break active — {held} queued dispatch(es) "
                        f"held (fix-provider-transient-backoff D4)",
                    )
            else:
                self._pm.logger.debug(
                    "pm_engine",
                    "Global transient break active — dispatch paused "
                    "(fix-provider-transient-backoff D4)",
                )
            return
        # 错峰开放拍空队收口（code-review item 31578b1e77d8）：下方收口判据
        # 只覆盖 release-wait（当拍未到节拍）；当拍已开放（gate == "release"）
        # 时积压若已在窗口内清空（如条目被守卫回滚/移除而未经 admit），队列
        # 恒空、gate 恒为 release——下方 `not self._run_queue` 兜底收口在槽满
        # 提前返回路径不可达，唤醒链会以 0.5s 间隔空转直至硬过期（horizon
        # ≥600s ≈ 1200 次空跑 _process_queue）。队列空即退出错峰态终止链条；
        # held 非空不收口——条目仍落到下方常态派发路径按节拍准入
        # （admit_unseal_dispatch 控拍），错峰语义不变。
        if gate == "release":
            with self._queue_lock:
                held = len(self._run_queue)
            if not held:
                self._pm._transient_unseal_note_drained()
                return
        if gate in ("hold", "observe", "release-wait"):
            with self._queue_lock:
                held = len(self._run_queue)
            if gate == "release-wait" and not held:
                # 错峰积压已放完：退出错峰态，后续派发恢复常态节奏
                self._pm._transient_unseal_note_drained()
            elif held:
                # 去重留痕（code-review item 1c2c1ae0c9b9，同首道闸 frozen
                # 分支）：解封唤醒链以 0.5s 间隔重入直至硬过期，hold/observe
                # 窗口可达分钟级，逐拍同文案 INFO 刷屏——按 gate 态去重，首拍
                # INFO、重复拍降 DEBUG；态切换（hold→release-wait 等）经集合
                # 整体替换重置，新态保留首条可见性。
                if gate in self._transient_unseal_gate_notified:
                    self._pm.logger.debug(
                        "pm_engine",
                        f"Transient unseal {gate} active — {held} queued dispatch(es) "
                        f"held (evo-fix-transient-break-unseal-backoff)",
                    )
                else:
                    self._transient_unseal_gate_notified = {gate}
                    self._pm.logger.info(
                        "pm_engine",
                        f"Transient unseal {gate} active — {held} queued dispatch(es) "
                        f"held (evo-fix-transient-break-unseal-backoff)",
                    )
            else:
                self._pm.logger.debug(
                    "pm_engine",
                    f"Transient unseal {gate} active — dispatch paused "
                    f"(evo-fix-transient-break-unseal-backoff)",
                )
            return
        # 并发缺省值 2→5（add-pipeline-throughput-governance D1）：全历史耗时
        # 显示实现排队 893h（37.1%）为最大时间池，缺省 2 的槽位串行是主因之一。
        # 显式配置优先级不变——.fenix/config.yaml 写了 agents.max_concurrent
        # 即按配置值生效，代码缺省只对无配置部署生效；full-suite.lock 主机级
        # 回归锁（等待上限 600s、超时 skip）保证多 run 回归互斥语义不变。
        # 配置侧归一（code-review item db57ee959a49 收敛字符串裸用于槽位
        # 比较抛 TypeError、沿 worker finally / 定时器线程的 _process_queue
        # 调用链逃逸致派发停摆；item f863e2bbcc3d 改走共享归一，与
        # agents.merge_breaker_threshold / agents.max_retries 读取点真正
        # 同款——bool/非整值浮点显式拒绝并 WARNING 留痕：原裸 int() 会把
        # true 折成 1，实现并发静默塌缩成串行、2.5 截成 2 均无留痕难排障）；
        # 非法值回退缺省，max(1, ...) 收下限不变。此处保留
        # _get_config("agents.max_concurrent", 5) 直读源码形态——吞吐治理
        # 测试 test_default_is_5_without_explicit_config 以该字面量钉死
        # 代码缺省 5（上一轮改走 pm 级读取器曾破坏该断言），取回的原始值
        # 交 _normalized_int_value 值级归一，语义与共享读取器完全一致。
        try:
            cfg_max_concurrent = self._pm._get_config("agents.max_concurrent", 5)
        except (TypeError, ValueError):
            cfg_max_concurrent = None
        max_concurrent = max(
            _normalized_int_value(
                cfg_max_concurrent,
                "agents.max_concurrent",
                5,
                getattr(self._pm, "logger", None),
            ),
            1,
        )

        # 本轮调用内已被守卫三抑制的条目（spec, agent_type）。
        # 被抑制条目保持 queued（后到抑制），但绝不能阻塞其后的条目派发
        # —— 否则队首一个被抑制条目就会让整条队列停摆（2026-08-28 实证：
        # 双 ready 同根兄弟互相判对方 actionable，P6/P7 全线无法派发）。
        suppressed = set()

        while True:
            entry_to_dispatch = None

            # [fenix-ignore:05a33bfdc92c] 跨轮缓存会让出锁段窗口（闸门检查/线程
            # 启动）内并发写者的状态推进对派发判定不可见（stale 判定派发，打破
            # 状态守卫/冻结保护），既有修复 806ba20de85f 已刻意选择「每轮重建、
            # 不跨轮」保守口径；锁外 read_one 属大重构，修复风险大于收益。
            with self._queue_lock:
                now = time.time()
                # 槽位闸门（fix-spec-review-blocking-dispatch 1.5b / design D2
                # 第二处）：实现车道槽位占满时不得无条件提前返回——队列中可能
                # 存在评审条目，评审是晋升前置门、不计入实现槽位（但受各自独立
                # 在飞上限约束：评审缺省 3，可配 review.max_inflight；出题恒为
                # 1），必须照常被扫描并派发。放行只豁免实现槽位闸门而非全部
                # 并发限制：下方扫描循环在
                # slots_full 时对非评审条目 continue，故实现条目不因该放行而被
                # 派发（``max_concurrent`` 对实现车道仍生效）。
                slots_full = self._active_runs >= max_concurrent
                # code-review item 806ba20de85f：同轮判据缓存 (sname, atype) →
                # (spec, ready)。best_valid_prio 扫描与 dispatch_idx 扫描在同一
                # 锁持有窗口内连续执行，过滤条件一致、队列与 suppressed 均不变
                # （_queue_entry_ready 链上仅幂等恢复定时器排程与日志，无队列
                # mutation），第二轮直接复用首轮判定，消除同轮对同一批 spec 的
                # 重复 read_one 读盘与闸门链（含 reviewer_in_flight 进程表/流
                # 文件探测）。缓存每轮 while 重建，不跨轮。
                # code-review item eb63419bbfd6：槽满豁免车道存在性判定
                # （has_review/has_parallel_plan）并入同一轮扫描由缓存推导——
                # 旧实现单独预扫描对同批评审/出题条目重复 read_one 与闸门链
                # 判定，队列越大持锁 I/O 临界区越长，放大 dashboard 只读路径
                # 在 _queue_lock 上的等待（与 806ba20de85f 同型关切）。
                scan_verdicts = {}
                # code-review item c863377b4030：本轮扫描确认已删除的死条目
                # 收集（循环后统一摘除，见下方摘除点注释）。每轮 while 重建，
                # 不跨轮。
                dead_entries: list = []
                best_valid_prio = None
                has_review = False
                has_parallel_plan = False
                for entry in self._run_queue:
                    prio, sname, atype, enqueued_at = entry
                    if (sname, atype) in suppressed:
                        continue
                    # 槽位占满时实现车道条目不参与候选（评审/并行出题条目放行，
                    # 1.5b + add-verify-lane-throughput 2.1）
                    if slots_full and atype not in self._SLOT_EXEMPT_LANE_TYPES:
                        continue
                    eff = self._pm._effective_priority(prio, enqueued_at, now)
                    # 读取守卫（code-review item 7e5de54ddd5e，对齐 repair_lane
                    # af519c42ee6f「read_one 可抛 OSError」口径）：本扫描是本轮
                    # 调度唯一未守卫的 STATE 文件 IO，瞬时异常会冒出整个
                    # _process_queue 中断剩余候选派发（且 _process_queue 被大量
                    # finally 块与 Timer 回调调用，异常从 finally/回调冒出按线程
                    # 级 traceback 收场）——单条目读失败只按不可派发跳过，
                    # MUST NOT 放大为整轮中断。读位置维持锁内不变。
                    try:
                        spec = self._pm.state_machine.read_one(sname)
                    except (OSError, ValueError) as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"候选扫描读取 STATE 失败 '{sname}' ({atype})，"
                            f"本轮按不可派发跳过: {type(e).__name__}: {e}",
                        )
                        scan_verdicts[(sname, atype)] = (None, False)
                        continue
                    # STATE 坏条目防御（code-review item 51e8ae4a138e，对齐
                    # promotion.py 入口 / family.py _resolve_fix_spec_name
                    # 48e4948b4a9c 同款范式）：read_one 返回非 dict 脏条目
                    # （STATE 被人工编辑/部分损坏写入）时，下方
                    # _queue_entry_ready 链的 spec.get 等抛 AttributeError
                    # 沿 _process_queue 上抛，中断本轮剩余候选派发。非 dict
                    # 即状态不可判，WARNING 留痕后按不可派发跳过（且不得误作
                    # 已删除摘队列），待条目修复后周期重评。
                    if spec is not None and not isinstance(spec, dict):
                        self._pm.logger.warning(
                            "pm_engine",
                            f"候选扫描发现 STATE 条目非 dict（脏值）'{sname}' "
                            f"({atype})，无法判状态，本轮按不可派发跳过",
                        )
                        scan_verdicts[(sname, atype)] = (None, False)
                        continue
                    if not spec:
                        # read_one 成功但条目不存在＝spec 已删除（如
                        # ghost-entry 回收经 state_machine.remove_spec）：
                        # 收集待摘（code-review item c863377b4030）。注意与
                        # 上方读取 IO 异常分支区分——IO 失败≠已删除，不摘。
                        dead_entries.append((sname, atype))
                        scan_verdicts[(sname, atype)] = (None, False)
                        continue
                    # 状态守卫与退避/start_after/双冷却/在飞评审闸门链：单一
                    # 落点 _queue_entry_ready（对齐 _review_entry_ready 单一
                    # 落点范式，code-review item 409a6ced70ce），两处扫描不再
                    # 各自复制守卫链。
                    ready = self._queue_entry_ready(spec, sname, atype)
                    scan_verdicts[(sname, atype)] = (spec, ready)
                    if not ready:
                        continue
                    # 槽满豁免车道存在性（评审 + 并行出题，2.1；旧独立预扫描
                    # 判定并入此处，eb63419bbfd6）：就绪的评审/出题条目照常
                    # 放行派发，实现条目照旧滞留。
                    if atype == "spec-review":
                        has_review = True
                    elif atype == "planner-plan":
                        has_parallel_plan = True
                    if best_valid_prio is None or eff < best_valid_prio:
                        best_valid_prio = eff
                # 死条目摘除（code-review item c863377b4030）：无人在删除路径
                # 联动清理（_remove_queued_entry 仅 planner-plan/verifier 两个
                # 车道停用点消费），死条目单调累积——每轮扫描在 _queue_lock
                # 持有窗口内对每个死条目各付一次 STATE read_one（
                # eb63419bbfd6 注释自述持锁 I/O 临界区是 dashboard 等待放大
                # 点），且同名 spec 重建时 _enqueue 按 (spec, agent) 去重命中
                # 陈旧条目静默丢弃新入队（新轮沿用旧 priority 与老化时刻）。
                # 扫描确认不存在即本轮内摘除（INFO 留痕；锁内列表重建，与
                # _remove_queued_entry 同款摘除形态）。
                if dead_entries:
                    self._run_queue = [
                        e for e in self._run_queue
                        if (e[1], e[2]) not in dead_entries
                    ]
                    self._pm.logger.info(
                        "pm_engine",
                        "清理已删除 spec 的滞留队列条目: "
                        + ", ".join(f"'{s}' ({a})" for s, a in dead_entries),
                    )
                # 空队列收口先于槽满早退（code-review item 7e6530cf731c）：队列
                # 在本轮内被清空（如上方 dead_entries 摘除、守卫移除、SUPERSEDED
                # 拦截）而实现槽位仍满时，槽满早退若先行会跳过下方退出通知——
                # release 态的退出只能依赖下一次 _process_queue 的前置 gate==release
                # 收口兜底（即该处注释自述要消灭的唤醒链空转形态多存活一拍）。
                # 该判据只看队列、与槽位/豁免车道状态无关，先判安全
                # （_transient_unseal_note_drained 非错峰态零操作、异常静默）。
                if not self._run_queue:
                    # 队列已空：若错峰放行态仍在（积压已放完），通知退出错峰态
                    # （evo-fix-transient-break-unseal-backoff 1.2；非错峰态零操作）
                    self._pm._transient_unseal_note_drained()
                    return
                if slots_full and not (has_review or has_parallel_plan):
                    return
                if best_valid_prio is None:
                    return  # 无就绪条目

                # 确定当前应派发的目标档位（宽松优先级）：
                # 任务 X 可派发当且仅当没有比 X 更重要的活动任务
                # （即 min(active) >= X；有 P6 在跑时 P5 可并发、P7 不行）。
                # 无活动任务时派发就绪条目中最高优先级档。
                if self._active_priorities:
                    min_active = min(self._active_priorities)
                    if best_valid_prio > min_active:
                        # 队列中最优就绪任务比活动任务更低优先（数值更大）：
                        # 被更高优先的活动任务挡住，本轮不派发
                        return
                target_prio = best_valid_prio

                # 从队列头部开始找第一个 effective == target 且状态合法的条目。
                # 队首即同档最老条目（enqueued_at 单调不减）：同级 FCFS 不被老化扰动。
                dispatch_idx = None
                for i, entry in enumerate(self._run_queue):
                    prio, sname, atype, enqueued_at = entry
                    if (sname, atype) in suppressed:
                        continue
                    # 槽位占满时实现车道条目不可派发（评审/并行出题条目放行，
                    # 1.5b + add-verify-lane-throughput 2.1）
                    if slots_full and atype not in self._SLOT_EXEMPT_LANE_TYPES:
                        continue
                    if self._pm._effective_priority(prio, enqueued_at, now) != target_prio:
                        continue
                    # 状态守卫与闸门链：复用 best_valid_prio 扫描的同轮判定
                    # 缓存（code-review item 806ba20de85f；判定口径仍同一
                    # 单一落点 _queue_entry_ready，code-review item
                    # 409a6ced70ce）。两扫描过滤条件一致，走到这里的条目必在
                    # 首轮缓存中，判定结果与原重复判定等价。
                    spec, ready = scan_verdicts[(sname, atype)]
                    if not spec or not ready:
                        continue
                    dispatch_idx = i
                    break

                if dispatch_idx is None:
                    # 目标档位无就绪条目（可能有但状态不合法），本轮不派发
                    return

                # evo-fix-transient-break-unseal-backoff 1.2：解封节奏单条准入
                # （探针观察窗仅首条=探针准入；错峰放行按 stagger 节拍每拍一条）。
                # 锁内、pop 前消费——准入失败即整轮返回，绝不在同一拍连环 pop
                # （MUST NOT 同拍全量放出）。fail-open：engine 门面异常放行。
                if not self._pm._transient_unseal_admit():
                    return
                entry_to_dispatch = self._run_queue.pop(dispatch_idx)
                # 先解包条目（agent_type 供下游分流，priority 供 finally 释放）。
                # 必须在锁内完成——解锁后 _run_queue 可被其他线程修改，
                # 但 entry_to_dispatch 已 pop，变量局部安全。
                priority, spec_name, agent_type, my_enqueued_at = entry_to_dispatch
                # 统一绑定 base_prio（活动追踪记 base 原值：活动任务不老化，
                # spec Scenario: 持久运行的 P4 不会被降级，min_active 语义不变）。
                # 与 priority 同值；出锁段闸门异常兜底按 agent_type 分流回滚，
                # 豁免车道（spec-review/planner-plan）不使用该值
                # （code-review item 76330e41877d：原仅 else 分支绑定，异常兜底
                # 无条件引用对豁免车道存在 NameError 风险）。
                base_prio = priority
                # verify 单飞出队分流命中标记（锁内置位，出锁段留痕后丢弃条目）。
                verify_flight_rejected = False
                if agent_type == "spec-review":
                    # 评审条目不占实现车道槽位（design D2）：MUST NOT 增减
                    # _active_runs、MUST NOT 写 _active_priority_counts /
                    # _active_priorities（否则以「更重要的活动任务」身份挤压
                    # 实现派发）；独立登记 _active_reviews 供同 spec 防重派与
                    # 可观测。释放时点见 _run_spec_review_worker（MUST NOT 晚于
                    # 四步链锚点 reviewer_run 落盘，design D4 重入安全性）。
                    self._active_reviews.add(spec_name)
                    active_count = self._active_runs
                elif agent_type == "planner-plan":
                    # 并行出题条目不占实现车道槽位（add-verify-lane-throughput
                    # 2.1，spec Scenario「在飞期间不计入实现槽位计数」）：登记
                    # _active_parallel_plans 供豁免上限计量与防重派，MUST NOT
                    # 增减 _active_runs/_active_priorities。释放点见 worker
                    # finally 幂等兜底。
                    self._active_parallel_plans.add(spec_name)
                    active_count = self._active_runs
                else:
                    # verify 单飞出队分流守卫（evo-add-verify-dispatch-single-flight
                    # 1.1）：锁内原子「查在飞→命中即拒绝留痕并丢弃条目→未命中即
                    # 登记」。查/登记与 pop 同 _queue_lock 锁段完成——登记延后到
                    # 线程启动的「派发成功」点（历史 :930-937 形态）会在「已出队
                    # 未登记」窗口放进第二路（入队双查与出队查双双落空）。
                    # 命中路径：条目已 pop 即丢弃（不重新入队，拒绝优于排队）；
                    # 槽位从未递增（递增在本分支下方才发生），故只退还本拍准入
                    # （recredit），MUST NOT 调 _rollback_dispatch_slot（那会把
                    # _active_runs 减成负数）。
                    if agent_type == "verifier" and spec_name in self._active_verifies:
                        self._pm._transient_unseal_recredit()
                        verify_flight_rejected = True
                        active_count = self._active_runs
                    else:
                        if agent_type == "verifier":
                            self._active_verifies.add(spec_name)
                        self._active_runs += 1
                        self._active_priority_counts[base_prio] = (
                            self._active_priority_counts.get(base_prio, 0) + 1
                        )
                        self._active_priorities.add(base_prio)
                        active_count = self._active_runs

            if verify_flight_rejected:
                # verify 单飞出队分流命中（evo-add-verify-dispatch-single-flight
                # 1.1）：结构化留痕（对齐下方「Dispatching」打印点口径）后丢弃
                # 条目继续扫描后队（拦截自己 ≠ 阻塞他人，条目不入队无热旋）。
                self._pm.logger.warning(
                    "pm_engine",
                    f"verify 单飞守卫：'{spec_name}' 已有在飞验证，拒绝重复派发"
                    f"并丢弃条目",
                    {"spec": spec_name, "agent_type": agent_type,
                     "guard": "verify_single_flight", "path": "dequeue",
                     "active_runs": active_count},
                )
                continue

            # ── 派发前同源草案收敛检查（evo-deliverable-declaration-drift-align
            # D3，同口径兜底）──
            # _on_spec_ready 只覆盖 4 条主入口；定时重派与恢复车道直入队列的条目
            # （该文件 :604 注释点名的旁路）不经它，故在此候选筛选处以同口径等价
            # 过谓词：本 spec 目录自身含 SUPERSEDED.md（已被取代）→ 移除队列条目、
            # 置 blocked（error=同源草案收敛义务未满足，附 SUPERSEDED.md 路径），
            # 继续扫描后队（拦截自己 ≠ 阻塞他人）。被 SUPERSEDED.md 显式点名为
            # 生效落点的一侧（自身无 SUPERSEDED.md）MUST NOT 被拦截。检查异常
            # fail-open：不因检查故障阻塞派发（与其它派发前闸门 fail-open 一致）。
            # 1.7/1.10：本闸门以 agent_type ∈ (implementer, fast-track) 为入口
            # ，spec-review 天然不进入，无需额外排除。
            # ── 出锁段闸门异常兜底（code-review item 8343d5e56846）──────
            # 条目 pop 后槽位已在锁内递增（_active_runs/_active_priority_counts），
            # 出锁后的收敛拦截写盘 / 守卫三 / 预算 / 内容闸门 / transition 各段
            # 此前无异常保护：任一 STATE 写盘或判定抛异常会跳过全部回滚点，该
            # 条目占用的并发槽位永久泄漏（max_concurrent 逐次侵蚀 → 派发停摆），
            # 异常还会沿 _process_queue 传播进调用方（worker finally / 定时器
            # 线程）。统一在此兜底：异常路径退还准入 + 回滚槽位（条目重新入队）、
            # 本调用 suppressed 抑制防同条目热旋；正常路径行为与成功时序不变，
            # 各分支既有清理逻辑不动。
            try:
                # ── provider 配额冻结闸门（evo-quota-reset-dispatch-freeze 2.1）──
                # 候选链无可用候选（全链冻结）且含配额冻结（重置时刻已知）候选
                # 时廉价失败：条目回滚入队等待重置时刻（不置 blocked、不计失败
                # 重试与预算计数——零 run 启动零消耗），经 infra breaker 通道
                # 维护单条汇总告警（含重置时刻，随命中次数更新计数，不逐 run
                # 新建）。收口挂本闸门查询路径的到期翻转：冻结解除后条目自然
                # 放行，watch 表内到期 provider 的汇总告警经 _sweep_ 到期分支
                # 收口。判定异常 fail-open 放行（见 _quota_frozen_candidates）。
                # 链上存在可用候选时 MUST 维持既有链前进语义，不进入本分支。
                self._sweep_expired_quota_freeze_alerts()
                frozen_quota = self._quota_frozen_candidates(spec_name, agent_type)
                if frozen_quota:
                    # 回滚按 agent_type 分流（code-review item dd8900de431b）：
                    # 豁免车道（spec-review/planner-plan）出队时不递增
                    # _active_runs，直接 _rollback_dispatch_slot 会把它反向减
                    # 成负数并破坏「priority ∈ _active_priorities ⟺ 计数 > 0」
                    # 不变量——改走单一落点 _rollback_dispatch_failure（与下方
                    # 出锁段异常兜底/派发日志段同款），由其锁内退还准入并按
                    # agent_type 分流：实现车道回滚槽位记账、豁免车道只重入队
                    # 不动槽位（条目回滚即零 run 启动，准入退还语义不变）。
                    self._rollback_dispatch_failure(
                        spec_name, agent_type, base_prio, entry_to_dispatch,
                        f"provider 配额冻结闸门回滚 '{spec_name}' ({agent_type})"
                        f" — 已回滚派发登记并保留条目等待重置时刻",
                    )
                    # 回滚后置观测段独立守卫（code-review item 56292a93b3b2）：
                    # 下方命中记账/重置时刻换算/收口日志若抛异常（from_epoch 对
                    # 越界/非法 epoch fail-fast——timelib 明确抛
                    # ValueError/OverflowError；provider 冻结报文给出非数值的
                    # reset_wall），会落上方外层 except 再次
                    # _rollback_dispatch_failure——该助手不幂等（每次锁内退还
                    # 准入、实现车道再减 _active_runs/档位计数、豁免条目再重入
                    # 队），二次回滚会把 _active_runs 打成负数并破坏
                    # 「priority ∈ _active_priorities ⟺ 计数 > 0」不变量，
                    # slots_full 判定失真（并发可突破 max_concurrent）。回滚已
                    # 完成、条目已保留队列，观测段沿用本文件「记账失败不阻塞」
                    # 范式（_record_quota_freeze_hits 内部同款）：失败仅
                    # WARNING 留痕，主链 suppressed/continue 语义不变。
                    try:
                        self._record_quota_freeze_hits(frozen_quota, spec_name)
                        freeze_until = max(
                            float(f.get("reset_wall") or 0.0) for f in frozen_quota
                        )
                        names = "、".join(
                            str(f.get("name") or "?") for f in frozen_quota
                        )
                        self._pm.logger.info(
                            "pm_engine",
                            f"provider 配额冻结闸门：'{spec_name}' ({agent_type}) "
                            f"候选链全冻结（{names}），保持排队等待重置时刻 "
                            f"{from_epoch(freeze_until).isoformat()}，本轮不派发"
                            f"（不计失败重试与预算）",
                        )
                    except Exception as e:  # noqa: BLE001 — 观测失败不阻塞主链
                        self._pm.logger.warning(
                            "pm_engine",
                            f"provider 配额冻结闸门回滚后置记账/留痕失败 "
                            f"'{spec_name}'（条目已回滚保留队列，主链不受影响）: "
                            f"{type(e).__name__}: {e}",
                        )
                    suppressed.add((spec_name, agent_type))
                    continue

                if agent_type in ("implementer", "fast-track"):
                    try:
                        convergence = self._pm._check_superseded_convergence(spec_name)
                    except Exception as e:
                        convergence = {"blocked": False, "error": None}
                        self._pm.logger.warning(
                            "pm_engine",
                            f"同源草案收敛检查异常 '{spec_name}'（fail-open 放行）: {e}",
                        )
                    if convergence.get("blocked"):
                        # 终态 error 写盘前冻结复查（code-review item
                        # 47ee3b3a706a，见 _error_write_frozen_recheck，对齐
                        # merge 熔断收尾补写点同族用法）：收敛判态来自更早的
                        # 扫描缓存，判态到本写点之间的并发 freeze_for_human
                        # 窗口内，冻结剥离只剥 status 键、error 照常落盘会覆写
                        # 内嵌「原状态 X」的解冻还原锚点——已冻结即放弃
                        # blocked/error 写，冻结现场保留待人工解冻；条目已
                        # pop、槽位准入已消费，仍按拦截路径退还准入并回滚
                        # 槽位后继续扫描（同下方正常拦截路径，防槽位泄漏）。
                        if self._error_write_frozen_recheck(
                            spec_name, "同源草案收敛拦截 blocked"
                        ):
                            with self._queue_lock:
                                self._pm._transient_unseal_recredit()
                                self._rollback_dispatch_slot(base_prio)
                            continue
                        self._pm.state_machine.update_spec(
                            spec_name,
                            {
                                "status": "blocked",
                                "tester_run": None,
                                "error": convergence.get("error") or "同源草案收敛义务未满足",
                            },
                        )
                        self._pm.logger.error(
                            "pm_engine",
                            f"同源草案收敛义务拦截派发 '{spec_name}'（含 SUPERSEDED.md，"
                            f"{convergence.get('superseded_path')}）— 已 blocked，"
                            f"收敛后恢复；移除队列条目继续扫描",
                        )
                        with self._queue_lock:
                            # 收敛拦截：移除条目（不重新入队）、释放槽位
                            # 准入已消费即零 run 启动，MUST 退还（item d2e6133109ff）。
                            self._pm._transient_unseal_recredit()
                            self._rollback_dispatch_slot(base_prio)
                        continue

                # ── 守卫三：派发互斥（fix-repair-lane-dedup / design 守卫三，legacy）──
                # 仅存量 fix-* SPEC 可达（非 fix 父 SPEC 现已走原地打回，不进入此分支）。
                # fix spec 实现车道（implementer / fast-track）派发前检查同根
                # 兄弟是否存在活跃修复活动；存在则回滚 entry 到队列、跳过本轮
                # 派发（先到先得，后到抑制）。fast-track 一并覆盖（code-review
                # item 17dd655b3031）：fast-track fix 兄弟的在队条目 agent_type
                # 为 "fast-track"，探针 _sibling_repair_active 已按实现车道集合
                # 匹配，守卫入口若不覆盖则 fast-track 派发永不进入判定、同根
                # fast-track fix 间先到先得互斥落空。下方回滚/suppressed 及
                # my_enqueued_at（pop 处按条目统一解包）均与车道无关；
                # _is_fix_spec 前置保证普通 fast-track spec 不受影响。
                # 被抑制条目记入 suppressed 后继续扫描后队：抑制自己 ≠ 阻塞他人。
                if agent_type in ("implementer", "fast-track") and self._pm._is_fix_spec(
                    spec_name
                ):
                    carrier = self._pm._sibling_repair_active(spec_name, my_enqueued_at=my_enqueued_at)
                    if carrier:
                        # 回滚：把已 pop 的 entry 放回队列
                        with self._queue_lock:
                            # 准入已消费即零 run 启动，MUST 退还（item d2e6133109ff）。
                            self._pm._transient_unseal_recredit()
                            self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
                        self._pm.logger.info(
                            "pm_engine",
                            f"守卫三：'{spec_name}' 同根兄弟 '{carrier}' 存在活跃修复"
                            f"——跳过本轮派发，保持 ready",
                        )
                        suppressed.add((spec_name, agent_type))
                        continue

                # Update state to in-progress
                # 派发前闸门单一落点（code-review item 1022e2dd6c28）：预算
                # 闸门 + 内容完整性闸门 + transition 到 implementing 返回值
                # 校验，implementer / fast-track 两车道逐字同构（历史差异仅
                # agent_type 字面量与日志文案），收敛 _enforce_impl_lane_gates
                # 单点防一侧改守卫/回滚口径另一侧漏改（56f9ada1dd67、
                # d2e6133109ff 先例）。返回 False = 闸门命中/校验失败且已回滚
                # 槽位记账：抑制本调用内重选（与提取前各分支同款防御）并继续
                # 扫描。
                if agent_type in ("implementer", "fast-track"):
                    if not self._enforce_impl_lane_gates(
                        spec_name, agent_type, base_prio, entry_to_dispatch,
                    ):
                        suppressed.add((spec_name, agent_type))
                        continue
                elif agent_type == "verifier":
                    # fix-observability-gaps 2.2：verifier 自动派发来源
                    # transition 返回值校验（code-review item 7493ec682a9b，与
                    # 上方 implementer/fast-track 分支同款收口）：并发冻结/推进
                    # 时不再启动 run，回滚含 verify 单飞在飞摘除——与出队分流
                    # 的 _active_verifies.add 及线程启动失败兜底严格互逆。
                    if not self._pm.state_machine.transition(
                        spec_name, "testing",
                        trigger_run_id=None, agent_type="verifier", channel="auto",
                    ):
                        self._pm.logger.warning(
                            "pm_engine",
                            f"verifier 派发 transition 到 testing 失败（并发写者"
                            f"已推进/冻结），回滚槽位保留条目: {spec_name}",
                        )
                        with self._queue_lock:
                            self._pm._transient_unseal_recredit()
                            self._active_verifies.discard(spec_name)
                            self._rollback_dispatch_slot(base_prio, entry_to_dispatch)
                        suppressed.add((spec_name, agent_type))
                        continue
                elif agent_type == "planner-plan":
                    # 并行出题条目不迁移 spec 状态（add-verify-lane-throughput 1.1）：
                    # 出题与实现并行在飞，spec 状态机由实现车道驱动；此处零状态写。
                    # 预算/内容完整性闸门同 spec-review 逻辑不适用（出题不消耗实现
                    # 预算，无实现内容可校验）。
                    pass
                elif agent_type == "spec-review":
                    # 评审条目状态推进（fix-spec-review-blocking-dispatch 1.6）：
                    # 不调用 transition——状态已由晋升链（promote_drafted 的
                    # reviewing 分支 / rejected 复评 / re_review）置为 reviewing，
                    # 派发处只登记在飞集合（上面出队分流已 add）并记录派发日志
                    # （下方统一日志）。预算闸门/内容完整性闸门/同源草案收敛/
                    # 守卫三均以 agent_type ∈ (implementer, fast-track) 为入口，
                    # 评审条目不进入这些同步闸门及其回滚点（1.7/1.10：评审不消耗
                    # 实现预算，无实现内容可校验），也就不会误减 _active_runs。
                    pass
            except Exception as e:
                # 记账必然闭合：先退还准入再回滚槽位（条目重新入队待下轮重派），
                # suppressed 抑制本调用内重试（抑制自己 ≠ 阻塞他人，守卫三同款）。
                # 按 agent_type 分流（code-review item 76330e41877d）：实现车道
                # （implementer/fast-track/verifier，锁内已递增 _active_runs /
                # 档位计数）回滚槽位记账；豁免车道（spec-review/planner-plan）
                # 从不递增 _active_runs，调 _rollback_dispatch_slot 会把
                # _active_runs 反向减成负数，只退还准入、摘除各自在飞登记并
                # 重入队（条目保留待下轮重派，code-review item bcd672009e41）。
                # 分流回滚块已提取单一落点 _rollback_dispatch_failure
                # （code-review item 8f2dc1722b31），与下方派发日志段/线程
                # 启动段兜底共享。
                self._rollback_dispatch_failure(
                    spec_name, agent_type, base_prio, entry_to_dispatch,
                    f"派发闸门处理异常 '{spec_name}' ({agent_type}) — 已回滚槽位"
                    f"记账并保留条目: {e}",
                )
                suppressed.add((spec_name, agent_type))
                continue

            # ── 派发日志/归属戳预写段异常兜底（code-review item a1126c560a40）──
            # 本段位于上方出锁段闸门兜底与下方线程启动兜底两个受保护段之间，
            # 此前无异常保护：此刻条目已 pop、槽位/在飞登记/准入消费均已在锁
            # 内落位（见下方不变量注释），若抛非 OSError 异常（
            # _prewrite_verifier_dispatch_stamp 内部仅捕获 OSError）既不走闸
            # 门段槽位回滚、也没有 worker finally 兜底释放——实现车道槽位永
            # 久泄漏（max_concurrent 逐次侵蚀至派发停摆），verifier 场景
            # _active_verifies 残留使该 spec 后续验证入队被单飞守卫永久拒绝。
            # 对齐线程启动段同款守卫形态：锁内退还准入并按 agent_type 分流回
            # 滚（与出锁段异常兜底同一分流口径，回滚与前置登记严格互逆），
            # suppressed 抑制本调用内重选防热旋，条目重新入队待下轮重派。成
            # 功路径日志与预写时序不变。
            try:
                self._pm.logger.info(
                    "pm_engine",
                    f"Dispatching {agent_type} for '{spec_name}' (P{priority})",
                    {"active_runs": active_count},
                )

                if agent_type == "verifier":
                    # fix-verify-verdict-run-attribution 1.1：verifier 派发单点
                    # 预写归属戳（transition 成功后、worker 线程启动前）——跨 run
                    # 残留在派发时刻即被覆盖，消费侧可判「预写戳原样 = 本轮未
                    # 产出裁决」。写入失败仅 WARNING 不阻断派发（见助手注释）。
                    _prewrite_verifier_dispatch_stamp(self._pm, spec_name)
            except Exception as e:
                # 分流回滚单一落点（code-review item 8f2dc1722b31）。
                self._rollback_dispatch_failure(
                    spec_name, agent_type, base_prio, entry_to_dispatch,
                    f"派发日志/归属戳预写异常 '{spec_name}' ({agent_type}) — 已"
                    f"回滚槽位记账并保留条目: {type(e).__name__}: {e}",
                )
                suppressed.add((spec_name, agent_type))
                continue

            # code-review item 186ea8df1cb1：条目 pop、槽位/在飞登记与准入消费
            # 均已在锁内完成，而释放只在线程体 finally——Thread 构造/start 失败
            # （如环境性 RuntimeError can't start new thread）时 finally 永不执行：
            # 实现车道槽位只增不减、max_concurrent 逐次侵蚀至派发停摆（出锁段
            # 闸门异常兜底注释描述的同型故障），评审/出题车道在飞登记残留使
            # reviewer_in_flight / 豁免上限判据恒真、该 spec 条目被永久顺延。
            # 对齐 repair_lane._dispatch_repair_lane（code-review item
            # 94d6ad914d0b）与本文件 _start_impl_ocr_lane（b52d9c1760b6）的守卫
            # 形态：捕获失败、锁内退还准入并按 agent_type 分流回滚（与出锁段
            # 异常兜底同一分流口径，回滚与前置登记严格互逆），suppressed 抑制
            # 本调用内重选防热旋，条目重新入队待下轮重派。
            try:
                t = threading.Thread(
                    target=self._pm._run_agent_worker,
                    args=(spec_name, agent_type, priority),
                    daemon=True,
                    name=agent_worker_thread_name(spec_name, agent_type),
                )
                t.start()
            except Exception as e:  # noqa: BLE001 — 环境性启动失败按「未派发」处置
                # 分流回滚单一落点（code-review item 8f2dc1722b31）。
                self._rollback_dispatch_failure(
                    spec_name, agent_type, base_prio, entry_to_dispatch,
                    f"worker 线程启动失败 '{spec_name}' ({agent_type}) — 已回滚"
                    f"槽位记账并保留条目: {type(e).__name__}: {e}",
                )
                suppressed.add((spec_name, agent_type))
                continue

    # [fenix-ignore:1596e274c783] 按车道渐进外迁属后续重构方向（fast-track 前导段并入 fast_track.py、implementer 失败处置段并入终态处置落点，每批以行为等价+既有 AST 结构契约为门），非本车道最小修复面；既有 [fenix-ignore:25c99379be14] 已钉续做段，其余段落沿用已确立的单点助手提取方向另行立项推进。
    def _run_agent_worker(self, spec_name: str, agent_type: str, priority: int):
        """Worker thread body: run the agent and handle result.

        finally 按 agent_type 分流释放（详见 finally 内分流注释）：实现车道减
        _active_runs 并按档位摘除 _active_priorities；spec-review /
        planner-plan 车道从不递增 _active_runs，仅摘除各自在飞登记
        （_active_reviews / _active_parallel_plans）。各车道均重新触发队列
        处理，异常路径同样释放。
        priority 参数仅实现车道用于 finally 中从 _active_priorities 移除对应档位。
        """
        try:
            if agent_type == "spec-review":
                # ── spec-review 分支（fix-spec-review-blocking-dispatch 1.8）──
                # 评审 run 与 implementer 同构：在独立 worker 线程执行，调用方
                # （_on_spec_reviewing）入队后立即返回。四步链（锚点落盘 → 快照
                # → 执行 → 机械收口）保留在 dispatch_review 内，与本线程同一调用
                # 栈闭合（收口依赖本轮 attempt 的 run_started_at 做结果新鲜度
                # 校验，design D7）。异常收口分两层（design 风险段）：
                #   ① 四步链内部异常已由 dispatch_review 内 except 自吞并走
                #      _handle_review_failure（重试/冻结），行为与改造前逐字一致；
                #   ② 四步链之外异常（快照/日志路径异常）落 _run_spec_review_
                #      worker 函数内 except：清 reviewer_run、保持 reviewing、
                #      写派发退避、重新入队（spec-review-recovery spec
                #      Scenario「worker 内异常走统一回滚」），MUST NOT 只记日志
                #      了事；构造 SpecReviewManager 失败发生在其 try 之前（构造
                #      在释放前），沿本方法外层 except 落 _rollback_failed_
                #      dispatch 的 spec-review 分支兜底（清锚点+退避、不重入队
                #      ，由 recovery 的 reviewing 分支拾取）——文档对齐
                #      code-review item acb5a1fddf36。
                self._run_spec_review_worker(spec_name)

            elif agent_type == "fast-track":
                # ── fast-track 单 run 全包：实现 → 场景设计 → 验证 → 判定 ──
                # 预算与 worktree 语义与 implementer 一致（impl- run_id/分支前缀），
                # 结果处理走 _run_fast_track_worker（守卫 + 硬校验 + 状态推进）。
                # ── 派发前规模预检（add-fast-track-scale-precheck）──────────
                # 大任务面 spec（tasks.md 任务条数/交付物面超阈）不再按统一档
                # 派发：full 档降级完整模式（implementer 车道），higher 档写入
                # 规模档位标记供 runner 超时监督提高 extension 上限。预检失败
                # 保守低档放行（design D2，不阻断派发）。总开关
                # agents.scale_precheck.enabled 关闭时预检返回 "disabled"，
                # 两档动作均不执行（回到预检上线前行为）。
                scale, tier = self._fast_track_scale_precheck(spec_name)
                if tier == "full":
                    # 降级完整模式：改写 .spec.yaml mode → full + 状态回滚 ready
                    # + 重新入队 implementer；本次不启动 fast-track run、不递增预算。
                    # （fix-fasttrack-recovery-resume D4）此处早退于续做判定**之前**，
                    # MUST NOT 新增任何锚点写入/清除动作——branch/implementer_run 与
                    # _recovery_resume 标记原样留给随后的 implementer 派发消费（其
                    # 分支本就会正确消费续做标记）。
                    self._downgrade_fast_track_scale(spec_name, scale)
                    return
                # higher 档写标记；其余档位仅在**存量标记存在**时清除——否则
                # 「改版后重算降档」或「开关关闭」时旧 higher 标记会继续抬高
                # extension 上限（liveness 只按标记值判定，不重算规模）。无标记
                # 的常态路径不写键，避免 STATE.md 堆积无意义的 null 行。
                try:
                    _prev_tier = (
                        self._pm.state_machine.read_one(spec_name) or {}
                    ).get("_fast_track_scale_tier")
                    if tier == "higher":
                        self._pm.state_machine.update_spec(
                            spec_name, {"_fast_track_scale_tier": "higher"}
                        )
                    elif _prev_tier:
                        self._pm.state_machine.update_spec(
                            spec_name, {"_fast_track_scale_tier": None}
                        )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"fast-track 规模档位标记写入失败 '{spec_name}'（非阻塞）: {e}",
                    )
                self._pm._increment_impl_run_budget_used(spec_name)
                # ── 中断恢复保留续做（interrupt-recovery-preserve D4/D5）──
                # 本段与下方 implementer 分支的 _recovery_resume 消费序列**同源**
                # （interrupt-recovery-preserve D4/D5 / fix-recovery-branch-anchor D1）；
                # 两处结构改动 MUST 同步（见 implementer 分支的反向引用注释）。
                # recovery 保留的 spec（_recovery_resume 标记 + 保留分支）：在既有
                # 分支的 worktree 内 resume 续做（claude --resume 断点续跑），
                # 而非从零新建分支。载体三态经 wm.resolve_resume_site
                # （is_available 单源）解析：在场原地 / 缺失重建 / 不可用降级
                # 为普通全新派发。标记一次性消费：派发后清空，防后续 full_scan
                # 反复尝试续做。清锚点 MUST 在续做判定**之后**、仅 resume_wt
                # is None 时执行（续做命中时旧锚点正是本轮要使用的保留分支）。
                # [fenix-ignore:25c99379be14] 重复已由「MUST 同步」注释钉住、recovery 形参差异为 fast-track D6 有意设计；清锚点半段两处分支数量（单条件合并一次更新 vs 三段独立条件更新）、异常路径（try/except 吞异常 vs 不捕获向上传播）与字段集（implementer 独有 task-gate 计数清零）均不同，lane 参数无法在行为逐条等价前提下确定性表达，提取风险大于收益。
                wm = self._pm.agent_runner.worktree_manager
                resume_wt = None
                dispatch_entry = self._pm.state_machine.read_one(spec_name) or {}
                resume_branch = (
                    dispatch_entry.get("branch") if dispatch_entry.get("_recovery_resume") else None
                )
                if resume_branch:
                    site = wm.resolve_resume_site(spec_name, resume_branch)
                    if site[0] is not None:
                        resume_wt = site[0]
                    else:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Resume site unavailable for '{spec_name}' "
                            f"(branch '{resume_branch}') — degrade to fresh dispatch",
                        )
                if dispatch_entry.get("_recovery_resume"):
                    self._pm.state_machine.update_spec(spec_name, {"_recovery_resume": None})
                if resume_wt is not None:
                    self._pm.logger.info(
                        "pm_engine",
                        f"Resume dispatch for '{spec_name}' on preserved branch "
                        f"'{resume_branch}' (worktree {resume_wt})",
                    )
                    # 继承痕迹登记（prompt 注入恢复续做说明，interrupt-recovery-preserve
                    # 2.3 / fix-fasttrack-recovery-resume 3.2c）。recovery=True 携带
                    # 恢复来源标记——_active_reuse 同时被 _take_reusable_worktree /
                    # 跨 attempt 复用写入，无来源判据会把「曾因 daemon 重启被中断」
                    # 的错误归因注入每次普通重派轮（design D6）。
                    try:
                        wm.mark_reused(spec_name, resume_wt, resume_branch or "", recovery=True)
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"mark_reused for resume '{spec_name}' failed（非阻塞）: {e}",
                        )
                # ── 新轮次派发前清除旧锚点（fix-recovery-branch-anchor D1）──
                # 仅**未命中续做**（resume_wt is None：无标记 / 载体解析降级 /
                # 零提交）的全新派发才清除。fast-track 车道同 implementer 语义：
                # spec 可能经 repair lane（_run_repair_worker 为 fast-track spec
                # 同样写 branch/标记）或 fallback 留下陈旧 branch/implementer_run，
                # 新一轮在飞期间不得被恢复链当作可保留锚点。注意：续做命中时
                # MUST NOT 执行本段——不清除正是 state_machine 保全的可续做锚点
                # 能存活到派发当刻的前提（fix-fasttrack-recovery-resume 事故实证，
                # 2026-09-18：无条件清除使恢复保全的分支被就地抹除）。陈旧
                # _repair_awaiting_remerge 续做命中时保持原值交由后续流程处置。
                # _fast_track_scale_tier 不属「本轮锚点」，写入保持原位不动。
                if resume_wt is None:
                    try:
                        if (
                            dispatch_entry.get("branch")
                            or dispatch_entry.get("implementer_run")
                            or dispatch_entry.get("_repair_awaiting_remerge")
                        ):
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "branch": None,
                                    "implementer_run": None,
                                    "_repair_awaiting_remerge": False,
                                },
                            )
                            self._pm.logger.info(
                                "pm_engine",
                                f"新轮次派发清除旧锚点 '{spec_name}': "
                                f"branch={dispatch_entry.get('branch')}, "
                                f"implementer_run={dispatch_entry.get('implementer_run')}",
                            )
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"fast-track 新轮次清除旧锚点失败 '{spec_name}'" f"（非阻塞）: {e}",
                        )
                self._run_fast_track_worker(spec_name, pre_wt_path=resume_wt)

            elif agent_type == "implementer":
                # add-fail-counter-budget D2：实现 run 启动即递增预算计数并持久化
                # （跨重启有效）。已启动的 run 即使随后触发预算闸门也会照常跑完 merge
                # （沉没成本不浪费），闸门只阻止「新一轮」自动重派。
                self._pm._increment_impl_run_budget_used(spec_name)
                wm = self._pm.agent_runner.worktree_manager
                # 派发前把 spec 目录提交进主树（fix-merge-back-deadlock 根因修复）：
                # 消除「spec 在主树 untracked + 分支 commit 同名路径」导致的 merge-back 冲突。
                # [fenix-ignore:913ea6eef2d3] 前提不成立：ensure_spec_committed 全函数体被内部
                # try/except 兜底（git 锁=returncode!=0 → return False；OSError/TimeoutExpired
                # → WARNING + return False，见 lifecycle.py），裸调不会抛异常中止派发、
                # 不进 _rollback_failed_dispatch、不消耗死亡 run 豁免重派，与 fast-track
                # 车道实际失败语义一致（其 try/except 对这类失败同为不可达死代码）。
                wm.ensure_spec_committed(spec_name)
                # ── 中断恢复保留续做（interrupt-recovery-preserve D4/D5）──
                # recovery 保留的 spec（_recovery_resume 标记 + 保留分支）：在既有
                # 分支的 worktree 内 resume 续做（claude --resume 断点续跑），
                # 而非从零新建分支。载体三态经 wm.resolve_resume_site
                # （is_available 单源）解析：在场原地 / 缺失重建 / 不可用降级
                # 为普通全新派发。标记一次性消费：派发后清空，防后续 full_scan
                # 反复尝试续做。
                # （fix-fasttrack-recovery-resume 1.4 反向引用）本段消费序列与
                # 上方 fast-track 分支的续做判定段同源——两处结构改动 MUST 同步，
                # 见 fast-track 分支的对照注释。
                resume_wt = None
                dispatch_entry = self._pm.state_machine.read_one(spec_name) or {}
                resume_branch = (
                    dispatch_entry.get("branch") if dispatch_entry.get("_recovery_resume") else None
                )
                if resume_branch:
                    site = wm.resolve_resume_site(spec_name, resume_branch)
                    if site[0] is not None:
                        resume_wt = site[0]
                    else:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Resume site unavailable for '{spec_name}' "
                            f"(branch '{resume_branch}') — degrade to fresh dispatch",
                        )
                if dispatch_entry.get("_recovery_resume"):
                    self._pm.state_machine.update_spec(spec_name, {"_recovery_resume": None})
                if resume_wt is not None:
                    self._pm.logger.info(
                        "pm_engine",
                        f"Resume dispatch for '{spec_name}' on preserved branch "
                        f"'{resume_branch}' (worktree {resume_wt})",
                    )
                    # 继承痕迹登记（prompt 注入恢复续做说明，interrupt-recovery-preserve
                    # 2.3 / fix-fasttrack-recovery-resume 3.2c）。recovery=True 携带
                    # 恢复来源标记，与 fast-track 分支同源段对齐——_active_reuse
                    # 同时被 _take_reusable_worktree / 跨 attempt 复用写入，无来源
                    # 判据会把「曾因 daemon 重启被中断」的错误归因注入每次普通重派轮
                    # （design D6）。
                    try:
                        wm.mark_reused(spec_name, resume_wt, resume_branch or "", recovery=True)
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"mark_reused for resume '{spec_name}' failed（非阻塞）: {e}",
                        )
                # ── 新轮次派发前清除上一轮锚点（fix-recovery-branch-anchor D1）──
                # 非 _recovery_resume 续做的全新派发：旧的 branch/implementer_run
                # 锚点来自上一轮已放弃的 run，若不清除，_recovery_preserve_spec
                # 第一层（STATE.branch）会在下一轮在飞期间压过本轮载体，导致
                # daemon 重启时保留并续做陈旧分支、整轮丢弃当前在飞成果。
                if resume_wt is None:
                    old_branch = dispatch_entry.get("branch")
                    old_impl_run = dispatch_entry.get("implementer_run")
                    if old_branch or old_impl_run:
                        self._pm.state_machine.update_spec(
                            spec_name, {"branch": None, "implementer_run": None}
                        )
                        self._pm.logger.info(
                            "pm_engine",
                            f"新轮次派发清除旧锚点 '{spec_name}': "
                            f"branch={old_branch}, "
                            f"implementer_run={old_impl_run}",
                        )
                    # 陈旧「待 re-merge」标记同步失效（fix-recovery-branch-anchor
                    # D3）：上一轮失败链若曾写 _repair_awaiting_remerge，新一轮
                    # 在飞期间重启不得对尚未完工的新分支执行 re-merge。
                    if dispatch_entry.get("_repair_awaiting_remerge"):
                        self._pm.state_machine.update_spec(
                            spec_name, {"_repair_awaiting_remerge": False}
                        )
                    # 全新派发清零 task-gate 拒绝计数（改进①）：只卡第一次的计数
                    # 只应反映「同一轮被连续拒回」；全新 implementing 轮次（含
                    # 上轮已降级放行后的再派发）从零开始，避免陈旧计数误降级。
                    # （TASK_GATE_REJECTIONS_FIELD 已模块顶部导入，删除此处的
                    # 冗余函数内 import——code-review item 3218887178b8/35c865a3a00f）
                    prev_gate_rejections = self._parse_int_field(
                        dispatch_entry, TASK_GATE_REJECTIONS_FIELD, 0
                    )
                    if prev_gate_rejections > 0:
                        self._pm.state_machine.update_spec(
                            spec_name, {TASK_GATE_REJECTIONS_FIELD: 0}
                        )
                # ── 派发时落可信基线快照（add-declaration-relocation-protocol D3）──
                # 把当前**主树**声明集合快照到 .fenix/verify-progress/<spec>/
                # declaration-baseline.json（worktree 之外，实现 Agent 路径不写入），
                # 作为收工守卫收缩防护（check_declaration_shrinkage）的独立参照系。
                # 写入异常仅 WARNING 不阻塞派发（该轮收缩防护降级保守，见 2.4）。
                try:
                    from core.deliverables import snapshot_declaration_baseline

                    snapshot_declaration_baseline(
                        spec_name,
                        f"dispatch-{int(time.time())}",
                        self._pm.project_root,
                    )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"基线快照落盘失败 '{spec_name}'（仅 WARNING 不阻塞派发）: {e}",
                    )
                # 主树 stash 已收拢进 merge_back_from_branch 的 guard 原子段
                # （fix-autostash-orphans）：锁内 stash→merge→pop，不再依赖
                # 派发前 stash + 成功路径 pop 的长窗口配对（曾致 7 次改动滞留 stash）。
                result = self._pm.agent_runner.run_implementer(spec_name, pre_wt_path=resume_wt)
                # Read .fenix-run-result.json (worktree first, project root fallback)
                # to determine true status — file is more authoritative than
                # process exit code for semantic success/error.
                impl_result = self._pm._read_implementer_result(spec_name)
                impl_status = None
                impl_error = None
                if impl_result:
                    impl_status = impl_result.get("status")
                    if impl_status == "error":
                        impl_error = impl_result.get("error") or result.error
                    elif impl_status == "partial":
                        # fix-impl-tasks-completion-gate D6：partial 是「诚实申报未完成」
                        # 的合法终态——is_success 为假、MUST NOT 进入 implemented。
                        # 失败归因 MUST 非空且由 unfinished 清单与缺口 id 构成，MUST NOT
                        # 沿用为 None 的 result.error（成功进程 error=None，沿用会产出
                        # 「失败但无归因」的空壳处置，违背 admin 处置非空壳约定）。
                        # 归因文案同时是重派 prompt 的缺口注入来源。
                        impl_error = self._pm._partial_attribution(spec_name, impl_result, result)
                    elif impl_status != "success":
                        impl_error = result.error
                is_success = result.success and (impl_status is None or impl_status == "success")
                # ── 诚实退出收敛（unattainable，2026-09-16 改进② 补齐收敛路径）──
                # 实现者以 partial 收工且**缺口全部 ⊆ unattainable 申报**时，不该
                # 判失败重派：剩余任务客观上不可由 agent 完成（人工运维门控——需
                # 用户亲手重启 daemon / 审批 / 外部资源），重派 N 轮只会重复同一
                # 终局。修正前该豁免只接在 verified→done 门（engine._task_completion_
                # blocker），partial 在收敛路径一律 is_success=False → 无限重派烧预算
                # （2026-09-16 fix-dashboard-read-path-performance 实测：3 轮原地重试 +
                # 多次全新重派，$4.4，spec 在 implementing 悬置 43 分钟直至 admin 唤起）。
                # 部分未申报的缺口仍按失败处置（防 partial 洗白），走既有重试通道。
                honest_exit_gap: list = []
                if impl_status == "partial":
                    honest_exit_gap = self._honest_exit_gap(self._pm, spec_name, impl_result)
                if result.success and impl_status == "partial" and honest_exit_gap:
                    # 诚实退出收敛：不按失败重派，转正常成功收口（后续通用
                    # is_success 路径会写 impl-result 快照、过交付物/relint 门、
                    # merge-back 并 enqueue verifier）。人工待办告警与
                    # engine._task_completion_blocker 的诚实退出分支同文案，
                    # 使 /fenix-approve 环节可见「哪些任务交给了人工」。
                    self._pm.logger.warning(
                        "pm_engine",
                        f"诚实退出收敛 '{spec_name}'：partial 缺口全部 ⊆ unattainable "
                        f"申报 {honest_exit_gap} —— 不重派，按成功收口转验证",
                    )
                    impl_error = None
                    is_success = True
                    try:
                        self._pm._note_unattainable_todos(
                            spec_name, impl_result, honest_exit_gap)
                    except Exception as e:  # noqa: BLE001 — 非阻塞
                        self._pm.logger.debug(
                            "pm_engine",
                            f"unattainable 待办告警写入失败（不阻断收敛）: {e}",
                        )
                # ── success + unattainable 申报告警（fix-success-unattainable-alert-gap D1）──
                # success 收工 + 合法 unattainable 申报此前静默：车道告警消费点以
                # partial 为前提，申报只能等 verified→done 门禁拦截时才被动暴露
                # （fix-spawn-attribution-hardening 事故）。此处申报非空即写同一
                # impl_unattainable_tasks 告警，description 传拦截语境——该形态下
                # 门禁按 D4 fail-closed 拦截不放行，既有「门禁已放行」默认文案失实。
                # 与上方 partial 收敛分支以 impl_status 互斥，不重复告警；
                # 告警写失败仅 debug，不阻断收口。
                if result.success and impl_status == "success" and not honest_exit_gap:
                    try:
                        from core.run_task_track import (
                            declared_unattainable as _declared_unattainable,
                        )
                        declared = _declared_unattainable(impl_result or {})
                        if declared:
                            self._pm._note_unattainable_todos(
                                spec_name, impl_result, declared,
                                description=(
                                    f"实现者以 success 收工并诚实申报 "
                                    f"{len(declared)} 个任务无法由 agent 完成，"
                                    f"verified→done 门禁将拦截待人工裁决——"
                                    f"这些任务需人工完成/确认"
                                ),
                            )
                    except Exception as e:  # noqa: BLE001 — 非阻塞
                        self._pm.logger.debug(
                            "pm_engine",
                            f"unattainable 申报告警写入失败（不阻断收口）: {e}",
                        )
                final_error = impl_error or result.error

                # ── 结构化诊断写入（fix-run-hang-amplification 2.3）──
                # run 终结时把终态类型 + 归因 + 已定性结论 + 已提交进度写入
                # spec 级 _impl_diagnosis 字段，供重派 attempt 继承（不再从零
                # 重复探测同一阻塞）。任何异常不阻塞主流程（诊断是附加物）。
                try:
                    self._record_impl_diagnosis(spec_name, result, impl_result, final_error)
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"记录实现诊断失败 '{spec_name}'（非阻塞）: {e}",
                    )

                # ── 零变更成功哨（2026-08-28）─────────────────────────
                # 实现器宣称成功但分支零新提交且全程零 Edit/Write 工具调用
                # ＝ 疑似输出截断/空转（CLI 把截断包装成 result/success + exit 0，
                # is_error 三闸失明）。不合并、不推进状态，按失败重派；
                # 连续 3 次零变更 → blocked 交人工。
                if is_success and self._pm._implementer_zero_change(spec_name, result):
                    # ── 验证确认型 no-op 放行（2026-09-11 add-web-ui 事故原地修）──
                    # admin 把 env-blocked spec 复位 ready 而实现分支已 merge 进
                    # main 时，agent 验证确认「全部绿、无需改动」报成功是唯一正确
                    # 行为，被本哨误判空转 → 重派第二轮重蹈覆辙（$1.42 + 重建
                    # $1.30）。哨兵触发后先跑交付物守卫：交付物齐备 = 合法确认
                    # 完成，走正常成功收口（implemented → verifier）；
                    # 缺件仍按空转重派。守卫方法内自带无声明 spec 跳过。
                    # （分支零提交时 rev-list main..branch == 0 ⟺ 分支已并入 main，
                    # 无需另查 merge-base。）
                    if not self._pm._deliverable_gate_missing(spec_name, result):
                        self._pm.logger.warning(
                            "pm_engine",
                            f"零变更哨·确认型 no-op '{spec_name}' — 交付物齐备且分支"
                            f"零提交（已并入 main），走成功收口（不重派）"
                            f"run={result.run_id}",
                        )
                        # 守卫放行出口复发计数清零（code-review item
                        # da89fb23a969）：确认型 no-op 成功收口同属「SPEC 退出
                        # 本形态（守卫放行）」出口（_writeback_recur_bump
                        # docstring 不变量），旧 _writeback_recur_streak 不带进
                        # 后续 episode。清零写自带非阻塞 try/except。
                        self._writeback_recur_reset(spec_name)
                        # fix-observability-gaps 2.2：零变更哨成功收口，run context 可标注
                        # 收口前 ready 态兜底（code-review item 78ceeef7f56c）：与
                        # _finalize_merge_success 同口径（evo-spec-concurrency-
                        # flight-guard D3）——run 在飞期间评审收尾竞态把 status 回退
                        # 为 ready 时，先补记合法转移 ready→implementing 再推进
                        # implemented；否则 ready→implemented 被拒后仍会写
                        # implementer_run 并入队 verifier（status=ready 不满足
                        # (implemented, testing) 永不派发）。
                        # 兜底调用守卫（code-review item 5b05ff0b64a6）：
                        # _merge_ready_fallback 内部裸做 read_one 与 transition
                        # （engine.py，只读参照勿改），瞬时 OSError 裸调穿出到
                        # worker 外层 except 会把本轮成功收口转
                        # _rollback_failed_dispatch 误回滚重派（8a0aae40bbf3
                        # 自述要防的同型危险面）——同函数后续 update_spec/入队
                        # 均已逐点包裹，唯此段与 _finalize_merge_success 收口段
                        # 漏包。失败记审计后继续 transition 收口（status 确为
                        # ready 且兜底未生效时 ready→implemented 被拒，走下方
                        # 既有「保留计数与 error 现场」早退），MUST NOT 回落
                        # 通用回滚。
                        try:
                            self._pm._merge_ready_fallback(
                                spec_name,
                                result.run_id,
                                "implementer",
                                getattr(result, "branch", None),
                            )
                        except Exception as e:  # noqa: BLE001 —— 兜底 IO 失败不放大处置
                            self._pm.logger.warning(
                                "pm_engine",
                                f"确认型 no-op ready 态兜底失败 '{spec_name}'"
                                f"（继续 transition 收口，交收口重试/审计）: "
                                f"{type(e).__name__}: {e}",
                            )
                        # transition 返回值校验（code-review item
                        # de738e0aadd7，对齐 _finalize_merge_success 的
                        # f3a8a1249ede 同型收口）：_merge_ready_fallback 补记与
                        # implemented 转移之间存在窗口，并发写者（评审收尾竞态/
                        # admin 处置/freeze_for_human）可能已把 spec 推进/冻结
                        # （非法转移返回 False）。失败时保留计数与 error 原样
                        # 早退——否则 error 被覆写为 None（冻结 error 内嵌
                        # 「原状态 X」供 parse_orig_status 解冻还原的锚点被抹掉）、
                        # _zero_change_attempts 清零，且排入一条 status 不满足
                        # (implemented, testing) 前置、永不派发的 verifier 条目。
                        # transition IO 守卫（code-review item cb39ae314f8d，
                        # 与 _finalize_merge_success 兄弟站点同款 5b05ff0b64a6
                        # 包裹）：transition 是真实 STATE 文件 IO，瞬时 OSError
                        # 裸调穿出 worker 外层 except 会把本轮成功收口转通用
                        # 回滚误回滚重派。失败走既有「保留计数与 error 现场」
                        # 早退（与下方返回 False 路径同款处置），MUST NOT 放大。
                        try:
                            implemented_transitioned = self._pm.state_machine.transition(
                                spec_name, "implemented",
                                trigger_run_id=result.run_id,
                                agent_type="implementer", channel="auto",
                            )
                        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
                            self._pm.logger.warning(
                                "pm_engine",
                                f"确认型 no-op 收口 transition 到 implemented "
                                f"IO 失败 '{spec_name}'，保留计数与 error 现场"
                                f"待收口重试/审计: {type(e).__name__}: {e}",
                            )
                            return
                        if not implemented_transitioned:
                            self._pm.logger.warning(
                                "pm_engine",
                                f"确认型 no-op 收口但 transition 到 implemented "
                                f"失败（并发写者已推进/冻结），保留计数与 error "
                                f"现场待收口重试/审计: {spec_name}",
                            )
                            return
                        # 成功清账写盘守卫（code-review item c996c1f81a0c，对齐
                        # _finalize_merge_success 成功清账段 e9377c18ee85 同款
                        # 包裹）：确认型 no-op 收口的清零写（清 error / 计数、
                        # 落 implementer_run）是成功清账 IO 写点，裸调瞬时异常
                        # 沿 worker 外层 except 逃逸会跳过下方 impl-result 快照
                        # 与共享结果文件清理（残留共享文件恰是清理序列注释自述
                        # 要防的「被后续无新结果文件的死亡 run 误采信」）并落入
                        # 通用回滚。失败记审计后继续本分支收尾（快照/清理/入队
                        # 照常），MUST NOT 放大。
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "implementer_run": result.run_id,
                                    "error": None,
                                    "_zero_change_attempts": 0,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 清账 IO 失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"确认型 no-op 清账写盘异常 '{spec_name}'（已 "
                                f"implemented，继续快照/清理/入队，交恢复/周期"
                                f"通道接手）: {type(e).__name__}: {e}",
                            )
                        # （code-review item 85495e15ab27）确认型 no-op 分支同样落
                        # impl-result 快照（与 fast_track.py 确认型 no-op 同分支对齐）：
                        # 本分支 transition implemented 后直接入队 verifier，不经下方
                        # 通用成功路径的快照写点——快照缺失时 verified→done 门禁
                        # _task_completion_blocker 规则 3 在「共享结果文件已被其它
                        # spec 成功覆盖 + tasks.md 有未勾数字任务 + implementer_run
                        # 在场」组合下 fail-closed 误拦，spec 滞留 verified 需人工
                        # 解锁。写失败仅 WARNING 不阻塞（fail-open，与通用路径同口径）。
                        if impl_result is not None:
                            try:
                                self._pm._write_impl_result_snapshot(
                                    spec_name, impl_result
                                )
                            except Exception as e:
                                self._pm.logger.warning(
                                    "pm_engine",
                                    f"确认型 no-op impl-result 快照写入失败 "
                                    f"'{spec_name}'（非阻塞）: {e}",
                                )
                            # 快照后即清理共享结果文件（对齐 fast-track 确认型
                            # no-op 分支与本文件通用成功路径的「快照后清理」序列）：
                            # 本分支已消费共享文件，残留可致后续无新结果文件的
                            # 死亡 run 被读侧误采信旧结果。删除失败不阻塞（同口径）。
                            self._pm._cleanup_shared_result_file(spec_name)
                        # verifier 入队写点守卫（code-review item c996c1f81a0c，
                        # 对齐 _finalize_merge_success 67a4576e66d5 同款包裹）：
                        # 优先级读取已在 _get_spec_priority 内单点收口
                        # （item 10e127178964：read_one 失败回缺省 5 不外抛
                        # STATE IO），本包裹为纵深防御——入队链其余异常仍会沿
                        # worker 外层 except 逃逸，已 implemented 的 spec 丢失
                        # verifier 续做锚点（入队是本分支关键续做点，不入队则
                        # 条目 status 前置不满足、永不派发）。失败仅 WARNING
                        # 留痕，交 full_scan 周期兜底。
                        try:
                            self._enqueue_front(spec_name, "verifier")
                        except Exception as e:  # noqa: BLE001 —— 入队失败不放大处置
                            self._pm.logger.warning(
                                "pm_engine",
                                f"确认型 no-op verifier 入队失败 '{spec_name}'"
                                f"（等 full_scan 周期兜底）: "
                                f"{type(e).__name__}: {e}",
                            )
                        return
                    # 读侧守卫（code-review item de82b1cb7b15，走
                    # _read_spec_entry_safe 单一落点）：read_one 真实文件 IO
                    # 裸调瞬时抛错沿 worker 外层 except 转
                    # _rollback_failed_dispatch 会跳过下方零变更哨分类，
                    # MUST NOT 放大。
                    spec_entry = self._read_spec_entry_safe(spec_name, "零变更哨")
                    # _zero_change_attempts 锁内原子递增（code-review item
                    # 8eb2f7b9e6ad）：取写后值参与零变更哨阈值
                    # （ZERO_CHANGE_BREAKER_ATTEMPTS）判定与 error 文案，
                    # 下方 update_spec / freeze_for_human 不再并写该字段（对齐
                    # _retry_count 同型站点收口形态，防并发写回互相覆盖丢增量）
                    # ——原两段式「读 → 算 +1 → 绝对写回」读与写分处两次 STATE 锁
                    # 临界区，与 merge-only 重试定时器/WIP 周期消费者并发进入同一
                    # spec 时可丢一次递增，零变更哨冻结转人工晚一轮触发。
                    # 记账失败不阻塞失败分类（code-review item d708ce0288a8，
                    # 对齐 _handle_merge_back_real_failure 对 _merge_streak 的
                    # 941b22736836 同款守卫）：bump_counters 是真实文件 IO，
                    # 裸调异常沿 worker 外层 except 逃逸会整体跳过下方零变更
                    # 三连冻结分类、落入 _rollback_failed_dispatch 通用重派
                    # ——恰是本闸门要遏制的重派，MUST NOT 放大。递增未落盘时
                    # 按读取侧旧值+1 内存继续参与阈值判定与 error 文案。
                    try:
                        attempts = self._pm.state_machine.bump_counters(
                            spec_name, {"_zero_change_attempts": 1}
                        ).get("_zero_change_attempts", 0)
                    except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                        # 读侧兜底/WARNING 模板统一走 _bump_fallback_count
                        # （code-review item 87b65fe8c1fd，守卫单一落点）
                        attempts = self._bump_fallback_count(
                            spec_name, "_zero_change_attempts", e,
                            entry=spec_entry, warn_label="零变更计数",
                        )
                    # fix-zero-change-blindspot：区分「真空转」与「有工作未提交」。
                    # cleanup 前取证的 worktree_dirty 非空 = agent 确实动过文件
                    # （如用 Bash 写文件而非 Edit/Write），只是没 commit——不是空转，
                    # 重派文案须指导 commit，避免把真实工作当空转误报。
                    dirty = list(getattr(result, "worktree_dirty", None) or [])
                    if dirty:
                        err_note = (
                            f"实现器报成功但分支零提交，worktree 有 "
                            f"{len(dirty)} 个未提交修改（清单见日志）——不是空转；"
                            f"重派时务必用 git commit 提交改动后再报完成"
                        )
                        self._pm.logger.warning(
                            "pm_engine",
                            f"零变更哨·未提交工作 '{spec_name}': {dirty[:10]}",
                        )
                    else:
                        err_note = (
                            "实现器零变更报成功（疑似输出截断/空转）— " "不合并不推进，重派实现"
                        )
                    updates: dict = {
                        "status": "ready",
                        "error": err_note + f"（第 {attempts} 次）",
                        # _zero_change_attempts 已由上方 bump_counters 原子递增落盘，
                        # 不再并写（防并发写回互相覆盖丢增量）
                    }
                    if attempts >= ZERO_CHANGE_BREAKER_ATTEMPTS:
                        # fix-blocked-freeze-classification 3.1 同型收敛（code-review
                        # item 912ea4592630）：连续失败交人工收敛到 freeze_for_human
                        # 单一入口（frozen + 人工升级告警成对写入），与本文件同因
                        # 熔断 / 重试耗尽分支及 repair_lane._fallback_after_repair
                        # 同口径——原裸 status=blocked 既无 frozen 标记也无成对
                        # 告警，admin_monitor 的 blocked_stuck 豁免判据一条不占，
                        # 冷却期满会被按 stuck 自动召唤 admin run。error 内嵌
                        # 「原状态 X」供 parse_orig_status 解冻还原。
                        orig_status = spec_entry.get("status") or "implementing"
                        # 冻结收尾守卫（code-review item d708ce0288a8，对齐
                        # repair_lane e8f1fac9cbc8「freeze_for_human 裸调抛错会
                        # 从失败收尾路径再冒出」同型）：IO 瞬时异常沿 worker 外层
                        # except 逃逸会跳过三连冻结分类、落入通用重派回滚。失败
                        # 记审计后放弃本分支收尾（不重派、不翻转状态，等恢复
                        # 通道/周期消费者接手），MUST NOT 放大。
                        try:
                            self._pm.state_machine.freeze_for_human(
                                spec_name,
                                error=(
                                    f"原状态 {orig_status} · 实现器连续 {attempts} 次"
                                    f"零变更报成功 — 已冻结转人工，需人工检查任务书/"
                                    f"上下文/网关稳定性"
                                ),
                                signal_type="redispatch_loop_detected",
                                severity="major",
                                description=(
                                    f"'{spec_name}' 连续 {attempts} 次零变更报成功"
                                    f"（疑似输出截断/空转），自动重派终止——已冻结"
                                    f"转人工处置"
                                ),
                                evidence=(
                                    f"spec={spec_name}; zero_change_attempts={attempts}; "
                                    f"run={result.run_id}"
                                ),
                                recommended_action=(
                                    "检查任务书/上下文/网关稳定性；处置后解冻"
                                    "（unfreeze_spec 自动清零计数）可重新获得自动"
                                    "修复机会"
                                ),
                                alert_callback=self._pm._send_human_escalation_alert,
                                extra_updates={
                                    # _zero_change_attempts 已由上方 bump_counters 原子
                                    # 递增落盘，不再并写（防并发写回互相覆盖丢增量）
                                    "tester_run": None,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                            # 留痕统一走 _log_freeze_for_human_failure（code-
                            # review item ad24a537a716，守卫单一落点）
                            self._log_freeze_for_human_failure(
                                spec_name, e, warn_label="零变更三连",
                            )
                            return
                    else:
                        # 状态写守卫（code-review item be172509602e，对齐上方
                        # freeze 分支「冻结 IO 失败不放大处置」同型）：update_spec
                        # 裸调 IO 瞬时异常沿 worker 外层 except 逃逸会落入
                        # _rollback_failed_dispatch（此时 status 仍 implementing
                        # → 预算豁免回退 + 误导性 _last_dispatch_error 覆盖本
                        # 分支 error 文案，零变更哨分类语义丢失），MUST NOT
                        # 放大。失败记审计后放弃本分支收尾（不重派、不翻转
                        # 状态，交由恢复/周期通道接手）；重派入队一并纳入守卫。
                        # 终态 error 写盘前冻结复查（code-review item
                        # 9eccfb685eed，见 _error_write_frozen_recheck，对齐
                        # fast_track 同族站点）：已冻结即放弃 ready 写与重派
                        # 入队，冻结现场（error「原状态 X」还原锚点）保留待
                        # 人工解冻。
                        if self._error_write_frozen_recheck(
                            spec_name, "零变更哨 ready 降级"
                        ):
                            return
                        try:
                            self._pm.state_machine.update_spec(spec_name, updates)
                            self._enqueue_front(spec_name, "implementer")
                        except Exception as e:  # noqa: BLE001 —— 状态写/入队失败不放大处置
                            self._log_state_write_failure(
                                spec_name, e, warn_label="零变更哨",
                            )
                            return
                    self._pm.logger.error(
                        "pm_engine",
                        f"零变更成功哨触发 '{spec_name}'（第 {attempts} 次）— "
                        f"run={result.run_id}",
                    )
                    return

                # ── 交付物存在性守卫（add-implementer-deliverable-gate，D1/D3）──
                # 实现器宣称成功，但 SPEC 声明的核心交付物可能未真正落地
                # （v2-config-page 事故：agent 报成功但 config.json 未创建，0/11 验证全败）。
                # 在 merge 之前做纯文件系统存在性校验（校验基准为实现分支提交，
                # worktree 已在 run_implementer 内清理，仅分支留存），缺件则不合并、
                # 不推进状态，按失败重派并带精准缺件清单；连续 3 次封顶 → blocked 升级告警。
                if is_success:
                    missing = self._pm._deliverable_gate_missing(spec_name, result)
                    if missing:
                        # ── dispute 裁决通道（add-project-description 事故治理）──
                        # 实现 run 对缺件提出 deliverable-dispute 异议时不自动重派
                        # （误判场景重派必然同因失败，纯烧钱），blocked 交人工裁决。
                        # 质疑不得自动放行（防 agent 绕守卫），必须第三方裁决。
                        disputed = self._pm._disputed_deliverables(impl_result, missing)
                        # 机械预分类是否已全清放行（proceed）——True 时下方
                        # 短路 LLM 终审（code-review item 98b789430350）。
                        preclassified_proceed = False
                        if disputed:
                            # ── 争议分支漂移笔误机械对齐（evo-deliverable-declaration-drift-align）──
                            # 实现 run 已对缺件提出 deliverable-dispute 异议时，先试
                            # 漂移机械对齐（design D1/D2）：声明路径在主树与分支 HEAD
                            # 均缺 + git 历史命中（拆包/改名漂移特征）→ _locate_drift_target
                            # 候选定位，分支改动集合内包目录唯一候选且分支 HEAD 真实
                            # 存在 → 机械改写生效声明 + 审计 + 提交 + 守卫重跑全清 →
                            # 放行 merge（不 blocked）；零/多候选或任一环节异常 → fail-open
                            # 回退既有 blocked 待人工通道（与 _preclassify_stale 互斥：
                            # 异议形态不进入 _adjudicate_deliverable_missing，stale 通道
                            # 不可达——本轮三次 blocked 事故正落在这一段）。
                            drift_result = self._pm._preclassify_drift(
                                spec_name, result, impl_result, disputed, missing
                            )
                            if drift_result.get("action") == "fallback":
                                # 漂移通道 fail-open → 走既有孤儿预分类（deliverable-
                                # dispute-orphan-preclassify）：按 kind 分化的孤儿判定
                                # （声明残留：任务清单零出现 + 源码面 git grep 零引用）
                                # → 机械删除声明 + 审计 + 重跑守卫对账，spec 不 blocked；
                                # 非孤儿 → 维持 blocked 待人工。两类预分类按「历史命中
                                # 与否」天然分流（孤儿=零历史命中，漂移=历史命中），
                                # 同一轮同一 spec 只会被一条通道改写声明。
                                orphan_result = self._pm._preclassify_orphan(
                                    spec_name, result, impl_result, disputed, missing
                                )
                            else:
                                # proceed / continue → 复用孤儿通道同构的后续处理
                                orphan_result = drift_result
                            if orphan_result.get("action") == "proceed":
                                # 机械对齐/删除后守卫重跑全清 → 放行 merge（不 blocked）
                                self._pm.logger.warning(
                                    "pm_engine",
                                    f"交付物守卫缺件争议机械预分类全清 '{spec_name}' — "
                                    f"声明已机械处置，放行 merge run={result.run_id}",
                                )
                                # code-review item 98b789430350：预分类 proceed 即
                                # 守卫重跑全清、声明已机械处置（预分类器已置
                                # implementing/error=None），契约是「放行 merge
                                # （不 blocked）/不派 judge run」——须短路下方 LLM
                                # 终审：继续派 dispute-judge 会让 spec 先被置
                                # blocked「LLM 终审进行中」再白烧一轮 judge run，
                                # 与放行日志自相矛盾（adjudication.py 对 proceed
                                # 均立即 return 短路）。此处不直接 return：后续
                                # relint 复检/impl-result 快照/merge 收尾仍须照常
                                # 执行，仅跳过终审调用。
                                preclassified_proceed = True
                            elif orphan_result.get("action") == "continue":
                                # 仍有缺件 → 以重跑后的 remaining 续走既有后续（design
                                # 续走契约第 4 点）：剩余项仍带 dispute 异议 → blocked 待
                                # 人工；无异议项 → 交下方既有 _adjudicate_deliverable_missing
                                # LLM 终审，不得因「已判过一批」就整段跳过。
                                still_disputed = orphan_result.get(
                                    "remaining_disputed", []
                                )
                                if still_disputed:
                                    disp_q = "、".join(still_disputed)
                                    updates: dict = {
                                        "status": "blocked",
                                        "tester_run": None,
                                        "error": (
                                            f"交付物守卫缺件 [{disp_q}]，但实现 run 对其"
                                            f"提出 deliverable-dispute 异议（依据见该 run"
                                            f"的 .fenix-run-result.json findings 与旧分支"
                                            f"成果）— 已 blocked 待人工裁决，不自动重派"
                                        ),
                                    }
                                    # 状态写守卫（code-review item be172509602e，
                                    # 对齐同函数 freeze 分支「冻结 IO 失败不放大
                                    # 处置」同型）：update_spec 裸调 IO 瞬时异常
                                    # 沿 worker 外层 except 逃逸会落入
                                    # _rollback_failed_dispatch（此时 status 仍
                                    # implementing → 预算豁免回退 + 误导性
                                    # _last_dispatch_error 覆盖本分支异议裁决
                                    # error 文案），MUST NOT 放大。失败记审计后
                                    # 放弃本分支收尾（不翻转状态，交由恢复/周期
                                    # 通道接手）。
                                    try:
                                        self._pm.state_machine.update_spec(spec_name, updates)
                                    except Exception as e:  # noqa: BLE001 —— 状态写失败不放大处置
                                        self._log_state_write_failure(
                                            spec_name, e, warn_label="缺件异议裁决",
                                        )
                                        return
                                    self._pm.logger.error(
                                        "pm_engine",
                                        f"交付物守卫缺件异议 '{spec_name}'（{disp_q}）— "
                                        f"blocked 待裁决，不重派 run={result.run_id}",
                                    )
                                    return
                                # 剩余缺件均无异议 → 落入下方既有 LLM 终审通道
                                missing = orphan_result.get(
                                    "remaining_missing", missing
                                )
                            else:
                                # fallback（无孤儿可删 / 判定/删除/提交/重跑异常）→
                                # 全量回退既有 blocked 待人工路径（fail-open）
                                disp_q = "、".join(disputed)
                                updates: dict = {
                                    "status": "blocked",
                                    "tester_run": None,
                                    "error": (
                                        f"交付物守卫缺件 [{disp_q}]，但实现 run 对其提出 "
                                        f"deliverable-dispute 异议（依据见该 run 的 "
                                        f".fenix-run-result.json findings 与旧分支成果）"
                                        f"— 已 blocked 待人工裁决，不自动重派"
                                    ),
                                }
                                # 状态写守卫（code-review item be172509602e，对齐
                                # 同函数 freeze 分支「冻结 IO 失败不放大处置」同型）：
                                # update_spec 裸调 IO 瞬时异常沿 worker 外层 except
                                # 逃逸会落入 _rollback_failed_dispatch（此时 status
                                # 仍 implementing → 预算豁免回退 + 误导性
                                # _last_dispatch_error 覆盖本分支异议裁决 error
                                # 文案），MUST NOT 放大。失败记审计后放弃本分支
                                # 收尾（不翻转状态，交由恢复/周期通道接手）。
                                try:
                                    self._pm.state_machine.update_spec(spec_name, updates)
                                except Exception as e:  # noqa: BLE001 —— 状态写失败不放大处置
                                    self._log_state_write_failure(
                                        spec_name, e, warn_label="缺件异议裁决",
                                    )
                                    return
                                self._pm.logger.error(
                                    "pm_engine",
                                    f"交付物守卫缺件异议 '{spec_name}'（{disp_q}）— "
                                    f"blocked 待裁决，不重派 run={result.run_id}",
                                )
                                return
                        # ── 缺件 LLM 终审与裁决机械执行（add-deliverable-declaration-triage）──
                        # 判缺件后不再直接打回/重派：先派 dispute-judge- run 语义终审
                        # （机械规则拦不住的声明 vs 现实矛盾由 LLM 裁决）。终审期间
                        # spec 置 blocked（error 含 run id 与「LLM 终审进行中」）阻断
                        # 轮询重派竞态（D5）。裁决机械执行（D4）：
                        #   typo → tasks.md 声明 path 修正 → 重跑守卫对账（4.4 防洗白）
                        #            → 通过则放行 merge；
                        #   reference → 声明软化（转软校验）；
                        #   missing → 既有打回/重派路径（带精准缺件清单）；
                        #   unclear → 既有 deliverable-dispute blocked 人工裁决话术。
                        if not preclassified_proceed:
                            # 机械预分类 proceed（守卫重跑全清放行）短路终审
                            # （code-review item 98b789430350）：不再派 judge
                            # run，直接续走下方 merge 收尾；其余形态照常派
                            # 单轮 dispute-judge run 消费裁决。
                            adjudication = self._pm._adjudicate_deliverable_missing(
                                spec_name, result, impl_result, missing
                            )
                            if adjudication.get("action") != "proceed":
                                return

                    # 守卫放行出口复发计数清零（code-review item da89fb23a969）：
                    # 缺件空清单（未进裁决链）与裁决放行（action=proceed）都从
                    # if missing 块落到这里。_writeback_recur_bump docstring
                    # 「SPEC 退出本形态（守卫放行）即清零」不变量此前只覆盖裁决
                    # 链内放行（_all_clear_proceed / typo 复检通过），正常派发
                    # 守卫通过不进裁决链、旧 streak 跨 episode 滞留续计（解冻后
                    # 首轮同路径 bump 即再熔断）。清零写自带非阻塞 try/except
                    # （裁决放行路径 _all_clear_proceed 已清过一次，此处幂等
                    # 零写盘）。
                    self._writeback_recur_reset(spec_name)

                # ── tasks.md 收口复检门禁（add-tasksmd-relint-gate）──────────────
                # 2026-09-11 add-impl-terminal-nocommit-gate 事故：implementer 用 sed
                # 勾选 tasks.md 把任务行写成 `^- [x] 1.1 …`，分组完好任务行全灭，晋升
                # lint（立项期跑一次）穿透、收口期零校验 → dashboard 任务清单空白。
                # 此处为 merge 前事后复检：以实现分支 HEAD 的 tasks.md 为基准（merge 前
                # 主树版本 = 立项旧版本，读分支才反映中途编辑），违规 → 不合并不推进，
                # 走失败重派 + error 写违规明细与修正处方。读取失败/异常 → fail-open。
                if is_success:
                    try:
                        relint = self._pm._tasks_md_relint_from_branch(
                            spec_name, getattr(result, "branch", None)
                        )
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"tasks.md relint 执行异常（fail-open）'{spec_name}': {e}",
                        )
                        relint = []
                    if relint:
                        self._redispatch_tasks_relint(
                            spec_name,
                            relint,
                            run_id=getattr(result, "run_id", "") or "",
                            # fix-relint-redispatch-legacy 1.3：full 车道此处持有
                            # result（用于上方 _tasks_md_relint_from_branch），把分支
                            # 线索传入处置函数以登记仅分支遗产（branch 为空则跳过）。
                            branch=getattr(result, "branch", None),
                        )
                        return

                if is_success:
                    # ── impl-result per-spec 快照（fix-verified-gate-evidence-race D1）──
                    # implementer 成功即把已解析的结果 dict 原样原子快照到
                    # .fenix/verify-progress/<spec>/impl-result.json，供 verified→done
                    # 门禁 _task_completion_blocker 读取——门禁证据不再依赖跨 spec
                    # 共享文件 .fenix/.fenix-run-result.json（2026-09-07 事故：共享文件
                    # 被其它 spec 成功覆盖 → 门禁「无法证伪即放行」静默放行带未勾任务的
                    # spec）。快照写失败仅 WARNING 不阻塞（fail-open，门禁 fail-closed
                    # 兜底）；重派后新成功原子覆盖旧快照（幂等）。
                    # fast-track 车道同语义，写点在 _run_fast_track_flow 的 merge
                    # 成功收口处（2026-09-10 add-planready-artifact-gate 实证 fast-track
                    # 滞留 verified 同样存在跨 spec 覆盖窗口）。
                    if impl_result is not None:
                        try:
                            self._pm._write_impl_result_snapshot(spec_name, impl_result)
                        except Exception as e:
                            self._pm.logger.warning(
                                "pm_engine",
                                f"impl-result 快照写入失败 '{spec_name}'（非阻塞）: {e}",
                            )
                        # 消费后清理共享结果文件（D4，fast-track 车道同语义写点在
                        # _run_fast_track_flow）：本次采信消费 + 快照落盘之后删除
                        # 主树共享文件，仅当 stamp 严格匹配本 spec 时删除。删除失败
                        # 仅 WARNING 不阻塞（fail-open，残留由 stamp 严格校验兜底）。
                        self._pm._cleanup_shared_result_file(spec_name)
                    # 计数对账（fix-budget-counting-semantics D3）：守卫放行/merge
                    # 收工后回读 used 与正常收工 run 数比对，偏差记 WARNING。
                    # 对账 IO 守卫（code-review item d13158ea4d42，对齐上方
                    # impl-result 快照写点与下方锚点写点「瞬时 IO 失败 MUST NOT
                    # 放大」同款包裹口径）：对账内部为 runs 目录扫描与锁内条件
                    # 写等真实文件 IO（read_one 可抛 OSError），裸穿出会沿
                    # worker 外层 except 落入 _rollback_failed_dispatch——把已
                    # 通过零变更哨/交付物守卫/relint 复检的成功轮次降级 ready
                    # 重派，白烧一轮实现 run 且落误导性 _last_dispatch_error。
                    # 失败仅 WARNING 留痕（预算对账失败不放大处置，交下一轮
                    # 对账收敛）后继续 merge 收尾。
                    try:
                        self._pm._reconcile_impl_budget(spec_name)
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"预算计数对账失败 '{spec_name}'（非阻塞，不放大"
                            f"处置，交下一轮对账收敛）: {e}",
                        )
                    # ── 锚点提前落盘（fix-recovery-branch-anchor D1）─────────
                    # implementer run 终态成功后、merge 预演与 merge-back 之前，
                    # 把 branch/implementer_run 写入 STATE——使恢复链在「已实现未合并」
                    # 窗口内可命中本轮分支，避免 daemon 重启后清空重写。
                    # 写入点定序在全部 merge 前置闸门之后（零变更哨/交付物守卫/
                    # tasks.md 收口复检），确保只有真正通过所有闸门的成功 run 才
                    # 留下锚点；早退路径（status: ready/blocked）进入下一轮全新
                    # 派发，不残留本轮锚点。
                    # ── 锚点清除见 _run_agent_worker 入口（tasks 1.5）──────
                    if result.branch:
                        # add-impl-ocr-parallel-lane（任务 4.1）：ocr join 指纹的
                        # base 分量在本点捕获（全部 merge 前置闸门之后、merge-back
                        # 之前）——merge 后 merge-base(main, branch) 恒为 branch
                        # head（空 diff），base MUST 在 merge 前取。随锚点同批
                        # 持久化，重启窗口内恢复链仍可按当前指纹重跑车道。
                        # 捕获失败置 None（车道启动时回退 merge-base 语义，见
                        # _start_impl_ocr_lane 调用点）。
                        _ocr_base = None
                        if self._impl_ocr_enabled():
                            _ocr_base = self._git_merge_base_main(result.branch)
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "branch": result.branch,
                                    "implementer_run": result.run_id,
                                    "_ocr_base_commit": _ocr_base,
                                },
                            )
                            self._pm.logger.info(
                                "pm_engine",
                                f"锚点已提前落盘 '{spec_name}': "
                                f"branch={result.branch}, "
                                f"implementer_run={result.run_id}",
                            )
                        except Exception as e:
                            self._pm.logger.warning(
                                "pm_engine",
                                f"锚点写入失败 '{spec_name}'（非阻塞）: {e}",
                            )
                    # Merge worktree branch back into main tree before advancing state.
                    # worktree 已被 agent_runner 清理，但分支仍保留（success 路径不删分支），
                    # 所以用分支名直接 merge。
                    if impl_status != "partial" and not result.branch:
                        # （code-review item e45c71cbcd2c）防御「success 蕴含 branch
                        # 非空」契约：runner 成功路径的分支名取自
                        # worktree_manager.get_branch_name（Optional[str]——daemon
                        # 重启后内存映射重建缺项等场景可返回 None）。branch 为空时
                        # 下方 merge_ok 默认 True 且 if result.branch: 跳过合并，将经
                        # _finalize_merge_success(branch=None) 伪推进 implemented 并
                        # 入队 verifier——实现成果未合入 main 且 worktree 已被清理；
                        # 三个下游检查点对该形态全部放行（_implementer_zero_change
                        # 对 branch 空直接返回 False 不判定、_deliverable_gate_missing
                        # 对 branch 空保守放行、relint fail-open），成果静默丢失。
                        # 对齐 fast-track 车道同款守卫（item 69fe26c88579）：直接判
                        # 失败走重派，禁止无 branch 的伪合并收口——无真实 merge 失败
                        # 可归因，不经 fingerprint/breaker/repair 记账，也不触同因
                        # 重派 streak（作用域边界同通用失败分支 3.3b 约定）；
                        # worktree 已被 runner 清理，无可保留现场。
                        # 豁免 impl_status == "partial"（诚实退出收敛，定向重试轮
                        # 回归修复）：run-result 自报 partial + 缺口全部 ⊆
                        # unattainable 时上方已按成功收口，该契约形态本就允许
                        # branch 缺失（「run 已收工、worktree 已清理」下收尾只推进
                        # 状态并入队 verifier，无合并动作——
                        # test_honest_exit_convergence 钉住，fix-dashboard-read-path-
                        # performance 实测事故的收敛出口）。守卫只盯伪 success
                        # （自报 success / 无结果文件），不拦自报 partial 的合法缺支。
                        contract_err = (
                            "merge skipped（success 但 branch 为空，违反「success "
                            "蕴含 branch 非空」契约）：实现成果未经合并，按 merge "
                            "失败重派"
                        )
                        # agents.max_retries 归一收敛三车道单一读取器（code-review
                        # item 8b26fd7980ce，与通用失败分支同源）：None 判空/非法值
                        # 回退缺省 3；**无 max(...,1) 下限**——0=不自动重试是合法
                        # 语义（fast_track 既有注释口径），原下限使 full 车道同键
                        # 行为与 fast-track/repair 分裂。统一口径见
                        # repair_lane._max_retries。
                        max_r = _max_retries(self._pm)
                        # _retry_count 锁内原子递增（写后值不再并入 update_spec，
                        # 对齐 _handle_merge_back_real_failure 防并发写回丢增量）。
                        # 本出口重派同样受 agents.max_retries 封顶（对齐 fast-track
                        # item a7395837fcbb）：持续性「success 但 branch 为空」若只
                        # 递增重派会无限烧实现 run 预算——达阈冻结转人工，不再自动
                        # 重派。
                        # 记账失败不阻塞失败分类（code-review item d708ce0288a8，
                        # 对齐零变更哨 bump_counters 的 941b22736836 同款守卫）：
                        # bump_counters 是真实文件 IO，裸调异常沿 worker 外层
                        # except 逃逸会整体跳过本分支的重试耗尽冻结分类、落入
                        # _rollback_failed_dispatch 通用重派——恰是本闸门要遏制
                        # 的重派，MUST NOT 放大。递增未落盘时按读取侧旧值+1
                        # 内存继续参与阈值判定与 error 文案（对齐
                        # repair_lane._fallback_after_repair 读侧兜底，读侧也
                        # 失败则按 0 继续收尾，熔断晚一轮触发不丢账）。
                        try:
                            retries = self._pm.state_machine.bump_counters(
                                spec_name, {"_retry_count": 1}
                            ).get("_retry_count", 0)
                        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                            # 本分支手头无 read_one 快照 → entry 缺省走
                            # _bump_fallback_count 的重新 read_one 形态，读侧
                            # 也失败按 0 继续分类（原两段 try 语义等价；
                            # code-review item 87b65fe8c1fd）
                            retries = self._bump_fallback_count(
                                spec_name, "_retry_count", e,
                                warn_label="契约违反重试",
                            )
                        if retries >= max_r:
                            # 读侧守卫（code-review item de82b1cb7b15，走
                            # _read_spec_entry_safe 单一落点）：本分支手头无
                            # read_one 快照，裸调瞬时抛错沿 worker 外层 except
                            # 转 _rollback_failed_dispatch 会跳过重试耗尽冻结
                            # 分类，MUST NOT 放大。
                            spec_entry = self._read_spec_entry_safe(
                                spec_name, "契约违反重试耗尽"
                            )
                            fp = self._pm._redispatch_cause_fingerprint(contract_err)
                            orig_status = spec_entry.get("status") or "implementing"
                            # 冻结收尾守卫（code-review item d708ce0288a8，对齐
                            # repair_lane e8f1fac9cbc8 与本文件零变更哨同款）：
                            # freeze_for_human 裸调 IO 瞬时异常沿 worker 外层
                            # except 逃逸会跳过重试耗尽冻结、落入通用重派回滚。
                            # 失败 logger.error 记审计后放弃本分支收尾（finally
                            # 照常释放槽位，交由恢复/周期通道接手），MUST NOT
                            # 放大。
                            try:
                                self._pm.state_machine.freeze_for_human(
                                    spec_name,
                                    error=(
                                        f"原状态 {orig_status} · 重试耗尽"
                                        f"（{freeze_counter_note(retries, max_r)}，指纹 {fp}）：{contract_err}"
                                    ),
                                    signal_type="redispatch_loop_detected",
                                    severity="major",
                                    description=(
                                        f"'{spec_name}' 契约违反（success 但 branch 为空）"
                                        f"连续重试 {max_r} 轮已达上限（max_retries），"
                                        f"自动重试终止——已冻结转人工处置"
                                    ),
                                    evidence=(
                                        f"spec={spec_name}; retries={retries}; "
                                        f"max_retries={max_r}; fp={fp}; "
                                        f"final_error={contract_err}"
                                    ),
                                    recommended_action=(
                                        "检查 runner 成功但分支名缺失的根因；处置后解冻"
                                        "（unfreeze_spec 自动清零计数）可重新获得自动"
                                        "修复机会"
                                    ),
                                    alert_callback=self._pm._send_human_escalation_alert,
                                )
                            except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                                self._log_freeze_for_human_failure(
                                    spec_name, e, warn_label="契约违反重试耗尽",
                                )
                                return
                            self._pm.logger.error(
                                "pm_engine",
                                f"All retries exhausted for '{spec_name}' — "
                                f"冻结转人工，不再重派（{retries}/{max_r}，fp={fp}）",
                            )
                        else:
                            # 状态写守卫（code-review item be172509602e，对齐上方
                            # freeze 分支「冻结 IO 失败不放大处置」同型）：update_spec
                            # 裸调 IO 瞬时异常沿 worker 外层 except 逃逸会落入
                            # _rollback_failed_dispatch（此时 status 仍 implementing
                            # → 预算豁免回退 + 误导性 _last_dispatch_error 覆盖本
                            # 分支契约违反分类 error 文案），MUST NOT 放大。失败
                            # 记审计后放弃本分支收尾（不重派、不翻转状态，交由
                            # 恢复/周期通道接手）；重派入队一并纳入守卫。
                            # 终态 error 写盘前冻结复查（code-review item
                            # 9eccfb685eed，见 _error_write_frozen_recheck，
                            # 对齐 fast_track 同族站点）：已冻结即放弃 ready 写
                            # 与重派入队，冻结现场保留待人工解冻。
                            if self._error_write_frozen_recheck(
                                spec_name, "契约违反 ready 降级"
                            ):
                                return
                            try:
                                self._pm.state_machine.update_spec(
                                    spec_name,
                                    {
                                        "status": "ready",
                                        "error": contract_err,
                                    },
                                )
                                self._enqueue_front(spec_name, "implementer")
                            except Exception as e:  # noqa: BLE001 —— 状态写/入队失败不放大处置
                                self._log_state_write_failure(
                                    spec_name, e, warn_label="契约违反重派",
                                )
                                return
                            self._pm.logger.error(
                                "pm_engine",
                                f"merge-back skipped for '{spec_name}': "
                                f"{contract_err}",
                            )
                        return
                    merge_ok = True
                    merge_error = ""
                    merge_info = None
                    conflict_files = []
                    if result.branch:
                        merge_info = wm.merge_back_from_branch(result.branch)
                        # 宽容解包（code-review item e65cd69b0a9e，对齐
                        # fast_track 63fb789caafd / repair_lane cc4c2006632f
                        # 同款口径）：生产形态 MergeConflictInfo 带 __iter__
                        # 可解包，契约外形态（测试替身/不可迭代对象）裸解包抛
                        # TypeError，沿 worker 外层 except 转
                        # _rollback_failed_dispatch 通用回滚，且截断下方
                        # rehearsed / wip_gate_blocked / spec_dir_inflight
                        # 结构化旁路（getattr 消费）；宽容后可达结构化旁路。
                        try:
                            merge_ok, merge_error = merge_info
                        except (TypeError, ValueError):
                            merge_ok = bool(getattr(merge_info, "success", False))
                            merge_error = (
                                getattr(merge_info, "error", "") or str(merge_info)
                            )
                        # guard 段内 pop 冲突自愈丢弃的用户改动清单（admin 告警用）。
                        # getattr 守卫（code-review item 8a0aae40bbf3，与
                        # _retry_merge_back_only 消费点同型收口）：该属性是
                        # WorktreeManager 生命周期中的后设属性（仅 stash pop
                        # 实际发生冲突的时序后才保证可见），旧实例/替身实现
                        # 裸读抛 AttributeError 会沿外层 except 把一轮已成功
                        # 合入 main 的 merge 误回滚重派。
                        conflict_files = list(
                            getattr(wm, "last_stash_pop_conflicts", []) or []
                        )

                    if not merge_ok:
                        # ── 预演语义冲突直通 repair（add-merge-tree-rehearsal D2）──
                        # merge-tree 预演在主树零污染点检出语义冲突（rehearsed=True）：
                        # 未发生真合并，熔断语义上「merge 失败」并不成立——不经
                        # _merge_fp/_merge_streak 记账、不做 ready 降级，spec 保持
                        # in-flight 直接派 repair agent 在实现分支内把 main 合入解决。
                        # 轮次上限（_repair_round）超限时回退现行 fallback 重派兜底。
                        if getattr(merge_info, "rehearsed", False):
                            self._direct_rehearsed_to_repair(
                                spec_name, merge_info, result.branch, merge_error
                            )
                            return
                        # ── WIP 重叠闸门阻塞旁路（evo-merge-back-wip-overlap-gate D3）──
                        # 阻塞是「前置拦截」而非「merge 失败」：主树未被
                        # stash/merge/pop 触碰（worktree_manager 在闸门命中且策略为
                        # block 时直接返回 wip_gate_blocked=True，主树零污染），
                        # 原样走熔断记账会把同一指纹连续累计到阈值冻结 spec
                        # （比现状更差）。对照 rehearsed=True 同类豁免：不经
                        # _merge_fp/_merge_streak 记账、不做 ready 降级、不进
                        # repair 通道，spec 保持 in-flight，仅直发告警等待人工
                        # 处置主树 WIP（提交或 stash 重叠改动后重新放行）。
                        if getattr(merge_info, "wip_gate_blocked", False):
                            self._report_mergeback_wip_overlap(
                                spec_name, merge_info, result.branch, merge_error
                            )
                            return
                        # ── 可重试 merge-back 失败分类（evo-merge-back-spec-dir-inflight-guard D2）──
                        # 插点（task 0.2 固化）：rehearsed（上方早退）→
                        # wip_gate_blocked（上方早退）→ **本分类** → 指纹熔断记账。
                        # 可重试（主树脏 / spec 目录在飞编辑 / 锁冲突）时保留已成功
                        # 分支与产物、仅重试合并（不重派实现 run）；判不准 fail-open
                        # 回既有指纹熔断通道（D2 假阴性方向：真实失败被无限重试）。
                        if self._handle_retryable_mergeback_failure(
                            spec_name, merge_info, merge_error, result.branch
                        ):
                            return
                        # merge 失败：指纹熔断（fix-fenix-token-waste）。
                        # 同一错误指纹连续失败 ≥ 阈值 → spec 进入 blocked 停止自动重试，
                        # 避免「根因不消除 → 全量重跑 → 再败」的无限烧钱循环。
                        # （实现体提取为 _handle_merge_back_real_failure，供 merge-only
                        # 重试点复用同一判定基准——evo-merge-back-spec-dir-inflight-guard D2）
                        self._handle_merge_back_real_failure(
                            spec_name, merge_info, merge_error, result.branch
                        )
                    else:
                        # stash 恢复已在 merge_back_from_branch 的 guard 段内完成
                        # （fix-autostash-orphans），此处只推进状态。
                        # （实现体提取为 _finalize_merge_success，供 merge-only
                        # 重试点复用同一收口逻辑——evo-merge-back-spec-dir-inflight-guard D2）
                        self._finalize_merge_success(
                            spec_name,
                            result.run_id,
                            getattr(result, "branch", None) or None,
                            merge_info,
                            conflict_files,
                        )
                else:
                    # ── 冻结终止 hold-state（add-freeze-stop-inflight-agents 3.1）──
                    # 被冻结终止的 run（frozen_terminated=True）：独立保持分支，
                    # 在 cancelled 分支之前判定（spec 级高于 run 级）。只写
                    # _frozen_hold 标记 + error、不翻转 status（保持 blocked）、
                    # 不动 _retry_count/_merge_fp/_merge_streak、不入队重派、
                    # 不豁免预算（区别于死亡 run 豁免）。解冻后经 _frozen_hold
                    # + 保留分支续做。
                    # 判定用 `is True`（修复验证轮 BUG：MagicMock 替身自动
                    # 生成 truthy 属性，裸布尔会误判；生产结果为显式 bool）。
                    if getattr(result, "frozen_terminated", False) is True:
                        ft_err = getattr(result, "error", None) or final_error or ""
                        frozen_err = (
                            f"run 因 spec 冻结被终止（进度已保全，解冻后续做）"
                            f"{': ' + ft_err if ft_err else ''}"
                        )
                        self._pm.logger.warning(
                            "pm_engine",
                            f"run 因 spec 冻结被终止 '{spec_name}' — "
                            f"_frozen_hold，不重试/不重派: {frozen_err}",
                        )
                        # hold-state 写点守卫（code-review item 96d043640103，
                        # 对齐 repair_lane 同族冻结 hold-state 写点的
                        # 3005bf766ee5 既有守卫范式）：mark_frozen_hold 是真实
                        # STATE IO（flock + read/write），裸调若瞬时抛错会沿
                        # worker 外层 except 被兜底成 _rollback_failed_dispatch
                        # ——implementing → ready 清字段重派，本分支「不重试/
                        # 不重派、不入队重派」的 hold-state 契约被放大成通用
                        # 回滚。失败仅 WARNING 留痕并早退（保留冻结现场，
                        # 不落入回滚重派）。
                        try:
                            self._pm.state_machine.mark_frozen_hold(
                                spec_name, frozen_err)
                        except Exception as fz_e:  # noqa: BLE001 —— 写失败不放大为重派
                            self._pm.logger.warning(
                                "pm_engine",
                                f"冻结 hold-state 写入失败 '{spec_name}'"
                                f"（保留冻结现场早退，不落入回滚重派）: "
                                f"{type(fz_e).__name__}: {fz_e}",
                            )
                        return
                    # ── 人工取消 hold-state（add-run-cancel D4）──────
                    # 被取消的 run（cancelled=True）：只更新 error 字段（含
                    # 「run 被人工取消」与 reason），不翻转 status、不动
                    # _retry_count/_merge_fp/_merge_streak、不入队重派。
                    # 后续重排完全交给既有机制（stuck 检测/恢复扫描）或
                    # 管理员人工操作（freeze 等）。判定口径与上方
                    # frozen_terminated 一致用 `is True`（防 MagicMock 替身
                    # 自动生成 truthy 属性误判）。
                    if getattr(result, "cancelled", False) is True:
                        cancelled_err = (
                            f"run 被人工取消：{final_error}" if final_error else "run 被人工取消"
                        )
                        self._pm.logger.warning(
                            "pm_engine",
                            f"run 被人工取消 '{spec_name}' — hold-state，"
                            f"不重试/不重派: {cancelled_err}",
                        )
                        # hold-state 写点守卫（code-review item 96d043640103，
                        # 对齐 repair_lane 同族取消 hold-state 写点的
                        # 3005bf766ee5 既有守卫范式）：update_spec 是真实 STATE
                        # IO（flock + read/write），裸调若瞬时抛错会沿 worker
                        # 外层 except 被兜底成 _rollback_failed_dispatch——取消
                        # 场景 spec 仍 implementing，回滚的 ready 写前状态复查
                        # 会放行，覆写 error 并重派新 run，用户取消意图与
                        # _cancelled_hold 标记丢失。失败仅 WARNING 留痕并早退
                        # （保留取消现场，不落入回滚重派）。
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "error": cancelled_err,
                                    # 取消保持持久标记（fix-cancel-holdstate-recovery D1）：
                                    # 随 STATE.md 存活，重启恢复/监测链路据此跳过该 spec。
                                    "_cancelled_hold": True,
                                },
                            )
                        except Exception as cc_e:  # noqa: BLE001 —— 写失败不放大为重派
                            self._pm.logger.warning(
                                "pm_engine",
                                f"取消 hold-state 写入失败 '{spec_name}'"
                                f"（保留取消现场早退，不落入回滚重派）: "
                                f"{type(cc_e).__name__}: {cc_e}",
                            )
                        return
                    # ── 死亡 run 豁免（fix-budget-counting-semantics D1）──────
                    # 无收工结果产出（.fenix-run-result.json 缺失）＝ run 异常
                    # 死亡（进程消失/零输出/网关链路耗尽）：回退本次启动的计数。
                    # 有收工结果的正常失败（impl_status=error）不豁免——既有
                    # 「正常失败仍计数」语义不变。
                    # fix-run-hang-amplification D2：run_reason 传入豁免判据，
                    # 监督超时/被判停滞而杀（extension budget exhausted / stagnant）
                    # 不豁免——确实消耗了整份预算。
                    if impl_status is None:
                        # 隔离（code-review item 6c566aab43e8，与 rollback.py
                        # _rollback_failed_dispatch 同名调用点同款）：豁免是
                        # **尽力而为的记账**（写状态文件，锁/IO 可能失败），若它
                        # 自己抛异常，控制流会直接跳到外层 except 转
                        # _rollback_failed_dispatch，下方 provider 熔断保持原状 /
                        # [provider-transient] 延迟重派 / 模型链不可用 / 同因熔断
                        # 与重试计数四段终态分类全部被跳过（_retry_count 不递增、
                        # transient 不排程），失败被降格为通用回滚。故必须独立
                        # try/except，豁免失败仅 WARNING、按未生效继续走失败分类链。
                        # exempt_applied 标记：审计日志须携带豁免是否实际生效，
                        # 否则记账失败时对账会把未生效的豁免当作已豁免。
                        # 结果判定（code-review item 1bc73e2352db，对齐
                        # rollback.py _rollback_failed_dispatch 同名调用点的
                        # 963d40154301 修复形态）：_exempt_dead_run_budget 对
                        # 拒绝/幂等跳过/记账异常三条未生效路径均**静默 return
                        # 指纹**、不抛异常，仅凭本处 except 判不出未生效——
                        # 原先无条件置 True 会把 refused/跳过误记为已豁免。
                        # 改按返回指纹是否 "applied" 置标记，指纹原样附进审计行。
                        exempt_applied = False
                        exempt_result = None
                        try:
                            exempt_result = self._pm._exempt_dead_run_budget(
                                spec_name,
                                f"no run-result file (error={str(final_error)[:80]})",
                                run_reason=str(final_error) if final_error else None,
                            )
                            exempt_applied = exempt_result == "applied"
                        except Exception as exempt_exc:  # noqa: BLE001 —— 记账失败不阻塞失败分类
                            self._pm.logger.warning(
                                "pm_engine",
                                f"budget exempt failed for '{spec_name}'（按未豁免"
                                f"继续失败分类）: {type(exempt_exc).__name__}: "
                                f"{exempt_exc}",
                            )
                        # 审计日志：可审计豁免判定（spec、终态、原因、是否豁免）
                        self._pm.logger.info(
                            "pm_engine",
                            f"budget_exempt_audit: spec={spec_name}, "
                            f"impl_status=None, exempt_applied={exempt_applied}, "
                            f"exempt_result={exempt_result}, "
                            f"final_error={str(final_error)[:120]}, "
                            f"run_reason={str(final_error)[:80] if final_error else ''}",
                        )
                        # A4 归因三型分立 + result_missing 取证
                        # （fix-spawn-attribution-hardening 3.2）：结果文件缺失
                        # 时归因附 run 转录 stderr 尾窗（截尾 2KB；v0.1.1 实测
                        # stderr_tail 空串取证断链的修复面——摘要缺位回读转录）。
                        # 分类判据 final_error 不改写（指纹/标记路由不被取证
                        # 文本污染），归因以结构化记录行落盘供排障回查。
                        try:
                            _rm_attr = result_missing_attribution(
                                final_error,
                                getattr(result, "stderr_tail", "") or "",
                                run_file=latest_transcript_for_run(
                                    Path(self._pm.project_root) / ".fenix" / "runs",
                                    str(getattr(result, "run_id", "") or ""),
                                ),
                            )
                            self._pm.logger.info(
                                "pm_engine",
                                f"run_failure_attribution: spec={spec_name}, "
                                f"{_rm_attr}",
                            )
                        except Exception as attr_exc:  # noqa: BLE001 —— 归因取证失败不阻断处置
                            self._pm.logger.debug(
                                "pm_engine",
                                f"result_missing 归因取证失败 "
                                f"'{spec_name}'（fail-open）: "
                                f"{type(attr_exc).__name__}: {attr_exc}",
                            )
                    # ── provider 熔断拦截（fix-stashpop-deadlock：provider-fault-fuse） ──
                    # 终态分类单一落点（code-review item c1856fddf96c）：以下
                    # 四段「终态错误分类→处置动作」（provider 熔断 "provider
                    # circuit open" 保持原状 / [provider-transient] 延迟重派 /
                    # MODEL_CHAIN_UNAVAILABLE_MARKER 保持原状 / else 重试计数与
                    # max_r 封顶冻结转人工）的分类判定已收敛到模块级共享纯函数
                    # `_classify_run_terminal_failure`，与 fast_track.py
                    # `_handle_fast_track_failure` 消费同一实现（原 0caca76e37b1
                    # 「MUST 同步」双维护面由单一分类落点消除）；分类判据字符串
                    # 与先后顺序逐段保持等价。各车道特有的处置动作仍保留在各自
                    # 处置段，任一车道新增/修改终态处置分支时 MUST 同步另一车道
                    # 对应段，禁止只改一处；对照定位用方法名/分支语义，勿写裸
                    # 行号。
                    # 熔断期派发失败（error 含 "provider circuit open"）属「provider 故障」，
                    # 不是 spec 自身问题：不计入 _retry_count / _merge_streak、不翻转状态机、
                    # 不创建新 worktree/autostash（design D5）。spec 保持 implementing 原状，
                    # 由冷却结束后的既有轮询/事件机制自然重排；持续过久由 admin_monitor
                    # 按 stuck 规则唤起人工（充值/换模型）。
                    # 子串匹配在分类器内共用 PROVIDER_CIRCUIT_ERROR_MARKER 常量
                    # （code-review item d16a7a20b9f9）：裸字符串在
                    # provider_circuit.py 文案措辞调整时静默失配，熔断 spec 会被
                    # 误当普通失败走重试链而非本分支。
                    terminal_failure = _classify_run_terminal_failure(final_error)
                    if terminal_failure == RUN_TERMINAL_PROVIDER_CIRCUIT:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Provider circuit open for '{spec_name}' — holding state, "
                            f"no retry/state flip: {final_error}",
                        )
                        # 写入 error 供 dashboard/admin 可见，但不翻转状态、不增
                        # retry。error 归因补写守卫（code-review item
                        # d3a787ddcbca，对齐本文件冻结分支「冻结 IO 失败不放大
                        # 处置」守卫口径）：三段终态分类的处置动作（保持原状/
                        # 延迟排程）先于本写点已定，补写仅是归因文案补充——裸调
                        # 瞬时异常沿 worker 外层 except 逃逸会落入
                        # _rollback_failed_dispatch，对本应「保持原状待冷却重排/
                        # admin 接手」的终态追加回滚记账，MUST NOT 放大。失败记
                        # ERROR 审计后继续本分支收尾（终态在场足以被 admin/stuck
                        # 通道接手）。
                        # 终态 error 写盘前冻结复查（code-review item
                        # 9eccfb685eed，见 _error_write_frozen_recheck，对齐
                        # fast_track 同族站点）：已冻结即放弃 error 补写（本分支
                        # 收尾本就保持原状），冻结现场保留待人工解冻。
                        if self._error_write_frozen_recheck(
                            spec_name, "provider 熔断终态"
                        ):
                            return
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "error": final_error,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 归因补写失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"provider 熔断终态 error 补写失败 '{spec_name}'"
                                f"（终态保持原状在场，继续本分支收尾）: "
                                f"{type(e).__name__}: {e}",
                            )
                    elif terminal_failure == RUN_TERMINAL_PROVIDER_TRANSIENT:
                        # fix-provider-transient-backoff（D4）：transient 终态——不走
                        # _retry_count 递增/清零路径，改排程等待后重派（复用
                        # instant_fail_recovery 定时器模式，`transient_redispatch_delay_seconds`
                        # 缺省 600s）。死亡 run 预算豁免行为保持不变。
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Provider transient for '{spec_name}' — scheduling "
                            f"delayed redispatch, no retry/state flip: {final_error}",
                        )
                        # 写入 error 供 dashboard 可见，但不翻转状态（error 归因
                        # 补写守卫同上段，d3a787ddcbca：失败记审计后继续排程收尾）
                        # 终态 error 写盘前冻结复查（code-review item
                        # 9eccfb685eed，见 _error_write_frozen_recheck，对齐
                        # fast_track 同族站点）：已冻结即放弃 error 补写与延迟
                        # 重派排程（不重派），冻结现场保留待人工解冻。
                        if self._error_write_frozen_recheck(
                            spec_name, "provider 瞬断终态"
                        ):
                            return
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "error": final_error,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 归因补写失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"provider transient 终态 error 补写失败 "
                                f"'{spec_name}'（终态保持原状在场，继续延迟"
                                f"重派排程收尾）: {type(e).__name__}: {e}",
                            )
                        self._schedule_transient_recovery(spec_name)
                    elif terminal_failure == RUN_TERMINAL_MODEL_CHAIN:
                        # add-impl-selfcheck-model-probe（2.2）：链尾拒模型 →
                        # 全链模型不可用终态。同因重派必然撞同一拒模型链（确定性
                        # 失败，非瞬态），不排程、不增 retry、不翻转状态机；spec
                        # 原状保持，error 落盘供 dashboard/admin 可见。摘除拒模型
                        # 条目后恢复属人工运维（docs/help/runbooks/12-faq.md）。
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Model chain unavailable for '{spec_name}' — holding "
                            f"state, no redispatch/retry/state flip: {final_error}",
                        )
                        # error 归因补写守卫（d3a787ddcbca，同上两段口径）：失败
                        # 记审计后继续本分支收尾，MUST NOT 穿透回滚
                        # 终态 error 写盘前冻结复查（code-review item
                        # 9eccfb685eed，见 _error_write_frozen_recheck，对齐
                        # fast_track 同族站点）：已冻结即放弃 error 补写（本分支
                        # 收尾本就保持原状不重派），冻结现场保留待人工解冻。
                        if self._error_write_frozen_recheck(
                            spec_name, "模型链不可用终态"
                        ):
                            return
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "error": final_error,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 归因补写失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"模型链不可用终态 error 补写失败 '{spec_name}'"
                                f"（终态保持原状在场，继续本分支收尾）: "
                                f"{type(e).__name__}: {e}",
                            )
                    elif terminal_failure == RUN_TERMINAL_INFRA_DETERMINISTIC:
                        # ── A4 确定性 spawn 缺件一跳终态（fix-spawn-attribution-hardening
                        # D2/Requirement「确定性 spawn 失败分类」）────────────
                        # spawn 阶段 FileNotFoundError（errno 2/3，环境缺件）是
                        # 部署态缺陷：重试无意义、同因重派必然复现——不进重试
                        # 队列（_retry_count 不递增）、不重派（不 _enqueue）、
                        # 不触发同因熔断冻结与 arbiter 升级。预算退款（不消耗
                        # impl_run_budget）经 _exempt_infra_run_budget 既有
                        # infra 补偿通道（幂等锚点 refund_key）。
                        self._pm.logger.warning(
                            "pm_engine",
                            f"Infra-deterministic spawn failure for "
                            f"'{spec_name}' — terminal, budget refunded, "
                            f"no retry/redispatch/arbitration: {final_error}",
                        )
                        # 终态 error 写盘前冻结复查（code-review item
                        # 9eccfb685eed，见 _error_write_frozen_recheck，对齐
                        # fast_track 同族站点「复查先于预算退款」次序）：已冻结
                        # 即放弃 error 补写（预算退款一并跳过），冻结现场保留
                        # 待人工解冻。
                        if self._error_write_frozen_recheck(
                            spec_name, "infra-deterministic 终态"
                        ):
                            return
                        # refunded 为 bool 折算口径（budget.py 契约，item
                        # e536451f92c2）：True 含幂等跳过（该实现 run 早退过款）
                        # 与本次实际退款，二者不可区分（与 _exempt_dead_run_budget
                        # 的指纹审计不同）；False 异常降级未退款。
                        try:
                            refunded = self._pm._exempt_infra_run_budget(
                                spec_name,
                                f"infra-deterministic spawn failure "
                                f"(error={str(final_error)[:80]})",
                                refund_key=str(
                                    getattr(result, "run_id", "") or ""),
                            )
                            self._pm.logger.info(
                                "pm_engine",
                                f"infra-deterministic 预算退款: spec={spec_name}, "
                                f"refunded={refunded}, run_id="
                                f"{getattr(result, 'run_id', '')}",
                            )
                        except Exception as exempt_exc:  # noqa: BLE001 —— 记账失败不阻塞终态
                            self._pm.logger.warning(
                                "pm_engine",
                                f"infra-deterministic 预算退款失败 "
                                f"'{spec_name}'（终态保持，不放大）: "
                                f"{type(exempt_exc).__name__}: {exempt_exc}",
                            )
                        # error 归因补写守卫（d3a787ddcbca，同上三段口径）：
                        # STATE error 带根因 + 修复指引（Requirement 硬性），
                        # 失败记审计后继续本分支收尾，MUST NOT 穿透回滚
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name,
                                {
                                    "error": final_error,
                                },
                            )
                        except Exception as e:  # noqa: BLE001 —— 归因补写失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"infra-deterministic 终态 error 补写失败 "
                                f"'{spec_name}'（终态保持原状在场，继续本分支"
                                f"收尾）: {type(e).__name__}: {e}",
                            )
                    else:
                        # Retry or mark error
                        # code-review item f8c5c67e7eb4：run 在飞期间 spec 可能
                        # 被删——read_one 返回 None 时下方 spec_entry.get /
                        # _parse_int_field 抛 AttributeError，整条失败处置链
                        # 被外层异常兜底接管（同因熔断/重试耗尽逻辑被跳过）。
                        # 与零变更哨 spec_entry 及 _handle_merge_back_real_failure
                        # 的 read_one or {} 站点对齐（对照定位用方法名/分支语义，
                        # 勿写裸行号——本文件自定约定）。
                        # 读侧守卫（code-review item de82b1cb7b15，走
                        # _read_spec_entry_safe 单一落点）：f8c5c67e7eb4 只修了
                        # 返回 None 形态（or {}），抛 OSError 形态此前仍裸调——
                        # flock+read_all 真实文件 IO 瞬时异常沿 worker 外层
                        # except 转 _rollback_failed_dispatch 会跳过同因熔断/
                        # 重试耗尽分类，MUST NOT 放大。
                        spec_entry = self._read_spec_entry_safe(spec_name, "通用失败")
                        # _retry_count 锁内原子递增（code-review item
                        # e0da51239a8d）：取写后值参与 retries >= max_r 判定与
                        # error 文案，else 分支 update_spec 不再并写该字段（对齐
                        # 契约违反分支与本文件 _handle_merge_back_real_failure
                        # 同型收口，防并发写回互相覆盖丢增量）——原两段式
                        # 「读 → 算 +1 → 绝对写回」读与写分处两次 STATE 锁临界
                        # 区，并发交错丢一次递增，max_retries 封顶与重试耗尽冻结
                        # 晚一轮触发。冻结分支不写该字段的既有语义不变。
                        # 记账失败不阻塞失败分类（code-review item d708ce0288a8，
                        # 对齐零变更哨 bump_counters 的 941b22736836 同款守卫）：
                        # 裸调异常沿 worker 外层 except 逃逸会整体跳过下方同因
                        # 熔断/重试耗尽冻结分类、落入 _rollback_failed_dispatch
                        # 通用重派——恰是这些闸门要遏制的重派，MUST NOT 放大。
                        # 递增未落盘时按读取侧旧值+1 内存继续参与阈值判定与
                        # error 文案（_retry_count 不参与同因 streak 阈值判定，
                        # 回退值仅为保住本分支收尾语义完整）。
                        try:
                            retries = self._pm.state_machine.bump_counters(
                                spec_name, {"_retry_count": 1}
                            ).get("_retry_count", 0)
                        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                            retries = self._bump_fallback_count(
                                spec_name, "_retry_count", e,
                                entry=spec_entry, warn_label="通用失败重试",
                            )
                        # agents.max_retries 归一收敛三车道单一读取器（code-review
                        # item 84d793a3ac41 → 8b26fd7980ce 收敛）：字符串配置裸用于
                        # 比较抛 TypeError 中断失败重派处置，非法值回退缺省 3；
                        # **无 max(...,1) 下限**——0=不自动重试是合法语义（fast_track
                        # 既有注释口径），原下限使 full 车道同键行为与
                        # fast-track/repair 分裂。统一口径见 repair_lane._max_retries。
                        max_r = _max_retries(self._pm)
                        # ── 同因重派熔断（fix-redispatch-loop-governance D3/3.3/3.4）──
                        # 现状（事故实证）：retries >= max_r 时清零 _retry_count 后
                        # 照样 _enqueue——「All retries exhausted」只是日志，无限热派。
                        # 本变更让该分支真正终止自动重试：
                        #   1. 同因熔断：对失败归因做归一化指纹（剔除 run_id/时间戳/
                        #      worktree 路径等易变段），连续同指纹达
                        #      agents.max_same_cause_redispatches（缺省 3）阈值 →
                        #      冻结转人工（freeze_for_human），MUST NOT 再 _enqueue；
                        #      指纹变化即重置 streak 为 1。
                        #   2. 重试耗尽：retries 达 max_r → 同样冻结终止（协同 3.3，
                        #      「达上限即冻结」），不再清零重派。
                        # 作用域边界（3.3b）：本 streak 只在**本通用失败重派分支**
                        # 记账——merge 指纹熔断（_merge_fp/_merge_streak）、provider
                        # transient 排程、锁冲突退避、交付物守卫/relint 的
                        # _retry_count 封顶四条通道的失败 MUST NOT 增减它。
                        fp = self._pm._redispatch_cause_fingerprint(final_error)
                        prev_fp = spec_entry.get("_redispatch_cause_fp")
                        # _redispatch_same_cause_streak 走锁内原子递增（bump_counters
                        # 返回写后值参与阈值判定，对齐上方 _retry_count 与
                        # _handle_merge_back_real_failure 对 _merge_streak 的同型收口，
                        # code-review item 2af555993036）：原「_parse_int_field 读 →
                        # 算 +1 → 随 update_spec 绝对写回」两段式读与写分处两次 STATE
                        # 锁临界区，同 spec 双 worker / admin 并发触发时各持相同旧值
                        # 写回、丢一次递增、同因熔断晚一轮触发。指纹是否相同的比较
                        # 保留在读取侧；指纹切换属重置语义（绝对写 1，无丢增量面），
                        # 不 bump、随后续写回落盘（streak_bumped=True 时各分支不再
                        # 并写该字段）。
                        if prev_fp == fp:
                            # 记账失败不阻塞失败分类（code-review item
                            # d708ce0288a8，对齐 _handle_merge_back_real_failure
                            # 对 _merge_streak 的 941b22736836 同款守卫）：递增
                            # 未落盘时按读取侧旧值+1 内存参与阈值判定，
                            # streak_bumped 置 False——下方各出口经既有
                            # not streak_bumped 路径（streak_updates 补绝对写）
                            # 尽力补落盘，同因熔断兜底有界性无损。
                            try:
                                streak = self._pm.state_machine.bump_counters(
                                    spec_name, {"_redispatch_same_cause_streak": 1}
                                ).get("_redispatch_same_cause_streak", 0)
                                streak_bumped = True
                            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                                streak = self._bump_fallback_count(
                                    spec_name, "_redispatch_same_cause_streak", e,
                                    entry=spec_entry, warn_label="同因熔断 streak",
                                )
                                streak_bumped = False
                        else:
                            streak = 1
                            streak_bumped = False
                        from core.config import ConfigLoader as _CL_breaker

                        breaker_threshold = _CL_breaker.get_max_same_cause_redispatches(
                            self._pm.config
                        )
                        orig_status = (spec_entry or {}).get("status") or "implementing"
                        # 各出口对 streak 的并写策略（对齐 _merge_streak 同型收口）：
                        # bump 已原子递增落盘的不再并写（防并发写回互相覆盖丢增量），
                        # 仅指纹切换重置路径经 streak_updates 补绝对写。
                        streak_updates: dict = (
                            {} if streak_bumped else {"_redispatch_same_cause_streak": streak}
                        )
                        if streak >= breaker_threshold:
                            # 同因熔断：冻结转人工（error 内嵌「原状态 X」供
                            # parse_orig_status 解冻还原 + 含指纹/轮数供人工审计）
                            # 冻结收尾守卫（code-review item d708ce0288a8，对齐
                            # repair_lane e8f1fac9cbc8 与本文件零变更哨同款）：
                            # freeze_for_human 裸调 IO 瞬时异常沿 worker 外层
                            # except 逃逸会跳过同因熔断冻结、落入通用重派回滚
                            # ——恰是熔断要遏制的重派，MUST NOT 放大。失败
                            # logger.error 记审计后放弃本分支收尾（finally 照常
                            # 释放槽位，交由恢复/周期通道接手）。
                            try:
                                self._pm.state_machine.freeze_for_human(
                                    spec_name,
                                    error=(
                                        f"原状态 {orig_status} · 同因重派循环（指纹 "
                                        f"{fp}，连续同因 {streak} 轮，累计重派 {retries} "
                                        f"轮，阈值 {breaker_threshold}）："
                                        f"{_clip_failure_text(final_error)}"
                                    ),
                                    signal_type="redispatch_loop_detected",
                                    severity="major",
                                    description=(
                                        f"'{spec_name}' 连续 {streak} 轮以同一归因"
                                        f"（指纹 {fp}）判失败重派，达熔断阈值——已冻结"
                                        f"转人工处置，不再自动重派"
                                    ),
                                    evidence=(
                                        f"spec={spec_name}; fp={fp}; streak={streak}; "
                                        f"retries={retries}; max_retries={max_r}; "
                                        f"final_error={_clip_failure_text(final_error)}"
                                    ),
                                    recommended_action=(
                                        "检查失败根因（缺口/环境/网关）；处置后解冻"
                                        "（unfreeze_spec 自动清零同因计数）可重新获得"
                                        "自动修复机会"
                                    ),
                                    alert_callback=self._pm._send_human_escalation_alert,
                                    # 冻结瞬间持久化最终同因计数（供冻结态审计 /
                                    # 解冻前可读；解冻时统一清零）；bump 已原子递增
                                    # 落盘时不再并写（防并发写回互相覆盖丢增量），
                                    # 仅指纹切换重置路径补绝对写
                                    extra_updates={
                                        "_redispatch_cause_fp": fp,
                                        **streak_updates,
                                    },
                                )
                            except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                                self._log_freeze_for_human_failure(
                                    spec_name, e, warn_label="同因重派熔断",
                                )
                                return
                            self._pm.logger.error(
                                "pm_engine",
                                f"同因重派熔断 '{spec_name}'（fp={fp}，streak="
                                f"{streak}，retries={retries}/{max_r}）— "
                                f"冻结转人工，不再重派",
                            )
                        elif retries >= max_r:
                            # 重试耗尽（3.4）：真正终止自动重试（原清零+重派空转）。
                            # 冻结收尾守卫（code-review item d708ce0288a8，对齐
                            # repair_lane e8f1fac9cbc8 与本文件零变更哨同款）：
                            # 裸调 IO 瞬时异常沿 worker 外层 except 逃逸会跳过
                            # 重试耗尽冻结、落入通用重派回滚（多烧一轮实现
                            # run）。失败 logger.error 记审计后放弃本分支收尾
                            # （finally 照常释放槽位，交由恢复/周期通道接手），
                            # MUST NOT 放大。
                            try:
                                self._pm.state_machine.freeze_for_human(
                                    spec_name,
                                    error=(
                                        f"原状态 {orig_status} · 重试耗尽"
                                        f"（{freeze_counter_note(retries, max_r)}，指纹 {fp}）："
                                        f"{_clip_failure_text(final_error)}"
                                    ),
                                    signal_type="redispatch_loop_detected",
                                    severity="major",
                                    description=(
                                        f"'{spec_name}' 连续失败重试 {max_r} 轮已达上限"
                                        f"（max_retries），自动重试终止——已冻结转人工"
                                        f"处置"
                                    ),
                                    evidence=(
                                        f"spec={spec_name}; retries={retries}; "
                                        f"max_retries={max_r}; fp={fp}; "
                                        f"final_error={_clip_failure_text(final_error)}"
                                    ),
                                    recommended_action=(
                                        "检查失败根因；处置后解冻（unfreeze_spec 自动"
                                        f"清零计数）可重新获得自动修复机会"
                                    ),
                                    alert_callback=self._pm._send_human_escalation_alert,
                                    # 冻结瞬间持久化最终指纹与同因计数（code-review
                                    # item c696017e06bc，对齐上方同因熔断出口同款
                                    # extra_updates）：重试耗尽恰逢指纹切换轮
                                    # （prev_fp != fp，streak=1、streak_bumped=
                                    # False）或 bump_counters IO 失败轮时，不写
                                    # 则冻结态 STATE 残留旧指纹/旧 streak，审计
                                    # 与解冻前对账失真——bump 已原子递增落盘时
                                    # streak_updates 为空 dict 不并写（防并发写回
                                    # 互相覆盖丢增量）。
                                    extra_updates={
                                        "_redispatch_cause_fp": fp,
                                        **streak_updates,
                                    },
                                )
                            except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                                self._log_freeze_for_human_failure(
                                    spec_name, e, warn_label="重试耗尽",
                                )
                                return
                            self._pm.logger.error(
                                "pm_engine",
                                f"All retries exhausted for '{spec_name}' — "
                                f"冻结转人工，不再重派（{retries}/{max_r}，fp={fp}）",
                            )
                        else:
                            # 状态写守卫（code-review item be172509602e，对齐上方
                            # 同因熔断/重试耗尽 freeze 分支「冻结 IO 失败不放大
                            # 处置」同型）：update_spec 裸调 IO 瞬时异常沿 worker
                            # 外层 except 逃逸会落入 _rollback_failed_dispatch
                            # （此时 status 仍 implementing → 预算豁免回退 + 误导
                            # 性 _last_dispatch_error 覆盖本分支 error 文案），
                            # MUST NOT 放大。失败记审计后放弃本分支收尾（不重派、
                            # 不翻转状态，交由恢复/周期通道接手）；重派入队一并
                            # 纳入守卫。
                            # 终态 error 写盘前冻结复查（code-review item
                            # 9eccfb685eed，见 _error_write_frozen_recheck，
                            # 对齐 fast-track 自动重试同族站点）：已冻结即放弃
                            # ready 写与重派入队（「自动重试」承诺让位冻结现场），
                            # 保留冻结 error「原状态 X」还原锚点待人工解冻。
                            if self._error_write_frozen_recheck(
                                spec_name, "通用失败自动重试"
                            ):
                                return
                            try:
                                self._pm.state_machine.update_spec(
                                    spec_name,
                                    {
                                        "status": "ready",
                                        # 失败轮次归因 MUST 非空（code-review item
                                        # 0c7a55e5ae53）：runner 报 success=True 但结果
                                        # 文件 status=error 且其 error 文本为空、
                                        # result.error 亦 None 时 final_error 为 None，
                                        # 裸写会清空 STATE error 字段（dashboard/admin
                                        # 看不到本轮失败归因）。截断见
                                        # _clip_failure_text（0ffcb8c1c584）。
                                        "error": (
                                            _clip_failure_text(final_error)
                                            or "未知失败（无归因文本）"
                                        ),
                                        # _retry_count / _redispatch_same_cause_streak 均已由
                                        # 上方 bump_counters 原子递增落盘，此处不再并写
                                        # （防并发写回互相覆盖丢增量）；streak 仅指纹切换
                                        # 重置路径经 streak_updates 补绝对写
                                        "_redispatch_cause_fp": fp,
                                        **streak_updates,
                                    },
                                )
                                # 置 ready 后显式重入队（code-review item
                                # fdc175ea758f，对齐同文件零变更哨/契约违反/merge
                                # 失败降级三个失败出口的收口——只翻状态不入队＝
                                # 重派退化为周期 full_scan 兜底拾取，延迟一个扫描
                                # 周期且与「Retry x/y」日志承诺不符）。_enqueue 自带
                                # (spec, agent) 去重，无双派风险。
                                self._enqueue_front(spec_name, "implementer")
                            except Exception as e:  # noqa: BLE001 —— 状态写/入队失败不放大处置
                                self._log_state_write_failure(
                                    spec_name, e, warn_label="通用失败重派",
                                )
                                return
                            self._pm.logger.warning(
                                "pm_engine",
                                f"Retry {retries}/{max_r} for '{spec_name}'"
                                f"（同因 streak {streak}）",
                            )

            elif agent_type == "verifier":
                self._pm._run_verification_pipeline(spec_name)

            elif agent_type == "planner-plan":
                # ── 并行出题车道（add-verify-lane-throughput 1.1/2.1）──
                # 出题 run 与实现车道独立在飞：run 失败走既有 planner 失败路径
                # （transient 重试/升级，由 _run_parallel_plan_lane 内部处置），
                # 异常吞并留痕，MUST NOT 影响实现车道派发与状态机。半成品场景集
                # 的不采信由消费侧（pipeline 并行产物校验）兜底（任务 1.2/1.3）。
                try:
                    self._pm._run_parallel_plan_lane(spec_name)
                except Exception as e:  # pragma: no cover - 防御性兜底
                    self._pm.logger.warning(
                        "pm_engine",
                        f"并行出题车道异常 '{spec_name}'（不影响实现车道）: {e}",
                    )

            else:
                # ── 未识别 agent_type 兜底（code-review item 634bc08048e4）──
                # 旧 if/elif 链无兜底：误入队条目（拼写变体/未来新增车道）会正常
                # pop、出锁段递增 _active_runs/_active_priority_counts 占用并发
                # 槽位，本链匹配不到任何分支后直接走 finally 释放——零动作、零
                # 日志，spec 滞留原状态且无痕迹可查。此处仅 ERROR 留痕，MUST NOT
                # 调 _rollback_failed_dispatch：该方法对未识别 agent_type 无对应
                # 分支（rollback.py 末段 else 仅 WARNING 留痕、无任何状态动作），
                # 而 finally 的 else 兜底已释放本条目占用的槽位，再调回滚只会叠加
                # 一层「已回滚」的误导语义；spec 滞留由既有 recovery/stuck 兜底
                # 通道拾取（本条日志即对账锚点）。
                self._pm.logger.error(
                    "pm_engine",
                    f"未识别的 agent_type={agent_type!r}，worker 无对应车道分支，"
                    f"条目已出队但不做任何派发：spec='{spec_name}' (P{priority})",
                )

        except Exception as e:
            self._pm.logger.error("pm_engine", f"Agent run exception: {e}")
            # 派发/执行异常必须回滚滞留中间态的 spec（fix: 伪 bug 卡死根因）。
            # 此前只记日志：日限额耗尽等异常使 run 从未启动，spec 却已滞留在
            # implementing/testing，无 run 痕迹、永久卡死。
            self._pm._rollback_failed_dispatch(spec_name, agent_type, e)
        finally:
            # Release the concurrency slot and try to dispatch more work
            with self._queue_lock:
                if agent_type == "spec-review":
                    # 评审条目释放（fix-spec-review-blocking-dispatch 1.9）：
                    # 释放 _active_reviews，不触碰 _active_runs/_active_priorities
                    # （评审条目从未递增它们）。幂等 discard：worker 的
                    # _run_spec_review_worker 已在调用 dispatch_review 前释放
                    # （释放时点 ≤ 锚点落盘，design D4 重入安全性），finally
                    # 再执行一次兜底（覆盖异常路径）。异常路径不触发本 finally
                    # 重排队列：_rollback_failed_dispatch 的 spec-review 分支已
                    # 兜底（清锚点+退避、明文不重入队），worker 显式收口路径的
                    # 重入队接力条目与未入队残余分别由该条目出队重扫 / recovery
                    # 的 reviewing 分支拾取（spec-review-recovery spec Scenario
                    # 「未完成状态可被恢复通道重新拾取」；文档对齐 code-review
                    # item acb5a1fddf36）。
                    self._active_reviews.discard(spec_name)
                elif agent_type == "planner-plan":
                    # 并行出题条目释放（add-verify-lane-throughput 2.1）：仅摘除
                    # 在飞登记（豁免上限计量恢复），不触碰 _active_runs/
                    # _active_priorities（条目从未递增它们）。
                    self._active_parallel_plans.discard(spec_name)
                else:
                    if agent_type == "verifier":
                        # verify 单飞在飞摘除（evo-add-verify-dispatch-single-flight
                        # 1.1）：worker 收工（成功或异常路径经 finally 兜底）即
                        # 放行同 spec 后续合法重验（spec Scenario「在飞结束后
                        # 放行」）。
                        self._active_verifies.discard(spec_name)
                    self._active_runs -= 1
                    # 宽松优先级：按优先级计数释放，仅当该档最后一个 run 结束才移除该档，
                    # 避免多档并发时把仍活动的档位误移除（fix：多档并发）
                    cnt = self._active_priority_counts.get(priority, 0) - 1
                    if cnt <= 0:
                        self._active_priority_counts.pop(priority, None)
                        self._active_priorities.discard(priority)
                    else:
                        self._active_priority_counts[priority] = cnt
            # _process_queue 单独窄捕（code-review item 581b09e1159c，对齐
            # backoff.py/repair_lane.py 同族 finally 窄捕范式）：finally 内再抛
            # 会顶替原始异常且只落 stderr 不进结构化日志；队列泵失败非阻塞，
            # WARNING 留痕，MUST NOT 穿出 finally。
            try:
                self._pm._process_queue()
            except Exception as pq_err:  # noqa: BLE001 — 队列泵失败非阻塞
                self._pm.logger.warning(
                    "pm_engine",
                    f"_process_queue after worker teardown failed for "
                    f"'{spec_name}'（非阻塞）: {type(pq_err).__name__}: {pq_err}",
                )

    # ── merge-back 可重试分类与仅重试合并（evo-merge-back-spec-dir-inflight-guard D2）──
    # 插点：_run_agent_worker 的 merge 失败分支，位于 rehearsed / wip_gate_blocked
    # 早退之后、指纹熔断记账之前（task 0.2 固化）。D2 判据按层分离：
    #   带 git 退出码文本（self-heal 兜底后仍被拒的原文片段）→ 文本匹配；
    #   不带退出码文本（spec 目录在飞编辑顺延 / dispatch 级锁冲突）→ 结构化字段；
    #   判不准 fail-open 回既有指纹熔断/repair/ready 通道。

    _RETRYABLE_MERGE_ERROR_FRAGMENTS = ("would be overwritten by merge", "would be lost")

    def _retryable_merge_error_text(self, merge_error: str) -> bool:
        """merge 错误文本是否命中「主树脏」可重试形态（D2 文本匹配判据）。

        只锚定 git 原文片段（``would be overwritten by merge`` / ``would be lost``），
        MUST NOT 用宽泛正则（如单独 ``overwritten``）——判不准 fail-open 回既有
        指纹熔断（D2 假阴性方向：真实失败被无限重试）。
        """
        err = merge_error or ""
        return any(frag in err for frag in self._RETRYABLE_MERGE_ERROR_FRAGMENTS)

    def _dispatch_lock_conflict_pending(self, spec_name: str) -> bool:
        """既有 dispatch 级锁冲突信号判据（D2）：``_dispatch_backoff_until`` 未到期。

        锁冲突（``_queue_lock`` / ``main_tree_lock`` 获取失败，见
        ``_clear_dispatch_conflict`` 家族）与 spec 目录顺延一样**不带 git 退出码
        文本**——MUST 用既有结构化字段判据识别，禁止文本匹配（靠「错误文本含
        lock」会把任何含该词的真失败误判为可重试）。merge-back 失败时刻该信号
        理论上不成立（run 已启动说明派发锁已取得），本判据为防御性识别；判不准
        fail-open 回既有指纹熔断。
        """
        # 入口读取守卫（code-review item a79f230f331a，对齐同文件
        # _defer_merge_back / _retry_merge_back_only / _handle_merge_back_real_failure
        # 的 d9a7315bce20 同款守卫）：read_one 是 flock+read_all 真实文件 IO，本判据
        # 经 _handle_retryable_mergeback_failure 被实现 worker 失败链与 merge-only
        # 重试 Timer 链共享（且是该三级判据中唯一需要 read_one IO 的一级），裸调瞬时
        # OSError 在 worker 路径沿外层 except 落入 _rollback_failed_dispatch（把
        # 「仅顺延重试、保留分支锚点」的可重试分类放大成 ready 回滚），沿 Timer 回调
        # 外溢则该链不再排程新 Timer，MUST NOT 放大——logger.warning 留痕后返回
        # False（判不准 fail-open 回既有指纹熔断/repair/ready 通道）。
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"dispatch 锁冲突判据读取 spec 现场失败 '{spec_name}'"
                f"（判不准 fail-open 回既有指纹熔断通道）: "
                f"{type(e).__name__}: {e}",
            )
            return False
        until = entry.get("_dispatch_backoff_until")
        if not until:
            return False
        # 字段级谓词单点复用（code-review item 5509191ec6d2）：此前这里内联
        # ``float(until) > time.time()``，与 rollback._dispatch_backoffed 的同
        # 字段谓词双落点仅靠 docstring 注释维系同步——非有限值守卫（
        # 591819346db7）与 OverflowError 兜底（ba44c6896ccf）落地时只改了
        # rollback 侧，本侧 inf 判 True（退避判定误命中等价于派发冻结）、巨型
        # int OverflowError 沿调用链外溢，两车道退避判定已实质分叉。改经共享
        # 落点 RRollbackMixin._dispatch_backoffed 判（Dispatcher 同类组合两
        # mixin，self 直调可达；上方读取 IO 守卫语义
        # 不变），缺失/非法/非有限/到期/未到期五类样本的一致性由
        # tests/test_merge_back_spec_dir_guard.py 断言锁定。
        return self._dispatch_backoffed(entry)

    # 可重试 merge-back 失败的三类成因（code-review item a9a96d9d650e）：
    # 顺延 error 文案与超限 stuck 告警此前按「spec 目录在飞编辑」单一成因
    # 写死——主树脏/锁冲突形态下人工按告警指引去提交 spec 目录，处置对象
    # 错误。key 随调用链传入 _defer_merge_back / rollback 告警，value 为
    # 人工可读标签（仅展示；rollback 侧指引分流按 key 查映射，键集合一致性
    # 由 tests/test_merge_back_spec_dir_guard.py 断言——item 21b27d682b40）。
    _MERGEBACK_DEFER_CAUSES = {
        "spec_dir_inflight": "spec 目录在飞编辑",
        "main_tree_dirty": "主树 tracked 文件脏（git merge 拒绝覆写/丢失改动）",
        "dispatch_lock_conflict": "dispatch 锁冲突退避未到期",
    }

    # 顺延 error 主文案按成因分列（code-review item a24373eed992）：前缀此前
    # 写死「spec 目录提交动作」单一语义，main_tree_dirty / dispatch_lock_conflict
    # 形态下人工按前缀去等 spec 目录提交动作永远等不到解除，下游按前缀归因
    # 也会进错成因桶。与 _MERGEBACK_DEFER_CAUSES 同源按 cause 反查；未知键
    # 回落成因中性文案（不吞成因信息，括号内 cause_label 兜底）。
    _MERGEBACK_DEFER_WAIT_TEXT = {
        "spec_dir_inflight": "merge-back 顺延等待 spec 目录提交动作解除",
        "main_tree_dirty": "merge-back 顺延等待主树恢复干净",
        "dispatch_lock_conflict": "merge-back 顺延等待派发锁释放",
    }

    def _handle_retryable_mergeback_failure(
        self, spec_name: str, merge_info, merge_error: str, branch: str
    ) -> bool:
        """merge-back 失败可重试分类（D2 判据入口）。

        可重试 = 主树脏 / spec 目录在飞编辑 / 锁冲突。命中时保留已成功分支与产物、
        仅重试合并（不重派实现 run）：spec 保持 implementing、保留 branch/
        implementer_run 锚点，逐项不动 ``_retry_count`` / ``_merge_fp`` /
        ``_merge_streak`` / 同因重派指纹，不进入「新轮次派发清除旧锚点」分支，
        不递增实现尝试预算（未派生新 run）。

        Returns: True = 已按可重试处置（调用方早退）；False = 判不准/非可重试，
        调用方继续既有指纹熔断/repair/ready 通道（fail-open）。
        """
        if getattr(merge_info, "spec_dir_inflight", False):
            self._defer_merge_back(
                spec_name, merge_info, branch, merge_error, cause="spec_dir_inflight"
            )
            return True
        if self._retryable_merge_error_text(merge_error):
            self._defer_merge_back(
                spec_name, merge_info, branch, merge_error, cause="main_tree_dirty"
            )
            return True
        if self._dispatch_lock_conflict_pending(spec_name):
            self._defer_merge_back(
                spec_name, merge_info, branch, merge_error,
                cause="dispatch_lock_conflict",
            )
            return True
        return False

    @staticmethod
    def _parse_int_field(entry: dict, key: str, default: int = 0) -> int:
        """状态条目整型记账字段容错解析（单一落点，code-review item 43cfde173067）。

        ``_retry_count`` / ``_merge_streak`` / ``_zero_change_attempts`` /
        ``_ocr_fix_rounds`` 等字段的 try-int-except-(TypeError, ValueError)
        解析块此前在文件内重复多处，统一改引本工具（与
        ``_parse_defer_accounting`` 确立的单一落点方向同口径）：字段缺失 /
        None / 空值 / 非数值脏值一律回退 0，后续调整容错规则只改此处。

        Args:
            entry: 状态条目（调用方自行 read_one，缺条目传 ``{}``）。
            key: 记账字段名。
            default: 字段缺失时的缺省值（现存调用点均为 0）。

        Returns: 解析后的 int；脏值/类型不符回退 0，不抛异常。
        """
        try:
            return int(entry.get(key, default) or 0)
        except (TypeError, ValueError):
            return 0

    def _parse_defer_accounting(self, entry: dict, now: float) -> tuple[int, float]:
        """顺延/WIP 等待共用记账字段的解析与缺省回填（单一落点）。

        code-review item ba3eca240b83：``_merge_retry_count`` /
        ``_merge_retry_first_at`` 是 spec_dir_inflight 顺延与 WIP 等待两条
        通道共用、rollback.py 按同口径读写的共享记账，解析规则收敛到此处，
        三处消费方（``_defer_merge_back`` / ``_recheck_one_wip_deferred`` /
        ``_record_wip_defer_retry_failure``）不再各自复制。统一口径：
        count 缺失/非法 → 0；first_at 缺失/非法 → now（首次阻塞时刻=本次，
        与 rollback.py 写侧缺省回填 ``int(time.time())`` 同口径）。回退分
        两种形态：字段缺失（falsy）是正常缺省形态，静默回 now 无留痕；字段
        损坏（脏值/类型不符/外部直写的巨型 int——合法 JSON 送 float() 抛
        OverflowError）WARNING 留痕后回 now（code-review item
        4a30083cd829，口径对齐 rollback._dispatch_backoffed 的
        ba44c6896ccf 兜底）——否则异常沿 ``_defer_merge_back`` /
        ``_record_wip_defer_retry_failure`` 等裸调用点外溢落入
        _rollback_failed_dispatch，把「仅顺延等待、保留分支锚点」放大成
        ready 回滚清锚点。

        Args:
            entry: 状态条目（调用方自行 read_one，缺条目传 ``{}``）。
            now: 调用方已取的当前时刻（沿用同一时间基准，保证窗口计算
                与记账写入不因二次取时漂移）。

        Returns: (count, first_f)——first_f 已保证为 float（缺省回填 now）。
        """
        count = QQQueueMixin._parse_int_field(entry, "_merge_retry_count", 0)
        first_at = entry.get("_merge_retry_first_at")
        try:
            first_f = float(first_at) if first_at else now
        except (TypeError, ValueError, OverflowError):
            # 字段损坏留痕（code-review item 4a30083cd829，口径对齐
            # rollback._dispatch_backoffed 的 ba44c6896ccf 兜底）：OverflowError
            # 兜住外部直写/损坏为巨型 int（合法 JSON）的形态，WARNING 区分
            # 「字段缺失」（上方 falsy 静默回 now）与「字段损坏已回退」两种
            # 形态后回 now——本方法原为 staticmethod、queue.py 又无模块级
            # logger（既有形态为 getattr(pm, "logger", None)），故改实例方法
            # 以取 self._pm.logger（既有调用点均为 self 直调形态，不受影响）。
            logger = getattr(self._pm, "logger", None)
            if logger is not None:
                logger.warning(
                    "pm_engine",
                    f"spec {entry.get('name')!r} 的 _merge_retry_first_at "
                    f"非法（{first_at!r}，{type(first_at).__name__}），"
                    "按首次阻塞=now 回退（顺延/WIP 等待窗对该条目重置）",
                )
            first_f = now
        return count, first_f

    def _bump_fallback_count(
        self, spec_name: str, field: str, err: Exception, entry=None,
        warn_label: str = "",
        warn_tail: str = "按读取侧旧值+1 继续失败分类",
    ) -> int:
        """bump_counters 记账失败的读取侧兜底单一落点（code-review item
        87b65fe8c1fd）。

        「try bump_counters 取写后值 → except 记 WARNING、按读取侧旧值+1 继续
        失败分类」的记账守卫此前在失败分类各出口重复七处以上、读侧兜底形态不
        一（多数 ``_parse_int_field(entry)``，契约违反分支改 read_one 再包一层
        try 并以 0 兜底），容错规则调整需逐处同步。本助手收敛 except 侧三件
        事：WARNING 文案模板（warn_label/warn_tail 参数化，渲染文案与既有各站
        点逐字等价）、读侧旧值+1 兜底、二次读取失败的兜底口径。try 侧
        bump_counters 调用与写入键字面量保留在各调用点（写入键是站点特有信息，
        且 tests/test_fast_track_failure_chain_contract 的 AST 结构契约要求该
        调用名与 ``_retry_count`` 键留在 implementer 分支子树内）。

        读侧兜底两种形态的语义差异（调用方 MUST 按手头状态选对，MUST NOT 混
        传）：传 ``entry``（调用方手头已有的 read_one 快照，多数站点）→
        ``_parse_int_field`` 解析 +1，无额外 IO；``entry=None``（调用方手头无
        快照，如契约违反分支）→ 重新 ``read_one`` 解析 +1，读侧也失败按 0 继续
        分类（熔断/重试晚一轮触发，不丢账）。
        """
        self._pm.logger.warning(
            "pm_engine",
            f"{warn_label}记账递增失败 '{spec_name}'（{warn_tail}）: "
            f"{type(err).__name__}: {err}",
        )
        if entry is None:
            try:
                entry = self._pm.state_machine.read_one(spec_name) or {}
            except Exception:  # noqa: BLE001 —— 读侧也失败按 0 继续分类
                return 0
        return self._parse_int_field(entry, field, 0) + 1

    def _read_spec_entry_safe(self, spec_name: str, warn_label: str) -> dict:
        """worker 失败分类链 read_one 读取守卫单一落点（code-review item
        de82b1cb7b15，沿 _bump_fallback_count 的 except 侧收敛方向同型收敛）。

        失败分类链三处读侧（零变更哨 / 契约违反重试耗尽 / 通用失败分支的
        spec_entry）此前裸调 ``read_one or {}``：flock+read_all 真实文件 IO
        抛 OSError 时沿 worker 外层 except 落入 _rollback_failed_dispatch，
        紧邻的零变更哨/同因熔断/重试耗尽冻结分类整体被跳过——正是
        d708ce0288a8 / be172509602e 为同链写侧加守卫时自述 MUST NOT 放大的
        同一放大面，读侧兄弟站点漏包。本助手统一「WARNING 留痕 + 失败按
        {} 继续分类」口径（条目缺字段经 _parse_int_field / entry.get 缺省
        回退，分类语义不依赖读取成功）。
        """
        try:
            return self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"{warn_label}读取 spec 现场失败 '{spec_name}'"
                f"（按空条目继续失败分类）: {type(e).__name__}: {e}",
            )
            return {}

    # [fenix-ignore:0a10c498efda] 复查与调用方 update_spec 非同一临界区、毫秒级并发冻结残窗属接受性残余
    # （docstring 已留痕读侧失败按未冻结继续）；消除须在 state_machine 新增条件写原语并迁移
    # fast_track/queue 两车道全部写点与 adjudication 车道，info 级窗口收益不及回归风险。
    def _error_write_frozen_recheck(self, spec_name: str, context_label: str) -> bool:
        """终态 error 写盘前的冻结复查（code-review item 9eccfb685eed，仿
        backoff._handle_dispatch_lock_conflict 的 440ec07a12cc / rollback
        _rollback_frozen_recheck 030f2c204875 同型并发窗口防护，十二处终态
        error 写点收敛单一落点）。

        车道共享单一落点（code-review item ec807e7a2bff）：原挂
        FFastTrackMixin，提升至 QQQueueMixin 后经 Dispatcher 组合 MRO 对
        fast-track 与 full 两车道终态写点共同可见，签名与返回语义不变。

        error 键不在冻结剥离范围（state_machine 冻结剥离只剥 status），
        run 收尾分类窗口内并发 freeze_for_human 的冻结 error 内嵌
        「原状态 X」供 parse_orig_status 解冻还原——终态写点直接覆盖会保留
        frozen=True 而丢失还原锚点。读侧失败按未冻结继续（保既有写行为，
        写点自身另有收尾守卫兜底）。

        Returns: True = 复查发现已冻结，调用方放弃本次 error 写并按分支
        语义收尾（不重派），冻结现场原样保留待人工解冻。
        """
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception:  # noqa: BLE001 —— 读侧失败按未冻结继续
            return False
        if not entry.get(FROZEN_FIELD):
            return False
        self._pm.logger.warning(
            "pm_engine",
            f"终态 error 写盘放弃 '{spec_name}'（{context_label}）：写盘前复查"
            "发现已冻结——放弃 error 写与重派收尾，冻结现场保留待人工解冻还原",
        )
        return True

    def _log_freeze_for_human_failure(
        self, spec_name: str, err: Exception, warn_label: str
    ) -> None:
        """freeze_for_human 冻结收尾失败的留痕单一落点（code-review item
        ad24a537a716，沿 _bump_fallback_count 的 except 侧收敛方向再收敛一步）。

        失败分类四段冻结出口（零变更哨/契约违反重试耗尽/同因熔断/重试耗尽）
        此前各自复制「裸调 IO 瞬时异常沿 worker 外层 except 逃逸会跳过本分支
        冻结分类——MUST NOT 放大；logger.error 记审计后放弃本分支收尾」的同型
        except 块，本助手统一文案模板（warn_label 参数化，渲染文案与既有各站
        点逐字等价）。freeze_for_human 调用本体保留在各调用点（冻结入参各站点
        不同，且 AST 结构契约要求该调用名留在 implementer 分支子树内），调用方
        在 except 侧调用本助手后按既有语义 return 放弃本分支收尾。
        """
        self._pm.logger.error(
            "pm_engine",
            f"{warn_label}冻结转人工失败 '{spec_name}'"
            f"（放弃本分支收尾，交由恢复/周期通道接手）: "
            f"{type(err).__name__}: {err}",
        )

    def _log_state_write_failure(
        self, spec_name: str, err: Exception, warn_label: str
    ) -> None:
        """失败分类链非冻结状态写点收尾失败的留痕单一落点（code-review item
        be172509602e，沿 _log_freeze_for_human_failure 同型收敛）。

        worker 失败分类链的非冻结 update_spec 写点（零变更哨 ready 降级/
        deliverable-dispute blocked/契约违反 ready 降级/通用失败 ready 降级）
        裸调 IO 瞬时异常沿 worker 外层 except 逃逸会落入
        _rollback_failed_dispatch（此时 status 仍 implementing → 对已正常
        收工的 run 触发预算豁免回退 + _last_dispatch_error「Implementation
        dispatch failed」用 error: None 覆盖本分支已写入的业务 error 文案，
        失败分类语义丢失），MUST NOT 放大。调用方在 except 侧调用本助手后
        按既有语义 return 放弃本分支收尾（重派入队 _enqueue_front 一并纳入
        调用方守卫范围），交由恢复/周期通道接手。
        """
        self._pm.logger.error(
            "pm_engine",
            f"{warn_label}状态写入失败 '{spec_name}'"
            f"（放弃本分支收尾，交由恢复/周期通道接手）: "
            f"{type(err).__name__}: {err}",
        )

    def _defer_merge_back(
        self, spec_name: str, merge_info, branch: str, merge_error: str,
        cause: str = "spec_dir_inflight",
    ) -> None:
        """可重试 merge-back 失败：顺延等待，仅重试合并（D1a/D2）。

        ``cause``（code-review item a9a96d9d650e）：三类可重试成因键
        （``_MERGEBACK_DEFER_CAUSES``），落进 STATE error 文案与超限 stuck
        告警，人工可按真实成因处置（不再一律指向「提交 spec 目录」）。

        语义（逐项点名，MUST）：spec 保持 **implementing**（不降级 ready，避免
        落入「新轮次派发清除旧锚点」）；保留 branch/implementer_run 锚点；逐项
        不动 ``_retry_count`` / ``_merge_fp`` / ``_merge_streak`` /
        ``_redispatch_same_cause_streak`` / ``_redispatch_cause_fp``；**不进入**
        「新轮次派发清除旧锚点」分支；不递增实现尝试预算（未派生新 run，D3）。

        有界性（D1a/D2，MUST）：顺延窗口固化
        ``mergeback.spec_dir_inflight_grace_minutes``（缺省 30，自首次顺延起算）
        与连续顺延轮数 ``mergeback.spec_dir_inflight_max_rounds``（缺省 3），任一
        超限 → 回落「告警 + 等待人工处置」通道
        （``_report_mergeback_spec_dir_inflight_stuck``），MUST NOT 无限顺延；
        上限 MUST 先于 ``agents.impl_run_budget``（缺省 6）耗尽收敛（D2 边界约定）。

        自愈（evo-mergeback-archive-residue-selfheal 1.1）：熔断出口前先做归档
        残留只读自愈评估（_assess_archive_residue_selfheal）——命中「同 spec 两侧
        成对且全落 spec/ 两类路径」时补提交归档收尾并立即重放 merge-back，成功
        则正常收尾（零 admin 会话）；未命中/失败走原路径熔断，告警 evidence 增补
        自愈评估摘要。
        """
        # 入口读取守卫（code-review item d9a7315bce20，对齐同文件
        # _handle_merge_back_real_failure 入口读取同款守卫）：read_one 是
        # flock+read_all 真实文件 IO，本方法被实现 worker 失败链与 merge-only
        # 重试 Timer 链共享（见下方记账注释），裸调瞬时 OSError 在 worker 路径
        # 沿外层 except 落入 _rollback_failed_dispatch，沿 Timer 回调外溢则该链
        # 不再排程新 Timer，MUST NOT 放大——logger.error 记审计后放弃本轮
        # 顺延处置（交由周期消费者处置）。
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.error(
                "pm_engine",
                f"merge 顺延处置读取 spec 现场失败 '{spec_name}'"
                f"（放弃本轮顺延处置，交由周期消费者处置）: "
                f"{type(e).__name__}: {e}",
            )
            return
        now = time.time()
        # first_at 非计数字段，沿用单一落点解析值（首阻缺省=now，自首次顺延
        # 起算窗口）；count 改走锁内原子递增（bump_counters 返回写后值，
        # code-review item 92e18d381825）：原先「read_one 读 → 算 +1 →
        # update_spec 写回」两段式，merge-only 重试定时器链与实现 worker 失败
        # 链并发进入同一 spec 时各持相同旧值写回、丢一次递增、
        # spec_dir_inflight_max_rounds 上限与窗口降级晚触发（同型修复见
        # _record_wip_defer_retry_failure / _handle_merge_back_real_failure）。
        _, first_f = self._parse_defer_accounting(entry, now)
        # 记账失败不阻塞顺延处置链（code-review item 941b22736836，对齐同
        # 函数下方 update_spec 非阻塞包裹与「记账失败不阻塞失败分类」先例）：
        # bump_counters 内部做 flock + read_all + write_all 真实文件 IO，
        # OSError 沿 worker 外层 except → _rollback_failed_dispatch 逃逸会把
        # 「仅顺延重试、保留分支锚点」的处置放大成 ready 回滚并清空 branch
        # 锚点、白烧一整轮实现 run。失败时按读取侧旧值+1 内存参与超限判定
        # （本轮顺延仍计数；与 _handle_merge_back_real_failure 对 _merge_streak
        # 的同型兜底同一约定——code-review item d204a091eb61 统一两处口径，
        # 防后续单侧修改漂移；本轮递增未落盘，超限最晚下一轮 bump_counters
        # 补齐触发），不中断顺延/熔断处置。
        try:
            count = self._pm.state_machine.bump_counters(
                spec_name, {"_merge_retry_count": 1}
            ).get("_merge_retry_count", 0)
        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
            count = self._bump_fallback_count(
                spec_name, "_merge_retry_count", e,
                entry=entry, warn_label="顺延轮数",
                warn_tail="按读取侧旧值+1 继续",
            )
        # 成因标签（code-review item a9a96d9d650e）：未知键原样透传，不因映射
        # 缺项吞掉成因信息。置于 try 外——超限 stuck 告警（try 之外）也要消费。
        cause_label = self._MERGEBACK_DEFER_CAUSES.get(cause, cause)
        # 顺延主文案按成因反查（code-review item a24373eed992）：未知键回落
        # 成因中性文案，前缀不再与括号内 cause_label 矛盾。
        defer_wait_text = self._MERGEBACK_DEFER_WAIT_TEXT.get(
            cause, "merge-back 顺延重试中"
        )
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "_merge_retry_pending": True,
                    # _merge_retry_count 已由上方 bump_counters 原子递增落盘，
                    # 此处不再并写（防并发写回互相覆盖丢增量）
                    "_merge_retry_first_at": int(first_f),
                    # error 有界截断（code-review item 3952b51f0045，对齐
                    # _record_wip_defer_retry_failure 的 [:160] 与
                    # _clip_failure_text 单一落点口径）：本写点逐轮顺延覆写，
                    # merge 拒绝原文（如超长 would be overwritten 清单）可达
                    # 数 KB，完整原文已由 worktree_manager 失败出口
                    # （mergeback.py `Merge failed for branch ...`）logger
                    # 留痕，STATE error 只留有界归因。
                    "error": (
                        f"{defer_wait_text}"
                        f"（{count} 轮，首轮 {int(first_f)}；成因: {cause_label}）"
                        f": {_clip_failure_text(merge_error)}"
                    ),
                },
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"顺延记账写入失败 '{spec_name}'（非阻塞）: {e}",
            )
        if self._inflight_defer_over_limit(count, first_f, now):
            # 归档残留只读自愈评估（evo-mergeback-archive-residue-selfheal 1.1，
            # 熔断出口前接入）：脏文件特征命中「归档残留」（同 spec 两侧成对且
            # 全落 spec/ 两类路径）时由框架代为补提交归档收尾并立即重放
            # merge-back，成功则正常收尾（零 admin 会话）；未命中/失败走原路径
            # 熔断（告警 evidence 增补自愈评估摘要）。
            # 重入判定同锁原子化（code-review item b42b89e806e5）：与下方
            # _assess_archive_residue_selfheal 的 attempted 占位共用
            # _archive_selfheal_lock，防两条并发链同时通过守卫重复自愈。
            with self._archive_selfheal_lock:
                if spec_name in self._archive_selfheal_active:
                    # 自愈重放在飞的重入帧：重放体（_retry_merge_back_only）失败链
                    # 会再入本分支——不评估、不告警、不再排 Timer，收口由外层自愈帧
                    # 统一处置（防嵌套告警与递归）。
                    return
            replay_merged, selfheal_evidence = self._assess_archive_residue_selfheal(
                spec_name, merge_info, branch, merge_error,
            )
            if replay_merged:
                # 自动收尾 + 重放成功：_finalize_merge_success 已清顺延记账并
                # 推进 implemented，不熔断、不发 stuck 告警。
                return
            # 超限降级告警去重（code-review item 820ca0230859，与 WIP 车道
            # _report_wip_defer_stuck_once 同款）：daemon 生命周期内每条目至多
            # 一次（防周期节拍刷屏）——merge-only 重试 Timer 链与实现 run 失败链
            # 双路并发时，超限后每个迟到 Timer 各触发一次重试-顺延-再报告，
            # 不去重会重复发多条 major 告警。记账（bump/update_spec）不受去重
            # 影响，仅告警幂等。
            if self._notify_once(
                self._spec_dir_inflight_stuck_notified, spec_name
            ):
                self._report_mergeback_spec_dir_inflight_stuck(
                    spec_name, merge_info, branch, merge_error, count, int(first_f),
                    selfheal_evidence=selfheal_evidence, cause_label=cause_label,
                    cause_key=cause,
                )
            return
        self._schedule_merge_retry(spec_name, self._merge_retry_delay_seconds())

    def _inflight_defer_over_limit(self, count: int, first_f: float, now: float) -> bool:
        """spec_dir_inflight 顺延熔断阈值判式（单一落点）。

        窗口（``mergeback.spec_dir_inflight_grace_minutes``，自首阻起算）或连续
        顺延轮数（``mergeback.spec_dir_inflight_max_rounds``）任一超限即熔断。
        _defer_merge_back 熔断出口与周期消费者 _recheck_inflight_deferred_merges
        （本 SPEC 1.3）共用本判式——两处 MUST 保持同一口径（周期消费者只接手
        已超阈值条目，防与存活 Timer 链同拍双驱动）。
        """
        window_exceeded = (now - first_f) / 60.0 >= self._merge_retry_grace_minutes()
        return window_exceeded or count >= self._merge_retry_max_rounds()

    def _assess_archive_residue_selfheal(
        self, spec_name: str, merge_info, branch: str, merge_error: str,
    ) -> tuple:
        """归档残留只读自愈评估（evo-mergeback-archive-residue-selfheal 1.1）。

        熔断出口前调用：脏文件特征命中「归档残留」（共享辅助宽信号 + 同 spec
        两侧成对校验，见 ``core.archive_commit.assess_archive_residue_selfheal``）
        时由框架代为补提交归档收尾并立即重放既有 merge-back 路径。

        - 补提交 add 限定为共享辅助返回的**精确残留路径清单**（对齐
          _archive_auto_commit 的逐路径收窄，禁止退回 ``git add -- spec`` 双前缀
          通配——会把其它 spec 在途草案卷进提交）；提交消息沿用归档收尾形态并
          含目标 spec 名；
        - 补提交前重查工作区（本评估内的扫描即新鲜状态）：残留已被归档自身
          收口完成提交则跳过补提交直接重放 merge；
        - 补提交只 commit 不 push：由重放成功的 merge-back push 携带入库，
          重放失败与 _archive_auto_commit 同语义留待后续 push，不单独加推；
        - 单条至多自动尝试一次（``_archive_residue_selfheal_attempted`` 进程内
          集合记账，daemon 生命周期语义，重启后至多再试一次）；
        - 全程写日志与证据留痕（判据命中与否、补提交 hash、重放结果）。

        Returns: (replay_merged: bool, evidence: str)——replay_merged=True 表示
        自动收尾+重放成功（调用方直接正常收尾）；evidence 为自愈评估摘要，
        供熔断告警 evidence 增补。
        """
        # 「检查 + 占位」同锁原子完成（code-review item b42b89e806e5）：无锁
        # check-then-act 下两条并发链可同时通过守卫、各自执行一遍 scan/补提交/
        # 重放；锁内仅集合读写，git IO 全部在锁外。
        with self._archive_selfheal_lock:
            if spec_name in self._archive_residue_selfheal_attempted:
                return False, "自愈已尝试（单条至多一次），本轮不再评估"
            self._archive_residue_selfheal_attempted.add(spec_name)
        scan = scan_archive_residue(self._pm.project_root)
        if scan.error:
            # 名额归还（code-review item 179f0572dfee）：名额语义为「至多自动
            # 尝试一次」而非「至多评估一次」——零自愈动作的早退路径退还名额，
            # git status 探测瞬时失败不永久烧掉本 daemon 生命周期内该 spec 的
            # 唯一自愈机会（否则此后入口早退、只能落人工熔断告警通道）。
            with self._archive_selfheal_lock:
                self._archive_residue_selfheal_attempted.discard(spec_name)
            reason = f"评估失败（git status 探测失败）: {scan.error}"
            self._pm.logger.warning("pm_engine", f"归档残留自愈评估 '{spec_name}': {reason}")
            return False, reason
        authorized, reason = assess_archive_residue_selfheal(scan)
        # 观测（本 SPEC 需求 6）：每次自愈评估（命中/未命中）落一条可检索日志
        self._pm.logger.info(
            "pm_engine",
            f"归档残留自愈评估 '{spec_name}': 判据{'命中' if authorized else '未命中'}"
            f"（{reason}）；残留路径 {len(scan.residue_paths)} 条、"
            f"类外脏文件 {len(scan.non_spec_dirty)} 个",
        )
        if not authorized:
            # 名额归还同上（code-review item 179f0572dfee）：判据未命中未做
            # 任何自愈动作，不消耗名额。
            with self._archive_selfheal_lock:
                self._archive_residue_selfheal_attempted.discard(spec_name)
            return False, f"判据未命中: {reason}"
        with self._archive_selfheal_lock:
            self._archive_selfheal_active.add(spec_name)
        try:
            commit_hash = ""
            if scan.found:
                ok, err, commit_hash = self._heal_commit_archive_residue(scan)
                if not ok:
                    reason = f"判据命中、补提交失败: {err}"
                    self._pm.logger.warning(
                        "pm_engine",
                        f"归档残留自愈 '{spec_name}': {reason}（走原路径熔断等人工）",
                    )
                    return False, reason
                self._pm.logger.info(
                    "pm_engine",
                    f"归档残留自愈 '{spec_name}': 补提交成功 {commit_hash or '(hash 读取失败)'}"
                    f"（{scan.residue_paths}），立即重放 merge-back",
                )
            # else：重查时残留已被归档自身收口完成提交（主树干净）——跳过补提交
            # 直接重放 merge，避免与归档自身收口并发重复提交。
            # 重放体异常兜底（code-review item c978354ad7f0，对齐 merge-only
            # Timer 回调 `_on_merge_retry` 的 21409cdc815b 同款口径）：重放体
            # 内部仍有可抛的真实 IO 点（预算闸门 _check_impl_budget_exhausted
            # 的裸 read_one、budget.py _impl_run_budget_used 同源），本方法
            # 位于 worker 失败链（_defer_merge_back 熔断出口内联调用），异常
            # 沿 _defer_merge_back → _handle_retryable_mergeback_failure 传播
            # 到 worker 外层 except 会被兜底成 _rollback_failed_dispatch——
            # 把「仅顺延等待/熔断 stuck 告警」放大成 ready 回滚并清空 branch
            # 锚点、stuck 告警丢失。失败 logger.error 留痕后按重放未成功返回
            # （走原路径熔断告警），MUST NOT 沿 worker 失败链放大回滚。
            try:
                merged = self._retry_merge_back_only(spec_name)
            except Exception as e:  # noqa: BLE001 — 重放体异常不沿 worker 失败链放大回滚
                self._pm.logger.error(
                    "pm_engine",
                    f"归档残留自愈 '{spec_name}': 重放 merge-back 异常"
                    f"（按重放未成功走原路径熔断告警）: {type(e).__name__}: {e}",
                )
                return False, (
                    f"判据命中，补提交 {commit_hash or '无需（收口已在场）'}"
                    f"后重放合并异常未成功（{type(e).__name__}）"
                )
            if merged:
                self._pm.logger.info(
                    "pm_engine",
                    f"归档残留自愈 '{spec_name}': 重放合并成功，正常收尾"
                    f"（补提交 {commit_hash or '无需，收口已在场'} 由 merge push 携带入库）",
                )
                return True, (
                    f"判据命中，补提交 {commit_hash or '无需（收口已在场）'}"
                    f"后重放合并成功"
                )
            reason = (
                f"判据命中，补提交 {commit_hash or '无需（收口已在场）'}"
                f"后重放合并未成功（提交留待后续 push，与归档收口同语义）"
            )
            self._pm.logger.warning(
                "pm_engine",
                f"归档残留自愈 '{spec_name}': {reason}",
            )
            return False, reason
        finally:
            with self._archive_selfheal_lock:
                self._archive_selfheal_active.discard(spec_name)

    def _heal_commit_archive_residue(self, scan: ArchiveResidueScan) -> tuple:
        """补提交归档收尾（只 commit 不 push）。Returns (ok, err, commit_hash)。

        add/commit 限定**精确残留路径清单**（scan.residue_paths，共享辅助已收窄
        到 changes 删除侧 + archive 新增侧，绝不卷入 spec/ 下其它在途草案）。
        残留路径为空时 fail-closed 按补提交失败返回（走既有熔断告警通道，
        code-review item af18b8cd3684）——绝不回退 catalog 级 ``spec`` 全前缀
        pathspec 兜底（会把其它 spec 在途草案卷进提交，与
        _assess_archive_residue_selfheal docstring 禁令相悖）。授权判据
        assess_archive_residue_selfheal 对 not scan.found 亦返回
        authorized=True（收口已完成直接重放分支）、「authorized 蕴含 found」
        不成立；常态唯一防线是调用方 ``if scan.found:`` 守卫，本函数入口再设
        显式空清单守卫，防新增调用点绕过守卫后静默把整个 spec/ 树 stage 并
        提交。

        add 与 commit 的 pathspec 不同：已 staged 的归档移动呈 ``R`` rename 行，
        旧侧路径已不在工作区也不在索引，``git add`` 对零匹配 pathspec 会 fatal
        退出（git 实证）——add 清单按「工作区存在或索引可匹配」过滤；commit 的
        pathspec 未命中只是过滤器不致命，保留全量清单以完整收录 rename 两侧
        （只带新侧会把旧侧删除留在索引、收口不完整，git 实证）。commit 失败
        best-effort reset 本次 pathspec，不留半状态索引。
        """
        # 空残留清单 fail-closed（code-review item af18b8cd3684）：不回退
        # catalog 级 ``spec`` 全前缀 pathspec——authorized 不蕴含 found（收口
        # 已完成分支亦授权），入口显式守卫兜住调用方 ``if scan.found:`` 被
        # 绕过/语义调整的形态；返回形态 (False, err, "") 与既有补提交失败
        # 路径一致，由调用方走原路径熔断告警
        if not scan.residue_paths:
            return (
                False,
                "残留路径清单为空（fail-closed，不回退 spec 全前缀兜底）",
                "",
            )
        paths = scan.residue_paths
        root = str(self._pm.project_root)
        label = "、".join(scan.spec_names) if scan.spec_names else "spec"
        commit_msg = f"[fenix] archive: {label} 归档入库"
        addable = [
            p for p in paths
            if (self._pm.project_root / p).exists() or self._path_in_index(p)
        ]
        # 超时归因按 stage 记录真实阶段（code-review item 19cc00046edc）：单一
        # except subprocess.TimeoutExpired 分支此前固定文案「git commit timed
        # out」，add 阶段超时同样落入该文案、自愈失败归因失真——add 与 commit
        # 各自推进 stage，超时文案按真实阶段命名（reset 阶段超时被下方
        # best-effort 清理的 except Exception 吞掉，不会到本分支）。commit 阶段
        # 的超时/环境性异常直达外层 except 时归档残留同样已 staged（add 已
        # 成功）——外层两分支按 stage=="commit" 共用同一 best-effort reset 后
        # 再 return，任何 commit 失败形态都不留半状态索引（code-review item
        # b8d30ba99948）。
        def _reset_staged_paths() -> None:
            # best-effort 清退本次 staged pathspec（对未 staged 路径无副作用）
            try:
                subprocess.run(
                    ["git", "reset", "--"] + paths,
                    cwd=root, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30,
                )
            except Exception:  # noqa: BLE001 — best-effort 清理
                pass

        stage = "add"
        try:
            if addable:
                add = subprocess.run(
                    ["git", "add", "--"] + addable,
                    cwd=root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                )
                if add.returncode != 0:
                    return False, add.stderr.strip() or f"git add exit {add.returncode}", ""
            stage = "commit"
            commit = subprocess.run(
                ["git", "commit", "-m", commit_msg, "--"] + paths,
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            if commit.returncode != 0:
                _reset_staged_paths()
                return (
                    False,
                    commit.stderr.strip() or f"git commit exit {commit.returncode}",
                    "",
                )
        except subprocess.TimeoutExpired:
            if stage == "commit":
                _reset_staged_paths()
            return False, f"git {stage} timed out", ""
        except Exception as e:  # noqa: BLE001 — 环境性异常按补提交失败处置
            if stage == "commit":
                _reset_staged_paths()
            return False, str(e), ""
        # pathspec 锚定读哈希（同 archive_commit.commit_archive_move 口径：
        # 不用 rev-parse HEAD，防 commit→读取窗口内并发提交记到别人头上）
        commit_hash = ""
        try:
            rev = subprocess.run(
                ["git", "log", "-1", "--format=%H", "--"] + paths,
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if rev.returncode == 0:
                commit_hash = rev.stdout.strip()
        except Exception:  # noqa: BLE001 — 哈希读取失败不影响提交本体已落库
            pass
        return True, "", commit_hash

    def _path_in_index(self, rel_path: str) -> bool:
        """pathspec 是否有索引条目（add 清单过滤：已 staged rename 的旧侧无条目）。

        探测失败保守返回 True（把路径留在 add 清单里尝试）——add 对零匹配
        pathspec 的 fatal 会按补提交失败安全落回熔断，不放大。
        """
        try:
            ls = subprocess.run(
                ["git", "ls-files", "--", rel_path],
                cwd=str(self._pm.project_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            return ls.returncode == 0 and bool(ls.stdout.strip())
        except Exception:  # noqa: BLE001
            return True

    def _merge_retry_grace_minutes(self) -> float:
        """顺延窗口（分钟）：``mergeback.spec_dir_inflight_grace_minutes``，缺省 30。"""
        # 归一读取器单一落点（code-review item f863e2bbcc3d）：bool/非数字
        # 拒绝并 WARNING 留痕——原裸 float() 会把 true 折成 1.0，再经
        # max(0.0, ·) 静默把窗口缩成 1 分钟且无留痕。
        return max(
            0.0,
            _normalized_float_config(
                self._pm, "mergeback.spec_dir_inflight_grace_minutes", 30
            ),
        )

    def _merge_retry_max_rounds(self) -> int:
        """顺延/重试轮数上限：``mergeback.spec_dir_inflight_max_rounds``，缺省 3。"""
        # 归一读取器单一落点（code-review item f863e2bbcc3d）：bool/非整值
        # 浮点拒绝并 WARNING 留痕，max(1, ...) 收下限不变。
        return max(
            1,
            _normalized_int_config(
                self._pm, "mergeback.spec_dir_inflight_max_rounds", 3
            ),
        )

    def _merge_retry_delay_seconds(self) -> float:
        """重试节拍（秒）：``mergeback.spec_dir_inflight_retry_delay_seconds``，缺省 60。"""
        # 归一读取器单一落点（code-review item f863e2bbcc3d）：bool/非数字
        # 拒绝并 WARNING 留痕，max(5.0, ...) 收下限不变。
        return max(
            5.0,
            _normalized_float_config(
                self._pm, "mergeback.spec_dir_inflight_retry_delay_seconds", 60
            ),
        )

    def _schedule_merge_retry(self, spec_name: str, delay: float) -> None:
        """merge-only 重试排程（D2/task 2.3）：短程无预算定时器范式。

        与 ``_schedule_backoff_retry``（backoff.py:107）同构：``threading.Timer``
        到期回调 ``_on_merge_retry``（仅重试合并、不重派实现 run），定时器登记进
        ``_backoff_timers`` 惰性清理。幂等判重（code-review item 4c4f8b72b917）：
        登记前按 spec_name 查 merge-only 专用判重登记表
        ``_merge_retry_timer_specs``（与退避通道的 ``_backoff_timer_specs`` 形态
        对齐、相互独立），已存在待到期 Timer 则先 cancel 旧 Timer 再登记新
        Timer——同 spec 同时至多一个待到期 merge-only 定时器。不递增
        ``_retry_count``、不递增实现尝试预算（未派生新 run）。MUST NOT 复用
        ``_schedule_transient_recovery``（该通道带 ``agents.transient_*`` 熔断
        与预算语义，语义不同）。
        """
        # 回调闭包携带自身句柄（意图沿 code-review item 68d7471034ca：到期回调
        # _on_merge_retry 据此按身份摘除判重登记）：timer 在闭包体内于调用期才
        # 解析，对齐 backoff.py _schedule_backoff_retry 的闭包先例——构造参数在
        # 构造期求值，若内联 args=(spec_name, timer) 会引用尚未赋值的局部
        # timer，每次排程必抛 UnboundLocalError（code-review item 67f17a09348a）。
        timer = threading.Timer(
            max(0.5, float(delay)),
            lambda: self._on_merge_retry(spec_name, timer),
        )
        timer.daemon = True
        with self._queue_lock:
            # 幂等判重（code-review item 4c4f8b72b917）：判重登记表与 backoff.py
            # _schedule_backoff_retry 的 ``_backoff_timer_specs`` 形态对齐、独立建表
            # （merge-only 专用，不与退避判重共表）。先摘同 spec 旧登记并无条件
            # cancel（对已到期/在途回调是 no-op，不回退已发生的重试；对尚未 start
            # 的 Timer 同样生效），再登记新 Timer——不变式：同 spec 同时至多一个
            # 待到期 merge-only 定时器。原先仅 is_alive 惰性清理后直接 append，旧
            # Timer 未到期窗口内两个 defer 来源先后顺延（如顺延期间 admin 复位
            # ready 重派再遇 retryable merge 失败，或 repair 车道与 full/fast-track
            # 车道先后触发）即叠加第二个 Timer，到期后 _retry_merge_back_only 的
            # 状态守卫（仅看 status==implementing）挡不住并发重入，重复 merge 尝试
            # 经 _defer_merge_back 使 _merge_retry_count 每窗口虚增两次，提前触发
            # 超限 stuck 告警/窗口降级。
            pending = self._merge_retry_timer_specs
            stale = pending.pop(spec_name, None)
            self._backoff_timers = [t for t in self._backoff_timers if t.is_alive()]
            if stale is not None:
                stale.cancel()
            # 在飞登记移至 start 成功之后（code-review item 17f2383a0785，对齐
            # backoff.py _schedule_backoff_retry 的 63b3527d20ca 修复）：本表只经
            # 下方 else 臂 append，锁内不存在「已登记尚未 start」条目，is_alive
            # 清理谓词不会误摘其他线程在飞但尚未启动的定时器——原先锁内先登记
            # 未启动 Timer（is_alive 为 False），并发线程的惰性清理会把它误摘出
            # ``_backoff_timers``，随后该 Timer 照常 start 并到期执行回调，但已
            # 脱离对账（engine 属性与实际在飞定时器不一致，关闭期/测试对账漏算）；
            # 且 backoff 通道同款清理以「表内只含已 start 条目」为前提，本站点
            # 未启动条目会反向让它误摘 merge-retry 在飞定时器。
            pending[spec_name] = timer
        # （code-review item 53c202982773）start 守卫：裸 timer.start() 的启动异常
        # （如环境性 RuntimeError can't start new thread）会沿 _defer_merge_back →
        # _handle_retryable_mergeback_failure → worker 外层 except 转
        # _rollback_failed_dispatch，把一次「仅顺延重试合并」放大成整轮回滚；且
        # _merge_retry_pending 已登记而该通道唯一的自动重试驱动（merge-only
        # Timer）未排成——_recheck_wip_deferred_merges 只扫 _wip_gate_deferred，
        # spec 将悬置 implementing 直至外部巡检。对齐本文件 worker 线程启动守卫
        # 范式（_process_queue 的 Thread.start 同款）：捕获失败、保持登记与定时器
        # 状态一致（摘除死条目 + 清 _merge_retry_pending），再降级走显式重试体——
        # 同步调用 _on_merge_retry 复用既有状态守卫/预算闸门/有界顺延（最坏再排程
        # 一次，_merge_retry_count 递增使顺延受窗口/轮数上限与 stuck 告警兜底），
        # 异常不回灌调用方放大成 run 回滚。
        try:
            timer.start()
        except Exception as e:  # noqa: BLE001 — 环境性启动失败按「未排成」处置
            with self._queue_lock:
                # 判重登记表同步回滚（对齐 _schedule_backoff_retry start 失败路径）：
                # 失败的 Timer 未运行，残留登记只占位（下轮排程会替换），摘除保持
                # 登记表与在飞定时器一致。timer 尚未入 ``_backoff_timers``（start
                # 成功后才登记，code-review item 17f2383a0785），无需摘除。
                if self._merge_retry_timer_specs.get(spec_name) is timer:
                    self._merge_retry_timer_specs.pop(spec_name, None)
            try:
                self._pm.state_machine.update_spec(
                    spec_name, {"_merge_retry_pending": False},
                )
            except Exception as we:
                self._pm.logger.warning(
                    "pm_engine",
                    f"merge 重试排程失败清账写入 '{spec_name}'（非阻塞）: {we}",
                )
            self._pm.logger.warning(
                "pm_engine",
                f"merge-only 重试定时器启动失败 '{spec_name}' — 已摘除判重登记并清"
                f"_merge_retry_pending，改走显式重试: {type(e).__name__}: {e}",
            )
            try:
                self._on_merge_retry(spec_name)
            except Exception as re_err:  # noqa: BLE001 — 重试体异常不回灌调用方
                self._pm.logger.error(
                    "pm_engine",
                    f"merge 显式重试异常 '{spec_name}': "
                    f"{type(re_err).__name__}: {re_err}",
                )
            return
        else:
            # start 成功后再入在飞登记表（code-review item 17f2383a0785）：与锁内
            # 惰性清理谓词（is_alive）口径一致——表内只含已 start 的定时器，清理
            # 不会误摘在飞未启动条目，关闭期/测试对账不再漏算；形态与 backoff.py
            # _schedule_backoff_retry 同款（append 在锁内执行，与其并发论证一致）。
            with self._queue_lock:
                self._backoff_timers.append(timer)
        self._pm.logger.info(
            "pm_engine",
            f"merge-only 重试已排程 '{spec_name}'（{int(max(0.5, float(delay)))}s，"
            f"不重派实现 run、不计实现预算）",
        )

    def _on_merge_retry(self, spec_name: str, timer=None) -> None:
        """merge 重试定时器到期回调（D2）：仅重试合并，不重派实现 run。

        与 backoff 家族回调（``_on_instant_fail_recovery`` 等）同构：收尾触发
        ``_process_queue`` 释放并发槽语义。

        判重登记即时回收（code-review item 68d7471034ca，对齐 backoff.py
        ``_on_backoff_retry`` 的到期摘除口径）：到期发起时即按身份摘除
        ``_merge_retry_timer_specs[spec_name]``（仅当登记仍指向本定时器——
        并发重排已换上新登记时不误摘，与排程侧 start 失败回滚分支同款身份
        守卫），死 Timer 条目不再滞留到同 spec 下次重排的 stale pop 或
        daemon 重启。start 失败降级路径的同步直调不传 timer（默认 None，
        登记已被该路径先行摘除），摘除为 no-op。
        """
        with self._queue_lock:
            if timer is not None and self._merge_retry_timer_specs.get(
                spec_name
            ) is timer:
                self._merge_retry_timer_specs.pop(spec_name, None)
        self._pm.logger.info(
            "pm_engine",
            f"merge 重试定时器到期 '{spec_name}' — 仅重试合并（不重派实现 run）",
        )
        # 重试体异常兜底（code-review item 21409cdc815b，补齐兄弟路径防御
        # 对称——同方法上方 start 失败降级路径的同款 try/except（
        # _schedule_merge_only_retry 降级分支）、WIP 周期消费者
        # _recheck_wip_deferred_merges 的逐条 try）：_retry_merge_back_only
        # 内部仍有可抛的真实 IO 点（预算闸门 _check_impl_budget_exhausted
        # 的裸 read_one、_finalize_merge_success 收口转移），异常穿出回调
        # 进入 Timer 线程以 traceback 收场且该链不再排程新 Timer——
        # logger.error 记审计后交由周期消费者接手，与 start 失败降级路径
        # 口径一致。
        try:
            self._retry_merge_back_only(spec_name)
        except Exception as e:  # noqa: BLE001 — 重试体异常不回灌 Timer 线程
            self._pm.logger.error(
                "pm_engine",
                f"merge-only 重试体异常 '{spec_name}'"
                f"（交由周期消费者接手）: {type(e).__name__}: {e}",
            )
        finally:
            # _process_queue 单独窄捕（code-review item 581b09e1159c，对齐
            # backoff.py/repair_lane.py 同族 finally 窄捕范式）：与上方重试体
            # 兜底同源——finally 内再抛会顶替原始异常且只落 stderr 不进结构化
            # 日志；队列泵失败非阻塞，WARNING 留痕，MUST NOT 穿出 finally。
            try:
                self._pm._process_queue()
            except Exception as pq_err:  # noqa: BLE001 — 队列泵失败非阻塞
                self._pm.logger.warning(
                    "pm_engine",
                    f"_process_queue after merge-retry callback failed for "
                    f"'{spec_name}'（非阻塞）: {type(pq_err).__name__}: {pq_err}",
                )

    def _retry_merge_back_only(self, spec_name: str) -> bool:
        """merge-only 重试体（D2/task 2.4/2.6）：重试合并而非重派实现。

        预算耗尽 MUST NOT 被本通道绕过（task 2.6）：先经 ``_check_impl_budget_exhausted``
        （与派发前预算闸门同一判据；对照定位用方法名，勿写裸行号）——耗尽时该闸门自行置 blocked +
        写 ``impl_budget_exhausted`` 告警（人工通道），本通道不再尝试合并。本路径
        未派生新实现 run（D3）：**不递增** 实现尝试预算，也**不需要** ``bump_impl_budget(-1)``
        事后回退（无计数可退；``_reconcile_impl_budget`` 以 runs 实际计数对账，
        本条路径不产生新 run 产物，不构成偏差）。

        Returns: True = 真正执行了 merge-only 合回（走到 ``_finalize_merge_success``
        收口）；False = 本次未执行合并（状态守卫跳过/无分支锚点/预算闸门/合并失败
        各通道）——调用方据此闸门告警闭环：守卫 2.1a 跳过时条目可能是人工已推进
        implemented，不得把人工动作记成「自动合回成功」。
        """
        wm = self._pm.agent_runner.worktree_manager
        # 入口读取守卫（code-review item d9a7315bce20，对齐同文件
        # _handle_merge_back_real_failure 入口读取同款守卫）：read_one 是
        # flock+read_all 真实文件 IO，本方法作为 merge-only 重试 Timer 回调体，
        # 裸调瞬时 OSError 会杀死回调且不再排程新 Timer（worker 失败链复用时
        # 则沿外层 except 落入 _rollback_failed_dispatch），MUST NOT 放大——
        # logger.error 记审计后按 False 返回（本次未执行合并，交由周期消费者
        # 处置）。
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.error(
                "pm_engine",
                f"merge 重试读取 spec 现场失败 '{spec_name}'"
                f"（放弃本轮合并重试，交由周期消费者处置）: "
                f"{type(e).__name__}: {e}",
            )
            return False
        # ── 状态守卫（evo-add-wip-defer-merge-retry-consumer 2.1a，两层守卫
        # 的第一层）── status 非 implementing 即跳过并清账后返回：人工/admin
        # 已把条目推进（如 orphaned_state 处置复位 ready、验证链推进
        # testing/implemented）后，迟到的 merge-only 重试不得再动它（重复合并
        # /非法状态转移）。守卫只看 status、不看 _wip_gate_deferred：既有
        # spec_dir_inflight 顺延定时器链的条目仅带 _merge_retry_pending 不带
        # 新标志，既有测试亦不带标志直调，MUST 继续可用。
        if (entry.get("status") or "") != "implementing":
            try:
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "_merge_retry_pending": False,
                        "_merge_retry_count": 0,
                        "_merge_retry_first_at": None,
                        "_wip_gate_deferred": False,
                    },
                )
            except Exception as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"merge 重试跳过清账失败 '{spec_name}'（非阻塞）: {e}",
                )
            self._pm.logger.info(
                "pm_engine",
                f"merge 重试 '{spec_name}' 跳过：status="
                f"{entry.get('status') or '无'} 非 implementing"
                f"（条目已被人工/admin 推进，不重复合并），顺延/等待记账已清账",
            )
            return False
        branch = entry.get("branch")
        if not branch:
            # 结构化告警落盘（code-review item 3e5c9573a30c）：对齐 stuck 通道
            # （_report_mergeback_spec_dir_inflight_stuck / _report_mergeback_wip_
            # defer_stuck）的 admin store 可见性，消除「日志即告警」依赖。状态
            # 不动（保持 implementing 等待，分支锚点缺失无记账可写），
            # state_updates 传空 dict＝零字段更新；任何异常由骨架吞并仅 WARNING
            # （非阻塞）。
            self._emit_mergeback_alert(
                spec_name,
                "mergeback_branch_anchor_missing",
                {},
                "mergeback 分支锚点缺失状态更新跳过（零字段，非阻塞）",
                (
                    f"merge 重试 '{spec_name}' 无分支锚点 — 无法仅重试合并，"
                    f"保持 implementing 等待人工处置（已写 admin 告警）"
                ),
                (
                    f"SPEC '{spec_name}' merge-only 重试无分支锚点（branch 字段"
                    f"缺失）：无法仅重试合并，保持 implementing 等待人工处置"
                    f"（_merge_retry_count="
                    f"{entry.get('_merge_retry_count', 0)}）。"
                    f"周期消费者对该条目的自动接手至多一次，此后静默悬置。"
                ),
                {
                    "branch": None,
                    "_merge_retry_count": entry.get("_merge_retry_count", 0),
                },
                (
                    "确认该 spec 实现分支是否落盘（worktree 已清理仅留分支）；"
                    "人工完成合并，或复位 ready 重新放行实现车道"
                ),
            )
            return False
        # 预算闸门（D2/task 2.6）：同派发前闸门，阻塞则不再尝试（闸门自身置 blocked+告警）
        if self._pm._check_impl_budget_exhausted(spec_name):
            self._pm.logger.warning(
                "pm_engine",
                f"merge 重试 '{spec_name}' 触发实现预算闸门 — 已 blocked/告警，"
                f"不再重试合并（D2 不绕过 impl_budget_exhausted）",
            )
            return False
        try:
            # 重试计数上下文透传（evo-daemon-errors-selfheal-exemption 2.1）：
            # 本方法只被 merge-only 重试链（Timer 回调 _on_merge_retry、WIP
            # 周期消费者 _recheck_one_wip_deferred、归档残留自愈重放）调用，
            # 到达此处的合回均为重试尝试——条目顺延记账（首阻拦截现场返回值
            # 链路承载）在场即非首阻，wip 闸门 escalate 拦截出口据此把重复
            # ERROR 降级聚合 INFO（首条拦截已在首轮落 ERROR）。读取失败兜底
            # 缺省：0/None = 按 ERROR 落行（fail-open 回首阻取证形态）。
            merge_info = wm.merge_back_from_branch(
                branch,
                merge_retry_count=entry.get("_merge_retry_count", 0) or 0,
                merge_retry_first_at=entry.get("_merge_retry_first_at"),
            )
            merge_ok, merge_error = merge_info
        except Exception as e:
            self._pm.logger.error(
                "pm_engine",
                f"merge 重试异常 '{spec_name}'（branch '{branch}'）: {e}",
            )
            return False
        if merge_ok:
            # 合并成功：清顺延记账（_finalize_merge_success 内收口）并推进 implemented
            self._finalize_merge_success(
                spec_name,
                entry.get("implementer_run"),
                branch,
                merge_info,
                list(getattr(wm, "last_stash_pop_conflicts", []) or []),
            )
            return True
        # ── 失败仍为 wip 阻断形态（evo-add-wip-defer-merge-retry-consumer
        # 2.1b）── 交回等待记账（计数 +1、超限降级），MUST NOT 落入既有可重试
        # 分类/指纹熔断：主路径对 wip_gate_blocked 有同型旁路先例（wip 阻断是
        # 「前置拦截」而非「merge 失败」，熔断会把「等待人工清 WIP」误记成
        # merge 连败而冻结 spec）。旁路只看 merge_info.wip_gate_blocked、不看
        # _wip_gate_deferred 标志（code-review item b73f2a8e42d5）：spec_dir_
        # inflight 顺延条目（仅 _merge_retry_pending）经 merge-only 重试撞上
        # WIP 阻断时同样不得按 merge 真失败记账——无标志条目落既有失败路径会
        # 进 _handle_merge_back_real_failure 记 _merge_streak（指纹熔断 blocked
        # /ready 降级清锚点重派），与主路径豁免语义不一致；
        # _record_wip_defer_retry_failure 内部落 _wip_gate_deferred 标志转等待
        # 车道。真内容冲突（非 wip 形态）不在此列——按设计走既有失败路径，
        # 不尝试自动解决内容冲突。
        if getattr(merge_info, "wip_gate_blocked", False):
            self._record_wip_defer_retry_failure(
                spec_name, merge_info, merge_error, branch
            )
            return False
        # 带标志条目落**非 wip** 失败（真内容冲突等）：等待到此结束——先清
        # 标志再走既有失败路径。MUST 先清：既有路径会把条目降级 ready/重派
        # 新实现 run，陈旧标志会让周期消费者在恢复 run 在飞期间触发
        # merge-only 重试（把半成品分支过早合入主树，与在飞 run 收尾竞态——
        # 与 boot 复位写点同一不变式）。
        if entry.get("_wip_gate_deferred"):
            try:
                self._pm.state_machine.update_spec(
                    spec_name, {"_wip_gate_deferred": False},
                )
            except Exception as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"WIP 等待标志清除失败 '{spec_name}'（非阻塞）: {e}",
                )
        # 再次顺延（有界，自首轮起算）或真失败（fail-open 回既有通道）
        if self._handle_retryable_mergeback_failure(spec_name, merge_info, merge_error, branch):
            return False
        self._handle_merge_back_real_failure(
            spec_name, merge_info, merge_error, branch
        )
        return False

    # ── WIP 延迟合回周期消费者（evo-add-wip-defer-merge-retry-consumer 2.1）──

    @staticmethod
    def _wip_defer_over_limit(count: int, first_f: float, now: float) -> bool:
        """WIP 等待是否超限：窗口（自首阻起算 ≥90 分钟）或轮数（≥6 次）任一命中。

        admin_monitor 豁免判据（2.3）用同一常量的反向谓词（计数<6 且窗口
        <90 分钟），两处 MUST 保持同一口径——超限即「降级人工 + 豁免自动失效」。
        """
        window_exceeded = (now - first_f) / 60.0 >= WIP_DEFER_WINDOW_MINUTES
        return window_exceeded or count >= WIP_DEFER_MAX_ROUNDS

    def _recheck_wip_deferred_merges(self) -> None:
        """周期复查带 WIP 等待标志的 spec（主循环 120 秒节拍调用，2.1/2.2）。

        筛选（两层守卫的第二层）：只对 ``_wip_gate_deferred`` 为真的条目动作；
        ``status=implementing`` 才进入重试，非 implementing 的带标志条目
        （人工/admin 已推进或复位）不重试，但清掉陈旧标志（复位写点不经
        side-car 字段，否则标志存活到重派的新 run、在飞期间误触发合并）。
        逐条 merge-only 重试：重叠文件已干净（人工已提交/
        stash 主树 WIP）即成功走 ``_finalize_merge_success``（implemented
        推进 + 标志清账）并显式闭环 ``mergeback_wip_overlap`` 告警；失败仍为
        wip 阻断则计数 +1（``_retry_merge_back_only`` 内 2.1b 分支），超限
        降级人工处置告警并停止自动重试。

        主树串行化说明：merge-only 体对主树的全部触达（预演闸/WIP 闸/
        stash→merge→pop）都在 ``merge_back_from_branch`` 的 ``_main_tree_lock``
        内（mergeback.py:73），与本方法调用方（daemon 主循环单线程）共同保证
        逐条顺序执行——与人工 merge 并发时由锁串行，人工先行则状态守卫跳过。

        任何异常都不中断扫描（其余条目继续）。
        """
        try:
            specs = self._pm.state_machine.read_all() or {}
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine", f"WIP 等待复查扫描失败（本轮跳过，非阻塞）: {e}",
            )
            return
        for name, entry in specs.items():
            if not entry.get("_wip_gate_deferred"):
                continue
            if (entry.get("status") or "") != "implementing":
                # 安全不变式兜底：标志生命周期不变式是「implementing+带标志 ⇒
                # 无在飞实现 run」，但手动/panel 重派与 admin 处置复位经
                # update_spec/transition 写 ready 不触达 side-car 字段（boot
                # 复位写点正因如此才需要显式清）。运行期见到非 implementing 的
                # 带标志条目即陈旧标志，同守卫 2.1a 的受保护、非阻塞更新清账
                # 后跳过——否则标志存活进重派的新 run（ready→implementing
                # 写点不清标志），下一拍 implementing+带标志即触发 merge-only
                # 重试，把半成品分支过早合入主树、与在飞 run 收尾竞态。
                # 无标志的 spec_dir_inflight _merge_retry_pending 链路已在
                # 上方筛掉，不经此清账。
                try:
                    self._pm.state_machine.update_spec(
                        name,
                        {
                            "_merge_retry_pending": False,
                            "_merge_retry_count": 0,
                            "_merge_retry_first_at": None,
                            "_wip_gate_deferred": False,
                        },
                    )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"WIP 等待标志陈旧清账失败 '{name}'（非阻塞）: {e}",
                    )
                self._pm.logger.info(
                    "pm_engine",
                    f"WIP 等待复查 '{name}' 跳过：status="
                    f"{entry.get('status') or '无'} 非 implementing"
                    f"（人工/admin 已推进，不重复合并），陈旧标志已清账",
                )
                continue
            try:
                self._recheck_one_wip_deferred(name, entry)
            except Exception as e:
                self._pm.logger.warning(
                    "pm_engine", f"WIP 等待复查异常 '{name}'（非阻塞）: {e}",
                )

    def _recheck_one_wip_deferred(self, spec_name: str, entry: dict) -> None:
        """单条带标志条目的周期复查（2.1）：超限先降级，未超限才重试。"""
        now = time.time()
        count, first_f = self._parse_defer_accounting(entry, now)
        # 超限（窗口 ≥90 分钟或轮数 ≥6）：停止自动重试，降级人工处置告警
        # （现场标志保留供人工与取证；orphaned_state 豁免随之自动失效）。
        if self._wip_defer_over_limit(count, first_f, now):
            self._report_wip_defer_stuck_once(
                spec_name, count, int(first_f),
            )
            return
        self._pm.logger.info(
            "pm_engine",
            f"WIP 等待复查 '{spec_name}'（第 {count + 1} 次自动 merge-only 重试，"
            f"首阻 {int(first_f)}）",
        )
        before_status = entry.get("status")
        merged = self._retry_merge_back_only(spec_name)
        # 取证读取守卫（code-review item 009eca8a3fdd）：read_one 是
        # flock+read_all 真实文件 IO，此处读取失败若裸穿出本方法，仅被
        # _recheck_wip_deferred_merges 的逐条 except WARNING 留痕——而
        # _wip_gate_deferred 已被 _finalize_merge_success 成功清账段解除，
        # 周期消费者下一拍即因标志不在场 continue，自动合回的告警闭环
        # （_resolve_wip_overlap_alert）全仓仅本方法一处消费点，永久跳过即
        # mergeback_wip_overlap 告警对已自动解除的场景持续召唤 admin。
        try:
            after = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 取证读取失败不丢告警闭环
            # merged=True 的契约即已走到 _finalize_merge_success 收口，不必再
            # 依赖 after.status 直接闭环；保留 merged 前置闸：守卫 2.1a 跳过
            # （人工已推进）时本次并未合回，不得把人工动作记成「自动合回，
            # 无需人工处置」。
            if merged and before_status == "implementing":
                self._resolve_wip_overlap_alert(spec_name)
            else:
                self._pm.logger.warning(
                    "pm_engine",
                    f"WIP 等待复查取证读取失败 '{spec_name}'"
                    f"（本次未合回，不闭环告警）: {type(e).__name__}: {e}",
                )
            return
        if (
            merged
            and before_status == "implementing"
            and (after.get("status") or "") == "implemented"
        ):
            # 自动合回成功：显式闭环 mergeback_wip_overlap 告警
            # （stuck-signal-hygiene 处置记录范式，result=resolved）。以
            # merged 为闸：守卫 2.1a 跳过（人工已推进 implemented）时本次
            # 并未合回，不得把人工动作记成「自动合回，无需人工处置」。
            self._resolve_wip_overlap_alert(spec_name)

    def _notify_once(self, dedupe_set: set, spec_name: str) -> bool:
        """告警「至多一次」去重单一落点（code-review item 71b835085154）。

        「in 检查 + add 占位」在 ``_queue_lock``（RLock，同类定时器判重表已
        复用该锁）内原子完成——daemon 主循环复查与重试失败 Timer 链两条线程
        并发通过裸检查时，会把同一超限条目重复登记为多条 major 告警。返回
        True 才真正发告警；锁内只做集合读写，告警 IO（AdminStore append）
        留在锁外由调用方执行。
        """
        with self._queue_lock:
            if spec_name in dedupe_set:
                return False
            dedupe_set.add(spec_name)
            return True

    def _report_wip_defer_stuck_once(
        self, spec_name: str, count: int, first_at: int,
    ) -> None:
        """超限降级告警（daemon 生命周期内每条目至多一次，防周期节拍刷屏）。"""
        if not self._notify_once(self._wip_defer_degrade_notified, spec_name):
            return
        self._report_mergeback_wip_defer_stuck(spec_name, count, first_at)

    def _record_wip_defer_retry_failure(
        self, spec_name: str, merge_info, merge_error: str, branch: str,
    ) -> None:
        """WIP 等待条目重试仍被阻断：计数 +1（首阻时刻沿用），超限降级。"""
        # 入口读取守卫（code-review item 9e23c4252c73，对齐同文件
        # _defer_merge_back / _retry_merge_back_only / _handle_merge_back_real_
        # failure 的 d9a7315bce20 同款守卫）：read_one 是 flock+read_all 真实
        # 文件 IO，本方法被实现 worker 失败链（_defer_merge_back →
        # _assess_archive_residue_selfheal → _retry_merge_back_only）与
        # merge-only 重试 Timer 回调两条链共享，裸调瞬时 OSError 在 worker
        # 路径沿外层 except 落入 _rollback_failed_dispatch（把「仅顺延等待、
        # 保留分支锚点」的处置放大成 ready 回滚并清空 branch 锚点），沿 Timer
        # 回调外溢则该链不再排程新 Timer，MUST NOT 放大——logger.warning 留痕
        # 后按空条目继续（首阻缺省=now 的记账未生效语义；下方
        # bump_counters/update_spec 各自守卫照常）。
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"WIP 等待重试失败分类读取 spec 现场失败 '{spec_name}'"
                f"（按空条目继续记账与降级处置）: {type(e).__name__}: {e}",
            )
            entry = {}
        now = time.time()
        # first_at 非计数字段，沿用单一落点解析值；count 改走锁内原子递增
        # （bump_counters 返回写后值，code-review item 6c89067c172a）：原先
        # 「read_one 读 → 算 +1 → update_spec 写回」两段式，与主路径顺延
        # 记账、rollback.py 写点并发时丢递增、超限降级晚触发（同型修复见
        # repair_lane._fallback_after_repair）。
        _, first_f = self._parse_defer_accounting(entry, now)
        # 记账失败不阻塞 WIP 顺延处置链（code-review item 941b22736836，与
        # _defer_merge_back / _handle_merge_back_real_failure 同批收口）：
        # 失败时按读取侧旧值+1 内存参与超限判定（本轮失败仍计数；与
        # _defer_merge_back / _handle_merge_back_real_failure 同型兜底同一
        # 约定——code-review item 26abcb1efb91 统一同型兜底口径，防后续单侧
        # 修改漂移），WARNING 留痕后照常落标志与告警，不让记账 IO 异常打断
        # 降级处置。
        try:
            count = self._pm.state_machine.bump_counters(
                spec_name, {"_merge_retry_count": 1}
            ).get("_merge_retry_count", 0)
        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
            count = self._bump_fallback_count(
                spec_name, "_merge_retry_count", e,
                entry=entry, warn_label="WIP 等待轮数",
                warn_tail="按读取侧旧值+1 继续",
            )
        overlap = list(getattr(merge_info, "wip_overlap", []) or [])
        # overlap 清单有界展示（code-review item c328fbd8bd97，对齐同函数
        # merge_error 的 [:160] 截断口径）：主树大范围脏（如整目录未提交）时
        # overlap 可达数百条路径，整列表内插进 STATE error 字段无界膨胀（每轮
        # 顺延重试叠加写一次，dashboard/admin 展示随之膨胀）。STATE error 只
        # 留前 10 条 + 总数摘要，完整清单走下方 logger.info 留痕。
        overlap_display = (
            f"{overlap[:10]}…共 {len(overlap)} 个" if len(overlap) > 10 else overlap
        )
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    # 标志保持 True（仍在等待），error 叠加最新轮次供取证
                    "_wip_gate_deferred": True,
                    # _merge_retry_count 已由上方 bump_counters 原子递增落盘，
                    # 此处不再并写（防并发写回互相覆盖丢增量）
                    "_merge_retry_first_at": int(first_f),
                    "error": (
                        f"mergeback wip overlap deferred "
                        f"(retry {count}/{WIP_DEFER_MAX_ROUNDS}, "
                        f"first_blocked={int(first_f)}): files={overlap_display} "
                        f"{str(merge_error)[:160]}"
                    ),
                },
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"WIP 等待记账写入失败 '{spec_name}'（非阻塞）: {e}",
            )
        self._pm.logger.info(
            "pm_engine",
            f"WIP 等待重试仍被阻断 '{spec_name}'（{count}/{WIP_DEFER_MAX_ROUNDS} 轮，"
            f"首阻 {int(first_f)}）—— 主树 WIP 未清理，继续等待；"
            f"重叠文件完整清单（{len(overlap)} 个）: {overlap}",
        )
        if self._wip_defer_over_limit(count, first_f, now):
            self._report_wip_defer_stuck_once(spec_name, count, int(first_f))

    def _resolve_wip_overlap_alert(self, spec_name: str) -> None:
        """显式闭环 mergeback_wip_overlap 告警（2.1）。

        沿用 stuck-signal-hygiene 处置记录范式：AdminStore 写 kind=disposition、
        ``result=resolved`` 处置记录（infra_classify.py 审计留痕先例）——自动
        合回成功即闭环，Administrator 不再被该信号召唤。任何异常不阻塞收口。
        """
        try:
            from core.admin_store import AdminStore, DISPOSITION

            store = AdminStore(self._pm.project_root, self._pm.logger)
            store.append(
                {
                    "kind": DISPOSITION,
                    "signal_type": "mergeback_wip_overlap",
                    "spec": spec_name,
                    "severity": "major",
                    "description": (
                        f"SPEC '{spec_name}' 主树 WIP 重叠已解除：周期消费者 "
                        f"merge-only 重试成功，spec 推进 implemented，"
                        f"mergeback_wip_overlap 告警闭环（自动合回，无需人工处置）"
                    ),
                    "action_taken": (
                        "等待期内主树重叠改动已被清理（提交/stash），"
                        "自动 merge-only 重试成功并走 _finalize_merge_success 收口"
                    ),
                    "result": "resolved",
                    "recommended_action": "",
                    "summary": f"wip defer auto-merge resolved: {spec_name}",
                    "admin_run_id": f"wip-defer-consumer:{spec_name}",
                }
            )
            self._pm.logger.info(
                "pm_engine",
                f"mergeback_wip_overlap 告警已闭环（result=resolved）: '{spec_name}'",
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"mergeback_wip_overlap 告警闭环失败 '{spec_name}'（非阻塞）: {e}",
            )

    def _merge_audit_agent_type(self, spec_name: str) -> str:
        """merge 失败熔断/成功收口审计 transition 的 agent_type 分流（code-review
        item a2f42d8b2b50）。

        _handle_merge_back_real_failure 与 _finalize_merge_success 被 worker
        失败链与 merge-only 重试链共享，后者的条目来源还包括 fast-track/repair
        车道的 _defer_merge_back（判据与 _handle_merge_back_real_failure ready
        降级分支的 _enqueue_front 车道分流同款）：fast-track mode spec 的审计
        归因记 "fast-track"（与 fast_track.py 全车道 transition 恒记 fast-track
        的既有口径一致），其余维持 "implementer"。仅影响 STATE 审计归因，不影
        响状态机行为；读侧异常按保守默认回 "implementer"。
        """
        try:
            from core.spec_mode import read_spec_mode

            if read_spec_mode(self._pm.project_root, spec_name) == "fast-track":
                return "fast-track"
        except Exception:
            pass
        return "implementer"

    def _handle_merge_back_real_failure(
        self, spec_name: str, merge_info, merge_error: str, branch: str
    ) -> None:
        """merge-back 真失败：指纹熔断记账 + repair/ready 降级（D2 fail-open 通道）。

        从 ``_run_agent_worker`` 提取（task 0.2 插点之后、非可重试形态的唯一出口），
        供实现 run 失败分支与 merge-only 重试点复用同一判定基准。rehearsed /
        wip_gate_blocked / 可重试形态均已在调用方早退，本方法只处理真失败。
        """
        # 入口读取守卫（code-review item d9a7315bce20，复用同方法 bump_counters
        # 941b22736836 / update_spec 2e1cb19c63c2 守卫范式）：read_one 是
        # flock+read_all 真实文件 IO，本方法被 worker 失败链与 merge-only 重试
        # Timer 回调共享，裸调瞬时 OSError 在 worker 路径沿外层 except 落入
        # _rollback_failed_dispatch（指纹熔断/repair/ready 三段失败分类整体
        # 跳过、白烧一整轮实现 run），沿 Timer 回调外溢则该链不再排程新 Timer，
        # MUST NOT 放大——logger.error 记审计后放弃本轮失败分类（交由周期
        # 消费者/在飞收尾处置）。
        try:
            spec_entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.error(
                "pm_engine",
                f"merge-back 失败分类读取 spec 现场失败 '{spec_name}'"
                f"（放弃本轮失败分类，交由周期消费者/在飞收尾处置）: "
                f"{type(e).__name__}: {e}",
            )
            return
        fp = self._pm._merge_fingerprint(merge_error)
        prev_fp = spec_entry.get("_merge_fp")
        # final_error 有界截断（code-review item 3952b51f0045，对齐
        # _clip_failure_text 单一落点口径）：fp 为短指纹无膨胀面，merge_error
        # 原文可达数 KB，下方冲突留痕/熔断/ready 降级三个 STATE error 写点
        # 共用本值，统一在构造点截断；完整原文已由 worktree_manager 失败
        # 出口（mergeback.py `Merge failed for branch ...`）logger 留痕。
        final_error = f"Merge-back failed (fp={fp}): {_clip_failure_text(merge_error)}"
        # _merge_streak 走锁内原子递增（bump_counters 返回写后值参与阈值判定，
        # 仿 repair_lane._fallback_after_repair 对 _retry_count 的同型修复，
        # code-review item 6c89067c172a）：原先「read_one 读 → 算 +1 → 并进
        # update_spec 写回」读与写分处两次 STATE 锁临界区，merge-only 重试
        # 定时器、WIP 周期消费者与 worker 失败链并发进入同一 spec 时各持相同
        # 旧值写回、丢一次递增，同指纹熔断晚一轮触发、多烧一整轮实现 run。
        # 指纹切换属重置语义（绝对写 1，无丢增量面），不 bump；落盘分两路：
        # repair 出口在派发前即时补写（_dispatch_repair_lane 只写 _repair_*
        # 轮次字段、不触达本组字段），其余出口经既有 not streak_bumped 路径
        # 绝对写回（streak_bumped=True 时各分支不再并写该字段）。
        if prev_fp == fp:
            # 记账失败不阻塞熔断分类（code-review item 941b22736836，对齐
            # 「记账失败不阻塞失败分类」先例）：递增未落盘时按读取侧旧值+1
            # 内存参与阈值判定（本轮失败仍计数；与 _defer_merge_back 对
            # _merge_retry_count 的同型兜底同一约定——code-review item
            # d204a091eb61 统一两处口径，防后续单侧修改漂移），streak_bumped
            # 置 False——下方各分支经既有 not streak_bumped 路径绝对写回，尽力
            # 补落盘。
            # OSError 沿 worker 外层 except 逃逸会把指纹熔断/repair/ready
            # 三段失败分类整体跳过，白烧一整轮实现 run，MUST NOT 放大。
            try:
                streak = self._pm.state_machine.bump_counters(
                    spec_name, {"_merge_streak": 1}
                ).get("_merge_streak", 0)
                streak_bumped = True
            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                streak = self._bump_fallback_count(
                    spec_name, "_merge_streak", e,
                    entry=spec_entry, warn_label="merge 熔断 streak",
                )
                streak_bumped = False
        else:
            streak = 1
            streak_bumped = False

        # 状态回写保护（fix-startup-double-dispatch）：
        # merge-back 失败回写 ready 前，检查 spec 当前状态——若已在
        # testing/implemented 且存在活跃 tester run，不降级 ready，
        # 只记录冲突并待验证结束后统一处置（避免覆写在飞验证态）。
        current_status = (spec_entry or {}).get("status", "")
        active_tester = (spec_entry or {}).get("tester_run")
        if current_status in ("testing", "implemented") and active_tester:
            self._pm.logger.warning(
                "pm_engine",
                f"Merge-back failed for '{spec_name}' but spec is in "
                f"'{current_status}' with active tester run {active_tester} "
                f"— not downgrading to ready, conflict logged",
            )
            # 记录冲突但不降级状态，保持 testing/implemented。
            # streak 已由 bump_counters 原子递增落盘时不再并入 update_spec
            # （防并发写回互相覆盖丢增量），仅指纹切换重置路径补绝对写。
            conflict_updates: dict = {"error": final_error, "_merge_fp": fp}
            if not streak_bumped:
                conflict_updates["_merge_streak"] = streak
            # 终态 error 写盘前冻结复查（code-review item 47ee3b3a706a，见
            # _error_write_frozen_recheck，对齐 merge 熔断收尾补写点同族用法）：
            # conflict_updates 仅含 error/_merge_fp 无 status 键，冻结剥离对它
            # 不设防——bump_counters 到本写点之间的并发冻结窗口内直接覆写冻结
            # error（内嵌「原状态 X」解冻还原锚点丢失）。已冻结即放弃冲突留痕
            # 写，维持本分支既有 return（不降级状态，冻结现场保留待人工解冻）。
            if self._error_write_frozen_recheck(
                spec_name, "merge-back 冲突留痕"
            ):
                return
            # 失败收尾 update_spec 守卫（code-review item 2e1cb19c63c2，复用
            # 同方法 bump_counters 的 941b22736836 守卫范式）：update_spec 是
            # flock+read_all+write_all 真实文件 IO，本方法被 worker 失败链与
            # merge-only 重试 Timer 回调共享，裸调瞬时 OSError 会沿 worker 外层
            # except 落入 _rollback_failed_dispatch（冲突留痕丢失且未被覆盖的
            # testing/implemented 态被通用回滚扰动）、沿 Timer 回调外溢则该链
            # 不再排程新 Timer，MUST NOT 放大——logger.error 记审计后维持本
            # 分支既有 return（不降级状态，交由在飞验证收尾/周期消费者处置）。
            try:
                self._pm.state_machine.update_spec(spec_name, conflict_updates)
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"merge-back 冲突留痕写盘失败 '{spec_name}'"
                    f"（不降级状态，交由在飞验证收尾/周期消费者处置）: "
                    f"{type(e).__name__}: {e}",
                )
            return

        # 配置侧归一经 repair_lane._merge_breaker_threshold 单一落点
        # （code-review item bba1be087ad5 收敛三处同型复制：原 31e28743fe1c
        # 防御语义不变——字符串/null 配置不裸用于比较、None 判空而非 or
        # 兜底、非法回退 2、下限收敛 1——归一规则调整只改读取器一处）。
        breaker_threshold = _merge_breaker_threshold(self._pm)
        if streak >= breaker_threshold:
            # 熔断触发：blocked 后 repair 通道一并停止
            # （spec-merge-circuit-breaker：repair 不绕过熔断）。
            # fix-observability-gaps 2.2：merge 熔断 blocked（自动降级路径）
            # transition 返回值校验（code-review item f3a8a1249ede，对齐
            # fast_track.py _reconcile_and_merge 的 40292d21fd97 同型收口）：
            # 并发冻结窗口内 transition 失败（目标态已被并发写者推进或
            # freeze_for_human 冻结）时保留现场早退——否则下方清账照常落盘，
            # 冻结 error（内嵌「原状态 X」供 parse_orig_status 解冻还原）被
            # 覆盖后人工解冻无法还原原状态，_retry_count 清零抹掉现场计数。
            # transition IO 守卫（code-review item 2a9a4f66c7a7，对齐本方法
            # 入口 read_one d9a7315bce20 / bump_counters 941b22736836 /
            # update_spec 2e1cb19c63c2 的「MUST NOT 放大」包裹口径）：熔断
            # 出口的 transition 是真实 STATE 文件 IO，瞬时 OSError 裸调穿出
            # ——worker 路径沿外层 except 转 _rollback_failed_dispatch，同因
            # 熔断冻结被通用 ready 回滚取代（已 bump 的 _merge_streak 与熔断
            # 意图落空并多烧整轮实现 run）；merge-only 重试 Timer 路径则回调
            # 崩溃、该链不再排程新 Timer。logger.error 记审计后 return（
            # blocked 未落位时交由既有周期消费者/在飞收尾接手）。
            try:
                blocked_transitioned = self._pm.state_machine.transition(
                    spec_name, "blocked",
                    trigger_run_id=None,
                    # 审计归因按 spec 实现模式分流（code-review item a2f42d8b2b50，
                    # _merge_audit_agent_type 注释详述）：merge-only 重试链条目可
                    # 来自 fast-track/repair 车道顺延，fast-track spec 不再记失真
                    # 的 implementer。
                    agent_type=self._merge_audit_agent_type(spec_name),
                    channel="auto",
                )
            except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"merge 熔断 transition 到 blocked IO 失败 '{spec_name}'"
                    f"（熔断未落位，交由既有周期消费者/在飞收尾接手）: "
                    f"{type(e).__name__}: {e}",
                )
                return
            if not blocked_transitioned:
                self._pm.logger.warning(
                    "pm_engine",
                    f"merge 熔断但 transition 到 blocked 失败（并发写者已推进/"
                    f"冻结），保留计数与 error 现场待收口重试/审计: {spec_name}",
                )
                return
            # _retry_count: 0 是重置语义（绝对写，无丢增量面）；streak 已
            # bump 时不再并写（同上，防覆盖丢增量）。
            breaker_updates: dict = {
                "error": final_error,
                "_merge_fp": fp,
                "_retry_count": 0,
                # 熔断即本条失败链终结（D6）：_repair_round 一并归零
                # （code-review item 234eef7240de，字段表对齐
                # repair_lane._handle_remerge_failure 同族熔断分支的
                # 06d96aa5edb5 修复）——unfreeze_spec 的解冻清零集不含
                # 此字段，不归零则解冻重派后的新失败链首轮
                # _should_enter_repair 按陈旧轮次判超限，repair 预算被前链
                # 侵占（merge-only 重试 Timer 可在 repair 链在飞、spec 仍
                # implementing 窗口重入本方法，此残留可达）。
                "_repair_round": 0,
                # 熔断封顶时一并清除「待 re-merge」标记（D3）：blocked
                # 状态下无论 admin 如何处置（unfreeze/重置），该标记不应
                # 残留导致后续启动误走 re-merge 路径。
                "_repair_awaiting_remerge": False,
            }
            if not streak_bumped:
                breaker_updates["_merge_streak"] = streak
            # 同款守卫（code-review item 2e1cb19c63c2）：上方 transition 已
            # 成功、blocked 态已落位，此处仅 error/计数清零补写——写盘失败时
            # logger.error 记审计后 return（现场 blocked 状态足以被 admin/
            # stuck 通道接手），MUST NOT 放大外溢拖垮 Timer 链。
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck，对齐 fast_track 同族站点）：blocked
            # 落位到本补写之间的并发冻结窗口，复查发现已冻结即放弃 error/计数
            # 补写（blocked 现场保留待人工解冻，admin/stuck 通道接手）。
            if self._error_write_frozen_recheck(
                spec_name, "merge 熔断收尾补写"
            ):
                return
            try:
                self._pm.state_machine.update_spec(spec_name, breaker_updates)
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"merge 熔断收尾写盘失败 '{spec_name}'"
                    f"（blocked 态已落位，error/计数补写丢失仅审计留痕）: "
                    f"{type(e).__name__}: {e}",
                )
                return
            self._pm.logger.error(
                "pm_engine",
                f"Circuit breaker tripped for '{spec_name}' (fp={fp}) — spec blocked",
            )
        elif self._pm._should_enter_repair(
            spec_name, merge_info, streak, breaker_threshold
        ):
            # ── repair 通道（add-merge-back-repair-lane）──
            # 语义冲突失败且熔断未触发：派 repair agent 原地修复
            # （把 main 合入分支解决冲突），而非 abort 后全新重派。
            # 指纹切换重置的持久化（对齐 repair_lane._handle_remerge_failure
            # 切换轮即时落盘收口）：切换即绝对写 _merge_fp=fp 与 streak=1
            # （重置语义、无丢增量面）——_dispatch_repair_lane 只写 _repair_*
            # 轮次字段，不触达 _merge_fp/_merge_streak，本出口不补写则切换轮
            # 的指纹与计数不落盘，repair 链 re-merge 与 fallback 后 full 车道
            # 的同指纹失败读到的 prev_fp 仍是旧值、每轮重走切换路径 streak 恒
            # 为 1，与 _fallback_after_repair「_merge_fp/_merge_streak 不清零、
            # 连续累计熔断协同」语义相悖。写失败仅 WARNING（同 repair_lane
            # 口径）：下一轮仍走切换路径重置，熔断兜底有界性无损。
            if prev_fp != fp:
                try:
                    self._pm.state_machine.update_spec(
                        spec_name, {"_merge_fp": fp, "_merge_streak": 1},
                    )
                except Exception as e:  # noqa: BLE001 —— 重置落盘失败不放大处置
                    self._pm.logger.warning(
                        "pm_engine",
                        f"merge 指纹切换重置落盘失败 '{spec_name}'"
                        f"（streak 记账延迟一轮，熔断兜底有界）: "
                        f"{type(e).__name__}: {e}",
                    )
            self._pm._dispatch_repair_lane(
                spec_name,
                merge_info,
                branch,
                streak=streak,
            )
        else:
            # _retry_count 同型收口：锁内原子递增，写后值不再并入 update_spec
            # （对齐 repair_lane._fallback_after_repair 的注释先例）。
            # 记账失败不阻塞失败分类（code-review item 26b37d85259c，对齐上方
            # _merge_streak bump 的 941b22736836 同款守卫）：bump_counters 是
            # flock+read_all+write_all 真实文件 IO，异常若沿 worker 外层 except
            # / merge-only 重试 Timer 回调外溢，会整体跳过本分支的 ready 降级
            # 与 _enqueue_front 重入队，且 Timer 链异常后不再排程新 Timer，条目
            # 滞留 implementing+_merge_retry_pending 直至窗口超限才由周期消费
            # 者接手，MUST NOT 放大——递增未落盘时按读取侧旧值+1 内存继续参与
            # 收尾（_retry_count 不参与 streak 阈值判定，回退值仅为保住本分支
            # 收尾语义完整，与 941b22736836 口径一致）。
            try:
                retries = self._pm.state_machine.bump_counters(
                    spec_name, {"_retry_count": 1}
                ).get("_retry_count", 0)
            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                retries = self._bump_fallback_count(
                    spec_name, "_retry_count", e,
                    entry=spec_entry, warn_label="ready 降级 _retry_count",
                )
            ready_updates: dict = {
                "status": "ready",
                "error": final_error,
                "_merge_fp": fp,
            }
            if not streak_bumped:
                ready_updates["_merge_streak"] = streak
            # 同款守卫（code-review item 2e1cb19c63c2）：ready 降级写盘失败时
            # 按未降级处理——spec 仍 implementing，此刻不得 _enqueue_front
            # （状态未翻，入队即与在飞收尾竞态），logger.error 记审计后
            # return 等周期消费者重派，MUST NOT 放大外溢。
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck，对齐 fast_track 同族站点）：已冻结
            # 即放弃 ready 写与重派入队（按未降级处理），冻结现场保留待人工
            # 解冻。
            if self._error_write_frozen_recheck(
                spec_name, "merge 失败 ready 降级"
            ):
                return
            try:
                self._pm.state_machine.update_spec(spec_name, ready_updates)
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"merge-back ready 降级写盘失败 '{spec_name}'"
                    f"（按未降级处理，等周期消费者重派）: "
                    f"{type(e).__name__}: {e}",
                )
                return
            # 降级后显式重入队（code-review item f4679c0fabc1，对齐
            # fast_track.py _reconcile_and_merge ready 分支的 6e6259821f64
            # 收口——只翻状态不入队＝自动重试承诺落空，spec 悬挂 ready 只能
            # 等周期性 full_scan 降级兜底（event_bus → _recover_one），恢复
            # 延迟取决于 scan 周期）。重派通道按 spec 实现模式选择（与
            # repair_lane._fallback_after_repair 同口径）：本方法被 worker
            # 失败链与 merge-only 重试链共享，后者的条目来源还包括
            # fast-track/repair 车道的 _defer_merge_back——fast-track mode
            # spec 回派 "fast-track"（与 fast_track.py 各失败出口统一回派
            # 同口径），其余（full 车道）维持 "implementer"（与本文件契约
            # 违反分支同款）。读侧异常按保守默认回 "implementer"。
            try:
                from core.spec_mode import read_spec_mode

                channel = (
                    "fast-track"
                    if read_spec_mode(self._pm.project_root, spec_name) == "fast-track"
                    else "implementer"
                )
            except Exception:
                channel = "implementer"
            # 入队写点守卫（code-review item 1acd8310ea87，对齐上方 update_spec
            # 守卫与本文件 67a4576e66d5 / c996c1f81a0c 同款包裹）：优先级读取
            # 已在 _get_spec_priority 内单点收口（item 10e127178964：read_one
            # 失败回缺省 5 不外抛 STATE IO），本包裹为纵深防御——入队链其余
            # 异常在 worker 路径沿外层 except 转 _rollback_failed_dispatch
            # （status 已写 ready、回滚无法复原），merge-only 重试 Timer 路径
            # 则杀死回调且不再排程新 Timer——条目滞留 ready 只能等周期性
            # full_scan 降级兜底（正是上方注释明言要避免的「只翻状态不入队」
            # 形态），MUST NOT 放大外溢。失败按未收口处理：logger.error 记审计
            # 后 return，等周期消费者接手。
            try:
                self._enqueue_front(spec_name, channel)
            except Exception as e:  # noqa: BLE001 —— 收尾入队失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"merge-back ready 降级入队失败 '{spec_name}'"
                    f"（等周期消费者重派）: {type(e).__name__}: {e}",
                )
                return
            # 本分支重试不受 agents.max_retries 约束，仅由 _merge_streak
            # 同指纹熔断兜底——日志只报 streak/阈值，避免误导。
            self._pm.logger.warning(
                "pm_engine",
                f"Merge-back retry for '{spec_name}' "
                f"(streak {streak}/{breaker_threshold})",
            )

    # ── spec_dir_inflight 顺延周期消费者（evo-mergeback-archive-residue-selfheal 1.3）──

    def _recheck_inflight_deferred_merges(self) -> None:
        """周期复查 spec_dir_inflight 顺延条目（主循环 120 秒节拍调用，1.3）。

        背景：超熔断阈值后 _defer_merge_back 提前 return 不再排 Timer，Timer 链
        中断（含进程重启）后此类条目（``_merge_retry_pending`` 残留）无人接手，
        只能烧 admin 会话等人工。本消费者仿 _recheck_wip_deferred_merges 范式
        兜底接手。

        筛选（防双驱动，MUST）：
        - 只认**无** ``_wip_gate_deferred`` 标志的条目——带标志条目由 WIP 等待
          周期消费者（_recheck_wip_deferred_merges）接手，两车道互不越界；
        - 只接手**已超熔断阈值**（_inflight_defer_over_limit，与 _defer_merge_back
          熔断出口同判式）且仍 ``_merge_retry_pending`` 的条目——未超阈值条目由
          60 秒 merge-only Timer 链驱动（_defer_merge_back 尾部排程），消费者
          跳过，否则与存活 Timer 链同拍双驱动重试同一分支，git index.lock 竞争
          的失败会被 bump_counters 误计入顺延轮数提前熔断；
        - status 非 implementing 的条目跳过（人工/admin 已推进，不重复合并），
          并受保护清账残留的 _merge_retry_pending 记账（复位 ready 经
          update_spec 写 status 不触达 side-car 字段，与
          _recheck_wip_deferred_merges 同款——code-review item c4f6f8717265）。

        接手动作：merge-only 重试一次（_retry_merge_back_only）。重试失败链会
        再入 _defer_merge_back：超阈值分支先做归档残留自愈评估（Timer 链缺失
        场景下自愈由此间接生效），未命中/失败则重发 stuck 告警（去重幂等）——
        即「重试或按既有通道维持熔断降级」。接手重试每条目至多一次
        （_inflight_defer_recheck_attempted 记账），失败维持既有熔断告警与人工
        通道，不无限节拍重试。

        任何异常都不中断扫描（其余条目继续）。
        """
        try:
            specs = self._pm.state_machine.read_all() or {}
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"spec_dir_inflight 顺延复查扫描失败（本轮跳过，非阻塞）: {e}",
            )
            return
        now = time.time()
        for name, entry in specs.items():
            try:
                if entry.get("_wip_gate_deferred"):
                    # WIP 等待车道由 _recheck_wip_deferred_merges 接手，不越界
                    continue
                if not entry.get("_merge_retry_pending"):
                    continue
                if (entry.get("status") or "") != "implementing":
                    # 人工/admin 已推进，不重复合并（守卫 2.1a 同款）。受保护
                    # 清账残留的顺延记账（code-review item c4f6f8717265，与
                    # _recheck_wip_deferred_merges 对陈旧 _wip_gate_deferred 的
                    # 清账对称补齐）：admin/人工复位 ready 经 update_spec 写
                    # status 不触达 side-car 字段，daemon 重启清空
                    # _inflight_defer_recheck_attempted 后残留 pending 会被本
                    # 消费者按超限判式误接手——新轮 branch 已清锚点时误发
                    # mergeback_branch_anchor_missing 告警，锚点在飞窗口内则
                    # 把半成品新分支提前合入主树、与在飞收尾竞态。
                    try:
                        self._pm.state_machine.update_spec(
                            name,
                            {
                                "_merge_retry_pending": False,
                                "_merge_retry_count": 0,
                                "_merge_retry_first_at": None,
                            },
                        )
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"顺延记账陈旧清账失败 '{name}'（非阻塞）: {e}",
                        )
                    self._pm.logger.info(
                        "pm_engine",
                        f"spec_dir_inflight 顺延复查 '{name}' 跳过：status="
                        f"{entry.get('status') or '无'} 非 implementing"
                        f"（人工/admin 已推进，不重复合并），陈旧顺延记账已清账",
                    )
                    continue
                count, first_f = self._parse_defer_accounting(entry, now)
                if not self._inflight_defer_over_limit(count, first_f, now):
                    # 未超阈值：60 秒 merge-only Timer 链驱动，跳过防双驱动
                    continue
                if name in self._inflight_defer_recheck_attempted:
                    continue  # 接手重试每条目至多一次
                self._inflight_defer_recheck_attempted.add(name)
                self._pm.logger.info(
                    "pm_engine",
                    f"spec_dir_inflight 顺延复查 '{name}'：已超熔断阈值且无 Timer 驱动"
                    f"（{count} 轮，首阻 {int(first_f)}）—— 接手 merge-only 重试"
                    f"（每条目至多一次）",
                )
                self._retry_merge_back_only(name)
            except Exception as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"spec_dir_inflight 顺延复查异常 '{name}'（非阻塞）: {e}",
                )

    def _finalize_merge_success(
        self, spec_name: str, run_id, branch: str, merge_info, conflict_files: list
    ) -> None:
        """merge-back 成功收口（从 ``_run_agent_worker`` 提取，供主路径与重试点复用）。

        与提取前逐字节同语义：合并收尾 ready 态兜底 → implemented 转移 → 字段清账
        （error/_retry_count/_merge_fp/_merge_streak/锁冲突计数/顺延记账）→
        pop 冲突告警 → 任务进度回写 → consume_legacy → verifier 入队。
        """
        # 审计 agent_type 按 spec 实现模式分流（code-review item a2f42d8b2b50，
        # _merge_audit_agent_type 注释详述）：本方法被 worker 成功收口链与
        # merge-only 重试链共享，后者条目来源还包括 fast-track/repair 车道的
        # 顺延，fast-track spec 的审计归因不再失真为 implementer。
        audit_agent_type = self._merge_audit_agent_type(spec_name)
        # fix-observability-gaps 2.2：implementer merge 成功收口
        # 合并收尾 ready 态兜底（evo-spec-concurrency-flight-guard
        # D3）：status=ready（评审收尾竞态回退残留）时先补记合法转移
        # ready→implementing，再推进 implemented——消除 ready→
        # implemented 非法转移 ERROR 与 83 分钟状态矛盾。
        # 兜底调用守卫（code-review item 5b05ff0b64a6，对齐上方 update_spec
        # e9377c18ee85 / verifier 入队 67a4576e66d5 逐点包裹范式）：
        # _merge_ready_fallback 内部裸做 read_one 与 transition（engine.py，
        # 只读参照勿改），瞬时 OSError 裸调穿出——worker 路径沿外层 except 转
        # _rollback_failed_dispatch 会把已物理合入 main 的成功轮次误回滚重派
        # （8a0aae40bbf3 自述要防的同型危险面）；经 merge-only 重试 Timer 线程
        # 进入则杀死回调且不再排程新 Timer。失败记审计后继续 transition 收口
        # （status 确为 ready 且兜底未生效时 ready→implemented 被拒，走下方
        # 既有「保留计数与 error 现场」早退），MUST NOT 回落通用回滚。
        try:
            self._pm._merge_ready_fallback(
                spec_name,
                run_id,
                audit_agent_type,
                branch,
            )
        except Exception as e:  # noqa: BLE001 —— 兜底 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"merge 成功收尾 ready 态兜底失败 '{spec_name}'"
                f"（继续 transition 收口，交收口重试/审计）: "
                f"{type(e).__name__}: {e}",
            )
        # transition 返回值校验（code-review item f3a8a1249ede，对齐
        # fast_track.py _reconcile_and_merge 的 40292d21fd97 同型收口）：
        # 上方读态/fallback 与 implemented 转移之间存在窗口，并发写者可能已
        # 把 spec 推进/冻结（非法转移返回 False）。失败时保留计数与 error
        # 原样、不继续清字段并入队 verifier——否则清账照常落盘（freeze_for_
        # human 写入的 error 内嵌「原状态 X」供 parse_orig_status 解冻还原，
        # 被 None 覆盖后人工解冻无法还原原状态），且排入一条永不满足派发
        # 前置的 verifier 条目。返回值不因转移失败翻转（既有契约），后续
        # verified 推进由状态机拒绝自然拦截，错误现场留给收口重试/审计。
        # transition IO 守卫（code-review item cb39ae314f8d，按上方兜底调用
        # 5b05ff0b64a6 同款包裹）：transition 是 flock+read+write 的真实 STATE
        # 文件 IO，瞬时 OSError 裸调穿出——worker 路径沿外层 except 落入
        # _rollback_failed_dispatch（此刻 status 仍 implementing）→ ready 降级、
        # 清 run 字段并重派实现，把已物理合入 main 的成功轮次误回滚重跑；经
        # merge-only 重试 Timer 进入则异常穿出 _on_merge_retry 杀死回调且不再
        # 排程。失败走既有「保留计数与 error 现场早退」分支（与下方返回 False
        # 路径同款处置），交收口重试/审计，MUST NOT 放大。
        try:
            implemented_transitioned = self._pm.state_machine.transition(
                spec_name, "implemented",
                trigger_run_id=run_id,
                agent_type=audit_agent_type, channel="auto",
            )
        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"merge 成功收尾 transition 到 implemented IO 失败 "
                f"'{spec_name}'，保留计数与 error 现场待收口重试/审计: "
                f"{type(e).__name__}: {e}",
            )
            return
        if not implemented_transitioned:
            self._pm.logger.warning(
                "pm_engine",
                f"merge 成功但 transition 到 implemented 失败，保留计数与 "
                f"error 现场待收口重试/审计: {spec_name}",
            )
            return
        # 成功清账段单独包 try/except（code-review item e9377c18ee85，对齐
        # repair_lane.py:637-642 成功尾段范式）：本 update_spec（error 清空、
        # 计数清账、_merge_retry_pending/_wip_gate_deferred/
        # _repair_awaiting_remerge 等待态解除）是成功清账的 IO 写点——其后的
        # verifier 入队（下方 Immediately queue verifier 处，code-review item
        # 67a4576e66d5）/ _sync_task_progress / consume_legacy / ocr 车道均已
        # 逐个非阻塞包裹。异常外溢时下方
        # _enqueue_front("verifier") 不再执行：spec 已 implemented 但无
        # verifier 条目、清账字段残留（worker 路径被外层 except 接住后
        # _rollback_failed_dispatch 因 status 已非 implementing 仅留痕，无
        # 破坏性回滚），「Immediately queue verifier at FRONT」契约退化为
        # 周期恢复兜底；经 merge-only 重试 Timer 线程进入时异常还会杀死回调
        # 且不再排程新 Timer。恢复口径同 repair_lane 6a553a71ac8a：失败仅
        # 留痕 + best-effort 补 verifier 入队后交既有周期恢复，MUST NOT
        # 放大处置。
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "implementer_run": run_id,
                    # 记录真实实现分支（带时间戳后缀）：push 时按此分支推送，
                    # 否则回退 fenix/<spec> 不存在导致 auto-push 全部失败。
                    "branch": branch,
                    "error": None,
                    "_retry_count": 0,
                    "_merge_fp": None,
                    "_merge_streak": 0,
                    # 零变更哨「连续 3 次」计数清账（与 fast_track.py 成功收口、
                    # queue.py 确认型 no-op 分支同款，code-review item b12df5687a55）：
                    # 普通实现成功收口不清零会使非连续零变更累计进哨位，
                    # 同 spec 后续轮次首次零变更即按 3/3 熔断。
                    "_zero_change_attempts": 0,
                    # 派发成功即清零锁冲突计数（improve-run-lifecycle-governance D5）
                    **self._pm._clear_dispatch_conflict(),
                    # 顺延记账清账（evo-merge-back-spec-dir-inflight-guard D2）：
                    # merge 成功即解除顺延态，防陈旧计数污染下一轮
                    "_merge_retry_pending": False,
                    "_merge_retry_count": 0,
                    "_merge_retry_first_at": None,
                    # WIP 等待标志清账（evo-add-wip-defer-merge-retry-consumer
                    # 1.2）：merge 成功即解除等待态（三条清除写点之一）。
                    "_wip_gate_deferred": False,
                    # repair 车道「待 re-merge」标记清账（code-review item
                    # 032abeec9d71）：repair 顺延路径（spec_dir_inflight /
                    # wip_gate_blocked 形态，repair_lane.py 明确 MUST NOT 消费）
                    # 原样保留标记，成功后统一经本方法清账——不清则合并已完成的
                    # spec 带标记进入 implemented，boot recovery
                    # _recovery_remerge_pending 会对 implementing+标记+branch 条目
                    # 直接 re-merge 旧分支（spec 此后重回 implementing 且 daemon
                    # 在新轮派发清锚点前重启时，按陈旧标记把已合并分支再次收口）。
                    # 与 _wip_gate_deferred 同款「合并成功即解除等待态」语义。
                    "_repair_awaiting_remerge": False,
                },
            )
        except Exception as tail_e:
            self._pm.logger.error(
                "pm_engine",
                f"merge 成功清账写盘异常 '{spec_name}'（合并已成功，不回退处置，"
                f"best-effort 补 verifier 入队后交周期恢复）: "
                f"{type(tail_e).__name__}: {tail_e}",
            )
            try:
                # verify 单飞守卫与成功尾段共用 _enqueue_front 守卫入口
                # （evo-add-verify-dispatch-single-flight 1.3）：同 spec 已有
                # 在飞验证时此处为空操作（_enqueue_front 内拒绝＋结构化留痕）。
                self._enqueue_front(spec_name, "verifier")
            except Exception as e2:
                self._pm.logger.warning(
                    "pm_engine",
                    f"成功清账异常恢复：verifier 重入队失败 "
                    f"'{spec_name}'（等 full_scan 周期兜底）: "
                    f"{type(e2).__name__}: {e2}",
                )
            return
        # pop 冲突自愈后：被丢弃的 stash 改动文件清单写入 error 字段，
        # 触发 admin 告警（stash 条目保留、可 git stash show 找回，
        # 不阻塞 merge-back 与状态推进）。须放在上面 update_spec(error=None)
        # 之后，避免被清空。见 fix-stashpop-deadlock。
        if conflict_files:
            # 逐点包裹（code-review item c529943d3d16，对齐本收尾链 5b05ff0b64a6
            # 逐点范式）：上报主体中 sha 形态校验（re.fullmatch）与 shlex.quote
            # 逐文件找回命令构造对非 str 元素形态无守卫，异常裸调穿出会被 worker
            # 外层 except 接住转 _rollback_failed_dispatch，把已物理合入 main 的
            # 成功轮次误回滚重派。上报本属非阻塞留痕（fate 读取与告警直发内部
            # 已各自守卫），失败仅 WARNING 留痕，不阻塞 run 终态主流程。
            try:
                self._pm._report_stash_pop_conflict(
                    spec_name, conflict_files, merge_info=merge_info
                )
            except Exception as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"stash pop 冲突上报未完成 '{spec_name}'（非阻塞）: "
                    f"{type(e).__name__}: {e}",
                )
        # 写侧确定性回写：把已完成的任务勾选同步进主树 tasks.md
        # （add-task-progress-sync）。任何异常都不阻塞 run 终态主流程。
        try:
            self._pm._sync_task_progress(spec_name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"任务进度回写未成功 '{spec_name}'（非阻塞）: {e}",
            )
        # 恢复重派遗产回收（add-recovery-legacy-check 1.3）：后继 run 成功
        # merge 后，该 spec 的遗产已被收编/不再需要，consume_legacy 触发回收。
        # worktree 物理回收在 run_implementer 的 cleanup（成功路径保留分支、
        # 由 merge 前已清理）完成后由既有路径处理；此处仅清内存态遗产登记，
        # 使清扫器不再对其豁免。
        try:
            self._pm.agent_runner.worktree_manager.consume_legacy(spec_name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"consume_legacy 失败 '{spec_name}'（非阻塞）: {e}",
            )
        # Immediately queue verifier at FRONT so it runs next.
        # verifier 入队写点守卫（code-review item 67a4576e66d5，对齐上方异常
        # 恢复尾段与 repair_lane 成功尾段同款包裹）：优先级读取已在
        # _get_spec_priority 内单点收口（item 10e127178964：read_one 失败回
        # 缺省 5 不外抛 STATE IO），本包裹为纵深防御——入队链其余异常经
        # merge-only 重试 Timer 线程进入时会杀死回调且不再排程新 Timer、
        # verifier 条目丢失（worker 路径 status 已 implemented 仅外层留痕）——
        # 失败仅 WARNING 留痕，交 full_scan 周期兜底。
        try:
            self._enqueue_front(spec_name, "verifier")
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"verifier 入队失败 '{spec_name}'（等 full_scan 周期兜底）: "
                f"{type(e).__name__}: {e}",
            )
        self._pm.logger.info(
            "pm_engine", f"Implement done, verifier queued for '{spec_name}'"
        )
        # add-impl-ocr-parallel-lane（任务 4.1）：merge-back 成功且 tester 派发的
        # 同一时点启动 ocr 审查车道——与 verifier 车道并行，join 于 testing 出口
        # （_ocr_join_gate）。指纹取 merge 前 _run_agent_worker 持久化的锚点
        # （_ocr_base_commit，写点在调用方 merge 准备段）+ 分支 head；任何异常
        # 都不阻塞 merge 收尾主流程（车道缺席时 join 门禁会幂等补启，见 4.2）。
        try:
            fp = self._ocr_current_fingerprint(spec_name)
            if fp is not None:
                self._start_impl_ocr_lane(spec_name, fp)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"ocr 车道启动失败 '{spec_name}'（非阻塞，join 门禁兜底补启）: "
                f"{type(e).__name__}: {e}",
            )

    # ── impl ocr 审查车道接线与 testing 出口 join（add-impl-ocr-parallel-lane
    #    任务 4.1-4.6）───────────────────────────────────────────────────────

    def _impl_ocr_enabled(self) -> bool:
        """车道总开关（verify.impl_code_review）。关闭时 join 门禁零校验放行。"""
        from core.config import ConfigLoader

        return ConfigLoader.get_impl_code_review_enabled(self._pm.config)

    def _git_merge_base_main(self, branch: str) -> str | None:
        """``git merge-base main <branch>``（merge 前捕获 ocr 指纹 base 分量）。

        失败（非 git 仓库/分支不存在/超时）返回 None——调用方以分支 head 兜底
        （空 diff → 0 findings 优雅降级，design D4）。
        """
        try:
            r = subprocess.run(
                ["git", "-C", str(self._pm.project_root), "merge-base", "main", branch],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15,
            )
            if r.returncode == 0:
                return r.stdout.strip() or None
        except Exception:  # noqa: BLE001
            pass
        return None

    def _git_rev_parse(self, ref: str) -> str | None:
        """``git rev-parse <ref>``（车道指纹 head 分量）。失败返回 None。"""
        try:
            r = subprocess.run(
                ["git", "-C", str(self._pm.project_root), "rev-parse", ref],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15,
            )
            if r.returncode == 0:
                return r.stdout.strip() or None
        except Exception:  # noqa: BLE001
            pass
        return None

    def _ocr_current_fingerprint(self, spec_name: str) -> dict | None:
        """join 读侧权威指纹 ``(branch, merge_base, head_commit)``（任务 4.3）。

        base 分量取 spec entry 持久化的 ``_ocr_base_commit``（merge 前锚点捕获），
        缺失时以 head 兜底（与车道写侧 `base or head` 回退同构，两侧相等才视为
        新鲜）。分支不可得返回 None（无审查对象）。
        """
        # 共享读侧守卫（code-review item 742743efdeaf，对齐同文件
        # a79f230f331a / d9a7315bce20 对共享读侧一律加守卫的纪律）：本读取器
        # 被 _finalize_merge_success（调用点外层已包 try）、
        # _on_impl_ocr_lane_finished（回调线程已包 try）与 _ocr_join_gate 三方
        # 共享，后者经 pipeline._apply_verified 裸消费——read_one 是
        # flock+read_all 真实文件 IO，裸调瞬时 OSError 会穿出 join 门禁中止
        # 本轮 verified 推进（spec 停留 testing 等下轮重评）。失败按 None
        # 返回，归入既有「分支指纹不可得放行」分支，三条调用方行为口径统一。
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception:  # noqa: BLE001 —— 读取 IO 失败按指纹不可得放行
            return None
        branch = entry.get("branch")
        if not branch:
            return None
        head = self._git_rev_parse(branch)
        if not head:
            return None
        base = entry.get("_ocr_base_commit") or head
        return {"branch": branch, "merge_base": base, "head_commit": head}

    def _read_ocr_artifact(self, spec_name: str) -> dict | None:
        """读主树车道产物 ``.fenix/verify-progress/<spec>/code-review.json``。

        缺失/损坏/非对象 → None（join 按「产物缺失」分支处理）。
        """
        # spec_name 净化后再拼路径（code-review item b789473c7eab，与
        # _prewrite_verifier_dispatch_stamp 同目录族既有口径统一）：裸内插含
        # ../ 或绝对路径形态的 spec_name 可逃出 verify-progress 目录读写文件，
        # 而 spec_name 源头含 LLM/场景产出、信任边界弱。safe_component 最少
        # 返回 "_"（永不返回空），无「净化失败」分支需要跳过。
        from core.verify_engine.path_safety import safe_component

        path = (
            Path(self._pm.project_root)
            / ".fenix" / "verify-progress" / safe_component(spec_name)
            / "code-review.json"
        )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    def _ocr_lane_running(self, spec_name: str) -> bool:
        """车道单飞判据：在飞登记表命中即 True。"""
        with self._ocr_lane_lock:
            return bool(self._ocr_lane_inflight.get(spec_name))

    def ocr_lane_busy(self, spec_name: str | None = None) -> bool:
        """在飞 impl-ocr 车道公开判定（fix-fasttrack-implemented-deadstate 2.1/D3）。

        - 带参：按该 spec 判 ``_ocr_lane_inflight``（engine 恢复三条件③用
          ——重入前确认本 spec 无在飞车道，不与在飞收尾竞态）；
        - 无参：任一在飞即 busy（Fenix Harness ``_is_idle`` 第五维用）；
        - 内部异常按 busy 处理（宁紧勿松：车道在飞期间自愈重启会 SIGTERM
          杀掉在飞车道 run，与 ``_is_idle`` 既有异常策略一致）。

        公开方法封装——调用方（engine / Fenix Harness）MUST NOT 跨层直读
        ``_ocr_lane_inflight`` 私有字典。
        """
        try:
            if spec_name is None:
                with self._ocr_lane_lock:
                    return bool(self._ocr_lane_inflight)
            # 单 spec 分支委托 _ocr_lane_running（同锁同语义，code-review item
            # de22e0ca08c4）——锁不可重入，MUST NOT 持锁内再调（会死锁）。
            return self._ocr_lane_running(spec_name)
        except Exception:  # noqa: BLE001 — 判定异常按 busy 处理（宁紧勿松）
            return True

    def _start_impl_ocr_lane(self, spec_name: str, fingerprint: dict) -> str | None:
        """幂等启动 ocr 审查车道线程（任务 4.1/4.2）。

        在飞单飞去重（返回 None）；线程体跑 ``runner.run_impl_ocr``（维护型
        run 形态：不占 spec 预算、不走 _execute_agent），完成回调
        ``_on_impl_ocr_lane_finished`` 唤醒 join 重评。返回启动的标记串
        （"started"）或 None（未启动：开关关/已在飞/分支不可得/线程创建
        失败——失败时已在锁内回滚在飞登记）。

        Args:
            fingerprint: ``_ocr_current_fingerprint`` 产物（branch/merge_base/
                head_commit）。base 缺失时以 head 兜底（空 diff 优雅降级）。
        """
        if not self._impl_ocr_enabled():
            return None
        branch = fingerprint.get("branch")
        head = fingerprint.get("head_commit")
        if not branch or not head:
            return None
        base = fingerprint.get("merge_base") or head
        with self._ocr_lane_lock:
            if self._ocr_lane_inflight.get(spec_name):
                return None
            self._ocr_lane_inflight[spec_name] = True

        def _run() -> None:
            run_id = spec_name
            try:
                artifact = self._pm.agent_runner.run_impl_ocr(
                    spec_name=spec_name,
                    branch=branch,
                    base_commit=base,
                    head_commit=head,
                )
                if isinstance(artifact, dict) and artifact.get("run_id"):
                    run_id = str(artifact["run_id"])
            except Exception as e:  # noqa: BLE001 — 车道线程异常由产物缺失分支兜底
                self._pm.logger.warning(
                    "pm_engine",
                    f"ocr 车道线程异常 '{spec_name}'（非阻塞）: "
                    f"{type(e).__name__}: {e}",
                )
            finally:
                with self._ocr_lane_lock:
                    self._ocr_lane_inflight.pop(spec_name, None)
                try:
                    self._on_impl_ocr_lane_finished(spec_name, run_id)
                except Exception as e:  # noqa: BLE001 — 回调异常不影响主流程
                    self._pm.logger.warning(
                        "pm_engine",
                        f"ocr 车道完成回调异常 '{spec_name}'（非阻塞）: "
                        f"{type(e).__name__}: {e}",
                    )

        # code-review item b52d9c1760b6：在飞登记已在锁内写入，而摘除只在线程体
        # finally——Thread 构造/start（锁外）失败（如 RuntimeError can't start
        # new thread）时 finally 永不执行，登记即泄漏：_ocr_join_await_lane 据此
        # 判「车道在飞」走 defer，完成回调却永不触发，spec 永久停等 testing。
        # 故此处须捕获失败、锁内回滚登记后返回 None，让 join 的 fail-open 放行
        # 分支生效（第二调用点 merge 收尾 fire-and-forget 同样受益）。
        try:
            threading.Thread(
                target=_run, name=f"impl-ocr-lane-{spec_name}", daemon=True
            ).start()
        except Exception as e:  # noqa: BLE001 — 环境性启动失败按「未启动」处置
            with self._ocr_lane_lock:
                self._ocr_lane_inflight.pop(spec_name, None)
            self._pm.logger.warning(
                "pm_engine",
                f"ocr 车道线程启动失败 '{spec_name}'（已回滚在飞登记，"
                f"fail-open）: {type(e).__name__}: {e}",
            )
            return None
        # ocr 审查 finding#5 第二道防线：新车道启动即旧修复义务作废——打回轮
        # directive 在重派实现 prompt 构建时已被消费（注入先于 merge），此处
        # 清除防 pass 出口未覆盖的残留形态（冻结/人工接管的打回轮后再实现）。
        self._ocr_clear_findings_directive(spec_name)
        self._pm.logger.info(
            "pm_engine",
            f"ocr 车道已启动 '{spec_name}': {branch} "
            f"{str(base)[:8]}..{str(head)[:8]}",
        )
        return "started"

    def _ocr_clear_findings_directive(self, spec_name: str) -> None:
        """清除修复轮 directive 文件（ocr 审查 finding#5：义务消费即失效）。

        接线两道防线：join 放行（pass 出口）= 修复义务消费完毕；新车道启动 =
        旧义务作废（防 pass 后残留 directive 被同 spec 后续无关实现轮——
        verified 后 bug-found 打回、verifier 修复、人工返工——的 prompt_builder
        误读误注入）。文件缺失幂等静默；删除失败仅 WARNING（下次启动/放行重试）。
        """
        # spec_name 净化后再拼路径（code-review item b789473c7eab，对齐
        # _prewrite_verifier_dispatch_stamp 同目录族既有口径）。safe_component
        # 最少返回 "_"（永不返回空），无「净化失败」分支需要跳过。
        from core.verify_engine.path_safety import safe_component

        path = (
            Path(self._pm.project_root)
            / ".fenix" / "verify-progress" / safe_component(spec_name)
            / "ocr_findings_directive.json"
        )
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as e:
            self._pm.logger.warning(
                "pm_engine",
                f"ocr findings directive 清理失败 '{spec_name}'（非阻塞）: {e}",
            )
            return
        self._pm.logger.info(
            "pm_engine", f"ocr findings directive 已清除 '{spec_name}'"
        )

    def _ocr_join_pending_fields(self, origin: str) -> dict:
        """停等-唤醒 pending 标量字段（STATE 字典字段不回传，一律标量）。"""
        return {"_ocr_join_wait": 1, "_ocr_join_agent": origin}

    @staticmethod
    def _ocr_join_pending_cleared() -> dict:
        """pending 字段清账形态（join 出口三支共用）。"""
        return {"_ocr_join_wait": None, "_ocr_join_agent": None}

    def _ocr_join_clear_pending(self, spec_name: str) -> None:
        """清 pending 停等标记（放行/裁决完成时调用；失败静默）。"""
        try:
            # 先读后写（code-review item 2dc1c42f4984）：pending 不在场时跳过
            # update_spec——写 {None, None} 仍按有效字段落盘（applied 非空即
            # 全量 flock+read_all+write_all），各 pass 出口在字段本已为 None
            # 时每次都白付一次 STATE 全量重写；读侧判空语义与
            # _on_impl_ocr_lane_finished 的 entry.get("_ocr_join_wait") 守卫
            # 对齐。条目不在册（read_one 为 None）时保持原路径交 update_spec
            # 幂等拒写；读失败按在场处理（保守写一次，清理语义不变）。读写
            # 之间的并发窗口无害：最多多一次无效写或晚一拍清，本方法本就是
            # 幂等收尾。
            entry = self._pm.state_machine.read_one(spec_name)
            if entry is not None and not entry.get("_ocr_join_wait"):
                return
            self._pm.state_machine.update_spec(
                spec_name, self._ocr_join_pending_cleared()
            )
        except Exception:  # noqa: BLE001
            pass

    def _ocr_join_cleanup(self, spec_name: str) -> None:
        """ocr join 门禁放行出口单一落点收尾：清 pending + 清 directive。

        两步均幂等/best-effort（各自内部吞异常），顺序先 pending 后 directive。
        各 pass 出口统一调用本助手，避免新增出口漏清其一——pending 残留误导
        车道回调与巡检判别、directive 残留被后续无关实现轮误注入（finding#5）。
        """
        self._ocr_join_clear_pending(spec_name)
        self._ocr_clear_findings_directive(spec_name)

    def _ocr_join_await_lane(self, spec_name: str, origin: str, fingerprint: dict,
                             reason: str) -> str:
        """停等分支：落 pending 标量 + 幂等触发车道 + 返回 defer（任务 4.2）。

        车道启动失败且不在飞 → MUST NOT 无限停等：fail-open 放行 + WARNING
        留痕（对齐 unavailable 的环境降级语义）。
        """
        # pending 先落盘、后触发车道（code-review item 19de3c05e9f2）：车道
        # 线程体及其完成回调都晚于 Thread.start，而 start 又晚于标记写入——
        # 自启车道无论多快完成，回调读 pending 必然晚于写入，不存在「回调于
        # 标记落盘前空转、此后再无唤醒、spec 带停等标记永久滞留 testing」
        # 窗口（该窗口只能靠外部 stuck/orphan 巡检兜底）。pending 落盘包
        # try/except（与 _ocr_join_clear_pending 同款惯例）：写失败不得打断
        # _ocr_join_gate 的 pass/defer/reject 返回契约，且此路径 MUST NOT
        # 返回 defer——pending 缺席时唤醒回调幂等空转，故 fail-open 放行
        # （对齐下方车道缺席降级语义）；此时车道尚未启动，不产生空转回调。
        try:
            self._pm.state_machine.update_spec(
                spec_name, self._ocr_join_pending_fields(origin)
            )
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join pending 标记写入失败 '{spec_name}'（fail-open 放行）: "
                f"{type(e).__name__}: {e}",
            )
            # pass 语义 = 修复义务消费完毕（code-review item d9c00e2d0da8）：
            # 与下方车道缺席 fail-open 出口统一收尾——上一轮 _ocr_join_reject
            # 写入的 ocr_findings_directive.json 若不清，会被同 spec 后续无关
            # 实现轮的 prompt_builder 误读注入（finding#5 残留 directive 形态）。
            # 清 pending 幂等（本分支 pending 本就未落盘，清理无害）；两步均
            # 内部吞异常，不破坏 pass 返回契约。
            self._ocr_join_cleanup(spec_name)
            return "pass"
        started = None
        try:
            started = self._start_impl_ocr_lane(spec_name, fingerprint)
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"ocr 车道幂等触发失败 '{spec_name}': {type(e).__name__}: {e}",
            )
        # 未自启时锁内复核在飞（code-review item dd27b3a77576）：覆盖幂等触发
        # 的既有车道恰在「在飞判定」与「pending 落盘」之间完成的形态——其回调
        # 读到缺席标记即幂等空转，此后再无唤醒。复核不在飞即按 fail-open 语义
        # 清标记放行；见在飞则回调必然晚于标记写入读到（pop 未发生 ⇒ 读在写
        # 后），defer 停等安全。自启路径（started="started"）由上方先写后启
        # 的顺序保证回调必见标记（19de3c05e9f2），无需复核。
        if started is None and not self._ocr_lane_running(spec_name):
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join 停等放弃 '{spec_name}'（车道未启动且不在飞，"
                f"fail-open 放行）: {reason}",
            )
            self._ocr_join_cleanup(spec_name)
            return "pass"
        self._pm.logger.info(
            "pm_engine",
            f"ocr join 停等 '{spec_name}'（{reason}）——spec 停留 testing，"
            f"车道完成回调唤醒重评",
        )
        return "defer"

    def _ocr_join_reject(self, spec_name: str, entry: dict, actionable: list,
                         rounds: int, artifact: dict,
                         origin: str = "planner-judge") -> str:
        """gate 档打回（任务 4.4）：testing → bug-found → 修复轮重派。

        与验证失败既有打回同通道（零新状态）：transition bug-found →
        error 注明 ocr findings → ``_ocr_fix_rounds`` 递增持久化 → 写修复轮
        directive（任务 5.1 join 侧写点）→ ``_on_spec_bug_found`` 原地打回重派。
        ``origin`` 仅用于打回 transition 的审计 agent_type 分流（见下）。
        """
        sm = self._pm.state_machine
        lane_run_id = str(artifact.get("run_id") or "")
        # transition 返回值校验（code-review item ae6b0dae38cb，对齐三车道
        # merge 失败处置家族 f3a8a1249ede / a5e1c9319ad4 同型守卫）：上游 join
        # 读态（status==testing）与本转移之间若被并发冻结/推进，transition 返回
        # False——失败时不打回、不写 _ocr_fix_rounds，直接返回 defer。现场已不
        # 含停等标记（code-review item 20efa7a80bfb）：pending 由 _ocr_join_gate
        # completed 分支入口的 _ocr_join_clear_pending 统一清理（先于本方法），
        # transition 失败路径无需也不会再清——spec 已归并发写者所有，pending
        # 残留反而更糟。否则冻结 error（内嵌「原状态 X」供 parse_orig_status
        # 解冻还原）被覆写、修复轮计数被改写、打回链照常启动，冻结保护被绕过。
        # 返回 "defer"（调用方语义=停止推进）：gate 侧不再动作。
        # agent_type 随 join 起源分流（code-review item ed51305209e6）：
        # pipeline 起源记 "planner-judge"（对齐 verification/pipeline.py
        # bug-found 打回的既有审计口径）、fast-track 起源记 "fast-track"
        # （对齐 fast_track.py 全车道 transition 恒记 fast-track 的口径），
        # 未知 origin 回退 planner-judge——fast-track spec 的 ocr 打回在
        # STATE 审计/归因里不再被记成 planner-judge 发起。
        # transition IO 守卫（code-review item 2ab95f5985e6，对齐本方法上方
        # read_one 56d22fad1181 / 下方 update_spec ffcee35add49 及 merge 收尾
        # transition cb39ae314f8d 的「MUST NOT 放大」包裹口径）：transition 是
        # flock+read+write 的真实 STATE 文件 IO，瞬时 OSError 裸调穿出 join
        # 门禁经 pipeline._apply_verified 裸消费中止本轮 verified 推进（ocr
        # 车道回调线程路径则被外层吞成 WARNING、唤醒丢失）。WARNING 留痕后
        # 返回 "defer"（下轮重入 join 门重评，打回链下轮重入）。
        try:
            bug_found_transitioned = sm.transition(
                spec_name, "bug-found",
                trigger_run_id=entry.get("tester_run") or None,
                agent_type=(
                    "fast-track" if origin == "fast-track" else "planner-judge"
                ),
                channel="auto",
            )
        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回 transition 到 bug-found IO 失败 "
                f"'{spec_name}'（保留现场，下轮重入 join 门）: "
                f"{type(e).__name__}: {e}",
            )
            return "defer"
        if not bug_found_transitioned:
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回但 transition 到 bug-found 失败（并发写者"
                f"已推进/冻结），保留现场不做打回: {spec_name}",
            )
            return "defer"
        # 记账写点收口（code-review item ffcee35add49，对齐上方 transition
        # 失败分支同款处置）：update_spec 被并发写者拒绝（返回 False）或抛错
        # 时，spec 已停在 bug-found 但 error 未写、修复轮未记账、pending 清账
        # 未落——此时不写 directive、不打回成功日志，WARNING 留痕后返回
        # "defer"（调用方语义=停止推进）。此分支不能依赖「下轮重入 join 门」
        # 重评兜底（join 门重评只认 testing 态、周期恢复
        # RECOVERY_PROGRESS_STATUSES 不含 bug-found，code-review item
        # 688c5a1ccc06）：留痕后仍 best-effort 调 _on_spec_bug_found 兜底重派
        # （其写前复查容忍 bug-found 态、自带 implementing 重置与重派语义）。
        try:
            updated = sm.update_spec(
                spec_name,
                {
                    "error": (
                        f"ocr 收尾审查发现 {len(actionable)} 条未裁决 findings"
                        f"（gate 档打回，修复轮 {rounds + 1}/1）"
                    ),
                    # _ocr_fix_rounds 绝对写回而非 bump_counters 原子递增（code-review
                    # item 99ba2e45e362）：修复轮上限硬编码为 1（gate 侧 rounds < 1 即
                    # 打回、directive max_rounds=1、>=1 转台账放行），两路并发各持同一
                    # 旧值写回最多丢一次递增，影响被「>=1 即终止」封顶。前提钉死：若
                    # 放宽修复轮上限，MUST 先改用 bump_counters 锁内原子递增取写后值
                    # （对齐 _retry_count/_merge_streak 同型站点），防丢增量。
                    # 复位口径钉死（code-review item 63de06935583）：本计数全仓无
                    # 复位点、按 spec 生命期口径生效（「每 spec 至多一轮」——
                    # add-impl-ocr-parallel-lane design/spec 明文「计数器持久化于
                    # spec entry」，达上限后 findings 一律转台账放行承接后续链路）。
                    # 刻意不在「新轮次派发清除旧锚点」段清零：bug_found 打回的修复
                    # 轮重派（_do_spec_bug_found 置 implementing 后重入队）同样经过
                    # 该段，彼处清零会把刚写入的 1 清回 0，gate 首轮打回无限复活
                    # ——正是上限 1 + 转台账放行要防的死循环。与
                    # TASK_GATE_REJECTIONS_FIELD「同一轮被连续拒回、全新派发清零」
                    # 的口径差异属有意为之，勿按该先例「对齐」。
                    "_ocr_fix_rounds": rounds + 1,
                    **self._ocr_join_pending_cleared(),
                },
            )
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回记账写入异常 '{spec_name}'（spec 已落 "
                f"bug-found，保留现场 best-effort 兜底重派）: "
                f"{type(e).__name__}: {e}",
            )
            self._ocr_reject_fallback_redispatch(spec_name, lane_run_id, rounds)
            return "defer"
        if not updated:
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回记账写入未生效 '{spec_name}'（并发写者已"
                f"拒绝/条目不在册，spec 已落 bug-found，保留现场 best-effort "
                f"兜底重派）",
            )
            self._ocr_reject_fallback_redispatch(spec_name, lane_run_id, rounds)
            return "defer"
        self._write_ocr_findings_directive(spec_name, actionable, rounds + 1)
        self._pm.logger.warning(
            "pm_engine",
            f"ocr join gate 打回 '{spec_name}': {len(actionable)} 条 findings，"
            f"修复轮 {rounds + 1}/1（lane run {lane_run_id}）",
        )
        # 重派调用非阻塞守卫（code-review item 7df355652a13）：至此 spec 已落
        # bug-found、修复轮已记账、directive 已写——重派失败仅 WARNING 留痕
        # （含 run_id 与已记账轮次）后照常返回 "reject"，由 recovery/巡检通道
        # 按 bug-found 态拾取重派，与上方各写点的非阻塞守卫口径一致；否则
        # 异常在 pipeline 路径沿验证管线外溢、在 ocr 车道回调线程被吞成无
        # 现场 WARNING。
        try:
            self._pm._on_spec_bug_found(
                spec_name, failure_class="product", run_id=lane_run_id
            )
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回重派失败 '{spec_name}'（bug-found 态由 "
                f"recovery/巡检通道拾取，修复轮 {rounds + 1}/1 已记账，"
                f"lane run {lane_run_id}）: {type(e).__name__}: {e}",
            )
        return "reject"

    def _ocr_reject_fallback_redispatch(
        self, spec_name: str, lane_run_id: str, rounds: int
    ) -> None:
        """记账写点失败分支的兜底重派（code-review item 688c5a1ccc06）。

        spec 已 transition 到 bug-found，但周期恢复 RECOVERY_PROGRESS_STATUSES
        不含 bug-found、join 门重评只认 testing 态——只留痕返回会让修复链与
        重派链双双无人驱动、spec 悬置 bug-found。best-effort 调
        _on_spec_bug_found（其写前复查容忍 bug-found 态、自带 bug-found→
        implementing 重置与重派语义，可容忍重复记账由状态机拒绝兜底）；error
        与修复轮记账缺失由重跑轮再次打回时的 join 重评补写，轮次上限兜底
        有界。失败仅 WARNING 再留痕（守卫自愈通道兜底）。
        """
        try:
            self._pm._on_spec_bug_found(
                spec_name, failure_class="product", run_id=lane_run_id
            )
        except Exception as e:  # noqa: BLE001 —— 兜底重派失败仅留痕
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join gate 打回兜底重派失败 '{spec_name}'（bug-found "
                f"悬置待人工介入，修复轮记账 {rounds} 未落）: "
                f"{type(e).__name__}: {e}",
            )

    def _write_ocr_findings_directive(self, spec_name: str, findings: list,
                                      round_no: int) -> None:
        """写修复轮 directive 文件（任务 5.1 join 侧写点，prompt_builder 读）。

        原子替换；写失败仅 WARNING（修复轮注入缺席时实现者按无义务轮处理，
        gate 轮次上限仍兜底防死循环）。
        """
        # spec_name 净化后再拼路径（code-review item b789473c7eab，对齐
        # _prewrite_verifier_dispatch_stamp 同目录族既有口径）：下方
        # mkdir(parents=True) 在净化缺位时可于 project_root 外创建目录。
        # safe_component 最少返回 "_"（永不返回空），无「净化失败」分支。
        # JSON 内容里的 "spec" 字段保留原 spec_name（数据非路径）。
        from core.verify_engine.path_safety import safe_component

        path = (
            Path(self._pm.project_root)
            / ".fenix" / "verify-progress" / safe_component(spec_name)
            / "ocr_findings_directive.json"
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 原子落盘对齐 infra_breaker.py 写入范式（code-review item
            # c208b7542b6e）：同目录 mkstemp 生成唯一 tmp 名（join gate 多入口
            # 并发生成同一 spec 的 directive 时不再共用固定 tmp 路径，消除交错写
            # 把半截内容 replace 进正式文件的窗口）+ fsync（掉电/崩溃不留截断
            # 内容被下轮实现 prompt 误读）+ os.replace 原子替换。
            fd, tmp_str = tempfile.mkstemp(
                prefix=f".{path.name}.",
                suffix=".tmp",
                dir=str(path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "spec": spec_name,
                                "round": round_no,
                                "max_rounds": 1,
                                "findings": findings,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_str, str(path))
            finally:
                if os.path.exists(tmp_str):
                    try:
                        os.unlink(tmp_str)
                    except OSError:
                        pass
        except OSError as e:
            self._pm.logger.warning(
                "pm_engine",
                f"ocr findings directive 写入失败 '{spec_name}'（非阻塞）: {e}",
            )

    def _ocr_transfer_findings_to_ledger(self, spec_name: str, findings: list,
                                         lane_run_id: str, why: str) -> None:
        """findings 转 code-review 台账（任务 4.5/4.6，status=open）。

        台账条目词表仅 open/resolved/ignored（无 deferred，业务语义 deferred
        以 open + 描述注记承载）；spec_name 归属本 spec（spec_map 按同源指纹
        函数现算）；finding 附处置 reason（拼入 description）。落账异常仅
        WARNING——转台账是放行路径的观测增强，不阻塞 join。
        """
        try:
            from core.code_review import fingerprint as cr_fingerprint, upsert_findings

            mapped = []
            spec_map = {}
            for f in findings:
                if not isinstance(f, dict):
                    continue
                file_ = str(f.get("path") or "")
                content = str(f.get("content") or "").strip()
                if not file_:
                    continue
                category = str(f.get("category") or "general")
                title = content[:120] or "ocr finding"
                reason = str(f.get("reason") or "").strip()
                desc = content
                if reason:
                    desc = f"{content}\n\n[impl-ocr 处置注记] {reason}"
                mapped.append(
                    {
                        "file": file_,
                        "line": f.get("start_line") or 1,
                        "severity": str(f.get("severity") or "info"),
                        "category": category,
                        "title": title,
                        "description": desc,
                        "suggestion": str(f.get("suggestion") or ""),
                    }
                )
                spec_map[cr_fingerprint(file_, category, title)] = spec_name
            if not mapped:
                return
            stats = upsert_findings(
                self._pm.project_root,
                mapped,
                review_id=lane_run_id or f"impl-ocr-{spec_name}",
                review_kind="impl-ocr",
                spec_map=spec_map,
            )
            self._pm.logger.info(
                "pm_engine",
                f"ocr findings 转台账 '{spec_name}'（{why}）: "
                f"inserted={stats.get('inserted', 0)} "
                f"updated={stats.get('updated', 0)}",
            )
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"ocr findings 转台账失败 '{spec_name}'（非阻塞）: "
                f"{type(e).__name__}: {e}",
            )

    def _ocr_join_gate(self, spec_name: str, origin: str) -> str:
        """testing 出口 ocr join 门禁（任务 4.2-4.6 的机械裁决单点）。

        由 ``pipeline._apply_verified``（verified transition 前）与
        ``fast_track._fast_track_advance_to_verified``（testing 转移后）调用。

        Returns:
            - ``"pass"``：放行，调用方继续 verified 推进；
            - ``"defer"``：车道未就绪——已落 pending 停等标记/已幂等触发车道，
              调用方 MUST 停止推进（spec 停留 testing，tester 不重派）；
            - ``"reject"``：gate 档打回已在本方法内完成（bug-found + 修复轮
              重派），调用方直接返回。
        """
        from core.config import ConfigLoader

        if not self._impl_ocr_enabled():
            # 与其余 pass 出口对齐：停等标记残留会误导车道回调与巡检判别
            self._ocr_join_cleanup(spec_name)
            return "pass"
        fingerprint = self._ocr_current_fingerprint(spec_name)
        if fingerprint is None:
            # 无实现分支/分支 ref 不可得：无审查对象，放行留痕
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join 放行 '{spec_name}'（分支指纹不可得，无审查对象）",
            )
            self._ocr_join_cleanup(spec_name)
            return "pass"
        artifact = self._read_ocr_artifact(spec_name)
        status = artifact.get("status") if isinstance(artifact, dict) else None

        if status == "unavailable":
            # 任务 4.6：unavailable 两档均放行 + WARNING 审计留痕
            self._pm.logger.warning(
                "pm_engine",
                f"ocr 车道产物 unavailable，join 放行 '{spec_name}': "
                f"{str(artifact.get('reason') or '')[:200]}",
            )
            self._ocr_join_cleanup(spec_name)
            return "pass"

        if status == "completed":
            fp = artifact.get("fingerprint") or {}
            if (
                fp.get("branch"),
                fp.get("merge_base"),
                fp.get("head_commit"),
            ) != (
                fingerprint["branch"],
                fingerprint["merge_base"],
                fingerprint["head_commit"],
            ):
                # 任务 4.3：指纹 stale fail-closed——不采信不放行，触发按当前
                # 指纹重跑（在跑单飞去重），spec 停等。
                return self._ocr_join_await_lane(
                    spec_name, origin, fingerprint,
                    reason="产物指纹不新鲜（stale fail-closed），按当前指纹重跑",
                )
            findings = artifact.get("findings")
            if not isinstance(findings, list):
                findings = []
            actionable = [
                f for f in findings
                if isinstance(f, dict) and f.get("disposition") != "rejected"
            ]
            # completed 分支入口只清 pending（先于 actionable 分流）：reject 与
            # STATE 读取失败 defer 路径依赖此处先行清账，directive 须保留到各
            # 出口裁决后再清——故此处不走 _ocr_join_cleanup 双清。
            self._ocr_join_clear_pending(spec_name)
            if not actionable:
                self._ocr_join_cleanup(spec_name)
                return "pass"  # 双绿放行
            mode = ConfigLoader.get_impl_code_review_mode(self._pm.config)
            lane_run_id = str(artifact.get("run_id") or "")
            if mode == "advisory":
                # 任务 4.6：advisory 恒写台账后放行，永不打回
                self._ocr_transfer_findings_to_ledger(
                    spec_name, actionable, lane_run_id, "advisory 档放行"
                )
                self._ocr_join_cleanup(spec_name)
                return "pass"
            # 读侧守卫（code-review item 56d22fad1181，对齐同门禁上游共享读取器
            # _ocr_current_fingerprint 742743efdeaf 同款纪律）：read_one 是
            # flock+read_all 真实文件 IO，裸调瞬时 OSError 会穿出 join 门禁经
            # pipeline._apply_verified 裸消费中止本轮 verified 推进。失败不按
            # rounds=0 误入 reject 打回，停等下一轮重评（defer，_ocr_join_await_lane
            # 内部自带 fail-open 保护，与 pass/defer/reject 三态契约兼容）。
            try:
                entry = self._pm.state_machine.read_one(spec_name) or {}
            except Exception:  # noqa: BLE001 —— 读取 IO 失败停等重评
                return self._ocr_join_await_lane(
                    spec_name, origin, fingerprint, reason="STATE 读取失败"
                )
            rounds = self._parse_int_field(entry, "_ocr_fix_rounds", 0)
            if rounds < 1:
                return self._ocr_join_reject(
                    spec_name, entry, actionable, rounds, artifact, origin
                )
            # 任务 4.5：修复轮上限（_ocr_fix_rounds >= 1）仍出现的 findings
            # 全部转台账（status=open、spec 归属本 spec），join 放行防死循环。
            self._ocr_transfer_findings_to_ledger(
                spec_name, actionable, lane_run_id,
                f"修复轮上限（{rounds}）后仍出现，转台账放行",
            )
            self._ocr_join_cleanup(spec_name)
            return "pass"

        # 产物缺失/损坏（车道未运行或未完成）→ 幂等触发 + 停等（任务 4.2，
        # 覆盖 daemon 重启恢复经重派路径再派 verifier、无 merge-back 事件的形态）
        return self._ocr_join_await_lane(
            spec_name, origin, fingerprint, reason="产物缺失或车道未完成"
        )

    def _on_impl_ocr_lane_finished(self, spec_name: str, run_id: str) -> None:
        """车道完成回调（任务 4.1/4.2 唤醒侧）：重评 join 并应用 deferred 推进。

        仅当 spec 停留在 testing 且 pending 停等标记在场时动作；其余形态
        （tester 未完成/规格已迁移/旧回调）幂等空转。
        """
        sm = self._pm.state_machine
        # 入口读取守卫（code-review item 07ceb51998fe，对齐兄弟站点
        # _resume_verified_after_ocr 的 1ebc8470edca 与 _ocr_current_fingerprint
        # 的 742743efdeaf 读侧守卫纪律）：read_one 是 flock+read_all 真实文件
        # IO，读取失败裸穿出本方法仅被车道线程 finally 的回调 except（「ocr
        # 车道完成回调异常」WARNING）吞掉——此刻 _ocr_lane_inflight 已摘除
        # （车道已收工）、停等标记仍在场却再无任何唤醒者，spec 滞留 testing
        # 直到 engine stuck-testing 周期恢复阈值兜底（复位 implemented 重派
        # verifier，白烧一整轮验证且落误导性 Auto-recovered error）。
        try:
            entry = sm.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 — 停等唤醒读取失败不裸穿回调链
            # best-effort 重新武装停等标记（幂等；只写 _ocr_join_wait——
            # origin 依赖本次读取不可知，不覆盖在册 _ocr_join_agent 以免
            # fast-track/pipeline 续做归因错乱；产物已在场，下轮 join 重评
            # 即走 completed 分支收尾），并升级 ERROR 留痕供对账。
            try:
                sm.update_spec(spec_name, {"_ocr_join_wait": 1})
            except Exception:  # noqa: BLE001 — 写回失败降级滞留，巡检兜底
                pass
            self._pm.logger.error(
                "pm_engine",
                f"ocr 车道完成回调 STATE 读取失败 '{spec_name}'（lane run "
                f"{run_id}；尝试重新武装停等标记，留下轮 join 重评）: "
                f"{type(e).__name__}: {e}",
            )
            return
        if not entry.get("_ocr_join_wait"):
            return  # tester 未完成或无停等义务——tester 出口时 join 门禁即时裁决
        if entry.get("status") != "testing":
            return  # spec 已迁移（冻结/人工接管等）——不再唤醒推进
        origin = entry.get("_ocr_join_agent") or "planner-judge"
        self._pm.logger.info(
            "pm_engine",
            f"ocr 车道完成唤醒 join 重评 '{spec_name}'（origin={origin}，"
            f"lane run {run_id}）",
        )
        decision = self._ocr_join_gate(spec_name, origin)
        if decision == "pass":
            self._resume_verified_after_ocr(spec_name, origin)
        # "reject"：打回已在 gate 内完成；"defer"：gate 幂等重触发新车道后继续停等

    def _resume_verified_after_ocr(self, spec_name: str, origin: str) -> None:
        """停等唤醒后的 verified 推进续做（任务 4.2）。

        - pipeline 起源（origin=planner-judge）：重载验证报告后重入
          ``_apply_verified``——门禁（进度核对/报告闸/洗白门）幂等重跑，通过后
          完成 testing → verified；
        - fast-track 起源：重入 ``_fast_track_advance_to_verified``——
          implemented→testing 已发生，同状态转移幂等保证安全。
        """
        from types import SimpleNamespace

        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 — 停等收尾读取失败不裸穿回调链
            # 停等标记已被 _ocr_join_gate completed 分支先行清除（先于 pass
            # 返回），此处读取失败若仅沿车道回调 except WARNING 留痕，spec
            # 滞留 testing、车道回调亦已消费、再无唤醒（code-review item
            # 1ebc8470edca）——写回停等 pending 重新武装 join 停等路径：
            # 产物已在（车道刚完成），下轮 join 重评即走 completed 分支收尾。
            try:
                self._pm.state_machine.update_spec(
                    spec_name, self._ocr_join_pending_fields(origin)
                )
            except Exception:  # noqa: BLE001 — 写回失败降级滞留，巡检兜底
                pass
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join 停等收尾 STATE 读取失败 '{spec_name}'"
                f"（尝试写回停等标记，留下轮 join 重评）: "
                f"{type(e).__name__}: {e}",
            )
            return
        tester_run = entry.get("tester_run") or "ocr-join-resume"
        try:
            if origin == "fast-track":
                self._fast_track_advance_to_verified(
                    spec_name, SimpleNamespace(run_id=tester_run)
                )
                return
            report = None
            try:
                from core.verify_report import _load_report_json

                report = _load_report_json(self._pm.project_root, spec_name)
            except Exception:  # noqa: BLE001 — 报告重载失败按空失败集记录
                report = None
            # 经门面单跳调用（design D3 规则 3，code-review item 525fd816c134）：
            # 不再穿透 self._pm._verification._apply_verified 私有链——pipeline
            # 私有方法重命名时只在门面注册表一处断链，而非 ocr 每次停等唤醒即
            # AttributeError 被下方 except 吞成 WARNING、spec 滞留 testing。
            self._pm._apply_verified(
                spec_name, SimpleNamespace(run_id=tester_run), report
            )
        except Exception as e:  # noqa: BLE001 — 续做失败不崩溃，留下次唤醒/扫描兜底
            self._pm.logger.warning(
                "pm_engine",
                f"ocr join 续做 verified 失败 '{spec_name}'（非阻塞）: "
                f"{type(e).__name__}: {e}",
            )

    def _run_spec_review_worker(self, spec_name: str):
        """评审 run worker 线程体（fix-spec-review-blocking-dispatch 1.8）。

        - 四步链（锚点落盘 → 快照 → 执行 → 机械收口）保留在
          ``SpecReviewManager.dispatch_review`` 内、在本线程调用栈闭合；
        - 在飞登记释放时点 MUST NOT 晚于锚点落盘（design D4 重入安全性）：
          构造完成后、调用 ``dispatch_review`` 之前先释放 ``_active_reviews``
          的本次登记（幂等 discard），锚点落盘后由 ``reviewer_run`` 判据接力
          ——否则同一 worker 线程内的续 attempt 重入 ``dispatch_review`` 入口
          见自己仍在集合中而被拒，评审收口被自己挡住；
        - 同一锁段内在 ``_reviews_dispatching`` 置位过渡在飞登记（code-review
          item e3d1d53906cb）：释放后、锚点落盘前的过渡窗口对外仍判在飞
          （判据消费点 ``_review_entry_ready``），堵住同 spec 第二条评审条目
          并发派发窗口；收尾 finally 幂等释放，重试接力不被延迟；
        - 四步链**内部**异常已由 ``dispatch_review`` 自吞并走
          ``_handle_review_failure``（重试/冻结），不会传播到这里；
        - 四步链**之外**异常（快照/日志路径异常等）：此时 spec 可能停在
          reviewing 且 reviewer_run 未被推进，MUST 显式收口——清
          ``reviewer_run``、保持 ``reviewing``、写 ``_dispatch_backoff_until``
          （与 rollback.py spec-review 回滚分支同口径，9d6d6fc2cbf4 /
          4cfd81f3fda2：紧随其后的 ``_enqueue`` 重入队条目会被本 worker
          finally 的 ``_process_queue`` 立即重扫放行，缺退避字段时确定性异常
          形成「派发→异常→入队→立即再派发」紧凑循环）、重新入队
          （spec-review-recovery spec Scenario「worker 内异常走统一回滚」），
          MUST NOT 只记日志了事。注意构造 ``SpecReviewManager`` 失败发生在本
          函数 try 之前（构造在释放前，见下），不进本显式收口——沿
          ``_run_agent_worker`` 外层 except 落 ``_rollback_failed_dispatch``
          的 spec-review 分支兜底（清锚点+退避、明文不重入队，由 recovery 的
          reviewing 分支拾取）。
        """
        # 构造在释放前：构造失败时登记仍保留，由上层 finally 兜底释放。
        from core.pm_engine.spec_review import SpecReviewManager

        review_manager = SpecReviewManager(
            self._pm.project_root,
            self._pm.state_machine,
            self._pm.agent_runner,
            self._pm,
            self._pm.config,
            self._pm.logger,
        )
        # 释放时点：不晚于四步链锚点 reviewer_run 落盘
        with self._queue_lock:
            # 过渡登记与释放同一锁段完成（code-review item e3d1d53906cb）：
            # _active_reviews 释放后、锚点落盘前的窗口内由 _reviews_dispatching
            # 接力在飞判定（判据见 _review_entry_ready），防同 spec 第二条
            # 评审条目在窗口内被并发派发；收尾 finally 幂等释放。
            self._reviews_dispatching.add(spec_name)
            self._active_reviews.discard(spec_name)
        try:
            review_manager.dispatch_review(spec_name)
        except Exception as e:
            self._pm.logger.error(
                "pm_engine", f"评审 worker 异常（四步链外）: {spec_name}: {e}"
            )
            try:
                # 退避窗先于收口写求值（rollback.py 8db6f4463d58 同款独立守卫）：
                # 配置消费异常回退缺省 300s，不中止下方清锚点/重入队收口。
                now_ts = int(time.time())
                try:
                    backoff_until = (
                        now_ts + self._pm._dispatch_rollback_backoff_seconds()
                    )
                except Exception:  # noqa: BLE001 — 回退缺省退避窗
                    backoff_until = now_ts + 300
                # 显式收口：清锚点、保持 reviewing、重新入队由队列接力
                # （recovery 的 reviewing 分支作为最终兜底拾取）。
                # 派发退避与 rollback.py spec-review 回滚分支同口径（code-review
                # item 4cfd81f3fda2，先例 9d6d6fc2cbf4）：重入队条目随后被
                # _run_agent_worker finally 的 _process_queue 立即重扫——此刻
                # _active_reviews 已在前述锁段 discard、_reviews_dispatching 由
                # 本函数 finally 摘除后才重扫，spec 仍 reviewing，
                # _review_entry_ready 会立即放行再派发；确定性异常（状态机 IO/
                # 快照路径反复抛错）将形成「派发→异常→入队→立即再派发」紧凑
                # 循环（连扫描间隔都没有）。退避期内条目留队列被
                # _dispatch_backoffed 拦下，过期自然恢复。
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "reviewer_run": None,
                        "error": f"spec-review-incomplete: worker 异常: {e}",
                        "_dispatch_backoff_until": backoff_until,
                    },
                )
                entry = self._pm.state_machine.read_one(spec_name) or {}
                if entry.get("status") == "reviewing":
                    self._pm._enqueue(spec_name, "spec-review")
            except Exception as e2:
                self._pm.logger.error(
                    "pm_engine",
                    f"评审 worker 异常收口失败（交 recovery 兜底）: {spec_name}: {e2}",
                )
        finally:
            # 过渡在飞登记释放（幂等，code-review item e3d1d53906cb）：worker
            # 收工即摘除，重试入队的接力条目由 _run_agent_worker finally 的
            # _process_queue 在摘除后重扫派发，重试接力不被本登记延迟
            # （D4 重入安全性不受影响——dispatch_review 入口防重派判据仍只查
            # _active_reviews）。
            with self._queue_lock:
                self._reviews_dispatching.discard(spec_name)


# 公开访问面（code-review item 6ee1e808485c）：timeline.py 跨组消费改用公开名
# （不跨组消费下划线私有名，形态对齐 timeline.py 尾部公开访问面先例），与
# _normalized_int_value 同一函数对象单源绑定。
normalized_int_value = _normalized_int_value
