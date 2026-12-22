# SPEC 详情测试截图在嵌入态裂图（screenshotUrl 漏包 withApiBase，2026-12-04 修复）

## 现象

用户在 DSH web GUI（:3080）的 dashboard 嵌入面板里打开 SPEC 详情（Fenix Harness / add-integration-verify）「测试截图」页签，两张截图裂图只显文件名；直连 127.0.0.1:8787 同页签一切正常。裂的是 `<img>`，列表/接口数据全部正常。

## 根因

`core/dashboard/static/src/pages/projects/detail.tsx` 的 `screenshotUrl` 单源函数拼的是**根相对** `/screenshots/<project>/<spec>/<file>`，且其产物直接喂给 `<img src>`（不经 fetch）。嵌入态下 dashboard 以 iframe 挂在 DSH web 宿主里、apiBase=`/fenix-dashboard/`（宿主按该前缀反代 8787）：API fetch 都过 `withApiBase()` 单点所以正常，而 `<img src>` 直连走的是宿主根命名空间 → `:3080/screenshots/…` 404 裂图。直连 8787 时根相对与绝对同义，因此只有在嵌入态才暴露。

属 dashboard-embed-mount 域规则「后端下发 URL MUST 经唯一单点拼接」的漏网存量：help 图片（help/index.tsx:421）此前同类 bug 已用 withApiBase 修复，ClaudeOutputPane.tsx:452 的"消除最后一处根相对端点直连"只扫了 fetch/EventSource 流端点，未扫 `<img src>` 直连形态。全前端扫描确认无其他同类漏网。

## 修复口径

- `screenshotUrl` 返回值包 `withApiBase(...)`（import 自 `@/utils/embedMount`），缺省（独立访问）恒等、行为逐字节不变；单源函数本身就是要"前缀如需调整只改这一处"，包裹放函数体内即天然覆盖本页全部 4 处 `<img>` 消费点。
- 回归防线：`core/dashboard/static/tests/embedMount.test.mjs` 新增源码扫描测试「SPEC 详情截图 URL 单源走 withApiBase：嵌入态 img src 不落宿主根路径」，正则断言 `screenshotUrl => withApiBase(`——与同文件既有 ClaudeOutputPane 单源扫描测试同一纪律形态。
- 排查手法备忘：alt 文本折行会误导文件名检索（显示名 ≠ 实际文件名）；用 8787 直连 200 与 `:3080` 无前缀 404、`:3080/fenix-dashboard/…` 200 的三态对照即可坐实命名空间问题，无须动后端。

## 关联文件

- `core/dashboard/static/src/pages/projects/detail.tsx`（screenshotUrl 定义处）
- `core/dashboard/static/src/utils/embedMount.ts`（withApiBase 单点）
- `core/dashboard/routes/static_routes.py`（后端截图伺服，无需改动）
- `core/dashboard/static/tests/embedMount.test.mjs`（回归测试）

验证：embedMount 套件 19/19、全前端 `npm test` 587/587；浏览器冒烟（playwright，嵌入态深链 `?embed=1&apiBase=/fenix-dashboard/`）确认两张 `<img>` 发出带前缀 URL 且 naturalWidth=1280 真实解码出图。
