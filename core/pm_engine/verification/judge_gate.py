"""core.pm_engine.verification.judge_gate — judge 派发门/重跑上限/降级上下文（refactor-verification-module D2）。

从 VerificationPipeline 摘出的 judge 派发门禁（_judge_dispatch_gate）、judge
重跑硬上限冻结（_judge_hard_cap_freeze / _judge_rerun_count）、全绿快速路径
（_all_green_fast_path）、planner 成本读取（_last_planner_cost_usd /
_last_planner_run_cost）、降级上下文读写（_write_degrade_context /
_clear_degrade_context）。纯结构搬移，零行为变化。

本模块 MUST NOT `import _legacy`（D2b 规则 1：门面依赖以显式 `pipeline` 参数注入）。
"""

import glob
import json
from datetime import datetime, timezone

from core.agent_runner.run_files import run_spec_part
# 原子写收口共享助手 core.fs_utils.atomic_write_text（code-review
# 132bd399dd4d）：与 infra_classify 同源——mkstemp 唯一临时名 + fsync +
# 目录 fsync 纪律单点维护。scenario_gate 局部助手已随收口（item
# abfbfb073153）升级为同一 fs_utils 单点的薄委托，持久性纪律（rename
# 后尽力而为 fsync 父目录）与直引 fs_utils 等价，不存在「弱持久性版」
# 之分；此处仍直引 fs_utils 只是直引单点实现、少一层模块间接。本模块
# 写点是裁决采纳链权威产物（.fenix-run-result.json）与降级上下文，
# 收口版纪律即所需持久性。
from core.fs_utils import atomic_write_text
# fix-env-exemption-exit-reachability 3.3：inconclusive 重验窗口的独立计数
# 上限复用 escalation 的防御性配置读取助手（同键同缺省，防两侧调参漂移）；
# escalation 不回引本模块，无循环导入。
# 契约声明（code-review d6ec62e32d90）：`_read_int_config` 名虽带下划线，
# 本处按事实公开契约消费——escalation 侧重构该助手（改名/挪位/改签名）时
# MUST 同步本文件导入。
from core.pm_engine.verification.escalation import _read_int_config
from core.pm_engine.verification.report_gate import verify_progress_dir

# 修复预算上下文字段（fix-judge-budget-counters-alignment D4：硬上限冻结
# 告警 evidence 取数；单点定义在 state_machine，与 pipeline 受理门写点同源，
# 避免裸串漂移）。JUDGE_RERUN_COUNT_FIELD 同款单源（code-review item
# b6eea2c9c9b7：_judge_rerun_count 读写改引常量，防字段重命名只改常量侧
# 静默漏改本模块）。
from core.state_machine import (
    JUDGE_CAP_EXEMPT_USED_FIELD,
    JUDGE_CAP_FROZEN_FIELD,
    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD,
    JUDGE_REPAIR_CLAIMS_FIELD,
    JUDGE_REPAIR_LAST_SUMMARY_FIELD,
    JUDGE_REPAIR_REJECTED_FIELD,
    JUDGE_RERUN_COUNT_FIELD,
    SCENARIO_REPAIR_EXHAUSTED_FIELD,
)

# judge-rerun-stability R1：单 spec judge 重跑硬上限（judge run 总数）。
_MAX_JUDGE_RERUNS = 5

# ── judge 轮内重裁决治理（add-verify-lane-throughput 3.1/3.2）─────────────
# 轮内真实派发阈值：同一 (spec, 验证轮) 内真实派发（非 fast-track 复用命中）
# 达 2 次仍需再派 → 停止第 3 次派发，人工升级告警 + spec 保持可重试状态。
# 与既有 spec 级硬上限（_MAX_JUDGE_RERUNS=5）并存，轮内阈值先触发。
_JUDGE_ROUND_MAX_REAL_DISPATCHES = 2
# 证据扩充每轮上限（3.2）：低置信可补类型（缺 evidence/截断）优先补证重判，
# 扩充不计入重派计数，每轮至多 1 次。
_JUDGE_ROUND_MAX_EXPANSIONS = 1

# ── judge 预算近满联合压缩（add-token-budget-escalation-tiers 2.1/2.2）────
# STATE 条目 _tokens_in / agents.token_budget_millions 的 ratio 达
# agents.token_conserve_ratio（浮点 (0,1]，缺省关闭）时：
#   - spec 级剩余可重跑次数压缩为 1（以压缩生效时的计数为基线，仅再放行
#     _JUDGE_CONSERVE_REMAINING 次派发，越限即既有 hard cap 冻结路径）；
#   - 轮内真实派发上限由 2 压缩为 1。
# 预算面本身不产生冻结（冻结仍由计数触顶或人工裁决触发）——压缩是升级信号，
# 语义是「预算近满时判定面主动省着用」；未近满/未配置路径零行为变化。
_JUDGE_CONSERVE_REMAINING = 1
_JUDGE_CONSERVE_ROUND_MAX_REAL_DISPATCHES = 1

# 轮级计数器的 STATE 字段（随验证轮重置）与生命周期统计字段（跨轮累计，
# 读侧 summary 消费，见 dashboard/data/summary.py judge_fasttrack_hits /
# judge_real_dispatches）。
_JUDGE_ROUND_ID_FIELD = "_judge_round_id"
_JUDGE_ROUND_REAL_FIELD = "_judge_round_real"
_JUDGE_ROUND_EXPANDED_FIELD = "_judge_round_expanded"
_JUDGE_ROUND_ESCALATED_FIELD = "_judge_round_escalated"
_JUDGE_ROUND_REPORT_KEY_FIELD = "_judge_round_report_key"
_JUDGE_FASTTRACK_HITS_FIELD = "_judge_fasttrack_hits"
_JUDGE_REAL_DISPATCHES_FIELD = "_judge_real_dispatches"


def _state_flag_true(entry: dict, field: str) -> bool:
    """STATE 布尔字段的字符串归一读法（本模块唯一实现，多处共用）。

    STATE 属性以字符串持久化（布尔落盘为 'True'/'False'）——不能用
    bool() 直接包：bool('False') 为真，会把「未置位」误判成「已置位」
    （历史上实际发生过的误判形态：误判「本轮已升级」吞掉告警/误分流）。
    字面量口径（"true"/"1"）单点维护于此，扩展或修正只改本函数
    （code-review item 014fae429662 单源化，防多处复制漂移）。
    """
    return str(entry.get(field) or "").strip().lower() in ("true", "1")


def _safe_read_entry(pipeline, spec_name: str, where: str) -> dict:
    """容错读取 STATE 条目（本模块读侧统一降级，code-review item fe8239b65464）。

    read_one 经 read_all 直读 STATE.md，磁盘 IO/权限异常会直接穿出——写侧
    （bump_counters/update_spec/freeze_for_human）普遍按「仅 WARNING 留痕，
    不阻断派发门」容错，读侧裸调则会在派发门主路径（每次入场均经
    _judge_round_state/_judge_rerun_count 等 STATE 读点）被 IO 抖动上抛中断
    本轮 verdict 处置、被 engine 外层守卫放大为整轮回滚。比照同文件
    _judge_hard_cap_freeze 读侧先例（与 infra_classify._safe_read_one 同款
    防御口径）：读失败按空条目降级继续，各调用点既有脏值口径按缺省值兜底，
    仅 WARNING 留排查线索（``where`` 标注读点）。
    """
    try:
        return pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — STATE 读失败按空条目降级，不炸穿派发门
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 门禁读 STATE 失败（按空条目降级，不阻断派发门）'{spec_name}' "
            f"({where}): {type(e).__name__}: {e}",
        )
        return {}


