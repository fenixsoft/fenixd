# 验证报告：restructure-help-docs-ia

> ⚠️ 本报告由框架于 2026-12-03T02:32:13Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-03T02:16:11.388072+00:00+run-result@mtime1796265070603425803

## 结论：❌ 未通过（Bug Found）

**状态：bug-found — 17/21 场景通过，4 失败，0 错误（2 个真实产品 Bug）**

21 场景：17 通过、2 产品 Bug（spec/knowledge 旧路径残留未清零；FAQ 冷却期默认数值双写残留）、2 场景文件缺陷（已原地修复待重执行）。静态情报 web-help-grouped-sidebar-default-readme 四个双汉字文本选择器经核实为误报：目标 .help-menu-group-title 为普通 div（help/index.tsx:416）非 antd Button，无 autoInsertSpace，且四个断言执行证据全过，无需修复。

| 指标 | 数量 |
| --- | --- |
| 通过 | 17 |
| 失败 | 4 |
| 错误 | 0 |
| 产品 Bug | 2 |
| 本链增量 Token（输入） | 14.40M |
| 本链增量 Token（输出） | 0.19M |


## 真实产品 Bug

### BUG-01（severity=major）· exit_code/output_match（stale-path grep 扫描）

- 关联场景：cli-stale-paths-zero-hit
- 描述：旧路径引用未清零：tasks 1.2 覆盖面明列 spec/knowledge，实际三处知识页残留（update-download-channel.md:19 活指针指向已迁移的 docs/help/13-self-update.md、help-docs-improvement-baseline.md:13/:21 旧路径、_inbox/done/ai-native-sdlc-benchmark-2026-12.md:18），另 core/dashboard/server.py:121 注册表注释串残留 docs/install.md
- 根因：实现方 6.2 全仓 grep 自检口径偏窄：tasks 5.1 知识页同步清单只覆盖 docs-help 域四文件，daemon-runtime 域 update-download-channel.md 与 _inbox 审计页、docs-help 基线页漏改；core 其余命中属 tasks 1.2 明列豁免的文档指引 prose 不另计
- 证据（场景 cli-stale-paths-zero-hit 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "selector": "stale-path grep 扫描", "expected": "退出码 0（旧路径零命中）", "actual": "退出码 1：stale-flat=15 stale-install-outside-core=1 stale-install-core=1"}, {"type": "output_match", "selector": "combined", "expected": "OK: zero stale path references", "actual": "FAIL: stale path references remain（15 处 docs/help/NN-*.md + 2 处 docs/install.md 残留）"}]
  - screenshots: []
  - first_failed_step: 步骤1: tasks 1.2 覆盖面内残留——spec/knowledge 三处：update-download-channel.md:19 活指针指向已迁移的 docs/help/13-self-update.md、help-docs-improvement-baseline.md:13/:21、_inbox/done/ai-native-sdlc-benchmark:18；另有 core/dashboard/server.py:121 注册表注释串残留

### BUG-02（severity=minor）· output_match（冷却期单源检查）

