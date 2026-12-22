"""core.dashboard.data.config_admin — 配置读写引擎（config_admin 组）。

refactor-dashboard-data-module D3 分组：本模块承载配置读写职责域。
受管键白名单、read_config/read_effective_config/write_config/sync_config_from_user。
USER_CONFIG_PATH 按 D8 留在门面绑定，本模块内经门面解析。
"""

import copy
import math
import os
import tempfile
import threading
from pathlib import Path

import yaml

from core.pm_engine.budget import (
    DEFAULT_IMPL_RUN_BUDGET,
    IMPL_RUN_BUDGET_MAX_DEFAULT,
    clamp_impl_run_budget,
    effective_impl_budget_max,
    resolve_impl_run_budget_max,
)

# ── 配置读写（受管键：llm / agents.* / gates.approve_mode / verify.*） ──

# Dashboard 受管键的历史门面常量（code-review item f37ddee25a11 更正注释）：
# 下行「写回时只更新这些键」描述的是旧写回机制；现行 write_config 经
# _deep_merge_managed 的显式合并分支白名单写回，受管键集的权威来源是
# _SOURCE_KEYS 与 _SYNC_PAGE_KEYS——knowledge / worktree / admin /
# stale_code_selfheal / self_evolution 等后增受管段均不在本列表内。
# 本常量如今仅作 data/__init__ 再导出与契约测试锚点保留，改此列表
# 并不会放开写回（勿据其判断写回范围）。
_MANAGED_KEYS = ["llm", "agents", "gates", "verify", "hooks"]

# 用户级配置文件路径（与项目级同名 `.fenix/config.yaml`，作用域由所在目录决定）

# 受管键的来源标注键（前端用于「继承自用户级」badge）
_SOURCE_KEYS = [
    "llm",
    # add-harness-adapter-layer 6.3：agent.harness（新顶层 agent 段，区别于
    # 既有 agents 段；user 缺省登记使未配置时 sources 键齐、来源徽标不 undefined）
    "agent.harness",
    "agents.models",
    "agents.max_concurrent",
    "agents.run_timeout_seconds",
    "agents.max_turns",
    "agents.daily_run_limit",
    "agents.token_budget_millions",
    # add-token-budget-escalation-tiers 3.4：预算近满收敛阈值（浮点 (0,1]，
    # 缺省关闭 = None；user 缺省登记使未配置时 sources 键齐、来源徽标不 undefined）
    "agents.token_conserve_ratio",
    "agents.impl_run_budget",
    # open-impl-budget-ceiling：实现尝试预算上限（与 _AGENTS_SOURCE_KEYS 同键
    # 双登记——后者只管回显与 project 标注，缺此处的 user 缺省登记则未配置时
    # sources 缺键，来源徽标拿到 undefined）
    "agents.impl_run_budget_max",
    "agents.verify_redo_budget",
    # 同因重派熔断阈值（agents.max_same_cause_redispatches）
    "agents.max_same_cause_redispatches",
    # 规模预检三键（agents.scale_precheck.*）
    "agents.scale_precheck",
    # supervision-timeout-config-consistency：超时监督段（agents.timeout_supervision）
    "agents.timeout_supervision",
    "gates.approve_mode",
    # add-draft-promotion-gate：草稿晋升模式
    "gates.promote_mode",
    # add-spec-review-gate：方案评审模式
    "gates.spec_review_mode",
    # add-start-after-scope-config：start_after 门控覆盖范围
    "gates.start_after_scope",
    # add-daily-self-review：admin.self_review 三键
    "admin.self_review",
    # add-code-review-agent-and-quality-tab：admin.code_review 两键（周期代码审查）
    "admin.code_review",
    # add-code-review-auto-fix：admin.code_review_fix 两键（自动修复车道）
    "admin.code_review_fix",
    # add-test-regression-tab：admin.regression 键（周期全量回归开关）
    "admin.regression",
    # add-settings-system-tab：admin.* 受管键全部
    "admin.enabled",
    "admin.interval_minutes",
    "admin.escalation_cooldown_minutes",
    "admin.merge_breaker_threshold",
    "admin.shutdown_drain_seconds",
    # add-bug-repair-mode-config：bug-found 修复方式（inplace/derive）
    "admin.bug_repair_mode",
    # stuck-signal-hygiene D4：stuck 处置后静默期（分钟）
    "admin.stuck_silence_minutes",
    # add-alert-self-heal-marking 5.2：告警自愈安静窗口（分钟）
    "admin.self_heal_quiet_minutes",
    "verify.static_scope",
    "verify.deps_mode",
    # add-impl-code-review-gate：实现阶段末尾代码质量审查开关
    "verify.impl_code_review",
    # add-impl-code-review-tuning：收尾审查三运行参数（超时秒/并发/力度，
    # 缺省 600/2/low，与 ConfigLoader 三读取器缺省同源）
    "verify.impl_code_review_timeout_sec",
    "verify.impl_code_review_concurrency",
    # add-code-review-concurrency-and-429-resilience：全仓审查并发
    # （manual_full/manual_window/scheduled 的子代理扇出 + ocr scan --concurrency）
    "verify.repo_code_review_concurrency",
    "verify.impl_code_review_effort",
    # add-impl-ocr-parallel-lane：join 裁决双档模式（gate/advisory）
    "verify.impl_code_review_mode",
    # add-impl-ocr-parallel-lane（ocr 审查 finding#1 补纳管）：ocr 车道级硬超时
    # （秒，缺省 2400，消费方 run_impl_ocr；与单请求超时 timeout_sec 按键分离）
    "verify.impl_code_review_lane_timeout_sec",
    # fix-agent-lane-efficiency D3：上下文经济性诊断告警阈值
    "verify.context_cost_per_turn_threshold",
    "verify.serving_reclaim.enabled",
    # add-planner-efficiency：planner 生成节流上限
    "verify.planner_max_concurrent",
    # add-spec-hooks：两级 hook 订阅配置（global + specs）
    "hooks",
    # fix-provider-transient-backoff（D6）：瞬断治理五键
    "agents.transient_backoff_schedule",
    "agents.transient_redispatch_delay_seconds",
    "agents.transient_break_threshold",
    "agents.transient_break_window_seconds",
    "agents.transient_break_cooldown_seconds",
    # fix-agent-lane-efficiency D1：子代理模型覆盖键（设置页「模型」面板可编辑）
    "agents.subagent_model_override",
    # add-stale-code-selfheal：陈旧自愈配置节两键
    "stale_code_selfheal.enabled",
    "stale_code_selfheal.idle_confirm_seconds",
    # add-arbiter-lane：全局决策者车道四键（设置页 arbiter 面板可编辑）
    "arbiter.enabled",
    "arbiter.budget_wallclock_s",
    "arbiter.budget_tokens",
    "arbiter.max_consecutive_failures",
    # harden-arbiter-lane-resilience：arbiter 节两新键（无设置页编辑字段，
    # 但手工配置/程序化 write_config 可写——补受管键白名单使来源标注与
    # _deep_merge_managed 合并分支覆盖 get_arbiter_config 全六键）
    "arbiter.max_consecutive_infra_failures",
    "arbiter.preflight_ttl",
    # add-escalation-chain-admin-arbiter 5.3：处置链配置四键（设置页处置链
    # 面板可编辑；链头每次判定即时解析项目级配置，保存即热更新）
    "chain.admin_attempts",
    "chain.arbiter_rulings",
    "chain.reset_window_days",
    "chain.blacklist",
    # add-framework-self-evolution：self_evolution 全局（用户级）三键
    "self_evolution.auto_accept",
    "self_evolution.max_items_per_run",
    "self_evolution.spec_run_at",
    # evo-merge-back-wip-artifact-scope：构建产物路径键（项目级可编辑；
    # 不含 _SYNC_PAGE_KEYS——不参与用户级同步写入）
    "worktree.build_artifact_paths",
    # fix-artifact-paths-hardcoded-default D4：项目是否存在构建产物（三态，
    # 缺省 None=未裁决 / false=已声明无产物 / true=按路径判定）
    "worktree.has_build_artifacts",
    # add-merged-branch-gc：已合并分支 GC 两键（项目级可编辑；与 worktree
    # 产物键同款——不含 _SYNC_PAGE_KEYS，不参与用户级同步写入）
    "worktree.branch_gc.enabled",
    "worktree.branch_gc.retention_days",
    # add-knowledge-atlas：知识真相源总开关（设置页「杂项」页签可编辑）
    "knowledge.enabled",
    # add-knowledge-atlas-maintenance：知识真相源维护车道键（设置页「杂项」页签可编辑；
    # graph_enabled 已随 graphify 功能取消下线，不再受管——存量键被静默忽略）
    "knowledge.audit_enabled",
    # add-spec-archive D5：archive.auto_threshold（非负整数，0=禁用；_SYNC_PAGE_KEYS
    # misc 页已同步、clear_project_page_keys 已覆盖清空——code-review item
    # 8ac7731fc9b6 补来源标注登记：缺此键时项目级显式配置后 sources 缺键，
    # 杂项页签徽标拿不到 "project" 标注）
    "archive.auto_threshold",
]

# 受管 agents 标量键（来源标注 + 回显共用；配置键新条目在此登记一次即可
# 同时获得来源标注与数值回显，压缩 read_config/read_effective_config 的逐键块）。
_AGENTS_SOURCE_KEYS = (
    "max_concurrent",
    "run_timeout_seconds",
    "max_turns",
    "daily_run_limit",
    "token_budget_millions",
    # add-token-budget-escalation-tiers 3.4：预算近满收敛阈值（浮点 (0,1]；
    # 同键三面登记——缺 _AGENTS_SOURCE_KEYS 则合并分支被 _deep_merge_managed
    # 静默丢弃且回显缺失（impl_run_budget_max 同款失败先例）
    "token_conserve_ratio",
    "impl_run_budget",
    # open-impl-budget-ceiling：实现尝试预算上限（1-1000；设置页 TokenBudgetPanel
    # 提交该键，缺此分支会被 _deep_merge_managed 静默丢弃且回显缺失弹回缺省 100）
    "impl_run_budget_max",
    "verify_redo_budget",
    # 同因重派熔断阈值（回显经归一化覆盖，非法回退缺省 3）
    "max_same_cause_redispatches",
)
# 合并写回键（数值标量透传；与来源键同集合）
_AGENTS_MERGE_KEYS = _AGENTS_SOURCE_KEYS

# code-review item a1fa2e086d10：以下三组键名字面量元组此前在回显/来源标注/
# 合并/merged 视图校验/sync 白名单多处重复登记，漏一处即本文件 docstring 点名的
# 「界面可填、保存被静默吞掉」或回显/标注缺键（本文件记载的 5607e1eab677 缺
# targeted_retry_max、63cd90ee7a6d 缺 severity 门限三键两次漂移均属同类清单漏
# 同步）——仿 _AGENTS_MERGE_KEYS 先例收编为模块级单一常量。
# fix-provider-transient-backoff（D6）：瞬断治理五键（回显/来源标注/合并/sync
# 白名单共用；merged 视图校验走四数值键子集，schedule 为 str 键单独校验）
_TRANSIENT_KEYS = (
    "transient_backoff_schedule",
    "transient_redispatch_delay_seconds",
    "transient_break_threshold",
    "transient_break_window_seconds",
    "transient_break_cooldown_seconds",
)
_TRANSIENT_NUMERIC_KEYS = _TRANSIENT_KEYS[1:]
# add-arbiter-lane：arbiter 节正整数键（来源标注/合并/前置校验/merged 校验共用）
# harden-arbiter-lane-resilience：补 max_consecutive_infra_failures / preflight_ttl
# 两键（同 get_arbiter_config 六键白名单——缺登记则来源徽标恒 user 且写路径
# 合并分支静默丢弃）
_ARBITER_INT_KEYS = (
    "budget_wallclock_s",
    "budget_tokens",
    "max_consecutive_failures",
    "max_consecutive_infra_failures",
    "preflight_ttl",
)
# add-escalation-chain-admin-arbiter 5.3：chain 节三正整数键（同上四处共用）
_CHAIN_INT_KEYS = ("admin_attempts", "arbiter_rulings", "reset_window_days")

def _is_int_not_bool(v) -> bool:
    """数值标量校验助手：仅接受真 int。

    Python 中 bool 是 int 子类，isinstance(True, int) 为 True——不排除的话
    PATCH {"agents": {"max_concurrent": true}} 之类布尔值会通过校验落盘、
    回显时也被当 int 显示。与 impl_run_budget_max / merge_breaker_threshold
    等键的 isinstance(x, bool) 显式排除同款防护。
    """
    return isinstance(v, int) and not isinstance(v, bool)

def _is_finite_int_valued_number(v) -> bool:
    """数值标量校验助手：接受真 int 或有限整值浮点（整值浮点按整数接受）。

    code-review item 39f246a24c08：瞬断治理四数值键的 merged 视图校验/
    来源标注/sync 预检三层共用判定，与运行时 _normalize_int_value
    （core/config.py，经 _normalize_transient_seconds 收口）接受集同
    口径——非整值浮点（2.5）与非有限浮点（.inf/.nan）运行时一律回退
    缺省不生效，旧 (int, float) 判定放行即「保存成功落盘却永不生效」。
    isfinite 仅对 float 调用（int 恒有限、不转 float 以免超长 int 抛
    OverflowError，与 1912ddad3b4f 同款口径）。
    """
    if isinstance(v, int) and not isinstance(v, bool):
        return True
    return isinstance(v, float) and math.isfinite(v) and v.is_integer()

def _echo_agents_int_keys(agents_src) -> dict:
    """回显 agents 数值标量键（仅真 int 值回显，缺省/非法由缺省 dict 兜底）。

    code-review item 94811b5fce10：token_conserve_ratio 虽登记于
    _AGENTS_SOURCE_KEYS（合并语义共用），但合法域为浮点 (0,1]——仅按
    _is_int_not_bool 类型判定会把写路径拒绝的 0/负数/越界正整数等脏
    int 原样透传（运行时视为未配置=禁用，等于展示永不生效的原始值）；
    对该键复刻写路径 (0,1] 范围过滤，非法 int 不透传（合法值随后仍由
    _echo_agents_view 专用分支覆盖为 float，行为不变）。
    """
    out = {}
    if isinstance(agents_src, dict):
        for k in _AGENTS_SOURCE_KEYS:
            _v = agents_src.get(k)
            if not _is_int_not_bool(_v):
                continue
            if k == "token_conserve_ratio" and not 0 < _v <= 1:
                continue
            out[k] = _v
    return out


def _echo_agents_view(config: dict) -> dict:
    """agents 段回显视图提取（read_config / read_effective_config 共用单源）。

    code-review item 064990ee9f00：两读路径的 agents 提取块曾逐键手工镜像
    （models 规范化、数值标量键、subagent_model_override、
    max_same_cause_redispatches、瞬断治理五键、scale_precheck），每新增一个
    受管键都须双处同步，漏一处即一侧回显缺失/口径漂移。抽此助手供两路委托：
    入参为完整配置 dict（read_config 传项目/用户级 raw，read_effective_config
    传 resolve_config 的 effective——读取器/归一化助手对缺失段与非 dict 段
    均回缺省/空串，两路语义一致）。agents 段缺失或非 dict 时返回空 dict，
    由调用方 update 进缺省回显段（不整段替换，保留缺省键——code-review item
    d73ee0a33fbe）。
    """
    agents_section = config.get("agents") if isinstance(config, dict) else None
    if not isinstance(agents_section, dict):
        return {}
    from core.config import ConfigLoader

    out = {}
    if isinstance(agents_section.get("models"), dict):
        # improve-failover-model-mapping-ui（D4）：规范化 models 为 Dashboard
        # 回显视图（str/list/对象统一为对象数组 + resolved model）
        llm_section = config.get("llm")
        llm_providers = (
            (llm_section.get("providers") or []) if isinstance(llm_section, dict) else []
        )
        out["models"] = ConfigLoader.normalize_agent_models(
            agents_section["models"], llm_providers
        )
    out.update(_echo_agents_int_keys(agents_section))
    # code-review item b15dca05e34b：预算上限回显经运行时归一单源
    # （resolve_impl_run_budget_max，与闸门 _impl_budget_max / 写路径校验同一
    # 纯函数）——越硬天花板回显夹紧值、非正整数/非法类型回退缺省，设置页
    # 回显不再展示运行时永不生效的原始值（对齐 max_same_cause_redispatches
    # 经读取器归一回显的既有范式；_echo_agents_int_keys 对真 int 原样透传，
    # 越界原始值在此覆盖）
    out["impl_run_budget_max"] = resolve_impl_run_budget_max(
        agents_section.get("impl_run_budget_max")
    )
    # code-review item 6f1adde85f18：实现尝试预算回显经运行时夹紧归一（与闸门
    # _impl_run_budget / 摘要 summary 同一纯函数 clamp_impl_run_budget，上限经
    # effective_impl_budget_max 与闸门 _impl_budget_max 同源）——手工编辑越界值
    # 回显夹紧值、缺失/非法回退缺省（缺省兜底同样经上限夹紧，与闸门 or 链同款），
    # 不再展示运行时永不生效的原始值（对齐上方 impl_run_budget_max 经归一化
    # 回显的既有范式；_echo_agents_int_keys 对真 int 原样透传，越界原始值在此覆盖）
    _budget_max = effective_impl_budget_max(config)
    out["impl_run_budget"] = clamp_impl_run_budget(
        agents_section.get("impl_run_budget"), _budget_max
    ) or clamp_impl_run_budget(DEFAULT_IMPL_RUN_BUDGET, _budget_max)
    # add-token-budget-escalation-tiers 3.4：预算近满收敛阈值回显（浮点 (0,1]，
    # 缺省关闭 = None）——合法值原样回显，非法值（bool/越界/非数值）回退 None
    # 不展示运行时永不生效的原始值（对齐 impl_run_budget_max 经归一化回显的
    # 既有范式；_echo_agents_int_keys 对 float 不透传，本键须在此单独回显）
    _tcr = agents_section.get("token_conserve_ratio")
    # code-review item 7251d4be73d4：超长 int（10**400，YAML/JSON 均可产生）
    # 经 float() 抛 OverflowError 使读接口 500——对齐写路径前置校验（item
    # 44501f66912b）口径：int 不转 float 直接比较（int 在 (0,1] 恰为 1，语义
    # 逐值等价；inf/nan 比较恒 False 照旧判非法）
    if (
        isinstance(_tcr, (int, float))
        and not isinstance(_tcr, bool)
        and 0 < _tcr <= 1
    ):
        out["token_conserve_ratio"] = float(_tcr)
    # fix-agent-lane-efficiency D1：子代理模型覆盖键回显（str 剥空白，非法类型
    # 回空串，缺省空串 = 使用 provider model）——统一经
    # get_subagent_model_override 单点归一化（read_config 侧原为同口径局部
    # 实现，随单源化收编删除）
    out["subagent_model_override"] = ConfigLoader.get_subagent_model_override(config)
    # 同因重派熔断阈值回显（agents.max_same_cause_redispatches）——经
    # ConfigLoader 单点归一化（正整数 1–100，非法回退缺省 3）
    out["max_same_cause_redispatches"] = ConfigLoader.get_max_same_cause_redispatches(config)
    # fix-provider-transient-backoff（D6）：瞬断治理五键回显到 agents 段
    # （缺省填充，语义与 get_transient_config 一致——非法值回退缺省）
    _transient = ConfigLoader.get_transient_config(config)
    for _tk in _TRANSIENT_KEYS:
        out[_tk] = _transient[_tk]
    # 规模预检三键回显（agents.scale_precheck，缺省填充 + 非法值回退同读侧归一化）
    from core.fast_track_result import get_scale_precheck_config as _get_sp

    out["scale_precheck"] = _get_sp(config)
    return out

def _echo_verify_view(config: dict) -> dict:
    """verify 段回显视图提取（read_config / read_effective_config 共用单源）。

    code-review item 064990ee9f00：两读路径的 verify 提取块曾逐键手工镜像，
    且已实际漂移一处——verify.context_cost_per_turn_threshold 只在 read_config
    回显，read_effective_config 单侧缺失（有效视图恒显示缺省 200000，不随
    配置值变化）。抽此助手供两路委托，该漂移随单源化补齐：入参为完整配置
    dict（raw 或 effective）。枚举/布尔/整数键按形态守卫回显（非法值不覆盖，
    留缺省段兜底）；运行参数七键经 ConfigLoader 读取器取生效值（非法值回退
    缺省，回显与生效值一致）。verify 段缺失或非 dict 时返回空 dict（保留
    缺省回显段，与原两路的段级守卫一致）。
    """
    verify_section = config.get("verify") if isinstance(config, dict) else None
    if not isinstance(verify_section, dict):
        return {}
    from core.config import ConfigLoader

    out = {}
    # code-review item d8305136d3f6：两枚举词表改引 ConfigLoader.VALID_* 单源
    if verify_section.get("static_scope") in ConfigLoader.VALID_STATIC_SCOPES:
        out["static_scope"] = verify_section["static_scope"]
    if verify_section.get("deps_mode") in ConfigLoader.VALID_DEPS_MODES:
        out["deps_mode"] = verify_section["deps_mode"]
    # add-planner-efficiency（planner-generation-throttle 2.3）：节流上限读回。
    # 与写路径（write_config merge_verify）白名单对称——写了能读回来（BUG-01 修复）。
    pmc = verify_section.get("planner_max_concurrent")
    if isinstance(pmc, int) and not isinstance(pmc, bool) and pmc >= 0:
        out["planner_max_concurrent"] = pmc
    # add-impl-code-review-gate：严格 bool 才回显，缺省不填充（与
    # planner_max_concurrent「缺省不回显」同款，不破坏既有严格相等断言）
    if isinstance(verify_section.get("impl_code_review"), bool):
        out["impl_code_review"] = verify_section["impl_code_review"]
    # add-impl-code-review-tuning：三运行参数恒回显——缺省段已含 600/2/low，
    # 读取器读显式定义值覆盖（非法值回退缺省，回显与生效值一致）
    out["impl_code_review_timeout_sec"] = ConfigLoader.get_impl_code_review_timeout_sec(config)
    out["impl_code_review_concurrency"] = ConfigLoader.get_impl_code_review_concurrency(config)
    # add-code-review-concurrency-and-429-resilience：全仓审查并发生效值回显
    out["repo_code_review_concurrency"] = ConfigLoader.get_repo_code_review_concurrency(config)
    out["impl_code_review_effort"] = ConfigLoader.get_impl_code_review_effort(config)
    # add-impl-ocr-parallel-lane：join 双档模式生效值回显（非法值回退缺省 gate）
    out["impl_code_review_mode"] = ConfigLoader.get_impl_code_review_mode(config)
    # ocr 审查 finding#1：车道级硬超时生效值回显（非法值回退缺省 2400）
    out["impl_code_review_lane_timeout_sec"] = ConfigLoader.get_impl_code_review_lane_timeout_sec(config)
    # fix-agent-lane-efficiency D3：上下文经济性告警阈值回显（非负整数才回显，
    # 缺省 200000 由缺省段兜底；0 = 关闭告警）
    _cct = verify_section.get("context_cost_per_turn_threshold")
    if isinstance(_cct, int) and not isinstance(_cct, bool) and _cct >= 0:
        out["context_cost_per_turn_threshold"] = _cct
    sr_section = verify_section.get("serving_reclaim")
    if isinstance(sr_section, dict) and isinstance(sr_section.get("enabled"), bool):
        out["serving_reclaim"] = {"enabled": sr_section["enabled"]}
    return out

# add-daily-self-review 缺省段（enabled/read_todo 缺省 false，run_at 缺省
# 02:00）。code-review item ff34d2452de5：缺省回显已改经
# ConfigLoader.get_self_review_config({}) 单源（见 _default_echo_view，
# 含 todo_head_restore、读取器键集调整不再静默落后），本手工镜像不再被
# 消费——仅为门面导出与模块常量契约测试钉名保留，勿再新增消费方。
_DEFAULT_SELF_REVIEW = {"enabled": False, "run_at": "02:00", "read_todo": False}
# add-code-review-auto-fix：admin.code_review_fix 缺省（与
# ConfigLoader.get_code_review_fix_config 一致：enabled 缺省 false，
# batch_size 缺省 20；targeted_retry_max 缺省 3，add-codefix-targeted-retry；
# targeted_regression 缺省 True，add-codefix-affinity-batching；
# min_immediate_severity 缺省 major / minor_batch_cadence 缺省 7，
# evo-add-codefix-severity-batch-gate）
_DEFAULT_CODE_REVIEW_FIX = {
    "enabled": False,
    "batch_size": 20,
    "targeted_retry_max": 3,
    "targeted_regression": True,
    "min_immediate_severity": "major",
    "minor_batch_cadence": 7,
    # 2026-10-11：severity 分级门限总开关（缺省关闭＝当天内容当天处理）
    "severity_batch_gate_enabled": False,
}
# add-test-regression-tab：admin.regression 缺省（与 ConfigLoader.get_regression_config
# 一致：enabled 缺省 false——周期全量回归开关缺省关闭零动作）
_DEFAULT_REGRESSION = {"enabled": False}

# code-review item 6256a44078fc：原文案「修改后需重启 daemon 生效」与热更新
# 语义矛盾——daemon 监听配置 mtime 热重载共享 config dict（Fenix Harness
# _maybe_reload_config，组件自动看到新值）、chain/arbiter 键每次判定即时解析
# （保存即热更新）、本文件 clear_project_page_keys 亦按「避免无意义触碰配置
# 热更新」保留原 mtime。改为分层表述：默认保存后即时生效，仅启动期定型键
# （如 admin.workers，worker 池不随热重载扩缩）需重启。
_CONFIG_HEADER_COMMENT = (
    "# Fenix 配置文件\n"
    "# 本文件可通过 Dashboard 或手工编辑修改；daemon 会自动热加载变更，\n"
    "# 大部分配置保存后即时生效，少数启动期定型的配置（如 admin.workers）需重启 daemon。\n"
    "# 敏感字段（如 apikey）请妥善保管，.fenix/ 目录已 gitignore。\n"
    "\n"
)


