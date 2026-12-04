# Fenix 帮助中心

欢迎来到 Fenix Loop Engineering Framework 帮助文档。Fenix 是一个通用的 AI 辅助开发框架，通过状态机驱动的 SPEC 生命周期、闭环验证链与多 Agent 协作，把「需求→设计→实现→验证→发布」的全流程自动化：你提出需求，框架自动完成设计、实现与验证，只在最终推送时需要你审批。

本帮助中心按读者的任务分四组组织——**入门**（学会）、**指南**（操作）、**参考**（查阅）、**运维手册**（排障），另有根级**附录**（全新环境部署手册与[变更记录](CHANGELOG.md)——影响读者行为或口径的重大变更按日期倒序登记于此）。不知道从哪开始时，先选一条阅读路径：第一次接触 Fenix 走「新用户入门」，框架已经在跑、遇到问题走「运维排查」。

## 阅读路径

**新用户入门**（约 30 分钟建立完整心智模型）：

1. [快速上手](getting-started/01-quick-start.md) — 用 5 分钟跑通从初始化到交付的端到端流程；
2. [核心概念与架构](getting-started/02-concepts.md) — 理解闭环原理、Agent 角色分工与 full / fast-track 两种执行模式；
3. [生命周期与状态机](getting-started/03-lifecycle.md) — 看清 11 个状态与合法转移，知道 SPEC 卡在哪一步意味着什么；
4. [验证体系](guides/05-verification.md) — 理解三步验证流水线与 `verify.yaml` 契约。

**运维排查**（从现象直接定位根因）：

1. [FAQ 与故障排查](runbooks/12-faq.md) — 按现象查根因与处置；
2. [日志体系](reference/11-logs.md) / [文件与数据地图](reference/10-artifacts.md) — 确定该看哪份日志、哪个状态文件；
3. [治理与保障](guides/07-governance-safeguards.md) — 判断是哪条机制在拦截、背后阈值是多少；
4. [配置参考](reference/09-config.md) — 找到要调的键与默认值。

## 目录

### 入门（getting-started）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 01 | [快速上手](getting-started/01-quick-start.md) | 从零到交付的端到端流程 |
| 02 | [核心概念与架构](getting-started/02-concepts.md) | 闭环原理、Agent 角色、执行模式 |
| 03 | [生命周期与状态机](getting-started/03-lifecycle.md) | 11 状态全景与合法转移 |

### 指南（guides）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 05 | [验证体系](guides/05-verification.md) | 三步流水线、verify.yaml 契约 |
| 07 | [治理与保障](guides/07-governance-safeguards.md) | 保障机制（lint/门禁/守卫/自愈/告警）与调度治理数值口径 |
| 08 | [Dashboard 操作手册](guides/08-dashboard.md) | 六页面板与操作指南 |
| 16 | [界面批注](guides/16-prototype-annotation.md) | 原型确认（fenix-prototype）与页面调试（fenix-ui-debug）双通道浏览器批注 |
| 17 | [安全与隐私](guides/17-safety-privacy.md) | 防自批与治理闭环、数据落盘敏感面、外部模型调用边界、运行权限假设 |
| 20 | [最佳实践](guides/20-best-practices.md) | SPEC 粒度与拆分、验收标准写法、知识回填纪律、常见反模式 |
| 21 | [Windows 工位（playgroup）](guides/21-playgroup-workstation.md) | 可选工位消费：skill 探测语义、统一 CLI、Dashboard 面板与软链注册 |

### 参考（reference）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 04 | [CLI 操作手册](reference/04-cli.md) | 8 个 /fenix-* skill 详解 |
| 09 | [配置参考](reference/09-config.md) | 常用键速查、全键参考与合并规则 |
| 10 | [文件与数据地图](reference/10-artifacts.md) | STATE.md、runs、日志在哪查 |
| 11 | [日志体系](reference/11-logs.md) | 各日志的用途、格式、轮转与归档 |
| 14 | [知识真相源](reference/14-knowledge-atlas.md) | 知识页 schema、蒸馏/体检/回填车道与 index-first 消费纪律 |
| 18 | [API 参考](reference/18-api-reference.md) | Dashboard 全量 HTTP API 清单（路径/方法/参数/响应码） |

### 运维手册（runbooks）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 12 | [FAQ 与故障排查](runbooks/12-faq.md) | 现象→根因→处置，含模型链摘除、吞吐与排水调优、审查车道看门狗 |
| 13 | [自动更新排障](runbooks/13-self-update.md) | 更新失败原因排查与中断后人工恢复 |
| 15 | [dsh 通道运行手册](runbooks/15-dsh-harness-runbook.md) | agent 执行通道切换 dsh 与回切 claude 的运维手册 |
| 19 | [升级与迁移](runbooks/19-upgrade-migration.md) | 版本升级步骤与回退、数据与配置迁移、破坏性变更应对 |

### 附录

| 文档 | 一句话简介 |
|------|-----------|
| [全新环境部署手册](install.md) | 在干净的 Linux / Windows 机器上从零安装 fenixd 与全部依赖 |
| [变更记录](CHANGELOG.md) | 影响帮助文档读者行为或口径的重大变更，一行式条目（最新在上） |

> **以代码为准**：Fenix 行为以仓库代码实现为唯一事实来源。`.fenix/config.template.yaml` 注释已与代码缺省对齐，实际生效值以项目 `.fenix/config.yaml` 为准（未配置键按代码缺省）；键语义易混淆点见[配置参考](reference/09-config.md#模板值与代码缺省不一致)。
