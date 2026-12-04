## Why

Playwright/CDP 实测（2026-12-04，Chrome 冷/热加载 + Tracing，trace 存 `.history/trace_*.json`）：SPEC 列表页冷加载数据可看 ~2.7s、JS 传输 3.45MB（其中 chunk 863 2.2MB gzip——`simple-icons` v16 整库 5.3MB 未被 tree-shake）；热加载静态资源全部 0ms 命中后，页面可用时间仍被后端钉死 ~1.5s（`/api/specs` 恒 441–567ms / 657KB、`/api/overview` 304 协商路径 267ms、`/api/alerts` 全量 235KB 每次加载+SSE 事件重拉只为算红点数）。瓶颈点已定位为四类：后端温读缓存收益未兑现、simple-icons 整库入库、数据请求串行在路由 chunk 之后、徽标全量拉取。每次打开/刷新 overview 与 SPEC 列表页都要重付这笔成本。

## What Changes

- **后端温读提速**：`/api/specs` 在磁盘状态未变、索引已热时仍恒 500ms+，SummaryIndex 签名缓存收益未兑现——落响应级复用（签名未变不重算/重序列化响应体），温读端到端 ≤200ms；`/api/overview` 304 协商路径重付签名聚合（267ms）——协商签名复用内存聚合，304 路径 ≤100ms。
- **前端打包瘦身**：`ProjectFileIcon.tsx` 从 `simple-icons` barrel 具名导入 ~40 图标，v16 不 tree-shake，整库进 projects 路由 chunk——改为不入整库的按需子集方案；构建产物 JS 传输（gzip）3.45MB → ≤1.6MB，图标所在 chunk ≤100KB gzip。
- **请求时序并行化**：`/api/specs` 目前由列表组件挂载 effect 触发，被路由 chunk 下载串行推迟 ~0.9s——改为路由级预取（数据请求与 chunk 下载并行）。
- **徽标计数轻量化**：`useOpsAlertBadge` 每次加载与 SSE 事件拉全量 `/api/alerts`（235KB）只为 `filter(choices非空).length`——新增轻量计数端点（同口径、响应体 ≤1KB），徽标管线切换到计数通道，拉取/合帧/降级轮询可靠性语义不变。
- **小项清理**：`/favicon.ico` 404 → 补 favicon；消除每次加载的 404 噪声。

非目标（Non-goals）：`/api/playgroup/summary` 404（前端在途 `add-playgroup-integration` 未合流所致，随该 SPEC 合流自然消失，本 SPEC 不做降级垫片）；同页双 `/api/stream` SSE 连接治理（涉及 useStreamEvents 共享单源重构，另行立项）；`/api/overview` 冷路径聚合成本（TTL 过期后首请求 517ms，出现频次低，温读 66ms 已达标）。

## Capabilities

### New Capabilities

- `dashboard-frontend-load-budget`: 仪表盘前端加载预算——构建产物不得包含未被消费的 simple-icons 整库质量、全站 JS 传输（gzip）预算、路由级数据预取时序契约（数据请求与 chunk 下载并行）、favicon 存在性。

### Modified Capabilities

- `dashboard-read-path-performance`: 新增温读延迟预算 requirement——`/api/specs` 签名未变时响应级复用（不重算不重序列化），温读端到端 ≤200ms（基线 441–567ms）；既有「SummaryIndex 按项目分槽锁」「get 取数同趟产出失效签名聚合」两个 requirement 语义不变。
- `dashboard-conditional-get`: 新增协商路径成本预算 requirement——304 协商的签名计算复用内存聚合（未变数据源不重付目录遍历/stat 风暴），`/api/overview` 304 端到端 ≤100ms（基线 267ms）；既有 ETag 签名源与协商通道语义不变（宁缺 304 不假 304 纪律保持）。
- `ops-alert-badge`: 「运维菜单告警徽标计数」requirement 的计数数据源从全量 `/api/alerts` 响应体改为轻量计数端点——计数口径（未处理且 choices 非空、夹具过滤、跨项目聚合）与 SSE 合帧/降级轮询/可见性补拉刷新管线不变。

## Impact

- 后端：`core/dashboard/routes/spec_routes.py`（`_get_specs` 温读响应复用）、`core/dashboard/routes/base.py`（`_sig_overview` 协商签名复用、新增 alerts 计数路由）、`core/dashboard/data/summary.py`（索引侧按需配合）。
- 前端：`core/dashboard/static/src/pages/projects/components/ProjectFileIcon.tsx`（图标子集方案）、`core/dashboard/static/src/pages/projects/list.tsx` + `core/dashboard/static/src/services/dashboard.ts`（预取）、`core/dashboard/static/src/hooks/useOpsAlertBadge.ts`（计数通道）、`core/dashboard/static/`（favicon 资产）。
- 构建产物：`core/dashboard/static/dist/` 体积结构变化（simple-icons 移出），属运行时重建产物不入库。
- API 面：新增一个轻量 GET 计数端点（`/api/alerts` 同口径），既有端点响应契约不变。
- 验证方式：curl 端到端延迟基线对比 + playwright 冷/热加载 trace 复测（`.history/` 下已有基线 trace 可对照）。

## Docs Impact

```yaml
impacted_docs: []
knowledge_pages:
  - spec/knowledge/domains/dashboard-platform/dashboard-read-path-performance.md
  - spec/knowledge/domains/dashboard-platform/dashboard-overview-cache.md
  - spec/knowledge/domains/admin-ops/ops-alert-badge.md
no_impact: 性能修复不改变任何用户可见功能与操作流程，docs/help/ 无对应能力页需更新
```
