## Deliverables

```yaml
- path: docs/help/README.md
  kind: modify
- path: docs/help/CHANGELOG.md
  kind: modify
- path: docs/help/install.md
  kind: modify
- path: docs/help/llms.txt
  kind: modify
- path: docs/help/getting-started/01-quick-start.md
  kind: modify
- path: docs/help/getting-started/02-concepts.md
  kind: modify
- path: docs/help/getting-started/03-lifecycle.md
  kind: modify
- path: docs/help/getting-started/22-install-quick.md
  kind: new
- path: docs/help/getting-started/23-first-spec-tutorial.md
  kind: new
- path: docs/help/getting-started/24-why-fenix-works-this-way.md
  kind: new
- path: docs/help/getting-started/25-meet-the-agents.md
  kind: new
- path: docs/help/scenarios/30-make-a-small-change.md
  kind: new
- path: docs/help/scenarios/31-build-from-a-conversation.md
  kind: new
- path: docs/help/scenarios/32-turn-a-prototype-into-a-product.md
  kind: new
- path: docs/help/scenarios/33-onboard-an-existing-codebase.md
  kind: new
- path: docs/help/scenarios/34-walk-through-three-routes.md
  kind: new
- path: docs/help/scenarios/35-after-push.md
  kind: new
- path: docs/help/guides/05-verification.md
  kind: modify
- path: docs/help/guides/07-governance-safeguards.md
  kind: modify
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: docs/help/guides/16-prototype-annotation.md
  kind: modify
- path: docs/help/guides/17-safety-privacy.md
  kind: modify
- path: docs/help/guides/20-best-practices.md
  kind: modify
- path: docs/help/guides/21-playgroup-workstation.md
  kind: modify
- path: docs/help/guides/26-cost-and-budgets.md
  kind: new
- path: docs/help/reference/04-cli.md
  kind: modify
- path: docs/help/reference/09-config.md
  kind: modify
- path: docs/help/reference/10-artifacts.md
  kind: modify
- path: docs/help/reference/11-logs.md
  kind: modify
- path: docs/help/reference/14-knowledge-atlas.md
  kind: modify
- path: docs/help/reference/18-api-reference.md
  kind: modify
- path: docs/help/runbooks/12-faq.md
  kind: modify
- path: docs/help/runbooks/13-self-update.md
  kind: modify
- path: docs/help/runbooks/15-dsh-harness-runbook.md
  kind: modify
- path: docs/help/runbooks/19-upgrade-migration.md
  kind: modify
- path: docs/help/runbooks/27-get-help.md
  kind: new
- path: docs/help/diagrams/loop-four-steps.svg
  kind: new
- path: docs/help/diagrams/state-machine.svg
  kind: new
- path: docs/help/diagrams/agent-topology.svg
  kind: new
- path: docs/help/diagrams/full-vs-fast-track.svg
  kind: new
- path: docs/help/diagrams/verify-pipeline.svg
  kind: new
- path: core/dashboard/static/src/pages/help/index.tsx
  kind: modify
- path: core/dashboard/static/src/pages/help/help.css
  kind: modify
- path: core/dashboard/static/src/pages/help/helpDiagram.ts
  kind: new
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/tests/helpDiagramInline.test.mjs
  kind: new
- path: core/dashboard/server.py
  kind: modify
- path: scripts/docs_lint.py
  kind: modify
- path: scripts/gen_llms_txt.py
  kind: modify
- path: tests/test_docs_lint.py
  kind: modify
- path: tests/test_dashboard_help_api.py
  kind: modify
- path: tests/test_help_doc_registry.py
  kind: modify
- path: README.md
  kind: modify
- path: spec/knowledge/domains/docs-help/_domain.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-docs.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-center.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-lint.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-docs-mechanism-coverage.md
  kind: modify
- path: spec/knowledge/domains/docs-help/docs-map.md
  kind: modify
- path: spec/knowledge/domains/docs-help/help-docs-improvement-baseline.md
  kind: modify
- path: spec/knowledge/domains/implementer-lane/declaration-premechanize.md
  kind: modify      # 1.8 承接核对：补入声明 lint 六条确定性规则
- path: spec/knowledge/domains/verify-pipeline/verification-report.md
  kind: modify      # 1.8 承接核对：补入验证报告写回侧 fail-closed
- path: spec/knowledge/domains/verdict-adjudication/verdict-evidence-taxonomy.md
  kind: modify      # 1.8 承接核对：补入强制状态映射
- path: docs/plans/2026-12-16-bmad-docs-gap-analysis.md
  kind: reference   # 对标分析报告，随本 SPEC 立项提交，实现期只读参照
```

