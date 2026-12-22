# Fenix Harness 界面设计宪法（DESIGN.md）

本文档是 Fenix Harness 界面设计语言单一事实源，按「通用条款 / 一般域 / 例外域 / 待裁决段」
四段组织（出处：2026-10-31-design-md-governance-design.md 定稿）。修正案三步程序：
用户定稿事件取得回写资格 → AI 提出 diff 级提案 → 用户确认后 AI 写入；agent 任何
时刻无直写权。SPEC 涉偏离宪法须在设计文档写偏离声明段（偏离条目 + 理由 + 适用
范围），审计以「未声明偏离」为真违规判据。本文档只记录现状，不立新宪；每条正式
条款标注出处，无出处条目进待裁决段。

## 红线（全域生效，违反即审计真违规）

- 静态渲染红线：布局与配色一次性静态渲染——禁 CSS animation / transition / SMIL 与
  一切装饰性动效（插画、动画角色、吉祥物），数据更新走重渲染不走动画。（出处：
  spec/archive/2026-10-31-add-command-center specs/command-center-console-ui「无动画
  /插画」Scenario + design.md D6；docs/superpowers/specs/2026-10-25-agent-topology-
  bigscreen-design.md）
- null 口径红线：数值 / 指标类数据缺口（null / undefined / 口径不可得）一律显示
  「—」，颜色与数字都不得伪装缺口——MUST NOT 显示 0（0 与「口径不可得」语义不同）；
  文本型未知值可用中文限定词（「未知 run」「时长未知」），不强制「—」。（出处：
  command-center-console-ui spec「null 指标 MUST 显示『—』而非 0」+ shared.ts 常量
  表注记；2026-10-31 用户裁决 C2 措辞澄清，首轮审计文本占位核对）
- 配色单源红线：界面颜色只准取自本宪法 token 表（一般域 antd token + 宿主对齐
  覆盖表，实现单源 core/dashboard/static/src/theme.ts；大屏域四色单源
  + 派生色，实现单源 shared.ts 常量表），MUST NOT 散落硬编码新色值。（出处：
  shared.ts 常量表「集中管理、组件内不散落硬编码色值」注记，2026-10-28
  LaneCard 重设计定稿；一般域 theme.ts 单源指针为 2026-11-03 宿主对齐改造
  增补）
- 字号与数字排版：数值指标一律 tabular-nums 等宽字体排版，保证纵向可比对齐；
  适用范围全域强制（含一般域浅色页数值列，存量缺样式的列补
  fontVariantNumeric，列改代码清单）。（出处：shared.ts OrgGrid 注记 2026-10-28
  定稿；2026-10-31 用户裁决 #3 全域强制，首轮审计 a-5）
- antd 陷阱红线（反模式族，涉布局 / 表单 / 样式，踩中即返工）：① Row 会吞
  draggable（拖拽交互勿放 Row 内）；② Form label inline-flex 两栏对齐陷阱；
  ③ css-in-js 特异性压制既有样式；④ 移动端视口「改布局不改宽度」。（出处：
  2026-10-31 定稿 §3.1，事故记忆沉淀；④ 另见
  spec/archive/2026-09-13-fix-mobile-breakpoint-hook-tables）
- 迁移件豁免：经用户裁决豁免的第三方迁移组件族保留其原视觉语言，不适用静态渲染
  红线；豁免族清单在本条登记，新迁移件入族须走修正案程序。现有豁免族：
  claude-msg / claude-composer（迁移自 claudecodeui，含 tailwind transition-* 类）。
  （出处：2026-10-31 用户裁决 C1 豁免；首轮审计 a-1 发现；SessionComposer.tsx:2-4 /
  ToolCard.tsx:1-2 迁移注记）

## 通用条款（跨域共享）

- 字号阶纪律：字号只准取自既定阶 11 / 12 / 13 / 14 / 16 / 18 / 28（11-12 副文本 /
  13-14 正文 / 16-18 区块标题与强调 / 28 大数值指标），MUST NOT 随手夹 15 / 17 /
  20 / 24 等阶外值（存量脱阶散值合计 6 处，列改代码清单收敛）。（出处：2026-10-31
  用户裁决 #1 宽阶定稿；现状普查 scan-type-null.txt，首轮审计）
- 数据墨水优先：界面以数据为主语，小号标签 + 静态细线 + 高密度排布；灰字走 antd
  token colorTextTertiary，不手写灰色。（出处：command-center-console-ui spec 风格
  条款；app.tsx 注记「灰字走 colorTextTertiary 适配未来暗色主题」）
