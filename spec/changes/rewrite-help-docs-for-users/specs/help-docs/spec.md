# Spec Delta: help-docs

## REMOVED Requirements

### Requirement: 图表一律使用 mermaid
**Reason**: Mermaid 自动布局无法承载排版层级与构图控制——`02-concepts.md` 架构图靠不可见边把 14 个盒子凑成网格、子图标题 CJK 裁切、690×806 的「可视化表格」传达零关系；该纪律把五类门面图锁死在 Mermaid 上，是文档「一眼看出是 AI 写的」的直接成因之一。
**Migration**: 架构 / 流程 / 状态 / 拓扑 / 流水线五类门面图改为手写语义 SVG（`docs/help/diagrams/`），文档以标准图片语法 + 散文 alt 引用；时序图继续使用 mermaid 围栏。见本篇 ADDED「示意图承载形态与设计系统」。

## MODIFIED Requirements

### Requirement: 帮助文档集分组结构
`docs/help/` SHALL 按读者任务分五组组织，组目录名固定为 `getting-started/`、`scenarios/`、`guides/`、`reference/`、`runbooks/`，归置映射 MUST 与下表一致：

| 组 | 文档 |
|----|------|
| getting-started/ | 01-quick-start.md、02-concepts.md、03-lifecycle.md、22-install-quick.md、23-first-spec-tutorial.md、24-why-fenix-works-this-way.md、25-meet-the-agents.md |
| scenarios/ | 30-make-a-small-change.md、31-build-from-a-conversation.md、32-turn-a-prototype-into-a-product.md、33-onboard-an-existing-codebase.md、34-walk-through-three-routes.md、35-after-push.md |
| guides/ | 05-verification.md、07-governance-safeguards.md、08-dashboard.md、16-prototype-annotation.md、17-safety-privacy.md、20-best-practices.md、21-playgroup-workstation.md、26-cost-and-budgets.md |
| reference/ | 04-cli.md、09-config.md、10-artifacts.md、11-logs.md、14-knowledge-atlas.md、18-api-reference.md |
| runbooks/ | 12-faq.md、13-self-update.md、15-dsh-harness-runbook.md、19-upgrade-migration.md、27-get-help.md |

根级 SHALL 保留 `README.md`（选路线入口与目录索引）、`install.md`（完整部署手册附录）、`CHANGELOG.md`（变更记录附录）与 `llms.txt`（agent 可读索引，生成器产出，不入目录表）；`docs/help/images/` 静态截图目录与 `docs/help/diagrams/` 手写语义 SVG 目录均在根级。既有两位编号文件名 SHALL 保留不改（编号为全局唯一 ID，跨组不连续属正常）；本次新增页 SHALL 使用全局唯一编号 22–35，MUST NOT 复用既有编号（28、29 预留）。全部既有文件 MUST NOT 重命名或迁移。

#### Scenario: 分组迁移齐备
- **WHEN** 递归列举 docs/help/ 下全部 .md 文件
- **THEN** 共 35 篇：32 篇编号正文全部位于五组目录内且归置与上表一致，根级仅 README.md、install.md、CHANGELOG.md 三篇；diagrams/ 含且仅含 5 张 .svg；images/ 不含 .md；01–21 既有文件路径与变更前逐一相同

#### Scenario: 交叉链接与锚点全量有效
- **WHEN** 抽取全部文档（含 README、install.md 与 CHANGELOG）中的相对链接与 #锚点引用
- **THEN** 链接目标以当前文档所在目录为基解析后均存在、锚点标题真实存在（`scripts/docs_lint.py` 零违规）

#### Scenario: README 分组导览
- **WHEN** 阅读 docs/help/README.md
- **THEN** 目录表按五组+附录呈现（组题：入门/场景/指南/参考/运维手册/附录），保留「新用户入门」与「运维排查」两条 persona 阅读路径，附录区列出 install.md 与 CHANGELOG.md，目录表登记的路径集合与 `HELP_DOC_ORDER` 双向一致

## ADDED Requirements

### Requirement: 读者身份与写作契约

`docs/help/` SHALL 写给**使用 Fenix 框架进行开发的用户**（提需求、看进度、做审批、排故障的人）；`spec/knowledge/` 写给**框架维护者与 agent**。两者分工：help 回答「我看到什么、该做什么、为什么这样设计」，知识页承载「实现在哪、怎么校验、何时引入」。

