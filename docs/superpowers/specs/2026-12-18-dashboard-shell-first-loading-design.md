# Dashboard 全站「壳先出、数据后填」加载模型设计

> 状态：已批准并实施完成（SPEC add-dashboard-shell-first-loading 全任务落地，2026-12-18 实现轮自证探针五断言全绿：7 路由挂起标题栏+占位可见/无整页 Spin 门/无假空态、M2 时序挂载期无 /api/specs?project= 且 /api/alerts 晚于主体详情且展开下拉后才请求、冷加载 JS 1.21MB gzip ≤1.6MB 预算）
> 范围：`core/dashboard/static/`（前端，含壳级预取 `useSpecsPrefetch.ts` 的发射条件收窄）；后端零改动；同步更新知识页 `dashboard-frontend-load-budget` 的预取契约措辞
> 前置：fix-dashboard-page-load-performance（读路径/ETag/预取/体积预算，已落地）、add-dashboard-incremental-data（SSE 增量模型，不动）
> 实现注记（与 §7.2 预留决定的落地对照）：布局层挂载组件=app.tsx OverviewProjectsSync 经 layout childrenRender；告警延后=alertsLaunchedRef 一次键 effect；org 屏分区标题为花名册派生数据面，骨架变体以标题位骨架条呈现；行为级场景由验证链 web 场景承担，run 内以挂起式自证探针承证（.fenix/verify-evidence/add-dashboard-shell-first-loading/）；SuggestedImprovementsPanel 现状已无面板级 Spin（表格覆盖层形态合规），仅补初载 loading=true 首帧与空态占位期抑制

## 1. 动机

dashboard 页面（尤其 SPEC 详情页）从点击到可见内容约 3s（frp 访问路径）。此前多轮优化都在**服务端取数与传输**上做文章，读路径已压到温读 ~100ms。本轮换问题：**页面渲染是否必须等数据？** 答案是不必——用户已确认「页面框架立刻出现即达标，数据越快越好」。

原始设想是「数据经 SSE 推送填充」。经诊断，瓶颈不在传输通道（SSE 与 REST 推同样的字节、等服务端同样的计算），而在**渲染层的整页 Spin 门**与**详情页的陪跑请求**。SSE 维持其现有角色（首屏之后的增量更新通道），首屏数据仍走 REST，填充走与 SSE 更新同一条 `setState` 路径。

## 2. 现状诊断（证据）

访问路径 `http://home.icyfenix.cn:8787`（frp，响应已 gzip）。本机 headless Chromium 点击行 → 详情内容 1054ms；frp 下约 3s。

### 2.1 详情页挂载即并发 6 请求，两个与首屏无关却最重

| 请求 | 本机单发 | 说明 |
|---|---|---|
| `GET /api/specs/<spec>?project=` | ~70–90ms | **首屏真正需要** |
| `GET /api/specs?project=`（全部摘要） | ~100–350ms，响应 712KB 明文 | 仅为标题栏「SPEC 快速切换」下拉的选项名（`detail.tsx` 「下拉快速切换数据源」effect） |
| `GET /api/alerts`（全项目） | ~210–290ms，wire 37KB gz | 拉全部项目告警后前端按 project+spec 过滤；只喂顶部告警信息条。`?project=` 分支口径不同（全记录、无 project 字段、无 choices 注入），不采用（见 D3.2） |
| playgroup/summary、config、spec-doc | 4–33ms | 轻量，保留 |

**GIL 争用实测**（本机，Python 单进程 ThreadingHTTPServer）：6 请求并发时 detail **806ms** 落地；去掉 `specs`+`alerts` 后 **88ms**。差 9 倍——陪跑请求在服务端排队序列化，把 82KB 的关键请求饿死。

### 2.2 渲染层的整页门