## 1. 契约与知识页承接

> 先立规则、先核对承接，再改文档。参照：`spec/changes/rewrite-help-docs-for-users/design.md`（D2 / D3 / D8）、`docs/plans/2026-12-16-bmad-docs-gap-analysis.md`（好坏写法实例）。

- [x] 1.1 更新 `spec/knowledge/domains/docs-help/help-docs.md`：新增「读者身份与写作契约」规则段（help 面向使用 Fenix 开发的用户 / 知识页面向维护者与 agent；用户词汇清单；七类禁止形态；豁免面；首段「读完你能回答什么」；机制两段式），图表纪律改为「五类门面图手写语义 SVG（diagrams/，零颜色字面量，散文 alt）+ 时序图 mermaid」，分组结构扩为五组并登记 12 篇新页与 `diagrams/`，新增示例项目「团队书签墙」约定与 README 选路线条目；溯源段登记本 SPEC
- [x] 1.2 更新 `spec/knowledge/domains/docs-help/help-docs-mechanism-coverage.md`：规则段「每处附权威代码锚点（file:line 形态）」改为「用户视角两段式；源码锚点 / 私有符号 / slug / 实现史归对应能力页，help 链接指向」；「当前覆盖面」各章特征词改为用户面名称（如 `_cancelled_hold`→取消保持）并保留可检索等价描述；溯源登记本 SPEC
- [x] 1.3 更新 `spec/knowledge/domains/docs-help/help-center.md`：分组增「场景（scenarios / Scenarios）」、`img` 对 `diagrams/*.svg` 内联规则（纯函数判定 / DOMParser 白名单净化 / `.fenix-diagram` 词表 / 回退容错）、`HELP_DOC_ORDER` 新动线；代码锚点补 `core/dashboard/static/tests/helpDiagramInline.test.mjs`
- [x] 1.4 更新 `spec/knowledge/domains/docs-help/docs-lint.md`：五项检查扩为六项——第⑥项「可读性与读者身份」五条规则表（R1–R5）、豁免面（R4/R5 豁免 reference/ + install.md + CHANGELOG.md）、零违规基线、每条规则独立判定函数
- [x] 1.5 更新 `spec/knowledge/domains/docs-help/docs-map.md`：登记 12 篇新页与能力面映射（22 / 23 / 24 / 25 / 30–35 / 26 / 27），标注 `diagrams/` 为跨页共享资源
- [x] 1.6 更新 `spec/knowledge/domains/docs-help/help-docs-improvement-baseline.md`：折叠本次落地的缺口（语言表达 / 图表 / 页型三类），保留仍未立项项（团队采用指南、多人协作场景页）作为后续方向
- [x] 1.7 更新 `spec/knowledge/domains/docs-help/_domain.md`：简介句补「读者分层：help 面向用户，知识页面向维护者与 agent」；能力页表更新时间随各页刷新
- [x] 1.8 承接核对：按 `docs-map.md` 逐条核对 03 / 07 / install 将下沉的实现细节（daemon 重启恢复三层回落、`branch` 写入时机、fast-track 恢复续做、repair 待 re-merge、取消保持、冻结终止在跑 run、声明 lint 六规则、产物硬门各检查、洗白不变量、读侧门禁）在 `recovery-continuity` / `spec-lifecycle` / `verify-pipeline` / `verdict-adjudication` / `run-resilience` 等域能力页已载；缺失者补入对应能力页，实际修改的文件在收工前登记进本文件 Deliverables 段（kind: modify）

