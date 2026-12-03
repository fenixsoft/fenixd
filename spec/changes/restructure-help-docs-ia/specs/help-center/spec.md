## MODIFIED Requirements

### Requirement: 帮助文档读取 API
Dashboard 后端 SHALL 提供只读端点：列出 `docs/help/` 下的文档清单（相对路径、标题与所属组），以及按相对路径返回单篇文档的 Markdown 正文。文档 SHALL 从框架仓库的 `docs/help/` 目录动态读取（每请求实时读盘），使文档更新无需重建前端 dist。端点 SHALL 做路径白名单校验：仅允许读取 `docs/help/` 内已存在的 `.md` 文件（相对路径可含一层组目录，如 `getting-started/01-quick-start.md`），拒绝目录穿越与非白名单路径。

#### Scenario: 获取文档列表
- **WHEN** 前端请求文档清单端点
- **THEN** 返回 `docs/help/` 全部 .md 文件（含组内文档、README.md 与 install.md）的列表，每项含相对路径 `name`、一级标题 `title` 与组标识 `group`（值取路径首段目录名，根级文档为空字符串）；排序按 HELP_DOC_ORDER 阅读动线，未登记者排序兜底追加末尾

#### Scenario: 获取单篇正文
- **WHEN** 前端以合法相对路径（如 `guides/07-governance-safeguards.md`）请求正文端点
- **THEN** 返回该文档的 Markdown 原文

#### Scenario: 拒绝非法路径
- **WHEN** 请求携带 `..` 穿越片段、非 .md 后缀或不存在的相对路径
- **THEN** 返回错误（404/400），不泄露服务器文件系统信息

#### Scenario: 文档更新免重建
- **WHEN** 直接编辑框架仓库 `docs/help/` 下任一文档（含组目录内）并刷新帮助页
- **THEN** 新内容即时生效，无需执行前端构建

### Requirement: 帮助页布局与渲染
帮助中心页面 SHALL 采用「左侧分组文档目录 + 右侧正文」布局：目录按组分节渲染（组标题：入门/指南/参考/运维手册/附录），组内按 HELP_DOC_ORDER 动线排序、当前选中项高亮；正文区渲染所选文档的 Markdown（标题/列表/表格/代码块/链接/图片）。正文中的 mermaid 代码块 SHALL 渲染为图形（动态 import 按需加载），普通代码块保持等宽展示；文档内的相对链接 SHALL 以当前文档所在目录为基解析并可在帮助页内导航（切换到目标文档而非整页跳出）；img 元素相对 src SHALL 以当前文档所在目录为基解析并转换为图片端点 URL 渲染。

#### Scenario: 分组目录与正文联动
- **WHEN** 用户在左侧目录展开「参考」组并点击「配置参考」
- **THEN** 右侧加载并渲染 reference/09-config.md，选中项高亮，URL 同步记录相对路径（如 `#/help?doc=reference/09-config.md`），刷新后仍停留在该文档

#### Scenario: mermaid 图渲染
- **WHEN** 打开包含 ```mermaid``` 代码块的文档（如生命周期篇的状态图）
- **THEN** 该代码块渲染为可读的 SVG 图形而非原始文本；渲染失败时回退显示原始代码文本且不白屏

#### Scenario: 跨目录相对链接导航
- **WHEN** 用户在 runbooks/13-self-update.md 中点击 `../install.md` 链接
- **THEN** 帮助页以当前文档目录为基解析出根级 install.md 并切换渲染，不离开帮助中心

#### Scenario: 组内图片渲染
- **WHEN** 打开 guides/16-prototype-annotation.md
- **THEN** 文档中 `../images/16-*.png` 引用以当前文档目录为基解析并经图片端点渲染为实际图片

#### Scenario: 默认进入目录索引
- **WHEN** 用户通过菜单进入帮助中心且未指定具体文档
- **THEN** 默认渲染根级 `README.md` 目录索引文档
