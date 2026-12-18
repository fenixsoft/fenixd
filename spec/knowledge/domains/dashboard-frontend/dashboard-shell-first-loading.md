<!-- knowledge: capability=dashboard-shell-first-loading rev=2 sources=spec/changes/add-dashboard-shell-first-loading -->

# dashboard 全站「壳先出、数据后填」加载模型

仪表盘七条路由（概览 / SPEC 列表 / SPEC 详情 / 运维记录 / 指挥中心 / 配置 / 帮助）的统一加载模型：页面框架与数据无关首帧渲染，占位以数据缺失为键、静态骨架呈现，数据落地后经与 SSE 更新同一条 `setState` 路径原位填充。

## 规则

### 全站占位规则

- 页面主体 MUST NOT 因数据未到而早退整页 / 整屏 / 整页签的 `Spin`——框架（统一标题栏、卡框、页签条、表头、筛选器、分区标题）与数据无关，首帧渲染；弹窗 / 按需页签内部（SpecDocModal、ArchitectureTab、MarkdownBody 等用户显式打开的面）保留既有 Spin（显式动作转圈合理）。
- 占位判定以 **`data === null` 为唯一键**，不以 `loading` 标志为键：`data !== null` 时始终渲染既有数据（后台刷新不叠加占位、不回退骨架）；`loading` 只作内联提示（表格 loading 覆盖层、按钮 spinner、下拉面板内局部小 Spin）。
- 首载失败（`error && data === null`）在数据区原位渲染错误提示 + 重试入口；`data !== null` 的后台刷新失败维持各页既有「静默保留旧视图」口径。
- **假空态红线（反目标 A1）**：数据未到期间 MUST NOT 渲染「暂无告警」「共 0 个 SPEC」「链在办（0）」「暂无链在办」等表示「数据已到且为空」的文案——`Spin` 遮罩遮不住 DOM 文本，遮罩下照常渲染的计数标题与空态同为违例；表格空态文案在首载占位期须抑制（空 `emptyText`）。
- **数据依赖控件红线（A3）**：依赖数据的操作控件（状态变更、清除告警、发起集成验证、裁决选择题等）在占位期 MUST NOT 可用——槽级骨架下以「不渲染该按钮」满足，不强求逐钮 disabled。
- 占位形态统一 antd `Skeleton` **静态形态（MUST NOT 传 `active`**——DESIGN.md 静态渲染红线，antd 仅 active 为真挂 `-active` 动效类）；几何贴近终态（固定行数 / 卡高）防数据到达布局跳动；数值指标类缺口按 null 口径红线显「—」不显 0、不画骨架块；表格用 antd `loading` 覆盖层而非骨架行；颜色取 theme.ts token 族单源（磁贴复用 `.ov-bento` 类）。
- 共用骨架预设 `src/components/PageSkeleton.tsx`（cards / descriptions / table-rows / timeline 四形态）供各页复用，避免七页七套。

### 壳层不阻塞

- `app.tsx` `getInitialState` MUST 同步返回 `{ projects: [] }`，MUST NOT 等待 `/api/overview`——umi 在 initialState 未决时不挂载路由树，await 会让整站冷加载只剩 `loading.tsx` 启动环。
- 项目列表由布局层组件 `OverviewProjectsSync` 后台拉取后 `setInitialState` 填充。挂载点 MUST 在布局层组件内（经 layout 配置 `childrenRender` 挂进 ProLayout 内容区）：`rootContainer` 位处 umi model provider 之外拿不到 `setInitialState`；`childrenRender` 在 dataflowProvider 之内且 embed=1（menuRender/headerRender 关闭）下恒渲染。会话期拉取一次（模块级标记防 ThemeRoot 按档重挂重复请求）；失败降级空列表 + `console.warn`。
- 三个消费面均为「稍后填充」：侧栏「项目」子菜单（冷启动约 0.5s 空）、`/projects` 裸路径占位页（既有 `history.replace` 重定向到首项在 projects 到达后照常）、运维页项目选择器（空期无项）；概览页自身 `load()` 与后台拉取冷加载时重复一次（服务端 `/api/overview` 2s TTL 单槽缓存可接受，复用启动 promise 为可选优化）。

### 逐页要求

- **SPEC 详情**：`detail === null` 时标题栏照常（name / spec 取自路由）、顶部卡栈每卡槽 `detail ? <真实卡> : <同几何骨架卡>`（骨架槽复用 `.spec-bento-card`）、页签条渲染（计数徽标 count=0 缺省不显示）、当前页签体骨架；`ModeTag`、告警信息条、集成验证入口等依赖 detail 的标签 / 控件随槽隐藏。SPEC 快速切换（同实例不重挂载）时 `detail`/`error` 复位 null 骨架重现；`SpecDetail | null` MUST NOT 下沉到子组件逐处判空（槽级条件渲染为主，子组件契约保持接收非空 `detail`）。
- **概览**：`data === null` 时 `IntroduceRow totals=null`（数值「—」；`totals` prop 类型可空，null 语义与 `?? 0` 契约漂移兜底是两种语义不混淆）+ `ProjectTable` loading 覆盖层（计数行「—」、空态文案占位期抑制）。
- **运维**：告警页签体列表骨架（`AlertPanel`；首载失败——告警请求收尾后 `alertsData === null`——渲染失败占位 + 重试，工具行照常带根因筛选，MUST NOT 落「暂无人工告警」空态、MUST NOT 渲染 clear-all；分支引用的 JSX 变量 MUST 声明在早退分支之前，生产压缩 const→var 提升会把前向引用静默变 undefined）、记录页签体时间线骨架（`renderAutoPane`，首载失败原位失败占位 + 重试同口径）；链路页签 `ChainPanel` 无 Spin 遮罩——project 切换复位 `data=null` 渲染三卡壳骨架（标题计数「—」），空态与计数分支仅数据已到后渲染。
- **指挥中心**：`ScreenLoading` 为屏幕框架 + 卡片骨架，`variant: 'org' | 'pipeline' | 'ledger'` 三变体——pipeline 五列列头照常（shared `PIPELINE_COLUMN_LABELS` 单源）、ledger 九列列头照常（ExecutionLedger columns 常量经 props 注入防反向 import 成环）、org 分区标题为花名册派生数据面故标题位骨架条；列头计数「—」；KPI 条空值沿用「—」；`ScreenErrorPlaceholder` 不变。
- **配置**：`UpdatePanel` 面板骨架（节标题 / 说明照常）；`SuggestedImprovementsPanel` 无面板级 Spin（表格 loading 覆盖层形态本就合规，补初载 `loading=true` 首帧 + 空态占位期抑制防首帧假空态闪现）。
- **SPEC 列表 / 帮助**：直接受守卫约束（帮助页三处 `<Skeleton active>` 在静态豁免清单内，清单外新增即失败）。