- Bento 磁贴圆角固定 12px：凡 Bento 磁贴形态的白磁贴（现产 overview 统计卡与
  项目台账磁贴 `.ov-bento` 及后续同语态新增面），border-radius 一律 12px，
  MUST NOT 回调 16px 或逐页散值；胶囊徽标 999px 不变，一般域 antd 控件圆角
  6/4/8 条款不受影响（本条是磁贴形态级规则，非 theme 级 borderRadius 覆写）。
  （出处：2026-11-06 用户指令「border-radius 从 16px 改为 12px，作为固定规则
  写入 DESIGN.md」，overview 台账对齐 v2 改造中提出，全站统一适用；实现单源
  global.less overview 镜像）。**灰底准例（仅配置页）**：settings 卡片经同日用户指令准离
  本条——圆角 10px + 边框加深 #d7d7d7（浅灰卡底 #f6f6f6 上 #eef2f7 发丝线
  不可辨，边框不可见即失效），MUST NOT 推广至白底磁贴页。

## 一般域（默认法：overview / projects / settings / help / activities）

- 基线：antd 浅色 token 算法为基，ConfigProvider 挂「宿主对齐覆盖表」（实现面
  theme.ts 常量单源）。覆盖表逐键注明 dsw 源键：主色黑系 #0f1115（dsw
  alias-brand-primary=neutral-bluish-1000，hover #43454a=bluish-750）、链接与
  info #4176e6（deepseek-500——蓝只留给链接、输入焦点、info 语义）、状态色
  success #22c55e / error #ec1313 / warning #f59e0b（dsw state-success/error/
  warn-primary）、文字四阶 #0f1115 / #61666b / #81858c / #adb2b8（dsw
  label-primary/secondary/tertiary/caption）、边框黑 alpha 0.16 与 0.10（dsw
  border-l4/l2）、圆角维持 antd 默认值 6 / 4 / 8（2026-11-03 用户裁决：不引入
  dsw radius 阶，卡片与控件还原 antd 原圆角；首版曾挂 12/8/16 与 Tag 胶囊
  999px，同日撤回；theme.ts 注明 MUST NOT 挂 borderRadius 覆写）、控件高
  32 / 28
  （dsh 基元 Input 32px、Button sm 28px）、输入焦点蓝 + 蓝光圈（dsw
  Input.module.css focus=state-business-primary）、Table 表头 bluish-50 底 +
  次级文字（dsw markdown-table-head 语义）、Tag 胶囊 999px（dsw Tag 基元）、
  Menu 行高 36 + 选中冷灰 rgba(38,49,72,0.10)（dsh 侧栏行基线与交互底）。
  页面标题 18px/700（字号阶 16-18 档；antd PageContainer 默认 20px 为阶外值）；
  字体栈逐字对齐 dsw-font-family（中文回退前移，global.less 与 theme.ts 同源）。
  （出处：2026-11-03 用户指令「dashboard 嵌入 dsh web 无割裂感」宿主对齐改造；
  token 源=@deepseek-ai/dsh-client-ui-theme 0.2.0-rc.2 --dsw-* alias 表 +
  dsh-client-ui-primitives 基元 CSS。原条款「状态色沿用 antd 语义色默认值」
  （2026-10-31 用户裁决 #4）被本条覆盖：语义色仍走 antd token 通道，值域换轨
  dsh state palette）
- 数据编码色豁免：SPEC / 用户指定的数据编码色不随宿主对齐换轨——「同 ramp、
  空条可辨」等指定语义优先于 UI chrome 对齐。现有豁免：进度条阶段 ramp
  （progressPhase.ts TRACK_LIGHT impl 蓝 #1677ff / GATES gates 橙 / TRACK_GREEN
  verify 绿 / TRACK_CYAN 出题青，含 ProjectCards.tsx 同族）、agent 分类色板
  （IntroduceRow.tsx AGENT_PALETTE，图表可辨色相）、runVisual.ts STATUS_HEX
  （大屏域 utilities）。新数据编码色入本清单登记。（出处：2026-11-03 宿主
  对齐改造裁决；原指定出处见各文件注记——TRACK_GREEN 用户指定色、GATES_STROKE
  spec 任务 5.1 指定色）
- 浅灰卡片定制：settings 页卡片底 #f6f6f6、卡头 #efefef；适用范围明示仅 settings
  页，不推广一般域，其余页维持 antd 默认卡底。（出处：2026-10-31 定稿 §3.2 收录；
  core/dashboard/static/src/global.less settings 页实证；2026-10-31 用户裁决 #2）