| 位置 | 形态 |
|---|---|
| `app.tsx` `getInitialState` | `await getOverview()`（frp ~0.5s）未返回前整站只有 `loading.tsx` 启动环 |
| `pages/projects/detail.tsx` `if (loading) return <Spin>` | 整页替换为转圈 |
| `pages/overview/index.tsx` `renderBody` `if (loading && !data)` | KPI 卡 + 项目表整体替换为一张转圈卡 |
| `pages/activities/index.tsx` 两处 `if (loading && !data)` | 页签体替换为转圈（注释明示目的：防闪「暂无告警」空态——方向对，手段可换骨架） |
| `pages/command-center/*` `if (!data) return <ScreenLoading>` | 三屏共用，整屏转圈 |
| `pages/settings/components/{UpdatePanel,SuggestedImprovementsPanel}.tsx` | 面板级转圈 |
| `pages/projects/list.tsx` | 已是表格 `loading` 覆盖层（表头/筛选可见）——**基本合规**，仅需核实移动端卡片流 |
| `pages/help/index.tsx` | 已用 antd `Skeleton`（三态结构可参照；其 `active` 微光为存量宪法偏离，不在本期范围） |

### 2.3 其它事实

- 路由 chunk 很小（detail 27KB gz / list 63KB gz），首访下载不是瓶颈。
- 列表页已有壳级预取 `useSpecsPrefetch`（`history.listen` 跨域发射、TTL 10s、取即删）——但其发射条件对 `/projects/:name/:spec` 直达目标也发射，产物无人消费（`maybeLaunchPrefetch` 只判域不判 `:spec` 段），见 D3.3。
- 详情页 SSE 填充通道 `applyDetail`（JSON 判等 + `appliedSeq` 时序守卫）**不经 loading**，已经具备「静默原位填充」能力。

## 3. 目标 / 非目标 / 反目标

**目标**
- G1 应用内导航到任一页面：标题栏、卡框、页签条、表头、筛选器等**框架**不等任何 API 即可见；数据区以可辨识的占位呈现，数据落地后原位填充。
- G2 冷加载：侧栏 + 标题栏 + 内容区框架不等 `/api/overview`。
- G3 详情页关键数据更快落地：去掉挂载期的 `getSpecs` 与全量 `getAlerts`。
- G4 统一模式 + 守卫，防新页面回潮到整页 Spin。

**非目标**
- 不改 SSE 协议（不加订阅/快照推送）；不改服务端取数与缓存。
- 不做 stale-while-revalidate（回访先用旧数据）——见 §9 后续。
- 不做路由 chunk 预取、`/api/specs` 载荷瘦身——见 §9。
- 弹窗/按需页签内部（SpecDocModal、ArchitectureTab、ProjectHomeTab 等用户显式打开的面）保留现有 Spin——打开弹窗是显式动作，转圈合理。**作者裁定**。

**反目标（做到了也算失败）**
- A1 数据未到期间出现「自信的空态」：「暂无告警」「共 0 个 SPEC」「暂无运维记录」等文案绝不能在 `data === null` 时渲染。
- A2 数据到达时布局大跳（骨架几何严重偏离终态）。
- A3 数据缺失期可操作：依赖数据的按钮（状态变更、集成验证、清除告警等）必须 disabled。
- A4 破坏既有 SSE 更新语义：`applyDetail` 判等、`appliedSeq` 守卫、各页迟到响应守卫、`loadSeq` 币值守卫一律原样。

## 4. 设计

### D1 壳层：`getInitialState` 不阻塞

`app.tsx` `getInitialState` 改为同步返回 `{ projects: [] }`；`getOverview()` 移到壳层后台启动，返回后 `setInitialState({ projects })`。挂载点 **MUST 在布局层组件内**（layout effect）：`rootContainer` 位于 umi model provider 之外（合成序 dataflow→outer→rootContainer），拿不到 `setInitialState`。

影响面（均为「稍后填充」，可接受）：
- 侧栏「项目」子菜单由 `menuDataRender` 读 `initialState.projects`：冷启动约 0.5s 内为空，随后填充。
- `/projects` 裸路径：`ProjectsPage` 已在 `projects` 变化时 `history.replace` 到首项，空期显示既有占位页。
- 运维页项目选择器 `projectOptions`：空期下拉无项，随后填充。
- 概览页自身 `load()` 与后台启动的 `getOverview` 在冷加载时会重复一次；服务端 `/api/overview` 有 2s TTL 单槽缓存，重复成本低。实现者可让概览页复用启动 promise（同 `takeSpecsPrefetch` 取即删语义），非必须。

### D2 页面：去整页门，占位以「数据缺失」为键

