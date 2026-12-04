# 运维菜单告警徽标

<!-- knowledge: capability=ops-alert-badge rev=4
     sources=spec/archive/2026-11-27-consolidate-alerts-to-ops-page,spec/changes/add-chain-signal-buckets,spec/changes/fix-dashboard-page-load-performance,原地修改 2026-12-04（用户指令：badge 改显处置链人工队列数） -->

侧栏「运维」菜单项上的红点数字徽标：让用户不进运维页也能看到当前有多少件待人工处置的链上升件，是处置人工负载的唯一常驻提示位。

## 规则

- **常驻性**：徽标随壳级侧栏「运维」菜单项常驻展示，不依赖概览页或运维页处于激活态；刷新管线属壳级挂载，不随任何页面卸载。
- **计数口径（2026-12-04 用户指令改定）**：**处置链人工队列数**——链上升件（携带 `chain.signature` 关联键）中未收口（未 handled）且 choices 非空者的条数，与处置链页「人工队列 / 待人工」磁贴同源同值。知情类件（choices 缺省或显式空数组，含未登记信号的存量链终点件形态）、已收口件与无链关联的普通告警件 MUST NOT 计入。计数归零徽标隐匿（不显示「0」），超 99 显示「99+」。
- **数据源单源**：轻量计数端点 `GET /api/chain/count`（原地修改 2026-12-04 取代 fix-dashboard-page-load-performance D5 引入的 `GET /api/alerts/count` 徽标源地位）——服务端与 `_api_chain` 聚合分支同源解析（同一 `_aggregatable_projects` 跨项目聚合与夹具过滤、同一 `chain_overview` 单读视图，读侧注册表回退在 queue 推导前已应用），按「queue 内 choices 非空」计数后返回 `{"count": n}`（恒 ≤1KB；不挂 ETag）。计数口径与前端 ChainPanel queue useMemo 过滤（`(e.choices?.length ?? 0) > 0`）严格等价（等价性由 test_dashboard_api 守卫钉死）。`/api/alerts/count` 端点**保留**：口径不变（未处理且 choices 非空告警数），作为告警侧独立读出口，不再是徽标源。
- **刷新管线**：SSE `alerts`/`admin_activities` 事件驱动、合帧 500ms 防抖；SSE 永久断连降级 30s 周期轮询（连接恢复回到事件驱动）；页面不可见时暂停、恢复可见时补拉一次；拉取失败保留上次计数，序号守卫防过期响应覆写。（链上升件即 admin_alerts.json 升级件，事件覆盖面在新口径下不变。）
- **嵌入态豁免**：`embed=1`（menuRender 关闭，无侧栏）时徽标组件不挂载，hook 不运行，零请求零 SSE 连接，MUST NOT 产生报错或控制台异常。
- **badge 与页面待办口径关系（rev=4 改定）**：
  - badge = 处置链人工队列数：与处置链页「人工队列」磁贴**恒等**（同源解析 + 等价守卫），两处数字失配即回归；
  - 告警记录页签 = 全量未处理告警（choices 非空件 + 知情类件），仍与 badge 口径分离；
  - 「何时数字不同属正常」判定：badge < 告警记录页签计数 = 存在知情类（choices 缺省/显式空）件或非链上的 choices 非空件（后者计入 `/api/alerts/count` 不计入徽标），属正常；任何单面数字为 0 而他面非 0 同理，不构成回归。rev≤3 的「badge（全裁决面计数）> 链队列数属正常」判定随口径改定作废。
  - 历史登记实例（rev=3 期）：2026-12-03 add-chain-signal-buckets 登记两链终点信号裁决桶并补读侧注册表回退后，badge 2→4、处置链人工队列 0→2——该跳变是修复本体非回归；该期「badge 口径不变」决策已于 2026-12-04 被用户显式推翻。

## 代码锚点

- 主实现：`core/dashboard/static/src/hooks/useOpsAlertBadge.ts`（消费 `getChainCount` + SSE 合帧/降级轮询/可见性门控/序号守卫）
- 消费方：`core/dashboard/static/src/app.tsx`（`OpsMenuName` 组件包 antd `Badge size="small" overflowCount={99}` 挂运维菜单项 name；菜单 name 为独立组件节点，menuDataRender 数据回调内不得调 hook）
- 数据源：`core/dashboard/routes/alert_routes.py`（`_api_chain_count` 计数端点解析主体与 `_api_chain` 聚合分支同源单点；`_api_alerts_count` 保留为告警侧计数出口）、`core/dashboard/routes/base.py`（`/api/chain/count` 路由注册 + `_get_chain_count` 适配）
- 前端消费：`core/dashboard/static/src/services/dashboard.ts`（`getChainCount`）、`core/dashboard/static/src/pages/activities/components/ChainPanel.tsx`（queue useMemo 人工队列过滤——徽标口径的前端镜像面）
- 守卫：`tests/test_dashboard_api.py::TestAlertsCountEndpoint::test_chain_count_equivalent_to_manual_queue_filter`（等价锚定：count == queue choices 非空 filter；与 alerts/count 口径显式可分；≤1KB）；徽标场景由 web 验证场景体系承载（计数口径/归零隐匿/嵌入态豁免）；dist 构建产物断言含运维菜单名与 overflowCount=99

## 溯源

- 2026-12-04 原地修改（用户指令「badge 应当显示处置链人工队列数量」，未立项） — 计数口径从「未处理且 choices 非空告警数」改为「处置链人工队列数」；数据源 `GET /api/alerts/count` → `GET /api/chain/count`（新增端点，`/api/alerts/count` 保留原语义）；刷新管线与归零隐匿/99+/embed 豁免零变化
- 2026-12-04 fix-dashboard-page-load-performance（spec/changes/fix-dashboard-page-load-performance/） — 计数数据源从全量 `GET /api/alerts`（235KB/次）切换为轻量计数端点 `GET /api/alerts/count`（≤1KB，同源解析严格等价）；原「不设独立徽标端点」规则由该 SPEC 取代（其徽标源地位再由 2026-12-04 口径改定接替）
- 2026-11-12 consolidate-alerts-to-ops-page（spec/archive/2026-11-27-consolidate-alerts-to-ops-page/） — 新增本能力：红点数字徽标（当时口径：未处理且 choices 非空；知情/已处理/失效不计、归零隐匿、99+ 封顶）、壳级刷新管线（SSE 合帧+断连降级轮询+可见性门控）与 embed 豁免
- 2026-12-03 add-chain-signal-buckets（spec/changes/add-chain-signal-buckets/） — 增补 badge 与页面待办口径分离段（该段 rev=4 已按新口径改写：badge=人工队列数恒等面）