- Radio 按钮组激活态固定黑底白字：并排 Radio 过滤控件（optionType="button"，
  现存消费面=overview 运行态筛选、projects 类型/归档过滤，后续同语态过滤组
  一律沿用）激活项一律黑底白字 #0f1115（= 一般域主色黑系），
  非激活项保持 antd 描边态；MUST NOT 回退 antd 缺省激活底或逐页散值覆写。
  实现单源 global.less `.ov-radio-dark` 覆写类（Radio.Group 挂类即得）。（出处：
  2026-11-06 用户指令「参考 overview 的 radio 控件样式处理，并将该样式写入
  DESIGN.md」——projects 过滤组对齐 overview 时升格为一般域条款）
- 布局惯例：导航 + 分区卡片 + 表格为主干；页面级抽风风格创新不做，与既有页协调。
  （出处：fenix-dashboard 归档系列定稿现状；2026-10-29-ui-prototype-loop-design.md
  「与画像既有布局惯例协调」）
- 页面内容区间距：滚动页内容区**左右留白 15px**（单源 theme.ts dshLayoutToken
  `paddingInlinePageContainerContent`；pro-layout 缺省回填 `||40` 会吞 0 值，
  生效靠对象尾部 spread 传导）；内容区**顶呼吸带 16px**（顶栏/标题行与首卡之
  间的垫高，页级标记类 + `:has()` 作用于 ant-layout-content，现存消费面=
  overview-page、spec-detail-page 两页；embed 行壳位档豁免归零、下游
  PageContainer 改垫 24px 防 sticky 起滚位移）。MUST NOT 逐页自带第二留白源或
  散落第二套顶垫数值。**例外：activities 运维页左右留白归零**（2026-11-13
  用户指令「左右侧间距减少 15px」——15px→0 表格全幅铺开；页级标记类
  `.activities-page` + global.less `:has()` 作用 children-container，移动端
  <768px 回填全站 12px 档；标题带/磁贴内边距不受本条影响）。（出处：左右
  15px=2026-11-04 内容区留白治理；顶呼吸带 16px=2026-11-05 用户指令 overview
  顶垫，2026-11-06 用户指令「参考 overview 界面修改并将页面上、左右间距的数值
  写入 DESIGN.md」推广至 SPEC 详情页并升格本条款；运维页归零=2026-11-13 用户
  指令）
- SPEC 列表页移动端内容区背景：白底：<768px 时 SPEC 列表页（projects DevTab
  移动编排分支）内容区底色取白 #ffffff（单源 theme.ts `SPEC_LIST_MOBILE_BG`），
  与白磁贴卡列表同底、发丝边分界；MUST NOT 扩散到其它页面或桌面分支（桌面内容区零改动，
  由 add-spec-list-mobile-style 桌面零改动守卫钉住）。值为通用白，2026-11-07 用户指令
  由 2026-11-06 原型批注指定的 #E3E3E3 灰底改白，**已登记偏离色**登记随值退役——
  改值仍须同走本附则修正案程序并同步 theme.ts 单源与
  spec/changes/add-spec-list-mobile-style design.md 偏离声明。（出处：2026-11-07
  用户指令「spec列表页面中，表格背后的灰色背景改为白色」；前值出处 2026-11-06
  用户原型批注指定色值 #E3E3E3 + add-spec-list-mobile-style SPEC 定稿）
- Markdown 渲染共享层（`src/components/markdown-shared.tsx`）：提示词面板、SPEC 文档弹窗、
  知识页签、质量页签、自省面板与帮助页等全部 Markdown 面共用同一套 components 映射，
  帮助页只覆盖行为项（mermaid 拦截、标题 id、语义 SVG 内联、页内链接、连续截图图库
  归并——两张及以上相邻独立截图并排为一行 2–4 张缩略卡，`p` 组件按段落起始行查表
  渲染、非图库段落委托共享层），MUST NOT 覆盖
  样式项。标题阶 h1 28 / h2 16 / h3 14 / h4–h6 14（全部阶内；原 h1 24 为阶外值，归阶）；
  段落与列表 14/1.9；围栏代码块底 `#f6f8fa`（深档取 theme.ts 常量）13/1.6；表格通宽灰
  细线。**行内代码 chip 字色取链接色**（`useDshPalette().link`，底 `rgba(135,131,120,.15)`
  中性双档、等宽 `CODE_CHIP_FONT`、0.9em、圆角 4）——本条是「蓝只留给链接、输入焦点、
  info 语义」条款的登记例外：行内代码与链接同属引用性片段，需要与正文的唯一强调色区分。
  围栏代码块带 `language-xxx` 类名且语言已注册时经 PrismLight 高亮（react-syntax-highlighter
  轻量构建，语言集与主题单源 `src/components/prismLight.ts`：oneLight / oneDark 按档，与项目
  首页文件查看、聊天消息同源；无类名、显式纯文本或未知语言保持纯文本 pre）。
  （出处：2026-12-16 用户裁决「当前共享层代码字色挺好的，写进 DESIGN.md；H1 应当是
  24→28」；落地 SPEC rewrite-help-docs-for-users 验收后的渲染同源修正；同日用户指令
  「文档代码块引入语言高亮」）

