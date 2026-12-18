## Why

dashboard 页面（尤其 SPEC 详情页）从点击到可见内容约 3s（frp 访问路径）。此前多轮优化都压在服务端取数与传输上（读路径温读已 ~100ms），但页面渲染仍被两道与数据无关的门卡住：前端以整页 `Spin` 替换页面主体等待 REST，壳层 `getInitialState` 阻塞等待 `/api/overview`；详情页挂载期还并发两个与首屏无关的重请求（712KB 的全量 SPEC 摘要只为喂切换下拉、全项目告警），在 Python 单进程 GIL 下把 82KB 的关键请求饿死（本机实测：并发时 detail 806ms 落地，去掉陪跑后 88ms）。用户已确认「页面框架立刻出现即达标，数据越快越好」，且范围是全站而非仅详情页。

## What Changes

- **全站加载模型改为「壳先出、数据后填」**：页面框架（标题栏、卡框、页签条、表头、筛选器）与数据无关、首帧渲染；占位以 `data === null` 为唯一键（不以 `loading` 标志为键），数据落地后经与 SSE 更新同一条 `setState` 路径原位填充。新增共用骨架预设组件（antd `Skeleton`），七条路由（概览/列表/详情/运维/指挥中心/配置/帮助）逐页去除整页 `Spin` 门；帮助页已是 Skeleton 作参照、列表页已合规仅纳入守卫。
- **壳层不阻塞**：`getInitialState` 同步返回空项目集，`/api/overview` 移到布局层后台拉取后 `setInitialState` 填充侧栏菜单。
- **详情页请求卫生**：SPEC 快速切换下拉改为**首次展开时**才请求 `GET /api/specs?project=`（按项目缓存 30s stale-while-revalidate），**箭头常驻**（退役「仅有当前一个 SPEC 不显示箭头」契约，单 SPEC 展开显示「无其他 SPEC」空态）；`/api/alerts` 延后到主体详情落地后发射；壳级预取 `useSpecsPrefetch` 发射条件收窄到列表页目标（直达详情路由不再产生无人消费的 712KB 请求）。
- **守卫**：Playwright 行为级场景（挂起全部 `/api/**`，断言每页框架已出、无假空态、无可用数据依赖按钮）+ 页面源码结构级直测，防回潮到整页 Spin。
- **不变**：SSE 协议与消费点（`useStreamEvents`、`applyDetail`、`appliedSeq`、`scheduleRePull`、列表页 patch 队列与 `loadSeq` 守卫）零改动；服务端零改动；不改用 `/api/alerts?project=`（该分支口径不同、会退化裁决下拉）。

## Capabilities

### New Capabilities

- `dashboard-shell-first-loading`: 仪表盘全站「壳先出、数据后填」加载模型——壳层 `getInitialState` 不阻塞、页面主体禁整页 Spin 门、占位以数据缺失为键、共用骨架预设、反目标硬约束（无假空态/数据依赖控件不可操作/布局不跳）、行为级与源码级守卫；含概览/运维/指挥中心/配置四页的逐页占位要求。

### Modified Capabilities

- `dashboard-frontend-load-budget`: 「路由数据预取时序」的发射条件由「跨域进入列表页域」收窄为「跨域进入列表页目标」——目标路径带 `:spec` 段（直达详情）时不发射；域判定与 TTL/取即删/既有守卫语义不变。
- `v3-spec-detail-page`: 整页 `Spin` 门移除为槽级骨架（标题栏/页签条首帧渲染、数据依赖按钮随槽不渲染、SPEC 切换时复位骨架）；告警请求延后到主体落地后；SSE 先于 REST 落地的交错沿用既有 `appliedSeq` 守卫；「从列表进入详情」场景中「不出现占位内容」澄清为「不出现建设占位页，数据未到时为骨架」。
- `spec-detail-quick-switch`: 下拉箭头由「存在其他 SPEC 才展示」改为**常驻**；数据由挂载期拉取改为**首次展开时按需拉取**（按项目缓存 30s stale-while-revalidate）；接口失败由「箭头不展示」改为「面板内空态、箭头保留」。

## Impact

- 前端 `core/dashboard/static/src/`：`app.tsx`（getInitialState / 布局层后台拉取）、新增 `components/PageSkeleton.tsx`、`pages/projects/detail.tsx`（门/下拉/告警时序）、`pages/overview/index.tsx`、`pages/overview/components/IntroduceRow.tsx`（数值 tile 缺口显「—」改造）、`pages/activities/index.tsx`、`pages/activities/components/ChainPanel.tsx`（链路页签占位改造）、`pages/command-center/{ScreenStates,OrgGrid,PipelineBoard,ExecutionLedger}.tsx`、`pages/settings/components/{UpdatePanel,SuggestedImprovementsPanel}.tsx`、`hooks/useSpecsPrefetch.ts`、`locales/{zh-CN,en-US}.ts`（「无其他 SPEC」文案）。
- 测试：`core/dashboard/static/tests/` 新增源码结构守卫直测；验证 web 场景新增挂起式行为场景；既有预取场景更新。
- 知识页：`dashboard-frontend-load-budget.md`、`spec-detail-quick-switch.md`、`spec-detail-page.md` 契约同步；`_domain.md` 登记新能力页；新增 `dashboard-shell-first-loading.md`。
- 服务端：零改动。SSE 协议：零改动。构建产物体积：骨架用 antd 既有组件，不引新依赖，冷加载 ≤1.6MB gzip 预算不变。
- 设计真相源：`docs/superpowers/specs/2026-12-18-dashboard-shell-first-loading-design.md`（用户已批准，含实测证据与逐页改动清单）。

## Docs Impact

```yaml
impacted_docs: []
knowledge_pages:
  - spec/knowledge/domains/dashboard-frontend/dashboard-frontend-load-budget.md
  - spec/knowledge/domains/dashboard-frontend/spec-detail-quick-switch.md
  - spec/knowledge/domains/dashboard-frontend/spec-detail-page.md
  - spec/knowledge/domains/dashboard-frontend/_domain.md
no_impact: 加载态呈现（骨架替代整页 Spin）与切换下拉按需化不改变任何用户操作流程，docs/help/ 无描述加载态或切换箭头的段落；帮助页本身零改动
```