def _judge_verify_round(pipeline, spec_name: str) -> int:
    """当前验证轮次（= ``_verify_fail_rounds``，首轮 0；STATE 读取异常与数值脏值一律按 0）。"""
    entry = _safe_read_entry(pipeline, spec_name, "_verify_fail_rounds 轮次读取")
    try:
        return int(entry.get("_verify_fail_rounds", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _budget_conserve_state(pipeline, spec_name: str) -> dict:
    """预算近满联合判定（add-token-budget-escalation-tiers 2.1，judge/pipeline 共用）。

    ratio = STATE 条目 ``_tokens_in`` / ``agents.token_budget_millions``（per-spec
    计数、项目级阈值，现状口径）；配置 ``agents.token_conserve_ratio``（浮点
    (0,1]，缺省关闭）为近满阈值。

    Returns:
        {"enabled": 配置已启用（合法 (0,1] 数值），"ratio": 当前比例或 None，
         "threshold": 阈值或 None，"near_full": enabled 且 ratio>=threshold}

    配置未配置/非法（bool、越界、非数值）、预算关闭或畸形、token 计数缺失时
    一律按 enabled=False 或 near_full=False 落「零行为变化」分支（与
    token_budget._check_token_budget 的配置容错口径同向：判定永不向裁决路径
    抛异常）。
    """
    state = {"enabled": False, "ratio": None, "threshold": None, "near_full": False}
    try:
        threshold = pipeline._context.config_reader("agents.token_conserve_ratio", None)
    except Exception:
        threshold = None
    if (
        threshold is None
        or isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
    ):
        # 未配置（缺省关闭）或非法值：全部近满语义不生效（畸形按未启用兜底）
        return state
    try:
        if not (0.0 < float(threshold) <= 1.0):
            return state
    except (TypeError, ValueError, OverflowError):
        # 巨大 int 属 isinstance(int) 分支挡不住的脏值形态：float() 转换抛
        # OverflowError（code-review item 4bd0f5172369，口径对齐
        # rollback.py f785f777dac2 / budget.py 95163767d8b8 的同型巨大 int
        # 防御）——同按非法值走未启用兜底，维持本函数「判定永不向裁决
        # 路径抛异常」契约（与下方 budget 段既有 try 口径对齐）。
        return state
    threshold = float(threshold)
    try:
        budget = pipeline._context.config_reader("agents.token_budget_millions", 50)
        if budget is None or isinstance(budget, bool):
            return state
        budget = float(budget)
        if not (budget > 0) or budget != budget or budget in (
            float("inf"), float("-inf")
        ):
            # 0=关闭 / 负数 / NaN / inf：预算面不可用，不启用压缩
            return state
    except Exception:
        # 捕获放宽为 Exception（code-review item 9ec1ee10ecc1，与上方阈值
        # 读取段同口径）：config_reader 系 context 晚绑定转发，可抛
        # AttributeError 等非转换类异常（escalation._read_int_config 同因
        # 放宽先例）——本函数承诺「判定永不向裁决路径抛异常」。
        return state
    # STATE 读点统一走 _safe_read_entry 降级（code-review item 9ec1ee10ecc1）：
    # read_one 直读 STATE.md 含磁盘 IO 且不吞 OSError，裸调会在派发门主路径
    # 被 IO 抖动上抛中断本轮 verdict 处置；读失败按空条目降级（tokens_in=0
    # → near_full=False 的零行为分支），比照本模块各 STATE 读点口径。
    entry = _safe_read_entry(pipeline, spec_name, "预算近满 token 读")
    try:
        raw_tokens_in = entry.get("_tokens_in")
        # 脏值口径与同文件 _read_infra_retry_max / _summary_real_int 等严格读点
        # 一致（code-review item 781f128a1c98）：bool 属 int 子类但不参与计数，
        # True 经 int() 会变成 1（ratio 轻微偏大、near_full 判定偏激进），按
        # 脏值归零。
        tokens_in = (
            0 if isinstance(raw_tokens_in, bool) else int(raw_tokens_in or 0)
        )
    except (TypeError, ValueError, OverflowError, AttributeError):
        tokens_in = 0
    state["enabled"] = True
    state["threshold"] = threshold
    state["ratio"] = tokens_in / (budget * 1_000_000)
    state["near_full"] = state["ratio"] >= threshold
    return state


def _judge_report_context_key(pipeline, spec_name: str):
    """当前 report.json 的判定上下文键（引擎执行轮指纹）；缺失返回 None。

    键来源 = report.json 顶层 ``timestamp``——引擎每轮执行 ``_build_report``
    重写（core/verify_engine/engine.py），是轮次身份的第一来源（与
    ``verify_report.current_round_fingerprint`` 同源取序）。judge 重裁决只
    增强场景级 classification/evidence/assertion_triage、不碰该顶层字段，
    故「同一执行轮内 judge 反复重裁决改写 report.json」不再翻转键值（旧
    mtime 键会被 judge 每次落盘改写触发误重置，轮内上限失效，code-review
    c53340d4d1ac）；合法新执行轮（scenario-repaired 重执行）timestamp 必变
    → 仍识别为新判定上下文。字段缺失/报告不可读时退化为文件 mtime_ns
    （与 current_round_fingerprint 同款降级序），保持旧键可比形态。
    """
    # verify-progress 拼接收敛到 report_gate.verify_progress_dir 单源（code-
    # review item 9eab16eecdbc；净化后与引擎写侧同目录），本模块五处写/读点
    # 同款替换，病理 spec_name 不再落到未净化路径。
    p = verify_progress_dir(pipeline, spec_name) / "report.json"
    try:
        report = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        report = None
    if isinstance(report, dict):
        ts = report.get("timestamp")
        if isinstance(ts, str) and ts.strip():
            return ts.strip()
    try:
        return str(p.stat().st_mtime_ns)
    except OSError:
        return None


# [fenix-ignore:f9f2945ed570] 重置写副作用已由 docstring 声明且全部 4 个调用点（gate 首行读旗标/轮内阈值门/记账校验/升级去重）都刻意依赖「上下文变化即重置」洗掉旧上下文残留，拆出的纯读入口当前零消费者、反成死代码。
def _judge_round_state(pipeline, spec_name: str) -> dict:
    """读 (spec, 验证轮, 判定上下文) 维度计数器；上下文变化即重置（3.1）。

    轮次键 = ``_verify_fail_rounds``（bug-found 修复递增）；同轮判定上下文
    键 = report.json 顶层 ``timestamp``（引擎执行轮指纹，
    ``_judge_report_context_key``）——**场景修复重入（scenario-repaired）每轮
    合法重执行并重派 judge**，引擎重写报告必换 timestamp 即视为新判定上
    下文，计数从零计（治理目标只是「同一执行轮内同一份报告反复重裁决」，
    不拦合法的新执行轮）。MUST NOT 退回文件 mtime 键：judge 重裁决每次落
    盘增强场景级 classification/evidence 都会翻转 mtime，使轮内计数被
    judge 自改写反复清零、轮内上限失效（code-review c53340d4d1ac）。
    """
    entry = _safe_read_entry(pipeline, spec_name, "轮内计数读取")
    current_round = _judge_verify_round(pipeline, spec_name)
    current_key = _judge_report_context_key(pipeline, spec_name)

    def _int_or(v, d=0):
        try:
            return int(v or 0)
        except (TypeError, ValueError, OverflowError):
            return d

    try:
        stored_round = entry.get(_JUDGE_ROUND_ID_FIELD)
        same_round = stored_round is not None and int(stored_round) == current_round
    except (TypeError, ValueError, OverflowError):
        same_round = False
    if same_round:
        # STATE 属性以字符串持久化：stored 统一 str 归一后与当前键比对
        # （当前键可能为 timestamp 串或 mtime 回退串）。
        stored_key = entry.get(_JUDGE_ROUND_REPORT_KEY_FIELD)
        stored_key = str(stored_key).strip() if stored_key is not None else None
        if (
            stored_key is not None
            and current_key is not None
            and stored_key != current_key
        ):
            same_round = False  # 引擎新执行轮（timestamp 变化）→ 新判定上下文
    if not same_round:
        # 重置分支对键字段显式处理（code-review 82f3fcac7708）：有键写新键、
        # 无键写 None 清除——原先仅在 current_key 非 None 时写键字段，report
        # 瞬时不可读的轮次会残留上一轮陈旧键，report 恢复后陈旧键 ≠ 当前键
        # 再触发一次多余重置（计数此时恒 0、无失真，但重置是否携带新键依赖
        # report 可读时序，易误读为「键随重置一并清理」）。None 经 serialize
        # 落 "null"、读侧未登记 _ 键兜底归一回 None（state_machine 955a2e122b01），
        # stored_key=None 跳过比对，不再产生该多余重置。
        reset = {
            _JUDGE_ROUND_ID_FIELD: current_round,
            _JUDGE_ROUND_REAL_FIELD: 0,
            _JUDGE_ROUND_EXPANDED_FIELD: 0,
            _JUDGE_ROUND_ESCALATED_FIELD: False,
            _JUDGE_ROUND_REPORT_KEY_FIELD: current_key,
        }
        # [fenix-ignore:77163ea07645] update_spec 与 bump_counters 同锁域（各自都在 .STATE.md.lock 的 flock(LOCK_EX) 内读改写），且本重置写的是常量 0 而非锁外快照计算值，无丢增量窗口。
        # 写失败容错（code-review item f4ca8b4c7df2，与 _judge_round_bump 的
        # 「写失败不阻断派发门」同款防护）：update_spec 属 IO 且不吞 OSError，
        # 磁盘满/权限异常仅 WARNING 留痕，不放大为整轮验证降级；但落盘缺失
        # 时持久计数基线不再可信（可能仍是上一判定上下文已到上限的陈旧值）
        # ——返回值以 reset_persisted=False 显式标注（code-review item
        # d5ee0b2e81d7），派发门据此保守放行本次派发且不递增，避免陈旧基线
        # 上的 bump 误触轮内停派。
        reset_persisted = True
        try:
            pipeline._context.state_machine.update_spec(spec_name, reset)
        except Exception as e:
            reset_persisted = False
            pipeline._context.logger.warning(
                "pm_engine",
                f"judge 轮次计数重置写入失败 '{spec_name}'（不阻断派发门）: "
                f"{type(e).__name__}: {e}",
            )
        return {
            "round": current_round,
            "real": 0,
            "expanded": 0,
            "escalated": False,
            "reset_persisted": reset_persisted,
        }
    return {
        "round": current_round,
        "real": _int_or(entry.get(_JUDGE_ROUND_REAL_FIELD)),
        "expanded": _int_or(entry.get(_JUDGE_ROUND_EXPANDED_FIELD)),
        # STATE 布尔字段字符串归一读法（bool('False') 陷阱与字面量口径
        # 单源于 _state_flag_true）。
        "escalated": _state_flag_true(entry, _JUDGE_ROUND_ESCALATED_FIELD),
    }


def _judge_round_bump(pipeline, spec_name: str, field: str) -> int:
    """轮内/生命周期计数字段 +1（返回新值；写失败不影响主流程）。

    锁内原子递增（``state_machine.bump_counters``，与
    ``fastlane._bump_fail_streak`` 同款）：锁外快照读改写会与其它对同字段
    的写者（验证失败记账、admin infra 回拨）互相覆盖丢增量，使轮内/生命周期
    阈值失真。

    写失败容错（code-review f2c4a45f83f5，与 _judge_round_escalate /
    _judge_inconclusive_cap_escalate 的「不得炸穿派发门」同款防护）：
    bump_counters 内部做锁文件打开/read_all/落盘等 IO 且不吞 OSError，
    磁盘满/权限异常仅 WARNING 留痕并返回 -1（计数不可得）——本模块调用点
    均不消费返回值，计数缺失只影响轮内阈值判定精度（读侧
    _judge_round_state 脏值按 0 兜底），不阻断派发主流程。
    """
    try:
        final = pipeline._context.state_machine.bump_counters(spec_name, {field: 1})
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 计数 bump 失败 '{spec_name}'（不阻断派发门，计数不可得）"
            f"field={field}: {type(e).__name__}: {e}",
        )
        return -1
    return final.get(field, 0)


def _judge_charge_real_dispatch(
    pipeline, spec_name: str, round_charged: int | None = None
) -> int:
    """记一次真实派发：轮内计数 +1、生命周期 ``_judge_real_dispatches`` +1。

    同时刷新判定上下文键（当前引擎执行轮指纹）——后续 gate 以此识别
    「同轮 report 重执行」并重置轮内计数（合法新执行轮不受阈值约束）。
    键取 report.json 顶层 timestamp 而非 mtime：judge 重裁决落盘只改 mtime
    不改 timestamp，键稳定则轮内计数不被 judge 自改写清零
    （code-review c53340d4d1ac）。

    code-review item b4a9c787b557：调用方走「先 bump 后判定」路径（gate 的
    轮内阈值门）时传入 round_charged=post-increment 值，本函数跳过轮内字段
    bump，只补齐键刷新与生命周期记账，避免同一次派发对轮内字段二次 +1；
    None（缺省）时照旧在本函数内 bump（verdict retry 的 "real" 回落路径）。
    """
    if round_charged is None:
        _judge_round_bump(pipeline, spec_name, _JUDGE_ROUND_REAL_FIELD)
    key = _judge_report_context_key(pipeline, spec_name)
    if key is not None:
        # 键刷新写入容错（code-review item f4ca8b4c7df2，与 _judge_round_bump
        # 同款「写失败不阻断派发门」）：落盘失败仅 WARNING 留痕——键缺失使
        # 下次重入按 stored_key 比对退回重置分支（计数清零），偏保守方向，
        # 不得因簿记写失败放大为整轮验证降级。
        try:
            pipeline._context.state_machine.update_spec(
                spec_name, {_JUDGE_ROUND_REPORT_KEY_FIELD: key}
            )
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"judge 判定上下文键刷新写入失败 '{spec_name}'（不阻断派发门）: "
                f"{type(e).__name__}: {e}",
            )
    return _judge_round_bump(pipeline, spec_name, _JUDGE_REAL_DISPATCHES_FIELD)


