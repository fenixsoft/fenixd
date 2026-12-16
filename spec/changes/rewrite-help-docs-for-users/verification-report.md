# 验证报告：rewrite-help-docs-for-users

> ⚠️ 本报告由框架于 2026-12-16T04:17:35Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-16T04:13:17.554837+00:00+run-result@mtime1797394642068297816

## 结论：❌ 未通过（Bug Found）

**状态：bug-found — 30/31 场景通过，1 失败，0 错误（1 个真实产品 Bug）**

31 场景 30 过 1 败。唯一失败 web-help-knowledge-link-rendered-as-text 为 product-bug：help a 组件知识页分支渲染链接标签而非 SPEC 要求的路径文本（index.tsx:493-495 vs specs/help-center/spec.md:47），属确定性源码/SPEC 对照缺陷，免复现。其余 30 场景全过；静态情报 3 项（stale_literal_port + 8 处二字汉文选择器）经源码与执行证据核实均为误报，已在各场景 evidence.static_intel_review 说明，无需修场景文件。

| 指标 | 数量 |
| --- | --- |
| 通过 | 30 |
| 失败 | 1 |
| 错误 | 0 |
| 产品 Bug | 1 |
| 本链增量 Token（输入） | 11.38M |
| 本链增量 Token（输出） | 0.13M |


## 真实产品 Bug

### BUG-01（severity=minor）· element_visible