## 例外域（特别法，逐域小节）

> 每个例外域 = 用途声明 + 域专属 token + 与一般域的偏离清单。新增界面域（如未来
> 移动应用）按同一模板增小节即可，不改通用条款与一般域；MUST NOT 为未出现的域
> 预写内容。

### 例外域：大屏域（spec-topology 拓扑大屏）——已退役

> 大屏域原为 `layout:false` 脱壳深色大屏的例外条款域（spec-topology 拓扑大屏
> 单成员；collab-graph 协作图谱大屏此前已删除，指挥中心 2026-11-04 黑改白
> 退出本域回归一般域，原「深蓝黑四色单源」域专属 token 表随迁移一并退役，
> 历史值见 spec/archive/2026-10-31-add-command-center）。
> **2026-11-08 用户指令退役**：SPEC 协作拓扑大屏（脱壳页面、路由、SPEC 列表
> 菜单入口与后端派生端点）整体删除，本域成员清零、条款随之失效（历史条款见
> spec/archive/2026-10-30-add-spec-topology-bigscreen 与 git 历史）。

### 例外域：v2 商业化界面域（redesign-dashboard-v2-ui）——已退役

> 2026-11-05 立项的 Bento 磁贴设计语言域，曾以 /v2/ 路由前缀与既有页面并存。
> **2026-11-07 用户指令整体退役**：pages/v2/ 目录（六页 + theme.tsx + v2.less +
> shared.tsx）与 /v2/* 路由全部删除，原版页面恢复为唯一界面，本域条款随之
> 失效（历史条款与六张定稿原型见 spec/changes/redesign-dashboard-v2-ui 及
> -mobile 两个 SPEC 目录）。其「磁贴圆角 12px」已先行升格为通用条款继续生效；
> 一般域各页曾对齐 v2 的样式值保留现状（出处注记中的 v2 指涉均为历史出处）。
> 域专属 token 表与偏离清单不再赘述，见 git 历史本文件上一版本。

## 待裁决段（普查无出处条目，留用户逐条裁决；裁决后经修正案入正式条款）

- 宿主暗色主题联动缺口（2026-11-03 宿主对齐改造时登记，非样式条款、系立项
  候选）：dsh web 有 Light / Dark / System 三态主题，面板桥 iframe src 不携带
  主题参数、dashboard 恒浅色渲染——宿主切暗色主题时主面板出现白底割裂。
  治理需跨仓两改（桥传主题 + dashboard antd dark algorithm 适配），是否立项
  待用户裁决；裁决前 dashboard 按浅色单主题维护。（出处：2026-11-03 探索
  dsh-client-ui-theme 亮暗双 alias 表 + embedMount.ts 仅 embed/apiBase 双参实证）

（首轮 4 条已于 2026-10-31 经用户裁决转入正式条款，见各条出处注记；后续审计
新发现的无出处条目按本段机制继续登记。）

## 附则：修正案程序与偏离声明

- 修正案三步：① 用户定稿事件（原型批准 / SPEC 定稿 / 明示裁决）取得回写资格，不
  自动生效；② AI 提 diff 级提案（新增/修改哪条、放哪个域、出处标注）；③ 用户确认
  后 AI 执行写入。agent 任何时刻无直写权，用户定稿事件本身 MUST NOT 自动触发回写。
  （出处：2026-10-31 定稿 §7；spec/changes/add-design-md-governance governance spec）
- SPEC 级偏离声明格式：偏离条目 + 理由 + 适用范围（哪域/哪屏/哪组件）。已声明偏离
  审计时核对例外域条款覆盖；未声明偏离判真违规进改代码清单。（出处：2026-10-31
  定稿 §6）
