# dashboard-frontend-load-budget Spec（Delta）

## MODIFIED Requirements

### Requirement: 路由数据预取时序

SPEC 列表页首屏数据请求（`GET /api/specs?project=X`）MUST NOT 依赖路由组件 chunk 下载与执行完成——路由切换时数据请求 MUST 与 chunk 加载并行发起（路由级预取，loader / 模块顶层触发等实现自选）。预取发射条件限定为**跨域进入列表页目标**：仅当路由从列表页域（`/projects/:name`，含详情子路由）之外切换进 **`/projects/:name` 列表页**（目标路径不带 `:spec` 段）时发射 `getSpecs(activeProject)`；目标为详情路由（`/projects/:name/:spec`，含从概览 / 指挥中心 / 后退前进直达）MUST NOT 发射——详情页不消费该预取产物，发射只会产生无人消费的 712KB 请求并与关键 `getSpecDetail` 同窗争用服务端。域内移动（列表↔详情）与首屏直达不发射的既有规则不变。预取 MUST 保持既有并发守卫语义不变：切项目时旧项目迟到响应不落新视图（`list.tsx` loadSeq 守卫）、SSE 增量事件 patch 与全量口径兼容；TTL 10s / 取即删 / 离开列表页域整体清空的消费语义不变。

#### Scenario: 数据请求早于 chunk 执行完成

- **WHEN** 从其他页点击导航进入 SPEC 列表页，录制 performance timeline
- **THEN** `/api/specs` 请求发起时间早于路由 chunk 执行完成点（两者并行，串行瀑布消除）

#### Scenario: 快速切换不串数据

- **WHEN** 预取生效后连续快速切换两个项目
- **THEN** 旧项目的迟到响应被既有守卫丢弃，新项目视图数据正确

#### Scenario: 直达详情路由不发射预取

- **WHEN** 从概览页（或指挥中心流水线卡、浏览器后退）导航进入 `/projects/<name>/<spec>`，录制网络请求
- **THEN** 不出现由壳级预取发起的 `GET /api/specs?project=` 请求；随后在域内切回列表页时按既有域内移动规则不发射，列表页以自身挂载 load 取数
