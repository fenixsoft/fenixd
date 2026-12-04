# dashboard-frontend-load-budget Spec

## ADDED Requirements

### Requirement: 构建产物依赖预算

前端构建产物（`core/dashboard/static/dist/` JS chunks）MUST NOT 包含未被页面消费的 `simple-icons` 整库质量。`ProjectFileIcon.tsx` 现从 `simple-icons` barrel 具名导入图标（注释假设「仅打包被选项」），实测 v16 不 tree-shake、整库 5.3MB（gzip 2.2MB）进入 projects 路由 chunk——图标来源 MUST 改为不入整库的按需方案（deep import / 本地 vendored SVG path 子集 / SVG sprite 等实现自选）。预算：全站冷加载 JS 传输总量（gzip）≤1.6MB（基线 3.45MB）；承载 ProjectFileIcon 的路由 chunk ≤100KB gzip（基线 2.2MB）。图标渲染 MUST 视觉不变（既有约 40 个图标的 path/hex/title 语义等价）。

#### Scenario: 整库不入产物

- **WHEN** 前端构建完成后检查 dist JS 产物，抽取若干未被 ProjectFileIcon 引用的 simple-icons 图标特征 SVG path 片段检索产物
- **THEN** 检索不命中（整库质量未进入任何 chunk）

#### Scenario: 体积预算达标

- **WHEN** 前端构建完成后统计 dist 全部 JS chunk 的 gzip 传输体积
- **THEN** 总量 ≤1.6MB，且 ProjectFileIcon 所在路由 chunk ≤100KB gzip

#### Scenario: 图标渲染不变

- **WHEN** 打开 SPEC 列表页项目文件树，断言各文件类型图标的渲染结果（图形/颜色）
- **THEN** 与改前一致（渲染面 DOM 断言，无图标缺失或错位）

### Requirement: 路由数据预取时序

SPEC 列表页首屏数据请求（`GET /api/specs?project=X`）MUST NOT 依赖路由组件 chunk 下载与执行完成——路由切换时数据请求 MUST 与 chunk 加载并行发起（路由级预取，loader / 模块顶层触发等实现自选）。预取 MUST 保持既有并发守卫语义不变：切项目时旧项目迟到响应不落新视图（`list.tsx` loadSeq 守卫）、SSE 增量事件 patch 与全量口径兼容。

#### Scenario: 数据请求早于 chunk 执行完成

- **WHEN** 从其他页点击导航进入 SPEC 列表页，录制 performance timeline
- **THEN** `/api/specs` 请求发起时间早于路由 chunk 执行完成点（两者并行，串行瀑布消除）

#### Scenario: 快速切换不串数据

- **WHEN** 预取生效后连续快速切换两个项目
- **THEN** 旧项目的迟到响应被既有守卫丢弃，新项目视图数据正确

### Requirement: favicon 存在性

`GET /favicon.ico` MUST 返回 200（图标响应，体积 ≤10KB），消除每次页面加载的 404 请求与控制台噪声。

#### Scenario: favicon 可达

- **WHEN** 浏览器加载任一 dashboard 页面触发 `/favicon.ico` 请求
- **THEN** 返回 200 且 Content-Type 为图标类型，无 404