## 2. 工具：lint 第⑥项、SVG 内联渲染、分组与动线

> 代码面先行，使后续文档改动即时可见、可检。参照 design D4 / D5 / D7、specs/help-center、specs/help-docs-lint。

- [x] 2.1 `scripts/docs_lint.py`：新增第⑥项「可读性与读者身份」——R1 规范语言（词边界 `MUST NOT|MUST|SHALL|SHOULD NOT|SHOULD|REQUIRED`）/ R2 行号锚（`` `:4126` ``、`` `L4126` ``、`x.py:123`）/ R3 内部 SPEC slug（动词前缀 add|remove|restructure|expand|revise|redesign|interrupt|refactor + ≥2 段；`fix-`、`evo-` 不命中）/ R4 私有符号（反引号内 `_` 开头）/ R5 源码模块路径（反引号内 `core/`、`tests/`、`scripts/`）；每条规则独立判定函数（输入行文本 + 豁免标志）；R4/R5 豁免 `reference/`、`install.md`、`CHANGELOG.md`；代码围栏与缩进代码块不扫；输出形态与既有五项一致。同时扩展既有第 1 项链接检查：解析后落在仓库根内且目标存在的 `.md`（指向 `spec/knowledge/` 能力页的仓库相对链接）放行，越出仓库根或目标不存在仍报违规
- [x] 2.2 `tests/test_docs_lint.py`：新增第⑥项 fixture 用例——R1–R5 各一命中用例、reference 豁免用例、用户词汇放行用例（`agents.impl_run_budget`、`spec/changes/<name>/`、`.fenix/STATE.md`、`fix-login-retry`、`evo-stale-code`、`bin/fenix_cli.py`）、围栏内不报用例；并补第 1 项链接检查用例：指向仓库内既有知识页的相对 `.md` 链接放行、越出仓库根的相对 `.md` 链接仍报违规
- [x] 2.3 `core/dashboard/static/src/pages/help/helpDiagram.ts`（新建）：零依赖纯函数 `resolveDiagramSrc(src, docDir)`（落在 `diagrams/` 的 `.svg` → `{ inline: true, name }`，其余 `{ inline: false }`，能被 node:test 以 .ts 后缀直载）。`core/dashboard/static/src/pages/help/index.tsx`：`img` 组件对内联图 fetch 图片端点文本 → `DOMParser('image/svg+xml')` → 白名单净化（剥离 `script` / `foreignObject` / `iframe` / `image` / `a` / `style` 元素、`on*` 属性、非 `#` 开头的 `href` / `xlink:href`）→ 以 `<svg class="fenix-diagram">` 内联渲染；SVG 自带 `aria-label` / `aria-labelledby` 时保留，否则写 `aria-label=alt`；fetch / 解析 / 净化后无 svg 三种失败均回退既有 `<img>`，不抛未捕获异常；其余图片路径行为不变；`a` 组件对解析后不在帮助文档集内的仓库相对 `.md` 链接不触发页内切换（不调 `onNavigate`），按路径文本渲染
- [x] 2.4 `core/dashboard/static/src/pages/help/help.css`：新增 `.fenix-diagram` 词表——`.fd-node` / `.fd-node.hot` / `.fd-chip` / `.fd-chip.ok` / `.fd-chip.warn` / `.fd-band` / `.fd-edge` / `.fd-edge.soft` / `.fd-edge.entry` / `.fd-head` / `.fd-n`（14px）/ `.fd-sub`（12px，colorTextTertiary）/ `.fd-k`（11px 等宽大写字距）；颜色全部 `var(--ant-color-*)`（实读 `theme.ts` 与既有 help.css 用法，取 standalone / embed 两态均存在的变量，缺失取语义等价者并注释来源键）；字体取 `DSH_FONT_FAMILY` 与既有等宽栈；图宽 100%、高自适应、居中块级；零 animation / transition、零十六进制 / rgb 字面量、零阶外字号
- [x] 2.5 `core/dashboard/static/src/locales/zh-CN.ts` 与 `en-US.ts`：新增 `help.index.group.scenarios`（场景 / Scenarios）；`index.tsx` 的 `HELP_GROUPS` 在 getting-started 之后插入 `{ key: 'scenarios', labelId: 'help.index.group.scenarios' }`
- [x] 2.6 新建 `core/dashboard/static/tests/helpDiagramInline.test.mjs`（node:test 零依赖，直载 `../src/pages/help/helpDiagram.ts`）：① `resolveDiagramSrc` 四例——`../diagrams/state-machine.svg`（docDir `getting-started/`）内联且 name 为 `diagrams/state-machine.svg`；`../images/x.svg`、`https://x/y.svg`、`../diagrams/x.png` 均不内联；② 解析 `help.css` 中 `.fenix-diagram` 相关规则，断言 `font-size` 声明集合 ⊆ {11,12,13,14,16,18,28}、颜色声明均为 `var(--…)`、零 `animation` / `transition`
- [x] 2.7 `core/dashboard/server.py`：`HELP_DOC_ORDER` 按 design D7 重排并登记全部 12 篇新页（README → 22 → 01 → 23 → 02 → 03 → 25 → 24 → 30–35 → 05 → 07 → 08 → 16 → 17 → 20 → 26 → 21 → 04 → 09 → 10 → 11 → 14 → 18 → 12 → 13 → 15 → 19 → 27 → install.md → CHANGELOG.md）；保持逐行注释风格。同步更新 `tests/test_help_doc_registry.py` 的 `test_reading_flow_group_order` 分组映射（新增 `scenarios` 组并把 guides/reference/runbooks/附录顺延），否则新清单触发 KeyError
- [x] 2.8 `tests/test_dashboard_help_api.py`：新增用例——测试夹具 docs 目录放 `diagrams/test.svg`，`GET /api/help/image?name=diagrams/test.svg` 返回 200 且 Content-Type 含 `image/svg+xml`；`name=diagrams/../../x.svg` 与 `name=diagrams/x.txt` 返回 400
- [x] 2.9 自检：`node --test core/dashboard/static/tests/helpDiagramInline.test.mjs` 全绿；`python3 -m pytest tests/test_dashboard_help_api.py -q` 全绿；`tests/test_docs_lint.py` 中第⑥项 fixture 用例以 `-k` 单独运行全绿（全库零违规留第 5 阶段收口，此时对旧文档红属预期）

