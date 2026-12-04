# 运维菜单告警徽标

<!-- knowledge: capability=ops-alert-badge rev=3
     sources=spec/archive/2026-11-27-consolidate-alerts-to-ops-page,spec/changes/add-chain-signal-buckets,spec/changes/fix-dashboard-page-load-performance -->

侧栏「运维」菜单项上的红点数字徽标：让用户不进运维页也能看到当前有多少告警等待人工裁决，是告警消费面（运维页告警记录页签之外）的唯一常驻提示位。

## 规则

- **常驻性**：徽标随壳级侧栏「运维」菜单项常驻展示，不依赖概览页或运维页处于激活态；刷新管线属壳级挂载，不随任何页面卸载。
- **计数口径**：未处理（未标记已处理、未 superseded 失效）且携带非空裁决 `choices` 的告警条数；知情类告警（choices 缺省或空数组）与已处理/已失效告警 MUST NOT 计入。计数归零徽标隐匿（不显示「0」），超 99 显示「99+」。
- **数据源单源**：轻量计数端点 `GET /api/alerts/count`（fix-dashboard-page-load-performance D5 取代原「复用 `GET /api/alerts` 客户端过滤、不设独立徽标端点」口径）——服务端与 `_api_alerts` 聚合分支同源解析（同一 `_aggregatable_projects` 跨项目聚合与夹具过滤、同一 `alerts_overview` 单读视图），按「未处理且 choices 非空」计数后返回 `{"count": n}`（恒 ≤1KB；不挂 ETag，1KB 体协商无收益）。计数口径与全量端点客户端过滤严格等价（等价性由 test_dashboard_api 守卫钉死），基线全量响应 235KB/次、每次页面加载与 SSE 事件重拉只为算红点数。不消费 `total_unhandled`（该口径含知情类，与徽标语义不符）。
- **刷新管线**：SSE `alerts`/`admin_activities` 事件驱动、合帧 500ms 防抖；SSE 永久断连降级 30s 周期轮询（连接恢复回到事件驱动）；页面不可见时暂停、恢复可见时补拉一次；拉取失败保留上次计数，序号守卫防过期响应覆写。
- **嵌入态豁免**：`embed=1`（menuRender 关闭，无侧栏）时徽标组件不挂载，hook 不运行，零请求零 SSE 连接，MUST NOT 产生报错或控制台异常。
- **badge 与页面待办口径分离（add-chain-signal-buckets 4.1）**：badge 与运维页各面数字**可以不同且各有含义**，数字不同不属缺陷：
  - badge = 全裁决面计数：全部 choices 非空未处理告警（含处置链人工队列件与仅告警记录页签可见的非链上件）；
  - 处置链页签人工队列 = 链上升件子集：携带链关联键的 escalations 中未收口且 choices 非空者（读侧注册表回退生效后，无快照存量链终点件即时浮现）；
  - 告警记录页签 = 全量未处理告警（choices 非空件 + 知情类件）。
  - 「何时数字不同属正常」判定：badge > 链队列数 = 存在不在链上（choices 快照齐全不在链上、或链件已收口但告警未关）的 choices 非空件，属正常；badge < 告警记录页签计数 = 存在知情类（choices 缺省/显式空）件，属正常。任何单面数字为 0 而他面非 0 同理，不构成回归。
  - 登记实例：2026-12-03 add-chain-signal-buckets 登记 verify_repeat_failure / scenario_defect_reroute_exhausted 两链终点信号裁决桶并补读侧注册表回退后，fenixd 项目 badge 2→4、处置链人工队列 0→2——数字跳变是修复本体（存量滞留件即时浮现可裁决），非回归。

## 代码锚点

- 主实现：`core/dashboard/static/src/hooks/useOpsAlertBadge.ts`（计数过滤 + SSE 合帧/降级轮询/可见性门控/序号守卫）
- 消费方：`core/dashboard/static/src/app.tsx`（`OpsMenuName` 组件包 antd `Badge size="small" overflowCount={99}` 挂运维菜单项 name；菜单 name 为独立组件节点，menuDataRender 数据回调内不得调 hook）
- 数据源：`core/dashboard/routes/alert_routes.py`（GET /api/alerts 聚合读出口；`_api_alerts_count` 计数端点解析主体与 `_api_alerts` 聚合分支同源单点）、`core/dashboard/routes/base.py`（`/api/alerts/count` 路由注册 + `_get_alerts_count` 适配）
- 前端消费：`core/dashboard/static/src/services/dashboard.ts`（`getAlertsCount`）、`core/dashboard/static/src/hooks/useOpsAlertBadge.ts`（refresh 走计数端点；SSE 合帧/降级轮询/可见性补拉/loadSeq 守卫管线不变）
- 守卫：徽标场景由 web 验证场景体系承载（计数口径/归零隐匿/嵌入态豁免）；dist 构建产物断言含运维菜单名与 overflowCount=99

## 溯源

- 2026-12-04 fix-dashboard-page-load-performance（spec/changes/fix-dashboard-page-load-performance/） — 计数数据源从全量 `GET /api/alerts`（235KB/次）切换为轻量计数端点 `GET /api/alerts/count`（≤1KB，同源解析严格等价）；刷新管线与口径语义零变化，原「不设独立徽标端点」规则由本 SPEC 取代
- 2026-11-12 consolidate-alerts-to-ops-page（spec/archive/2026-11-27-consolidate-alerts-to-ops-page/） — 新增本能力：红点数字徽标计数口径（未处理且 choices 非空；知情/已处理/失效不计、归零隐匿、99+ 封顶）、复用 GET /api/alerts 客户端计数不新增端点、壳级刷新管线（SSE 合帧+断连降级轮询+可见性门控）与 embed 豁免
- 2026-12-03 add-chain-signal-buckets（spec/changes/add-chain-signal-buckets/） — 增补 badge 与页面待办口径分离段：badge=全裁决面计数、链人工队列=链上升件子集、告警记录页签=全量未处理，三面数字可不同各有含义并记两链终点信号桶登记实例（badge 2→4、队列 0→2 属修复本体）；badge 口径本身不变（零 UI 改动）
