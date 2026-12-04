# Dashboard 帮助中心

<!-- knowledge: capability=help-center rev=8
     sources=spec/archive/2026-09-10-add-dashboard-help-center,spec/archive/2026-11-16-unified-page-title-bar,spec/knowledge/_inbox/done/settings-help-document-scroll-unify.md,spec/knowledge/_inbox/done/mobile-ui-fixes-1107.md,spec/changes/fix-help-center-delivery,spec/changes/restructure-help-docs-ia,spec/changes/expand-help-docs-coverage-ux,spec/changes/revise-help-page-layout -->

Dashboard 内置的框架使用帮助入口：侧边栏直达的帮助中心页面，在线阅读 `docs/help/` 帮助文档集，文档更新无需重建前端。

## 规则

- 入口与导航：侧边栏设「帮助」菜单项（QuestionCircle 图标，路径 `/help`），菜单位于「运维」之下，完整顺序为概览、项目、设置、运维、帮助；页面标识由统一标题栏承载（顶栏渲染标题「帮助」）。
- 文档与反馈 API（读取端点只读、后端标准库实现零新依赖）：
  - `GET /api/help/docs` 递归列出框架仓库 `docs/help/` 全部合法 `.md` 文档（覆盖 getting-started/guides/reference/runbooks 组内子目录），返回 `[{name, title, group}]`：`name` 为相对 `docs/help/` 的 POSIX 路径（如 `guides/07-governance-safeguards.md`），`title` 取文档一级标题，`group` 取路径首段目录名（根级文档为空字符串）。`README.md` 置顶，其余按 HELP_DOC_ORDER 组内相对路径阅读动线排序（core/dashboard/server.py），未登记者排序兜底字典序追加且被注册守卫测试（tests/test_help_doc_registry.py）机械证明不可达；非 `.md` 文件不入清单。
  - `GET /api/help/doc?name=<相对路径>` 返回单篇文档的 Markdown 原文，相对路径可含一层组目录（如 `guides/07-governance-safeguards.md`）。
  - `POST /api/help/feedback` 追加写 `.fenix/help_feedback.jsonl`（框架根，每行 `{"doc", "verdict", "comment", "ts"}`，不含用户身份信息；消费与告警面非本期范围，只落盘）：doc 须在 HELP_DOC_ORDER 清单内、verdict ∈ {useful, useless}、comment 可选 ≤500 字符，无效载荷 400 不落盘；落盘目录创建或追加写失败 500（泛化文案，errno 与绝对路径仅日志留痕）；成功 200 `{ok: true}`。行完整性靠「整行一次 write + 进程内锁」保证。
  - `GET /api/help/image?name=<相对路径>` 返回 docs/help/ 内文档引用的本地图片文件字节：相对路径白名单 `^[A-Za-z0-9._/-]+\.(png|jpg|jpeg|gif|webp|svg)$`（允许 images/ 一层子目录）+ 扩展名→MIME 映射（png/jpg/jpeg/gif/webp/svg，按扩展名显式枚举、未知扩展名拒绝而非猜测 Content-Type）+ `resolve()` 归属校验，与文档端点路径防护同构；白名单/穿越 400、不存在 404、读失败 500（泛化文案，errno 与绝对路径仅日志留痕）；`is_file()` 通过后读取遇 ENOENT/ENOTDIR 的竞态仍按 404（对齐文档端点惯例）。
  - 文档与图片每请求实时读盘（`HELP_DOCS_DIR` 指向框架根 `docs/help/`），编辑文档或图片后刷新页面即生效，无需执行前端构建。