**规则（全站）**
1. 页面主体 MUST NOT 因数据未到而早返回整页/整屏/整页签的 Spin；框架（标题栏、卡框、页签条、表头、筛选器、分区标题）与数据无关，首帧渲染。
2. 占位判定以 **`data === null`** 为唯一键，不以 `loading` 标志为键。`data !== null` 时始终渲染数据（后台刷新不加占位）；`loading` 只用于内联提示（表格覆盖层、按钮 spinner、局部 `Spin size="small"`）。
3. 首载失败：`error && data === null` 时在数据区原位渲染错误 Alert + 重试入口（沿用各页既有错误文案）；`data !== null` 时的后台刷新失败维持各页既有「静默保留旧视图」口径。
4. 占位形态统一用 antd `Skeleton`，**MUST 静态（不带 `active`）**——遵守 `DESIGN.md` 静态渲染红线（禁 CSS animation / transition，数据更新走重渲染不走动画）；几何贴近终态；共用预设见下。数值指标类缺口按 null 口径红线显示「—」（KPI 卡数值不画骨架块）。设计约束以 `DESIGN.md` 为准；本设计无偏离宪法的条款。
5. 反目标 A1/A3 为硬约束。

**共用骨架预设**：新增 `src/components/PageSkeleton.tsx`，导出少量预设（如 `cards`（N 张 Bento 卡）、`descriptions`、`table-rows`、`timeline`），各页复用，避免七页七套骨架。预设集合由实现者按各页终态几何定。

**逐页改动**

| 页面 | 现门 | 改法 |
|---|---|---|
| SPEC 详情 `detail.tsx` | `if (loading) return <Spin>` | 删除该门。`detail === null` 时：标题栏照常（`name`/`spec` 来自路由，已独立）；顶部卡栈每卡槽渲染 `Skeleton`；页签条渲染（计数徽标缺省不显示）；当前页签体渲染对应骨架；数据依赖操作按钮 disabled。错误分支改为 `error && detail === null` 原位 Alert。**卡片槽级**包裹（`detail ? <Card/> : <Skeleton/>`），不在散落的 `detail.` 解引用点逐个加 `?.`。 |
| 概览 `overview/index.tsx` | `renderBody` 首分支整卡 Spin | `IntroduceRow` 以 `totals=null` 渲染骨架统计卡；`ProjectTable` 以 `loading` 覆盖层渲染表头与行骨架。 |
| 运维 `activities/index.tsx` | 两处页签体 Spin | 页签体渲染骨架（告警页签：列表骨架；记录页签：时间线骨架）。项目选择器、过滤控件照常。 |
| 指挥中心 `command-center/*` | `ScreenLoading` 整屏 Spin | 改 `ScreenLoading` 为「屏幕框架 + 卡片骨架」（按 org/pipeline/ledger 三屏各一变体：分区标题/列头照常，卡片位骨架）；KPI 条沿用既有「—」空值。 |
| 配置 `settings/*` | 两面板级 Spin | 面板卡内 `Skeleton`；左菜单/分区框架已先行渲染（`useGatedFormPanel` 按需门控），保持。 |
| SPEC 列表 `list.tsx` | 表格覆盖层（合规） | 核实：首帧表头/筛选/标题栏可见；移动端卡片流 `loading` 时渲染卡片骨架而非空。如已满足则零改动，仅纳入守卫。 |
| 帮助 `help/index.tsx` | 已是 Skeleton（带 `active`） | 零改动；新骨架参照其三态结构但 MUST 静态（不带 `active`）。 |

**详情页 null 渲染的实现纪律**：该文件 2588 行、`detail.` 解引用点多。实现 MUST 以槽级条件渲染为主，子组件契约保持「接收非空 `detail`」，不得把 `SpecDetail | null` 下沉到十几个子组件里到处判空。实现后用 §6 M1 场景与 React 错误边界验证无 null 穿透。

### D3 请求卫生：详情页两个陪跑请求

