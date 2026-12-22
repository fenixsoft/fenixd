# Spec Delta: help-center

## MODIFIED Requirements

### Requirement: 帮助页布局与渲染

帮助中心页面 SHALL 采用「左侧分组文档目录 + 右侧正文」布局：目录按组分节渲染，分组固定顺序与组题为 **入门（getting-started）/ 场景（scenarios）/ 指南（guides）/ 参考（reference）/ 运维手册（runbooks）/ 附录（根级文档）**，组键与 `GET /api/help/docs` 返回的 `group` 字段（路径首段目录名，根级为空串）一一对应；组内按 `HELP_DOC_ORDER` 动线排序、当前选中项高亮；`scenarios` 组的界面词条 `help.index.group.scenarios` 中文「场景」、英文「Scenarios」，未覆盖词条回退中文。正文区渲染所选文档的 Markdown（标题 / 列表 / 表格 / 代码块 / 链接 / 图片）。

页面级控件经统一标题栏声明——搜索框与「本页目录」按钮走 `filters` 槽位（落位随壳位自动分流），左侧文档目录列不渲染「文档目录」标题文字；目录分组标题字号 13px、文档条目字号 13px 且按钮上下 padding 5px（DESIGN.md 字号阶内取值）；文档目录按钮文本 MUST 剥离标题尾部一组括号后缀（全角 `（…）` 或半角 `(…)`，仅一层、不递归），仅目录按钮显示面生效——正文 H1、搜索结果、本页目录条目、后端文档 meta 均显示完整标题；桌面侧栏与移动抽屉共用同一目录组件，剥离行为两处一致。配色零新值，零动画。

正文中的 mermaid 代码块 SHALL 渲染为图形（动态 import 按需加载），渲染失败时回退显示原始代码文本且不白屏，普通代码块保持等宽展示；文档内的相对链接 SHALL 以当前文档所在目录为基解析并可在帮助页内导航（切换到目标文档而非整页跳出）；解析后不在帮助文档集内的仓库相对 `.md` 链接（指向 `spec/knowledge/` 能力页）SHALL NOT 触发页内文档切换，按路径文本渲染；img 元素相对 src SHALL 以当前文档所在目录为基解析并转换为图片端点 URL 渲染——其中落在 `diagrams/` 的 `.svg` 按「语义 SVG 图内联渲染」要求内联，其余图片维持 `<img>`。

#### Scenario: 分组目录含场景组
- **WHEN** 桌面视口打开帮助页并展开左侧目录
- **THEN** 目录依次出现入门 / 场景 / 指南 / 参考 / 运维手册 / 附录六节，「场景」节含 `scenarios/` 全部 6 篇并按 HELP_DOC_ORDER 排序；英文界面下该节标题为 Scenarios

#### Scenario: 分组目录与正文联动
- **WHEN** 用户在左侧目录展开「参考」组并点击「配置参考」
- **THEN** 右侧加载并渲染 reference/09-config.md，选中项高亮，URL 同步记录相对路径（如 `#/help?doc=reference/09-config.md`），刷新后仍停留在该文档

#### Scenario: 搜索框与目录按钮落位标题栏
- **WHEN** 桌面视口打开帮助页并进入任一含 h2/h3 的文档
- **THEN** 标题栏右上角自左向右依次为搜索框、本页目录图标按钮、常驻主题切换图标，正文区内无独立搜索行、无「文档目录」标题文字

#### Scenario: 目录按钮文本剥离括号
- **WHEN** 文档标题为「Fenix Harness 全新环境部署手册（Linux / Windows × Claude Code / dsh web）」
- **THEN** 左侧目录（及移动抽屉）该条目按钮只显示「Fenix Harness 全新环境部署手册」，正文大标题仍显示完整标题

#### Scenario: 无括号标题不受影响
- **WHEN** 文档标题不含尾部括号（如「安装引导」）
- **THEN** 目录按钮显示完整标题，行为与既往一致

#### Scenario: 目录密度样式落阶
- **WHEN** 打开帮助页检查左侧目录
- **THEN** 分组标题字号 13px、条目字号 13px、条目按钮上下 padding 5px，全部取 DESIGN.md 字号阶合法值