def _judge_charge_fasttrack_hit(pipeline, spec_name: str) -> int:
    """记一次 fast-track 复用命中（``_judge_fasttrack_hits``，不计真实派发）。"""
    return _judge_round_bump(pipeline, spec_name, _JUDGE_FASTTRACK_HITS_FIELD)


def _judge_charge_verdict_retry(pipeline, spec_name: str, violations: list) -> str:
    """对一次 judge 重裁决派发分类记账（add-verify-lane-throughput 3.2）。

    记账前先做轮次键校验（``_judge_round_state``：验证轮变化即重置）。分类：
      - violations 全为可补类型（evidence 缺失/截断，``is_expandable_evidence_violation``）
        且轮内扩充名额未用尽 → 占用扩充名额，本次重判 **不计入** 重派计数，
        返回 "expansion"；
      - 否则（含不可补类型、名额耗尽、violations 为空）→ 记一次真实派发
        （轮内 +1、生命周期 ``_judge_real_dispatches`` +1），返回 "real"。

    调用点：``_verify_verdict_evidence`` 违规重派处（该路径直接 run_planner
    不经 gate，轮内计数必须在此同步记账）。
    """
    from core.verdict_check import is_expandable_evidence_violation

    # 轮次键校验副作用保留（验证轮/上下文变化即重置，见函数 docstring）：
    # 读快照不再参与名额判定（b4a9c787b557 改先 bump 后判定）。
    _judge_round_state(pipeline, spec_name)
    expandable = bool(violations) and all(
        is_expandable_evidence_violation(v.get("reason") if isinstance(v, dict) else "")
        for v in violations
    )
    if expandable:
        # 先 bump 后判定（code-review item b4a9c787b557，与 gate 轮内阈值门
        # 及 inconclusive 分支 bb1f09ccbeb9 同口径）：锁外快照判名额后再 bump
        # 的两段式在并发重入下可同时读到未满旧值而双双放行，越过轮内扩充
        # 名额。改为锁内原子递增取 post-increment 值再比较（expanded <= max
        # 等价于旧口径 prev < max）；写失败 -1 按「名额未用」放行扩充
        # （-1 <= max 恒真，与本模块 -1 容错的放行方向一致）；越限不回滚
        # 计数（照 inconclusive 分支同口径），越限请求回落走下方 real 记账。
        expanded = _judge_round_bump(
            pipeline, spec_name, _JUDGE_ROUND_EXPANDED_FIELD
        )
        if expanded <= _JUDGE_ROUND_MAX_EXPANSIONS:
            pipeline._context.logger.info(
                "pm_engine",
                f"judge 重裁决定性为证据扩充 '{spec_name}'（违规均属可补类型，"
                f"本轮扩充 {expanded}/{_JUDGE_ROUND_MAX_EXPANSIONS}）"
                "— 不计入重派计数",
            )
            return "expansion"
    _judge_charge_real_dispatch(pipeline, spec_name)
    return "real"


def _judge_round_verdict_history(pipeline, spec_name: str, limit: int = 5) -> str:
    """历次 judge 结论摘要（升级告警 evidence 用，fail-open 空串）。"""
    try:
        from core.verify_report import read_verdict_stability

        data = read_verdict_stability(pipeline._context.project_root, spec_name) or {}
        rounds = data.get("rounds") or []
        parts = []
        for r in rounds[-limit:]:
            if isinstance(r, dict):
                parts.append(
                    f"{r.get('at') or r.get('timestamp') or '?'}: {r.get('status', '?')}"
                )
        return "；".join(parts)
    except Exception:
        return ""


def _judge_round_escalate(
    pipeline, spec_name: str,
    round_cap: int = _JUDGE_ROUND_MAX_REAL_DISPATCHES,
    budget_near_full: bool = False,
) -> None:
    """轮内停派的人工升级（只发一次/轮，复用 human-escalation-alert 通道）。

    spec 保持 testing 可重试状态（MUST NOT 冻结、MUST NOT 销毁产物）：人工
    处置后重入 testing 按正常路径执行；重复命中（stuck 兜底重入验证轮）仅
    INFO 留痕，不重复告警。

    round_cap / budget_near_full（add-token-budget-escalation-tiers 2.1）：
    预算近满联合压缩时调用方传 round_cap=1（轮内上限由 2 压缩为 1）与
    budget_near_full=True，停派文案注明「预算近满」；缺省参数保持既有文案
    与阈值零变化（未近满路径零回归）。

    口径单源（code-review item 2d93f5f1036a）：告警与 escalated 标记一律取
    本函数重读的 fresh 快照，不消费调用方判阈用的陈旧快照——两读之间判定
    上下文若变化，重读即触发计数重置，此时升级前提不复成立，放弃本次升级
    交由下一门入重新判定（见下方守卫）。
    """
    fresh = _judge_round_state(pipeline, spec_name)
    if fresh["escalated"]:
        pipeline._context.logger.info(
            "pm_engine",
            f"judge 轮内重裁决已达阈值（本轮已升级）'{spec_name}' — 保持 testing "
            f"等待人工处置，不重复告警",
        )
        return
    if fresh["real"] < round_cap:
        # 调用方快照判阈后、此处重读前判定上下文已变化（引擎重写 report.json
        # → 重读触发计数重置、real 归零）：轮内计数只增不清零，fresh 低于
        # 阈值即重置发生的直接证据。放弃本次升级——告警不再拼接两轮数值，
        # escalated 标记也不落在新上下文上（否则合法新执行轮的首轮派发会被
        # _judge_dispatch_gate 的 escalated 短路拦下，须待上下文再变一次才
        # 自愈）。
        pipeline._context.logger.info(
            "pm_engine",
            f"judge 轮内升级前提已失效 '{spec_name}'（重读时判定上下文已变化，"
            f"轮内真实派发计数已重置为 {fresh['real']}）— 放弃本次升级，"
            "交由下一门入重新判定",
        )
        return
    # 置标记与 fresh 复核收进同一把 .STATE.md.lock（code-review item
    # 93956b8a2204，复用 _consume_judge_cap_repair_exempt 的单次锁内 CAS
    # 范式）：原先 fresh 重读与 escalated 写入分处两次独立临界区，并发新
    # 执行轮可在两读之间重置轮次键，使 escalated=True 盲落到新判定上下文
    # ——合法新执行轮的首派即被 _judge_dispatch_gate 的 escalated 短路拦下
    # （须待上下文再变一次才自愈）。锁内复核轮次键仍等于 fresh 观测的上下文、
    # 且锁内最新轮内计数仍达阈值才写标记，任一不成立即放弃本次升级（与上方
    # fresh 守卫同款「交由下一门入重新判定」）。锁内不落日志、不做 IO
    # （baseline 键在入锁前读取），告警与留痕仍在锁外。
    sm = pipeline._context.state_machine
    baseline_round = fresh["round"]
    baseline_key = _judge_report_context_key(pipeline, spec_name)
    applied: dict = {}
    context_drifted = False

    def _mutate(specs):
        nonlocal context_drifted
        entry = specs.get(spec_name)
        if not isinstance(entry, dict):
            return False, False
        try:
            same_round = int(entry.get(_JUDGE_ROUND_ID_FIELD)) == baseline_round
        except (TypeError, ValueError):
            same_round = False
        # stored 键统一 str 归一后比对；任一侧缺失跳过比对（与
        # _judge_round_state 同口径）。
        stored_key = entry.get(_JUDGE_ROUND_REPORT_KEY_FIELD)
        stored_key = str(stored_key).strip() if stored_key is not None else None
        key_matches = (
            stored_key is None or baseline_key is None
            or stored_key == baseline_key
        )
        try:
            locked_real = int(entry.get(_JUDGE_ROUND_REAL_FIELD) or 0)
        except (TypeError, ValueError):
            locked_real = 0
        if not same_round or not key_matches or locked_real < round_cap:
            # 两临界区之间判定上下文已被并发重置（或锁内计数低于阈值）——
            # 升级前提不复成立，带出锁外放弃本次升级。
            context_drifted = True
            return False, False
        found = sm._apply_updates_entry(
            specs, spec_name, {_JUDGE_ROUND_ESCALATED_FIELD: True}, applied
        )
        return found, found

    marked = False
    try:
        # 写入失败不得炸穿派发门（code-review fa230eb24c59，与
        # _judge_inconclusive_cap_escalate 对齐）：锁竞争超时/IO 错误仅
        # WARNING 留痕，不阻断停车——「停止派发、人工升级、spec 保持
        # testing」的停车语义由下方告警兑现，STATE 旗标缺失只影响去重
        # （重复命中时重复告警一次，可接受）。
        marked = sm._mutate_locked(_mutate)
        if marked:
            sm._log_update_applied(spec_name, applied)
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 轮内停派升级标记写入失败 '{spec_name}'（不阻断停车）: "
            f"{type(e).__name__}: {e}",
        )
    if context_drifted:
        pipeline._context.logger.info(
            "pm_engine",
            f"judge 轮内升级前提已失效 '{spec_name}'（置标记前锁内复核发现"
            "判定上下文已被并发重置）— 放弃本次升级，交由下一门入重新判定",
        )
        return
    history = _judge_round_verdict_history(pipeline, spec_name)
    # 展示口径（code-review item 298e0cf91f0b）：派发门走「先 bump 后判定」，
    # post-increment 越限（含本次被阻止尝试）后才进入本函数，fresh 重读必然
    # 已把本次计入——文案与 evidence 展示实际已派发次数须扣除本次被阻止
    # 尝试，与生命周期 ``_judge_real_dispatches``（被阻止分支不递增）口径
    # 对齐，避免人工按告警数值对账差一。至此 fresh["real"] >= round_cap >= 1
    # （上方守卫已拦截重置），dispatched >= 0 恒成立。
    dispatched = fresh["real"] - 1
    pipeline._context.logger.error(
        "pm_engine",
        f"judge 轮内重裁决达阈值 '{spec_name}'（本轮真实派发 "
        f"{dispatched} 次，第 {dispatched + 1} 次派发被阻止；轮内上限 "
        f"{round_cap}"
        + ("，预算近满" if budget_near_full else "")
        + "）— 停止派发，人工升级；"
        f"spec 保持 testing 可重试",
    )
    # 升级通道自身失败不得抛穿裁决流程（与 escalation.py 升级路径对齐，
    # code-review item 7e0509f14fdd）：轮内停派升级告警失败仅 WARNING
    # 留痕，spec 保持 testing 可重试的停派结论不受影响。
    try:
        pipeline._context.escalation_notifier(
            spec_name=spec_name,
            signal_type="judge_round_rerun_cap",
            severity="major",
            description=(
                f"'{spec_name}' 第 {fresh['round']} 轮验证内 judge 重裁决达阈值"
                f"（真实派发 {dispatched} 次，第 {dispatched + 1} 次派发被阻止；"
                f"轮内上限 {round_cap}"
                + ("，预算近满" if budget_near_full else "")
                + "）—已停止派发等待人工处置，spec 保持可重试状态"
            ),
            evidence=(
                f"spec={spec_name}; verify_round={fresh['round']}; "
                f"round_real_dispatches={dispatched}; round_cap={round_cap}; "
                f"budget_near_full={budget_near_full}; 历次结论: {history or '无记录'}"
            ),
            recommended_action=(
                (
                    "预算近满：judge 判定面已按 agents.token_conserve_ratio 压缩轮内"
                    "派发额度；可选收敛复验/冻结止损/raise_budget 处置，或检查本轮"
                    " judge 反复重裁决根因后重入 testing"
                )
                if budget_near_full
                else (
                    "检查本轮 judge 反复重裁决根因（场景集是否冻结生效/失败是否复现一致/"
                    "产物是否被并发改写）；人工处置后重入 testing 即按正常路径执行"
                )
            ),
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 轮内停派升级告警失败 '{spec_name}'（非阻塞）: "
            f"{type(e).__name__}: {e}",
        )


