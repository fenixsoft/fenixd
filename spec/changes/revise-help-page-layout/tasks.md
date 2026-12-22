# Tasks: revise-help-page-layout

## Deliverables

```yaml
- path: core/dashboard/static/src/pages/help/index.tsx
  kind: modify
- path: core/dashboard/static/src/pages/help/help.css
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
```

## 1. 标题栏控件落位与 TOC 折叠（core/dashboard/static/src/pages/help/index.tsx）

- [x] 1.1 桌面分支：站内搜索框从正文头部独立行（现 1145-1147 行区域）移入 `PageTitleBar` 的 `filters` 槽位声明——`Input` 组件 `size="small"`、宽度 280px，保留既有占位文案、索引查询与结果下拉逻辑零改动；移动端分支（1057-1105 行区域）搜索框位置不变（正文卡上方），移动端 `filters` 仍传既有目录抽屉按钮
- [x] 1.2 新增页内会话态 `tocOpen`（`useState(false)`，不持久化）：标题栏 filters 槽位在搜索框右侧新增「本页目录」图标按钮（tooltip/aria 复用既有词条 `help.index.pageToc`，零新增词条键），点击切换 `tocOpen`；按钮仅 `hasDocToc`（当前文档含 h2/h3）时渲染；落位在常驻主题切换图标左侧（filters 槽位内自左向右：搜索框、目录按钮；standalone 顶栏与 embed 行壳位经 PageTitleBar 既有分流自动落位）
- [x] 1.3 右栏 TOC 列（1180-1194 行区域）渲染条件由 `hasDocToc` 改为 `tocOpen && hasDocToc`：默认收起不渲染右栏列，展开时正文区宽度随之变化；`DocToc` 组件内部 sticky 常数 `HELP_TOC_STICKY_TOP = isEmbedMode() ? 60 : 56`、maxHeight 计算与滚动高亮逻辑零改动（helpPageScroll.test.mjs 钉定项不破坏）
- [x] 1.4 移除左侧文档目录列顶部「文档目录」标题块（1167-1169 行区域），HelpMenu 目录列表保留；移除后无孤儿词条（`help.index.docToc` 仍由移动端按钮/抽屉标题消费，仓库无 `help.index.docsList` 键）
- [x] 1.5 新增模块内 helper：剥离标题尾部一组括号后缀（全角 `（…）` 或半角 `(…)`，正则形如 `/[（(][^（()）]*[)）]\s*$/`，仅一层、不递归、不处理标题中部括号），应用于 HelpMenu 按钮文本渲染处（组件 420-457 行区域，桌面侧栏与移动抽屉共用故两处一致）；正文 H1、搜索结果、TOC 条目、后端 meta 不经过该 helper

## 2. 目录密度样式与反馈条移除

- [x] 2.1 core/dashboard/static/src/pages/help/help.css：`.help-menu-group-title` 字号 12px→13px；`.help-menu-item` 字号 14px→13px；`.help-menu-item > button` 上下 padding 8px→5px（左右不变）；全部落 DESIGN.md 字号阶 11/12/13/14 档，零新色值、零动画
- [x] 2.2 DocToc 条目间距：core/dashboard/static/src/pages/help/index.tsx 内 TOC `li`（715 行区域）增上下各 2px padding（内联样式或 help.css 类，与文件既有风格一致）
- [x] 2.3 移除文档反馈条：删除 FeedbackBar 组件定义（~821-865 行区域）与桌面/移动分支全部调用点（1135 行区域），阅读区页脚仅保留上下篇导航；core/dashboard/static/src/locales/zh-CN.ts 与 en-US.ts 清理 `help.index.feedback*` 全部词条（`intlIdsRegistered` 词条守卫同步收敛）；后端 `POST /api/help/feedback` 路由、`.fenix/help_feedback.jsonl` 落盘与 tests/test_dashboard_help_api.py 用例零改动

## 3. 验证与验收

- [x] 3.1 静态测试与构建：`node --test core/dashboard/static/tests/` 全套通过（重点 helpPageScroll / intlIdsRegistered / noHardcodedZh / pageTitleBar / embedMount），dashboard 静态构建成功；`python3 -m pytest tests/test_dashboard_help_api.py` 通过（确认后端零改动）
- [x] 3.2 对照 specs/help-center/spec.md（「无标题文档无入口」子项以替代方式验收：真实文档库围栏口径全量扫描无无 h2/h3 文档，前提无实迹——以同一 hasDocToc=false 门的文档加载失败路径实测按钮/列双隐藏 + corpus 全量扫描留证，evidence `.fenix/verify-evidence/revise-help-page-layout/s4-*`；其余 Scenario 逐条字面验收通过） 全部 Scenario 逐条验收：桌面视口核验标题栏排列（搜索框 280px｜目录按钮｜主题图标靠右）、TOC 默认收起/按钮展开/正文宽度变化、无标题文档无按钮、左目录无标题文字且密度样式落阶、括号剥离仅目录按钮（以「Fenix Harness 全新环境部署手册（Linux / Windows × Claude Code / dsh web）」条目核验）、阅读区无反馈条；移动视口核验搜索框与抽屉形态不变
- [x] 3.3 双语核验：zh-CN 与 en-US 界面无裸键、无残留 feedback 文案；「本页目录」按钮 tooltip 双语可读

## 4. 知识页回填

- [x] 4.1 回填两知识页（与功能交付同批验收）：`spec/knowledge/domains/docs-help/help-center.md`——更新页面布局描述（搜索框落标题栏 filters 槽位、右栏 TOC 默认收起+标题栏按钮切换、左目录密度 13px/5px、目录按钮括号剥离、反馈条移除且端点保留）；`spec/knowledge/domains/dashboard-frontend/unified-page-title-bar.md`——补 help 页 filters 槽位新用例（搜索框+本页目录按钮双控件形态）