help 正文（代码围栏之外）MUST NOT 出现下列维护者视角形态，出现即视为该内容应下沉知识页的信号：

1. **RFC-2119 规范语言**：`MUST` / `MUST NOT` / `SHALL` / `SHOULD` / `SHOULD NOT` / `REQUIRED`（中文「必须 / 不得 / 应当」不在此列）；
2. **源码行号锚**：`` `:4126` ``、`` `L4126` ``、`path.py:123`、`(path.py:123)`；
3. **内部 SPEC slug**：以 `add` / `remove` / `restructure` / `expand` / `revise` / `redesign` / `interrupt` / `refactor` 开头、含两段以上连字符的 kebab 名（如 `add-freeze-stop-inflight-agents`）；SPEC 名前缀 `evo-`、`fix-<name>`、`fix-cr-*` 是用户在列表页看到的名字，不在此列；
4. **私有符号**：反引号内以 `_` 开头的标识符（如 `_recovery_resume`）；
5. **源码模块路径**：反引号内以 `core/`、`tests/`、`scripts/` 开头的路径；
6. **日志原文引用**：「日志打 `…`」「日志 `…`」形态的运行时日志片段；
7. **实现史叙事**：「已改为 … 不再持有」「历史事故」「N 个调用点收口」「某日修了什么」——历史归知识页「溯源」段与 `spec/archive/`。

**用户词汇不在此列**（允许且应当出现）：`/fenix-*` 命令与 CLI 子命令、配置键（`agents.impl_run_budget`）、用户可打开的仓库路径（`.fenix/STATE.md`、`spec/changes/<name>/`、`verify.yaml`、`spec/knowledge/domains/...`）、状态名（`blocked`、`verified`）、Agent 类型名（implementer）、Dashboard 界面名称、环境变量名。

**豁免面**：`reference/` 目录下全部文档与根级 `install.md`、`CHANGELOG.md` 对第 4、5 类豁免（它们本就是查阅面）；第 1、2、3、6 类无豁免。

**写作形态**：每篇正文首段 SHALL 以一到三句说明「读完这篇你能回答什么问题」；机制描述 SHALL 先写「用户看到什么 / 该做什么」再写机制要点（要点不含源码符号）；给读者的选择 SHALL 用「你可以 …」「如果你更愿意 …」句式而非命令式。被下沉的细节 MUST 在对应业务域知识页有承接（既有能力页已载者核对确认，缺失者补入），help 文档以链接指向该能力页。

#### Scenario: 规范语言零出现
- **WHEN** 对 docs/help 全部 .md 在代码围栏外检索 `MUST` / `SHALL` / `SHOULD` / `REQUIRED` 词边界
- **THEN** 零命中

#### Scenario: 行号锚与内部 slug 零出现
- **WHEN** 对 docs/help 全部 .md 检索 `` `:4126` `` 形态行号锚与 `add-freeze-stop-inflight-agents`、`interrupt-recovery-preserve` 等动词前缀 SPEC slug
- **THEN** 零命中；且 `spec/knowledge/domains/` 下对应能力页可检索到同名 slug（历史有归属）

#### Scenario: 用户词汇不受影响
- **WHEN** 检索 `agents.impl_run_budget`、`spec/changes/<name>/`、`blocked`、`fix-login-retry`、`evo-`
- **THEN** 这些词在 help 文档中的既有出现不被视为违规（lint 第⑥项对样例文件放行）

#### Scenario: 每篇有读者问题开篇
- **WHEN** 打开任一篇正文（含新增 12 篇）
- **THEN** 元信息行之后、第一个二级标题之前的首段是一到三句的「读完你能回答什么」，不是机制细节或本文档结构说明

### Requirement: 示意图承载形态与设计系统

架构、流程、状态、拓扑、流水线五类门面示意图 SHALL 以**手写语义 SVG** 承载于 `docs/help/diagrams/`，文档中以标准 Markdown 图片语法引用：`![<图的完整散文版>](../diagrams/<name>.svg)`（相对路径以当前文档所在目录为基）。时序图（交互序列、消息往返）SHALL 继续使用 mermaid 围栏；ASCII 字符画 MUST NOT 使用。

SVG 文件 MUST 满足：