def _atomic_write_yaml(path: Path, data: dict, ensure_dir: bool = True) -> None:
    """config_admin 五个 yaml 写入点（_write_config_locked /
    _write_update_mirror_locked / _write_update_proxy_locked /
    _write_update_enabled_locked / clear_project_page_keys）共用的原子写盘
    单源助手。

    收编 mkdir + mkstemp + header 注释 + safe_dump + flush/fsync + os.replace +
    失败 unlink 全流程（code-review item 0ef1001a4fd1：该样板此前四处近复制，
    f264136fda60 补 fsync 时须逐处手改、漏一处即该写入路径失去掉电保护；
    后续新增写入函数经本助手委托，不再扩大复制面）。

    replace 前尽力而为修复权限位（code-review item ae901533f1b4）：既有文件
    继承其 mode、新文件 0644，防止 mkstemp 0600 经 replace 静默重置目标权限
    （对齐 fs_utils.atomic_write_text 同款纪律）；该步 OSError 不穿透（权限是
    附属属性），写入主流程的 OSError 照旧原样上抛。

    ensure_dir：write_config / update 两个写入点落盘前建父目录（用户级
    config.yaml 可能首次创建）；clear_project_page_keys 前置已保证文件存在
    （父目录必然在）原实现不 mkdir——差异以本参数承载、不统一行为。
    OSError 不在本函数吞：原样穿透给调用方的 except OSError → 各自 fail()
    结构化返回（与原四处外层 try/except 同效）。
    """
    config_dir = path.parent
    if ensure_dir:
        config_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(config_dir), prefix=".config-", suffix=".yaml.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_CONFIG_HEADER_COMMENT)
            yaml.safe_dump(
                data, f, allow_unicode=True, default_flow_style=False, sort_keys=False
            )
            # code-review item f264136fda60：replace 前 flush+fsync（仓库原子
            # 写惯例，与 _atomic_write_text / _atomic_write_request 同口径），
            # 防掉电后 rename 落盘空/半截 yaml 成正式配置
            f.flush()
            os.fsync(f.fileno())
        # 权限位修复（code-review item ae901533f1b4，对齐 fs_utils.
        # atomic_write_text / admin_stray_wip._atomic_write_bytes 的
        # af658e96d7aa 同款纪律）：mkstemp 恒以 0600 建临时文件，直接 replace
        # 会把既有 config.yaml 的权限位（如手工 chmod 0644）静默重置为
        # 0600——daemon 与 dashboard 分进程/异用户部署时重置后 daemon 可能
        # 失去读配置权限。替换既有文件时继承其 mode，新文件放宽到 0644（与
        # 常规 write_text 的 umask 缺省一致，即非原子写原会落成的权限）。单次
        # os.stat 以 FileNotFoundError 区分「不存在→0644」与「其他 OSError→
        # 跳过 chmod」（fs_utils.atomic_write_text 的 item 7b94b65d0f0c 同款，
        # 避免 exists+stat 双探测窗口内并发删除连带跳过 chmod）；chmod 失败
        # 不阻断写入（权限是尽力而为的附属属性）。
        try:
            try:
                mode = os.stat(path).st_mode & 0o777
            except FileNotFoundError:
                mode = 0o644
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_yaml_dict(path: Path, err_prefix: str = "读取现有配置失败") -> tuple:
    """config_admin 五个 yaml 读取点共用的「读 + 顶层守卫」单源助手。

    收编「exists → open → safe_load → 捕获 YAMLError/OSError/UnicodeDecodeError
    → None 归空 → 顶层非 dict 报错」样板（code-review item 4debddf906e7：该
    读取块在 _write_config_locked / _write_update_mirror_locked /
    _write_update_proxy_locked / _write_update_enabled_locked /
    sync_config_from_user / clear_project_page_keys
    六处近复制，eeec7a6f3ff5 补 UnicodeDecodeError、2108d49c5ea8 /
    3fc70edaec8c / b11d30931a75 补顶层非 dict 守卫均须逐处手改，漏一处即
    口径漂移；与写侧 _atomic_write_yaml 收编先例 0ef1001a4fd1 同型）。

    返回 (dict|None, err|None)，err 非 None 时 data 必为 None：
    - 文件不存在或为空文件（safe_load 得 None）→ ({}, None)（对齐读路径
      `or {}` 口径）；
    - 读取/解析异常 → (None, f"{err_prefix}: {e}")——err_prefix 由调用方
      传入以保留各读取点的差异化文案（写/清空路径四处「读取现有配置失败」、
      sync_config_from_user「读取用户级配置失败」）；
    - 顶层非 dict（list/标量）→ (None, "配置文件顶层不是对象，请先手工修正
      config.yaml")（五处同款文案，单源于此）。

    新增 yaml 读取点一律经本助手委托，不再扩大复制面。
    """
    # 入口探测容错（code-review item a6c5c098c15c，与 spec_archive.py 归档
    # 入口/冲突预检同族口径）：pathlib exists() 仅吞 ENOENT/ENOTDIR，
    # EACCES/EIO（父目录权限收紧、挂载抖动）上抛会穿出本助手，破坏五个
    # yaml 写入/读取调用方「以返回 tuple 报错、不裸抛异常」契约——按下方
    # open 失败同形态走 err 路径，单点覆盖 write_config 系全部调用方。
    try:
        path_present = path.exists()
    except OSError as e:
        return None, f"{err_prefix}: {e}"
    if not path_present:
        return {}, None
    try:
        with path.open("r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f)
    except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as e:
        # UnicodeDecodeError：PyYAML 对已解码 str 流不包装异常，文件为非 UTF8
        # 编码（如 GBK）时 stream.read() 抛出——既非 YAMLError 也非 OSError，
        # 缺则逃出 except 直达 HTTP 层成 500（code-review item eeec7a6f3ff5）
        # RecursionError：PyYAML 对超深嵌套流集合递归下降抛出，同非 YAMLError
        return None, f"{err_prefix}: {e}"
    if loaded is None:
        return {}, None
    if not isinstance(loaded, dict):
        return None, "配置文件顶层不是对象，请先手工修正 config.yaml"
    return loaded, None


# hooks 回显 JSON 安全过滤的容器遍历深度上限：hooks 段合法结构最深约四层
# （hooks.specs.<spec>[i].paths[i]），20 层已数倍冗余；超出按「不可安全回显」
# 剪除该子树（防手改 YAML 深嵌套/锚点环致回显递归失控）
_HOOKS_JSON_SAFE_MAX_DEPTH = 20

# 剪除哨兵：None 是合法 JSON 标量值，不能以 None 表达「该值被剔除」
_JSON_SAFE_DROP = object()


def _json_safe_hooks_value(value, _seen=None, _depth=0):
    """hooks 回显读侧 JSON 安全过滤（code-review item ec08034071b4）。

    read_config / read_effective_config 对 hooks 段原样透传，而写侧
    validate_hooks_config（core/hook_engine.py）只校验 global/specs 已知结构
    与条目已知字段——hooks 未知顶层键与条目内未知字段可携带 .inf/.nan
    （HTTP JSON 可直传 Infinity/NaN，手工 YAML 亦可）经 _deep_merge_managed
    整段替换落盘；回显经 _json（allow_nan=False，core/dashboard/routes/
    base.py）序列化抛 ValueError，该作用域设置读接口此后持续 500，须手工
    修文件才能恢复。本助手在透传前递归剪除不可 JSON 序列化的值（非有限
    浮点、date/set 等非基本标量、非 str 键条目、超深/环形容器），其余结构
    原样保留（未知但 JSON 安全的键不剔除——最小改动只切断「落盘 → 回显」
    传播链）。返回新副本（视图不再持有原配置对象的引用）。
    """
    if _seen is None:
        _seen = set()
    if isinstance(value, dict):
        if id(value) in _seen or _depth >= _HOOKS_JSON_SAFE_MAX_DEPTH:
            return _JSON_SAFE_DROP
        _seen.add(id(value))
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                continue
            sv = _json_safe_hooks_value(v, _seen, _depth + 1)
            if sv is not _JSON_SAFE_DROP:
                out[k] = sv
        _seen.discard(id(value))
        return out
    if isinstance(value, list):
        if id(value) in _seen or _depth >= _HOOKS_JSON_SAFE_MAX_DEPTH:
            return _JSON_SAFE_DROP
        _seen.add(id(value))
        out = []
        for v in value:
            sv = _json_safe_hooks_value(v, _seen, _depth + 1)
            if sv is not _JSON_SAFE_DROP:
                out.append(sv)
        _seen.discard(id(value))
        return out
    # 标量：None/bool/str 恒安全；int JSON 可序列化（超长 int dumps 亦合法）
    # 恒保留；float 仅有限值保留（allow_nan=False 对 .inf/.nan 抛 ValueError）；
    # 其余（date/datetime/set/任意对象）不可序列化一律剪除。
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return _JSON_SAFE_DROP


def _managed_key_sources(raw: dict) -> dict:
    """计算每个受管键的来源层级：在该文件中显式定义 → "project"，否则 "user"。

    "user" 表示该键未在此文件定义，由用户级配置或内置默认值兜底。
    """
    sources = {k: "user" for k in _SOURCE_KEYS}
    if isinstance(raw.get("llm"), dict):
        sources["llm"] = "project"
    # add-harness-adapter-layer 6.3：agent.harness 来源标注（code-review item
    # caa75ba04817：缺标注分支——项目级显式配置后 sources 恒回 "user"，设置页
    # 「继承自用户级」来源徽标恒错）。规范化合法词表值才标注 project（对齐
    # gates 四键 e81d0bce264c 同款：手工脏值读侧 get_harness 已归一回退缺省，
    # 存在性判定会让徽标与展示值互相矛盾）
    ag_raw = raw.get("agent")
    if isinstance(ag_raw, dict) and isinstance(ag_raw.get("harness"), str):
        from core.agent_runner.harness import VALID_HARNESS_VALUES  # 延迟解析避开 runner 重链

        if ag_raw["harness"].strip().lower() in VALID_HARNESS_VALUES:
            sources["agent.harness"] = "project"
    agents_raw = raw.get("agents")
    if isinstance(agents_raw, dict):
        if isinstance(agents_raw.get("models"), dict):
            sources["agents.models"] = "project"
        # code-review item 0a9ded5f9c32：改按 _is_int_not_bool 合法值判定
        # （读侧 _echo_agents_int_keys 同谓词；对齐 gates 四键 e81d0bce264c
        # 口径——存在性判定会把手工脏值标成 project，而读侧回显已回退缺省，
        # 徽标与展示值互相矛盾）
        for _ak in _AGENTS_SOURCE_KEYS:
            _av = agents_raw.get(_ak)
            if not _is_int_not_bool(_av):
                continue
            # code-review item b15dca05e34b：impl_run_budget_max 非正整数运行时
            # 经 resolve_impl_run_budget_max 回退缺省（键实际不生效），不标
            # project——读侧回显此时同为缺省 100，徽标与展示值不矛盾（对齐
            # 瞬断五键「脏值回退缺省不标 project」同口径）；越硬天花板回显
            # 夹紧值、键仍生效照标 project。
            if _ak == "impl_run_budget_max" and _av < 1:
                continue
            # code-review item 94811b5fce10：token_conserve_ratio 合法域为浮点
            # (0,1]（int 形态合法值恰为 1）——true int 脏值（0/负数/越界）写路径
            # 拒绝、运行时视为未配置，不标 project（下方专用分支对合法值照标，
            # 回显侧 _echo_agents_int_keys 同款过滤，徽标与展示值不矛盾）
            if _ak == "token_conserve_ratio" and not 0 < _av <= 1:
                continue
            # code-review item 3d8fff271d42：max_same_cause_redispatches 经读侧
            # get_max_same_cause_redispatches 归一化（正整数 1–100，越界回退
            # 缺省 3，键实际不生效）——仅 _is_int_not_bool 判定会把越界脏值标
            # project 而回显已弹回缺省 3，来源徽标与展示值矛盾（对齐上方
            # impl_run_budget_max「脏值回退缺省不标 project」同口径）；范围
            # 常量引 ConfigLoader 单源避免双写漂移
            if _ak == "max_same_cause_redispatches":
                from core.config import ConfigLoader as _CL

                if not (
                    _CL.MAX_SAME_CAUSE_REDISPATCHES_MIN
                    <= _av
                    <= _CL.MAX_SAME_CAUSE_REDISPATCHES_MAX
                ):
                    continue
            sources[f"agents.{_ak}"] = "project"
        # add-token-budget-escalation-tiers 3.4：token_conserve_ratio 为浮点键，
        # _is_int_not_bool 谓词对 float 不命中——按 (0,1] 合法值单独标注
        # project（脏值读侧回退缺省 None 不标 project，徽标与展示值不矛盾，
        # 对齐上方 impl_run_budget_max 同口径）
        _tcr_src = agents_raw.get("token_conserve_ratio")
        # code-review item 1285d44ecfc8：同 item 7251d4be73d4——超长 int 经
        # float() 抛 OverflowError，去 float() 直接比较（与写路径校验同口径）
        if (
            isinstance(_tcr_src, (int, float))
            and not isinstance(_tcr_src, bool)
            and 0 < _tcr_src <= 1
        ):
            sources["agents.token_conserve_ratio"] = "project"
        # fix-provider-transient-backoff（D6）：瞬断治理五键显式定义 → project
        # code-review item 0a9ded5f9c32：同上改按类型合法值判定（与
        # ConfigLoader.get_transient_config 归一化/写侧前置校验同口径：
        # schedule 为 str、四数值键为非负数），脏值读侧回退缺省不标 project
        # code-review item 39f246a24c08：四数值键收紧为「有限且整值」判定
        # （运行时对非整值浮点 2.5 / 非有限浮点 .inf/.nan 一律回退缺省
        # 不生效，旧 (int, float) 判定会把这类落盘脏值标成 project，徽标
        # 与回显互相矛盾）
        for _tk in _TRANSIENT_KEYS:
            _tv = agents_raw.get(_tk)
            if _tv is None:
                continue
            if _tk == "transient_backoff_schedule":
                if isinstance(_tv, str):
                    sources[f"agents.{_tk}"] = "project"
            elif _is_finite_int_valued_number(_tv) and _tv >= 0:
                sources[f"agents.{_tk}"] = "project"
        # supervision-timeout-config-consistency：超时监督段显式定义 → project
        # （映射段，isinstance 判定对齐 agents.models 同款）
        if isinstance(agents_raw.get("timeout_supervision"), dict):
            sources["agents.timeout_supervision"] = "project"
        # code-review item 96df8344d8ff：scale_precheck（映射段，isinstance 判定
        # 对齐 timeout_supervision 同款）与 subagent_model_override（str 存在性
        # 判定，None=未配置不标；空串是合法显式值=回落 provider model）缺标注
        # 分支——项目级显式配置后 sources 仍回 "user"，徽标恒错
        if isinstance(agents_raw.get("scale_precheck"), dict):
            sources["agents.scale_precheck"] = "project"
        if isinstance(agents_raw.get("subagent_model_override"), str):
            sources["agents.subagent_model_override"] = "project"
    gates_raw = raw.get("gates")
    # code-review item e81d0bce264c：四键统一按合法枚举判定（与 read_config
    # gates 提取段逐键同款、ConfigLoader 同源）——存在性判定会把手工脏值标成
    # project，而读侧回显与生效值均已回退缺省，徽标与展示值互相矛盾
    from core.config import ConfigLoader

    if isinstance(gates_raw, dict) and gates_raw.get("approve_mode") in ConfigLoader.VALID_APPROVE_MODES:
        sources["gates.approve_mode"] = "project"
    # add-draft-promotion-gate：草稿晋升模式显式定义 → project
    if isinstance(gates_raw, dict) and gates_raw.get("promote_mode") in ConfigLoader.VALID_PROMOTE_MODES:
        sources["gates.promote_mode"] = "project"
    # add-spec-review-gate：方案评审模式显式定义 → project
    # code-review item 7ed7a7eef548：枚举集改引 ConfigLoader.VALID_SPEC_REVIEW_MODES
    # 单源，对齐上方 approve_mode/promote_mode 的常量写法，杜绝枚举扩充时硬编码处先漂移
    if isinstance(gates_raw, dict) and gates_raw.get("spec_review_mode") in ConfigLoader.VALID_SPEC_REVIEW_MODES:
        sources["gates.spec_review_mode"] = "project"
    # add-start-after-scope-config：start_after 门控覆盖范围（full/dispatch）
    # code-review item 7ed7a7eef548：同上改引 VALID_START_AFTER_SCOPES 单源
    if isinstance(gates_raw, dict) and gates_raw.get("start_after_scope") in ConfigLoader.VALID_START_AFTER_SCOPES:
        sources["gates.start_after_scope"] = "project"
    verify_src = raw.get("verify")
    if isinstance(verify_src, dict):
        # code-review item d9fb542d86e4：三键改按合法值谓词判定（与读侧
        # _echo_verify_view 同谓词，对齐 90136be31282 已建立口径）——存在性
        # 判定会把手工脏值标成 project，而读侧回显已回退缺省，徽标与展示值
        # 互相矛盾
        # code-review item d8305136d3f6：两枚举词表改引 ConfigLoader.VALID_* 单源
        if verify_src.get("static_scope") in ConfigLoader.VALID_STATIC_SCOPES:
            sources["verify.static_scope"] = "project"
        if verify_src.get("deps_mode") in ConfigLoader.VALID_DEPS_MODES:
            sources["verify.deps_mode"] = "project"
        _pmc_src = verify_src.get("planner_max_concurrent")
        if isinstance(_pmc_src, int) and not isinstance(_pmc_src, bool) and _pmc_src >= 0:
            sources["verify.planner_max_concurrent"] = "project"
        # add-impl-code-review-gate：严格 bool 才标注 project（缺省/非法不标）
        if isinstance(verify_src.get("impl_code_review"), bool):
            sources["verify.impl_code_review"] = "project"
        # add-impl-code-review-tuning：三运行参数严格类型判定才标注 project
        # （正整数/枚举，缺省/非法不标——与 impl_code_review bool 同款）
        if isinstance(verify_src.get("impl_code_review_timeout_sec"), int) and \
                not isinstance(verify_src.get("impl_code_review_timeout_sec"), bool):
            if verify_src["impl_code_review_timeout_sec"] > 0:
                sources["verify.impl_code_review_timeout_sec"] = "project"
        if isinstance(verify_src.get("impl_code_review_concurrency"), int) and \
                not isinstance(verify_src.get("impl_code_review_concurrency"), bool):
            if verify_src["impl_code_review_concurrency"] > 0:
                sources["verify.impl_code_review_concurrency"] = "project"
        # add-code-review-concurrency-and-429-resilience：全仓审查并发同款
        # 来源标注（正整数才标注 project，缺省/非法不标）
        if isinstance(verify_src.get("repo_code_review_concurrency"), int) and \
                not isinstance(verify_src.get("repo_code_review_concurrency"), bool):
            if verify_src["repo_code_review_concurrency"] > 0:
                sources["verify.repo_code_review_concurrency"] = "project"
        if verify_src.get("impl_code_review_effort") in ("low", "medium", "high"):
            sources["verify.impl_code_review_effort"] = "project"
        # add-impl-ocr-parallel-lane：mode 枚举合法值才标注 project（缺省/非法不标）
        if verify_src.get("impl_code_review_mode") in ("gate", "advisory"):
            sources["verify.impl_code_review_mode"] = "project"
        # ocr 审查 finding#1：lane_timeout 正整数才标注 project（与 timeout_sec 同款）
        if isinstance(verify_src.get("impl_code_review_lane_timeout_sec"), int) and \
                not isinstance(verify_src.get("impl_code_review_lane_timeout_sec"), bool):
            if verify_src["impl_code_review_lane_timeout_sec"] > 0:
                sources["verify.impl_code_review_lane_timeout_sec"] = "project"
        sr_raw = verify_src.get("serving_reclaim")
        # code-review item 90136be31282：严格 bool 才标注 project（与 impl_code_review
        # 同款；存在性判定会把手工脏值标成 project，读侧已归一回退缺省，徽标与
        # 展示值互相矛盾）
        if isinstance(sr_raw, dict) and isinstance(sr_raw.get("enabled"), bool):
            sources["verify.serving_reclaim.enabled"] = "project"
        # code-review item 96df8344d8ff：上下文经济性告警阈值显式定义 → project
        # （非负整数才标注，0=关闭告警是合法显式值——与读回显/合并分支/写校验
        # 同域；按正整数判定会把显式 0 误标回 "user"）
        _cct_src = verify_src.get("context_cost_per_turn_threshold")
        if isinstance(_cct_src, int) and not isinstance(_cct_src, bool) and _cct_src >= 0:
            sources["verify.context_cost_per_turn_threshold"] = "project"
    # add-daily-self-review：admin.self_review 段显式定义 → project
    admin_raw = raw.get("admin")
    if isinstance(admin_raw, dict) and isinstance(admin_raw.get("self_review"), dict):
        sources["admin.self_review"] = "project"
    # add-code-review-agent-and-quality-tab：admin.code_review 段显式定义 → project
    if isinstance(admin_raw, dict) and isinstance(admin_raw.get("code_review"), dict):
        sources["admin.code_review"] = "project"
    # add-code-review-auto-fix：admin.code_review_fix 段显式定义 → project
    if isinstance(admin_raw, dict) and isinstance(admin_raw.get("code_review_fix"), dict):
        sources["admin.code_review_fix"] = "project"
    # add-test-regression-tab：admin.regression 段显式定义 → project
    if isinstance(admin_raw, dict) and isinstance(admin_raw.get("regression"), dict):
        sources["admin.regression"] = "project"
    # add-settings-system-tab：admin.* 受管键显式定义 → project。
    # code-review item 90136be31282：改按 _managed_admin_keys 同款合法类型谓词
    # 判定（严格 bool / 严格 int 非 bool / 枚举 / str）——存在性判定会把手工
    # 脏值标成 project，而读回显已归一回退缺省，徽标与展示值互相矛盾
    if isinstance(admin_raw, dict):
        for _k in ("enabled",):
            if isinstance(admin_raw.get(_k), bool):
                sources[f"admin.{_k}"] = "project"
        # 数值键来源标注分两组（code-review item 0284a7f286e7：标注类型口径
        # 对齐写路径/merged 视图/回显/运行时）：
        # - 浮点容忍三键（interval_minutes / escalation_cooldown_minutes /
        #   stuck_silence_minutes）：写路径前置校验、merged 视图校验、回显与
        #   运行时 get_admin_config（_num float 转换）均接受 (int, float) 非
        #   bool——项目级显式浮点落盘成功后须标 project（此前按严格 int 判定
        #   使徽标滞留 user 而设置页回显浮点值，徽标与展示值互相矛盾）
        for _k in (
            "interval_minutes",
            "escalation_cooldown_minutes",
            "stuck_silence_minutes",
        ):
            _v = admin_raw.get(_k)
            if isinstance(_v, (int, float)) and not isinstance(_v, bool) and _in_admin_range(_k, _v):
                sources[f"admin.{_k}"] = "project"
        # - 严格 int 三键（merge_breaker_threshold / shutdown_drain_seconds /
        #   self_heal_quiet_minutes）：写路径仅接受 int，维持严格判定
        # 两组均再按范围谓词判定（code-review item 10a004925a9a：
        # _ADMIN_RANGE_MIN 单源，与写路径前置校验同口径）——范围脏值此前仍
        # 标 project，而读回显/运行时生效值均已回退缺省，徽标与展示值互相矛盾
        for _k in (
            "merge_breaker_threshold",
            "shutdown_drain_seconds",
            "self_heal_quiet_minutes",
        ):
            _v = admin_raw.get(_k)
            if isinstance(_v, int) and not isinstance(_v, bool) and _in_admin_range(_k, _v):
                sources[f"admin.{_k}"] = "project"
        if admin_raw.get("bug_repair_mode") in ("inplace", "derive"):
            sources["admin.bug_repair_mode"] = "project"
        # add-alert-self-heal-marking 5.2：来源标注键对齐（缺此键时项目级
        # 显式配置后 sources 仍回 "user"，设置页徽标恒错）
        # （self_heal_quiet_minutes 已并入上方严格 int 组；
        # consolidate-alerts-to-ops-page：叙事三键已退役移除）
    # add-spec-hooks：hooks 段显式定义 → project
    if isinstance(raw.get("hooks"), dict):
        sources["hooks"] = "project"
    # add-stale-code-selfheal：stale_code_selfheal 节显式定义 → project
    # code-review item 90136be31282：合法类型才标注（enabled 严格 bool、
    # idle_confirm_seconds 正整数——对齐 impl_code_review_timeout_sec 同款）
    scs_raw = raw.get("stale_code_selfheal")
    if isinstance(scs_raw, dict):
        if isinstance(scs_raw.get("enabled"), bool):
            sources["stale_code_selfheal.enabled"] = "project"
        _scs_idle = scs_raw.get("idle_confirm_seconds")
        if isinstance(_scs_idle, int) and not isinstance(_scs_idle, bool) and _scs_idle > 0:
            sources["stale_code_selfheal.idle_confirm_seconds"] = "project"
    # add-arbiter-lane：arbiter 节六键合法类型才标注（enabled 严格 bool、
    # 五正整数——对齐 stale_code_selfheal 同款）
    arb_raw = raw.get("arbiter")
    if isinstance(arb_raw, dict):
        if isinstance(arb_raw.get("enabled"), bool):
            sources["arbiter.enabled"] = "project"
        for _akey in _ARBITER_INT_KEYS:
            _aval = arb_raw.get(_akey)
            if isinstance(_aval, int) and not isinstance(_aval, bool) and _aval > 0:
                sources[f"arbiter.{_akey}"] = "project"
    # add-framework-self-evolution：self_evolution 节（全局用户级键）——项目级
    # 写入被 write_config 前置校验拒绝；此处仅当手工残留/历史遗留时标注来源。
    # code-review item 90136be31282：合法类型才标注（auto_accept 严格 bool、
    # max_items_per_run 正整数、spec_run_at None|str——None=立即执行是合法显式值）
    se_raw = raw.get("self_evolution")
    if isinstance(se_raw, dict):
        if isinstance(se_raw.get("auto_accept"), bool):
            sources["self_evolution.auto_accept"] = "project"
        _se_max = se_raw.get("max_items_per_run")
        # code-review item c63e31cc50ae：补上界判定（复用 core.config 单源常量，
        # 不复制 200 字面量）——读侧 get_self_evolution_config 对
        # > SELF_EVOLUTION_MAX_ITEMS_UPPER 回退缺省 20，手工编辑 config.yaml
        # 写入合法类型但超上界的脏值（如 500）时读回显已是 20 而此处仍标
        # project，徽标与展示值互相矛盾（同 10a004925a9a 建立的
        # 「来源徽标 / 回显值 / 生效值」三方一致口径）
        from core.config import SELF_EVOLUTION_MAX_ITEMS_UPPER as _SE_MAX_UPPER
        if (
            isinstance(_se_max, int)
            and not isinstance(_se_max, bool)
            and _se_max > 0
            and _se_max <= _SE_MAX_UPPER
        ):
            sources["self_evolution.max_items_per_run"] = "project"
        if "spec_run_at" in se_raw and (
            se_raw["spec_run_at"] is None or isinstance(se_raw["spec_run_at"], str)
        ):
            sources["self_evolution.spec_run_at"] = "project"
    # evo-merge-back-wip-artifact-scope / fix-artifact-paths-hardcoded-default：
    # worktree 段显式定义 → project（两键各判一次，存在性判定不可用 or/in 合并）
    # code-review item 90136be31282：合法类型才标注（build_artifact_paths 列表、
    # has_build_artifacts bool|None——None=未裁决是合法显式值，须保留存在性前提）
    wm_raw = raw.get("worktree")
    if isinstance(wm_raw, dict):
        if isinstance(wm_raw.get("build_artifact_paths"), list):
            sources["worktree.build_artifact_paths"] = "project"
        if "has_build_artifacts" in wm_raw and (
            wm_raw["has_build_artifacts"] is None
            or isinstance(wm_raw["has_build_artifacts"], bool)
        ):
            sources["worktree.has_build_artifacts"] = "project"
        # add-merged-branch-gc：branch_gc 两键合法类型才标注（enabled 严格
        # bool、retention_days ≥1 正整数——对齐 stale_code_selfheal 两键同款）
        _bgc_raw = wm_raw.get("branch_gc")
        if isinstance(_bgc_raw, dict):
            if isinstance(_bgc_raw.get("enabled"), bool):
                sources["worktree.branch_gc.enabled"] = "project"
            _bgc_rd = _bgc_raw.get("retention_days")
            if (
                isinstance(_bgc_rd, int)
                and not isinstance(_bgc_rd, bool)
                and _bgc_rd >= 1
            ):
                sources["worktree.branch_gc.retention_days"] = "project"
    # add-knowledge-atlas(-maintenance)：knowledge 两键存在性判定 → project
    # （code-review item 84c86642e5c9：缺标注分支——项目级显式配置后 sources
    # 仍回 "user"，设置页「杂项」页签徽标恒错；对齐 worktree 两键同款写法）
    # code-review item 90136be31282：两键均严格 bool 才标注
    kn_raw = raw.get("knowledge")
    if isinstance(kn_raw, dict):
        if isinstance(kn_raw.get("enabled"), bool):
            sources["knowledge.enabled"] = "project"
        if isinstance(kn_raw.get("audit_enabled"), bool):
            sources["knowledge.audit_enabled"] = "project"
    # add-spec-archive D5：archive.auto_threshold 存在性判定 → project（code-review
    # item 8ac7731fc9b6：缺标注分支——项目级显式配置后 sources 缺键，杂项页签
    # 徽标拿不到 "project" 标注；对齐 worktree 两键同款写法）
    # code-review item 90136be31282：非负整数才标注（0=禁用是合法显式值，
    # 与 context_cost_per_turn_threshold 同口径）
    ar_raw = raw.get("archive")
    _ar_th = ar_raw.get("auto_threshold") if isinstance(ar_raw, dict) else None
    if isinstance(_ar_th, int) and not isinstance(_ar_th, bool) and _ar_th >= 0:
        sources["archive.auto_threshold"] = "project"
    # add-escalation-chain-admin-arbiter 5.3：chain 节四键合法类型才标注
    # （三正整数——对齐 arbiter 同款；blacklist 字符串列表非空才标注，空列表
    # 与缺省等价不构成「项目级显式覆盖」信号）
    ch_raw = raw.get("chain")
    if isinstance(ch_raw, dict):
        for _ckey in _CHAIN_INT_KEYS:
            _cval = ch_raw.get(_ckey)
            if isinstance(_cval, int) and not isinstance(_cval, bool) and _cval > 0:
                sources[f"chain.{_ckey}"] = "project"
        _cbl = ch_raw.get("blacklist")
        if isinstance(_cbl, list) and _cbl:
            sources["chain.blacklist"] = "project"
    return sources


# add-settings-system-tab：受管 admin.* 键缺省（与 ConfigLoader.get_admin_config
# 一致：enabled/interval/escalation/merge_breaker/shutdown/bug_repair_mode）
_ADMIN_DEFAULTS = {
    "enabled": True,
    "interval_minutes": 5,
    "escalation_cooldown_minutes": 60,
    "shutdown_drain_seconds": 1800,
    "bug_repair_mode": "inplace",
    # stuck-signal-hygiene D4：stuck 处置后静默期（分钟，缺省 120，
    # 与 ConfigLoader.get_admin_config 缺省一致）
    "stuck_silence_minutes": 120,
    # add-alert-self-heal-marking 5.2：自愈安静窗口缺省（与
    # ConfigLoader.get_admin_config / config.template.yaml 同源 1440）
    "self_heal_quiet_minutes": 1440,
    # consolidate-alerts-to-ops-page：叙事三键（narrative_enabled/
    # narrative_timeout_seconds/narrative_model）已随调查叙事生成链退役移除；
    # 存量用户 config 中的 narrative_* 残留键按未知键忽略，不回显不落盘。
}

# code-review item 10a004925a9a：admin 数值键范围谓词单源（键: (下界, 含下界)），
# 与写路径前置校验 / 合并视图校验 / sync 预检登记三处内联谓词同口径——写路径
# 只挡 Dashboard 写入，手工编辑 config.yaml 的范围脏值（如 interval_minutes:
# -3）绕过校验：回显若只校验类型则原样透出、来源标注仍标 project，而运行时
# 归一化（≤0 回缺省 / 负数夹 0）取的是另一个值，「来源徽标 / 回显值 / 生效值」
# 三方矛盾。回显与来源标注均按本表判定：范围非法回退缺省、不标 project。
_ADMIN_RANGE_MIN = {
    "interval_minutes": (0, False),            # > 0
    "escalation_cooldown_minutes": (0, True),  # >= 0
    "merge_breaker_threshold": (1, True),      # >= 1
    "shutdown_drain_seconds": (0, True),       # >= 0
    "stuck_silence_minutes": (0, True),        # >= 0
    "self_heal_quiet_minutes": (0, False),     # > 0
}

def _in_admin_range(key: str, val) -> bool:
    """数值键范围谓词（_ADMIN_RANGE_MIN 单源）；NaN 比较恒 False → 判非法。"""
    lower, inclusive = _ADMIN_RANGE_MIN[key]
    # code-review item 495d376f8ddf：非有限浮点（手工编辑 config.yaml 写入的
    # .inf）一并判范围非法——inf 与下界比较恒真，_managed_admin_keys 类型守卫
    # （接受 int/float）与本谓词双双放行，inf 原样进入 read_config /
    # read_effective_config 回显后经 _json(allow_nan=False) 序列化抛 ValueError，
    # 设置读接口持续 500（写路径已由 item 1912ddad3b4f 前置校验同后果拒绝）。
    # 口径同写路径 isfinite：仅对 float 调用，int 恒有限不转 float 以免超长
    # int 抛 OverflowError；判非法即回退缺省、来源标注不标 project，与
    # 「范围非法回退缺省」既有口径（item 10a004925a9a）一致
    if isinstance(val, float) and not math.isfinite(val):
        return False
    return val >= lower if inclusive else val > lower

def _managed_admin_keys(config: dict) -> dict:
    """受管 admin.* 键提取：全部受管键 + 缺省填充，不透传未知 admin 键/self_review 子段。

    与 llm/agents 段「缺省填充」形态一致：文件里为合法类型的值才回显，否则用缺省。
    merge_breaker_threshold 缺省沿用 agents.merge_breaker_threshold（未配置则为 2）；
    bug_repair_mode 仅 inplace/derive 回显，非法值回退缺省 inplace（写路径校验
    保证合法值才能落盘）。
    """
    admin = config.get("admin") if isinstance(config, dict) else None
    admin = admin if isinstance(admin, dict) else {}
    breaker = admin.get("merge_breaker_threshold")
    if not isinstance(breaker, int) or isinstance(breaker, bool) or breaker < 1:
        agents = config.get("agents") if isinstance(config, dict) else None
        breaker = agents.get("merge_breaker_threshold") if isinstance(agents, dict) else None
        if not isinstance(breaker, int) or isinstance(breaker, bool) or breaker < 1:
            breaker = 2
    out = {"merge_breaker_threshold": breaker}
    for key, default in _ADMIN_DEFAULTS.items():
        val = admin.get(key, default)
        if key == "enabled":
            # 严格 bool 回显：非 bool 回退缺省
            out[key] = val if isinstance(val, bool) else default
        elif key == "bug_repair_mode":
            # 字符串枚举：仅 inplace/derive 回显，非法/非字符串回退缺省
            out[key] = val if val in ("inplace", "derive") else default
        else:
            # 数值键：非数值/布尔一律回退缺省（写路径校验保证合法值才能落盘）
            # code-review item b4e719c0ad3a：写路径仅接受严格 int 的键
            # （shutdown_drain_seconds / self_heal_quiet_minutes）回显同口径
            # ——float 曾照常回显，用户基于回显保存却被 400 拒绝
            # （「显示合法却存不进去」死胡同）
            if key in (
                "shutdown_drain_seconds",
                "self_heal_quiet_minutes",
            ):
                if not _is_int_not_bool(val):
                    val = default
            elif not isinstance(val, (int, float)) or isinstance(val, bool):
                val = default
            # code-review item 10a004925a9a：补范围谓词（_ADMIN_RANGE_MIN
            # 单源，与写路径前置校验同口径）——类型合法但范围非法的手工
            # 脏值（如 interval_minutes: -3）此前原样透出，与运行时归一化
            # （≤0 回缺省 / 负数夹 0）互相矛盾；范围非法回退缺省
            if key in _ADMIN_RANGE_MIN and not _in_admin_range(key, val):
                val = default
            out[key] = val
    return out

def _default_echo_view(scope: str) -> dict:
    """read_config / read_effective_config 共用的缺省回显视图（单源）。

    两函数的缺省 result 块曾整块手工镜像，已两次实际漂移（impl_run_budget
    手写字面量 2→4；self_evolution.spec_run_at 单侧缺失，导致
    read_effective_config 的 resolve_config 异常早退路径返回形状少键）。
    抽此单源杜绝再漂移：以含 spec_run_at 的超集为基准；scope 原样落
    result["scope"]，raw_exists 恒缺省 False（read_effective_config 按项目
    文件存在性自行覆写）。
    """
    # 缺省回显块经读取器取缺省（单一天然来源，见 verify 块注释）
    from core.config import ConfigLoader as _CLICRT
    # code-review item 86e692a45f84：瞬断五键/规模预检缺省段取值——与提取路径
    # _echo_agents_view 同一单源（get_transient_config / get_scale_precheck_config
    # 传空配置即回缺省）
    from core.fast_track_result import get_scale_precheck_config as _get_sp

    _tcfg = _CLICRT.get_transient_config({})

    return {
        "llm": {},
        "agents": {
            "models": {},
            # 以下六标量（含下方 verify_redo_budget）缺省 ConfigLoader 无独立
            # 读取器（仅 validate 类型守卫），运行时缺省散落各消费点
            # _get_config(..., 缺省)——无 getter 可单源，暂保留字面量
            # （code-review item 4798a462e4c0）；调整缺省时 grep 键名对账
            # 消费点。注意 max_concurrent / max_turns 与消费点 fallback 已有
            # 分叉（pm_engine/dispatch/queue.py 5、runner/maintenance_runs 300
            # vs 此处 2/400），权威缺省裁决属独立条目，此处不单方面改值
            "max_concurrent": 2,
            "run_timeout_seconds": 9000,
            "max_turns": 400,
            "daily_run_limit": 50,
            "token_budget_millions": 50,
            # add-token-budget-escalation-tiers 3.4：预算近满收敛阈值缺省
            # None=未配置（缺省关闭——收敛复验减少覆盖属治理取舍，启用是
            # 显式项目决策；显式配置后经 _echo_agents_view 归一回显覆盖）
            "token_conserve_ratio": None,
            # 回显缺省与运行时单源（code-review item 3ee9a4e0d218）：取
            # DEFAULT_IMPL_RUN_BUDGET，勿再手写字面量（曾与运行时 6 漂移为 4）
            "impl_run_budget": DEFAULT_IMPL_RUN_BUDGET,
            # open-impl-budget-ceiling：预算上限缺省键（code-review item
            # 592c835632a0：缺此键则缺省回显段漏受管 agents 标量键，缺省值
            # 散落前端常量成第二来源；与 impl_run_budget 同款取运行时常量单源）
            "impl_run_budget_max": IMPL_RUN_BUDGET_MAX_DEFAULT,
            # verify_redo_budget 缺省同上方组注释（运行时 state_machine.
            # DEFAULT_VERIFY_REDO_BUDGET=3 同值）
            "verify_redo_budget": 3,
            # 同因重派熔断阈值缺省经读取器取（code-review item 4798a462e4c0，
            # 与提取路径 _echo_agents_view 同一单源）
            "max_same_cause_redispatches": _CLICRT.get_max_same_cause_redispatches({}),
            # fix-agent-lane-efficiency D1：子代理模型覆盖（缺省空串 = 用
            # provider model）；缺省经读取器取（code-review item 4798a462e4c0，
            # 同一单源）
            "subagent_model_override": _CLICRT.get_subagent_model_override({}),
            # fix-provider-transient-backoff（D6）瞬断五键 + 规模预检三键
            # （agents.scale_precheck）缺省恒回显（code-review item
            # 86e692a45f84：缺省段此前漏登记这两组键，config.yaml 缺失时
            # read_config 早退路径（1234/1245 行等）的 agents 段比
            # _echo_agents_view 恒填充面少六键，两读路径回显键集漂移——本文件
            # ca2ff5e421bd 已修的同型问题（缺省段手工镜像落后于读取器键集）
            # 漏登记面）。缺省经读取器取（与上方 stale_code_selfheal/arbiter/
            # chain 块同款范式，读取器缺省调整时不再静默落后；五键名单走
            # _TRANSIENT_KEYS 单源，与 _echo_agents_view 恒填充面逐键对齐）
            **{_tk: _tcfg[_tk] for _tk in _TRANSIENT_KEYS},
            "scale_precheck": _get_sp({}),
        },
        # gates 四键缺省经读取器取（code-review item 4798a462e4c0，与 verify 块
        # 同款单源——传空配置即回缺省，枚举/缺省调整时此处不再静默落后）
        "gates": {"approve_mode": _CLICRT.get_approve_mode({}),
                  "promote_mode": _CLICRT.get_promote_mode({}),
                  "spec_review_mode": _CLICRT.get_spec_review_mode({}),
                  "start_after_scope": _CLICRT.get_start_after_scope({})},
        "verify": {"static_scope": "main", "deps_mode": "hardlink", "serving_reclaim": {"enabled": True},
                   # add-impl-code-review-tuning：三运行参数恒回显缺省（与
                   # impl_code_review「缺省不回显」语义相反，spec「缺省回显」
                   # Scenario）。缺省值经 ConfigLoader 读取器取（传空配置即回
                   # 缺省）——单一来源，杜绝手工字面量镜像漂移（ocr 审查
                   # finding#2；保存时会把回显值显式落盘，镜像停在旧值会压过
                   # 新缺省，本次 2→4 已实际踩中）
                   "impl_code_review_timeout_sec": _CLICRT.get_impl_code_review_timeout_sec({}),
                   "impl_code_review_concurrency": _CLICRT.get_impl_code_review_concurrency({}),
                   # add-code-review-concurrency-and-429-resilience：全仓审查并发
                   # 缺省恒回显（与三运行参数「缺省回显」同款语义）
                   "repo_code_review_concurrency": _CLICRT.get_repo_code_review_concurrency({}),
                   "impl_code_review_effort": _CLICRT.get_impl_code_review_effort({}),
                   # add-impl-ocr-parallel-lane：join 双档模式恒回显缺省（gate——
                   # 与上方三运行参数「缺省回显」同款语义）
                   "impl_code_review_mode": _CLICRT.get_impl_code_review_mode({}),
                   # ocr 审查 finding#1：车道级硬超时同样纳入缺省回显（2400）
                   "impl_code_review_lane_timeout_sec": _CLICRT.get_impl_code_review_lane_timeout_sec({}),
                   # fix-agent-lane-efficiency D3：上下文经济性告警阈值（0=关闭）。
                   # 缺省经 ConfigLoader 读取器取（code-review item 431081458861，
                   # 与上方三运行参数同款单源——运行时 runner.py 曾内联同一字面量
                   # 200000 构成双源镜像，勿再手写）
                   "context_cost_per_turn_threshold": _CLICRT.get_context_cost_per_turn_threshold({})},
        # add-spec-archive D5：自动归档阈值（0 = 禁用）；缺省经读取器取
        # （code-review item 4798a462e4c0，与读路径同一单源）
        "archive": {"auto_threshold": _CLICRT.effective_auto_archive_threshold({})},
        # add-knowledge-atlas：知识真相源总开关；add-knowledge-atlas-maintenance：
        # 维护车道键。缺省经读取器取（code-review item 4798a462e4c0，与 verify
        # 块同款单源）；挑两键保持缺省段形状（完整生效键集仅段显式在场时经
        # 读路径回显，test_default_echo_view_has_knowledge 钉两键形状）
        "knowledge": {"enabled": _CLICRT.get_knowledge_config({})["enabled"],
                      "audit_enabled": _CLICRT.get_knowledge_lane_config({})["audit_enabled"]},
        # add-daily-self-review：admin.self_review 缺省段整段经读取器取
        # （code-review item ff34d2452de5：原 _DEFAULT_SELF_REVIEW 手工三键
        # 镜像缺 todo_head_restore，admin 段在场/缺席两路径回显键集漂移——
        # 与上方 code_review/arbiter/chain 块同范式，读取器键集调整时不再
        # 静默落后；缺键 run_at 经 _validated_run_at 静默回缺省，无告警副作用）
        "self_review": _CLICRT.get_self_review_config({}),
        # add-code-review-agent-and-quality-tab：admin.code_review 缺省段整段经
        # 读取器取（code-review item 2c59e744b2b5：原 _DEFAULT_CODE_REVIEW 手工
        # 镜像漏 manual_full_open_warn，admin 段在场/缺席两路径回显键集漂移——
        # 与 stale_code_selfheal/arbiter 块同范式，读取器键集调整时不再静默落后）
        "code_review": _CLICRT.get_code_review_config({}),
        # add-code-review-auto-fix：admin.code_review_fix 两键（缺省 false/20）
        "code_review_fix": dict(_DEFAULT_CODE_REVIEW_FIX),
        # add-test-regression-tab：admin.regression 键（缺省 false，周期全量回归开关）
        "regression": dict(_DEFAULT_REGRESSION),
        # add-settings-system-tab：admin.* 受管键全部（含缺省填充）
        "admin": dict(_ADMIN_DEFAULTS, merge_breaker_threshold=2),
        # add-spec-hooks：两级 hook 订阅配置（缺省空订阅，零行为）
        "hooks": {"global": [], "specs": {}},
        # add-stale-code-selfheal：陈旧自愈配置节（evo-reduce-stale-code-
        # selfheal-noise 2.4）。两键缺省经读取器取（code-review item
        # 4798a462e4c0，与 verify 块同款单源——避免设置页以旧值回填表单、
        # 用户保存即把旧缺省显式写入项目配置、静默覆盖新缺省）；挑两键保持
        # 缺省段形状（其余键无 Dashboard 面板）
        "stale_code_selfheal": {"enabled": _CLICRT.get_stale_code_selfheal_config({})["enabled"],
                                "idle_confirm_seconds": _CLICRT.get_stale_code_selfheal_config({})["idle_confirm_seconds"]},
        # add-framework-self-evolution：self_evolution 三键（code-review item
        # 42b017717b1e：两读路径统一含 spec_run_at，早退路径形状不缺键）。
        # 缺省经读取器取（code-review item ca2ff5e421bd：get_self_evolution_
        # config 即现成单源，与上方 stale_code_selfheal/arbiter/chain 块同款
        # 范式——此前手写字面量镜像，运行时缺省调整后早退路径（文件缺失/
        # 解析失败/resolve_config 异常）回显旧值，用户保存会把旧缺省显式
        # 落盘压过新缺省）
        "self_evolution": _CLICRT.get_self_evolution_config({}),
        # add-arbiter-lane：arbiter 六键缺省经读取器取（与 verify/stale_code_
        # selfheal 块同款单源——避免设置页以旧值回填表单、用户保存即把旧
        # 缺省显式写入项目配置、静默覆盖新缺省）
        "arbiter": _CLICRT.get_arbiter_config({}),
        # add-escalation-chain-admin-arbiter 5.3：chain 四键缺省经读取器取
        # （与 arbiter 块同款单源——避免设置页以旧值回填表单、用户保存即把
        # 旧缺省显式写入项目配置、静默覆盖新缺省）
        "chain": _CLICRT.get_chain_config({}),
        # evo-merge-back-wip-artifact-scope / fix-artifact-paths-hardcoded-default：
        # worktree 产物键缺省（空列表=未配置；has_build_artifacts 缺省 None=未裁决）
        # add-merged-branch-gc：branch_gc 两键缺省经读取器取（code-review item
        # 4798a462e4c0，与 verify 块同款单源——避免设置页以旧值回填表单、用户
        # 保存即把旧缺省显式写入项目配置）
        "worktree": {
            "build_artifact_paths": [],
            "has_build_artifacts": None,
            "branch_gc": _CLICRT.get_branch_gc_config({}),
        },
        "scope": scope,
        # 实际解析路径（fix-windows-service-userprofile 3.1）：缺省 None，
        # 由 read_config / read_effective_config 按各自解析路径覆写——
        # 设置页 !raw_exists 提示附带该路径，「进程解析到哪个 home」漂移
        # 在界面直接可见（user=解析的用户级 config.yaml；project=项目级）
        "path": None,
        "raw_exists": False,
        # code-review item 7e414f8f4485：description 顶层缺省键——正常路径由
        # project.description 提取填充（非 str/缺失 → ""），缺省置空串保证
        # resolve_config 异常早退路径返回形状与正常路径一致
        "description": "",
        # project-description-bilingual：英文简介顶层回显键，口径同 description
        # （project.description_en 提取；非 str/缺失 → ""）
        "description_en": "",
        "sources": _managed_key_sources({}),
        "error": None,
    }

def read_config(scope_root, scope: str = "project") -> dict:
    """读取指定作用域文件的受管配置段。

    scope="project"：读 <scope_root>/.fenix/config.yaml（现状）；
    scope="user"：读 ~/.fenix/config.yaml（scope_root 忽略）。

    返回: {"llm": {...}, "agents": {"models": {...}, "max_concurrent": int},
            "gates": {"approve_mode": ...}, "scope": "user"|"project",
            "path": str, "raw_exists": bool, "sources": {...}, "error": str|null}
    path 为本 scope 实际解析的配置文件路径（user=门面 USER_CONFIG_PATH，
    project=<scope_root>/.fenix/config.yaml），缺文件早退路径同样携带——
    设置页 !raw_exists 提示消费该字段展示解析路径（服务环境 USERPROFILE
    漂移时「解析到哪个 home」一眼可见），前端不二次推导。
    容错：文件不存在返回空结构 + raw_exists=False；解析失败返回 error。
    """
    import core.dashboard.data as _facade

    # 单点导入（code-review item 96d66b60fdd0）：对齐 read_effective_config 写法
    # ——原函数体内以 _CL/_CLAM/_CLPM 等约九个别名重复局部导入同一个
    # ConfigLoader，别名与用途的对应全靠猜缩写，纯命名噪音（局部导入有缓存，
    # 无性能差异）；统一函数头一次导入后全函数用本名。
    from core.config import ConfigLoader

    config_path = (
        _facade.USER_CONFIG_PATH if scope == "user" else Path(scope_root) / ".fenix" / "config.yaml"
    )
    # 缺省回显块单源（code-review item 42b017717b1e）：与 read_effective_config
    # 共用 _default_echo_view，杜绝手工镜像漂移（self_evolution.spec_run_at
    # 曾单侧漂移）
    result = _default_echo_view(scope)
    # 实际解析路径覆写（fix-windows-service-userprofile 3.1）：置于缺文件
    # 早退之前——raw_exists=False 场景正是本字段的可见性目的
    result["path"] = str(config_path)
    if scope == "user":
        result["sources"] = {k: "user" for k in _SOURCE_KEYS}
    # 入口探测容错（code-review item a6c5c098c15c，与 spec_archive.py 归档
    # 入口探测同族口径）：pathlib exists() 仅吞 ENOENT/ENOTDIR，EACCES/EIO
    # 上抛会穿出「以 result.error 报错、不裸抛」形态成 500——按下方解析失败
    # 同款 error + return result 形态降级。
    try:
        path_present = config_path.exists()
    except OSError as e:
        result["error"] = f"配置文件探测失败: {e}"
        return result
    if not path_present:
        return result
    result["raw_exists"] = True
    try:
        with config_path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as e:
        # UnicodeDecodeError：PyYAML 对已解码 str 流不包装异常，文件为非 UTF8
        # 编码（如 GBK）时 stream.read() 抛出——既非 YAMLError 也非 OSError，
        # 缺则逃出 except 直达 HTTP 层成 500（code-review item eeec7a6f3ff5）
        result["error"] = f"配置文件解析失败: {e}"
        return result
    if not isinstance(raw, dict):
        result["error"] = "配置文件顶层不是对象"
        return result

    if scope == "project":
        result["sources"] = _managed_key_sources(raw)

    # 提取受管键（白名单制）：受管键集单源见 _SOURCE_KEYS（来源标注 + read 回显
    # 共用），合并口径见 _deep_merge_managed——此处不逐键列举以免再次滞后
    # （code-review item 69e746b3264d：原行仅列举早期四键，与实际几十键范围严重滞后）
    # [fenix-ignore:6032b09cf68a] apikey 掩码需配对写侧 mask-keep，而 llm 为整段替换写入且生效视图跨 user/project 作用域（哨兵落盘毁配置或跨作用域复制密钥），属成面改动不实施
    if isinstance(raw.get("llm"), dict):
        # code-review item b4008c58cd98：llm 段回显对齐 hooks 段（ec08034071b4）
        # 同款 JSON 安全过滤——写侧 _validate_llm 不校验段内未知键，HTTP JSON
        # 可直传 Infinity/NaN、手工 YAML 可写 .inf/.nan，原样透传会令
        # _json(allow_nan=False) 序列化抛 ValueError、该作用域设置读接口持续
        # 500；透传前剪除非有限浮点等不可序列化毒值，其余结构原样保留。
        # _json_safe_hooks_value 系 hooks 助手复用为通用配置安全过滤（逻辑与
        # 段名无关）；上方 [fenix-ignore:6032b09cf68a] 的 apikey 掩码取舍不变。
        result["llm"] = _json_safe_hooks_value(raw["llm"])
    # agents 段提取单源（code-review item 064990ee9f00）：与
    # read_effective_config 共用 _echo_agents_view，杜绝逐键手工镜像漂移。
    # 分档边界：verify/agents 两段已单源收编；gates/archive/knowledge/agent/
    # admin*/hooks/stale_code_selfheal/self_evolution/worktree 段两路机制有差
    # （枚举过滤 vs getter 生效值、段级显式守卫），仍为镜像暂不收编。
    # update 覆盖默认（不整段替换，避免清空缺省值——code-review item d73ee0a33fbe）
    result["agents"].update(_echo_agents_view(raw))
    gates_raw = raw.get("gates")
    # code-review item 775c04d26905：合法枚举才回显（非法值留空由缺省段 manual
    # 兜底，与运行时 get_approve_mode 回退 manual 口径一致；对齐同段 promote_mode
    # / spec_review_mode / start_after_scope 的过滤写法），杜绝手工脏值直显。
    # 枚举集与 write_config 校验同源（ConfigLoader.VALID_APPROVE_MODES）。
    if isinstance(gates_raw, dict) and gates_raw.get("approve_mode") in ConfigLoader.VALID_APPROVE_MODES:
        # add-start-after-scope-config 3.2：MUST NOT 整段替换 result["gates"]
        # ——项目级显式配置 approve_mode 时其余 gates 键（promote_mode /
        # spec_review_mode / start_after_scope）会在此分支后被丢弃（实测复现）。
        # 改为单键赋值，保留其余键（对齐其余分支写法）。
        result.setdefault("gates", {})["approve_mode"] = gates_raw["approve_mode"]
    # add-draft-promotion-gate：promote_mode 提取（合法枚举才回显，非法留空由读侧缺省兜底；
    # code-review item 47a9bd170bc6：枚举集改引 ConfigLoader.VALID_PROMOTE_MODES
    # 单源，对齐上方 approve_mode 的常量写法，杜绝枚举扩充时硬编码处先漂移）
    if (
        isinstance(gates_raw, dict)
        and gates_raw.get("promote_mode") in ConfigLoader.VALID_PROMOTE_MODES
    ):
        result.setdefault("gates", {})["promote_mode"] = gates_raw["promote_mode"]
    # add-spec-review-gate：spec_review_mode 提取（合法枚举才回显，非法留空由读侧缺省兜底；
    # code-review item 7ed7a7eef548：枚举集改引 ConfigLoader.VALID_SPEC_REVIEW_MODES
    # 单源，对齐上方 approve_mode/promote_mode 的常量写法，杜绝枚举扩充时硬编码处先漂移）
    if isinstance(gates_raw, dict) and gates_raw.get("spec_review_mode") in ConfigLoader.VALID_SPEC_REVIEW_MODES:
        result.setdefault("gates", {})["spec_review_mode"] = gates_raw["spec_review_mode"]
    # add-start-after-scope-config：start_after_scope 提取（合法枚举才回显，
    # 非法留空由读侧缺省兜底，对齐 spec_review_mode 写法；
    # code-review item 7ed7a7eef548：同上改引 VALID_START_AFTER_SCOPES 单源）
    if isinstance(gates_raw, dict) and gates_raw.get("start_after_scope") in ConfigLoader.VALID_START_AFTER_SCOPES:
        result.setdefault("gates", {})["start_after_scope"] = gates_raw["start_after_scope"]
    # verify 段提取单源（code-review item 064990ee9f00）：与
    # read_effective_config 共用 _echo_verify_view（含七运行参数键），杜绝
    # 逐键手工镜像漂移；verify 段缺失/非 dict 时助手返回空覆盖（保留缺省段）
    result["verify"].update(_echo_verify_view(raw))
    archive_raw = raw.get("archive")
    if isinstance(archive_raw, dict):
        result["archive"] = {"auto_threshold": ConfigLoader.effective_auto_archive_threshold(raw)}
    # add-knowledge-atlas：knowledge 段回显（段在文件中显式出现才覆盖缺省，
    # 与 archive 同型——避免未配置段以回显形态伪装成已配置）；合并后段内键
    # 共存（enabled 蒸馏总开关 + audit_enabled 维护车道），
    # 各经生效助手归一（非法值回落缺省）
    if isinstance(raw.get("knowledge"), dict):
        result["knowledge"] = {
            **ConfigLoader.get_knowledge_lane_config(raw),
            **ConfigLoader.get_knowledge_config(raw),
        }
    # add-harness-adapter-layer 6.3：agent.harness 回显（段在文件中显式出现才
    # 覆盖缺省，与 archive/knowledge 同型）；经 ConfigLoader.get_harness 归一
    # （非法值回退 claude 并告警，回显与生效值一致）
    if isinstance(raw.get("agent"), dict):
        result["agent"] = {"harness": ConfigLoader.get_harness(raw)}
    # add-daily-self-review：admin.self_review 三键（经 ConfigLoader 生效值回显）
    admin_raw = raw.get("admin")
    if isinstance(admin_raw, dict):
        result["self_review"] = ConfigLoader.get_self_review_config(raw)
        # add-code-review-agent-and-quality-tab：admin.code_review 两键
        # （经 ConfigLoader 生效值回显，与 self_review 同形态：顶层独立子键、
        # 不进 _managed_admin_keys 键集）
        result["code_review"] = ConfigLoader.get_code_review_config(raw)
        # add-code-review-auto-fix：admin.code_review_fix 两键（经 ConfigLoader
        # 生效值回显，与 code_review 同形态：顶层独立子键）
        result["code_review_fix"] = ConfigLoader.get_code_review_fix_config(raw)
        # add-test-regression-tab：admin.regression 键（经 ConfigLoader 生效值
        # 回显，与 code_review 同形态：顶层独立子键、不进 _managed_admin_keys
        # 键集——未知 admin 键由白名单狭窄回显，读不懂写入值）
        result["regression"] = ConfigLoader.get_regression_config(raw)
    # add-settings-system-tab：受管 admin 键提取（含缺省填充，不透传未知键）
    # code-review item ed2d95ed11a4：改为无条件调用，与 read_effective_config
    # 对齐——admin 段缺失时此前整块跳过，merge_breaker_threshold 的
    # admin→agents→2 回退链失效（回显落缺省视图硬编码 2，与运行时
    # get_admin_config 的 agents 回退生效值矛盾）；本函数对缺失/非 dict
    # admin 段本就按空段容错，无条件调用不引入新失败面
    result["admin"] = _managed_admin_keys(raw)
    # add-spec-hooks：hooks 段透传（读回 UI 编辑视图）。code-review item
    # ec08034071b4：写侧 validate_hooks_config 只校验已知结构/字段，未知键与
    # 未知字段可携带 .inf/.nan 落盘（HTTP JSON 直传 Infinity/NaN 或手工
    # YAML），原样透传会令 _json(allow_nan=False) 序列化抛 ValueError、该
    # 作用域设置读接口此后持续 500——透传前经 JSON 安全过滤剪除毒值（切断
    # 「落盘 → 回显」传播链），其余结构原样保留。
    hooks_raw = raw.get("hooks")
    if isinstance(hooks_raw, dict):
        result["hooks"] = _json_safe_hooks_value(hooks_raw)
    # add-stale-code-selfheal：陈旧自愈节回显（经 ConfigLoader 生效值——非法值
    # 回退缺省，回显与生效值一致）
    result["stale_code_selfheal"] = ConfigLoader.get_stale_code_selfheal_config(raw)
    # add-framework-self-evolution：self_evolution 节回显（经 get_self_evolution_config
    # 生效值——非法值回退缺省，回显与生效值一致；用户级全局键）
    result["self_evolution"] = ConfigLoader.get_self_evolution_config(raw)
    # add-arbiter-lane：arbiter 节回显（经 ConfigLoader 生效值——非法值回退
    # 缺省，回显与生效值一致）
    result["arbiter"] = ConfigLoader.get_arbiter_config(raw)
    # add-escalation-chain-admin-arbiter 5.3：chain 节回显（经 get_chain_config
    # 生效值——非法值回退缺省，回显与生效值一致）
    result["chain"] = ConfigLoader.get_chain_config(raw)
    # evo-merge-back-wip-artifact-scope：产物路径回显（worktree_config_view，
    # 非法形态回显空列表 = 未配置，与解析侧 fail-safe 一致）
    from core.worktree_manager.artifact_paths import worktree_config_view as _wtcv

    result["worktree"] = _wtcv(raw)
    # add-merged-branch-gc：分支 GC 两键回显（经 ConfigLoader 生效值——非法值
    # 回退缺省，回显与生效值一致，与 stale_code_selfheal 回显同型）
    result["worktree"]["branch_gc"] = ConfigLoader.get_branch_gc_config(raw)
    return result


# 配置解析签名缓存（dashboard-spec-summary-index D4）：read_effective_config
# 按 (项目根路径, 用户级签名, 项目级签名) 缓存，签名为 (mtime_ns, size)；
# 写后自然失效。
_EFFECTIVE_CONFIG_CACHE: dict = {}
_EFFECTIVE_CONFIG_CACHE_MAX = 512

def _config_file_sig(path: Path):
    """配置文件签名 (mtime_ns, size)；缺失返回 None。"""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


# 公开访问面（code-review item 5d821006cf18）：summary.py 跨组引用改用公开名，
# 与 _config_file_sig 同一函数对象单源绑定。
config_file_sig = _config_file_sig

def read_effective_config(project_root) -> dict:
    """项目模式有效配置视图：受管键取 resolve_config 有效合并值 + sources 标注。

    返回: {"llm": {...}, "agents": {"models": {...}, "max_concurrent": int},
            "gates": {"approve_mode": ...}, "scope": "project", "path": str,
            "raw_exists": bool, "sources": {...}, "error": str|null,
            "description": str, "description_en": str}
    path 为项目级配置解析路径（<project_root>/.fenix/config.yaml，与
    read_config 同口径——设置页缺失提示消费，前端不二次推导）；
    sources[key] = "project" 当该键在项目级文件显式定义，否则 "user"（继承用户级或默认）。

    配置解析缓存（D4）：以 (项目根路径, 用户级 config.yaml 签名, 项目级
    config.yaml 签名) 为键缓存解析结果（签名为 (mtime_ns, size)，路径维度
    防不同项目同签名撞键）；命中直接返回深拷贝，不重读文件。仅解析成功
    （error 为 None）的结果写缓存，错误视图每次现读现返回（code-review
    item a8ffe3b6a8ae）。
    """
    from core.config import ConfigLoader

    proot = Path(project_root)
    proj_path = proot / ".fenix" / "config.yaml"

    import core.dashboard.data as _facade

    # 键含项目根路径（code-review item 8f604abe8377）：仅签名会撞键——不同项目
    # config.yaml 保留 mtime 复制后签名相同即互相串用缓存视图。
    cache_key = (str(proot), _config_file_sig(_facade.USER_CONFIG_PATH), _config_file_sig(proj_path))
    cached = _EFFECTIVE_CONFIG_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)

    # 缺省回显块单源（code-review item 42b017717b1e）：与 read_config 共用
    # _default_echo_view——含 self_evolution.spec_run_at 超集，resolve_config
    # 异常早退路径的返回形状与正常路径/项目级读路径一致；raw_exists 按项目
    # 文件存在性覆写（本函数语义）。
    result = _default_echo_view("project")
    # 实际解析路径覆写（fix-windows-service-userprofile 3.1）：与 read_config
    # 同口径，resolve_config 异常早退路径同样携带（形状一致）
    result["path"] = str(proj_path)
    # 入口探测容错（code-review item a6c5c098c15c，与 spec_archive.py 归档
    # 入口探测同族口径）：pathlib exists() 仅吞 ENOENT/ENOTDIR，EACCES/EIO
    # 上抛会穿出本函数成 500——探测失败按 False 降级并记 error（不阻断
    # 合并视图，与下方解析失败同口径；error 非 None 的视图不写缓存）。
    # 原 raw_exists 赋值与下方 sources 读取前置的两处重复探测收拢为一次。
    try:
        proj_present = proj_path.exists()
    except OSError as e:
        proj_present = False
        result["error"] = f"配置文件探测失败: {e}"
    result["raw_exists"] = proj_present
    # add-iv-workstation-flavors 1.4：集成验证工位形态缺省回显（详情页确认层
    # 取配置缺省）。先落缺省 windows，保证 resolve_config 异常早退路径形状
    # 一致；解析成功后经形态归一助手覆写（非法/缺失 → windows）。
    result["iv"] = {"flavor": "windows"}

    # 项目级文件显式定义 → sources 标注；解析失败记录 error 不阻断合并视图
    if proj_present:
        try:
            with proj_path.open("r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f) or {}
            if isinstance(loaded, dict):
                result["sources"] = _managed_key_sources(loaded)
            else:
                result["error"] = "配置文件顶层不是对象"
        except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as e:
            # UnicodeDecodeError：非 UTF8 编码文件 read() 即抛（code-review
            # item eeec7a6f3ff5，与五处 yaml 读取点同款口径）
            result["error"] = f"配置文件解析失败: {e}"

    try:
        effective = ConfigLoader.resolve_config(proot)
    except Exception as e:
        # code-review item a8ffe3b6a8ae：错误视图不写缓存——缓存键只含文件
        # (mtime_ns, size) 签名，错误结果入缓存后瞬时故障在文件未变更期间
        # 持续命中；错误视图每次现读现返回，下次请求自然恢复。
        # code-review item 951f9605ba9d：项目级文件解析失败已在 result["error"]
        # 落更具体根因（含 yaml 行号/编码信息）时保留首条，不用二次解析的
        # 泛化文案覆盖。
        if not result.get("error"):
            result["error"] = f"有效配置解析失败: {e}"
        return result

    # 提取受管键（有效合并值）
    # [fenix-ignore:6032b09cf68a] apikey 掩码需配对写侧 mask-keep，而 llm 为整段替换写入且生效视图跨 user/project 作用域（哨兵落盘毁配置或跨作用域复制密钥），属成面改动不实施
    if isinstance(effective.get("llm"), dict):
        # code-review item b4008c58cd98：与 read_config 透传点同款 JSON 安全
        # 过滤（hooks 助手 _json_safe_hooks_value 复用为通用配置安全过滤——
        # 剪除非有限浮点等不可序列化毒值，其余结构原样保留，防 _json
        # (allow_nan=False) 序列化失败致设置读接口持续 500）。
        result["llm"] = _json_safe_hooks_value(effective["llm"])
    # agents 段提取单源（code-review item 064990ee9f00）：与 read_config 共用
    # _echo_agents_view（分档边界见 read_config 同名注释处），杜绝逐键手工
    # 镜像漂移；update 覆盖默认（不整段替换，保留缺省键）。
    # 子代理模型覆盖生效值回显语义不变（code-review item d1b9c5631669）：
    # 缺省视图恒空串，经 get_subagent_model_override 单点归一化（str 剥空白，
    # 非法类型回空串）——不回填则项目作用域覆盖值在有效配置视图恒显示空串，
    # 且 merge 分支把空串定义为「显式清除覆盖」，前端基于有效视图构造
    # agents patch 保存会静默清掉磁盘配置值。
    result["agents"].update(_echo_agents_view(effective))
    # add-start-after-scope-config 3.2：MUST NOT 整段替换 result["gates"]
    # （同 read_config 既有缺陷——其余 gates 键在分支后丢失），单键赋值。
    # code-review item 775c04d26905：经 get_approve_mode 生效值归一（缺失/非法
    # 值回退 manual，回显与运行时生效值一致——对齐同段 spec_review_mode /
    # start_after_scope 的 getter 单点写法），杜绝手工脏值直显。
    result.setdefault("gates", {})["approve_mode"] = ConfigLoader.get_approve_mode(effective)
    # add-draft-promotion-gate：草稿晋升模式回显（code-review item 47a9bd170bc6：
    # 改经 get_promote_mode 生效值归一，缺失/非法回退缺省 auto——对齐同段
    # approve_mode 的 getter 单点写法，不再硬编码枚举元组手工判定）
    result.setdefault("gates", {})["promote_mode"] = ConfigLoader.get_promote_mode(effective)
    # add-spec-review-gate：方案评审模式回显（经 get_spec_review_mode 生效值，
    # 非法值/缺失回退缺省 auto——与 ConfigLoader 单点同源，回显与生效值一致）
    if "gates" not in result:
        result["gates"] = {}
    result["gates"]["spec_review_mode"] = ConfigLoader.get_spec_review_mode(effective)
    # add-start-after-scope-config：start_after 门控覆盖范围回显（经
    # get_start_after_scope 生效值，缺失/非法回退 dispatch——与 getter 单点同源）
    result["gates"]["start_after_scope"] = ConfigLoader.get_start_after_scope(effective)
    # verify 段提取单源（code-review item 064990ee9f00）：与 read_config 共用
    # _echo_verify_view（含七运行参数键），杜绝逐键手工镜像漂移。原单侧缺失的
    # verify.context_cost_per_turn_threshold 生效值回显随单源化补齐——有效
    # 视图不再恒显示缺省 200000（即条目所述「漏一处即一侧回显缺失」的现存
    # 漂移实例）。
    result["verify"].update(_echo_verify_view(effective))
    # add-spec-archive D5：经生效助手取值（非法配置回落默认 50，设置页回显一致）
    result["archive"] = {"auto_threshold": ConfigLoader.effective_auto_archive_threshold(effective)}
    # add-knowledge-atlas：经生效助手取值（非法值回退 true，设置页回显一致）；
    # 合并后段内键共存（enabled 总开关 + 维护车道键）
    result["knowledge"] = {
        **ConfigLoader.get_knowledge_lane_config(effective),
        **ConfigLoader.get_knowledge_config(effective),
    }
    # add-harness-adapter-layer 6.3：agent.harness 生效值回显（与 knowledge 同
    # 形态：经 get_harness 归一，缺省/非法值回退 claude，回显与生效一致）
    result["agent"] = {"harness": ConfigLoader.get_harness(effective)}
    # add-daily-self-review：经生效助手取值（run_at 非法值回退 02:00，回显一致）
    result["self_review"] = ConfigLoader.get_self_review_config(effective)
    # add-code-review-agent-and-quality-tab：code_review 生效值回显（与
    # self_review 同形态：顶层独立子键、经 get_code_review_config 归一化缺省）
    result["code_review"] = ConfigLoader.get_code_review_config(effective)
    # add-code-review-auto-fix：code_review_fix 生效值回显（同形态）
    result["code_review_fix"] = ConfigLoader.get_code_review_fix_config(effective)
    # add-test-regression-tab：regression 生效值回显（与 code_review 同形态：
    # 顶层独立子键、经 get_regression_config 归一化缺省）
    result["regression"] = ConfigLoader.get_regression_config(effective)
    # add-settings-system-tab：受管 admin 键提取（含缺省填充，不透传未知键）
    result["admin"] = _managed_admin_keys(effective)
    # add-spec-hooks：hooks 段有效值透传（读回 UI 编辑视图）。code-review item
    # ec08034071b4：与 read_config 透传点同款 JSON 安全过滤（剪除非有限浮点等
    # 不可序列化毒值，防 _json(allow_nan=False) 序列化失败致设置读接口持续 500），
    # 其余结构原样保留。
    hooks_eff = effective.get("hooks")
    if isinstance(hooks_eff, dict):
        result["hooks"] = _json_safe_hooks_value(hooks_eff)
    # add-stale-code-selfheal：陈旧自愈节有效值回显（经生效助手取值——非法值
    # 回退缺省，设置页回显与生效值一致）
    result["stale_code_selfheal"] = ConfigLoader.get_stale_code_selfheal_config(effective)
    # add-framework-self-evolution：self_evolution 用户级生效值透出（项目级视图
    # 只读展示全局键，面板在项目级作用域下据此置只读）
    result["self_evolution"] = ConfigLoader.get_self_evolution_config(effective)
    # add-arbiter-lane：arbiter 节生效值回显（与 read_config 同型——非法值
    # 回退缺省，设置页回显与生效值一致）
    result["arbiter"] = ConfigLoader.get_arbiter_config(effective)
    # add-escalation-chain-admin-arbiter 5.3：chain 节生效值回显（与 read_config
    # 同型——非法值回退缺省，设置页回显与生效值一致）
    result["chain"] = ConfigLoader.get_chain_config(effective)
    # evo-merge-back-wip-artifact-scope：产物路径回显（有效合并视图，非法形态回显空列表）
    from core.worktree_manager.artifact_paths import worktree_config_view as _wtcv

    result["worktree"] = _wtcv(effective)
    # add-merged-branch-gc：分支 GC 两键生效值回显（与 read_config 同型，
    # 经 ConfigLoader 归一——非法值回退缺省，回显与生效值一致）
    result["worktree"]["branch_gc"] = ConfigLoader.get_branch_gc_config(effective)
    # add-iv-workstation-flavors 1.4：iv.flavor 生效值回显（沿 timeline.py
    # lazy import 先例，消费核心车道的形态归一助手单源——非法/缺失归一
    # windows，与车道建轮实际生效值一致；设置页不新增 UI）
    try:
        from core.integration_verify import normalize_iv_flavor as _normalize_iv_flavor

        result["iv"] = {
            "flavor": _normalize_iv_flavor(
                ConfigLoader.get(effective, "iv.flavor", "windows")),
        }
    except Exception:  # noqa: BLE001 — 回显故障不阻断配置读（保留缺省 windows）
        result["iv"] = {"flavor": "windows"}

    # 提取 project.description / project.description_en → 顶层同名回显键
    # （非 str 或缺失 → ""）。两键独立提取：仅配置其中一种语言时另一语言回显
    # 空串，展示侧按语言回退另一语言（不在此处做回退——回显须反映落盘真值，
    # 设置页编辑区据此区分「未填写」与「已填写」）
    project_eff = effective.get("project")
    if isinstance(project_eff, dict) and isinstance(project_eff.get("description"), str):
        result["description"] = project_eff["description"]
    else:
        result["description"] = ""
    if isinstance(project_eff, dict) and isinstance(project_eff.get("description_en"), str):
        result["description_en"] = project_eff["description_en"]
    else:
        result["description_en"] = ""

    # code-review item a8ffe3b6a8ae：仅解析成功（error 为 None）才写缓存；
    # 项目文件读取/解析失败的错误视图不缓存（错误视图每次现读现返回，
    # 瞬时故障在下一次请求自然恢复，不被文件签名钉死）
    if result["error"] is None:
        # code-review item 2ee7175b2aeb：超限改为逐出最早写入条目（dict 保序
        # FIFO），不再整体 clear()——多项目并发下全清会让下一轮请求集体落回
        # resolve_config 全量解析（突发重解析刺峰）；`>=` 判定使缓存稳态
        # 收敛于 _EFFECTIVE_CONFIG_CACHE_MAX 条，边界语义明确
        if len(_EFFECTIVE_CONFIG_CACHE) >= _EFFECTIVE_CONFIG_CACHE_MAX:
            # code-review item 4ae5b9d62b24：next(iter(...)) 是对共享模块级
            # dict 的活迭代，与 ThreadingHTTPServer 并发请求线程同刻插入新键
            # （触发扩容）相撞可抛 RuntimeError 沿 read_effective_config 穿透
            # 成 500——对齐 quality_gates 车道指纹缓存 da411411c317 同款防护：
            # 冲突时跳过本轮逐出（缓存暂超上限一条，下轮收敛）
            try:
                _EFFECTIVE_CONFIG_CACHE.pop(next(iter(_EFFECTIVE_CONFIG_CACHE)), None)
            except RuntimeError:
                pass
        _EFFECTIVE_CONFIG_CACHE[cache_key] = copy.deepcopy(result)
    return result

def _apply_guarded_subkeys(patch_sub: dict, existing, subkey_preds: dict) -> dict:
    """受管子段逐键守卫合并：只应用 subkey_preds 登记且谓词放行的子键。

    code-review item baa0aad69634：admin.code_review 的顶层 patch 与嵌套 sync
    （{"admin": {"code_review": {...}}}）两路合并分支曾各存一份近复制实现
    （仅键名替换），新增子键须双处同步、漏一处即「保存被静默吞掉」（同款坑
    实证见 5607e1eab677）。现两路都委托本助手，谓词表单源复用
    _SYNC_DICT_SUBKEY_APPLY 同一登记——合并口径与 synced 回执裁剪口径共用一份。
    """
    merged_sub = dict(existing) if isinstance(existing, dict) else {}
    for _sk, _pred in subkey_preds.items():
        if _sk in patch_sub and _pred(patch_sub[_sk]):
            merged_sub[_sk] = patch_sub[_sk]
    return merged_sub

def _deep_merge_managed(raw_config: dict, patch: dict) -> dict:
    """把 patch 中的受管键合并到 raw_config，返回新 dict（不修改原对象）。

    合并总则（白名单制）：只有函数体内显式写出合并分支的键才会被应用，
    未列出合并分支的键一律静默丢弃（不透传、不报错）。受管键集的权威
    来源是 _SOURCE_KEYS（受管键总清单，来源标注 + read 回显共用；agents
    数值标量键经 _AGENTS_MERGE_KEYS 与本函数共享同一名单）与
    _SYNC_PAGE_KEYS（「同步用户级设置」的页签级白名单），本 docstring
    不逐键罗列以免再次滞后于函数体。

    新增受管键必须同步三处，缺一即「界面可填、保存被静默吞掉」：
    1. read 回显（read_config / read_effective_config 白名单提取）
    2. merge 分支（在本函数内补显式分支）
    3. write 校验（write_config 前置合法性校验）
    函数体内多处「缺合并分支会被静默丢弃」的事故注释均源于漏掉第 2 处。

    分支形态举例（完整分支以函数体为准）：
    - hooks: 整体替换（patch 中存在即替换，不存在则保留原段）
    - llm: providers 整体替换、段内其余键逐键替换（patch 只带 providers 时
      llm 段其余键保留——item 9a727bd02545）
    - agents.models: 整体替换（只动 models，其它 agents 子键走各自分支）
    - agents.max_concurrent 等数值标量键: patch 提供即透传（合法性由
      write_config 前置校验把关）
    - gates.approve_mode / gates.promote_mode: 只替换对应子键
    """
    merged = copy.deepcopy(raw_config)

    # code-review item 9a727bd02545：providers 子键级合并（原整体替换会把项目级
    # llm 段内 providers 之外的键静默抹掉——「同步用户级设置」llm 页白名单只挑
    # providers 构造 patch，与 agents.models 同款只动本键、保留段内其余键）。
    # 段内其余键仍须逐键替换（回归修复：只合并 providers 会让 patch 段内
    # providers 之外的键被静默丢弃、write_config 仍返回 ok——与 promote_mode
    # 等历史「缺合并分支被静默丢弃」同坑）
    if "llm" in patch and isinstance(patch["llm"], dict):
        # code-review item 221ee6812398：providers 显式 null = 未提交不落盘
        # （gates 四键 0b71f3981bae / agents 标量键 98e14b733859 同款约定），
        # 段入口同款「有非 null 键才建段」——无守卫时直存
        # {"llm": {"providers": null}} 或用户级手工 null 经「同步用户级设置」
        # （llm 段在 _SYNC_PAGE_APPLY_PREDICATES 无登记、预检放行）会以 null
        # 覆盖项目级既有 provider 列表（含 baseurl/apikey，静默数据丢失）：
        # merged 视图校验带 _providers is not None 前置、_validate_llm 对
        # providers None 直接 return，最后防线只能落在本分支
        if not isinstance(merged.get("llm"), dict) and any(
            _v is not None for _v in patch["llm"].values()
        ):
            merged["llm"] = {}
        for _llk, _llv in patch["llm"].items():
            # providers 列表整体替换（不逐项合并）；其余键逐键替换；
            # code-review item 7f84fb32b947：providers 与段内其余键统一补
            # is not None 守卫（显式 null = 未提交不落盘，对齐 gates 分支
            # 逐键守卫形态）——全 null patch（如 {"llm": {"name": null}}）经
            # 上方 any() 判 False 不建段时，无守卫的下标赋值对缺失段 KeyError、
            # 对存量非 dict 脏值 TypeError，沿 write_config {ok, error} 契约
            # 穿透成 500
            if _llv is None:
                continue
            merged["llm"][_llk] = copy.deepcopy(_llv)

    if "agents" in patch and isinstance(patch["agents"], dict):
        if not isinstance(merged.get("agents"), dict):
            merged["agents"] = {}
        if "models" in patch["agents"]:
            merged["agents"]["models"] = copy.deepcopy(patch["agents"]["models"])
        # 数值标量键统一合并分支（历史 token_budget/verify_redo/scale_precheck 缺分支被静默丢弃）
        # code-review item 98e14b733859：补 is not None 守卫（显式 null = 未提交
        # 不落盘，对齐 agent.harness 87cc1fcac728 / 瞬断五键 9b8155dd0c64 /
        # gates 四键 0b71f3981bae 同款约定）——token_conserve_ratio 的 merged
        # 视图校验带 is not None 前置、max_same_cause_redispatches 无 merged
        # 视图分支，两键显式 null 此前穿透全部校验层落盘，静默清掉项目级既有
        # 值，且落盘 null 被 _managed_key_sources 判非法标回 user（来源徽标与
        # 文件内容矛盾）；直存与 sync 两路径同经本循环，一并收敛
        for _mk in _AGENTS_MERGE_KEYS:
            if _mk in patch["agents"] and patch["agents"][_mk] is not None:
                merged["agents"][_mk] = patch["agents"][_mk]
        # 规模预检/超时监督段整体替换（缺分支会静默丢弃保存，历史同坑）
        # code-review item 9d356e375409：两分支补 is not None 守卫（显式 null =
        # 未提交不落盘，对齐 _AGENTS_MERGE_KEYS 循环 98e14b733859 / 瞬断五键
        # 9b8155dd0c64 同款）——write_config 前置校验无这两键的段级校验、
        # merged 视图校验又带 is not None 前置跳过 None，三层全放行后直存
        # {"agents": {"scale_precheck": null}} 会以 null 覆盖项目级既有段
        if patch["agents"].get("scale_precheck") is not None:
            merged["agents"]["scale_precheck"] = copy.deepcopy(patch["agents"]["scale_precheck"])
        if patch["agents"].get("timeout_supervision") is not None:
            merged["agents"]["timeout_supervision"] = copy.deepcopy(
                patch["agents"]["timeout_supervision"]
            )
        # fix-provider-transient-backoff（D6）：瞬断治理五键合并分支（前置校验
        # 已拒绝非法值，此处只应用合法值；缺省透传由 get_transient_config 兜底）。
        # code-review item 9b8155dd0c64：五键加 is not None 守卫——直存
        # {"agents": {<瞬断键>: null}} 原样落盘以 null 形态写入项目级文件
        # （merged 视图校验对该五键带 is not None 前置、null 放行），对齐
        # gates 四键同款「显式 null = 未提交不落盘」约定；sync 路径另由
        # _SYNC_PAGE_APPLY_PREDICATES 的 agents 段对 null 报错拒绝。
        for _tk in _TRANSIENT_KEYS:
            if patch["agents"].get(_tk) is not None:
                merged["agents"][_tk] = patch["agents"][_tk]
        # fix-agent-lane-efficiency D1：子代理模型覆盖合并分支。
        # 非空字符串覆盖、空串显式写回空值（语义 = 清除覆盖、回落 provider
        # model，磁盘原值会被覆盖）——与 read_config 回显语义（空串 = 使用
        # provider model）一致：用户在 UI 保存空串意为"用 provider 默认值"，
        # 清空此前的覆盖。
        _sro = patch["agents"].get("subagent_model_override")
        if isinstance(_sro, str):
            merged["agents"]["subagent_model_override"] = _sro.strip()

    # add-harness-adapter-layer 6.3：agent.harness 合并分支（缺分支会静默丢弃
    # 保存——历史同坑）；前置校验已拒绝词表外非法值，此处只应用合法值。
    # code-review item 87cc1fcac728：显式 null 与「未提交」同义（前置校验对
    # None 放行），不落盘以免静默覆写存量词表值、读侧归一回缺省
    if isinstance(patch.get("agent"), dict) and patch["agent"].get("harness") is not None:
        if not isinstance(merged.get("agent"), dict):
            merged["agent"] = {}
        merged["agent"]["harness"] = patch["agent"]["harness"]

    if "gates" in patch and isinstance(patch["gates"], dict):
        # code-review item 0b71f3981bae：四键合并分支统一加 is not None 守卫——
        # 前置校验把 None 视为「未提交」放行，无守卫时直存 {"gates":
        # {"approve_mode": null}} 会以 null 形态写入项目级 config.yaml（sync
        # 路径已由 _SYNC_PAGE_APPLY_PREDICATES 对 null 报错拒绝，此处堵直存
        # 残余面）；显式 null 不落盘、读侧归一回缺省，对齐 agent.harness
        # 分支（item 87cc1fcac728）同款「显式 null = 未提交」约定。段入口
        # 条件同步改为「有非 null 键才建段」，避免全 null patch 留下空段。
        if any(
            patch["gates"].get(_gk) is not None
            for _gk in (
                "approve_mode",
                "promote_mode",
                "spec_review_mode",
                "start_after_scope",
            )
        ):
            if not isinstance(merged.get("gates"), dict):
                merged["gates"] = {}
        if patch["gates"].get("approve_mode") is not None:
            merged["gates"]["approve_mode"] = patch["gates"]["approve_mode"]
        # add-draft-promotion-gate 验证修复：缺合并分支导致设置页保存的
        # promote_mode 在 merge 阶段被静默丢弃（枚举合法性已由 write_config 前置校验把关）
        if patch["gates"].get("promote_mode") is not None:
            merged["gates"]["promote_mode"] = patch["gates"]["promote_mode"]
        # add-spec-review-gate：spec_review_mode 缺合并分支会被静默丢弃（同 promote_mode）
        if patch["gates"].get("spec_review_mode") is not None:
            merged["gates"]["spec_review_mode"] = patch["gates"]["spec_review_mode"]
        # add-start-after-scope-config：start_after_scope 缺合并分支会被静默丢弃
        # （同 promote_mode / spec_review_mode 历史同坑）
        if patch["gates"].get("start_after_scope") is not None:
            merged["gates"]["start_after_scope"] = patch["gates"]["start_after_scope"]

    # verify.*：static_scope 服务范围 / deps_mode 依赖供给模式
    # （非法值由 write_config 前置校验拒绝，此处只应用合法值）
    if "verify" in patch and isinstance(patch["verify"], dict):
        if not isinstance(merged.get("verify"), dict):
            merged["verify"] = {}
        # code-review item d8305136d3f6：两枚举词表改引 ConfigLoader.VALID_* 单源
        from core.config import ConfigLoader

        # code-review item 048bc106bd7f：嵌套三元拆成逐键显式 if（各引自己的
        # VALID_* 常量），对齐 gates 四键合并分支写法；语义与原循环等价
        if patch["verify"].get("static_scope") in ConfigLoader.VALID_STATIC_SCOPES:
            merged["verify"]["static_scope"] = patch["verify"]["static_scope"]
        if patch["verify"].get("deps_mode") in ConfigLoader.VALID_DEPS_MODES:
            merged["verify"]["deps_mode"] = patch["verify"]["deps_mode"]
        sr_patch = patch["verify"].get("serving_reclaim")
        if isinstance(sr_patch, dict) and isinstance(sr_patch.get("enabled"), bool):
            # code-review item 64d1f6384cae：存量 verify.serving_reclaim 被手工
            # 写成非 dict 真值（如 true）时 setdefault 返回该标量而非新建字典，
            # 随后下标赋值抛 TypeError 沿保存接口穿透成 500（_validate_merged_view
            # 的存量非法段守卫在合并之后才跑拦不到）——非 dict 段整体替换为空
            # dict 再写 enabled（对齐 agents 段合并分支「非 dict 重置为 {}」
            # 同款），patch 显式提交合法段即覆盖脏段。上方分支已保证
            # merged["verify"] 为 dict，可直接下标访问
            if not isinstance(merged["verify"].get("serving_reclaim"), dict):
                merged["verify"]["serving_reclaim"] = {}
            merged["verify"]["serving_reclaim"]["enabled"] = sr_patch["enabled"]
        # add-planner-efficiency（planner-generation-throttle 2.3）：
        # planner 生成节流上限——非负整数（0=不节流），非法值静默忽略。
        pmc = patch["verify"].get("planner_max_concurrent")
        if isinstance(pmc, int) and not isinstance(pmc, bool) and pmc >= 0:
            merged["verify"]["planner_max_concurrent"] = pmc
        # add-impl-code-review-gate：严格 bool 才合并（前置校验已拒绝非法值，
        # 此处只应用合法值；缺省不写入——与 planner_max_concurrent 同款）
        if isinstance(patch["verify"].get("impl_code_review"), bool):
            merged["verify"]["impl_code_review"] = patch["verify"]["impl_code_review"]
        # add-impl-code-review-tuning：三运行参数合并（正整数/枚举才合并，
        # 缺失不填充、非法值由前置校验拒绝；与 impl_code_review 同款
        # 「界面可填、保存不静默丢弃」对称——漏 merge 分支即保存被吞）
        _ict = patch["verify"].get("impl_code_review_timeout_sec")
        if isinstance(_ict, int) and not isinstance(_ict, bool) and _ict > 0:
            merged["verify"]["impl_code_review_timeout_sec"] = _ict
        _icc = patch["verify"].get("impl_code_review_concurrency")
        if isinstance(_icc, int) and not isinstance(_icc, bool) and _icc > 0:
            merged["verify"]["impl_code_review_concurrency"] = _icc
        # add-code-review-concurrency-and-429-resilience：全仓审查并发合并
        # （正整数才合并，缺失不填充、非法值由前置校验拒绝；同款「界面可填、
        # 保存不静默丢弃」对称——漏 merge 分支即保存被吞）
        _rcc = patch["verify"].get("repo_code_review_concurrency")
        if isinstance(_rcc, int) and not isinstance(_rcc, bool) and _rcc > 0:
            merged["verify"]["repo_code_review_concurrency"] = _rcc
        _ice = patch["verify"].get("impl_code_review_effort")
        if _ice in ("low", "medium", "high"):
            merged["verify"]["impl_code_review_effort"] = _ice
        # add-impl-ocr-parallel-lane：join 双档模式合并（白名单枚举才合并，
        # 缺失不填充、非法值由前置校验拒绝；与 effort 同款「界面可填、保存
        # 不静默丢弃」对称）
        _icm = patch["verify"].get("impl_code_review_mode")
        if _icm in ("gate", "advisory"):
            merged["verify"]["impl_code_review_mode"] = _icm
        # ocr 审查 finding#1：车道级硬超时合并（正整数才合并，同款对称）
        _icl = patch["verify"].get("impl_code_review_lane_timeout_sec")
        if isinstance(_icl, int) and not isinstance(_icl, bool) and _icl > 0:
            merged["verify"]["impl_code_review_lane_timeout_sec"] = _icl
        # fix-agent-lane-efficiency D3：上下文经济性告警阈值合并（非负整数才合并，
        # 缺省 200000 由缺省段兜底；0 = 关闭告警）
        _cct = patch["verify"].get("context_cost_per_turn_threshold")
        if isinstance(_cct, int) and not isinstance(_cct, bool) and _cct >= 0:
            merged["verify"]["context_cost_per_turn_threshold"] = _cct
    # add-spec-archive D5：archive.auto_threshold（非负整数，0=禁用，非法值静默忽略）
    if "archive" in patch and isinstance(patch["archive"], dict):
        at = patch["archive"].get("auto_threshold")
        # code-review item 57914bc4b28c：排除 bool（True 是 int 子类且 True >= 0
        # 成立），与 verify 数值键合并分支防御口径对齐
        if isinstance(at, int) and not isinstance(at, bool) and at >= 0:
            if not isinstance(merged.get("archive"), dict):
                merged["archive"] = {}
            merged["archive"]["auto_threshold"] = at
    # add-knowledge-atlas：knowledge.enabled（bool 总开关；非 bool 由 write_config
    # 前置校验拒绝，合并分支只应用合法形态——缺分支会被静默丢弃，历史同坑）；
    # add-knowledge-atlas-maintenance：维护车道键（audit_enabled）同型合并——
    # 设置页「杂项」页签提交它，缺分支同样静默丢弃（历史同坑）
    if "knowledge" in patch and isinstance(patch["knowledge"], dict):
        _km = patch["knowledge"]
        for _kkey in ("enabled", "audit_enabled"):
            _kv = _km.get(_kkey)
            if isinstance(_kv, bool):
                if not isinstance(merged.get("knowledge"), dict):
                    merged["knowledge"] = {}
                merged["knowledge"][_kkey] = _kv
    # add-daily-self-review：admin.self_review 三键（enabled/read_todo 布尔、
    # run_at 合法 HH:MM；非法 run_at 由 write_config 前置校验拒绝，此处只应用合法值）
    # code-review item ee438fce8cd3：非标准嵌套形态 {"admin": {"self_review":
    # {...}}}（HTTP PATCH body 直通 write_config 的调用方）此前无任何合并分支
    # 命中——标量白名单与 code_review / code_review_fix 两个嵌套子段分支均
    # 跳过该值，write_config 返回 ok:true 而配置未落盘（D7 同款假成功）。
    # 嵌套形态归一到本分支同一合并体（顶层键优先、守卫逻辑单源，避免双份
    # 漂移——5607e1eab677 先例）。
    _self_review_patch = patch.get("self_review")
    if not isinstance(_self_review_patch, dict) and isinstance(patch.get("admin"), dict):
        _self_review_patch = patch["admin"].get("self_review")
    if isinstance(_self_review_patch, dict):
        if not isinstance(merged.get("admin"), dict):
            merged["admin"] = {}
        existing_sr = merged["admin"].get("self_review")
        sr = dict(existing_sr) if isinstance(existing_sr, dict) else {}
        _sr_applied = False
        for field in ("enabled", "read_todo"):
            if field in _self_review_patch and isinstance(_self_review_patch[field], bool):
                sr[field] = _self_review_patch[field]
                _sr_applied = True
        run_at = _self_review_patch.get("run_at")
        from core.config import ConfigLoader as _CL

        if _CL.is_valid_hhmm(run_at):
            sr["run_at"] = run_at
            _sr_applied = True
        # 零子键命中不落空段（code-review item 4cdab7c197f1）：此前无条件回写
        # 合并体，非法/未知子键全被丢弃时把空 {} 段落盘——_managed_key_sources
        # 按 isinstance dict 存在性把该空段标为 project，设置页来源徽标与回显
        # 缺省值矛盾。仅合法子键命中才写；存量已是 dict 时 merged 深拷贝已含
        # 该段，无需回写。
        if _sr_applied:
            merged["admin"]["self_review"] = sr
    # add-code-review-agent-and-quality-tab：admin.code_review 受管子段（enabled
    # 严格 bool、max_files 正整数；非法值由 write_config 前置校验拒绝，此处只
    # 应用合法值——对齐 self_review 合并语义）。code-review item baa0aad69634：
    # 逐键守卫委托 _apply_guarded_subkeys，谓词表单源取 _SYNC_DICT_SUBKEY_APPLY
    # [("admin", "code_review")]，顶层与下方嵌套 sync 两路共用同一份口径，
    # 新增子键只改表不再双处同步（双份漂移实证见 5607e1eab677）。
    # 键源：scope=add-code-review-scope-config；stall_alert_minutes=
    # add-code-review-sharded-out 3.2（bool 是 int 子类显式排除）；run_at=
    # add-code-review-run-at 4.1（is_valid_hhmm 对 None/非串均 False）
    if "code_review" in patch and isinstance(patch["code_review"], dict):
        if not isinstance(merged.get("admin"), dict):
            merged["admin"] = {}
        merged["admin"]["code_review"] = _apply_guarded_subkeys(
            patch["code_review"],
            merged["admin"].get("code_review"),
            _SYNC_DICT_SUBKEY_APPLY[("admin", "code_review")],
        )
    # add-code-review-auto-fix：admin.code_review_fix 受管子段（enabled 严格
    # bool、batch_size 正整数；非法值由 write_config 前置校验拒绝，此处只应用
    # 合法值——对齐 code_review 合并语义）。code-review item 8973aa7c125f：
    # 逐键守卫委托 _apply_guarded_subkeys，谓词表单源取
    # _SYNC_DICT_SUBKEY_APPLY[("admin", "code_review_fix")]，顶层与下方嵌套
    # sync 两路共用同一份口径，新增子键只改表不再双处同步（双份漂移实证见
    # 5607e1eab677、63cd90ee7a6d）。
    if "code_review_fix" in patch and isinstance(patch["code_review_fix"], dict):
        if not isinstance(merged.get("admin"), dict):
            merged["admin"] = {}
        merged["admin"]["code_review_fix"] = _apply_guarded_subkeys(
            patch["code_review_fix"],
            merged["admin"].get("code_review_fix"),
            _SYNC_DICT_SUBKEY_APPLY[("admin", "code_review_fix")],
        )
    # add-test-regression-tab：admin.regression 键（enabled 严格 bool；非法值
    # 由 write_config 前置校验拒绝，此处只应用合法值——对齐 code_review 合并
    # 语义；未知 admin 键由 _managed_admin_keys 白名单狭窄回显，读不懂写入值，
    # 故本键 MUST 走本合并路径而非依赖 admin 段透传）
    # code-review item ee438fce8cd3：嵌套形态 {"admin": {"regression": {...}}}
    # 同款归一（此前无分支命中、ok:true 但未落盘），与顶层共用同一合并体
    # （顶层键优先）。
    _regression_patch = patch.get("regression")
    if not isinstance(_regression_patch, dict) and isinstance(patch.get("admin"), dict):
        _regression_patch = patch["admin"].get("regression")
    if isinstance(_regression_patch, dict):
        if not isinstance(merged.get("admin"), dict):
            merged["admin"] = {}
        existing_reg = merged["admin"].get("regression")
        # 零子键命中不落空段（code-review item 4cdab7c197f1，与 self_review
        # 分支同款）：enabled 非 bool 被丢弃时不再把空 {} 段落盘；存量已是
        # dict 时 merged 深拷贝已含该段，无需回写。
        if isinstance(_regression_patch.get("enabled"), bool):
            reg = dict(existing_reg) if isinstance(existing_reg, dict) else {}
            reg["enabled"] = _regression_patch["enabled"]
            merged["admin"]["regression"] = reg
    # add-settings-system-tab：admin.* 受管键合并（只动受管键，保留未知键）
    if "admin" in patch and isinstance(patch["admin"], dict):
        if not isinstance(merged.get("admin"), dict):
            merged["admin"] = {}
        for ak in (
            "enabled",
            "interval_minutes",
            "escalation_cooldown_minutes",
            "merge_breaker_threshold",
            "shutdown_drain_seconds",
            "bug_repair_mode",
            "stuck_silence_minutes",
            # add-alert-self-heal-marking 5.2：自愈安静窗口合并分支（缺此步
            # 「界面可填、保存被静默吞掉」——本函数 docstring 的同款事故）
            "self_heal_quiet_minutes",
            # consolidate-alerts-to-ops-page：叙事三键合并分支已随生成链退役
            # 移除
        ):
            if ak in patch["admin"] and patch["admin"][ak] is not None:
                merged["admin"][ak] = patch["admin"][ak]
        # code-review item 46a887dedf6a：「同步用户级设置」把 quality 页白名单里
        # 的 admin.code_review 段以 {"admin": {"code_review": {...}}} 形态的 patch
        # 送入本分支——不在此显式合并子段，该值会被上面的标量白名单静默丢弃
        # （与下方 code_review_fix 同款坑）。item baa0aad69634：与顶层分支共用
        # _apply_guarded_subkeys 及同一谓词表，合并口径单源。
        cr_sync = patch["admin"].get("code_review")
        if isinstance(cr_sync, dict):
            merged["admin"]["code_review"] = _apply_guarded_subkeys(
                cr_sync,
                merged["admin"].get("code_review"),
                _SYNC_DICT_SUBKEY_APPLY[("admin", "code_review")],
            )
        # add-code-review-auto-fix：「同步用户级设置」按 _SYNC_PAGE_KEYS 构造
        # {"admin": {"code_review_fix": {...}}} 形态的 patch 进入本分支（顶层
        # code_review_fix 键只有设置页保存路径走）——不在此显式合并子段，该值
        # 会被上面的标量白名单静默丢弃，sync 返回 ok 但项目配置未落盘（ocr
        # 审查实证，正是上方 regression 注释点名的「缺分支静默丢弃保存」坑）。
        # code-review item 8973aa7c125f：本分支曾与顶层 code_review_fix 分支
        # 双份内联且已实际漂移两次（5607e1eab677 缺 targeted_retry_max、
        # 63cd90ee7a6d 缺 severity 门限三键），现与上方 code_review 同款委托
        # _apply_guarded_subkeys 及 _SYNC_DICT_SUBKEY_APPLY[("admin",
        # "code_review_fix")] 谓词表单源（synced 回执裁剪同表单源）。
        crf_sync = patch["admin"].get("code_review_fix")
        if isinstance(crf_sync, dict):
            merged["admin"]["code_review_fix"] = _apply_guarded_subkeys(
                crf_sync,
                merged["admin"].get("code_review_fix"),
                _SYNC_DICT_SUBKEY_APPLY[("admin", "code_review_fix")],
            )
    # description 分支：patch 顶层 description（str）写入 merged["project"]["description"]
    # （非 str 非 None 由 write_config 前置校验拒绝，此处只应用合法值）
    if "description" in patch and isinstance(patch["description"], str):
        if not isinstance(merged.get("project"), dict):
            merged["project"] = {}
        merged["project"]["description"] = patch["description"]
    # description_en 分支（project-description-bilingual）：英文简介与 description
    # 同口径独立写入 merged["project"]["description_en"]——两键互不联动，patch 只
    # 携带其一时不触碰另一键
    if "description_en" in patch and isinstance(patch["description_en"], str):
        if not isinstance(merged.get("project"), dict):
            merged["project"] = {}
        merged["project"]["description_en"] = patch["description_en"]
    # add-spec-hooks：hooks 段整体替换（patch 中存在即替换，不存在则保留原段）
    if "hooks" in patch:
        merged["hooks"] = copy.deepcopy(patch["hooks"])
    # add-stale-code-selfheal：stale_code_selfheal 节两键合并（前置校验已拒绝
    # 非法值，此处只应用合法值；缺省透传由 get_stale_code_selfheal_config 兜底）。
    # code-review item 87cc1fcac728：两键显式 null 与「未提交」同义（前置校验
    # 对 None 放行），不落盘以免读侧归一回缺省静默翻转存量值
    if "stale_code_selfheal" in patch and isinstance(patch["stale_code_selfheal"], dict):
        if not isinstance(merged.get("stale_code_selfheal"), dict):
            merged["stale_code_selfheal"] = {}
        scs = patch["stale_code_selfheal"]
        if scs.get("enabled") is not None:
            merged["stale_code_selfheal"]["enabled"] = scs["enabled"]
        if scs.get("idle_confirm_seconds") is not None:
            merged["stale_code_selfheal"]["idle_confirm_seconds"] = scs["idle_confirm_seconds"]
    # add-arbiter-lane：arbiter 节六键合并（前置校验已拒绝非法值，此处只
    # 应用合法值；缺省透传由 get_arbiter_config 兜底）。显式 null 与「未提交」
    # 同义（前置校验对 None 放行），不落盘以免读侧归一回缺省静默翻转存量值
    # （code-review item 87cc1fcac728 同款）
    if "arbiter" in patch and isinstance(patch["arbiter"], dict):
        if not isinstance(merged.get("arbiter"), dict):
            merged["arbiter"] = {}
        arb_p = patch["arbiter"]
        if arb_p.get("enabled") is not None:
            merged["arbiter"]["enabled"] = arb_p["enabled"]
        for _akey in _ARBITER_INT_KEYS:
            if arb_p.get(_akey) is not None:
                merged["arbiter"][_akey] = arb_p[_akey]
    # add-escalation-chain-admin-arbiter 5.3：chain 节四键合并（前置校验已拒绝
    # 非法值，此处只应用合法值；缺省透传由 get_chain_config 兜底）。显式 null
    # 与「未提交」同义（前置校验对 None 放行），不落盘以免读侧归一回缺省静默
    # 翻转存量值（code-review item 87cc1fcac728 同款）。blacklist 空列表是有意
    # 显式值（清空黑名单），须穿透落盘——None 守卫只挡「未提交」
    if "chain" in patch and isinstance(patch["chain"], dict):
        if not isinstance(merged.get("chain"), dict):
            merged["chain"] = {}
        ch_p = patch["chain"]
        for _ckey in _CHAIN_INT_KEYS:
            if ch_p.get(_ckey) is not None:
                merged["chain"][_ckey] = ch_p[_ckey]
        if ch_p.get("blacklist") is not None:
            merged["chain"]["blacklist"] = list(ch_p["blacklist"])
    # add-framework-self-evolution：self_evolution 三键合并（项目级被拒，此处仅用户级）
    if "self_evolution" in patch and isinstance(patch["self_evolution"], dict):
        if not isinstance(merged.get("self_evolution"), dict):
            merged["self_evolution"] = {}
        se_p = patch["self_evolution"]
        # auto_accept / max_items_per_run：显式 null 与「未提交」同义（前置校验
        # 对 None 放行），不落盘以免读侧归一回缺省静默翻转存量值
        # （code-review item 87cc1fcac728）
        if se_p.get("auto_accept") is not None:
            merged["self_evolution"]["auto_accept"] = se_p["auto_accept"]
        if se_p.get("max_items_per_run") is not None:
            merged["self_evolution"]["max_items_per_run"] = se_p["max_items_per_run"]
        # spec_run_at 豁免：显式 null 写回 null 是有意设计（取消定时、回到立即
        # 执行），不受上述 None 守卫约束
        if "spec_run_at" in se_p:
            # null 显式写回 null（= 取消定时，回到立即执行）：不能因「假值不可写」
            # 而保留旧时刻，否则 UI 上关不掉定时
            merged["self_evolution"]["spec_run_at"] = se_p["spec_run_at"]
    # evo-merge-back-wip-artifact-scope / fix-artifact-paths-hardcoded-default：
    # worktree 段列表形态原样透传（非法值 write_config 拒绝）；has_build_artifacts
    # 布尔形态合并（False/True 显式写回，缺省 None 不覆盖旧值）。
    if "worktree" in patch and isinstance(patch["worktree"], dict):
        if not isinstance(merged.get("worktree"), dict):
            merged["worktree"] = {}
        _bap = patch["worktree"].get("build_artifact_paths")
        if isinstance(_bap, list):
            merged["worktree"]["build_artifact_paths"] = list(_bap)
        _hba = patch["worktree"].get("has_build_artifacts")
        if isinstance(_hba, bool):
            merged["worktree"]["has_build_artifacts"] = _hba
        elif "has_build_artifacts" in patch["worktree"] and _hba is None:
            # 显式 null = 撤销裁决（code-review item 22ec00069cd7）：写入 None 使
            # 「未配置」态真正生效，而非保留旧布尔让单选框弹回。写路径的
            # has_build_artifacts 缺省本就是 None（见 _defaults），语义自洽。
            merged["worktree"]["has_build_artifacts"] = None
        # add-merged-branch-gc：branch_gc 两键合并（前置校验已拒绝非法值，此处
        # 只应用合法值；缺省透传由 get_branch_gc_config 兜底）。缺合并分支会被
        # 静默丢弃——「界面可填、保存被静默吞掉」历史同坑，两键须对称登记。
        _bgc = patch["worktree"].get("branch_gc")
        if isinstance(_bgc, dict):
            if not isinstance(merged["worktree"].get("branch_gc"), dict):
                merged["worktree"]["branch_gc"] = {}
            if isinstance(_bgc.get("enabled"), bool):
                merged["worktree"]["branch_gc"]["enabled"] = _bgc["enabled"]
            _bgc_rd = _bgc.get("retention_days")
            if (
                isinstance(_bgc_rd, int)
                and not isinstance(_bgc_rd, bool)
                and _bgc_rd >= 1
            ):
                merged["worktree"]["branch_gc"]["retention_days"] = _bgc_rd
    return merged

# config 写路径进程内串行锁（code-review item 39d2fda48088）：write_config 的
# 「读 raw → 合并受管键 → 原子替换」是读-改-写序列，os.replace 只保证单次写
# 不损坏、不保证序列原子性——ThreadingHTTPServer 并发线程各自基于旧 raw 合并
# 时，后落盘者会用不含对方改动的 merged 整体覆盖文件，先写方的受管键被静默
# 回滚。user/project 两作用域共用一把锁（写路径低频，无需按路径分锁）；
# 跨进程并发不在本锁覆盖范围（如需可叠加 flock），当前 dashboard HTTP 线程与
# daemon 裁决回写（admin_actions）同进程。
_CONFIG_WRITE_LOCK = threading.Lock()


def write_config(scope_root, config_patch: dict, scope: str = "project") -> dict:
    """把受管配置段写回作用域文件（原子写、保留非受管键）。

    写入前使用 ConfigLoader 做受管字段局部校验，校验失败返回错误且不写盘。

    Args:
        scope_root: 项目根路径（scope="project" 时使用；scope="user" 忽略）
        config_patch: 受管键 patch dict——受管键集的权威来源是 _SOURCE_KEYS 与
            _SYNC_PAGE_KEYS（见各自注释锚点），经 _deep_merge_managed 显式
            合并分支白名单写回，覆盖范围以这两处单源为准，不在本行枚举
            （枚举会随受管键扩充过时，误导维护者低估写入面）
        scope: "user" 写 ~/.fenix/config.yaml（自动建目录）；"project" 写项目文件

    Returns: {"ok": bool, "error": str|null, "scope": "user"|"project", "path": str}
    """
    # 读-改-写全程持锁（code-review item 39d2fda48088）：临界区含前置校验
    # （校验只依赖 patch 不依赖 raw，在锁内仅略微拉长持锁时间，写路径低频
    # 可接受），保证并发保存不互覆盖。
    with _CONFIG_WRITE_LOCK:
        return _write_config_locked(scope_root, config_patch, scope)


def _write_config_locked(scope_root, config_patch: dict, scope: str = "project") -> dict:
    """write_config 实现（MUST NOT 直接调用：调用方须已持 _CONFIG_WRITE_LOCK）。"""
    from core.config import ConfigLoader

    import core.dashboard.data as _facade

    if scope == "user":
        config_path = _facade.USER_CONFIG_PATH
    else:
        config_path = Path(scope_root) / ".fenix" / "config.yaml"
    fail = lambda err: {"ok": False, "error": err, "scope": scope, "path": str(config_path)}

    # 1. 读取现有配置（若不存在则为空 dict，写入时创建）——读取与顶层守卫
    # 收编 _read_yaml_dict 单源（code-review item 4debddf906e7；2108d49c5ea8
    # 顶层非 dict 拒绝语义不变：合并受管键后整文件覆盖写回前先拦截，不再
    # 无提示销毁存量内容）
    raw, read_err = _read_yaml_dict(config_path)
    if read_err is not None:
        return fail(read_err)

    # 非 dict 的 agents patch 直接拒绝（对齐 self_evolution 同款「must be an
    # object」；非 dict 在下方守卫与 _deep_merge_managed 中均被跳过，若放行到
    # 末尾 _model_patch 提取会对 str/list 调 .get 抛 AttributeError 成 500）
    if "agents" in config_patch and not isinstance(config_patch["agents"], dict):
        return fail(f"agents must be an object: {config_patch['agents']!r}")

    # 非 dict 的 agents.models patch 直接拒绝（同上款「must be an object」口径：
    # 非 dict models 会被 _deep_merge_managed 原样拷入 merged——truthy 非 dict
    # 在末尾 _model_patch.items() 抛 AttributeError 成 500，falsy 非 dict 则
    # 绕过全部校验被静默落盘，违反 D7「非法值直接拒绝」契约）
    if (
        isinstance(config_patch.get("agents"), dict)
        and "models" in config_patch["agents"]
        and not isinstance(config_patch["agents"]["models"], dict)
    ):
        return fail(f"agents.models must be an object: {config_patch['agents']['models']!r}")

    # improve-failover-model-mapping-ui D4/D5：编辑器行列表序列化为 canonical 形态
    # （str/list|对象）供校验；role-level model 空值不写入（避免空串覆盖已有缺省）
    if isinstance(config_patch.get("agents"), dict) and isinstance(
        config_patch["agents"].get("models"), dict
    ):
        config_patch = dict(config_patch)  # shallow copy, 不改入参
        config_patch["agents"] = dict(config_patch["agents"])
        config_patch["agents"]["models"] = ConfigLoader.serialize_models_patch(
            config_patch["agents"]["models"]
        )

    # D5：agents.max_same_cause_redispatches 前置校验（正整数 1-100，非法拒绝 400）
    if isinstance(config_patch.get("agents"), dict):
        _msc = config_patch["agents"].get("max_same_cause_redispatches")
        if _msc is not None and (
            isinstance(_msc, bool) or not isinstance(_msc, int) or _msc < 1 or _msc > 100
        ):
            return fail(
                f"agents.max_same_cause_redispatches must be a positive integer "
                f"in [1, 100]: {_msc!r}"
            )

    # code-review item 1b1ed55c771c：agents.token_budget_millions 前置校验
    # （非负数 int/float，排除 bool——bool 是 int 子类；0=关闭是合法语义，
    # 其余任意类型一律拒绝不落盘，同 D7「非法值直接拒绝」契约）
    if isinstance(config_patch.get("agents"), dict):
        _tbm = config_patch["agents"].get("token_budget_millions")
        # code-review item 1912ddad3b4f：非有限浮点（Infinity/NaN）一并拒绝，
        # 口径同 _validate_provider_billing 的 isfinite（core/config.py，isfinite
        # 仅对 float 调用以免超长 int 转 float 抛 OverflowError）——放行则
        # yaml 落盘 .inf，read_config 回显经 _json(allow_nan=False) 序列化使
        # 该作用域设置读接口持续 500
        if _tbm is not None and (
            isinstance(_tbm, bool)
            or not isinstance(_tbm, (int, float))
            or (isinstance(_tbm, float) and not math.isfinite(_tbm))
            or _tbm < 0
        ):
            return fail(
                f"agents.token_budget_millions must be a non-negative number "
                f"(0=关闭): {_tbm!r}"
            )

    # add-token-budget-escalation-tiers 3.4：agents.token_conserve_ratio 前置
    # 校验（浮点 (0,1]，排除 bool——bool 是 int 子类；缺省关闭 = 未提交 None
    # 放行，其余任意类型/越界值一律拒绝不落盘，同 token_budget_millions 校验范式）
    if isinstance(config_patch.get("agents"), dict):
        _tcr = config_patch["agents"].get("token_conserve_ratio")
        # code-review item 44501f66912b：int 不转 float 直接比较——超长 int
        # （10**400，JSON/YAML 均可产生）经 float() 抛 OverflowError（非
        # ValueError 子类，本前置段不在任何 try 内直接穿透 500）；口径同
        # token_budget_millions 仅对 float 调 isfinite（int 恒不转 float）。
        # isinstance 已保证 int|float，去 float() 后比较语义逐值等价
        # （int (0,1] 恰为 1；inf/nan 比较恒 False 照旧拒绝）
        if _tcr is not None and (
            isinstance(_tcr, bool)
            or not isinstance(_tcr, (int, float))
            or not (0 < _tcr <= 1)
        ):
            return fail(
                f"agents.token_conserve_ratio must be a float in (0, 1]: {_tcr!r}"
            )

    # code-review item 379475db5d40：agents.subagent_model_override 前置校验
    # （仅 str，None 沿用本文件「视为未提交」口径放行）——合并分支以
    # isinstance str 为前置对非 str 静默跳过、merged 视图校验只看被跳过后仍
    # 合法的存量值，缺此校验时 write_config 仍返回 ok:true 而提交被无声丢弃
    # （D7 同款缺口；与下方 merged 视图校验同口径）
    if isinstance(config_patch.get("agents"), dict):
        _sro_patch = config_patch["agents"].get("subagent_model_override")
        if _sro_patch is not None and not isinstance(_sro_patch, str):
            return fail(
                f"agents.subagent_model_override must be a string "
                f"(model name or empty): {_sro_patch!r}"
            )

    # add-daily-self-review：前端提交的 self_review patch 后端校验（非法直接拒绝，
    # 不静默忽略——spec「非法输入（如 25:00）被前端与后端双重校验拒绝」）。
    if isinstance(config_patch.get("self_review"), dict):
        sr_patch = config_patch["self_review"]
        for field in ("enabled", "read_todo"):
            if (
                field in sr_patch
                and sr_patch[field] is not None
                and not isinstance(sr_patch[field], bool)
            ):
                return fail(f"admin.self_review.{field} must be a boolean: {sr_patch[field]}")
        if "run_at" in sr_patch and sr_patch["run_at"] is not None:
            if not ConfigLoader.is_valid_hhmm(sr_patch["run_at"]):
                return fail(
                    f"admin.self_review.run_at must be HH:MM (00:00-23:59): {sr_patch['run_at']}"
                )

    # add-code-review-agent-and-quality-tab：前端提交的 code_review patch 后端
    # 校验（非法直接拒绝，不静默忽略——同 self_review 模式）。
    # code-review item e717a52cd82e：嵌套 admin.code_review（「同步用户级设置」
    # 经 _SYNC_PAGE_KEYS 构造）与下方 code_review_fix 同款两路同口径——合并分支
    # 对内层脏值是静默跳过语义，缺此校验时 write_config 返回 ok、键照常计入
    # synced 回执（synced 与实际落盘不一致的假成功，且项目级被写入空段）。
    _cr_patches = []
    if isinstance(config_patch.get("code_review"), dict):
        _cr_patches.append(config_patch["code_review"])
    if isinstance(config_patch.get("admin"), dict) and isinstance(
        config_patch["admin"].get("code_review"), dict
    ):
        _cr_patches.append(config_patch["admin"]["code_review"])
    for cr_patch in _cr_patches:
        if (
            "enabled" in cr_patch
            and cr_patch["enabled"] is not None
            and not isinstance(cr_patch["enabled"], bool)
        ):
            return fail(f"admin.code_review.enabled must be a boolean: {cr_patch['enabled']}")
        if "max_files" in cr_patch and cr_patch["max_files"] is not None:
            mf = cr_patch["max_files"]
            if isinstance(mf, bool) or not isinstance(mf, int) or mf <= 0:
                return fail(
                    f"admin.code_review.max_files must be a positive integer: {mf!r}"
                )
        # add-code-review-scope-config：scope 枚举校验（非法直接拒绝不落盘，
        # 对齐 max_files 同款「非 None 且非法 → fail」；合法值 window | full）
        if "scope" in cr_patch and cr_patch["scope"] is not None:
            if cr_patch["scope"] not in ("window", "full"):
                return fail(
                    f"admin.code_review.scope must be 'window' or 'full': "
                    f"{cr_patch['scope']!r}"
                )
        # narrow-review-fix-loop：ledger_admission 枚举校验（同 scope 款：
        # 非 None 且非法 → fail 拒绝，合法值 defect | all，文案口径对齐）
        if "ledger_admission" in cr_patch and cr_patch["ledger_admission"] is not None:
            if cr_patch["ledger_admission"] not in ("defect", "all"):
                return fail(
                    f"admin.code_review.ledger_admission must be 'defect' or 'all': "
                    f"{cr_patch['ledger_admission']!r}"
                )
        # add-code-review-sharded-out 3.2：停滞告警阈值前置校验（正整数，非法
        # 直接拒绝不落盘——对齐 max_files 同款；bool 是 int 子类显式排除）
        if "stall_alert_minutes" in cr_patch and cr_patch["stall_alert_minutes"] is not None:
            sam = cr_patch["stall_alert_minutes"]
            if not isinstance(sam, int) or isinstance(sam, bool) or sam <= 0:
                return fail(
                    f"admin.code_review.stall_alert_minutes must be a positive "
                    f"integer: {sam!r}"
                )
        # add-code-review-run-at 4.1：触发时点前置校验（合法 HH:MM，非法直接
        # 拒绝不落盘——对齐 self_review.run_at 同款「非 None 且非法 → fail」）
        if "run_at" in cr_patch and cr_patch["run_at"] is not None:
            if not ConfigLoader.is_valid_hhmm(cr_patch["run_at"]):
                return fail(
                    f"admin.code_review.run_at must be HH:MM (00:00-23:59): "
                    f"{cr_patch['run_at']!r}"
                )
        # add-review-full-cadence 3.1：全仓兜底周期前置校验（非负整数且非
        # bool——正整数天数或 0=关闭均合法，负数/非整数/bool 拒绝不落盘，
        # 对齐 max_files 同款「非 None 且非法 → fail」）
        if "full_every_days" in cr_patch and cr_patch["full_every_days"] is not None:
            fed = cr_patch["full_every_days"]
            if isinstance(fed, bool) or not isinstance(fed, int) or fed < 0:
                return fail(
                    f"admin.code_review.full_every_days must be a "
                    f"non-negative integer: {fed!r}"
                )

    # add-code-review-auto-fix：前端提交的 code_review_fix patch 后端校验
    # （enabled 严格 bool、batch_size 正整数；非法直接拒绝不落盘、不半写）。
    # 顶层 code_review_fix（设置页保存）与嵌套 admin.code_review_fix
    # （「同步用户级设置」经 _SYNC_PAGE_KEYS 构造）两条路径同口径校验。
    _crf_patches = []
    if isinstance(config_patch.get("code_review_fix"), dict):
        _crf_patches.append(config_patch["code_review_fix"])
    if isinstance(config_patch.get("admin"), dict) and isinstance(
        config_patch["admin"].get("code_review_fix"), dict
    ):
        _crf_patches.append(config_patch["admin"]["code_review_fix"])
    for crf_patch in _crf_patches:
        if (
            "enabled" in crf_patch
            and crf_patch["enabled"] is not None
            and not isinstance(crf_patch["enabled"], bool)
        ):
            return fail(
                f"admin.code_review_fix.enabled must be a boolean: {crf_patch['enabled']}"
            )
        if "batch_size" in crf_patch and crf_patch["batch_size"] is not None:
            bs = crf_patch["batch_size"]
            if isinstance(bs, bool) or not isinstance(bs, int) or bs <= 0:
                return fail(
                    f"admin.code_review_fix.batch_size must be a positive integer: {bs!r}"
                )
        if (
            "targeted_retry_max" in crf_patch
            and crf_patch["targeted_retry_max"] is not None
        ):
            trm = crf_patch["targeted_retry_max"]
            if isinstance(trm, bool) or not isinstance(trm, int) or not 1 <= trm <= 5:
                return fail(
                    "admin.code_review_fix.targeted_retry_max must be an integer "
                    f"in [1, 5]: {trm!r}"
                )
        # add-codefix-affinity-batching 4.3：定向回归开关严格 bool（非法直接
        # 拒绝不落盘——同 enabled 同款契约）
        if (
            "targeted_regression" in crf_patch
            and crf_patch["targeted_regression"] is not None
            and not isinstance(crf_patch["targeted_regression"], bool)
        ):
            return fail(
                "admin.code_review_fix.targeted_regression must be a boolean: "
                f"{crf_patch['targeted_regression']!r}"
            )
        # evo-add-codefix-severity-batch-gate：severity 门限词表白名单（非法
        # 直接拒绝不落盘——与 ConfigLoader 读取器回退口径一致但写侧更严：
        # 界面可填值全部合法，脏值只可能来自手工编辑）
        if (
            "min_immediate_severity" in crf_patch
            and crf_patch["min_immediate_severity"] is not None
        ):
            mis = crf_patch["min_immediate_severity"]
            if mis not in ("critical", "major", "minor", "info"):
                return fail(
                    "admin.code_review_fix.min_immediate_severity must be one of "
                    f"critical/major/minor/info: {mis!r}"
                )
        if (
            "minor_batch_cadence" in crf_patch
            and crf_patch["minor_batch_cadence"] is not None
        ):
            mbc = crf_patch["minor_batch_cadence"]
            if isinstance(mbc, bool) or not isinstance(mbc, int) or mbc <= 0:
                return fail(
                    "admin.code_review_fix.minor_batch_cadence must be a positive "
                    f"integer: {mbc!r}"
                )
        # 2026-10-11：severity-batch-gate 总开关严格 bool（非法直接拒绝不落盘
        #——同 enabled/targeted_regression 同款契约）
        if (
            "severity_batch_gate_enabled" in crf_patch
            and crf_patch["severity_batch_gate_enabled"] is not None
            and not isinstance(crf_patch["severity_batch_gate_enabled"], bool)
        ):
            return fail(
                "admin.code_review_fix.severity_batch_gate_enabled must be a "
                f"boolean: {crf_patch['severity_batch_gate_enabled']!r}"
            )

    # add-test-regression-tab：前端提交的 regression patch 后端校验（enabled
    # 严格 bool，非法直接拒绝、不静默忽略——同 code_review 模式）
    if isinstance(config_patch.get("regression"), dict):
        reg_patch = config_patch["regression"]
        if (
            "enabled" in reg_patch
            and reg_patch["enabled"] is not None
            and not isinstance(reg_patch["enabled"], bool)
        ):
            return fail(f"admin.regression.enabled must be a boolean: {reg_patch['enabled']}")

    # verify.* patch 前置校验：非法值直接拒绝，不静默忽略（同 self_review 模式；
    # 只在 merge 层过滤会让 write "成功" 但用户输入被吞）
    if isinstance(config_patch.get("verify"), dict):
        v_patch = config_patch["verify"]
        if (
            "static_scope" in v_patch
            and v_patch["static_scope"] is not None
            and v_patch["static_scope"] not in ConfigLoader.VALID_STATIC_SCOPES
        ):
            return fail(
                f"verify.static_scope must be one of {ConfigLoader.VALID_STATIC_SCOPES}: "
                f"{v_patch['static_scope']}"
            )
        if (
            "deps_mode" in v_patch
            and v_patch["deps_mode"] is not None
            and v_patch["deps_mode"] not in ConfigLoader.VALID_DEPS_MODES
        ):
            return fail(
                f"verify.deps_mode must be one of {ConfigLoader.VALID_DEPS_MODES}: "
                f"{v_patch['deps_mode']}"
            )
        # add-planner-efficiency：planner 生成节流上限——非负整数（0=不节流）。
        if "planner_max_concurrent" in v_patch and v_patch["planner_max_concurrent"] is not None:
            pmc = v_patch["planner_max_concurrent"]
            if not isinstance(pmc, int) or isinstance(pmc, bool) or pmc < 0:
                return fail(
                    f"verify.planner_max_concurrent must be a non-negative integer "
                    f"(0=不节流): {pmc!r}"
                )
        # add-impl-code-review-gate：严格 bool 前置校验（非 bool 直接拒绝，
        # 与同段 deps_mode 枚举校验的「非法值直接拒绝」语义一致，不落盘）
        if "impl_code_review" in v_patch and v_patch["impl_code_review"] is not None:
            if not isinstance(v_patch["impl_code_review"], bool):
                return fail(
                    f"verify.impl_code_review must be a boolean: "
                    f"{v_patch['impl_code_review']!r}"
                )
        # add-impl-code-review-tuning：三运行参数前置校验（正整数 / 枚举拒绝，
        # 非法值直接 fail 不落盘，与 impl_code_review bool 同款「非 None 且非法 → fail」；
        # None 视为「未提交」，不校验）
        if (
            "impl_code_review_timeout_sec" in v_patch
            and v_patch["impl_code_review_timeout_sec"] is not None
        ):
            _ict = v_patch["impl_code_review_timeout_sec"]
            if isinstance(_ict, bool) or not isinstance(_ict, int) or _ict <= 0:
                return fail(
                    f"verify.impl_code_review_timeout_sec must be a positive integer: {_ict!r}"
                )
        if (
            "impl_code_review_concurrency" in v_patch
            and v_patch["impl_code_review_concurrency"] is not None
        ):
            _icc = v_patch["impl_code_review_concurrency"]
            if isinstance(_icc, bool) or not isinstance(_icc, int) or _icc <= 0:
                return fail(
                    f"verify.impl_code_review_concurrency must be a positive integer: {_icc!r}"
                )
        # add-code-review-concurrency-and-429-resilience：全仓审查并发前置校验
        # （正整数，bool 不算——与 impl 键同款）
        if (
            "repo_code_review_concurrency" in v_patch
            and v_patch["repo_code_review_concurrency"] is not None
        ):
            _rcc = v_patch["repo_code_review_concurrency"]
            if isinstance(_rcc, bool) or not isinstance(_rcc, int) or _rcc <= 0:
                return fail(
                    f"verify.repo_code_review_concurrency must be a positive integer: {_rcc!r}"
                )
        if (
            "impl_code_review_effort" in v_patch
            and v_patch["impl_code_review_effort"] is not None
            and v_patch["impl_code_review_effort"] not in ("low", "medium", "high")
        ):
            return fail(
                f"verify.impl_code_review_effort must be one of ['low', 'medium', 'high']: "
                f"{v_patch['impl_code_review_effort']!r}"
            )
        # add-impl-ocr-parallel-lane：join 双档模式前置校验（白名单枚举拒绝，
        # 「非 None 且非法 → fail」与 effort 同款；None 视为「未提交」不校验）
        if (
            "impl_code_review_mode" in v_patch
            and v_patch["impl_code_review_mode"] is not None
            and v_patch["impl_code_review_mode"] not in ("gate", "advisory")
        ):
            return fail(
                f"verify.impl_code_review_mode must be one of ['gate', 'advisory']: "
                f"{v_patch['impl_code_review_mode']!r}"
            )
        # ocr 审查 finding#1：车道级硬超时前置校验（非正整数拒绝，同 timeout_sec）
        if (
            "impl_code_review_lane_timeout_sec" in v_patch
            and v_patch["impl_code_review_lane_timeout_sec"] is not None
        ):
            _icl = v_patch["impl_code_review_lane_timeout_sec"]
            if isinstance(_icl, bool) or not isinstance(_icl, int) or _icl <= 0:
                return fail(
                    f"verify.impl_code_review_lane_timeout_sec must be a positive integer: {_icl!r}"
                )
        # fix-agent-lane-efficiency D3：上下文经济性告警阈值校验（非负整数，0=关闭告警）
        if "context_cost_per_turn_threshold" in v_patch and v_patch["context_cost_per_turn_threshold"] is not None:
            _cct = v_patch["context_cost_per_turn_threshold"]
            if isinstance(_cct, bool) or not isinstance(_cct, int) or _cct < 0:
                return fail(f"verify.context_cost_per_turn_threshold must be a non-negative integer: {_cct!r}")
        # code-review item cbbece865318：serving_reclaim 非 dict patch 直接拒绝
        # （合并分支以 isinstance dict 为前置，非 dict 真值走静默跳过、write_config
        # 仍返回 ok，提交被无声丢弃——对齐下方容器键「must be an object」同款
        # D7 拒绝契约；None 视为「未提交」放行）
        sr_patch = v_patch.get("serving_reclaim")
        if sr_patch is not None and not isinstance(sr_patch, dict):
            return fail(f"verify.serving_reclaim must be an object: {sr_patch!r}")
        if isinstance(sr_patch, dict) and sr_patch.get("enabled") is not None and not isinstance(sr_patch["enabled"], bool):
            return fail(f"verify.serving_reclaim.enabled must be a boolean: {sr_patch['enabled']!r}")

    # add-settings-system-tab：admin.* 受管键前置校验（非法值直接拒绝，不静默忽略——
    # 与 verify/self_review 同模式，前端输入类型错误在后端权威兜底）。
    if isinstance(config_patch.get("admin"), dict):
        adm = config_patch["admin"]
        if "enabled" in adm and adm["enabled"] is not None and not isinstance(adm["enabled"], bool):
            return fail(f"admin.enabled must be a boolean: {adm['enabled']!r}")
        if "interval_minutes" in adm and adm["interval_minutes"] is not None:
            im = adm["interval_minutes"]
            # code-review item 1912ddad3b4f：下方 admin 三个数值键统一补 isfinite
            # 拒绝非有限浮点（NaN 因比较恒 False 绕过下界拒绝、inf 越过下界
            # 放行，落盘 .inf 后该作用域设置读接口经 _json(allow_nan=False)
            # 序列化持续 500），口径同 _validate_provider_billing（core/config.py，
            # isfinite 仅对 float 调用以免超长 int 转 float 抛 OverflowError）。
            if (
                not isinstance(im, (int, float))
                or isinstance(im, bool)
                or (isinstance(im, float) and not math.isfinite(im))
                or im <= 0
            ):
                return fail(f"admin.interval_minutes must be a positive number: {im!r}")
        if "escalation_cooldown_minutes" in adm and adm["escalation_cooldown_minutes"] is not None:
            ec = adm["escalation_cooldown_minutes"]
            if (
                not isinstance(ec, (int, float))
                or isinstance(ec, bool)
                or (isinstance(ec, float) and not math.isfinite(ec))
                or ec < 0
            ):
                return fail(
                    f"admin.escalation_cooldown_minutes must be a non-negative number: {ec!r}"
                )
        # stuck-signal-hygiene D4：stuck 处置后静默期——非负数值（同
        # escalation_cooldown_minutes；0 = 不静默），非法值直接拒绝。
        if "stuck_silence_minutes" in adm and adm["stuck_silence_minutes"] is not None:
            ssm = adm["stuck_silence_minutes"]
            if (
                not isinstance(ssm, (int, float))
                or isinstance(ssm, bool)
                or (isinstance(ssm, float) and not math.isfinite(ssm))
                or ssm < 0
            ):
                return fail(f"admin.stuck_silence_minutes must be a non-negative number: {ssm!r}")
        if "merge_breaker_threshold" in adm and adm["merge_breaker_threshold"] is not None:
            mb = adm["merge_breaker_threshold"]
            if not isinstance(mb, int) or isinstance(mb, bool) or mb < 1:
                return fail(f"admin.merge_breaker_threshold must be a positive integer: {mb!r}")
        if "shutdown_drain_seconds" in adm and adm["shutdown_drain_seconds"] is not None:
            sd = adm["shutdown_drain_seconds"]
            if not isinstance(sd, int) or isinstance(sd, bool) or sd < 0:
                return fail(f"admin.shutdown_drain_seconds must be a non-negative integer: {sd!r}")
        # add-bug-repair-mode-config：bug_repair_mode 枚举校验（inplace/derive，
        # 非法值直接拒绝——前端类型错误在后端权威兜底，与其它 admin 键同模式）。
        if "bug_repair_mode" in adm and adm["bug_repair_mode"] is not None:
            brm = adm["bug_repair_mode"]
            if brm not in ("inplace", "derive"):
                return fail(f"admin.bug_repair_mode must be one of ['inplace', 'derive']: {brm!r}")
        # consolidate-alerts-to-ops-page：叙事三键前置校验已随生成链退役移除
        # add-alert-self-heal-marking 5.2：自愈安静窗口正整数校验（非法值直接
        # 拒绝不落盘，同其它 admin 数值键）
        if (
            "self_heal_quiet_minutes" in adm
            and adm["self_heal_quiet_minutes"] is not None
        ):
            sq = adm["self_heal_quiet_minutes"]
            if not isinstance(sq, int) or isinstance(sq, bool) or sq <= 0:
                return fail(
                    f"admin.self_heal_quiet_minutes must be a positive integer: {sq!r}"
                )

    # add-draft-promotion-gate：gates 前置校验（枚举拒绝；None 视为「未提交」放行，
    # 显式 null 不落盘由 _deep_merge_managed 的 is not None 合并守卫保证——
    # code-review item 0b71f3981bae：approve_mode 此前缺前置分支，原注释
    # 「对齐 approve_mode」失实——approve_mode 仅有 merged 视图校验，直存
    # {"gates": {"approve_mode": null}} 经放行合并后以 null 落盘，与 sync
    # 预检（_pred_approve_mode 对 null 拒绝）口径分裂，此处补齐四键同款。
    # code-review item 47a9bd170bc6：枚举集改引 ConfigLoader.VALID_* 单源）
    if isinstance(config_patch.get("gates"), dict):
        g_patch = config_patch["gates"]
        if (
            "approve_mode" in g_patch
            and g_patch["approve_mode"] is not None
            and g_patch["approve_mode"] not in ConfigLoader.VALID_APPROVE_MODES
        ):
            return fail(
                f"gates.approve_mode must be one of {ConfigLoader.VALID_APPROVE_MODES}: "
                f"{g_patch['approve_mode']!r}"
            )
        if (
            "promote_mode" in g_patch
            and g_patch["promote_mode"] is not None
            and g_patch["promote_mode"] not in ConfigLoader.VALID_PROMOTE_MODES
        ):
            return fail(
                f"gates.promote_mode must be one of {ConfigLoader.VALID_PROMOTE_MODES}: "
                f"{g_patch['promote_mode']!r}"
            )
        # add-spec-review-gate：gates.spec_review_mode 前置校验（枚举拒绝，
        # 与 promote_mode 同模式；None 视为「未提交」，不校验；
        # code-review item 7ed7a7eef548：枚举集改引 ConfigLoader.VALID_SPEC_REVIEW_MODES 单源）
        if (
            "spec_review_mode" in g_patch
            and g_patch["spec_review_mode"] is not None
            and g_patch["spec_review_mode"] not in ConfigLoader.VALID_SPEC_REVIEW_MODES
        ):
            return fail(
                f"gates.spec_review_mode must be one of {ConfigLoader.VALID_SPEC_REVIEW_MODES}: "
                f"{g_patch['spec_review_mode']!r}"
            )
        # add-start-after-scope-config：gates.start_after_scope 前置校验（枚举拒绝
        # full/dispatch，与 promote_mode 同模式；None 视为「未提交」，不校验；
        # code-review item 7ed7a7eef548：同上改引 VALID_START_AFTER_SCOPES 单源）
        if (
            "start_after_scope" in g_patch
            and g_patch["start_after_scope"] is not None
            and g_patch["start_after_scope"] not in ConfigLoader.VALID_START_AFTER_SCOPES
        ):
            return fail(
                f"gates.start_after_scope must be one of {ConfigLoader.VALID_START_AFTER_SCOPES}: "
                f"{g_patch['start_after_scope']!r}"
            )

    # 非 dict 的 hooks patch 直接拒绝（对齐 agents 同款「must be an object」守卫：
    # 非 dict 跳过下方 validate_hooks_config，且会被 _deep_merge_managed 原样整体
    # 落盘，违反 D7「非法值直接拒绝 400 且不写入」契约）
    if "hooks" in config_patch and not isinstance(config_patch["hooks"], dict):
        return fail(f"hooks must be an object: {config_patch['hooks']!r}")

    # add-spec-hooks D7：hooks 段前置校验（非法值直接拒绝 400 且不写入——规则：
    # events 非空且合法、action 合法、webhook 必填 url、shell 必填 command）。
    if isinstance(config_patch.get("hooks"), dict):
        from core.hook_engine import validate_hooks_config

        hooks_err = validate_hooks_config(config_patch)
        if hooks_err:
            return fail(f"hooks 配置非法：{hooks_err}")

    # evo-merge-back-wip-artifact-scope：build_artifact_paths 前置校验（误配会静默
    # 丢弃语义改动，故拒绝而非静默忽略；判定权威 = validate_build_artifact_paths）
    if isinstance(config_patch.get("worktree"), dict):
        bap_patch = config_patch["worktree"].get("build_artifact_paths")
        if bap_patch is not None:
            from core.worktree_manager.artifact_paths import (
                validate_build_artifact_paths,
            )

            bap_err = validate_build_artifact_paths(bap_patch)
            if bap_err:
                return fail(bap_err)
        # fix-artifact-paths-hardcoded-default D4：has_build_artifacts 必须为布尔
        # （三态语义依赖「缺省=None / false / true」可区分，非法值 400 拒绝）
        hba_patch = config_patch["worktree"].get("has_build_artifacts")
        if hba_patch is not None and not isinstance(hba_patch, bool):
            return fail(
                f"worktree.has_build_artifacts must be a boolean (true/false): "
                f"{hba_patch!r}"
            )
        # add-merged-branch-gc：branch_gc 前置校验（enabled 严格 bool、
        # retention_days int-not-bool 且 ≥1；非法值直接拒绝 400 不落盘，
        # 对齐 stale_code_selfheal 两键同款；None 视为「未提交」放行）
        bgc_patch = config_patch["worktree"].get("branch_gc")
        if bgc_patch is not None and not isinstance(bgc_patch, dict):
            return fail(f"worktree.branch_gc must be an object: {bgc_patch!r}")
        if isinstance(bgc_patch, dict):
            if (
                "enabled" in bgc_patch
                and bgc_patch["enabled"] is not None
                and not isinstance(bgc_patch["enabled"], bool)
            ):
                return fail(
                    f"worktree.branch_gc.enabled must be a boolean: "
                    f"{bgc_patch['enabled']!r}"
                )
            if (
                "retention_days" in bgc_patch
                and bgc_patch["retention_days"] is not None
            ):
                _bgc_rd = bgc_patch["retention_days"]
                if (
                    isinstance(_bgc_rd, bool)
                    or not isinstance(_bgc_rd, int)
                    or _bgc_rd < 1
                ):
                    return fail(
                        f"worktree.branch_gc.retention_days must be an integer "
                        f">= 1: {_bgc_rd!r}"
                    )

    # add-stale-code-selfheal：两键前置校验（非法值直接拒绝 400，同 verify/self_review 模式）
    if isinstance(config_patch.get("stale_code_selfheal"), dict):
        scs = config_patch["stale_code_selfheal"]
        if "enabled" in scs and scs["enabled"] is not None and not isinstance(scs["enabled"], bool):
            return fail(f"stale_code_selfheal.enabled must be a boolean: {scs['enabled']!r}")
        if "idle_confirm_seconds" in scs and scs["idle_confirm_seconds"] is not None:
            _scs_v = scs["idle_confirm_seconds"]
            # code-review item 9b1926345dd9：严格 int（拒绝非整值浮点）——
            # 运行时 _stale_selfheal_positive_int 对非整值浮点回退缺省，
            # (int, float) 放行会「保存成功落盘却永不生效」；来源标注（551
            # 行）与 branch_gc.retention_days 写路径均为严格 int 同款
            if isinstance(_scs_v, bool) or not isinstance(_scs_v, int) or _scs_v <= 0:
                return fail(
                    f"stale_code_selfheal.idle_confirm_seconds must be a positive "
                    f"integer: {_scs_v!r}"
                )

    # add-arbiter-lane：arbiter 六键前置校验（enabled 严格 bool、五正整数；
    # bool 是 int 子类须显式排除——非法值直接拒绝 400 不静默落盘）
    if isinstance(config_patch.get("arbiter"), dict):
        _arb_p = config_patch["arbiter"]
        if "enabled" in _arb_p and _arb_p["enabled"] is not None and not isinstance(_arb_p["enabled"], bool):
            return fail(f"arbiter.enabled must be a boolean: {_arb_p['enabled']!r}")
        for _akey in _ARBITER_INT_KEYS:
            if _akey in _arb_p and _arb_p[_akey] is not None:
                _av = _arb_p[_akey]
                # 严格 int（code-review item 9b1926345dd9）：运行时
                # get_arbiter_config 经 _normalize_int_value 对非整值浮点回退
                # 缺省，(int, float) 放行即「保存成功落盘却永不生效」，且错误
                # 文案自称 positive integer 与放行行为自相矛盾——与同文件
                # b4e719c0ad3a / branch_gc.retention_days 写路径严格 int 同款
                if isinstance(_av, bool) or not isinstance(_av, int) or _av <= 0:
                    return fail(
                        f"arbiter.{_akey} must be a positive integer: {_av!r}"
                    )

    # add-escalation-chain-admin-arbiter 5.3：chain 四键前置校验（三正整数 +
    # blacklist 字符串列表；bool 是 int 子类须显式排除——非法值直接拒绝 400
    # 不静默落盘，同 arbiter 同款契约）
    if isinstance(config_patch.get("chain"), dict):
        _chn_p = config_patch["chain"]
        for _ckey in _CHAIN_INT_KEYS:
            if _ckey in _chn_p and _chn_p[_ckey] is not None:
                _cv = _chn_p[_ckey]
                # 严格 int（code-review item 9b1926345dd9，同 arbiter 前置）：
                # 运行时 get_chain_config 经 _normalize_int_value 对非整值
                # 浮点回退缺省，(int, float) 放行即「保存成功落盘却永不生效」
                if isinstance(_cv, bool) or not isinstance(_cv, int) or _cv <= 0:
                    return fail(f"chain.{_ckey} must be a positive integer: {_cv!r}")
        if "blacklist" in _chn_p and _chn_p["blacklist"] is not None:
            _cbl = _chn_p["blacklist"]
            if not isinstance(_cbl, list) or any(
                not isinstance(item, str) or not item.strip() for item in _cbl
            ):
                return fail(
                    f"chain.blacklist must be a list of non-empty strings: {_cbl!r}"
                )

    # add-framework-self-evolution：self_evolution 三键校验 + 项目级作用域拒绝
    # （全局用户级键，项目级提交 400 不写盘，用户级非法值直接拒绝 400）
    if "self_evolution" in config_patch:
        if scope != "user":
            return fail(
                "self_evolution 为全局用户级键（auto_accept / max_items_per_run / "
                "spec_run_at），请在用户级作用域修改"
            )
        se_patch = config_patch["self_evolution"]
        if not isinstance(se_patch, dict):
            return fail(f"self_evolution must be an object: {se_patch!r}")
        if (
            "auto_accept" in se_patch
            and se_patch["auto_accept"] is not None
            and not isinstance(se_patch["auto_accept"], bool)
        ):
            return fail(
                f"self_evolution.auto_accept must be a boolean: " f"{se_patch['auto_accept']!r}"
            )
        if "max_items_per_run" in se_patch and se_patch["max_items_per_run"] is not None:
            _se_v = se_patch["max_items_per_run"]
            if isinstance(_se_v, bool) or not isinstance(_se_v, int) or _se_v < 1 or _se_v > 200:
                return fail(
                    f"self_evolution.max_items_per_run must be an integer in "
                    f"[1, 200]: {_se_v!r}"
                )
        # spec_run_at：null（立即执行）或合法 HH:MM；25:00 之类直接拒绝 400
        if "spec_run_at" in se_patch and se_patch["spec_run_at"] is not None:
            if not ConfigLoader.is_valid_hhmm(se_patch["spec_run_at"]):
                return fail(
                    f"self_evolution.spec_run_at must be null or HH:MM "
                    f"(00:00-23:59): {se_patch['spec_run_at']!r}"
                )

    # code-review item 30ffc3a445d4：容器键非 dict patch 直接拒绝（对齐上方
    # agents / hooks / self_evolution 同款「must be an object」守卫：这批键在
    # _deep_merge_managed 中均带 isinstance(..., dict) 前置条件，非 dict 值走
    # 静默跳过路径，write_config 仍返回 ok:true，提交被丢弃而调用方无感知；
    # 各键的非法「值」校验段同样以 isinstance(..., dict) 为前提，非 dict 一律绕过）
    # code-review item bfcfdb155695：llm 同款纳入前置守卫——其合并分支无
    # isinstance dict 前置条件（整体替换），非 dict patch 原样置入 merged，最终
    # 由 merged-view 容器守卫以「存量非法段」文案拒绝：结果 400 正确，但文案把
    # 本次提交的问题误归因为存量 config.yaml（基线归因对不上时仍返回带误导括注
    # 的原文案），故前移至此以同款「must be an object」口径拒绝
    # code-review item 2b00883258c3：agent 段同款纳入——其合并分支
    # （agent.harness）与 harness 词表前置校验均以 isinstance dict 为前置，
    # 非 dict 真值 patch（如 {"agent": "claude"}）走静默跳过路径仍返回
    # ok:true，merged 视图容器守卫只兜存量非 dict、兜不住 patch 驱动的
    # 非 dict（D7 同款缺口）
    for _ck in (
        "llm",
        "gates",
        "verify",
        "archive",
        "admin",
        "agent",
        "self_review",
        "code_review",
        "code_review_fix",
        "regression",
        "stale_code_selfheal",
        "worktree",
        "knowledge",
        "arbiter",
        "chain",
    ):
        if _ck in config_patch and not isinstance(config_patch[_ck], dict):
            return fail(f"{_ck} must be an object: {config_patch[_ck]!r}")

    # description 前置校验（受管回显键：read_effective_config 提取顶层
    # project.description 回显）：merge 分支只应用 str，非 str 非 None 值走静默
    # 跳过路径、write_config 仍返回 ok:true——UI 填写的描述被无声吞掉且回显退回
    # 空串，违反 D7「非法值直接拒绝」契约（None 沿用本文件「视为未提交」口径）
    if (
        "description" in config_patch
        and config_patch["description"] is not None
        and not isinstance(config_patch["description"], str)
    ):
        return fail(f"description must be a string: {config_patch['description']!r}")
    # description_en 前置校验（project-description-bilingual）：与 description 同
    # 口径（None 视为未提交放行，其余非 str 直接拒绝）
    if (
        "description_en" in config_patch
        and config_patch["description_en"] is not None
        and not isinstance(config_patch["description_en"], str)
    ):
        return fail(f"description_en must be a string: {config_patch['description_en']!r}")

    # add-knowledge-atlas：knowledge.enabled 前置校验（布尔；非法直接拒绝 400，
    # 不静默落盘——合并分支对非 bool 是「跳过」语义，缺此校验会退回 ok:true
    # 静默丢弃，违反 D7「非法值直接拒绝」契约）
    if isinstance(config_patch.get("knowledge"), dict):
        for _kkey in ("enabled", "audit_enabled"):
            _ke = config_patch["knowledge"].get(_kkey)
            if _ke is not None and not isinstance(_ke, bool):
                return fail(f"knowledge.{_kkey} must be a boolean: {_ke!r}")

    # code-review item 379475db5d40：archive.auto_threshold 前置校验（非负整数
    # 0=禁用，bool 是 int 子类显式排除）——合并分支带形态条件对非法值静默跳过，
    # merged 视图校验只看被跳过后仍合法的存量值，缺此校验时 write_config 返回
    # ok:true 而提交被吞（D7 同款缺口；sync 路径已由 _SYNC_PAGE_APPLY_PREDICATES
    # 同口径谓词预检，此处补齐设置页直写路径；段形态已由上方容器守卫拒绝）
    if isinstance(config_patch.get("archive"), dict):
        _at = config_patch["archive"].get("auto_threshold")
        if _at is not None and (
            isinstance(_at, bool) or not isinstance(_at, int) or _at < 0
        ):
            return fail(
                f"archive.auto_threshold must be a non-negative integer (0=disabled): {_at!r}"
            )

    # 嵌套形态同口径：「同步用户级设置」经 _SYNC_PAGE_KEYS 把用户级 admin 段以
    # {"admin": {"code_review": ...}} 形态送入（值取自用户级文件原文，手工脏数据
    # 会原样透传），非 dict 子段在合并分支（isinstance dict 前置）被静默跳过致
    # sync 返回 ok 却未落盘——与顶层同款拒绝
    if isinstance(config_patch.get("admin"), dict):
        _adm = config_patch["admin"]
        for _nk in ("code_review", "code_review_fix", "regression", "self_review"):
            if _nk in _adm and not isinstance(_adm[_nk], dict):
                return fail(f"admin.{_nk} must be an object: {_adm[_nk]!r}")
        # code-review item 4cdab7c197f1：嵌套 admin.regression / admin.self_review
        # 的 dict 子值补齐谓词前置校验——合并分支对非法子值是「跳过」语义，
        # 缺此前置校验会退回 ok:true 静默丢弃（D7 同款缺口）。谓词与文案对齐
        # _validate_merged_view 既有口径（enabled/read_todo 严格 bool、
        # run_at 经 is_valid_hhmm；None 按「未提交」口径放行）。
        _regp = _adm.get("regression")
        if isinstance(_regp, dict):
            _re = _regp.get("enabled")
            if _re is not None and not isinstance(_re, bool):
                return fail(f"admin.regression.enabled must be a boolean: {_re!r}")
        _srp = _adm.get("self_review")
        if isinstance(_srp, dict):
            for _sk in ("enabled", "read_todo"):
                _sv = _srp.get(_sk)
                if _sv is not None and not isinstance(_sv, bool):
                    return fail(f"admin.self_review.{_sk} must be a boolean: {_sv!r}")
            _sra = _srp.get("run_at")
            if _sra is not None:
                from core.config import ConfigLoader as _CL

                if not _CL.is_valid_hhmm(_sra):
                    return fail(
                        f"admin.self_review.run_at must be HH:MM (00:00-23:59): {_sra!r}"
                    )

    # add-harness-adapter-layer 6.3：agent.harness 前置校验（tasks.md「同校验、
    # dsh 值保存被拦」）——合并分支对形态外值是跳过语义，缺此校验会退回 ok:true
    # 静默丢弃（D7 同款缺口）。add-dsh-adapter-integration 交付后 DshAdapter
    # 已注册（就绪性由 dispatch 前置健康检查把关），dsh 按词表白名单放行，
    # 仅拦词表外非法值
    if isinstance(config_patch.get("agent"), dict):
        from core.agent_runner.harness import VALID_HARNESS_VALUES  # 延迟解析避开 runner 重链

        _ah = config_patch["agent"].get("harness")
        if _ah is not None:
            _ah_norm = str(_ah).strip().lower()
            if _ah_norm not in VALID_HARNESS_VALUES:
                return fail(
                    f"agent.harness 必须是 {'/'.join(VALID_HARNESS_VALUES)} 之一: {_ah!r}"
                )

    # 2. 合并受管键
    merged = _deep_merge_managed(raw, config_patch)

    # improve-provider-billing-config D1：顶层 llm.billing 段移除（旧客户端残留清零）
    if isinstance(merged.get("llm"), dict) and "billing" in merged["llm"]:
        merged["llm"].pop("billing", None)

    # 24cea7818140：存量视图基线（不含本次 patch 的 raw），供校验失败归因用
    _baseline_view = copy.deepcopy(raw)
    if isinstance(_baseline_view.get("llm"), dict) and "billing" in _baseline_view["llm"]:
        _baseline_view["llm"].pop("billing", None)

    # [fenix-ignore:0e0a0891743e] 三处规则单源化需 characterization 先行的专项重构，双层兜底为 D7 有意设计，本车道最小改动边界不实施
    def _validate_merged_view(merged, model_patch):
        """校验合并后受管视图，非法值返回 fail dict（调用方按返回值转 400）。

        契约（code-review item 24b623902e9f）：本函数体内全部校验器 MUST 只抛
        ValueError——整个校验段包在本函数自身的 try 内，函数体收尾处
        `except ValueError` 就地捕获并 return fail(str(e))；调用方 write_config
        以「返回值 is not None」判定校验失败并直接返回该 dict（结构化 400），
        并不存在「调用方 except ValueError」协议。任何校验器改抛
        TypeError/AttributeError 等非 ValueError 异常都会穿出本函数自身的
        except 使保存请求 500（首个调用点——merged 视图——无外层兜底；仅存量
        基线复跑调用 _validate_merged_view(_baseline_view, {}) 外有
        `except Exception` 兜底归因）。新增校验器须守此契约：先做容器段形态
        等前置 isinstance 判断，再以 ValueError 报非法。
        """
        # 折叠原内联校验段（入参名 merged 遮蔽外层同名变量，校验逻辑零改动）
        # 3. 校验受管字段（llm / agents.models / agents.max_concurrent / gates.approve_mode）
        #    不做完整 ConfigLoader 校验，避免缺少 project/schedule 等必填键时无法写入。
        try:
            # code-review item bfbc50a5c577：存量 config.yaml 中容器段被手工编辑为
            # 非 dict 真值标量（如 gates: 5、llm: "x"）时，_deep_merge_managed 原样
            # 保留该非法段，下方 _validate_llm 对 str 抛 AttributeError、gates /
            # verify / archive / admin 经 `or {}` 后 `键 in xxx` 成员测试对 int 抛
            # TypeError——均非 ValueError，逃出本函数 except 致保存 500（agents 段
            # 同款问题已由 item 9e99a31f08fd 守卫转 400，此处对齐其余五个容器段；
            # 读侧 resolve_config 对非 dict 段按空段降级，写路径须显式拒绝）
            # code-review item 0afae666dbbc：knowledge 为后增受管段，同款存量
            # 非 dict 真值（如误当标量开关写的 knowledge: true）在下方
            # `键 in knowledge_m` 成员测试对 bool/int 抛 TypeError 致 500——
            # 纳入同款容器段守卫转 400
            # code-review item a2b46547c3d6：hooks / stale_code_selfheal 的
            # merged 视图校验以 isinstance dict 为前置、self_evolution 与
            # worktree 无 merged 视图校验——存量非 dict 真值被静默保留并原样
            # 回写（运行时靠读取器 fail-safe 回落缺省），纳入本守卫统一报
            # 「存量非法段请先修正 config.yaml」（段形态均不受本次 patch 影响：
            # 本元组各段的非 dict patch 均已由前置「must be an object」守卫拒绝
            # ——hooks / self_evolution 走各自专属前置守卫，其余含 agent 段在
            # 上方容器守卫元组内，item 2b00883258c3 补入）
            for _seg in (
                "llm",
                "gates",
                "verify",
                "archive",
                "admin",
                "agent",
                "agents",
                "knowledge",
                "hooks",
                "stale_code_selfheal",
                "self_evolution",
                "worktree",
                "arbiter",
                "chain",
            ):
                _seg_v = merged.get(_seg)
                if _seg_v is not None and not isinstance(_seg_v, dict):
                    raise ValueError(
                        f"{_seg} must be a mapping (存量非法段请先修正 config.yaml): {_seg_v!r}"
                    )
            llm = merged.get("llm") or {}
            if llm:
                ConfigLoader._validate_llm(llm)
            # improve-provider-billing-config task 2.1：per-provider billing 校验
            # （enabled 布尔、prices model 非空、单价非负、行 model 不重复，非法拒绝并列出）
            if isinstance(llm, dict):
                _providers = llm.get("providers")
                if _providers is not None:
                    if not isinstance(_providers, list):
                        raise ValueError("llm.providers must be a list")
                    ConfigLoader._validate_provider_billing(_providers)
            agents = merged.get("agents") or {}
            # code-review item 9e99a31f08fd：存量 agents 段为非 dict 真值（手工
            # 编辑 config.yaml 所致）且本次 patch 不含 agents 键时，
            # _deep_merge_managed 原样保留该非法段，下方 agents.get(...) 对
            # list/str 抛 AttributeError、truthy 标量在 `in` 成员测试抛 TypeError，
            # 均逃出 except ValueError 致保存 500——此处守卫转 400 校验错误
            # （patch 含 agents dict 时 _deep_merge_managed 已重置为 {}，本守卫
            # 仅拦存量非法）
            # code-review item 89cbfd132fd0：agents 已纳入上方容器守卫元组——
            # falsy 非 dict（如手工编辑写成的 0 / "" / []）原被下方 `or {}`
            # 折叠成空 dict，isinstance 守卫恒通过、脏段被 _deep_merge_managed
            # 原样保留并回写返回 ok，偏离「存量非法段统一拒绝」契约；现各形态
            # 非 dict 在折叠前即被元组守卫统一报 400，本 isinstance 守卫降为
            # 双层兜底保留（对齐 D7 双层兜底设计口径）
            if not isinstance(agents, dict):
                raise ValueError(
                    f"agents must be a mapping (存量非法段请先修正 config.yaml): {agents!r}"
                )
            if "models" in agents and agents["models"]:
                ConfigLoader._validate_agent_models(agents["models"], llm)
                # improve-failover-model-mapping-ui D5：UI 保存要求 provider 名存在于 llm.providers
                # （model_patch 为入参：merged 校验传本次 patch 提取值；存量基线
                # 复跑传 {}，跳过仅由本次提交引发的检查，避免误归因为存量）
                # add-provider-validation-alert-governance D1：引用校验单源化——
                # 坏名收集与相似名建议复用 ConfigLoader.collect_unregistered_
                # provider_refs / describe_provider_ref_fix_hint（与 daemon 加载
                # 路径同一实现，禁止两路径规则漂移）；拒绝语义不变（ValueError
                # → 400），文案保留既有「引用了不存在的 provider」前缀、追加
                # 相似名建议段（design D2：保存报错文案同样带建议）。
                if model_patch:
                    provider_names = sorted(
                        {
                            p.get("name")
                            for p in ((llm or {}).get("providers") or [])
                            if isinstance(p, dict) and p.get("name")
                        }
                    )
                    bad_by_role = ConfigLoader.collect_unregistered_provider_refs(
                        merged, roles=set(model_patch)
                    )
                    for role in sorted(bad_by_role):
                        bad = sorted(set(bad_by_role[role]))
                        hints = "；".join(
                            f"{n}（{ConfigLoader.describe_provider_ref_fix_hint(n, provider_names)}）"
                            for n in bad
                        )
                        raise ValueError(
                            f"agents.models.{role}.provider 引用了不存在的 provider: "
                            + ", ".join(bad)
                            + f"（{hints}）"
                        )
            if "max_concurrent" in agents:
                mc = agents["max_concurrent"]
                if not _is_int_not_bool(mc) or mc <= 0:
                    raise ValueError(f"agents.max_concurrent must be a positive integer: {mc}")
            if "run_timeout_seconds" in agents:
                rt = agents["run_timeout_seconds"]
                if not _is_int_not_bool(rt) or rt <= 0:
                    raise ValueError(f"agents.run_timeout_seconds must be a positive integer: {rt}")
            if "max_turns" in agents:
                mt = agents["max_turns"]
                if not _is_int_not_bool(mt) or mt <= 0:
                    raise ValueError(f"agents.max_turns must be a positive integer: {mt}")
            if "daily_run_limit" in agents:
                drl = agents["daily_run_limit"]
                if not _is_int_not_bool(drl) or drl < 0:
                    raise ValueError(f"agents.daily_run_limit must be a non-negative integer: {drl}")
            if "token_budget_millions" in agents:
                tbm = agents["token_budget_millions"]
                # code-review item 1b1ed55c771c：非负数（int/float，排除 bool），
                # 0=关闭合法；与前置校验同规则，兜底防绕过前置直连写盘。
                # item 1912ddad3b4f：并入 isfinite 拒绝非有限浮点（口径同前置）
                if (
                    isinstance(tbm, bool)
                    or not isinstance(tbm, (int, float))
                    or (isinstance(tbm, float) and not math.isfinite(tbm))
                    or tbm < 0
                ):
                    raise ValueError(
                        f"agents.token_budget_millions must be a non-negative number "
                        f"(0=关闭): {tbm!r}"
                    )
            if "token_conserve_ratio" in agents:
                _tcr = agents["token_conserve_ratio"]
                # add-token-budget-escalation-tiers 3.4：浮点 (0,1]，排除 bool；
                # 与前置校验同规则，兜底防绕过前置直连写盘。
                # code-review item 44501f66912b：int 不转 float 直接比较——
                # 超长 int（10**400）经 float() 抛 OverflowError，非 ValueError
                # 子类、本函数 except 捕不住会穿出致保存 500；口径同
                # token_budget_millions 仅对 float 调 isfinite（int 恒不转 float）
                if _tcr is not None and (
                    isinstance(_tcr, bool)
                    or not isinstance(_tcr, (int, float))
                    or not (0 < _tcr <= 1)
                ):
                    raise ValueError(
                        f"agents.token_conserve_ratio must be a float in (0, 1]: {_tcr!r}"
                    )
            if "impl_run_budget" in agents:
                irb = agents["impl_run_budget"]
                # open-impl-budget-ceiling：上限由 agents.impl_run_budget_max 决定
                # （缺省 100，硬天花板 1000），不再硬编码 10。
                from core.pm_engine.budget import resolve_impl_run_budget_max

                budget_max = resolve_impl_run_budget_max(agents.get("impl_run_budget_max"))
                if not _is_int_not_bool(irb) or irb < 1 or irb > budget_max:
                    raise ValueError(
                        f"agents.impl_run_budget must be an integer in [1, {budget_max}]: {irb}"
                    )
            if "impl_run_budget_max" in agents:
                ibm = agents["impl_run_budget_max"]
                from core.pm_engine.budget import (
                    resolve_impl_run_budget_max,
                    IMPL_RUN_BUDGET_MAX_CEILING,
                )

                if (
                    not isinstance(ibm, int)
                    or isinstance(ibm, bool)
                    or ibm < 1
                    or ibm > IMPL_RUN_BUDGET_MAX_CEILING
                ):
                    raise ValueError(
                        f"agents.impl_run_budget_max must be an integer in "
                        f"[1, {IMPL_RUN_BUDGET_MAX_CEILING}]: {ibm}"
                    )
            if "verify_redo_budget" in agents:
                vrb = agents["verify_redo_budget"]
                if not _is_int_not_bool(vrb) or vrb < 1 or vrb > 10:
                    raise ValueError(f"agents.verify_redo_budget must be an integer in [1, 10]: {vrb}")
            # fix-agent-lane-efficiency D1：子代理模型覆盖键校验。
            # 类型：仅接受 str 或 None（None 视为未配置）；空串合法（= 使用 provider
            # model）。非 str 类型（int/bool/list）拒绝，防止用户误填导致类型混淆。
            _sro = agents.get("subagent_model_override")
            if _sro is not None and not isinstance(_sro, str):
                raise ValueError(
                    f"agents.subagent_model_override must be a string "
                    f"(model name or empty): {_sro!r}"
                )
            if "scale_precheck" in agents and agents["scale_precheck"] is not None:
                # 规模预检（agents.scale_precheck）：enabled 必须布尔；两阈值正整数
                # 且 higher < full（倒挂或相等即拒绝——否则档位语义不自洽）。
                from core.fast_track_result import (
                    SCALE_PRECHECK_ENABLED_KEY,
                    SCALE_PRECHECK_FULL_KEY,
                    SCALE_PRECHECK_HIGHER_KEY,
                    SCALE_PRECHECK_THRESHOLD_MAX,
                    SCALE_PRECHECK_THRESHOLD_MIN,
                )

                _sp = agents["scale_precheck"]
                if not isinstance(_sp, dict):
                    raise ValueError(f"agents.scale_precheck must be a mapping: {_sp!r}")
                if SCALE_PRECHECK_ENABLED_KEY in _sp and not isinstance(
                    _sp[SCALE_PRECHECK_ENABLED_KEY], bool
                ):
                    raise ValueError(
                        "agents.scale_precheck.enabled must be a boolean: "
                        f"{_sp[SCALE_PRECHECK_ENABLED_KEY]!r}"
                    )

                def _sp_threshold(key: str):
                    if key not in _sp or _sp[key] is None:
                        return None
                    _v = _sp[key]
                    if (
                        isinstance(_v, bool)
                        or not isinstance(_v, int)
                        or _v < SCALE_PRECHECK_THRESHOLD_MIN
                        or _v > SCALE_PRECHECK_THRESHOLD_MAX
                    ):
                        raise ValueError(
                            f"agents.scale_precheck.{key} must be an integer in "
                            f"[{SCALE_PRECHECK_THRESHOLD_MIN}, {SCALE_PRECHECK_THRESHOLD_MAX}]: {_v!r}"
                        )
                    return _v

                _sp_higher = _sp_threshold(SCALE_PRECHECK_HIGHER_KEY)
                _sp_full = _sp_threshold(SCALE_PRECHECK_FULL_KEY)
                if _sp_higher is not None and _sp_full is not None and _sp_higher >= _sp_full:
                    raise ValueError(
                        "agents.scale_precheck requires higher_threshold < full_threshold: "
                        f"{_sp_higher} >= {_sp_full}"
                    )
            # fix-provider-transient-backoff D6：瞬断治理四数值键非负数值校验（非法拒绝 400）
            # code-review item 39f246a24c08：收紧为「有限且整值」判定——运行时
            # _normalize_transient_seconds → _normalize_int_value 对非整值浮点
            # （2.5）与非有限浮点（.inf/.nan）一律回退缺省，旧 (int, float)
            # 判定放行即「保存成功落盘却永不生效」且 sources 已标 project
            # （与来源标注/sync 预检三层同款口径，消息串不变保持逐字对齐）
            for _tk in _TRANSIENT_NUMERIC_KEYS:
                if _tk in agents and agents[_tk] is not None:
                    _tv = agents[_tk]
                    if not _is_finite_int_valued_number(_tv) or _tv < 0:
                        raise ValueError(f"agents.{_tk} must be a non-negative number: {_tv!r}")
            if (
                "transient_backoff_schedule" in agents
                and agents["transient_backoff_schedule"] is not None
            ):
                _ts = agents["transient_backoff_schedule"]
                if not isinstance(_ts, str):
                    raise ValueError(
                        "agents.transient_backoff_schedule must be a comma-separated "
                        f"seconds string: {_ts!r}"
                    )
                # 逗号秒序列校验：任一元素非正整数即拒绝（空串=关闭原地退避，允许）
                if _ts.strip():
                    for _part in _ts.split(","):
                        _p = _part.strip()
                        if not _p:
                            continue
                        try:
                            _iv = int(_p)
                        except (TypeError, ValueError):
                            raise ValueError(
                                f"agents.transient_backoff_schedule 元素非正整数: {_part!r}"
                            )
                        if _iv <= 0:
                            raise ValueError(
                                f"agents.transient_backoff_schedule 元素非正整数: {_part!r}"
                            )
            # supervision-timeout-config-consistency：timeout_supervision 段校验
            # （自动对齐 + 直连写回共用；数值键非负，enabled 布尔，非法拒绝 400）
            if "timeout_supervision" in agents and agents["timeout_supervision"] is not None:
                _ts_sup = agents["timeout_supervision"]
                if not isinstance(_ts_sup, dict):
                    raise ValueError(f"agents.timeout_supervision must be a mapping: {_ts_sup!r}")
                # code-review item 48964705a5ff：数值键判定复用
                # _is_finite_int_valued_number（与瞬断四键 item 39f246a24c08
                # 同款口径）：运行时 _supervision_settings →
                # _normalize_transient_seconds → _normalize_int_value 对非
                # 有限浮点（.inf/.nan）与非整值浮点一律回退缺省，旧
                # (int, float) + <0 判定对 inf 越下界、nan 比较恒 False 双双
                # 放行——「保存成功落盘却永不生效」。错误文案不变，保持
                # non-negative number 口径逐字对齐。
                for _tsk in ("extension_seconds", "max_extensions", "absolute_max_seconds", "judge_window"):
                    _tsv = _ts_sup.get(_tsk)
                    if _tsv is not None and (
                        not _is_finite_int_valued_number(_tsv) or _tsv < 0
                    ):
                        raise ValueError(
                            f"agents.timeout_supervision.{_tsk} must be a non-negative "
                            f"number: {_tsv!r}"
                        )
                if (
                    "enabled" in _ts_sup
                    and _ts_sup["enabled"] is not None
                    and not isinstance(_ts_sup["enabled"], bool)
                ):
                    raise ValueError(
                        f"agents.timeout_supervision.enabled must be a boolean: "
                        f"{_ts_sup['enabled']!r}"
                    )
            gates = merged.get("gates") or {}
            if "approve_mode" in gates and gates["approve_mode"] is not None:
                mode = gates["approve_mode"]
                if mode not in ConfigLoader.VALID_APPROVE_MODES:
                    raise ValueError(
                        f"gates.approve_mode must be one of {ConfigLoader.VALID_APPROVE_MODES}: {mode}"
                    )
            verify_m = merged.get("verify") or {}
            # code-review item d8305136d3f6：两枚举词表改引 ConfigLoader.VALID_*
            # 单源（错误消息串同引常量生成，与上方 gates 四键同写法）
            if "static_scope" in verify_m and verify_m["static_scope"] is not None:
                if verify_m["static_scope"] not in ConfigLoader.VALID_STATIC_SCOPES:
                    raise ValueError(
                        f"verify.static_scope must be one of {ConfigLoader.VALID_STATIC_SCOPES}: "
                        f"{verify_m['static_scope']}"
                    )
            if "deps_mode" in verify_m and verify_m["deps_mode"] is not None:
                if verify_m["deps_mode"] not in ConfigLoader.VALID_DEPS_MODES:
                    raise ValueError(
                        f"verify.deps_mode must be one of {ConfigLoader.VALID_DEPS_MODES}: "
                        f"{verify_m['deps_mode']}"
                    )
            # code-review item 874b7cbd3e8b：serving_reclaim 段形态复核（存量
            # config.yaml 手工写成非 dict 真值或 dict 内 enabled 非 bool 时，
            # 上方只查 static_scope/deps_mode、合并分支以 isinstance dict/bool
            # 为前置静默跳过——脏值原样保留回写且 write_config 返回 ok，运行时
            # 靠读取器缺省 True 回落。对齐 cd2fa5d312de「存量非法段统一拒绝」
            # 口径；patch 侧已由写路径前置守卫（cbbece865318）先行拒绝，此处
            # 兜底直连调用与存量；enabled 缺失/显式 None 按可合并缺省放行，
            # 与前置校验「None 视为未提交」及读取器缺省同口径）
            _sr_m = verify_m.get("serving_reclaim")
            if _sr_m is not None and not isinstance(_sr_m, dict):
                raise ValueError(
                    f"verify.serving_reclaim must be an object "
                    f"(存量非法段请先修正 config.yaml): {_sr_m!r}"
                )
            if (
                isinstance(_sr_m, dict)
                and _sr_m.get("enabled") is not None
                and not isinstance(_sr_m["enabled"], bool)
            ):
                raise ValueError(
                    f"verify.serving_reclaim.enabled must be a boolean "
                    f"(存量非法段请先修正 config.yaml): {_sr_m['enabled']!r}"
                )
            # add-spec-archive D5：archive.auto_threshold 必须为非负整数（0=禁用）
            archive_m = merged.get("archive") or {}
            if "auto_threshold" in archive_m and archive_m["auto_threshold"] is not None:
                at = archive_m["auto_threshold"]
                if not isinstance(at, int) or isinstance(at, bool) or at < 0:
                    raise ValueError(
                        f"archive.auto_threshold must be a non-negative integer (0=disabled): {at}"
                    )
            # add-knowledge-atlas + add-knowledge-atlas-maintenance：knowledge 段
            # 受管键必须为布尔（非法值拒绝 400，对齐 D7「非法值直接拒绝」契约）
            knowledge_m = merged.get("knowledge") or {}
            for _kkey in ("enabled", "audit_enabled"):
                if _kkey in knowledge_m and knowledge_m[_kkey] is not None:
                    if not isinstance(knowledge_m[_kkey], bool):
                        raise ValueError(
                            f"knowledge.{_kkey} must be a boolean: {knowledge_m[_kkey]!r}"
                        )
            # add-daily-self-review：admin.self_review 三键（后端校验，非法输入拒绝 400）
            admin_m = merged.get("admin") or {}
            # code-review item cd2fa5d312de：admin 内层受管子段形态守卫（存量
            # config.yaml 手工写成 admin.code_review: true 之类的非 dict 真值时，
            # _deep_merge_managed 两路合并分支均以 isinstance dict 为前置静默
            # 跳过、上方容器守卫只覆盖顶层段——脏值被原样回写且 write_config
            # 返回 ok，运行时靠读取器 fail-safe 回落缺省。对齐 a2b46547c3d6
            # 容器守卫口径统一拒绝存量非法段；patch 侧非 dict 仍由写路径前置
            # 守卫先行拒绝，此处兜底直连调用与存量）
            # code-review item 874b7cbd3e8b：self_review 纳入同款守卫（此前仅
            # 下方三键校验以 isinstance dict 为前置，存量非 dict 真值静默跳过，
            # 同款残余面；None 仍按「未提交/可合并缺省」口径放行）
            if isinstance(admin_m, dict):
                for _asub in ("code_review", "code_review_fix", "regression", "self_review"):
                    _asub_v = admin_m.get(_asub)
                    if _asub_v is not None and not isinstance(_asub_v, dict):
                        raise ValueError(
                            f"admin.{_asub} must be an object "
                            f"(存量非法段请先修正 config.yaml): {_asub_v!r}"
                        )
            if isinstance(admin_m, dict) and isinstance(admin_m.get("self_review"), dict):
                sr = admin_m["self_review"]
                for field in ("enabled", "read_todo"):
                    if field in sr and sr[field] is not None and not isinstance(sr[field], bool):
                        raise ValueError(f"admin.self_review.{field} must be a boolean: {sr[field]}")
                if "run_at" in sr and sr["run_at"] is not None:
                    from core.config import ConfigLoader as _CL

                    if not _CL.is_valid_hhmm(sr["run_at"]):
                        raise ValueError(
                            f"admin.self_review.run_at must be HH:MM (00:00-23:59): {sr['run_at']}"
                        )
            # add-settings-system-tab：admin.* 受管键（merged 视图校验；写路径前置校验
            # 已拒绝非法 patch，此处兜底防绕过前置校验的直连调用）
            if (
                "enabled" in admin_m
                and admin_m["enabled"] is not None
                and not isinstance(admin_m["enabled"], bool)
            ):
                raise ValueError(f"admin.enabled must be a boolean: {admin_m['enabled']!r}")
            if (
                "bug_repair_mode" in admin_m
                and admin_m["bug_repair_mode"] is not None
                and admin_m["bug_repair_mode"] not in ("inplace", "derive")
            ):
                raise ValueError(
                    f"admin.bug_repair_mode 非法：{admin_m['bug_repair_mode']!r}"
                    f"（保存被拒绝，请修正后重试）"
                )
            # item 1912ddad3b4f：数值规则并入 isfinite（拒绝落盘 .inf 后读接口
            # 序列化 500 的同类值；isfinite 仅对 float 调用，int 恒有限不转
            # float，避超长 int OverflowError）
            for _k, _rule in (
                (
                    "interval_minutes",
                    lambda v: isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and (not isinstance(v, float) or math.isfinite(v))
                    and v > 0,
                ),
                (
                    "escalation_cooldown_minutes",
                    lambda v: isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and (not isinstance(v, float) or math.isfinite(v))
                    and v >= 0,
                ),
                (
                    "merge_breaker_threshold",
                    lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1,
                ),
                (
                    "shutdown_drain_seconds",
                    lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
                ),
                (
                    "stuck_silence_minutes",
                    lambda v: isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and (not isinstance(v, float) or math.isfinite(v))
                    and v >= 0,
                ),
                # add-alert-self-heal-marking 5.2：自愈安静窗口合并视图校验
                # （兜底防绕过前置校验的直连调用，规则同前置）
                (
                    "self_heal_quiet_minutes",
                    lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
                ),
            ):
                if _k in admin_m and admin_m[_k] is not None and not _rule(admin_m[_k]):
                    raise ValueError(f"admin.{_k} 非法：{admin_m[_k]!r}（保存被拒绝，请修正后重试）")
            # add-spec-hooks D7：merged 视图 hooks 校验（兜底防绕过前置校验的直连调用；
            # 校验规则同前置，但作用于合并后视图，含项目级手工写入的非受管 hooks 段）
            from core.hook_engine import validate_hooks_config as _validate_hooks

            if isinstance(merged.get("hooks"), dict):
                _err = _validate_hooks(merged)
                if _err:
                    raise ValueError(f"hooks 配置非法：{_err}")
            # add-stale-code-selfheal：merged 视图校验（兜底防绕过前置校验的直连调用，
            # 与 hooks 同模式）
            scs_m = merged.get("stale_code_selfheal")
            if isinstance(scs_m, dict):
                if (
                    "enabled" in scs_m
                    and scs_m["enabled"] is not None
                    and not isinstance(scs_m["enabled"], bool)
                ):
                    raise ValueError(
                        f"stale_code_selfheal.enabled must be a boolean: {scs_m['enabled']!r}"
                    )
                if "idle_confirm_seconds" in scs_m and scs_m["idle_confirm_seconds"] is not None:
                    _sv = scs_m["idle_confirm_seconds"]
                    # 严格 int 同前置（code-review item 9b1926345dd9，运行时
                    # _stale_selfheal_positive_int 非整值浮点回退缺省）
                    if isinstance(_sv, bool) or not isinstance(_sv, int) or _sv <= 0:
                        raise ValueError(
                            f"stale_code_selfheal.idle_confirm_seconds must be a positive "
                            f"integer: {_sv!r}"
                        )
            # add-arbiter-lane：arbiter merged 视图校验（兜底防绕过前置校验的
            # 直连调用，与 stale_code_selfheal 同模式）
            arb_m = merged.get("arbiter")
            if isinstance(arb_m, dict):
                if (
                    "enabled" in arb_m
                    and arb_m["enabled"] is not None
                    and not isinstance(arb_m["enabled"], bool)
                ):
                    raise ValueError(
                        f"arbiter.enabled must be a boolean: {arb_m['enabled']!r}"
                    )
                for _akey in _ARBITER_INT_KEYS:
                    if _akey in arb_m and arb_m[_akey] is not None:
                        _av = arb_m[_akey]
                        # 严格 int（code-review item 9b1926345dd9）：运行时
                        # get_arbiter_config 经 _normalize_int_value 对非整值
                        # 浮点回退缺省，(int, float) 放行即「保存成功落盘却
                        # 永不生效」，与来源标注严格 int 判定同款收敛
                        if isinstance(_av, bool) or not isinstance(_av, int) or _av <= 0:
                            raise ValueError(
                                f"arbiter.{_akey} must be a positive integer: {_av!r}"
                            )
            # add-escalation-chain-admin-arbiter 5.3：chain merged 视图校验
            # （兜底防绕过前置校验的直连调用，与 arbiter 同模式）
            ch_m = merged.get("chain")
            if isinstance(ch_m, dict):
                for _ckey in _CHAIN_INT_KEYS:
                    if _ckey in ch_m and ch_m[_ckey] is not None:
                        _cv = ch_m[_ckey]
                        # 严格 int 同前置（code-review item 9b1926345dd9，运行时
                        # get_chain_config 非整值浮点回退缺省）
                        if isinstance(_cv, bool) or not isinstance(_cv, int) or _cv <= 0:
                            raise ValueError(
                                f"chain.{_ckey} must be a positive integer: {_cv!r}"
                            )
                if "blacklist" in ch_m and ch_m["blacklist"] is not None:
                    _cbl_m = ch_m["blacklist"]
                    if not isinstance(_cbl_m, list) or any(
                        not isinstance(item, str) or not item.strip()
                        for item in _cbl_m
                    ):
                        raise ValueError(
                            f"chain.blacklist must be a list of non-empty strings: "
                            f"{_cbl_m!r}"
                        )
        except ValueError as e:
            return fail(str(e))

    _model_patch = (
        config_patch.get("agents", {}).get("models", {})
        if config_patch.get("agents")
        else {}
    )
    _err = _validate_merged_view(merged, _model_patch)
    if _err is not None:
        # 24cea7818140：失败归因——同一校验在存量视图（不含本次 patch）上复跑，
        # 报错一致 ⇒ 失败由 config.yaml 存量非法值引发（与本次提交无关），文案
        # 标注定位指引；保存仍被拒绝（判定结果不变），仅错误文案可定位。
        try:
            _err_base = _validate_merged_view(_baseline_view, {})
        except Exception:
            _err_base = None
        if _err_base is not None and _err_base["error"] == _err["error"]:
            return fail(
                "存量配置值非法（与本次提交无关），请先修正 config.yaml 中对应键后重试："
                + _err["error"]
            )
        return _err

    # 4. 原子写回（临时文件 + rename）
    # code-review item bf73050107cc：mkdir 收进 try（与 mkstemp 同段）——目录
    # 创建失败（权限收走/被并发移除/只读挂载等）同走 fail() 结构化返回，
    # 不再以异常穿透 write_config 破坏 {ok, error} 契约
    try:
        # code-review item 0ef1001a4fd1：原子写流程收编 _atomic_write_yaml 单源
        _atomic_write_yaml(config_path, merged)
    except OSError as e:
        return fail(f"写入配置文件失败: {e}")

    return {"ok": True, "error": None, "scope": scope, "path": str(config_path)}


def write_update_mirror(mirror: str) -> dict:
    """写用户级 config.yaml 的 ``update.mirror``（设置页下载源自选）。

    与 write_config 同锁（_CONFIG_WRITE_LOCK 串行化并发读改写，防并发保存
    互覆盖丢段）、同守卫（顶层非映射拒改防整文件覆盖）、同原子写惯例
    （mkstemp + header 注释 + fsync + replace）。mirror 空串持久化为显式
    空键（= 官方直连；键缺失才回退缺省镜像通道，本函数永不删除该键，与
    实现行内注释一致）；非空值必须已过 ``core.self_update.normalize_mirror``
    校验（镜像值语义单源在引擎，本函数不重复校验只落盘）。

    Returns: {"ok": bool, "error": str|null, "mirror": str, "path": str}
    """
    # 读-改-写全程持锁（同 write_config 口径）：设置页保存与本写入并发时
    # 各自的整文件重写会互覆盖，临界区串行化后才安全
    with _CONFIG_WRITE_LOCK:
        return _write_update_mirror_locked(mirror)


def _write_update_mirror_locked(mirror: str) -> dict:
    """write_update_mirror 实现（MUST NOT 直接调用：调用方须已持锁）。"""
    import core.dashboard.data as _facade

    config_path = _facade.USER_CONFIG_PATH

    def fail(err: str) -> dict:
        return {"ok": False, "error": err, "mirror": mirror,
                "path": str(config_path)}

    # 读取与顶层守卫收编 _read_yaml_dict 单源（code-review item 4debddf906e7）
    raw, read_err = _read_yaml_dict(config_path)
    if read_err is not None:
        return fail(read_err)

    seg = raw.get("update")
    seg = dict(seg) if isinstance(seg, dict) else {}
    # 空串持久化为显式键（≠ 键缺失）：引擎 load_update_config 依赖该区分
    # ——键缺失回退缺省镜像通道（UPDATE_MIRROR_DEFAULT），显式 "" 才是
    # 官方直连。故 mirror 键永不删除，update 段写入后必非空。
    seg["mirror"] = mirror
    raw["update"] = seg

    try:
        # code-review item 0ef1001a4fd1：原子写流程收编 _atomic_write_yaml 单源
        _atomic_write_yaml(config_path, raw)
    except OSError as e:
        return fail(f"写入配置文件失败: {e}")

    return {"ok": True, "error": None, "mirror": mirror, "path": str(config_path)}


def write_update_proxy(proxy: str) -> dict:
    """写用户级 config.yaml 的 ``update.proxy``（更新网络出口代理）。

    与 write_update_mirror 同构（add-update-proxy）：同锁（_CONFIG_WRITE_LOCK
    串行化并发读改写，防并发保存互覆盖丢段）、同守卫（顶层非映射拒改防整
    文件覆盖）、同原子写惯例（mkstemp + header 注释 + fsync + replace）。
    proxy 空串持久化为显式键（= 清除代理；键缺失才回退未配置，本函数永不
    删除该键）；**不触碰 mirror 键**（design D3：代理态 mirror 缺省在读侧
    推导，写侧翻转会覆写用户显式选择）。非空值必须已过
    ``core.self_update.normalize_proxy`` 校验（校验单源在引擎，本函数不重复
    校验只落盘）。

    Returns: {"ok": bool, "error": str|null, "proxy": str, "path": str}
    """
    with _CONFIG_WRITE_LOCK:
        return _write_update_proxy_locked(proxy)


def _write_update_proxy_locked(proxy: str) -> dict:
    """write_update_proxy 实现（MUST NOT 直接调用：调用方须已持锁）。"""
    import core.dashboard.data as _facade

    config_path = _facade.USER_CONFIG_PATH

    def fail(err: str) -> dict:
        return {"ok": False, "error": err, "proxy": proxy,
                "path": str(config_path)}

    # 读取与顶层守卫收编 _read_yaml_dict 单源（code-review item 4debddf906e7）
    raw, read_err = _read_yaml_dict(config_path)
    if read_err is not None:
        return fail(read_err)

    seg = raw.get("update")
    seg = dict(seg) if isinstance(seg, dict) else {}
    # 空串持久化为显式键（≠ 键删除）：与 write_update_mirror 同形态纪律
    # ——「未配置」与「曾配置后清除」持久化形态分离，读侧语义由引擎
    # load_update_config 统一承载（"" = 不走代理）。mirror 键零触碰。
    seg["proxy"] = proxy
    raw["update"] = seg

    try:
        # code-review item 0ef1001a4fd1：原子写流程收编 _atomic_write_yaml 单源
        _atomic_write_yaml(config_path, raw)
    except OSError as e:
        return fail(f"写入配置文件失败: {e}")

    return {"ok": True, "error": None, "proxy": proxy, "path": str(config_path)}


def write_update_enabled(enabled: bool) -> dict:
    """写用户级 config.yaml 的 ``update.enabled``（自动检查开关）。

    与 write_update_mirror/write_config 同锁（整文件重写竞态：并发保存互
    覆盖）；enabled 键恒写入布尔（引擎 load_update_config 读 false 即停用
    周期检查）。"""
    with _CONFIG_WRITE_LOCK:
        return _write_update_enabled_locked(enabled)


def _write_update_enabled_locked(enabled: bool) -> dict:
    """write_update_enabled 实现（MUST NOT 直接调用：调用方须已持锁）。"""
    import core.dashboard.data as _facade

    config_path = _facade.USER_CONFIG_PATH

    def fail(err: str) -> dict:
        return {"ok": False, "error": err, "enabled": enabled,
                "path": str(config_path)}

    # 读取与顶层守卫收编 _read_yaml_dict 单源（code-review item 4debddf906e7）
    raw, read_err = _read_yaml_dict(config_path)
    if read_err is not None:
        return fail(read_err)

    seg = raw.get("update")
    seg = dict(seg) if isinstance(seg, dict) else {}
    seg["enabled"] = bool(enabled)
    raw["update"] = seg

    try:
        # code-review item 0ef1001a4fd1：原子写流程收编 _atomic_write_yaml 单源
        _atomic_write_yaml(config_path, raw)
    except OSError as e:
        return fail(f"写入配置文件失败: {e}")

    return {"ok": True, "error": None, "enabled": bool(enabled), "path": str(config_path)}

# ── 同步用户级设置到项目级（设置页项目级作用域「同步用户级设置」按钮） ──

# 页面标识 → 用户级 config.yaml 中被同步的受管键白名单（键集与各页签 onSave
# patch 一一对应）。worktree.build_artifact_paths / worktree.has_build_artifacts
# 不含——项目级键 + 误配会静默丢弃语义改动（产物判定必须由项目声明），
# 「同步用户级设置」不得覆盖进项目级（须在验证页项目作用域显式编辑）。
_SYNC_PAGE_KEYS = {
    "llm": {"llm": ["providers"]},
    "agents": {"agents": ["models"]},
    "parallel": {
        "agents": ["max_concurrent", "max_turns", "run_timeout_seconds"],
        "verify": ["planner_max_concurrent"],
    },
    "token": {
        "agents": [
            "token_budget_millions",
            # add-token-budget-escalation-tiers 3.4：预算近满收敛阈值随 token
            # 页签同步（缺此键时「同步用户级设置」会静默漏同步）
            "token_conserve_ratio",
            "daily_run_limit",
            "impl_run_budget",
            # open-impl-budget-ceiling（code-review item 9996d46ad1a9）：实现尝试
            # 预算上限随 token 页签同步——项目级 impl_run_budget 的校验上限按项目级
            # impl_run_budget_max 取值，缺此键时「同步用户级设置」会静默漏同步，
            # 项目级校验仍走旧上限
            "impl_run_budget_max",
            "verify_redo_budget",
        ],
    },
    "verify": {"verify": ["static_scope", "deps_mode", "serving_reclaim"]},
    # 收尾代码质量审查自「验证」页迁出至独立「质量」页签（键路径 verify.impl_code_review
    # 保持不变，仅换呈现位置；见 settings 页 quality 页签）。
    # add-impl-code-review-tuning：同步白名单同步扩三运行参数键（缺此步时「同步
    # 用户级设置」按钮会静默漏同步三键——功能对用户不可见）。
    "quality": {
        "verify": [
            "impl_code_review",
            "impl_code_review_timeout_sec",
            "impl_code_review_concurrency",
            # add-code-review-concurrency-and-429-resilience：全仓审查并发随
            # 质量页签同步（缺此步时「同步用户级设置」按钮会静默漏同步该键）
            "repo_code_review_concurrency",
            "impl_code_review_effort",
            # add-impl-ocr-parallel-lane：join 双档模式随质量页签同步（缺此步时
            # 「同步用户级设置」按钮会静默漏同步该键——功能对用户不可见）
            "impl_code_review_mode",
            # ocr 审查 finding#1：车道级硬超时随质量页签同步（同款理由）
            "impl_code_review_lane_timeout_sec",
        ],
        # add-code-review-auto-fix：admin.code_review_fix 段随质量页签同步
        # code-review item 46a887dedf6a：admin.code_review 段（QualityPanel onSave
        # 顶层提交的 code_review）同样随质量页签同步——缺此键时「同步用户级设置」
        # 不落 admin.code_review、「清空」也删不掉，与 code_review_fix 不对称。
        "admin": ["code_review", "code_review_fix"],
    },
    "approval": {
        "gates": ["promote_mode", "approve_mode", "spec_review_mode", "start_after_scope"]
    },
    "misc": {
        "archive": ["auto_threshold"],
        # add-knowledge-atlas-maintenance（code-review item b0f9ef662810）：知识
        # 真相源维护车道键随杂项页签同步——缺此步时「同步用户级设置」按钮会
        # 静默漏同步 audit_enabled、「清空」也删不掉项目级覆盖
        # （与 quality 页三运行参数 / join 模式的同型事故同款）
        "knowledge": ["enabled", "audit_enabled"],
    },
    "system": {
        "admin": [
            "enabled",
            "interval_minutes",
            "escalation_cooldown_minutes",
            "merge_breaker_threshold",
            "shutdown_drain_seconds",
            "bug_repair_mode",
            "stuck_silence_minutes",
            # add-alert-self-heal-marking 5.2：自愈安静窗口随系统页签同步
            "self_heal_quiet_minutes",
        ],
        # code-review item a1fa2e086d10：瞬断五键名单收编 _TRANSIENT_KEYS 单源
        "agents": list(_TRANSIENT_KEYS),
    },
}

def _pred_approve_mode(v) -> bool:
    """approve_mode 谓词（延迟 import 引 ConfigLoader.VALID_APPROVE_MODES
    单源，与 write_config 前置校验同口径；延迟 import 形态同 _pred_hhmm）。"""
    from core.config import ConfigLoader

    return v in ConfigLoader.VALID_APPROVE_MODES


def _pred_promote_mode(v) -> bool:
    """promote_mode 谓词（延迟 import 引 ConfigLoader.VALID_PROMOTE_MODES
    单源，同上）。"""
    from core.config import ConfigLoader

    return v in ConfigLoader.VALID_PROMOTE_MODES


def _pred_spec_review_mode(v) -> bool:
    """spec_review_mode 谓词（延迟 import 引 ConfigLoader.VALID_SPEC_REVIEW_MODES
    单源，与 write_config 前置校验同口径；延迟 import 形态同 _pred_promote_mode，
    code-review item 7ed7a7eef548）。"""
    from core.config import ConfigLoader

    return v in ConfigLoader.VALID_SPEC_REVIEW_MODES


def _pred_start_after_scope(v) -> bool:
    """start_after_scope 谓词（延迟 import 引 ConfigLoader.VALID_START_AFTER_SCOPES
    单源，同上；code-review item 7ed7a7eef548）。"""
    from core.config import ConfigLoader

    return v in ConfigLoader.VALID_START_AFTER_SCOPES


# 「同步用户级设置」逐键形态谓词（code-review item b4686d41625c，前身是
# fd7178c8666c 的段内复合值键白名单）：sync 以用户级文件原值构造 patch，部分
# 形态（枚举/布尔键显式 null、serving_reclaim 为 dict 但缺 enabled 布尔）能通过
# write_config 前置校验（None 视为「未提交」放行），却在 _deep_merge_managed
# 对应合并分支的形态条件处被静默跳过不落盘，键仍照常计入 synced 回执——
# fd7178c8666c / 46a887dedf6a 同款「synced 与实际落盘不一致」假成功的残余面
# （触发条件为手工编辑的用户级配置）。本表列出合并分支带形态条件的键
# （gates 四键为例外：其合并分支无形态条件、值原样落盘，登记谓词是为拦截
# write_config 视为「未提交」而放行的显式 null，见该段注释），谓词与
# 对应 _deep_merge_managed 分支同口径（逐键核对），拾取后预检不命中直接报错
# 拒绝（不剔除、不假成功）。agents.models 与 admin.code_review /
# admin.code_review_fix 不在表内：非 dict 已由 write_config 的「must be an
# object」前置守卫直接拒绝，无需本函数重复预检。
# code-review item 6061a7c0b966：错误消息串改引 ConfigLoader.VALID_* 单源
# 生成（与 write_config 主路径同写法），须在表定义时求值——core.config 不
# 反向依赖 dashboard，此处模块级 import 无环；_pred_* 延迟 import 形态不变。
from core.config import ConfigLoader

_SYNC_PAGE_APPLY_PREDICATES = {
    "verify": {
        # code-review item d8305136d3f6：两枚举词表改引 ConfigLoader.VALID_* 单源
        # （谓词与消息串同引常量，消息渲染文本与原字面量逐字一致）
        "static_scope": (
            lambda v: v in ConfigLoader.VALID_STATIC_SCOPES,
            f"must be one of {ConfigLoader.VALID_STATIC_SCOPES}",
        ),
        "deps_mode": (
            lambda v: v in ConfigLoader.VALID_DEPS_MODES,
            f"must be one of {ConfigLoader.VALID_DEPS_MODES}",
        ),
        "serving_reclaim": (
            lambda v: isinstance(v, dict) and isinstance(v.get("enabled"), bool),
            "must be an object with boolean enabled",
        ),
        "planner_max_concurrent": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
            "must be a non-negative integer",
        ),
        "impl_code_review": (
            lambda v: isinstance(v, bool),
            "must be a boolean",
        ),
        "impl_code_review_timeout_sec": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
            "must be a positive integer",
        ),
        "impl_code_review_concurrency": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
            "must be a positive integer",
        ),
        "repo_code_review_concurrency": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
            "must be a positive integer",
        ),
        "impl_code_review_effort": (
            lambda v: v in ("low", "medium", "high"),
            "must be one of ['low', 'medium', 'high']",
        ),
        "impl_code_review_mode": (
            lambda v: v in ("gate", "advisory"),
            "must be one of ['gate', 'advisory']",
        ),
        "impl_code_review_lane_timeout_sec": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
            "must be a positive integer",
        ),
    },
    "archive": {
        "auto_threshold": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
            "must be a non-negative integer",
        ),
    },
    "knowledge": {
        "enabled": (
            lambda v: isinstance(v, bool),
            "must be a boolean",
        ),
        "audit_enabled": (
            lambda v: isinstance(v, bool),
            "must be a boolean",
        ),
    },
    # code-review item b331b2c9ae73：system 页 admin 标量键补登记——合并分支
    # 带「is not None」形态条件（None = 未提交，静默跳过），用户级手工写成
    # null 的键原样构进 patch 后在此被拾取，缺登记则预检放行、合并跳过、
    # synced 回执照含该键（同款「synced 与实际落盘不一致」假成功）。谓词与
    # write_config 前置校验同口径（非 None 且类型合法）。
    "admin": {
        "enabled": (
            lambda v: isinstance(v, bool),
            "must be a boolean",
        ),
        "interval_minutes": (
            lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0,
            "must be a positive number",
        ),
        "escalation_cooldown_minutes": (
            lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0,
            "must be a non-negative number",
        ),
        "merge_breaker_threshold": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1,
            "must be a positive integer",
        ),
        "shutdown_drain_seconds": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
            "must be a non-negative integer",
        ),
        "bug_repair_mode": (
            lambda v: v in ("inplace", "derive"),
            "must be one of ['inplace', 'derive']",
        ),
        "stuck_silence_minutes": (
            lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0,
            "must be a non-negative number",
        ),
        "self_heal_quiet_minutes": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
            "must be a positive integer",
        ),
    },
    # code-review item bf995a56f571：approval 页 gates 四键补登记——gates 合并
    # 分支（_deep_merge_managed）对值无 is not None 守卫，write_config 前置
    # 校验又把 None 视为「未提交」跳过，用户级手工写成显式 null 的键原样落进
    # 项目级文件且 synced 回执照含该键（fd7178c8666c / b331b2c9ae73 同款
    # 「synced 与实际落盘不一致」假成功的残余面）。谓词与 write_config 前置
    # 枚举同口径（None 即拒绝）。
    "gates": {
        # code-review item 6061a7c0b966：四条消息串统一改引上方 ConfigLoader
        # VALID_* 单源 f-string 生成（与 write_config 主路径同写法），杜绝
        # 枚举扩充时谓词先行生效、文案先漂移
        "promote_mode": (
            _pred_promote_mode,
            f"must be one of {ConfigLoader.VALID_PROMOTE_MODES}",
        ),
        "approve_mode": (
            _pred_approve_mode,
            f"must be one of {ConfigLoader.VALID_APPROVE_MODES}",
        ),
        "spec_review_mode": (
            # code-review item 7ed7a7eef548：lambda 硬编码改命名谓词引
            # ConfigLoader.VALID_SPEC_REVIEW_MODES 单源（对齐上方 approve_mode/
            # promote_mode 的 _pred_* 写法），杜绝枚举扩充时硬编码处先漂移
            _pred_spec_review_mode,
            f"must be one of {ConfigLoader.VALID_SPEC_REVIEW_MODES}",
        ),
        "start_after_scope": (
            # code-review item 7ed7a7eef548：同上改引 VALID_START_AFTER_SCOPES
            _pred_start_after_scope,
            f"must be one of {ConfigLoader.VALID_START_AFTER_SCOPES}",
        ),
    },
    # code-review item 9b8155dd0c64：system 页 agents 瞬断五键补登记——瞬断
    # 合并分支此前无 None 守卫，用户级手工写成 null 的键经 sync 原样落进项目级
    # 文件且 synced 回执照含该键（bf995a56f571 / b331b2c9ae73 同款「synced 与
    # 实际落盘不一致」假成功的 agents 段残余面），表注释宣称的「预检不命中
    # 直接报错拒绝」契约在 agents 段不成立。谓词与 get_transient_config 归一
    # 化 / merged 视图校验同口径（schedule 为 str、四数值键为非负数非 bool，
    # 消息串逐字对齐 merged 校验文案）。
    # code-review item 39f246a24c08：四数值键谓词收紧为「有限且整值」——
    # 运行时归一化对非整值浮点（2.5）与非有限浮点（.inf/.nan）一律回退
    # 缺省，预检放行即 sync 假成功；与 merged 校验/来源标注三层同款。
    # agents 标量键（parallel/token 页 max_concurrent 等九键）不登记：其显式
    # null 已由 _AGENTS_MERGE_KEYS 合并循环的 is not None 守卫视为未提交
    # 不落盘（code-review item 98e14b733859——原豁免依据「merged 视图逐键
    # 400 拒绝」对 token_conserve_ratio（校验带 is not None 前置）与
    # max_same_cause_redispatches（merged 视图无分支）两键不成立，null 曾
    # 穿透落盘；守卫落位后 null 不再进 merged，本表对 agents 标量键无拦截
    # 对象，登记属重复设防）。
    "agents": {
        "transient_backoff_schedule": (
            lambda v: isinstance(v, str),
            "must be a comma-separated seconds string",
        ),
        "transient_redispatch_delay_seconds": (
            lambda v: _is_finite_int_valued_number(v) and v >= 0,
            "must be a non-negative number",
        ),
        "transient_break_threshold": (
            lambda v: _is_finite_int_valued_number(v) and v >= 0,
            "must be a non-negative number",
        ),
        "transient_break_window_seconds": (
            lambda v: _is_finite_int_valued_number(v) and v >= 0,
            "must be a non-negative number",
        ),
        "transient_break_cooldown_seconds": (
            lambda v: _is_finite_int_valued_number(v) and v >= 0,
            "must be a non-negative number",
        ),
    },
}

