## Context

`docs/help/`（23 篇，react-markdown 运行时渲染于 Dashboard 帮助中心）在 IA、守卫、llms.txt、四新章（12-02 对标报告）补齐后，仍存在三个系统性差距（见 [对标分析报告](../../../docs/plans/2026-12-16-bmad-docs-gap-analysis.md)）：读者身份漂移（名义面向用户、实际写给维护者 / agent）、图表全是 Mermaid 自动布局、缺整类页型。用户裁决两条边界：**help 写给使用 Fenix 进行开发的用户，`spec/knowledge` 写给维护者与 agent**；**现有文件名与编号不改**。

既有硬约束（本设计必须在其内工作）：

- `docs-claims`（`tests/test_docs_claims.py`）以文档为 fixture：A1–A4（09-config 键表与漂移表）、B1–B2（README「## 目录」分组表 ↔ `HELP_DOC_ORDER` 集合与排序兜底）、C1（04-cli bin 表 `fenix_cli.py` 行）、D1–D2（07 冷却期三键名行与「默认 60 分钟」承诺行）。重写不得改写这些锚点行的结构形态。
- `docs-lint` 五项（链接 / 锚点 / 图片 / 哨兵 / 知识页符号）零违规基线；`test_help_doc_registry.py` 递归全集 ↔ `HELP_DOC_ORDER` 双向一致；`gen_llms_txt.py --check`。
- `help-docs-mechanism-coverage` 知识页「当前覆盖面」清单：每项机制须在所述章节可发现（本次保留覆盖、改变视角）。
- DESIGN.md：字号只准 11/12/13/14/16/18/28；配色只准取 token（一般域 antd token，蓝只给链接 / 焦点 / info）；静态渲染红线（禁 animation / transition）；灰字走 colorTextTertiary。
- 渲染器 `react-markdown` 无 rehype-raw（Markdown 内联 `<svg>` 会被转义）；`img` 组件覆盖已存在；图片端点 `HELP_IMAGE_NAME_RE = ^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$` 已放行 `diagrams/x.svg`，MIME 映射含 `image/svg+xml`。
- 后端 `GET /api/help/docs` 的 `group` 取路径首段目录名（非硬编码），新增 `scenarios/` 组零后端改动；前端 `HELP_DOC_GROUPS`（index.tsx:59–67）与 `help.index.group.*` 词条硬编码需补一项。
- 帮助中心「实时读盘、无构建」是框架「文件即状态」哲学的延伸（12-02 报告 §4 明确不换文档平台）——本次不引入构建期处理。

**设计约束以仓库根 DESIGN.md 为准**（一般域 help 页条款 + 通用条款）。本设计无偏离项。

## Goals / Non-Goals

**Goals:**

- help 全库满足「读者身份与写作契约」：零规范语言、零行号锚、零内部 slug、零日志原文、零实现史；每篇以「读完你能回答什么」开篇。
- 读者分层有机械守卫：`docs_lint.py` 第⑥项五条规则 + 零违规基线 + fixture 用例；代码锚点义务迁至知识页并有承接核对。
- 五类门面图改为手写语义 SVG（零颜色字面量、类名词表、散文 alt），在帮助中心内联渲染并随明暗主题变化；时序图保留 Mermaid。
- 补齐 12 篇页型（入门 4 / 场景 6 / 成本 / 获取帮助），引入贯穿示例「团队书签墙」，README 成为选路线入口。
- 四篇重写后 docs-claims 全绿、机制覆盖清单仍可检到、哨兵与注册守卫全绿。

**Non-Goals:**

- 不重命名 / 不重编号既有文件；不迁移文档平台；不做完整 i18n（正文保持中文）；不做 Ask AI / 反馈组件；不写团队采用指南与多人协作场景；不为 14 类 Agent 各写一页；不改 `agents/*.md` 与 skills 提示词。

## Decisions

### D1 保留编号与文件名，新页取全局唯一编号 22–35（用户裁决）