## 3. 结构与图表

> 新页与图。每篇新页必备：元信息头（日期取当日、`适用版本：≥ v<仓库当前 tag>`）、唯一一级标题、首段「读完你能回答什么」；场景页含「结束时应看到」小节；相对链接以文档目录为基。参照 design D4 / D6、specs/help-docs「新增入门与场景页型」表。

- [x] 3.1 新建 `docs/help/diagrams/loop-four-steps.svg`：横向前四步（需求 → 设计 → 实现 → 验证）+ 推送节点；上方四个入口 chip（一句想法 / 一份 SPEC / 一个 worktree / 一份报告）；验证 → 实现的打回环；底部产物带（proposal/design/tasks、分支、验证报告）；`hot` 节点 = `/fenix-approve`；显式坐标、零颜色与字体字面量、根元素 `class="fenix-diagram"` + `role="img"` + `<title>` + `<desc>`，CJK 不裁切
- [x] 3.2 新建 `docs/help/diagrams/state-machine.svg`：11 状态分三带——「自动推进」（drafted → reviewing → ready → implementing → implemented → testing → verified → done）、「等人工」（blocked；done 等审批）、「终态」（pushed）；bug-found → implementing 打回环；带标题用 `.fd-k`
- [x] 3.3 新建 `docs/help/diagrams/agent-topology.svg`：14 类 Agent 四组（执行 implementer / fast-track / verifier；评审 planner-plan / planner-judge / spec-review / code-review / dispute-judge；守护 administrator / arbiter / repair / code-fix；进化 self-review / evolution）；中央 STATE 文件，`.fd-edge.soft` 标「读写 STATE」；`hot` = PM Engine
- [x] 3.4 新建 `docs/help/diagrams/full-vs-fast-track.svg`：两泳道（full：实现 → 验证 → 裁决三次调用；fast-track：一次调用）；每泳道末尾 chip 标「适用 / 不适用」；「失败不回退 full」warn chip
- [x] 3.5 新建 `docs/help/diagrams/verify-pipeline.svg`：规划 / 执行 / 裁决三列，每列标产出（场景清单 / report.json / verdict 四分类）；证据链带（截图 / 断言归因 / 分类）贯穿三列；`hot` = 裁决列
- [x] 3.6 新建 `docs/help/getting-started/22-install-quick.md`：≤ 80 行；Linux 与 Windows 两条路径，每步一条命令；末尾验证门（`/fenix-status` 可用）；dsh 通道 / 服务化 / 代理等超出场景链接 `install.md`
- [x] 3.7 新建 `docs/help/getting-started/23-first-spec-tutorial.md`：教程体，用团队书签墙；前置、编号步骤、每步「输入什么 / 看到什么」；至少一段 agent 对话示例（缩略并声明「你的会话措辞会不同」）；预期产物（`spec/changes/<name>/` 目录与文件）；耗时预期区间；「你的输出会不同」声明；结束时应看到
- [x] 3.8 新建 `docs/help/getting-started/24-why-fenix-works-this-way.md`：八条设计选择各一段「问题是 … 所以 …」——SPEC 为事实源、状态机、独立验证与证据链、预算与熔断、唯一人工推送门、fast-track 失败不回退 full、冻结终止在跑 run、文件即状态
- [x] 3.9 新建 `docs/help/getting-started/25-meet-the-agents.md`：14 类 Agent 按执行 / 评审 / 守护 / 进化四组卡片，每类四要素（读什么 / 产出什么 / 在 Dashboard 哪里看到它 / 卡住了怎么办）；以用户词汇表述
- [x] 3.10 新建 `docs/help/scenarios/30-make-a-small-change.md`：何时不需要 SPEC、何时走 fast-track、示例操作（团队书签墙）、结束时应看到
- [x] 3.11 新建 `docs/help/scenarios/31-build-from-a-conversation.md`：如何把一段讨论变成 `/fenix-new` 输入、澄清阶段会问什么 / 怎么答、结束时应看到
- [x] 3.12 新建 `docs/help/scenarios/32-turn-a-prototype-into-a-product.md`：何时出原型、批注环怎么用、批准后原型如何约束实现、结束时应看到；链接 16
- [x] 3.13 新建 `docs/help/scenarios/33-onboard-an-existing-codebase.md`：`/fenix-setup` 前要准备什么（CLAUDE.md / AGENTS.md 约定、verify.yaml、知识索引）；从零写一份 verify.yaml（web 与 api 各一场景）；第一个 SPEC 怎么选；结束时应看到
- [x] 3.14 新建 `docs/help/scenarios/34-walk-through-three-routes.md`：开篇「路线 | 做什么 | 模式 | 大约耗时」表；三条路线（fast-track 小改 / full 标准闭环 / 存量项目首个 SPEC）各一节，均用团队书签墙，每节含结束时应看到
- [x] 3.15 新建 `docs/help/scenarios/35-after-push.md`：`/fenix-archive` 归档、知识回填（`spec/knowledge/_inbox/`）、复盘看哪些指标、如何从 evo-* 建议立项；结束时应看到
- [x] 3.16 新建 `docs/help/guides/26-cost-and-budgets.md`：一次 SPEC 大概花多少（fast-track 与 full 量级区间，标注「实测口径、随模型变化」）、预算三档告警怎么设、怎么估、烧钱快的止损入口（链接 FAQ）
- [x] 3.17 新建 `docs/help/runbooks/27-get-help.md`：三级——先查（FAQ / 日志篇 / 状态机篇）→ 再问（自查命令与要附的信息：STATE 条目、run jsonl 路径、daemon 日志尾）→ 提 issue（信息清单）；明确反馈渠道

