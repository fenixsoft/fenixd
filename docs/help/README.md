# Fenix 帮助中心

欢迎来到 Fenix Loop Engineering Framework 帮助文档。Fenix 是一个通用的 AI 辅助开发框架，通过状态机驱动的 SPEC 生命周期、闭环验证链与多 Agent 协作，把「需求→设计→实现→验证→发布」的全流程自动化：你提出需求，框架自动完成设计、实现与验证，只在最终推送时需要你审批。

本帮助中心按使用场景组织内容。如果你是第一次接触 Fenix，走「新用户入门」路径：从[快速上手](getting-started/01-quick-start.md)开始，用 5 分钟跑通从初始化到交付的端到端流程，再读[核心概念与架构](getting-started/02-concepts.md)，理解闭环原理、Agent 角色分工与 full/fast-track 两种执行模式的区别。如果框架已经跑起来，走「运维排查」路径：遇到 SPEC 卡住、验证失败、告警频发之类的运行问题，直接查[FAQ 与故障排查](runbooks/12-faq.md)按现象定位根因；想系统理解框架靠什么机制保证不出事（声明 lint、晋升门禁、产物硬门、收工守卫、自愈链路与告警分级如何层层设防），读[保障机制](guides/07-governance-safeguards.md)专章；需要追问某条治理规则（预算熔断、重试退避、告警分级）的完整数值口径时，再进[调度与治理规则](guides/07-governance-safeguards.md)细读。其余各章按主题展开：生命周期与状态机、CLI 操作、验证体系、Dashboard 操作、界面批注（原型确认与页面调试两条浏览器点选批注通道）、配置参考、文件与数据地图、日志体系，完整目录见下表。

## 完整目录

| # | 文档 | 一句话简介 |
|---|------|-----------|
| — | [README](README.md)（本页） | 帮助中心目录索引 |
| 01 | [快速上手](getting-started/01-quick-start.md) | 从零到交付的端到端流程 |
| 02 | [核心概念与架构](getting-started/02-concepts.md) | 闭环原理、Agent 角色、执行模式 |
| 03 | [生命周期与状态机](getting-started/03-lifecycle.md) | 11 状态全景与合法转移 |
| 04 | [CLI 操作手册](reference/04-cli.md) | 8 个 /fenix-* skill 详解 |
| 05 | [验证体系](guides/05-verification.md) | 三步流水线、verify.yaml 契约 |
| 06 | [调度与治理规则](guides/07-governance-safeguards.md) | 预算、重试、告警分级、熔断 |
| 07 | [保障机制](guides/07-governance-safeguards.md) | 声明 lint、门禁、守卫、自愈、告警 |
| 08 | [Dashboard 操作手册](guides/08-dashboard.md) | 六页面板与操作指南 |
| 09 | [配置参考](reference/09-config.md) | 全键参考与合并规则 |
| 10 | [文件与数据地图](reference/10-artifacts.md) | STATE.md、runs、日志在哪查 |
| 11 | [日志体系](reference/11-logs.md) | 各日志的用途、格式、轮转与归档 |
| 12 | [FAQ 与故障排查](runbooks/12-faq.md) | 现象→根因→处置，含模型链摘除、吞吐与排水调优、审查车道看门狗 |
| 13 | [自动更新排障](runbooks/13-self-update.md) | 更新失败原因排查与中断后人工恢复 |
| 14 | [知识真相源](reference/14-knowledge-atlas.md) | 目录结构、回填/体检两车道行为 |
| 15 | [dsh 通道运行手册](runbooks/15-dsh-harness-runbook.md) | agent 执行通道切换 dsh 与回切 claude 的运维手册 |
| 16 | [界面批注](guides/16-prototype-annotation.md) | 原型确认（fenix-prototype）与页面调试（fenix-ui-debug）双通道浏览器批注 |

> **以代码为准**：Fenix 行为以仓库代码实现为唯一事实来源。`.fenix/config.template.yaml` 注释已与代码缺省对齐，实际生效值以项目 `.fenix/config.yaml` 为准（未配置键按代码缺省）；键语义易混淆点见 [配置参考](reference/09-config.md#模板值与代码缺省不一致)。