def _judge_dispatch_gate(pipeline, spec_name: str):
    """judge 派发前置守卫（judge-rerun-stability R1 + add-verify-lane-throughput 3.1）。

    调用点在阶段3 judge 派发处（三阶段主路径 + 全绿快道回退）：
      - judge_rerun_count +1（含被稳定性复用跳过但未实际派发的判定次数）；
        inconclusive 重验旗标置位时例外（fix-env-exemption-exit-reachability
        D3）：派发计入独立计数器 _judge_inconclusive_dispatches（上限 =
        verify_engine.inconclusive_max_attempts），_judge_rerun_count 不动；
      - 总数超上限（_MAX_JUDGE_RERUNS=5）→ blocked + 人工升级告警，hard cap
        触发时 judge_rerun_count 与 _verify_fail_rounds 一并冻结
        （_judge_cap_frozen 标记，两者的自动递增全部失效）；独立计数器到顶
        则走 _judge_round_escalate 同款人工升级停车（不冻结）；
        修复推进豁免（evo-judge-rerun-cap-repair-exempt 1.3）：超上限判定
        为真且修复申报受理置位的豁免旗标在位时，消费豁免放行本次派发
        （常规与预算近满压缩两分支同接，主计数照常累计不回退）；
      - verdict 稳定（spec 戳未变 && report.json mtime 未变 && 连续两轮
        一致）→ 返回合成复用结果（不新起 judge run，叫停连发重派），并记
        fast-track 命中（``_judge_fasttrack_hits``，不计真实派发）；
      - 轮内重裁决阈值（3.1，先于全局硬上限触发的语义位在稳定性复用之后）：
        本轮真实派发已达 2 次仍需再派 → 停止派发 + 人工升级告警（含历次结论
        摘要），spec 保持 testing 可重试，返回 False 供调用方让位退出。

    Returns:
      - None：正常派发 judge（已记一次真实派发）；**例外**——report.json 缺失
        （无判定上下文可治理）分支同样返回 None，但放行且不计数：真实派发与
        轮内派发计数均不记账，spec 级硬上限仍然兜底（code-review item
        f131ee6d88f6，消费方 MUST NOT 据 None 反推已记账）；轮次计数重置
        落盘失败分支同款放行且不计数（item d5ee0b2e81d7：持久基线不可信，
        不在陈旧基线上递增）；
      - AgentRunResult：verdict 稳定复用的合成结果（调用方直接采纳）；
      - False：硬上限已 blocked，或轮内重裁决停派（人工升级已发），调用方应
        return 让位。
    """
    from core.verify_report import is_verdict_stable, read_verdict_stability

    # 轮内停派已生效的判定不再计入全局重跑数（code-review item 5cb6790efc98）：
    # _judge_round_escalated 置位后，每次 stuck 兜底/重试重入本 gate 都不会再
    # 实际派发；若仍无条件 delta=1，judge_rerun_count 很快越过 _MAX_JUDGE_RERUNS
    # 触发 _judge_hard_cap_freeze——与轮内停派「spec 保持 testing 可重试、
    # MUST NOT 冻结」的承诺直接冲突（人工面对的是需 unfreeze 的冻结态而非
    # 可重试 testing）。经 _judge_round_state 读旗标：轮次/判定上下文变化时
    # 它自动重置 escalated=False，合法新执行轮照常恢复计数与派发；已停派则
    # 直接让位返回，计数停增（首次升级告警已由置位时的 _judge_round_escalate
    # 发出，此处不复读避免逐次重复告警）。
    if _judge_round_state(pipeline, spec_name)["escalated"]:
        return False
    # ── 预算近满联合压缩（add-token-budget-escalation-tiers 2.1/2.2）──
    # ratio 达 agents.token_conserve_ratio（配置启用）时：spec 级剩余可重跑
    # 次数压缩为 1、轮内真实派发上限由 2 压缩为 1，冻结/停派文案注明预算近满。
    # 未近满/未配置（conserving=False）时下方两条判定与现状完全一致
    # （spec 级硬上限 5、轮内派发阈值 2、文案形态均不变，零行为回归）。
    conserve = _budget_conserve_state(pipeline, spec_name)
    conserving = conserve["enabled"] and conserve["near_full"]
    round_cap = (
        _JUDGE_CONSERVE_ROUND_MAX_REAL_DISPATCHES
        if conserving
        else _JUDGE_ROUND_MAX_REAL_DISPATCHES
    )
    # ── judge 预算隔离分流（fix-env-exemption-exit-reachability D3/3.3）──
    # inconclusive 重验旗标置位（env 豁免握手/inconclusive 升级链的重验窗口）
    # → 本次派发计入独立计数器 ``_judge_inconclusive_dispatches``（上限 =
    # verify_engine.inconclusive_max_attempts 配置值），**不递增**
    # _judge_rerun_count——「重验等人工」与「judge 生命周期硬上限」两个互不
    # 知情的预算不再赛跑，到 admin 出口永不因 judge_rerun_cap 触顶被截断；
    # 独立计数器到顶复用 _judge_round_escalate 同款人工升级停车（不冻结），
    # 自有上限兜底防旗标泄漏导致的无限派发。
    # 旗标未置 → 既有 _judge_rerun_count 语义零变化（含 _judge_cap_frozen
    # 冻结早退）。
    if _inconclusive_reverify_flag_set(pipeline, spec_name):
        cap = _read_int_config(
            pipeline, "verify_engine.inconclusive_max_attempts", 2
        )
        # 先 bump 后判定（code-review item bb1f09ccbeb9，与 _judge_rerun_count
        # 分支及 infra_classify.resolve_infra_retry_decision 同口径）：原先读与
        # 递增分属两次独立 STATE 访问，两次并发重入可同时读到未超限旧值而
        # 双双放行，独立上限兜底在窗口内失真；改为锁内原子递增取回
        # post-increment 计数再比较（count > cap 等价于旧口径 prev >= cap，
        # 预算语义不变）。写失败 -1 与 _judge_rerun_count 分支同容错（-1 > cap
        # 恒假 → 不误触到顶停车、放行派发）；到顶拒绝路径不回滚计数（该分支
        # 同样不回滚，post-increment count 照传入升级文案）。
        count = _judge_inconclusive_dispatches_bump(pipeline, spec_name)
        if count > cap:
            _judge_inconclusive_cap_escalate(pipeline, spec_name, count, cap)
            return False
    else:
        if conserving:
            # 预算近满压缩：压缩首次生效时把派发前计数锚定为基线（STATE 持久
            # 字段 _judge_conserve_base），此后剩余可重跑额度压缩为
            # _JUDGE_CONSERVE_REMAINING（=1）——post-increment 计数越过
            # 「基线+剩余额度」即走既有 hard cap 冻结路径（预算面不产生冻结，
            # 冻结仍由计数触顶触发，文案注明预算近满）。基线高于当前计数
            # （verified 清零等计数回退）时重锚定，防陈旧基线抬高额度。
            # 读侧统一走 _safe_read_entry 降级（STATE 瞬态 IO/解析异常不再
            # 从派发门上抛；读失败按空条目继续 → base=-1 → 重锚定为当前计数）。
            conserve_entry = _safe_read_entry(
                pipeline, spec_name, "预算压缩基线读取"
            )
            try:
                base = int(conserve_entry.get("_judge_conserve_base", -1))
            except (TypeError, ValueError):
                base = -1
            pre = pipeline._judge_rerun_count(spec_name)
            if base < 0 or base > pre:
                base = pre
                # 基线写失败按内存基线兜底（不阻断派发门，同本模块
                # f4ca8b4c7df2 容错口径）：落盘缺失只影响下次重入的基线
                # 连续性（下次重锚定），不放大为整轮验证降级。
                try:
                    pipeline._context.state_machine.update_spec(
                        spec_name, {"_judge_conserve_base": base}
                    )
                except Exception as e:
                    pipeline._context.logger.warning(
                        "pm_engine",
                        f"judge 预算压缩基线写入失败 '{spec_name}'（不阻断派发门）: "
                        f"{type(e).__name__}: {e}",
                    )
            count = pipeline._judge_rerun_count(spec_name, delta=1)
            # 有效上限与常规硬上限取交集（code-review item 14e705574159）：
            # 压缩首次生效时基线可恰已锚定在硬上限（如第 5 次 run 自身把
            # _tokens_in 推过阈值，base=5），base+余量=6 会让本分支比常规
            # 分支（count > _MAX_JUDGE_RERUNS 即冻结）反多放行一次派发——
            # 取 min 保证压缩额度永不越过既有 hard cap；豁免消费判定位置
            # 不变（仍由本越限判定短路守卫）。
            conserve_cap = min(base + _JUDGE_CONSERVE_REMAINING, _MAX_JUDGE_RERUNS)
            if count > conserve_cap:
                # evo-judge-rerun-cap-repair-exempt 1.3：修复推进豁免在位时
                # 消费放行（清旗标、豁免消费计数 +1、不进冻结）；旗标不在位
                # 走既有 hard cap 冻结。主计数不回退（上方 delta=1 已累计）。
                if not _consume_judge_cap_repair_exempt(pipeline, spec_name):
                    pipeline._judge_hard_cap_freeze(
                        spec_name, count, budget_near_full=True
                    )
                    return False
        else:
            count = pipeline._judge_rerun_count(spec_name, delta=1)
            if count > _MAX_JUDGE_RERUNS:
                # evo-judge-rerun-cap-repair-exempt 1.3：常规分支同接豁免——
                # 判定短路保证仅超上限时才消费旗标（count ≤ 上限旗标保留待
                # 后续轮）；inconclusive 分流分支（独立计数器）不涉及豁免。
                if not _consume_judge_cap_repair_exempt(pipeline, spec_name):
                    pipeline._judge_hard_cap_freeze(spec_name, count)
                    return False
    if not is_verdict_stable(pipeline._context.project_root, spec_name):
        # ── 轮内重裁决阈值门（add-verify-lane-throughput 3.1）──
        # 治理对象是「同一份已落盘报告的反复重裁决」：report.json 缺失
        # （内存/合成执行环境、judge 前置产物未落盘）即无可治理的判定
        # 上下文，放行且不计数（spec 级硬上限仍然兜底）。
        if _judge_report_context_key(pipeline, spec_name) is None:
            return None
        # 轮次键校验（_judge_round_state：验证轮/判定上下文变化即重置）的
        # 副作用必须保留在 bump 之前，否则陈旧高计数会直接误触停派。
        round_state = _judge_round_state(pipeline, spec_name)
        if not round_state.get("reset_persisted", True):
            # 重置落盘失败（code-review item d5ee0b2e81d7）：持久轮内计数
            # 基线未知（可能仍是上一判定上下文已到上限的陈旧值），随后
            # bump_counters 锁内读最新持久值 +1 会落在陈旧基线上——旧上下文
            # 真实派发已达 round_cap 时，新上下文首派即被误判越限走停派。
            # 保守放行本次派发且不递增（None = 放行且不计数，与上方 report
            # 缺失分支同款消费语义），spec 级硬上限（上方已 delta=1）仍兜底。
            return None
        # 先 bump 后判定（code-review item b4a9c787b557，与上方 inconclusive
        # 分支 bb1f09ccbeb9 及 infra_classify.resolve_infra_retry_decision 同
        # 口径）：原先锁外快照判 state["real"] >= round_cap 通过后才经
        # _judge_charge_real_dispatch 锁内记账，两次并发重入可同时读到未超限
        # 旧值而双双放行，轮内上限 2 在窗口内失真。改为锁内原子递增取
        # post-increment 计数再比较（charged > round_cap 等价于旧口径
        # prev >= round_cap，预算语义不变）；写失败 -1 与 inconclusive 分支
        # 同容错（-1 > round_cap 恒假 → 放行派发）；越限路径不回滚计数（照
        # inconclusive 分支同口径，post-increment 计数照传入升级文案——
        # _judge_round_escalate 内部重读 fresh 快照时计数已含本次派发，
        # 升级前提 fresh["real"] >= round_cap 照常成立）。
        charged_real = _judge_round_bump(pipeline, spec_name, _JUDGE_ROUND_REAL_FIELD)
        if charged_real > round_cap:
            _judge_round_escalate(
                pipeline, spec_name, round_cap=round_cap, budget_near_full=conserving
            )
            return False
        # 轮内字段已由上方 bump 记账，传 round_charged 避免二次 bump；
        # 生命周期计数与判定上下文键刷新照旧。
        _judge_charge_real_dispatch(pipeline, spec_name, round_charged=charged_real)
        return None
    # 稳定性复用命中 = fast-track 命中（design 决策 5：gate 返回合成结果即
    # 命中，不计入真实派发）。
    _judge_charge_fasttrack_hit(pipeline, spec_name)
    # 稳定性复用：返回合成结果，下游采纳尾段继续（_read_planner_result
    # 读到上次 judge 落盘的 .fenix-run-result.json，verdict 一致即等价）。
    data = read_verdict_stability(pipeline._context.project_root, spec_name) or {}
    rounds = data.get("rounds") or []
    latest = rounds[-1] if rounds else {}
    status = latest.get("status") if isinstance(latest, dict) else "unknown"
    text = (
        f"verdict 稳定复用（连续两轮一致，status={status}，spec 戳与"
        f"report.json 未变）— 跳过 judge 派发"
    )
    pipeline._context.logger.info("pm_engine", f"[阶段3] verdict 稳定复用 '{spec_name}' — {text}")
    from core.agent_runner.runner import AgentRunResult

    return AgentRunResult(
        run_id="verdict-stable-reuse",
        spec_name=spec_name,
        agent_type="planner-judge",
        success=True,
        duration_seconds=0.0,
        output=text,
    )