1. **下拉按需**（用户要求）：`getSpecs(name)` 从挂载 effect 移到「SPEC 快速切换」下拉**首次展开**时发射；展开态显示 loading；失败静默空列表（沿用现口径）。可容忍 0.5–1s 出现。
   - **缓存生命周期**（作者裁定）：模块级 `Map<project, { list, ts }>`，SPA 会话期内存活。展开时：有缓存立即渲染（无 loading），条目超过 **30s** 则同窗后台重校验、列表原地更新（下拉内 stale-while-revalidate）；无缓存才 loading。不做 SSE 失效（守 D5 边界）；新建/归档 SPEC 最多 30s 后在下次展开时反映。
   - **箭头显隐契约**：现状为「项目有其他未归档 SPEC 才渲染 ▾」（`detail.tsx` `otherSpecs.length > 0 && <Dropdown>`），依赖挂载期数据——与按需拉取互斥。**用户已选定「箭头常驻」**，细则见 §7.1。
2. **告警请求退出争用窗口**：详情页的 `getAlerts()` 只喂顶部「人工升级告警」信息条，不是主体内容。改为**主体详情落地后**再发射（`detail` 首次非空时触发一次；失败静默沿用现口径）。这样它不再与 `getSpecDetail` 同窗争 GIL。
   - **不改用 `?project=`**（作者裁定，reviewer 核出）：该分支返回「项目全部记录」（全 kind、含已处理与 DISPOSITION）、每条**不带 `project` 字段**、**不注入 `choices`**（`alert_routes.py:131-151` / `admin_alerts.py:162-175`），与现用缺省分支的「未处理 escalation 集 + project 注入 + 注册表 choices 注入」口径不同；前端改过滤虽可对齐集合，但存量无快照 `choices` 的告警会从「裁决下拉」退化为「知道了」形态（静默功能回归），对齐则需后端改动。延后发射已解决争用问题，故**保持缺省端点、后端零改动**。
3. **壳级预取收窄到列表页目标**（作者裁定，reviewer 核出）：`useSpecsPrefetch.maybeLaunchPrefetch` 当前对 `/projects/:name/:spec`（详情直达：指挥中心流水线卡 `href`、概览跳转、后退/前进）也发射 712KB `getSpecs`，而产物只有 `list.tsx` 消费——无人消费的请求恰与 `getSpecDetail` 同窗争 GIL，且违背该预取自身「避免产生无人消费的请求」的契约（知识页 dashboard-frontend-load-budget 原文即「切换进**列表页**时发射」）。改法：目标路径带 `:spec` 段时不发射（域判定 `inProjectsArea` 不变，只收窄发射条件）；同步更新该知识页契约措辞并重跑既有预取场景。
4. 其余轻量伴随请求（playgroup/summary、config、spec-doc）保留挂载期并发，均在 4–33ms。

### D4 守卫

- **行为级（承重）**：新增 Playwright web 场景——路由拦截把 `/api/**` 全部**挂起**（不响应），从概览页导航到每个页面，断言：① 页面标题栏与至少一个骨架元素已出现；② 不存在「内容区唯一子节点为 Spin」形态；③ 页面文本不含 A1 列举的空态文案；④ 数据依赖按钮 disabled。然后放行 API，断言数据填充。挂起式断言不依赖机器快慢，确定性成立。场景文件落点沿用既有 verify web 场景目录（实现者定）。
- **源码结构级（辅助）**：`static/tests/` 新增直测，对 `src/pages/*/index.tsx` 与 `detail.tsx` 的页面组件主体做正则，禁止 `if (loading...) {` 块内直接 `return (` 一个不含骨架的 Spin（best-effort，命中即红；行为级为准）。
- 既有测试全绿（含 SSE 相关 web/cli 场景、`useSpecsPrefetch` 时序场景）。

### D5 SSE 语义显式不变

- `useStreamEvents` 各消费点、`applyDetail` JSON 判等、`appliedSeq` 时序守卫、`scheduleRePull` 补偿、列表页 patch 队列与 `loadSeq` 守卫、运维页/徽标/QualityTab 的降级轮询：**零改动**。
- 新增的交错：Spin 门移除后，SSE `detail` 事件可能先于 REST 落地——此时 `detail` 由 `applyDetail` 填入、骨架自然消失；随后 REST 返回被 `appliedSeq` 守卫丢弃并触发 `scheduleRePull`——这是既有行为，无需新增状态。实现者 MUST 在 M4 场景里验证这条交错。

