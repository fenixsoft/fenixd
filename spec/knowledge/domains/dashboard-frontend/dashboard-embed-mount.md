# dashboard 嵌入挂载

<!-- knowledge: capability=dashboard-embed-mount rev=4
     sources=spec/archive/2026-10-30-add-dashboard-embed-mode,spec/archive/2026-11-16-unified-page-title-bar,spec/knowledge/_inbox/done/embed-titlebar-frosted-glass.md,spec/archive/2026-12-05-add-dashboard-dark-theme -->

dashboard v3 被外部宿主（dsh web 面板桥 iframe）以「同源前缀代理 + hash 深链」嵌入的挂载支持：API 前缀、壳层隐藏与初始主题三参数由 `location.search` 显式承载，缺省时行为与独立访问逐字节一致。

## 规则

- **API 前缀单点**：前端从启动 URL 的 `location.search` 解析 `apiBase` 查询参数（缺省 `''`）；全部后端请求路径——`request()` 封装内的 fetch、`STREAM_URL` 常量、组件内自建的 EventSource（如会话输出面板）、服务层构造的下发 URL（如 `architectureDiagramUrl()` 供 iframe `src` 加载的架构图地址）——MUST 经该唯一单点拼接，无散弹式改 URL。`apiBase` 缺省时拼接结果与根相对 `/api/...` 形态逐字节一致。
- **embed 壳层隐藏与标题行内嵌**：`location.search` 含 `embed=1` 时，运行时布局配置隐藏 ProLayout 全局侧栏与全局顶栏（经 `menuRender: false` + `headerRender: false` 标准关闭属性下发），并由统一标题栏控件（unified-page-title-bar）自动渲染内容区首行标题栏（embed 档 60px 半透明玻璃底毛玻璃固定标题带，承载标题/副标题/过滤项，页面无需逐页声明壳位分支）；无 `embed=1` 时布局与独立访问形态一致（embed 机制零触碰非 embed 路径，不 patch 样式、不改 routes 配置）。`embed`/`apiBase` 两参数独立生效、可组合。
- **主题初始注入参数**：`location.search` 可选参数 `theme`（值域白名单 `dark|light`），语义为宿主解析后的初始主题档——`theme=dark` 嵌入首帧即深色、`theme=light` 即浅色；与 `embed`/`apiBase` 同模式解析（惰性缓存、独立解析、可组合、互不干扰，测试注血 `_setEmbedSearchParamsForTest` 同步覆盖）；缺省或值非法视为未注入，回退独立主题逻辑（localStorage + prefers-color-scheme），既有行为不变。参数承载在 hash 之前，不随 hash 导航变化。嵌入态宿主档优先于独立偏好、嵌入态不读写 localStorage——主题跟随语义单源见 ui-theme 页。
- **嵌入态自动刷新保留**：`embed=1` 形态下各页面 SSE 自动刷新与独立访问等价——EventSource 连接后事件驱动更新、断线自动重连行为不变；iframe 因面板切换重挂后的重新加载视为全新启动，无跨重挂连接复用需求。
- **构建产物可前缀挂载**：生产构建保持 hash 路由 + 相对资源引用（`publicPath: './'`）形态，整站可在任意路径前缀由反代挂载（静态资源相对文档 URL 解析）——既有形态的回归钉，不改变构建配置。
- **参数承载契约**：嵌入契约由查询参数显式承载（参数位于 hash 前，hash 路由导航不改 search）；不用 `document.baseURI` 推导（与服务端挂载路径无必然关系）、不用 `<base>` 注入（管不住根相对 `/api/...`）——显式参数零歧义、可测试、缺省即现状。

## 关键行为

对端消费：dsh 面板桥（dsh-plugins 仓 SPEC）以 `<prefix>/?embed=1&apiBase=<prefix>#<route>` 形态深链 iframe，挂载时可追加 `&theme=` 传宿主当前主题档（宿主侧解析与广播由桥接插件承担）；`embed`/`apiBase` 缺失时面板仍可挂载但 API 断链——本能力先行合并是桥启用的前置。独立访问（daemon `:8787` 直开）不带参数，缺省行为不变是硬性回归项。

## 代码锚点

- 主实现（三参数惰性缓存解析与测试注血）：core/dashboard/static/src/utils/embedMount.ts
- 消费方（嵌入首帧防闪烁与主题跟随读 theme 档）：core/dashboard/static/src/utils/themePreference.ts
- 守卫测试：core/dashboard/static/tests/embedMount.test.mjs

## 溯源

- 2026-10-30 add-dashboard-embed-mode（spec/archive/2026-10-30-add-dashboard-embed-mode） — 新增本能力：apiBase 全局前缀单点（fetch/流/自建 EventSource/架构图下发 URL 四路收敛）、embed=1 壳层隐藏、嵌入态 SSE 等价、hash 路由+相对引用回归钉
- 2026-11-04 unified-page-title-bar（spec/archive/2026-11-16-unified-page-title-bar/） — embed=1 语义改写：壳层隐藏之外由统一标题栏控件自动内嵌内容区首行标题行；「页面自身内容头/面包屑保留」条款随全站 PageContainer 页头退役与面包屑移除废除，嵌入态页面标识由统一标题行承担
- 2026-11-05 embed-titlebar-frosted-glass（spec/knowledge/_inbox/done/embed-titlebar-frosted-glass.md） — 嵌入态标题行形态句随迁：「48px」表述改写为 embed 档 60px 半透明玻璃底毛玻璃固定标题带（形态细则归 unified-page-title-bar 页）
- 2026-11-24 add-dashboard-dark-theme（spec/archive/2026-12-05-add-dashboard-dark-theme/） — 新增主题初始注入参数规则：`theme=dark|light` 白名单解析、与既有参数独立解析可组合、缺省/非法回退独立主题逻辑
