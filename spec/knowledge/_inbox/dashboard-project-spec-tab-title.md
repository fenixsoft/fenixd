# 项目/SPEC 深链网页 tab 题（document.title 组合）

## 背景

2026-12-15 用户指令：dashboard 的 SPEC 列表页与 SPEC 详情页浏览器标签题
（document.title）此前只显示「项目」（locale-i18n 的 `menu.projects` 页题键
回落），多页签并开时无法分辨是哪个项目、哪条 SPEC。

## 结论（当前生效规则）

- document.title 链路单点仍在 `core/dashboard/static/src/app.tsx`
  `pageTitleRender`（umi/pro-layout：返回串即 document.title 全量，pro-layout
  `getPageTitleInfo` 对无名路由不加布局名后缀）。项目/SPEC 深链组合逻辑抽纯
  函数单源 `core/dashboard/static/src/utils/tabTitle.ts`
  `projectPathTitle(pathname, projectsWord)`。
- 组合口径：
  - `/projects/<name>`（SPEC 列表页）→ `<项目名> · <页题词>`（页题词经 intl
    `menu.projects`，zh「项目」/en「Projects」，语言切换即时生效）；
  - `/projects/<name>/<spec>`（SPEC 详情页）→ `<spec英文名> · <项目名>`（spec
    名取 URL 段即 id 单源，**不依赖详情数据加载**，首帧即正确；无 locale 词，
    两语言同形）；
  - 其余形态（`/projects` 根、更深 junk、非 `/projects` 前缀）返回 null，回落
    既有页题目录键链路，其他页面 tab 题零变化。
- 段为 `encodeURIComponent` 形态，解码失败（畸形 % 序列）回落原段不抛错；
  「·」分隔沿用列表名称列副标题「中文标题 · branch」形态先例。spec 中文标题
  （display name）**不进** tab 题——避免依赖异步详情数据与竞态，英文 id 全站
  唯一即可判别。
- 纯逻辑直测 `core/dashboard/static/tests/tabTitle.test.mjs`（组合口径 +
  app.tsx 接线源码扫描）；守卫锚沿用 specRowClick.test.mjs「纯逻辑直测 + 源
  码扫描钉接线」习语。

## 证据

- 改前实测（playwright，en 档）：`/projects/fenixd` 与
  `/projects/fenixd/add-iv-workstation-flavors` 的 document.title 均为
  `"Projects"`。
- 改后实测（zh 档）：`"fenixd · 项目"` / `"add-iv-workstation-flavors · fenixd"`；
  hash SPA 前进后退标题随路由即时更新；`/overview` `/#/settings` `/#/help`
  分别的 `"概览"` `"配置"` `"帮助"` 零变化；console 零错误。
- `npm test` 656 通过（含新增 5）；`npm run build` 通过，daemon 8787 直接服
  务 `core/dashboard/static/dist` 新 bundle（reload 后生效，无需重启）。
