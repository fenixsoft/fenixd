# 仪表盘前端
> 最后更新：2026-12-19 01:11 UTC+8

仪表盘前端。本域能力条目清单如下（能力页由存量回填批次逐步产出，落盘后此处升级为链接）。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [dashboard-ui](dashboard-ui.md) | 仪表盘基础界面 | 2026-10-03 04:59 |
| [dashboard-overview](dashboard-overview.md) | 项目总览页（Bento 统计卡 + 项目台账磁贴双形态、台账列宽视口双档与横向滚动下限消除口径、运行态 Radio 筛选、SPEC 数列显总数=活跃∪归档、跨域镜像不引用；不承载告警信息面） | 2026-12-03 09:17 |
| [dashboard-spec-table](dashboard-spec-table.md) | SPEC 列表表格（桌面台账表格重绘非替换（2026-11-06 对齐 v2 改版定形）、行内容台账形态、名称列中文副标题与标题命中搜索、整行点击进详情、名称列右键复制菜单（单项复制英文名、非安全上下文降级、portal 冒泡显式阻断）、三点菜单文档入口、SPEC 信息图标 + Popover 提示与弹层内清除；移动端磁贴卡片流层级与状态 chips/筛选 Drawer/加载更多编排、内容区背景白底单源） | 2026-11-16 12:31 |
| [spec-table-improvements](spec-table-improvements.md) | SPEC 列表体验改进 | 2026-10-03 04:59 |
| [spec-list-filter-stickiness](spec-list-filter-stickiness.md) | 列表过滤条件保持 | 2026-10-03 04:59 |
| [add-spec-priority-and-delete-api](add-spec-priority-and-delete-api.md) | SPEC 优先级写回与软删除 API（删除响应按在跑二分同步 200/异步 202，无 409 拒绝） | 2026-12-16 17:34 |
| [spec-detail-tabs](spec-detail-tabs.md) | SPEC 详情页签 | 2026-10-03 04:59 |
| [spec-detail-quick-switch](spec-detail-quick-switch.md) | SPEC 详情快速切换（箭头常驻（退役「有其他 SPEC 才展示」契约）、首次展开按需拉取 + 按项目 30s 缓存 stale-while-revalidate、失败与「无其他 SPEC」共用面板内空态箭头保留） | 2026-12-19 01:11 |
| [spec-doc-view](spec-doc-view.md) | SPEC 文档查看（端点契约、三页签懒加载与组件内缓存、GFM 安全渲染链接协议白名单、空态/错误态/加载态三态区分、入口与跳转隔离） | 2026-11-08 00:40
| [spec-status-actions-modal](spec-status-actions-modal.md) | 状态变更操作弹窗 | 2026-10-03 04:59 |
| [spec-approve-push-modal](spec-approve-push-modal.md) | 审批推送弹窗 | 2026-10-03 04:59 |
| [spec-timeline-accuracy](spec-timeline-accuracy.md) | 时间轴准确性（backward 序判定依赖生命周期枚举完整登记） | 2026-11-04 15:55 |
| [spec-timeline-admin-events](spec-timeline-admin-events.md) | 时间轴 admin 事件 | 2026-10-03 04:59 |
| [timeline-gate-failure-display](timeline-gate-failure-display.md) | 时间轴门禁失败展示 | 2026-10-03 04:59 |
| [task-progress-phase-display](task-progress-phase-display.md) | 任务进度按阶段呈现 | 2026-10-03 04:59 |
| [quality-gates-progress](quality-gates-progress.md) | 质量门禁进度呈现（框架文案双语：后端下发 desc_key/detail_i18n/current_i18n 结构、前端按界面语言渲染、路由层不翻译〔SSE 广播无请求语境〕、双源同步守卫；详情页行渲染 Bento 勾选块形态，2026-11-06 对齐 v2 改版定形） | 2026-12-16 18:00 |
| [activity-records-tabs](activity-records-tabs.md) | 活动记录页签 | 2026-10-03 04:59 |
| [project-page-tabs](project-page-tabs.md) | 项目详情页签（六分面：项目首页居首/功能开发默认、tab 参数持久化 replace 语义、按需加载门控、分面卡体桌面 8px 档单源对齐与 facetWrap 移动端 24px 耦合红线） | 2026-11-12 18:12 |
| [project-home-tab](project-home-tab.md) | 项目首页页签（只读文件浏览：git 可见文件树/目录导航与面包屑/内容渲染分通道（md 管线/图片 raw 直显/PrismLight 代码高亮/纯文本兜底）/文件下载/README GFM 安全渲染/URL path 持久化与挂载一次性 seed/project-files 四端点与路径越界防护） | 2026-11-10 18:13 |
| [dashboard-spec-archive](dashboard-spec-archive.md) | 归档查询视图（回读解析双通道命名指纹、软删除墓碑回读） | 2026-12-16 17:34 |
| [ui-theme](ui-theme.md) | 界面主题浅/深双档（三档偏好 system/light/dark 缺省跟随系统、localStorage `fenix.theme`、配置页三档控件+顶栏切换图标双入口、首帧防闪烁、theme.ts 浅/深双 token 族单源与暗种子陷阱、ProLayout 主色族 scope 按档切双通道与反墨档、切档 Fragment key 重挂整跑运行时布局配置、侧栏 Menu 选中底内层 scope 显式值+CSS 兜底双保险、bg-list 首挂冻结装饰层深档压内联与涂红反证取证法、嵌入宿主跟随 URL 参数+postMessage、全站深色呈现：时间轴卡整卡双档、次级文本 #adb2b8 双源校准、概览统计卡次级灰双档、Agent 运行记录 pane/弹窗跟随主题与 antd v6 Modal portal 主题作用域陷阱、claude-msg pane/portal 双档变量组与 prose 深档覆盖、原生 button 底色防御） | 2026-11-27 17:49 |
| [spec-detail-page](spec-detail-page.md) | SPEC 详情页（常驻信息区 + 四页签：运行时间轴/场景结果/Bug 列表/失败截图，运行节点展开对话流按需加载，场景双空态语义，Bug 卡片与截图 lightbox，页签计数徽标行内流不压字，首载槽级骨架与整页 Spin 门退役、告警延后到 detail 首次非空、SSE 先到交错 appliedSeq 既有守卫口径） | 2026-12-19 01:11 |
| [dashboard-shell-first-loading](dashboard-shell-first-loading.md) | dashboard 全站「壳先出、数据后填」加载模型（壳层 getInitialState 同步返回不阻塞、占位以 data===null 为唯一键、整页 Spin 门退役、共用静态骨架预设 PageSkeleton（MUST NOT active）、假空态红线（Spin 遮罩下 DOM 文本仍算违例）与数据依赖控件红线、七条路由逐页占位要求、详情页请求卫生（下拉按需+告警延后+预取收窄）、源码结构守卫 + 行为级挂起式场景双守卫） | 2026-12-19 01:11 |
| [activities-page](activities-page.md) | 运维记录页（三页签：处置链/自动运维记录/告警记录，默认处置链，`/chain` 重定向并入） | 2026-11-08 00:40
| [settings-page](settings-page.md) | 设置页（全表面命名「配置」避让 dsh 官方「设置」、四处标签同步面、左菜单 sticky 钉住、页面文档级滚动、全量卡 Bento 边框灰底准例、页面基底融入=壳/两列/Menu 透明、左菜单列弹性宽、标题栏作用域控件移动端瘦身、`?project=` 深链首屏作用域预选仅首屏生效、「界面风格」三档主题控件与嵌入锁定、「界面语言」三档双语控件嵌入态不锁定但生效档随宿主、下载源受控 Radio 纯 UI 选择态独立 state） | 2026-12-03 09:23 |
| [locale-i18n](locale-i18n.md) | 界面语言中英双语（含用户数据双语字段〔项目简介〕双语下发+消费侧选档、经 SSE 广播的框架组装复合文案走 i18n 结构下发+前端渲染〔质量门禁〕；三档偏好 system/zh-CN/en-US 缺省跟随浏览器语言归一映射、localStorage `fenix.locale`、首帧语言防闪烁 umi_locale 键写/清与 en-GB 归一落键根因、umi locale 插件 + useIntl/getIntl 运行时 API 约束、antd locale D1 退化路径单点、en 目录 spread 回退契约与 enOverrides⊆zh 守卫、三层消息面单源边界（前端目录/后端 core/i18n.py Accept-Language 按请求解析/CLI 解析链四级）、后端组装标签必经后端目录+路由层翻译（指挥中心 ZONE_*）、前端抽键同步登记 zh 目录与 intlIdsRegistered 五形态守卫、daemon 落盘回链文案读侧收口（CATALOG 成员检查/reason or status 组键）与双源文案源码级同步守卫、嵌入态宿主跟随（locale 参数初始档 + localeChannel 运行期广播、宿主档优先不污染独立偏好、控件嵌入不锁定）、提示词与帮助文档非目标〔提示词不承载产物语言，产物语言由注入段按项目 locale 决定〕） | 2026-12-16 18:00 |
| [command-center-console-ui](command-center-console-ui.md) | 指挥中心三屏前端（/command-center ProLayout 嵌入页、org/pipeline/ledger 三 Tab+SPEC 视图、标题与双过滤迁统一标题栏（移动端双过滤落内容区首行）、theme.ts 配色单源与暗种子 *Bg 陷阱压制、五类卡片框 Bento 形态、Agent 卡流式自适应、连接线 ResizeObserver、SCREEN_CHROME_OFFSET 双档定高、KPI 条空值「—」、严肃企业风格红线、空 run_id 在飞验证归属显名不可点） | 2026-11-12 18:17 |
| [dashboard-embed-mount](dashboard-embed-mount.md) | dashboard 嵌入挂载（apiBase 前缀单点、embed=1 壳层隐藏+统一标题行内嵌内容区首行、theme 初始主题参数白名单解析缺省/非法回退独立逻辑、缺省行为不变） | 2026-11-24 16:46 |
| [harness-brand-projection](harness-brand-projection.md) | 对话视图 harness 品牌投影（context 缺省 Claude、run_metrics harness 键真相源、回退链、DshLogo 官方资产） | 2026-10-30 23:11 |
| [timeline-origin-request](timeline-origin-request.md) | 时间轴立项原话展示（fenix-new 立项原话 request.md 持久化、时间轴首 state 节点附着、前端引用块渲染、缺失静默降级） | 2026-10-31 17:53 |
| [page-container-chrome](page-container-chrome.md) | 内容区留白与边框治理（ProLayout token 留白单源、内容区间距 15px + 呼吸带 16px 标记类、零值尾部 spread 传导、去边框页级作用域豁免、前端冒烟加载纪律：hash 入口必须带 `/#/` 与 rebuild 后 reload 验证） | 2026-11-10 18:13 |
| [run-visual-agent-labels](run-visual-agent-labels.md) | run 时间轴 agent 标签映射（AGENT_LABEL/RUN_ID_PREFIX_LABEL 新车道登记纪律、漏登记回退「未知 Agent」） | 2026-11-04 17:46 |
| [unified-page-title-bar](unified-page-title-bar.md) | 全站统一标题栏（四槽位声明控件、SPEC 详情页中文标题富标题内部下方行堆叠（移动端只显英文标题、subtitle 槽行内形态保留既有消费面）、embed 行壳位单档 60px 毛玻璃固定标题带、standalone 含移动端统一注册落 ProLayout 顶栏（移动=汉堡+logo+标题同条、副标题移动端隐藏）、v2 六页经 titleBar 槽位并入、PageContainer 页头与面包屑退役、过滤项统一右上落位（filters 槽位=移动端标题栏右侧控件位单一定点）、定高偏移双档回校、脱壳大屏与占位页豁免） | 2026-12-04 12:46
| [document-scroll-unify](document-scroll-unify.md) | 帮助/设置页文档级滚动统一（滚动条跨标题区域三模式同构、目录/菜单 sticky 钉住 56/60 双档纯定位、两页无定高偏移与内滚、贴缘负边距不存续、守卫锁定） | 2026-11-05 20:37 |
| [project-ledger-bounded-scroll](project-ledger-bounded-scroll.md) | antd 表格限高滚动与 sticky 表头纪律（限高层钉 .ant-table-content、sticky 钉 thead>tr、rect 行高校准、几何证据验证；Fenix Harness 台账磁贴不限高，「5 行封顶」原侧栏分区落地面已退役） | 2026-11-09 17:12 |
| [layout-chrome-tinting](layout-chrome-tinting.md) | 布局 chrome 底色 soft 染色统一（顶栏毛玻璃只换 rgb 通道双档、colorBgScrollHeader 必随配、菜单侧栏 soft 实底平涂一体、三处边框同取 colorSplit、soft 染色族守卫） | 2026-11-06 16:55 |
| [spec-detail-bento-skin](spec-detail-bento-skin.md) | SPEC 详情页 Bento 皮肤（顶栈五卡磁贴化、任务清单/质量门禁行渲染 Bento 勾选块形态（2026-11-06 对齐 v2 改版定形）、时间轴磁贴卡体主题双档 token、页签区退出 bento 与卡体 padding 归零——内容交互零改动） | 2026-11-25 09:20 |
| [sidebar-submenu-bounded-scroll](sidebar-submenu-bounded-scroll.md) | 侧栏子菜单限高滚动与定制滚动条（独立访问侧栏 inline 子菜单 5 项封顶 200px、gutter stable、中性灰 alpha 滚动条五条、锚点唯一与动画共存、headless overlay 引擎量宽判据） | 2026-11-06 17:54 |
| [dsh-settings-ui-contract](dsh-settings-ui-contract.md) | dsh 设置 UI 架构契约与停靠插件（设置弹窗壳结构与 settings.section 插槽、稳定钩子面、useModalLayer 语义边界与 aria-modal 不可翻转、收缩态 56px 窄轨与触发按钮幂等开、停靠页面化三规） | 2026-11-07 21:32 |
| [dsh-web-connection-baseline](dsh-web-connection-baseline.md) | dsh web 连接基线与「重新连接中」重连环判读（浏览器 API 基线双门槛、低版本症状签名 101 正常零业务帧、close 4000 下游症状、健康握手对照、服务端/cookie/frp 排除面、console 优先与 tcpdump 取证纪律、无能力探测开放缺口） | 2026-11-07 21:36 |
| [dsh-web-wide-table-scrollbar](dsh-web-wide-table-scrollbar.md) | dsh web 对话框宽表横向滚动与全宽变量同步（wide/fill 分流、bleed 公式无下限缺陷、全宽覆盖须同步列宽变量、退化路径 margin 夹紧、哈希类失配自动回退、变量探针与活站假设验证配方） | 2026-11-07 21:40 |
| [prolayout-header-actions-minwidth-ratchet](prolayout-header-actions-minwidth-ratchet.md) | ProLayout 顶栏动作区 min-width 棘轮锁（ResizeObserver 实测回写自锁只升不降、filters 槽宽组件 SPA 残留锁宽挤压标题签名、global.less 单源恒零化勿删、顶栏挂宽组件零额外处理、分态复现与逐元素量宽排查定式） | 2026-11-07 22:03 |
| [timeline-chain-nodes](timeline-chain-nodes.md) | 时间轴处置链节点渲染（kind="chain" 紧凑链事件卡片 Bento 形态卡底主题双档、六形态中文标签/着色映射圆点同源、未知形态中性灰兜底自有键防御、命名防混淆红线、折叠零特判与四类节点零回归） | 2026-11-25 09:20 |
| [fenix-dash-bridge-workspace-nav](fenix-dash-bridge-workspace-nav.md) | dsh 侧栏工作区行项目导航与富提示（名称点击=项目详情 iframe 深链、行首图标原生展开/收缩分流、名称悬停富提示深卡：简介/运行态/状态胶囊/任务/活跃 Agent、路径优先匹配判据、语义锚点拦截层与锚点漂移静默降级、原生提示互斥以常驻消解器兜底（竞速型观察器反模式）与交互面角色守卫（菜单/对话框/下拉不误伤、matches+querySelector 双查）、非 fenix 行零侵入、数据失效回退原生分行级/整体两档（整体失效走 projects 空分支静默不装层、点击零响应+拦截层计数 0 为签名）、dsh-web 重启旧标签页 inactive context 陈旧会话判读、固定条目收敛 5 项、60s 项目-工作区自动对齐、删除项目回退原生、官方列表滚动条注入维持、UI 可见性断言两件套与 portal 根排查定式、路径行沉淀数据面与 sink 可选方法实现红线（真 sink 集成回归+源码钉）、模块作用域探针法） | 2026-11-27 17:16 |
| [blocked-disposition-display](blocked-disposition-display.md) | blocked SPEC 处置相位三态显示（后端 `blocked_phase` 单点判定 repairing/queued/null——在飞处置 run/持久载体挂起件/等人面、升级件不入排队、显示层零状态机影响；前端四处共用 `blockedPhaseMeta` 三态标签与 fail-open 容错回退） | 2026-11-09 20:16 |
| [dsh-web-password-login](dsh-web-password-login.md) | dsh web 账号密码登录（fenix-dsh-auth 三 exact 路由接管、未认证首页登录页替代原生 401 文本、token 通道捕获-回放保留、登录自动带 token 瞬时中间态、设置「登录」分区与凭据端点契约、scrypt 哈希存储、同源校验与失败限流、六契约探测 warn-only 降级） | 2026-11-10 13:49 |
| [dsh-sidebar-right-tab-contract](dsh-sidebar-right-tab-contract.md) | dsh 右缘页签注册契约与文件定位落点（两段注册 definition+body seat、useTabInfo params 深链、keepMounted 跨会话保活、guide 发现入口、「侧边栏」=右缘 dock 语义定调、定位运行时落点优先级与可选注入服务降级序） | 2026-11-11 13:09 |
| [dsh-new-session-button](dsh-new-session-button.md) | dsh 侧栏同款「新会话」按钮（38×38 图标钮、外观壳单点委托 DshIconButton、new-chat-outline 内联图标 16px 不依赖宿主运行时、仅 embed 态渲染、requestHostNewSession 宿主桥点击分离、测试钉行纪律） | 2026-11-16 20:48 |
| [dsh-web-clipboard-fallback](dsh-web-clipboard-fallback.md) | dsh web 非安全上下文剪贴板写降级（纯 HTTP origin 下 navigator.clipboard 缺失问题面、外挂 polyfill 只补缺口不覆盖原生、readText/write 有意不提供与连带降级、factory 全路径返回 apply 红线（早退分支 noop 兜底、环境探测早退按访问入口分型）、接线必重启与内容修订免重启、四步安装接线、验证判据/boot 条目定位与验证三件套） | 2026-11-16 00:55 |
| [portal-event-bubbling-row-nav](portal-event-bubbling-row-nav.md) | 行内弹层点击与行级导航隔离（React portal 只隔离 DOM 树不隔离合成事件、弹层内点击沿组件树冒泡命中行 onRow onClick、「portal 渲染于行命中面之外」不构成零导航保证、行内弹层可点项显式 stopPropagation 习语、DOM 层取证漏判与 URL/路由实测判定纪律） | 2026-11-16 12:24 |
| [dsh-icon-button](dsh-icon-button.md) | dsh 图标钮壳 DshIconButton（38×38 方形外观单点外壳：0.5px 描边/12px 圆角/白底/flex 居中、onClick+title 必填且 title 双源 tooltip+aria-label、dsh 窄档同构尺寸基准、theme.ts 配色单源、global.less 伪类态 `.dsh-icon-button` 与压内联红线、getComputedStyle hover 实测纪律） | 2026-11-16 20:48 |
| [spec-list-titlebar-buttons](spec-list-titlebar-buttons.md) | SPEC 列表页标题栏按钮组（filters 槽双钮编排：新会话钮 embed 条件渲染 + 配置钮两态恒渲染恒居最右、配置钮 SettingOutlined 16px 图标态、`/settings?project=` 深链接线） | 2026-11-16 20:48 |
| [dsh-plugin-host-follow](dsh-plugin-host-follow.md) | dsh 插件宿主 locale/theme 跟随的 cordis 服务闸形态（服务闸=未声明服务属性访问恒抛、静态 inject 声明=激活 fence 故可选服务禁入静态清单、运行时 inject 子上下文正解、manifest 形态无效、官方插件声明先例、跟随装配纪律与自持 iframe 双仓镜像推送、语言无关判定锚点） | 2026-11-27 17:11 |
| [dashboard-frontend-load-budget](dashboard-frontend-load-budget.md) | 仪表盘前端加载预算（构建产物不含 simple-icons 整库质量：品牌图标走 vendored 子集模块+再生成脚本、全站冷加载 JS ≤1.6MB gzip、图标 chunk ≤100KB；SPEC 列表数据壳级预取与路由 chunk 并行：跨域进入列表页目标（直达详情路由不发射）才发射、TTL 10s 消费即删、既有迟到丢弃守卫不变、history.listen 订阅；/favicon.ico 恒 200 ≤10KB） | 2026-12-19 01:11 |
| [frontend-test-scaffold](frontend-test-scaffold.md) | dashboard 前端守卫测试脚手架与实页验证手法（共用 SSR 脚手架 ssrBundle.mjs：esbuild 打包+react-dom/server 渲染、external 清单、services/umi 桩补齐纪律；纯函数 `.ts` 直测带扩展名导入；Playwright 路由拦截注入时间轴节点的无轮次实页验证；临时验证脚本落 `.history/`） | 2026-12-16 12:47 |
| [project-spec-tab-title](project-spec-tab-title.md) | 项目/SPEC 深链 tab 题（document.title 组合：列表页 `<项目名> · 页题词`（页题词经 intl menu.projects 随语言即时生效）、详情页 `<spec英文名> · <项目名>`（URL 段即 id 单源、首帧即正确、display name 不进 tab 题）、不命中形态返回 null 回落页题目录键链路、encodeURIComponent 解码失败回落原段、tabTitle.ts 纯函数单源 + 守卫测试钉接线） | 2026-12-16 17:23 |

