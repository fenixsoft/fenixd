# 验证报告：add-dashboard-shell-first-loading

> ⚠️ 本报告由框架于 2026-12-18T16:31:00Z 自动合成（裁决 Agent 未写报告，已由框架合成），内容为结构化验证产物（report.json / .fenix-run-result.json）的忠实渲染。
> 报告时效标记（判定本报告是否属上一轮）：合成源轮次指纹：report.json@2026-12-18T16:19:28.975187+00:00+run-result@mtime1797611440629358426

## 结论：❌ 未通过（Bug Found）

**状态：bug-found — 20/22 场景通过，2 失败，0 错误（2 个真实产品 Bug）**

第三轮裁决：22 个场景 20 PASS、2 fail，全部非 PASS 场景完成分类/证据/逐断言归因并逐场景落盘（report.json + judge_attribution.json 均原子写回）。ops-alert-tab-data-missing-frame 为 product-bug（major）：告警端点 500 后 AlertPanel 无失败占位分支、落空态早退渲染假空态与 disabled clear-all，违反 D2 硬约束假空态红线，两条失败断言同根合并 1 个 Bug 派生修复链；frontend-guard-full-suite 为 test-defect（major）：helpPageScroll 守卫正则 stale（main 与 HEAD 同证失配、本 SPEC diff 未触及），属项目测试代码缺陷走 bug-found 路由。两场景分类均对应 status=failed 合规。场景文件本轮零缺陷、零修复：静态情报 detail-direct-error-in-place 的 :text("暂无") 经核实为误报——该断言为 element_not_exist 方向（失配只会放行不会误杀），autoInsertSpace 仅影响恰 2 汉字 antd Button 文本而页内假空态载体均为更长普通文本，且本轮错误态页面实测零「暂无」文本、断言通过。无 flaky/env 归因，不涉及豁免同窗并行上下文。待实现侧修复上述 2 项后重验。

| 指标 | 数量 |
| --- | --- |
| 通过 | 20 |
| 失败 | 2 |
| 错误 | 0 |
| 产品 Bug | 2 |
| 本链增量 Token（输入） | 20.48M |
| 本链增量 Token（输出） | 0.16M |


## 真实产品 Bug

### BUG-01（severity=major）· element_not_exist

- 关联场景：ops-alert-tab-data-missing-frame
- 描述：运维记录页告警页签在告警端点失败（mock 500）时渲染「暂无人工告警」假空态与 alert-clear-all 工具行，而非失败占位——数据未到期间的假空态违反 add-dashboard-shell-first-loading design D2 硬约束第 5 条（MUST NOT 出现假空态）。两条失败断言（假空态文案、clear-all 控件不渲染）同根，合并 1 个 product-bug
- 根因：AlertPanel 仅有 loading && !alertsData 骨架门（core/dashboard/static/src/pages/activities/index.tsx:680），无失败占位分支；告警接口 500 后 alertsData 恒为 null（index.tsx:952 仅 !alerts.error 才 setAlertsData）、loading 置 false，页面落入 !unhandled.length && !resolvedAll.length 空态早退分支（index.tsx:756），渲染数据已到语义的空态文案（:678 注释自证）与数据依赖控件（:755 disabled={alertsData===null} 的 clear-all）。同批 ops-chain-tab-data-missing-frame 的失败占位分支合规通过，缺陷仅告警页签
- 证据（场景 ops-alert-tab-data-missing-frame 结构化证据，引用）：
  - failed_assertions: [{"type": "element_not_exist", "selector": "[data-testid=\"alert-clear-all\"]", "expected": "不渲染", "actual": "actual_count=1"}, {"type": "element_not_exist", "selector": ":text(\"暂无人工告警\")", "expected": "不渲染", "actual": "actual_count=1"}]
  - screenshots: ["/mnt/docker-nvme/root/fenixd/.fenix/verify-progress/add-dashboard-shell-first-loading/screenshots/ops-alert-tab-data-missing-frame_assert_fail_0.png"]
  - first_failed_step: 断言阶段失败（8 步全成功、4 个 mock_api 均已挂 500）：断言5 element_not_exist alert-clear-all 实测计数 1；断言7 element_not_exist「暂无人工告警」实测计数 1

### BUG-02（severity=major）· exit_code