- **为什么**：重命名会撞 docs-claims 锚点（C1 在 04-cli、D1/D2 在 07）、根 README / skills 提示词 / 知识页里的既有链接；`restructure-help-docs-ia` 已做过一次迁移，第二次迁移的收益（整齐）不抵风险。
- **备选**：按组从 01 重排——更整齐但改动面翻倍，被用户否决。
- **编号分配**：22–25 入门（快速安装 / 第一个 SPEC / 为什么 / 认识 Agent），26 成本（guides），27 获取帮助（runbooks），28–29 预留，30–35 场景。编号是 ID 不是顺序；阅读顺序由 `HELP_DOC_ORDER` 承载。

### D2 读者分层契约落在知识页 + lint 第⑥项机械守卫，而非只写写作指南

- **为什么**：12-02 报告的核心教训是「契约纯人工、已被证伪」；本仓哲学「确定性闸门 > Prompt 自觉」。可机械判定的五类形态（R1–R5）进 lint；不可机械判定的（实现史叙事、日志原文的变体）靠重写 + 评审门人工把关。
- **豁免面**：`reference/` 与 `install.md`、`CHANGELOG.md` 对 R4/R5 豁免——它们本就是查阅面（10-artifacts 必须列 STATE 字段、09-config 必须列键名）。R1/R2/R3 无豁免（这三类在任何 help 页都不该出现）。
- **备选**：写作指南 + 人工评审——无机械防线，被否。
- **零违规基线**：lint ⑥ 与重写同批落地；先落规则再改文档会让中间态红灯，因此 tasks 把「lint 实现 + fixture」放在第 2 阶段、「全库零违规」收口放在第 5 阶段，中间态由 SPEC 内自检（不是 CI）过渡。

### D3 代码锚点义务迁至知识页（取代「help 每处附 file:line」）

- **为什么**：`help-docs-mechanism-coverage` 的「每处附权威代码锚点」是 help 写成维护者视角的直接推手；知识页本就有「代码锚点」与「溯源」段，是天然归宿。数值口径纪律不变（仍实读核对、单源呈现）。
- **承接核对**：重写时每删一段实现细节，核对该细节在对应业务域知识页是否已载（知识页是 help 的源头，多数已载）；缺失者补入。映射以 `docs-map.md` 为准（03 → spec-lifecycle；07 → dispatch-scheduling / run-resilience / verify-pipeline / verdict-adjudication / admin-ops）。
- **链接形态与门禁**：help 指向知识页的链接使用仓库相对 Markdown 链接；既有 `docs_lint` 第 1 项链接检查对解析后落在仓库根内且目标存在的 `.md` 放行（越出仓库根或目标不存在仍违规）；帮助中心对解析后不在帮助文档集内的 `.md` 链接不触发页内文档切换（不调 `onNavigate`），按路径文本渲染，避免向文档端点发出越界请求。

### D4 图表：手写语义 SVG + `img` 组件运行时内联 + `.fenix-diagram` 词表

