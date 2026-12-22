# 验证报告：fix-dashboard-page-load-performance

> ⚠️ 本报告由框架于 2026-12-04T03:56:24Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-04T03:56:17.993605+00:00+run-result@mtime1796356582176807298

## 结论：✅ 通过（verified）

**状态：verified — 11/11 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 11/11 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 11 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 10.69M |
| 本链增量 Token（输出） | 0.22M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| api-lightweight-endpoints | 轻量新端点契约：GET /api/alerts/count 返回 200 且 JSON 含 count 数值字段（≤1KB 轻量体，D5 新增端点）；GET /api/overview 200 契约回归（304 签名复用不得改坏响应形状）；GET /favicon.ico 返回 200（D6 补 favicon，基线 404）。出处：core/dashboard/routes/base.py:736（alerts 路由族）、spec/changes/.../specs/dashboard-conditional-get、dashboard-frontend-load-budget favicon 存在性 requirement | pass | 0/5 | - |
| cli-specs-warm-latency | /api/specs 温读端到端延迟 ≤200ms（dashboard-read-path-performance 预算 requirement）：动态取注册项目后同 URL 连续两次请求，第二次（签名未变温读）端到端 ≤200ms 且响应保持 {project, specs} 形状。出处：core/dashboard/routes/spec_routes.py:92（_api_specs）、specs/dashboard-read-path-performance/Scenario 温读延迟达标口径修正（本轮裁决原地修复）：原探针无预热请求，「温读」样本实为冷启动后首次复用命中瞬态（窗口外复现 req=[1343,252,114,127]ms：稳态温读 114-127ms 达标 ≤200ms，首击 ~252ms 超预算）；requirement 预算口径为「索引已热」下稳态温读 ≤200ms。修复=测量对前插 1 次预热请求建立前置，≤200ms 与形状断言不变。 | pass | 0/2 | - |
| cli-overview-304-budget | /api/overview 304 协商路径端到端 ≤100ms 且 304 响应体为空（dashboard-conditional-get 预算 requirement）：首次请求取 ETag → 携带 If-None-Match 条件请求 → 断 304、延迟 ≤100ms、空响应体（基线 267ms）。出处：core/dashboard/routes/base.py:83（_sig_overview）、base.py:236（_if_none_match_hit）、specs/dashboard-conditional-get/Scenario 304 延迟达标与 304 响应体为空 | pass | 0/2 | - |
| cli-alerts-count-equivalence | 徽标计数端点与全量口径严格等价（ops-alert-badge 计数端点轻量等价 Scenario）：同一磁盘状态下 /api/alerts/count 响应体 ≤1024 字节且 count 数值 == 全量 /api/alerts 响应按「choices 非空」过滤条数（服务端已滤已处理与夹具项目）。出处：core/dashboard/routes/alert_routes.py:154-189（_get_alerts 聚合口径）、specs/ops-alert-badge | pass | 0/2 | - |
| cli-perf-unittests | 性能守卫单测三件套全绿（tasks 1.3/2.2/3.3 交付）：test_specs_api_perf_guard.py（温读不重算计数器锚定、STATE 翻变即重建、ETag 逐字节等值）、test_dashboard_index.py（槽内缓存翻变回退）、test_dashboard_api.py（304 不重付聚合、runs 新增假 304 守卫、count 等价与 ≤1KB）。覆盖端到端无法表达的翻变正确性与计数器锚定。出处：tests/test_specs_api_perf_guard.py、tests/test_dashboard_api.py、tests/test_dashboard_index.py | pass | 0/2 | - |
| cli-vendored-prefetch-source | 源码结构验收（D3/D4/D5 落点锁定）：projectFileIcons.ts vendored 子集与生成脚本存在且 ProjectFileIcon.tsx 不再 import simple-icons；useSpecsPrefetch.ts 存在且 app.tsx 挂载、list.tsx 消费；useOpsAlertBadge.ts 切换到 getAlertsCount 计数通道。出处：tasks.md 3.2/4.1/4.2、design.md D3/D4/D5 | pass | 0/5 | - |
| cli-dist-build-budget | 构建产物预算机械验收（dashboard-frontend-load-budget）：pnpm build 后全站冷加载 JS 传输总量 gzip ≤1.6MB（requirement 正文权威口径，基线 3.45MB=列表页冷加载实测；DashboardHTTPServer 伺服 dist + playwright 冷 context 实测 wire 字节）；承载 vendored 图标的 chunk ≤100KB gzip（基线 2.2MB）；simple-icons 整库抽样 path 检索产物不命中（库源在场时）；dist/favicon.ico 存在且 ≤10KB；dist 含 alerts/count 端点字符串（徽标计数通道产物证据）。口径修正（原地打回第 1 轮 BUG-02 场景缺陷复核）：原「dist 全部 JS 总量 ≤1.6MB」度量与 requirement 口径不符——dist 全量含 mermaid/katex 等非冷加载功能 chunk，3.45MB 基线仅与冷加载口径自洽（.fenix/verify-evidence/fix-dashboard-page-load-performance/probe_results.json bundle_budget 注记），dist 全量降级为信息性产出不断言。环境依赖：node_modules 经 pnpm install 供给，有 fallback: --prefer-offline 离线缓存；冷加载探针依赖 playwright chromium（与本场景集 web 场景同环境）。出处：specs/dashboard-frontend-load-budget、design.md D3/D5/D6、verification-report BUG-02 | pass | 0/2 | - |
| web-specs-list-prefetch-nav | SPA 路由切换进入 SPEC 列表页时数据请求随导航发起（D4 预取链路，数据请求不再被路由 chunk 串行推迟）：从概览页点击侧栏「项目」展开子菜单、点击项目项导航，断言 /api/specs 请求在点击窗口内发起（expect_network）且列表页工具栏渲染完成。出处：core/dashboard/static/src/app.tsx:344-351（menuDataRender 项目子菜单）、core/dashboard/static/config/routes.ts:51（/projects/:name） | pass | 0/3 | - |
| web-specs-project-switch-guard | 快速切换项目视图不串数据（D4 预取不破坏既有守卫）：从 Fenix Harness 列表快速切到 dsh-plugins 列表，断言 Fenix Harness 最新 SPEC（修复仪表盘页面加载性能，主树列表首条）不出现在 dsh-plugins 视图（迟到响应守卫生效、无旧项目数据残留）。出处：core/dashboard/static/src/pages/projects/list.tsx:1930（loadSeq 迟到丢弃守卫注释）、/api/specs created 倒序（spec_routes.py _specs_payload） | pass | 0/3 | - |
| web-project-file-icons-render | 项目首页文件表品牌图标渲染不回归（D3 vendored 子集渲染语义不变）：打开 Fenix Harness 项目首页文件表，断言文件表与 SVG 品牌图标正常渲染、无控制台错误。文件表内容随仓库状态变化，视觉基线不稳定，以 DOM 断言兜底。出处：core/dashboard/static/src/pages/projects/components/ProjectFileIcon.tsx（三级映射）、ProjectHomeTab.tsx（消费方）、list.tsx:1913（?tab=home 页签） | pass | 0/3 | - |
| web-ops-badge-regression | 徽标管线切换计数通道后页面健康回归（D5 前端切换不破坏壳级刷新管线）：加载概览页，断言侧栏「运维」菜单项常驻可见、无控制台错误、无网络层错误（fresh 实例告警数不可预知，不断言徽标数字——计数口径为既有能力不变项）。出处：core/dashboard/static/src/app.tsx:356（OpsMenuName 挂 /activities 菜单项）、core/dashboard/static/src/hooks/useOpsAlertBadge.ts:50（现状 getAlerts 全量拉取待切换） | pass | 0/3 | - |

## 本轮场景集变更

场景集与持久化集一致，无变更。

