# Dashboard 帮助中心

<!-- knowledge: capability=help-center rev=5
     sources=spec/archive/2026-09-10-add-dashboard-help-center,spec/archive/2026-11-16-unified-page-title-bar,spec/knowledge/_inbox/done/settings-help-document-scroll-unify.md,spec/knowledge/_inbox/done/mobile-ui-fixes-1107.md,spec/changes/fix-help-center-delivery,spec/changes/restructure-help-docs-ia -->

Dashboard 内置的框架使用帮助入口：侧边栏直达的帮助中心页面，在线阅读 `docs/help/` 帮助文档集，文档更新无需重建前端。

## 规则

- 入口与导航：侧边栏设「帮助」菜单项（QuestionCircle 图标，路径 `/help`），菜单位于「运维」之下，完整顺序为概览、项目、设置、运维、帮助；页面标识由统一标题栏承载（顶栏渲染标题「帮助」）。
- 文档读取 API（只读、后端标准库实现零新依赖）：
  - `GET /api/help/docs` 递归列出框架仓库 `docs/help/` 全部合法 `.md` 文档（覆盖 getting-started/guides/reference/runbooks 组内子目录），返回 `[{name, title, group}]`：`name` 为相对 `docs/help/` 的 POSIX 路径（如 `guides/07-governance-safeguards.md`），`title` 取文档一级标题，`group` 取路径首段目录名（根级文档为空字符串）。`README.md` 置顶，其余按 HELP_DOC_ORDER 组内相对路径阅读动线排序（core/dashboard/server.py），未登记者排序兜底字典序追加且被注册守卫测试（tests/test_help_doc_registry.py）机械证明不可达；非 `.md` 文件不入清单。
  - `GET /api/help/doc?name=<相对路径>` 返回单篇文档的 Markdown 原文，相对路径可含一层组目录（如 `guides/07-governance-safeguards.md`）。
  - `GET /api/help/image?name=<相对路径>` 返回 docs/help/ 内文档引用的本地图片文件字节：相对路径白名单 `^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$`（允许 images/ 一层子目录）+ 扩展名→MIME 映射（png/jpg/jpeg/gif/webp/svg，按扩展名显式枚举、未知扩展名拒绝而非猜测 Content-Type）+ `resolve()` 归属校验，与文档端点路径防护同构；白名单/穿越 400、不存在 404、读失败 500（泛化文案，errno 与绝对路径仅日志留痕）；`is_file()` 通过后读取遇 ENOENT/ENOTDIR 的竞态仍按 404（对齐文档端点惯例）。
  - 文档与图片每请求实时读盘（`HELP_DOCS_DIR` 指向框架根 `docs/help/`），编辑文档或图片后刷新页面即生效，无需执行前端构建。
