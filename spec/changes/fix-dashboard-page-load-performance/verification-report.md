# 验证报告：fix-dashboard-page-load-performance

> ⚠️ 本报告由框架于 2026-12-04T03:24:17Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-04T03:03:30.057814+00:00+run-result@mtime1796354643911380347

## 结论：❌ 未通过（Bug Found）

**状态：bug-found — 6/11 场景通过，4 失败，0 错误（4 个真实产品 Bug）**

11 场景：6 过 1 警 4 败。4 个 product-bug（specs 温读 ETag 组合串不同源致条件请求恒 200、dist JS gzip 总量 2.87MB 超预算 79%、预取监听事件源错致 D4 预取死代码、docs 文档图片 404 minor）；cli-overview-304-budget 304 延迟 137ms 判 flaky 豁免为 warning（窗口外复测 41/40ms 达标，证据附 measurement_refs/control_samples 与同窗并行上下文）。上轮驳回点（web-specs-list-prefetch-nav 缺 step_error 逐条归因）已按框架派生清单补齐；web-project-file-icons-render 按跨轮已采纳裁决原样回写 product-bug；无场景文件修复申报。

| 指标 | 数量 |
| --- | --- |
| 通过 | 6 |
| 失败 | 4 |
| 错误 | 0 |
| 产品 Bug | 4 |
| 本链增量 Token（输入） | 9.33M |
| 本链增量 Token（输出） | 0.20M |


## 真实产品 Bug

### BUG-01（severity=major）· unit_test

- 关联场景：cli-perf-unittests
- 描述：/api/specs 条件请求恒 200 不返 304：温读路径与全趟路径 ETag 组合串不同源，冷→温第二次协商必 miss（4 例 TestConditionalGet 既有单测失败，其余 192 例通过）
- 根因：core/dashboard/routes/spec_routes.py 温读命中分支 combine([sig, ""])（:137）与全趟 combine([agg_sig, "page=\|page_size="])（:164-167）串接不一致，同一磁盘状态两次请求产出不同 ETag
- 证据（场景 cli-perf-unittests 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "selector": "pytest tests/test_specs_api_perf_guard.py tests/test_dashboard_index.py tests/test_dashboard_api.py", "expected": 0, "actual": 1}, {"type": "unit_test", "selector": "TestConditionalGet.test_specs_304_hit_empty_body", "expected": "304", "actual": "200（tests/test_dashboard_api.py:2387）"}, {"type": "unit_test", "selector": "TestConditionalGet.test_specs_page_variant_etag_differs", "expected": "304", "actual": "200（:2418 首迭代缺省形态）"}, {"type": "unit_test", "selector": "TestConditionalGet.test_specs_signature_unavailable_degrades_no_etag", "expected": "304", "actual": "200（:2457 status3）"}, {"type": "unit_test", "selector": "TestConditionalGet.test_specs_304_reuses_keep_alive_connection", "expected": "304", "actual": "200（:2477 r2.status）"}]
  - screenshots: []
  - first_failed_step: 步骤 unittests：4 例 /api/specs 条件请求单测 200≠304；根因（源码实证）=D1 温读路径 ETag 组合串 combine([sig,""])（spec_routes.py:137）与全趟 combine([agg_sig,"page=\|page_size="])（:164-167）不同源——冷→温第二次条件请求 ETag 必不相等恒 miss；与 4 例失败形态逐一吻合（含翻页变体仅首迭代败、etag2 在场但 status3 败）

### BUG-02（severity=major）· budget_metric

- 关联场景：cli-dist-build-budget
- 描述：dist 全部 JS gzip 总量 2867598 字节（2.87MB）超 ≤1.6MB 预算 79%，dashboard-frontend-load-budget 总预算未达（构建 exit 0；favicon ≤10KB/整库不入产物/计数端点串均达标）
- 根因：主 bundle umi.js 509KB 与异步 chunk 群合计仍为基线 3.45MB 的 83%，图标 vendored 化等削减未触及主包依赖体积
- 证据（场景 cli-dist-build-budget 结构化证据，引用）：
  - failed_assertions: [{"type": "output_match", "expected": "DIST_BUDGET_OK", "actual": "DIST_BUDGET_FAIL {\"js_count\":108,\"total_gzip_bytes\":2867598,\"total_budget_1_6MB\":false,\"si_leaked\":0,\"favicon_bytes\":7935,\"alerts_count_in_bundle\":true}"}, {"type": "budget_metric", "selector": "total_budget_1_6MB", "expected": "≤1600000 字节 gzip", "actual": "false（2867598，超预算 79%）"}]
  - screenshots: []
  - first_failed_step: 步骤 budget-check：pnpm build 成功（webpack compiled successfully）后 dist 全部 JS gzip 总量 2.87MB > 1.6MB 预算；favicon ≤10KB/整库不入产物/计数端点串均已达标

### BUG-03（severity=major）· expect_network

