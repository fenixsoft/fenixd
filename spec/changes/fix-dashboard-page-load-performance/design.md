# Design — fix-dashboard-page-load-performance

## Context

Playwright/CDP 实测（2026-12-04，trace 存 `.history/trace_*.json` 可复现）：SPEC 列表页冷加载数据可看 ~2.7s（JS 3.45MB gzip，chunk 863 = simple-icons 整库 2.2MB gzip/5.3MB raw）；热加载静态资源全命中后仍 ~1.5s 才可用，被后端钉死：`/api/specs` 恒 441–567ms（657KB / 622 spec）、`/api/overview` 304 协商 267ms、`/api/alerts` 全量 235KB 每次加载重拉只算红点数。相关既有能力契约：SummaryIndex 分槽锁与同趟签名（dashboard-read-path-performance）、表驱动/同趟双通道协商（dashboard-conditional-get）、徽标口径与刷新管线（ops-alert-badge）。知识页 `spec/knowledge/domains/dashboard-platform/dashboard-read-path-performance.md`、`dashboard-overview-cache.md` 已读，本设计不与其冲突。

## Goals / Non-Goals

**Goals**：温读 `/api/specs` ≤200ms；`/api/overview` 304 ≤100ms；构建 JS（gzip）3.45MB → ≤1.6MB、图标 chunk ≤100KB；`/api/specs` 请求与路由 chunk 并行；徽标计数走 ≤1KB 轻量端点；favicon 200。
**Non-Goals**：`/api/playgroup/summary` 404（在途 add-playgroup-integration 合流即消失）；双 SSE 连接治理（另行立项）；`/api/overview` 冷路径聚合成本（TTL 过期首请求 517ms，频次低）；徽标刷新管线语义（合帧/降级轮询/可见性补拉全部保持）。

## Decisions

**D1 `/api/specs` 温读响应级复用（锚定既有失效签名契约）**
现状矛盾：签名缓存「免重扫」的收益没兑现为端到端延迟——温读仍在每请求重付摘要下游成本（嫌疑面：per-spec 质量门禁合成 `core/dashboard/data/quality_gates.py:424`、归档 title 读取 `core/dashboard/data/spec_docs.py:289`、657KB 序列化；**进入实现先做一次性 warm-path profile（cProfile 单测采样）定位真实成本中心，再对症下沉**）。机制：在项目槽内新增「签名 → 最终响应产物（含门禁合成结果与序列化字节）」缓存层；进入 handler 先做廉价探针（复用 `invalidation_signature()` 同键集 stat 扫描——622 spec 目录 stat 为 ms 级，不是成本中心），探针未变 → 直接复用缓存字节附当前 ETag；探针翻变 → 走既有 `get_with_signature()` 全趟并回填缓存。**选择槽内签名锚定而非 TTL**：TTL 会周期性重付 500ms 且引入陈旧窗口；签名锚定与 SummaryIndex 失效契约同构（宁缺不假），正确性场景（翻变即重建）可机械测试。落点 `core/dashboard/routes/spec_routes.py`（`_get_specs` 自含 handler，fix-specs-api-latency D1 同位置）+ `core/dashboard/data/summary.py`（槽内缓存容器）。

**D2 `/api/overview` 协商签名复用内存聚合**
`_sig_overview`（`core/dashboard/routes/base.py:83`）现为每请求全量重聚合（267ms）。改法：有 SummaryIndex 覆盖的组件（STATE/spec/runs 签名）直接复用索引内存产物（跨项目聚合各项目槽内已缓存签名，不重扫）；registry 与探针 memo 组件维持既有 TTL memo。假 304 防线：复用的槽内签名本身随失效键翻变而翻变（与 D1 同一契约），「runs 新增 → 200」场景守卫。