- **为什么不是 Mermaid 主题调优**：Mermaid 从节点和边推导布局，作者放弃构图控制；`02-concepts` 架构图靠不可见边凑网格、子图标题 CJK 裁切，问题出在范式不在主题。
- **为什么不是 `<img src=x.svg>`**：`<img>` 是不透明文档，页面 CSS 够不到图内，无法随明暗主题变化（BMAD 的 rehype 插件注释原文即此理由）。
- **为什么不是构建期处理**（BMAD 用 Astro rehype 插件）：fenix 帮助中心无构建、实时读盘；在 `img` 组件 fetch 文本 + DOMParser 内联是等价物，一天量级。
- **为什么不是 rehype-raw 放行内联 HTML**：会放开整篇文档的原始 HTML 面，XSS 面放大；只在 `diagrams/*.svg` 这一条窄路径上做受控内联 + 净化。
- **词表**（与 BMAD 的 `.bmad-diagram` 同构、改名以示归属）：`.fd-node` / `.fd-node.hot` / `.fd-chip` / `.fd-chip.ok` / `.fd-chip.warn` / `.fd-band` / `.fd-edge` / `.fd-edge.soft` / `.fd-edge.entry` / `.fd-head` / `.fd-n` / `.fd-sub` / `.fd-k`。颜色全部经 `var(--ant-color-*)`（help.css 已在用 `--ant-color-text` 等，说明 antd cssVar 已暴露；实现时以 theme.ts 实读为准），字号 14 / 12 / 11 落宪法阶，字体取 `DSH_FONT_FAMILY` 与既有等宽栈。强调色用主色黑（宪法：蓝只给链接）。
- **五张图的内容规格**：
  - `loop-four-steps.svg`：横向四步「需求 → 设计 → 实现 → 验证」+ 推送节点；上方四个入口 chip（一句想法 / 一份 SPEC / 一个 worktree / 一份报告）；验证到实现的打回环；底部产物带（proposal/design/tasks、分支、报告）；`hot` 节点 = `/fenix-approve`（唯一人工门）。
  - `state-machine.svg`：11 状态分三带——「自动推进区」（drafted → reviewing → ready → implementing → implemented → testing → verified → done）、「等人工区」（blocked、done 等审批）、「终态」（pushed）；打回环（bug-found → implementing）；band 标题用 `.fd-k`。
  - `agent-topology.svg`：四组（执行：implementer / fast-track / verifier；评审：planner-plan / planner-judge / spec-review / code-review / dispute-judge；守护：administrator / arbiter / repair / code-fix；进化：self-review / evolution）；STATE 文件在中央，用 `.fd-edge.soft` 标「读写 STATE」；PM Engine 为 `hot`。
  - `full-vs-fast-track.svg`：两条泳道（full：实现 → 验证 → 裁决三次调用；fast-track：一次调用）；每泳道末尾 chip 标「适用：…」「不适用：…」；右侧「失败不回退」提示 chip warn。
  - `verify-pipeline.svg`：规划 → 执行 → 裁决三列，每列「产出什么」（场景清单 / report.json / verdict 四分类）；证据链带（截图 / 断言归因 / 分类）贯穿三列；`hot` = 裁决列（门禁）。
- **alt 散文**：每张图在 Markdown 中的 alt 写成完整散文（BMAD 做法），同时服务屏幕阅读器、LLM 直读（llms.txt 通道的未来消费者）与文本搜索。
- **备选**：Excalidraw 起稿导出 SVG——导出物带字面颜色与字体，不满足「零字面量」，只在起草阶段可选。

### D5 SVG 净化白名单而非黑名单透传

- 内联前经 `DOMParser('image/svg+xml')` 解析，仅移植 `<svg>` 子树；剥离 `<script>` / `<foreignObject>` / `<iframe>` / `<image>` / `<a>` / `<style>`、`on*` 属性、非 `#` 开头的 `href`。保留 `url(#id)` marker 引用。文档源是仓库自身，净化是纵深防御（对齐 mermaid `securityLevel: 'strict'` 的既定理由：文档内容引入外部内容时不放大 XSS 面）。

### D6 贯穿示例「团队书签墙」

- 一个内网页：提交链接 + 标题 + 标签、按标签筛选、重复链接拒绝。同时有 UI（web 场景）与 HTTP 接口（api 场景），规模恰为一个 fast-track SPEC，能演示 `/fenix-new` 澄清阶段会问什么、verify.yaml 两类场景、Dashboard 上看到什么。避开 BMAD 的 room booker。
- 每篇含对话示例的页面声明「agent 提问与输出经过缩略，你的会话措辞会不同」。

### D7 HELP_DOC_ORDER 阅读动线（承载顺序，编号不动）

README → 22 安装 → 01 五分钟概览 → 23 第一个 SPEC → 02 如何工作 → 03 生命周期 → 25 认识 Agent → 24 为什么 → 场景 30–35 → 指南 → 参考 → 运维手册（含 27 获取帮助）→ install → CHANGELOG。「先装、再跑一次、再看原理、再看为什么」。

### D8 重写时的锚点保护清单（实现者逐条核对）