def _judge_stability_fail_trajectory(pipeline, spec_name: str) -> str:
    """verdict_stability 侧车轮内失败集轨迹串（evo-judge-rerun-cap-repair-exempt 2.1）。

    读 verdict_stability.json 的 rounds[].failed_ids（复用 verify_report
    既有读取 ``read_verdict_stability``，缺失/损坏 fail-open 返回 None →
    空串降级省略，不阻塞冻结）；侧车仅保留最近两轮，轨迹至多两个轮次点。
    任何取数异常按空串兜底——evidence 增强属观测面，不得放大为冻结主路径
    故障。
    """
    try:
        from core.verify_report import read_verdict_stability

        data = read_verdict_stability(pipeline._context.project_root, spec_name)
        # code-review ef6d95608851：rounds 取数与逐轮解析整体纳入 try
        # （参照 _judge_round_verdict_history 全段包裹）——侧车被外部改写为
        # 畸形形态（rounds 非 list、某轮 failed_ids 非 list）时不得抛出，
        # 否则异常穿出 _judge_dispatch_gate 中断硬上限冻结主路径。
        rounds = (data or {}).get("rounds") or []
        if not isinstance(rounds, list):
            return ""
        parts: list = []
        for rnd in rounds:
            if not isinstance(rnd, dict):
                continue
            failed_ids = rnd.get("failed_ids") or []
            if not isinstance(failed_ids, (list, tuple)):
                continue
            ids = [str(i) for i in failed_ids if i]
            status = str(rnd.get("status") or "unknown")
            parts.append(f"{status}: failed={len(ids)} [{','.join(ids)}]")
        return " | ".join(parts)
    except Exception:  # noqa: BLE001 — 取数/解析失败降级省略
        return ""


def _consume_judge_cap_repair_exempt(pipeline, spec_name: str) -> bool:
    """消费一次修复推进豁免（evo-judge-rerun-cap-repair-exempt 1.3）。

    judge 派发门超上限判定为真且豁免旗标在位时调用：清旗标（消费即清）、
    豁免消费计数 +1（生命周期封顶由置位侧 `_record_repair_claim` 依据
    ``JUDGE_CAP_EXEMPT_MAX`` 把守），放行本次派发（调用方不进
    `_judge_hard_cap_freeze`）。旗标不在位或整个 mutation 失败返回 False，
    调用方按既有冻结流程处置。

    - 置位点唯一 = 修复申报受理记账（pipeline._record_repair_claim），本
      函数只消费不置位；主计数 ``_judge_rerun_count`` 不回退（派发门上游
      delta=1 已照常累计，豁免轮预算照烧）。
    - 失败口径（code-review 3083032358e3）：清旗标与消费计数收进同一把
      ``.STATE.md.lock`` 临界区后，「清旗标成功而计数 bump 失败」不再可能
      ——原先计数 bump 独立成写、失败仅 WARNING 放行保留（「至多损失一次
      封顶额度」只在单次失败下成立，磁盘/锁持续异常期间可连续放行、实际
      消费次数越过生命周期封顶 3 次且无补偿）。现在整个 mutation 失败
      （含落盘 IO）一律按既有「清旗标失败=未消费」fail-closed 口径走冻结
      路径（冻结误触好过豁免失控放行），放行保留的代价有界且可对账。
    - 单次消费语义（code-review item 15f8c082fa73）：原先「read_one 锁外读
      旗标 → update_spec 锁外清旗标」分处两次独立临界区，两个并发重入的派发
      门可同时读到旗标在位并双双放行（一次豁免被消费两次）。改经
      ``_mutate_locked`` 锁内回调完成「判真 → 清旗标」单点 CAS（与
      pipeline.family._consume_family_waiver 同范式，code-review
      f7a110bfe0b1）：判真与复位基于锁内最新条目，后到方读到的是先到方复位
      后的值、按未消费走冻结；复位写复用 ``_apply_updates_entry``（updated
      刷新等写语义单点维护），留痕在锁外照常输出（「写入必留痕」约定）。
    """
    sm = pipeline._context.state_machine
    applied: dict = {}
    consumed = False
    used = None

    def _mutate(specs):
        nonlocal used
        entry = specs.get(spec_name)
        # 非法/缺失条目按未持有处置（不写不改不落盘），与原 read_one 缺失时
        # 「旗标不在位」语义一致。
        if not isinstance(entry, dict):
            return False, False
        if not _state_flag_true(entry, JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD):
            return False, False
        # 豁免消费计数与清旗标同临界区递增（code-review 3083032358e3）：锁内
        # 读现值 +1 后随同一份全量回写落盘，不再有第二次独立 bump 写窗口——
        # 「清旗标成功而计数失败」不可能发生。脏值按 0 兜底（与置位侧
        # _record_repair_claim 的消费计数取数同防御口径）。
        try:
            used = int(entry.get(JUDGE_CAP_EXEMPT_USED_FIELD, 0) or 0) + 1
        except (TypeError, ValueError):
            used = 1
        found = sm._apply_updates_entry(
            specs, spec_name,
            {
                JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD: False,
                JUDGE_CAP_EXEMPT_USED_FIELD: used,
            },
            applied,
        )
        return found, found

    # 契约声明（code-review 4fe0c328e56a，同 escalation._read_int_config 的
    # 跨模块契约声明先例）：下方消费的 `_mutate_locked` / `_apply_updates_entry`
    # / `_log_update_applied` 属 StateMachine 锁内原子转换路径的跨模块事实
    # 契约——单次消费 CAS 语义依赖三者签名与 ``.STATE.md.lock`` 锁语义不变，
    # StateMachine 侧重构（改名/挪位/改签名）MUST 同步本文件。
    try:
        consumed = sm._mutate_locked(_mutate)
        if consumed:
            sm._log_update_applied(spec_name, applied)
    except Exception as e:  # noqa: BLE001 — 整个 mutation 失败按未消费走冻结
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 豁免消费失败（清旗标+计数同一锁内，未落盘）'{spec_name}'"
            f"（按未消费走冻结路径）: {type(e).__name__}: {e}",
        )
        return False
    if not consumed:
        return False
    pipeline._context.logger.info(
        "pm_engine",
        f"judge 重跑超上限但修复申报豁免在位 '{spec_name}' — 消费豁免放行"
        f"本次派发（生命周期豁免消费 {used} 次）",
    )
    return True