def _pred_hhmm(v) -> bool:
    """run_at 谓词（延迟 import，与合并分支内局部 import 同款）。"""
    from core.config import ConfigLoader

    return ConfigLoader.is_valid_hhmm(v)


# code-review item 002d3c8a7fb0：sync 以整段子 dict 构 patch 的键
# （verify.serving_reclaim / admin.code_review / admin.code_review_fix），
# _deep_merge_managed 对应合并分支只应用表内白名单子键——段内未知键、
# 显式 null 不落盘，synced 回执若原样返回构造 patch 即虚报已同步
# （fd7178c8666c / 46a887dedf6a / b331b2c9ae73 同款「synced 与实际落盘
# 不一致」假成功的残余面）。谓词与对应合并分支逐键同口径，synced 回执
# 按本表裁剪（在 write_config 之后裁：已知子键非法值仍由其前置校验
# 直接拒绝，不改变「不剔除、不假成功」语义）。其余受管键均为标量键或
# 整体替换（llm.providers / agents.models），回执天然与落盘一致，不入表。
_SYNC_DICT_SUBKEY_APPLY = {
    ("verify", "serving_reclaim"): {
        "enabled": lambda v: isinstance(v, bool),
    },
    ("admin", "code_review"): {
        "enabled": lambda v: isinstance(v, bool),
        "max_files": lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
        "scope": lambda v: v in ("window", "full"),
        "stall_alert_minutes": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0
        ),
        "run_at": _pred_hhmm,
        # narrow-review-fix-loop：台账准入两档（defect 缺省 | all 兼容旧口径），
        # 谓词与合并分支逐键同口径（本表单源）
        "ledger_admission": lambda v: v in ("defect", "all"),
        # add-review-full-cadence 3.1：全仓兜底周期（非负整数——正整数天数
        # 或 0=关闭；bool 是 int 子类显式排除），谓词与写侧前置校验同口径
        "full_every_days": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0
        ),
    },
    ("admin", "code_review_fix"): {
        "enabled": lambda v: isinstance(v, bool),
        "batch_size": lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
        "targeted_retry_max": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5
        ),
        "targeted_regression": lambda v: isinstance(v, bool),
        # code-review item 63cd90ee7a6d：severity 门限三键随嵌套合并分支补齐
        # 登记（谓词与合并分支逐键同口径），synced 回执不再静默少三键
        "min_immediate_severity": lambda v: v in ("critical", "major", "minor", "info"),
        "minor_batch_cadence": (
            lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0
        ),
        "severity_batch_gate_enabled": lambda v: isinstance(v, bool),
    },
}