- **零颜色字面量、零字体字面量**：不含 `#rrggbb` / `rgb()` / `font-family`，只含语义类名 `.fd-node`、`.fd-node.hot`、`.fd-chip`、`.fd-chip.ok`、`.fd-chip.warn`、`.fd-band`、`.fd-edge`、`.fd-edge.soft`、`.fd-edge.entry`、`.fd-head`、`.fd-n`、`.fd-sub`、`.fd-k`；根元素带 `class="fenix-diagram"`、`role="img"`、`aria-labelledby`，含 `<title>` 与 `<desc>`；
- **坐标手放**：每个元素带显式 x/y/width/height，MUST NOT 依赖自动布局；
- **构图传达关系**：图 MUST 表达流向 / 反馈 / 分组（而非节点清单）；CJK 文本 MUST 完整不被裁切（text-anchor 与节点宽度手算留足）。

五张必备图与落点：`loop-four-steps.svg`（闭环四步与打回环 → 02-concepts、01-quick-start）、`state-machine.svg`（11 状态按「自动推进区 / 等人工区」分带 → 03-lifecycle）、`agent-topology.svg`（Agent 按执行 / 评审 / 守护 / 进化四组分组，标出谁读 STATE、谁写 STATE → 02-concepts、25-meet-the-agents）、`full-vs-fast-track.svg`（两条泳道对比 → 02-concepts）、`verify-pipeline.svg`（规划 → 执行 → 裁决三步与证据链 → 05-verification）。

alt 文本 MUST 是图的**完整散文版**（不少于 40 字，覆盖全部节点与流向），使屏幕阅读器、LLM 与文本搜索不依赖视觉即可获得图的内容。

#### Scenario: 五张必备 SVG 在场且无颜色字面量
- **WHEN** 列举 `docs/help/diagrams/*.svg` 并检查内容
- **THEN** 恰为上述 5 个文件名；每个文件不含 `#` 十六进制颜色、`rgb(`、`font-family`；根元素含 `class="fenix-diagram"`、`role="img"`、`<title>`、`<desc>`

#### Scenario: alt 散文完整
- **WHEN** 抽取五张图在文档中的 `![…](…)` 引用
- **THEN** alt 文本均不少于 40 字且提及图中全部一级节点名