def _judge_hard_cap_freeze(pipeline, spec_name: str, count: int,
                           budget_near_full: bool = False) -> None:
    """judge 重跑硬上限处置：blocked + 人工升级告警，计数器一并冻结（R1）。

    judge_rerun_count 与 _verify_fail_rounds 正交；hard cap 触发时两者一并
    冻结（_judge_cap_frozen 标记使两侧自动递增全部失效），与 fail-closed
    同语义需人工裁决放行。

    budget_near_full（add-token-budget-escalation-tiers 2.1）：预算近满联合
    压缩触发的越限（剩余可重跑额度压缩为 1 后仍超），冻结/告警文案注明
    「预算近满」并在 recommended_action 列出 raise_budget 处置；缺省 False
    保持既有文案零变化。

    fix-judge-budget-counters-alignment D4：告警 evidence 拼入场景修复预算
    状态——①修复耗尽字段值（STATE 持久字段 _scenario_repair_exhausted_rounds）；
    ②生命周期修复申报轮数与耗尽后拒收轮数（pipeline 受理门写点维护的预算
    口径字段）；③最近一次修复申报摘要（受理门写点留痕，场景 id 级截断）。
    三项均具名 STATE 来源，MUST NOT 依赖日志回捞。recommended_action 按耗尽
    与否分叉：耗尽 → 剩余 test-defect 走人工修复或归因豁免；未耗尽 → 既有
    「检查反复重跑根因」文案。

    evo-judge-rerun-cap-repair-exempt 2.1：evidence 追加 verdict_stability
    侧车的轮内失败集轨迹（rounds[].failed_ids 序列，侧车仅保留最近两轮、
    轨迹至多两个轮次点）——人工解冻决策可直接看到「失败集是否在收缩」；
    侧车缺失/损坏 fail-open 降级省略该段，不阻塞冻结主路径。
    """
    # 修复预算上下文取数（脏值按 0 兜底，与 _judge_rerun_count 同防御；
    # 取数失败不阻断冻结主路径——冻结本身 fail-closed 优先落盘）。
    # read_one 经 read_all 读 STATE.md 含磁盘 IO 且不吞 OSError，观测面
    # 取数失败按空条目降级（比照 _judge_stability_fail_trajectory 同款
    # 「不放大为冻结主路径故障」纪律），仅 WARNING 留痕。
    try:
        entry = pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — STATE 取数失败按空条目降级
        entry = {}
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 硬上限冻结证据取数失败（STATE 读取异常，按空条目降级，"
            f"不阻断冻结主路径）'{spec_name}': {type(e).__name__}: {e}",
        )

    def _int_field(name: str) -> int:
        try:
            return int(entry.get(name, 0) or 0)
        except (TypeError, ValueError, OverflowError):
            return 0

    exhausted_rounds = _int_field(SCENARIO_REPAIR_EXHAUSTED_FIELD)
    claim_rounds = _int_field(JUDGE_REPAIR_CLAIMS_FIELD)
    rejected_rounds = _int_field(JUDGE_REPAIR_REJECTED_FIELD)
    last_summary = str(entry.get(JUDGE_REPAIR_LAST_SUMMARY_FIELD) or "").strip()
    # code-fix 0eda9bae5886：改走 freeze_for_human 单一入口——原先裸
    # update_spec 置 blocked 无 frozen 结构化标记、error 亦无 FREEZE_ERROR_
    # PREFIX，blocked_stuck 看门狗的三选一豁免（frozen 字段 / 'frozen:'
    # 前缀 / '用户指令' 子串）全不命中，声称「等待人工裁决」却会被自动派
    # admin run。frozen 与人工升级告警经该入口成对落盘；升级通道（告警回调
    # 与 arbiter hook）自身失败由 freeze_for_human 内部容错承接（记 WARNING、
    # 不回滚冻结，code-review item 7e0509f14fdd 语义）——但其首段 update_spec
    # 含磁盘 IO 且不吞 OSError，磁盘满/权限异常会沿本函数 → _judge_dispatch_gate
    # 上抛中断本轮 verdict 处置，故调用点再包一层容错（比照 infra_classify
    # 同因失败哨冻结，code-review item 738682ae5449）：冻结落盘失败仅 ERROR
    # 留痕——judge_rerun_cap 语义下 spec 未冻结可由下一轮超限重触发兜底。
    freeze_persisted = True
    # add-token-budget-escalation-tiers 2.1：预算近满压缩触发的越限文案
    # （注明「预算近满」；缺省分支保持既有文案逐字不变，零回归）
    cap_text = (
        (
            f"judge 重跑超上限（预算近满，剩余可重跑额度已压缩为 "
            f"{_JUDGE_CONSERVE_REMAINING}，count={count}，常规上限 "
            f"{_MAX_JUDGE_RERUNS}）— 已冻结"
        )
        if budget_near_full
        else f"judge 重跑超上限（{count}/{_MAX_JUDGE_RERUNS} 轮）— 已冻结"
    )
    if budget_near_full:
        rec_action = (
            "预算近满（agents.token_conserve_ratio 达阈值）：可选收敛复验/"
            "冻结止损/raise_budget 处置；人工解冻（unfreeze）后重跑额度恢复"
        )
    elif exhausted_rounds >= 1:
        rec_action = (
            "场景修复预算已耗尽（无修复纯归因模式运行中）：重跑超上限主要由"
            "耗尽后 test-defect 复判重跑贡献——剩余 test-defect 走人工修复"
            "或归因豁免路径处置；人工解冻（unfreeze）后修复预算重新获得"
        )
    else:
        rec_action = (
            "检查验证为何反复重跑 judge（场景集冻结是否生效/失败是否复现一致）；"
            "人工裁决后重置验证，计数器随 verified 落定清零点恢复"
        )
    # evo-judge-rerun-cap-repair-exempt 2.1：轮内失败集轨迹（观测面增强，
    # 取数失败/侧车缺失按空串降级省略，不阻塞冻结主路径）。
    fail_trajectory = _judge_stability_fail_trajectory(pipeline, spec_name)
    evidence_text = (
        f"spec={spec_name}; judge_rerun_count={count}; "
        f"budget_near_full={budget_near_full}; "
        f"修复预算状态: 耗尽={exhausted_rounds}（_scenario_repair_exhausted_rounds）; "
        f"生命周期修复申报={claim_rounds} 轮（其中耗尽后拒收 "
        f"{rejected_rounds} 轮）; 最近修复申报摘要="
        f"{last_summary or '无记录'}"
    )
    if fail_trajectory:
        evidence_text += f"; 失败集轨迹: {fail_trajectory}"
    try:
        # code-review ec8c543d2eef：freeze_for_human 在 SPEC 缺失/并发删除
        # （update_spec 返回 False）或锁内守卫拒绝时记 warning 并返回 False
        # 而不抛异常——消费该返回值，避免落盘失败时下方收尾仍宣称「已冻结」。
        freeze_persisted = bool(
            pipeline._context.state_machine.freeze_for_human(
                spec_name,
                error=(
                    f"{cap_text}。详见 `spec/changes/{spec_name}/verification-report.md`"
                ),
                signal_type="judge_rerun_cap",
                severity="major",
                description=(
                    f"'{spec_name}' {cap_text}，已冻结等待人工裁决"
                ),
                evidence=evidence_text,
                recommended_action=rec_action,
                alert_callback=pipeline._context.escalation_notifier,
                extra_updates={JUDGE_CAP_FROZEN_FIELD: True},
            )
        )
    except Exception as e:
        freeze_persisted = False
        pipeline._context.logger.error(
            "pm_engine",
            f"judge 重跑硬上限冻结转人工写盘失败 '{spec_name}'（frozen/blocked "
            f"本轮未落盘，下一轮超限可重触发）: {type(e).__name__}: {e}",
        )
    # 收尾留痕按冻结是否落盘分叉（code-review item 6d1192064f0a，比照
    # 6d5db0d31b「日志宣称与实际状态相反」缺陷形态）：写盘失败路径不得再
    # 宣称「已冻结为 blocked」误导人工对账，降级 WARNING 沿用上方失败口径。
    if freeze_persisted:
        pipeline._context.logger.error(
            "pm_engine",
            f"judge 重跑硬上限 '{spec_name}'（{count} 轮）— " f"冻结为 blocked，等待人工裁决",
        )
    else:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 重跑硬上限 '{spec_name}'（{count} 轮）— frozen/blocked "
            "本轮未落盘，下一轮超限可重触发",
        )


# ── judge 预算隔离（fix-env-exemption-exit-reachability D3/3.3）──────────


def _inconclusive_reverify_flag_set(pipeline, spec_name: str) -> bool:
    """读 inconclusive 重验旗标（judge 预算分流的分流判据）。

    STATE 布尔字段字符串归一读法（含 bool('False') 陷阱与字面量口径）
    单源于 _state_flag_true，与 _judge_round_state 的 escalated 同口径。
    """
    from core.state_machine import IN_INCONCLUSIVE_REVERIFY_FIELD

    entry = _safe_read_entry(pipeline, spec_name, "inconclusive 重验旗标读取")
    return _state_flag_true(entry, IN_INCONCLUSIVE_REVERIFY_FIELD)


def _judge_inconclusive_dispatches_bump(pipeline, spec_name: str) -> int:
    """重验窗口内 judge 派发计入独立计数器（不烧 _judge_rerun_count 生命周期账）。

    锁内原子递增（与 _judge_round_bump 同款）；读侧脏值按 0 兜底。

    写失败容错（code-review item f4ca8b4c7df2，与 _judge_round_bump 同款
    防护）：bump_counters 属 IO 且不吞 OSError，磁盘满/权限异常仅 WARNING
    留痕并返回 -1（计数不可得），不炸穿派发门。
    """
    from core.state_machine import JUDGE_INCONCLUSIVE_DISPATCHES_FIELD

    try:
        final = pipeline._context.state_machine.bump_counters(
            spec_name, {JUDGE_INCONCLUSIVE_DISPATCHES_FIELD: 1}
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"judge 重验计数 bump 失败 '{spec_name}'（不阻断派发门，计数不可得）"
            f"field={JUDGE_INCONCLUSIVE_DISPATCHES_FIELD}: {type(e).__name__}: {e}",
        )
        return -1
    return final.get(JUDGE_INCONCLUSIVE_DISPATCHES_FIELD, 0)


