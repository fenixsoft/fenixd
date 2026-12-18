"""fast_track.py — F fast-track 车道（refactor-giant-classes D1/D3/D5）。

原为 Dispatcher 的 17 个方法，refactor-giant-classes 拆包时原样搬移为
mixin（方法体零改动；当时的中转文件 core/pm_engine/dispatch/_legacy.py
已随拆包完成移除）。F 组方法在原 Dispatcher 中被 P 组（repair）物理
分隔（段1：scale_precheck..reconcile_and_merge，段2：
hard_check_fast_track..deliverable_gate），两段合并在本模块中。

跨组协作（_direct_rehearsed_to_repair / _should_enter_repair /
_dispatch_repair_lane 等 P 组方法，现位于 core/pm_engine/dispatch/
repair_lane.py，与其余各组 mixin 同拼装于 Dispatcher）仍经宿主实例
`self.<method>` 协作。

D3 patch 缝隙：本组使用 `time` 模块，经模块顶部导入——测试
patch time 模块对象属性全进程共享，重绑依旧生效。
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from core.agent_runner.failure_model import (
    latest_transcript_for_run,
    result_missing_attribution,
)
from core.fast_track_result import (
    budget_tier_for_scale,
    estimate_spec_scale,
    get_scale_precheck_config,
)
from core.git_base_branch import resolve_base_branch
from core.state_machine import (
    ENV_BLOCK_ROUNDS_FIELD,
    FROZEN_FIELD,
    FROZEN_HOLD_FIELD,
)
# 零变更成功哨熔断阈值自包门面导入（code-review item 2e698b1a6352）：原定义于
# 本文件、full 车道（queue.py 零变更哨 twin 分支）以字面量 3 并列，构成四处
# 手工同步的双维护，现单点上移至 core.pm_engine.dispatch.__init__（与
# DEFAULT_DISPATCH_BACKOFF_SCHEDULE 同层；__init__ 内常量定义先于子模块接入
# 行，导入无环，backoff.py 先例）。
from core.pm_engine.dispatch import (  # noqa: E402
    ZERO_CHANGE_BREAKER_ATTEMPTS,
)
from core.pm_engine.dispatch.repair_lane import _max_retries, _merge_breaker_threshold
# run 终态失败四段分类单一落点（code-review item c1856fddf96c）：分类判定与
# 终态类别常量消费 full 车道（queue.py）同一实现（指纹/标记常量在分类器内
# 共用 provider_circuit/harness 权威源，本车道不再各自 import）。queue 不
# 反向 import 本模块，导入无环；queue 子模块经 dispatch/__init__ 常量区之后
# 接入（backoff.py 先例）。
from core.pm_engine.dispatch.queue import (  # noqa: E402
    RUN_TERMINAL_INFRA_DETERMINISTIC,
    RUN_TERMINAL_MODEL_CHAIN,
    RUN_TERMINAL_PROVIDER_CIRCUIT,
    RUN_TERMINAL_PROVIDER_TRANSIENT,
    _classify_run_terminal_failure,
    freeze_counter_note,
)

# 规模降级改写失败封顶（code-review item b5c3eb608a92）：_rewrite_fast_track_
# to_full 在降级路径连续失败达此次数后，跳过本轮重派入队（spec 保持 ready
# 等周期扫描兜底），斩断「改写失败 → ready↔降级零间隔空转」的无界循环；
# 改写成功即清零计数。
SCALE_DOWNGRADE_REWRITE_FAILURE_LIMIT = 3


class FFastTrackMixin:
    """F fast-track 车道（design D1 表 B F 组）。"""

    def _fast_track_scale_precheck(self, spec_name: str) -> tuple:
        """fast-track 派发前规模预估：返回 (scale, tier)，含预留日志。

        - 配置 ``agents.scale_precheck``（设置界面「预算」页签）总开关关闭时
          **整个跳过预检**，返回 ``(0, "disabled")``——调用方据此既不写
          higher 档位标记也不触发 full 降级（回到预检上线前行为）；
        - scale = estimate_spec_scale(spec_dir)：tasks.md 未勾选任务条数 ×1
          + 声明段交付物数 ×2；
        - tier = budget_tier_for_scale(scale, higher/full 阈值取自配置)；
        - 预检异常（tasks.md 缺失/IO 失败/路径非法）保守低档放行（design D2，
          不阻断派发），WARNING 留痕；异常不扩散（不抛）。
        - 日志含 spec、规模分、档位（任务 2.1「预留日志」）。
        """
        # 开关与阈值取同一份配置快照（code-review item 61bc711dab89）：
        # 同一轮预检只读一次，避免两读之间设置保存新阈值时开关按旧值判过、
        # tier 按新阈值算出的取值不一致窗口。
        cfg = self._scale_precheck_config()
        if not cfg["enabled"]:
            self._pm.logger.debug(
                "pm_engine",
                f"fast-track 规模预检已关闭，跳过 '{spec_name}'",
            )
            return 0, "disabled"
        # spec_name 净化后再拼路径（code-review item 617d2fd35689，与
        # _hard_check_fast_track 的 e23321fe7915 同目录族口径统一）：预检读点
        # 与升级写点同走 safe_component，防 ../ 形态的 spec_name 拼出
        # spec/changes 之外的路径；safe_component 最少返回 "_"（永不返回空），
        # 无「净化失败」分支需要跳过。
        from core.verify_engine.path_safety import safe_component

        spec_dir = (
            self._pm.project_root / "spec" / "changes" / safe_component(spec_name)
        )
        scale = 0
        tier = "normal"
        try:
            scale = int(estimate_spec_scale(spec_dir, logger=self._pm.logger))
            tier = budget_tier_for_scale(
                scale,
                higher_threshold=cfg["higher_threshold"],
                full_threshold=cfg["full_threshold"],
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 规模预检异常 '{spec_name}'（低档放行）: {e}",
            )
        self._pm.logger.info(
            "pm_engine",
            f"fast-track 规模预检 '{spec_name}': scale={scale} tier={tier}",
        )
        return scale, tier

    def _scale_precheck_config(self) -> dict:
        """读取并归一化 ``agents.scale_precheck``（缺省 enabled=True / 30 / 45）。

        归一化（非法值回退缺省、阈值倒挂整段回退）单点在
        ``core.fast_track_result.get_scale_precheck_config``，与设置界面读侧
        同源，避免展示值与生效值脱节。
        """
        return get_scale_precheck_config(self._pm.config or {})

    def _downgrade_fast_track_scale(self, spec_name: str, scale: int) -> None:
        """full 档规模降级：fast-track 大任务面改走完整模式（design D1）。

        - 改写 .spec.yaml mode → full（复用既有升级路径的改写语义）；
        - spec 状态回滚 ready（error 写明降级原因与规模分），重新入队
          implementer（完整模式车道，预算闸门/内容完整性闸门同层生效）；
        - 本次不启动 fast-track run、不递增实现预算（_run_agent_worker 调用
          点先于 _increment_impl_run_budget_used）；
        - 改写失败仅 WARNING（非阻塞），但有界记账封顶（code-review item
          b5c3eb608a92）：改写连续失败达 SCALE_DOWNGRADE_REWRITE_FAILURE_LIMIT
          后跳过本轮重派入队（spec 保持 ready 等周期扫描兜底），不再零间隔
          空转刷 WARNING/占队列轮次；改写成功即清零计数。

        （fix-fasttrack-recovery-resume D4 锚点要求）本路径 MUST NOT 清空
        ``branch``/``implementer_run``，MUST NOT 消费 ``_recovery_resume``——
        降级后走 implementer 车道，由后者按其分支消费续做标记（design D4）：
        降级路径在 dispatch 入口的续做判定**之前** return，若此处清锚点/消费
        标记，随后的 implementer 派发将丢失可续做的保留分支。
        """
        # _rewrite_fast_track_to_full 内部已自吞改写异常（仅记 WARNING，非阻塞），
        # 返回 False 表示改写失败/跳过（mode 仍为 fast-track）。
        rewrite_ok = self._rewrite_fast_track_to_full(spec_name)
        # 改写失败有界记账（code-review item b5c3eb608a92）：失败时下轮派发重读
        # mode 仍为 fast-track，规模预检再次降级，形成零间隔空转循环。spec 级
        # 内存计数（daemon 生命周期内有效，重启清零；记账为尽力而为——派发线程
        # 并发进入同一 spec 时极端下可丢一次递增，仅影响封顶晚一轮触发，不阻塞
        # 主流程，对齐 bump_counters 失败守卫的容忍口径）达
        # SCALE_DOWNGRADE_REWRITE_FAILURE_LIMIT 后跳过本轮 _enqueue。
        failures = getattr(self, "_scale_downgrade_rewrite_failures", None)
        if failures is None:
            failures = self._scale_downgrade_rewrite_failures = {}
        # 条目生命周期惰性裁剪（code-review item 887511997e8f）：上方 pop 只在
        # 改写成功时清零；spec 在改写持续失败期间被归档/删除后不再有同名
        # dispatch 进入本路径，条目会残留到 daemon 重启（无界增长模式）。借
        # 本路径执行时机按 STATE 现存 spec 集合整表裁剪一次，不新建归档钩子；
        # STATE 瞬态不可读时跳过本轮裁剪（记账尽力而为口径，不阻塞降级主流程）。
        if failures:
            try:
                existing = self._pm.state_machine.read_all() or {}
                for stale in [n for n in failures if n not in existing]:
                    failures.pop(stale, None)
            except Exception as sweep_err:  # noqa: BLE001 —— 裁剪失败不放大处置
                self._pm.logger.debug(
                    "pm_engine",
                    "规模降级失败计数字典惰性裁剪跳过: "
                    f"{type(sweep_err).__name__}: {sweep_err}",
                )
        # 解冻清零纪律（code-review item 2603b17feda0，知识页 dispatch-retry-
        # accounting「解冻即给 SPEC 完整的新重试预算」）：本计数是进程内存
        # dict，不在 unfreeze_spec/_RETRY_COUNTER_RESETS 的 STATE 清零集内；
        # spec 在改写持续失败期间被冻结转人工、人工解冻重派后，残留计数会使
        # 新链首轮改写失败即判 stuck 跳过入队（与 merge 熔断分支归零
        # _repair_round 的同族形态一致，只是载体从 STATE 字段变成内存 dict）。
        # 识别口径：add_spec 不种 frozen 键、只有冻结/解冻机器写入——键缺位=
        # 从未冻结（继续失败链常态）不复位，不弱化 b5c3eb608a92 的空转封顶；
        # 键在场且为 False（经历解冻）且 _retry_count 已被解冻清零（继续链的
        # implementer 失败轮会 bump 出非零，可与新链首轮区分；多轮解冻循环
        # 每轮解冻各清零一次，故各得一次复位）→ pop 归还完整预算。STATE 瞬态
        # 不可得时跳过本判定（记账尽力而为口径，不阻塞降级主流程）。
        try:
            _entry = self._pm.state_machine.read_one(spec_name) or {}
            if (
                FROZEN_FIELD in _entry
                and not _entry.get(FROZEN_FIELD)
                and not int(_entry.get("_retry_count") or 0)
            ):
                failures.pop(spec_name, None)
                self._pm.logger.warning(
                    "pm_engine",
                    f"规模降级改写失败计数随解冻复位 '{spec_name}'（解冻即给"
                    f"完整新重试预算，前链残留计数不侵占新链）",
                )
        except Exception:  # noqa: BLE001 —— 解冻复位探测失败不放大处置
            pass
        if rewrite_ok:
            failures.pop(spec_name, None)
            stuck = False
        else:
            failures[spec_name] = failures.get(spec_name, 0) + 1
            stuck = failures[spec_name] >= SCALE_DOWNGRADE_REWRITE_FAILURE_LIMIT
        # （fix-fasttrack-recovery-resume D4）本 update_spec 只写 status/error——
        # **不得**在此清空 branch/implementer_run，也**不得**消费 _recovery_resume：
        # 降级后走 implementer 车道，保留的锚点与标记须原样交给其派发入口消费。
        # 状态写盘不穿透降级链（code-review item 73b9b83a67c9，对齐
        # backoff._handle_dispatch_lock_conflict / adjudication._all_clear_proceed
        # 口径）：STATE 瞬态 IO/锁异常仅 WARNING 留痕后继续 stuck 判定与
        # _enqueue，避免异常跳过本轮降级入队；写失败时降级原因缺失由周期
        # 扫描兜底。
        # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
        # _error_write_frozen_recheck）：窗口内并发 freeze_for_human 的冻结
        # error（内嵌「原状态 X」还原锚点）不在冻结剥离范围、会被本 ready 写
        # 覆盖。已冻结即放弃本轮降级写与 implementer 入队，冻结现场保留待
        # 人工解冻。
        if self._error_write_frozen_recheck(spec_name, "fast-track 规模降级"):
            return
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "status": "ready",
                    "error": (f"fast-track 规模预检降级完整模式（scale={scale}，任务面超阈）"),
                },
            )
        except Exception as werr:
            self._pm.logger.warning(
                "pm_engine",
                f"规模降级状态写盘失败 '{spec_name}'（非阻塞）: "
                f"{type(werr).__name__}: {werr}",
            )
        if stuck:
            # 封顶兜底：不再入队（零间隔空转循环的「零间隔」半边在此斩断），
            # spec 已保持 ready + error，等待周期扫描/人工通道重新派发。
            self._pm.logger.error(
                "pm_engine",
                f"fast-track 规模降级改写连续失败 {failures[spec_name]} 次 "
                f"'{spec_name}'（mode 未改为 full，继续入队将零间隔空转）— "
                f"跳过本轮 implementer 入队，spec 保持 ready 等周期扫描兜底",
            )
            return
        # 入队守卫（code-review item 3169b21378c1，对齐本文件其余入队点
        # 2958ab6db4da 同款收敛口径）：_enqueue 首行经 _get_spec_priority →
        # state_machine.read_one 读 STATE（该读取无守卫），瞬时 IO 异常从入队
        # 调用本身抛出，沿 queue.py _run_agent_worker fast-track 分支派发主链
        # 外层 except 外泄、打断本轮派发循环。ready 已落盘，失败记 WARNING
        # 后交周期扫描按 ready 白名单兜底，MUST NOT 放大处置。
        try:
            self._enqueue(spec_name, "implementer")
        except Exception as enq_e:  # noqa: BLE001 —— 降级入队失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 规模降级 implementer 入队失败 '{spec_name}'"
                f"（ready 已落盘，交周期扫描按 ready 白名单兜底）: "
                f"{type(enq_e).__name__}: {enq_e}",
            )
            return
        self._pm.logger.warning(
            "pm_engine",
            f"fast-track 规模预检降级 '{spec_name}'：scale={scale} 超阈，"
            f"改走完整模式 implementer 车道（不再按 3.5h 统一档）",
        )

    def _run_fast_track_worker(
        self, spec_name: str, pre_wt_path: Path | None = None
    ) -> None:
        """处理 fast-track 单 run 结果：守卫 → 硬校验 → 状态推进。

        在 _run_agent_worker 的 fast-track 分支被同步调用（同线程，预算已递增）。
        完整路径：ensure_spec_committed → run_fast_track → guards → merge →
        hard-check → state advance；任一步骤失败按失败重派（与 implementer 同语义）。

        Args:
            spec_name: SPEC 名称。
            pre_wt_path: 可选。非 None 时经 ``agent_runner.run_fast_track``
                透传到 ``_execute_agent``——在既有 worktree 内续做
                （interrupt-recovery-preserve 恢复续做），不创建新 worktree；
                语义与 implementer 车道的 ``run_implementer(pre_wt_path=...)``
                相同。本方法是 ``run_fast_track`` 的**唯一**调用点（queue.py
                fast-track 分支），无其它调用点需同步。
        """
        wm = self._pm.agent_runner.worktree_manager
        try:
            wm.ensure_spec_committed(spec_name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track ensure_spec_committed 失败 '{spec_name}': {e}（非阻塞）",
            )

        # ── 派发时落可信基线快照（add-declaration-relocation-protocol D3）──
        # 把当前**主树**声明集合快照到 .fenix/verify-progress/<spec>/
        # declaration-baseline.json（worktree 之外，实现 Agent 路径不写入），
        # 作为收工守卫收缩防护的独立参照系。
        # 写入异常仅 WARNING 不阻塞派发（收缩防护该轮降级保守）。
        try:
            from core.deliverables import snapshot_declaration_baseline

            snapshot_declaration_baseline(
                spec_name,
                f"ft-dispatch-{int(time.time())}",
                self._pm.project_root,
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 基线快照落盘失败 '{spec_name}'（仅 WARNING 不阻塞）: {e}",
            )
        try:
            result = self._pm.agent_runner.run_fast_track(
                spec_name, pre_wt_path=pre_wt_path
            )
        except Exception as e:
            self._pm._rollback_failed_dispatch(spec_name, "fast-track", e)
            return

        # verify-process-lifecycle（D3 dispatch 兜底）：runner success 返回后的
        # hand-off 边界内抛异常时，runner 的 finally 因 fast-track 属 handed_off
        # 而跳过收割——此处兜底收割 result.worktree_path 的 dev-server 注册条目，
        # 避免 keep/release 判定未执行而 dev-server 永久滞留。
        try:
            self._run_fast_track_flow(spec_name, result)
        except Exception:
            self._harvest_fast_track_worktree(spec_name, result)
            raise

    def _run_fast_track_flow(self, spec_name: str, result) -> None:
        """fast-track run 结果处理主体（守卫/校验/推进）。

        与 _run_fast_track_worker 分离，使 worker 可对其包 try/except 兜底收割
        （verify-process-lifecycle D3）。任一步骤失败按失败重派同语义返回。
        """
        # ── 冻结终止 hold-state（add-freeze-stop-inflight-agents 3.2）──
        # 被冻结终止的 fast-track run：独立保持分支，在 cancelled 分支之前
        #（spec 级 > run 级）。只写 _frozen_hold 标记 + error、不翻转 status、
        # 不动 _retry_count/_merge_fp/_merge_streak、不入队重派、不豁免预算；
        # worktree 保留语义不变（runner 保留现场供解冻后续做）。
        # 判定用 `is True`（修复验证轮 BUG：MagicMock 替身自动生成 truthy
        # 属性，裸布尔会误判）；生产结果 frozen_terminated 为显式 bool。
        if getattr(result, "frozen_terminated", False) is True:
            ft_err = getattr(result, "error", None) or ""
            frozen_err = (
                f"run 因 spec 冻结被终止（进度已保全，解冻后续做）"
                f"{': ' + ft_err if ft_err else ''}"
            )
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track run 因 spec 冻结被终止 '{spec_name}' — "
                f"_frozen_hold，不重试/不重派: {frozen_err}",
            )
            # hold-state 写点守卫（code-review item 683c2cefd551，对齐 full 车道
            # queue.py 96d043640103 / repair_lane 3005bf766ee5 同族守卫范式）：
            # mark_frozen_hold 是真实 STATE IO（flock + read/write），裸调若瞬时
            # 抛错会沿 flow → worker 外层 except 先经 _harvest_fast_track_worktree
            # 停止 result.worktree_path 的 dev-server 注册条目并扫杀游离进程
            # （损害 runner 有意保留供解冻续做的冻结现场），随后被兜底成
            # _rollback_failed_dispatch——implementing → ready 清字段重派，本分支
            # 「不重试/不重派、不入队重派」的 hold-state 契约被放大成通用回滚，
            # unfreeze 续做通道（_frozen_hold → _resolve_preserved_branch 判据）
            # 对该 run 不可达。失败仅 WARNING 留痕并早退（保留冻结现场，
            # 不落入回滚重派）。
            try:
                self._pm.state_machine.mark_frozen_hold(
                    spec_name, frozen_err)
            except Exception as fz_e:  # noqa: BLE001 —— 写失败不放大为重派
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 冻结 hold-state 写入失败 '{spec_name}'"
                    f"（保留冻结现场早退，不落入回滚重派）: "
                    f"{type(fz_e).__name__}: {fz_e}",
                )
            return

        # ── 人工取消 hold-state（add-run-cancel D4，fast-track 同语义）──
        # 被取消的 fast-track run 结果 cancelled=True：只写 error、不翻 status、
        # 不动 _retry_count/_merge_fp/_merge_streak、不入队重派；worktree
        # 保留语义不变（_keep_fast_track_worktree 幂等，runner 已在取消路径保留）。
        # 判定与上方 frozen_terminated 同用 `is True`（MagicMock 替身自动生成
        # truthy cancelled 属性，裸真值会把正常 run 误入取消分支；生产结果
        # cancelled 为显式 bool，runner.py 取消路径写 True）。
        if getattr(result, "cancelled", False) is True:
            ft_err = getattr(result, "error", None) or ""
            cancelled_err = f"run 被人工取消：{ft_err}" if ft_err else "run 被人工取消"
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track run 被人工取消 '{spec_name}' — hold-state，"
                f"不重试/不重派: {cancelled_err}",
            )
            # hold-state 写点守卫（code-review item 8750dd665933，对齐 full 车道
            # queue.py 96d043640103 / repair_lane 3005bf766ee5 同族取消 hold-state
            # 写点守卫范式）：update_spec 是真实 STATE IO（flock + read/write），
            # 裸调若瞬时抛错会沿 flow → worker 外层 except 被兜底成
            # _rollback_failed_dispatch——取消场景 spec 仍 implementing，回滚的
            # ready 写前状态复查会放行，覆写 error 并重派新 run，用户取消意图与
            # _cancelled_hold 标记丢失（重启恢复/监测链路也无从跳过该 spec）。
            # 失败仅 WARNING 留痕并早退（保留取消现场，不落入回滚重派）。
            try:
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "error": cancelled_err,
                        # 取消保持持久标记（fix-cancel-holdstate-recovery D1）。
                        "_cancelled_hold": True,
                    },
                )
            except Exception as cc_e:  # noqa: BLE001 —— 写失败不放大为重派
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 取消 hold-state 写入失败 '{spec_name}'"
                    f"（保留取消现场早退，不落入回滚重派）: "
                    f"{type(cc_e).__name__}: {cc_e}",
                )
            return

        # ── 读取结果文件（fast-track 结果文件是强制的，缺文件 = 失败） ──
        ft_result = self._pm._read_implementer_result(spec_name)
        if ft_result is None:
            # ── 结果文件缺失分流（fix-fasttrack-resultfile-missing-redispatch D2）──
            # 两起事故：分支已提交的成果被当「run 死亡」discard 后从零重派
            # （add-turn-limit-anchor-c run1 / add-main-tree-deps-provision run1，
            # 均已全量提交仍判死亡）。结果文件缺失但实现分支相对 main 已有提交
            # → 不判死亡：不回退预算、不 reset ready，merge 分支 + 改写
            # .spec.yaml mode→full + enqueue 完整模式 verifier 补齐缺失的 verdict，
            # 随后走既有 verified→done 门。分支零提交/无 branch → 维持既有
            # 死亡豁免 + reset ready + 自动重派（原封不动）。
            # result.success 门：runner 仅在 success 时填 branch（runner.py:2644），
            # 失败/中断 run 的 branch 为空——显式保留该前置，对齐 spec WHEN 子句
            # 「正常收工（exit 0，result.success 为真、result.branch 非空）」。
            # （fix-fasttrack-recovery-resume 4.1 出口矩阵：结果文件缺失分流）
            # 本出口对 branch/implementer_run/_recovery_resume 均**不触碰**——
            # merge 路径（_handle_fast_track_missing_result_merge）复用成功语义，
            # 失败路径（_handle_fast_track_failure）仅退预算/重试，均不新增清锚点
            # 也不消费恢复标记（标记属 dispatch 入口一次性消费，见 queue.py）。
            if getattr(result, "success", False) and self._pm._implementation_branch_has_commits(
                result
            ):
                self._handle_fast_track_missing_result_merge(spec_name, result)
                return
            self._keep_fast_track_worktree(spec_name, result)
            # 文案面向人：说明发生了什么 + 系统将自动重试（轮次由
            # _handle_fast_track_failure 按实际计数追加）。"fail-closed 不推进"
            # 类状态机术语曾让用户误读为 spec 被阻塞（2026-09-04 反馈）。
            # 豁免判据传真实归因而非上方固定人文案（code-review item
            # 2d2da33c5b15，对齐 full 车道 queue.py 死亡 run 豁免形态：
            # run_reason 用 result.error、error 字段用人话文案）——固定文案
            # 永不命中监督击杀关键词，会把监督超时/停滞击杀的 run 误豁免。
            # （code-review item f5b9219c279b）success 收工时 result.error 恒为
            # None，裸 getattr 会把豁免判据落回上方固定人文案（缺真实终态
            # 归因）——此形态补「正常收工但零产出」真实归因，保证豁免判据
            # 恒为真实终态归因；豁免/重试分类行为不变（该归因同样不命中
            # 监督击杀关键词与终态指纹）。
            ft_run_reason = getattr(result, "error", None)
            if not ft_run_reason and getattr(result, "success", False):
                ft_run_reason = "run 正常收工但零提交且无结果文件（exit 0）"
            self._handle_fast_track_failure(
                spec_name,
                result,
                "本轮实现中断：fast-track 结果文件未产出（run 异常结束），将自动重试",
                run_reason=ft_run_reason,
            )
            return
        # ── 诚实退出收敛（fast-track 车道，2026-09-16 改进② 补齐收敛路径）──
        # partial 收工且**缺口全部 ⊆ unattainable 申报**时视同成功收口，继续走
        # 零变更哨 / 交付物守卫 / relint / merge / verified 推进；未申报缺口或
        # 非 partial 的失败形态仍走既有重派通道（防 partial 洗白）。
        honest_exit_gap: list = []
        if getattr(result, "success", False) and ft_result.get("status") == "partial":
            honest_exit_gap = self._honest_exit_gap(self._pm, spec_name, ft_result)
        if not getattr(result, "success", False) or (
            ft_result.get("status") != "success" and not honest_exit_gap
        ):
            self._keep_fast_track_worktree(spec_name, result)
            if getattr(result, "success", False):
                status_val = ft_result.get("status")
                if status_val == "partial":
                    # fix-impl-tasks-completion-gate D6：fast-track partial 同
                    # implementer 语义——is_success 为假、不进 implemented；
                    # 失败归因 MUST 非空（unfinished 清单与缺口 id 构成，不得
                    # 沿用为 None 的 result.error）。partial 走 _handle_fast_track_
                    # failure 的失败/预算消耗通道（连续 partial 由预算上限收口）。
                    final_error = self._pm._partial_attribution(spec_name, ft_result, result)
                else:
                    # run 正常收工但结果文件顶层 status 非法：error 写明实际值与修法
                    # 处方——不用无信息量兜底文案（add-agent-prompt-files 事故：
                    # status 被写成 'verified'，兜底文案 'fast-track run failed' 让
                    # 重派 run 不知错在哪，可能原样再犯）。
                    # 顶层合同补注（fix-success-unattainable-alert-gap D3）：
                    # success + unattainable 是**合法**申报形态——车道成功收口时
                    # 触发 impl_unattainable_tasks 告警（见上方申报写入点，门禁将
                    # 拦截待人工裁决）；verified/bug-found 仍属 verification.verdict，
                    # 不是顶层合同取值。
                    final_error = (
                        f"结果文件 status={status_val!r} 非法——exit 0 成功收工形态下"
                        f"顶层 status 应为 'success'（status 白名单为 success/error/"
                        f"partial 三值：partial 须全量申报 unattainable 才收敛；"
                        f"'error' 属失败收工形态、与 success 退出互斥；"
                        f"verified/bug-found 属于 verification.verdict）。"
                        f"修复：重写 .fenix-run-result.json 顶层 status"
                    )
            else:
                final_error = ft_result.get("error") or result.error or "fast-track run failed"
            # 传入 flow 层已解析结果（非 None），豁免判定不再二次读盘
            # （code-review item 417ec4668570）。
            self._handle_fast_track_failure(
                spec_name, result, final_error, ft_result=ft_result
            )
            return

        if honest_exit_gap:
            # 人工退出放行留痕（与 full 车道同语义）：/fenix-approve 环节可见
            # 「哪些任务交给了人工」。告警写失败仅 debug，不阻断收敛。
            self._pm.logger.warning(
                "pm_engine",
                f"诚实退出收敛（fast-track）'{spec_name}'：partial 缺口全部 ⊆ "
                f"unattainable 申报 {honest_exit_gap} —— 降级完整模式补独立验证",
            )
            try:
                self._pm._note_unattainable_todos(spec_name, ft_result, honest_exit_gap)
            except Exception as e:  # noqa: BLE001 — 非阻塞
                self._pm.logger.debug(
                    "pm_engine",
                    f"unattainable 待办告警写入失败（不阻断收敛）: {e}",
                )

        # ── success + unattainable 申报告警（fix-success-unattainable-alert-gap D1）──
        # success 收工 + 合法 unattainable 申报（合法申报形态，见下方 D3 契约
        # 补注）此前静默：车道告警消费点以 partial 为前提，申报只能等
        # verified→done 门禁拦截时才被动暴露（fix-spawn-attribution-hardening
        # 事故）。此处申报非空即写同一 impl_unattainable_tasks 告警；
        # description 传拦截语境——该形态下门禁按 D4 fail-closed 拦截不放行，
        # 既有「门禁已放行」默认文案失实。上方 partial 收敛分支已告警，两分支
        # 以 honest_exit_gap 互斥不重复。
        if not honest_exit_gap:
            try:
                from core.run_task_track import (
                    declared_unattainable as _declared_unattainable,
                )
                declared = _declared_unattainable(ft_result)
                if declared:
                    self._pm._note_unattainable_todos(
                        spec_name, ft_result, declared,
                        description=(
                            f"实现者以 success 收工并诚实申报 {len(declared)} "
                            f"个任务无法由 agent 完成，verified→done 门禁将拦截"
                            f"待人工裁决——这些任务需人工完成/确认"
                        ),
                    )
            except Exception as e:  # noqa: BLE001 — 非阻塞
                self._pm.logger.debug(
                    "pm_engine",
                    f"unattainable 申报告警写入失败（不阻断收口）: {e}",
                )

        # ── 零变更成功哨 ──
        if self._pm._implementer_zero_change(spec_name, result):
            self._keep_fast_track_worktree(spec_name, result)
            # ── 验证确认型 no-op 放行（code-review item 9e148901155e，与 full
            # 车道 queue.py 零变更哨守卫同源，add-web-ui 事故原地修）── 分支零
            # 提交 + 交付物齐备 = 合法验证确认完成（分支零提交时 rev-list
            # main..branch == 0 ⟺ 已并入 main），走成功收口不重派；缺件仍按空转
            # 重派（_handle_fast_track_zero_change）。成功收口复用正常路径形态：
            # _reconcile_and_merge（merge 失败内部已处置，早退；merge 成功分支
            # 内含 implemented 推进 + _zero_change_attempts 清零）→ 快照/清理 →
            # _fast_track_advance_to_verified。
            if not self._pm._deliverable_gate_missing(spec_name, result):
                self._pm.logger.warning(
                    "pm_engine",
                    f"零变更哨·确认型 no-op（fast-track）'{spec_name}' — 交付物齐备"
                    f"且分支零提交（已并入 main），走成功收口（不重派）"
                    f"run={getattr(result, 'run_id', '') or ''}",
                )
                # 守卫放行出口复发计数清零（code-review item da89fb23a969，
                # 与 full 车道 queue.py 同款）：确认型 no-op 成功收口同属
                # 「SPEC 退出本形态（守卫放行）」出口（_writeback_recur_bump
                # docstring 不变量）。清零写自带非阻塞 try/except。
                self._writeback_recur_reset(spec_name)
                # ── 硬校验（code-review item bc6d97288a27）：确认型 no-op 收口
                # 与正常成功路径同防线——verification 段结构/场景覆盖/证据在
                # merge 前 fail-closed 校验后才推进 verified。_env_whitewash_gate
                # 只在场景数据存在时查 0-pass/env 洗白、无场景数据保守放行，不
                # 覆盖结构校验，不能作等价兜底。校验失败与正常成功路径同款处置：
                # _hard_check_fast_track 失败出口现经 _hard_check_fail_accounting
                # 记账（code-review item dcddb2783911）——未达封顶时其内部已写
                # error + 入队原地重派，达封顶时已 freeze_for_human（按其契约
                # MUST 终止重派）；本形态分支恒零提交，不得再落零变更哨双计
                # _retry_count/_zero_change_attempts 两套熔断、覆写冻结锚点。
                # relint 有意豁免（code-review item 471de47686b8，与上方硬校验
                # 补防线不同源）：本形态分支恒零提交 → 本 run 未改 tasks.md，
                # worktree 内版本即基线遗留，损伤非本 run 产物；此处接
                # _tasks_md_relint_from_worktree 复检命中只会把合法的验证确认
                # 完成打回一轮修正重派（徒增一轮），与「零提交 = 合法收口不重派」
                # 的分支语义相抵。行首格式契约由后续 verified→done 门禁读
                # impl-result 快照兜底，故不在此复检。
                if ft_result.get("status") == "partial" and honest_exit_gap:
                    # 零提交诚实退出（code-review item 061d42a50990）：partial
                    # + 缺口全申报的结果文件必然不含合法 verification 段（本
                    # 文件诚实退出收敛块 D2a 注释自证），下方硬校验对其确定性
                    # 失败，经 _hard_check_fail_accounting 以「结果文件非法」
                    # 归因原地重派直至冻结——「merge + 升级完整模式补独立验证」
                    # 的诚实退出通道对零提交形态不可达。改走诚实退出收敛（与
                    # 常规收敛块同语义），绕开对该形态的硬校验。
                    self._fast_track_honest_exit_converge(
                        spec_name, result, ft_result, honest_exit_gap
                    )
                    return
                verification = self._hard_check_fast_track(spec_name, ft_result)
                if verification is None:
                    # worktree-reuse：打回保留 worktree，重派在同一目录继承上一
                    # 轮成果（幂等，上方零变更哨入口已保留过一次）。
                    self._keep_fast_track_worktree(spec_name, result)
                    return  # _hard_check 已设 error + enqueue（或已冻结转人工）
                merged = self._reconcile_and_merge(spec_name, result)
                if not merged:
                    return  # merge 失败内部已处置（保留 worktree + 重派/熔断）
                # merge 后收尾与主成功路径共用同一段（code-review item
                # af70282d2f51）：快照/清共享文件/bug-found 分岔/verified 推进。
                self._fast_track_finalize_after_merge(
                    spec_name, result, ft_result, verification,
                    "fast-track 确认型 no-op",
                )
                return
            self._handle_fast_track_zero_change(spec_name, result)
            return

        # ── 交付物守卫 ──
        missing = self._pm._deliverable_gate_missing(spec_name, result)
        if missing:
            self._keep_fast_track_worktree(spec_name, result)
            # 接入同源裁决流水线（4.4）：陈日重定位 / 预分类软化 / LLM 终审 /
            # 防洗白复检与 full 车道一致，MUST NOT 直按缺件重派。裁决放行
            # （action=proceed）→ 继续后续 merge 推进；handled（已终态处置：
            # 重派/blocked）→ 直接 return。
            adjudication = self._handle_fast_track_deliverable_gate(
                spec_name, result, missing, impl_result=ft_result
            )
            if adjudication.get("action") != "proceed":
                return

        # 守卫放行出口复发计数清零（code-review item da89fb23a969，与 full
        # 车道 queue.py 同款）：缺件空清单（未进裁决链）与裁决放行都落到
        # 这里——正常 fast-track 派发守卫通过不进裁决链，旧
        # _writeback_recur_streak 跨 episode 滞留续计（解冻后首轮同路径
        # bump 即再熔断）。清零写自带非阻塞 try/except（裁决放行路径
        # _all_clear_proceed 已清过一次，此处幂等零写盘）。
        self._writeback_recur_reset(spec_name)

        # ── tasks.md 收口复检门禁（add-tasksmd-relint-gate）──────────────
        # 与 full 车道同语义的事后复检：fast-track 成功收口前以 worktree 内
        # tasks.md（最新版本，worktree 成功路径延迟清理仍在）为基准判定。
        # 违规 → 保留 worktree + 走失败重派（error 写违规明细与修正处方）。
        # 读取失败/无 path/异常 → fail-open 不拦（lint 既有 fail-open 语义）。
        try:
            relint = self._pm._tasks_md_relint_from_worktree(
                spec_name, getattr(result, "worktree_path", None)
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"tasks.md relint 执行异常（fail-open）'{spec_name}': {e}",
            )
            relint = []
        if relint:
            self._keep_fast_track_worktree(spec_name, result)
            self._redispatch_tasks_relint(
                spec_name,
                relint,
                agent_type="fast-track",
                run_id=getattr(result, "run_id", "") or "",
            )
            return

        # ── 诚实退出收敛：跳过 fast-track 硬校验，降级完整模式补独立验证（D2a）──
        # partial + 缺口全申报的结果文件**必然不含合法 verification 段**
        # （agent 明确申报「做不完」，不可能同时产出完整验证裁决）→ 下方
        # _hard_check_fast_track 的 parse_fast_track_verification fail-closed
        # 会把收敛打回重派，fast-track 车道诚实退出收敛实质是死路（2026-09-17
        # 调研实证，design D2a）。诚实退出意味着「实现做完了、部分任务没做」，
        # 其验证本就该走完整模式的三阶段独立验证（而非 fast-track 单 run 自证）。
        # 复用既有 _handle_fast_track_missing_result_merge 的「merge + mode 改写
        # + enqueue verifier」语义（design D2a 方案 (a)；裁决理由见 design.md）。
        if honest_exit_gap:
            self._fast_track_honest_exit_converge(
                spec_name, result, ft_result, honest_exit_gap
            )
            return

        # ── 硬校验（merge 前执行，失败则不合并、按失败重派） ──
        verification = self._hard_check_fast_track(spec_name, ft_result)
        if verification is None:
            # worktree-reuse：打回保留 worktree，重派在同一目录继承上一轮成果
            self._keep_fast_track_worktree(spec_name, result)
            return  # _hard_check 已设 error + enqueue

        # ── 校验全通过：merge → 状态推进 ──
        # merge 失败时 _reconcile_and_merge 内部已处置（保留 worktree + 重派/熔断），
        # 必须早退——否则会继续走 advance_to_verified 把 error 踩成 None（伪 verified）。
        merged = self._reconcile_and_merge(spec_name, result)
        if not merged:
            return
        # merge 后收尾（快照 + 清共享文件 + bug-found 分岔 + verified 推进）与
        # 零变更哨确认型 no-op 分支共用同一段（code-review item af70282d2f51，
        # 仿 _fast_track_finalize_after_testing 先例——禁止复制粘贴状态推进
        # 序列，清零点/收尾字段集漂移即事故）。
        self._fast_track_finalize_after_merge(
            spec_name, result, ft_result, verification, "fast-track"
        )

    def _fast_track_honest_exit_converge(
        self, spec_name: str, result, ft_result: dict, honest_exit_gap: list
    ) -> None:
        """诚实退出收敛：merge + 完整模式改写 + 入队 verifier 补独立验证（D2a）。

        原为成功收口段内联块；收敛为方法供两个形态共用（code-review item
        061d42a50990）：非零提交诚实退出走常规收敛点；零提交诚实退出会被零
        变更哨的确认型 no-op 分支先行拦截——partial + 缺口全申报的结果文件必然
        不含合法 verification 段（D2a），硬校验对其确定性失败并以「结果文件
        非法」归因重派死路，分支内改调本方法绕开硬校验。
        """
        merged = self._reconcile_and_merge(spec_name, result)
        if not merged:
            return  # merge 失败内部已处置（保留 worktree + 重派/熔断）
        self._rewrite_fast_track_to_full(spec_name)
        # merge 成功收尾写点转调共用段（code-review item f691cbbfc65d，与
        # _escalate_to_full_mode 的逐行同构收尾收敛；口径注释见共用助手）。
        if not self._fast_track_escalation_error_persist(
            spec_name,
            "诚实退出收敛（fast-track）：缺口全部 ⊆ unattainable，"
            "降级完整模式补独立验证",
            "诚实退出收敛（fast-track）",
            "诚实退出收敛异常恢复",
        ):
            return
        # impl-result per-spec 快照 + 共享结果文件清理（与其余成功收口同语义，
        # code-review item af70282d2f51 收敛共用段；本收敛尾部是 enqueue
        # verifier 且 merge 后有 mode 改写/原因落盘插入，与成功收口的
        # bug-found 分岔 + verified 推进差异大，故只收敛快照+清理两步）
        self._fast_track_snapshot_and_cleanup(
            spec_name, ft_result, "fast-track 诚实退出收敛"
        )
        # 入队守卫（code-review item 2958ab6db4da）：_enqueue 首行经
        # _get_spec_priority → state_machine.read_one 读 STATE（该读取无守卫），
        # 瞬时 IO 异常从入队调用本身抛出，沿 flow→worker 外层 except 转
        # _rollback_failed_dispatch 会把已合并成功的收工误回滚重派。失败记
        # WARNING 后交周期扫描兜底，MUST NOT 放大处置。
        try:
            self._enqueue(spec_name, "verifier")
        except Exception as enq_e:  # noqa: BLE001 —— 收尾入队失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"诚实退出收敛（fast-track）'{spec_name}'：verifier 入队失败"
                f"（merge 已成功，交 full_scan 周期兜底）: "
                f"{type(enq_e).__name__}: {enq_e}",
            )
        self._pm.logger.warning(
            "pm_engine",
            f"诚实退出收敛（fast-track）'{spec_name}'：缺口全部 ⊆ unattainable "
            f"申报 {honest_exit_gap} —— 降级完整模式，入队 verifier 补独立验证",
        )

    def _fast_track_escalation_error_persist(
        self, spec_name: str, error_payload: str, error_label: str, warn_prefix: str
    ) -> bool:
        """升级收尾共用段：升级原因落盘 + 落盘失败 best-effort 补 verifier 入队。

        ``_escalate_to_full_mode`` 与 ``_fast_track_honest_exit_converge`` 的
        收尾序列逐行同构（code-review item f691cbbfc65d），仿
        ``_fast_track_snapshot_and_cleanup`` 先例（af70282d2f51，禁止复制粘贴
        状态推进序列——两份手工副本在任一处调整守卫口径时另一处易漏改）收敛
        为共用段；error 落盘内容与 ERROR/WARNING 日志前缀由调用点参数化，
        文案逐字保持收敛前形态。

        原因落盘单独包 try/except（code-review item 8c196951547e，对齐 full
        车道 queue.py _finalize_merge_success e9377c18ee85 口径）：本
        update_spec 之后的 _enqueue(spec_name, "verifier") 在异常时不再执行
        ——spec 已 implemented 且 mode=full 但无 verifier 条目，异常沿
        flow→worker 外层 except 转 _rollback_failed_dispatch 仅留痕，恢复
        退化为周期扫描兜底。失败仅 ERROR 留痕 + best-effort 补 verifier 入队
        （嵌套 try 防二次外泄），MUST NOT 放大处置。

        Returns: True = 原因已落盘，调用点继续正常收尾（verifier 入队 + 收尾
        WARNING 留痕）；False = 落盘失败且已完成 best-effort 补入队，调用点
        直接 return。
        """
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {"error": error_payload},
            )
        except Exception as tail_e:
            self._pm.logger.error(
                "pm_engine",
                f"{error_label} '{spec_name}'：mode 改写后原因落盘异常"
                f"（merge 已成功，不回退处置，best-effort 补 verifier 入队后交周期"
                f"恢复）: {type(tail_e).__name__}: {tail_e}",
            )
            try:
                self._enqueue(spec_name, "verifier")
            except Exception as e2:
                self._pm.logger.warning(
                    "pm_engine",
                    f"{warn_prefix}：verifier 重入队失败 '{spec_name}'"
                    f"（等 full_scan 周期兜底）: {type(e2).__name__}: {e2}",
                )
            return False
        return True

    def _fast_track_snapshot_and_cleanup(
        self, spec_name: str, ft_result: dict, warn_prefix: str
    ) -> None:
        """merge 成功收口共用段：impl-result per-spec 快照落盘 + 共享结果文件清理。

        fast-track 车道与 full 车道同语义。merge 成功即快照，供 verified→done
        门禁 ``_task_completion_blocker`` 读取：fast-track 的 verified→done 虽与
        收口同周期同步执行，但 spec 可因门禁拦截（未勾任务）滞留 verified 跨
        周期——此窗口内共享文件 ``.fenix/.fenix-run-result.json`` 会被其它 spec
        成功覆盖，无快照则门禁 fail-closed 误报「run 证据缺失」（2026-09-10
        add-planready-artifact-gate 实证）。快照写失败仅 WARNING 不阻塞
        （fail-open，门禁 fail-closed 兜底）；重派后新成功原子覆盖旧快照（幂等）。
        清理（fix-fasttrack-resultfile-missing-redispatch D4）：本次采信消费 +
        快照落盘之后删除主树共享 ``.fenix/.fenix-run-result.json``（仅当 stamp
        严格匹配本 spec 即正是本文件被消费时删除），避免已消费残留跨 spec 存留
        对后续死亡判定/读侧的误拦与噪声；删除失败仅 WARNING 不阻塞（fail-open，
        残留由 stamp 严格校验兜底拒绝）。

        ``warn_prefix`` 参数化快照写失败的 WARNING 文案前缀（各收口点现状文案
        不同，收敛不改写文案——code-review item af70282d2f51）。
        """
        try:
            self._pm._write_impl_result_snapshot(spec_name, ft_result)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"{warn_prefix} impl-result 快照写入失败 '{spec_name}'（非阻塞）: {e}",
            )
        # 清理也单独包 try/except（code-review item 5a3353e789bf，与上方快照
        # 写点同款非阻塞口径）：helper 的 except 面此后已加固并入
        # UnicodeDecodeError（code-review item c6975f733d02，现为
        # (json.JSONDecodeError, OSError, UnicodeDecodeError)），故本处独立
        # 包裹保留为纵深防御（防 helper 未来 except 面收缩），而非当前唯一
        # 防线。本方法处于 merge 已成功、implemented 已推进后的收尾路径，
        # 异常沿 flow→worker 兜底转 _rollback_failed_dispatch 会把成功收工
        # 误回滚重派。失败仅 WARNING 非阻塞（fail-open，残留由 stamp 严格
        # 校验兜底拒绝）。
        try:
            self._pm._cleanup_shared_result_file(spec_name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"{warn_prefix} 共享结果文件清理失败 '{spec_name}'（非阻塞，"
                f"残留由 stamp 严格校验兜底）: {type(e).__name__}: {e}",
            )

    def _fast_track_finalize_after_merge(
        self,
        spec_name: str,
        result,
        ft_result: dict,
        verification: dict,
        warn_prefix: str,
    ) -> None:
        """merge 成功后的统一收尾：快照 + 清共享文件 + bug-found 分岔 + verified 推进。

        自主成功路径与零变更哨确认型 no-op 分支抽取的共用收口段（code-review
        item af70282d2f51，仿 ``_fast_track_finalize_after_testing`` 先例——
        **禁止**复制粘贴状态推进序列）。调用前提：``_reconcile_and_merge`` 已
        返回 True（失败时调用点必须早退——否则会继续走 verified 推进把 error
        踩成 None 伪 verified）、``_hard_check_fast_track`` 已产出 verification
        （bug-found 分岔依据）。
        """
        self._fast_track_snapshot_and_cleanup(spec_name, ft_result, warn_prefix)
        if verification.get("verdict") == "bug-found":
            # 与确认型 no-op 分支同语义（判 bug-found 不得直推 verified）：
            # 升级完整模式补独立验证/修复。
            self._escalate_to_full_mode(spec_name, result, verification)
            return
        # ── verified → implemented → testing → verified → _on_spec_verified ──
        self._fast_track_advance_to_verified(spec_name, result)

    def _harvest_fast_track_worktree(self, spec_name: str, result) -> None:
        """fast-track 异常兜底（verify-process-lifecycle D3）：回收 dev-server。

        runner 的终态收割因 fast-track 属 handed_off（有意交接 dispatch 层）
        而跳过；本方法在 hand-off 边界内抛异常时兜底：停止
        result.worktree_path 的 dev-server 注册条目并扫杀游离进程。
        幂等：条目已不存在/进程已死时安全空转。
        """
        wt = getattr(result, "worktree_path", None)
        if not wt:
            return
        try:
            self._pm.agent_runner._v2_stop_for_worktree(Path(wt))
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine", f"fast-track 兜底收割 V2 stop 失败 '{spec_name}': {e}"
            )
        try:
            self._pm.agent_runner.worktree_manager._kill_worktree_strays(Path(wt).name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine", f"fast-track 兜底收割 strays 失败 '{spec_name}': {e}"
            )

    def _keep_fast_track_worktree(self, spec_name: str, result) -> None:
        """fast-track 打回/失败：保留 worktree 供重派继承（worktree-reuse）。

        runner 对 fast-track 成功路径延迟清理（worktree_kept=False 时由本层处置）；
        终态失败路径 runner 已保留（worktree_kept=True，此处幂等跳过）。
        """
        wt = getattr(result, "worktree_path", None)
        if wt is None or getattr(result, "worktree_kept", False):
            return
        try:
            self._pm.agent_runner._v2_stop_for_worktree(wt)
            # agent_type 传参（code-review item 1c6d47a74461）：供 keep_for_reuse
            # 摘锁时按家族限定（fast-track 属非 verifier 家族，不误摘 :verifier）
            self._pm.agent_runner.worktree_manager.keep_for_reuse(
                spec_name, wt, agent_type="fast-track")
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track worktree 保留失败 '{spec_name}'（非阻塞）: {e}",
            )

    def _release_fast_track_worktree(self, spec_name: str, result) -> None:
        """fast-track 校验通过且 merge 完成：回收 runner 延迟保留的 worktree。"""
        wt = getattr(result, "worktree_path", None)
        if wt is None:
            return
        try:
            self._pm.agent_runner._v2_stop_for_worktree(wt)
            self._pm.agent_runner.worktree_manager.cleanup(wt, success=True)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track worktree 延迟清理失败 '{spec_name}'（非阻塞）: {e}",
            )

    def preserve_impl_site_before_freeze(
        self, spec_name: str, result=None
    ) -> dict:
        """冻结转人工前的实现现场保全（preserve-before-freeze，R1）。

        fast-track 四处重试耗尽/零变更哨冻结站点在 ``freeze_for_human`` 之前
        调用（fix-fasttrack-freeze-branch-preservation R1）：实现分支相对解析
        基线（``resolve_base_branch`` 单源）存在未合并提交时，触发 pre-rmtree
        snapshot（沿用 worktree_manager 既有快照语义，clean 目录无产出属正常）
        并在**单次原子写**内置 ``_frozen_hold: True`` + 回写 ``branch`` /
        ``implementer_run`` 锚点——使 unfreeze 续做通道（``_frozen_hold →
        _resolve_preserved_branch``）可达，且启动清扫的既有 ``_frozen_hold``
        守卫（GC 守卫 (ii) / ``_branch_protected_by_state`` (c) 款）与新守卫
        可判定。

        分支解析三层与 ``_resolve_preserved_branch`` 同源口径（STATE.branch →
        在册 worktree 事实查询 → 分支命名空间枚举），MUST NOT 另持平行副本；
        rev-list 非空闸门先于一切写入——零未合并提交时**退化为记录性留痕**
        （不置 hold、不产快照、行为与现状一致，R1 退化条款）。

        原子写形态（design 防线 1 二选一之「助手单次锁定写」）：不复用
        ``mark_frozen_hold``——其锁内复核要求 ``frozen`` 已置位（冻结终止
        场景，frozen 在前 hold 在后），本保全发生在冻结之前、复核必放弃；
        扩展其参数则须同放宽复核、违背其余调用点逐位不变。``update_spec``
        单条目写本身即 flock 内读最新条目合并更新（与 unfreeze_spec 锚点
        回写同一口径），hold 与锚点三键同一原子写不拆分。

        幂等：entry 已有 ``_frozen_hold`` 且 ``branch`` 非空（保全登记在册）
        时不重复快照、不重复写。

        Returns: 保全摘要 dict——``{"preserved": bool, "idempotent": bool,
        "branch": str, "ahead": int|None, "snapshot_sha": str,
        "snapshot_failed": bool, "snapshot_failed_reason": str,
        "hold_written": bool, "note": str}``（preserved=False 时 note 带
        退化/失败原因短句；幂等跳过时 idempotent=True 且不重复快照/写；
        快照执行失败时 snapshot_failed=True 且 snapshot_sha 恒空、reason 带
        异常摘要——evidence 据此区分「worktree 干净或缺失」与「快照失败
        （现场未留档）」，code-review item f127d5e8e105）。
        调用方（_freeze_preserve_note）负责 fail-open：本方法不吞异常，
        由其 try/except 兜底。
        """
        sm = self._pm.state_machine
        wm = getattr(self._pm.agent_runner, "worktree_manager", None)
        project_root = self._pm.project_root
        entry = sm.read_one(spec_name) or {}
        # 幂等：保全登记在册（hold + branch）→ 跳过重复快照与重复写。
        # ahead 不重算（登记即事实，摘要只供 evidence 展示）。
        if entry.get(FROZEN_HOLD_FIELD) and entry.get("branch"):
            return {
                "preserved": True,
                "idempotent": True,
                "branch": str(entry.get("branch")),
                "ahead": None,
                "snapshot_sha": "",
                "snapshot_failed": False,
                "snapshot_failed_reason": "",
                "hold_written": True,
                "note": "已有保全登记，幂等跳过",
            }
        # ── 三层分支解析（与 _resolve_preserved_branch 同源口径）──
        branch = str(entry.get("branch") or "")
        wt_path = getattr(result, "worktree_path", None)
        if wm is not None and not branch:
            resolved = wm.find_worktree_by_spec(spec_name)
            if resolved is not None:
                wt_path = wt_path or resolved[0]
                branch = str(resolved[1] or "")
        if wm is not None and not branch:
            candidates = wm.find_branches_by_spec(spec_name)
            if candidates:
                branch = str(candidates[0].get("branch") or "")
        if not branch:
            return {
                "preserved": False, "idempotent": False,
                "branch": "", "ahead": None,
                "snapshot_sha": "", "hold_written": False,
                "snapshot_failed": False, "snapshot_failed_reason": "",
                "note": "分支不可得（STATE.branch/在册 worktree/命名空间枚举三层均空）",
            }
        # ── rev-list 非空闸门（基线经共享解析器单源）──
        # 分支不可解析 / 零未合并提交 → 零提交退化：不置 hold、不产快照。
        try:
            # [fenix-ignore:49c95362032a] branch 恒嵌入 base..branch 单一 argv（base 经 resolve_base_branch rev-parse 校验恒非 "-" 前缀，该 argv 首字符不可能为 "-"，git 不按选项解析；被污染值实测得 ambiguous argument 非零退出、走既有「分支不可解析」退化分支），选项注入面不存在
            ahead_res = subprocess.run(
                ["git", "-C", str(project_root), "rev-list", "--count",
                 f"{resolve_base_branch(project_root)}..{branch}"],
                capture_output=True, text=True, timeout=15,
            )
            if ahead_res.returncode != 0:
                return {
                    "preserved": False, "idempotent": False,
                    "branch": branch, "ahead": None,
                    "snapshot_sha": "", "hold_written": False,
                    "snapshot_failed": False, "snapshot_failed_reason": "",
                    "note": f"分支不可解析（rev-list 非零退出: "
                            f"{(ahead_res.stderr or '').strip()[:80]}）",
                }
            ahead = int(ahead_res.stdout.strip() or "0")
            if ahead <= 0:
                return {
                    "preserved": False, "idempotent": False,
                    "branch": branch, "ahead": 0,
                    "snapshot_sha": "", "hold_written": False,
                    "snapshot_failed": False, "snapshot_failed_reason": "",
                    "note": "零未合并提交（零提交退化，不置 hold 不产快照）",
                }
        except (subprocess.TimeoutExpired, OSError, ValueError) as e:
            return {
                "preserved": False, "idempotent": False,
                "branch": branch, "ahead": None,
                "snapshot_sha": "", "hold_written": False,
                "snapshot_failed": False, "snapshot_failed_reason": "",
                "note": f"rev-list 超时/系统错误: {type(e).__name__}",
            }
        # ── pre-rmtree snapshot（沿用既有快照语义；clean/缺失目录无产出）──
        # 快照执行失败标记（code-review item f127d5e8e105）：失败与「干净/
        # 缺失」的 snapshot_sha 同为空串，但语义不同——干净无现场属正常无
        # 产出，快照失败是真实未提交现场未留档，evidence 文案 MUST 区分，
        # 防冻结告警向人工恢复决策陈述虚假事实（干净无现场）。
        snapshot_sha = ""
        snapshot_failed = False
        snapshot_failed_reason = ""
        if wm is not None and wt_path:
            try:
                snapshot_sha = (
                    wm._snapshot_dirty_worktree(Path(wt_path), branch) or ""
                )
            except Exception as e:  # noqa: BLE001 —— 快照失败不阻断保全主体
                snapshot_failed = True
                snapshot_failed_reason = f"{type(e).__name__}: {e}"[:80]
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 冻结前保全快照失败 '{spec_name}'（非阻塞，"
                    f"分支 ref 保全不受影响）: {type(e).__name__}: {e}",
                )
        # ── hold + 锚点单次原子写（R1：三键同一窗口，MUST NOT 拆两次写）──
        updates: dict = {"branch": branch, FROZEN_HOLD_FIELD: True}
        impl_run = getattr(result, "run_id", None) or entry.get("implementer_run")
        if impl_run:
            updates["implementer_run"] = impl_run
        hold_written = bool(sm.update_spec(spec_name, updates))
        if not hold_written:
            # 条目缺失/并发删除：保全未落盘，分支 ref 仍在（三层解析自 git），
            # WARNING 留痕交由调用方冻结链继续（fail-open 不阻断冻结）。
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 冻结前保全锚点回写未生效 '{spec_name}'"
                f"（条目缺失或被并发删除）——分支 '{branch}' ref 仍在",
            )
        if snapshot_failed:
            snap_desc = f"快照执行失败: {snapshot_failed_reason}（现场未留档）"
        elif snapshot_sha:
            snap_desc = f"有 {snapshot_sha[:12]}"
        else:
            snap_desc = "无（worktree 干净或缺失）"
        self._pm.logger.info(
            "pm_engine",
            f"fast-track 冻结前现场保全 '{spec_name}': branch={branch} "
            f"ahead={ahead} snapshot={snap_desc} "
            f"hold={'已置位' if hold_written else '写盘未生效'}",
        )
        return {
            "preserved": True, "idempotent": False,
            "branch": branch, "ahead": ahead,
            "snapshot_sha": snapshot_sha, "hold_written": hold_written,
            "snapshot_failed": snapshot_failed,
            "snapshot_failed_reason": snapshot_failed_reason,
            "note": "",
        }

    def _freeze_preserve_note(self, spec_name: str, result=None) -> str:
        """冻结站点保全入口：执行保全并产出 evidence 摘要文本（R1/R2）。

        fail-open（design 兼容与风险条款）：保全失败（IO 异常）MUST NOT 阻断
        冻结本身——异常降 ERROR 审计留痕后返回失败说明文本，冻结链继续。
        """
        try:
            s = self.preserve_impl_site_before_freeze(spec_name, result=result)
        except Exception as e:  # noqa: BLE001 —— 保全失败不阻断冻结
            self._pm.logger.error(
                "pm_engine",
                f"fast-track 冻结前现场保全失败 '{spec_name}'（不阻断冻结，"
                f"fail-open ERROR 审计）: {type(e).__name__}: {e}",
            )
            return (
                f"现场保全失败（不阻断冻结）: {type(e).__name__}: "
                f"{str(e)[:80]}"
            )
        if not s.get("preserved"):
            return f"现场保全未执行: {s.get('note', '')}"
        if s.get("idempotent"):
            return (
                f"现场保全（幂等）: branch={s.get('branch')}, "
                f"已有保全登记"
            )
        if s.get("snapshot_failed"):
            # 快照执行失败与「worktree 干净/缺失」区分（code-review item
            # f127d5e8e105）：真实未提交现场未留档 MUST NOT 陈述为干净无现场。
            snap = (
                f"snapshot=无（快照执行失败: "
                f"{s.get('snapshot_failed_reason', '')}，现场未留档）"
            )
        elif s.get("snapshot_sha"):
            snap = f"snapshot={s['snapshot_sha'][:12]}"
        else:
            snap = "snapshot=无（worktree 干净或缺失）"
        return (
            f"现场保全: branch={s.get('branch')}, ahead={s.get('ahead')}, "
            f"{snap}, "
            f"hold={'已置位' if s.get('hold_written') else '写盘未生效'}"
        )

    def _reconcile_and_merge(self, spec_name: str, result) -> bool:
        """预算对账 + merge（fast-track 与 implementer 成功路径同语义）。

        Returns: merge 是否成功（失败时调用方必须早退，不得继续状态推进）。"""
        # 预算对账独立守卫（code-review item cf72f9dde8ae）：对账属记账附加
        # 动作而非 merge 前置条件，budget._reconcile_impl_budget 入口的
        # STATE 裸读（_impl_run_budget_used/_budget_manual_reset_baseline，
        # 语义失败有 None 哨兵、瞬时 OSError 无包裹）若沿本方法外泄，会经
        # _run_fast_track_flow → worker 外层 except 转 _rollback_failed_dispatch
        # ——把已成功收工的 fast-track run 误回滚重派（同链路 STATE 读
        # 06ad54641237/729848cbc326/eb3982dae3fb 自述 MUST NOT 发生的放大面）。
        # 失败 WARNING 非阻塞，merge 照常继续（预算口径由下轮对账兜底）。
        try:
            self._pm._reconcile_impl_budget(spec_name)
        except Exception as e:  # noqa: BLE001 — 非阻塞（记账附加动作失败不中止 merge）
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 预算对账失败 '{spec_name}'"
                f"（非阻塞，merge 照常继续）: {type(e).__name__}: {e}",
            )
        wm = self._pm.agent_runner.worktree_manager
        branch = result.branch
        if branch:
            # add-impl-ocr-parallel-lane（任务 4.1）：ocr join 指纹 base 分量
            # MUST 在 merge 前捕获（merge 后 merge-base(main, branch) 恒为
            # branch head），随锚点同批持久化——与 queue 主路径同语义。
            _ocr_base = None
            _ocr_enabled = self._impl_ocr_enabled()
            if _ocr_enabled:
                _ocr_base = self._git_merge_base_main(branch)
            try:
                # fix-fasttrack-wip-defer-branch-anchor（任务 1.1）：锚点统一
                # 提前落盘——branch 非空即与 _ocr_base_commit 同批写 branch +
                # implementer_run（full 车道同构写点 queue.py:2399-2406），
                # 使 merge-back 被 WIP 重叠闸门 / spec_dir_inflight 顺延 /
                # 归档残留自愈阻断后，接手链（_recheck_wip_deferred_merges、
                # _schedule_merge_retry → _retry_merge_back_only 从 STATE 读
                # 锚点）能直接完成 merge-only 重试，消除
                # mergeback_branch_anchor_missing 死循环告警（该出口降级为
                # 最后兜底）。写入失败非阻塞（WARNING）；MUST NOT 在此新增
                # 清锚点——merge 失败不代表 stale 锚点（见下方失败三岔注释）。
                _anchor_updates = {
                    "branch": branch,
                    "implementer_run": result.run_id,
                }
                if _ocr_enabled:
                    _anchor_updates["_ocr_base_commit"] = _ocr_base
                self._pm.state_machine.update_spec(spec_name, _anchor_updates)
                self._pm.logger.info(
                    "pm_engine",
                    f"锚点已提前落盘（fast-track）'{spec_name}': "
                    f"branch={branch}, implementer_run={result.run_id}",
                )
            except Exception as e:  # noqa: BLE001 — 非阻塞（ocr base 缺失以 head 兜底）
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 锚点提前落盘失败 '{spec_name}'（非阻塞）: {e}",
                )
            merge_info = wm.merge_back_from_branch(branch)
            # code-review item 63fb789caafd：宽容解包对齐 repair_lane
            # cc4c2006632f 同款口径——生产形态 MergeConflictInfo 带 __iter__
            # 可解包，契约外形态（测试替身/不可迭代对象）裸解包抛 TypeError
            # 沿 worker 外层 except 转 _rollback_failed_dispatch 通用回滚，
            # 且令下方 rehearsed/wip_gate_blocked/spec_dir_inflight 结构化
            # 旁路（getattr 消费）被解包异常截断不可达。
            try:
                merge_ok, merge_error = merge_info
            except (TypeError, ValueError):
                merge_ok = bool(getattr(merge_info, "success", False))
                merge_error = getattr(merge_info, "error", "") or str(merge_info)
            if not merge_ok:
                # （fix-fasttrack-recovery-resume 4.1 出口矩阵：merge-back 失败
                # 分支出口——blocked 熔断 / repair 通道 / ready+重派三岔，见下）
                # 三岔对 branch/implementer_run/_recovery_resume 均**不触碰**：
                # - blocked/repair/retry 保留 spec in-flight 或在 ready 降级时经
                #   dispatch 入口重新消费标记与锚点（若有）；
                # - MUST NOT 在此新增清锚点（merge 失败不代表 stale 锚点）、
                #   也 MUST NOT 消费 _recovery_resume（标记在入口一次性消费）。
                # worktree-reuse：merge 失败同样保留 worktree，重派继承后重试 merge
                self._keep_fast_track_worktree(spec_name, result)
                # ── 预演语义冲突直通 repair（add-merge-tree-rehearsal D2）──
                # 与 implementer 路径同语义：主树零污染检出语义冲突 → 不经 fp
                # 记账与 ready 降级，spec 保持 in-flight 直通 repair（轮次兜底在
                # _direct_rehearsed_to_repair 内）。
                if getattr(merge_info, "rehearsed", False):
                    self._direct_rehearsed_to_repair(spec_name, merge_info, branch, merge_error)
                    return False
                # ── WIP 重叠闸门阻塞旁路（evo-merge-back-wip-overlap-gate D3）──
                # 与 implementer 路径同语义：阻塞是前置拦截而非 merge 失败，主树
                # 未被 stash/merge/pop 触碰——不经 _merge_fp/_merge_streak 记账、
                # 不做 ready 降级、不进 repair 通道，spec 保持 in-flight，仅直发
                # 告警等待人工处置主树 WIP（提交或 stash 重叠改动后重新放行）。
                if getattr(merge_info, "wip_gate_blocked", False):
                    self._report_mergeback_wip_overlap(spec_name, merge_info, branch, merge_error)
                    return False
                # ── spec 目录在飞编辑顺延（evo-merge-back-spec-dir-inflight-guard
                # D1/D1a；code-review item a84787292647，fast-track 对齐 full 车道
                # _defer_merge_back）── 与 full 车道同语义：写 _merge_retry_pending
                # 记账 + 排程 merge-only 重试（_retry_merge_back_only 按 branch
                # 锚点通用实现，天然覆盖 fast-track 车道），有界顺延自动重试合并；
                # 窗口/轮数超限由 _defer_merge_back 内部回落「告警 + 人工处置」
                # 通道（_report_mergeback_spec_dir_inflight_stuck）。MUST NOT
                # 在飞顺延零重试——原行为 spec 悬置 implementing 且无活跃 run，
                # 只能等 admin_monitor stuck 阈值唤起人工，两侧有界性不对称。
                # spec 保持 in-flight（implementing），保留 worktree/锚点。
                if getattr(merge_info, "spec_dir_inflight", False):
                    self._pm.logger.warning(
                        "pm_engine",
                        f"fast-track merge-back 顺延 '{spec_name}'（branch '{branch}'）: "
                        f"{merge_error} — spec 目录在飞编辑，不推进状态，保留 "
                        f"worktree/锚点，写顺延记账并排程 merge-only 重试",
                    )
                    self._defer_merge_back(spec_name, merge_info, branch, merge_error)
                    return False
                # 读侧守卫（code-review item 06ad54641237，走 _read_spec_entry_safe
                # 单一落点，对齐 queue.py 读侧 de82b1cb7b15 口径）：read_one 是
                # flock+read_all 真实文件 IO，裸调瞬时抛错沿 worker 外层 except 转
                # _rollback_failed_dispatch 会跳过下方 merge 失败分类（熔断/
                # repair/ready 三岔），MUST NOT 放大。
                spec_entry = self._read_spec_entry_safe(
                    spec_name, "fast-track merge 失败分类"
                )
                # （code-review item 9f857a108821）此处旧有 `max_r = ...
                # agents.max_retries` 赋值从未被本方法读取（下方 merge 失败分岔只用
                # breaker_threshold；max_r 仅在 _handle_fast_track_failure 使用），
                # 属死赋值，会误导读者以为 merge 重试受 max_retries 封顶，已删除。
                fp = self._pm._merge_fingerprint(merge_error)
                prev_fp = spec_entry.get("_merge_fp")
                # _merge_streak 走锁内原子递增（bump_counters 返回写后值参与
                # 阈值判定，对齐 queue.py _handle_merge_back_real_failure 同型
                # 收口，code-review item 893c06695fab）：原先「read_one 读 →
                # 算 +1 → 并进 update_spec 写回」读与写分处两次 STATE 锁临界
                # 区，merge-only 重试定时器、WIP 周期消费者与 worker 失败链
                # 并发进入同一 spec 时各持相同旧值写回、丢一次递增，同指纹
                # 熔断晚一轮触发、多烧一轮 fast-track run。指纹切换属重置
                # 语义（绝对写 1，无丢增量面），不 bump、由各失败出口落盘：
                # 熔断/ready 分支经下方 not streak_bumped 条件写回；repair
                # 分支在派发前补写（code-review item a99545c43f09，与
                # repair_lane._handle_remerge_failure 同型收口——
                # _dispatch_repair_lane 只写 repair 轮次元数据、不含本组
                # 字段，原「随后续 update_spec 落盘」在该出口不成立）。
                if prev_fp == fp:
                    # 记账失败不阻塞熔断分类（code-review item 8ab2fd151195，
                    # 对齐 queue.py _handle_merge_back_real_failure 对
                    # _merge_streak 的 941b22736836 同款守卫）：bump_counters
                    # 是真实文件 IO，裸调异常沿 worker 外层 except 逃逸会把
                    # 熔断/repair/ready 三段失败分类整体跳过、落入
                    # _rollback_failed_dispatch 通用重派——恰是这些闸门要
                    # 遏制的重派，MUST NOT 放大。递增未落盘时按读取侧旧值+1
                    # 内存参与阈值判定，streak_bumped 置 False——下方各分支经
                    # 既有 not streak_bumped 路径绝对写回，尽力补落盘。
                    try:
                        streak = self._pm.state_machine.bump_counters(
                            spec_name, {"_merge_streak": 1}
                        ).get("_merge_streak", 0)
                        streak_bumped = True
                    except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                        streak = self._bump_fallback_count(
                            spec_name, "_merge_streak", e,
                            entry=spec_entry, warn_label="fast-track merge 熔断 streak",
                        )
                        streak_bumped = False
                else:
                    streak = 1
                    streak_bumped = False
                # 配置侧 int() 归一（code-review item 74317ab4a77a，与 budget.py
                # _budget_exempt_alert_threshold 同款）：字符串配置裸用于比较抛
                # TypeError 中断 merge 失败处置，非法值回退缺省；None 判空而非
                # or 兜底（code-review item c54ffbef69c5）：合法配置 0（每次
                # merge 失败立即熔断）不被 or 吞成缺省 2。归一统一落
                # repair_lane._merge_breaker_threshold 单一读取器（code-review
                # item b45d9375b2d4，与 full/repair 车道同源）。
                breaker_threshold = _merge_breaker_threshold(self._pm)
                # final_error 有界截断（对齐 repair_lane._handle_remerge_failure
                # 同型收口，三车道 merge-back 失败处置家族 MUST 同步）：fp 为短
                # 指纹无膨胀面，merge_error 在契约外形态下可取 str(merge_info)
                # 整体 repr（上方解包回退分支），深层链式异常/长冲突清单原文无
                # 界，下方熔断与 ready 两处 STATE error 写点共用本值，统一在
                # 构造点截断，正常短文案输出不变。
                final_error = f"Merge-back failed (fp={fp}): {str(merge_error or '')[:600]}"
                if streak >= breaker_threshold:
                    # fix-observability-gaps 2.2：repair/fast-track merge 熔断 blocked
                    # （code-review item 9e02c14cb283）本车道 blocked 归因
                    # agent_type="fast-track"（与下方成功转移一致），避免审计/
                    # 告警误归 implementer 车道；agent_type 为自由字符串无枚举约束。
                    # transition 返回值校验（code-review item 89923bdcde3f，
                    # 对齐同文件 implemented 转移的 40292d21fd97 同型收口）：
                    # 并发冻结窗口内 transition 失败（并发写者已推进或
                    # freeze_for_human 冻结；冻结保护只剥离自动链路对 status
                    # 的改写，下方写入仍会落在冻结态上）时保留现场——否则
                    # error 被本失败文案覆盖（冻结 error 内嵌「原状态 X」供
                    # parse_orig_status 解冻还原的锚点被抹）、_retry_count
                    # 清零抹掉冻结现场计数。
                    if not self._pm.state_machine.transition(
                        spec_name, "blocked",
                        trigger_run_id=None, agent_type="fast-track", channel="auto",
                    ):
                        self._pm.logger.warning(
                            "pm_engine",
                            f"fast-track merge 熔断但 transition 到 blocked 失败"
                            f"（并发写者已推进/冻结），保留计数与 error 现场待"
                            f"收口重试/审计: {spec_name}",
                        )
                    else:
                        # _retry_count: 0 是重置语义（绝对写，无丢增量面）；streak
                        # 已由 bump_counters 原子递增落盘时不再并写（同上，防并发
                        # 写回互相覆盖丢增量）。
                        breaker_updates: dict = {
                            "error": final_error,
                            "_merge_fp": fp,
                            "_retry_count": 0,
                            # 熔断即本条失败链终结（D6）：_repair_round 一并归零
                            # （code-review item c2dba6faa8e2，字段表对齐 queue.py
                            # 孪生熔断分支的 234eef7240de / repair_lane
                            # _handle_remerge_failure 同族熔断分支的 06d96aa5edb5
                            # 修复）——fast-track spec 可经 _should_enter_repair
                            # 进入 repair 链并持久化 _repair_round>=1 与
                            # _repair_awaiting_remerge=True，unfreeze_spec 的解冻
                            # 清零集不含 _repair_round，不归零则解冻重派后的新失败
                            # 链首轮 _should_enter_repair 按陈旧轮次判超限，repair
                            # 预算被前链侵占。
                            "_repair_round": 0,
                            # 熔断封顶时一并清除「待 re-merge」标记（D3）：blocked
                            # 状态下无论 admin 如何处置（unfreeze/重置），该标记
                            # 不应残留导致后续启动恢复误走 re-merge 路径。
                            "_repair_awaiting_remerge": False,
                        }
                        if not streak_bumped:
                            breaker_updates["_merge_streak"] = streak
                        # 失败收尾写盘守卫（code-review item eb3982dae3fb，对齐
                        # 73b9b83a67c9「状态写盘不穿透处置链」与 queue.py
                        # 2e1cb19c63c2 同款口径）：update_spec 是 flock+read_all+
                        # write_all 真实文件 IO，裸调异常沿 worker 外层 except
                        # 逃逸会跳过下方熔断 ERROR 留痕、落入通用回滚重派。
                        # 失败仅 ERROR 留痕后继续（blocked 转移已发生时 error
                        # 现场缺失交 admin/周期通道接手），MUST NOT 放大处置。
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name, breaker_updates
                            )
                        except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                            self._pm.logger.error(
                                "pm_engine",
                                f"fast-track merge 熔断收尾写盘失败 '{spec_name}'"
                                f"（不回退处置，交由 admin/周期通道接手）: "
                                f"{type(e).__name__}: {e}",
                            )
                elif self._pm._should_enter_repair(
                    spec_name, merge_info, streak, breaker_threshold
                ):
                    # ── repair 通道（add-merge-back-repair-lane；fast-track 接入）──
                    # 语义冲突失败且熔断未触发：派 repair agent 在实现分支上把
                    # main 合入原地修复，而非 ready+重派废弃整轮成果
                    # （2026-09-04 task-track 事故：112 turns 因混合冲突整单废弃）。
                    # 与 implementer 路径同序：熔断优先，repair 次之，普通重试兜底。
                    # 指纹切换重置的持久化（code-review item a99545c43f09，与
                    # repair_lane._handle_remerge_failure 同型收口）：切换即绝对
                    # 写 _merge_fp=fp 与 streak=1（重置语义、无丢增量面）——
                    # _dispatch_repair_lane 只写 _repair_round 等 repair 轮次
                    # 元数据、不含本组字段，不在此落盘则下一轮同指纹失败仍判
                    # 切换、streak 恒为 1，fp 熔断在链内晚触发。
                    # 补写条件与 queue.py 孪生分支（_handle_merge_back_real_
                    # failure）一致收窄为「仅指纹切换轮」（code-review item
                    # f531a68e25df）：not streak_bumped 还有同指纹 bump 失败一型
                    # （此时内存 streak=读取侧旧值+1 已参与阈值判定），落本分支
                    # 写字面量 1 会把兜底值 clobber 成 1（丢累计轮次、fp 熔断被
                    # 推迟触发）并重写未变化的 _merge_fp；熔断/ready 两出口各有
                    # 既有写盘路径（not streak_bumped 时写回兜底值 streak），不
                    # 重复写。写失败仅 WARNING：下一轮仍走切换路径重置，轮次
                    # 上限兜底，有界性无损。
                    if prev_fp != fp:
                        try:
                            self._pm.state_machine.update_spec(
                                spec_name, {"_merge_fp": fp, "_merge_streak": 1},
                            )
                        except Exception as e:  # noqa: BLE001 —— 重置落盘失败不放大处置
                            self._pm.logger.warning(
                                "pm_engine",
                                f"fast-track merge 指纹切换重置落盘失败 '{spec_name}'"
                                f"（streak 记账延迟一轮，轮次上限兜底）: "
                                f"{type(e).__name__}: {e}",
                            )
                    self._pm._dispatch_repair_lane(
                        spec_name,
                        merge_info,
                        branch,
                        streak=streak,
                    )
                else:
                    # _retry_count 同型收口：锁内原子递增，不再并入 update_spec
                    # （对齐 queue.py 先例，防并发写回互相覆盖丢增量；本分支
                    # 无 max_retries 判定，不需消费写后值）。
                    # 记账失败不阻塞失败分类（code-review item 8ab2fd151195，
                    # 对齐 queue.py 941b22736836 同款守卫）：裸调异常沿 worker
                    # 外层 except 逃逸会跳过下方 ready 收尾与重派入队、落入
                    # 通用回滚。本分支无阈值判定，兜底返回值不消费——仅经
                    # _bump_fallback_count 统一 WARNING 留痕后继续收尾。
                    try:
                        self._pm.state_machine.bump_counters(
                            spec_name, {"_retry_count": 1}
                        )
                    except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                        self._bump_fallback_count(
                            spec_name, "_retry_count", e,
                            entry=spec_entry, warn_label="fast-track merge 重试",
                        )
                    ready_updates: dict = {
                        "status": "ready",
                        "error": final_error,
                        "_merge_fp": fp,
                    }
                    if not streak_bumped:
                        ready_updates["_merge_streak"] = streak
                    # 终态 error 写盘前冻结复查（code-review item 4b7509f4127d，
                    # 见 _error_write_frozen_recheck，对齐本文件其余六处终态写点
                    # 同款口径）：已冻结即放弃 ready 写与重派入队（return False
                    # = 调用方按「内部已处置」收口，交恢复/周期通道接手），保留
                    # 冻结 error「原状态 X」还原锚点待人工解冻。
                    if self._error_write_frozen_recheck(
                        spec_name, "fast-track merge 失败 ready 收尾"
                    ):
                        return False
                    # 失败收尾写盘守卫（code-review item eb3982dae3fb，对齐
                    # 73b9b83a67c9「状态写盘不穿透处置链」/ queue.py
                    # 2e1cb19c63c2 同款口径）：写盘失败仅 ERROR 留痕后继续
                    # _enqueue_front——派发入口按 status 前置复核，未落成的
                    # ready 态交周期扫描兜底，MUST NOT 让异常沿 worker 外层
                    # except 跳过重派入队落入通用回滚。
                    try:
                        self._pm.state_machine.update_spec(spec_name, ready_updates)
                    except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                        self._pm.logger.error(
                            "pm_engine",
                            f"fast-track merge 失败 ready 收尾写盘失败 '{spec_name}'"
                            f"（不回退处置，交由周期扫描兜底）: "
                            f"{type(e).__name__}: {e}",
                        )
                    # 入队守卫（code-review item 2958ab6db4da）：_enqueue_front
                    # 首行经 _get_spec_priority → state_machine.read_one 读 STATE
                    # （该读取无守卫），瞬时 IO 异常从入队调用本身抛出，沿 worker
                    # 外层 except 转 _rollback_failed_dispatch 会把本段 ready
                    # 收尾整体误回滚。独立窄捕记 WARNING（不动上方写盘守卫
                    # 「写盘失败仍继续入队、派发入口按 status 前置复核」的既有
                    # 语义），未入成交周期扫描兜底，MUST NOT 放大处置。
                    try:
                        self._enqueue_front(spec_name, "fast-track")
                    except Exception as enq_e:  # noqa: BLE001 —— 收尾入队失败不放大处置
                        self._pm.logger.warning(
                            "pm_engine",
                            f"fast-track merge 失败 ready 收尾入队失败 '{spec_name}'"
                            f"（交由周期扫描兜底）: {type(enq_e).__name__}: {enq_e}",
                        )
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track merge-back failed '{spec_name}': {final_error}",
                )
                return False
        else:
            # （code-review item 69fe26c88579）防御「success 蕴含 branch 非空」契约：
            # 本方法仅在三处 success 前置的调用点进入，branch 为空即契约被破坏
            # （runner 成功但 get_branch_name 未取到分支名，成功 run 的 branch
            # 可为 None）——绝不能静默落入下方成功分支（成果未经合并即被伪推进
            # implemented + branch=None + error=None，且现场被清理）。按既有
            # merge 失败路径处置：保留 worktree + 记 error + ready 重派；
            # 无真实 merge 失败可归因，不经 fingerprint/breaker/repair 记账。
            contract_err = (
                "fast-track merge skipped（success 但 branch 为空，违反"
                "「success 蕴含 branch 非空」契约）：实现成果未经合并，"
                "按 merge 失败重派"
            )
            self._keep_fast_track_worktree(spec_name, result)
            # 读侧守卫（code-review item 06ad54641237，走 _read_spec_entry_safe
            # 单一落点）：read_one 真实文件 IO 裸调瞬时抛错沿 worker 外层 except
            # 转 _rollback_failed_dispatch 会跳过下方重试记账与封顶冻结分类，
            # MUST NOT 放大。
            spec_entry = self._read_spec_entry_safe(spec_name, "fast-track 契约违反重试")
            # _retry_count 同型收口（code-review item 0a1571596925）：锁内原子
            # 递增取写后值参与 max_retries 判定，随后 update_spec 不再并写该
            # 字段（对齐本方法 merge 失败 ready 分支与 backoff.py
            # _handle_dispatch_lock_conflict 先例，防并发写回互相覆盖丢增量）
            # ——原两段式「读 → 算 +1 → 绝对写回」读与写分处两次 STATE 锁临界
            # 区，并发交错丢一次递增，封顶晚一轮触发、多烧一轮 fast-track run。
            # 记账失败不阻塞失败分类（code-review item 8ab2fd151195，对齐
            # queue.py 941b22736836 同款守卫）：递增未落盘时按读取侧旧值+1
            # 内存继续参与 max_retries 封顶判定（封顶晚一轮触发、不丢账），
            # 避免异常沿 worker 外层 except 跳过下方封顶冻结分类。
            try:
                retries = self._pm.state_machine.bump_counters(
                    spec_name, {"_retry_count": 1}
                ).get("_retry_count", 0)
            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                retries = self._bump_fallback_count(
                    spec_name, "_retry_count", e,
                    entry=spec_entry, warn_label="fast-track 契约违反重试",
                )
            # （code-review item a7395837fcbb）本出口重派同样受 agents.max_retries
            # 封顶：派发入口不读 _retry_count 设闸，持续性「success 但 branch 为空」
            # 若只递增重派会无限烧 fast-track run 预算——封顶判据与
            # _handle_fast_track_failure 同源，达阈冻结转人工、不再自动重派。
            # 归一收敛三车道单一读取器（code-review item 8b26fd7980ce，
            # 0=不自动重试合法语义、无下限，见 repair_lane._max_retries）。
            max_r = _max_retries(self._pm)
            if retries >= max_r:
                fp = self._pm._redispatch_cause_fingerprint(contract_err)
                orig_status = spec_entry.get("status") or "implementing"
                # 冻结即保全（R1）：冻结转人工前先保全实现现场（preserve-
                # before-freeze），摘要并入告警 evidence（R2）。fail-open，
                # 保全失败不阻断冻结。
                preserve_note = self._freeze_preserve_note(spec_name, result)
                # 冻结收尾守卫（code-review item 84f09a73fe9b，对齐 queue.py
                # 孪生位点 d708ce0288a8/ad24a537a716 同款口径）：freeze_for_human
                # 裸调 IO 瞬时异常沿 worker 外层 except 逃逸会跳过重试耗尽冻结、
                # 落入通用回滚重派。失败统一留痕后放弃本分支收尾（return False
                # = 调用方按「内部已处置」直接收口，交恢复/周期通道接手），
                # MUST NOT 放大。
                try:
                    self._pm.state_machine.freeze_for_human(
                        spec_name,
                        error=(
                            f"原状态 {orig_status} · fast-track 重试耗尽"
                            f"（{freeze_counter_note(retries, max_r)}，指纹 {fp}）：{contract_err}"
                        ),
                        signal_type="redispatch_loop_detected",
                        severity="major",
                        description=(
                            f"'{spec_name}' fast-track 契约违反（success 但 branch 为空）"
                            f"连续重试 {max_r} 轮已达上限（max_retries），自动重试终止"
                            f"——已冻结转人工处置"
                        ),
                        evidence=(
                            f"spec={spec_name}; retries={retries}; max_retries={max_r}; "
                            f"fp={fp}; final_error={contract_err}; {preserve_note}"
                        ),
                        recommended_action=(
                            "检查 runner 成功但分支名缺失的根因；处置后解冻"
                            "（unfreeze_spec 自动清零计数）可重新获得自动修复机会"
                        ),
                        alert_callback=self._pm._send_human_escalation_alert,
                    )
                except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                    self._log_freeze_for_human_failure(
                        spec_name, e, warn_label="fast-track 契约违反重试耗尽",
                    )
                    return False
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track all retries exhausted '{spec_name}' — 冻结转人工，"
                    f"不再重派（{retries}/{max_r}，fp={fp}）",
                )
                return False
            # 终态 error 写盘前冻结复查（code-review item 4b7509f4127d，见
            # _error_write_frozen_recheck）：已冻结即放弃 ready 写与重派入队
            # （return False = 调用方按「内部已处置」收口，交恢复/周期通道
            # 接手），保留冻结 error「原状态 X」还原锚点待人工解冻。
            if self._error_write_frozen_recheck(
                spec_name, "fast-track 契约违反 ready 收尾"
            ):
                return False
            # 失败收尾写盘守卫（code-review item eb3982dae3fb，对齐
            # 73b9b83a67c9「状态写盘不穿透处置链」/ queue.py 2e1cb19c63c2
            # 同款口径）：写盘失败仅 ERROR 留痕后继续 _enqueue_front——
            # 派发入口按 status 前置复核，未落成的 ready 态交周期扫描兜底，
            # MUST NOT 让异常沿 worker 外层 except 跳过重派入队落入通用回滚。
            try:
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "status": "ready",
                        "error": contract_err,
                        # _retry_count 已由上方 bump_counters 原子递增落盘，此处
                        # 不再并写（防并发写回互相覆盖丢增量）
                    },
                )
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track 契约违反 ready 收尾写盘失败 '{spec_name}'"
                    f"（不回退处置，交由周期扫描兜底）: "
                    f"{type(e).__name__}: {e}",
                )
            # 入队守卫（code-review item 2958ab6db4da）：_enqueue_front 首行经
            # _get_spec_priority → state_machine.read_one 读 STATE（该读取无
            # 守卫），瞬时 IO 异常从入队调用本身抛出，沿 worker 外层 except 转
            # _rollback_failed_dispatch 会把本段 ready 收尾整体误回滚。独立窄捕
            # 记 WARNING（不动上方写盘守卫「写盘失败仍继续入队」的既有语义），
            # 未入成交周期扫描兜底，MUST NOT 放大处置。
            try:
                self._enqueue_front(spec_name, "fast-track")
            except Exception as enq_e:  # noqa: BLE001 —— 收尾入队失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 契约违反 ready 收尾入队失败 '{spec_name}'"
                    f"（交由周期扫描兜底）: {type(enq_e).__name__}: {enq_e}",
                )
            self._pm.logger.error(
                "pm_engine",
                f"fast-track merge-back failed '{spec_name}': {contract_err}",
            )
            return False
        # merge 成功：回收 runner 延迟保留的 fast-track worktree（worktree-reuse）
        self._release_fast_track_worktree(spec_name, result)
        # fix-observability-gaps 2.2：fast-track merge 成功 → implemented
        # 合并收尾 ready 态兜底（evo-spec-concurrency-flight-guard D3）：
        # status=ready（评审收尾竞态回退残留）时先补记 ready→implementing，
        # 再推进 implemented（消除 ready→implemented 非法转移 ERROR）。
        # 兜底调用守卫（code-review item 729848cbc326，对齐 full 车道 queue.py
        # 5b05ff0b64a6 确认型 no-op 收口 / _finalize_merge_success 同款包裹）：
        # _merge_ready_fallback 内部裸做 read_one 与 transition（engine.py，
        # 只读参照勿改），瞬时 OSError 裸调穿出到 flow → worker 外层 except 会
        # 把已物理合入 main 的成功轮次转 _rollback_failed_dispatch 误回滚重派
        # （implementer 分支 implementing→ready、清 branch/implementer_run 锚点
        # 并重派，属纯浪费轮次，且新 run 大概率触发零变更哨再烧重试预算）。失败
        # 记 WARNING 后继续 transition 收口（status 确为 ready 且兜底未生效时
        # ready→implemented 被拒，走下方既有「保留计数与 error 现场」早退），
        # MUST NOT 回落通用回滚。
        try:
            self._pm._merge_ready_fallback(
                spec_name, result.run_id, "fast-track", result.branch
            )
        except Exception as e:  # noqa: BLE001 —— 兜底 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track merge 成功收尾 ready 态兜底失败 '{spec_name}'"
                f"（继续 transition 收口，交收口重试/审计）: "
                f"{type(e).__name__}: {e}",
            )
        # transition 返回值校验（code-review item 40292d21fd97，对齐 spec_review
        # 同仓 TOCTOU 处置）：上方读态/fallback 与 implemented 转移之间存在窗口，
        # 并发写者可能已把 spec 推进/冻结（非法转移返回 False）。失败时保留计数
        # 与 error 原样、不继续清字段——否则清零与清 error 照常落盘、后续转移
        # 同样失败，spec 停在并发方写入的状态但错误现场已被抹掉。返回值不因
        # 转移失败翻转（本方法既有契约，见
        # test_fast_track_verify_branch_no_fallback），后续 verified 推进由
        # 状态机拒绝自然拦截，错误现场留给收口重试/审计。
        # transition IO 守卫（code-review item 729848cbc326，对齐 full 车道
        # queue.py cb39ae314f8d 确认型 no-op 收口 / _finalize_merge_success
        # 兄弟站点同款包裹）：transition 是 flock+read+write 的真实 STATE 文件
        # IO，瞬时 OSError 裸调穿出 flow → worker 外层 except 会把已物理合入
        # main 的成功轮次转 _rollback_failed_dispatch 误回滚重派（此刻 status
        # 仍 implementing，ready 降级清字段后重派实现）。失败走与下方返回 False
        # 路径同款「保留计数与 error 现场」早退（返回值契约不变），MUST NOT
        # 放大落入通用回滚。
        try:
            implemented_transitioned = self._pm.state_machine.transition(
                spec_name, "implemented",
                trigger_run_id=result.run_id, agent_type="fast-track", channel="auto",
            )
        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track merge 成功但 transition 到 implemented IO 失败"
                f" '{spec_name}'，保留计数与 error 现场待收口重试/审计: "
                f"{type(e).__name__}: {e}",
            )
            return True
        if not implemented_transitioned:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track merge 成功但 transition 到 implemented 失败，"
                f"保留计数与 error 待收口重试/审计: {spec_name}",
            )
            return True
        # 成功清账段单独包 try/except（code-review item eb3982dae3fb，对齐
        # full 车道 queue.py _finalize_merge_success e9377c18ee85 同款口径，
        # 与本文件 _fast_track_honest_exit_converge / _escalate_to_full_mode
        # 既有两处一致）：本 update_spec（error 清空、计数清账、顺延/等待态
        # 解除）在 transition 到 implemented 之后执行，裸调遇 STATE 瞬态 IO
        # 异常会沿 _run_fast_track_flow → worker 外层 except 转
        # _rollback_failed_dispatch，把已合并、已推进 implemented 的成功收工
        # 误判为失败回滚重派。失败仅 ERROR 留痕 + 继续执行下方已逐个非阻塞
        # 包裹的收尾（_sync_task_progress/consume_legacy/ocr 车道），清账残留
        # 交周期恢复/收口重试兜底，MUST NOT 放大处置。
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "implementer_run": result.run_id,
                    "branch": result.branch,
                    "error": None,
                    "_retry_count": 0,
                    "_merge_fp": None,
                    "_merge_streak": 0,
                    # 与 full 车道零变更成功收口同款清零（queue.py 确认型 no-op
                    # 分支）：非连续的零变更不应累计进「连续 3 次」哨。
                    "_zero_change_attempts": 0,
                    # 顺延/等待记账清账（code-review item 86290ef5c6af，对齐
                    # queue.py _finalize_merge_success 的成功清账字段集）：本车道
                    # merge 失败路径会写这组记账——spec_dir_inflight 顺延分支
                    # （_defer_merge_back 写 _merge_retry_pending/_merge_retry_count/
                    # _merge_retry_first_at）、wip_gate_blocked 分支（rollback.py
                    # _report_mergeback_wip_overlap 写 _wip_gate_deferred）、repair
                    # 通道（_repair_awaiting_remerge）。成功收口不清则残留的
                    # _merge_retry_pending 会在 spec 下一轮 implementing 期间被
                    # _recheck_inflight_deferred_merges 按超限判式接手（branch 锚点
                    # 已被派发清空 → mergeback_branch_anchor_missing 误告警；锚点
                    # 在飞 → 对当前在飞轮分支提前发起 merge-only 重试）。merge 成功
                    # 即解除顺延/等待态，防陈旧计数污染下一轮。
                    "_merge_retry_pending": False,
                    "_merge_retry_count": 0,
                    "_merge_retry_first_at": None,
                    "_wip_gate_deferred": False,
                    "_repair_awaiting_remerge": False,
                    **self._pm._clear_dispatch_conflict(),
                },
            )
        except Exception as tail_e:
            self._pm.logger.error(
                "pm_engine",
                f"fast-track merge 成功清账写盘异常 '{spec_name}'（合并已成功，"
                f"不回退处置，清账残留交周期恢复/收口重试兜底）: "
                f"{type(tail_e).__name__}: {tail_e}",
            )
        # 任务进度回写（与 implementer 成功路径一致，非阻塞）
        try:
            self._pm._sync_task_progress(spec_name)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 任务进度回写失败 '{spec_name}'（非阻塞）: {e}",
            )
        try:
            wm.consume_legacy(spec_name)
        except Exception as e:
            # 失败不再静默吞掉（code-review item 2aef9b8f5cd0）：与
            # queue.py 的等价调用同款非阻塞 WARNING，使持续的 legacy 清理失败
            # 在本车道可观测（fail-open 但可见）。
            self._pm.logger.warning(
                "pm_engine",
                f"consume_legacy 清理失败 '{spec_name}'（非阻塞）: "
                f"{type(e).__name__}: {e}",
            )
        # add-impl-ocr-parallel-lane（任务 4.1）：fast-track merge-back 成功时点
        # 同点启动 ocr 车道（与 implementer 主路径 merge 成功启动点同语义）；
        # join 于 _fast_track_advance_to_verified 的 testing 出口。异常不阻塞
        # merge 收尾（join 门禁幂等补启兜底）。
        try:
            fp = self._ocr_current_fingerprint(spec_name)
            if fp is not None:
                self._start_impl_ocr_lane(spec_name, fp)
        except Exception as e:  # noqa: BLE001
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track ocr 车道启动失败 '{spec_name}'（非阻塞）: "
                f"{type(e).__name__}: {e}",
            )
        return True

    # ── repair 通道（add-merge-back-repair-lane D1/D2/D4/D5/D6）──────────────
    # merge-back 语义冲突失败后的原地修复通道。分层边界（design D1）：git 层
    # （worktree_manager）只做冲突分类与载体解析，**是否进入 repair、派发与轮次
    # 计数**在本层决策。修复方向反转（D2）：repair agent 在实现分支一侧把 main
    # 合入分支并解决冲突，主树在派发前已 abort 保持干净。

    def _hard_check_fail_accounting(self, spec_name: str, err: str) -> bool:
        """硬校验失败出口共用重试记账：递增 _retry_count + max_retries 封顶冻结。

        （code-review item dcddb2783911）_hard_check_fast_track 的三个失败出口
        （完成度判据拦截 / verification 解析失败 / validate 不通过）原先只写
        error + _enqueue_front 原地重派，不递增 _retry_count、不进 max_retries
        封顶冻结与重试治理——结果文件持续非法时每轮烧掉一个完整 fast-track run
        （含 impl_run_budget 计量），仅由预算闸门兜底置 blocked，弱于同文件
        其它失败出口「重试 max_retries 次即 freeze_for_human + 升级告警」的
        收敛口径。

        Returns:
            True：未达封顶，调用方按既有原地重派语义继续（写 error + 入队；
            不翻转 status、不改写 error 文案，对齐 4.1 出口矩阵「fail-closed
            不推进」契约，spec 保持 in-flight）。
            False：已达封顶并已 freeze_for_human，调用方 MUST 终止重派
            （不再写 error / 入队；冻结 error 内嵌「原状态 X」供
            parse_orig_status 解冻还原的锚点，不得被覆写）。
        """
        # _retry_count 锁内原子递增、消费写后值判阈值（对齐 _handle_fast_track_
        # failure 同型收口，防并发写回互相覆盖丢增量）；bump 自带 int 归一。
        # 记账失败不阻塞失败分类（code-review item 8ab2fd151195，对齐 queue.py
        # 941b22736836 同款守卫）：裸调异常沿 worker 外层 except 逃逸会跳过
        # 下方 max_retries 封顶冻结分类、落入 _rollback_failed_dispatch 通用
        # 重派。本方法手头无 read 快照，兜底走 _bump_fallback_count 的重新
        # read_one 形态（读侧也失败按 0 继续分类，封顶晚一轮触发、不丢账）。
        try:
            retries = self._pm.state_machine.bump_counters(
                spec_name, {"_retry_count": 1}
            ).get("_retry_count", 0)
        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
            retries = self._bump_fallback_count(
                spec_name, "_retry_count", e,
                warn_label="fast-track 硬校验重试",
            )
        # 归一统一 repair_lane._max_retries 单一读取器（0=不自动重试为合法
        # 语义，与 _handle_fast_track_failure 同口径）。
        max_r = _max_retries(self._pm)
        if retries < max_r:
            return True
        fp = self._pm._redispatch_cause_fingerprint(err)
        # 读侧守卫（code-review item 06ad54641237，走 _read_spec_entry_safe
        # 单一落点）：read_one 真实文件 IO 裸调瞬时抛错沿 worker 外层 except
        # 转 _rollback_failed_dispatch 会跳过下方封顶冻结分类，MUST NOT 放大。
        orig_status = (
            self._read_spec_entry_safe(
                spec_name, "fast-track 硬校验封顶冻结"
            ).get("status")
            or "implementing"
        )
        # 冻结即保全（R1）：本方法无 result 入参，保全走三层解析自证
        # （STATE.branch / 在册 worktree / 命名空间枚举）。fail-open。
        preserve_note = self._freeze_preserve_note(spec_name)
        # 冻结收尾守卫（code-review item 84f09a73fe9b，对齐 queue.py 孪生位点
        # d708ce0288a8/ad24a537a716 同款口径）：freeze_for_human 裸调 IO 瞬时
        # 异常沿 worker 外层 except 逃逸会跳过封顶冻结分类、落入通用回滚重派
        # （记账已持久化而冻结升级被跳过）。失败统一留痕后放弃本分支收尾
        # （return False = 调用方 MUST 终止重派），交恢复/周期通道接手，
        # MUST NOT 放大。
        try:
            self._pm.state_machine.freeze_for_human(
                spec_name,
                error=(
                    f"原状态 {orig_status} · fast-track 硬校验失败重试耗尽"
                    f"（{freeze_counter_note(retries, max_r)}，指纹 {fp}）：{err}"
                ),
                signal_type="redispatch_loop_detected",
                severity="major",
                description=(
                    f"'{spec_name}' fast-track 结果文件持续未通过硬校验，连续重试 "
                    f"{max_r} 轮已达上限（max_retries），自动重试终止——已冻结转人工处置"
                ),
                evidence=(
                    f"spec={spec_name}; retries={retries}; max_retries={max_r}; "
                    f"fp={fp}; final_error={err}; {preserve_note}"
                ),
                recommended_action=(
                    "检查结果文件持续非法的根因（runner 产出契约/场景集漂移）；处置后"
                    "解冻（unfreeze_spec 自动清零计数）可重新获得自动修复机会"
                ),
                alert_callback=self._pm._send_human_escalation_alert,
            )
        except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
            self._log_freeze_for_human_failure(
                spec_name, e, warn_label="fast-track 硬校验重试耗尽",
            )
            return False
        self._pm.logger.error(
            "pm_engine",
            f"fast-track hard-check retries exhausted '{spec_name}' — 冻结转人工，"
            f"不再重派（{retries}/{max_r}，fp={fp}）",
        )
        return False

    def _hard_check_fast_track(self, spec_name: str, ft_result: dict):
        """对 fast-track 结果做框架侧硬校验；失败记原因并按失败重派。

        fix-impl-tasks-completion-gate D9/5.1：在既有校验（verification 段结构 +
        场景 ID 覆盖 + verdict 证据）之上叠加与 implementer **同源**的完成度判据
        ——复用 runner 产物硬门的同一实现点（`_check_impl_result_artifact`，同一
        解析函数与同一归因构造），不另起一套判定。fast-track 结果文件顶层 status
        契约本就是 "success"（verdict 承载在 verification 段），与硬门白名单
        {"success","error","partial"} 兼容（5.2）；status != success 的形态已在
        同文件 ``_run_fast_track_flow`` 的 status 非法拦截分支（run 成功但
        status 非 success 且无诚实退出缺口时写明非法值并转失败重派）拦截，
        到本方法时必为 success。

        叠加判据以 worktree 内 tasks.md 为对象（runner 硬门同款）。worktree 不可得
        或结果文件已随收口清理 → fail-open（记录 debug 日志不误拦——runner 产物硬门
        已在本轮 run 结束时于源头校验过同一判据，此处是 merge 前双保险兜底）。

        Returns:
            规整后的验证段 dict（含 verdict/bugs/scenarios），校验失败返回 None。
        """
        from core.fast_track_result import parse_fast_track_verification
        from core.verdict_check import validate_fast_track_result
        # 结果文件路径单源契约点（code-review item 95194e730249）：exists 预检
        # 与产物硬门（result_gate）同经 impl_result_path 取路径，勿手写
        # .fenix-run-result.json 拼接，防两处路径契约漂移后预检与硬门错位。
        from core.agent_runner.prompt_builder import impl_result_path

        # ── 完成度叠加判据（fix-impl-tasks-completion-gate 5.1）──
        # （fix-fasttrack-recovery-resume 4.1 出口矩阵：完成度判据拦截分支）
        # 本出口除重试记账（_hard_check_fail_accounting）外仅写 error +
        # _enqueue_front 重派，对 branch/implementer_run/
        # _recovery_resume 均**不触碰**——重派走 dispatch 入口，由其按续做
        # 标记决定是否清锚点；不新增清锚点、不消费恢复标记。
        try:
            wt_path = self._pm._find_implementer_worktree(spec_name)
            if wt_path is not None and impl_result_path(wt_path).exists():
                gate_err = self._pm.agent_runner._check_impl_result_artifact(
                    spec_name, None, wt_path
                )
                # 仅返回字符串归因才是判据失败（兼容单测 mock 环境：MagicMock
                # 非 None 非 str，按通过处理——产品环境恒返回 str|None）。
                if isinstance(gate_err, str):
                    err = f"fast-track 完成度判据未通过：{gate_err}"
                    # 重试记账 + max_retries 封顶冻结（code-review item
                    # dcddb2783911，与同文件其它失败出口的收敛口径对齐）；
                    # 返回 False = 已冻结转人工，终止原地重派。
                    if not self._hard_check_fail_accounting(spec_name, err):
                        return None
                    # 拦截出口收尾写盘单独包裹（code-review item
                    # bf8745920ef6）：本出口位于外层 fail-open try 内，裸调 IO
                    # 异常会被外层 except 误判为「判据执行异常（fail-open 防误
                    # 拦）」后继续放行后续校验——记账已消费而拦截重派未发生，
                    # 语义错位。失败记审计后终止本出口（放弃重派收尾，记账现场
                    # 交周期通道接手），不落入外层 fail-open 放行。
                    # 终态 error 写盘前冻结复查（code-review item
                    # b3f6195ba26a，见 _error_write_frozen_recheck，对齐本文件
                    # 其余终态写点同款口径）：已冻结即放弃 error 补写与原地
                    # 重派入队，冻结现场（error「原状态 X」还原锚点）保留待
                    # 人工解冻。
                    if self._error_write_frozen_recheck(
                        spec_name, "fast-track 完成度判据拦截"
                    ):
                        return None
                    try:
                        self._pm.state_machine.update_spec(spec_name, {"error": err})
                        self._enqueue_front(spec_name, "fast-track")
                    except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                        self._log_state_write_failure(
                            spec_name, e, warn_label="fast-track 完成度判据拦截",
                        )
                        return None
                    self._pm.logger.error(
                        "pm_engine",
                        f"fast-track 完成度判据拦截 '{spec_name}': {err}",
                    )
                    return None
            elif wt_path is None:
                self._pm.logger.debug(
                    "pm_engine",
                    f"fast-track 完成度判据跳过（worktree 不可得，runner 硬门已"
                    f"源头校验）'{spec_name}'",
                )
            else:
                # wt_path 在但结果文件已随收口清理：同为 fail-open 降级，降级
                # MUST 留痕（code-review item 13e3cefdcfc8）——与上方 worktree
                # 不可得分支同款 debug 级，双保险兜底被跳过时有迹可查。
                self._pm.logger.debug(
                    "pm_engine",
                    f"fast-track 完成度判据跳过（结果文件已随收口清理，"
                    f"runner 硬门已源头校验）'{spec_name}'",
                )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 完成度判据执行异常（fail-open 防误拦）'{spec_name}': {e}",
            )

        verification = parse_fast_track_verification(ft_result or {})
        # （fix-fasttrack-recovery-resume 4.1 出口矩阵：verification 解析失败
        # 拦截分支）本出口与下方校验失败分支同——除重试记账
        # （_hard_check_fail_accounting）外仅写 error + _enqueue_front
        # 重派，对 branch/implementer_run/_recovery_resume 均**不触碰**，不新增
        # 清锚点、不消费恢复标记。
        if verification is None:
            err = "fast-track 结果文件非法（verification 段缺失或结构不完整）"
            # 重试记账 + max_retries 封顶冻结（code-review item dcddb2783911）
            if not self._hard_check_fail_accounting(spec_name, err):
                return None
            # 失败收尾写盘守卫（code-review item bf8745920ef6，对齐本文件
            # 熔断/ready 失败出口 eb3982dae3fb 与 queue.py 同款 be172509602e
            # 口径）：重试记账已在上一步持久化（含可能已冻结转人工），裸调
            # update_spec 异常沿 worker 外层 except 逃逸落入通用回滚——本出口
            # 的 error 补写与原地重派被整体跳过。写盘与入队包进同一 try，失败
            # 记审计后放弃重派收尾，交周期通道接手，MUST NOT 穿透回滚。
            # 终态 error 写盘前冻结复查（code-review item b3f6195ba26a，见
            # _error_write_frozen_recheck，对齐本文件其余终态写点同款口径）：
            # 已冻结即放弃 error 补写与原地重派入队，冻结现场（error「原状态
            # X」还原锚点）保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "fast-track 硬校验失败"):
                return None
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": err})
                self._enqueue_front(spec_name, "fast-track")
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._log_state_write_failure(
                    spec_name, e, warn_label="fast-track 硬校验失败",
                )
                return None
            self._pm.logger.error(
                "pm_engine",
                f"fast-track 硬校验失败 '{spec_name}': {err}",
            )
            return None

        # 加载设计场景 ID（Phase 2 写入的 test_scenarios.json）。spec_name 净化
        # 后再拼路径（code-review item e23321fe7915，与 queue._read_ocr_artifact
        # 的 b789473c7eab 同目录族口径统一）：spec_name 源头含 LLM/场景产出、
        # 信任边界弱，裸内插含 ../ 或绝对路径形态的 spec_name 可读到
        # verify-progress 目录之外的同名文件；safe_component 最少返回 "_"
        # （永不返回空），无「净化失败」分支需要跳过。写侧（fastlane._verify_dir /
        # verify_progress_dir 同目录族）已同口径净化，读写两侧路径恒一致。
        from core.verify_engine.path_safety import safe_component

        scenarios_path = (
            self._pm.project_root
            / ".fenix"
            / "verify-progress"
            / safe_component(spec_name)
            / "test_scenarios.json"
        )
        designed_ids: list = []
        if scenarios_path.exists():
            degrade_reason = ""
            try:
                sc_data = json.loads(scenarios_path.read_text(encoding="utf-8"))
                if isinstance(sc_data, list):
                    designed_ids = [
                        s.get("id") for s in sc_data if isinstance(s, dict) and s.get("id")
                    ]
                    if not designed_ids:
                        degrade_reason = f"数组内 {len(sc_data)} 条条目均无可取 id"
                else:
                    # 写侧（planner-plan/fast-track 车道按注入 schema）仅产出
                    # 顶层数组形态，dict 包裹等漂移形态不做隐式解包，拒绝采信。
                    degrade_reason = f"顶层载荷为 {type(sc_data).__name__} 非数组"
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
                # 覆盖门降级 MUST 留痕（code-review item 75770d2d2cc6）：静默
                # 吞掉会使 designed_ids 保持空 → validate 按 None 跳过全量执行
                # 比对，fail-closed 硬校验无声退化为仅结构校验。
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 读取 test_scenarios.json 失败 '{spec_name}'"
                    f"（按无设计集降级，仅做结构与证据校验）: {type(e).__name__}: {e}",
                )
            if degrade_reason:
                # 覆盖门降级 MUST 留痕（code-review item 58efa16245ef，同上方
                # 75770d2d2cc6 口径）：合法 JSON 但解析不出设计集（顶层非数组/
                # 条目均无可取 id）同样使 designed_ids 保持空 → validate 按
                # None 跳过全量执行比对，静默遗漏场景会逃过拦截。
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 读取 test_scenarios.json 失败 '{spec_name}'"
                    f"（按无设计集降级，仅做结构与证据校验）: {degrade_reason}",
                )
        else:
            # 覆盖门降级 MUST 留痕（code-review item 79ad19a63096，同上方
            # 75770d2d2cc6 / 58efa16245ef 三态口径拉齐）：文件整体缺失时
            # designed_ids 同样保持空 → validate 按 None 跳过全量执行比对，
            # 硬校验同样无声退化为仅结构校验；路径漂移/计划产物未落盘时恰以
            # 缺失形态出现，留痕文案区分「文件不存在」以便排障时与「无设计集」
            # 相区分。
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track test_scenarios.json 文件不存在 '{spec_name}'"
                f"（按无设计集降级，仅做结构与证据校验）: {scenarios_path}",
            )

        check = validate_fast_track_result(ft_result, designed_ids or None)
        # （fix-fasttrack-recovery-resume 4.1 出口矩阵：硬校验失败重派分支）
        # 本出口除重试记账（_hard_check_fail_accounting）外仅写 error +
        # _enqueue_front 重派（validate 不通过 / bug-found
        # 升级完整模式由更下的 _escalate_to_full_mode 处理），对
        # branch/implementer_run/_recovery_resume 均**不触碰**，不新增清锚点、
        # 不消费恢复标记。
        if not check["ok"]:
            violations_str = "；".join(check["violations"])
            err = f"fast-track 硬校验失败（fail-closed）：{violations_str}"
            # 重试记账 + max_retries 封顶冻结（code-review item dcddb2783911）
            if not self._hard_check_fail_accounting(spec_name, err):
                return None
            # 失败收尾写盘守卫（code-review item bf8745920ef6，同上方
            # verification 非法出口口径）：写盘与入队包进同一 try，失败记审计
            # 后放弃重派收尾，MUST NOT 让异常穿透回滚。
            # 终态 error 写盘前冻结复查（code-review item b3f6195ba26a，见
            # _error_write_frozen_recheck，对齐本文件其余终态写点同款口径）：
            # 已冻结即放弃 error 补写与原地重派入队，冻结现场（error「原状态
            # X」还原锚点）保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "fast-track 硬校验失败"):
                return None
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": err})
                self._enqueue_front(spec_name, "fast-track")
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._log_state_write_failure(
                    spec_name, e, warn_label="fast-track 硬校验失败",
                )
                return None
            self._pm.logger.error(
                "pm_engine",
                f"fast-track 硬校验不通过 '{spec_name}': {violations_str}",
            )
            return None

        return verification

    def _fast_track_advance_to_verified(self, spec_name: str, result) -> None:
        """fast-track 硬校验通过 + verdict=verified：implemented → testing → verified。"""
        # verified 洗白门禁（help-center 0/15 verified 事故防线）已下沉到
        # _fast_track_finalize_after_testing 开头（code-review item
        # 35dfeabfd01d）：重启恢复重入路径（_resume_fast_track_after_restart）
        # 不经本方法直连收尾段，门禁只挂在本方法 transition testing 之前时
        # 该路径绕过门禁——下沉到两路径共用的收尾段入口使门禁位点唯一。
        # fix-observability-gaps 2.2：fast-track 自动连跳（同一 run 触发两次转换）
        # transition 返回值校验（code-review item f1bc51eeb3d9，对齐同文件
        # implemented/blocked 转移的 40292d21fd97/89923bdcde3f 同型收口）：
        # 并发冻结/外部改态使转移失败（missing/invalid/冻结剥离均返回 False）
        # 时保留现场直接 return——否则收尾段照常执行，冻结 error（含
        # freeze_for_human 内嵌「原状态 X」供 parse_orig_status 解冻还原的
        # 锚点）被清零点 update 覆写为 None、验证计数误清零。幂等自迁移短路
        # 返回 True，重入路径（车道完成回调重入时 spec 已在 testing）语义不变。
        # transition IO 守卫（code-review item f6800d8195f9，对齐同文件 1608
        # implemented 转移 729848cbc326 同款包裹）：transition 是
        # flock+read+write 真实 STATE 文件 IO，瞬时 OSError 裸调穿出 flow →
        # worker 外层 except 转 _rollback_failed_dispatch 会误回滚重派。失败
        # 走与下方返回 False 路径同款「保留现场」早退，MUST NOT 放大落入
        # 通用回滚。
        try:
            testing_transitioned = self._pm.state_machine.transition(
                spec_name, "testing",
                trigger_run_id=getattr(result, "run_id", None) or None,
                agent_type="fast-track", channel="auto",
            )
        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track transition 到 testing IO 失败 '{spec_name}'，"
                f"保留计数与 error 现场待收口重试/审计: "
                f"{type(e).__name__}: {e}",
            )
            return
        if not testing_transitioned:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track transition 到 testing 失败（并发写者已推进/冻结），"
                f"保留计数与 error 现场待收口重试/审计: {spec_name}",
            )
            return
        # add-impl-ocr-parallel-lane（任务 4.1/4.2）：fast-track 出口 join 门禁
        # ——插在 testing 转移之后、verified 之前：defer 时 spec 停留 testing
        # （车道完成回调经 _resume_verified_after_ocr 重入本方法，同状态转移
        # 幂等保证安全）；reject 时打回已在门禁内完成。
        # fix-fasttrack-implemented-deadstate 1.1：testing 之后段抽取为
        # _fast_track_finalize_after_testing，与重启恢复重入路径共用。
        self._fast_track_finalize_after_testing(spec_name, result)

    def _fast_track_finalize_after_testing(self, spec_name: str, result) -> None:
        """testing 出口收尾段：洗白门禁 → join 门禁 → verified 转移 →
        清零点 update → ``_on_spec_verified``（fix-fasttrack-implemented-deadstate
        1.1）。

        自 ``_fast_track_advance_to_verified`` 抽取的私有方法，正常收尾流与
        重启恢复重入（``_resume_fast_track_after_restart``）两处复用——
        **禁止**复制粘贴状态推进序列（清零点字段集漂移即事故）。defer 时
        spec 停留 testing（车道完成回调既有唤醒路径接手）；reject 已在
        门禁内完成。
        """
        # verified 洗白门禁（help-center 0/15 verified 事故防线）：fast-track
        # 结果文件 0 通过或 env 失败不得放行，升级 admin 处置（升级在门禁内
        # 完成，返回 False 直接终止推进）。原挂 _fast_track_advance_to_verified
        # 的 transition testing 之前；下沉到本收尾段入口（code-review item
        # 35dfeabfd01d）——重启恢复重入不经 advance 方法直连本段，门禁挂原
        # 位点时该路径绕过防线。两条路径共用唯一位点；门禁通过时纯读无副
        # 作用，defer 后回调重入时幂等重跑（与既有 join 门禁同性质）。
        if not self._pm._env_whitewash_gate(spec_name):
            return
        ocr_decision = self._ocr_join_gate(spec_name, "fast-track")
        if ocr_decision != "pass":
            return
        # transition 返回值校验（code-review item f1bc51eeb3d9）：testing→verified
        # 窗口内并发冻结/外部改态使转移失败时保留现场直接 return——不执行下方
        # 清零点 update（error 覆写为 None 抹掉解冻还原锚点、
        # _inconclusive_attempts/_verify_fail_rounds/ENV_BLOCK_ROUNDS 等计数
        # 误清零）与非 verified 态上的 ``_on_spec_verified``（避免触发后续
        # 门禁写盘）。幂等自迁移短路返回 True 不受影响，重入路径语义不变。
        # transition IO 守卫（code-review item f6800d8195f9，对齐同文件 1608
        # implemented 转移 729848cbc326 同款包裹）：瞬时 OSError 裸调穿出
        # flow → worker 外层 except 落入通用回滚，下方清零点与
        # _on_spec_verified 整段被跳过。失败走与下方返回 False 路径同款
        # 「保留现场」早退，交收口重试/周期通道接手，MUST NOT 放大。
        try:
            verified_transitioned = self._pm.state_machine.transition(
                spec_name, "verified",
                trigger_run_id=getattr(result, "run_id", None) or None,
                agent_type="fast-track", channel="auto",
            )
        except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track transition 到 verified IO 失败 '{spec_name}'，"
                f"保留计数与 error 现场待收口重试/审计: "
                f"{type(e).__name__}: {e}",
            )
            return
        if not verified_transitioned:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track transition 到 verified 失败（并发写者已推进/冻结），"
                f"保留计数与 error 现场待收口重试/审计: {spec_name}",
            )
            return
        # 清零点收尾写盘守卫（code-review item 33ad7dd29a2a，对齐本文件
        # 熔断/ready 失败出口 eb3982dae3fb「状态写盘不穿透处置链」与成功清账段
        # 同款口径）：transition 到 verified 已成功，本 update_spec 是承载清零
        # 语义的关键写点（转移失败时上方特意保留现场不执行）；裸调异常沿
        # worker 外层 except 逃逸落入通用回滚——spec 已 verified 而清零未落盘
        # 且下方 _on_spec_verified 及后续门禁/告警链路整段跳过。失败仅 ERROR
        # 留痕后继续 _on_spec_verified（清零残留交周期/收口通道兜底），MUST
        # NOT 让异常穿透回滚。
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "tester_run": result.run_id,
                    "error": None,
                    "_inconclusive_attempts": 0,
                    # add-verify-parallel-backoff / design D2：fast-track verified 是
                    # 既有清零点，降档并行度同轮复位（与 _inconclusive_attempts 同生命周期）。
                    "_verify_parallel_override": None,
                    "_verify_fail_rounds": 0,
                    # fix-daemon-lifecycle-races D3：验证自然通过清零点（fast-track 同语义）。
                    "_verify_redo_count": 0,
                    # add-blocked-reverify-lane D3：env 阻塞轮次清零点（fast-track verified
                    # 属「验证通过」唯一自动清零点语义，与全模式 verified 落定同款）。
                    ENV_BLOCK_ROUNDS_FIELD: 0,
                },
            )
        except Exception as e:  # noqa: BLE001 —— 清零点写盘失败不穿透处置链
            self._pm.logger.error(
                "pm_engine",
                f"fast-track verified 清零点写盘失败 '{spec_name}'"
                f"（verified 已落位，不回退处置，清零残留交周期/收口通道兜底）: "
                f"{type(e).__name__}: {e}",
            )
        self._pm.logger.info(
            "pm_engine",
            f"fast-track verified: '{spec_name}' → 推进 verified",
        )
        self._pm._on_spec_verified(spec_name)

    def _resume_fast_track_after_restart(self, spec_name: str, already_testing: bool = False) -> None:
        """重启恢复重入：implemented 死态 → testing → 收尾段（Cap 1 / D2）。

        fast-track spec 卡 ``implemented`` 死态（daemon 重启恢复形态：重启把
        testing 回滚 implemented、event-bus 每 30 分钟重发 spec_implemented 被
        engine 既有短路吞掉）时的收尾重入入口，由 engine
        ``_on_spec_implemented`` 恢复三条件全成立时调用：

        - transition ``implemented → testing``（channel=auto，
          trigger_run_id=implementer_run）；
        - 随后复用 ``_fast_track_finalize_after_testing`` 收尾段（洗白门禁 →
          join 门禁 → verified → 清零点 → ``_on_spec_verified``）；defer 时车道完成回调
          ``_on_impl_ocr_lane_finished`` 既有唤醒路径接手（回调前置
          status==testing，重入后恰好满足，闭环）。

        ``already_testing=True``（code-review item 3766612aca27 搁浅态）：spec
        已在 ``testing``（首次收尾段在 testing 转移之后抛异常搁浅，VALID_TRANSITIONS
        不允许 testing→implemented 回滚重走），跳过转移、仅重跑收尾段——engine
        侧恢复判据①的 testing 形态据此重入。

        **不读** fast-track 共享结果文件（早已在首次收尾时消费清理）：验证
        结论以 per-spec impl-result 快照（merge 成功时点已落盘）+ tasks 勾选
        为准（verified→done 门禁 ``_task_completion_blocker`` 读快照）。
        """
        # 读侧守卫（code-review item 8066f693586b，走 _read_spec_entry_safe
        # 单一落点，对齐本文件失败分类链读侧 06ad54641237 收敛口径）：
        # read_one 是 flock+read_all 真实文件 IO，裸调瞬时抛 OSError 会沿
        # engine _on_spec_implemented 恢复链外泄、中断本 spec 的 implemented
        # 死态恢复。读失败按空条目继续（implementer_run 取 None，transition
        # 仍照常发起），MUST NOT 放大。
        entry = self._read_spec_entry_safe(spec_name, "fast-track 重启恢复")
        implementer_run = entry.get("implementer_run") or None
        if not already_testing:
            # transition 返回值校验（code-review item f1bc51eeb3d9，与收尾段
            # 同口）：并发冻结/外部改态使转移失败时保留现场直接 return，不再
            # 进入收尾段——否则清零点 update 照常落盘、错误现场被抹。
            # transition IO 守卫（code-review item f6800d8195f9，对齐同文件
            # 1608 implemented 转移 729848cbc326 同款包裹）：瞬时 OSError 裸调
            # 沿 engine _on_spec_implemented 恢复链外泄，本 spec 的 implemented
            # 死态收尾重入中断。失败走与下方返回 False 路径同款「保留现场」
            # 早退，交恢复/周期通道接手，MUST NOT 放大。
            try:
                testing_transitioned = self._pm.state_machine.transition(
                    spec_name, "testing",
                    trigger_run_id=implementer_run,
                    agent_type="fast-track", channel="auto",
                )
            except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 重启恢复 transition 到 testing IO 失败"
                    f"'{spec_name}'，保留计数与 error 现场待收口重试/审计: "
                    f"{type(e).__name__}: {e}",
                )
                return
            if not testing_transitioned:
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 重启恢复 transition 到 testing 失败"
                    f"（并发写者已推进/冻结），保留计数与 error 现场待收口"
                    f"重试/审计: {spec_name}",
                )
                return
        from types import SimpleNamespace

        self._fast_track_finalize_after_testing(
            spec_name, SimpleNamespace(run_id=implementer_run)
        )

    def _rewrite_fast_track_to_full(self, spec_name: str) -> bool:
        """把 .spec.yaml 的 mode 从 fast-track 改写为 full（升级路径复用）。

        供 ``_escalate_to_full_mode``（verdict=bug-found 升级）、
        ``_handle_fast_track_missing_result_merge``（结果文件缺失、分支已提交
        升级补验证）与 ``_downgrade_fast_track_scale``（规模降级）共用。写失败
        仅记 WARNING（非阻塞，mode 未改写时由 verifier 车道语义处置）。

        返回 True 表示 mode 已就位 full（含「已是 full」幂等 no-op）或改写成功；
        False 表示改写失败/异常跳过（mode 仍非 full）。返回值仅
        ``_downgrade_fast_track_scale`` 的失败记账消费（code-review item
        b5c3eb608a92），其余调用点忽略。
        """
        import yaml as _yaml

        from core.verify_engine.path_safety import safe_component

        # 1. .spec.yaml 写 mode: full（spec_name 净化后再拼路径，code-review
        # item 617d2fd35689，与 _hard_check_fast_track 的 e23321fe7915 同目录
        # 族口径统一：spec_name 源头含 LLM/场景产出、信任边界弱，裸内插含
        # ../ 或绝对路径形态可把 .spec.yaml 写到 spec/changes 之外——本写点
        # 经 atomic_write_text 真实落盘。safe_component 最少返回 "_"，无
        # 「净化失败」分支；合法 kebab-case 名净化后逐字不变，与既有
        # is_file/read_text 读点命中同一路径，行为不漂移）。
        yaml_path = (
            self._pm.project_root
            / "spec"
            / "changes"
            / safe_component(spec_name)
            / ".spec.yaml"
        )
        # 三类静默 no-op 跳过分支补留痕（code-review item 32c7dda17fbd）：
        # 文件缺失/顶层载荷非 dict 属异常形态记 WARNING，mode 已非 fast-track
        # 属幂等重入常态记 DEBUG——排障时可区分「已是 full」与「改写被跳过」。
        try:
            if not yaml_path.is_file():
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 升级跳过（.spec.yaml 不存在，mode 未改写）"
                    f" '{spec_name}'",
                )
                return False
            data = _yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 升级跳过（.spec.yaml 顶层载荷非 dict，mode 未改写）"
                    f" '{spec_name}': {type(data).__name__}",
                )
                return False
            if data.get("mode") != "fast-track":
                self._pm.logger.debug(
                    "pm_engine",
                    f"fast-track 升级跳过（mode 已非 fast-track，无需改写）"
                    f" '{spec_name}': {data.get('mode')!r}",
                )
                return True
            data["mode"] = "full"
            # mkstemp 唯一临时文件 + fsync + os.replace 原子写（复用仓库
            # 统一助手 scenario_gate.atomic_write_text，code-review item
            # efb92f4ba1d7）：原固定名 ``.spec.yaml.tmp`` + 裸 write_text
            # 两个漂移点——① 无 flush+fsync，掉电/内核崩溃时 replace 后
            # 内容可能在文件系统层未持久；② 固定临时名在并发改写同一
            # .spec.yaml 时互踩同一 tmp，后写者可能把截断/混合内容
            # replace 成正式文件。唯一临时名保证 rename 前目标不变、
            # rename 后内容完整（函数内 import 同 serving.py 先例，避开
            # verification 包门面的重依赖导入链）。
            from core.pm_engine.verification.scenario_gate import (
                atomic_write_text,
            )

            atomic_write_text(
                yaml_path,
                _yaml.safe_dump(data, default_flow_style=False, sort_keys=False),
            )
            self._pm.logger.info(
                "pm_engine",
                f"fast-track 升级: .spec.yaml mode → full '{spec_name}'",
            )
            return True
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 升级 .spec.yaml 失败（非阻塞） '{spec_name}': {e}",
            )
            return False

    def _escalate_to_full_mode(
        self,
        spec_name: str,
        result,
        verification: dict,
        error_text: str | None = None,
        log_message: str | None = None,
    ) -> None:
        """fast-track 升级为完整模式（add-fast-track-mode D5）。

        - mode 改写为 full（同步 .spec.yaml）
        - spec 保持 implemented，派发完整模式 verifier 流水线
        - 升级原因写入 spec entry error 字段
        - 保留已有实现成果，不丢回 ready 重跑 implementer

        （fix-fasttrack-recovery-resume 4.1 出口矩阵：bug-found 升级完整模式
        分支）本出口仅改写 mode + enqueue verifier，对 branch/implementer_run/
        _recovery_resume 均**不触碰**——实现成果保留、不新增清锚点、不消费
        恢复标记（spec 已 implemented，恢复链不再针对本分支续做）。

        error_text / log_message（code-review item b27e786a3d07）：触发因非
        bug-found 的复用点（``_handle_fast_track_missing_result_merge`` 结果
        文件缺失升级）以参数覆盖 error 与 WARNING 文案——升级序列收敛为一份，
        文案仍由各调用点自持；缺省 None 时维持 bug-found 文案拼装（此时
        verification 的 bugs 段被消费）。
        """
        # 1. .spec.yaml 写 mode: full
        self._rewrite_fast_track_to_full(spec_name)
        # 2. 记录升级原因（error_text 覆盖时跳过 bug-found 文案拼装——触发因
        # 非 bug 的复用点与 bugs 无关）
        if error_text is None:
            bugs_summary = (
                "; ".join(
                    # 防 TypeError（code-review item 58abca526f2e）：bugs 条目是半受信
                    # agent 输出，上游 parse 只校验 bugs 是 list，不保证 description
                    # 是 str（{"description": null} 形态 None[:80] 抛 TypeError）。
                    # 调用点在 merge 成功推进 implemented 之后，异常沿 flow→worker
                    # 外层 except 转 _rollback_failed_dispatch，会把正常 bug-found
                    # 升级误成对已合并 spec 的回滚重派。
                    str(b.get("description") or "")[:80]
                    for b in (verification.get("bugs") or [])
                    if isinstance(b, dict)
                )
                or "fast-track 判定 bug-found"
            )
            error_payload = f"fast-track 升级完整模式：{bugs_summary[:200]}"
        else:
            error_payload = error_text
        # 升级原因落盘 + 失败 best-effort 补 verifier 入队转调共用段（code-
        # review item f691cbbfc65d，与 _fast_track_honest_exit_converge 的
        # 逐行同构收尾收敛；口径注释见共用助手）。
        if not self._fast_track_escalation_error_persist(
            spec_name,
            error_payload,
            "fast-track 升级完整模式",
            "升级完整模式异常恢复",
        ):
            return
        # 3. 派发完整模式 verifier 流水线
        # 入队守卫（code-review item 2958ab6db4da）：_enqueue 首行经
        # _get_spec_priority → state_machine.read_one 读 STATE（该读取无守卫），
        # 瞬时 IO 异常从入队调用本身抛出，沿 flow→worker 外层 except 转
        # _rollback_failed_dispatch 会把已合并成功的升级收尾误回滚重派。失败
        # 记 WARNING 后交周期扫描兜底，MUST NOT 放大处置。
        try:
            self._enqueue(spec_name, "verifier")
        except Exception as enq_e:  # noqa: BLE001 —— 收尾入队失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 升级完整模式 '{spec_name}'：verifier 入队失败"
                f"（merge 已成功，交 full_scan 周期兜底）: "
                f"{type(enq_e).__name__}: {enq_e}",
            )
        self._pm.logger.warning(
            "pm_engine",
            log_message
            or (
                f"fast-track 升级完整模式 '{spec_name}'：verdict=bug-found，"
                f"实现保留，完整模式 verifier 流水线接管"
            ),
        )

    def _handle_fast_track_missing_result_merge(
        self,
        spec_name: str,
        result,
    ) -> None:
        """结果文件缺失但实现分支已有提交：merge + 升级完整模式补验证（D2）。

        触发因「结果文件缺失、分支已提交」而非 bug-found：不判 run 死亡——
        不回退预算、不 reset ready。merge 复用 ``_reconcile_and_merge``（失败时
        其内部已处置：保留 worktree + 重派/熔断，此处必须早退）；合并成功后改写
        .spec.yaml mode→full 并 enqueue 完整模式 verifier 补齐缺失的 verdict
        （直接复用 ``_escalate_to_full_mode`` 升级序列，error/日志文案以参数
        覆盖，code-review item b27e786a3d07），后续走
        既有 verified→done 门。缺失的逐场景 fail-closed 校验整体移交完整模式
        verifier 的既有门（verify.yaml 契约 + verdict evidence），不损失校验强度。
        """
        # 预算对账 + merge（merge 失败内部已处置，必须早退）
        merged = self._reconcile_and_merge(spec_name, result)
        if not merged:
            return
        # 改写 mode=full + 原因写入 spec entry（供人工审计：为何从 fast-track
        # 转完整模式）+ enqueue 完整模式 verifier：复用 _escalate_to_full_mode
        # 升级序列（触发因不同，error/日志文案以参数覆盖，文案现状各自维护）；
        # 无 verification 场景传空 dict 占位（error_text 已覆盖，不消费 bug 拼装）。
        self._escalate_to_full_mode(
            spec_name,
            result,
            {},
            error_text="结果文件缺失，分支已提交，升级补验证",
            log_message=(
                f"fast-track 结果文件缺失、分支已提交 '{spec_name}'：merge 完成，"
                f"升级完整模式 verifier 补验证（不豁免预算、不 reset ready），"
                f"后续走既有 verified→done 门"
            ),
        )

    def _handle_fast_track_failure(
        self,
        spec_name: str,
        result,
        final_error: str,
        run_reason: str | None = None,
        ft_result: dict | None = None,
    ) -> None:
        """fast-track run 失败处理：与 implementer 同语义（重派/重试计数/blocked）。

        run_reason：预算豁免判据（run 真实终态归因，供 _is_exemptable_reason
        关键词检查）；None 时回退 final_error（既有行为）。展示文案与豁免
        判据分离（code-review item 2d2da33c5b15）。

        ft_result：调用方已解析的实现结果 dict（``_run_fast_track_flow`` 在
        读取结果文件后传入，code-review item 417ec4668570），豁免判定直接
        采信——消除「flow 判文件存在/缺失」与「本方法重读」之间的竞态分裂
        与重复 IO；缺省 None 时保留既有重读行为（兼容其它调用点）。
        """
        # 死亡 run 豁免（无收工结果 = run 异常死亡）
        impl_status = None
        try:
            if ft_result is None:
                ft_result = self._pm._read_implementer_result(spec_name)
            impl_status = ft_result.get("status") if ft_result else None
        except Exception as e:
            # 读失败不阻断失败处置，但 MUST 留痕（code-review item
            # b7bd800cd5a0）：静默吞掉会把瞬态 IO/parse 错误误成「无
            # run-result」→ 下方 _exempt_dead_run_budget 预算豁免无痕迹。
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track 读取 run-result 失败 '{spec_name}'"
                f"（按无结果处置，触发预算豁免）: {type(e).__name__}: {e}",
            )
        if impl_status is None:
            # 展示文案与豁免判据分离（code-review item 2d2da33c5b15）：调用方
            # 显式传 run_reason（真实终态归因）时按其判定豁免，缺省回退
            # final_error（既有行为）——固定人文案永不命中 _is_exemptable_reason
            # 的监督击杀关键词，会让监督击杀的 run 被误豁免（预算回退）。
            exempt_reason = run_reason if run_reason is not None else final_error
            # 隔离（code-review item efeb8db73d75，与 full 车道 queue.py 同站点
            # 同款）：豁免是**尽力而为的记账**（写状态文件，锁/IO 可能失败），若
            # 它自己抛异常，整个 failure handler 中断、异常沿 _run_fast_track_flow
            # → _run_fast_track_worker 外层 except 转 _rollback_failed_dispatch，
            # 下方 provider 熔断 / [provider-transient] / 模型链不可用 / 重试计数
            # 四段终态分类全部被跳过。故必须独立 try/except，豁免失败仅 WARNING、
            # 按未生效继续走失败分类链。
            # 结果判定（code-review item ee68bdcc1740，对齐 full 车道 queue.py
            # 死亡 run 豁免与 rollback.py 同名调用点的修复形态）：
            # _exempt_dead_run_budget 对拒绝/幂等跳过/记账异常三条未生效路径
            # 均**静默 return 指纹**、不抛异常，仅凭本处 except 判不出未生效
            # ——改按返回指纹是否 "applied" 置标记，指纹原样附进审计行，
            # 供与 budget.py 内部拒绝/跳过 WARNING/INFO 交叉对账。
            exempt_applied = False
            exempt_result = None
            try:
                exempt_result = self._pm._exempt_dead_run_budget(
                    spec_name,
                    f"fast-track no run-result (error={str(final_error)[:80]})",
                    # （code-review item 867125061b61）对齐 full 车道（queue.py 死亡
                    # run 豁免）：run_reason 传入豁免判据——监督超时/被判停滞而杀
                    # （extension budget exhausted / stagnant）不豁免（确实消耗了整份
                    # 预算）；缺此实参此类 run 被错误豁免（预算回退），同一次监督击杀
                    # 两条车道预算记账口径不一致，被击杀 run 可无限重派烧预算。
                    run_reason=str(exempt_reason) if exempt_reason else None,
                )
                exempt_applied = exempt_result == "applied"
            except Exception as exempt_exc:  # noqa: BLE001 —— 记账失败不阻塞失败分类
                self._pm.logger.warning(
                    "pm_engine",
                    f"budget exempt failed for '{spec_name}'（按未豁免"
                    f"继续失败分类）: {type(exempt_exc).__name__}: "
                    f"{exempt_exc}",
                )
            # 审计日志：可审计豁免判定（spec、终态、原因、是否豁免），
            # 拒绝/幂等跳过/记账异常三条未生效路径据此对账，不当作已豁免
            # （与 queue.py / rollback.py 同名 budget_exempt_audit 行同款）。
            self._pm.logger.info(
                "pm_engine",
                f"budget_exempt_audit: spec={spec_name}, "
                f"impl_status=None, exempt_applied={exempt_applied}, "
                f"exempt_result={exempt_result}, "
                f"final_error={str(final_error)[:120]}, "
                f"run_reason={str(exempt_reason)[:80] if exempt_reason else ''}",
            )
            # A4 归因三型分立 + result_missing 取证（fix-spawn-attribution-
            # hardening 3.2，与 full 车道 queue.py 同站点同款）：结果文件缺失
            # 时归因附 run 转录 stderr 尾窗（截尾 2KB；摘要缺位回读转录）。
            # 分类判据不改写，归因以结构化记录行落盘。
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
                    f"run_failure_attribution: spec={spec_name}, {_rm_attr}",
                )
            except Exception as attr_exc:  # noqa: BLE001 —— 归因取证失败不阻断处置
                self._pm.logger.debug(
                    "pm_engine",
                    f"result_missing 归因取证失败 '{spec_name}'（fail-open）: "
                    f"{type(attr_exc).__name__}: {attr_exc}",
                )
        # ── 终态分类单一落点（code-review item c1856fddf96c）────────────
        # 本方法以下四段「终态错误分类→处置动作」（provider 熔断
        # "provider circuit open" 保持原状 / [provider-transient] 延迟重派 /
        # 模型链不可用保持原状 / _retry_count 递增与 max_r 封顶冻结转人工）
        # 与 queue.py `_run_agent_worker` 内 agent_type == "implementer" 的
        # 失败处置链的分类判定已收敛到共享纯函数
        # `_classify_run_terminal_failure`，两车道消费同一实现（原
        # 0caca76e37b1「MUST 同步」双维护面由单一分类落点消除；fast-track
        # 侧历史上曾多次缺失、事后补齐对齐——code-review item
        # 498a7c7432f1、867125061b61、6e6259821f64）。分类判据字符串与先后
        # 顺序逐段保持等价。各车道特有的处置动作仍保留在各自处置段，任一
        # 车道新增/修改终态处置分支时 MUST 同步另一车道对应段，禁止只改
        # 一处；对照定位用方法名/分支语义，勿写裸行号（行号会漂移）。
        # 终态分类判据（code-review item a67c798e5e9c）：与上方豁免判据同源——
        # 调用方显式传 run_reason（run 真实终态归因）时按其匹配四段终态指纹，
        # 缺省/空回退 final_error（既有行为不变）。缺失结果文件入口的
        # final_error 是固定人文案，永不命中熔断/[provider-transient]/模型链
        # 指纹，会把网关熔断期的死亡 run 误走重试计数链（full 车道 queue.py
        # 同场景 final_error 即真实归因、能命中熔断分支）。
        # 回退分支残余形态核查（code-review item f8af3372e418）：success=False
        # 且 result.error 为 None 的形态经构造面核查不可达——runner.py 全部
        # success=False 的 AgentRunResult 生产构造块（29 处；judge_gate.py 仅
        # success=True 复用轨迹两处）均携带非 None 的 error= 赋值，缺失结果
        # 文件入口的调用侧合成（_run_fast_track_flow 失败出口的 ft_run_reason）
        # 因此恒有真实归因可传；理论残余仅剩 error="" 空串形态（str(e) 空消息
        # 异常），该形态手头确无真实终态归因可合成——此处若合成指纹匹配文案
        # 属伪造归因，故保持文档化回退语义（落重试计数链、error 留痕无归因），
        # 不补合成。
        classify_error = run_reason or final_error
        terminal_failure = _classify_run_terminal_failure(classify_error)
        # provider 熔断拦截（子串匹配共用 PROVIDER_CIRCUIT_ERROR_MARKER 常量，
        # 在共享分类器内消费，防上游文案调整使本消费点静默失配）
        if terminal_failure == RUN_TERMINAL_PROVIDER_CIRCUIT:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track provider circuit open '{spec_name}' — holding "
                f"state, no retry/state flip: {final_error}",
            )
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 error 补写（本分支
            # 收尾本就保持原状后 return），冻结现场保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "provider 熔断终态"):
                return
            # 终态 error 落盘改用 classify_error（code-review item 9dae9099595f，
            # 对齐同方法冻结分支 23527c631c2a 的修复口径）：本分支「保持原状、
            # 不重派」，结果文件缺失入口的 final_error 是固定人文案（内嵌
            # 「将自动重试」与不重派处置自相矛盾），且真实归因仅存于
            # budget_exempt_audit 日志行、对 admin/Dashboard 不可见——改按
            # classify_error（run 真实终态归因，与上方终态分类同源）落盘；
            # 通用失败入口 run_reason 缺省时 classify_error 即 final_error，
            # 文案不变。
            # 终态 error 补写守卫（code-review item d3a787ddcbca，对齐
            # d708ce0288a8「冻结 IO 失败不放大处置」同款口径）：裸调异常沿
            # worker 外层 except 逃逸会穿透回滚放大处置。失败记 ERROR 审计后
            # 继续本分支收尾（保持原状），MUST NOT 穿透回滚。
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": classify_error})
            except Exception as e:  # noqa: BLE001 —— 终态 error 补写失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track 终态 error 补写失败 '{spec_name}'"
                    f"（provider 熔断保持原状收尾不受影响，交由 admin/周期通道接手）: "
                    f"{type(e).__name__}: {e}",
                )
            return
        # provider 瞬断终态延迟重派（code-review item 498a7c7432f1）：与 full 车道
        # 的 [provider-transient] 分支同语义（queue.py `_run_agent_worker`
        # implementer 失败处置链的 [provider-transient] elif 段）——瞬断终态不走
        # _retry_count 递增/清零路径，改按 transient_redispatch_delay_seconds
        # 排程等待后重派，避免把网关瞬断计入重试并快速重派。缺此分支会使
        # fast-track 车道与全车道语义不一致。
        if terminal_failure == RUN_TERMINAL_PROVIDER_TRANSIENT:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track provider transient '{spec_name}' — scheduling "
                f"delayed redispatch, no retry/state flip: {final_error}",
            )
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 error 补写与延迟重派
            # 排程（不重派），冻结现场保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "provider 瞬断终态"):
                return
            # 终态 error 补写守卫（code-review item d3a787ddcbca，对齐
            # d708ce0288a8 同款口径）：失败记 ERROR 审计后继续本分支收尾（延迟
            # 重派排程不依赖该写点），MUST NOT 让异常穿透回滚。
            # 终态 error 落盘改用 classify_error（code-review item 9e8c729d3fd3，
            # 对齐同方法 circuit/model-chain/infra 三分支 9dae9099595f 的修复
            # 口径）：结果文件缺失入口的 final_error 是固定人文案，真实
            # [provider-transient] 归因仅存于 budget_exempt_audit 日志行、对
            # admin/Dashboard 不可见——改按 classify_error（run 真实终态归因，
            # 与上方终态分类同源）落盘，消除四段终态分支的归因落盘口径漂移；
            # 通用失败入口 run_reason 缺省时 classify_error 即 final_error，
            # 文案不变。
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": classify_error})
            except Exception as e:  # noqa: BLE001 —— 终态 error 补写失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track 终态 error 补写失败 '{spec_name}'"
                    f"（transient 延迟重派收尾不受影响，交由 admin/周期通道接手）: "
                    f"{type(e).__name__}: {e}",
                )
            self._schedule_transient_recovery(spec_name)
            return
        # 全链模型不可用终态（add-impl-selfcheck-model-probe 2.2，fast-track 车道
        # 对等）：链尾拒模型是确定性失败，同因重派必然撞同一拒模型链——不重派、
        # 不增 retry、不翻转状态机，error 落盘供 dashboard/admin 可见。摘除拒模型
        # 条目后恢复属人工运维（docs/help/runbooks/12-faq.md）。
        if terminal_failure == RUN_TERMINAL_MODEL_CHAIN:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track model chain unavailable '{spec_name}' — holding "
                f"state, no redispatch/retry/state flip: {final_error}",
            )
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 error 补写（本分支
            # 收尾本就保持原状后 return），冻结现场保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "模型链不可用终态"):
                return
            # 终态 error 落盘改用 classify_error（code-review item 9dae9099595f，
            # 对齐同方法冻结分支 23527c631c2a 的修复口径）：本分支「保持原状、
            # 不重派」，结果文件缺失入口的 final_error 是固定人文案（内嵌
            # 「将自动重试」与不重派处置自相矛盾），且真实归因（拒模型链）
            # 仅存于 budget_exempt_audit 日志行、对 admin/Dashboard 不可见——
            # 改按 classify_error（run 真实终态归因，与上方终态分类同源）落盘；
            # 通用失败入口 run_reason 缺省时 classify_error 即 final_error，
            # 文案不变。
            # 终态 error 补写守卫（code-review item d3a787ddcbca，对齐
            # d708ce0288a8 同款口径）：失败记 ERROR 审计后继续本分支收尾（保持
            # 原状不重派不翻转），MUST NOT 让异常穿透回滚。
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": classify_error})
            except Exception as e:  # noqa: BLE001 —— 终态 error 补写失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track 终态 error 补写失败 '{spec_name}'"
                    f"（模型链不可用保持原状收尾不受影响，交由 admin/周期通道接手）: "
                    f"{type(e).__name__}: {e}",
                )
            return
        # A4 确定性 spawn 缺件一跳终态（fix-spawn-attribution-hardening D2，
        # fast-track 车道对等）：spawn 阶段 FileNotFoundError（errno 2/3，环境
        # 缺件）是部署态缺陷——不进重试队列、不重派、不触发同因熔断冻结与
        # arbiter 升级；预算退款经 _exempt_infra_run_budget 既有 infra 补偿
        # 通道（幂等锚点 refund_key），STATE error 带根因 + 修复指引。
        if terminal_failure == RUN_TERMINAL_INFRA_DETERMINISTIC:
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track infra-deterministic spawn failure "
                f"'{spec_name}' — terminal, budget refunded, no "
                f"retry/redispatch/arbitration: {final_error}",
            )
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 error 补写（本分支
            # 收尾本就保持原状后 return），冻结现场保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "infra-deterministic 终态"):
                return
            # refunded 为 bool 折算口径（budget.py 契约，item e536451f92c2）：
            # True 含幂等跳过（该实现 run 早退过款）与本次实际退款，二者不可
            # 区分（与 _exempt_dead_run_budget 的指纹审计不同）；False 异常
            # 降级未退款。
            try:
                refunded = self._pm._exempt_infra_run_budget(
                    spec_name,
                    f"infra-deterministic spawn failure "
                    f"(error={str(final_error)[:80]})",
                    refund_key=str(getattr(result, "run_id", "") or ""),
                )
                self._pm.logger.info(
                    "pm_engine",
                    f"infra-deterministic 预算退款: spec={spec_name}, "
                    f"refunded={refunded}, run_id={getattr(result, 'run_id', '')}",
                )
            except Exception as exempt_exc:  # noqa: BLE001 —— 记账失败不阻塞终态
                self._pm.logger.warning(
                    "pm_engine",
                    f"infra-deterministic 预算退款失败 '{spec_name}'"
                    f"（终态保持，不放大）: "
                    f"{type(exempt_exc).__name__}: {exempt_exc}",
                )
            # 终态 error 落盘改用 classify_error（code-review item 9dae9099595f，
            # 对齐同方法冻结分支 23527c631c2a 的修复口径）：本分支「保持原状、
            # 不重派」，结果文件缺失入口的 final_error 是固定人文案（内嵌
            # 「将自动重试」与不重派处置自相矛盾），且真实归因（spawn 缺件
            # 根因）仅存于 budget_exempt_audit 日志行、对 admin/Dashboard 不可
            # 见——改按 classify_error（run 真实终态归因，与上方终态分类同源）
            # 落盘，正满足本分支「STATE error MUST 带根因」硬性要求；通用失败
            # 入口 run_reason 缺省时 classify_error 即 final_error，文案不变。
            # 终态 error 补写守卫（d3a787ddcbca 同款口径）：STATE error MUST
            # 带根因与修复指引（Requirement 硬性），失败记 ERROR 审计后继续
            # 本分支收尾（保持原状不重派不翻转），MUST NOT 让异常穿透回滚。
            try:
                self._pm.state_machine.update_spec(spec_name, {"error": classify_error})
            except Exception as e:  # noqa: BLE001 —— 终态 error 补写失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"fast-track 终态 error 补写失败 '{spec_name}'"
                    f"（infra-deterministic 保持原状收尾不受影响，交由 "
                    f"admin/周期通道接手）: "
                    f"{type(e).__name__}: {e}",
                )
            return
        # 重试
        # 读侧守卫（code-review item 06ad54641237，走 _read_spec_entry_safe
        # 单一落点，对齐 queue.py 通用失败分支同款口径）：read_one 真实文件 IO
        # 裸调瞬时抛错沿 worker 外层 except 转 _rollback_failed_dispatch 会跳过
        # 下方重试记账与封顶冻结分类，MUST NOT 放大。
        spec_entry = self._read_spec_entry_safe(spec_name, "fast-track 通用失败")
        # _retry_count 走锁内原子递增（bump_counters 消费写后值判阈值，对齐本
        # 文件 _reconcile_and_merge 同型收口，code-review item 8164fca82421）：
        # 原先「read_one 读 → 算 +1 → update_spec 绝对写回」读与写分处两次
        # STATE 锁临界区，merge-only 重试定时器/周期恢复扫描与 worker 失败链
        # 并发进入同一 spec 时各持相同旧值写回、丢一次递增，max_retries 冻结
        # 封顶晚一轮触发、多烧一轮 fast-track run。bump 自带 int 归一（非法值
        # 按 0 起算），下方 update_spec 不再并写该字段（防并发写回互相覆盖）。
        # 记账失败不阻塞失败分类（code-review item 8ab2fd151195，对齐 queue.py
        # 通用失败重派分支的 d708ce0288a8 / 941b22736836 同款守卫）：裸调异常
        # 沿 worker 外层 except 逃逸会整体跳过上方三段终态分类与下方 max_retries
        # 封顶冻结、落入 _rollback_failed_dispatch 通用重派——恰是这些闸门要
        # 遏制的重派，MUST NOT 放大。递增未落盘时按读取侧旧值+1 内存继续参与
        # 封顶判定与 error 文案（封顶晚一轮触发、不丢账）。
        try:
            retries = self._pm.state_machine.bump_counters(
                spec_name, {"_retry_count": 1}
            ).get("_retry_count", 0)
        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
            retries = self._bump_fallback_count(
                spec_name, "_retry_count", e,
                entry=spec_entry, warn_label="fast-track 通用失败重试",
            )
        # agents.max_retries 归一收敛三车道单一读取器（code-review item
        # 8b26fd7980ce）：None 判空而非 or 兜底（code-review item c54ffbef69c5，
        # 合法配置 0 不被吞成缺省 3）、非法值回退缺省 3（code-review item
        # 74317ab4a77a）、0=不自动重试为合法语义（无 max(...,1) 下限）——
        # 统一口径见 repair_lane._max_retries，full 车道同键同行为。
        max_r = _max_retries(self._pm)
        # fix-redispatch-loop-governance 3.4（fast-track 车道对等）：retries 达
        # max_r 时真正终止自动重试——冻结转人工（freeze_for_human，error 内嵌
        # 「原状态 X」供 parse_orig_status 解冻还原）。原实现「清零 _retry_count
        # 后照样 _enqueue」是空转（与 full 车道同款事故形态）。同因 streak 记账
        # 只在 full 车道通用失败重派分支（design D3 作用域边界），此处只做封顶冻结。
        if retries >= max_r:
            # 冻结指纹/判据对齐真实终态归因（code-review item 23527c631c2a，
            # 与上方终态分类 classify_error 同源）：结果文件缺失入口的
            # final_error 是固定人文案，以其计指纹会让不同真实死因（监督
            # 击杀/停滞击杀/网关异常等）的缺失结果型冻结共享同一指纹（同因
            # 记账跨因合并），且固定文案内嵌「将自动重试」与冻结「自动重试
            # 终止」自相矛盾、真实归因对 admin 不可见——对齐 full 车道
            # queue.py 孪生冻结位点（其 final_error 即真实归因）的同一语义。
            # 通用失败入口 run_reason 缺省时 classify_error 即 final_error，
            # 指纹与文案均不变。
            fp = self._pm._redispatch_cause_fingerprint(classify_error)
            orig_status = (spec_entry or {}).get("status") or "implementing"
            # 冻结即保全（R1）：冻结转人工前先保全实现现场，摘要并入告警
            # evidence（R2）。fail-open，保全失败不阻断冻结。
            preserve_note = self._freeze_preserve_note(spec_name, result)
            # 冻结收尾守卫（code-review item 84f09a73fe9b，对齐 queue.py 孪生
            # 位点 d708ce0288a8/ad24a537a716 同款口径）：freeze_for_human 裸调
            # IO 瞬时异常沿 worker 外层 except 逃逸会跳过重试耗尽冻结、落入
            # _rollback_failed_dispatch 通用重派（多烧一轮 fast-track run）。
            # 失败统一留痕后放弃本分支收尾（不重派、不翻转状态），交恢复/
            # 周期通道接手，MUST NOT 放大。
            try:
                self._pm.state_machine.freeze_for_human(
                    spec_name,
                    error=(
                        f"原状态 {orig_status} · fast-track 重试耗尽"
                        f"（{freeze_counter_note(retries, max_r)}，指纹 {fp}）：{classify_error}"
                    ),
                    signal_type="redispatch_loop_detected",
                    severity="major",
                    description=(
                        f"'{spec_name}' fast-track 连续失败重试 {max_r} 轮已达上限"
                        f"（max_retries），自动重试终止——已冻结转人工处置"
                    ),
                    evidence=(
                        f"spec={spec_name}; retries={retries}; max_retries={max_r}; "
                        f"fp={fp}; final_error={classify_error}; {preserve_note}"
                    ),
                    recommended_action=(
                        "检查失败根因；处置后解冻（unfreeze_spec 自动清零计数）可重新"
                        "获得自动修复机会"
                    ),
                    alert_callback=self._pm._send_human_escalation_alert,
                )
            except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                self._log_freeze_for_human_failure(
                    spec_name, e, warn_label="fast-track 重试耗尽",
                )
                return
            self._pm.logger.error(
                "pm_engine",
                f"fast-track all retries exhausted '{spec_name}' — 冻结转人工，"
                f"不再重派（{retries}/{max_r}，fp={fp}）",
            )
        else:
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 ready 写与重派入队
            # （「自动重试」承诺让位冻结现场），保留冻结 error「原状态 X」
            # 还原锚点待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "fast-track 自动重试"):
                return
            # 状态写守卫（code-review item fae7dcf82183，对齐 queue.py 孪生段
            # be172509602e 同款口径与本文件 merge 失败 ready 出口
            # eb3982dae3fb）：update_spec 是 flock+read_all+write_all 真实文件
            # IO，裸调异常沿 worker 外层 except 逃逸落入
            # _rollback_failed_dispatch——此时 status 仍 implementing，触发
            # 预算豁免回退，误导性 _last_dispatch_error 覆盖「自动重试 x/y」
            # 文案，本段要兑现的重派承诺被整体跳过。写盘与入队包进同一 try，
            # 失败记审计后 return 放弃本段收尾（交恢复/周期通道接手），MUST
            # NOT 让异常穿透到通用回滚。
            try:
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "status": "ready",
                        "error": f"{final_error}｜自动重试 {retries}/{max_r}",
                        # _retry_count 已由上方 bump_counters 原子递增落盘，此处
                        # 不再并写（防并发写回互相覆盖丢增量）
                    },
                )
                # 复位 ready 后显式重新入队（code-review item 6e6259821f64）：
                # 调用方 _run_fast_track_flow 失败分支立即 return，本模块其它
                # 「复位 ready」点（零变更哨/_hard_check/merge-retry）均
                # _enqueue_front 显式驱动重派——只翻状态不入队时「自动重试」
                # 承诺落空，spec 悬挂 ready 只能等周期恢复兜底（队列去重吸收
                # 重复条目，见 _enqueue_front）。
                self._enqueue_front(spec_name, "fast-track")
            except Exception as e:  # noqa: BLE001 —— 状态写/入队失败不放大处置
                self._log_state_write_failure(
                    spec_name, e, warn_label="fast-track 自动重试",
                )
                return
            self._pm.logger.warning(
                "pm_engine",
                f"fast-track retry {retries}/{max_r} '{spec_name}'",
            )

    def _handle_fast_track_zero_change(self, spec_name: str, result) -> None:
        """fast-track 零变更哨处理：与 implementer 同逻辑。

        （fix-fasttrack-recovery-resume 4.1 出口矩阵：零变更哨重派分支）
        本出口仅写 status/error/_zero_change_attempts + _enqueue_front 重派，
        对 branch/implementer_run/_recovery_resume 均**不触碰**——不新增清锚点、
        不消费恢复标记（重派经 dispatch 入口按续做标记处置）。
        """
        # 读侧守卫（code-review item 06ad54641237，走 _read_spec_entry_safe
        # 单一落点，对齐 queue.py 零变更哨 twin 分支同款口径）：read_one 真实
        # 文件 IO 裸调瞬时抛错沿 worker 外层 except 转
        # _rollback_failed_dispatch 会跳过下方零变更三连冻结分类，MUST NOT 放大。
        spec_entry = self._read_spec_entry_safe(spec_name, "fast-track 零变更哨")
        # _zero_change_attempts 同型收口（code-review item 8164fca82421）：锁内
        # 原子递增、消费写后值判「连续 3 次」哨阈值，下方 update_spec 与 freeze
        # extra_updates 不再并写该字段（对齐 _reconcile_and_merge 的 bump_counters
        # 收口形态，防并发写回互相覆盖丢增量、零变更哨晚触发多烧 run）。
        # 记账失败不阻塞失败分类（code-review item 8ab2fd151195，对齐 queue.py
        # 零变更哨 twin 分支的 d708ce0288a8 / 941b22736836 同款守卫）：裸调异常
        # 沿 worker 外层 except 逃逸会整体跳过下方三连冻结分类、落入
        # _rollback_failed_dispatch 通用重派——恰是本哨要遏制的重派，MUST NOT
        # 放大。递增未落盘时按读取侧旧值+1 内存继续参与哨阈值判定与 error 文案。
        try:
            attempts = self._pm.state_machine.bump_counters(
                spec_name, {"_zero_change_attempts": 1}
            ).get("_zero_change_attempts", 0)
        except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
            attempts = self._bump_fallback_count(
                spec_name, "_zero_change_attempts", e,
                entry=spec_entry, warn_label="fast-track 零变更计数",
            )
        dirty = list(getattr(result, "worktree_dirty", None) or [])
        if dirty:
            err_note = (
                f"fast-track 宣称成功但零提交，worktree 有 "
                f"{len(dirty)} 个未提交修改——重派时务必 commit 后再报完成"
            )
        else:
            err_note = "fast-track 零变更报成功（疑似空转）— " "不合并不推进，重派"
        updates: dict = {
            "status": "ready",
            "error": err_note + f"（第 {attempts} 次）",
            # _zero_change_attempts 已由上方 bump_counters 原子递增落盘，此处
            # 不再并写（防并发写回互相覆盖丢增量）
        }
        if attempts >= ZERO_CHANGE_BREAKER_ATTEMPTS:
            # 同型收敛（code-review item 44d5bfbf87a6，与 full 车道零变更哨 twin
            # 分支 queue.py 同款）：连续失败交人工收敛到 freeze_for_human 单一
            # 入口（frozen + 人工升级告警成对写入）。原裸 status=blocked 既无
            # frozen 标记也无成对告警，admin_monitor 的 blocked_stuck 豁免判据
            # 一条不占，冷却期满会被按 stuck 自动召唤 admin run，形成与 full
            # 车道分裂的两套处置机制。error 内嵌「原状态 X」供 parse_orig_status
            # 解冻还原；blocked 终态清旧 tester_run 指针沿用
            # （code-review item 14a6755b9728）。
            orig_status = spec_entry.get("status") or "implementing"
            # 冻结即保全（R1/R4 退化面）：零变更哨冻结前同样先保全——分支
            # 零未合并提交时助手自然退化为记录性留痕（不置 hold 不产快照），
            # worktree 若有未提交现场则由快照留档。fail-open。
            preserve_note = self._freeze_preserve_note(spec_name, result)
            # 冻结收尾守卫（code-review item 84f09a73fe9b，对齐 queue.py
            # 孪生位点 d708ce0288a8/ad24a537a716「冻结 IO 失败不放大处置」
            # 同款口径）：freeze_for_human 含 flock+read_all+write_all 与告警
            # 回调真实 IO，裸调瞬时异常沿 worker 外层 except 逃逸落入
            # _rollback_failed_dispatch——attempts 记账已持久化而三连冻结升级
            # 被整体跳过，已分类的空转循环被误回滚成通用失败重派。失败统一
            # 留痕后放弃本分支收尾（不重派），交恢复/周期通道接手，MUST NOT
            # 放大。
            try:
                self._pm.state_machine.freeze_for_human(
                    spec_name,
                    error=(
                        f"原状态 {orig_status} · fast-track 连续 {attempts} 次"
                        f"零变更报成功 — 已冻结转人工，需人工检查"
                    ),
                    signal_type="redispatch_loop_detected",
                    severity="major",
                    description=(
                        f"'{spec_name}' fast-track 连续 {attempts} 次零变更报成功"
                        f"（疑似空转），自动重派终止——已冻结转人工处置"
                    ),
                    evidence=(
                        f"spec={spec_name}; zero_change_attempts={attempts}; "
                        f"run={getattr(result, 'run_id', '') or ''}; "
                        f"{preserve_note}"
                    ),
                    recommended_action=(
                        "检查任务书/上下文/网关稳定性；处置后解冻"
                        "（unfreeze_spec 自动清零计数）可重新获得自动修复机会"
                    ),
                    alert_callback=self._pm._send_human_escalation_alert,
                    extra_updates={
                        # _zero_change_attempts 已由 bump_counters 原子递增落盘，
                        # 不再并写（防并发写回互相覆盖丢增量）
                        "tester_run": None,
                    },
                )
            except Exception as e:  # noqa: BLE001 —— 冻结 IO 失败不放大处置
                # 留痕统一走 _log_freeze_for_human_failure（对齐 queue.py
                # ad24a537a716 守卫单一落点）
                self._log_freeze_for_human_failure(
                    spec_name, e, warn_label="fast-track 零变更三连",
                )
                return
            self._pm.logger.error(
                "pm_engine",
                f"fast-track 零变更哨超限 '{spec_name}'（第 {attempts} 次）— "
                f"冻结转人工，不再重派",
            )
        else:
            # 终态 error 写盘前冻结复查（code-review item 9eccfb685eed，见
            # _error_write_frozen_recheck）：已冻结即放弃 ready 写与重派入队，
            # 冻结现场（error「原状态 X」还原锚点）保留待人工解冻。
            if self._error_write_frozen_recheck(spec_name, "fast-track 零变更哨"):
                return
            # 状态写守卫（code-review item 84f09a73fe9b，对齐 queue.py 孪生
            # 位点 be172509602e「状态写盘不穿透处置链」同款口径）：update_spec
            # 裸调瞬时异常沿 worker 外层 except 逃逸落入
            # _rollback_failed_dispatch（status 仍 implementing → 预算豁免回退
            # + 误导性 _last_dispatch_error 覆盖本哨 error 文案），MUST NOT
            # 放大。失败记审计后放弃本分支收尾（不重派，交恢复/周期通道接手）。
            try:
                self._pm.state_machine.update_spec(spec_name, updates)
            except Exception as e:  # noqa: BLE001 —— 收尾写盘失败不放大处置
                self._log_state_write_failure(
                    spec_name, e, warn_label="fast-track 零变更哨",
                )
                return
        if attempts < ZERO_CHANGE_BREAKER_ATTEMPTS:
            # 入队守卫（code-review item 2958ab6db4da）：_enqueue_front 首行经
            # _get_spec_priority → state_machine.read_one 读 STATE（该读取无
            # 守卫），瞬时 IO 异常从入队调用本身抛出，沿 worker 外层 except 转
            # _rollback_failed_dispatch 会把本哨已分类的 ready 收尾误回滚。
            # 失败记 WARNING 后交周期扫描兜底（ready 已落盘，恢复通道按
            # ready 白名单接手），MUST NOT 放大处置。
            try:
                self._enqueue_front(spec_name, "fast-track")
            except Exception as enq_e:  # noqa: BLE001 —— 收尾入队失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"fast-track 零变更哨重派入队失败 '{spec_name}'"
                    f"（ready 已落盘，交周期扫描兜底）: "
                    f"{type(enq_e).__name__}: {enq_e}",
                )

    def _handle_fast_track_deliverable_gate(
        self,
        spec_name: str,
        result,
        missing: list,
        impl_result=None,
    ) -> dict:
        """fast-track 交付物守卫触发：接入同源裁决流水线（add-declaration-relocation-protocol 4.4）。

        与 full 车道同源（``_adjudicate_deliverable_missing``），保持 LLM 终审 /
        重定位 / 预分类软化 / 防洗白的统一行为与输出契约。``impl_result`` 为已
        解析的实现结果 dict（``_read_implementer_result`` 产物，与 full 车道同
        源），供 dispute-judge 输入携带实现者自报 findings；缺省 None 时 judge
        输入 findings 为空（fail-open）。重派时按 fast-track 车道入队（MUST NOT
        直按缺件重派）。
        """
        adjudication = self._pm._adjudicate_deliverable_missing(
            spec_name, result, impl_result, missing, agent_type="fast-track"
        )
        return adjudication