- 07-governance：`cooldown_window_seconds`（缺省 1800s）/ `cooldown_threshold`（缺省 3）/ `cooldown_duration_seconds`（缺省 600s）键名行；`admin.escalation_cooldown_minutes`「默认 60 分钟」承诺行；哨兵基准文件地位。
- 09-config：agents 键表「代码缺省 N（模板 M）」单元格行（impl_run_budget / max_turns / daily_run_limit）；漂移表 shutdown_drain_seconds 行。
- 04-cli：bin/ 辅助脚本表 `fenix_cli.py` 行。
- README：「## 目录」二级标题 + 分组表登记全部路径（集合 = HELP_DOC_ORDER 减 README 自身）。
- 锚点行可改措辞但**不可改结构形态**（表格行 / 键名完整单元格 / 标题文本）。

### D9 既有 spec 卫生修补

`revise-help-page-layout` 对「帮助页布局与渲染」的 MODIFIED 丢失了分组列表与 mermaid 条款；本次 MODIFIED 以合并后的完整文本重写该要求（restructure 版 + revise 版 + 场景组），避免归档合并后条款缺失。

### D10 元信息头与 llms.txt

新页与重写页的元信息头：日期取修订当日，版本取实现时仓库发布 tag（`git describe --tags --abbrev=0`，当前 v0.2.31），全库逐篇一致。`gen_llms_txt.py` 按目录遍历，实现时确认 `scenarios/` 进入索引并再生成。

## Risks / Trade-offs

- [实现体量大（35 篇文档 + 5 张 SVG + 代码与测试）→ 单轮 run 预算耗尽] → tasks 按五阶段分组、每阶段边界可交付；实现者按 tasks.md 勾选进度，WIP 检查点与 worktree 继承接续；第 1–2 阶段（契约 + 工具）与第 3–5 阶段（内容）之间无硬依赖顺序，可交错。
- [重写撞 docs-claims 锚点 → 测试红] → D8 保护清单写入 tasks；实现收尾自检运行 `tests/test_docs_claims.py`；锚点行只改措辞不改结构。
- [下沉细节在知识页无承接 → 知识丢失] → D3 承接核对任务先行（第 1 阶段），映射以 docs-map 为准。
- [SVG 在深色主题不可读] → 颜色全走 `--ant-color-*`；验证链浏览器冒烟含主题切换场景。
- [`--ant-color-*` 变量在 embed / standalone 两态下命名不一致] → 实现时实读 theme.ts 与 help.css 既有用法，取两态均存在的变量；缺失则取语义等价者并在 help.css 注明来源键。
- [CJK 文本在 SVG 中被裁切] → 坐标手放 + text-anchor；验证链对五张图截图核对。
- [站内搜索索引从 23 篇增至 35 篇] → 约 300 KB，仍在既有内存倒排设计容量内；超 50 篇再立项后端化（既有知识页已登记该边界）。
- [lint R3 误伤合法 SPEC 名] → 动词前缀白名单排除 `fix-` / `evo-`；fixture 用例锁定 `fix-login-retry` / `evo-stale-code` 放行。
- [主树 16 个 `agents/*.md` 未提交改动在派发时被 autostash] → 本 SPEC 不触碰这些文件，合回无冲突面；若 merge-back 仍熔断，按 07 篇 merge 熔断处置。
- [实现者把「用户视角」理解成「删细节」导致机制覆盖丢失] → spec 要求「覆盖面特征词仍可检到」+「具体违规形态清零」双场景；评审门核对覆盖清单。

## Migration Plan

- 全部改动随 SPEC 分支一次合入；无数据迁移、无配置键变化、无 API 变更（图片端点已支持 .svg）。
- 回滚：revert 合并提交即可；lint 第⑥项随代码一起回退，文档与守卫同进同退。
- 合入后无需重启 daemon（帮助文档实时读盘）；前端改动（index.tsx / help.css / 词条）需重建 dashboard 静态产物（既有 self-update 链路）。

## Open Questions

- 团队采用指南与多人协作场景页是否立项为后续 SPEC（本次非目标）——待用户定。
- 是否为 `docs/help/diagrams/` 的 SVG 增加一道「零颜色字面量」的 lint 检查（当前由 spec 场景 + 评审核对；若后续图数量增长可进 docs_lint 第⑦项）。