### 守卫（防回潮）

- **源码结构级（辅助）**：`tests/shellFirstLoadingGuard.test.mjs`——① 页面组件主体（`src/pages/*/index.tsx` + `detail.tsx`）正则禁「`if (loading…)` 块内直接 `return` 不含 Skeleton 的 Spin」；② `<Skeleton` 不带 `active`（help 三处以静态豁免清单排除，清单外新增即失败）；③ `detail.tsx` 的 `getSpecs(` 不在 `useEffect` 体内（按需化回潮钉）；④ 三处 `ScreenLoading` 调用带 `variant`。
- **行为级（承重，verify web 场景）**：路由拦截挂起全部 `/api/**`，依次进入 7 条路由断言标题栏 + 骨架已出现、无整页 Spin 形态、无假空态文案、无可用数据依赖按钮；详情页覆盖列表行点击与域外直达两条进入路径；放行后断言原位填充；网络时序断言（挂载期无 `/api/specs?project=`、`/api/alerts` 晚于主体详情落地（`detail` 首次非空，REST 或 SSE 任一通道）、展开下拉后才出现 `/api/specs?project=`）为确定性硬门。
- **请求卫生**：详情页挂载期 MUST NOT 调 `getSpecs`（见 [[spec-detail-quick-switch]] 按需拉取）；`getAlerts` 延后到 `detail` 首次非空（`alertsLaunchedRef` 一次键，SSE `applyDetail` 先到同样触发），MUST NOT 改用 `/api/alerts?project=` 分支（口径不同：全记录、无 project 字段、无 choices 注入，会使裁决下拉退化为「知道了」形态）；壳级预取直达详情不发射（见 [[dashboard-frontend-load-budget]]）。
- SSE 语义零改动：`useStreamEvents` / `applyDetail` JSON 判等 / `appliedSeq` 时序守卫 / `scheduleRePull` 补偿原样。SSE/REST 交错口径：SSE `detail` 事件可先于 REST 响应落地——`applyDetail` 填入骨架消失，随后 REST 快照被 `appliedSeq` 守卫丢弃并 `scheduleRePull` 补偿，均为既有行为。

## 代码锚点

- 共用骨架预设：`core/dashboard/static/src/components/PageSkeleton.tsx`
- 壳层：`core/dashboard/static/src/app.tsx`（`getInitialState` 同步返回、`OverviewProjectsSync` + `childrenRender`、`menuDataRender`）
- 详情页：`core/dashboard/static/src/pages/projects/detail.tsx`（槽级骨架、`handleSwitchOpenChange` + `loadSpecSwitchList`、`alertsLaunchedRef`、切换复位 effect、`handleDetailRetry`）
- 快速切换缓存：`core/dashboard/static/src/pages/projects/specSwitchCache.ts`
- 概览：`core/dashboard/static/src/pages/overview/index.tsx`（`renderBody`）、`components/IntroduceRow.tsx`（totals 可空）、`components/ProjectTable.tsx`（loading 覆盖层）
- 运维：`core/dashboard/static/src/pages/activities/index.tsx`（两页签体骨架）、`components/ChainPanel.tsx`（卡壳骨架）
- 指挥中心：`core/dashboard/static/src/pages/command-center/ScreenStates.tsx`（三变体）、`{OrgGrid,PipelineBoard,ExecutionLedger}.tsx` 调用点
- 配置：`core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx`、`SuggestedImprovementsPanel.tsx`
- 预取发射判定：`core/dashboard/static/src/hooks/useSpecsPrefetch.ts`（`shouldLaunchSpecsPrefetch` 纯函数导出）
- 守卫：`core/dashboard/static/tests/shellFirstLoadingGuard.test.mjs`、`specsPrefetchPolicy.test.mjs`、`specSwitchCache.test.mjs`

## 溯源

- 2026-12-18 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/，设计真相源 docs/superpowers/specs/2026-12-18-dashboard-shell-first-loading-design.md） — 新建本能力：全站壳先出加载模型（壳层不阻塞 / 占位以 data===null 为键 / 共用静态骨架预设 / 假空态与数据依赖控件双红线）、详情页请求卫生（下拉按需 + 告警延后 + 预取收窄）、源码结构与行为级双守卫
- 2026-12-19 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 蒸馏定稿：规则段 SPEC 引用与变更叙述措辞清洗归位溯源段，规则内容不变