- 关联场景：web-help-knowledge-link-rendered-as-text
- 描述：帮助文档中指向 spec/knowledge/domains/ 能力页的仓库相对 .md 链接未按 SPEC 要求以路径文本渲染：打开 guides/07-governance-safeguards.md 后页面 DOM 中不存在 spec/knowledge/domains 文本（步骤4 wait 超时）。链接标签被原样渲染为普通 span 文本。
- 根因：core/dashboard/static/src/pages/help/index.tsx:493-495 知识页分支注释声明「按路径文本渲染」，实现却 return <span>{children}</span> 渲染链接标签（如「交付物声明机械化前置约束」）而非 href 路径 docPart，违背 specs/help-center/spec.md:47「该链接按路径文本渲染」（design D3）。
- 证据（场景 web-help-knowledge-link-rendered-as-text 结构化证据，引用）：
  - failed_assertions: [{"type": "step_error", "selector": "text=spec/knowledge/domains", "expected": "步骤成功：guides/07-governance-safeguards.md 正文可见 spec/knowledge/domains 路径文本", "actual": "Page.wait_for_selector: Timeout 10000ms exceeded, waiting for locator(\"text=spec/knowledge/domains\") to be visible"}]
  - screenshots: []
  - first_failed_step: 步骤4 wait text=spec/knowledge/domains 超时：页面已加载（步骤3 h1 可见），但渲染 DOM 中不存在知识页路径文本


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| cli-group-migration-structure | 分组迁移齐备：docs/help 共 35 篇 .md，32 篇编号正文按五组（getting-started/scenarios/guides/reference/runbooks）归置，根级仅 README.md/install.md/CHANGELOG.md，diagrams/ 恰含 5 张 svg，images/ 不含 .md，既有 01–21 路径保持不变（specs/help-docs「分组迁移齐备」）。出处：core/dashboard/server.py:105-137（HELP_DOC_ORDER）、spec/changes/rewrite-help-docs-for-users/design.md D1。 | pass | 0/2 | - |
| cli-docs-lint-clean | docs_lint 六项检查全绿：既有链接/锚点/图片/哨兵/知识页符号五项加第⑥项「可读性与读者身份」对全库零违规（specs/help-docs-lint「全库零违规基线」、specs/help-docs「lint 第⑥项零违规」）。出处：scripts/docs_lint.py:186-326（run_lint）、335-349（main）。 | pass | 0/2 | - |
| cli-docs-lint-rule6-behavior | 第⑥项可读性与读者身份规则行为与知识页链接放行：临时仓库 fixture 验证 R1 规范语言、R2 行号锚、R3 内部 SPEC slug、R4/R5 私有符号与源码路径命中；reference/ + install.md + CHANGELOG.md 对 R4/R5 豁免；用户词汇与围栏内文本放行；指向仓库内既有知识页的相对 .md 链接放行，越出仓库根的 .md 链接仍报违规（specs/help-docs-lint「可读性与读者身份检查」「知识页仓库相对链接放行」）。出处：scripts/docs_lint.py:186-326。 | pass | 0/2 | - |
| cli-docs-lint-pytest-fixtures | docs_lint 第⑥项 fixture 用例全绿：tests/test_docs_lint.py 含 R1–R5 命中与放行 fixture 用例并随 pytest 门通过（specs/help-docs-lint「全库零违规基线」）。出处：tests/test_docs_lint.py、tasks.md 2.2/5.3。 | pass | 0/2 | - |
| cli-docs-claims-and-registry-guards | docs-claims 锚点与注册守卫全绿：A1–A4 配置缺省/漂移表、B1–B2 README 目录集合与排序兜底、C1 fenix_cli.py 行、D1–D2 冷却期三键名行与「默认 60 分钟」承诺行保持，HELP_DOC_ORDER 递归全集双向一致与分组动线（含 scenarios）通过（specs/help-docs「四篇重写后 docs-claims 全绿」「目录集合与阅读动线一致」、specs/help-center「注册守卫与 llms 通道全绿」）。出处：tests/test_docs_claims.py、tests/test_help_doc_registry.py:78。 | pass | 0/2 | - |
| cli-dashboard-help-api-tests | 帮助中心 API 测试全绿：tests/test_dashboard_help_api.py 覆盖清单/正文/图片端点既有契约及新增 diagrams/*.svg 返回 200 image/svg+xml、非法 name 400（specs/help-center「图片端点可达 diagrams」）。出处：tests/test_dashboard_help_api.py、tasks.md 2.8/5.3。 | pass | 0/2 | - |
| cli-llms-txt-check | llms.txt 已随 35 篇文档再生成：--check 通过且索引覆盖 12 篇新页路径（specs/help-docs「12 篇在场且注册」、specs/help-center「注册守卫与 llms 通道全绿」）。出处：scripts/gen_llms_txt.py:149-185。 | pass | 0/3 | - |
| cli-new-pages-meta-and-registration | 12 篇新页在场、登记、元信息头与开篇段齐备：全部存在于约定路径、登记于 HELP_DOC_ORDER、含「最后更新 + 适用版本」元信息头、唯一 H1、「读完你能回答什么」开篇段；6 篇场景页含「结束时应看到」；22-install-quick ≤80 行（specs/help-docs「新增入门与场景页型」「每篇有读者问题开篇」「快速安装篇篇幅与验证门」）。出处：tasks.md 3.x、5.x。 | pass | 0/2 | - |
| cli-new-pages-required-elements | 12 篇新页必备要素齐备：22 含 Linux/Windows 路径与 /fenix-status 验证门；23 教程体（输入/看到/耗时/团队书签墙/缩略声明）；24 八条「问题是…所以…」设计选择；25 四组 14 类 Agent；30–35 场景要素与 34 三条路线表；26 成本量级与 FAQ 止损链接；27 三级求助要素（specs/help-docs「新增入门与场景页型」表）。出处：tasks.md 3.6–3.17。 | pass | 0/2 | - |
| cli-reader-contract-forbidden-zero | 读者身份与写作契约禁止形态清零：docs/help 围栏外零 MUST/MUST NOT/SHALL/SHOULD/SHOULD NOT/REQUIRED；全目录零 `add-freeze-stop-inflight-agents`、`interrupt-recovery-preserve`、`:4126`、`Resume dispatch`、`whitewash_violations`、`已改为经 dashboard data 门面消费`；02 无 graph TB 且指向 25、03 无 stateDiagram-v2；install 去除维护者指令语气；07 保留 D1 三键名行与「60 分钟」承诺行（specs/help-docs「规范语言零出现」「行号锚与内部 slug 零出现」「具体违规形态清零」「Agent 表迁出」、design D8）。出处：docs/help。 | pass | 0/2 | - |
| cli-every-doc-opening-paragraph | 每篇正文有读者问题开篇：docs/help 全部正文（CHANGELOG 除外）在唯一 H1 与首个二级标题之间存在非空散文首段，不以标题/元信息行代替（specs/help-docs「每篇有读者问题开篇」）。出处：specs/help-docs「读者身份与写作契约」、tasks.md 4.x。 | pass | 0/2 | - |
| cli-diagrams-svg-and-alt-contract | 五张语义 SVG 与散文 alt：diagrams/ 恰含 loop-four-steps/state-machine/agent-topology/full-vs-fast-track/verify-pipeline 五张；每个文件零颜色/字体字面量，根元素 class=fenix-diagram + role=img + aria-labelledby，含 title/desc，类名均在 .fd-* 词表内，rect/text 显式坐标；文档以标准图片语法引用且 alt ≥40 字；01/02 引用闭环图、03 引用状态机图、02 引用 full-vs-fast-track、05 引用流水线图、02/25 引用拓扑图；时序图保留 mermaid（specs/help-docs「示意图承载形态与设计系统」「五张必备 SVG 在场且无颜色字面量」「alt 散文完整」「时序图保留 mermaid」）。出处：docs/help/diagrams/、design D4。 | pass | 0/2 | - |
| cli-readme-route-entry-and-catalog | README 选路线入口与目录一致：开篇「你手上有 / 走哪条路」路由表 ≥8 行，含 /fenix-new、--fast-track、/fenix-prototype、/fenix-setup、/fenix-process 与成本篇去向；「## 目录」下五组+附录组题与附录 install/CHANGELOG 齐备；目录链接集合 = HELP_DOC_ORDER 减 README；保留新用户入门/运维排查两条阅读路径与团队书签墙虚构声明（specs/help-docs「README 作为选路线入口」「README 分组导览」、design D6/D8）。出处：docs/help/README.md、core/dashboard/server.py:105。 | pass | 0/2 | - |
| cli-bookwall-example-consistency | 贯穿示例「团队书签墙」一致：README 与 02-concepts 均声明「团队书签墙」+「虚构」；scenarios/ 六篇与 23-first-spec-tutorial 均引用该示例；23 的对话示例含「缩略」与「会话措辞会不同」声明（specs/help-docs「贯穿示例项目约定」「示例声明在场」「场景页引用同一应用」、design D6）。出处：docs/help/README.md、getting-started/02-concepts.md、scenarios/。 | pass | 0/2 | - |
| cli-rewrite-four-pages-user-view | 四篇重写页用户视角要素齐备：02 含闭环/泳道 SVG 引用、「你做的决定」七类决定、术语表、指向 25 与示例声明；03 状态机图换 SVG、每状态「列表页看到意味着什么/你需要做什么/框架正在做什么」、冻结解冻/取消保持/blocked/Hook 保留并链接知识页；07 两节结构、「对用户意味着什么」与知识页链接；install 快速安装改指 22、部署检查清单语气、保留支持矩阵与验证门（specs/help-docs「既有文档用户视角重写」、tasks 4.1–4.5）。出处：docs/help/getting-started/{02-concepts,03-lifecycle}.md、guides/07-governance-safeguards.md、install.md。 | pass | 0/2 | - |
| cli-mechanism-coverage-feature-words | 机制覆盖面特征词仍可检到：05 命中 fastlane / 并行出题；07 命中瞬断解封 / run 止损 / stash 三分诊 / 告警降噪；03 命中取消保持；08 命中质量门禁 / fenix-ignore / 触发受理；03 或 08 命中恢复运行；12-faq 命中烧钱快（specs/help-docs-mechanism-coverage「覆盖面特征词仍可检到」、tasks 5.5）。出处：spec/knowledge/domains/docs-help/help-docs-mechanism-coverage.md「当前覆盖面」。 | pass | 0/2 | - |
| cli-knowledge-pages-updated | docs-help 知识页同步更新：help-docs.md 增读者身份与写作契约/五组与 diagrams/团队书签墙；mechanism-coverage 改用户视角两段式并保留取消保持；help-center.md 登记 diagrams 内联与 helpDiagram 锚点；docs-lint.md 六项 R1–R5 与豁免面；docs-map.md 登记 12 篇新页与 diagrams；_domain.md 补读者分层（tasks 1.1–1.7）。出处：spec/knowledge/domains/docs-help/。 | pass | 0/2 | - |
| cli-meta-header-version-consistent | 全库正文元信息头统一：docs/help 全部编号正文 + install.md（README/CHANGELOG 除外）均含「> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ vX」形态元信息头，日期合规且适用版本逐篇一致（tasks 4.12、specs/help-docs「新增入门与场景页型」）。出处：docs/help/**/*.md。 | pass | 0/2 | - |
| cli-frontend-diagram-tests | 前端图内联单测全绿：node --test 运行新建 helpDiagramInline.test.mjs（resolveDiagramSrc 四例 + help.css .fenix-diagram 词表字号/颜色/静态渲染）与既有 mermaidFontSize.test.mjs 通过，且测试覆盖 resolveDiagramSrc/fenix-diagram/font-size，helpDiagram.ts 在场（specs/help-center「路径判定纯函数」「字号落阶与零硬编码色」、tasks 2.3/2.6/5.4）。出处：core/dashboard/static/tests/helpDiagramInline.test.mjs。 | pass | 0/3 | - |
| cli-frontend-wiring-locale-css | 前端接线齐备：zh-CN/en-US 词条 help.index.group.scenarios（场景/Scenarios）、index.tsx HELP_DOC_GROUPS 插入 scenarios 且 SVG 内联路径使用 DOMParser 与 fenix-diagram、help.css 定义 .fenix-diagram/.fd-node/.fd-edge/.fd-k 词表、helpDiagram.ts 导出 resolveDiagramSrc（specs/help-center「帮助页布局与渲染」「语义 SVG 图内联渲染」、tasks 2.3–2.5）。出处：core/dashboard/static/src/pages/help/{index.tsx,help.css,helpDiagram.ts}、locales/{zh-CN,en-US}.ts。 | pass | 0/2 | - |
| api-help-docs-list-35-order | 文档清单端点契约：GET /api/help/docs 返回 200，docs 恰 35 项、每项含 name/title/group；顺序按新阅读动线 README → 22 → 01 → 23 → 02 → 03 → 25 → 24 → scenarios 30–35 → guides 05/07/08/16/17/20/26/21 → reference → runbooks → install → CHANGELOG，scenarios 组文档 group 字段为 scenarios（specs/help-center「阅读动线重排」「分组目录含场景组」、specs/help-docs「分组迁移齐备」）。出处：core/dashboard/routes/base.py:828、core/dashboard/routes/help_routes.py:93-138、core/dashboard/server.py:105-137。 | pass | 0/22 | - |
| api-help-image-diagrams-endpoint | 图片端点可达 diagrams/*.svg 并拒绝非法 name：GET /api/help/image?name=diagrams/state-machine.svg 与 verify-pipeline.svg 返回 200、Content-Type image/svg+xml、正文含 fenix-diagram；name=diagrams/../../x.svg 与 name=diagrams/x.txt 返回 400，不存在返回 404（specs/help-center「图片端点可达 diagrams」「语义 SVG 图内联渲染」、tasks 2.8）。出处：core/dashboard/routes/base.py:830、core/dashboard/routes/help_routes.py:198-273、core/dashboard/server.py:91-103。 | pass | 0/9 | - |
| api-help-doc-new-pages-content | 单篇正文端点可读新页与重写页：GET /api/help/doc?name=getting-started/03-lifecycle.md 返回 200 且正文引用 diagrams/state-machine.svg；scenarios/30-make-a-small-change.md 与 getting-started/22-install-quick.md 均 200，正文分别含团队书签墙与 /fenix-status；不存在路径 404（specs/help-center「帮助页布局与渲染」「语义 SVG 图内联渲染」）。出处：core/dashboard/routes/base.py:829、core/dashboard/routes/help_routes.py:141-195。 | pass | 0/7 | - |
| web-help-sidebar-six-groups | 分组侧栏含场景组与 35 篇全集：zh-CN 界面进入帮助页，左侧目录渲染入门/场景/指南/参考/运维手册/附录六节，「场景」节含 scenarios/ 全部 6 篇，目录条目总数 35（specs/help-center「分组目录含场景组」「帮助页布局与渲染」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；组定义 core/dashboard/static/src/pages/help/index.tsx:59-65；默认 README core/dashboard/static/src/pages/help/index.tsx:55。 | pass | 0/11 | - |
| web-help-en-scenarios-group-label | 英文界面场景组词条：en-US 语言下左侧目录组标题渲染 Scenarios 与 Getting Started，无裸键（specs/help-center「分组目录含场景组」「未覆盖词条回退中文」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；组定义 core/dashboard/static/src/pages/help/index.tsx:59-65；词条 core/dashboard/static/src/locales/en-US.ts:241。 | pass | 0/4 | - |
| web-help-scenarios-group-navigation | 点击场景组条目触发页内切换：从 01-quick-start 点击「场景」组首个条目，触发 /api/help/doc 拉取、当前条目 aria-current=page 高亮且正文渲染 h1，不离开帮助中心（specs/help-center「分组目录含场景组」「分组目录与正文联动」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；菜单交互 core/dashboard/static/src/pages/help/index.tsx:458-492。 | pass | 0/6 | - |
| web-help-prev-next-reading-flow | 上下篇按新阅读动线：打开 getting-started/01-quick-start.md 可见「下一篇」导航；点击后拉取下一篇 23-first-spec-tutorial.md（正文含「结束时应看到」）并呈现「上一篇」导航（specs/help-center「上下篇按新动线」「阅读动线重排」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；上下篇 core/dashboard/static/src/pages/help/index.tsx:823-866。 | pass | 0/5 | - |
| web-help-diagram-inlines-svg | 语义 SVG 内联渲染：打开 03-lifecycle.md，diagrams/state-machine.svg 以 `<svg class="fenix-diagram">` 内联渲染（非 <img>），切换主题后仍内联可见，无控制台/网络错误（specs/help-center「SVG 图内联且随主题切换」「语义 SVG 图内联渲染」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；图端点 GET /api/help/image?name=diagrams/state-machine.svg 见 core/dashboard/routes/base.py:830。 | pass | 0/6 | - |
| web-help-diagram-inline-failure-fallback | SVG 内联失败回退 <img>：mock 图片端点返回非 SVG 文本（200 application/json 的 {}）后打开 03-lifecycle.md，正文不白屏（h1 在场），该图位置回退为指向 /api/help/image 的 <img> 而非 svg.fenix-diagram（specs/help-center「内联失败回退」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；img 组件 core/dashboard/static/src/pages/help/index.tsx:422-437。 | pass | 0/3 | - |
| web-help-non-diagram-images-unchanged | 非 diagrams 图片行为不变：打开 guides/16-prototype-annotation.md，六张 ../images/16-*.png 仍以 <img src=/api/help/image?name=...> 渲染，无 svg.fenix-diagram 混入（specs/help-center「非 diagrams 图片不受影响」「组内图片渲染」）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；图片解析 core/dashboard/static/src/pages/help/index.tsx:422-437。 | pass | 0/5 | - |
| web-help-knowledge-link-rendered-as-text | 知识页仓库相对链接不触发页内切换、不渲染为可跳转锚点：打开 guides/07-governance-safeguards.md，正文按路径文本呈现 spec/knowledge/domains/ 链接目标，DOM 中不存在指向 spec/knowledge 的 <a href>（href 链接形态不越界请求文档端点）（specs/help-center「知识页仓库相对链接不触发页内切换」、design D3）。路由出处：core/dashboard/static/src/app.tsx:409（/help 路由）；a 组件 core/dashboard/static/src/pages/help/index.tsx:363-419。 | failed（已修正） | - | product-bug |


## 断言级豁免清单

以下失败断言被归类为非产品缺陷（不记产品 Bug），逐条列出供人工复核豁免是否掩盖真实缺陷（场景级一句话归因不足以复核）。

无非 product-bug 的被豁免失败断言。

## 本轮场景集变更

当前稳定场景集共 31 个（第 1 轮）。

- 首轮写入 31 个场景

