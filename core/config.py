"""
config.py — Configuration loader for Fenix Harness.

Reads and validates config.yaml, providing typed access to all settings.
"""

import copy
import json
import logging
import math
import os
import re
import yaml
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .alert_lifecycle import DEFAULT_SELF_HEAL_QUIET_MINUTES

# 用户级配置目录：与项目级同名 `.fenix/config.yaml`，作用域由所在目录决定。
# FENIX_HOME 覆盖（fix-windows-service-userprofile）：语义 = home 替代——
# 设了 FENIX_HOME 时按 `Path(FENIX_HOME) / ".fenix"` 解析（与缺省路径形态
# 一致：FENIX_HOME 指向真实用户 home 时用户级配置即 `%FENIX_HOME%\.fenix\`
# config.yaml）；未设时保持现状 `Path.home() / ".fenix"`。服务环境漂移
# （LocalSystem 解析到 systemprofile）时的防御性逃生口：服务环境注入正确
# FENIX_HOME 即可让用户级配置按真实 home 解析。
# 单源纪律：全库用户级配置目录消费 MUST 经本常量或门面派生
# （core/dashboard/data.USER_CONFIG_PATH = 本常量 / "config.yaml"），
# 禁止旁路 Path.home() 重复推导；import 期一次性绑定（进程环境在服务
# 生命周期内视为稳定，FENIX_HOME 是重配手段非运行时热切换开关）。
_logger = logging.getLogger("fenixd.config")

# import 期守卫（code-review item d0b04910abae，仿 core/dashboard/registry.py
# DEFAULT_CONFIG 的 item 6a253f87f603 同款守卫写法）：HOME 未设置且 passwd 无
# 对应用户的容器/服务账号环境下 Path.home() 抛 RuntimeError，会使 import
# core.config 本身直接失败——daemon、CLI、dashboard 等以本模块为底层依赖的
# 入口在启动前即崩。按 registry 同款异常口径降级为相对路径 `.fenix`
# （通常不存在，用户级配置读取视为缺失）并 WARNING 留痕；FENIX_HOME 覆盖
# 语义与 import 期一次性绑定不变。
try:
    USER_CONFIG_DIR = (
        Path(os.environ["FENIX_HOME"]) / ".fenix"
        if os.environ.get("FENIX_HOME") else Path.home() / ".fenix"
    )
except (OSError, RuntimeError, TypeError, ValueError) as _home_exc:
    _logger.warning(
        "无法解析用户主目录，USER_CONFIG_DIR 降级为相对路径 .fenix: %s",
        _home_exc,
    )
    USER_CONFIG_DIR = Path(".fenix")

# ── fix-stuck-threshold-unify：stuck 阈值单源派生 ──────────────────
# D1：派生宽限常量（秒），非配置项。阈值 = run_timeout_seconds + 该宽限，
# 保证 runner 自身超时终止与 auto-recovery 恢复判定之间留确定性时序余量。
STUCK_GRACE_SECONDS = 600
# D4：run_timeout_seconds 缺失或 ≤0 时的派生回退基准（9000+600=9600）。
RUN_TIMEOUT_FALLBACK_SECONDS = 9000
STUCK_FALLBACK_SECONDS = RUN_TIMEOUT_FALLBACK_SECONDS + STUCK_GRACE_SECONDS
# planned-restart-drain D1：规划性重启排水窗口相对 supervisor SIGKILL 等待的
# 终止收口安全余量（秒）——保证超窗有序终止（SIGTERM+宽限+SIGKILL）与 sidecar
# 保全收口不被 supervisor 截断。取值 ≥10s 且不小于单 run terminate 宽限
# （core/agent_runner/liveness.py AGENT_TERMINATE_GRACE_SECONDS）。
PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS = 10
# evo-drain-inflight-run-protection 1.1：agents.run_drain_max_seconds 缺省
# （60→300）。2026-11-10 强制重启在 50s 排水窗内 SIGKILL 了跑了 106 分钟的
# 全仓审查 run——60s 缺省对维护车道（code-review 单批可达小时级）形同虚设，
# 缺省提到 300s；批粒度收尾由 checkpoint 旗标响应承担（见 spec 同名 SPEC）。
RUN_DRAIN_MAX_SECONDS_DEFAULT = 300.0
# evo-drain-inflight-run-protection 1.1：shutdown≤0（快速停机申报）部署的
# planned restart 收口路径 SIGKILL 等待回退值，与 bin/fenixd_supervisor.py
# 同名常量双侧同源（supervisor 先于 daemon 启动、不能反向 import core，
# 同字面 + 注释互指为既有 DRAIN_MARGIN_SECONDS 先例的协调方式）。
# 取值 = 目标排水窗 300s + PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS 10s，
# 使 shutdown=0 部署的有效排水窗恰为 300s（≥300 达标线）。仅作用 planned
# restart 收口路径；非规划性停机（stop flag）的 SIGKILL 等待回退语义不变
# （supervisor 侧 DEFAULT_SIGKILL_WAIT_SECONDS=60 保持）。
PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS = 310
# D5：supervision 超时监督默认值（单源派生，supervision-timeout-config-consistency）。
# 单次续期 extension_seconds、次数上限 max_extensions、总墙钟上限 absolute_max_seconds
# （命中即无条件终止，封闭续期的成本风险）、活性判定窗口 judge_window（秒）。
# 本表由 liveness 运行时（_supervision_settings）与 supervision 下限派生共用，
# 禁止两处各自手写常数（消除 22200/18600 双份表述）。
SUPERVISION_DEFAULTS = {
    "enabled": True,
    "extension_seconds": 1800,
    "max_extensions": 2,
    "absolute_max_seconds": 7200,
    "judge_window": 600,
}
# 归一层单点负责的数字键（code-review item e5d79d80f32c）：_supervision_settings
# 第一层拷贝跳过本键集（其写入被归一层无条件覆盖，属死效果），键集与归一层
# 循环结构化共用，避免两份名单漂移。
_SUPERVISION_NUMERIC_KEYS = (
    "extension_seconds",
    "max_extensions",
    "judge_window",
    "absolute_max_seconds",
)
# fast-track higher 档（_fast_track_scale_tier == "higher"）的续期预算加成：
# 默认 max_extensions 2 → 4，使大任务面 spec 获得更充足超时预算。配置校验层
# 下限按「最大可达续期预算」取 max_extensions + 该加成（保守口径，与 liveness
# 运行时 fast-track 加成语义一致；仅在基础预算 2×1800 时，higher 档运行时仍
# 命中同文案 ERROR，「消除 ERROR 复发」目标落空——实测依据见 proposal）。
SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS = 2

# ── evo-add-impl-wallclock-budget-sizing 1.3：impl 车道墙钟 sizing 缺省 ────
# 档位函数（core/fast_track_result.get_impl_wallclock_sizing_config）与设置
# 读侧共用的单点缺省（禁两处手写，沿 SUPERVISION_DEFAULTS 单源纪律）：
# - enabled：sizing 总开关，缺省开（大 spec 抬续期预算，消除 potplayer 形
#   「轮数 sizing 已生效但墙钟仍烧满硬上限被 SIGKILL」主浪费段）；
# - full_scale_threshold：规模阈值，**严格大于**才抬（与 budget_tier_for_scale /
#   轮数 sizing 判定形态同源），缺省与轮数 sizing 同值 45（语义独立不共用常量，
#   两处阈值后续可独立收敛）；
# - extra_extensions：抬升幅度（max_extensions += extra），泛化 fast-track
#   higher 档 +2 先例（SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS）。
# absolute_max_seconds 封顶语义不变：sizing 只扩「续期预算」，不触碰绝对上限
# （防失控 run 无限独占车道）。supervision_floor 协同复核结论（design 决策 5）：
# 运行时下限由 liveness 以抬升后的实际续期预算作 extension_budget 入参派生
# （liveness 先抬 max_extensions、后调 supervision_floor，与 fast-track higher
# 档同机制），configured_abs_max < floor 时既有 ERROR 守护与抬升兜底照常生效，
# 本表新增键不触碰 supervision_floor / supervision_config_floor 派生公式；
# 配置校验层最大下限（supervision_config_floor）仍按 fast-track 最大部署口径，
# impl sizing 抬得更高时走运行时 ERROR + 抬升兜底路径（有界：续期轮次有限）。
IMPL_WALLCLOCK_SIZING_DEFAULTS = {
    "enabled": True,
    "full_scale_threshold": 45,
    "extra_extensions": 2,
}

# ── add-bug-repair-mode-config：admin.bug_repair_mode 取值枚举 ────────
# bug-found 处置的修复方式：inplace（原地打回，缺省）/ derive（派生 fix-* 子
# SPEC）。枚举而非布尔，为未来第三种修复策略留扩展位（design D1）。
VALID_BUG_REPAIR_MODES = ("inplace", "derive")

# ── add-daily-self-review：admin.self_review 段 ──────────────────────
# run_at 缺省 02:00（每晚时间点），enabled/read_todo 缺省 false（纯增量，
# 零行为变化）。run_at 非法值打 ERROR 并回退本缺省（design「Migration
# Plan」：enabled 缺省 false，开启后次日生效）。
SELF_REVIEW_DEFAULT_RUN_AT = "02:00"
# 结尾用 \Z 而非 $（code-review item 8439a709a168）：$ 在末尾换行符之前也
# 断言成功，"12:30\n" 这类带尾随换行的值会漏过校验流入生效配置；\Z 要求
# 整串精确匹配 HH:MM（.match 锚定开头，与 \Z 合成 fullmatch 语义）。
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")

# ── add-knowledge-audit-run-at：knowledge.audit_run_at 缺省时点 ──────
# 每日知识审计（knowledge_daily_check 体检段）的触发时点，本地时间 HH:MM，
# 缺省 04:00：错开午夜窗口（自省 00:00 / 代码审查 00:30 起跑的 429 风暴段），
# 此时审查与修复链基本收尾，审计（含机械自修写知识页）不与蒸馏 / 审查抢
# 同一批文件。非法值回退本缺省并经 _warn_reader_once 留痕。
KNOWLEDGE_AUDIT_DEFAULT_RUN_AT = "04:00"

# ── add-framework-self-evolution：self_evolution 段 ──────────────────
# auto_accept 缺省 false（纯增量，用户显式开启后才自动接受）。
# max_items_per_run 缺省 20，上界 200（非法回退缺省，不阻塞 daemon 启动）。
# spec_run_at 缺省 None = 立项后立即执行（存量配置无此键即保持现状）；值为
# "HH:mm" 时表示「每日该时刻执行」——立项时把新 SPEC 的 start_after 排到下一个
# 该时刻，到点前 dispatch 静默跳过。时区口径与 admin.self_review.run_at 一致
# （本地时区；落盘 start_after 仍为 UTC ISO）。
SELF_EVOLUTION_AUTO_ACCEPT_DEFAULT = False
SELF_EVOLUTION_MAX_ITEMS_DEFAULT = 20
SELF_EVOLUTION_MAX_ITEMS_UPPER = 200
SELF_EVOLUTION_SPEC_RUN_AT_DEFAULT = None

# D3：旧键弃用告警 / D5：absolute_max 兜底 ERROR 的生命周期去重标记，
# 避免 30 分钟扫描热更新时反复刷屏。
_DEPRECATED_STUCK_WARNED = False
_SUPERVISION_BOUNDS_WARNED = False
# 运行期下限兜底 ERROR 的独立去重标记（code-review item bbfc01b9388a）：
# 与 _SUPERVISION_BOUNDS_WARNED（_check_supervision_consistency 的对齐诊断）
# 分开——共用一个标记会让先触发者压制另一条诊断整个进程生命周期。
_SUPERVISION_RUNTIME_FLOOR_WARNED = False
# supervision-timeout-config-consistency：最近一次「自动对齐」抬升到的配置层
# 下限（进程级记录，供 daemon 在 resolve_config 后经既有写路径持久化）。
# _validate 对齐时写入、daemon 消费即复位（take_supervision_alignment）；
# 未消费的残留记录会被下一次 _validate 覆盖，恒反映最新校验的配置。
_SUPERVISION_LAST_ALIGNED = None

# supervision 两处非布尔回退 WARNING 的进程级一次性去重（code-review item
# c3d0b4da4ddc，同 _VALIDATE_SOFT_WARNED 范式）：_supervision_settings 对
# enabled 非 bool、_check_supervision_consistency 对 auto_align 非 bool 的
# WARNING 均处在 30s 热更新（_validate → _check_supervision_consistency →
# supervision_config_floor → _supervision_settings）与 supervision_floor 运行期
# 高频路径，脏值在场时逐周期重复打印同一告警。键取 (键名, 脏值类型)，脏值
# 类型变化仍会重新告警一次；去重只作用于告警分支，归一与回退行为不变。
_SUPERVISION_NON_BOOL_WARNED = set()

# run 超时回退 WARNING 的进程级一次性去重标记：agents.run_timeout_seconds 缺失/
# ≤0/非有限时 effective_run_timeout_seconds 按 RUN_TIMEOUT_FALLBACK_SECONDS 回退，
# 派发路径高频读取，仿 _DEPRECATED_STUCK_WARNED「首次告警、后续静默」（原为
# stuck 阈值回退所设、与后者共用；code-review item c623952c5cef 仿
# bbfc01b9388a 拆分范式改为本读取器专属）。
_RUN_TIMEOUT_FALLBACK_WARNED = False

# stuck 阈值回退 WARNING 的独立去重标记（code-review item c623952c5cef，仿
# bbfc01b9388a 拆分范式）：effective_stuck_threshold_seconds 与
# effective_run_timeout_seconds 对同一坏键各打不同文案、不同回退值（9600s 派生
# vs 9000s）的 WARNING，共用一个标记会让先触发者压制另一条诊断整个进程生命周期。
_STUCK_FALLBACK_WARNED = False

# night_quiet_window 非法值载入期 lint 的一次性去重标记
# （evo-add-night-window-bool-normalization 1.2，仿 _DEPRECATED_STUCK_WARNED
# 「首次告警、后续静默」范式）：进程生命周期内只打一次——30s 热更新逐次重载
# 同一坏值不刷屏；消费期各消费点另有按值去重的 WARNING 接棒（值变更后重新
# 告警由消费点负责，载入期 lint 不追值）。
_NIGHT_QUIET_WINDOW_LINT_WARNED = False

# ── improve-hot-reload-robustness D3：未知 agent 类型键降级告警去重 ──
# 同一未知键每进程生命周期只报一次（30s 热重载重试风暴下，不去重则告警与
# ERROR 同步刷屏）。keys 以键名字符串为准，不随进程内白名单变化失效。
_UNKNOWN_AGENT_MODEL_KEYS_WARNED = set()

# 整段非 dict 降级 ERROR 的进程级一次性去重（code-review item bb5366851f4a，
# 同 _UNKNOWN_AGENT_MODEL_KEYS_WARNED 范式）：同一 (段键, 脏值类型) 只在首次
# 告警。一条读取链会反复取同一脏段（get_admin_config → get_self_review_config
# / get_run_infra_breaker_config；agents 脏段经 _validate →
# _check_supervision_consistency → normalize_timeout_overrides /
# effective_run_timeout_seconds 按 agent 类型循环取段），30s 热更新下单轮可
# 产生十余条逐字相同的 ERROR。去重只作用于告警分支，归一返回值（空段降级）
# 行为不变。
_SEGMENT_DIRTY_WARNED = set()

# 校验期 ERROR 的进程级一次性去重（code-review item eec7502eb329，同
# _SEGMENT_DIRTY_WARNED 范式）：resolve_config 每 30s 热更新全量重跑
# _validate → _validate_agent_models，「provider 引用不存在的名字」与「链元素
# 无法解析出模型名」两处 ERROR 在坏配置在场时逐周期重复打印。键取
# (agent_type, provider 名) / (agent_type, provider 名, 链元素下标)，同一坏点
# 只在首次告警；去重只作用于告警分支，校验/跳过行为不变。
_UNKNOWN_PROVIDER_REF_WARNED = set()
_UNRESOLVED_CHAIN_MODEL_WARNED = set()

# 加载路径 provider 引用校验告警的信号类型（add-provider-validation-alert-
# governance task 1.2）：daemon 加载/热加载对未注册 provider 引用不再静默跳过，
# 改按「角色+坏名集合」指纹发单条 major 配置告警（kind=signal、spec=None 的
# daemon 级信号，产生方标注 cause=model-chain）。常量单源：AdminStore 指纹
# 去重/复位与消费方（测试）共用，禁止字面量散布。
PROVIDER_REF_INVALID_SIGNAL_TYPE = "provider_ref_invalid"

# _validate 软校验 ERROR 的进程级一次性去重（code-review item a84b10635fb2，
# 同 _SEGMENT_DIRTY_WARNED / _UNKNOWN_PROVIDER_REF_WARNED 范式）：resolve_config
# 每 30s 热更新全量重跑 _validate，四处软校验（admin.self_review 整段非 dict、
# archive.auto_threshold 非法、knowledge.enabled 非法、self_evolution 段及其
# 子键 auto_accept / max_items_per_run / spec_run_at 非法）只记 ERROR 不抛错，
# 坏配置在场时逐周期重复打印同一告警。键取 (段键/键路径, 脏值类型)，同一坏点
# 只在首次告警；去重只作用于告警分支，校验/降级行为不变。
_VALIDATE_SOFT_WARNED = set()

# agents.transient_backoff_schedule 回退 WARNING 的进程级一次性去重（code-review
# item 0bae22a66073，同 _SEGMENT_DIRTY_WARNED / _RUN_TIMEOUT_FALLBACK_WARNED 范式）：
# normalize_transient_backoff_schedule 经 get_transient_config 被消费方与 30s 热更新
# 反复调用，同一坏值只在首次告警；键取 repr(raw)，去重只作用于日志、回退行为不变。
_TRANSIENT_BACKOFF_FALLBACK_WARNED = set()

# agents.timeout_overrides 非法键值 ERROR 的进程级一次性去重（code-review item
# 343d2ec54938，同 _SEGMENT_DIRTY_WARNED / _VALIDATE_SOFT_WARNED 范式）：
# normalize_timeout_overrides 经 supervision_config_floor（resolve_config 每 30s
# 热更新全量重跑）与 effective_run_timeout_seconds / judge_timeout_seconds（每 run
# 派发读取）被反复调用，agents.timeout_overrides 含坏键时同一 ERROR 逐周期、逐 run
# 重复打印。键取 (键名, repr(值))（未知键分支值记 None），同一坏键重复出现被去重、
# 不同坏键互不压制；去重只作用于日志、忽略/回退行为不变。
_TIMEOUT_OVERRIDE_INVALID_WARNED = set()

# verify 段正整数键非法值 WARNING 的进程级一次性去重（code-review item
# 4a67fbffa917，同 _SEGMENT_DIRTY_WARNED / _TRANSIENT_BACKOFF_FALLBACK_WARNED
# 范式）：_positive_int_reader 经 get_impl_code_review_* 被派发链与 30s 热更新
# 反复调用，键取 (键名, repr(值))，同一坏值只在首次告警；去重只作用于日志、
# 回退缺省行为不变。
_VERIFY_POSITIVE_INT_WARNED = set()

# 配置读取器非法值告警的进程级一次性去重（code-review item 50dac34fe569，同
# _SEGMENT_DIRTY_WARNED / _VERIFY_POSITIVE_INT_WARNED 范式）：同族读取器
# （effective_auto_archive_threshold / get_knowledge_config /
# get_knowledge_lane_config / get_code_review_fix_config）被 30s 热更新与周期
# 消费路径（spec_archive 定时扫描、knowledge_audit 维护车道、Dashboard 设置页
# 回显）反复调用，坏值未修复期间同一告警逐次重复打印。键取 (键路径, repr(值))，
# 同一坏点只在首次告警；去重只作用于日志、回退缺省行为不变。
_CONFIG_READER_WARNED = set()

# 上述模块级去重集合的统一容量兜底（code-review item 1e762123c512，收敛
# code_review.py _WARN_ONCE_KEYS / _WARN_ONCE_KEYS_MAX 同款装置）：集合键含
# repr(脏值)，持续写入不同脏值可无界增长——长驻 daemon 30s 热更新下集合
# 只增不清（reset_stuck_threshold_state 仅测试/重启隔离时清理）。键空间
# 正常有限（键路径 × 脏值形态），仍设上限整体清空兜底，防异常输入把集合
# 撑爆；清空后至多重放一轮告警，可接受。
_WARN_ONCE_KEYS_MAX = 512


def _dedup_warn_add(store: set, key) -> None:
    """去重集合登记单源：达容量上限整体清空兜底（至多重放一轮告警）。"""
    if len(store) >= _WARN_ONCE_KEYS_MAX:
        store.clear()
    store.add(key)


def strict_bool(value, default: bool) -> bool:
    """配置开关的严格布尔归一（code-review item 042dca2bc78d）。

    bool 原样返回；字符串仅接受 ``true``/``false``（大小写与首尾空白不敏感）
    ——YAML 引号串 ``"false"`` 经 ``bool()`` 直转会被当成真值，显式关闭的
    开关静默保持开启；其余形态（数字、列表、None 等）回退文档缺省，不猜测
    意图。与 fenixd._strict_bool 的「非 bool 回退缺省」口径对齐，另补字符串
    白名单以满足引号串显式关断的配置习惯。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    return default


def normalize_lane_stall_warn_minutes(value, default: int = 30) -> int:
    """车道停滞日累计告警阈值（分钟）归一（code-review item 6ee505211050）。

    ``admin.lane_stall_warn_minutes`` 的**单一解析实现**：admin_monitor
    告警面与 self_review 车道日汇总面共同委托本函数，键语义演进只改此处，
    两面对同一配置判定必然一致。

    容错口径为 int() 强转：bool 拦截（回退缺省）；字符串数字 / 小数经
    int() 收纳（``"45"``→45、``30.5``→30）；非法（None / 非数字串）与负值
    回退缺省 30；**0 是合法值 = 关闭**（不评估不发信号）。巡检 / 渲染路径
    MUST NOT 因配置脏值中断。
    """
    if isinstance(value, bool):
        return default
    try:
        val = int(value)
    # YAML .inf/.-inf 经 int() 抛 OverflowError（.nan 走 ValueError），同回退缺省
    except (TypeError, ValueError, OverflowError):
        return default
    return val if val >= 0 else default


# 深合并递归深度防线（code-review item c20baaa9db44）：用户级与项目级配置在
# 同一键路径同时含 YAML 锚点自引用 dict（如 ``a: &x {k: *x}``）时，递归分支
# 互相咬合无限展开——单侧循环可被 deepcopy memo 兜住终止，双侧同路径循环才会
# 触发。正常配置嵌套远达不到该深度；超限抛 ValueError，由 resolve_config 按
# _load_optional_yaml 同款降级兜底，不击穿「解析失败不中断加载/热更新」契约。
_DEEP_MERGE_MAX_DEPTH = 100


def deep_merge(base: dict, override: dict, _depth: int = 0) -> dict:
    """深度合并两个配置 dict，返回新 dict（不修改入参）。

    规则：两值均为 dict → 递归合并（override 优先）；否则（标量 / list / None）
    → override 整体替换 base。用户级配置为基础、项目级配置为覆盖。
    """
    if _depth > _DEEP_MERGE_MAX_DEPTH:
        raise ValueError(
            "deep_merge 嵌套超过 %d 层（疑似配置循环引用）" % _DEEP_MERGE_MAX_DEPTH
        )
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value, _depth + 1)
        else:
            result[key] = copy.deepcopy(value)
    return result


class ConfigLoader:
    """Load and validate Fenix Harness configuration from YAML."""

    # Required top-level keys
    REQUIRED_KEYS = ["project", "schedule", "agents", "worktree", "gates", "commands", "logging"]

    # Valid project types
    VALID_PROJECT_TYPES = ["web", "cli", "library", "api"]

    # Known agent types for model assignment（fast-track 与 implementer 同为派发角色，
    # 未纳入时 agents.models 配置它会被 _validate_agent_models 拒绝，fast-track 派发
    # 恒走默认网关——任务进度契约在其会话中成为死信的根因之一。dispute-judge 同样：
    # 未纳入时无法分配专属模型，只能随网关当前 provider 漂移，且网关欠费时秒挂。
    # 注意：向本列表新增角色会同步放开 agents.timeout_overrides 同名键
    # （TIMEOUT_OVERRIDE_AGENT_TYPES 由本列表派生，见下方白名单注释）
    KNOWN_AGENT_TYPES = [
        "implementer",
        "fast-track",
        "planner-plan",
        "planner-judge",
        "verifier",
        "administrator",
        "self-review",
        "spec-review",
        "dispute-judge",
        # add-code-review-agent-and-quality-tab: code-review（周期性仓库级
        # 代码审查）。不登记会被 _hash_gate 静默跳过 agents.models.code-review
        # 并回退默认网关（dispute-judge 前科）。
        "code-review",
        # add-code-review-auto-fix: code-fix（自动修复车道 agent）。不登记会被
        # _hash_gate 静默跳过 agents.models.code-fix 并回退默认网关——模型链
        # （code-fix → code-review → self-review → administrator → 默认网关）中
        # code-review 级回退将失效，恒走默认网关。
        "code-fix",
        # add-knowledge-atlas（design Open Question 立项裁定）：knowledge-distiller
        # （归档蒸馏车道 agent，commit_archive_move 单点派发）。不登记会被
        # _hash_gate 静默跳过 agents.models.knowledge-distiller 并回退默认网关
        # ——复用「未登记 agent 无回退链」的教训，立项即登记（零成本）。
        "knowledge-distiller",
        # add-arbiter-lane：arbiter（全局决策者车道）。不登记会被 _hash_gate
        # 静默跳过 agents.models.arbiter 并回退钉死模型——分配面板角色集
        # （前端 AGENT_ROLES）与模型白名单必须同步登记（dispute-judge 前科）。
        "arbiter",
    ]

    # ── run_timeout 按 agent_type 覆盖（per-agent-timeout-override）──────
    # agents.timeout_overrides.<agent_type> 覆盖全局 run_timeout_seconds。
    # 白名单键 = KNOWN_AGENT_TYPES 全集 + repair + supervision-judge，随
    # agents.models 角色集动态扩大（向 KNOWN_AGENT_TYPES 新增角色即同步放开
    # 同名 timeout_overrides 键）；design D3 初版的「七类」表述已过时。
    TIMEOUT_OVERRIDE_AGENT_TYPES = frozenset(KNOWN_AGENT_TYPES) | {"repair"}
    # supervision-judge 是内部轻量判定子进程（非长 run），不参与 absolute_max 派生，
    # 允许低于 agent run 的 300s 下限（spec per-agent-timeout-override 3.3 场景 240s 生效）。
    TIMEOUT_OVERRIDE_KEYS = TIMEOUT_OVERRIDE_AGENT_TYPES | {"supervision-judge"}
    # agent run 覆盖值下限（秒）：低于此值会截断正常长 run，整条忽略 + ERROR。
    TIMEOUT_OVERRIDE_MIN_SECONDS = 300

    # Valid approve modes
    VALID_APPROVE_MODES = ["manual", "auto"]

    # Valid draft promote modes（add-draft-promotion-gate：值语义与 approve_mode 对齐）
    VALID_PROMOTE_MODES = ["auto", "manual"]

    # Valid spec review modes（add-spec-review-gate：auto=默认全量评审，never=完全关闭）
    VALID_SPEC_REVIEW_MODES = ["auto", "never"]

    # Valid UI locales（add-framework-i18n-zh-en 4.2：general.locale 缺省 zh；
    # CLI 人读输出与后端展示消息的消费语言。白名单外值加载期报错，消费端
    # （core/i18n.resolve_locale / CLI 解析链）对脏值另行兜底回退 zh）
    VALID_LOCALES = ["zh", "en"]

    # Valid start_after scopes（add-start-after-scope-config：两档覆盖范围）
    # dispatch（缺省）= start_after 只约束实现派发链（定时/待激活 SPEC 立即晋升并跑
    # 方案评审，实现等到点）即 fix-start-after-premature-pickup 之前的旧行为；
    # full = 同时约束晋升/评审入口（SPEC 停在 drafted，到期/激活才晋升并评审）。
    VALID_START_AFTER_SCOPES = ["full", "dispatch"]

    # Valid verify static scopes（verify.static_scope：worktree 服务范围档；
    # code-review item d8305136d3f6：与 verify.deps_mode 词表一同单源化——
    # dashboard 回显/来源标注/合并/校验各处改引本常量，对齐上方 gates 四键
    # 既有写法，杜绝枚举扩充时硬编码处先漂移）
    VALID_STATIC_SCOPES = ["main", "worktree"]

    # Valid verify deps modes（verify.deps_mode：worktree node_modules 供给
    # 模式，词表与 core.verify_contract.DEPS_MODES 保持一致）
    VALID_DEPS_MODES = ["prefer-offline", "hardlink"]

    # ── 瞬断治理配置（fix-provider-transient-backoff D6 / transient-controls-ui）──
    # 五键缺省值（design D6 表）。消费方（runner/provider_circuit/dispatch）经
    # _get_config 读取，非法值由本类防御式规范化回退缺省。
    TRANSIENT_BACKOFF_SCHEDULE_DEFAULT = "30,60,120"  # 原地退避秒序列（长度=原地重试上限）
    # 取值上界（code-review item 7a16f93c5f08）：消费侧 time.sleep(backoff)
    # （core/agent_runner/runner.py 原地退避与 worktree 锁退避两处）可行域由
    # CPython _PyTime_t 的 int64 纳秒表示决定——本机（Python 3.10.12）实测
    # time.sleep 超过约 9.223e9 秒即抛 OverflowError（timestamp too large to
    # convert to C _PyTime_t），远紧于 _int_exceeds_float_range 的 float 上界
    # （约 1.8e308），14 位数字串（如 "10000000000000"）在 float 范围内合法
    # 通过加载与归一后仍可在消费侧复现同一 OverflowError。上界取保守的
    # 9e9 秒（约 285 年，远超任何合理退避），_validate 各元素分支与
    # normalize_transient_backoff_schedule 两处同口径预检。
    TRANSIENT_BACKOFF_SECONDS_MAX = 9_000_000_000
    TRANSIENT_REDISPATCH_DELAY_DEFAULT = 600  # dispatch 排程等待秒
    TRANSIENT_BREAK_THRESHOLD_DEFAULT = 3  # 熔断窗口内同指纹次数
    TRANSIENT_BREAK_WINDOW_DEFAULT = 600  # 熔断窗口秒
    TRANSIENT_BREAK_COOLDOWN_DEFAULT = 600  # 熔断冷却秒

    # ── 解封渐进恢复（evo-fix-transient-break-unseal-backoff 1.4 / design D5）──
    # agents.transient_unseal_* 五键缺省值：缺省启用、数值保守（design D5）。
    # backoff_base=0 语义为「解封节奏禁用」（回到既有到期即全量放行行为），
    # 规范化显式保留 0（_normalize_transient_seconds 接受整值 0）。
    TRANSIENT_UNSEAL_BACKOFF_BASE_DEFAULT = 60  # post-unseal hold 基数秒
    TRANSIENT_UNSEAL_BACKOFF_MAX_DEFAULT = 600  # hold 封顶秒
    TRANSIENT_UNSEAL_PROBE_WINDOW_DEFAULT = 120  # 探针观察窗秒
    TRANSIENT_UNSEAL_STABLE_WINDOW_DEFAULT = 1800  # 解封次数稳定衰减窗秒（30 分钟）
    TRANSIENT_UNSEAL_RELEASE_STAGGER_DEFAULT = 30  # 错峰放行节拍秒

    # ── 同因重派熔断（fix-redispatch-loop-governance D3/D5）──
    # agents.max_same_cause_redispatches：同一 spec 连续同因重派计数阈值，
    # 达阈值冻结转人工（替代既有「清零 _retry_count 后照样重派」的空转）。
    # 正整数，合法范围 1–100；非法/缺失回退缺省 3。
    MAX_SAME_CAUSE_REDISPATCHES_DEFAULT = 3
    MAX_SAME_CAUSE_REDISPATCHES_MIN = 1
    MAX_SAME_CAUSE_REDISPATCHES_MAX = 100

    @classmethod
    def get_max_same_cause_redispatches(cls, config: Dict[str, Any]) -> int:
        """读取并规范化 ``agents.max_same_cause_redispatches``（正整数 1–100）。

        非法（缺失 / 非整数 / 布尔 / 越界 1–100）回退缺省 3——单点归一化，
        设置界面回显与 dispatch 熔断消费同一函数，展示与生效值不脱节
        （与 get_transient_config 同模式）。非法回退自 code-review item
        19f16cb6ea35 起经 _warn_reader_once 留痕一次（键缺失/显式 null 除外，
        属缺省语义；进程级去重只作用于日志、回退缺省行为不变）。

        口径注记：本键既有接受集是严格 int（整值浮点 3.0 亦回缺省），与
        _normalized_int_reader 的「整值浮点按整数接受」口径不同，不迁移
        （接受集变更单列评审），仅补非法回退留痕。
        """
        try:
            val = cls.get(config, "agents.max_same_cause_redispatches", None)
        except Exception:
            return cls.MAX_SAME_CAUSE_REDISPATCHES_DEFAULT
        if val is None or isinstance(val, bool) or not isinstance(val, int):
            # 非法回退留痕（code-review item 19f16cb6ea35，同 admin.enabled
            # item 455dfbfdb29e「回退必告警」范式）：同因重派熔断阈值被引号串
            # /布尔脏值静默顶回缺省，派发熔断节律漂移且零排查线索。None 属
            # 缺省语义不告警；进程级去重只作用于日志、回退缺省行为不变。
            if val is not None:
                cls._warn_reader_once(
                    "agents.max_same_cause_redispatches",
                    val,
                    _logger.warning,
                    "agents.max_same_cause_redispatches 非法值 %r（非整数），"
                    f"回退缺省 {cls.MAX_SAME_CAUSE_REDISPATCHES_DEFAULT}",
                    val,
                )
            return cls.MAX_SAME_CAUSE_REDISPATCHES_DEFAULT
        if val < cls.MAX_SAME_CAUSE_REDISPATCHES_MIN or val > cls.MAX_SAME_CAUSE_REDISPATCHES_MAX:
            # 越界同口径留痕（同上 item 19f16cb6ea35）：文案标明合法区间。
            cls._warn_reader_once(
                "agents.max_same_cause_redispatches",
                val,
                _logger.warning,
                "agents.max_same_cause_redispatches 非法值 %r（越界合法区间 "
                f"{cls.MAX_SAME_CAUSE_REDISPATCHES_MIN}-"
                f"{cls.MAX_SAME_CAUSE_REDISPATCHES_MAX}），"
                f"回退缺省 {cls.MAX_SAME_CAUSE_REDISPATCHES_DEFAULT}",
                val,
            )
            return cls.MAX_SAME_CAUSE_REDISPATCHES_DEFAULT
        return val

    # ── harness 进程边界选择（add-harness-adapter-layer 6.1）──────────
    # 新顶层段 agent（单数，区别于既有 agents 段——见 config.template.yaml
    # 两段注释）：agent.harness 选 spawn 的 agent 进程边界实现。
    HARNESS_DEFAULT = "claude"

    @classmethod
    def get_harness(cls, config: Dict[str, Any]) -> str:
        """读取并规范化 ``agent.harness``（合法值 claude|dsh，缺省 claude）。

        非法值（含非字符串/空白）回退缺省并 WARNING 告警（文案含「不支持」
        与合法值词表）。单点归一化：dispatch 前置健康检查、设置页回显与
        one_shot/叙事 spawn 的 adapter 解析消费同一函数，展示与生效值不脱节
        （与 get_max_same_cause_redispatches 同模式）。

        词表经 harness 包单源（VALID_HARNESS_VALUES）；函数内延迟解析——
        core.agent_runner 包初始化即拉入 runner 重链，而 runner 反向依赖本
        模块（SUPERVISION_DEFAULTS 等），模块级 import 会成环。
        """
        raw = cls.get(config, "agent.harness", None)
        if raw is None:
            return cls.HARNESS_DEFAULT
        from core.agent_runner.harness import VALID_HARNESS_VALUES

        # 空白串留痕后回退（code-review item 86a8516a8eb0）：docstring 承诺
        # 「非法值（含空白）回退缺省并 WARNING」，旧实现此处提前 return 静默
        # 放行、与同函数其他非法值的「回退必告警」口径分叉。按 _warn_reader_once
        # 同款留痕（进程级去重只作用于日志，回退行为不变）；None（键缺失/显式
        # null）仍按未配置静默。
        if isinstance(raw, str) and not raw.strip():
            cls._warn_reader_once(
                "agent.harness",
                raw,
                _logger.warning,
                "agent.harness 配置值不支持：%r（合法值：%s）；回退缺省 %s",
                raw,
                "/".join(VALID_HARNESS_VALUES),
                cls.HARNESS_DEFAULT,
            )
            return cls.HARNESS_DEFAULT
        value = str(raw).strip().lower()

        if value in VALID_HARNESS_VALUES:
            if value == "dsh":
                cls._warn_dsh_protocol_mismatch(config)
            return value
        # 进程级一次性去重（code-review item 5298b3ca315e，同 _warn_reader_once
        # 范式）：本函数经 resolve_adapter 在每次 agent spawn 与 Dashboard 设置页
        # 回显被反复调用，坏值未修复期间同一告警逐次重复刷屏；键取
        # (键路径, repr(值))，同一坏值只在首次告警；去重只作用于日志、回退缺省
        # 行为不变。
        cls._warn_reader_once(
            "agent.harness",
            raw,
            _logger.warning,
            "agent.harness 配置值不支持：%r（合法值：%s）；回退缺省 %s",
            raw,
            "/".join(VALID_HARNESS_VALUES),
            cls.HARNESS_DEFAULT,
        )
        return cls.HARNESS_DEFAULT

    #: dsh 协议守卫告警的进程级去重（热重载每 30s 重解析，不重复刷屏）。
    _DSH_PROTOCOL_WARNED = False

    @classmethod
    def _warn_dsh_protocol_mismatch(cls, config: Dict[str, Any]) -> None:
        """dsh 通道线协议守卫：agent.harness=dsh 且 provider baseurl 为
        Anthropic 兼容形态（路径含 /anthropic）而 agent.dsh_api 未配置时
        WARNING 一次——该组合会以 OpenAI 形状请求打 Anthropic 端点，dsh
        侧 TRANSPORT 断流 0 轮（2026-10-14 真实验收 run2 实证）。告警不
        阻断：OpenAI 形态端点不受影响，agent.dsh_api 可后配热生效。"""
        if cls._DSH_PROTOCOL_WARNED:
            return
        dsh_api = str(cls.get(config, "agent.dsh_api", "") or "").strip()
        if dsh_api:
            return
        # 段入口经 _segment_or_empty 归一（code-review item 7be994ab259e）：
        # `or {}` 对真值非 dict（如 llm: [1]）不回落，紧随的 .get("providers")
        # 抛 AttributeError 击穿 get_harness「非法值回退缺省并 WARNING」的
        # fail-open 契约，与本文件段读取纪律（_segment_or_empty）对齐。
        providers = cls._segment_or_empty(config, "llm").get("providers") or []
        if any(isinstance(p, dict) and "/anthropic" in str(p.get("baseurl", ""))
               for p in providers):
            cls._DSH_PROTOCOL_WARNED = True
            _logger.warning(
                "agent.harness=dsh 但未配置 agent.dsh_api，而 provider 链含 "
                "Anthropic 兼容形态 baseurl（*/anthropic）——dsh 将以 OpenAI "
                "形状请求打 Anthropic 端点，表现为 TRANSPORT 断流（0 轮即死）。"
                "修复：config 增配 agent.dsh_api: anthropic-messages"
            )

    # ── dsh web 归档投递配置面（add-dsh-session-title-archive 3.2）──────
    # agent.dsh_web_url：dsh web 基址（session-tidy 归档投递的 helper
    # --url 实参）；agent.dsh_session_tidy：归档投递总开关（缺省 true，
    # false 时 daemon 侧投递暂停、重试队列不清空；bundle 侧标题装配不受
    # 影响）。分层覆盖与热重载语义与 get_harness 同面：每次调用现读现
    # 校验，30s 热更新重载即生效；设置页回显与投递消费同函数不脱节。
    DSH_WEB_URL_DEFAULT = "http://127.0.0.1:3080"

    @classmethod
    def get_dsh_web_url(cls, config: Dict[str, Any]) -> str:
        """读取并校验 ``agent.dsh_web_url``（dsh web 基址）。

        缺省 ``http://127.0.0.1:3080``；显式 null 与 get_harness 的 None 短路
        不同——按本文件「显式 null=写法问题」纪律（23468c4eba86 先例）硬
        报错，避免静默回退把归档投递打到错误端点。非法值（无法解析/非
        http(s)/缺 host/带路径或 query/fragment）**启动校验报错**（ValueError
        加载期即暴露）：该键错误属部署错误而非可回退缺省的展示键，fail-fast
        优于静默打错端点。合法值尾斜杠归一（helper 侧拼接 ``/api/<method>``
        不受尾斜杠影响，归一保证设置页回显与实参一致）。
        """
        raw = cls.get(config, "agent.dsh_web_url", None)
        if raw is None:
            # 区分「键缺失」（回退缺省）与「键存在但值为 null」（显式 null
            # 写法问题，硬报错——23468c4eba86 纪律）。
            agent_segment = cls._segment_or_empty(config, "agent")
            if "dsh_web_url" in agent_segment:
                raise ValueError(
                    "agent.dsh_web_url is explicitly null (key present with "
                    "empty value): remove the line to use the default "
                    f"{cls.DSH_WEB_URL_DEFAULT}, or set an http(s) base url"
                )
            return cls.DSH_WEB_URL_DEFAULT
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(
                f"agent.dsh_web_url 配置值不支持：{raw!r}"
                f"（须为 http(s)://host:port 形态基址，缺省 {cls.DSH_WEB_URL_DEFAULT}）"
            )
        text = raw.strip()
        from urllib.parse import urlparse

        parsed = urlparse(text)
        # 端口合法性（code-review item d34044f414ec）：urllib 对
        # http://host:abc / http://host:99999 的 hostname/path 解析均成功、
        # 仅访问 parsed.port 才抛 ValueError——不显式访问会把非法端口静默
        # 放行给 session-tidy 归档投递；本键属部署错误，fail-fast 优于静默
        # 打错端点（docstring 同口径）。
        try:
            parsed.port  # 访问属性即触发端口解析（非整数/越出 0-65535 抛 ValueError）
        except ValueError:
            raise ValueError(
                f"agent.dsh_web_url 配置值不支持：{raw!r}"
                f"（须为 http(s)://host:port 形态基址，端口为 0-65535 整数）"
            ) from None
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                f"agent.dsh_web_url 配置值不支持：{raw!r}"
                f"（须为 http(s)://host:port 形态基址，不带路径/参数）"
            )
        return text.rstrip("/")

    @classmethod
    def get_dsh_session_tidy_enabled(cls, config: Dict[str, Any]) -> bool:
        """读取并归一 tidy 总开关 ``agent.dsh_session_tidy``（缺省 true）。

        仅接受布尔；非布尔（含显式 null/字符串）按缺省 true 放行并 WARNING
        一次（fail-open：开关误配只影响归档卫生不影响主链路，与 get_harness
        非法值回退同模式）。false 语义 = 投递暂停、重试队列不清空（spec：
        恢复开关后继续消费）；bundle 侧标题装配不受本开关影响。
        """
        raw = cls.get(config, "agent.dsh_session_tidy", None)
        if raw is None:
            # 键存在性区分（code-review item c288e385b5ef，仿 get_dsh_web_url
            # 先例）：键缺失 = 未配置，静默按缺省 true 放行；显式 null（如
            # 「tidy: 」）是写法问题，按 docstring「含显式 null」承诺走
            # _warn_reader_once 留痕（进程级去重只作用于日志）后同样按缺省
            # true 放行——不再静默穿过 isinstance 判定。
            if "dsh_session_tidy" in cls._segment_or_empty(config, "agent"):
                cls._warn_reader_once(
                    "agent.dsh_session_tidy",
                    None,
                    _logger.warning,
                    "agent.dsh_session_tidy 显式 null（应为 true/false），"
                    "按缺省 true 投递",
                )
            return True
        if isinstance(raw, bool):
            return raw
        cls._warn_reader_once(
            "agent.dsh_session_tidy",
            raw,
            _logger.warning,
            "agent.dsh_session_tidy 配置值不支持：%r（合法值：true/false）；"
            "按缺省 true 投递",
            raw,
        )
        return True

    # ── run 停滞预算（evo-add-run-stop-loss 2.2，缺省关闭）────────────
    # agents.run_stall_budget_* 三键：复合判停（连续 N 次达到 120s 的往返，
    # 或 stall 占比达到一半且超过 M 分钟无产物 mtime 进展）的开关与阈值。
    # 整个预算缺省关闭（design D3：绝对次数单一阈值会把慢 provider 下正常
    # run 杀掉重跑，必须复合判据 + 灰度开启）；非法值回退缺省。
    RUN_STALL_BUDGET_ENABLED_DEFAULT = False
    RUN_STALL_BUDGET_STALLS_DEFAULT = 5        # 连续慢往返次数门槛 N（≥1）
    RUN_STALL_BUDGET_WINDOW_MINUTES_DEFAULT = 10.0  # 无产物进展窗 M（分钟，>0）

    @classmethod
    def get_run_stall_budget_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """读取并规范化 run 停滞预算三键（缺省关闭，非法值回退缺省）。

        返回 ``{"enabled": bool, "stalls": int, "window_seconds": float}``：
        - enabled：仅接受布尔；缺失/None/非法一律 False（缺省关闭）；
        - stalls：正整数（bool 排除、整值浮点接受），非法回退缺省 N=5；
        - window_minutes：正数（bool 排除），换算为 window_seconds 返回，
          非法回退缺省 M=10 分钟。

        单点归一化：runner 判停消费与设置展示同一函数，展示与生效不脱节
        （与 get_max_same_cause_redispatches 同模式）。
        """
        try:
            raw_enabled = cls.get(config, "agents.run_stall_budget_enabled", None)
        except Exception:
            raw_enabled = None
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        else:
            # 非 bool 回退必告警（code-review item 0396c6725b6a，同 admin.enabled
            # item 455dfbfdb29e / timeout_supervision.enabled item 6b032f4596e5
            # 既有「回退必告警」范式）：引号串 "true"/数字等静默回退缺省会让
            # 用户「开启停滞止损」的意图无声失效且无排查线索，属事故形态。
            # 键缺失（None）属缺省语义不告警（对齐 knowledge.enabled 判法）；
            # 进程级去重只作用于日志、回退行为不变。
            if raw_enabled is not None:
                cls._warn_reader_once(
                    "agents.run_stall_budget_enabled",
                    raw_enabled,
                    _logger.warning,
                    "agents.run_stall_budget_enabled 非法值 %r（非 bool），"
                    "回退缺省 False（缺省关闭）",
                    raw_enabled,
                )
            enabled = cls.RUN_STALL_BUDGET_ENABLED_DEFAULT
        # 开关两态行为一致：关闭态同样返回归一化阈值（读侧可展示生效形态；
        # 判停消费方以 enabled=False 短路，不进判停），故归一化只写一遍。
        stalls = cls._normalize_stall_budget_positive(
            config, "agents.run_stall_budget_stalls",
            cls.RUN_STALL_BUDGET_STALLS_DEFAULT, integer=True,
            warn=True)
        window_seconds = cls._normalize_stall_budget_positive(
            config, "agents.run_stall_budget_window_minutes",
            cls.RUN_STALL_BUDGET_WINDOW_MINUTES_DEFAULT, integer=False,
            warn=True) * 60.0
        # 有限大浮点（如 1e308）本身通过归一守卫，但 60.0 倍换算可放大成
        # inf（code-review item 5304622e1350）：非有限窗口流入判停比较后恒
        # False（与 .inf 恒不触发同族缺陷），换算后补一道 isfinite 复检，
        # 非有限值按缺省 10 分钟回退并经 _warn_reader_once 留痕（与
        # normalize_timeout_overrides / effective_run_timeout_seconds 的
        # 非有限回退口径对齐；进程级去重只作用于日志、回退行为不变）。
        if not math.isfinite(window_seconds):
            cls._warn_reader_once(
                "agents.run_stall_budget_window_minutes",
                window_seconds,
                _logger.warning,
                "agents.run_stall_budget_window_minutes 非法值 %r"
                "（换算秒后非有限），回退缺省 10 分钟",
                window_seconds,
            )
            window_seconds = (cls.RUN_STALL_BUDGET_WINDOW_MINUTES_DEFAULT
                              * 60.0)
        return {"enabled": enabled, "stalls": stalls,
                "window_seconds": window_seconds}

    # ── impl 任务进度停滞预警（evo-add-impl-env-blocker-stop-loss 2.2，
    # 缺省开启）────────────────────────────────────────────────────────
    # agents.task_stall_warn_* 两键：impl run「自最近 run 内任务完成起的
    # 轮数」观测面的开关与预警阈值（数据源为 run 流内 TaskUpdate 观测）。
    # 纯观测面（超阈 WARNING + run_metrics 注记），不参与续期/击杀判定；
    # 缺省开启（proposal 实证：600 轮上限击杀前 275 轮零任务完成，观测
    # 预警是唯一在途信号），可显式关闭。键风格沿 run_stall_budget_* 先例
    # 归一化（_normalize_stall_budget_positive 单点）。
    TASK_STALL_WARN_ENABLED_DEFAULT = True
    TASK_STALL_WARN_TURNS_DEFAULT = 200  # 阈值 N 轮（design 标定值，按观测调参）

    @classmethod
    def get_task_stall_warn_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """读取并规范化任务进度停滞预警两键（缺省开启，非法值回退缺省）。

        返回 ``{"enabled": bool, "turns": int}``：
        - enabled：仅接受布尔；缺失/None/非法一律回退缺省 True（与
          run_stall_budget 缺省关闭的灰度语义相反——本键只观测不判定，
          开启无副作用，无需灰度）；
        - turns：正整数（bool 排除、整值浮点接受），非法回退缺省 200
          （design Open Question 标定值，实现后按观测调参）。

        单点归一化：runner 轮询环消费与设置展示同一函数，展示与生效不脱节
        （与 get_run_stall_budget_config 同模式）。
        """
        try:
            raw_enabled = cls.get(config, "agents.task_stall_warn_enabled", None)
        except Exception:
            raw_enabled = None
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        else:
            # 非 bool 回退必告警（code-review item 0396c6725b6a，与上方
            # run_stall_budget_enabled 同批补痕，句式对齐 admin.enabled 同族）：
            # 引号串 "false" 静默回退缺省开启会让用户「关闭观测面」的意图无声
            # 失效且无排查线索。键缺失（None）属缺省语义不告警；进程级去重
            # 只作用于日志、回退行为不变。
            if raw_enabled is not None:
                cls._warn_reader_once(
                    "agents.task_stall_warn_enabled",
                    raw_enabled,
                    _logger.warning,
                    "agents.task_stall_warn_enabled 非法值 %r（非 bool），"
                    "回退缺省 True（缺省开启）",
                    raw_enabled,
                )
            enabled = cls.TASK_STALL_WARN_ENABLED_DEFAULT
        turns = cls._normalize_stall_budget_positive(
            config, "agents.task_stall_warn_turns",
            cls.TASK_STALL_WARN_TURNS_DEFAULT, integer=True, warn=True)
        return {"enabled": enabled, "turns": turns}

    @classmethod
    def _normalize_int_value(cls, value: Any, default: int, *, positive: bool) -> int:
        """参数化整数归一单点（code-review item 05cdb9c48227 守卫收敛）。

        收敛本文件多份形态相近的「读键 → 排 bool → 排超长 int → 排非有限
        浮点 → 整值浮点与否 → 回退缺省」守卫：``value`` 为 int 或整值浮点
        （``300.0`` 按整数接受，与 _normalize_transient_seconds 既有口径一致）
        时返回 ``int(value)``；bool（int 子类显式排除）、非数值（含 None）、
        超长 int（YAML 任意精度整数 ``10**400`` 形态，不做 float() 转换的
        比较型阈值消费点恒 False——code-review item de9460b68f6f，防御先例
        cooldown_minutes a5df574036d2，本条即该「接受集变更单列评审」的
        落地记录）、非有限浮点（YAML ``.nan``/``.inf`` 能穿透比较且 int()
        抛异常）、非整值浮点（``0.5``，旧 ``int()`` 截断族缺陷）一律回退
        ``default``。下界域由
        ``positive`` 参数化：True 时 ``<=0`` 回退缺省（0 不等效关闭的键），
        否则仅 ``<0`` 回退缺省（0 合法，含 0=禁用/关闭语义的键）。

        覆盖范围：仅「整值浮点按整数接受」口径的键。数值字符串转换族（_num）
        与失败路径带告警留痕的读取器接受集/行为不同，MUST NOT 迁移至本助手
        （行为变更单列评审）。原「整值浮点拒绝」的严格 int 键
        knowledge.escalate_after_rounds / escalated_stale_days /
        archive.auto_threshold 已随 code-review item 356f31eb205d /
        c7154d400156 收敛为本口径并迁移至本助手（本条列举的变更即该次
        「单列评审」的落地记录）。
        """
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        # 超长 int 回退缺省（code-review item de9460b68f6f，防御先例
        # 5484fe2ee8e0 / a5df574036d2）：YAML 任意精度整数（``10**400`` 形态）
        # 是 int 实例、非 bool、正数比较正常，穿透全部既有守卫后在比较型
        # 阈值消费点（admin.run_infra_breaker.threshold /
        # verify.context_cost_per_turn_threshold 等不做 float() 转换的整数
        # 比较）恒 False——熔断与经济性告警被静默禁用，与本文件对
        # .inf/.nan「恒不触发」的既有缺陷定性同族，与 cooldown_minutes 的
        # 同款防御同口径回退 default（助手内静默回退，经 _normalized_int_
        # reader 收口的键仍按「归一结果与原值不等」既有路径留痕）。
        if cls._int_exceeds_float_range(value):
            return default
        if isinstance(value, float) and (
            not math.isfinite(value) or not value.is_integer()
        ):
            return default
        if positive:
            if value <= 0:
                return default
        elif value < 0:
            return default
        return int(value)

    @classmethod
    def _normalized_int_reader(cls, section: Dict[str, Any], key: str,
                               default: int, *, positive: bool = True,
                               reason: str = "非正整数",
                               constraint=None) -> int:
        """整值配置读取器收口：取键 → 归一 → 非法回退缺省并留痕一次。

        本文件「_normalize_int_value 归一 → 归一结果与原值不等即
        _warn_reader_once 留痕 → 赋回归一值」的同构守卫样板在 admin.
        code_review.max_files / stall_alert_minutes、admin.code_review_fix.
        batch_size / targeted_retry_max / minor_batch_cadence、knowledge.
        escalate_after_rounds / escalated_stale_days、admin.run_infra_breaker.
        threshold 共 8 处逐字重复，仅键名、缺省与文案不同（code-review item
        0a984bc61f82）——复制式守卫漏改一处即行为分叉（同 get_finite_number
        item 2513848b87c2 收口先例所记 fenixd.py 五轮返工教训），收敛为本
        助手，后续调整归一口径单点改一处。

        语义（与被收口的 8 处守卫逐格等价）：
        - ``section.get(key, default)`` 取原始值；
        - ``_normalize_int_value(raw, default, positive=positive)`` 归一
          （整值浮点按整数接受；bool/非数值/非有限浮点/非整值浮点/越下界
          回缺省）；
        - 归一结果与原值不等即非法回退，经 ``_warn_reader_once`` 以
          ``"<key> 非法值 %r（<reason>），回退缺省 <default>"`` 留痕一次
          （进程级去重只作用于日志、回退行为不变）；整值浮点数值相等
          （``500 == 500.0``）静默接受不告警；bool 脏值（True/False）无条件
          告警回退、不依赖数值相等比较——``1 == True`` 使相等判据在缺省
          0/1 的键上静默漏告警（code-review item cfd8b8754863）；显式 null
          （键存在、YAML 冒号留空）属缺省语义不告警（code-review item
          fc7dbfe1be52，与 _normalize_stall_budget_positive /
          get_max_same_cause_redispatches 同口径）——归一恒回 default、
          生效值不变，仅豁免「非法值 None」的误导性留痕；
        - ``constraint`` 可选回调表达附加约束（如 targeted_retry_max 的
          1-5 越界补偿）：``constraint(normalized)`` 为假时同样告警并回退
          ``default``；None 表示无附加约束，行为与既有无约束守卫一致。
        """
        raw = section.get(key, default)
        normalized = cls._normalize_int_value(raw, default, positive=positive)
        # 显式 null 豁免（code-review item fc7dbfe1be52，同
        # _normalize_stall_budget_positive / get_max_same_cause_redispatches
        # 口径）：键存在但值为 null（YAML 冒号留空）时 raw 为 None、归一恒
        # 回 default，``default != None`` 恒真会把合法的「留空=用缺省」写法
        # 当非法脏值（None）告警。归一已回 default、生效值不变，仅豁免告警；
        # None 非 bool 且非数值，其余脏值判定不受影响。
        if raw is not None and (
            isinstance(raw, bool)
            or normalized != raw
            or (constraint is not None and not constraint(normalized))
        ):
            cls._warn_reader_once(
                key,
                raw,
                _logger.warning,
                f"{key} 非法值 %r（{reason}），回退缺省 {default}",
                raw,
            )
            normalized = default
        return normalized

    @staticmethod
    def _int_exceeds_float_range(value: Any) -> bool:
        """int 值试转 float 是否溢出（YAML 任意精度整数防御，item 5484fe2ee8e0）。

        YAML 合法的任意精度整数（``10**400`` 形态超长数字字面量）是 int 实例、
        非 bool、``<=0`` 比较正常，能穿透 isinstance/bool/非有限浮点/``<=0``
        全部既有守卫，却在消费点 ``float(value)`` 抛未捕获 OverflowError——
        比 .inf 的「恒不超时」更糟，是 run 派发主链路与 stuck 周期检测的直接
        崩溃。bool（int 子类）与非 int 值不参与判定恒 False（其非法语义由
        各自守卫处理）。供 normalize_timeout_overrides /
        effective_run_timeout_seconds / effective_stuck_threshold_seconds 与
        .inf/.nan 同族输入同口径回退并留痕。
        """
        if not isinstance(value, int) or isinstance(value, bool):
            return False
        try:
            float(value)
        except OverflowError:
            return True
        return False

    @classmethod
    def _exceeds_backoff_sleep_bound(cls, value) -> bool:
        """退避秒值是否超出消费侧 time.sleep 可行域（item 7a16f93c5f08）。

        _int_exceeds_float_range 只拦 float 溢出（约 1.8e308），而消费侧
        time.sleep(backoff)（core/agent_runner/runner.py 两处退避等待）在值
        超过 TRANSIENT_BACKOFF_SECONDS_MAX（CPython _PyTime_t int64 纳秒表示
        上限的保守取值，本机实测约 9.223e9 秒见溢出）即抛 OverflowError——
        原危害在 float 范围内的取值（如 14 位数字串）上仍复现。供 _validate
        各元素分支与 normalize_transient_backoff_schedule 同口径预检；float
        溢出必超本上界（约 1.8e308 > 9e9），故对本组判据是严格更强的替换。
        """
        return value > cls.TRANSIENT_BACKOFF_SECONDS_MAX

    @classmethod
    def _normalize_stall_budget_positive(cls, config: Dict[str, Any], key: str,
                                         default, integer: bool,
                                         warn: bool = False):
        """停滞预算数值键归一：正数（integer=True 时须整值），非法回退缺省。

        bool 排除与 _normalize_transient_seconds 同口径（bool 是 int 子类，
        ``true`` 会被 int() 截成 1 静默生效）。非有限浮点（.nan/.inf）同回退
        缺省（code-review item a61ee2b2031e）：nan 使下方 <=0 比较恒 False。
        非整数档另拒 YAML 任意精度整数（code-review item 5304622e1350）：
        ``10**400`` 形态超长 int 落到 ``float(val)`` 抛未捕获 OverflowError，
        击穿本读取器「非法回退缺省」契约。

        ``warn=True``（code-review item 19f16cb6ea35，同 admin.enabled item
        455dfbfdb29e「回退必告警」范式）时非法回退经 _warn_reader_once 留痕
        一次（进程级去重只作用于日志、回缺省行为不变）；整数档与非整数档
        同款留痕（code-review item dc078eed0db4——window_minutes 等非整数档
        消费键回缺省原为静默，违背本文件「回退必告警」纪律）；缺省 False
        保留既有参数语义，现有消费键均已显式传 True。
        """
        try:
            val = cls.get(config, key, None)
        except Exception:
            return default
        if integer:
            # 整数档判定核心单点收敛 _normalize_int_value（code-review item
            # 05cdb9c48227）：接受集与原内联守卫逐值一致（正整数、整值浮点
            # 按整数接受；bool/非数值/非有限浮点/非整值浮点/≤0 回缺省）。
            normalized = cls._normalize_int_value(val, default, positive=True)
            if (warn and val is not None
                    and (isinstance(val, bool) or normalized != val)):
                # 非法回退留痕（仅显式 warn=True 的消费键开启）：整值浮点
                # 数值相等（5 == 5.0）静默接受不告警；键缺失/显式 null（val
                # 为 None）属缺省语义不告警。
                cls._warn_reader_once(
                    key,
                    val,
                    _logger.warning,
                    f"{key} 非法值 %r（非正整数），回退缺省 {default}",
                    val,
                )
                normalized = default
            return normalized
        if (
            val is None
            or isinstance(val, bool)
            or not isinstance(val, (int, float))
            or (isinstance(val, float) and not math.isfinite(val))
            # YAML 任意精度整数同拒（code-review item 5304622e1350，同族
            # 防御 normalize_timeout_overrides / supervision_floor 的
            # _int_exceeds_float_range 先例 5484fe2ee8e0）：超长 int 是 int
            # 实例、非 bool、>0，可穿透上方全部既有守卫，却在 return 处
            # float(val) 抛未捕获 OverflowError——同族同口径回退缺省。
            # bool/非 int 恒 False 不参与判定，既有守卫语义不变。
            or cls._int_exceeds_float_range(val)
            or val <= 0
        ):
            # 非整数档回退留痕（code-review item dc078eed0db4，同整数档
            # warn=True 同款扩展）：run_stall_budget_window_minutes 等消费键
            # 非法回缺省不再静默；键缺失/显式 null（val 为 None）属缺省语义
            # 不告警；进程级去重只作用于日志、回缺省行为不变。
            if warn and val is not None:
                cls._warn_reader_once(
                    key,
                    val,
                    _logger.warning,
                    f"{key} 非法值 %r（非正数），回退缺省 {default}",
                    val,
                )
            return default
        return float(val)

    @classmethod
    def _warn_backoff_schedule_fallback(cls, raw) -> str:
        """schedule 非法回退缺省前留痕（code-review item 0bae22a66073）。

        回退发生时配置已合法通过加载、生效值却被整条替换为缺省，静默无痕违背
        本文件「回退必告警」哲学（对照 _validated_run_at / get_knowledge_config）。
        本助手经 get_transient_config 被消费方与 30s 热更新反复调用，同一坏值
        进程级只告警一次（同 _SEGMENT_DIRTY_WARNED 范式，去重只作用于日志、
        回退行为不变）。
        """
        dedup_key = repr(raw)
        if dedup_key not in _TRANSIENT_BACKOFF_FALLBACK_WARNED:
            _dedup_warn_add(_TRANSIENT_BACKOFF_FALLBACK_WARNED, dedup_key)
            _logger.warning(
                "agents.transient_backoff_schedule 非法（应为逗号分隔正整数"
                "序列字符串或其列表）：%r，回退缺省 %s",
                raw,
                cls.TRANSIENT_BACKOFF_SCHEDULE_DEFAULT,
            )
        return cls.TRANSIENT_BACKOFF_SCHEDULE_DEFAULT

    @classmethod
    def normalize_transient_backoff_schedule(cls, raw) -> str:
        """规范 `agents.transient_backoff_schedule` 为合法逗号秒序列字符串。

        非法（非字符串 / 非逗号分隔正整数序列）回退缺省 ``"30,60,120"``（防御式
        先例同 ``_shutdown_drain_seconds``）并打 WARNING 留痕（code-review item
        0bae22a66073；``raw is None`` 属缺省语义，不算非法、不告警）。空串视为
        关闭原地退避（设计 Migration Plan：`transient_backoff_schedule: ""` 关闭
        原地退避），保持原样返回。
        """
        raw_orig = raw
        if raw is None:
            return cls.TRANSIENT_BACKOFF_SCHEDULE_DEFAULT
        if isinstance(raw, (list, tuple)):
            # 列表形态与 _validate 的接受集对齐（code-review item da6a06e5b48d）：
            # 校验显式接受 list，而旧规范化对非 str 一律回落缺省——合法通过的
            # 列表配置在运行时被静默替换为缺省，校验与消费口径不一致。此处把
            # 列表按逗号序列同口径规范化（元素须为正整数）。整值浮点先按 int
            # 归一（code-review item c50c760f64e3，对应 _validate 护栏的放行集）：
            # str(30.0)="30.0" 无法被下方 int() 解析，会让通过加载校验的列表
            # 整条回退缺省。
            raw = ",".join(
                str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)
                for x in raw
            )
        if not isinstance(raw, str):
            return cls._warn_backoff_schedule_fallback(raw_orig)
        if not raw.strip():
            return ""  # 显式空串 = 关闭原地退避（Migration Plan）
        parts = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                val = int(part)
            except (TypeError, ValueError):
                return cls._warn_backoff_schedule_fallback(raw_orig)
            # 取值预检（code-review item e587b1518432 超长整数 + item
            # 7a16f93c5f08 收紧上界到消费侧可行域）：400 位数字串与 14 位
            # 数字串（如 "10000000000000"）均 int() 解析成功且 >0、原样拼入
            # 生效秒序列，消费侧 time.sleep(backoff) 抛 OverflowError（等效
            # 永久挂起）——float 上界拦不住后者（_PyTime_t int64 纳秒上限
            # 约 9.223e9 秒），预检上界收紧为 TRANSIENT_BACKOFF_SECONDS_MAX，
            # 与 _validate 加载期预检同口径，超界整条回缺省留痕。
            if val <= 0 or cls._exceeds_backoff_sleep_bound(val):
                return cls._warn_backoff_schedule_fallback(raw_orig)
            parts.append(str(val))
        if not parts:
            return cls._warn_backoff_schedule_fallback(raw_orig)
        return ",".join(parts)

    @classmethod
    def _normalize_transient_seconds(cls, config, key: str, default: int,
                                     warn_key: str | None = None) -> int:
        """读取并规范化某瞬断治理秒/次数字段（非负整数，非法回退缺省）。

        非整数拒绝（code-review item 5bfa7e1a80ca）：旧实现放行任意非负数后
        ``int(val)`` 截断——``transient_break_threshold: 0.5`` 截成 0，按文档
        0 = 「熔断器禁用」，分数阈值反而把保护静默关掉（或在计数阈值读法下
        首次失败即触发）。与 admin.run_infra_breaker.threshold 已修复的同类
        缺陷（item 46b77a7d7e83）对齐：小数值一律回退文档默认值；整值浮点
        （如 ``30.0``）按整数接受，显式 ``0``（禁用）保持合法。

        回退必告警（code-review item dc078eed0db4，同 _normalized_int_reader
        既有范式）：非整值浮点（如 ``transient_break_threshold: 2.5``）可合法
        通过加载层预检，读取时被整条替换为缺省，静默无痕违背本文件「回退必
        告警」纪律——归一结果与原值不等（或原值为 bool，``1 == True`` 使相等
        判据在缺省 0/1 键上漏告警，item cfd8b8754863）即经 _warn_reader_once
        留痕一次（进程级去重只作用于日志、回缺省行为不变）。键缺失/显式
        null（val 为 None）属缺省语义不告警（同 _normalized_int_reader item
        fc7dbfe1be52 口径）；整值浮点数值相等（``30 == 30.0``）静默接受不
        告警。``warn_key`` 供段级委托方（_supervision_settings 数字键）传入
        带段前缀的键路径进日志文案，缺省沿用 ``key``。
        """
        try:
            val = cls.get(config, key, None)
        except Exception:
            return default
        # 判定核心单点收敛 _normalize_int_value（code-review item 05cdb9c48227）：
        # 非负整数（显式 0 合法）、整值浮点按整数接受；bool/非数值/非有限浮点/
        # 非整值浮点/负数回缺省——接受集与原内联守卫逐值一致。
        normalized = cls._normalize_int_value(val, default, positive=False)
        if val is not None and (isinstance(val, bool) or normalized != val):
            # 非法回退留痕：命中该分支时归一恒已回缺省，仅补日志不改行为。
            cls._warn_reader_once(
                warn_key or key,
                val,
                _logger.warning,
                f"{warn_key or key} 非法值 %r（非负整数），回退缺省 {default}",
                val,
            )
        return normalized

    @classmethod
    def _normalize_transient_positive_seconds(cls, config, key: str, default: int) -> int:
        """正数版瞬断秒/次数字段归一（code-review item d4a017ecdaf1）。

        与 ``_normalize_transient_seconds`` 同口径，差异仅在 0 的去向：运行时
        消费侧（``provider_circuit._unseal_cfg`` 的 ``_positive_number``）把
        显式 0 归一回缺省——0 对 cap/stable 无意义（hold 无上限 / 衰减窗永不
        衰减），非合法配置。本快照必须同样钳制，否则设置页展示 0、运行时却按
        缺省生效（展示与生效脱节，事故调参误导）。仅 base/stagger/probe_window
        三个键保留 0 = 禁用语义（走既有非负归一）。
        """
        val = cls._normalize_transient_seconds(config, key, default)
        return default if val <= 0 else val

    @classmethod
    def get_transient_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """返回规范化后的瞬断治理配置（五键 + 缺省填充，供 Settings UI / 消费方）。

        语义与 design D6 表一致；非法值（负数/非数字/坏序列）回退缺省，保证
        展示与生效值不脱节。``transient_backoff_schedule`` 保留字符串形态
        （逗号秒序列），其余四键为 int。
        """
        # 段入口经 _segment_or_empty 归一（code-review item a4d95c2e3419）：
        # agents 整段非 dict（如 agents: [1]）时 ERROR 告警并按空段降级，与
        # 同族段级读取器（get_admin_config 等）统一降级与告警口径，不再静默
        # 吞掉脏段按全缺省返回。
        agents = cls._segment_or_empty(config, "agents")
        return {
            "transient_backoff_schedule": cls.normalize_transient_backoff_schedule(
                agents.get("transient_backoff_schedule")
            ),
            "transient_redispatch_delay_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_redispatch_delay_seconds",
                cls.TRANSIENT_REDISPATCH_DELAY_DEFAULT,
            ),
            "transient_break_threshold": cls._normalize_transient_seconds(
                config,
                "agents.transient_break_threshold",
                cls.TRANSIENT_BREAK_THRESHOLD_DEFAULT,
            ),
            "transient_break_window_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_break_window_seconds",
                cls.TRANSIENT_BREAK_WINDOW_DEFAULT,
            ),
            "transient_break_cooldown_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_break_cooldown_seconds",
                cls.TRANSIENT_BREAK_COOLDOWN_DEFAULT,
            ),
            # 解封渐进恢复五键（evo-fix-transient-break-unseal-backoff 1.4）：
            # 展示与生效同源单点归一（与既有五键同模式）。cap/stable 两键运行时
            # 按正数钳制（0 → 缺省，_unseal_cfg._positive_number），快照同口径
            # （code-review item d4a017ecdaf1：0 非合法值，仅 base/stagger/
            # probe_window 保留 0 = 禁用语义）。
            "transient_unseal_backoff_base_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_unseal_backoff_base_seconds",
                cls.TRANSIENT_UNSEAL_BACKOFF_BASE_DEFAULT,
            ),
            "transient_unseal_backoff_max_seconds": cls._normalize_transient_positive_seconds(
                config,
                "agents.transient_unseal_backoff_max_seconds",
                cls.TRANSIENT_UNSEAL_BACKOFF_MAX_DEFAULT,
            ),
            "transient_unseal_probe_window_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_unseal_probe_window_seconds",
                cls.TRANSIENT_UNSEAL_PROBE_WINDOW_DEFAULT,
            ),
            "transient_unseal_stable_window_seconds": cls._normalize_transient_positive_seconds(
                config,
                "agents.transient_unseal_stable_window_seconds",
                cls.TRANSIENT_UNSEAL_STABLE_WINDOW_DEFAULT,
            ),
            "transient_unseal_release_stagger_seconds": cls._normalize_transient_seconds(
                config,
                "agents.transient_unseal_release_stagger_seconds",
                cls.TRANSIENT_UNSEAL_RELEASE_STAGGER_DEFAULT,
            ),
        }

    @classmethod
    def _optional_config_present(cls, path: Path) -> bool:
        """可选配置文件存在性判定（stat 分口，code-review item b31b1ae9e708）。

        ``Path.exists()`` 对 stat 抛出的 OSError（权限漂移、.fenix 目录瞬时
        抖动等）一律返回 False，瞬时访问失败会被静默混同为「文件缺失」，
        用户级+项目级配置整体缺席、整棵配置树零留痕回缺省。此处 exists()
        为 False 时补一次 os.stat 探测分口（与 _spec_name_conflicted 等
        仓库既有 stat 分口同款）：FileNotFoundError 按真缺失静默返回 False；
        其余 OSError 记 WARNING 留痕（含路径与异常类名）后仍按缺失返回
        False，不阻断配置加载；stat 成功（探测窗口内瞬时故障已消退）返回
        True，照常走加载路径。
        """
        if path.exists():
            return True
        try:
            os.stat(path)
        except FileNotFoundError:
            return False
        except OSError as e:
            _logger.warning(
                "配置文件存在性探测失败，按缺失兜底（不阻断配置加载）: %s (%s)",
                path, type(e).__name__,
            )
            return False
        return True

    @classmethod
    def resolve_config(cls, project_root, *, report_alerts: bool = True) -> Dict[str, Any]:
        """解析某项目的有效配置：用户级 + 项目级深合并（项目级优先）。

        读取用户级 `~/.fenix/config.yaml` 与项目级 `<project_root>/.fenix/config.yaml`，
        任一或全部缺失按空 dict 兜底；解析失败记录错误日志但不阻断。
        有效配置缺失 `project.name`（或为非字符串/空白名）时以项目根目录名补齐
        （用户级 project 键不参与身份）。
        校验采用宽松模式（require_project=False）：不强制顶层必填键，已存在键做值级校验。

        ``report_alerts=False``（只读语境专用）：跳过加载尾部的 provider 引用
        告警发射/自动复位（``_report_provider_ref_alerts`` 会写
        ``.fenix/admin_alerts.json`` 及其锁文件）——unit 渲染/env 捕获等
        「零副作用」路径（含迁移 dry-run） MUST 传 False，避免把告警写面带进
        只读链路（code-fix 批验证发现：dry-run 落 admin_alerts.json.lock）。

        Returns: 有效配置 dict，始终含 `project.name`。
        """
        proot = Path(project_root)

        user = {}
        user_path = USER_CONFIG_DIR / "config.yaml"
        if cls._optional_config_present(user_path):
            user = cls._load_optional_yaml(user_path, "用户级")

        proj = {}
        proj_path = proot / ".fenix" / "config.yaml"
        if cls._optional_config_present(proj_path):
            proj = cls._load_optional_yaml(proj_path, "项目级")

        try:
            effective = deep_merge(user, proj)
        except (ValueError, RecursionError) as e:
            # merge 阶段病态输入（双侧同键路径锚点循环引用，c20baaa9db44）按
            # _load_optional_yaml 同款降级：ERROR 留痕（不回显配置内容），
            # 项目级覆盖按空 dict 兜底（等价 deep_merge(user, {})），保留已
            # 解析成功的用户级，兑现「解析失败不中断加载」契约。
            _logger.error(
                "配置深合并失败，项目级覆盖按空配置处理: (%s: %s)",
                type(e).__name__, e,
            )
            effective = copy.deepcopy(user)

        # 补全项目身份：仅项目级显式定义的 project.name 生效；否则用项目根目录名
        project = effective.get("project")
        if not isinstance(project, dict):
            project = {}
            effective["project"] = project
        proj_name = None
        proj_project = proj.get("project")
        if isinstance(proj_project, dict):
            proj_name = proj_project.get("name")
        # 仅采用非空白字符串名（code-review item 6df61ea790d5）：手改 YAML 的
        # 非字符串标量（如 name: 123 或列表）旧实现经 ``or`` 原样成为生效项目
        # 身份，流入 webhook payload 等对外形态；非字符串/空白名回退项目根
        # 目录名（合法字符串名路径行为不变，_validate 不新增硬失败）。
        if not (isinstance(proj_name, str) and proj_name.strip()):
            proj_name = proot.name
        project["name"] = proj_name

        cls._validate(effective, require_project=False)
        cls._maybe_warn_invalid_night_quiet_window(effective)
        # add-provider-validation-alert-governance 1.2：加载路径 provider 引用
        # 校验告警（未注册引用 → 按角色+坏名指纹发 major 配置告警；修复后指纹
        # 消失自动复位）。fail-open：告警发射失败不阻断配置加载。
        # 只读语境（report_alerts=False）跳过本写面，其余行为不变。
        if report_alerts:
            cls._report_provider_ref_alerts(proot, effective)
        return effective

    @classmethod
    def resolve_config_into(cls, config: Dict[str, Any], project_root) -> None:
        """把最新有效配置原地写入 config（热更新），保持 dict 对象身份不变。

        所有组件持有同一 config 引用，原地 clear+update 后自动看到新值。
        解析或校验失败时抛异常且不触碰 config（保留旧值，运行中配置不被坏文件清空）。
        """
        fresh = cls.resolve_config(project_root)
        # 注意：resolve_config 内部已对 fresh 完成同一份 _validate（方法名引用，
        # 避免行号漂移），此处不重复校验（improve-hot-reload-robustness D9 死代码清理）。
        #
        # 原地更新顺序（code-review item 0c1e1d2b4341）：旧实现 `clear()` → `update()`
        # 存在一个「dict 为空」的窗口，而后台读线程（admin worker / 自进化 worker /
        # HookEngine / EventBus / code-review worker）正并发经 ConfigLoader.get
        # 遍历同一 dict——落在窗口内的读取会观测到空树并静默回落到内建缺省。
        # 改为「先 update 新值，再删除 fresh 中已不存在的键」：任一时刻 dict 都
        # 非空，键集合为旧∪新（读到的是旧值/新值的混合，但不会出现「整树消失」）。
        # 对象身份不变（组件持有的同一引用仍生效），语义等价。
        # [fenix-ignore:248c6e2d24fb] 全仓排查确无对共享顶层 config 的整树迭代读者（各组件均经 ConfigLoader.get 逐键导航、_validate 为 O(1) 成员判断、deep_merge 只作用于 resolve 期新造 dict），update+逐键 pop 的尺寸变化无可被打断的迭代者，引用换层/加锁加固不值得引入。
        config.update(fresh)
        for stale_key in [k for k in config if k not in fresh]:
            config.pop(stale_key, None)

    # ── provider 引用校验单源（add-provider-validation-alert-governance D1/D2）──
    #
    # config 加载路径（resolve_config 告警发射 / _validate_agent_models 日志）
    # 与 Dashboard 保存路径（config_admin patch 校验）共用同一套坏名收集与
    # 相似名建议实现，禁止两路径规则漂移（design D1）。

    @staticmethod
    def normalize_provider_name_for_match(name: Any) -> str:
        """provider 名规范化（design D2）：小写 + ``.``/``-``/``_`` 统一归一为 ``-``。

        ``bigmodel.cn`` 与 ``bigmodel-cn`` 归一后同为 ``bigmodel-cn``——一字之差
        （分隔符漂移）类坏名在规范化空间完全相等，相似名建议据此优先命中。
        """
        return "".join(
            "-" if ch in ".-_" else ch.lower() for ch in str(name or "").strip()
        )

    @staticmethod
    def _edit_distance_at_most_2(a: str, b: str) -> bool:
        """编辑距离 ≤2 判定（单行 DP + 行下界早退；仅服务相似名建议的小串比对）。"""
        if abs(len(a) - len(b)) > 2:
            return False
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            cur = [i]
            row_min = i
            for j, cb in enumerate(b, 1):
                cost = 0 if ca == cb else 1
                v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
                cur.append(v)
                if v < row_min:
                    row_min = v
            if row_min > 2:
                return False  # 整行下界已超阈值，后续行只会更大，早退
            prev = cur
        return prev[-1] <= 2

    @classmethod
    def suggest_registered_provider_name(
        cls, unregistered_name: Any, provider_names
    ) -> Optional[str]:
        """相似名建议（design D2）：规范化相等或编辑距离 ≤2 的已注册名即命中。

        多个命中时取（规范化编辑距离, 字典序）最小者，保证确定性；无命中返回
        None（调用方改输出注册表清单）。
        """
        norm = cls.normalize_provider_name_for_match(unregistered_name)
        best: Optional[Tuple[Tuple[int, str], str]] = None
        for cand in provider_names:
            cand_norm = cls.normalize_provider_name_for_match(cand)
            if cand_norm == norm:
                dist = 0
            elif cls._edit_distance_at_most_2(norm, cand_norm):
                dist = 1  # 阈值内但不相等：规范化距离粗分一档即可满足排序语义
            else:
                continue
            key = (dist, str(cand))
            if best is None or key < best[0]:
                best = (key, str(cand))
        return best[1] if best is not None else None

    @classmethod
    def describe_provider_ref_fix_hint(cls, unregistered_name: Any, provider_names) -> str:
        """修复建议段（design D2）：有相似名 →「是否意指 <名>？」；无 → 注册表清单。

        注册表为空时明示「未注册任何 provider」，避免输出空清单误导。
        """
        names = sorted({str(n) for n in (provider_names or []) if n})
        suggestion = cls.suggest_registered_provider_name(unregistered_name, names)
        if suggestion:
            return f"是否意指 {suggestion}？"
        if not names:
            return "当前未注册任何 provider（llm.providers 为空）"
        return "当前已注册 provider: " + "、".join(names)

    @classmethod
    def _registry_by_name(cls, providers) -> Dict[str, Any]:
        """provider 注册表 by_name 单源构建（name 守卫单点，code-review item
        3f0182846be0/f3bac8926265）。

        name 须为非空字符串（与 _validate_llm 口径一致）：旁路脏值 name 为
        list/dict 时不可哈希，集合/dict 键赋值抛 TypeError（code-review item
        d7b53d99d782）；链元素名恒为 str，name 非法的条目跳过不产生判定偏差。
        注册表名字集合取 ``set(结果)``/``结果.keys()`` 即得。
        """
        return {
            p["name"]: p
            for p in (providers or [])
            if isinstance(p, dict)
            and isinstance(p.get("name"), str)
            and p.get("name")
        }

    @classmethod
    def collect_unregistered_provider_refs(
        cls, config: Dict[str, Any], roles: Optional[set] = None
    ) -> Dict[str, List[str]]:
        """收集 ``agents.models.<role>.provider`` 引用的未注册 provider 名（D1 单源）。

        形态覆盖：provider 字符串单值与 ``list[str|{provider,...}]`` 对象数组两
        形态（经 ``_normalize_provider_chain`` 统一规范化后逐名比对注册表）；坏名
        按角色聚合、去重保序。形态非法（normalize ValueError）不在此判定——保存
        路径由 ``_validate_agent_models`` 拒绝、加载路径打日志，本函数只按可解析
        形态收集。``roles`` 限定角色子集（Dashboard patch 校验只看本次提交的角
        色），None 遍历全部角色。返回 ``{role: [未注册名, ...]}``，无坏名角色
        不出现在结果里。
        """
        agents = config.get("agents")
        models = agents.get("models") if isinstance(agents, dict) else None
        if not isinstance(models, dict):
            return {}
        providers = cls._segment_or_empty(config, "llm").get("providers") or []
        provider_names = set(cls._registry_by_name(providers))
        report: Dict[str, List[str]] = {}
        for role, assignment in models.items():
            if roles is not None and role not in roles:
                continue
            if not isinstance(assignment, dict):
                continue
            raw_provider = assignment.get("provider")
            if raw_provider is None or raw_provider == "":
                continue
            try:
                chain = cls._normalize_provider_chain(raw_provider)
            except ValueError:
                continue
            bad = []
            for name, _element_model in chain:
                if name and name not in provider_names and name not in bad:
                    bad.append(name)
            if bad:
                report[role] = bad
        return report

    @classmethod
    def _report_provider_ref_alerts(cls, proot: Path, effective: Dict[str, Any]) -> None:
        """加载路径 provider 引用校验告警（task 1.2）。

        未注册引用按「指纹（角色+坏名集合）」发射单条 major 配置告警（kind=signal、
        spec=None 的 daemon 级信号，产生方标注 cause=model-chain），文案含角色名、
        未注册名、相似名建议/注册表清单与修复指引；同指纹一次性去重（查账本未处理
        同指纹记录，重启不重发），修复后指纹消失自动复位（未处理同类型记录的指纹
        不在当前活跃集 → 批量 auto-resolve 收口，design Risks「复用 daemon_errors
        指纹冷却机制形态」）。daemon 不能因配置坏拒绝启动——本方法 fail-open，
        任何异常只记日志不阻断配置加载。
        """
        try:
            report = cls.collect_unregistered_provider_refs(effective)
            from core.admin_store import SIGNAL, AdminStore

            store = AdminStore(proot)
            active_fps: set = set()
            if report:
                providers = cls._segment_or_empty(effective, "llm").get("providers") or []
                # name 守卫经 _registry_by_name 单源（code-review item
                # 3f0182846be0）：原只判真值不判字符串，旁路脏 name 为
                # list 等不可哈希值时集合构建抛 TypeError，被外层 except
                # 吃成一条 WARNING——本轮引用校验告警（含 auto_resolve
                # 复位半边）整体不执行，告警面静默缺失。
                provider_names = sorted(cls._registry_by_name(providers))
                agents = effective.get("agents")
                models = agents.get("models") if isinstance(agents, dict) else {}
                # 角色键按 str 排序（code-review item 9dd7bf2011c0，与
                # d7b53d99d782「告警面整体不执行」同型）：collect_unregistered_
                # provider_refs 不守卫 models 键类型，YAML 手改的非字符串角色键
                # （如 123）可与字符串角色键并存，sorted(report) 对混合类型键
                # 比较抛 TypeError、被外层 except 吃成一条 WARNING——本轮未注册
                # 引用告警发射与指纹消失后的 auto_resolve 复位整体跳过。
                # key=str 使排序与角色键类型无关（合法字符串键行为不变）。
                for role in sorted(report, key=str):
                    bad_names = sorted(set(report[role]))
                    fp = f"{role}:{','.join(bad_names)}"
                    active_fps.add(fp)
                    if store.has_unhandled_fingerprint(
                        PROVIDER_REF_INVALID_SIGNAL_TYPE, fp
                    ):
                        continue
                    assignment = models.get(role) if isinstance(models, dict) else None
                    raw_provider = (
                        assignment.get("provider")
                        if isinstance(assignment, dict)
                        else None
                    )
                    try:
                        raw_json = json.dumps(raw_provider, ensure_ascii=False)
                    except (TypeError, ValueError):
                        raw_json = str(raw_provider)
                    hints = "；".join(
                        f"{n}（{cls.describe_provider_ref_fix_hint(n, provider_names)}）"
                        for n in bad_names
                    )
                    store.append(
                        {
                            "kind": SIGNAL,
                            "signal_type": PROVIDER_REF_INVALID_SIGNAL_TYPE,
                            "spec": None,
                            "severity": "major",
                            "cause": "model-chain",
                            "fingerprint": fp,
                            "description": (
                                f"模型链配置错误：agents.models.{role}.provider 引用了"
                                f"未注册的 provider（{hints}）；该角色链已标记失效，"
                                "派发将按模型链不可用归因，不回落默认网关"
                            ),
                            "evidence": (
                                f"项目名={proot.name}；角色={role}；"
                                f"未注册引用={', '.join(bad_names)}；"
                                f"当前已注册 provider="
                                f"{('、'.join(provider_names) if provider_names else '<空（未配置 llm.providers）>')}；"
                                f"原始链条目={raw_json}；修复指引=编辑 .fenix/config.yaml "
                                f"的 agents.models.{role}.provider 或经 Dashboard 设置页修正后保存"
                            ),
                            "recommended_action": (
                                f"修正 agents.models.{role}.provider 的未注册引用"
                                f"（{'、'.join(bad_names)}）并保存——热加载生效后同指纹"
                                "告警自动复位"
                            ),
                        }
                    )
            # 复位半边：指纹消失（坏名已修复/角色已移除）→ 同类型未处理记录
            # 中指纹不在活跃集的批量 auto-resolve（report 为空时活跃集为空集，
            # 全部未处理同类型记录复位）。
            store.auto_resolve_by_type_fingerprint(
                PROVIDER_REF_INVALID_SIGNAL_TYPE,
                active_fps,
                resolve_note="provider 引用校验已通过（未注册引用已消除）——配置告警自动复位",
            )
        except Exception as e:  # noqa: BLE001 — fail-open：不阻断配置加载
            _logger.warning(
                "provider 引用校验告警发射失败（fail-open，不阻断配置加载）: %s", e
            )

    @staticmethod
    def _yaml_error_safe_summary(e: Exception) -> str:
        """yaml/解码异常的脱敏摘要单源：异常类名 + problem_mark 行/列定位。

        yaml 异常 str() 会附带出错位置的源码行原文（手改文件语法错误恰好
        落在 apikey 行时即泄密钥明文，code-review item f69b93b59a21），
        对齐 _validate_llm 的脱敏口径：只回显异常类名与 problem_mark 行/列
        定位信息，不回显异常消息原文。宽松路径 _load_optional_yaml 与启动
        严格路径 load() 共用本摘要，避免两处脱敏口径再次分叉
        （code-review item 77cab5b51b73）。
        """
        mark = getattr(e, "problem_mark", None)
        location = ""
        if mark is not None:
            location = " @ line %d, column %d" % (mark.line + 1, mark.column + 1)
        return "%s%s" % (type(e).__name__, location)

    @classmethod
    def _load_optional_yaml(cls, path: Path, label: str) -> Dict[str, Any]:
        """读取单个配置文件，失败/非 dict 时记录日志并按空 dict 兜底。"""
        try:
            with path.open("r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
            if not isinstance(loaded, dict):
                # 空文件（yaml.safe_load → None）等顶层非对象形态按空配置兜底
                # 是合法初装态（v0.1.1 实录 A5：fresh install 用户级配置为空
                # 对象，ERROR 级误报污染告警面）——降级 debug 单行留痕。
                _logger.debug("%s配置顶层不是对象，按空配置处理: %s", label, path)
                return {}
            return loaded
        except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as e:
            # UnicodeDecodeError 是 ValueError 子类（非 OSError）：非 UTF-8 配置
            # 文件旧实现会逃出本兜底，中止 daemon 启动或 30s 热重载
            # （code-review item 40b623c7090b）。并入捕获集，兑现 docstring
            # 「任何读取/解析失败降级空 dict」。
            # RecursionError 非 YAMLError 子类：嵌套结构异常深（上万层）的 YAML
            # 会使 safe_load 递归爆栈直穿本兜底（code-review item 5721eb0286f2），
            # 同按「解析失败」降级空 dict，不中止启动/热重载。
            # yaml 异常 str() 会附带出错位置的源码行原文（手改文件语法错误恰好
            # 落在 apikey 行时即泄密钥明文，code-review item f69b93b59a21），
            # 对齐 _validate_llm 的脱敏口径：只回显异常类名与 problem_mark
            # 行/列定位信息，不回显异常消息原文。
            _logger.error(
                "%s配置解析失败，按空配置处理: %s (%s)",
                label, path, cls._yaml_error_safe_summary(e),
            )
            return {}

    @classmethod
    def load(cls, config_path: Path) -> Dict[str, Any]:
        """Load config from path, validate, and return as dict."""
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Config file not found: {config_path}")

        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
        except (yaml.YAMLError, UnicodeDecodeError) as e:
            # yaml 异常 str() 会附带出错位置的源码行原文（手改文件语法错误
            # 恰好落在 apikey 行时即泄密钥明文）：启动失败的 traceback 会把
            # 该行原文打印到终端/journal/supervisor 日志等可能被截图归档的
            # 场所。宽松路径 _load_optional_yaml 已按 f69b93b59a21 脱敏，
            # 本启动严格路径此前未同步——共用 _yaml_error_safe_summary
            # 单源，只回显异常类名与 problem_mark 行/列定位
            #（code-review item 77cab5b51b73）。``from None`` 抑制异常链：
            # 链条上原异常的消息原文（含源码行）仍会随 traceback 打印，
            # 同样泄密钥，不能保留。
            raise ValueError(
                f"配置解析失败: {config_path} ({cls._yaml_error_safe_summary(e)})"
            ) from None

        if config is None:
            raise ValueError(f"Config file is empty: {config_path}")

        # 顶层类型检查（code-review item 9d47730f6504）：标量/列表顶层落到
        # _validate 会以 TypeError（`key not in <int>`）或误导性的
        # 「Missing required config key」报错。与 _load_optional_yaml 的
        # 「顶层不是对象」检查对称，此处提前给出清晰报错。
        if not isinstance(config, dict):
            raise ValueError(f"配置顶层必须是对象: {config_path}")

        cls._validate(config)
        cls._maybe_warn_invalid_night_quiet_window(config)
        return config

    @classmethod
    def _segment_or_empty(cls, config: Dict[str, Any], key: str) -> Dict[str, Any]:
        """段归一助手：读 ``config[key]`` 段，真值非 dict 时 ERROR 告警并按空段降级
        （code-review item 06352a414cf4）。

        手改 YAML 可使整段为列表/标量（``agents: [1]`` / ``admin: 3``）：宽松
        校验路径此前对其全数放行，运行期读者对列表/标量调 .get 抛 AttributeError，
        使 admin_monitor stuck 巡检 / pm_engine.check_blockers / 模型链解析逐周期
        崩溃。_validate 段入口与热路径读者统一经本助手取段：非 dict 记 ERROR 并
        按空段降级，对齐 _validate_agent_models（improve-hot-reload-robustness D2）
        与 self_evolution / _supervision_segment 的既有哲学——段级类型损坏按段
        跳过，其余配置照常校验/生效，不中断加载与热更新。
        """
        seg = config.get(key) if isinstance(config, dict) else None
        if isinstance(seg, dict):
            return seg
        if seg is not None:
            # 进程级 (key, 脏值类型) 一次性去重（code-review item bb5366851f4a，
            # 同 _UNKNOWN_AGENT_MODEL_KEYS_WARNED 范式）：只在告警分支去重，
            # 合法段与缺段路径不经过此处；降级返回 {} 的行为不变。
            dedup_key = (key, type(seg).__name__)
            if dedup_key in _SEGMENT_DIRTY_WARNED:
                return {}
            _dedup_warn_add(_SEGMENT_DIRTY_WARNED, dedup_key)
            _logger.error(
                "config.%s 整段非 dict（%s），该段已忽略、按空段降级；其余配置照常生效",
                key,
                type(seg).__name__,
            )
        return {}

    @classmethod
    def _sub_segment_or_empty(cls, admin: Dict[str, Any], key: str) -> Dict[str, Any]:
        """admin 嵌套子段归一助手：读 ``admin[key]`` 子段，真值非 dict 时 ERROR 告警
        并按空段降级（code-review item 762bf6bb8c9d）。

        admin 整段已由 _segment_or_empty 归一，但其嵌套子段（admin.code_review /
        code_review_fix / regression / run_infra_breaker）此前由各读取器
        ``if not isinstance(..., dict)`` 静默置空：手改 YAML 把子段写坏（如
        ``regression: enabled`` 裸标量）时功能被静默关闭且无任何日志线索。本助手
        与顶层段口径对齐——缺段（None）不告警，真值非 dict 按 (键路径, 脏值类型)
        进程级一次性 ERROR 告警（复用 _SEGMENT_DIRTY_WARNED 去重装置）后返回空段；
        去重只作用于告警分支，降级返回 {} 的行为不变。
        """
        seg = admin.get(key) if isinstance(admin, dict) else None
        if isinstance(seg, dict):
            return seg
        if seg is not None:
            # 同 _segment_or_empty 的 (键, 脏值类型) 去重范式，键路径加 admin.
            # 前缀与顶层段键空间区分。
            dedup_key = (f"admin.{key}", type(seg).__name__)
            if dedup_key not in _SEGMENT_DIRTY_WARNED:
                _dedup_warn_add(_SEGMENT_DIRTY_WARNED, dedup_key)
                _logger.error(
                    "config.admin.%s 子段非 dict（%s），该段已忽略、按空段降级；"
                    "其余配置照常生效",
                    key,
                    type(seg).__name__,
                )
        return {}

    @classmethod
    def _warn_reader_once(cls, key: str, value, log, msg: str, *args) -> None:
        """配置读取器非法值告警的进程级一次性去重（code-review item 50dac34fe569）。

        同族读取器（effective_auto_archive_threshold / get_knowledge_config /
        get_knowledge_lane_config / get_code_review_fix_config）被 30s 热更新与
        周期消费路径（spec_archive 定时扫描、knowledge_audit 维护车道、
        Dashboard 设置页回显）反复调用，坏值未修复期间同一告警逐次重复打印，
        与本文件既有去重纪律（_SEGMENT_DIRTY_WARNED 范式）不一致。键取
        (键路径, repr(值))，同一坏点只在首次告警；去重只作用于日志，回退缺省
        行为不变。``log`` 传各调用点原有的 ``_logger.error`` / ``_logger.warning``，
        保留原级别与文案。
        """
        dedup_key = (key, repr(value))
        if dedup_key in _CONFIG_READER_WARNED:
            return
        _dedup_warn_add(_CONFIG_READER_WARNED, dedup_key)
        log(msg, *args)

    @classmethod
    def _validate(cls, config: Dict[str, Any], require_project: bool = True):
        """Validate configuration structure and values.

        require_project=True（load 严格路径）：顶层 REQUIRED_KEYS 必须全部存在，
        且 project.type 必须有效。
        require_project=False（resolve_config 宽松路径）：不强制顶层键存在（缺省
        交由消费方默认值兜底），仅校验已存在的键；project.type 缺失时不参与校验。
        """
        # 顶层必填键检查（仅严格路径）
        if require_project:
            for key in cls.REQUIRED_KEYS:
                if key not in config:
                    raise ValueError(f"Missing required config key: '{key}'")

        # Validate schedule
        # 段入口经 _segment_or_empty 归一（code-review item c382e6a9ea84）：
        # 真值非 dict 段（如 schedule: [1]）不再以 AttributeError 崩溃，而是
        # ERROR 告警 + 按空段降级，对齐下方 agents/admin 段口径。
        schedule = cls._segment_or_empty(config, "schedule")
        poll = schedule.get("poll_interval_minutes", 30)
        # 排除 bool（code-review item e9c679fb1bb3）：bool 是 int 子类，
        # YAML `poll_interval_minutes: true` 会通过 isinstance 校验并以 True 参与
        # 运算（True*60）。显式拒绝 bool。
        # 非有限浮点同拒（code-review item a61ee2b2031e，范式先例 d9e9a238696f）：
        # nan 使 <=0 比较恒 False 可穿透校验，event_bus 周期扫描读到 nan 后
        # time.sleep(nan) 抛 ValueError 冲出扫描线程循环。
        # 显式 null 语义（code-review item 23468c4eba86）：本键与下方 agents
        # 三键对「键存在但值为 null」（YAML 冒号留空）硬拒绝，而 admin/gates/
        # transient 族 `is not None` 短路按缺省跳过——同一写法两类行为，且
        # 「must be positive: None」文案指向取值而非真实问题（写法）。不统一为
        # 「null=缺省跳过」：读取端对 None 不兜底（event_bus 对 schedule 直读
        # dict.get，缺省只在键缺失时生效），放行会把加载期报错变成运行期
        # TypeError。故对 None 单独报错指明写法问题，与「值非法」文案区分。
        if poll is None:
            raise ValueError(
                "schedule.poll_interval_minutes is explicitly null (key present "
                "with empty value): remove the line to use the default 30, or "
                "set a positive number of minutes"
            )
        # 超长整数预检（code-review item 4bc1eb9eab88，同族先例
        # agents.run_drain_max_seconds f629ebfd61b8 / admin.shutdown_drain_
        # seconds 1f6ab3be81a9）：10**400 形态 int 是 bool/类型/非有限浮点/
        # <=0 守卫的漏网之鱼，合法通过加载校验后 event_bus 读取端
        # _normalize_poll_interval 捕 OverflowError 静默回缺省 30.0，start()
        # 的一次性告警分支对同形态取 numeric=None 亦不留痕——用户配置的大
        # 间隔意图无报错无日志地跑在缺省 30 分钟。加载期即拒绝，不让读取器
        # 吞掉后静默回退缺省（与本文件「回退必告警 / 加载期即拒绝」纪律
        # 对齐）。
        if (
            isinstance(poll, bool)
            or not isinstance(poll, (int, float))
            or (isinstance(poll, float) and not math.isfinite(poll))
            or poll <= 0
            or cls._int_exceeds_float_range(poll)
            # 消费侧可行域预检：poll*60 秒超 TRANSIENT_BACKOFF_SECONDS_MAX 即 OverflowError 杀扫描线程
            or cls._exceeds_backoff_sleep_bound(poll * 60)
        ):
            raise ValueError(
                f"schedule.poll_interval_minutes must be a positive number "
                f"within float range and within the sleep bound "
                f"(value * 60 seconds): {poll}"
            )

        # Validate agents — max_concurrent / max_retries / max_turns 均为可选，
        # 缺失时由各消费方使用默认值；仅当显式提供时才校验必须为正整数。
        # 段入口经 _segment_or_empty 归一（code-review item 06352a414cf4）：
        # 真值非 dict 段不再全数放行（列表对 in 是恒 False 的成员测试、标量
        # 直接 TypeError），而是 ERROR 告警 + 按空段降级。
        agents = cls._segment_or_empty(config, "agents")
        for field in ["max_concurrent", "max_retries", "max_turns"]:
            if field in agents:
                val = agents[field]
                # 显式 null 单独报错（code-review item 23468c4eba86，同上方
                # schedule.poll_interval_minutes 口径）：文案指明「键显式留空」
                # 的写法问题，而非误导向取值非法。
                if val is None:
                    raise ValueError(
                        f"agents.{field} is explicitly null (key present with "
                        "empty value): remove the line to use the consumer "
                        "default, or set a positive integer"
                    )
                # 整值浮点按整数接受（code-review item 2f24ce55d6f6，同
                # _normalize_transient_seconds / _positive_int_reader 口径，
                # 判别式同款 ``is_integer() and > 0``）：YAML ``max_turns: 400.0``
                # 此前被 ``not isinstance(val, int)`` 硬拒，整份配置加载/热更新
                # 失败、旧值锁死；而同函数 schedule.poll_interval_minutes 接受
                # 30.0，且三键各读取端（queue int() / repair_lane is_integer 分支
                # / adjudication / runner int() 钳制）均已按整值浮点归一——同类值
                # 在同文件两种命运。就地 int() 归一（同 _check_supervision_
                # consistency 校验层自动对齐的原地写范式）：三键无本模块归一层，
                # maintenance_runs 直传 _run_agent 的读取点不钳型，放行不归一会
                # 让浮点漏进轮询环。is_integer() 对 .nan/.inf 恒 False，非有限
                # 浮点与正负零判别同落入下方硬拒分支。
                if isinstance(val, float) and val.is_integer() and val > 0:
                    val = int(val)
                    agents[field] = val
                # 排除 bool（bool 是 int 子类，code-review item e9c679fb1bb3）
                if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                    raise ValueError(f"agents.{field} must be a positive integer: {val}")

        # admin 段入口在此统一取段一次并复用（code-review item ea7c504c6ed9）：
        # 脏段 ERROR 告警只记一条，供下方 run_drain 一致性校验与末尾 admin.*
        # 字段校验共用，避免同一轮校验对同一脏段重复输出 ERROR。
        admin = cls._segment_or_empty(config, "admin")

        # add-pipeline-throughput-governance D3：restart 排水窗口上限
        # agents.run_drain_max_seconds（缺省 300，evo-drain-inflight-run-
        # protection 1.1 起；专管 restart 场景；常规停机仍走
        # admin.shutdown_drain_seconds 不变）。显式提供时校验非负数值；与
        # admin.shutdown_drain_seconds 均显式且后者 > 0 时 MUST 满足
        # run_drain ≤ shutdown——supervisor 的 SIGKILL 等待 = shutdown + 120s
        # 余量（bin/fenixd_supervisor.py），违反即排水窗口可能被强杀截断。
        # 仅两者均显式时拒绝（缺省与较小显式 shutdown 的组合由读取门面
        # get_run_drain_max_seconds 的 min 夹紧兜底 + 下方有效窗告警示警，
        # 不把缺省值变成地雷）。
        if "run_drain_max_seconds" in agents and agents["run_drain_max_seconds"] is not None:
            rdm = agents["run_drain_max_seconds"]
            # 超长整数预检（code-review item f629ebfd61b8，同族先例
            # admin.shutdown_drain_seconds item 1f6ab3be81a9）：10**400 形态
            # int 是 bool/类型/非有限浮点守卫的漏网之鱼，运行期 float(raw)
            # 抛 OverflowError 被读取器吞掉后静默回退缺省——加载期即拒绝。
            if (
                isinstance(rdm, bool)
                or not isinstance(rdm, (int, float))
                or (isinstance(rdm, float) and not math.isfinite(rdm))
                or rdm < 0
                or cls._int_exceeds_float_range(rdm)
            ):
                raise ValueError(
                    f"agents.run_drain_max_seconds must be a non-negative number "
                    f"within float range: {rdm!r}"
                )
            _sd = admin.get("shutdown_drain_seconds")
            if (
                isinstance(_sd, (int, float))
                and not isinstance(_sd, bool)
                and _sd > 0
                and rdm > _sd
            ):
                raise ValueError(
                    f"agents.run_drain_max_seconds ({rdm}) must be <= "
                    f"admin.shutdown_drain_seconds ({_sd}) — supervisor SIGKILL "
                    f"wait = shutdown_drain_seconds + 120s, a larger run-drain "
                    f"window risks being killed mid-drain"
                )

        # evo-drain-inflight-run-protection 1.1：有效排水窗被夹短显式告警
        # （WARNING 留痕，不阻断启动）。按 get_run_drain_max_seconds(planned=True)
        # 同口径推导有效排水窗（supervisor SIGKILL 等待 − 终止收口安全余量），
        # 低于申报值（显式值或缺省 RUN_DRAIN_MAX_SECONDS_DEFAULT）时输出含两个
        # 原始值与推导值的显式告警，杜绝静默夹回。shutdown≤0（快速停机申报）
        # 的部署其 planned 上界由 SIGKILL 等待回退值承接（310−10=300s）——
        # cap ≤ 申报值时同样告警：恰等边界下日后调大申报值即静默被夹，快速
        # 停机申报与 restart 排水窗的联动耦合必须显式可见。告警推导只读配置，
        # 任何异常不阻断加载（fail-open）。
        try:
            _rdm_declared = RUN_DRAIN_MAX_SECONDS_DEFAULT
            _rdm_raw = agents.get("run_drain_max_seconds")
            if (
                isinstance(_rdm_raw, (int, float))
                and not isinstance(_rdm_raw, bool)
                and math.isfinite(float(_rdm_raw))
                and float(_rdm_raw) >= 0
            ):
                _rdm_declared = float(_rdm_raw)
            _sd_eff = cls._effective_shutdown_drain_seconds(admin)
            _sigkill_wait = cls._planned_restart_sigkill_wait(_sd_eff)
            _cap = max(_sigkill_wait - PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS, 0.0)
            _effective = min(_rdm_declared, _cap)
            if _effective < _rdm_declared or (_sd_eff <= 0 and _cap <= _rdm_declared):
                _logger.warning(
                    "restart 排水窗被夹短（不阻断启动）："
                    "agents.run_drain_max_seconds 申报 %g，"
                    "admin.shutdown_drain_seconds %g，按 planned restart 收口"
                    "口径推导有效排水窗 %g（supervisor SIGKILL 等待 %g − 终止"
                    "收口余量 %ds）；排水窗超出推导值的部分会被 supervisor "
                    "SIGKILL 截断，如需更大排水窗请同调 admin.shutdown_drain_seconds",
                    _rdm_declared,
                    _sd_eff,
                    _effective,
                    _sigkill_wait,
                    PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS,
                )
        except Exception:  # noqa: BLE001 — 一致性告警绝不阻断配置加载
            pass

        # fix-provider-transient-backoff（D6）：瞬断治理五键防御式校验。极端非法
        # 值在 loads 阶段硬拒绝（raise ValueError；热更新校验失败即保留旧值）：
        # 数值键为 bool / 非数值 / 负数，schedule 为非 str 非 list——并非「仅打
        # ERROR 不拒绝加载」。数值合法域的宽松形态（整值浮点 30.0）与绕过本段
        # 校验的运行时直读，才由 get_transient_config / _normalize_transient_seconds
        # 归一或回退缺省（Migration Plan 回滚语义 = 配置键置空）作第二道防线。
        for field in (
            "transient_redispatch_delay_seconds",
            "transient_break_threshold",
            "transient_break_window_seconds",
            "transient_break_cooldown_seconds",
        ):
            if field in agents and agents[field] is not None:
                val = agents[field]
                if (
                    isinstance(val, bool)
                    or not isinstance(val, (int, float))
                    or (isinstance(val, float) and not math.isfinite(val))
                    or val < 0
                ):
                    raise ValueError(f"agents.{field} must be a non-negative number: {val!r}")
        if (
            "transient_backoff_schedule" in agents
            and agents["transient_backoff_schedule"] is not None
        ):
            schedule_val = agents["transient_backoff_schedule"]
            if not isinstance(schedule_val, str) and not isinstance(schedule_val, list):
                raise ValueError(
                    "agents.transient_backoff_schedule must be a comma-separated "
                    f"seconds string or list: {schedule_val!r}"
                )
            if isinstance(schedule_val, list):
                # 列表元素须为非空标量（code-review item 0bae22a66073）：旧版
                # 对 list 只查容器类型，[30, null] / [{}] / 嵌套 list 均放行，
                # 运行期 join 后逐元素 int() 解析必然整体回退缺省——配置看似
                # 合法加载、生效值被整条替换，加载阶段硬拒绝更早暴露。bool
                # （int 子类，str(True)="True" 解析必败）与非整值浮点（str
                # (30.5)="30.5" 解析必败；.nan/.inf 的 is_integer() 恒 False，
                # 一并拒绝）同本文件既有护栏排除；整值浮点（30.0）放行，由
                # normalize_transient_backoff_schedule 按 int 归一（code-review
                # item c50c760f64e3，与 _normalize_transient_seconds「整值浮点
                # 按整数接受」同口径），使加载期接受集与运行期解析集一致。
                for _idx, _el in enumerate(schedule_val):
                    if (
                        _el is None
                        or isinstance(_el, bool)
                        or not isinstance(_el, (str, int, float))
                        or (isinstance(_el, float) and not _el.is_integer())
                        or (isinstance(_el, str) and not _el.strip())
                    ):
                        raise ValueError(
                            "agents.transient_backoff_schedule list elements must "
                            f"be non-empty scalars (str/int/integer-valued float): "
                            f"{schedule_val!r}"
                        )
                    # str 元素补一道与运行期同口径的预检（code-review item
                    # 5f872daea086）：上方只要求非空，"abc"/"30.0" 等不可被
                    # int() 解析的串会合法通过加载，运行期
                    # normalize_transient_backoff_schedule 解析失败才把整条
                    # schedule 回退缺省——正是本段注释要靠加载期硬拒绝消除的
                    # 「看似合法加载、生效值被整条替换」形态。与 normalize 的
                    # 逐元素 int() 解析同口径：strip 后须解析为正整数，非法串
                    # 在加载/保存阶段即报错并指明下标。
                    if isinstance(_el, str):
                        try:
                            _seconds = int(_el.strip())
                        except ValueError:
                            _seconds = 0
                        # 超长整数预检（code-review item b138bd6630ad，与下方
                        # int 元素分支同口径）：400 位数字串解析为正整数后合法
                        # 通过加载，运行期 normalize_transient_backoff_schedule
                        # 把同一超长值原样写入生效秒序列——同一坏值因书写形态
                        # 不同两种命运，正是 int 元素分支注释声称已在 str 元素
                        # 上消除的形态在 str 路径的残留。报错句式沿用 int 分支。
                        if _seconds <= 0 or cls._exceeds_backoff_sleep_bound(
                            _seconds
                        ):
                            raise ValueError(
                                "agents.transient_backoff_schedule list elements "
                                "must be positive integers within sleep bound "
                                "(str elements parsed like the runtime "
                                f"normalizer): element #{_idx} {_el!r} in "
                                f"{schedule_val!r}"
                            )
                    # int 元素补同口径取值预检（code-review item e7a7ea6c30b7）：
                    # 负数 int（如 [-30, 60]）与超长整数（10**400 形态）此前
                    # 合法通过加载，运行期 normalize_transient_backoff_schedule
                    # 才把负数整条回退缺省（触发 _warn_backoff_schedule_fallback）
                    # 或把超长值原样归入生效秒序列——正是上方 str 元素预检
                    # （item 5f872daea086）消除的「看似合法加载、生效值被整条
                    # 替换」形态在 int 元素上的残留。按既有文案句式报错并指明
                    # 下标，使加载期拒绝集与运行期解析集一致。
                    if isinstance(_el, int) and (
                        _el <= 0 or cls._exceeds_backoff_sleep_bound(_el)
                    ):
                        raise ValueError(
                            "agents.transient_backoff_schedule list elements "
                            "must be positive integers within sleep bound "
                            "(int elements checked like the runtime "
                            f"normalizer): element #{_idx} {_el!r} in "
                            f"{schedule_val!r}"
                        )
                    # float 元素补同口径取值预检（code-review item
                    # e77db0aaf93d，与上方 str/int 元素分支同口径）：整值浮点
                    # （如 1e306）此前仅经 is_integer() 判定放行，运行期
                    # normalize_transient_backoff_schedule 按 int 归一后
                    # 天文数字直接进入生效秒序列；负数整值浮点（-30.0）则
                    # 在运行期把整条 schedule 回退缺省——正是上述分支已
                    # 消除的「看似合法加载、生效值被整条替换」形态在 float
                    # 元素上的残留。非整值浮点/.nan/.inf 已被上方 is_integer()
                    # 护栏拒绝，本分支只处理有限整值浮点。按既有文案句式
                    # 报错并指明下标。
                    if isinstance(_el, float) and (
                        _el <= 0 or cls._exceeds_backoff_sleep_bound(int(_el))
                    ):
                        raise ValueError(
                            "agents.transient_backoff_schedule list elements "
                            "must be positive integers within sleep bound "
                            "(float elements checked like the runtime "
                            f"normalizer): element #{_idx} {_el!r} in "
                            f"{schedule_val!r}"
                        )
            elif isinstance(schedule_val, str):
                # 裸字符串形态补与 list 内 str 元素同口径的逐段解析预检
                # （code-review item e587b1518432）：此前本形态只过容器类型
                # 检查，400 位数字串（"999…9,60"）合法通过加载，运行期
                # normalize_transient_backoff_schedule 只查解析值 <=0，超长
                # 值原样拼入生效秒序列，消费侧 time.sleep(backoff) 抛
                # OverflowError——正是上方 list 元素预检（item 5f872daea086 /
                # b138bd6630ad）已消除的「看似合法加载、生效值带毒」形态在
                # 字符串路径的残留。空段（"30,,60"）与纯空白串沿 normalize
                # 既有语义放行（空串 = 关闭原地退避）。
                for _part in schedule_val.split(","):
                    _part = _part.strip()
                    if not _part:
                        continue
                    try:
                        _seconds = int(_part)
                    except ValueError:
                        _seconds = 0
                    if _seconds <= 0 or cls._exceeds_backoff_sleep_bound(
                        _seconds
                    ):
                        raise ValueError(
                            "agents.transient_backoff_schedule must be "
                            "comma-separated positive integers within "
                            "sleep bound (string form parsed like the runtime "
                            f"normalizer): {schedule_val!r}"
                        )

        # Validate agent 段（add-dsh-session-title-archive 3.2）：仅当
        # agent.dsh_web_url 显式提供时进 get_dsh_web_url 校验（非法 URL
        # 启动校验硬报错——加载与 30s 热更新双路径都经此处，坏值不被静默
        # 放行到归档投递）；agent 段缺失/为空 = 全缺省，零校验零噪音。
        # 显式 null 由 get_dsh_web_url 内部按「键存在但值为 null」硬报错。
        if cls._segment_or_empty(config, "agent"):
            cls.get_dsh_web_url(config)

        # Validate project type — 仅当（严格路径 或 显式提供 type）时校验。
        # 段入口经 _segment_or_empty 归一（code-review item b72e37e34e3b）：
        # project 段与其他段不同——缺失（None/{}）是合法态（宽松路径由
        # resolve_config 以 {} 重建身份），缺失不告警；仅真值非 dict 的脏段
        # （如 project: [1]）ERROR 告警 + 按空段降级，与 schedule/agents/llm/
        # gates/admin 段口径一致。降级后的空段在严格路径必然缺 type → 照常
        # raise，docstring「require_project=True 时 project.type 必须有效」
        # 不再被脏段静默绕过。
        project = cls._segment_or_empty(config, "project")
        if require_project or "type" in project:
            ptype = project.get("type", "")
            if ptype not in cls.VALID_PROJECT_TYPES:
                raise ValueError(f"project.type must be one of {cls.VALID_PROJECT_TYPES}: {ptype}")

        # Validate llm.providers (optional — absence means empty registry)；
        # 段入口经 _segment_or_empty 归一（code-review item c382e6a9ea84），
        # 真值非 dict 段（如 llm: 3）按空段降级，不进 _validate_llm 崩溃。
        llm = cls._segment_or_empty(config, "llm")
        if llm:
            cls._validate_llm(llm)

        # Validate agents.models (optional — absence means no assignments)。
        # models 显式提供（非 None）即进校验：非 dict 段由 _validate_agent_models
        # 内部按"忽略该段 + 告警"降级（improve-hot-reload-robustness D2）。
        # agents 段复用上方已取局部变量，不重复取段（code-review item
        # ea7c504c6ed9）：脏段同一轮校验只告警一次。
        if "models" in agents and agents["models"] is not None:
            cls._validate_agent_models(agents["models"], llm)

        # Validate gates.approve_mode (optional — defaults to manual)；
        # 段入口经 _segment_or_empty 归一（code-review item c382e6a9ea84），
        # 真值非 dict 段按空段降级，避免脏段以 AttributeError 崩溃校验路径。
        gates = cls._segment_or_empty(config, "gates")
        if "approve_mode" in gates and gates["approve_mode"] is not None:
            mode = gates["approve_mode"]
            if mode not in cls.VALID_APPROVE_MODES:
                raise ValueError(
                    f"gates.approve_mode must be one of {cls.VALID_APPROVE_MODES}: {mode}"
                )

        # Validate gates.promote_mode (optional — defaults to auto)
        if "promote_mode" in gates and gates["promote_mode"] is not None:
            mode = gates["promote_mode"]
            if mode not in cls.VALID_PROMOTE_MODES:
                raise ValueError(
                    f"gates.promote_mode must be one of {cls.VALID_PROMOTE_MODES}: {mode}"
                )

        # Validate general.locale (optional — defaults to zh; add-framework-i18n-zh-en
        # 4.2)：值域白名单 zh/en，用户级/项目级作用域沿用既有深合并机制，无需
        # 在此额外登记；白名单外值加载期报错（对齐 approve_mode 枚举键口径）。
        general = cls._segment_or_empty(config, "general")
        if "locale" in general and general["locale"] is not None:
            locale = general["locale"]
            if locale not in cls.VALID_LOCALES:
                raise ValueError(
                    f"general.locale must be one of {cls.VALID_LOCALES}: {locale}"
                )

        # Validate gates.spec_review_mode (optional — defaults to auto)
        if "spec_review_mode" in gates and gates["spec_review_mode"] is not None:
            mode = gates["spec_review_mode"]
            if mode not in cls.VALID_SPEC_REVIEW_MODES:
                raise ValueError(
                    f"gates.spec_review_mode must be one of {cls.VALID_SPEC_REVIEW_MODES}: {mode}"
                )

        # Validate gates.start_after_scope (optional — defaults to dispatch)
        if "start_after_scope" in gates and gates["start_after_scope"] is not None:
            scope = gates["start_after_scope"]
            if scope not in cls.VALID_START_AFTER_SCOPES:
                raise ValueError(
                    f"gates.start_after_scope must be one of {cls.VALID_START_AFTER_SCOPES}: {scope}"
                )

        # D5：timeout_supervision.absolute_max_seconds 一致性校验，启动/热更新时
        # 执行：默认自动对齐（内存抬升 + daemon 持久化），显式关闭 auto_align 时
        # fail-fast（启动/加载失败；热更新拒绝新配置保留旧值）。口径取全部署最大
        # 可达下限（supervision_config_floor），详见 _check_supervision_consistency。
        cls._check_supervision_consistency(config)

        # Validate admin.* (optional — 缺省使用默认值，见 get_admin_config)；
        # 段入口同样经 _segment_or_empty 归一（code-review item 06352a414cf4），
        # 此处复用上方已取的 admin 局部变量（code-review item ea7c504c6ed9）。
        # 显式 null 按缺省跳过（code-review item 4095bc890806）：与同段
        # self_review 等布尔键的 `is not None` 短路及 get_admin_config 读取器
        # （null 当非 bool 回退缺省 True）同口径，null 不再硬拒绝整份配置。
        if (
            "enabled" in admin
            and admin["enabled"] is not None
            and not isinstance(admin["enabled"], bool)
        ):
            raise ValueError(f"admin.enabled must be a boolean: {admin['enabled']}")
        for field in (
            "interval_minutes",
            "escalation_cooldown_minutes",
            "orphaned_state_threshold_minutes",
        ):
            if field in admin and admin[field] is not None:
                val = admin[field]
                # bool 须排除（code-review item b8822ad7bae7）：Python 里
                # bool 是 int 子类，不排除时 admin.interval_minutes: true 通过
                # 校验并被 get_admin_config 转成 float(True)=1.0——巡检间隔
                # 静默缩到 1 分钟。与下方 stuck_silence_minutes/workers/
                # shutdown_drain_seconds 护栏同型。
                if (
                    not isinstance(val, (int, float))
                    or isinstance(val, bool)
                    or (isinstance(val, float) and not math.isfinite(val))
                    or val <= 0
                ):
                    raise ValueError(f"admin.{field} must be positive: {val}")
        # stuck-signal-hygiene D4：stuck 处置后静默期——非负护栏（0 = 不静默），
        # 与 escalation_cooldown_minutes 同型（负数/非法类型拒绝）。
        if "stuck_silence_minutes" in admin and admin["stuck_silence_minutes"] is not None:
            _ssm = admin["stuck_silence_minutes"]
            if (
                not isinstance(_ssm, (int, float))
                or isinstance(_ssm, bool)
                or (isinstance(_ssm, float) and not math.isfinite(_ssm))
                or _ssm < 0
            ):
                raise ValueError(
                    f"admin.stuck_silence_minutes must be a non-negative number: {_ssm}"
                )
        # fix-admin-run-blocks-mainloop D6：后台 worker 池大小；0 表示不启用后台池
        # （回退主循环内同步执行）。负数与非法类型拒绝。
        if "workers" in admin and admin["workers"] is not None:
            workers = admin["workers"]
            # 整值浮点就地 int() 归一放行（code-review item 4d60068a423f，同上方
            # agents.max_concurrent/max_retries/max_turns 口径）：YAML
            # ``admin.workers: 4.0`` 此前被严格 int 硬拒、整份配置加载/热更新失败
            # 旧值锁死，而读取侧（fenixd.py get_finite_number → int(4.0)）本就能
            # 兜住整值浮点，加载侧硬拒并非必要的唯一防线；is_integer() 对
            # .nan/.inf 恒 False，非有限浮点同落入下方硬拒分支。0.0 → 0 语义不变
            # （0 = 不启用后台池）。
            if isinstance(workers, float) and workers.is_integer() and workers >= 0:
                workers = int(workers)
                admin["workers"] = workers
            if not isinstance(workers, int) or isinstance(workers, bool) or workers < 0:
                raise ValueError(f"admin.workers must be a non-negative integer: {workers}")
        # interrupt-recovery-preserve D1：规划性重启排水窗口；0 = 不排水、保持现行
        # 快速停机。负数/非法类型拒绝（读取方 _validated_drain 另有回退兜底）。
        if "shutdown_drain_seconds" in admin and admin["shutdown_drain_seconds"] is not None:
            drain = admin["shutdown_drain_seconds"]
            # 超长整数预检（code-review item 1f6ab3be81a9，同族先例
            # 5484fe2ee8e0 / 0de376d7e888）：10**400 形态 int 穿透上方类型/
            # 有限浮点/非负守卫后合法通过加载，get_admin_config 经
            # _num(conv=int) 原样放行（int() 不抛 OverflowError），下游
            # fenixd.py 停机基线读取 float(raw) 只捕 (TypeError, ValueError)
            # 会击穿——与 run_timeout_seconds / cooldown_minutes 等秒级键的
            # 读取层溢出防御同口径，加载期即拒绝。
            if (
                not isinstance(drain, (int, float))
                or isinstance(drain, bool)
                or (isinstance(drain, float) and not math.isfinite(drain))
                or drain < 0
                or cls._int_exceeds_float_range(drain)
            ):
                raise ValueError(
                    f"admin.shutdown_drain_seconds must be a non-negative number "
                    f"within float range: {drain}"
                )
        # add-bug-repair-mode-config：admin.bug_repair_mode 护栏。允许缺省
        # （None/未配置 → 消费方缺省 inplace）或字符串枚举 inplace/derive；
        # 非法取值（非字符串或非枚举值）直接拒绝，报错风格与既有 admin 护栏一致。
        if "bug_repair_mode" in admin and admin["bug_repair_mode"] is not None:
            brm = admin["bug_repair_mode"]
            if brm not in VALID_BUG_REPAIR_MODES:
                raise ValueError(
                    f"admin.bug_repair_mode must be one of "
                    f"{list(VALID_BUG_REPAIR_MODES)}: {brm!r}"
                )

        # add-daily-self-review：admin.self_review 段护栏。
        # enabled/read_todo/todo_head_restore 须为布尔（非布尔直接拒绝）；run_at 须合法 HH:MM、
        # 非法值打 ERROR 并回退缺省（不阻塞加载，硬语义由 get_self_review_config
        # 的生效值兜底）。enabled 缺省 false（纯增量零行为变化）。
        # 整段非 dict（列表/标量）与 self_evolution / stale_code_selfheal 同口径
        # （code-review item 48753a3159b2）：只记 ERROR 按空段降级，不中断加载与
        # 热更新——读取器 get_self_review_config 对非 dict 段本就按空段兜底。
        sr = admin.get("self_review") if isinstance(admin, dict) else None
        if sr is not None and not isinstance(sr, dict):
            # 进程级一次性去重（code-review item a84b10635fb2，同
            # _SEGMENT_DIRTY_WARNED 范式，见 _VALIDATE_SOFT_WARNED 定义处）。
            dedup_key = ("admin.self_review", type(sr).__name__)
            if dedup_key not in _VALIDATE_SOFT_WARNED:
                _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                _logger.error(
                    "admin.self_review 段非法（应为对象）：%s，按空段降级"
                    "（enabled 缺省 false）；其余配置照常生效",
                    type(sr).__name__,
                )
        elif isinstance(sr, dict):
            for field in ("enabled", "read_todo", "todo_head_restore"):
                if field in sr and sr[field] is not None and not isinstance(sr[field], bool):
                    raise ValueError(f"admin.self_review.{field} must be a boolean: {sr[field]}")
            if "run_at" in sr and sr["run_at"] is not None:
                cls._validated_run_at(sr["run_at"])  # 非法值仅 ERROR+回退，不抛错

        # add-spec-archive D5：archive.auto_threshold —— 自动归档阈值。
        # 非负整数（0 = 禁用）；非法值记日志并按默认 50 兜底（宽松校验，
        # 不因坏一个值阻断整个配置热更新/加载）。用户级与项目级均可设置，
        # 项目级经深合并优先。
        # 段入口经 _segment_or_empty 归一（code-review item c382e6a9ea84）：
        # 真值非 dict 段按空段降级，不中断加载与热更新。
        archive = cls._segment_or_empty(config, "archive")
        if "auto_threshold" in archive and archive["auto_threshold"] is not None:
            at = archive["auto_threshold"]
            # 整值浮点按整数接受（code-review item 7872568086fb，对齐读取器
            # effective_auto_archive_threshold 经 _normalize_int_value 的现行
            # 口径，item c7154d400156）：60 == 60.0 运行期静默接受，加载期
            # 同样接受，不再对合法配置误报「回落默认 50」；NaN/inf 的
            # is_integer() 恒为 False 自然拒绝；bool、负数、非整值浮点与
            # 非数值仍判非法回落。
            if (
                isinstance(at, bool)
                or not isinstance(at, (int, float))
                or (isinstance(at, float) and not at.is_integer())
                or at < 0
            ):
                # 进程级一次性去重（code-review item a84b10635fb2）。
                dedup_key = ("archive.auto_threshold", type(at).__name__)
                if dedup_key not in _VALIDATE_SOFT_WARNED:
                    _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                    _logger.error(
                        "archive.auto_threshold 非法（应为非负整数，0=禁用）：%r，" "回落默认 50",
                        at,
                    )

        # add-knowledge-atlas（task 1.1）：knowledge 段护栏（软校验）。与
        # archive.auto_threshold 同型：键存在但类型非法时不进硬失败路径——只记
        # ERROR，生效值由 get_knowledge_config 按回退规则兜底（回退 true）。
        # 保证 30s 热更新路径不会因该节被中断。
        knowledge = cls._segment_or_empty(config, "knowledge")
        if (
            "enabled" in knowledge
            and knowledge["enabled"] is not None
            and not isinstance(knowledge["enabled"], bool)
        ):
            # 进程级一次性去重（code-review item a84b10635fb2）。
            dedup_key = ("knowledge.enabled", type(knowledge["enabled"]).__name__)
            if dedup_key not in _VALIDATE_SOFT_WARNED:
                _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                _logger.error(
                    "knowledge.enabled 非法（应为布尔）：%r，回退缺省 true",
                    knowledge["enabled"],
                )

        # add-framework-self-evolution：self_evolution 段护栏（软校验）。
        # 与 stale_code_selfheal 的处理方式一致：节/键存在但类型非法时不进入硬
        # 失败路径——只记 ERROR，生效值由 get_self_evolution_config 按 1.1 的
        # 回退规则兜底。保证 30s 热更新路径（resolve_config_into）不会因该节
        # 被中断（用户级全局键，项目级写入由 dashboard 前置校验拒绝）。
        se = config.get("self_evolution")
        if se is not None and not isinstance(se, dict):
            # 进程级一次性去重（code-review item a84b10635fb2）。
            dedup_key = ("self_evolution", type(se).__name__)
            if dedup_key not in _VALIDATE_SOFT_WARNED:
                _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                _logger.error(
                    "self_evolution 段非法（应为对象）：%r，按缺省值生效",
                    type(se).__name__,
                )
        elif isinstance(se, dict):
            if (
                "auto_accept" in se
                and se["auto_accept"] is not None
                and not isinstance(se["auto_accept"], bool)
            ):
                # 进程级一次性去重（code-review item a84b10635fb2）。
                dedup_key = ("self_evolution.auto_accept", type(se["auto_accept"]).__name__)
                if dedup_key not in _VALIDATE_SOFT_WARNED:
                    _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                    _logger.error(
                        "self_evolution.auto_accept 非法（应为布尔）：%r，" "回退缺省 %s",
                        se["auto_accept"],
                        SELF_EVOLUTION_AUTO_ACCEPT_DEFAULT,
                    )
            if "max_items_per_run" in se and se["max_items_per_run"] is not None:
                mip = se["max_items_per_run"]
                if (
                    isinstance(mip, bool)
                    or not isinstance(mip, int)
                    or mip < 1
                    or mip > SELF_EVOLUTION_MAX_ITEMS_UPPER
                ):
                    # 进程级一次性去重（code-review item a84b10635fb2）。
                    dedup_key = ("self_evolution.max_items_per_run", type(mip).__name__)
                    if dedup_key not in _VALIDATE_SOFT_WARNED:
                        _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                        _logger.error(
                            "self_evolution.max_items_per_run 非法（应为 1..%s 整数）："
                            "%r，回退缺省 %s",
                            SELF_EVOLUTION_MAX_ITEMS_UPPER,
                            mip,
                            SELF_EVOLUTION_MAX_ITEMS_DEFAULT,
                        )
            # spec_run_at 合法域 = None（立即执行）或 "HH:mm"；其余回退 None
            if "spec_run_at" in se and se["spec_run_at"] is not None:
                sra = se["spec_run_at"]
                if not (isinstance(sra, str) and _HHMM_RE.match(sra)):
                    # 进程级一次性去重（code-review item a84b10635fb2）。
                    dedup_key = ("self_evolution.spec_run_at", type(sra).__name__)
                    if dedup_key not in _VALIDATE_SOFT_WARNED:
                        _dedup_warn_add(_VALIDATE_SOFT_WARNED, dedup_key)
                        _logger.error(
                            "self_evolution.spec_run_at 非法（应为 null 或 HH:mm，"
                            "如 02:00）：%r，回退缺省（立项后立即执行）",
                            sra,
                        )

    @classmethod
    def _validate_provider_billing(cls, providers) -> None:
        """校验 llm.providers[i].billing 子对象（improve-provider-billing-config）。

        Dashboard 保存校验与 load-time 防呆共用同一实现（规则一致，风格与既有
        env 校验并列——非法直接 raise ValueError，不静默忽略）。规则：
        - billing 提供时必须为对象；
        - enabled 提供时为布尔（None 缺省视为关闭，不报错）；
        - prices 提供时必须为列表；每行 model 非空字符串、4 项单价为非负有限数值
          （bool 除外，NaN/inf 拒绝）、行 model 在同一卡片内不重复；
        错误信息含违规行路径（providers[i].billing.prices[j].字段）。
        """
        _price_fields = (
            "input_per_million",
            "output_per_million",
            "cache_read_per_million",
            "cache_creation_per_million",
        )
        for p_idx, provider in enumerate(providers):
            if not isinstance(provider, dict):
                continue
            billing = provider.get("billing")
            if billing is None:
                continue
            if not isinstance(billing, dict):
                raise ValueError(
                    f"llm.providers[{p_idx}].billing must be an object, "
                    f"got: {type(billing).__name__}"
                )
            if (
                "enabled" in billing
                and billing["enabled"] is not None
                and not isinstance(billing["enabled"], bool)
            ):
                raise ValueError(
                    f"llm.providers[{p_idx}].billing.enabled must be a boolean: "
                    f"{billing['enabled']!r}"
                )
            prices = billing.get("prices")
            if prices is not None and not isinstance(prices, list):
                raise ValueError(f"llm.providers[{p_idx}].billing.prices must be a list")
            seen: set = set()
            for r_idx, row in enumerate(prices or []):
                if not isinstance(row, dict):
                    raise ValueError(
                        f"llm.providers[{p_idx}].billing.prices[{r_idx}] must be an object"
                    )
                _prefix = f"llm.providers[{p_idx}].billing.prices[{r_idx}]"
                errs = []
                model = row.get("model")
                if not isinstance(model, str) or not model.strip():
                    errs.append(f"{_prefix}.model 必须为非空字符串")
                if model is not None and isinstance(model, str) and model.strip():
                    _key = model.strip()
                    if _key in seen:
                        errs.append(f"{_prefix} 卡片内 model 重复: {model}")
                    seen.add(_key)
                for _f in _price_fields:
                    v = row.get(_f)
                    if (
                        isinstance(v, bool)
                        or not isinstance(v, (int, float))
                        or (isinstance(v, float) and not math.isfinite(v))
                        or v < 0
                        # YAML 任意精度整数（10**400 形态）是 int、非 bool、
                        # >0，穿透上方全部守卫后在计价消费点 float(price) 抛
                        # OverflowError（code-review item 8135d69a9433，同
                        # _int_exceeds_float_range 防御族 5484fe2ee8e0 /
                        # e7a7ea6c30b7 口径）——加载/保存校验即拒。
                        or cls._int_exceeds_float_range(v)
                    ):
                        errs.append(
                            f"{_prefix}.{_f} 必须为非负有限数值"
                            f"（不超出 float 表示范围）: {v!r}"
                        )
                if errs:
                    raise ValueError("billing 校验失败: " + "; ".join(errs))

    @classmethod
    def _validate_llm(cls, llm: Dict[str, Any]):
        providers = llm.get("providers")
        if providers is None:
            return
        if not isinstance(providers, list):
            raise ValueError(f"llm.providers must be a list, got: {type(providers).__name__}")

        seen_names = set()
        for idx, provider in enumerate(providers):
            if not isinstance(provider, dict):
                raise ValueError(f"llm.providers[{idx}] must be a dict")
            name = provider.get("name")
            baseurl = provider.get("baseurl")
            apikey = provider.get("apikey")
            if not name or not isinstance(name, str):
                raise ValueError(f"llm.providers[{idx}].name must be a non-empty string")
            if not baseurl or not isinstance(baseurl, str):
                raise ValueError(f"llm.providers[{idx}].baseurl must be a non-empty string")
            if not apikey or not isinstance(apikey, str):
                raise ValueError(f"llm.providers[{idx}].apikey must be a non-empty string")
            # 可选的自定义环境变量字典（运行时注入子进程，如 CLAUDE_CODE_MAX_CONTEXT_TOKENS）
            env = provider.get("env")
            if env is not None:
                if not isinstance(env, dict):
                    raise ValueError(
                        f"llm.providers[{idx}].env must be a dict, got: {type(env).__name__}"
                    )
                for k, v in env.items():
                    if not isinstance(k, str) or not isinstance(v, str):
                        # 只回显键名与值类型，不回显值本身（env 常承载 token/密钥，
                        # 对齐上方 apikey 校验的脱敏口径）
                        raise ValueError(
                            f"llm.providers[{idx}].env keys/values must be strings: "
                            f"key {k!r} (value type: {type(v).__name__})"
                        )
            if name in seen_names:
                raise ValueError(f"llm.providers[{idx}].name must be unique: duplicate '{name}'")
            seen_names.add(name)

        # improve-provider-billing-config（task 2.2）：billing 子对象校验（手工编辑
        # config.yaml 防呆，与 env 校验并列——非法直接拒绝加载，不回退老配置）。
        cls._validate_provider_billing(providers)

    @classmethod
    def _normalize_provider_chain(cls, raw_provider: Any) -> List[Tuple[str, Optional[str]]]:
        """把 `agents.models.<role>.provider` 统一规范化为 `(provider_name, element_model|None)` 列表。

        design D1：链元素支持 `str | {provider: str, model?: str}` 对象两种形态，
        也允许 str / 对象在 list 中混合（如 `[{provider: a, model: m1}, b]`）。
        解析矩阵：
        - str：单元素链，element_model=None（回退角色级 / provider 条目 model）
        - list[str]：按序候选链，每元素 element_model=None
        - list[{provider, model?}]：对象元素，element_model=该对象 model（缺省 None）
        - 混合：上述任意组合
        非法形态（元素非 str 且非 dict、对象缺 provider 键、model 非字符串）抛 ValueError，
        由 _validate_agent_models / get_agent_model_assignment 决定阻塞与否。
        空串元素与空 list 被过滤（返回空链），调用方据"空链"语义处理。
        """
        if isinstance(raw_provider, str):
            chain_raw = [raw_provider] if raw_provider else []
        elif isinstance(raw_provider, list):
            chain_raw = raw_provider
        else:
            raise ValueError("must be a string or list of strings/objects")

        elements: List[Tuple[str, Optional[str]]] = []
        for idx, el in enumerate(chain_raw):
            if isinstance(el, str):
                if el:
                    elements.append((el, None))
            elif isinstance(el, dict):
                name = el.get("provider")
                if not isinstance(name, str) or not name:
                    raise ValueError(f"chain element [{idx}] missing non-empty 'provider' name")
                m = el.get("model")
                if m is not None and not isinstance(m, str):
                    raise ValueError(f"chain element [{idx}].model must be a string")
                elements.append((name, m if (isinstance(m, str) and m) else None))
            else:
                raise ValueError(f"chain element [{idx}] must be a string or object")
        return elements

    @classmethod
    def _resolve_element_model(
        cls,
        element_model: Optional[str],
        role_model: Optional[str],
        provider_entry: Optional[Dict[str, Any]],
    ) -> Optional[str]:
        """按 design D1 解析顺序确定元素最终使用的模型名：元素自带 > 角色级 > provider 条目。

        三者皆空返回 None（该元素运行期被跳过并打 ERROR）。
        """
        if element_model and isinstance(element_model, str):
            return element_model
        if role_model and isinstance(role_model, str):
            return role_model
        if isinstance(provider_entry, dict):
            pe = provider_entry.get("model")
            if pe and isinstance(pe, str):
                return pe
        return None

    @classmethod
    def _warn_unknown_agent_model_key(cls, agent_type: str) -> bool:
        """未知 agent 类型键逐键降级告警（每进程生命周期对同一键只报一次）。

        improve-hot-reload-robustness D1/D3：未知键不整段拒绝——跳过该校键校验、
        键保留在有效配置中（跳过校验 ≠ 剔除数据）。告警文案内嵌重启处方
        （touch .fenix/restart_request）。热重载失败快照不更新的 30s 重试风暴下，
        同一键只报一次，后续轮次静默跳过。

        Returns: True 表示本次为首次告警；False 表示此前已告警过、本轮静默。
        """
        if agent_type in _UNKNOWN_AGENT_MODEL_KEYS_WARNED:
            return False
        _dedup_warn_add(_UNKNOWN_AGENT_MODEL_KEYS_WARNED, agent_type)
        _logger.error(
            "agents.models 含未知 agent 类型键 %r（本进程已知类型: %s）——已跳过"
            "该键校验、键保留在有效配置中。若该角色是新增派发角色，请重启 daemon "
            "使新白名单生效（touch .fenix/restart_request）",
            agent_type,
            sorted(cls.KNOWN_AGENT_TYPES),
        )
        return True

    @classmethod
    def _validate_agent_models(cls, models: Dict[str, Any], llm: Dict[str, Any]):
        """校验 agents.models 段。分类线（improve-hot-reload-robustness D2）：

        - 键集不匹配（代码演进产物，如新角色未被本进程白名单收录）→ 逐键降级：
          跳过该校键校验 + ERROR 告警（含重启处方），键保留在有效配置中；
        - 值/类型非法（配置真坏，如已知键的 provider 链形态错误）→ 维持 raise
          整段拒绝，旧配置原子保留；
        - 本段整段非 dict → 忽略该段 + ERROR 告警（无法逐键时按段跳，对齐
          _load_optional_yaml 哲学），其余段照常校验应用。
        """
        if not isinstance(models, dict):
            # 进程级 (键路径, 脏值类型) 一次性去重（code-review item 3b309e745aa4，
            # 同 _SEGMENT_DIRTY_WARNED 范式，复用同集合——本分支即「整段非 dict
            # 降级」语义的嵌套段形态）：resolve_config 每 30s 热更新全量重跑
            # _validate → 本函数，坏配置（如 agents.models: [1]）在场时该 ERROR
            # 逐周期重复打印、稀释文案内「请修正后重启」处方可见性；去重只作用于
            # 日志，忽略该段的降级行为不变（同函数未知键告警 _warn_unknown_agent_
            # model_key 已先行去重，唯此分支漏配）。
            dedup_key = ("agents.models", type(models).__name__)
            if dedup_key not in _SEGMENT_DIRTY_WARNED:
                _dedup_warn_add(_SEGMENT_DIRTY_WARNED, dedup_key)
                _logger.error(
                    "agents.models 整段非 dict（%s），该段已忽略、不参与校验；其余配置"
                    "照常应用（如需生效请修正后重启：touch .fenix/restart_request）",
                    type(models).__name__,
                )
            return

        provider_names = set()
        providers = (llm or {}).get("providers") or []
        by_name: Dict[str, Any] = {}
        for p in providers:
            # name 须为非空字符串（与 _validate_llm 口径一致）：旁路脏值 name 为
            # list/dict 时不可哈希，set/dict 键赋值抛 TypeError（code-review item
            # d7b53d99d782）；链元素名恒为 str，跳过不产生判定偏差。
            if (
                isinstance(p, dict)
                and isinstance(p.get("name"), str)
                and p.get("name")
            ):
                provider_names.add(p["name"])
                by_name[p["name"]] = p

        for agent_type, assignment in models.items():
            if agent_type not in cls.KNOWN_AGENT_TYPES:
                cls._warn_unknown_agent_model_key(agent_type)
                continue
            if not isinstance(assignment, dict):
                raise ValueError(f"agents.models.{agent_type} must be a dict")
            raw_provider = assignment.get("provider")
            role_model = assignment.get("model")
            # design D2：角色级 model 不再要求非空，语义降为「全链缺省」；
            # 仅当显式提供且非字符串时报错（bool/数字等非法类型）。
            if role_model is not None and not isinstance(role_model, str):
                raise ValueError(f"agents.models.{agent_type}.model must be a string if provided")
            # design D1：provider 支持 str | list[str|{{provider,model?}}]，规范化为
            # (provider_name, element_model) 二元组列表；形态非法直接拒绝。
            try:
                chain = cls._normalize_provider_chain(raw_provider)
            except ValueError as e:
                raise ValueError(f"agents.models.{agent_type}.provider {e}")
            if not chain:
                raise ValueError(
                    f"agents.models.{agent_type}.provider must be a non-empty string or list"
                )
            # add-provider-failover：未知 provider 名只打 ERROR 不阻塞加载（design D3：
            # 沿用热更新哲学，运行期该链元素被跳过）。不再抛 ValueError，否则坏一个名字
            # 就整 daemon 起不来。
            # add-provider-validation-alert-governance 1.2：「已跳过，不阻塞加载」
            # 静默语义退役——错误文案升级为可循迹的失效说明（部分未注册=未知元素
            # 跳过；全部未注册=该角色链判定分配失效，不回落默认网关），并附相似名
            # 建议（design D2，公共单源 describe_provider_ref_fix_hint）；major
            # 配置告警由 _report_provider_ref_alerts（resolve_config 尾部）按指纹
            # 发射，本处只管日志层去重。
            unknown = [n for (n, _m) in chain if n not in provider_names]
            for unknown_name in unknown:
                # 进程级一次性去重（code-review item eec7502eb329）：热更新逐周期
                # 重跑本校验，同一 (agent_type, provider) 坏点只在首次告警。
                if (agent_type, unknown_name) in _UNKNOWN_PROVIDER_REF_WARNED:
                    continue
                _dedup_warn_add(_UNKNOWN_PROVIDER_REF_WARNED, (agent_type, unknown_name))
                _logger.error(
                    "agents.models.%s.provider 引用了未注册的 provider（该元素运行期跳过，"
                    "不阻塞加载；全部链条目未注册时该角色链判定为分配失效——派发按模型链"
                    "不可用归因，不回落默认网关）: %s；%s",
                    agent_type,
                    unknown_name,
                    cls.describe_provider_ref_fix_hint(unknown_name, sorted(provider_names)),
                )
            # design D1/D2：逐元素可解析性检查（替换原"角色级 model 必须非空"）。
            # 元素自带 / 角色级 / provider 条目 model 三者皆空 → ERROR 指明元素下标（不阻塞）。
            for idx, (name, element_model) in enumerate(chain):
                if name not in by_name:
                    continue  # 未知 provider 已打过 ERROR，跳过其模型解析
                resolved = cls._resolve_element_model(element_model, role_model, by_name[name])
                if not resolved:
                    # 进程级一次性去重（code-review item eec7502eb329）：同上，
                    # 同一 (agent_type, provider, 元素下标) 坏点只在首次告警。
                    dedup_key = (agent_type, name, idx)
                    if dedup_key in _UNRESOLVED_CHAIN_MODEL_WARNED:
                        continue
                    _dedup_warn_add(_UNRESOLVED_CHAIN_MODEL_WARNED, dedup_key)
                    _logger.error(
                        "agents.models.%s.provider[%d] 无法解析出模型名（元素/model、角色级 "
                        "model、provider 条目 model 均为空），运行期将跳过该元素",
                        agent_type,
                        idx,
                    )

    @classmethod
    def get_agent_model_assignment(
        cls, config: Dict[str, Any], agent_type: str
    ) -> Optional[List[Tuple[Dict[str, Any], str]]]:
        """Return the candidate provider chain for the given agent_type.

        add-provider-failover：返回**按序候选链**——`list[(provider_dict, model)]`，
        链首项为首选；`agents.models.<role>.provider` 为 `str` 时解析为单元素链，与变更前
        逐字段一致。返回 `None` 表示该角色未分配 provider（走默认网关）。

        链条目仅引用 provider 名；未知名字在 `_validate_agent_models` 已打 ERROR，此处
        直接跳过（运行期安全降级）。整条链都被跳过/不存在时返回 `None`。

        模型 解析（design D1 / spec chain-model-mapping「元素级模型」）：
        每个元素独立解析模型名，解析顺序 元素自带 model > 角色级 model > 该 provider 项
        自身的 model 字段（三者皆空则该元素被跳过）。角色级 `model` 不再强制非空，语义
        为全链缺省。
        """
        agents = cls._segment_or_empty(config, "agents")
        models = agents.get("models") or {}
        if not isinstance(models, dict):
            return None
        assignment = models.get(agent_type)
        if not isinstance(assignment, dict):
            return None

        raw_provider = assignment.get("provider")
        role_model = assignment.get("model")
        # design D1：规范化为 (provider_name, element_model) 二元组链。
        # 形态非法（校验阶段已拦截，运行期兜底）返回 None 走默认网关。
        try:
            chain = cls._normalize_provider_chain(raw_provider)
        except ValueError:
            return None
        if not chain:
            return None

        # 段入口经 _segment_or_empty 归一（code-review item f3a0f8e121c8）：
        # llm 段真值非 dict 时不再 AttributeError，按空段降级、链解析返回 None 走默认网关。
        llm = cls._segment_or_empty(config, "llm")
        providers = llm.get("providers") or []
        # name 守卫经 _registry_by_name 单源（code-review item f3bac8926265）：
        # 旁路脏 name 不可哈希时 dict 键赋值抛 TypeError 会击穿派发热路径
        # 的模型链解析，非法条目跳过。
        by_name = cls._registry_by_name(providers)

        result: List[Tuple[Dict[str, Any], str]] = []
        for name, element_model in chain:
            provider = by_name.get(name)
            if provider is None:
                # 未知名字已在校验阶段打 ERROR，运行期跳过该元素
                continue
            # 元素级模型解析：元素自带 > 角色级 > provider 条目 model（design D1）
            model = cls._resolve_element_model(element_model, role_model, provider)
            if not model:
                # 三者皆空：校验阶段已打 ERROR 指明下标，运行期跳过该元素
                continue
            result.append((provider, model))
        return result if result else None

    @classmethod
    def get_agent_chain_resolution(cls, config: Dict[str, Any], agent_type: str) -> Dict[str, Any]:
        """每角色模型链解析结果（add-provider-validation-alert-governance D3 判定单源）。

        「无分配」与「分配失效」划界的唯一判定实现，runner 侧消费本结果、禁另立
        口径（design D3）：

        - ``{"status": "unassigned", "chain": [], "raw_provider": None}``——角色无
          ``models`` 条目（或 ``provider`` 键缺席/空）：合法回落形态，走
          harness-default-fallback 既有语义（对称回落 + 一次性 WARN）。
        - ``{"status": "invalid", "chain": [], "raw_provider": <原始条目>,
          "invalid_reason": <str>}``——角色**有** provider 条目但经校验后链为空
          （全部条目引用未注册 provider，或链形态非法）：分配失效态，MUST NOT 静默
          回落；派发按 ``[model-chain-unavailable]`` 既有语义归因。
        - ``{"status": "ok", "chain": [(provider_dict, model), ...]}``——有效链
          （与 ``get_agent_model_assignment`` 返回一致）；部分条目未注册时未知元素
          照旧跳过（既有运行期语义保留）。
        """
        agents = cls._segment_or_empty(config, "agents")
        models = agents.get("models") or {}
        if not isinstance(models, dict):
            return {"status": "unassigned", "chain": [], "raw_provider": None}
        assignment = models.get(agent_type)
        if not isinstance(assignment, dict):
            return {"status": "unassigned", "chain": [], "raw_provider": None}
        raw_provider = assignment.get("provider")
        if raw_provider is None or raw_provider == "":
            return {"status": "unassigned", "chain": [], "raw_provider": None}
        try:
            chain = cls._normalize_provider_chain(raw_provider)
        except ValueError as e:
            return {
                "status": "invalid",
                "chain": [],
                "raw_provider": raw_provider,
                "invalid_reason": f"链形态非法: {e}",
            }
        if not chain:
            return {"status": "unassigned", "chain": [], "raw_provider": None}
        providers = cls._segment_or_empty(config, "llm").get("providers") or []
        provider_names = {
            # name 须为非空字符串（与 _validate_llm 口径一致）：旁路脏值 name 为
            # list/dict 时不可哈希，集合构建抛 TypeError（code-review item
            # d7b53d99d782）；链元素名恒为 str，跳过不产生判定偏差。
            p.get("name")
            for p in providers
            if isinstance(p, dict) and isinstance(p.get("name"), str) and p.get("name")
        }
        unknown = [n for (n, _m) in chain if n not in provider_names]
        if unknown and len(unknown) == len(chain):
            return {
                "status": "invalid",
                "chain": [],
                "raw_provider": raw_provider,
                "invalid_reason": (
                    f"全部链条目引用未注册 provider: {', '.join(sorted(set(unknown)))}"
                ),
            }
        resolved_chain = cls.get_agent_model_assignment(config, agent_type) or []
        return {"status": "ok", "chain": resolved_chain, "raw_provider": raw_provider}

    @classmethod
    def normalize_agent_models(
        cls, models: Dict[str, Any], llm_providers: Any = None
    ) -> Dict[str, Any]:
        """把 raw `agents.models` 转换为 Dashboard 回显用的规范化视图（design D4）。

        每个角色输出：
        - `model`: 角色级 model（缺省为 None）
        - `provider`: 规范化链数组，每个元素 `{provider, model}`，其中 `model` 为
          该元素**解析后**的模型名（元素自带 > 角色级 > provider 条目），供前端回显。
          无法解析模型的元素 `model` 置 None（前端占位显示角色级缺省）。

        三种既有形态（str / str 列表 / 对象列表）统一规范化为对象数组，保证前端
        只读一种结构即可渲染可排序行编辑器。
        """
        if not isinstance(models, dict):
            return {}
        out: Dict[str, Any] = {}
        providers = llm_providers or []
        # name 守卫经 _registry_by_name 单源（code-review item f3bac8926265），
        # 非法条目跳过，Dashboard 模型分配回显不再被脏配置打断。
        by_name = cls._registry_by_name(providers)

        for agent_type, assignment in models.items():
            if not isinstance(assignment, dict):
                continue
            raw_provider = assignment.get("provider")
            role_model = assignment.get("model")
            try:
                chain = cls._normalize_provider_chain(raw_provider)
            except ValueError:
                chain = []
            rows = []
            for name, element_model in chain:
                resolved = cls._resolve_element_model(element_model, role_model, by_name.get(name))
                rows.append({"provider": name, "model": resolved})
            out[agent_type] = {
                "model": role_model if (isinstance(role_model, str) and role_model) else None,
                "provider": rows,
            }
        return out

    @classmethod
    def serialize_models_patch(cls, models: Dict[str, Any]) -> Dict[str, Any]:
        """把 Dashboard 编辑器状态（design D4/D5）序列化回写 config.yaml 的规范形态。

        输入 `models[role]` 约定为编辑器状态：`model`（角色级缺省，可选） +
        `provider`（行列表，每行 `{provider, model}`；`model` 为元素级模型，可空）。

        序列化规则（design D4）：
        - 单行（仅一行）且该行无元素级 model → 退化为字符串 `"providername"`（向后兼容）
        - 否则 → 数组：每行按有无元素级 model 序列化为 `"providername"` 或
          `{"provider": name, "model": model}`

        角色级 `model` 仅当非空字符串时保留；空/None/缺省不写（避免脏缺省覆盖）。

        返回规范化的 `agents.models` dict，可直接进入 _validate_agent_models 校验
        与 _deep_merge_managed 应用。
        """
        if not isinstance(models, dict):
            return models
        out: Dict[str, Any] = {}
        for agent_type, assignment in models.items():
            if not isinstance(assignment, dict):
                # 容错：非编辑器形态（如已规范化的遗留结构）原样保留
                out[agent_type] = assignment
                continue
            role_model = assignment.get("model")
            role_model = role_model if (isinstance(role_model, str) and role_model) else None
            rows = assignment.get("provider")
            # 兼容：provider 已是 str / list[str|对象]（旧形态或前端直传）时原样使用
            if isinstance(rows, str):
                provider_out = rows if rows else None
            elif isinstance(rows, list):
                norm_rows = []
                for idx, r in enumerate(rows):
                    if isinstance(r, str):
                        norm_rows.append((r, None))
                    elif isinstance(r, dict):
                        n = r.get("provider")
                        if not isinstance(n, str) or not n:
                            # code-review item ed4cc14fe35a：行级 provider 名非法
                            # 此前静默 continue，被丢行无从排查——落 WARNING 留痕
                            # （同 _warn_reader_once 进程级去重口径，对齐下方未知
                            # 形态告警），行为不变。
                            cls._warn_reader_once(
                                f"admin.agents.models.{agent_type}.provider.row[{idx}]",
                                n,
                                _logger.warning,
                                "agents.models[%s].provider 第 %s 行 provider 名非法（%r），该行已丢弃",
                                agent_type,
                                idx,
                                n,
                            )
                            continue
                        m = r.get("model")
                        norm_rows.append((n, m if (isinstance(m, str) and m) else None))
                    else:
                        # code-review item 490dd80c1fbc：元素既非 str 也非 dict
                        # （如 Dashboard patch 直传 [123, "p1"] 的数字元素）此前
                        # 裸 continue，部分丢行无任何日志线索，违反本函数已确立
                        # 的「丢弃必留痕」口径——落 WARNING 留痕（同
                        # _warn_reader_once 进程级去重口径，对齐上方行级 provider
                        # 名非法告警范式），行为不变。
                        cls._warn_reader_once(
                            f"admin.agents.models.{agent_type}.provider.row[{idx}]",
                            r,
                            _logger.warning,
                            "agents.models[%s].provider 第 %s 行元素类型非法（%s），该行已丢弃",
                            agent_type,
                            idx,
                            type(r).__name__,
                        )
                        continue
                if rows and not norm_rows:
                    # code-review item ed4cc14fe35a：入参非空但全部行被丢弃时
                    # provider_out 坍缩为 None、entry 不含 provider 键——该角色
                    # provider 配置整体无痕丢失。落 WARNING 留痕（同
                    # _warn_reader_once 去重口径），行为不变。
                    cls._warn_reader_once(
                        f"admin.agents.models.{agent_type}.provider",
                        rows,
                        _logger.warning,
                        "agents.models[%s].provider 全部 %d 行均非法被丢弃，该角色 provider 配置已丢失",
                        agent_type,
                        len(rows),
                    )
                if len(norm_rows) == 1 and norm_rows[0][1] is None:
                    # 单行且无元素级 model → 退化为字符串（design D4）
                    provider_out = norm_rows[0][0]
                else:
                    provider_out = [
                        (n if m is None else {"provider": n, "model": m}) for (n, m) in norm_rows
                    ] or None
            else:
                # code-review item fa355f2a1afd：str/list 之外的形态（如 tuple）
                # 此前静默丢弃且不留日志，配置丢失无从排查——落 WARNING 使降级
                # 可观测（对齐 _segment_or_empty 的脏值告警口径），行为不变。
                # 收口 _warn_reader_once 进程级去重（code-review item
                # 4b136037f46d，与同函数其余丢弃告警同口径——重复保存含脏
                # 形态的设置时同一告警不逐次重复，去重只作用于日志、丢弃
                # 行为不变）。
                cls._warn_reader_once(
                    f"admin.agents.models.{agent_type}.provider.shape",
                    rows,
                    _logger.warning,
                    "agents.models[%s].provider 形态未知（%s），该角色 provider 配置已丢弃",
                    agent_type,
                    type(rows).__name__,
                )
                provider_out = None

            entry: Dict[str, Any] = {}
            if provider_out is not None:
                entry["provider"] = provider_out
            if role_model is not None:
                entry["model"] = role_model
            if entry:
                out[agent_type] = entry
        return out

    @classmethod
    def get_approve_mode(cls, config: Dict[str, Any]) -> str:
        """Return the approve_mode, defaulting to 'manual'."""
        # 段入口经 _segment_or_empty 归一（code-review item f8501642fde7）：
        # gates 真值非 dict 时 ERROR 告警并按空段降级，派发热路径不再 AttributeError 崩溃。
        gates = cls._segment_or_empty(config, "gates")
        mode = gates.get("approve_mode")
        if mode not in cls.VALID_APPROVE_MODES:
            return "manual"
        return mode

    @classmethod
    def get_promote_mode(cls, config: Dict[str, Any]) -> str:
        """Return the draft promote mode, defaulting to 'auto'.

        'auto' (default): drafted SPECs are automatically promoted to ready by
        PM Engine. 'manual': drafted SPECs stay in draft state awaiting manual
        promotion via Dashboard, CLI promote, or /fenix-ready.
        """
        # 段入口经 _segment_or_empty 归一（code-review item f8501642fde7）。
        gates = cls._segment_or_empty(config, "gates")
        mode = gates.get("promote_mode")
        if mode not in cls.VALID_PROMOTE_MODES:
            return "auto"
        return mode

    @classmethod
    def get_spec_review_mode(cls, config: Dict[str, Any]) -> str:
        """Return the spec review mode, defaulting to 'auto'.

        'auto' (default): all SPECs go through review unless they meet skip criteria.
        'never': skip review entirely, behave as before add-spec-review-gate.
        """
        # 段入口经 _segment_or_empty 归一（code-review item f8501642fde7）。
        gates = cls._segment_or_empty(config, "gates")
        mode = gates.get("spec_review_mode")
        if mode not in cls.VALID_SPEC_REVIEW_MODES:
            return "auto"
        return mode

    @classmethod
    def get_start_after_scope(cls, config: Dict[str, Any]) -> str:
        """Return the start_after scope, defaulting to 'dispatch'.

        'dispatch' (default): start_after only gates the implementation dispatch chain
        — scheduled/manual SPECs are immediately promoted and go through review; implementation
        dispatch waits until due (behavior before fix-start-after-premature-pickup).

        'full': start_after also gates the promotion and review entry points — SPECs stay
        in drafted until due/activated before promotion and review (behavior after
        fix-start-after-premature-pickup).
        """
        config = config or {}
        # 段入口经 _segment_or_empty 归一（code-review item f8501642fde7）。
        gates = cls._segment_or_empty(config, "gates")
        scope = gates.get("start_after_scope")
        if scope not in cls.VALID_START_AFTER_SCOPES:
            return "dispatch"
        return scope

    @classmethod
    def _effective_shutdown_drain_seconds(cls, admin: Any) -> float:
        """admin.shutdown_drain_seconds 生效值（缺失/非法回退缺省 1800）。

        bool 排除（code-review item 1b768109fdc2）：float(True)=1.0 不抛异常，
        planned=False 路径会经 min 夹紧把 restart 排水窗静默压到 1 秒——
        与 _num 的既有 bool 护栏同口径回退缺省 1800。`not (value >= 0)` 同时
        捕获负数与 NaN（NaN 参与比较恒 False）。供 get_run_drain_max_seconds
        与 _validate 的有效排水窗推导共用（单源，evo-drain-inflight-run-
        protection 1.1）。
        """
        sd_raw = admin.get("shutdown_drain_seconds") if isinstance(admin, dict) else None
        if sd_raw is None or isinstance(sd_raw, bool):
            return 1800.0
        # 非整值浮点回退缺省（code-review item 75aa17231fb5）：与 get_admin_config
        # 同键守卫（item e3dbb81371ea）同款口径——5.5 若在此放行，admin 视图为
        # 1800 而排水夹紧/告警推导读到 5.5，生效值分叉。.nan/.inf 的
        # is_integer() 恒 False 同在此回缺省；按「回退必告警」经 _warn_reader_once
        # 留痕（进程级去重只作用于日志）。
        if isinstance(sd_raw, float) and not sd_raw.is_integer():
            cls._warn_reader_once(
                "admin.shutdown_drain_seconds",
                sd_raw,
                _logger.warning,
                "admin.shutdown_drain_seconds 非整值浮点 %r（应为整数秒），"
                "回退缺省 1800",
                sd_raw,
            )
            return 1800.0
        try:
            shutdown = float(sd_raw)
        except (TypeError, ValueError, OverflowError):
            # OverflowError 同族补齐（code-review item 0de376d7e888）。
            return 1800.0
        if not (shutdown >= 0):
            return 1800.0
        return shutdown

    @classmethod
    def get_run_drain_max_seconds(cls, config: Dict[str, Any], planned: bool = False) -> float:
        """restart 排水窗口生效值（秒）：agents.run_drain_max_seconds，缺省 300。

        add-pipeline-throughput-governance D3：专管 daemon restart 流程等待在飞
        run 排水的时长上限；常规停机仍走 admin.shutdown_drain_seconds 语义不变。
        evo-drain-inflight-run-protection 1.1：缺省 60→300（RUN_DRAIN_MAX_
        SECONDS_DEFAULT）——60s 缺省被 planned 收口夹紧成 50s，已四次截杀
        在飞维护 run；缺省部署与 shutdown=0 部署的有效排水窗均 ≥300s。
        协调规则（graceful-restart-drain）：该值 MUST ≤ admin.shutdown_drain_seconds
        ——supervisor 的 SIGKILL 等待 = shutdown + 120s 余量，满足不等式即保证
        supervisor 不会先于 daemon 排水窗口动作。校验层已拒绝「两者均显式且违反」
        的组合；本门面对旁路脏配置与「缺省 300 遇较小显式 shutdown」的组合按
        min(raw, shutdown 生效值) 兜底夹紧（shutdown=0 快速停机时联动为 0，
        restart 不排水，与既有 drain=0 语义一致）。非法值一律回退缺省 300。

        planned-restart-drain D1：``planned=True``（restart_request 在场，规划性
        重启）时豁免 shutdown_drain_seconds 的快速停机联动夹紧——shutdown=0 的
        部署不再把窗口清零，改受 supervisor 协调上界约束：
        ``min(原值, supervisor SIGKILL 等待 − 终止收口安全余量)``。SIGKILL 等待
        按 bin/fenixd_supervisor.py ``_sigkill_wait_seconds`` 同源建模：shutdown>0
        时 = shutdown + 120s（DRAIN_MARGIN_SECONDS）；shutdown≤0 时回退
        PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS（310s，evo-drain-
        inflight-run-protection 1.1 起与 supervisor 侧同名常量双侧同源；
        旧值 60s 使 shutdown=0 部署排水窗被夹成 50s）。余量取 10s（≥ 建议
        下限且 = 单 run terminate 宽限 AGENT_TERMINATE_GRACE_SECONDS），保证
        超窗有序终止（SIGTERM+宽限+SIGKILL）与 sidecar 收口不被 supervisor
        SIGKILL 截断。shutdown>0 且 run_drain ≤ shutdown 的可加载配置下该
        上界不束紧、行为不变。
        """
        raw = cls.get(config, "agents.run_drain_max_seconds", None)
        # bool 排除（code-review item 611268328575）：float(True)=1.0 不抛异常，
        # 会把 restart 排水窗静默缩到 1 秒——与 _num 及 _validate 的既有 bool
        # 护栏同口径回退缺省（RUN_DRAIN_MAX_SECONDS_DEFAULT）。
        if raw is None or isinstance(raw, bool):
            value = RUN_DRAIN_MAX_SECONDS_DEFAULT
        else:
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                # OverflowError 同族补齐（code-review item 0de376d7e888，先例
                # 5484fe2ee8e0）：YAML 任意精度整数（10**400 形态）穿透上方
                # bool/类型守卫后 float() 抛未捕获 OverflowError，而本读取器
                # 经 fenixd.py 停机排水路径调用（无 try 兜底），抛出会替换在途
                # 异常并跳过后续车道进程终止/WIP checkpoint/端口回收——与
                # TypeError/ValueError 同口径回退缺省。
                value = RUN_DRAIN_MAX_SECONDS_DEFAULT
            # `not (value >= 0)` 同时捕获负数与 NaN（NaN 参与比较恒 False）
            if not (value >= 0):
                value = RUN_DRAIN_MAX_SECONDS_DEFAULT
        # 段入口经 _segment_or_empty 归一（code-review item 7035b5e127eb）：
        # 整段非 dict（如 admin: 3）记 ERROR 并按空段降级，而非静默回退缺省。
        admin = cls._segment_or_empty(config, "admin")
        shutdown = cls._effective_shutdown_drain_seconds(admin)
        if planned:
            sigkill_wait = cls._planned_restart_sigkill_wait(shutdown)
            cap = max(sigkill_wait - PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS, 0.0)
            return min(value, cap)
        return min(value, max(shutdown, 0.0))

    @classmethod
    def _planned_restart_sigkill_wait(cls, shutdown: float) -> float:
        """supervisor SIGKILL 等待（planned restart 收口路径，同源建模）。

        bin/fenixd_supervisor.py ``_sigkill_wait_seconds(planned_restart=True)``
        的 daemon 侧同源建模：shutdown>0 时 = shutdown + 120s
        （DRAIN_MARGIN_SECONDS）；shutdown≤0 时回退
        PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS（310s，双侧同源字面）。
        非规划性停机（stop flag）的 SIGKILL 等待回退语义不变（supervisor 侧
        DEFAULT_SIGKILL_WAIT_SECONDS=60），本建模不覆盖该路径。
        """
        if shutdown > 0:
            return shutdown + 120.0  # DRAIN_MARGIN_SECONDS
        return float(PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS)

    @classmethod
    def get_admin_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the admin.* configuration段，缺失项填默认值。

        默认值（见 design D1/D2 与 Migration Plan）：
        - enabled: True
        - interval_minutes: 5
        - agent_model: None（未配置时复用 agents.subagent_model 默认）
        - escalation_cooldown_minutes: 60
        - stuck_threshold_minutes: 由 agents.run_timeout_seconds 单源派生（见
          effective_stuck_threshold_seconds，旧 schedule/admin.stuck_threshold_minutes
          键已弃用、不再生效）
        - merge_breaker_threshold: 复用 agents.merge_breaker_threshold（默认 2）
        - shutdown_drain_seconds: 1800（0 = 快速停机）
        - bug_repair_mode: "inplace"（原地打回；derive = 派生 fix-* 子 SPEC）
        - stuck_silence_minutes: 120（stuck 处置后静默期：result=resolved/
          partially-resolved 处置后同 (spec, signal_type) 在窗口内不产信号）
        - self_heal_quiet_minutes: 1440（瞬态告警签名安静多久后标「已自愈」，
          add-alert-self-heal-marking；bool/非 int/≤0 回缺省）

        consolidate-alerts-to-ops-page：调查叙事三键（narrative_enabled/
        narrative_timeout_seconds/narrative_model）已随叙事生成链退役移除；
        存量用户 config 中的 narrative_* 残留键按未知键忽略，不报错。
        """
        admin = cls._segment_or_empty(config, "admin")
        # D2：stuck 阈值单源派生，旧键不再作为生效输入（告警在助手内节流）。
        stuck_seconds = cls.effective_stuck_threshold_seconds(config)
        admin_breaker_raw = cls.get(config, "admin.merge_breaker_threshold", None)
        breaker = admin_breaker_raw
        if breaker is None:
            breaker = cls.get(config, "agents.merge_breaker_threshold", 2)
        # 类型校验 fail-open（code-review item d2344d1546c2 的 fail-open 哲学
        # 不变）：归一收敛 _normalize_int_value（code-review 9177db72bbeb）——
        # 与 run_infra_breaker.threshold（item f03d70778889）同为熔断阈值语义，
        # 非整值浮点不再被 int() 静默截断（2.9 此前截成 2 直接生效）而回文档
        # 默认 2；bool/非数值/非有限浮点/≤0（0/负值使 _merge_streak 恒触发）
        # 同回缺省，整值浮点仍按整数接受。
        breaker = cls._normalize_int_value(breaker, 2, positive=True)
        # admin 键在场且非法时回退留痕（code-review item 19f16cb6ea35，同
        # admin.enabled item 455dfbfdb29e / run_infra_breaker.threshold item
        # caa0072609e3 的「回退必告警」口径——同族熔断阈值脏值静默回缺省、
        # merge 连败失控无排查线索）：归一结果与原值不等或原值是 bool 即
        # WARNING 一次。None（键缺失/显式 null）走 agents.merge_breaker_
        # threshold 既有回退链语义静默；整值浮点数值相等（2 == 2.0）静默
        # 接受不告警；进程级去重只作用于日志、回退缺省行为不变（此时
        # breaker 已是归一后的缺省值，无需再赋）。
        if admin_breaker_raw is not None and (
            isinstance(admin_breaker_raw, bool) or breaker != admin_breaker_raw
        ):
            cls._warn_reader_once(
                "admin.merge_breaker_threshold",
                admin_breaker_raw,
                _logger.warning,
                "admin.merge_breaker_threshold 非法值 %r（非正整数），"
                "回退缺省 2",
                admin_breaker_raw,
            )
        brm = admin.get("bug_repair_mode", "inplace")
        if brm not in VALID_BUG_REPAIR_MODES:
            # 校验层已拦截非法值；运行期兜底（直读脏配置的旁路调用）回退缺省
            # ——按本文件「回退必告警」哲学经 _warn_reader_once 留痕一次
            # （code-review item c56048644bfc，仿 shutdown_drain_seconds /
            # agent_model 同函数内既有写法，对照 _warn_backoff_schedule_fallback
            # 同族范式；进程级去重只作用于日志，回退 "inplace" 行为不变，
            # 坏值在场时修复 bug_repair_mode 的用户有日志线索可查）。
            cls._warn_reader_once(
                "admin.bug_repair_mode",
                brm,
                _logger.warning,
                "admin.bug_repair_mode 非法值 %r（合法枚举 %s），"
                '回退缺省 "inplace"',
                brm,
                list(VALID_BUG_REPAIR_MODES),
            )
            brm = "inplace"

        # 类型校验 fail-open（code-review item 632b4bb62eb3）：与上方 breaker
        # 同型，手改 config.yaml 的非数字值（"abc"/嵌套结构/显式 null）此前
        # 让下方 float()/int() 抛 ValueError/TypeError 而非回退默认。仅兜转换
        # 失败，各字段既有取值语义不变（stuck_silence/shutdown_drain 的显式 0
        # 合法、drain 负数仍由 max(0, …) 夹 0），回退值与原缺省逐字一致。
        # [fenix-ignore:2070a1f79287] 数字字符串（"180"）放行是 _num 既有取值语义（docstring 已声明「仅兜转换失败、既有取值语义不变」），收敛到 _normalize_int_value 口径属语义变更、须单列评审
        def _num(value, default, conv):
            # bool 排除（code-review item 611268328575）：bool 是 int 子类，
            # conv(True)=1.0 / conv(False)=0.0 不抛异常——interval_minutes: true
            # 把巡检间隔静默缩到 1 分钟、shutdown_drain_seconds: true 变 1 秒
            # 快速停机、stuck_silence_minutes: false 把静默期归 0（语义是
            # 「不静默」而非缺省 120）。与上方 breaker 及 _validate 硬校验层的
            # 既有 bool 护栏同口径：非 bool 值才参与转换，否则回缺省。
            if isinstance(value, bool):
                return default
            try:
                result = conv(value)
            except (TypeError, ValueError, OverflowError):
                # OverflowError 同族补齐（code-review item 0de376d7e888，先例
                # 5484fe2ee8e0）：YAML 任意精度超长整数穿透 bool/类型守卫后
                # conv=float 抛未捕获 OverflowError 使 admin 巡检读取崩溃——
                # 与转换失败同口径回退缺省。
                return default
            # 非有限浮点回退缺省（code-review item a61ee2b2031e）：float(nan)
            # 不抛异常，nan 直接入返回值使静默窗/巡检间隔比较恒 False。
            if isinstance(result, float) and not math.isfinite(result):
                return default
            return result

        # 严格 bool（code-review item 556de743c9af）：bool(...) 会把任何 truthy
        # 非 bool 值（如 YAML 引号串 enabled: "false"）静默转 True、意外启用
        # admin 子系统；非 bool 回退文档缺省 True（与 get_code_review_config
        # 同范式）。
        enabled = admin.get("enabled", True)
        if not isinstance(enabled, bool):
            # 非法回退经 _warn_reader_once 留痕（code-review item
            # 455dfbfdb29e，对齐同段 self_review/code_review/regression/
            # code_review_fix 四个子段 enabled 的「回退必告警」口径——
            # 引号串写法错误悄悄改向整个 admin 子系统启停开关且无日志线索
            # 属事故形态；进程级去重只作用于日志、回退 True 行为不变）。
            cls._warn_reader_once(
                "admin.enabled",
                enabled,
                _logger.warning,
                "admin.enabled 非法值 %r（非 bool），回退缺省 True",
                enabled,
            )
            enabled = True

        # add-alert-self-heal-marking 3.2：告警自愈安静窗口（分钟）——瞬态
        # 告警签名安静多久后标「已自愈」。缺省 1440（design D4：盖过跨日
        # 同刻复发节律）。归一收敛 _normalized_int_reader（code-review
        # b9649029122c）：数字字符串回缺省，
        # bool / 负数 / 零 / 非 int / 非整值浮点回缺省，整值浮点仍按整数接受；
        # 非法回退经 _warn_reader_once 留痕一次（code-review item
        # b6ac2312f67e，对齐同文件「回退必告警」纪律，显式 null 豁免）。
        self_heal_quiet_minutes = cls._normalized_int_reader(
            admin,
            "self_heal_quiet_minutes",
            DEFAULT_SELF_HEAL_QUIET_MINUTES,
        )

        # interrupt-recovery-preserve D1：显式提供的 shutdown_drain_seconds
        # 非整值浮点回缺省（code-review item e3dbb81371ea）——旧实现经 _num 的
        # int() 静默截断（1799.9 → 1799；更糟的是 0.5 → 0，语义从「排水 0.5 秒」
        # 翻转成 0 =「快速停机不排水」），与 run_infra_breaker.threshold（item
        # f03d70778889）/
        # _normalize_transient_seconds 的「非整值浮点回退缺省」口径对齐。
        # .nan/.inf 的 is_integer() 恒 False，同在此回缺省（_validate 只拒非
        # 有限浮点，非整值浮点合法通过加载，本门面是唯一守卫点）。显式 0 仍
        # 合法（快速停机）、负数仍由下方 max(0, …) 夹 0，既有取值语义不变；
        # bool 已由 _num 既有护栏回缺省，此处不重复判定。
        shutdown_drain_raw = admin.get("shutdown_drain_seconds")
        if isinstance(shutdown_drain_raw, float) and not shutdown_drain_raw.is_integer():
            # 非整值浮点已合法通过 _validate 加载（其只拒非有限浮点），生效值却
            # 被整条替换为缺省——按本文件「回退必告警」哲学经 _warn_reader_once
            # 留痕一次（进程级去重，只作用于日志、回退行为不变；code-review
            # item 843c6a3f44f8，对照 _warn_backoff_schedule_fallback 同族范式）。
            cls._warn_reader_once(
                "admin.shutdown_drain_seconds",
                shutdown_drain_raw,
                _logger.warning,
                "admin.shutdown_drain_seconds 非整值浮点 %r（应为整数秒），"
                "回退缺省 1800",
                shutdown_drain_raw,
            )
            shutdown_drain_raw = 1800
        # 超长整数回退缺省（code-review item 1f6ab3be81a9，同族先例
        # 0de376d7e888 / 5484fe2ee8e0）：int 形态 10**400 字面量穿透 _num 的
        # conv=int（int() 不抛 OverflowError，非有限浮点守卫只作用于 float
        # 结果），原值直入生效视图、下游停机基线 float(raw) 击穿——校验层
        # 已拦新配置，此处兜直读脏配置的旁路调用：按「回退必告警」哲学经
        # _warn_reader_once 留痕一次（进程级去重只作用于日志），回退缺省 1800。
        if cls._int_exceeds_float_range(shutdown_drain_raw):
            cls._warn_reader_once(
                "admin.shutdown_drain_seconds",
                shutdown_drain_raw,
                _logger.warning,
                "admin.shutdown_drain_seconds 为超长整数，超出 float 可表示"
                "范围，回退缺省 1800",
            )
            shutdown_drain_raw = 1800

        # model 键类型归一（code-review item b2110b91a910）：与上方 enabled
        # （严格 bool）/ breaker 的严格归一口径对齐——YAML 手写真值非字符串
        # 形态（如 agent_model: 123 / 列表 / 布尔）此前经 `or None` 原样透传，
        # 直入模型链消费方。仅非空白字符串才透传，否则回 None；真值非法形态
        # 经 _warn_reader_once 留痕一次（进程级去重，只作用于日志、回 None
        # 行为不变），falsy 值（""/0/[]/None）既有 `or None` 语义本就归
        # None，静默不告警。
        agent_model_raw = admin.get("agent_model")
        if not (isinstance(agent_model_raw, str) and agent_model_raw.strip()):
            if agent_model_raw:
                cls._warn_reader_once(
                    "admin.agent_model",
                    agent_model_raw,
                    _logger.warning,
                    "admin.agent_model 配置值须为非空字符串，收到 %r；回退 None"
                    "（回退链 agents.subagent_model → 框架默认）",
                    agent_model_raw,
                )
            agent_model_raw = None

        return {
            "enabled": enabled,
            "interval_minutes": _num(admin.get("interval_minutes"), 5.0, float),
            "agent_model": agent_model_raw,
            "escalation_cooldown_minutes": _num(
                admin.get("escalation_cooldown_minutes"), 60.0, float
            ),
            "stuck_threshold_minutes": stuck_seconds / 60.0,
            # add-control-plane-silent-failure-guards D5：孤儿状态（状态无驱动）
            # 探测阈值——缺省 15 分钟（= 3 个 interval_minutes(5) 巡检周期，
            # 与巡检周期整数倍对齐避免漏检），远短于 stuck（run_timeout+600s，
            # 当前约 160 分钟），使「状态无驱动」分钟级可发现。与 stuck 阈值
            # 互不影响（独立键，stuck 仍由 run_timeout 单源派生）。
            "orphaned_state_threshold_minutes": _num(
                admin.get("orphaned_state_threshold_minutes"), 15.0, float
            ),
            "merge_breaker_threshold": int(breaker),
            # interrupt-recovery-preserve D1：规划性重启排水窗口（秒）；0 = 现行
            # 快速停机。缺省 1800（半小时量级，用户已确认方向）。
            # 显式 is None 判缺省（code-review item 8d6d85bb339f）：旧实现用
            # `or 1800` 真值回退，把**显式配置的 0** 当假值又还原成 1800——而
            # `_validate` 明确允许 0（只拒负数）且 docstring 声明「0 = 快速停机」，
            # 使这条快速停机路径经本门面永远请求不到（daemon/supervisor 的读取方
            # 是尊重 0 的，口径不一致）。
            "shutdown_drain_seconds": max(
                0,
                _num(
                    1800 if shutdown_drain_raw is None else shutdown_drain_raw,
                    1800,
                    int,
                ),
            ),
            # add-bug-repair-mode-config：bug-found 修复方式（未配置缺省 inplace）
            "bug_repair_mode": brm,
            # stuck-signal-hygiene D3/D4：stuck 处置后静默期（分钟）——
            # (spec, signal_type) 最近一次 result∈{resolved, partially-resolved}
            # 处置后，窗口内不产生 stuck 信号（非负护栏，0=不静默）。
            "stuck_silence_minutes": _num(
                admin.get("stuck_silence_minutes"), 120.0, float
            ),
            # add-daily-self-review：自省配置段（enabled 缺省 false）
            "self_review": cls.get_self_review_config(config),
            # evo-run-failure-classification-circuitbreaker D5：infra 熔断配置
            # 段（阈值/冷却分钟，缺省 3/30）
            "run_infra_breaker": cls.get_run_infra_breaker_config(config),
            # add-alert-self-heal-marking 3.2：瞬态告警自愈安静窗口（分钟，
            # 缺省 1440，脏值回退——见上方取值段）
            "self_heal_quiet_minutes": self_heal_quiet_minutes,
        }

    # ── 陈旧自愈配置（add-stale-code-selfheal D5）──────────────────────
    # stale_code_selfheal 节两键缺省：enabled 默认开启（本项目陈旧是常态，默认
    # 关闭等于把问题留给用户发现；风险由 supervisor 熔断兜底、由开关提供退出
    # 通道）；idle_confirm_seconds 取 600s 作为连续空闲确认窗（触发实现在
    # fenixd.py 主循环 _maybe_stale_selfheal_tick）。evo-reduce-stale-code-
    # selfheal-noise：120s（沿自 daemon 内建化之前的实践）会把开发日密集落地
    # 的代码批次逐个放大成多轮重启（2026-09-26 实测单日 16 次重启 + drain
    # 约 20 分钟不可用）；600s 窗让短间隙批次由同一轮重启一次收编（重启加载
    # 的是触盘时点的全部代码），小时间隔的独立批次仍各得一轮重启。项目级
    # stale_code_selfheal.idle_confirm_seconds 覆盖语义不变。
    STALE_CODE_SELFHEAL_ENABLED_DEFAULT = True
    STALE_CODE_SELFHEAL_IDLE_SECONDS_DEFAULT = 600
    STALE_CODE_SELFHEAL_MAX_SECONDS = 86400  # 仅建议上界（警告不拒绝），保持读取宽容语义
    # evo-stale-selfheal-restart-cooldown：重启冷却与自触发识别缺省
    # （窗口 / 阈值 / 锁存时长 / 自触发窗口 / 自触发升级阈值）
    STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT = 1800
    STALE_CODE_SELFHEAL_COOLDOWN_THRESHOLD_DEFAULT = 3
    STALE_CODE_SELFHEAL_COOLDOWN_DURATION_SECONDS_DEFAULT = 600
    STALE_CODE_SELFHEAL_SELF_TRIGGERED_WINDOW_SECONDS_DEFAULT = 300
    STALE_CODE_SELFHEAL_SELF_TRIGGERED_THRESHOLD_DEFAULT = 3
    # evo-add-stale-code-dangling-deadline 1.1：陈旧悬空超时升级时限缺省
    # （4 小时——白天 code-fix 高频节律下最多损失一个批次的排水重跑）。
    # 0 = 关闭升级（只保留空闲自愈路径）；负值/非整数/bool 回退缺省。
    STALE_CODE_SELFHEAL_MAX_DANGLING_SECONDS_DEFAULT = 14400
    # evo-stale-selfheal-restart-coalescing 1.2：跨批次合流静止闸缺省。
    # 动机（2026-10-18 五连重启窗）：code-fix 链 17-27 分钟一批连发合入时，
    # 600s 收编窗盖不住分钟级十位的批间隔——每批各走一轮 600s 空闲确认+重启，
    # 109 分钟内 5 连重启、每批加载版本 9-17 分钟即被下一批作废。合流闸把
    # 「N 批连发」收敛为「末批后一次重启」：首批仍按 idle_confirm_seconds
    # 确认，其后边沿须连续空闲达本闸才再重启。1800s 恰覆盖该窗实测 20-28
    # 分钟批间隔上限，同时远小于 4h 悬空强转与既有 1800s 冷却滑窗，不产生
    # 新的循环风险。项目级 stale_code_selfheal.coalesce_idle_seconds 覆盖
    # 语义同 idle_confirm_seconds（正整数，非法回退缺省，0 不等效关闭）。
    STALE_CODE_SELFHEAL_COALESCE_IDLE_SECONDS_DEFAULT = 1800

    @classmethod
    def _stale_selfheal_positive_int(cls, section: Dict[str, Any], key: str, default: int) -> int:
        """取 ``section[key]`` 的正整数，非法/缺失回退 ``default``（不抛异常）。

        bool 是 int 子类须显式排除（``True``/``False`` 不是合法的秒数/次数）；
        ``0`` / 负数 / 字符串 / None / 非整值浮点一律回退缺省——与
        ``idle_confirm_seconds`` 同款校验范式（``0`` 不等效关闭）。非有限
        浮点（YAML ``.nan``/``.inf`` 字面量）同样回退缺省；非整值浮点（如
        ``0.5``）旧实现 ``int()`` 截断成 0 返回，恰落进「0 一律回退缺省」的
        非法域（code-review item 2460e8a27c5d），现与
        ``_normalize_transient_seconds`` 同口径回退缺省，整值浮点（``30.0``）
        仍按整数接受。非法回退自 code-review item 19f16cb6ea35 起经
        _warn_reader_once 留痕一次（段内七键共用本 helper 单点补痕；进程级
        去重只作用于日志、回退缺省行为不变）。
        """
        # 判定核心单点收敛 _normalize_int_value（code-review item 05cdb9c48227）：
        # bool/非数值/非有限浮点（.nan/.inf 能穿透 isinstance 与 <=0 比较、
        # int() 抛异常，code-review d9e9a238696f）/非整值浮点（旧 int() 截断
        # 成 0，code-review item 2460e8a27c5d）/0/负数一律回退缺省，整值浮点
        # 按整数接受——接受集与原实现逐值一致。守卫收口 _normalized_int_reader
        # （item 19f16cb6ea35，0a984bc61f82 守卫样板），日志键沿用既有
        # reader 短键惯例。
        return cls._normalized_int_reader(section, key, default, positive=True)

    @classmethod
    def _stale_selfheal_dangling_seconds(
        cls, section: Dict[str, Any], key: str, default: int
    ) -> int:
        """取 ``section[key]`` 的非负秒数，非法/缺失回退 ``default``（不抛异常）。

        evo-add-stale-code-dangling-deadline 1.1：MUST NOT 复用
        ``_stale_selfheal_positive_int``——后者「0/负数一律回退缺省（0 不等效
        关闭）」，与本键「0 = 关闭升级」语义冲突。本校验：``0``（含 0.0 整值
        浮点）合法并原样返回 0（关闭升级）；负值 / 字符串 / None / bool（int
        子类须显式排除）回退缺省；非整值浮点同样回退缺省（code-review item
        6a69eac80f8a，与 _normalize_transient_seconds 同口径——旧 ``int()``
        截断把 ``0.5`` 变成 0，语义翻转成「关闭升级」而非回退缺省 14400）。
        非法回退自 code-review item 19f16cb6ea35 起经 _warn_reader_once 留痕
        一次（进程级去重只作用于日志、回缺省行为不变）。
        """
        # 判定核心单点收敛 _normalize_int_value（code-review item 05cdb9c48227）：
        # 0（含 0.0 整值浮点）合法返回 0（关闭升级）；负值/字符串/None/bool/
        # 非整值浮点（旧 int() 截断把 0.5 翻转成关闭语义而非回退缺省，code-
        # review item 6a69eac80f8a）/非有限浮点（穿透 ==0 与 <0 比较，code-
        # review d9e9a238696f）回退缺省——接受集与原实现逐值一致。守卫收口
        # _normalized_int_reader（item 19f16cb6ea35，0a984bc61f82 守卫样板），
        # positive=False 保住「0 合法」语义（仅负值回缺省）。
        return cls._normalized_int_reader(
            section, key, default, positive=False, reason="非负整数")

    @classmethod
    def get_stale_code_selfheal_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``stale_code_selfheal`` 段，缺失/非法值回退缺省。

        - enabled: 布尔，缺省 True（非布尔回退缺省——布尔缺省语义下非法即用缺省）
        - idle_confirm_seconds: 正整数秒，缺省 600（evo-reduce-stale-code-
          selfheal-noise，原 120；非整数/负数/0 回退缺省；bool 是 int 子类
          须显式排除）
        - cooldown_window_seconds / cooldown_threshold / cooldown_duration_seconds /
          self_triggered_window_seconds / self_triggered_threshold: 正整数，缺省
          1800 / 3 / 600 / 300 / 3（evo-stale-selfheal-restart-cooldown）。冷却
          无独立开关，整体关闭走 enabled: false；五键经 .fenix/config.yaml 配置
          + 30s 热更新生效，本 SPEC 不扩展 Dashboard 面板/写白名单
        - max_dangling_seconds: 非负整数秒，缺省 14400（4 小时），0 = 关闭
          升级；负值/非整数/bool 回退缺省（evo-add-stale-code-dangling-deadline
          1.1，校验语义与正整数键不同，见 _stale_selfheal_dangling_seconds）
        - coalesce_idle_seconds: 正整数秒，缺省 1800（evo-stale-selfheal-
          restart-coalescing 1.2，跨批次合流静止闸：合流期内首个陈旧边沿按
          idle_confirm_seconds 确认，其后边沿须连续空闲达本闸才再重启；
          非整数/负数/0 回退缺省，bool 陷阱同 idle_confirm_seconds 排除）

        节缺失、键缺失或值非法时不抛异常、不使 daemon 启动失败；读取走既有
        config 对象，30s 配置热更新自然生效（下一检测周期起采用新值）。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 112323a798bf）：
        # 整段非 dict（如 stale_code_selfheal: [1]）ERROR 告警并按空段降级，
        # 对齐同族读取器——配置没生效时日志留痕，不再静默。
        section = cls._segment_or_empty(config, "stale_code_selfheal")
        # enabled 非 bool 回退必告警（code-review item 19f16cb6ea35，同
        # admin.enabled item 455dfbfdb29e「回退必告警」范式）：引号串布尔
        # （如 enabled: "false" 想关陈旧自愈重启）此前静默按缺省 True 生效，
        # 用户关闭意图无声失效且零排查线索，属事故形态。键缺失经 .get 缺省
        # （bool）不进此分支不告警；进程级去重只作用于日志、回退行为不变。
        enabled = section.get("enabled", cls.STALE_CODE_SELFHEAL_ENABLED_DEFAULT)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "stale_code_selfheal.enabled",
                enabled,
                _logger.warning,
                "stale_code_selfheal.enabled 非法值 %r（非 bool），"
                "回退缺省 True",
                enabled,
            )
            enabled = cls.STALE_CODE_SELFHEAL_ENABLED_DEFAULT
        # 与同段五个正整数键（cooldown_threshold 等）共用 _stale_selfheal_
        # positive_int 归一口径（code-review item 44ca4611627e）：旧内联分支缺
        # 「非整值浮点回退缺省」，0.5 经 int() 截断成 0 秒确认窗、陈旧自愈在
        # 首个空闲 tick 立即触发。非有限浮点（.nan/.inf）同由 helper 排除，
        # d9e9a238696f 的「不抛异常」契约保持不变。
        seconds = cls._stale_selfheal_positive_int(
            section,
            "idle_confirm_seconds",
            cls.STALE_CODE_SELFHEAL_IDLE_SECONDS_DEFAULT,
        )
        if seconds > cls.STALE_CODE_SELFHEAL_MAX_SECONDS:
            # 进程级一次性去重（code-review item ad3db9843fac，同 _warn_reader_once
            # 范式）：本读取器被 fenixd.py 主循环 _maybe_stale_selfheal_tick（主循环
            # 1s 粒度轮询）、_stale_selfheal_healthy 与 Dashboard 回显反复调用，
            # 配置大值在场时同一 WARNING 逐秒刷屏；与同文件 _warn_backoff_schedule_
            # fallback 等已去重的同族场景纪律对齐。键取 (键路径, repr(值))，同一
            # 坏点只在首次告警；去重只作用于日志，生效行为不变（该值本就不拒绝、
            # 按配置生效）。
            cls._warn_reader_once(
                "stale_code_selfheal.idle_confirm_seconds",
                seconds,
                _logger.warning,
                "stale_code_selfheal.idle_confirm_seconds 过大 (%ss，建议 ≤ %s)："
                "自愈将在长时间空闲后才触发（不拒绝，按配置生效）",
                seconds,
                cls.STALE_CODE_SELFHEAL_MAX_SECONDS,
            )
        pos = cls._stale_selfheal_positive_int
        return {
            "enabled": enabled,
            "idle_confirm_seconds": seconds,
            "cooldown_window_seconds": pos(
                section,
                "cooldown_window_seconds",
                cls.STALE_CODE_SELFHEAL_COOLDOWN_WINDOW_SECONDS_DEFAULT,
            ),
            "cooldown_threshold": pos(
                section,
                "cooldown_threshold",
                cls.STALE_CODE_SELFHEAL_COOLDOWN_THRESHOLD_DEFAULT,
            ),
            "cooldown_duration_seconds": pos(
                section,
                "cooldown_duration_seconds",
                cls.STALE_CODE_SELFHEAL_COOLDOWN_DURATION_SECONDS_DEFAULT,
            ),
            "self_triggered_window_seconds": pos(
                section,
                "self_triggered_window_seconds",
                cls.STALE_CODE_SELFHEAL_SELF_TRIGGERED_WINDOW_SECONDS_DEFAULT,
            ),
            "self_triggered_threshold": pos(
                section,
                "self_triggered_threshold",
                cls.STALE_CODE_SELFHEAL_SELF_TRIGGERED_THRESHOLD_DEFAULT,
            ),
            # evo-add-stale-code-dangling-deadline 1.1：悬空超时升级时限
            # （0 = 关闭升级，只保留既有空闲自愈路径）
            "max_dangling_seconds": cls._stale_selfheal_dangling_seconds(
                section,
                "max_dangling_seconds",
                cls.STALE_CODE_SELFHEAL_MAX_DANGLING_SECONDS_DEFAULT,
            ),
            # evo-stale-selfheal-restart-coalescing 1.2：跨批次合流静止闸
            # （与同段正整数键共用 _stale_selfheal_positive_int 归一口径）
            "coalesce_idle_seconds": pos(
                section,
                "coalesce_idle_seconds",
                cls.STALE_CODE_SELFHEAL_COALESCE_IDLE_SECONDS_DEFAULT,
            ),
        }

    # ── worktree.branch_gc 配置（add-merged-branch-gc 1.1）────────────
    # worktree 节下分支 GC 两键缺省：enabled 默认开启（用户诉求即收敛，
    # 关闭是显式动作）；retention_days 默认 7 天宽限期——覆盖验证收尾后的
    # diff 参照窗口与 deliverables D1 读侧兜底（git show <branch>:tasks.md）
    # 的读取窗口。retention_days 非法值回退默认 7（与 stale_code_selfheal
    # 的容错口径一致）；节存在但类型非法（非 dict / 字段类型错）时按既有
    # 容错口径回退默认值，不抛异常不进入硬失败。
    # ── arbiter 车道四键（add-arbiter-lane 2.2）──────────────────────────
    # enabled: 总开关（关闭态零侵扰 s8：触发面咽喉短路，全路径与合入前一致）
    # budget_wallclock_s: 单次调查 run 墙钟预算（runner._effective_run_timeout
    #   对 arbiter 取 min 封顶；超限 → run 终止 → 半成品包升级）
    # budget_tokens: 单次调查 run token 预算（usage_info 四键累计事后记账；
    #   超限 → 停止自主尝试、半成品包升级）
    # max_consecutive_failures: 同触发连败死人开关阈值（缺省 2：第二次同签名
    #   失败即升级，不无限自主重试烧预算）
    ARBITER_ENABLED_DEFAULT = True
    ARBITER_BUDGET_WALLCLOCK_S_DEFAULT = 1800
    ARBITER_BUDGET_TOKENS_DEFAULT = 1_000_000
    ARBITER_MAX_CONSECUTIVE_FAILURES_DEFAULT = 2
    # harden-arbiter-lane-resilience 2.1/3.2 两新键（白名单扩六键）：
    # max_consecutive_infra_failures: infra 失败独立上限（缺省=judgment 连败
    #   上限同值——design「独立上限缺省沿用既有连败上限」）
    # preflight_ttl: 派发前置探针结论 TTL 秒（缺省 300——TTL 内复用结论
    #   零子进程开销，超时首查重探）
    ARBITER_MAX_CONSECUTIVE_INFRA_FAILURES_DEFAULT = (
        ARBITER_MAX_CONSECUTIVE_FAILURES_DEFAULT
    )
    ARBITER_PREFLIGHT_TTL_DEFAULT = 300

    @classmethod
    def get_arbiter_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``arbiter`` 段六键，缺失/非法值回退缺省（不抛异常）。

        - enabled: 布尔，缺省 True（非布尔回退缺省——布尔缺省语义下非法即
          用缺省，与 stale_code_selfheal.enabled 同口径）
        - budget_wallclock_s: 正整数秒，缺省 1800（bool 是 int 子类显式排除，
          0/负数/非整值浮点回退缺省——与 _normalize_int_value 同范式）
        - budget_tokens: 正整数，缺省 1_000_000（同上）
        - max_consecutive_failures: 正整数，缺省 2（同上）
        - max_consecutive_infra_failures: 正整数，缺省 2（同上；infra 失败
          独立计数上限，与 judgment 连败上限相互独立）
        - preflight_ttl: 正整数秒，缺省 300（同上；派发前置探针结论缓存）

        节缺失、键缺失或值非法时不抛异常；读取走既有 config 对象，30s 配置
        热更新自然生效（下一触发判定即采用新值）。白名单纪律：未列入本
        dict 的 arbiter 段键不外透（旋钮必须经本单源，旁路直读违反
        ConfigLoader 单源消费纪律）。
        """
        section = cls._segment_or_empty(config, "arbiter")
        # 六键非法回退留痕收口（code-review item 19f16cb6ea35）：enabled 非
        # bool、数值键非正整数此前一律静默回退缺省——本段又不在 _validate 加载
        # 期校验范围，坏值（如引号串布尔想关 arbiter、字符串预算值）全程零排查
        # 线索，与本文件 admin.enabled（item 455dfbfdb29e）/ run_infra_breaker.
        # threshold（item caa0072609e3）既定的「回退必告警」纪律分叉。数值键
        # 统一收口 _normalized_int_reader（item 0a984bc61f82 守卫样板），enabled
        # 补 _warn_reader_once 留痕；回退缺省行为不变，进程级去重只作用于日志。
        enabled = section.get("enabled", cls.ARBITER_ENABLED_DEFAULT)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "arbiter.enabled",
                enabled,
                _logger.warning,
                "arbiter.enabled 非法值 %r（非 bool），回退缺省 True",
                enabled,
            )
            enabled = cls.ARBITER_ENABLED_DEFAULT
        return {
            "enabled": enabled,
            "budget_wallclock_s": cls._normalized_int_reader(
                section,
                "budget_wallclock_s",
                cls.ARBITER_BUDGET_WALLCLOCK_S_DEFAULT,
            ),
            "budget_tokens": cls._normalized_int_reader(
                section,
                "budget_tokens",
                cls.ARBITER_BUDGET_TOKENS_DEFAULT,
            ),
            "max_consecutive_failures": cls._normalized_int_reader(
                section,
                "max_consecutive_failures",
                cls.ARBITER_MAX_CONSECUTIVE_FAILURES_DEFAULT,
            ),
            "max_consecutive_infra_failures": cls._normalized_int_reader(
                section,
                "max_consecutive_infra_failures",
                cls.ARBITER_MAX_CONSECUTIVE_INFRA_FAILURES_DEFAULT,
            ),
            "preflight_ttl": cls._normalized_int_reader(
                section,
                "preflight_ttl",
                cls.ARBITER_PREFLIGHT_TTL_DEFAULT,
            ),
        }

    # ── 处置链四键（add-escalation-chain-admin-arbiter 1.5）──────────────
    # enabled 无独立键：链总开关复用 arbiter.enabled（spec「arbiter.enabled=
    # false 或链失能时整体退回现状」，单一开关防两处状态漂移）。
    # admin_attempts: Admin 尝试配额/签名（run 崩溃/超时计一次；超范围转单不计）
    # arbiter_rulings: Arbiter 复现配额/签名（第 N+1 次复现强制上升人工）
    # reset_window_days: 配额复位窗（连续 N 天无复现清零；spec 状态迁移也清零）
    # blacklist: 黑名单信号清单（kill switch——名单内信号绕过全链直达人工队列，
    #   初始空集；原 arbiter 白名单/排除表机制取消，排除表语义并入此键）
    CHAIN_ADMIN_ATTEMPTS_DEFAULT = 2
    # 2→3（2026-11-03 用户定调）：第二次裁决仍白名单外时留第三次自主处置
    # 机会，不提前落人工
    CHAIN_ARBITER_RULINGS_DEFAULT = 3
    CHAIN_RESET_WINDOW_DAYS_DEFAULT = 7
    # 缺省用不可变元组（code-review item ad0b9e0dfdb2）：可变 list 类属性作
    # .get 缺省会在键缺失时把共享对象原样暴露给局部变量，后续演进在消费处
    # 就地 append/remove 即污染全进程缺省值；消费侧（get_chain_config 的
    # (list, tuple) 判定、escalation_chain 的 list(...) 快照）对 tuple 均兼容。
    CHAIN_BLACKLIST_DEFAULT: tuple = ()

    @classmethod
    def get_chain_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``chain`` 段四键，缺失/非法值回退缺省（不抛异常）。

        - admin_attempts: 正整数，缺省 2（bool 是 int 子类显式排除）
        - arbiter_rulings: 正整数，缺省 3
        - reset_window_days: 正整数天，缺省 7
        - blacklist: 字符串列表（非 list 或含非字符串项的脏值逐项过滤，
          全非法回退缺省空集）

        节缺失、键缺失或值非法时不抛异常；30s 配置热更新自然生效（每次
        触发判定即时解析）。
        """
        section = cls._segment_or_empty(config, "chain")
        raw_blacklist = section.get("blacklist", cls.CHAIN_BLACKLIST_DEFAULT)
        if not isinstance(raw_blacklist, (list, tuple)):
            raw_blacklist = cls.CHAIN_BLACKLIST_DEFAULT
        blacklist = sorted(
            {
                str(item).strip()
                for item in raw_blacklist
                if isinstance(item, str) and str(item).strip()
            }
        )
        # 三数值键非法回退留痕（code-review item 19f16cb6ea35，收口
        # _normalized_int_reader 同 arbiter 段注释口径）：本段同样不在 _validate
        # 加载期校验范围，配额/复位窗脏值此前静默回缺省、处置链升级节律漂移无
        # 线索。blacklist 为逐项过滤键（非本条目范围），口径不变。
        return {
            "admin_attempts": cls._normalized_int_reader(
                section,
                "admin_attempts",
                cls.CHAIN_ADMIN_ATTEMPTS_DEFAULT,
            ),
            "arbiter_rulings": cls._normalized_int_reader(
                section,
                "arbiter_rulings",
                cls.CHAIN_ARBITER_RULINGS_DEFAULT,
            ),
            "reset_window_days": cls._normalized_int_reader(
                section,
                "reset_window_days",
                cls.CHAIN_RESET_WINDOW_DAYS_DEFAULT,
            ),
            "blacklist": blacklist,
        }

    # ── 裁决自动执行策略（add-adjudication-auto-exec 1.1）────────────────
    # pending 升级告警推荐项到点自动执行（revocation-window auto-exec）：
    # enabled 无独立降级通道——false 即整体停用回退纯人工语义（design 决策 7）。
    # grace_minutes: 否决窗（自推荐可用时刻起算，窗满仍 pending 才执行；
    #   锚点取告警 arbiter_upgrade.upgraded_at，无 upgrade 痕回退 created）
    # consecutive_max: 同 SPEC 连续自动执行上限（计数自处置留痕 actor=
    #   auto-policy 派生，超限强制人工——算力烧损循环节流）
    # aging_warning_minutes / aging_critical_minutes: human-only 档（state-
    #   advance/terminal）pending 告警老化升级两档阈值（只做可见性不执行动作）
    AUTO_EXEC_ENABLED_DEFAULT = True
    AUTO_EXEC_GRACE_MINUTES_DEFAULT = 30
    AUTO_EXEC_CONSECUTIVE_MAX_DEFAULT = 2
    AUTO_EXEC_AGING_WARNING_MINUTES_DEFAULT = 120
    AUTO_EXEC_AGING_CRITICAL_MINUTES_DEFAULT = 360

    @classmethod
    def get_auto_exec_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``auto_exec`` 段五键，缺失/非法值回退缺省（不抛异常）。

        - enabled: 布尔，缺省 True（非布尔回退缺省，与 stale_code_selfheal.
          enabled 同口径——布尔缺省语义下非法即用缺省）
        - grace_minutes / consecutive_max: 正整数，缺省 30 / 2（bool 是 int
          子类由 _normalize_int_value 显式排除；0/负数无语义回退缺省）
        - aging_warning_minutes / aging_critical_minutes: 正整数分钟，缺省
          120 / 360（warning 档阈值 MUST 小于 critical 档——脏配置致倒挂时
          两者互换取更早档生效，防高severity档永不触达）

        节缺失、键缺失或值非法时不抛异常；策略引擎每轮扫描即时解析，30s
        配置热更新自然生效。
        """
        section = cls._segment_or_empty(config, "auto_exec")
        # 五键非法回退留痕收口（code-review item 19f16cb6ea35，同 arbiter 段
        # 注释口径）：enabled 非 bool 静默回缺省会让用户「关闭裁决自动执行」的
        # 引号串写法无声失效，数值键脏值零排查线索；enabled 补 _warn_reader_once
        # 留痕、数值键收口 _normalized_int_reader，回退缺省行为不变。
        enabled = section.get("enabled", cls.AUTO_EXEC_ENABLED_DEFAULT)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "auto_exec.enabled",
                enabled,
                _logger.warning,
                "auto_exec.enabled 非法值 %r（非 bool），回退缺省 True",
                enabled,
            )
            enabled = cls.AUTO_EXEC_ENABLED_DEFAULT
        warning = cls._normalized_int_reader(
            section,
            "aging_warning_minutes",
            cls.AUTO_EXEC_AGING_WARNING_MINUTES_DEFAULT,
        )
        critical = cls._normalized_int_reader(
            section,
            "aging_critical_minutes",
            cls.AUTO_EXEC_AGING_CRITICAL_MINUTES_DEFAULT,
        )
        if warning > critical:
            # 倒挂兜底：warning 阈值大于 critical 时提前升级（更早档先行），
            # 不静默放任高档永不触达
            warning, critical = critical, warning
        return {
            "enabled": enabled,
            "grace_minutes": cls._normalized_int_reader(
                section,
                "grace_minutes",
                cls.AUTO_EXEC_GRACE_MINUTES_DEFAULT,
            ),
            "consecutive_max": cls._normalized_int_reader(
                section,
                "consecutive_max",
                cls.AUTO_EXEC_CONSECUTIVE_MAX_DEFAULT,
            ),
            "aging_warning_minutes": warning,
            "aging_critical_minutes": critical,
        }

    BRANCH_GC_ENABLED_DEFAULT = True
    BRANCH_GC_RETENTION_DAYS_DEFAULT = 7
    # retention_days 最小值 1（0/负数无语义：当天即删，宽限期形同虚设）。
    BRANCH_GC_RETENTION_DAYS_MIN = 1

    @classmethod
    def get_branch_gc_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``worktree.branch_gc`` 段，缺失/非法值回退缺省。

        - enabled: 布尔，缺省 True（非布尔回退缺省——布尔缺省语义下非法即用
          缺省，与 stale_code_selfheal.enabled 同口径）
        - retention_days: 正整数天，缺省 7（bool 是 int 子类须显式排除；
          0/负数/字符串/None/非整值浮点一律回退缺省，经 _normalize_int_value
          positive=True 口径——0 不等效关闭，宽限期无「0 天」合法形态）

        节缺失（worktree 或 branch_gc 任一层缺）→ 两键全按缺省生效；子段真值
        非 dict（如 ``branch_gc: [1]``）→ 进程级一次性 ERROR 告警后按空段降级
        （对齐 _segment_or_empty / _sub_segment_or_empty 纪律，配置没生效时
        日志留痕，不再静默吞脏段）；不抛异常、不使 daemon 启动失败。GC 仅在
        daemon 启动清扫路径消费一次，无热路径压力。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 8a1a87dc9906）：
        # worktree 真值非 dict（如 worktree: [1]）不再静默按空段取缺省，而是
        # ERROR 告警留痕后按空段降级，与同文件段读取纪律对齐——配置没生效时
        # 日志可排查；缺段与非 dict config 仍不告警（缺段 ≠ 脏段）。
        wt = cls._segment_or_empty(config, "worktree")
        section = wt.get("branch_gc")
        if section is None:
            # 缺段不告警（对齐 _sub_segment_or_empty：缺段 ≠ 脏段）
            section = {}
        elif not isinstance(section, dict):
            # 双轨并存登记（code-review item 97d7f36dc081）：此处不复用
            # _sub_segment_or_empty——该助手硬编码 admin. 键路径前缀、docstring
            # 契约只服务 admin.* 嵌套子段，泛化为任意父段可用属结构重构；
            # 故手写同款「真值非 dict ERROR 告警 + 空段降级」，去重走
            # _warn_reader_once/_CONFIG_READER_WARNED 而非
            # _SEGMENT_DIRTY_WARNED。两套机制行为等价（(键路径, 脏值类型 /
            # repr 值) 进程级一次性去重、只作用于日志、降级行为不变），仅
            # 去重键空间与装置不同；键空间互不串扰是刻意取舍，后续调整段
            # 归一口径（告警文案/去重策略）时须与 _segment_or_empty /
            # _sub_segment_or_empty 双处同步。
            cls._warn_reader_once(
                "worktree.branch_gc",
                section,
                _logger.error,
                "config.worktree.branch_gc 整段非 dict（%s），该段已忽略、"
                "按空段降级；其余配置照常生效",
                type(section).__name__,
            )
            section = {}
        # 两键非法回退留痕（code-review item 19f16cb6ea35，同 arbiter 段注释
        # 口径）：enabled 非 bool / retention_days 非正整数此前静默回缺省，
        # 「引号串布尔想关分支 GC」与宽限期脏值全程无日志线索。retention_days
        # 收口 _normalized_int_reader、enabled 补 _warn_reader_once 留痕。
        enabled = section.get("enabled", cls.BRANCH_GC_ENABLED_DEFAULT)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "worktree.branch_gc.enabled",
                enabled,
                _logger.warning,
                "worktree.branch_gc.enabled 非法值 %r（非 bool），"
                "回退缺省 True",
                enabled,
            )
            enabled = cls.BRANCH_GC_ENABLED_DEFAULT
        retention = cls._normalized_int_reader(
            section,
            "retention_days",
            cls.BRANCH_GC_RETENTION_DAYS_DEFAULT,
        )
        return {"enabled": enabled, "retention_days": retention}

    @classmethod
    def get_self_evolution_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``self_evolution`` 段，缺失/非法值回退缺省。

        - auto_accept: 布尔，缺省 False（非布尔回退缺省，与 stale_code_selfheal
          的 bool 处理方式一致；`1`/`"yes"` 等 truthy 非布尔值同样回退缺省）
        - max_items_per_run: 正整数，缺省 20，上界 200（非整数 / bool / < 1 /
          > 200 → 回退缺省 20）
        - spec_run_at: 缺省 None（立项后立即执行）；合法值域为 None 或 "HH:mm"
          （每日该时刻执行）。非 None 且非合法 HH:mm 字符串 → ERROR 后回退
          None（与 max_items_per_run 同款软回退，不让脏值卡住立项）

        节缺失、键缺失或值非法时不抛异常、不使 daemon 启动失败；读取走既有
        config 对象，30s 配置热更新自然生效。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 112323a798bf）：
        # 与 _validate 的 self_evolution 段 ERROR 护栏同口径，整段非 dict 时
        # ERROR 告警并按空段降级，对齐同族读取器（get_self_review_config 等）。
        section = cls._segment_or_empty(config, "self_evolution")
        # auto_accept：必须为布尔，显式 True 才生效；非 bool 回退缺省并留痕
        # 一次（code-review item b6ac2312f67e，仿 admin.enabled 的「回退必
        # 告警」范式；显式 null 与未提交同义，豁免告警）。
        auto_accept = section.get("auto_accept", SELF_EVOLUTION_AUTO_ACCEPT_DEFAULT)
        if not isinstance(auto_accept, bool):
            if auto_accept is not None:
                cls._warn_reader_once(
                    "self_evolution.auto_accept",
                    auto_accept,
                    _logger.warning,
                    "self_evolution.auto_accept 非法值 %r（非 bool），"
                    "回退缺省 %s",
                    auto_accept,
                    SELF_EVOLUTION_AUTO_ACCEPT_DEFAULT,
                )
            auto_accept = SELF_EVOLUTION_AUTO_ACCEPT_DEFAULT
        # max_items_per_run：正整数（严格 int，bool/float/字符串均非法），上界 200。
        # 不迁 _normalized_int_reader（其整值浮点按整数接受，与本键严格 int 口径
        # 分叉），保留既有判定并补非法回退留痕一次（code-review item
        # b6ac2312f67e，对齐本文件「回退必告警」纪律；显式 null 与未提交同义
        # 豁免告警）。
        max_items = section.get("max_items_per_run", SELF_EVOLUTION_MAX_ITEMS_DEFAULT)
        if (
            isinstance(max_items, bool)
            or not isinstance(max_items, int)
            or max_items < 1
            or max_items > SELF_EVOLUTION_MAX_ITEMS_UPPER
        ):
            if max_items is not None:
                cls._warn_reader_once(
                    "self_evolution.max_items_per_run",
                    max_items,
                    _logger.warning,
                    "self_evolution.max_items_per_run 非法值 %r"
                    "（应为 1..%s 整数），回退缺省 %s",
                    max_items,
                    SELF_EVOLUTION_MAX_ITEMS_UPPER,
                    SELF_EVOLUTION_MAX_ITEMS_DEFAULT,
                )
            max_items = SELF_EVOLUTION_MAX_ITEMS_DEFAULT
        # spec_run_at：None 或 HH:mm
        spec_run_at = section.get("spec_run_at")
        if spec_run_at is not None and not (
            isinstance(spec_run_at, str) and _HHMM_RE.match(spec_run_at)
        ):
            # 非法值 ERROR 留痕后回退缺省（docstring 宣称口径，与
            # _validated_run_at 同款）；进程级 (键路径, repr(value)) 一次性
            # 去重（code-review item 71306d72e5e3）：读取器被 30s 热更新反复
            # 调用，坏值在场时同一 ERROR 逐周期重复打印。去重只作用于日志，
            # 回退缺省行为不变。
            cls._warn_reader_once(
                "self_evolution.spec_run_at",
                spec_run_at,
                _logger.error,
                "self_evolution.spec_run_at 非法（应为 HH:mm，如 09:30）：%r，"
                "回退缺省 %s",
                spec_run_at,
                SELF_EVOLUTION_SPEC_RUN_AT_DEFAULT,
            )
            spec_run_at = SELF_EVOLUTION_SPEC_RUN_AT_DEFAULT
        return {
            "auto_accept": auto_accept,
            "max_items_per_run": int(max_items),
            "spec_run_at": spec_run_at,
        }

    @classmethod
    def get_self_review_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``admin.self_review.*`` 段，缺失项填默认值。

        默认值（add-daily-self-review design D1 / Migration Plan）：
        - enabled: False（纯增量，用户显式开启后才调度）
        - run_at: "02:00"（每晚时间点，HH:MM）
        - read_todo: False（不注入既有 todo.md 上下文）
        - todo_head_restore: True（回写前 HEAD 自愈，evo-self-review-todo-head-restore）

        run_at 经 ``_validated_run_at`` 兜底：非法值（类型错误/格式错误/越界
        时分）打 ERROR 并按 "02:00" 回退生效，保证调度判定永远拿到合法 HH:MM。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 997a8452a39f）：
        # 与 get_admin_config 及同族 admin.* 读取器对齐——真值非 dict 段 ERROR
        # 降级，非 dict config 本身也不再抛 AttributeError。
        admin = cls._segment_or_empty(config, "admin")
        # admin 已由助手归一、契约恒返回 dict（code-review item 8dd876b76689），
        # 不再重复 isinstance 防御
        # 子段归一复用 _sub_segment_or_empty（code-review item
        # 9e636252d257）：真值非 dict 进程级一次性 ERROR 告警后按空段降级，
        # 与同文件 admin.code_review/code_review_fix/regression/
        # run_infra_breaker 读取器口径对齐——静默置空会让周期自省被静默
        # 关闭且无任何日志线索，用户无从排障。
        sr = cls._sub_segment_or_empty(admin, "self_review")
        # 严格 bool：bool(...) 会把任何 truthy 非 bool 值（如 YAML 引号串
        # enabled: "false"）静默转 True、意外开启自省周期调度；非 bool 回退
        # 文档缺省 False（与 get_regression_config 同范式，code-review
        # item 1050310f1b6e）。非法回退经 _warn_reader_once 留痕（code-review
        # item f88e19622f23，对齐 admin.code_review.enabled 同族「回退必告警」
        # 口径——引号串写法错误悄悄改向调度开关且无日志线索属事故形态）。
        enabled = sr.get("enabled", False)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "admin.self_review.enabled",
                enabled,
                _logger.warning,
                "admin.self_review.enabled 非法值 %r（非 bool），"
                "回退缺省 False",
                enabled,
            )
            enabled = False
        read_todo = sr.get("read_todo", False)
        if not isinstance(read_todo, bool):
            cls._warn_reader_once(
                "admin.self_review.read_todo",
                read_todo,
                _logger.warning,
                "admin.self_review.read_todo 非法值 %r（非 bool），"
                "回退缺省 False",
                read_todo,
            )
            read_todo = False
        # todo_head_restore：回写前 HEAD 自愈开关（evo-self-review-todo-head-
        # restore R2），缺省 true（清空丢历史是已兑现事故形态，防护默认在）；
        # 非 bool 回退缺省，同 read_todo 既有严格 bool 范式。false 供有意清空
        # 台账时豁免——跳过恢复且不落恢复 WARNING。
        todo_head_restore = sr.get("todo_head_restore", True)
        if not isinstance(todo_head_restore, bool):
            cls._warn_reader_once(
                "admin.self_review.todo_head_restore",
                todo_head_restore,
                _logger.warning,
                "admin.self_review.todo_head_restore 非法值 %r（非 bool），"
                "回退缺省 True",
                todo_head_restore,
            )
            todo_head_restore = True
        return {
            "enabled": enabled,
            "run_at": cls._validated_run_at(sr.get("run_at")),
            "read_todo": read_todo,
            "todo_head_restore": todo_head_restore,
        }

    @classmethod
    def get_code_review_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``admin.code_review.*`` 段，缺失项填默认值。

        默认值（add-code-review-agent-and-quality-tab D7）：
        - enabled: False（纯增量，用户显式开启后才进入周期调度；手动触发
          不受该开关约束——用户显式点击即执行，与 admin.self_review 的
          「开关只管周期调度」语义一致）
        - max_files: 500（全仓审查 manifest 上限；窗口审查按窗口收集。
          非法值（非正整数/类型错误）回退缺省；整值浮点按整数接受）
        - scope: "window"（add-code-review-scope-config：周期审查范围两档）
          - "window"（缺省）：窗口审查——只审 window_start（自省同源）之后
            变更文件；
          - "full"：全库审查——collect_manifest 全仓受控源码文件，与项目页
            「全库审查」手动按钮同语义；max_files 上限两档同样生效。
          回退规则：值恰为字符串 "full" 才生效为 full；其余一切（键缺失、
          "window"、非法字面量、非字符串类型）一律回退 "window"——周期
          巡检路径 MUST NOT 因配置脏值中断，且缺省即历史行为（向后兼容）。
        - stall_alert_minutes: 15（add-code-review-sharded-out：事中零进度
          停滞告警阈值，分钟；消费方 core.code_review.check_progress_stall。
          非法值（非正整数/类型错误/bool）回退缺省；整值浮点按整数接受）
        - ledger_admission: "defect"（narrow-review-fix-loop：审查台账准入
          两档。defect（缺省）＝只装有限缺陷集（major+，或
          correctness/security 的 minor，regression- 豁免）；all＝兼容旧
          口径全量入账（回滚通道）。非字符串或词表外取值回退 defect 并
          沿 _warn_reader_once 告警通道留痕（口径同 scope 键），不阻断
          评审与修复主链）
        - run_at: 缺省＝admin.self_review.run_at 生效值 + 30 分钟（
          add-code-review-run-at D1 立独立键；fix-review-429-storm-and-run-
          at-default 3.1 改缺省错开，跨日回绕如 23:45 → 00:15。周期审查
          触发时点独立键，本地时间 HH:MM）。cr 段存在且恰能被 _HHMM_RE
          （与 _validated_run_at / _parse_run_at 同一格式口径）解析为合法
          HH:MM 才生效；其余一切（键缺失/非法字面量/非字符串类型）回退
          get_self_review_config(config)["run_at"] 生效值（经
          _validated_run_at 兜底，含其缺省 02:00）+ 30 分钟——保留「跟随
          自省」的设计意图，只加错开避免午夜三车道同抢网关。显式配置的
          合法值原样生效、零影响。巡检路径 MUST NOT 因配置脏值中断（对齐
          scope 白名单回退口径）。
        - full_every_days: 7（add-review-full-cadence 1.1：全仓兜底周期，
          天。scope=window 时周期检查点按 code_review_state.last_full_run_at
          水位判到期改跑全仓档；正整数原样、显式 0 = 关闭兜底（只信
          manual_full）；int 或数字串（"7"）按整数接受；bool/负数/非数值/
          非数字串回缺省并沿 _warn_reader_once 留痕，不阻断评审主链。
          仅 scope=window 生效，scope=full 本键无意义）
        """
        # 段入口经 _segment_or_empty 归一（code-review item 4d46314da624）：
        # 与 get_admin_config/get_self_review_config 对齐——admin 整段为列表/
        # 标量时 ERROR 告警并按空段降级，不再静默吞掉故障配置。
        admin = cls._segment_or_empty(config, "admin")
        # 子段同样归一：真值非 dict ERROR 告警降级，不再静默置空
        # （code-review item 762bf6bb8c9d）。
        cr = cls._sub_segment_or_empty(admin, "code_review")
        # 归一守卫收口 _normalized_int_reader（code-review item ba37c8fec01a
        # 守卫样板 → item 0a984bc61f82 收敛，与 run_infra_breaker.threshold /
        # _positive_int_reader 同族口径一致）：整值浮点（500.0）按整数接受；
        # bool/非整值浮点/非数值/≤0 回缺省并经 _warn_reader_once 留痕。
        max_files = cls._normalized_int_reader(cr, "max_files", 500)
        # scope 白名单：恰为 "full" 才取 full，其余（缺失/window/非法字面量/
        # 非字符串类型）一律回退 "window"（add-code-review-scope-config D1）。
        # 显式提供的非法脏值（"Full" 大小写漂移 / "full " 带空白 / null /
        # 非字符串类型）先经 _warn_reader_once 留痕再回退（code-review item
        # 7672b6c041ae，与同函数 max_files/enabled/manual_full_open_warn/
        # run_at 的「回退必告警」口径一致——全库审查档被静默降级为窗口档
        # 且无日志线索不对齐本文件「配置没生效时日志留痕」纪律；进程级去重
        # 只作用于日志、回退 window 行为不变）。键缺失经 .get 缺省已归
        # "window"、合法字面量 "window" 亦为缺省路径，均静默不告警。
        scope = cr.get("scope", "window")
        if scope != "full":
            if scope != "window":
                cls._warn_reader_once(
                    "admin.code_review.scope",
                    scope,
                    _logger.warning,
                    'admin.code_review.scope 非法值 %r（合法字面量 "full"），'
                    "回退缺省 window",
                    scope,
                )
            scope = "window"
        # 严格 bool：bool(...) 会把任何 truthy 非 bool 值（如 YAML 引号串
        # enabled: "false"）静默转 True、意外开启周期审查；非 bool 回退文档
        # 缺省 False（与 get_code_review_fix_config 同范式）。
        enabled = cr.get("enabled", False)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "admin.code_review.enabled",
                enabled,
                _logger.warning,
                "admin.code_review.enabled 非法值 %r（非 bool），"
                "回退缺省 False",
                enabled,
            )
            enabled = False
        # 停滞告警阈值（分钟，正整数，缺省 15）：守卫同上方 max_files——
        # _normalized_int_reader 收口口径（整值浮点按整数接受，
        # item ba37c8fec01a）；非法回退缺省留痕。
        stall_alert_minutes = cls._normalized_int_reader(
            cr, "stall_alert_minutes", 15)
        # 手动全仓审查叠加防护阈值（evo-add-code-review-ratelimit-resume 4.1）：
        # 台账 open 条数超过该阈值时手动 full 触发回 409 确认态（对齐
        # trigger-ack 409 守卫先例），body 携带 confirm=true 二次确认后才派发。
        # 缺省 30；显式 0 = 关闭守卫（直接派发，回退历史行为）；负数/bool/
        # 非整数回退缺省。
        manual_full_open_warn = cr.get("manual_full_open_warn", 30)
        # 归一同上方口径（code-review item ba37c8fec01a）：显式 0 仍合法
        #（关闭守卫）故取 positive=False（仅 <0 回缺省）；bool/负数/非整值
        # 浮点/非数值回缺省留痕，整值浮点（30.0）按整数接受。
        normalized = cls._normalize_int_value(
            manual_full_open_warn, 30, positive=False)
        if normalized != manual_full_open_warn:
            cls._warn_reader_once(
                "admin.code_review.manual_full_open_warn",
                manual_full_open_warn,
                _logger.warning,
                "admin.code_review.manual_full_open_warn 非法值 %r"
                "（负数/bool/非整数），回退缺省 30",
                manual_full_open_warn,
            )
        manual_full_open_warn = normalized
        # 触发时点（add-code-review-run-at D1；fix-review-429-storm-and-run-
        # at-default 3.1 改缺省错开）：合法 HH:MM 才生效，其余一切（键缺失/
        # 非法字面量/非字符串类型）回退「自省 run_at 生效值 + 30 分钟，跨日
        # 回绕」——保留「跟随自省」的设计意图（用户改自省时点时审查跟着走），
        # 只加错开，避免午夜三车道同抢网关（429 为账户级限流）；_HHMM_RE 与
        # self_review._parse_run_at 的格式口径同源。
        cr_run_at = cr.get("run_at")
        if not (isinstance(cr_run_at, str) and _HHMM_RE.match(cr_run_at)):
            # 键缺失（None）＝缺省路径，静默回退自省生效值 +30 分钟；显式
            # 非法值（非 None 且未过 HH:MM 校验）先经 _warn_reader_once 留痕
            # 再同口径回退（code-review item c84c736fe9b0，与同段 max_files/
            # enabled/stall_alert_minutes 的「回退必告警」口径一致）。自省
            # 生效值经 get_self_review_config（内含 _validated_run_at 兜底，
            # 含其缺省 02:00 与非法值回退），此处不再二次校验。
            if cr_run_at is not None:
                cls._warn_reader_once(
                    "admin.code_review.run_at",
                    cr_run_at,
                    _logger.warning,
                    "admin.code_review.run_at 非法值 %r（应为 HH:MM），"
                    "回退自省 run_at 生效值 + 30 分钟",
                    cr_run_at,
                )
            _sr_run_at = cls.get_self_review_config(config)["run_at"]
            _h, _m = _sr_run_at.split(":")
            _mins = (int(_h) * 60 + int(_m) + 30) % (24 * 60)
            cr_run_at = f"{_mins // 60:02d}:{_mins % 60:02d}"
        # 台账准入两档（narrow-review-fix-loop）：恰为词表值才生效，其余
        # （键缺失/非字符串/词表外字面量）回退 defect——缺省即新口径的缺省
        # 档；显式提供的非法脏值先经 _warn_reader_once 留痕再回退（与同段
        # scope 的「回退必告警」口径一致；进程级去重只作用于日志、回退
        # defect 行为不变）。键缺失与合法字面量均静默。
        ledger_admission = cr.get("ledger_admission", "defect")
        if ledger_admission not in ("defect", "all"):
            cls._warn_reader_once(
                "admin.code_review.ledger_admission",
                ledger_admission,
                _logger.warning,
                'admin.code_review.ledger_admission 非法值 %r（合法字面量 '
                '"defect" | "all"），回退缺省 defect',
                ledger_admission,
            )
            ledger_admission = "defect"
        # 全仓兜底周期（add-review-full-cadence 1.1）：scope=window 时周期
        # 检查点按 last_full_run_at 水位判到期改跑全仓档的天数。正整数原样、
        # 显式 0 = 关闭兜底（只信 manual_full）；缺省 7。守卫同上方
        # manual_full_open_warn 口径（显式 0 合法故 positive=False），并
        # 额外接受数字串（"7" 按整数接受——YAML 手写引号容错）；bool/负数/
        # 非数值/非数字串/非整值浮点回缺省并沿 _warn_reader_once 留痕，
        # 不阻断评审主链。消费侧（admin_monitor 检查点分流）scope=window
        # 且本值非 0 才判到期；scope=full 本键无意义。
        full_every_days = cr.get("full_every_days", 7)
        if isinstance(full_every_days, str):
            try:
                full_every_days = int(full_every_days.strip())
            except ValueError:
                pass  # 非数字串保持原值，由下方归一回缺省并告警
        normalized_fed = cls._normalize_int_value(full_every_days, 7, positive=False)
        if full_every_days is not None and (
            isinstance(full_every_days, bool) or normalized_fed != full_every_days
        ):
            cls._warn_reader_once(
                "admin.code_review.full_every_days",
                full_every_days,
                _logger.warning,
                "admin.code_review.full_every_days 非法值 %r"
                "（负数/bool/非数值/非数字串），回退缺省 7",
                full_every_days,
            )
        full_every_days = normalized_fed
        return {
            "enabled": enabled,
            "max_files": int(max_files),
            "scope": scope,
            "stall_alert_minutes": int(stall_alert_minutes),
            "manual_full_open_warn": int(manual_full_open_warn),
            "run_at": cr_run_at,
            "ledger_admission": ledger_admission,
            "full_every_days": int(full_every_days),
        }

    @classmethod
    def get_code_review_fix_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``admin.code_review_fix.*`` 段，缺失项填默认值。

        默认值（add-code-review-auto-fix D9）：
        - enabled: False（总开关；关闭 = 全链路零动作——不选批、不派 run、
          不写进度。严格 bool：非 bool 值（如字符串/数字）回退 False）
        - batch_size: 20（每批条目数；必须为正整数（整值浮点按整数接受），
          bool / ≤0 / 非整数回退 20）
        - targeted_retry_max: 3（add-codefix-targeted-retry 2.4；回归失败
          后定向重试轮上限，注释约束合理区间 1-5，bool / 非整数 / 越界
          回退 3——过大烧钱、0 会让「重试一次」的现状语义都保不住；
          整值浮点按整数接受）
        - targeted_regression: True（add-codefix-affinity-batching 4.1；
          批收尾回归两段式：true=链内非末批按触碰面定向回归 + 链末批恒
          全量兜底，false=全批全量。严格 bool，非法值回退缺省 True 并记
          warning——不抛异常中断批链）
        - min_immediate_severity: "major"（evo-add-codefix-severity-batch-gate
          1.1；发现分级处置门限：severity 达门限的条目保持当日批序，低于
          门限的延后累积至周批。severity 契约词表四档 critical|major|minor|
          info，词表外取值（含历史漂移值域 high/medium/low——配置侧不做
          归一，避免误把写侧漂移当合法门限）回退缺省并记 warning）
        - minor_batch_cadence: 7（evo-add-codefix-severity-batch-gate 1.1；
          周批节奏天数：低于门限条目挂起距首挂起锚达该天数后整组放行。
          正整数（整值浮点按整数接受）；bool/非整数/非正值回退缺省并记
          warning）
        - severity_batch_gate_enabled: False（2026-10-11；severity 分级门限
          总开关。缺省关闭＝当天发现的所有内容当天处理（不挂起、不积累
          周批），关闭语义在 gate 解析层（severity_gate_from_config_segment
          返回 None）整体旁路。严格 bool：非 bool 值回退 False 并记
          warning）
        段缺失或非 dict 时整体视为缺省，不抛异常。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 4d46314da624）：
        # 与 get_admin_config/get_self_review_config 对齐——admin 整段为列表/
        # 标量时 ERROR 告警并按空段降级，不再静默吞掉故障配置。
        admin = cls._segment_or_empty(config, "admin")
        # 子段同样归一：真值非 dict ERROR 告警降级，不再静默置空
        # （code-review item 762bf6bb8c9d）。
        crf = cls._sub_segment_or_empty(admin, "code_review_fix")
        enabled = crf.get("enabled", False)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "admin.code_review_fix.enabled",
                enabled,
                _logger.warning,
                "admin.code_review_fix.enabled 非法值 %r（非 bool），"
                "回退缺省 False",
                enabled,
            )
            enabled = False
        # 归一守卫收口 _normalized_int_reader（code-review item ba37c8fec01a，
        # item 0a984bc61f82 收敛，与 max_files 等同族读取器口径一致）：整值
        # 浮点（30.0）按整数接受；bool/非整值浮点/非数值/≤0 回缺省留痕
        #（整值浮点数值相等静默接受）。
        batch_size = cls._normalized_int_reader(crf, "batch_size", 20)
        # 归一同上方口径（code-review item ba37c8fec01a）：整值浮点按整数
        # 接受；bool/非整数/非整值浮点回缺省留痕；越界 1-5 以 constraint
        # 回调表达、命中即回缺省 3（item 0a984bc61f82 收敛）。
        targeted_retry_max = cls._normalized_int_reader(
            crf, "targeted_retry_max", 3,
            reason="bool/非整数/越界 1-5",
            constraint=lambda n: 1 <= n <= 5)
        targeted_regression = crf.get("targeted_regression", True)
        if not isinstance(targeted_regression, bool):
            cls._warn_reader_once(
                "admin.code_review_fix.targeted_regression",
                targeted_regression,
                _logger.warning,
                "admin.code_review_fix.targeted_regression 非法值 %r（非 bool），"
                "回退缺省 True",
                targeted_regression,
            )
            targeted_regression = True
        # severity 分级门限（evo-add-codefix-severity-batch-gate 1.1）：词表
        # 白名单回退（对齐 scope 的白名单口径）；非法值不阻断评审与修复主链。
        min_immediate_severity = crf.get("min_immediate_severity", "major")
        if min_immediate_severity not in ("critical", "major", "minor", "info"):
            cls._warn_reader_once(
                "admin.code_review_fix.min_immediate_severity",
                min_immediate_severity,
                _logger.warning,
                "admin.code_review_fix.min_immediate_severity 非法值 %r"
                "（severity 词表外），回退缺省 major",
                min_immediate_severity,
            )
            min_immediate_severity = "major"
        # 周批节奏天数：正整数（守卫同上方 batch_size——
        # _normalized_int_reader 收口口径，整值浮点按整数接受，
        # item ba37c8fec01a）；非法回退缺省不抛异常、留痕。
        minor_batch_cadence = cls._normalized_int_reader(
            crf, "minor_batch_cadence", 7)
        # severity 分级门限总开关（2026-10-11）：缺省关闭（当天内容当天
        # 处理）；严格 bool，非法回退 False（视同关闭）。
        severity_batch_gate_enabled = crf.get(
            "severity_batch_gate_enabled", False)
        if not isinstance(severity_batch_gate_enabled, bool):
            cls._warn_reader_once(
                "admin.code_review_fix.severity_batch_gate_enabled",
                severity_batch_gate_enabled,
                _logger.warning,
                "admin.code_review_fix.severity_batch_gate_enabled 非法值 %r"
                "（非 bool），回退 False（视同关闭）",
                severity_batch_gate_enabled,
            )
            severity_batch_gate_enabled = False
        return {
            "enabled": enabled,
            "batch_size": int(batch_size),
            "targeted_retry_max": int(targeted_retry_max),
            "targeted_regression": targeted_regression,
            "min_immediate_severity": min_immediate_severity,
            "minor_batch_cadence": int(minor_batch_cadence),
            "severity_batch_gate_enabled": severity_batch_gate_enabled,
        }

    @classmethod
    def get_knowledge_lane_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``knowledge.*`` 维护车道生效值（add-knowledge-atlas-maintenance D4）。

        - audit_enabled / no_conflict_exempt：bool，缺省 True
          （纯增量：audit 车道默认随每日检查点开启；
          no_conflict_exempt 为疑点台账的内容豁免开关，
          add-knowledge-audit-finding-ledger 4.1）。
        - escalate_after_rounds：正整数（整值浮点按整数接受，item
          356f31eb205d），缺省 2（同一疑点连续 N 轮复核均无
          确定性判定即升级待人工；豁免解冻重派不计入升级轮次）。
        - escalated_stale_days：正整数（整值浮点按整数接受，item
          356f31eb205d），缺省 7（escalated 挂起超过该天数即对
          涉事知识页写 disputed 超龄注记，add-knowledge-audit-escalation-
          consumption 2.1）。
        - audit_run_at：字符串 HH:MM，缺省 "04:00"（每日审计触发时点，
          add-knowledge-audit-run-at）；非字符串 / 格式非法回退缺省并经
          _warn_reader_once 留痕，不抛。
        - 非法值不阻塞加载/热更新：WARNING 告警并回退缺省（bool 键同
          get_code_review_fix_config 的 targeted_regression 口径——解析级
          容错，语义破坏由消费方门控兜底）。
        - 段入口经 _segment_or_empty 归一：整段非 dict 时该段按空段降级（ERROR
          已由助手记录），各键取缺省值。
        - ``enabled``（蒸馏总开关）归前置 SPEC add-knowledge-atlas 的解析器所有，
          本方法不触碰，合并后各键同段共存。
        - graph_enabled 已随 graphify 关系图生成功能取消下线（2026-09-29），
          不再解析；存量配置文件中的该键被静默忽略（未知键不告警）。
        """
        knowledge = cls._segment_or_empty(config, "knowledge")
        result = {}
        for key, default in (
            ("audit_enabled", True),
            ("no_conflict_exempt", True),
        ):
            val = knowledge.get(key, default)
            if not isinstance(val, bool):
                cls._warn_reader_once(
                    f"knowledge.{key}",
                    val,
                    _logger.warning,
                    "knowledge.%s 非法值 %r（非 bool），回退缺省 %s",
                    key,
                    val,
                    default,
                )
                val = default
            result[key] = val
        # 两正整数键归一守卫收口 _normalized_int_reader（code-review item
        # 356f31eb205d 守卫样板 → item 0a984bc61f82 收敛，与
        # _positive_int_reader / admin.code_review.max_files 同族口径一致）：
        # 整值浮点（3.0/14.0）按整数接受——YAML 安全加载把整值浮点解析为
        # float，旧内联守卫判非法回退缺省、用户配置实际失效；bool 是 int
        # 子类仍被助手显式排除（True/False 不当轮次数/天数，防 YAML 布尔值
        # 被静默当 1/0），非整值浮点/非数值/≤0 回缺省并经 _warn_reader_once
        # 留痕（整值浮点数值相等静默接受不告警）。
        result["escalate_after_rounds"] = cls._normalized_int_reader(
            knowledge, "escalate_after_rounds", 2)
        result["escalated_stale_days"] = cls._normalized_int_reader(
            knowledge, "escalated_stale_days", 7)
        # audit_run_at：每日审计触发时点，本地时间 HH:MM（HHMM 格式下字符串
        # 字典序即时间序，消费方直接做字符串比较）。缺省 04:00（错开午夜
        # 窗口，add-knowledge-audit-run-at）；非字符串 / 格式非法回退缺省并
        # 经 _warn_reader_once 留痕（与 _validated_run_at 同款「回退必告警」
        # 口径，段内既有键同用 WARNING 级），不抛错不阻塞加载/热更新。
        audit_run_at = knowledge.get("audit_run_at", KNOWLEDGE_AUDIT_DEFAULT_RUN_AT)
        if not (isinstance(audit_run_at, str) and _HHMM_RE.match(audit_run_at)):
            cls._warn_reader_once(
                "knowledge.audit_run_at",
                audit_run_at,
                _logger.warning,
                "knowledge.audit_run_at 非法（应为 HH:MM，如 04:00）：%r，"
                "回退缺省 %s",
                audit_run_at,
                KNOWLEDGE_AUDIT_DEFAULT_RUN_AT,
            )
            audit_run_at = KNOWLEDGE_AUDIT_DEFAULT_RUN_AT
        result["audit_run_at"] = audit_run_at
        return result

    @classmethod
    def get_regression_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ``admin.regression.*`` 段，缺失项填默认值。

        默认值（add-test-regression-tab）：
        - enabled: False（周期全量回归开关，缺省关闭零动作；与
          admin.code_review.enabled 同形制——开关只管周期调度，手动
          触发不受约束）
        """
        # 段入口经 _segment_or_empty 归一（code-review item 4d46314da624）：
        # 与 get_admin_config/get_self_review_config 对齐——admin 整段为列表/
        # 标量时 ERROR 告警并按空段降级，不再静默吞掉故障配置。
        admin = cls._segment_or_empty(config, "admin")
        # 子段同样归一：真值非 dict ERROR 告警降级，不再静默置空
        # （code-review item 762bf6bb8c9d）。
        reg = cls._sub_segment_or_empty(admin, "regression")
        # 严格 bool：bool(...) 会把任何 truthy 非 bool 值（如 YAML 引号串
        # enabled: "false"）静默转 True、意外开启周期回归；非 bool 回退文档
        # 缺省 False（与 get_code_review_fix_config 同范式）。非法回退经
        # _warn_reader_once 留痕（code-review item f88e19622f23，与
        # admin.code_review.enabled 同族「回退必告警」口径对齐）。
        enabled = reg.get("enabled", False)
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "admin.regression.enabled",
                enabled,
                _logger.warning,
                "admin.regression.enabled 非法值 %r（非 bool），"
                "回退缺省 False",
                enabled,
            )
            enabled = False
        return {
            "enabled": enabled,
        }

    @classmethod
    def get_run_infra_breaker_config(cls, config: Dict[str, Any] | None = None) -> Dict[str, Any]:
        """Return the ``admin.run_infra_breaker.*`` 段，缺失项填默认值（D5）。

        默认值：
        - threshold: 3（连续 infra 失败触发熔断）
        - cooldown_minutes: 30（熔断冷却时长，分钟）

        非法值（非正数/类型错误）回退缺省（config D5 读取宽容语义）。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 4d46314da624）：
        # 非 dict admin 段 ERROR 告警并按空段降级，对齐同族 admin.* 读取器
        # （config=None 缺省参时助手按空段处理，全缺省语义不变）。
        admin = cls._segment_or_empty(config, "admin")
        # 子段同样归一：真值非 dict ERROR 告警降级，不再静默置空
        # （code-review item 762bf6bb8c9d）。
        ib = cls._sub_segment_or_empty(admin, "run_infra_breaker")
        # 校验 threshold：必须为整值 ≥ 1（排除 bool，code-review item
        # 46b77a7d7e83）；小数非整值回退缺省（code-review item f03d70778889）
        # ——旧实现 int() 静默截断（2.5→2 阈值偏移，0.5→0 首次即判失败）。
        # 判定核心已单点收敛 _normalize_int_value（code-review item
        # 05cdb9c48227），守卫样板收口 _normalized_int_reader（item
        # 0a984bc61f82）：接受集与原内联守卫逐值一致（正整数、整值浮点按
        # 整数接受、.nan/.inf 同拒）。非法回退留痕（code-review item
        # caa0072609e3，对齐同文件整值读取器 admin.code_review.max_files /
        # batch_size / archive.auto_threshold 的「配置了但非法回退必告警」
        # 口径）：本函数注释所述事故形态（2.5→2 阈值偏移、0.5→0 首次即判
        # 失败）恰靠日志才能定位，坏配置在场时静默回退使用户无任何线索。
        # 整值浮点数值相等（3 == 3.0）静默接受不告警，_warn_reader_once
        # 去重不刷屏，回退行为不变。
        threshold = cls._normalized_int_reader(ib, "threshold", 3)
        cooldown = ib.get("cooldown_minutes", 30)
        # 非有限浮点同拒（code-review item 25f2aed84a49，范式先例 a61ee2b2031e /
        # d9e9a238696f）：nan 使 <=0 比较恒 False 可穿透校验，冷却比较恒 False
        # （熔断即建即恢复或永不恢复），且经 get_admin_config 嵌套输出时以 NaN
        # 字面量进入 JSON 序列化（非法 JSON）。
        # 非法回退留痕同上方 threshold（item caa0072609e3）。
        # YAML 任意精度整数同拒（code-review item a5df574036d2，同族防御
        # normalize_timeout_overrides / effective_stuck_threshold_seconds /
        # supervision_floor 的 _int_exceeds_float_range 先例 5484fe2ee8e0 /
        # 0de376d7e888）：10**400 形态超长 int 字面量是 int 实例、非 bool、
        # >0，可穿透下方全部既有守卫，落到 return 处 float(cooldown) 抛未
        # 捕获 OverflowError 击穿本函数 docstring 的 D5 读取宽容契约（生产
        # 调用点 admin_monitor 构造与热更新快照刷新均无 try 兜底）——同族
        # 同口径回退缺省 30 并留痕。bool/非 int 恒 False 不参与判定，既有
        # 守卫语义不变。
        if (
            not isinstance(cooldown, (int, float))
            or isinstance(cooldown, bool)
            or (isinstance(cooldown, float) and not math.isfinite(cooldown))
            or cooldown <= 0
            or cls._int_exceeds_float_range(cooldown)
        ):
            cls._warn_reader_once(
                "admin.run_infra_breaker.cooldown_minutes",
                cooldown,
                _logger.warning,
                "admin.run_infra_breaker.cooldown_minutes 非法值 %r"
                "（非正数/bool/非有限浮点/超出 float 可表示范围），"
                "回退缺省 30",
                cooldown,
            )
            cooldown = 30
        return {
            "threshold": int(threshold),
            "cooldown_minutes": float(cooldown),
        }

    @staticmethod
    def is_valid_hhmm(value) -> bool:
        """静态校验 HH:MM 字符串（00:00–23:59），不含回退逻辑。

        供后端设置写入校验与前端校验共用同一格式语义（add-daily-self-review
        「前端与后端双重校验拒绝非法输入」）。
        """
        return isinstance(value, str) and bool(_HHMM_RE.match(value))

    @classmethod
    def _validated_run_at(cls, raw) -> str:
        """校验 ``run_at`` 的 HH:MM 合法性；非法值打 ERROR 并回退缺省 02:00。

        合法格式：``^([01]\\d|2[0-3]):[0-5]\\d\\Z``（00:00–23:59）。None/缺省
        直接回退缺省（不视为错误，读取方默认值语义）；显式提供的非法值记
        ERROR 后回退。所有消费方（self_review 调度、Dashboard 回显）MUST
        经本助手读取生效值，非法配置不会流入调度判定。
        """
        if raw is None:
            return SELF_REVIEW_DEFAULT_RUN_AT
        if isinstance(raw, str) and _HHMM_RE.match(raw):
            return raw
        # 进程级 (键路径, repr(raw)) 一次性去重（code-review item 18f2c8a3f86c，
        # 同 _warn_reader_once 范式）：本助手被 _validate 每 30s 热更新与
        # get_self_review_config（get_admin_config / get_code_review_config 嵌套、
        # code_review 停滞检测等周期路径）反复调用，坏 run_at 在场时同一 ERROR
        # 逐周期重复打印。去重只作用于日志，回退缺省行为不变。
        cls._warn_reader_once(
            "admin.self_review.run_at",
            raw,
            _logger.error,
            "admin.self_review.run_at 非法（应为 HH:MM，如 22:00）：%r，"
            "回退缺省 %s",
            raw,
            SELF_REVIEW_DEFAULT_RUN_AT,
        )
        return SELF_REVIEW_DEFAULT_RUN_AT

    @classmethod
    def effective_stuck_threshold_seconds(cls, config: Dict[str, Any]) -> float:
        """stuck 判定阈值单源派生自 run 超时（design D1/D2/D4）。

        effective_threshold = run_timeout_seconds + STUCK_GRACE_SECONDS（600s）。
        run_timeout_seconds 缺失、非正数、非有限浮点（.nan）或 float 溢出的
        超长整数时回退
        STUCK_FALLBACK_SECONDS（9600s）并打
        WARNING（D4：
        防有人把超时关掉导致恢复永不触发）。旧键
        schedule/admin.stuck_threshold_minutes 不论是否配置都不影响结果（D3 告警）。

        pm_engine.check_blockers 与 admin_monitor 的 stuck 检测 MUST 调用本助手，
        不再各自读取旧键。
        """
        global _STUCK_FALLBACK_WARNED
        cls._maybe_warn_deprecated_stuck_keys(config)
        agents = cls._segment_or_empty(config, "agents")
        rt = agents.get("run_timeout_seconds")
        # bool 排除与 effective_run_timeout_seconds 同口径（code-review item
        # d5c6b590a12b）：bool 是 int 子类，agents.run_timeout_seconds: true
        # 此前通过检查得 float(True)+600=601s 而非文档 9600s 回退，使 stuck/
        # auto-recovery 阈值比其派生源 run 超时（9000s 回退）早约 15 倍触发，
        # 打破单源派生保证。
        # code-review d9e9a238696f：YAML .nan 字面量穿透 isinstance 与 <=0 检查，
        # 阈值得 nan+600，后续超时比较恒 False，stuck/恢复判定永不触发——
        # 非有限浮点与缺失/非正数同口径回退
        # code-review 5484fe2ee8e0：YAML 任意精度整数（10**400 形态超长 int
        # 字面量）穿透 isinstance/bool/非有限/<=0 全部检查后，下方 float(rt)
        # 抛未捕获 OverflowError 使 stuck 周期检测直接崩溃——同族同口径回退
        if (
            not isinstance(rt, (int, float))
            or isinstance(rt, bool)
            or (isinstance(rt, float) and not math.isfinite(rt))
            or rt <= 0
            or cls._int_exceeds_float_range(rt)
        ):
            if not _STUCK_FALLBACK_WARNED:
                _logger.warning(
                    "agents.run_timeout_seconds 缺失、≤0、非有限（.inf/.nan）"
                    "或超出 float 可表示范围，stuck 阈值按 %ss 回退生效"
                    "（=9000 默认超时 + %ss 宽限）；建议显式配置 run_timeout_seconds",
                    STUCK_FALLBACK_SECONDS,
                    STUCK_GRACE_SECONDS,
                )
                _STUCK_FALLBACK_WARNED = True
            return float(STUCK_FALLBACK_SECONDS)
        return float(rt) + STUCK_GRACE_SECONDS

    @classmethod
    def _maybe_warn_deprecated_stuck_keys(cls, config: Dict[str, Any]) -> None:
        """旧键弃用告警，生命周期内只打一次（design D3）。

        schedule.stuck_threshold_minutes / admin.stuck_threshold_minutes 仍可能残留在
        配置中（向后兼容读取不报错），但其值已不再作为 stuck 阈值输入——阈值改为由
        run 超时派生。存在任一旧键时打一次 WARNING 指明新语义。
        """
        global _DEPRECATED_STUCK_WARNED
        if _DEPRECATED_STUCK_WARNED:
            return
        # config 本体同款守卫（code-review item da95c072831b）：非 dict config
        # 按空配置降级，与 _segment_or_empty / _supervision_segment 的既有容错
        # 口径一致——本助手是 effective_stuck_threshold_seconds 的第一站（早于
        # 其 _segment_or_empty 读取），config=None 时此处 config.get 先抛
        # AttributeError，击穿同族「非 dict config 也不再抛 AttributeError」降级。
        config = config if isinstance(config, dict) else {}
        schedule = config.get("schedule")
        # schedule 段与 admin 同款守卫：真值非 dict（如手改 YAML schedule: 3）
        # 按空段降级，否则下方 in 成员测试对标量会 TypeError。
        schedule = schedule if isinstance(schedule, dict) else {}
        # admin 段真值非 dict 时按空段降级（code-review item 06352a414cf4）：
        # 下方 in 成员测试对标量会 TypeError，使 effective_stuck_threshold_seconds
        # 在其自身的 agents 段读取之前就崩溃。
        admin = config.get("admin")
        admin = admin if isinstance(admin, dict) else {}
        if "stuck_threshold_minutes" in schedule or "stuck_threshold_minutes" in admin:
            _logger.warning(
                "检测到已弃用的 stuck_threshold_minutes 配置键（schedule/admin）：stuck 阈值"
                "已改为由 agents.run_timeout_seconds 单源派生（run_timeout + %ss 宽限），"
                "旧键值不再生效",
                STUCK_GRACE_SECONDS,
            )
            _DEPRECATED_STUCK_WARNED = True

    @classmethod
    def _maybe_warn_invalid_night_quiet_window(cls, config: Dict[str, Any]) -> None:
        """night_quiet_window 非法值载入期一次性 lint
        （evo-add-night-window-bool-normalization 1.2）。

        沿 ``_maybe_warn_deprecated_stuck_keys`` 既有模式：进程级去重
        （``_NIGHT_QUIET_WINDOW_LINT_WARNED``，生命周期内只打一次），挂载点
        在配置载入校验之后（``load``/``resolve_config``），使告警早于首个
        守卫消费点（spec：启动早期一次性 WARNING）。合法形态：HH:MM-HH:MM
        （多窗以逗号/分号分隔，各段 end>start）、空串、off、布尔 false
        （与 off 同义，合法禁用态）；布尔 true 与其余不可解析形态告警并指明
        合法形态。合法性判定复用 core.code_fix 解析单源（延迟局部导入——
        config 是 code_fix 的下游依赖，模块顶层导入成环）；缺段不告警（守卫
        缺省窗合法，无静默哑化面）。lint 自身任何失败静默返回，不阻断载入。
        """
        global _NIGHT_QUIET_WINDOW_LINT_WARNED
        if _NIGHT_QUIET_WINDOW_LINT_WARNED:
            return
        config = config if isinstance(config, dict) else {}
        admin = config.get("admin")
        admin = admin if isinstance(admin, dict) else {}
        crf = admin.get("code_review_fix")
        crf = crf if isinstance(crf, dict) else {}
        if "night_quiet_window" not in crf:
            return
        raw = crf.get("night_quiet_window")
        try:
            from .code_fix import (
                _night_quiet_window_disabled,
                _parse_night_quiet_windows,
            )

            invalid = (
                _parse_night_quiet_windows(raw) is None
                and not _night_quiet_window_disabled(raw)
            )
        except Exception:  # noqa: BLE001 — lint 失败不阻断载入
            return
        if not invalid:
            return
        _NIGHT_QUIET_WINDOW_LINT_WARNED = True
        _logger.warning(
            "admin.code_review_fix.night_quiet_window 非法值 %r（须形如 "
            "HH:MM-HH:MM（多窗以逗号分隔）且各段 end>start，off/空串/布尔 "
            "false 关闭），按无窗处理——code-fix 车道/审查跨窗顺延/admin "
            "唤起避让三守卫消费点全部停用",
            raw,
        )

    @classmethod
    def _supervision_segment(cls, config: Dict[str, Any]) -> Optional[dict]:
        """解析 ``timeout_supervision`` 配置段（supervision-timeout-config-consistency）。

        canonical 位置 ``agents.timeout_supervision``；缺省回退旧版顶层
        ``timeout_supervision``（fix-stuck-threshold-unify 遗留，enabled=false 作
        回退开关，与 liveness ``_supervision_settings`` 读取顺序一致）；两处均非
        dict → 返回 None（supervision 未配置）。

        返回的 dict 是 config 内对象：自动对齐分支靠原地改写 absolute_max_seconds
        使内存生效（持久化由 daemon 经既有写路径完成，本模块不直写配置文件）。
        """
        if not isinstance(config, dict):
            return None
        agents = config.get("agents")
        if isinstance(agents, dict):
            sup = agents.get("timeout_supervision")
            if isinstance(sup, dict):
                return sup
        sup = config.get("timeout_supervision")
        if isinstance(sup, dict):
            return sup
        return None

    @classmethod
    def supervision_settings(cls, config: Dict[str, Any]) -> dict:
        """``_supervision_settings`` 的公开复用面（code-review item 6270a96655de）。

        supervision 段归一逻辑的唯一实现在 ``_supervision_settings``；本公开名
        供 liveness 运行时（agent_runner/liveness.py ``_supervision_settings``）
        单源委托消费，取代其原先在方法内平行重实现的整套装归一（原先仅靠注释
        互指对齐，任一单边演进即令运行时读数与校验层结论分叉），不再走下划线
        私名跨模块耦合。
        """
        return cls._supervision_settings(config)

    @classmethod
    def _supervision_settings(cls, config: Dict[str, Any]) -> dict:
        """规范化后的 supervision 段（缺省填充 ``SUPERVISION_DEFAULTS``）。

        段缺失时按缺省（enabled=true + 默认参数）返回——liveness 运行时缺段时
        仍按缺省激活监督（既有语义）。调用方读 ``enabled`` 判定是否启用。
        """
        cfg = dict(SUPERVISION_DEFAULTS)
        sup = cls._supervision_segment(config)
        if sup is not None:
            # 拷全部 SUPERVISION_DEFAULTS 键（code-review item b724b5ae63a4）：
            # 旧实现只拷 enabled/extension_seconds/max_extensions，用户配置的
            # absolute_max_seconds / judge_window 被静默忽略（调用方读到的恒为
            # 硬编码缺省 7200 / 600）——静默覆盖用户配置。改为按键表拷贝；
            # 其中数字键由下方归一层从 sup 单点重取并无条件覆盖（item
            # e5d79d80f32c：第一层对数字键的写入永不生效，b724b5ae63a4 全量
            # 拷键意图已被归一层吸收），故跳过 _SUPERVISION_NUMERIC_KEYS，
            # 仅 enabled 等非数字键从本层生效。
            for key in SUPERVISION_DEFAULTS:
                if key in _SUPERVISION_NUMERIC_KEYS:
                    continue
                if key in sup and sup[key] is not None:
                    cfg[key] = sup[key]
            # 数字键类型归一（code-review item a167cbc7bfe9）：手改配置的脏值
            # （如 max_extensions: "two"）原样拷出后，supervision_floor /
            # supervision_config_floor 的 int()/float() 转换会抛 ValueError，
            # 经 _check_supervision_consistency → _validate 使 load()/热更新
            # 直接失败（报错为 int 解析错误，难以定位）——与本文件「脏值回退
            # 缺省、不中断加载」的 fail-open 哲学相悖。与 _normalize_transient_
            # seconds 同款归一：bool 排除（bool 是 int 子类）、非法回退缺省。
            for key in _SUPERVISION_NUMERIC_KEYS:
                # 回退留痕键路径带段前缀（code-review item dc078eed0db4）：
                # canonical 位置 agents.timeout_supervision（旧顶层回退同段名），
                # 裸键名进日志无法定位段归属。
                cfg[key] = cls._normalize_transient_seconds(
                    sup, key, SUPERVISION_DEFAULTS[key],
                    warn_key=f"timeout_supervision.{key}",
                )
            # enabled 严格 bool 归一（code-review item 6b032f4596e5）：YAML 引号串
            # enabled: "false" 经真值判定恒按启用生效（bool("false") 亦为 True），
            # 监督被意外开启且无日志线索——与同文件 get_admin_config /
            # get_self_review_config 等既有严格 bool 口径一致：非 bool 打 WARNING
            # 并回退 SUPERVISION_DEFAULTS["enabled"]（True）。
            if not isinstance(cfg["enabled"], bool):
                # 进程级一次性去重（code-review item c3d0b4da4ddc，键取
                # (键名, 脏值类型)，脏值类型变化仍告警一次；去重只作用告警
                # 分支，下方回退行为不变）。
                dedup_key = ("timeout_supervision.enabled", type(cfg["enabled"]).__name__)
                if dedup_key not in _SUPERVISION_NON_BOOL_WARNED:
                    _dedup_warn_add(_SUPERVISION_NON_BOOL_WARNED, dedup_key)
                    _logger.warning(
                        "timeout_supervision.enabled 非布尔（%r），回退缺省 %s",
                        cfg["enabled"],
                        SUPERVISION_DEFAULTS["enabled"],
                    )
                cfg["enabled"] = SUPERVISION_DEFAULTS["enabled"]
        return cfg

    @classmethod
    def supervision_floor(
        cls,
        config: Dict[str, Any],
        agent_type: str | None = None,
        extension_budget: int | None = None,
    ) -> Optional[float]:
        """supervision absolute_max 下限的单一派生来源（design supervision-timeout-config-consistency）。

        下限 = 生效 run_timeout_seconds（含 per-agent 覆盖）+ 续期预算 × extension_seconds。
        - 生效超时：``effective_run_timeout_seconds``（``agents.timeout_overrides.<agent_type>``
          覆盖，缺省回退全局 / RUN_TIMEOUT_FALLBACK_SECONDS 兜底）；
        - 续期预算：显式传入的 ``extension_budget``，缺省 ``max(0, max_extensions)``；
          fast-track higher 档由调用方传 ``max_extensions + SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS``
          （liveness 运行时按 spec 档位加成，保持既有加成语义）；
        - extension_seconds / max_extensions / enabled 取 ``agents.timeout_supervision``
          （缺省回退旧顶层 ``timeout_supervision``，再回退 SUPERVISION_DEFAULTS）。

        Returns: 下限秒数（float）；supervision 显式 disabled（enabled=false）时
                 返回 None。段缺失按缺省语义派生（liveness 运行时缺段仍按缺省
                 激活监督）；配置校验层在「缺段 / 未配置 absolute_max_seconds」时
                 由调用方跳过校验。
        """
        settings = cls._supervision_settings(config)
        if not settings["enabled"]:
            return None
        if extension_budget is None:
            extension_budget = max(0, int(settings["max_extensions"]))
        # YAML 任意精度整数防御（code-review item 0de376d7e888，同族先例
        # 5484fe2ee8e0）：extension_seconds / max_extensions 经
        # _normalize_transient_seconds → _normalize_int_value 对超长 int
        # 字面量（10**400 形态——isinstance int、非 bool、正数比较正常）原样
        # 放行，下方 float() 抛未捕获 OverflowError，经 supervision_config_floor
        # 使加载校验（_check_supervision_consistency → _validate）与 liveness
        # 活性下限派生直接崩溃。试转溢出的键按本文件「回退必告警」口径回
        # SUPERVISION_DEFAULTS 并经 _warn_reader_once 留痕一次（进程级去重，
        # 只作用于日志、回退行为不变）。
        if cls._int_exceeds_float_range(settings["extension_seconds"]):
            cls._warn_reader_once(
                "timeout_supervision.extension_seconds",
                settings["extension_seconds"],
                _logger.warning,
                "timeout_supervision.extension_seconds 为超长整数，超出 float "
                "可表示范围，回退缺省 %s",
                SUPERVISION_DEFAULTS["extension_seconds"],
            )
            extension_seconds_raw = SUPERVISION_DEFAULTS["extension_seconds"]
        else:
            extension_seconds_raw = settings["extension_seconds"]
        extension_seconds = max(1.0, float(extension_seconds_raw))
        if cls._int_exceeds_float_range(extension_budget):
            cls._warn_reader_once(
                "timeout_supervision.max_extensions",
                extension_budget,
                _logger.warning,
                "timeout_supervision.max_extensions 派生的续期预算为超长整数，"
                "超出 float 可表示范围，回退缺省 %s",
                SUPERVISION_DEFAULTS["max_extensions"],
            )
            extension_budget = SUPERVISION_DEFAULTS["max_extensions"]
        effective_rt = cls.effective_run_timeout_seconds(config, agent_type)
        floor = float(effective_rt) + float(extension_budget) * extension_seconds
        if not math.isfinite(floor):
            # 乘积溢出防御（code-review item efc683e8b40a，56eecd2ea903 治理的
            # 「inf 使兜底失效」缺陷类）：extension_budget / extension_seconds
            # 为 float 范围内整值浮点归一出的超长 int（如 1.0e306，
            # _normalize_int_value 接受且 float 回转有限，不触发上方溢出守卫）
            # 时乘积为 inf——floor=inf 会被 _check_supervision_consistency 自动
            # 对齐抬升为 .inf 并经 _SUPERVISION_LAST_ALIGNED 待持久化，下一轮起
            # absolute_max 按「未配置」口径放行，supervision 无条件终止兜底静默
            # 失效。按「回退必告警」口径留痕一次（进程级去重只作用于日志），
            # 回退 SUPERVISION_DEFAULTS 预算重派生有限下限。
            cls._warn_reader_once(
                "timeout_supervision.extension_budget",
                extension_budget,
                _logger.warning,
                "timeout_supervision 续期预算派生溢出（max_extensions=%r × "
                "extension_seconds=%r 超出 float 可表示范围），回退缺省预算 "
                "%s×%s 重派生下限",
                extension_budget,
                extension_seconds,
                SUPERVISION_DEFAULTS["max_extensions"],
                SUPERVISION_DEFAULTS["extension_seconds"],
            )
            floor = (
                float(effective_rt)
                + float(SUPERVISION_DEFAULTS["max_extensions"])
                * float(SUPERVISION_DEFAULTS["extension_seconds"])
            )
        return floor

    @classmethod
    def supervision_config_floor(cls, config: Dict[str, Any]) -> Optional[float]:
        """配置校验层全部署最大可达下限（supervision-timeout-config-consistency）。

        下限 = max(全局 run_timeout_seconds, agents.timeout_overrides 全部值)
              + (max_extensions + SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS) × extension_seconds
        - ``+2`` 覆盖 fast-track higher 档运行时加成：仅按基础预算（如 18600s）
          时，该档运行时仍需 22200s（liveness 按档位加 2 次续期），会再次命中
          同文案 ERROR，「消除 ERROR 复发」目标落空（实测依据见 proposal）；
        - 与既有保守口径同源：SUPERVISION_DEFAULTS 7200（= 4×1800）与模板 16200
          （= 9000 + 4×1800）均按「最大可达续期预算」取值，本函数把手写常数改
          为派生，MUST NOT 下调保守性；
        - ``supervision-judge`` 覆盖不参与（内部轻量判定子进程，非长 run，不参与
          absolute_max 派生，见 TIMEOUT_OVERRIDE_KEYS 注释）。

        Returns: 下限秒数；supervision 未启用（enabled=false）或缺段时返回 None（不校验）。
        """
        sup = cls._supervision_segment(config)
        if sup is None:
            return None
        # enabled 经 _supervision_settings 严格 bool 归一后判定（code-review
        # item 6b032f4596e5）：不再直读原始段真值——引号串 "false" 等非 bool
        # 脏值在此处同样回退缺省，不会按启用路径误入下限校验甚至 fail-fast。
        settings = cls._supervision_settings(config)
        if not settings["enabled"]:
            return None
        budget = max(0, int(settings["max_extensions"])) + SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS
        max_effective = cls.effective_run_timeout_seconds(config, None)
        max_agent = None
        for at in cls.normalize_timeout_overrides(config):
            if at == "supervision-judge":
                continue
            rt = cls.effective_run_timeout_seconds(config, at)
            if rt > max_effective:
                max_effective, max_agent = rt, at
        return cls.supervision_floor(config, agent_type=max_agent, extension_budget=budget)

    @classmethod
    def effective_supervision_absolute_max_seconds(cls, config: Dict[str, Any]) -> Optional[float]:
        """timeout_supervision.absolute_max_seconds 的生效值（含联动兜底，design D5）。

        enabled=true 时：配置值 MUST ≥ 配置校验层下限（supervision_config_floor），
        否则打 ERROR 并按该下限兜底返回。enabled=false 或段缺失：返回 None（不启用
        supervision，不校验）。absolute_max 未配置：返回 None（由消费方按各自默认
        处理，本护栏只约束显式值）。

        agent_runner 的 supervision 激活路径 MUST 调本助手读取兜底值，而非直读原始配置。
        一致性校验（自动对齐 / fail-fast）见 ``_check_supervision_consistency``，本助手
        只读不写，供运行期（runner.py）查询生效值。
        """
        floor = cls.supervision_config_floor(config)
        if floor is None:
            return None
        sup = cls._supervision_segment(config) or {}
        configured = sup.get("absolute_max_seconds")
        # code-review 56eecd2ea903：YAML .nan/.inf 字面量穿透 isinstance 校验，
        # NaN 与 floor 的 < 比较恒 False，NaN 会被当生效值返回，下游 absolute_max
        # 超时比较恒 False，supervision 的无条件终止兜底失效——非有限浮点与
        # 未配置同口径返回 None（消费方按各自默认），与 effective_stuck_threshold_seconds
        # 的 .nan 防御（code-review d9e9a238696f）同款范式。
        # bool 排除（code-review item f51507dd0a2a）：bool 是 int 子类，
        # false=0 / true=1 会进入下方下限比较被当作合法数值——与 _num /
        # _normalize_int_value 等同文件数值读取的 bool 护栏同口径，按未配置
        # 处理返回 None。
        if isinstance(configured, bool):
            return None
        if not isinstance(configured, (int, float)) or (
            isinstance(configured, float) and not math.isfinite(configured)
        ):
            return None
        # code-review 6668b5546907：YAML 任意精度整数（10**400 形态超长 int
        # 字面量）穿透上方 isinstance/非有限浮点守卫后 float(configured) 抛
        # 未捕获 OverflowError——与 5484fe2ee8e0 既有同族防御同口径，超长 int
        # 按未配置口径返回 None（消费方按各自默认处理）。
        if cls._int_exceeds_float_range(configured):
            return None
        if float(configured) < float(floor):
            # 独立去重标记（code-review item bbfc01b9388a）：运行时下限兜底 ERROR
            # 与 _check_supervision_consistency 的对齐 ERROR 此前共用同一个全局
            # 标记，先触发者会让另一个在整个进程生命周期内静默——真实运行时兜底
            # 可能因早前一次加载已对齐而不留任何痕迹。改用各自的标记。
            global _SUPERVISION_RUNTIME_FLOOR_WARNED
            floor_int = int(floor) if float(floor).is_integer() else float(floor)
            if not _SUPERVISION_RUNTIME_FLOOR_WARNED:
                _logger.error(
                    "timeout_supervision.absolute_max_seconds=%s 低于配置校验层下限 %s"
                    "（max(生效超时) + (max_extensions + %s)×extension_seconds），按 %s 兜底"
                    "生效（supervision 不会先于墙钟终止运行）",
                    configured,
                    floor_int,
                    SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS,
                    floor_int,
                )
                _SUPERVISION_RUNTIME_FLOOR_WARNED = True
            return float(floor)
        return float(configured)

    @classmethod
    def _check_supervision_consistency(cls, config: Dict[str, Any]) -> None:
        """supervision absolute_max 与配置校验层下限的一致性校验（design D5 升级）。

        absolute_max_seconds < 配置校验层下限（supervision_config_floor）时：
        - 默认（``agents.timeout_supervision.auto_align`` 缺省 true）：ERROR 留痕
          （含两侧值、配置层下限、两条修正建议）→ 把 absolute_max 抬升至下限
          （内存生效，供 daemon 经写路径持久化）；MUST NOT 抛异常，保证启动与
          热更新均可继续；
        - auto_align 显式关闭：fail-fast 抛 ValueError——启动/加载失败；热更新沿
          既有 try/except + resolve_config_into「失败不触碰旧 dict」语义拒绝新
          配置、保留旧值，daemon 不退出。

        顺序约定：自动对齐分支先执行，仅当其被显式关闭时才进入阻断分支——两者
        不同时生效。持久化 MUST 复用 core.dashboard.data.write_config（受管键
        白名单 + 原子写 + 配置头注释），由 daemon（fenixd.py）在 resolve_config
        后调用；本模块 MUST NOT 直接写配置文件。
        """
        # 对齐记录按次清零（code-review item c0436bc5e566）：_SUPERVISION_LAST_ALIGNED
        # 若只在对齐分支赋值，不需要对齐的验证 pass 会保留上次记录——不消费该
        # 记录的读方可把过时值带给 daemon 热重载，覆盖用户显式配置的更高
        # absolute_max_seconds。入口先复位：本 pass 未走对齐分支即恒为 None，
        # take_supervision_alignment() 不会读到陈旧值。
        global _SUPERVISION_LAST_ALIGNED
        _SUPERVISION_LAST_ALIGNED = None
        floor = cls.supervision_config_floor(config)
        if floor is None:
            return  # supervision 未启用（enabled=false / 段缺失）：不校验
        sup = cls._supervision_segment(config)
        if sup is None:
            return
        configured = sup.get("absolute_max_seconds")
        # bool 排除（code-review item f51507dd0a2a）：bool 是 int 子类，
        # false=0 / true=1 会进入下方下限比较——false 触发自动对齐把用户显式
        # 布尔值静默改写为下限并待持久化，auto_align=false 时直接拒绝加载。
        # 按未配置口径跳过校验，并按「回退必告警」经进程级去重留痕一次。
        if isinstance(configured, bool):
            dedup_key = ("agents.timeout_supervision.absolute_max_seconds", "bool")
            if dedup_key not in _SUPERVISION_NON_BOOL_WARNED:
                _dedup_warn_add(_SUPERVISION_NON_BOOL_WARNED, dedup_key)
                _logger.warning(
                    "agents.timeout_supervision.absolute_max_seconds 布尔值 %r"
                    "（应为数值秒数），按未配置处理跳过下限校验，消费方按各自"
                    "默认生效",
                    configured,
                )
            return
        # code-review 56eecd2ea903：非有限浮点（.nan/.inf）与未配置同口径不校验，
        # 防 NaN 穿透 >= 比较误入对齐/fail-fast 分支产生「低于下限」的误导性诊断
        if not isinstance(configured, (int, float)) or (
            isinstance(configured, float) and not math.isfinite(configured)
        ):
            return  # 未配置显式 absolute_max（含 .nan/.inf）：由消费方按各自默认处理，不校验
        # code-review 6668b5546907：YAML 任意精度整数（10**400 形态超长 int
        # 字面量）穿透上方 isinstance/非有限浮点守卫后 float(configured) 抛
        # 未捕获 OverflowError（daemon 启动 load() 与 30s 热更新校验直接失败
        # 且报错难定位）——与 5484fe2ee8e0 既有同族防御同口径，按未配置口径
        # 不校验。
        if cls._int_exceeds_float_range(configured):
            return
        if float(configured) >= float(floor):
            return  # 一致（含自动对齐后再次校验）
        # 严格 bool 归一（code-review item 6fad622be56a）：引号串
        # auto_align: "false" 真值恒为 True，not 判定不成立会让用户显式要求的
        # fail-fast（拒绝加载、保留旧值）被静默跳过、落入自动对齐分支且无告警
        # 留痕——与 _supervision_settings 的 enabled 同款归一（code-review item
        # 6b032f4596e5）：非 bool 打 WARNING 并按缺省 True（自动对齐）处理。
        auto_align = sup.get("auto_align", True)
        if not isinstance(auto_align, bool):
            # 进程级一次性去重（code-review item c3d0b4da4ddc，键取
            # (键名, 脏值类型)，脏值类型变化仍告警一次；去重只作用告警
            # 分支，下方按缺省 True 处理的行为不变）。
            dedup_key = ("agents.timeout_supervision.auto_align", type(auto_align).__name__)
            if dedup_key not in _SUPERVISION_NON_BOOL_WARNED:
                _dedup_warn_add(_SUPERVISION_NON_BOOL_WARNED, dedup_key)
                _logger.warning(
                    "agents.timeout_supervision.auto_align 非布尔（%r），"
                    "按缺省 True（自动对齐）处理",
                    auto_align,
                )
            auto_align = True
        if not auto_align:
            raise ValueError(
                "timeout_supervision.absolute_max_seconds=%s 低于配置校验层下限 %s"
                "（= max(生效超时) + (max_extensions + %s)×extension_seconds），且 auto_align "
                "已显式关闭：拒绝加载。修正建议：① 抬升 absolute_max_seconds 至 %s 以上；"
                "或 ② 下调 agents.run_timeout_seconds / agents.timeout_overrides 以保住显式硬上限"
                % (
                    configured,
                    floor,
                    SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS,
                    floor,
                )
            )
        # 默认自动对齐：ERROR 留痕 + 内存抬升（持久化由 daemon 经写路径完成）
        # （_SUPERVISION_LAST_ALIGNED 已在函数入口声明 global 并复位）
        global _SUPERVISION_BOUNDS_WARNED
        aligned_value = int(floor) if float(floor).is_integer() else float(floor)
        if not _SUPERVISION_BOUNDS_WARNED:
            _logger.error(
                "timeout_supervision.absolute_max_seconds=%s 低于配置校验层下限 %ss"
                "（= max(生效超时) + (max_extensions + %s)×extension_seconds）：默认自动对齐，"
                "absolute_max 抬升至 %ss 并持久化。修正建议：① 抬升 absolute_max_seconds（保"
                "显式硬上限）；或 ② 下调 agents.run_timeout_seconds / agents.timeout_overrides"
                "（保住 %ss 级硬上限）",
                configured,
                aligned_value,
                SUPERVISION_FAST_TRACK_EXTRA_EXTENSIONS,
                aligned_value,
                configured,
            )
            _SUPERVISION_BOUNDS_WARNED = True
        sup["absolute_max_seconds"] = aligned_value  # 内存生效
        _SUPERVISION_LAST_ALIGNED = float(floor)

    @classmethod
    def take_supervision_alignment(cls) -> Optional[float]:
        """读取并复位最近一次「自动对齐」抬升到的下限（消费即复位，供 daemon 持久化）。

        校验层自动对齐时写入、daemon 在 resolve_config / resolve_config_into 后
        消费：返回该下限则调用方应经既有写路径把 absolute_max 落盘；返回 None
        表示本次加载未发生对齐（无持久化必要）。进程级记录，恒反映最新校验的
        配置；未消费的残留会被下一次 _validate 对齐覆盖。
        """
        global _SUPERVISION_LAST_ALIGNED
        value = _SUPERVISION_LAST_ALIGNED
        _SUPERVISION_LAST_ALIGNED = None
        return value

    @classmethod
    def normalize_timeout_overrides(cls, config: Dict[str, Any]) -> Dict[str, int]:
        """校验并规范化 ``agents.timeout_overrides``（逐键：非法键值忽略 + ERROR）。

        per-agent-timeout-override（design D3 / spec 3.1）：
        - 键 ∈ TIMEOUT_OVERRIDE_KEYS（KNOWN_AGENT_TYPES 全集 + repair +
          supervision-judge，随 agents.models 角色集动态扩大）；
        - agent run 键值须为 ≥300 整数（低于下限会截断正常长 run）；
          supervision-judge 键值须为 ≥1 整数（内部轻量判定，不受 300 下限约束）；
          整值浮点（如 ``900.0``）按整数接受（code-review item 01ae33baf2e6，
          与 _normalize_transient_seconds 同口径；is_integer() 对 .nan/.inf 恒
          False，非有限浮点同被拒）；
        - 非法键值**整条忽略**（该键回退全局默认）并打 ERROR，其余合法键正常生效；
          进程不得崩溃（调用方容错）。ERROR 经进程级 (键名, repr(值)) 一次性去重
          （见 _TIMEOUT_OVERRIDE_INVALID_WARNED），坏键在场时只在首次告警。

        Returns: 规范化后的覆盖表 {agent_type: seconds}。缺省/非 dict/空 → {}。
        """
        agents = cls._segment_or_empty(config, "agents")
        raw = agents.get("timeout_overrides")
        if not isinstance(raw, dict):
            if raw:
                # 真值非 dict（如手改 YAML ``timeout_overrides: abc``）时全部
                # per-agent 超时覆盖被忽略、回退全局超时——按 _TIMEOUT_OVERRIDE_
                # INVALID_WARNED 范式 ERROR 一次性留痕（code-review item
                # 82e5b147074a，对照 _warn_backoff_schedule_fallback「回退必告警」；
                # 本函数下方三处非法键值告警均已去重，唯此分支漏配）。键缺失/None
                # 与空 dict 属正常缺省语义，不打日志噪声。去重只作用于日志，
                # 回退 {} 行为不变；本函数经 supervision_config_floor 与派发链
                # 高频调用，留痕必须走既有去重范式。
                dedup_key = ("agents.timeout_overrides", type(raw).__name__)
                if dedup_key not in _TIMEOUT_OVERRIDE_INVALID_WARNED:
                    _dedup_warn_add(_TIMEOUT_OVERRIDE_INVALID_WARNED, dedup_key)
                    _logger.error(
                        "agents.timeout_overrides 真值非 dict（%s），全部 per-agent "
                        "超时覆盖被忽略、回退全局超时；其余配置照常生效",
                        type(raw).__name__,
                    )
            return {}
        if not raw:
            return {}
        out: Dict[str, int] = {}
        for key, val in raw.items():
            # 三处 ERROR 均只在告警分支去重（code-review item 343d2ec54938）：
            # 忽略/回退行为不变，同一 (键名, 值) 重复出现不再逐周期刷屏。
            if key not in cls.TIMEOUT_OVERRIDE_KEYS:
                dedup_key = (key, None)
                if dedup_key not in _TIMEOUT_OVERRIDE_INVALID_WARNED:
                    _dedup_warn_add(_TIMEOUT_OVERRIDE_INVALID_WARNED, dedup_key)
                    _logger.error(
                        "agents.timeout_overrides 键 %r 非法（应为 %s 之一），"
                        "该键被忽略并回退全局默认",
                        key,
                        sorted(cls.TIMEOUT_OVERRIDE_KEYS),
                    )
                continue
            # 整值浮点按整数接受（code-review item 01ae33baf2e6）：与
            # _normalize_transient_seconds / get_run_infra_breaker_config 同口径，
            # YAML `900.0`（整值浮点）不再被判非法整条忽略并静默回退全局超时。
            # is_integer() 对 .nan/.inf 恒 False，非有限浮点同被拒。
            if (
                isinstance(val, bool)
                or not isinstance(val, (int, float))
                or (isinstance(val, float) and not val.is_integer())
            ):
                dedup_key = (key, repr(val))
                if dedup_key not in _TIMEOUT_OVERRIDE_INVALID_WARNED:
                    _dedup_warn_add(_TIMEOUT_OVERRIDE_INVALID_WARNED, dedup_key)
                    _logger.error(
                        "agents.timeout_overrides.%s=%r 非法（应为整数秒），"
                        "该键被忽略并回退全局默认",
                        key,
                        val,
                    )
                continue
            min_allowed = 1 if key == "supervision-judge" else cls.TIMEOUT_OVERRIDE_MIN_SECONDS
            if val < min_allowed:
                dedup_key = (key, repr(val))
                if dedup_key not in _TIMEOUT_OVERRIDE_INVALID_WARNED:
                    _dedup_warn_add(_TIMEOUT_OVERRIDE_INVALID_WARNED, dedup_key)
                    _logger.error(
                        "agents.timeout_overrides.%s=%s 低于下限 %ss，" "该键被忽略并回退全局默认",
                        key,
                        val,
                        min_allowed,
                    )
                continue
            # YAML 任意精度整数防御（code-review item 5484fe2ee8e0，与
            # .inf/.nan 同族口径）：超长 int 字面量（如 10**400 形态）穿透
            # 上方类型/下限检查后，会在消费点 float()（effective_run_timeout_
            # seconds / judge_timeout_seconds）抛未捕获 OverflowError 使派发
            # 主链路崩溃——试转溢出按同族非法值整条忽略并 ERROR 留痕（同一
            # 去重范式），进程不崩溃、该键回退全局默认。
            if cls._int_exceeds_float_range(val):
                dedup_key = (key, repr(val))
                if dedup_key not in _TIMEOUT_OVERRIDE_INVALID_WARNED:
                    _dedup_warn_add(_TIMEOUT_OVERRIDE_INVALID_WARNED, dedup_key)
                    _logger.error(
                        "agents.timeout_overrides.%s 为 %d 位数字的超长整数，"
                        "超出 float 可表示范围，该键被忽略并回退全局默认",
                        key,
                        len(str(val)),
                    )
                continue
            out[key] = int(val)
        return out

    @classmethod
    def effective_run_timeout_seconds(
        cls, config: Dict[str, Any], agent_type: str | None = None
    ) -> float:
        """agent run 的生效超时（per-agent-timeout-override spec 3.1/3.2）。

        解析顺序 MUST：``agents.timeout_overrides.<agent_type>`` 存在且合法时取覆盖值，
        否则回退 ``agents.run_timeout_seconds`` 全局默认；全局缺失/非正数/非有限浮点
        （.inf/.nan）/float 溢出的任意精度整数回退 RUN_TIMEOUT_FALLBACK_SECONDS（9000）。

        覆盖 MUST 适用于 TIMEOUT_OVERRIDE_AGENT_TYPES 全部键（KNOWN_AGENT_TYPES
        全集 + repair，含 implementer、verifier、planner-plan、planner-judge、
        fast-track、repair、administrator、self-review、spec-review、dispute-judge、
        code-review、code-fix；经 _execute_agent 与 _run_agent 统一路径生效）。

        注意：supervision-judge 键不在此处生效（那是 liveness judge 子进程超时，
        经 ``judge_timeout_seconds`` 读取，不参与 absolute_max 派生）。
        """
        global _RUN_TIMEOUT_FALLBACK_WARNED
        overrides = cls.normalize_timeout_overrides(config)
        if agent_type and agent_type in overrides:
            return float(overrides[agent_type])
        # 段入口经 _segment_or_empty 归一（code-review item 3a51f7bf0267）：
        # `or {}` 对真值非 dict（如 agents: [1]）不回落，下方 .get 抛
        # AttributeError，与 effective_stuck_threshold_seconds 同口径降级。
        agents = cls._segment_or_empty(config, "agents")
        rt = agents.get("run_timeout_seconds")
        # bool 排除（d5c6b590a12b）与非有限浮点回退（5b7fe2708100：YAML .inf
        # 字面量穿透 rt > 0 检查直通生效，墙钟永不触发，且经
        # supervision_config_floor 把 absolute_max 对齐成 inf 请求持久化自传播）
        # 均与 effective_stuck_threshold_seconds（d9e9a238696f）同键同口径。
        # 任意精度整数同族回退（5484fe2ee8e0：10**400 形态超长 int 字面量穿透
        # isinstance/bool/非有限/<=0 全部检查后，下方 float(rt) 抛未捕获
        # OverflowError 直接崩溃）。
        if (
            not isinstance(rt, (int, float))
            or isinstance(rt, bool)
            or (isinstance(rt, float) and not math.isfinite(rt))
            or rt <= 0
            or cls._int_exceeds_float_range(rt)
        ):
            if not _RUN_TIMEOUT_FALLBACK_WARNED:
                _logger.warning(
                    "agents.run_timeout_seconds 缺失、≤0、非有限（.inf/.nan）"
                    "或超出 float 可表示范围，run 超时按 %ss 回退生效；"
                    "建议显式配置合法的 run_timeout_seconds",
                    RUN_TIMEOUT_FALLBACK_SECONDS,
                )
                _RUN_TIMEOUT_FALLBACK_WARNED = True
            return float(RUN_TIMEOUT_FALLBACK_SECONDS)
        return float(rt)

    @classmethod
    def judge_timeout_seconds(cls, config: Dict[str, Any], default: float = 120) -> float:
        """liveness 活性判定 judge 子进程超时（spec per-agent-timeout-override 3.3）。

        读取 ``agents.timeout_overrides.supervision-judge``（缺省回退 120 秒常量）。
        该值不参与 absolute_max 派生。非法/缺失时回退 default。
        """
        overrides = cls.normalize_timeout_overrides(config)
        val = overrides.get("supervision-judge")
        if val is not None:
            return float(val)
        try:
            return float(default)
        except (TypeError, ValueError):
            return 120.0

    @classmethod
    def reset_stuck_threshold_state(cls) -> None:
        """重置弃用/兜底/回退/未知键告警的生命周期去重标记（供测试与 daemon 重启隔离）。

        正常 daemon 生命周期内只打一次；单测需多次验证「首次告警 / 二次静默」时显式重置。
        """
        global _DEPRECATED_STUCK_WARNED, _SUPERVISION_BOUNDS_WARNED, _SUPERVISION_LAST_ALIGNED
        global _SUPERVISION_RUNTIME_FLOOR_WARNED
        global _RUN_TIMEOUT_FALLBACK_WARNED, _STUCK_FALLBACK_WARNED
        global _NIGHT_QUIET_WINDOW_LINT_WARNED
        _DEPRECATED_STUCK_WARNED = False
        _SUPERVISION_BOUNDS_WARNED = False
        _SUPERVISION_RUNTIME_FLOOR_WARNED = False
        _RUN_TIMEOUT_FALLBACK_WARNED = False
        _STUCK_FALLBACK_WARNED = False
        # night_quiet_window 载入期 lint 去重标记（code-review item 0092d7545e7e
        # 补漏）：与其余「进程级一次性告警」标记同语义，纳入本隔离清单，
        # 使测试可重复验证「首次告警 / 二次静默」。
        _NIGHT_QUIET_WINDOW_LINT_WARNED = False
        _SUPERVISION_LAST_ALIGNED = None
        _UNKNOWN_AGENT_MODEL_KEYS_WARNED.clear()
        _SEGMENT_DIRTY_WARNED.clear()
        _UNKNOWN_PROVIDER_REF_WARNED.clear()
        _UNRESOLVED_CHAIN_MODEL_WARNED.clear()
        _VALIDATE_SOFT_WARNED.clear()
        # supervision 非 bool 回退 WARNING 去重集合（code-review item
        # c3d0b4da4ddc）：与本清单各去重集合同属「进程级一次性告警」语义，
        # 漏清会让前一用例留在集合中的 (键名, 脏值类型) 键压制后续用例对
        # enabled / auto_align 脏值的首告警断言。
        _SUPERVISION_NON_BOOL_WARNED.clear()
        _TRANSIENT_BACKOFF_FALLBACK_WARNED.clear()
        _TIMEOUT_OVERRIDE_INVALID_WARNED.clear()
        # verify 段正整数键去重集合（code-review item 83732e1a3117）：与上方 8 个
        # 去重集合同属「进程级一次性告警」语义，漏清会让前一用例留在集合中的
        # (键, repr(值)) 键压制后续用例对 verify 段键的首告警断言。
        _VERIFY_POSITIVE_INT_WARNED.clear()
        _CONFIG_READER_WARNED.clear()
        # dsh 协议守卫告警标记（code-review item 1ff17e93f028）：同为「进程级
        # 去重、不重复刷屏」语义的类属性，纳入本助手隔离清单，使测试可重复
        # 验证「首次告警 / 二次静默」，与其他标记口径一致。
        cls._DSH_PROTOCOL_WARNED = False

    @classmethod
    def effective_auto_archive_threshold(cls, config: Dict[str, Any], default: int = 50) -> int:
        """archive.auto_threshold 的生效值（非负整数；0 = 禁用）。

        D5：非法值（非整数 / 负数 / bool；整值浮点按整数接受，item
        c7154d400156）记日志并回落默认 50，且不阻塞加载。
        所有消费方（daemon 自动归档检查、dashboard 设置回显）MUST 调本助手读取
        生效值，而非直读原始配置——保证非法值不会流入归档判定。
        """
        archive = cls._segment_or_empty(config, "archive")
        at = archive.get("auto_threshold")
        if at is None:
            return default
        # 归一收敛 _normalize_int_value（code-review item c7154d400156，对齐
        # get_context_cost_per_turn_threshold / _positive_int_reader 同族口径）：
        # 整值浮点（100.0）按整数接受——YAML 整值浮点旧被判非法回落默认 50、
        # 配置实际失效（同值无声偏差先例见 context_cost_per_turn_threshold 注释）；
        # bool/负数/非整值浮点/非数值仍回落默认并经 _warn_reader_once 留痕——
        # 归一结果与原值不等即非法回落，整值浮点数值相等（50 == 50.0）静默
        # 接受不告警（positive=False：0=禁用仍合法）。
        normalized = cls._normalize_int_value(at, default, positive=False)
        if normalized != at:
            cls._warn_reader_once(
                "archive.auto_threshold",
                at,
                _logger.error,
                "archive.auto_threshold 非法（应为非负整数，0=禁用）：%r，回落默认 %s",
                at,
                default,
            )
            return default
        return normalized

    @classmethod
    def get_knowledge_config(cls, config: Dict[str, Any]) -> Dict[str, Any]:
        """读取 ``knowledge`` 段生效值（add-knowledge-atlas task 1.1）。

        返回 ``{"enabled": bool}``：
        - enabled 缺省 True（真相源默认开启）；
        - 显式 bool 原样生效；
        - 非法值（非 bool）记 ERROR 告警并回退 True（spec「非法值回退 true 并
          告警」，宽松校验不阻塞加载与热更新，对齐 archive.auto_threshold 哲学）。

        所有消费方（归档蒸馏派发、dashboard 页签禁用态回显）MUST 调本助手读取
        生效值，而非直读原始配置——保证非法值不会流入派发判定。
        """
        knowledge = cls._segment_or_empty(config, "knowledge")
        enabled = knowledge.get("enabled")
        if enabled is None:
            return {"enabled": True}
        if not isinstance(enabled, bool):
            cls._warn_reader_once(
                "knowledge.enabled",
                enabled,
                _logger.error,
                "knowledge.enabled 非法（应为布尔）：%r，回退缺省 true；"
                "其余配置照常生效",
                enabled,
            )
            return {"enabled": True}
        return {"enabled": enabled}

    @classmethod
    def get_knowledge_model(cls, config: Dict[str, Any]) -> "str | None":
        """读取 ``knowledge.model`` 蒸馏车道显式裸模型名
        （evo-distill-model-name-fallback 1.1）。

        蒸馏车道此前无任何模型配置键：spawn 不传 ``--model``，生效模型名由
        claude CLI 按宿主 env 别名（``ANTHROPIC_DEFAULT_*_MODEL``）解析——
        宿主 settings.json 毒化（带 ``[1M]`` 后缀）时蒸馏 run 恒死于
        unrecognized_model。本键给蒸馏车道显式传名的配置入口（隔离宿主别名）。

        返回裸模型名 str；None = 回退现行为（spawn 不传名）：
        - 键缺失 / None：回退 None 并 WARNING（design 口径「未配置/非法/空值
          回退必告警」——提示蒸馏车道仍裸奔在宿主别名解析下）；
        - 非空 str：strip 后非空才生效（strip 后空串按空值回退）；
        - 非法类型 / 空值：WARNING 后回退 None。
        告警经 _warn_reader_once 进程级去重（30s 热更新不刷屏，回退行为不变）。

        所有消费方（蒸馏 spawn 显式传名）MUST 经本助手读取生效值，而非直读
        原始配置——保证非法值不流入 spawn 参数。
        """
        knowledge = cls._segment_or_empty(config, "knowledge")
        val = knowledge.get("model")
        if val is None:
            cls._warn_reader_once(
                "knowledge.model",
                None,
                _logger.warning,
                "knowledge.model 未配置：蒸馏 spawn 不传显式模型名，生效名由"
                "宿主 ANTHROPIC_DEFAULT_*_MODEL 别名解析（宿主 settings 毒化"
                "时蒸馏 run 恒死于 unrecognized_model）；建议配置裸模型名隔离",
            )
            return None
        if isinstance(val, str) and val.strip():
            return val.strip()
        cls._warn_reader_once(
            "knowledge.model",
            val,
            _logger.warning,
            "knowledge.model 非法值 %r（应为非空字符串），回退现行为"
            "（spawn 不传显式模型名）",
            val,
        )
        return None

    @classmethod
    def get_impl_code_review_enabled(cls, config: Dict[str, Any]) -> bool:
        """读取 ``verify.impl_code_review`` 开关（impl-code-review-gate）。

        严格 bool 语义：仅当值为 Python ``True`` 时返回 True；值为 ``False``、
        缺失、类型非法（int/str/None 等）、或 ``verify`` 节缺失/非 dict 时一律
        返回 False（fail-open，脏值不中断派发）。

        该键支持用户级默认 + 项目级覆盖（合并由既有 ``resolve_config`` 深合并
        完成），本读取器只看合并后的结果。
        """
        # verify 段归一统一走 _segment_or_empty（code-review item fa432f912635）：
        # 段缺失静默、真值非 dict 记 ERROR（进程级一次性去重）并按空段降级，
        # 与本文件其他段读取器同口径；空段下键读取回退缺省，返回语义不变。
        verify = cls._segment_or_empty(config, "verify")
        val = verify.get("impl_code_review")
        return val is True  # 严格 bool：1/"yes" 等非 bool 一律不算

    @classmethod
    def _positive_int_reader(cls, config: Dict[str, Any], key: str, default: int) -> int:
        """verify 段正整数键读取助手（get_impl_code_review_* 正整数同族共用）。

        接受**正整数 int** 及整值浮点（``300.0`` 按整数接受，code-review item
        4a67fbffa917，与 _normalize_transient_seconds / _stale_selfheal_positive_int
        同口径）（``bool`` 是 int 子类，显式排除）；其余（键缺失 / verify 节缺失
        或非 dict / str / 非整值浮点 / ``<= 0`` / 超出 float 可表示范围的超长
        整数）一律回退缺省（fail-open，脏值
        不中断派发）。「配置了但非法」的值回退前打 WARNING 留痕（进程级一次性
        去重，同 _TRANSIENT_BACKOFF_FALLBACK_WARNED 范式；键缺失/None 静默回退，
        不打日志噪声），不再静默替换。

        注意：经本助手读取的键 MUST NOT 进入 ``resolve_config`` 的缺省填充列表
        ——缺省只由各读取器单点提供（与 ``get_impl_code_review_enabled`` 同款，
        避免 defaults 与读取器缺省双源漂移）。
        """
        # verify 段归一统一走 _segment_or_empty（code-review item fa432f912635，
        # 与 get_impl_code_review_enabled 同口径）；空段下键读取回退缺省。
        verify = cls._segment_or_empty(config, "verify")
        val = verify.get(key)
        # bool 是 int 子类须显式排除（True 否则按整数 1 生效）；排除后 bool 脏值
        # 不再先于告警分支静默回缺省，而是与 str / 非整值浮点同落入下方
        # 「配置了但非法」去重 WARNING 再回缺省（code-review item 4834d39b25d3，
        # 消除实现与 docstring「回退前打 WARNING 留痕」承诺的口径分叉）。
        # 超长整数同不入放行分支（code-review item 2f321cb00f5c，同族先例
        # 5484fe2ee8e0）：YAML 10**400 形态 int 是正整数、穿透类型与正数守卫，
        # 原样直入消费点（maintenance_runs proc.communicate(timeout=…)）在
        # subprocess 内部 time.monotonic()+timeout 处抛未捕获 OverflowError，
        # 车道被 except BaseException 收口成 unavailable——溢出值与上述脏值
        # 同口径落入下方去重 WARNING 再回缺省。
        if (
            not isinstance(val, bool)
            and isinstance(val, int)
            and val > 0
            and not cls._int_exceeds_float_range(val)
        ):
            return val
        # 整值浮点按整数接受（code-review item 4a67fbffa917）：YAML ``300.0``
        # 解析为 float，旧实现判非法静默回缺省；.nan/.inf 的 is_integer() 恒
        # False，自然落入下方非法分支（bool 恒非 float，同落入告警分支）。
        if isinstance(val, float) and val.is_integer() and val > 0:
            return int(val)
        # 「配置了但非法」回退缺省前 WARNING 留痕（违背「回退必告警」哲学的
        # 旧静默路径，对照 _warn_backoff_schedule_fallback）；进程级去重防 30s
        # 热更新刷屏。
        if val is not None:
            dedup_key = ("verify." + key, repr(val))
            if dedup_key not in _VERIFY_POSITIVE_INT_WARNED:
                _dedup_warn_add(_VERIFY_POSITIVE_INT_WARNED, dedup_key)
                _logger.warning(
                    "verify.%s 非法值 %r（应为正整数），回退缺省 %s",
                    key,
                    val,
                    default,
                )
        return default

    @classmethod
    def _whitelist_str_reader(
        cls,
        config: Dict[str, Any],
        key: str,
        choices: tuple,
        default: str,
        log_invalid: bool = False,
    ) -> str:
        """verify 段白名单字符串键读取助手（get_impl_code_review_* 枚举同族共用）。

        键值恰为 ``choices`` 之一才生效；其余取值（缺失 / verify 节缺失或非
        dict / 大小写不匹配 / 非 str / 空串）一律回退缺省（fail-open，脏值不
        中断派发）。``log_invalid=True`` 时仅对「配置了但非法」的值记 DEBUG
        留痕（缺失/None 静默回退，不打日志噪声）。

        注意：经本助手读取的键 MUST NOT 进入 ``resolve_config`` 的缺省填充列表
        ——缺省只由各读取器单点提供（与 ``get_impl_code_review_enabled`` 同款）。
        """
        # verify 段归一统一走 _segment_or_empty（code-review item fa432f912635，
        # 与 get_impl_code_review_enabled 同口径）；空段下键读取回退缺省。
        verify = cls._segment_or_empty(config, "verify")
        val = verify.get(key)
        if val in choices:
            return val
        if log_invalid and val is not None:
            _logger.debug(
                "verify.%s 非法值 %r（合法：%s），回退缺省 %s",
                key,
                val,
                "/".join(choices),
                default,
            )
        return default

    @classmethod
    def get_impl_code_review_timeout_sec(cls, config: Dict[str, Any]) -> int:
        """读取 ``verify.impl_code_review_timeout_sec``：ocr LLM 单请求超时秒（写入 run 级 ocr provider 配置），缺省 600，正整数（整值浮点按整数接受），口径见 _positive_int_reader（add-impl-code-review-tuning）。"""
        return cls._positive_int_reader(config, "impl_code_review_timeout_sec", 600)

    @classmethod
    def get_impl_code_review_concurrency(cls, config: Dict[str, Any]) -> int:
        """读取 ``verify.impl_code_review_concurrency``：ocr 并发子任务上限（车道命令 ``--concurrency <n>``），缺省 4（add-impl-ocr-parallel-lane D7 由 2 上调），正整数（整值浮点按整数接受），口径见 _positive_int_reader（add-impl-code-review-tuning）。"""
        return cls._positive_int_reader(config, "impl_code_review_concurrency", 4)

    @classmethod
    def get_repo_code_review_concurrency(cls, config: Dict[str, Any]) -> int:
        """读取 ``verify.repo_code_review_concurrency``：全仓审查并行审查度（提示词侧并行扇出上限与 ``ocr scan --concurrency <n>`` 一键两用），缺省 2，正整数（整值浮点按整数接受），口径见 _positive_int_reader（add-code-review-concurrency-and-429-resilience）。

        缺省由 4 下调为 2（evo-add-code-review-429-fanout-throttle 1.1 与
        evo-code-review-subagent-429-throttle 双 SPEC 同点降档）：4 路并发在
        账户级 429 限流面前是伪吞吐（秒死重派成本更高），降档降低扇出打爆
        同一 provider 账号的概率——两晚实证在飞峰值仅 3 即触发账户级 429
        风暴、单 run 各死 3 个审查子代理，4 超账户实际承受力。
        **一键两用副作用**：该键同时是 ``ocr scan --concurrency`` 的缺省
        并行度，降档对审查扇出与 scan 两通道同时生效；已显式配置的项目
        不受影响（读器语义与覆盖行为不变）。
        """
        return cls._positive_int_reader(config, "repo_code_review_concurrency", 2)

    @classmethod
    def get_impl_code_review_effort(cls, config: Dict[str, Any]) -> str:
        """读取 ``verify.impl_code_review_effort``：ocr 审查力度预设（low/medium/high，提示词命令示例 ``--effort <v>``），缺省 "low"，仅白名单三值、非法值记 DEBUG（add-impl-code-review-tuning）。"""
        return cls._whitelist_str_reader(
            config,
            "impl_code_review_effort",
            ("low", "medium", "high"),
            "low",
            log_invalid=True,
        )

    @classmethod
    def get_impl_code_review_mode(cls, config: Dict[str, Any]) -> str:
        """读取 ``verify.impl_code_review_mode``：join 裁决双档模式（gate/advisory），缺省 "gate"，仅白名单两值、非法值记 DEBUG（add-impl-ocr-parallel-lane）。"""
        return cls._whitelist_str_reader(
            config, "impl_code_review_mode", ("gate", "advisory"), "gate", log_invalid=True
        )

    @classmethod
    def get_impl_code_review_lane_timeout_sec(cls, config: Dict[str, Any]) -> int:
        """读取 ``verify.impl_code_review_lane_timeout_sec``：ocr 车道级硬超时秒（run 级整体墙钟上限；与单请求 ``impl_code_review_timeout_sec`` 按键分离 MUST NOT 共用，design D2），缺省 2400，仅正整数 int（add-impl-ocr-parallel-lane）。"""
        return cls._positive_int_reader(config, "impl_code_review_lane_timeout_sec", 2400)

    @classmethod
    def get_context_cost_per_turn_threshold(
        cls, config: Dict[str, Any], default: int = 200000
    ) -> int:
        """读取 ``verify.context_cost_per_turn_threshold``：上下文经济性告警阈值（0=关闭），缺省 200000，仅非负整数（整值浮点按整数接受；fix-agent-lane-efficiency D3）。

        单点读取器（code-review item 431081458861）：dashboard 缺省回显视图与
        agent_runner 运行时告警双侧均经本读取器取值——该键缺省曾以手写字面量
        双处镜像（config_admin._default_echo_view 与 runner 内联 `get(..., 200000)`），
        构成会实际漂移的双源。非法值回落缺省（bool 是 int 子类显式排除）、WARNING
        经 _VERIFY_POSITIVE_INT_WARNED 同款进程级去重（运行时逐 run 调用，防同一
        坏值刷屏），回退语义与 effective_auto_archive_threshold 同口径；整值浮点
        按整数接受（code-review item 066cbb6353ef），对齐同段 _positive_int_reader
        族口径而不复刻该读取器的严格 int——此前 200000.0 恰与缺省同值无声偏差、
        非缺省整值浮点则配置实际失效。
        """
        verify = cls._segment_or_empty(config, "verify")
        val = verify.get("context_cost_per_turn_threshold")
        if val is None:
            return default
        # 整值浮点按整数接受（code-review item 066cbb6353ef，同段 _positive_int_
        # reader 口径）；is_integer() 对 .nan/.inf 恒 False，非有限浮点同落入下方
        # 非法分支。0.0 → 0（0=关闭）语义不变。
        if isinstance(val, float) and val.is_integer() and val >= 0:
            return int(val)
        # 超长整数同不入放行分支（code-review item 64fb81d28ff2，同族先例
        # de9460b68f6f / 2f321cb00f5c）：YAML 10**400 形态 int 是正整数、穿透
        # bool/类型/负数守卫后原样返回，不做 float() 转换的阈值消费点（
        # agent_runner 经济性告警比较）恒 False——告警被静默禁用。与 str/
        # 非整值浮点同落入下方非法分支，去重 WARNING 留痕后回退缺省。
        if (
            isinstance(val, bool)
            or not isinstance(val, int)
            or val < 0
            or cls._int_exceeds_float_range(val)
        ):
            dedup_key = ("verify.context_cost_per_turn_threshold", repr(val))
            if dedup_key not in _VERIFY_POSITIVE_INT_WARNED:
                _dedup_warn_add(_VERIFY_POSITIVE_INT_WARNED, dedup_key)
                _logger.warning(
                    "verify.context_cost_per_turn_threshold 非法值 %r（应为非负整数，"
                    "0=关闭），回退缺省 %s",
                    val,
                    default,
                )
            return default
        return val

    @classmethod
    def get_subagent_model_override(cls, config: Dict[str, Any]) -> str:
        """读取 ``agents.subagent_model_override``（fix-agent-lane-efficiency D1）。

        子代理模型覆盖键：非空时，隔离 settings.json 的 env 子代理 tier 映射（
        ``CLAUDE_CODE_SUBAGENT_MODEL`` / ``ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL``）
        使用该值而非 provider 自身 model。空串（缺省）= 使用 provider model。

        命名冲突处置记录（2026-09-20，tasks 1.6 决策登记）：``agents.subagent_model``
        （2026-09-02-add-agent-llm-isolation 遗留）为无读点的死键——本实现选择
        **保留新键 ``agents.subagent_model_override``** 为唯一活键；``agents.subagent_model``
        保持死键（不读、不写），语义边界写入实现记录与 docs/help/reference/09-config.md。
        MUST NOT 从本读取器回退读取死键——否则两个键同时可被用户读作「子代理模型」
        即违反 D1「不留下两个活配置键」约束。
        """
        # 段入口经 _segment_or_empty 归一（code-review item 7035b5e127eb）：
        # 整段非 dict（如 agents: [1]）记 ERROR 并按空段降级，而非静默返回空串。
        agents = cls._segment_or_empty(config, "agents")
        val = agents.get("subagent_model_override")
        if isinstance(val, str):
            return val.strip()
        # 非字符串真值告警留痕（code-review item 97a0f266919b，对齐上方
        # admin.agent_model 同族口径 b2110b91a910）：数字/列表/布尔等真值
        # 此前静默回空串等同未配置，脏值致覆盖失效时用户无从排障。经
        # _warn_reader_once 进程级去重留痕一次（只作用于日志、回 "" 行为
        # 不变）；falsy 值（0/[]/None）既有语义本就等效未配置，静默不告警。
        if val:
            cls._warn_reader_once(
                "agents.subagent_model_override",
                val,
                _logger.warning,
                "agents.subagent_model_override 配置值须为字符串，收到 %r；"
                "回退空串（子代理模型覆盖未生效，使用 provider model）",
                val,
            )
        return ""

    @classmethod
    def get(cls, config: Dict[str, Any], dotted_key: str, default=None):
        """
        Get a nested config value by dotted key.
        E.g., config_get(config, "agents.max_turns", 400)
        """
        keys = dotted_key.split(".")
        value = config
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
                if value is None:
                    return default
            else:
                return default
        return value

    # ── 数值型配置统一读取守卫（code-review item 2513848b87c2）──────────
    # fenixd.py 曾四处复制「读原始值 → or 缺省 → 非有限浮点预检 → int/float()
    # → except (TypeError, ValueError, OverflowError) 回退缺省并 ERROR 留痕」
    # 守卫（admin.workers 启动读取、agents.verify_redo_budget、admin.
    # interval_minutes 主循环读取、_maybe_reload_config 的 workers 比对），
    # 同一模式先后修了五轮评审缺陷（8f6bf8446388/625a1341f928/b80e1bf206f9/
    # fc1f18a4eb95/0c251f8d00a5），复制式守卫再遇新非法值形态时漏改一处即
    # 复发。收口为本助手：内部完成 or 缺省、非有限浮点预检（转换前后各一道，
    # int/float 两种 conv 都覆盖）、转换与统一捕获集回退；各处回退动作差异
    # （回缺省 / 返回哨兵跳过比对）由 fallback 表达，留痕文案与去重策略由
    # on_invalid 回调承接（本助手自身不告警、不去重，保持各处既有行为）。
    @classmethod
    def get_finite_number(
        cls,
        config: Dict[str, Any],
        dotted_key: str,
        *,
        conv,
        get_default=None,
        or_default=None,
        fallback=None,
        on_invalid=None,
    ):
        """按点分键读取数值型配置并归一，非法回退 ``fallback``。

        语义（与被收口的四处守卫逐格等价）：
        - ``cls.get(config, dotted_key, get_default)`` 取原始值（缺键 / 中途
          None → ``get_default``）；
        - ``or_default`` 非 None 时做既有「``raw or X``」假值映射（0/""/False
          等 → X，如 admin.workers 的空值映射 0 = 关闭后台池）；None 表示不
          做 or 映射、原样转换；
        - 非有限浮点（.inf/.nan，YAML 合法标量）按非法值处理：int(.inf) 抛
          OverflowError、int(.nan) 抛 ValueError、float() 不抛但令比较恒
          False——故转换前后各一道 isfinite 预检；
        - ``conv`` 转换，``except (TypeError, ValueError, OverflowError)`` 时
          调 ``on_invalid(raw, reason)`` 留痕（reason："convert" 转换失败 /
          "non-finite" 非有限值）并返回 ``fallback``；``on_invalid`` 为 None
          时静默回退。

        与 get_admin_config._num 的口径差异（有意保留，勿「统一」）：本助手
        **不排除 bool**——bool 是 int 子类，四处被收口守卫的既有行为矩阵中
        ``int(True)=1`` / ``float(True)=1.0`` 直接生效；收口以行为逐格等价为
        先决条件，改 bool 去向属语义变更，须独立评审项决策。
        """
        raw = cls.get(config, dotted_key, get_default)

        def _fallback(reason: str):
            if on_invalid is not None:
                on_invalid(raw, reason)
            return fallback

        try:
            value = (raw or or_default) if or_default is not None else raw
            if isinstance(value, float) and not math.isfinite(value):
                return _fallback("non-finite")
            result = conv(value)
            if isinstance(result, float) and not math.isfinite(result):
                return _fallback("non-finite")
            return result
        except (TypeError, ValueError, OverflowError):
            return _fallback("convert")