def sync_config_from_user(project_root, page: str) -> dict:
    """把用户级 config.yaml 中 page 页签对应的受管键覆盖写入项目级配置。

    以用户级文件原始值为 patch 源（read_config 的回显含缺省填充，会把用户级
    未显式配置的键也一并覆盖成缺省值），经 write_config 走完整的前置校验 +
    受管键合并 + 原子写盘——非受管键与其它页签的设置值不受影响。
    读用户级文件、构造 patch、写入全程持 _CONFIG_WRITE_LOCK（与 write_config /
    clear_project_page_keys 同锁，锁内经 write_config 的持锁实现
    _write_config_locked 落盘）。

    Args:
        project_root: 项目根路径
        page: 页面标识（_SYNC_PAGE_KEYS 键）

    Returns: {"ok": bool, "error": str|null, "synced": {...}|None, "path": str}
    """
    if page not in _SYNC_PAGE_KEYS:
        return {"ok": False, "error": f"未知页面标识: {page}", "synced": None, "path": None}

    import core.dashboard.data as _facade

    # 读-构-写全程持 _CONFIG_WRITE_LOCK（code-review item c0f2467c8462）：原实现
    # 在锁外读取用户级 config.yaml 构造 patch 后才进 write_config（锁在其内部
    # 才获取），用户在另一页签并发保存用户级配置时，本函数会基于旧快照把过期
    # 值写入项目级（TOCTOU）。锁为非可重入 threading.Lock，故锁内改调
    # _write_config_locked（其契约即「调用方须已持锁」，实现与 write_config
    # 相同）；不得改调 write_config——内部重复取锁会死锁。调用方为 HTTP 路由，
    # 不持本锁，无重入风险。
    with _CONFIG_WRITE_LOCK:
        # 读用户级原始文件（raw dict，不做缺省填充）：用户级未显式配置的键不
        # 覆盖。读取与顶层守卫收编 _read_yaml_dict 单源（code-review item
        # 4debddf906e7；差异化前缀「读取用户级配置失败」经 err_prefix 保留，
        # b11d30931a75 顶层非 dict 拒绝语义不变——不再静默按空配置处理，避免
        # 「用户级配置中该页面没有已设置的值」掩盖顶层已损坏的真实原因）
        user_raw, read_err = _read_yaml_dict(
            _facade.USER_CONFIG_PATH, err_prefix="读取用户级配置失败"
        )
        if read_err is not None:
            return {
                "ok": False,
                "error": read_err,
                "synced": None,
                "path": str(_facade.USER_CONFIG_PATH),
            }

        section_map = _SYNC_PAGE_KEYS[page]
        patch = {}
        for section, keys in section_map.items():
            sec_raw = user_raw.get(section)
            if sec_raw is None:
                continue  # 用户级未配置该段：本页无可同步值，跳过（不写空覆盖）
            if not isinstance(sec_raw, dict):
                # code-review item fd7178c8666c：段存在但形态脏（如 verify: true）
                # 不能静默跳过——该段会被无声略去而其余段照常 sync 返回 ok，同款
                # 「synced 与实际落盘不一致」假成功，直接报错拒绝。
                return {
                    "ok": False,
                    "error": f"{section} must be an object: {sec_raw!r}",
                    "synced": None,
                    "path": str(_facade.USER_CONFIG_PATH),
                }
            picked = {k: sec_raw[k] for k in keys if k in sec_raw}
            # 逐键可应用性预检（口径见 _SYNC_PAGE_APPLY_PREDICATES 表注释）：形态
            # 不符直接报错拒绝，而非照常计入 synced 回执虚报已同步
            for _pk, _pv in picked.items():
                _pred = _SYNC_PAGE_APPLY_PREDICATES.get(section, {}).get(_pk)
                if _pred is not None and not _pred[0](_pv):
                    return {
                        "ok": False,
                        "error": f"{section}.{_pk} {_pred[1]}: {_pv!r}",
                        "synced": None,
                        "path": str(_facade.USER_CONFIG_PATH),
                    }
            if picked:
                patch[section] = picked

        if not patch:
            return {
                "ok": False,
                "error": "用户级配置中该页面没有已设置的值，无可同步内容",
                "synced": None,
                "path": str(_facade.USER_CONFIG_PATH),
            }

        result = _write_config_locked(project_root, patch, scope="project")
        if result["ok"]:
            # code-review item 002d3c8a7fb0：synced 回执按 _deep_merge_managed 实际
            # 应用口径逐键裁剪整段子对象（段内未知键、显式 null 不落盘，原样回执
            # 即虚报已同步）。裁剪在 write_config 成功后进行，不影响其前置校验
            # （已知子键非法值仍被直接拒绝，不剔除、不假成功）。
            for _sec, _keys_patch in patch.items():
                # list() 拷贝迭代：下方显式 null 裁剪会在迭代中删键
                for _pk in list(_keys_patch):
                    _sub_apply = _SYNC_DICT_SUBKEY_APPLY.get((_sec, _pk))
                    if _sub_apply is not None and isinstance(_keys_patch[_pk], dict):
                        _keys_patch[_pk] = {
                            _sk: _sv
                            for _sk, _sv in _keys_patch[_pk].items()
                            if _sk in _sub_apply and _sub_apply[_sk](_sv)
                        }
                    # code-review item b2d71ba3d9f9：agents 标量键显式 null 已由
                    # _AGENTS_MERGE_KEYS 合并循环 is not None 守卫视为未提交不落盘
                    # （预检对 agents 标量键无登记、write_config 前置校验对 None
                    # 放行），回执照含该键即「已同步」假成功——fd7178c8666c /
                    # b331b2c9ae73 / 002d3c8a7fb0 同款 synced 与实际落盘不一致
                    # 残余面，按合并守卫同口径剔除
                    elif (
                        _sec == "agents"
                        and _pk in _AGENTS_MERGE_KEYS
                        and _keys_patch[_pk] is None
                    ):
                        del _keys_patch[_pk]
                    # code-review item 221ee6812398：llm.providers 显式 null 同款
                    # ——合并分支 is not None 守卫不落盘，回执按同口径剔除
                    elif (
                        (_sec, _pk) == ("llm", "providers")
                        and _keys_patch[_pk] is None
                    ):
                        del _keys_patch[_pk]
            # code-review item a91bff3698ea：裁剪后整段空 dict（如用户级 llm 段
            # 仅 providers: null，del 后残留 {"llm": {}}）= 该段实际未落盘任何
            # 键，synced 回执照含空段即向调用方虚报该段已同步（fd7178c8666c /
            # b2d71ba3d9f9 / 002d3c8a7fb0 同款「synced 与实际落盘一致」口径）。
            # patch 段仅在 picked 非空时构造，空段必为上方显式 null 裁剪产物；
            # list() 拷贝迭代以支持迭代中删段
            for _sec in list(patch):
                if not patch[_sec]:
                    del patch[_sec]
        return {
            "ok": result["ok"],
            "error": result.get("error"),
            "synced": patch if result["ok"] else None,
            "path": result.get("path"),
        }


