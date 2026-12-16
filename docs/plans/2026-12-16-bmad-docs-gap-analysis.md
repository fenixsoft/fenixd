# 报告：fenix docs/help 对标 BMAD 文档站的差距分析

> 依据：BMAD 文档站 `https://docs.bmad-method.org/start/how-bmad-works/` 及其源码（`bmad-code-org/BMAD-METHOD` 仓库 `docs/` 与 `docs-site/`，2026-12-16 实抓）+ fenix `docs/help/` 全库 23 篇实读 + `spec/knowledge/domains/docs-help/` 契约页核对。
> 定位：分析报告，不是 SPEC。落地 SPEC：`spec/changes/rewrite-help-docs-for-users/`。与 `2026-12-02-help-docs-improvement-benchmark.md`（IA/守卫/llms 通道层）互补，本报告聚焦该报告未覆盖的三个维度：语言表达、渲染与图表、页型完整度。

## 0. 一句话结论

两边**都是 Markdown 渲染**，差距不在 Markdown 而在三处：**写给谁**（BMAD 写给要做决定的人，fenix 写给维护代码的 agent）、**图怎么来的**（BMAD 是手写语义 SVG + 构建期内联 + CSS token 设计系统，零 Mermaid）、**页型完整度**（BMAD 有场景页 / 走查页 / 为什么页 / 获得帮助页，fenix 一篇都没有）。

## 1. 语言表达：面向「要做决定的人」vs 面向「维护代码的 agent」

### 1.1 量化证据

| 指标 | BMAD `docs/start/` 5 篇 | fenix `docs/help/` 23 篇 |
|---|---|---|
| 反引号标识符密度（每千字） | 2.7（几乎全是 `bmad-build` 这类用户要敲的命令名） | 13.3（其中 1030 个是 `snake_case` / 文件路径等内部符号） |
| 最密的篇 | — | 11-logs 19.2、03-lifecycle 18.7、09-config 17.1、07-governance 15.7 |
| RFC-2119 规范语言（MUST / MUST NOT / SHALL） | 0 | 11 处 |
| 内部 SPEC slug（如 `add-freeze-stop-inflight-agents`） | 0 | 53 处（09-config 28、07-governance 10） |
| 平均句长（中文字符） | — | 03-lifecycle 61.5、07-governance 59.8；超 80 字符句子占 21–23%（对照 FAQ 6%、最佳实践 15%） |

### 1.2 BMAD 的写法（源码 `docs/start/*.md`）

- 开篇就说读者要干什么："Read this page to see how BMad's skills fit together **before you pick one**."
- 概念用「你手里有什么」引出：「Pick a Route」表第一列是 *You have*（"An obvious, low-risk edit (typo, label rename)"），第二列才是 *Route*。
- 主动管理预期："Agent questions and outputs are shortened in these examples, **so your own sessions will phrase things differently**." / "Choose the behavior you want rather than copying the example answer verbatim."
- 把设计选择交还给读者："**If you prefer**, you can ask her to leave later stories thin."
- 专门一节「You Make the Calls」列举哪些事必须由人决定、哪些 skill 会替你查仓库、哪些假设会被标记出来等你审。
- 专门一页「Why BMad Works This Way」：每条设计选择一段理由（为什么 ticket 即 spec、为什么一个 story 一个能力、为什么 built ≠ done）。
- 走查页开头给「Part | The work | Route | Time」表（"About 15 minutes"）和「Terms You'll See」术语表。
- 显式声明贯穿示例："Examples across these docs use one made-up app, the **room booker**"。

### 1.3 fenix 的写法（真实摘录，均为 `docs/help/` 下文件）

- 内部 SPEC 名当小节标题：`guides/07-governance-safeguards.md` 「**冻结即停在跑 agent（add-freeze-stop-inflight-agents）**」
- 用户文档里出现源码行号：`getting-started/03-lifecycle.md` 「`admin_monitor` 的 blocked_stuck 豁免（`:4126` 对 frozen 直接跳过…）」
- 规范语言写进帮助页：`03-lifecycle.md` 「框架 MUST 将停摆显式归入下列两类之一，MUST NOT 产生『两者皆无』的裸 blocked」
- 实现史混入机制说明：`07-governance-safeguards.md` 「`bin/fenix_process.py` 已改为经 dashboard data 门面消费，不再持有自有实现」「（82 个调用点一次性收口）」
- 日志原文进文档：`03-lifecycle.md` 「（日志打 `Resume dispatch ... on preserved branch ...`）」
- 「drafted 是什么」一段 300 字混入 evo- 前缀规则、priority 5、promote_mode/approve_mode、「先提交后注册」事务语义、`accept_failed` 重试
- Agent 表「职责」栏塞文件路径：`02-concepts.md` 「…沉淀为可追踪台账（`.fenix/code-review/items.jsonl`），供项目页『代码审查』分面消费并生成 fix-cr-* 修复 SPEC」
- 帮助文档里写给 AI 的指令：`install.md` 「目标读者：负责部署的 agent / 运维 … AI/agent 代部署**不得询问**『部署深度/档位』」
- 开篇先讲本文档自身的治理结构：`07-governance-safeguards.md` 首段 300 字解释「两节互相引用而不重复：原理与参数分层」

