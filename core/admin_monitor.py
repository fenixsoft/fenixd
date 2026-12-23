"""
admin_monitor.py — 轻量健康监视器（零 LLM 成本）。

daemon 内独立线程周期性读取本地数据（STATE.md、.fenix/runs/ 转录、fenix-harness.log），
按规则检测 Agent 无法自行脱困的困境信号。检测到困境且节流通过时，
回调 agent_runner 唤起 Administrator Agent（见 administrator-agent spec）。

检测规则（design D2 / admin-health-monitor spec）：
  - repeated_failures  窗口内同 spec 失败 run ≥ 阈值（默认 30 分钟 ≥3 次）
  - flapping           窗口内同 spec ready↔implementing 状态切换 ≥ 阈值（默认 10 分钟 ≥3 次）
  - stuck              implementing/testing 超 stuck_threshold_minutes 且无 run 进度
  - merge_streak       _merge_streak 已达熔断阈值仍滞留（merge-back 反复失败）
  - daemon_errors    10 分钟窗口内同指纹 ERROR 复现 ≥2 次且最近两次间隔 ≤5 分钟
  - orphaned_state    implementing/testing 无活动 run + 无存活子进程 + 无待派发
                       超 orphaned_state_threshold_minutes（缺省 15 分钟，远短于
                       stuck 的 ~160 分钟）；与 stuck 在 stuck 阈值处交接（hand-off）。
                       description 描述的是 signal 阶段；disposition pending/
                       failed/escalated 阶段由处置/升级记录承载（orphaned-state-
                       probe-calibration 1.6 阶段语义，见 _detect_orphaned_state）

节流（D2）：同 spec 同类信号在 admin.escalation_cooldown_minutes 内只唤起一次，
依据 .fenix/admin_alerts.json 中的 signal 记录与未处理升级告警。

纯本地数据、零 LLM：本模块任何路径都不调用 claude / LLM API。
"""

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import uuid
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from core.state_machine import (
    GATE_TRANSITIONS,
    VALID_TRANSITIONS,
    spec_is_parked,
)
from core.timelib import from_epoch, now_local, parse_ts

from .admin_store import (
    AdminStore,
    SIGNAL,
    ESCALATION,
    DISPOSITION,
    evidence_project,
    _fsync_parent_dir,
    _utcnow_iso,
)
from .alert_lifecycle import (
    attach_trigger,
    find_resolvable,
    find_self_healable,
    is_spec_attached_signal,
    DEFAULT_SELF_HEAL_QUIET_MINUTES,
)

# code-review a132ca295b06：family_explosion 放行 / infra 回拨的处置文本豁免
# 解析（_WAIVER_* / _RECLASSIFY_* 常量 + 纯判定）单源在 admin_monitor_text_rules，
# 本类 _apply_family_waiver / _apply_infra_reclassification 薄委托调用。
from .admin_monitor_text_rules import (
    assemble_disposition_text,
    family_waiver_granted,
    infra_reclassify_rounds,
    is_reclassify_negated,
)

# add-blocked-reverify-lane D2：env 阻塞复位判定与复位路径常量
from core.pm_engine.verification import (
    ENV_BLOCK_SIGNAL_TYPES,
    resolve_env_blocked_reset_path,
)

# evo-add-wip-defer-merge-retry-consumer 2.3：WIP 等待豁免的上限口径与周期
# 消费者（queue.py）共用同一常量——超限即「降级人工 + 豁免自动失效」单源。
from core.pm_engine.dispatch.queue import (
    WIP_DEFER_WINDOW_MINUTES,
    WIP_DEFER_MAX_ROUNDS,
    agent_worker_thread_name,
)

# code-review item a296319e8844：含 abandoned 的孤儿接管/存量迁移面 spec 终态
# 闭集单源（escalation_chain.migrate_legacy_pending 同引；词表扩展不再双处漂移）
from core.state_machine import SPEC_TERMINAL_STATUSES_ADMIN

# item 6742bdd492d8：done/pushed 归档迁出原语终态集同引单源（下方
# _TERMINAL_SPEC_STATUSES 别名改指此常量，不再独立字面量、不再漂移）。
from core.state_machine import TERMINAL_SPEC_STATUSES

# code-review item a10425b71546：run 终态判定的尾读窗口与
# core.agent_runner.liveness._TAIL_READ_WINDOW 单源对齐（64KB，覆盖携带长
# stderr 摘录的终态行），不再各写一份窗口常量继续漂移。import 失败（模块
# 加载顺序等异常态）兜底同值，不因窗口常量缺失中断本模块加载。
try:
    from core.agent_runner.liveness import _TAIL_READ_WINDOW as _RUN_TAIL_READ_WINDOW
except Exception:  # pragma: no cover - 兜底同值，仅防加载顺序异常
    _RUN_TAIL_READ_WINDOW = 64 * 1024

# evo-add-daemon-errors-provider-chain-exemption 1.1：code-fix 全候选冷却/
# 链不可用豁免条目的 marker 单源（常量定义 core/agent_runner/provider_circuit.py:166）。
# module-level try/except 与上方 liveness 同款防御：import 失败（模块加载
# 顺序异常态）兜底取 None，注册表生成器据 None 跳过该条目登记——fail-closed
# 回到现状升级方向，不回退双写字面量。
try:
    from core.agent_runner.provider_circuit import (
        MODEL_CHAIN_UNAVAILABLE_MARKER as _MODEL_CHAIN_UNAVAILABLE_MARKER,
    )
except Exception:  # pragma: no cover - 兜底跳过条目登记，仅防加载顺序异常
    _MODEL_CHAIN_UNAVAILABLE_MARKER = None

# frozen-scenario-schema-migration D3：处置后自动复位集合。
# blocked_stuck 与 env 阻塞族同语义加入自动复位：admin 处置成功
# （result=resolved/partially-resolved）且根因已修复 → 复用
# resolve_env_blocked_reset_path 既有复位路径（实现分支已合并→testing
# 直通重验，否则→ready），消除 blocked_stuck 处置成功后二次空转。
# MUST NOT 恢复任何错误业务判定——只复位阻塞态，复位守卫（frozen/
# 非 blocked）由 resolve_env_blocked_reset_path 判定。
DISPOSITION_AUTO_RESET_SIGNAL_TYPES = ENV_BLOCK_SIGNAL_TYPES + ("blocked_stuck",)


def disposition_signal_hits_auto_reset(signal) -> bool:
    """处置信号是否命中自动复位集合（fix-manual-invoke-signal-type-passthrough 2.1）。

    `signal_type` 或 `underlying_signal_type` 任一命中
    DISPOSITION_AUTO_RESET_SIGNAL_TYPES 即触发：手动唤起通道顶层恒为
    manual-intervention（store 记录/节流锚点/活动区展示语义），底层类型经
    underlying_signal_type 透传（fenixd._check_admin_invoke_requests 写入：
    请求文件 payload 直传优先——env 阻塞自动呼叫路径的升级记录 warning 级
    降噪即被标 handled、反查不可见——store 未处置记录反查兜底），复位门须
    同时感知两个字段；自动检测通道仅携带 signal_type，行为不变。
    """
    if not isinstance(signal, dict):
        return False
    return (
        signal.get("signal_type") in DISPOSITION_AUTO_RESET_SIGNAL_TYPES
        or signal.get("underlying_signal_type") in DISPOSITION_AUTO_RESET_SIGNAL_TYPES
    )

# admin-dispatch-failure-escalation D1：派发期编程错误异常类型集合——
# TypeError/AttributeError/NameError/ValueError 是代码缺陷的典型签名
# （实参不符/属性缺失/未定义名/参数构造错误），Administrator 无法修复，
# 落专用信号 admin_dispatch_programming_error（critical）供归类统计。
# ValueError 子类（JSONDecodeError/UnicodeDecodeError 等数据类瞬时问题）
# 会被归为编程错误——保守可见方向（升级总比静默原类型好），evidence 保留
# 完整异常消息供甄别。
_PROGRAMMING_ERROR_TYPES = (TypeError, AttributeError, NameError, ValueError)

# admin-dispatch-failure-escalation D2：派发失败自动重试上限（模块常量不入
# config，对齐本模块既有常量做法）。既有升级记录 retry_count 单调递增至该
# 上限后 _retry_due_dispatch_failures 不再选中，不无限重试。
DISPATCH_RETRY_MAX = 1

# admin-disposition-reschedule：中断-重派累计上限（模块常量，config
# `admin.reschedule_max` 可覆盖，非法值回落 2）。同 (spec, signal_type)
# 信号族的累计重派次数（reschedule_count，落库在 DISPOSITION 记录）超限后
# 不再自动重派、转人工升级——防止停机循环无限重派烧钱。
MAX_RESCHEDULE = 2

# evo-review-empty-product-redispatch 1.1：code-review 零产物（产物硬门拦截）
# 自动重派上限。仿 RATELIMIT_REDISPATCH_MAX（=1，core/agent_runner/
# provider_circuit.py:76）先例：模块常量不入 config；限次口径为**本 monitor
# 生命周期合计**、与既有 429 重派通道同款语义（两通道各自独立限次，但同一
# run 链 MUST NOT 被两通道叠加调度——见 _code_review_redispatched_runs）。
# 重派仍零有效行按 admin 升级信号收场，MUST NOT 无限重派（重派风暴防线）。
CODE_REVIEW_EMPTY_PRODUCT_REDISPATCH_MAX = 1

# code-review 台账 96b18b22c66c：error_salvage/重启类 writeoff 锚续审环的
# 派发轮次上限。coverage_gap 锚在写入侧自带 attempts 收口（core/agent_runner/
# maintenance_runs._maintain_coverage_gap_anchor 先例：重派收尾递增 attempts、
# 达 CODE_REVIEW_COVERAGE_GAP_MAX_RESUME 清锚并升级告警），而 error/读取失败/
# 落账异常抢救与重启旗标锚写入侧不带 attempts、不设上限——续审 run 反复零落
# 账失败（429 打死、零产物硬门拦截等锚不被抢救重写的形态）时锚恒在册，锚
# 续审每巡检周期（缺省 5 分钟）重派一次完整剩余清单审查 run，无界烧钱。
# 比照 coverage_gap 先例以锚上 attempts 计数封顶（计数位置对齐先例的锚字段
# 承载；写入侧收口在 run 收尾、消费侧派发前递增），达限清锚并发升级告警，
# 续审环与三通道止损口径一致、失败形态下有界收敛。模块常量不入 config
# （对齐本层既有做法，规避「新增配置项必须带 Dashboard UI」约束）。
CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME = 2
# 达限升级告警的 signal_type（append_if_absent 按锚 run 去重，形态对齐
# maintenance_runs 的 CODE_REVIEW_COVERAGE_GAP_UNRESOLVED_SIGNAL 先例）。
CODE_REVIEW_WRITEOFF_RESUME_UNRESOLVED_SIGNAL = (
    "code_review_writeoff_resume_unresolved"
)
# 连续早退信号的 signal_type（add-review-early-exit-takeover 2.3）：同一项目
# 连续 2 个 scheduled 全仓 run 判早退时落一条 info 信号（同日去重），把「编排
# 者分片未派完即收工」这一失效面从通用覆盖缺口里单独指出来。信号只留痕不
# 触发重派（重派由即时接管 / tick 锚消费通道负责，design D5）。
CODE_REVIEW_EARLY_EXIT_SIGNAL = "code_review_early_exit"

# admin-signal-consolidation D2：悬置强制升级的信号族（blocked_stuck + ENV 阻塞族）。
# 悬置类信号 = spec 保持 blocked 状态过久、自动处置通道已被冷却压制——此时
# 强制升级真人（突破 latest_signal 冷却）。其他信号类型（stuck/flapping/
# repeated_failures/daemon_errors…）维持既有 cooldown 节流，不得外溢。
STALLED_ESCALATION_SIGNAL_TYPES = DISPOSITION_AUTO_RESET_SIGNAL_TYPES

# ── evo-env-fix-reverify-linkage：环境修复处置的接续复位与回执落地校验 ──
# 1.2 待重评标记（复位因处置在飞互斥被跳过时登记 spec 维度标记，互斥解除
# 后的下一巡检周期重评消费——不再依赖 60 分钟 blocked_stuck 阈值兜底）。
# 仿 crossday_fp_memory 既有形态：相对 project_root 的 .fenix/ 状态文件 +
# 原子替换，daemon 重启后仍可消费。
ENV_FIX_REVERIFY_RECHECK_REL = ".fenix/admin_state/env_fix_reverify_rechecks.json"
# 2.1 处置回执句柄（预期 spec 终态 + 预期 run 类型 + 判定窗）：处置终态
# 回写与链 closed 两点写入，巡检核验 STATE 迁移或对应类型 run 派发落地。
ENV_FIX_RECEIPTS_REL = ".fenix/admin_state/env_fix_receipts.json"
# 判定窗缺省（design：10 分钟，覆盖巡检周期；窗过短与巡检周期耦合会误报）。
ENV_FIX_RECEIPT_WINDOW_MINUTES = 10
# 回执期望 run 类型 → run_id 前缀子集（词表真源 core/agent_runner/run_files.py
# RUN_ID_AGENT_PREFIXES；此处仅收落地核验所需两类，前缀改名须同源跟进）。
ENV_FIX_RECEIPT_RUN_PREFIXES = {"verify": ("verify-",), "impl": ("impl-",)}

# 默认阈值（design D2）
REPEAT_FAILURE_WINDOW_MINUTES = 30
REPEAT_FAILURE_THRESHOLD = 3
FLAPPING_WINDOW_MINUTES = 10
FLAPPING_THRESHOLD = 3
# ── daemon-error-escalation D5/D7：daemon_errors 升级口径常量 ──────
# DAEMON_ERROR_THRESHOLD 语义从「尾部物理连续条数」改为「10 分钟窗口内同指纹
# 最少复现次数」；升级还需最近两次同指纹条目间隔 ≤ MAX_GAP。全部保持模块常量
# 不进 config（规避"新增配置项必须带 Dashboard UI"约束）。
DAEMON_ERROR_THRESHOLD = 2
DAEMON_ERROR_WINDOW_MINUTES = 10
DAEMON_ERROR_RECURRENCE_MAX_GAP_MINUTES = 5
# evo-add-codefix-conn-error-cooldown 3.1：daemon_errors 指纹记账的「跨日同刻
# 复发」升级维度（design D6）。保留每指纹最近一次失败终态时刻，新失败与上次
# 跨日差在 24h±5 分钟内即升级 escalation，不受已知指纹重启冷却窗压制（2026-09
# 连续 4 天实测样本跨日时刻差 <2 秒，±5 分钟容差充裕）。模块常量不入 config
# （对齐本层既有做法，规避「新增配置项必须带 Dashboard UI」约束）。
DAEMON_ERROR_CROSSDAY_PERIOD_SECONDS = 24 * 3600
DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS = 5 * 60
# 指纹「最近失败终态时刻」记忆容量上限（实例内存防无界增长；超限淘汰最早的
# 一半）。日志尾读窗口（≤256KB）内的活跃指纹量级远低于此。
DAEMON_ERROR_FP_MEMORY_LIMIT = 512
# evo-fix-crossday-recurrence-fingerprint-normalization 2.1：跨日指纹记忆的
# 持久化状态文件（相对 project_root；仿 .fenix/admin_infra_breaker.json 既有
# 形态：实例 threading.Lock + mkstemp/fsync/os.replace 原子替换）。daemon 重启
# 后加载续用；缺失/损坏降级为日志定向回退检索，不影响主扫描。
CROSSDAY_FP_MEMORY_REL = ".fenix/crossday_fp_memory.json"
# 2.2（design D3）：定向回退检索的逐轮预算与 grep 超时。检索仅对「无记忆且
# tail 窗内次新条目未命中」的指纹触发（重启后首轮常态），预算防多新指纹同轮
# 放大 IO；超限/失败的指纹漏判方向 fail-open。
_CROSSDAY_SEARCH_MAX_PER_SCAN = 4
_CROSSDAY_SEARCH_TIMEOUT_SECONDS = 30
# 日志轮转备份上限（core/logger.py FlockRotatingFileHandler backupCount=5）：
# 回退检索的候选文件集为 fenix-harness.log 与 fenix-harness.log.1..5。
_LOG_ROTATION_BACKUPS = 5
# alert-noise-governance 3.1：指纹级重启冷却窗（模块常量不入 config，对齐本
# 层既有做法，规避「新增配置项必须带 Dashboard UI」约束）。
# 治理目标 = 重启后首扫回放：daemon 重启不清日志，首扫即命中与停机前相同
# 指纹的 ERROR——重启前已召唤过一次（记账在案），同批指纹重启后短期重复召
# 唤收益趋零（design D5）。窗内已知指纹不计满升级阈值、不召唤（INFO 留痕冷
# 却决策）；窗后复现或全新指纹照常升级（3.3）。
# 与既有节流的关系（3.3）：_throttled 按 (spec, signal_type) 做「冷却窗口内
# 已唤起 / 已有未处理升级告警」判定——它是**信号级**节流，覆盖同信号重唤起；
# 本冷却是**指纹级**补口而非替代：孪生指纹各算各的时会绕开单条信号记录的锚
# 定（同轮 3 笔 admin-global 召唤实证），且跨重启首扫的已知指纹不应再次点燃
# 召唤。两道判定并存，_throttled 语义不变。
DAEMON_ERROR_RESTART_COOLDOWN_MINUTES = 30

# ── evo-daemon-errors-selfheal-exemption 1.1：自愈签名豁免注册表 ──────
# daemon_errors 升级判据是纯形态级（同指纹+窗口内复现），不区分「daemon 自身
# 故障」与「框架自愈链路的设计内过渡态留痕」——后者自带自愈消费者，重复 ERROR
# 被升级成建议重启 daemon 的 critical 属系统性误导（家族实证：WIP 重叠 precheck
# escalate 拦截 4 天 4 条 critical，实际每次都在预算内被 wip 周期消费者自动合
# 回闭环；promotion lint 两条 ERROR 实际只召唤了一次 Administrator）。
# 注册表条目={name, component, consumer, message_prefix?, message_contains?}：
# component 等值恒为必要维度；message_prefix（前缀）与 message_contains
# （子串列表，列表内全部命中 AND）均为可选匹配键，条目缺某键即跳过该维度
# 检查（evo-provider-failure-selfheal-signatures 1.1：provider 族判别特征位
# 于消息中后段、无稳定前缀可锚，须仅以 component+message_contains 匹配）。
# 形态仿
# core/alert_lifecycle.py SELF_HEAL_SIGNAL_TYPES 既有注册表先例（模块级常量
# 单源、不入 config，规避「新增配置项必须带 Dashboard UI」约束）。
# 灰区对冲：若消费者失效成真故障，命中审计计数（_selfheal_exempt_hits /
# get_selfheal_exempt_hit_counts）+ 消费端预算超限降级人工告警兜底可见度；
# 超限后的新形态 ERROR（换签名/持续超窗）不受豁免影响仍会升级。
SELF_HEAL_ERROR_SIGNATURES = (
    {
        "name": "wip-overlap-precheck-escalate",
        "component": "worktree_manager",
        "message_prefix": (
            "Merge-back blocked by WIP overlap precheck (policy=escalate)"
        ),
        "consumer": (
            "wip 等待周期消费者/merge-only 重试 Timer 自动合回"
            "（_recheck_wip_deferred_merges/_retry_merge_back_only，预算"
            "90 分钟窗口/6 轮，超限降级人工告警）"
        ),
    },
    {
        "name": "promotion-lint-failed",
        "component": "pm_engine",
        "message_prefix": "Promotion lint failed",
        "consumer": (
            "promotion 恢复节拍自动重试 lint；长期停摆由每日龄期盘点"
            "（self_review._unhandled_escalation_aging）兜底可见"
        ),
    },
    # ── evo-provider-failure-selfheal-signatures 2.1：provider 链失败签名族 ──
    # provider 一次瞬断（欠费 402 / 限流 429 / 模型下线 / 全候选冷却）会在
    # runner 层留下数条 0-rounds ERROR；判别特征位于消息中后段、无稳定前缀
    # 可锚，故按组件拆条并以 message_contains 双子串 AND 锚定：
    #   1) latency.format_latency_summary 自身生成的稳定无样本文案；
    #   2) provider 标记子串。裸数字 402/429 MUST NOT 单独作锚——匹配发生在
    #      指纹归一化前的原文上，run-id 内嵌 epoch 时间戳（实证形态
    #      `run code-fix-1795986223`）可撞出相同数字段造成假豁免，数字标记
    #      必须带上下文 token（API Error 402 / Insufficient Balance）。
    # 「0 rounds」与 provider 标记缺一不豁免：rounds>0 的真实产品缺陷失败
    # （design 误豁免防线）与 daemon 自身故障形态均不含完整组合。
    # 自愈消费者：provider 冷却窗过期（如 bigmodel 300s 冷却）后候选环回退
    # 重派自动命中下一候选；持续全败由命中审计计数与消费端预算超限降级人工
    # 告警兜底可见（母 spec 灰区对冲沿用）。
    *(
        {
            "name": f"provider-failure-{component}-{slug}",
            "component": component,
            "message_contains": [
                "0 rounds（无 API 往返样本）",
                marker,
            ],
            "consumer": (
                "provider 冷却窗过期（402/429/过载）后候选环回退派命中下一候选；"
                "持续全败由命中审计计数"
                "（get_selfheal_exempt_hit_counts）与消费端预算超限降级"
                "人工告警兜底可见"
            ),
        }
        for component in ("code-fix", "fenixd")
        for marker, slug in (
            ("Insufficient Balance", "insufficient-balance"),
            ("API Error 402", "api-402"),
            ("API Error 429", "api-429"),
            ("unrecognized_model", "unrecognized-model"),
            ("model-chain-unavailable", "model-chain-unavailable"),
        )
    ),
    # ── evo-add-daemon-errors-provider-chain-exemption 1.1：两条补全条目 ──
    # 追加在 provider 族之后（design：对同时含双形态 marker 的复合消息新旧
    # 条目均判豁免、结论一致无行为冲突；既有 12 条条目与匹配函数零改动）。
    # ① code-fix 全候选冷却/链不可用（11-27 指纹 2bfb500f 实测形态）：ERROR
    #    行只含 [model-chain-unavailable]、不含「0 rounds（无 API 往返样本）」
    #    文案，provider 族「0 rounds+provider 标记」双 marker AND 不命中——
    #    本条仅以 marker 单锚匹配（该 marker 仅由候选环耗尽/链分配失效路径
    #    注入，marker-only 形态实证为链耗尽自愈留痕，design 风险节已裁）。条
    #    目登记以 message_contains 全真值为门：marker import 兜底为 None 时
    #    跳过登记（fail-closed 回到现状升级），不回退双写字面量。
    # ② evo 产物缺失 0-rounds 死（11-28 指纹 5035139b 实测形态）：ERROR 行含
    #    「产物文件未写出」+「0 rounds（无 API 往返样本）」、无任何 provider
    #    标记（402 在外层归因、不在 ERROR 行内）。禁用裸「0 rounds」作锚：
    #    10/20/100 rounds 均含该子串会误豁免真失败，必须用完整稳定文案
    #    （core/agent_runner/latency.py:373 生成形态）；「产物文件未写出」
    #    出点 core/evolution.py:3258 ContractError。
    *(
        entry
        for entry in (
            {
                "name": "codefix-chain-unavailable-marker-only",
                "component": "code-fix",
                "message_contains": [_MODEL_CHAIN_UNAVAILABLE_MARKER],
                "consumer": (
                    "provider 切换冷却 300s（PROVIDER_SWITCH_COOLDOWN_SECONDS，"
                    "core/agent_runner/provider_circuit.py:45）过期后候选环"
                    "回退重派命中下一候选；code-fix 编排链重投递由 "
                    "core/code_fix.py:6141 _resubmit 承接；持续全败由命中"
                    "审计计数（get_selfheal_exempt_hit_counts）兜底可见"
                ),
            },
            {
                "name": "evo-product-missing-zero-rounds",
                "component": "fenixd",
                "message_contains": [
                    "产物文件未写出",
                    "0 rounds（无 API 往返样本）",
                ],
                "consumer": (
                    "evo 水位不推进 → 下一自进化检查点自动重试"
                    "（fenixd.py:6695-6701 _evolution_worker）；真契约失败"
                    "（rounds>0）不含完整组合不受豁免，防过宽沿用母 spec"
                    "灰区对冲"
                ),
            },
        )
        if all(entry["message_contains"])
    ),
)


def _match_selfheal_signature(component, message):
    """豁免签名匹配（1.1）：component 等值 + 可选前缀/子串匹配，命中返回条目或 None。

    匹配序（evo-provider-failure-selfheal-signatures 1.1）：component 等值
    → message_prefix（有键才查，sig.get 缺省语义；provider 族条目无前缀可锚，
    直取键会 KeyError 打崩 _detect_daemon_errors 逐行匹配）→ message_contains
    逐项 ``in``（有键才查，列表内全部命中才豁免，AND 语义防单值误豁免）。
    两可选键均缺省的既有两条条目行为回归零变化。匹配输入为指纹归一化前的
    原始 message（_normalize_error_message 仅用于指纹计算，不影响本匹配）。
    纯函数零副作用，供 _detect_daemon_errors 升级 append 前调用。
    """
    comp = str(component or "")
    msg = str(message or "")
    for sig in SELF_HEAL_ERROR_SIGNATURES:
        if comp != sig["component"]:
            continue
        prefix = sig.get("message_prefix")
        if prefix is not None and not msg.startswith(prefix):
            continue
        contains = sig.get("message_contains") or ()
        if not all(substr in msg for substr in contains):
            continue
        return sig
    return None


STUCK_GRACE_MINUTES = 10  # run 文件 mtime 距现在小于此值视为"有进度"，不算卡死
RESTART_REQUEST_TIMEOUT_MINUTES = 10  # restart_request 超时未清除 → 重启失败 → 升级

# spec 终态集（fix-escalation-chain-watchdog-yield-gaps 2.3：deferred 件信号
# 收口判定——spec 迁移终态即底层闭环，看护扫描仅清条目不重派）。词表单源 =
# core.state_machine.SPEC_TERMINAL_STATUSES_ADMIN（item a296319e8844：与
# escalation_chain.migrate_legacy_pending 同引，含 abandoned 的孤儿接管/
# 迁移面终态闭集，扩展不再各自漂移）；旧名保留，存量引用不受影响。
_SPEC_TERMINAL_STATUSES = SPEC_TERMINAL_STATUSES_ADMIN

# admin-signal-consolidation D2：blocked 悬置强制升级阈值（模块常量不入 config，
# 对齐本模块既有常量做法，规避"新增配置项必须带 Dashboard UI"约束）。
# 悬置时长口径 = now − spec.updated（spec 保持同一 blocked 状态的时长），
# 不是信号记录 first_seen（后者含 max(cooldown,15) 阈值延迟，会晚一小时余才触发）。
STALLED_ESCALATION_MINUTES = 120

# ── 孤儿状态探测（add-control-plane-silent-failure-guards D5）──────────
# 无驱动判定中「run 文件 mtime 距现在小于此值视为有活动」的宽限窗：120s 与
# event_bus._ready_has_live_child 的 120s 存活探测口径一致——长 run 一定在
# 持续写 run 文件（有进度），mtime 超宽限 + 无存活子进程才是真无驱动。
ORPHANED_RUN_GRACE_SECONDS = 120
# in-process 验证活性窗口（evo-inprocess-verify-activity-signal 1.1）：
# .fenix/verify-progress/<spec>.json（verify_engine._write_progress 起跑/逐
# 场景原子写）mtime 落入本窗内视为验证在飞。**独立于 ORPHANED_RUN_GRACE_
# SECONDS（120s）**：进度文件按逐场景节奏写，单场景可跑 4-5 分钟（2026-10-02
# cimbar-airgap-transfer 实测批间隔），沿用 120s 会把「正在长跑」误判为停滞
# （假阴性）。缺省 900s = 对齐 DEFAULT_ORPHANED_STATE_THRESHOLD_MINUTES
# （15 分钟）×60，与孤儿阈值同量级——超窗即恢复既有判定口径，残留 mtime
# 不构成长期豁免。
INPROCESS_VERIFY_ACTIVITY_WINDOW_SECONDS = 900
# 阈值缺省：15 分钟 = 3 个 admin.interval_minutes(5) 巡检周期（design D5，
# 与巡检周期整数倍对齐避免漏检），远短于 stuck（run_timeout+600s ≈ 160 分钟）。
DEFAULT_ORPHANED_STATE_THRESHOLD_MINUTES = 15
# stuck 阈值兜底缺省：_cfg_float 在键缺失/值非法时的回退值取与正常口径同量级的
# 160 分钟（= config.effective_stuck_threshold_seconds 脏配置回退 STUCK_FALLBACK_
# SECONDS 9600s/60），而非 0——0 会让 elapsed <= threshold 判定形同虚设（仅剩
# mtime 宽限与进程/进度反证约束即提前误报 stuck），并使 _detect_orphaned_state
# 的 stuck 交接（stuck_threshold > 0 分支）静默失效、长悬置 spec 双信号双召唤。
DEFAULT_STUCK_THRESHOLD_MINUTES = 160.0

# family_explosion 放行 / infra 回拨的处置文本豁免解析（_WAIVER_* /
# _RECLASSIFY_* 常量与纯文本判定）已抽至 core/admin_monitor_text_rules.py
# （code-review a132ca295b06）：纯函数模块，零副作用、零状态；本模块
# _apply_family_waiver / _apply_infra_reclassification 保留薄委托，
# 落位/日志/pm_engine 回拨等副作用仍在此处。

# 「写入即待唤起」信号的终态守卫：spec 已达这些状态时不再唤起 Administrator
# （done/pushed 之后族谱不可能再派生，困境实质已消失）。
# item 6742bdd492d8 单源化：改指 state_machine.TERMINAL_SPEC_STATUSES
# （= (SpecStatus.DONE, SpecStatus.PUSHED)，值与原字面量逐一同），本名保留
# 为模块内别名（使用点语义零变化，手法同上方 _SPEC_TERMINAL_STATUSES）。
_TERMINAL_SPEC_STATUSES = TERMINAL_SPEC_STATUSES


def _is_fixture_project(project_root) -> bool:
    """项目是否带 fixture:true 标记（alert-noise-governance 5）。

    权威源 = dashboard.yaml 项目条目（fix-fixture-project-alert-noise 落地，
    core/dashboard/registry.py Registry.discover 只读消费，本模块不改动该文
    件）。函数内延迟导入：registry 仅依赖 stdlib+yaml，无反向依赖环，延迟
    是为避免加载序副作用（对齐本模块 ConfigLoader 的延迟导入风格）。

    fail-open（design D4）：registry 读取异常 / 项目不在册 / 标记非布尔真，
    一律按非夹具处理——MUST NOT 因标记异常让召唤/摘要失效。
    """
    try:
        from core.dashboard.registry import Registry

        root = str(Path(project_root).resolve())
        for p in Registry().discover():
            if p.get("path") == root:
                return p.get("fixture") is True
    except Exception:
        return False
    return False


# fixture 判定实例级备忘的 TTL 秒（code-review item 9427d41c85ef）：夹具标记
# 实践中静态（dashboard.yaml 项目条目），TTL 内同项目根复用首次解析结果；
# 配置改动最多延迟一个 TTL 生效（巡检周期分钟级，可接受）。
_FIXTURE_PROJECT_MEMO_TTL = 300.0

# ── dispatch_stalled 前提复核（陈旧快照守卫，2026-09-17 事故）────────────
# dispatch_stalled 是**快照式**信号：pm_engine 在巡检瞬间把「ready 滞留」这一
# 事实写进 store，AdminMonitor 在后续巡检里逐条摄取兑现。二者之间存在最长一个
# 巡检周期（admin.interval_minutes）的滞后，且一旦 store 内积压多条，滞后期还会
# 被串行摄取的阻塞时长叠加。若该 spec 在窗口内已被正常派发／推进，积压记录携带
# 的「ready 滞留」前提就已被事实推翻——照旧唤起只会得到一个「已恢复、无需处置」
# 的空转 admin run（每次数美元 + 占据 admin worker 槽）。
#
# 实证（2026-09-17）：'evo-orphaned-state-probe-calibration' 的 dispatch_stalled
# 记录写于 18:25:31Z（队列老化窗口内的假就绪滞留误报），spec 已于 19:52:22Z 被
# 正常派发、20:16:20Z 该积压记录才被兑现唤起（此时 implementer run 正在产流），
# 20:26:00Z run 成功收工——唤起时刻前提已被推翻 24 分钟，处置结论只能是空转。
#
# 守卫口径：仅在「该信号的困境前提 = spec 处于 ready」时复核——spec 当前状态
# 已非 ready（implementing/testing/implemented/blocked/…）即视为前提被覆盖，
# 标记 escalated 跳过（与终态守卫同款「核销而非丢弃」，记录保留可审计）。
# ready 当且仅当 status 字段字面等于 "ready"：未知/缺失一律按前提未被推翻处理
# （fail-open，宁多唤起一次也不掩真阳性）。
_STALL_PREMISE_READY = "ready"
# 前提复核适用的信号类型：仅 dispatch_stalled。其余「写入即待唤起」类信号
# （family_explosion / verify_contract_* / inconclusive_loop / stash_pop_conflict /
# verify_uniform_failure）的困境前提与 ready 状态无关，各有自身的守卫逻辑，
# 一律不参与本复核。
_STALL_PREMISE_SIGNAL_TYPES = ("dispatch_stalled",)

# 信号 → 严重度/建议处置
SIGNAL_SEVERITY = {
    "repeated_failures": "major",
    "flapping": "major",
    "stuck": "major",
    "merge_streak": "critical",
    "blocked_stuck": "critical",
    "daemon_errors": "critical",
    "family_explosion": "major",
    "dispatch_stalled": "major",
    "verify_contract_missing": "major",
    # add-verdict-credibility-gate / design D6：连续 blocked-env 达阈值唤起
    # Administrator 核查验证环境（repeated_failures/stuck/blocked_stuck 三层
    # 检测口径均实证错过该故障形态，独立升级通道不依赖它们）。
    "inconclusive_loop": "major",
    # fix-verify-contract-signal-semantics B：契约有效 + 用户显式覆盖确认的重起草信号
    "verify_contract_redraft": "major",
    # add-test-regression-tab 增强：契约有效但缺 regression 段时，UI 请求 AI 仅补段
    # （区别于 verify_contract_missing 的整契约起草——该场景契约本身有效，只缺段）。
    "verify_regression_missing": "major",
    # code-review item 82ed15325904：env 阻塞族（ENV_BLOCK_SIGNAL_TYPES，本模块
    # DISPOSITION_AUTO_RESET_SIGNAL_TYPES 组成部分）与 SIGNAL_RECOMMENDATION 对齐
    # 显式收录。当前主链路（pm_engine 直写 store + 处置重建）不经 _make_signal
    # 构造该类型，且缺省回退恰为 major、行为不变——补录消除表不对称：未来
    # 任何路径经 _make_signal 构造时严重度不再依赖 .get 缺省的巧合一致。
    "verify_env_blocked": "major",
    # fix-artifact-paths-hardcoded-default D3：merge-back WIP 重叠闸门检出产物
    # 配置未裁决（has_build_artifacts 缺省或 true 配空路径），呼叫 Administrator
    # 起草产物路径配置——与 verify_contract_missing 同级（配置缺口，需人工/起草
    # 落地，未裁决时产物会被当语义内容处理）。
    "build_artifact_paths_missing": "major",
    # fix-mergeback-stashpop-silent-loss D1：pop 冲突自愈丢弃的用户改动，
    # 内容找回需人工核对（stash 栈 + 逐文件 git show），major 级。
    "stash_pop_conflict": "major",
    # evo-merge-back-wip-overlap-gate D1：merge-back 前主树 WIP 与分支改动重叠，
    # 按显式配置的阻塞策略中止合并（主树零污染）——需人工处置重叠改动后放行，
    # major 级（阻塞是前置拦截、非 merge 失败，低于 critical）。
    "mergeback_wip_overlap": "major",
    # evo-merge-back-spec-dir-inflight-guard D1a/D2：spec 目录在飞编辑顺延超限——
    # 停止自动重试（有界顺延耗尽），等待人工提交 spec 目录后复位放行。
    # 等同 WIP 重叠阻塞（major）：非 critical（非全链路瘫痪）、非 minor（阻塞
    # 单 spec merge-back）。由上述 STORED_SIGNAL_TYPES 收录，admin_monitor
    # 摄取唤起 Administrator。
    "mergeback_spec_dir_inflight_stuck": "major",
    # evo-add-wip-defer-merge-retry-consumer 2.1：WIP 延迟合回等待超限降级——
    # 周期消费者停止自动 merge-only 重试后的人工处置出口（窗口 90 分钟/轮数
    # 6 次任一超限）。major：与 WIP 重叠阻塞同级（阻塞单 spec merge-back，
    # 非 critical）。
    "mergeback_wip_defer_stuck": "major",
    # add-mergeback-wip-active-coordination 2.2/D4：无主陈旧 WIP 宽限耗尽升级
    # ——defer 批占用者识别为零命中（在飞实现车道分支改动集零命中）、可配置
    # 宽限（缺省 30 分钟）内无人认领。``mergeback_wip_overlap`` 同级 major：
    # 升级是既有 WIP 重叠人工告警族的「无主限期」变体（在飞持有者场景由
    # 事件驱动重试等待、不打扰人工，降噪）；批保持「保留待自动合回」语义，
    # 升级不改变批的预算/台账状态。
    "mergeback_wip_orphan_stuck": "major",
    # evo-add-maintree-stray-wip-sweep 1.4/D3：主树散件 WIP（流水线外产生的
    # tracked 未提交改动）周期盘点归因为无主、宽限耗尽的一次性升级——
    # ``mergeback_wip_orphan_stuck`` 同级 major：同为「无主陈旧 WIP 宽限耗尽」
    # 人工告警族，差异只在数据源（本信号来自 daemon 周期只读盘点，非 defer
    # 批占用者协调）。由 STORED_SIGNAL_TYPES 收录，admin_monitor 摄取唤起。
    "maintree_stray_wip_stale": "major",
    # add-verify-evidence-placement-contract 2.2：主树 untracked 散件超阈值
    # 滞留（entry 级周期盘点）——info 级「只告警不处置」：AdminStore 纯留痕
    # （不进人工队列、无处理生命周期）、Dashboard 承载可见性。**MUST NOT
    # 收录 STORED_SIGNAL_TYPES**：摄取循环对收录类型无条件唤起、无 severity
    # 过滤，收录即把 info 留痕升级为人工唤起，与降噪意图相抵（info 级 +
    # 阈值 + 同指纹一次性三重兜底，观察误报率后再调）。
    # evo-stray-untracked-escalation 显式修订上述裁定适用边界：info 信号本身
    # 维持不收录，第二档升级信号（下条）除外。
    "maintree_untracked_stray_stale": "info",
    # evo-stray-untracked-escalation 2.1：untracked 散件第二档升级信号——
    # 滞留时长 ≥24h 或集合体积 ≥阈值（缺省 500MB）时由 stray_wip 盘点直发，
    # severity major、STORED_SIGNAL_TYPES 收录接入自动唤起（认领执行器：
    # 归档/追加 .gitignore/删除/认领登记四裁决——登记裁决为
    # evo-untracked-stray-content-claim 1.2 增补，认领执行器收口不变）。
    "maintree_untracked_stray_escalated": "major",
    # evo-stray-first-sight-prevention 1.1：目录型产物集合首现提示——新型
    # 产物目录首次出现（首现登记无该目录记录、未被 .gitignore 覆盖）即发
    # 一次预防性提示（携带 gitignore 草案），填补 below_threshold 静默缺口。
    # info 对齐 maintree_untracked_stray_stale 先例：只提示不处置、不进
    # STORED_SIGNAL_TYPES（不自动唤起 admin run——提示本身变成新浪费形态
    # 即与预防意图相抵）、不启动升级时钟（24h/体积阈值语义不动）。
    "maintree_untracked_stray_first_sight": "info",
    # evo-whitelist-tracked-patrol 2.1：白名单脱落信号——被 .gitignore `!`
    # 放行规则显式放行（＝声明了入库意图）却不在 git 索引中的路径，由
    # stray_wip 白名单巡检直发。major 对齐 maintree_untracked_stray_escalated
    # 先例：脱落即静默丢失入库意图，只能等 fresh clone / 新开 worktree 断链
    # 才暴露（2026-10-03 c91213f 误删 .fenix/verify.yaml 6 天未察觉实证），
    # 非 critical（不阻塞链路，可人工二选一修复）、非 minor（无任何既有机制
    # 兜底其可见性）。
    "whitelist_untracked": "major",
    # evo-add-api-stall-disposition-closeout 2.1：api 停滞升级信号
    # （run 收尾后检测面直发，major——同 run 单条 dedup，升级线 300s 单源）
    "api_round_stall_escalated": "major",
    # evo-add-lane-stall-daily-budget-accounting 3.1：车道×日停滞累计超阈值
    # （收尾检测面同遍直发，info——provider 拥塞提示，lane+date 去重每车道
    # 每日至多一条；info 不进人工队列 HUMAN_SEVERITIES，噪声面收敛）。
    "lane_stall_daily_budget": "info",
    # evo-add-api-stall-blindzone-closeout-signal 1.3：单 run 累计停滞收尾
    # 盲区档（收尾检测面直发，warning——「整 run 大比例时间在无产出等待」
    # 的可见性信号，success 终态不豁免；不携带重试/重派意图，与升级档
    # api_round_stall_escalated 划界）。warning 不进人工队列
    # HUMAN_SEVERITIES、未收录 STORED_SIGNAL_TYPES——纯留痕沉淀，不经摄取
    # 循环唤起（与 lane_stall_daily_budget 同款定位）。
    "run_stall_budget_warning": "warning",
    # fix-verify-uniform-failure-consumer：全场景同因失败（pass=0 且失败签名
    # 一致）——既可能是验证环境/夹具问题，也可能是场景本身缺陷；admin 需判类
    # 后走对应处置路径，不直接判 bug-found（同因哨有意不派生 fix）。
    "verify_uniform_failure": "major",
    # add-control-plane-silent-failure-guards D3：复位路径编程错误升级——
    # TypeError/AttributeError/NameError 是代码缺陷（实参不符/属性缺失/
    # 未定义名），重试无意义，Administrator 无法修复（非环境问题），须工程侧
    # 定位修正调用点/签名后人工处置闭环。
    "admin_reset_programming_error": "critical",
    # add-control-plane-silent-failure-guards D5：状态无驱动（implementing/
    # testing 无活动 run + 无存活子进程 + 无待派发超短阈值）——控制平面某条
    # 路径把 spec 留在运行态却没人驱动（本 SPEC 事故悬置 1h12m 正是此类），
    # 分钟级可发现、早于 stuck（160 分钟）。
    "orphaned_state": "major",
    # evo-run-failure-classification-circuitbreaker D3：评审链路连续 infra 失败
    # （403/402/429/quota/budget/余额/rate limit/provider 熔断/CLI 进程级崩溃）
    # 触发链路熔断——停止派发 + 冷却，critical 级（批量失败 = 全链路瘫痪窗口）。
    "run_infra_failure": "critical",
    # admin-dispatch-failure-escalation D1：Administrator 派发期编程错误——
    # 提示词构造/序列化/参数错误（TypeError/AttributeError/NameError/
    # ValueError）是框架代码缺陷（2026-09-14 20:26 stash_pop_conflict dict
    # evidence 穿透 str.replace 实证：prompt_builder.py:204），Administrator
    # 无法修复、重试无意义，须工程侧定位修正派发链后人工处置闭环。
    "admin_dispatch_programming_error": "critical",
    # evo-inflight-spec-amendment-watch 2.1：spec/changes/<spec>/ 在实现分支
    # 在飞期间被框架外提交者于主树直接修订（已提交形态，现行三道闸门只覆盖
    # 未提交改动）——与分支勾选更新存在 merge-back 相撞风险。major（对照
    # orphaned_state: major）：预警级（结局不变——相撞仍由预演检出按 rehearsed
    # 链路转 repair），非 critical（非全链路瘫痪）、非 minor（相撞后 repair
    # 多耗一轮 run，2026-10-02 cimbar-airgap-transfer 实证 61 轮 / $0.427）。
    "spec_amendment_inflight": "major",
}

# add-provider-validation-alert-governance 4.1/4.6：signal_type → cause 高置信
# 封闭映射（design Migration Plan「映射表随 D5 根因枚举封闭收录并以单测固化」）。
# 只收「signal_type 本身即确定根因」的高置信条目：契约族 → contract、daemon
# 日志指纹风暴 → daemon-error；派发失败族（repeated_failures/flapping/
# instant_fail_storm 等）可归因模型链或 CLI、不高置信，不收录（保持 unknown、
# 不参与 supersede）。单源三处共用：_make_signal 入账标注 / 存量回填
# backfill_causes / 单测固化（tests/test_alert_supersede.py）。
SIGNAL_CAUSE_MAP = {
    "verify_contract_missing": "contract",
    "verify_contract_redraft": "contract",
    "verify_regression_missing": "contract",
    "daemon_errors": "daemon-error",
}

SIGNAL_RECOMMENDATION = {
    "repeated_failures": "检查重复失败的根因（如构建/测试命令错误），必要时重置 spec 状态或修复框架配置",
    "flapping": "检查 spec 状态机空转回路（ready↔implementing），修复派发/恢复逻辑或人工介入",
    "stuck": "检查卡死 Agent 子进程（kill 并按需重启），或重置 spec 状态重新调度",
    "merge_streak": "检查 merge-back 冲突根因（stash/分支冲突），清理 git 状态后重新 merge",
    "blocked_stuck": "检查 blocked 是否误置（误判派生的假 spec）或确需人工决策；清理假 spec 或重置后重新调度，必要时升级",
    "daemon_errors": "检查 Fenix Harness 重复 ERROR 的根因（同错误 10 分钟窗口内复现 ≥2 次），必要时重启 daemon",
    "family_explosion": "检修根因环境（如验证报告互相咬合导致 fix 递归）；确认放行一次则对父 SPEC 设置 _family_waiver=true",
    # 处置建议三源同表（锁冲突退避耗尽 / 恢复闭环复查未通过 / 假就绪滞留）：
    # 首句为锁冲突路径（历史主因），后两句覆盖「锁冲突前提为假」的形态
    # ——2026-09-17 refactor-facade-delegation 事故里 spec 从未获得过 worktree
    # 锁（依赖未满足），旧文案把处置引向「清理残留锁」这一无关方向。
    "dispatch_stalled": "先按 evidence 判来源：① 确为锁冲突（evidence 含 backoff schedule/锁冲突计数）→ 检查持锁进程是否为孤儿（ps/pgrep 确认后 kill），清理残留 worktree 锁后让 spec 重新派发；② 依赖未满足（evidence 含 dependencies not satisfied 或原因含依赖）→ 无需处置，等待依赖转入接受态后事件定向唤醒自动派发；③ 恢复闭环复查未通过 → 核查该 spec 卡死根因（run/进程/闸门）",
    # add-verdict-credibility-gate / design D6：处置建议指向环境核查 + 恢复路径
    "inconclusive_loop": "验证环境核查清单：① 被测实例是否就绪（serve/start 命令与端口）；② 资源与并行度（max_parallel 是否挤爆实例）；③ mock+SSE 链路（mock_api 是否误拦推流、SSE 是否断流）；④ 探针摘要（见 evidence 末轮 blocked_env 数）。恢复路径：人工处置后解冻 spec（unfreeze）并清 `_inconclusive_attempts`，后续 blocked-env 轮次从 1 重新计数",
    "verify_contract_missing": "Administrator 起草 .fenix/verify.yaml 验证契约：检查项目构建命令、静态目录、服务启动方式；草稿写临时路径 → bin/fenix_verify_contract.py 自证 → 全通才落位 → git 提交 → spec 复位 ready 触发重验证",
    # fix-verify-contract-signal-semantics B：覆盖重起草指引——先复核现有契约有效性；
    # 有效契约按 D4 权限边界默认不碰，用户已显式授权覆盖（evidence 含「覆盖确认=是」）
    # 时方可重起草；重起草草稿同样须经 bin/fenix_verify_contract.py 三段自证全通才落位。
    "verify_contract_redraft": "复核现有契约有效性：若契约仍有效，Administrator 按权限边界默认不碰，仅当用户已显式授权覆盖（evidence 含「覆盖确认=是」）时方可重起草；重起草草稿写临时路径 → bin/fenix_verify_contract.py 自证 → 全通才落位 → git 提交 → spec 复位 ready 触发重验证",
    # add-test-regression-tab 增强：仅补 regression 段（不动其余顶层键）。指引与
    # agents/administrator.md「仅补 regression 段」小节同源。
    "verify_regression_missing": "Administrator 仅补 regression 段（MUST NOT 改动 verify.yaml 的 prepare/serve/ready 与其它顶层键）：读现有契约 → 探测测试体系（package.json scripts.test / pyproject.toml pytest / go.mod / pom.xml surefire）→ 生成可产出 JUnit XML 的 cmd/output（模板见 agents/administrator.md）→ 把 regression 段追加/替换进 .fenix/verify.yaml → bin/fenix_verify_contract.py 自证 regression 行 → git 提交 → 处置记录留痕；无测试体系或探测不出可产出 JUnit XML 的命令时 MUST 省略该段并结案说明（不得臆造命令）",
    # fix-artifact-paths-hardcoded-default D3：产物路径起草手册指引——探测输入源、
    # 校验口径、确无产物的结案方式均见 agents/administrator.md「构建产物路径起草
    # 手册」小节；探测脚本 bin/fenix_detect_artifacts.py 输出候选路径（纯本地）。
    "build_artifact_paths_missing": "Administrator 起草 .fenix/config.yaml 的产物路径配置：bin/fenix_detect_artifacts.py 探测候选路径（输入源：package.json scripts / pyproject.toml / 目录结构 / project.type）→ 路径经 validate_build_artifact_paths 同口径校验 → 写 worktree.has_build_artifacts + build_artifact_paths → git 提交 → 处置记录留痕；确无产物写 has_build_artifacts=false 结案（不得用路径留空冒充已裁决）",
    # fix-mergeback-stashpop-silent-loss D1：核对指引——查 stash 栈确认条目去向，
    # 按 sha / 逐文件 git show 找回被自愈丢弃的改动，确认无独有内容后可清理条目。
    "stash_pop_conflict": "merge-back stash pop 冲突已自愈，主树已恢复可写但部分未提交改动被丢弃：git stash list 查条目去向（保留/drop + sha）；按告警中逐文件 git show <sha>:<file> 命令核对内容，仍需要的改动手动落回工作区；确认零独有内容后 git stash drop 清理",
    # evo-merge-back-wip-overlap-gate D1：阻塞策略下主树 WIP 与分支改动重叠导致
    # merge-back 中止的核对指引——重叠 ≠ 冲突，主树零污染，处置后重新放行即可。
    "mergeback_wip_overlap": "merge-back 被 WIP 重叠闸门阻塞（策略=block，主树零污染，未 stash/merge/pop）：提交（git add/commit）或 stash（git stash push）主树与分支重叠的未提交改动后，重新放行该 spec（ready 重派）继续 merge-back；改动找回用 git stash list 与逐文件 git show <sha>:<file>",
    # evo-merge-back-spec-dir-inflight-guard D1a/D2：spec 目录在飞编辑顺延超限
    # 处置指引——自动重试已停止，人工是唯一出路；spec 保持 implementing（不降
    # 级 ready），提交主树 spec 目录后复位 ready 重新放行 merge-back。
    "mergeback_spec_dir_inflight_stuck": "merge-back 顺延超限（spec 目录在飞编辑，窗口/轮数上限已到，自动重试已停止）：人工提交主树 spec/changes/<spec>/ 目录的未提交改动（git add/commit，含 spec 迭代修补）后，把该 spec 复位 ready 重新放行 merge-back（分支与已实现产物保留，勿静默丢弃）；或等待 daemon 恢复通道（recovery）下一轮再试",
    # evo-add-wip-defer-merge-retry-consumer 2.1：等待超限降级处置指引——周期
    # 消费者已停止自动重试，人工是唯一出路（勿复位 ready 后干等：自动通道已关）。
    "mergeback_wip_defer_stuck": "WIP 延迟合回等待超限（窗口/轮数上限已到，自动重试已停止）：人工核对主树与分支改动路径重叠的未提交改动归属后，提交（git add/commit）或 stash（git stash push）主树重叠改动，再把该 spec 复位 ready 重新放行 merge-back；或人工完成该分支向主树的合并",
    # add-mergeback-wip-active-coordination 2.2：无主陈旧 WIP 处置指引——批
    # 语义适配（批无 spec 可重派，指引指向提交/stash 重叠文件；主树清完后
    # 链边界自动合回，无需重派）。
    "mergeback_wip_orphan_stuck": "无主陈旧 WIP 宽限耗尽（占用者识别为零命中，宽限内无人认领）：该批无 spec 可重派，人工核对重叠文件归属后，提交（git add/commit）或 stash（git stash push）主树这些改动，链边界（选批前/收敛出口）自动重试合回核销该批，无需人工重派；识别证据与盲区注记见 evidence（worktree 分支型在飞车道之外的主树直改形态会被按无主升级，升级仅为告警）",
    # evo-add-maintree-stray-wip-sweep 1.4：主树散件 WIP 处置指引——项目级
    # 盘点信号无 spec 可重派，指向人工提交/stash（姊妹信号
    # mergeback_wip_orphan_stuck 同款批语义适配）。
    # evo-add-commit-stray-wip-choice 2.3：带出裁决选项 commit_stray_wip，
    # 与 worktree_manager/stray_wip._write_alert 的 inline recommended_action
    # 同文（文案变更两处同步，防双处漂移）。
    "maintree_stray_wip_stale": "主树散件 WIP 滞留宽限耗尽（周期盘点归因在飞实现车道零命中，无人认领）：人工核对主树未提交改动归属后，提交（git add/commit）或 stash（git stash push）主树这些改动；或执行裁决选项 commit_stray_wip 一键提交信号清单内文件（与 stash 类动作互斥，处置记录附提交 hash）。文件清单与滞留起点见 evidence（含盲区注记——worktree 分支型在飞车道之外的主树直改形态会被按无主升级，升级仅为告警）。同指纹一次性告警，改动消失后盘点状态自动复位",
    # add-verify-evidence-placement-contract 2.2：untracked 散件处置指引——
    # 复制 maintree_stray_wip_stale「只告警不处置」模板：info 级不唤起人工、
    # 不派生自动处置，本信号只增可见性（豁免注记与证据落位约定见 evidence）。
    "maintree_untracked_stray_stale": "主树 untracked 散件超阈值滞留（周期盘点，info 级只告警不处置，不唤起人工）：本告警不派生任何自动处置；人工按需核对主树这些 untracked 文件归属后自行决定挪入证据落位目录 .fenix/verify-evidence/<spec>/、补 ignore 规则或删除；文件清单、阈值与滞留起点见 evidence（.fenix/ negation 放行项与已 ignore 路径不计入）。同指纹一次性告警，指纹消失后盘点状态自动复位",
    # evo-stray-untracked-escalation 2.1：第二档升级处置指引——与
    # worktree_manager/stray_wip._write_untracked_escalated_alert 的 inline
    # recommended_action 同文（文案变更两处同步，防双处漂移）；带出四裁决
    # 选项 id（admin_actions 认领执行器，signal_type 绑定白名单仅收本信号；
    # 登记裁决为 evo-untracked-stray-content-claim 1.2 增补）。
    "maintree_untracked_stray_escalated": "主树 untracked 散件滞留升级（滞留时长超 24 小时或集合体积超阈值，major）：核对主树这些 untracked 文件归属后，执行裁决选项 archive_untracked_stray 显式归档（移入登记目录 .fenix/stray-archive/）、ignore_untracked_stray 追加 .gitignore、delete_untracked_stray 删除或 claim_register_untracked_stray 认领登记（内容目录/人工已认领目录登记进 registry claimed_dirs 分区，同路径退出盘点信号面）；文件清单、体积与滞留起点见 evidence（.fenix/ negation 放行项与已 ignore 路径不计入）。同一集合只升级一次，指纹消失后盘点状态自动复位",
    # evo-stray-first-sight-prevention 1.1：首现提示处置指引——建议面语义
    # （与 worktree_manager/stray_wip._write_first_sight_alert 的 inline
    # recommended_action 同源口径：提示只携带预防性 gitignore 草案，不自动
    # 执行 ignore 动作）。
    "maintree_untracked_stray_first_sight": "主树 untracked 散件首现提示（目录型产物集合首次出现，info 级只提示不处置，不唤起人工）：人工核对目录归属后，将 evidence 中 gitignore 草案行（含成因注释）追加至 .gitignore（预防性 ignore，一行消除该目录后续散件告警），或将默认落盘路径移出仓库树/挪入证据落位目录 .fenix/verify-evidence/<spec>/；本提示不自动执行 ignore 动作、不启动升级时钟。同目录仅提示一次（集合内容增长不重提示），目录消失复位后再现视为新首现",
    # evo-whitelist-tracked-patrol 2.1：白名单脱落处置指引——与
    # worktree_manager/stray_wip._write_whitelist_untracked_alert 的 inline
    # recommended_action 同文（文案变更两处同步，防双处漂移）。无裁决执行器
    # 选项（不自动 git add，proposal 非目标明示「信号只唤起人工/裁决处置」），
    # 指向人工二选一。
    "whitelist_untracked": "白名单文件脱落（negation 放行即声明入库意图，放行+未跟踪＝白名单脱落，major）：人工二选一处置——① git add 恢复入库（白名单状态文件应随仓库入库，如 .fenix/verify.yaml / todo.md / config.template.yaml）；② 删除 .gitignore 对应放行规则、承认其为运行时文件（确保整体 ignore 规则覆盖）。MUST NOT 自动执行 git add 类修复动作（本信号只唤起人工/裁决处置）。文件清单与放行规则见 evidence。同指纹一次性告警，指纹消失后盘点状态自动复位",
    # evo-add-api-stall-disposition-closeout 2.1：api 停滞升级处置建议——
    # code-review 车道停滞致败场景已由 stall_redispatch 受控重派自动处置
    # （上限 1 次），信号面向的是其余车道的人工判断出口。
    "api_round_stall_escalated": "API 往返停滞升级（单轮 >300s，run 已收尾）：① 查看 evidence 的 agent_type——code-review 车道停滞致败场景由 stall_redispatch 受控重派自动处置（本生命周期上限 1 次），无需人工动作；② 其余车道结合留痕（latency_max/rounds/stalls 与 run jsonl api_round_stall 事件的 input tokens/provider）判断是否 provider 长尾（网关排队/长上下文），必要时更换 provider 或重派该 run；③ dsh 投影 0 样本行 latency_max=None 不触发本信号（勿与解析盲区混淆）",
    # evo-add-api-stall-blindzone-closeout-signal 1.3：收尾盲区档处置指引——
    # 可见性信号（success 终态不豁免、不携带重试/重派意图），与升级档
    # （stall_redispatch 受控重派语义）在评审中显式划界。
    "run_stall_budget_warning": "单 run API 停滞累计越线（收尾盲区档，run 已收尾、success 终态不豁免）：本档是可见性信号、不携带重试/重派意图，观察即可——① 查看 evidence 的 stall_rounds 停滞轮清单与 duration_source（终态时长来源）判断是否 provider 长尾（网关排队/长上下文 prefill），必要时更换 provider 或在上游网关侧分流；② 与 api_round_stall_escalated（单轮 >300s 升级档）划界：后者携带 stall_redispatch 受控重派语义，本档纯留痕无处置动作；③ 占比/累计趋势可对照车道级 lane_stall_daily_budget 信息面综合判读",
    # add-blocked-reverify-lane D2：env 阻塞处置建议同步复位收敛措辞——
    # 处置范围限于环境修复，result 写入后框架自动判定复位路径（实现分支已合并→
    # 直通道 testing 重验，否则→ready），无需手动 reset spec 状态。
    "verify_env_blocked": "验证环境阻塞（依赖/服务/端口问题）：Administrator 仅需修复环境；处置完成写 result 后框架自动判定复位路径（实现分支已合并→直通道 testing 重验；否则→ready 重实现），无需手动 reset spec 状态",
    # fix-verify-uniform-failure-consumer：全场景同因失败的分诊指引——先判失败
    # 类别再处置，勿直接当产品缺陷打回实现（同因哨有意不派生 fix）。
    "verify_uniform_failure": "全场景同因失败（pass=0 且失败签名一致），先判类别：① 验证夹具/环境缺失（如场景引用的辅助脚本/依赖在验证树不可达）→ 补齐验证基础设施后复位重验；② 场景本身缺陷（断言写错误、字段/协议不对）→ 修正场景文件 test_scenarios.json 与 scenarios.json 后复位重验；③ 确为产品缺陷（多场景同根因）→ 转人工决策是否打回实现。证据见本信号 evidence 的签名与 failed 计数，逐场景细节见 .fenix/verify-progress/<spec>/report.json",
    # add-control-plane-silent-failure-guards D3：代码缺陷处置指引——明确
    # Administrator 无法修复、勿派子 fix 反复重跑（缺陷在框架工程侧）。
    "admin_reset_programming_error": "代码缺陷（TypeError/AttributeError/NameError，调用点见 evidence）：Administrator 无法修复，勿派子 fix 反复重跑；须工程侧定位修正复位路径的调用点/签名后，由人工处置闭环该告警",
    # add-control-plane-silent-failure-guards D5：孤儿处置指引——经既有
    # Administrator 通道唤起；处置完成（resolved）后框架自动走复位直通道
    # （testing→verifier 重验入队 / implementing→ready 重实现），无需手动
    # reset spec 状态。
    "orphaned_state": "状态无驱动（implementing/testing 无活动 run/无存活子进程/无待派发，signal 阶段）：Administrator 核查驱动链路（派发/recovery 是否空转）并确认是否人工干预；处置完成写 result 后框架自动走复位直通道（testing→verifier 重验入队；implementing→ready 重实现），无需手动 reset spec 状态。pending/failed/escalated 后续阶段由处置记录 status/result 与升级告警承载；冷却过期后同信号可再次成条（_throttled 既有节流语义）",
    # evo-run-failure-classification-circuitbreaker D3：评审链路 infra 熔断处置指引。
    # 熔断是链路级自动保护（停止派发 + 冷却 + 冷却后自动恢复），Administrator 对
    # provider 配额/余额无操作杠杆，不唤起（design D3）；本表仅登记严重度/建议供
    # 审计与 Dashboard 展示。
    "run_infra_failure": "spec-review 链路连续 infra 失败触发熔断（403/402/429/quota/budget/余额/rate limit/provider 熔断/CLI 进程级崩溃）：冷却（默认 30 分钟）到期自动恢复重试；若反复熔断请检查 provider 配额/余额、模型链配置与 CLI 环境。Administrator 无操作杠杆，本信号不唤起",
    # admin-dispatch-failure-escalation D1：派发期编程错误处置指引——沿用
    # add-control-plane-silent-failure-guards 3.3 的文案模式：代码缺陷须
    # 工程侧定位、Administrator 无法修复、勿派子 fix 反复重跑。
    "admin_dispatch_programming_error": "代码缺陷（TypeError/AttributeError/NameError/ValueError，调用点与异常消息见 evidence）：Administrator 无法修复，勿派子 fix 反复重跑；须工程侧定位修正派发链（prompt_builder 提示词构造/序列化/参数）后，由人工处置闭环该告警",
    # evo-inflight-spec-amendment-watch 2.1：在飞修订预警处置指引——指向「等实现
    # 收尾后在分支上补修订或经 repair 合并」（design 关键约束）。与
    # worktree_manager/mergeback.py _report_spec_amendment_inflight 直写记录的
    # inline recommended_action 同文（直写 store 的记录不经 _make_signal，文案
    # 变更两处同步）。
    "spec_amendment_inflight": "主树 spec/changes/<spec>/ 在实现分支在飞期间被框架外修订（已提交，详见 evidence 修订提交列表）：等实现收尾后在分支上补齐同一修订（merge main 或手工同步到分支），或等 merge-back 相撞后经 repair 车道把 main 合入分支（上下文自带修订提交列表根因）；勿在主树侧继续叠加修订加剧分叉",
}

# pm_engine 直接写入 store、由本监视器摄取唤起的信号类型（写入即待唤起型）。
# family_explosion 既有；dispatch_stalled 属 run 生命周期治理（锁冲突退避耗尽 /
# 恢复闭环复查未通过）；stash_pop_conflict 属 merge-back pop 冲突可视治理
# （fix-mergeback-stashpop-silent-loss D1）。
STORED_SIGNAL_TYPES = (
    "family_explosion",
    "dispatch_stalled",
    "verify_contract_missing",
    "stash_pop_conflict",
    # evo-merge-back-wip-overlap-gate D8：merge-back 前 WIP 重叠闸门阻塞
    # （mergeback_wip_overlap）由 pm_engine 在 merge 结果处理失败分支直发、
    # 本监视器摄取唤起——未收录则摄取循环（_detect_family_explosion）
    # continue 跳过、记录落 store
    # 后无人摄取、Administrator 不唤起（即「显式告警」目标落空）。
    "mergeback_wip_overlap",
    # evo-merge-back-spec-dir-inflight-guard D1a/D2：spec 目录在飞编辑顺延
    # 超限（窗口/轮数上限）回落「告警 + 等待人工处置」通道时由 pm_engine
    # 直发——未收录则记录落 store 后无人摄取、Administrator 不唤起，顺延
    # 超限的 spec 会「永远不再被处理」（比事故更差）。注意该形态 spec 保持
    # implementing（不降级 ready），周期巡检（admin_monitor orphaned_state
    # 只扫 implementing/testing、event_bus recover_orphan_ready 只扫 ready）
    # 无法单独兜底其可见性，本信号是本 SPEC 自有的告警出口（D1a 点名）。
    "mergeback_spec_dir_inflight_stuck",
    # evo-add-wip-defer-merge-retry-consumer 2.1：WIP 等待超限降级告警由
    # pm_engine 周期消费者直发——未收录则记录落 store 后无人摄取、
    # Administrator 不唤起，超限 spec 的「人工处置出口」落空。
    "mergeback_wip_defer_stuck",
    # add-mergeback-wip-active-coordination 2.2：无主陈旧 WIP 宽限耗尽升级
    # 告警由 code-fix defer 消费者直发——未收录则记录落 store 后无人摄取、
    # Administrator 不唤起，「MUST NOT 无限期静默等待」的升级出口落空。
    "mergeback_wip_orphan_stuck",
    # evo-add-maintree-stray-wip-sweep 2.2：主树散件 WIP 滞留升级告警由
    # worktree_manager.stray_wip 周期盘点直发——未收录则记录落 store 后无人
    # 摄取、Administrator 不唤起，「散件滞留分钟级浮出」目标静默落空。
    # 记录无 spec（项目级盘点），证据含「项目名=」供无 spec 形态解析。
    "maintree_stray_wip_stale",
    "verify_contract_redraft",
    # add-test-regression-tab 增强：UI 手动请求「仅补 regression 段」——未收录则
    # 记录落 store 后无人摄取（信号石沉大海）。证据含「项目名=」供无 spec 形态解析。
    "verify_regression_missing",
    # add-verdict-credibility-gate / design D6：连续 blocked-env 达阈值时
    # pm_engine 写入、本监视器摄取唤起（写入即待唤起型，recovery 尊重暂停
    # 标记，人工处置是唯一出路）。
    "inconclusive_loop",
    # fix-artifact-paths-hardcoded-default D3：merge-back WIP 重叠闸门写入的
    # 产物配置未裁决起草信号——未收录则记录落 store 后无人摄取，Administrator
    # 不唤起（「立即呼叫起草」目标落空）。证据含「项目名=」供无 spec 形态解析。
    "build_artifact_paths_missing",
    # 2026-09-14 原地修复（未走 SPEC）：全场景同因失败哨
    # （verification.py `_detect_uniform_verify_failure`）在 pass=0 且失败签名
    # 一致时写入本信号，文案自称「已呼叫 admin 介入判断」——但此前本表不含该
    # 类型，记录落 store 后无人摄取，信号石沉大海。事故实证：evo-planner-
    # scenario-schema-alignment 09-14 两轮 13/13 同因失败（验证夹具随 worktree
    # 清理丢失，写端非产品缺陷），两条信号 handled=False 悬置十余小时，夹具
    # 从未恢复，直到人工介入。补入本表后由 _detect_family_explosion 摄取唤起。
    "verify_uniform_failure",
    # evo-inflight-spec-amendment-watch 1.1：merge-back 主链检出的主树已提交
    # 在飞修订告警由 worktree_manager 直发（_report_spec_amendment_inflight，
    # AdminStore.append）——未收录则记录落 store 后无人摄取、Administrator
    # 不唤起，「修订落地后一个扫描周期内告警」目标落空。
    "spec_amendment_inflight",
    # evo-stray-untracked-escalation 2.1：主树 untracked 散件第二档升级告警由
    # worktree_manager.stray_wip 周期盘点直发——未收录则记录落 store 后无人
    # 摄取、Administrator 不唤起，「滞留时长/体积触顶升级为人工处置」出口
    # 静默落空。记录无 spec（项目级盘点），证据含「项目名=」供无 spec 形态
    # 解析（姊妹 info 信号维持不收录，收录即降噪破防——placement contract
    # 裁定适用边界修订：info 信号维持不收录、升级信号除外）。
    "maintree_untracked_stray_escalated",
    # evo-whitelist-tracked-patrol 2.1：白名单脱落告警由 worktree_manager
    # .stray_wip 白名单巡检直发——未收录则记录落 store 后无人摄取、
    # Administrator 不唤起，「白名单脱落不再等 fresh clone 断链才暴露」的
    # 目标静默落空（c91213f 事故 6 天未察的机制缺口即本出口）。记录无 spec
    # （项目级盘点），证据含「项目名=」供无 spec 形态解析。
    "whitelist_untracked",
    # evo-add-api-stall-disposition-closeout 2.1：api_round_stall 升级信号由
    # 本监视器检测面在 run 收尾后直发（_check_api_round_stall_escalated，
    # 数据源 run jsonl 终态 run_metrics 行 latency_max > 升级线；「延迟数据
    # 不触发独立人工告警」铁律约束的 runner 运行中路径不变）——未收录则
    # 记录落 store 后无人摄取、Administrator 不唤起，「停滞升级浮出为人工
    # 可见信号」目标静默落空（铁律禁运行中告警，收尾后信号是唯一出口）。
    # 记录固定 spec=None（周期评审 run 无 spec 归属），证据含「项目名=」
    # 供无 spec 形态解析；同 run（含 attempt/重试产物）至多一条（dedup 键
    # base run_id 进 hash 位），不刷屏。
    "api_round_stall_escalated",
)

# 「signal_type → 是否 spec-less（记录固定无 spec、摄取时须从 evidence「项目名=」
# 解析还原 spec）」伴生单源（code-review item ca9aa220b3b8）：与上方真源
# STORED_SIGNAL_TYPES 紧邻共存，是唯一登记点——摄取循环
# （_detect_family_explosion）引用本表，不再维护内联副本。新增
# STORED_SIGNAL_TYPES 成员时若其记录固定 spec=None（项目级盘点 / UI 手动 /
# pm_engine 直发无 spec），须同步在此登记，否则 spec 保持 None 被摄取循环
# 静默丢弃且未 mark_escalated（每轮巡检重复丢弃、自动唤起落空——内联副本
# 时代已累计 8 例同款落空模式，见各成员注释）。本表必须是 STORED_SIGNAL_TYPES
# 的子集（静态一致性由本注释与摄取循环只引用单源共同钉住）。
SPEC_LESS_STORED_SIGNAL_TYPES = frozenset({
    # 验证契约请求型（UI 手动触发无关联 spec）与仅补 redraft 同形态。
    "verify_contract_missing",
    "verify_contract_redraft",
    # add-test-regression-tab 增强：UI 手动「仅补 regression 段」信号同无 spec。
    "verify_regression_missing",
    # fix-artifact-paths-hardcoded-default D3：WIP 闸门信号无 spec
    # （非常规分支名退化为仅靠 evidence）。
    "build_artifact_paths_missing",
    # evo-add-maintree-stray-wip-sweep 2.2：主树散件 WIP 信号为项目级盘点
    # （无 spec）——内联副本时代同款落空模式例证之一。
    "maintree_stray_wip_stale",
    # evo-stray-untracked-escalation 2.1：untracked 散件第二档升级信号同为
    # 项目级盘点（无 spec）。
    "maintree_untracked_stray_escalated",
    # evo-whitelist-tracked-patrol 2.1：白名单脱落信号同为项目级盘点（无 spec）。
    "whitelist_untracked",
    # code-review item b4074810e49e：无主陈旧 WIP 宽限耗尽升级
    # （code_fix._write_defer_orphan_alert 直发）记录固定 spec=None——
    # 内联副本时代点名的同款落空模式第 8 例。
    "mergeback_wip_orphan_stuck",
    # evo-add-api-stall-disposition-closeout 2.1：api 停滞升级信号为 run 级
    # 检测（周期评审 run 无 spec 归属），记录固定 spec=None——证据含
    # 「项目名=」供无 spec 形态解析。
    "api_round_stall_escalated",
})

# 前置探测白名单（evo-signal-preprobe-handled-writeback R1）：请求型
# 「产物存在性」可探测信号——摄取循环在 mark_escalated / 唤起 Administrator
# 之前先做只读探测，诉求已被事实满足（产物/配置已存在）即闭环免唤起。
# 入表约束：仅收「探测谓词与诉求满足是同一事实」的类型（段/文件/配置存在性），
# 探测通过即无剩余动作；需语义判断的类型（manual-intervention、inconclusive_loop
# 等）永不收录。新增类型必须同时给出只读谓词与「满足即无剩余动作」论证。
# 探测异常 fail-open（R4）：按原路径照常唤起，不因探测器自身缺陷吞信号。
PREPROBE_SIGNAL_TYPES = (
    # UI 手动请求补写 .fenix/verify.yaml 的 regression 段：段已存在即诉求满足
    "verify_regression_missing",
    # 请求起草验证契约：.fenix/verify.yaml 存在且可解析即诉求满足
    "verify_contract_missing",
    # 请求裁决产物路径配置：worktree.build_artifact_paths 非空或
    # has_build_artifacts=false（确无产物）裁决已作出即诉求满足
    "build_artifact_paths_missing",
)

# run_id 前缀 → 计入"失败 run"的 agent 类型（失败计数专用子集）
# ⚠️ 真源 = core/agent_runner/run_files.py:RUN_ID_AGENT_PREFIXES（新增 run 前缀
# 只改那里）；本表是它的**子集**——只列计入失败统计的前缀（裸 `planner-`/
# `test-` 不计；细前缀 `planner-plan-`/`planner-judge-` 计入）。
# orphaned-state-probe-calibration：前缀归一（_spec_from_run_id）已改用真源全量
# 前缀表，本表**只**服务失败计数（_detect_repeated_failures 显式传入），不再服务
# 活跃度/归属判定。`repair-` 属实现通道（失败即实现失败）已补入；裸 `planner-`/
# `test-` 仍不计入（不得随归一扩大计数口径——design 1 拆分约束，计入/不计入
# 边界由 tests/test_admin.py::TestFailurePrefixSubset 锁定）。`planner-plan-`/
# `planner-judge-` 属既有 planner 细前缀、自初版即计（同测试锁定）；`admin-`
# 自初版收录——run_id 形如 admin-<spec>-<ts>（core/agent_runner/
# maintenance_runs.py），处置 run 失败同样还原到被处置 spec 计数。
# maintenance-work-ledger 2.2：maintenance- 同步收录——登记型 run
# （maintenance-<scope>-<ts>，core/maintenance_ledger）在失败计数中还原到
# scope 计数，归因/盘点视图识别为有名主体而非泛型无主 agent；与真源其余
# 前缀无子串冲突（顺序无关）。
# code-review item e5ea5fb4b0d1：impl-ocr- 同步收录（OCR 实现车道失败计入
# 失败统计，同 repair- 实现通道先例）——缺失时 impl-ocr-<spec>-<ts> 回落
# 命中 "impl-"，被误还原为 STATE 中不存在的幽灵 spec "ocr-<spec>"（30 分钟
# 窗口累计 3 次即触发 repeated_failures 唤起去处置不存在的 spec）。MUST 排
# 在其子串前缀 "impl-" 之前（_spec_from_run_id 首命中即止，同真源顺序敏感
# 约束），口径由 tests/test_admin.py::TestFailurePrefixSubset 锁定。
# [fenix-ignore:847c916d468e] design 1 拆分约束口径即「裸 planner-/test- 不计、细前缀 planner-plan-/planner-judge- 自初版即计」（TestFailurePrefixSubset 锁定），上方注释已逐项区分并写明 admin- 收录理由，注释与代码一致
# add-arbiter-lane 2.1：arbiter- 同步收录（处置 run 失败同样还原到被处置
# spec 计数，同 admin- 先例；bc3c07e8 跨类型漏配前科核查点⑤）。
_RUN_PREFIXES = (
    "impl-ocr-",
    "impl-",
    "verify-",
    "repair-",
    "planner-plan-",
    "planner-judge-",
    "dispute-judge-",
    "spec-review-",
    "admin-",
    "arbiter-",
    "maintenance-",
)

# 处置族 agent_type 集合（add-arbiter-lane 2.1 核查点④单源）：驱动证据判定
# （_is_admin_run_id）排除的处置者类型。Administrator 与 Arbiter 的处置活动
# 都不是被处置 SPEC 的驱动证据（fix-recovery-path-blockers D1 同口径）。
_DISPOSER_AGENT_TYPES = frozenset({"administrator", "arbiter"})

# ── daemon-error-escalation D6：错误指纹归一化（保守集）────────────
# 只归一化四类：ISO-8601 时间戳→@、UUID→~、≥16 位 hex→~、纯数字序列→#。
# 不动路径与文字骨架——过度归一化会把不同错误误聚合，而"≥2 次才升级"已提供缓冲。
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_HEX16_RE = re.compile(r"[0-9a-fA-F]{16,}")
# 「小数+单位字母」形态（evo-fix-crossday-recurrence-fingerprint-normalization
# 1.1，design D1）：延迟/时长类数值（"median 84.0s"、"23.4s"、"5.3s"）。既有
# _STANDALONE_NUMBER_RE 对 "23.4s" 只归一小数点前的整数 23——尾数 4 后跟单位
# 字母 s 不满足「不被字母包围」而被保留，延迟数值不同的同形死亡行指纹必然
# 不等（10-02/10-03 两夜实测 dbd8dc91f1530046 vs 2770ed6f532f254c）。本规则把
# 小数体整体归一为 #、单位字母保留（"23.4s"→"#s"）：仅同形不同值聚合，指纹
# 其余部分（stderr_tail 骨架等）仍须全等，非数值差异照旧区分。负向先行/后行
# 限定与既有保守集同口径（v1.2b、标识符内小数不动）。后视含点号（code-review
# item b45b3b7de2dc）：多段数字（"v1.2.3s"）的尾段 "2.3s" 前导是点号，后视
# 不含点号时照常归一、首段之后全部塌缩（"v1.#s"），两个仅末段不同的多段形态
# 误聚同指纹；点号入后视后整条不动，目标形态 "23.4s"（前导通常为空格/冒号
# 等分隔符）不受影响。
_DECIMAL_UNIT_RE = re.compile(r"(?<![0-9a-zA-Z_.])\d+\.\d+(?=[a-zA-Z])")
# 独立数字 token（不被字母/下划线包围）——run_id、attempt 计数、epoch、超时秒数等。
# 负向前/后视含点号（code-review item 0bacc5274327，与 _DECIMAL_UNIT_RE 同口径）：
# 旧视窗不含点号时多段数字（"pkg==1.2.3" 版本号/依赖坐标）除首段外逐段塌缩
# （"1.2.3"→"#.#.#"），仅版本号不同的同骨架 ERROR 误聚同指纹；点号入视后整条
# 多段形态原样保留（"pkg==1.2.3" 与 "pkg==1.2.4" 指纹互异），普通独立数字
# （前后为空格/冒号等非点号分隔）仍归一为 #。
_STANDALONE_NUMBER_RE = re.compile(r"(?<![0-9a-zA-Z_.])\d+(?![0-9a-zA-Z_.])")

# evo-add-review-failure-attribution 2.1（design D1 按组件模板窄化）：spec_review
# 组件「评审 run 执行失败: <spec>: …」失败行模板（spec_review.py 失败 ERROR 行
# 实况形态）。SPEC 名段呈仓库 spec 目录名形态（[0-9A-Za-z._-]+，无空格无冒号）；
# 第二段非此形态（如 "评审 run 执行失败: claude CLI failed: …"，run_err 文本
# 直接跟前缀、无 SPEC 名段）不匹配整条规则、原样保留——防止错误文本被误剥。
# 剥离后 SPEC 名段替换为 `~`（与 UUID 占位同符，占位符集合不扩）。
_SPEC_REVIEW_FAIL_SPECNAME_RE = re.compile(
    r"^(评审 run 执行失败: )([0-9A-Za-z._-]+)(:.*)$", re.DOTALL
)
# SPEC 名第二嵌点：spec-review run-id token（spec_review.py 生成形态
# ``spec-review-<spec>-<uuid4hex6>-<epoch10>``）。失败异常文本的 latency 段
# 携带该 token（runner format_latency_summary 形态），仅剥模板段则 run_err
# 内嵌 SPEC 名仍使跨 SPEC 指纹互异——同组件窄化补此条。锚定尾部
# ``-<hex6>-<≥9 位数字>``：不匹配 "spec-review-incomplete:" 等骨架文字、
# 不匹配 `.fenix/spec-review/<spec>/` 路径形态（后随 "/"）。
_SPEC_REVIEW_RUNID_RE = re.compile(
    r"\bspec-review-[0-9A-Za-z._-]+-[0-9a-f]{6}-\d{9,}\b"
)


def _normalize_error_message(message: str, component: str = "") -> str:
    """err message 归一化（improve-hot-reload-robustness D6 保守集）。

    顺序：先按 ISO 时间戳（含日期骨架）、UUID、hex 三类带字母形态替换，再替换
    「小数+单位字母」形态（1.1），最后替换独立数字序列——防止 hex 中的数字被
    先行拆散、防止整数先归一拆散小数形态。

    evo-add-review-failure-attribution 2.1：component=="spec_review" 时先剥
    「评审 run 执行失败: <spec>: …」模板的 SPEC 名段与失败文本内嵌的
    spec-review run-id token——不同 SPEC 的同型失败（如限流 0 成功轮）聚到
    同指纹、可跨日追踪；其余组件文字骨架一律不动（沿用上方保守集原则：
    不做全局激进归一化，防不同骨架被误聚）。component 缺省空：既有调用方
    （信号记录指纹等）行为不变。
    """
    msg = str(message)
    if component == "spec_review":
        msg = _SPEC_REVIEW_RUNID_RE.sub("spec-review-~", msg)
        msg = _SPEC_REVIEW_FAIL_SPECNAME_RE.sub(r"\1~\3", msg)
    msg = _ISO_TS_RE.sub("@", msg)
    msg = _UUID_RE.sub("~", msg)
    msg = _HEX16_RE.sub("~", msg)
    msg = _DECIMAL_UNIT_RE.sub("#", msg)
    msg = _STANDALONE_NUMBER_RE.sub("#", msg)
    return msg


def _error_fingerprint(component: str, message: str) -> str:
    """错误指纹 = sha1(component + "\\x00" + normalize(message))（D6）。

    同一 source 同一错误骨架（仅内嵌时间戳/UUID/数字不同）→ 同指纹复现成立；
    不同错误 message 骨架不同 → 指纹不同、不聚合升级。
    """
    raw = f"{component or ''}\x00{_normalize_error_message(message, component)}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


# ── evo-add-daemon-signal-spec-attribution-dedup 1.1/1.2：daemon 级信号 ──
# evidence 原文摘录与 spec 归属提取 ─────────────────────────────────────
# 1.1：daemon_errors 升级信号 evidence 附带的「最近一次同指纹 ERROR 原文摘录」
# 截断限长（字符）。摘录是 1.2 归属提取的基底；限长防超长 traceback 撑爆
# evidence/prompt，折叠空白后取头部（组件名+错误首行承载 spec/分支线索概率
# 最高）。
DAEMON_ERROR_EXCERPT_MAX_CHARS = 300
# 1.2：分支名归属线索正则——fenix/<spec>-<时间戳> 形态（WorktreeManager 派生
# 分支命名；时间戳为收尾的 10-13 位纯数字）。spec 名段非贪婪回溯到「末段纯
# 数字」之前，spec 名内嵌数字段不会被误截；误捕窗口再由互斥侧「该 spec 确有
# 在飞 run 才跳过」二次收窄（design Risks：误判最坏退化为先后各派一次，等于
# 现状，无额外损失）。
_DAEMON_SIGNAL_BRANCH_SPEC_RE = re.compile(
    r"fenix/([0-9A-Za-z._-]+?)-(\d{10,13})(?![\w-])"
)
# 1.3：跳过语义仅适用于「具检测循环重发生命周期」的 daemon 级信号类型（design
# D3——指纹过冷却窗再升级即重发，跳过后有确定的自然重评通路）。当前唯一
# spec=None 形态为 daemon_errors；未来新增无重发生命周期的 None-spec 信号
# 类型 MUST NOT 加入本集合（否则跳过后被静默吞掉且无重评），届时须先补该
# 类型的重评通路。
DAEMON_ATTRIBUTABLE_SIGNAL_TYPES = frozenset({"daemon_errors"})
# 1.3：跳过注记固定文案片段（spec.md「被在飞 run 覆盖、待重评」）——跳过日志
# 与 skipped 处置留痕双处消费，单点维护。
DAEMON_SIGNAL_COVERED_NOTE = "被在飞 run 覆盖、待重评"


def _format_error_excerpt(component, message) -> str:
    """最近一次同指纹 ERROR 原文摘录（1.1）：``[组件名] message``，超长截断。

    摘录含组件名（spec 线索常在组件/路径上下文）；message 折叠空白（logger
    保证单行 JSON，但 json.loads 还原后的 traceback 多行文本会重新带入换行，
    折叠保 evidence 单行形态）；截断取头部。纯文本整形，不影响 ``_fp``
    （指纹由 _error_fingerprint 在摘录之前独立计算）。
    """
    comp = str(component or "unknown")
    text = " ".join(str(message or "").split())
    excerpt = f"[{comp}] {text}".rstrip()
    if len(excerpt) > DAEMON_ERROR_EXCERPT_MAX_CHARS:
        excerpt = excerpt[:DAEMON_ERROR_EXCERPT_MAX_CHARS].rstrip() + "…"
    return excerpt


def _extract_spec_attribution_from_text(text, known_specs=()) -> str:
    """从证据文本（ERROR 原文摘录等）提取 spec 归属（1.2，双线索任一命中）。

    线索一（强模式）：实现分支名 fenix/<spec>-<时间戳> 正则；线索二：已知
    spec 名词边界匹配（长名优先——短名是长名前缀时不被短名抢先归属；边界
    防护与 _is_orphan_merge_commit/_is_orphan_finalize_commit 的 token 口径
    一致，防在册短名在更长的不在册名字内部被裸子串抢先误归属）。命中
    返回 spec 名；无线索（含空文本）返回空串，调用方兜底现状派发（1.4，
    行为不变）。
    """
    if not text:
        return ""
    text = str(text)
    m = _DAEMON_SIGNAL_BRANCH_SPEC_RE.search(text)
    if m:
        return m.group(1)
    for name in sorted(
        (str(s) for s in known_specs if s), key=len, reverse=True
    ):
        # code-review item b74580879a53：负向前后视排除前导/后随标识符字符
        # （[\w-]），与孤儿提交判定的词边界防护同口径
        if re.search(
            r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text
        ):
            return name
    return ""


# evo-fix-crossday-recurrence-fingerprint-normalization 1.2（design D1 备选
# 路径裁决）：api_timeout 类失败终态「结构化签名（api_timeout 布尔 + stderr_tail
# 骨架哈希）替代整行指纹」为可选路径，本 SPEC 不采用——上方 _DECIMAL_UNIT_RE
# 已把两夜死亡行中唯一跨夜漂移的「延迟小数+单位」归一，整行指纹即可同形聚合
# （stderr_tail 骨架、exit_code、rounds 数等骨架部分本就参与指纹，误聚面更小）；
# 结构化路径须为 daemon_errors 另立指纹空间并做前缀命名空间隔离，复杂度与收益
# 不成比例。若后续实测误聚/漏聚数据需要重启该路径，MUST 以 "structured:" 类
# 前缀与既有指纹空间隔离，且不串扰 daemon_errors 第一维度判定。


# 尾部读上限：日志增长后每轮巡检只 seek 最近 256KB（3.5），避免全量 read_text
_TAIL_ERROR_READ_BYTES = 256 * 1024

# 归档 code-review run 的 run_metrics 尾读窗（_code_review_archive_duration_max
# 顺延时长采样口径）：run_metrics 行落 run 收尾段，归档副本全量转录可达
# 数十 MB，只 seek 尾部 512KB。
_ARCHIVE_METRICS_TAIL_WINDOW = 512 * 1024


def _read_tail_lines(path: Path, window: int) -> tuple[bool, str]:
    """尾部限量读取的单点实现：seek 最近 window 字节并处理截断首行边界。

    「尾部限量读取并丢弃被截断首行」的边界判定收敛于此（原为本文件四处
    独立实现，同类边界修正已在 96293d84951d / 190881dd0168 两轮
    code-review 中被迫逐点双份同步，故归并单点防再度漂移）：回看 start
    前一字节，恰为换行符说明 start 本身是完整行的起点——完整行必须保留
    （误丢会让窗口计数少一/终态事件退化到更早行）；仅 mid-line 切入时
    first_line_truncated=True，消费方丢弃首段截断残行。

    返回 (first_line_truncated, data)：data 为窗口内容 utf-8/replace 解码
    后的文本，**含**待丢弃的首段残行（若 first_line_truncated 为 True）；
    消费方按自身切行方式丢首元素即可，与旧「回退重 seek + readline 丢弃
    式」逐字节等价（两式丢弃区间均为 bytes[start..首个\n] 含 \n）。
    size ≤ window 时全量读、标记恒 False。OSError（stat/open/读失败）向上
    抛出，由调用方按各自 fail-closed 语义处置（空列表/跳过/False/"empty"）。
    """
    size = path.stat().st_size
    first_line_truncated = False
    with path.open("rb") as f:
        if size > window:
            start = size - window
            f.seek(start - 1)
            first_line_truncated = f.read(1) != b"\n"
        data = f.read().decode("utf-8", "replace")
    return first_line_truncated, data


# ── api_round_stall 升级信号检测面（evo-add-api-stall-disposition-closeout 2.1）──
# 检测数据源：run jsonl 终态 run_metrics 行（_run_agent 收尾写入，含
# latency_rounds/latency_stalls/latency_max，零样本回退 0/0/None）。run_metrics
# 行落 run 收尾段、其后仅终态/意图标注行——尾部窗口读取与 admin_monitor
# 既有 run_metrics 尾读（_read_tail_lines 单点）同型，但窗口取值各自独立：
# 本检测面为 256KB，归档时长采样为 512KB 窗（_ARCHIVE_METRICS_TAIL_WINDOW），
# 两窗并非同一口径，勿据一处注释推断另一处的窗内覆盖范围。
_API_STALL_TAIL_WINDOW = 256 * 1024
# 首扫新鲜度界（秒）：daemon 停机窗口前的历史 run 产物不回灌升级信号
# （信号价值在近窗停滞归因；陈旧产物首扫即标记 seen、零 IO 跳过）。
_API_STALL_SCAN_MAX_AGE_SECONDS = 48 * 3600
# 失活界（秒）：mtime 陈旧超过该值且尾部窗内仍无终态 run_metrics 行的产物
# 视为已失活（崩溃路径未落指标行的残留文件）——标记 seen 防每轮空转尾读；
# 在途 run 持续追加事件、mtime 恒新鲜，不受影响。
_API_STALL_SCAN_INACTIVE_SECONDS = 1800

# 单 run 累计停滞越线档·绝对值线（evo-add-run-stall-budget-warning 1.1）：
# 终态 run_metrics 行 ``latency_stall_total_seconds`` 严格大于该值判越线。
# 与 STALL_ROUND_ESCALATE_SECONDS（300s，单轮分级线）**同值不同义**——本线
# 是 run 级累计线（终态盘点判据），与分级线/统计线/判停线互不相干，严禁
# 合并或互相引用。
RUN_STALL_BUDGET_TOTAL_SECONDS = 300.0
# 单 run 累计停滞越线档·占比线：停滞秒数占 run 墙钟比例**严格大于**该值
# （>50%）判越线（占比档）；墙钟估算不可得时占比档整体跳过、仅按绝对值
# 档判（design 约定）。
RUN_STALL_BUDGET_WALL_RATIO = 0.5
# 墙钟估算首读窗口（字节）：run jsonl 首行（prompt）恒带 ISO 时戳，
# 64KB 足以覆盖头部若干行取首个可解析时戳。
_RUN_STALL_HEAD_WINDOW = 64 * 1024
# base run_id 剥后缀复用 run_files.strip_run_id_suffixes 单源（RUN_ID_SUFFIX_RE
# = (-(?:a|r)\d+)+$，与 runner._normalize_run_id/_spec_from_run_id 同口径，
# 「唯一解析来源」约束见其 docstring）——旧实现「先 -r 再 -a 再补一遍 -r」的
# 手写剥法对三层叠后缀会与单源分叉，且旧注释引用的 dashboard 镜像实现
# （runs.py _base_run_id）并不存在（悬空引用已删）。本函数保留「or run_id」
# 兜底：整段皆后缀剥空的极端形态按原样返回，归属解析不产空键。
def _api_stall_base_run_id(run_id: str) -> str:
    from core.agent_runner.run_files import strip_run_id_suffixes

    stripped = strip_run_id_suffixes(run_id)
    return stripped or run_id


def _read_terminal_run_metrics(path: Path) -> "dict | None":
    """读 run jsonl 尾部窗口内最近一条终态 run_metrics 行。

    返回该行 dict（零样本行 latency_max=None 也返回——「已收尾」事实成立，
    调用方据 latency_max 判级）；终态行未落（在途 run）或尾部窗口内无该行
    时返回 None（调用方不标记 seen、留待收尾后下一轮巡检再评估）。行级
    JSON 解析失败/非 object 行跳过（与 dashboard run_metrics 索引同款防护
    口径）。OSError 向上抛出由调用方按跳过处置。
    """
    first_line_truncated, data = _read_tail_lines(path, _API_STALL_TAIL_WINDOW)
    lines = data.splitlines()
    if first_line_truncated:
        lines = lines[1:]  # mid-line 切入丢截断残行（单点契约，消费方丢首元素）
    found: dict | None = None
    for line in lines:
        line = line.strip()
        # 预筛用值子串判据（code-review item c56b84bf6313）：``"run_metrics"``
        # 带引号形态与序列化分隔符无关——不依赖写侧 json.dumps 默认分隔符
        # ``": "``（写侧收口 run_files.append_run_line / runner 转录透传均为
        # 默认分隔符，但契约未钉死，写侧改紧凑分隔符时旧 ``"type": "…"``
        # 带空格判据会恒不命中、终态判定静默退化为 None）。放宽的伪命中面
        # 由下方解析后 type 字段复核兜住，正确性不变。
        if '"run_metrics"' not in line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "run_metrics":
            found = entry  # 取窗口内最近一条（同文件重试链多条时新值胜出）
    return found


# result 终态事件的 error 形态子型（与 runner._run_agent 终态语义校验同款
# 白名单外判失败口径，runner.py「rc==0 但 result 标记为 error 时仍判失败」）。
_RESULT_ERROR_SUBTYPES = frozenset({"error", "error_during_execution"})


def _read_terminal_result_event(path: Path) -> "dict | None":
    """读 run jsonl 尾部窗口内最近一条 ``type=result`` 终态事件。

    success 终态豁免（验收 4「曾停滞但正常完成」）的取数单源：result 事件
    由轮询环保证落文件末行附近（runner 读线程 join 后落盘），尾部窗口读取
    语义完备。读侧防护与 ``_read_terminal_run_metrics`` 同款——
    ``'"result"'`` 值子串预筛（格式无关判据，见彼处注释）+ 解析后复核
    type 字段（转录伪命中行：嵌入代码/JSON 样例/prompt 回显，不复核会顶替
    真实事件）。无 result 事件
    （崩溃/强杀/在途 run）返回 None——调用方按「无成功证据」不豁免处置。
    OSError 向上抛出由调用方按跳过处置。
    """
    first_line_truncated, data = _read_tail_lines(path, _API_STALL_TAIL_WINDOW)
    lines = data.splitlines()
    if first_line_truncated:
        lines = lines[1:]  # mid-line 切入丢截断残行（单点契约，消费方丢首元素）
    found: dict | None = None
    for line in lines:
        line = line.strip()
        if '"result"' not in line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get("type") == "result":
            found = entry  # 取窗口内最近一条（最终终态为准）
    return found


def _result_event_is_success(ev: "dict | None") -> bool:
    """result 终态事件的成功判定（判据镜像 runner 伪装成功校验，单源语义）。

    ``is_error`` 真值或 ``subtype`` ∈ error 形态集判失败；键缺省 subtype 按
    success 处理（对齐 runner ``.get("subtype", "success")``）；无 result
    事件（崩溃/强杀路径无成功证据）判失败——豁免只放行「确有成功终态证据」
    的 run，滞后升级面不得因证据缺失被静默豁免。
    """
    if not isinstance(ev, dict):
        return False
    if ev.get("is_error"):
        return False
    return ev.get("subtype", "success") not in _RESULT_ERROR_SUBTYPES


def _parse_run_event_ts(value) -> "float | None":
    """解析 run jsonl 行的 timestamp（ISO 字符串或 epoch 数值）；缺失/异常
    返回 None。

    与 latency._default_ts_parser / runner._parse_event_timestamp 同口径
    （数值非布尔直通；ISO 走 timelib.parse_ts，naive 按本地时区解读）；
    本文件不 import latency 模块（admin_monitor 侧独立消费面，且 parse_ts
    已在顶部导入），语义一致性由测试锁定。
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        dt = parse_ts(str(value))
    except (ValueError, TypeError):
        return None
    return dt.timestamp() if dt is not None else None


def _estimate_run_wallclock_seconds(path: Path) -> "float | None":
    """以 run jsonl 首个/末个带 timestamp 行的时戳差估算 run 墙钟秒。

    终态盘点占比档数据源（evo-add-run-stall-budget-warning 1.1）：转录行
    run_metrics 行无 duration_seconds 键（该键实测在 daemon 结构化日志
    metrics 行），墙钟按 design 约定以「首行 prompt 时戳 → 尾窗最后带时戳
    行时戳」差估算。转录事件普遍自带 timestamp（harness 透传 + runner 自写
    行），尾部窗（复用 _API_STALL_TAIL_WINDOW，256KB）最后带时戳行即终态
    行时戳代理。起止任一不可解析或墙钟 ≤0 返回 None——调用方按占比档跳过
    处置（仅按绝对值档判）。OSError（stat/open/读失败）向上抛出，由调用方
    按「本轮跳过不标记（下轮重试）」处置。

    读侧防护与 _read_terminal_run_metrics 同款：``"timestamp"`` 子串预筛 +
    逐行 json.loads 容错（截断残行/转录伪命中行解析失败即跳过）。
    """
    with path.open("rb") as f:
        head = f.read(_RUN_STALL_HEAD_WINDOW).decode("utf-8", "replace")
    start_ts = None
    for line in head.splitlines():
        line = line.strip()
        if "timestamp" not in line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict):
            start_ts = _parse_run_event_ts(entry.get("timestamp"))
            if start_ts is not None:
                break
    first_truncated, tail = _read_tail_lines(path, _API_STALL_TAIL_WINDOW)
    lines = tail.splitlines()
    if first_truncated:
        lines = lines[1:]  # mid-line 切入丢截断残行（单点契约，消费方丢首元素）
    end_ts = None
    for line in reversed(lines):
        line = line.strip()
        if "timestamp" not in line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict):
            end_ts = _parse_run_event_ts(entry.get("timestamp"))
            if end_ts is not None:
                break
    if start_ts is None or end_ts is None:
        return None
    wall = end_ts - start_ts
    return wall if wall > 0 else None


def _last_tail_dict_entry(path: Path) -> "dict | None":
    """读 run jsonl 尾部窗口内末个 dict 事件（两个尾读方法的单点解析体）。

    「尾读窗口（_RUN_TAIL_READ_WINDOW）+ 截断首行丢弃 + 逐行 strip/
    json.loads 容错 + 取最后一个 dict 事件」的解析口径收敛于此（原为
    AdminMonitor._run_terminal_error_text / _run_terminal_status 两份逐行
    拷贝，解析口径演进须双处同步，故归并防漂移；读窗与边界判定此前已
    收敛到 _read_tail_lines 单点）。OSError 向上抛出，由调用方按各自
    fail-closed 语义处置（"" / "empty"）；窗口内无 dict 事件返回 None。
    """
    first_line_truncated, tail = _read_tail_lines(path, _RUN_TAIL_READ_WINDOW)
    lines = tail.split("\n")
    if first_line_truncated:
        lines = lines[1:]
    last = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            last = entry
    return last


# ── 孤儿处置收敛的生效核查（evo-add-admin-orphan-disposition-effect-check）──
# global 占位记法归一：DISPOSITION 记录 spec="global"（daemon 级唤起写占位），
# SIGNAL 记录 spec=None——unhandled_signal_for 严格相等匹配须先归一，否则对
# 429 现场形态（信号 spec=null + 处置 spec="global"）永不命中。
_ORPHAN_GLOBAL_SPEC_PLACEHOLDER = "global"
# 组 spec=global/None 时的日志对账窗口松弛（秒）：处置组记录 created 邻域
# 内的解冻族 Transition 留痕才算本组动作的生效证据（动作发生在唤起后、
# 终态落账前，留痕时刻与记录 created 同源时钟，松弛只吸收写入次序抖动）。
_ORPHAN_EFFECT_LOG_SLACK_SECONDS = 300
# 解冻族留痕的「人为裁决」通道集：dashboard/admin 动作（manual）与恢复/解冻
# 链路（recovery）。auto 通道的状态迁移不构成本判据的生效证据（自动链路
# 本就受冻结剥离约束，且与「人工/处置动作已生效」的核查语义无关）。
_ORPHAN_EFFECT_DELIBERATE_CHANNELS = frozenset({"manual", "recovery"})
# 解冻族 Transition 留痕形态（_finish_transition 成功行：f"Transition: "
# f"{spec} {old} → {new}"）；刻意不匹配 "Gate transition: " 前缀（门禁自动
# 逃生门，非人为裁决证据）。
_ORPHAN_UNFREEZE_TRANSITION_RE = re.compile(r"^Transition: (\S+) blocked → (\S+)\s*$")
# ── 处置后合法推进轨迹（evo-admin-orphan-effect-generation-aware 1.1）──
# 代际感知的轨迹成功行匹配契约（关键：MUST NOT 逐字复用解冻族
# _ORPHAN_UNFREEZE_TRANSITION_RE 与 deliberate-channel 过滤——解冻族锚定
# blocked 且刻意排除 Gate 前缀、deliberate 过滤排除 auto，事故的两条决定性
# 轨迹行（Gate transition: 复位 blocked→testing channel=recovery 与普通
# Transition: testing→verified channel=auto）恰好各被其一排除）。仅认成功行
# 形态（_finish_transition INFO 成功行 f"{label}: {spec} {old} → {new}"）；
# Cannot/Invalid/Idempotent/Frozen-stripped 等非成功出口天然不匹配。
_ORPHAN_ADVANCE_TRANSITION_RE = re.compile(r"^Transition: (\S+) (\S+) → (\S+)\s*$")
_ORPHAN_ADVANCE_GATE_TRANSITION_RE = re.compile(
    r"^Gate transition: (\S+) (\S+) → (\S+)\s*$"
)
# 新代际信号条目的类型键：独立于旧组 sig_type（若复用旧键，孤儿扫描 ④ 门
# unhandled_signal_for 按组 sig_type 查询会命中新条目、每轮重扫描重转记，
# 形成同键回环）。条目为回链留痕形态（开立即 handled 终态），不进未处理
# 人工告警面、不触发人工升级或仲裁调查，故不在 SIGNAL_SEVERITY /
# SIGNAL_RECOMMENDATION 注册表面（留痕不入人工告警词表）。
_ORPHAN_SUPERSEDED_GENERATION_SIGNAL_TYPE = "superseded_generation"
# ── 提交类旁证 / STATE 旁证（evo-admin-orphan-effect-evidence-expansion）──
# 提交类旁证的 git 只读查询超时（对齐跨日复发检索 _CROSSDAY_SEARCH_TIMEOUT_
# SECONDS；git 不可用/非仓库/超时按提交类家族无证据处理，fail-closed 不阻塞
# 其余家族，通道参照 core/deliverables.py:1997、core/code_review.py:826 先例）。
_ORPHAN_EFFECT_GIT_TIMEOUT_SECONDS = 30
# 归档收尾提交的消息家族前缀：归档入库（[fenix] archive: <spec> 归档入库）
# 与 admin 收尾动作（[fenix] admin: 提交 <spec> 归档删除收尾…）。
_ORPHAN_EFFECT_FINALIZE_COMMIT_PREFIXES = ("[fenix] archive:", "[fenix] admin:")
# 归档收尾提交的收尾关键词约束：admin 前缀消息可能提及 spec 名但非收尾动作，
# 「前缀 ∧ 关键词 ∧ spec 名」三条件同时满足才命中（单一条件不命中防假阳性）。
_ORPHAN_EFFECT_FINALIZE_COMMIT_KEYWORDS = ("归档", "收尾")
# global 组 spec 名 token 提取（提取不到不猜）：≥3 段小写 kebab-case（本仓
# spec 命名形态 evo-add-xxx / fix-xxx / add-xxx…）；过短英语复合词（merge-
# back、code-review 等）不取。误取由 STATE 无条目/提交消息不匹配兜底
# （fail-closed），仅作提取指针、不构成证据本身。
_ORPHAN_SPEC_NAME_TOKEN_RE = re.compile(
    r"(?<![\w-])([a-z0-9]+(?:-[a-z0-9]+){2,})(?![\w-])"
)
# 分支名尾部派发时间戳剥离（fenix/<spec>-<ts> → spec）：仅剥 ≥10 位纯数字
# 尾段（epoch 秒/毫秒）；-7c1997 类十六进制短后缀是 spec 名组成部分，不剥。
_ORPHAN_SPEC_TOKEN_DISPATCH_TS_RE = re.compile(r"-[0-9]{10,}$")
# merge commit / 归档收尾提交家族锚定的「派发时间戳」放行段（两处共用：
# _is_orphan_merge_commit / _is_orphan_finalize_commit，
# 与上行 _ORPHAN_SPEC_TOKEN_DISPATCH_TS_RE 的串尾锚定口径同向，code-review
# f87ef32726a2）：spec 名后允许紧跟「连字符 + ≥10 位数字」，但数字段后必须
# 到串尾或引号/空白/常见标点分隔符——fix-x-<ts>-backup、fix-x-<ts>abc 等
# 「时间戳段后仍有后缀」形态不再误命中（否则窗口内恰好合并的他人同名前缀
# 分支会被误当本 spec 的 merge-back 证据提前收口底层信号，正是 fail-closed
# 要防的假闭环方向）。
_ORPHAN_MERGE_TS_LOOKAHEAD = (
    r"(?!\w|-(?!\d{10,}(?:$|[\s'\",;)])))"
)
# 单组 spec 名候选上限（边界防失控文本产生的候选膨胀）。
_ORPHAN_SPEC_NAME_TOKEN_LIMIT = 5


def _normalize_orphan_group_spec(spec):
    """处置组 spec 记法归一（None↔"global"）：空值/占位 "global" → None。

    SIGNAL 记录的 daemon 级形态是 spec=None，DISPOSITION 记录是
    spec="global"——关联信号匹配（unhandled_signal_for）与全局形态判定
    都以归一后的 None 为准。

    code-review item a25cb6925069：非 str 脏形态（dict/int 等异常写入）
    拒为 None——消费点（unhandled_for/unhandled_signal_for 关联匹配、
    升级记录落盘、STATE 对账）均按 str 严格相等假定，原样透传非 str 对象
    查询恒不命中（在飞互斥与重派计数守卫被静默致盲）；拒入 None 退化为
    daemon 级宽口径，与「宁可漏收敛不可抢在飞 run 的信号」的既有
    fail-closed 取向同向。返回的 str 统一 strip，与空值判定同口径。
    """
    if not isinstance(spec, str):
        return None
    s = spec.strip()
    if not s or s.lower() == _ORPHAN_GLOBAL_SPEC_PLACEHOLDER:
        return None
    return s


def _orphan_signal_query_spec(spec, signal_type) -> Optional[str]:
    """孤儿处置组 → 关联 SIGNAL 记录的 spec 查询口径归一（单源）。

    三种记法形态（evo-fix-stray-escalation-evidence-budget 2.1/R3）：

    - 组 spec=None/"global"（daemon 级唤起占位）→ 归一 None——既有
      ``_normalize_orphan_group_spec`` 口径，行为不变；
    - 组 spec=<项目名> ∧ signal_type 属 ``SPEC_LESS_STORED_SIGNAL_TYPES``
      （daemon 级散件盘点等 spec-less 信号）：SIGNAL 记录落盘固定
      spec=None（如 ``stray_wip._append_signal`` payload ``"spec": None``），
      项目名只在摄取唤起时经 ``evidence_project`` 解析进 signal dict /
      DISPOSITION（``_worker`` 落 ``signal.get("spec") or disp.spec``）——
      严格相等查询恒不命中，2026-10-24 事故（6.6MB evidence 撑爆处置，
      46h 悬空零升级）的关联失配根因；对该类型白名单按宽口径归一 None
      （(signal_type, 信号 spec=None) 关联）；
    - 其余（组 spec=<spec 名> 的项目级信号）→ 原样透传，窄口径不变。

    消费点：孤儿巡检的重派/升级关联判定（unhandled_signal_for /
    unhandled_for 去重查询）；项目级信号的查询口径不受影响。
    """
    normalized = _normalize_orphan_group_spec(spec)
    if normalized is None:
        return None
    if signal_type in SPEC_LESS_STORED_SIGNAL_TYPES:
        return None
    return normalized


def _backfill_spec_less_signal_spec(signal: dict, sig_rec: dict) -> None:
    """SPEC_LESS 存储信号重派车道共用单源：signal spec 缺失时按 evidence「项目名=」回填。"""
    sig_type = str(signal.get("signal_type") or "")
    if not signal.get("spec") and sig_type in SPEC_LESS_STORED_SIGNAL_TYPES:
        resolved = evidence_project(str(sig_rec.get("evidence") or "")) or None
        if resolved:
            signal["spec"] = resolved


# prompt_too_long/api 400 终态签名的结构化 terminal_reason 词表
# （evo-fix-stray-escalation-evidence-budget 2.1）：prompt_too_long 为 CLI
# 结构化终态标记（2026-10-24 事故实录形态 terminal_reason=prompt_too_long
# + api_error_status=400）；api_error 为既有结构化 API 错误终态标记
# （provider_circuit 同名判据）。两形态叠加 api_error_status=400 判定。
_PTL_TERMINAL_REASONS = frozenset({"prompt_too_long", "api_error"})


def _result_event_is_prompt_too_long_api400(ev) -> bool:
    """run 转录 result 事件是否命中 prompt_too_long/api 400 终态签名（单源判定）。

    判据（design：终态签名检测，parse_api_error_status 单源）：
    - 结构化 terminal_reason == "prompt_too_long"：CLI 对提示词超长的专属
      终态标记，本身即 API 400 形态，直接命中（2026-10-24 事故实录）；
    - 其余形态看 api_error_status：结构化字段优先（int/数字串均可），
      缺失时回退 parse_api_error_status 对 result/error 文本的单源解析
      （provider 网关 400 文本形态）；解析出 400 且 terminal_reason 在
      词表内（或缺失）才计入——terminal_reason 与状态码双锚，防把其它
      形态文本里的 400 误判成本签名。

    处置记录 error/failure_evidence 仅 generic 文案（"claude CLI failed:
    Exit code: 1…"），不得作为判据——本函数只消费 run 转录 result 事件。
    """
    if not isinstance(ev, dict):
        return False
    reason = str(ev.get("terminal_reason") or "")
    if reason == "prompt_too_long":
        return True
    from core.agent_runner.provider_circuit import ProviderCircuit

    status = ev.get("api_error_status")
    if status is None:
        text = "\n".join(str(ev.get(k) or "") for k in ("result", "error"))
        status = ProviderCircuit.parse_api_error_status(text)
    try:
        is_400 = int(status) == 400
    except (TypeError, ValueError):
        return False
    return is_400 and (not reason or reason in _PTL_TERMINAL_REASONS)


# ── 无驱动判定（orphaned-state-signal R1 共用口径）──────────────────────
# admin_monitor._detect_orphaned_state 与 event_bus._recover_one 的 testing
# 恢复出口共用同一「无驱动」判定，防止双路径重复触发/口径漂移（design D6）。


def _pgrep_live_worktree(spec_name: str) -> bool:
    """pgrep 匹配 ``.claude/worktrees/{impl,verify,repair}-<spec>-*`` 的 claude 进程。

    与 event_bus.EventBus._pgrep_live_worktree 同语义（fix-dispatch-orphan
    D4 存活探测）；抽为模块级供 admin 检测与 event_bus 恢复共用同一口径。

    orphaned-state-probe-calibration 1.4：匹配集补入 ``repair``（worktree 目录
    名 ``repair-<spec>-<ts>``，core/worktree_manager.py:3479）——修复 repair 通道
    进程存活失明（2026-09-15 误报根因②）；事件间隙大于 ORPHANED_RUN_GRACE_SECONDS
    =120s 的残留窗口由本判据兜住。

    处置记录（fix-robustness-edge-cases 1.1，书面 defer）：``pgrep -f
    "{prefix}-{spec}-"`` 是 cmdline 子串匹配，spec 名互为前缀（fix-x vs
    fix-x-y）时 fix-x-y 的活跃进程会误证 fix-x 存活。判定对象是 worktree
    目录名而非 run 流文件，不在本 SPEC「run 流文件」字面范围内；误判方向
    为 fail-open（多做「存活」判定，不会误报 stuck/误杀），修复需先枚举
    worktree 目录再精确匹配，机制不同。承接方：待后续 worktree 活性相关
    SPEC 处理，本 SPEC 不引入。

    code-review item 780797acccdb：spec 名经 ``re.escape`` 转义后再拼模式，
    spec 名含正则元字符不再放大匹配集（同向 fail-open 的另一失真形态，
    本侧已修；event_bus 同名方法委托本实现，两路径同口径）。

    add-harness-adapter-layer 5.1：车道前缀 patterns 改经 current adapter
    （``worktree_pgrep_patterns``，claude 值 ``{impl,verify,repair}-
    <re.escape(spec)>-`` 与原字面量循环逐字节全等，re.escape 转义已收进
    adapter）。
    """
    # 函数内延迟解析：core.agent_runner 包初始化即拉入 runner 重链，
    # admin_monitor 不可成为其导入下游（同 proc_utils.is_claude_process 理由）。
    from core.agent_runner.harness import current_worktree_pgrep_patterns

    try:
        for pattern in current_worktree_pgrep_patterns(spec_name):
            # 前缀互撞（spec 名互为前缀）仍按上方处置记录 defer。
            res = subprocess.run(
                ["pgrep", "-f", pattern],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                return True
    except (subprocess.SubprocessError, OSError):
        return False
    return False


# ── evo-env-fix-reverify-linkage：待重评标记 / 回执句柄的状态文件 IO ──────
# 单进程内 admin_monitor 巡检线程与处置链 worker 线程都会写（chain-closed
# 接续复位与互斥登记），实例锁兜并发；跨进程由 daemon 单例保证。

_ENV_FIX_STATE_LOCK = threading.Lock()


def _load_env_fix_state(path: Path) -> dict:
    """状态文件读取（缺失/损坏/形态不符按空表降级，fail-open）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    # 形态归一（同 _load_history/_load_crossday_memory 的 isinstance 口径）：
    # 合法 JSON 的非 object 形态（手工编辑成 []/字符串等）按空表降级——
    # 原样透传会让写侧 data[str(spec)]=… 抛 TypeError、读侧 .items() 抛
    # AttributeError，异常沿处置/巡检链扩散，违背本 helper 的 fail-open 契约
    # （code-review item bb4441744b55）。
    return data if isinstance(data, dict) else {}


def _save_env_fix_state(path: Path, data: dict) -> bool:
    """状态文件原子替换写（mkstemp + fsync + os.replace）；失败返回 False。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name,
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except Exception:
        return False


def register_env_fix_reverify_recheck(project_root, spec: str, *,
                                      signal_type: str = "", source: str = "",
                                      run_id: str = "", logger=None) -> bool:
    """登记环境阻塞复位待重评标记（1.2 单源写入口，spec 维度幂等 upsert）。

    复位因「处置在飞互斥」被跳过时调用；互斥解除后的下一巡检周期由
    ``AdminMonitor._consume_env_fix_reverify_rechecks`` 重评消费并完成迁移，
    标记消费后清除——恢复不再只能等 blocked_stuck 60 分钟阈值兜底。写入
    失败 fail-open（返回 False 留 WARNING）：登记缺失只回落既有阈值兜底，
    不产生新故障面。
    """
    path = Path(project_root) / ENV_FIX_REVERIFY_RECHECK_REL
    with _ENV_FIX_STATE_LOCK:
        data = _load_env_fix_state(path)
        data[str(spec)] = {
            "spec": str(spec),
            "signal_type": str(signal_type or ""),
            "source": str(source or ""),
            "run_id": str(run_id or ""),
            "registered_at": time.time(),
        }
        ok = _save_env_fix_state(path, data)
    if not ok and logger is not None:
        try:
            logger.warning(
                "admin_monitor", f"env 阻塞复位待重评标记写入失败: spec={spec}"
            )
        except Exception:
            pass
    return ok


def load_env_fix_reverify_rechecks(project_root) -> dict:
    """读全部待重评标记（{spec: marker}；缺失/损坏按空表）。"""
    return _load_env_fix_state(
        Path(project_root) / ENV_FIX_REVERIFY_RECHECK_REL
    )


def clear_env_fix_reverify_recheck(project_root, spec: str) -> bool:
    """消费后清除待重评标记（不存在视为已清除，幂等）。"""
    path = Path(project_root) / ENV_FIX_REVERIFY_RECHECK_REL
    with _ENV_FIX_STATE_LOCK:
        data = _load_env_fix_state(path)
        if str(spec) not in data:
            return True
        data.pop(str(spec), None)
        return _save_env_fix_state(path, data)


def record_env_fix_receipt(project_root, spec: str, *, expected_status: str,
                           expected_run_type: str, run_id: str = "",
                           signal_type: str = "", source: str = "",
                           window_minutes: float | None = None,
                           logger=None) -> dict:
    """写处置回执句柄（2.1 单源写入口）：预期终态 + 预期 run 类型 + 判定窗。

    「闭环/复位/入队 verifier」类处置动作在终态回写与链 closed 两点调用；
    巡检侧 ``AdminMonitor._check_env_fix_receipts`` 窗满核验落地。spec 维度
    一条（同 spec 新处置覆盖旧回执）。写入失败 fail-open（句柄照返、不抛）：
    回执句柄静默丢失会让窗满核验面失效，logger 在场时按
    ``register_env_fix_reverify_recheck`` 同款留 WARNING。
    """
    path = Path(project_root) / ENV_FIX_RECEIPTS_REL
    handle = {
        "spec": str(spec),
        "expected_status": str(expected_status),
        "expected_run_type": str(expected_run_type),
        "window_minutes": float(
            window_minutes if window_minutes is not None
            else ENV_FIX_RECEIPT_WINDOW_MINUTES
        ),
        "run_id": str(run_id or ""),
        "signal_type": str(signal_type or ""),
        "source": str(source or ""),
        "created_at": time.time(),
    }
    with _ENV_FIX_STATE_LOCK:
        data = _load_env_fix_state(path)
        data[str(spec)] = handle
        ok = _save_env_fix_state(path, data)
    if not ok and logger is not None:
        try:
            logger.warning(
                "admin_monitor", f"处置回执句柄写入失败: spec={spec}"
            )
        except Exception:
            pass
    return handle


def load_env_fix_receipts(project_root) -> dict:
    """读全部待核验回执（{spec: handle}；缺失/损坏按空表）。"""
    return _load_env_fix_state(Path(project_root) / ENV_FIX_RECEIPTS_REL)


def clear_env_fix_receipt(project_root, spec: str) -> bool:
    """核验后清除回执（不存在视为已清除，幂等）。"""
    path = Path(project_root) / ENV_FIX_RECEIPTS_REL
    with _ENV_FIX_STATE_LOCK:
        data = _load_env_fix_state(path)
        if str(spec) not in data:
            return True
        data.pop(str(spec), None)
        return _save_env_fix_state(path, data)


def env_fix_receipt_landed(entry, project_root, handle: dict, *,
                           now: Optional[float] = None) -> "tuple[bool, str]":
    """回执落地判定（2.1 单源复核口径）：返回（落地?, 证据描述）。

    两通道任一命中即落地：
    ① STATE 已迁移到预期终态（``entry.status == expected_status``）；
    ② 判定窗开启以来存在预期类型（verify-/impl- 前缀）且归属该 spec 的
       run 文件（派发落地证据——迁移可能已被后续轮次推进，run 在场即可）。
    """
    if now is None:
        now = time.time()
    spec = str(handle.get("spec") or "")
    expected_status = str(handle.get("expected_status") or "")
    if (
        isinstance(entry, dict) and expected_status
        and str(entry.get("status") or "") == expected_status
    ):
        return True, f"STATE 已迁移到预期终态 status={expected_status}"
    expected_run_type = str(handle.get("expected_run_type") or "")
    prefixes = ENV_FIX_RECEIPT_RUN_PREFIXES.get(expected_run_type) or ()
    created_at = float(handle.get("created_at") or 0)
    if prefixes and project_root is not None and spec:
        runs_dir = Path(project_root) / ".fenix" / "runs"
        # 双源候选（item ca831705c341）：顶层 ∪ archive/——runs 保留清理
        # 按「终态即移出」每拍把终态 run 移入 archive/，判定窗内快速收尾的
        # 预期类型 run 可能已入归档，只扫顶层会把已落地的处置误判未落地
        # （receipt_landing=invalid + 误发升级告警，回执一次性消费不可自
        # 愈）。对齐 _check_api_round_stall_escalated 的既有双源口径
        # （evo-stall-signal-archive-scan-reconciliation 1.1）；archive/
        # 不存在时 pathlib glob 返回空序列不抛错。
        try:
            candidates = list(runs_dir.glob("*.jsonl")) + list(
                (runs_dir / "archive").glob("*.jsonl"))
        except OSError:
            candidates = []
        for p in candidates:
            stem = p.stem
            if not any(stem.startswith(px) for px in prefixes):
                continue
            if AdminMonitor._spec_from_run_id(stem) != spec:
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:
                # 逐文件守卫（item c2ee9a2f0d08）：glob 列举与 stat 之间
                # 的并发窗口里单个候选被清理/归档移走时只跳过该文件、继续
                # 扫描其余候选——无关文件的瞬时 IO 竞态不应中断核验并翻转
                # 本 spec 的落地裁决（外层整体吞掉后会直接判 landed=False）。
                continue
            if mtime >= created_at:
                return True, f"预期类型 run 已派发: {stem}"
    return False, ""


def execute_env_blocked_reset(spec: str, reset_path: str, *, spec_entry,
                              sm, pm_engine, project_root, logger=None) -> str:
    """环境阻塞复位执行体（evo-env-fix-reverify-linkage 1.1 单源）。

    与处置收尾直通道等价的三步：transition（branch 已合并 →
    ``transition_gate(testing)`` 门禁直通道重验；否则 → ``transition(ready)``
    重实现）+ 清 error + verifier 入队（``handle_event("spec_implemented")``,
    verify 单飞守卫汇聚点，非旁路入队）。in-process 验证在飞时迁移与清
    error 照常、跳过本次 verifier 重派（在飞验证本身即重验）。

    返回执行摘要文案（留痕/回执用）；编程错误/运维异常上抛，由调用方按
    各自通道既有分层语义处理（直接路径升级/降级，链路径闭环不受阻）。
    logger 为 None 时仅执行不落日志（链单例 logger 可缺席）。

    现役调用方对账清单（code-review ac9c3f42e1fd，防双实现回潮）：
    ``_reset_env_blocked_after_disposition``（处置收尾复位，包装互斥守卫/
    待重评标记登记/异常分流/回执写入）与
    ``AdminMonitor._consume_env_fix_reverify_rechecks``（待重评标记巡检
    消费）——迁移三步只此单源，勿在调用侧内联第二份实现。
    """
    _info = getattr(logger, "info", None) if logger is not None else None
    if not callable(_info):
        _info = lambda *a, **k: None  # noqa: E731 — logger 缺席的静默兜底
    if reset_path == "testing":
        verify_inflight = inprocess_verify_active(project_root, spec)
        sm.transition_gate(
            spec, "testing",
            trigger_run_id=None, agent_type=None, channel="recovery",
        )
        sm.update_spec(spec, {"error": None})
        if pm_engine is not None:
            if verify_inflight:
                _info(
                    "admin_monitor",
                    f"env 阻塞处置复位 '{spec}': in-process 验证在飞，"
                    "跳过本次 verifier 重派（在飞验证本身即重验）",
                )
            else:
                pm_engine.handle_event("spec_implemented", spec, spec_entry)
                _info(
                    "admin_monitor",
                    f"env 阻塞处置复位（直通道）：'{spec}' transition_gate"
                    "(testing) + verifier 入队重验",
                )
        else:
            _info(
                "admin_monitor",
                f"env 阻塞处置复位（直通道）：'{spec}' transition_gate(testing)"
                "幂等（pm_engine 缺失，未入队 verifier）",
            )
        # 返回摘要按实际派发动作生成（对齐 _reset_orphaned_after_disposition
        # 的「留痕与实际派发事实一致」措辞修复，code-review 233a99718452）：
        # 在飞跳过分支不得无条件宣称「入队重验」——摘要被消费方直接打进
        # 「待重评标记消费完成」日志，虚报会与「跳过本次 verifier 重派」
        # 日志同轮自相矛盾，误导对账/排障。
        if pm_engine is None:
            return (
                "transition_gate(testing) + 清 error"
                "（pm_engine 缺失，未入队 verifier）"
            )
        if verify_inflight:
            return "transition_gate(testing) + 清 error（在飞验证，跳过重派）"
        return "transition_gate(testing) + 清 error + verifier 入队重验"
    sm.transition(
        spec, "ready",
        trigger_run_id=None, agent_type=None, channel="recovery",
    )
    sm.update_spec(spec, {"error": None})
    _info(
        "admin_monitor",
        f"env 阻塞处置复位：'{spec}' → ready（实现阶段熔断/未合并）",
    )
    return "transition(ready) + 清 error"


def _is_admin_run_id(stem: str) -> bool:
    """run 文件 stem 是否属于处置者 run（administrator / arbiter 前缀）。

    单点定义，两处委托（模块级 ``_has_recent_spec_run`` 与
    ``AdminMonitor._has_recent_progress``），勿二次漂移。处置 run 是**处置
    者**的活动，不是被处置 SPEC 的验证/实现驱动证据
    （fix-recovery-path-blockers D1）——驱动判定 MUST 排除它，否则处置者
    工作全过程该 spec 永恒满足「有近期写活动」→恢复路径永不推进
    （2026-09-18 add-spec-manual-activation 事故：预算耗尽停 testing 后
    75 分钟无任何恢复动作）。归属取用 ``RUN_ID_AGENT_PREFIXES``
    真源（run_files.py），按其携带的 agent_type 判定、不复刻前缀字面量
    （前缀改名不致静默失效），禁硬编码散落。

    add-arbiter-lane 2.1（bc3c07e8 跨类型漏配前科核查点④）：arbiter 车道
    与 administrator 同属处置族——本判定从单类型等值改为处置族集合成员
    判定，漏改此处会让 Arbiter 处置全过程被误判为「spec 有驱动」，恢复
    路径在 Arbiter 调查期间全跳过（与 2026-09-18 事故同根因）。
    """
    from core.agent_runner.run_files import RUN_ID_AGENT_PREFIXES

    for prefix, agent_type in RUN_ID_AGENT_PREFIXES:
        if stem.startswith(prefix):
            return agent_type in _DISPOSER_AGENT_TYPES
    return False


# [fenix-ignore:7514e3abee76] 三处归并已由 commit 9362f29b 收敛为单点本函数（spec/signal_type/exclude_run_id 以参传入），条目所述三份手写副本在当前代码不成立
def _merge_admin_runs(records, spec=None, signal_type=None, exclude_run_id=None) -> dict:
    """DISPOSITION 记录按 ``admin_run_id`` 归并（单一实现，勿二次漂移）。

    三处在飞/孤儿判定共用同一归并本体（``_spec_has_active_admin_run`` /
    ``AdminMonitor._has_active_admin_run_for_spec`` 薄封装 /
    ``_recover_orphaned_dispositions`` 的孤儿扫描），差异仅在过滤条件，
    以参数传入（None = 不过滤）：

      - ``spec`` / ``signal_type``：按记录字段精确相等过滤；
      - ``exclude_run_id``：剔除该 run（重派判定排除正被孤儿处理的中断
        run 自身——其 pending 记录是考察对象，不得自证「已有在飞 run」）。

    返回 ``{admin_run_id: {"final": bool, "has_pending": bool, "rec": dict}}``：
    组内出现任一非 pending 记录即 ``final=True``（已终结 run 含
    superseded/interrupted/escalated 终结后仍滞留 store 的 pending 记录均
    算终结）；``rec`` 为该 run 首条记录（孤儿扫描读 created/spec/
    signal_type 用，final 组不会被消费）。在飞 = 组 ``has_pending`` 且非
    ``final``。
    """
    by_run: dict = {}
    for rec in records:
        if rec.get("kind") != DISPOSITION:
            continue
        if signal_type is not None and rec.get("signal_type") != signal_type:
            continue
        if spec is not None and rec.get("spec") != spec:
            continue
        rid = rec.get("admin_run_id")
        if not rid:
            continue
        if exclude_run_id is not None and rid == exclude_run_id:
            continue
        status = rec.get("status") or rec.get("result")
        info = by_run.setdefault(rid, {"final": False, "has_pending": False, "rec": rec})
        if status == "pending":
            info["has_pending"] = True
        else:
            info["final"] = True
    return by_run


def _spec_has_active_admin_run(
    store, spec: str, logger=None, exclude_run_id=None, records=None
) -> bool:
    """该 spec 是否存在在飞/待派发的 Administrator run（任意 signal_type）。

    fix-recovery-path-blockers D2：按 ``(spec)`` 单键聚合 store 中
    ``kind == DISPOSITION`` 的记录，by_run 归并委托 ``_merge_admin_runs``
    （某 ``admin_run_id`` 组 ``has_pending`` 且无终结兄弟记录才算在飞——
    已终结 run 含 superseded/interrupted/escalated 终结后仍滞留 store 的
    pending 记录均不算），不传 signal_type 过滤：
    admin 处置的 signal_type 可能是 ``verify_env_blocked`` /
    ``manual-intervention`` / ``stuck``，不只有 ``orphaned_state``，
    按 ``(spec, signal_type)`` 精确匹配会漏
    （fix-admin-cross-type-duplicate-dispatch：摄取/到期重派/孤儿重派
    三路径统一收拢到本宽口径，跨 signal_type 的在飞处置必须命中守卫）。

    exclude_run_id：透传 ``_merge_admin_runs`` 既有同名参数（缺省 None
    零迁移）——孤儿重派排除正被孤儿处理的中断 run 自身，其 pending
    记录是考察对象，不得自证「已有在飞 run」；仅排除该 run，不排除
    其他在飞 run。

    records：调用方已持有的全库记录快照（可选，code-review c0df5dd3dbbf）
    ——传入则免重复 ``store.read_all()``：同一巡检周期内对多候选复用入口
    快照，消除每候选一次的全库重读（快照本就含全部 DISPOSITION 记录，
    周期内滞后对互斥语义影响可忽略）。

    模块级单一实现：``AdminMonitor._has_active_admin_run_for_spec`` 与
    ``event_bus`` 的两个守卫调用点都委托本函数（store 作为入参），勿复制
    第二份归并实现。判定异常 fail-open 返回 False（守卫故障不阻断恢复路径），
    异常记 WARNING（logger 可选注入）。
    """
    if records is None:
        try:
            records = store.read_all()
        except Exception as e:
            if logger is not None:
                logger.warning(
                    "admin_monitor",
                    f"_spec_has_active_admin_run 判定异常 fail-open（{spec}）: "
                    f"{type(e).__name__}: {e}",
                )
            return False
    by_run = _merge_admin_runs(records, spec=spec, exclude_run_id=exclude_run_id)
    return any(info["has_pending"] and not info["final"] for info in by_run.values())


# ── evo-admin-awaken-inflight-claim-guard 1.2：进程内派发认领集合 ─────────
# 互斥守卫判定点（摄取线程、submit 入队前）与在飞标记落库点（共享池 worker
# 启动才落 pending DISPOSITION，core/agent_runner/maintenance_runs.py）异时
# 点：共享池排队（fenixd.py max_workers=2，与 code-review checkpoint 共池）
# 时延可达分钟级，期间同 spec 第二唤起过守卫时 pending 记录尚不存在而放行，
# 产生并发 admin run（2026-11-14 实例：两 run span 重叠 3.07 分钟）。认领集
# 合把「在飞可见性」前移到提交点：决定派发后、submit 前登记（键=spec、值=
# 属主令牌+认领时刻），复查与登记同一锁临界区原子完成；worker 终态按令牌
# 匹配释放（释放入口 _admin_dispatch_release_claim，经 maintenance_runs 惰
# 导入接线，先例 runner.py:9526 / maintenance_runs.py:493）。
# 存活界（design）：进程内存态，daemon 重启即清、不持久化；孤儿看护对象是
# store 内 pending DISPOSITION 记录，与认领集合无交集——泄漏面以进程生命
# 周期为界。
_ADMIN_DISPATCH_CLAIMED_SPECS: dict = {}
_ADMIN_DISPATCH_CLAIM_LOCK = threading.Lock()
# R5 命中计数：供审计面区分「让位」与「派发」（dict 形态免 global 声明）。
_ADMIN_DISPATCH_CLAIM_STATS = {"yield": 0}


def _admin_dispatch_release_claim(spec: str, token: str) -> bool:
    """按令牌匹配释放派发认领键（evo-admin-awaken-inflight-claim-guard 1.3）。

    属主令牌为强制约定（design）：``run_administrator`` 为人工通道
    （invoke_manual）与同步回退共用，其 run 未登记认领——按键无条件删除会
    在自动 run 仍排队时误放他属认领、重开竞态窗口；故令牌不匹配（含条目
    已不存在/已被本 run 先前路径释放）一律 no-op 返回 False。「匹配即删除」
    与登记同锁（``_ADMIN_DISPATCH_CLAIM_LOCK``）保证原子。

    返回是否实际释放（True=本调用删掉了自己登记的条目）。
    """
    with _ADMIN_DISPATCH_CLAIM_LOCK:
        entry = _ADMIN_DISPATCH_CLAIMED_SPECS.get(spec)
        if entry is None or entry.get("token") != token:
            return False
        del _ADMIN_DISPATCH_CLAIMED_SPECS[spec]
        return True


def _has_recent_spec_run(project_root, spec: str, now: float, window: float) -> bool:
    """该 spec 是否存在窗口内有写活动的 run 文件（有进度）——非 admin 前缀。

    与 ``AdminMonitor._has_recent_progress`` 同语义（impl/verify/planner/repair
    等非 admin 前缀经 ``_spec_from_run_id`` 归一），模块级供
    ``_detect_orphaned_state`` 与 ``event_bus`` 恢复共用。

    fix-recovery-path-blockers D1：Administrator 的处置 run（admin- 前缀）
    是处置者的活动，不是被处置 SPEC 的驱动证据——判定口径改为「是否存在
    **非 admin 前缀**的、写活动在宽限窗内的 run 文件」。仅有 admin run 时
    MUST 返回 False，使 spec_is_undriven 条件①成立、恢复路径可推进
    （2026-09-18 事故根因：旧判定把处置者活动误判为被处置 SPEC 的驱动，
    导致恢复判定全跳过）。

    ``AdminMonitor._has_recent_progress`` 已改为委托本函数（仅参数适配），
    扫描体唯一，禁二次漂移。
    """
    if project_root is None:
        return False
    runs_dir = Path(project_root) / ".fenix" / "runs"
    if not runs_dir.is_dir():
        return False
    try:
        files = list(runs_dir.glob("*.jsonl"))
    except OSError:
        return False
    for p in files:
        # fix-recovery-path-blockers D1：admin run 是处置者活动，不是被处置
        # SPEC 的驱动证据——排除 admin- 前缀（单点判定 _is_admin_run_id）。
        if _is_admin_run_id(p.stem):
            continue
        if AdminMonitor._spec_from_run_id(p.stem) != spec:
            continue
        try:
            if now - p.stat().st_mtime < window:
                return True
        except OSError:
            continue
    return False


def _build_runs_activity_snapshot(project_root) -> dict:
    """单次 glob+stat 构建 runs 目录活跃快照：``{spec: 最近 run 文件 mtime}``。

    code-review item cfa277dc36e7：_detect_stuck 与 _detect_orphaned_state 旧
    对每个 spec 各自全量 glob+stat（O(spec 数 × run 文件数)，run 文件长期
    累积后单轮巡检要执行数万次 stat，拖慢 admin 巡检线程并连带推迟同线程
    后续检查点），本快照把目录扫描压到每轮一次、两检测器共用。口径与
    ``_has_recent_spec_run`` 一致：排除 admin- 前缀（``_is_admin_run_id``
    单点判定）、stem 还原不出 spec 的文件跳过；同 spec 取最大 mtime——
    「任一文件 mtime 落窗」与「最大 mtime 落窗」等价。glob 失败返回空表
    （与 _has_recent_spec_run 的 OSError → False 同 fail-open 方向）。快照
    生命周期不跨轮：由 ``AdminMonitor._round_runs_activity`` 按轮失效重建。
    """
    if project_root is None:
        return {}
    runs_dir = Path(project_root) / ".fenix" / "runs"
    try:
        files = list(runs_dir.glob("*.jsonl"))
    except OSError:
        return {}
    snapshot: dict = {}
    for p in files:
        if _is_admin_run_id(p.stem):
            continue
        spec = AdminMonitor._spec_from_run_id(p.stem)
        if not spec:
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if mtime > snapshot.get(spec, float("-inf")):
            snapshot[spec] = mtime
    return snapshot


def _runs_activity_recent(snapshot: dict, spec: str, now: float, window: float) -> bool:
    """基于快照的「窗口内有写活动」判定（_has_recent_spec_run 的等价消费形态）。

    快照未含该 spec（无该 spec 的非 admin run 文件）或最近 mtime 超窗 →
    False；判定阈值与逐文件扫描完全一致（``now - mtime < window``）。
    """
    mtime = snapshot.get(spec)
    return mtime is not None and (now - mtime) < window


def inprocess_verify_active(project_root, spec_name: str, *, window_seconds=None) -> bool:
    """daemon 进程内验证是否在飞（evo-inprocess-verify-activity-signal 1.1）。

    in-process 全量验证（daemon 线程内 asyncio.run，无 verify-<spec>-*.jsonl
    run 文件、无独立子进程）对 spec_is_undriven 原四条件全部不可见；本 helper
    补两类活性信号，OR 语义任一命中即 True：

      (a) 线程探测（主判据，零时间窗依赖）：threading.enumerate() 存在名为
          fenix-verifier-<spec> 的活线程（命名单点
          core/pm_engine/dispatch/queue.py agent_worker_thread_name）。
      (b) 进度文件 mtime（辅证）：.fenix/verify-progress/<spec>.json
          （verify_engine._write_progress 既有产物，起跑/逐场景原子写）mtime
          落入独立活动窗口（INPROCESS_VERIFY_ACTIVITY_WINDOW_SECONDS，缺省
          900s）内。MUST NOT 沿用条件①的 120s run 宽限——单场景长批间隔
          实测 4-5 分钟，120s 会把「正在长跑」误判为停滞。

    假阳性防线（design 已接受的风险）：进度文件起跑即写，run 崩溃残留的新鲜
    mtime 可能短暂豁免孤儿判定——以线程探测为主判据、mtime 仅作辅证；OR
    语义下残留风险可接受，下一窗口 mtime 超窗即恢复既有口径。线程臂无时间
    上界（零调参目标）：挂死不退出的 verifier 线程会持续豁免，回收依赖验证
    车道既有超时/升级机制。

    文件缺失 / mtime 超窗 / 线程不在 / 判定异常 → False（fail-open，与
    spec_is_undriven 既有容错同取向：豁免故障不得掩掉真阳性）。
    """
    try:
        expected = agent_worker_thread_name(spec_name, "verifier")
        for t in threading.enumerate():
            if t.name == expected and t.is_alive():
                return True
    except Exception:
        pass  # 线程臂故障不阻塞 mtime 臂（fail-open）
    if window_seconds is None:
        window_seconds = INPROCESS_VERIFY_ACTIVITY_WINDOW_SECONDS
    if project_root is None:
        return False
    progress = (
        Path(project_root) / ".fenix" / "verify-progress" / f"{spec_name}.json"
    )
    try:
        mtime = progress.stat().st_mtime
    except OSError:
        return False  # 文件缺失 / 不可达 → 不豁免
    return (time.time() - mtime) < window_seconds


def spec_is_undriven(
    project_root,
    spec_name: str,
    entry: dict,
    *,
    run_grace_seconds: float = ORPHANED_RUN_GRACE_SECONDS,
    pm_engine=None,
    runs_activity=None,
    pgrep_cache=None,
) -> bool:
    """「无驱动」判定（orphaned-state-signal R1 三条件，同一判定口径）。

    返回 True 当且仅当五者同时成立：
      ① 无活动 run 文件：该 spec 的 run 文件 mtime 均超出 run_grace_seconds
         （任意 run 前缀，含 repair-，orphaned-state-probe-calibration 1.3）；
      ② 无存活 agent 子进程：不存在 impl-<spec>- / verify-<spec>- /
         repair-<spec>- 模式进程（orphaned-state-probe-calibration 1.4）；
      ③ 无待派发：纯归因停泊（spec_is_parked，evo-pure-attribution-parking-
         recovery-guard 1.2）不成立、无 _cancelled_hold / start_after 未到 /
         派发退避（_dispatch_backoff_until）未到期；
      ④ 无排队中的派发条目：pm_engine 给出时，该 spec 无待派发队列条目
         （见下）；
      ⑤ 无进程内验证在飞：daemon 线程 fenix-verifier-<spec> 不存在且
         verify-progress 进度文件 mtime 超独立窗口（inprocess_verify_active，
         evo-inprocess-verify-activity-signal 1.2）。
    任一不成立（长 run 仍在跑 / 进程仍存活 / 有意等待中 / 已入队等待槽位 /
    in-process 验证在飞）→ False——避免把正常长 run 或有意等待误判为孤儿。

    ④ 的由来（2026-09-18 取证，实证误报）：条件 ③ 只覆盖「结构化的有意等待」
    （start_after / 退避 / 取消保持），**不覆盖「已入队、正在等并发槽」**。
    派发成立的判据是 `_enqueue` 成功（引擎对「已入队」与「未派发」两种状态
    不做结构化区分），条目可在队列中等待数十分钟——排队等待时长由
    `agents.max_concurrent` 与优先级窗口共同决定，最坏 = 队列老化开窗
    （initial_wait + floor_levels × step_down，本项目 10+4×10 = 50 分钟）加上
    当前在飞 run 的剩余时长，而这些 run 的吞吐实测为小时级（`run_timeout_seconds`
    缺省 15000s，长 run 常以万秒计）。同一盲区已在假就绪巡检处以
    `PMEngine._queued_for_dispatch`（core/pm_engine/engine.py）豁免，
    本次把它按依赖倒置（注入 pm_engine，不在本模块读引擎状态）补到孤儿探测。

    实证（本 SPEC 'fix-verify-serving-disk-reclaim'）：07:55:24Z 处置直通道
    `transition_gate(testing) + verifier 入队`，条目此后一直在队列（并发槽被
    三个 P5 run 占满），08:07:23Z 与 23 分钟后 08:30Z 两轮巡检均判「无驱动」并
    各唤起一次 Administrator——两次都为误报，40 分钟后该 verifier 才实际起 run。

    ⑤ 的由来（evo-inprocess-verify-activity-signal，2026-10-02 实证误报）：
    全量验证自 verify_engine 三段流水线起改为 in-process 执行（daemon 线程
    fenix-verifier-<spec> 内 asyncio.run，无 verify-<spec>-*.jsonl run 文件、
    无独立子进程），条件 ①② 对它全部不可见。'cimbar-airgap-transfer' 验证
    活跃期被本函数误判孤儿态，两条 orphaned_state 告警（09:50:36Z/10:35:37Z
    本地 17:50:36/18:35:37），recovery 出口（event_bus._recover_testing）与
    处置复位直通道（_reset_orphaned_after_disposition）先后重派，三个 23 场景
    全量批交错执行，外加 $1.289 admin 调查 run（admin-cimbar-airgap-transfer-
    1790934636）。补条件 ⑤：线程探测零调参为主判据、进度文件独立窗口 mtime
    （900s，非条件 ① 的 120s——单场景长批间隔实测 4-5 分钟）为辅。条件 ①
    保持不动：legacy 外置 verifier 车道本就被 ①② 覆盖。

    保留 `pm_engine=None`（不判定 ④）：本函数是模块级工具，既有单元测试与
    外部调用只传三参；缺省行为与引入 ④ 之前逐位一致，调用点按需注入。

    ``runs_activity`` / ``pgrep_cache``（code-review item cfa277dc36e7，可选）：
    传入每轮巡检级的 runs 目录快照（``_build_runs_activity_snapshot`` 产物）
    与 pgrep 结果缓存 dict 时，条件 ①② 改消费缓存——同轮内同 spec 只做一次
    目录 stat 与一次 pgrep 子进程派生，判定阈值不变；缺省 None 保持既有逐次
    扫描行为（event_bus 恢复出口与既有测试不受影响）。

    admin_monitor 检测在此之上叠加「状态停留超短阈值」；event_bus 恢复在此
    之上叠加 _inconclusive_attempts 暂停守卫。二者共用本函数 → 同一判定口径。
    """
    if not isinstance(entry, dict):
        return False
    # ③ 有意等待族：纯归因停泊 / 人工取消保持 / start_after 定时 / 派发退避
    # 纯归因停泊（evo-pure-attribution-parking-recovery-guard 1.2）：受理门
    # 拒收转无修复纯归因后 spec 停在 `_frozen_hold` 保持位（frozen 不置位，
    # spec_is_parked 单点判定）——停泊是框架有意等待态，orphaned_state 探测
    # 与 event_bus._recover_testing 恢复出口经本共享判定单点同源豁免：不发
    # 无驱动告警、不 re-triggering verify（勿在任一调用点各写一份停泊检查）。
    try:
        from core.state_machine import spec_is_parked

        if spec_is_parked(entry):
            return False
    except Exception:
        pass  # 判定失败不阻塞（fail-open，与下方 start_after 同容错）
    if entry.get("_cancelled_hold"):
        return False
    try:
        from core.state_machine import start_after_pending

        if start_after_pending(entry):
            return False
    except Exception:
        pass  # 判定失败不阻塞（fail-open，与既有恢复路径同容错）
    try:
        from core.pm_engine.dispatch import Dispatcher

        if Dispatcher._dispatch_backoffed(entry):
            return False
    except Exception:
        pass  # 同上 fail-open
    # ② 无存活 agent 子进程（pgrep_cache 传入时按轮缓存：同轮内同 spec 幂等，
    # 三个前缀的 pgrep 子进程派生不再随消费方数量放大）
    if pgrep_cache is not None and spec_name in pgrep_cache:
        alive = pgrep_cache[spec_name]
    else:
        alive = _pgrep_live_worktree(spec_name)
        if pgrep_cache is not None:
            pgrep_cache[spec_name] = alive
    if alive:
        return False
    # ① 无活动 run 文件（runs_activity 快照传入时零逐文件 stat：快照已含该
    # spec 全部非 admin run 文件的最近 mtime，窗口判定与逐文件扫描等价）
    if runs_activity is not None:
        recent = _runs_activity_recent(
            runs_activity, spec_name, time.time(), run_grace_seconds
        )
    else:
        recent = _has_recent_spec_run(
            project_root, spec_name, time.time(), run_grace_seconds
        )
    if recent:
        return False
    # ④ 无排队中的派发条目（调用方注入 pm_engine 时判定；见 docstring）
    if pm_engine is not None and _queued_for_dispatch(pm_engine, spec_name):
        return False
    # ⑤ 无进程内验证在飞（evo-inprocess-verify-activity-signal 1.2）：
    # in-process 全量验证无 run 文件/无子进程，①② 不可见——线程探测（主）
    # + verify-progress mtime 独立窗口（辅）任一命中即「有驱动」。
    if inprocess_verify_active(project_root, spec_name):
        return False
    return True


def _queued_for_dispatch(pm_engine, spec_name: str) -> bool:
    """spec 是否有待派发条目（孤儿探测豁免用）。

    复用引擎既有的 `_queued_for_dispatch` 豁免实现（core/pm_engine/engine.py，
    假就绪巡检专用），使「已入队等待并发槽」在孤儿探测侧得到同一结论；接口
    不可用 / 判定异常一律 fail-open 返回 False（保持既有上报行为，不因本豁免
    故障掩掉真阳性）。

    行为核对（本 SPEC 实施时以代码为准）：引擎侧读取自己的 `_run_queue`，
    **不触发 `_process_queue`**（无副作用、不改队列、不派发），与 `_enqueue`
    的非阻塞语义一致——故本判定可在任意线程安全调用。
    """
    probe = getattr(pm_engine, "_queued_for_dispatch", None)
    if not callable(probe):
        return False
    try:
        return probe(spec_name) is True
    except Exception:
        return False


# 存量文本冻结标记的 error 前缀（模块级单源，code-review item 4798938c822d）：
# Administrator 为去重/家族收敛人为冻结的历史 error 文案以「frozen:」开头。
# dashboard 侧 admin_actions.clear_spec_error 的 blocked 态豁免守卫与本判定
# 同用此前缀，自本常量导入——前缀口径演进（如收窄/改写）时两侧豁免判据
# 不再各自持有裸字面量副本而漂移。
FROZEN_TEXT_ERROR_PREFIX = "frozen:"

# 人工暂停/冻结文案的显式短语表（code-review item d5143302506e 判据③收窄）：
# 已知产生方为 freeze_spec 的 FREEZE_ERROR_PREFIX「用户指令冻结：…」与人工写入
# 的「用户指令暂停：…」（2026-08-30 误报形态），「用户指令中止」为同族前瞻。
# 裸「用户指令」子串会误命中恰好提及「用户指令」的普通错误文案（如 LLM 叙述
# 「按用户指令跳过某步骤后失败」），把该 spec 的全部自动检测/唤起路径静默关成
# 盲区；显式短语仍按子串匹配（不锚定行首）：存量 spec 文案可能把短语写在句中。
_INTENTIONAL_PAUSE_MARKERS = ("用户指令冻结", "用户指令暂停", "用户指令中止")


def _is_intentionally_paused(entry: dict) -> bool:
    """人工冻结/暂停「有意等待态」三重判据（单点判定，code-review item a1cab4f7bb6c）。

    判据与 _detect_blocked_stuck 既有实现逐字一致（fix-restart-dual-dispatch S4）：
      ① 结构化 ``frozen`` 字段——freeze_spec() 统一入口写入，首要判定，不依赖文案；
      ② error 前缀 ``'frozen:'``——Administrator 为去重/家族收敛人为冻结的
        历史 error 文案（其 blocked/悬置是有意保持的等待态，updated 不会推进）；
      ③ error 含显式暂停/冻结短语（_INTENTIONAL_PAUSE_MARKERS）——人工写入的
        「用户指令暂停/冻结：…」等价于 frozen（2026-08-30 v2-acceptance-suite
        误报），用词在暂停/冻结间漂移；按显式短语识别（code-review item
        d5143302506e 由裸「用户指令」子串收窄：裸子串误命中普通错误文案会把
        该 spec 的自动检测/唤起静默关成盲区）。

    存量 spec 可能仅以历史 error 文本表达冻结（结构化字段未迁移），全部自动
    检测/唤起路径（blocked_stuck / stuck / orphaned_state / _handle_signal 唤起前
    复查 / _force_escalate_stalled）MUST 共用本判定，消除文本回退判据的族内
    漂移——「人工冻结是有意等待态、不自动唤起」的语义在任一路径不得只认
    结构化字段。
    """
    if entry.get("frozen"):
        return True
    err = str(entry.get("error") or "")
    return err.startswith(FROZEN_TEXT_ERROR_PREFIX) or any(m in err for m in _INTENTIONAL_PAUSE_MARKERS)


# [fenix-ignore:a132ca295b06] 多域拆分属架构级重构（需独立设计评审与分域迁移），超出 code-fix 单条最小修复边界，擅自拆分风险大于收益
# ── 夜间静默窗配置非法告警（evo-add-night-window-bool-normalization 1.3）──
# 审查跨窗顺延与 admin 唤起避让两消费点此前对解析失败静默 fail-open，非法
# 窗值零留痕（消费期 WARNING 只挂在 code-fix 车道）。进程级去重集：两消费
# 点共享（任一点告警后另一点同值不重复刷屏），按 str(窗值) 记忆，值变更后
# 重新告警（对齐 code-fix 车道 ``_night_quiet_warned_raw`` 口径）。
_NIGHT_QUIET_INVALID_WARNED: set = set()


def _warn_night_quiet_window_invalid(raw, logger) -> None:
    """夜间静默窗配置非法的 admin 车道消费点告警（与 code-fix 车道同款对等）。

    文案对齐 code-fix 车道消费期 WARNING（code_fix._night_quiet_window），车
    道标识换 admin。停用态排除（对等口径）：显式停用（字符串 off/空串/布尔
    false——布尔同义化后 ``_night_quiet_window_disabled`` 认原始 bool）MUST
    NOT 出非法告警，防与「false＝显式停用」语义冲突制造假告警；缺省键走
    合法缺省窗亦不进本函数。logger 不可用时静默返回（不入去重集，不吞后续
    落痕机会）。复核失败（导入异常）按可能非法放行告警（保守留痕）。
    """
    try:
        from .code_fix import _night_quiet_window_disabled

        if _night_quiet_window_disabled(raw):
            return
    except Exception:  # noqa: BLE001 — 停用态复核失败按可能非法处理
        pass
    if logger is None:
        return
    key = str(raw)
    if key in _NIGHT_QUIET_INVALID_WARNED:
        return
    _NIGHT_QUIET_INVALID_WARNED.add(key)
    logger.warning(
        "admin_monitor",
        f"admin 夜间静默窗配置非法（{key!r}，须形如 HH:MM-HH:MM"
        "（多窗以逗号分隔）且各段 end>start，off/空串关闭），按无窗处理",
    )


def code_review_writeoff_counts_note(result) -> str:
    """审查完成行核销两计数分列段（evo-code-review-snapshot-writeoff-integrity R3）。

    把单值 ``resolved`` 拆为 ``snapshot_closed``（快照核销——本轮未再观测而
    关闭，**非修复成果**）与 ``fixed``（合回修复核销，code-fix-auto）两个
    计数输出：快照核销与真修复在完成行/展示层不可区分、假清零计入修复成果
    的混同面在此收口。旧结果对象（无分列字段的 daemon 旧码在飞形态）按
    0/0 兜底，不让缺字段炸完成行。

    纯函数（模块级单源）：_worker 完成行与本文件的格式断言测试共用同一实现。
    """
    closed = getattr(result, "snapshot_closed", 0)
    fx = getattr(result, "fixed", 0)
    return f"snapshot_closed={closed}, fixed={fx}"


# ── 超龄告警催办（evo-add-adjudication-choice-coverage-and-stale-nudge 2.1/2.2）──
# 24h 附载：Administrator 唤起单点对未 handled 且龄期 ≥24h 的升级/信号类告警
# 附载摘要与 choices（未注册信号只附摘要），单次上限与单条截断防 prompt 撑爆。
# 龄期判定阈值/助手单源在 core/self_review（UNHANDLED_ESCALATION_AGING_HOURS /
# _unhandled_escalation_aging，2.3 起 kind 参数化），此处只引用不复制。
STALE_NUDGE_MAX_ITEMS = 5
STALE_NUDGE_ITEM_TRUNC = 160
# 72h 升档：龄期 ≥72h、未 handled、severity=major 的告警经 update_records
# 升为 critical 并写 stale_severity_bumped_at 防重复。仅对 major 生效——
# critical 不变；warning/minor/info 不动（避免被意外推入 HUMAN_SEVERITIES
# 人工队列造成告警洪泛）。
STALE_SEVERITY_BUMP_HOURS = 72


class AdminMonitor:
    """困境信号检测 + 节流 + 唤起调度。run_once() 为单次检测入口。"""

    def __init__(
        self,
        config: dict,
        state_machine,
        project_root,
        logger,
        store=None,
        agent_runner=None,
        pm_engine=None,
        code_review_executor=None,
    ):
        from .config import ConfigLoader

        self.config = config
        self.admin_cfg = ConfigLoader.get_admin_config(config)
        self.state_machine = state_machine
        self.project_root = Path(project_root)
        self.logger = logger
        self.store = store if store is not None else AdminStore(self.project_root, logger)
        # agent_runner 提供 run_administrator(signal)；None 时只检测、不唤起（测试/禁用态）
        self.agent_runner = agent_runner
        # pm_engine 提供 handle_event/spec_implemented 入队（add-blocked-reverify-lane
        # D2）：env 阻塞处置收尾复位到 testing 后经此派发 verifier 重验；None 时
        # 仅复位状态、不派发（测试替身/独立组件最小上下文），重派由 recovery 兜底。
        self.pm_engine = pm_engine
        self._history_path = self.project_root / ".fenix" / "admin_state_history.json"
        # add-alert-auto-resolve D4：启动首轮扫描执行存量回填（仅一次）
        self._lifecycle_backfilled = False
        # add-code-review-agent-and-quality-tab：code-review 后台派发 executor
        # （对齐 fenixd._admin_executor 形态）——None 时回退同步执行（测试/禁用态）。
        self._code_review_executor = code_review_executor
        # code-review 在途标记（对齐 _evolution_in_flight 形态）：投递即置位、
        # worker 收尾复位。有在途 run 则本轮跳过（D3「单飞」）。
        # 锁定：检查点（admin 巡检线程）与手动信号消费（Fenix Harness 主循环线程）
        # 双线程读-改-写，GIL 不保证「读 False→写 True」原子（check-then-set
        # 竞态：两线程同时通过单飞判定、各自派发同一 run_id 覆盖产物文件），
        # 用锁把判定+置位压成临界区（fix-ocr finding low）。
        self._code_review_in_flight = False
        self._code_review_lock = threading.Lock()
        # 429 限流重派（add-code-review-concurrency-and-429-resilience D4）：
        # _code_review_ratelimit_redispatches：本生命周期内已执行的重派次数
        # （上限 RATELIMIT_REDISPATCH_MAX=1，防限流期重派风暴——重派仍 429 按
        # 既有失败路径收场升级人工）；_code_review_redispatch_timer：冷却到期
        # 延迟重投递的 threading.Timer（同时存在至多一个，防重复排队）。
        self._code_review_ratelimit_redispatches = 0
        self._code_review_redispatch_timer: threading.Timer | None = None
        # 零产物止损（evo-review-empty-product-redispatch 1.1）三件套：
        # - _code_review_empty_redispatches：本生命周期内零产物重派已执行次数
        #   （上限 CODE_REVIEW_EMPTY_PRODUCT_REDISPATCH_MAX=1，与 429 通道各自
        #   独立限次、同为生命周期合计口径）；
        # - _code_review_redispatched_runs：已被任一通道重派过的 run 链登记
        #   （原 run_id 与重派产物 run_id 都登记）——同一 run 链已被任一通道
        #   重派后，其后再次硬门拦截只升级不再重派（双通道互不叠加调度）；
        # - _code_review_redispatch_escalated：升级信号已发出标记——发出后
        #   两通道均不再自动重派（避免与 evo-add-review-night-defer-
        #   snapshot-writeoff 的顺延/抢救面叠加震荡）。锁定：与 429 计数器同
        #   锁（_code_review_lock）内判定+占额，防检查点/重派回调双线程竞态。
        self._code_review_empty_redispatches = 0
        self._code_review_redispatched_runs: set = set()
        self._code_review_redispatch_escalated = False
        # stall 升级重派（evo-add-api-stall-disposition-closeout 2.4）：
        # _code_review_stall_redispatches：本生命周期内已执行的 stall 重派次数
        # （上限 STALL_REDISPATCH_MAX=1，与 ratelimit 配额各自独立、防长尾期
        # 重派风暴）；Timer 与单飞守卫与 429 重派共用同一份骨架（同一
        # _code_review_redispatch_timer 句柄与 _code_review_in_flight 旗标，
        # 至多一个待发 Timer / 至多一个在飞 run 跨三类意图互斥）。
        self._code_review_stall_redispatches = 0
        # api_round_stall 升级信号检测（closeout 2.1）：已评估过终态
        # run_metrics 行的 run 文件 stem 集合（单文件只评估一次——终态行落盘
        # 后不再变化；在途 run 未落行不标记，留待收尾后下一轮巡检评估）。
        self._api_stall_metrics_seen: set = set()
        # 车道×日累计入账去重集合（code-review item ea96c029c489）：键
        # run_id，与上方信号重评面 seen 集分离——seen 集超限整体清空只影
        # 响信号重评；本集合保证终态行终身只入账一次。容量按每轮扫描的在
        # 盘候选茎交集对账收敛（见 _check_api_round_stall_escalated）。
        self._lane_stall_accrued: set = set()
        # 车道×日停滞累计计数器（evo-add-lane-stall-daily-budget-accounting
        # 3.1/3.2）：(lane, date) → {"total_seconds", "runs", "max_seconds"}。
        # 在 api-stall 收尾检测循环内随终态 run_metrics 行同遍累积（零额外
        # IO）；daemon 重启后本 dict 清零，由重启后的首轮巡检重读当日已落账
        # 终态行重建（seen 集同步清空，当日 mtime 过滤防跨日回灌）——重建只
        # 补计数、不补去重（去重走持久指纹位，见 _check_api_round_stall_）。
        self._lane_stall_daily: dict = {}
        # 已发过信号的本进程记忆：(lane, date) 集合——同日命中即跳过
        # merge_signal 调用（省无谓的 last_seen 刷盘）；重启后记忆丢失会再
        # merge 一次，持久键命中仅刷 last_seen 不新增记录，去重语义不受
        # 内存记忆缺失影响。
        self._lane_stall_signal_fired: set = set()
        # 单 run 累计停滞越线档判读记忆（evo-add-run-stall-budget-warning
        # 1.1）：键 run 文件 stem，与 _api_stall_metrics_seen（升级档）**独
        # 立**——评估点顺序约定（design）：本档 MUST 位于升级档
        # latency_max≤300 短路与 success 豁免短路的控制流上游独立判读；若
        # 复用升级档 seen 集，会被其短路标记静默吞掉「单轮均 ≤300s 但累计
        # 越线」与「success 且累计越线」两场景，目标 1 失效。容量随每轮扫
        # 描的在盘候选茎交集对账收敛（与 _lane_stall_accrued 同款，见
        # _check_api_round_stall_escalated 开头）。
        self._run_stall_budget_seen: set = set()
        # decouple-codefix-review-lanes：审查 run stall 看门狗状态（run_id →
        # {"mtime": 产物最新 mtime, "cpu": 进程树 CPU 秒, "since": 双判据开始
        # 同时无进展的 monotonic 时间}）。任一判据有进展即整体重置（design D2
        # 双判据 + 误杀防护）；run 离开在飞即清条目。
        self._review_stall_state: dict = {}
        # add-test-regression-tab：regression 在途标记（对齐 _code_review_in_flight
        # 形态）：投递即置位、worker 收尾复位。锁定：检查点（admin 巡检线程）与
        # 手动信号消费（Fenix Harness 主循环线程）双线程读-改-写，GIL 不保证原子，
        # 用锁把判定+置位压成临界区（同 code_review 同款处理）。
        self._regression_in_flight = False
        self._regression_lock = threading.Lock()
        # alert-noise-governance 3.1：daemon_errors 指纹级冷却状态。
        # _started_at：进程启动锚点（重启后冷却窗 = now − _started_at）；
        # _daemon_fp_escalated_at：fp → 本生命周期内最近一次产生升级信号的时刻
        # （生命周期内用内存时间戳；跨重启识别经 _daemon_fp_known 对账 admin
        # store 既有 daemon_errors 记录的 description 内嵌指纹前缀）。
        self._started_at = time.time()
        self._daemon_fp_escalated_at = {}
        # evo-add-codefix-conn-error-cooldown 3.1：fp → 最近一次失败终态时刻
        # （epoch 秒，逐扫更新；跨日同刻复发判别的记忆事实源，容量上限
        # DAEMON_ERROR_FP_MEMORY_LIMIT）。evo-fix-crossday-recurrence-
        # fingerprint-normalization 2.1：记忆持久化到 CROSSDAY_FP_MEMORY_REL，
        # daemon 重启后加载续用；文件缺失/损坏降级为空记忆（回退两级对账：
        # tail 次新条目 → ≥24h 定向检索，_detect_crossday_recurrence）。
        self._crossday_memory_lock = threading.Lock()
        self._daemon_fp_last_failure = self._load_crossday_memory()
        # code-review item 9427d41c85ef：fixture 判定实例级 TTL 备忘。
        # _fixture_invocation_suppressed 每条信号都走一次 _is_fixture_project
        # （Registry.discover = YAML 读 + 扫描根目录级遍历）；夹具标记实践中
        # 静态，TTL 300s 内同项目只做一次真实解析（条目 (monotonic, bool)）。
        self._fixture_project_memo: dict = {}
        # evo-inflight-spec-amendment-watch 2.1：在飞修订告警指纹备忘（spec →
        # 最近一次告警指纹）。同 spec+修订提交集合不逐扫描周期重复成条；主树
        # 又落新修订 → 提交集变化 → 新指纹允许再次成条。内存态，daemon 重启后
        # 首轮可重复提醒一次（与 latest_signal 冷却互为补充，可接受）。
        self._spec_amendment_fp_alerted: dict = {}

    # ── 配置读取 ────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return bool(self.admin_cfg["enabled"])

    @property
    def interval_minutes(self) -> float:
        return float(self.admin_cfg["interval_minutes"])

    @property
    def cooldown_minutes(self) -> float:
        return float(self.admin_cfg["escalation_cooldown_minutes"])

    @property
    def reschedule_max(self) -> int:
        """中断-重派累计上限，config admin.reschedule_max 可覆盖，非法值回落 2。"""
        raw = self._get_config("admin.reschedule_max", MAX_RESCHEDULE)
        try:
            val = int(raw)
            return val if val >= 0 else MAX_RESCHEDULE
        except (TypeError, ValueError):
            return MAX_RESCHEDULE

    def _get_config(self, key: str, default=None):
        from .config import ConfigLoader

        return ConfigLoader.get(self.config, key, default)

    def _cfg_float(self, key: str, default: float) -> float:
        """配置 float 读取容错（code-review item 05dd3957faf7）。

        非法/缺类型值回落缺省，与 ``reschedule_max`` 的容错风格一致——
        巡检路径不得因单个配置键非法（如 "120m"）抛 ValueError 而中断
        整轮检测（_detect/_detect_orphaned_state 均无兜底）。
        """
        raw = self.admin_cfg.get(key, default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    # ── 主入口 ──────────────────────────────────────────────────

    def run_once(self) -> list:
        """执行一次完整检测：识别信号 → 记录 → 节流判定 → 唤起 Administrator。

        返回本次检测到的信号列表（供测试/审计）。
        """
        if not self.enabled:
            return []

        # code-review item cfa277dc36e7：轮首失效本轮级扫描缓存——runs 目录
        # 快照（spec → 最近 mtime）与 pgrep 结果在单轮内构建/派生一次，供
        # _detect_stuck 与 _detect_orphaned_state 共用，生命周期不跨轮（惰性
        # 构建，本轮首个消费方触发时才发生 IO；半初始化实例由 _round_* 取值
        # 器的 getattr 兜底覆盖，直接调检测器的测试路径同样成立）。
        self._runs_activity_cache = None
        self._pgrep_round_cache = {}

        # 族谱爆炸信号由 pm_engine 在拦截时直接写入 store（父 SPEC 保持 bug-found，
        # 不满足 has_in_progress_specs 门控，却同样需要送达 Administrator）。
        # 该摄取在门控之前完成：_detect_family_explosion 内部直接唤起 Administrator
        # 并把源记录标记 escalated，返回仅供审计/测试（不再经 _handle_signal 节流，
        # 否则 pm_engine 刚写入的 SIGNAL 记录会被 latest_signal 误判为「已唤起」）。
        # code-review item eccaad574376：摄取段逐段 try 兜底（与本函数后半段
        # 各检查点的既有容错口径一致）——任何异常只记日志不阻断巡检。
        family_signals = []
        try:
            family_signals = self._detect_family_explosion()
        except Exception as e:
            self.logger.error("admin_monitor", f"Family-explosion intake failed: {e}")

        # code-review item eccaad574376：状态读取与规则链检测逐段 try 兜底，
        # 异常按空表降级（任何异常只记日志不阻断巡检）。
        # code-review item 45a3b8f03516：specs 读取前移——原先
        # has_in_progress_specs() 的独立 read_all 在任何 try 之外，读态异常
        # 会中断整个 run_once（本轮孤儿处置恢复、派发失败重试、告警生命周期
        # 与 code-review/regression/self-review 各检查点全部跳过）；in-progress
        # 条件改由下方同一份逐段 try 兜底的 specs 推导（status in
        # implementing/testing，与 has_in_progress_specs 同口径，单次读取）。
        try:
            specs = self.state_machine.read_all()
        except Exception as e:
            self.logger.error("admin_monitor", f"State read failed: {e}")
            specs = {}
        now = time.time()
        if not any(
            entry.get("status") in ("implementing", "testing")
            for entry in specs.values()
        ):
            # 假就绪盲区修复（improve-run-lifecycle-governance D6）：无 in-progress
            # spec 只说明没有运行态任务，MUST NOT 成为跳过整轮巡检的理由——
            # ready 滞留（假就绪）、blocked_stuck、daemon_errors 等非运行态检查
            # 仍然必须执行（2026-08-27 事故：假 ready 滞留近 1 小时无人发现）。
            self.logger.debug(
                "admin_monitor",
                "No in-progress SPECs — continuing non-running-state scans",
            )

        regular = []
        try:
            regular = self._detect(specs, now)
        except Exception as e:
            self.logger.error("admin_monitor", f"Signal detection failed: {e}")

        for signal in regular:
            try:
                delivered = bool(self._handle_signal(signal))
            except Exception as e:
                self.logger.error("admin_monitor", f"Signal handling failed: {e}")
                delivered = False
            if not delivered and signal.get("_amendment_fp_pending"):
                # code-review item 78eb37d3b06b：在飞修订指纹备忘于成条时预写，
                # 信号被 _handle_signal 守卫丢弃或唤起异常时在此回滚该条目——
                # 冷却过期后同修订提交集合仍可再次成条，不把「未送达」
                # 记成「已告警」（getattr 兜底半初始化实例，与检测侧同款形态）。
                getattr(self, "_spec_amendment_fp_alerted", {}).pop(
                    signal.get("spec"), None
                )
            if not delivered and signal.get("_daemon_fp_pending"):
                # code-review item 28607dce61c1：daemon_errors 指纹备忘同样于
                # 成条时预写（_detect_daemon_errors），未送达时在此回滚——
                # 保证「已升级」备忘与实际唤起一致，重启冷却窗内同指纹复发
                # 不被内存成员查询误判为已知（回滚后 _daemon_fp_known 回落
                # store 对账路径，漏报方向归零）。
                _escalated_at = getattr(self, "_daemon_fp_escalated_at", {})
                for _fp in signal.get("_daemon_fp_pending"):
                    _escalated_at.pop(_fp, None)

        # fix-admin-self-heal：孤儿处置与重启失败的兜底升级（非 per-spec 信号）
        # （code-review item eccaad574376：逐段 try 兜底，任何异常只记日志不阻断巡检）
        try:
            self._recover_orphaned_dispositions()
        except Exception as e:
            self.logger.error("admin_monitor", f"Orphaned-disposition recovery failed: {e}")
        # evo-alert-disposition-closure-linkage 2.1（R7）：既有滞留 disposition
        # 幂等对账（同拍挂既有巡检循环，不新增线程/定时器；任何异常只记日志
        # 不阻断巡检）——close_dispositions_for_run 只在 run 收尾触发，对已
        # 完成历史 run 不回溯，「组内终态已 resolved、记录仍挂未处理」的存量
        # 滞留由本对账补齐；failed/escalated-only 组与在飞组保留，已 handled
        # 逐位不动，每轮重跑零写回。
        try:
            closed_stale = self.store.close_dispositions_with_resolved_siblings()
            if closed_stale:
                self.logger.info(
                    "admin_monitor",
                    f"Reconciled {closed_stale} stale disposition record(s) "
                    "(resolved sibling present in run group)",
                )
        except Exception as e:
            self.logger.error(
                "admin_monitor", f"Stale-disposition reconcile failed: {e}"
            )
        # add-escalation-chain-admin-arbiter 1.2（design 决策 1）：兜底看护对象
        # 扩展全链在办件——处置链在办登记（.fenix/escalation_chain_state.json
        # in_flight 区）超时清除挂既有巡检循环（不新增线程/定时器）；底层
        # pending disposition 的孤儿接管语义不变（仍走上方
        # _recover_orphaned_dispositions 既有路径）。链缺席/配置性缺失按零
        # 清除降级（fail-open，不阻断巡检）。
        try:
            self._reap_chain_inflight()
        except Exception as e:
            self.logger.error("admin_monitor", f"Chain in-flight reaping failed: {e}")
        # fix-escalation-chain-watchdog-yield-gaps 2.3：deferred 让行条目扫描
        # 重派（与 _reap_chain_inflight 同拍挂既有巡检循环）——被让行 run 已
        # 终态且信号未收口时回喂链派发，消除「让行静默挂起等复发」缺口
        # （首例事件链空转 5 分钟至 daemon 重启回扫）。
        try:
            self._scan_deferred_chain_items()
        except Exception as e:
            self.logger.error("admin_monitor", f"Deferred-chain rescan failed: {e}")
        # evo-env-fix-reverify-linkage 1.2：互斥跳过复位的待重评标记巡检消费
        # （与 deferred 重派同拍挂既有巡检循环，不新增线程/定时器；任何异常
        # 只记日志不阻断巡检）。
        try:
            self._consume_env_fix_reverify_rechecks()
        except Exception as e:
            self.logger.error(
                "admin_monitor", f"Env-fix reverify recheck consumption failed: {e}"
            )
        # evo-env-fix-reverify-linkage 2.1：处置回执落地校验（判定窗满核验，
        # 未落地升级告警并标记处置无效；同拍挂巡检循环，异常不阻断巡检）。
        try:
            self._check_env_fix_receipts()
        except Exception as e:
            self.logger.error(
                "admin_monitor", f"Env-fix receipt landing check failed: {e}"
            )
        try:
            self._detect_restart_failure(now)
        except Exception as e:
            self.logger.error("admin_monitor", f"Restart-failure detection failed: {e}")

        # admin-signal-consolidation D2：blocked 悬置 ≥2h 强制升级真人
        # （突破节流、受未处理告警约束；不重新唤起 Administrator）
        # （code-review item eccaad574376：逐段 try 兜底，任何异常只记日志不阻断巡检）
        try:
            self._force_escalate_stalled(specs, now)
        except Exception as e:
            self.logger.error("admin_monitor", f"Stalled-signal escalation failed: {e}")

        # admin-dispatch-failure-escalation D2：派发失败升级记录到期重试巡检
        # （挂在既有巡检循环，不新增线程/定时器；任何异常只记日志不阻断巡检）
        try:
            self._retry_due_dispatch_failures(now)
        except Exception as e:
            self.logger.error("admin_monitor", f"Dispatch-failure retry scan failed: {e}")

        # add-alert-auto-resolve D1：告警自动闭环扫描内联本巡检执行（不新增
        # 线程/定时器），复用当轮已读取的 STATE.md 状态表（design D3）
        try:
            self._run_alert_lifecycle(specs)
        except Exception as e:
            self.logger.error("admin_monitor", f"Alert lifecycle scan failed: {e}")

        # evo-add-adjudication-choice-coverage-and-stale-nudge 2.2：72h 升档
        # 巡检（周期巡检段执行、不在告警写入时；挂在既有巡检循环，不新增
        # 线程/定时器；任何异常只记日志不阻断巡检）。
        try:
            self._bump_stale_severity()
        except Exception as e:
            self.logger.error("admin_monitor", f"Stale-severity bump failed: {e}")

        # add-daily-self-review：每日自省调度检查点（design D1，挂在既有巡检
        # 循环，不新增线程/定时器）。enabled && 本地时间 ≥ run_at && 今日未执行
        # → 触发；enabled=false 全链路零动作。任何异常只记日志不阻断巡检。
        # add-code-review-agent-and-quality-tab：code-review 检查点 MUST 排在
        # self_review 之前——后者 _save_state 会在收尾把 self_review_state.json 的
        # last_run_at 覆写为「此刻」，而 window_start 正读该字段。若先跑自省再跑
        # 本检查点，窗口退化为 [now, now] → manifest 恒空 → 周期审查每天以
        # no_files 空转（design D3 时序）。
        try:
            self._run_code_review_checkpoint()
        except Exception as e:
            self.logger.error("admin_monitor", f"Code-review checkpoint failed: {e}")
        # evo-drain-inflight-run-protection 3.1：writeoff 锚即时续审周期扫描
        # （复用巡检节拍，不新增线程/定时器；任何异常只记日志不阻断巡检）。
        # 锚在册即派剃余续审，不等每日周期函数节拍——被杀当日的 22 小时
        # 覆盖空窗由此压缩到分钟级。排在其后：同 tick 内若每日检查点刚派发
        # （含其锚路径），单飞闸使本扫描零动作，互斥不重派。
        try:
            self._run_writeoff_anchor_resume_checkpoint()
        except Exception as e:
            self.logger.error("admin_monitor", f"Writeoff-anchor resume scan failed: {e}")
        # add-code-review-sharded-out 3.1：code-review 事中零进度停滞告警
        # （复用巡检节拍，不新增线程/定时器；任何异常只记日志不阻断巡检）。
        try:
            self._check_code_review_stall()
        except Exception as e:
            self.logger.error("admin_monitor", f"Code-review stall check failed: {e}")
        # evo-add-api-stall-disposition-closeout 2.1：api_round_stall 升级信号
        # 检测面（镜像 _check_code_review_stall 的节拍模式——复用巡检节拍，
        # 不新增线程/定时器；收尾后检测，不新增运行中打断；任何异常只记日志
        # 不阻断巡检）。
        try:
            self._check_api_round_stall_escalated()
        except Exception as e:
            self.logger.error(
                "admin_monitor", f"API stall escalation check failed: {e}"
            )
        # decouple-codefix-review-lanes 3.2：审查 run stall 看门狗（同挂载点
        # 复用巡检节拍，不新增线程/定时器；任何异常只记日志不阻断巡检）。
        try:
            self._check_review_run_watchdog()
        except Exception as e:
            self.logger.error(
                "admin_monitor", f"Review-run stall watchdog failed: {e}"
            )
        # add-test-regression-tab：回归检查点（独立于 code-review/self_review 的
        # 防重状态文件；守卫链 = enabled → run_at 时点 → 同自然日防重 → 单飞 →
        # 有 regression 段）。放 code_review 之后：与自省时点同频，但不依赖
        # self_review_state 字段，顺序不敏感。
        try:
            self._run_regression_checkpoint()
        except Exception as e:
            self.logger.error("admin_monitor", f"Regression checkpoint failed: {e}")
        try:
            self._run_self_review_checkpoint()
        except Exception as e:
            self.logger.error("admin_monitor", f"Self-review checkpoint failed: {e}")
        return family_signals + regular

    def _run_self_review_checkpoint(self) -> dict:
        """每日自省调度检查点（add-daily-self-review）。

        延迟构造 SelfReviewScheduler（避免启动时导入链副作用），把 config/
        state_machine/agent_runner 透传进去，由 scheduler.check_and_run 完成
        判定与执行。返回调度结果 dict（供测试断言；巡检本身不消费返回值）。
        """
        from .self_review import SelfReviewScheduler

        scheduler = SelfReviewScheduler(
            config=self.config,
            project_root=self.project_root,
            logger=self.logger,
            state_machine=self.state_machine,
            agent_runner=self.agent_runner,
            store=self.store,
        )
        return scheduler.check_and_run()

    def _run_code_review_checkpoint(self) -> dict:
        """周期性代码审查调度检查点（add-code-review-agent-and-quality-tab）。

        守卫与自省同形：``admin.code_review.enabled``、同自然日防重、
        生效 ``run_at``（独立键 admin.code_review.run_at，缺省回退自省，
        add-code-review-run-at）未到不跑；manifest 为空则跳过（不派发空
        run）；已有 code-review run 在跑则跳过（单飞）。

        派发经 ``_code_review_executor`` 投递后台 worker 执行完整 run（对齐
        fenixd._evolution_worker 形态），MUST NOT 在巡检线程内同步跑完整
        审查——整轮审查（数十文件 LLM 调用）若照搬会让 admin 巡检停摆整个
        审查时长。单飞标记在投递即置位、worker 收尾复位（对齐
        ``_evolution_in_flight``）。``admin.code_review.enabled`` 为 false
        时全链路零动作（不派发、不写产物）。

        返回调度结果 dict（供测试断言；巡检本身不消费返回值）。
        """
        from .config import ConfigLoader
        from .self_review import _parse_run_at, local_today_str

        from core.code_review import (
            save_code_review_state,
            read_code_review_state,
        )

        cr_cfg = ConfigLoader.get_code_review_config(self.config)
        if not cr_cfg.get("enabled"):
            return {"triggered": False, "reason": "disabled"}

        # aware 本地当前时刻：_parse_run_at（self_review 批① aware 化）返回
        # aware，naive now 与之比较会抛 TypeError；now_local() 与原 naive
        # 同一瞬时，now.date() 本地自然日语义不变。
        now = now_local()

        # run_at 未到不触发（add-code-review-run-at 2.1：改读独立键
        # admin.code_review.run_at——回退解析由 get_code_review_config 单源
        # 完成（缺省回退自省 run_at），此处 MUST NOT 二次解析）
        if now < _parse_run_at(cr_cfg["run_at"], now.date()):
            return {"triggered": False, "reason": "before_run_at"}

        # 同自然日防重（独立状态文件，MUST NOT 复用 self_review_state.json 的
        # last_run_date——后者会被同轮自省写为今天导致本车道永不派发）
        state = read_code_review_state(self.project_root)
        if state.get("last_run_date") == local_today_str():
            return {"triggered": False, "reason": "already_ran_today"}

        # 单飞：已有 code-review run 在跑 → 跳过
        # （判定+置位在锁内原子完成，防双线程同时通过单飞判定派发同一 run_id）
        with self._code_review_lock:
            if self._code_review_in_flight:
                return {"triggered": False, "reason": "already_running"}
            if self.agent_runner is not None:
                # 快照后迭代（code-review item be53fac9d762，对齐 runner 读取侧
                # 的 list(...) 快照惯例）：runner 侧并发注册/pop 改变字典大小会使
                # 直接迭代抛 RuntimeError: dictionary changed size during iteration。
                running = dict(getattr(self.agent_runner, "_running_agents", None) or {})
                if any(str(rid).startswith("code-review-") for rid in running):
                    # code-review item 68a28fa47419：此处 MUST NOT 置位本车道单飞
                    # 标志——命中的是外部（如 Dashboard 手动）启动的 run，其收尾
                    # 不经过本监视器自有 _worker 的 finally 复位点，置位后外部 run
                    # 结束标志恒为 True，周期审查在本次 daemon 生命周期内静默停摆。
                    # 外部 run 的去重已由本探测每轮重查 _running_agents 承担。
                    return {"triggered": False, "reason": "already_running_agent"}
            self._code_review_in_flight = True

        # code-review item 6cc5281326bc：置位单飞标志之后的所有语句统一纳入本
        # try——compute_window/collect_manifest（git 子进程）与
        # save_code_review_state（文件 IO）均可抛异常，此前不在任何 try 内，
        # 异常沿 run_once 逐段 try 兜底被吞但单飞标志无人复位，此后每轮检查点
        # 恒命中 already_running 提前返回，周期审查直至 daemon 重启前静默停摆
        # （与 68a28fa47419 修复的「外部 run 置位标志致车道静默停摆」同型）。
        # except 中复位单飞标志，对齐空 manifest 分支与 submit 失败分支的既有
        # 复位口径。
        try:
            # 周期审查跨窗顺延（evo-add-review-night-defer-snapshot-writeoff
            # 2.1）：派发时刻加近几轮归档 code-review run 实测时长最大值
            # （evo-review-night-window-resume-hardening 1.1：均值改 max）得预计
            # 在飞区间，与任一夜间静默窗相交即本轮不派发——周期审查实测约 2
            # 小时、01:00 起跑落点必然压在 03:00-04:45 断窗带上（2026-10-10
            # 03:00 断窗击杀 118 分钟 run 实证），窗前顺延留待窗末后巡检自然
            # 触发。判定 MUST 先于 manifest 收集与同日防重写入（二者均有副
            # 作用：收集走 git 子进程、防重写入会使顺延当日永不跑）；命中即
            # 复位单飞标志（对齐下方空 manifest 分支口径）后返回。
            defer_note = self._code_review_night_window_defer_note()
            if defer_note is not None:
                with self._code_review_lock:
                    self._code_review_in_flight = False
                self.logger.info("admin_monitor", defer_note)
                return {
                    "triggered": False,
                    "reason": "night_quiet_window_deferred",
                }

            # 清单收集骨架经共享方法单源（item 0f189197ba98，窗口口径注释
            # 随迁 _collect_code_review_checkpoint_manifest）。
            review_scope, window_start, window_kind, manifest = (
                self._collect_code_review_checkpoint_manifest(cr_cfg))
            if not manifest:
                # manifest 为空：记录并跳过（不派发空 run——design Risk「空场景
                # 白洗」），同日防重仍然写入（当日不重试，与自省零活动跳过同口径）。
                # 复位单飞标志（上方锁内已置位）——否则本车道永久被「已运行」挡住。
                #
                # add-code-review-scope-config task 2.2：本分支对 full 档实际不可达
                # ——full 档走 git ls-files 全仓受控文件，受控仓必有文件；真为空只
                # 可能是仓已非受控态（异常态），按既有 no_files 路径记录并跳过即可，
                # 不新增分支。日志文案按档位区分：full 档 window_start=None，既有
                # 「窗口内无文件变更…window_start=…」措辞失真（误导排障判别），改带
                # scope 标注；window 档日志保持逐字节不变。
                with self._code_review_lock:
                    self._code_review_in_flight = False
                save_code_review_state(self.project_root, local_today_str())
                if review_scope == "full":
                    self.logger.info(
                        "admin_monitor",
                        "code-review: 全仓 manifest 为空（异常态，受控仓不应出现），"
                        f"跳过本次周期审查（scope={review_scope}）",
                    )
                else:
                    self.logger.info(
                        "admin_monitor",
                        "code-review: 窗口内无文件变更，跳过本次周期审查"
                        f"（window_start={window_start.isoformat()}, kind={window_kind}）",
                    )
                return {"triggered": True, "ok": True, "reason": "no_files", "date": local_today_str()}

            # ── writeoff-pending 锚驱动剃余续审（evo-review-night-window-
            # resume-hardening 2.1/2.2；add-review-early-exit-takeover 2.1
            # 抽为 _consume_writeoff_anchor 共享入口）─────────────────────
            # 锚（error 收场抢救落账写下，见 core.code_review.write_pending_
            # writeoff）存在时，周期审查复用 429 限流重派已有的 remaining_
            # manifest 剃余组装路径，只在「全量清单 − 抢救已落账覆盖文件」的
            # 剩余清单上审查——MUST NOT 整轮全量重烧。链路标注复用既有
            # redispatch_of 形参传死 run id（收尾守卫按链式累计覆盖判定）。
            # 锚消费与续审派发整段经 _consume_writeoff_anchor 共享方法单源
            # （早退即时接管同迭代复用同一链路），本方法以 preset 形态接入：
            # enabled/run_at/同日防重/夜窗/单飞/清单收集已在本检查点完成，
            # 共享方法从 429 归因拒绝起接手；分支文案、防重写入与返回 dict
            # 经 preset 注入原样复刻（行为逐字节不变，含日志文案），异常沿
            # 本检查点既有 except 兜底。无锚时行为不变（全量清单、无
            # redispatch_of）。
            resume_of: str | None = None
            try:
                from core.code_review import read_pending_writeoff as _read_anchor

                _anchor = _read_anchor(self.project_root) or {}
            except Exception:  # noqa: BLE001 — 锚读取失败按无锚处理（fail-open）
                _anchor = {}
            _anchor_run = str(_anchor.get("run_id") or "")
            if _anchor_run:
                return self._consume_writeoff_anchor(preset={
                    "anchor_run": _anchor_run,
                    "anchor": _anchor,
                    "cr_cfg": cr_cfg,
                    "manifest": manifest,
                    "review_scope": review_scope,
                    "window_start": window_start,
                    "labels": {
                        "complete_label": "code-review 周期审查完成",
                        "error_label": "code-review 周期审查异常",
                        "storm_scope_note": "run 收尾不受影响",
                        "submit_fail_label":
                            "code-review 周期审查后台投递失败，回退同步执行",
                    },
                })

            # 上限截断
            max_files = cr_cfg.get("max_files", 500)
            if max_files > 0 and len(manifest) > max_files:
                manifest = manifest[:max_files]

            # 防重状态写入（投递前即写——投递成功/失败均不重试，与自省同口径）
            save_code_review_state(self.project_root, local_today_str())

            # 投递后台 worker（对齐 _evolution_worker 形态）——worker 骨架与
            # 投递/同步回退经共享方法单源（item 0f189197ba98），差异文案经
            # 参数注入（review_kind 恒为 scheduled，共享方法内置）。
            dispatched, dispatch_exc = self._dispatch_code_review_checkpoint_worker(
                manifest=manifest,
                window_start=window_start,
                review_scope=review_scope,
                resume_of=resume_of,
                complete_label="code-review 周期审查完成",
                error_label="code-review 周期审查异常",
                storm_scope_note="run 收尾不受影响",
                submit_fail_label="code-review 周期审查后台投递失败，回退同步执行",
            )
            if dispatched:
                return {"triggered": True, "ok": True, "reason": "scheduled", "date": local_today_str()}
            # code-review item 9803d23b31dc：投递失败已回退同步执行（对齐
            # _invoke_administrator 的既有投递失败回退口径，保逃生门）——
            # save_code_review_state 防重已在投递前写入；同步回退仍抛异常时
            # 由外层 except 沿用既有「复位单飞+日志」口径兜底。
            return {"triggered": True, "ok": False, "reason": f"exception: {dispatch_exc}", "date": local_today_str()}
        except Exception as e:
            with self._code_review_lock:
                self._code_review_in_flight = False
            self.logger.error(
                "admin_monitor",
                f"code-review 周期审查异常（单飞标志已复位）: {e}",
            )
            return {"triggered": True, "ok": False, "reason": f"exception: {e}", "date": local_today_str()}

    def _forward_code_review_redispatch_intents(
        self,
        ratelimit_intent: dict | None,
        stall_intent: dict | None,
        empty_face: dict | None,
        *,
        manifest: list,
        review_kind: str,
        window_start,
        scope: str,
    ) -> None:
        """code-review run 收尾的重派意图转发（429 > stall > 零产物，互斥）。

        evo-drain-inflight-run-protection 3.1 从每日周期审查 _worker 尾段抽出
        为共享方法：writeoff 锚周期扫描的续审 worker 同语义复用（分支次序、
        排队时点约束——排在单飞复位之后——与逐段异常兜底逐字保持）。三个
        入参由调用方从结果信封 getattr 取值后传入（每日路径在 try 内捕获、
        异常路径恒 None 即不转发；周期路径同形态）。任何排程异常只记日志
        不上抛（排程失败不得顶替 run 终态日志）。
        """
        if ratelimit_intent:
            try:
                self._schedule_ratelimit_redispatch(
                    manifest=manifest,
                    review_kind=review_kind,
                    window_start=window_start,
                    scope=scope,
                    intent=ratelimit_intent,
                )
            except Exception as e:
                self.logger.error(
                    "admin_monitor", f"code-review 429 重派排程异常: {e}"
                )
        elif stall_intent:
            # 按意图种类分派（closeout 2.4）：stall 意图走独立登记/
            # 排程骨架（自有配额上限，Timer 句柄与 429 共用）；消费
            # 回调经共享内核 _consume_code_review_redispatch（分片续跑/
            # 单飞守卫/夜间静默窗顺延同源）。分支次序即消费优先级：
            # ratelimit（429 明确 provider 归因）> stall > 零产物止损
            # ——stall 致败常以硬门拒绝收场（停滞零产物），同一结果
            # 信封 stall_intent 与 fail_face 可并存，此处分派 stall
            # 通道（带 600s 冷却的长尾退避重派，比立即重派保守），
            # empty 通道由 _code_review_redispatched_runs run 链登记
            # 防后续叠加调度。
            try:
                self._schedule_stall_redispatch(
                    manifest=manifest,
                    review_kind=review_kind,
                    window_start=window_start,
                    scope=scope,
                    intent=stall_intent,
                )
            except Exception as e:
                self.logger.error(
                    "admin_monitor", f"code-review stall 重派排程异常: {e}"
                )
        elif empty_face:
            # 零产物止损（evo-review-empty-product-redispatch 1.1）：
            # 产物硬门拦截（零有效行/产物缺失）→ 限次自动重派至多
            # 1 次，重派仍零有效行发 admin 升级信号并停止重派。与 429
            # 意图互斥消费（同 run 两意图不可共存——429 死亡走异常路径
            # 不过硬门；互斥分支保底防叠加）。同样排在 finally（单飞
            # 复位）之后：重派前要判定单飞，先排程会在锁内误判放弃。
            try:
                self._handle_code_review_empty_product(
                    manifest=manifest,
                    review_kind=review_kind,
                    window_start=window_start,
                    scope=scope,
                    fail_face=empty_face,
                )
            except Exception as e:
                self.logger.error(
                    "admin_monitor", f"code-review 零产物止损处理异常: {e}"
                )

    # ── 周期检查点共享骨架（每日检查点 × writeoff 锚续审扫描）──────────
    # code-review item 0f189197ba98：两检查点的「清单收集 → 锚剃余 → 结构
    # 化派发日志」与「续审 worker 构造（run_code_review 调用/完成行拼装/
    # 意图捕获/429 风暴告警/finally 复位单飞/意图转发）→ executor 投递 +
    # 失败同步回退」此前逐行双份（约 200 行），靠互引注释人工保持同步、
    # 单边新增守卫或改文案极易漂移——抽为下列参数化共享方法单源；触发
    # 条件、空清单/空剩余分支（防重写入与否、memo 去重等侧效应差异）与
    # 日志/返回文案差异留在各调用方，worker 文案差异经参数注入。

    def _collect_code_review_checkpoint_manifest(self, cr_cfg: dict):
        """周期检查点清单收集（每日检查点 × 锚续审扫描共享，item
        0f189197ba98），返回 (review_scope, window_start, window_kind, manifest)。

        审查范围（add-code-review-scope-config task 2.1）：读配置缺省回退
        已由 get_code_review_config 统一兜底（恒拿到 "window"/"full" 二值）
        ——scope 只改变「收集什么」（full 档 window_start=None），不改变
        「何时触发、算谁跑的」（review_kind 恒为 scheduled，见投递处）。
        窗口 + manifest（与自省同源窗口口径，task 3.3 MUST 在 self_review
        之前调用，保证 window_start 读到上一次自省时刻而非本轮自省刚写入
        的 now）：window 档窗口收集（window_start 同源自省）；full 档全仓
        收集（window_start=None，对齐 manual_full 形态；不消费自省窗口，
        但自省本身不受影响——两者只是共享触发时点）。

        全仓兜底周期到期分流（add-review-full-cadence 2.1）：scope=window
        且 full_every_days 非 0 时按 last_full_run_at 水位判到期（缺失或
        本地日历日差 ≥ N 天）；到期则本次按全仓档收集（等价临时 scope=full，
        仅本次生效不改配置——下游 review_kind=scheduled + window_start=None
        自然获得核销资格、覆盖缺口降格与早退接管，零新分支），日志标注
        ``full_cadence_due=true, days_since_full=<n>``（水位缺失的首夜态记
        ``days_since_full=none``）；未到期 window 档行为逐字节不变；
        scope=full 不判定。判定落在本共享收集函数内：每日检查点、锚续审
        扫描与早退即时接管三条路径共享调用，接管路径继承同一到期口径
        （到期时接管清单按全仓收集剃余，宁多勿漏）。
        """
        from core.code_review import (
            collect_manifest,
            compute_window,
            full_cadence_due,
            read_code_review_state,
        )

        review_scope = cr_cfg.get("scope") if cr_cfg.get("scope") == "full" else "window"
        window_start, window_kind = compute_window(self.project_root)
        # 到期判定（window 档才做；scope=full 本就全仓）。判定异常按未到期
        # 处理并告警留痕——保守不改变既有调度行为，巡检路径 MUST NOT 因
        # 水位脏值中断（对齐本文件配置脏值容错口径）。
        full_due = False
        days_since_full = None
        if review_scope == "window":
            full_every_days = cr_cfg.get("full_every_days", 7)
            if full_every_days:
                try:
                    full_due, days_since_full = full_cadence_due(
                        read_code_review_state(self.project_root),
                        full_every_days,
                    )
                except Exception as e:  # noqa: BLE001 — 判定异常按未到期，兜底留痕
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review: 全仓兜底周期判定异常，本次按未到期处理"
                        f"（full_every_days={full_every_days}）: {e}",
                    )
        if review_scope == "full" or full_due:
            if full_due:
                _days_note = (
                    str(days_since_full)
                    if days_since_full is not None
                    else "none"
                )
                self.logger.info(
                    "admin_monitor",
                    f"code-review: 全仓兜底周期到期，本次周期审查改跑全仓档"
                    f"（full_cadence_due=true, days_since_full={_days_note}, "
                    f"every_days={full_every_days}）",
                )
                review_scope = "full"
                window_start = None
            manifest = collect_manifest(self.project_root, scope="full", window_start=None)
        else:
            manifest = collect_manifest(self.project_root, scope="window", window_start=window_start)
        return review_scope, window_start, window_kind, manifest

    def _trim_manifest_for_writeoff_resume(
        self, anchor_run: str, manifest: list
    ) -> "tuple[list, int]":
        """writeoff 锚驱动剃余（每日检查点锚路径 × 锚续审扫描共享，item
        0f189197ba98），返回（剩余清单, 本轮全量清单长度）。

        以「本轮收集清单 − 锚 run 链累计已覆盖」剃余（收尾覆盖守卫仅在
        redispatch_of 非空时按「原 run 及其链产物累计覆盖 ⊇ 原 manifest」
        判定）；剃余失败回退全量清单（宁锁勿白洗：redispatch_of 仍标注，
        收尾守卫按原 manifest 判覆盖，对齐 429 车道剃余失败回退口径——不因
        续审优化引入新失败面）。
        """
        from core.code_review import (
            cumulative_covered_files,
            remaining_manifest,
        )

        full_manifest = list(manifest)
        full_count = len(full_manifest)
        try:
            covered = cumulative_covered_files(self.project_root, anchor_run)
            return remaining_manifest(full_manifest, covered), full_count
        except Exception as e:  # noqa: BLE001 — 剃余失败回退全量清单
            self.logger.warning(
                "admin_monitor",
                f"code-review 锚续审剃余失败，回退全量清单派发: {e}",
            )
            return full_manifest, full_count

    def _log_writeoff_resume_dispatch(
        self, anchor_run: str, manifest: list, full_count: int,
        takeover_note: str = "",
    ) -> None:
        """结构化续审派发日志（两检查点共享，item 0f189197ba98）。

        reason=writeoff_resume、剩余文件数、来源 run id、已落分片数——
        夜间死亡复盘按 reason=writeoff_resume 检索对账（evo-review-night-
        window-resume-hardening 2.2 / spec「续审路径可观测」）；分片计数
        失败记 -1 不影响派发。

        ``takeover_note``（add-review-early-exit-takeover 2.2）：早退即时
        接管派发的追加标注（``, takeover=early_exit, takeover_latency_s=<n>``）；
        缺省空串不追加，既有两检查点调用文案逐字节不变。
        """
        from core.code_review import shard_paths

        try:
            _shards = len(shard_paths(self.project_root, anchor_run))
        except Exception:  # noqa: BLE001 — 分片计数失败不影响派发
            _shards = -1
        self.logger.info(
            "admin_monitor",
            f"code-review: 锚驱动剃余续审派发（reason=writeoff_resume, "
            f"resume_of={anchor_run}, 剩余 {len(manifest)}/"
            f"{full_count} 文件, 死 run 已落分片 {_shards}）"
            + takeover_note,
        )

    def _consume_writeoff_anchor(
        self,
        reason_hint: "str | None" = None,
        *,
        preset: "dict | None" = None,
        takeover_t0: "float | None" = None,
    ) -> dict:
        """writeoff 锚消费与续审派发（每日检查点锚路径 × 早退即时接管共用）。

        add-review-early-exit-takeover 2.1：把 ``_run_code_review_checkpoint``
        顶部的锚消费与续审派发段抽为本方法——剃余 manifest（
        ``_trim_manifest_for_writeoff_resume``）、锚上 attempts 上限（
        ``_claim_writeoff_resume_dispatch`` 认领）、单飞闸、夜窗顺延、429
        归因拒绝（``_code_review_redispatch_escalated`` 复核）、结构化派发
        日志（``_log_writeoff_resume_dispatch``）与 worker 投递在同一入口，
        早退即时接管（worker 在 ``run_code_review`` 返回 ``early_exit=True``
        后同迭代调用）复用同一链路，不再等下一个巡检 tick。

        两种调用形态（``preset`` 二选一，缺省 standalone）：

        - **preset（每日检查点接入形态）**：调用方已完成 enabled/run_at/
          同日防重/夜窗/单飞/清单收集与空清单分支，本方法从 429 归因拒绝
          接手（剃余 → 空剩余 → 认领 → 日志 → 截断 → 防重 → 投递），分支
          文案、防重写入与返回 dict 沿调用方注入原样复刻（行为逐字节不变，
          含日志文案）；异常沿调用方既有 except 兜底（本形态不自带兜底）。
        - **standalone（早退即时接管形态，``takeover_t0`` 非 None）**：完整
          守卫链自带——enabled → 锚读取（fail-open）→ 429 归因拒绝 → 夜窗
          顺延 → 单飞闸 → 清单收集 → 剃余 → 空剩余 → 认领 → 日志 → 截断 →
          防重 → 投递；守卫任一拒绝即不派发且锚保持在册（MUST NOT 丢锚、
          MUST NOT 重复派发，认领语义与 tick 通道同一入口），留痕「即时接管
          被拒（原因），回退巡检通道」。接管时延（主 run 收尾时刻
          ``takeover_t0`` → 派发日志时刻）在派发日志标注
          ``takeover=early_exit`` 与 ``takeover_latency_s``。

        ``reason_hint``：接管来源标注（缺省 None；早退接管传 "early_exit"），
        透传进返回 dict 的 ``takeover`` 键供测试断言。返回 dict 供调用方断言；
        接管调用方只判 ``reason == "writeoff_resume_dispatched"``。
        """
        from core.config import ConfigLoader
        from core.self_review import local_today_str

        from core.code_review import save_code_review_state

        checkpoint_mode = preset is not None
        takeover_mode = (not checkpoint_mode) and takeover_t0 is not None
        labels: dict = {}
        if checkpoint_mode:
            anchor_run = str((preset or {}).get("anchor_run") or "")
            anchor = dict((preset or {}).get("anchor") or {})
            cr_cfg = dict((preset or {}).get("cr_cfg") or {})
            manifest = list((preset or {}).get("manifest") or [])
            review_scope = str((preset or {}).get("review_scope") or "full")
            window_start = (preset or {}).get("window_start")
            labels = dict((preset or {}).get("labels") or {})
        else:
            # enabled 闸（standalone 自带）：admin.code_review.enabled=false
            # 全链路零动作。
            cr_cfg = ConfigLoader.get_code_review_config(self.config)
            if not cr_cfg.get("enabled"):
                return {"triggered": False, "reason": "disabled"}
            # 锚在册与否是本入口的唯一触发条件（读取失败按无锚处理，
            # fail-open 与每日锚路径同口径）；锚不在册（缺口未超既有降格
            # 阈值未落锚）时锚消费空转、不派发，不另写锚。
            try:
                from core.code_review import read_pending_writeoff

                _anchor = read_pending_writeoff(self.project_root) or {}
            except Exception:  # noqa: BLE001 — 锚读取失败按无锚处理
                _anchor = {}
            anchor_run = str(_anchor.get("run_id") or "")
            if not anchor_run:
                return {"triggered": False, "reason": "no_anchor"}
            anchor = dict(_anchor)
            review_scope, window_start = None, None

        # ── 429 归因拒绝（零产物止损升级标记复核，code-review 台账
        # 96b18b22c66c，与锚续审扫描同闸）：coverage_gap 锚除外（其续审
        # 轮次自带写入侧 attempts 收口，达限清锚升级；拦下会让该锚悬置且
        # 其收敛升级永不触发）。 ──
        escalated = bool(
            getattr(self, "_code_review_redispatch_escalated", False)
            and str(anchor.get("reason") or "") != "coverage_gap"
        )
        if escalated:
            if checkpoint_mode:
                with self._code_review_lock:
                    self._code_review_in_flight = False
                save_code_review_state(self.project_root, local_today_str())
                self.logger.warning(
                    "admin_monitor",
                    f"code-review: 锚驱动续审跳过——零产物升级信号已发出，"
                    f"续审通道不再自动重派（锚 run {anchor_run}，按既有"
                    f"失败路径收场；防重照写，当日不再自动派发）",
                )
                return {
                    "triggered": True,
                    "ok": True,
                    "reason": "writeoff_resume_escalated",
                    "date": local_today_str(),
                }
            self.logger.warning(
                "admin_monitor",
                f"code-review: 即时接管被拒（零产物升级信号已发出，续审通道"
                f"不再自动重派，锚 run {anchor_run}），回退巡检通道",
            )
            return {
                "triggered": False,
                "reason": "writeoff_resume_escalated",
                "resume_of": anchor_run,
                "takeover": reason_hint,
            }
        if not checkpoint_mode:
            # 夜窗顺延（保留闸）：与每日检查点同一判定单源，命中即不派，
            # 锚保持在册留待窗末后巡检 tick 通道自然触发。
            defer_note = self._code_review_night_window_defer_note()
            if defer_note is not None:
                self.logger.info("admin_monitor", defer_note)
                self.logger.info(
                    "admin_monitor",
                    "code-review: 即时接管被拒（夜间静默窗顺延），"
                    "回退巡检通道",
                )
                return {
                    "triggered": False,
                    "reason": "night_quiet_window_deferred",
                    "resume_of": anchor_run,
                    "takeover": reason_hint,
                }
            # 单飞闸（保留闸）：判定+置位锁内原子完成；主 run 刚收尾时本
            # 标志已由 worker finally 复位，此处防与 tick/下一轮检查点并发。
            with self._code_review_lock:
                if self._code_review_in_flight:
                    self.logger.info(
                        "admin_monitor",
                        "code-review: 即时接管被拒（已有审查 run 在飞），"
                        "回退巡检通道",
                    )
                    return {
                        "triggered": False,
                        "reason": "already_running",
                        "resume_of": anchor_run,
                        "takeover": reason_hint,
                    }
                if self.agent_runner is not None:
                    running = dict(
                        getattr(self.agent_runner, "_running_agents", None)
                        or {})
                    if any(str(rid).startswith("code-review-")
                           for rid in running):
                        self.logger.info(
                            "admin_monitor",
                            "code-review: 即时接管被拒（外部审查 run 在飞），"
                            "回退巡检通道",
                        )
                        return {
                            "triggered": False,
                            "reason": "already_running_agent",
                            "resume_of": anchor_run,
                            "takeover": reason_hint,
                        }
                self._code_review_in_flight = True

        try:
            if not checkpoint_mode:
                # 清单收集骨架与每日检查点单源（item 0f189197ba98）；剃余以
                # 「本轮收集清单 − 锚链累计覆盖」为准，后续新增文件由每日
                # 检查点常规覆盖，不并入接管清单。
                review_scope, window_start, _window_kind, manifest = (
                    self._collect_code_review_checkpoint_manifest(cr_cfg))
                if not manifest:
                    with self._code_review_lock:
                        self._code_review_in_flight = False
                    self.logger.info(
                        "admin_monitor",
                        f"code-review: 即时接管被拒（收集清单为空，"
                        f"scope={review_scope}），回退巡检通道",
                    )
                    return {
                        "triggered": False,
                        "reason": "no_files",
                        "resume_of": anchor_run,
                        "takeover": reason_hint,
                    }
            # 剃余骨架经共享方法单源（item 0f189197ba98）；失败回退全量
            # 清单（宁锁勿白洗口径，与两检查点一致）。
            manifest, full_count = self._trim_manifest_for_writeoff_resume(
                anchor_run, manifest)
            resume_of = anchor_run
            if not manifest:
                # 剩余清单为空（锚链已全覆盖）：无需再派。锚保持原样；
                # checkpoint 形态防重照写（当日不重试），standalone 形态
                # 不写防重（未派发不占用「当日已完成一轮」语义）。
                with self._code_review_lock:
                    self._code_review_in_flight = False
                if checkpoint_mode:
                    save_code_review_state(self.project_root, local_today_str())
                    self.logger.info(
                        "admin_monitor",
                        f"code-review: 锚驱动续审剩余清单为空，本轮跳过派发"
                        f"（reason=writeoff_resume, resume_of={anchor_run}, "
                        f"剩余 0/{full_count} 文件；锚保持，核销解锁"
                        f"由收尾覆盖守卫判定）",
                    )
                    return {
                        "triggered": True,
                        "ok": True,
                        "reason": "writeoff_resume_no_remaining",
                        "date": local_today_str(),
                    }
                memo = getattr(self, "_writeoff_resume_quiet_runids", None)
                if memo is None:
                    memo = self._writeoff_resume_quiet_runids = set()
                if len(memo) > DAEMON_ERROR_FP_MEMORY_LIMIT:
                    memo.clear()
                if anchor_run not in memo:
                    memo.add(anchor_run)
                    self.logger.info(
                        "admin_monitor",
                        f"code-review: 即时接管剩余清单为空，本轮跳过派发"
                        f"（reason=writeoff_resume, resume_of={anchor_run}, "
                        f"剩余 0/{full_count} 文件；锚保持，核销解锁"
                        f"由收尾覆盖守卫判定）",
                    )
                return {
                    "triggered": False,
                    "reason": "writeoff_resume_no_remaining",
                    "resume_of": anchor_run,
                    "takeover": reason_hint,
                }
            # 锚上 attempts 配额（与锚续审扫描同款消费侧计数）：达限清锚
            # 升级、本轮不派，认领语义与 tick 通道同一入口。
            if not self._claim_writeoff_resume_dispatch(anchor_run):
                with self._code_review_lock:
                    self._code_review_in_flight = False
                if checkpoint_mode:
                    return {
                        "triggered": True,
                        "ok": False,
                        "reason": "writeoff_resume_attempts_exhausted",
                        "date": local_today_str(),
                    }
                self.logger.info(
                    "admin_monitor",
                    f"code-review: 即时接管被拒（锚续审 attempts 达上限，"
                    f"锚 run {anchor_run}），回退巡检通道",
                )
                return {
                    "triggered": False,
                    "reason": "writeoff_resume_attempts_exhausted",
                    "resume_of": anchor_run,
                    "takeover": reason_hint,
                }
            # ── 早退接管计划预写（add-review-early-exit-takeover 3.2）────
            # 接管形态在派发前按主 run 计划缺批预写续审计划：先申领续审
            # run id（占位 manifest 由申领落盘，续审 run 原地覆盖），再写
            # ``plan-<resume_run_id>.json``。成功则注记与 prompt 带该路径
            # （编排者直接按计划派发）；origin 计划缺失/损坏返回 None →
            # 留痕「无计划可接管」不阻断派发（续审沿既有自行规划口径）。
            takeover_plan_path: "str | None" = None
            resume_run_id: "str | None" = None
            if takeover_mode:
                try:
                    resume_run_id = (
                        self.agent_runner._unique_code_review_run_id())
                except Exception as claim_exc:  # noqa: BLE001 — 申领失败不阻断派发
                    resume_run_id = None
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review: 早退接管续审 run id 申领失败，续审沿"
                        f"既有自行规划口径: {claim_exc}",
                    )
                if resume_run_id:
                    try:
                        from core.code_review import write_takeover_plan

                        _plan = write_takeover_plan(
                            self.project_root, resume_run_id, anchor_run,
                            manifest,
                        )
                        if _plan is not None:
                            takeover_plan_path = str(Path(_plan).absolute())
                        else:
                            self.logger.warning(
                                "admin_monitor",
                                f"code-review: 早退接管无计划可接管（origin "
                                f"run {anchor_run} 计划缺失或损坏），续审沿"
                                f"既有自行规划口径",
                            )
                    except Exception as plan_exc:  # noqa: BLE001 — 预写失败不阻断派发
                        self.logger.warning(
                            "admin_monitor",
                            f"code-review: 早退接管计划预写失败，续审沿既有"
                            f"自行规划口径: {plan_exc}",
                        )

            # 结构化续审日志（检索对账键 reason=writeoff_resume 与两检查点
            # 一致）；接管形态追加 takeover 标注与接管时延（秒，墙钟差取
            # 整下限）。
            takeover_note = ""
            if takeover_mode:
                _latency = max(0, int(time.time() - float(takeover_t0)))
                takeover_note = (
                    f", takeover={reason_hint or 'early_exit'}, "
                    f"takeover_latency_s={_latency}"
                )
            self._log_writeoff_resume_dispatch(
                anchor_run, manifest, full_count, takeover_note=takeover_note)

            # 上限截断（与每日检查点同配置键）
            max_files = cr_cfg.get("max_files", 500)
            if max_files > 0 and len(manifest) > max_files:
                manifest = manifest[:max_files]

            # 防重状态写入（投递前即写，两形态同口径：checkpoint 路径本就
            # 投递前写；接管轮即当日一轮，接管当日调度节拍）。
            save_code_review_state(self.project_root, local_today_str())

            dispatched, dispatch_exc = self._dispatch_code_review_checkpoint_worker(
                manifest=manifest,
                window_start=window_start,
                review_scope=review_scope,
                resume_of=anchor_run,
                takeover_on_early_exit=False,
                takeover_plan_path=takeover_plan_path,
                resume_run_id=resume_run_id,
                complete_label=labels.get(
                    "complete_label", "code-review 锚续审完成"),
                error_label=labels.get("error_label", "code-review 锚续审异常"),
                storm_scope_note=labels.get(
                    "storm_scope_note", "锚续审收尾不受影响"),
                submit_fail_label=labels.get(
                    "submit_fail_label",
                    "code-review 锚续审后台投递失败，回退同步执行"),
            )
            if dispatched:
                if checkpoint_mode:
                    return {
                        "triggered": True,
                        "ok": True,
                        "reason": "scheduled",
                        "date": local_today_str(),
                    }
                return {
                    "triggered": True,
                    "ok": True,
                    "reason": "writeoff_resume_dispatched",
                    "resume_of": anchor_run,
                    "remaining": len(manifest),
                    "takeover": reason_hint,
                    "date": local_today_str(),
                }
            if checkpoint_mode:
                return {
                    "triggered": True,
                    "ok": False,
                    "reason": f"exception: {dispatch_exc}",
                    "date": local_today_str(),
                }
            return {
                "triggered": True,
                "ok": False,
                "reason": f"exception: {dispatch_exc}",
                "resume_of": anchor_run,
                "takeover": reason_hint,
                "date": local_today_str(),
            }
        except Exception as e:
            if checkpoint_mode:
                # 每日检查点接入形态：异常沿调用方既有 except 兜底（复位
                # 单飞 + 日志 + 返回口径与改动前逐字节一致），本方法不自带
                # 兜底（re-raise）。
                raise
            with self._code_review_lock:
                self._code_review_in_flight = False
            self.logger.error(
                "admin_monitor",
                f"code-review 早退即时接管异常（单飞标志已复位，回退巡检"
                f"通道）: {e}",
            )
            return {
                "triggered": True,
                "ok": False,
                "reason": f"exception: {e}",
                "resume_of": anchor_run,
                "takeover": reason_hint,
            }

    def _dispatch_code_review_checkpoint_worker(
        self, *, manifest: list, window_start, review_scope: str,
        resume_of: str | None, complete_label: str, error_label: str,
        storm_scope_note: str, submit_fail_label: str,
        takeover_on_early_exit: bool = True,
        takeover_plan_path: "str | None" = None,
        resume_run_id: "str | None" = None,
    ) -> "tuple[bool, Exception | None]":
        """周期检查点续审 worker 构造与投递（两检查点共享骨架，item
        0f189197ba98），返回（投递是否走通, 投递失败异常）。

        「run_code_review 调用 + 完成行拼装 + 重派意图捕获 + 429 风暴告警
        + finally 复位单飞 + 意图转发 + executor 投递/失败同步回退」单源；
        差异（完成/异常/投递失败日志文案、风暴告警收尾括注、锚点来源
        resume_of）经参数注入。review_kind 恒为 scheduled。

        链路标注（evo-review-night-window-resume-hardening 2.1/2.2 / item
        7cafa69feb63）：锚驱动续审 run 经既有 redispatch_of 形参标注死 run
        id（收尾守卫据此按链式累计覆盖判定，MUST NOT 新形参），仅锚续审
        形态附带 redispatch_reason=writeoff_resume（重派缘由透传，runner
        侧仅 redispatch_of 在场时才写注记）；无锚派发 redispatch_of 恒显式
        传 None、不写注记，派发 kwargs 契约与改动前逐参一致（frozen 测试
        锁定精确 kwargs）。

        投递失败（executor 已 shutdown 等）回退同步执行，对齐
        _invoke_administrator 的既有投递失败回退口径（保逃生门）——防重
        已在投递前写入。同步回退自身抛出的异常沿调用方外层 except 兜底
        （_worker 自身 finally 复位单飞标志）。"""
        review_kind = "scheduled"

        # 意图捕获预置：run_code_review 异常时转发引用仍安全（None 兜底
        # 不转发任何意图）。
        ratelimit_intent: dict | None = None
        empty_face: dict | None = None
        stall_intent: dict | None = None

        def _worker():
            nonlocal ratelimit_intent, empty_face, stall_intent
            # 早退即时接管时刻（add-review-early-exit-takeover 2.2）：主 run
            # 收尾（run_code_review 返回）且结果带 early_exit=True 时记录，
            # finally 复位单飞后同迭代消费锚派发续审；接管模式续审轮自身
            # 早退不得递归接管（takeover_on_early_exit=False），仍走既有
            # tick 通道与 attempts 上限。
            early_exit_takeover_t0: float | None = None
            try:
                resume_reason_kwargs = (
                    {"redispatch_reason": "writeoff_resume"} if resume_of else {}
                )
                # 接管派发 kwargs（add-review-early-exit-takeover 3.2）：仅
                # 接管形态携带预申领 run id 与预写计划路径；普通派发 kwargs
                # 与改动前逐参一致（frozen 契约锁定精确 kwargs）。
                takeover_kwargs = (
                    {
                        "resume_run_id": resume_run_id,
                        "takeover_plan_path": takeover_plan_path,
                    }
                    if (resume_run_id or takeover_plan_path)
                    else {}
                )
                result = self.agent_runner.run_code_review(
                    manifest,
                    review_kind=review_kind,
                    window_start=window_start if review_scope == "window" else None,
                    scope=review_scope,
                    redispatch_of=resume_of,
                    **resume_reason_kwargs,
                    **takeover_kwargs,
                )
                # 主 run 收尾时刻（接管时延计时起点）：仅接管模式且结果带
                # 早退标记时记录（getattr 防御替身结果无该字段）。
                if takeover_on_early_exit and getattr(result, "early_exit", False):
                    early_exit_takeover_t0 = time.time()
                # 硬门拦截失败面（evo-review-empty-product-redispatch
                # 1.2）：拦截时完成行透出 run id、manifest 计数与变体
                # （spec「完成行携带失败面」），供止损判定与事后取证入口。
                empty_face = getattr(result, "fail_face", None)
                face_note = ""
                if isinstance(empty_face, dict):
                    face_note = (
                        f"，失败面: variant={empty_face.get('variant')}, "
                        f"manifest={empty_face.get('manifest_count')}"
                    )
                self.logger.info(
                    "admin_monitor",
                    f"{complete_label}：run_id={result.run_id}, "
                    f"inserted={result.inserted}, updated={result.updated}, "
                    # 核销两计数分列（evo-code-review-snapshot-writeoff-
                    # integrity R3）：snapshot_closed=快照核销（非修复
                    # 成果）、fixed=合回修复核销，替代单值 resolved
                    f"{code_review_writeoff_counts_note(result)}, "
                    f"shards={result.shards}"
                    + (f", resume_of={resume_of}" if resume_of else "")
                    + self._pending_writeoff_note()
                    + face_note
                    + (f", error={result.error}" if result.error else ""),
                )
                # 429 打死 run 的自动重派消费侧（add-code-review-concurrency-
                # and-429-resilience D4，task 5.3）：终态结果携带
                # ratelimit_redispatch 意图（含最早冷却到期时刻）→ 收场复位
                # 单飞后经 threading.Timer 延迟重投递（冷却期内 MUST NOT 重派）。
                ratelimit_intent = getattr(result, "ratelimit_redispatch", None)
                # stall 升级重派意图捕获（evo-add-api-stall-disposition-
                # closeout 2.4）：「warning-escalated 且 run 收尾 error」时
                # 车道收尾随结果信封上交 stall_redispatch 意图；与 ratelimit
                # 意图互斥由登记侧条件保证（双条件 ratelimit 优先——429 有
                # 明确 provider 归因，停滞归因仍是假设），此处按 getattr
                # 兜底双保险（防御非互斥形态下双排程挤占唯一 Timer）。
                stall_intent = getattr(result, "stall_redispatch", None)
                # 审查子代理 429 风暴标记消费（evo-code-review-subagent-
                # 429-throttle 2.2）：沿用上方 getattr 意图消费模式读取
                # runner 收尾回填的 review_429_storm/failed_shards，命中
                # 落恰好一条 admin 告警（merge_signal 按 run 去重）。消费
                # 失败仅记 WARNING，不影响 run 收尾既有判定。
                try:
                    self._emit_review_429_storm_alert(result)
                except Exception as storm_err:  # noqa: BLE001 — 告警失败不改变收尾
                    self.logger.warning(
                        "admin_monitor",
                        f"review_429_storm 告警消费失败（{storm_scope_note}）"
                        f": {storm_err}",
                    )
                # 连续早退记账（add-review-early-exit-takeover 2.3）：仅
                # scheduled 全仓非重派 run 参与计数（续审 / 重派轮是链条
                # 延续，不占「当轮 scheduled」位）。连续 2 个早退落 info
                # 信号、一次非早退清零；记账失败只留痕不影响收尾。
                if review_scope == "full" and not resume_of:
                    try:
                        self._record_scheduled_early_exit_review(
                            run_id=str(getattr(result, "run_id", "") or ""),
                            early_exit=bool(
                                getattr(result, "early_exit", False)),
                            missing_batches=len(
                                getattr(result, "undispatched_batches", None)
                                or []),
                        )
                    except Exception as ee_err:  # noqa: BLE001 — 记账失败不改变收尾
                        self.logger.warning(
                            "admin_monitor",
                            f"code-review 连续早退记账失败（不影响收尾）: "
                            f"{ee_err}",
                        )
            except Exception as e:
                self.logger.error("admin_monitor", f"{error_label}: {e}")
            finally:
                with self._code_review_lock:
                    self._code_review_in_flight = False
            # code-review item 42b4a0f7ac08：排程段自带兜底——经 executor
            # 投递时本 _worker 跑在无人消费结果的 Future 里，这里抛出的异常
            # （RATELIMIT_REDISPATCH_MAX import 失败/锁操作等）原本滞留
            # Future 无任何日志，本生命周期唯一的 429 重派机会静默丢失；
            # 同步回退路径有外层 try 兜底，仅异步投递路径暴露。保持排在
            # finally（单飞复位）之后：重派 Timer 冷却可能为 0，若先排程后
            # 复位，回调会在锁内见到在途标志误判放弃。异常记 ERROR 不再上抛。
            # evo-drain-inflight-run-protection 3.1：三分支转发抽为共享方法
            # （分支次序与排队时点约束不变）。
            self._forward_code_review_redispatch_intents(
                ratelimit_intent, stall_intent, empty_face,
                manifest=manifest,
                review_kind=review_kind,
                window_start=window_start if review_scope == "window" else None,
                scope=review_scope,
            )
            # ── 审查早退同迭代即时接管（add-review-early-exit-takeover 2.2）──
            # 主 run 以早退收工（计划缺批 ∧ 成功终态）时，不等下一个巡检
            # tick：此刻单飞标志已由 finally 复位，同迭代调用锚消费共享入口
            # （剃余/attempts 认领/单飞/夜窗/429 归因拒绝全链守卫同 tick 通
            # 道）。守卫拒绝时锚保持在册、留痕回退巡检通道（共享方法内部
            # 留痕）；接管模式续审轮 takeover_on_early_exit=False，不递归。
            # 异常只记 ERROR 不顶替主 run 终态（接管失败回退 tick 通道）。
            if early_exit_takeover_t0 is not None:
                try:
                    self._consume_writeoff_anchor(
                        reason_hint="early_exit",
                        takeover_t0=early_exit_takeover_t0,
                    )
                except Exception as takeover_exc:  # noqa: BLE001 — 接管失败回退 tick
                    self.logger.error(
                        "admin_monitor",
                        f"code-review 早退即时接管异常（回退巡检通道）: "
                        f"{takeover_exc}",
                    )

        try:
            if self._code_review_executor is not None:
                self._code_review_executor.submit(_worker)
            else:
                # executor 不可用（测试/禁用态）：同步执行（行为不变，保逃生门）
                _worker()
            return True, None
        except Exception as e:
            self.logger.error("admin_monitor", f"{submit_fail_label}: {e}")
            _worker()
            return False, e

    def _run_writeoff_anchor_resume_checkpoint(self) -> dict:
        """writeoff 锚即时续审周期扫描（evo-drain-inflight-run-protection 3.1）。

        锚（error 收场抢救落账 / 重启旗标响应退出落账写下，见
        core.code_review.write_pending_writeoff）在册时不等每日周期函数节拍：
        本 tick 即按「本轮收集清单 − 锚 run 链累计已覆盖」剃余组装续审
        manifest 派发（manifest redispatch_of 指回锚 run id），被杀当日的
        覆盖空窗从次日调度节拍压缩到巡检周期级（admin.interval_minutes，
        缺省 5 分钟）。**绕过闸与保留闸**（spec：writeoff 锚即时续审）：

        - 绕过 last_run_date 同日防重闸与 run_at 时点门——同日闸语义是
          「当日已完成一轮」，锚在场恰证明当日未完成；派发前照写防重状态
          （与每日锚路径「投递前即写」口径一致，续审轮即当日一轮）。
        - 保留 enabled 闸（admin.code_review.enabled=false 全链路零动作）、
          夜窗顺延（_code_review_night_window_defer_note 命中即本轮不派，
          留待窗末后巡检自然触发）、单飞闸（与每日检查点同一把
          _code_review_lock 与同一 _code_review_in_flight 标志，锁内原子
          判定+置位，互斥不重派；外层 except 复位口径同每日路径）。
        - 无锚零动作：本扫描不读 run_at/同日防重，锚缺席即返回（周期审查
          的常规派发仍由每日检查点承担，本方法不重复其职责）。
        - 续审 run 自身再失败（429/停滞/零产物）时锚保持或由抢救重写，
          下一 tick 单飞闸空出后本扫描自然重入——周期节拍即天然重试环，
          意图转发（429/stall/empty）与每日路径同语义保留。重试环有止损
          封顶（code-review 台账 96b18b22c66c）：零产物升级标记在册即整轮
          跳过（coverage_gap 锚除外——其续审轮次自带写入侧 attempts 收口）；
          error/重启类锚按锚上 attempts 配额派发，达
          CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME 清锚并升级告警。

        返回调度结果 dict（供测试断言；巡检本身不消费返回值）。
        """
        from core.config import ConfigLoader
        from core.self_review import local_today_str

        from core.code_review import (
            read_pending_writeoff,
            save_code_review_state,
        )

        cr_cfg = ConfigLoader.get_code_review_config(self.config)
        if not cr_cfg.get("enabled"):
            return {"triggered": False, "reason": "disabled"}

        # 锚在册与否是本扫描的唯一触发条件（读取失败按无锚处理，fail-open
        # 与每日锚路径同口径）。
        try:
            anchor = read_pending_writeoff(self.project_root) or {}
        except Exception:  # noqa: BLE001 — 锚读取失败按无锚处理
            anchor = {}
        anchor_run = str(anchor.get("run_id") or "")
        if not anchor_run:
            return {"triggered": False, "reason": "no_anchor"}

        # 零产物止损升级标记复核（code-review 台账 96b18b22c66c）：429/stall/
        # empty 三通道派发前均复核 _code_review_redispatch_escalated，锚续审
        # 环此前缺位——续审 run 反复零落账失败（锚不被抢救重写、覆盖零增长、
        # 收尾覆盖守卫不清锚的形态）时锚恒在册，本扫描每巡检周期重派一次
        # 完整剩余清单审查 run，与零产物止损「自动重派已停止，须人工核查」
        # 的语义直接矛盾。coverage_gap 锚不在本闸范围（其续审轮次自带写入侧
        # attempts 收口、达限清锚升级，见 _claim_writeoff_resume_dispatch；
        # 若拦下会让该锚悬置且其收敛升级永不触发）。
        if str(anchor.get("reason") or "") != "coverage_gap" and getattr(
            self, "_code_review_redispatch_escalated", False
        ):
            memo = getattr(self, "_writeoff_resume_escalated_quiet_runids", None)
            if memo is None:
                memo = self._writeoff_resume_escalated_quiet_runids = set()
            # 容量封顶（同上方 _writeoff_resume_quiet_runids 的姊妹 memo
            # 口径）：本集合只防同锚逐轮 WARNING 刷屏，超限整体清空即可
            # （最多多打一条，无正确性影响）。
            if len(memo) > DAEMON_ERROR_FP_MEMORY_LIMIT:
                memo.clear()
            if anchor_run not in memo:
                memo.add(anchor_run)
                self.logger.warning(
                    "admin_monitor",
                    f"code-review 锚续审跳过：零产物升级信号已发出，续审通道"
                    f"不再自动重派（锚 run {anchor_run}，按既有失败路径收场，"
                    f"须人工核查后清锚或手动重派）",
                )
            return {
                "triggered": False,
                "reason": "writeoff_resume_escalated",
                "resume_of": anchor_run,
            }

        # 夜窗顺延（保留闸）：预计在飞区间与任一夜间静默窗相交即本轮不派
        # ——与每日检查点同一判定单源，命中留痕文案一致。
        defer_note = self._code_review_night_window_defer_note()
        if defer_note is not None:
            self.logger.info("admin_monitor", defer_note)
            return {"triggered": False, "reason": "night_quiet_window_deferred"}

        # 单飞（保留闸）：判定+置位锁内原子完成，防与每日检查点/本扫描自身
        # 上一轮未收尾的续审重派叠发；外部（Dashboard 手动）run 同判。
        with self._code_review_lock:
            if self._code_review_in_flight:
                return {"triggered": False, "reason": "already_running"}
            if self.agent_runner is not None:
                # 快照后迭代（同每日检查点 be53fac9d762 口径）
                running = dict(getattr(self.agent_runner, "_running_agents", None) or {})
                if any(str(rid).startswith("code-review-") for rid in running):
                    return {"triggered": False, "reason": "already_running_agent"}
            self._code_review_in_flight = True
        try:
            # 清单收集骨架与每日检查点单源（item 0f189197ba98）。剃余以
            # 「本轮收集清单 − 锚链累计覆盖」为准：锚 run 是被杀/早夭轮，
            # 其 manifest 反映当时的全量意图；后续轮次新增文件由每日检查点
            # 常规覆盖，不并入续审清单（避免把续审轮越滚越大）。
            review_scope, window_start, _window_kind, manifest = (
                self._collect_code_review_checkpoint_manifest(cr_cfg))
            if not manifest:
                # 收集清单为空（异常态/窗口零变更）：复位单飞返回，锚保持
                # （核销解锁仍由收尾覆盖守卫判定，本路径不触碰核销红线）。
                with self._code_review_lock:
                    self._code_review_in_flight = False
                self.logger.info(
                    "admin_monitor",
                    f"code-review 锚续审：收集清单为空（scope={review_scope}，"
                    f"window_start="
                    f"{window_start.isoformat() if window_start else None}），"
                    f"本轮跳过派发（resume_of={anchor_run}，锚保持）",
                )
                return {"triggered": False, "reason": "no_files"}

            # 剃余骨架经共享方法单源（item 0f189197ba98；失败回退全量清单
            # ——宁锁勿白洗：redispatch_of 仍标注，收尾守卫按锚 run manifest
            # 判覆盖，对齐每日锚路径剃余失败回退口径）。
            manifest, full_manifest_count = self._trim_manifest_for_writeoff_resume(
                anchor_run, manifest)
            if not manifest:
                # 剩余清单为空（锚 run 链已全覆盖）：无需再派（对齐每日锚
                # 路径 writeoff_resume_no_remaining 口径）。锚保持原样——
                # 核销解锁与清锚仍由收尾覆盖守卫判定；防重状态不写（本
                # 路径未派发，不应占用「当日已完成一轮」语义），仅低频留痕
                # （每轮巡检都会命中本分支直至锚被收尾守卫清除，用进程内
                # 备忘去重防刷屏）。
                with self._code_review_lock:
                    self._code_review_in_flight = False
                memo = getattr(self, "_writeoff_resume_quiet_runids", None)
                if memo is None:
                    memo = self._writeoff_resume_quiet_runids = set()
                # 容量封顶（比照 DAEMON_ERROR_FP_MEMORY_LIMIT 姊妹 memo 惯例，
                # 同 _family_intake_mutex_skip_memo/_api_stall_metrics_seen 口径）：
                # 本集合只防同锚逐轮 info 刷屏，长驻 daemon 下锚 run 逐条累积
                # 无淘汰时机；set 无序、防重语义只需近窗口，超限整体清空即可
                # （被清锚最多多打一条 info，无正确性影响）。
                if len(memo) > DAEMON_ERROR_FP_MEMORY_LIMIT:
                    memo.clear()
                if anchor_run not in memo:
                    memo.add(anchor_run)
                    self.logger.info(
                        "admin_monitor",
                        f"code-review 锚续审剩余清单为空，本轮跳过派发"
                        f"（reason=writeoff_resume, resume_of={anchor_run}, "
                        f"剩余 0/{full_manifest_count} 文件；锚保持，核销解锁"
                        f"由收尾覆盖守卫判定）",
                    )
                return {
                    "triggered": False,
                    "reason": "writeoff_resume_no_remaining",
                    "resume_of": anchor_run,
                }

            # 锚上 attempts 配额（code-review 台账 96b18b22c66c）：error 抢救/
            # 读取失败/落账异常/重启旗标类锚写入侧不带 attempts、不设上限
            # ——派发前消费侧计数（对齐 coverage_gap 先例的锚上 attempts 语义），
            # 达 CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME 清锚并升级告警、本轮
            # 不派，失败形态下续审环有界收敛。
            if not self._claim_writeoff_resume_dispatch(anchor_run):
                with self._code_review_lock:
                    self._code_review_in_flight = False
                return {
                    "triggered": False,
                    "reason": "writeoff_resume_attempts_exhausted",
                    "resume_of": anchor_run,
                }

            # 结构化续审日志（与每日锚路径同键 reason=writeoff_resume，检索
            # 对账一致）——骨架经共享方法单源（item 0f189197ba98）。
            self._log_writeoff_resume_dispatch(
                anchor_run, manifest, full_manifest_count)

            # 上限截断（与每日检查点同配置键）
            max_files = cr_cfg.get("max_files", 500)
            if max_files > 0 and len(manifest) > max_files:
                manifest = manifest[:max_files]

            # 防重状态写入（投递前即写，与每日锚路径「投递成功/失败均不重试」
            # 口径一致——续审轮即当日一轮，接管当日调度节拍）。
            save_code_review_state(self.project_root, local_today_str())

            # manifest redispatch_of 指回锚 run id（收尾覆盖守卫按链式累计
            # 覆盖判定）；redispatch_reason=writeoff_resume 与续审检索对账键
            # 一致（task 3.2）——worker 骨架与投递/同步回退经共享方法单源
            # （item 0f189197ba98），差异文案经参数注入（review_kind 恒为
            # scheduled，共享方法内置）。
            dispatched, dispatch_exc = self._dispatch_code_review_checkpoint_worker(
                manifest=manifest,
                window_start=window_start,
                review_scope=review_scope,
                resume_of=anchor_run,
                # 续审 run 自身早退不得递归接管（add-review-early-exit-
                # takeover 2.2）：仍走既有 tick 通道与 attempts 上限。
                takeover_on_early_exit=False,
                complete_label="code-review 锚续审完成",
                error_label="code-review 锚续审异常",
                storm_scope_note="锚续审收尾不受影响",
                submit_fail_label="code-review 锚续审后台投递失败，回退同步执行",
            )
            if dispatched:
                return {
                    "triggered": True,
                    "ok": True,
                    "reason": "writeoff_resume_dispatched",
                    "resume_of": anchor_run,
                    "remaining": len(manifest),
                    "date": local_today_str(),
                }
            # 投递失败已回退同步执行（对齐每日检查点 9803d23b31dc 口径；
            # 防重已写，_worker 自身 finally 复位单飞）。
            return {
                "triggered": True,
                "ok": False,
                "reason": f"exception: {dispatch_exc}",
                "resume_of": anchor_run,
                "date": local_today_str(),
            }
        except Exception as e:
            with self._code_review_lock:
                self._code_review_in_flight = False
            self.logger.error(
                "admin_monitor",
                f"code-review 锚续审异常（单飞标志已复位）: {e}",
            )
            return {"triggered": True, "ok": False, "reason": f"exception: {e}"}

    def _record_scheduled_early_exit_review(
        self, *, run_id: str, early_exit: bool, missing_batches: int
    ) -> None:
        """scheduled 全仓 run 的早退判定记账与连续早退信号（2.3）。

        以 ``code_review_state.json`` 的 ``last_scheduled_early_exit`` 为源
        （既有同日防重状态文件，读写两侧均在册）记录最近一个 scheduled 全仓
        run 的早退判定：连续 2 个 True 时落 ``code_review_early_exit`` 信号
        （severity=info，evidence 含两 run id 与各自缺批数，dedup_key 带本地
        自然日=同日去重）；一次非早退 scheduled run 打断即清零（记录被当轮
        覆写为 False）。信号只把失效面从通用覆盖缺口里单独指出来，MUST NOT
        触发重派（重派由即时接管 / tick 锚消费通道负责）。记账异常由调用方
        兜底（不影响 run 收尾）。
        """
        from core.code_review import (
            _atomic_write,
            _code_review_state_path,
            read_code_review_state,
        )

        state = read_code_review_state(self.project_root) or {}
        prev = state.get("last_scheduled_early_exit")
        prev = prev if isinstance(prev, dict) else {}
        prev_early = bool(prev.get("early_exit"))
        state["last_scheduled_early_exit"] = {
            "run_id": str(run_id),
            "early_exit": bool(early_exit),
            "missing_batches": int(missing_batches or 0),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write(
            _code_review_state_path(self.project_root),
            json.dumps(state, ensure_ascii=False, indent=2),
        )
        if not (early_exit and prev_early):
            return
        self._emit_review_early_exit_signal(
            run_id=str(run_id),
            prev_run_id=str(prev.get("run_id") or "unknown"),
            missing=int(missing_batches or 0),
            prev_missing=int(prev.get("missing_batches") or 0),
        )

    def _emit_review_early_exit_signal(
        self, *, run_id: str, prev_run_id: str, missing: int, prev_missing: int
    ) -> None:
        """落 ``code_review_early_exit`` 信号（info，同日去重，design D5）。

        dedup_key 带本地自然日：同日只落一条（第三轮连退同日命中去重静默，
        次日新链再退才再落）；写盘异常只 WARNING（fail-open，不影响收尾）。
        """
        from core.admin_store import SIGNAL, AdminStore
        from core.self_review import local_today_str

        project_name = Path(self.project_root).name
        dedup_key = f"{CODE_REVIEW_EARLY_EXIT_SIGNAL}:{local_today_str()}"
        try:
            store = AdminStore(self.project_root, self.logger)
            store.append_if_absent(
                {
                    "kind": SIGNAL,
                    "signal_type": CODE_REVIEW_EARLY_EXIT_SIGNAL,
                    "dedup_key": dedup_key,
                    "spec": None,
                    "severity": "info",
                    "description": (
                        f"连续 2 个 scheduled 全仓审查在分片未派完时收工"
                        f"（早退，{prev_run_id} 缺 {prev_missing} 批、"
                        f"{run_id} 缺 {missing} 批）；框架已同迭代接管续审，"
                        f"本信号只提示该失效面反复出现"
                    ),
                    "evidence": (
                        f"项目名={project_name}; runs={prev_run_id}+{run_id}; "
                        f"plan_missing_batches={prev_missing}+{missing}; "
                        f"dedup_key={dedup_key}"
                    ),
                    "action_taken": (
                        "两轮均已按早退分类并即时接管续审（锚 gap_kind="
                        "early_exit），本轮仅登记连续早退信号"
                    ),
                    "recommended_action": (
                        "核查审查编排者为何反复在分片未派完时收工"
                        "（提示词遵守情况/轮次与超时余量）；若接管续审仍未"
                        "收敛，考虑人工手动触发全仓审查"
                    ),
                },
                lambda rec: (
                    rec.get("kind") == SIGNAL
                    and rec.get("signal_type") == CODE_REVIEW_EARLY_EXIT_SIGNAL
                    and rec.get("dedup_key") == dedup_key
                    and not rec.get("handled")
                ),
            )
        except Exception as e:  # noqa: BLE001 — 信号失败不影响收尾
            self.logger.warning(
                "admin_monitor",
                f"code_review_early_exit 信号写入失败: {e}",
            )

    def _claim_writeoff_resume_dispatch(self, anchor_run: str) -> bool:
        """error_salvage/重启类 writeoff 锚续审派发前的 attempts 配额判定与递增。

        coverage_gap 锚自带写入侧收口（core.agent_runner.maintenance_runs.
        _maintain_coverage_gap_anchor：重派 run 收尾递增 attempts、达
        CODE_REVIEW_COVERAGE_GAP_MAX_RESUME 清锚并升级告警），不经本消费侧
        配额，恒放行。其余 reason 锚（error_salvage / read_failure_salvage /
        upsert_failure_salvage / restart_checkpoint——写入侧均不带 attempts、
        不设上限，code-review 台账 96b18b22c66c）在派发前于锚上递增 attempts
        （覆盖写原子落盘，计数承载位置对齐 coverage_gap 先例的锚字段），达
        ``CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME`` 清锚并发升级告警
        （``_escalate_writeoff_resume_unresolved``）——续审 run 反复零落账失败
        （锚不被抢救重写）时续审环有界收敛，与 coverage_gap 先例及
        429/stall/empty 三通道止损口径一致。

        锚换写世代即计数清零（抢救重写新锚不带 attempts）：计数只封顶
        「零进展重派」——续审轮落了部分覆盖会被抢救重写为新锚，链条有进展
        不受旧计数压制。锚读取失败放行（fail-open：配额记账失效不阻断续审，
        宁多派一轮也不把审查链路锁死）。返回 True＝允许派发（达限以外场景，
        attempts 已按需递增落盘）；False＝达限（锚已清、升级告警已落，调用方
        MUST NOT 派发）。单飞复位与防重状态由调用方自理（两调用点侧效应口径
        不同）。
        """
        from core.code_review import (
            clear_pending_writeoff,
            read_pending_writeoff,
            write_pending_writeoff,
        )

        try:
            anchor = read_pending_writeoff(self.project_root) or {}
        except Exception:  # noqa: BLE001 — 锚读取失败放行（fail-open）
            return True
        if str(anchor.get("reason") or "") == "coverage_gap":
            return True
        if str(anchor.get("run_id") or "") != anchor_run:
            # 锚已被换写/清除（与调用方取到的锚不同代）：不计数不拦截，本轮
            # 按调用方既有决策派发（redispatch_of 指向的链根覆盖对账仍由收尾
            # 守卫按锚 run manifest 判定）。
            return True
        try:
            attempts = int(anchor.get("attempts", 0))
        except (TypeError, ValueError):
            attempts = 0
        if attempts >= CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME:
            try:
                clear_pending_writeoff(self.project_root)
            except Exception as e:  # noqa: BLE001 — 清锚失败只留痕不改判定
                self.logger.error(
                    "admin_monitor",
                    f"code-review 锚续审达上限清锚失败（锚 run {anchor_run}）"
                    f": {e}",
                )
            self._escalate_writeoff_resume_unresolved(anchor_run, attempts)
            self.logger.warning(
                "admin_monitor",
                f"code-review 锚续审连续 {attempts} 轮派发未收敛，达上限 "
                f"{CODE_REVIEW_WRITEOFF_ANCHOR_MAX_RESUME}，已清锚停止自动"
                f"续审（锚 run {anchor_run}，等待下一个常规审查周期或人工补齐）",
            )
            return False
        anchor["attempts"] = attempts + 1
        anchor["at"] = datetime.now(timezone.utc).isoformat()
        try:
            write_pending_writeoff(self.project_root, anchor)
        except Exception as e:  # noqa: BLE001 — 记账失败放行（fail-open）
            self.logger.warning(
                "admin_monitor",
                f"code-review 锚续审 attempts 记账失败（锚 run {anchor_run}）"
                f": {e}",
            )
        return True

    def _escalate_writeoff_resume_unresolved(self, anchor_run: str,
                                             attempts: int) -> None:
        """error_salvage/重启类锚续审达上限的升级告警（code-review 台账
        96b18b22c66c）。

        对齐 maintenance_runs._emit_review_coverage_gap_unresolved_alert 先例
        （kind=ESCALATION、``append_if_absent`` 按锚 run 去重）：清锚是停止
        自动续审的收口，本告警把「需要人工兜底」的终局外露。写盘异常只
        WARNING 留痕（fail-open，不改变清锚动作）。
        """
        dedup_key = (
            f"{CODE_REVIEW_WRITEOFF_RESUME_UNRESOLVED_SIGNAL}:{anchor_run}"
        )

        def _inflight(rec: dict) -> bool:
            return (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type")
                == CODE_REVIEW_WRITEOFF_RESUME_UNRESOLVED_SIGNAL
                and rec.get("dedup_key") == dedup_key
                and not rec.get("handled")
            )

        try:
            self.store.append_if_absent(
                {
                    "kind": ESCALATION,
                    "signal_type": CODE_REVIEW_WRITEOFF_RESUME_UNRESOLVED_SIGNAL,
                    "dedup_key": dedup_key,
                    "spec": None,
                    "severity": "critical",
                    "description": (
                        f"code-review 锚续审连续 {attempts} 轮派发未收敛（锚 "
                        f"run {anchor_run}）——已清锚停止自动续审，等待下一个"
                        f"常规审查周期或人工补齐"
                    ),
                    "evidence": (
                        f"项目名={self.project_root.name}; "
                        f"run_id={anchor_run}; attempts={attempts}; "
                        f"dedup_key={dedup_key}"
                    ),
                    "action_taken": (
                        "清除 pending-writeoff 锚，锚续审扫描自然空转"
                        "（消费侧派发前 attempts 配额收口，对齐 coverage_gap "
                        "达限清锚先例）"
                    ),
                    "recommended_action": (
                        "人工核查锚链剩余清单的续审失败成因（429 打死/零产物"
                        "硬门拦截等），必要时手动触发全仓审查"
                    ),
                },
                _inflight,
            )
        except Exception as e:  # noqa: BLE001 — 告警 fail-open，不影响清锚收口
            self.logger.warning(
                "admin_monitor",
                f"code-review 锚续审未收敛升级告警写入失败（锚 run "
                f"{anchor_run}）: {e}",
            )

    # ── 周期审查跨窗顺延（evo-add-review-night-defer-snapshot-writeoff 2.1）──

    def _code_review_archive_duration_max(self) -> Optional[float]:
        """归档 code-review run 实测时长最大值（秒）；无有效样本返回 None。

        样本源（design D2）：``.fenix/runs/archive/code-review-*.jsonl`` 尾部
        run_metrics 行 ``duration_s``，按归档新→旧取最近
        ``NIGHT_QUIET_DURATION_SAMPLE_LIMIT``（=3，core.code_fix 单源导入，
        对齐 code-fix 同名常量的样本策略）轮的**最大值**（evo-review-night-
        window-resume-hardening 1.1：均值改 max——纯均值对审查时长方差与
        单调上行趋势系统性滞后，10-17 01:00 派发按均值 9577.2s 判不相交放行、
        实跑 12778s 低估 33% 死于断窗；3 样本下不做 p90，取 max 形态）；可用
        样本不足 3 时取已有样本最大值。历史行缺字段/负值/非有限
        数值一律剔除。尾部读取按 512KB 窗（run_metrics 行落 run 收尾段，全
        量转录可达数十 MB，整读无谓）；窗内截断/损坏行跳过。归档目录缺失/
        列举或读取异常一律按无样本处理——顺延判定 fail-open 依据，MUST NOT
        因取样阻断派发主路径。
        """
        from .code_fix import NIGHT_QUIET_DURATION_SAMPLE_LIMIT

        archive_dir = Path(self.project_root) / ".fenix" / "runs" / "archive"
        samples: list = []

        def _archive_mtime(p: Path) -> float:
            # stat 守卫（code-review item 68973543a88e）：glob 与 stat 之间
            # 归档副本会被 runs 保留清理并发删除/移动（_admin_run_file：归档
            # 副本不再永久保留），sorted 的 key 里任一 p.stat() 抛
            # FileNotFoundError/OSError 即沿外层 except 令整轮取样返回 None，
            # 顺延判定静默退化为仅判派发时刻落窗。失败文件记 mtime 0.0 沉底
            # （reverse 排序后由读取段既有 OSError 守卫跳过），对齐
            # _detect_repeated_failures 的逐文件守卫口径（item 57cb3554af55）。
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0

        try:
            candidates = sorted(
                archive_dir.glob("code-review-*.jsonl"),
                key=_archive_mtime,
                reverse=True,
            )
            for path in candidates:
                if len(samples) >= NIGHT_QUIET_DURATION_SAMPLE_LIMIT:
                    break
                # 尾部读已收敛到 _read_tail_lines 单点（与其他消费方口径
                # 对齐，不依赖 TextIOWrapper.seek 的非文档化任意字节偏移）；
                # 窗口切入的截断首行按单点语义丢弃（原本靠 json.loads 剔除）。
                try:
                    first_line_truncated, tail = _read_tail_lines(
                        path, _ARCHIVE_METRICS_TAIL_WINDOW)
                except OSError:
                    continue
                lines = tail.splitlines()
                if first_line_truncated:
                    lines = lines[1:]  # 丢弃窗口切入可能截断的首行
                last: dict = {}
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(rec, dict)
                            and rec.get("type") == "run_metrics"):
                        last = rec
                try:
                    dur = float(last.get("duration_s"))
                except (TypeError, ValueError):
                    continue
                if dur < 0 or not math.isfinite(dur):
                    continue
                samples.append(dur)
        except Exception:  # noqa: BLE001 — 取样失败按无样本回退（fail-open）
            return None
        if not samples:
            return None
        # max 而非 sum/len（evo-review-night-window-resume-hardening 1.1）：
        # 估计取近几轮实测时长最大值——宁可高估顺延（审查后移窗后数小时，
        # 周期任务不丢工作量），不可低估放行穿窗死亡（~110 美元/轮死亡期望）。
        return max(samples)

    def _code_review_night_window_defer(self) -> "tuple[str, float] | None":
        """周期审查跨窗顺延判定单源：顺延返回 (日志文案, 下一可派发时刻
        epoch) 二元组，不顺延返回 None。

        判定（design D2）：派发时刻加近几轮归档 code-review run 实测时长
        最大值（``_code_review_archive_duration_max``；无有效样本回退仅判
        派发时刻落窗）得预计在飞区间，与任一夜间静默窗相交即顺延——本轮
        不派发、不写同日防重状态，留待窗末后巡检自然触发。窗配置与解析
        复用 core.code_fix 单源（``_parse_night_quiet_windows``，键
        ``admin.code_review_fix.night_quiet_window``，与 code-fix 车道同键
        同缺省），MUST NOT 引入第二份窗配置。多窗与预计区间相交取最晚窗末
        为「下一可派发时刻」（仅日志文案，实际派发交由巡检自然到达）。与
        provider 瞬断冻结不复用：冻结态已有全局冻结闸（
        ``_night_dispatch_block_reasons``），本判定只管窗相交。

        配置读取/解析/取样异常一律按不顺延处理——观测失败 MUST NOT 阻断
        派发主路径。调用方职责（契约）：命中时 MUST NOT 写同日防重状态
        （否则顺延当日永不跑）、MUST 复位单飞标志（对齐空 manifest 分支
        口径）。定时审查路径只需文案，经薄封装
        _code_review_night_window_defer_note 消费；429 重派路径
        （_consume_ratelimit_redispatch）另需下一可派发时刻以重排 Timer，
        直接消费本二元组（code-review item 19a93cd1e240）。
        """
        try:
            from .code_fix import (
                NIGHT_QUIET_WINDOW_DEFAULT,
                _epoch_iso,
                _local_window_end_epoch,
                _parse_night_quiet_windows,
            )

            raw = self._get_config(
                "admin.code_review_fix.night_quiet_window",
                NIGHT_QUIET_WINDOW_DEFAULT,
            )
            windows = _parse_night_quiet_windows(raw)
            if windows is None:
                # 解析失败静默 fail-open 处补与 code-fix 车道同款消费期
                # WARNING（evo-add-night-window-bool-normalization 1.3，进程
                # 级去重）；停用态（off/空串/布尔 false）在 helper 内排除，
                # 缺省合法窗（键缺失走缺省值）不进此分支。
                _warn_night_quiet_window_invalid(raw, self.logger)
            if not windows:
                return None
            lt = time.localtime()
            cur = lt.tm_hour * 60 + lt.tm_min
            est = self._code_review_archive_duration_max()
            if est is None:
                crossing = [w for w in windows if w[0] <= cur < w[1]]
                sample_note = "无实测样本，仅判派发时刻落窗"
            else:
                cur_s = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
                # 相交判定对齐 code-fix 守卫口径：派发时刻已落窗（任一窗
                # start<=cur<end）或预计结束越过尚未开始的窗起点（严格
                # 大于——恰压线视作不相交，批次在窗起点整点前收尾）。
                # 次日实例臂（code-review item cd34fba7e699）：cur >= w[1] 的
                # 窗按当日分钟数判「今日已结束」，但深夜派发的预计在飞区间
                # 跨午夜时撞入的是该窗的次日实例——cur_s + est 折算到次日
                # （窗起点 +1440 分钟）同样计入相交，防 23:50 类深夜派发穿
                # 03:00-04:45 等晨窗被断窗击杀。三臂按 cur 与 w[0]/w[1] 关系
                # 互斥划分（窗解析恒保证 start<end），同日两臂语义不变。
                crossing = [
                    w for w in windows
                    if (w[0] <= cur < w[1])
                    or (cur < w[0] and cur_s + est > w[0] * 60)
                    or (cur >= w[1] and cur_s + est > (w[0] + 1440) * 60)
                ]
                sample_note = f"近几轮实测最大时长 {est:.0f} 秒"
            if not crossing:
                return None
            cur_clock = f"{lt.tm_hour:02d}:{lt.tm_min:02d}"
            if est is None:
                span = f"{cur_clock}（派发时刻）"
            else:
                end_s = cur_s + int(est)
                span = (
                    f"{cur_clock}-"
                    f"{(end_s // 3600) % 24:02d}:{(end_s % 3600) // 60:02d}"
                )
            next_ts = _local_window_end_epoch(max(w[1] for w in crossing))
            # 次日实例臂（code-review item cd34fba7e699）配套：经次日臂命中
            # 的窗（cur >= w[1]）当日窗末已过，_local_window_end_epoch 按当日
            # 日期构造会把「下一可派发时刻」落在过去——抬到次日窗末，否则
            # 429/stall 重派 Timer 路径 delay=max(0, …)=0 会立即重派即穿窗、
            # 并原地零延迟热旋重排到午夜日期翻转。同日两臂命中时窗末必在
            # 未来，此抬升不生效（保持既有行为）。86400 直加跨 DST 有 ±1h
            # 误差，对派发顺延属可接受近似。
            if next_ts <= time.time():
                next_ts += 86400
            return (
                "code-review: 预计审查区间与夜间静默窗相交，本轮顺延不派发"
                f"（预计区间 {span}，{sample_note}；窗区间 "
                f"{', '.join(w[2] for w in crossing)}；下一可派发时刻="
                f"{_epoch_iso(next_ts)}），同日防重未写、窗末后巡检自然触发",
                next_ts,
            )
        except Exception:  # noqa: BLE001 — 判定失败按不顺延处理（fail-open）
            return None

    def _code_review_night_window_defer_note(self) -> Optional[str]:
        """周期审查跨窗顺延判定薄封装：顺延返回日志文案，不顺延返回 None。

        定时审查路径（_run_code_review_checkpoint）只消费文案；429 重派
        路径（_consume_ratelimit_redispatch）需连同下一可派发时刻一并取用
        以重排 Timer，直接调 _code_review_night_window_defer。
        """
        defer = self._code_review_night_window_defer()
        return defer[0] if defer is not None else None

    def _pending_writeoff_note(self) -> str:
        """pending-writeoff 锚在侧 → 完成日志追加「部分覆盖待核销」标注。

        evo-add-review-night-defer-snapshot-writeoff 3.3：error 收场抢救落账
        会写待核销锚（``.fenix/code-review/writeoff-pending.json``，见
        ``core.code_review.write_pending_writeoff``），审查完成日志两处落账
        文案读到锚即追加标注（观测走日志，不加告警、不进 dashboard 新页，
        design D4）。读取异常按无锚处理——标注缺失 MUST NOT 影响完成日志
        主路径。
        """
        try:
            from core.code_review import read_pending_writeoff

            pending = read_pending_writeoff(self.project_root)
        except Exception:  # noqa: BLE001 — 标注失败不影响完成日志主路径
            return ""
        if not pending:
            return ""
        rid = str(pending.get("run_id") or "unknown")
        return f"，部分覆盖待核销（run_id={rid}）"

    # ── 429 限流重派消费侧（add-code-review-concurrency-and-429-resilience D4，task 5.3）──
    def _schedule_ratelimit_redispatch(self, manifest, review_kind, window_start,
                                       scope, intent: dict) -> None:
        """登记 429 重派意图并经延迟投递在冷却到期后重调 ``run_code_review`` 一次。

        ``run_code_review`` 唯一生产调用方（本文件 ``_run_code_review_checkpoint``
        的 ``_worker``）观测到终态结果携带 ``ratelimit_redispatch`` 意图（含最早
        冷却到期时刻）时进入本方法。守卫：
        - 重派上限常量 ``RATELIMIT_REDISPATCH_MAX = 1``：本 monitor 生命周期内
          已重派过即不再重派（重派仍 429 按既有失败路径收场，MUST NOT 无限重派）；
        - 至多一个待发 Timer（重复意图不重复排队）；
        - 冷却到期前 MUST NOT 重派：延迟 = max(0, cooldown_until_epoch − now)；
        - cooldown_until_epoch 缺失/非法（不可解析为有限数值）时放弃排程并记
          WARNING（不计配额，按既有失败路径收场升级人工）。
        重派以**原 manifest/参数**复调（幂等保障既有：聚合读侧按 file 去重 +
        提示词「不重审」纪律），并携带 ``redispatch_of`` 供运行记录标注重派缘由。

        排程骨架已收敛至 ``_schedule_code_review_redispatch``（消费侧
        ``_consume_code_review_redispatch`` 先例的登记侧同构收敛），本薄委托
        只注入 429 通道差异点（配额属性/上限常量/消费回调/日志文案）。
        """
        from core.agent_runner.provider_circuit import RATELIMIT_REDISPATCH_MAX

        self._schedule_code_review_redispatch(
            manifest, review_kind, window_start, scope, intent,
            quota_attr="_code_review_ratelimit_redispatches",
            max_limit=RATELIMIT_REDISPATCH_MAX,
            consume_cb=self._consume_ratelimit_redispatch,
            log_label="429",
            escalated_scope_note="两通道",
            cooldown_expiry_note="provider 限流冷却到期",
        )

    def _schedule_stall_redispatch(self, manifest, review_kind, window_start,
                                   scope, intent: dict) -> None:
        """登记 stall 重派意图并经延迟投递在冷却到期后重调 ``run_code_review`` 一次。

        evo-add-api-stall-disposition-closeout 2.4：镜像
        ``_schedule_ratelimit_redispatch`` 骨架的车道侧 stall 意图消费登记
        （「warning-escalated 且 run 收尾 error」时由 run_code_review 收尾随
        结果信封上交 stall_redispatch 意图）。守卫同款：
        - 重派上限 ``STALL_REDISPATCH_MAX = 1``（maintenance_runs 常量）：
          本 monitor 生命周期内已重派过即不再重派——重派仍停滞/仍败按既有
          失败路径收场升级人工，MUST NOT 无限重派；与 429 重派配额各自
          独立计数（``_code_review_stall_redispatches``），互不挤占；
        - 至多一个待发 Timer：与 429 重派共用 ``_code_review_redispatch_timer``
          句柄（同一时刻至多一个待发重派，跨意图互斥）；
        - 冷却到期前 MUST NOT 重派：延迟 = max(0, cooldown_until_epoch − now)；
        - cooldown_until_epoch 缺失/非法时放弃排程并记 WARNING（不计配额）。
        重派以**原 manifest/参数**复调并携带 ``redispatch_of`` 标注重派缘由
        （分片续跑/幂等保障由消费内核共享）。

        排程骨架已收敛至 ``_schedule_code_review_redispatch``（消费侧
        ``_consume_code_review_redispatch`` 先例的登记侧同构收敛），本薄委托
        只注入 stall 通道差异点（配额属性/上限常量/消费回调/日志文案/
        ``latency_max`` 尾注）。
        """
        from core.agent_runner.maintenance_runs import STALL_REDISPATCH_MAX

        self._schedule_code_review_redispatch(
            manifest, review_kind, window_start, scope, intent,
            quota_attr="_code_review_stall_redispatches",
            max_limit=STALL_REDISPATCH_MAX,
            consume_cb=self._consume_stall_redispatch,
            log_label="stall",
            escalated_scope_note="各通道",
            cooldown_expiry_note="停滞冷却到期",
            scheduled_extra_note=(
                f"（latency_max={intent.get('latency_max_seconds')}s）"),
        )

    def _schedule_code_review_redispatch(self, manifest, review_kind,
                                         window_start, scope, intent, *,
                                         quota_attr: str, max_limit: int,
                                         consume_cb, log_label: str,
                                         escalated_scope_note: str,
                                         cooldown_expiry_note: str,
                                         scheduled_extra_note: str = "") -> None:
        """429 / stall 双通道重派排程共享骨架（code-review 台账 c5c6075822c0）。

        ``_schedule_ratelimit_redispatch`` 与 ``_schedule_stall_redispatch``
        原为约百行逐行镜像（本文件曾三次逐侧修同一缺陷：91602e39d491、
        7e5fbd614cdd、2d15a48ece2a，漂移风险实证），守卫链全量同构——升级
        守卫 → 配额上限 → 待发 Timer 互斥 → 冷却解析守卫 → 占额 → Timer
        构造 → 链登记时序 → start 失败回滚（含 ca0f35756b3f 链标记回滚）——
        比照消费侧 ``_consume_code_review_redispatch`` 单源先例收敛，通道
        差异点经参数注入：
        - ``quota_attr``：通道配额计数属性名（``_code_review_*_redispatches``，
          两通道独立计数、互不挤占）；
        - ``max_limit``：通道重派上限常量（薄委托内各自导入）；
        - ``consume_cb``：冷却到期消费回调（各通道薄包装，单源内核
          ``_consume_code_review_redispatch``）；
        - ``log_label`` / ``escalated_scope_note`` / ``cooldown_expiry_note`` /
          ``scheduled_extra_note``：日志前缀与通道文案（日志内容与原两通道
          逐字节一致）。
        """
        run_id = str(intent.get("run_id") or "")
        with self._code_review_lock:
            # 升级信号已发出（evo-review-empty-product-redispatch 1.1）→ 两
            # 通道均不再自动重派（避免与夜间顺延/抢救面叠加震荡，design 双
            # 通道配额约束第三条）。惰性取值（getattr 缺省 False）：__new__
            # 测试替身未走 __init__ 也判「未升级」，对齐本类惰性回退惯例。
            if getattr(self, "_code_review_redispatch_escalated", False):
                self.logger.warning(
                    "admin_monitor",
                    f"code-review {log_label} 重派跳过：零产物升级信号已发出，"
                    f"{escalated_scope_note}均不再自动重派（原 run {run_id}，"
                    f"按既有失败路径收场）",
                )
                return
            # 链登记移至守卫全过、占额与 Timer 构造成功之后（code-review item
            # 91602e39d491，429/stall 两登记处同口径）：下方配额/Timer 占用/
            # 冷却合法性任一守卫放弃都不发生实际重派，若在此先行登记链标记
            # 却永久留存，本 run 再遭产物硬门拦截会被
            # _handle_code_review_empty_product 的链命中判定误当「重派仍零
            # 有效行」直接升级、烧掉该通道唯一一次重派机会。
            # 配额惰性取值（getattr 缺省 0，code-review item f0f31ababc30）：
            # __new__ 测试替身未走 __init__ 时按「未占额」兜底，对齐上方升级
            # 标记与 _handle_code_review_empty_product 的惰性回退惯例，防半
            # 初始化实例在此 AttributeError 中断重派排程。
            if getattr(self, quota_attr, 0) >= max_limit:
                self.logger.warning(
                    "admin_monitor",
                    f"code-review {log_label} 重派跳过：已达上限 {max_limit}"
                    f"（原 run {run_id}，按既有失败路径收场）",
                )
                return
            if self._code_review_redispatch_timer is not None:
                self.logger.info(
                    "admin_monitor",
                    f"code-review {log_label} 重派跳过：已有待发重派 Timer"
                    f"（原 run {run_id}）",
                )
                return
            # code-review item 2d15a48ece2a：先解析冷却到期时刻，缺失/非法
            # （不可解析为有限数值，NaN/inf 视同非法）时放弃排程并记 WARNING
            # （按既有失败路径收场升级人工），不计配额、不排 Timer——旧写法
            # `or 0.0` 会得大负数被 max(0.0, …) 归零、Timer 立即触发，在
            # provider 限流窗口内烧掉唯一一次重派额度（重派仍 429 即按失败
            # 收场），违背「冷却到期前 MUST NOT 重派」契约。在占额前置判定，
            # 放弃路径无需回滚。
            try:
                cooldown_until_epoch = float(intent.get("cooldown_until_epoch"))
            except (TypeError, ValueError):
                cooldown_until_epoch = None
            if cooldown_until_epoch is None or not math.isfinite(cooldown_until_epoch):
                self.logger.warning(
                    "admin_monitor",
                    f"code-review {log_label} 重派放弃：intent 无合法 "
                    f"cooldown_until_epoch（原 run {run_id}，按既有失败路径"
                    f"收场升级人工）",
                )
                return
            # 登记即占额（防并发意图重复消耗/重复排队）；消费侧若因单飞放弃
            # 不退额——防风暴优先（429 / stall 登记处同口径）。
            setattr(self, quota_attr, getattr(self, quota_attr, 0) + 1)
            delay = max(0.0, cooldown_until_epoch - time.time())
            timer = threading.Timer(
                delay,
                consume_cb,
                args=(manifest, review_kind, window_start, scope, run_id),
            )
            timer.daemon = True
            self._code_review_redispatch_timer = timer
            # 链登记（evo-review-empty-product-redispatch 1.1；item 91602e39d491）：
            # 守卫全过、占额与 Timer 构造成功后才登记——登记即「本 run 链已被
            # 本通道重派」的事实陈述，其后再次硬门拦截只升级不再重派（双通道
            # 互不叠加调度）。惰性建集（__dict__.setdefault，对齐
            # _register_run_harness 惯例）。
            if run_id:
                self.__dict__.setdefault(
                    "_code_review_redispatched_runs", set()).add(run_id)
        try:
            self.logger.info(
                "admin_monitor",
                f"code-review {log_label} 重派已排程：原 run {run_id}，"
                f"{int(delay)}s 后（{cooldown_expiry_note}）以原 manifest 重派"
                f"一次{scheduled_extra_note}",
            )
            timer.start()
        except Exception as e:
            # code-review item 7e5fbd614cdd：投递失败回滚，对齐
            # _consume_code_review_redispatch 的 submit 失败回滚口径——配额占用与
            # 句柄登记已在锁内完成，start 失败若不回滚，句柄唯一清零点（冷却回调）
            # 永不触发 → 幽灵 Timer 句柄 + 配额已消耗，本生命周期唯一一次重派
            # 机会被永久占用（后续意图只会命中误导性的「已达上限」跳过日志）。
            with self._code_review_lock:
                setattr(self, quota_attr, getattr(self, quota_attr, 0) - 1)
                if self._code_review_redispatch_timer is timer:
                    self._code_review_redispatch_timer = None
                # item ca0f35756b3f：上方锁内已完成链登记（本方法锁内
                # _code_review_redispatched_runs 登记处），start 失败
                # 时实际重派从未发生，链标记须与配额/句柄同口径回滚——否则本 run
                # 再遭产物硬门拦截会被 _handle_code_review_empty_product 链命中
                # 误判「重派仍零有效行」直接升级，烧掉配额已回滚本应保留的
                # 唯一重派机会（登记延迟修复 91602e39d491 要防的假链命中）。
                if run_id:
                    self.__dict__.setdefault(
                        "_code_review_redispatched_runs", set()).discard(run_id)
            timer.cancel()
            self.logger.error(
                "admin_monitor",
                f"code-review {log_label} 重派排程失败: {e}（原 run {run_id}，"
                f"已回滚重派配额、Timer 句柄与重派链登记）",
            )

    def _consume_ratelimit_redispatch(self, manifest, review_kind, window_start,
                                      scope, original_run_id: str) -> None:
        """冷却到期回调：以原 manifest/参数重调 ``run_code_review`` 一次（task 5.3）。

        429 意图薄包装（evo-add-api-stall-disposition-closeout 2.4）：共享
        消费内核见 ``_consume_code_review_redispatch``（单飞守卫/夜间静默窗
        顺延/分片续跑/executor 投递与回滚口径全部同源），本包装只锚定意图
        种类（日志前缀「429 重派」、顺延重排目标本回调）。
        """
        self._consume_code_review_redispatch(
            manifest, review_kind, window_start, scope, original_run_id,
            intent_kind="ratelimit",
        )

    def _consume_stall_redispatch(self, manifest, review_kind, window_start,
                                  scope, original_run_id: str) -> None:
        """stall 意图冷却到期回调（evo-add-api-stall-disposition-closeout 2.4）。

        镜像 ``_consume_ratelimit_redispatch`` 薄包装：共享消费内核
        ``_consume_code_review_redispatch``，本包装只锚定意图种类（日志前缀
        「stall 重派」、顺延重排目标本回调）。单飞守卫语义同源：车道忙时
        放弃本次重派（原 run 分片产物已被 error 收场抢救落账，不因放弃而
        丢失），放弃不退 stall 重派配额（防风暴优先）。
        """
        self._consume_code_review_redispatch(
            manifest, review_kind, window_start, scope, original_run_id,
            intent_kind="stall",
        )

    def _consume_code_review_redispatch(self, manifest, review_kind, window_start,
                                        scope, original_run_id: str,
                                        intent_kind: str) -> None:
        """重派消费共享内核（429 / stall 两类意图同源，closeout 2.4）。

        ``intent_kind``：``"ratelimit"``（429 配额恢复重派，task 5.3）或
        ``"stall"``（API 停滞升级重派，closeout 2.4）——仅差日志前缀
        （「429 重派」/「stall 重派」）与夜间静默窗顺延的重排目标（各自
        回调，冷却时长语义由登记侧 intent 自带、顺延沿用已占配额不重复
        占额）。单飞守卫：车道忙时放弃本次重派（原 run 的分片产物仍被
        error 收场抢救落账，不因放弃而丢失）——既查本车道自有标志（新周期
        run 在途），也探测外部（如 Dashboard 手动）启动的 code-review run
        （对齐 _run_code_review_checkpoint 的 _running_agents 前缀探测；外部
        run 的置位/复位不经过本监视器自有 _worker，自有标志检测不到）。放弃
        不退重派配额（防风暴优先，与登记处口径一致）。

        夜间静默窗顺延（code-review item 19a93cd1e240）：派发前经
        _code_review_night_window_defer 做与定时审查路径同款跨窗顺延判定
        （冷却到期落在静默窗内/窗前时直接派发，run 必遭断窗击杀，而重派
        配额登记即占额、放弃不退额，唯一一次重派机会被白白消耗）。命中即
        按「下一可派发时刻」把本 Timer 顺延重排到窗末之后——同一重派意图
        顺延，沿用原 intent 登记时已占的配额、不重复占额（登记即占额口径
        不变）；顺延到期后若因车道忙等既有守卫放弃，仍按「放弃不退额」
        既有口径收场。
        """
        # 意图种类 → 日志前缀 / 顺延重排目标（closeout 2.4：429 与 stall
        # 共享内核，仅这两点分叉；未知种类按 429 前缀兜底——防御性，登记侧
        # 只产两种）。
        label = "429 重派" if intent_kind != "stall" else "stall 重派"
        _consume_target = (
            self._consume_stall_redispatch if intent_kind == "stall"
            else self._consume_ratelimit_redispatch
        )
        # ── 分片续跑：重派前把 manifest 剃成剩余文件（evo-add-code-review-
        # ratelimit-resume 3.2）── 事故基线 code-review-1790574672：270 文件级
        # 全仓审查死于 429 时原 run 已落 4 片，既有全量重跑重烧约 14 美元。剃余
        # 口径：累计覆盖（原 run 及其重派链产物 file 字段并集）对原 manifest 求
        # 补（code_review.remaining_manifest），redispatch_of 链路由 run_code_
        # review 落盘时保留。剩余为空（原 run 已全覆盖，如 429 死于收尾段）→
        # 无需重派，记日志返回；重派配额不退（防风暴优先，与登记处口径一致——
        # 空跑重派同样占用冷却与单飞）。剃余失败回退原 manifest 全量重派（既有
        # 行为，不因续跑优化引入新的失败面）。
        try:
            from core.code_review import (
                cumulative_covered_files as _cum_covered,
                remaining_manifest as _remaining_files,
            )

            covered = _cum_covered(self.project_root, original_run_id)
            shaved_manifest = _remaining_files(list(manifest), covered)
        except Exception as e:  # noqa: BLE001 — 剃余失败回退全量重派
            self.logger.warning(
                "admin_monitor",
                f"code-review {label}剃余失败，回退原 manifest 全量重派: {e}",
            )
            shaved_manifest = list(manifest)
        if not shaved_manifest:
            # 触发即摘句柄（code-review 5e447f90226d）：早退分支同样在锁内复位
            # 句柄，否则 self._code_review_redispatch_timer 永久指向已触发的
            # Timer，后续新意图恒命中「已有待发重派 Timer」的误导性跳过路径，
            # 重派通道静默失效。此刻句柄仍指向本 Timer（其他路径改写前都先判
            # is not None），锁内复位不会误清新排程的句柄。
            with self._code_review_lock:
                self._code_review_redispatch_timer = None
            self.logger.info(
                "admin_monitor",
                f"code-review {label}跳过：原 run {original_run_id} 累计覆盖已"
                f"完整（{len(manifest)} 文件全部落账），无需重派（核销解锁由"
                f" maintenance_runs 收尾分支按覆盖完整性判定）",
            )
            return

        # 夜间静默窗顺延（code-review item 19a93cd1e240）：与定时审查路径
        # （_run_code_review_checkpoint 派发前判定）同口径——冷却到期落在静
        # 默窗内/窗前（预计在飞区间与窗相交）时直接派发，run 必遭断窗击杀
        # （2026-10-10 03:00 断窗击杀 118 分钟 run 实证），且重派配额登记即
        # 占额、放弃不退额，唯一一次重派机会被白白消耗。命中 → 按判定返回
        # 的下一可派发时刻把本 Timer 顺延重排到窗后（同一重派意图顺延，沿
        # 用原 intent 登记时已占的配额、不重复占额）。此刻句柄仍指向已触发
        # 的本 Timer（其他路径改写前都先判 is not None），锁内以新 Timer 顶
        # 替，后续新意图的「已有待发重派 Timer」守卫照常生效。
        defer = self._code_review_night_window_defer()
        if defer is not None:
            defer_note, next_ts = defer
            delay = max(0.0, next_ts - time.time())
            timer = threading.Timer(
                delay,
                _consume_target,
                args=(manifest, review_kind, window_start, scope, original_run_id),
            )
            timer.daemon = True
            with self._code_review_lock:
                self._code_review_redispatch_timer = timer
            try:
                self.logger.info(
                    "admin_monitor",
                    f"{defer_note}；{label} Timer 顺延重排到窗后"
                    f"（原 run {original_run_id}，{int(delay)}s 后）",
                )
                timer.start()
            except Exception as e:
                # 排程失败对齐 _schedule_ratelimit_redispatch 的回滚口径摘句
                # 柄；配额不退——配额早在原 intent 登记时占用，消费侧放弃不
                # 退额（防风暴优先），本次失败按既有放弃口径流失该次机会。
                with self._code_review_lock:
                    if self._code_review_redispatch_timer is timer:
                        self._code_review_redispatch_timer = None
                timer.cancel()
                self.logger.error(
                    "admin_monitor",
                    f"code-review {label}顺延重排失败: {e}（原 run "
                    f"{original_run_id}，按既有放弃不退额口径收场）",
                )
            return

        # Timer 已触发：先摘句柄（允许后续新意图再排程——上限计数仍守卫）
        with self._code_review_lock:
            self._code_review_redispatch_timer = None
            # 升级标记消费侧复查（item f56a1838b5b9）：两个排程入口的升级
            # 守卫只挡「升级后才排程」，拦不住「先排程、后零产物升级」序列
            # ——stall 车道链登记在排程时即写入原 run_id，run 终态零产物经
            # 链命中直接升级；夜间静默窗顺延还可把本 Timer 推迟数小时。升级
            # 后两通道均不再自动重派（_escalate_code_review_empty_product
            # 置位口径），到期 Timer 照常派发会多烧一次完整重派 run。命中即
            # 按既有「升级后按失败路径收场」口径放弃（配额不退，防风暴优先，
            # 与登记处口径一致；与零产物通道守卫同口径）。
            if getattr(self, "_code_review_redispatch_escalated", False):
                self.logger.warning(
                    "admin_monitor",
                    f"code-review {label}放弃：零产物升级信号已发出，两通道"
                    f"均不再自动重派（原 run {original_run_id}，按既有失败"
                    f"路径收场）",
                )
                return
            if self._code_review_in_flight:
                self.logger.warning(
                    "admin_monitor",
                    f"code-review {label}放弃：车道单飞中有在途 run"
                    f"（原 run {original_run_id}）",
                )
                return
            if self.agent_runner is not None:
                # 快照后迭代（code-review item be53fac9d762，对齐 runner 读取侧
                # 的 list(...) 快照惯例）：runner 侧并发注册/pop 改变字典大小会使
                # 直接迭代抛 RuntimeError: dictionary changed size during iteration。
                running = dict(getattr(self.agent_runner, "_running_agents", None) or {})
                if any(str(rid).startswith("code-review-") for rid in running):
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review {label}放弃：已有外部 code-review run 在跑"
                        f"（原 run {original_run_id}）",
                    )
                    return
            self._code_review_in_flight = True

        def _worker():
            try:
                # 剃余后的 manifest 续跑（evo-add-code-review-ratelimit-resume
                # 3.2）：只跑原 run 未落账的剩余文件，redispatch_of 链路保留。
                # 重派缘由透传（code-review item 7cafa69feb63）：stall 重派
                # 注记不再被缺省字面误标为 429 ratelimit（归因失真）；429
                # 车道不传参——runner 侧缺省兜底本就产出同款 "429 ratelimit"
                # 标签，且派发 kwargs 契约与改动前逐参一致（定向重试轮回归
                # 回正，frozen 测试锁定精确 kwargs）。
                stall_reason_kwargs = (
                    {"redispatch_reason": "api_round_stall"}
                    if intent_kind == "stall"
                    else {}
                )
                result = self.agent_runner.run_code_review(
                    shaved_manifest,
                    review_kind=review_kind,
                    window_start=window_start,
                    scope=scope,
                    redispatch_of=original_run_id or None,
                    **stall_reason_kwargs,
                )
                # 链登记（evo-review-empty-product-redispatch 1.1）：重派产物
                # run_id 入已重派链集合——其后若再遭硬门拦截只升级不再重派
                # （双通道互不叠加调度，与 _schedule_ratelimit_redispatch 登记
                # 原 run_id 同一口径）。惰性建集（__dict__.setdefault）。
                # run_id 为 None（兜底失败形态、无产物）不入链：str(None)
                # 的 "None" 会成链集合假成员，后续按成员遍历/落盘展示的消费
                # 方会把假成员当真实重派产物（失真台账）。
                if result.run_id:
                    with self._code_review_lock:
                        self.__dict__.setdefault(
                            "_code_review_redispatched_runs", set()
                        ).add(str(result.run_id))
                        # 链头映射（item 7c59449bc377）：重派产物 run_id →
                        # 原 run id，供 _handle_code_review_empty_product
                        # 升级分支解析链头透传（BUG-03 口径）。
                        self.__dict__.setdefault(
                            "_code_review_redispatch_origins", {}
                        )[str(result.run_id)] = str(original_run_id or "")
                else:
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review {label}重派产物 run_id 为 None，跳过链"
                        f"登记（该 run 无产物、无链可续）",
                    )
                self.logger.info(
                    "admin_monitor",
                    f"code-review {label}完成：redispatch_of={original_run_id}, "
                    f"run_id={result.run_id}, inserted={result.inserted}, "
                    # 核销两计数分列（evo-code-review-snapshot-writeoff-
                    # integrity R3，code-review item 8bdcd55a7f7e）：
                    # snapshot_closed=快照核销（非修复成果）、fixed=合回
                    # 修复核销，与共享骨架 _dispatch_code_review_checkpoint_
                    # worker 完成行字段对齐。
                    f"updated={result.updated}, "
                    f"{code_review_writeoff_counts_note(result)}, "
                    f"shards={result.shards}"
                    f"（剃余续跑 {len(shaved_manifest)}/{len(manifest)} 文件）"
                    + self._pending_writeoff_note()
                    + (f", error={result.error}" if result.error else ""),
                )
                # 重派产物再遭产物硬门拦截（evo-review-empty-product-
                # redispatch 1.1）：链已被重派 → 只升级不再重派（spec「重派仍
                # 失败升级信号」），升级标记同时封停两通道自动重派。日志前缀
                # 用 label 变量（item fe966ce60aa1：stall 通道共用本内核，
                # 硬编码「429 重派」会归因失真）；升级透传重派链头（对齐
                # BUG-03 修复口径，与零产物通道 worker 同款——按链头检索
                # 告警记录才对得上号）。
                _face = getattr(result, "fail_face", None)
                if isinstance(_face, dict):
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review {label}产物仍被产物硬门拦截：run "
                        f"{result.run_id}（variant={_face.get('variant')}，"
                        f"原 run {original_run_id}）——发升级信号并停止自动重派",
                    )
                    self._escalate_code_review_empty_product(
                        _face, original_run_id=original_run_id)
            except Exception as e:
                self.logger.error("admin_monitor", f"code-review {label}异常: {e}")
            finally:
                with self._code_review_lock:
                    self._code_review_in_flight = False

        try:
            if self._code_review_executor is not None:
                self._code_review_executor.submit(_worker)
            else:
                _worker()
        except Exception as e:
            with self._code_review_lock:
                self._code_review_in_flight = False
            self.logger.error("admin_monitor", f"code-review {label}投递失败: {e}")

    # ── 零产物止损（evo-review-empty-product-redispatch 1.1）──────────────
    def _handle_code_review_empty_product(self, *, manifest, review_kind,
                                          window_start, scope, fail_face) -> None:
        """产物硬门拦截（零有效行/产物缺失）后的限次自动重派与升级判定。

        守卫（判定+占额同在 ``_code_review_lock`` 临界区内，防检查点/重派
        回调双线程竞态；登记即占额、放弃不退额——防风暴优先，对齐 429 通道
        口径）：
        - 升级信号已发出 → 两通道均不再自动重派，只记日志（升级记录按 run
          去重已落，不重复落盘）；
        - 本 run 链已被任一通道重派（``_code_review_redispatched_runs``）→
          「重派仍零有效行」即此形态：只升级不再重派（spec「重派仍失败升级
          信号」，双通道互不叠加调度）；
        - 生命周期零产物重派配额耗尽 → 记 WARNING 按既有失败路径收场（对齐
          429 通道「已达上限」跳过口径，不升级——升级条件是「重派仍零有效
          行」）；
        - 车道单飞中有在途 run → 放弃本次重派（不占额，对齐 429 消费侧单飞
          让位口径）。
        重派以**原 manifest/参数**复调 ``run_code_review``（幂等保障既有：
        聚合读侧按 file 去重 + 提示词「不重审」纪律），完成后登记重派事件并
        按重派结果决定升级（见 ``_redispatch_code_review_empty_product``）。
        """
        run_id = str((fail_face or {}).get("run_id") or "")
        escalate = False
        with self._code_review_lock:
            # 惰性取值（getattr / __dict__.setdefault）：__new__ 测试替身未走
            # __init__ 时按「未升级 / 空链集 / 配额 0」兜底，对齐本类惰性回退
            # 惯例（getattr(self, "_run_harness", {})）。
            if getattr(self, "_code_review_redispatch_escalated", False):
                self.logger.warning(
                    "admin_monitor",
                    f"code-review 零产物重派跳过：升级信号已发出，两通道均不"
                    f"再自动重派（run {run_id}，按既有失败路径收场）",
                )
                return
            chain = self.__dict__.setdefault("_code_review_redispatched_runs", set())
            if run_id and run_id in chain:
                self.logger.warning(
                    "admin_monitor",
                    f"code-review 零产物不再重派：run {run_id} 所属链已被重派"
                    f"过（重派仍零有效行）——发升级信号并停止自动重派",
                )
                escalate = True
            elif (getattr(self, "_code_review_empty_redispatches", 0)
                    >= CODE_REVIEW_EMPTY_PRODUCT_REDISPATCH_MAX):
                self.logger.warning(
                    "admin_monitor",
                    f"code-review 零产物重派跳过：已达上限 "
                    f"{CODE_REVIEW_EMPTY_PRODUCT_REDISPATCH_MAX}"
                    f"（run {run_id}，按既有失败路径收场）",
                )
                return
            elif self._code_review_in_flight:
                self.logger.warning(
                    "admin_monitor",
                    f"code-review 零产物重派放弃：车道单飞中有在途 run"
                    f"（run {run_id}）",
                )
                return
            else:
                # 夜间静默窗顺延闸（同 _consume_code_review_redispatch 口径）：窗内重派必遭断窗击杀，不占额本轮放弃
                defer = self._code_review_night_window_defer()
                if defer is not None:
                    self.logger.info(
                        "admin_monitor",
                        f"{defer[0]}；零产物重派本轮放弃不占额（run {run_id}，"
                        f"下轮转发重评）",
                    )
                    return
                # 登记即占额 + 链登记（原 run_id 入已重派集合——重派产物仍零
                # 有效行时经此集合判定「只升级不再重派」）。
                self._code_review_empty_redispatches = (
                    getattr(self, "_code_review_empty_redispatches", 0) + 1)
                if run_id:
                    chain.add(run_id)
                # 车道单飞标志锁内置位（code-review item c577bea5448f，对齐
                # _consume_code_review_redispatch 共享内核口径）：本分支是
                # 零产物车道唯一投递路径，置位与 worker finally / 投递失败
                # 复位配对生效；不置位则 executor 排队窗口内标志 False 且
                # _running_agents 未登记，单飞双门全放行，可并发派发第二个
                # code-review run 写同一批产物。
                self._code_review_in_flight = True
        if escalate:
            # 链头解析（item 7c59449bc377，对齐共享内核与零产物 worker 两处
            # 升级调用的透传口径）：fail_face 不携带 redispatch_of，链集合
            # 混装「原 run（排程登记）」与「重派产物（worker 登记）」两类 id
            # ——产物形态经登记映射解析链头；查不到（重复转发的原 run 失败
            # 事件，run 本身即链头）按 run_id 自身兜底。
            _origin = (getattr(self, "_code_review_redispatch_origins", None)
                       or {}).get(run_id)
            self._escalate_code_review_empty_product(
                fail_face, original_run_id=_origin or run_id or None)
            return
        self.logger.info(
            "admin_monitor",
            f"code-review 零产物重派已排程：原 run {run_id}（variant="
            f"{(fail_face or {}).get('variant')}）以原 manifest 重派一次"
            f"（生命周期配额 {self._code_review_empty_redispatches}/"
            f"{CODE_REVIEW_EMPTY_PRODUCT_REDISPATCH_MAX}）",
        )
        self._redispatch_code_review_empty_product(
            manifest, review_kind, window_start, scope, run_id)

    def _redispatch_code_review_empty_product(self, manifest, review_kind,
                                              window_start, scope,
                                              original_run_id: str) -> None:
        """零产物重派执行体：以原 manifest/参数复调 ``run_code_review`` 一次。

        投递形态对齐 429 消费侧（executor 优先、同步回退保逃生门、单飞标志
        由 worker finally 复位）。完成后：重派产物 run_id 入已重派链集合、
        向重派 run jsonl 追加重派事件标注（写失败仅丢留痕）、重派产物仍被
        硬门拦截（fail_face）→ 发升级信号并停止两通道自动重派。
        """

        def _worker():
            try:
                # redispatch_of 与 429/stall 共享内核对齐（code-review item
                # 3ea3436a8ea0）：runner 侧核销覆盖完整性守卫按
                # cumulative_covered_files(root, redispatch_of) 求原 run 链并集
                # 后比对解锁；缺省则本重派 run 按链长 1 判覆盖，原 run 在产物
                # 缺失/部分分片可读形态下的部分落账不入链，与链式口径不一致。
                result = self.agent_runner.run_code_review(
                    manifest,
                    review_kind=review_kind,
                    window_start=window_start,
                    scope=scope,
                    redispatch_of=original_run_id or None,
                    # 重派缘由透传（code-review item 7cafa69feb63）：零产物
                    # 重派 run 在产物注记层不再被缺省字面误归 429 车道
                    # （与下方 empty_product_redispatch 留痕 reason 同口径）。
                    redispatch_reason="empty_product",
                )
                # 链登记守卫对齐共享内核（item 9f4ffadad537）：run_id 为
                # None（兜底失败形态、无产物）不入链——str(None) 的 "None"
                # 会成链集合假成员（失真台账）；None 形态 WARNING 留痕。
                if result.run_id:
                    with self._code_review_lock:
                        self.__dict__.setdefault(
                            "_code_review_redispatched_runs", set()
                        ).add(str(result.run_id))
                        # 链头映射（item 7c59449bc377）：重派产物 → 原 run，
                        # 供 _handle_code_review_empty_product 升级分支解析
                        # 链头透传。
                        self.__dict__.setdefault(
                            "_code_review_redispatch_origins", {}
                        )[str(result.run_id)] = str(original_run_id or "")
                    # 重派事件留痕（spec「自动重派 1 次审查 run 并记录重派
                    # 事件」）：向重派 run 自身 jsonl 追加标注，取证可见。
                    # 写失败仅丢留痕。留痕守卫收进 run_id 非空分支（item
                    # 23dc0743c0f3）：None 形态下 f"{result.run_id}.jsonl"
                    # 会经 append_run_line 的 open("a") 落成 runs/None.jsonl
                    # 垃圾产物文件，污染 runs 目录消费方。
                    try:
                        from core.agent_runner.run_files import append_run_line

                        append_run_line(
                            self.project_root / ".fenix" / "runs"
                            / f"{result.run_id}.jsonl",
                            {
                                "type": "empty_product_redispatch",
                                "run_id": result.run_id,
                                "spec": "code-review",
                                "redispatch_of": original_run_id,
                                "reason": "empty product (repo-code-review-gate)",
                            },
                        )
                    except Exception:  # noqa: BLE001 — 留痕失败不阻断重派收尾
                        pass
                else:
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review 零产物重派产物 run_id 为 None，跳过链"
                        f"登记与重派事件留痕（该 run 无产物、无 jsonl 可挂载；"
                        f"redispatch_of={original_run_id}）",
                    )
                self.logger.info(
                    "admin_monitor",
                    f"code-review 零产物重派完成：redispatch_of={original_run_id}, "
                    f"run_id={result.run_id}, inserted={result.inserted}, "
                    # 核销两计数分列与 pending-writeoff 标注（code-review item
                    # 8bdcd55a7f7e）：与共享骨架完成行字段对齐（R3 口径同
                    # _consume_code_review_redispatch 完成行）。
                    f"updated={result.updated}, "
                    f"{code_review_writeoff_counts_note(result)}, "
                    f"shards={result.shards}"
                    + self._pending_writeoff_note()
                    + (f", error={result.error}" if result.error else ""),
                )
                # 重派产物仍零有效行 → 升级信号并停止自动重派（spec「重派仍
                # 失败升级信号」）。升级记录透出重派链头（原 run id，验证修复
                # BUG-03）——告警对账按链头检索，只带重派 run id 会对不上号。
                _face = getattr(result, "fail_face", None)
                if isinstance(_face, dict):
                    self.logger.warning(
                        "admin_monitor",
                        f"code-review 零产物重派仍被硬门拦截：run "
                        f"{result.run_id}（variant={_face.get('variant')}，"
                        f"原 run {original_run_id}）——发升级信号并停止自动重派",
                    )
                    self._escalate_code_review_empty_product(
                        _face, original_run_id=original_run_id)
            except Exception as e:
                self.logger.error("admin_monitor", f"code-review 零产物重派异常: {e}")
            finally:
                with self._code_review_lock:
                    self._code_review_in_flight = False

        try:
            if self._code_review_executor is not None:
                self._code_review_executor.submit(_worker)
            else:
                _worker()
        except Exception as e:
            with self._code_review_lock:
                self._code_review_in_flight = False
            self.logger.error("admin_monitor", f"code-review 零产物重派投递失败: {e}")

    def _escalate_code_review_empty_product(self, fail_face: dict,
                                            original_run_id: str | None = None
                                            ) -> None:
        """零产物升级信号（evo-review-empty-product-redispatch 1.1）。

        经既有 admin 升级记录通道（admin-dispatch-failure-escalation D1/D2
        先例，``.fenix/admin_alerts.json``——同 ``_check_code_review_stall``
        的 ``append_if_absent`` 去重形态）：kind=ESCALATION、signal_type=
        ``code_review_empty_product``、按 run 去重（单 run 至多一条）。文案与
        evidence 携带失败面摘要（run id、manifest 计数、变体、工具面预检）。

        ``original_run_id``（验证修复 BUG-03，重派链头透出）：零产物通道由
        重派 worker 升级时传重派链头（原 run）id——升级记录 MUST 同时点名
        原 run 与重派 run（spec「升级信号携带 run id」的消费侧对账按链头
        run id 检索记录，只带重派 run id 会使告警与触发链对不上号）。
        调用即置升级标记（``_code_review_redispatch_escalated``）——两通道
        此后均不再自动重派（design 双通道配额约束第三条）；标记置位不受
        去重命中影响（记录已在位同样意味着升级已发生）。
        """
        fail_face = fail_face or {}
        run_id = str(fail_face.get("run_id") or "unknown")
        manifest_count = fail_face.get("manifest_count")
        variant = fail_face.get("variant")
        dedup_key = f"code-review-empty-product-{run_id}"
        tf = fail_face.get("toolface")
        # 重派链头标注（BUG-03）：升级文案与 evidence 同时携带原 run 与重派
        # run id，供按链头检索告警记录（验证场景按首派 run id 匹配）。
        _chain_note = ""
        _chain_evidence = ""
        if original_run_id and original_run_id != run_id:
            _chain_note = f"（重派链：原 run {original_run_id} → 重派 run {run_id}）"
            _chain_evidence = f", redispatch_of={original_run_id}"

        def _inflight(rec: dict) -> bool:
            return (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type") == "code_review_empty_product"
                and rec.get("dedup_key") == dedup_key
            )

        rec = self.store.append_if_absent(
            {
                "kind": ESCALATION,
                "signal_type": "code_review_empty_product",
                "dedup_key": dedup_key,
                "spec": None,
                "severity": "major",
                "description": (
                    f"code-review 零产物止损升级：run {run_id} 产物硬门拦截"
                    f"（variant={variant}，manifest {manifest_count} 文件），"
                    f"重派链仍零有效行{_chain_note}——自动重派已停止，须人工"
                    f"核查审查 run 转录定位根因（.fenix/runs/{run_id}.jsonl 与 "
                    f".fenix/code-review/ 产物目录）"
                ),
                "evidence": (
                    f"fail_face: run_id={run_id}, manifest_count={manifest_count}, "
                    f"variant={variant}, "
                    f"sources_present={fail_face.get('sources_present')}, "
                    f"shards={fail_face.get('shards')}, "
                    f"unreadable={fail_face.get('unreadable')}"
                    f"{_chain_evidence}"
                    + (f", toolface={tf.get('probe')}" if isinstance(tf, dict) else "")
                ),
                "action_taken": "零产物自动重派预算已耗尽（限次 1，生命周期合计），升级人工",
                "recommended_action": (
                    "人工核查该 run 的 agent 转录：先看 toolface 预检字段区分"
                    "「装配面真缺工具」与「agent 误判工具缺失」（对照 "
                    "agents/code-review.md 自救指引是否生效），再决定是否手动"
                    "重派审查"
                ),
            },
            _inflight,
        )
        with self._code_review_lock:
            self._code_review_redispatch_escalated = True
        if rec is not None:
            self.logger.info(
                "admin_monitor",
                f"code-review 零产物升级信号已落：run_id={run_id}, "
                f"variant={variant}（去重键 {dedup_key}；两通道自动重派自"
                f"此刻起停用）",
            )

    def _check_code_review_stall(self) -> None:
        """code-review 事中零进度停滞告警（add-code-review-sharded-out 3.1/D4）。

        检测逻辑在 ``core.code_review.check_progress_stall``（复用
        ``read_progress`` 聚合口径 + manifest ``requested_at`` 算已运行时长；
        run 终态 running=false 短路）。本方法只负责落告警：经 AdminStore
        ``append_if_absent``（单次排他锁内查重+追加，对齐 UI 信号写入同款
        防 check-then-act 竞态）以 ``code-review-stall-<run_id>`` 为去重键——
        单 run 至多一条。kind=ESCALATION（人工告警，未处理时 Dashboard 横幅
        展示），文案含 run_id / 已运行分钟 / 聚合 done=0 事实与「疑似子代理
        等待收工模式」归因提示，供人工直接判断是否取消该 run。
        """
        from core.code_review import check_progress_stall

        hit = check_progress_stall(self.project_root, now_local())  # SPEC-B 批③收拢
        if hit is None:
            return
        run_id = str(hit.get("run_id") or "")
        minutes = int(hit.get("minutes") or 0)
        if not run_id:
            return
        dedup_key = f"code-review-stall-{run_id}"

        def _inflight(rec: dict) -> bool:
            return (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type") == "code_review_stall"
                and rec.get("dedup_key") == dedup_key
            )

        rec = self.store.append_if_absent(
            {
                "kind": ESCALATION,
                "signal_type": "code_review_stall",
                "dedup_key": dedup_key,
                "spec": None,
                "severity": "major",
                "description": (
                    f"code-review 审查零进度：run {run_id} 已运行 {minutes} 分钟，"
                    f"主产物与分片聚合 done=0（零文件落盘），疑似「async 子代理"
                    f"等待收工模式」——非交互模式下 turn 结束即进程退出，"
                    f"异步批次结果永不回收"
                ),
                "evidence": (
                    f"check_progress_stall: run_id={run_id}, minutes={minutes}, "
                    f"done=0（聚合主产物与分片）"
                ),
                "action_taken": f"AdminMonitor 周期节拍检测（去重键 {dedup_key}，单 run 至多一条）",
                "recommended_action": (
                    "人工判断是否取消该 run：可在项目页「代码审查」分面对照 "
                    "manifest 与已落盘分片；取消后重派前建议复核 agents/code-review.md "
                    "的分片直写纪律是否生效"
                ),
            },
            _inflight,
        )
        if rec is not None:
            self.logger.info(
                "admin_monitor",
                f"code-review 停滞告警已落：run_id={run_id}, minutes={minutes}"
                f"（去重键 {dedup_key}）",
            )

    def _lane_stall_warn_minutes(self) -> int:
        """车道停滞日累计告警阈值（分钟）：``admin.lane_stall_warn_minutes``。

        缺省各车道统一 30；**0 = 关闭**（不评估不发信号）；负值/非法/bool
        回退 30——巡检路径 MUST NOT 因配置脏值中断。解析委托
        ``config.normalize_lane_stall_warn_minutes`` 单一实现，与 self_review
        车道日汇总面真正同源（code-review item 6ee505211050 前为逐字双份
        拷贝）。注意容错口径是 int() 强转（``"45"``→45、``30.5``→30），与
        ``_review_stall_minutes`` 的限真 int 类型口径**不同款**（历史文案
        「同款容错口径」与实现不符，以实现为准）。
        """
        from .config import normalize_lane_stall_warn_minutes  # noqa: PLC0415

        default = 30
        return normalize_lane_stall_warn_minutes(
            self._get_config("admin.lane_stall_warn_minutes", default)
        )

    def _accrue_lane_stall_daily(self, row: dict, path: Path, now: float) -> bool:
        """终态 run_metrics 行入账车道×日累计计数器（3.1）。

        终态行已落即入账（升级线内外、success 豁免与否均计——车道日累计是
        过程指标，独立于单 run 升级信号面；success run 的停滞正是提案语境
        「停滞全被编排层吸收」的墙钟税主体）。入账字段：``agent_type``（缺
        落 unknown）、``latency_stall_total_seconds``（缺新键的存量行按 0 计，
        3.2 向后兼容不回填历史）、``latency_max``（组内最大单次）。

        当日过滤：产物 mtime 近似收尾时刻（终态行落账后仅意图标注行追加，
        漂移有界）——非今日收尾的产物不计今日（重启重建窗口内的跨日陈旧
        产物不回灌，run_metrics 转录行自身无时间戳，mtime 是唯一近端锚）。

        返回是否已处理：True = 已入账或确定性不计（跨日产物，重试无意义）；
        False = 读取瞬时失败（下一轮重试）——调用方仅在本返回 True 时登记
        ``_lane_stall_accrued`` 去重集，否则「下一轮重试」承诺会因 run_id
        已在集内而失效（失败即永久零入账，code-review item 1d3a25ef7239）。
        """
        lane = str(row.get("agent_type") or "").strip() or "unknown"
        total = row.get("latency_stall_total_seconds")
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            total = 0.0
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return False
        # 日桶收拢 timelib.from_epoch（UTC 日桶，对齐「存储与计算层一律
        # aware UTC」分层约定；积账/评估两侧同源派生，lane+date 指纹内部一致）。
        day = from_epoch(mtime).date()
        today = from_epoch(now).date()
        if day != today:
            return True
        g = self._lane_stall_daily.setdefault(
            (lane, day), {"total_seconds": 0.0, "runs": 0, "max_seconds": None})
        g["total_seconds"] += float(total)
        if float(total) > 0:
            g["runs"] += 1
        mx = row.get("latency_max")
        if isinstance(mx, (int, float)) and not isinstance(mx, bool):
            if g["max_seconds"] is None or mx > g["max_seconds"]:
                g["max_seconds"] = float(mx)
        return True

    @staticmethod
    def _fold_recon_basis(basis: dict, row: dict, day) -> None:
        """把一份终态 run_metrics 行折入本轮对账基准（1.2）。

        口径与 ``_accrue_lane_stall_daily`` 入账面逐项同源：车道取
        ``agent_type`` 缺落 unknown、``latency_stall_total_seconds`` 缺键按
        0（存量行兼容）、success 终态行照计（入账面既有约定「success 豁免
        与否都要计」）——基准侧豁免 success 会制造系统性假差额。
        对账侧（``_reconcile_lane_stall_daily``）只按基准差额补发信号、
        不改写 ``_lane_stall_accrued`` 入账去重集：漏计 run 由下一轮入账
        重试补上、差额随之收敛，本处改写会同入账重试竞态出「基准已计、
        重试又计」的双计（item abfd675263ad：摘除旧注释声称的 stems 登记
        机制——该机制从未实现，实际防双计即上述口径）。
        """
        lane = str(row.get("agent_type") or "").strip() or "unknown"
        total = row.get("latency_stall_total_seconds")
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            total = 0.0
        g = basis.setdefault(
            (lane, day),
            {"total_seconds": 0.0, "runs": 0, "max_seconds": None})
        g["total_seconds"] += float(total)
        if float(total) > 0:
            g["runs"] += 1
        mx = row.get("latency_max")
        if isinstance(mx, (int, float)) and not isinstance(mx, bool):
            if g["max_seconds"] is None or mx > g["max_seconds"]:
                g["max_seconds"] = float(mx)

    def _reconcile_lane_stall_daily(self, basis: dict, today, warn_min: int) -> None:
        """对账自证（evo-stall-signal-archive-scan-reconciliation 1.2，每巡检轮）。

        以本轮扫描折算的终态 run_metrics 停滞行合计（含当日 archive 内终
        态 run）为基准，对账内存累计器 ``_lane_stall_daily``：差额（基准
        −累计器）超 60 秒（单条记账线 ``LATENCY_STALL_SECONDS``）即补发
        lane_stall_daily_budget 信号留痕——补发走既有信号落账通道（同
        kind、同 ``_fp=lane-stall-daily:<lane>:<date>`` 持久键，merge 不产
        第二条记录），evidence 注明对账来源。不依赖漏报根因裁定，对扫描
        面竞态/入账瞬时失败等任意漏计形态确定性兜底。

        累计器与入账去重集不在本处改写：漏计 run 未入 ``_lane_stall_
        accrued`` 时下一轮入账重试照常补上，差额随之收敛——本处改写会与
        入账重试竞态出「基准已计、重试又计」的双计；补发信号经 merge 持
        久键去重，差额持续轮仅刷 last_seen 不重复产记录。
        """
        from core.agent_runner.latency import LATENCY_STALL_SECONDS

        for (lane, day), bg in sorted(basis.items()):
            if day != today:
                continue  # 仅对账当日桶（非今日行折算时已排除，防御保留）
            mem = self._lane_stall_daily.get((lane, day)) or {}
            diff = float(bg.get("total_seconds") or 0.0) - float(
                mem.get("total_seconds") or 0.0)
            if diff <= LATENCY_STALL_SECONDS:
                continue
            record, is_new = self._emit_lane_stall_daily_signal(
                lane, day, bg, warn_min,
                source_note=(
                    f"对账补发: 档案合计−累计器差额{diff:.0f}s 超 "
                    f"{LATENCY_STALL_SECONDS:.0f}s 记账线，来源"
                    f"evo-stall-signal-archive-scan-reconciliation"))
            # 仅新建记录时记日志（merge 命中仅刷 last_seen，不逐轮刷屏）；
            # 拒写（record=None）不登记任何记忆，下一轮差额仍在时重试。
            if record is not None and is_new:
                self.logger.info(
                    "admin_monitor",
                    f"lane_stall_daily_budget 对账补发：lane={lane}, "
                    f"date={day.isoformat()}, 档案合计−累计器差额="
                    f"{diff:.0f}s（超 {LATENCY_STALL_SECONDS:.0f}s 记账线，"
                    f"evidence 注明对账来源）",
                )

    def _evaluate_lane_stall_daily_signals(
        self, recon_basis: "dict | None" = None
    ) -> None:
        """车道×日累计超阈值评估（3.1，每轮巡检尾调用）。

        逐 (lane, today) 判 ``total_seconds > warn_minutes × 60``：命中发
        info 级 ``lane_stall_daily_budget`` 信号（provider 拥塞提示）。去重
        双层：本进程记忆集防同日重复 merge（省无谓刷盘）；跨重启由持久
        指纹位兜住——信号 ``_fp = lane+date``（不含累计秒数，避免文案数值
        变化被判「状态变化」拆出第二条记录）进 spec=null 的 daemon 指纹
        （``_signal_status_hash``），merge_signal 同日复触发仅刷 last_seen。
        跨日条目顺带清理（date 键过期即弃，防长驻 daemon 无界增长）。

        ``recon_basis`` 非空时先做对账自证（evo-stall-signal-archive-scan-
        reconciliation 1.2，见 ``_reconcile_lane_stall_daily``）——补发记
        录落定后常规评估经 merge 持久键/fired 集不重复产记录。
        """
        warn_min = self._lane_stall_warn_minutes()
        if warn_min <= 0:
            return  # 0 = 关闭（对账补发同关——信号面关闭时不产任何记录）
        today = from_epoch(time.time()).date()
        if recon_basis:
            # 对账自证先于常规阈值评估（1.2）；异常不阻断常规评估。
            try:
                self._reconcile_lane_stall_daily(recon_basis, today, warn_min)
            except Exception as e:  # noqa: BLE001 — 对账面异常不阻断常规评估
                self.logger.warning(
                    "admin_monitor",
                    f"车道停滞对账自证异常（跳过本轮）: "
                    f"{type(e).__name__}: {e}",
                )
        threshold_seconds = warn_min * 60
        for (lane, day), g in list(self._lane_stall_daily.items()):
            if day != today:
                self._lane_stall_daily.pop((lane, day), None)
                continue
            if float(g.get("total_seconds") or 0.0) <= threshold_seconds:
                continue
            if (lane, day) in self._lane_stall_signal_fired:
                continue
            # 先落盘后登记（item c17dc9564121，对齐姊妹路径
            # _mark_api_stall_metrics_seen「标记必须晚于本文件全部读取/评估
            # 事实落定处」的次序约定）：merge_signal 拒写（record=None）或
            # 写盘抛错时 fired 集不登记，当日剩余每轮巡检重试重发；跨轮重复
            # 由 merge_signal 持久 _fp 去重兜住，fired 集只是省刷盘优化。
            record, _ = self._emit_lane_stall_daily_signal(lane, day, g, warn_min)
            if record is not None:
                self._lane_stall_signal_fired.add((lane, day))

    def _emit_lane_stall_daily_signal(
        self, lane: str, day, g: dict, warn_min: int,
        source_note: str = "",
    ) -> "tuple[dict | None, bool]":
        """落一条车道×日停滞累计超阈值 info 信号（3.1），返回（合并后记录，
        是否新建）。

        ``_fp = lane-stall-daily:<lane>:<date>``（稳定指纹，不含累计秒数）
        走 ``_signal_status_hash`` 的 spec=null daemon 指纹位，经
        ``merge_signal`` 持久键合并——daemon 重启后同日复触发仅刷 last_seen
        不新增记录；跨日 date 变化指纹自然过期（新一天新指纹）。
        ``source_note`` 非空时追加进 description 与 evidence（对账补发侧
        注明来源用，1.2）；不影响 ``_fp`` 派生的 status_hash，不会把同
        lane+date 记录拆成两条。
        返回值供调用方判定「已落盘」：record=None（merge_signal 拒写）或
        写盘抛异常时调用方不得登记 fired 记忆集，保住下一轮重试语义
        （item c17dc9564121）；is_new 供对账补发侧降噪（merge 命中不重复
        记日志）。
        """
        total = float(g.get("total_seconds") or 0.0)
        runs = int(g.get("runs") or 0)
        mx = g.get("max_seconds")
        mx_txt = f"{float(mx):.0f}s" if isinstance(mx, (int, float)) else "-"
        entry = {
            "kind": SIGNAL,
            "signal_type": "lane_stall_daily_budget",
            "spec": None,
            "severity": "info",
            "description": (
                f"车道 API 停滞日累计超阈值：lane={lane} 当日累计 "
                f"{total:.0f}s 超阈值 {warn_min} 分钟（runs={runs}，"
                f"max={mx_txt}）——上游 provider 拥塞候选（单次往返长尾把"
                f"判定收敛拉长），停滞已被编排层吸收、属墙钟税非报废"
                + (f"（{source_note}）" if source_note else "")
            ),
            # 「项目名=」字段为留痕观测信息——lane_stall_daily_budget 是
            # 纯沉淀信号：未收录 STORED_SIGNAL_TYPES /
            # SPEC_LESS_STORED_SIGNAL_TYPES，不经摄取循环唤起（item
            # a7d83a62f89d 纠正旧注释「供 SPEC_LESS 摄取循环解析」的复制
            # 失真；api_round_stall_escalated 的同款注释成立因其已收录）。
            "evidence": (
                f"项目名={self.project_root.name}; "
                f"lane={lane}; date={day.isoformat()}; "
                f"stall_total_seconds={total:.1f}; runs={runs}; "
                f"max_seconds={mx}; threshold_minutes={warn_min}"
                + (f"; {source_note}" if source_note else "")
            ),
            "action_taken": (
                "AdminMonitor 周期节拍检测（车道×日累计面，"
                "去重键 lane+date，每车道每日至多一条；0=关闭可经 "
                "admin.lane_stall_warn_minutes 配置）"
            ),
            "recommended_action": (
                "观察即可：停滞已被编排层吸收（run 不报废）；若多车道同日"
                "持续超阈，考虑更换 provider 或在上游网关侧分流"
            ),
            "escalated": False,
            "_fp": f"lane-stall-daily:{lane}:{day.isoformat()}",
        }
        status_hash = self._signal_status_hash(entry)
        record, is_new = self.store.merge_signal(entry, status_hash)
        if record is not None and is_new:
            self.logger.info(
                "admin_monitor",
                f"lane_stall_daily_budget 信号已落：lane={lane}, "
                f"date={day.isoformat()}, total={total:.0f}s"
                f"（去重键 lane+date，每车道每日至多一条）",
            )
        return record, is_new

    def _evaluate_run_stall_budget_signal(
        self, run_id: str, path: Path, row: dict,
    ) -> None:
        """单 run 累计停滞越线 warning 信号判读与落盘（evo-add-run-stall-
        budget-warning 1.1）。

        判据（终态 run_metrics 行 ``latency_stall_total_seconds``）：
        绝对值档——累计停滞 > ``RUN_STALL_BUDGET_TOTAL_SECONDS``（300s）；
        占比档——停滞占 run 墙钟 > ``RUN_STALL_BUDGET_WALL_RATIO``（50%）。
        终态时长双源（evo-add-api-stall-blindzone-closeout-signal 1.3）：
        优先消费终态行 ``duration_s`` 键（真实终态行恒带——runner 轮询起点
        started_at 起算的收尾时刻差；注意与 run 状态记录侧的
        ``duration_seconds`` 字段不同面，勿混用）；存量行缺键回退既有
        ``_estimate_run_wallclock_seconds`` 首行/终态行时戳差估算（1.1 口径
        不变）。两源均不可得或墙钟 ≤0 时占比档跳过，仅按绝对值档判。
        命中判定经 ``run_stall_blindzone_verdict`` 单源纯函数（latency.py
        1.1），消费方不复写判据。任一档命中即落一条
        ``run_stall_budget_warning`` 信号，payload（evidence）含 run 名、
        累计停滞秒数、占墙钟比、终态时长来源标注与停滞轮清单
        （stall_details 各项「轮次:时长」，超 20 轮截断留轮数注记）。
        signal_type 已登记 SIGNAL_SEVERITY（warning，不进人工队列）与
        SIGNAL_RECOMMENDATION（可见性定位处置指引）。

        **success 终态不豁免本档**（design）：累计档是过程性浪费面，success
        run 同样消耗墙钟；既有单轮 >300s 档的「非 success 才升级」豁免是该
        档（事故面）语义，不外溢到本档。

        severity="warning" 不在 HUMAN_SEVERITIES（core/admin_store.py 仅
        critical/major 进人工队列）内——warning 属留痕告警、不唤起人工待
        处理队列，符合本档定位（亦未收录 STORED_SIGNAL_TYPES，不经摄取循
        环唤起，与 lane_stall_daily_budget 同款纯沉淀语义）。

        幂等与先落盘后登记（对齐 _mark_api_stall_metrics_seen 次序约定，
        item c17dc9564121）：零停滞 run（stall_total ≤ 0）双档必然未命中，
        零额外 IO 判负登记；其余判读需墙钟估算（首尾读），OSError 本轮跳过
        **不标记**（下轮重试）；正例 merge_signal 拒写（record=None）或写盘
        抛错时**不登记** ``_run_stall_budget_seen``，当日剩余每轮巡检重试
        重发；跨轮重复由 merge_signal 持久键去重兜住（status_hash 以 base
        run_id 进 hash 位——单 run 至多一条，同 run 复检仅刷 last_seen；
        不同 run 各自成条）。既有升级档 seen 语义不变（本档独立判读）。
        """
        stall_total = row.get("latency_stall_total_seconds")
        if (not isinstance(stall_total, (int, float))
                or isinstance(stall_total, bool)):
            stall_total = 0.0  # 缺键/脏形态按 0 计（读侧既有口径）
        if stall_total <= 0:
            # 零停滞 run：双档均必然未命中，零额外 IO 判负（终态行已判，
            # 后续扫描零 IO 跳过）。
            self._run_stall_budget_seen.add(run_id)
            return
        # 终态时长双源（evo-add-api-stall-blindzone-closeout-signal 1.3）：
        # 优先消费终态 run_metrics 行 ``duration_s`` 键（零额外 IO——真实
        # 终态行恒带该键，runner 轮询起点 started_at 起算的收尾时刻差）；
        # 存量行缺键/脏形态回退既有首行/终态行时戳差估算
        # （_estimate_run_wallclock_seconds，evo-add-run-stall-budget-
        # warning 1.1 口径不变）。两源均不可得时 verdict 占比档整体跳过、
        # 仅按绝对值档判（design 约定）。
        duration = row.get("duration_s")
        duration_source = "run_metrics.duration_s"
        if (not isinstance(duration, (int, float))
                or isinstance(duration, bool) or duration <= 0):
            duration_source = "timestamp_estimate"
            # OSError（并发删除/归档窗口）不做降级、原样向上抛出（code-review
            # item 7f6cab16d80d：try/except 后原样 raise 与不写 try 语义完全
            # 相同，去除无效包装只留意图注释）——调用方
            # _check_api_round_stall_escalated 按逐候选 except OSError
            # continue 处置：本轮跳过且不标记（下轮重试），不中断当轮剩余
            # 扫描。
            duration = _estimate_run_wallclock_seconds(path)
        # 停滞轮时长列表（行内 stall_details 各项 duration_s）与命中判定
        # 单源委托 latency.py 收尾盲区判定纯函数（1.1）——消费方禁止复写
        # 判据（防双处漂移）；判定阈值即上方 RUN_STALL_BUDGET_* 两线。
        from core.agent_runner.latency import run_stall_blindzone_verdict

        verdict = run_stall_blindzone_verdict(stall_total, duration, [
            _sd.get("duration_s")
            for _sd in (row.get("stall_details") or [])
            if isinstance(_sd, dict)
        ])
        ratio = verdict["ratio"]
        if not verdict["hit"]:
            # 负例：双档均未命中，判后登记（终态行已判，重复扫描零 IO）。
            self._run_stall_budget_seen.add(run_id)
            return
        base_run_id = _api_stall_base_run_id(str(row.get("run_id") or run_id))
        # dedup 键：spec=null 以 base run_id 进 hash 位（与升级档同款键形态
        # 的独立命名空间）——同 run 复检 merge 刷 last_seen，不新增记录（单
        # run 至多一条）；不同 run 各自成条。
        status_hash = hashlib.sha1(
            f"run-stall-budget:{base_run_id}".encode("utf-8", "replace")
        ).hexdigest()
        agent_type = str(row.get("agent_type") or "")
        ratio_txt = f"{ratio * 100:.1f}%" if ratio is not None else "-"
        wall_txt = f"{duration:.0f}s" if (duration or 0) > 0 else "-"
        # 停滞轮清单（evo-add-api-stall-blindzone-closeout-signal 1.3，
        # spec 规则 1：payload 含停滞轮清单）——stall_details 各项
        # 「轮次:时长」紧凑列表，evidence 承载；超 20 轮截断留轮数注记
        # （盲区形态 run 停滞轮数可多，evidence 不因超长膨胀）。
        _stall_rounds_items = []
        for _sd in (row.get("stall_details") or []):
            if not isinstance(_sd, dict):
                continue
            _du = _sd.get("duration_s")
            if isinstance(_du, (int, float)) and not isinstance(_du, bool):
                _stall_rounds_items.append(
                    f"{_sd.get('round')}:{float(_du):.1f}s")
        if _stall_rounds_items:
            _stall_rounds_evidence = "|".join(_stall_rounds_items[:20])
            if len(_stall_rounds_items) > 20:
                _stall_rounds_evidence += f"（共 {len(_stall_rounds_items)} 轮）"
        else:
            _stall_rounds_evidence = "-"
        description = (
            f"单 run API 停滞累计越线：run {run_id} 累计停滞 "
            f"{float(stall_total):.0f}s 越线（占墙钟 {ratio_txt}，"
            f"墙钟≈{wall_txt}；agent_type={agent_type or 'unknown'}，"
            f"rounds={row.get('latency_rounds')}，"
            f"stalls={row.get('latency_stalls')}）——单轮均未触单轮升级线"
            f"（或 success 终态）不影响本档：累计档是过程性浪费面"
        )
        record, is_new = self.store.merge_signal(
            {
                "kind": SIGNAL,
                "signal_type": "run_stall_budget_warning",
                "spec": None,
                "severity": "warning",
                "description": description,
                # 「项目名=」字段为留痕观测信息（对齐
                # lane_stall_daily_budget 注释口径——本类型同样是纯沉淀
                # 信号，不经摄取循环唤起；severity 映射与处置指引见
                # SIGNAL_SEVERITY / SIGNAL_RECOMMENDATION 既有登记表）。
                "evidence": (
                    f"项目名={self.project_root.name}; "
                    f"run jsonl 终态 run_metrics 行: run_id={run_id}, "
                    f"latency_stall_total_seconds={stall_total}, "
                    f"wallclock_seconds={duration}, "
                    f"duration_source={duration_source}, "
                    f"stall_wall_ratio={ratio}, "
                    f"stall_rounds_count={verdict['stall_rounds']}, "
                    f"stall_rounds={_stall_rounds_evidence}, "
                    f"latency_max={row.get('latency_max')}, "
                    f"threshold: stall_total>"
                    f"{RUN_STALL_BUDGET_TOTAL_SECONDS:.0f}s 或 "
                    f"占墙钟>{RUN_STALL_BUDGET_WALL_RATIO * 100:.0f}%"
                ),
                "action_taken": (
                    "AdminMonitor 周期节拍检测（收尾后检测面·单 run 累计档，"
                    f"去重键 base_run_id={base_run_id}，单 run 至多一条；"
                    "success 终态不豁免本档）"
                ),
                "recommended_action": (
                    "观察即可：大上下文 run 长尾往返的墙钟税留痕（不涉报废"
                    "与重派）；若同 provider 持续高频越线，考虑更换 provider "
                    "或在上游网关侧分流，另行评估批次拆分策略"
                ),
                "escalated": False,
            },
            status_hash,
        )
        if record is not None:
            # 先落盘后登记（item c17dc9564121）：拒写/抛错不登记，保住下一
            # 轮重试语义；跨轮重复由持久键去重兜住，seen 集只是省刷盘优化。
            self._run_stall_budget_seen.add(run_id)
            if is_new:
                self.logger.info(
                    "admin_monitor",
                    f"run_stall_budget_warning 信号已落：run_id={run_id}, "
                    f"stall_total={float(stall_total):.0f}s, "
                    f"wall_ratio={ratio_txt}"
                    f"（去重键 base_run_id={base_run_id}）",
                )

    def _emit_review_429_storm_alert(self, result) -> None:
        """审查 run 429 风暴标记的告警消费侧（evo-code-review-subagent-429-throttle 2.2）。

        终态 result 携带 ``review_429_storm=True``（run 主体按 429 止损契约
        转主循环自审、完成统计行末携带标记，runner 收尾解析回填，见
        maintenance_runs._parse_review_429_storm_marker）时落一条 admin
        告警：经 merge_signal 以 spec=null + run_id 指纹（``_fp`` 进 daemon
        指纹位）持久键去重——同 run 复检/重复终态仅刷 last_seen 不新增
        记录，恰好一条；不同 run 各自成条。

        互斥面（design 决策 5）：run 被打杀（not run_ok）走既有 run 级
        ratelimit_redispatch 终局重派，风暴标记无从产生；此处再以
        ``result.success`` 复核兜底（防御失败路径异常携带标记的形态），
        「not run_ok → 零风暴告警」由「天然互斥 + 显式复核」双层保证。
        """
        if not getattr(result, "success", False):
            return
        if not getattr(result, "review_429_storm", False):
            return
        run_id = str(getattr(result, "run_id", "") or "unknown")
        failed_shards = getattr(result, "failed_shards", 0)
        if not isinstance(failed_shards, int) or isinstance(failed_shards, bool):
            failed_shards = 0
        entry = {
            "kind": SIGNAL,
            "signal_type": "review_429_storm",
            # 周期审查 run 无 spec 归属：spec=null 走 daemon 指纹位（对齐
            # lane_stall_daily_budget / api_round_stall_escalated 先例），
            # 纯告警沉淀、不经 _handle_signal 派发 Administrator。
            "spec": None,
            "severity": "major",
            "description": (
                f"审查子代理 429 风暴止损：run {run_id} 有 {failed_shards} 个"
                f"审查子代理因账户级 429 限流死亡（连续秒死触发止损线），"
                f"run 主体已按派发契约停止派发、转主循环自行逐文件审查兜底"
                f"（run 正常收场）——共享账户容量已承压"
            ),
            "evidence": (
                f"项目名={self.project_root.name}; run_id={run_id}; "
                f"review_429_storm=true; failed_shards={failed_shards}; "
                f"reported_at={_utcnow_iso()}; "
                f"timeline=连续3个以上子代理派发后60秒内因429/1302死亡"
                f"→串行降档+60s/120s/240s指数退避重派无效→止损转主循环自审"
                f"→完成统计行携带标记（本条为终态消费时刻）"
            ),
            "action_taken": (
                "AdminMonitor 终态消费（code-review run 完成统计行 "
                "review_429_storm 标记；merge_signal 去重键 run_id，"
                "同 run 恰好一条）"
            ),
            # 建议文案含 SPEC 要求的固定句（验收口径）：指向跨项目错峰。
            "recommended_action": (
                "检查同账户并发：注意多项目全仓审查窗口重叠，建议错峰排程；"
                "必要时核对各项目 verify.repo_code_review_concurrency 与 "
                "provider 限额配置"
            ),
            "escalated": False,
            "_fp": f"review-429-storm:{run_id}",
        }
        status_hash = self._signal_status_hash(entry)
        record, is_new = self.store.merge_signal(entry, status_hash)
        if record is not None and is_new:
            self.logger.info(
                "admin_monitor",
                f"review_429_storm 告警已落：run={run_id}, "
                f"failed_shards={failed_shards}（去重键 run_id，同 run 恰好一条）",
            )

    def _mark_api_stall_metrics_seen(self, run_id: str) -> None:
        """api stall 扫描记忆集登记（容量封顶，code-review item f656edf637ef）。

        比照 DAEMON_ERROR_FP_MEMORY_LIMIT 姊妹 memo 惯例（_daemon_fp_escalated_at、
        _family_intake_mutex_skip_memo 同款封顶）：本集合只防重复扫描，run 文件
        被保留规则清理归档后条目没有独立淘汰时机，长驻 daemon 下单调增长；set
        无序、防重语义只需近窗口，超限整体清空即可（被清 run 最多重扫一轮，
        信号侧 merge_signal 按 run 去重，不产生重复告警）。累计入账面与本
        集合分离：_lane_stall_accrued 独立按 run_id 去重（item
        ea96c029c489），整体清空只影响信号重评、不重放车道×日累计入账。
        """
        if len(self._api_stall_metrics_seen) > DAEMON_ERROR_FP_MEMORY_LIMIT:
            self._api_stall_metrics_seen.clear()
        self._api_stall_metrics_seen.add(run_id)

    def _check_api_round_stall_escalated(self) -> None:
        """api_round_stall 升级信号检测面（evo-add-api-stall-disposition-closeout 2.1）。

        镜像 ``_check_code_review_stall`` 的节拍模式（复用巡检节拍，不新增
        线程/定时器）；**收尾后检测**——「延迟数据不触发独立人工告警」铁律
        约束的 runner 运行中路径不变，本方法只读终态产物，不新增运行中打断。
        检测数据源：run jsonl 终态 ``run_metrics`` 行的 ``latency_max``
        （``_run_agent`` 收尾写入真实值）；升级判据
        ``latency_max > STALL_ROUND_ESCALATE_SECONDS``（与 classify_round_stall
        分级线单源，core/agent_runner/latency.py）。命中经
        ``merge_signal`` 写 ``api_round_stall_escalated``：周期评审 run 无
        spec 归属，dedup 键对 spec=null 以 base run_id 进 hash 位（admin_store
        merge_signal 的 (spec, signal_type, status_hash) 键形态）——单 run
        （含全部 attempt/原地重试产物）至多一条，同 run 复检仅刷 last_seen。
        dsh 投影 0 样本行 latency_max=None 天然不触发（属 86de1c7071b6 管辖，
        勿混入本判据）。success 终态豁免（验收 4「曾停滞但正常完成」：无信号、
        无重试意图）：latency_max 超线后复读 run jsonl 终态 ``result`` 事件
        （``_read_terminal_result_event``），成功终态（判据镜像 runner 伪装
        成功校验，``_result_event_is_success``）不落信号——停滞过程指标只在
        run 非正常收场时才升级人工面；无 result 事件（崩溃/强杀）不豁免。

        扫描面双源（evo-stall-signal-archive-scan-reconciliation 1.1）：
        顶层 ∪ archive/——终态 run 被 runs 保留清理（约 5 分钟一拍）移入
        归档后仍可被后续巡检轮入账/补报，消除「终态落盘→归档窗口窄于巡
        检节拍」的漏报（历史 4 组落账最险仅早归档 4 秒、2026-11-25 窗两例
        窗口内无巡检轮即漏）。归档源沿用同一 48h 新鲜度界（_API_STALL_
        SCAN_MAX_AGE_SECONDS），MUST NOT 按 UTC 日桶对归档源额外收窄——
        跨午夜归档的日末终态 run 仍可在 48h 窗内被升级面补报。
        """
        from core.agent_runner.latency import STALL_ROUND_ESCALATE_SECONDS

        runs_dir = self.project_root / ".fenix" / "runs"
        # 双源候选（1.1）：archive/ 不存在时 pathlib glob 返回空序列不抛错；
        # 两源同名 stem 并存窗口由循环内 seen/accrued 去重兜住单次处理。
        try:
            candidates = sorted(runs_dir.glob("*.jsonl")) + sorted(
                (runs_dir / "archive").glob("*.jsonl"))
        except OSError:
            return
        now = time.time()
        # 入账去重集对账（item ea96c029c489）：收敛到本轮仍在盘的候选茎
        # ——产物被保留规则清理删除后对应条目即死重，裁掉防无界增长；不
        # 裁任何仍在盘条目，终态行终身一次的入账语义不受影响。收敛基为
        # 「顶层 ∪ archive」双源候选全集（evo-stall-signal-archive-scan-
        # reconciliation 1.3）：若仍只按顶层候选裁剪，「顶层入账→归档→条
        # 目被裁→归档源重新入账」会同 run 双计、日累计虚高；双源全集基下
        # 已入账条目在归档后不被裁掉重扫，同 run 不双计。
        self._lane_stall_accrued &= {p.stem for p in candidates}
        # 单 run 累计越线档判读记忆同款收敛（evo-add-run-stall-budget-
        # warning 1.1）：产物被清理删除后对应条目即死重，裁掉防无界增长。
        self._run_stall_budget_seen &= {p.stem for p in candidates}
        today = from_epoch(now).date()
        recon_basis: dict = {}
        folded_stems: set = set()
        # 在册在途 run 快照（快照后判定，对齐单飞探测的 dict(...) 惯例）：
        # 失活标记（下方 row is None 分支）MUST 跳过在册 run——单次长 API
        # 往返/长工具执行期间 run jsonl 可整段无写入、mtime 失活但 run 仍在
        # 飞（升级线 STALL_ROUND_ESCALATE_SECONDS 仅 300s，静默超失活界的
        # run 恰是本信号的目标人群），此时标记 seen 会让其收尾后的终态行在
        # seen 短路处被跳过，升级信号与车道×日入账双双静默丢失（code-review
        # item 8e5c9d3e4236）。在册 run 永不标记，留待收尾后按终态行评估；
        # 不在册的残留文件（崩溃未落指标行）照旧标记防每轮空转尾读。
        running_agents = dict(
            getattr(self.agent_runner, "_running_agents", None) or {})
        for path in candidates:
            run_id = path.stem
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue  # 并发删除/归档窗口：本轮跳过，不标记（下轮重试）
            if mtime < now - _API_STALL_SCAN_MAX_AGE_SECONDS:
                # 陈旧产物：不回灌历史信号，未标记过的标记 seen 零 IO 跳过
                if run_id not in self._api_stall_metrics_seen:
                    self._mark_api_stall_metrics_seen(run_id)
                continue
            # 顶层与 archive 同名并存（归档移动的瞬时窗）按 stem 只折叠一
            # 次，防对账基准双计。
            if run_id in folded_stems:
                continue
            folded_stems.add(run_id)
            try:
                row = _read_terminal_run_metrics(path)
            except OSError:
                continue  # 读取失败本轮跳过，不标记（下轮重试）
            if row is None:
                # 终态 run_metrics 行未落：在途 run 留待收尾后评估；mtime
                # 已失活的残留文件（崩溃未落指标行）标记 seen 防每轮空转尾读
                # （在册在途 run 除外——见上方 running_agents 快照注释，
                # item 8e5c9d3e4236）。
                if run_id not in self._api_stall_metrics_seen:
                    if (mtime < now - _API_STALL_SCAN_INACTIVE_SECONDS
                            and run_id not in running_agents):
                        self._mark_api_stall_metrics_seen(run_id)
                continue
            # 对账基准折算（evo-stall-signal-archive-scan-reconciliation
            # 1.2，先于 seen 短路）：seen 集只挡升级信号重评与重复入账，
            # 不挡基准复读——否则「seen 已标而入账漏计」的残留漏报形态对
            # 账不可见。仅当日 mtime 行进基准（与入账面同口径的当日过滤；
            # 非今日行既不入账也不参与对账，升级面仍按 48h 窗补报）。
            row_day = from_epoch(mtime).date()
            if row_day == today:
                self._fold_recon_basis(recon_basis, row, row_day)
            # 单 run 累计停滞越线档（evo-add-run-stall-budget-warning 1.1）：
            # 独立 seen 集独立判读，MUST 位于下方既有「升级档 latency_max≤300
            # 短路」与「success 豁免短路」两处 mark seen+continue 的**上游**——
            # 旁置在短路之后会让「单轮均 ≤300s 但累计越线」与「success 且累
            # 计越线」两核心场景被既有短路静默吞掉，目标 1 失效（design 评估
            # 点顺序约定）。既有升级档/入账面的 seen 语义、信号行为均不变
            # （本档旁路独立，与车道×日入账面同款关系）。方法内读取失败
            # （OSError）本轮跳过该 run 且不标记（下轮重试），亦不中断当轮
            # 对剩余候选文件的扫描（与既有首读口径一致）。
            if run_id not in self._run_stall_budget_seen:
                try:
                    self._evaluate_run_stall_budget_signal(run_id, path, row)
                except OSError:
                    continue
            if run_id in self._api_stall_metrics_seen:
                continue  # 信号/入账面已定：本轮仅为对账基准复读
            # 车道×日累计入账（evo-add-lane-stall-daily-budget-accounting
            # 3.1）：终态行已落即入账，位于升级面各 continue 分支之前（seen
            # 短路除外——seen 对应 run 早已入账）——升级线内外的 run、
            # success 豁免与否都要计（过程指标独立于升级信号面；首扫新鲜度
            # 界已把跨日陈旧产物挡在 row 读取之前，此处的当日过滤兜重启重
            # 建窗口的 48h 内跨日文件）。
            # 入账去重（item ea96c029c489）：终态行终身只入账一次——信号
            # seen 集超限整体清空后的重扫不再重放入账。
            if run_id not in self._lane_stall_accrued:
                # 入账失败（mtime stat 瞬时失败）不登记去重集，保住入账
                # helper docstring 的「下一轮重试」语义（code-review item
                # 1d3a25ef7239）——无条件登记会把失败场景退化成永久零入账。
                if self._accrue_lane_stall_daily(row, path, now):
                    self._lane_stall_accrued.add(run_id)
            # 终态行已落：本文件评估完毕后标记 seen（无论是否触发信号）。
            # 标记必须晚于本文件的全部读取：豁免判定的结果事件若在标记后
            # 才读且读失败（runs 保留清理/归档并发删除窗口），seen 集合会
            # 永久挡住该 run 的重读，超线升级信号就此丢失（code-review
            # item 50c12f407745），故标记下沉到评估事实落定处。
            latency_max = row.get("latency_max")
            if (not isinstance(latency_max, (int, float))
                    or isinstance(latency_max, bool)
                    or latency_max <= STALL_ROUND_ESCALATE_SECONDS):
                self._mark_api_stall_metrics_seen(run_id)
                continue
            # [fenix-ignore:3f9cf0208cf1] metrics 行与 result 事件两次尾读均走 _read_tail_lines 单点且各自 fail-closed，合并读法重构风险大于收益，现状可接受。
            try:
                terminal_result = _read_terminal_result_event(path)
            except OSError:
                # 并发删除/移动窗口：本轮跳过且不标记（下轮重试），与上方
                # 首次读取口径一致；亦不中断当轮对剩余候选文件的扫描。
                continue
            self._mark_api_stall_metrics_seen(run_id)
            if _result_event_is_success(terminal_result):
                # success 终态豁免（验收 4「曾停滞但正常完成」：无信号）——
                # run 已正常收场，停滞过程指标不再升级人工面（bug-found
                # monitor-escalated-signal-negative-controls 修复）；run 已
                # 标记 seen，豁免命中零重复 IO。
                continue
            base_run_id = _api_stall_base_run_id(str(row.get("run_id") or run_id))
            # dedup 键：spec=null（周期 run 无 spec 归属）以 base run_id 进
            # hash 位——同 run 复检 merge 刷 last_seen，不新增记录（单 run
            # 至多一条）；不同 run 各自成条（同窗多轮停滞不互相吞并）。
            status_hash = hashlib.sha1(
                f"api-stall:{base_run_id}".encode("utf-8", "replace")).hexdigest()
            agent_type = str(row.get("agent_type") or "")
            description = (
                f"API 往返停滞升级：run {run_id} 终态 latency_max="
                f"{float(latency_max):.0f}s 超升级线 "
                f"{STALL_ROUND_ESCALATE_SECONDS:.0f}s"
                f"（agent_type={agent_type or 'unknown'}，"
                f"rounds={row.get('latency_rounds')}，"
                f"stalls={row.get('latency_stalls')}）"
            )
            record, is_new = self.store.merge_signal(
                {
                    "kind": SIGNAL,
                    "signal_type": "api_round_stall_escalated",
                    "spec": None,
                    "severity": "major",
                    "description": description,
                    # 「项目名=」字段供 SPEC_LESS 摄取循环解析（格式
                    # "项目名=<name>; ..."，evidence_project 单源解析口径）
                    "evidence": (
                        f"项目名={self.project_root.name}; "
                        f"run jsonl 终态 run_metrics 行: run_id={run_id}, "
                        f"latency_max={latency_max}, "
                        f"latency_rounds={row.get('latency_rounds')}, "
                        f"latency_stalls={row.get('latency_stalls')}, "
                        f"turns={row.get('turns')}, "
                        f"agent_type={agent_type}"
                    ),
                    "action_taken": (
                        "AdminMonitor 周期节拍检测（收尾后检测面，"
                        f"去重键 base_run_id={base_run_id}，单 run 至多一条）"
                    ),
                    "recommended_action": (
                        "停滞本质为 provider 长尾延迟（网关排队/长上下文/"
                        "本地网络归因留待留痕积累）；code-review 车道停滞致败"
                        "场景由 stall_redispatch 受控重派（上限 1 次）自动处置，"
                        "其余车道人工判断是否重派或更换 provider"
                    ),
                    "escalated": False,
                },
                status_hash,
            )
            if record is not None and is_new:
                self.logger.info(
                    "admin_monitor",
                    f"api_round_stall_escalated 信号已落：run_id={run_id}, "
                    f"latency_max={float(latency_max):.0f}s"
                    f"（去重键 base_run_id={base_run_id}）",
                )
        # 车道×日累计超阈值评估（evo-add-lane-stall-daily-budget-accounting
        # 3.1）：本轮扫描把新收尾的终态行入账后统一评估（渐进记账、逐轮
        # 检出）；单 run 升级信号行为不受影响（3.3，旁路独立）。
        try:
            self._evaluate_lane_stall_daily_signals(recon_basis)
        except Exception as e:  # noqa: BLE001 — 旁路面异常不阻断升级信号面
            self.logger.warning(
                "admin_monitor",
                f"车道日累计评估异常（跳过本轮）: {type(e).__name__}: {e}",
            )

    def _review_stall_minutes(self) -> int:
        """看门狗停滞阈值（分钟）：``admin.review_stall_minutes``，缺省 30。

        缺失/非法/非正整数（含 bool）一律回退 30——巡检路径 MUST NOT 因配置
        脏值中断（与 ``_stall_alert_minutes`` 同款容错口径）。
        """
        default = 30
        raw = self._get_config("admin.review_stall_minutes", default)
        if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
            return default
        return raw

    def _check_review_run_watchdog(self) -> dict:
        """审查 run stall 看门狗（decouple-codefix-review-lanes 3.1/3.2）。

        在飞审查 run 的**双判据**同时无进展持续达 ``admin.review_stall_minutes``
        （缺省 30）时自动收走：``runner.cancel_run``（既有 run 粒度取消原语，
        属主轮询环完成 terminate→grace→kill→cancelled 终态）→ run 收尾即走既有
        急救落账路径（``run_code_review`` error 收场抢救，本方法不新造落账路径）
        → AdminStore 告警留痕（单 run 去重）。

        双判据（design D2）：① 进度产物 mtime（主产物 + 全部分片最新 mtime）；
        ② run 子进程进程树 CPU 时间。任一判据有进展即整体重置计时；CPU 判据
        不可解析（进程句柄缺失/已退出）按 fail-open 不触发——宁可漏杀不可误杀；
        已有停滞基线时保留 since 继续计时、仅本轮不判级（与 mtime 判据的
        be72a1425abd 兜底同向：间歇性 CPU 不可读反复清零计时会让看门狗永远
        达不到阈值而漏杀；cancel_run 仅登记取消旗标、不依赖进程句柄，到期仍
        可取消，code-review item 8efe0e9ae4e7），无基线首轮才清状态跳过。
        run 不在飞时短路并清理状态。

        Returns: 判定结果 dict（供测试断言；巡检不消费返回值）。
        """
        from core.code_review import out_path, read_progress, shard_paths

        progress = read_progress(self.project_root)
        run_id = str(progress.get("review_id") or "")
        if not progress.get("running") or not run_id:
            # 不在飞：清状态（保留其它 run 的条目没有意义——审查单飞）
            if self._review_stall_state:
                self._review_stall_state.clear()
            return {"triggered": False, "reason": "not_running"}

        # 判据 ①：进度产物最新 mtime（分片集合经 shard_paths 唯一入口）。
        # 产物暂缺（sources 空）或 stat 失败（OSError）时沿用上一轮记录的
        # mtime（code-review item be72a1425abd）：兜底 0.0 与上一轮值（>0）
        # 必然不同，会被下方「任一判据有进展 → 整体重置计时」当进展清零——
        # run 收尾/轮转窗口内产物短暂不可读即反复重置停滞计时，看门狗在该
        # 期间形同失效；无上一轮记录才兜底 0.0（首跑产物未落盘）。
        root = self.project_root
        sources = [
            p
            for p in [*shard_paths(root, run_id), out_path(root, run_id)]
            if p.is_file()
        ]
        prev = self._review_stall_state.get(run_id)
        try:
            mtime = max(p.stat().st_mtime for p in sources) if sources else 0.0
        except OSError:
            mtime = 0.0
        if mtime == 0.0 and prev is not None:
            mtime = prev.get("mtime") or 0.0

        # 判据 ②：run 子进程进程树 CPU 时间（秒）；不可解析 fail-open
        proc = (getattr(self.agent_runner, "_running_agents", None) or {}).get(run_id)
        cpu = None
        if proc is not None:
            try:
                from core.agent_runner.maintenance_runs import (
                    agent_process_cpu_seconds,
                )

                cpu = agent_process_cpu_seconds(proc)
            except Exception:  # noqa: BLE001 — 判据读取失败按不可用处理
                cpu = None
        if cpu is None:
            # 已有基线时保留 since 继续计时、仅本轮不判级（code-review item
            # 8efe0e9ae4e7，对齐 mtime 判据 be72a1425abd 兜底形态）：间歇性
            # CPU 不可读反复 pop 会丢弃已累计停滞计时、下轮重建基线，看门狗
            # 永远达不到阈值、挂死 run 漏杀——句柄缺失本可继续计时并在到期
            # 时取消（cancel_run 仅登记取消旗标、不依赖进程句柄）。无基线
            # （首轮）维持既有清状态跳过。
            if prev is not None:
                return {
                    "triggered": False,
                    "reason": "cpu_unavailable",
                    "run_id": run_id,
                }
            self._review_stall_state.pop(run_id, None)
            return {"triggered": False, "reason": "cpu_unavailable", "run_id": run_id}

        now = time.time()
        if prev is not None and (
            mtime != prev.get("mtime") or cpu != prev.get("cpu")
        ):
            # 任一判据有进展 → 整体重置计时（误杀防护，Requirement 2）
            prev = None
        if prev is None:
            self._review_stall_state[run_id] = {
                "mtime": mtime,
                "cpu": cpu,
                "since": now,
            }
            return {"triggered": False, "reason": "baseline", "run_id": run_id}

        stalled_minutes = (now - prev["since"]) / 60.0
        threshold = self._review_stall_minutes()
        if stalled_minutes < threshold:
            return {
                "triggered": False,
                "reason": "below_threshold",
                "run_id": run_id,
                "stalled_minutes": round(stalled_minutes, 1),
                "threshold_minutes": threshold,
            }

        # 达阈值 → 取消 + 告警留痕（急救落账由 run 收尾的既有 error 收场
        # 抢救路径执行；本文档 D3：MUST NOT 新造落账路径）
        reason = (
            f"review_stall_watchdog: 审查 run 双判据停滞 {int(stalled_minutes)} 分钟"
            f"（阈值 {threshold}）：产物 mtime 冻结于 {mtime}、进程树 CPU 冻结于 "
            f"{cpu}s——自动取消并走既有急救落账（09-24 ocr scan 僵死 2h20m 同型）"
        )
        cancelled = {"status": "skipped", "base_run_id": run_id}
        cancel_fn = getattr(self.agent_runner, "cancel_run", None)
        if callable(cancel_fn):
            try:
                cancelled = cancel_fn(run_id, reason=reason, by="review_stall_watchdog")
            except Exception as e:  # noqa: BLE001 — 取消失败仍落告警留痕
                self.logger.error(
                    "admin_monitor", f"review stall watchdog cancel_run failed: {e}"
                )
                cancelled = {"status": "error", "error": str(e)}
        else:
            cancelled = {"status": "no_agent_runner"}
        # 取消旗标是否成功登记（item fe1e282786da）：error / no_agent_runner /
        # skipped 三态取消未成功——急救落账依赖 run 收尾走 error 收场抢救
        # 路径，旗标未登记则该前提不成立，description 不得声称「已登记取消
        # 旗标」。取消失败路径保留 prev 基线（不清 since），下轮巡检停滞判据
        # 不变即立即重评取消，而非重等整个阈值窗口重建基线。
        cancel_landed = str((cancelled or {}).get("status") or "") not in (
            "error", "no_agent_runner", "skipped"
        )
        if cancel_landed:
            self._review_stall_state.pop(run_id, None)

        dedup_key = f"review-stall-watchdog-{run_id}"

        def _inflight(rec: dict) -> bool:
            return (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type") == "review_stall_watchdog"
                and rec.get("dedup_key") == dedup_key
            )

        self.store.append_if_absent(
            {
                "kind": ESCALATION,
                "signal_type": "review_stall_watchdog",
                "dedup_key": dedup_key,
                "spec": None,
                "severity": "major",
                "description": (
                    f"审查 run 看门狗自动取消：{run_id} 产物 mtime 与进程 CPU 双判据"
                    f"同时无进展 {int(stalled_minutes)} 分钟（阈值 {threshold}）——"
                    + (
                        "已登记取消旗标，收尾急救落账自动执行"
                        if cancel_landed
                        else (
                            "取消未成功登记（cancel status="
                            f"{str((cancelled or {}).get('status') or 'unknown')}），"
                            "收尾急救落账不会自动执行——待人工取消或下轮巡检"
                            "重试取消"
                        )
                    )
                ),
                "evidence": (
                    f"run_id={run_id}; mtime={mtime}; cpu_seconds={cpu}; "
                    f"stalled_minutes={int(stalled_minutes)}; "
                    f"cancel={cancelled}"
                ),
                "action_taken": (
                    "cancel_run(by=review_stall_watchdog) + AdminStore 告警"
                    f"（去重键 {dedup_key}，单 run 至多一条）"
                ),
                "recommended_action": (
                    "无需人工干预：产物已由急救落账路径入账（对照 error 收场抢救"
                    "日志 inserted/updated；读数为 0 时复核 .fenix/code-review/"
                    "out-<run_id>.jsonl 是否滞留未转化 findings）。判为误杀时在"
                    "「代码审查」分面手动重审一次即可"
                ),
            },
            _inflight,
        )
        self.logger.warning("admin_monitor", f"review stall watchdog triggered: {reason}")
        return {
            "triggered": True,
            "run_id": run_id,
            "stalled_minutes": round(stalled_minutes, 1),
            "threshold_minutes": threshold,
            "cancel": cancelled,
        }

    def _run_regression_checkpoint(self) -> dict:
        """周期性全量回归调度检查点（add-test-regression-tab）。

        守卫链与 code-review 检查点同源：
        ``admin.regression.enabled`` → ``run_at`` 时点 → 同自然日防重（独立
        状态文件 .fenix/regression/state.json 的 last_run_date，MUST NOT
        复用自省/code-review 的防重状态）→ 单飞（_regression_in_flight）→
        项目 verify.yaml 有有效 regression 段（无则跳过并记日志）。

        派发经 ``_code_review_executor`` 同款 executor（_admin_executor）
        投递后台 worker，MUST NOT 在巡检线程内同步跑完整回归——回归可跑
        1800s，照搬会让 admin 巡检停摆整个回归时长。单飞标记在投递即置位、
        worker 收尾复位（对齐 _code_review_in_flight）。

        返回调度结果 dict（供测试断言；巡检本身不消费返回值）。
        """
        from .config import ConfigLoader
        from .self_review import _parse_run_at, local_today_str

        from core.regression import read_state, save_state
        from core.verify_contract import load_verify_contract

        reg_cfg = ConfigLoader.get_regression_config(self.config)
        if not reg_cfg.get("enabled"):
            return {"triggered": False, "reason": "disabled"}

        sr_cfg = ConfigLoader.get_self_review_config(self.config)
        # aware 本地当前时刻：_parse_run_at（self_review 批① aware 化）返回
        # aware，naive now 与之比较会抛 TypeError；now_local() 与原 naive
        # 同一瞬时，now.date() 本地自然日语义不变。
        now = now_local()

        # run_at 未到不触发（与自省同口径：与每日自省同周期）
        if now < _parse_run_at(sr_cfg["run_at"], now.date()):
            return {"triggered": False, "reason": "before_run_at"}

        # 同自然日防重（独立状态文件，MUST NOT 复用 self_review/code_review
        # 的 last_run_date——code-review 当年踩过的坑）
        state = read_state(self.project_root)
        if state.get("last_run_date") == local_today_str():
            return {"triggered": False, "reason": "already_ran_today"}

        # 单飞：已有回归在跑 → 跳过
        with self._regression_lock:
            if self._regression_in_flight:
                return {"triggered": False, "reason": "already_running"}
            if self.agent_runner is not None:
                # 快照后迭代（code-review item be53fac9d762，对齐 runner 读取侧
                # 的 list(...) 快照惯例）：runner 侧并发注册/pop 改变字典大小会使
                # 直接迭代抛 RuntimeError: dictionary changed size during iteration。
                running = dict(getattr(self.agent_runner, "_running_agents", None) or {})
                if any(str(rid).startswith("regression-") for rid in running):
                    # code-review item 68a28fa47419（对齐 code-review 车道同款）：
                    # 此处 MUST NOT 置位本车道单飞标志——命中的是外部启动的
                    # regression run，其收尾不经过本监视器自有 _worker 的 finally
                    # 复位点，置位后外部 run 结束标志恒为 True，周期回归在本次
                    # daemon 生命周期内静默停摆。外部 run 去重已由本探测每轮重查
                    # _running_agents 承担。
                    return {"triggered": False, "reason": "already_running_agent"}
            self._regression_in_flight = True

        # regression item 6cc5281326bc：置位单飞标志之后的所有语句统一纳入本
        # try——load_verify_contract/save_state（文件 IO）均可抛异常，此前不在
        # 任何 try 内，异常沿 run_once 逐段 try 兜底被吞但单飞标志无人复位，
        # 此后每轮检查点恒命中 already_running 提前返回，周期回归直至 daemon
        # 重启前静默停摆（同 code-review 车道 6cc5281326bc）。except 中复位
        # 单飞标志，对齐未配置分支与 submit 失败分支的既有复位口径。
        try:
            # 无有效 regression 段 → 跳过并复位单飞标志
            contract = load_verify_contract(self.project_root, logger=self.logger)
            if contract is None or contract.regression is None:
                with self._regression_lock:
                    self._regression_in_flight = False
                # 同日防重仍然写入（当日不重试，对齐 code-review 车道 no_files
                # 分支的 save_code_review_state 口径）：未配置是当日稳定事实，
                # 不写则 run_at 过后当日剩余每轮巡检都重复 load_verify_contract
                # （文件 IO）并重复打 not_configured info 日志。
                save_state(self.project_root, local_today_str())
                self.logger.info(
                    "admin_monitor",
                    "regression: 项目未配置全量回归（verify.yaml regression 段缺失），"
                    "跳过周期回归（同日防重已写入，当日不重试）",
                )
                return {"triggered": False, "reason": "not_configured"}

            spec = contract.regression
            # 防重状态写入（投递前即写——投递成功/失败均不重试，与自省同口径）
            save_state(self.project_root, local_today_str())

            def _worker():
                try:
                    result = self.agent_runner.run_regression(spec, reason="scheduled")
                    self.logger.info(
                        "admin_monitor",
                        f"regression 周期回归完成：run_id={result.run_id}, "
                        f"status={result.status}"
                        + (f", error={result.error}" if result.error else ""),
                    )
                except Exception as e:
                    self.logger.error("admin_monitor", f"regression 周期回归异常: {e}")
                finally:
                    with self._regression_lock:
                        self._regression_in_flight = False

            try:
                if self._code_review_executor is not None:
                    self._code_review_executor.submit(_worker)
                else:
                    # executor 不可用（测试/禁用态）：同步执行（行为不变，保逃生门）
                    _worker()
                return {"triggered": True, "ok": True, "reason": "scheduled", "date": local_today_str()}
            except Exception as e:
                # code-review item 9803d23b31dc：投递失败（executor 已 shutdown 等）
                # 回退同步执行，对齐 _invoke_administrator 的既有投递失败回退口径
                # （保逃生门）——save_state 防重已在投递前写入，此前仅复位单飞
                # 返回，当日周期回归即静默丢失（次日才重试）。_worker 自身
                # finally 复位单飞标志；同步执行仍抛异常时由外层 except 沿用
                # 既有「复位单飞+日志」口径兜底。
                self.logger.error(
                    "admin_monitor",
                    f"regression 周期回归后台投递失败，回退同步执行: {e}",
                )
                _worker()
                return {"triggered": True, "ok": False, "reason": f"exception: {e}", "date": local_today_str()}
        except Exception as e:
            with self._regression_lock:
                self._regression_in_flight = False
            self.logger.error(
                "admin_monitor",
                f"regression 周期回归异常（单飞标志已复位）: {e}",
            )
            return {"triggered": True, "ok": False, "reason": f"exception: {e}", "date": local_today_str()}

    def _run_alert_lifecycle(self, specs: dict) -> int:
        """告警自动闭环扫描（add-alert-auto-resolve design D1/D3/D4）。

        判定为纯函数（alert_lifecycle.find_resolvable）：输入未闭环告警 +
        当轮 STATE.md 状态表，输出可闭环条目；写回经 AdminStore.auto_resolve
        在其排他锁内完成（不绕锁）。无未闭环告警时不做写回、无可闭环条目时
        零写回（admin_alerts.json mtime 不变）。返回实际闭环数量。

        evo-add-signal-subject-terminal-close 2.1：通道一 pending 纳入未
        handled 且属 spec 附着条件族的 kind=signal 记录（blocked_stuck 等，
        落库形态 kind=signal），与 escalation 复用同一判定与写回——此前只收
        kind=escalation，blocked_stuck 信号在主体 spec 终态/离开 blocked 后
        永不收口，台账虚报人工升级。

        daemon 启动首轮扫描（_lifecycle_backfilled=False）附带存量回填：
        无 trigger 字段的 verify_fail_escalation / blocked_stuck 告警按
        signal_type 推断 condition 走同一判定路径，resolve_note 注明
        「存量回填」。

        add-alert-self-heal-marking 3.1 双通道扩展：既有 spec 附着判定不变
        （通道一）；新通道（通道二）把全量告警（含 spec-less）与当前时刻
        注入自愈判定（alert_lifecycle.find_self_healable），产出 resolutions
        经 AdminStore.auto_self_heal 写回——spec-less 瞬态族签名安静超窗后
        标「已自愈」。两通道互斥不双重判定（find_self_healable 跳过既有
        条件在册条目）；各自 try 兜底，一段失败不阻断另一段与巡检（对齐
        同函数既有风格）。
        """
        records = self.store.read_all()
        resolved_total = 0

        # ── 通道零：存量账本 cause 回填（add-provider-validation-alert-
        # governance 4.6，design Migration Plan）── daemon 启动首轮一次性（复用
        # _lifecycle_backfilled 首轮语义：通道一异常不置位时下轮重试，回填本身
        # 幂等——已带 cause 的记录跳过）：无 cause 字段的未处理告警按
        # SIGNAL_CAUSE_MAP 高置信封闭映射补注根因；映射外保持 unknown、不参与
        # supersede。异常只记日志不阻断双通道（对齐本函数逐段 try 兜底风格），
        # 但通道零自身失败同样不消耗一次性标志（item 37be96ecf26d，成败经
        # cause_backfill_failed 传入通道一的置位判定）。
        cause_backfill_failed = False
        try:
            if not self._lifecycle_backfilled:
                cause_backfilled = self.store.backfill_causes(SIGNAL_CAUSE_MAP)
                if cause_backfilled:
                    self.logger.info(
                        "admin_monitor",
                        f"alert cause 存量回填：{cause_backfilled} 条未处理告警"
                        "按封闭映射补注根因（add-provider-validation-alert-"
                        "governance 4.6）",
                    )
        except Exception as e:
            cause_backfill_failed = True
            self.logger.warning(
                "admin_monitor", f"alert cause 回填失败（跳过）: {e}"
            )

        # ── 通道一：既有 spec 附着条件判定 ───────────────────────────
        # evo-add-signal-subject-terminal-close 2.1：pending 过滤纳入未 handled
        # 且属 spec 附着条件族的 kind=signal 记录（blocked_stuck 等，落库形态
        # 是 kind=signal 而非 escalation，旧过滤结构性漏收），与 escalation 复用
        # 同一终态判定与 auto_resolve 写回；族判定单源 is_spec_attached_signal
        # （与判定端 kind 门同口径，签名安静族/未登记族仍不进入）。
        try:
            backfill = not self._lifecycle_backfilled
            pending = [
                r
                for r in records
                if not r.get("handled")
                and (
                    r.get("kind") == ESCALATION
                    or is_spec_attached_signal(r, backfill=backfill)
                )
            ]
            # pending 为空 = 通道一零写回（无 find_resolvable 判定与写回），
            # 直接跳过；回填标志两分支同值（code-review 3caf5598dc97）的
            # 统一置位收进本 try 块末尾（见下，code-review 5c6103677e02）。
            if pending:
                resolvable = find_resolvable(pending, specs, backfill=backfill)
                if resolvable:
                    resolved = self.store.auto_resolve(resolvable)
                    # 写回端对写前已 handled / 记录已删除 / kind 不符的条目
                    # 跳过，实际闭环数可能小于判定列表长度（code-review
                    # 3197720cbee0）：逐条 INFO 只在全部确认闭环时输出，
                    # 闭环数偏少时不再逐条谎报「已自动闭环」，跳过事实并入
                    # 聚合行。
                    if resolved == len(resolvable):
                        for item in resolvable:
                            self.logger.info(
                                "admin_monitor",
                                f"alert auto-resolved: id={item.get('id')} "
                                f"spec='{item.get('spec')}' — {item.get('resolve_note')}",
                            )
                    skip_note = (
                        ""
                        if resolved == len(resolvable)
                        else f"（{len(resolvable) - resolved} 条写回前已 handled/"
                        "已删除或 kind 不符被跳过，未闭环）"
                    )
                    self.logger.warning(
                        "admin_monitor",
                        f"alert lifecycle: auto-resolved {resolved}/{len(resolvable)} "
                        f"stale alert(s)" + ("（存量回填）" if backfill else "") + skip_note,
                    )
                    resolved_total += resolved
            # 回填标志置于判定与写回成功之后（code-review item
            # 5c6103677e02）：find_resolvable/auto_resolve/写回异常路径不
            # 消耗标志，下一轮巡检仍以 backfill=True 重试一次——否则 daemon
            # 启动首轮异常即令无 trigger 字段存量条目的一次性回填在本
            # 生命周期内永久丢失。pending 为空 = 零判定零写回，同值置位
            # （3caf5598dc97 两分支同值约定不变）。通道零同款纪律（item
            # 37be96ecf26d）：cause 回填自身异常同样不置位——否则其失败只
            # 记 WARNING 而标志仍被通道一消耗，存量 cause 回填在本生命周期
            # 内永不重试。
            if not cause_backfill_failed:
                self._lifecycle_backfilled = True
        except Exception as e:
            self.logger.warning(
                "admin_monitor", f"alert lifecycle spec 附着通道失败（跳过）: {e}"
            )

        # ── 通道二：spec-less 瞬态族自愈（add-alert-self-heal-marking）──
        try:
            healable = find_self_healable(
                records, time.time(), self._self_heal_quiet_minutes()
            )
            if healable:
                healed = self.store.auto_self_heal(healable)
                # 与通道一同款处理（code-review 3197720cbee0）：
                # auto_self_heal 对写前已 handled / 记录已删除 / kind 不符
                # 条目跳过，逐条 INFO 只在全部确认收口时输出，闭环数偏少时
                # 不再逐条谎报，跳过事实并入聚合行。
                if healed == len(healable):
                    for item in healable:
                        self.logger.info(
                            "admin_monitor",
                            f"alert self-healed: id={item.get('id')} "
                            f"spec='{item.get('spec')}' — {item.get('resolve_note')}",
                        )
                skip_note = (
                    ""
                    if healed == len(healable)
                    else f"（{len(healable) - healed} 条写回前已 handled/"
                    "已删除或 kind 不符被跳过，未闭环）"
                )
                self.logger.warning(
                    "admin_monitor",
                    f"alert lifecycle: self-healed {healed}/{len(healable)} "
                    f"transient alert(s)（已自愈）" + skip_note,
                )
                resolved_total += healed
        except Exception as e:
            self.logger.warning(
                "admin_monitor", f"alert lifecycle 自愈通道失败（跳过）: {e}"
            )
        return resolved_total

    def _self_heal_quiet_minutes(self) -> int:
        """告警自愈安静窗口（分钟，add-alert-self-heal-marking 3.2）。

        取 ``admin.self_heal_quiet_minutes``（get_admin_config 已归一：缺省
        1440、脏值回退）；此处再兜一层——缺失/bool/非 int/≤0 一律回退
        1440，巡检路径 MUST NOT 因脏值中断（与 ``_review_stall_minutes``
        同款容错口径）。
        """
        raw = self.admin_cfg.get("self_heal_quiet_minutes")
        if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
            return DEFAULT_SELF_HEAL_QUIET_MINUTES
        return raw

    # ── 检测规则 ────────────────────────────────────────────────

    def _detect(self, specs: dict, now: float) -> list:
        """运行全部检测规则，返回信号列表。"""
        signals = []
        signals.extend(self._detect_repeated_failures(now))
        signals.extend(self._detect_flapping(specs, now))
        signals.extend(self._detect_stuck(specs, now))
        signals.extend(self._detect_merge_streak(specs))
        signals.extend(self._detect_blocked_stuck(specs, now))
        signals.extend(self._detect_orphaned_state(specs, now))
        signals.extend(self._detect_spec_amendment_inflight(specs, now))
        signals.extend(self._detect_daemon_errors(now))
        signals.extend(self._detect_verify_contract_unresolved(specs))
        return signals

    def _detect_verify_contract_unresolved(self, specs: dict) -> list:
        """契约模板态前置预检（add-verify-contract-preflight 1.2）。

        fenix-init 对每个新项目写入全注释 verify.yaml 模板，而消费期对
        「文件存在但解析为 None」fail-fast、对「文件缺失」放行——两者叠加
        使每个新项目首个 spec 推进到验证段必然卡 blocked 等待自主起草。本
        检测器在 spec 尚未进入验证消费（状态 ready/implementing）时前置识别
        该模板态，写既有 ``verify_contract_missing`` 信号，把契约起草从验证
        消费点前移到实现阶段并行完成。

        语义与边界：
        - 触发窗口只取 ready/implementing：spec 进入 testing 后由消费期轻量
          自证 fail-fast（pipeline）与其信号通道负责，两段互斥不双发；
        - 项目级单例：契约是项目级产物（一个项目一份 .fenix/verify.yaml），
          既有节流按 (spec, signal_type) 判定、对不同 spec 不互斥——多 spec
          命中只产出一条信号（spec 字段取首个命中 spec），不按 spec 数量
          放大 Administrator 唤起；
        - description 注明「前置预检」与「勿复位 spec 状态」：前置触发时
          spec 可能有活跃实现 run（VALID_TRANSITIONS 允许
          IMPLEMENTING→READY），机械沿用消费期「spec 复位 ready」收尾会把
          进行中的实现打回重做、与活跃 run 收尾竞态——前置起草落位即可
          （验证消费点届时经 mtime 门直接放行）；
        - 零新机制：recommended_action 复用 SIGNAL_RECOMMENDATION 既有起草
          指引，信号写入走既有 store 通道与同 spec 节流，PREPROBE 白名单
          已含 verify_contract_missing（契约在信号在途期间被修正为可解析时
          免唤起），不新增信号类型、不新增去重机制；
        - 自身异常 fail-open（对齐巡检惯例）：预检缺陷不阻断其余检测器。
        """
        signals = []
        try:
            hits = [
                name
                for name, entry in specs.items()
                if entry.get("status") in ("ready", "implementing")
            ]
            if not hits:
                # add-provider-validation-alert-governance 3.1（design D4）：
                # 触发窗口只取 ready/implementing——spec 离开实现流程后本检测
                # 器不再发任何 verify_contract_missing（去重态随之失效），验证
                # 期契约仍缺按既有 major 语义由消费期通道
                # （_write_verify_contract_missing，severity=major）发信号，
                # 两段互斥不双发（既有边界不变）。
                return signals
            from .verify_contract import CONTRACT_FILENAME, contract_file_unresolvable

            if not contract_file_unresolvable(self.project_root):
                return signals
            # add-provider-validation-alert-governance 3.1（design D4）：实现期
            # 降噪——降 info 级 + 同 spec 一次性。一次性去重键 signal_type:spec、
            # 判据持久化随告警账本（store 未处理记录在场即跳过成条），daemon
            # 重启不重发；记录被处置（handled）后允许再次提示——即「去重态复
            # 位」的人工出口。降级后只沉淀不召唤（_handle_signal info 分支），
            # 文案保留实现期指引。
            anchor = hits[0]
            if self.store.has_unhandled_signal(anchor, "verify_contract_missing"):
                return signals
            hits_desc = "、".join(
                "{}({})".format(n, specs[n].get("status")) for n in hits
            )
            preflight_signal = self._make_signal(
                "verify_contract_missing",
                anchor,
                "前置预检：验证契约仍为未裁决模板态；spec 仍在实现流程中，"
                "起草落位即可，勿复位 spec 状态",
                f"项目根={self.project_root}，契约路径=.fenix/"
                f"{CONTRACT_FILENAME}；命中 spec={hits_desc}",
            )
            preflight_signal["severity"] = "info"
            signals.append(preflight_signal)
        except Exception as e:
            # fail-open：预检缺陷不得拖垮监视器（design Risks 第 3 条）
            self.logger.error(
                "admin_monitor",
                f"verify contract preflight 检测器异常（fail-open）: {e}",
            )
        return signals

    def _detect_blocked_stuck(self, specs: dict, now: float) -> list:
        """blocked 状态超时未处理 → 唤起 admin 处置（fix-admin-self-heal）。

        熔断把 spec 置 blocked 后等待人工；但部分 blocked 是误置（如误判派生的
        假 spec），且人工未必及时看到。超过阈值仍滞留 → 交给 admin 判定是清理
        还是升级。
        """
        signals = []
        threshold = max(self.cooldown_minutes, 15)
        for name, entry in specs.items():
            if entry.get("status") != "blocked":
                continue
            # 人工冻结豁免（fix-restart-dual-dispatch S4）：三重判据单点化在
            # 模块级 _is_intentionally_paused（code-review item a1cab4f7bb6c）——
            # 结构化 frozen 字段是首要判定（freeze_spec() 统一入口写入，不依赖
            # 文案）；文本匹配保留为存量 spec 的兼容回退（历史 error 未迁移）。
            # 冻结豁免：Administrator 为去重/家族收敛而人为冻结的 spec（error
            # 前缀 'frozen:'），其 blocked 是有意保持的等待态，updated 不会推进
            # ——按超时唤起只会形成每轮重复误报。真实停滞仍由 stuck/
            # repeated_failures/family_explosion 等规则覆盖。
            # 用户指令暂停/冻结（2026-08-30 v2-acceptance-suite 误报）：人工直接
            # 写入的「用户指令暂停：…」「用户指令冻结：…」同样是有意等待态，
            # 等价于 frozen——按「用户指令」子串识别，双保险。
            if _is_intentionally_paused(entry):
                self.logger.debug(
                    "admin_monitor",
                    f"Skipping blocked_stuck for intentionally-paused SPEC '{name}'",
                )
                continue
            updated_str = entry.get("updated") or entry.get("created") or ""
            updated = parse_ts(updated_str)  # SPEC-B 批③收拢 parse_ts；None 同路 continue
            if updated is None:
                continue
            elapsed = (now - updated.timestamp()) / 60
            if elapsed <= threshold:
                continue
            signals.append(
                self._make_signal(
                    "blocked_stuck",
                    name,
                    f"'{name}' 处于 blocked 超过 {int(elapsed)} 分钟未处理",
                    f"updated={updated_str}，阈值 {threshold} 分钟",
                )
            )
        return signals

    def _detect_family_explosion(self) -> list:
        """摄取 pm_engine 直接写入 store 的「写入即待唤起」信号并唤起 Administrator。

        pm_engine 在族谱越界拦截时（design D4）与锁冲突退避耗尽 / 恢复闭环复查
        未通过时（improve-run-lifecycle-governance D5/D6）向 admin store 写入
        kind=SIGNAL 记录（family_explosion / dispatch_stalled），但常规检测规则
        只读 STATE/runs，不会发现它们；且 pm_engine 没有 agent_runner，无法自唤起。
        本规则在 run_once 中摄取这批记录（STORED_SIGNAL_TYPES）：
        - 每条未 escalated 的记录 → 转为信号、标记 escalated、直接唤起 Administrator
          （family_explosion 处置可对父 SPEC 放行一次 → _family_waiver）。
        - 已 escalated 的记录跳过（同记录不反复唤起）。

        返回本次摄取的信号列表（仅审计/测试用；唤起动作在内部完成）。
        """
        signals = []
        # 入口快照复用（code-review c0df5dd3dbbf）：本循环内所有记录判定
        # （含下方在飞互斥守卫）共用同一份 read_all() 快照，不再对每条候选
        # 记录经 _has_active_admin_run_for_spec → _spec_has_active_admin_run
        # 重复全库重读（O(候选×全库) → O(全库)）；循环体内的 mark_escalated /
        # skipped 留痕写库不影响快照判定（留痕记录无 admin_run_id，不参与
        # _merge_admin_runs 归并）。
        records = self.store.read_all()
        for rec in records:
            if rec.get("kind") != SIGNAL:
                continue
            if rec.get("signal_type") not in STORED_SIGNAL_TYPES:
                continue
            if rec.get("escalated"):
                continue  # 已唤起过，跳过
            stype = rec.get("signal_type")
            # 手动触发信号（source=ui-manual）无关联 spec，项目名从 evidence 携带
            spec = rec.get("spec")
            # spec-less 类型清单已收敛为伴生单源 SPEC_LESS_STORED_SIGNAL_TYPES
            # （紧邻真源 STORED_SIGNAL_TYPES 定义处，code-review item
            # ca9aa220b3b8）——判定「哪些类型走项目名解析、哪些 continue」
            # 只看该单源；漏登单源则 spec 保持 None 被下方静默丢弃且未
            # mark_escalated（每轮巡检重复丢弃、自动唤起落空，历史同款
            # 落空模式 8 例）。
            if not spec and stype in SPEC_LESS_STORED_SIGNAL_TYPES:
                # 从 evidence 提取项目名（格式: "项目名=<name>; ..."）。
                # 「项目名=」字段解析单源：core.admin_store.evidence_project
                # （原内联副本已收敛，code_fix / mergeback / settings_routes 同款）。
                spec = evidence_project(rec.get("evidence") or "") or None
            if not spec:
                continue
            # 终态守卫（fix-family-explosion-loop 2026-08-28）：信号指向的 spec 若已
            # 终态（done/pushed），困境实质已消失——族谱成员均已合并推送、无派生口子
            # 可开，唤起 Administrator 只会得到「已收敛」的重复处置（实证：同一天
            # fix-fix-fix-improve-failover 族谱因一条陈旧未 escalated 的 SIGNAL 记录
            # 被连续唤起 4 次）。直接标记 escalated 跳过，下一 tick 不再重捞。
            try:
                spec_entry = self.state_machine.read_one(spec) or {}
            except Exception:
                spec_entry = {}
            if (spec_entry.get("status") or "") in _TERMINAL_SPEC_STATUSES:
                marked = self.store.mark_escalated(rec.get("id"))
                self.logger.info(
                    "admin_monitor",
                    f"{stype}: spec '{spec}' 已终态"
                    f"（status={spec_entry.get('status')}），跳过唤起"
                    f"（mark_escalated={'ok' if marked else '未命中'}）",
                )
                continue
            # 前提复核守卫（陈旧快照，2026-09-17 事故；常量注释见文件头
            # _STALL_PREMISE_SIGNAL_TYPES）：dispatch_stalled 的困境前提是
            # 「spec 处于 ready 且派发未成立」。记录从写入到被本方法摄取之间
            # 存在一个巡检周期以上的滞后，期间 spec 可能已被正常派发／推进——
            # 此时记录里的「ready 滞留」已被事实推翻，唤起只会得到空转 admin
            # run。spec 当前状态「存在且已非 ready」→ 标记 escalated 核销跳过
            # （记录保留可审计，下一 tick 不再重捞；与上方终态守卫同范式）。
            #
            # 只读得到 status 为前提复核的适用条件：status 缺失（spec 条目不存在
            # 或未写 status 字段）时前提不可推翻，fail-open 照常摄取——宁多唤起
            # 一次也不掩真阳性。
            _stall_status = spec_entry.get("status")
            if (
                stype in _STALL_PREMISE_SIGNAL_TYPES
                and _stall_status
                and _stall_status != _STALL_PREMISE_READY
            ):
                marked = self.store.mark_escalated(rec.get("id"))
                self.logger.info(
                    "admin_monitor",
                    f"{stype}: spec '{spec}' 已非 ready"
                    f"（status={_stall_status}）——记录快照的"
                    f"「ready 滞留」前提已被事实推翻，跳过唤起",
                    {"mark_escalated": bool(marked), "record_id": rec.get("id")},
                )
                continue
            # 前置探测守卫（evo-signal-preprobe-handled-writeback R1/R3）：
            # 白名单内的请求型「产物存在性」信号在 mark_escalated / 唤起之前
            # 先做只读探测——诉求已被事实满足（段/文件/配置已存在）即闭环，
            # 免对已被满足的诉求白唤起一次 admin 处置 run（LLM 调用）。
            if stype in PREPROBE_SIGNAL_TYPES:
                try:
                    # spec 直传（evo-add-scenario-serve-consistency-preflight 2.1）：
                    # verify_contract_missing 的能力覆盖判定需按在途场景 kind 统计
                    satisfied = self._preprobe_signal_satisfied(stype, spec)
                except Exception as e:
                    # R4 fail-open：探测异常按原路径继续唤起，不静默吞信号
                    self.logger.warning(
                        "admin_monitor",
                        f"{stype}: 前置探测异常（{type(e).__name__}: {e}），"
                        f"按原路径继续唤起",
                        {"record_id": rec.get("id"), "spec": spec},
                    )
                else:
                    if satisfied:
                        self._close_signal_preprobed(rec, stype, spec)
                        continue
            # fix-recovery-path-blockers D2b 在飞互斥守卫（code-review item
            # 82e05894a9b0）：本方法直接 _invoke_administrator，不经 _handle_signal
            # 的「已有在飞 admin run 即跳过」守卫（同 _retry_due_dispatch_failures /
            # _recover_orphaned_dispositions 重派分支的既有豁免形态）。同 spec
            # 任意 signal_type 已有在飞/待派发的 admin run（如 env 阻塞处置正在写
            # STATE/test_scenarios.json）时再唤起，会产生与在飞处置**并行**的
            # 第二个 Administrator run 写同一批状态。为真 → 跳过本次唤起。
            # 与上方终态守卫/前提复核守卫的 mark_escalated+continue 核销范式不同，
            # 本守卫 MUST NOT mark_escalated——源记录保持未消费（写入即待唤起
            # 语义保留），在飞 run 结束后的下一巡检周期由本摄取循环自然重评
            # （再武装路径）；落点必须在 mark_escalated 之前。
            if spec and self._has_active_admin_run_for_spec(spec, records=records):
                # add-arbiter-lane 2.1 互斥守卫核查点①（摄取唤起，bc3c07e8 跨
                # 类型漏配前科逐点核查）：本守卫按 spec 单键宽口径（任意
                # signal_type）匹配 DISPOSITION 记录——arbiter 车道不写 admin
                # DISPOSITION 记录（处置台账独立 .fenix/arbiter_ledger.jsonl），
                # admin 摄取唤起与在飞 arbiter run 的互斥由 arbiter 侧单飞队列
                # 自治；反向（admin 在飞时 arbiter 是否插手）由触发面咽喉层
                # dedup 自治。两车道互不吞并发记录 = 核查确认无需扩大匹配面，
                # arbiter 类型无需纳入本守卫（纳入反是误扩：处置权独立）。
                self.logger.warning(
                    "admin_monitor",
                    f"{stype}: 已有在飞处置，跳过本次摄取唤起 '{spec}'"
                    f"— fix-recovery-path-blockers D2b"
                    f"（记录未消费，在飞 run 结束后自然重评）",
                    {"record_id": rec.get("id"), "spec": spec},
                )
                # 比照 _handle_signal D2b 路径（code-review item 64cd854cebbb）
                # 补写 result="skipped" 说明性处置留痕：无 admin_run_id，
                # _merge_admin_runs 对无 admin_run_id 的记录跳过归并，不会伪造
                # 「在飞 run」；DISPOSITION 不参与 unhandled_for 节流，不阻断
                # 重评。本路径无 _handle_signal 的冷却锚点兜重复，逐巡检周期都会
                # 重捞未 escalated 的源记录——同一源记录只补痕一次（记忆集按
                # store 记录 id 去重，getattr 惰性初始化同 _fixture_project_memo
                # 先例，兼容 __new__ 半初始化实例），后续命中仅留日志。
                memo = getattr(self, "_family_intake_mutex_skip_memo", None)
                if memo is None:
                    memo = self._family_intake_mutex_skip_memo = set()
                # 容量封顶（比照 DAEMON_ERROR_FP_MEMORY_LIMIT 姊妹 memo 惯例，
                # code-review item 2a34dfb74710）：长驻 daemon 下互斥跳过逐条
                # 累积从不淘汰会无界增长；set 无序、防重语义只需近窗口，超限
                # 整体清空即可（被清 id 最多多补一次 skipped 留痕，无正确性影响）。
                if len(memo) > DAEMON_ERROR_FP_MEMORY_LIMIT:
                    memo.clear()
                if rec.get("id") not in memo:
                    memo.add(rec.get("id"))
                    # 字段拼装/异常留痕收敛到 _persist_skipped_disposition
                    # （item 4d50570fd394）：signal_type/severity/description
                    # 均源自 rec（stype == rec.get("signal_type")），兜底形态
                    # 经显式传参原样保留，action_taken 文案不变。
                    self._persist_skipped_disposition(
                        rec,
                        (
                            "已有在飞 admin run，跳过本次摄取唤起"
                            "（fix-recovery-path-blockers D2b 互斥守卫）——"
                            "实际未派发，源记录未消费，在飞处置完成后"
                            "由摄取循环自然重评"
                        ),
                        spec=spec,
                        severity=rec.get("severity")
                        or SIGNAL_SEVERITY.get(stype, "major"),
                        description=rec.get("description")
                        or SIGNAL_RECOMMENDATION.get(stype, ""),
                        error_context={"record_id": rec.get("id"), "spec": spec},
                    )
                continue
            # code-review 9e031d3e7c7f：缺 description 的兜底文案不再用三元链
            # 硬编码——三元链仅覆盖 family_explosion/dispatch_stalled/
            # inconclusive_loop，其余存储型信号（mergeback_wip_overlap/
            # stash_pop_conflict/verify_uniform_failure 等）会误落
            # 「AI 起草验证契约请求（UI 手动触发）」文案，与信号语义完全不符。
            # 改按 SIGNAL_RECOMMENDATION 表推导；表外类型用中性兜底。
            signal = self._make_signal(
                stype,
                spec,
                rec.get("description")
                or SIGNAL_RECOMMENDATION.get(stype)
                or f"存储信号 {stype}（记录缺 description，处置方向见 evidence）",
                rec.get("evidence") or "拦截详情见 pm_engine 日志",
            )
            signals.append(signal)
            # fixture 项目抑制（alert-noise-governance 5.1）：mark escalated
            # （消费掉「写入即待唤起」语义，防每轮重复摄取与重复 INFO），
            # 但不创建 admin run；记录本身保留可查（5.2 不删除）。
            if self._fixture_invocation_suppressed(signal):
                marked = self.store.mark_escalated(rec.get("id"))
                if not marked:
                    # 留痕：mark 未命中意味着该记录下一 tick 会被重捞，可能形成重复唤起
                    self.logger.warning(
                        "admin_monitor",
                        f"{stype}: mark_escalated 未命中记录 id={rec.get('id')}"
                        f"（spec={spec}），该记录可能被反复摄取",
                    )
                continue
            self.logger.warning(
                "admin_monitor",
                f"{stype}: invoking Administrator for '{spec}'",
                {"signal": signal},
            )
            # code-review item 7bb7bdf118df：mark_escalated 挪到唤起返回之后。
            # _invoke_administrator 在信号死法冷却 / 秒挂冷却 / 夜间断窗三条
            # 跳过路径返回 False（实际未派发）——此时不消费「写入即待唤起」
            # 语义，下一巡检周期该存储型信号可被重捞重评，跳过路径 skipped
            # 处置文案所称「冷却到期/下一轮检测循环自然恢复」由此成真（与
            # 上方在飞互斥守卫「源记录未消费，由摄取循环自然重评」同语义）。
            # 返回 None（正常投递 / agent_runner 缺失升级 / 守卫拒写，均已
            # 留痕）才 mark 核销——唤起过程异常由 _invoke_administrator 外层
            # 通用兜底吞掉并返回 None，mark 照常，保持「异常中止不重复唤起」
            # 的既有防重约定。
            if self._invoke_administrator(signal, rec) is not False:
                marked = self.store.mark_escalated(rec.get("id"))
                if not marked:
                    # 留痕：mark 未命中意味着该记录下一 tick 会被重捞，可能形成重复唤起
                    self.logger.warning(
                        "admin_monitor",
                        f"{stype}: mark_escalated 未命中记录 id={rec.get('id')}"
                        f"（spec={spec}），该记录可能被反复摄取",
                    )
        return signals

    def _make_signal(self, signal_type: str, spec, description: str, evidence) -> dict:
        # add-human-adjudication-choices 2.7 桶 0 确认：本监视器发射的
        # stale_code / transient_break_storm / run_infra_failure / run_cancelled
        # 属桶 0（系统级/自动收敛信号， Administrator 无操作杠杆或走内部处置），
        # 裁决注册表（core.dashboard.data.adjudication_choices）不覆盖——
        # 本构造器不注入 ``choices`` 键，前端告警区对其保持「知道了」形态。
        # 桶 2 信号的 choices 注入在各发射点（family._send_human_escalation_alert
        # 中心接线 / token_budget / mergeback），不经本路径。
        # 归一：多路径复用 _make_signal 注入 evidence，结构化值（dict/list）会在
        # 此处直接进 prompt（str.replace）→ TypeError，故在信号构造点先序列化为
        # JSON 串（与 admin_store._coerce_evidence 同口径，双保险）。
        if evidence is not None and not isinstance(evidence, str):
            try:
                evidence = json.dumps(evidence, ensure_ascii=False)
            except (TypeError, ValueError):
                evidence = str(evidence)
        return {
            "signal_type": signal_type,
            "spec": spec,
            "severity": SIGNAL_SEVERITY.get(signal_type, "major"),
            # add-provider-validation-alert-governance 4.1：根因标签由产生方在
            # 入账时标注——本工厂按封闭映射注入；映射外类型 cause=None（读侧
            # 容错 unknown，不臆造枚举值）。发射点可后续覆盖（如 provider_ref_
            # invalid 由加载路径直接标 model-chain，不经本工厂）。
            "cause": SIGNAL_CAUSE_MAP.get(signal_type),
            "description": description,
            "evidence": evidence,
            "recommended_action": SIGNAL_RECOMMENDATION.get(signal_type, ""),
        }

    def _inflight_scenario_kinds(self, spec: str | None) -> set[str]:
        """在途场景 kind 集按执行 kind 原样统计（evo-add-scenario-serve-consistency-preflight 2.1）。

        读 ``verify-progress/<spec>/test_scenarios.json``，口径与验证执行期
        serving.py:960 完全一致（``str(sc.get("kind", "web"))``，缺失 kind
        缺省 web）。文件缺失/不可解析/根非数组 → 空集（调用方退化为 serve/
        start 存在性判定）。只读探测：任何异常按空集处理，不落盘不抛出。
        """
        if not spec:
            return set()
        path = (
            Path(self.project_root) / ".fenix" / "verify-progress" / str(spec)
            / "test_scenarios.json"
        )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return set()
            return {str(sc.get("kind", "web")) for sc in data if isinstance(sc, dict)}
        except Exception:  # noqa: BLE001 — 只读探测，缺失/损坏一律按空集
            return set()

    def _preprobe_signal_satisfied(self, stype: str, spec: str | None = None) -> bool:
        """只读探测：PREPROBE_SIGNAL_TYPES 内请求型信号的诉求是否已被满足。

        evo-signal-preprobe-handled-writeback R2：全部谓词只读——仅检查目标
        产物/配置的存在性，不写项目文件、不触发构建或网络访问。探测谓词与
        诉求满足是同一事实（段/文件/配置已存在），语义等价故可免唤起。
        返回 False = 诉求未满足（调用方照常唤起）；异常由调用方 fail-open。

        evo-add-scenario-serve-consistency-preflight 2.1：verify_contract_missing
        的满足判定从「契约可解析」收紧为「serve 段存在或 commands.start 非占位
        （OR），且能力可覆盖在途场景 kind 需求」——2026-10-10 事故形态：契约
        可解析但无 serve 能力，三条在途信号被批量 pre-probe 错误闭环。能力缺口
        未补齐 → False，信号保持 open 走正常唤起。``spec`` 形参承载在途场景
        kind 统计的定位（调用方持 rec/spec 直传；缺省 None 时 kind 集按空集
        退化，判定同文件缺失形态）。
        """
        if stype in ("verify_regression_missing", "verify_contract_missing"):
            # 复用契约装载做存在性判断（缺文件/解析失败返回 None，本身不落盘、
            # 不执行脚本）；logger 传 None 防测试替身缺方法——装载器的 warning
            # 仅提示性，探测路径不需要它。
            from .verify_contract import load_verify_contract

            contract = load_verify_contract(self.project_root, None)
            if contract is None:
                return False
            if stype == "verify_regression_missing":
                # 共用分支语义不变：regression 段存在性（缺段 regression=None）
                return contract.regression is not None
            # ── verify_contract_missing：serve/start 能力覆盖判定（本 SPEC）──
            from core.verify_engine.scenario_static_check import start_fallback_valid

            kinds = self._inflight_scenario_kinds(spec)
            if kinds and kinds <= {"cli"}:
                # 纯 cli 在途场景集：执行期为无实例形态（serving.py 纯 cli 白名单，
                # serve/ready 全省），不消费 serve/start 能力——契约可解析即诉求
                # 满足（proposal 兜底条款：纯 cli + 无 serve 契约维持合法）。
                return True
            # api/web 在途（或 kind 集空 = 文件缺失/不可解析，退化为存在性判定）：
            # serve 段存在或 commands.start 非占位（OR，口径同 serving.py:1098-1099
            # 哨兵）——二者任一有效即执行期可兜底，能力缺口未补齐不 auto-resolve。
            start_cmd = str(self._get_config("commands.start", "") or "")
            return contract.serve is not None or start_fallback_valid(start_cmd)
        if stype == "build_artifact_paths_missing":
            paths = self._get_config("worktree.build_artifact_paths", None)
            if paths:
                return True
            # 「确无产物」亦属已裁决（SIGNAL_RECOMMENDATION 明确不得用路径
            # 留空冒充已裁决——has_build_artifacts=false 是唯一合法结案形态）
            return self._get_config("worktree.has_build_artifacts", None) is False
        return False

    def _close_signal_preprobed(self, rec: dict, stype: str, spec: str) -> None:
        """前置探测通过即闭环（evo-signal-preprobe-handled-writeback R3/R6）。

        mark_signal_handled（handled=true）+ 同步 mark_escalated——摄取过滤
        只看 escalated，缺此步记录下一 tick 会被重捞、每周期重复探测并重复
        追加留痕；与既有终态守卫/前提复核守卫 mark_escalated+continue 同范式。
        再追加 result=resolved 处置留痕（无 admin_run_id——_merge_admin_runs
        对无 admin_run_id 的记录跳过归并，不会伪造「在飞 run」；先例同冷却
        跳过留痕）。留痕失败不阻断闭环本身（handled/escalated 已落）。
        """
        handled = self.store.mark_signal_handled(rec.get("id"))
        escalated = self.store.mark_escalated(rec.get("id"))
        try:
            self.store.append(
                {
                    "kind": DISPOSITION,
                    "signal_type": stype,
                    "spec": spec,
                    "severity": rec.get("severity")
                    or SIGNAL_SEVERITY.get(stype, "major"),
                    "description": rec.get("description")
                    or SIGNAL_RECOMMENDATION.get(stype, ""),
                    "action_taken": (
                        "pre-probe auto-resolve：前置探测通过、诉求已满足、免唤起"
                        "（evo-signal-preprobe-handled-writeback）"
                    ),
                    "result": "resolved",
                }
            )
        except Exception as e:
            self.logger.error(
                "admin_monitor",
                f"{stype}: 前置探测闭环留痕写入失败（id={rec.get('id')}）：{e}",
                {"record_id": rec.get("id"), "spec": spec},
            )
        self.logger.info(
            "admin_monitor",
            f"{stype}: 前置探测通过、诉求已满足、免唤起"
            f"（handled={'ok' if handled else '未命中'}，"
            f"escalated={'ok' if escalated else '未命中'}）",
            {"record_id": rec.get("id"), "spec": spec},
        )

    def _detect_repeated_failures(self, now: float) -> list:
        """窗口内同 spec 失败 run ≥ 阈值。

        扫描 .fenix/runs 顶层 ∪ archive/ 统计失败 run，不依赖当轮状态表
        （specs）。
        """
        from core.agent_runner.harness import HARNESS_CLI_UNAVAILABLE_MARKER

        signals = []
        window = REPEAT_FAILURE_WINDOW_MINUTES * 60
        cutoff = now - window
        runs_dir = self.project_root / ".fenix" / "runs"
        if not runs_dir.is_dir():
            return signals
        # 双源候选（对齐 _check_api_round_stall_escalated 的「顶层 ∪ archive」
        # 口径）：终态失败 run 一收尾即被 runs_retention_check（约 300s 一拍，
        # _RETENTION_ARCHIVABLE_STATUSES 含 error）移入 archive/——只扫顶层
        # 会把 30 分钟窗口实际压窄到约一个保留周期（≈5 分钟），常见「失败间隔
        # 数分钟」场景永远凑不满阈值（repeated_failures 假阴性）。归档 rename
        # 保留 mtime，既有 cutoff 窗口过滤对归档源语义不变；archive/ 不存在时
        # pathlib glob 返回空序列不抛错。
        try:
            files = sorted(runs_dir.glob("*.jsonl")) + sorted(
                (runs_dir / "archive").glob("*.jsonl"))
        except OSError:
            return signals

        per_spec: dict = {}
        seen_stems: set = set()
        for p in files:
            # stat 守卫（code-review item 57cb3554af55）：glob 与 stat 之间
            # .fenix/runs 会被 runs 保留清理并发删除/归档（archive/），文件被
            # 移走时 p.stat() 抛 FileNotFoundError/OSError——run_once 对
            # _detect 规则链无兜底 try，任一异常即中断当轮全部信号检测与后续
            # code-review/self-review 检查点。跳过消失的文件，与同文件
            # _has_recent_spec_run / _has_recent_progress 的既有保护对齐。
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                continue
            # 顶层与 archive 同名并存（归档移动的瞬时窗）按 stem 只折叠一次
            # （对齐 _check_api_round_stall_escalated 的 folded_stems），防
            # 同一失败 run 双计凑阈值。置 mtime 过滤之后：顶层副本在 stat/
            # mtime 间被并发移档消失时不占坑，本轮仍可由归档副本入账。
            if p.stem in seen_stems:
                continue
            seen_stems.add(p.stem)
            # orphaned-state-probe-calibration：失败计数 MUST 用失败前缀子集
            # （_RUN_PREFIXES），不能随归一默认改用全量前缀——否则 planner-/
            # test- 失败 run 会被纳入 3 次/30 分钟计数、产生新告警类别
            # （design 1 拆分：计数口径除 repair- 的显式补入外不得变化）。
            spec = self._spec_from_run_id(p.stem, _RUN_PREFIXES)
            if not spec:
                continue
            if self._run_terminal_status(p) != "error":
                continue
            # add-dispatch-precheck-true-fallback 2.3：harness binary 缺失归因
            # （[harness-cli-unavailable]）的失败不计入重复失败计数——确定性
            # 环境缺陷不是「重复失败」升级信号要放大的对象（与模型链不可用
            # 同款豁免面），处置走对应归因告警与 PATH 自愈链。
            if HARNESS_CLI_UNAVAILABLE_MARKER in self._run_terminal_error_text(p):
                continue
            per_spec.setdefault(spec, 0)
            per_spec[spec] += 1

        for spec, count in per_spec.items():
            if count >= REPEAT_FAILURE_THRESHOLD:
                signals.append(
                    self._make_signal(
                        "repeated_failures",
                        spec,
                        f"'{spec}' 在 {REPEAT_FAILURE_WINDOW_MINUTES} 分钟内出现 {count} 次失败 run",
                        f"最近失败 run ≥{REPEAT_FAILURE_THRESHOLD}（{count} 次），窗口 {REPEAT_FAILURE_WINDOW_MINUTES} 分钟",
                    )
                )
        return signals

    def _detect_flapping(self, specs: dict, now: float) -> list:
        """窗口内 ready↔implementing 切换 ≥ 阈值。

        依赖 .fenix/admin_state_history.json 中本监视器各周期记录的状态变更历史
        （每次检测把当前快照与上次对比，状态变化才追加一条）。
        """
        self._update_history(specs, now)
        history = self._load_history()
        window = FLAPPING_WINDOW_MINUTES * 60
        cutoff = now - window
        signals = []
        for spec, rec in history.items():
            changes = rec.get("changes") if isinstance(rec, dict) else None
            if not changes:
                continue
            # code-review item f67ba8199742：历史文件被手工编辑或旧版本格式
            # 残留时元素可能为标量/dict，直接取 c[0]/c[1] 会 TypeError 并中断
            # 当轮全部信号检测——形状不合法（非二元 list/tuple、时间戳非
            # 数值，或 code-review f9814702b128 补的状态值非字符串——下方
            # seq 的 join 对非 str 元素同样 TypeError）的条目跳过。
            in_window = [
                c
                for c in changes
                if isinstance(c, (list, tuple))
                and len(c) == 2
                and isinstance(c[0], (int, float))
                and isinstance(c[1], str)
                and c[0] >= cutoff
            ]
            if len(in_window) < 2:
                continue
            # code-review 4fb31d5c2719：changes 条目本身即一次切换事件
            # （_update_history 仅在状态变化时追加，首见建档不追加），
            # 切换次数直接按窗口内条目数计；原 len-1 为差一错误，
            # 实际需 4 次切换才达阈值 3，比宣称灵敏度低一档。
            transitions = len(in_window)
            if transitions >= FLAPPING_THRESHOLD:
                seq = " → ".join(c[1] for c in in_window[-FLAPPING_THRESHOLD:])
                signals.append(
                    self._make_signal(
                        "flapping",
                        spec,
                        f"'{spec}' 在 {FLAPPING_WINDOW_MINUTES} 分钟内 ready↔implementing 切换 {transitions} 次",
                        f"状态序列: {seq}",
                    )
                )
        return signals

    def _detect_stuck(self, specs: dict, now: float) -> list:
        """implementing/testing 超阈值无 run 进度。

        stuck-signal-hygiene：在既有「文件 mtime 判据」上叠加两道反证——
          D1 进程存活反证：该 spec 存在登记在跑且进程存活的 run
            （AgentRunner.running_run_ids()，进程表为真相）→ 直接跳过。
            转录文件停止增长（mtime 超出宽限）但 agent 子进程仍存活的边界
            场景不再误报；hang 场景（进程存活但无输出）由 run_timeout_seconds
            超时兜底，不判 stuck。
          D3 处置后静默期：最近一条 result∈{resolved, partially-resolved}
            处置距 now < stuck_silence_minutes → 跳过（处置成功后的短期
            复发不产信号）；result=escalated 不静默（人工处置是唯一出路）。
        """
        signals = []
        # 容错读取与 _cfg_float 风格统一（同 _detect_orphaned_state）：值由
        # get_admin_config 预归一，此处防直读脏配置时巡检中断。
        threshold_minutes = self._cfg_float(
            "stuck_threshold_minutes", DEFAULT_STUCK_THRESHOLD_MINUTES
        )
        grace_minutes = max(STUCK_GRACE_MINUTES, self.interval_minutes * 2)
        silence_minutes = self._cfg_float("stuck_silence_minutes", 120)
        # D1：进程存活反证数据源——agent_runner 存在时取「进程仍存活」的
        # run_id 集（_running_agents 进程表为真相）；None（CLI/测试态）→
        # 跳过本检查、退回文件活跃度判据。延迟获取：轮内只算一次。
        running_ids = None
        if self.agent_runner is not None:
            try:
                running_ids = set(self.agent_runner.running_run_ids() or [])
            except Exception as e:
                # 进程表读取异常不阻断巡检：退回文件判据（与其余检测路径同容错）
                self.logger.warning(
                    "admin_monitor",
                    f"running_run_ids() 读取失败，退回文件判据: {e}",
                )
                running_ids = None
        for name, entry in specs.items():
            status = entry.get("status")
            if status not in ("implementing", "testing"):
                continue
            # 人工冻结/暂停豁免（code-review item a1cab4f7bb6c）：有意等待态
            # （结构化 frozen 字段 / 历史 error 文本 'frozen:' 前缀 / 「用户指令」
            # 子串，三重判据单点 _is_intentionally_paused）不产生 stuck 信号、
            # 不自动升级 Administrator，与 _detect_blocked_stuck 同判据——此前本
            # 路径完全不检查冻结，legacy 文本冻结的 implementing/testing spec 会
            # 被持续判 stuck 并自动唤起。
            if _is_intentionally_paused(entry):
                self.logger.debug(
                    "admin_monitor",
                    f"Skipping stuck for intentionally-paused SPEC '{name}'",
                )
                continue
            # 取消保持豁免（fix-cancel-holdstate-recovery D5）：人工取消的
            # hold spec 是有意等待态，不产生 stuck 信号、不自动升级
            # Administrator（自动升级可能自行复位，破坏「我来决定何时重派」
            # 的人工决策）。唯一出路是显式复位（update_spec 携带 status）。
            if entry.get("_cancelled_hold"):
                continue
            # 纯归因停泊豁免（evo-pure-attribution-parking-recovery-guard 补遗，
            # 2026-12-24 add-fenix-obsidian-v1 实弹）：停泊（_frozen_hold 置位且
            # frozen 不在场）是框架有意等待态——无 run 进度是停泊的常态而非卡死，
            # 不产生 stuck 信号、不自动升级 Administrator（否则停泊 spec 每
            # ~160 分钟烧一个 admin run 复诊同一停泊）。与 spec_is_undriven 的
            # 停泊检查（本模块 orphaned/恢复共享判定链）经 spec_is_parked 单点
            # 同源，MUST NOT 在调用点各写一份 _frozen_hold+frozen 组合判定
            # （FROZEN_HOLD_FIELD 段注释）。
            if spec_is_parked(entry):
                self.logger.debug(
                    "admin_monitor",
                    f"Skipping stuck for parked SPEC '{name}'",
                )
                continue
            updated_str = entry.get("updated") or entry.get("created") or ""
            updated = parse_ts(updated_str)  # SPEC-B 批③收拢 parse_ts；None 同路 continue
            if updated is None:
                continue
            elapsed_minutes = (now - updated.timestamp()) / 60
            if elapsed_minutes <= threshold_minutes:
                continue
            # D1 进程存活反证：run_id → spec 归属用 _spec_from_run_id
            # （本模块既有方法，正则 -(?:a|r)\d+ 同时覆盖 attempt 与 -r<n> 瞬态
            # 重试后缀）。run_spec_part（run_files.py）现已经
            # strip_run_id_suffixes（RUN_ID_SUFFIX_RE = (-(?:a|r)\d+)+$）与本方法
            # 同口径剥除 -a<n>/-r<n>（fix-robustness-edge-cases 1.0/1.2），两者
            # 可互换；本处沿用 _spec_from_run_id 仅因其是既有实现且被测试直接
            # 覆盖，非因 run_spec_part 缺陷（旧注释「只剥离 -a\d+」已失效）。
            if running_ids is not None and any(
                self._spec_from_run_id(rid) == name for rid in running_ids
            ):
                self.logger.debug(
                    "admin_monitor",
                    f"Skipping stuck for '{name}': alive run process(es) registered",
                )
                continue
            # 有进度豁免改消费每轮 runs 快照（code-review item cfa277dc36e7，
            # 与 _detect_orphaned_state 共用同一次 glob+stat，判定阈值不变）
            if _runs_activity_recent(
                self._round_runs_activity(), name, now, grace_minutes * 60
            ):
                continue
            # 已入队等待并发槽的豁免（code-review item 8400e0b92e68，与
            # _detect_orphaned_state 2026-09-18 修复的条件④同口径）：testing 态
            # verifier 经处置直通道入队后可在队列中等待并发槽数十分钟（队列老化
            # 最坏 50 分钟 + 在飞 run 剩余时长），期间 run 文件无写活动、无存活
            # 进程，上述守卫链全不豁免 → stuck 照发唤起 Administrator 空转；同
            # 场景 orphaned_state 因 elapsed > stuck 阈值主动让位（hand-off），
            # 两路都不豁免时只剩误报路径。pm_engine 为 None（测试替身/独立组件）
            # 时不判本条件，行为与修复前一致。
            if self.pm_engine is not None and _queued_for_dispatch(self.pm_engine, name):
                self.logger.debug(
                    "admin_monitor",
                    f"Skipping stuck for '{name}': queued for dispatch "
                    f"(waiting for concurrency slot)",
                )
                continue
            # D3 处置后静默期：最近一条成功处置距 now < silence 窗口 → 跳过。
            # result=escalated（升级人工）不匹配 resolved/partially-resolved，
            # 天然不触发静默——人工处置是唯一出路，不得被静默吞掉。
            if silence_minutes > 0:
                disp = self.store.latest_resolved_disposition(name, "stuck")
                if disp is not None:
                    disp_created_str = disp.get("created") or ""
                    disp_created = parse_ts(disp_created_str)  # SPEC-B 批③收拢
                    disp_age_minutes = (
                        (now - disp_created.timestamp()) / 60
                        if disp_created is not None
                        else None
                    )
                    if disp_age_minutes is not None and disp_age_minutes < silence_minutes:
                        self.logger.debug(
                            "admin_monitor",
                            f"Skipping stuck for '{name}': resolved disposition "
                            f"{int(disp_age_minutes)}m ago < silence "
                            f"{int(silence_minutes)}m",
                        )
                        continue
            signals.append(
                self._make_signal(
                    "stuck",
                    name,
                    f"'{name}' 卡在 {status} 超过 {int(elapsed_minutes)} 分钟且无 run 进度",
                    f"updated={updated_str}，阈值 {int(threshold_minutes)} 分钟",
                )
            )
        return signals

    def _detect_merge_streak(self, specs: dict) -> list:
        """_merge_streak 已达熔断阈值仍滞留（merge-back 反复失败）。"""
        signals = []
        threshold = int(self._cfg_float("merge_breaker_threshold", 2))
        for name, entry in specs.items():
            try:
                streak = int(entry.get("_merge_streak", 0) or 0)
            except (TypeError, ValueError):
                continue
            if streak < threshold:
                continue
            status = entry.get("status")
            if status not in ("ready", "implementing", "blocked"):
                continue
            fp = entry.get("_merge_fp") or "unknown"
            signals.append(
                self._make_signal(
                    "merge_streak",
                    name,
                    f"'{name}' merge-back 连续失败 {streak} 次已达熔断阈值仍滞留（{status}）",
                    f"_merge_streak={streak}，指纹={fp}",
                )
            )
        return signals

    def _detect_orphaned_state(self, specs: dict, now: float) -> list:
        """implementing/testing 状态无驱动探测（add-control-plane-silent-failure-guards 4.1）。

        三条件（无活动 run 文件 + 无存活 agent 子进程 + 无待派发）由模块级
        ``spec_is_undriven`` 判定（与 event_bus 恢复出口共用同一口径）；本方法
        在其上叠加「状态停留时长 > admin.orphaned_state_threshold_minutes」
        （缺省 15 分钟，远短于 stuck 的 160 分钟）——状态悬置必须持续超过
        短阈值才判无驱动，避免把刚 reset 的 spec 误报。

        人工冻结（frozen）是有意等待态，与 blocked_stuck 同豁免。

        生命周期阶段（orphaned-state-probe-calibration 1.6 语义澄清）：
          - signal：本方法生成信号即 signal 阶段——description 描述的是检测
            时刻三条件成立 + 状态超短阈值这一**信号阶段**事实；
          - disposition pending / disposition failed / escalated：后续阶段由
            AdminStore 处置记录（kind=disposition 的 status/result 字段）与
            升级告警（kind=escalation）承载，不回写本信号 description——
            阶段差异看记录状态，**不得**声称「同一信号仅一条记录」：冷却
            （_throttled，AdminStore.latest_signal）过期后同信号可再次成条，
            属既有节流语义而非重复告警缺陷（实证 .fenix/logs/fenix-harness.log:17224
            Signal throttled: orphaned_state … (cooldown 15m)）。
        """
        signals = []
        threshold_minutes = self._cfg_float(
            "orphaned_state_threshold_minutes", DEFAULT_ORPHANED_STATE_THRESHOLD_MINUTES
        )
        # stuck 交接阈值整轮不变（code-review item 0f8e29c62bb3）：与上方
        # threshold_minutes 同位循环外提、一次解析整轮复用，不随逐 spec 迭代
        # 重复读配置（该阈值也不可逐 spec 变化）。
        stuck_threshold = self._cfg_float(
            "stuck_threshold_minutes", DEFAULT_STUCK_THRESHOLD_MINUTES
        )
        for name, entry in specs.items():
            status = entry.get("status")
            if status not in ("implementing", "testing"):
                continue
            # 人工冻结豁免：冻结即「等待人工」的显式表达（与 blocked_stuck 同款
            # 三重判据，单点 _is_intentionally_paused，code-review item
            # a1cab4f7bb6c——存量 spec 可能仅以历史 error 文本表达冻结，
            # 结构化字段未迁移时同样豁免）
            if _is_intentionally_paused(entry):
                continue
            # 待 re-merge 载体的豁免（2026-09-17 事故，铁律 4 同款「误判以 ctx 声明
            # 为准」）：``_repair_awaiting_remerge=True`` 的 implementing spec 是
            # **有意等待态**——分支已完整交付、仅剩合并，其唯一消费者是 daemon
            # 重启时的 boot recovery（``recover_interrupted`` 的
            # ``_recovery_remerge_pending``，core/state_machine.py:1143-1151），
            # 该通路是**时间点事件**而非「有待派发」：在 daemon 不重启的正常稳态
            # 下，该 spec 必然满足「无活动 run 文件 + 无存活子进程 + 无待派发」
            # 三条件（本就按此设计），与真正的「无驱动」（控制平面某条路径把 spec
            # 留在运行态却没人驱动）语义相反。若不豁免，每次状态写入后
            # orphaned_state_threshold_minutes（缺省 15 分钟，即常量
            # DEFAULT_ORPHANED_STATE_THRESHOLD_MINUTES）即复发一次告警，且
            # 处置侧对该载体无正确出口（复位 ready 会清空待合并标记、白废已完成的
            # 实现；复位 testing 会把未合并分支的 committed 态当合并态直通验证）、
            # 自动复位 resolve_env_blocked_reset_path 亦因其非 blocked 而不触发，
            # 只能反复空转升级人工。
            # 实证：'evo-merge-back-wip-overlap-gate-575976'（前任 admin 于
            # 2026-09-17T22:59:31Z 置入该载体）在约 8 分钟后的 23:07:30Z 即被本
            # 巡检判为「无驱动」唤起 Administrator 空转——该 8 分钟是实测时间差
            # （elapsed 自 updated 字段起算，与置入时刻不必重合），并非阈值口径，
            # 判停阈值以上述缺省 15 分钟为准。
            # 载体自身「不重启即不被消费」的收敛通道（stale_code_selfheal 仅对
            # 陈旧代码触发，已非普适出口）有待后续 SPEC 补，本处只消除误报。
            if entry.get("_repair_awaiting_remerge"):
                self.logger.debug(
                    "admin_monitor",
                    f"跳过 orphaned_state 探测：'{name}' 为待 re-merge 载体"
                    f"（_repair_awaiting_remerge=True，仅剩合并的有意等待态，"
                    f"由 daemon 重启恢复消费）",
                )
                continue
            # WIP 延迟合回等待载体的豁免（evo-add-wip-defer-merge-retry-consumer
            # 2.3，与上方 _repair_awaiting_remerge 同型）：implementing +
            # _wip_gate_deferred=True 是周期消费者的**有意等待态**——唯一消费者
            # 是 daemon 主循环的 merge-only 自动重试（120 秒节拍，远短于本探测
            # 的 15 分钟缺省阈值，「WIP 清了自动合回」是默认路径）。等待期内
            # （未超限：计数 < WIP_DEFER_MAX_ROUNDS 且窗口
            # < WIP_DEFER_WINDOW_MINUTES，与 queue.py 同一常量口径）豁免：若不
            # 豁免，15 分钟后 orphaned_state major 照发召唤 Administrator，与
            # 「admin 仅处理真冲突与超限降级」的目标矛盾，且其处置复位
            # implementing→ready 会与周期消费者的状态守卫相撞。超限降级后
            # 豁免**自动失效**：标志保留、本探测恢复兜底，与
            # mergeback_wip_defer_stuck 降级告警汇合指向人工。
            if entry.get("_wip_gate_deferred"):
                try:
                    _wip_count = int(entry.get("_merge_retry_count", 0) or 0)
                except (TypeError, ValueError):
                    _wip_count = 0
                # 等待起点解析（code-review 4242f060d0e9）：first_at 缺失/非法
                # 时改用 entry 的 updated/created 时间戳兜底作等待起点近似，
                # 不再回退 now——回退 now 使窗口超限判据 (now-first_at)/60 恒
                # 为 0，若 _merge_retry_count 亦为 0/缺失（手工编辑 STATE.md、
                # 标志与时间戳解耦的异常残留态），orphaned_state 对该 spec 在
                # 标志存续期间永久豁免（漏报方向，与本文件头「宁多唤起一次也
                # 不掩真阳性」取向相反）。updated/created 亦不可解析即起点
                # 不可考：不豁免、照常探测（保守方向；探测段随后对不可解析
                # 时间戳自会跳过，不产生新风险）。
                _wip_first = entry.get("_merge_retry_first_at")
                _wip_first_f = None
                try:
                    _wip_first_f = float(_wip_first) if _wip_first else None
                except (TypeError, ValueError):
                    _wip_first_f = None
                if _wip_first_f is None:
                    for _wip_ts_key in ("updated", "created"):
                        _wip_dt = parse_ts(entry.get(_wip_ts_key))
                        if _wip_dt is not None:
                            _wip_first_f = _wip_dt.timestamp()
                            break
                _wip_over = _wip_first_f is not None and (
                    (now - _wip_first_f) / 60.0 >= WIP_DEFER_WINDOW_MINUTES
                    or _wip_count >= WIP_DEFER_MAX_ROUNDS
                )
                if _wip_first_f is not None and not _wip_over:
                    self.logger.debug(
                        "admin_monitor",
                        f"跳过 orphaned_state 探测：'{name}' 为 WIP 延迟合回等待"
                        f"载体（_wip_gate_deferred=True，{_wip_count} 轮，"
                        f"周期消费者自动 merge-only 重试中；超限后本豁免自动失效）",
                    )
                    continue
            updated_str = entry.get("updated") or entry.get("created") or ""
            updated = parse_ts(updated_str)  # SPEC-B 批③收拢 parse_ts；None 同路 continue
            if updated is None:
                continue
            elapsed_minutes = (now - updated.timestamp()) / 60
            if elapsed_minutes <= threshold_minutes:
                continue
            # 与 stuck 的交接点（hand-off）：stuck 阈值远高于本信号短阈值，
            # 本信号只覆盖 (orphaned_threshold, stuck_threshold] 的早发现窗口——
            # 超过 stuck 阈值后既有 stuck 检测已覆盖该 spec（repeated 检测表里
            # 它也在），再补发 orphaned_state 只产生双信号/双唤起（实证：
            # 200 分钟无 run 悬置同时命中 stuck 与孤儿两路）。≤ stuck_threshold
            # 时的 orphaned 先于 stuck 触发（4.5 回归场景）。
            if stuck_threshold > 0 and elapsed_minutes > stuck_threshold:
                continue
            # 注入 pm_engine（2026-09-18 修复）：条件 ④「无排队中的派发条目」——
            # 处置直通道 `transition_gate(testing) + verifier 入队` 后条目可在队列
            # 里等并发槽数十分钟，缺此判定则每轮巡检必判「无驱动」并唤起
            # Administrator（本 SPEC 07:55/08:07/08:30 三连误报实证）。pm_engine
            # 为 None（测试替身/独立组件）时不判 ④，行为与修复前一致。
            # 无驱动判定注入每轮 runs 快照与 pgrep 缓存（code-review item
            # cfa277dc36e7）：目录扫描与子进程派生在单轮内各做一次，与
            # _detect_stuck 共用；缺省 None 形态（event_bus/既有测试）行为不变。
            if not spec_is_undriven(
                self.project_root,
                name,
                entry,
                pm_engine=self.pm_engine,
                runs_activity=self._round_runs_activity(),
                pgrep_cache=self._round_pgrep_cache(),
            ):
                continue
            signals.append(
                self._make_signal(
                    "orphaned_state",
                    name,
                    f"'{name}' 处于 {status} 超过 {int(elapsed_minutes)} 分钟无驱动"
                    "（signal 阶段：无活动 run / 无存活子进程 / 无排队中派发条目 / "
                    "无待派发 / 无进程内验证在飞，待"
                    "Administrator 处置；pending/failed/escalated 阶段看处置记录）",
                    f"updated={updated_str}，阈值 {int(threshold_minutes)} 分钟"
                    # code-review item 6afca7da6f16：复用上方 _cfg_float 容错读出的
                    # stuck_threshold（裸 int() 直读 admin_cfg 会在脏配置如 "160m"
                    # 下抛 ValueError 中断整轮检测）。
                    f"（stuck 阈值 {int(stuck_threshold)}"
                    " 分钟远高于此，本信号先于 stuck 捕获）",
                )
            )
        return signals

    def _detect_spec_amendment_inflight(self, specs: dict, now: float) -> list:
        """主树 spec 目录在飞修订周期探测（evo-inflight-spec-amendment-watch 2.1）。

        对有活跃实现 run 的 spec（implementing + 分支锚点在案 + run 文件写活动
        或 worktree agent 进程存活），检测 spec/changes/<spec>/ 相对 merge-base
        在主树出现的新已提交修订——与 merge-back 主链同条件（同一模块级判定
        ``core.worktree_manager.mergeback.detect_spec_amended_inflight``，延迟
        导入防装载环：admin_monitor ← pm_engine ← worktree_manager 顶层互导入
        环；命中路径低频，函数级导入无热路径开销）。命中发 spec_amendment_inflight
        信号，把发现时刻从 merge 时刻提前到修订落地后的一个扫描周期；结局不变
        （相撞仍由预演检出按 rehearsed 链路转 repair，本信号只做早期反馈）。

        去重（2.1）：以 spec+修订提交集合为告警指纹（``spec_amendment_fingerprint``）
        ——同指纹不重复成条（不逐扫描周期轰炸）；主树又落新修订 → 提交集变化 →
        新指纹允许再次成条。``_throttled``（latest_signal 冷却 + unhandled，
        _handle_signal 处）依旧生效，本去重是其上的指纹级补口（orphaned_state
        同款节流语义 + 本 SPEC 要求的指纹维度）。

        静默跳过（关键约束）：run 不在飞（状态非 implementing / 无分支锚点 /
        无 run 写活动且无存活进程）→ 不检测；分支不存在（merge-base 失败/已
        清理）→ 模块级判定返回空列表；检测命令失败/超时同路——均不报错、
        不产信号。分支名取自 spec 记录的 branch 锚点（run/spec 记录为准，
        不自行猜测命名规则）。
        """
        signals = []
        for name, entry in specs.items():
            if entry.get("status") != "implementing":
                continue
            branch = entry.get("branch")
            if not branch or not isinstance(branch, str):
                continue
            # run 在飞判定：run 文件写活动在宽限窗内，或 worktree agent 进程
            # 存活（长工具调用窗口内 run 文件可数分钟不落笔，进程判据兜住——
            # 与 spec_is_undriven 的 ①② 条同源判据，口径不漂移）。判定消费每轮
            # runs 快照与 pgrep 缓存（code-review item 6937d0f31901，与
            # _detect_orphaned_state 同款消费形态）：目录 glob+stat 与 pgrep
            # 子进程派生同轮内与 _detect_stuck/_detect_orphaned_state 共用，
            # 不再逐 spec 重复全量扫描；pgrep 仍惰性派生（run 判据命中即免），
            # 命中缓存后同轮同 spec 幂等（spec_is_undriven 同款写法）。
            if not _runs_activity_recent(
                self._round_runs_activity(), name, now, ORPHANED_RUN_GRACE_SECONDS
            ):
                pgrep_cache = self._round_pgrep_cache()
                if name in pgrep_cache:
                    alive = pgrep_cache[name]
                else:
                    alive = _pgrep_live_worktree(name)
                    pgrep_cache[name] = alive
                if not alive:
                    continue
            try:
                from core.worktree_manager.mergeback import (
                    detect_spec_amended_inflight,
                    spec_amendment_fingerprint,
                )

                commits = detect_spec_amended_inflight(self.project_root, branch, name)
            except Exception as e:
                self.logger.warning(
                    "admin_monitor",
                    f"spec_amendment_inflight 检测异常 '{name}'（静默跳过）: "
                    f"{type(e).__name__}: {e}",
                )
                continue
            if not commits:
                continue
            fp = spec_amendment_fingerprint(name, commits)
            seen = getattr(self, "_spec_amendment_fp_alerted", None)
            if seen is None:
                # 半初始化实例（测试用 __new__ 绕过 __init__）兜底，与
                # _fixture_invocation_suppressed 同款 getattr 形态。
                seen = self._spec_amendment_fp_alerted = {}
            if seen.get(name) == fp:
                continue
            seen[name] = fp
            signal = self._make_signal(
                "spec_amendment_inflight",
                name,
                (
                    f"'{name}' 实现分支在飞期间，主树 spec/changes/{name}/ 出现 "
                    f"{len(commits)} 个新已提交修订（{', '.join(commits)}）——与分支 "
                    f"'{branch}' 对同一 spec 目录的改动存在 merge-back 相撞风险"
                    f"（现行三道闸门只覆盖未提交改动）。结局不变：相撞仍由预演"
                    f"检出并按 rehearsed 链路转 repair。"
                ),
                (
                    f"项目名={self.project_root.name}; spec={name}; "
                    f"branch={branch}; amended_commits={commits}; 指纹={fp}"
                ),
            )
            # code-review item 78eb37d3b06b：成条 ≠ 送达。指纹备忘仍于成条时
            # 预写（同指纹去重在本方法内闭环），但信号还要经 run_once 的
            # _handle_signal 守卫链（节流/冻结/夹具抑制/在飞互斥/落库拒写），
            # 任一命中即丢弃本次唤起——信号携带 ``_amendment_fp_pending``，
            # 由 run_once 在未送达时回滚备忘，冷却过期后同修订提交集合仍可
            # 再次成条（否则告警未送达却被记为已告警，漏报）；送达成功则
            # 备忘照常保留。
            signal["_amendment_fp_pending"] = fp
            signals.append(signal)
        return signals

    def _detect_daemon_errors(self, now: float) -> list:
        """fenix-harness.log：10 分钟窗口内同指纹 ERROR 复现 ≥2 次且最近两次间隔 ≤5 分钟
        → daemon_errors critical signal（daemon-error-escalation D5）。

        无状态每轮巡检重算（读尾部即得，不持久化计数器、daemon 重启安全）；恢复
        靠窗口滑动自然过期（重载成功不写 ERROR，10 分钟后自动归零）。中间被
        INFO/WARNING/其他错误打断不影响同指纹复现计数；单条瞬时错误不升级；
        两条不同错误各 1 次不聚合（指纹不同）。

        alert-noise-governance 治理（3.1/3.2/3.3）：
        - 指纹级重启冷却——daemon 启动后冷却窗内，「已知指纹」（本生命周期
          已升级过，或 admin store 既有 daemon_errors 记录在案——跨重启对账）
          不计满阈值、不产信号不召唤（INFO 留痕冷却决策）；窗后复现或全新指
          纹照常升级。与 _throttled 的关系见常量注释（指纹级补口而非替代）。
        - 同轮孪生/成对指纹合并——同一轮扫描多个指纹同时达阈值时按 fp 聚合
          为一条召唤信号（一次 Administrator run），不再各指纹各召唤一次。

        evo-daemon-errors-selfheal-exemption 1.1/1.2：自愈签名豁免——命中
        ``SELF_HEAL_ERROR_SIGNATURES`` 注册表签名（component 等值+message 前缀，
        _match_selfheal_signature）的 ERROR 序列在升级 append 前跳过（与冷却
        窗/孪生合并/跨日压制分支同层），覆盖窗口复现与跨日同刻两个升级维度；
        只压制升级，不删日志行、不影响上述既有压制路径行为。命中留审计计数
        （get_selfheal_exempt_hit_counts）与逐命中 INFO 留痕。
        """
        log_file = self.project_root / ".fenix" / "logs" / "fenix-harness.log"
        if not log_file.exists():
            return []
        window = DAEMON_ERROR_WINDOW_MINUTES * 60
        max_gap = DAEMON_ERROR_RECURRENCE_MAX_GAP_MINUTES * 60

        by_fp: dict = {}
        # 1.1：逐指纹最近一次 ERROR 原文（日志时序序逐条覆盖 → 末条即最近），
        # 升级时经 _format_error_excerpt 附入信号 evidence（归属提取基底）。
        last_err: dict = {}
        for ts, component, message in self._read_tail_error_entries(log_file):
            fp = _error_fingerprint(component, message)
            by_fp.setdefault(fp, []).append(ts)
            last_err[fp] = (component, message)

        cooldown = DAEMON_ERROR_RESTART_COOLDOWN_MINUTES * 60
        # __new__ 直构（单测）无 _started_at：按「刚启动」处理（冷却窗生效），
        # 与真实 daemon 启动后的首扫行为一致
        in_restart_window = (now - getattr(self, "_started_at", now)) < cooldown

        escalating = []  # [(fp, count, last_str, missing_ts, crossday, excerpt)]
        # 跨日同刻复发判别（evo-add-codefix-conn-error-cooldown 3.1，D6）：
        # 先于逐指纹升级判定独立成判（记忆更新独立于升级与否），命中者绕过
        # 已知指纹冷却窗。
        crossday = self._detect_crossday_recurrence(by_fp)
        for fp, stamps in by_fp.items():
            cd = crossday.get(fp)
            in_window = [t for t in stamps if t is None or (now - window <= t <= now)]
            # 升级第二维度（D6）：跨日同刻复发单次在窗也升级——既有「≥2 次/
            # 10 分钟窗」判定保留为第一维度（cd=None 时语义不变）。
            if cd is None and len(in_window) < DAEMON_ERROR_THRESHOLD:
                continue
            ts_ok = sorted(t for t in in_window if t is not None)
            if cd is None and len(ts_ok) >= 2 and (ts_ok[-1] - ts_ok[-2]) > max_gap:
                continue
            # 已知指纹对账仅服务冷却窗分支（known 只被 known and
            # in_restart_window 消费）——冷却窗关闭后（长驻 daemon 的常态）
            # 不再为每个达阈指纹做全 store 扫描（code-review item e681493f4102）。
            # 跨日同刻复发（cd 命中）不受该冷却压制（3.1），无需对账。
            if not in_restart_window or cd is not None:
                known, source = False, ""
            else:
                known, source = self._daemon_fp_known(fp)
            if known and in_restart_window and cd is None:
                # 冷却命中（3.1）：重启后首扫窗口内的已知指纹不计满、不召唤，
                # INFO 留痕冷却决策；窗后复现照常升级（3.3，冷却仅约束首扫窗口）
                self.logger.info(
                    "admin_monitor",
                    f"daemon_errors 指纹冷却：指纹 {fp[:8]} 为已知指纹"
                    f"（{source}），处于重启后冷却窗（"
                    f"{DAEMON_ERROR_RESTART_COOLDOWN_MINUTES} 分钟）内，"
                    f"不升级不召唤（alert-noise-governance 3.1）",
                )
                continue
            # 自愈签名豁免（evo-daemon-errors-selfheal-exemption 1.1）：命中
            # 注册表签名的 ERROR 序列跳过升级——与既有冷却窗/孪生合并/跨日
            # 压制分支同层的最后一个压制分支，置于冷却窗之后（冷却决策留痕
            # 优先）、升级 append 之前。覆盖两个升级维度（窗口内复现与跨日
            # 同刻复发，design 1：跨日维度的可见度由消费端预算超限降级人工
            # 告警与命中审计计数兜底）。只压制升级：日志 ERROR 行原样保留
            # （本分支零写日志文件）、既有压制路径行为不变（1.2）。命中计数
            # 留痕（实例内计数器+逐命中 INFO 留痕）供审计面区分「已豁免的
            # 自愈链路留痕」与「未豁免真错误」；跨重启归零可接受。
            sig_comp, sig_msg = last_err.get(fp, ("", ""))
            hit = _match_selfheal_signature(sig_comp, sig_msg)
            if hit is not None:
                hits = getattr(self, "_selfheal_exempt_hits", None)
                if hits is None:
                    hits = self._selfheal_exempt_hits = {}
                hits[hit["name"]] = hits.get(hit["name"], 0) + 1
                self.logger.info(
                    "admin_monitor",
                    f"daemon_errors 自愈签名豁免：签名 '{hit['name']}' 第 "
                    f"{hits[hit['name']]} 次命中（指纹 {fp[:8]}），跳过升级"
                    f"不召唤（自愈消费者：{hit['consumer']}）",
                )
                continue
            count = len(in_window)
            last_ts = ts_ok[-1] if ts_ok else None
            last_str = (
                from_epoch(last_ts).isoformat() if last_ts else "无可用时间戳"
            )
            missing_ts = sum(1 for t in in_window if t is None)
            # 六元组末位（1.1）：最近一次同指纹 ERROR 原文摘录，随信号构造
            # 附入 evidence（_make_daemon_error_signal / _merged 消费）。
            escalating.append((
                fp, count, last_str, missing_ts, cd,
                _format_error_excerpt(*last_err[fp]),
            ))

        if not escalating:
            return []
        # 记录指纹上次唤起时间戳（3.1「生命周期内用内存时间戳」）
        # 先 pop 再重插（code-review item bb65224dd314）：对已存在 key 的就地
        # 赋值不刷新插入位次，下方「超限淘汰最早一半」按插入序取队首，会把
        # 近期仍在复现但早插入的活跃指纹先于久未唤起的陈旧指纹误淘——与
        # 跨日记忆 _daemon_fp_last_failure 的同款修复（33042541a50c）保持
        # 同口径：重插使插入序=最近唤起时刻序，淘汰对齐「最早」的真实语义
        # （最近唤起时刻最旧）。
        # 写侧半初始化兜底（code-review item f010bceb9f16）：__new__ 直构
        # （单测）无 __init__ 时直接访问即 AttributeError、中断当轮全部
        # daemon_errors 检测——与同方法姊妹 memo 同款 getattr 就地建空
        # dict（_selfheal_exempt_hits / _daemon_fp_last_failure 先例），
        # 半初始化实例在代码内自愈，测试 fixture 免手工补挂属性。
        escalated_at = getattr(self, "_daemon_fp_escalated_at", None)
        if escalated_at is None:
            escalated_at = self._daemon_fp_escalated_at = {}
        for fp, *_ in escalating:
            escalated_at.pop(fp, None)
            escalated_at[fp] = now
        # 容量上限（code-review item e6516ce88dc9）：与姊妹记忆
        # _daemon_fp_last_failure 同款封顶（DAEMON_ERROR_FP_MEMORY_LIMIT，超限
        # 按插入序淘汰最早一半）——本 dict 此前任何路径都不淘汰，长驻 daemon
        # 遇大量不同骨架的瞬时错误时单调增长（实例内存防无界增长，与跨日记忆
        # 治理口径一致）；「已知指纹」判定（_daemon_fp_known 成员查询）语义
        # 不变，被淘汰的老指纹冷却对账回落 store 既有记录路径（fail-open：
        # 最坏重启冷却窗内多召唤一次）。
        if len(escalated_at) > DAEMON_ERROR_FP_MEMORY_LIMIT:
            for k in list(escalated_at)[: DAEMON_ERROR_FP_MEMORY_LIMIT // 2]:
                escalated_at.pop(k, None)
        if len(escalating) == 1:
            signals = [self._make_daemon_error_signal(*escalating[0])]
        else:
            # 同轮孪生/成对指纹合并（3.2）：一条召唤信号、一次 Administrator run
            signals = [self._make_daemon_error_signal_merged(escalating)]
        # code-review item 28607dce61c1：成条 ≠ 送达（同 78eb37d3b06b 先例）。
        # 指纹备忘仍于成条时预写（上方），但信号此后还要经 run_once 的
        # _handle_signal 守卫链（节流/冻结/夹具抑制/落库拒写/唤起跳过），
        # 任一命中即丢弃本次唤起——信号携带 ``_daemon_fp_pending``（合并信号
        # 聚合本轮全部指纹），由 run_once 在未送达时回滚备忘，重启冷却窗内
        # 复发同指纹仍可再次升级（否则零送达被记成「本生命周期已升级」，
        # 漏报）；送达成功则备忘照常保留。
        for sig in signals:
            sig["_daemon_fp_pending"] = [fp for fp, *_ in escalating]
        return signals

    def get_selfheal_exempt_hit_counts(self) -> dict:
        """豁免命中计数只读副本（evo-daemon-errors-selfheal-exemption 1.1 审计面）。

        Returns: ``{签名名: 本生命周期累计命中次数}``——实例内存计数器，跨重启
        归零可接受（持久审计面由每次命中的 INFO 留痕承载，日志可检索）。
        ``__new__`` 直构（单测）无 ``__init__`` 时返回空表（fail-open）。
        """
        return dict(getattr(self, "_selfheal_exempt_hits", None) or {})

    def _detect_crossday_recurrence(self, by_fp: dict) -> dict:
        """跨日同刻复发判别（evo-add-codefix-conn-error-cooldown 3.1，design D6）。

        保留每指纹最近一次失败终态时刻（记忆 ``_daemon_fp_last_failure``，逐扫
        更新并持久化到 CROSSDAY_FP_MEMORY_REL——evo-fix-crossday-recurrence-
        fingerprint-normalization 2.1，daemon 重启后由 __init__ 加载续用）；新
        失败与上次失败终态时刻跨日差在 24h±5 分钟内即判定跨日同刻复发，返回
        ``{fp: (prev_ts, last_ts)}``（信号构造消费，升级文案与 evidence 注明
        前次时刻）。

        恰发一次语义：记忆更新到本扫最近时刻后，同一 ``last_ts`` 的后续扫描
        不再命中（prev==last 不比）——10 分钟内同指纹不重复升级；新失败到来
        （last_ts > 记忆）才重新判别。本生命周期首见指纹（含重启后记忆文件
        缺失/损坏的降级态）回退对账分两级：先就 tail 窗内的次新条目判跨日差
        （零额外 IO）；仍无命中时对 ≥24h 前做定向检索（2.2，design D3：以
        last_ts 为锚构造窄时间窗，先按轮转文件 mtime 与行前缀缩小范围再
        grep，替代 256KB 尾读窗的 24h 盲区；逐轮预算
        _CROSSDAY_SEARCH_MAX_PER_SCAN 封顶）。

        缺时间戳条目（ts=None）不参与判别（无跨日差可算）；两级回退均未命中
        ——漏判方向 fail-open，与模块取证取向一致。持久化失败仅记日志，不
        影响主扫描。
        """
        memory = getattr(self, "_daemon_fp_last_failure", None)
        if memory is None:
            # __new__ 直构（单测）无 __init__：按空记忆处理并就地建
            memory = self._daemon_fp_last_failure = {}
        hits = {}
        dirty = False
        search_budget = _CROSSDAY_SEARCH_MAX_PER_SCAN
        for fp, stamps in by_fp.items():
            ts_all = sorted(t for t in stamps if t is not None)
            if not ts_all:
                continue
            last_ts = ts_all[-1]
            prev = memory.get(fp)
            if prev is None:
                # 本生命周期首见：先就 tail 窗内次新条目判跨日差（零额外 IO）
                for cand in reversed(ts_all[:-1]):
                    if (
                        abs(last_ts - cand - DAEMON_ERROR_CROSSDAY_PERIOD_SECONDS)
                        <= DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS
                    ):
                        hits[fp] = (cand, last_ts)
                        break
                # tail 窗无前夜条目（重启后常态）：定向检索 ≥24h 前同签名
                if fp not in hits and search_budget > 0:
                    search_budget -= 1
                    cand = self._search_crossday_predecessor(fp, last_ts)
                    if cand is not None:
                        hits[fp] = (cand, last_ts)
            elif last_ts > prev:
                if (
                    abs(last_ts - prev - DAEMON_ERROR_CROSSDAY_PERIOD_SECONDS)
                    <= DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS
                ):
                    hits[fp] = (prev, last_ts)
            if prev != last_ts:
                # 先 pop 再重插（code-review item 33042541a50c）：dict 对已存在
                # key 的就地赋值不刷新插入位次，下方「淘汰最早一半」按插入序取
                # 队首，会把长期活跃（每日复发、持续更新）的老指纹先于一次性
                # 出现后不再复发的陈旧指纹淘汰——跨日记忆丢失后下次复发只能
                # 回退日志尾对账，256KB 尾读窗容不下 24h 前的次新条目，跨日
                # 升级维度静默失效。重插使插入序=最近失败时刻序，淘汰才与
                # 注释「最早」的真实语义（最近失败时刻最旧）重新对齐。
                memory.pop(fp, None)
                memory[fp] = last_ts
                dirty = True
            # 容量上限（防无界增长）：超限淘汰最早一半（dict 保插入序）
            if len(memory) > DAEMON_ERROR_FP_MEMORY_LIMIT:
                for k in list(memory)[: DAEMON_ERROR_FP_MEMORY_LIMIT // 2]:
                    memory.pop(k, None)
                dirty = True
        if dirty:
            # 淘汰后快照落盘：文件体量随 DAEMON_ERROR_FP_MEMORY_LIMIT 有界
            self._persist_crossday_memory(memory)
        return hits

    def _crossday_log(self, level: str, message: str):
        """跨日记忆/检索的留痕通道：logger 缺失或级不存在时静默吞掉。

        观测私有路径——留痕失败 MUST NOT 打断主扫描（半初始化实例、close 后
        的 logger 等测试/关停态均安全）。
        """
        logger = getattr(self, "logger", None)
        if logger is None:
            return
        try:
            getattr(logger, level)("admin_monitor", message)
        except Exception:  # noqa: BLE001 — 留痕失败不影响主扫描
            pass

    def _load_crossday_memory(self) -> dict:
        """加载持久化跨日指纹记忆（evo-fix-…-normalization 2.1，启动时调用）。

        文件缺失/不可解析/形态不符一律降级为空记忆（回退两级日志对账），
        不抛错——观测私有记忆受损 MUST NOT 影响主扫描（规格「记忆损坏时降级
        安全」）。仅同进程单实例写（生产路径仅 daemon 构造一例），与
        pm_engine.infra_breaker 同判：跨进程 flock 防不了各自整文件覆写的
        lost update，实例内 threading.Lock 已覆盖读改写窗口。
        """
        project_root = getattr(self, "project_root", None)
        if project_root is None:
            return {}
        path = Path(project_root) / CROSSDAY_FP_MEMORY_REL
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            self._crossday_log(
                "info", f"跨日指纹记忆文件不可解析，降级为日志回退对账: {e}"
            )
            return {}
        memory: dict = {}
        entries = data.get("memory") if isinstance(data, dict) else None
        if isinstance(entries, dict):
            for k, v in entries.items():
                # 形态不符的条目跳过（部分损坏只弃坏条目，不弃整份记忆）
                if isinstance(k, str) and isinstance(v, (int, float)):
                    try:
                        memory[k] = float(v)
                    except OverflowError:
                        # 损坏记忆文件中的超大整型条目弃坏条目、不弃整份记忆；
                        # isinstance 守卫已排除 str/None 形态，float() 无其余
                        # 可抛异常类型（code-review item 5422628780b6）
                        continue
        return memory

    def _persist_crossday_memory(self, memory: dict):
        """持久化跨日指纹记忆快照（evo-fix-…-normalization 2.1）。写失败仅记
        日志不阻塞。须在调用方完成淘汰后调用（快照=淘汰后记忆，条目数随
        DAEMON_ERROR_FP_MEMORY_LIMIT 有界）。原子替换（mkstemp + fsync +
        os.replace，对齐 pm_engine/infra_breaker._save_state 既有形态）——
        写中途崩溃不留截断 JSON。
        """
        project_root = getattr(self, "project_root", None)
        if project_root is None:
            return
        lock = getattr(self, "_crossday_memory_lock", None)
        if lock is None:
            # __new__ 直构（单测）无 __init__：就地补锁（对象尚未共享时安全）
            lock = self._crossday_memory_lock = threading.Lock()
        path = Path(project_root) / CROSSDAY_FP_MEMORY_REL
        data = {
            "version": 1,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "memory": dict(memory),
        }
        try:
            with lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_str = tempfile.mkstemp(
                    prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False)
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
            self._crossday_log(
                "warning", f"跨日指纹记忆持久化失败（降级内存记忆）: {e}"
            )

    def _search_crossday_predecessor(self, fp: str, last_ts: float):
        """定向检索 ≥24h 前的同签名死亡条目（evo-fix-…-normalization 2.2，
        design D3）。

        以本轮扫描得到的同签名最新时刻 ``last_ts`` 为锚，构造 ``last_ts − 24h
        ± 容差`` 的窄时间窗（±5 分钟 → 分钟粒度行前缀 ≤12 个），先按轮转备份
        mtime 缩小候选集（mtime 早于窗口起点的备份只含更老条目），再 grep -F
        行前缀过滤，逐命中解析核对指纹与秒级窗。检索能力覆盖 ≥24h（受轮转
        备份保留期约束），替代 256KB 尾读窗的盲区；检索成本与命中留痕写
        debug 日志。任何失败（文件缺失/超时/grep 不可用）返回 None——漏判
        方向 fail-open，不影响主扫描。
        """
        project_root = getattr(self, "project_root", None)
        if project_root is None or not last_ts:
            return None
        win_start = (
            last_ts
            - DAEMON_ERROR_CROSSDAY_PERIOD_SECONDS
            - DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS
        )
        win_end = (
            last_ts
            - DAEMON_ERROR_CROSSDAY_PERIOD_SECONDS
            + DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS
        )
        log_dir = Path(project_root) / ".fenix" / "logs"
        # 行前缀窄窗：logger 的 JSON 行键序固定（timestamp 居首），分钟粒度
        # 固定串可被 grep -F 精确匹配（isoformat 的秒/微秒后缀不影响前缀）
        prefixes = []
        cur = math.floor(win_start / 60) * 60
        while cur <= win_end:
            prefixes.append(
                '"timestamp": "'
                + datetime.fromtimestamp(cur, tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M"
                )
            )
            cur += 60
        candidates = []
        total_bytes = 0
        for name in ("fenix-harness.log",) + tuple(
            f"fenix-harness.log.{i}" for i in range(1, _LOG_ROTATION_BACKUPS + 1)
        ):
            f = log_dir / name
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_mtime < win_start:
                continue  # 该备份最后写入早于窗口起点 → 只含更老条目
            candidates.append(str(f))
            total_bytes += st.st_size
        window_desc = (
            f"{from_epoch(win_start).isoformat()}~{from_epoch(win_end).isoformat()}"
        )
        if not candidates:
            self._crossday_log(
                "debug",
                f"跨日回退定向检索：指纹 {fp[:8]} 窗口 {window_desc} 无候选"
                f"日志文件，未命中",
            )
            return None
        cmd = ["grep", "-F", "-h"]
        for p in prefixes:
            cmd += ["-e", p]
        cmd += candidates
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                timeout=_CROSSDAY_SEARCH_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as e:
            self._crossday_log(
                "debug", f"跨日回退定向检索失败（fail-open 漏判）: {e}"
            )
            return None
        hit_ts = None
        sig_lines = 0
        # 字节捕获 + replace 解码：日志可能含非 UTF-8 杂质，严格解码会整批失败
        for line in (res.stdout or b"").decode("utf-8", "replace").splitlines():
            parsed = self._parse_error_line(line.strip())
            if parsed is None:
                continue
            ts_epoch, component, message = parsed
            if ts_epoch is None or not (win_start <= ts_epoch <= win_end):
                continue
            if _error_fingerprint(component, message) != fp:
                continue
            sig_lines += 1
            if hit_ts is None or ts_epoch > hit_ts:
                hit_ts = ts_epoch
        self._crossday_log(
            "debug",
            f"跨日回退定向检索：指纹 {fp[:8]} 窗口 {window_desc} 扫候选文件"
            f" {len(candidates)} 个共 {total_bytes // 1024} KB、同签名 ERROR"
            f" {sig_lines} 条，{'命中 ' + str(from_epoch(hit_ts).isoformat()) if hit_ts else '未命中'}",
        )
        return hit_ts

    def _daemon_fp_known(self, fp: str) -> tuple:
        """指纹是否「已知」（alert-noise-governance 3.1）。

        已知 = 本生命周期内已产生过升级信号（内存时间戳在案），或 admin
        store 存在携带该指纹的 daemon_errors 记录（跨重启对账——store 记录
        无结构化指纹字段，_fp 仅内存传递不落库，故以本模块产出 description
        的稳定文案「指纹 <fp[:8]>」前缀对账）。返回 (known, source)。

        store 读取失败按未知指纹处理（fail-open：冷却缺失的最坏后果是重启
        后多召唤一次，不掩盖真实新故障）。
        """
        if fp in getattr(self, "_daemon_fp_escalated_at", {}):
            return True, "本生命周期已升级过（内存时间戳在案）"
        prefix = fp[:8]
        try:
            for rec in self.store.read_all():
                if rec.get("signal_type") != "daemon_errors":
                    continue
                if f"指纹 {prefix}" in str(rec.get("description") or ""):
                    return True, "store 既有 daemon_errors 记录在案（跨重启识别）"
        except Exception:
            pass
        return False, ""

    def _extract_daemon_signal_spec(self, signal: dict) -> str:
        """daemon 级信号（spec 为空）派发判定前的 spec 归属提取（1.2）。

        只对 DAEMON_ATTRIBUTABLE_SIGNAL_TYPES 白名单类型生效（1.3：跳过语义
        仅适用于具检测循环重发生命周期的 daemon 级信号类型，其余 None-spec
        类型不套用）；从 evidence（1.1 补齐的 ERROR 原文摘录为主基底）做
        「分支名 fenix/<spec>-<时间戳> 正则 + 已知 spec 名直接匹配」双线索
        归属（模块级 _extract_spec_attribution_from_text 单源），任一命中即
        返回 spec 名。evidence 无摘录的存量形态 / 无线索 / 状态读取失败一律
        返回空串——兜底与现状完全一致（1.4）；已有 spec 的信号原样返回自身
        spec（调用方 ``spec or …`` 短路，既有互斥行为不变）。本提取只读，
        不改写信号任何字段。
        """
        spec = signal.get("spec")
        if spec:
            return spec
        if signal.get("signal_type") not in DAEMON_ATTRIBUTABLE_SIGNAL_TYPES:
            return ""
        evidence = signal.get("evidence")
        if evidence is not None and not isinstance(evidence, str):
            try:
                evidence = json.dumps(evidence, ensure_ascii=False)
            except (TypeError, ValueError):
                evidence = str(evidence)
        try:
            known = list(self.state_machine.read_all().keys())
        except Exception:  # noqa: BLE001 — 状态读取失败按无已知 spec 兜底（fail-open）
            known = []
        return _extract_spec_attribution_from_text(evidence, known)

    def _make_daemon_error_signal(self, fp: str, count, last_str, missing_ts,
                                  crossday=None, excerpt=None) -> dict:
        """单指纹 daemon_errors 信号（文案与治理前保持一致，语义回归）。

        ``crossday``（可选，evo-add-codefix-conn-error-cooldown 3.1）：跨日同刻
        复发命中的 (prev_ts, last_ts) 二元组——description 追加复发判定（保留
        「指纹 <fp[:8]>」前缀子串，跨重启已知指纹对账依赖它），evidence 注明
        前次时刻明细。

        ``excerpt``（可选，evo-add-daemon-signal-spec-attribution-dedup 1.1）：
        最近一次同指纹 ERROR 原文摘录（_format_error_excerpt 产物，含组件名、
        截断限长）——附入 evidence 作为 daemon 级信号 spec 归属提取的基底
        （不补则提取恒空、归属能力 no-op）；description 的「指纹 <fp[:8]>」
        前缀子串与 ``_fp`` 判据保持不变。
        """
        crossday_desc = ""
        crossday_evidence = ""
        if crossday is not None:
            prev_ts, _last_ts = crossday
            crossday_desc = (
                "，判定为跨日同刻复发（与上次同指纹失败时刻差≈24 小时），"
                "已绕过已知指纹冷却升级"
            )
            crossday_evidence = (
                f"；跨日同刻复发：前次 {from_epoch(prev_ts).isoformat()}，"
                f"跨日差 {(_last_ts - prev_ts) / 3600:.2f} 小时"
                f"（容差 ±{DAEMON_ERROR_CROSSDAY_TOLERANCE_SECONDS // 60} 分钟）"
            )
        sig = self._make_signal(
            "daemon_errors",
            None,
            f"Fenix Harness 日志同错误（指纹 {fp[:8]}）在 {DAEMON_ERROR_WINDOW_MINUTES} 分钟"
            f"窗口内复现 {count} 次，建议检查根因并重启 daemon" + crossday_desc,
            f"同指纹 ERROR 复现 {count} 次（最近一次 {last_str}"
            + (f"；{missing_ts} 条缺时间戳按窗口内计入" if missing_ts else "")
            + f"）；升级条件：同指纹 ≥{DAEMON_ERROR_THRESHOLD} 次且最近两次间隔"
            f" ≤{DAEMON_ERROR_RECURRENCE_MAX_GAP_MINUTES} 分钟" + crossday_evidence
            # 1.1：原文摘录附 evidence 尾部；缺省 None（存量直构形态）不追加
            + (f"；最近一次 ERROR 原文摘录：{excerpt}" if excerpt else ""),
        )
        # admin-signal-consolidation D1：daemon 级信号（spec=None）的
        # status_hash 回退判据 = 稳定错误指纹（_signal_status_hash 消费，
        # 不落库——signal 字典仅作本次检测的传递载体）。
        sig["_fp"] = fp
        return sig

    def _make_daemon_error_signal_merged(self, escalating: list) -> dict:
        """同轮多指纹合并信号（alert-noise-governance 3.2）。

        description 对每个指纹保留「指纹 <fp[:8]>」文案——跨重启已知指纹对账
        （_daemon_fp_known 对 store 记录的 description 前缀匹配）依赖该子串，
        合并形态下逐指纹仍可命中；evidence 另载各指纹复现明细。

        escalating 元组形态（evo-add-daemon-signal-spec-attribution-dedup 1.1
        扩至六元组）：(fp, count, last_str, missing_ts, crossday, excerpt)——
        excerpt 为该指纹最近一次 ERROR 原文摘录，逐指纹附入 evidence（归属
        提取基底）。
        """
        fp_summary = "、".join(
            f"指纹 {fp[:8]}（复现 {count} 次）" for fp, count, *_ in escalating
        )
        crossday_fps = [
            fp for fp, _, _, _, cd, _ex in escalating if cd is not None
        ]
        crossday_desc = (
            f"（其中指纹 {'、'.join(f[:8] for f in crossday_fps)} 判定跨日同刻"
            "复发，已绕过已知指纹冷却升级）"
            if crossday_fps else ""
        )
        sig = self._make_signal(
            "daemon_errors",
            None,
            f"Fenix Harness 日志同轮 {len(escalating)} 项错误同时达升级阈值（{fp_summary}），"
            f"已合并为一条召唤信号、一次 Administrator run（alert-noise-governance"
            f" 3.2），建议检查根因并重启 daemon" + crossday_desc,
            "；".join(
                f"指纹 {fp[:8]} 复现 {count} 次（最近一次 {last_str}）"
                + (
                    f"；跨日同刻复发：前次 {from_epoch(cd[0]).isoformat()}"
                    if cd is not None else ""
                )
                # 1.1：逐指纹原文摘录（缺省空串不追加，存量直构形态不变）
                + (f"；最近一次 ERROR 原文摘录：{excerpt}" if excerpt else "")
                for fp, count, last_str, _, cd, excerpt in escalating
            )
            + f"；升级条件：同指纹 ≥{DAEMON_ERROR_THRESHOLD} 次且最近两次间隔"
            f" ≤{DAEMON_ERROR_RECURRENCE_MAX_GAP_MINUTES} 分钟",
        )
        # 合并信号的 status_hash 判据 = 全部指纹排序后的稳定拼接（与日志
        # 首现顺序无关：同集合同 hash，沉淀合并语义与单指纹一致）
        sig["_fp"] = "|".join(sorted(fp for fp, *_ in escalating))
        return sig

    @staticmethod
    def _parse_error_line(line: str):
        """解析单行日志为 (ts_epoch|None, component, message)；非 ERROR JSON 行返回 None。

        逐行 JSON 解析（logger 保证单行 JSON、\\n 已转义，多行 traceback 安全）；
        非 JSON 行（旧格式/fixture/traceback 原文）回退 raw 归一化且 timestamp 置
        None——fail-closed 仍计入指纹桶（D6：宁可多告警不漏告警）。timestamp
        缺失/解析失败同样置 None。
        """
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return None, "raw", line
        if not isinstance(entry, dict) or entry.get("level") != "ERROR":
            return None
        ts_epoch = None
        ts = entry.get("timestamp")
        if ts:
            ts_dt = parse_ts(str(ts))  # SPEC-B 批③收拢；失败 None 同路置 None
            ts_epoch = ts_dt.timestamp() if ts_dt is not None else None
        component = entry.get("component") or "unknown"
        message = entry.get("message") or line
        return ts_epoch, component, message

    def _read_tail_error_entries(self, log_file: Path) -> list:
        """seek 尾部回退读 ≤256KB（tasks 3.5），逐行解析 ERROR 条目。

        返回 [(ts_epoch|None, component, message)]（日志时序序）。seek 截断的首行
        丢弃；读取/解码失败返回空列表（检测静默跳过）。
        """
        try:
            # 边界判定（code-review item 96293d84951d 的修正语义）已收敛到
            # _read_tail_lines 单点：完整行起点保留、mid-line 切入丢截断残行
            # （否则同指纹窗口计数少 1，极端情形下升级延迟一轮巡检，漏报方向
            # 与模块 fail-closed 取向相反）。
            first_line_truncated, data = _read_tail_lines(
                log_file, _TAIL_ERROR_READ_BYTES)
        except OSError:
            return []
        entries = []
        lines = data.splitlines()
        if first_line_truncated:
            lines = lines[1:]  # 丢弃 seek 可能截断的首行
        for line in lines:
            line = line.strip()
            if not line:
                continue
            parsed = self._parse_error_line(line)
            if parsed is None:
                continue
            entries.append(parsed)
        return entries

    # ── 信号处理：记录（状态沉淀）+ 节流 + 唤起 ────────────────

    def _signal_status_hash(self, signal: dict) -> str:
        """计算信号的 status_hash（admin-signal-consolidation D1）。

        spec 信号：sha1(spec + status + error + updated)——spec 状态/内容均未变
        即判定「状态未变」→ 沉淀合并；spec 状态/内容变化 → 新 hash → 新建记录。
        spec=None 的 daemon 级信号无 spec 状态可判，status_hash 回退为
        daemon 级判据：sha1("daemon:" + signal_type + 错误指纹)。指纹取自
        _detect_daemon_errors 在信号上携带的稳定 `_fp`（同一错误骨架复现
        指纹稳定）；无 _fp 时回退归一化 evidence/description（仅换行/数字
        /时间戳差异不破坏稳定性）。「显式声明」：daemon 级信号纳入沉淀，
        不以时间桶切割——同 (None, signal_type, 指纹) 仅维护一条记录，
        first_seen 跨多次复发保留首次语义、last_seen 每轮刷新。
        """
        spec = signal.get("spec")
        if spec:
            try:
                entry = self.state_machine.read_one(spec) or {}
            except Exception:  # noqa: BLE001 — 状态读取失败按无状态计算
                entry = {}
            raw = "{}\x00{}\x00{}\x00{}".format(
                spec,
                entry.get("status") or "",
                entry.get("error") or "",
                entry.get("updated") or entry.get("created") or "",
            )
        else:
            fp = signal.get("_fp")
            if not fp:
                fp = _normalize_error_message(
                    signal.get("evidence") or signal.get("description") or ""
                )
            raw = "daemon:{}\x00{}".format(signal.get("signal_type") or "", fp)
        return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

    @staticmethod
    def _signal_record(signal: dict, escalated: bool) -> dict:
        """构造待落库的 signal 记录（_handle_signal 两处 append 共用的字段集）。

        add-alert-self-heal-marking 4.1：经 attach_trigger 统一埋点——
        daemon_errors 等在册类型的 signal 记落 trigger，自愈判定以 trigger
        与注册表双轨识别；未注册类型 attach_trigger 原样返回（无感知）。
        merge_signal 既有 last_seen 复现刷新逻辑不受影响（合并仅改写
        last_seen，不动 trigger）。
        """
        return attach_trigger(
            {
                "kind": SIGNAL,
                "signal_type": signal.get("signal_type"),
                "spec": signal.get("spec"),
                "severity": signal.get("severity"),
                # add-provider-validation-alert-governance 4.1：根因标签随信号
                # 入账（_make_signal 注入 / 发射点直标）；缺席透传 None（读侧
                # 容错 unknown），merge_signal 合并不改写已落盘 cause。
                "cause": signal.get("cause"),
                "description": signal.get("description"),
                "evidence": signal.get("evidence"),
                "recommended_action": signal.get("recommended_action"),
                "escalated": escalated,
            }
        )

    def _instant_fail_gate(self, spec_name) -> tuple:
        """秒挂冷却 spec 作用域门控判定（evo-add-instant-fail-cooldown-full-lane-gate 1.3）。

        仅作用于带 spec 归属的处置唤起：spec 为空（daemon_errors 全局信号，
        spec=null）恒放行 ``(False, 0)`` —— 全局自救通道 MUST NOT 被任一 spec
        的秒挂冷却拦截。与既有 signal-kill 冷却检查同判定口径
        （``agent_runner.is_instant_fail_cooldown``，查询侧到期即先复诵后
        消费）；runner 不可用或判定异常 fail-open 放行（与
        pm_engine._instant_fail_cooled 同构）。

        Returns: ``(cooled, remaining_seconds)``——cooled=True 时 remaining 为
        该 spec 当前冷却剩余秒（向下取整、钳非负），供 INFO 跳过留痕。
        """
        if not spec_name:
            return False, 0
        runner = getattr(self, "agent_runner", None)
        checker = getattr(runner, "is_instant_fail_cooldown", None)
        if not callable(checker):
            return False, 0
        try:
            cooled = checker(spec_name) is True
        except Exception:
            return False, 0
        if not cooled:
            return False, 0
        remaining = 0
        until_fn = getattr(runner, "instant_fail_cooldown_until", None)
        if callable(until_fn):
            try:
                remaining = max(0, int(float(until_fn(spec_name)) - time.monotonic()))
            except Exception:
                remaining = 0
        return True, remaining

    def _fixture_invocation_suppressed(self, signal: dict) -> bool:
        """fixture 标记项目的自动召唤抑制（alert-noise-governance 5.1）。

        监控项目带 fixture:true 标记时，其告警（含 spec 级与 daemon 级全局
        巡检类）为验证噪音——自动召唤 Administrator 只会烧出空转 admin run
        （2026-09-22 实证：夹具噪音点燃 3 笔 admin-global 召唤）。命中即记
        INFO（含错误指纹与抑制原因）并返回 True，由调用点跳过自动召唤。

        落点约束：本判定置于各自动检测路径调用 _invoke_administrator 之前
        （_detect_family_explosion / _handle_signal / _retry_due_dispatch_failures
        / _recover_orphaned_dispositions 四处），MUST NOT 放进
        _invoke_administrator 本体——人工显式触发（run_administrator）与自动
        检测共用该入口，放本体必误伤人工通道（5.1）。抑制只阻断召唤动作，
        MUST NOT 修改/删除告警记录本身（5.2，看板仍可见）。
        """
        # getattr 兜底：半初始化实例（如测试用 __new__ 绕过 __init__）无该
        # 属性时按非 fixture 处理（fail-open，与 _is_fixture_project 同语义）。
        # 判定结果经实例级 TTL 备忘复用（code-review item 9427d41c85ef）：
        # _is_fixture_project 每次 = Registry() 构造 + discover()（YAML 读 +
        # 目录扫描），且对非夹具项目也恒执行并返回 False——巡检周期内每条
        # 信号都重付一次文件 I/O，_retry_due_dispatch_failures 对被抑制记录
        # 不增 retry_count，同一 pending 记录会无限期逐周期重触。夹具标记
        # 实践中静态，TTL 300s 足以覆盖巡检粒度且配置改动最多延迟一个 TTL 生效。
        root = getattr(self, "project_root", None)
        memo = getattr(self, "_fixture_project_memo", None)
        if memo is None:
            memo = self._fixture_project_memo = {}
        key = str(Path(root).resolve()) if root else ""
        hit = memo.get(key)
        now_mono = time.monotonic()
        if hit is not None and now_mono - hit[0] < _FIXTURE_PROJECT_MEMO_TTL:
            is_fixture = hit[1]
        else:
            is_fixture = _is_fixture_project(root)
            memo[key] = (now_mono, is_fixture)
        if not is_fixture:
            return False
        fp = signal.get("_fp")
        self.logger.info(
            "admin_monitor",
            f"fixture 项目抑制自动召唤: signal={signal.get('signal_type')} "
            f"spec={signal.get('spec') or 'daemon'}"
            + (f" 指纹={str(fp)[:8]}" if fp else "")
            + "（项目带 fixture:true 标记，告警为验证噪音；"
            f"人工显式触发不受限 — alert-noise-governance 5.1）",
        )
        return True

    def _handle_signal(self, signal: dict):
        """处理单条信号：状态沉淀记录 + 节流判定 + 唤起 Administrator。

        返回 True 仅当信号通过全部守卫且唤起未被跳过（code-review item
        78eb37d3b06b）；各守卫丢弃路径（节流/冻结/夹具抑制/在飞互斥/
        落库拒写）为裸 return（None = 未送达），invoke 阶段的信号死法冷却/
        夜间断窗跳过同样透传 None（item 05825b6fe4e0），供 run_once 回滚
        spec_amendment_inflight 的指纹备忘。
        """
        spec = signal.get("spec")
        signal_type = signal.get("signal_type")
        status_hash = self._signal_status_hash(signal)

        # info 级信号只沉淀不唤起（add-provider-validation-alert-governance
        # 3.1，design D4）：实现期契约预检降噪的承载半边——info 在
        # HUMAN_SEVERITIES 之外、永不召唤 Administrator；同 spec 一次性由检测
        # 器判定（账本未处理记录在场即不成条），本分支兜底保证即使成条也只
        # merge 沉淀、不进冷却锚点与唤起链。
        if (signal.get("severity") or "").lower() == "info":
            record, _is_new = self.store.merge_signal(
                self._signal_record(signal, escalated=False), status_hash
            )
            if record is not None:
                self.logger.info(
                    "admin_monitor",
                    f"Info signal consolidated (no invocation): {signal_type} "
                    f"for '{spec or 'daemon'}' — 实现期降噪（design D4）",
                )
            return

        # 节流：冷却窗口内同 spec 同类信号已唤起过 / 已有未处理升级告警 → 跳过唤起
        if self._throttled(spec, signal_type):
            record, is_new = self.store.merge_signal(
                self._signal_record(signal, escalated=False), status_hash
            )
            if record is None:
                # 损坏留底拒写：记录未落盘（item 27c156cb5272），无从按
                # 「已沉淀」记日志；拒写已在 store._mutate 记 error，此处静默
                return
            if is_new:
                # 新记录：状态变化后首次节流（冷却期内重触发），保留既有文案
                self.logger.info(
                    "admin_monitor",
                    f"Signal throttled: {signal_type} for '{spec or 'daemon'}' "
                    f"(cooldown {int(self.cooldown_minutes)}m)",
                    {"signal": signal},
                )
            else:
                # 状态未变：仅刷 last_seen，不新增记录、不重复刷 info 日志
                # （admin-signal-consolidation D1：替代逐轮「Signal throttled」刷屏）
                self.logger.debug(
                    "admin_monitor",
                    f"Signal consolidated: {signal_type} for '{spec or 'daemon'}' "
                    f"(first_seen={record.get('created')}, "
                    f"last_seen={record.get('last_seen')})",
                )
            return

        # 人工冻结复查（fix-restart-dual-dispatch S4）：frozen spec 不产生自动
        # 唤起、不落冷却锚点记录——自动巡检对人工决策的每一次探查都是纯 token
        # 浪费，冻结本身即是「等待人工」的显式表达。手动呼叫（invoke_manual）
        # 不经此处，始终响应。
        # code-review item a1cab4f7bb6c：复查判据从仅认 frozen 字段对齐为与
        # _detect_blocked_stuck 同款三重判据（单点 _is_intentionally_paused）——
        # 存量 spec 可能仅以历史 error 文本（'frozen:' 前缀/「用户指令」子串）
        # 表达冻结，结构化字段未迁移时同样是有意等待态，不得自动唤起。
        if spec:
            try:
                _entry = self.state_machine.read_one(spec) or {}
            except Exception:
                _entry = {}
            if _is_intentionally_paused(_entry):
                self.logger.info(
                    "admin_monitor",
                    f"Skipping auto-invocation for intentionally-paused SPEC "
                    f"'{spec}' (frozen field / frozen: prefix / 用户指令) — "
                    f"signal '{signal_type}' dropped, not anchored",
                )
                return

        # 节流通过：先记录 signal（作为本次唤起的冷却锚点），再唤起

        # fixture 项目自动召唤抑制（alert-noise-governance 5.1）：置于唤起
        # 决策（escalated=True 锚点写入）之前；信号仍按沉淀语义入库
        # （escalated=False，不虚报已唤起），告警记录原样可见（5.2），仅召唤
        # 动作被阻断。
        if self._fixture_invocation_suppressed(signal):
            self.store.merge_signal(
                self._signal_record(signal, escalated=False), status_hash
            )
            return

        signal_rec, _ = self.store.merge_signal(
            self._signal_record(signal, escalated=True), status_hash
        )
        # code-review item 4907de93dfb3：损坏留底拒写判别与节流分支同款——
        # merge_signal 返回 (None, False) 说明锚点未落盘，若仍以 signal_rec=None
        # 传入 _invoke_administrator，会被按人工通道语义处理：派发失败升级不带
        # next_retry_at/retry_count（不自动重试）、处置终态不回写信号 handled，
        # 本次自动唤起的后半链路在 store 单点故障下整体降级。记 ERROR 留痕后
        # 按未送达丢弃（裸 return，即本方法 docstring 的「落库拒写」出口）。
        if signal_rec is None:
            self.logger.error(
                "admin_monitor",
                f"Signal anchor persist refused (store write-guard), "
                f"dropping auto-invocation: {signal_type} "
                f"for '{spec or 'daemon'}'（item 4907de93dfb3）",
            )
            return
        # fix-recovery-path-blockers D2b：唤起前与在飞 admin run 互斥——D1 生效后
        # 处置中的 spec 会在冷却窗（缺省 60 分钟）过期后重新成条，无本守卫即产生
        # 与在飞处置**并行**的第二个 Administrator run（写同一批 STATE/
        # test_scenarios.json）。守卫按 spec 单键聚合、覆盖**任意** signal_type
        # （admin 处置的 signal_type 不只有 orphaned_state）。为真 → 跳过
        # 本次唤起（信号仍按既有沉淀/节流语义落 store，不丢痕）并记 WARNING。
        #
        # evo-add-daemon-signal-spec-attribution-dedup 1.2/1.3：daemon 级信号
        # （spec=None，白名单=DAEMON_ATTRIBUTABLE_SIGNAL_TYPES——具检测循环重生
        # 命周期）派发判定前先按 evidence 原文摘录提取 spec 归属再互查，消除
        # 同源阻塞事件与 spec 级信号的双派。提取不到/归属 spec 无在飞 run 时
        # _mutex_spec 退化为 spec 本身，与现状完全一致（1.4 兜底）；既有
        # spec 键互斥分支的日志/留痕文案与字段逐字不动。
        _mutex_spec = spec or self._extract_daemon_signal_spec(signal)
        if _mutex_spec and self._has_active_admin_run_for_spec(_mutex_spec):
            # add-arbiter-lane 2.1 互斥守卫核查点②（即时唤起，bc3c07e8 前科
            # 逐点核查）：同核查点①口径——arbiter run 不落 DISPOSITION 记录、
            # 由 arbiter 单飞队列自治互斥，本宽口径守卫无需纳入 arbiter 类型
            # （确认项留痕，防跨类型守卫漂移复发时此处有据可查）。
            if spec:
                self.logger.warning(
                    "admin_monitor",
                    f"已有在飞处置，跳过重复唤起 '{spec}'（signal {signal_type}）"
                    f"— fix-recovery-path-blockers D2b",
                    {"signal": signal},
                )
                # code-review item 64cd854cebbb：上行 merge_signal 已落 escalated=True
                # 的冷却锚点，本路径实际未派发——不补痕则 store 永久留存「已唤起」
                # 假象，审计/看板失真。比照信号死法冷却路径补写说明性处置记录；
                # result="skipped" 不命中任何 result 消费分支，DISPOSITION 不参与
                # unhandled_for 节流——不阻断在飞处置完成后的自然重评。
                # 字段拼装/异常留痕收敛到 _persist_skipped_disposition
                # （item 4d50570fd394），文案与字段不变。
                self._persist_skipped_disposition(
                    signal,
                    (
                        "已有在飞 admin run，跳过重复唤起"
                        "（fix-recovery-path-blockers D2b 互斥守卫）——"
                        "实际未派发，在飞处置完成后由检测循环自然重评"
                    ),
                    spec=spec,
                )
                return
            # 1.3：daemon 级信号按归属互查命中——跳过本次派发。信号保持未消费
            # （不 mark handled / 不 mark_escalated；上方 merge_signal 冷却锚点
            # 照旧落库、不丢痕），按 _persist_skipped_disposition 既有形态补写
            # result="skipped" 注记（DISPOSITION 不参与 unhandled_for 节流，
            # 不阻断自然重评）：在飞 run 终态后，阻塞 ERROR 持续则同指纹过冷却
            # 窗再升级重发；诉求已被在飞 run 满足则错误止息不再升级（等效
            # pre-probe 闭环）。留痕 spec 记归属 spec（该 spec 的处置历史下可
            # 查），无 admin_run_id 不会被 _merge_admin_runs 误并在飞组。
            self.logger.warning(
                "admin_monitor",
                f"daemon 级信号 {signal_type} 按 evidence 归属 spec "
                f"'{_mutex_spec}'，该 spec 已有在飞 admin run——跳过本次派发，"
                f"{DAEMON_SIGNAL_COVERED_NOTE}"
                "（evo-add-daemon-signal-spec-attribution-dedup 1.3）",
                {"signal": signal, "attribution": _mutex_spec},
            )
            self._persist_skipped_disposition(
                signal,
                (
                    f"daemon 级信号按 evidence 归属 spec '{_mutex_spec}'，"
                    f"该 spec 已有在飞 admin run——{DAEMON_SIGNAL_COVERED_NOTE}"
                    "（evo-add-daemon-signal-spec-attribution-dedup 1.3）："
                    "实际未派发，信号保持未消费，在飞 run 终态后由检测循环"
                    "自然重评"
                ),
                spec=_mutex_spec,
                error_label="mutex-skip",
                error_context={
                    "signal_type": signal_type,
                    "attribution": _mutex_spec,
                },
            )
            return
        self.logger.warning(
            "admin_monitor",
            f"Distress detected, invoking Administrator: {signal_type} for '{spec or 'daemon'}'",
            {"signal": signal},
        )
        # code-review item 05825b6fe4e0：invoke 阶段的信号死法冷却/夜间断窗
        # 跳过（False）同为「未送达」——透传 None，与上方各守卫丢弃路径同
        # 口径，供 run_once 回滚 spec_amendment_inflight 指纹备忘，冷却到期/
        # 断窗结束后同修订提交集合仍可再次成条（is False 严格比对：invoke
        # 其余路径返回 None、测试桩替换的 MagicMock 均不影响既有「已送达」
        # 判定）。
        if self._invoke_administrator(signal, signal_rec) is False:
            return None
        # code-review item 78eb37d3b06b：唯一送达出口——上方各守卫丢弃路径
        # 均为裸 return（None），run_once 据此区分「已唤起」与「被丢弃」。
        return True

    def _throttled(self, spec, signal_type: str) -> bool:
        """冷却窗口内已有同信号记录，或已存在未处理升级告警 → 节流。"""
        if self.store.latest_signal(spec, signal_type, self.cooldown_minutes) is not None:
            return True
        if self.store.unhandled_for(spec, signal_type) is not None:
            return True
        return False

    # ── 悬置强制升级（admin-signal-consolidation D2） ──────────

    def _force_escalate_stalled(self, specs: dict, now: float) -> list:
        """blocked 悬置 ≥ STALLED_ESCALATION_MINUTES → 强制升级真人（突破节流）。

        范围仅限悬置类信号（STALLED_ESCALATION_SIGNAL_TYPES = blocked_stuck +
        ENV 阻塞族）：spec 保持 blocked 状态过久、自动处置通道已被冷却压制——
        冷却意味着「同类信号不重复升级」，完全相同的 blocked 状态在数小时内无
        任何实质处置推进（add-web-ui 悬置 9.5h 事故实证）。其他信号类型维持
        既有 cooldown 节流，不得外溢。

        触发动作 = 直接写一条 kind=escalation（severity critical，注明悬置
        时长与信号首见时间；signal_type 恒为 blocked_stuck 维持消费侧路由
        口径，真实悬置信号类型经 underlying_signal_type 透传），
        **不重新唤起 Administrator**（重唤起即重复烧钱，
        正是 cooldown 要防的）。绕过 latest_signal 冷却，但 MUST 仍受
        unhandled_for 约束：同 spec 已有任一悬置类信号类型的**未处理**人工
        告警时不再重复写，否则每轮巡检新增一条 ESCALATION = 升级风暴。人工
        把告警标 handled 后、状态仍悬置且 ≥2h → 可再次升级（每次人工处理后
        至多一条）。

        悬置时长口径 = now − spec.updated（spec 保持同一 blocked 状态的时长，
        对齐 proposal「blocked 悬置 9.5h」），**不是**信号记录 first_seen
        （后者含 max(cooldown,15) 阈值延迟）。冻结/用户指令暂停豁免与
        _detect_blocked_stuck 同判据（有意等待态不反复催办）。

        返回本次强制升级的 spec 列表（供审计；巡检不消费）。
        """
        escalated_specs = []
        # 入口快照复用（code-review item 41086d72c513，比照 _detect_family_
        # explosion 的 c0df5dd3dbbf 惯例）：本循环内所有记录判定共用同一份
        # read_all() 快照——原先每条悬置 spec 先对悬置族逐类型调 store.
        # unhandled_for（每次全文件读 + LOCK_EX + 全量解析）、再经
        # _stalled_signal_first_and_latest 补一次全库读，合计 O(悬置数×全库)
        # 互斥读；快照过滤后每轮巡检只读一次。循环体内的升级落盘写库不影响
        # 快照判定（本函数与 unhandled_for 均只消费既有记录，同 spec 一轮至
        # 多命中一次，无「读到自身刚写记录」的语义依赖）。
        records = self.store.read_all()
        # 未处理人工告警存在性索引（快照上一次构建）：kind=ESCALATION ∧ 未
        # handled 的 (spec, signal_type) 对集合——存在性语义与逐类型
        # store.unhandled_for 等价（本处 spec 恒非 None，判据为严格相等）。
        # 非 str 的 spec/signal_type（人工修补/外部写入的脏形态）与 str 键
        # 严格相等恒不命中、isinstance 过滤后集合保持可哈希。
        unhandled_pairs = {
            (rec.get("spec"), rec.get("signal_type"))
            for rec in records
            if (
                rec.get("kind") == ESCALATION
                and not rec.get("handled")
                and isinstance(rec.get("spec"), str)
                and isinstance(rec.get("signal_type"), str)
            )
        }
        for name, entry in specs.items():
            if entry.get("status") != "blocked":
                continue
            # 冻结/用户指令暂停豁免与 _detect_blocked_stuck 同判据（有意等待态
            # 不反复催办；三重判据单点 _is_intentionally_paused，code-review
            # item a1cab4f7bb6c）
            if _is_intentionally_paused(entry):
                continue
            updated_str = entry.get("updated") or entry.get("created") or ""
            updated = parse_ts(updated_str)  # SPEC-B 批③收拢 parse_ts；None 同路 continue
            if updated is None:
                continue
            stalled_minutes = (now - updated.timestamp()) / 60
            if stalled_minutes < STALLED_ESCALATION_MINUTES:
                continue
            # 未处理约束：同 spec 已有任一悬置类信号类型的未处理人工告警 → 跳过
            # （unhandled_for 存在性判定改在入口快照的 unhandled_pairs 上内存过滤）
            if any(
                (name, st) in unhandled_pairs
                for st in STALLED_ESCALATION_SIGNAL_TYPES
            ):
                continue
            # 在飞反证（code-review item 765b36c03301）：同 spec 存在在飞/
            # 待派发 admin 处置 run 时跳过本次强制升级——admin 处置耗时不受
            # 时限约束（_recover_orphaned_dispositions 2026-09-18 取证：实测
            # 152 轮/63 分钟，超时≠死亡），120 分钟悬置直接断言「自动通道已
            # 被冷却压制」会在长跑处置正常推进时误发 critical 人工升级。命中
            # 仅 INFO 留痕，待在飞 run 终态后由既有检测循环自然重评。快照
            # 透传（records）免逐候选重读全库（item 41086d72c513 同款口径）。
            if self._has_active_admin_run_for_spec(name, records=records):
                self.logger.info(
                    "admin_monitor",
                    f"Skipping stalled force-escalation for '{name}': admin "
                    f"disposition run still in flight (stalled "
                    f"{int(stalled_minutes)}m, re-evaluated after it finalizes)",
                )
                continue
            # 单点扫描（code-review 0abcbd87e154）：一次遍历同时取「信号首见
            # 时间」与「最新底层信号类型」，不再对每条命中 spec 先后做两次
            # 全量扫描；悬置族过滤条件改动只落 _stalled_signal_first_and_latest
            # 一处。快照透传（item 41086d72c513）免每条命中 spec 再读全库。
            first_seen, underlying = self._stalled_signal_first_and_latest(
                name, records=records
            )
            first_seen = first_seen or updated_str
            # 真实根因透传（code-review d3006f6884e0）：落盘 signal_type 恒为
            # blocked_stuck（按 signal_type 路由的既有消费口径不变），因 ENV
            # 阻塞族悬置而被强制升级时，真实信号类型经 underlying_signal_type
            # 透传（对齐 disposition_signal_hits_auto_reset /
            # fix-manual-invoke-signal-type-passthrough 2.1 约定），并在 evidence
            # 中显式呈现供人工/看板归位。
            self.store.append(
                attach_trigger(
                    {
                        "kind": ESCALATION,
                        "signal_type": "blocked_stuck",
                        "underlying_signal_type": underlying,
                        "spec": name,
                        "severity": "critical",
                        "description": (
                            f"'{name}' 已 blocked 悬置 {int(stalled_minutes)} 分钟"
                            f"（≥{STALLED_ESCALATION_MINUTES} 分钟）未处置，自动通道已被"
                            f"冷却压制，强制升级人工介入"
                        ),
                        "evidence": (
                            f"updated={updated_str}；悬置时长 {int(stalled_minutes)} 分钟；"
                            f"底层信号类型 {underlying}；"
                            f"信号首见 {first_seen}；阈值 {STALLED_ESCALATION_MINUTES} 分钟"
                        ),
                        "action_taken": (
                            "AdminMonitor 强制升级：blocked 悬置超阈值自动转人工"
                            "（突破 cooldown 节流，受未处理告警约束）"
                        ),
                        "recommended_action": (
                            "人工检查该 spec 的 blocked 原因：误置假 spec 则清理/重置；"
                            "确需人工决策则处置后复位或手动更新状态"
                        ),
                    }
                )
            )
            self.logger.warning(
                "admin_monitor",
                f"Stalled block force-escalated to human: '{name}' "
                f"(stalled {int(stalled_minutes)}m ≥ {STALLED_ESCALATION_MINUTES}m)",
            )
            escalated_specs.append(name)
        return escalated_specs

    def _stalled_signal_first_and_latest(
        self, spec: str, records: Optional[list] = None
    ) -> tuple[Optional[str], str]:
        """单次扫描返回 (最早悬置类信号 created, 最新悬置类信号 signal_type)。

        单点助手（code-review 0abcbd87e154：原 _first_signal_time 与
        _underlying_stalled_signal_type 是同一段「read_all + kind=SIGNAL +
        spec 相等 + 悬置族过滤」循环的两个副本，仅聚合方向不同——最早
        created / 最新 created 并取类型；合并为一次遍历后过滤条件改动只落
        此处，消费方 _force_escalate_stalled 对每条命中 spec 不再先后两次
        全量扫描）。records：调用方已持全库快照时透传（item 41086d72c513），
        免每条命中 spec 重复读库；缺省 None 时自读（既有调用形态不变）。

        created 语义（原两函数口径逐字保持）：状态沉淀后 created 保留首次
        语义（first_seen），多轮续报只刷 last_seen——最早一条即「信号首见」，
        最新一条的类型反映当前根因。_force_escalate_stalled 落盘的
        ESCALATION 恒写 signal_type=blocked_stuck，ENV 阻塞族
        （verify_env_blocked/verify_env_inconclusive）悬置的真实类型经
        underlying_signal_type 透传（消费约定见
        disposition_signal_hits_auto_reset）；无悬置族信号记录（或记录无
        created）时 created 为 None、类型回退 blocked_stuck。created 比较
        口径：store 统一生成同格式 UTC ISO 串，字典序即时间序。
        """
        earliest = None
        latest = None
        latest_type = "blocked_stuck"
        for rec in (records if records is not None else self.store.read_all()):
            if (
                rec.get("kind") != SIGNAL
                or rec.get("spec") != spec
                or rec.get("signal_type") not in STALLED_ESCALATION_SIGNAL_TYPES
            ):
                continue
            created = rec.get("created")
            # [fenix-ignore:a39572533269] store 侧 created 恒由 _utcnow_iso() 统一生成（UTC +00:00、微秒精度，无写入方显式传值），同偏移下该格式族字典序与时间序一致，不存在混用格式
            if not created:
                continue
            if earliest is None or created < earliest:
                earliest = created
            if latest is None or created > latest:
                latest = created
                latest_type = str(rec.get("signal_type") or "blocked_stuck")
        return earliest, latest_type

    # ── 派发失败重试巡检（admin-dispatch-failure-escalation D2） ──

    def _retry_due_dispatch_failures(self, now: float) -> int:
        """派发失败升级记录到期重试巡检（admin-dispatch-failure-escalation D2）。

        扫描 kind=escalation ∧ next_retry_at ≤ now ∧ retry_count < 1 ∧
        未 handled 的派发失败记录 → 重建原信号 → 直接调 _invoke_administrator
        重试派发一次（带 _dispatch_retry_id 标记）。

        MUST NOT 经 _handle_signal：节流（latest_signal/unhandled_for，
        见 _throttled）命中刚写的升级记录把重试吞掉；重试直接
        走派发链本身，等价于把「冷却后重试一次原信号」落在派发时刻。frozen
        spec 跳过（同 _handle_signal 冻结语义，人工等待态不自动重试）。
        manual 派发记录不带 next_retry_at，天然不在扫描范围。

        投递前先 bump 既有记录 retry_count 入扫描闸门占锚（code-review
        f286af2d657e：从 executor.submit 到 worker 实际执行 run_administrator
        落 pending DISPOSITION 之间无任何在飞记录，不占锚则下一巡检周期对同一
        条到期记录重复重派 → 并行 Administrator run 写同一批 STATE）；重试失败
        由 _invoke_administrator 内部 bump 既有记录 retry_count（上限
        DISPATCH_RETRY_MAX，不追加新记录，与占锚 bump 同键幂等）；重试成功由
        _invoke_administrator 内部闭环该 spec 的派发失败记录。

        传入 _invoke_administrator 的 signal_rec 取**底层 SIGNAL 记录**而非本
        循环扫描的 ESCALATION 记录（code-review item 9805d5bc3043）：成功侧
        mark_signal_handled / choice 提前收口按 signal_rec id 只匹配
        kind=SIGNAL，传 ESCALATION 恒不命中 → 底层原信号永不回写 handled，
        unhandled_signal_for 持续命中该信号（后续孤儿中断重派 / PTL 重派通道
        对同一信号重复派发）。故重试前按重建信号的 (spec, signal_type) 经
        store.unhandled_signal_for 取回未处理 SIGNAL 记录充当 signal_rec；
        失败侧闭环（bump / _close_dispatch_failures_on_success）以
        signal._dispatch_retry_id 即本 ESCALATION rec id 为键，与 signal_rec
        无关，不受影响。查无（信号已被处置/清除）时回退传 ESCALATION rec
        ——成功侧回写对该 id 本就 no-op，维持现行为。

        挂 run_once 巡检（_force_escalate_stalled 之后、_run_alert_lifecycle
        之前），不新增线程/定时器。返回本次重试派发的记录数（供审计）。
        """
        retried = 0
        for rec in self.store.read_all():
            if rec.get("kind") != ESCALATION or rec.get("handled"):
                continue
            try:
                retry_count = int(rec.get("retry_count") or 0)
            except (TypeError, ValueError):
                retry_count = 0
            if retry_count >= DISPATCH_RETRY_MAX:
                continue
            next_retry_at = rec.get("next_retry_at")
            if not next_retry_at:
                continue
            due = parse_ts(str(next_retry_at))  # SPEC-B 批③收拢；None 同路 continue
            if due is None:
                continue
            if due.timestamp() > now:
                continue
            # frozen spec 跳过：三重判据单点 _is_intentionally_paused（同
            # _handle_signal 唤起前复查），历史 error 文本表达冻结的存量 spec
            # 同样不自动重试（人工等待态语义，见模块级 docstring）
            spec = rec.get("spec")
            if spec:
                try:
                    entry = self.state_machine.read_one(spec) or {}
                except Exception:
                    entry = {}
                if _is_intentionally_paused(entry):
                    self.logger.info(
                        "admin_monitor",
                        f"Skipping dispatch retry for frozen SPEC '{spec}'",
                    )
                    continue
            signal = self._rebuild_dispatch_signal(rec)
            if signal is None:
                continue
            signal["_dispatch_retry_id"] = rec.get("id")
            # fix-recovery-path-blockers D2b 在飞互斥：本路径直接调
            # _invoke_administrator，绕过了 _handle_signal 的「已有在飞 admin
            # run 即跳过」守卫——到期重派若撞上同 spec 已有在飞 admin run（另
            # 一信号类型或人工通道），会与其并行写同一批 STATE/test_scenarios.json。
            # 守卫口径与 _recover_orphaned_dispositions 重派守卫对齐（spec 单键
            # 聚合、任意 signal_type 命中——fix-admin-cross-type-duplicate-
            # dispatch：注释中「另一信号类型或人工通道」的危害至此被真正守住；
            # 本路径无既有 run 可排除，不传 exclude_run_id）。为真 → 跳过本轮
            # 重试，不 bump retry_count（互斥非派发失败，下轮到期仍会重评）。
            # evo-add-daemon-signal-spec-attribution-dedup 1.2/1.3：daemon 级
            # 升级记录（spec=None，如 daemon_errors 派发失败重试）同样先按
            # evidence 归属再互查——否则归属 spec 的在飞 run 收口前，到期重派
            # 会与其并行双开（同源阻塞双派的派发失败重试变体）。spec 键记录
            # （spec or … 短路）行为逐字不变；互斥非派发失败：不 bump
            # retry_count，下轮到期仍会重评；重试车道按既有惯例不落处置痕
            # （同下方 fixture 抑制块「命中仅日志留痕，同互斥守卫不落处置痕」）。
            _retry_mutex_spec = spec or self._extract_daemon_signal_spec(signal)
            if _retry_mutex_spec and self._has_active_admin_run_for_spec(
                _retry_mutex_spec
            ):
                # add-arbiter-lane 2.1 互斥守卫核查点③（到期重派，bc3c07e8
                # 前科逐点核查）：同核查点①口径——arbiter run 不落
                # DISPOSITION 记录、单飞队列自治互斥，本守卫无需纳入 arbiter
                # 类型（确认项留痕）。
                self.logger.info(
                    "admin_monitor",
                    f"Skipping dispatch retry for '{_retry_mutex_spec}' (signal "
                    f"{signal.get('signal_type')}): active admin run already in "
                    f"flight (escalation {rec.get('id')})"
                    + (
                        f"——daemon 级信号按 evidence 归属，"
                        f"{DAEMON_SIGNAL_COVERED_NOTE}"
                        "（evo-add-daemon-signal-spec-attribution-dedup 1.3）"
                        if not spec else ""
                    ),
                )
                continue
            # fixture 项目抑制（alert-noise-governance 5.1）：到期重派同属
            # 自动召唤，跳过（升级记录保留不删除，5.2）；不 bump retry_count
            # ——抑制非派发失败，下轮巡检到期仍会重评（窗内维持阻断）。
            if self._fixture_invocation_suppressed(signal):
                continue
            # 信号死法冷却与夜间断窗/provider 瞬断冻结的预判：两条跳过在
            # _invoke_administrator 内部均声明「非失败路径 MUST NOT 增
            # retry_count」，而下方占锚 bump 已先抬满 retry_count——bump 后
            # 才在其内部命中跳过则配额无回滚，下轮巡检 retry_count >=
            # DISPATCH_RETRY_MAX 永久跳过，断窗/冷却结束后的唯一一次自动
            # 重派静默丢失。与上方互斥/fixture 抑制同款：在 bump 之前
            # continue，不消耗重试配额，下轮到期重评（判定复用
            # _invoke_administrator 既有口径，预判未命中仍由其内部同判定
            # 把关；命中仅日志留痕，同互斥守卫不落处置痕）。
            # 判定谓词单源 _dispatch_precheck_guards（code-review item
            # 052de970a16f）：冷却与下方断窗两预判收编为同一辅助，上方
            # 「复用 _invoke_administrator 既有口径」的注释约定至此落到
            # 共享代码本身，不再靠三处手写同构对齐。
            _sig_spec = signal.get("spec")
            _sig_cooled, _block_reasons = self._dispatch_precheck_guards(signal)
            if _sig_cooled:
                self.logger.info(
                    "admin_monitor",
                    f"Skipping dispatch retry for '{_sig_spec}' (signal "
                    f"{signal.get('signal_type')}): signal-kill cooldown "
                    f"active (escalation {rec.get('id')})",
                )
                continue
            # evo-add-instant-fail-cooldown-full-lane-gate 1.3：秒挂冷却 spec
            # 作用域门控——与上方 signal-kill 冷却预判同点位并列、同款「bump
            # 之前 continue」语义（不消耗重试配额，下轮到期重评，命中仅日志
            # 留痕不落处置痕）；spec=null 全局信号放行（_instant_fail_gate
            # 恒返回 False）。
            _if_cooled, _if_remaining = self._instant_fail_gate(
                signal.get("spec"))
            if _if_cooled:
                self.logger.info(
                    "admin_monitor",
                    f"Skipping dispatch retry for '{signal.get('spec')}' (signal "
                    f"{signal.get('signal_type')}): instant-fail cooldown active, "
                    f"{_if_remaining}s remaining (escalation {rec.get('id')})",
                )
                continue
            # _block_reasons 已由上方 _dispatch_precheck_guards 一并求值。
            if _block_reasons:
                self.logger.info(
                    "admin_monitor",
                    f"Skipping dispatch retry for '{spec or 'daemon'}' (signal "
                    f"{signal.get('signal_type')}): night window/provider "
                    f"break avoidance (escalation {rec.get('id')})",
                )
                continue
            self.logger.warning(
                "admin_monitor",
                f"Dispatch failure retry due: re-invoking Administrator for "
                f"original signal {signal.get('signal_type')} on "
                f"'{spec or 'daemon'}' (escalation {rec.get('id')})",
            )
            # 投递锚（code-review f286af2d657e）：投递前先 bump retry_count 入
            # 扫描闸门（≥DISPATCH_RETRY_MAX）占位，覆盖 executor 饱和时 submit
            # 与 run_administrator 落 pending 之间的无锚窗口。投递失败（引擎
            # 不可用）本就 bump 同一键，终态语义不变；投递丢失（worker 长期
            # 饥饿未执行）不再自动重派，记录停留未处理升级待人工——保守方向：
            # 宁可少重试一次，不可并行 Administrator run 写同一批 STATE。
            # signal_rec 取底层 SIGNAL 记录（见方法 docstring，code-review
            # item 9805d5bc3043）：成功侧 mark_signal_handled 只匹配
            # kind=SIGNAL；查无/查询异常时回退传本 ESCALATION rec（现行为）。
            try:
                signal_rec = self.store.unhandled_signal_for(
                    signal.get("spec"), signal.get("signal_type")
                )
            except Exception as e:
                self.logger.warning(
                    "admin_monitor",
                    f"Dispatch retry: underlying signal lookup failed, "
                    f"falling back to escalation record "
                    f"{rec.get('id')}: {type(e).__name__}: {e}",
                )
                signal_rec = None
            if signal_rec is None:
                signal_rec = rec
            self.store.bump_dispatch_retry(rec.get("id"), DISPATCH_RETRY_MAX)
            self._invoke_administrator(signal, signal_rec)
            retried += 1
        return retried

    # ── 孤儿处置重派（admin-disposition-reschedule） ─────────────

    def _has_active_admin_run_for_spec(self, spec, exclude_run_id=None,
                                       records=None) -> bool:
        """该 spec 是否存在在飞/待派发的 Administrator run（任意 signal_type）。

        fix-recovery-path-blockers D2：守卫口径按 spec 单键聚合、覆盖**任意**
        signal_type（admin 处置的 signal_type 可能是 verify_env_blocked /
        manual-intervention / stuck，不只有 orphaned_state）。委托模块级
        ``_spec_has_active_admin_run``（单一归并实现，勿二次漂移）；判定异常
        fail-open 返回 False 并记 WARNING（守卫故障不阻断恢复路径）。

        exclude_run_id：透传归并本体同名参数——孤儿重派排除「正被孤儿处理的
        中断 run」自身，其 pending 记录是本判定的考察对象，不得把自己误判为
        「已有在飞 run」；仅排除该 run，同 spec 其他（跨类型）在飞 run 仍命中
        （fix-admin-cross-type-duplicate-dispatch：全部派发路径统一 spec 单键
        口径，按 (spec, signal_type) 精确匹配的窄口径方法已收敛删除）。

        records：透传模块级函数同名参数——已持全库快照的调用方（如
        _detect_family_explosion 摄取循环）免每候选一次重复读库。
        """
        return _spec_has_active_admin_run(
            self.store, spec, logger=self.logger, exclude_run_id=exclude_run_id,
            records=records,
        )

    def _reschedule_count_for(self, spec, signal_type: str) -> int:
        """读同 (spec, signal_type) 的 DISPOSITION 记录 reschedule_count 最大值（缺省 0）。

        计数按信号族聚合（跨独立信号事件可能多计；多计方向为更早升级，
        安全侧）。字段缺失/非法值按 0 计。
        """
        best = 0
        for rec in self.store.read_all():
            if rec.get("kind") != DISPOSITION:
                continue
            if rec.get("signal_type") != signal_type:
                continue
            if rec.get("spec") != spec:
                continue
            try:
                val = int(rec.get("reschedule_count") or 0)
            except (TypeError, ValueError):
                val = 0
            if val > best:
                best = val
        return best

    # ── 兜底升级（fix-admin-self-heal） ──────────────────────────

    def _reap_chain_inflight(self) -> int:
        """处置链在办件超时清除（add-escalation-chain-admin-arbiter 1.2）。

        兜底看护对象扩展全链在办件（design 决策 1）：链状态文件 in_flight 区
        的登记残留（chain worker 死亡后无人清）由本巡检周期性回收——清除动
        作与告警留痕委托链单例 :meth:`EscalationChain.reap_stale_inflight`
        （数据属主封装，monitor 不直读状态文件内部结构）。链未装配（单测/
        链级失能）按零清除静默降级——不产生 WARN 噪音，不阻断巡检。
        """
        try:
            from core.pm_engine.escalation_chain import get_chain

            chain = get_chain(self.project_root, self.logger)
            if chain is None:
                return 0
            return int(chain.reap_stale_inflight())
        except Exception:
            # 链模块缺失/状态文件损坏等：看护增量故障不阻断巡检主流程
            return 0

    def _recover_orphaned_dispositions(self):
        """检测「admin 被唤起但未完成处置」（pending 无最终结果）→ 升级人工。

        admin 是 daemon 子进程，若其在处置中被 kill（daemon 重启/崩溃），不会留下
        最终 disposition、也不会走升级分支。此方法每次巡检兜底：pending 记录超时
        无最终结果 → 转为人工升级告警，保证「admin 死了也有告警」。

        ★ 误报边界（2026-09-18 取证）：本判据「created 超过 grace 且无最终记录」
        推定 run 已死，但 admin 处置本身的耗时不受任何时限约束——`run_administrator`
        以 `agents.max_turns`（缺省 300，实测可跑 152 轮 / 63 分钟）驱动，稳定超过
        grace（`admin.escalation_cooldown_minutes`，缺省 60 分钟——config 默认，
        core/config.py get_admin_config）。于是**任何**跑满 60 分钟的 admin
        处置，无论存活与否都会在此被升级，措辞却断言「疑似 daemon
        重启/崩溃连带杀死 admin」——与本轮三次误报（09-17T17:55、09-18T00:19 两例
        + 09-18T08:19 一例）的实况（亚秒级认知负荷，从未真被杀）完全相反。
        真正的判死证据是可用而未用的：daemon 在被动关闭时**同步**向 `.fenix/runs/
        <rid>.jsonl` 追加 `{"type":"interrupted"}`（见 `_run_has_interrupted_marker`），
        run 正常收工时流文件末行必为终态事件（`core/agent_runner/run_files.py`
        `_file_has_terminal_event` 同口径）。故本方法必须先查 run 文件（daemon
        侧转写，不依赖 admin 子进程存活）——只要 daemon 还活着，被唤醒的 admin
        就仍在 daemon 进程表里受自己 300 轮上限约束，run 文件不会撒谎。
        调用 `has_live_attempt`（其 pgrep 只认 `worktrees/{impl,verify}-` 前缀）
        在此处**无效**：admin run 无 worktree，恒返回 False。

        本次仅加「死亡证据门」收紧误报路径，不改写/撤回任何已落记录——判定态
        不可逆，撤回属于另一条决策（存量记录需人工或后续 SPEC 处置）。
        """
        records = self.store.read_all()
        grace = max(self.cooldown_minutes, 1) * 60
        now = time.time()
        # by_run 归并单点在 _merge_admin_runs（三处共用，勿二次漂移）；
        # 本消费方不过滤，只取每组首条记录与 final 标记。
        by_run = _merge_admin_runs(records)

        for rid, info in by_run.items():
            if info["final"]:
                # evo-fix-stray-escalation-evidence-budget 2.1/R3：prompt_too_long/
                # api 400 死亡的 final 组先走限次重派通道（终态签名命中即由通道
                # 处置——重派/守卫让路/限次升级），未命中回落既有收敛核查。
                # 该死亡形态由 _worker 落 final failed、组走本分支，**不会**到达
                # interrupted 分支（_run_has_interrupted_marker 门）——重派实现
                # MUST 在 final 组分支接入，而非只改 interrupted 分支条件。
                if self._reschedule_prompt_too_long_final_group(
                    rid, info, records, now, grace
                ):
                    continue
                # evo-add-admin-orphan-disposition-effect-check 1.1/1.2：final
                # 组不再无条件 continue——「组已终态 ∧ 关联底层 SIGNAL 仍未
                # 收口」是「动作已执行、终态未落账」窗口死亡（或回写门豁免
                # 形态）的永久滞留，扫描对其做只读生效核查：动作已实际生效
                # → 补记 resolved 并收口关联信号；未生效 → 维持滞留并走既有
                # 升级（fail-closed）。健康组（信号已收口）等条件不合者在
                # 分支内原样返回，行为与旧「直接 continue」一致。
                self._converge_final_orphan_group(rid, info, records, now, grace)
                continue
            pending = info["rec"]
            created = parse_ts(pending.get("created") or "")  # SPEC-B 批③收拢
            if created is None:
                continue
            if now - created.timestamp() < grace:
                continue
            spec = pending.get("spec")
            sig_type = pending.get("signal_type")
            # 组 spec 记法归一走 _orphan_signal_query_spec 单源（code-review
            # item eec0928bc868 引入 daemon 级 None↔"global" 归一，item
            # 605cce8951d5 与 PTL 通道对齐补 SPEC_LESS 宽口径）：daemon 级
            # 孤儿组的 DISPOSITION 记 spec="global"、SIGNAL/其余 daemon 级写入
            # 记 spec=None；SPEC_LESS 存储信号（maintree_stray_wip_stale 等）
            # 的 SIGNAL 恒落盘 spec=None、项目名只在唤起时解析进组记录——
            # unhandled_for/unhandled_signal_for 严格相等匹配都按单源归一后值
            # 查询，不归一则重派通道对 daemon 级/SPEC_LESS 信号恒不命中（回落
            # 「终结 interrupted」静默失效）、本分支升级去重也看不见归一后
            # spec=None 的既有未处理升级。组 DISPOSITION 落盘保留原形，不在
            # 归一范围。
            sig_query = _orphan_signal_query_spec(spec, sig_type)

            # 升级类出口去重（code-review item b2066d649adb，自组处理入口
            # 收窄至两处「即将 append 新 ESCALATION」的升级路径）：unhandled_
            # for 让位不再前置拦截整组——非升级终结（死亡证据门文件缺失终结/
            # 终态门让行、interrupted 重派/终结、链痕让行、链对账补记）不产生
            # 重复升级，先于去重放行；否则同 (归一 spec, signal_type) 的任一
            # 未处理升级（含与本 run 无关、从不终结组的 _force_escalate_stalled
            # blocked_stuck 升级）会把 pending 组每轮整体跳过、永不终结，令
            # _has_active_admin_run_for_spec 恒真、提交点复查/家族爆炸摄取/
            # 派发重试/处置收尾复位的全部互斥守卫持续让位。升级出口的去重
            # 语义不变（见下方两个升级落盘点）。

            # 死亡证据门（2026-09-18 误报取证修复，与 fix-graceful-shutdown-agents
            # 的 interrupted 判定同源扩展）：admin 处置耗时不受 grace 约束，故
            # 「超 grace 无最终记录」**不足以**推断 run 已死。仅当 run 文件同时
            # 满足 ① 存在 且 ② 末行是终态事件 时才确认死亡；文件存在但末行非
            # 终态（仍在跑）/读失败 → 本方法不是死亡判定器，跳过，不落告警。
            # 保守方向：宁可漏报（用户可见 admin run 仍在写流），不可拿「超时」
            # 冒充「被杀」——误报的措辞会误导人工去查根本不存在的 daemon 崩溃。
            #
            # ① 文件两处均缺失的分支（code-review item 8075b441970d）：run 文件
            # 被「runs 保留」规则连顶层与 archive 归档副本一起清理（或从未落盘）
            # 时，旧逻辑按「非终态 → 跳过」处理，该 pending 组每轮巡检都被
            # continue、永远拿不到非 pending 终结记录——_merge_admin_runs 的
            # 在飞判据（has_pending 且非 final）随之恒真，_handle_signal /
            # 家族爆炸摄取 / 派发失败重试 / 处置后复位四条自动通道全部被
            # _has_active_admin_run_for_spec 永久封死（仅人工通道可用）。文件全无
            # = 既无「仍在写流」证据、也无死亡证据，但 pending 不能永久占用在飞
            # 判定：补一条 result=interrupted 的非 pending 处置终结该 run（沿用
            # 既有中断词表，不落人工升级告警，保守取向不变；底层信号仍在 store，
            # 冷却过期后由既有检测自然重派）。
            if self._admin_run_file(rid) is None:
                self.store.append(
                    {
                        "kind": DISPOSITION,
                        "status": "interrupted",
                        "signal_type": sig_type,
                        "spec": spec,
                        "admin_run_id": rid,
                        "result": "interrupted",
                        "actions_taken": (
                            "AdminMonitor 孤儿检测：run 产物在顶层与 archive 两处均"
                            "不存在（保留规则已清理或从未落盘），无在写证据，"
                            "补非 pending 终结避免 pending 永久占用在飞判定"
                        ),
                        "description": (
                            f"Administrator 处置 run 产物缺失（run {rid}），"
                            f"pending 终结（不升级人工）"
                        ),
                    }
                )
                self.logger.info(
                    "admin_monitor",
                    f"Orphaned admin disposition terminated (run file missing "
                    f"from runs/ and archive/): {rid}",
                )
                continue
            if not self._run_file_has_terminal_state(rid):
                continue

            # fix-graceful-shutdown-agents：先验 run 文件是否含 interrupted 标记（daemon
            # 优雅退出所致已知中断）。含标记 → 判定已知中断：终结 pending disposition 且
            # 不产生人工升级告警；无标记 → 维持现有"疑似 daemon 崩溃"升级兜底
            # （保守方向：宁可多告警不漏告警；文件两处均缺失的形态已在上方
            # 死亡证据门①补终结，不再到达本分支）。
            #
            # admin-disposition-reschedule：已知中断分支前置回溯底层未处理信号——
            # 命中（kind=signal ∧ escalated ∧ 非 handled ∧ (spec, signal_type) 严格相等）
            # 且重派未超限时，重新入队 admin run 而非静默终结；超限则升级人工。
            # 信号未找到 / 信号重建失败 / 已有在飞 run → 回落原「终结 interrupted」逻辑。
            if self._run_has_interrupted_marker(rid):
                # 归一后查询（code-review item eec0928bc868）：daemon 级信号
                # 记录 spec=None，传原形 "global" 恒不命中 → 重派通道静默失效。
                sig_rec = self.store.unhandled_signal_for(sig_query, sig_type)
                if sig_rec is not None:
                    next_count = self._reschedule_count_for(spec, sig_type) + 1
                    if next_count > self.reschedule_max:
                        # 重派超限（design：第 1、2 次中断各重派一次，第 3 次即升级）：
                        # 不再自动重派，升级人工（kind=escalation, severity=critical，
                        # description 注明中断/重派次数），并为该 run 追加非 pending
                        # 终结记录，防同一孤儿每轮巡检重复升级。
                        # 升级类出口去重①（item b2066d649adb，原组处理入口
                        # 的 unhandled_for 让位收窄至此）：已有同 (归一 spec,
                        # signal_type) 未处理升级时不再重复成条，组保持原状
                        # 待下轮重评。
                        if self.store.unhandled_for(sig_query, sig_type) is not None:
                            continue
                        self.store.append(
                            attach_trigger(
                                {
                                    "kind": ESCALATION,
                                    "signal_type": sig_type,
                                    # daemon 级升级落归一后值（None，其余 daemon 级
                                    # 写入口径），"global" 占位会被
                                    # unhandled_for(None,…) 类 daemon 级消费漏看
                                    # （code-review item eec0928bc868）
                                    "spec": sig_query,
                                    "severity": "critical",
                                    "description": (
                                        f"Administrator 处置反复中断（run {rid}）：底层信号 "
                                        f"{sig_type} 已累计重派 {next_count - 1} 次仍未处理完成，"
                                        f"达到上限 {self.reschedule_max}，停止自动重派，需人工介入"
                                    ),
                                    "evidence": (
                                        f"run {rid} 转录含 interrupted 标记；"
                                        f"reschedule_count={next_count - 1} ≥ {self.reschedule_max}"
                                    ),
                                    "action_taken": "AdminMonitor 孤儿检测：中断-重派超限转人工升级",
                                    "admin_run_id": rid,
                                    "recommended_action": (
                                        "人工检查底层信号未处理原因：处置连续中断说明 daemon "
                                        "停机循环或信号处置本身存在阻塞，需人工介入处置"
                                    ),
                                }
                            )
                        )
                        self.store.append(
                            {
                                "kind": DISPOSITION,
                                "status": "escalated",
                                "signal_type": sig_type,
                                "spec": spec,
                                "admin_run_id": rid,
                                "result": "escalated",
                                "actions_taken": (
                                    "AdminMonitor 孤儿检测：中断-重派超限升级人工并终结该 run"
                                ),
                                "description": (
                                    f"Administrator 处置反复中断已升级人工（run {rid}），pending 终结"
                                ),
                            }
                        )
                        self.logger.warning(
                            "admin_monitor",
                            f"Orphaned admin disposition escalated to human after "
                            f"reschedule limit: {rid} (reschedule_count={next_count - 1})",
                        )
                        continue
                    # 未超限：回溯底层信号并重派（不经 _handle_signal——否则
                    # _throttled 冷却会把重派吞掉，同 _retry_due_dispatch_failures
                    # 既有先例）。signal 重建失败 / 已有在飞 run → 回落原终结逻辑。
                    signal = self._rebuild_dispatch_signal(sig_rec)
                    if signal is not None:
                        _backfill_spec_less_signal_spec(signal, sig_rec)
                    # 在飞互斥守卫口径与 _retry_due_dispatch_failures 对齐
                    # （`if spec and ...`）：daemon 级记录 spec=None 时
                    # _merge_admin_runs 的 spec 过滤被 None 哨兵禁用（None =
                    # 不过滤），任意其他 spec 的在飞 pending 都会
                    # 令守卫误真 → 重派被放弃、原 run 落 interrupted 终结；
                    # spec 非空才判定，spec=None 跳过守卫（同款先例 2751/2971）。
                    # spec 单键聚合、任意 signal_type 命中（fix-admin-cross-type-
                    # duplicate-dispatch）；exclude_run_id=rid 仅排除被处理的中断
                    # run 自身，同 spec 其他（跨类型）在飞 run 仍命中守卫。
                    if signal is not None and (
                        not spec
                        or not self._has_active_admin_run_for_spec(
                            spec, exclude_run_id=rid
                        )
                    ):
                        # 链痕在场（deferred 让行/链在办/arbiter 在飞）即跳过本次重派——与升级出口同闸
                        if self._chain_trace_hit(sig_query, sig_type):
                            continue
                        # fixture 项目抑制（alert-noise-governance 5.1）：置于
                        # superseded 记录写入与重派之前——不写「已重派」审计、
                        # 不重入队 admin run；原 pending 记录保持待下一轮重评
                        # （人工显式触发不受限）。
                        if self._fixture_invocation_suppressed(signal):
                            continue
                        if self._spec_intentionally_paused(signal.get("spec")):
                            self.logger.info(
                                "admin_monitor",
                                f"Skipping orphan reschedule for frozen SPEC "
                                f"'{signal.get('spec')}' (signal {sig_type}, run {rid})",
                            )
                            continue
                        # 信号死法冷却与夜间断窗/provider 瞬断冻结的预判（code-review
                        # item 8c429de6762c，比照 _retry_due_dispatch_failures 既有
                        # 口径）：两条跳过在 _invoke_administrator 内部均只写 skipped
                        # 留痕，而下方 superseded 审计已先追加「自动重新入队」、
                        # reschedule_count 已抬到 next_count——写痕后才在其内部命中
                        # 跳过则审计与事实不符且重派配额无谓消耗。在写 superseded
                        # 记录之前 continue，原 pending 记录保持待下轮重评（预判未
                        # 命中仍由其内部同判定把关；命中仅日志留痕，同 fixture 抑制
                        # 不落处置痕）。
                        # 判定谓词单源 _dispatch_precheck_guards（code-review
                        # item 052de970a16f，与 _retry_due_dispatch_failures
                        # 同批收编）。
                        _sig_spec = signal.get("spec")
                        _sig_cooled, _block_reasons = self._dispatch_precheck_guards(signal)
                        if _sig_cooled:
                            self.logger.info(
                                "admin_monitor",
                                f"Skipping orphan reschedule for '{_sig_spec}' (signal "
                                f"{sig_type}): signal-kill cooldown active (run {rid})",
                            )
                            continue
                        # evo-add-instant-fail-cooldown-full-lane-gate 1.3：秒挂
                        # 冷却 spec 作用域门控——与上方 signal-kill 预判同点位
                        # 并列、同款「superseded 审计写入之前 continue」语义
                        # （不写「已重派」审计、不重入队 admin run）；spec=null
                        # 全局信号放行。
                        _if_cooled, _if_remaining = self._instant_fail_gate(
                            signal.get("spec"))
                        if _if_cooled:
                            self.logger.info(
                                "admin_monitor",
                                f"Skipping orphan reschedule for "
                                f"'{signal.get('spec')}' (signal {sig_type}): "
                                f"instant-fail cooldown active, "
                                f"{_if_remaining}s remaining (run {rid})",
                            )
                            continue
                        # _block_reasons 已由上方 _dispatch_precheck_guards
                        # 一并求值。
                        if _block_reasons:
                            self.logger.info(
                                "admin_monitor",
                                f"Skipping orphan reschedule for '{spec or 'daemon'}' (signal "
                                f"{sig_type}): night window/provider break avoidance "
                                f"(run {rid})",
                            )
                            continue
                        # 审计留痕：原 pending disposition 追加 status=superseded 记录
                        # （同 admin_run_id），携带 reschedule_count 新值；非 pending
                        # 记录即令该 run 被判 final，孤儿循环终止。MUST NOT 额外写
                        # status=dispatched 的新 disposition——新 run 的 pending 记录
                        # 由 run_administrator 自身落盘（core/agent_runner/
                        # maintenance_runs.py:182），额外写同 admin_run_id 的非 pending
                        # 记录会让 by_run 归并把新 run 判为已终结，后续中断永不检测。
                        self.store.append(
                            {
                                "kind": DISPOSITION,
                                "status": "superseded",
                                "signal_type": sig_type,
                                "spec": spec,
                                "admin_run_id": rid,
                                "result": "superseded",
                                "reschedule_count": next_count,
                                "actions_taken": (
                                    "superseded by rescheduled disposition "
                                    f"(signal {sig_rec.get('id')} still unhandled)"
                                ),
                                "description": (
                                    f"Administrator 处置因 daemon 关闭被中断（run {rid}），"
                                    f"底层信号 {sig_type} 仍未处理，自动重新入队 admin run"
                                    f"（第 {next_count} 次重派）"
                                ),
                            }
                        )
                        self.logger.warning(
                            "admin_monitor",
                            f"Rescheduling orphaned admin disposition for signal {sig_type} "
                            f"on '{spec or 'daemon'}' (superseded run {rid}, "
                            f"reschedule_count={next_count})",
                        )
                        self._invoke_administrator(signal, sig_rec)
                        continue
                # 未找到信号记录 / 信号重建失败 / 已有在飞 run：维持现「终结 interrupted」
                # 行为（回归兼容，task 2.6）
                self.store.append(
                    {
                        "kind": DISPOSITION,
                        "status": "interrupted",
                        "signal_type": sig_type,
                        "spec": spec,
                        "admin_run_id": rid,
                        "result": "interrupted",
                        "actions_taken": (
                            "AdminMonitor 孤儿检测：run 文件含 interrupted 标记，"
                            "判定为 daemon 优雅退出已知中断，终结该 run 且不升级人工"
                        ),
                        "description": f"Administrator 处置因 daemon 关闭被中断（run {rid}），已知中断已终结",
                    }
                )
                self.logger.info(
                    "admin_monitor",
                    f"Orphaned admin disposition marked interrupted (known shutdown): {rid}",
                )
                continue

            # fix-escalation-chain-watchdog-yield-gaps 2.1：孤儿升级开火前查
            # 链痕——同签名链在办（admin/arbiter 相）/deferred 让行留痕/arbiter
            # 单飞在飞任一命中即抑制升级（不产生告警、不终结 pending，保持
            # 原状待链痕消失后下一轮巡检重判）：链已接管该件时看护重复出件，
            # 违背「人工只是链终点失败后的例外出口」（首例事件 19:28 看护
            # critical 早于链终点裁决包 3 分钟实证）。签名与链侧同源构造
            # （chain_signature 单源；daemon 级 DISPOSITION 记 spec="global"
            # 与链侧 spec=None 同落 type 级 global 签名）。链缺席/查询异常按
            # 零命中放行升级（fail-open，对齐既有链缺席口径——看护是链的
            # 电路保护器，链死了的报警不能因链状态查询故障而静默）。
            if self._chain_trace_hit(sig_query, sig_type):
                continue

            # fix-escalation-chain-ledger-closure 3.3（design D5）：链事件
            # chain-closed/chain-handoff 对账兜底——链痕抑制未命中（链已走完
            # 该件）但 final 记录缺失的孤儿 pending（历史缺口/落账失败残留）
            # 升级人工前按 run_id 联查链事件台账：链侧已闭环 → 补终结记录
            # 不升级（pending 被 by_run 归并闭合，后续巡检不再重判）。查询
            # 异常按零命中放行升级（fail-open，对齐链痕抑制降级口径——宁多
            # 告警不漏告警）。
            if self._chain_event_closed_for_run(rid):
                self.store.append(
                    {
                        "kind": DISPOSITION,
                        "status": "resolved",
                        "signal_type": sig_type,
                        "spec": spec,
                        # admin_run_id MUST 落该 run id——by_run 归并仅认「非
                        # pending 记录带同 run id」为终结，缺该字段兜底空转
                        "admin_run_id": rid,
                        "result": "resolved",
                        "actions_taken": (
                            "AdminMonitor 孤儿对账：链侧已闭环但 final 记录缺失，"
                            "由看护对账补记（fix-escalation-chain-ledger-closure 3.3）"
                        ),
                        "description": (
                            f"Administrator 处置（run {rid}）链侧已闭环，"
                            "pending 由看护对账终结（不升级人工）"
                        ),
                    }
                )
                self.logger.info(
                    "admin_monitor",
                    f"Chain-closed orphan reconciled without escalation: {rid}",
                )
                continue

            # fix-escalation-chain-watchdog-yield-gaps 2.2：归因按 run 终态
            # 实证生成（废弃「疑似 daemon 重启/崩溃连带杀死 admin」固定模板
            # ——首例事件 run 终态 frozen-terminated 与模板归因不符，误导
            # 排查方向）。interrupted 已知中断口径原样前置（上方分支）。
            # 升级类出口去重②（item b2066d649adb，原组处理入口的
            # unhandled_for 让位收窄至此）：既有未处理升级在位时不再重复
            # 成条、不消耗归因取证，组保持原状待下轮重评。
            if self.store.unhandled_for(sig_query, sig_type) is not None:
                continue
            attribution, terminal_excerpt = self._orphan_run_attribution(rid)
            self.store.append(
                attach_trigger(
                    {
                        "kind": ESCALATION,
                        "signal_type": sig_type,
                        # daemon 级升级落归一后值（None，其余 daemon 级写入口径），
                        # "global" 占位会被 unhandled_for(None,…) 类 daemon 级消费
                        # 漏看、_converge_final_orphan_group 随后再补一条重复升级
                        # （code-review item eec0928bc868）
                        "spec": sig_query,
                        "severity": "critical",
                        "description": (
                            f"Administrator 处置中断（run {rid}）：被唤起后未在 "
                            f"{int(grace / 60)} 分钟内完成处置，归因：{attribution}，"
                            f"需人工介入"
                        ),
                        "evidence": (
                            f"pending disposition 超时无最终结果（admin_run_id={rid}）"
                            + (f"；run 终态摘录：{terminal_excerpt}" if terminal_excerpt else "")
                        ),
                        "action_taken": "AdminMonitor 孤儿检测：pending 超时自动升级",
                        "admin_run_id": rid,
                        "recommended_action": (
                            "人工检查 daemon/AdminMonitor 状态与 .fenix/logs/supervisor.log，"
                            "确认框架是否健康运行"
                        ),
                    }
                )
            )
            # 升级即终结：补非 pending 记录，避免 escalation 被 handled 后 unhandled_for
            # 节流失效、同一孤儿在下轮巡检再次升级造成循环告警
            self.store.append(
                {
                    "kind": DISPOSITION,
                    "status": "escalated",
                    "signal_type": sig_type,
                    "spec": spec,
                    "admin_run_id": rid,
                    "result": "escalated",
                    "actions_taken": "AdminMonitor 孤儿检测：pending 超时升级人工并终结该 run",
                    "description": f"Administrator 处置中断已升级人工（run {rid}），pending 终结",
                }
            )
            self.logger.warning(
                "admin_monitor",
                f"Orphaned admin disposition escalated to human: {rid}",
            )

    # ── 孤儿升级链痕抑制与归因取证（fix-escalation-chain-watchdog-yield-gaps）──

    def _chain_trace_hit(self, spec_query, signal_type: str) -> bool:
        """同签名链痕在场判定（task 2.1 孤儿升级抑制门；fail-open False=不抑制）。

        经链单例 :meth:`EscalationChain.chain_traces` 只读聚合（design D1 共用
        查询口，monitor 不直读状态文件内部结构）：同签名链在办条目、deferred
        让行留痕、arbiter 单飞在飞任一命中即 True。链未装配（单测/链级失能）
        或查询异常一律 False——升级兜底放行（看护是链的电路保护器，链状态
        查询故障不能让链死讯静默）。
        """
        try:
            from core.pm_engine.escalation_chain import chain_signature, get_chain

            chain = get_chain(self.project_root, self.logger)
            if chain is None:
                return False
            sig, _granularity = chain_signature(str(spec_query or ""), signal_type)
            traces = chain.chain_traces(sig)
            return bool(
                traces.get("in_flight")
                or traces.get("deferred")
                or traces.get("arbiter_active")
            )
        except Exception:
            return False

    def _chain_event_closed_for_run(self, admin_run_id: str) -> bool:
        """该 admin run 存在链闭环/转单事件判定（ledger-closure 3.3 兜底联查门）。

        经链单例 :meth:`EscalationChain.chain_events_for_run` 只读聚合（数据
        属主封装，monitor 不直读台账内部结构，与 _chain_trace_hit 同一 lazy
        import 形态）：同 run_id 的 chain-closed / chain-handoff 事件任一在场
        即 True。链未装配（单测/链级失能）或查询异常一律 False——按零命中
        放行孤儿升级（fail-open，宁多告警不漏告警）。
        """
        try:
            from core.pm_engine.escalation_chain import get_chain

            chain = get_chain(self.project_root, self.logger)
            if chain is None:
                return False
            return bool(chain.chain_events_for_run(admin_run_id))
        except Exception:
            return False

    def _orphan_run_attribution(self, admin_run_id: str) -> tuple:
        """按 run 文件末事件终态生成孤儿升级归因（task 2.2；返回 (归因文案, 终态摘录)）。

        复用 ``_run_last_result_event`` 同型尾部窗口读法读**末行事件**（终态
        后置不变式——``_run_file_has_terminal_state`` 已确认末行终态才到达升级
        判定，末行即死因证据）。映射词表：frozen-terminated（spec 冻结击杀，
        附 reason）／cancelled（取消击杀，附 by 来源）／error（报错退出）／
        gate-blocked（交付门拦截）／result（处置结论非成功）；读失败/无终态
        证据保守兜底「死因不明（run 证据缺失）」（宁多告警不漏告警——归因
        读法不影响升级与终结行为）。
        """
        default = ("死因不明（run 证据缺失）", "")
        run_file = self._admin_run_file(admin_run_id)
        if run_file is None:
            return default
        try:
            first_line_truncated, tail = _read_tail_lines(
                run_file, _RUN_TAIL_READ_WINDOW)
        except OSError:
            return default
        lines = tail.split("\n")
        if first_line_truncated:
            lines = lines[1:]
        last = None
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                last = entry
        if not isinstance(last, dict):
            return default
        excerpt = json.dumps(last, ensure_ascii=False)[:400]
        ev_type = str(last.get("type") or "")
        if ev_type == "frozen-terminated":
            reason = str(last.get("reason") or "")
            return (
                "spec 冻结击杀（frozen-terminated 终态"
                + (f"，reason={reason[:120]}" if reason else "")
                + "）",
                excerpt,
            )
        if ev_type == "cancelled":
            by = str(last.get("by") or "")
            return (
                "run 被取消/击杀（cancelled 终态"
                + (f"，by={by[:80]}" if by else "")
                + "）",
                excerpt,
            )
        if ev_type == "error":
            return ("run 报错退出（error 终态）", excerpt)
        if ev_type == "gate-blocked":
            return ("run 被交付门拦截终止（gate-blocked 终态）", excerpt)
        if ev_type == "result":
            # fix-escalation-chain-ledger-closure 3.1（design D4）：读 result
            # 事件 subtype 区分形态——success 子型（处置结论成功）写落账缺口
            # 方向性归因，MUST NOT 写「非成功结论」类与事实相反文案；不选
            # 「success 直接抑制升级」：落账缺失时人工仍应知情（可能伴随真
            # 收尾中断），只修正归因方向性，不动升级行为。
            subtype = str(last.get("subtype") or "")
            if subtype == "success":
                return (
                    "处置结论成功但 final 处置记录缺失（落账缺口或收尾中断）"
                    "——先核对处置台账与链事件再定处置",
                    excerpt,
                )
            return ("run 以 result 终态退出但处置未完成（非成功结论）", excerpt)
        return default

    # ── deferred 让行条目扫描重派（fix-escalation-chain-watchdog-yield-gaps 2.3）──

    def _scan_deferred_chain_items(self) -> int:
        """deferred 让行条目扫描重派（挂既有巡检循环、与 _reap_chain_inflight 同拍）。

        链让行留痕（phase=deferred）从「静默丢弃等复发」改为「看护扫描唤醒」：

        - 被让行 run（yield_to）已终态且信号未收口 → 调链派发器入口重派
          （链单飞 dedup/互斥守卫生效，MUST NOT 绕过——重派风暴由同签名
          dedup 天然限流，最坏每轮巡检一次重派尝试）；
        - 空 yield_to 条目：按「spec 已解冻」作为重派条件（仍冻结时重派即
          被链头改道 Arbiter 冻结鉴定，不烧配额）。用户定调 2026-11-05 冻结
          预检改道 Arbiter 后，新条目不再产出空 yield_to 形态——此分支仅
          消化存量 legacy 条目（deferred 收窄为互斥让行专用），消化完自然
          退役；
        - spec 已迁移终态（信号收口）→ 仅清条目不重派。

        deferred 条目的超时清理不在此处——stale_in_flight 既有超时 reap 按
        started_at 一视同仁（reap_stale_inflight 同拍先行，不因 phase 特判
        放行）。链缺席/异常按零处理降级（不阻断巡检）。防自环不变：重派是
        链内转单边的恢复动作，签名沿用留痕原值（resubmit_deferred 内单源）。
        """
        try:
            from core.pm_engine.escalation_chain import get_chain

            chain = get_chain(self.project_root, self.logger)
            if chain is None:
                return 0
            resumed = 0
            for entry in chain.deferred_in_flight():
                # 逐条目异常隔离（item 18aab4b54493，对齐
                # _consume_env_fix_reverify_rechecks「逐标记异常只记日志不
                # 阻断其余标记消费」与 run_once 逐段 try 惯例）：单条目链面
                # 操作异常不得中断整批扫描、丢弃已累计的 resumed 计数。
                chain_id = ""
                try:
                    chain_id = str(entry.get("chain_id") or "")
                    if not chain_id:
                        continue
                    spec = str(entry.get("spec") or "")
                    if self._deferred_signal_closed(spec):
                        chain.clear_in_flight(chain_id)  # 信号已收口：仅清条目
                        continue
                    yield_to = str(entry.get("yield_to") or "")
                    if yield_to:
                        # 被让行 admin run 已终态才回喂（仍在飞 → 让行理由存续，等）
                        if not self._yielded_run_finished(yield_to):
                            continue
                    elif self._spec_still_frozen(spec):
                        # frozen 预检件：仍冻结 → 等解冻
                        continue
                    if chain.resubmit_deferred(entry) in ("queued", "deduped"):
                        resumed += 1
                        self.logger.warning(
                            "admin_monitor",
                            f"Deferred chain item resumed: chain_id={chain_id} "
                            f"spec={spec or 'daemon'} yield_to={yield_to or '(frozen)'}",
                        )
                except Exception as e:
                    self.logger.warning(
                        "admin_monitor",
                        f"Deferred chain item failed (skip to next): "
                        f"chain_id={chain_id or '(unknown)'}: {e}",
                    )
                    continue
            return resumed
        except Exception as e:
            # fail-open 降级不阻断巡检，但 MUST 留痕——静默吞掉会让扫描通道
            # 自身缺陷（如链面代理方法缺失）表现为「永远零重派」无可观测信号
            self.logger.warning(
                "admin_monitor", f"Deferred chain scan failed: {e}"
            )
            return 0

    def _deferred_signal_closed(self, spec: str) -> bool:
        """deferred 件信号收口判定：spec 已迁移终态（底层闭环即收口）。"""
        if not spec or spec == "global":
            return False
        try:
            entry = (self.state_machine.read_all() or {}).get(spec) or {}
        except Exception:
            return False
        return str(entry.get("status") or "") in _SPEC_TERMINAL_STATUSES

    def _yielded_run_finished(self, run_id: str) -> bool:
        """被让行 admin run 已终态判定（复用孤儿路径 run 末事件终态读法）。

        文件存在 → 委托 ``_run_file_has_terminal_state``（末行终态口径，与
        孤儿死亡证据门同源）；文件已清理/从未落盘 → 按已终态处理（无在写
        证据——让行对象死亡/消失不再等待，重派经链单飞/互斥守卫兜底不产生
        风暴）。
        """
        if self._admin_run_file(run_id) is None:
            return True
        return bool(self._run_file_has_terminal_state(run_id))

    def _spec_still_frozen(self, spec: str) -> bool:
        """spec 冻结态判定（frozen 预检件重派条件=已解冻）。fail-open False。"""
        if not spec or spec == "global":
            return False
        try:
            entry = (self.state_machine.read_all() or {}).get(spec) or {}
            return bool(entry.get("frozen"))
        except Exception:
            return False

    # ── evo-env-fix-reverify-linkage：接续复位消费与回执落地校验（巡检挂载）──

    def _consume_env_fix_reverify_rechecks(self) -> int:
        """互斥跳过复位的待重评标记巡检消费（evo-env-fix-reverify-linkage 1.2）。

        互斥解除（同 spec 无在飞/待派发 admin run）后的首个巡检周期重评：
        - 仍互斥 → 保留标记等下一周期（不计消费）；
        - spec 已非 blocked / 已冻结 / 复位路径不可判 → 消费清除（迁移前提
          不再成立，MUST NOT 为消费而迁移——产品缺陷不得误迁移回 testing）；
        - 仍 blocked 且路径可判 → 经执行体单源 ``execute_env_blocked_reset``
          完成与处置收尾直通道等价的迁移，成功后消费清除并写回执句柄（2.1）。

        返回本轮消费清除的标记数（审计/测试）。逐标记异常只记日志不阻断
        其余标记消费（与 run_once 逐段 try 兜底同口径）。
        """
        markers = load_env_fix_reverify_rechecks(self.project_root)
        if not markers:
            return 0
        try:
            specs = self.state_machine.read_all() or {}
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"待重评标记重评读态失败（本轮跳过）: {e}",
            )
            return 0
        consumed = 0
        for spec, marker in list(markers.items()):
            try:
                if self._has_active_admin_run_for_spec(spec):
                    continue  # 互斥未解除，留待下一巡检周期
                entry = specs.get(spec)
                if not isinstance(entry, dict) or entry.get("status") != "blocked":
                    clear_env_fix_reverify_recheck(self.project_root, spec)
                    consumed += 1
                    self.logger.info(
                        "admin_monitor",
                        f"env 阻塞复位待重评标记消费清除 '{spec}'"
                        "（不再处于 blocked，迁移前提不成立，不迁移）",
                    )
                    continue
                reset_path = resolve_env_blocked_reset_path(
                    entry, self.project_root
                )
                if reset_path is None:
                    clear_env_fix_reverify_recheck(self.project_root, spec)
                    consumed += 1
                    self.logger.info(
                        "admin_monitor",
                        f"env 阻塞复位待重评标记消费清除 '{spec}'"
                        "（人工冻结/复位路径不可判，不迁移）",
                    )
                    continue
                summary = execute_env_blocked_reset(
                    spec, reset_path, spec_entry=entry,
                    sm=self.state_machine, pm_engine=self.pm_engine,
                    project_root=self.project_root, logger=self.logger,
                )
            except (TypeError, AttributeError, NameError, ValueError) as pe:
                # 编程错误升级（D3「复位路径编程错误必升级」口径，code-review
                # 34fca4467610）：四类异常是代码缺陷签名，重试无意义、
                # Administrator 也无法修复——落 critical 升级（reset_path 记
                # consume 路径），不再吞成一行 WARNING；待重评标记保留（不
                # 消费清除），代码缺陷修复后下一巡检周期自然完成迁移。升级
                # 告警自带 unhandled_for 去重，逐轮重评不会重复落盘。
                self._escalate_reset_programming_error(
                    pe,
                    {"spec": spec,
                     "signal_type": str(marker.get("signal_type") or "")},
                    "consume",
                )
                continue
            except Exception as e:
                # 运维失败：消费清除（fail-open——标记滞留只会逐轮重试
                # 同一失败；blocked_stuck 60 分钟阈值仍是最后兜底），失败留
                # WARNING 痕。
                clear_env_fix_reverify_recheck(self.project_root, spec)
                consumed += 1
                self.logger.warning(
                    "admin_monitor",
                    f"env 阻塞复位待重评执行失败 '{spec}'（标记已消费清除）: {e}",
                )
                continue
            clear_env_fix_reverify_recheck(self.project_root, spec)
            consumed += 1
            try:
                record_env_fix_receipt(
                    self.project_root, spec,
                    expected_status=(
                        "testing" if reset_path == "testing" else "ready"
                    ),
                    expected_run_type=(
                        "verify" if reset_path == "testing" else "impl"
                    ),
                    run_id=str(marker.get("run_id") or ""),
                    signal_type=str(marker.get("signal_type") or ""),
                    source="recheck-consume",
                    logger=self.logger,
                )
            except Exception as e:
                # 对齐姊妹调用点 _reset_env_blocked_after_disposition 口径
                # （code-review item a69cd3ed3eca）：回执句柄写入失败不阻断
                # 标记消费（fail-open 控制流不变），但 MUST WARNING 留痕——
                # 静默吞掉会让「声称已修复并复位重验」的处置得不到
                # _check_env_fix_receipts 的落地核验（不核验、不告警、不标
                # 记 invalid），回执校验链对该次复位静默失效且不可观测。
                self.logger.warning(
                    "admin_monitor",
                    f"处置回执句柄写入失败（不阻塞标记消费）: {e}",
                )
            self.logger.info(
                "admin_monitor",
                f"env 阻塞复位待重评标记消费完成 '{spec}': {summary}"
                "（标记已清除）",
            )
        return consumed

    def _check_env_fix_receipts(self) -> int:
        """处置回执落地校验（evo-env-fix-reverify-linkage 2.1，巡检挂载）。

        判定窗内静默等待；窗满按 ``env_fix_receipt_landed`` 单源口径核验：
        - 落地（STATE 已迁移到预期终态 或 预期类型 run 已派发）→ 处置回执
          记成功：消费清除回执 + 处置记录补 ``receipt_landing=verified``
          对账位（供 dashboard 与处置链对账）；
        - 未落地 → 发升级告警（处置声称与落地不符）+ 处置记录标记无效
          （``receipt_landing=invalid``，不记成功语义）+ 回执一次性消费清除
          （不逐轮重复烧告警；告警链保持未闭环，人工裁决是唯一出路）。
          升级告警先落盘、确认写入成功后才消费清除回执（item f91105669fde
          先落盘后消费）；告警写入失败时回执保留，下一轮重新核验并重试。

        返回本轮发出的告警数（审计/测试）。逐回执异常只记日志不阻断。
        """
        receipts = load_env_fix_receipts(self.project_root)
        if not receipts:
            return 0
        now = time.time()
        alerted = 0
        for spec, handle in list(receipts.items()):
            if not isinstance(handle, dict):
                # 畸形句柄守卫（item 4515729b0036）：单个 spec 的句柄值被
                # 写成字符串/数字/列表等非 dict 形态（手工损坏或旧版残留，
                # _load_env_fix_state 只归一顶层形态、逐值不校验）时
                # handle.get 抛 AttributeError 且无逐项兜底，本轮起整段校验
                # 挂载点每轮失败、损坏条目永不被清理——按畸形数据走既有
                # 消费清除口径留 WARNING 痕，与下方 created_at 畸形分支及
                # _consume_env_fix_reverify_rechecks 的逐标记异常隔离同族。
                clear_env_fix_receipt(self.project_root, spec)
                self.logger.warning(
                    "admin_monitor",
                    f"处置回执句柄形态非法 '{spec}'"
                    "（非 dict 畸形数据消费清除，不再逐轮阻断校验）",
                )
                continue
            try:
                window = float(
                    handle.get("window_minutes")
                    or ENV_FIX_RECEIPT_WINDOW_MINUTES
                ) * 60
            except (TypeError, ValueError):
                window = ENV_FIX_RECEIPT_WINDOW_MINUTES * 60
            if not math.isfinite(window) or window <= 0:
                # 畸形窗口守卫（item 79da2cce2271）：float("1e999")/JSON
                # Infinity 字面量解析为 inf 不抛 ValueError/TypeError，
                # window=inf 使「now < created_at + window」恒真——句柄永久
                # 滞留判定窗（既不核验落地、不消费清除也不告警），与下方
                # created_at 畸形分支（item 7d085cdc6e2b）同族口径并列：
                # 非有限/非正数按默认窗重置并留 WARNING 痕。
                self.logger.warning(
                    "admin_monitor",
                    f"处置回执句柄 window_minutes 非有限正数 '{spec}'"
                    "（按默认判定窗重置，不再永久滞留）",
                )
                window = ENV_FIX_RECEIPT_WINDOW_MINUTES * 60
            try:
                created_at = float(handle.get("created_at") or 0)
            except (TypeError, ValueError):
                created_at = 0.0
            if created_at <= 0:
                # 畸形句柄（item 7d085cdc6e2b）：created_at 缺失/非法（正常
                # 写入方 record_env_fix_receipt 恒写，仅手工损坏或旧版残留
                # 触发）按畸形数据消费清除并留 WARNING 痕——恒跳过会让句柄
                # 永挂（既不核验落地也不消费清除），与
                # _consume_env_fix_reverify_rechecks 的畸形消费口径对齐。
                clear_env_fix_receipt(self.project_root, spec)
                self.logger.warning(
                    "admin_monitor",
                    f"处置回执句柄 created_at 缺失或非法 '{spec}'"
                    "（畸形数据消费清除，不再逐轮空转跳过）",
                )
                continue
            if now < created_at + window:
                continue  # 窗内待观察
            try:
                entry = self.state_machine.read_one(spec)
            except Exception as e:
                self.logger.warning(
                    "admin_monitor",
                    f"处置回执落地核验读态失败 '{spec}'（本轮跳过）: {e}",
                )
                continue
            landed, evidence = env_fix_receipt_landed(
                entry, self.project_root, handle, now=now
            )
            run_id = str(handle.get("run_id") or "")
            if landed:
                self._mark_env_fix_receipt_landing(run_id, "verified", evidence)
                clear_env_fix_receipt(self.project_root, spec)
                self.logger.info(
                    "admin_monitor",
                    f"处置回执落地核验通过 '{spec}': {evidence}（回执已消费）",
                )
                continue
            # 未落地：处置标记无效 + 升级告警 + 回执一次性消费。告警先落盘
            # （item f91105669fde）：旧次序先消费清除回执再写告警，append
            # 失败时校验失败事实随回执永久丢失且不可重试——改为 append 确认
            # 落地后才消费清除回执（对齐「先落盘后消费/登记」次序纪律），
            # append 抛错或拒写返回 None（item 2570ca391771 未落地口径）时
            # 保留回执，下一轮重新核验并重试告警；「不逐轮重复烧告警」的
            # 一次性消费语义只对已成功落盘的告警成立。
            self._mark_env_fix_receipt_landing(
                run_id, "invalid", "判定窗内无预期迁移亦无预期类型 run 派发"
            )
            try:
                written = self.store.append(attach_trigger({
                    "kind": ESCALATION,
                    "signal_type": "env_fix_receipt_unverified",
                    "spec": spec,
                    "severity": "major",
                    "description": (
                        "处置回执落地校验失败：处置（run="
                        f"{run_id or 'n/a'}，signal="
                        f"{handle.get('signal_type') or 'n/a'}，source="
                        f"{handle.get('source') or 'n/a'}）声称已修复并复位"
                        "重验（预期终态 "
                        f"{handle.get('expected_status')}），但判定窗 "
                        f"{handle.get('window_minutes')} 分钟内既无 STATE "
                        "迁移亦无预期类型 run 派发——处置标记无效，不记成功"
                        "语义"
                    ),
                    "evidence": (
                        f"expected_status={handle.get('expected_status')}; "
                        "expected_run_type="
                        f"{handle.get('expected_run_type')}; "
                        f"window_minutes={handle.get('window_minutes')}"
                    ),
                    "action_taken": "处置标记无效（receipt_landing=invalid）",
                    "recommended_action": (
                        "人工核对环境修复与重验派发链路：确认已修复则重置"
                        "验证重跑，未修复则按环境阻塞重新处置"
                    ),
                    "admin_run_id": run_id or None,
                }))
            except Exception as e:
                # [fenix-ignore:565345d7dba5] 两段字面量均已带 f 前缀、{e} 正常插值，
                # 描述的漏 f 形态在当前代码不存在（孤立笔误已在先期批次修正）
                self.logger.error(
                    "admin_monitor",
                    f"处置回执未落地升级告警写入失败 '{spec}'"
                    f"（回执保留待下轮重试）: {e}",
                )
                continue
            if written is None:
                self.logger.error(
                    "admin_monitor",
                    f"处置回执未落地升级告警拒写（记录未落盘）'{spec}'"
                    "（回执保留待下轮重试）",
                )
                continue
            clear_env_fix_receipt(self.project_root, spec)
            alerted += 1
        return alerted

    def _mark_env_fix_receipt_landing(self, run_id: str, landing: str,
                                      note: str) -> None:
        """处置终态记录补回执落地对账位（best-effort，失败留日志不抛）。

        修补 ``admin_run_id`` 精确匹配的全部 DISPOSITION 记录：终态回写
        （append_admin_final 落盘的 final 记录）与 run 开头的 pending 占位
        DISPOSITION 携带同一 admin_run_id，均会被标注——pending 占位记录上
        多出的 receipt_landing/receipt_landing_note 只是额外对账字段，无害；
        逐动作/链事件记录不碰。
        """
        if not run_id:
            return
        try:
            def _patch(records):
                changed = False
                for rec in records:
                    if (
                        rec.get("kind") == DISPOSITION
                        and str(rec.get("admin_run_id") or "") == run_id
                        and rec.get("receipt_landing") != landing
                    ):
                        rec["receipt_landing"] = landing
                        rec["receipt_landing_note"] = str(note or "")[:400]
                        changed = True
                return changed

            self.store.update_records(_patch)
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"处置记录回执落地位补写失败 run={run_id}: {e}",
            )

    # ── prompt_too_long 处置失败兜底（evo-fix-stray-escalation-evidence-budget）──

    def _run_last_result_event(self, admin_run_id: str):
        """读 run 产物**末个** ``type=result`` 事件（取最终终态为准）。

        读侧与 ``maintenance_runs._read_terminal_message`` 同型：``_admin_run_file``
        定位（含 archive 回退）＋尾部窗口限量读（result 事件恒落文件末行附近，
        长转录全量读入属无谓 IO）＋ ``'"result"'`` 值子串预筛（格式无关判据，
        见 ``_read_terminal_run_metrics`` 注释）后解析复核
        type 字段（转录伪命中行不复核会顶替真实事件）。文件缺失/读失败/无
        result 事件返回 None。
        """
        run_file = self._admin_run_file(admin_run_id)
        if run_file is None:
            return None
        try:
            first_line_truncated, tail = _read_tail_lines(
                run_file, _RUN_TAIL_READ_WINDOW)
        except OSError:
            return None
        lines = tail.split("\n")
        if first_line_truncated:
            lines = lines[1:]
        last = None
        for line in lines:
            line = line.strip()
            if '"result"' not in line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "result":
                last = ev
        return last

    def _reschedule_prompt_too_long_final_group(
        self, rid, info, records, now: float, grace: int,
    ) -> bool:
        """final 处置组死于 prompt_too_long/api 400 终态 → 限次重派通道。

        prompt_too_long/api 400 死亡的处置 run 由 ``_worker`` 落 final
        DISPOSITION（result="failed"），组经 ``_merge_admin_runs`` 判 final、
        走 ``_converge_final_orphan_group``，**不会**到达 interrupted 分支——
        既有中断形限次重派通道对该死亡形态不覆盖（2026-10-24 事故：6.6MB
        evidence 撑爆处置提示词，run 7.4 秒即死于 API 400，死后无重派、
        无升级，信号悬空 46h）。本方法在孤儿处置恢复巡检内把该死亡形态
        纳入与 interrupted 分支同型的限次重派机制（``_reschedule_count_for``
        / ``reschedule_max`` 复用），按序设防：

        1. 形态门：组内 result="failed" 记录在场 ∧ run 转录末个 result 事件
           命中 prompt_too_long/api 400 终态签名（``_result_event_is_prompt_
           to_long_api400`` 单源判定）；不命中 → False，回落既有收敛路径；
        2. escalate=true 终结记录在场 → 升级人工是唯一出路（与收敛 ② 同
           口径），不再重派（False 回落，收敛 ② 同样豁免）；
        3. grace 门（组内最新记录时刻）：与收敛 ③ 同型——终态刚落账的组给
           在飞收尾窗口，避免与 ``_worker`` 收尾竞态；
        4. 关联信号判定：``_orphan_signal_query_spec`` 归一后
           ``unhandled_signal_for``（daemon 级散件信号 SIGNAL spec=None vs
           组记录 spec=<项目名> 的记法失配在该单源内修复）；未命中 → False
           （信号已收口 → 健康组，回落收敛路径既有判定）；
        5. 在飞互斥：同 spec 在飞 run（exclude_run_id=本组 rid）在场 →
           信号归在飞 run 认领，不抢先重派（False 回落，同 interrupted
           分支守卫口径）；
        6. 限次：``_reschedule_count_for`` ＋1 超过 ``reschedule_max`` →
           落 severity=critical 的 ESCALATION（**不带 next_retry_at**——
           不进入 ``_retry_due_dispatch_failures`` 派发失败自动重试扫描，
           防止 DISPATCH_RETRY_MAX 在 reschedule_max 之外再叠加突破重派
           总额）＋ escalate=True 终结记录（本组此后整体进入 ② 豁免，与
           收敛 ⑥ 升级共用 unhandled_for 去重锚点，不双升）→ True；
        7. 重派：与首次摄取唤起同源解析 daemon 级信号 spec 归属
           （evidence「项目名=」段），evidence 经注入侧同源预算瘦身
           （``prompt_builder._bounded_evidence``——存量肥大信号 6.6MB
           形态重派前即截断，注入侧对重派同样兜底），写 superseded 审计
           记录（携带 reschedule_count 新值）后 ``_invoke_administrator``
           重新入队 → True。

        返回 True = 本组已由本通道处置（重派/守卫跳过/升级），调用方
        MUST NOT 再走 ``_converge_final_orphan_group``；False = 非本通道
        形态或守卫让路，回落既有收敛路径（行为与旧「直接收敛」一致）。

        同轮多组防重：同一信号的多个历史死亡组（重派后的 run 再次死于
        同签名）会在同一轮巡检内先后进入本通道——重派成功即记
        ``_ptl_rescheduled_run_ids`` 备忘（容量封顶同 DAEMON_ERROR_FP_
        MEMORY_LIMIT 惯例），已备忘 rid 后续轮次不再进入本通道（回落
        收敛路径），防止对同一信号每轮双开重派。
        """
        head = info["rec"] or {}
        sig_type = head.get("signal_type")
        if not sig_type:
            return False
        group = [
            r for r in records
            if r.get("kind") == DISPOSITION and r.get("admin_run_id") == rid
        ]
        if not any((r.get("result") or r.get("status")) == "failed" for r in group):
            return False
        memo = getattr(self, "_ptl_rescheduled_run_ids", None)
        if memo is None:
            memo = self._ptl_rescheduled_run_ids = set()
        # 容量封顶（item d4150cc64cf8）：补齐 docstring 承诺的「容量封顶同
        # DAEMON_ERROR_FP_MEMORY_LIMIT 惯例」实现，与 _writeoff_resume_
        # quiet_runids/_family_intake_mutex_skip_memo/_api_stall_metrics_seen
        # 姊妹 memo 同款——长驻 daemon 下每条 PTL 重派成功都向集合永久追加
        # 一个 rid，无淘汰时机单调增长；set 无序、防重语义只需近窗口，超限
        # 整体清空即可（被清锚最坏回落收敛路径重复判一次，无正确性影响）。
        if len(memo) > DAEMON_ERROR_FP_MEMORY_LIMIT:
            memo.clear()
        if rid in memo:
            return False
        # ② escalate=true 终结记录在场：升级人工是唯一出路，不重派
        for r in group:
            status = r.get("status") or r.get("result")
            if status and status != "pending" and r.get("escalate"):
                return False
        # ③ grace 门（组内最新记录时刻）：给 _worker 在飞收尾留窗口
        created_ts = []
        for r in group:
            dt = parse_ts(str(r.get("created") or ""))
            if dt is not None:
                created_ts.append(dt.timestamp())
        if not created_ts or now - max(created_ts) < grace:
            return False
        # ① 终态签名：run 转录末个 result 事件判定
        ev = self._run_last_result_event(rid)
        if not _result_event_is_prompt_too_long_api400(ev):
            return False
        group_spec = head.get("spec")
        # ④ 关联信号判定（daemon 级记法失配在 _orphan_signal_query_spec 修复）
        sig_query = _orphan_signal_query_spec(group_spec, sig_type)
        sig_rec = self.store.unhandled_signal_for(sig_query, sig_type)
        if sig_rec is None:
            return False
        # ⑤ 在飞互斥（同 interrupted 分支口径：组 spec 原形、排除本组 rid；
        # spec=None 哨兵退化宽口径时跳过判定）
        if group_spec and self._has_active_admin_run_for_spec(
            group_spec, exclude_run_id=rid
        ):
            self.logger.info(
                "admin_monitor",
                f"Skipping prompt_too_long reschedule for '{group_spec}' "
                f"(signal {sig_type}): active admin run already in flight "
                f"(run {rid})",
            )
            return False
        next_count = self._reschedule_count_for(group_spec, sig_type) + 1
        if next_count > self.reschedule_max:
            # ⑥ 限次用尽：critical 升级（人工介入出口，不自动重试）。
            # unhandled_for 去重锚点与收敛 ⑥ 升级共用——已有未处理升级
            # （同 (spec, signal_type)）在场时不再重复成条，仅补 escalate=True
            # 终结记录让本组进入 ② 豁免。
            if self.store.unhandled_for(sig_query, sig_type) is None:
                self.store.append(
                    attach_trigger(
                        {
                            "kind": ESCALATION,
                            "signal_type": sig_type,
                            # daemon 级升级落归一后值（None）——"global"/项目名
                            # 占位会被 unhandled_for(None,…) 类 daemon 级消费
                            # 漏看（同 interrupted 分支升级落盘口径）
                            "spec": sig_query,
                            "severity": "critical",
                            "description": (
                                f"Administrator 处置反复失败于 prompt_too_long/api 400"
                                f"（run {rid}）：底层信号 {sig_type} 已累计重派 "
                                f"{next_count - 1} 次仍未处理完成，达到上限 "
                                f"{self.reschedule_max}，停止自动重派，需人工介入"
                            ),
                            "evidence": (
                                f"final disposition group admin_run_id={rid}；"
                                f"run 转录 result 事件命中 prompt_too_long/"
                                f"api_error_status=400 终态签名；"
                                f"reschedule_count={next_count - 1} ≥ "
                                f"{self.reschedule_max}"
                            ),
                            "action_taken": (
                                "AdminMonitor 孤儿检测：prompt_too_long 处置失败"
                                "-重派超限转人工升级"
                            ),
                            "admin_run_id": rid,
                            "recommended_action": (
                                "人工处置底层信号：处置反复死于提示词超长，说明信号 "
                                "evidence 体量仍超限或提示词装配异常——先核对信号 "
                                "evidence 与注册表落盘，再人工执行裁决或 resolve 收口"
                            ),
                        }
                    )
                )
            self.store.append(
                {
                    "kind": DISPOSITION,
                    "status": "escalated",
                    "signal_type": sig_type,
                    "spec": group_spec,
                    "admin_run_id": rid,
                    "result": "escalated",
                    # escalate=True 终结记录：本组此后进入 ② 豁免（升级人工是
                    # 唯一出路，与收敛 ②/回写门 escalate 豁免同口径）
                    "escalate": True,
                    "actions_taken": (
                        "AdminMonitor 孤儿检测：prompt_too_long 处置失败-重派"
                        "超限升级人工，终结重派通道"
                    ),
                    "description": (
                        f"Administrator 处置反复失败已升级人工（run {rid}），"
                        f"终结重派通道"
                    ),
                }
            )
            self.logger.warning(
                "admin_monitor",
                f"Orphaned final disposition escalated to human after "
                f"prompt_too_long reschedule limit: {rid} (signal {sig_type}, "
                f"reschedule_count={next_count - 1})",
            )
            return True
        # ⑦ 限次未用尽：重建信号并重派（不经 _handle_signal——节流会把重派
        # 吞掉，同 interrupted 分支既有先例）
        signal = self._rebuild_dispatch_signal(sig_rec)
        if signal is None:
            return False
        # daemon 级信号 spec 归属：SIGNAL 记录 spec=None，与首次摄取唤起同源
        # 解析（evidence「项目名=」段 evidence_project 单源）回填——重派 run 的
        # 处置记录落同形 spec（项目名），_reschedule_count_for 按
        # (spec, signal_type) 聚合的计数跨轮自洽
        _backfill_spec_less_signal_spec(signal, sig_rec)
        # 重派携带瘦身 evidence：注入侧同源预算（prompt_builder._bounded_evidence
        # 单源，延迟导入防 admin_monitor 成为 agent_runner 包链下游）——存量肥大
        # 信号（6.6MB 事故形态）重派前即截断，注入侧 {evidence} 上限对重派
        # 同样兜底（双保险）。
        try:
            from core.agent_runner.prompt_builder import _bounded_evidence

            signal["evidence"] = _bounded_evidence(str(signal.get("evidence") or ""))
        except Exception:  # noqa: BLE001 — 瘦身失败不阻断重派（注入侧仍兜底）
            self.logger.warning(
                "admin_monitor",
                f"prompt_too_long reschedule evidence slimming failed (run {rid})",
            )
        # 预判守卫（与 interrupted 分支同点位、同「审计写入之前让路」语义）：
        # fixture 抑制 / 信号死法冷却 / 秒挂冷却 / 夜间断窗·provider 瞬断冻结
        # 命中即让路——superseded 审计与 reschedule_count 抬升在写痕之后无法
        # 回退，预判未过不写痕、不耗配额，下轮巡检重评。
        if self._fixture_invocation_suppressed(signal):
            return False
        if self._spec_intentionally_paused(signal.get("spec")):
            self.logger.info(
                "admin_monitor",
                f"Skipping prompt_too_long reschedule for frozen SPEC '{signal.get('spec')}' (signal {sig_type}, run {rid})",
            )
            return True
        _sig_cooled, _block_reasons = self._dispatch_precheck_guards(signal)
        if _sig_cooled:
            self.logger.info(
                "admin_monitor",
                f"Skipping prompt_too_long reschedule for "
                f"'{signal.get('spec')}' (signal {sig_type}): signal-kill "
                f"cooldown active (run {rid})",
            )
            return True
        _if_cooled, _if_remaining = self._instant_fail_gate(signal.get("spec"))
        if _if_cooled:
            self.logger.info(
                "admin_monitor",
                f"Skipping prompt_too_long reschedule for "
                f"'{signal.get('spec')}' (signal {sig_type}): instant-fail "
                f"cooldown active, {_if_remaining}s remaining (run {rid})",
            )
            return True
        if _block_reasons:
            self.logger.info(
                "admin_monitor",
                f"Skipping prompt_too_long reschedule for "
                f"'{signal.get('spec') or 'daemon'}' (signal {sig_type}): "
                f"night window/provider break avoidance (run {rid})",
            )
            return True
        # 审计留痕：superseded 记录携带 reschedule_count 新值（同 interrupted
        # 分支形态）；非 pending 记录不影响本组既有 final 判定。
        self.store.append(
            {
                "kind": DISPOSITION,
                "status": "superseded",
                "signal_type": sig_type,
                "spec": group_spec,
                "admin_run_id": rid,
                "result": "superseded",
                "reschedule_count": next_count,
                "actions_taken": (
                    "superseded by rescheduled disposition "
                    f"(signal {sig_rec.get('id')} prompt_too_long/api 400 "
                    f"terminal, evidence slimmed)"
                ),
                "description": (
                    f"Administrator 处置死于 prompt_too_long/api 400（run {rid}），"
                    f"底层信号 {sig_type} 仍未处理，自动重新入队 admin run"
                    f"（第 {next_count} 次重派，携带瘦身 evidence）"
                ),
            }
        )
        memo.add(rid)
        self.logger.warning(
            "admin_monitor",
            f"Rescheduling prompt_too_long-failed admin disposition for signal "
            f"{sig_type} on '{signal.get('spec') or 'daemon'}' (superseded run "
            f"{rid}, reschedule_count={next_count})",
        )
        self._invoke_administrator(signal, sig_rec)
        return True

    # ── 孤儿处置收敛的生效核查补记（evo-add-admin-orphan-disposition-effect-check）──

    def _converge_final_orphan_group(self, rid, info, records, now: float,
                                     grace: int) -> None:
        """final 处置组 ∧ 关联底层 SIGNAL 仍未收口 → 只读生效核查后收敛。

        「组已 final（_merge_admin_runs 口径：任一非 pending 记录在场）∧
        关联底层 SIGNAL 仍未收口（unhandled_signal_for 命中，escalated=true
        口径；组 spec 记法经 _orphan_signal_query_spec 单源归一：daemon 级
        None↔"global" ＋ SPEC_LESS 存储信号宽口径）」是「动作已执行、终态
        未落账」窗口死亡的永久滞留形态
        （2026-10-03 429 现场：partially-resolved 终态 + pending 占位 +
        信号 handled=false 滞留 21h+）。本分支按序设防：

        1. 幂等：组内已存在补记记录（source=orphan-backfill）→ 跳过；
        2. escalate=true 终结记录在场 → 升级人工是唯一出路（与回写门
           escalate 豁免同口径），不进入收敛；
        3. grace 门取组内最新记录时刻——刚落终态的组给 _worker 的回写窗口，
           避免与在飞收尾竞态（回写紧随终态 append，秒级窗口由 grace 兜住）；
        4. 健康组（信号已收口/已归档）在 unhandled_signal_for 未命中处
           原样返回——行为与旧「直接 continue」一致；
        5. 在飞互斥：同 spec 存在在飞 run（exclude_run_id=本组 rid）时信号
           归在飞 run 认领，不抢先收口；
        6. 生效核查通过 → append_orphan_backfill 补记 resolved（注明补记与
           依据）+ mark_signal_handled 收口关联信号；不通过 → 不补记，维持
           滞留并走既有孤儿升级路径（unhandled_for 已升级去重，fail-closed：
           宁可滞留升级，不可假闭环）。

        健康组不进入收敛分支的判据只用「关联 SIGNAL 未收口」——
        disposition 自身 handled 字段无 mutator（恒 false）、组内滞留
        pending 占位是健康组常态形，二者均不可作判据（design 判别锚点取证）。
        """
        group = [
            r for r in records
            if r.get("kind") == DISPOSITION and r.get("admin_run_id") == rid
        ]
        if not group:
            return
        # ① 幂等：已补记的组不再重复补记/收口（与信号已收口的天然幂等双保险
        # ——补记后 mark_signal_handled 收口，后续轮次在下方未命中处返回）
        # code-review item c743b21ac4c7：复用调用方 _recover_orphaned_dispositions
        # 已读取的轮首快照做存在性判定，免逐 final 组重复全文件读取
        # （组内补记只发生在本轮自身收敛之后，快照内已含历史补记，无新鲜度问题）
        if self.store.has_disposition_backfill(rid, records=records):
            return
        head = info["rec"] or {}
        group_spec = head.get("spec")
        sig_type = head.get("signal_type")
        if not sig_type:
            return
        # ② 组内已有 escalate=true 终结记录：升级人工是唯一出路，不收敛
        for r in group:
            status = r.get("status") or r.get("result")
            if status and status != "pending" and r.get("escalate"):
                return
        # ③ grace 门（组内最新记录时刻）：终态刚落账时 _worker 的信号回写
        # 可能仍在途，此时收口会与在飞收尾竞态
        created_ts = []
        for r in group:
            dt = parse_ts(str(r.get("created") or ""))
            if dt is not None:
                created_ts.append(dt.timestamp())
        if not created_ts or now - max(created_ts) < grace:
            return
        # ④ 健康组/信号已归档：关联 SIGNAL 已收口 → 与旧「直接 continue」一致
        sig_rec = self.store.unhandled_signal_for(
            _orphan_signal_query_spec(group_spec, sig_type), sig_type
        )
        if sig_rec is None:
            return
        # ⑤ 在飞互斥：同 spec 在飞 run（排除本组 rid）在场时不抢先收口；
        # spec 传组记录原形（"global" 占位参与精确过滤，None 哨兵退化为
        # 宽口径——宁可漏收敛不可抢在飞 run 的信号，方向 fail-closed）
        if self._has_active_admin_run_for_spec(group_spec, exclude_run_id=rid):
            return
        effective, evidence, superseded = self._orphan_group_effect_evidence(
            group, group_spec, now, sig_rec=sig_rec
        )
        if not effective:
            # ⑥ fail-closed：不补记，维持滞留，走既有孤儿升级路径
            # （unhandled_for 已升级去重——升级告警未被人工处理前不重复成条）；
            # 同时补 escalate=true 终结记录，本组此后整体进入 ② 豁免，
            # 不因人工 handled 后失去去重锚点而逐轮重复升级。
            # 去重查询与升级记录落盘统一经 _orphan_signal_query_spec 归一
            # （daemon 级与 SPEC_LESS 存储信号都写 spec=None——"global"/项目名
            # 占位记录会被 unhandled_for(None,…) 等 daemon 级查询漏掉）；
            # 组 DISPOSITION 保留原形，不在归一范围
            escal_spec = _orphan_signal_query_spec(group_spec, sig_type)
            if self.store.unhandled_for(escal_spec, sig_type) is None:
                self.store.append(
                    attach_trigger(
                        {
                            "kind": ESCALATION,
                            "signal_type": sig_type,
                            "spec": escal_spec,
                            "severity": "critical",
                            "description": (
                                f"Administrator 处置终态未收口（run {rid}）：处置组已终态但底层信号 "
                                f"{sig_type} 仍未收口，生效核查未找到动作已实际生效的真实状态证据，"
                                f"需人工介入"
                            ),
                            "evidence": (
                                f"final disposition group admin_run_id={rid}；"
                                f"关联信号未收口（escalated=true）；生效核查：{evidence}"
                            ),
                            "action_taken": (
                                "AdminMonitor 孤儿处置收敛核查：生效核查未通过，"
                                "不补记 resolved，升级人工（fail-closed）"
                            ),
                            "admin_run_id": rid,
                            "recommended_action": (
                                "人工核实处置动作是否实际生效：已生效可手动 resolve 收口信号，"
                                "未生效请人工处置该信号"
                            ),
                        }
                    )
                )
            # escalate=true 终结记录无条件补写（对齐 _reschedule_prompt_too_long_
            # final_group 同型分支口径，code-review item 4f84fbe49618）：已有
            # 未处理升级在场（如中断分支先行升级）时本组也须拿到该记录进入
            # ② 豁免，否则每轮巡检重复进入收敛分支执行全套生效核查；
            # unhandled_for 去重仅约束升级记录、不约束终结记录。
            self.store.append(
                {
                    "kind": DISPOSITION,
                    "status": "escalated",
                    "signal_type": sig_type,
                    "spec": group_spec,
                    "admin_run_id": rid,
                    "result": "escalated",
                    # escalate=true 终结记录：本组此后进入 ② 豁免（升级
                    # 人工是唯一出路，与回写门 escalate 豁免同口径）
                    "escalate": True,
                    "actions_taken": (
                        "AdminMonitor 孤儿处置收敛核查：生效核查未通过，"
                        "维持滞留并升级人工，终结收敛尝试"
                    ),
                    "description": (
                        f"孤儿处置组（run {rid}）生效核查未通过，已升级人工"
                    ),
                    "evidence": evidence,
                }
            )
            self.logger.warning(
                "admin_monitor",
                f"Orphaned final disposition group not effective, escalated "
                f"to human: {rid} (signal {sig_type} still unhandled)",
            )
            return
        if superseded:
            # 代际感知消解簿记（evo-admin-orphan-effect-generation-aware 1.2）：
            # 处置已实际生效、当前 frozen 为新一轮验证合法前移后的再冻结
            # （新代际）——旧处置组转记已消解终态留痕（不带 escalate=true，
            # ② 门语义不变）＋关联信号 mark_signal_handled 收口（⑦ 分支同款
            # 出口：既消解 handled=false 告警面污染，也使孤儿扫描 ④ 门此后
            # 自然跳过本组，回环抑制不依赖新增扫描豁免门）＋开立新代际信号
            # 留痕条目（类型键独立于旧组 sig_type，防 ④ 门同键回环）。
            # 与 ⑦ 同序同取向：补记留痕失败不落账不收口（下一轮重试）；
            # 收口失败不回滚补记。
            backfill = self.store.append_orphan_backfill(
                rid,
                sig_type,
                group_spec,
                actions_taken=(
                    "AdminMonitor 孤儿处置收敛：生效核查判定处置已生效、被新"
                    "代际取代，旧处置组转记已消解"
                    "（evo-admin-orphan-effect-generation-aware）"
                ),
                description=(
                    f"孤儿处置组（run {rid}）动作经处置后推进轨迹核查已实际"
                    f"生效，当前 frozen 为新一轮验证合法再冻结（新代际），"
                    f"旧处置组转记已消解并回链新代际条目（类型键 "
                    f"{_ORPHAN_SUPERSEDED_GENERATION_SIGNAL_TYPE}）"
                ),
                evidence=evidence,
            )
            if backfill is None:
                # 记录未落盘（文件损坏留底被拒写）：不收口信号、不开新代际
                # 条目，待下一轮重试（同 ⑦ 拒写取向）
                self.logger.error(
                    "admin_monitor",
                    f"Orphan disposition superseded backfill not persisted "
                    f"(refused), signal left unhandled: {rid}",
                )
                return
            handled = self.store.mark_signal_handled(
                sig_rec.get("id"),
                action_taken=(
                    "orphan-backfill：处置后存在合法推进轨迹（新代际取代），"
                    "旧处置组消解收口"
                ),
                result="resolved",
            )
            # 新代际信号条目：开立即终态/handled 留痕形态（不进未处理人工
            # 告警面、不触发人工升级或仲裁调查；冻结态本身的关注由既有解冻
            # 调度/监视机制负责），携带旧处置组引用与轨迹证据行引用。
            new_sig = self.store.append(
                {
                    "kind": SIGNAL,
                    "signal_type": _ORPHAN_SUPERSEDED_GENERATION_SIGNAL_TYPE,
                    "spec": group_spec,
                    "severity": "info",
                    "description": (
                        f"孤儿处置组（run {rid}）消解留痕：处置后存在指向 "
                        f"'{group_spec}' 的合法推进轨迹，处置已生效、当前 "
                        f"frozen 为新一轮验证合法再冻结（新代际）"
                    ),
                    "evidence": evidence,
                    "escalated": False,
                    "handled": True,
                    "handled_at": _utcnow_iso(),
                    "action_taken": (
                        "开立即终态回链留痕（不进未处理告警面、不触发人工"
                        "升级或仲裁调查）"
                    ),
                    "result": "superseded-generation",
                    "superseded_group": {
                        "admin_run_id": rid,
                        "signal_type": sig_type,
                        "backfill_id": backfill.get("id"),
                    },
                }
            )
            self.logger.info(
                "admin_monitor",
                f"Orphaned final disposition group superseded by new "
                f"generation, backfilled resolved: {rid} (signal {sig_type} "
                f"handled={'ok' if handled else '未命中'}, new-generation "
                f"entry={'ok' if new_sig else '拒写'})",
                {"evidence": evidence},
            )
            return
        # ⑦ 补记 resolved（append 新记录、注明补记与依据）+ 收口关联信号。
        # 按 _close_signal_preprobed 先例：留痕失败不阻断收口本身（反方向：
        # 收口失败也不回滚补记——补记是事实落账，信号下一轮仍会在此被重试）。
        backfill = self.store.append_orphan_backfill(
            rid,
            sig_type,
            group_spec,
            actions_taken=(
                "AdminMonitor 孤儿处置收敛：生效核查通过，补记 resolved "
                "（evo-add-admin-orphan-disposition-effect-check）"
            ),
            description=(
                f"孤儿处置组（run {rid}）动作经真实状态核查已实际生效，"
                f"补记终态并收口关联信号 {sig_type}"
            ),
            evidence=evidence,
        )
        if backfill is None:
            # 记录未落盘（文件损坏留底被拒写）：不收口信号，待下一轮重试
            self.logger.error(
                "admin_monitor",
                f"Orphan disposition backfill not persisted (refused), "
                f"signal left unhandled: {rid}",
            )
            return
        handled = self.store.mark_signal_handled(
            sig_rec.get("id"),
            action_taken="orphan-backfill：生效核查通过，补记 resolved 收口",
            result="resolved",
        )
        self.logger.info(
            "admin_monitor",
            f"Orphaned final disposition group backfilled resolved: {rid} "
            f"(signal {sig_type} handled={'ok' if handled else '未命中'})",
            {"evidence": evidence},
        )

    def _orphan_group_anchor_epoch(self, group) -> "float | None":
        """处置组完成锚点 = 组内最新记录 created 时刻（max）。

        处置记录无独立终态时间字段（admin_store append 仅 setdefault
        created），以组内最新记录的 created 为「处置完成」下界代际锚点，与
        既有 grace 门 ③ 的 max(created) 口径一致
        （evo-admin-orphan-effect-generation-aware 1.1）。全组无可解析
        created → None（无法建立代际窗口，调用方按无轨迹 fail-closed 处理）。
        """
        created_ts = []
        for r in group:
            dt = parse_ts(str(r.get("created") or ""))
            if dt is not None:
                created_ts.append(dt.timestamp())
        return max(created_ts) if created_ts else None

    def _orphan_group_effect_evidence(self, group, group_spec, now: float,
                                      sig_rec=None):
        """只读核查处置组动作是否已实际生效。

        返回 (effective: bool, evidence: str, superseded: bool)——
        superseded=True 表示「已生效、被新代际取代」
        （evo-admin-orphan-effect-generation-aware：处置组完成锚点后存在
        指向该 spec 的合法推进轨迹成功行，当前 frozen 为新一轮验证合法
        前移后的再冻结），调用方据此走消解簿记出口而非普通补记。

        证据源只看真实状态（禁止以处置记录文本自证——记录 summary 声称
        「已计划/已执行」不构成证据，spec「生效核查不看记录自证」场景）。
        证据为按处置动作类型的家族并集，依序尝试、任一家族命中即判定生效；
        全部家族未命中维持 fail-closed（宁可滞留升级，不可假闭环）：

        - 组 spec 为具体 spec：STATE 的 frozen 标记与 status 推进——解冻类
          动作生效签名 = frozen=False 且 status 离开 blocked（design D2）；
          STATE 是该形态的持久真实状态源（日志轮转不丢），单源即可判定。
          STATE 无条目（被并发软删等）→ 回退 global/None 同门（下方家族）。
          frozen=True 不再直接判「未生效」短路（STATE 单源不识别代际关系
          的实证缺口：处置生效→新代际再冻结被误判为处置未生效）——先核查
          处置组完成锚点（组内最新记录 created）之后是否出现指向该 spec 的
          合法推进轨迹成功行（``Transition:`` / ``Gate transition:`` 两族，
          读面复用解冻族读面、匹配谓词独立），命中判「已生效、被新代际
          取代」；轨迹缺失或日志不可用维持现行 fail-closed 升级语义零变化。
        - ①解冻留痕（日志候选集）：组记录 created 邻域时间窗内的解冻族
          Transition 留痕（blocked → 其他，channel=manual/recovery），命中行
          spec 名须与目标 spec 名候选集相交（item 4e424d73e4f6；全局组候选集
          为空时本家族跳过），检索面覆盖 fenix-harness.log 及轮转备份
          （evo-admin-orphan-effect-evidence-expansion）。
        - ②提交类旁证（新增）：对账窗口内 git log——merge commit 提交消息
          含目标 spec 名（合并目标分支名），或归档收尾提交（非 merge，消息
          同时含 spec 名、家族前缀与收尾关键词；单一条件不命中防假阳性）。
        - ③STATE 旁证（新增，仅 global/None 组）：从组记录 actions_taken/
          evidence 或关联 SIGNAL 记录提取明确 spec 名 token（提取不到不猜、
          跳过本家族），回退 state_machine.read_one 按同门判据核查；STATE
          无条目/读取失败按无证据处理（fail-closed）。

        处置记录文本仅可作提取 spec 名与建立对账窗口的指针，不构成生效
        证据本身（「禁止记录自证」约束对新增家族同样适用）。
        """
        sig_spec = _normalize_orphan_group_spec(group_spec)
        if sig_spec is not None:
            try:
                entry = self.state_machine.read_one(sig_spec)
            except Exception as e:  # noqa: BLE001 — 状态读取失败按无状态对账
                self.logger.debug(
                    "admin_monitor",
                    f"orphan effect check: STATE read failed for '{sig_spec}': {e}",
                )
                entry = None
            if entry:
                frozen = bool(entry.get("frozen"))
                status = str(entry.get("status") or "")
                if not frozen and status and status != "blocked":
                    # 已推进 spec 的 True 短路保持前置（不给已推进 spec 增加
                    # 日志扫描成本，design 成本边界）
                    return True, (
                        f"STATE '{sig_spec}' frozen=False status={status}（已解冻推进）"
                    ), False
                if frozen:
                    # 代际感知（evo-admin-orphan-effect-generation-aware 1.1）：
                    # frozen=True 短路分支内先核查处置组完成锚点之后的合法
                    # 推进轨迹——命中判「已生效、被新代际取代」，不再以状态
                    # 快照单源判「处置未生效」误伤新代际。
                    anchor = self._orphan_group_anchor_epoch(group)
                    if anchor is not None:
                        traj = self._read_recent_advance_trajectories(
                            anchor, now, sig_spec
                        )
                        if traj:
                            return True, (
                                f"处置组完成锚点后存在指向 '{sig_spec}' 的合法"
                                f"推进轨迹 {len(traj)} 条（首条：{traj[0]}）——"
                                f"处置已生效，当前 frozen 为新一轮验证合法再冻结"
                                f"（新代际）"
                            ), True
                return False, (
                    f"STATE '{sig_spec}' frozen={frozen} "
                    f"status={status or '缺失'}（未见解冻推进）"
                ), False
        # 日志对账窗（组记录 created 邻域）：下界 = 最早记录 − 松弛，上界 = now
        starts = []
        for r in group:
            dt = parse_ts(str(r.get("created") or ""))
            if dt is not None:
                starts.append(dt.timestamp())
        if not starts:
            return False, "组记录无可解析 created 时刻，无法建立日志对账窗口", False
        window_start = min(starts) - _ORPHAN_EFFECT_LOG_SLACK_SECONDS
        # ①②③ 三家族都以「目标 spec 名」为匹配锚点：先做不猜提取（组记录
        # 文本 → 关联 SIGNAL 记录）；具体 spec 组的 spec 名本身即锚点。
        # 解冻族同样锚定（code-review item 4e424d73e4f6）：只按「任意 spec
        # blocked → …」匹配会把窗口内其他 spec 的人工/恢复解冻当本组证据
        # 假闭环收口；全局组候选集为空时解冻族跳过维持 fail-closed。
        spec_names = self._extract_orphan_group_spec_names(group, sig_rec)
        if sig_spec is not None and sig_spec not in spec_names:
            spec_names.insert(0, sig_spec)
        if spec_names:
            # ① 解冻留痕（日志候选集：fenix-harness.log + 轮转备份；spec 名锚定）
            hits = self._read_recent_unfreeze_transitions(
                window_start, now, spec_names=spec_names)
            if hits:
                return True, (
                    f"日志对账窗口内解冻族 Transition 留痕 {len(hits)} 条"
                    f"（首条：{hits[0]}）"
                ), False
            # ② 提交类旁证：merge commit / 归档收尾提交（git 只读查询）
            commit_ev = self._orphan_commit_evidence(window_start, now, spec_names)
            if commit_ev:
                return True, commit_ev, False
            # ③ STATE 旁证（仅 global/None 组：具体 spec 组上方已按单源判定）
            if sig_spec is None:
                state_ev = self._orphan_state_corroboration_evidence(spec_names)
                if state_ev:
                    return True, state_ev, False
        miss = "对账窗口内无解冻族 Transition 留痕/提交类旁证/STATE 旁证"
        if not spec_names:
            miss += "（spec 名不可提取，STATE/提交家族无锚点跳过）"
        return False, (
            f"{miss}（window_start={from_epoch(window_start).isoformat()}）"
        ), False

    def _extract_orphan_group_spec_names(self, group, sig_rec=None) -> list:
        """从组记录文本提取目标 spec 名候选（提取不到不猜，仅作匹配指针）。

        提取顺序（design「spec 名提取」节）：组内 DISPOSITION 记录
        actions_taken/evidence 文本 → 关联 SIGNAL 记录 description/evidence
        文本。token 形态为 ≥3 段小写 kebab-case；fenix/<spec>-<ts> 分支记法
        剥尾部 ≥10 位纯数字派发时间戳得 spec 名（-7c1997 类十六进制短后缀
        是 spec 名组成部分，不剥）；admin-global-<ts> run id 剥 ts 后的占位
        残渣丢弃。去重保序并截断到 _ORPHAN_SPEC_NAME_TOKEN_LIMIT。误取由
        STATE 无条目/提交消息不匹配兜底（fail-closed），提取结果本身不构成
        生效证据。
        """
        texts = []
        for r in group:
            # 双键兜底（item ab8ae209399b）：DISPOSITION 族动作文本双拼写
            # 并存——append_admin_final 等规范写点落单数 action_taken，
            # monitor 直-append 与存量补记落复数 actions_taken
            texts.append(str(r.get("actions_taken") or r.get("action_taken") or ""))
            texts.append(str(r.get("evidence") or ""))
        if sig_rec is not None:
            texts.append(str(sig_rec.get("description") or ""))
            texts.append(str(sig_rec.get("evidence") or ""))
        names = []
        placeholder_residue = f"admin-{_ORPHAN_GLOBAL_SPEC_PLACEHOLDER}"
        for text in texts:
            for tok in _ORPHAN_SPEC_NAME_TOKEN_RE.findall(text):
                name = _ORPHAN_SPEC_TOKEN_DISPATCH_TS_RE.sub("", tok)
                if not name or name == placeholder_residue:
                    continue
                if name not in names:
                    names.append(name)
                if len(names) >= _ORPHAN_SPEC_NAME_TOKEN_LIMIT:
                    return names
        return names

    @staticmethod
    def _is_orphan_finalize_commit(subject: str, spec_name: str) -> bool:
        """归档收尾提交判定：spec 名 ∧ 家族前缀 ∧ 收尾关键词三条件同时在场。

        单一条件（仅 spec 名或仅前缀）不命中——防提交消息假阳性误收口
        （spec「提交消息假阳性不误判」场景）。spec 名匹配与
        _is_orphan_merge_commit 同款 token 边界负向前后视（code-review item
        9251b2fb3793）：裸 ``name in subject`` 子串匹配在 spec 名互为前缀
        （fix-x vs fix-x-y）时，窗口内前缀兄弟 spec 的归档收尾提交三条件全
        中、被当本组处置旁证假闭环收口；仅放宽名后紧跟 ``-<≥10 位数字>``
        派发时间戳分支记法（_ORPHAN_MERGE_TS_LOOKAHEAD），不命中由调用方
        回落其余家族，fail-closed 取向不变。
        """
        if re.search(
            r"(?<![\w-])" + re.escape(spec_name) + _ORPHAN_MERGE_TS_LOOKAHEAD,
            subject,
        ) is None:
            return False
        if not any(p in subject for p in _ORPHAN_EFFECT_FINALIZE_COMMIT_PREFIXES):
            return False
        return any(k in subject for k in _ORPHAN_EFFECT_FINALIZE_COMMIT_KEYWORDS)

    @staticmethod
    def _is_orphan_merge_commit(subject: str, spec_name: str) -> bool:
        """merge commit 家族锚点判定（code-review item f12f9a282a95）。

        裸 ``name in subject`` 子串匹配在 spec 名互为前缀（fix-x vs fix-x-y）
        时，窗口内合并的是另一 spec 的分支（"Merge branch 'fenix/fix-x-y-…'"
        含 "fix-x" 子串）也会命中本组——被当「处置动作已实际生效」的提交类
        旁证收口底层信号，正是本机制 fail-closed 要防的假闭环。此处对齐
        _ORPHAN_SPEC_NAME_TOKEN_RE 的负向前后视做 token 边界匹配，仅放宽名后
        紧跟 ``-<≥10 位数字>``（分支记法 fenix/<name>-<派发时间戳> 的既有形态，
        纯 token 边界会把真实 merge-back 误拒；≥10 位口径与
        _ORPHAN_SPEC_TOKEN_DISPATCH_TS_RE 一致，-7c1997 类十六进制短后缀仍算
        spec 名组成部分、不误放行；数字段尾锚定到串尾或引号/空白/常见标点
        分隔符（code-review f87ef32726a2，模式见
        _ORPHAN_MERGE_TS_LOOKAHEAD），「时间戳段后仍有后缀」形态与该剥离
        正则同向不误放行）。不命中由调用方回落其余家族，fail-closed
        取向不变。
        """
        return re.search(
            r"(?<![\w-])" + re.escape(spec_name) + _ORPHAN_MERGE_TS_LOOKAHEAD,
            subject,
        ) is not None

    def _git_log_commit_subjects(self, extra_args: list) -> list:
        """只读 git log（HEAD 历史），返回 [(committer_ts, subject)]；失败返回 []。

        通道参照 core/code_review._git / core/deliverables._git_log_path_history
        既有先例（subprocess git -C <project_root>，硬超时）；git 不可用/非
        仓库/查询失败一律返回空列表（提交类家族按无证据处理，fail-closed）。
        """
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.project_root), "log",
                 "--format=%ct%x1f%s"] + list(extra_args),
                capture_output=True,
                text=True,
                timeout=_ORPHAN_EFFECT_GIT_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as e:
            self.logger.debug(
                "admin_monitor",
                f"orphan effect check: git log {extra_args} failed: {e}",
            )
            return []
        if proc.returncode != 0:
            self.logger.debug(
                "admin_monitor",
                f"orphan effect check: git log exit={proc.returncode} "
                f"stderr={(proc.stderr or '').strip()[:200]}",
            )
            return []
        out = []
        for line in proc.stdout.splitlines():
            ts_s, sep, subject = line.partition("\x1f")
            if not sep or not ts_s.strip().isdigit():
                continue
            out.append((int(ts_s.strip()), subject))
        return out

    def _orphan_commit_evidence(self, window_start: float, now: float,
                                spec_names: list):
        """提交类旁证：对账窗口内 merge commit / 归档收尾提交（只读 git log）。

        (a) merge commit：``git log --merges`` 窗口内提交且消息含目标 spec 名
        （合并目标分支名；token 边界锚定见 _is_orphan_merge_commit，item
        f12f9a282a95）；(b) 归档收尾提交：非 merge 提交且消息同时含目标
        spec 名与归档收尾家族前缀（+收尾关键词）。两类均须提交时间（committer
        ts）落在对账窗内。命中返回证据字符串，全不命中/git 失败返回 None
        （该家族按无证据处理，不阻塞其余家族，fail-closed）。

        git 侧窗口剪枝（code-review item 503369e85097）：两条 log 均带
        ``--since``（git 按提交者时刻剪枝，与 %ct 同字段、与 Python 侧窗口
        过滤同口径），避免大仓库先枚举全部历史后才在 Python 侧过滤；Python
        侧窗口过滤保留作双保险（git --since 在乱序日期的历史拓扑上有漏提交
        可能，漏判方向与「无证据」同路 fail-closed，不加严）。
        """
        since = datetime.fromtimestamp(window_start, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S+00:00"
        )
        merges = self._git_log_commit_subjects(["--merges", f"--since={since}"])
        finalizes = self._git_log_commit_subjects(["--no-merges", f"--since={since}"])
        for name in spec_names:
            for ts, subject in merges:
                if (window_start <= ts <= now
                        and self._is_orphan_merge_commit(subject, name)):
                    return (
                        f"对账窗口内 merge commit 提交消息含目标 spec 名 '{name}'"
                        f"（{from_epoch(ts).isoformat()}：{subject[:120]}）"
                    )
            for ts, subject in finalizes:
                if (window_start <= ts <= now
                        and self._is_orphan_finalize_commit(subject, name)):
                    return (
                        f"对账窗口内归档收尾提交命中目标 spec 名 '{name}'"
                        f"（{from_epoch(ts).isoformat()}：{subject[:120]}）"
                    )
        return None

    def _orphan_state_corroboration_evidence(self, spec_names: list):
        """STATE 旁证（global/None 组末位家族）：提取的 spec 名回退 read_one
        按「frozen=False 且 status 离开 blocked」同门判据核查。

        STATE 无条目/读取失败按无证据跳过该候选（不猜、不假闭环）；任一候选
        命中返回证据字符串，全不命中返回 None。
        """
        for name in spec_names:
            try:
                entry = self.state_machine.read_one(name)
            except Exception as e:  # noqa: BLE001 — 读取失败按无证据跳过
                self.logger.debug(
                    "admin_monitor",
                    f"orphan effect check: STATE read failed for '{name}': {e}",
                )
                continue
            if not entry:
                continue
            frozen = bool(entry.get("frozen"))
            status = str(entry.get("status") or "")
            if not frozen and status and status != "blocked":
                return (
                    f"STATE '{name}'（提取 spec 名旁证）frozen=False "
                    f"status={status}（已解冻推进）"
                )
        return None

    def _iter_recent_state_transition_entries(self, since_epoch: float,
                                              until_epoch: float):
        """状态推进留痕日志家族的共享读面（evo-admin-orphan-effect-generation-
        aware 1.1 自 _read_recent_unfreeze_transitions 收敛单点）。

        候选集 = fenix-harness.log + fenix-harness.log.1.._LOG_ROTATION_BACKUPS（日志轮转
        不丢证据：留痕可能已轮转出当前日志尾部，落入备份文件）。按对账窗口
        过滤：mtime 早于窗口起点的文件整体跳过（只含更老条目，与跨日复发
        检索同款剪枝），行级再按时间戳窗内截取；逐文件尾部限量
        （_TAIL_ERROR_READ_BYTES），最坏成本与跨日复发检索同量级。

        产出 component=state_machine ∧ level=INFO ∧ 时间戳落在
        [since_epoch, until_epoch] 的已解析日志条目（日志时序序——轮转文件
        从最老 .N 起迭代）；匹配谓词由各消费方自持（解冻族 / 推进轨迹族）。
        读取/解析失败按空迭代处理（fail-closed：消费方按无证据返回）。
        """
        log_dir = self.project_root / ".fenix" / "logs"
        # 轮转序倒序迭代（fenix-harness.log.5 最老 → … → .1 → 当前），命中保持
        # 日志时序序（首条 = 窗内最老留痕，与单文件时代语义一致）
        candidates = [f"fenix-harness.log.{i}" for i in range(_LOG_ROTATION_BACKUPS, 0, -1)]
        candidates.append("fenix-harness.log")
        for name in candidates:
            log_file = log_dir / name
            try:
                st = log_file.stat()
            except OSError:
                continue  # 文件不存在/不可 stat：候选集按实际在场的文件算
            if st.st_mtime < since_epoch:
                continue  # mtime 剪枝：最后写入早于窗口起点 → 只含更老条目
            try:
                # 边界判定与 _read_tail_error_entries 同款（code-review item
                # 96293d84951d），已收敛到 _read_tail_lines 单点
                first_line_truncated, data = _read_tail_lines(
                    log_file, _TAIL_ERROR_READ_BYTES)
            except OSError:
                continue
            lines = data.splitlines()
            if first_line_truncated:
                lines = lines[1:]  # 丢弃 seek 可能截断的首行
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                if entry.get("component") != "state_machine":
                    continue
                if entry.get("level") != "INFO":
                    continue
                ts = parse_ts(str(entry.get("timestamp") or ""))
                if ts is None or not since_epoch <= ts.timestamp() <= until_epoch:
                    continue
                yield entry

    def _read_recent_unfreeze_transitions(self, since_epoch: float,
                                          until_epoch: float,
                                          spec_names: list) -> list:
        """日志候选集尾部（逐文件 ≤256KB）检索时间窗内解冻族 Transition 留痕。

        读面（轮转候选集 / mtime 剪枝 / 尾部限量 / 行级时间戳过滤）复用
        ``_iter_recent_state_transition_entries`` 单点；匹配谓词自持：
        _finish_transition 成功行形态 ``Transition: <spec> blocked → <new>``
        且 context.channel ∈ {manual, recovery}（人为裁决通道）；刻意不匹配
        "Gate transition: " 前缀（门禁自动逃生门非人为证据）。
        ``spec_names`` 为目标 spec 名锚定集合（code-review item 4e424d73e4f6，
        对齐推进轨迹家族 ``m.group(1) != spec_name`` 的锚定口径）：命中行
        spec 名须与锚定集合相交才计为证据——不锚定时对账窗口内任意其他
        spec 的人工/恢复解冻都会被当本组处置已生效的证据假闭环收口。
        返回人类可读留痕摘要列表（日志时序序）；解析失败/锚定集合为空按无
        证据返回空列表（fail-closed：不补记，维持滞留升级）。
        """
        anchored = set(spec_names)
        hits = []
        for entry in self._iter_recent_state_transition_entries(
            since_epoch, until_epoch
        ):
            m = _ORPHAN_UNFREEZE_TRANSITION_RE.match(str(entry.get("message") or ""))
            if m is None:
                continue
            if m.group(1) not in anchored:
                continue  # spec 名锚定目标候选集，不认其他 spec 的解冻留痕
            ctx = entry.get("context")
            channel = str(ctx.get("channel") or "") if isinstance(ctx, dict) else ""
            if channel not in _ORPHAN_EFFECT_DELIBERATE_CHANNELS:
                continue
            note = ctx.get("note") if isinstance(ctx, dict) else None
            hits.append(
                f"{m.group(1)} blocked → {m.group(2)} "
                f"(channel={channel}, note={note or ''})"
            )
        return hits

    def _read_recent_advance_trajectories(self, since_epoch: float,
                                          until_epoch: float,
                                          spec_name: str) -> list:
        """检索时间窗内指向 spec_name 的合法推进轨迹成功行
        （evo-admin-orphan-effect-generation-aware 1.1）。

        读面复用 ``_iter_recent_state_transition_entries``（尾部限量/轮转
        候选集/mtime 剪枝同款）；匹配谓词按轨迹契约独立定义
        （MUST NOT 逐字复用解冻族谓词）：

        - ``Transition:`` 与 ``Gate transition:`` 两族成功行前缀都认
          （testing→verified 走前者 channel=auto；复位直通道 blocked→testing
          走后者 channel=recovery）；
        - from→to 须属合法迁移（前缀各族对表：普通族查 VALID_TRANSITIONS、
          门禁族查 GATE_TRANSITIONS）；
        - spec 名与目标 spec 精确锚定；
        - channel 不限（auto/manual/recovery 皆认）——frozen spec 的自动
          推进本就被冻结剥离拦截（state_machine 冻结剥离出口），锚点后能
          出现合法前移必然先有解冻/复位动作发生，方向安全。

        返回人类可读轨迹摘要列表（日志时序序，含行时间戳供证据回链）；
        无命中/读取失败返回空列表（调用方维持 fail-closed 升级语义）。
        """
        hits = []
        for entry in self._iter_recent_state_transition_entries(
            since_epoch, until_epoch
        ):
            message = str(entry.get("message") or "")
            m = _ORPHAN_ADVANCE_GATE_TRANSITION_RE.match(message)
            if m is not None:
                table, family = GATE_TRANSITIONS, "gate"
            else:
                m = _ORPHAN_ADVANCE_TRANSITION_RE.match(message)
                if m is None:
                    continue
                table, family = VALID_TRANSITIONS, "transition"
            if m.group(1) != spec_name:
                continue  # spec 名精确锚定目标 spec，不认其他 spec 的轨迹
            if m.group(3) not in table.get(m.group(2), []):
                continue  # from→to 须属合法迁移
            ctx = entry.get("context")
            channel = str(ctx.get("channel") or "") if isinstance(ctx, dict) else ""
            label = "Gate transition" if family == "gate" else "Transition"
            hits.append(
                f"{m.group(1)} {m.group(2)} → {m.group(3)} "
                f"(channel={channel or 'unknown'}, {label}, "
                f"ts={entry.get('timestamp')})"
            )
        return hits

    def _run_has_interrupted_marker(self, admin_run_id: str) -> bool:
        """检查 admin_run_id 对应的 run 产物是否含 interrupted 标记（已知 daemon 中断）。

        fix-graceful-shutdown-agents：admin agent 被 daemon 优雅退出终止时，agent_runner
        会向 `.fenix/runs/<admin_run_id>.jsonl` 追加 `{"type": "interrupted"}` 记录。孤儿
        检测据此区分"已知中断"（与 run 共存）与"疑似崩溃"（run 无标记）。run 文件被 prune
        删除或读不到标记，一律按 False（无证据 → 升级兜底，保守方向）。

        路径解析复用 `_admin_run_file`（含 archive 回退）——run 被「runs 保留」规则
        移入 `archive/` 后，只看顶层会漏掉标记，使已知中断被误判为疑似崩溃。

        code-review item 346ecee6af03：只做尾部限量读（``_RUN_TAIL_READ_WINDOW``
        窗口，边界判定范式同 ``_run_terminal_status``）——标记由 daemon 退出路径
        O_APPEND 追加，其后 run 进程已死不再有新写入（启动补写扫描只对**无**终态
        事件的文件追加，含标记的文件不会被再写），标记恒在文件尾部。孤儿巡检每轮
        对每个超宽限 pending 组各调一次，全量逐行读的 IO 开销随转录体积（admin
        处置实测数十 MB）线性增长，无必要。窗口未命中 → False，仍走「疑似崩溃 →
        升级兜底」的既有保守方向，不损失正确性。

        Args:
            admin_run_id: admin disposition 的 admin_run_id（形如 admin-<spec>-<ts>）。
        """
        run_file = self._admin_run_file(admin_run_id)
        if run_file is None:
            return False
        try:
            # 边界判定（code-review item 190881dd0168，对齐
            # _run_terminal_status）已收敛到 _read_tail_lines 单点：完整行
            # 起点保留；仅 mid-line 切入时丢截断残段（残段 JSON 解析失败本就
            # 跳过，显式丢弃不靠解析失败兜底）。
            first_line_truncated, tail = _read_tail_lines(
                run_file, _RUN_TAIL_READ_WINDOW)
        except OSError:
            return False
        lines = tail.split("\n")
        if first_line_truncated:
            lines = lines[1:]
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and entry.get("type") == "interrupted":
                return True
        return False

    def _admin_run_file(self, admin_run_id: str):
        """定位 admin run 产物文件：先顶层 `.fenix/runs/`，再 `archive/`。

        run 收工后被「runs 保留」清理移入 `archive/`（见 Fenix Harness 主循环
        runs_retention_check），届时顶层已不存在——只 glob 顶层会让所有依赖
        run 文件的死亡判定突然失明（文件缺失）。归档副本也不再永久保留（SPEC
        归档即清理、无主产物天龄兜底，fix-run-cleanup-attach-spec-archive D1/D2），
        两处均无 → None。

        Args:
            admin_run_id: admin disposition 的 admin_run_id。

        Returns:
            Path（存在）或 None。
        """
        runs_dir = self.project_root / ".fenix" / "runs"
        for candidate in (runs_dir / f"{admin_run_id}.jsonl",
                          runs_dir / "archive" / f"{admin_run_id}.jsonl"):
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue
        return None

    def _run_file_has_terminal_state(self, admin_run_id: str) -> bool:
        """run 产物文件存在且**末条非空行**为终态事件 → 确认该 admin run 已死。

        终态事件类型取自 `core/agent_runner/liveness.py:RUN_TERMINAL_EVENT_TYPES`
        真源（result/interrupted/error/cancelled 等）。判定用**末行**而非全文，
        委托 liveness 的末行语义原语 ``_file_tail_is_terminal``（64KB 尾读窗口
        + 全量逐行回退，对齐 dashboard classify_run 只看末行）：末行终态即 run
        已明确终结；「早先写过终态又被后续事件续写」的形态末行非终态 → 不判死
        （code-review c2f94a923839：旧实现委托 _file_has_terminal_event 逐行
        扫描、任一行命中即真，实为任意行口径——终态后被续写的文件会把仍存活
        的 admin run 误判死亡，落「疑似 daemon 重启/崩溃」误报；末行口径不依赖
        写入侧「终态后置」不变式）。读失败/无末行 → False（非死亡证据，保守
        不升级）。

        Args:
            admin_run_id: admin disposition 的 admin_run_id。
        """
        run_file = self._admin_run_file(admin_run_id)
        if run_file is None:
            return False
        try:
            from core.agent_runner.liveness import _file_tail_is_terminal
        except Exception:
            return False
        try:
            return bool(_file_tail_is_terminal(run_file))
        except OSError:
            return False

    def _detect_restart_failure(self, now: float):
        """restart_request 存在且过期 → 重启未完成 → 升级人工。

        返回值约定（code-review item fc9bcd6de005）：恒返回 []——升级记录
        直接经 store.append 落盘，不经 run_once 的信号汇总消费（唯一调用处
        不接收返回值），与其他 _detect_* 的「返回信号 dict 列表交由 run_once
        汇总派发」语义不同，勿据返回值做汇总或派发。

        admin 请求重启后由 supervisor 负责实际重启并清除 restart_request。
        若文件一直存在，说明 supervisor 未运行或重启失败，需人工介入。
        fix-supervisor-hosting-chain D5：recommended_action 按托管态分支——
        unmanaged/stopped 时指引经 Dashboard「安装托管」或 /fenix-setup 恢复
        托管（MUST NOT 出现「手动启动 .fenix/bin/fenixd_supervisor.py」这类
        会绑定到框架主树的直接命令）；managed 时指引检查 supervisor 进程与
        daemon 排水状态。
        """
        rr = self.project_root / ".fenix" / "restart_request"
        if not rr.exists():
            return []
        try:
            mtime = rr.stat().st_mtime
        except OSError:
            return []
        if now - mtime < RESTART_REQUEST_TIMEOUT_MINUTES * 60:
            return []  # 刚请求，窗口内不升级
        if self.store.unhandled_for(None, "restart_failed") is not None:
            return []
        # 托管态分支（D5）：不直接调 .fenix/bin/fenixd_supervisor.py
        try:
            from core.fenix_session import hosting_state

            state = hosting_state(self.project_root)
        except Exception:
            state = "stopped"
        if state == "managed":
            rec_action = (
                "检查 supervisor 进程与 daemon 排水状态：确认 supervisor 存活、"
                "daemon 未卡在排水（admin.shutdown_drain_seconds 窗口内仍有关闭中"
                "的 run），必要时重启 supervisor 使配置生效"
            )
        else:
            rec_action = (
                "本项目未受 supervisor 托管：经 Dashboard 项目页「安装托管」或 "
                "/fenix-setup 恢复 supervisor 托管，恢复后该 restart_request 会被"
                "supervisor 消费并重启 daemon"
            )
        self.store.append(
            {
                "kind": ESCALATION,
                "signal_type": "restart_failed",
                "spec": None,
                "severity": "critical",
                "description": (
                    "daemon 重启请求未完成：.fenix/restart_request 存在超过 "
                    f"{RESTART_REQUEST_TIMEOUT_MINUTES} 分钟，supervisor 未重启 daemon"
                ),
                "evidence": f"restart_request mtime={mtime}，supervisor 应清除该文件",
                "action_taken": "AdminMonitor 重启验证：请求未完成自动升级",
                "recommended_action": rec_action,
            }
        )
        # 恒返回 []（code-review item fc9bcd6de005，语义见 docstring 返回值约定）
        return []

    def _spec_intentionally_paused(self, spec) -> bool:
        """spec 的 STATE 条目人工冻结三重判据只读判定（spec 空/读取异常按未冻结）。"""
        try:
            return bool(spec) and _is_intentionally_paused(self.state_machine.read_one(spec) or {})
        except Exception:
            return False

    def _dispatch_precheck_guards(self, signal: dict) -> tuple:
        """唤起前预判守卫判定单源（code-review item 052de970a16f）。

        信号死法冷却与夜间断窗/provider 瞬断冻结两个预判此前在
        _retry_due_dispatch_failures（占锚 bump 前）、孤儿处置重派
        （superseded 审计写入前）与 _invoke_administrator（权威判定）三处
        各手写一份同构 try 兜底，判定口径靠注释约定一致——单点演进漏改
        任一副本即出现「预判放行而权威拦截」或反向的口径漂移。收编为本
        辅助后三处复用同一谓词；各调用点保留差异化日志、落痕与控制流
        （continue / return False），取用次序与原手写序一致（冷却在前、
        断窗在后，两预判之间的秒挂冷却门控留在各调用点原位）。

        返回二元组 ``(sig_cooled, block_reasons)``：

        - ``sig_cooled``：spec 处信号死法冷却期为 True（spec 为空/替身缺
          方法/调用异常一律 False，fail-open 不误伤半初始化实例）。
        - ``block_reasons``：夜间断窗/provider 瞬断冻结命中原因短语列表
          （``_night_dispatch_block_reasons`` 的 try 兜底结果，异常按空表
          处理）。两谓词均先行求值，调用点按各自原次序取用。

        只判定不落痕——落痕与控制流由调用方按通道形态补。
        """
        try:
            _sig_spec = signal.get("spec")
            sig_cooled = (
                bool(_sig_spec)
                and callable(getattr(self.agent_runner, "is_signal_kill_cooldown", None))
                and self.agent_runner.is_signal_kill_cooldown(_sig_spec) is True
            )
        except Exception:
            sig_cooled = False
        try:
            block_reasons = self._night_dispatch_block_reasons()
        except Exception:
            block_reasons = []
        return sig_cooled, block_reasons

    def _night_dispatch_block_reasons(self) -> list:
        """admin 唤起避让判定（evo-add-night-window-inflight-guard 2.1）。

        两不派条件（design D2，与信号死法冷却同位、同样作用于人工显式
        触发——本闸语义是「保护 run 不进必死窗口」而非「抑制噪音召唤」，
        断窗/冻结期内人工唤起同样必死）：

        - provider 瞬断冻结态：复用
          ``agent_runner.is_global_transient_break_active``（
          provider_circuit.is_global_transient_break 的委托别名）；替身缺
          该方法/调用异常按未冻结处理（fail-open，替身/半初始化实例不误伤）。
        - 夜间断窗期：窗配置与解析复用 core.code_fix 单源（design D3，不
          引入第二份窗配置），键 ``admin.code_review_fix.night_quiet_window``
          （与 code-fix 车道同键同缺省）；本地时区当前时刻落任一窗
          ``[start, end)`` 即命中；多窗列表（evo-add-review-night-defer-
          snapshot-writeoff 1.3）命中任一窗即避让，原因短语含全部命中窗
          区间；空串/off 显式禁用窗则不避让。配置读取/解析/导入异常一律
          按无窗处理——观测失败 MUST NOT 阻断唤起主路径。

        返回命中原因短语列表（空＝不避让）。只判定不落痕——落痕由调用方
        ``_invoke_administrator`` 按通道形态补（自动路径补 DISPOSITION、
        人工路径仅日志）；跳过 MUST NOT 增 retry_count、MUST NOT 落升级告警。
        """
        reasons: list = []
        try:
            frozen = (
                callable(getattr(
                    self.agent_runner, "is_global_transient_break_active", None))
                and self.agent_runner.is_global_transient_break_active() is True
            )
        except Exception:
            frozen = False
        if frozen:
            reasons.append("provider 瞬断冻结态")
        try:
            from .code_fix import (
                NIGHT_QUIET_WINDOW_DEFAULT,
                _parse_night_quiet_windows,
            )

            raw = self._get_config(
                "admin.code_review_fix.night_quiet_window",
                NIGHT_QUIET_WINDOW_DEFAULT,
            )
            windows = _parse_night_quiet_windows(raw)
            if windows is None:
                # 同 _code_review_night_window_defer（1.3）：无窗静默不避让的
                # fail-open 形态（`if windows:` 反分支）前补同款告警，进程级
                # 去重与审查顺延消费点共享同一集合。
                _warn_night_quiet_window_invalid(raw, self.logger)
            if windows:
                lt = time.localtime()
                cur = lt.tm_hour * 60 + lt.tm_min
                hits = [w for w in windows if w[0] <= cur < w[1]]
                if hits:
                    joined = ", ".join(w[2] for w in hits)
                    reasons.append(f"夜间静默窗内（窗区间 {joined}）")
        except Exception:
            pass
        return reasons

    def invoke_manual(self, signal: dict):
        """手动唤起入口（Fenix Harness 主循环拾取 .fenix/admin_invoke_request.json）。

        与自动检测共用 _invoke_administrator 的唤起+落痕路径：run_administrator
        完成后落最终 DISPOSITION（终结 run_administrator 开头落的 pending 记录；
        executor 可用时唤起+落痕在后台 worker 内完成，同步回退态返回即已完成），
        escalate 时落升级告警。此前手动路径直接调 run_administrator 并丢弃返回值，
        pending 永无终态、处置叙述从不入告警时间线，dashboard 上显示「处置中」
        导致用户反复手动重呼（2026-08-29 v2-cutover-main-entry 三连呼实证）。

        不检查 enabled：用户显式呼叫应始终响应（enabled 只约束自动巡检）。
        唯一例外是夜间断窗/provider 瞬断冻结避让闸（
        evo-add-night-window-inflight-guard 2.1，design D2）：断窗/冻结期内
        唤起注定被断网/熔断击杀，人工呼叫同样避让本轮跳过，窗末/解冻后
        重新呼叫即生效。
        """
        self._invoke_administrator(signal, None)

    def _persist_skipped_disposition(
        self, signal: dict, action_taken: str, spec=None,
        severity=None, description=None, error_label: str = "mutex-skip",
        error_context: dict = None,
    ) -> None:
        """补写 result="skipped" 说明性 DISPOSITION（「实际未派发」留痕单点）。

        四处近似重复块（_detect_family_explosion 在飞互斥 / _handle_signal
        在飞互斥 / _invoke_administrator 信号死法冷却与夜间断窗避让）的公共
        字段拼装与异常留痕集中于此（code-review item 4d50570fd394）：调用点
        只传差异化 action_taken 文案与 error_label。result="skipped" 不命中
        任何 result 消费分支，DISPOSITION 不参与 unhandled_for 节流。

        severity/description 显式传参则覆盖 signal 同名字段（_detect_family_
        explosion 的源记录兜底形态）；spec 缺省回落 signal.get("spec")；
        error_label 用于落盘失败日志文案区分（mutex-skip / cooldown-skip /
        window-avoidance）；error_context 为落盘失败日志附加上下文。
        """
        # 有效 spec 单点解析（item 6747352cc380）：记录体与落盘失败日志统一
        # 用同一值——此前日志直取形参 spec，_invoke_administrator 三个调用点
        # 以缺省 spec=None 传入（signal 自带 spec），append 一旦抛异常会把
        # 带 spec 的信号误报为 'daemon'，与记录体实际主体分叉。
        effective_spec = spec if spec is not None else signal.get("spec")
        try:
            self.store.append(
                {
                    "kind": DISPOSITION,
                    "signal_type": signal.get("signal_type"),
                    "spec": effective_spec,
                    "severity": (
                        severity if severity is not None
                        else signal.get("severity")
                    ),
                    "description": (
                        description if description is not None
                        else signal.get("description")
                    ),
                    "action_taken": action_taken,
                    "result": "skipped",
                }
            )
        except Exception as e:
            self.logger.error(
                "admin_monitor",
                f"Failed to persist {error_label} disposition for "
                f"'{effective_spec or 'daemon'}': {e}",
                error_context,
            )

    def _attach_stale_alert_nudge(self, signal: dict) -> dict:
        """24h 超龄告警附载（evo-add-adjudication-choice-coverage-and-stale-
        nudge 2.1）：signal 浅拷贝后把未 handled 且龄期 ≥24h 的升级/信号类
        告警摘要与裁决选项追加进拷贝的 evidence。

        扫描源 ``store.read_all()``，kind∈(escalation, signal)；created 缺失/
        不可解析的条目跳过（龄期不可判，不虚报）；按龄期降序取至多
        ``STALE_NUDGE_MAX_ITEMS`` 条，单条摘要截断防 prompt 撑爆（总量由
        prompt_builder ``_bounded_evidence`` 注入上限兜底）。未注册信号只附
        摘要（choices 为空）。MUST NOT 就地改写调用方 dict、MUST NOT 覆盖
        既有 ``chain_choices`` 键（本助手只写拷贝的 evidence）。escalation_
        chain 链派发直调 run_administrator，不经本附载（非目标）。

        异常 fail-open 返回原 signal——附载是催办增强，失败不阻断派发。
        """
        try:
            from core.self_review import (  # noqa: PLC0415 — 口径单源复用（2.3）
                UNHANDLED_ESCALATION_AGING_HOURS,
                _format_escalation_age,
                _unhandled_escalation_aging,
            )
            from core.dashboard.data.adjudication_choices import choices_for

            now_dt = datetime.now(timezone.utc)
            records = self.store.read_all()
            # SIGNAL 类由 monitor 侧带 kind 参数补扫（self_review 助手缺省
            # 只收 ESCALATION，过滤面不为其改变——design 第 5 点）。
            aged = (
                _unhandled_escalation_aging(records, now_dt, kind=ESCALATION)
                + _unhandled_escalation_aging(records, now_dt, kind=SIGNAL)
            )
            aged.sort(key=lambda pair: pair[0], reverse=True)
            aged = aged[:STALE_NUDGE_MAX_ITEMS]
            if not aged:
                return signal
            lines = [
                f"【24h 超龄催办】以下 {len(aged)} 条告警已登记超 "
                f"{UNHANDLED_ESCALATION_AGING_HOURS} 小时未处理（按龄期降序），"
                "请在处置本信号之余按所附裁决选项核查催办收口：",
            ]
            for age_hours, rec in aged:
                stype = rec.get("signal_type")
                choices = choices_for(stype)
                choice_txt = ""
                if choices:
                    choice_txt = " 可选裁决: " + "、".join(
                        f"{c['id']}（{c['label']}）" for c in choices
                    )
                desc = str(rec.get("description") or "")[:STALE_NUDGE_ITEM_TRUNC]
                lines.append(
                    f"- [{rec.get('kind')}/{stype}] id={rec.get('id')} "
                    f"spec={rec.get('spec')} 已登记 "
                    f"{_format_escalation_age(age_hours)}未处理：{desc}"
                    f"{choice_txt}"
                )
            nudge = "\n".join(lines)
            attached = dict(signal)
            base_ev = str(attached.get("evidence") or "")
            attached["evidence"] = (
                f"{base_ev}\n{nudge}" if base_ev else nudge
            )
            return attached
        except Exception as e:  # noqa: BLE001 — 附载失败不阻断派发
            self.logger.warning(
                "admin_monitor",
                f"24h 超龄附载构建失败（原样派发）: {type(e).__name__}: {e}",
            )
            return signal

    def _bump_stale_severity(self) -> int:
        """72h severity 升档（evo-add-adjudication-choice-coverage-and-stale-
        nudge 2.2，run_once 周期巡检段）：龄期 ≥
        ``STALE_SEVERITY_BUMP_HOURS``、未 handled、severity=major 的告警经
        ``store.update_records`` 原地升为 critical 并写
        ``stale_severity_bumped_at`` 标记防重复（已带标记的记录不再改动——
        恰一次语义）。

        仅对 major 生效：critical 不变（已是最高档）；warning/minor/info
        不动（升 major 会把它们意外推入 HUMAN_SEVERITIES 人工队列造成告警
        洪泛）。返回本次升档条数（审计/测试）。异常由 run_once 挂载点兜底。
        """
        from core.self_review import _unhandled_escalation_aging  # noqa: PLC0415

        now_dt = datetime.now(timezone.utc)
        records = self.store.read_all()
        aged = (
            _unhandled_escalation_aging(
                records, now_dt, threshold_hours=STALE_SEVERITY_BUMP_HOURS,
                kind=ESCALATION,
            )
            + _unhandled_escalation_aging(
                records, now_dt, threshold_hours=STALE_SEVERITY_BUMP_HOURS,
                kind=SIGNAL,
            )
        )
        bump_ids = {
            r.get("id")
            for _, r in aged
            if str(r.get("severity") or "").lower() == "major"
            and not r.get("stale_severity_bumped_at")
            and r.get("id")
        }
        if not bump_ids:
            return 0

        bump_ts = datetime.now(timezone.utc).isoformat()

        def _bump(recs):
            n = 0
            for r in recs or []:
                if isinstance(r, dict) and r.get("id") in bump_ids:
                    r["severity"] = "critical"
                    r["stale_severity_bumped_at"] = bump_ts
                    n += 1
            return n

        written = self.store.update_records(_bump)
        if written is None:
            self.logger.warning(
                "admin_monitor",
                "72h 升档写盘被拒（corrupt 下限保护），本轮未升档",
            )
            return 0
        self.logger.info(
            "admin_monitor",
            f"72h 升档：{written} 条未处理 major 告警龄期 ≥"
            f"{STALE_SEVERITY_BUMP_HOURS}h → critical"
            "（stale_severity_bumped_at 已标记防重复）",
        )
        return written

    def _invoke_administrator(self, signal: dict, signal_rec: dict):
        """唤起 Administrator 处置；失败或升级时落升级告警。

        唤起+落痕整体经 ``_code_review_executor`` 投递后台 worker 执行（巡检
        线程不同步等待小时级 admin run，否则 run_once 同线程的审查看门狗等
        检查点停摆）；executor 不可用（测试/禁用态）回退同步执行，返回即
        落痕完成。

        返回值约定（code-review item 05825b6fe4e0）：信号死法冷却与夜间断窗/
        瞬断冻结/人工冻结豁免三个跳过路径返回 False（实际未派发 = 未送达，供 _handle_signal
        透传 None 触发 run_once 的指纹备忘回滚）；其余路径（正常投递、
        agent_runner 缺失升级、守卫拒写）维持返回 None，语义不变。
        """
        # 人工冻结豁免（单点 _is_intentionally_paused，同 _handle_signal 唤起前复查）：仅自动通道（signal_rec 非空）命中即让路——不派发、不落痕、不消费源记录，下轮重评；人工通道（signal_rec=None）始终响应。
        if signal_rec is not None and self._spec_intentionally_paused(signal.get("spec")):
            self.logger.info(
                "admin_monitor",
                f"Skipping auto-invocation for frozen SPEC '{signal.get('spec')}'"
                f" (signal {signal.get('signal_type')})",
            )
            return False
        if self.agent_runner is None:
            # admin-dispatch-failure-escalation D2：重试派发遇 agent_runner 不
            # 可用 → bump 既有记录 retry_count 后结束，不重复落盘；非重试时
            # 保持原逻辑落「Administrator 不可用」升级（不带 next_retry_at，
            # 不参与自动重试）。
            if signal.get("_dispatch_retry_id"):
                self.store.bump_dispatch_retry(signal["_dispatch_retry_id"], DISPATCH_RETRY_MAX)
                self.logger.warning(
                    "admin_monitor",
                    f"Dispatch retry aborted (no agent_runner): "
                    f"bumped retry_count for {signal.get('_dispatch_retry_id')}",
                )
                return
            self.logger.warning(
                "admin_monitor",
                "No agent_runner available, cannot invoke Administrator; escalating to human",
            )
            self.store.append(
                attach_trigger(
                    {
                        "kind": ESCALATION,
                        "signal_type": signal.get("signal_type"),
                        "spec": signal.get("spec"),
                        "severity": signal.get("severity"),
                        "description": signal.get("description"),
                        "evidence": signal.get("evidence"),
                        "action_taken": "Administrator 不可用（未配置 agent_runner），未能自动处置",
                        "recommended_action": signal.get("recommended_action"),
                    }
                )
            )
            return

        # evo-sigterm-source-tracking-cooldown：信号死法冷却期内跳过 admin 处置
        # 唤起（该 spec 连续信号死法已达阈值——反复唤起只会再次撞运气烧预算）。
        # spec 保持原状，冷却到期由恢复定时器 / 检测循环自然恢复。
        # 判定谓词单源 _dispatch_precheck_guards（code-review item
        # 052de970a16f）：冷却与下方断窗两预判收编为同一辅助，
        # _retry_due_dispatch_failures 占锚前预判与孤儿重派车道复用本
        # 权威判定同一口径，不再靠三处手写同构对齐。
        _sig_spec = signal.get("spec")
        _sig_cooled, _block_reasons = self._dispatch_precheck_guards(signal)
        if _sig_cooled:
            self.logger.debug(
                "admin_monitor",
                f"信号死法冷却中，跳过 Administrator 唤起 '{_sig_spec}'"
                f"（evo-sigterm-source-tracking-cooldown）",
            )
            # code-review item f954cc8875：自动巡检路径唤起前 _handle_signal 已落
            # escalated=True 的 signal 记录（冷却锚点），本路径实际未派发——不补
            # 痕则 store 永久留存「已唤起」假象，审计/看板失真。对齐 fixture 抑制
            # 路径 escalated=False 的「不虚报已唤起」约定；merge_signal 对
            # escalated 单调升级（False→True 绝不回退）无法回写降级，故补写
            # 说明性处置记录。result="skipped" 不命中任何 result 消费分支，且
            # DISPOSITION 不参与 unhandled_for 节流——不阻断冷却到期后的自然恢复。
            # 人工通道（signal_rec=None）无该虚报锚点，不补痕。
            if signal_rec is not None:
                # 字段拼装/异常留痕收敛到 _persist_skipped_disposition
                # （item 4d50570fd394），文案与字段不变。
                self._persist_skipped_disposition(
                    signal,
                    (
                        "信号死法冷却中，跳过 Administrator 唤起"
                        "（evo-sigterm-source-tracking-cooldown）——"
                        "实际未派发，冷却到期由恢复定时器/检测循环自然恢复"
                    ),
                    error_label="cooldown-skip",
                )
            # code-review item 05825b6fe4e0：向调用方回传「未送达」——否则
            # 被冷却跳过的修订告警在冷却期内不再成条，违背上方「冷却到期
            # 自然恢复」文案的承诺。
            return False

        # evo-add-instant-fail-cooldown-full-lane-gate 1.3：秒挂冷却 spec 作用域
        # 门控——与上方信号死法冷却检查同点位并列（该 spec 连续秒挂达阈值，
        # 反复唤起只会再次撞运气烧预算）。spec=null 的 daemon_errors 全局信号
        # 唤起恒放行（_instant_fail_gate 对空 spec 返回 False），不锁死故障期
        # 的自救通道。留痕 INFO（spec 名、车道、剩余冷却秒数）+ skipped 处置痕，
        # 同款「不虚报已唤起」约定。
        _if_cooled, _if_remaining = self._instant_fail_gate(signal.get("spec"))
        if _if_cooled:
            self.logger.info(
                "admin_monitor",
                f"秒挂冷却中，跳过 Administrator 唤起 '{signal.get('spec')}'"
                f"（剩余 {_if_remaining}s，到期自动恢复；"
                f"evo-add-instant-fail-cooldown-full-lane-gate）",
            )
            if signal_rec is not None:
                self._persist_skipped_disposition(
                    signal,
                    (
                        "秒挂冷却中，跳过 Administrator 唤起"
                        "（evo-add-instant-fail-cooldown-full-lane-gate）——"
                        "实际未派发，冷却到期由恢复定时器/检测循环自然恢复"
                    ),
                    error_label="cooldown-skip",
                )
            return False

        # evo-add-night-window-inflight-guard 2.1：夜间断窗/provider 瞬断冻结
        # 避让（design D2）——与上方信号死法冷却同位并列，同样作用于人工显式
        # 触发（先例：code-fix 静默窗对手动触发同样生效，手动授权仅越过
        # enabled 总开关）。跳过属非失败路径：MUST NOT 增 retry_count、
        # MUST NOT 落升级告警，仅留痕原因；spec 保持原状，下一轮盘点/检测
        # 循环自然重试。
        # _block_reasons 已由上方 _dispatch_precheck_guards 一并求值。
        if _block_reasons:
            _reason_text = "、".join(_block_reasons)
            self.logger.info(
                "admin_monitor",
                f"夜间断窗/瞬断冻结避让，跳过 Administrator 唤起 "
                f"'{signal.get('spec') or 'daemon'}'（{_reason_text}）——"
                "留待下一轮盘点重试"
                "（evo-add-night-window-inflight-guard）",
            )
            # 对齐上方冷却跳过的落痕纪律：自动巡检路径唤起前 _handle_signal
            # 已落 escalated=True 的 signal 记录（虚报「已唤起」锚点），本路径
            # 实际未派发——补写说明性处置记录（result="skipped" 不命中任何
            # result 消费分支、不参与 unhandled_for 节流）。人工通道
            # （signal_rec=None）无该虚报锚点，仅日志留痕。
            if signal_rec is not None:
                # 字段拼装/异常留痕收敛到 _persist_skipped_disposition
                # （item 4d50570fd394），文案与字段不变。
                self._persist_skipped_disposition(
                    signal,
                    (
                        "夜间断窗/瞬断冻结避让，跳过 Administrator 唤起"
                        f"（{_reason_text}）——实际未派发，留待下一轮"
                        "盘点/检测循环自然重试"
                        "（evo-add-night-window-inflight-guard）"
                    ),
                    error_label="window-avoidance",
                )
            # code-review item 05825b6fe4e0：向调用方回传「未送达」——否则
            # 被断窗跳过的修订告警到窗末/下一轮盘点仍不再成条，违背上方
            # 「留待下一轮盘点/检测循环自然重试」文案的承诺。
            return False

        # 巡检线程 MUST NOT 同步等待 admin run：处置实测可跑百轮/小时级（152
        # 轮/63 分钟），同步执行会令 run_once 同线程的 code-review stall 检查、
        # 审查 run 看门狗等全部检查点在处置期间整体停摆。与
        # _run_code_review_checkpoint 同形态经 ``_code_review_executor`` 投递
        # 后台 worker 执行完整唤起+落痕；executor 不可用（测试/禁用态）回退
        # 同步执行（行为不变，保逃生门）。多 worker 并行处置为 Fenix Harness D6 既有
        # 决策（不建 worktree、容忍主树写冲突风险）；节流锚点与在飞互斥守卫
        # 仍由调用方在投递前的调用线程完成。
        def _worker():
            try:
                try:
                    # 24h 超龄附载（evo-add-adjudication-choice-coverage-and-
                    # stale-nudge 2.1）：拷贝后附载，只进本次 prompt 输入
                    # （evidence 注入面），不就地改写调用方 dict、不污染下
                    # 方失败升级/落账路径使用的原 signal。
                    disp = self.agent_runner.run_administrator(
                        self._attach_stale_alert_nudge(signal)
                    )
                except Exception as e:
                    self.logger.error(
                        "admin_monitor",
                        f"Administrator invocation failed: {e}",
                        {"signal": signal},
                    )
                    # admin-dispatch-failure-escalation D1/D2：按异常类型分流升级
                    self._escalate_dispatch_failure(signal, signal_rec, e)
                    return

                # admin-dispatch-failure-escalation D2：dispatch 成功（run_administrator
                # 正常返回）→ 关闭该 spec 未处理的派发失败升级记录；闭环发生在
                # dispatch 时刻，不扩 alert_lifecycle._SIGNAL_CONDITIONS。
                self._close_dispatch_failures_on_success(signal)

                # fix-global-signal-choice-execution 2.2：choice 执行结果前置——
                # 在处置留痕与终态回写判定之前执行 choice。原序（先回写后执行）
                # 会把尚未执行/注定失败的 choice 当已闭环收口（2026-10-02
                # ce27a93f9dca：retry_review 执行报错的同一秒信号已被记
                # handled=true/resolved）。执行失败/全局跳过时终态回写被收紧
                # 拦截，信号保留待重审。
                choice_outcome = self._apply_choice_execution(signal, disp)
                choice_failed = (
                    choice_outcome is not None and not choice_outcome.get("ok")
                )
                # 直派通道人类专属裁决越界拦截（evo-block-admin-direct-
                # exclusive-choice 1.3，design D4）：执行机器守卫拒绝形态
                # （skipped=True 且 error 含「人类拍板面专属」）与链路径
                # chain-handoff 同口径——disposition 记 handoff_reason（链路径
                # 已消费同名语义，Arbiter 读侧识别「该信号需人类拍板」）+
                # ERROR 留痕；choice_failed 已为 True，终态回写门天然不写
                # handled/resolved（信号保持 pending 交既有升级链/Arbiter
                # 接管），final 落账 error 文案经既有 fail-closed 通道
                # （final_error_note）天然覆盖，append_admin_final schema
                # 不扩字段。
                if (
                    choice_outcome is not None
                    and choice_outcome.get("skipped")
                    and "人类拍板面专属" in str(choice_outcome.get("error") or "")
                ):
                    disp.handoff_reason = str(choice_outcome.get("error") or "")
                    self.logger.error(
                        "admin_monitor",
                        f"处置 choice 为人类拍板面专属，直派通道拒绝执行转 "
                        f"handoff: choice_id={getattr(disp, 'choice_id', '')} "
                        f"run={disp.run_id} handoff_reason={disp.handoff_reason}",
                    )
                # evo-add-admin-orphan-disposition-effect-check 2.1（小步落账）：
                # choice 动作执行完即落逐动作 DISPOSITION 事件并（整体 ok 时）
                # 提前收口信号——缩短「执行成功→落账」窗口，run 在 final 落账
                # 前死亡不再丢失已执行事实。失败/跳过不预写 resolved（2.2
                # fail-closed 红线，见方法 docstring）。
                self._persist_choice_step_records(signal, signal_rec, disp, choice_outcome)
                # 处置记录 error 并入 choice 执行失败/跳过原因（2.2 留痕可溯源）
                final_error_note = ""
                if choice_failed:
                    _cnote = str(choice_outcome.get("error") or "执行失败")
                    _caction = (
                        choice_outcome.get("action")
                        or getattr(disp, "choice_id", "")
                        or ""
                    )
                    final_error_note = f"choice 执行未生效（{_caction}）：{_cnote}"

                # 处置记录（任何情况下都留痕）；落盘失败不能丢 final 判定（否则该 run
                # 的 pending 会变孤儿触发人工升级），记日志后继续。
                # fix-admin-disposition-empty-shell：失败记录自解释——error 携带 CLI 失败
                # 原因；failed 时 recommended_action 回退到信号侧（disp 空串不再覆盖信号值）。
                # fix-escalation-chain-ledger-closure 1.2（design D1）：落账字段
                # 单源收敛到 AdminStore.append_admin_final（与链路径共用同一
                # 落账助手，字段形状一处定义防族孪漂移）；append 失败 WARN 留痕
                # 不阻断（助手内处理，pending 由孤儿看护兜底）。
                self.store.append_admin_final(signal, disp, error_note=final_error_note)

                # 终态回写（evo-signal-preprobe-handled-writeback R5）：处置 run 写入
                # 非 pending 的最终处置结果后，回写对应信号 handled=true——原信号不再
                # 永挂未处理（此前 mark_signal_handled 仅有 dashboard 人工 alert-resolve
                # 调用方，处置 run 自动链路上无人回写）。三类豁免：escalate=true 属
                # 升级人工（人工处置是唯一出路，由人工 alert-resolve 闭环）；人工显式
                # 触发路径 signal_rec=None 无关联记录，跳过；success=False 的处置
                # （code-review item 14ce3542d2b9）不回写——run 失败/产物硬门拦截时
                # result 是框架兜底的 "failed"（零动作），只看 result 会把这类失败
                # 终态也当处置完成回写 handled，信号被零动作误闭环且不再升级；管理员
                # 显式宣告 failed（success=True、有真实动作）照常回写。getattr 保底
                # True 仅为替身兼容（真实 AdminDisposition 恒有 success，同上方
                # failure_evidence 类型守卫动机）。回写失败仅记警告日志，
                # 不阻塞处置结果落盘。
                # fix-global-signal-choice-execution 2.2：choice 执行失败/全局
                # 跳过（choice_failed）时本门收紧——不回写 handled=true/resolved，
                # 信号保留待重审，另走下方失败留痕分支（result=failed + 动作名，
                # handled=False 形态写入）。
                if (
                    disp.result
                    and disp.result != "pending"
                    and not disp.escalate
                    and getattr(disp, "success", True)
                    and signal_rec is not None
                    and not choice_failed
                ):
                    try:
                        if self.store.mark_signal_handled(
                            signal_rec.get("id"),
                            action_taken=(
                                choice_outcome.get("action")
                                if choice_outcome is not None
                                else None
                            ),
                            result=(
                                "resolved" if choice_outcome is not None else None
                            ),
                        ):
                            self.logger.info(
                                "admin_monitor",
                                f"处置终态（result={disp.result}）已回写信号 handled=true"
                                f"（id={signal_rec.get('id')}，"
                                f"{signal.get('signal_type')}）",
                            )
                    except Exception as e:
                        self.logger.warning(
                            "admin_monitor",
                            f"处置终态回写信号 handled 失败（不阻塞处置结果落盘）: {e}",
                            {"record_id": signal_rec.get("id"), "run_id": disp.run_id},
                        )
                elif choice_failed and signal_rec is not None:
                    # fix-global-signal-choice-execution 2.2：告警记录留痕但
                    # 不闭环（handled 不置位，信号保留待重审）——失败原因已在
                    # 处置记录 error 字段与上方 ERROR/INFO 日志留痕。
                    try:
                        self.store.mark_signal_handled(
                            signal_rec.get("id"),
                            action_taken=(
                                choice_outcome.get("action")
                                or getattr(disp, "choice_id", "")
                                or None
                            ),
                            result="failed",
                            handled=False,
                        )
                    except Exception as e:
                        self.logger.warning(
                            "admin_monitor",
                            f"choice 失败留痕写告警记录失败（不阻塞处置收尾）: {e}",
                            {"record_id": signal_rec.get("id"), "run_id": disp.run_id},
                        )

                # family_explosion 处置：Administrator「放行一次」→ 设置父 SPEC 豁免位
                # （fix-family-convergence-governor / design D4）。结构字段优先级最高；
                # 文本动作（放行 / _family_waiver / waive）兜底，兼容自由文本处置。
                self._apply_family_waiver(signal, disp)

                # infra 回拨处置（evo-infra-failure-budget-exempt R3）：Administrator
                # 文本显式声明「回拨 N 轮」→ 从 _verify_fail_rounds 减回误计入的
                # infra 轮次并解冻（幂等，审计留痕 admin_store DISPOSITION）。
                self._apply_infra_reclassification(signal, disp)

                # add-human-adjudication-choices 4.2 的 choice 执行已前置到处置
                # 留痕之前（fix-global-signal-choice-execution 2.2：执行结果并入
                # 终态回写判定），此处不再重复执行。

                # env 阻塞 / blocked_stuck 处置收尾复位（add-blocked-reverify-lane D2 +
                # frozen-scenario-schema-migration D3）：result 为 resolved/
                # partially-resolved 且信号属复位集合（env 族 + blocked_stuck；人工唤起
                # 通道经 underlying_signal_type 透传底层类型感知，见
                # disposition_signal_hits_auto_reset）时，框架机械判定复位路径——实现
                # 分支已合并 → transition_gate(testing) 直通道重验（跳过全量重实现）；
                # 否则 → 既有 transition(ready)。两条路径均保留阻塞轮次（不清零，
                # 生命周期累计语义），仅清 error。
                # escalated 表示 admin 升级人工，不触发自动复位（人工处置是唯一出路）。
                if disp.result in ("resolved", "partially-resolved"):
                    if disposition_signal_hits_auto_reset(signal):
                        self._reset_env_blocked_after_disposition(signal, disp)
                    elif signal.get("signal_type") == "orphaned_state":
                        # 孤儿状态复位（orphaned-state-signal R3）：独立复位路径
                        # （非 env 阻塞族）——testing→verifier 重验入队；implementing
                        # →ready 重实现。resolve_env_blocked_reset_path 入口守卫要求
                        # blocked 状态，孤儿 spec 处于 implementing/testing 不适用。
                        self._reset_orphaned_after_disposition(signal)

                # fix-stale-escalation-close：run 有最终结果即关闭其名下旧 escalation
                # （孤儿看护在处置进行中误判 pending 超时的残留）。不关闭则 dashboard
                # 处置卡片永久「需人工决策」、与 result=resolved 矛盾，且 unhandled_for
                # 节流会压制该 spec 后续同型告警。failed/interrupted 保守保留——处置
                # 未成功闭环，人工仍需知情。escalated 的接棒告警在其后落盘，不受影响。
                if disp.result in ("resolved", "partially-resolved", "escalated"):
                    try:
                        closed = self.store.close_escalations_for_run(
                            disp.run_id,
                            f"随处置最终记录闭环（run {disp.run_id} 最终 result={disp.result}）",
                        )
                    except Exception as e:  # noqa: BLE001 — 闭环失败不阻塞处置落痕
                        closed = 0
                        self.logger.error(
                            "admin_monitor",
                            f"Failed to close stale escalations for run {disp.run_id}: {e}",
                        )
                    if closed:
                        self.logger.info(
                            "admin_monitor",
                            f"Closed {closed} stale escalation(s) for run {disp.run_id} "
                            f"(final result={disp.result})",
                        )

                # evo-alert-disposition-closure-linkage 1.2（R2）：处置收尾
                # result 为 resolved/partially-resolved 时，同 admin_run_id 组
                # 的 pending 处置中标记与终态处置记录一并联动闭合（写
                # close_cause 审计留痕）。调用点位于 append_admin_final 之后
                # （同上方闭合块位置）——终态 DISPOSITION 先落盘，闭合才能把
                # 同组终态记录一并纳入。failed/escalated 保守保留（处置未成功
                # 闭环，人工仍需知情），与上方 escalation 闭合的保留判据同向；
                # 无 admin_run_id 的 aging 痕迹不纳入本路径（归终态预检面）。
                if disp.result in ("resolved", "partially-resolved"):
                    try:
                        closed_disp = self.store.close_dispositions_for_run(
                            disp.run_id,
                            f"随处置最终记录闭环（run {disp.run_id} 最终 result={disp.result}）",
                        )
                    except Exception as e:  # noqa: BLE001 — 闭环失败不阻塞处置落痕
                        closed_disp = 0
                        self.logger.error(
                            "admin_monitor",
                            f"Failed to close dispositions for run {disp.run_id}: {e}",
                        )
                    if closed_disp:
                        self.logger.info(
                            "admin_monitor",
                            f"Closed {closed_disp} disposition record(s) for run "
                            f"{disp.run_id} (final result={disp.result})",
                        )

                if disp.escalate:
                    # Administrator 判定无法自主处置 → 升级人工
                    # 归一后落盘（code-review item eec0928bc868 同口径）：daemon 级
                    # 信号 spec=None 经 run_administrator 后 disp.spec 恒为占位
                    # "global"（core/agent_runner/maintenance_runs.py
                    # `spec = admin_signal.get("spec") or "global"`），原
                    # `or disp.spec` 回退会把升级记录写成 "global"——
                    # unhandled_for(None,…) 只命中 spec=None 记录，_throttled 的
                    # 「已有未处理人工升级告警不再唤起」防线对此恒漏看，冷却过期
                    # 后重复升级。SIGNAL/DISPOSITION 记法归一以
                    # _normalize_orphan_group_spec 为单源（非空项目名/spec 名
                    # 原样透传，daemon 级写 None），与其余升级写入口径一致。
                    self.store.append(
                        attach_trigger(
                            {
                                "kind": ESCALATION,
                                "signal_type": signal.get("signal_type"),
                                "spec": _normalize_orphan_group_spec(signal.get("spec")),
                                "severity": signal.get("severity"),
                                "description": signal.get("description"),
                                "evidence": signal.get("evidence"),
                                "action_taken": disp.actions_taken,
                                "recommended_action": disp.recommended_action
                                or signal.get("recommended_action"),
                                "admin_run_id": disp.run_id,
                            }
                        )
                    )
                    self.logger.warning(
                        "admin_monitor",
                        f"Administrator escalated to human: {signal.get('signal_type')} "
                        f"for '{signal.get('spec') or 'daemon'}'",
                    )
            except Exception as e:  # noqa: BLE001 — 后台 worker 兜底，异常不随线程静默
                self.logger.error(
                    "admin_monitor",
                    f"Administrator 后台处置异常（唤起/落痕）: {e}",
                )

        # ── evo-admin-awaken-inflight-claim-guard 1.1/1.2：提交点二次复查 + 认领登记 ──
        # 本函数为 admin 派发唯一投递点；互斥守卫的既有判定点（摄取 :4333、
        # _handle_signal :5990 等调用线程）与在飞标记落库点（worker 启动才落
        # pending DISPOSITION）之间隔着共享池排队窗（可达分钟级），TOCTOU 期内
        # 同 spec 第二唤起会放行并发。本复查在 submit 入队前再查一次在飞态并
        # 登记进程内认领条目，把「在飞可见性」前移到提交点，单点收口两条路的
        # 排队窗口。双前置门（缺一即误伤，评审补定；对齐四条既有调用车道
        # :4333/:5989-5990/:6327/:6694-6698 同款口径）：
        #   ①通道门——仅自动唤起（signal_rec 非空）参与；invoke_manual 以
        #     signal_rec=None 直调本函数，人工显式呼叫是设计内合法并行（R3）。
        #   ②spec 门——仅 spec 非空才判定；spec=None（daemon 级信号）传给
        #     _spec_has_active_admin_run 时 None 哨兵=不过滤（:6685-6690 注释
        #     在案），不设此门则任意在飞 run 期间全部 daemon 级信号被误让位。
        _claim_token = None
        _claim_spec = signal.get("spec")
        if signal_rec is not None and _claim_spec:
            _yield_hit = None
            _yield_claim = None
            # 复查顺序=先 pending 查询后认领集合，任一命中即让位；两查与登记
            # 同一锁临界区原子完成——若「查」与「登」分离，两派发线程可各自
            # 过判后再登记，互漏同一 TOCTOU 窗（design 认领实现）。store 读
            # 判定的异常 fail-open 语义由 _spec_has_active_admin_run 内部兜底
            # （守卫故障不阻断恢复路径）。
            # 锁内 IO 取舍（code-review item 802076fd13d6）：复查内的 store
            # 全量读（_has_active_admin_run_for_spec → store.read_all()，
            # LOCK_EX 文件读+全量解析）刻意留在锁内——拆出锁外先读会在「读」
            # 与「登记」之间重开快照陈旧窗，违背本守卫「复查快照与登记原子」
            # 的 design 前提；代价是同一把锁上的认领释放
            # （_admin_dispatch_release_claim）在该读期间被短暂阻塞（仅延迟、
            # 无死锁，判定语义正确），admin_alerts.json 增大或磁盘变慢时放大
            # 属已知取舍。
            with _ADMIN_DISPATCH_CLAIM_LOCK:
                if self._has_active_admin_run_for_spec(_claim_spec):
                    _yield_hit = "pending-disposition"
                elif _claim_spec in _ADMIN_DISPATCH_CLAIMED_SPECS:
                    _yield_hit = "dispatch-claim"
                    _yield_claim = _ADMIN_DISPATCH_CLAIMED_SPECS[_claim_spec]
                else:
                    _claim_token = uuid.uuid4().hex
                    _ADMIN_DISPATCH_CLAIMED_SPECS[_claim_spec] = {
                        "token": _claim_token,
                        "claimed_at": time.time(),
                    }
                # 让位计数与复查/登记同锁自增（code-review item 76e6ce69b574）：
                # dict 项 += 1 非原子，_invoke_administrator 可被巡检线程与
                # 手动唤起线程并发进入，锁外自增并发可丢计数（仅审计面失真）。
                # 仅新增一次 dict 自增，不改变本临界区既有锁语义。
                if _yield_hit is not None:
                    _ADMIN_DISPATCH_CLAIM_STATS["yield"] += 1
            if _yield_hit is not None:
                # R5 可观测：让位命中 info 留痕（spec、让位对象标识、认领时刻）
                # + 命中计数（自增已移入上方认领锁临界区，见彼处注释）；文案
                # 比照既有 mutex-skip 留痕。
                if _yield_hit == "dispatch-claim":
                    _yield_obj = (
                        "排队认领条目 "
                        f"token={str((_yield_claim or {}).get('token'))[:8]}… "
                        f"认领于 {from_epoch((_yield_claim or {}).get('claimed_at') or 0.0).isoformat()}"
                    )
                else:
                    _yield_obj = "在飞 pending DISPOSITION"
                    try:
                        _rid = next(
                            (
                                rid
                                for rid, info in _merge_admin_runs(
                                    self.store.read_all(), spec=_claim_spec
                                ).items()
                                if info["has_pending"] and not info["final"]
                            ),
                            None,
                        )
                        if _rid:
                            _yield_obj = f"在飞 pending DISPOSITION run={_rid}"
                    except Exception:  # noqa: BLE001 — 让位对象标识为辅助留痕
                        pass
                self.logger.info(
                    "admin_monitor",
                    f"{signal.get('signal_type')}: 提交点复查命中同 spec 在飞态，"
                    f"让位跳过唤起 '{_claim_spec}'（{_yield_hit}：{_yield_obj}；"
                    f"累计让位 {_ADMIN_DISPATCH_CLAIM_STATS['yield']} 次）"
                    "— evo-admin-awaken-inflight-claim-guard"
                    "（未送达：源记录未消费，在飞 run 结束后由检测循环自然重评）",
                    {"spec": _claim_spec, "yield_reason": _yield_hit},
                )
                # mutex-skip 形态落痕 + return False（未送达语义）：spec_amendment_
                # inflight 的指纹备忘回滚（成条预写、未送达回滚）与下一巡检周期
                # 自然重评链路原样生效（R4 恢复面不变）。
                self._persist_skipped_disposition(
                    signal,
                    (
                        "提交点复查命中同 spec 在飞态，跳过唤起"
                        "（evo-admin-awaken-inflight-claim-guard 认领守卫）——"
                        "实际未派发，源记录未消费，在飞处置完成后"
                        "由检测循环自然重评"
                    ),
                    error_label="mutex-skip",
                )
                return False
            # 先登记后 submit（design：取代「提交成功才登记」，消除 submit 与
            # 登记之间的放行窄窗）；认领令牌随派发上下文（signal）携带到
            # worker，run_administrator 终态 finally 按令牌匹配释放（1.3）。
            signal["_admin_claim_token"] = _claim_token

        # worker 终态外层释放兜底（evo-admin-awaken-inflight-claim-guard）：
        # 正常路径 run_administrator 终态 finally（maintenance_runs 1.3）先行
        # 释放，本外层 finally 为幂等 no-op；覆盖的是「lane 函数未进入」路径
        # ——agent_runner.run_administrator 属性缺失/入口即抛等派发失败形态
        # （design 风险表「worker 异常未走 finally」的泄漏面收口），令牌匹配
        # 删除保证不误放他属认领。人工通道/同步回退（无令牌）零动作。
        def _worker_with_claim_release():
            try:
                _worker()
            finally:
                _t = signal.get("_admin_claim_token")
                if _t:
                    _admin_dispatch_release_claim(_claim_spec, _t)

        if self._code_review_executor is not None:
            try:
                self._code_review_executor.submit(_worker_with_claim_release)
            except Exception as e:
                # 投递失败（executor 已 shutdown 等）回退同步执行：唤起不丢，
                # 对齐 executor 不可用分支的逃生门口径
                self.logger.error(
                    "admin_monitor",
                    f"Administrator 处置后台投递失败，回退同步执行: {e}",
                )
                # 认领回滚（design：submit 抛出即同锁回滚登记）——同步回退无
                # 排队窗口，在飞可见性由 run_administrator 启动即落库的 pending
                # DISPOSITION 沿既有 store 守卫覆盖；回滚并剥除令牌后，同步 run
                # 终态侧按令牌匹配释放自然 no-op（登记/释放同构配对，R2）。
                if _claim_token:
                    _admin_dispatch_release_claim(_claim_spec, _claim_token)
                    signal.pop("_admin_claim_token", None)
                _worker()
        else:
            # executor 不可用（测试/禁用态）：同步执行（行为不变，保逃生门）
            # ——与上方同步回退同口径：认领令牌随 signal 进 worker，终态由
            # run_administrator finally 与 worker 外层释放兜底配对回收（R2）。
            _worker_with_claim_release()

    # ── admin-dispatch-failure-escalation D1/D2 ──────────────────

    def _escalate_dispatch_failure(self, signal: dict, signal_rec: dict, exc: Exception) -> None:
        """Administrator 派发失败升级分流（admin-dispatch-failure-escalation D1）。

        按异常类型分流：
        - 重试派发失败（signal 带 _dispatch_retry_id）→ bump 既有记录
          retry_count，不追加新记录（D2：重试失败不重复落盘）；
        - 编程错误（TypeError/AttributeError/NameError/ValueError）→
          signal_type=admin_dispatch_programming_error、severity=critical
          记录（evidence 含异常类型/消息/core/ 内最深调用点/原信号）；
        - 其余异常（OSError/超时/provider 类）→ 维持原 signal_type 升级
          记录。
        两条分流路径均带 next_retry_at/retry_count（自动巡检来源，
        signal_rec 非 None）；manual 派发（signal_rec=None）失败只落
        升级不重试（不带 next_retry_at）。
        """
        # 重试派发失败：bump 既有记录后结束，不重复落盘（D2）
        retry_id = signal.get("_dispatch_retry_id")
        if retry_id:
            self.store.bump_dispatch_retry(retry_id, DISPATCH_RETRY_MAX)
            self.logger.error(
                "admin_monitor",
                f"Dispatch retry failed for record {retry_id}, "
                f"bumped retry_count to max {DISPATCH_RETRY_MAX}",
            )
            return
        # 按异常类型分流
        if isinstance(exc, _PROGRAMMING_ERROR_TYPES):
            self._escalate_dispatch_programming_error(signal, signal_rec, exc)
        else:
            self._escalate_dispatch_failure_original(signal, signal_rec, exc)

    def _escalate_dispatch_programming_error(
        self, signal: dict, signal_rec: dict, exc: Exception
    ) -> None:
        """派发期编程错误升级落盘（admin-dispatch-failure-escalation D1）。

        signal_type=admin_dispatch_programming_error、severity=critical 记录，
        evidence 含异常类型/消息/core/ 内最深调用点/原信号 signal_type/spec/
        severity。同类未处理告警存在时按 unhandled_for 跳过（同
        _escalate_reset_programming_error R3 去重模式，防每轮巡检重复落盘）。
        重试失败走 _escalate_dispatch_failure 入口 bump，不重复落盘。
        """
        spec = signal.get("spec")
        if self.store.unhandled_for(spec, "admin_dispatch_programming_error") is not None:
            return  # 同类未处理告警已存在：跳过去重
        callsite = self._deepest_core_callsite(exc)
        original_signal = {
            "signal_type": signal.get("signal_type"),
            "spec": spec,
            "severity": signal.get("severity"),
        }
        evidence = {
            "exception_type": type(exc).__name__,
            "message": str(exc),
            "original_signal": original_signal,
        }
        if callsite:
            evidence["callsite"] = callsite
        entry = {
            "kind": ESCALATION,
            "signal_type": "admin_dispatch_programming_error",
            "spec": spec,
            "severity": "critical",
            "description": (
                f"Administrator 派发期编程错误（{type(exc).__name__}: {exc}）："
                f"spec '{spec}' 信号 {signal.get('signal_type')} 唤起 "
                "Administrator 时提示词构造/序列化失败，Administrator 无法修复"
                "（非环境问题）"
            ),
            "evidence": evidence,
            "original_signal": original_signal,
            "recommended_action": SIGNAL_RECOMMENDATION.get("admin_dispatch_programming_error", ""),
        }
        self._attach_dispatch_retry_fields(entry, signal_rec)
        try:
            self.store.append(attach_trigger(entry))
            self.logger.error(
                "admin_monitor",
                f"派发期编程错误已升级（admin_dispatch_programming_error）"
                f"spec='{spec}' signal_type={signal.get('signal_type')} "
                f"异常={type(exc).__name__}: {exc}" + (f" 调用点={callsite}" if callsite else ""),
            )
        except Exception as e:
            self.logger.error(
                "admin_monitor",
                f"admin_dispatch_programming_error 升级落盘失败: {e}",
            )

    def _escalate_dispatch_failure_original(
        self, signal: dict, signal_rec: dict, exc: Exception
    ) -> None:
        """派发失败运维异常（OSError/超时/provider 类）→ 维持原 signal_type 升级记录
        （admin-dispatch-failure-escalation D1）。

        同样附带 next_retry_at/retry_count 参与 D2 重试（瞬态失败恰是重试
        高价值场景——proposal 目标③针对派发链本身，不限于编程错误）。
        evidence 统一携带 original_signal 供重试重建原信号。
        """
        spec = signal.get("spec")
        original_signal = {
            "signal_type": signal.get("signal_type"),
            "spec": spec,
            "severity": signal.get("severity"),
        }
        entry = {
            "kind": ESCALATION,
            "signal_type": signal.get("signal_type"),
            "spec": spec,
            "severity": signal.get("severity"),
            "description": signal.get("description"),
            "evidence": signal.get("evidence"),
            "action_taken": f"Administrator 唤起失败: {exc}",
            "recommended_action": signal.get("recommended_action"),
            "original_signal": original_signal,
        }
        self._attach_dispatch_retry_fields(entry, signal_rec)
        try:
            self.store.append(attach_trigger(entry))
            self.logger.error(
                "admin_monitor",
                f"Administrator 派发失败（运维异常，原类型升级）"
                f"spec='{spec}' signal_type={signal.get('signal_type')} "
                f"异常={type(exc).__name__}: {exc}",
            )
        except Exception as e:
            self.logger.error(
                "admin_monitor",
                f"派发失败运维异常升级落盘失败: {e}",
            )

    def _attach_dispatch_retry_fields(self, entry: dict, signal_rec: dict) -> None:
        """附加重试语义字段（admin-dispatch-failure-escalation D2）。

        自动巡检来源（signal_rec 非 None）→ 可重试：entry 附带
        next_retry_at（now + escalation_cooldown_minutes）与 retry_count=0；
        manual 派发（signal_rec=None）→ 不重试（不带 next_retry_at），
        保持原语义：手动呼叫 Administrator 失败只升级人工、不自动重试。
        """
        if signal_rec is None:
            return
        next_retry = time.time() + self.cooldown_minutes * 60
        entry["next_retry_at"] = from_epoch(next_retry).isoformat()
        entry["retry_count"] = 0

    def _close_dispatch_failures_on_success(self, signal: dict) -> None:
        """dispatch 成功（run_administrator 正常返回）→ 关闭未处理的
        派发失败升级记录（admin-dispatch-failure-escalation D2）。

        仅关闭带 next_retry_at 字段的未处理 kind=escalation 记录（两条分流
        路径：admin_dispatch_programming_error 与原类型记录均带该字段；手动
        唤起的记录不带，天然不关）；其他升级记录（人工处置中/其他原因）不受
        影响。闭环发生在 dispatch 时刻，不扩 alert_lifecycle._SIGNAL_CONDITIONS。

        spec 路径按 spec 名下过滤；daemon 级路径（spec=None，如 daemon_errors）
        按重派链携带的 _dispatch_retry_id 精确闭环对应记录——否则重派成功
        不闭环，_retry_due_dispatch_failures 每轮巡检都会命中该到期记录，
        无限重复唤起 Administrator（code-review 58c9fd5dfeb9）。
        """
        spec = signal.get("spec")
        if not spec:
            # daemon 级记录 spec 恒为 None，无法按 spec 过滤闭环；改按
            # 记录 id 闭环（重派链信号必带 _dispatch_retry_id）。此处先
            # 复核派发失败记录口径（kind=escalation ∧ 未 handled ∧ 带
            # next_retry_at，与 spec 路径 close_dispatch_failure_alerts
            # 的过滤集一致），再经 auto_resolve 写 handled_by="auto-resolve"
            # + resolve_note，与 spec 路径闭环形态同形。
            retry_id = signal.get("_dispatch_retry_id")
            if not retry_id:
                return
            try:
                rec = next(
                    (r for r in self.store.read_all() if r.get("id") == retry_id),
                    None,
                )
            except Exception as e:
                self.logger.error(
                    "admin_monitor",
                    f"Failed to read dispatch-failure escalation {retry_id}: {e}",
                )
                return
            if (
                rec is None
                or rec.get("kind") != ESCALATION
                or rec.get("handled")
                or not rec.get("next_retry_at")
            ):
                return
            try:
                closed = self.store.auto_resolve(
                    [{"id": retry_id, "resolve_note": "后续派发成功"}]
                )
                if closed:
                    self.logger.info(
                        "admin_monitor",
                        f"Dispatch succeeded for daemon-level signal "
                        f"{signal.get('signal_type')}, closed dispatch-failure "
                        f"escalation {retry_id}",
                    )
            except Exception as e:
                self.logger.error(
                    "admin_monitor",
                    f"Failed to close dispatch-failure escalation {retry_id}: {e}",
                )
            return
        try:
            closed = self.store.close_dispatch_failure_alerts(spec, "后续派发成功")
            if closed:
                self.logger.info(
                    "admin_monitor",
                    f"Dispatch succeeded for '{spec}', closed {closed} "
                    f"dispatch-failure escalation(s)",
                )
        except Exception as e:
            self.logger.error(
                "admin_monitor",
                f"Failed to close dispatch-failure escalations for '{spec}': {e}",
            )

    def _rebuild_dispatch_signal(self, rec: dict) -> Optional[dict]:
        """从派发失败升级记录重建原信号（admin-dispatch-failure-escalation D2）。

        优先读记录顶层 original_signal 字段（结构化 dict，不被 store 归一）；
        回退解析 evidence（编程错误记录 evidence 为 JSON 串，内含
        original_signal）；字段缺失时从记录顶层补齐（description/
        recommended_action/evidence，store 读侧已把 evidence 归一为
        字符串，与首次派发 _make_signal 形态一致）。原信号 signal_type
        必须存在（否则判定解析失败返回 None，跳过该条记录）。
        """
        original = rec.get("original_signal")
        if isinstance(original, str):
            try:
                original = json.loads(original)
            except (ValueError, TypeError):
                original = None
        if not isinstance(original, dict):
            original = None
        # 回退：解析 evidence JSON 串
        if original is None:
            evidence = rec.get("evidence")
            if isinstance(evidence, str):
                try:
                    parsed = json.loads(evidence)
                except (ValueError, TypeError):
                    parsed = None
                if isinstance(parsed, dict):
                    original = parsed.get("original_signal")
                    if isinstance(original, str):
                        try:
                            original = json.loads(original)
                        except (ValueError, TypeError):
                            original = None
        if not isinstance(original, dict):
            original = {}
        signal = dict(original)
        signal.setdefault("signal_type", rec.get("signal_type"))
        signal.setdefault("spec", rec.get("spec"))
        signal.setdefault("severity", rec.get("severity"))
        signal.setdefault("description", rec.get("description"))
        signal.setdefault("recommended_action", rec.get("recommended_action"))
        # code-review b61e0c5a7387：补齐 evidence——升级记录两条分流路径落库
        # 均保留 evidence（原始型存原信号 evidence 串；编程错误型存含异常
        # 类型/消息/调用点的 JSON 串，store 读侧已归一为字符串），缺失时
        # 重派 run 的 {evidence} 占位符被填成空串，Administrator 看不到
        # 原始失败证据（排障主线索）。
        signal.setdefault("evidence", rec.get("evidence"))
        if not signal.get("signal_type"):
            return None
        return signal

    # ── 辅助 ────────────────────────────────────────────────────

    def _reset_env_blocked_after_disposition(self, signal: dict, disp) -> None:
        """阻塞处置收尾自动复位（add-blocked-reverify-lane D2 +
        frozen-scenario-schema-migration D3）。

        result=resolved/partially-resolved + 信号命中自动复位集合（env 族 +
        blocked_stuck；signal_type 或 underlying_signal_type 任一命中，见
        disposition_signal_hits_auto_reset）→ 框架机械判定：branch 已合并 →
        transition_gate(testing) 直通道 + verifier 入队重验；未合并/无
        branch → transition(ready) + implementer 重派。两条路径均保留
        阻塞轮次（不清零，生命周期累计语义），仅清 error。

        blocked_stuck 复用同一路径（D3）：处置根因修复后状态悬置是纯闭环
        缺口，无独立语义——复位守卫由 resolve_env_blocked_reset_path 判定
        （人工冻结/非 blocked 不触发），只复位阻塞态，MUST NOT 恢复任何
        错误业务判定（merge-breaker 计数等业务侧车字段一律不清零）。

        迁移三步委托模块级执行体 ``execute_env_blocked_reset`` 单源执行
        （code-review ac9c3f42e1fd），本方法只保留调用侧包装层：互斥守卫、
        待重评标记登记、异常分流与回执写入；与巡检消费点
        ``_consume_env_fix_reverify_rechecks`` 共用同一迁移本体，勿再内联
        第二份实现。

        自身异常不得阻塞处置落痕（右关联设计：处置记录永远先落盘）。
        """
        # 防御：result 非 resolved/partially-resolved（如 escalated/failed）不触发
        # 自动复位——消费点已前置检查，此处再兜底，杜绝调用路径遗漏。
        if getattr(disp, "result", None) not in ("resolved", "partially-resolved"):
            return
        # 防御：信号类型不属复位集合不触发（fix-manual-invoke-signal-type-
        # passthrough 2.1：感知 underlying_signal_type 透传）——消费点已前置
        # 检查，此处再兜底，杜绝调用路径遗漏。
        if not disposition_signal_hits_auto_reset(signal):
            return
        spec = signal.get("spec")
        if not spec:
            return
        sm = self.state_machine
        if not hasattr(sm, "read_one") or not hasattr(sm, "update_spec"):
            return
        # 守卫半段（code-review 9e2916c4f8cf）：read_one / resolve_env_blocked_
        # reset_path 的编程错误（TypeError/AttributeError 等签名漂移形态）同样
        # 属 D3「复位路径编程错误必升级」口径——裸调在 try 之外时只会被
        # _invoke_administrator 外层通用兜底吞成一行 ERROR，复位静默失败、
        # spec 滞留原状态。编程错误走同一 critical 升级（reset_path 记为
        # guard，标注失败落在守卫半段），运维类异常仍走既有 WARNING 语义。
        try:
            spec_entry = sm.read_one(spec)
            if not spec_entry:
                return
            reset_path = resolve_env_blocked_reset_path(spec_entry, self.project_root)
        except (TypeError, AttributeError, NameError, ValueError) as pe:
            self._escalate_reset_programming_error(pe, signal, "guard")
            return
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"env 阻塞处置复位守卫读取失败 '{spec}': {e}",
            )
            return
        if reset_path is None:
            return
        # fix-recovery-path-blockers D2（code-review 195f2fa7ddef）：与
        # _reset_orphaned_after_disposition 同款在飞互斥——同 spec 任意
        # signal_type 已有在飞/待派发 admin 处置（正在写 STATE/
        # test_scenarios.json）时，本复位（transition + 清 error）与 verifier
        # 重验会与之互相踩踏、重验可能读到半成品场景文件。命中 → 记 INFO
        # 跳过本次复位（保持原状态、MUST NOT 写额外状态），在飞 run 收尾后
        # 下一巡检周期自然重评。本 run 自身刚落盘的 final 处置记录非 pending，
        # 不会自证在飞（_merge_admin_runs 组内非 pending 即 final）。
        if self._has_active_admin_run_for_spec(spec):
            # evo-env-fix-reverify-linkage 1.2：互斥跳过不再静默等下一个信号
            # 或 60 分钟 blocked_stuck 阈值——登记 spec 维度待重评标记，互斥
            # 解除后的下一巡检周期由 _consume_env_fix_reverify_rechecks 重评
            # 消费并完成迁移。保持原状态、除标记外 MUST NOT 写额外状态。
            register_env_fix_reverify_recheck(
                self.project_root, spec,
                signal_type=str(signal.get("signal_type") or ""),
                source="disposition-auto-reset",
                run_id=str(getattr(disp, "run_id", "") or ""),
                logger=self.logger,
            )
            self.logger.info(
                "admin_monitor",
                f"env 阻塞处置复位跳过 '{spec}': admin 处置在飞，"
                "复位/重验派发互斥（fix-recovery-path-blockers D2；已登记"
                "待重评标记，互斥解除后下一巡检周期消费）",
            )
            return

        # 迁移三步委托单源执行体（evo-env-fix-reverify-linkage 1.1；
        # code-review ac9c3f42e1fd）：transition_gate(testing)/transition(ready)
        # + 清 error + verifier 入队（含 in-process 验证在飞复核与
        # handle_event 三参签名等演进史，见 execute_env_blocked_reset 本体
        # 注释）由模块级 execute_env_blocked_reset 单源执行，本方法只保留
        # 调用侧包装层——互斥守卫、待重评标记登记、异常分流与回执写入。
        # 此前内联的逐行平行实现与执行体已出现语义分叉（互斥守卫、标记
        # 登记、回执写入、编程错误分流只在本侧），后续迁移三步演进漏改
        # 任一份即产生处置收尾复位与巡检消费复位的行为漂移。执行体按其
        # docstring 约定上抛编程错误/运维异常，由下方既有 except 分流承接。
        try:
            execute_env_blocked_reset(
                spec, reset_path, spec_entry=spec_entry,
                sm=sm, pm_engine=self.pm_engine,
                project_root=self.project_root, logger=self.logger,
            )
        except (TypeError, AttributeError, NameError, ValueError) as pe:
            # 编程错误升级（add-control-plane-silent-failure-guards D3）：
            # 四类异常是代码缺陷的典型签名（实参数量不符/属性缺失/未定义名/
            # 参数构造错误），对齐模块常量 _PROGRAMMING_ERROR_TYPES 的 D1 口径
            # （code-review d8d1821b63c6：ValueError 不得在派发侧计编程错误、
            # 复位侧降级运维告警两种定性），重试无意义、Administrator 也无法
            # 修复——落 critical ESCALATION
            # 并携带调用点，不再静默降级为一行 WARNING（事故链第 2/3 层）。
            # 绝不重抛（处置记录已先落盘，右关联设计不被破坏）。
            # 补 return（code-review 5638a69583ef）：复位未执行成功，控制流
            # 不得继续落到下方回执写点——否则判定窗满后 _check_env_fix_
            # receipts 必发「处置声称已修复并复位重验但未落地」的 major 升级
            # 告警并把处置记录标 receipt_landing=invalid，与真实根因（复位
            # 代码缺陷、另有 critical 在案）不符；对齐运维异常分支的
            # 「复位失败不写回执」语义，两分支对称。
            self._escalate_reset_programming_error(pe, signal, reset_path)
            return
        except Exception as e:
            # 运维失败（OSError/子进程/网络）保持既有 WARNING 语义，不升级
            self.logger.warning(
                "admin_monitor",
                f"env 阻塞处置复位失败 '{spec}'（reset_path={reset_path}）: {e}",
            )
            return
        # evo-env-fix-reverify-linkage 2.1：复位成功即写回执句柄（预期终态 +
        # 预期 run 类型 + 判定窗），巡检核验 STATE 迁移或对应类型 run 派发
        # 落地；窗满未落地发升级告警并标记处置无效（声称与落地不符不记成功
        # 语义）。写入失败不阻塞复位（fail-open）。
        try:
            record_env_fix_receipt(
                self.project_root, spec,
                expected_status=("testing" if reset_path == "testing" else "ready"),
                expected_run_type=("verify" if reset_path == "testing" else "impl"),
                run_id=str(getattr(disp, "run_id", "") or ""),
                signal_type=str(signal.get("signal_type") or ""),
                source="disposition-auto-reset",
                logger=self.logger,
            )
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"处置回执句柄写入失败（不阻塞复位）: {e}",
            )

    @staticmethod
    def _deepest_core_callsite(exc: Exception):
        """取异常 traceback 中 core/ 内最深栈帧的 `文件:行 (函数名)`。

        design D4：复现本事故需要读源码/日志才知道坏在哪行；把调用点直接写
        进告警，工程侧无需复现即可定位。core/ 内最深帧 = 栈底方向最后一个
        路径含 core/ 段落的帧（异常真正冒出的位置）。无 core 帧（罕见于
        纯测试注入）时回退最内层帧（frames[-1]，即异常冒出帧）。
        """
        frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
        core_frames = [fr for fr in frames if "core" in Path(fr.filename).parts]
        deepest = core_frames[-1] if core_frames else (frames[-1] if frames else None)
        if deepest is None:
            return None
        # 报告用最短可读路径：剥到 core/ 段为止（core/xxx.py:行 (函数)）
        readable = deepest.filename
        if "core" in Path(readable).parts:
            marker = "/core/"
            readable = readable[readable.rfind(marker) + 1 :]
        return f"{readable}:{deepest.lineno} ({deepest.name})"

    def _escalate_reset_programming_error(
        self, exc: Exception, signal: dict, reset_path: str
    ) -> None:
        """复位路径编程错误升级落盘（add-control-plane-silent-failure-guards D3）。

        落 kind=escalation、signal_type=admin_reset_programming_error、
        severity=critical 告警（经 attach_trigger 埋点），含 spec、reset_path、
        异常类型/消息、core/ 内最深调用点（文件:行 (函数名)）。同类未处理
        告警存在时按 unhandled_for 跳过（R3 去重，防每轮巡检重复落盘）。
        自身失败只记日志、绝不重抛——处置记录先落盘的右关联设计不被破坏。
        """
        spec = signal.get("spec")
        if self.store.unhandled_for(spec, "admin_reset_programming_error") is not None:
            return  # 同类未处理告警已存在：跳过去重，不重复落盘
        callsite = self._deepest_core_callsite(exc)
        try:
            self.store.append(
                attach_trigger(
                    {
                        "kind": ESCALATION,
                        "signal_type": "admin_reset_programming_error",
                        "spec": spec,
                        "severity": "critical",
                        "description": (
                            f"复位路径编程错误（{type(exc).__name__}: {exc}）："
                            f"spec '{spec}' 阻塞处置收尾触发代码缺陷，Administrator "
                            "无法修复（非环境问题）"
                        ),
                        "evidence": (
                            f"signal_type={signal.get('signal_type')}; "
                            f"reset_path={reset_path}; 异常={type(exc).__name__}: {exc}"
                            + (f"; 调用点={callsite}" if callsite else "")
                        ),
                        "recommended_action": SIGNAL_RECOMMENDATION.get(
                            "admin_reset_programming_error", ""
                        ),
                    }
                )
            )
            self.logger.error(
                "admin_monitor",
                f"复位路径编程错误已升级（admin_reset_programming_error）"
                f"spec='{spec}' reset_path={reset_path} 异常={type(exc).__name__}"
                + (f" 调用点={callsite}" if callsite else ""),
            )
        except Exception as e:
            # 升级告警自身失败只记日志：不得再抛、不得回滚已落盘的处置记录
            self.logger.error(
                "admin_monitor",
                f"admin_reset_programming_error 升级落盘失败: {e}",
            )

    def _reset_orphaned_after_disposition(self, signal: dict) -> None:
        """孤儿状态处置收尾复位（orphaned-state-signal R3）。

        orphaned_state 信号唤起 Administrator，处置成功（result=resolved/
        partially-resolved，已由调用方前置检查）后框架机械复位，无需 admin
        手动 reset spec 状态：
        - testing：transition_gate(testing) 幂等（already testing）+ verifier
          入队重验（spec_implemented 重派），复用 env 阻塞直通道语义；
          重派前复核在飞 in-process 验证（inprocess_verify_active），命中即
          跳过本次重派（复位语义保留，evo-inprocess-verify-activity-signal
          1.3——本出口不经 spec_is_undriven，须单独堵口）；
        - implementing：transition(ready) 清 error 重实现（VALID_TRANSITIONS
          允许 IMPLEMENTING→READY）；复位前与 testing 分支同款在飞互斥
          （_has_active_admin_run_for_spec，命中跳过——code-review
          043c5562506b）。

        自身异常只记日志（右关联：处置记录永远先落盘，复位失败不得回滚）。
        """
        spec = signal.get("spec")
        if not spec:
            return
        sm = self.state_machine
        if not hasattr(sm, "read_one") or not hasattr(sm, "update_spec"):
            return
        # 守卫半段（code-review 9e2916c4f8cf）：同 _reset_env_blocked_after_
        # disposition——read_one/状态读取的编程错误（TypeError/AttributeError
        # 等签名漂移形态）走 D3 critical 升级（reset_path 记为 guard），不被
        # 外层通用兜底吞掉；运维类异常仍走既有 WARNING 语义。
        try:
            spec_entry = sm.read_one(spec)
            if not spec_entry:
                return
            status = spec_entry.get("status")
        except (TypeError, AttributeError, NameError, ValueError) as pe:
            self._escalate_reset_programming_error(pe, signal, "guard")
            return
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"孤儿状态处置复位守卫读取失败 '{spec}': {e}",
            )
            return
        if status == "testing":
            try:
                # fix-recovery-path-blockers D2：派发 verifier 前与在飞 admin run
                # 互斥——admin 正在写 STATE/场景文件（test_scenarios.json）时复位
                # 重验会读半成品产物。守卫按 spec 单键聚合、覆盖**任意**
                # signal_type（admin 处置的 signal_type 不只有 orphaned_state）。
                # 在飞判定为真 → 跳过本次复位（不写状态、不派发）并记 INFO，
                # SPEC 保持原样（MUST NOT 因此写额外状态）。
                if self._has_active_admin_run_for_spec(spec):
                    self.logger.info(
                        "admin_monitor",
                        f"孤儿 testing 复位跳过 '{spec}': admin 处置在飞，"
                        f"verifier 重验派发互斥（fix-recovery-path-blockers D2）",
                    )
                    return
                # 在飞 in-process 验证复核（evo-inprocess-verify-activity-signal
                # 1.3，第三放大器出口）：本直通道不经 spec_is_undriven，2026-10-02
                # cimbar-airgap-transfer 09:58:19Z 第三批重派即来源于此。验证在飞
                # 时跳过本次 handle_event 重派——在飞验证本身即重验，其结果路径
                # 照常推进状态；复位语义保留（下方 transition_gate 幂等 + 清
                # error 照常执行）。MUST NOT 设延迟队列或新增状态：处置复位经
                # _apply_choice_execution 单次消费、无重扫回放机制，「延后重派」
                # 无人触发；且在飞验证收尾后再派会重新制造重复批。
                verify_inflight = inprocess_verify_active(self.project_root, spec)
                # fix-observability-gaps 2.1：transition_gate 带 context（恢复来源；
                # 正常路径为幂等 old==new，state_machine 幂等分支不产生日志；
                # 兜底真实转换时也带上恢复来源）
                sm.transition_gate(
                    spec, "testing",
                    trigger_run_id=None, agent_type=None, channel="recovery",
                )  # 幂等（already testing）
                sm.update_spec(spec, {"error": None})
                if self.pm_engine is not None:
                    if verify_inflight:
                        self.logger.info(
                            "admin_monitor",
                            f"孤儿 testing 复位 '{spec}': in-process 验证在飞，"
                            "跳过本次 verifier 重派（在飞验证本身即重验，"
                            "evo-inprocess-verify-activity-signal 1.3）",
                        )
                    else:
                        self.pm_engine.handle_event("spec_implemented", spec, spec_entry)
                        # 收尾留痕与实际派发事实一致（code-review 233a99718452）：
                        # 在飞跳过分支不得再无条件宣称「入队重验」误导对账
                        self.logger.info(
                            "admin_monitor",
                            f"孤儿 testing 复位：'{spec}' transition_gate(testing)幂等"
                            " + verifier 入队重验",
                        )
                else:
                    self.logger.info(
                        "admin_monitor",
                        f"孤儿 testing 复位：'{spec}' transition_gate(testing)幂等"
                        "（pm_engine 缺失，未入队 verifier）",
                    )
            except (TypeError, AttributeError, NameError, ValueError) as pe:
                # 编程错误升级（code-review fbb968de7b0e，对齐
                # _reset_env_blocked_after_disposition 的 D3 分流）：四类异常是
                # 代码缺陷典型签名（含 ValueError 参数构造错误，对齐
                # _PROGRAMMING_ERROR_TYPES，code-review d8d1821b63c6），
                # 只记 WARNING 会让孤儿 spec 停留原状态、冷却
                # 过期后 orphaned_state 重新成条再唤起、再次复位失败——每冷却
                # 周期空转一次 admin run 且无 critical 提示。落 critical 告警
                # （_escalate_reset_programming_error 内 unhandled_for 去重）。
                self._escalate_reset_programming_error(pe, signal, "testing")
            except Exception as e:
                # 运维失败（OSError/子进程/网络）保持既有 WARNING 语义，不升级
                self.logger.warning(
                    "admin_monitor",
                    f"孤儿 testing 复位失败 '{spec}': {e}",
                )
        elif status == "implementing":
            try:
                # 在飞互斥（code-review 043c5562506b）：与 testing 分支及
                # _reset_env_blocked_after_disposition 同款守卫——同 spec 任意
                # signal_type 的 admin 处置在飞/待派发（正在写 STATE）时，本
                # 复位（IMPLEMENTING→READY 翻转 + 清 error）与之交叠踩踏风险
                # 同型，纳入该守卫（无豁免依据：本分支同样先于处置收尾执行
                # 状态写）。命中 → 记 INFO 跳过本次复位（不写状态，SPEC 保持
                # 原样），在飞 run 收尾后下一巡检周期自然重评。
                if self._has_active_admin_run_for_spec(spec):
                    self.logger.info(
                        "admin_monitor",
                        f"孤儿 implementing 复位跳过 '{spec}': admin 处置在飞，"
                        f"ready 重实现复位互斥（fix-recovery-path-blockers D2）",
                    )
                    return
                # fix-observability-gaps 2.2：孤儿 implementing 复位（恢复来源）
                sm.transition(
                    spec, "ready",
                    trigger_run_id=None, agent_type=None, channel="recovery",
                )
                sm.update_spec(spec, {"error": None})
                self.logger.info(
                    "admin_monitor",
                    f"孤儿 implementing 复位：'{spec}' → ready 重实现",
                )
            except (TypeError, AttributeError, NameError, ValueError) as pe:
                # 编程错误升级（同 testing 分支，code-review fbb968de7b0e）
                self._escalate_reset_programming_error(pe, signal, "ready")
            except Exception as e:
                # 运维失败保持既有 WARNING 语义，不升级
                self.logger.warning(
                    "admin_monitor",
                    f"孤儿 implementing 复位失败 '{spec}': {e}",
                )
        else:
            self.logger.debug(
                "admin_monitor",
                f"孤儿信号但 spec '{spec}' 状态 {status} 无需复位（可能已被处置）",
            )

    def _apply_choice_execution(self, signal: dict, disp) -> "dict | None":
        """Administrator 处置 choice_id 非空 → 执行注册表动作映射（4.2）。

        fix-escalation-chain-ledger-closure 2.1（design D3）：执行核心抽为
        ``core/admin_choice_exec.execute_choice_for_disposition`` 模块级单源
        （人工 alert-resolve、本直接路径、链 closed 出口三处同一执行机器，
        不复制分支逻辑），本方法委托之——直接路径行为回归零变化。执行语义
        （作用域守卫 fail-closed / 载荷直传 / 结果 dict 契约）见模块函数
        docstring。
        """
        from core.admin_choice_exec import execute_choice_for_disposition

        return execute_choice_for_disposition(
            self.project_root, signal, disp, self.logger
        )

    def _persist_choice_step_records(self, signal: dict, signal_rec, disp,
                                     choice_outcome) -> None:
        """结构化 choice 通道小步落账（evo-add-admin-orphan-disposition-
        effect-check 2.1）。

        fix-escalation-chain-ledger-closure 2.1（design D3）：执行核心抽为
        ``core/admin_choice_exec.persist_choice_step_records`` 模块级单源，
        本方法委托之——直接路径行为回归零变化。小步落账两条硬约束（逐动
        作事件 MUST NOT 携带 admin_run_id / 整体 ok 才提前收口）见模块函数
        docstring。
        """
        from core.admin_choice_exec import persist_choice_step_records

        persist_choice_step_records(
            self.store, signal, signal_rec, disp, choice_outcome, self.logger
        )

    def _apply_family_waiver(self, signal: dict, disp) -> None:
        """family_explosion 处置「放行一次」→ 设置父 SPEC 豁免位 _family_waiver=true。

        判定：结构字段 disp.family_waiver 为 True；或自由文本
        actions_taken/summary/recommended_action/problem 含显式放行语义（赋值型
        _family_waiver=true、「设置 _family_waiver 为 true」「放行一次」等），
        且不含否定短语（未放行/不再放行/不发放/暂不发放…）。放行模式按句
        判定，命中句须为本次处置的显式放行表述（含「本次/该族」限定词或与本
        spec 名同现）——仅叙述中提及豁免位字面令牌、他族谱或历史放行不构成
        放行。豁免位由 pm_engine 族谱门在下一轮实际创建工作开始时消费并复位
        （单次）。
          仅 result=resolved/partially-resolved 时触发（处置未成功不执行），
        对齐 ``_apply_infra_reclassification`` 的 result 闸门——失败 run 已落盘
        的放行表述不构成放行指令。

        Args:
            signal: 本次唤起信号 dict（含 signal_type/spec）。
            disp: AdminDisposition 处置结果。
        """
        if getattr(disp, "result", None) not in ("resolved", "partially-resolved"):
            return
        if signal.get("signal_type") != "family_explosion":
            return
        spec = signal.get("spec")
        if not spec:
            return
        # problem 字段一并纳入（code-review item 6621319f7aae）：与
        # _apply_infra_reclassification 的文本兜底四字段拼装对齐——Administrator
        # 可能把「放行一次」表述写进 problem，缺该字段时文本兜底识别不到，
        # 豁免位不落、父 SPEC 派生口子不开（漏放行方向）。
        # 四字段拼装单源 assemble_disposition_text（code-review item
        # e80fc2da9292），与本方法及 _apply_infra_reclassification 的判定同源。
        text = assemble_disposition_text(disp)
        # 否定语义优先：任何位置出现否定短语即不放行（保守方向：宁可漏放行、
        # 不可给未放行的父 SPEC 错开派生口子）。结构字段 family_waiver=True
        # 优先级最高（Administrator 结构化回填不受文本兜底影响）；文本兜底
        # 判定（否定拦截 + 分句放行模式 + 赋值型同句兜底）单源在
        # admin_monitor_text_rules.family_waiver_granted。
        if bool(getattr(disp, "family_waiver", False)):
            waived = True
        else:
            waived = family_waiver_granted(text, spec)
        if not waived:
            return
        sm = self.state_machine
        if not hasattr(sm, "update_spec"):
            # 测试替身等最小状态机：仅能检测，无法落位（放行仍判定为本次已放行）
            self.logger.warning(
                "admin_monitor", f"family_explosion 放行但状态机不支持写豁免位（spec={spec}）"
            )
            return
        try:
            sm.update_spec(spec, {"_family_waiver": "true"})
            self.logger.info(
                "admin_monitor",
                f"family_explosion 人工放行: '{spec}' 已设置 _family_waiver=true（单次豁免）",
            )
        except Exception as e:
            self.logger.warning("admin_monitor", f"family_explosion 豁免位设置失败: {e}")

    def _apply_infra_reclassification(self, signal: dict, disp) -> None:
        """infra 回拨处置（evo-infra-failure-budget-exempt R3）：从 _verify_fail_rounds 减回误计入的 infra 轮次并解冻。

        Administrator 处置文本显式声明「回拨 N 轮」（实为 infra 却计入
        _verify_fail_rounds 的历史轮次，策略生效前已误计入）→ 调
        ``pm_engine.reclassify_infra_rounds``：原子改写
        ``_verify_fail_rounds = max(0, current - n)`` + 解冻 + 审计留痕
        （admin_store DISPOSITION 记录，幂等按 reclassify_key 去重）。

        判定（对齐 ``_apply_family_waiver`` 文本识别范式）：
          - 结构字段 ``disp.infra_reclassify_rounds`` > 0 优先级最高；
          - 否则文本兜底：actions_taken / summary / recommended_action 含
            「回拨 N 轮」/「reclassify N rounds」等显式回拨语义，且不含否定短语；
            命中句须含「本次」类限定词或与本次 spec 名同现（与
            family_waiver_granted 同范式，历史/他 spec 回拨叙述不构成回拨指令）。
          仅 result=resolved/partially-resolved 时触发（处置未成功不执行）。

        **方向**：只做减法（product→infra 方向）。env→product-bug 属相反方向
        （补计），不在此入口。
        """
        if getattr(disp, "result", None) not in ("resolved", "partially-resolved"):
            return
        spec = signal.get("spec") or getattr(disp, "spec", None)
        if not spec:
            return

        # ── 结构字段优先 ──
        n = 0
        try:
            n = int(getattr(disp, "infra_reclassify_rounds", 0) or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            # ── 文本模式兜底（否定拦截 + 模式匹配判定单源在
            # admin_monitor_text_rules，本处只承载拦截日志；四字段拼装同样
            # 单源 assemble_disposition_text，code-review item e80fc2da9292）──
            text = assemble_disposition_text(disp)
            if is_reclassify_negated(text):
                self.logger.info(
                    "admin_monitor",
                    f"infra 回拨被否定短语拦截 '{spec}'（保守不触发回拨）",
                )
                return
            n = infra_reclassify_rounds(text, spec)
        if n <= 0:
            return

        # ── 委托 pm_engine.reclassify_infra_rounds（核心 API 在 verification）──
        if self.pm_engine is None or not hasattr(self.pm_engine, "reclassify_infra_rounds"):
            self.logger.warning(
                "admin_monitor",
                f"infra 回拨但 pm_engine 不可用（spec={spec}）— 无法执行回拨",
            )
            return
        try:
            result = self.pm_engine.reclassify_infra_rounds(
                spec,
                n,
                f"admin disposition: {getattr(disp, 'run_id', '')}",
                actor="admin",
            )
            self.logger.info(
                "admin_monitor",
                f"infra 回拨: '{spec}' fail_rounds → {result.get('fail_rounds')} "
                f"（减回 {result.get('applied', 0)} 轮，status={result.get('status')}）",
            )
        except Exception as e:
            self.logger.warning(
                "admin_monitor",
                f"infra 回拨执行失败 '{spec}'（不阻断处置落痕）: {e}",
            )

    @staticmethod
    def _spec_from_run_id(run_id: str, prefixes=None):
        """从 run_id 还原 spec 名：匹配 <prefix><spec>-<ts> 结构。

        如 impl-myspec-1735... → myspec；planner-plan-myspec-1735... → myspec。
        无法识别返回 None。

        orphaned-state-probe-calibration：归一前缀改用真源**全量**前缀
        ``core/agent_runner/run_files.py:RUN_ID_AGENT_PREFIXES``（顺序与真源
        一致、长前缀在前，含 repair- 等全部 run 前缀）——活跃/归属判定对
        repair 通道不再失明（2026-09-15 活跃 repair run 被判「无驱动」误报
        根因①）。失败计数语义拆分到 ``_RUN_PREFIXES``：需要按失败子集还原时
        显式传入（_detect_repeated_failures），MUST NOT 随本函数默认全量前缀
        扩大计数口径（planner-/test- 失败 run 不得纳入，design 1 拆分约束）。

        后缀兼容 attempt（-a<n>）与瞬态重试（-r<n>，fix-provider-transient-backoff
        引入的 in-place retry run_id，形如 <base>-a1-r1）：两者都不影响 spec 名
        还原，若漏剥 -r<n> 将解析失败返回 None，导致 _has_recent_progress 匹配
        不到活跃 run 而误报 stuck（evo-verifier-result-single-source 事故实证）。
        """
        from core.agent_runner.run_files import RUN_ID_AGENT_PREFIXES

        if prefixes is None:
            prefixes = RUN_ID_AGENT_PREFIXES
        for p in prefixes:
            prefix = p[0] if isinstance(p, tuple) else p
            if not run_id.startswith(prefix):
                continue
            rest = run_id[len(prefix) :]
            # \d{9,} 不设位数上限（code-review item bc0fd777ad61）：dispute-judge
            # run_id 的时间戳取 time.time_ns()（pm_engine/dispatch/adjudication.py
            # 组装 judge run）为 19 位纳秒，旧 9-10 位上限使该形态还原失败返回
            # None——判官运行期被误报无驱动 stuck、其失败不计入该 spec 失败连击。
            m = re.match(r"^(.*)-\d{9,}(-(?:a|r)\d+)*$", rest)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _run_terminal_error_text(run_file: Path) -> str:
        """读取产物尾部末事件的 error 文本（终态归因豁免判定用）。

        add-dispatch-precheck-true-fallback 2.3：repeated_failures 计数对带
        [harness-cli-unavailable] 归因的失败豁免。读取范式与 _run_terminal_status
        同源（尾读窗口 + 末行完整事件，解析体已归并 _last_tail_dict_entry
        单点）；仅在终态已判 error 后调用（罕见路径，二次读窗可接受）。
        非字符串错误体经 str() 拼 repr，标记子串仍可命中。
        """
        try:
            last = _last_tail_dict_entry(run_file)
        except OSError:
            return ""
        if not isinstance(last, dict):
            return ""
        error = last.get("error")
        if isinstance(error, str):
            return error
        if error is not None:
            return str(error)
        return ""

    @staticmethod
    def _run_terminal_status(run_file: Path) -> str:
        """读取产物尾部判定终态：error / done / running / empty。

        口径为 classify_run 的**子集**（code-review item dff59c9ccf3d）：仅按
        末行 type=result→done / type=error→error 二分，其余一律 running——
        classify_run 的完整终态集（interrupted/cancelled/superseded 等）在此
        不区分、全落 running。当前唯一消费方 _detect_repeated_failures 只认
        error，不受影响；复用做通用终态判定前须按此子集口径复核。与
        classify_run 一致的只是「尾部窗口取末行完整事件」的读取范式，避免
        跨层 import dashboard。
        """
        # 读取范式（尾读窗口 64KB 对齐史见 code-review item a10425b71546、
        # 边界判定收敛史见 _read_tail_lines 注释）已随解析体归并到
        # _last_tail_dict_entry 单点（仅消除两尾读方法的重复拷贝，判定
        # 口径不变）；本方法只保留 type 二分口径。不复用
        # _file_tail_is_terminal：其只返回「末行是否终态」的 bool，区分不了
        # error/done（本方法的返回值语义）。
        try:
            last = _last_tail_dict_entry(run_file)
        except OSError:
            return "empty"
        if not last:
            return "empty"
        t = last.get("type")
        if t == "result":
            return "done"
        if t == "error":
            return "error"
        return "running"

    # ── 每轮扫描缓存（code-review item cfa277dc36e7）────────────

    def _round_runs_activity(self) -> dict:
        """本轮 runs 目录活跃快照（spec → 最近 mtime），轮首失效、轮内惰性构建。

        _detect_stuck 与 _detect_orphaned_state 共用同一次 glob+stat，替代
        逐 spec 全量扫描（O(spec 数 × run 文件数) → O(run 文件数)）；失效由
        run_once 轮首复位承担（生命周期不跨轮）。半初始化实例（测试用
        __new__ 绕过 __init__）与未过 run_once 的直接调用经 getattr 兜底。
        """
        snap = getattr(self, "_runs_activity_cache", None)
        if snap is None:
            snap = self._runs_activity_cache = _build_runs_activity_snapshot(
                self.project_root
            )
        return snap

    def _round_pgrep_cache(self) -> dict:
        """本轮 pgrep 结果缓存（spec → bool），轮首失效；同轮内同 spec 幂等。"""
        cache = getattr(self, "_pgrep_round_cache", None)
        if cache is None:
            cache = self._pgrep_round_cache = {}
        return cache

    def _has_recent_progress(self, spec: str, now: float, window: float) -> bool:
        """该 spec 是否存在窗口内有写活动的 run 文件（有进度）——非 admin 前缀。

        fix-recovery-path-blockers D1：与模块级 `_has_recent_spec_run` 同语义，
        排除 `admin-` 前缀（`_is_admin_run_id` 单点判定）——Administrator 的
        处置 run 是处置者的活动，不是被处置 SPEC 的驱动证据。

        code-review item 43b4ca8a059e：扫描本体已并入模块级
        `_has_recent_spec_run` 单一实现，本方法仅做参数适配（直接传
        project_root，勿从 runs_dir 路径组件反推），勿再复制第二份扫描体。
        """
        return _has_recent_spec_run(self.project_root, spec, now, window)

    # ── 状态变更历史（抖动检测） ────────────────────────────────

    def _load_history(self) -> dict:
        try:
            data = json.loads(self._history_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_history(self, history: dict):
        # code-review e9b2b61a052b：磁盘满等 OSError 只降级为日志告警，
        # 不沿 _detect_flapping 中断当轮整批信号检测（f9814702b128 /
        # 69e57a219b75 / e459e98bf6f8 三处读侧守卫同旨：不得中断整轮）。
        # 丢一轮写盘可接受：下一轮快照对比自然重建历史并落盘。
        fd = None
        tmp_path = None
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                prefix=".admin_state_history.",
                suffix=".tmp",
                dir=str(self._history_path.parent),
            )
            tmp_path = Path(tmp)
            with open(fd, "w", encoding="utf-8") as f:
                fd = None  # open 成功后 fd 移交 f（with 负责关闭），防下方重复 close
                json.dump(history, f, ensure_ascii=False)
                # 与 store 层落盘口径一致（AdminStore._write_unlocked 同款）：
                # flush+fsync 后才 replace，崩溃不丢最近一轮 flapping 历史
                # （写盘仅发生在边界时刻，开销可忽略）。
                f.flush()
                os.fsync(f.fileno())
            tmp_path.replace(self._history_path)
            # rename 后刷父目录项（_write_unlocked 同款收尾）：目录项变更落盘，
            # 掉电重启后不整体回退为旧历史
            _fsync_parent_dir(self._history_path)
        except OSError as e:
            if fd is not None:
                # mkstemp 之后 open(fd) 之前的极窄异常窗口：close 拿回的 fd 防泄漏
                try:
                    os.close(fd)
                except OSError:
                    pass
            logger = getattr(self, "logger", None)
            if logger is not None:
                try:
                    logger.warning(
                        "admin_monitor",
                        f"flapping 历史写盘失败（降级跳过本轮落盘）: {e}",
                    )
                except Exception:  # noqa: BLE001 — 磁盘满下告警自身也可能失败
                    pass
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _update_history(self, specs: dict, now: float):
        """把当前快照与上次记录对比，状态变化则追加变更事件；每轮统一裁剪过期条目。"""
        history = self._load_history()
        # fix-observability-gaps 4.1：保留窗由 1 小时提升至 24 小时
        # （跨日状态反复不可复盘事故根因）。
        # 口径说明：仅针对 ready↔implementing 的状态切换——非这两个状态的
        # spec 记录不进入 changes（见下方 if status not in ("ready", "implementing")）。
        # flapping 检测（_detect_flapping, FLAPPING_WINDOW_MINUTES=10）按
        # 自身 10 分钟窗过滤，不受保留窗提升影响。
        # 量级评估（2026-09-17 实测）：24h 内自动调度 ready↔implementing
        # 切换约 100-300 条（日均 10-20 spec，每 spec 每日 2-5 次自动转换），
        # 内存占用可接受（每条 ≤200B → 300 条 ≈60KB）；不加条数上限。
        # code-review b7cd3526214a：spec 暂离活跃集（testing/bug-found 等）
        # 不再立即删除整条历史——冻结 last_status/changes 保留至下方
        # 24 小时过期窗自然淘汰，跨第三态的切换序列仍可累计触发 flapping；
        # 条目量受 24h 窗约束，不会无界膨胀。
        HISTORY_RETENTION_SECONDS = 24 * 60 * 60  # 24 小时
        cutoff = now - HISTORY_RETENTION_SECONDS
        changed = False
        for name, entry in specs.items():
            status = entry.get("status")
            if status not in ("ready", "implementing"):
                continue
            rec = history.get(name)
            last_status = rec.get("last_status") if isinstance(rec, dict) else None
            # code-review f9814702b128：rec 为 dict 但缺 "changes" 键或值为
            # null/非列表（手工编辑、旧版本残留）时，原样透传会在下方
            # append/迭代处 AttributeError/TypeError，沿 _detect_flapping
            # 中断整轮信号检测——非 list 一律按空历史处理（读侧对空
            # changes 本就跳过，口径一致；本轮回写即洗成合法形状）。
            raw_changes = rec.get("changes") if isinstance(rec, dict) else None
            changes = raw_changes if isinstance(raw_changes, list) else []
            if last_status is not None and last_status != status:
                changes.append([now, status])
                changed = True
            elif not rec:
                changed = True
            elif not isinstance(rec, dict) or rec.get("inactive_since") is not None:
                # 暂离归来：重写记录时丢弃过期计时戳（一次性写盘）
                changed = True
            elif last_status is None:
                # code-review 69e57a219b75：rec 为 dict 且含合法 changes 但缺
                # last_status（手工编辑、旧版本残留）时，上方三分支均不置
                # changed——内存中已重建的合法形态（见下方 history[name] = ...）
                # 不落盘，下一轮重读仍是畸形形状，该 spec 后续真实状态切换持续
                # 被当首见建档漏记（flapping 失明），直到另一 spec 恰好触发写盘
                # 才自愈。此处置位使修复形态当轮落盘（与其他守卫分支同款的一次性
                # 自愈写盘，不破坏「写盘只发生在边界时刻」口径）。
                changed = True
            # code-review 9063aad172d4：裁剪不再只挂在追加分支——每轮对读到的
            # changes 统一按 cutoff 过滤后再回写，spec 长期停留同一状态时旧条目
            # 同样被 24h 窗淘汰。过滤为空转（未删任何条目）时 changed 不置位，
            # 不产生额外写盘，维持「写盘只发生在边界时刻」的口径。
            # code-review e459e98bf6f8：与 _detect_flapping 读侧形状守卫
            # （f67ba8199742）口径对齐——历史文件被手工编辑或旧版本残留出
            # 畸形条目（非二元 list/tuple 或时间戳非数值）时直接淘汰，
            # 避免 c[0] TypeError 沿 _detect_flapping 中断整轮信号检测。
            pruned = [
                c
                for c in changes
                if isinstance(c, (list, tuple))
                and len(c) == 2
                and isinstance(c[0], (int, float))
                and c[0] >= cutoff
            ]
            if len(pruned) != len(changes):
                changed = True
            changes = pruned
            history[name] = {"last_status": status, "changes": changes}
        # 清理暂离/退场 spec 的历史（避免文件无限膨胀）：不立即删除，改为
        # 冻结保留至 24 小时过期窗自然淘汰——inactive_since 自首次观察到
        # 暂离起算（惰性打点，一次性写盘），写盘只发生在打点/归来清戳/
        # 到期删除等边界时刻，非每轮落盘。
        active = {n for n, e in specs.items() if e.get("status") in ("ready", "implementing")}
        for name in list(history.keys()):
            if name in active:
                continue
            rec = history.get(name)
            if not isinstance(rec, dict):
                del history[name]
                changed = True
                continue
            inactive_since = rec.get("inactive_since")
            if not isinstance(inactive_since, (int, float)):
                rec["inactive_since"] = now
                changed = True
                continue
            if now - inactive_since >= HISTORY_RETENTION_SECONDS:
                del history[name]
                changed = True
        if changed:
            self._save_history(history)
