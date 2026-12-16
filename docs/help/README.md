# Fenix 帮助中心

> 最后更新：2026-12-16 ｜ 适用版本：≥ v0.2.31

读完这篇，你能判断自己手上的这类需求该走哪条路，并找到对应的帮助文档入口。本文档集写给使用 Fenix 框架进行开发的用户：你不必了解框架内部实现，只需要知道提需求、看进度、做审批、排故障时该看哪篇、该做什么。本文档集的示例贯穿使用团队书签墙这个虚构应用：一个内网页，成员提交链接、标题和标签，列表按标签筛选，重复链接会被拒绝。

## 你手上有 → 走哪条路

| 你手上有 | 走哪条路 |
|---|---|
| 第一次接触 Fenix，环境还没装 | 先读[5 分钟快速安装](getting-started/22-install-quick.md)，安装后运行 `/fenix-setup` 初始化；想立刻跑通一遍，接着看[5 分钟概览](getting-started/01-quick-start.md)与[第一个真实 SPEC](getting-started/23-first-spec-tutorial.md)。 |
| 一个明显的小改动（改文案、修小 bug、调一个参数） | 可以直接动手改，也可以走轻量通道：用 `/fenix-new` 创建 SPEC 并选择 `--fast-track`（或接受澄清阶段的 fast-track 建议）；先看[场景：小改动](scenarios/30-make-a-small-change.md)。 |
| 一个清晰的小功能 | 用 `/fenix-new` 把需求描述清楚，走 full 标准闭环；流程示例见[场景：从对话出发](scenarios/31-build-from-a-conversation.md)与[第一个真实 SPEC](getting-started/23-first-spec-tutorial.md)。 |
| 一句还模糊的想法 | 直接把原话交给 `/fenix-new`，在澄清阶段回答它的问题；先看[场景：从对话出发](scenarios/31-build-from-a-conversation.md)。 |
| 已有原型（设计稿或高保真页面） | 用 `/fenix-prototype` 生成可批注原型并迭代确认，批准后原型成为实现的 UI 约束；先看[场景：原型转产品](scenarios/32-turn-a-prototype-into-a-product.md)与[界面批注](guides/16-prototype-annotation.md)。 |
| 一个存量代码库 | 先用 `/fenix-setup` 接入项目（准备 `verify.yaml`、项目约定与知识索引），再立第一个 SPEC；步骤见[场景：存量代码库接入](scenarios/33-onboard-an-existing-codebase.md)。 |
| SPEC 卡住，或想改一个正在跑的 SPEC | 先用 `/fenix-process <spec-name>` 看进展与卡点；要暂停、改方案或恢复，按[生命周期与状态机](getting-started/03-lifecycle.md)的冻结、解冻与恢复运行处置，现象对照[FAQ 与故障排查](runbooks/12-faq.md)。 |
| 想知道要花多少 | 看[成本与预算](guides/26-cost-and-budgets.md)的花费量级与预算三档告警；要调预算键，查[配置参考](reference/09-config.md)。 |

拿不准时，可以对照[三条路线走查](scenarios/34-walk-through-three-routes.md)，看 fast-track 小改、full 标准闭环与存量项目首个 SPEC 的实际耗时和产物。

## 阅读路径

**新用户入门**（约 30 分钟建立完整心智模型）：

1. [5 分钟快速安装](getting-started/22-install-quick.md) — 装好环境并用 `/fenix-status` 验证；
2. [5 分钟概览](getting-started/01-quick-start.md) — 两条命令跑通从初始化到交付的端到端流程；
3. [第一个真实 SPEC](getting-started/23-first-spec-tutorial.md) — 用团队书签墙走完一遍完整教程；
4. [Fenix 如何工作](getting-started/02-concepts.md) — 闭环四步、模式选择、你做的决定与术语；
5. [生命周期与状态机](getting-started/03-lifecycle.md) — 看清 11 个状态与合法转移，知道 SPEC 卡在哪一步意味着什么；
6. [为什么这样设计](getting-started/24-why-fenix-works-this-way.md) — 每条设计选择背后的理由。

**运维排查**（从现象直接定位根因）：

1. [FAQ 与故障排查](runbooks/12-faq.md) — 按现象查根因与处置；
2. [日志体系](reference/11-logs.md) / [文件与数据地图](reference/10-artifacts.md) — 确定该看哪份日志、哪个状态文件；
3. [生命周期与状态机](getting-started/03-lifecycle.md) — 对照状态判断卡在哪一步、怎么恢复；
4. [治理与保障](guides/07-governance-safeguards.md) — 判断是哪条机制在拦截、背后阈值是多少；
5. [配置参考](reference/09-config.md) — 找到要调的键与默认值；
6. [获取帮助](runbooks/27-get-help.md) — 自查后仍解决不了时，按清单附信息求助。