**不是全盘都差**：根 `README.md`「为什么是 Fenixd」（效率墙 / 质量墙 / 两堵墙同源）是人类向写作的范本；`01-quick-start`、`20-best-practices`（「写行为不写实现：「点击 X 后出现 Y」可判定」）达标。规律：**越靠近 getting-started 越好读，越往 lifecycle / governance / config 走，就越变成知识库。**

### 1.4 根因

1. 读者身份没定清：docs-help 域自称「面向人类」，但 `install.md` 自认「目标读者：负责部署的 agent」，又有 llms.txt 通道；一篇文档想同时服务两类读者，结果两类都服务不好。
2. 内容从 `spec/knowledge` 平移进来时没有「翻译」步骤：知识页是给维护者和 agent 看的（门禁 / 熔断 / 锚点 / 回落链 / fail-open），词汇和句式直接流进 help。
3. 机械守卫只管「对不对」，不管「读不读得懂」：docs-lint 查链接 / 锚点 / 图片，docs-claims 查语义一致——这些让文档**准确**，但没有一道门检查**可读性**。
4. 「机制覆盖面契约」要求「每处附权威代码锚点（file:line）」——这条契约本身就是把 help 写成维护者视角的推手。

## 2. 渲染与美观：是 Markdown 渲染；图不是 Mermaid，是手写语义 SVG

### 2.1 渲染栈

BMAD 内容在仓库根 `docs/**/*.md`（YAML frontmatter：`title` / `description` / `sidebar.order`），用 **Astro + Starlight v0.42** 构建成静态站——**构建期预渲染**。fenix 帮助中心是 `react-markdown` 在浏览器里实时解析 `.md`——**运行时客户端渲染**。两者都是 Markdown 源。

### 2.2 图片实现链路（页面源码 `mermaid` 出现 0 次）

```
手写 SVG 源文件                  Markdown 引用                        构建期                         样式
docs-site/src/diagrams/          ![完整散文描述](/diagrams/           rehype-inline-diagrams.js       custom.css
activity-map.svg (2–7 KB)  ───▶  activity-map.svg)              ───▶  把 <img> 替换为 SVG 内容 ───▶ .bmad-diagram { --dg-ink/--dg-accent/… }
（只有类名，无颜色）                                                    （img 是不透明文档，CSS 够不到）      + :root[data-theme=dark] 覆盖
```

四个关键设计：

1. **SVG 不含任何颜色，只有语义类名**：`.node` / `.node.hot` / `.chip` / `.chip.ok` / `.chip.warn` / `.band` / `.panel` / `.edge` / `.edge.soft` / `.edge.entry` / `.head`；文字分四级 `.n`（名称 14px/500）、`.sub`（副标 11.5px muted）、`.k`（等宽 10px 大写字距 0.09em kicker，如 `ANY LEVEL`）、`.slogan`。
2. **内联而非 `<img>`**：插件注释原文 "`<img>` is an opaque document, so page CSS cannot reach inside it. Inlined, the SVG carries no colours of its own — only classes that `custom.css` styles once for every diagram, in both themes."
3. **CSS token 一处定义**：`--dg-surface/line/ink/muted/edge/ground/accent/ok/warn` 从站点级 `--bmad-*` 解析；16 张图共享同一套词表。
4. **无障碍与可读性双轨**：每个 SVG 有 `<title>` + `<desc>` + `role="img"` + `aria-labelledby`；Markdown 的 alt 文本是图的**完整散文版**（屏幕阅读器、LLM、文本搜索都能拿到图的内容）。

GitHub README 用不了页面 CSS，所以另有 `scripts/export-readme-diagrams.mjs` 把 token 解析成字面颜色导出。

### 2.3 为什么比 Mermaid 好看（并排截图见 `.history/bmad-docs-gap/`）

| 维度 | BMAD | fenix（Mermaid 自动布局） |
|---|---|---|
| 布局控制 | 每个坐标手放，留白有意 | dagre 自动排；`02-concepts.md` 架构图靠**不可见边 `~~~`** 把 14 个盒子凑成网格 |
| 文字层级 | 4 级 | 1 级 |
| 颜色 | 一种强调色只用在「该看的地方」 | neutral 主题 = 均匀灰盒 |
| 信息密度 | 4 活动 + 4 入口 + 3 反馈环 + 产物带，632×312 | 14 个盒子 690×806，13 个之间无真实边 |
| 传达的是 | **关系**（next story / blocked or changed / replan） | **清单**（可视化表格，下面紧跟真表格再说一遍） |
| CJK | 不涉及 | 子图标题被裁切「Agent Pool（十四类 Agen」，括号换行错乱 |

