"""rollback.py — R 失败回滚/诊断上报（refactor-giant-classes D1/D3/D5）。

原为 Dispatcher 的 4 个方法（`core/pm_engine/dispatch/_legacy.py`），
原样搬移为 mixin（方法体零改动）。含 2 个 staticmethod：

- `_honest_exit_gap`：测试经 ``Dispatcher._honest_exit_gap`` 类直调
  （`tests/test_honest_exit_convergence.py`），D3 须留类命名空间——mixin 上的
  staticmethod 经继承仍挂在类命名空间；
- `_dispatch_backoffed`：`admin_monitor.py` 生产类直调 `Dispatcher._dispatch_backoffed`
  （D3），同上经继承保留。

跨组协作仍经宿主实例 `self.<method>` / `self._pm.<method>`。
"""

from __future__ import annotations

import logging
import math
import re
import shlex
import time
from datetime import datetime, timezone

from core.pm_engine.dispatch.queue import WIP_DEFER_WINDOW_MINUTES, WIP_DEFER_MAX_ROUNDS
from core.state_machine import FROZEN_FIELD

# 模块级 logger（code-review item ba44c6896ccf）：``_dispatch_backoffed`` 是
# staticmethod（admin_monitor 类直调 + engine 别名复用），无 self._pm.logger
# 可用；非法退避值回退的留痕经此通道发出（形态对齐 spec_integrity/
# serving_reclaim 的模块级 ``fenixd.*`` logger 先例）。
_logger = logging.getLogger("fenixd.pm_engine.dispatch.rollback")


def _normalized_positive_float_value(cfg, key: str, default, pm):
    """浮点配置值级归一（本文件唯一归一落点）。

    自 ``_dispatch_rollback_backoff_seconds`` 的内联守卫链收敛而来
    （code-review item e486efb62fee）：bool 显式拒绝（f56862fd7372——
    float() 把布尔 true 折成 1.0 绕过非正/NaN/inf 全部守卫、false 走
    非正回退，行为不对称）、无法转数值拒绝、NaN/inf/非正数拒绝，非法值
    一律 WARNING 留痕回缺省（logger getattr 守卫，兼容仅注入 _get_config
    的测试替身；f5024c77c6e3 可诊断性）。

    与 ``queue.py`` ``_normalized_float_config`` 同一归一口径（该版
    docstring 亦自注与本读取器同口径），未直接复用因其存在可观察差异，
    合并时须参数化：WARNING 文案（共享版单条合并文案，本侧分原因三段式
    既有格式保持不变）；读取异常宽度（共享版仅捕 TypeError/ValueError，
    本侧读取器宽 except，b59a54cc9ed1）与下限策略（``max(1, int(v))``，
    77be0cfcbe43）不属值级归一、留在读取器/消费点。与 repair_lane
    ``_max_retries``/``_merge_breaker_threshold`` 读取器的 illegal 分支
    同款——归一规则多落点（queue int/float 两版、repair_lane 两读取器、
    本助手）调整时 MUST 同步，跨文件收敛超出本修复边界。
    """
    logger = getattr(pm, "logger", None)
    if isinstance(cfg, bool):
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（布尔不合法），"
                f"回退缺省 {default}: {cfg!r}",
            )
        return default
    try:
        v = float(cfg)
    except (TypeError, ValueError, OverflowError):
        # 巨大 int（合法 JSON/YAML 任意精度，如 10**400）送 float() 抛
        # OverflowError 同按非法值处置（code-review item f785f777dac2，口径
        # 对齐 backoff._coerce_finite_delay 851ba3eeed41）：否则异常逃出本
        # 归一助手（_dispatch_rollback_backoff_seconds 的宽 except 只包读取
        # 层），沿 _rollback_failed_dispatch 冒泡到外层 except 被记成泛化
        # 「State rollback failed」，状态复位/预算豁免/重派入队整段中止。
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法（无法转数值），"
                f"回退缺省 {default}: {cfg!r}",
            )
        return default
    if v != v or v in (float("inf"), float("-inf")) or v <= 0:
        if logger is not None:
            logger.warning(
                "pm_engine",
                f"配置 {key} 非法"
                "（NaN/inf/非正数均不合法），"
                f"回退缺省 {default}: {cfg!r}",
            )
        return default
    return v


# 退避窗上限封顶（code-review item c304c26d51fa）：归一链只拒绝布尔/不可转
# 数值/NaN/inf/非正数，有限大正值（如 1e300）穿透全部防线，经消费点
# ``max(1, int(v))`` 写入 ``_dispatch_backoff_until`` 后，消费者
# ``_dispatch_backoffed`` 的 isfinite 守卫只拦 inf、拦不住有限大值——
# until_f > time.time() 恒真，该 spec 的防振荡窗变成事实永久停派，正是
# 本文件注释中「持续损坏造成永久停派」要防的形态。上限取 24h：挡住
# 事实永久停派，同时给合法长退避留足空间。
_DISPATCH_BACKOFF_MAX_SECONDS = 24 * 3600