**D3 simple-icons 改本地 vendored 子集**
候选：deep import（`simple-icons` v16 的 per-icon 入口形态不稳定，依赖其打包内部结构）／构建期 plugin 强制 tree-shake（umi/max 构建链定制成本高）／**本地 vendored 子集（选定）**——把 ProjectFileIcon 实际使用的 ~40 个图标 `{path,hex,title}` 生成到独立模块 `core/dashboard/static/src/pages/projects/components/projectFileIcons.ts`（生成脚本存 `core/dashboard/static/scripts/gen-project-file-icons.mjs`，从 node_modules 提取、注明 CC0 许可与再生成方式），`ProjectFileIcon.tsx` 改引本地模块，依赖从该 chunk 彻底消失。视觉断言场景兜底升级漂移风险。

**D4 列表数据壳级预取**
umi/max 无 remix 式 route loader；选择**壳级预取 hook**：新增 `core/dashboard/static/src/hooks/useSpecsPrefetch.ts`（模块级 in-flight promise 缓存，**仅当路由切换的目标页为 SPEC 列表页时**发射 `getSpecs(activeProject)`——其余路由导航不触发预取，避免无关页面导航也重拉全量 657KB 响应；`activeProject` 与 `list.tsx` 同源取自路由 query 解析），`app.tsx` 布局层挂载；`list.tsx` 挂载 effect 优先消费预取 promise（未就绪则 await、已就绪零等待），既有 loadSeq 迟到丢弃守卫与 SSE patch 语义原样保持——预取只替换数据源获取时机，不新建状态机。备选（菜单 onClick 直接触发）被否：入口分散、hover 也该预取，路由事件单点覆盖。

**D5 徽标轻量计数端点**
新增 `GET /api/alerts/count`（`core/dashboard/routes/base.py`，与 `_get_alerts` 同源解析 admin_alerts.json：跨项目聚合、夹具过滤、未处理且 choices 非空），响应 `{"count": n}` ≤1KB；不加 ETag（1KB 体协商无收益）。`services/dashboard.ts` 增 `getAlertsCount`，`useOpsAlertBadge.refresh` 切换之；服务端单测锚定口径等价（同 fixture 下 count == 全量 filter 结果）。

**D6 favicon**
`core/dashboard/static/public/favicon.svg` 已存在但浏览器默认请求 `/favicon.ico` 落空——在 `public/` 增补真实 `favicon.ico`（umi 构建直出 dist 根，既有静态服务即 200），umi 4 系无 index.html 模板（`config/config.ts:10` 注释明示），如需 `/favicon.svg` link 声明可经 config.ts `favicons` 配置可选补充，非本任务必做项。

## Risks / Trade-offs

- [签名复用引入假缓存/假 304] → 复用键与 SummaryIndex 失效键同构同源（宁缺不假纪律）；「STATE 翻变即重建」「runs 新增即 200」机械场景守卫；温读 ETag 与 `invalidation_signature()` 等值守卫测试防两套结构漂移。
- [vendored 图标随 simple-icons 升级漂移] → 生成脚本入库可随时再生成；渲染面 DOM 断言场景兜底。
- [预取与切项目竞态] → 全部复用 list.tsx 既有守卫（loadSeq、防抖节拍、迟到丢弃），预取层无自有状态。
- [温读 profile 发现成本中心不在嫌疑面] → D1 的下沉机制对任意成本中心成立（签名不变即复用最终产物），profile 只决定要不要额外下沉中间层；预算由场景验收兜底。
- [构建体积验证依赖构建环境] → worktree 内 `pnpm build` 可跑（node_modules 在库外按既有 provision 流程可用）；gzip 统计以 dist 产物为准。

## Migration Plan

无数据迁移。单分支实现、合流即生效（daemon 重启后新路由/缓存生效；前端经构建产物发布）。回滚 = revert 合流 commit；温读缓存为进程内存态，回滚无残留。dist 为运行时重建产物，不入库不迁移。

## Open Questions

无阻塞项。simple-icons deep import 可行性未验证——已用 D3 vendored 方案规避，不依赖该验证。