def _judge_inconclusive_cap_escalate(
    pipeline, spec_name: str, count: int, cap: int
) -> None:
    """重验窗口 judge 独立计数器到顶的人工升级停车（复用 _judge_round_escalate
    同款手法：不冻结、不销毁产物，只发一次升级告警）。

    spec 保持当前态——人工经 inconclusive_loop choices 一键处置（授予豁免/
    修环境重置）。signal_type=inconclusive_loop：本计数器只在 inconclusive
    重验窗口计数，人工面对的仍是同一裁决。独立计数器到顶是旗标泄漏/异常
    重入的兜底（正常路径人工出口在升级停车即达，远早于本计数器到顶）。
    """
    from core.state_machine import JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD

    dedup_field = JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD
    entry = _safe_read_entry(pipeline, spec_name, "inconclusive 到顶去重旗标读取")
    if _state_flag_true(entry, dedup_field):
        pipeline._context.logger.info(
            "pm_engine",
            f"inconclusive 重验 judge 独立计数已到顶（本 episode 已升级）"
            f"'{spec_name}' — 不重复告警",
        )
        return
    try:
        pipeline._context.state_machine.update_spec(spec_name, {dedup_field: True})
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"inconclusive 计数到顶标记写入失败 '{spec_name}'（不阻断停车）: "
            f"{type(e).__name__}: {e}",
        )
    pipeline._context.logger.error(
        "pm_engine",
        f"inconclusive 重验轮 judge 派发达独立上限 '{spec_name}'"
        f"（{count}/{cap} 次）— 停止派发，人工升级；spec 保持可处置状态",
    )
    # 升级通道自身失败不得抛穿裁决流程（与 _judge_round_escalate 对齐）
    try:
        pipeline._context.escalation_notifier(
            spec_name=spec_name,
            signal_type="inconclusive_loop",
            severity="major",
            description=(
                f"'{spec_name}' inconclusive 重验窗口内 judge 派发达独立上限"
                f"（{count}/{cap} 次）— 已停止派发等待人工处置（env 豁免握手"
                f" episode 的预算隔离兜底）"
            ),
            evidence=(
                f"spec={spec_name}; judge_inconclusive_dispatches={count}; "
                f"cap={cap}"
            ),
            recommended_action=(
                "inconclusive 重验窗口内 judge 派发异常频繁（正常路径应停在升级"
                "停车等人工）：请经 inconclusive_loop choices 一键处置（授予 env "
                "豁免 / 修环境重置重验），或排查旗标泄漏"
            ),
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"inconclusive 计数到顶升级告警失败 '{spec_name}'（非阻塞）: "
            f"{type(e).__name__}: {e}",
        )


def _judge_rerun_count(pipeline, spec_name: str, delta: int = 0) -> int:
    """STATE.md 读取/增量 ``_judge_rerun_count``（判据与 _verify_fail_rounds 正交）。

    judge 派发决策（含被稳定性复用跳过但未实际派发的判定次数）在派发处
    delta=+1 递增；读到 ``_judge_cap_frozen`` 冻结标记时强制不再递增
    （hard cap 触发后 judge 侧计数器冻结，与 _verify_fail_rounds 一并冻结）。
    """
    entry = _safe_read_entry(pipeline, spec_name, "judge 重跑计数读取")
    # 单源布尔归一读法（code-review cce595b55013）：不走裸真值判断——其
    # 正确性隐式依赖 state_machine 布尔转换清单把本字段显式转回 bool，统一
    # 走 _state_flag_true 使本模块布尔 STATE 读法单源化（同
    # _judge_round_escalated/_judge_inconclusive_cap_escalated 口径）。
    frozen = delta and _state_flag_true(entry, JUDGE_CAP_FROZEN_FIELD)
    count = 0
    try:
        count = int(entry.get(JUDGE_RERUN_COUNT_FIELD, 0) or 0)
    except (TypeError, ValueError, OverflowError):
        count = 0
    if frozen:
        # 冻结早退：复用上方受保护转换（脏值按 0 兜底），不再递增
        return count
    if delta:
        # 锁内原子递增（与 _judge_round_bump 同款）：锁外快照读改写会与
        # 其它对同字段的写者（verified 归零、admin 重置清零）互相覆盖丢
        # 增量，使 hard cap 阈值失真。
        # 写失败容错（code-review item f4ca8b4c7df2，与 _judge_round_bump
        # 同款防护）：bump_counters 属 IO 且不吞 OSError，磁盘满/权限异常仅
        # WARNING 留痕并返回 -1（计数不可得）——gate 侧仅做
        # count > _MAX_JUDGE_RERUNS 比较，-1 不会误触发 hard cap 冻结，
        # 计数缺失只影响上限判定精度，不阻断派发门。
        try:
            return pipeline._context.state_machine.bump_counters(
                spec_name, {JUDGE_RERUN_COUNT_FIELD: delta}
            ).get(JUDGE_RERUN_COUNT_FIELD, 0)
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"judge 重跑计数 bump 失败 '{spec_name}'（不阻断派发门，计数不可得）"
                f"delta={delta}: {type(e).__name__}: {e}",
            )
            return -1
    return count


def _all_green_fast_path(pipeline, spec_name: str, report: dict, fail_count: int):
    """全绿快道（judge 效率治理 A，2026-09-06）：0 失败 0 警告 → 机械 verified。

    返回合成 ``AgentRunResult``（run_id=mechanical-all-green）供既有采纳
    尾段原样消费；返回 None = 存在失败/警告，走常规 judge。结果文件写
    primary 路径并**覆盖上一轮 judge 残留**（防 ``_read_planner_result``
    读到旧裁决）。

    fix-verdict-read-failclosed D6（fail-closed 语义反转）：写回失败**不得**
    静默 verified——快道产物是机械合成，写回失败极罕见，此时按「本轮无裁决
    产物」退化为常规 judge（返回 None），由 judge 补一轮真实裁决；绝无
    「按 verified 兜底」的旧语义（读侧缺失文件按通过放行即历史事故根因）。
    """
    summary = report.get("summary") or {}
    # summary 非 dict 形态防御（code-review item e021cfcdf57e）：``or {}`` 只兜
    # 住 None/空值，report.json 被外部改写成 list/str/int 等真值非 dict 时，
    # 下方 summary.get(...) 抛 AttributeError 不落入 except (TypeError,
    # ValueError)，异常会穿出快道判定上抛调用链——比照 fastlane.subset_reverify
    # 同款 isinstance 守卫，非 dict = 不可判定全绿，保守走常规 judge。
    if not isinstance(summary, dict):
        pipeline._context.logger.warning(
            "pm_engine",
            f"全绿快道 summary 非 dict 形态 '{spec_name}' — 不可判定全绿，走常规 judge",
        )
        return None
    # summary 数值字段脏值防御（code-review item 73f3b554171b）：report.json
    # 被外部改写/损坏时 passed/warnings/total 可能是非数值字符串，直接比较会
    # 抛 TypeError 中断快道判定——经 int() 容错归一，脏值=不可判定全绿，保守
    # 走常规 judge。
    # 口径注记（code-review item 1db38719d2b1）：本处与 infra_classify
    # _detect_uniform_verify_failure 已**非同源口径**——infra 侧经 item
    # 37298d2c7523 收敛为 _summary_real_int 严格解析（float/bool/数字字符串
    # 脏值一律抛 TypeError 回落），本处仍是宽容 int()：数字字符串（"3"→3）
    # 会放行参与机械 verified 判定；float 截断在 passed 档只会把通过轮误判为
    # 0 → 退化常规 judge（方向保守）。保留宽容口径的理由：快道只做单轮放行
    # 判定、不参与跨轮连续计数，float 截断不会像同因哨那样把失真累计进熔断
    # 阈值；两侧演进时 MUST 各自独立评估，不得互为镜像引用。
    raw_passed = summary.get("passed", 0)
    raw_warnings = summary.get("warnings", 0)
    raw_total = summary.get("total", 0)
    # bool 形态脏值防御（code-review item c911ad6a1373，与 _budget_conserve_state
    # 的 bool 处置口径对齐）：True 属 int 子类，宽容 int() 会把 report.json 被
    # 外部改写成的 {"passed": true, "total": true} 形态机械判为全绿（passed=1、
    # 分档和 1 == 1+0 通过），把不可判定的脏报告 fail-open 成通过——bool 一律
    # 判不可判定全绿，走常规 judge。注释声明的宽容口径只覆盖数字字符串/float，
    # 未覆盖 bool；float 截断只会退化常规 judge（方向保守），bool 语义相反。
    if any(
        isinstance(v, bool) for v in (raw_passed, raw_warnings, raw_total, fail_count)
    ):
        pipeline._context.logger.warning(
            "pm_engine",
            f"全绿快道 summary 数值字段 bool 形态脏值 '{spec_name}' — "
            "不可判定全绿，走常规 judge",
        )
        return None
    try:
        passed = int(raw_passed or 0)
        warnings = int(raw_warnings or 0)
        total = int(raw_total or 0)
        # fail_count 是调用方原值（summary.failed+errors，未经归一），下方分档
        # 和校验参与求和前比照同款 int 容错——脏值非数值落入上方 except 同走
        # 常规 judge；归一只用于本校验（局部 fail_total），原 fail_count 门
        # 判定语义不变。
        fail_total = int(fail_count or 0)
    except (TypeError, ValueError, OverflowError):
        pipeline._context.logger.warning(
            "pm_engine",
            f"全绿快道 summary 数值字段脏值 '{spec_name}' — 不可判定全绿，走常规 judge",
        )
        return None
    if fail_count != 0 or warnings != 0 or passed <= 0:
        return None
    # 分档和一致性防御（code-review item 0cfbb5a6cd02）：三来源报告正常均
    # 保证 total == passed+warnings+failed+errors（engine._build_report 缺
    # status 键计入 errors 档；裁剪合成按同口径重算；dist 探针块报告全批
    # blocked-env 不入快道）——不等即存在未入任何分档的场景（上游形状漂移/
    # 报告被改写），此形态机械 verified 会连带放行未验证场景，且洗白门禁
    # （仅 0 通过或 env 失败触发）与进度核对均不拦截，故比照上方脏值口径
    # 判不可判定全绿，退化为常规 judge。
    if total != passed + warnings + fail_total:
        pipeline._context.logger.warning(
            "pm_engine",
            f"全绿快道 summary 分档和与 total 不一致 '{spec_name}'"
            f"（total={total} ≠ passed {passed} + warnings {warnings} "
            f"+ 失败 {fail_total}）— 不可判定全绿，走常规 judge",
        )
        return None
    result_path = verify_progress_dir(pipeline, spec_name) / ".fenix-run-result.json"
    text = (
        f"全绿快道: {passed}/{total} 场景通过、"
        "0 失败 0 警告——无分类对象，跳过 judge 机械 verified"
    )
    payload = {
        "spec": spec_name,
        "status": "verified",
        # fix-verify-late-result-terminal-clobber D3：补来源戳——读侧
        # _verifier_result_is_stale/_read_verdict 对 role 缺失一律判不采信，
        # 快道产物缺 role 戳会使同 SPEC 在飞 LLM verifier 完成时必然被拒
        # （2026-09-24 事故误判土壤）。mechanical: true 保留机械来源可辨识。
        "role": "verifier",
        "bugs": [],
        "summary": text,
        "mechanical": True,
    }
    try:
        result_path.parent.mkdir(parents=True, exist_ok=True)
        # 原子写（共用 core.fs_utils.atomic_write_text，code-review 132bd399dd4d
        # 收口同源）：同目录 mkstemp 唯一临时文件 + fsync + os.replace + 尽力
        # 而为目录 fsync，写盘瞬间读侧（Dashboard 轮询）不会读到半截 JSON；
        # 父目录助手内部亦会建（上一行 mkdir 保留为显式前置）。
        atomic_write_text(result_path, json.dumps(payload, ensure_ascii=False, indent=1))
    except OSError as e:
        # fix-verdict-read-failclosed D6：机械写回失败 → 退化常规 judge（返回
        # None），不得按 verified 兜底放行（历史 fail-open 语义已清除）。
        pipeline._context.logger.error(
            "pm_engine",
            f"全绿快道结果文件写回失败 '{spec_name}' — 退化为常规 judge: {e}",
        )
        return None
    pipeline._context.logger.info("pm_engine", f"[阶段3] 全绿快道 '{spec_name}' — {text}")
    from core.agent_runner.runner import AgentRunResult

    return AgentRunResult(
        run_id="mechanical-all-green",
        spec_name=spec_name,
        agent_type="planner-judge",
        success=True,
        duration_seconds=0.0,
        output=text,
    )