#### Scenario: mermaid 图渲染
- **WHEN** 打开包含 ```mermaid``` 代码块的文档（如 21-playgroup-workstation.md 的流程图）
- **THEN** 该代码块渲染为可读的 SVG 图形而非原始文本；渲染失败时回退显示原始代码文本且不白屏

#### Scenario: 跨目录相对链接导航
- **WHEN** 用户在 runbooks/13-self-update.md 中点击 `../install.md` 链接
- **THEN** 帮助页以当前文档目录为基解析出根级 install.md 并切换渲染，不离开帮助中心

#### Scenario: 知识页仓库相对链接不触发页内切换
- **WHEN** 文档含指向 `spec/knowledge/domains/` 下能力页的仓库相对 `.md` 链接
- **THEN** 解析结果不在 `HELP_DOC_ORDER` 文档集内，帮助页不调用文档切换、不向文档端点发起越界请求，该链接按路径文本渲染

#### Scenario: 组内图片渲染
- **WHEN** 打开 guides/16-prototype-annotation.md
- **THEN** 文档中 `../images/16-*.png` 引用以当前文档目录为基解析并经图片端点渲染为实际图片

#### Scenario: 默认进入目录索引
- **WHEN** 用户通过菜单进入帮助中心且未指定具体文档
- **THEN** 默认渲染根级 `README.md` 目录索引文档

## ADDED Requirements

### Requirement: 语义 SVG 图内联渲染

`img` 组件对解析后（以当前文档目录为基）落在 `diagrams/` 目录、扩展名为 `.svg` 的引用，SHALL 经图片端点 `GET /api/help/image?name=diagrams/<file>.svg` 取回 SVG 文本并以内联 `<svg>` 元素渲染（而非 `<img>`），使页面 CSS 能作用于图内元素；其余图片（含 `images/` 下的 .svg）维持 `<img>` 渲染不变。判定逻辑 MUST 抽为零依赖纯函数（输入原始 src 与当前文档目录，输出是否内联与端点相对路径），供 node:test 直载。

**净化**：取回的 SVG 文本 MUST 经 `DOMParser`（`image/svg+xml`）解析后仅移植 `<svg>` 根元素及其子树到正文，并在移植前剥离：`<script>`、`<foreignObject>`、`<iframe>`、`<image>`、`<a>`、`<style>` 元素；所有 `on*` 事件属性；取值不以 `#` 开头的 `href` / `xlink:href` 属性（保留 `url(#…)` 与 `#id` 的 marker / defs 内部引用）。净化在客户端进行，与文档源可信度无关（纵深防御，对齐 mermaid `securityLevel: 'strict'` 的既定理由）。原始 alt 文本在 SVG 自带 `aria-label` / `aria-labelledby` 时以 SVG 自带为准，否则写入 `aria-label`。

**词表**：`help.css` SHALL 定义 `.fenix-diagram` 设计词表，所有颜色 MUST 经 CSS 变量取自页面已暴露的 antd token（`--ant-color-text`、`--ant-color-text-tertiary`、`--ant-color-border`、`--ant-color-bg-container`、`--ant-color-fill-secondary`、`--ant-color-primary`、`--ant-color-success`、`--ant-color-warning`；以实现时 `theme.ts` 与既有 help.css 实读为准，变量不存在时取语义等价者），MUST NOT 写死十六进制 / rgb 颜色；字号 MUST 取 DESIGN.md 字号阶：`.fd-n` 14px、`.fd-sub` 12px、`.fd-k` 11px（等宽栈、大写、字距）；字体族取 `DSH_FONT_FAMILY` 同栈与既有等宽栈；MUST NOT 使用 CSS animation / transition（DESIGN.md 静态渲染红线）。强调只允许出现在 `.fd-node.hot` 与 `.fd-edge.entry`（主色），蓝只用于链接（宪法条款）。图宽 100%、高自适应、居中块级。

**容错**：fetch 失败、解析失败或净化后无 `<svg>` 时 MUST 回退为既有 `<img src=端点 URL>` 渲染，不白屏、不抛未捕获异常。

