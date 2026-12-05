# 提案：升级告警裁决覆盖与超时催办机制

## 背景与动机

裁决选项机制（ADJUDICATION_CHOICES 注册表，core/dashboard/data/adjudication_choices.py:519）已覆盖 15 类信号，带 choices 的告警经 core/pm_engine/family.py:2528-2538 接线自动携带选项、由 admin run 一键收口——fenixd-website 对照组 maintree_untracked_stray_escalated 全链 7.8 分钟收口（2026-11-29 15:01:40 WARNING → run success → commit 5df208e）。但两类信号未注册：env_fix_receipt_unverified（发射点 core/admin_monitor.py:8642）与 verify_regression_missing（core/code_fix.py:5955），导致 fenixd-website 4 条告警滞留 47.7~60.8 小时（admin_alerts.json handled=false 实证），其中 env_fix_receipt_unverified 的宿主 spec 已终态 done、属落地判定过窄误报却无法一键关闭。时效面同样无闭环：core/self_review.py:259 UNHANDLED_ESCALATION_AGING_HOURS=24 的龄期盘点只渲染进每日自省摘要（:2953/:2996/:3001 调用），无 severity 升档、无 admin 唤起附载、无消费者——11-29 台账已连续预警仍滚存至第 3 天。

## 目标

1. 注册表为 env_fix_receipt_unverified 登记 spec_scoped 二选（确认已修复→resolve 收口 / 环境仍阻塞→重派验证处置），为 verify_regression_missing 登记全局三选（停用车道 / 补最小测试体系 / 框架豁免），均按 state-advance 档标注（不进 admin_auto_exec 的 reversible-experiment 自动执行）。
2. 升级/信号类告警超 24 小时未 handled：下一次任意 admin 唤起自动附载该告警及其 choices；超 72 小时 severity 升一档（防重复升档）。
3. 机制落地后第一批动作消化存量 4 条（人工动作：4d9d041fd54c 宿主已终态 done，径直关闭）。

## 非目标

- 不改 env_fix_receipt_unverified 的落地判定逻辑与 verify_regression_missing 的根治（根治项属各自轨道；本提案的 verify_regression_missing 三选是根治落地前的过渡 shim，根治件落地后选项自然失活，desc 须注明让位关系）。
- 不动 escalation_chain 链派发通道（chain_choices 附载现状保留，见 core/pm_engine/escalation_chain.py:1766-1816）。
- 不做 dashboard 置顶类 UI 改造（下拉词表经 admin_actions.py:1806 按注册桶自动生成，注册即生效）。