- 关联场景：web-specs-list-prefetch-nav
- 描述：菜单导航进入项目 SPEC 列表页时 /api/specs 预取未随导航发起（点击窗口 10 请求全为路由 chunk、目标请求 0 命中），D4 数据请求仍被路由 chunk 串行推迟
- 根因：useSpecsPrefetch 监听原生 hashchange，umi4 hash 路由实际经 pushState 导航不发射该事件（活体探针 window.__hc=0；原生 location.hash 赋值路径可触发 specsAfterNativeHash=2）——监听事件源错，预取成死代码
- 证据（场景 web-specs-list-prefetch-nav 结构化证据，引用）：
  - failed_assertions: [{"type": "expect_network", "selector": "click li[data-menu-id$='/projects/fenixd']", "expected": "/api/specs 随导航在点击窗口内发起 ≥1 次", "actual": "窗口捕获 10 请求全部为路由 chunk（1273/5913/6529.async.js 等），/api/specs 0 次"}, {"type": "step_error", "selector": "步骤3(click li[data-menu-id$='/projects/fenixd'])", "expected": "步骤成功", "actual": "expect_network 条目0: 期望 ≥1 实际 0（url_pattern '/api/specs'，窗口捕获 10 个请求，样例: ['http://127.0.0.1:52815/1273.69aa6d4b.async.js', 'http://127.0.0.1:52815/5913.43f9492f.async.js', 'http://127.0.0.1:52815/6529.dff55745.async.js']）", "step_failure": true}]
  - screenshots: []
  - first_failed_step: 步骤3 点击项目菜单项导航：D4 预取未发射（活体探针实证：trusted 点击导航后 window.__hc=0——umi4 hash 路由经 pushState 导航不发射原生 hashchange，useSpecsPrefetch 的 hashchange 监听在真实菜单导航下永不触发；探针窗口内 /api/specs 请求实为列表页挂载 load 迟后发出；原生 location.hash 赋值路径预取可达（specsAfterNativeHash=2）→监听器活着但事件源错——数据请求仍被路由 chunk 串行推迟，D4 目标未达成

### BUG-04（severity=minor）· no_console_error