def clear_project_page_keys(project_root, page: str) -> dict:
    """从项目级 config.yaml 删除 page 页签对应的受管键（「清空」按钮）。

    项目级不再显式覆盖这些键后，用户级配置/内置默认值自然生效（sources 回
    "user"）——与「同步用户级设置」互补：同步=显式对齐，清空=取消项目级覆盖。
    删空的 section 整段移除；非受管键与其它 section 原样保留；原子写盘。

    Args:
        project_root: 项目根路径
        page: 页面标识（_SYNC_PAGE_KEYS 键）

    Returns: {"ok": bool, "error": str|null, "cleared": dict|None, "path": str}
        cleared = 实际删除的键（{section: {key: 原值}}），None = 项目级文件不存在
        （本来就没有覆盖，幂等 no-op）。
    """
    if page not in _SYNC_PAGE_KEYS:
        return {"ok": False, "error": f"未知页面标识: {page}", "cleared": None, "path": None}

    import core.dashboard.data as _facade

    config_path = Path(project_root) / ".fenix" / "config.yaml"
    fail = lambda err: {"ok": False, "error": err, "cleared": None, "path": str(config_path)}

    # 入口探测容错（code-review item a6c5c098c15c，与 spec_archive.py 归档
    # 入口探测同族口径）：pathlib exists() 仅吞 ENOENT/ENOTDIR，EACCES/EIO
    # 上抛会穿出「以返回 dict 报错」形态——按本函数既有 fail() 形态降级
    # （文案对齐 _read_yaml_dict 的 err_prefix 缺省值）。
    try:
        path_present = config_path.exists()
    except OSError as e:
        return fail(f"读取现有配置失败: {e}")
    if not path_present:
        return {"ok": True, "error": None, "cleared": None, "path": str(config_path)}

    # 读-改-写全程持锁（code-review item 7d24ff72b5ca）：与 write_config 共用
    # _CONFIG_WRITE_LOCK——用户在设置页同时点「清空」与另一页签「保存」时，两侧
    # 各自基于 raw 快照整文件写回，后落盘者会覆盖先落盘者（save 的键被 clear 的
    # 旧快照抹掉，或 clear 的删除被 save 的旧快照写回）。写路径低频，锁内仅多出
    # yaml 读写，无重入风险（调用方为 HTTP 路由，不持本锁）。
    with _CONFIG_WRITE_LOCK:
        # 读取与顶层守卫收编 _read_yaml_dict 单源（code-review item
        # 4debddf906e7；3fc70edaec8c 顶层非 dict 拒绝语义不变：循环无键可删、
        # cleared 为空的「没有可清空键」假成功不得回归）
        raw, read_err = _read_yaml_dict(config_path)
        if read_err is not None:
            return fail(read_err)

        cleared = {}
        for section, keys in _SYNC_PAGE_KEYS[page].items():
            sec_raw = raw.get(section)
            if not isinstance(sec_raw, dict):
                continue
            removed = {k: sec_raw.pop(k) for k in keys if k in sec_raw}
            if removed:
                cleared[section] = removed
                if not sec_raw:
                    raw.pop(section)  # section 删空整段移除，不留空 mapping

        if not cleared:
            # 没有可删的键：不重写文件（保留原文件 mtime，避免无意义触碰配置热更新）
            return {"ok": True, "error": None, "cleared": {}, "path": str(config_path)}

        try:
            # code-review item 0ef1001a4fd1：原子写流程收编 _atomic_write_yaml
            # 单源（前置已保证 config.yaml 存在、父目录必然在，ensure_dir=False
            # 维持原「不 mkdir」行为，不借收编统一）
            _atomic_write_yaml(config_path, raw, ensure_dir=False)
        except OSError as e:
            return fail(f"写入配置文件失败: {e}")

    return {"ok": True, "error": None, "cleared": cleared, "path": str(config_path)}


