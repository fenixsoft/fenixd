# SPEC 生命周期
> 最后更新：2026-12-17 15:50 UTC+8

SPEC 生命周期。本域能力页清单如下。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [approve-mode](approve-mode.md) | 审批模式（人工审批门开关） | 2026-10-03 04:59 |
| [draft-promotion-gate](draft-promotion-gate.md) | 草稿 drafted→ready 晋升门控（promote_mode 模式开关；晋升链机械 lint 含中文标题存在性硬门与 tasks.md 一次全报，fix-cr-* 豁免；tasks lint 拒绝后修复落盘秒级唤醒重评；dashboard 清错显式留痕） | 2026-11-16 21:55 |
| [spec-drafting](spec-drafting.md) | SPEC 起草声明 lint 预检（五项单源与晋升同源同口径、三个消费面〔机器草稿落库闸门/code-review 薄委托/CLI〕吃同一套规则、fenix_spec.py lint 子命令退出码契约、失败语义分层、skill §3.3 一条命令纪律） | 2026-12-05 13:12 |
| [manual-spec-promotion](manual-spec-promotion.md) | SPEC 手工晋升 | 2026-10-03 04:59 |
| [spec-review-gate](spec-review-gate.md) | 方案评审门（reviewing 状态） | 2026-10-11 02:08 |
| [spec-review-agent](spec-review-agent.md) | 方案评审 agent（判官范式契约与模型路由，判官车道已接入候选环） | 2026-11-10 12:24 |
| [spec-review-recovery](spec-review-recovery.md) | 评审结论消费与中断恢复 | 2026-12-16 17:34 |
| [spec-review-rejection-schema](spec-review-rejection-schema.md) | 评审拒绝结果的结构化模式 | 2026-10-03 04:59 |
| [spec-review-infra-attribution](spec-review-infra-attribution.md) | 评审供给失败归因（结构化桥接+失败行归因括注/熔断成功清零/在飞上限/冻结文案红线） | 2026-10-31 16:23 |
| [spec-manual-activation](spec-manual-activation.md) | SPEC 手工激活 | 2026-10-03 04:59 |
| [scheduled-spec-pickup](scheduled-spec-pickup.md) | SPEC 定时拾取（start_after） | 2026-10-03 04:59 |
| [scheduled-spec-unfreeze](scheduled-spec-unfreeze.md) | SPEC 定时解冻 | 2026-10-03 04:59 |
| [start-after-scope-config](start-after-scope-config.md) | start_after 拾取范围配置 | 2026-10-03 04:59 |
| [spec-concurrency-governance](spec-concurrency-governance.md) | 同 SPEC 在飞并发治理 | 2026-10-03 04:59 |
| [spec-content-integrity-gate](spec-content-integrity-gate.md) | SPEC 内容完整性门 | 2026-10-03 04:59 |
| [spec-event-hooks](spec-event-hooks.md) | SPEC 事件钩子（restart-dashboard 执行侧 systemctl 化） | 2026-11-05 04:11 |
| [spec-archive](spec-archive.md) | SPEC 归档（手动/查询/自动） | 2026-10-06 17:00 |
| [auto-spec-archive](auto-spec-archive.md) | SPEC 自动归档（阈值水位排水+孤儿目录时效接管+每日水位盘点；草案期孤儿不在任何自动通道、补注册滞后指纹） | 2026-12-16 17:34 |
| [archive-state-relocation](archive-state-relocation.md) | STATE.md 条目迁出与归档清单 | 2026-10-06 17:00 |
| [archive-auto-commit](archive-auto-commit.md) | 归档产物自动提交 | 2026-10-03 04:59 |
| [fast-track-mode](fast-track-mode.md) | 快车道执行模式 | 2026-10-08 04:02 |
| [fast-track-mode-selection](fast-track-mode-selection.md) | 快车道选道判定 | 2026-10-03 04:59 |
| [fast-track-scale-precheck](fast-track-scale-precheck.md) | 快车道规模预检 | 2026-10-03 04:59 |
| [spec-lifecycle-state-model](spec-lifecycle-state-model.md) | SPEC 生命周期状态机与 STATE.md 原子读写（含冻结现场字段保全缺口与人工解冻显式 status 纪律） | 2026-11-04 16:30 |
| [platform-port-observability-checklist](platform-port-observability-checklist.md) | 平台移植类 SPEC 观测交付检查单（起草+评审双生效点） | 2026-10-11 03:32 |
| [docs-impact-gates](docs-impact-gates.md) | 文档影响同步三闸门（起草义务/评审核查/收尾 docs-lint 条件注入，截止豁免语义） | 2026-12-04 00:33 |
| [spec-authoring-conventions](spec-authoring-conventions.md) | SPEC 立项与成文定调（设计定稿前置立项入口、Scenario 优过正文、配置项必须同步设置界面） | 2026-11-04 17:07 |
| [spec-chinese-title](spec-chinese-title.md) | SPEC 展示标题 display name（双语两字段 title=项目 locale 语言标题 + title_en 英文、立项双通道一次生成、读侧 read_spec_titles 活跃优先归档回退与 API 两字段透传、前端 pickSpecTitle 按界面语言三级回退与两种标题命中搜索、晋升 lint title 必填 title_en/locale 缺失仅告警、活跃集双语齐备由 backfill_spec_title_en.py verify 审计与跨项目 report 只读盘点、id/name 语义分离） | 2026-12-17 15:50 |
