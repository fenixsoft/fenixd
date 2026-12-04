# Design: revise-help-page-layout

## Context

帮助中心页（`core/dashboard/static/src/pages/help/index.tsx`，桌面分支约 1138-1199 行）经 fenix-ui-debug 批注环 round 1 收集 8 条意见，聚焦三点：控件落位（搜索框独占整行、右栏 TOC 常驻）、密度（目录字号/间距）、内容噪音（括号后缀、反馈条无人用）。已落 knowledge：`unified-page-title-bar.md`（filters 槽位是标题栏右侧控件唯一定点）、`help-center.md`（TOC sticky 56/60、搜索原落位「标题栏下方独立一行」）、`DESIGN.md`（字号阶 11/12/13/14/16/18/28、零动画、theme.ts 零新色）。

## Goals / Non-Goals

- Goals：8 条批注全部落地（含 3 项澄清定稿口径）；帮助页信息密度提升；标题栏控件符合统一落位规范。
- Non-Goals：不改动搜索索引逻辑、后端端点、移动端布局形态、文档内容与 meta；不新增能力；不动 ProLayout 侧栏与主题机制。

## Decisions

### D1. 搜索框宽度 280px（用户原话「缩小到当前 50%」）

搜索框原为正文头部独立行（近整行宽，约 600px+），移入标题栏后受顶栏容量约束（同槽位还有目录按钮+常驻主题图标），50% 原宽不可行。取标题栏档位惯例 280px、`size="small"`（28px，符合 unified-page-title-bar 形态基准）。语义保留「显著收窄+右上落位」意图，round 2 复看时用户可再调。

### D2. TOC 折叠为页内会话态：默认收起、不持久化

`tocOpen` 为组件内 state，默认 `false`；有效渲染条件 `tocOpen && hasDocToc`（无 h2/h3 文档连按钮一起隐藏）。切换文档时状态保留（按钮仍在），刷新回默认收起。不做 localStorage 持久化——帮助页是低频查阅页，持久化收益低于复杂度。展开形态复用既有右栏列（sticky 常数 `HELP_TOC_STICKY_TOP = isEmbedMode() ? 60 : 56` 不动，`helpPageScroll.test.mjs` 钉定项零命中）。

### D3. 目录按钮括号剥离：仅一层尾部括号

helper 在渲染面剥离标题尾部一组括号：全角 `（…）` 或半角 `(…)`，正则形如 `/[（(][^（()）]*[)）]\s*$/`，不递归、不处理标题中部的括号。仅作用于 HelpMenu 按钮文本（桌面侧栏+移动抽屉共用组件，两处一致）；正文 H1、搜索结果、TOC 条目、后端 meta 原样。英文标题不受影响（`doc.getting-started` 等键名标题无尾括号）。

### D4. 反馈条只删 UI，端点保留

移除 FeedbackBar 组件、调用与 `help.index.feedback*` 双语词条；`POST /api/help/feedback` 路由、校验、`.fenix/help_feedback.jsonl` 落盘、`tests/test_dashboard_help_api.py` 用例全部保留。理由：端点是已交付 SPEC（expand-help-docs-coverage-ux）的交付物，数据面未来可能换入口复用；删端点属于另一个变更的决策范围。

### D5. 词条零新增

「本页目录」按钮 tooltip/aria 复用既有 `help.index.pageToc` 词条（中「本页目录」/英 "On this page"，与 DocToc 列标题及移动端折叠面板标签同一词条，措辞与批注原话一致），避免新键；不复用 `help.index.docToc`（中「文档目录」）——该词条在移动端已承载「打开文档目录抽屉」按钮语义（index.tsx:1092），一词双靶会混淆。词条守卫 `intlIdsRegistered` 只减不增。

## DESIGN.md 合规

- 字号：组标题 12→13、条目 14→13、TOC li +2px 间距——全部落 11/12/13/14 阶内，无新档。
- 配色：零新色值，全部沿用既有 token；按钮用既有图标组件着色。
- 动效：零动画（展开/收起为即时渲染）。
- 控件：28px small 档符合标题栏形态基准。
- 无偏离，无需偏离声明。

## Risks / Trade-offs

- *[搜索框在标题栏的输入焦点与快捷键]*：`/` 聚焦快捷键若绑定在原搜索行容器，迁移后需跟随到标题栏实例——实现时核对 keydown 监听位置。
- *[filters 槽位在 embed 行壳的拥挤]*：embed 模式行壳位宽度有限，280px+两按钮为既有移动端先例容量内，超窄视口走移动端分支（<768px）不受影响。
- *[括号剥离误伤]*：仅一层尾括号正则对「标题（副题一）（副题二）」只剥最后一组——接受该行为（用户批注即此语义），必要时 round 2 再收敛。

## Migration Plan

纯前端页面改动，无数据迁移、无 API 变更；构建产物随 dashboard 静态资源正常发版。用户复看走批注环 round 2（同 session 重跑 `uidebug_serve.py --round 2` 覆盖注册）。
