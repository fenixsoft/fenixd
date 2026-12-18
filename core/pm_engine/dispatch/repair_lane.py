"""repair_lane.py — P merge-back 修复车道（refactor-giant-classes D1/D3/D5/D6）。

原为 Dispatcher 的 9 个方法（`core/pm_engine/dispatch/_legacy.py`），
原样搬移为 mixin（方法体零改动）。跨组协作（_reconcile_and_merge /
_run_fast_track_flow 等 F 组）仍经宿主实例 `self.<method>` 协作。

D6 无环约束：本组 MUST NOT 直接 import `core.worktree_manager`
（现状经 `self._pm.agent_runner.<...>` 属性链间接访问，无边）。

D3 patch 缝隙更正（code-review item 01338d60b747）：测试注入确定性时钟走的是
**包命名空间** ``core.pm_engine.dispatch.time``（由 tests/test_repair_lane_dedup.py
patch.object 重绑），而非本模块的 ``repair_lane.time``——入队时刻的 ``time.time()``
实际在 ``queue.py`` 求值；docstring 旧称「本组使用 time 模块」与当时任何调用点
都不符，已删除。冷却跳过留痕升 INFO 后本模块重新需要 ``time``（code-review
item b3fcf2d80bdf：剩余冷却秒数经 ``time.monotonic()`` 计算，对齐 queue.py
同族闸门口径）。同理本模块亦不参与 env-block/start-after
gate（``ENV_BLOCK_ROUNDS_FIELD``/``start_after_pending`` 仅 queue/fast_track 消费）。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from core.pm_engine.dispatch import (
    MAX_REPAIR_ROUNDS_PER_FAILURE,
)

# 整型配置上界（code-review item 244132a988de）：巨型值同属使保护界限失效的
# 无意义形态——merge_breaker_threshold 配成 10**30 使 streak >= threshold 永不
# 成立、fp 熔断被静默禁用；max_retries 配成天文数字使 retries >= max_r 冻结
# 转人工永不触发、fallback 重派失去上限。与负值分支同口径按非法处置（回缺省
# 而非钳制——钳制会把配置语义改写成另一个值且同样无留痕）。
_INT_CONFIG_UPPER_BOUND = 10**6


def _normalize_int_config_value(
    value, key: str, default: int, logger=None, *, min_value: int | None = None
) -> int:
    """本文件两整型配置读取器的单点归一实现（code-review item 2f29faa4e7a8）。

    ``_merge_breaker_threshold`` / ``_max_retries`` 与 queue.py
    ``_normalized_int_value`` 曾是三套并行同族实现，边界口径各异且靠
    docstring 交叉引用互相同步；本函数收口本文件两读取器的归一核心，
    下限策略以 ``min_value`` 参数表达（item 976f87b4b577：原名 ``min``
    遮蔽内建 min）。queue.py 的第三套不在本文件所有权内、
    不在此改写，口径关系注明：queue 版值级归一对负数照常放行、由调用点
    各自 clamp；本函数 ``min_value`` 缺省时对负数按非法处置（WARNING 留痕回
    缺省），边界口径不再靠注释互引维护。

    归一口径：
    - None 判空回缺省而非 ``or`` 兜底（合法配置 0 不被吞成缺省，
      c54ffbef69c5）；
    - bool 显式拒绝（裸 ``int()`` 把 true/false 截成 1/0 静默生效，
      637ed7beaee1）；整值浮点按整数接受、非整值浮点拒绝（裸 ``int()``
      截断静默采信，4b349f62101e/b5544dd00582）；其余值按
      ``int(str(value).strip())`` 解析、解析失败拒绝——拒绝一律 WARNING
      留痕回缺省（logger 由调用方 getattr 守卫传入，兼容仅注入
      _get_config 的测试替身）；
    - 下限策略：``min_value`` 非 None → 归一结果（含缺省路径）统一
      ``max(result, min_value)`` 收敛（熔断阈值 ``min_value=1``，负数/0 配置无意义）；
      ``min_value`` 为 None → 负数按非法 WARNING 留痕回缺省（重试上限
      0=不自动重试为合法语义，负值无意义，此前被静默采信）。
    - 上界策略：归一结果超 ``_INT_CONFIG_UPPER_BOUND``（10**6）按非法
      WARNING 留痕回缺省（244132a988de，口径与负值分支并列声明）——
      巨型值使保护界限失效（熔断阈值/重试上限永不触发），不静默采信。

    永不抛异常（两读取器消费点全在失败收尾链）。归一规则调整只改此处。
    """
    default = int(default)
    reason = ""
    if value is None:
        normalized = default
    elif isinstance(value, bool):
        reason = "布尔不合法"
    elif isinstance(value, int):
        normalized = value
    elif isinstance(value, float):
        # 小数拒绝——int() 截断会静默改写配置语义（item 4b349f62101e）。
        if value.is_integer():
            normalized = int(value)
        else:
            reason = "小数不合法"
    else:
        try:
            normalized = int(str(value).strip())
        except (TypeError, ValueError):
            reason = "非数字不合法"
    if reason:
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（应为整数，{reason}）: {value!r}，"
                f"回退缺省 {default}",
            )
        # 非法早退同收敛下限（e5b61222566f：docstring 声明「含缺省路径统一
        # max(result, min_value)」，早退路径此前未经下限）。
        return default if min_value is None else max(default, min_value)
    if normalized > _INT_CONFIG_UPPER_BOUND:
        # 上界守卫（244132a988de，与负值分支并列）：原生 int 与
        # int(str(...)) 分支对任意大小整数照常采信，巨型值使熔断/冻结
        # 转人工保护界限实质失效，按非法留痕回缺省。
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（超出合理上界 {_INT_CONFIG_UPPER_BOUND}）: "
                f"{value!r}，回退缺省 {default}",
            )
        # 上界早退同收敛下限（e5b61222566f，与非法早退分支同口径）。
        return default if min_value is None else max(default, min_value)
    if min_value is not None:
        # 下限保护：min_value 策略由调用方表达，负数/超下限配置收敛到下限。
        return max(normalized, min_value)
    if normalized < 0:
        # 负数边界单点收口（2f29faa4e7a8）：无下限策略的键对负数不静默
        # 采信（如 max_retries=-1 使首次失败即冻结转人工），留痕回缺省。
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（应为整数，负值不合法）: {value!r}，"
                f"回退缺省 {default}",
            )
        return default
    return normalized


def _merge_breaker_threshold(pm) -> int:
    """``agents.merge_breaker_threshold`` 读取与归一（单一落点）。

    ``_get_config`` 读取（异常按 None 降级——消费点同在失败收尾链，异常
    会打断 update_spec/熔断/fallback 收尾，不外溢；``_get_config`` 现为
    ConfigLoader.get 内存读、实际外溢面窄，但异常面非契约，不据此收窄
    防御，a8c4f9dfc7a0/50bc7b7d8e07）后交 ``_normalize_int_config_value``
    单点归一：拒绝值回退缺省 2，下限策略 ``min_value=1``（负数/0 配置对熔断
    阈值无意义，收敛到 1）。

    queue.py ``_handle_merge_back_real_failure`` 与 fast_track 同键读取点
    经模块顶部导入本读取器（bba1be087ad5 收敛三处复制），三处调用点同源；
    归一规则调整只改共享归一函数，不再多处分写（2f29faa4e7a8）。
    """
    try:
        cfg_threshold = pm._get_config("agents.merge_breaker_threshold", 2)
    except Exception:  # noqa: BLE001 —— 与 _max_retries 同族同宽（失败收尾链防御，回退缺省不抛穿）
        cfg_threshold = None
    # [fenix-ignore:e2ec7ebc8aed] 清单快照过期：布尔/小数拒绝已落地（原 isinstance 守卫，自 2f29faa4e7a8 起收敛进共享归一 _normalize_int_config_value），与 config.get_admin_config 同口径。
    return _normalize_int_config_value(
        cfg_threshold,
        "agents.merge_breaker_threshold",
        2,
        getattr(pm, "logger", None),
        min_value=1,
    )


def _max_retries(pm) -> int:
    """``agents.max_retries`` 读取与归一（三条车道单一落点）。

    ``_get_config`` 读取（异常按 None 降级——消费点全在失败收尾链，异常
    会打断 update_spec/冻结收尾，不外溢，74317ab4a77a）后交
    ``_normalize_int_config_value`` 单点归一：bool/小数/非数字/负值一律
    WARNING 留痕回缺省 3；**无下限**——0 的语义以 fast_track 既有注释为
    准（0=不自动重试为合法语义，首次失败即冻结转人工），``max(..., 1)``
    会违背之，故 ``min_value`` 不传、负值按非法回退缺省（此前负数被静默采信、
    无留痕，2f29faa4e7a8 边界口径单点收口）。

    queue/fast_track 经模块顶部导入本读取器（8b26fd7980ce 收敛三车道
    同键跨车道下限语义分裂），归一规则调整只改共享归一函数。
    """
    try:
        cfg_max_r = pm._get_config("agents.max_retries", 3)
    except Exception:  # noqa: BLE001 —— 失败收尾链防御，回退缺省不抛穿
        cfg_max_r = None
    return _normalize_int_config_value(
        cfg_max_r, "agents.max_retries", 3, getattr(pm, "logger", None)
    )


def _read_repair_round(pm, spec_name) -> int | None:
    """读取 spec 的 ``_repair_round`` 轮次记账并归一（单一落点）。

    code-review item b908297584cb：``read_one`` 容错 + ``int(...) or 0`` 归一
    + WARNING 留痕的同构块曾在本文件三处复制（``_should_enter_repair`` /
    ``_dispatch_repair_lane`` / ``_repair_conflict_summary``），归一规则调整
    需同步改三处，任一处漂移即 repair 轮次上限判定、派发兜底与 prompt 冲突
    摘要各持不同轮次视图——收编于此，对齐 queue.py ``_parse_int_field``
    （queue.py 单一落点先例）确立的方向。

    统一口径（历史三处差异一并收口，先例引用：
    34f9abe6a1c4 / c878d3945dbe）：``except Exception`` 宽口径——read_one
    底层是状态文件 IO（flock+read），瞬时 OSError 与脏值解析失败同按
    「读取失败」处置，不外溢（窄口径会让 IO 异常外溢放大为 fallback 全新
    重派）；读取失败 WARNING 留痕（logger 取 getattr 守卫，兼容仅注入
    state_machine 的测试替身）。归一规则调整只改此处。

    失败形态区分（code-review item 0b2ea3802e98）：读取/解析失败返回
    ``None``（预算不可校验），字段缺席/值为 0 返回 ``0``（未开轮）——两者
    不再合并降级为 0：轮次预算闸门（``_should_enter_repair`` /
    ``_dispatch_repair_lane``）对 None 拒绝派发 repair、转 fallback（有
    界：_retry_count 记账 + max_retries 冻结转人工），避免 STATE 持续读
    失败下恒按 0 轮放行、repair 轮次预算永不执行；prompt 冲突摘要
    （``_repair_conflict_summary``）为信息性字段，None 按 0 展示。

    Args:
        pm: 宿主 PM/Dispatcher 实例（state_machine + logger 经属性链访问）。
        spec_name: spec 名称。

    Returns: 归一后的 int 轮次；字段缺席/值为 0 回 0；读取/解析失败回
        ``None``（不抛异常）。
    """
    try:
        return int(
            (pm.state_machine.read_one(spec_name) or {}).get("_repair_round", 0) or 0
        )
    except Exception as e:  # noqa: BLE001 —— read_one 底层是状态文件 IO（flock+read），瞬时 OSError 等与解析失败同按「读取失败」（None）降级，不外溢
        logger = getattr(pm, "logger", None)
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"读取 '{spec_name}' 的 _repair_round 失败，返回 None"
                f"（轮次预算不可校验）: {type(e).__name__}: {e}",
            )
        return None


class PRepairLaneMixin:
    """P merge-back 修复车道（design D1 表 B P 组）。"""

    def _direct_rehearsed_to_repair(
        self, spec_name: str, merge_info, branch: str, merge_error: str
    ) -> None:
        """预演语义冲突直通 repair（add-merge-tree-rehearsal D2/D5）。

        implementer 与 fast-track 失败分支共用：merge-tree 预演已在主树零污染点
        检出语义冲突（``rehearsed=True``）——真合并从未发生，``_merge_fp``/
        ``_merge_streak`` 记账与 ready 降级在此路径均无意义（fp 熔断的职责——
        阻断「根因不消除→整轮重跑→再败」循环——由 repair 轮次上限承接）。
        spec 保持 in-flight，repair agent 在实现分支内把 main 合入解决冲突。

        轮次兜底（D5）：``_should_enter_repair`` 拒绝（已 blocked / ``_repair_round``
        超限）时回退现行 fallback 重派路径（prompt 注入冲突上下文），不产生无限
        repair 循环；repair 后 re-merge 失败链仍走既有 fp 熔断（本方法不动熔断语义）。
        """
        # 配置侧 int() 归一（code-review item a8c4f9dfc7a0，对齐 fast_track
        # 同键 74317ab4a77a 治理）：字符串/null 配置裸用于熔断比较抛
        # TypeError，被 worker 外层兜底放大成派发回滚——非法值回退缺省。
        # 归一规则单一落点（code-review item bba1be087ad5）：见模块级
        # _merge_breaker_threshold。
        breaker_threshold = _merge_breaker_threshold(self._pm)
        if self._pm._should_enter_repair(spec_name, merge_info, 0, breaker_threshold):
            # conflict_paths 统一 getattr 守卫（code-review item c1e84fcc2afd）：
            # merge_info 非 MergeConflictInfo 形态（测试替身/未来重构）时
            # 不因裸取属性抛 AttributeError 中断直通 repair 分支。
            conflict_paths = list(getattr(merge_info, "conflict_paths", []) or [])
            # 主树在飞修订根因透传（evo-inflight-spec-amendment-watch 1.3）：
            # merge-back 侧检出 spec/changes/<spec>/ 的主树已提交修订时，
            # merge_info.amended_inflight 携带修订提交短哈希列表——随 merge_info
            # 经 _dispatch_repair_lane → _run_repair_worker →
            # _repair_conflict_summary 下行进 repair prompt（「主树在飞修订根因」
            # 段），repair 直接带根因，消除考古成本。同款 getattr 守卫：旧形态
            # merge_info（测试替身/无字段）按未命中处理。
            amended = list(getattr(merge_info, "amended_inflight", []) or [])
            root_note = (
                f"，含主树在飞修订 {len(amended)} commit(s) {amended}"
                f"（根因随上下文透传 repair prompt）"
                if amended
                else ""
            )
            self._pm.logger.info(
                "pm_engine",
                f"预演检出语义冲突直通 repair '{spec_name}'："
                f"{len(conflict_paths)} path(s) "
                f"{conflict_paths} — 主树零污染，"
                f"不经 fp 记账（rehearsed）{root_note}",
            )
            self._pm._dispatch_repair_lane(spec_name, merge_info, branch)
        else:
            self._pm.logger.info(
                "pm_engine",
                f"预演检出语义冲突但 repair 不可用 '{spec_name}'"
                f"（轮次超限/已 blocked）— 回退 fallback 重派（rehearsed，"
                f"prompt 注入冲突上下文）",
            )
            # code-review item eeb49d9c68dd：此分支 repair 被拒（轮次超限/已
            # blocked），从未派发 repair agent——merge_error 须落 merge_error
            # 形参，repair_error 只写「repair 不可用」事实，避免 STATE error
            # 被误标为 repair 失败误导排障。
            self._fallback_after_repair(
                spec_name,
                branch,
                repair_error="预演检出语义冲突且 repair 不可用",
                merge_error=merge_error,
            )

    def _should_enter_repair(
        self, spec_name: str, merge_info, streak: int, breaker_threshold: int
    ) -> bool:
        """merge-back 失败后是否进入 repair 通道（语义冲突 + 熔断未触发 + 未超轮次）。

        判定依据（spec-mergeback-inplace-repair）：
        - merge_info 携带结构化冲突分类（D1）；
        - 全部冲突路径均为构建产物且自愈成功时（success=True）不会走到这里——
          调用方仅在 ``not merge_ok`` 分支内调用；
        - 冲突含语义文件（has_semantic_conflict）→ 产物/ignored-DU 自愈均不适用；
        - 熔断未触发（streak < threshold）：blocked spec 不再派发 repair；
        - 同一失败链内 repair 未超轮次（_repair_round < MAX_REPAIR_ROUNDS_PER_FAILURE）。
        """
        # 语义冲突判据（code-review item ea9b5b370bcf）：旧注释声称「兼容
        # (bool, str) 元组调用」，但 getattr(tuple, "has_semantic_conflict", False)
        # 恒为 False——元组入参会无条件禁用 repair（静默落 fallback），该兼容
        # 声明从未成立、且会误导后续调用方。此处删除误导性声明，如实说明：仅
        # 具 has_semantic_conflict 属性的 MergeConflictInfo 才进入 repair 通道。
        info_has_semantic = bool(getattr(merge_info, "has_semantic_conflict", False))
        if not info_has_semantic:
            return False
        try:
            spec_entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— read_one 底层是状态文件 IO（flock+read），瞬时 OSError 等与解析失败同按空表降级；降级后果是 blocked 检查被跳过（已 blocked spec 仍可能被判可 repair），WARNING 留痕对齐 L305 同型处置（code-review item 33e082578fee）
            self._pm.logger.warning(
                "pm_engine",
                f"读取 '{spec_name}' 状态失败，repair 入口 blocked 检查按空表降级: "
                f"{type(e).__name__}: {e}",
            )
            spec_entry = {}
        if spec_entry.get("status") == "blocked":
            return False
        if streak >= breaker_threshold:
            return False
        # 轮次读取与归一收编模块级 _read_repair_round 单一落点（code-review
        # item b908297584cb）：此前为窄口径 TypeError/ValueError 且不 WARNING
        # 的独立复制块，read_one 容错与归一规则已由读取器统一承载。读取失败
        # （None）不得按 0 轮放行（code-review item 0b2ea3802e98）：拒绝进入
        # repair、走 fallback（_retry_count 记账 + max_retries 冻结转人工，
        # 有界），避免 STATE 持续读失败下轮次预算永不执行。
        repair_round = _read_repair_round(self._pm, spec_name)
        if repair_round is None:
            return False
        return repair_round < MAX_REPAIR_ROUNDS_PER_FAILURE

    def _dispatch_repair_lane(
        self, spec_name: str, merge_info, branch: str,
        streak: int = 0, chained_handoff: bool = False,
    ) -> bool:
        """进入 repair 通道：三态解析载体 → 认领现场 → 派发 repair worker。

        返回值（code-review item ec22643fa99a 锁移交标记）：True 表示已认领
        现场并启动新一轮 repair worker（``{spec}:repair`` 锁已移交给新
        worker）；False 表示未派发（冷却/在飞重复派发/超限/载体缺失/线程
        启动失败等早退路径，均未重新认领锁，上一轮 worker 可安全释放自己
        那轮的锁）。

        chained_handoff（code-review item d465bc691ffe）：True 表示本调用
        来自上一轮 repair worker 内的续链派发（``_handle_remerge_failure``，
        ec22643fa99a 锁移交设计）——此刻 ``{spec}:repair`` 锁仍由上一轮认领
        持有，属设计内顺序移交而非并发重复派发，在飞守卫对此放行；缺省
        False 时在飞守卫生效（锁在册即拒绝派发，交周期消费者/stuck 通道
        接手）。

        载体三态（design D3，以 git 事实为判定基准）：
        (a) 原 worktree 存在 → 原地进入（保留 node_modules/构建缓存）；
        (b) worktree 已清但分支存在 → 换壳：在分支上新建 worktree；
        (c) 分支不存在 → 回退 fallback 全新重派（prompt 注入 merge 失败上下文）。

        轮次控制（D5/D6）：``_repair_round`` 在派发前递增并持久化；本方法作为
        兜底在此**再次**校验轮次上限（code-review item 2a26974066a9：docstring
        旧称「超限不派发…此处兜底回退」，但旧实现无条件递增派发，任何绕过
        ``_should_enter_repair`` 的直呼调用都可超预算）。超限 → 回退 fallback
        全新重派，不再发起 repair 轮。
        """
        wm = self._pm.agent_runner.worktree_manager
        # cli-retry-backoff 2.2：秒挂冷却期内不派发 repair（repair agent 同样会秒挂）。
        # spec 保持原状，冷却到期由恢复定时器 / full_scan 重新唤起实现派发。
        if self._pm._instant_fail_cooled(spec_name):
            # code-review item b3fcf2d80bdf：留痕从 DEBUG 升 INFO（spec 名 +
            # 剩余冷却秒数），对齐 queue.py 同族闸门（evo-add-instant-fail-
            # cooldown-full-lane-gate 1.2 / item 38e3e0158227）——生产日志
            # 全库 0 条 DEBUG，冷却命中时 spec 滞留 implementing（既无
            # repair run 也无 fallback 重派），该停摆形态在生产日志同样
            # 不可见，只能靠行为反推。
            remaining = max(
                0,
                int(round(
                    self._pm._instant_fail_cooldown_until(spec_name)
                    - time.monotonic()
                )),
            )
            self._pm.logger.info(
                "pm_engine",
                f"秒挂冷却中，跳过 repair 派发 '{spec_name}'"
                f"（剩余 {remaining}s，到期自动重判）",
            )
            self._schedule_instant_fail_recovery(spec_name)
            return False
        # evo-sigterm-source-tracking-cooldown：信号死法冷却期内不派发 repair。
        # 与秒挂冷却并存：两条通道各自排程恢复，取更晚的冷却截止生效。
        if self._pm._signal_kill_cooled(spec_name):
            # 同上（item b3fcf2d80bdf）：留痕升 INFO，同函数内两道同构冷却
            # 闸门观测口径须一致（queue.py item 38e3e0158227 同理由）。
            remaining = max(
                0,
                int(round(
                    self._pm._signal_kill_cooldown_until(spec_name)
                    - time.monotonic()
                )),
            )
            self._pm.logger.info(
                "pm_engine",
                f"信号死法冷却中，跳过 repair 派发 '{spec_name}'"
                f"（剩余 {remaining}s，到期自动重判）",
            )
            self._schedule_signal_kill_recovery(spec_name)
            return False
        # 轮次读取与归一收编模块级 _read_repair_round 单一落点（code-review
        # item b908297584cb；read_one 宽口径容错先例 34f9abe6a1c4：窄口径使
        # IO 异常外溢放大为 fallback 全新重派）。读取失败（None）不按 0 轮
        # 放行（code-review item 0b2ea3802e98）：预算不可校验即拒绝本轮
        # repair，兜底回退 fallback（有界）。
        repair_round = _read_repair_round(self._pm, spec_name)
        if repair_round is None:
            self._pm.logger.warning(
                "pm_engine",
                f"repair 轮次读取失败（预算不可校验）'{spec_name}' — "
                f"拒绝派发 repair，兜底回退 fallback 全新重派",
            )
            self._fallback_after_repair(
                spec_name,
                branch,
                repair_error="repair 轮次读取失败，无法校验轮次预算",
                merge_error=getattr(merge_info, "error", "") or "",
            )
            return False
        # 在飞守卫（code-review item d465bc691ffe）：同一 spec 已有在飞 repair
        # worker（_claim_repair_site 认领的 {spec}:repair 锁仍在册）时拒绝重复
        # 派发。_claim_repair_site docstring 声称该锁「防 repair 进行中重复派
        # 发」，但派发侧此前不消费该锁：merge-only Timer 链与 WIP 周期消费者
        # 双驱动对同一 spec 近同时失败处置时，两路先后过轮次闸门（第一路派发
        # 已把 _repair_round 置 N 且 spec 仍 implementing，第二路读 N<上限仍
        # 过闸）会在同一 worktree/分支上派出并发 repair worker（LLM agent 并
        # 发改同一工作树 + 双份预算消耗，且 A 在飞期间另一路 merge-back 会对
        # 半成品分支提前发起合并），轮次上限与该锁均拦不住此窗口。查锁读取
        # 形态与认领侧同款（hasattr 守卫，bbb27ecdff1e/f916e16d044f 先例），
        # 命中即 WARNING 留痕并按未派发返回 False；查-注册（下方
        # _claim_repair_site）之间的 TOCTOU 与既有实现同水位，不引入新锁原
        # 语。链式续链经 chained_handoff=True 豁免（见 docstring）。
        if not chained_handoff and (
            hasattr(wm, "_spec_locks")
            and f"{spec_name}:repair" in wm._spec_locks
        ):
            self._pm.logger.warning(
                "pm_engine",
                f"repair 已在飞 '{spec_name}'（{spec_name}:repair 锁在册）— "
                f"拒绝重复派发，交周期消费者/stuck 通道接手",
            )
            return False
        # 兜底轮次上限（code-review item 2a26974066a9）：正常路径由
        # _should_enter_repair 前置拦截；此处防御直呼/旁路调用不得超预算。
        if repair_round >= MAX_REPAIR_ROUNDS_PER_FAILURE:
            self._pm.logger.warning(
                "pm_engine",
                f"repair 轮次已达上限（{repair_round}/{MAX_REPAIR_ROUNDS_PER_FAILURE}）"
                f"'{spec_name}' — 兜底回退 fallback 全新重派",
            )
            # code-review item 8e379d862123：从未派发本轮 repair——merge 错误
            # 须落 merge_error 形参，repair_error 只写「轮次超限」事实，避免
            # STATE error 被误标为 repair 失败、真实 merge 上下文被占位符替换。
            self._fallback_after_repair(
                spec_name,
                branch,
                repair_error="repair 轮次超限",
                merge_error=getattr(merge_info, "error", "") or "",
            )
            return False
        # 分支消亡 → fallback（三态 (c)）
        if not branch or not wm.branch_exists(branch):
            self._pm.logger.warning(
                "pm_engine",
                f"repair 载体分支 '{branch}' 不存在 — 回退 fallback 全新重派",
            )
            # code-review item 46859c50e0a5：此分支 repair agent 从未派发
            # （载体解析即失败）——merge 错误须落 merge_error 形参，
            # repair_error 只写「载体不存在」事实，避免 STATE error 被误标
            # 为 repair 失败、真实 merge 上下文被占位符替换。
            self._fallback_after_repair(
                spec_name,
                None,
                repair_error="repair 载体分支不存在",
                merge_error=getattr(merge_info, "error", "") or "",
            )
            return False
        # 三态解析：原地 / 换壳
        wt_path, resolved_branch = wm.resolve_repair_site(spec_name, branch)
        if wt_path is None:
            self._pm.logger.warning(
                "pm_engine",
                f"repair 载体解析失败（分支 '{branch}' 不可用）— 回退 fallback",
            )
            # code-review item 46859c50e0a5：同上，repair agent 从未派发——
            # merge 错误落 merge_error 形参，repair_error 只写事实文案。
            self._fallback_after_repair(
                spec_name,
                branch,
                repair_error="repair 载体解析失败",
                merge_error=getattr(merge_info, "error", "") or "",
            )
            return False
        # 认领现场（D4）：_legacy take 摘出 + _spec_locks 注册，防 sweeper 宽限期回收
        # code-review item 94d6ad914d0b：认领先于线程启动，先留存认领前 legacy
        # 记录——Thread 启动失败回滚时按原记录恢复（claim_legacy_for_repair
        # 摘出即不还）。
        legacy_rec = None
        if hasattr(wm, "_legacy"):
            legacy_rec = wm._legacy.get(spec_name)
        self._pm._claim_repair_site(spec_name, wt_path, resolved_branch)
        # 轮次递增（D5/D6）：repair 轮计入该 spec 的实现预算（token 记名下）；
        # 连续计数 _merge_fp/_merge_streak 不被 repair 轮清零（熔断协同）。
        round_no = repair_round + 1
        # ── 基准 tip 记录（fix-repair-commit-enforcement D2）─────────────
        # repair 派发前记录分支 tip，repair 后 worker 复核「tip 是否前进」。
        # 与 _repair_round 同处一次 update_spec 落盘，
        # 语义一致（统一 repair 轮次元数据）。
        # code-review item 5859406dd4b6：此处已认领现场（{spec}:repair 锁 +
        # legacy 摘除）而 _repair_round 尚未持久化，裸调一旦抛错会越过后方
        # 线程启动失败的局部回滚逃逸到调用方，认领残留无任何回滚。对齐同
        # 文件 _check_repair_commit_facts 的 branch_tip 既有守卫形态：失败
        # 降级 base_tip=None（复核对基准缺失本就跳过 tip 前进校验，保守
        # 放行）——不做认领回滚再 fallback（改动面更大，且降级语义即既有
        # 设计），仅消除逃逸窗口。
        try:
            base_tip = wm.branch_tip(resolved_branch)
        except Exception as e:
            base_tip = None
            self._pm.logger.warning(
                "pm_engine",
                f"repair 基准 tip 查询失败 '{spec_name}'"
                f"（按基准缺失降级，跳过 tip 前进校验）: {e}",
            )
        try:
            self._pm.state_machine.update_spec(
                spec_name,
                {
                    "_repair_round": round_no,
                    # 有界截断（code-review item adde84b5f8bf，对齐 queue.py
                    # _clip_failure_text 0ffcb8c1c584 口径）：error 在契约外
                    # 形态可为任意长 repr，STATE 字段落盘前统一截断防单条
                    # 膨胀拖累 read_all；读侧仅清零消费，无全文比较面。
                    "_repair_merge_error": str(getattr(merge_info, "error", "") or "")[:600],
                    "_repair_base_tip": base_tip,
                    # 进入下一轮 repair：上一轮若曾写入「待 re-merge」标记则一并清除
                    # （fix-recovery-branch-anchor D3 清除点 2/4）。
                    "_repair_awaiting_remerge": False,
                },
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"repair 轮次计数回写失败 '{spec_name}'（非阻塞）: {e}",
            )
        # 常规进入属预期运维事件，INFO 口径（code-review item 9277ecde8a06）：
        # 与 _direct_rehearsed_to_repair 等同族车道入口一致；WARNING 告警语义
        # 留给轮次超限兜底回退（上方 MAX_REPAIR_ROUNDS_PER_FAILURE 分支）。
        self._pm.logger.info(
            "pm_engine",
            f"进入 repair 通道 '{spec_name}'（第 {round_no}/{MAX_REPAIR_ROUNDS_PER_FAILURE} 轮，"
            f"merge 失败 streak={streak}） worktree={wt_path} branch={resolved_branch}",
        )
        # code-review item 94d6ad914d0b：认领（{spec}:repair 锁 + legacy 认领
        # 摘除 + _repair_round 递增）已先于线程启动落位，Thread 构造/start 失败
        # （如环境性 RuntimeError can't start new thread）时 worker 的 finally
        # 永不执行，认领即悬置——对齐 ocr 车道守卫形态（queue.py，code-review
        # item b52d9c1760b6）：捕获失败、回滚本轮认领后按未派发语义返回 False。
        try:
            t = threading.Thread(
                target=self._pm._run_repair_worker,
                args=(spec_name, wt_path, resolved_branch, merge_info),
                daemon=True,
                name=f"fenix-repair-{spec_name}",
            )
            t.start()
        except Exception as e:  # noqa: BLE001 — 环境性启动失败按「未派发」处置
            # 回滚顺序对齐 _claim_repair_site 的登记项：{spec}:repair 锁
            # 摘除 → legacy 认领恢复 → _repair_round 记账回退。
            # _wt_branches 无需回退——该映射在三态解析（resolve_repair_site）
            # 时已登记，认领处为幂等重写。
            # 摘锁统一走 release_spec_lock（code-review item c0bb09091415，
            # 与 cleanup finally 同纪律）：同步失效 _proc_scan_cache，防缓存
            # 窗口内派发闸门读到陈旧存活结论。
            if hasattr(wm, "release_spec_lock"):
                wm.release_spec_lock(spec_name, "repair")
            if legacy_rec is not None and hasattr(wm, "_legacy"):
                wm._legacy[spec_name] = legacy_rec
            try:
                self._pm.state_machine.update_spec(
                    spec_name, {"_repair_round": repair_round}
                )
            except Exception as e2:  # noqa: BLE001 — 记账回退失败仅留痕
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 轮次记账回退失败 '{spec_name}'（非阻塞）: {e2}",
                )
            self._pm.logger.warning(
                "pm_engine",
                f"repair 线程启动失败 '{spec_name}'（已回滚本轮认领，"
                f"按未派发处置）: {type(e).__name__}: {e}",
            )
            # code-review item 641365358807：回滚后补恢复安排（与超限/载体缺失
            # 早退路径同款 fallback 重派）——本方法四个调用点均不消费 False
            # 返回值安排重派，原行为 spec 悬置 implementing 且无活跃 run，只能
            # 等 admin_monitor stuck 阈值唤起人工。_repair_round 已在上方回退
            # 至派发前值，此处由 fallback 收尾统一归零。
            self._fallback_after_repair(
                spec_name,
                resolved_branch,
                repair_error=f"repair 线程启动失败（{type(e).__name__}）",
                merge_error=getattr(merge_info, "error", "") or "",
            )
            return False
        # 锁已移交给新 worker（code-review item ec22643fa99a）：此后调用方的
        # finally 不得再 discard 同名锁。
        return True

    def _claim_repair_site(self, spec_name: str, wt_path, branch: str) -> None:
        """认领 repair 现场（add-merge-back-repair-lane D4）。

        与 fast-track 复用同款 take 动作：认领时从 ``_legacy`` 摘出（防 sweeper
        宽限期按孤儿回收正在使用的现场）；在 ``_spec_locks`` 注册 repair 锁
        （防 repair 进行中重复派发）。worktree 已在三态解析时登记进活动集
        （``_active_worktrees``/``_wt_branches``），sweeper 不再豁免该目录。

        私有属性访问一致容错（code-review item bbb27ecdff1e / f916e16d044f）：
        ``_legacy``/``_spec_locks``/``_wt_branches`` 均经 ``hasattr`` 守卫——
        旧实现只守卫前两者，``_wt_branches`` 裸写；一旦 worktree_manager 实现
        变更或测试替身缺该属性，会在 ``claim_legacy_for_repair`` 已改写
        ``_legacy``（现场半认领）之后抛 AttributeError，留下不一致状态。
        """
        wm = self._pm.agent_runner.worktree_manager
        # 认领即摘出登记表（与 fast-track `_take_reusable_worktree` 同款 take）
        if hasattr(wm, "claim_legacy_for_repair"):
            wm.claim_legacy_for_repair(spec_name)
        elif spec_name in getattr(wm, "_legacy", {}):  # 兜底：直接摘出
            wm._legacy.pop(spec_name, None)
        if hasattr(wm, "_spec_locks"):
            wm._spec_locks.add(f"{spec_name}:repair")
            # 锁龄同步登记（code-review item 8e277da0e9a4，与
            # create/_register_spec_locks 同款）：repair 键缺 _lock_since 时
            # _release_spec_locks_core 的缺龄守卫（98ad40e18a38）保守跳过、
            # cleanup finally 的 wt_own_lock 也不认 repair 载体——worker 异常
            # 终止未走直摘点即成死锁，陈锁链路摘锁落空、still_registered
            # 复查命中，派发闸门在本进程生命周期内恒视为忙直至 daemon 重启。
            # 补写后死锁按龄正常放行回收，判定链期间并发重认领的同名新锁
            # 仍受 not_after 守卫保护；直摘点（Thread 启动失败回滚 /
            # worker finally）已统一走 release_spec_lock（c0bb09091415），
            # _lock_since 随摘同步清理，无龄表泄漏。
            if hasattr(wm, "_lock_since"):
                wm._lock_since[f"{spec_name}:repair"] = time.time()
        if branch and hasattr(wm, "_wt_branches"):
            wm._wt_branches[str(wt_path)] = branch

    def _repair_closeout_updates(self, r, branch: str) -> dict:
        """repair 链收口字段表（单一落点，成功尾段与异常恢复尾段共用）。

        两处尾段此前各持一份同构 update_spec 字面量、仅靠注释人工约束同步
        （code-review item 09afd3293531）：后补字段（如 _repair_base_tip）
        漏改一侧即异常恢复路径与正常收尾状态分叉（残留 stale 计数或锚点）。
        收敛为单一构造点，与「写语义单点维护」纪律
        （state_machine._apply_updates_entry 范式）对齐。

        形参只保留函数体实际消费的 ``r`` 与 ``branch``（code-review item
        94d3c5781238：原 ``spec_name`` 形参全程零引用，按「形参不落即删」
        纪律删除——字段表不按 spec 维度差异化构造）。
        """
        return {
            "implementer_run": getattr(r, "run_id", None) or None,
            "branch": branch,
            "error": None,
            "_retry_count": 0,
            "_merge_fp": None,
            "_merge_streak": 0,
            "_repair_round": 0,
            "_repair_merge_error": None,
            # repair 链成功收口：基准 tip 随 _repair_round 一并清零
            # （fix-repair-commit-enforcement 1.4），避免 stale 基准残留。
            "_repair_base_tip": None,
            "_repair_awaiting_remerge": False,
            **self._pm._clear_dispatch_conflict(),
        }

    def _snapshot_impl_result_from_shared(self, spec_name: str, warn_prefix: str) -> None:
        """repair 链成功收口共用段：共享 impl 结果快照落盘 + 共享结果文件清理。

        对齐 fast_track._fast_track_snapshot_and_cleanup 收口口径（code-review
        item 3a32854f071f）：fast-track merge 失败进入 defer/repair 链后，链路
        （repair run 常达十分钟级）期间主树共享 ``.fenix/.fenix-run-result.json``
        可被其它 spec 的成功 run 覆盖——链成功收口不落 per-spec 快照时，
        verified→done 门禁 ``_task_completion_blocker`` 读不到证据走规则 3
        fail-closed 误拦「run 证据缺失」（2026-09-10 add-planready-artifact-gate
        同型事故经 repair 链复活，spec 滞留 verified 需人工解锁）。

        与 fast-track 版的差异仅在证据来源：repair agent 自身结果写在 worktree
        侧（worker 派发前 unlink 的 ``.fenix-run-result.json``），门禁要的
        implementer 结果在主树共享文件——故此处先读共享文件、stamp 严格匹配
        本 spec 才经 ``_write_impl_result_snapshot`` 落 per-spec 快照（不匹配
        = 已被其它 spec 覆盖，宁缺勿错：误快照会把他 spec 证据钉成本 spec
        门禁证据，缺失面由门禁 fail-closed 兜底）；随后
        ``_cleanup_shared_result_file`` 清理共享文件（helper 内部自带同款
        stamp 严格校验与 TOCTOU 复核，非本 spec 不动），无快照可落时同样
        安全空转。两段均失败仅 WARNING 不阻塞（fail-open）。
        """
        data = None
        try:
            shared = self._pm.project_root / ".fenix" / ".fenix-run-result.json"
            if shared.exists():
                loaded = json.loads(shared.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("spec") == spec_name:
                    data = loaded
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
            # 损坏/不可读共享文件：不快照（读取侧 fail-closed 兜底拒绝），不放大
            data = None
        if data is not None:
            try:
                self._pm._write_impl_result_snapshot(spec_name, data)
            except Exception as e:  # noqa: BLE001 —— 快照失败不放大收口
                self._pm.logger.warning(
                    "pm_engine",
                    f"{warn_prefix} impl-result 快照写入失败 '{spec_name}'"
                    f"（非阻塞）: {type(e).__name__}: {e}",
                )
        # 清理独立于快照：helper 自带 stamp 严格校验（非本 spec 不动）+ 摘除后
        # 复核（TOCTOU），失败仅 WARNING 非阻塞（对齐 fast_track 5a3353e789bf
        # 同款包裹口径：其 except 面不覆盖 UnicodeDecodeError，此处外层再兜）。
        try:
            self._pm._cleanup_shared_result_file(spec_name)
        except Exception as e:  # noqa: BLE001 —— 清理失败不放大收口
            self._pm.logger.warning(
                "pm_engine",
                f"{warn_prefix} 共享结果文件清理失败 '{spec_name}'（非阻塞，"
                f"残留由 stamp 严格校验兜底）: {type(e).__name__}: {e}",
            )

    def _run_repair_worker(self, spec_name: str, wt_path, branch: str, merge_info) -> None:
        """repair worker：派发 repair agent → re-merge-back → 状态推进。

        在守护线程内同步执行（与 implementer worker 同线程语义）。repair agent
        在实现分支一侧把 main 合入分支并解决冲突、commit；成功后框架对该分支
        重新执行 merge-back（分支已含 main 历史应快速前进）。

        熔断协同（D6）：re-merge-back 再失败时 ``_merge_fp``/``_merge_streak``
        连续累计（repair 轮不清零）；blocked 后不再派发 repair。
        """
        # 锁移交标记（code-review item ec22643fa99a）：True 表示 re-merge 失败后
        # 已链式派发下一轮 repair、其锁由新轮 _claim_repair_site 重新认领——
        # 本 worker 的 finally 只释放自己这轮的锁，不得摘掉新轮的锁。
        lock_handed_off = False
        # code-review item cdeef106ca5b：worktree_manager 取用纳入 try 全覆盖
        # （对齐同族 worker 先例：queue.py _run_agent_worker 方法体首行即 try，
        # finally 全覆盖）——父线程 _dispatch_repair_lane 的认领（{spec}:repair
        # 锁 + legacy 摘除 + _repair_round 递增）先于本线程启动已落位，属性链
        # 访问若在 try 外抛错（agent_runner 替身缺属性、实例结构异常等），
        # worker 以 traceback 收场而 finally 永不执行，认领即悬置。None 初值
        # 保证取用失败时 finally 的 hasattr 守卫可安全跳过（替身容错同口径）。
        wm = None
        try:
            wm = self._pm.agent_runner.worktree_manager
            repair_ok = False
            repair_error = ""
            r = None
            try:
                # code-review item a1563e2bce84：派发前清除上一轮结果文件
                # （陈旧结果防护，对齐 dispute-judge 路径 runner.py 的派发前
                # unlink 先例）：结果文件按 worktree 根固定路径跨轮复用且内容
                # 不带 run id，原地 repair 复用实现 worktree 时，上一轮实现
                # run 遗留的 status=error 结果文件若未被本轮 repair agent
                # 覆写，读取侧（下方）会把陈旧失败误判为本轮 repair 失败、
                # 触发多余的 fallback 全新重派。派发前 unlink 使「本轮未写 =
                # 文件不存在」；换壳全新 worktree 下文件本不存在，删除幂等。
                # 删除失败不阻断派发。
                try:
                    (Path(wt_path) / ".fenix-run-result.json").unlink(missing_ok=True)
                except OSError as e:
                    # code-review item fc08e701a4d3：留痕从 DEBUG 升 INFO，
                    # 对齐 b3fcf2d80bdf 先例（生产日志全库 0 条 DEBUG）——
                    # unlink 失败 = 陈旧结果防护静默失效，上一轮 status=error
                    # 结果文件残留会被读取侧误判为本轮 repair 失败、触发多余
                    # 的 fallback 全新重派，失效根因须在生产日志可见。
                    self._pm.logger.info(
                        "pm_engine",
                        f"清除上一轮 repair 结果文件失败 '{spec_name}'"
                        f"（不阻断派发，陈旧结果防护可能失效）: {e}",
                    )
                r = self._pm.agent_runner.run_repair(
                    spec_name,
                    wt_path,
                    conflict_summary=self._repair_conflict_summary(spec_name, merge_info),
                )
                # 读取 repair 结果文件（repair agent 在 worktree 写 .fenix-run-result.json）
                wt_result = Path(wt_path) / ".fenix-run-result.json"
                repair_ok = bool(r.success)
                if wt_result.exists():
                    try:
                        data = json.loads(wt_result.read_text(encoding="utf-8"))
                        if isinstance(data, dict):
                            # code-review item f39e39f00397：缺 spec 戳采信点的宽容
                            # 口径依据——跨轮陈旧已由上方派发前 unlink 兜住（本轮未
                            # 写 = 文件不存在），残余暴露仅剩 unlink 之后、读取之前
                            # 被无戳结果文件覆盖的窄窗口；runner 侧写戳是 prompt 软
                            # 约束（repair 模板含 spec 字段，框架无 post-run 盖章），
                            # 「恒写戳」契约未核实，故缺戳不硬判失败，仅 WARNING
                            # 留痕后按本 spec 采信（status==error 仍可推翻）。
                            stamped = data.get("spec")
                            if not stamped:
                                self._pm.logger.warning(
                                    "pm_engine",
                                    f"repair 结果文件 '{wt_result}' 无 spec 戳，"
                                    f"按本 spec '{spec_name}' 采信（宽容口径：跨轮"
                                    f"陈旧已由派发前 unlink 兜住，runner 写戳契约"
                                    f"未核实）",
                                )
                            if stamped and stamped != spec_name:
                                repair_ok = False
                                repair_error = f"结果文件 spec 戳 '{stamped}' 与 '{spec_name}' 不符"
                            elif data.get("status") == "error":
                                repair_ok = False
                                repair_error = data.get("error") or "repair agent 显式报告失败"
                        else:
                            # 非 dict 形态留痕（code-review item e5a4e1f16783）：
                            # 合法 JSON 但非对象（agent 误写数组/字符串/数字）此前
                            # 静默跳过、repair_ok 保持原值，事后对账无法区分「agent
                            # 未写结果文件」与「写了但形态损坏」。与同函数既有两类
                            # 异常内容处置（解析失败判失败、缺 spec 戳 WARNING）对
                            # 齐口径：WARNING 留痕并按「结果文件形态损坏」判 repair
                            # 失败；已成功 repair 仍由派发前 unlink + 后续 git 事实
                            # 独立复核兜底。
                            repair_ok = False
                            repair_error = (
                                f"repair 结果文件为合法 JSON 但非对象形态"
                                f"（{type(data).__name__}）"
                            )
                            self._pm.logger.warning(
                                "pm_engine",
                                f"repair 结果文件 '{wt_result}' 为合法 JSON 但非 dict"
                                f"形态（{type(data).__name__}），按结果文件形态损坏"
                                f"处置 '{spec_name}'",
                            )
                    # UnicodeDecodeError 单列（code-review item d01555da7eb7，
                    # 对齐 recovery.py _load_recovery_watch 614e096ffbdb）：
                    # read_text 遇非法 UTF-8 字节抛的是 ValueError 族而非
                    # OSError，不补列会被外层 except 误记为「repair agent
                    # 派发异常」，结果文件损坏与派发链路故障归因混同。
                    except (
                        json.JSONDecodeError,
                        OSError,
                        UnicodeDecodeError,
                        RecursionError,
                    ) as e:
                        repair_ok = False
                        repair_error = f"repair 结果文件解析失败: {e}"
            except Exception as e:
                repair_ok = False
                repair_error = str(e)
                self._pm.logger.error(
                    "pm_engine",
                    f"repair agent 派发异常 '{spec_name}': {e}",
                )

            # ── 冻结终止 hold-state（add-freeze-stop-inflight-agents 3.3）──
            # repair run 被冻结终止：spec 保持原状（blocked），只写
            # _frozen_hold 标记 + error，不动 _retry_count/_merge_fp/
            # _merge_streak、不入队重派。
            # 判定用 `is True`（修复验证轮 BUG：MagicMock 替身自动生成
            # truthy 属性，裸布尔会误判；r=None（派发异常）时 getattr 取
            # 缺省 False）；生产结果 frozen_terminated 为显式 bool。
            if getattr(r, "frozen_terminated", False) is True:
                ft_err = getattr(r, "error", None) or repair_error or ""
                frozen_err = (
                    f"repair run 因 spec 冻结被终止（进度已保全，解冻后续做）"
                    f"{': ' + ft_err if ft_err else ''}"
                )
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair run 因 spec 冻结被终止 — hold-state '{spec_name}'"
                    f"（保持原状）: {frozen_err}",
                )
                # hold-state 写点守卫（code-review item 3005bf766ee5，对齐同文件
                # 5859406dd4b6/b072a0f618f0/e8f1fac9cbc8 既有守卫范式）：
                # mark_frozen_hold 是真实 STATE IO（flock + read/write），裸调若
                # 瞬时抛错会沿 worker 外层 except 被兜底成 _fallback_after_repair
                # ——尽管冻结场景多半被 ready 写前状态复查（a5995960e313）自我
                # 抑制，hold-state 语义也不该放大成整轮重派。失败仅 WARNING 留痕
                # 并早退（spec 保持原状，不落 fallback）。
                try:
                    self._pm.state_machine.mark_frozen_hold(
                        spec_name, frozen_err)
                except Exception as fz_e:  # noqa: BLE001 —— 写失败不放大为重派
                    self._pm.logger.warning(
                        "pm_engine",
                        f"repair 冻结 hold-state 写入失败 '{spec_name}'"
                        f"（保留冻结现场早退，不落入 fallback 重派）: "
                        f"{type(fz_e).__name__}: {fz_e}",
                    )
                return

            # ── 人工取消 hold-state（add-run-cancel D4，repair worker）──
            # repair run 被取消：spec 保持原状（implementing），只写 error，
            # 不动 _retry_count/_merge_fp/_merge_streak、不入队重派。
            # 判定用 `is True`（code-review item 10bac9026b6a，与上方
            # frozen_terminated 同款防护）：MagicMock 替身自动生成 truthy
            # 属性，裸布尔会把测试替身误判为人工取消而落入 hold-state。
            if getattr(r, "cancelled", False) is True:
                r_err = getattr(r, "error", None) or repair_error or ""
                cancelled_err = f"run 被人工取消：{r_err}" if r_err else "run 被人工取消"
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair run 被人工取消 — hold-state '{spec_name}'"
                    f"（保持原状）: {cancelled_err}",
                )
                # hold-state 写点守卫（code-review item 3005bf766ee5，对齐同文件
                # b072a0f618f0/e8f1fac9cbc8 既有守卫范式）：update_spec 是真实
                # STATE IO（flock + read/write），裸调若瞬时抛错会沿 worker 外层
                # except 被兜底成 _fallback_after_repair——取消场景 spec 仍
                # implementing，fallback 的 ready 写前状态复查会放行，覆写 error
                # 并重派新 run，用户取消意图与 _cancelled_hold 标记丢失。失败仅
                # WARNING 留痕并早退（spec 保持原状，不落 fallback 覆盖取消现场）。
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
                        f"repair 取消 hold-state 写入失败 '{spec_name}'"
                        f"（保留取消现场早退，不落入 fallback 重派）: "
                        f"{type(cc_e).__name__}: {cc_e}",
                    )
                return

            # ── repair git 事实复核（fix-repair-commit-enforcement D1/D2）──
            # repair agent 声明 success 只是「声明」，worker 在此以分支 git 事实
            # 独立验证「repair 确实被落地」：① 分支 tip 相对派发前基准前进（至少
            # 一个新提交）；② worktree 内无未解决冲突；③ 不处于未完成 merge。
            # 任一不满足即判 repair 未完成，repair_error 携带具体事实注入
            # fallback 重派上下文（不再以笼统「merge-back failed」重派）。
            if repair_ok:
                facts_ok, fact_err = self._pm._check_repair_commit_facts(spec_name, wt_path, branch)
                if not facts_ok:
                    repair_ok = False
                    repair_error = fact_err
                    self._pm.logger.error(
                        "pm_engine",
                        f"repair git 事实复核未通过 '{spec_name}'：{fact_err}",
                    )

            if not repair_ok:
                # repair 失败/超时/显式失败 → 回退 fallback 全新重派（原分支按既有
                # 清扫策略处理：登记遗产供后继 run 参考）
                self._fallback_after_repair(
                    spec_name,
                    branch,
                    repair_error,
                    merge_error=getattr(merge_info, "error", "") or "",
                )
                return

            # repair 成功：对分支重新执行 merge-back（分支已含 main 历史）
            # code-review item 038450d792f1：执行到此处时 repair run 已成功、
            # 分支已含冲突解决，预算对账与锚点写盘均属 STATE IO（flock +
            # read/write 的瞬时 OSError 等），裸调抛错会外溢到 worker 外层
            # except 被兜底成 _fallback_after_repair 全新重派——分支按遗产登记
            # 不丢失，但把一轮已成功的 repair 放大成整轮重派、白烧预算。对齐
            # 同文件同型写点的既有守卫（_dispatch_repair_lane 认领后记账写点
            # 守卫 5859406dd4b6 / 成功尾段 6a553a71ac8a）：异常按「repair 已
            # 成功、仅锚点/记账写失败」
            # 降级——保留分支继续 re-merge（成功尾段本就重写 branch/
            # implementer_run 锚点，预写缺失只影响恢复窗口命中；re-merge 失败
            # 仍走 _handle_remerge_failure 续链），不做整轮 fallback 重派。
            try:
                self._pm._reconcile_impl_budget(spec_name)
                # ── 锚点提前落盘（fix-recovery-branch-anchor D1）─────────
                # repair run 终态成功后、re-merge-back 之前写入 branch/implementer_run，
                # 使恢复链在「repair 成功待 re-merge」窗口内可命中实现分支。
                # 同时写入 _repair_awaiting_remerge 标记（D3），标识「仅剩合并」。
                self._pm.state_machine.update_spec(
                    spec_name,
                    {
                        "branch": branch,
                        "implementer_run": getattr(r, "run_id", None) or None,
                        "_repair_awaiting_remerge": True,
                    },
                )
                self._pm.logger.info(
                    "pm_engine",
                    f"锚点已提前落盘（repair）'{spec_name}': "
                    f"branch={branch}, _repair_awaiting_remerge=True",
                )
            except Exception as anchor_exc:  # noqa: BLE001 —— 写失败降级继续 re-merge
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 预算对账/锚点写盘失败 '{spec_name}'"
                    f"（repair 已成功，保留分支继续 re-merge，不回退重派）: "
                    f"{type(anchor_exc).__name__}: {anchor_exc}",
                )
            remerge_info = wm.merge_back_from_branch(branch)
            # code-review item cc4c2006632f：宽容解包口径对齐 _handle_remerge_
            # failure 同款——生产形态 MergeConflictInfo 带 __iter__ 可解包，但
            # 契约外形态（测试替身/不可迭代对象）此前在此无条件元组解包抛
            # TypeError、被 worker 外层 except 兜底成 _fallback_after_repair
            # 整轮全新重派，且令 _handle_remerge_failure 的宽容分支对唯一
            # 调用点（仅接收此处已解包成功的值）不可达死代码，其 docstring
            # 「结构化属性/裸元组」双形态契约永不生效。此处宽容后，契约外
            # 形态可达 _handle_remerge_failure，wip_gate_blocked/
            # spec_dir_inflight 结构化字段旁路不再被解包异常截断。
            try:
                remerge_ok, remerge_error = remerge_info
            except (TypeError, ValueError):
                remerge_ok = bool(getattr(remerge_info, "success", False))
                remerge_error = getattr(remerge_info, "error", "") or str(remerge_info)

            if remerge_ok:
                # 成功尾段单独包 try/except（code-review item 6a553a71ac8a）：
                # 此段任一 IO 类异常若外溢到 worker 的外层 except，会被兜底成
                # _fallback_after_repair 全新重派——而此时 re-merge 已成功、
                # 分支已并入 main、锚点已写，白烧一轮实现 run。尾段异常改走
                # 下方恢复路径（保留 implemented 锚点 + verifier 重入队）。
                try:
                    # 链成功：回收 repair worktree，推进 implemented
                    # ── 顺序修复（fix-recovery-branch-anchor D1 1.4）───────
                    # update_spec(branch=...) MUST 先于 wm.cleanup 执行
                    # （先写锚点载体、后删 worktree，happy path 上不留窗口）。
                    # fix-observability-gaps 2.2：repair re-merge 成功 → implemented
                    # 合并收尾 ready 态兜底（evo-spec-concurrency-flight-guard D3）：
                    # status=ready（评审收尾竞态回退残留）时先补记 ready→implementing，
                    # 再推进 implemented（消除 ready→implemented 非法转移 ERROR）。
                    self._pm._merge_ready_fallback(
                        spec_name,
                        getattr(r, "run_id", None) or None,
                        "repair",
                        branch,
                    )
                    # transition 返回值校验（code-review item a5e1c9319ad4，
                    # 对齐 fast_track.py _reconcile_and_merge 的 40292d21fd97
                    # 同型收口）：上方读态/fallback 与 implemented 转移之间存在
                    # 窗口，并发写者可能已把 spec 推进/冻结（非法转移返回
                    # False）。失败时保留计数与 error 原样、不继续清字段并入队
                    # verifier——否则清账照常落盘（冻结 error 内嵌「原状态 X」
                    # 供 parse_orig_status 解冻还原的锚点被 None 覆盖），且排入
                    # 一条永不满足派发前置的 verifier 条目。
                    if not self._pm.state_machine.transition(
                        spec_name, "implemented",
                        trigger_run_id=getattr(r, "run_id", None) or None,
                        agent_type="repair", channel="auto",
                    ):
                        self._pm.logger.warning(
                            "pm_engine",
                            f"repair re-merge 成功但 transition 到 implemented "
                            f"失败（并发写者已推进/冻结），保留计数与 error 现场"
                            f"待收口重试/审计: {spec_name}",
                        )
                        return
                    self._pm.state_machine.update_spec(
                        spec_name,
                        self._repair_closeout_updates(r, branch),
                    )
                    # impl-result per-spec 快照（code-review item 3a32854f071f，
                    # 对齐 fast_track._fast_track_snapshot_and_cleanup 收口口径）：
                    # fast-track 顺延进 repair 链的 spec，链路期间主树共享结果
                    # 文件可被其它 spec 成功覆盖，收口不落快照则 verified→done
                    # 门禁 fail-closed 误拦「run 证据缺失」。stamp 严格匹配才
                    # 快照（已被覆盖则不动，门禁 fail-closed 兜底），见 helper
                    # docstring。与下方收尾点同款非阻塞包裹。
                    self._snapshot_impl_result_from_shared(
                        spec_name, "repair 链成功收口"
                    )
                    # 锚点已落盘（branch/implementer_run 已写入 STATE），此时才清理
                    # repair worktree 载体（1.4 顺序修复：先写锚点、后删载体）。
                    # dev-server 收割经门面单跳（code-review item 227d772b3847）。
                    try:
                        self._pm._stop_devserver_for_worktree(wt_path)
                    except Exception:
                        pass
                    try:
                        wm.cleanup(wt_path, success=True)
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"repair worktree 清理失败 '{spec_name}'（非阻塞）: {e}",
                        )
                    try:
                        self._pm._sync_task_progress(spec_name)
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"repair 任务进度回写失败 '{spec_name}'（非阻塞）: {e}",
                        )
                    try:
                        # 认领摘出后本调用对被认领遗产通常空转（记录已出册，
                        # consume 的 pop 拿到 None 即返回，code-review item
                        # b3d6e5357355）：目录已由上方 cleanup(success=True)
                        # 回收，合并分支正被 implemented 态 STATE.branch 引用
                        # （在飞保护）本就保留为 verify 锚点。保留本调用作兜底：
                        # 宽限期内放回后拖过宽限期、或并发车道重新登记且已超期
                        # 的在册残留遗产仍由此即时回收。不可替换为直接物理回收
                        # ——branch -D 会被在飞引用保护拦下（每次成功平添
                        # WARNING），绕开保护则砍掉 verify 的分支锚点。
                        wm.consume_legacy(spec_name)
                    except Exception as e:
                        # 失败不再静默吞掉（code-review item 8fde33e82e7b）：与
                        # fast_track.py / queue.py 的等价调用同款非阻塞 WARNING，
                        # 使持续的 legacy 清理失败在本车道可观测（fail-open 但可见）。
                        self._pm.logger.warning(
                            "pm_engine",
                            f"consume_legacy 清理失败 '{spec_name}'（非阻塞）: "
                            f"{type(e).__name__}: {e}",
                        )
                    # verify 单飞守卫（evo-add-verify-dispatch-single-flight 1.3）：
                    # repair 链成功尾段经 _enqueue_front 入队，与 spec_implemented
                    # 事件/admin 复位直通道共用同一守卫入口——同 spec 已有在飞
                    # 验证时此处为空操作（_enqueue_front 内拒绝＋结构化留痕），
                    # 在飞 run 收工后由既有通道重新入队。
                    self._enqueue_front(spec_name, "verifier")
                    self._pm.logger.info(
                        "pm_engine",
                        f"repair 链成功：'{spec_name}' re-merge-back 完成 → implemented",
                    )
                    return
                except Exception as tail_e:
                    # code-review item 6a553a71ac8a：成功尾段异常不转
                    # _fallback_after_repair——bump _retry_count 强制 ready 全新
                    # 重派会白烧已成功的实现 run，且该路径无 queue.py
                    # _handle_merge_back_real_failure 的「testing/implemented+
                    # 活跃 tester 不降级」在飞状态回写保护，可能把已推进的
                    # implemented 锚点覆盖回 ready。恢复口径：保留 implemented
                    # 锚点，best-effort 补齐
                    # 收口后重入队 verifier（transition 对非法转移仅 WARNING +
                    # False 不抛异常，已推进时幂等短路，重复补推无副作用；
                    # 补推返回 False 即并发写者已推进/冻结，下方跳过收口回写
                    # 保留现场）。
                    self._pm.logger.error(
                        "pm_engine",
                        f"repair 链成功尾段异常 '{spec_name}'（re-merge 已成功，"
                        f"不回退重派，转 verifier 重入队恢复）: "
                        f"{type(tail_e).__name__}: {tail_e}",
                    )
                    transition_ok = False
                    try:
                        # 补推返回值消费（code-review item f54e9338187d，对齐
                        # 上方主路径 a5e1c9319ad4 的同型守卫）：True 含已推进
                        # 的幂等短路；False 表示补推未生效——并发写者已把 spec
                        # 冻结（frozen 剥离 status 后 transition 返回 False）或
                        # 推进/复位到其他状态。此时下方收口字段表（error=None、
                        # 计数清零、implementer_run 覆写）会把冻结 error 内嵌
                        # 「原状态 X」的解冻还原锚点与现场计数一并抹掉
                        # （update_spec 冻结剥离只保 status、不保这些字段），
                        # 故跳过清账回写、保留冻结现场，仅保留下方 verifier
                        # 重入队兜底。
                        transition_ok = self._pm.state_machine.transition(
                            spec_name, "implemented",
                            trigger_run_id=getattr(r, "run_id", None) or None,
                            agent_type="repair", channel="auto",
                        )
                    except Exception as e2:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"成功尾段异常恢复：补推 implemented 失败 "
                            f"'{spec_name}'（非阻塞）: {e2}",
                        )
                    if transition_ok:
                        try:
                            # best-effort 补齐收口字段（与成功尾段共用
                            # _repair_closeout_updates 单一字段表，含
                            # _clear_dispatch_conflict 锁冲突收口；已写过的字段
                            # 幂等重写无害，仅触发时机不同）。
                            self._pm.state_machine.update_spec(
                                spec_name,
                                self._repair_closeout_updates(r, branch),
                            )
                        except Exception as e3:
                            self._pm.logger.warning(
                                "pm_engine",
                                f"成功尾段异常恢复：收口字段回写失败 "
                                f"'{spec_name}'（非阻塞）: {e3}",
                            )
                    else:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"成功尾段异常恢复：补推 implemented 未生效 "
                            f"'{spec_name}'（并发写者已推进/冻结，或补推自身异常），"
                            f"跳过收口字段回写，保留计数与 error 现场"
                            f"待收口重试/审计",
                        )
                    # impl-result per-spec 快照（code-review item 3a32854f071f）：
                    # 异常恢复尾段与主成功尾段同属链成功收口（_repair_closeout_updates
                    # docstring：两尾段共用单一字段表）——主尾段在快照点之前异常
                    # 落入本恢复路径时同样推进 implemented + 置 implementer_run，
                    # 不补快照则同一门禁误拦面复现。语义与写点同主尾段。
                    # 快照段失败仅 WARNING 不放大收口（code-review item
                    # 6a2d753cdae1，对齐同文件失败收尾守卫范式
                    # e8f1fac9cbc8/3005bf766ee5）：helper 共享文件读取段仅
                    # 捕获 json/OSError/UnicodeDecodeError，契约外异常若从此
                    # 处裸调逃逸，会被本 worker 外层 except 视为整轮失败，
                    # 把已 re-merge 成功并推进 implemented 的 spec 再次送入
                    # _fallback_after_repair。
                    try:
                        self._snapshot_impl_result_from_shared(
                            spec_name, "repair 链成功收口（异常恢复尾段）"
                        )
                    except Exception as e_snap:  # noqa: BLE001 —— 快照失败不放大收口
                        self._pm.logger.warning(
                            "pm_engine",
                            f"成功尾段异常恢复：impl-result 快照段失败 "
                            f"'{spec_name}'（非阻塞）: {type(e_snap).__name__}: {e_snap}",
                        )
                    try:
                        # verify 单飞守卫同上（evo-add-verify-dispatch-single-flight
                        # 1.3）：异常恢复尾段与成功尾段共用 _enqueue_front 守卫入口。
                        self._enqueue_front(spec_name, "verifier")
                    except Exception as e4:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"成功尾段异常恢复：verifier 重入队失败 "
                            f"'{spec_name}'（等 full_scan 周期兜底）: {e4}",
                        )
                    return

            # re-merge-back 再失败：与首次 merge 失败同路径处理（熔断计数连续累计），
            # repair 轮不清零 _merge_fp/_merge_streak（spec-merge-circuit-breaker）。
            # 返回 True = 已续链派发下一轮 repair（锁已由新轮重新认领）。
            lock_handed_off = bool(
                self._pm._handle_remerge_failure(spec_name, remerge_info, branch)
            )

        except Exception as e:
            self._pm.logger.error(
                "pm_engine",
                f"repair worker 异常 '{spec_name}': {e}",
            )
            # verify-process-lifecycle（D3 dispatch 兜底）：hand-off 边界内异常
            # 时收割 repair 载体 worktree 的 dev-server 注册条目（run_repair 的
            # runner 收割因 repair 属 handed_off 而跳过）。幂等，双调无害。
            # dev-server 收割经门面单跳（code-review item 227d772b3847）。
            try:
                self._pm._stop_devserver_for_worktree(Path(wt_path))
            except Exception:
                pass
            self._fallback_after_repair(
                spec_name,
                branch,
                str(e),
                merge_error=getattr(merge_info, "error", "") or "",
            )
        finally:
            # 释放 repair 锁（_spec_locks 中 {spec}:repair 条目）。
            # 锁移交豁免（code-review item ec22643fa99a）：链式派发下一轮时
            # _claim_repair_site 已为新轮重新注册同名锁，此处不得 discard——
            # 否则新轮 repair 全程无锁，防重复派发与 sweeper 孤儿回收两项
            # 保护同时失效。未续链（fallback/熔断/hold-state/异常）才释放。
            if not lock_handed_off:
                # 摘锁统一走 release_spec_lock（code-review item c0bb09091415，
                # 与 cleanup finally 同纪律）：同步失效 _proc_scan_cache，防
                # repair 轮收尾后缓存窗口内派发闸门读到陈旧存活结论。
                try:
                    if hasattr(wm, "release_spec_lock"):
                        wm.release_spec_lock(spec_name, "repair")
                except Exception:
                    pass
            # finally 段防御口径与上方 discard 一致（code-review item
            # 06ced02211b0）：_process_queue 抛出（队列文件 IO/锁异常）时
            # 仅 WARNING 留痕，不得从 finally 穿出覆盖 except 分支正在
            # 传播的原始 repair 异常，也不中断当轮队列泵。
            try:
                self._pm._process_queue()
            except Exception as e_pq:
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair worker 收尾队列泵失败 '{spec_name}'（非阻塞）: {e_pq}",
                )

    # ── repair git 事实复核（fix-repair-commit-enforcement D1/D2/D5）──────

    def _check_repair_commit_facts(self, spec_name: str, wt_path, branch: str) -> tuple[bool, str]:
        """repair git 事实复核：分支 tip 前进 + 无冲突残留 + 无未完成 merge。

        repair agent 的 success 是「声明」，worker 在此以分支 git 事实独立验证
        「repair 确实被落地」。复核逻辑为**可测试的纯组合判定**（D5）：只读
        查询委托 worktree_manager（``branch_tip`` / ``repair_site_facts``），
        组合判定在此方法内完成——单测可注入 mock worktree_manager 覆盖四态
        （tip 未前进 / 有未合并条目 / 有 MERGE_HEAD / 全 ok），沿用
        ``test_mergeback_repair_lane.py`` 的临时仓库夹具风格。

        判定规则（任一不满足 → 判未完成）：
        - ``repair_site_facts.unmerged`` 非空 → 未解决冲突残留；
        - ``repair_site_facts.merge_head`` 为 True → 仍处于未完成 merge；
        - 基准 ``_repair_base_tip`` 可判且 ``branch_tip(branch)`` 查询成功时，
          ``now_tip == base_tip`` → 分支 tip 未前进（可能只暂存未提交）。
        ``_repair_base_tip`` 缺失（老状态迁移或查询失败），或 check 时刻
        ``branch_tip`` 查询失败（异常，或超时/OSError 在 worktree_manager
        内部降级为 None）时跳过 tip 前进校验，仅查冲突残留 + MERGE_HEAD
        （保守放行，不引入新假阴性硬门——只读层的失败一律按保守原则处理，
        与同函数 repair_site_facts 查询侧 fail-open 口径一致；查询成功且
        tip 等于基准才判未前进）。

        Returns:
            ``(ok, error_text)``：ok=True 表示复核通过；ok=False 时
            error_text 携带可诊断事实（如 tip SHA、未合并条目计数、MERGE_HEAD
            有无），供 ``_fallback_after_repair`` 注入下一轮重派上下文。
        """
        wm = self._pm.agent_runner.worktree_manager
        # ── 查询侧（D2：只读，不新增 worktree 写操作）──
        try:
            facts = wm.repair_site_facts(wt_path)
        except Exception as e:
            facts = {}
            self._pm.logger.warning(
                "pm_engine",
                f"repair git 事实查询异常（fail-open 防误拦）'{spec_name}': {e}",
            )
        # 返回值形态守卫（code-review item acede72c9e5f）：实现/测试替身不抛
        # 异常但返回 None/非 dict（签名标注 -> dict 的契约外形态）时，下方
        # facts.get 会抛 AttributeError、被 _run_repair_worker 外层兜底成
        # _fallback_after_repair 整轮全新重派——恰把已成功的 repair 放大。
        # 与同文件 merge_info 各字段 getattr 守卫同款防御口径：非 dict 按
        # 无事实处理（空 dict → 无未合并/MERGE_HEAD → 复核通过，fail-open），
        # 不放大重派；未完成的 repair 仍由 re-merge-back 真实执行兜底。
        if not isinstance(facts, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"repair git 事实查询返回非 dict（fail-open 防误拦）"
                f"'{spec_name}': {type(facts).__name__}",
            )
            facts = {}
        # 元素级形态守卫（code-review item 16e7ca78d9a8）：与上方顶层非 dict
        # 守卫同款防御口径——实现/测试替身返回的 unmerged 元素若为契约外形态
        # （Path/bytes/dict 条目等），下方 ", ".join 抛 TypeError；本方法调用点
        # （_run_repair_worker）位于内层 try 之外，异常会沿 worker 外层 except
        # 兜底成 _fallback_after_repair 整轮全新重派——正是顶层守卫注释声明
        # 要避免的放大路径。取值处统一做元素字符串化（str() 对任意形态不抛，
        # 契约外元素只影响日志展示，不影响空/计数的硬事实判定），fail-open
        # 防误拦；仅契约外形态 WARNING 留痕，正常路径静默。
        raw_unmerged = facts.get("unmerged") or []
        try:
            unmerged = [str(x) for x in raw_unmerged]
        except TypeError:
            # unmerged 本身非可迭代（契约外形态）→ 与顶层守卫同款按无事实处理
            self._pm.logger.warning(
                "pm_engine",
                f"repair git 事实 unmerged 非可迭代（按无事实处理，fail-open "
                f"防误拦）'{spec_name}': {type(raw_unmerged).__name__}",
            )
            unmerged = []
        else:
            if any(not isinstance(x, str) for x in raw_unmerged):
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair git 事实 unmerged 含非 str 元素（已字符串化，"
                    f"fail-open 防误拦）'{spec_name}': "
                    f"{[type(x).__name__ for x in raw_unmerged if not isinstance(x, str)]}",
                )
        merge_head = bool(facts.get("merge_head"))
        # ── 冲突残留 / MERGE_HEAD 是硬事实，任一出问题即判未完成 ──
        if unmerged or merge_head:
            parts = []
            if unmerged:
                shown = ", ".join(unmerged[:3])
                tail = "…" if len(unmerged) > 3 else ""
                parts.append(f"未解决冲突残留 {len(unmerged)} 个文件" f"（{shown}{tail}）")
            if merge_head:
                parts.append("存在未完成 merge（MERGE_HEAD）")
            return False, f"repair git 事实复核未通过：{'; '.join(parts)}"
        # ── tip 前进校验（基准可判时，D2）──
        # 读取守卫（code-review item 4ab4f36c689b）：对齐同文件其余 read_one
        # 守卫（_should_enter_repair/_handle_remerge_failure/_fallback_after_repair
        # 既有 WARNING 留痕口径）——STATE 瞬时读失败若静默吞掉，与「老状态无
        # 基准（正常缺失）」在日志面上不可区分，事后排障缺线索；降级 None 跳过
        # tip 前进校验（保守放行）不变，正常缺键（.get 返回 None）路径保持静默。
        try:
            base_tip = (self._pm.state_machine.read_one(spec_name) or {}).get("_repair_base_tip")
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"repair 读取 tip 前进基准 _repair_base_tip 失败 '{spec_name}'"
                f"（跳过 tip 前进校验，保守放行）: {type(e).__name__}: {e}",
            )
            base_tip = None
        if base_tip:
            now_tip = None
            tip_err = ""
            try:
                now_tip = wm.branch_tip(branch)
            except Exception as e:
                tip_err = str(e)
            if now_tip is None:
                # 查询失败降级（code-review item 03344b76fd8e）：异常或
                # branch_tip 内部超时/OSError 降级 None 均跳过 tip 前进校验
                # （保守放行），不按「未前进」fail-closed——瞬时 git 故障
                # （锁竞争/仓库短暂不可用）误判会烧掉一整轮已成功落地的
                # 实现 run；对齐 branch_tip 契约「调用侧据此跳过校验」与
                # 本方法 docstring「只读层失败按保守原则处理」。未完成的
                # repair 仍由冲突残留/MERGE_HEAD 硬事实兜底，后续
                # re-merge-back 真实执行合并，假阳性不会漏网。
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 分支 tip 查询失败（{tip_err or 'branch_tip 返回 None'}），"
                    f"跳过 tip 前进校验（保守放行）'{spec_name}'",
                )
            elif now_tip == base_tip:
                base_short = base_tip[:12]
                now_short = now_tip[:12]
                return False, (
                    f"repair git 事实复核未通过：分支 tip 未前进"
                    f"（base={base_short}, now={now_short}）"
                    f"——repair 声称成功但分支无新提交，可能只暂存未提交"
                )
        return True, ""

    def _handle_remerge_failure(self, spec_name: str, remerge_info, branch: str) -> bool:
        """repair 后的 re-merge-back 失败：熔断 → repair 下一轮 → fallback。

        与首次 merge-back 失败同判定基准（fp/streak 连续累计，repair 不重置），
        轮次超过上限回退 fallback。不重复 testing/implemented 保护检查——
        repair 链内 spec 保持 implementing，无在飞 tester。

        返回值（code-review item ec22643fa99a 锁移交标记）：True 表示已链式
        派发下一轮 repair（``{spec}:repair`` 锁由新轮重新认领，worker 的
        finally 不得释放）；False 表示未续链（熔断/顺延/fallback，锁可释放）。
        """
        # merge_error 取值口径对齐 queue.py 的 merge-back 返回值解包约定
        # （code-review item 442fb2b9e48c）：merge-back 返回值可为
        # MergeConflictInfo（结构化属性）或裸 (bool, str) 元组（同消费点
        # _run_repair_worker 即按 ``remerge_ok, remerge_error = remerge_info``
        # 解包）——先元组解包、解包失败再回退 getattr 属性读取；元组形态
        # 不再走 str(remerge_info) 把整体 repr 混入 merge_error（该文本会
        # 进入下方 _merge_fingerprint 输入与 STATE 错误文案）。
        try:
            _, merge_error = remerge_info
        except (TypeError, ValueError):
            merge_error = getattr(remerge_info, "error", "") or str(remerge_info)
        # ── WIP 重叠闸门阻塞旁路（evo-merge-back-wip-overlap-gate D3）──
        # repair 后 re-merge-back 同样可能被主树 WIP 重叠闸门阻塞（repair 期间
        # 主树出现新 WIP 与分支改动重叠）：阻塞是前置拦截而非 merge 失败，主树
        # 未被 stash/merge/pop 触碰——不经 _merge_fp/_merge_streak 记账、不
        # blocked、不进 repair 轮，spec 保持 in-flight，仅直发告警等待人工处置。
        if getattr(remerge_info, "wip_gate_blocked", False):
            self._report_mergeback_wip_overlap(spec_name, remerge_info, branch, merge_error)
            return False
        # ── spec 目录在飞编辑顺延（evo-merge-back-spec-dir-inflight-guard D1/D1a；
        # code-review item 4d8a36d16d39，repair 车道对齐 full/fast-track 车道
        # _defer_merge_back）── repair 后 re-merge-back 被卫检查顺延
        # （spec_dir_inflight=True）：主树 spec 目录有未提交改动。MUST NOT 消费
        # _repair_awaiting_remerge 标记——原样保留（清除会让「仅剩合并」的分支
        # 退回 ready 全新派发）。亦不经 fp 记账/blocked/repair 轮（顺延不是 merge
        # 失败）。与 full 车道同语义：写 _merge_retry_pending 记账 + 排程
        # merge-only 重试（_retry_merge_back_only 按 branch 锚点通用实现，天然
        # 覆盖 repair 车道），有界顺延自动重试合并；窗口/轮数超限由
        # _defer_merge_back 内部回落「告警 + 人工处置」通道
        # （_report_mergeback_spec_dir_inflight_stuck）。MUST NOT 在飞顺延零重试
        # ——原行为 spec 悬置 implementing 且无活跃 run，只能等 admin_monitor
        # stuck 阈值唤起人工，三条车道有界性不对称。
        if getattr(remerge_info, "spec_dir_inflight", False):
            self._pm.logger.warning(
                "pm_engine",
                f"repair 后 re-merge-back 顺延 '{spec_name}'（branch '{branch}'）: "
                f"{merge_error} — spec 目录在飞编辑，保留 _repair_awaiting_remerge，"
                f"写顺延记账并排程 merge-only 重试（不消费标记、不重派）",
            )
            self._defer_merge_back(spec_name, remerge_info, branch, merge_error)
            return False
        # ── 主树脏 / dispatch 锁冲突顺延（code-review item 3b4cd12a68dc，对齐
        # full 车道 _handle_retryable_mergeback_failure 三类判据）── re-merge
        # 撞主树脏（git merge 拒绝覆写/丢失改动）原会落 _merge_streak 指纹记账：
        # 达 agents.merge_breaker_threshold 即 blocked、否则 _fallback_after_
        # repair 全新重派（清 repair worktree、烧新一轮实现 run）——同一故障
        # 跨车道行为分裂，违背「顺延不是 merge 失败」原则（自证：本方法上方
        # spec_dir_inflight 分支的顺延纪律注释）。同纪律：不消费
        # _repair_awaiting_remerge，交 merge-only Timer 链有界重试合并。
        if self._retryable_merge_error_text(merge_error):
            self._defer_merge_back(
                spec_name, remerge_info, branch, merge_error,
                cause="main_tree_dirty",
            )
            return False
        if self._dispatch_lock_conflict_pending(spec_name):
            # dispatch 锁冲突在 merge-back 时刻理论上不成立（queue.py
            # _dispatch_lock_conflict_pending docstring 自证），防御性识别——
            # 判命中同按顺延，不落熔断记账。
            self._defer_merge_back(
                spec_name, remerge_info, branch, merge_error,
                cause="dispatch_lock_conflict",
            )
            return False
        # 入口读取守卫（code-review item af519c42ee6f，与下方 bump_counters
        # 守卫 2917c609d8ad 同款论证）：read_one 同为 STATE 文件 IO（flock+read，
        # 同模块级 _read_repair_round 读取 _repair_round 处 noqa 注释的认知），瞬时
        # OSError 沿 _run_repair_worker 外层 except 逃逸会把「re-merge 已真实
        # 失败」现场兜底成 _fallback_after_repair 全新重派，fp/streak 记账、
        # 熔断分类与续链 repair 整体被跳过、多烧一轮实现 run，MUST NOT 放大。
        # 降级空表 → prev_fp=None 走指纹重置路径，streak 分类与熔断/续链照常。
        try:
            spec_entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
            self._pm.logger.warning(
                "pm_engine",
                f"repair re-merge 熔断记账读取 spec 现场失败 '{spec_name}'"
                f"（按空表继续失败分类，指纹走重置路径）: {type(e).__name__}: {e}",
            )
            spec_entry = {}
        fp = self._pm._merge_fingerprint(merge_error)
        prev_fp = spec_entry.get("_merge_fp")
        # _merge_streak 走锁内原子递增（bump_counters 返回写后值参与阈值判定，
        # 同型修复见 queue.py _handle_merge_back_real_failure，code-review item
        # 6c89067c172a）：原先「read_one 读 → 算 +1 → 并进 update_spec 写回」读与
        # 写分处两次 STATE 锁临界区，merge-only 重试通道并发进入同一 spec 时各持
        # 相同旧值写回、丢一次递增，同指纹熔断晚一轮触发。指纹切换属重置语义
        # （绝对写 1，无丢增量面），不 bump、在本分支内直接落盘（code-review
        # item ff450a695794：后续两条非熔断出口——续链 repair 与 fallback 的
        # updates 均不含本组字段——原「随后续 update_spec 落盘」的说法不成立，
        # 链内 streak 会恒为 1）。
        if prev_fp == fp:
            # 记账失败不阻塞熔断分类（code-review item 2917c609d8ad，对齐
            # queue.py _handle_merge_back_real_failure 同型守卫 941b22736836）：
            # 递增未落盘时按读取侧旧值+1 内存参与阈值判定（本轮失败仍计数），
            # streak_bumped 置 False——熔断出口与续链 repair 出口经 not
            # streak_bumped 路径绝对写回，尽力补落盘（fallback 出口的
            # updates 字段表不含本组字段，该出口计数延迟一轮，轮次上限
            # 兜底）。bump_counters 是真实文件 IO（flock +
            # read_all + write_all），OSError 沿 _run_repair_worker 外层
            # except 逃逸会把「re-merge 已真实失败」现场兜底成
            # _fallback_after_repair 全新重派，指纹熔断与续链 repair 的
            # 记账/分类整体被跳过、多烧一轮实现 run，MUST NOT 放大。
            try:
                streak = self._pm.state_machine.bump_counters(
                    spec_name, {"_merge_streak": 1}
                ).get("_merge_streak", 0)
                streak_bumped = True
            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair re-merge 熔断 streak 记账递增失败 '{spec_name}'"
                    f"（按读取侧旧值+1 继续失败分类）: {type(e).__name__}: {e}",
                )
                streak = self._parse_int_field(spec_entry, "_merge_streak", 0) + 1
                streak_bumped = False
        else:
            streak = 1
            streak_bumped = False
            # 指纹切换重置的持久化（code-review item ff450a695794）：切换即绝对
            # 写 _merge_fp=fp 与 streak=1（重置语义、无丢增量面），使续链 repair
            # 与 fallback 两条出口的下一轮失败能正确走 prev_fp == fp 的 bump
            # 分支——否则链内同指纹连续失败每轮都重走切换路径、streak 恒为 1，
            # fp 熔断在链内永不触发（仅轮次上限兜底）。写失败仅 WARNING：下一
            # 轮仍走切换路径重置，轮次上限兜底，有界性无损。
            try:
                self._pm.state_machine.update_spec(
                    spec_name, {"_merge_fp": fp, "_merge_streak": 1},
                )
            except Exception as e:  # noqa: BLE001 —— 重置落盘失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair re-merge 指纹切换重置落盘失败 '{spec_name}'"
                    f"（streak 记账延迟一轮，轮次上限兜底）: "
                    f"{type(e).__name__}: {e}",
                )
        # final_error 有界截断（code-review item adde84b5f8bf，对齐 queue.py
        # _handle_merge_back_real_failure 同族熔断写点 0ffcb8c1c584 的
        # _clip_failure_text 单一落点口径）：fp 为短指纹无膨胀面，merge_error
        # 在契约外形态下可取 str(remerge_info) 整体 repr（上方解包回退分支），
        # 深层链式异常/长冲突清单原文无界，下方熔断 blocked 与 fallback 的
        # STATE error 写点共用本值，统一在构造点截断。完整原文已由
        # worktree_manager 失败出口 logger 留痕。_clip_failure_text 定义于
        # queue.py（其模块顶反向 import 本文件，本文件模块级再导入成环），
        # 故按同款 ``str(...)[:600]`` 内联截断，正常短文案输出不变。
        final_error = f"Merge-back failed (fp={fp}): {str(merge_error or '')[:600]}"
        # 配置侧 int() 归一（code-review item a8c4f9dfc7a0，对齐 fast_track
        # 同键 74317ab4a77a 治理）：字符串/null 配置裸用于比较抛 TypeError
        # 中断 merge 失败处置，非法值回退缺省。归一规则单一落点
        # （code-review item bba1be087ad5）：见模块级 _merge_breaker_threshold
        # （下限 1：streak 自 1 起计，threshold<=1 均为首次失败即熔断）。
        breaker_threshold = _merge_breaker_threshold(self._pm)
        if streak >= breaker_threshold:
            # fix-observability-gaps 2.2：repair re-merge 熔断 blocked（自动降级路径）
            # transition 返回值校验（code-review item a5e1c9319ad4，对齐
            # fast_track.py _reconcile_and_merge 的 40292d21fd97 同型收口；
            # 三车道 merge-back 失败处置家族 MUST 同步）：并发冻结窗口内
            # transition 失败（目标态已被并发写者推进或 freeze_for_human 冻结）
            # 时保留现场早退——否则下方清账照常落盘，冻结 error（内嵌
            # 「原状态 X」供 parse_orig_status 解冻还原，state_machine 契约）
            # 被覆盖后人工解冻无法还原原状态，_retry_count 清零抹掉现场计数。
            # transition IO 守卫（code-review item f8f02d10b53c，对齐 queue.py
            # _handle_merge_back_real_failure 2a9a4f66c7a7 同族守卫——三车道
            # merge-back 失败处置家族 MUST 同步，repair 车道此前漏同步）：
            # 熔断出口的 transition 是 flock+read/write 真实 STATE 文件 IO，
            # 瞬时 OSError 裸调穿出会沿 _run_repair_worker 外层 except 落入
            # _fallback_after_repair——熔断分支尚未落位时 fallback 的写前状态
            # 复查读到 implementing 会放行，把本应 blocked 转人工的 spec 覆写
            # ready 并全新重派（熔断转人工延迟一轮、多烧一轮实现 run）。
            # logger.error 记审计后 return False（spec 仍 implementing，交由
            # 周期消费者/在飞收尾接手），不得沿 worker 外层 except 放大处置。
            try:
                blocked_transitioned = self._pm.state_machine.transition(
                    spec_name, "blocked",
                    trigger_run_id=None, agent_type="repair", channel="auto",
                )
            except Exception as e:  # noqa: BLE001 —— transition IO 失败不放大处置
                self._pm.logger.error(
                    "pm_engine",
                    f"repair re-merge 熔断 transition 到 blocked IO 失败 "
                    f"'{spec_name}'（熔断未落位，交由既有周期消费者/在飞收尾"
                    f"接手）: {type(e).__name__}: {e}",
                )
                return False
            if not blocked_transitioned:
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair re-merge 熔断但 transition 到 blocked 失败（并发"
                    f"写者已推进/冻结），保留计数与 error 现场待收口重试/审计: "
                    f"{spec_name}",
                )
                return False
            # streak 已由 bump_counters 原子递增落盘时不再并写该字段
            # （防并发写回互相覆盖丢增量），仅指纹切换重置路径补绝对写。
            breaker_updates: dict = {
                "error": final_error,
                "_merge_fp": fp,
                "_retry_count": 0,
                # 熔断即本条失败链终结（D6）：_repair_round 一并归零
                # （code-review item 06d96aa5edb5，字段表对齐
                # _fallback_after_repair）——unfreeze_spec 的解冻清零集不含
                # 此字段，不归零则解冻重派后的新失败链首轮
                # _should_enter_repair 按陈旧轮次判超限，repair 预算被前链
                # 侵占。
                "_repair_round": 0,
                # 熔断封顶时一并清除「待 re-merge」标记（D3）：blocked
                # 状态下无论 admin 如何处置（unfreeze/重置），该标记不应
                # 残留导致后续启动误走 re-merge 路径。
                "_repair_awaiting_remerge": False,
            }
            if not streak_bumped:
                breaker_updates["_merge_streak"] = streak
            # 补账写点守卫（code-review item b072a0f618f0，与上方 read
            # af519c42ee6f / bump 2917c609d8ad 同款论证）：此处裸调若 flock IO
            # 瞬时抛错，异常沿 _run_repair_worker 外层 except 逃逸，
            # _fallback_after_repair 会把已 blocked 的 spec 覆盖回 ready
            # （retries 未达上限时）——刚完成的熔断转移被撤销，且 _merge_fp
            # 未持久化致下一轮指纹比对走重置路径、熔断计数实质丢失。失败时
            # 仅 WARNING 留痕并早退：spec 已 blocked，熔断目的已达成。
            # 终态 error 写盘前冻结复查（code-review item b8828565661f，见
            # _error_write_frozen_recheck，对齐 queue.py 同族熔断分支的
            # 9eccfb685eed 站点）：blocked 落位到本补写之间的并发冻结窗口，
            # update_spec 的冻结剥离只剥 status 键、error 照常落地，冻结
            # error 内嵌「原状态 X」的解冻还原锚点被覆盖后人工解冻无法还原
            # 原状态——命中即保留冻结现场早退（blocked 态已落位，交
            # admin/stuck 通道接手），不再补写计数与 error。
            if self._error_write_frozen_recheck(
                spec_name, "repair re-merge 熔断补写"
            ):
                return False
            try:
                self._pm.state_machine.update_spec(spec_name, breaker_updates)
            except Exception as e:  # noqa: BLE001 —— 记账 IO 失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair re-merge 熔断已触发但补账写入失败 '{spec_name}'"
                    f"（spec 已 blocked，保留现场早退，不落入 fallback 覆盖 ready）: "
                    f"{type(e).__name__}: {e}",
                )
                return False
            self._pm.logger.error(
                "pm_engine",
                f"Circuit breaker tripped after repair for '{spec_name}' (fp={fp}) "
                f"— spec blocked (repair 不绕过熔断)",
            )
            return False
        if self._pm._should_enter_repair(spec_name, remerge_info, streak, breaker_threshold):
            # 同指纹 bump 失败一型的 streak 补落盘（code-review item
            # fc2f859f80b5，对齐 fast_track/queue 孪生 repair 出口的「派发前
            # 补写记账」结构）：_dispatch_repair_lane 只写 _repair_* 轮次
            # 字段、不触达 _merge_streak，本出口不补写则 bump_counters 失败
            # 轮的内存计数（读取侧旧值+1，已参与上方阈值判定）不落盘，下一轮
            # re-merge 同指纹失败从陈旧 streak 继续 bump，熔断晚一轮触发、
            # 多烧一轮实现 run。仅 not streak_bumped 需要补写（指纹切换轮已在
            # 上方切换点绝对落盘、bump 成功轮已由 bump_counters 原子落盘），
            # 落盘值用内存兜底值 streak。写失败仅 WARNING：计数延迟一轮，
            # 轮次上限兜底，有界性无损。
            if not streak_bumped:
                try:
                    self._pm.state_machine.update_spec(
                        spec_name, {"_merge_streak": streak},
                    )
                except Exception as e:  # noqa: BLE001 —— 补落盘失败不放大处置
                    self._pm.logger.warning(
                        "pm_engine",
                        f"repair 续链前 streak 补落盘失败 '{spec_name}'"
                        f"（计数延迟一轮，轮次上限兜底）: "
                        f"{type(e).__name__}: {e}",
                    )
            # 锁移交（code-review item ec22643fa99a）：True = 下一轮 repair 已
            # 派发并在 _claim_repair_site 重新认领同名锁，worker finally 跳过释放。
            # chained_handoff=True（code-review item d465bc691ffe）：本调用运行
            # 在上一轮 worker 线程内、其认领的 {spec}:repair 锁仍在册——属设计
            # 内顺序移交，豁免 _dispatch_repair_lane 的在飞守卫（不豁免则第二
            # 轮 repair 永不可达）。
            return bool(self._pm._dispatch_repair_lane(
                spec_name,
                remerge_info,
                branch,
                streak=streak,
                chained_handoff=True,
            ))
        # 未触发熔断且不可 repair → fallback 全新重派
        # code-review item 8e379d862123：re-merge 错误须落 merge_error 形参，
        # repair_error 只写「re-merge 失败不可 repair」事实，避免 STATE error
        # 被误标为 repair 失败、真实 merge 上下文被占位符替换。
        self._fallback_after_repair(
            spec_name,
            branch,
            repair_error="repair 后 re-merge 失败且不可 repair",
            merge_error=merge_error,
        )
        return False

    def _fallback_after_repair(
        self, spec_name: str, branch: str | None, repair_error: str, merge_error: str = ""
    ) -> None:
        """repair 链失败回退：全新重派 implementer，prompt 注入 merge 失败上下文。

        - 清理 repair worktree（保留分支：按既有清扫策略登记遗产，供后继 run 参考）；
        - ``_repair_round`` 归零：fallback 后新 implementer 的 merge 失败开启新链
          （design D6）；
        - 状态置 ready + error（既有 _prev_error_section 会把它注入新 implementer
          prompt，即「prompt 注入当次 merge 失败上下文」）；例外：``_retry_count``
          达 ``agents.max_retries`` 时走 freeze_for_human 冻结转人工（3.1 单一
          入口），不再重派；
        - ``_merge_fp``/``_merge_streak`` **不清零**：repair 失败后 fallback 重派
          引发的 merge-back 失败与前序失败连续累计（熔断协同）。
        """
        # code-review item decdb9d086f4：worktree_manager 属性链取用纳入守卫
        # （对齐 _run_repair_worker 侧 cdeef106ca5b 同款加固）：本方法是 repair
        # 链三条失败路径的共同收尾（且可能运行在 worker 的 except 兜底内），
        # 属性链访问若在此裸抛 AttributeError 会从异常处理器中再冒出，跳过下方
        # bump_counters/freeze_for_human/update_spec/_enqueue_front 全部收尾，
        # spec 悬置且无队列条目。取用失败仅 WARNING 留痕、wm=None 跳过 worktree
        # 清理/分支遗产登记段，STATE 记账与重派入队照常收尾。
        try:
            wm = self._pm.agent_runner.worktree_manager
        except AttributeError as wm_exc:
            wm = None
            self._pm.logger.warning(
                "pm_engine",
                f"fallback 取 worktree_manager 失败 '{spec_name}'"
                f"（跳过 worktree 清理/分支遗产登记段，STATE 记账与重派照常收尾）: "
                f"{type(wm_exc).__name__}: {wm_exc}",
            )
        # 清理 repair worktree（若有现场）：分支按既有清扫策略登记遗产。
        # 清理与登记分属独立 try（code-review item cf9342eeb8a7）：cleanup
        # 失败仅自行留痕，不连带跳过 register_legacy——已解决的冲突成果
        # 须登记为仅分支遗产供后继 run 参考收编，两类失败文案分别表述。
        try:
            # wm 取用失败（上方守卫置 None）时跳过整段清理/遗产登记，不触达
            # 分支判式内层——正常路径（wm 在场）行为不变。
            if wm is not None and branch:
                # worktree 清理（可失败留痕）：仅分支在场且载体物理存在时执行，
                # cleanup 失败仅自行留痕，不阻断下方分支遗产登记。
                if wm.branch_exists(branch):
                    wt_path = wm.find_worktree_path(branch)
                    if wt_path is not None and wt_path.exists():
                        try:
                            # dev-server 收割经门面单跳（code-review item 227d772b3847）。
                            self._pm._stop_devserver_for_worktree(wt_path)
                        except Exception:
                            pass
                        try:
                            wm.cleanup(wt_path, success=True)
                        except Exception as e:
                            self._pm.logger.warning(
                                "pm_engine",
                                f"fallback 清理 repair worktree 失败 '{spec_name}'"
                                f"（非阻塞，分支遗产登记不受影响照常执行）: {e}",
                            )
                # 分支遗产登记（必执行）：分支非空即登记为仅分支遗产，供后继
                # run 参考收编（不丢失修复工作）——成功收工清理后仅分支留存
                # （已解决的冲突成果随分支保留），载体不在场时分支同样留存。
                wm.register_legacy(spec_name, None, branch)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fallback 分支清扫/遗产登记失败 '{spec_name}'（非阻塞，"
                f"失败发生在登记前则分支遗产未登记）: {e}",
            )
        # 失败链收尾：归零轮次，回退 fallback
        # _retry_count 走锁内原子递增（bump_counters 返回写后值）：原先
        # 「read_one 读 → 算 +1 → 并进 update_spec 写回」读与写分处两段，
        # 两个并发 fallback（重复派发的 repair worker 同时收尾）会各持相同
        # 旧值写回同一 retries，丢一次递增、max_retries 熔断晚一轮触发。
        # 记账隔离（code-review item 4ba308cf06fe，与 queue.py 失败分类豁免
        # 记账同款）：bump_counters 是锁内真实文件 IO（flock + read_all +
        # write_all），本方法是 repair 链三条失败路径的共同收尾（且可能运行
        # 在 worker 的 except 兜底内），裸调的 OSError 会从异常处理器中再冒
        # 出，跳过下方 freeze_for_human/update_spec/_enqueue_front 全部收尾
        # （finally 只摘锁），spec 悬置 implementing 且无队列条目、无冻结
        # 标记。故记账失败仅 WARNING、retries 按读取侧旧值+1 内存继续收尾
        # （code-review item 5356078592ec，与 queue.py 失败分类豁免记账的
        # 读侧兜底统一口径——bump 失败但读侧成功时本轮递增仍计数，retry
        # 熔断不再比 queue 链晚一轮；读侧也失败则按 0 走 ready 重派兜底，
        # 熔断晚一轮触发不丢账）。
        try:
            retries = self._pm.state_machine.bump_counters(
                spec_name, {"_retry_count": 1}
            ).get("_retry_count", 0)
        except Exception as bump_exc:  # noqa: BLE001 —— 记账失败不阻塞 fallback 收尾
            self._pm.logger.warning(
                "pm_engine",
                f"repair fallback 记账失败 '{spec_name}'"
                f"（按读取侧旧值+1 继续收尾）: "
                f"{type(bump_exc).__name__}: {bump_exc}",
            )
            try:
                retries = int(
                    (self._pm.state_machine.read_one(spec_name) or {}).get(
                        "_retry_count", 0
                    )
                    or 0
                ) + 1
            except Exception:
                retries = 0
        base_error = merge_error or "merge-back failed"
        if repair_error:
            full_error = (
                f"repair 失败（{repair_error[:300]}）→ 回退全新重派。"
                f"原 merge 失败上下文：{base_error[:600]}"
            )
        else:
            full_error = base_error
        # 配置归一收敛单一读取器（code-review item 8b26fd7980ce）：本方法是
        # repair 链三条失败路径的共同收尾（且可能运行在 worker 的 except 兜底
        # 内），解析异常会打断 update_spec/blocked 收尾——None 判空/非法值回退
        # 缺省 3、0=不自动重试（无下限）的统一口径见模块级 _max_retries。
        max_r = _max_retries(self._pm)
        # 收尾字段（不含 error/status）：冻结转人工路径经 freeze_for_human 的
        # extra_updates 并入同一原子写；ready 回退路径再并上 status/error 写。
        updates: dict = {
            "_repair_round": 0,
            "_repair_merge_error": None,
            # 基准 tip 随 fallback 一并清零（fix-repair-commit-enforcement 2.2）：
            # 复核失败 / remerge 再失败 / worker 异常三条 fallback 路径都不再续
            # repair 链，清空避免 STATE 残留 stale 基准 tip 孤儿字段（新 implementer
            # 的 merge 失败开启新链，与 _repair_round 归零同族）。
            "_repair_base_tip": None,
            # 清除待 re-merge 标记（fix-recovery-branch-anchor D3）：fallback
            # 重派后由新 implementer 正常收口，不得再被恢复链当「待 re-merge」处理。
            # （fix-fasttrack-recovery-resume 4.1 出口矩阵·例外）此清除**不涉及**
            # branch/implementer_run（二者保持原值，不新增清锚点），也**不消费**
            # _recovery_resume（恢复标记在 dispatch 入口一次性消费，此处不触碰）。
            "_repair_awaiting_remerge": False,
            # 清除 merge 顺延记账（code-review item e8d6c0b1c4c2）：经 merge-only
            # 重试失败 → _handle_merge_back_real_failure 转入 repair 车道 → repair
            # 再失败走本 fallback 的条目会带着 pending 记账回 ready，而派发前预清
            # 不覆盖这组字段；下一轮 implementing 期间 _recheck_inflight_deferred_merges
            # 会按超限判式误接手——branch 锚点已被派发清空时触发
            # mergeback_branch_anchor_missing 误告警，锚点在飞窗口内则对在飞轮
            # 分支提前发起 merge-only 重试。与 _repair_awaiting_remerge 清除同族：
            # fallback 重派后由新 implementer 正常收口，不再由恢复/重试链接手
            # （清除值形态对齐 queue.py 顺延摘除点）。
            "_merge_retry_pending": False,
            "_merge_retry_count": 0,
            "_merge_retry_first_at": None,
            # _retry_count 已由上方 bump_counters 原子递增并落盘，此处不再
            # 并入 update_spec（避免并发 fallback 间互相覆盖丢增量）。
        }
        if retries >= max_r:
            # fix-blocked-freeze-classification 3.1：重试耗尽收敛到 freeze_for_human
            # 单一入口（frozen + 人工升级告警成对写入），与 budget.py /
            # spec_integrity.py 同语义站点及 queue.py / fast_track.py 重试耗尽分支
            # 同口径——原手工 status=blocked 既无 frozen 标记也无成对告警，
            # admin_monitor 的 blocked_stuck 豁免判据一条不占，冷却期满会被按
            # stuck 自动召唤 admin run，与 full 车道同场景处置机制分裂。error
            # 内嵌「原状态 X」供 parse_orig_status 解冻还原。
            # 读取守卫（code-review item db8dcf54c94e，对齐同文件 af519c42ee6f/
            # 34f9abe6a1c4 既有宽口径降级）：本方法可能运行在 worker 的 except
            # 兜底内（4ba308cf06fe），裸调 read_one 若 flock IO 瞬时抛错会从
            # 失败收尾路径再冒出，跳过 freeze_for_human/_enqueue_front 全部
            # 收尾——重试耗尽冻结转人工不落地，spec 悬置。失败按缺省值收尾。
            try:
                orig_status = (self._pm.state_machine.read_one(spec_name) or {}).get(
                    "status"
                ) or "implementing"
            except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 链回退冻结转人工读取原状态失败 '{spec_name}'"
                    f"（按 'implementing' 缺省继续收尾）: {type(e).__name__}: {e}",
                )
                orig_status = "implementing"
            # 冻结转人工写前状态复查（code-review item 94d37693c953，对齐本方法
            # ready 回退分支 a5995960e313 同款守卫）：上方 orig_status 读取与
            # freeze_for_human 之间同样被本方法开头的 worktree cleanup 等 git IO
            # 拉长窗口——窗口内并发写者（admin/panel 处置、恢复链，此类处置不持
            # :repair 锁）推进 spec 时无条件冻结会裹住刚被人工推进的 spec、回退
            # 人工意图，需再解冻还原。已不在（None,"","implementing"）→ 放弃
            # 冻结、WARNING 留痕直接 return，与 ready 分支口径对齐；读取失败按
            # 上方既有宽口径守卫降级为 "implementing"，继续原路径收尾。
            if orig_status not in (None, "", "implementing"):
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 链回退冻结转人工放弃 '{spec_name}'：status 已被并发"
                    f"推进为 '{orig_status}'——跳过冻结（不裹住在飞/已推进状态）",
                )
                return
            # 终态 error 写盘前冻结复查（code-review item b8828565661f，见
            # _error_write_frozen_recheck，对齐 queue/fast_track 同族终态写点
            # 9eccfb685eed 口径）：上方 status 复查拦不住 FROZEN_FIELD 置位的
            # 并发冻结（冻结剥离只剥 status 键），freeze_for_human 的
            # extra_updates 并入同一原子写会把冻结 error 内嵌「原状态 X」的
            # 解冻还原锚点覆盖/裹入二次冻结——命中即保留冻结现场早退（交
            # 人工解冻接手）。
            if self._error_write_frozen_recheck(
                spec_name, "repair 链回退冻结转人工"
            ):
                return
            # 冻结收尾守卫（code-review item e8f1fac9cbc8，对齐同文件 66588fe4ac71
            # / _enqueue_front 851-860 守卫范式）：本方法可能运行在 worker 的
            # except 兜底内（4ba308cf06fe），freeze_for_human 裸调抛错会从失败
            # 收尾路径再冒出、穿出 worker 线程，冻结转人工不落地、spec 悬置。
            # 失败仅 WARNING 并改走下方 ready 重派路径兜底（admin_monitor 亦可兜底）。
            # 计数文案经 queue.freeze_counter_note 单点消费（code-review item
            # 693d588433fe，补齐该方法 docstring 声明覆盖面漏接的 repair 车道）：
            # 已试次数取真实计数器 retries，MUST NOT 硬编码为上限——越限形态
            # （retries > max_r，解冻未清零残留等历史成因）恒显上限值会与同事件
            # evidence 的 retries={retries} 自相矛盾、误导人工裁决（2026-11-08~10
            # cloud-phone 越限 4/3、5/3 形态实证）。方法内惰性 import：queue.py
            # 顶层反向 import 本文件（_max_retries 等），模块级引会成环（同文件
            # _fallback_after_repair 尾部 read_spec_mode 惰性 import 同款先例）。
            # import/计数文案守卫（code-review item 6f6e24668e9f，对齐同方法尾部
            # read_spec_mode 惰性 import 的 except Exception 降级范式）：惰性
            # import（queue 模块损坏等异常环境）与计数文案构建若裸跑，异常会从
            # 本失败收尾路径再冒出、穿出 worker 线程，_enqueue_front 被跳过，
            # spec 悬置 implementing 且无队列条目。失败仅 WARNING 并按缺省计数
            # 文案继续 freeze_for_human——缺省文案仍取真实计数器 retries/max_r
            # 并保留越限注明（域规则「冻结陈述取真实计数」），不编造计数。
            try:
                from core.pm_engine.dispatch.queue import freeze_counter_note

                counter_note = freeze_counter_note(retries, max_r)
            except Exception as note_exc:  # noqa: BLE001 —— import 失败不放大收尾
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 链回退冻结计数文案构建失败 '{spec_name}'"
                    f"（按缺省计数文案继续冻结转人工）: "
                    f"{type(note_exc).__name__}: {note_exc}",
                )
                counter_note = f"{retries}/{max_r} 轮" + (
                    "，已越限" if retries > max_r else ""
                )
            try:
                self._pm.state_machine.freeze_for_human(
                    spec_name,
                    error=(
                        f"原状态 {orig_status} · 实现尝试连续失败"
                        f"（{counter_note}，含 repair 通道）— 已冻结转人工，"
                        f"需人工检查。最近失败：{full_error[:400]}"
                    ),
                    signal_type="redispatch_loop_detected",
                    severity="major",
                    description=(
                        f"'{spec_name}' 实现尝试连续失败（{counter_note}，"
                        f"含 repair 通道）已达 agents.max_retries 上限，"
                        f"自动重试终止——已冻结转人工处置"
                    ),
                    evidence=(
                        f"spec={spec_name}; retries={retries}; max_retries={max_r}; "
                        f"final_error={full_error}"
                    ),
                    recommended_action=(
                        "检查实现/repair 失败根因；处置后解冻（unfreeze_spec 自动清零"
                        "计数）可重新获得自动修复机会"
                    ),
                    alert_callback=self._pm._send_human_escalation_alert,
                    extra_updates=updates,
                )
            except Exception as fz_exc:  # noqa: BLE001 —— 冻结失败不放大收尾
                self._pm.logger.warning(
                    "pm_engine",
                    f"repair 链回退冻结转人工失败 '{spec_name}'（改走 ready 重派"
                    f"路径兜底）: {type(fz_exc).__name__}: {fz_exc}",
                )
            else:
                self._pm.logger.error(
                    "pm_engine",
                    # 计数口径对齐 queue.py 同场景「（{retries}/{max_r}，…）」
                    # （code-review item 693d588433fe）：日志携带真实计数器值，
                    # 与冻结文案 counter_note 及 evidence 字段三方一致。
                    f"repair 链回退重试耗尽 '{spec_name}'"
                    f"（{retries}/{max_r}）：{full_error[:200]} — "
                    f"冻结转人工，不再重派",
                )
                return
        # 主写守卫（code-review item 66588fe4ac71，与同方法 bump_counters
        # 4ba308cf06fe / read_one db8dcf54c94e 既有守卫同款论证）：update_spec
        # 是真实 STATE IO（flock + read/write），而本方法是 repair 链三条失败
        # 路径的共同收尾（且可能运行在 worker 的 except 兜底内）——裸调若瞬时
        # 抛错：从 worker 正常失败路径发起时异常沿调用点上浮落入外层 except，
        # 整调一次本方法（_retry_count 被重复 bump、worktree 收尾/遗产登记
        # 重复执行）；从外层 except 内发起时异常穿出线程，_enqueue_front 被
        # 跳过，spec 悬置 implementing 且无队列条目。失败仅 WARNING 留痕并
        # 继续入队（状态未就绪时派发器会跳过该条目，入队无害，full_scan
        # 周期兜底）。
        # ready 回退写前状态复查（code-review item a5995960e313，对齐 queue.py
        # _handle_merge_back_real_failure 的 testing/implemented+活跃 tester 不
        # 降级守卫 fix-startup-double-dispatch）：本方法开头有 worktree cleanup
        # 等 git IO，判态（上方 read）与写盘窗口被拉长——窗口内并发写者（admin/
        # panel 处置、恢复链）推进 spec 时无条件 ready 覆写会回退已推进状态并
        # 重派实现。已不在 implementing（并发推进/冻结）→ 跳过覆写与入队仅留
        # 痕；读取失败按既有宽口径守卫降级，继续原路径收尾。
        try:
            _cur_status = (self._pm.state_machine.read_one(spec_name) or {}).get(
                "status"
            )
        except Exception as e:  # noqa: BLE001 —— 读取 IO 失败不放大收尾
            self._pm.logger.warning(
                "pm_engine",
                f"repair fallback ready 回退前状态复查失败 '{spec_name}'"
                f"（按原路径继续收尾）: {type(e).__name__}: {e}",
            )
            _cur_status = "implementing"
        if _cur_status not in (None, "", "implementing"):
            self._pm.logger.warning(
                "pm_engine",
                f"repair fallback 状态回写放弃 '{spec_name}'：status 已被并发"
                f"推进为 '{_cur_status}'——跳过 ready 覆写与重派入队（不回退在飞"
                f"状态）",
            )
            return
        # 终态 error 写盘前冻结复查（code-review item b8828565661f，同上方
        # 冻结转人工分支口径）：status 复查拦不住 FROZEN_FIELD 置位的并发
        # 冻结，ready 覆写会把冻结 error 内嵌「原状态 X」的解冻还原锚点抹掉
        # ——命中即保留冻结现场早退，跳过 ready 覆写与重派入队（交人工解冻
        # 接手）。
        if self._error_write_frozen_recheck(spec_name, "repair 链回退 ready 回退"):
            return
        try:
            self._pm.state_machine.update_spec(
                spec_name, {"status": "ready", "error": full_error, **updates},
            )
        except Exception as e:  # noqa: BLE001 —— 主写失败不放大收尾、不跳过入队
            self._pm.logger.warning(
                "pm_engine",
                f"repair fallback 状态回写失败 '{spec_name}'（保留现场继续入队，"
                f"等 full_scan 周期兜底）: {type(e).__name__}: {e}",
            )
        self._pm.logger.error(
            "pm_engine",
            f"repair 链回退 fallback '{spec_name}'：{full_error[:200]}",
        )
        # 回退通道按 spec 实现模式选择（fast-track 接入 repair lane 配套）：
        # fast-track spec 的 repair 失败回 fast-track 重派，不硬派 implementer
        try:
            from core.spec_mode import read_spec_mode

            channel = (
                "fast-track"
                if read_spec_mode(self._pm.project_root, spec_name) == "fast-track"
                else "implementer"
            )
        except Exception:
            channel = "implementer"
        # 入队守卫（code-review item e8f1fac9cbc8，对齐同文件 851-860 同款
        # try/except「失败等 full_scan 周期兜底」）：本方法是失败收尾（且可能
        # 运行在 worker 的 except 兜底内），_enqueue_front 裸调抛错会穿出
        # worker 线程，重派入队不落地、spec 悬置 implementing 且无队列条目。
        try:
            self._enqueue_front(spec_name, channel)
        except Exception as q_exc:  # noqa: BLE001 —— 入队失败不放大收尾
            self._pm.logger.warning(
                "pm_engine",
                f"repair fallback 重派入队失败 '{spec_name}'"
                f"（等 full_scan 周期兜底）: {type(q_exc).__name__}: {q_exc}",
            )

    def _repair_conflict_summary(self, spec_name: str, merge_info) -> dict:
        """构造 repair prompt 的冲突摘要（D5：spec 身份 + 冲突清单 + 方向说明）。

        不含原 worktree 地址类间接情报（agent 即在现场，冲突状态自查）。

        evo-inflight-spec-amendment-watch 1.3：附 ``amended_inflight``（主树
        已提交在飞修订提交短哈希列表，merge-back 侧检出时携带）——prompt 构建侧
        （_build_repair_prompt）据此增补「主树在飞修订根因」段；旧形态
        merge_info（测试替身/无字段）按未命中空列表处理。
        """
        # 轮次读取与归一收编模块级 _read_repair_round 单一落点（code-review
        # item b908297584cb；read_one 宽口径容错先例 c878d3945dbe：窄口径使
        # IO 异常沿调用点 _run_repair_worker 内层 try 外溢，被当成 repair
        # agent 派发异常放大为 fallback 全新重派）。本消费点为 prompt 信息
        # 性字段：读取失败（None）按 0 展示、不阻塞 repair 派发——None 的
        # 预算拒绝语义只属 _should_enter_repair/_dispatch_repair_lane 两闸门
        # （code-review item 0b2ea3802e98）。
        repair_round = _read_repair_round(self._pm, spec_name)
        return {
            "spec": spec_name,
            "merge_error": getattr(merge_info, "error", "") or "",
            "conflict_paths": list(getattr(merge_info, "conflict_paths", []) or []),
            "has_semantic_conflict": bool(getattr(merge_info, "has_semantic_conflict", False)),
            "repair_round": repair_round if repair_round is not None else 0,
            "amended_inflight": list(getattr(merge_info, "amended_inflight", []) or []),
        }