## 5. 验收标准

- **M1 框架先出（全站）**：API 全挂起时，导航到 7 条路由（概览/列表/详情/运维/指挥中心/配置/帮助）每页 ≤300ms（本机）出现标题栏 + 骨架，无整页 Spin 门，无 A1 空态文案，数据依赖按钮 disabled。详情页需覆盖两条进入路径：列表页行点击、从域外（概览/指挥中心）直达。
- **M2 数据更快（详情页）**：
  - **硬门（确定性、本机自动化）**：网络时序断言——挂载期无 `/api/specs?project=`（两条进入路径都断言，含壳级预取不发射）；`/api/alerts` 在 `getSpecDetail` 响应之后才发射；展开切换下拉后才出现 `/api/specs?project=`。
  - **目标值（非门）**：frp 路径「主体落地」≤1.0s（基线 ~3s）。「主体落地」定义为 `detail !== null`（骨架消失，经 `applyDetail` 任一通道写入）。依赖 frp 隧道在线，MUST NOT 进自动化门；交付前手工探测 3 次取中位数记入验证报告，隧道不可达则记「未测」并说明。
- **M3 无回潮**：D4 两道守卫入库并随 full-suite 门执行。
- **M4 SSE 交错**：SSE `detail` 先于 REST 到达时骨架被填充、REST 被丢弃后补偿重拉收敛；列表页/运维页 SSE 增量行为与基线一致。
- **M5 回归**：既有前端测试、verify web/cli 场景全绿；`pnpm build` 后冷加载 JS 传输总量仍在 ≤1.6MB gzip 预算内（骨架用 antd 既有组件，不引新依赖）。

## 6. 风险与缓解

| 风险 | 缓解 |
|---|---|
| R1 `detail.tsx` null 穿透抛错白屏 | 槽级条件渲染为主；子组件契约不变；M1 场景覆盖；React 错误边界兜底留痕 |
| R2 数据到达布局跳动 | 骨架几何贴近终态（固定 rows/卡片尺寸）；表格用覆盖层而非骨架行 |
| R3 冷启动 `initialState.projects` 短暂为空 | 三个消费面均为「稍后填充」，§D1 已列明；`ProjectsPage` 占位→重定向为既有行为 |
| R4 配置页表单在 config 到达前可编辑、被回填覆盖 | 既有 `useGatedFormPanel`/`useSectionBackfill` 已含序列化比较回填；实现者 MUST 核实「用户已编辑字段不被覆盖」，若不能保证则首载期表单区 `disabled` |
| R5 行为守卫时间断言抖动 | 采用「API 挂起期间骨架已出现」的确定性断言，时间阈值仅作上限 |
| R6 告警延后发射后 SSE `detail` 先落地、REST 被守卫丢弃的交错下「详情已落地」判定悬空 | 「主体落地」判定以 `detail !== null`（经 `applyDetail` 任一通道写入）为键，不以 REST `loading` 收口为键；SSE 先到同样触发告警拉取 |
| R7 壳级预取收窄后面板桥/dsh 嵌入等依赖「直达详情也预取」的隐性路径失效 | 全仓 grep `takeSpecsPrefetch` 消费方仅 `list.tsx` 一处（已核）；既有预取场景重跑；知识页契约同步 |

## 7. 已拍板决定

### 7.1 切换箭头显隐契约（D3.1）——用户选定 A：箭头常驻

按需拉取后，挂载期不再知道项目是否有其他 SPEC，现状「有其他未归档 SPEC 才显示 ▾」无法维持。**用户决定（2026-12-18）：箭头常驻**：

- `▾` 一律渲染，不再以 `otherSpecs.length > 0` 为条件（该既有契约退役）。
- 首次展开：无缓存 → 下拉面板内 loading（可容忍 0.5–1s）→ 列表；有缓存 → 立即渲染。
- 项目仅有当前一个 SPEC（或其余已归档）时：面板内显示「无其他 SPEC」空态（文案走 intl 目录，zh/en 双登记）。此为用户数据为空的**真实**空态（数据已到、集合为空），不违反反目标 A1。
- 列表项过滤语义不变：排除当前 SPEC 与 `archived`。
- 失败：面板内显示既有失败静默口径（空列表）——与「无其他 SPEC」空态共用渲染，不另加错误文案。