- 路径防护：文档相对路径必须匹配白名单 `^[A-Za-z0-9._/-]+\.md$`（允许一层组目录），不匹配返回 400；路径段含 `..` / `.` / 空段（`//`、首尾斜杠）或超过一层组目录同样返回 400（`getting-started/../README.md` 这类片段能过字符面初筛且 resolve 后仍在 `docs/help/` 内，故须显式拒绝）；`resolve()` 后不落在 `docs/help/` 内（目录穿越）返回 400；目录缺失或文件不存在返回 404；错误响应不泄露服务器文件系统信息。图片端点（`/api/help/image`）同构双保险：字符面白名单正则 + `resolve()` 归属校验（`..` 字符全在图片字符类内，由归属校验兜底）。
- 页面布局：左侧文档目录 + 右侧 Markdown 正文；目录按分组固定顺序分节渲染（组标题：入门/指南/参考/运维手册/附录，`group` 空值的根级文档归附录区、README 占索引位），组内按 HELP_DOC_ORDER 动线排序、当前选中项高亮；URL 同步记录当前文档的组内相对路径（`#/help?doc=reference/09-config.md`），刷新后仍停留在该文档；未指定文档时默认渲染根级 `README.md` 目录索引。页面纵向滚动为文档级（滚动条跨标题区域），目录列 sticky 钉住不随页面滚走——滚动形态与钉位常数细则由 dashboard-frontend 域 `document-scroll-unify` 单源承载。
- 渲染：正文渲染标题、列表、表格、代码块与链接；img 元素支持——http(s) 外链 src 原样渲染不经 `/api/help/image` 代理，其余相对路径 src 以当前文档所在目录为基解析（如 `guides/16-*.md` 的 `../images/x.png`）转换为图片端点 URL 后渲染为图片（文档集已分组入子目录，锚定基准即当前文档所在目录）；src 为空的 img 不渲染为可点击链接。`mermaid` 代码块渲染为图形，采用动态 import 按需加载（不放大首屏体积，实例首次初始化后复用），渲染失败回退显示原始代码文本且不白屏；普通代码块保持等宽字体展示。
- 页内导航：正文中指向其它帮助文档的相对链接以**当前文档所在目录**为基解析（如 `runbooks/13-self-update.md` 里的 `../install.md` 解析为根级 `install.md`），命中清单即在帮助页内切换渲染目标，不整页跳出。
- 容错与空态：`docs/help/` 目录缺失或为空时显示「暂无帮助文档」空态，无未捕获异常；单篇文档读取失败时正文区显示错误提示，目录保持可用。
- 移动端：视口宽度 <768px 时目录与正文不并排显示，「文档目录」按钮经统一标题栏 filters 槽位声明（standalone 落顶栏右上角 FiltersSlot 天然右对齐、embed 行壳位 FiltersNode marginLeft:auto 落行右端），点击滑出目录抽屉，内容区只剩正文卡片——控件上移标题栏走 filters 槽位单一定点定式（见 dashboard-frontend 域 `unified-page-title-bar`）；切换文档无横向滚动，正文文字不溢出。桌面分支（左侧目录列形态）保持不变。

## 代码锚点

- 图片读取端点：`core/dashboard/routes/help_routes.py`（_api_help_image）；白名单与 MIME 映射单源 `core/dashboard/server.py`（HELP_IMAGE_NAME_RE / HELP_IMAGE_MIME）
- 前端 img 渲染：`core/dashboard/static/src/pages/help/index.tsx`
- 图片端点用例：`tests/test_dashboard_help_api.py`

## 溯源

- 2026-09-10 2026-09-10-add-dashboard-help-center（spec/archive/2026-09-10-add-dashboard-help-center） — 建立「帮助」菜单与 `/help` 路由、文档清单与单篇正文两个读取端点（动态读盘 + 白名单防穿越）、目录+正文布局与 mermaid 动态渲染、空态容错与移动端适配
- 2026-11-04 unified-page-title-bar（spec/archive/2026-11-16-unified-page-title-bar/） — 顶栏面包屑全局退役，`/help` 位置指示改由标题栏页面标题承担（规则段移除面包屑条款，帮助页迁入统一标题栏控件）
- 2026-11-05 settings-help-document-scroll-unify（spec/knowledge/_inbox/done/settings-help-document-scroll-unify.md） — 布局规则随迁：页面文档级滚动、文档目录 sticky 钉住（滚动形态细则归 document-scroll-unify 单源）
- 2026-11-07 mobile-ui-fixes-1107（spec/knowledge/_inbox/done/mobile-ui-fixes-1107.md） — 移动端规则改写：文档目录按钮迁 filters 槽位落标题栏右侧（standalone 顶栏右上角 / embed 行右端）触发目录抽屉、内容区只剩正文卡片；桌面左侧目录列形态不变
- 2026-12-03 fix-help-center-delivery（spec/changes/fix-help-center-delivery/） — 帮助文档 API 增图片读取端点（扩展名白名单 + resolve 归属校验，与文档端点同构）、前端 markdown 渲染增 img 支持（外链原样、相对 src 锚定 docs/help 根转端点 URL），16 号文档 6 张截图恢复可达；HELP_DOC_ORDER 补登 16 号并配套注册守卫（tests/test_help_doc_registry.py，见 help-doc-registry-guard 页）
- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 帮助中心适配分组 IA：清单端点递归返回相对路径与 `group` 字段、文档端点接受一层组目录相对路径；侧栏按组（入门/指南/参考/运维手册/附录）分节渲染；`?doc=`、文档内相对链接与 img src 改以当前文档所在目录为基解析；路径防护补显式 `..` 片段拒绝