## 4. 重写与轻改

> 对照 `docs/plans/2026-12-16-bmad-docs-gap-analysis.md` §1 的好坏实例；锚点保护按 design D8；下沉细节按 1.8 的核对结果链接到知识页。全部重写与轻改页（4.1–4.11）正文首段均须为 1–3 句「读完你能回答什么」（非结构说明），轻改页在清零违规的同时补写首段。

- [x] 4.1 重写 `docs/help/README.md`：八行「你手上有 / 走哪条路」路由表开篇（第一次接触 / 明显小改 / 清晰小功能 / 模糊想法 / 已有原型 / 存量代码库 / SPEC 卡住或想改 / 想知道花费）；两条阅读路径；「## 目录」五组 + 附录分组表登记除 README 自身外的其余 34 篇（集合 = `HELP_DOC_ORDER` 减 README 自身，docs-claims B1）；团队书签墙示例声明；CHANGELOG 提示；以代码为准声明
- [x] 4.2 重写 `docs/help/getting-started/02-concepts.md` 为枢纽页：闭环四步图（引用 `../diagrams/loop-four-steps.svg`，散文 alt ≥ 40 字）；按模式的选路线表；「你做的决定」（approve / 晋升 manual 档 / 冻结与解冻 / 回炉 / 恢复运行 / 告警处置 / evo 建议接受，每条一句「什么时候你会用到」）；full vs fast-track 图（引用 `full-vs-fast-track.svg`，替换 sequenceDiagram）；Agent 四组概览 + 链接 25；Worktree / Provider 隔离 / 多项目用户段；术语表（每条完整句带例子）；团队书签墙声明；删除 14 行 Agent 表与 `graph TB`
- [x] 4.3 重写 `docs/help/getting-started/03-lifecycle.md`：状态机图引用 `../diagrams/state-machine.svg`（替换 stateDiagram-v2）；每状态一节以「列表页看到它意味着什么 / 你需要做什么 / 框架正在做什么」组织；保留完整合法转移表、冻结与解冻、取消保持态、blocked 两语义表、Hook 段；daemon 重启恢复 / branch 回落链 / fast-track 恢复续做 / repair 待 re-merge / 评审冻结恢复各留一段用户视角 + 链接对应知识页；去 `:4126`、MUST、日志原文、SPEC slug
- [x] 4.4 重写 `docs/help/guides/07-governance-safeguards.md`：两节结构保留；每条规则配「对用户意味着什么」；D1 三键名行与 D2「默认 60 分钟」承诺行逐字保留，哨兵基准地位不变；声明 lint 六规则 / 产物硬门各检查 / 洗白不变量 / 读侧门禁改为「拦什么 / 你会看到什么 / 怎么出去」+ 链接知识页；去 SPEC slug 小节标题、实现史（`已改为…不再持有`、`82 个调用点`、`历史事故`）、行号、日志原文；首段改为「读完你能回答什么」
- [x] 4.5 瘦身 `docs/help/install.md`：快速安装段替换为指向 22 的链接；「目标读者：负责部署的 agent」与「AI 代部署不得询问」类指令改写为运维「部署检查清单」语气（保留同等约束力：哪一步必做、哪一步按 harness 择一）；保留全部阶段验证门与支持矩阵
- [x] 4.6 改写 `docs/help/getting-started/01-quick-start.md` 为「5 分钟概览」：两条命令发生了什么；流程图引用 `../diagrams/loop-four-steps.svg`（替换 flowchart）；依赖清单改为指向 22
- [x] 4.7 中改 `docs/help/guides/05-verification.md`：流水线图引用 `../diagrams/verify-pipeline.svg`（替换流水线 sequenceDiagram）；env 豁免 / fastlane / judge 治理 / 伪失败防线等节去内部符号与实现史，保留用户可感知描述与覆盖面特征词
- [x] 4.8 轻改 `docs/help/guides/08-dashboard.md`：去内部符号 / slug / 行号；页面操作描述与 UI 名称保留
- [x] 4.9 轻改 `docs/help/guides/16-prototype-annotation.md`、`17-safety-privacy.md`、`20-best-practices.md`、`21-playgroup-workstation.md` 至第⑥项零违规
- [x] 4.10 轻改 `docs/help/reference/04-cli.md`、`09-config.md`、`10-artifacts.md`、`11-logs.md`、`14-knowledge-atlas.md`、`18-api-reference.md`：去 MUST / 行号 / slug / 日志原文 / 实现史；保留 C1 `fenix_cli.py` 行、A1–A4 键表与漂移表行、R4/R5 允许的私有符号与源码路径
- [x] 4.11 轻改 `docs/help/runbooks/12-faq.md`、`13-self-update.md`、`15-dsh-harness-runbook.md`、`19-upgrade-migration.md` 至第⑥项零违规（FAQ「现象 / 根因 / 处置」结构保留）
- [x] 4.12 全库 35 篇元信息头统一：日期取修订当日，`适用版本：≥ v<仓库当前 tag>`（`git describe --tags --abbrev=0` 实读），逐篇一致
- [x] 4.13 `docs/help/CHANGELOG.md` 登记一行（新组 scenarios、12 新篇、diagrams/、install 拆分、写作契约与 lint ⑥），最新在上
- [x] 4.14 根 `README.md`：安装入口改指 `docs/help/getting-started/22-install-quick.md`，「完整文档」等既有链接核对有效；营销段落不改

