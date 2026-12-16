# 能力面→帮助文档映射表（docs-map）

<!-- knowledge: capability=docs-map rev=2
     sources=spec/changes/docs-impact-declaration,spec/changes/rewrite-help-docs-for-users -->

知识真相源能力域到 `docs/help/` 帮助篇目的映射表：SPEC 起草时据此判断「这次改动可能影响哪些人类文档」，填写 proposal.md 的 Docs Impact 声明块（docs-impact-declaration 机制）。路径形态为**分组 IA 实际结构**（rewrite-help-docs-for-users 后为 getting-started/scenarios/guides/reference/runbooks 五组 + 根级 README.md、install.md、CHANGELOG.md；`diagrams/` 为跨页共享的 5 张手写语义 SVG 资源）。

## 边界声明

- **本表纯参考，lint 不消费**：docs-impact 晋升门只做声明块存在性与路径存在性校验，不消费本表（D6——映射完整性是判断题，机械核不把本表变成需要机械同步的第二真相源）；映射找没找全归评审门（docs-sync-gates，另立 SPEC）。
- **以代码为准、锚点真实存在**：本表篇目路径与能力域 slug 以实现时点仓库实际结构为准；能力域清单单源是 `spec/knowledge/index.md`（分组与域 slug 演进以彼处为准，本表随后续批次对账更新）。
- **映射是「可能相关」不是「必然修改」**：表中篇目是该能力域行为/口径的人类文档承载面，SPEC 是否真需要同步某篇目仍由起草者按改动实质判断——判断依据见下方用法段。

## 映射表

### 1 项目与规格

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| project-management | getting-started/03-lifecycle.md（项目生命周期与冻结/删除停止语义）、getting-started/22-install-quick.md（安装启动）、install.md、runbooks/12-faq.md |
| planning-generation | getting-started/01-quick-start.md、getting-started/23-first-spec-tutorial.md（提需求到成文动线）、scenarios/31-build-from-a-conversation.md、guides/20-best-practices.md（SPEC 粒度与拆分） |
| ui-prototyping | guides/16-prototype-annotation.md（原型确认环与界面批注）、scenarios/32-turn-a-prototype-into-a-product.md |
| spec-lifecycle | getting-started/03-lifecycle.md（状态机全部状态与合法转移）、getting-started/02-concepts.md（如何工作枢纽页）、scenarios/34-walk-through-three-routes.md、scenarios/35-after-push.md、reference/04-cli.md（spec 状态操作命令） |

### 入门与场景页（读者动线入口）

| 主题 | 相关篇目（docs/help/ 下） |
| --- | --- |
| 快速安装 | getting-started/22-install-quick.md（5 分钟快速安装）、install.md（完整部署手册） |
| 第一个真实 SPEC / 从对话出发 | getting-started/23-first-spec-tutorial.md、scenarios/31-build-from-a-conversation.md |
| 为什么这样设计 / 认识 Agent | getting-started/24-why-fenix-works-this-way.md、getting-started/25-meet-the-agents.md |
| 小改动 / 三条路线走查 | scenarios/30-make-a-small-change.md、scenarios/34-walk-through-three-routes.md |
| 原型转产品 | scenarios/32-turn-a-prototype-into-a-product.md、guides/16-prototype-annotation.md |
| 存量代码库接入 | scenarios/33-onboard-an-existing-codebase.md、getting-started/22-install-quick.md |
| 推送之后 / 归档回填 | scenarios/35-after-push.md、reference/14-knowledge-atlas.md |
| 成本与预算 | guides/26-cost-and-budgets.md、reference/09-config.md（费控配置）、guides/08-dashboard.md（成本观测） |
| 获取帮助 | runbooks/27-get-help.md、runbooks/12-faq.md、reference/11-logs.md、getting-started/03-lifecycle.md |
| 共享图形资源 | docs/help/diagrams/（loop-four-steps / state-machine / agent-topology / full-vs-fast-track / verify-pipeline，跨页引用） |

### 2 执行车道

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| dispatch-scheduling | guides/07-governance-safeguards.md（优先级/并发/三类预算/重试退避）、scenarios/30-make-a-small-change.md（fast-track 路线） |
| implementer-lane | reference/10-artifacts.md（Deliverables 声明段与任务产物）、guides/07-governance-safeguards.md |
| verify-pipeline | guides/05-verification.md（验证体系全篇）、scenarios/33-onboard-an-existing-codebase.md（verify.yaml 编写教程） |
| verdict-adjudication | guides/05-verification.md（verdict 分类与修复循环） |
| code-review-lane | guides/07-governance-safeguards.md（审查车道治理规则） |
| code-fix-lane | guides/07-governance-safeguards.md（fix 族谱收敛）、runbooks/12-faq.md（修复循环现象面） |