- 关联场景：web-project-file-icons-render
- 描述：项目首页 README 文档面板引用的 /docs/images/*.png 四图恒 404，页面控制台报 4 条 Failed to load resource（文件表与 SVG 图标断言全过，渲染链路本体无回归）
- 根因：dashboard 无 /docs 静态路由（static_routes.py 无 docs 挂载），docs/images 磁盘在场但请求不通；先在产品路由缺口，PlaygroupPanel/docs 均不在本 SPEC diff
- 证据（场景 web-project-file-icons-render 结构化证据，引用）：
  - failed_assertions: [{"type": "no_console_error", "expected": "图标渲染链路无控制台错误", "actual": "4 条 Failed to load resource: 404（探针定位为 /docs/images/dashboard-{overview,project,verify,codereview}.png）"}]
  - screenshots: ["screenshots/web-project-file-icons-render_assert_fail_1.png"]
  - first_failed_step: 断言3: 文件表与 SVG 图标断言全过，但页面产生 4 次 docs 文档图片 404


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| api-lightweight-endpoints | 轻量新端点契约：GET /api/alerts/count 返回 200 且 JSON 含 count 数值字段（≤1KB 轻量体，D5 新增端点）；GET /api/overview 200 契约回归（304 签名复用不得改坏响应形状）；GET /favicon.ico 返回 200（D6 补 favicon，基线 404）。出处：core/dashboard/routes/base.py:736（alerts 路由族）、spec/changes/.../specs/dashboard-conditional-get、dashboard-frontend-load-budget favicon 存在性 requirement | pass | 0/5 | - |
| cli-specs-warm-latency | /api/specs 温读端到端延迟 ≤200ms（dashboard-read-path-performance 预算 requirement）：动态取注册项目后同 URL 连续两次请求，第二次（签名未变温读）端到端 ≤200ms 且响应保持 {project, specs} 形状。出处：core/dashboard/routes/spec_routes.py:92（_api_specs）、specs/dashboard-read-path-performance/Scenario 温读延迟达标 | pass | 0/2 | - |
| cli-overview-304-budget | /api/overview 304 协商路径端到端 ≤100ms 且 304 响应体为空（dashboard-conditional-get 预算 requirement）：首次请求取 ETag → 携带 If-None-Match 条件请求 → 断 304、延迟 ≤100ms、空响应体（基线 267ms）。出处：core/dashboard/routes/base.py:83（_sig_overview）、base.py:236（_if_none_match_hit）、specs/dashboard-conditional-get/Scenario 304 延迟达标与 304 响应体为空 | warning | 1/2 | flaky |
| cli-alerts-count-equivalence | 徽标计数端点与全量口径严格等价（ops-alert-badge 计数端点轻量等价 Scenario）：同一磁盘状态下 /api/alerts/count 响应体 ≤1024 字节且 count 数值 == 全量 /api/alerts 响应按「choices 非空」过滤条数（服务端已滤已处理与夹具项目）。出处：core/dashboard/routes/alert_routes.py:154-189（_get_alerts 聚合口径）、specs/ops-alert-badge | pass | 0/2 | - |
| cli-perf-unittests | 性能守卫单测三件套全绿（tasks 1.3/2.2/3.3 交付）：test_specs_api_perf_guard.py（温读不重算计数器锚定、STATE 翻变即重建、ETag 逐字节等值）、test_dashboard_index.py（槽内缓存翻变回退）、test_dashboard_api.py（304 不重付聚合、runs 新增假 304 守卫、count 等价与 ≤1KB）。覆盖端到端无法表达的翻变正确性与计数器锚定。出处：tests/test_specs_api_perf_guard.py、tests/test_dashboard_api.py、tests/test_dashboard_index.py | failed（已修正） | 1/2 | product-bug |
| cli-vendored-prefetch-source | 源码结构验收（D3/D4/D5 落点锁定）：projectFileIcons.ts vendored 子集与生成脚本存在且 ProjectFileIcon.tsx 不再 import simple-icons；useSpecsPrefetch.ts 存在且 app.tsx 挂载、list.tsx 消费；useOpsAlertBadge.ts 切换到 getAlertsCount 计数通道。出处：tasks.md 3.2/4.1/4.2、design.md D3/D4/D5 | pass | 0/5 | - |
| cli-dist-build-budget | 构建产物预算机械验收（dashboard-frontend-load-budget）：pnpm build 后 dist 全部 JS gzip 总量 ≤1.6MB（基线 3.45MB）；承载 vendored 图标的 chunk ≤100KB gzip（基线 2.2MB）；simple-icons 整库抽样 path 检索产物不命中（库源在场时）；dist/favicon.ico 存在且 ≤10KB；dist 含 alerts/count 端点字符串（徽标计数通道产物证据）。环境依赖：node_modules 经 pnpm install 供给，有 fallback: --prefer-offline 离线缓存。出处：specs/dashboard-frontend-load-budget、design.md D3/D5/D6 | failed（已修正） | 1/2 | product-bug |
| web-specs-list-prefetch-nav | SPA 路由切换进入 SPEC 列表页时数据请求随导航发起（D4 预取链路，数据请求不再被路由 chunk 串行推迟）：从概览页点击侧栏「项目」展开子菜单、点击项目项导航，断言 /api/specs 请求在点击窗口内发起（expect_network）且列表页工具栏渲染完成。出处：core/dashboard/static/src/app.tsx:344-351（menuDataRender 项目子菜单）、core/dashboard/static/config/routes.ts:51（/projects/:name） | failed（已修正） | - | product-bug |
| web-specs-project-switch-guard | 快速切换项目视图不串数据（D4 预取不破坏既有守卫）：从 fenixd 列表快速切到 dsh-plugins 列表，断言 fenixd 最新 SPEC（修复仪表盘页面加载性能，主树列表首条）不出现在 dsh-plugins 视图（迟到响应守卫生效、无旧项目数据残留）。出处：core/dashboard/static/src/pages/projects/list.tsx:1930（loadSeq 迟到丢弃守卫注释）、/api/specs created 倒序（spec_routes.py _specs_payload） | pass | 0/3 | - |
| web-project-file-icons-render | 项目首页文件表品牌图标渲染不回归（D3 vendored 子集渲染语义不变）：打开 fenixd 项目首页文件表，断言文件表与 SVG 品牌图标正常渲染、无控制台错误。文件表内容随仓库状态变化，视觉基线不稳定，以 DOM 断言兜底。出处：core/dashboard/static/src/pages/projects/components/ProjectFileIcon.tsx（三级映射）、ProjectHomeTab.tsx（消费方）、list.tsx:1913（?tab=home 页签） | failed | 1/3 | product-bug |
| web-ops-badge-regression | 徽标管线切换计数通道后页面健康回归（D5 前端切换不破坏壳级刷新管线）：加载概览页，断言侧栏「运维」菜单项常驻可见、无控制台错误、无网络层错误（fresh 实例告警数不可预知，不断言徽标数字——计数口径为既有能力不变项）。出处：core/dashboard/static/src/app.tsx:356（OpsMenuName 挂 /activities 菜单项）、core/dashboard/static/src/hooks/useOpsAlertBadge.ts:50（现状 getAlerts 全量拉取待切换） | pass | 0/3 | - |


## 断言级豁免清单

以下失败断言被归类为非产品缺陷（不记产品 Bug），逐条列出供人工复核豁免是否掩盖真实缺陷（场景级一句话归因不足以复核）。

| 场景 | 断言 | 归类 | 豁免理由 | 证据 |
| --- | --- | --- | --- | --- |
| cli-overview-304-budget | output_match 'OVERVIEW_304_OK'（304 延迟 ≤100ms） | flaky | 不稳定复现（非产品缺陷） | is_304/empty_body 恒达标；延迟单样本窗口内 137ms、窗口外复测 41/40ms 远低于预算——重试可过的负载噪声 |

## 本轮场景集变更

当前稳定场景集共 11 个（第 1 轮）。

- 首轮写入 11 个场景

