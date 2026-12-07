# 报告二：fenixd 对标一流 AI-Native SDLC 的能力补全需求清单

> 依据：10 个调研线（17 家平台全景核实 + 9 家文档/能力深读），全部为 2026-12-02 实地抓取，来源 URL 见附录。
> fenixd 定位前提：**开源、本地 daemon、harness 中立、文件即状态、多项目单机**——凡与此定位冲突的企业形态（SaaS 多租户、云 VM 池、SOC2 合规）不列为本体需求，只列观察。

## 0. 结论摘要

fenixd 在「验证与质量闭环」上是**独有领先**的（零 LLM 验证引擎 + 冻结场景 + 证据裁决 + 预算熔断，9 家对标无一有等价物）；在「治理自愈」「成本观测」「知识真相源」上处于第一梯队。真正的系统性差距集中在四条边：**① 触发与集成面**（对手全都活在 GitHub/Slack/工单里，fenixd 只活在会话里）、**② 执行安全面**（对手都有声明式沙箱/权限策略，fenixd 靠 worktree 裸奔）、**③ 扩展生态面**（MCP/API/插件已是行业标配，fenixd 全无）、**④ 代码库理解面**（对手自动生成架构理解，fenixd 依赖人喂知识）。共整理 **24 条需求**（P0×6 / P1×9 / P2×9）。

## 1. 对标对象与结论一览

| 平台 | 定位 | 对 fenixd 最可抄的一点 |
|------|------|----------------------|
| Factory AI | 单一 Droid + Automations 技能矩阵 + Workstreams 编排 | Agent Readiness 成熟度模型；Automations 事件触发矩阵；Changelog 双 facet 过滤 |
| Port | AI Software Factory：context lake + workflows + agent management | 「目录即 agent 上下文」；workflow 即 SDLC 编排；virtual MCP server 按 agent 裁剪工具 |
| Cognition Devin | 云端自主 SWE，ACU 计费 | DeepWiki 架构 wiki；Knowledge→Skills 的组织知识通道；会话回放与 Session Insights |
| OpenAI Codex | ChatGPT 内编码 agent（云+CLI+IDE） | PR 原生工作流（@codex review / GitHub Action）；AGENTS.md 单文件驱动实现+review 规则 |
| AWS Kiro | spec-driven 的 unified agent harness（IDE/CLI/Web/Crew） | **与 fenixd 同构度最高**：spec 三件套（EARS）、hooks 事件自动化、steering 项目规范、Crew 常驻 agent 监听 backlog/CI |
| Cursor(Grok Build) | IDE + 云后台 agent + Automations | Merkle 树代码索引与团队复用；Automations 定时/事件模板库 |
| GitHub Copilot coding agent + Spec Kit | issue 指派触发 + SDD 工具包 | 「assign 即触发、PR 即界面」的零学习成本入口；Spec Kit 的 SDD 命令族生态位 |
| OpenHands | 开源 agent 平台 | 「OpenHands in Your SDLC」专页 + 9 个用例页（文档即销售） |
| Sourcegraph Amp | 载体式 IA（Orbs/Boxes/Apps） | 按「运行载体」组织产品叙事 |
| CodeRabbit / Greptile / Qodo | 审查单点平台化 | `.coderabbit.yaml`/REVIEW.md 式配置化审查车道 |
| Backstage / Cortex / OpsLevel | 门户+工程智能 | catalog-as-context；scorecard 承载标准与 DORA |

**回避**：Google Jules 已于 2026-10-29 发布 "Jules Turndown"（全量导出=进入关停程序），不可对标其存续形态。

## 2. fenixd 已领先、无需补的能力（对标校准）

1. **确定性验证闭环**：规划冻结→零 LLM 引擎逐断言→证据裁决。对标中只有 Kiro 的 Correctness（property-based testing，IDE 限定）与 Factory Automated QA（附证据）沾边，无一家有「场景冻结防放水 + 二元裁决 + 归因可信度」的完整链。**这是 fenixd 的头号差异化，应保持并作为对外叙事的第一张牌**。
2. **治理自愈**：admin/arbiter 双车道、告警分级、处置链、失败归因降噪——对标平台的「自主性」都靠 prompt 约束，fenixd 是机械防线。
3. **成本与预算**：本地计价、token 预算三档、车道级停滞记账——比 Devin ACU 更细。
4. **知识真相源**：spec/knowledge 能力域组织 + index-first 消费 + 回填管线——Devin Knowledge 已弃用迁移中，Kiro steering 只有三件套；fenixd 的知识体系更成体系。
5. **harness 中立**：进程边界协议 + adapter——Claude Code/DSH 双通道已是独有形态。
6. **框架自举**：600+ SPEC 由框架自己完成，自进化车道——对标平台无此证据。