### 7.2 留给实现者的决定

- `PageSkeleton` 预设的具体集合与各页映射；骨架尺寸/行数。
- 详情页页签条在 `detail === null` 时的标签形态（计数徽标缺省 vs 占位点）。
- 壳层后台 `getOverview` 的布局层挂载组件；概览页是否复用启动 promise。
- 告警延后的实现形态（effect 依赖 `detail !== null` 首次翻转 vs 在 `applyDetail` 后挂钩）。
- 行为守卫场景文件落点与移动端视口是否纳入同一场景。
- 列表页移动端卡片骨架形态。

### 7.3 实现注记（reviewer 核出，供实现者直接采用）

- SPEC 下拉切换同实例不重挂载：切换时须把 `detail`/`error` 复位为 `null`（骨架重现），不能沿用上一 SPEC 的内容。
- `ModeTag` 在 `detail === null` 时会显示「完整模式」，须随槽级骨架隐藏。
- A3「数据依赖按钮 disabled」在槽级骨架下理解为「不存在可用按钮」（按钮位于骨架槽内不渲染），不强求逐钮 disabled。
- settings 作用域切换时的 `!loading` 卸载门与规则 2 有张力，属既有行为可保留。

## 8. 关键代码锚点

- 壳层：`core/dashboard/static/src/app.tsx`（`getInitialState`、`layout()` 内布局层组件、`menuDataRender`）、`config/config.ts`（`initialState.loading`、`loading.tsx` 作为路由 Suspense fallback 不变）
- 详情：`core/dashboard/static/src/pages/projects/detail.tsx`（`loading`/Spin 门、「下拉快速切换数据源」effect、`loadSpecAlerts`、主加载 effect 内 `applyDetail`/`appliedSeq`/`scheduleRePull`）
- 概览：`core/dashboard/static/src/pages/overview/index.tsx`（`renderBody`）、`components/ProjectTable.tsx`
- 运维：`core/dashboard/static/src/pages/activities/index.tsx`（两处 `loading && !data` 门）
- 指挥中心：`core/dashboard/static/src/pages/command-center/{ScreenStates.tsx,useScreen.ts,OrgGrid.tsx,PipelineBoard.tsx,ExecutionLedger.tsx}`
- 配置：`core/dashboard/static/src/pages/settings/index.tsx`、`components/{UpdatePanel,SuggestedImprovementsPanel}.tsx`、`useGatedFormPanel.ts`、`useSectionBackfill.ts`
- 列表：`core/dashboard/static/src/pages/projects/list.tsx`、`hooks/useSpecsPrefetch.ts`（`maybeLaunchPrefetch` 发射条件收窄）；知识页 `spec/knowledge/domains/dashboard-frontend/dashboard-frontend-load-budget.md`（「路由数据预取时序」条契约措辞同步）
- 服务封装：`core/dashboard/static/src/services/dashboard.ts`（`getAlerts`、`getSpecs`、`getSpecDetail`、`request` ETag 通道——本设计不改其签名）
- 服务端参照（不改）：`core/dashboard/routes/alert_routes.py`（`/api/alerts` 缺省分支与 `?project=` 分支口径差异的依据）、`core/dashboard/admin_alerts.py`、`core/dashboard/sse.py`、`routes/sse_routes.py`
- 参照实现：`core/dashboard/static/src/pages/help/index.tsx`（Skeleton 三态结构；其 `active` 为存量偏离，新代码不得沿用）
- 设计宪法：`DESIGN.md`（静态渲染红线、null 口径红线、配色单源红线、Bento 12px 圆角）

## 9. 后续（不在本期）

- 行点击时预取 `getSpecDetail`（复用 `useSpecsPrefetch` 的跨域发射/取即删/TTL 语义），与路由 chunk 下载并行，再省 ~200ms。
- stale-while-revalidate：按 (project, spec) 缓存上次详情，回访先旧后校准——「秒开且有数据」。
- 切换下拉改走仅含 name/status 的轻量端点（按需加载后已不紧迫）。
- 路由 chunk 空闲/悬停预取（首访 chunk 27–63KB gz，收益小）。
