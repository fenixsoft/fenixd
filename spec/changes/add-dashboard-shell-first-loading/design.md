## Context

dashboard 是 umi 4 / React 18 / antd 的 SPA（`core/dashboard/static/`），后端为 Python `ThreadingHTTPServer` 单进程（GIL 下并发请求排队序列化）。数据模型：首屏 REST（`request()` 封装带 ETag/304），此后 SSE `/api/stream` 增量驱动（`useStreamEvents` 单源 hook）+ 2s refresh 心跳 + 30s 轮询兜底。

页面从点击到可见内容约 3s（frp 路径）。此前 fix-dashboard-page-load-performance 等多轮优化已把服务端读路径压到温读 ~100ms，剩余时间不在取数，而在三处与数据无关的等待：

1. **壳层阻塞**：`app.tsx` `getInitialState` `await getOverview()`（frp ~0.5s），未返回前整站只有 `loading.tsx` 启动环。
2. **渲染层整页门**：详情页 `if (loading) return <Spin>`、概览 `renderBody` 首分支整卡 Spin、运维两处页签体 Spin、指挥中心 `ScreenLoading` 整屏 Spin、配置两面板 Spin——数据未到前页面框架也不出现。
3. **详情页陪跑请求**：挂载即并发 `getSpecs(name)`（712KB 明文，只为喂「快速切换」下拉）与 `getAlerts()`（全项目，前端再过滤），在 GIL 下把 82KB 的关键 `getSpecDetail` 饿死——本机实测并发时 806ms 落地、去掉两者后 88ms。另壳级预取 `useSpecsPrefetch` 对「直达详情路由」也发射 712KB 而产物无人消费。

用户已确认：**页面框架立刻出现即达标，数据越快越好；`/api/specs?project=` 不在进入详情页时自动调用、改点击切换时调用（可容忍 0.5–1s）；范围是全站所有页面。** 完整诊断证据与逐页改动清单见 `docs/superpowers/specs/2026-12-18-dashboard-shell-first-loading-design.md`（用户批准的设计真相源）。

设计约束以仓库根 `DESIGN.md`（界面设计宪法）为准：静态渲染红线（禁 CSS animation/transition）、null 口径红线（数值缺口显示「—」）、配色单源红线（theme.ts）、Bento 磁贴 12px 圆角。本设计无偏离宪法的条款。

## Goals / Non-Goals

**Goals:**

- G1 应用内导航到任一页面：标题栏、卡框、页签条、表头、筛选器等框架不等任何 API 即可见；数据区以可辨识占位呈现，数据落地后原位填充。
- G2 冷加载：侧栏 + 标题栏 + 内容区框架不等 `/api/overview`。
- G3 详情页关键数据更快落地：挂载期无 `getSpecs`、`getAlerts` 退出争用窗口、直达详情不触发无人消费的预取。
- G4 统一模式 + 守卫，防新页面回潮到整页 Spin。

**Non-Goals:**

- 不改 SSE 协议（不加订阅/快照推送）、不改各页 SSE 消费点与守卫；不改服务端取数、缓存、端点。
- 不做 stale-while-revalidate 页面数据缓存、路由 chunk 预取、`/api/specs` 载荷瘦身（后续）。
- 弹窗/按需页签内部（SpecDocModal、ArchitectureTab、ProjectHomeTab 等）保留现有 Spin：显式打开的动作转圈合理。
- 帮助页（已是 Skeleton）与列表页（已是表格 loading 覆盖层 + 移动端 antd List 骨架）零改动，仅纳入守卫。

## Decisions

### D1 壳层：`getInitialState` 同步返回，overview 后台填充

`getInitialState` 同步返回 `{ projects: [] }`；`getOverview()` 移到**布局层组件**的 effect 内后台拉取，返回后 `setInitialState({ projects })`。挂载点 MUST 在布局层组件内（layout effect）——`rootContainer` 位于 umi model provider 之外（合成序 dataflow→outer→rootContainer），拿不到 `setInitialState`。

*替代方案*：保留 await 但把 loading.tsx 做成壳——否决，umi 在 initialState 未决时不挂载路由树，内容区框架无法先出。

*影响面*（均为稍后填充，可接受）：侧栏「项目」子菜单冷启动约 0.5s 内为空；`/projects` 裸路径在 projects 到达前显示既有占位页（既有 replace 重定向逻辑不变）；运维页项目选择器空期无项；概览页自身 `load()` 与后台拉取在冷加载时重复一次（服务端 `/api/overview` 有 2s TTL 单槽缓存，可接受；复用启动 promise 为可选优化）。