# ── add-agent-model-quick-assign：快速分配（整体覆盖全部 Agent 角色模型分配）──


def _source_provider_defs(source_scope) -> list:
    """解析快速分配的 provider 定义来源作用域（design D3，task 1.2）。

    source_scope（已由路由层校验形态）：
    - {"scope": "user"} → 用户级 raw config 的 llm.providers（原始文件值，
      与 sync_config_from_user 的「raw 不做缺省填充」口径同源——补齐目标
      需要的是完整 provider 定义本身，不是回显视图的归一形态）；
    - {"scope": "project", "project": <项目名>, "root": <项目根>} → 该项目
      read_effective_config 的 llm.providers（设置页当前作用域看到的有效
      列表，正是弹窗 provider 下拉的数据来源）。

    安全降级（spec「不因源配置缺失导致 500」）：source_scope 非 dict、scope
    未识别、项目 root 缺失、读取/解析异常、llm 段非 dict、providers 非 list、
    元素非 dict 或缺非空 name —— 一律忽略该来源/该元素返回部分结果，绝不
    抛未捕获异常；引用了源里不存在的 provider 由 quick_assign_models 的
    「无法补齐」分支给出含名字的失败，模板合法性另有 _validate_merged_view
    兜底。

    Returns: [{"name": str, ...完整定义}, ...]（内部引用共享源列表元素，
    调用方不得原地修改；补齐落盘走 deepcopy）
    """
    import core.dashboard.data as _facade

    if not isinstance(source_scope, dict):
        return []
    scope = source_scope.get("scope")
    defs = None
    if scope == "user":
        raw = {}
        try:
            if _facade.USER_CONFIG_PATH.exists():
                with _facade.USER_CONFIG_PATH.open("r", encoding="utf-8") as f:
                    loaded = yaml.safe_load(f)
            else:
                loaded = {}
        except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError):
            # 非法/不可读的用户级配置不阻断流程：按「源无可补齐定义」处理
            # （本文件无模块级 logger，静默降级——引用了缺失 provider 的目标
            # 在补齐分支单独失败并给出含名字的明确错误）
            loaded = {}
        if isinstance(loaded, dict) and isinstance(loaded.get("llm"), dict):
            defs = loaded["llm"].get("providers")
    elif scope == "project":
        root = source_scope.get("root")
        if not root:
            return []
        try:
            eff = read_effective_config(root)
            llm = eff.get("llm")
            if isinstance(llm, dict):
                defs = llm.get("providers")
        except Exception:  # noqa: BLE001 — 有效视图任何异常都按「源缺失」降级（不 500）
            defs = None
    else:
        return []
    if not isinstance(defs, list):
        return []
    # 缺 name / name 非非空 str 的元素丢弃（交由 _validate_merged_view 兜底），
    # 不因单个脏元素丢弃整份来源
    return [
        d
        for d in defs
        if isinstance(d, dict) and isinstance(d.get("name"), str) and d.get("name")
    ]


