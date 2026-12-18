# 仪表盘前端加载预算

<!-- knowledge: capability=dashboard-frontend-load-budget rev=3
     sources=spec/changes/fix-dashboard-page-load-performance,spec/changes/add-dashboard-shell-first-loading -->

仪表盘前端的加载性能预算与加载时序契约：构建产物不得携带未被页面消费的第三方图标整库质量、SPEC 列表首屏数据请求与路由 chunk 并行发起、浏览器默认请求的 favicon 恒可达。

## 规则

- **构建产物依赖预算**：前端构建产物（`core/dashboard/static/dist/` JS chunks）MUST NOT 包含未被页面消费的 `simple-icons` 整库质量——`simple-icons` v16 barrel 具名导入不 tree-shake，整库（5.3MB / gzip 2.2MB）会整体进入引用方所在路由 chunk。品牌图标来源 MUST 为不入整库的按需子集：现行形态为本地 vendored 子集模块（仅含 ProjectFileIcon 实际消费的图标 `slug → {path, hex, title}`），由生成脚本从 node_modules 提取（脚本入库、注明 CC0-1.0 许可与再生成方式），MUST NOT 直接 import `simple-icons` barrel；图标随上游升级漂移以再生成兜底，渲染面以 DOM 断言守图形/颜色语义不变。
- **JS 传输预算**：全站冷加载 JS 传输总量（gzip）≤1.6MB（基线 3.45MB）；承载 vendored 图标的路由 chunk ≤100KB gzip（基线 2.2MB）。预算口径为「冷加载」——dist 全量 JS 含 mermaid/katex 等非首屏功能 chunk，不计入冷加载口径；验证以 dashboard HTTP 服务伺服 dist + playwright 冷 context 实测 wire 字节为准。
- **路由数据预取时序**：SPEC 列表页首屏数据请求（`GET /api/specs?project=X`）MUST NOT 依赖路由组件 chunk 下载与执行完成——umi/max 无 remix 式 route loader，以壳级预取模块实现（模块级 in-flight promise 缓存，app.tsx 布局层挂载）。发射条件限定为**跨域进入列表页目标**：仅当路由从列表页域（`/projects/:name`，含详情子路由）之外切换进 **`/projects/:name` 列表页**（目标路径不带 `:spec` 段）时发射 `getSpecs(activeProject)`（activeProject 与列表页同源取自路由段）；**目标为详情路由（`/projects/:name/:spec`，含从概览 / 指挥中心流水线卡 / 后退前进直达）不发射**——详情页不消费该预取产物（全仓 `takeSpecsPrefetch` 消费方仅 list.tsx），发射只会产生无人消费的数百 KB 请求并与关键 `getSpecDetail` 同窗争用服务端；发射判定抽为导出纯函数 `shouldLaunchSpecsPrefetch` 供直测。域内移动（列表↔详情）与首屏直达不发射的既有规则不变。路由监听用 umi history 单例 `history.listen` 订阅：壳级挂载点（rootContainer）位处 Router 上下文外，hook 形态的 `useLocation` 在该层抛「Router context 缺失」致整树崩溃；原生 `hashchange` 同样不可用——umi 4 hash 路由的菜单导航经 pushState 完成、不发射该事件，history 单例是 pushState 导航 / back-forward / 原生 hash 赋值三路共同的订阅通道。
- **预取消费与过期**：列表页挂载 load 经 `takeSpecsPrefetch(project)` 一次性取出（取出即删）——未就绪则 await（即并行后的等待）、已就绪零等待。条目带发射时刻，TTL 10s 超期即弃（陈旧数据不得顶替新鲜加载）；离开列表页域整体清空；落定后仍未消费的残留经延迟自清（比对条目引用防误删同项目新条目）。预取只替换数据源获取时机，不新建状态机：切项目竞态由列表页既有守卫兜住（loadSeq 迟到丢弃、loadNameRef 写侧守卫、SSE patch 合并语义原样），预取层无自有状态。
- **favicon 存在性**：`GET /favicon.ico` MUST 返回 200 图标响应且体积 ≤10KB——浏览器默认请求路径不受页面 link 声明控制，`public/favicon.ico` 真实资产经 umi 构建直出 dist 根、既有静态服务伺服；umi 4 系无 index.html 模板，`/favicon.svg` 的 link 声明只能经 config.ts `favicons` 配置可选补充，非必备项。

## 代码锚点

- 主实现：`core/dashboard/static/src/pages/projects/components/projectFileIcons.ts`（vendored 图标子集）、`core/dashboard/static/scripts/gen-project-file-icons.mjs`（子集再生成脚本）、`core/dashboard/static/src/hooks/useSpecsPrefetch.ts`（壳级预取：history.listen 监听、跨域判定、in-flight 缓存与 TTL）
- 消费方：`core/dashboard/static/src/pages/projects/components/ProjectFileIcon.tsx`（三级映射第一级引 vendored 模块）、`core/dashboard/static/src/app.tsx`（`startSpecsPrefetch()` 布局层挂载）、`core/dashboard/static/src/pages/projects/list.tsx`（挂载 load 消费 `takeSpecsPrefetch`）
- 资产：`core/dashboard/static/public/favicon.ico`（构建直出 dist 根）
- 守卫测试：`core/dashboard/static/tests/projectHomeTab.test.mjs`（fileIconKind 纯函数直测）；构建产物预算与预取时序由 web/cli 验证场景承载（dist gzip 体积机械验收、vendored 子集与预取链路源码结构验收、预取请求早于 chunk 执行完成、快速切项目迟到丢弃、图标渲染 DOM 断言）

## 溯源

- 2026-12-04 fix-dashboard-page-load-performance（spec/changes/fix-dashboard-page-load-performance/） — 新增本能力：simple-icons 整库不入产物（vendored 子集 + 再生成脚本）、全站冷加载 JS ≤1.6MB gzip 与图标 chunk ≤100KB 预算、SPEC 列表壳级数据预取（跨域发射 / TTL 10s / 既有守卫不变）、favicon.ico 200 达标
- 2026-12-18 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 预取发射条件收窄：跨域进入列表页**目标**（不带 :spec 段）才发射，直达详情路由不发射（产物无人消费 + 与 getSpecDetail 争用）；发射判定抽为导出纯函数 shouldLaunchSpecsPrefetch（specsPrefetchPolicy.test.mjs 五用例直测），TTL/取即删/离开域清空/既有守卫语义不变
- 2026-12-19 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 蒸馏定稿：规则段 SPEC 引用清洗归位溯源段，规则内容不变