#### Scenario: SVG 图内联且随主题切换
- **WHEN** 打开 03-lifecycle.md 并切换浅色 / 深色主题
- **THEN** 状态机图以 `<svg class="fenix-diagram">` 形态内联在正文中（非 `<img>`），节点底色、文字色与边线色随主题变化，图中无任何硬编码颜色

#### Scenario: 字号落阶与零硬编码色
- **WHEN** node:test 解析 help.css 中 `.fenix-diagram` 规则
- **THEN** `font-size` 声明集合 ⊆ {11, 12, 13, 14, 16, 18, 28}，颜色声明均为 `var(--…)` 形态，零十六进制 / rgb 字面量，零 animation / transition

#### Scenario: 路径判定纯函数
- **WHEN** 以 `../diagrams/state-machine.svg`（文档目录 getting-started/）、`../images/x.svg`、`https://x/y.svg`、`../diagrams/x.png` 调用判定函数
- **THEN** 仅第一例返回内联并给出 `diagrams/state-machine.svg`；其余返回不内联

#### Scenario: 非 diagrams 图片不受影响
- **WHEN** 打开 guides/16-prototype-annotation.md
- **THEN** 六张 PNG 截图仍以 `<img>` 渲染，行为与变更前一致

#### Scenario: 内联失败回退
- **WHEN** 图片端点返回 404 或非 SVG 文本
- **THEN** 该位置渲染为 `<img>`（显示浏览器裂图占位），页面其余内容正常，控制台无未捕获异常

#### Scenario: 恶意 SVG 被净化
- **WHEN** 取回的 SVG 含 `<script>alert(1)</script>`、`<rect onload="…">`、`<a href="https://evil">`、`<image href="https://evil/x.png">`
- **THEN** 渲染结果中不存在 script / a / image 元素与任何 `on*` 属性，`url(#arrow)` 形态的 marker 引用保留

#### Scenario: 图片端点可达 diagrams
- **WHEN** `GET /api/help/image?name=diagrams/state-machine.svg`
- **THEN** 200 且 Content-Type 为 `image/svg+xml`；`name=diagrams/../../x.svg` 与 `name=diagrams/x.txt` 均 400

### Requirement: 阅读动线重排

`core/dashboard/server.py` 的 `HELP_DOC_ORDER` SHALL 重排为以下顺序（上下篇导航与目录组内排序均消费此序）：

1. `README.md`
2. 入门：`getting-started/22-install-quick.md` → `01-quick-start.md` → `23-first-spec-tutorial.md` → `02-concepts.md` → `03-lifecycle.md` → `25-meet-the-agents.md` → `24-why-fenix-works-this-way.md`
3. 场景：`scenarios/30` → `31` → `32` → `33` → `34` → `35`
4. 指南：`guides/05-verification.md` → `07-governance-safeguards.md` → `08-dashboard.md` → `16-prototype-annotation.md` → `17-safety-privacy.md` → `20-best-practices.md` → `26-cost-and-budgets.md` → `21-playgroup-workstation.md`
5. 参考：`reference/04-cli.md` → `09-config.md` → `10-artifacts.md` → `11-logs.md` → `14-knowledge-atlas.md` → `18-api-reference.md`
6. 运维手册：`runbooks/12-faq.md` → `13-self-update.md` → `15-dsh-harness-runbook.md` → `19-upgrade-migration.md` → `27-get-help.md`
7. 附录：`install.md` → `CHANGELOG.md`

清单 SHALL 覆盖 docs/help 递归全集 .md（注册守卫双向一致），`scripts/gen_llms_txt.py --check` 对新清单通过。

#### Scenario: 上下篇按新动线
- **WHEN** 打开 `getting-started/01-quick-start.md` 与 `scenarios/35-after-push.md`
- **THEN** 前者「上一篇」为 22-install-quick、「下一篇」为 23-first-spec-tutorial；后者「下一篇」为 05-verification

#### Scenario: 注册守卫与 llms 通道全绿
- **WHEN** 运行 `tests/test_help_doc_registry.py` 与 `python3 scripts/gen_llms_txt.py --check`
- **THEN** 两者均通过，llms.txt 列出全部 35 篇