- 路径防护：文档相对路径必须匹配白名单 `^[A-Za-z0-9._/-]+\.md$`（允许一层组目录），不匹配返回 400；路径段含 `..` / `.` / 空段（`//`、首尾斜杠）或超过一层组目录同样返回 400（`getting-started/../README.md` 这类片段能过字符面初筛且 resolve 后仍在 `docs/help/` 内，故须显式拒绝）；`resolve()` 后不落在 `docs/help/` 内（目录穿越）返回 400；目录缺失或文件不存在返回 404；错误响应不泄露服务器文件系统信息。图片端点（`/api/help/image`）同构双保险：字符面白名单正则 + `resolve()` 归属校验（`..` 字符全在图片字符类内，由归属校验兜底）。
- 页面布局：左侧文档目录 + 右侧 Markdown 正文；左目录列不再渲染「文档目录」标题文字（列表直起分组节）；目录按分组固定顺序分节渲染（组标题：入门/指南/参考/运维手册/附录，`group` 空值的根级文档归附录区、README 占索引位），组内按 HELP_DOC_ORDER 动线排序、当前选中项高亮；目录密度取 DESIGN.md 字号阶低档——分组标题 13px、文档条目 13px、条目按钮上下 padding 5px（左右 8px 不变）；文档目录按钮文本剥离标题尾部一组括号后缀（全角 `（…）` 或半角 `(…)`，仅一层不递归，正则 `[（(][^（()）]*[)）]\s*$`）——仅目录按钮显示面生效（桌面侧栏与移动抽屉共用 HelpMenu 两处一致），正文 H1、搜索结果、本页目录条目、后端 meta 均显示完整标题。URL 同步记录当前文档的组内相对路径（`#/help?doc=reference/09-config.md`），刷新后仍停留在该文档；未指定文档时默认渲染根级 `README.md` 目录索引。页面纵向滚动为文档级（滚动条跨标题区域），目录列 sticky 钉住不随页面滚走——滚动形态与钉位常数细则由 dashboard-frontend 域 `document-scroll-unify` 单源承载。
- 渲染：正文渲染标题、列表、表格、代码块与链接；img 元素支持——http(s) 外链 src 原样渲染不经 `/api/help/image` 代理，其余相对路径 src 以当前文档所在目录为基解析（如 `guides/16-*.md` 的 `../images/x.png`）转换为图片端点 URL 后渲染为图片（文档集已分组入子目录，锚定基准即当前文档所在目录）；src 为空的 img 不渲染为可点击链接。`mermaid` 代码块渲染为图形，采用动态 import 按需加载（不放大首屏体积，实例首次初始化后复用），渲染失败回退显示原始代码文本且不白屏；普通代码块保持等宽字体展示。
- 小节目录 TOC：阅读区正文列右侧渲染当前文档小节目录列（sticky 钉位同左侧目录列对称），仅含 h2/h3 小节；**默认收起不渲染**——由标题栏「本页目录」图标按钮（复用 `help.index.pageToc` 词条作 tooltip/aria，DshIconButton 壳与主题钮同源）点击切换展开/收起，展开形态为既有右栏列（条目上下各 +2px 间距），正文区宽度随展开/收起变化；当前文档无 h2/h3 时按钮与列均不渲染；折叠状态为页内会话态（组件 state 不持久化，刷新回默认收起，切换文档状态保留）；点击目录项平滑滚动到对应小节，滚动时按「最后一个顶部已越过标题带下缘（96px 阈值）的标题」高亮当前项。锚点跳转带收敛守卫：平滑滚动发出 1.6s 后检查目标标题视口顶是否已落 scrollMarginTop 上缘带（容差 2px），未到位即瞬时补落——无头/降帧环境下平滑动画可能停滞数秒，真实浏览器 <1s 收敛守卫不触发；连续跳转作废在途守卫，目标元素卸载不补落。移动端 TOC 以折叠面板落正文文首（形态不变）。标题提取与锚点 id 生成复用单一 utils 模块（`core/dashboard/static/src/pages/help/helpUtils.ts` 的 extractHeadings / githubSlug），与渲染管线的 heading id 及 lint 侧 slug 算法三方一致（双端同源约定见 docs-lint 能力页）。
- 站内搜索（纯前端内存倒排、零后端搜索端点）：进入帮助中心时在文档清单就绪后逐篇并发拉取全部正文，按小节切片建索引（中文按字符 bigram、孤立 CJK 字保留 unigram、英文按 `\w+` 词边界切词并小写化），查询走倒排求交（AND），交集空回退并集按命中数排序；英文查询 token 做词首前缀展开（「depend」命中 depends/depends_on 等长词）。结果展示文档标题 + 命中小节（top2）+ ±40 字符上下文摘录，点击结果打开对应文档（可带锚点直达）。搜索框落位（revise-help-page-layout 起）：桌面分支经统一标题栏 `filters` 槽位渲染（宽 280px、antd small 档，位于「本页目录」按钮与常驻主题切换图标左侧，测试锚 `data-testid="help-search-titlebar"`）；移动端保持正文卡上方既有位置不变；索引构建与查询逻辑零改动。全量正文内存索引按当前文档集规模（全集 23 篇）设计；文档数量大幅增长后需立项后端化，不在前端方案内预扩容。
- 上下篇导航：每篇文档阅读区底部按 HELP_DOC_ORDER 阅读动线渲染「上一篇 / 下一篇」链接（点击切换文档）；动线首篇无上一篇、末篇无下一篇（单侧渲染）。
- 文档反馈：页面 **MUST NOT 渲染反馈入口**（「这篇文档对您有帮助吗？」反馈条及组件已随 revise-help-page-layout 整体移除，双语 `help.index.feedback*` 词条同步清理）；后端 `POST /api/help/feedback` 端点与 `.fenix/help_feedback.jsonl` 落盘链路保留不变（doc 须在 HELP_DOC_ORDER 清单内、verdict ∈ {useful, useless}、comment 可选 ≤500 字符，无效载荷 400 不落盘）——数据面未来可能换入口复用，删端点属另一变更的决策范围。
- 页内导航：正文中指向其它帮助文档的相对链接以**当前文档所在目录**为基解析（如 `runbooks/13-self-update.md` 里的 `../install.md` 解析为根级 `install.md`），命中清单即在帮助页内切换渲染目标，不整页跳出。
- 容错与空态：`docs/help/` 目录缺失或为空时显示「暂无帮助文档」空态，无未捕获异常；单篇文档读取失败时正文区显示错误提示，目录保持可用。
- 界面双语最小集：帮助页界面文案（搜索框占位/组标题/上一篇下一篇/本页目录）接入前端既有双语机制（fenix.locale 词条），键落 `help.*` 域：中文为唯一中文源（zh-CN.ts），英文经 enOverrides 覆写，未覆盖词条自动回退中文不出现空白；正文内容不翻译。
- 移动端：视口宽度 <768px 时目录与正文不并排显示，「文档目录」按钮经统一标题栏 filters 槽位声明（standalone 落顶栏右上角 FiltersSlot 天然右对齐、embed 行壳位 FiltersNode marginLeft:auto 落行右端），点击滑出目录抽屉，内容区只剩正文卡片——控件上移标题栏走 filters 槽位单一定点定式（见 dashboard-frontend 域 `unified-page-title-bar`）；切换文档无横向滚动，正文文字不溢出。桌面分支（左侧目录列形态）保持不变。