### 3 运行时与守护

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| agent-runtime | reference/10-artifacts.md（run 产物留存）、reference/11-logs.md、getting-started/25-meet-the-agents.md（14 类 Agent 卡片） |
| harness-integration | runbooks/15-dsh-harness-runbook.md（dsh 通道切换与回切） |
| run-resilience | guides/07-governance-safeguards.md（超时监督/自动恢复/失败分类）、runbooks/27-get-help.md（故障取证与求助） |
| recovery-continuity | guides/07-governance-safeguards.md（重启协议）、runbooks/12-faq.md |
| daemon-runtime | docs/install.md（仓库根机器可读部署手册，非帮助篇；帮助侧为 getting-started/22-install-quick.md）、runbooks/19-upgrade-migration.md（升级与迁移）、runbooks/13-self-update.md |
| worktree-vc | guides/07-governance-safeguards.md（merge 熔断与合回治理）、reference/10-artifacts.md |

### 4 模型与成本

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| provider-models | reference/09-config.md（Provider 配置键单源） |
| cost-observability | reference/09-config.md（费控配置）、guides/08-dashboard.md（成本观测界面）、guides/26-cost-and-budgets.md（成本与预算） |

### 5 前端交互

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| dashboard-frontend | guides/08-dashboard.md（Dashboard 操作手册） |
| dashboard-platform | guides/08-dashboard.md、reference/18-api-reference.md（平台层 API） |
| mobile-adaptation | guides/08-dashboard.md（移动端用法面） |

### 6 运维与自愈

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| admin-ops | guides/08-dashboard.md（运维页与告警面）、runbooks/12-faq.md、reference/11-logs.md |
| self-evolution | guides/07-governance-safeguards.md（自省与自愈治理）、runbooks/12-faq.md |

### 7 工程与质量

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| test-engineering | guides/05-verification.md（全量回归的声明与执行） |
| build-gates | guides/20-best-practices.md（构建门禁实践） |
| codebase-structure | guides/20-best-practices.md（结构纪律） |
| time-semantics | guides/20-best-practices.md（时间语义实践） |

### 8 文档与知识

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| docs-help | guides/08-dashboard.md（帮助中心）、README.md（选路线入口与文档目录） |
| knowledge-atlas | reference/14-knowledge-atlas.md（知识真相源全篇） |

### 9 框架定位与对标

| 能力域 | 相关篇目（docs/help/ 下） |
| --- | --- |
| framework-positioning | getting-started/24-why-fenix-works-this-way.md（设计选择与定位解释；对外营销定位仍不属帮助文档读者面） |

## 起草时如何用本表填 docs-impact 块

1. **定位能力域**：从 SPEC 的 proposal 正文（What Changes / Impact 段）识别触碰的模块与机制，对照 `spec/knowledge/index.md` 找到对应能力域（index-first 纪律）。
2. **查表拿候选篇目**：在上方映射表找到该能力域行，得到候选篇目清单。
3. **判断实质影响**：逐一问「本 SPEC 改动后，该篇目描述的行为/口径/数值/界面是否还准确？」——影响则把篇目路径填入 `impacted_docs`（推荐写 `docs/help/` 全前缀形态，如 docs/help/guides/05-verification.md；裸组路径形态如 guides/05-verification.md 亦被门接受）；同步受影响的知识页路径填入 `knowledge_pages`。
4. **无影响也须落字**：确认全部候选篇目不受影响（或 SPEC 属纯内部机制改动）时，`impacted_docs`/`knowledge_pages` 留空数组，`no_impact` 给出一句理由——三字段全空会被晋升 lint 拦截。
5. **路径存在性自检**：声明的路径必须在主树真实存在（lint 机械校验）；映射表之外自行发现的篇目同样可填——本表是查表起点，不是穷举白名单。

## 溯源

- 2026-12-03 docs-impact-declaration（spec/changes/docs-impact-declaration/） — 建立映射表：9 组能力域到分组 IA 篇目的映射、起草填块用法段、纯参考边界声明（D6）
- 2026-12-16 rewrite-help-docs-for-users（spec/changes/rewrite-help-docs-for-users/） — 登记 12 篇新页（22 / 23 / 24 / 25 / 30–35 / 26 / 27）与能力面映射；标注 `docs/help/diagrams/` 为跨页共享资源；分组说明四组→五组