#### Scenario: 时序图保留 mermaid
- **WHEN** 检索 docs/help 全部 ```mermaid 围栏
- **THEN** 剩余 mermaid 块均为 `sequenceDiagram` 或交互流程类（16-prototype-annotation、21-playgroup-workstation 等），`02-concepts.md` 的 `graph TB` 与 `03-lifecycle.md` 的 `stateDiagram-v2` 已被 SVG 引用取代

### Requirement: 贯穿示例项目约定

全部入门、场景与走查页 SHALL 使用同一虚构示例应用**「团队书签墙」**：一个内网页，成员提交链接 + 标题 + 标签，列表按标签筛选，重复链接被拒绝；同时具备页面（可演示 web 验证场景）与 HTTP 接口（可演示 api 验证场景），规模恰为一个 fast-track SPEC。`README.md` 与 `02-concepts.md` SHALL 显式声明「本文档集的示例贯穿使用团队书签墙这个虚构应用」；每篇含 agent 对话示例的页面 SHALL 说明「agent 的提问与输出经过缩略，你的会话措辞会不同」。

#### Scenario: 示例声明在场
- **WHEN** 检索 README.md 与 02-concepts.md
- **THEN** 两篇均含「团队书签墙」及「虚构」声明

#### Scenario: 场景页引用同一应用
- **WHEN** 检索 `scenarios/` 全部 6 篇与 23-first-spec-tutorial.md
- **THEN** 每篇至少一处使用团队书签墙的具体需求（如「为书签墙加一个按标签筛选」），不出现第二个贯穿示例应用

### Requirement: README 作为选路线入口

`README.md` SHALL 以「你手上有 → 走哪条路」路由表开篇，至少覆盖八类输入：第一次接触 Fenix、一个明显的小改动、一个清晰的小功能、一句还模糊的想法、已有原型、一个存量代码库、SPEC 卡住 / 想改运行中的 SPEC、想知道要花多少；每行给出命令或模式（`/fenix-new`、`--fast-track`、`/fenix-prototype`、`/fenix-setup`、`/fenix-process`、成本与预算篇）与去向页链接。其后为阅读路径与分组目录。目录 MUST 继续以「## 目录」二级标题下的分组表登记除 README 自身外的全部文档（docs-claims B1 既有口径，集合 = `HELP_DOC_ORDER` 减 `README.md`）。

#### Scenario: 路由表覆盖八类输入
- **WHEN** 阅读 README.md 开篇
- **THEN** 路由表至少 8 行，每行两列「你手上有 / 走哪条路」，去向链接全部可达

#### Scenario: 目录集合与阅读动线一致
- **WHEN** 运行 `tests/test_docs_claims.py` 与 `tests/test_help_doc_registry.py`
- **THEN** B1（README 目录集合 ↔ HELP_DOC_ORDER）、B2（排序兜底）与注册守卫全部通过

### Requirement: 新增入门与场景页型

新增 12 篇，每篇 MUST 有元信息头、唯一一级标题、「读完你能回答什么」开篇段，并满足各自必备要素：

| 文件 | 定位 | 必备要素 |
|---|---|---|
| getting-started/22-install-quick.md | 5 分钟快速安装 | ≤ 80 行；Linux 与 Windows 两条路径；每步一条命令；末尾验证门（`/fenix-status` 可用）；超出快速安装的场景（dsh 通道、服务化、代理）链接 install.md |
| getting-started/23-first-spec-tutorial.md | 第一个真实 SPEC（教程体） | 用团队书签墙；前置、步骤编号、每步「输入什么 / 看到什么」、至少一段 agent 对话示例（缩略并声明）、预期产物（目录与文件）、耗时预期区间、「你的输出会不同」声明、结束时应看到什么 |
| getting-started/24-why-fenix-works-this-way.md | 为什么这样设计 | 每条设计选择一段理由：SPEC 为事实源、状态机、独立验证与证据链、预算与熔断、唯一人工推送门、fast-track 失败不回退 full、冻结会终止在跑 run、文件即状态；每段以「问题是 … 所以 …」组织 |
| getting-started/25-meet-the-agents.md | 认识 14 类 Agent | 按执行 / 评审 / 守护 / 进化四组卡片；每类四要素：读什么、产出什么、在 Dashboard 哪里看到它、卡住了怎么办 |
| scenarios/30-make-a-small-change.md | 小改动 | 何时不需要 SPEC、何时走 fast-track、示例操作与结束状态 |
| scenarios/31-build-from-a-conversation.md | 从对话出发 | 如何把一段讨论变成 `/fenix-new` 的输入、澄清阶段答什么、结束状态 |
| scenarios/32-turn-a-prototype-into-a-product.md | 原型转产品 | 何时出原型、批注环怎么用、批准后原型如何约束实现、结束状态；链接 16 |
| scenarios/33-onboard-an-existing-codebase.md | 存量代码库接入 | `/fenix-setup` 前要准备什么（CLAUDE.md/AGENTS.md 约定、verify.yaml、知识索引）；**从零写一份 verify.yaml**（web 与 api 各一场景）；第一个 SPEC 怎么选；结束状态 |
| scenarios/34-walk-through-three-routes.md | 三条路线走查 | 开篇「路线 | 做什么 | 模式 | 大约耗时」表；三条路线（fast-track 小改 / full 标准闭环 / 存量项目首个 SPEC）各一节，均用团队书签墙；每节结束时应看到什么 |
| scenarios/35-after-push.md | 推送之后 | `/fenix-archive` 归档、知识回填（`_inbox`）、复盘看哪些指标、如何从 evo-* 建议立项 |
| guides/26-cost-and-budgets.md | 成本与预算 | 一次 SPEC 大概花多少（fast-track 与 full 的量级区间，标注「实测口径、随模型变化」）、预算三档告警怎么设、怎么估、烧钱快的止损入口（链接 FAQ） |
| runbooks/27-get-help.md | 获取帮助 | 三级：先查（FAQ / 日志篇 / 状态机篇）→ 再问（Dashboard/CLI 自查命令与要附的信息：STATE 条目、run jsonl 路径、daemon 日志尾）→ 提 issue（模板清单）；明确反馈渠道 |

#### Scenario: 12 篇在场且注册
- **WHEN** 列举新增 12 个路径并运行 `tests/test_help_doc_registry.py` 与 `scripts/gen_llms_txt.py --check`
- **THEN** 12 篇全部存在、全部登记于 HELP_DOC_ORDER、llms.txt 已再生成且 `--check` 通过

#### Scenario: 场景页含结束状态
- **WHEN** 检索 `scenarios/` 全部 6 篇
- **THEN** 每篇含「结束时应看到」小节（标题文字可变，但含该短语）

#### Scenario: 快速安装篇篇幅与验证门
- **WHEN** 统计 getting-started/22-install-quick.md 行数并检查末尾
- **THEN** 不超过 80 行；含可用 `/fenix-status` 验证的验证门；install.md 的快速路径段被替换为指向本篇的链接

### Requirement: 既有文档用户视角重写

`README.md`、`02-concepts.md`、`03-lifecycle.md`、`07-governance-safeguards.md`、`install.md` SHALL 按「读者身份与写作契约」重写；其余 17 篇 SHALL 轻改至 lint 第⑥项零违规（`CHANGELOG.md` 另按 4.13 登记变更）。重写 MUST 保留全部用户可感知机制与数值口径——docs-claims 锚点行（09-config A1–A4、07 D1–D2、04 C1、README B1–B2）、哨兵基准文件、`help-docs-mechanism-coverage` 知识页「当前覆盖面」清单的每项机制仍可在所述章节用特征词检到。具体：

- `02-concepts.md` 成为「Fenix 如何工作」枢纽页：闭环四步图、选路线表（与 README 互补：按模式而非按输入）、**「你做的决定」**（approve、晋升 manual 档、冻结 / 解冻、回炉、恢复运行、告警处置、evo 建议接受——每条一句「什么时候你会用到」）、示例项目声明、术语表（每条完整句带例子）；14 行 Agent 表迁出至 25-meet-the-agents，02 保留四组概览 + 链接；架构图与 full/fast-track 图换 SVG。
- `03-lifecycle.md`：状态机图换 SVG；每个状态一节以「你在列表页看到它意味着什么 / 你需要做什么 / 框架正在做什么」组织；daemon 重启恢复、`branch` 锚点回落链、fast-track 恢复续做、repair 待 re-merge 等实现细节下沉 spec-lifecycle 知识页，03 保留「重启后会怎样」用户段 + 链接。
- `07-governance-safeguards.md`：两节结构保留；每条规则仍配「对用户意味着什么」；声明 lint 六条规则、产物硬门各函数名、`whitewash_violations` 等函数级叙述下沉 run-resilience / verify-pipeline / verdict-adjudication 知识页，07 保留「门禁拦什么、你会看到什么、怎么出去」；D1/D2 锚点行与「默认 60 分钟」承诺行逐字保留。
- `install.md`：快速安装段迁出至 22；「目标读者：负责部署的 agent」与「AI 代部署不得询问」类指令改写为面向运维人员的「部署检查清单」语气；保留全部阶段验证门。
- 其余 16 篇：去规范语言、行号、slug、日志原文、实现史；`05-verification.md` 流水线图换 SVG 引用。

#### Scenario: 四篇重写后 docs-claims 全绿
- **WHEN** 运行 `tests/test_docs_claims.py`
- **THEN** A1–A4、B1–B2、C1、D1–D2 全部通过（锚点行形态未被改写）

#### Scenario: 机制覆盖清单仍可发现
- **WHEN** 按 `help-docs-mechanism-coverage` 知识页「当前覆盖面」逐章特征词（fastlane、恢复运行、transient_unseal、quality-gates、fenix-ignore、code_review_ack_pending、parallel_plan、`_cancelled_hold`→「取消保持」等）在所述章节检索
- **THEN** 每项至少一个特征词命中；下沉的实现细节在对应业务域知识页可检索到

#### Scenario: 具体违规形态清零
- **WHEN** 在 docs/help 全目录检索 `add-freeze-stop-inflight-agents`、`interrupt-recovery-preserve`、`:4126`、`Resume dispatch`、`whitewash_violations`、`已改为经 dashboard data 门面消费`
- **THEN** 全部零命中（reference/ 目录亦不例外——这些形态属第 1/2/3/6 类无豁免项或实现史）

#### Scenario: Agent 表迁出
- **WHEN** 检查 02-concepts.md 与 25-meet-the-agents.md
- **THEN** 02 不再含 14 行 Agent 表，含四组概览与指向 25 的链接；25 含 14 类 Agent 的四要素卡片

#### Scenario: lint 第⑥项零违规
- **WHEN** 运行 `python3 scripts/docs_lint.py`
- **THEN** 退出码 0，第⑥项（可读性与读者身份）对全库零违规
