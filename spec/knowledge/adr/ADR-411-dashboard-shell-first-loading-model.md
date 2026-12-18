# ADR-411：dashboard 全站加载模型为「壳先出、数据后填、占位以数据缺失为键」

date: 2026-12-19
status: accepted

## Context

dashboard（umi 4 / React 18 / antd SPA + Python 单进程 ThreadingHTTPServer 后端）页面从点击到可见内容约 3s（frp 路径）。服务端读路径已优化至温读 ~100ms，剩余延迟在三处与数据无关的等待：壳层 `getInitialState` await `/api/overview` 阻塞整站挂载；多个页面以整页/整屏/整页签 `Spin` 替换主体，框架也不出现；SPEC 详情页挂载期并发两个与首屏无关的重请求（712KB 全量摘要 + 全项目告警），在 GIL 下把 82KB 关键请求饿死（并发 806ms vs 去除后 88ms）。用户定调：页面框架立刻出现即达标，数据越快越好。

## Decision

全站统一「壳先出、数据后填」加载模型：`getInitialState` 同步返回空项目集，`/api/overview` 移到布局层后台拉取后 `setInitialState` 填充（挂载点必须在布局层内——`rootContainer` 位处 umi model provider 之外拿不到 `setInitialState`）；每条路由的页面框架（标题栏、卡框、页签条、表头、筛选器）与数据无关首帧渲染，占位判定以 `data === null` 为唯一键（`loading` 只作内联提示），数据落地后经与 SSE 更新同一条 `setState` 路径原位填充。否决两个替代方案：保留 await 但把 `loading.tsx` 做成壳（umi 在 initialState 未决时不挂载路由树，内容区框架无法先出）；SSE 推首屏数据（服务端就绪时刻与字节量不变，却需新增订阅/快照协议与错误语义）。骨架用 antd `Skeleton` 静态形态（不传 `active`），经共用预设 `PageSkeleton` 复用；硬约束为占位期无假空态、数据依赖控件不可用（槽级骨架下不渲染）。详情页请求卫生随模型固化：切换下拉首次展开按需拉取（按项目 30s 缓存）、告警延后到 `detail` 首次非空、壳级预取收窄到列表页目标。行为级（挂起 `/api/**` 的 Playwright 场景）+ 源码结构级双守卫防回潮。

## Consequences

后续任何新增 dashboard 页面/路由必须遵循本模型（框架首帧、禁整页 Spin、`data === null` 占位键、静态骨架、无假空态），回潮会被守卫拦截——新页面不再是「想不想做骨架」的自由裁量。代价：冷启动侧栏项目菜单约 0.5s 为空、`/projects` 裸路径占位页先行（均稍后填充）；数据依赖控件在数据到达前不可操作；SSE 先于 REST 落地的交错依赖既有 `appliedSeq` 守卫收敛；弹窗与按需页签内部保留 Spin 作为显式动作反馈的豁免面。