## 代码锚点

- 图片读取端点：`core/dashboard/routes/help_routes.py`（_api_help_image）；白名单与 MIME 映射单源 `core/dashboard/server.py`（HELP_IMAGE_NAME_RE / HELP_IMAGE_MIME）
- 反馈端点与校验分支：`core/dashboard/routes/help_routes.py`（_api_help_feedback_post / HELP_FEEDBACK_VERDICTS）；路由注册 `core/dashboard/routes/base.py`
- 前端体验项：`core/dashboard/static/src/pages/help/index.tsx`（img 渲染、TOC 折叠/搜索/上下篇组件、目录括号剥离 helper stripBracketSuffix；测试锚 help-toc-toggle / help-search-titlebar / help-doc-toc）；密度样式 `core/dashboard/static/src/pages/help/help.css`；slug 与标题提取单源 `core/dashboard/static/src/pages/help/helpUtils.ts`（githubSlug / extractHeadings / tokenize）
- 图片与反馈端点用例：`tests/test_dashboard_help_api.py`

## 溯源

- 2026-09-10 2026-09-10-add-dashboard-help-center（spec/archive/2026-09-10-add-dashboard-help-center） — 建立「帮助」菜单与 `/help` 路由、文档清单与单篇正文两个读取端点（动态读盘 + 白名单防穿越）、目录+正文布局与 mermaid 动态渲染、空态容错与移动端适配
- 2026-11-04 unified-page-title-bar（spec/archive/2026-11-16-unified-page-title-bar/） — 顶栏面包屑全局退役，`/help` 位置指示改由标题栏页面标题承担（规则段移除面包屑条款，帮助页迁入统一标题栏控件）
- 2026-11-05 settings-help-document-scroll-unify（spec/knowledge/_inbox/done/settings-help-document-scroll-unify.md） — 布局规则随迁：页面文档级滚动、文档目录 sticky 钉住（滚动形态细则归 document-scroll-unify 单源）
- 2026-11-07 mobile-ui-fixes-1107（spec/knowledge/_inbox/done/mobile-ui-fixes-1107.md） — 移动端规则改写：文档目录按钮迁 filters 槽位落标题栏右侧（standalone 顶栏右上角 / embed 行右端）触发目录抽屉、内容区只剩正文卡片；桌面左侧目录列形态不变
- 2026-12-03 fix-help-center-delivery（spec/changes/fix-help-center-delivery/） — 帮助文档 API 增图片读取端点（扩展名白名单 + resolve 归属校验，与文档端点同构）、前端 markdown 渲染增 img 支持（外链原样、相对 src 锚定 docs/help 根转端点 URL），16 号文档 6 张截图恢复可达；HELP_DOC_ORDER 补登 16 号并配套注册守卫（tests/test_help_doc_registry.py，见 help-doc-registry-guard 页）
- 2026-12-03 restructure-help-docs-ia（spec/changes/restructure-help-docs-ia/） — 帮助中心适配分组 IA：清单端点递归返回相对路径与 `group` 字段、文档端点接受一层组目录相对路径；侧栏按组（入门/指南/参考/运维手册/附录）分节渲染；`?doc=`、文档内相对链接与 img src 改以当前文档所在目录为基解析；路径防护补显式 `..` 片段拒绝
- 2026-12-03 expand-help-docs-coverage-ux（spec/changes/expand-help-docs-coverage-ux/） — 帮助中心五项体验：小节 TOC（标题提取单源 utils + 滚动高亮；修复轮补锚点跳转收敛守卫——无头环境平滑滚动停滞数秒致落点迟到，1.6s 超窗瞬时补落）、站内搜索（前端内存倒排、中文 bigram/英文词边界+词首前缀）、上下篇动线导航、文档反馈端点与组件（POST /api/help/feedback → .fenix/help_feedback.jsonl）、导航界面双语最小集（help.* 词条域）
- 2026-12-04 revise-help-page-layout（spec/changes/revise-help-page-layout/） — 帮助页布局修订（ui-debug 批注环 round 1 八条意见）：站内搜索框移入标题栏 filters 槽位（280px small 档，位于本页目录按钮与主题切换图标左侧；正文头部独立行退役）、右栏 TOC 默认收起+标题栏图标按钮切换（页内会话态不持久化，无 h2/h3 双隐藏）、左目录「文档目录」标题块移除+密度落阶（组标题/条目 13px、按钮上下 padding 5px）、目录按钮文本剥离尾部一组括号（仅显示面，正文/meta 不动）、文档反馈条移除（help.index.feedback* 词条清理；POST /api/help/feedback 端点与落盘保留）、TOC 条目间距 +2px