## 目录

### 入门（getting-started）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 01 | [快速上手](getting-started/01-quick-start.md) | 用 5 分钟跑通从初始化到交付的端到端流程 |
| 02 | [Fenix 如何工作](getting-started/02-concepts.md) | 闭环四步、模式选择、你做的决定、Agent 四组概览与术语表 |
| 03 | [生命周期与状态机](getting-started/03-lifecycle.md) | 11 个状态各自意味着什么、合法转移、冻结与取消保持 |
| 22 | [5 分钟快速安装](getting-started/22-install-quick.md) | Linux 与 Windows 两条快速安装路径与验证门 |
| 23 | [第一个真实 SPEC](getting-started/23-first-spec-tutorial.md) | 用团队书签墙走完第一个 SPEC 的完整教程 |
| 24 | [为什么这样设计](getting-started/24-why-fenix-works-this-way.md) | 每条设计选择背后的「问题是…所以…」理由 |
| 25 | [认识 14 类 Agent](getting-started/25-meet-the-agents.md) | 按执行、评审、守护、进化四组认识每类 Agent |

### 场景（scenarios）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 30 | [小改动](scenarios/30-make-a-small-change.md) | 什么时候不需要 SPEC，什么时候走 fast-track |
| 31 | [从对话出发](scenarios/31-build-from-a-conversation.md) | 把一段讨论变成 `/fenix-new` 的输入并在澄清阶段作答 |
| 32 | [原型转产品](scenarios/32-turn-a-prototype-into-a-product.md) | 出原型、批注迭代与批准后用原型约束实现 |
| 33 | [接入存量代码库](scenarios/33-onboard-an-existing-codebase.md) | `/fenix-setup` 前准备什么，以及从零写 verify.yaml |
| 34 | [三条路线走查](scenarios/34-walk-through-three-routes.md) | fast-track、full 与存量首个 SPEC 三条路线的实际走查 |
| 35 | [推送之后](scenarios/35-after-push.md) | 归档、知识回填、复盘指标与 evo 建议立项 |

### 指南（guides）

| # | 文档 | 一句话简介 |
|---|------|-----------|
| 05 | [验证体系](guides/05-verification.md) | 三步流水线、verify.yaml 契约与打回规则 |
| 07 | [治理与保障](guides/07-governance-safeguards.md) | 保障机制（lint/门禁/守卫/自愈/告警）与调度治理数值口径 |
| 08 | [Dashboard 操作手册](guides/08-dashboard.md) | 六页面板、SPEC 操作与运维入口 |
| 16 | [界面批注](guides/16-prototype-annotation.md) | 原型确认（fenix-prototype）与页面调试（fenix-ui-debug）双通道浏览器批注 |
| 17 | [安全与隐私](guides/17-safety-privacy.md) | 防自批与治理闭环、数据落盘敏感面、外部模型调用边界、运行权限假设 |
| 20 | [最佳实践](guides/20-best-practices.md) | SPEC 粒度与拆分、验收标准写法、知识回填纪律、常见反模式 |
| 21 | [Windows 工位（playgroup）](guides/21-playgroup-workstation.md) | 可选工位消费：skill 探测语义、统一 CLI、Dashboard 面板与软链注册 |
| 26 | [成本与预算](guides/26-cost-and-budgets.md) | 一次 SPEC 的花费量级、预算三档告警与烧钱止损入口 |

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
| 27 | [获取帮助](runbooks/27-get-help.md) | 先查、再问、提 issue 的三级求助路径与要附的信息 |

### 附录

| 文档 | 一句话简介 |
|------|-----------|
| [全新环境部署手册](install.md) | 在干净的 Linux / Windows 机器上从零安装 fenixd 与全部依赖 |
| [变更记录](CHANGELOG.md) | 影响帮助文档读者行为或口径的重大变更，一行式条目（最新在上） |

> **变更记录**：影响帮助文档读者行为或口径的重大变更按日期倒序登记在[变更记录](CHANGELOG.md)（最新在上），升级前建议先扫一眼。

> **以代码为准**：Fenix 行为以仓库代码实现为唯一事实来源。`.fenix/config.template.yaml` 注释已与代码缺省对齐，实际生效值以项目 `.fenix/config.yaml` 为准（未配置键按代码缺省）；键语义易混淆点见[配置参考](reference/09-config.md#模板值与代码缺省不一致)。