### D2 全站规则：占位以 `data === null` 为键，框架首帧渲染

1. 页面主体 MUST NOT 因数据未到而早返回整页/整屏/整页签的 Spin；框架与数据无关，首帧渲染。
2. 占位判定以 `data === null` 为唯一键；`data !== null` 时始终渲染数据（后台刷新不加占位）；`loading` 只用于内联提示（表格覆盖层、按钮 spinner）。
3. 首载失败：`error && data === null` 时在数据区原位渲染错误 Alert + 重试；`data !== null` 时后台刷新失败维持各页既有「静默保留旧视图」口径。
4. 占位用 antd `Skeleton` **静态形态（不带 `active`）**，几何贴近终态；数值指标缺口显示「—」（null 口径红线），表格用 antd `loading` 覆盖层。共用预设 `components/PageSkeleton.tsx`（cards / descriptions / table-rows / timeline 等）供各页复用，避免七页七套。
5. 硬约束：数据未到期间 MUST NOT 出现「暂无告警」「共 0 个 SPEC」「暂无运维记录」等假空态；数据依赖的操作控件 MUST NOT 可用（槽级骨架下即「不渲染可用按钮」）；布局不跳。

*替代方案*：SSE 推首屏数据——否决，服务端就绪时刻与字节量不变（同计算、同链路），却需新增订阅/快照协议、错误语义与连接抖动处理；REST 填充与 SSE 更新本就走同一条 `setState` 路径。

*逐页*：
- 详情 `detail.tsx`：删 `if (loading) return <Spin>`；`detail === null` 时标题栏照常（name/spec 来自路由）、顶部卡栈每卡槽静态骨架、页签条渲染（计数徽标缺省不显示）、当前页签体骨架；错误分支改 `error && detail === null` 原位 Alert。**卡片槽级**包裹（`detail ? <Card/> : <Skeleton/>`），子组件契约保持接收非空 `detail`，MUST NOT 把 `SpecDetail | null` 下沉到十几个子组件逐处判空。SPEC 切换（同实例不重挂载）时 `detail`/`error` 复位 `null`（骨架重现），`ModeTag` 随槽隐藏。
- 概览：`renderBody` 首分支改为 `IntroduceRow` 以 `totals=null` 渲染（数值「—」）+ `ProjectTable` loading 覆盖层。`IntroduceRow.tsx` 现状各数值 tile 为 `totals.spec_count ?? 0` 语义（显 0）且 `totals` prop 类型不可空（传 null 抛错），MUST 同步改造：`totals` 类型放宽为可空、数值缺口显「—」不显 0。
- 运维：告警/记录两处页签体 Spin 改骨架（告警页签 `AlertPanel` 的 `loading && !alertsData` 门、记录页签 `renderAutoPane` 的 `loading && !data` 门），页签条/选择器/过滤照常。链路页签 `ChainPanel` 不在两处 Spin 之列，但其既有形态为 `<Spin spinning>` 包裹 + 遮罩下照常渲染「链在办（0）」计数标题与 `Empty`「暂无链在办」空态——API 挂起时 DOM 文本仍在，违反假空态红线与守卫断言，MUST 一并改造：数据未到（chain 数据 `null`）时签体渲染骨架，空态/计数分支仅数据已到后渲染。
- 指挥中心：`ScreenLoading` 改为「屏幕框架 + 卡片骨架」（org/pipeline/ledger 三变体：分区标题/列头照常，卡片位骨架），KPI 条沿用「—」。
- 配置：`UpdatePanel`/`SuggestedImprovementsPanel` 面板内骨架；左菜单/分区框架已先行渲染（`useGatedFormPanel` 按需门控），保持。

### D3 请求卫生（详情页）

1. **下拉按需 + 箭头常驻**：`getSpecs(name)` 移到下拉首次展开时发射；`▾` 一律渲染（退役「仅有当前一个 SPEC 不显示箭头」契约）；项目无其他未归档 SPEC 时面板内显示「无其他 SPEC」空态（intl zh/en 双登记）；失败沿用静默空列表口径（与空态共用渲染）。缓存：模块级 `Map<project, { list, ts }>`，会话期存活；展开时有缓存立即渲染、超过 30s 后台重校验原地更新，无缓存才 loading；不做 SSE 失效。
2. **告警退出争用窗口**：`getAlerts()` 改为 `detail` 首次非空后发射一次（判定以 `detail !== null` 为键，SSE `applyDetail` 先到同样触发）；**不改用 `?project=`**——该分支返回项目全部记录、不带 `project` 字段、不注入 `choices`，会使裁决下拉退化为「知道了」形态。
3. **壳级预取收窄**：`useSpecsPrefetch.maybeLaunchPrefetch` 目标路径带 `:spec` 段时不发射（`inProjectsArea` 域判定不变）；知识页契约措辞同步（原文即「切换进列表页时发射」）。
4. 其余伴随请求（playgroup/summary、config、spec-doc，4–33ms）保留挂载期并发。

