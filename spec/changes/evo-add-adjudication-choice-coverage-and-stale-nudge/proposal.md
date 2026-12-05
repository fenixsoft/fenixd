# 提案：升级告警裁决覆盖与超时催办机制

## 背景与动机

裁决选项机制（`ADJUDICATION_CHOICES` 注册表，core/dashboard/data/adjudication_choices.py，源表 `_ADJUDICATION_REGISTRY`）现覆盖 17 类信号（`registered_signal_types()` 实测 17）；带 choices 的信号经 core/pm_engine/family.py 的 `_send_human_escalation_alert` 内 `choices_for` 单点接线随 ESCALATION 告警记录快照，Dashboard 读侧再经 core/dashboard/data/admin_alerts.py 的 `_with_registry_choices` 对无快照未处理件回退注入——fenixd-website 对照组 maintree_untracked_stray_escalated 全链 7.8 分钟收口（2026-11-29 15:01:40 WARNING → run success → commit 5df208e）。但两类信号未注册：env_fix_receipt_unverified（发射点 core/admin_monitor.py 内 `env_fix_receipt_unverified` 升级告警 append，kind=ESCALATION）与 verify_regression_missing（发射点 core/code_fix.py 的 `write_regression_signal`，写 kind=SIGNAL 且 spec=None），导致 fenixd-website 4 条告警滞留 47.7~60.8 小时（admin_alerts.json handled=false 实证），其中 env_fix_receipt_unverified 的宿主 spec 已终态 done、属落地判定过窄误报却无法一键关闭。时效面同样无闭环：core/self_review.py 的 `UNHANDLED_ESCALATION_AGING_HOURS=24` 龄期盘点（`_unhandled_escalation_aging`）只渲染进每日自省摘要，无 severity 升档、无 admin 唤起附载、无消费者——11-29 台账已连续预警仍滚存至第 3 天。

> **行号口径**：主树存在并发改动，本文全部定位以符号/函数名为准，行号仅在评审时点可参考，不作为实现断言。
>
> **通道差异（实现前提）**：family.py 的写侧 choices 快照单点只服务 kind=ESCALATION 告警；直接 `store.append` 的 env_fix_receipt_unverified 不在该单点，其选项由读侧注册表回退在告警区渲染与 alert-resolve 时注入。verify_regression_missing 属 kind=SIGNAL 且不入告警区（`_unhandled_records` 仅取 ESCALATION），其选项消费面是 Administrator 处置契约（agents/administrator.md「记录无 choices 字段时以注册表为准」）与本次 24h 附载，不承诺出现于 Dashboard 告警区下拉。

## 目标

1. 注册表为 env_fix_receipt_unverified 登记 spec 作用域二选：`env_fix_confirm_resolved`（action `ignore`，确认已修复→resolve 收口）/ `env_fix_reenv_reverify`（action `reset_verification`，环境仍阻塞→重派验证处置；仅宿主 spec 冻结/blocked 时可用，终态 spec 用前者收口）。为 verify_regression_missing 登记全局三选（spec_scoped=False）：`disable_regression_lane`（停用提醒车道）/ `draft_minimal_regression`（补最小测试体系）/ `waive_regression_missing`（框架豁免）。全部 risk_tier=state-advance，不进 admin_auto_exec 的 reversible-experiment 自动执行。
2. 升级/信号类告警超 24 小时未 handled：admin_monitor 的下一次唤起（`_invoke_administrator` 单点，覆盖自动检测与手动 invoke；不含 escalation_chain 链派发）自动附载该告警摘要及其 choices（未注册信号只附摘要），单次上限 5 条；超 72 小时 major 告警 severity 升为 critical（critical 不变、其余档位不动，避免 warning/minor 被意外推入人工队列），带已升档标记防重复。
3. 机制落地后第一批动作消化存量 4 条（人工动作：4d9d041fd54c 宿主已终态 done，径直关闭；其余按新选项逐条裁决）。

## 非目标

- 不改 env_fix_receipt_unverified 的落地判定逻辑与 verify_regression_missing 的根治（根治项属各自轨道；本提案的 verify_regression_missing 三选是根治落地前的过渡 shim，根治件落地后选项自然失活，desc 须注明让位关系）。
- 不动 escalation_chain 链派发通道（`chain_choices` 附载现状保留，见 core/pm_engine/escalation_chain.py 的 `choices_for_admin_chain` 组装处）。
- 不做 dashboard 置顶类 UI 改造：ESCALATION 告警的下拉词表经读侧注册表回退自动生成（admin_actions.py 的 `choices_for_admin_chain` 单源说明），注册即生效；verify_regression_missing 为 kind=SIGNAL，不在告警区，不新增前端入口。