- 关联场景：frontend-guard-full-suite
- 描述：前端守卫全量回归红（test-defect，项目测试代码缺陷）：tests/helpPageScroll.test.mjs「目录列必须 sticky 钉住不随页面滚走」守卫正则 stale——\s* 无法跨越 2026-12-16「目录四周零间距」改动插入的两行注释（169 字符），pnpm test 恒失败阻塞全绿门禁。同正则实测 main 与 HEAD 的 src/pages/help/index.tsx 均失配、产品 sticky/top/maxHeight/overflowY 实际在场且正确，git diff main...HEAD 未触及 help 页与该测试文件——存量腐化，非本 SPEC 回归。修复方向：将该正则 sticky→top 间的 \s* 放宽为注释容忍（如 [\s\S]{0,300}?）
- 根因：守卫正则 width: 240,[\s\S]{0,200}?position: 'sticky',\s*top: HELP_TOC_STICKY_TOP,[\s\S]{0,200}?overflowY: 'auto'（tests/helpPageScroll.test.mjs:35）假定 sticky 声明与 top 间无注释；2026-12-16 注释插入后正则恒失配。唯一失败用例，其余用例（specSwitchCache/specsPrefetchPolicy/intlIdsRegistered/noHardcodedZh 等）全绿；stdout 65536 字节证据截断致 fail 0 断言同样失败，同根级联
- 证据（场景 frontend-guard-full-suite 结构化证据，引用）：
  - failed_assertions: [{"type": "exit_code", "expected": 0, "actual": 1}, {"type": "output_match", "expected": "fail 0", "actual": "node --test 1 条用例失败：✖ 目录列必须 sticky 钉住不随页面滚走（4.4ms）；stdout 超 65536 字节被截断，fail 计数段未入证据"}]
  - screenshots: []
  - first_failed_step: 步骤1 run pnpm test（cwd core/dashboard/static）exit_code=1：唯一失败用例 tests/helpPageScroll.test.mjs「目录列必须 sticky 钉住不随页面滚走」，其余用例全绿


## 场景结果

