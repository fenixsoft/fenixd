"""
state_machine.py — SPEC lifecycle state machine and STATE.md I/O.

Manages the finite state machine for SPECs:
  drafted → [reviewing →] ready → implementing → implemented → testing → verified → done → pushed
                                                       ↘ bug-found → implementing

Handles atomic reads/writes of STATE.md with file locking.
"""

# [fenix-ignore:1b882fe3afde] 4906 行单文件按域拆包（parser/counters/recovery）属专批结构重构级工程：主体是约 3300 行的 StateMachine 单类（含约 1000 行恢复链方法），按 giant-class-decomposition 纪律须做门面 re-export、子模块 ≤1500 行、patch("core.state_machine._normalize_depends_on") 等字符串路径 patch 语义保持与全量回归阶段基线护航——fix 批车道禁跑任何验证，在本批承担该规模搬移的风险收益不成立，留待结构类专项。

import ast
import hashlib
import json
import os
import re
import subprocess

from core.fs_utils import atomic_write_text, flock_exclusive, flock_release
import threading
import time

from core.admin_store import fsync_parent_dir
from core.git_base_branch import resolve_base_branch
from core.timelib import parse_ts
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ── State definitions ──────────────────────────────────────────────


class SpecStatus:
    DRAFTED = "drafted"
    READY = "ready"
    IMPLEMENTING = "implementing"
    IMPLEMENTED = "implemented"
    TESTING = "testing"
    VERIFIED = "verified"
    INTEGRATING = "integrating"
    BUG_FOUND = "bug-found"
    BLOCKED = "blocked"
    DONE = "done"
    PUSHED = "pushed"
    REVIEWING = "reviewing"

    ALL = [
        DRAFTED,
        READY,
        IMPLEMENTING,
        IMPLEMENTED,
        TESTING,
        VERIFIED,
        INTEGRATING,
        BUG_FOUND,
        BLOCKED,
        DONE,
        PUSHED,
        REVIEWING,
    ]


# 人工冻结标记（fix-restart-dual-dispatch S4）：结构化字段替代 error 文本契约。
# 此前 admin 巡检豁免靠 error 文本匹配（frozen: 前缀/「用户指令」子串），文案
# 漂移即失效（「人工冻结（…）」实测绕过豁免 → admin 每 15 分钟空探一次烧 token）。
# 冻结 = update_spec 写 {"frozen": True, "status": BLOCKED, "error": 前缀+原因}；
# 冻结期间所有自动链路对 status 的改写在 update_spec 内被剥离（82 个调用点
# 一次性收口），诊断字段（error/_retry_count 等）照写不丢上下文。
FROZEN_FIELD = "frozen"
FREEZE_ERROR_PREFIX = "用户指令冻结："

# 评审自动冻结专用前缀（evo-fix-spec-review-infra-attribution-bridge 4.1）：
# 评审自动冻结不得自称「用户指令冻结」，按根因取用可区分的评审专用前缀——
# - REVIEW_ATTEMPTS_FREEZE_ERROR_PREFIX：评审器连续失败至尝试上限（结果硬门/
#   写入边界/评审器内容失败等 content 类失败烧尽尝试预算）；
# - REVIEW_REJECTED_FREEZE_ERROR_PREFIX：方案连续被评审否决达 MAX_REJECT_REDO。
# 三条红线：① 调用点保留「原状态 reviewing」子串（parse_orig_status 解冻还原
# 依赖）与 spec-review-incomplete / spec-review-rejected 标记子串；② 前缀不得
# 命中 admin_monitor._INTENTIONAL_PAUSE_MARKERS 三短语、不得以 "frozen:" 开头
# （不挪用有意等待豁免的文本判据——该豁免语义属人工冻结）；③ 冻结仍经
# freeze_for_human「冻结+告警」成对入口。MUST NOT 据此修改 FREEZE_ERROR_PREFIX
# 常量值——freeze_spec 人工冻结路径（本文件）与 parse_orig_status 文档契约
# 依赖「用户指令冻结」前缀的有意豁免语义，动了即人工冻结豁免失效。
REVIEW_ATTEMPTS_FREEZE_ERROR_PREFIX = "评审失败冻结："
REVIEW_REJECTED_FREEZE_ERROR_PREFIX = "评审否决冻结："

# mark_frozen_hold 向既有冻结 error 追加终止原因的长度封顶（code-review
# fbcd762aa87e，同文件 REFUNDED_RUN_IDS_MAX_ANCHORS / ENV_EXEMPTION_MAX_ENTRIES
# 的「追加时封顶」先例口径）：长生命周期 spec 在「解冻→再冻结→再被终止」
# 循环下 error 逐次变长。超限即保留头部冻结锚点 + 尾部最近一次原因、截断中段。
FROZEN_HOLD_ERROR_MAX_LEN = 600
FROZEN_HOLD_ERROR_HEAD_KEEP = 300


# update_spec 留痕键单源（code-review 2cd5458a25d4）：_apply_updates_entry 写入
# applied 的「非生效」留痕键——
# - _stripped：人工冻结剥离的 status 写留痕；
# - _rejected_verify_parallel_override：非法形状 _verify_parallel_override
#   拒写留痕；
# - _rejected_status：值域外非法 status 拒写留痕（code-review d6738d1c310b）；
# - _rejected_start_after / _rejected_frozen_until：非法形状可空时间字段
#   拒写留痕（code-review b9e8a155a99d）；
# - _dropped_keys：serialize 固定字段表外普通键被静默丢弃的显性化留痕。
# update_spec 的零写入判定据 _APPLIED_TRACEBACK_KEYS 把「applied 仅含留痕键」
# 判为零字段生效（changed=False 跳过全量落盘）。新增拒写/留痕键时在本处
# 登记键名常量并纳入集合——写入点与排除点共用同一常量，漏登会把纯留痕写误判
# 为有效写（触发 STATE.md 全量落盘、EventBus 空 diff 噪声与假「Updated SPEC」
# 审计）。
_APPLIED_TRACEBACK_KEY_STRIPPED = "_stripped"
_APPLIED_TRACEBACK_KEY_REJECTED_VERIFY_PARALLEL_OVERRIDE = (
    "_rejected_verify_parallel_override"
)
_APPLIED_TRACEBACK_KEY_REJECTED_STATUS = "_rejected_status"
_APPLIED_TRACEBACK_KEY_DROPPED_KEYS = "_dropped_keys"
_APPLIED_TRACEBACK_KEY_REJECTED_START_AFTER = "_rejected_start_after"
_APPLIED_TRACEBACK_KEY_REJECTED_FROZEN_UNTIL = "_rejected_frozen_until"
_APPLIED_TRACEBACK_KEYS = frozenset({
    _APPLIED_TRACEBACK_KEY_STRIPPED,
    _APPLIED_TRACEBACK_KEY_REJECTED_VERIFY_PARALLEL_OVERRIDE,
    _APPLIED_TRACEBACK_KEY_REJECTED_STATUS,
    _APPLIED_TRACEBACK_KEY_DROPPED_KEYS,
    _APPLIED_TRACEBACK_KEY_REJECTED_START_AFTER,
    _APPLIED_TRACEBACK_KEY_REJECTED_FROZEN_UNTIL,
})


# ── SPEC 定时调度（add-spec-scheduling-controls D1）────────────────────
# 单一事实源 = STATE.md entry 字段：start_after（定时拾取）与 frozen_until
# （冻结定时解冻）均为可空 ISO8601 UTC，缺省 null（=无限制/永久冻结）。
# 序列化/解析在此声明（见 StateParser），保证 update_spec 透传的两字段真正
# 落盘——design 的「任意键透传」在 serialize 白名单下并不成立，字段须显式登记。
START_AFTER_FIELD = "start_after"
FROZEN_UNTIL_FIELD = "frozen_until"

# 可空时间字段 → 各自的 _apply_updates_entry 拒写留痕键（code-review
# b9e8a155a99d）：写侧形状守卫（_apply_updates_entry 收集点）与锁外留痕
# 输出（_log_update_applied 消费点）共用同一映射，防第二份键名漂移。
_REJECTED_TIME_FIELD_TRACEBACK_KEYS = {
    START_AFTER_FIELD: _APPLIED_TRACEBACK_KEY_REJECTED_START_AFTER,
    FROZEN_UNTIL_FIELD: _APPLIED_TRACEBACK_KEY_REJECTED_FROZEN_UNTIL,
}


# ── Arbiter 派发回调（add-arbiter-lane 1.1，回调解耦）────────────────────
# freeze_for_human 咽喉挂全局决策者（Arbiter）派发：机器「冻结+告警」成对单一
# 入口处把触发交给注入的可调用（生产接线点 pm_engine.arbiter.install_freeze_hook
# → ArbiterLane.submit）。回调可缺省（None = 关闭态/测试场景），None 与回调
# 内部 disabled 短路都保持升级边行为与本 SPEC 合入前逐字节一致（s8）。
# 排除表在咽喉层天然落地：freeze_spec（人工冻结）、mark_frozen_hold（冻结终止
# 簿记）、frozen_until 定时冻结三路径不经过本咽喉、不触碰回调——人工/簿记/
# 定时自愈在场场景 Arbiter 插手是噪音且与在飞 run 竞态（design §9）。
_ARBITER_FREEZE_HOOK = None


def set_arbiter_freeze_hook(hook) -> None:
    """注册 Arbiter 冻结派发回调（幂等覆盖；None 注销）。

    hook 契约：``hook(**kwargs)``，kwargs 含 spec_name/signal_type/severity/
    description/evidence/recommended_action（与 freeze_for_human 形参同构）；
    回调内部自行消化 enabled=false（禁触发）与排队登记失败（显式报错留痕），
    不得向冻结写盘路径抛异常（触发面故障不回滚冻结本身，与告警回调容错同口径）。
    """
    global _ARBITER_FREEZE_HOOK
    _ARBITER_FREEZE_HOOK = hook


def get_arbiter_freeze_hook():
    """读当前注册的 Arbiter 冻结回调（消费预演自检/测试断言用）。"""
    return _ARBITER_FREEZE_HOOK

# 手工激活哨兵（add-spec-manual-activation D1）：start_after 取值域的第三态。
# 值为 "manual" 时表示「永不到期，须人工激活后方可被调度器拾取」——与定时值
# （ISO8601 UTC）互斥，与 null（无限制）语义相反。哨兵是合法值而非脏值，
# 必须由 start_after_pending 显式分派（见该函数注释），勿下沉到 parse_utc
# （parse_utc 只认时间戳，哨兵不是时间）。
START_AFTER_MANUAL = "manual"


def parse_utc(value) -> Optional[datetime]:
    """ISO8601 UTC 解析（容错）。非法/空/None 返回 None，绝不抛异常。

    SPEC-B 批③：解析内核收拢 timelib.parse_ts（唯一入口）。支持带偏移
    （2026-09-07T01:00:00+00:00）与 'Z' 后缀；字符串与 datetime 对象入参的
    naive 值均按 timelib 唯一 naive 策略解读（本地时区——原「naive 按 UTC」
    第二策略退役；框架写侧恒产出 aware +00:00，存量 aware 数据逐项不变）。
    返回值折算 aware UTC。调度门控与 dashboard 写侧校验共用本函数（design D6
    「时间换算工具后端单点实现」），解析漂移收敛单点。
    """
    if isinstance(value, datetime):
        try:
            if not value.tzinfo:
                # naive → 本地 aware（astimezone 的 naive 语义：视作系统本地时区），
                # 对齐 timelib 唯一 naive 策略——原 replace(tzinfo=utc) 是未登记的
                # 第二种 naive 解读，违反 timelib「任何模块 MUST NOT 自行实现第二
                # 种 naive 解读」约定（code-review item 20911e4fdb9d）。
                value = value.astimezone()
            return value.astimezone(timezone.utc)
        except (OverflowError, OSError, ValueError):
            # 极端日期折算越界兜底（code-review item 1b1adbc62c7a）：naive 贴近
            # datetime.min 的本地折算、aware 带偏移贴近 datetime.min/max 的折 UTC
            # 均可能 OverflowError（OSError/ValueError 一并兜住极端时区库路径），
            # 与解析失败同口径返回 None，兑现 docstring「绝不抛异常」契约。
            return None
    dt = parse_ts(value)
    return dt.astimezone(timezone.utc) if dt is not None else None


def start_after_pending(entry: dict, now: Optional[datetime] = None) -> bool:
    """start_after 定时拾取门控：晚于当前时刻返回 True（未到期，应跳过派发）。

    语义（spec scheduled-spec-pickup）：
    - 字段缺失/null/非法格式一律视为不阻塞（解析失败 fail-open，脏值不卡死
      调度——与 ``_dispatch_backoffed`` 容错同型）。
    - 哨兵值 ``"manual"``（手工激活）显式判定为永远阻塞（语义与 fail-open 相反），
      必须在 parse_utc 之前分派——哨兵是合法值而非脏值，若下沉到 parse_utc 则
      被 fail-open 吞掉导致未激活 SPEC 被误派发（本次最核心的风险点）。
    - 早于/等于 now 的值等价 null（不阻塞拾取）。
    """
    value = (entry or {}).get(START_AFTER_FIELD)
    if value is None:
        return False

    # D1 哨兵判定：合法值且语义与 fail-open 相反（永远 pending），必须在此分派。
    # 大小写不敏感 + strip 容错人工手改 STATE.md。
    if isinstance(value, str) and value.strip().lower() == START_AFTER_MANUAL:
        return True  # 永不到期，等价「永远 pending」

    when = parse_utc(value)
    if when is None:
        return False
    if now is None:
        now = datetime.now(timezone.utc)
    return when > now


def start_after_blocks_promotion(entry: dict, config=None) -> bool:
    """组合谓词：start_after 未到期且 scope 为 full 时阻塞晋升/评审入口。

    仅用于**晋升/评审**入口（_on_spec_drafted、_on_spec_reviewing、
    _recover_one drafted/reviewing 分支）；**实现派发口** MUST 继续直接调
    ``start_after_pending``（无条件语义）。

    ``config=None`` 等价 ``dispatch``（不阻塞），与存量调用点零改动的兜底一致。
    异常不在此处吞——fail-open 由四处调用点既有的 try/except + warning 原样承担
    （design D3）。
    """
    from core.config import ConfigLoader
    return start_after_pending(entry) and ConfigLoader.get_start_after_scope(config) == "full"


def parse_orig_status(error) -> str:
    """从冻结 error 中解析「原状态 X」（冻结文本契约的共享读函数）。

    匹配格式：``<冻结前缀>原状态 <status> · <reason>``。该子串并非由
    freeze_spec 写入——freeze_spec 只写 FREEZE_ERROR_PREFIX + reason，
    从不内嵌「原状态 X」；该子串实际由 freeze_for_human 各调用点内嵌进
    error/reason 后落盘（真实写点：recover_interrupted 重启重验超限冻结
    、repair_lane 实现尝试耗尽冻结、spec_review 评审失败/否决冻结、
    fast_track 重试耗尽冻结；人工冻结则由 dashboard admin_actions 把
    原状态并入 reason 透传）。调整 freeze_spec 不影响本解析；改动内嵌
    格式须同步上述各写点。
    缺失/非法时回退 ``ready``（迁移期存量 spec 无原状态记录的安全兜底）。
    """
    m = re.search(r"原状态\s+(\S+)", str(error or ""))
    if m:
        status = m.group(1).strip().rstrip("·，,。")
        # 合法性校验：\S+ 贪婪捕获会把无空格分隔的原因一并吞入
        # （「原状态 testing·原因」→「testing·原因」，rstrip 剥不掉中间字符），
        # 非法值落盘后 _admit_entry 会在下个写者 read_all 时丢条目
        # （branch/run 锚点与预算计数一并物理删除）。非法与缺失同口径回退 ready。
        if status in SpecStatus.ALL:
            return status
    return SpecStatus.READY


# Valid state transitions: from → [to, ...]
VALID_TRANSITIONS: Dict[str, List[str]] = {
    SpecStatus.DRAFTED: [SpecStatus.READY, SpecStatus.REVIEWING],
    SpecStatus.READY: [SpecStatus.IMPLEMENTING],
    SpecStatus.IMPLEMENTING: [
        SpecStatus.IMPLEMENTED,
        SpecStatus.READY,
        SpecStatus.BLOCKED,
    ],  # ready=retry, blocked=熔断
    SpecStatus.IMPLEMENTED: [SpecStatus.TESTING],
    SpecStatus.TESTING: [SpecStatus.VERIFIED, SpecStatus.BUG_FOUND],
    SpecStatus.BUG_FOUND: [
        SpecStatus.IMPLEMENTING,
        SpecStatus.IMPLEMENTED,
    ],  # implemented=fix 完成后重新验证
    SpecStatus.REVIEWING: [SpecStatus.READY, SpecStatus.BLOCKED],
    SpecStatus.BLOCKED: [SpecStatus.READY, SpecStatus.REVIEWING],  # 人工确认后恢复 / 重新评审
    # integrating（add-integration-verify D1）：集成验证轮的两种出口——
    # passed 放行既有 done 判定；failed 落 bug-found 衔接既有修复车道
    # （修复闭环重验后经 VERIFIED→INTEGRATING 自动发起新一轮）。
    # stopped 不迁移状态（终止非失败判词，SPEC 停留 integrating 经重发恢复）。
    SpecStatus.VERIFIED: [SpecStatus.DONE],
    SpecStatus.INTEGRATING: [SpecStatus.DONE, SpecStatus.BUG_FOUND],
    SpecStatus.DONE: [SpecStatus.PUSHED],
    SpecStatus.PUSHED: [],  # terminal state
}

# 门禁自动路径额外允许的「逃生门」转换（verifier-judgment-integrity D7 + add-blocked-reverify-lane）：
# - VERIFIED→TESTING：由 _on_spec_verified 门禁拦截触发的自动回退调用，保留断点。
# - BLOCKED→TESTING：env 阻塞冻结的 spec 在实现分支已合并时，由 admin 处置收尾
#   框架自动调用（transition_gate + 守卫），跳过全量重实现直达重验。
# - VERIFIED→INTEGRATING（add-integration-verify D1）：立项声明 integration_verify
#   的 SPEC 机械验证通过后，验证管线自动发起集成验证轮的迁移（仅声明 SPEC
#   走此路径；未声明 SPEC 行为零变化——人工路径仍不得绕过 VALID_TRANSITIONS）。
# 人工路径（直接调 transition）仍受 VALID_TRANSITIONS 约束被拒，不得绕过。
GATE_TRANSITIONS: Dict[str, List[str]] = {
    SpecStatus.VERIFIED: [SpecStatus.TESTING, SpecStatus.INTEGRATING],
    SpecStatus.BLOCKED: [SpecStatus.TESTING],
}

# States that are considered "interrupted" on daemon restart (revert to ready)
INTERRUPTED_STATES = {SpecStatus.IMPLEMENTING, SpecStatus.TESTING, SpecStatus.REVIEWING}

# ── 实现尝试预算计数（fix-budget-counting-semantics D2）──────────────
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
# - _impl_run_budget_used：当前 spec 已累计启动的实现 run 次数
# - _budget_exempt_runs：死亡 run 豁免侧车计数（豁免不占预算，仅审计/告警）
# - _exempt_alerted：豁免阈值告警幂等标记（一次性，防重复告警）
IMPL_RUN_BUDGET_USED_FIELD = "_impl_run_budget_used"
BUDGET_EXEMPT_RUNS_FIELD = "_budget_exempt_runs"
BUDGET_EXEMPT_ALERTED_FIELD = "_exempt_alerted"
# - _budget_manual_reset_baseline：人工预算重置基线（continue_auto_fix 清零
#   used 时同批写入的清零前 used 值）。对账组件 _reconcile_impl_budget 见该
#   字段即把目标口径改为 max(0, 正常收工 run 数 − 基线)：历史 run 数不再冲掉
#   人工清零（否则对账把 used 改写回历史 run 数，人工重置在一个周期内被静默
#   回滚、预算闸门随即再冻结）；基线之后新产生的 run 消耗照常累计，闸门再次
#   耗尽仍生效。缺失（无人工重置）时对账口径与历史完全一致。
BUDGET_MANUAL_RESET_BASELINE_FIELD = "_budget_manual_reset_baseline"
# ── per-spec 预算覆盖属性（add-spec-status-modal-budget D3）────────────
# 人工管理属性：null/缺失 = 跟随全局 agents.impl_run_budget；正整数 = per-spec
# 有效预算（上限由 agents.impl_run_budget_max 决定，open-impl-budget-ceiling）。
# 与 priority/start_after 同类，须随条目序列化（serialize 显式键表）。
IMPL_RUN_BUDGET_OVERRIDE_FIELD = "impl_run_budget_override"
# ── per-spec 轮数上限覆写（evo-add-impl-run-budget-sizing 1.2）──────────
# 人工管理属性：null/缺失 = 跟随 agents.max_turns（规模推算照常）；正整数 =
# per-spec 生效轮数上限（override > 推算 > base，design D3）。沿
# impl_run_budget_override 命名与语义先例，与 priority/start_after 同类，
# 须随条目序列化（serialize 显式键表），否则 STATE.md 全量回写时静默丢失。
IMPL_TURN_CAP_OVERRIDE_FIELD = "impl_turn_cap_override"
# ── per-spec 墙钟续期预算覆写（evo-add-impl-wallclock-budget-sizing 1.1）──
# 人工管理属性：null/缺失 = 跟随 agents.impl_wallclock_sizing（规模推算照常）；
# 正整数 = per-spec 生效续期预算 max_extensions（override > 推算 > base，只抬
# 不压，消费点 liveness._supervision_deadline_action）。沿
# impl_turn_cap_override 命名与语义先例，与 priority/start_after 同类，
# 须随条目序列化（serialize 显式键表），否则 STATE.md 全量回写时静默丢失。
IMPL_WALLCLOCK_EXTENSION_OVERRIDE_FIELD = "impl_wallclock_extension_override"

# ── 重启重验预算计数（fix-daemon-lifecycle-races D3）──────────────────
# - _verify_redo_count：daemon 重启恢复路径（testing→implemented 重派 verify）
#   的累计次数，跨重启持久化；与 _verify_fail_rounds（失败→fix 轮数）语义正交，
#   互不读写对方字段。达 agents.verify_redo_budget 阈值即冻结等待人工裁决，
#   堵死「毒 spec 借反复重启无限重验」敞口。
VERIFY_REDO_COUNT_FIELD = "_verify_redo_count"
# 重启重验预算缺省阈值（agents.verify_redo_budget 未配置时沿用本值）
DEFAULT_VERIFY_REDO_BUDGET = 3

# ── 验证/重派周期计数内部字段（code-review item d52ab6f4d442）────────
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
# - _inconclusive_attempts：inconclusive（含 judge 自述环境暂停）连续轮次计数
# - _redispatch_same_cause_streak：同因重派熔断计数（fix-redispatch-loop-governance）
# - _uniform_fail_attempts：全场景同因失败哨计数（观察窗）
INCONCLUSIVE_ATTEMPTS_FIELD = "_inconclusive_attempts"
REDISPATCH_SAME_CAUSE_STREAK_FIELD = "_redispatch_same_cause_streak"
UNIFORM_FAIL_ATTEMPTS_FIELD = "_uniform_fail_attempts"

# ── 冻结终止保持标记（add-freeze-stop-inflight-agents D3）──────────────
# _frozen_hold：spec 被冻结终止（run 因 frozen 被强杀、现场已 WIP 保全）后
# 的独立保持标记，与 _cancelled_hold 并列且互不读写：
# - _cancelled_hold：人工取消 run → 有意等待态，唯一出路是显式复位；恢复链路跳过。
# - _frozen_hold：冻结终止 → 现场已保全，出路是 unfreeze（清 frozen + 清
#   _frozen_hold + 置 _recovery_resume 续做）；恢复链路不因它跳过（冻结期间
#   由 frozen 字段挡住一切派发，_frozen_hold 只是续做依据）。
# 冻结终止路径 MUST 先清 _cancelled_hold（避免解冻后恢复链路按取消保持跳过）。
FROZEN_HOLD_FIELD = "_frozen_hold"

# ── 纯归因停泊态与 Recovery 防重放记账（evo-pure-attribution-parking-
# recovery-guard 1.1/2.1/2.2）────────────────────────────────────────────
# 停泊：受理门拒收转「无修复纯归因模式」后的不可调度保持态——复用
# FROZEN_HOLD_FIELD 置位（零新增 schema）并留痕停泊原因，MUST NOT 置
# frozen（一切派发由 frozen 挡、blocked_stuck 豁免、unfreeze 流程与
# dashboard 用户冻结标签等冻结连带语义为用户冻结专用；停泊是框架有意
# 等待态，二者不同面）。_frozen_hold 单独置位按上方既有字段注释不挡任何
# 链路；停泊的不可调度性由 admin_monitor.spec_is_undriven 单点的停泊检查
# 达成（orphaned 探测与 event_bus._recover_testing 同源消费）。
#
# 防重放记账（跨轮持久 STATE 字段，bump_counters 同款基建，跨 daemon
# 重启持久；进程内变量不满足）：Recovery re-triggering verify 前比对
# 「场景集+产物指纹」，命中且该失败结论已复核重验至少一次 → 跳过执行、
# 沿用既有归因、不递增 judge rerun 计数。
REPLAY_GUARD_FP_FIELD = "_replay_guard_fp"
REPLAY_GUARD_REVERIFIED_FIELD = "_replay_guard_reverified"


def spec_is_parked(entry) -> bool:
    """纯归因停泊判定（单点）：``_frozen_hold`` 置位且 ``frozen`` 不在场。

    ``_frozen_hold`` 同时被两条路径写入、语义不同面（FROZEN_HOLD_FIELD 段
    注释）：
    - 冻结终止（mark_frozen_hold）：恒伴随 ``frozen=True``——现场保全等待
      unfreeze 续做；
    - 纯归因停泊（受理门拒收转纯归因，pipeline 写点）：``frozen`` 不置位
      ——框架有意等待态，等退出锚点（人工处置/新修复 run 落地/场景集变更）。

    消费点：admin_monitor.spec_is_undriven（orphaned 探测与 Recovery 恢复
    出口的共享无驱动判定）、unfreeze_spec 续做解析豁免、update_spec 停泊
    退出锚点。MUST NOT 在调用点各写一份 ``_frozen_hold``+``frozen`` 组合
    判定（防两处漂移）。
    """
    if not isinstance(entry, dict):
        return False
    return bool(entry.get(FROZEN_HOLD_FIELD)) and not entry.get(FROZEN_FIELD)


def _park_exit_signal(updates) -> bool:
    """update_spec 载荷是否携带停泊退出锚点信号（单点判定）。

    三退出锚点中可经 update_spec 咽喉观测的两处（evo-pure-attribution-
    parking-recovery-guard 2.2；第三处人工处置 unfreeze_spec 自带清位写点、
    不经本判定）：
    - 新修复/验证 run 落地：dispatch 结果记录写点以 truthy run id 落
      implementer_run / tester_run（置 None 的清锚写点不算落地）；
    - 场景集修订写回：修订执行器（revise_scenario_reverify）写回场景集后
      置 SCENARIO_REVISION_PENDING_FIELD 重验再入——场景集变更咽喉在
      STATE 侧的可观测信号。
    """
    if not isinstance(updates, dict):
        return False
    if updates.get("implementer_run") or updates.get("tester_run"):
        return True
    return bool(updates.get(SCENARIO_REVISION_PENDING_FIELD))

# ── env 阻塞轮次生命周期计数（add-blocked-reverify-lane D3）──────────
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
# _env_block_rounds：spec 生命周期内累计的 env 阻塞轮数（跨 admin 处置复位/
# daemon 恢复/fix 链等中间转换不清零）。唯一清零点=验证通过（verified 落定，
# 与 _verify_fail_rounds 的 PASS 唯一归零点同语义）与人工 unfreeze_spec。
# 冻结阈值（rounds >= 2）判定在 pm_engine.verification 升级通道。
ENV_BLOCK_ROUNDS_FIELD = "_env_block_rounds"

# 冻结阈值单点定义（与上面字段名同源防漂移）：连续达到该轮数仍 env 阻塞
# → 结构化冻结转人工（判定在 pm_engine.verification 升级通道）。
ENV_BLOCK_FREEZE_THRESHOLD = 2

# ── env 豁免 STATE 结构化字段（evo-fix-env-exemption-gate-conflict-… 1.1/1.4）──
# 豁免以「场景 id + 归一化失败签名」为键持久化到 spec 级 STATE 字段（结构常量
# 单源定义，admin_actions / verdict_check / escalation 共用，防多点漂移）：
#
# - _env_exemptions：豁免清单，值存 JSON 字符串（STATE.md 行内可往返解析，
#   IMPL_DIAGNOSIS_FIELD 同范式），元素形态
#   {"scenario_id", "failure_signature", "scenario_hash", "granted_at",
#    "disposition_id"}（scenario_hash/disposition_id 可空）。
#   升级握手（escalation）与白化门禁（verdict_check）消费同一数据源——
#   「握手认可、门禁拒绝」双门矛盾（potplayer 2026-10-05 事故：豁免只落
#   AdminStore disposition，门禁读不到、43ms 后同因拒绝）由同源消除。
#   切换后 STATE 为唯一生效源：存量 AdminStore disposition 不做数据回填
#   （fail-closed——无 STATE 豁免即无豁免，受影响 spec 重走一次裁决即重建），
#   disposition 自此仅作审计镜像。
# - _scenario_revision_count：场景修订出口（revise_scenario_reverify）已执行
#   次数（生命周期累计，达上限后修订请求转人工冻结）。
# - _scenario_revision_reverify_pending：修订 re-entry 旗标。修订执行器置位；
#   升级停车入口见旗标先于升级消费一次（修订 re-entry 先于升级），verified
#   落定清除。
ENV_EXEMPTIONS_FIELD = "_env_exemptions"
SCENARIO_REVISION_COUNT_FIELD = "_scenario_revision_count"
SCENARIO_REVISION_PENDING_FIELD = "_scenario_revision_reverify_pending"

# 场景修订次数上限（evo-fix-env-exemption-gate-conflict-… 2.1，默认 4；2026-12-15
# 由 2 调为 4——两次修订在「环境修复 + 场景适配」双因场景下一轮即耗尽，实证
# add-pinned-tabs-bar 冻结转人工；纯模块常量、无按工程配置项，对全部工程生效）：
# 修订是「重写验证输入」的人工出口，无上限则场景不可行的问题被反复修订
# 掩盖（预算焚烧的温和形态）。达上限后修订请求拒绝并冻结转人工。
# 生命周期累计（跨验证复位保持，_RETRY_COUNTER_RESETS 不清此字段）。
SCENARIO_REVISION_MAX_COUNT = 4

# 豁免时效锚点：granted_at 起超过该小时数即失效（TTL 过期后恢复既有升级/
# 冻结计数语义，冻结兜底保留）。
ENV_EXEMPTION_TTL_HOURS = 72

# 豁免清单条目上限：豁免随 grant 追加、随每次状态写盘整体重写，不设上限则
# 长生命周期 spec 反复裁决时无界增长（REFUNDED_RUN_IDS_MAX_ANCHORS 同款
# 封顶先例）；追加时截断保留最近 N 条。
ENV_EXEMPTION_MAX_ENTRIES = 64


