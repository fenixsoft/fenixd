# 项目/SPEC 深链 tab 题

<!-- knowledge: capability=project-spec-tab-title rev=1
     sources=spec/knowledge/_inbox/done/dashboard-project-spec-tab-title.md -->

dashboard 的 SPEC 列表页与 SPEC 详情页浏览器标签题（document.title）组合规则：从 URL 深链段解出项目名与 spec 名，多页签并开时每个页签可判别所属项目与 SPEC。

## 规则

- document.title 链路单点在 `app.tsx` 的 `pageTitleRender`（umi/pro-layout：返回串即 document.title 全量，pro-layout `getPageTitleInfo` 对无名路由不加布局名后缀），每次渲染求值，hash SPA 前进/后退标题随路由即时更新；项目/SPEC 深链组合逻辑抽纯函数单源 `utils/tabTitle.ts` 的 `projectPathTitle(pathname, projectsWord)`。
- 组合口径：
  - `/projects/<name>`（SPEC 列表页）→ `<项目名> · <页题词>`；页题词经 intl `menu.projects`（zh「项目」/ en「Projects」）渲染期求值，语言切换即时生效。
  - `/projects/<name>/<spec>`（SPEC 详情页）→ `<spec英文名> · <项目名>`；spec 名取 URL 段即 id 单源，不依赖详情数据加载，首帧即正确；无 locale 词，两语言同形。
  - 其余形态（`/projects` 根、更深 junk 路径、非 `/projects` 前缀）返回 null，回落既有页题目录键链路（`pageTitleKeyForPath` 前缀映射），其他页面 tab 题零变化。
- URL 段按 `encodeURIComponent` 形态解码，解码失败（畸形 % 序列）回落原段不抛错；「·」分隔沿用列表名称列副标题「中文标题 · branch」形态先例。
- spec 中文标题（display name）不进 tab 题：避免依赖异步详情数据与竞态，英文 id 全站唯一即可判别。

## 代码锚点

- 主实现（纯函数单源）：`core/dashboard/static/src/utils/tabTitle.ts`
- 消费方（接线）：`core/dashboard/static/src/app.tsx`（`pageTitleRender`）；页题词目录键：`core/dashboard/static/src/locales/zh-CN.ts`、`core/dashboard/static/src/locales/en-US.ts`（`menu.projects`）
- 守卫测试：`core/dashboard/static/tests/tabTitle.test.mjs`（组合口径直测 + app.tsx 接线源码扫描，沿 `tests/specRowClick.test.mjs`「纯逻辑直测 + 源码扫描钉接线」习语）

## 溯源

- 2026-12-16 dashboard-project-spec-tab-title（spec/knowledge/_inbox/done/dashboard-project-spec-tab-title.md） — 新建本页：折叠项目/SPEC 深链 tab 题组合规则（列表页 `<项目名> · 页题词`、详情页 `<spec名> · <项目名>`、null 回落目录键链路、解码容错、display name 不进 tab 题、首帧即正确与守卫习语）