> 退役注记：v2 商业化界面域十页（v2-overview-page / v2-project-list-page / v2-project-detail-page
> / v2-spec-detail-page / v2-config-page / v2-alerts-activities / v2-ops-page /
> v2-admin-doc-modals / v2-run-stream-modal / v2-commercial-ui）于 2026-11-07 用户指令随
> v2 六页代码整体退役删除（本域不再收录）；历史规则见
> spec/archive/2026-11-16-redesign-dashboard-v2-ui 与 -mobile 两个 SPEC 目录及 git 历史。
> 一般域各页「镜像 v2 形态」条款已改历史出处口径（样式值保留）。
>
> 退役注记：SPEC 协作拓扑大屏（原 topology-bigscreen-ui）于 2026-11-08 用户指令退役批删除（页面/路由/派生端点整体移除）；协作图谱大屏（原 collab-graph-bigscreen-ui）功能代码已随 v2 界面域退役消失，本批补收口。历史见 spec/archive/2026-10-30-add-spec-topology-bigscreen、spec/archive/2026-10-30-add-collab-graph-bigscreen 与 git 历史。
>
> 退役注记：dsh 面板桥「项目」菜单行折叠开关与内嵌项目分区（原 dsh-bridge-projects-section）于 2026-11-09 随 move-project-nav-to-workspace-rows 退役删除——「项目」入口收敛进官方工作区行，现役规则见 fenix-dash-bridge-workspace-nav；历史见该 SPEC 与 git 历史。
>
> 退役注记：SPEC 列表行右键自绘上下文菜单（原 add-spec-context-menu，呼叫 Admin/调整优先级/删除三操作）已随 v1 界面域退役消失（ea88dd5a7 移除 v1/v2 dashboard 后现行前端源码无任何 contextmenu 接线）；承载操作现役入口为操作列菜单与行内弹窗，后端端点规则见 add-spec-priority-and-delete-api、add-spec-manual-admin-invoke；2026-11-16 add-spec-name-copy-menu 以 antd Dropdown contextMenu 在名称列重建右键复制交互（自绘实现不复活），现役规则见 dashboard-spec-table。历史见 spec/archive/2026-09-03-add-spec-context-menu 与 git 历史。