## 3. 需求清单

> 优先级判据：P0=补上后核心循环的「入口与安全」完整（不做则 fenixd 只能活在会话里）；P1=运营成熟度；P2=生态与远期形态。每条给出对标出处与建议形态（对齐 fenixd「文件即状态、确定性闸门」哲学）。

### A. 触发与集成面（P0 主战场）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| A1 | **Git 平台原生触发**：issue 指派/标签触发 SPEC 立项；PR 评论命令（如 `/fenix fix`、`/fenix review`）触发修复或审查车道 | Copilot（assign 即触发）、Devin（PR 评论 /devin）、Codex（@codex） | GitHub/GitLab webhook → 立项通道复用 spec-lifecycle；命令语法在 `.fenix/config.yaml` 声明 | **P0** |
| A2 | **PR 输出通道**：SPEC done 后除推送分支外可自动开 draft PR，PR 描述自动携带 SPEC 摘要+验证证据链接 | 全线标准行为（Devin/Codex/Copilot 均 WIP draft PR + 边干边推） | worktree-vc 推送链扩展：`push → open PR` 两段式，PR 正文由 SPEC 卡片模板生成 | **P0** |
| A3 | **定时/事件自动化通道**：通用 Automations 机制——cron/事件（CI 失败、告警、告警台账清零）→ 预定义 SPEC 模板立项 | Factory Automations（Triage/QA/Incident 矩阵）、Cursor Automations、Devin Automations、Port workflows | 新能力域：trigger 定义（yaml）+ 动作绑定既有车道；code-review 夜间车道改写为首个实例。**与既有 SPEC 事件钩子（`spec-event-hooks`）正交不重复**：钩子=框架内部状态转移的**出站**反应器（七种旁路动作、不产生新工作、听不到外部事件与纯时钟）；A3=外部世界的**入站**立项器（cron/外部事件→新 SPEC 进完整循环）。复用 HookEngine 的审计/告警/幂等纪律与 60s 周期扫描承载 cron；需新建外部事件接入面、trigger yaml、SPEC 模板绑定（联 G2）与入站去重防风暴（出站「一次执行不重试」语义不适用入站重复投递） | **P0** |
| A4 | **IM 触发面**：Slack/飞书类 webhook 入站（发消息→立项/查询状态），出站通知（SPEC 终态/告警推送） | Devin Slack/Teams、Factory Delegations×5、Codex Slack | 出站先做（dashboard 事件流已有，接 webhook 出站成本低）；入站走 A1 同一触发层 | P1 |
| A5 | **工单系统集成**：Jira/Linear issue → SPEC 双向绑定（状态回写） | Devin/Factory/Codex/Port 全线 | 远期；先在 A1 触发层预留 issue 源抽象 | P2 |