def normalize_env_exemption_signature(text: str) -> str:
    """归一化失败签名：数字→N、去引号、折叠空白（豁免签名匹配口径）。

    与 ``infra_classify._normalize_fail_signature`` 同口径；不能直接 import——
    infra_classify 反向 import 本模块常量（FROZEN_FIELD），会成环。两处口径
    若演进 MUST 同步（此处注释即同步锚点）。
    """
    t = re.sub(r"\d+", "N", str(text or ""))
    t = re.sub(r"['\"`]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def scenario_fail_signature_body(sc: dict) -> str:
    """单场景失败签名体（不含场景 id 前缀；豁免键的签名粒度）。

    口径与 ``escalation._inconclusive_fail_signature`` 的单场景片段一致：
      - blocked-env 场景（从未执行、无失败断言）：签名退化为 ``blocked-env``；
      - 其余非 pass 场景：首失败断言 ``type + 归一化 actual``（failed_assertions
        → assertion_results → assertion 兼容序），仍无则回退
        ``classification|first_failed_step``；
      - pass/passed 场景返回空串（无豁免对象）。
    片段截断 120 字符（与既有签名摘要同口径，防 KB 级错误文本入库）。
    """
    if not isinstance(sc, dict):
        return ""
    status = sc.get("status")
    if status in ("pass", "passed"):
        return ""
    if status == "blocked-env":
        return "blocked-env"
    ev = sc.get("evidence") if isinstance(sc.get("evidence"), dict) else {}
    fa = None
    for key in ("failed_assertions", "assertion_results", "assertion"):
        val = ev.get(key)
        if isinstance(val, list) and val:
            fa = val
            break
    first = fa[0] if fa and isinstance(fa[0], dict) else None
    if first is not None:
        head = str(first.get("type") or "?")
        actual = str(first.get("actual") or "")
    else:
        head = "nosig"
        actual = f"{sc.get('classification') or ''}|{ev.get('first_failed_step') or ''}"
    return f"{head}+{normalize_env_exemption_signature(actual)[:120]}"


def scenario_fail_signature(sc: dict) -> str:
    """单场景完整签名片段 ``<场景id>:<签名体>``（跨轮比较口径，与升级通道一致）。"""
    if not isinstance(sc, dict):
        return ""
    # 场景 id 口径单源在 verdict_check._scenario_id_of（code-review item
    # 301e8f7ce8cf）：仅 scenario_id 为 None 才回退 id，再为 None/空串才落
    # 占位符——数字 id 0/False 属合法 falsy 值，or 链会把它吞成占位符，而
    # 消费侧（verdict_check whitewash_violations）走 _scenario_id_of 得
    # "0"，豁免键的 id 粒度必须一致否则匹配恒落空。不直接 import：
    # verdict_check 反向（函数级）import 本模块，本模块是被依赖的低层单源，
    # 反向引入即双向耦合（同上方 normalize_env_exemption_signature 的内联
    # 先例）；两处口径演进 MUST 同步（此处注释即同步锚点）。
    raw = sc.get("scenario_id")
    if raw is None:
        raw = sc.get("id")
    sid = (str(raw) if raw is not None else "") or "?"
    return f"{sid}:{scenario_fail_signature_body(sc)}"


def scenario_definition_hash(scenario_def) -> str:
    """场景定义结构 hash（sort_keys JSON 的 sha256 前 16 位）。

    豁免「场景定义变更即失效」的锚点：grant 时记当前定义 hash，校验时以冻结
    场景文件中的当前定义重算比对——hash 变化即失效（场景被修订）。非 dict
    入参返回空串（无定义可锚）。
    """
    if not isinstance(scenario_def, dict):
        return ""
    try:
        payload = json.dumps(scenario_def, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def load_frozen_scenario_hashes(project_root, spec_name: str) -> dict:
    """读冻结场景定义文件算 ``{场景 id: 定义 hash}``（本 SPEC 1.4 失效锚点）。

    豁免记录 grant 时的场景定义 hash；校验时以冻结文件中的当前定义重算比对
    ——hash 变化即「场景定义已修订」，豁免失效。读失败/文件缺失/格式损坏
    一律返回 {}（无变更证据不判失效——grant→reset 重验会删场景文件、重规划
    后才落回，此时豁免凭 id+签名+TTL 生效；env_exemption_active 同口径）。

    单源定义在本层（state_machine），``escalation._load_frozen_scenario_hashes``
    与 ``admin_actions._exec_grant_env_exemption`` 同引：grant 写入与双门校验
    读到的 hash 口径必须逐字节一致，任何一侧私藏副本都会造成「写入 A 校验 B」。
    """
    path = (
        Path(project_root) / ".fenix" / "verify-progress"
        / str(spec_name) / "test_scenarios.json"
    )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        # 深嵌套损坏 JSON 可抛 RecursionError（同 dd04a4b26bf0 口径），
        # 按「读失败=无变更证据」降级返回空表
        return {}
    if not isinstance(raw, list):
        return {}
    out: dict = {}
    for item in raw:
        # id 判空对齐 scenario_fail_signature 口径（code-review item
        # 10c490de9daa）：仅 None 才跳过——数字 id 0 属合法 falsy 值，
        # 真值判定会把 0 号场景整条跳过，其豁免永远拿不到「定义变更即
        # 失效」锚点。
        if isinstance(item, dict) and item.get("id") is not None:
            out[str(item["id"])] = scenario_definition_hash(item)
    return out


def parse_env_exemptions(entry) -> list:
    """STATE 条目读豁免清单（fail-closed：任何形状异常返回空清单=无豁免）。

    值为 JSON 字符串（serialize 往返后恒为字符串；进程内直写形态可能是已
    解析的 list，同样接受）。非 list / 元素非 dict / JSON 解析失败一律 []——
    读失败=无豁免，绝不 fail-open 到放行。
    """
    raw = None
    if isinstance(entry, dict):
        raw = entry.get(ENV_EXEMPTIONS_FIELD)
    elif isinstance(entry, (list, tuple)):
        raw = entry  # 直接传清单（进程内形态）
    elif isinstance(entry, str):
        raw = entry
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        try:
            items = json.loads(str(raw))
        except (ValueError, TypeError, RecursionError):
            # 深嵌套损坏值（STATE.md 手改）可抛 RecursionError，不在
            # ValueError 捕获面内——同 _normalize_depends_on（dd04a4b26bf0）
            # 口径降级为空清单，维持 fail-closed 契约
            return []
    if not isinstance(items, list):
        return []
    return [it for it in items if isinstance(it, dict)]


def serialize_env_exemptions(exemptions: list) -> str:
    """豁免清单序列化为 STATE 字段值（JSON 字符串，紧凑分隔符防换行入行）。"""
    return json.dumps(list(exemptions or []), ensure_ascii=False,
                      separators=(",", ":"))


def env_exemption_active(exemption: dict, scenario_id: str, failure_signature: str,
                         current_hash: str = "", now=None) -> bool:
    """单条豁免对（场景 id+签名+可选定义 hash）是否有效（双门共享的纯函数）。

    失效条件（任一命中即无效）：
      - 键不匹配：场景 id 或归一化失败签名不相等（签名空串不匹配，fail-closed）；
      - 场景定义变更：豁免记录的 scenario_hash 与 current_hash **双方均非空且
        不等**（场景被修订即失效）。current_hash 为空（冻结文件缺失/不可读，
        无变更证据）不判失效——否则 grant→reset→重验（reset 会删场景文件、
        重规划）会把合法豁免整体打死；
      - 时效过期：granted_at 起超过 ``ENV_EXEMPTION_TTL_HOURS``（granted_at
        缺失/不可解析按过期，fail-closed）。

    ``now`` 供测试注入时钟；缺省取当前 UTC 时刻。naive 值按 timelib 唯一
    naive 策略视作系统本地时区（``astimezone()``，同 parse_utc）。
    """
    if not isinstance(exemption, dict):
        return False
    # 场景 id 判空对齐 scenario_fail_signature 口径（code-review item
    # 10c490de9daa）：仅 None 才回退空串——数字 id 0/False 属合法 falsy
    # 值，or 链会把它吞成空串，与消费侧按 scenario_fail_signature 解析出
    # 的 "0" 恒不相等，豁免静默失效（fail-closed 方向的误杀）。
    raw_sid = exemption.get("scenario_id")
    if (str(raw_sid) if raw_sid is not None else "") != str(scenario_id or ""):
        return False
    sig = normalize_env_exemption_signature(failure_signature)
    if not sig or sig != normalize_env_exemption_signature(
        str(exemption.get("failure_signature") or "")
    ):
        return False
    recorded_hash = str(exemption.get("scenario_hash") or "")
    if recorded_hash and current_hash and recorded_hash != str(current_hash):
        return False
    granted_raw = str(exemption.get("granted_at") or "")
    if not granted_raw:
        return False
    # 解析收拢 parse_utc（内核 timelib.parse_ts，唯一入口）：非法/空返回
    # None → 按过期处理（fail-closed，与原 fromisoformat 异常路径同语义）。
    # 写侧（admin_actions.grant）恒产出 aware UTC 串，aware 值折算时刻恒等。
    granted = parse_utc(granted_raw)
    if granted is None:
        return False
    now_dt = now if now is not None else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        # naive → 本地 aware（astimezone 的 naive 语义：视作系统本地时区），
        # 对齐 parse_utc/timelib 唯一 naive 策略（code-review item
        # 25dde933dec1/8032eae4bd6e）——replace(tzinfo=utc) 是已退役的第二种
        # naive 解读，机器时区非 UTC 时 TTL 判定时刻会偏移数小时。
        now_dt = now_dt.astimezone()
    return (now_dt - granted).total_seconds() < ENV_EXEMPTION_TTL_HOURS * 3600.0


def find_env_exemption(entry, scenario_id: str, failure_signature: str,
                       current_hash: str = "", now=None):
    """在 STATE 条目的豁免清单中查找（场景 id+签名）命中的有效豁免。

    Returns: 命中的豁免 dict（同场景 id 多条时取最近 granted_at），无命中返回
    None（含清单缺省/读失败=fail-closed 无豁免）。
    """
    best = None
    best_key = None
    for ex in parse_env_exemptions(entry):
        if not env_exemption_active(ex, scenario_id, failure_signature,
                                    current_hash=current_hash, now=now):
            continue
        # 同场景 id 多条取「最近 granted_at」统一经 parse_utc 折算成 aware
        # 时刻再比较（code-review item c964b311daa7）：存量/人工手改值可能
        # 带 ±HH:MM 偏移或微秒位数差异，原始字符串字典序≠时刻序。能走到
        # 这里的条目已过 env_exemption_active 的 granted_at 解析门（不可
        # 解析即按失效跳过），key 恒为 datetime；解析仍失败（防御，实际
        # 不可达）按最早时刻参与比较，不回退字符串以免与 datetime 混型
        # 比较抛 TypeError。
        key = parse_utc(str(ex.get("granted_at") or ""))
        if key is None:
            key = datetime.min.replace(tzinfo=timezone.utc)
        if best is None or key > best_key:
            best, best_key = ex, key
    return best

# ── 基础设施失败预算豁免侧车（evo-infra-failure-budget-exempt R2/R3）──
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
#
# - _infra_failure_count：生命周期累计的 infra 失败次数（观测值，不归零，
#   与 _budget_exempt_runs 同范式）。用于对账豁免判定与 dashboard 可观测。
#
# - _verify_infra_rounds：本轮验证周期内 infra 失败轮次（纯观测，
#   **不参与** MAX_VERIFY_FAIL_ROUNDS 冻结判定；与 _verify_fail_rounds
#   同生命周期，验证 PASS 唯一归零点清零）。
#
# - _infra_refunded_run_ids：JSON 字符串数组（已退款验证 run_id）；
#   infra 预算退款幂等锚点，避免同一验证轮重复扣减（退款一次/轮）。
INFRA_FAILURE_COUNT_FIELD = "_infra_failure_count"
VERIFY_INFRA_ROUNDS_FIELD = "_verify_infra_rounds"
# - _verify_infra_retry_streak：infra-retry 车道专用连续重派计数
#   （evo-verify-infra-retry-lane D2）。**不复用** _verify_infra_rounds 作重试
#   预算：该账被 _escalate_env_blocked 既有挂钩点在每个全价 env 阻塞轮递增，
#   历史 env 轮会吃掉重试预算、使「缺省 2 次」承诺不可达——限次判定只读本
#   专用计数。清零点：验证 PASS（对齐 _verify_fail_rounds 唯一归零点，
#   pipeline._apply_verified 同段）+ unfreeze_spec 清零清单（同一原子写）。
VERIFY_INFRA_RETRY_STREAK_FIELD = "_verify_infra_retry_streak"
INFRA_REFUNDED_RUN_IDS_FIELD = "_infra_refunded_run_ids"
# - _dead_refunded_run_ids：JSON 字符串数组（已退款死亡 run_id）；
#   死亡 run 预算豁免退款幂等锚点——同一死亡 run 的并发豁免判定（如
#   监督者与恢复扫描各判一次）仅首次退款（item cd696b7c0de9，范式同
#   _infra_refunded_run_ids）。
DEAD_REFUNDED_RUN_IDS_FIELD = "_dead_refunded_run_ids"

# 锚点数组保留上限（code-review item 0717428fc4a8）：两个退款幂等锚点数组
# 只在退款时追加、全仓无读方（幂等判断仅在本文件退款路径内线性扫描），
# 不设上限则 daemon 长期运行叠加频繁重派时随豁免次数无界增长，且随每次
# 状态写盘被整体重写。追加时截断保留最近 N 条即可硬性封顶；被剪掉的均为
# 历史 run id，而调用方（_exempt_dead_run_budget / _exempt_infra_run_budget）
# 恒传「刚死亡/刚失败的那次 run id」，旧锚不会被重放，剪枝不影响幂等语义。
REFUNDED_RUN_IDS_MAX_ANCHORS = 256

# ── 任务完成度类产物硬门跨轮拒绝计数（2026-09-16 改进①「只卡第一次」）──
# _impl_gate_task_rejections：实现 run 的产物硬门以 [task-gate] 前缀（未勾任务
# / completed_tasks 不一致 / TaskUpdate 交叉核对 / partial 申报不一致）拒绝的
# 累计次数，跨 dispatch 持久化。达阈值后 runner 降级为警告放行，避免实现者已
# 诚实说明「确实无法满足」时被同一门无限拒回原地重试（a2/a3 × 3 重试死循环）。
# 门禁干净通过或全新派发时清零。结构类失败不计数。
TASK_GATE_REJECTIONS_FIELD = "_impl_gate_task_rejections"

# ── spec 级结构化诊断（fix-run-hang-amplification 2.3）──────────────
# _impl_diagnosis：run 终结时写入的结构化诊断摘要（终态类型 + 归因 +
# 已定性结论 + 已提交进度），重派 attempt 经 PromptBuilder 注入（诊断继承）。
# 值存 JSON 字符串（STATE.md 行内可往返解析，避免裸 dict 序列化后语义漂移）。
# 序列化：`_` 前缀字段由 serialize 自动透传（含本字段），解析端按字符串读回，
# 无需类型转换登记——此处定义常量作为单一事实源供写侧/注入侧共用。
IMPL_DIAGNOSIS_FIELD = "_impl_diagnosis"

# ── push 退避/重试计数字段（code-review item bbba88d8e6af）──────────
# [push_backoff next_retry_at=<ts>] 与 [push_attempts=N] 两个机器可读标记
# 原先仅寄居 error 文本，Dashboard「清除错误」整段清 error 时连根抹掉——
# 退避期判定（_is_push_backoffed 回 False）与连续重试计数
# （_get_push_retry_count 回 0）同时归零，自动 push 从零重新起算。字段化后
# 双活：写侧（engine._handle_push_failure）专用字段 + error 文本标记同步
# 写入（文本保留展示语义，兼作存量读侧回退）；读侧
# （reporting._is_push_backoffed / _get_push_retry_count）专用字段优先、
# 缺字段回退 error 文本解析（存量 spec 行为不变）。唯一清零点 = push 成功
# （approve_push 落 pushed 时随 error 一并同清）；clear_spec_error 清 error
# 前先摘取文本标记回写字段（过渡期承接），退避与计数不随「清除错误」归零。
# 字段名单点定义（pm_engine 与 dashboard 共用，避免两处漂移）。
PUSH_BACKOFF_NEXT_RETRY_AT_FIELD = "_push_backoff_next_retry_at"
PUSH_ATTEMPTS_FIELD = "_push_attempts"

# ── push N/A 留痕字段（evo-add-push-git-env-precheck 1.2）──────────
# 无 remote / 无目标分支的仓库推送属环境不可达（N/A），不是可重试失败：
# 预检短路时结果记 push=N/A + 原因落 entry 专用持久字段（不走 error 字段
# ——目标 1 明令不写 error），不进退避重试、不计入重试计数。字段化先例
# 对齐上方 PUSH_BACKOFF_NEXT_RETRY_AT_FIELD 的双活约定（`_` 前缀字段由
# serialize 自动透传，跨 daemon 重启存活）；续推通道（event_bus
# _recover_done_push_retry）读该字段即终局跳过，重启后零重投递。唯一清零
# 点 = push 成功（approve_push 落 pushed 时随退避字段一并同清）。
PUSH_NA_FIELD = "_push_na"
PUSH_NA_REASON_FIELD = "_push_na_reason"

# ── 场景原地修复预算耗尽轮次（fix-recovery-path-blockers D4）──────────
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
# _scenario_repair_exhausted_rounds：spec 生命周期内「场景原地修复预算耗尽」
# 的跨轮持久计数（0=尚未给过重验日程；>=1=已给过一次重验仍不收敛）。与
# _judge_rerun_count 同生命周期累计语义：**唯一**清零点 = 验证通过
# （verified 落定，_record_verdict_adoption 内既有 verified 分支）与人工
# unfreeze_spec（对齐 _env_block_rounds 既有语义——人工解冻是唯一人工裁决
# 出口）。MUST NOT 在 admin 处置复位 / daemon 恢复 / 中间转换清零——否则
# 「毒 spec 借每次 admin 复位重置计数 → 无限循环」敞口复开。
SCENARIO_REPAIR_EXHAUSTED_FIELD = "_scenario_repair_exhausted_rounds"

# ── judge 场景修复申报计数留痕（fix-judge-budget-counters-alignment D3/D4）──
# 字段名单点定义（pm_engine.verification 的 pipeline.py scenario-repaired
# 受理门写点与 judge_gate.py 硬上限冻结告警取数共用，避免裸串漂移）。
# 属预算口径计数（design D3 禁列仅指「模式推导旗标」，本组为取数留痕），
# 与 _judge_rerun_count 同族生命周期累计语义：**唯一**清零点 = verified
# 落定（verdict_evidence._record_verdict_adoption verified 分支，同一原子写）
# 与人工 unfreeze_spec；admin 处置复位 / daemon 恢复 / 排程重验触发等中间
# 转换一律不清零（防「毒 spec 借复位重置计数无限循环」敞口，同上方口径）。
# _judge_repair_claim_rounds：spec 生命周期内 judge「scenario-repaired」修复
#   申报轮数（受理门受理与拒收均计，写点=受理门）；
# _judge_repair_rejected_rounds：其中修复预算耗尽（耗尽字段 >= 1）后被受理
#   门拒收的轮数（无修复纯归因模式证据）；
# _judge_repair_last_summary：最近一次修复申报摘要（judge 裁决产物 report.json
#   非 PASS 场景 id 级截断，受理门写点维护）——供硬上限冻结告警 evidence
#   直接取数（SPEC 条款：MUST NOT 依赖日志回捞）。
JUDGE_REPAIR_CLAIMS_FIELD = "_judge_repair_claim_rounds"
JUDGE_REPAIR_REJECTED_FIELD = "_judge_repair_rejected_rounds"
JUDGE_REPAIR_LAST_SUMMARY_FIELD = "_judge_repair_last_summary"

# ── 排程重验等待态来源标记（fix-scheduled-reverify-survive-restart D1）─────
# 字段名单点定义（state_machine 与 pm_engine.verification.escalation 共用，
# 避免裸串漂移）：
# _reverify_pending：排程重验等待态标记（bool）。置位点唯一 =
# escalation._schedule_scenario_repair_reverify，与截止字段
# _dispatch_backoff_until **同一原子写**落盘。daemon 全扫恢复路径
# （recover_interrupted TESTING 分支）以本字段为门识别「合法等待排程重验」
# 的 testing 态——MUST NOT 裸读 _dispatch_backoff_until 作门：该字段被
# dispatch 锁冲突退避（dispatch/backoff.py）/instant-fail 退避/env 阻塞升级
# （escalation.py）多机制共用，裸读会把非排程等待态也纳入恢复豁免
# （真孤儿态行为回归，design D2）。
# _reverify_reason：排程来源信号短串（如 scenario_repair_exhausted），
# 与标记字段同原子写，恢复日志/排障溯源用。
# 截止时刻**单源复用 _dispatch_backoff_until**（既有字段，与
# spec_is_undriven 条件③ 探测静默、_dispatch_backoffed 派发门同源），
# MUST NOT 另立 _reverify_scheduled_at 之类第二截止字段（双源必然漂移）。
# 清零点三处（清零集 REVERIFY_STATE_RESET_FIELDS 单点，各处同一原子写）：
# ① 重验执行落定（verified/bug-found，verdict_evidence._record_verdict_adoption
#    与 fastlane.VERIFIED_RESET_FIELDS）；② 人工解冻（unfreeze_spec 清零集）；
# ③ 恢复路径拾起（recover_interrupted 到期分支）。三处 MUST 同步清
# _reverify_pending/_reverify_reason 与仍未来的 _dispatch_backoff_until 残留
# ——只清标记不清截止会把已收口 spec 留在探测静默/派发退避窗内。
REVERIFY_PENDING_FIELD = "_reverify_pending"
REVERIFY_REASON_FIELD = "_reverify_reason"
REVERIFY_STATE_RESET_FIELDS = {
    REVERIFY_PENDING_FIELD: False,
    REVERIFY_REASON_FIELD: None,
    "_dispatch_backoff_until": None,
}

# ── judge 重跑计数与硬上限冻结旗标（fix-unfreeze-judge-counter-reset D1）──
# 字段名单点定义（state_machine 与 pm_engine.verification.judge_gate 共用，
# 避免裸串漂移；judge_gate 读侧键名逐字一致）：
# _judge_rerun_count：judge 派发门跨轮重跑计数（读写方 judge_gate
# ``_judge_rerun_count`` / 派发门 delta=+1）；_judge_cap_frozen：hard cap
# （count > _MAX_JUDGE_RERUNS）冻结旗标，置位后计数停止自动递增。
# 与 _scenario_repair_exhausted_rounds 同生命周期累计语义：**唯一**清零点 =
# 验证通过（verified 落定）与人工 unfreeze_spec。两字段 MUST 成对清零
# （D2）：只清计数不清旗标 → 递增恒失效、judge 生命周期预算失明；只清
# 旗标不清计数 → 解冻后首轮派发 6 > 5 立即原样再冻，人工裁决出口形同虚设。
# 修复推进豁免（下方同族字段）只放行超额派发，MUST NOT 回退本计数——
# 豁免轮主计数照常累计，防毒 spec 借豁免把主账归零。
JUDGE_RERUN_COUNT_FIELD = "_judge_rerun_count"
JUDGE_CAP_FROZEN_FIELD = "_judge_cap_frozen"

# ── judge 硬上限的修复推进豁免（evo-judge-rerun-cap-repair-exempt 1.1）────
# 字段名单点定义（state_machine / pm_engine.verification 的 pipeline.py 受理
# 写点与 judge_gate.py 派发门消费点共用，避免裸串漂移）：
# _judge_cap_repair_exempt_avail：待消费豁免旗标（bool）。置位点**唯一** =
# 修复申报受理记账（pipeline._record_repair_claim 受理分支的原子写，机械、
# 有 impl run 事实支撑）——MUST NOT 接受任何人工或复位通道置位（防毒约束
# 同上方 _scenario_repair_exhausted_rounds 口径：人工/复位通道可置位会让
# 毒 spec 绕开真实修复事实无限借额度）。
# _judge_cap_exempt_used：spec 生命周期豁免消费计数（int），封顶
# JUDGE_CAP_EXEMPT_MAX（默认 3）；消费点唯一 = judge 派发门超上限判定为真
# 且旗标在位（judge_gate._consume_judge_cap_repair_exempt）。封顶后受理点
# 不再置旗标，超上限恢复既有 hard cap 冻结，防毒 spec 借反复申报无限放行
# 超额派发。
# 两字段与 _judge_rerun_count 同族清零点，成对清除三处：verified 落定
# （verdict_evidence verified 分支）/ 人工 unfreeze_spec / admin 手动清零
# （admin_actions._RETRY_COUNTER_RESETS）；其余中间转换一律不清零。
JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD = "_judge_cap_repair_exempt_avail"
JUDGE_CAP_EXEMPT_USED_FIELD = "_judge_cap_exempt_used"
JUDGE_CAP_EXEMPT_MAX = 3

# ── 声明修正复发计数（writeback-recur 独立计数，字段名单点定义）──────────
# 读写方为 pm_engine.dispatch.adjudication：递增走下方 bump_recur_streak
# 原语（same_path 判定与递增同一临界区），清零/路径选取读侧仍在
# adjudication（_writeback_recur_reset 条件写、_settle_dispute_outcome 读）。
# 独立计数不随 blocked→ready / 恢复续做 / 人工解冻清零，清零点全在
# 「SPEC 退出本形态（守卫放行 / typo 修正复检通过）」，生命周期语义以
# adjudication._writeback_recur_bump docstring 为准，此处不复制。
WRITEBACK_RECUR_STREAK_FIELD = "_writeback_recur_streak"
WRITEBACK_RECUR_PATH_FIELD = "_writeback_recur_path"

# ── legacy verifier 连续降级熔断计数（fix-worktree-lock-release-degrade-gate
# D4）────────────────────────────────────────────────────────────────
# 字段名单点定义（pm_engine 与 state_machine 共用，避免两处漂移）：
# _legacy_degrade_streak：同一 spec 新验证流程**连续**降级到 legacy verifier 的
# 计数（spec 级，持久化于 STATE 条目，对齐 _verify_fail_rounds /
# _env_block_rounds 字段先例——实例/模块级计数已被 engine.py:201-205 注释证伪：
# PMEngine 按 run 重建实例、模块级跨 spec 串扰）。首次降级放行 +1；连续第 2 次
# 由 engine 降级决策点熔断（blocked + human-escalation-alert，不再自动派发
# legacy）。_legacy_degrade_last_reason：最近一次降级原因（熔断告警拼两次降级
# 原因链用，截断存储）。清零点（与既有验证计数清零口径一致，三处）：
# 验证轮成功推进（verified 落定，fastlane.VERIFIED_RESET_FIELDS 同一原子写）/
# admin 处置复位（dashboard _RETRY_COUNTER_RESETS）/ 人工解冻（unfreeze_spec
# 清零集，同一原子写）。其余中间转换（daemon 恢复 / fix 链）一律不清零。
LEGACY_DEGRADE_STREAK_FIELD = "_legacy_degrade_streak"
LEGACY_DEGRADE_LAST_REASON_FIELD = "_legacy_degrade_last_reason"

# ── 升级冻结在飞修复顺延计数（evo-add-freeze-inflight-repair-mutex）──────
# 字段名单点定义（pm_engine.family 写侧 bump_counters 递增、fastlane
# VERIFIED_RESET_FIELDS 与冻结写 extra_updates 清零，读侧 dashboard/STATE
# 呈现消费）：升级闸门冻结落地前检测到在飞修复 run（impl 车道 bug-found
# 打回链 impl run / code-fix 车道 fastlane run，双车道任一）时，本扫描周期
# 不落地冻结并递增本字段（spec 级，持久化于 STATE 条目，对齐
# _verify_fail_rounds 字段先例——实例/模块级计数已被证伪跨 spec 串扰）。
# 语义为「连续顺延」轮次：连续顺延达上限（family.ESCALATION_FREEZE_DEFER_
# MAX_ROUNDS=2）照常落地冻结且 error 注明「在飞修复等待超限」；清零点两处
# ——冻结落地（正常/超限两路均随冻结写 extra_updates 原子复位，防跨
# episode 残留污染后续「连续」判定）/ 验证通过落定（VERIFIED_RESET_FIELDS
# 唯一归零点同语义：顺延后修复收敛的 episode 不留陈旧计数）。
ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD = "_escalation_freeze_deferred_rounds"

# ── inconclusive 重验轮的 judge 预算隔离（fix-env-exemption-exit-reachability
# D3）────────────────────────────────────────────────────────────────
# 字段名单点定义（pm_engine.verification 与 state_machine 共用，避免漂移）。
# env 豁免握手/inconclusive 升级链进入重验窗口时，judge 派发门按旗标把本次
# 派发分流进独立计数器，MUST NOT 烧 ``_judge_rerun_count`` 生命周期预算——
# 否则「重验等人工」与「judge 硬上限」赛跑，后者总先到顶把人工出口截断
# （2026-10-03 potplayer-base 事故：judge_rerun_cap 冻结 6/5 先于 B7 升级）。
# _in_inconclusive_reverify：旗标。置位点 = inconclusive 处置链（escalation.py
# 级一 ``_handle_env_blocked_inconclusive`` / 级二
# ``_handle_verdict_env_exemption_inconclusive`` / judge 自述形态
# ``_handle_judge_env_declared``：各自重验分支直接置位，升级停车经共用收口
# ``_escalate_inconclusive_parking`` 置位）；清除点 = judge 申报非全 env
# 结论（bug-found / verified 放行 / scenario-repaired 重入决策点，单一助手
# ``_clear_inconclusive_reverify_flag``）、verified 落定、人工 reset_verification。
# _judge_inconclusive_dispatches：重验窗口内 judge 派发的独立计数（上限 =
# verify_engine.inconclusive_max_attempts 配置值），到顶升级停车。
# 两者与 _judge_rerun_count 同生命周期累计语义：**唯一**清零点 = 验证通过
# （verified 落定，verdict_evidence._record_verdict_adoption 既有清零点扩展）
# 与人工 reset_verification 清零清单。
JUDGE_INCONCLUSIVE_DISPATCHES_FIELD = "_judge_inconclusive_dispatches"
IN_INCONCLUSIVE_REVERIFY_FIELD = "_in_inconclusive_reverify"
# 同族去重旗标（judge_gate 独立计数到顶升级告警「只发一次」）：字段名单点
# 定义（judge_gate / verdict_evidence / dashboard admin_actions 消费点引用
# 本常量，避免拼写漂移使解冻清零与置位/消费点失配，code-review 5d456699cd55）。
JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD = "_judge_inconclusive_cap_escalated"

# 上一轮 inconclusive 失败签名摘要（同 spec 2.2）：级一签名一致提前升级的
# 跨轮比较基准，每轮 inconclusive 处置点回写本轮值；与 _inconclusive_attempts
# 同生命周期（人工 reset_verification 清零清单含本字段——防跨 episode 过期
# 基准误判「环境未变」）。值域为 _inconclusive_fail_signature 产物串，空串 =
# 基准未知（保守走计数上限）。
LAST_INCONCLUSIVE_SIGNATURE_FIELD = "_last_inconclusive_signature"

# ── judge 场景原地修复预算（judge-scenario-repair）──────────────────
# 上限重入轮数单点定义（pm_engine.verification 的 pipeline.py 与 escalation.py
# 共用，避免两处漂移：一侧调参会使改道门与 judge 重入预算对不上）。
# 场景文件自身缺陷（夹具未自建/步骤客观错误/依赖序缺失）由 judge 原地修复
# 后重执行，不再「env 伪失败→原样重验」空转；上限与阶段1 replan_left 对齐。
# 2026-09-18：2 → 3（实证 add-spec-manual-activation：夹具场景第 3 轮才修出
# 正确修复却因预算耗尽无法重入，修复落盘却永不执行）。
_SCENARIO_REPAIR_MAX_ROUNDS = 3


# ── 数值型内部字段登记表（code-review item 491ff5b02dfd）────────────
# _ 前缀计数器字段的读侧 int 归一清单（_parse_content 类型归一层消费）：
# 成员进程内恒 int（bump_counters / 各显式清零写点的唯一形态），serialize
# 落盘为数字文本；下方兜底归一分支只处理 True/False/None 三种形态，数字
# 文本原样透传即类型漂移——daemon 重启后读回 str，新增读点直接
# entry.get(...) >= N 比较会抛 TypeError 中断扫描链。常量成员复用上方
# 字段名单点定义；跨模块私有计数（fastlane/infra_classify/repair_lane/
# fast_track 写侧常量在各自模块，此处反向 import 会成环）以字面量登记并
# 注明归属。int|None 语义字段（如 _merge_retry_first_at 顺延窗口起点）不进
# 本表——None 承载复位语义，非法回落 0 会改判；其 None 归一口径由既有
# 可空清单承接。
_NUMERIC_INTERNAL_FIELDS = frozenset({
    "_retry_count",
    "_merge_streak",
    # repair_lane/fast_track 写侧、admin_monitor 读侧（带 int 防御）
    "_merge_retry_count",
    "_repair_round",
    # infra_classify/family 写侧（无常量单源，裸字面量面）
    "_verify_fail_rounds",
    # fastlane.FASTLANE_STREAK_FIELD
    "_fastlane_fail_streak",
    VERIFY_REDO_COUNT_FIELD,
    INCONCLUSIVE_ATTEMPTS_FIELD,
    REDISPATCH_SAME_CAUSE_STREAK_FIELD,
    UNIFORM_FAIL_ATTEMPTS_FIELD,
    ENV_BLOCK_ROUNDS_FIELD,
    IMPL_RUN_BUDGET_USED_FIELD,
    BUDGET_EXEMPT_RUNS_FIELD,
    BUDGET_MANUAL_RESET_BASELINE_FIELD,
    INFRA_FAILURE_COUNT_FIELD,
    VERIFY_INFRA_ROUNDS_FIELD,
    VERIFY_INFRA_RETRY_STREAK_FIELD,
    TASK_GATE_REJECTIONS_FIELD,
    JUDGE_INCONCLUSIVE_DISPATCHES_FIELD,
    JUDGE_CAP_EXEMPT_USED_FIELD,
    LEGACY_DEGRADE_STREAK_FIELD,
    # evo-add-freeze-inflight-repair-mutex：family 写侧 bump_counters 递增
    ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD,
    JUDGE_RERUN_COUNT_FIELD,
    SCENARIO_REPAIR_EXHAUSTED_FIELD,
    JUDGE_REPAIR_CLAIMS_FIELD,
    JUDGE_REPAIR_REJECTED_FIELD,
    PUSH_ATTEMPTS_FIELD,
    # spec_review/state_machine 写侧（bump_counters 原子递增；add_spec
    # setdefault 0 与恢复/重验各清零点写 0；无常量单源，裸字面量面）——
    # 消费点 int(entry.get(...) or 0) 的自觉归一自此迁入读侧单源
    "_review_attempts",
    # SCENARIO_REVISION_COUNT_FIELD（本文件上方单源常量）：admin_actions
    # revise_scenario_reverify 写侧递增，读侧同为消费点自觉 int() 归一
    SCENARIO_REVISION_COUNT_FIELD,
})

# 数值内部字段的整数字面量判定（配合 _NUMERIC_INTERNAL_FIELDS 的 parse 侧
# int 强转）：仅纯整数字面量（含负号）强转，其余形态原样透传给读点损坏契约。
_INT_FIELD_VALUE_RE = re.compile(r"-?\d+")


# ── STATE.md Parser ─────────────────────────────────────────────────


def _escape_state_value(val) -> str:
    """字段值单行化：换行转义为字面量 ``\\n``（反斜杠先转义保证可往返）。

    STATE.md 是行式格式，值内裸换行会让续行脱离条目结构（解析侧静默丢弃
    或被误解析成伪造字段）。异常文本（git/subprocess 报错等）常含多行，
    写入端统一消毒，解析端经 ``_unescape_state_value`` 逆变换往返。
    """
    s = str(val)
    s = s.replace("\\", "\\\\")
    s = s.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\r")
    return s


_UNESCAPE_STATE_VALUE_RE = re.compile(r"\\\\|\\n|\\r")


def _unescape_state_value(val: str) -> str:
    """``_escape_state_value`` 的逆变换（单趟左到右扫描，正确处理 ``\\\\n``）。"""
    return _UNESCAPE_STATE_VALUE_RE.sub(
        lambda m: {"\\n": "\n", "\\r": "\r", "\\\\": "\\"}[m.group(0)], val
    )


def _normalize_state_field_value(val):
    """STATE.md 字段值落盘前归一（serialize 与归档清单渲染共享的单一口径）。

    None → ``"null"``；list/dict/tuple → 紧凑 JSON 字符串（code-review item
    f463b006889b：list/dict 形态的内部字段（如进程内直写、尚未字符串化的
    _env_exemptions）此前走 str(val) 落成 Python repr（单引号/True/None
    字面量），STATE.md 往返后读侧 json.loads 失败、parse_env_exemptions
    fail-closed 返回空清单——已授予的 env 豁免静默失效。改与
    serialize_env_exemptions 同口径 JSON 落盘（紧凑分隔符防换行入行））；
    其余值原样返回。code-review item 273076531a83：归档清单渲染此前未
    复刻该分支，形成第二份渲染口径漂移。
    """
    if val is None:
        return "null"
    if isinstance(val, (list, dict, tuple)):
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return val


def _spec_sort_key(item: Tuple[str, dict]) -> Tuple[int, str]:
    """(priority, created) 排序键：serialize 落盘序与查询序共用同一口径。

    code-review item aa6777dff877：缺失 created 的兜底值此前两处口径相反
    （serialize 兜 ``""`` 排最前、_sort_by_priority 兜 ``"z"`` 排最后），
    同键双兜底漂移。统一兜 ``"z"``——ISO 8601 时间戳以数字开头，ASCII 序
    恒小于 ``"z"``，异常条目排最后；正常数据的既有顺序不受影响。

    code-review item b8c465861383：``get("created", "z")`` 只防键缺失、
    不防显式 None（add_spec 的 setdefault 不替换已存在的 None 键、
    update_spec 可传 created=None），同 priority 条目间拿 None 与 str
    比较抛 TypeError，中断本次 STATE.md 全量回写。改 ``or "z"``——缺失、
    显式 None 与空串同口径排最后（写侧归一见 add_spec/_apply_updates_entry）。

    code-review item c49cb3f6fda7：``get("priority", 999)`` 同样只防键缺失、
    不防显式 None——None 与 int 比较抛 TypeError（同 created 病灶）。改
    显式 None 判断兜 999，与 created 防御口径对称；MUST NOT 用 ``or 999``
    （0 是合法 priority 值，falsy 会被误兜成 999）。
    """
    priority = item[1].get("priority")
    if priority is None:
        priority = 999
    return (priority, item[1].get("created") or "z")


def _normalize_priority_int(value) -> int:
    """写侧 priority 形状归一：与读侧 _parse_content 同口径，int 强转、非法回落 999。

    读侧对 STATE.md 文本形态的 priority 做 int() 归一（非法回落 999），写侧
    （add_spec / _apply_updates_entry）此前不设防：进程内调用方以非整型
    priority（如 "high"/None）写入后，下一次 serialize 的
    sorted(specs.items(), key=_spec_sort_key) 在 int 与 str 比较时抛
    TypeError，中断本次 STATE.md 全量回写（code-review item 18afef1d8d99）。
    bool 是 int 子类、会被 int() 静默转 0/1，按 spec-priority 端点既有口径
    （bool 显式拒绝，int(True) 会被误当 P1）同样回落 999。
    """
    if isinstance(value, bool):
        return 999
    try:
        return int(value)
    except (TypeError, ValueError):
        return 999


def _normalize_depends_on(value):
    """depends_on 形态归一单源：规范形态为逗号分隔 SPEC 名字符串。

    读侧（_parse_content）与写侧（add_spec / _apply_updates_entry）共用本
    助手，内存态恒为规范串，serialize 落盘自动自愈历史列表形态。

    事故背景（2026-11-03 add-knowledge-inbox-pipeline 派发卡死）：立项方以
    YAML 列表形态（``['A']``）登记 depends_on，原样落盘后 PMEngine 的
    ``str(deps).split(",")`` 解析口径把单元素列表 str() 成带引号方括号的
    脏名 ``['A']``——无逗号可拆，整串当一个依赖名查无此 SPEC，派发门
    _dependencies_satisfied fail-closed 永判「依赖未满足」，依赖方转 pushed
    后 dependent 仍永不派发。event_bus._find_dependents 早在 code-review
    item 248d00806e40 修了列表归一，但姊妹消费点未同步——归一下沉到
    state_machine 单源后全部消费点受益，不再逐点打补丁。

    归一口径：None / "null" / "none" / 空串 → None（56f1aefd2823 可空契约，
    原可空清单登记迁入本助手）；list/tuple → 逐元素 str().strip() 后逗号串；
    字符串化列表字面量（"['A', 'B']"）→ ast.literal_eval 安全解析后同口径；
    拆不动的坏值原样保留（不吞数据，消费侧维持既有 fail-closed 口径）；
    其余标量 strip 后原样返回。
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        names = [str(d).strip() for d in value if str(d).strip()]
        return ",".join(names) if names else None
    text = str(value).strip()
    if not text or text.lower() in ("null", "none"):
        return None
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            # 深层嵌套括号字面量（STATE.md 被外部直改损坏）会抛 RecursionError/
            # MemoryError，不在 ValueError/SyntaxError 捕获面内——不拦则沿
            # StateParser.parse 链炸穿 read_one 等核心读取路径。按既有「拆不动
            # 的坏值原样保留」口径返回原文（code-review dd04a4b26bf0；except
            # 元组口径同 self_review._rescue_structured_entry）。
            return text
        if isinstance(parsed, (list, tuple)):
            names = [str(d).strip() for d in parsed if str(d).strip()]
            return ",".join(names) if names else None
        return str(parsed).strip()
    return text


def _normalize_created_str(value) -> str:
    """写侧 created 形状归一：str 原样返回，缺失/None 回落当前时间，非 str 真值 str() 强转。

    与 _normalize_priority_int 先例同款单源收口：读侧（_parse_content）恒产出
    字符串 created，写侧（add_spec / _apply_updates_entry）此前只防显式 None
    （b8c465861383）——进程内调用方（dashboard/admin 直写）显式传入非字符串
    真值 created（如 int 时间戳）会原样落盘，下一次 serialize 的
    sorted(_spec_sort_key) 在 str 与 int 比较时抛 TypeError，中断 STATE.md
    全量回写。str() 强转失败（自定义 __str__ 抛异常）回落当前时间，与
    priority 归一「强转、非法回落默认」口径一致；bool 为 int 子类不影响
    （str(True)="True" 是合法串，_spec_sort_key 可比较）。
    """
    if isinstance(value, str):
        return value
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    try:
        return str(value)
    except Exception:
        return datetime.now(timezone.utc).isoformat()


def _normalize_scheduled_utc_str(value, *, manual_sentinel_ok: bool = False):
    """start_after / frozen_until 写侧形状归一单源（code-review item b9e8a155a99d）。

    同族可空时间字段（ISO8601 UTC 串 | None；start_after 另有 manual 哨兵
    第三态）此前无写侧形状守卫：调用方传 datetime / list 等非字符串形态会
    原样落盘，serialize 把 datetime str() 成空格分隔串（非 isoformat）、
    list/dict 成 Python repr，读侧 parse_utc 容错 fail-open 解析失败不阻塞
    调度——定时拾取/定时解冻语义静默失效。与 priority / created /
    depends_on 写侧归一先例同款单源收口：

    - None → None（复位语义，合法）；
    - datetime → parse_utc 折算 aware UTC 后 isoformat()（naive 入参按
      parse_utc 既有本地时区策略解读；极端日期折算越界 parse_utc 返回
      None，同样走拒写出口）；
    - start_after 的 manual 哨兵（大小写不敏感 + strip 容错）原样透传——
      哨兵是合法值而非脏值，parse_utc 不认时间之外的哨兵；
    - 可解析字符串 → 归一为 parse_utc(...).isoformat()（与 dashboard 写侧
      同口径，宽松解析形态统一收敛为框架写侧恒产的 aware isoformat 串）；
    - 其余形态（list/int/bool、解析失败的字符串）返回 None，由调用方
      （_apply_updates_entry）拒写留痕——拒绝优先于静默归一，防真实坏值
      被掩盖（_rejected_status 先例同款）。

    返回 None 不区分「入参本就是 None」与「非法形状」——调用方据入参是否
    为 None 分流（非 None 入参得 None 即拒写）。
    """
    if value is None:
        return None
    if isinstance(value, str):
        if manual_sentinel_ok and value.strip().lower() == START_AFTER_MANUAL:
            return value
        dt = parse_utc(value)
        return dt.isoformat() if dt is not None else None
    if isinstance(value, datetime):
        # 极端日期折算越界时 parse_utc 按契约返回 None（绝不抛异常），
        # 与字符串分支同款容错（code-review item f2cab4d57f8d）：直接对
        # None 取 isoformat 会抛 AttributeError 炸穿 _apply_updates_entry
        # 与 _mutate_locked，走既有「非法形状拒写留痕」出口。
        dt = parse_utc(value)
        return dt.isoformat() if dt is not None else None
    return None


# ── 归档清单（add-archive-state-migration D1/D2）─────────────────────

# 已迁出 STATE.md 条目的归档清单，与 STATE.md 同级同生命周期（.fenix/ 内、
# gitignored 运行时目录），格式与 STATE.md 完全相同（### <name> + - key: value）。
ARCHIVE_MANIFEST_FILENAME = "STATE.archive.md"

# 迁出路径白名单（archived_by 溯源字段合法取值）：daemon 自动归档 / Dashboard
# 界面归档 / fenix-archive CLI / daemon 存量回填。
ARCHIVED_BY_PATHS = ("auto", "ui", "cli", "backfill")

# 终态集合：迁出原语只迁终态条目（与 archive_spec/auto_archive_check 的
# done/pushed 口径一致；非终态孤儿条目留人工排查，不做自动迁出）。
# item 6742bdd492d8 单源锚点：admin_monitor._TERMINAL_SPEC_STATUSES 已改引
# 本常量；alert_lifecycle.TERMINAL_SPEC_STATUSES 保字面量镜像（其模块级导入
# 本模块会经 admin_store 反向依赖成环，仅注释交叉引用）——扩展终态集时
# 须同步该镜像行。
TERMINAL_SPEC_STATUSES = (SpecStatus.DONE, SpecStatus.PUSHED)

# 孤儿接管 / 存量迁移面的 spec 终态闭集（item a296319e8844 单源上收：
# admin_monitor._SPEC_TERMINAL_STATUSES 与 escalation_chain.migrate_legacy_
# pending 同引本常量，终态词表扩展不再两处独立字面量静默漂移）。与上方
# TERMINAL_SPEC_STATUSES（done/pushed 归档迁出原语口径）口径不同：本闭集
# 另纳入 abandoned——底层闭环判定（deferred 件信号收口 / 存量 pending 告警
# 迁移收口）承认「已弃置」也是终局；abandoned 未入上方 SpecStatus 词表，
# 故以字面量纳入。
SPEC_TERMINAL_STATUSES_ADMIN = frozenset(
    {SpecStatus.DONE, SpecStatus.PUSHED, "abandoned"}
)

_ARCHIVE_MANIFEST_HEADER = (
    "# Fenix Archived Spec State\n"
    "# ==========================\n"
    "# 已从 STATE.md 迁出的归档条目（add-archive-state-migration D1）。\n"
    "# 格式与 STATE.md 相同；由迁出原语（StateMachine.evict_spec）维护，请勿手工编辑。\n\n"
)


class _ArchiveManifestParseLogger:
    """归档清单解析的 logger 转写包装（code-review item ff839da9db1b）。

    StateParser 的丢弃留痕文案硬编码「STATE.md」（_admit_entry 同名重复/
    非法 status、仅标题行、孤立字段行、未闭合注释等丢弃点，以及
    _read_text_tear_guarded 撕窗告警），归档清单 STATE.archive.md 复用同一
    解析器时告警会把排障人员指向错误文件。两个清单解析调用点
    （_upsert_archive_entry_locked / remove_archived_entry）经本包装转写：
    输出前把文案中的「STATE.md」字样替换为「STATE.archive.md」，其余参数
    原样透传——不改 StateParser.parse 签名，也不在各告警文案现场留下第二份
    需同步维护的样板。「STATE.archive.md」不含「STATE.md」子串，重复转写
    无叠加风险。
    """

    def __init__(self, inner):
        self._inner = inner

    @staticmethod
    def _rewrite(args):
        if len(args) >= 2 and isinstance(args[1], str):
            return (args[0], args[1].replace("STATE.md", "STATE.archive.md")) + args[2:]
        return args

    def debug(self, *args, **kwargs):
        self._inner.debug(*self._rewrite(args), **kwargs)

    def info(self, *args, **kwargs):
        self._inner.info(*self._rewrite(args), **kwargs)

    def warning(self, *args, **kwargs):
        self._inner.warning(*self._rewrite(args), **kwargs)

    def error(self, *args, **kwargs):
        self._inner.error(*self._rewrite(args), **kwargs)


class StateReadTearError(RuntimeError):
    """STATE.md 空读撕窗守卫重试耗尽（code-review b8c063c7e5bc）。

    仅写路径（_mutate_locked 与各锁内写原语的 fail_on_tear 读取，code-review
    e9ae04f7abee 扩面）收到：空快照全量回写会把其余条目（branch/run 锚点与
    预算计数）物理抹掉，或诱使写者把真实存在的条目误判为 SPEC 缺失而静默
    丢弃本次写，与
    fenix-ignore:164c26159833「读失败拒绝降级空 dict」同一 fail-loud 口径
    ——上抛使写者一并放弃本写、损坏文件得以保全。扫描类读者不感知
    （既有「返回空串跳过本轮」降级保留）。
    """


class StateParser:
    """Parse and serialize STATE.md entries."""

    @staticmethod
    def parse(state_path: Path, logger=None,
              *, raise_on_tear_exhausted: bool = False) -> Dict[str, dict]:
        """
        Parse STATE.md and return {spec_name: entry_dict}.

        ``raise_on_tear_exhausted``（code-review b8c063c7e5bc）：True 时空读
        撕窗重试耗尽上抛 ``StateReadTearError``（写路径 fail-loud 专用）；
        缺省 False 维持扫描类读者「返回空串跳过本轮」的既有降级。

        Expected entry format:
        ### <spec-name>
        - status: <value>
        - priority: <integer>
        - created: <ISO 8601>
        - updated: <ISO 8601>
        - implementer_run: <run-id or null>
        - tester_run: <run-id or null>
        - branch: <branch-name or null>
        - error: <error-message or null>
        """
        if not state_path.exists():
            return {}

        # [fenix-ignore:164c26159833] 读失败按空 dict 降级反而有害：写路径是
        # 「锁内 read_all → 改 → 全量回写 STATE.md」，降级空 dict 会诱使下个
        # 写者把全部条目（含 branch/run 锚点与预算计数）整体抹掉；上抛使写者
        # 一并失败、损坏文件得以保全（fail-loud 更安全），且主扫描链路
        # event_bus._run_full_scan_body 已对 read_all 异常捕获降级记 error。
        content = StateParser._read_text_tear_guarded(
            state_path, logger, raise_on_exhausted=raise_on_tear_exhausted
        )
        return StateParser._parse_content(content, logger)

    @staticmethod
    def _read_text_tear_guarded(
        state_path: Path, logger=None, *, raise_on_exhausted: bool = False
    ) -> str:
        """读 STATE.md，带 Windows 空读撕窗守卫（v0.1.4 实测反馈 item 6）。

        写侧是原子 replace（mkstemp + os.replace，core.fs_utils 单点），但
        Windows 上读者仍可能在该窗口读出空串（AV/索引器扫描、SMB 重定向、
        replace 抖动）——真机 v0.1.4 一轮出现 6 次，event_bus 按空 diff 跳过
        本轮自愈。守卫：读出空白但 stat.size>0（合法空文件 size==0）→ 短
        重试 3×30ms。size==0 或文件消失按既有语义直返空串（合法空 STATE）。

        重试耗尽出口按读者二分（code-review b8c063c7e5bc）：该「跳过本轮」
        降级只对扫描类读者成立；写路径（``raise_on_exhausted=True``，
        _mutate_locked 专用）「锁内 read_all → 全量回写」拿到空串会照常
        _write_all_locked 落盘，把除本次目标外的全部条目（branch/run 锚点
        与预算计数）物理抹掉——与 fenix-ignore:164c26159833 对读失败拒绝
        降级空 dict 的 fail-loud 理由（降级空 dict 会诱使下个写者整体抹条目）
        同一危害形态，故上抛 ``StateReadTearError`` 使写者一并放弃本写、
        损坏文件得以保全；缺省 False 维持既有「warning 留痕 + 返回空串，
        上层 _parse_content 产 {} 走跳过本轮自愈」。
        """
        content = state_path.read_text(encoding="utf-8")
        if content.strip() or state_path.stat().st_size == 0:
            return content
        for attempt in range(3):
            if logger is not None:
                logger.warning(
                    "state_machine",
                    f"STATE.md 读出空白但 size>0（瞬态撕窗，重试 "
                    f"{attempt + 1}/3）：{state_path}",
                )
            time.sleep(0.03)
            content = state_path.read_text(encoding="utf-8")
            if content.strip():
                return content
        if logger is not None:
            _exhaust_note = (
                "（写路径 fail-loud 放弃本写）" if raise_on_exhausted
                else "，按瞬态撕裂返回空（跳过本轮自愈）"
            )
            logger.warning(
                "state_machine",
                f"STATE.md 空读重试耗尽{_exhaust_note}："
                f"{state_path}",
            )
        if raise_on_exhausted:
            raise StateReadTearError(
                f"STATE.md 空读重试耗尽（瞬态撕裂未恢复）：{state_path}"
            )
        return ""

    @staticmethod
    def _admit_entry(name: str, entry: dict, specs: dict, logger) -> None:
        """收编解析出的条目：status 缺失/非法时记 warning 后丢弃。

        code-review item 685210d97ff8：status 缺失或值不在 SpecStatus.ALL 的
        条目此前被过滤点静默丢弃——而 update_spec/add_spec/remove_spec 走
        「锁内 read_all → 改 → _write_all_locked 全量回写」，一次手改 STATE.md
        的 status 拼写错误会让下个写者把该条目（含 branch/implementer_run
        锚点与全部预算计数）从文件整体删除且无痕。此处不改变既有丢弃行为，
        仅把丢弃显性化为 warning；logger=None（脚本/测试直调）时自然静默。
        """
        status = entry.get("status")
        if status in SpecStatus.ALL:
            if name in specs and logger is not None:
                # code-review item 014f920c27fe：同名重复条目（手工编辑冲突/
                # 复制粘贴/合并残留）此前被静默覆盖——前一条目的 branch/run
                # 锚点与预算计数随覆盖全部丢失且无痕，与 _admit_entry/仅标题
                # 条目的「丢弃必留痕」显性化纪律不一致。此处仅补 warning、
                # 不改变覆盖行为。
                logger.warning(
                    "state_machine",
                    f"检测到同名重复条目 '{name}'——后一条目将覆盖前一条目"
                    f"（前者的锚点与预算计数随覆盖丢失），疑似手工编辑冲突/"
                    f"合并残留，请人工核对 STATE.md",
                )
            specs[name] = entry
        elif logger is not None:
            logger.warning(
                "state_machine",
                f"跳过 status 缺失或非法的条目 '{name}': {status!r} —— "
                f"下个写者将把它从 STATE.md 移除",
            )

    @staticmethod
    def _parse_content(content: str, logger=None) -> Dict[str, dict]:
        """Parse content string into spec entries."""
        specs = {}
        current_name = None
        current_entry = {}

        in_comment = False
        for line in content.split("\n"):
            # 跳过 HTML 注释块：块状态机跟踪，进入 <!-- 后跳过直到 --> 的
            # 全部行（注释内的字段行不再被 kv 正则误并入前一条目）；同行
            # 闭合的 <!-- xxx --> 只跳过本行；未闭合注释块（有 <!-- 无 -->）
            # 到文件末尾均视为注释。普通字段值行恰以 --> 结尾（如
            # note: a --> b）不再被整体丢弃。
            if in_comment:
                if "-->" in line:
                    in_comment = False
                continue
            if line.strip().startswith("<!--"):
                if "-->" not in line:
                    in_comment = True
                continue

            # Match ### <spec-name>（code-review item 3fefbf41a659：行首放宽
            # 允许缩进——严格锚定行首时，手工编辑损坏产生的缩进标题行
            # 「  ### spec-name」不被识别为标题，其后字段行被 kv 正则收编进
            # 前一条目并覆盖其 status/error 等字段值，而该标题指向的条目从未
            # 注册，下个写者「锁内读全部→全量回写」时把它（含 branch/run 锚点
            # 与预算计数）无痕物理删除——同文件其余手工损坏形态均有显性化
            # 留痕，唯此形态检测不到。命中缩进标题按既有「丢弃必留痕」纪律
            # 记 warning 后按正常标题收编；无缩进的正常标题行为不变。
            # 无名称的损坏标题行（code-review item 6d0014fd90c3）：「###」/
            # 「### 」（### 之后无名称，无论尾随空白多少）两种形态——前者
            # （无尾随空白或仅一个空格）不命中下方标题正则（\s+ 要求至少一
            # 个空白加至少一个名称字符），也不命中 kv 正则与坏键分支，整行
            # 无痕跳过，其后字段行因 current_name 仍指向前一条目被 kv 分支
            # 收编并覆盖其 status/error 等字段；后者（≥2 空格）虽命中标题
            # 正则但捕获名 strip 后为空串，标题自身同样无留痕。与同文件
            # 缩进标题/缩进字段/大写键/孤立字段行等损坏形态一致执行的「丢弃
            # 必留痕」纪律，此处记 warning、按正常标题边界终结并收编前一条
            # 目后放弃该节（current_name 置空）——其下字段行不再并入前一条
            # 目，落入下方孤立字段行告警分支丢弃留痕。
            # ### 后紧邻非空白的损坏标题行（code-review item d6755f7beb42）：
            # 标题识别此前仅覆盖两形态——空名标题「^\s*###\s*$」（下方分支）
            # 与要求 ### 后至少一个空白的「^\s*###\s+(.+)$」；「###my-spec」
            # （### 与名称间缺分隔空格，含误多写 # 的「####foo」）两者均不
            # 命中，kv/坏键正则同样不命中，整行被无痕跳过：其后本应归属该
            # 条目的字段行因 current_name 仍指向前一条目被 kv 分支收编并覆盖
            # 其 status/error 等字段（污染健康条目），下个写者「锁内读全部→
            # 全量回写」时该损坏标题行被物理删除、其条目无痕消失——与同文件
            # 缩进标题（3fefbf41a659）/无名称标题（6d0014fd90c3）/缩进字段
            # （58fbd239468f）/大写键（3eb64c465f85）等损坏形态同族，按既有
            # 「丢弃必留痕」纪律：记 warning 后按正常标题边界终结并收编前一
            # 条目，再放弃本节（current_name 置空，6d0014fd90c3 同款处理），
            # 其下字段行落入下方孤立字段行告警分支丢弃留痕。本分支与空名
            # 分支（\s*$）及正常标题正则（\s+）互斥，正常标题行为不变。
            if re.match(r"^\s*###(?=\S)", line):
                if logger is not None:
                    logger.warning(
                        "state_machine",
                        f"跳过损坏的标题行 '{line.strip()}'（### 后紧邻非空白，"
                        f"缺分隔空格）——不指向任何可解析条目，其下字段行将被"
                        f"丢弃（下个写者将从 STATE.md 移除），前一条目已在本行"
                        f"处收编不受影响，请人工核对 STATE.md",
                    )
                if current_name and current_entry:
                    StateParser._admit_entry(current_name, current_entry, specs, logger)
                elif current_name and logger is not None:
                    logger.warning(
                        "state_machine",
                        f"跳过无可解析字段行的条目 '{current_name}'（仅标题行）—— "
                        f"下个写者将把它从 STATE.md 移除",
                    )
                current_name = None
                current_entry = {}
                continue

            if re.match(r"^\s*###\s*$", line):
                if logger is not None:
                    logger.warning(
                        "state_machine",
                        f"跳过无名称的损坏标题行 '{line.strip()}'——不指向任何"
                        f"条目，其下字段行将被丢弃（下个写者将从 STATE.md "
                        f"移除），前一条目已在本行处收编不受影响，"
                        f"请人工核对 STATE.md",
                    )
                if current_name and current_entry:
                    StateParser._admit_entry(current_name, current_entry, specs, logger)
                elif current_name and logger is not None:
                    logger.warning(
                        "state_machine",
                        f"跳过无可解析字段行的条目 '{current_name}'（仅标题行）—— "
                        f"下个写者将把它从 STATE.md 移除",
                    )
                current_name = None
                current_entry = {}
                continue

            header_match = re.match(r"^\s*###\s+(.+)$", line)
            if header_match:
                if line[0].isspace() and logger is not None:
                    logger.warning(
                        "state_machine",
                        f"识别到缩进的标题行 '{line.strip()}'——已按正常标题收编"
                        f"（原形态下本条目不被识别、其后字段行会并入前一条目），"
                        f"下个写者将按收编后条目回写，请人工核对缩进来源",
                    )
                if current_name and current_entry:
                    StateParser._admit_entry(current_name, current_entry, specs, logger)
                elif current_name and logger is not None:
                    # code-review item 4aa82fdfc368：仅标题行、其下没有任何能被
                    # kv 正则解析的字段行（键名大写被正则拒绝/内容全是裸文本等）
                    # 的条目同样会被丢弃——与 _admit_entry（685210d97ff8）同理，
                    # 下个写者按「锁内读全部→改→全量回写」落盘时会把该条目
                    # （含 branch/implementer_run 锚点与全部预算计数）从文件
                    # 整体抹除，此处把丢弃显性化为 warning。
                    logger.warning(
                        "state_machine",
                        f"跳过无可解析字段行的条目 '{current_name}'（仅标题行）—— "
                        f"下个写者将把它从 STATE.md 移除",
                    )
                current_name = _unescape_state_value(header_match.group(1).strip())
                current_entry = {}
                continue

            # Match - key: value（键名允许小写字母/下划线/数字，支持 _token_warn_80
            # 等带数字的内部字段；原有键名均不含数字，放宽不影响既有解析）。
            # code-review item 58fbd239468f：行首放宽允许缩进（3fefbf41a659 缩进
            # 标题行同型修法）——严格锚定行首时，手工编辑损坏产生的缩进字段行
            # 「  - branch: foo」既不被 kv 正则也不被 _badkey_kv_match 识别，
            # 不收编也不落入任一留痕分支，被无痕跳过；下个写者「锁内读全部→
            # 全量回写」会把该字段（含 branch/run 锚点）从条目物理删除且检测
            # 不到，违背本文件多处声明的「丢弃必留痕」纪律。命中缩进字段行按
            # 该纪律记 warning 后按正常字段收编（见下方收编分支的留痕）；无
            # 缩进的正常字段行「- key: value」行为不变。
            kv_match = re.match(r"^\s*-\s+([a-z_][a-z0-9_]*):\s*(.*)$", line)
            # 形如字段行但键名含大写的行（code-review item 3eb64c465f85）：
            # kv 正则仅接受小写键名，该形态既不被收编、也不落入下方孤立字段行
            # 告警分支（后者以 kv_match 命中为前提），被无痕跳过——status 大写
            # 时条目还会因「status 缺失」在 _admit_entry 被整条丢弃。与同文件
            # 其他损坏形态的「丢弃必留痕」纪律对齐，此处先行捕获供尾部留痕。
            # 行首与 kv 正则同步放宽允许缩进（code-review item 58fbd239468f）：
            # 缩进+大写键名的复合损坏形态否则仍两不命中、无痕漏网。
            _badkey_kv_match = (
                None if kv_match
                else re.match(r"^\s*-\s+([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", line)
            )
            # 兜底宽匹配：仅兜上方两正则均不命中的残余形似字段行（连字符后缺空白或冒号前含空白），丢弃留痕不收编
            _loose_kv_match = (
                None if kv_match or _badkey_kv_match
                else re.match(r"^\s*-\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", line)
            )
            if kv_match and current_name:
                # code-review item 58fbd239468f：缩进字段行的丢弃留痕——原形态
                # 下该行被静默跳过、字段（含 branch/run 锚点）丢失且无痕。已按
                # 正常字段收编，此处仅补 warning 显性化缩进来源（3fefbf41a659
                # 缩进标题行同款文案风格）。
                if line[0].isspace() and logger is not None:
                    logger.warning(
                        "state_machine",
                        f"识别到缩进的字段行 '- {kv_match.group(1)}: "
                        f"{kv_match.group(2).strip()}' —— 已按正常字段收编"
                        f"（原形态下该字段行被静默跳过，下个写者将把它从 "
                        f"STATE.md 移除），请人工核对缩进来源",
                    )
                key = kv_match.group(1)
                value = _unescape_state_value(kv_match.group(2).strip())

                # Type coercion
                if key in ("priority",):
                    try:
                        value = int(value)
                    except ValueError:
                        value = 999
                elif key == IMPL_RUN_BUDGET_OVERRIDE_FIELD:
                    # per-spec 预算覆盖：整数值显式转换（写入端恒 int 或 null；
                    # 非法值按 null 容错，闸门读侧以 clamp 兜底）
                    try:
                        value = int(value)
                    except ValueError:
                        value = None
                elif key == IMPL_TURN_CAP_OVERRIDE_FIELD:
                    # per-spec 轮数上限覆写（evo-add-impl-run-budget-sizing
                    # 1.2）：同 impl_run_budget_override 先例——不转则 STATE.md
                    # 往返后读回字符串 "1200"，消费点正整数判定会误判非法。
                    # 非法值按 null 容错，消费点（runner）再作正整数校验。
                    try:
                        value = int(value)
                    except ValueError:
                        value = None
                elif key == IMPL_WALLCLOCK_EXTENSION_OVERRIDE_FIELD:
                    # per-spec 墙钟续期预算覆写（evo-add-impl-wallclock-budget-
                    # sizing 1.1）：同 impl_turn_cap_override 先例——不转则
                    # STATE.md 往返后读回字符串 "4"，消费点正整数判定会误判
                    # 非法。非法值按 null 容错，消费点（runner）再作正整数校验。
                    try:
                        value = int(value)
                    except ValueError:
                        value = None
                elif key == "_verify_parallel_override":
                    # 降档并行度覆盖（add-verify-parallel-backoff）：契约
                    # int|None（evo-fix-verify-parallel-override-type 2.1）。
                    # 与 impl_run_budget_override 先例同款 int 归一，null 兼容
                    # （None=复位语义，原 null 清单成员迁入本分支）。存量
                    # STATE.md 的 'False' 坏写（布尔归一清单不含本字段，布尔
                    # 值曾整段字符串化落盘）首读即清洗为 None——复位语义，
                    # 读端沿用配置并行度且不再触发解析降档告警；其余不可解析
                    # 形状同样容错为 None（写侧 _apply_updates_entry 已拒布尔/
                    # 字符串，此处仅兜历史残留与锁外内存写）。
                    if value.lower() in ("null", "none", ""):
                        value = None
                    else:
                        try:
                            value = int(value)
                        except ValueError:
                            value = None
                elif key == "depends_on":
                    # depends_on 形态归一（单源 _normalize_depends_on，读侧
                    # 入口）：规范形态为逗号分隔 SPEC 名字符串。列表形态
                    # （['A']）原样透传会被 PMEngine._dependencies_satisfied
                    # 的 str().split(",") 解析成带引号方括号的脏名（单元素
                    # 列表无逗号可拆）→ 查无此 SPEC → 派发门 fail-closed
                    # 永判「依赖未满足」（2026-11-03 事故）。null 语义一并
                    # 由助手承接（下方可空清单的 depends_on 登记随之迁出，
                    # _verify_parallel_override 迁出先例同款）。
                    value = _normalize_depends_on(value)
                elif key in (
                    FROZEN_FIELD,
                    "_recovery_resume",
                    "_cancelled_hold",
                    FROZEN_HOLD_FIELD,  # add-freeze-stop-inflight-agents D3
                    "_repair_awaiting_remerge",
                    "_judge_cap_frozen",
                    # evo-judge-rerun-cap-repair-exempt 1.1：修复推进豁免
                    # 待消费旗标——False 不转会读回字符串 "False" 为 truthy，
                    # 派发门消费点会把已消费的豁免误判为恒在位（借死额度
                    # 反复放行，同 _judge_cap_frozen 先例）。
                    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD,
                    # fix-env-exemption-exit-reachability D3：inconclusive 重验
                    # 旗标（judge 预算隔离分流判据）——False 不转会被误判为
                    # 恒在重验轮（judge 派发持续分流进独立计数器，生命周期
                    # 账永不累计）。
                    "_in_inconclusive_reverify",
                    # evo-merge-back-spec-dir-inflight-guard D2：merge-only 重试
                    # 顺延标记——False 不转会被误判为恒顺延（_defer_merge_back
                    # 读回字符串 "False" 为 truthy）。
                    "_merge_retry_pending",
                    # evo-add-wip-defer-merge-retry-consumer 1.2：WIP 重叠闸门
                    # 阻断的延迟合回等待标志——False 不转会 STATE.md 往返后
                    # 读回字符串 "False" 为 truthy，周期消费者会把已清账条目
                    # 误判为仍带标志（同 _merge_retry_pending 先例）。
                    "_wip_gate_deferred",
                    # code-review item 7920884822f1：token 预算告警幂等标志——
                    # dashboard raise_budget 复位写 False，不转会 STATE.md
                    # 往返后读回字符串 "False" 为 truthy，复位动作失效、
                    # 预算翻倍后告警仍永久静默（消费侧 token_budget 以
                    # bool(entry.get(...)) 读幂等标志，同 _merge_retry_pending
                    # 先例）。
                    "_token_warn_80",
                    "_token_alert_100",
                    # evo-fix-env-exemption-gate-conflict-… 2.2：场景修订待重验
                    # 旗标——False 不转会读回 "False" 为 truthy，升级停车入口
                    # 会把已消费的修订 re-entry 误判为仍在待重验（无限追加
                    # 重验轮）。
                    SCENARIO_REVISION_PENDING_FIELD,
                    # fix-scheduled-reverify-survive-restart D1：排程重验等待态
                    # 标记——False 不转会读回 "False" 为 truthy，恢复路径会把
                    # 已收口/无排程的 testing 态误判为排程等待中（永久跳过
                    # 孤儿态重置，testing 悬挂）。
                    REVERIFY_PENDING_FIELD,
                ):
                    # 布尔字段显式转换：字符串 "False" 也是 truthy，不转会把
                    # 解冻后的 spec 永久误判为冻结（fix-restart-dual-dispatch S4）；
                    # _recovery_resume（interrupt-recovery-preserve）同型处理。
                    # _cancelled_hold（fix-cancel-holdstate-recovery D1）：取消保持
                    # 标记随 STATE.md 往返，False 不转会被误判为保持态。
                    # _frozen_hold（add-freeze-stop-inflight-agents D3）：冻结终止
                    # 保持标记与 _cancelled_hold 并列，False 不转会把解冻后无冻结终止
                    # 的 spec 永久误判为冻结保持态（解冻后续做判定失效）。
                    # _repair_awaiting_remerge（fix-recovery-branch-anchor D3）：
                    # 「待 re-merge-back」标记，False 不转会被误判为恒待合并。
                    # _judge_cap_frozen（judge-rerun-stability R1）：judge 重跑
                    # hard cap 冻结标记，False 不转会被误判为恒冻结。
                    value = value.lower() in ("true", "1", "yes")
                elif key in (
                    "implementer_run",
                    "tester_run",
                    "branch",
                    "error",
                    # depends_on 已迁出本清单（上方 _normalize_depends_on
                    # 归一分支，2026-11-03 列表形态派发卡死事故）——null 语义
                    # 由助手承接（None/"null"/空串 → None），serialize 写
                    # 格式不变（仍写 null，56f1aefd2823 契约保持）。
                    "total_duration",
                    START_AFTER_FIELD,
                    FROZEN_UNTIL_FIELD,
                    # _verify_parallel_override 已迁出本清单（上方 int|None 归一
                    # 分支，evo-fix-verify-parallel-override-type 2.1）。
                    "reviewer_run",
                    "_repair_base_tip",
                    "_repair_merge_error",
                    # evo-merge-back-spec-dir-inflight-guard D2：顺延窗口起点
                    # （epoch 秒）可空——None 经 serialize 写 null、解析回退 None，
                    # 否则 "null" 字符串被 float() 吃掉整条顺延记账。
                    "_merge_retry_first_at",
                    # 同因重派熔断（fix-redispatch-loop-governance D3.2）：归因指纹
                    # 可空字段——None 经 serialize 写 null、解析回退 None（否则
                    # 「null」字符串会被 prev_fp == fp 比较吞掉，跨重启熔断失效）。
                    "_redispatch_cause_fp",
                    # 合并熔断指纹（recover_interrupted/remerge 收口四处把
                    # _merge_fp 置 None）——None 经 serialize 写 null、解析回退
                    # None（否则读回 "null" 字符串是 truthy，会被误当真实指纹
                    # 参与比较与 merge_streak 告警文案，与 _redispatch_cause_fp
                    # 同型登记）。
                    "_merge_fp",
                ):
                    if value.lower() in ("null", "none", ""):
                        value = None
                elif key in _NUMERIC_INTERNAL_FIELDS:
                    # 数值型内部字段 int 强转（code-review item 491ff5b02dfd）：
                    # 登记表内计数器字段进程内恒 int、serialize 落盘为数字
                    # 文本，兜底归一分支（仅 True/False/None 三形态）不覆盖
                    # 数字文本——往返后读回 str，防线此前完全靠各消费点自觉
                    # int()。仅对整数字面量强转；非整数字面量（如 "2.5" 等
                    # 损坏形态）原样透传——读点自有损坏处置契约（如
                    # _impl_run_budget_used 按 0 兜底但 WARNING 留痕含原值，
                    # item 5f0dd66580bc）依赖看到原值，parse 层静默归 0 会让
                    # 该留痕永不触发（定向重试轮
                    # test_impl_run_budget_used_corrupt_field_warns_and_falls_back
                    # 收敛）；已登记键由上方显式清单优先处理，行为不变。
                    if isinstance(value, str) and _INT_FIELD_VALUE_RE.fullmatch(value):
                        value = int(value)
                elif key.startswith("_"):
                    # 未登记内部键的值形态兜底归一（code-review 955a2e122b01）：
                    # 布尔/可空键清单靠人工登记，新增 _ 前缀内部字段漏登时，
                    # serialize 把 True/False/None 写成 "True"/"False"/"null"，
                    # 本处原样透传即类型漂移（字符串 "False" 为 truthy——上方
                    # 清单内每个键的注释各记录一次同型事故）。此处按值形态做
                    # 「新增字段漏登记」的模式性防线：仅整串精确匹配，已登记
                    # 键由上方显式清单优先处理、行为不变。值域已核查：现存未
                    # 登记 _ 键仅 _family_waiver 写字面串 "true"（admin_monitor
                    # _apply_family_waiver），其唯一消费判真口径
                    # （family._waiver_flag_set：str(value).lower()）类型无关，
                    # 归一为 True 不改判真结果，无回归。
                    if value in ("True", "true"):
                        value = True
                    elif value in ("False", "false"):
                        value = False
                    elif value in ("None", "null"):
                        value = None

                current_entry[key] = value
            elif kv_match and logger is not None:
                # code-review item 0f36bcac7932：首个标题行之前的孤立字段行
                # （标题行被截断/手工编辑损坏后的孤儿字段）因 current_name 为空
                # 被静默跳过——与 _admit_entry（685210d97ff8）及仅标题行条目
                # （4aa82fdfc368）的「丢弃必留痕」显性化纪律同理，下个写者按
                # 「锁内读全部→改→全量回写」落盘时会把该字段行从文件整体抹除，
                # 此处把丢弃显性化为 warning、不改变丢弃行为；logger=None
                # （脚本/测试直调）自然静默。
                logger.warning(
                    "state_machine",
                    f"跳过首个标题行之前的孤立字段行 '- {kv_match.group(1)}: "
                    f"{kv_match.group(2).strip()}' —— 下个写者将把它从 STATE.md 移除",
                )
            elif _badkey_kv_match and logger is not None:
                # code-review item 3eb64c465f85：键名含大写的字段行（如手工
                # 编辑写出的 "- Status: ready"）被 kv 正则拒绝——不被收编，
                # status 大写时条目还会因「status 缺失」在 _admit_entry 被整条
                # 丢弃，且上方孤立字段行告警分支以 kv_match 命中为前提对此
                # 不告警，丢弃无痕。与同文件其他损坏形态同纪律补丢弃留痕
                # warning，不改变丢弃行为；logger=None（脚本/测试直调）自然
                # 静默。
                logger.warning(
                    "state_machine",
                    f"跳过键名不合规范（含大写）的字段行 "
                    f"'- {_badkey_kv_match.group(1)}: "
                    f"{_badkey_kv_match.group(2).strip()}' —— 未被收编，"
                    f"下个写者将把它从 STATE.md 移除",
                )
            elif _loose_kv_match and logger is not None:
                logger.warning(
                    "state_machine",
                    f"跳过形似字段行的损坏行 '{line.strip()}'（连字符后缺空白"
                    f"或冒号前含空白，未被收编）—— 下个写者将把它从 "
                    f"STATE.md 移除，请人工核对 STATE.md",
                )

        # Don't forget the last entry
        if current_name and current_entry:
            StateParser._admit_entry(current_name, current_entry, specs, logger)
        elif current_name and logger is not None:
            # code-review item 4aa82fdfc368：同上，仅标题行的末尾条目丢弃前留痕
            logger.warning(
                "state_machine",
                f"跳过无可解析字段行的条目 '{current_name}'（仅标题行）—— "
                f"下个写者将把它从 STATE.md 移除",
            )

        # code-review 7fee9ffc5435：未闭合的 HTML 注释（有 <!-- 无 -->）使文件
        # 尾部整体被当作注释跳过，其后全部 ### 条目（含 branch/run 锚点与预算
        # 计数）不进入解析结果——与 _admit_entry 的丢弃留痕纪律同型（下个写者
        # 「锁内读全部→改→全量回写」会把它们物理删除且无痕）。此处把该形态
        # 显性化为 warning，不改变丢弃行为；logger=None（脚本/测试直调）自然静默。
        if in_comment and logger is not None:
            logger.warning(
                "state_machine",
                "STATE.md 存在未闭合的 HTML 注释（有 <!-- 无 -->），文件尾部内容被"
                "整体视为注释跳过——其中的 ### 条目未进入解析结果，下个写者将把它们"
                "从 STATE.md 移除，请人工核对未闭合注释位置",
            )

        return specs

    # serialize 固定字段表（顺序即落盘字段序）。成员判定共用 SERIALIZED_FIELD_SET
    # （code-review 94803b70af42）：写侧（_apply_updates_entry 的白名单外键
    # 显性化告警）与读侧口径以此单源，避免第二份漂移白名单。固定表之外的键中
    # 仅下划线前缀内部字段会被 serialize 透传，其余普通命名键在全量回写时
    # 被丢弃——写侧据此显性化（不改变丢弃行为）。
    SERIALIZED_FIELDS = [
        "status",
        "priority",
        "created",
        "updated",
        "implementer_run",
        "tester_run",
        "branch",
        "error",
        "depends_on",
        "total_duration",
        FROZEN_FIELD,
        START_AFTER_FIELD,
        FROZEN_UNTIL_FIELD,
        IMPL_RUN_BUDGET_OVERRIDE_FIELD,
        IMPL_TURN_CAP_OVERRIDE_FIELD,
        IMPL_WALLCLOCK_EXTENSION_OVERRIDE_FIELD,
        "reviewer_run",
    ]
    SERIALIZED_FIELD_SET = frozenset(SERIALIZED_FIELDS)

    @staticmethod
    def serialize(specs: Dict[str, dict]) -> str:
        """Serialize spec entries back into STATE.md format."""
        lines = [
            "# Fenix Project State",
            "# ====================",
            "# Auto-generated by Fenix Harness. Records all SPECs and their current status.",
            f"# Last updated: {datetime.now(timezone.utc).isoformat()}",
            "",
            "## Specs",
            "",
        ]

        # Sort by priority then created time（与查询序共用 _spec_sort_key 同口径，
        # code-review item aa6777dff877）
        sorted_specs = sorted(specs.items(), key=_spec_sort_key)

        for name, entry in sorted_specs:
            # 条目名单行化与字段值同纪律（code-review item dfd3b091fbb0）：
            # 裸换行会让续行脱离条目结构；解析侧 header 经 _unescape_state_value
            # 逆变换，转义后可无损往返。
            lines.append(f"### {_escape_state_value(name)}")
            for key in StateParser.SERIALIZED_FIELDS:
                val = entry.get(key, "null")
                if val is None:
                    val = "null"
                lines.append(f"- {key}: {_escape_state_value(val)}")
            # 追加内部状态字段（_ 前缀，如 _retry_count/_merge_fp/_merge_streak），
            # 使其跨 daemon 重启持久化（fix-fenix-token-waste：熔断计数依赖它）
            for key, val in entry.items():
                if key.startswith("_"):
                    # None 兜底与 list/dict/tuple 的 JSON 化归一口径单源在
                    # _normalize_state_field_value（与归档清单渲染同源引用，
                    # code-review item 273076531a83）。
                    lines.append(
                        f"- {key}: "
                        f"{_escape_state_value(_normalize_state_field_value(val))}"
                    )
            lines.append("")

        return "\n".join(lines)


# ── State Machine ───────────────────────────────────────────────────


class _NullLogger:
    """静默日志器：logger 为 None 时兜底，避免各方法无条件调用 self.logger 崩溃。

    适用于脚本直接构造 StateMachine（如 spec 流程）且不需要日志的场景。
    凡**会写 STATE.md 的生产构造点** MUST NOT 落到本兜底（会形成无日志的静默
    写入路径）——dashboard 侧的跨进程写入者经 ``project_state_logger`` 注入
    真实 logger（fix-state-atomicity-and-selfheal-restart D2/1.3）。
    """

    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


# ── 跨进程写入者的真实日志器（fix-state-atomicity-and-selfheal-restart 1.3）──

_STATE_LOGGER_CACHE: Dict[str, object] = {}
_STATE_LOGGER_CACHE_LOCK = threading.Lock()


def project_state_logger(project_root):
    """构造（并按项目根复用）指向 ``<project_root>/.fenix/logs`` 的真实日志器。

    ``StateMachine.__init__`` 在 ``logger=None`` 时兜底 ``_NullLogger``，使写入
    完全静默。dashboard 是**独立进程**的 STATE.md 写入者，此前三处构造点均以无
    logger 形态构造（design D2），正是 2026-09-21「``updated`` 已变但
    fenix-harness.log 无 "Updated SPEC" 记录」的成因。本 helper 让这些构造点注入与
    daemon 同源的 ``core.logger.Logger``（JSON 行落
    ``.fenix/logs/fenix-harness.log``，即 dashboard 的日志观测通道）。

    按项目根缓存实例：``core.logger.Logger.__init__`` 会把全局 "fenixd" 根
    日志器的 handler 重绑为最后构造实例的 handler（logger.py 的 last-wins 已知
    局限：仅 removeHandler 不 close，前一实例经自身 ``_handler`` 直写不受影响，
    code-review item 3617b2ee430b）；缓存后每个项目只构造一次（多项目部署下
    不再互相翻转全局 handler）。

    Args:
        project_root: 目标项目根（STATE.md 所在 ``.fenix/`` 的父目录）。

    Returns: 具备 ``debug/info/warning/error(component, message, context=None)``
        接口的日志器实例。
    """
    key = str(Path(project_root).resolve())
    with _STATE_LOGGER_CACHE_LOCK:
        cached = _STATE_LOGGER_CACHE.get(key)
        if cached is not None:
            return cached
        # 构造收进锁内（code-review item 0103e1c748ec）：锁外 check-then-build
        # 的窗口里并发首构同项目会各构造一次——输者实例被丢弃、全局根日志器
        # handler 额外多翻转一次（last-wins），双检消除该竞态窗口。
        from core.logger import Logger  # 延迟 import：仅跨进程写入点需要

        built = Logger(Path(project_root) / ".fenix" / "logs")
        _STATE_LOGGER_CACHE[key] = built
        return built


class StateMachine:
    """
    Manages the lifecycle state machine for all SPECs.
    Provides atomic read/write access to STATE.md.
    """

    def __init__(self, state_path: Path, logger=None):
        self.state_path = Path(state_path)
        # logger 允许为 None（脚本场景）：兜底为静默日志器，保证 add_spec/transition 等
        # 方法内无条件 self.logger.* 调用不崩溃
        self.logger = logger if logger is not None else _NullLogger()
        # 跨进程写锁单源（code-review item 59f2136ef670）：全部加锁点统一引用
        # 本属性。旧实现误指向 STATE.md.lock（从未被使用），真实加锁文件是
        # .STATE.md.lock——两套路径并存会诱导后续维护者据 _lockfile 协调而锁形
        # 同虚设。
        self._lockfile = self.state_path.parent / ".STATE.md.lock"
        # 归档清单路径（add-archive-state-migration D1）：与 STATE.md 同级
        # （.fenix/STATE.archive.md），迁出原语与清单小节移除共用同一把
        # .STATE.md.lock 串行化两文件的写序。
        self._archive_path = self.state_path.parent / ARCHIVE_MANIFEST_FILENAME
        # 状态文件与 .STATE.md.lock 均在 state_path.parent 下打开；状态文件迁入
        # .fenix/ 后父目录不再恒存在（项目根），构造时确保之（新项目首写路径）
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

    # ── Read / Write ───────────────────────────────────────────────

    def read_all(self, *, fail_on_tear: bool = False) -> Dict[str, dict]:
        """Read all SPEC entries from STATE.md.

        ``fail_on_tear``（code-review b8c063c7e5bc）：True 时空读撕窗重试
        耗尽上抛 ``StateReadTearError``——写路径专用（_mutate_locked 与各
        锁内写原语，e9ae04f7abee 扩面），拒绝以空快照全量回写抹掉其余条目
        或把真实条目误判为 SPEC 缺失；缺省 False 维持扫描类读者
        「返回 {} 跳过本轮」的既有降级。

        防御层（fix-dispatch-orphan D3）：解析结果必须被规范化为
        ``{name: dict}``。若解析产物混入非 dict 条目（并发撕裂写入、
        外部工具改写 STATE.md、或未来解析路径回归），跳过该条目并记
        warning，绝不使其进入返回值——否则下游 ``entry.get("status")``
        会抛 ``AttributeError``/``TypeError``（事故家族
        ``string indices must be integers``），整轮 full_scan 静默中止。
        """
        raw = StateParser.parse(
            self.state_path, self.logger, raise_on_tear_exhausted=fail_on_tear
        )
        return self._normalize_entries(raw)

    def _normalize_entries(self, raw: Dict[str, dict]) -> Dict[str, dict]:
        """过滤非 dict 条目，保证返回值的每个条目都是 dict。

        不修改合法条目的任何字段，仅把非法条目（字符串/列表/None 等）
        剔除并记日志。返回新 dict，不改动入参。
        """
        normalized: Dict[str, dict] = {}
        for name, entry in raw.items():
            if isinstance(entry, dict):
                normalized[name] = entry
                continue
            # 非法条目：不得进入返回值，记 warning（self.logger 由 __init__
            # 兜底保证非 None，logger=None 的脚本场景自然静默）。
            self.logger.warning(
                "state_machine",
                f"跳过非法条目 '{name}'：期望 dict，实际为 "
                f"{type(entry).__name__}，已忽略以防扫描崩溃",
            )
        return normalized

    def read_one(self, spec_name: str) -> Optional[dict]:
        """Read a single SPEC entry."""
        all_specs = self.read_all()
        return all_specs.get(spec_name)

    def write_all(self, specs: Dict[str, dict]):
        """Atomically write all SPEC entries to STATE.md with file locking.

        Thread-safe: each call uses a unique temp file (pid + tid + counter),
        and the final STATE.md write is serialized by flock on a lock file.
        """
        # Serialize the final rename via flock on a dedicated lock file.
        # 注意：调用方若已持有该锁（如 _bump_counter），必须走 _write_all_locked，
        # 否则同进程二次 flock 会自阻塞死锁。
        lock_path = self._lockfile
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                self._write_all_locked(specs)
            finally:
                flock_release(lock_f)

    def _write_all_locked(self, specs: Dict[str, dict]):
        """write_all 的锁内实现（temp 写盘 + rename），不加锁。

        供已持有 .STATE.md.lock 的调用方（_bump_counter）复用；write_all 是
        本方法 + flock 的组合。flock 按打开文件描述符生效，同进程对同一文件
        的第二个 fd 再 flock 会阻塞，故锁内不得再走 write_all。
        """
        content = StateParser.serialize(specs)
        self._atomic_write_text(self.state_path, content)

    # ── 锁内原子读改写范式（fix-state-atomicity-and-selfheal-restart D1）──

    def _mutate_locked(self, mutate):
        """在 ``.STATE.md.lock`` 的 ``flock(LOCK_EX)`` 内执行「读 → 改 → 写」。

        ``mutate(specs)`` 在持锁期间被调用，MUST 返回 ``(result, changed)``；
        ``changed`` 为真时经 ``_write_all_locked`` 落盘，否则只读不写。

        收紧的正是丢失更新窗口：改动前 ``update_spec`` / ``add_spec`` /
        ``remove_spec`` 的 ``read_all()`` 与 ``write_all()`` 分处锁外锁内，
        并发写者（daemon 多 worker 线程 + dashboard 独立进程）各自持陈旧快照
        整体回写，后写者覆盖先写者（2026-09-21 事故：评审 run 写入的
        ``reviewer_run`` 被更早快照覆盖回 ``null``，评审结果永不消费）。收进
        同一把锁后读到的永远是上一写入者提交后的最新态——与 ``_bump_counter``
        同范式（该路径已在 fix-budget-counting-semantics D2 验证）。

        锁内 MUST 只调 ``_write_all_locked``：``write_all`` 会对同一文件再取
        一次 flock，同进程二次 flock 自阻塞（见 ``_write_all_locked`` 注释）。

        锁内读取走 ``read_all(fail_on_tear=True)``（code-review b8c063c7e5bc）：
        空读撕窗重试耗尽即上抛 ``StateReadTearError`` 整体放弃本写（锁由
        finally 释放、不落盘）——避免以空快照全量回写抹掉其余条目（与
        fenix-ignore:164c26159833 读失败 fail-loud 同口径）。

        Returns: ``mutate`` 返回的 ``result``（类型由调用方约定）。
        """
        lock_path = self._lockfile
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                specs = self.read_all(fail_on_tear=True)
                result, changed = mutate(specs)
                if changed:
                    self._write_all_locked(specs)
                return result
            finally:
                flock_release(lock_f)

    def _anchor_recheck_locked(self, specs: Dict[str, dict], spec_name: str,
                               snapshot: Optional[dict],
                               anchor_fields) -> tuple:
        """锁内锚点复核共享 helper（code-review 6e8fb8190679）。

        「锁内以最新条目处理 branch/implementer_run 等快照锚点、不一致时经
        ``anchor_recheck`` 带出锁外告警」的 ``_mutate`` 闭包模式此前在
        freeze_spec（锁内取最新值透传）、unfreeze_spec、_recovery_remerge_pending、
        _recovery_preserve_spec（后三处复核锁外快照，失败策略各异：放弃锚点
        回写继续解冻 / 放弃锚点回写保留推进 / 整体放弃本写）四处各持一份实现，
        新增锚点字段或调整比较口径须四处人工同步。本 helper 收敛「取最新条目 +
        锚点字段逐项比较」这一公共口径为单源；差异化的失败策略留在各调用方
        分支。

        Args:
            specs: ``_mutate_locked`` 锁内回调拿到的最新条目表。
            spec_name: 目标条目名。
            snapshot: 锁外快照 entry；None 表示无快照可比（freeze_spec 锁内
                取值形态），matched 恒 True。
            anchor_fields: 参与比较的锚点字段集。

        Returns: ``(fresh, matched)``：fresh 为最新条目（SPEC 缺失时空 dict，
            该缺失形态由调用方据其落「SPEC 并发删除」出口，见
            _recovery_remerge_pending / _recovery_preserve_spec）；matched 为
            锚点字段集内快照与最新值是否全部一致。

        锁语义：MUST 在 ``.STATE.md.lock`` 的锁内被调用（本方法不取锁、不落
        盘、无 I/O，持锁窗口不含日志）。
        """
        fresh = specs.get(spec_name) or {}
        if snapshot is None:
            return fresh, True
        matched = all(
            fresh.get(field) == snapshot.get(field) for field in anchor_fields
        )
        return fresh, matched

    def _recovery_recheck_locked(self, entry: dict,
                                 snapshot_status: Optional[str] = None, *,
                                 include_cancelled_hold: bool = True) -> tuple:
        """恢复写锁内并发复查守卫共享 helper（code-review cbeed5658d6d）。

        「锁内以最新条目复查 frozen / _cancelled_hold / 快照 status 一致性，
        任一命中即整体放弃本写、原因记入 skip dict 带出锁外按类 WARNING」
        的守卫骨架此前在 _recovery_update_spec、_recovery_freeze_precheck、
        recover_interrupted 超限冻结的写侧 guard 闭包、_recovery_remerge_pending
        （成功收口段）、_recovery_preserve_spec 五处各持一份（remerge 失败
        清除段为 frozen 单项变体）；历史上每新增一类并发出口（如取消保持
        复查 code-review 73cc6d5997d4）都要多点同步落笔，漏一处即该出口在
        某恢复路径上被恢复写覆盖。仿 _anchor_recheck_locked（6e8fb8190679）
        收敛「复查判定」这一公共口径为单源；差异化的失败策略（missing
        放行/记账/静默放弃、整体放弃/仅放弃锚点回写）与 WARNING 文案留在
        各调用方分支。

        三项复查机制（与各调用方 docstring 同源）：
        - frozen（f9a26038d5ae）：恢复窗口内被人工冻结的条目 status 已是
          blocked、不在中断态，恢复/冻结写整体放弃，冻结 error 不被恢复
          文案覆盖。
        - _cancelled_hold（73cc6d5997d4）：人工取消保持写 _cancelled_hold=True
          时有意不改 status（status/error/run 字段原样保留），status 复查
          拦不住这种并发写；携带 status 的恢复写照常应用会把标记清回 False
          并推进状态，故标记在场即整体放弃本写。
        - 快照 status（540f478356de / 839bf357c20b）：窗口内已被并发推进出
          快照中断态的 spec 不再是恢复/冻结目标，最新 status ≠ 快照值即
          整体放弃（并发推进不被覆盖回恢复态）。

        Args:
            entry: ``_mutate_locked`` 锁内回调拿到的最新条目；空条目（SPEC
                缺失形态）恒放行——缺失出口策略各异（skip 记账 / 放行 /
                anchor_recheck 记录），由各调用方自行落。
            snapshot_status: 锁外快照 status；None 表示本写不参与快照 status
                一致性复查（收口/标记清除写等不带快照 status 口径的形态）。
            include_cancelled_hold: 是否参与取消保持复查；既有口径未参与该
                复查的形态（remerge 失败清除段）传 False 保持行为不变。

        Returns: ``(allow, skip)``：allow 为复查是否放行本写；skip 仅在拒绝
            时非空，键名与既有出口一致（"frozen" / "cancelled_hold" /
            "status_drift"，后者值为 (snapshot_status, 最新 status) 元组），
            调用方原样并入自身 skip dict（锁外按类 WARNING 分支与文案不变）。

        锁语义：MUST 在 ``.STATE.md.lock`` 的锁内被调用（本方法不取锁、不落
        盘、无 I/O，持锁窗口不含日志）。
        """
        skip: dict = {}
        if not entry:
            return True, skip
        if entry.get(FROZEN_FIELD):
            skip["frozen"] = True
            return False, skip
        if include_cancelled_hold and entry.get("_cancelled_hold"):
            skip["cancelled_hold"] = True
            return False, skip
        if (snapshot_status is not None
                and entry.get("status") != snapshot_status):
            skip["status_drift"] = (snapshot_status, entry.get("status"))
            return False, skip
        return True, skip

    # ── 预算计数原子原语（fix-budget-counting-semantics D2）──────────

    def _bump_counter(self, spec_name: str, field: str, delta: int) -> int:
        """文件锁内原子读改写计数器字段并回读校验。

        消除「读 STATE → 改 → 写回」非原子序列在并发（恢复扫描 × 派发）下
        丢失增量的竞态（interaction-contract 复盘：used=2/4 连续出现两次）。
        锁内完成 读→改→写→回读校验；回读不匹配时重试一次并记审计日志
        （防御分支：回读在锁临界区内、serialize→parse 往返恒等，当前实现下
        实际不可达，丢失更新防护来自锁本身）。
        结果下限 0（delta=-1 时不会把计数打成负数）。

        单字段薄封装（code-review 9b32a0d20a16）：本方法与 ``bump_counters``
        的锁内流程逐行同型（读→逐字段钳零改写→落盘→回读校验→不匹配重试
        一次→SPEC-not-found 带出锁外告警），此前各持一份约 50 行实现，回读
        校验口径、重试次数、下限钳零等语义调整须双点同步、漏改一侧即行为
        漂移（同 ``_refund_run_once`` 的收敛理由）。收敛为委托
        ``bump_counters`` 单字段 dict，语义单点维护：返回值取返回 dict 中的
        单值，四个出口（匹配→新值 / SPEC 缺失→0 / CAS 复核基线已变→磁盘现值 /
        重试后仍不匹配→磁盘值）
        与旧实现逐一等价；verify 不匹配与 SPEC-not-found 两处告警改由
        ``bump_counters`` 输出，触发条件/级别/次数不变，仅字段标签渲染为
        单元素列表（``bump ['<field>'] …``）。

        Returns: 最终生效值；spec 不存在时记 warning 并返回 0。
        """
        return self.bump_counters(spec_name, {field: delta})[field]

    def bump_counters(self, spec_name: str, deltas: Dict[str, int]) -> Dict[str, int]:
        """多字段计数器锁内原子读改写（``_bump_counter`` 的多字段版）。

        同一临界区内同时递增多个计数器字段——分次单字段 bump 会在两次加锁
        之间暴露窗口（他写者夹在中间写入，读者看到半新态）；fastlane 车道
        熔断计数递增也走本原语保持计数路径单一范式。code-review item
        96cd9f5a32d2 单一写点约定：fastlane 失败只递增车道私有
        ``_fastlane_fail_streak``；``_verify_fail_rounds``（验证轮预算）由
        回落整轮路径 family._do_spec_bug_found 单点递增，不在此同点双记。
        与 ``_bump_counter`` 同范式：锁内 读→改→写→回读校验；不匹配重试一次
        属防御分支——回读在同一把 ``.STATE.md.lock`` 的临界区内执行、计数器值
        serialize→parse 往返恒等，当前实现下 verify == new_values 恒成立，
        该分支（含 mismatch 告警）实际不可达，真正的丢失更新防护来自锁本身。
        重试为 CAS 语义（code-review item 1e0547fd361d）：重试前以首次应用前
        的磁盘基线复核——基线未变（首次写入被并发覆盖丢失）才重加 delta；
        基线已变（首次增量可能已并入其中）则不重加，以磁盘现值收敛返回，
        避免同一逻辑增量被累计两次（预算计数系统性偏大）。
        各字段结果下限 0（负 delta 不会把计数打成负数）。

        Returns: ``{field: 最终生效值}``；spec 不存在时记 warning 并返回全 0。
        """
        lock_path = self._lockfile
        verify: Dict[str, int] = {field: 0 for field in deltas}
        baseline: Dict[str, int] = {}
        missing = False
        cas_converged = False
        for attempt in (1, 2):
            new_values: Dict[str, int] = {}
            with open(lock_path, "w") as lock_f:
                flock_exclusive(lock_f)
                try:
                    # fail_on_tear（code-review e9ae04f7abee，与 _mutate_locked
                    # 同口径）：空读撕窗耗尽上抛 StateReadTearError 整体放弃
                    # 本写，不以空快照把真实条目判为 SPEC 缺失而静默丢增量
                    # （调用方均有既有非阻断降级）。
                    specs = self.read_all(fail_on_tear=True)
                    if spec_name not in specs:
                        # 锁内不落日志（持锁窗口不含 I/O），告警带出锁外再记
                        missing = True
                        break
                    entry = specs[spec_name]
                    current_values: Dict[str, int] = {}
                    for field in deltas:
                        try:
                            current_values[field] = int(entry.get(field, 0) or 0)
                        except (TypeError, ValueError):
                            current_values[field] = 0
                    if attempt == 1:
                        # CAS 基线：首次应用前的磁盘现值，供重试前复核
                        # 「期望值未变才重加 delta」
                        baseline = current_values
                    elif current_values != baseline:
                        # 期望基线已变（code-review item 1e0547fd361d）：他写者
                        # 在窗口内动过这些字段，我方首次增量是否已并入无从判定
                        # ——MUST NOT 无条件重加 delta（若首次增量已在其中，
                        # 同一逻辑增量会被累计两次，预算计数系统性偏大）。以
                        # 磁盘现值为准收敛返回（与重试耗尽出口「以落盘为准」
                        # 同口径）。
                        verify = current_values
                        cas_converged = True
                        break
                    for field, delta in deltas.items():
                        new_values[field] = max(0, current_values[field] + delta)
                        entry[field] = new_values[field]
                    entry["updated"] = datetime.now(timezone.utc).isoformat()
                    self._write_all_locked(specs)
                    # 回读校验：防御性断言，防 serialize/parse 往返失真与未来
                    # 锁结构调整。回读发生在同一把 .STATE.md.lock 的
                    # LOCK_EX..LOCK_UN 临界区内（其他写者含 dashboard 跨进程
                    # 均被本锁串行化，无法在写盘与回读之间插入），且计数器值
                    # 经 serialize→parse 的 int→字符串→int 往返恒等，故
                    # verify == new_values 恒成立——下方 mismatch 告警与第二次
                    # attempt（CAS 基线复核）实际不可达；真正的丢失更新防护
                    # 来自本把锁，而非这次回读。
                    verify = {
                        field: int((self.read_all().get(spec_name) or {}).get(field, 0) or 0)
                        for field in deltas
                    }
                finally:
                    flock_release(lock_f)
            # [fenix-ignore:48c4c7c0e6c6] 非缺陷：SPEC 缺失与 CAS 收敛两出口在置位后立即 break 出 for 循环（finally 先解锁再跳出），本行比较与下方「已重试」告警在这两条路径上不可达，不会产出「wrote {} 已重试」失实告警
            if verify == new_values:
                return new_values
            self.logger.warning(
                "state_machine",
                f"bump {sorted(deltas)} verify mismatch for '{spec_name}' "
                f"(attempt {attempt}): wrote {new_values}, read back {verify} — "
                f"并发写覆盖，已重试",
            )
        # SPEC-not-found 告警带出锁外再记（锁内不输出日志）
        if missing:
            self.logger.warning(
                "state_machine",
                f"bump {sorted(deltas)} failed: SPEC not found: {spec_name}",
            )
            return {field: 0 for field in deltas}
        if cas_converged:
            # CAS 复核结论带出锁外留痕（锁内不输出日志）
            self.logger.warning(
                "state_machine",
                f"bump {sorted(deltas)} CAS recheck for '{spec_name}': 期望基线 "
                f"已被并发改写（baseline={baseline}，磁盘现值={verify}）"
                f"——不重加 delta，以落盘现值收敛返回",
            )
            return verify
        # 重试后仍不匹配：返回磁盘实际值（以落盘为准），由调用方审计
        return verify

    def bump_recur_streak(self, spec_name: str, path: str) -> int:
        """声明修正复发计数原语：同路径延续 +1、换路径重置为 1（锁内原子）。

        same_path 判定（条目 ``_writeback_recur_path`` 与传入 path 比较）与
        递增应用同处一把 ``.STATE.md.lock`` 临界区（code-review item
        dc656c103648）：调用方此前「锁外 read_one 预读旧值 → 锁外算 delta →
        bump_counters 锁内应用」的形态，锁内原子只覆盖增量应用、不覆盖锁外
        delta 计算——与并发 ``_writeback_recur_reset``（绝对写 0/None）交错
        时，换路径分支按锁外旧值补差（delta = 1 - 旧值）可落
        ``max(0, 0 + (1 - 旧值)) = 0``（期望 1），本轮复发少计一次。本原语
        锁内现读现判：同路径 ``max(0, 旧值 + 1)``、换路径恒置 1，并把 path
        字段与 streak 同批写回（不再分写——旧形态路径字段经 update_spec
        二次写，写失败时 streak/path 短暂失配；同批写后两者原子一致）。

        Returns: 递增/重置后的 ``_writeback_recur_streak``；SPEC 不存在时
        记 warning 并返回 0（bump_counters 同口径，不抛异常）。
        """
        lock_path = self._lockfile
        result_streak = 0
        missing = False
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                specs = self.read_all(fail_on_tear=True)
                if spec_name not in specs:
                    # SPEC 缺失告警带出锁外再记（锁内不落日志）
                    missing = True
                else:
                    entry = specs[spec_name]
                    # STATE.md 行式存储读回值可能为任意字符串，裸 int() 遇
                    # 非数字文本抛 ValueError（code-review item
                    # 9a6271490cdd 同款回退）：异常按 0 计。
                    try:
                        current = int(entry.get(WRITEBACK_RECUR_STREAK_FIELD) or 0)
                    except (TypeError, ValueError):
                        current = 0
                    same_path = entry.get(WRITEBACK_RECUR_PATH_FIELD) == path
                    if same_path:
                        result_streak = max(0, current + 1)
                    else:
                        result_streak = 1
                        entry[WRITEBACK_RECUR_PATH_FIELD] = path
                    entry[WRITEBACK_RECUR_STREAK_FIELD] = result_streak
                    entry["updated"] = datetime.now(timezone.utc).isoformat()
                    self._write_all_locked(specs)
            finally:
                flock_release(lock_f)
        if missing:
            self.logger.warning(
                "state_machine",
                f"bump_recur_streak failed: SPEC not found: {spec_name}",
            )
        return result_streak

    def bump_impl_budget(self, spec_name: str, delta: int) -> int:
        """实现尝试预算计数原子增减（``_impl_run_budget_used``）。

        启动计数（delta=+1）与死亡豁免（delta=-1，下限 0）统一走本函数。

        Returns: 递增/回退后的使用次数（跨重启持久化）。
        """
        return self._bump_counter(spec_name, IMPL_RUN_BUDGET_USED_FIELD, delta)

    def set_impl_budget_used_if_unchanged(
        self,
        spec_name: str,
        used_value: int,
        observed_used: int,
        observed_run: str = "",
        check_run: bool = True,
    ) -> bool:
        """预算对账 used 改写的锁内条件写（CAS，code-review item 0cfbe1852825）。

        对账方（``_reconcile_impl_budget``）的守卫读（``implementer_run`` 快照
        + used 起点读）与 used 改写分处多次独立临界区：窗口内并发派发经
        ``bump_impl_budget(+1)`` 落下的启动计数会被陈旧 expected 盲写覆盖
        （丢失更新形态——新 run 计数永久丢失、spec 意外多获预算）。本原语把
        「复核 → 改写」收进单把 ``.STATE.md.lock`` 临界区（与 ``_bump_counter``
        / ``_refund_run_once`` 同范式）：used 与 ``implementer_run`` 均仍等于
        对账侧观测值才写入 ``used_value``——任一已变化（并发派发 bump、退款、
        锚点改写发生过）即不改写返回 False，调用方保守跳过本轮、待下一轮
        对账收敛。仅复核 run 锚不足以挡住 bump：派发的启动计数与锚点改写
        分处两个临界区，bump 先行落地时 run 锚尚未变化，故 used 一并入条件。

        ``check_run=False``（used 上调方向校正专用，item 2fcdfc8f4451）：跳过
        run 锚复核、仅 CAS used——上调的 ``used_value`` 出自 runs 产物计数
        扫描，该路径守卫读未观测 run 锚快照（无值可复核）；并发派发/退款
        的计数改写必先经同一把锁落在 used 上，used 复核已足以挡住覆盖丢失。

        锁内不落日志（持锁窗口不含 I/O），SPEC-not-found 告警带出锁外再记
        （同 ``_refund_run_once`` 约定）。

        Returns: True 表示复核通过且已落盘；False 表示条件失配或 spec 不存在
        （两种情况均未写任何字段）。
        """
        lock_path = self._lockfile
        missing = False
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                # fail_on_tear（code-review e9ae04f7abee）：撕窗耗尽上抛放弃
                # 本写，不以空快照把真实条目误判缺失而静默丢条件写。
                specs = self.read_all(fail_on_tear=True)
                if spec_name not in specs:
                    # 锁内不落日志（持锁窗口不含 I/O），告警带出锁外再记
                    missing = True
                else:
                    entry = specs[spec_name]
                    current_run = str(entry.get("implementer_run") or "")
                    try:
                        current_used = int(
                            entry.get(IMPL_RUN_BUDGET_USED_FIELD, 0) or 0
                        )
                    except (TypeError, ValueError):
                        current_used = 0
                    if current_used != observed_used or (
                        check_run and current_run != observed_run
                    ):
                        return False
                    entry[IMPL_RUN_BUDGET_USED_FIELD] = used_value
                    entry["updated"] = datetime.now(timezone.utc).isoformat()
                    self._write_all_locked(specs)
                    return True
            finally:
                flock_release(lock_f)
        # SPEC-not-found 告警带出锁外再记（持锁窗口不含 I/O）
        self.logger.warning(
            "state_machine",
            f"set impl budget used (guarded) failed: SPEC not found: {spec_name}",
        )
        return False

    def refund_impl_budget_once(self, spec_name: str, anchor: str) -> tuple:
        """infra 预算退款的锁内原子「查锚点 → 退款 → 记锚点」（item 40f7a931dc4c）。

        旧路径 ``read_one`` 查锚 → ``bump_impl_budget(-1)`` → ``update_spec``
        记锚三步分持多把锁：同一 run 的并发 infra 判定都读不到锚点、各自
        退款一次（丢失更新形态）。本方法把三步收进单把 ``.STATE.md.lock``
        临界区（与 _bump_counter 同范式）：锚点已登记 → 幂等跳过不退款；
        未登记的非空锚点 → 退款并追加锚点一次完成。空锚点只退款、不登记，
        幂等不保证——由调用方保证单轮单次（契约见
        ``_exempt_infra_run_budget``：无锚点时仍退款）。

        Returns: ``(refunded, used)``
            refunded=False 表示该 run 已退款过（幂等跳过）；used 为退款后
            （或幂等跳过时的当前）used 值。spec 缺失按旧 bump 路径容错：
            记 warning 并返回 (True, 0)，不阻断调用方。
        """
        return self._refund_run_once(
            spec_name,
            anchor,
            INFRA_REFUNDED_RUN_IDS_FIELD,
            reason_label="refund impl budget",
        )

    def _refund_run_once(
        self, spec_name: str, anchor: str, field: str, reason_label: str
    ) -> tuple:
        """「查锚点 → 退款 → 记锚点」的公共实现（code-review item 160a8d556423）。

        refund_impl_budget_once 与 refund_dead_run_once 此前各持一份约 60 行
        的相同方法体，唯一实质差异是锚点侧车字段与 SPEC-not-found 告警文案；
        收敛为单份后幂等与加锁语义只维护一处，两个公开方法各传自己的锚点
        字段（INFRA_REFUNDED_RUN_IDS_FIELD / DEAD_REFUNDED_RUN_IDS_FIELD）
        成为薄封装。

        追加锚点后截断保留最近 REFUNDED_RUN_IDS_MAX_ANCHORS 条（item
        0717428fc4a8，防数组无界增长；见该常量处安全性论证）。锁内不落日志
        （持锁窗口不含 I/O），SPEC-not-found 告警以 ``reason_label`` 区分来源、
        带出锁外再记。

        Returns: ``(refunded, used)``，语义与两个公开方法 docstring 一致。
        """
        lock_path = self._lockfile
        missing = False
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                # fail_on_tear（code-review e9ae04f7abee）：撕窗耗尽上抛放弃
                # 本次退款，不以空快照把真实条目误判缺失而静默丢退款。
                specs = self.read_all(fail_on_tear=True)
                if spec_name not in specs:
                    # 锁内不落日志（持锁窗口不含 I/O，见 _log_update_applied
                    # docstring），SPEC-not-found 告警带出锁外再记
                    missing = True
                else:
                    entry = specs[spec_name]
                    refunded_raw = entry.get(field) or []
                    if isinstance(refunded_raw, (list, tuple)):
                        # 进程内直写形态可能是已解析的 list/tuple，直接采纳
                        # （同 parse_env_exemptions 对 _env_exemptions 的宽容
                        # 口径，code-review item 98a6a4421c88）；拷贝为 list
                        # 防 tuple 不可 append、原对象被就地改写
                        refunded = list(refunded_raw)
                    else:
                        try:
                            refunded = json.loads(refunded_raw)
                        except (json.JSONDecodeError, TypeError, ValueError,
                                RecursionError):
                            # 深嵌套损坏锚点值可抛 RecursionError（同
                            # dd04a4b26bf0 口径），降级为空表不退款
                            refunded = []
                    if not isinstance(refunded, list):
                        refunded = []
                    try:
                        used = int(entry.get(IMPL_RUN_BUDGET_USED_FIELD, 0) or 0)
                    except (TypeError, ValueError):
                        used = 0
                    if anchor and anchor in refunded:
                        return False, used
                    entry[IMPL_RUN_BUDGET_USED_FIELD] = max(0, used - 1)
                    if anchor:
                        refunded.append(anchor)
                        # 截断保留最近 N 条（item 0717428fc4a8）：数组长度不足
                        # 上限时 del 空切片为无操作。锁内不落日志（持锁窗口
                        # 不含 I/O），剪枝静默。
                        del refunded[:-REFUNDED_RUN_IDS_MAX_ANCHORS]
                        entry[field] = json.dumps(refunded, ensure_ascii=False)
                    entry["updated"] = datetime.now(timezone.utc).isoformat()
                    self._write_all_locked(specs)
                    return True, entry[IMPL_RUN_BUDGET_USED_FIELD]
            finally:
                flock_release(lock_f)
        # SPEC-not-found 告警带出锁外再记（持锁窗口不含 I/O）
        self.logger.warning(
            "state_machine",
            f"{reason_label} failed: SPEC not found: {spec_name}",
        )
        return True, 0

    def refund_dead_run_once(self, spec_name: str, anchor: str) -> tuple:
        """死亡 run 预算豁免的锁内原子「查锚点 → 退款 → 记锚点」（item cd696b7c0de9）。

        旧路径 ``bump_impl_budget(-1)`` 无锚点直接回退：同一死亡 run 的并发
        豁免判定（如监督者与恢复扫描各判一次）都读不到退款痕迹、各自回退
        一次（丢失更新形态，used 重复回退、spec 意外多获预算）。本方法与
        ``refund_impl_budget_once``（infra 退款收敛，item 40f7a931dc4c）同
        范式：把「查豁免锚点 + 回退 + 记锚点」收进单把 ``.STATE.md.lock``
        临界区——锚点已登记 → 幂等跳过不退款；未登记的非空锚点 → 退款并
        追加锚点一次完成。空锚点只退款、不登记，幂等不保证——由调用方
        保证单轮单次（契约见 ``_exempt_dead_run_budget``：无锚点时仍退款）。

        Returns: ``(refunded, used)``
            refunded=False 表示该死亡 run 已退款过（幂等跳过）；used 为退款后
            （或幂等跳过时的当前）used 值。spec 缺失按旧 bump 路径容错：
            记 warning 并返回 (True, 0)，不阻断调用方。
        """
        return self._refund_run_once(
            spec_name,
            anchor,
            DEAD_REFUNDED_RUN_IDS_FIELD,
            reason_label="refund dead run budget",
        )

    def bump_task_gate_rejections(self, spec_name: str, delta: int = 1) -> int:
        """任务完成度类产物硬门拒绝计数原子增减（``_impl_gate_task_rejections``）。

        改进①「只卡第一次」：每次 [task-gate] 类失败 +1，达阈值后 runner 降级
        放行；门禁干净通过或全新派发时经 ``reset_task_gate_rejections`` 清零。

        Returns: 增减后的累计值（跨重启持久化）。
        """
        return self._bump_counter(spec_name, TASK_GATE_REJECTIONS_FIELD, delta)

    def reset_task_gate_rejections(self, spec_name: str) -> int:
        """任务完成度类产物硬门拒绝计数原子归零（code-review item c08bc3db202d）。

        「读当前值 → 置 0」在同一文件锁临界区内完成。调用方不得再走
        ``read_one → bump_task_gate_rejections(delta=-cur)`` 两段式：读与写
        分持两把锁，其间并发 bump 会被 -cur 补偿吞掉（或留下过时正值）——
        正是 ``_bump_counter`` 注释声称已修复的丢失更新形态。

        Returns: 归零前的计数值（0 = 本就干净；spec 不存在记 warning 返回 0）。
        """
        lock_path = self._lockfile
        missing = False
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                # fail_on_tear（code-review e9ae04f7abee）：撕窗耗尽上抛放弃
                # 本次归零，不以空快照把真实条目误判缺失而静默跳过。
                specs = self.read_all(fail_on_tear=True)
                if spec_name not in specs:
                    # 锁内不落日志（持锁窗口不含 I/O，见 _log_update_applied
                    # docstring），SPEC-not-found 告警带出锁外再记
                    missing = True
                else:
                    try:
                        current = int(
                            specs[spec_name].get(TASK_GATE_REJECTIONS_FIELD, 0) or 0
                        )
                    except (TypeError, ValueError):
                        current = 0
                    if current != 0:
                        specs[spec_name][TASK_GATE_REJECTIONS_FIELD] = 0
                        specs[spec_name]["updated"] = datetime.now(timezone.utc).isoformat()
                        self._write_all_locked(specs)
                    return current
            finally:
                flock_release(lock_f)
        # SPEC-not-found 告警带出锁外再记（持锁窗口不含 I/O）
        self.logger.warning(
            "state_machine",
            "reset task_gate_rejections failed: "
            f"SPEC not found: {spec_name}",
        )
        return 0

    def bump_budget_exempt_runs(self, spec_name: str) -> int:
        """死亡豁免侧车计数原子递增（``_budget_exempt_runs``）。

        Returns: 递增后的豁免次数。
        """
        return self._bump_counter(spec_name, BUDGET_EXEMPT_RUNS_FIELD, 1)

    def bump_infra_failure_count(self, spec_name: str) -> int:
        """infra 失败累计观测值原子递增（``_infra_failure_count``）。

        生命周期累计、不归零（与 _budget_exempt_runs 同范式）；仅由
        infra 判定记账路径调用。返回递增后的累计值。
        """
        return self._bump_counter(spec_name, INFRA_FAILURE_COUNT_FIELD, 1)

    def bump_verify_infra_rounds(self, spec_name: str, delta: int = 1) -> int:
        """infra 失败轮次原子增减（``_verify_infra_rounds``）。

        纯观测计数（不参与 MAX_VERIFY_FAIL_ROUNDS 冻结判定）；与
        _verify_fail_rounds 同生命周期——验证 PASS 经 update_spec 与
        _verify_fail_rounds 同点清零（唯一归零点）。返回增减后的值。
        """
        return self._bump_counter(spec_name, VERIFY_INFRA_ROUNDS_FIELD, delta)

    def bump_verify_infra_retry_streak(self, spec_name: str, delta: int = 1) -> int:
        """infra-retry 专用连续重派计数原子增减（evo-verify-infra-retry-lane D2）。

        与 ``_verify_infra_rounds``（纯观测）严格分离：限次判定只读本计数，
        历史全价 env 轮不污染廉价重试预算。清零点：验证 PASS（pipeline
        _apply_verified 同段）+ unfreeze_spec 清零清单。返回增减后的值。
        """
        return self._bump_counter(spec_name, VERIFY_INFRA_RETRY_STREAK_FIELD, delta)

    def bump_verify_redo_count(self, spec_name: str, delta: int = 1) -> int:
        """重启重验计数原子增减（``_verify_redo_count``）。

        仅由 daemon 重启恢复路径（recover_interrupted 的 testing→implemented
        分支）递增调用；运行期中断/重试不经过此路径，计数天然只反映「重启恢复
        重验」次数（fix-daemon-lifecycle-races D3）。恢复写/超限冻结被锁内
        复查放弃（frozen/_cancelled_hold/status 漂移，spec 不计入恢复）时，
        同路径以 ``delta=-1`` 对称回退本次递增（code-review d036d2b10ed9：
        不计入恢复的 spec 不占重启重验预算）。

        Returns: 增减后的累计值（跨重启持久化）。
        """
        return self._bump_counter(spec_name, VERIFY_REDO_COUNT_FIELD, delta)

    def update_spec(self, spec_name: str, updates: dict,
                    *, applied_out: Optional[dict] = None) -> bool:
        """Update a single SPEC's fields atomically. Returns True if updated.

        原子性（fix-state-atomicity-and-selfheal-restart D1）：读 STATE.md →
        内存改目标字段 → 持久化的三段全部收进 ``.STATE.md.lock`` 的 flock 内。
        并发的 update_spec（daemon 多 worker 线程 + dashboard 独立进程）不再
        各持陈旧快照互相覆盖——任一已提交写入的字段改动 MUST NOT 丢失。
        冻结剥离判定同样在锁内基于**最新**条目进行（锁外快照会把「刚被冻结」
        误判为「未冻结」而漏剥离自动 status 写）。

        单条目应用逻辑提取为 ``_apply_updates_entry``（锁内 mutate 复用体），
        留痕日志提取为 ``_log_update_applied``——原子转换路径
        （``_transition_atomic``）共用同一份写语义，避免冻结剥离/取消保持
        解锁规则出现第二份实现。

        ``applied_out``（code-review b7a0f425b6bb）：可选收集 dict，写成功后
        回填本次实际生效字段（含 ``_stripped`` 剥离留痕，语义同
        ``_apply_updates_entry.applied``）。冻结剥离时本函数仍返回 True
        （调用方须自行核对 ``_stripped`` 才能判知 status 写未生效——只消费
        bool 返回值的既有调用方不受影响）；剥离/拒绝后零字段生效时不落盘
        （code-review c8881a2031f0，与 ``_transition_atomic`` 的 45dc313473ef
        零写入口径对齐），此时连 ``updated`` 时间戳也不刷新；留痕日志同口径
        记 no-op 而非「Updated SPEC」（code-review 0f755914db2b，见
        ``_log_update_applied`` 的 ``persisted`` 参数）。
        """
        applied: dict = {}
        # 零写入判定带出锁外（_mutate_locked 对回调恰调一次，无重入污染），
        # 供锁外留痕日志区分「真实落盘」与「零字段生效未落盘」。
        persisted = True
        # 停泊退出锚点带出锁外（evo-pure-attribution-parking-recovery-guard
        # 2.2）：命中时锁外补 INFO 留痕（持锁窗口不含 I/O，与既有约定一致）。
        park_exit: dict = {}

        def _mutate(specs):
            nonlocal persisted
            # ── 停泊退出锚点（evo-pure-attribution-parking-recovery-guard
            # 2.2）── 停泊态条目（_frozen_hold 置位且 frozen 不在场）收到
            # 「新 run 落地 / 场景修订写回」信号（_park_exit_signal 单点判定）
            # 时，同一原子写内解除停泊——恢复正常验证驱动的咽喉接线；非停泊
            # 条目零影响（判定前置）。unfreeze 人工处置锚点在 unfreeze_spec
            # 自带清位写点，不经本路径。
            eff_updates = updates
            fresh_entry = specs.get(spec_name)
            if (
                isinstance(fresh_entry, dict)
                and spec_is_parked(fresh_entry)
                and _park_exit_signal(updates)
            ):
                eff_updates = dict(updates)
                eff_updates[FROZEN_HOLD_FIELD] = False
                park_exit["hit"] = True
            found = self._apply_updates_entry(specs, spec_name, eff_updates, applied)
            if found:
                # 零写入（code-review c8881a2031f0，对齐 _transition_atomic 在
                # 45dc313473ef 的既有口径）：applied = local 生效字段 ∪ 留痕键
                # （单源 _APPLIED_TRACEBACK_KEYS，勿在此重抄键名），故
                # 「applied 仅含留痕键」⟺「剥离/拒绝后
                # local 为空、零字段生效」——唯一残留副作用只剩
                # _apply_updates_entry 的 updated 时间戳刷新，改返回
                # changed=False 跳过全量落盘（避免仅 updated 变化的 STATE.md
                # 回写与 EventBus 空 diff 噪声）；留痕键伴随有效字段时（如
                # 非法形状 _verify_parallel_override 被拒、其余更新照常应用）
                # local 非空，照常落盘。
                effective = [
                    k for k in applied
                    if k not in _APPLIED_TRACEBACK_KEYS
                ]
                if not effective:
                    persisted = False
                    return found, False
            return found, found

        if not self._mutate_locked(_mutate):
            self.logger.warning("state_machine", f"SPEC not found: {spec_name}")
            return False
        # 零写入分支（code-review 0f755914db2b）：changed=False 未落盘时留痕
        # 日志按 no-op 记——「有写必有 Updated SPEC 记录」是审计与观测链的
        # 依据，零写入记「已更新」会把未落盘的写当真、也可能掩盖真正的写入
        # 缺失；_stripped / _rejected 等 warning 不受影响。
        self._log_update_applied(spec_name, applied, persisted=persisted)
        if park_exit.get("hit"):
            self.logger.info(
                "state_machine",
                f"Parking exit anchor: spec '{spec_name}' 停泊态收到运行落地/"
                f"场景修订写回信号 — 停泊解除（_frozen_hold 清位），恢复正常"
                f"验证驱动",
            )
        if applied_out is not None:
            applied_out.clear()
            applied_out.update(applied)
        return True

    def _apply_updates_entry(self, specs: Dict[str, dict], spec_name: str,
                             updates: dict, applied: dict) -> bool:
        """update_spec 的锁内单条目应用逻辑（原子转换路径复用同一份写语义）。

        语义（自 update_spec._mutate 原样提取，MUST NOT 在别处重写第二份）：
        - spec 不存在 → False；
        - 人工冻结保护（fix-restart-dual-dispatch S4）：frozen spec 的自动
          status 改写一律剥离——dispatch Retry/恢复路径实测会把人工冻结覆盖
          回 ready。更新自带 frozen 键视为冻结/解冻操作本身，原样放行；
        - 取消保持解锁（fix-cancel-holdstate-recovery D4）：显式携带 status 的
          更新（admin 处置复位、面板重派、unfreeze 等复位路径）即人工裁决，
          顺带清除取消保持标记；仅 error 等隐式 updates 不清；
        - implementing→ready WIP 标志清除（code-fix 6a2031777cc3）：状态由
          implementing 落 ready 时顺带清 ``_wip_gate_deferred``——admin 处置
          复位与人工 ready 重派不得携带陈旧等待标志进入下一轮派发（显式
          携带该标志的更新视为知情写，原样放行）；
        - 条目 ``updated`` 时间戳随每次成功应用刷新；
        - 单字段形状守卫（evo-fix-verify-parallel-override-type 2.1a）：非法
          形状（布尔/字符串等非 int|None）的 ``_verify_parallel_override``
          拒绝写入，剥字段留痕（``_rejected_verify_parallel_override``），
          其余更新照常应用；
        - status 值域守卫（code-review d6738d1c310b）：不在 SpecStatus.ALL 的
          非法 status 拒绝写入，剥字段留痕（``_rejected_status``），其余更新
          照常应用——非法值原样落盘会被读侧 _admit_entry 连同条目（锚点与
          预算计数）整条丢弃，防线须前移到写侧。

        ``applied`` 收集本次实际生效的字段（含 ``_stripped`` 剥离留痕），
        供 ``_log_update_applied`` 在锁外输出留痕日志。

        Returns: True 表示条目存在且已应用（调用方据其决定是否落盘）。
        """
        if spec_name not in specs:
            return False
        entry = specs[spec_name]
        local = dict(updates)
        # priority 形状归一（code-review item 18afef1d8d99）：与读侧
        # _parse_content 同口径，int 强转、非法回落 999——非整型 priority
        # 落盘会让下一次 serialize 的 sorted(_spec_sort_key) 在 int 与 str
        # 比较时抛 TypeError，中断 STATE.md 全量回写。
        if "priority" in local:
            local["priority"] = _normalize_priority_int(local["priority"])
        # depends_on 形态归一（单源 _normalize_depends_on）：与读侧/add_spec
        # 同口径——update_spec/admin 面板以列表形态更新依赖时归一为规范逗号串，
        # 防止列表形态经 STATE.md 往返固化（同上方 priority 归一先例）。
        if "depends_on" in local:
            local["depends_on"] = _normalize_depends_on(local["depends_on"])
        # created 形状归一（code-review item b8c465861383 + 428c1e7fa44c）：
        # 单源 _normalize_created_str，与读侧 _spec_sort_key 的 ``or "z"``
        # 兜底同口径——显式 None 置当前时间（与 add_spec 的 created 生成
        # 方式同源）；非 str 真值（如 int 时间戳）原样落盘会让下一次
        # serialize 的 sorted(_spec_sort_key) 在 str 与 int 比较时抛
        # TypeError，中断 STATE.md 全量回写，str() 强转收口，不抛异常拒绝。
        # 仅显式携带 created 的更新才归一，未携带时不动既有值。
        if "created" in local:
            local["created"] = _normalize_created_str(local["created"])
        # start_after / frozen_until 形状守卫（code-review item b9e8a155a99d）：
        # 同族可空时间字段（ISO8601 UTC 串 | None；start_after 另有 manual
        # 哨兵第三态）此前无写侧形状守卫——调用方传 datetime/list 等形态会
        # 原样落盘，serialize 把 datetime str() 成空格分隔串（非 isoformat）、
        # list/dict 成 Python repr，读侧 parse_utc 容错 fail-open 解析失败
        # 不阻塞调度，定时拾取/定时解冻语义静默失效（当前唯一写侧 dashboard
        # 已自行校验归一，本守卫补齐 state_machine 侧防御缺口）。复用
        # parse_utc 校验归一为 isoformat 串（单源 _normalize_scheduled_utc_str，
        # 与 dashboard 写侧同口径），非法形状拒写该字段、其余更新照常应用
        # （_rejected_status 先例同款——拒绝优先于静默归一，防真实坏值被
        # 掩盖），留痕经 applied 带出锁外由 _log_update_applied 输出 warning
        # （锁内不落日志）。
        for _sched_field in (START_AFTER_FIELD, FROZEN_UNTIL_FIELD):
            if _sched_field not in local:
                continue
            _normalized = _normalize_scheduled_utc_str(
                local[_sched_field],
                manual_sentinel_ok=(_sched_field == START_AFTER_FIELD),
            )
            if local[_sched_field] is not None and _normalized is None:
                applied[_REJECTED_TIME_FIELD_TRACEBACK_KEYS[_sched_field]] = (
                    local.pop(_sched_field)
                )
            else:
                local[_sched_field] = _normalized
        # 单字段形状守卫（evo-fix-verify-parallel-override-type 2.1a）：
        # _verify_parallel_override 契约 int|None（降档并行度 int 或复位
        # null）。布尔或非 int 形状（'False'/'true' 等字符串、float 等）拒绝
        # 写入——不静默序列化进 STATE.md（布尔 False 曾整段字符串化往返、
        # 读端 int() 解析失败降档告警）。仅剥该字段，其余更新照常应用（裁决
        # 复位主体不受牵连）；注意 bool 是 int 子类，先判 bool。拒绝优先于
        # 静默归 None（design 风险项：归一过宽会掩盖真实坏值），留痕经
        # applied 带出锁外，由 _log_update_applied 输出 warning（锁内不落日志）。
        if "_verify_parallel_override" in local:
            _vpo = local["_verify_parallel_override"]
            if not (_vpo is None or (isinstance(_vpo, int) and not isinstance(_vpo, bool))):
                applied[_APPLIED_TRACEBACK_KEY_REJECTED_VERIFY_PARALLEL_OVERRIDE] = _vpo
                del local["_verify_parallel_override"]
        # status 值域守卫（code-review d6738d1c310b）：非法 status（调用方笔误/
        # 上游接口回归）此前原样 serialize 落盘——读侧 _admit_entry 对含非法
        # status 的条目仅 warning 后整条丢弃，下个写者「锁内读全部 → 全量回写」
        # 即把该条目连同 branch/run 锚点与全部预算计数物理删除。防线前移到
        # 写侧：非法值拒写该字段、其余更新照常应用（_verify_parallel_override
        # 拒绝留痕先例同款），留痕经 applied 带出锁外由 _log_update_applied
        # 输出 warning（锁内不落日志）。拒写后下方冻结剥离分支与「显式携带
        # status 清取消保持标记」分支自然不触发——status 写未生效即不算人工
        # 裁决落地。
        if "status" in local and local["status"] not in SpecStatus.ALL:
            applied[_APPLIED_TRACEBACK_KEY_REJECTED_STATUS] = local.pop("status")
        if entry.get(FROZEN_FIELD) and FROZEN_FIELD not in local and "status" in local:
            applied[_APPLIED_TRACEBACK_KEY_STRIPPED] = local.pop("status")
        if "status" in local:
            local["_cancelled_hold"] = False
            # implementing→ready 中央清除（code-fix 6a2031777cc3）：admin 处置
            # 复位（orphaned_state 降级过期）与人工 ready 重派都经本单点落
            # ready——稳态下不再经过 boot 复位写点，陈旧 _wip_gate_deferred
            # 会随重派带进下一轮 implementing，周期消费者会在在飞实现 run
            # 收尾前 merge-only 合回半成品分支（正是 boot 复位写点要防的
            # 竞态），故随迁移顺带清标志（内存写，失败不存在、不阻断迁移）。
            if (
                local["status"] == SpecStatus.READY
                and entry.get("status") == SpecStatus.IMPLEMENTING
                and "_wip_gate_deferred" not in local
            ):
                # _merge_retry_count/_merge_retry_first_at 与非 wip 的
                # spec_dir_inflight 顺延链共用一套计数（混账已知、接受），
                # 此时刻无法区分归属，只清 wip 标志本身。
                local["_wip_gate_deferred"] = False
        specs[spec_name].update(local)
        specs[spec_name]["updated"] = datetime.now(timezone.utc).isoformat()
        applied.update(local)
        # code-review 94803b70af42：serialize 只落固定字段表 + 下划线前缀内部
        # 字段两类键，既不在固定表也无下划线前缀的自定义键（如未来写入的
        # note/verified_at 等普通命名键）会在下一次全量回写时被静默丢弃，而
        # 解析端 _parse_content 的 kv 正则却无条件收编——读写口径不对称。此处
        # 不改变丢弃行为，仅把「写了但存不下」显性化（与 _admit_entry 的
        # 显性化策略同款）：收集进 applied 带出锁外，由 _log_update_applied
        # 输出 warning（锁内不落日志，见 _log_update_applied docstring）。
        dropped = sorted(
            k for k in local
            if not k.startswith("_") and k not in StateParser.SERIALIZED_FIELD_SET
        )
        if dropped:
            applied[_APPLIED_TRACEBACK_KEY_DROPPED_KEYS] = dropped
        return True

    def _log_update_applied(self, spec_name: str, applied: dict,
                            *, persisted: bool = True) -> None:
        """update_spec / 原子转换路径共用的锁外留痕日志（「写入必留痕」）。

        MUST 在原子写成功后调用：锁内日志会让持锁窗口包含 I/O，故留痕在
        落盘之后输出（update_spec 既有约定）。含 frozen 剥离 warning 与
        「Updated SPEC」info（含 spec 名与本次所改字段键，``updated`` /
        ``_stripped`` 内部键不入日志）。

        ``persisted``（code-review 0f755914db2b）：本次写是否真实落盘。
        仅 update_spec 的零写入分支（剥离/拒绝后零字段生效，changed=False）
        传 False——不发「Updated SPEC」info（零写入记「已更新」会把未落盘
        的写当真、误导审计），改记「Update no-op」与实际落盘行为对齐；
        ``_stripped`` / ``_rejected`` 等 warning 照常输出。默认 True，其余
        调用点（真实落盘路径）行为不变。
        """
        if _APPLIED_TRACEBACK_KEY_STRIPPED in applied:
            self.logger.warning(
                "state_machine",
                f"Frozen SPEC '{spec_name}': status update "
                f"'{applied[_APPLIED_TRACEBACK_KEY_STRIPPED]}' stripped — "
                f"manual freeze intact, "
                f"unfreeze via unfreeze_spec() to resume",
            )
        dropped = applied.get(_APPLIED_TRACEBACK_KEY_DROPPED_KEYS)
        if dropped:
            # code-review 94803b70af42：serialize 白名单外普通命名键的显性化
            # 告警（收集点在 _apply_updates_entry，此处锁外输出）。
            # 55d04c39e893：dropped-only 零写入分支（persisted=False）applied
            # 仅含留痕键 → changed=False 不落盘、specs 局部快照一并被丢弃，
            # 「内存写可见」不成立——按落盘事实分叉文案，防排障被误导去查
            # 全量回写丢键而非零写入路径。
            if persisted:
                fate = (
                    "本次内存写可见，但 STATE.md 全量回写时会被静默丢弃"
                    "（读写口径不对称，仅显性化不改变丢弃行为）"
                )
            else:
                fate = (
                    "未携带任何生效字段，本次写入未落盘（zero-write：内存快照"
                    "与 STATE.md 均不生效）"
                )
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的更新含 serialize 固定字段表外且无下划线"
                f"前缀的键 {dropped}——{fate}",
            )
        if _APPLIED_TRACEBACK_KEY_REJECTED_VERIFY_PARALLEL_OVERRIDE in applied:
            # evo-fix-verify-parallel-override-type 2.1a：非法形状拒绝留痕
            # （收集点在 _apply_updates_entry，此处锁外输出）。值恒非 None
            # （None 是合法形状，不会进 rejected）。
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的更新含非法形状的 _verify_parallel_override="
                f"{applied[_APPLIED_TRACEBACK_KEY_REJECTED_VERIFY_PARALLEL_OVERRIDE]!r}"
                f"（契约 int|None：降档并行度 int 或复位 null）——已拒绝该字段"
                f"写入，不序列化进 STATE.md；其余更新照常应用",
            )
        if _APPLIED_TRACEBACK_KEY_REJECTED_STATUS in applied:
            # code-review d6738d1c310b：非法 status 值域拒绝留痕（收集点在
            # _apply_updates_entry，此处锁外输出）。
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的更新含非法 status="
                f"{applied[_APPLIED_TRACEBACK_KEY_REJECTED_STATUS]!r}"
                f"（合法值域 SpecStatus.ALL）——已拒绝该字段写入，不序列化进"
                f" STATE.md；其余更新照常应用",
            )
        for _sched_field, _sched_reject_key in (
            _REJECTED_TIME_FIELD_TRACEBACK_KEYS.items()
        ):
            if _sched_reject_key not in applied:
                continue
            # code-review item b9e8a155a99d：非法形状 start_after/frozen_until
            # 拒绝留痕（收集点在 _apply_updates_entry，此处锁外输出）。值恒
            # 非 None（None 是合法复位形态，不会进 rejected）。
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的更新含非法形状的 {_sched_field}="
                f"{applied[_sched_reject_key]!r}"
                f"（契约 ISO8601 UTC 串|None"
                + (
                    "，start_after 另有 manual 哨兵第三态"
                    if _sched_field == START_AFTER_FIELD
                    else ""
                )
                + f"）——已拒绝该字段写入，不序列化进 STATE.md；其余更新照常应用",
            )
        if not persisted:
            # 零写入（code-review 0f755914db2b）：无字段生效、STATE.md 未回写，
            # 细节已由上方 _stripped / _rejected warning 覆盖，不再复述。
            self.logger.info(
                "state_machine",
                f"Update no-op: SPEC '{spec_name}' "
                f"(zero fields effective, nothing persisted)",
            )
            return
        self.logger.info(
            "state_machine",
            f"Updated SPEC '{spec_name}'",
            {
                # 排除口径与 update_spec 零写入判定同源（code-review
                # b9bc1ed7b8db）：留痕键消费单源 _APPLIED_TRACEBACK_KEYS，
                # 勿在此重抄键名——新增留痕键漏登会泄漏进本审计日志的
                # updates 字段。
                "updates": {
                    k: v for k, v in applied.items()
                    if k == "updated" or k not in _APPLIED_TRACEBACK_KEYS
                }
            },
        )

    def freeze_spec(self, spec_name: str, reason: str = "") -> bool:
        """人工冻结 spec（fix-restart-dual-dispatch S4 的统一入口）。

        写入 blocked + 结构化 frozen 标记 + 规范前缀 error。error 保留「用户指令」
        子串，与既有文本契约豁免（admin_monitor）双保险兼容。冻结期间自动链路
        （重派/恢复/Retry/admin 唤起）全部失效，唯一出路是 unfreeze_spec。

        add-freeze-stop-inflight-agents 2.2（保真锚点）：冻结时若该 spec 当前
        status 在 INTERRUPTED_STATES（implementing/testing/reviewing），把
        branch / implementer_run / reviewer_run 现值一并写入同一次锁内原子写
        ——MUST NOT 因冻结清空这些锚点，否则在飞 attempt 被冻结终止后（轮询环
        冻结检查）解冻续做判定（_frozen_hold + 保留分支）因锚点已失只能降级为
        从零重派。当前 freeze_spec 只写 {status, frozen, error}、本身不清锚点，
        但必须显式带值透传：一旦将来有清理路径把 branch 置空，mark_frozen_hold
        （MUST NOT 清锚点）也会拿着空锚点、续做判定必然降级。
        """
        error = f"{FREEZE_ERROR_PREFIX}{reason}" if reason else FREEZE_ERROR_PREFIX.rstrip("：:")
        updates: dict = {
            "status": SpecStatus.BLOCKED,
            FROZEN_FIELD: True,
            "error": error,
        }
        # 锚点快照在 .STATE.md.lock 锁内基于最新条目取值（code-fix
        # d266d19c4860）：锁外 read_one 快照与落盘之间存在竞态窗口——其他写者
        # （如恢复清空重建路径）若已把锚点清为 None，锁外旧值会在本写中复活，
        # 解冻续做判定据此拿到陈旧锚点。收进 _mutate_locked 的锁内回调后与
        # update_spec 的原子读改写范式对齐；单条目写语义（冻结剥离/取消保持/
        # updated 刷新）复用 _apply_updates_entry，无第二份实现。
        applied: dict = {}

        def _mutate(specs):
            # 锚点取最新条目的口径收敛到共享 helper（code-review 6e8fb8190679；
            # 本处为锁内取值形态，无快照可比 → snapshot=None）
            fresh, _matched = self._anchor_recheck_locked(
                specs, spec_name, None, ("branch", "implementer_run", "reviewer_run")
            )
            if fresh.get("status") in INTERRUPTED_STATES:
                for _anchor in ("branch", "implementer_run", "reviewer_run"):
                    if fresh.get(_anchor) is not None:
                        updates[_anchor] = fresh.get(_anchor)
            found = self._apply_updates_entry(specs, spec_name, updates, applied)
            return found, found

        if not self._mutate_locked(_mutate):
            self.logger.warning("state_machine", f"SPEC not found: {spec_name}")
            return False
        self._log_update_applied(spec_name, applied)
        return True

    def freeze_for_human(
        self,
        spec_name: str,
        *,
        error: str,
        signal_type: str,
        severity: str,
        description: str,
        evidence: str,
        recommended_action: str,
        alert_callback=None,
        extra_updates: Optional[dict] = None,
        precheck_locked=None,
    ) -> bool:
        """「冻结转人工」单一入口（fix-blocked-freeze-classification D2）。

        blocked 二分类契约的机械化写入口：一次调用完成 ``status=blocked`` +
        ``frozen=True`` + 各站点保留的 error 文案（显式传入，不强制统一前缀，
        评审路径须内嵌「原状态 <冻结前状态>」子串供 parse_orig_status 解析
        解冻目标），**并且**经注入的告警回调发送人工升级告警——frozen 与 alert
        成对、不可分离，从结构上消除「打了 frozen 标记但无人被通知」的静默冻结
        （历史事故：:849 重启重验超限曾只有 frozen 无告警）。

        alert 发送者以回调注入（最小依赖倒置）：StateMachine 不持有 pm_engine
        引用，发送由调用方传入可调用（生产传 ``pm_engine._send_human_escalation_alert``；
        None 仅允许单测场景——静默冻结时必须记 ERROR 审计日志，MUST NOT 无痕）。

        Args:
            error: frozen spec 的 error 文案（各站点既有文案原样传入；评审路径
                须内嵌「原状态 <冻结前状态>」子串，供 parse_orig_status 解析
                解冻目标——评审 frozen spec 解冻后恢复 reviewing → daemon 自动
                重派评审）。
            extra_updates: 并入同一原子写的额外字段（如评审收口的 reviewer_run
                /_review_attempts 清理），MUST NOT 携带 error 键（会覆盖冻结 error）。
            alert_callback: 人工升级告警发送回调（接受 spec_name/signal_type/
                severity/description/evidence/recommended_action 关键字参数）。
                生产接线点：recover_interrupted 的 human_alert_callback、
                spec_review/budget/spec_integrity 的 pm_engine
                ._send_human_escalation_alert。None 仅允许单测场景。
            precheck_locked: 冻结写锁内前置守卫回调（code-review 992acd3a8528，
                可选）。提供时在 ``.STATE.md.lock`` 写临界区内以最新条目调用
                （``callable(fresh_entry) -> bool``），返回 False 即整体放弃本
                冻结写（不落盘、不发告警、返回 False）——「复查 → 冻结写」
                原子化，闭合独立 precheck 与冻结写分处两临界区之间的残余窗口
                （recover_interrupted 超限冻结专用）。回调 MUST 只做纯读判定，
                锁内取锁会二次 flock 自阻塞、锁内落日志违反持锁窗口不含 I/O
                约定。缺省 None 时走既有 update_spec 直写路径，其余调用方
                行为不变。

        Returns: True 表示状态已更新。
        """
        updates: dict = {
            "status": SpecStatus.BLOCKED,
            FROZEN_FIELD: True,
            "error": error,
            # 机器来源持久标记（2026-11-01 回扫机器证据半边）：配对告警会被
            # 生命周期自愈收口（handled），frozen 却无限期持续——arbiter 回扫
            # 判据需要不衰减的机器证据。_frozen_signal_type 供回扫签名归类；
            # 二者随 unfreeze_spec 同一原子写清理（防 machine→人工 重冻结被
            # 误判为机器冻结）。freeze_spec 人工冻结不写这两键。
            "_frozen_source": "machine",
            "_frozen_signal_type": str(signal_type or ""),
        }
        if extra_updates:
            # 防误用：error/status/frozen 与机器冻结来源标记五键只应由本方法
            # 自身设定——携带 error 会用非冻结前缀文案覆盖冻结 error
            # （parse_orig_status 失效）；携带 status/frozen 会覆盖已置的
            # blocked/True，且 updates 自带 FROZEN_FIELD 使 _apply_updates_entry
            # 的冻结剥离分支不触发，落盘 frozen=True 而 status≠blocked 的自相
            # 矛盾条目；携带 _frozen_source/_frozen_signal_type 会覆盖上方刚
            # 写入的机器来源标记（arbiter 回扫以 _frozen_source 判别机器冻结，
            # 被改写会把机器冻结误判为人工冻结、回扫签名归类失真，且
            # unfreeze_spec 对两键的对称清理失配——code-review d756c4b4484f）。
            safe_extra = {
                k: v
                for k, v in extra_updates.items()
                if k not in (
                    "error", "status", FROZEN_FIELD,
                    "_frozen_source", "_frozen_signal_type",
                )
            }
            updates.update(safe_extra)
        if precheck_locked is None:
            ok = self.update_spec(spec_name, updates)
        else:
            # 锁内守卫写（code-review 992acd3a8528）：守卫回调在 .STATE.md.lock
            # 写临界区内以最新条目复查，「复查 → 冻结写」原子化（对齐
            # set_impl_budget_used_if_unchanged 的锁内 CAS 范式）——独立 precheck
            # 与冻结写分处两临界区时，人工冻结/取消保持恰落在两临界区之间的
            # 残余窗口仍可趁隙（updates 自带 FROZEN_FIELD 使 _apply_updates_entry
            # 的冻结剥离分支不触发，显式 status 写还会把 _cancelled_hold 清回
            # False）。单条目写语义单源 _apply_updates_entry（freeze_spec 同款
            # _mutate_locked 闭包形态），不复制第二份实现。
            applied: dict = {}

            def _guarded_mutate(specs):
                entry = specs.get(spec_name)
                if entry is None:
                    return False, False
                if not precheck_locked(entry):
                    return False, False
                found = self._apply_updates_entry(
                    specs, spec_name, updates, applied
                )
                return found, found

            ok = self._mutate_locked(_guarded_mutate)
            if ok:
                self._log_update_applied(spec_name, applied)
        if not ok and alert_callback is not None:
            # code-review 2886e9ef0e25：update_spec False = 条目缺失/被并发删除
            # （或锁内守卫拒绝——两种形态下冻结都未落盘），不再发送「已冻结」
            # 人工升级告警（人工会按推荐动作去排查/解冻一个并不存在的冻结
            # 条目），改记 warning 留痕；与 recover_interrupted 据 frozen_ok
            # 修正 recovered 口径一致。
            _fail_reason = (
                "SPEC 缺失、被并发删除或冻结前锁内守卫拒绝"
                if precheck_locked is not None
                else "SPEC 缺失或被并发删除"
            )
            self.logger.warning(
                "state_machine",
                f"freeze_for_human: '{spec_name}' 冻结写盘失败（{_fail_reason}），"
                f"跳过人工升级告警",
            )
            return False
        if alert_callback is None:
            if not ok:
                # 冻结写盘失败（SPEC 缺失或被并发删除，与上方 code-review
                # 2886e9ef0e25 注释处理的失败形态相同）：冻结未落盘，不记
                # 「已冻结」审计、不为不存在的冻结条目发起机器冻结 arbiter
                # 派发（arbiter 侧将排查不到冻结现场）。
                self.logger.warning(
                    "state_machine",
                    f"freeze_for_human: '{spec_name}' 冻结写盘失败"
                    f"（SPEC 缺失或被并发删除），冻结未落盘 — 跳过"
                    f"静默冻结审计与机器冻结 arbiter 派发",
                )
                return False
            # 无告警回调=静默冻结：必须有审计痕迹（None 仅允许单测；生产
            # 通过 fenixd._build_human_alert_callback / pm_engine
            # ._send_human_escalation_alert 注入非 None 回调，缺省
            # 回调使 helper 退回静默冻结违反「冻结必告警」不变式）
            self.logger.error(
                "state_machine",
                f"FREEZE WITHOUT ALERT: '{spec_name}' frozen for human "
                f"(signal_type={signal_type}) but no alert_callback supplied — "
                f"静默冻结（仅单测允许，生产 MUST 提供非 None 回调）",
            )
            self._notify_arbiter_machine_freeze(
                spec_name=spec_name, signal_type=signal_type, severity=severity,
                description=description, evidence=evidence,
                recommended_action=recommended_action,
            )
            return ok
        try:
            alert_callback(
                spec_name=spec_name,
                signal_type=signal_type,
                severity=severity,
                description=description,
                evidence=evidence,
                recommended_action=recommended_action,
            )
        except Exception as e:
            # 告警失败不得回滚冻结本身（冻结状态已落盘）——记录审计后
            # 静默继续（与既有人工升级告警写入的 try/except 容错一致）
            self.logger.warning(
                "state_machine",
                f"冻结人工升级告警发送失败 '{spec_name}'（signal_type="
                f"{signal_type}，非阻塞）: {e}",
            )
        # add-arbiter-lane 1.1：机器冻结咽喉的 Arbiter 派发（回调解耦）。
        # 告警回调之后触发——同签名会再经 _send_human_escalation_alert 咽喉
        # 报一次，lane 侧 dedup 保证只派发一次（alert 落地后补绑告警）；
        # enabled=false 时回调内部短路零写入（s8 关闭态零侵扰）。派发失败
        # 不回滚冻结（与上方告警容错同口径）。
        self._notify_arbiter_machine_freeze(
            spec_name=spec_name, signal_type=signal_type, severity=severity,
            description=description, evidence=evidence,
            recommended_action=recommended_action,
        )
        return ok

    @staticmethod
    def _notify_arbiter_machine_freeze(*, spec_name: str, signal_type: str,
                                       severity: str, description: str,
                                       evidence: str, recommended_action: str) -> None:
        """冻结咽喉的 Arbiter 派发回调（未注册时零开销直返——关闭态等价）。"""
        hook = _ARBITER_FREEZE_HOOK
        if hook is None:
            return
        try:
            hook(
                spec_name=spec_name,
                signal_type=signal_type,
                severity=severity,
                description=description,
                evidence=evidence,
                recommended_action=recommended_action,
            )
        except Exception as e:
            # 触发面故障不回滚冻结本身；无 logger 的病态装配下静默（hook
            # 内部已自带显式报错留痕路径，此处是最后防线）
            try:
                import logging

                logging.getLogger("fenixd.state_machine").warning(
                    "arbiter 冻结派发回调异常（非阻塞）: %s", e,
                )
            except Exception:
                pass

    def mark_frozen_hold(self, spec_name: str, error: str = "") -> bool:
        """冻结终止的独立保持标记写入（add-freeze-stop-inflight-agents D3）。

        调用方：dispatch 侧的 frozen_terminated=True 结果收口（queue /
        fast_track / repair_lane / verification，与既有 cancelled 分支并列）。

        单次原子写 ``{_frozen_hold: True, _cancelled_hold: False, error}``：
        - MUST NOT 改 status（保持 blocked——冻结期间由 frozen 字段挡住一切派发）；
        - MUST NOT 清 branch / implementer_run（解冻续做判定依据）；
        - MUST 清 _cancelled_hold（与取消保持**互不读写**：冻结终止路径先清
          后者，避免解冻后恢复链路按取消保持跳过）。
        error 保留口径（code-review item 3b71b920920b；非空一律追加不覆盖
        收敛 code-review 5a02f634a3f4）：既有 error 非空时**不整段覆盖**
        （无论是否已带冻结痕迹），改为在其后以「 · 」追加本次终止原因——
        「原状态 X」是 parse_orig_status 解冻还原
        的解析锚点（testing/reviewing 冻结的 spec 据此还原，缺失即误回退
        ready）、冻结前缀是 admin 豁免判据，均不得被终止文案抹掉；不带痕迹
        的非空 error（如 judge 重跑超限 / 全场景同因失败等冻结文案）同样
        追加，冻结原因不被终止文案抹掉；分隔符用
        「 · 」与既有冻结文案字段分隔形态一致，且保证「原状态 X」值 token
        后总有空白/可 rstrip 边界，不被追加文本粘连导致解析回退。既有
        error 非空时以「 · 」追加本次终止原因、仅空白时首写本次文案
        （缺省 ``_frozen_hold flagged``）。
        形态约束（tests/test_cancel_holdstate_recovery.py 静态守卫）：MUST 写
        ``_frozen_hold: True`` 并**清** ``_cancelled_hold`` 为 False，而非两字段
        同写 True——全库取消保持写点字面命中恰为 6 处（守卫要求），
        新增该字面即红灯。

        prev_error 快照与 error 回写收进同一 ``.STATE.md.lock`` 临界区
        （code-review 92cf6f8ce875，与 freeze_spec/unfreeze_spec 的锁内锚点
        复核同口径）：update_spec 的单条目写语义在此显式展开（_mutate_locked
        + _apply_updates_entry + _log_update_applied，无第二份实现），锁内取
        最新 error 拼接——锁外快照与落盘之间的窗口内并发写者（人工 unfreeze
        等）对 error 的改写不再被陈旧 prev_error 拼出的 new_error 盲写覆盖。
        锁内不落日志（持锁窗口不含 I/O），防御出口带出锁外留痕。
        """
        stop_reason = error or (FROZEN_HOLD_FIELD + " flagged")
        applied: dict = {}
        frozen_cleared: dict = {}

        def _mutate(specs):
            fresh = specs.get(spec_name)
            if fresh is None:
                return False, False
            if not fresh.get(FROZEN_FIELD):
                # 防御（与 unfreeze_spec 锚点复核同源的并发口径）：条目在窗口内
                # 已被并发解冻（frozen 已清）时，MUST NOT 把 _frozen_hold 连同
                # 含「原状态 X」的冻结旧文案回写到已解冻条目上——放弃本写。
                frozen_cleared["aborted"] = True
                return False, False
            prev_error = str(fresh.get("error") or "")
            if prev_error:
                # 非空一律追加不覆盖（code-review 5a02f634a3f4，收敛上方
                # docstring「仅空白才写本次文案」约定）：带冻结痕迹（「原状态
                # X」/冻结前缀）的 error 追加保解析锚点与 admin 豁免判据；
                # 不带痕迹的非空 error（如 judge 重跑超限 / 全场景同因失败等
                # 冻结文案）同样追加——冻结原因不被终止文案整段覆盖丢失排障
                # 依据。
                new_error = f"{prev_error} · {stop_reason}"
                if len(new_error) > FROZEN_HOLD_ERROR_MAX_LEN:
                    # fbcd762aa87e：追加后超限即截断中段——头部保留冻结锚点
                    # 子串（「原状态 X」/冻结前缀，解冻判定与告警文本契约的
                    # 匹配面都在头部），尾部保留最近一次终止原因，中段历史
                    # 以占位标注，防「解冻→再冻结→再终止」循环下 error 无界
                    # 增长（STATE.md 行膨胀 + 告警/面板渲染可读性劣化）。
                    # stop_reason 取自调用方 error 实参（judge/provider 错误
                    # 原文等动态长文本），同样无界——尾段按「MAX_LEN - 前缀
                    # 实长」预算裁剪，保证任何输入下 new_error 不超上限
                    # （code-review 60c30c90852d）。
                    _trunc_prefix = (
                        f"{prev_error[:FROZEN_HOLD_ERROR_HEAD_KEEP]} …"
                        f"（冻结终止历史已截断）… · "
                    )
                    new_error = _trunc_prefix + stop_reason[
                        : max(0, FROZEN_HOLD_ERROR_MAX_LEN - len(_trunc_prefix))
                    ]
            else:
                # 仅既有 error 为空白时才写本次文案。stop_reason 同样取自
                # 调用方 error 实参（judge/provider 原文等动态长文本），
                # 首写路径同样无界——同按 FROZEN_HOLD_ERROR_MAX_LEN 头部
                # 封顶（code-review 3f9dcc902b0e；prev_error 为空白时无
                # 既有冻结锚点需保留，首 300 字符头段在后续追加截断时
                # 仍按 HEAD_KEEP 保留），使「任何输入下 new_error 不超
                # 上限」对追加/首写两分支均成立。
                new_error = stop_reason[:FROZEN_HOLD_ERROR_MAX_LEN]
            found = self._apply_updates_entry(
                specs,
                spec_name,
                {
                    FROZEN_HOLD_FIELD: True,
                    "_cancelled_hold": False,
                    "error": new_error,
                },
                applied,
            )
            return found, found

        if not self._mutate_locked(_mutate):
            if frozen_cleared.get("aborted"):
                self.logger.warning(
                    "state_machine",
                    f"mark_frozen_hold skip: spec '{spec_name}' 已在窗口内被并发"
                    f"解冻（frozen 已清除）——放弃 _frozen_hold 写入，防冻结旧"
                    f"文案回写已解冻条目",
                )
            else:
                self.logger.warning("state_machine", f"SPEC not found: {spec_name}")
            return False
        self._log_update_applied(spec_name, applied)
        return True

    def unfreeze_spec(self, spec_name: str, status: str = None,
                      project_root=None, worktree_manager=None) -> bool:
        """解除人工冻结。status 给定时同时恢复到该状态（绕过冻结保护）。

        解冻即人工裁决完成——重启重验计数一并清零（fix-daemon-lifecycle-races
        D3），使人工放行后的重验预算重新从零起算。error 与 frozen_until
        （定时解冻目标，add-spec-scheduling-controls D3）随解冻一并清除，
        保证恢复后 spec 回到「无 error、无冻结残留」的干净可调度态。

        add-freeze-stop-inflight-agents D4/2.5（续做接线）：若该 spec 带
        ``_frozen_hold: True``（曾被冻结终止、现场已保全）且 project_root /
        worktree_manager 均传入，走 ``_resolve_preserved_branch`` 共享判定
        （与 _recovery_preserve_spec 同源、零漂移）：
        - 判定通过（分支在册 + 相对解析基线有未合并提交 + 载体可用）→ 同一
          原子写保留 branch/implementer_run、置 ``_recovery_resume: True``、
          清 ``_frozen_hold``，status 用解析出的原状态——dispatch 拾取后在
          保留分支上 resume 续做，而非从零新建分支。
        - 判定不通过（无 branch / 零提交 / 载体不可用）→ 清 ``_frozen_hold``、
          不置 ``_recovery_resume``、走普通重派，并 WARNING 留痕降级原因。
        锚点回写在 ``.STATE.md.lock`` 锁内以最新条目复核（与 freeze_spec 同一
        口径）：续做判定依据的锁外快照若已在窗口内被并发改写/清空，则放弃
        branch/implementer_run 回写并 WARNING 留痕，防陈旧锚点复活
        （fenix-fix f5a17d596717）。
        ``_frozen_hold`` 缺失（从未被冻结终止）时行为与改动前逐位一致。
        """
        entry = self.read_one(spec_name) or {}
        frozen_hold = bool(entry.get(FROZEN_HOLD_FIELD))
        # 纯归因停泊豁免（evo-pure-attribution-parking-recovery-guard 2.2）：
        # 停泊态（`_frozen_hold=True` 且 `frozen` 不在场，spec_is_parked 单点
        # 判定）是框架有意等待态而非「冻结终止现场保全」——unfreeze 退出
        # MUST NOT 走 `_resolve_preserved_branch` 保留分支续做子路径（该子
        # 路径以 _frozen_hold 为「冻结终止现场保全」依据），按普通解冻清理
        # + 重派退出（下方 updates 集已含 _frozen_hold=False 与各计数清零）。
        # 仅 frozen 在场的真冻结终止才解析续做。
        parked = spec_is_parked(entry)
        if parked:
            self.logger.info(
                "state_machine",
                f"Unfreeze parking exit: spec '{spec_name}' 为纯归因停泊态"
                f"（_frozen_hold 置位且 frozen 不在场）— 不走保留分支续做，"
                f"按普通解冻清理 + 重派退出",
            )
        # 续做解析先行：判定通过时覆盖 status/branch/implementer_run 的
        # 解冻目标（同一原子写），未命中时保持普通解冻清理集。
        resume_status = None  # 仅续做判定通过时设为解析出的目标状态
        resume_branch = None
        resume_impl_run = None
        # fix-relocation-writeback-layer D6（Task 7.1）：保留判定 MUST NOT 以
        # 「调用方是否显式传上下文」为前置条件。实测（2026-09-22，add-code-
        # review-auto-fix）：裸 ``unfreeze_spec(name, status=…)``（人工操作/
        # 定时解冻/scheduled）会整段跳过续做解析，``_frozen_hold`` 随解冻被清 →
        # 下一轮 ``find_branches_by_spec`` 不再枚举保留分支 → dispatch 落
        # 「新轮次派发清除旧锚点」从 main 新建分支（6 提交/48 勾选的实现被弃）。
        # 未显式传入时自解析：STATE.md 位于 ``<project_root>/.fenix/STATE.md``，
        # worktree_manager 以 Dashboard 解冻（admin_actions）同参形态自构造。
        # 判据分支不可达（自解析失败）才降级，且 MUST 落 WARNING——绝无静默。
        if frozen_hold and not parked and (
            project_root is None or worktree_manager is None
        ):
            _auto_root = None
            try:
                _auto_root = self.state_path.parent.parent
                if project_root is None:
                    project_root = _auto_root
                if worktree_manager is None:
                    from core.config import ConfigLoader
                    from core.worktree_manager import WorktreeManager

                    # worktree 基目录与 daemon 同源（code-review item
                    # c191dc5dd4ce）：按 worktree.base_dir 配置拼项目根（用户级
                    # +项目级深合并后点号读取，与 fenixd.py 同参），缺省
                    # .claude/worktrees。此前恒取 .fenix 会把载体重建的续做
                    # worktree 建进运行时状态目录，脱离 daemon 按基目录枚举的
                    # stale_sweep/cleanup 管理面。配置解析失败由外层 except
                    # 降级（已有 WARNING 留痕）。
                    worktree_manager = WorktreeManager(
                        base_dir=_auto_root / ConfigLoader.get(
                            ConfigLoader.resolve_config(_auto_root),
                            "worktree.base_dir",
                            ".claude/worktrees",
                        ),
                        project_root=_auto_root,
                        logger=None,
                    )
            except Exception as _e:
                self.logger.warning(
                    "state_machine",
                    f"Unfreeze resume degrade: spec '{spec_name}' 带 _frozen_hold "
                    f"但续做上下文自解析失败（project_root={_auto_root}: {_e}）"
                    f"——保留判定不可达，清标记走普通重派（从零）",
                )
        if (
            frozen_hold
            and not parked
            and project_root is not None
            and worktree_manager is not None
        ):
            _resolved_branch, _wt = self._resolve_preserved_branch(
                spec_name, entry, project_root, worktree_manager,
                context="Unfreeze resume",
            )
            if _wt is not None:
                resume_status = _resolved_branch and (
                    status or SpecStatus.READY)
                resume_branch = _resolved_branch
                resume_impl_run = entry.get("implementer_run")
                self.logger.warning(
                    "state_machine",
                    f"Unfreeze resume: spec '{spec_name}' 冻结终止现场已保全，"
                    f"在保留分支 '{resume_branch}' 上续做（_recovery_resume），"
                    f"worktree={_wt}",
                )
            elif _resolved_branch is not None:
                # Task 7.2：分支命名空间枚举命中但载体三态暂不可用（worktree
                # 被实现 run 占用等）——MUST NOT 因载体缺失整体丢弃分支锚点：
                # 仍记录续做分支 + _recovery_resume，dispatch 拾取后按既有
                # resolve_resume_site 三态自行重建/重试载体（载体是续做的执行
                # 细节，锚点丢失才是不可逆损失——worktree 清理后锚点不再被
                # 枚举，实现成果被弃从零重做）。
                resume_status = status or SpecStatus.READY
                resume_branch = _resolved_branch
                resume_impl_run = entry.get("implementer_run")
                self.logger.warning(
                    "state_machine",
                    f"Unfreeze resume: spec '{spec_name}' 保留分支 "
                    f"'{_resolved_branch}' 命中但载体暂不可用——仍记录续做分支"
                    f"锚点（branch + _recovery_resume），由 dispatch 续做路径"
                    f"按 resolve_resume_site 三态重建载体",
                )
            else:
                self.logger.warning(
                    "state_machine",
                    f"Unfreeze resume degrade: spec '{spec_name}' 带 _frozen_hold "
                    f"但保留判定未通过（分支缺失/零提交/载体不可用）——清标记走 "
                    f"普通重派（从零）",
                )
        elif frozen_hold and not parked:
            # Task 7.1：自解析后判据分支仍不可达（project_root/worktree_manager
            # 均不可得）——显式告警降级，杜绝静默丢弃保留分支锚点。
            self.logger.warning(
                "state_machine",
                f"Unfreeze resume degrade: spec '{spec_name}' 带 _frozen_hold "
                f"但续做上下文不可得（project_root/worktree_manager 均不可用）"
                f"——保留判定不可达，清标记走普通重派（从零）",
            )
        updates: dict = {FROZEN_FIELD: False}
        # WIP 等待标志复位（与 _recovery_preserve_spec / boot 复位写点同款清
        # 除写点）：冻结写点（freeze_spec/mark_frozen_hold）均不清该标志，且
        # 冻结期间 status=blocked 使 _apply_updates_entry 的 implementing→ready
        # 中央清除不触发——解冻不清则陈旧标志随落 ready/续做进入下一轮，
        # dispatch 在周期消费者清账前把 spec 派回 implementing（ready→implementing
        # 写点亦不清标志）时，下一拍 _recheck_wip_deferred_merges 会按
        # 「implementing+带标志」触发 merge-only 重试，把在飞实现 run 的半成品
        # 分支过早合入主树。续做 resume 与普通解冻两路径共用本 updates（同一
        # 原子写），「implementing + _wip_gate_deferred ⇒ 无在飞实现 run」
        # 不变式在解冻链同样成立。
        updates["_wip_gate_deferred"] = False
        if status is not None and resume_status is None and not (frozen_hold and resume_branch):
            updates["status"] = status
        resume_anchors: dict = {}
        if resume_branch is not None:
            updates["status"] = resume_status
            # dispatch 层据此识别「解冻续做」路径：在保留分支的 worktree 内
            # resume，而非从零新建分支（与 _recovery_preserve_spec 同源输出）。
            updates["_recovery_resume"] = True
            # 锚点不在此处进 updates（fenix-fix f5a17d596717，与 freeze_spec
            # 的 code-fix d266d19c4860 同一口径）：本方法的锁外 read_one 快照
            # 与落盘之间隔着 _resolve_preserved_branch 的 git 子进程（窗口可达
            # 秒级），期间其他写者（dashboard/admin 处置/恢复链）若已改写或
            # 清空锚点，锁外旧值会在本写中复活。回写载荷是 git 解析出的
            # resume_branch（快照 branch 缺失时来自命名空间枚举），不能改写
            # 成锁内最新值，故收进 _mutate_locked 的锁内回调：以最新条目复核
            # 快照锚点未变才并入（见下方 _mutate），git 子进程保持在锁外。
            resume_anchors = {
                "branch": resume_branch,
                "implementer_run": resume_impl_run,
            }
        updates[FROZEN_HOLD_FIELD] = False
        # 计数清零并入同一原子写，避免解冻后残留计数立即再次触发冻结
        updates[VERIFY_REDO_COUNT_FIELD] = 0
        # add-verdict-credibility-gate / design D6：inconclusive 循环计数同样
        # 随人工解冻清零——人工处置后 blocked-env 轮次从 1 重新计数（与
        # _verify_redo_count 同语义，B6「恢复尊重暂停标记」闭环的人工侧）。
        updates[INCONCLUSIVE_ATTEMPTS_FIELD] = 0
        # add-verify-parallel-backoff / design D2：降档并行度与
        # _inconclusive_attempts 完全同生命周期——人工解冻同轮清 override，
        # 重验从配置并行度重新开始，不留降档残留。
        updates["_verify_parallel_override"] = None
        # add-blocked-reverify-lane D3：env 阻塞轮次随人工解冻清零——人工处置
        # 后 env 轮次从 1 重新计数（与 _verify_redo_count/_inconclusive_attempts
        # 人工解冻清零同款，同一原子写）。其余中间转换（admin 处置复位、daemon
        # 恢复、fix 链）一律不清零，保证「第 2 次阻塞即冻结转人工」可达。
        updates[ENV_BLOCK_ROUNDS_FIELD] = 0
        # evo-verify-infra-retry-lane D2：infra-retry 专用连续重派计数随人工解冻
        # 清零——否则达预算升级冻结→人工解冻后首轮 prepare 失败即立即再升级，
        # 「缺省 2 次廉价重派」预算不可再得（与 ENV_BLOCK_ROUNDS_FIELD 同款
        # 「同一原子写清零」；其余中间转换一律不清零）。
        updates[VERIFY_INFRA_RETRY_STREAK_FIELD] = 0
        # fix-redispatch-loop-governance D3.5：同因重派熔断计数随人工解冻清零——
        # 人工处置后同因重试从零起算（与 VERIFY_REDO_COUNT_FIELD /
        # _inconclusive_attempts / ENV_BLOCK_ROUNDS_FIELD 同款「同一原子写清零」）。
        updates[REDISPATCH_SAME_CAUSE_STREAK_FIELD] = 0
        updates["_redispatch_cause_fp"] = None
        # 机器冻结来源标记随解冻清理（2026-11-01）：防 machine 解冻后人工
        # 重冻结被回扫按陈旧标记误判为机器冻结（与上方各清零同一原子写）。
        updates["_frozen_source"] = None
        updates["_frozen_signal_type"] = None
        # 全场景同因失败哨计数随人工解冻清零（与上方各验证计数同一原子写）：
        # admin 按推荐动作「拨回 implemented 重验」/解冻人工修复后，同因失败
        # 观察窗从 1 重新起算；否则解冻后首轮同因失败 attempts 即 ≥4 立即
        # 再次 blocked，「连续 3 轮」承诺落空。
        updates[UNIFORM_FAIL_ATTEMPTS_FIELD] = 0
        # fix-recovery-path-blockers D4：场景原地修复预算耗尽轮次随人工解冻
        # 清零——人工解冻是唯一人工裁决出口（对齐 _env_block_rounds 既有语义），
        # 解冻后重新获得「首次耗尽排程重验 → 再次耗尽升级」的完整体验；其余
        # 中间转换（admin 处置复位 / daemon 恢复 / fix 链）一律不清零。
        updates[SCENARIO_REPAIR_EXHAUSTED_FIELD] = 0
        # Recovery 防重放记账随人工解冻清零/清除（evo-pure-attribution-
        # parking-recovery-guard 2.2，同一原子写）：人工处置是新验证 episode
        # 的起点，旧失败结论的「已复核重验」记账不得跨人工裁决存活——否则
        # 解冻后指纹恰未变的首轮 Recovery 触发即被守卫跳过（复核豁免失效）。
        updates[REPLAY_GUARD_FP_FIELD] = None
        updates[REPLAY_GUARD_REVERIFIED_FIELD] = 0
        # fix-worktree-lock-release-degrade-gate D4：legacy 连续降级熔断计数
        # 随人工解冻清零（对齐 _env_block_rounds「人工解冻是唯一人工裁决出口」
        # 同口径，同一原子写）——解冻后重新获得「首次失败降级 → 第二次熔断」
        # 的完整体验；其余中间转换（daemon 恢复 / fix 链）一律不清零。
        updates[LEGACY_DEGRADE_STREAK_FIELD] = 0
        updates[LEGACY_DEGRADE_LAST_REASON_FIELD] = None
        # inconclusive 重验窗口预算隔离双字段与去重旗标随人工解冻一并清零/
        # 清除（与 verified 落定清零点、admin 人工复位清单同款）：否则
        # episode 中途人工冻结→解冻后，独立计数器从旧值续涨很快到顶、
        # dedup 旗标命中使升级告警被吞且 judge 派发被永久拦停。
        updates[JUDGE_INCONCLUSIVE_DISPATCHES_FIELD] = 0
        updates[IN_INCONCLUSIVE_REVERIFY_FIELD] = False
        updates[JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD] = False
        # 同 spec 2.2：级一签名比较基准随人工解冻一并清零（与 _inconclusive_
        # attempts 同生命周期承诺、admin reset_verification 清零清单同款，
        # code-review item 7ab18a37d3a2）——inconclusive_loop SIGNAL 指引人工
        # 「unfreeze 并清 _inconclusive_attempts，后续轮次从 1 重新计数」；
        # 残留基准会把解冻后首个 blocked-env 轮次（attempts=1）的同签名失败
        # 误判「环境未变化」直接提前升级停车，绕过计数上限的保守承诺。清零
        # 后首轮按「上一轮签名未知」保守走计数上限（读侧对 None 归一空串）。
        updates[LAST_INCONCLUSIVE_SIGNATURE_FIELD] = None
        # fix-unfreeze-judge-counter-reset D1/D2：judge 重跑计数与 hard cap
        # 冻结旗标随人工解冻成对清零/清除（与上方各验证计数同一原子写）——
        # 只清计数不清旗标则递增恒失效、judge 预算失明；只清旗标不清计数则
        # 解冻后首轮派发 6 > 5 立即原样再冻（2026-10-27 19:17 add-command-center
        # 监视期实证）。解冻后 judge 派发门从 0 重新起算（0+1=1 ≤ 上限），
        # judge_rerun_cap 冻结的人工裁决出口可达。
        updates[JUDGE_RERUN_COUNT_FIELD] = 0
        updates[JUDGE_CAP_FROZEN_FIELD] = False
        # evo-judge-rerun-cap-repair-exempt 1.1：修复推进豁免旗标与消费计数
        # 随人工解冻成对清零/清除（与上方 judge 两键同族清零点，同一原子写）
        # ——解冻即新验证 episode 起点，豁免额度从零起算。「旗标不接人工通道」
        # 指置位方向（MUST NOT 人工置 True，置位点唯一 = 修复申报受理记账），
        # 人工解冻清零是既有终态清零点、非置位通道。
        updates[JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD] = False
        updates[JUDGE_CAP_EXEMPT_USED_FIELD] = 0
        # unfreeze-retry-counter-reset 1.1：调度重试计数随人工解冻清零（与
        # judge 两键先例同构、同一原子写）——解冻即给 spec 完整的新重试预算，
        # 冻结前累计的 _retry_count 残留会使解冻后首轮失败 bump 到 N+1
        # ≥ max_retries 立即按越限形态再冻结（2026-11-08~10 cloud-phone
        # 4/3→5/3→6/3 连环冻结实证），人工放行出口形同虚设。解冻后派发门
        # 从 0 重新起算（0+1=1 ≤ 上限），首轮失败计数从 1 开始。
        # [fenix-ignore:f4e0dc5cc430] 非缺陷：评审耗尽冻结（_freeze_for_review_exhaustion）经 freeze_for_human 的 extra_updates 已在同一原子写清零 _review_attempts，冻结落地即 0，解冻后派发门读 0 正常重派，无需并入本清零集。
        updates["_retry_count"] = 0
        # fix-judge-budget-counters-alignment D3：修复申报计数留痕三字段随人工
        # 解冻清零（与 _judge_rerun_count 同族清零点，同一原子写）——解冻重开
        # 修复通道后申报历史从零起算，旧周期计数不污染下一轮告警取数。
        updates[JUDGE_REPAIR_CLAIMS_FIELD] = 0
        updates[JUDGE_REPAIR_REJECTED_FIELD] = 0
        updates[JUDGE_REPAIR_LAST_SUMMARY_FIELD] = None
        # fix-scheduled-reverify-survive-restart D1：排程重验等待态三字段随
        # 人工解冻清零（清零集单点 REVERIFY_STATE_RESET_FIELDS，同一原子写）
        # ——解冻即人工裁决完成，重验日程一并作废；仍未来的
        # _dispatch_backoff_until 残留同步清除，防解冻后的 spec 留在
        # 探测静默/派发退避窗内。
        updates.update(REVERIFY_STATE_RESET_FIELDS)
        updates["error"] = None
        updates[FROZEN_UNTIL_FIELD] = None
        # update_spec 的单条目写语义在此显式展开（与 freeze_spec 同款：
        # _mutate_locked + _apply_updates_entry + _log_update_applied，无第二份
        # 实现）：锚点复核 MUST 在 .STATE.md.lock 锁内基于最新条目进行，故不能
        # 走 update_spec 的盲写封装。锁内不输出日志（持锁窗口不含 I/O），
        # 复核失败经 anchor_recheck 带出锁外留痕。
        applied: dict = {}
        anchor_recheck: dict = {}

        def _mutate(specs):
            if resume_anchors:
                # 快照锚点复核口径收敛到共享 helper（code-review 6e8fb8190679）；
                # 失败策略（放弃锚点回写、解冻照常推进）留在本调用方分支。
                fresh, matched = self._anchor_recheck_locked(
                    specs, spec_name, entry, ("branch", "implementer_run")
                )
                if matched:
                    updates.update(resume_anchors)
                else:
                    anchor_recheck["snapshot"] = entry
                    anchor_recheck["fresh"] = fresh
            found = self._apply_updates_entry(specs, spec_name, updates, applied)
            return found, found

        if not self._mutate_locked(_mutate):
            self.logger.warning("state_machine", f"SPEC not found: {spec_name}")
            return False
        if anchor_recheck:
            _snap = anchor_recheck["snapshot"]
            _fresh = anchor_recheck["fresh"]
            self.logger.warning(
                "state_machine",
                f"Unfreeze anchor recheck: spec '{spec_name}' 的 branch/"
                f"implementer_run 锚点在续做判定后被并发改写（快照 branch="
                f"{_snap.get('branch')!r}/implementer_run="
                f"{_snap.get('implementer_run')!r} → 最新 branch="
                f"{_fresh.get('branch')!r}/implementer_run="
                f"{_fresh.get('implementer_run')!r}）——放弃锚点回写，"
                f"防陈旧锚点复活",
            )
        self._log_update_applied(spec_name, applied)
        return True

    def add_spec(self, spec_name: str, entry: dict) -> bool:
        """Add a new SPEC entry. Returns False if already exists.

        原子性（D1/D2）：存在性查重与插入在同一把 ``.STATE.md.lock`` 内完成。
        查重与写盘分处锁外时，两个并发 add 会各持「尚无该条目」的快照整体回写，
        后写者把先写者刚注册的 spec 整条抹掉（同源丢失更新）。

        入参 ``entry`` 不会被原地改写：默认字段补齐在内部副本上进行，
        调用方传入的 dict 保持原样。
        """
        added: dict = {}

        def _mutate(specs):
            if spec_name in specs:
                return False, False
            # 先拷贝再补齐默认字段：MUST NOT 原地改写调用方传入的 entry
            # （否则共享 dict 的调用方会在返回后看到隐式注入的键）。
            # 注意副本须换名（闭包内同名重绑定会让 entry 变局部名，RHS 求值
            # 即 UnboundLocalError）。
            new_entry = dict(entry)
            new_entry.setdefault("status", SpecStatus.DRAFTED)
            # status 值域守卫（code-review d6738d1c310b）：非法 status 原样落盘
            # 会被读侧 _admit_entry 连同条目（branch/run 锚点与预算计数）整条
            # 丢弃（与 _apply_updates_entry 同名守卫同一根因）。拒写非法字段、
            # 回落 drafted 默认，条目其余字段照常写入；原始值带出锁外 WARNING
            # （锁内不落日志）。
            if new_entry["status"] not in SpecStatus.ALL:
                added["rejected_status"] = new_entry["status"]
                new_entry["status"] = SpecStatus.DRAFTED
            new_entry.setdefault("priority", 5)
            # priority 形状归一（code-review item 18afef1d8d99）：调用方传入
            # 非整型 priority 不得原样落盘（详见 _normalize_priority_int）。
            new_entry["priority"] = _normalize_priority_int(new_entry["priority"])
            # created 形状归一（code-review item b8c465861383 + 428c1e7fa44c）：
            # 单源 _normalize_created_str——缺失与显式 None（setdefault 不
            # 替换已存在的 None 键）同口径置当前时间（与既有 created 生成
            # 方式同源）；非 str 真值（如 int 时间戳）原样落盘会让下一次
            # serialize 的 sorted(_spec_sort_key) 在 str 与 int 比较时抛
            # TypeError，中断本次 STATE.md 全量回写，str() 强转收口
            # （与 priority 归一先例同款），不抛异常拒绝。
            new_entry["created"] = _normalize_created_str(new_entry.get("created"))
            new_entry.setdefault("updated", datetime.now(timezone.utc).isoformat())
            new_entry.setdefault("implementer_run", None)
            new_entry.setdefault("tester_run", None)
            new_entry.setdefault("branch", None)
            new_entry.setdefault("error", None)
            new_entry.setdefault("depends_on", None)
            # depends_on 形态归一（单源 _normalize_depends_on）：调用方（如
            # 立项流程）传列表形态时与读侧同口径归一为规范逗号串——原样落盘
            # 会在下一次 STATE.md 往返中固化列表形态，读侧消费点解析出脏名
            # （同 priority 形状归一先例，code-review item 18afef1d8d99）。
            new_entry["depends_on"] = _normalize_depends_on(new_entry["depends_on"])
            new_entry.setdefault("reviewer_run", None)
            new_entry.setdefault("_review_attempts", 0)

            # serialize 白名单外普通命名键的显性化（code-review bdaa3734f628，
            # 与 _apply_updates_entry 的 _dropped_keys 收集同口径，成员判定
            # 同源 StateParser.SERIALIZED_FIELD_SET）：调用方传入 entry 中既
            # 不在固定字段表也无下划线前缀的键，本次内存写可见，但 STATE.md
            # 全量回写时会被 serialize 静默丢弃——收集带出锁外 WARNING（锁内
            # 不落日志），不改变丢弃行为。
            dropped = sorted(
                k for k in new_entry
                if not k.startswith("_") and k not in StateParser.SERIALIZED_FIELD_SET
            )
            if dropped:
                added["dropped_keys"] = dropped

            specs[spec_name] = new_entry
            added["status"] = new_entry["status"]
            return True, True

        if not self._mutate_locked(_mutate):
            self.logger.warning("state_machine", f"SPEC already exists: {spec_name}")
            return False
        if "rejected_status" in added:
            # code-review d6738d1c310b：非法 status 拒写留痕（收集点在锁内
            # _mutate，此处锁外输出）。
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的新增 entry 含非法 status="
                f"{added['rejected_status']!r}（合法值域 SpecStatus.ALL）"
                f"——已拒写该字段并回落 drafted 默认，其余字段照常写入",
            )
        if "dropped_keys" in added:
            # code-review bdaa3734f628：白名单外普通命名键留痕（收集点在锁内
            # _mutate，此处锁外输出）。
            self.logger.warning(
                "state_machine",
                f"SPEC '{spec_name}' 的新增 entry 含 serialize 固定字段表外且无"
                f"下划线前缀的键 {added['dropped_keys']}——本次内存写可见，但 "
                f"STATE.md 全量回写时会被静默丢弃（读写口径不对称，仅显性化"
                f"不改变丢弃行为）",
            )
        self.logger.info(
            "state_machine", f"Added SPEC '{spec_name}'", {"status": added["status"]}
        )
        return True

    def remove_spec(self, spec_name: str) -> bool:
        """Remove a SPEC entry atomically. Returns True if removed, False if absent.

        唯一不变式：读取-剔除-写回在 ``.STATE.md.lock`` 的 flock 内完成，故并发
        写者 MUST NOT 以陈旧快照整体回写而复活该条目（锁外快照的旧实现做不到
        这一点——design D2 已指出原 docstring 的该声明与实现不符）。

        **注意**：本方法只保证 STATE.md 自身的一致性。删除与目录归档
        （spec/changes → spec/archive）是两次独立系统操作，二者的一致性由调用方
        负责（add-spec-priority-and-delete-api 的既有契约）。
        """
        def _mutate(specs):
            if spec_name not in specs:
                return False, False
            specs.pop(spec_name)
            return True, True

        if not self._mutate_locked(_mutate):
            self.logger.warning(
                "state_machine", f"Cannot remove nonexistent SPEC: {spec_name}"
            )
            return False
        self.logger.info("state_machine", f"Removed SPEC '{spec_name}'")
        return True

    def remove_spec_if(self, spec_name: str, predicate) -> bool:
        """带锁内谓词复核的条件删除变体（code-review item 4a307fb1c617）。

        与 ``remove_spec`` 同一把 ``.STATE.md.lock`` 临界区：剔除前以删除
        时刻的最新 entry 调用 ``predicate(entry)``，返回 False 即拒绝删除
        ——把「调用方快照判定 → 删除」窗口内的并发状态翻转（冻结/终态/
        锚定）复核收敛进锁内，与 CAS 条件写
        （``set_impl_budget_used_if_unchanged``）同范式。``predicate`` MUST
        保持纯函数（持锁窗口不含 I/O 与日志，同 ``_mutate_locked`` 约定）；
        豁免口径（随在库用法同步契约，code-review 6ef9a6926698）：数次
        ``is_dir``/``is_file``/``rglob`` 级轻量文件系统探测（如
        ``spec_has_content`` 锁内内容复核）可入谓词——重 I/O（子进程、
        网络、大目录遍历）与日志仍禁入，新增锁内探测须先论证同等轻量。

        Returns: True 表示复核通过且已删除；False 表示条目不存在或谓词
        拒绝（两种情况均未删除、未写任何字段）。
        """
        def _mutate(specs):
            if spec_name not in specs:
                return False, False
            if not predicate(specs[spec_name]):
                return False, False
            specs.pop(spec_name)
            return True, True

        if not self._mutate_locked(_mutate):
            # 谓词拒绝与条目缺失共用 False 出口：文案不宣称 nonexistent
            self.logger.warning(
                "state_machine",
                "Conditional remove not applied (absent or predicate"
                f" refused): {spec_name}",
            )
            return False
        self.logger.info("state_machine", f"Removed SPEC '{spec_name}'")
        return True

    # ── 归档清单迁出原语（add-archive-state-migration D2）──────────────

    def _render_archive_entry(self, spec_name: str, entry: dict) -> str:
        """把单个条目渲染为清单小节文本（``### name`` + 字段行，含结尾空行）。

        字段值经 ``_normalize_state_field_value`` 归一（与 StateParser.serialize
        同源引用，code-review item 273076531a83）：进程内 list/dict 形态迁出的
        条目（如未来 backfill/内存直迁路径）落紧凑 JSON 而非 Python repr，
        读回 parse_env_exemptions 才不会 fail-closed 静默失效。
        """
        lines = [f"### {_escape_state_value(spec_name)}"]
        for key, val in entry.items():
            lines.append(
                f"- {key}: {_escape_state_value(_normalize_state_field_value(val))}"
            )
        lines.append("")
        return "\n".join(lines) + "\n"

    def _render_archive_manifest(self, entries: Dict[str, dict]) -> str:
        """把整个清单渲染为完整文件文本（固定头 + 按名排序的小节）。"""
        parts = [_ARCHIVE_MANIFEST_HEADER]
        for name in sorted(entries):
            parts.append(self._render_archive_entry(name, entries[name]))
        return "".join(parts)

    def _atomic_write_text(self, path: Path, content: str):
        """temp 写盘 + fsync + rename 的原子文本替换（原子写机制单点实现，
        _write_all_locked 亦复用本方法落盘 STATE.md）。

        W2 收敛：实现单源于 core.fs_utils.atomic_write_text——mkstemp 唯一
        临时文件、replace 前刷缓冲并 fsync、fdopen 失败路径显式接管
        （cbb57806fbfd 纪律随平移上收单源）、rename 后刷父目录项（吞 EINVAL
        等目录 fsync 不支持的文件系统异常）逐条对齐；STATE.md 保持 mkstemp
        0600 不放宽（apply_mode=False 显式表达现行口径）。
        """
        atomic_write_text(path, content, apply_mode=False)

    def _upsert_archive_entry_locked(self, spec_name: str, entry: dict):
        """清单条目幂等写入（调用方 MUST 已持有 .STATE.md.lock）。

        - 同名小节不存在 → 追加写入（单次 write + fsync；文件缺失或为空
          文件时先写固定头）；
        - 同名小节已存在 → 解析既有清单后整体重写覆盖（消除重复小节，
          add-archive-state-migration design D2 幂等语义）。

        写失败（OSError）向上抛出，由 ``evict_spec`` 捕获后保持 STATE.md 不动。
        """
        path = self._archive_path
        if path.exists():
            existing = StateParser.parse(path, _ArchiveManifestParseLogger(self.logger))
            if spec_name in existing:
                existing[spec_name] = entry
                self._atomic_write_text(path, self._render_archive_manifest(existing))
                return
        # 文件缺失或存在但为空文件（size==0，如被外部工具截断/首次创建中断）
        # 均先写固定头，与 _render_archive_manifest 整文件渲染恒带头口径对齐
        # （code-review item 0a7aa68be249：此前只判 not exists()，空文件追加
        # 分支产出缺「请勿手工编辑」头的清单）。
        header = (
            _ARCHIVE_MANIFEST_HEADER
            if not path.exists() or path.stat().st_size == 0
            else ""
        )
        with open(path, "a", encoding="utf-8") as f:
            if header:
                f.write(header)
            elif path.stat().st_size > 0:
                # 既有内容未以换行收尾（外部手改）时补分隔，防止小节粘连
                with open(path, "rb") as rf:
                    rf.seek(-1, os.SEEK_END)
                    if rf.read(1) != b"\n":
                        f.write("\n")
            f.write(self._render_archive_entry(spec_name, entry))
            f.flush()
            os.fsync(f.fileno())
            # 新建清单文件时追加路径仅有数据 fsync，需补刷父目录项使新文件
            # 目录项与数据一同持久化（对齐 _atomic_write_text 与
            # admin_store._write_store 口径；内部吞 EINVAL 等目录 fsync
            # 不支持的异常）——否则「清单首次落盘 + STATE.md 已删条目」
            # 窗口掉电会双丢条目，落入 evict_spec 注释声称不可能的
            # 丢条目态（code-review item 095621784257）。
            fsync_parent_dir(path)

    def evict_spec(self, spec_name: str, archived_by: str = "ui") -> dict:
        """把 STATE.md 中该 SPEC 的条目迁出至归档清单 ``.fenix/STATE.archive.md``。

        迁出原语（add-archive-state-migration design D2）：在 ``.STATE.md.lock``
        的 flock 内原子完成「先清单、后活跃」两步——

        1. 锁内 ``read_all`` 重读校验：条目不在 → ``found: False`` 幂等返回
           （已迁出/从未存在，不报错、不改清单）；非终态（非 done/pushed）→
           拒绝迁出；空读撕窗重试耗尽上抛 ``StateReadTearError``（不以空快照
           得出「已迁出/未知」的假幂等结论，code-review e9ae04f7abee，调用方
           既有 fail-open 降级承担）；
        2. 先把条目（+ ``archived_at`` UTC ISO 与 ``archived_by``）写入清单
           （同名幂等覆盖，写入含 fsync）；
        3. 再经 ``_write_all_locked`` 重写 STATE.md 移除该条目。

        顺序理由：崩溃/异常窗口只允许出现「清单已有 + 活跃仍有」的双源中间态
        （读侧活跃优先、存量回填下一轮收敛），绝不允许「活跃已删 + 清单没有」
        的丢条目态。清单写入失败（OSError，含清单非 UTF-8 损坏时既有清单
        解析抛出的 UnicodeDecodeError）→ 返回失败且 STATE.md 不动；
        STATE.md 重写失败（OSError）→ 条目留活跃、清单已有副本（无害中间态，
        存量回填收敛）。

        Args:
            spec_name: 要迁出的 SPEC 名。
            archived_by: 迁出路径溯源，取值 ``auto``/``ui``/``cli``/``backfill``
                之一（编程错误直接 ValueError，不落失败 dict）。

        Returns:
            {"found": bool, "ok": bool, "archived_at": str|null,
             "archived_by": str|null, "error": str|null}
        """
        if archived_by not in ARCHIVED_BY_PATHS:
            raise ValueError(
                f"archived_by 仅允许 {ARCHIVED_BY_PATHS}，得到: {archived_by!r}"
            )
        not_found = {
            "found": False,
            "ok": False,
            "archived_at": None,
            "archived_by": None,
            "error": f"spec not in STATE.md (already evicted or unknown): {spec_name}",
        }
        lock_path = self._lockfile
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                # fail_on_tear（code-review e9ae04f7abee）：撕窗耗尽上抛，不
                # 以空快照把真实条目误判为「已迁出/未知」的假幂等结论。
                specs = self.read_all(fail_on_tear=True)
                if spec_name not in specs:
                    # 幂等：迁出已迁出/未知 SPEC 不报错、不改清单
                    return not_found
                entry = specs[spec_name]
                status = entry.get("status")
                if status not in TERMINAL_SPEC_STATUSES:
                    return {
                        "found": True,
                        "ok": False,
                        "archived_at": None,
                        "archived_by": None,
                        "error": f"仅终态 spec（done/pushed）可迁出，当前状态: {status}",
                    }
                evicted = dict(entry)
                archived_at = datetime.now(timezone.utc).isoformat()
                evicted["archived_at"] = archived_at
                evicted["archived_by"] = archived_by
                try:
                    self._upsert_archive_entry_locked(spec_name, evicted)
                except (OSError, UnicodeDecodeError) as e:
                    # 清单写入失败 → 条目留在 STATE.md（D2 顺序天然保证不丢）。
                    # UnicodeDecodeError 一并收口（code-review item
                    # 19c2bc1e01f3）：_upsert_archive_entry_locked 对既有清单
                    # StateParser.parse 走 read_text(encoding="utf-8")，清单
                    # 含坏字节时抛 UnicodeDecodeError（ValueError 子类、非
                    # OSError），不接住会穿透本方法的失败收敛契约。
                    self.logger.error(
                        "state_machine",
                        f"归档清单写入失败，条目保留在 STATE.md: {spec_name}: {e}",
                    )
                    return {
                        "found": True,
                        "ok": False,
                        "archived_at": None,
                        "archived_by": None,
                        "error": f"归档清单写入失败: {e}",
                    }
                specs.pop(spec_name)
                try:
                    self._write_all_locked(specs)
                except OSError as e:
                    # STATE.md 重写失败 → 条目留活跃、清单已有副本
                    #（无害双源中间态，存量回填下一轮收敛）
                    self.logger.error(
                        "state_machine",
                        f"STATE.md 重写失败，条目保留待回填收敛: {spec_name}: {e}",
                    )
                    return {
                        "found": True,
                        "ok": False,
                        "archived_at": archived_at,
                        "archived_by": archived_by,
                        "error": f"STATE.md 重写失败（条目保留，待回填收敛）: {e}",
                    }
                self.logger.info(
                    "state_machine",
                    f"Evicted SPEC '{spec_name}' to archive manifest",
                    {"archived_by": archived_by, "archived_at": archived_at},
                )
                return {
                    "found": True,
                    "ok": True,
                    "archived_at": archived_at,
                    "archived_by": archived_by,
                    "error": None,
                }
            finally:
                flock_release(lock_f)

    def remove_archived_entry(self, spec_name: str) -> bool:
        """从归档清单移除该 SPEC 的小节（软删除专用）。返回是否确有移除。

        在 ``.STATE.md.lock`` 的 flock 内执行（与迁出/回填的清单写入同锁，
        避免并发竞态，add-archive-state-migration design D6）。清单不存在或
        无该小节时返回 False（幂等，不动文件）。
        """
        lock_path = self._lockfile
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                path = self._archive_path
                if not path.exists():
                    return False
                # 与 evict_spec 同口径（code-review item 74dd11a681b5）：清单
                # 可能含坏字节（StateParser.parse 走 read_text(encoding="utf-8")
                # 抛 UnicodeDecodeError，ValueError 子类、非 OSError）或解析/
                # 重写遇 OSError——不接住会裸抛给直接调用方，穿透本方法的失败
                # 收敛契约。收敛为 False（幂等语义不变：清单未动、条目保留）。
                try:
                    entries = StateParser.parse(path, _ArchiveManifestParseLogger(self.logger))
                    if spec_name not in entries:
                        return False
                    entries.pop(spec_name)
                    self._atomic_write_text(
                        path, self._render_archive_manifest(entries)
                    )
                except (OSError, UnicodeDecodeError) as e:
                    self.logger.error(
                        "state_machine",
                        f"归档清单解析/重写失败，条目保留: {spec_name}: {e}",
                    )
                    return False
                self.logger.info(
                    "state_machine",
                    f"Removed archived entry '{spec_name}' from manifest",
                )
                return True
            finally:
                flock_release(lock_f)

    # ── State Transitions ──────────────────────────────────────────

    def _transition_atomic(self, spec_name: str, new_status: str,
                           table: Dict[str, List[str]], outcome: dict) -> bool:
        """transition / transition_gate 共用的锁内原子转换路径。

        校验与落盘收进同一把 ``.STATE.md.lock`` 的 flock：mutate 回调内基于
        **最新** entry 重查 old_status、重跑幂等短路与 ``table`` 判定
        （``VALID_TRANSITIONS`` / ``GATE_TRANSITIONS`` 由调用方传入——门禁
        规则单点定义于模块常量，此处只做查表，不复制第二份规则），校验失败
        不改动 entry、不落盘。旧实现锁外 ``read_one`` 快照校验 + ``update_spec``
        锁内盲写三段非原子：并发写者（daemon 多 worker 线程 + dashboard 独立
        进程）在快照与落盘之间先行推进状态后，本路径仍按陈旧 old_status 通过
        校验并覆盖写（如 verified→testing 无门禁回退），该丢失转换窗口由此消除
        （与 ``_mutate_locked`` 修复的丢失更新窗口同型）。

        ``outcome`` 把锁内判定结果带出给调用方锁外记日志（持锁窗口不含 I/O，
        同 ``_log_update_applied`` 的既有约定）：
        - ``missing``：spec 不存在；
        - ``old_status``：锁内读到的当前状态（供日志文案）；
        - ``idempotent``：old==new 幂等短路（返回 True 且不落盘）；
        - ``invalid``：``table`` 判定拒绝（返回 False 且不落盘）；
        - ``applied``：成功应用后的字段快照（供 ``_log_update_applied`` 留痕）；
        - ``stripped``：frozen spec 的 status 写被剥离（code-review c809d1296efc，
          值为被剥离的 status）——状态实际未变，transition/transition_gate
          据此返回 False，调用方不再把假成功当真转换继续推进。

        Returns: True 表示幂等短路或成功落盘；False 表示不存在、非法转换或
        冻结剥离（status 未实际生效）。
        """
        def _mutate(specs):
            entry = specs.get(spec_name)
            if entry is None:
                outcome["missing"] = True
                return False, False
            old_status = entry.get("status", SpecStatus.DRAFTED)
            outcome["old_status"] = old_status
            # 幂等自迁移短路（fix-daemon-lifecycle-races D4）：锁内基于最新
            # 状态判定，并发写者先行推进后此处看到的是推进后的真实状态。
            if new_status == old_status:
                outcome["idempotent"] = True
                return True, False
            if new_status not in table.get(old_status, []):
                outcome["invalid"] = True
                return False, False
            applied: dict = {}
            applied_ok = self._apply_updates_entry(
                specs, spec_name, {"status": new_status}, applied
            )
            if "_stripped" in applied:
                # 冻结剥离带出（code-review c809d1296efc）：_apply_updates_entry
                # 对 frozen spec 剥离 status 后仍返回 True（update_spec 路径要
                # 靠它落盘 error 等其余字段），但本路径 updates 仅含 status，
                # 剥离即零字段生效——状态实际未变。outcome 带出 stripped 供
                # transition/transition_gate 返回 False，调用方不再把假成功
                # 当真转换继续推进（_stripped WARNING 之外的可编程判别通道）。
                outcome["stripped"] = applied["_stripped"]
                # 零写入（code-review 45dc313473ef）：本路径 updates 仅含 status，
                # 剥离后唯一「生效」副作用只剩 _apply_updates_entry 的 updated
                # 时间戳刷新——返回 (True, True) 会为这次语义上的未转换做一次
                # 全量落盘（EventBus 校验和变化 → 空 diff 噪声），与 docstring
                # 「冻结剥离不落盘」口径不符。改返回 (False, False)：状态未变
                # 不落盘。transition/transition_gate 在 stripped 分支先行返回
                # False、不消费 applied 快照，调用方语义不变。
                return False, False
            if applied_ok:
                outcome["applied"] = applied
            return applied_ok, applied_ok

        return self._mutate_locked(_mutate)

    def _finish_transition(self, outcome: dict, result: bool, spec_name: str,
                           new_status: str, *, label: str, verb: str,
                           trigger_run_id: Optional[str] = None,
                           agent_type: Optional[str] = None,
                           channel: str = "auto") -> bool:
        """transition / transition_gate 共用的锁外出口分支（code-review 14e0ba4fccce）。

        ``_transition_atomic`` 返回后的 missing / idempotent / invalid /
        stripped / result 五个出口此前在两个方法里各复制一份约 50 行的判定
        与留痕逻辑，仅查表（由调用方在锁内消费）与日志文案不同——stripped
        假成功消歧（c809d1296efc）等修复须双点同步落笔，单侧修补易漏改另
        一侧造成行为漂移，故收敛于此。文案差异以两个参数带入：

        - ``label``：正文文案中的转换名（``"transition"`` /
          ``"gate transition"``），用于 idempotent / invalid / stripped 行；
          成功行取 ``label.capitalize()`` 前缀（``"Transition"`` /
          ``"Gate transition"``，后者为时间轴正则刻意不命中的前缀，见
          ``transition_gate`` docstring）；
        - ``verb``：missing 行的连字形态（``"transition"`` /
          ``"gate-transition"``，历史文案即连字，逐字保留防断言失配）。

        日志级别 / 通道（``state_machine``）/ 结构化 context /
        ``_log_update_applied`` 留痕写点与各出口返回值在两方法间本就逐字
        一致，此处不引入任何行为变化。
        """
        if outcome.get("missing"):
            self.logger.warning(
                "state_machine", f"Cannot {verb} nonexistent SPEC: {spec_name}"
            )
            return False

        old_status = outcome.get("old_status")

        # 幂等自迁移短路（fix-daemon-lifecycle-races D4）：new_status == old_status
        # 视为幂等自迁移，INFO 降级直接返回 True，不进入转换表（VALID_TRANSITIONS /
        # GATE_TRANSITIONS）拒绝分支。历史 ERROR 噪声（done→pushed 双路径并发必触发
        # 的 pushed→pushed 假告警）由此消噪；真实非法迁移（如 implemented→verified）
        # 仍记 ERROR。依赖返回 False 阻断重复副作用的调用点须改为前置状态判断或
        # 接受幂等覆盖：全库核查见 engine.py:332（done→done 时 total_duration 重算
        # 覆盖为同值，幂等无害）与 dispatch.py:480-503（已有 cur_status !=
        # "implementing" 前置判断的同型防护）。判定在锁内基于最新状态完成，此处
        # 只负责留痕。
        if outcome.get("idempotent"):
            self.logger.info(
                "state_machine",
                f"Idempotent {label}: {spec_name} {old_status} → {new_status} "
                f"(already in state, skipped)",
            )
            return True

        # Validate transition（判定已在锁内完成，此处留痕）
        if outcome.get("invalid"):
            self.logger.error(
                "state_machine",
                f"Invalid {label}: {spec_name} {old_status} → {new_status}",
            )
            return False

        # 冻结剥离假成功消歧（code-review c809d1296efc）：frozen spec 的 status
        # 写在锁内被剥离、状态实际未变，此前照常走 result=True 分支输出
        # 「Transition」并返回 True，依赖返回值判断推进结果的自动链路会误以为
        # 状态已到位。改为显式 warning + 返回 False——冻结期间自动链路失效
        # 本就是冻结语义（唯一出路 unfreeze_spec），False 让调用方诚实感知。
        if outcome.get("stripped") is not None:
            self.logger.warning(
                "state_machine",
                f"Frozen SPEC '{spec_name}': {label} {old_status} → {new_status} "
                f"stripped — manual freeze intact, status unchanged",
            )
            return False

        if result:
            self.logger.info(
                "state_machine",
                f"{label.capitalize()}: {spec_name} {old_status} → {new_status}",
                # fix-observability-gaps 2.1：结构化 context（trigger_run_id /
                # agent_type / channel），供 dashboard 时间轴读侧优先消费；
                # 断路器在落盘成功后返回 True，日志先行
                {
                    "trigger_run_id": trigger_run_id,
                    "agent_type": agent_type,
                    "channel": channel,
                },
            )
            self._log_update_applied(spec_name, outcome.get("applied", {}))
        return result

    def transition(self, spec_name: str, new_status: str,
                   *, trigger_run_id: Optional[str] = None,
                   agent_type: Optional[str] = None,
                   channel: str = "auto") -> bool:
        """Transition a SPEC to a new status. Validates the transition is legal.

        fix-observability-gaps 2.1：结构化 context 以**可选关键字参数**扩展
        （既有调用点零改动）：trigger_run_id（触发转换的 run）、agent_type
        （触发方 agent 类型）、channel（来源：auto=自动调度 /
        manual=人工操作 / recovery=恢复/解冻）。仅真实状态变化的转换（非
        幂等短路、非非法拒绝）携带 context；幂等短路（old==new）不改变状态，
        按 spec「每次状态转换 MUST 携带结构化 context」口径不视为状态转换，
        不补 context（2.1a 显式排除，见日志行）。

        原子性：幂等短路 / VALID_TRANSITIONS 校验与落盘收进同一把文件锁、
        基于锁内最新 entry 判定（``_transition_atomic``），并发下不再有
        「按陈旧快照校验通过后覆盖写」的无门禁回退窗口。
        """
        outcome: dict = {}
        result = self._transition_atomic(spec_name, new_status, VALID_TRANSITIONS, outcome)
        # 锁外五出口（missing/idempotent/invalid/stripped/result）判定与留痕
        # 收敛于 _finish_transition，与 transition_gate 仅查表与文案不同。
        return self._finish_transition(
            outcome, result, spec_name, new_status,
            label="transition", verb="transition",
            trigger_run_id=trigger_run_id, agent_type=agent_type, channel=channel,
        )

    def is_valid_transition(self, from_status: str, to_status: str) -> bool:
        """Check if a transition is legal."""
        return to_status in VALID_TRANSITIONS.get(from_status, [])

    def transition_gate(self, spec_name: str, new_status: str,
                        *, trigger_run_id: Optional[str] = None,
                        agent_type: Optional[str] = None,
                        channel: str = "auto") -> bool:
        """门禁自动路径专用转换（verifier-judgment-integrity D7 逃生门）。

        仅允许 GATE_TRANSITIONS 中声明的转换（口径以模块常量处注释为准、
        勿在此复述防再漂移：VERIFIED→TESTING、BLOCKED→TESTING），分别
        服务 _on_spec_verified 门禁拦截后的自动回退与 blocked 直达重验。
        人工路径（直接调 transition）受 VALID_TRANSITIONS 约束，这两个
        转换仍被拒，不得绕过。返回 False 表示非门禁允许的转换或 spec 不存在。

        fix-observability-gaps 2.1：与 transition() 相同——可选关键字参数
        trigger_run_id / agent_type / channel，日志前缀 `Gate transition: `
        同样携带结构化 context（该前缀不被时间轴正则命中，context 是
        时间轴重建该路径的唯一通道，必须带）。

        原子性：幂等短路 / GATE_TRANSITIONS 校验与落盘收进同一把文件锁、
        基于锁内最新 entry 判定（``_transition_atomic``，与 transition()
        共用同一原子机制，仅查表不同），并发下不再有「按陈旧快照校验通过
        后覆盖写」的窗口。
        """
        outcome: dict = {}
        result = self._transition_atomic(spec_name, new_status, GATE_TRANSITIONS, outcome)
        # 锁外五出口（missing/idempotent/invalid/stripped/result）判定与留痕
        # 收敛于 _finish_transition，与 transition 仅查表与文案不同。
        return self._finish_transition(
            outcome, result, spec_name, new_status,
            label="gate transition", verb="gate-transition",
            trigger_run_id=trigger_run_id, agent_type=agent_type, channel=channel,
        )

    # ── Query ──────────────────────────────────────────────────────

    def get_by_status(self, status: str) -> List[Tuple[str, dict]]:
        """Get all SPECs with the given status, sorted by priority."""
        all_specs = self.read_all()
        matching = [
            (name, entry) for name, entry in all_specs.items() if entry.get("status") == status
        ]
        return self._sort_by_priority(matching)

    def get_ready_specs(self) -> List[Tuple[str, dict]]:
        """Get all ready SPECs sorted by priority."""
        return self.get_by_status(SpecStatus.READY)

    def get_next_ready(self) -> Optional[Tuple[str, dict]]:
        """Get the highest-priority ready SPEC."""
        ready = self.get_ready_specs()
        return ready[0] if ready else None

    def get_pending_verification(self) -> List[Tuple[str, dict]]:
        """Get all SPECs awaiting verification, sorted by priority."""
        return self.get_by_status(SpecStatus.IMPLEMENTED)

    def _sort_by_priority(self, specs: List[Tuple[str, dict]]) -> List[Tuple[str, dict]]:
        """Sort by priority (lower = higher priority), then by created time."""
        return sorted(specs, key=_spec_sort_key)

    # ── Recovery ───────────────────────────────────────────────────

    def _recovery_update_spec(self, spec_name: str, updates: dict, *,
                              snapshot_status: str) -> bool:
        """recover_interrupted 恢复写专用入口（code-review item d373f46756dd）。

        recover_interrupted 以 get_by_status 锁外快照选取目标，快照与本写
        之间的窗口内该 spec 若恰被冻结（status→blocked + frozen），update_spec
        的冻结剥离只保 status——error 会携「Recovered from interrupted state:
        ...」恢复文案整段覆盖冻结 error，「原状态 X」子串（parse_orig_status
        解冻还原依赖）与冻结前缀（admin 豁免判据）一并丢失。本入口在
        ``_mutate_locked`` 的锁内以最新条目复查 frozen 标记：冻结即整体跳过
        本写（恢复让位于人工冻结；冻结条目 status 已是 blocked、不在中断态，
        无需恢复），返回 False 由调用方按既有「不计入 recovered」口径处置。

        取消保持复查（code-review 73cc6d5997d4）：与 frozen 同款出口——人工
        取消保持写 ``_cancelled_hold=True`` 时有意不改 status（status/error/run
        字段原样保留），status 复查拦不住这种并发写；本路径多数调用点的恢复写
        含 status，照常应用会把该标记清回 False 并推进状态，故锁内一并复查该
        标记，在场即整体跳过本写。

        快照 status 一致性复查（code-review 540f478356de）：同一窗口内该 spec
        若已被并发推进出快照中断态（boot 期 dashboard/admin 独立进程可写，如
        testing→verified、testing→bug-found），照常恢复会把并发已达的状态连同
        其 error 整体覆盖回恢复目标。本入口在锁内一并复查 status 是否仍等于
        快照值（``snapshot_status``，与快照选取同源必传），不一致即整体跳过
        本写（与上方 frozen 复查同款出口），返回 False 由调用方按既有「不计入
        recovered」口径处置。

        单条目写语义仍单源 ``_apply_updates_entry``（不复制第二份）；本路径
        已排除冻结，多数调用点的恢复写含 status（不会被剥离）；排程重验到期
        清理调用点（recover_interrupted TESTING 分支）仅传
        REVERIFY_STATE_RESET_FIELDS 三个排程字段、不含 status，applied 同样
        必非空——无需复刻 update_spec 的零写入口径。
        """
        applied: dict = {}
        skip: dict = {}

        def _mutate(specs):
            entry = specs.get(spec_name)
            if entry is None:
                skip["missing"] = True
                return False, False
            # 三项并发复查（frozen / cancelled_hold / 快照 status）口径收敛到
            # 共享 helper（code-review cbeed5658d6d）；排程重验到期清理调用点
            # 仅传排程字段、不含 status，其中取消保持复查对其为冗余守卫。
            # 失败策略（整体放弃本写、不计入 recovered）与锁外文案留在本调用方。
            allowed, recheck_skip = self._recovery_recheck_locked(
                entry, snapshot_status)
            skip.update(recheck_skip)
            if not allowed:
                return False, False
            found = self._apply_updates_entry(specs, spec_name, updates, applied)
            return found, found

        if not self._mutate_locked(_mutate):
            if skip.get("frozen"):
                self.logger.warning(
                    "state_machine",
                    f"跳过重启恢复：'{spec_name}' 已在恢复窗口内被冻结"
                    f"——恢复写整体放弃，冻结 error 不被恢复文案覆盖",
                )
            elif skip.get("cancelled_hold"):
                self.logger.warning(
                    "state_machine",
                    f"跳过重启恢复：'{spec_name}' 已在恢复窗口内被人工取消"
                    f"（取消保持标记在场）——恢复写整体放弃，"
                    f"人工取消保持不被恢复写覆盖",
                )
            elif "status_drift" in skip:
                _snap_status, _fresh_status = skip["status_drift"]
                self.logger.warning(
                    "state_machine",
                    f"跳过重启恢复：'{spec_name}' 的 status 已在恢复窗口内被"
                    f"并发改写（快照 {_snap_status!r} → 最新 {_fresh_status!r}）"
                    f"——恢复写整体放弃，并发推进不被恢复文案覆盖",
                )
            else:
                self.logger.warning("state_machine", f"SPEC not found: {spec_name}")
            return False
        self._log_update_applied(spec_name, applied)
        return True

    def _recovery_freeze_precheck(self, spec_name: str, *,
                                  snapshot_status: str) -> bool:
        """超限冻结写前的锁内并发复查（code-review item e91eeb9fb37f）。

        recover_interrupted 的 TESTING 超限分支以 freeze_for_human（内部
        update_spec 直写）落盘，不经 _recovery_update_spec 的锁内复查；快照
        （get_by_status 锁外）与本写之间的窗口内该 spec 若恰被人工冻结
        （status→blocked + frozen），freeze_for_human 的 updates 自带
        FROZEN_FIELD 使 _apply_updates_entry 的冻结剥离分支不触发，写盘照常
        进行——人工冻结 error（含用户冻结原因）被「重启重验超限」文案整段
        覆盖，_frozen_source/_frozen_signal_type 被误标 machine（arbiter 回扫
        会把人工冻结误判为机器冻结）。窗口内并发落地的取消保持
        （_cancelled_hold=True，有意不改 status）同样拦不住——冻结写显式携带
        status 会把标记清回 False。本入口在 ``_mutate_locked`` 锁内以最新条目
        复查 frozen、_cancelled_hold 与快照 status 三项（前两标记对齐
        _recovery_update_spec 同款出口）：任一命中即整体放弃本冻结写（恢复
        让位于人工冻结/取消保持），返回 False 由调用方按既有「不计入
        recovered」口径处置。

        快照 status 一致性复查（code-review 839bf357c20b）：快照
        （get_by_status 锁外）与本冻结写之间（含 bump_verify_redo_count 的
        文件 I/O 与多次锁临界区构成窗口）该 spec 若被并发推进出快照中断态
        （如 dashboard/admin 人工复位 implemented 待重验），冻结写仍会以
        status=blocked +「重启重验超限」error 无条件落盘、静默覆盖人工处置。
        对齐 _recovery_update_spec 的 snapshot_status 复查（540f478356de）与
        family.py 升级闸门「状态漂移让位于外部进度」口径：最新 status ≠
        ``snapshot_status`` 即整体放弃本冻结写。

        条目缺失时放行——freeze_for_human 内部 update_spec 对并发删除已有
        False 出口与留痕（code-review c649ac7eb82e），此处不复刻。纯读锁：
        任何出口均不落盘。

        残余窗口如实声明（code-review 992acd3a8528）：本复查与 freeze_for_human
        的冻结写分处两个独立临界区，单独只收窄不闭合——恰落在「本复查放行 →
        冻结写」之间落地的并发冻结/取消保持仍可趁隙。该窗口由 freeze_for_human
        的 ``precheck_locked`` 锁内守卫闭合（与冻结写同一把 .STATE.md.lock
        临界区内二次复查，复查与写原子）；本入口保留为快速失败出口——拒绝时
        免去无谓的冻结写尝试并按上方文案留痕。
        """
        skip: dict = {}

        def _mutate(specs):
            entry = specs.get(spec_name)
            if entry is None:
                return True, False
            # 三项并发复查口径收敛到共享 helper（code-review cbeed5658d6d，
            # status 漂移出口 839bf357c20b：外部推进不被「重启重验超限」
            # 冻结覆盖）；失败策略（missing 放行、整体放弃本冻结写）与
            # 锁外文案留在本调用方。
            allowed, recheck_skip = self._recovery_recheck_locked(
                entry, snapshot_status)
            skip.update(recheck_skip)
            return allowed, False

        allowed = self._mutate_locked(_mutate)
        if skip.get("frozen"):
            self.logger.warning(
                "state_machine",
                f"跳过重启重验超限冻结：'{spec_name}' 已在恢复窗口内被冻结"
                f"——冻结写整体放弃，人工冻结 error 不被「重启重验超限」"
                f"文案覆盖、_frozen_source 不被误标 machine",
            )
        elif skip.get("cancelled_hold"):
            self.logger.warning(
                "state_machine",
                f"跳过重启重验超限冻结：'{spec_name}' 已在恢复窗口内被人工取消"
                f"（取消保持标记在场）——冻结写整体放弃，"
                f"人工取消保持不被冻结写覆盖",
            )
        elif "status_drift" in skip:
            _snap_status, _fresh_status = skip["status_drift"]
            self.logger.warning(
                "state_machine",
                f"跳过重启重验超限冻结：'{spec_name}' 的 status 已在恢复窗口"
                f"内被并发改写（快照 {_snap_status!r} → 最新 {_fresh_status!r}）"
                f"——冻结写整体放弃，外部推进（如人工复位待重验）不被"
                f"「重启重验超限」冻结覆盖",
            )
        return bool(allowed)

    def recover_interrupted(
        self,
        project_root=None,
        worktree_manager=None,
        verify_redo_budget: int = DEFAULT_VERIFY_REDO_BUDGET,
        remerge_callback=None,
        human_alert_callback=None,
    ) -> List[str]:
        """
        On daemon restart, revert any SPECs stuck in interrupted states.
        Uses update_spec directly (bypasses transition validation for recovery);
        the four recovery writes go through ``_recovery_update_spec`` — a spec
        frozen inside the snapshot-to-write window is skipped whole so the
        freeze error is not clobbered by the recovery message
        (code-review d373f46756dd).
        Returns list of recovered SPEC names.

        恢复目标按中断态区分（2026-09-04 help-center 误派实证）：
        - implementing（实现中断）→ ready 重派 implementer。interrupt-recovery-
          preserve（D4）改判定：分支存在且相对解析基线有未合并提交 → 保留
          branch/implementer_run + ``_recovery_resume`` 标记，按 resume 续做
          （dispatch 层在保留分支上续做而非从零重派）；仅零提交/分支缺失才走
          现行清空路径（逐字节兼容）。project_root/worktree_manager 缺省时行为
          与旧版完全一致（脚本/测试场景零变化）。
        - implementing + ``_repair_awaiting_remerge``（fix-recovery-branch-anchor
          D3/D4）：实现分支已含 main 的合并与冲突解决、仅剩重新合并进主树 →
          直接 re-merge-back 完成合并（不经由 event_bus 排队，避免 ready 窗口
          被 full_scan 误派 implementer）；成功推进 implemented；失败清除标记
          后回落既有保留续做路径。恢复期主树无其他在飞 run（Fenix Harness 调用点
          在 cleanup_stale_worktrees 与 full_scan 之前），是最干净的执行时机。
        - testing（验证中断）→ implemented 重派 verifier——实现已合并/落分支，
          重置 ready 会误派 implementer 从头实现已合并代码并劫持 branch 字段
          （pushed 记录被写成 rogue 分支）；配合场景冻结复用，重验代价极小。
          fix-daemon-lifecycle-races（D3）：恢复重验递增 ``_verify_redo_count``
          并持久化（恢复写/超限冻结被锁内复查放弃时对称回退，
          code-review d036d2b10ed9），累计达 ``verify_redo_budget`` 阈值即经
          freeze_for_human
          「冻结 + 告警」成对入口（fix-blocked-freeze-classification D4）转为
          blocked 等待人工裁决——修复此前「打了 frozen 却不告警」的静默冻结
          缺陷；本启动不再派发 verifier——毒 spec 无法借反复重启无限重验。
          signal_type=verify_redo_exhausted，severity=major，逐 SPEC 触发
          不聚合丢失。

        Args:
            project_root: 项目根（interrupt-recovery-preserve 保留判定用）。
            worktree_manager: worktree 三态单源查询器（保留续做用）。
            verify_redo_budget: 重启重验预算阈值（agents.verify_redo_budget
                配置值，缺省 DEFAULT_VERIFY_REDO_BUDGET=3）。
            remerge_callback: 恢复期 re-merge-back 成功后的收口回调
                （``callable(spec_name) -> None``），由 Fenix Harness 注入 PMEngine
                侧副作用实现（_clear_dispatch_conflict/_sync_task_progress/
                _reconcile_impl_budget/consume_legacy 等）。缺省 None 时
                行为与旧版逐字节一致（脚本/测试场景零变化）。
            human_alert_callback: 恢复期冻结人工升级告警回调（fix-blocked-
                freeze-classification D4/1.2 接线）。``callable(
                spec_name, signal_type, severity, description, evidence,
                recommended_action) -> None``，由 Fenix Harness 注入
                PMEngine._send_human_escalation_alert 实现。缺省 None 时
                冻结退回静默——helper 内打审计 ERROR（违反「冻结必告警」不变式，
                仅允许单测；生产接线 MUST 非 None）。
        """
        recovered = []
        for status in INTERRUPTED_STATES:
            specs = self.get_by_status(status)
            for name, entry in specs:
                # ── 取消保持跳过（fix-cancel-holdstate-recovery D3）──
                # 被人工取消的 hold spec（_cancelled_hold=True）是有意等待态：
                # 重启恢复不复位、不重派、不递增重启重验计数——人工「随根因
                # 修复一并重派」的决策不被恢复链路静默覆盖。status/error/run
                # 字段原样保留，唯一出路是显式复位（update_spec 携带 status）。
                if entry.get("_cancelled_hold"):
                    self.logger.info(
                        "state_machine",
                        f"跳过重启恢复：人工取消保持 '{name}'",
                    )
                    continue
                # ── 纯归因停泊跳过（evo-pure-attribution-parking-recovery-
                # guard）── 停泊态（``_frozen_hold`` 置位且 ``frozen`` 不在
                # 场，spec_is_parked 单点判定）是框架有意等待态：status 按
                # 设计保持 testing，重启恢复不复位、不重派、不递增重启重验
                # 计数——否则每次重启都会把停泊 spec 按下方 TESTING 分支改写
                # 为 implemented 并清 tester_run（随后被 _recover_one 无条件
                # re-trigger verify），绕过三退出锚点（人工处置/新修复 run
                # 落地/场景集变更），重验超限后还会把「不置 frozen 的有意
                # 等待」误升级为机器冻结。status/error/run 字段原样保留。
                if spec_is_parked(entry):
                    self.logger.info(
                        "state_machine",
                        f"跳过重启恢复：纯归因停泊 '{name}'"
                        f"（等待退出锚点，不重派验证）",
                    )
                    continue
                self.logger.warning(
                    "state_machine",
                    f"Recovering interrupted SPEC: {name} (was {status})",
                )
                if status == SpecStatus.TESTING:
                    # ── 排程重验等待态前置检查（fix-scheduled-reverify-survive-
                    # restart D2）── 孤儿态判定前先识别「合法等待排程重验」的
                    # testing 态：以 _reverify_pending 标记为门。MUST NOT 裸读
                    # _dispatch_backoff_until 作门——该字段被 dispatch 锁冲突
                    # 退避（dispatch/backoff.py）/instant-fail 退避/env 阻塞
                    # 升级（escalation.py）多机制共用，裸读会把非排程等待态
                    # 也纳入「不重置」豁免，改变真孤儿态既有行为（回归）。
                    if entry.get(REVERIFY_PENDING_FIELD):
                        until_raw = entry.get("_dispatch_backoff_until")
                        try:
                            until = float(until_raw) if until_raw else 0.0
                        except (TypeError, ValueError):
                            # 截止不可解析视同已到期：标记残留但排程时刻不可信，
                            # 清标记交周期扫描拾起（等待一个不可判定的截止会让
                            # testing 悬挂）。
                            until = 0.0
                        if until > time.time():
                            # 未到期：合法等待态——不重置、保持 testing、排程
                            # 字段原样保留。到点重验由既有
                            # event_bus._recover_testing 周期扫描兜底消费（读
                            # STATE 截止字段，不依赖内存定时器，重启后照常执行）。
                            self.logger.info(
                                "state_machine",
                                f"跳过重启恢复：'{name}' 排程重验等待中"
                                f"（_dispatch_backoff_until={until_raw} 未到期，"
                                f"reason={entry.get(REVERIFY_REASON_FIELD)}）——"
                                f"保持 testing，到点由周期扫描触发重验",
                            )
                            continue
                        # 已到期（或截止缺失/不可解析）：重启恰落在排程到期窗口、
                        # 重验尚未执行——保持 testing 不重置，仅清排程标记与
                        # 截止残留（REVERIFY_STATE_RESET_FIELDS 单点清零集），
                        # 交既有周期扫描拾起（spec_is_undriven 条件③ 已出窗 →
                        # _recover_testing 重触发 verify，最坏延迟一个
                        # poll_interval）。MUST NOT 在恢复路径自行派发——派发
                        # 单源走 _recover_testing，双触发由 _enqueue 按
                        # (spec, agent_type) 去重与 _dispatch_backoffed 门兜底。
                        cleared = self._recovery_update_spec(
                            name,
                            dict(REVERIFY_STATE_RESET_FIELDS),
                            snapshot_status=status,
                        )
                        self.logger.info(
                            "state_machine",
                            f"跳过重启恢复：'{name}' 排程重验已到期未执行——"
                            f"保持 testing"
                            f"{'，已清排程标记' if cleared else '（并发变更，清除放弃）'}"
                            f"；重验交由周期扫描拾起",
                        )
                        continue
                    # 重启恢复重验计数（fix-daemon-lifecycle-races D3）：递增并
                    # 持久化（_bump_counter 文件锁内原子读写）。仅此恢复路径递增
                    # ——运行期中断/重派不经过 recover_interrupted，天然不计数。
                    # 递增必须先于预算判定落盘（以新值选路），且无法收进写锁
                    # 临界区（bump_counters 自取同一把 .STATE.md.lock，锁内二次
                    # flock 自阻塞），故下方两条放弃出口（冻结预检拒绝/恢复写
                    # 被锁内复查整体跳过）各做对称回退（code-review
                    # d036d2b10ed9）：不计入恢复的 spec 不占重启重验预算——
                    # 快照与本写窗口内并发落地的冻结/取消保持不再虚增计数
                    # （否则取消保持期间反复重启会把计数推到阈值，admin 复位
                    # status 不清计数，下一次真实恢复重验误触发超限冻结）。
                    redo_count = self.bump_verify_redo_count(name, 1)
                    if redo_count >= max(1, int(verify_redo_budget or 0)):
                        # 冻结前锁内并发复查（code-review item e91eeb9fb37f；
                        # 快照 status 一致性 code-review 839bf357c20b）：
                        # 快照与本冻结写之间的窗口内该 spec 若恰被人工冻结、置
                        # 取消保持或被并发推进出快照中断态，freeze_for_human 的
                        # updates 自带 FROZEN_FIELD
                        # （冻结剥离分支不触发）会照常落盘。对齐
                        # _recovery_update_spec 同款出口：命中即跳过本冻结写并
                        # WARNING 留痕，不计入 recovered。本复查与冻结写分处
                        # 两个临界区、单独只收窄不闭合——「复查放行 → 冻结写」
                        # 之间的残余窗口由下方 precheck_locked 锁内守卫在同一把
                        # 写锁内二次复查闭合（code-review 992acd3a8528）。
                        if not self._recovery_freeze_precheck(
                            name, snapshot_status=status
                        ):
                            # 对称回退（code-review d036d2b10ed9）：放行的冻结写
                            # 未发生——本 spec 不计入恢复，本次递增不保留。
                            # delta=-1 结果下限 0（_bump_counter 钳零）。
                            self.bump_verify_redo_count(name, -1)
                            continue
                        # 写侧锁内守卫（code-review 992acd3a8528）：与冻结写同一
                        # 把 .STATE.md.lock 临界区内复查 frozen/_cancelled_hold/
                        # 快照 status 一致性（code-review 839bf357c20b，对齐
                        # _recovery_update_spec 540f478356de 同口径——窗口内被
                        # 并发推进出 testing 的 spec 不再是冻结目标），闭合上方
                        # 独立 precheck 放行后的残余窗口。守卫锁内只做
                        # 纯读判定（MUST NOT 取锁——锁内二次 flock 自阻塞；
                        # MUST NOT 落日志——持锁窗口不含 I/O），跳过原因记入
                        # guard_skip 带出锁外留痕。
                        guard_skip: dict = {}

                        def _overlimit_freeze_guard_locked(entry):
                            # 锁内复查口径收敛到共享 helper（code-review
                            # cbeed5658d6d）：guard_skip 键值与锁外按类文案
                            # 不变（frozen / cancelled_hold / status_drift）。
                            allowed, recheck_skip = self._recovery_recheck_locked(
                                entry, status)
                            guard_skip.update(recheck_skip)
                            return allowed
                        # 超限冻结：blocked + frozen + 规范 error 前缀，本次启动
                        # 不再重派 verifier（冻结期间自动链路的 status 改写被
                        # update_spec 剥离），唯一出路是人工 unfreeze_spec。
                        # fix-blocked-freeze-classification D4：改走 freeze_for_human
                        # 「冻结 + 告警」成对入口——恢复路径首次补齐人工升级告警
                        # （逐 SPEC 触发不聚合；signal_type=verify_redo_exhausted），
                        # 反复重启仍无法收敛的毒 spec 必须有人被告知。
                        frozen_ok = self.freeze_for_human(
                            name,
                            # 内嵌「原状态 implemented」子串（code-review a2cf023df335）：
                            # dashboard/CLI 解冻按 parse_orig_status 还原目标，缺失
                            # 时回退 ready——testing 冻结的实现已合并，误恢复 ready
                            # 会派 implementer 从头实现并劫持 branch 字段（与下方
                            # testing→implemented 的非超限恢复路径同口径）。
                            error=(
                                f"{FREEZE_ERROR_PREFIX}原状态 implemented · "
                                "重启重验超限，等待人工裁决"
                            ),
                            signal_type="verify_redo_exhausted",
                            severity="major",
                            description=(
                                f"'{name}' 重启重验计数达预算上限 "
                                f"({redo_count}/{verify_redo_budget})，已冻结"
                                f"等待人工裁决"
                            ),
                            evidence=(
                                f"spec={name}; verify_redo_count={redo_count}; "
                                f"verify_redo_budget={verify_redo_budget}"
                            ),
                            recommended_action=(
                                "人工排查反复重启仍无法收敛的根因（验证环境/依赖/"
                                "测试挂起）；处置后 unfreeze_spec 解冻（自动清零重启"
                                "重验计数）重验"
                            ),
                            alert_callback=human_alert_callback,
                            precheck_locked=_overlimit_freeze_guard_locked,
                        )
                        if not frozen_ok and guard_skip:
                            # 锁内守卫拒绝（code-review 992acd3a8528）：人工冻结/
                            # 取消保持恰在 precheck 放行与本冻结写之间的残余窗口
                            # 落地——冻结写未发生，人工冻结 error/_frozen_source/
                            # 取消保持标记保持原样；对称回退（code-review
                            # d036d2b10ed9 同口径）：不计入恢复的 spec 不占重启
                            # 重验预算。下方「已冻结为 blocked」error 留痕对本
                            # 出口不实，故提前带原因 continue。
                            self.bump_verify_redo_count(name, -1)
                            if guard_skip.get("frozen"):
                                self.logger.warning(
                                    "state_machine",
                                    f"跳过重启重验超限冻结：'{name}' 已在冻结写"
                                    f"锁内复查出并发冻结——冻结写整体放弃，"
                                    f"人工冻结 error 不被「重启重验超限」文案"
                                    f"覆盖、_frozen_source 不被误标 machine",
                                )
                            elif guard_skip.get("cancelled_hold"):
                                self.logger.warning(
                                    "state_machine",
                                    f"跳过重启重验超限冻结：'{name}' 已在冻结写"
                                    f"锁内复查出人工取消保持——冻结写整体放弃，"
                                    f"取消保持标记不被冻结写的显式 status 写"
                                    f"清回 False",
                                )
                            else:
                                # 快照 status 漂移出口（code-review
                                # 839bf357c20b）：并发推进（如人工复位
                                # implemented 待重验）不被「重启重验超限」
                                # 冻结覆盖；上方 bump 已对称回退本次递增。
                                _snap_status, _fresh_status = guard_skip.get(
                                    "status_drift", (status, None)
                                )
                                self.logger.warning(
                                    "state_machine",
                                    f"跳过重启重验超限冻结：'{name}' 的 status"
                                    f" 已在冻结写窗口内被并发改写（快照 "
                                    f"{_snap_status!r} → 最新 "
                                    f"{_fresh_status!r}）——冻结写整体放弃，"
                                    f"外部推进（如人工复位待重验）不被"
                                    f"「重启重验超限」冻结覆盖",
                                )
                            continue
                        # 「已冻结为 blocked」error 留痕只在冻结真正落盘后记录
                        # （guard_skip 出口已由上方分支带原因 continue 规避；
                        # frozen_ok=False 的并发删除出口同款规避，避免误导人工
                        # 解冻一个并不存在的冻结条目）。
                        if frozen_ok:
                            self.logger.error(
                                "state_machine",
                                f"SPEC '{name}' 重启重验已达预算上限 "
                                f"({redo_count}/{verify_redo_budget}) — 冻结为 "
                                f"blocked 等待人工裁决（unfreeze_spec 可解冻并清零计数）",
                            )
                            recovered.append(name)
                        else:
                            # code-review c649ac7eb82e：SPEC 在恢复窗口内被并发删除
                            # 时 freeze_for_human（内部 update_spec）返回 False——
                            # 不计入 recovered，与下方 TESTING/REVIEWING/清空重建
                            # 分支的并发删除守卫同口径。冻结写未落盘，不记
                            # 「已冻结为 blocked」error（对本出口不实），改记
                            # warning 与 recovered 口径及 guard_skip 出口一致。
                            self.logger.warning(
                                "state_machine",
                                f"SPEC '{name}' 重启重验已达预算上限 "
                                f"({redo_count}/{verify_redo_budget})，但冻结写盘"
                                f"失败（并发删除窗口）未落盘 — 不计入恢复",
                            )
                        continue
                    # 清 tester_run 让验证流水线全新重入；branch/implementer_run
                    # 保留（实现的身份事实，验证不重做实现）。
                    # code-review 3926b50faeed：SPEC 在恢复窗口内被并发删除时
                    # update_spec 返回 False——不计入 recovered（recovered 口径
                    # 只收「确实恢复了状态」的 spec；spec 在场时返回值恒 True，
                    # 既有行为不变），与下方清空重建路径同型守卫
                    retested = self._recovery_update_spec(
                        name,
                        {
                            "status": SpecStatus.IMPLEMENTED,
                            "error": f"Recovered from interrupted state: {status}",
                            "tester_run": None,
                            "_retry_count": 0,
                            "_merge_fp": None,
                            "_merge_streak": 0,
                            REDISPATCH_SAME_CAUSE_STREAK_FIELD: 0,
                            "_redispatch_cause_fp": None,
                        },
                        snapshot_status=status,
                    )
                    if retested:
                        recovered.append(name)
                    else:
                        # 对称回退（code-review d036d2b10ed9）：恢复写被锁内
                        # 复查整体放弃（frozen/_cancelled_hold/status 漂移）
                        # ——spec 不计入恢复，本次重启的递增不保留。spec 并发
                        # 删除时条目连同计数一并消失，对缺失条目的回退 bump
                        # 不落盘（_bump_counter 记 warning 返回 0，无副作用）。
                        self.bump_verify_redo_count(name, -1)
                    continue
                elif status == SpecStatus.REVIEWING:
                    # 评审中断恢复：回退 drafted，清空评审 run 引用与尝试计数，
                    # 使其重新进入晋升链（软化与两道 lint 幂等，分流重新判定）。
                    # 评审者对 SPEC 目录的修补被保留（不还原）。
                    # code-review 3926b50faeed：同 TESTING 分支守卫——SPEC 在
                    # 恢复窗口内被并发删除（update_spec 返回 False）不计入
                    # recovered；spec 在场时返回值恒 True，既有行为不变
                    redrafted = self._recovery_update_spec(
                        name,
                        {
                            "status": SpecStatus.DRAFTED,
                            "error": f"Recovered from interrupted state: {status}",
                            "reviewer_run": None,
                            "_review_attempts": 0,
                        },
                        snapshot_status=status,
                    )
                    if redrafted:
                        recovered.append(name)
                    continue
                # ── 待 re-merge-back 标记消费（fix-recovery-branch-anchor D3/D4）──
                # repair 成功待合并的 implementing spec（_repair_awaiting_remerge
                # =True）：直接 re-merge-back 完成合并、推进 implemented，
                # 不派发 implementer（tasks 4.1）。失败已清除标记，回落下方
                # 保留续做路径（tasks 4.3，spec 不滞留 implementing）。
                if entry.get("_repair_awaiting_remerge"):
                    _remerge_defer: dict = {}
                    remerged = self._recovery_remerge_pending(
                        name, entry, project_root, worktree_manager, remerge_callback,
                        deferred_out=_remerge_defer,
                    )
                    if remerged:
                        recovered.append(name)
                        continue
                    if _remerge_defer.get("deferred"):
                        # spec 目录在飞编辑顺延（evo-merge-back-spec-dir-inflight-
                        # guard D1）：标记已被声明原样保留待下一轮，MUST NOT 落入
                        # 下方保留/清空分支——保留判定再失败（如载体三态不可用
                        # wt=None）时清空重建会写 _repair_awaiting_remerge=False
                        # 并清空 branch/implementer_run，恰好消费掉刚被声明保留
                        # 的标记，把「仅剩合并」的 spec 打回全新派发（code-review
                        # item d2671999d33c）。直接跳过，等下一轮恢复/重排再试。
                        continue
                # ── 中断恢复保留续做（interrupt-recovery-preserve D4）──
                # 有提交分支 → 保留 branch/implementer_run 并按 resume 续做；
                # 三态载体处置（在场/重建/降级）经 worktree_manager 单源查询
                # （is_available）。零提交/分支缺失/载体不可用 → 现行清空路径。
                # 回落原因带出（code-review 4d27cebacfa8）：保留判定未通过的
                # 真实原因有多类（锚点缺失/零提交/分支不可解析/载体不可用），
                # 经出参 dict 透传——STATE.branch 在场时不再被统一文案误报为
                # 「三处锚点均不可得」。
                _preserve_reason: dict = {}
                preserved = self._recovery_preserve_spec(
                    name, entry, project_root, worktree_manager,
                    reason_out=_preserve_reason,
                )
                if preserved:
                    recovered.append(name)
                    continue
                # 清空重建路径强制留痕（fix-recovery-branch-anchor E/7.2），
                # 按真实回落原因分流（与 _resolve_preserved_branch 内部分层
                # WARNING 口径对齐）：锚点缺失才报「三处锚点均不可得」，零提交
                # 报「分支已含基线、无未合并提交」，载体不可用报「分支已解析
                # 但无可用载体」（零留痕的静默早退正是本 SPEC 事故环 4 的根因
                # 之一）。出参无原因 = 判定主体解析已通过、本写在锚点复核
                # （不一致/并发删除）出口被放弃——该两处已有专属 WARNING，
                # 此处中性留痕。
                clear_reason = _preserve_reason.get(
                    "reason", "保留判定未通过（锚点复核不一致或 SPEC 已被并发删除）",
                )
                self.logger.warning(
                    "state_machine",
                    f"Recovery clear-and-rebuild '{name}': {clear_reason}"
                    f"——清空状态走全新派发（任务书既有豁免）",
                )
                # 清空陈旧的 run 字段，否则 full_scan 的恢复派发会因
                # implementer_run 非空而跳过重新调度（fix-fenix-token-waste）
                cleared = self._recovery_update_spec(
                    name,
                    {
                        "status": SpecStatus.READY,
                        "error": f"Recovered from interrupted state: {status}",
                        "implementer_run": None,
                        "tester_run": None,
                        "branch": None,
                        # 一并清除待 re-merge 标记（fix-recovery-branch-anchor 3.4）：
                        # 清空重建路径不得残留标记，避免污染下一轮
                        "_repair_awaiting_remerge": False,
                        # WIP 等待标志复位（evo-add-wip-defer-merge-retry-consumer
                        # 1.2）：清空重建走全新派发，不得残留标志，避免周期消费者
                        # 在无分支锚点的全新条目上空转重试。
                        "_wip_gate_deferred": False,
                        "_retry_count": 0,
                        "_merge_fp": None,
                        "_merge_streak": 0,
                        REDISPATCH_SAME_CAUSE_STREAK_FIELD: 0,
                        "_redispatch_cause_fp": None,
                    },
                    snapshot_status=status,
                )
                # code-review 1b4fc51aac73：SPEC 在恢复窗口内被并发删除时
                # update_spec 返回 False——不计入 recovered（recovered 口径
                # 只收「确实恢复了状态」的 spec；spec 在场时返回值恒 True，
                # 既有行为不变）
                if cleared:
                    recovered.append(name)
        return recovered

    def _recovery_remerge_pending(
        self,
        name: str,
        entry: dict,
        project_root=None,
        worktree_manager=None,
        remerge_callback=None,
        deferred_out: Optional[dict] = None,
    ) -> bool:
        """恢复期 re-merge-back（fix-recovery-branch-anchor D4）。

        带 ``_repair_awaiting_remerge`` 标记的 implementing spec：实现分支已含
        main 的合并与冲突解决，仅剩重新合并进主树。直接调用既有
        ``merge_back_from_branch`` 完成合并并推进 implemented，不派发
        implementer、不经由 event_bus 排队（避免 ready 窗口被 full_scan
        误派）。

        成功收口字段与副作用对齐 repair re-merge 成功路径
        （dispatch.py:_run_repair_worker remerge_ok 分支）：
        - ``update_spec``：status=implemented、error=None、保留
          branch/implementer_run、_merge_fp/_merge_streak/_repair_round/
          _repair_merge_error 清零、_repair_awaiting_remerge=False；
        - 锚点（branch/implementer_run）回写在 ``.STATE.md.lock`` 锁内以最新
          条目复核（与 freeze_spec 同一口径，code-fix b609ecf63750）：快照
          锚点在 re-merge 的 git 窗口内被并发改写时放弃回写并 WARNING，
          推进本身不回滚（滞留 implementing 会反复重试已合并分支）。
        - 收口副作用（依赖接线，tasks 4.2）：``remerge_callback(spec_name)``
          由 Fenix Harness 注入 PMEngine 侧实现（_clear_dispatch_conflict /
          _sync_task_progress / _reconcile_impl_budget / consume_legacy），
          缺省 None 时行为与旧版逐字节一致。verifier 派发由 boot 的
          event_bus.full_scan() 兜底，不在此复刻 _enqueue_front。

        Returns: True 表示 re-merge 成功并已推进 implemented；False 表示
        re-merge 失败（调用方清除标记后回落保留续做路径，spec 不滞留
        implementing），或 SPEC 已在本方法的 git 窗口内被并发删除
        （code-review 1b4fc51aac73：跳过收口回调与成功日志，不计成功），
        或 SPEC 已在本方法的 git 窗口内被并发冻结（code-review
        f9a26038d5ae：锁内 frozen 复查整体跳过收口写，status 未推进不计
        成功，remerge_callback/consume_legacy 不触发，
        ``_repair_awaiting_remerge`` 标记原样保留待解冻后下一轮；同窗口内
        被人工取消（``_cancelled_hold`` 在场）同款出口（code-review
        2e0a5e6250cc）：收口写整体跳过、标记原样保留，取消保持不被恢复写
        覆盖；失败出口的
        标记清除写同带锁内 frozen 复查（code-review f45f6822a35f），冻结
        窗口内同样整体跳过清除、标记原样保留）。
        ``deferred_out``（可选出参，code-review item d2671999d33c）：spec 目录
        在飞编辑顺延时写 ``deferred_out["deferred"] = True`` 带出顺延事实——
        顺延已声明标记原样保留待下一轮，调用方据此**直接跳过**本 spec 的后续
        保留/清空分支（清空重建会写 ``_repair_awaiting_remerge=False``，恰好
        消费掉刚被声明保留的标记）。
        """
        branch = entry.get("branch")
        if not branch:
            # 本出口不做标记清除写（清除归调用方）：回落 recover_interrupted 的
            # 保留/清空分支——清空重建路径写 _repair_awaiting_remerge=False，
            # 保留续做路径（_recovery_preserve_spec 通过）标记原样随条目保留
            # （code-review item 05fdeeaeb86d：原文案声称「清除标记」与本出口
            # 实际行为不符，改为如实陈述）。
            self.logger.warning(
                "state_machine",
                f"待 re-merge 标记但 branch 缺失 '{name}' — 本出口不清除标记，"
                f"回落调用方保留/清空分支处置（清空重建写 False、保留续做原样保留）",
            )
            return False
        if project_root is None or worktree_manager is None:
            return False
        try:
            merge_info = worktree_manager.merge_back_from_branch(branch)
            remerge_ok, remerge_error = merge_info
        except Exception as e:
            self.logger.warning(
                "state_machine",
                f"恢复期 re-merge-back 异常 '{name}'（branch '{branch}'）: {e}",
            )
            return False
        if not remerge_ok:
            # ── spec 目录在飞编辑顺延（evo-merge-back-spec-dir-inflight-guard
            # D1/D1a）── 恢复期 re-merge-back 被卫检查顺延（spec_dir_inflight=True）：
            # 主树 spec 目录有未提交改动，**MUST NOT** 消费 _repair_awaiting_remerge
            # 标记——原样保留待下一轮恢复/重排再试（等价于「视为尚未尝试合并」）。
            # 若清除标记会让「仅剩合并」的分支退回 ready 全新派发，白废已完成的实现。
            # 顺延的有界上限由 dispatch 调用方（D2）承载；此处是 daemon 重启单次的
            # 有界短窗（不自旋），由下一次重启/人工提交解除。
            # [fenix-ignore:143b2435ac7b] 非缺陷：2015 行元组解包只给新名字赋值、不重绑 merge_info，其仍是 MergeConflictInfo 对象，getattr 读到真实 spec_dir_inflight（test_state_machine_recovery_remerge_keeps_marker 已覆盖此分支）
            if getattr(merge_info, "spec_dir_inflight", False):
                # 顺延事实带出（code-review item d2671999d33c）：调用方据
                # deferred_out["deferred"] 跳过本 spec 的后续保留/清空分支。
                if deferred_out is not None:
                    deferred_out["deferred"] = True
                self.logger.warning(
                    "state_machine",
                    f"恢复期 re-merge-back 顺延 '{name}'（branch '{branch}'）: "
                    f"{remerge_error} — spec 目录在飞编辑，保留待 re-merge 标记"
                    f"待下一轮再试",
                )
                return False
            # re-merge 失败：清除标记后回落既有保留续做路径（tasks 4.3）——
            # 保留 branch/implementer_run + _recovery_resume，spec 落 ready，
            # 由下一轮 run 的正常 merge-back 经 _should_enter_repair 进入
            # 既有 repair/熔断通道。MUST NOT 静默清空该 spec 状态。
            # 标记清除写与成功路径同款锁内 frozen 复查（code-review
            # f45f6822a35f，对齐下方 f9a26038d5ae 冻结让位口径）：update_spec
            # 的冻结剥离只针对 status 写（_apply_updates_entry），非 status
            # 的标记清除在冻结条目上照常落盘——若在 re-merge 的 git 窗口内
            # spec 恰被人工冻结，标记被消费而调用方回落的两条恢复路径均带
            # frozen 复查、恢复写全部放弃，spec 以 implementing+frozen 滞留
            # 且标记已丢，解冻后无法再消费「零派发直接合并」路径。冻结时
            # 整体跳过清除、标记原样保留（update_spec 单条目写语义显式展开，
            # 同 mark_frozen_hold 先例无第二份实现；方法返回值语义不变恒
            # False）。
            applied: dict = {}
            skip: dict = {}

            def _mutate(specs):
                fresh = specs.get(name)
                if fresh is None:
                    return False, False
                # frozen 单项复查口径收敛到共享 helper（code-review
                # cbeed5658d6d，f45f6822a35f 冻结让位口径）：本写为非 status
                # 标记清除、取消保持复查未参与（既有口径保持不变），失败
                # 策略与锁外文案留在本调用方。
                allowed, recheck_skip = self._recovery_recheck_locked(
                    fresh, include_cancelled_hold=False)
                skip.update(recheck_skip)
                if not allowed:
                    return False, False
                found = self._apply_updates_entry(
                    specs, name, {"_repair_awaiting_remerge": False}, applied)
                return found, found

            if self._mutate_locked(_mutate):
                self._log_update_applied(name, applied)
                self.logger.warning(
                    "state_machine",
                    f"恢复期 re-merge-back 失败 '{name}'（branch '{branch}'）: "
                    f"{remerge_error} — 清除待 re-merge 标记，回落保留续做",
                )
            elif skip.get("frozen"):
                self.logger.warning(
                    "state_machine",
                    f"跳过恢复期 re-merge 失败标记清除：'{name}' 已在 re-merge "
                    f"窗口内被冻结——_repair_awaiting_remerge 标记原样保留"
                    f"（与成功路径冻结让位同口径），回落保留/清空分支由其自带"
                    f"frozen 复查放弃恢复写，待解冻后下一轮消费",
                )
            else:
                self.logger.warning("state_machine", f"SPEC not found: {name}")
            return False
        # re-merge 成功：推进 implemented，收口字段对齐 repair re-merge 路径。
        # 锚点回写（implementer_run/branch）在 .STATE.md.lock 锁内以最新条目
        # 复核（与 freeze_spec code-fix d266d19c4860 / unfreeze_spec
        # fenix-fix f5a17d596717 同一口径，code-fix b609ecf63750）：上方 entry
        # 是 recover_interrupted 经 get_by_status 取的锁外快照，与本写之间隔着
        # merge_back_from_branch 的 git 子进程（窗口可达秒级），期间
        # dashboard/admin 等其他写者若已改写或清空锚点，快照旧值会在本写中
        # 复活。合并已不可逆，复核不一致时不回滚推进（回滚会让「仅剩合并」的
        # spec 滞留 implementing 反复重试已合并分支），仅放弃快照锚点回写、
        # 保留锁内最新值并 WARNING 留痕。
        updates: dict = {
            "status": SpecStatus.IMPLEMENTED,
            "error": None,
            "_retry_count": 0,
            "_merge_fp": None,
            "_merge_streak": 0,
            REDISPATCH_SAME_CAUSE_STREAK_FIELD: 0,
            "_redispatch_cause_fp": None,
            "_repair_round": 0,
            "_repair_merge_error": None,
            "_repair_awaiting_remerge": False,
        }
        applied: dict = {}
        anchor_recheck: dict = {}
        skip: dict = {}

        def _mutate(specs):
            # 快照锚点复核口径收敛到共享 helper（code-review 6e8fb8190679）；
            # 失败策略（放弃锚点回写、推进不回滚）留在本调用方分支。
            fresh, matched = self._anchor_recheck_locked(
                specs, name, entry, ("branch", "implementer_run")
            )
            if not fresh:
                # SPEC 已在 re-merge 的 git 窗口内被并发删除（code-review
                # 1b4fc51aac73）：缺失事实带出锁外，收口出口据此跳过假成功
                anchor_recheck["missing"] = True
            # 冻结/取消保持复查口径收敛到共享 helper（code-review
            # cbeed5658d6d）：git 窗口内被冻结时 status 写被剥离、状态实际
            # 未推进（假成功不计，f9a26038d5ae）；被人工取消时收口写携带
            # status=implemented 会把标记清回 False 并推进状态
            # （2e0a5e6250cc）。本收口不带快照 status 复查（合并已不可逆、
            # 推进不回滚），失败策略（整体跳过本写）与文案留在本调用方。
            allowed, recheck_skip = self._recovery_recheck_locked(fresh)
            skip.update(recheck_skip)
            if not allowed:
                return False, False
            if matched:
                updates["implementer_run"] = entry.get("implementer_run")
                updates["branch"] = branch
            else:
                anchor_recheck["snapshot"] = entry
                anchor_recheck["fresh"] = fresh
            found = self._apply_updates_entry(specs, name, updates, applied)
            return found, found

        if not self._mutate_locked(_mutate):
            if skip.get("frozen"):
                self.logger.warning(
                    "state_machine",
                    f"跳过恢复期 re-merge 收口：'{name}' 已在 re-merge 窗口内"
                    f"被冻结——收口写整体放弃（status 未推进，不计成功，"
                    f"remerge/consume_legacy 不触发），冻结 error 不被覆盖",
                )
                return False
            if skip.get("cancelled_hold"):
                self.logger.warning(
                    "state_machine",
                    f"跳过恢复期 re-merge 收口：'{name}' 已在 re-merge 窗口内"
                    f"被人工取消（取消保持标记在场）——收口写整体放弃（status "
                    f"未推进，不计成功，remerge/consume_legacy 不触发），"
                    f"人工取消保持不被恢复写覆盖",
                )
                return False
            if anchor_recheck.get("missing"):
                # SPEC 已被并发删除：不记假成功、不触发收口副作用——此前本
                # 出口只记一条 SPEC not found warning 后无条件执行
                # remerge_callback/consume_legacy 并输出「成功 → implemented」
                # 日志返回 True（缺失 spec 不会被本路径复活、无状态损坏，但
                # 审计日志与下游副作用失真）。返回 False 交调用方按缺失处置。
                self.logger.warning(
                    "state_machine",
                    f"SPEC not found: {name}（恢复期 re-merge 窗口内被并发删除）"
                    f"— 跳过 remerge 收口回调与 consume_legacy，不计成功",
                )
                return False
            self.logger.warning("state_machine", f"SPEC not found: {name}")
            # code-review 90fa33787d14：历史「not found 落入假成功」残留出口——
            # 仅当 _anchor_recheck_locked 判 fresh（specs 有条目）而
            # _apply_updates_entry 判 not found（同一把锁内读同一 specs 字典）
            # 同时成立时可达，实际不可达；显式 return False 与上方 missing 出口
            # 及 docstring「True 表示 re-merge 成功并已推进 implemented」口径
            # 一致，避免不变式被后续改动打破时复活为假成功（跳过收口回调与
            # consume_legacy，不计成功）。
            return False
        elif anchor_recheck:
            _snap = anchor_recheck["snapshot"]
            _fresh = anchor_recheck["fresh"]
            self.logger.warning(
                "state_machine",
                f"Recovery remerge anchor recheck: spec '{name}' 的 branch/"
                f"implementer_run 锚点在恢复期 re-merge 期间被并发改写（快照 "
                f"branch={_snap.get('branch')!r}/implementer_run="
                f"{_snap.get('implementer_run')!r}，最新 branch="
                f"{_fresh.get('branch')!r}/implementer_run="
                f"{_fresh.get('implementer_run')!r}）——放弃快照锚点回写，"
                f"以最新条目为准推进 implemented",
            )
            # 本分支 updates 仍经 _apply_updates_entry 应用并全量落盘，MUST
            # 同步留痕（code-review item 6c9884409d1b，与 unfreeze_spec 出口
            # 对齐：先 WARNING 后无条件 _log_update_applied）——否则「有写必有
            # Updated SPEC 记录」的审计口径对该次推进不可见。
            self._log_update_applied(name, applied)
        else:
            self._log_update_applied(name, applied)
        # 收口副作用回调（PMEngine 侧注入；tasks 4.2 依赖接线）
        if remerge_callback is not None:
            try:
                remerge_callback(name)
            except Exception as e:
                self.logger.warning(
                    "state_machine",
                    f"恢复期 re-merge 收口回调失败 '{name}'（非阻塞）: {e}",
                )
        # consume_legacy 属 worktree_manager 既有形参，不在此列（tasks 4.2）
        try:
            if worktree_manager is not None:
                worktree_manager.consume_legacy(name)
        except Exception as e:
            self.logger.warning(
                "state_machine",
                f"恢复期 re-merge consume_legacy 失败 '{name}'（非阻塞）: {e}",
            )
        self.logger.info(
            "state_machine",
            f"恢复期 re-merge-back 成功 '{name}'（branch '{branch}'）→ implemented",
        )
        return True

    def _resolve_preserved_branch(
        self, name: str, entry: dict, project_root=None, worktree_manager=None,
        *, context: str = "Recovery preserve",
        reason_out: Optional[dict] = None,
    ) -> tuple:
        """共享保留判定主体（add-freeze-stop-inflight-agents 2.4）。

        从 _recovery_preserve_spec 提取、供其与 unfreeze_spec 续做接线共用——
        MUST NOT 保留第二份平行副本（前缀表/解析口径漂移已有事故先例：
        评审前缀表漂移、-r<n> 剥除口径漂移）。三层分支解析（fix-recovery-
        branch-anchor D2）+ rev-list 非空闸门 + resolve_resume_site 载体三态：

        1. STATE.branch；
        2. ``find_worktree_by_spec``（在册 worktree 事实查询）；
        3. ``find_branches_by_spec``（git 分支命名空间枚举，worktree 已清
           只剩分支时命中；候选经「已含基线」优先排序，零提交候选已剔除）。
        第三层命中时走既有 rev-list 非空闸门与 resolve_resume_site 载体处置。

        闸门基线经共享解析器 ``resolve_base_branch`` 取（evo-fix-resume-
        base-branch-portability 2.1）：origin/HEAD → 本地 main → master →
        回退 "main"，不再硬编码 ``main``——非 main 主干仓库（master 主干
        无 remote）此前 rev-list 恒非零退出、必走清空重建。

        Returns: ``(resolved_branch, wt)`` 判定通过（分支可解析、相对解析
        基线有未合并提交、载体可用）；``(branch, None)`` 分支可解析且有未合并
        提交但载体三态暂不可用（Task 7.2：锚点不丢，交调用方重建载体）；
        ``(None, None)`` 判定不通过（锚点不可得/分支缺失/零提交）。
        ``reason_out``（可选出参，code-review 4d27cebacfa8）：回落路径经
        ``reason_out["reason"]`` 带出真实原因短句（锚点缺失/分支不可解析/
        零提交/rev-list 异常/载体不可用），供调用方按原因分流留痕——此前
        多类回落在调用方共用同一文案，STATE.branch 在场时被误报为三处锚点
        均不可得；判定通过时不写该键。
        """
        def _set_reason(text: str) -> None:
            # 回落原因带出（code-review 4d27cebacfa8）：文案单源留在本方法，
            # 调用方只按真实原因留痕，不另持第二份平行口径。
            if reason_out is not None:
                reason_out["reason"] = text

        if project_root is None or worktree_manager is None:
            _set_reason("续做上下文不可得（project_root/worktree_manager 缺失）")
            return None, None
        branch = entry.get("branch")
        ns_candidates: list = []
        if not branch:
            # 首轮在飞 run（STATE branch 未写，run 未到终态即被强杀）→ 回落
            # worktree_manager 的 spec → worktree 事实查询（git 真相，不依赖
            # 重启即失的内存表），反查该 spec 在册 worktree 归属分支。
            resolved = worktree_manager.find_worktree_by_spec(name)
            if resolved is not None:
                branch = resolved[1]
                self.logger.warning(
                    "state_machine",
                    f"{context}: STATE branch 缺失，经 git 事实查询回落 "
                    f"spec '{name}' 在册 worktree → branch '{branch}'",
                )
        if not branch:
            # 第三层：git 分支命名空间枚举（worktree 已清只剩分支的窗口）。
            # 候选已按「已含基线」优先排序、零提交候选剔除（D2/tasks 2.5）。
            ns_candidates = worktree_manager.find_branches_by_spec(name)
            if ns_candidates:
                best = ns_candidates[0]
                branch = best["branch"]
                cand_names = [c["branch"] for c in ns_candidates]
                self.logger.warning(
                    "state_machine",
                    f"{context}: STATE 与在册 worktree 双缺失，"
                    f"经分支命名空间枚举回落 spec '{name}' → 选中 "
                    f"branch '{branch}'（候选: {cand_names}）",
                )
        if not branch:
            # 锚点不可得早退：强制留痕（tasks 7.1）
            _set_reason("三处锚点均不可得（STATE.branch 缺失、在册 worktree "
                        "无命中、分支命名空间枚举无候选）")
            self.logger.warning(
                "state_machine",
                f"{context}: spec '{name}' 三处锚点均不可得——"
                f"STATE.branch 缺失、在册 worktree 无命中、"
                f"分支命名空间枚举："
                f"{'无候选' if not ns_candidates else [c['branch'] for c in ns_candidates]}",
            )
            return None, None
        try:
            # 分支可解析 + 相对解析基线有未合并提交（rev-list --count > 0）。
            # 基线经共享解析器取（evo-fix-resume-base-branch-portability
            # 2.1）：origin/HEAD → 本地 main → master → 回退 "main"，非
            # main 主干仓库不再恒走清空重建。解析器自身吞异常回退常量、
            # 不抛错；分支不存在时 rev-list 非零退出 → 走现行清空路径。
            base = resolve_base_branch(project_root)
            ahead = subprocess.run(
                ["git", "-C", str(project_root), "rev-list", "--count", f"{base}..{branch}"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if ahead.returncode != 0:
                _set_reason(f"分支不可解析（rev-list {base}..{branch} 非零退出）")
                return None, None
            try:
                ahead_commits = int(ahead.stdout.strip() or "0")
            except ValueError:
                _set_reason("分支不可解析（rev-list 输出非整数）")
                return None, None
            if ahead_commits <= 0:
                # 分支与锚点俱在、工作已全部合并进基线：非「锚点不可得」形态
                _set_reason("分支已含基线、无未合并提交")
                return None, None
        except (subprocess.TimeoutExpired, OSError):
            _set_reason("rev-list 超时/系统错误（git 子进程不可用）")
            return None, None
        # 三态载体处置：在场原地 / 缺失重建 / 不可用降级
        wt, resolved_branch = worktree_manager.resolve_resume_site(name, branch)
        if wt is None:
            # fix-relocation-writeback-layer Task 7.2：载体三态暂不可用
            # （worktree 被实现 run 占用/重建失败）MUST NOT 连带丢弃已解析的
            # 分支锚点——返回 ``(branch, None)`` 让 unfreeze 续做接线仍记录
            # 续做分支 + _recovery_resume，由 dispatch 按三态重建载体。
            # 兼容性：_recovery_preserve_spec 以 ``wt is None`` 判定不通过，
            # 行为不变；unfreeze_spec 据第二元是否为 None 分流。
            _set_reason(f"分支 '{branch}' 已解析但无可用载体（三态判定失败）")
            self.logger.warning(
                "state_machine",
                f"{context} unavailable for '{name}': branch '{branch}' "
                f"无可用载体（三态判定失败）——保留分支锚点交 dispatch 重建",
            )
            return branch, None
        return resolved_branch, wt

    def _recovery_preserve_spec(
        self, name: str, entry: dict, project_root=None, worktree_manager=None,
        *, reason_out: Optional[dict] = None,
    ) -> bool:
        """实现中断的恢复保留判定与三态载体处置（interrupt-recovery-preserve D4/D5）。

        判定主体已提取为 ``_resolve_preserved_branch``（add-freeze-stop-
        inflight-agents 2.4 共享单点，本方法与其零漂移），此处仅负责判定通过
        后的更新集写入。

        判定：branch 在册、分支可解析、且 rev-list 相对解析基线（共享解析器
        ``resolve_base_branch``）非空（有未合并提交）→ 保留。载体处置经
        worktree_manager 三态
        单源查询（is_available）：在场原地登记（受清理豁免）；缺失在既有分支
        上重建 worktree；不可用降级清空重建并 WARNING。

        锚点回写在 ``.STATE.md.lock`` 锁内以最新条目复核（与 freeze_spec 同一
        口径，code-fix b609ecf63750）：快照锚点在保留判定的 git 窗口内被并发
        改写时放弃本写并 WARNING，返回 False 回落调用方清空重建路径。

        Returns: True 表示已保留并写入恢复续做标记（调用方计入 recovered）；
        False 表示判定未通过、锚点复核不一致（并发改写），或 SPEC 已在本方法
        的 git 窗口内被并发删除（code-review 1b4fc51aac73，不计入 recovered），
        或 SPEC 已在本方法的 git 窗口内被并发冻结（code-review f9a26038d5ae：
        锁内 frozen 复查整体跳过本写，恢复续做未落盘不计入 recovered；调用方
        回落的清空重建路径同带 frozen 复查，冻结现场不被任何恢复写覆盖），
        或 SPEC 已在本方法的 git 窗口内被人工取消（code-review
        2e0a5e6250cc：锁内 _cancelled_hold 复查同款出口整体跳过本写，取消
        保持不被恢复写覆盖；调用方回落路径同带取消保持复查，恢复写全部
        放弃）。
        ``reason_out``（可选出参）原样透传 ``_resolve_preserved_branch`` 的回落
        原因（仅判定未通过/载体不可用路径），供调用方按真实原因分流留痕；
        锚点复核不一致/并发删除出口不写该键，冻结出口写专属回落原因
        （code-review e841f18d2e62，与上下文缺失出口 3154878e97e2 同口径，
        不被调用方默认文案误报）。
        """
        if project_root is None or worktree_manager is None:
            # 上下文缺失早退同样带出真实回落原因（code-review 3154878e97e2，
            # 文案与 _resolve_preserved_branch 同源）：否则调用方 recover_
            # interrupted 的 clear_reason 回退默认文案，把「续做上下文不可得」
            # 误报为锚点复核不一致/SPEC 已被并发删除。
            if reason_out is not None:
                reason_out["reason"] = (
                    "续做上下文不可得（project_root/worktree_manager 缺失）"
                )
            return False
        resolved_branch, wt = self._resolve_preserved_branch(
            name, entry, project_root, worktree_manager, reason_out=reason_out)
        if wt is None:
            return False
        self.logger.warning(
            "state_machine",
            f"Recovering interrupted SPEC '{name}' with preserved branch "
            f"'{resolved_branch}' (ahead of main) — resume continuation, "
            f"worktree={wt}",
        )
        updates: dict = {
            "status": SpecStatus.READY,
            "error": f"Recovered from interrupted state: implementing "
            f"(resume preserved branch)",
            "implementer_run": entry.get("implementer_run"),
            "tester_run": None,
            "branch": resolved_branch,
            # dispatch 层据此识别「恢复续做」路径：在保留分支的 worktree 内
            # resume（claude --resume + 继承注记），而非从零新建分支。
            "_recovery_resume": True,
            # WIP 等待标志复位（evo-add-wip-defer-merge-retry-consumer 1.2，
            # 清除写点之一）：保留续做落 ready 后恢复 run 在飞期间，陈旧
            # 标志会让周期消费者把半成品分支过早 merge 进主树、并与在飞
            # run 收尾竞态。不变式「implementing + _wip_gate_deferred ⇒
            # 无在飞实现 run」由 boot 复位写点 + implementing→ready 中央
            # 清除（_apply_updates_entry 单点，封住 admin 处置复位/人工
            # ready 重派的稳态绕行）+ 消费者扫描兜底清理共同保证——boot
            # 复位 MUST 清标志。
            "_wip_gate_deferred": False,
            "_retry_count": 0,
            "_merge_fp": None,
            "_merge_streak": 0,
            REDISPATCH_SAME_CAUSE_STREAK_FIELD: 0,
            "_redispatch_cause_fp": None,
        }
        # 锚点回写（implementer_run/branch）在 .STATE.md.lock 锁内以最新条目
        # 复核（与 freeze_spec code-fix d266d19c4860 / unfreeze_spec
        # fenix-fix f5a17d596717 同一口径，code-fix b609ecf63750）：上方 entry
        # 是 recover_interrupted 经 get_by_status 取的锁外快照，与本写之间隔着
        # _resolve_preserved_branch 的 git 子进程（窗口可达秒级），期间
        # dashboard/admin 等其他写者若已改写或清空锚点，快照旧值会在本写中
        # 复活，续做判定拿到陈旧 run 锚。update_spec 的单条目写语义在此显式
        # 展开（_mutate_locked + _apply_updates_entry + _log_update_applied）：
        # 复核不一致则放弃本写并 WARNING 留痕，返回 False 回落调用方清空重建
        # 路径（该路径只写常量、无快照锚点回写，不会复活陈旧值）。
        applied: dict = {}
        anchor_recheck: dict = {}
        skip: dict = {}

        def _mutate(specs):
            # 快照锚点复核口径收敛到共享 helper（code-review 6e8fb8190679）；
            # 失败策略（锚点不一致整体放弃本写）留在本调用方分支。
            fresh, matched = self._anchor_recheck_locked(
                specs, name, entry, ("branch", "implementer_run")
            )
            if not fresh:
                # SPEC 已在保留判定的 git 窗口内被并发删除（code-review
                # 1b4fc51aac73）：缺失事实带出锁外，收口出口据此跳过假成功
                anchor_recheck["missing"] = True
            # 冻结/取消保持复查口径收敛到共享 helper（code-review
            # cbeed5658d6d）：git 窗口内被冻结时 status=ready 写被剥离、
            # 恢复续做实际未落盘（f9a26038d5ae，调用方回落清空重建路径同样
            # 带 frozen 复查）；被人工取消时本写携带 status=ready 会把标记
            # 清回 False 并推进状态（2e0a5e6250cc）。本写不带快照 status
            # 复查，失败策略（整体放弃本写 + 专属回落原因）与文案留在本调用方。
            allowed, recheck_skip = self._recovery_recheck_locked(fresh)
            skip.update(recheck_skip)
            if not allowed:
                return False, False
            if matched:
                found = self._apply_updates_entry(specs, name, updates, applied)
            else:
                anchor_recheck["snapshot"] = entry
                anchor_recheck["fresh"] = fresh
                found = False
            return found, found

        if not self._mutate_locked(_mutate):
            if skip.get("frozen"):
                # 冻结出口同样带出专属回落原因（code-review e841f18d2e62，与
                # 上下文缺失出口 3154878e97e2 同口径）：否则调用方 recover_
                # interrupted 的 clear_reason 回退默认文案，把「恢复窗口内被
                # 并发冻结」误报为锚点复核不一致/SPEC 已被并发删除。
                if reason_out is not None:
                    reason_out["reason"] = (
                        "保留判定未通过（git 窗口内被并发冻结，恢复续做未落盘）"
                    )
                self.logger.warning(
                    "state_machine",
                    f"跳过恢复保留续做：'{name}' 已在保留判定窗口内被冻结"
                    f"——恢复写整体放弃，不计入 recovered",
                )
                return False
            if skip.get("cancelled_hold"):
                # 取消保持出口同带专属回落原因（与上方冻结出口 e841f18d2e62
                # 同口径）：否则调用方 recover_interrupted 的 clear_reason
                # 回退默认文案，把「恢复窗口内被人工取消」误报为锚点复核
                # 不一致/SPEC 已被并发删除。
                if reason_out is not None:
                    reason_out["reason"] = (
                        "保留判定未通过（git 窗口内被人工取消，取消保持标记"
                        "在场，恢复续做未落盘）"
                    )
                self.logger.warning(
                    "state_machine",
                    f"跳过恢复保留续做：'{name}' 已在保留判定窗口内被人工取消"
                    f"（取消保持标记在场）——恢复写整体放弃，不计入 recovered",
                )
                return False
            if anchor_recheck.get("missing"):
                # SPEC 已被并发删除：不再走下方「SPEC not found → return True」
                # 假成功出口（否则调用方把已删 spec 计入 recovered，与 docstring
                # 「True 表示已保留并写入恢复续做标记」相悖）。返回 False。
                self.logger.warning(
                    "state_machine",
                    f"SPEC not found: {name}（恢复期保留判定窗口内被并发删除）"
                    f"— 不计入 recovered",
                )
                return False
            if anchor_recheck:
                _snap = anchor_recheck["snapshot"]
                _fresh = anchor_recheck["fresh"]
                self.logger.warning(
                    "state_machine",
                    f"Recovery preserve anchor recheck: spec '{name}' 的 "
                    f"branch/implementer_run 锚点在保留判定后被并发改写（快照 "
                    f"branch={_snap.get('branch')!r}/implementer_run="
                    f"{_snap.get('implementer_run')!r}，最新 branch="
                    f"{_fresh.get('branch')!r}/implementer_run="
                    f"{_fresh.get('implementer_run')!r}）——放弃恢复续做回写，"
                    f"回落清空重建路径；清空重建按既有字段集硬清 "
                    f"branch/implementer_run、不复核本处最新值（code-review "
                    f"item 4008031b72ad），窗口内并发改写的最新锚点不被保留",
                )
                return False
            self.logger.warning("state_machine", f"SPEC not found: {name}")
            # code-review 90fa33787d14：历史「not found → 假成功返回 True」
            # 残留出口——仅当 _anchor_recheck_locked 判 fresh（specs 有条目）
            # 而 _apply_updates_entry 判 not found（同一把锁内读同一 specs
            # 字典）同时成立时可达，实际不可达；显式 return False 与上方
            # missing 出口及 docstring「True 表示已保留并写入恢复续做标记」
            # 口径一致，避免不变式被后续改动打破时复活假成功（误把已删 spec
            # 计入 recovered）。
            return False
        self._log_update_applied(name, applied)
        return True