## 5. 收口与自检

> 全部机械门在此收绿；失败就地修文档（不改 lint 规则、不改锚点行结构）。

- [x] 5.1 `scripts/gen_llms_txt.py`：确认 `scenarios/` 进入索引（按目录遍历，必要时补分组处理）；重新生成 `docs/help/llms.txt`；`python3 scripts/gen_llms_txt.py --check` 通过且列出 35 篇
- [x] 5.2 `python3 scripts/docs_lint.py` 六项全绿（第⑥项对全库零违规）
- [x] 5.3 `python3 -m pytest tests/test_docs_lint.py tests/test_docs_claims.py tests/test_help_doc_registry.py tests/test_dashboard_help_api.py -q` 全绿（A1–A4 / B1–B2 / C1 / D1–D2 锚点与注册守卫）
- [x] 5.4 `node --test core/dashboard/static/tests/*.test.mjs` 全绿（含既有 mermaidFontSize 与新 helpDiagramInline）
- [x] 5.5 覆盖面核对：按 `help-docs-mechanism-coverage` 知识页「当前覆盖面」逐章检索用户面特征词（fastlane / 恢复运行 / 瞬断解封 / 质量门禁 / fenix-ignore / 触发受理 / 并行出题 / 取消保持 / run 止损 / stash 冲突三分诊 / 告警降噪 等），每项在所述章节至少一处命中；缺失处补一句用户视角描述
- [x] 5.6 违规形态 grep 清零：`add-freeze-stop-inflight-agents`、`interrupt-recovery-preserve`、`:4126`、`Resume dispatch`、`whitewash_violations`、`已改为经 dashboard data 门面消费` 在 docs/help 零命中；`02-concepts.md` 不含 `graph TB`、`03-lifecycle.md` 不含 `stateDiagram-v2`；五张图在文档中的 alt 均 ≥ 40 字
- [x] 5.7 前端静态构建自检：`cd core/dashboard/static && npm run build` 通过（产物 gitignored，不入交付）

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/rewrite-help-docs-for-users/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码（复核结论：specs/help-center/spec.md:47 明文「该链接按路径文本渲染」，07 文档链接 href 含 `spec/knowledge/domains` 路径，实现却渲染链接标签——确属产品 Bug，场景断言有效）
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码（index.tsx a 组件知识页分支 `<span>{children}</span>` → `<span>{docPart}</span>`，commit 07ae5dae9）
- [x] 修复后重跑验证确认通过（以最小真机探针重跑被修场景替代全量重验：重建 dist 后打开 07 文档，路径文本可见、越界 `<a href>`=0、越界 doc 请求=0，探针 pass，指纹 34c095df75e1 未复现；全量重验由验证链承担）
- 派单失败指纹（受理比对基线）：web-help-knowledge-link-rendered-as-text=34c095df75e1
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