def quick_assign_models(assignment, targets, source_scope) -> dict:
    """快速分配：同一份模板整体覆盖 ConfigLoader.KNOWN_AGENT_TYPES 全部角色
    的 agents.models（add-agent-model-quick-assign task 1.1）。

    与单角色保存同语义：模板 = 角色级缺省模型（可空）+ provider+模型候选链
    （行序即回退顺序），经 serialize_models_patch 规范化（单行且无元素级
    模型 → provider 名字符串形态）。原有各角色分配被替换而非合并；不触碰
    subagent_model_override 及其他 agents/llm 键（除下方 provider 补齐）。

    Args:
        assignment: {"model"?: str, "provider": [{provider, model?}]}——路由层
            已做请求级校验（provider 非空 list、每行 provider 非空 str）。
        targets: 目标列表，元素为路由层解析后的
            {"scope": "user"} 或 {"scope": "project", "project": <名>, "root": <根路径>}。
        source_scope: provider 定义来源作用域（design D3），形态同
            _source_provider_defs 参数。

    Returns: {"ok": bool, "results": [{"scope", "project"?, "ok", "error"?, "path"?}]}
        ok = 全部目标成功；单目标失败不中断其他目标（部分成功语义）。

    锁纪律（与 sync_config_from_user 同款，code-review item c0f2467c8462）：
    多目标的读-构-写全程持 _CONFIG_WRITE_LOCK——本函数内部改调
    _write_config_locked（其契约即「调用方须已持锁」），不得改调 write_config
    （内部重复取锁死锁）。调用方为 HTTP 路由，不持本锁，无重入风险。
    """
    from core.config import ConfigLoader

    # 模板规范化：trim；角色级 model 留空/非 str 不写（serialize 也会兜底，
    # 但此处先行剪掉空串键，保证 KNOWN_AGENT_TYPES 深拷贝出的是干净模板）
    template: dict = {}
    role_model = assignment.get("model") if isinstance(assignment, dict) else None
    if isinstance(role_model, str) and role_model.strip():
        template["model"] = role_model.strip()
    rows = assignment.get("provider") if isinstance(assignment, dict) else None
    chain = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = row.get("provider")
            if not isinstance(name, str) or not name.strip():
                continue
            model = row.get("model")
            chain.append(
                {"provider": name.strip(), "model": model.strip() if isinstance(model, str) else ""}
            )
    template["provider"] = chain

    # 全部已知角色同一份模板（deepcopy 防角色间引用串改），serialize 得规范形态
    models = {role: copy.deepcopy(template) for role in ConfigLoader.KNOWN_AGENT_TYPES}
    agents_patch = {"models": ConfigLoader.serialize_models_patch(models)}
    referenced = []  # 模板引用的 provider 名，行序首次出现（去重）
    for row in chain:
        if row["provider"] not in referenced:
            referenced.append(row["provider"])

    results = []

    with _CONFIG_WRITE_LOCK:
        # 补齐源读取亦须持锁（与 sync_config_from_user 的 c0f2467c8462 修复同款
        # TOCTOU 纪律）：锁外读取会在并发保存源作用域配置时基于旧快照补齐旧
        # provider 定义（旧单价/旧模型列表）并落盘。_source_provider_defs 仅
        # 直读文件或调 read_effective_config，均不取 _CONFIG_WRITE_LOCK，锁内
        # 调用无重入风险；其内部全路径吞异常降级，不会持锁外抛。
        source_by_name = {d["name"]: d for d in _source_provider_defs(source_scope)}
        for target in targets or []:
            if not isinstance(target, dict) or target.get("scope") not in ("user", "project"):
                results.append({"scope": None, "ok": False, "error": f"未知目标: {target!r}"})
                continue
            scope = target["scope"]
            if scope == "user":
                result = _write_config_locked(None, {"agents": agents_patch}, scope="user")
                results.append(
                    {
                        "scope": "user",
                        "ok": result["ok"],
                        **({"error": result.get("error")} if result.get("error") else {}),
                        "path": result.get("path"),
                    }
                )
                continue

            name = target.get("project")
            root = target.get("root")
            proj_path = Path(root) / ".fenix" / "config.yaml" if root else None
            fail = lambda err: results.append(  # noqa: E731 — 局部小助手，同文件惯例
                {
                    "scope": "project",
                    "project": name,
                    "ok": False,
                    "error": err,
                    "path": str(proj_path) if proj_path else None,
                }
            )
            if not root or not name:
                fail(f"项目目标缺少 project/root: {target!r}")
                continue

            # 持锁读项目 raw llm.providers（design D4 步骤 1-3）：项目级写路径的
            # provider 校验只看项目 raw 合并视图，不含用户级继承——缺失须先补齐
            existing = None
            # 入口探测容错（code-review item a6c5c098c15c，与 spec_archive.py
            # 归档入口探测同族口径）：pathlib exists() 仅吞 ENOENT/ENOTDIR，
            # EACCES/EIO 上抛会穿出「以返回 dict 报错」形态——按下方 open 失败
            # 同款 fail() 降级（该目标失败、其余目标继续，部分成功语义不变）。
            try:
                proj_present = proj_path.exists()
            except OSError as e:
                fail(f"读取项目现有配置失败: {e}")
                continue
            if proj_present:
                try:
                    with proj_path.open("r", encoding="utf-8") as f:
                        loaded = yaml.safe_load(f)
                except (yaml.YAMLError, OSError, UnicodeDecodeError, RecursionError) as e:
                    fail(f"读取项目现有配置失败: {e}")
                    continue
                if isinstance(loaded, dict) and isinstance(loaded.get("llm"), dict):
                    existing = loaded["llm"].get("providers")
            # 非列表按空列表处理（design D4：交由既有校验兜底）
            existing = existing if isinstance(existing, list) else []
            existing_names = {
                d.get("name")
                for d in existing
                if isinstance(d, dict) and isinstance(d.get("name"), str) and d.get("name")
            }
            missing = [n for n in referenced if n not in existing_names]
            patch: dict = {"agents": agents_patch}
            if missing:
                unavailable = [n for n in missing if n not in source_by_name]
                if unavailable:
                    fail(
                        "provider 定义无法自动补齐（源作用域中不存在）: "
                        + "、".join(sorted(unavailable))
                    )
                    continue
                # 追加缺失定义（保留项目既有同名定义，绝不覆盖；deepcopy 防
                # 源列表元素与落盘 YAML 共享可变对象）
                patch["llm"] = {
                    "providers": existing + [copy.deepcopy(source_by_name[n]) for n in missing]
                }
            result = _write_config_locked(root, patch, scope="project")
            results.append(
                {
                    "scope": "project",
                    "project": name,
                    "ok": result["ok"],
                    **({"error": result.get("error")} if result.get("error") else {}),
                    "path": result.get("path"),
                }
            )

    return {"ok": all(r["ok"] for r in results), "results": results}