| 场景 | 描述 | 状态 | 失败断言 | 分类 |
| --- | --- | --- | --- | --- |
| shell-cold-load-sidebar-fill | 壳层启动不阻塞：冷加载概览页时侧栏与统一标题栏立即可见（getInitialState 同步返回、/api/overview 由布局层后台拉取），随后侧栏「项目」子菜单（默认展开）由后台拉取填充可见项目项（getInitialState 改造点 src/app.tsx:69；侧栏菜单注册 src/app.tsx:416；路由出处 config/routes.ts:11） | pass | 0/5 | - |
| projects-bare-path-redirect | 裸 /projects 路径重定向保持（mock overview 首项目为 fenixd）：projects 填充后 history.replace 到首个项目列表页、台账表格行可用（既有占位→重定向消费面 pages/projects/index.tsx；路由出处 config/routes.ts:16） | pass | 0/3 | - |
| detail-direct-error-in-place | 域外直达详情页错误态：详情端点失败且 detail===null 时标题栏（SPEC 名、返回入口）保留、数据区原位渲染错误 Alert，无整页 Spin、无数据依赖按钮、无假空态；告警哨兵不渲染证明 detail 非空前 /api/alerts 不发射（detail.tsx error 分支 src/pages/projects/detail.tsx:1665、告警时序门 detail.tsx:1321；路由出处 config/routes.ts:37） | pass | 0/8 | - |
| detail-from-list-row-click | 从 SPEC 列表整行点击进入详情页：跳转 /projects/fenixd/<spec>、标题栏含 SPEC 名、数据落地后页签卡渲染、不出现建设占位页（list.tsx onRow 整行点击 src/pages/projects/list.tsx:1827；路由出处 config/routes.ts:16、:37） | pass | 0/4 | - |
| detail-back-to-list | 详情页返回列表：点击统一标题栏返回入口回到该项目 SPEC 列表页且列表数据可用（直达打开时兜底 history.push；back 入口 data-testid=page-title-bar-back src/components/PageTitleBar.tsx:282、backToList src/pages/projects/detail.tsx:1617；路由出处 config/routes.ts:37） | pass | 0/3 | - |
| detail-switch-spec-via-dropdown | 直达详情后快速切换 SPEC：箭头常驻可点、首次展开才发射 GET /api/specs?project=（expect_network 挂展开点击：若挂载期或壳级预取已拉取并写入按项目缓存则展开不再请求、本断言即失败——互斥证明挂载期无该请求与直达详情预取不发射）、点击其他 SPEC 行完成切换、面板收起、新 SPEC 标题与数据落地（Dropdown src/pages/projects/detail.tsx:1610、缓存 specSwitchCache.ts；路由出处 config/routes.ts:37） | pass | 0/6 | - |
| detail-dropdown-cache-hit-no-refetch | 下拉缓存命中即显：首次展开拉取后关闭面板，30s 内再次展开直接渲染缓存列表——将列表端点注册为 500 mock 后再展开，面板仍显示缓存行而非降级空态，证明未重新请求（模块级缓存 specSwitchCache.ts 新建，TTL 30s；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-stale-revalidate | 下拉缓存过期后台重校验：缓存超过 30s（等待 31s）后再次展开，立即渲染缓存列表同时重新请求（expect_network）、响应后列表原地更新为最新内容（TTL 30000ms specSwitchCache.isSpecSwitchCacheStale；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-cache-reuse-across-switch | 切换 SPEC 后再次展开不重拉：同项目内切换到另一 SPEC 后展开下拉使用按项目缓存——将列表端点注册为 500 mock 后展开，面板仍列出此前缓存行（含原 SPEC 行），证明切换与展开均未重新请求（缓存按项目隔离；路由出处 config/routes.ts:37） | pass | 0/4 | - |
| detail-dropdown-fetch-fail-degrade | 下拉数据加载失败静默降级：列表端点 500 时展开面板内为空态、箭头保留、详情页主体内容与交互不受影响（失败与无其他 SPEC 共用面板内空态；detail.tsx catch 静默 src/pages/projects/detail.tsx:1371；路由出处 config/routes.ts:37） | pass | 0/5 | - |
| detail-dropdown-empty-single-spec | 项目仅当前 SPEC 时箭头常驻且面板空态：mock 列表仅含当前 SPEC，展开面板无其他 SPEC 行、箭头按钮保留（退役「仅有当前一个 SPEC 不显示箭头」旧契约的判别断言：旧实现下箭头不渲染、点击步骤即失败）；路由出处 config/routes.ts:37 | pass | 0/5 | - |
| detail-alerts-sentinel-after-detail | 告警请求晚于主体详情：mock /api/alerts 注入哨兵告警（project/spec 匹配当前详情），真实主体数据落地后哨兵渲染于详情页告警区——证明 /api/alerts 在 detail 非空后才发射并渲染（loadSpecAlerts 时序门 detail.tsx:1321；SSE 先到交错由 appliedSeq 既有守卫与源码守卫套件承载；路由出处 config/routes.ts:37） | pass | 0/3 | - |
| ops-chain-tab-data-missing-frame | 运维记录页处置链页签数据缺失态：链路端点失败（chain 数据 null）时页签条与过滤区首帧可见、无整块 Spin、无「链在办（0）」计数与「暂无链在办」假空态（ChainPanel 假空态红线改造 src/pages/activities/components/ChainPanel.tsx；页签 view-mode-switch src/pages/activities/index.tsx:1211；路由出处 config/routes.ts:63） | pass | 0/7 | - |
| ops-alert-tab-data-missing-frame | 运维记录页告警页签数据缺失态：告警端点失败时告警页签体无整块 Spin、无「暂无人工告警」假空态、无数据依赖的清除全部告警控件（alert-clear-all src/pages/activities/index.tsx:752；路由出处 config/routes.ts:63） | failed（已修正） | 2/7 | product-bug |
| overview-error-in-place-retry | 概览页首载失败原位报错：/api/overview 失败且 data===null 时标题栏保留、数据区原位渲染错误 Alert 与重试入口、无整页 Spin、无「共 0 个」假空态；点击重试仍失败时 Alert 原位保持（renderBody src/pages/overview/index.tsx:140；路由出处 config/routes.ts:11） | pass | 0/5 | - |
| overview-kpi-gap-dash | 概览 KPI 数值缺口显破折号：mock 合法响应 projects=[]、totals=null（totals 缺失占位形态），KPI 统计卡行渲染且数值位显示「—」、不显示 0（IntroduceRow totals 可空改造 src/pages/overview/components/IntroduceRow.tsx:84、.overview-intro-row 行类 IntroduceRow.tsx:366；路由出处 config/routes.ts:11） | pass | 0/3 | - |
| overview-background-refresh-keeps-data | 后台刷新不回退占位：概览数据已在场后注册 500 mock，等 30s 心跳（HEARTBEAT_MS=30000 src/utils/refreshPolicy.ts:8）触发后台重拉失败，页面继续渲染既有台账行、无骨架/Spin 整页替换（占位以 data===null 为唯一键；路由出处 config/routes.ts:11） | pass | 0/3 | - |
| command-center-screens-data-missing-frame | 指挥中心数据缺失态框架先出：/api/command-center/** 失败时标题栏与三屏页签条可见、组织总览/交付流水线/执行台账可切换、各屏无整屏 Spin（ScreenErrorPlaceholder 分支不变；三处 ScreenLoading 调用点 OrgGrid.tsx:823、PipelineBoard.tsx:133、ExecutionLedger.tsx:308；路由出处 config/routes.ts:26） | pass | 0/5 | - |
| settings-update-panel-data-missing-frame | 配置页自动更新面板数据缺失态：/api/update/status 失败时左菜单与标题栏首帧可见、面板卡内无整块 Spin（UpdatePanel 面板骨架改造 src/pages/settings/components/UpdatePanel.tsx:311、面板挂载 settings/index.tsx:765；tab 深链 settings/index.tsx:160；路由出处 config/routes.ts:43） | pass | 0/3 | - |
| settings-selfevolution-panel-data-missing-frame | 配置页自进化面板数据缺失态：/api/evolution/items 失败时左菜单与标题栏首帧可见、建议改进面板卡内无整块 Spin（SuggestedImprovementsPanel src/pages/settings/components/SuggestedImprovementsPanel.tsx:198；路由出处 config/routes.ts:43） | pass | 0/3 | - |
| shell-first-loading-guard-suite | 源码结构守卫直测：shellFirstLoadingGuard.test.mjs 覆盖整页 Spin 门正则拦截、Skeleton 静态形态（新引入 <Skeleton 不带 active、帮助页存量豁免清单）、detail=null SSR 渲染骨架无 ant-spin 无「暂无」、getSpecs 不在 useEffect 体内、三处 ScreenLoading 带 variant（tasks 3.4/6.1） | pass | 0/3 | - |
| frontend-guard-full-suite | 前端守卫全量回归：pnpm test（node --test tests/*.test.mjs）全绿，含 specSwitchCache 命中/过期/按项目隔离、specsPrefetchPolicy 五用例、intlIdsRegistered 对新 intl 键登记、noHardcodedZh（tasks 1.2/5.2/6.2） | failed（已修正） | 2/2 | test-defect |


## 断言级豁免清单

以下失败断言被归类为非产品缺陷（不记产品 Bug），逐条列出供人工复核豁免是否掩盖真实缺陷（场景级一句话归因不足以复核）。

| 场景 | 断言 | 归类 | 豁免理由 | 证据 |
| --- | --- | --- | --- | --- |
| frontend-guard-full-suite | exit_code 期望 0 实际 1（pnpm test） | test-defect | 测试用例自身缺陷（非产品缺陷） | 唯一失败用例 tests/helpPageScroll.test.mjs「目录列必须 sticky」：守卫正则要求 position: 'sticky', 与 top: 间仅 \s*，但 2026-12-16「目录四周零间距」改动在两者间插入两行注释共 169 字符；以同一正则实测 main 与 HEAD 的 s... |
| frontend-guard-full-suite | output_match contains「fail 0」（combined 流） | test-defect | 测试用例自身缺陷（非产品缺陷） | 同一根因级联：pnpm test exit 1 全因上述 stale 守卫正则一条用例，其余用例（specSwitchCache/specsPrefetchPolicy/intlIdsRegistered/noHardcodedZh 等）全绿；stdout 65536 字节截断致 fail 计数段未入证据。修正 ... |

## 本轮场景集变更

当前稳定场景集共 22 个（第 1 轮）。

- 首轮写入 22 个场景

