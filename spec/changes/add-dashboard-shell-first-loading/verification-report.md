# 验证报告：add-dashboard-shell-first-loading

> ⚠️ 本报告由框架于 2026-12-18T17:05:23Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-18T17:05:17.614055+00:00+run-result@mtime1797613521806972302

## 结论：✅ 通过（verified）

**状态：verified — 22/22 场景通过，0 失败，0 错误（全部场景通过）**

全绿快道: 22/22 场景通过、0 失败 0 警告——无分类对象，跳过 judge 机械 verified

| 指标 | 数量 |
| --- | --- |
| 通过 | 22 |
| 失败 | 0 |
| 错误 | 0 |
| 产品 Bug | 0 |
| 本链增量 Token（输入） | 20.48M |
| 本链增量 Token（输出） | 0.16M |


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| shell-cold-load-sidebar-fill | 壳层启动不阻塞：冷加载概览页时侧栏与统一标题栏立即可见（getInitialState 同步返回、/api/overview 由布局层后台拉取），随后侧栏「项目」子菜单（默认展开）由后台拉取填充可见项目项（getInitialState 改造点 src/app.tsx:69；侧栏菜单注册 src/app.tsx:416；路由出处 config/routes.ts:11） | pass | 0/5 | - |
| projects-bare-path-redirect | 裸 /projects 路径重定向保持（mock overview 首项目为 Fenix Harness）：projects 填充后 history.replace 到首个项目列表页、台账表格行可用（既有占位→重定向消费面 pages/projects/index.tsx；路由出处 config/routes.ts:16） | pass | 0/3 | - |
| detail-direct-error-in-place | 域外直达详情页错误态：详情端点失败且 detail===null 时标题栏（SPEC 名、返回入口）保留、数据区原位渲染错误 Alert，无整页 Spin、无数据依赖按钮、无假空态；告警哨兵不渲染证明 detail 非空前 /api/alerts 不发射（detail.tsx error 分支 src/pages/projects/detail.tsx:1665、告警时序门 detail.tsx:1321；路由出处 config/routes.ts:37） | pass | 0/8 | - |
| detail-from-list-row-click | 从 SPEC 列表整行点击进入详情页：跳转 /projects/fenix-harness/<spec>、标题栏含 SPEC 名、数据落地后页签卡渲染、不出现建设占位页（list.tsx onRow 整行点击 src/pages/projects/list.tsx:1827；路由出处 config/routes.ts:16、:37） | pass | 0/4 | - |
| detail-back-to-list | 详情页返回列表：点击统一标题栏返回入口回到该项目 SPEC 列表页且列表数据可用（直达打开时兜底 history.push；back 入口 data-testid=page-title-bar-back src/components/PageTitleBar.tsx:282、backToList src/pages/projects/detail.tsx:1617；路由出处 config/routes.ts:37） | pass | 0/3 | - |
| detail-switch-spec-via-dropdown | 直达详情后快速切换 SPEC：箭头常驻可点、首次展开才发射 GET /api/specs?project=（expect_network 挂展开点击：若挂载期或壳级预取已拉取并写入按项目缓存则展开不再请求、本断言即失败——互斥证明挂载期无该请求与直达详情预取不发射）、点击其他 SPEC 行完成切换、面板收起、新 SPEC 标题与数据落地（Dropdown src/pages/projects/detail.tsx:1610、缓存 specSwitchCache.ts；路由出处 config/routes.ts:37） | pass | 0/6 | - |
| detail-dropdown-cache-hit-no-refetch | 下拉缓存命中即显：首次展开拉取后关闭面板，30s 内再次展开直接渲染缓存列表——将列表端点注册为 500 mock 后再展开，面板仍显示缓存行而非降级空态，证明未重新请求（模块级缓存 specSwitchCache.ts 新建，TTL 30s；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-stale-revalidate | 下拉缓存过期后台重校验：缓存超过 30s（等待 31s）后再次展开，立即渲染缓存列表同时重新请求（expect_network）、响应后列表原地更新为最新内容（TTL 30000ms specSwitchCache.isSpecSwitchCacheStale；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-cache-reuse-across-switch | 切换 SPEC 后再次展开不重拉：同项目内切换到另一 SPEC 后展开下拉使用按项目缓存——将列表端点注册为 500 mock 后展开，面板仍列出此前缓存行（含原 SPEC 行），证明切换与展开均未重新请求（缓存按项目隔离；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-fetch-fail-degrade | 下拉数据加载失败静默降级：列表端点 500 时展开面板内为空态、箭头保留、详情页主体内容与交互不受影响（失败与无其他 SPEC 共用面板内空态；detail.tsx catch 静默 src/pages/projects/detail.tsx:1371；路由出处 config/routes.ts:37） | pass | 0/5 | - |
| detail-dropdown-empty-single-spec | 项目仅当前 SPEC 时箭头常驻且面板空态：mock 列表仅含当前 SPEC，展开面板无其他 SPEC 行、箭头按钮保留（退役「仅有当前一个 SPEC 不显示箭头」旧契约的判别断言：旧实现下箭头不渲染、点击步骤即失败）；路由出处 config/routes.ts:37 | pass | 0/5 | - |
| detail-alerts-sentinel-after-detail | 告警请求晚于主体详情：mock /api/alerts 注入哨兵告警（project/spec 匹配当前详情），真实主体数据落地后哨兵渲染于详情页告警区——证明 /api/alerts 在 detail 非空后才发射并渲染（loadSpecAlerts 时序门 detail.tsx:1321；SSE 先到交错由 appliedSeq 既有守卫与源码守卫套件承载；路由出处 config/routes.ts:37） | pass | 0/3 | - |
| ops-chain-tab-data-missing-frame | 运维记录页处置链页签数据缺失态：链路端点失败（chain 数据 null）时页签条与过滤区首帧可见、无整块 Spin、无「链在办（0）」计数与「暂无链在办」假空态（ChainPanel 假空态红线改造 src/pages/activities/components/ChainPanel.tsx；页签 view-mode-switch src/pages/activities/index.tsx:1211；路由出处 config/routes.ts:63） | pass | 0/7 | - |
| ops-alert-tab-data-missing-frame | 运维记录页告警页签数据缺失态：告警端点失败时告警页签体无整块 Spin、无「暂无人工告警」假空态、无数据依赖的清除全部告警控件（alert-clear-all src/pages/activities/index.tsx:752；路由出处 config/routes.ts:63） | pass | 0/7 | - |
| overview-error-in-place-retry | 概览页首载失败原位报错：/api/overview 失败且 data===null 时标题栏保留、数据区原位渲染错误 Alert 与重试入口、无整页 Spin、无「共 0 个」假空态；点击重试仍失败时 Alert 原位保持（renderBody src/pages/overview/index.tsx:140；路由出处 config/routes.ts:11） | pass | 0/5 | - |
| overview-kpi-gap-dash | 概览 KPI 数值缺口显破折号：mock 合法响应 projects=[]、totals=null（totals 缺失占位形态），KPI 统计卡行渲染且数值位显示「—」、不显示 0（IntroduceRow totals 可空改造 src/pages/overview/components/IntroduceRow.tsx:84、.overview-intro-row 行类 IntroduceRow.tsx:366；路由出处 config/routes.ts:11） | pass | 0/3 | - |
| overview-background-refresh-keeps-data | 后台刷新不回退占位：概览数据已在场后注册 500 mock，等 30s 心跳（HEARTBEAT_MS=30000 src/utils/refreshPolicy.ts:8）触发后台重拉失败，页面继续渲染既有台账行、无骨架/Spin 整页替换（占位以 data===null 为唯一键；路由出处 config/routes.ts:11） | pass | 0/3 | - |
| command-center-screens-data-missing-frame | 指挥中心数据缺失态框架先出：/api/command-center/** 失败时标题栏与三屏页签条可见、组织总览/交付流水线/执行台账可切换、各屏无整屏 Spin（ScreenErrorPlaceholder 分支不变；三处 ScreenLoading 调用点 OrgGrid.tsx:823、PipelineBoard.tsx:133、ExecutionLedger.tsx:308；路由出处 config/routes.ts:26） | pass | 0/5 | - |
| settings-update-panel-data-missing-frame | 配置页自动更新面板数据缺失态：/api/update/status 失败时左菜单与标题栏首帧可见、面板卡内无整块 Spin（UpdatePanel 面板骨架改造 src/pages/settings/components/UpdatePanel.tsx:311、面板挂载 settings/index.tsx:765；tab 深链 settings/index.tsx:160；路由出处 config/routes.ts:43） | pass | 0/3 | - |
| settings-selfevolution-panel-data-missing-frame | 配置页自进化面板数据缺失态：/api/evolution/items 失败时左菜单与标题栏首帧可见、建议改进面板卡内无整块 Spin（SuggestedImprovementsPanel src/pages/settings/components/SuggestedImprovementsPanel.tsx:198；路由出处 config/routes.ts:43） | pass | 0/3 | - |
| shell-first-loading-guard-suite | 源码结构守卫直测：shellFirstLoadingGuard.test.mjs 覆盖整页 Spin 门正则拦截、Skeleton 静态形态（新引入 <Skeleton 不带 active、帮助页存量豁免清单）、detail=null SSR 渲染骨架无 ant-spin 无「暂无」、getSpecs 不在 useEffect 体内、三处 ScreenLoading 带 variant（tasks 3.4/6.1） | pass | 0/3 | - |
| frontend-guard-full-suite | 前端守卫全量回归：pnpm test（node --test tests/*.test.mjs）全绿，含 specSwitchCache 命中/过期/按项目隔离、specsPrefetchPolicy 五用例、intlIdsRegistered 对新 intl 键登记、noHardcodedZh（tasks 1.2/5.2/6.2）（修复轮 R2 场景缺陷修正：原 output_match "fail 0" 断言结构性不可过——node --test 全绿输出 95KB 超证据 64KB 截断帽、fail 计数摘要恒在尾部被截去，与产品行为无关；「全绿」语义由 exit_code=0 承载：node --test 任一用例失败即非零退出） | pass | 0/1 | - |

## 本轮场景集变更

当前稳定场景集共 22 个（第 1 轮）。

- 首轮写入 22 个场景