Mermaid 是「从节点和边推导布局」，作者放弃了对构图的控制；BMAD 是「画一张图再用类名贴皮」。**真正让 BMAD 显得「设计过」的是排版系统，不是 SVG 本身。**

### 2.4 fenix 迁移约束与方案

- 渲染器 `react-markdown` 无 rehype-raw，Markdown 里直接写 `<svg>` 会被转义。
- `img` 组件覆盖已存在（`index.tsx` 的 `img({ node, src, alt })`），图片端点 `HELP_IMAGE_NAME_RE` 已允许 `diagrams/x.svg`。
- **方案**：`img` 组件对解析后落在 `diagrams/` 的 `.svg` 经图片端点 fetch 文本、`DOMParser` 净化后内联；`help.css` 定义 `.fenix-diagram` 词表，token 映射到页面已暴露的 antd CSS 变量（`--ant-color-text` 等，help.css 已在用）。文档侧仍写标准 `![散文 alt](../diagrams/x.svg)`，不破坏「实时读盘、无构建」。
- **DESIGN.md 约束**：字号只准 11/12/13/14/16/18/28（节点名 14、副标 12、kicker 11）；配色只准取 token；蓝只给链接（强调色用主色黑）；静态渲染红线（无动画）。
- **混合策略**：手写 SVG 只给「门面图」（闭环四步、状态机、Agent 拓扑、full vs fast-track、验证三步）；时序图继续 Mermaid（sequenceDiagram 本身合格，问题出在用它画拓扑）。

## 3. 帮助完整度：应写而未写的页型

对照 BMAD 完整 IA（Start 9 / Scenarios 5 / 四阶段 17 / Agents 7 / Existing Codebases 4 / Customize 6 / Reference 9），fenix 已有的（概念、安装、CLI、配置、FAQ、安全、API、升级、日志、Dashboard）不重复列。

### 3.1 P0 — 没有这些页，新用户走不完第一公里

| 缺口 | BMAD 对标 | fenix 现状 |
|---|---|---|
| 「选路线」页：你手上有 X → 用哪个命令 / 模式 | "Pick a Route" 表，11 行 | README 有两条**阅读**路径，没有**使用**路由表 |
| 「第一个真实 SPEC」教程 | Build Your First Change：15 分钟、真实可运行的 Mars Rover、展示 agent 会问什么 | 01-quick-start 是命令清单，无预期产物、无对话样例、无耗时预期 |
| 场景页（5 篇） | 小改动 / 从对话出发 / 原型转产品 / 团队协作 / 存量代码库 | 0 篇 |
| 端到端走查 | Walk Through Three Routes（带时间估计）/ Walk Through an Existing Codebase | 0 篇 |

### 3.2 P1 — 心智模型缺口

| 缺口 | BMAD 对标 | fenix 现状 |
|---|---|---|
| 「为什么 fenix 这样设计」 | Why BMad Works This Way | 根 README 有营销版；帮助中心没有 |
| 「你做的决定」 | You Make the Calls | 17-safety-privacy 只有 3 行「人工半步」表；freeze / reflow / reset / 告警处置散在 03 / 07 / 08 |
| Agent 深度页 | 6 个 agent 各一页 | 02-concepts 一张 14 行表 |
| SPEC 解剖 | The Ticket Is the Spec | 分散在 04 / 20 / 10 |
| 贯穿示例项目 | room booker，显式声明 | 0 次声明 |

### 3.3 P2 — 团队与运维场景

| 缺口 | fenix 现状（grep 核实） |
|---|---|
| 「如何获得帮助」 | 无 |
| 团队采用指南 | 「团队」全文 1 处且是 API 表 |
| 存量代码库接入 | 5 个文件顺带提到，无入门指南 |
| 「推送之后」 | 「推送之后」全文 1 处且无关 |
| 成本与预算专页 | 14 个文件提到 token / 预算，无「怎么估、怎么设」指南 |
| verify.yaml 编写教程 | 05 是契约参考，无教程 |

### 3.4 已有但仍薄

- 04-cli 覆盖 8/10 skill（`fenix-playgroup`、`fenix-ui-debug` 在 16 / 21 顺带讲）。
- install.md 946 行（21k 字）vs BMAD install 约 200 行。
- 术语表 10 条且偏实现（「BASE_URL 铁律」「困境信号」）；BMAD Key Terms 每条是完整句子带例子。

## 4. 建议优先级（已转化为 SPEC `rewrite-help-docs-for-users`）

1. 先定读者：help 写给「用 Fenix 开发的用户」，`spec/knowledge` 写给「维护者和 agent」；help 里出现内部符号 / SPEC slug / 行号 / MUST / 日志原文一律视为应下沉知识页的信号，进 docs-lint 机械守卫。
2. 用「翻译」而不是「搬运」重写最差的三篇（03 / 07 / install）。
3. 补 P0 四页 + P1 两页 + 场景六篇 + 成本 / 获取帮助，引入贯穿示例项目。
4. 图：5 张门面图改手写语义 SVG，时序图保留 Mermaid，alt 强制散文版进 docs-lint。