class RRollbackMixin:
    """R 失败回滚/诊断上报（design D1 表 B R 组）。"""

    @staticmethod
    def _honest_exit_gap(pm, spec_name: str, impl_result) -> list:
        """partial 收工的「缺口全部 ⊆ unattainable 申报」判定（诚实退出收敛）。

        返回非空列表 = 缺口确实存在且**每一项**都由结果文件顶层 ``unattainable``
        申报覆盖（如「需用户确认时机后重启 daemon」这类人工运维门控）；空列表 =
        无缺口、或存在未申报缺口、或申报含非法项（防 partial 洗白 / 防非法申报
        部分采信，仍按失败处置）。

        判据单点（fix-redispatch-loop-governance D1/D2b/D4）：收敛判定本体在
        ``core.run_task_track.honest_exit_convergence_gap``（内部即
        ``gap_from_result`` + ``parse_unattainable``），本方法为经 Dispatcher
        命名空间暴露的薄封装（既有调用点与测试经 ``Dispatcher._honest_exit_gap``
        类直调）。缺口口径 MUST 取结果文件，MUST NOT 回退主树 tasks.md 勾选
        （partial 收敛走不到 ``_sync_task_progress`` 回写路径，读主树会把已完成
        任务也算成缺口形成读侧自锁，2026-09-17 事故）。

        与 ``engine._task_completion_blocker`` 的诚实退出分支同判据（同一实现点）。
        判定异常一律返回空（fail-closed 按失败处置）。
        """
        try:
            from core.run_task_track import honest_exit_convergence_gap as _h

            return _h(impl_result or {}, pm.project_root, spec_name)
        except Exception as e:  # noqa: BLE001 — 判定异常按失败处置（不阻断收敛主流程）
            # WARNING 口径（code-review item 3600c1b5fba9）：fail-closed 返回空
            # 本身正确，但 DEBUG 级在默认日志面几乎不可见，事后对账无法区分
            # 「partial 未收敛」与「收敛判定器自身故障」。与同判据的另一消费点
            # engine.py ``_task_completion_blocker``（833f70ceec3a）的 WARNING
            # 口径对齐：携带 spec_name 与异常摘要。
            try:
                pm.logger.warning(
                    "pm_engine",
                    f"unattainable 收敛判定异常 '{spec_name}'（按失败处置）: "
                    f"{type(e).__name__}: {e}",
                )
            except Exception:
                pass
        return []

    @staticmethod
    def _dispatch_backoffed(spec: dict) -> bool:
        """判断 spec 是否处于派发退避期（派发基础设施失败后防振荡）。

        返回 True 表示本轮不可派发；条目保留在队列中，退避过期后自然恢复，
        配合 periodic full_scan 的 recovery 兜底最多延迟一个扫描周期。

        ``queue.py`` ``_dispatch_lock_conflict_pending`` 与本方法是同一字段
        ``_dispatch_backoff_until`` 的同一谓词（未到期→True），已收敛为单一
        落点（code-review item 5509191ec6d2；原双落点仅靠注释维系同步，
        非有限值守卫 591819346db7 落地时 queue 侧漂移成 inf 判 True /
        巨型 int 异常外溢）：queue 侧实例方法按 spec_name 自读状态（含读取
        IO 守卫）后委托本 staticmethod 判；本侧按条目 dict 判的签名是
        admin_monitor 类直调 ``Dispatcher._dispatch_backoffed`` 与 engine
        别名复用的依赖，保持不变。字段语义或过期判定调整只改本处，
        一致性由 tests/test_merge_back_spec_dir_guard.py 五类样本断言锁定。

        字段缺失（falsy）与字段非法（float() 失败）均按未退避放行；前者是
        正常缺省形态无留痕，后者经模块级 ``_logger`` WARNING 留痕（本方法
        为 staticmethod、无 self._pm.logger，见模块头部说明）。
        """
        until = spec.get("_dispatch_backoff_until")
        if not until:
            return False
        try:
            until_f = float(until)
        except (TypeError, ValueError, OverflowError):
            # 字段非法留痕（code-review item ba44c6896ccf）：回退 False（按
            # 未退避放行）方向合理——True 会因持续损坏造成永久停派——但
            # 静默吞掉会让防振荡窗失效且事后无法从日志区分「字段缺失」（
            # 上方 falsy 提前返回，正常缺省形态）与「字段损坏已放行」。
            # 与本文件 _dispatch_rollback_backoff_seconds 的非法值 WARNING
            # 口径对齐（01c0160765d2 可诊断性）。OverflowError 一并兜住
            # （外部直写的巨型 int 是合法 JSON，同 f785f777dac2 缺口）。
            _logger.warning(
                "spec %r 的 _dispatch_backoff_until 非法（%r，%s），"
                "按未退避放行本轮派发（防振荡窗对该条目失效）",
                spec.get("name"), until, type(until).__name__,
            )
            return False
        # 非有限守卫（code-review item 591819346db7，时间字段 isfinite 回退
        # 同 recovery.py afaa44a20ba8 先例）：inf 是合法 float、不触上方类型
        # except，却使比较恒 True——该 spec 被永久判为退避中（派发冻结）。
        # 按「损坏」WARNING 留痕回退 False（未退避放行），与上方分支同向；
        # NaN 比较恒 False 本无害，统一按损坏留痕不改变放行结果。
        if not math.isfinite(until_f):
            _logger.warning(
                "spec %r 的 _dispatch_backoff_until 非有限（%r），"
                "按未退避放行本轮派发（防振荡窗对该条目失效）",
                spec.get("name"), until_f,
            )
            return False
        # 上限判定下沉（code-review item 749280777aae）：24h 封顶原仅在写侧
        # _dispatch_rollback_backoff_seconds 消费点收口，其余写点（如锁冲突
        # 退避排程）写入的有限大值可穿透 isfinite 守卫使本判式恒真——在
        # 判定侧钳制剩余退避至多 24h，使封顶成为字段级不变式（到期自然恢复）。
        now = time.time()
        until_f = min(until_f, now + _DISPATCH_BACKOFF_MAX_SECONDS)
        return until_f > now

    def _dispatch_rollback_backoff_seconds(self) -> int:
        """派发异常回滚后的防振荡退避窗（秒）。

        可配 ``pm.dispatch_rollback_backoff_seconds``，默认 300s
        （code-review item 7b281a0886ea：原硬编码 +300 与可配置的
        ``pm.dispatch_backoff_schedule`` 双源不统一，调参/行为诊断困难）。
        非正数/非法值回退缺省；布尔显式拒绝（对齐 repair_lane
        ``_merge_breaker_threshold`` 归一口径）。

        值级归一守卫链单点收敛在模块级 ``_normalized_positive_float_value``
        （本文件唯一归一落点，与 ``queue._normalized_float_config`` 的口径
        关系及未复用原因见其 docstring）；本方法只保留两条差异轴——读取
        层宽 except（b59a54cc9ed1）与消费点下限 ``max(1, int(v))``
        （77be0cfcbe43）。
        """
        default = 300
        key = "pm.dispatch_rollback_backoff_seconds"
        try:
            cfg = self._pm._get_config(key, default)
        # 配置读取层任何异常（IO/键结构等，不限值错误）均不阻断回滚主流程
        # （code-review item b59a54cc9ed1）：此前仅捕 TypeError/ValueError，
        # 其余异常会从 _rollback_failed_dispatch 调用点冒泡到外层 except，
        # 被记成泛化「State rollback failed」，状态复位与重派入队整段中止。
        # （读取异常宽度是本读取器与 queue._normalized_float_config 的差异
        # 轴之一：共享版仅捕 TypeError/ValueError，此处有意放宽。）
        except Exception as cfg_exc:  # noqa: BLE001 —— 读取异常回退缺省
            logger = getattr(self._pm, "logger", None)
            if logger is not None:
                logger.warning(
                    "pm_engine",
                    f"配置 {key} 读取异常，"
                    f"回退缺省 {default}: {type(cfg_exc).__name__}: {cfg_exc}",
                )
            return default
        # 下限在消费点收口（与 queue 归一版消费点的 max(下限, ·) 同式）：
        # 亚秒正值下限保护（code-review item 77be0cfcbe43），int 截断会把
        # 0<v<1 压成 0，退避窗立即过期、防振荡静默失效，故至少保留 1 秒。
        v = _normalized_positive_float_value(cfg, key, default, self._pm)
        # 上限封顶（code-review item c304c26d51fa，常量定义见模块级
        # _DISPATCH_BACKOFF_MAX_SECONDS）：超出即 WARNING 留痕回退缺省，
        # 与既有非法值/读取异常守卫同向（logger getattr 守卫兼容仅注入
        # _get_config 的测试替身）。
        if v > _DISPATCH_BACKOFF_MAX_SECONDS:
            logger = getattr(self._pm, "logger", None)
            if logger is not None:
                logger.warning(
                    "pm_engine",
                    f"配置 {key} 超上限（>{_DISPATCH_BACKOFF_MAX_SECONDS}s "
                    "会造成事实永久停派），"
                    f"回退缺省 {default}: {cfg!r}",
                )
            return default
        return max(1, int(v))

    def _frozen_recheck_core(
        self,
        spec_name: str,
        recheck_failed_warning: str,
        frozen_warning: str,
    ) -> bool:
        """写前冻结复查无文案内核（030f2c204875/65c856d3eda4 判据单点收敛）。

        ``_rollback_frozen_recheck``（回滚车道）与 ``_emit_mergeback_alert``
        （mergeback 上报车道）的写前冻结复查原为两处同构实现，仅 WARNING
        文案不同——冻结判据语义调整时需两处同步、漂移即两车道对并发冻结
        的防护行为分叉，收敛于此：read_one 读取 → 读取异常按放弃处置 →
        FROZEN_FIELD 判态 → WARNING 留痕。

        前置读取独立守卫（code-review item bbaa265dc097，与
        _rollback_write_guarded 写后复核 cc7d8852cda8 同口径）：复查读取
        抛错（IO 抖动/权限）不得冒泡中断调用方主流程；读取失败时无法确认
        冻结状态，按 frozen 同款处置保守放弃状态写（写在冻结现场上属最坏
        结局，交 full_scan recovery 兜底）。

        两条 WARNING 文案由调用方传入（车道语义不同，各自原文案就地保留）；
        ``recheck_failed_warning`` 中的 ``{exc}`` 占位符由内核以「异常类型:
        异常消息」替换（用 replace 而非 format：调用方拼入的 spec 名/文案
        本身含花括号时不受影响）。

        Returns: True = 已冻结（或复查读取失败、无法确认冻结状态），调用方
        放弃本段状态写；False = 未冻结，调用方继续状态写。
        """
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as recheck_exc:  # noqa: BLE001 —— 复查读取失败按放弃处置
            self._pm.logger.warning(
                "pm_engine",
                recheck_failed_warning.replace(
                    "{exc}", f"{type(recheck_exc).__name__}: {recheck_exc}"
                ),
            )
            return True
        # STATE 坏条目防御（code-review item 35ff39139572，对齐 promotion.py
        # 8bddd0b8889d / family.py 48e4948b4a9c 范式）：read_one 返回非 dict
        # 真值脏条目（or {} 只兜 None）时 .get 抛 AttributeError，使「复查读取
        # 失败按 frozen 同款保守放弃」的守卫契约失效。非 dict 即冻结态未知，
        # 按读取失败同口径复用调用方文案 WARNING 后保守返回 True（放弃写）。
        if not isinstance(entry, dict):
            self._pm.logger.warning(
                "pm_engine",
                recheck_failed_warning.replace(
                    "{exc}", f"STATE 条目非 dict（脏值，{type(entry).__name__}）"
                ),
            )
            return True
        if not entry.get(FROZEN_FIELD):
            return False
        self._pm.logger.warning("pm_engine", frozen_warning)
        return True

    def _rollback_frozen_recheck(self, spec_name: str, agent_type: str) -> bool:
        """回滚写盘前的冻结复查（code-review item 030f2c204875）。

        ``_rollback_failed_dispatch`` 开头 read_one 的 status 判态与 update_spec
        落盘之间无原子性：窗口内 spec 被并发 freeze_for_human 冻结时，回滚写会
        落在冻结现场上——冻结剥离（state_machine._apply_updates_entry）只剥
        status 键且 update_spec 仍返回 True，error 写入/清空照常生效、会覆盖
        内嵌「原状态 X」的冻结 error，人工解冻经 parse_orig_status 无法还原
        （f3a8a1249ede/a5e1c9319ad4 系列在其余失败处置站点系统性防护的同型
        并发窗口，本方法此前完全未设防）。本守卫取「先复查冻结标记再写」的
        最小侵入修法（state_machine 无 status 条件写公开原语；applied_out 的
        锁内 _stripped 信号需改 update_spec 调用签名，既有测试桩按
        ``(name, updates)`` 直替不可用）：复查发现 frozen 即放弃回滚写与重派
        入队，冻结现场原样保留待人工解冻。

        判据已收敛于 ``_frozen_recheck_core``（与 _emit_mergeback_alert 共用
        单点），本方法只保留回滚车道原文案。

        Returns: True = 复查发现已冻结（或复查读取失败、无法确认冻结状态），
        调用方直接返回（不写盘、不入队）。
        """
        return self._frozen_recheck_core(
            spec_name,
            # 复查读取抛错若冒泡到 _rollback_failed_dispatch 外层 except，
            # 会被记成泛化「State rollback failed」掩盖中断点——由内核独立
            # 守卫并留本车道 WARNING（bbaa265dc097）。
            f"Rollback pre-write recheck failed for '{spec_name}' "
            f"({agent_type}): 冻结复查读取异常（{{exc}}）"
            "——无法确认冻结状态，放弃回滚写与重派入队，"
            "复位未执行，待 full_scan recovery 兜底",
            f"Rollback abandoned for '{spec_name}' ({agent_type}): 写盘前复查"
            "发现已冻结——放弃回滚写与重派入队，冻结现场保留待人工解冻还原",
        )

    def _rollback_write_guarded(
        self,
        spec_name: str,
        agent_type: str,
        updates: dict,
        expected_status: str | None = None,
    ) -> bool:
        """回滚状态写 + 并发冻结防护 + 返回值核对（code-review item 030f2c204875）。

        四段收口（verifier/implementer 分支共用；两分支写均带 status 键与
        error 清空语义）：

        - 写前复查：``_rollback_frozen_recheck`` 发现 frozen 即放弃整段回滚；
        - 写前 status 复查（code-review item c72e82c5815a，对齐 repair_lane
          ``_fallback_after_repair`` ready 回退分支 a5995960e313 同款守卫）：
          ``expected_status`` 非空时重读 status——分支判态（
          _rollback_failed_dispatch 开头 read_one）与写盘之间隔着预算豁免
          记账、get_reuse_record 探测等 STATE/git IO，窗口内并发写者（admin/
          panel 处置、恢复链）推进 spec 时无条件写会回退已推进状态并重派
          入队。已偏离前置判态（且非 None/""）→ 放弃回滚写与重派入队仅留
          WARNING；复查读取失败按宽口径守卫降级为前置判态继续原路径收尾
          （不放大处置，与 a5995960e313 降级口径一致）；
        - update_spec 返回值核对：False = 条目缺失/原子写失败，复位未生效
          （此前返回值未核对，复位失败仍继续入队重派）；
        - 写后复核：写前复查与写锁之间的残余窗口由「frozen 且 error 为 None」
          实锤识别——frozen 条目的 error 恒非 None（freeze_spec/freeze_for_human
          写入必带文案），None 只可能来自本回滚的清空，WARNING 留痕供人工
          核对解冻（原始冻结文案已不可恢复）；frozen 且 error 非空 = 冻结写
          落在回滚写之后、冻结现场完整。

        update_spec 本体独立 try/except（code-review item ab4e2ca2638f，与同
        方法读取层 bbaa265dc097/cc7d8852cda8/8db6f4463d58 三处独立守卫同口径）：
        STATE 文件 flock/IO 瞬时异常若裸冒到 _rollback_failed_dispatch 外层
        except 会被记成泛化「State rollback failed」，中断点不可对账——记独立
        WARNING（携带 agent_type 与「复位未生效，待 full_scan recovery 兜底」
        语义）后按既有 False 返回语义放弃。

        仅适用带 status 键、error 清空语义的分支；spec-review 分支写不含
        status 键（冻结剥离对它无信号）、error 为非空业务文案（error-None
        判据不成立），只取写前复查（见分支内注释）。

        Returns: True = 回滚写已生效且未检出冻结，调用方继续留痕与重派入队；
        False = 已放弃（写前冻结/写前 status 偏离/写失败/写后检出冻结），
        调用方直接返回。
        """
        if self._rollback_frozen_recheck(spec_name, agent_type):
            return False
        if expected_status is not None:
            # 写前 status 复查（c72e82c5815a）：判态与写盘窗口内并发推进防护，
            # 已偏离即放弃回滚写与重派入队（放弃路径仅留 WARNING，返回语义
            # 与既有 False 出口一致——调用方直接返回）。
            try:
                cur_status = (
                    self._pm.state_machine.read_one(spec_name) or {}
                ).get("status")
            except Exception as status_read_exc:  # noqa: BLE001 —— 复查读取失败不放大处置
                self._pm.logger.warning(
                    "pm_engine",
                    f"Rollback pre-write status recheck failed for '{spec_name}' "
                    f"({agent_type}): {type(status_read_exc).__name__}: "
                    f"{status_read_exc}——按分支前置判态 '{expected_status}' "
                    "继续原路径收尾",
                )
                cur_status = expected_status
            if cur_status not in (None, "", expected_status):
                self._pm.logger.warning(
                    "pm_engine",
                    f"Rollback abandoned for '{spec_name}' ({agent_type}): 写盘前"
                    f"复查发现 status 已被并发推进为 '{cur_status}'（分支前置判态 "
                    f"'{expected_status}'）——放弃回滚写与重派入队，不回退在飞"
                    "状态，仅留痕",
                )
                return False
        try:
            write_ok = self._pm.state_machine.update_spec(spec_name, updates)
        except Exception as write_exc:  # noqa: BLE001 —— 写层独立守卫不炸外层
            # 写层独立守卫（ab4e2ca2638f）：flock/IO 瞬时异常独立留痕，中断点
            # 可对账；复位未生效即不重派（full_scan recovery 兜底），与下方
            # 返回 False 出口语义一致。
            self._pm.logger.warning(
                "pm_engine",
                f"Rollback write failed for '{spec_name}' ({agent_type}): "
                f"update_spec 抛错（{type(write_exc).__name__}: {write_exc}），"
                "复位未生效——跳过重派入队，待 full_scan recovery 兜底",
            )
            return False
        if not write_ok:
            self._pm.logger.warning(
                "pm_engine",
                f"Rollback write failed for '{spec_name}' ({agent_type}): "
                "update_spec 返回 False（条目缺失/原子写失败），复位未生效"
                "——跳过重派入队",
            )
            return False
        try:
            post = self._pm.state_machine.read_one(spec_name) or {}
        except Exception as post_exc:  # noqa: BLE001 —— 复核失败不推翻复位成果
            # 写后复核独立守卫（code-review item cc7d8852cda8）：复位写已生效
            # （update_spec 返回 True），此处的复核读取抛错（IO 抖动/权限）若
            # 冒泡到外层 except 会被记成误导性「State rollback failed」——
            # 事后对账会把已复位误读为复位失败，且后续重派入队被跳过。读取
            # 异常时记独立 WARNING：复位已生效、冻结复核未完成、重派入队
            # 照常执行（写前复查与写锁之间的残余并发冻结窗口由 full_scan
            # recovery 兜底），不越过本复核点炸外层。
            self._pm.logger.warning(
                "pm_engine",
                f"Rollback post-write recheck failed for '{spec_name}' "
                f"({agent_type}): 复位写已生效，冻结复核未完成，重派入队"
                f"照常执行: {type(post_exc).__name__}: {post_exc}",
            )
            return True
        # STATE 坏条目防御（code-review item 35ff39139572，对齐 promotion.py
        # 8bddd0b8889d / family.py 48e4948b4a9c 范式）：read_one 返回非 dict
        # 真值脏条目（or {} 只兜 None）时 .get 抛 AttributeError，会落入外层
        # except 被记成泛化「State rollback failed」并使重派入队被跳过。非 dict
        # 即冻结态未知，按上方读取异常同口径（复核未完成：复位写已生效、重派
        # 入队照常执行）WARNING 留痕后返回 True。
        if not isinstance(post, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"Rollback post-write recheck incomplete for '{spec_name}' "
                f"({agent_type}): STATE 条目非 dict（脏值，{type(post).__name__}）"
                "——复位写已生效，冻结复核未完成，重派入队照常执行",
            )
            return True
        if not post.get(FROZEN_FIELD):
            return True
        if post.get("error") is None:
            self._pm.logger.warning(
                "pm_engine",
                f"Rollback raced concurrent freeze for '{spec_name}' "
                f"({agent_type}): status 写被冻结剥离但 error 清空已生效，"
                "冻结 error（内嵌原状态）疑被覆盖——须人工核对解冻还原",
            )
        else:
            self._pm.logger.info(
                "pm_engine",
                f"Rollback applied then frozen for '{spec_name}' "
                f"({agent_type}): 冻结写落在回滚写之后、冻结现场完整"
                "——跳过重派入队",
            )
        return False

    def _rollback_failed_dispatch(self, spec_name: str, agent_type: str, exc: Exception):
        """派发/执行异常时回滚滞留中间态的 spec 到可重试态（fix: 伪 bug 卡死）。

        - implementer 失败：implementing → ready，清空 run 字段；error 置 None 以便
          full_scan 的 spec_ready recovery 再次拾起（错误详情记入 _last_dispatch_error）。
        - verifier 失败：testing → implemented，清 tester_run；error 置 None 以便
          恢复拾取（错误详情记入 _last_dispatch_error，与 implementer 分支同口径）；
          实现保留（不重实现）。
        设置 _dispatch_backoff_until（默认 5 分钟，可配
        ``pm.dispatch_rollback_backoff_seconds``）吸收 inotify 触发的即时重派振荡；
        重试由队列条目 + full_scan recovery 兜底（最长 30 分钟窗口）。
        """
        try:
            try:
                spec_entry = self._pm.state_machine.read_one(spec_name)
            except Exception as read_exc:  # noqa: BLE001 —— 前置读取失败不炸外层
                # 前置读取独立守卫（code-review item bbaa265dc097，与
                # _rollback_write_guarded 写后复核 cc7d8852cda8 同口径）：
                # 本读取抛错（IO 抖动/权限）若裸冒到外层 except 会被记成
                # 泛化「State rollback failed」，状态复位、预算豁免、重派入队
                # 整段中止且中断点不可对账。记 WARNING 后按既有失败路径返回
                # （跳过回滚，复位未执行，full_scan recovery 兜底）。
                self._pm.logger.warning(
                    "pm_engine",
                    f"派发失败回滚：spec='{spec_name}' 前置读取失败 "
                    f"agent_type={agent_type!r}（{type(read_exc).__name__}: "
                    f"{read_exc}）——跳过回滚，复位未执行，仅留痕待 "
                    "full_scan recovery 兜底",
                )
                return
            if not spec_entry:
                # spec 条目缺失/读取为空（并发删除或状态读取异常，code-review item
                # 729c57c474d7）：不再静默返回——与 01c0160765d2 的可诊断性口径一致，
                # 事后对账可确认回滚被跳过而非未触发。
                self._pm.logger.info(
                    "pm_engine",
                    f"派发失败回滚：spec='{spec_name}' 条目缺失/读取为空 "
                    f"agent_type={agent_type!r}（跳过回滚，仅留痕）",
                )
                return
            # STATE 坏条目防御（code-review item 35ff39139572，对齐 promotion.py
            # 0cb888949edb / family.py 48e4948b4a9c 范式）：read_one 返回非 dict
            # 真值脏条目时 .get 抛 AttributeError，直接落入外层 except 被记成
            # 泛化「State rollback failed」，预算豁免、状态复位、重派入队整段
            # 中止——正是本方法各独立守卫要防住的形态。非 dict 按「条目缺失」
            # 口径 WARNING 留痕后返回，复位未执行，待 full_scan recovery 兜底。
            if not isinstance(spec_entry, dict):
                self._pm.logger.warning(
                    "pm_engine",
                    f"派发失败回滚：spec='{spec_name}' STATE 条目非 dict（脏值，"
                    f"{type(spec_entry).__name__}），无法判态——跳过回滚，复位"
                    f"未执行，仅留痕待 full_scan recovery 兜底",
                )
                return
            status = spec_entry.get("status")
            # 退避窗求值独立守卫（code-review item 8db6f4463d58）：配置消费
            # （读取层/值级归一）抛异常时不跳外层 except，按缺省窗 300s 回退
            # ——保证下方分支判态与未覆盖组合 WARNING（01c0160765d2）先于
            # 配置消费保留留痕，事后对账可区分「配置值级问题」与「分支逻辑
            # 问题」，异常爆炸半径不越过本求值点。
            now_ts = int(datetime.now(timezone.utc).timestamp())
            try:
                backoff_until = now_ts + self._dispatch_rollback_backoff_seconds()
            except Exception as backoff_exc:  # noqa: BLE001 —— 回退缺省退避窗
                self._pm.logger.warning(
                    "pm_engine",
                    f"派发失败回滚：退避窗配置消费异常"
                    f"（{type(backoff_exc).__name__}: {backoff_exc}），"
                    "回退缺省 300s，分支判态与留痕继续",
                )
                backoff_until = now_ts + 300
            if agent_type == "verifier" and status == "testing":
                # error 置 None（code-review item 5d15a55cbce8，与 implementer
                # 分支同口径）：非空 error 对 implemented 态恢复/展示路径是额外
                # 噪声源，失败详情改记结构化字段 _last_dispatch_error，两条回滚
                # 车道对 error 字段语义一致。
                # 并发冻结防护与返回值核对收口到 _rollback_write_guarded
                # （code-review item 030f2c204875）：判态后直写会把 error: None
                # 落到窗口内并发的冻结现场上（冻结剥离只剥 status 键），覆盖
                # 内嵌「原状态 X」的冻结 error、破坏人工解冻还原。
                if not self._rollback_write_guarded(
                    spec_name,
                    agent_type,
                    {
                        "status": "implemented",
                        "tester_run": None,
                        "error": None,
                        # 异常全文截断（code-review item 34e4f7fd9c2c，与同文件
                        # 既有截断口径 str(exc)[:80]/[:120]、merge_error [:120]
                        # 对齐）：深层链式异常（携带完整 stderr/堆栈）无界写入
                        # 会膨胀 STATE 条目拖累每次 read_all。
                        "_last_dispatch_error": (
                            f"Verification dispatch failed (retryable): {str(exc)[:200]}"
                        ),
                        "_dispatch_backoff_until": backoff_until,
                    },
                    # 写前 status 复查（code-review item c72e82c5815a）：前置
                    # 判态 testing，窗口内被并发推进即放弃回滚写与重派入队。
                    expected_status="testing",
                ):
                    return
                self._pm.logger.warning(
                    "pm_engine",
                    f"Rolled back '{spec_name}' testing → implemented (verifier never started): {exc}",
                )
                # 重入队前先幂等摘除本 spec 的 verify 单飞登记（code-review item
                # 056f6fb5e7d7）：本方法在 worker 的 except 段被同步调用，登记
                # 仍在其出队分流内置位、要到 worker finally 才摘除（queue.py），
                # 此窗口内 _enqueue 的单飞守卫必然拒绝重入队——docstring 承诺的
                # 「队列条目 + full_scan recovery」两腿中前者结构性恒不生效，
                # 且每次留下误导性守卫 WARNING（backoff.py 的 infra-retry 定时器
                # 已用延迟盖窗规避同型交互，本同步路径改用先摘除）。摘除语义=
                # 与 worker finally 的 discard 合并（finally 再摘为幂等 no-op）：
                # 异常路径上原验证 run 已终止，摘除到新条目真正出队之间不存在
                # 双在飞——新条目出队另受 _dispatch_entry_ready 状态守卫与
                # _dispatch_backoffed 退避门把关（退避期内条目保留队列不丢）。
                # getattr 兼容仅注入部分属性的测试替身；锁段与登记/摘除既有
                # 纪律一致（_queue_lock 为 RLock，本方法无调用方持该锁）。
                _active_verifies = getattr(self, "_active_verifies", None)
                if _active_verifies is not None:
                    # _queue_lock 同样 getattr 兼容（code-review item
                    # 3c3603ebbcb5）：替身只注入 _active_verifies 时裸访问锁，
                    # AttributeError 会跳到外层 except 被记成「State rollback
                    # failed」且跳过后续回滚步骤；锁缺失则跳过摘除（生产
                    # Dispatcher 恒有锁，行为不变）。
                    lock = getattr(self, "_queue_lock", None)
                    if lock is not None:
                        with lock:
                            _active_verifies.discard(spec_name)
                # 入队独立守卫（code-review item 01bfb767effe，与 implementer 分支
                # 同款）：_enqueue 若裸露在大 try 内，队列写入抛错（锁/IO）会跳到
                # 外层 except 记误导性「State rollback failed」（尽管上方 update_spec
                # 已把 spec 复位 implemented）且重派条目静默丢失。守卫实现收敛进
                # _requeue_after_rollback（code-review item d4b93ed8ad92）：失败
                # 如实记 ERROR，不覆盖状态复位成果（full_scan recovery 兜底）。
                self._requeue_after_rollback(spec_name, "verifier", "implemented")
            elif agent_type == "spec-review" and status == "reviewing":
                # 评审 worker 异常回滚（fix-spec-review-blocking-dispatch 1.8
                # 双保险）：四步链之外异常时 spec 可能停在 reviewing 且
                # reviewer_run 未被推进——清锚点、保持 reviewing。异常来源分流
                # （code-review item acb5a1fddf36 文档对齐）：快照/日志路径异常
                # 发生在 dispatch_review 内，由 _run_spec_review_worker 函数内
                # 显式收口清锚点+退避+重新入队；构造 SpecReviewManager 失败发生
                # 在该函数 try 之前（构造在释放前），不进其显式收口、沿
                # _run_agent_worker 外层 except 落到本分支。MUST NOT 在此处重新
                # 入队：快照路径异常已由 worker 显式入队（tasks 1.8），构造失败
                # 则由 recovery 的 reviewing 分支兜底拾取——此处重入队会双入队
                # 导致无限重派（worker 异常 → 入队 → 再 worker 异常 → 再入队…）。
                # 未入队的残余场景由 recovery 的 reviewing 分支兜底拾取。
                # 派发退避与另两条回滚车道同口径（code-review item
                # 9d6d6fc2cbf4）：reviewing 的恢复链（recovery 重触发
                # spec_reviewing → _enqueue → _process_queue）同样经
                # _dispatch_backoffed 门——缺退避字段该门恒放行，构造失败/
                # 快照路径异常这类常确定性复现的派发异常会按恢复扫描节奏
                # 无节流 rollback→重触发循环。条目退避期内留队列、过期自然
                # 恢复（_dispatch_backoffed 既有语义）。
                # 并发冻结防护（code-review item 030f2c204875）：本分支写不含
                # status 键——冻结剥离对它无信号（error/reviewer_run 会照常
                # 生效，覆盖冻结 error 与冻结时保全的 reviewer_run 锚点），写后
                # 复核的 error-None 判据亦不成立（本分支 error 为非空业务
                # 文案），故只取写前复查：发现冻结即放弃整段写，残余竞态窗口
                # 收敛到复查读与写锁之间。
                if self._rollback_frozen_recheck(spec_name, agent_type):
                    return
                # 返回值核对（code-review item 90b4004274a9，与 verifier/
                # implementer 分支 _rollback_write_guarded 内的返回值核对段
                # 同口径）：False = 条目缺失/原子写失败，reviewer_run/error
                # 均未落盘——不记成功回滚文案，改记「复位未生效」WARNING。
                # 本分支写不含 status 键、error 为非空业务文案，不能走
                # _rollback_write_guarded 的写后复核，故只 inline 返回值核对；
                # 状态保持 reviewing，恢复仍由 recovery 的 reviewing 分支兜底。
                # 写层独立守卫（code-review item ab4e2ca2638f，与
                # _rollback_write_guarded 写层守卫及同方法读取层三处独立守卫
                # 同口径）：本分支 update_spec 裸调，STATE 文件 flock/IO 瞬时
                # 异常会穿到 _rollback_failed_dispatch 外层 except 被记成泛化
                # 「State rollback failed」，中断点不可对账——独立 try 携
                # agent_type 留 WARNING（复位未生效，待 full_scan recovery
                # 兜底），中断点可对账。
                try:
                    _sr_write_ok = self._pm.state_machine.update_spec(
                        spec_name,
                        {
                            "reviewer_run": None,
                            # 异常全文截断（code-review item 69556ca1095c，口径
                            # 对齐同文件 34e4f7fd9c2c 既有 STATE 写点
                            # str(exc)[:200]）：深层链式异常（携带完整 stderr/
                            # 堆栈）无界写入会膨胀 STATE 条目拖累每次 read_all。
                            "error": f"spec-review-incomplete: dispatch exception: {str(exc)[:200]}",
                            "_dispatch_backoff_until": backoff_until,
                        },
                    )
                except Exception as sr_write_exc:  # noqa: BLE001 —— 写层守卫不炸外层
                    self._pm.logger.warning(
                        "pm_engine",
                        f"Rollback write failed for '{spec_name}' ({agent_type}): "
                        f"update_spec 抛错（{type(sr_write_exc).__name__}: "
                        f"{sr_write_exc}），复位未生效（reviewing 恢复仍由 "
                        "recovery 兜底）",
                    )
                    return
                if not _sr_write_ok:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"Rollback write failed for '{spec_name}' ({agent_type}): "
                        "update_spec 返回 False（条目缺失/原子写失败），复位未生效"
                        "（reviewing 恢复仍由 recovery 兜底）",
                    )
                    return
                self._pm.logger.warning(
                    "pm_engine",
                    f"Rolled back '{spec_name}' reviewing（评审 worker 异常，"
                    f"清理锚点待恢复拾取）: {exc}",
                )
            elif agent_type in ("implementer", "fast-track") and status == "implementing":
                # 死亡 run 豁免（fix-budget-counting-semantics D1）：异常路径＝
                # run 无收工结果产出（进程消失/零输出/网关链路耗尽），回退本次
                # 启动的预算计数。计数在 worker 启动处先行递增，此处补偿回退。
                # run_reason 传入 exc 信息（派发异常不属监督超时/停滞，应豁免）。
                #
                # 隔离（code-review item a986aab6fa9d）：豁免是**尽力而为的记账**
                # （bump_impl_budget / bump_budget_exempt_runs 均写状态文件），若它
                # 自己抛异常（状态文件锁/IO、_impl_run_budget_used 读取失败），
                # 控制流会直接跳到外层 except，使下面的
                # update_spec(→ready)/_last_dispatch_error/_enqueue **永远执行不到**
                # ——spec 卡在 implementing 且无队列条目，正是本方法要修复的故障。
                # 故必须独立 try/except，让豁免失败不能中止回滚。
                # exempt_applied 标记（code-review item 6d56aa5de387）：审计日志
                # 无条件落盘，须携带豁免是否实际生效，否则记账失败（状态文件
                # 锁/IO 异常）时对账会把未生效的豁免当作已豁免。
                # 结果判定（code-review item 963d40154301）：_exempt_dead_run_budget
                # 对拒绝/幂等跳过/记账异常三条未生效路径均静默 return、不抛异常，
                # 仅凭本处 except 判不出未生效——改按其返回指纹置标记，并把指纹
                # 附进审计行，供与 budget.py 内部拒绝/跳过 WARNING/INFO 交叉对账。
                exempt_applied = False
                exempt_result = None
                try:
                    exempt_result = self._pm._exempt_dead_run_budget(
                        spec_name,
                        f"dispatch exception: {str(exc)[:80]}",
                        # 恒真条件死代码删除（code-review item 2c45294d273b）：
                        # exc 形参类型为 Exception 且仅异常路径被调用，实例恒为
                        # 真值，if exc 的 else None 不可达——与下方审计行无条件
                        # str(exc) 的取值口径对齐。
                        run_reason=str(exc),
                    )
                    exempt_applied = exempt_result == "applied"
                except Exception as exempt_exc:  # noqa: BLE001 —— 记账失败不阻塞回滚
                    self._pm.logger.warning(
                        "pm_engine",
                        f"budget exempt failed for '{spec_name}'（按未豁免继续回滚）: "
                        f"{type(exempt_exc).__name__}: {exempt_exc}",
                    )
                self._pm.logger.info(
                    "pm_engine",
                    f"budget_exempt_audit: spec={spec_name}, "
                    f"dispatch_exception, exempt_applied={exempt_applied}, "
                    f"exempt_result={exempt_result}, "
                    f"exc={str(exc)[:120]}, "
                    f"run_reason={str(exc)[:80]}",
                )
                # fix-run-hang-amplification 2.5：update_spec 增量更新——此处只清
                # error 与 run 字段，_impl_diagnosis 结构化诊断 MUST NOT 被清除
                # （重派 attempt 需继承上轮诊断）。
                # （fix-fasttrack-recovery-resume D5 区分注释）本处清锚点属**有意回滚**
                # ——run **从未启动**（dispatch 异常），`_recovery_resume` 尚未被消费、
                # 锚点亦非本轮产出。MUST NOT 消费该标记（保持原值），使其在原样重派
                # 时仍可被 dispatch 入口消费；清 implementer_run 只是剥除从未启动的
                # run 留下的空壳字段。
                # branch 条件清空（code-review item 95108482c6c5）：branch 是续做
                # 锚点链的一环——queue.py 两条派发分支（implementer/fast-track）
                # 均按 `branch if _recovery_resume else None` 解析续做载体 pre_wt。
                # 本轮若是 recovery 续做重派（标记待消费 + branch 指向上一轮保留
                # 分支），且异常发生在标记消费之前（ensure_spec_committed/预算
                # 计数/载体解析均在续做判定前执行，抛错即入本回滚），无条件清
                # branch 会让下轮消费侧取到 pre_wt=None，静默退化成全新 worktree
                # 派发、保留分支脱锚。故与 fast_track._downgrade_fast_track_scale
                # 的 D4 口径一致：标记在位时 MUST NOT 清空 branch（载体缺失/不可用
                # 时消费侧 resolve_resume_site 自会降级为全新派发，保留无副作用）；
                # 无标记时 branch 属上一轮空壳/陈旧锚点，照常清除。
                resume_pending = bool(spec_entry.get("_recovery_resume"))
                if not resume_pending:
                    # code-review item 6dc9a7a4fc4e：单凭标记判「续做轮」只对
                    # **消费前**的派发期异常成立（上方 D5 注释前提的适用边界）——
                    # 标记已在 queue.py 两条派发分支入口被一次性消费（置 None，
                    # 先于 worker 启动），run 启动后中途异常沿 worker 外层 except
                    # 进入本方法时标记恒缺，仅按标记会把本轮续做轮误判成普通轮、
                    # 无条件清空 branch——而它正是本轮续做在用的保留分支锚点，
                    # 清后续做链静默降级为全新派发。补判据：消费侧在 worker 启动
                    # 前已 mark_reused(..., recovery=True) 登记（design D6 来源
                    # 标记，仅续做命中轮在场；普通轮/跨 attempt 复用无此键，且
                    # create/收工路径会清陈旧记录保证「本轮」语义），读内存登记
                    # 即可区分，不新增跨模块状态字段。极端时序（fast-track 冒泡
                    # 异常且外层 finally 已对未交接 worktree 走 keep_for_reuse、
                    # 登记被摘出）下按非续做轮处置＝既有行为：现场已由遗产登记
                    # 兜住，损失仅 --resume 会话续跑，不劣于修复前。探测失败同口径
                    # 静默退回（branch 仍在 git，不丢成果）。
                    try:
                        _wm = getattr(self._pm.agent_runner, "worktree_manager", None)
                        _rec = _wm.get_reuse_record(spec_name) if _wm else None
                        resume_pending = bool((_rec or {}).get("recovery"))
                    except Exception:  # noqa: BLE001 —— 判据失效退回现状行为
                        resume_pending = False
                rollback_updates = {
                    "status": "ready",
                    "implementer_run": None,
                    "tester_run": None,
                    "error": None,
                    # 异常全文截断（code-review item 34e4f7fd9c2c，与 verifier
                    # 分支及同文件既有截断口径对齐）：防巨型链式异常无界膨胀
                    # STATE 条目。
                    "_last_dispatch_error": (
                        f"Implementation dispatch failed (retryable): {str(exc)[:200]}"
                    ),
                    "_dispatch_backoff_until": backoff_until,
                }
                if not resume_pending:
                    rollback_updates["branch"] = None
                # 并发冻结防护与返回值核对收口到 _rollback_write_guarded
                # （code-review item 030f2c204875，verifier 分支同款）：判态与
                # 写盘之间隔着预算豁免记账等 I/O，窗口内并发的冻结现场会被
                # error: None 与锚点清空覆盖，破坏人工解冻还原。写前 status
                # 复查（code-review item c72e82c5815a，verifier 分支同款）：
                # 前置判态 implementing，窗口内被并发推进即放弃回滚写与重派
                # 入队（对齐 repair_lane._fallback_after_repair 既有口径）。
                if not self._rollback_write_guarded(
                    spec_name,
                    agent_type,
                    rollback_updates,
                    expected_status="implementing",
                ):
                    return
                self._pm.logger.warning(
                    "pm_engine",
                    f"Rolled back '{spec_name}' implementing → ready "
                    f"({agent_type} never started): {exc}",
                )
                # 入队独立守卫（code-review item 9842741702fe）：_enqueue 原在大
                # try 内任何守卫外——队列写入抛错（锁/IO）会跳到外层 except 记
                # 误导性「State rollback failed」（尽管上方 update_spec 已把 spec
                # 复位 ready）且重派条目静默丢失，正是本方法要修复的卡死状态
                # （只剩 full_scan recovery 兜底）。守卫实现收敛进
                # _requeue_after_rollback（code-review item d4b93ed8ad92）：失败
                # 如实记 ERROR，不覆盖状态复位成果。
                self._requeue_after_rollback(spec_name, agent_type, "ready")
            else:
                # 未覆盖 (agent_type, status) 组合（code-review item 01c0160765d2）：
                # 旧 if/elif 链无兜底——静默返回、无日志、无回滚，残余卡死形态在
                # 日志里不可诊断。至少记一条 WARNING 暴露观测到的组合。
                self._pm.logger.warning(
                    "pm_engine",
                    f"派发失败回滚：未覆盖组合 spec='{spec_name}' "
                    f"agent_type={agent_type!r} status={status!r}（无回滚动作，仅留痕）",
                )
        except Exception as e2:
            self._pm.logger.error("pm_engine", f"State rollback failed for '{spec_name}': {e2}")

    def _requeue_after_rollback(
        self, spec_name: str, agent_type: str, rolled_back_to: str
    ) -> None:
        """回滚复位成功后的重派入队独立守卫（code-review item d4b93ed8ad92）。

        verifier 分支（01bfb767effe）与 implementer/fast-track 分支
        （9842741702fe）原各自维护同构的 try/_enqueue/except ERROR 守卫块，
        仅 agent_type 与 rolled_back_to 文案一词之差、分属两次独立修复，
        守卫语义调整时需两处同步、漂移即两车道回滚收尾行为分叉——收敛于
        此（与 ``_emit_mergeback_alert`` 消除复制粘贴脚手架的思路一致）。

        _enqueue 若裸露在调用方大 try 内，队列写入抛错（锁/IO）会跳到外层
        except 记误导性「State rollback failed」（尽管状态已复位）且重派
        条目静默丢失——单独守卫：失败如实记 ERROR（``rolled_back_to`` 逐字
        拼入既有文案），不覆盖状态复位成果（full_scan recovery 兜底）。
        """
        try:
            self._enqueue(spec_name, agent_type)
        except Exception as enqueue_exc:  # noqa: BLE001 —— 入队失败不吞回滚成果
            self._pm.logger.error(
                "pm_engine",
                f"Redispatch enqueue failed for '{spec_name}' "
                f"(state rolled back to {rolled_back_to}, pending full_scan "
                f"recovery): {type(enqueue_exc).__name__}: {enqueue_exc}",
            )

    def _emit_mergeback_alert(
        self,
        spec_name: str,
        signal_type: str,
        state_updates,
        state_fail_note: str,
        error_note: str,
        description: str,
        evidence_obj,
        recommended_action: str,
    ) -> None:
        """merge-back/stash 上报统一骨架（code-review item 2f7cef6b18a6）。

        四个上报站点（``_report_stash_pop_conflict`` /
        ``_report_mergeback_wip_overlap`` /
        ``_report_mergeback_spec_dir_inflight_stuck`` /
        ``_report_mergeback_wip_defer_stuck``）原各自复制粘贴的「状态写入 +
        ERROR 日志 + admin_store 告警」三段脚手架收敛于此，行为零变化：
        差异化文案（signal_type/description/recommended_action/两段日志文本）
        与 evidence 字典由站点逐字传入。

        - 状态写入：写前冻结复查（code-review item 65c856d3eda4，
          _rollback_frozen_recheck 030f2c204875 同型并发窗口）发现 frozen
          （或复查读取失败、无法确认冻结状态）即放弃本段状态写——冻结剥离只剥
          status 键，error 写入照常生效会覆盖内嵌「原状态 X」的冻结 error、
          人工解冻经 parse_orig_status 无法还原；放弃写仅保护冻结现场，
          下方 ERROR 日志与 admin 告警直发照常执行。未冻结才 update_spec 落
          站点给定的字段集（state_updates 亦可为零参 callable——需读状态做
          记账的站点把构造收进同一兜底，保证「构造失败与写入失败同路
          WARNING 不阻塞」）；失败仅记 WARNING（state_fail_note + 异常）。
        - logger.error 按 error_note 留痕（无论状态写入成败）。
        - admin 告警直发：evidence 一律先经 ``_str_field``（实现在
          core/agent_runner/prompt_builder.py）序列化为 str 再入 record
          （dict 穿透 ``str.replace`` 会致 Administrator 唤起失败，
          fix-alert-evidence-render-crash 先例）后经 ``AdminStore.append``
          发 major 告警；任何异常仅记 WARNING（非阻塞），不阻断
          merge-back 主流程。
        """
        # 写前冻结复查（code-review item 65c856d3eda4）：判据已与
        # _rollback_frozen_recheck 030f2c204875 收敛到 _frozen_recheck_core
        # 单点（本车道原文案就地传入）。发现 frozen 或复查读取失败（无法
        # 确认冻结状态）即放弃下方整段状态写，冻结现场原样保留；ERROR
        # 日志与 admin 告警直发不受影响（照常走下方两段）。
        frozen_skip = self._frozen_recheck_core(
            spec_name,
            f"{state_fail_note}: 冻结复查读取异常（{{exc}}）"
            "——无法确认冻结状态，放弃状态写",
            f"{signal_type} 状态写放弃 '{spec_name}': 写盘前复查发现"
            "已冻结——冻结现场保留待人工解冻还原，ERROR 与告警照常直发",
        )
        if not frozen_skip:
            try:
                updates = state_updates() if callable(state_updates) else state_updates
                ok = self._pm.state_machine.update_spec(spec_name, updates)
            except Exception as e:
                self._pm.logger.warning("pm_engine", f"{state_fail_note}: {e}")
            else:
                if not ok:
                    # 写后核对（code-review item 4a5f706c9053，对齐
                    # _rollback_write_guarded 030f2c204875 口径）：返回 False＝
                    # 条目缺失/原子写失败，状态未落盘——下方 ERROR 与 admin 告警
                    # 照常发出，事后对账会把「状态未写」误读为「已写」，补 WARNING。
                    self._pm.logger.warning(
                        "pm_engine",
                        f"{state_fail_note}: update_spec 返回 False"
                        "（条目缺失/原子写失败，状态未落盘）",
                    )
        self._pm.logger.error("pm_engine", error_note)
        try:
            from core.agent_runner.prompt_builder import _str_field
            from core.admin_store import AdminStore, SIGNAL

            evidence = _str_field(evidence_obj)
            store = AdminStore(self._pm.project_root, self._pm.logger)
            written = store.append(
                {
                    "kind": SIGNAL,
                    "signal_type": signal_type,
                    "spec": spec_name,
                    "severity": "major",
                    "description": description,
                    "evidence": evidence,
                    "recommended_action": recommended_action,
                }
            )
            if written is None:
                # 下限保护拒写（code-review item 503dc872568f）：append 返回
                # None＝记录未落盘，按「告警写入失败（非阻塞）」既有分支同
                # 口径记 WARNING，不得伪造「已写入」成功日志误导事后对账。
                self._pm.logger.warning(
                    "pm_engine",
                    f"{signal_type} 告警未落盘 '{spec_name}'"
                    f"（admin store 下限保护拒写，非阻塞）",
                )
            else:
                self._pm.logger.info(
                    "pm_engine",
                    f"{signal_type} 告警已写入 admin store: '{spec_name}'",
                )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"{signal_type} 告警写入失败 '{spec_name}'（非阻塞）: {e}",
            )

    def _report_stash_pop_conflict(
        self, spec_name: str, conflict_files: list, merge_info=None
    ) -> None:
        """pop 冲突自愈后上报被丢弃的 stash 改动文件清单（fix-stashpop-deadlock）。

        主树已通过 checkout HEAD + reset 自愈回到干净可写状态，merge 结果不丢失、
        状态正常推进到 implemented。上报走双通道（fix-mergeback-stashpop-silent-loss
        D1）：既有 spec.error 字段写入保持不变（向后兼容 dashboard 时间轴读侧）；
        另经 admin_store.append 直发一条 ``signal_type=stash_pop_conflict`` 告警——
        通知不再依赖瞬态 error 字段或日志指纹风暴规则。告警 description 含 spec 名、
        冲突文件清单、stash 条目去向（保留/drop + sha）、逐文件找回命令，以及
        merge-back 前的 WIP 重叠预检清单（若有）。

        error 文本格式（供 dashboard/admin 可读）：``stash pop conflict: files=[...]``
        """
        if not conflict_files:
            return
        # 文件清单有界展示（code-review item 617120e8ad2e，对齐 queue.py
        # _record_wip_defer_retry_failure 的 overlap_display 口径）：主树大
        # 范围脏（批量 checkout/merge 撞大范围未提交改动）时 conflict_files
        # 可达数十条路径，整列表内插进 STATE error 与告警 description 无界
        # 膨胀（STATE 每轮重写拖累 read_all，与同文件 _last_dispatch_error
        # 等既有截断写点 [:200] 同理）。STATE error 与 description 只留
        # 前 10 条 + 总数摘要，完整清单经 admin evidence（conflict_files 键）
        # 保留。
        conflict_display = (
            f"{conflict_files[:10]}…共 {len(conflict_files)} 个"
            if len(conflict_files) > 10
            else conflict_files
        )
        msg = f"stash pop conflict: files={conflict_display}"
        # 条目去向经 worktree_manager.read_last_stash_entry_fate 只读访问器
        # 读取，锁内快照由访问器内部完成（code-review item 82f9406f7516 /
        # 715c6a6920ba）：该属性是共享实例状态，他 spec 的 merge-back 入口
        # 会在同把锁内 _reset_stash_state()，无锁读窗口内可把他 spec 的重置
        # 确定态误读为本 spec 条目去向（已 auto-drop 被报成「保留在栈中」）
        # ——访问器与 guard 段写入及入口重置同锁串行，调用方不再触碰
        # worktree_manager 私有锁对象。
        # kept 缺键时按 **True** 保守默认
        # （code-review item f09a5bfeb402）：旧实现 `fate.get("kept")` 缺键
        # 回 None（falsy）会误报「已被自动 drop」并写 stash_kept=False，
        # 编造数据丢失声明；缺键与读取失败同属「无法确证 drop」，一律按保留。
        try:
            wm = self._pm.agent_runner.worktree_manager
            fate = dict(wm.read_last_stash_entry_fate())
        except Exception as fate_exc:
            # 读取失败留痕（code-review item 6e8f445caa22）：下方告警文案与
            # 找回指引按保守默认「保留在栈中（git stash show/list 可见）」
            # 生成，实际条目去向不明——无留痕时人工按告警指引核对会扑空，
            # 且日志无从判别「fate 读取失败、文案基于保守默认」与真实保留。
            self._pm.logger.warning(
                "pm_engine",
                f"stash 条目去向读取失败 '{spec_name}'，告警按保守默认"
                f"「保留在栈中」生成（人工核对指引可能不适用）: "
                f"{type(fate_exc).__name__}: {fate_exc}",
            )
            fate = {"kept": True, "sha": ""}
        sha = fate.get("sha", "") or ""
        # 形态校验（code-review item 2167c75bd7bb）：sha 与下方 recover_cmds
        # 里文件名一侧的 shlex.quote 防注入不对称——本值裸拼进给人工照抄执行
        # 的「git show <sha>:<file>」找回命令与 error 文案，内部记录被污染
        # （含 shell 元字符/分号）时注入载荷会直达 Administrator 执行入口。
        # 非 ^[0-9a-f]{7,40}$ 形态即按空 sha 走保守文案（与上方读取失败缺省
        # 同向），文案分支随 short_sha 为空自然回落。
        if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
            sha = ""
        short_sha = sha[:12] if sha else ""
        if fate.get("kept", True):
            fate_desc = (
                f"stash 条目保留在栈中（栈顶 sha {short_sha}，" f"git stash list 可见）"
                if short_sha
                else "stash 条目保留在栈中"
            )
        else:
            fate_desc = (
                f"stash 版已被合并结果完全取代，条目已自动 drop"
                f"（commit {short_sha}，gc 前可按 sha 找回）"
                if short_sha
                else "stash 条目已被自动 drop"
            )
        # 找回指引按条目去向分流（code-review item 7f99117b5538）：与下方
        # error_note 的 kept/drop 分流（4eab9c81e3a5）口径对齐——已自动 drop
        # 的条目不在 stash 栈中，stash show / stash list 均不可见；drop 且
        # sha 缺失/非法（如 fate 读到 kept=False 但 sha 键缺失或非十六进制
        # 形态被 2167c75bd7bb 校验清空）时按「stash show/list」指引核对会
        # 扑空，改指 gc 前仍可用的 reflog / fsck 定位路径。
        if sha:
            # 逐文件找回命令同样有界（617120e8ad2e）：命令清单随 conflict_files
            # 内插进告警 description，超界只保留前 10 条命令 + 总数摘要。
            recover_cmds = "; ".join(
                f"git show {sha}:{shlex.quote(f)}" for f in conflict_files[:10]
            )
            if len(conflict_files) > 10:
                recover_cmds += (
                    f" …（共 {len(conflict_files)} 个文件，完整清单见告警 evidence）"
                )
        elif fate.get("kept", True):
            recover_cmds = "git stash show / git stash list 人工核对"
        else:
            recover_cmds = (
                "条目已自动 drop 且 sha 不可知，可经 git reflog / "
                "git fsck --unreachable 在 gc 前尝试定位"
            )
        overlap = list(getattr(merge_info, "wip_overlap", []) or [])
        # overlap 清单有界展示（code-review item 8c78f6617f67，对齐同文件
        # _report_mergeback_wip_overlap 的 overlap_display 口径）：主树大范围
        # 脏时 wip_overlap 可达数十/数百条路径，整列表内插进告警 description
        # 无界膨胀（与上方 conflict_files 有界展示 617120e8ad2e 的治理目标
        # 同理）。description 只留前 10 条 + 总数摘要，完整清单经 admin
        # evidence 的 wip_overlap 键全量保留。
        overlap_display = (
            f"{overlap[:10]}…共 {len(overlap)} 个" if len(overlap) > 10 else overlap
        )
        overlap_desc = (
            f"；merge-back 前 WIP 重叠预检命中 {len(overlap)} 文件"
            f"（可能与本次丢弃相关）：{overlap_display}"
            if overlap
            else ""
        )
        files_joined = ", ".join(conflict_files[:10]) + (
            " …" if len(conflict_files) > 10 else ""
        )
        description = (
            f"SPEC '{spec_name}' merge-back stash pop 冲突已自愈："
            f"{len(conflict_files)} 个文件的未提交改动被丢弃 "
            f"({files_joined})。{fate_desc}{overlap_desc}。"
            f"逐文件找回：{recover_cmds}"
        )
        # ERROR 留痕按条目去向分流（code-review item 4eab9c81e3a5）：与上方
        # fate_desc 口径对齐——已自动 drop 的条目不在 stash 栈中（stash show /
        # stash list 均不可见），找回路径是按 sha 逐文件 git show（gc 前有效），
        # 不能沿用「stash 保留」的固定文案误导事后对账与人工找回。
        if fate.get("kept", True):
            error_note = (
                f"'{spec_name}' {msg} —— stash 保留，可用 git stash show 找回被丢弃改动"
            )
        else:
            recover_hint = (
                f"stash 条目已自动 drop，可按 commit {short_sha} 逐文件 "
                f"git show {sha}:<file> 找回被丢弃改动（gc 前有效）"
                if sha
                else "stash 条目已被自动 drop"
            )
            error_note = f"'{spec_name}' {msg} —— {recover_hint}"
        # admin 告警直发（fix-mergeback-stashpop-silent-loss D1）：低频事件、
        # 无风暴风险，不加节流。任何异常都不阻塞 merge-back 主流程。
        self._emit_mergeback_alert(
            spec_name,
            "stash_pop_conflict",
            {"error": msg},
            f"stash pop conflict 上报失败 '{spec_name}'（非阻塞）",
            error_note,
            description,
            {
                "conflict_files": list(conflict_files),
                "stash_kept": bool(fate.get("kept", True)),
                "stash_sha": sha,
                "wip_overlap": overlap,
            },
            (
                "git stash list 查条目去向；按逐文件 git show <sha>:<file> 命令"
                "核对内容，仍需要的改动手动落回工作区；确认零独有内容后 "
                "git stash drop 清理"
            ),
        )

    def _report_mergeback_wip_overlap(
        self, spec_name: str, merge_info, branch: str, merge_error: str
    ) -> None:
        """WIP 重叠闸门阻塞告警直发（evo-merge-back-wip-overlap-gate D1/D3）。

        在 merge 结果处理的**失败/阻塞分支**、``wip_gate_blocked=True`` 时调用
        （主通道与 fast-track 通道两处站点均覆盖）：merge-back 未发生（不 stash、
        不 merge、不 pop，主树零污染），spec 保持 in-flight。告警含 spec 名、
        重叠文件清单、策略（阻塞）、找回命令与处置指引——signal_type=
        ``mergeback_wip_overlap``，经 admin_monitor 白名单摄取唤起 Administrator。

        **序列化加固（D6）**：evidence 一律先经 ``_str_field``（实现在
        core/agent_runner/prompt_builder.py）序列化为 str 再入 record——dict
        穿透 ``str.replace`` 会致 Administrator 唤起失败（fix-alert-evidence-
        render-crash 先例）。

        任何异常都不阻塞 merge 结果处理主流程。
        """
        overlap = list(getattr(merge_info, "wip_overlap", []) or [])
        # overlap 清单有界展示（code-review item 7f9c2fbbe3b2，对齐 queue.py
        # _record_wip_defer_retry_failure 的 overlap_display 口径）：主树大范围
        # 脏（如整目录未提交）时 overlap 可达数百条路径，整列表内插进 STATE
        # error 与告警 description 无界膨胀——本站点是 WIP 阻断首个登记点，
        # 主路径与 repair 车道 _handle_remerge_failure 每次撞闸都会重写。STATE
        # error 与 description 只留前 10 条 + 总数摘要，完整清单经下方
        # logger.info 留痕（admin evidence 的 overlap_files 键同样全量保留）。
        overlap_display = (
            f"{overlap[:10]}…共 {len(overlap)} 个" if len(overlap) > 10 else overlap
        )
        self._pm.logger.info(
            "pm_engine",
            f"mergeback wip overlap 完整重叠清单 '{spec_name}'"
            f"（{len(overlap)} 个）: {overlap}",
        )
        # 找回/核对指引指向分支本体（code-review item c48bce2fa85e）：本车道
        # 不 stash、不 merge、不 pop，主树零污染——不存在 stash 条目可供
        # 「查条目去向」，也没有改动被丢弃，MUST NOT 整段复制 stash pop
        # 站点的溯源文案把 Administrator 引向不存在的 stash 现场。
        recover_cmds = (
            f"分支 '{branch}' 改动完整保留，git log/git diff 该分支即可核对；"
            f"核对主树重叠改动用 git status/git diff"
        )
        # 处置指引对齐自动 merge-only 重试车道语义（code-review item
        # f64b8009ab7b）：提交/stash 重叠改动后由周期复查消费者自动重试，
        # ready 重派仅在自动重试超限降级后使用。
        description = (
            f"SPEC '{spec_name}' merge-back 被 WIP 重叠闸门阻塞"
            f"（策略=escalate 升级拦截）："
            f"主树 {len(overlap)} 个已跟踪文件存在未提交改动，与分支 "
            f"'{branch}' 的改动路径重叠（{overlap_display}）——为避免 pop 冲突静默丢弃，"
            f"已中止合并（主树零污染，未 stash/未 merge/未 pop）。"
            f"找回/核对：{recover_cmds}。"
            f"处置指引：提交（git add/commit）或 stash（git stash push）主树这些"
            f"重叠改动后等待即可——周期复查车道会自动 merge-only 重试并续走 "
            f"merge-back，无需 ready 重派；仅当自动重试超限降级为人工处置告警后，"
            f"才需复位 ready 重派或人工完成合并。"
        )

        def _wip_overlap_updates() -> dict:
            # 结构化等待载体（evo-add-wip-defer-merge-retry-consumer 1.1）：
            # error 文本不再作为唯一现场标志——同次 update_spec 增写
            # _wip_gate_deferred=True + 复用 _merge_retry_count/_merge_retry_first_at
            # 记账（与 spec_dir_inflight 顺延共用一套计数，混账已知、接受——
            # 见设计「风险与边界」）。首阻时刻沿用既有值（同一 spec 先后经历
            # 两种阻断时窗口不重置），缺省取当前时刻。消费者（queue.py 周期
            # 复查）据此自动 merge-only 重试；标志的生命周期不变式：
            # implementing+_wip_gate_deferred ⇒ 无在飞实现 run（触发阻断的
            # run 已在结果处理期收尾，新 run 只能自 ready 派发而 boot 两个
            # 复位写点已清标志）。以 callable 传入助手：记账读取与 update_spec
            # 同路兜底（构造失败与写入失败同WARNING，不阻塞后续留痕与告警）。
            entry = self._pm.state_machine.read_one(spec_name) or {}
            _, first_f = self._parse_defer_accounting(entry, time.time())  # 首阻缺省=now，写侧回填与原 int(time.time()) 同口径
            # 首次登记不写 _merge_retry_count（code-review item c2d25b5d94dd）：
            # 「read_one 读原值 → update_spec 绝对写回」与 _defer_merge_back /
            # _record_wip_defer_retry_failure / repair_lane._handle_remerge_
            # failure 的 bump_counters 原子递增写点并发时互相覆盖丢递增、WIP
            # 等待封顶晚触发（仓库已系统性治理该「读→算→绝对写回」形态，本
            # 写点是残留）——首次登记语义只需 _merge_retry_first_at 缺省回填，
            # count 交由等待/重试写点的 bump_counters 原子维护。
            return {
                "error": f"mergeback wip overlap blocked (policy=escalate): files={overlap_display}",
                "_wip_gate_deferred": True,
                "_merge_retry_first_at": int(first_f),
            }

        self._emit_mergeback_alert(
            spec_name,
            "mergeback_wip_overlap",
            _wip_overlap_updates,
            f"mergeback wip overlap 状态上报失败 '{spec_name}'（非阻塞）",
            (
                f"'{spec_name}' mergeback wip overlap blocked —— 主树零污染，"
                f"等待人工提交/stash 重叠改动后重新放行"
            ),
            description,
            {
                "overlap_files": overlap,
                "policy": "escalate",
                "branch": branch,
                "merge_error": str(merge_error),
            },
            (
                "提交或 stash 主树与分支重叠的未提交改动"
                "（git add/commit 或 git stash push）后等待自动 merge-only 重试"
                "（周期复查车道自愈，无需 ready 重派）；仅自动重试超限降级后才需"
                f"人工复位 ready 重派或手动完成合并；分支 '{branch}' 改动完整"
                "保留，git log/git diff 该分支即可核对"
            ),
        )

    # 成因键 → 差异化处置指引 (fix_hint, recommended_action)（code-review
    # item 21b27d682b40）：键取自 queue.py ``QQQueueMixin._MERGEBACK_DEFER_
    # CAUSES`` 的 key，``_report_mergeback_spec_dir_inflight_stuck`` 按 key
    # 反查（此前按 cause_label 中文标签文本前缀 startswith 匹配 queue.py 的
    # 标签值，标签措辞改写即静默回落 spec 目录指引——跨模块字符串耦合无断言
    # 保护）。键集合与 queue.py 键集合的一致性由
    # tests/test_merge_back_spec_dir_guard.py 键集合断言拦截漂移；
    # ``{spec_name}`` 占位符在消费点替换。未识别键回落 spec 目录指引
    # （保守方向：提交 spec 目录对主树脏/锁冲突无害）。
    _MERGEBACK_CAUSE_GUIDANCE = {
        "spec_dir_inflight": (
            (
                "处置指引：提交主树 spec/changes/{spec_name}/ 目录的未提交改动"
                "（git add/commit，含 spec 迭代修补），再把该 spec 复位 ready "
                "重新放行 merge-back；或等待 daemon 恢复通道（recovery）下一轮再试。"
            ),
            (
                "提交主树 spec/changes/ 目录的未提交改动"
                "（git add/commit，含 spec 迭代修补）后重新放行该 spec"
                "（ready 重派）继续 merge-back；分支与已成功实现保留"
            ),
        ),
        "main_tree_dirty": (
            (
                "处置指引：提交或 stash 主树与分支重叠的未提交改动"
                "（git add/commit 或 git stash push，重叠文件清单见 merge_error），"
                "等待自动 merge-only 重试；或人工复位 ready 重放 merge-back。"
            ),
            (
                "提交或 stash 主树与分支重叠的未提交改动（git add/commit 或 "
                "git stash push）后重新放行该 spec 继续 merge-back；分支与已"
                "成功实现保留"
            ),
        ),
        "dispatch_lock_conflict": (
            (
                "处置指引：等待 dispatch 锁退避（_dispatch_backoff_until）到期后"
                "自动 merge-only 重试；长时间不解除排查锁冲突根因，或人工复位 "
                "ready 重放 merge-back。"
            ),
            (
                "等待 dispatch 锁退避到期自动重试，或排查锁冲突根因后人工复位 "
                "该 spec 继续 merge-back；分支与已成功实现保留"
            ),
        ),
    }

    def _report_mergeback_spec_dir_inflight_stuck(
        self, spec_name: str, merge_info, branch: str, merge_error: str,
        retry_count: int, first_at: int, selfheal_evidence: str | None = None,
        cause_label: str = "spec 目录在飞编辑",
        cause_key: str = "spec_dir_inflight",
    ) -> None:
        """spec 目录在飞编辑顺延超限回落告警（evo-merge-back-spec-dir-inflight-guard D1a/D2）。

        顺延窗口（``mergeback.spec_dir_inflight_grace_minutes``，缺省 30 分钟）或
        连续顺延轮数（``mergeback.spec_dir_inflight_max_rounds``，缺省 3）超限时
        调用：MUST NOT 无限顺延（无上限顺延会把事故中的「整轮重派」换成「永不再
        处理」，比事故更差）。走既有「发告警 + 等待人工处置」直通，对齐
        ``_report_mergeback_wip_overlap`` 同型语义：

        - spec 保持 in-flight（implementing），分支/锚点原样保留（MUST NOT 静默
          丢弃分支）；
        - 写 admin store 信号（signal_type=``mergeback_spec_dir_inflight_stuck``）——
          该 spec 对本窗口的可见性由本告警 + 后续 orphaned_state 探测（implementing
          无活动 run 超短阈值）共同兜底（周期巡检对 ready 态在飞等待不可见，
          故不降级 ready）；
        - 任何异常不阻塞调用方主流程。

        告警描述含找回/处置指引（提交主树 spec 目录后，人工可 reset 复位实现状态
        重新放行，或等待 daemon 恢复通道重试）。

        ``selfheal_evidence``（evo-mergeback-archive-residue-selfheal 1.2）：熔断
        出口前的归档残留自愈评估摘要（判据命中与否、补提交 hash、重放/失败
        原因），非空时增补进告警 description 与 evidence，保持人工可见。

        ``cause_key``（code-review item 21b27d682b40）：结构化成因键（queue.py
        ``_MERGEBACK_DEFER_CAUSES`` 的 key），处置指引按
        ``_MERGEBACK_CAUSE_GUIDANCE`` 反查——不再按标签文本前缀匹配，queue 侧
        标签措辞改写不再影响分流；未识别键回落 spec 目录指引（保守方向：提交
        spec 目录对主树脏/锁冲突无害）。

        ``cause_label``（code-review item a9a96d9d650e）：可重试成因的人工可读
        标签（queue.py ``_MERGEBACK_DEFER_CAUSES``），仅进 description/evidence
        展示，不参与分流。三类成因（spec 目录在飞
        编辑 / 主树脏 / dispatch 锁冲突）共用本告警站点，description 与处置指引
        不再按「spec 目录在飞编辑」单一成因写死。
        """
        # 成因差异化处置指引按结构化成因键分流（item 21b27d682b40，键取自
        # queue.py _MERGEBACK_DEFER_CAUSES；键集合一致性由
        # tests/test_merge_back_spec_dir_guard.py 断言拦截）
        guidance = self._MERGEBACK_CAUSE_GUIDANCE.get(cause_key)
        if guidance is None:
            # 未识别键回落 spec 目录指引（保守方向：提交 spec 目录对主树脏/
            # 锁冲突无害）；直接复用字典条目再做占位符替换（code-review item
            # cd39e0212af4），消除同文案第二落点的复制粘贴漂移。
            guidance = self._MERGEBACK_CAUSE_GUIDANCE["spec_dir_inflight"]
        fix_hint, recommended_action = (
            text.replace("{spec_name}", spec_name) for text in guidance
        )
        description = (
            f"SPEC '{spec_name}' merge-back 顺延超限（{cause_label}）："
            f"自首轮顺延（{first_at}）起已连续 {retry_count} 轮仍未解除"
            f"（窗口/轮数上限已到），已停止自动重试等待人工处置。分支 "
            f"'{branch}' 保留（已成功实现、仅剩合并）。{fix_hint}"
        )
        evidence = {
            "retry_count": retry_count,
            # 键名与 _report_mergeback_wip_defer_stuck 统一为 first_blocked_at
            # （code-review item caf1e9e8996e）：同族 mergeback 告警对同一
            # 首阻时刻语义（均源自 _merge_retry_first_at）各用一键名，下游
            # 按 evidence 键聚合需特判；两键名仓库内均无其他消费点，统一
            # 不破坏下游。
            "first_blocked_at": first_at,
            "branch": branch,
            "merge_error": str(merge_error),
            "cause": cause_label,
        }
        if selfheal_evidence:
            description = f"{description} 自愈评估：{selfheal_evidence}。"
            evidence["selfheal"] = selfheal_evidence
        self._emit_mergeback_alert(
            spec_name,
            "mergeback_spec_dir_inflight_stuck",
            {
                "error": (
                    f"mergeback spec_dir_inflight stuck after {retry_count} "
                    f"rounds since {first_at}: {str(merge_error)[:120]}"
                ),
            },
            f"mergeback spec_dir_inflight_stuck 状态上报失败 '{spec_name}'（非阻塞）",
            (
                f"'{spec_name}' merge-back 顺延超限（{cause_label}）—— 已停止自动"
                f"重试，等待人工处置后重新放行（分支与产物保留）"
            ),
            description,
            evidence,
            recommended_action,
        )

    def _report_mergeback_wip_defer_stuck(
        self, spec_name: str, retry_count: int, first_at: int,
    ) -> None:
        """WIP 等待超限降级告警（evo-add-wip-defer-merge-retry-consumer 2.1）。

        周期消费者在等待超窗口（90 分钟，对齐 code-fix defer 范式）或重试超
        轮数（6 次）时调用（``_report_mergeback_spec_dir_inflight_stuck`` 同型
        语义）：停止自动 merge-only 重试、降级为人工处置告警。现场标志
        （``_wip_gate_deferred``）保留供人工与取证——orphaned_state 探测的
        豁免随之自动失效（同一上限常量口径，admin_monitor 2.3），孤儿探测
        恢复兜底。任何异常不阻塞调用方主流程。
        """
        description = (
            f"SPEC '{spec_name}' WIP 延迟合回等待超限：自首阻（{first_at}）起已等 "
            f"{retry_count} 轮仍未解除（窗口/轮数上限已到），已停止自动 "
            f"merge-only 重试，转人工处置。分支保留（已成功实现、仅剩合并，"
            f"主树零污染）。处置指引：确认主树与分支改动路径重叠的未提交改动"
            f"归属后，提交（git add/commit）或 stash（git stash push）主树重叠"
            f"改动，再把该 spec 复位 ready 重新放行 merge-back；或人工完成合并。"
        )
        self._emit_mergeback_alert(
            spec_name,
            "mergeback_wip_defer_stuck",
            {
                "error": (
                    f"mergeback wip defer stuck after {retry_count} "
                    f"rounds since {first_at} — manual handling required"
                ),
            },
            f"mergeback wip defer stuck 状态上报失败 '{spec_name}'（非阻塞）",
            (
                f"'{spec_name}' WIP 延迟合回等待超限 —— 已停止自动重试，"
                f"等待人工处置主树重叠改动（分支与产物保留）"
            ),
            description,
            {
                "retry_count": retry_count,
                "first_blocked_at": first_at,
                "window_minutes": int(WIP_DEFER_WINDOW_MINUTES),
                "max_rounds": WIP_DEFER_MAX_ROUNDS,
            },
            (
                "人工核对主树与分支重叠的未提交改动归属后提交/stash，"
                "再把该 spec 复位 ready 重新放行 merge-back；"
                "或人工完成该分支向主树的合并"
            ),
        )