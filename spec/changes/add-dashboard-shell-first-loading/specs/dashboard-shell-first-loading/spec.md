# dashboard-shell-first-loading Spec

## ADDED Requirements

### Requirement: 页面框架首帧渲染

仪表盘每条路由（概览 / SPEC 列表 / SPEC 详情 / 运维记录 / 指挥中心 / 配置 / 帮助）的页面框架——统一标题栏、卡片外框、页签条、表头、筛选器、分区标题——MUST 与数据无关，在路由组件挂载的首帧渲染；页面主体 MUST NOT 因数据未到而以整页、整屏或整页签的 `Spin` 替换。

#### Scenario: API 挂起期间框架可见

- **WHEN** 以路由拦截把全部 `/api/**` 请求挂起不响应，从概览页依次导航到 7 条路由（桌面视口）
- **THEN** 每页在导航后 ≤300ms（本机）内可见统一标题栏与至少一个骨架占位元素，内容区不存在「唯一子节点为 Spin」的整页门形态

#### Scenario: 数据到达后原位填充

- **WHEN** 上述挂起放行、各页数据响应到达
- **THEN** 骨架消失、数据在原位渲染，URL / 页签选中 / 过滤状态不因填充而改变

#### Scenario: 域外直达详情页同样框架先出

- **WHEN** 从概览页或指挥中心流水线卡直达 `/projects/<name>/<spec>`，API 挂起
- **THEN** 详情页标题栏（SPEC 名称、返回入口）与卡槽骨架已出现，内容区无整页 Spin

### Requirement: 占位以数据缺失为键

数据区占位判定 MUST 以 `data === null` 为唯一键：`data !== null` 时 MUST 始终渲染既有数据（后台刷新 MUST NOT 叠加占位或替换视图）；`loading` 类标志 MUST NOT 作为占位的判定键，只可用于内联提示（表格 loading 覆盖层、按钮 spinner）。首载失败（`error && data === null`）MUST 在数据区原位渲染错误提示与重试入口；`data !== null` 时的后台刷新失败 MUST 维持既有「静默保留旧视图」口径。

#### Scenario: 后台刷新不回退到占位

- **WHEN** 页面已有数据，SSE 心跳触发的后台重拉在飞
- **THEN** 页面继续渲染既有数据，不出现骨架或 Spin 整页替换

#### Scenario: 首载失败原位报错

- **WHEN** 首次数据请求返回错误且 `data` 仍为 null
- **THEN** 页面框架保留，数据区渲染错误提示与重试入口；点击重试后成功则原位填充数据

### Requirement: 共用骨架预设与宪法合规

骨架占位 MUST 经共用预设组件（`src/components/PageSkeleton.tsx`）复用（卡片 / 描述列表 / 表格行 / 时间线等形态），MUST 使用 antd `Skeleton` 的**静态形态**（MUST NOT 传 `active`），遵守 `DESIGN.md` 静态渲染红线；数值指标类缺口 MUST 按 null 口径红线显示「—」；表格 MUST 使用 antd `loading` 覆盖层而非骨架行；颜色 MUST 取自 `theme.ts` token 单源。

#### Scenario: 骨架静态无动效

- **WHEN** 任一页面处于骨架占位态
- **THEN** 骨架元素无 CSS animation / transition（计算样式 `animation-name` 为 `none`），且不渲染 `ant-skeleton-active` 类

#### Scenario: 数值缺口显示破折号

- **WHEN** 概览页 KPI 统计卡在 `/api/overview` 挂起期间渲染
- **THEN** 各统计数值显示「—」，不显示 0、不显示骨架块

### Requirement: 壳层启动不阻塞

`app.tsx` `getInitialState` MUST 同步返回（项目列表初始为空），MUST NOT 等待 `/api/overview`；项目列表 MUST 由布局层组件在后台拉取后经 `setInitialState` 填充（侧栏「项目」子菜单、运维页项目选择器、`/projects` 裸路径重定向均消费该状态）。

#### Scenario: 冷加载壳层先于 overview

- **WHEN** 冷加载任一路由且 `/api/overview` 被挂起
- **THEN** 侧栏与统一标题栏立即可见（不显示 `loading.tsx` 启动环等待 overview），放行后「项目」子菜单填充项目项

#### Scenario: 裸 /projects 路径重定向保持

- **WHEN** 冷加载 `/#/projects` 且项目列表已填充
- **THEN** 既有 `history.replace` 到首个项目的行为不变；列表未填充时显示既有占位页

### Requirement: 占位态禁止假空态与可操作控件

数据未到（`data === null`）期间，页面 MUST NOT 渲染「暂无告警」「共 0 个 SPEC」「暂无运维记录」等表示「数据已到且为空」的文案；依赖数据的操作控件（状态变更、清除告警、发起集成验证等）MUST NOT 处于可用状态（槽级骨架下以「不渲染该按钮」满足）。

#### Scenario: 挂起期间无假空态

- **WHEN** 全部 `/api/**` 挂起，依次进入 7 条路由
- **THEN** 各页文本不包含「暂无」「共 0 个」「无记录」类空态文案

#### Scenario: 挂起期间无可用数据依赖按钮

- **WHEN** SPEC 详情页 API 挂起
- **THEN** 页面不存在可点击的状态变更 / 清除告警 / 发起集成验证按钮

### Requirement: 逐页占位要求

- **概览页**：KPI 统计卡以 `totals=null` 渲染（数值「—」），项目台账表格以 loading 覆盖层渲染表头
- **运维记录页**：三个页签的页签条、项目选择器与过滤控件首帧渲染；告警页签体渲染列表骨架、记录页签体渲染时间线骨架
- **指挥中心**：`ScreenLoading` 改为屏幕框架 + 卡片骨架，按组织 / 流水线 / 台账三屏各一变体（分区标题与列头照常、卡片位骨架），KPI 条空值沿用「—」
- **配置页**：`UpdatePanel` 与 `SuggestedImprovementsPanel` 面板内渲染骨架；左菜单与分区框架维持既有先行渲染
- **SPEC 列表页 / 帮助页**：零改动，仅受本规范守卫约束

#### Scenario: 运维页页签体骨架

- **WHEN** API 挂起进入运维记录页并切换三个页签
- **THEN** 页签条与过滤控件可见可切，每个页签体为骨架而非 Spin，无「暂无」文案

#### Scenario: 指挥中心三屏框架可见

- **WHEN** API 挂起进入指挥中心并切换组织 / 流水线 / 台账三屏
- **THEN** 各屏分区标题与列头可见、卡片位为骨架，KPI 数值为「—」

#### Scenario: 配置页面板骨架

- **WHEN** API 挂起进入配置页
- **THEN** 左菜单可见，更新面板与建议改进面板卡内为骨架

### Requirement: 回潮守卫

MUST 有行为级守卫（Playwright 场景：挂起 `/api/**` 断言框架先出、无整页 Spin 门、无假空态、无可用数据依赖按钮；覆盖 7 条路由与详情页两条进入路径）随验证套件执行；MUST 有源码结构级直测（对 `src/pages/*/index.tsx` 与 `detail.tsx` 页面组件主体做正则，禁止 `if (loading…)` 块内直接返回不含骨架的 Spin）作为辅助。

#### Scenario: 整页 Spin 门回潮被拦截

- **WHEN** 任一页面组件重新引入「`if (loading)` 块内直接 `return <Spin/>`」的整页门
- **THEN** 源码结构直测失败，且行为场景在该页「框架可见」断言失败