### B. 执行安全与沙箱（P0）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| B1 | **Agent 权限策略面**：声明式 allow/deny/ask——网络访问开关、命令白名单、文件路径边界，按车道/SPEC 级配置 | Codex permission profiles、Kiro Enterprise policy as code（allow/deny/ask）、Factory Droid Shield 命令策略、Copilot 沙箱防火墙 | `.fenix/policy.yaml`；harness adapter 层注入（Claude Code permission modes / DSH 已有沙箱面）；违规即落裁决证据 | **P0** |
| B2 | **推送与合并的机械防自批**：agent 产物不得自批自合的硬规则显式化（现依赖审批门语义） | Copilot（仅 copilot/* 分支、不能自批自合、人工批准后才跑 CI） | gates 域新增规则：approve 记录必须来自人工通道身份；PR reviewer 黑名单含框架自身身份 | **P0** |
| B3 | **统一 Secrets 管理**：org/项目/场景三级凭据引用与注入（验证环境、git 推送、provider key 各处凭据单源） | Devin Secrets（org/personal/repo/session+TOTP）、Codex environments 凭据、Factory Environments | `.fenix/secrets`（或对接系统 keyring/1Password CLI）；provider-models 与 verify-pipeline 的凭据供给收编同一引用协议 | P1 |
| B4 | **审计日志**：谁触发了什么、谁批准了推送、谁改了配置——全量追加式审计流，Dashboard 可查可导出 | Devin 审计日志 API、Factory 企业控件变更历史、Port audit log | 复用结构化日志单事件治理，新增 audit 流（人因事件为主，agent 事件已有台账） | P1 |

### C. 代码库理解与上下文（P1）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| C1 | **架构理解自动生成**：接入时自动生成仓库结构/模块/依赖 wiki 页，入 Dashboard 项目页；SPEC 实现时作为上下文注入 | Devin DeepWiki（wiki.json 可控）、Factory AutoWiki | 离线任务（dashboard-platform 按需生成类任务已有承载）；产物落 `.fenix/docs/`，纯本地无 LLM 依赖部分（ctags/grep 图谱）+ LLM 摘要两段。**与知识真相源（`spec/knowledge/`）对偶不重叠**：真相源装「规则」（人工治理的行为契约，过期即缺陷），C1 装「结构」（机器重算的客观事实，重算即保鲜）——对标侧同构：DeepWiki↔C1、Devin Knowledge↔真相源。协同点：C1 的符号索引可机械校验真相源能力页代码锚点的存活，把现行人肉锚点体检机械化 | **P1** |
| C2 | **Agent Readiness 评估**：项目接入时体检「对 agent 的友好度」（有无 AGENTS.md/CLAUDE.md、测试基建、verify.yaml 完备度），给分级报告与修复建议 | Factory Agent Readiness（5 级×9 支柱×80% 门槛）+ readiness-fix | fenix-setup 扩展一步体检；分级规则机械化（文件存在性可确定性判定） | **P1** |
| C3 | **项目规范文件统一通道**：AGENTS.md/CLAUDE.md 作为实现车道注入的单源规范，嵌套目录发现 | AGENTS.md 已是全线标准（Devin 16KiB 注入、Factory 8 万字符、Codex /init 生成） | 排查现状：fenix-init 播种何种规范文件；统一为 AGENTS.md 主源 + harness 别名映射 | P1 |
| C4 | **代码库语义索引**：chunk 级检索供实现/审查车道引用（Merkle 增量同步） | Cursor Merkle+embeddings、Greptile | 本地形态可先做 grep/ctags 增量索引（零嵌入成本）；语义索引待 MCP 生态成熟后外挂 | P2 |

### D. 扩展生态与 API（P0 起）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| D1 | **MCP server 面**：把 fenixd 暴露为 MCP server——工具：立项/查 SPEC/查告警/触发审批/读裁决；让任何 harness 或 IDE 都能驱动 fenixd | Port（MCP client+virtual server）、Devin MCP、Codex app-server、Factory mcp.json 四级 scope | 与 A1/A3 共用同一命令层；schema 化工具清单（schemas/ 已有基建） | **P0** |
| D2 | **公开 API 契约**：Dashboard `/api/*` 从实现细节升格为公开契约（版本化 + OpenAPI 文档 + webhook 事件出站） | Devin API v3、Port OpenAPI、Factory Automations API、Amp SDK | 复用报告一 P2-1 的 API 参考章；webhook 与 A4 出站同通道 | **P0** |
| D3 | **插件化扩展点**：车道（审查策略/修复策略/裁决规则）与场景类型以插件注册，第三方可加装 | Devin plugin marketplace、Factory plugins+私有 marketplace、Codex skills/plugins、Kiro Skills/Powers | 先做「车道策略插件」单点（对齐 CodeRabbit `.coderabbit.yaml` 配置化审查）；市场形态远期 | P2 |
| D4 | **Terraform/provider 类声明式管理**：多项目批量接入/配置即代码 | Port Terraform/Pulumi provider、Devin Terraform provider | 远期；依赖 D2 API 稳定 | P2 |

### E. 安全专项车道（P1）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| E1 | **安全审查车道**：code-review-lane 之外挂 security 专项（依赖 CVE 扫描、密钥泄漏、注入面），发现转修复 SPEC 复用既有通道 | Factory Security Review + CVE Remediation、Codex Security（SARIF）、Devin Code Scans | code-fix-lane 的第 N 路激活源=SARIF/扫描器输入；零 LLM 部分可用规则扫描器，归因裁决复用 verdict 体系 | **P1** |
| E2 | **事故响应通道**：被管项目 CI 失败/线上告警 → 自动 triage → 立项修复 SPEC | Factory Incident Response、Devin Oncall、Port AI incident management | 依赖 A3 Automations 通道；PagerDuty/Sentry 类集成在触发层做 adapter | P2 |

### F. 运营与可观测（P1/P2）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| F1 | **Run 时间线回放**：事件流按时间轴回放（含验证步骤与证据），失败可分享固定链接 | Devin Session Insights/Session Tools、测试视频回放 | dashboard SPEC 详情页扩展；事件数据已有（run 记录流）。**与现有 SPEC 详情页时间轴分层不重叠**：现有=编排层视图（`timeline.py` 状态转移轴+`runs.py` run 级耗时/成本记录，回答「进展/花销/为何回退」）；F1=执行层回放（逐工具调用序列+每步耗时+diff 锚点，回答「agent 具体怎么做到的」，多次 attempt 展开任一条）。**采集面已存在**：`dsh_adapter.py:564,593` 已落 `tool_use`/`tool_result` 事件、`<run_id>.dsh-events.jsonl` 原始旁路、`result_gate.py` 有解析先例——F1 是消费面工程（结构化解析+回放 UI+锚点跳转），采集成本≈0，P1 性价比最高之一；下游联动 E1 取证、G3/failure_model 失败模式素材 | P1 |
| F2 | **Metrics 导出**：Prometheus/OpenTelemetry 端点（吞吐、耗时、成本、车道健康） | Factory OpenTelemetry 导出、Devin API v3 metrics | daemon-runtime 暴露 `/metrics`；指标口径对齐 cost-observability 域 | P1 |
| F3 | **质量基线记分卡**：项目级 scorecard（回归通过率、审查台账清零度、告警密度、成本趋势）跨项目对比 | Port scorecards（Bronze..Gold）、Cortex Scorecards/CQL、OpsLevel Rubrics | dashboard 概览页扩展；记分规则 yaml 化（机械化可判定） | P2 |
| F4 | **DORA/效能度量**：交付周期、变更前置时间等标准指标 | Cortex Eng Intelligence、Port DORA guides | 依赖 git 事件与 SPEC 状态映射，机械可算 | P2 |

### G. 知识与组织沉淀（P1/P2）

| # | 需求 | 对标 | 建议形态 | 优先级 |
|---|------|------|---------|--------|
| G1 | **跨项目规范分发**：组织级 steering/knowledge 层——多项目共享的规范包（编码标准、验证红线）版本化下发 | Kiro steering 团队 MDM 分发、Devin Skills in Plugins、Port business context | 用户级 `~/.fenix/` 已有配置合并先例；新增「规范包」目录 + 合并优先级（项目 > 组织） | P1 |
| G2 | **Playbook/prompt 模板库**：常见需求类型的 SPEC 模板与 prompt 预制（bugfix/依赖升级/迁移），fast-track 提速 | Devin playbooks+prompt cheat sheet、Factory Missions、Spec Kit bug-fixing/idea-assessment 扩展 | templates/ 扩展；与 A3 Automations 的「SPEC 模板」同一资产 | P2 |
| G3 | **Agent 记忆**：车道级经验沉淀（该项目测试易抖动点、常用修复模式）跨 run 复用 | Devin Memory/Dreaming、Kiro memory 同步 | 谨慎：fenixd 车道无状态是可靠性设计，记忆只进 knowledge atlas（经复核），不做隐式记忆 | P2 |

### H. 执行形态远期观察（不立项，跟踪）

| # | 观察 | 对标 |
|---|------|------|
| H1 | 云端执行面（云 VM/云沙箱承载 run，本地 daemon 变控制器） | Cursor cloud agent 独立 VM、Devin 环境、Amp Orbs、Factory Droid Computers |
| H2 | 常驻仓库监听 agent（watch 模式：监听 backlog/CI 自动开工） | Kiro Crew、Devin Bots——A3 成熟后是其自然延伸 |
| H3 | 多 agent 并行编排语言（一个 SPEC 拆子任务并行） | Devin Dynamic Workflows（Python 编排）、Factory Workstreams、Kiro waves 并发 |
| H4 | 移动端管理面 | Codex on mobile、Cursor Mobile Remote Control——dashboard 已有移动适配打底 |

## 4. 建议立项顺序（依赖图）

```
P0: B1 权限策略 ─┐
    A1 Git触发 ──┼─→ A2 PR输出 ─→ A3 Automations ─→ E2 事故通道
    D1 MCP  ─────┤                     │
    D2 公开API ──┘                     ├─→ A4 IM / A5 工单
B2 防自批（独立小SPEC，立即可做）        └─→ D3 插件化
P1: C1 架构wiki / C2 Readiness / C3 规范单源 / B3 secrets / B4 审计 / E1 安全车道 / F1 回放 / F2 metrics / G1 规范包
P2: C4 语义索引 / D4 Terraform / F3 记分卡 / F4 DORA / G2 playbook / G3 记忆 / H 组观察
```

第一批建议：**B2（防自批）+ B1（权限策略）+ A1（Git 触发）+ D1（MCP）+ D2（公开 API）**——五个 SPEC 完成后，fenixd 从「会话里的框架」升级为「SDLC 平台的原生节点」，这是与一线对标物对表后差距最集中、收益最直接的一片。

**C 组与 fenix-setup 的关系（2026-12-03 讨论结论）**：C1-C3 的接入时动作（C3 规范播种、C2 首检、C1 首版 wiki）确应挂在 fenix-setup，但落地顺序是「先能力后接线」——① 先立项各能力本体为 `bin/` 可测试脚本 + dashboard 车道（skill 不承载能力，只编排，沿用 `fenix_detect_artifacts.py` 范式）；② dashboard 按需生成车道承接持续面（C1 周期重算与知识真相源锚点体检合并、C2 复检入口）；③ 最后收尾 SPEC 给 fenix-setup 增加「接入体检与上下文准备」编排阶段：同步只做轻的（C3/C2/C1 机械图谱），重的（C1 LLM 摘要、C4 建库）写任务信号异步消费，继承 setup 既有纪律——幂等（已存在不覆盖）、fail-open（不阻塞 daemon 启动）、纯本地探测优先。C4 不进 setup v1（P2，增量同步是后台持续行为，可能走 MCP 外挂）。

## 5. 附录：调研来源

- Factory：docs.factory.com（/automations/overview、/delegations、/harness/connectors、/agent-readiness/overview、/harness/agents-md、/changelog/release-notes、/enterprise、/pricing/organizations）
- Port：docs.port.io（llms.txt、getting-started/agentic-sdlc-pillars、workflows/overview、port-ai/overview、agent-management/overview、context-lake/*、platform-administration/usage-dashboard、api-reference/port-api）；www.port.io/pricing
- Devin：docs.devin.ai（llms.txt、essential-guidelines/sdlc-integration、work-with-devin/deepwiki、onboard-devin/knowledge-onboarding、onboard-devin/environment/blueprints、enterprise/deployment/overview、admin/security、admin/billing/usage、api-reference/overview）
- Codex：learn.chatgpt.com/llms.txt（developers.openai.com WAF 403，经其同站全文索引）；openai.com/codex；github.com/openai/codex；help.openai.com/en/articles/11369540
- Kiro：kiro.dev（/docs/how-kiro-works、/docs/specs/、/docs/hooks/、/docs/steering/、/docs/crew/、/docs/web/autonomous-mode/、/docs/enterprise/、/pricing/、/changelog/）
- Cursor(Grok Build)：cursor.com（/product、/cloud、/mobile、/bugbot、/automate、/enterprise、/sdk、/pricing、blog/joining-spacex、blog/secure-codebase-indexing）；docs.x.ai/build/*
- Copilot coding agent + Spec Kit：docs.github.com/en/copilot；github.github.io/spec-kit；github.com/github/spec-kit
- OpenHands：docs.openhands.dev；Amp：ampcode.com/docs；Jules：jules.google/docs（含 2026-10-29 Turndown 条目）
- Backstage：backstage.io/docs；Cortex：cortex.io + docs.cortex.io；OpsLevel：docs.opslevel.com
- 全景核实：scan-landscape 线 17 家 HTTP 探测 + 搜索佐证（Windsurf docs.windsurf.com、Augment docs.augmentcode.com、Codegen docs.codegen.com、CodeRabbit docs.coderabbit.ai、Greptile greptile.com/docs、Qodo docs.qodo.ai、Claude Code code.claude.com/docs）