# ── judge-rerun-stability：计数/稳定性复用/verified 放行门 ────────────


def _last_planner_cost_usd(pipeline, spec_name: str) -> float | None:
    """最近一次 planner-plan run 的网关回传成本（degrade 上下文用，D3）。

    从验证链侧车 ``.fenix/verify-progress/<spec>/tokens.json`` 取最后一个
    agent_type=planner-plan 条目的 cost_usd。网关不回传时为 None（不伪造）。

    Returns:
        cost_usd 或 None（侧车缺失/无 planner 条目/回传为 None）。
    """
    tokens_json = verify_progress_dir(pipeline, spec_name) / "tokens.json"
    if not tokens_json.is_file():
        return None
    try:
        data = json.loads(tokens_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    runs = data.get("runs")
    if not isinstance(runs, list):
        return None
    for r in reversed(runs):
        if not isinstance(r, dict):
            continue
        if r.get("agent_type") != "planner-plan":
            continue
        cost = r.get("cost_usd")
        if cost is None:
            return None
        try:
            return float(cost)
        except (TypeError, ValueError, OverflowError):
            # OverflowError 同族补齐（code-review item a6eac437e32c）：cost_usd
            # 被改写成巨大 int 时 float() 溢出按取数失败降级返回 None——与
            # _budget_conserve_state/_last_planner_run_cost STATE 段的巨大 int
            # 防御口径对齐，脏值不得穿出本函数破坏降级写点 D3 契约。
            return None
    return None


def _last_planner_run_cost(pipeline, spec_name: str) -> str:
    """最近一次 planner run 的实际成本摘要（冻结转人工告警的裁决参考，D5）。

    从 STATE 累计 ``_cost_usd``/``_tokens_in`` 与 ``.fenix/runs/`` 中该 spec
    最近一次 planner-plan 产物（``planner-plan-<spec>-*.jsonl``）取时长。
    任一来源缺失 → 返回空串（告警附注段 fail-open，不因取数失败阻断升级）。

    Returns:
        人类可读成本摘要（如 ``累计 $176.65 / 2.61亿 tokens；最近 planner
        run 5.3 小时``）；无数据返回空串。
    """
    # STATE 取数失败按空条目降级（比照 _judge_hard_cap_freeze 同款读侧包裹，
    # 与本函数 docstring 的 fail-open 宣言一致：取数失败不阻断升级告警）。
    try:
        spec = pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — 取数失败按空条目降级返回空串
        spec = {}
        pipeline._context.logger.warning(
            "pm_engine",
            f"planner run 成本取数失败（STATE 读取异常，按空条目降级，"
            f"不阻断升级告警）'{spec_name}': {type(e).__name__}: {e}",
        )
    parts: list[str] = []
    try:
        cost = float(spec.get("_cost_usd") or 0)
        tokens_in = int(spec.get("_tokens_in") or 0)
        if cost > 0 or tokens_in > 0:
            cost_txt = f"${cost:.2f}" if cost > 0 else "费用未回传"
            tokens_txt = f"{tokens_in/1e6:.1f}M tokens" if tokens_in else "tokens 未记录"
            parts.append(f"累计 {cost_txt} / {tokens_txt}")
    except (TypeError, ValueError, OverflowError):
        # OverflowError 同族补齐：_cost_usd/_tokens_in 被编辑成巨大数值时
        # float()/int()/除法的溢出亦按取数失败降级，fail-open 契约不穿帮。
        pass
    try:
        runs_dir = pipeline._context.project_root / ".fenix" / "runs"
        if runs_dir.is_dir():
            candidates = sorted(
                # glob.escape（code-review item c0998c655514）：spec 名含
                # [ ] * ? 等元字符时原样拼进 glob 会被解释为字符类/通配——
                # 转义后仅保留字面匹配，归属守卫 run_spec_part 不变。
                p for p in runs_dir.glob(f"planner-plan-{glob.escape(spec_name)}-*.jsonl")
                # 精确归属守卫（范式见 recovery.py）：spec 名互为前缀时
                # glob 命中不得直接认定——planner-plan-fix-x 不得取 fix-x-y 的耗时
                if run_spec_part(p.stem) == spec_name
            )
            if candidates:
                last = candidates[-1]
                duration_s = None
                # 逐行流式读（jsonl 转录可达数十 MB）：只取最后一条
                # type=result 的 duration，整文件 read_text+splitlines 会在
                # 告警旁路上造成不必要的全量内存峰值（code-review
                # cd65b5bb8a0c）。
                with open(last, encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        try:
                            d = json.loads(line)
                        except (json.JSONDecodeError, ValueError, RecursionError):
                            continue
                        if isinstance(d, dict) and d.get("type") == "result":
                            dur = d.get("duration_ms")
                            if dur:
                                duration_s = float(dur) / 1000.0
                if duration_s:
                    hours = duration_s / 3600.0
                    parts.append(f"最近 planner run {hours:.1f} 小时")
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
    ):
        # OverflowError 同族补齐（code-review item bf76f785253f）：jsonl 转录
        # duration_ms 为巨大 int 时 float() 溢出按取数失败降级（fail-open 不
        # 穿帮），与上方 STATE 段第 1455 行口径对齐。
        pass
    return "；".join(parts)


def _write_degrade_context(
    pipeline, spec_name: str, reason: str, run_id: str, duration_seconds: float
) -> None:
    """降级前落盘 degrade 上下文（add-planready-artifact-gate D3）。

    新验证流程降级 legacy verifier 的判定点调用：把降级原因与被降级轮次
    代价（时长/成本）持久化到 ``.fenix/verify-progress/<spec>/degrade_context.json``，
    供 verify_report 合成路径注入降级标注（G3）。写失败不阻断降级主流程
    （WARNING 留痕，观测增强）。

    Args:
        spec_name: spec 名。
        reason: 降级原因归因文案（planner 阶段失败归因，如
            「Planner 未生成有效场景，status=不可读(missing: ...)」）。
        run_id: 被降级的 planner run id。
        duration_seconds: 被降级轮次的时长（秒）。
    """
    ctx_path = verify_progress_dir(pipeline, spec_name) / "degrade_context.json"
    cost_usd = pipeline._last_planner_cost_usd(spec_name)
    try:
        payload = {
            "reason": str(reason or ""),
            "run_id": str(run_id or ""),
            "duration_seconds": (float(duration_seconds or 0) if duration_seconds else 0.0),
            "cost_usd": (float(cost_usd) if cost_usd is not None else None),
            "degraded_at": datetime.now(timezone.utc).isoformat(),
        }
        ctx_path.parent.mkdir(parents=True, exist_ok=True)
        # 原子写（mkstemp + os.replace，共用 core.fs_utils.atomic_write_text，
        # 132bd399dd4d 收口同源）：daemon 中途被杀不留半截 JSON——该文件会被
        # verify_report 合成路径（G3 降级标注）回读
        # （code-review 2bb2844a51f2，对齐 _all_green_fast_path）。
        atomic_write_text(
            ctx_path,
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
    except (OSError, TypeError, ValueError) as e:
        # 观测量写入绝不分叉降级主流程：MagicMock 泄漏/路径不可写/类型
        # 非法统一 WARNING 留痕（design D3「写失败不阻断」）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"degrade_context 落盘失败（不阻断降级）'{spec_name}': {e}",
        )


def _clear_degrade_context(pipeline, spec_name: str) -> None:
    """新验证流程成功路径删除陈旧 degrade 上下文（add-planready-artifact-gate D3）。

    plan-ready 校验通过后调用——覆盖旧降级事实，防陈旧标注污染后续正常报告
    （D3：成功时删除；失败/重验路径之外不清，历史留痕）。删除失败仅 WARNING
    （陈旧标注风险窗口极小，不阻断验证主流程）。
    """
    ctx_path = verify_progress_dir(pipeline, spec_name) / "degrade_context.json"
    try:
        if ctx_path.exists():
            ctx_path.unlink()
    except OSError as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"陈旧 degrade_context 清理失败 '{spec_name}': {e}",
        )