### D4 守卫

- **行为级（承重）**：Playwright web 场景——路由拦截把 `/api/**` 全部挂起（不响应），从概览页导航到 7 条路由，断言：① 标题栏与至少一个骨架元素已出现；② 不存在「内容区唯一子节点为 Spin」形态；③ 页面文本不含假空态文案；④ 无可用数据依赖按钮。详情页覆盖两条进入路径（列表行点击、域外直达）。再放行 API，断言数据填充。网络时序断言（挂载期无 `/api/specs?project=`、`/api/alerts` 晚于主体详情数据落地（`detail` 首次非空，REST 或 SSE 任一通道写入；正常 REST 先到时序下等价于晚于 `getSpecDetail` 响应完成）、展开下拉后才出现 `/api/specs?project=`）为确定性硬门。挂起式断言不依赖机器快慢。
- **源码结构级（辅助）**：`static/tests/` 直测对 `src/pages/*/index.tsx` 与 `detail.tsx` 页面组件主体做正则，禁止 `if (loading…) {` 块内直接 `return (` 一个不含骨架的 Spin（best-effort；行为级为准）。

### D5 SSE 语义显式不变

`useStreamEvents` 各消费点、`applyDetail` JSON 判等、`appliedSeq` 时序守卫、`scheduleRePull` 补偿、列表页 patch 队列与 `loadSeq` 守卫、运维页/徽标/QualityTab 降级轮询：零改动。新交错：Spin 门移除后 SSE `detail` 可能先于 REST 落地——`applyDetail` 填入、骨架消失，随后 REST 被 `appliedSeq` 守卫丢弃并 `scheduleRePull`，均为既有行为， MUST 在场景中验证。

## Risks / Trade-offs

- [R1 `detail.tsx` 2588 行 null 穿透抛错白屏] → 槽级条件渲染为主、子组件契约不变；行为场景覆盖；React 错误边界兜底留痕。
- [R2 数据到达布局跳动] → 骨架几何贴近终态（固定行数/卡片尺寸）；表格用覆盖层而非骨架行。
- [R3 冷启动 `initialState.projects` 短暂为空] → 三个消费面均为稍后填充，D1 已列明；`ProjectsPage` 占位→重定向为既有行为。
- [R4 配置页表单在 config 到达前可编辑、被回填覆盖] → 既有 `useGatedFormPanel`/`useSectionBackfill` 已含序列化比较回填；实现时 MUST 核实「用户已编辑字段不被覆盖」，不能保证则首载期表单区 `disabled`。
- [R5 行为守卫时间断言抖动] → 「API 挂起期间骨架已出现」确定性断言，时间阈值仅作上限。
- [R6 告警延后后 SSE 先落地的交错下「主体已落地」判定悬空] → 判定以 `detail !== null`（任一通道写入）为键，不以 REST `loading` 收口为键。
- [R7 预取收窄后有隐性消费方依赖「直达详情也预取」] → 全仓 `takeSpecsPrefetch` 消费方仅 `list.tsx` 一处（已核）；既有预取场景重跑；知识页契约同步。
- [取舍：frp 路径 ≤1.0s 为目标值非门] → 依赖外部隧道，MUST NOT 进自动化门；交付前手工探测 3 次取中位数记入验证报告，隧道不可达记「未测」。

## Migration Plan

纯前端改动，无数据/配置迁移，服务端零改动。`pnpm build` 重建 dist 后刷新页面即生效（hash 路由不重载文档，验证须整页 reload）。回滚 = 回退本 SPEC 提交。灰度面：无（单实例 dashboard）。

## Open Questions

无待用户裁决项。实现期可自行决定：`PageSkeleton` 预设集合与各页映射；页签条 `detail === null` 时计数徽标形态；壳层后台拉取的布局层挂载组件与概览页是否复用启动 promise；告警延后的 effect 形态；行为场景文件落点与移动端视口是否同场景；列表页移动端卡片骨架形态。

观察项（不在本期）：帮助页既有 `<Skeleton active>` 为存量宪法偏离，是否收敛由用户另行裁决。