- 关联场景：cli-cooldown-single-source
- 描述：冷却期默认数值双写残留：runbooks/12-faq.md:57 根因段完整呈现 admin.escalation_cooldown_minutes（默认 60 分钟），违反 specs help-docs SHALL「仅治理与保障篇一处完整呈现，其余篇章至多以链接指向」
- 根因：FAQ「告警横幅频响」条目根因段未随 tasks 3.1 单源收敛改写为指向合并篇 guides/07-governance-safeguards.md 的链接引用
- 证据（场景 cli-cooldown-single-source 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "selector": "冷却期单源检查", "expected": "退出码 0", "actual": "退出码 1"}, {"type": "output_match", "selector": "combined", "expected": "OK: cooldown value single-sourced", "actual": "FAIL - runbooks/12-faq.md:57 冷却期数值双写残留（仅合并篇可完整呈现数值）"}]
  - screenshots: []
  - first_failed_step: 步骤1: runbooks/12-faq.md:57 根因段完整呈现 admin.escalation_cooldown_minutes（默认 60 分钟），违反 specs help-docs 单源条款「仅治理与保障篇一处完整呈现，其余篇章至多以链接指向」


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| cli-group-migration-complete | 分组迁移齐备：16 篇正文按 D1 映射位于四组目录（getting-started/guides/reference/runbooks），根级仅 README.md 与 install.md，images/ 保持根级；docs/help/ 下 16 个旧平铺路径与 docs/install.md 零存在（tasks 1.1/6.2、specs/help-docs「分组迁移齐备」）。出处：core/dashboard/server.py:78-81（HELP_DOCS_DIR=框架根 docs/help）、spec/changes/restructure-help-docs-ia/design.md D1 归置映射表。 | pass | 0/2 | - |
| cli-stale-paths-zero-hit | 旧路径引用清零：16 个旧平铺文件名（路径锚定形态 docs/help/NN-*.md）与 docs/install.md 旧路径在 docs/、spec/knowledge/、根 README.md、skills/、core/ 全部零命中；core/ 内仅 design D4 明列的 install.md §N prose 指引四文件豁免（tasks 1.2）。出处：spec/changes/restructure-help-docs-ia/tasks.md:102、design.md D4。 | failed（已修正） | 2/2 | product-bug |
| cli-crosslinks-and-anchors-valid | 交叉链接与锚点全量有效：抽取 docs/help 全部文档（含 README/install）的相对链接与图片引用，以当前文档所在目录为基解析后目标文件均存在、#锚点目标标题真实存在（围栏/行内代码块内示例不计）；同页纯锚点亦校验（specs/help-docs「交叉链接与锚点全量有效」）。出处：design.md 知识页纪律（变更后全目录检索旧文件名零命中）、tasks 1.2。 | pass | 0/2 | - |
| cli-meta-header-present-consistent | 每篇正文元信息头：16 个文件（15 篇分组正文 + install.md；README 按 tasks 4.1 与 help-docs.md:11 契约不带元信息头）主标题后首段前存在「> 最后更新：YYYY-MM-DD ｜ 适用版本：≥ vX」引用行，格式合规且适用版本逐篇一致（tasks 4.1、specs/help-docs「每篇文档元信息头」）。出处：design.md D6（元信息行为静态行）；judge 修复：剔除超范围 README.md 断言。 | pass | 0/2 | - |
| cli-cooldown-single-source | 冷却期数值单源：合并篇 guides/07-governance-safeguards.md 同篇承载「调度治理规则」与「保障机制」两节（06 内容已吸收），escalation_cooldown_minutes 键与默认数值（60 分钟）在合并篇完整呈现；docs/help 其余篇章中该键所在行不得再带默认数值（06:275 与 07:140 双写点消灭）（tasks 3.1、specs/help-docs「冷却期数值单源」）。出处：docs/help/06-governance.md:275、07-safeguards.md:140（合并前双写点）。 | failed（已修正） | 2/2 | product-bug |
| cli-provider-keys-single-source | Provider 键名路径单源：llm.providers / agents.models / agent-config 目录路径仅出现在 reference/09-config.md；getting-started/02-concepts.md 收缩为概念描述（Provider 隔离讨论仍在场）+ 指向 09-config.md 的链接、不再含键名与路径（tasks 3.2、specs/help-docs「Provider 键名路径单源」）。出处：docs/help/02-concepts.md:125-144（收缩前三写点）、09-config.md:146,177。 | pass | 0/2 | - |
| cli-boundary-blocks-10-11 | 10↔11 边界互列：reference/10-artifacts.md 与 reference/11-logs.md 开头（前 40 行）均存在「本篇管什么/不管什么」边界块且互相指向对方（tasks 3.3、specs/help-docs「边界互列在场」）。出处：docs/help/10-artifacts.md、11-logs.md 现状互链仅在篇尾（10-artifacts.md:195、11-logs.md:3）。 | pass | 0/2 | - |
| cli-config-restructure-sections | 09-config 拆节重排：reference/09-config.md 含「常用键速查→全键参考→合并规则」三节（顺序一致），既有标题文本不改（分级合并与热更新/config.yaml 全键分组表/模板值与代码缺省不一致/Dashboard 设置页与配置键映射/相关文档 五个既有标题在场，防 #锚点断裂）（tasks 3.4）。出处：docs/help/09-config.md 现状 :5/:11/:586/:597/:616 五个既有 H2。 | failed（已修正） | 2/2 | test-defect |
| cli-atlas-expanded-150 | 14-knowledge-atlas 扩写：reference/14-knowledge-atlas.md 行数 ≥150（与 13/15 同级篇幅，覆盖知识页 schema、_inbox 回填管线、体检车道、index-first 消费纪律、与帮助文档集两态关系）（tasks 3.5）。出处：docs/help/14-knowledge-atlas.md 现状仅 74 行（proposal 深浅失衡问题 3）。 | pass | 0/2 | - |
| cli-help-readme-toc-rewritten | README 分组导览重写：docs/help/README.md 含四组+附录组题（入门/指南/参考/运维手册/附录）、附录区列出 install.md、「新用户入门」「运维排查」两条 persona 阅读路径、「以代码为准」句的 09 链接已改组内路径 reference/09-config.md（tasks 4.2、specs/help-docs「README 分组导览」）。 | pass | 0/2 | - |
| cli-registry-guard-and-api-tests-pass | 注册守卫升级后在位且全绿：tests/test_help_doc_registry.py（递归 **/*.md 全集、排除 images/、与 HELP_DOC_ORDER 组内相对路径清单双向强一致）与 tests/test_dashboard_help_api.py（组内文档读取/穿越 400/404/group 字段/动线排序）以 pytest -v 全部通过；守卫源码含递归收集形态与 images 排除（tasks 1.5/6.1、specs/help-doc-registry-guard「全部登记时通过」）。 | pass | 0/3 | - |
| cli-help-docs-order-reading-line | 清单动线排序：GET /api/help/docs 返回 17 项（15 正文+README+install），README.md 居首、组块单调（getting-started→guides→reference→runbooks）、附录区 install.md 末位，每项含非空 title 且 group 与路径首段一致（tasks 1.3 动线顺序、specs/help-center「获取文档列表」排序条款）。出处：core/dashboard/server.py:100-115（HELP_DOC_ORDER）、core/dashboard/routes/help_routes.py:106-107（排序）。 | pass | 0/2 | - |
| cli-live-read-no-rebuild | 文档更新免重建回归：对 serving worktree（.fenix/verify-serving/ 下本 spec 最新实例树）的 docs/help/install.md 追加标记注释后即时还原，经 FENIX_VERIFY_BASE_URL 实例 GET /api/help/doc?name=install.md 应即时返回含标记内容——每请求实时读盘语义在路径迁移后保持，无需前端构建（specs/help-center「文档更新免重建」）。出处：help_routes.py:151（read_text 每请求读盘）；judge 修复：执行树隔离下原探针编辑 exec 快照树不可见，改对 serving worktree 候选做标记探针（断言不变）。 | failed（已修正） | 2/2 | test-defect |
| api-help-docs-list-contract | 文档清单端点契约：GET /api/help/docs 返回 200，docs 数组 17 项且每项含 name/title/group 三字段；README.md 居首且 group 为空字符串（根级）、title 取一级标题（Fenix 帮助中心）；组内文档以相对路径形态出现（getting-started/01-quick-start.md、guides/07-governance-safeguards.md、reference/09-config.md、runbooks/13-self-update.md）且含组值（specs/help-center「获取文档列表」）。出处：core/dashboard/routes/base.py:730、core/dashboard/routes/help_routes.py:69-108。 | pass | 0/15 | - |
| api-help-doc-read-and-path-guards | 单篇正文端点与路径防护：合法组内相对路径 guides/07-governance-safeguards.md 返回 200（Markdown 原文含「调度治理」与「保障机制」两节内容，Content-Type 为 application/json; charset=utf-8）；根级 README.md 可达 200；`..` 穿越片段（name=../server.py）400、非 .md 后缀（name=README）400、组内不存在路径（name=guides/not-exist.md）404——错误响应不泄露文件系统信息（specs/help-center「获取单篇正文」「拒绝非法路径」）。出处：core/dashboard/routes/base.py:731、core/dashboard/routes/help_routes.py:111-157。 | pass | 0/8 | - |
| web-help-grouped-sidebar-default-readme | 分组侧栏与默认索引：进入帮助中心未指定文档时默认渲染根级 README.md（h1「Fenix 帮助中心」），左侧目录按组分节渲染，五个组标题「入门/指南/参考/运维手册/附录」在场（specs/help-center「默认进入目录索引」「帮助页布局与渲染」）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；组标题容器 .help-menu-group-title（core/dashboard/static/src/pages/help/index.tsx:416，条目 <ol class="help-menu"> 为其兄弟）；judge 修复：原选择器锚 .help-menu 后代结构性匹配不到组标题。 | pass | 0/9 | - |
| web-help-toc-linkage-09config | 分组目录与正文联动：点击「参考」组内「配置参考」菜单项，右侧切换渲染 reference/09-config.md（h1「配置参考」），菜单项以 aria-current=page 高亮，帮助页不整页跳出；点击触发单篇文档数据拉取（expect_network 锁定 /api/help/doc）（specs/help-center「分组目录与正文联动」）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；侧栏容器 .help-menu 沿用 core/dashboard/static/src/pages/help/index.tsx:372。 | pass | 0/6 | - |
| web-help-deeplink-refresh-restore | 深链刷新保持：直接以组内相对路径打开 #/help?doc=reference/09-config.md，页面渲染该文档且目录对应项 aria-current=page——URL 同步记录相对路径、刷新/直链后仍停留在该文档（specs/help-center「分组目录与正文联动」URL 同步条款）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；侧栏容器 .help-menu 沿用 core/dashboard/static/src/pages/help/index.tsx:372。 | pass | 0/3 | - |
| web-help-relative-link-cross-dir | 跨目录相对链接页内导航：打开 runbooks/13-self-update.md，点击文内指向根级部署手册的 ../install.md 链接，帮助页以当前文档目录（runbooks/）为基解析出根级 install.md 并切换渲染（h1「fenixd 全新环境部署手册」），不离开帮助中心且旧文档 h1 已移除；点击触发文档数据拉取（specs/help-center「跨目录相对链接导航」）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；侧栏容器 .help-menu 沿用 core/dashboard/static/src/pages/help/index.tsx:372。 | pass | 0/6 | - |
| web-help-grouped-image-render | 组内图片渲染：打开 guides/16-prototype-annotation.md，文档内 ../images/16-*.png 引用以当前文档目录为基解析并经图片端点（src 含 /api/help/image）渲染为实际图片（img 元素在场且图片请求无 4xx/5xx）——images/ 保持根级、前端锚定改为当前文档目录的直接证据（specs/help-center「组内图片渲染」）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；侧栏容器 .help-menu 沿用 core/dashboard/static/src/pages/help/index.tsx:372。 | pass | 0/4 | - |
| web-help-mermaid-render-regression | mermaid 渲染回归：打开 getting-started/03-lifecycle.md（状态图随迁移落入 getting-started/ 组），```mermaid``` 代码块渲染为 SVG 图形（.ant-card 内 svg 在场）而非原始文本（stateDiagram-v2 源码不落 pre 回退形态）；渲染失败回退不白屏由「无回退 pre」反向承载（specs/help-center「mermaid 图渲染」）。出处：/help 路由 core/dashboard/static/src/app.tsx:360；帮助 API core/dashboard/routes/base.py:730-732；侧栏容器 .help-menu 沿用 core/dashboard/static/src/pages/help/index.tsx:372。 | pass | 0/4 | - |


## 断言级豁免清单

以下失败断言被归类为非产品缺陷（不记产品 Bug），逐条列出供人工复核豁免是否掩盖真实缺陷（场景级一句话归因不足以复核）。

| 场景 | 断言 | 归类 | 豁免理由 | 证据 |
| --- | --- | --- | --- | --- |
| cli-config-restructure-sections | exit_code 期望 0（三节重排） | test-defect | 测试用例自身缺陷（非产品缺陷） | 场景文件缺陷：字面小节名与 tasks 3.4 同句「既有标题文本不改」锚点纪律冲突（config.yaml 全键分组表/分级合并与热更新不可改名），specs 增量亦无此命名 SHALL；已原地修复为按载体标题断言三段动线顺序，断言未弱化 |
| cli-config-restructure-sections | output_match contains "OK: 09-config restructured" | test-defect | 测试用例自身缺陷（非产品缺陷） | 同上：任务自身纪律决定既有标题不可改名承载全键/合并两段，字面名断言属场景设计缺陷；修复后 OK 前缀与断言期望保持一致 |
| cli-live-read-no-rebuild | exit_code 期望 0（serving 树标记探针） | test-defect | 测试用例自身缺陷（非产品缺陷） | 场景文件缺陷：发现启发式假设 verify-serving 下存在 worktree 实例树，本轮 serving 形态为主树 dashboard 进程（/proc 实证 cwd=/root/fenixd）；已原地修复为按 FENIX_VERIFY_BASE_URL 端口 /proc 发现监听进程 cwd |
| cli-live-read-no-rebuild | output_match contains "LIVE-READ OK" | test-defect | 测试用例自身缺陷（非产品缺陷） | 探针在发现阶段即退出（probe skip: boot.log），live-read 语义未被真实测试；非产品缺陷（实例存活、同批 5 个 web/api 场景全过）；修复后断言不变 |

## 本轮场景集变更

当前稳定场景集共 21 个（第 1 轮）。

- 首轮写入 21 个场景

