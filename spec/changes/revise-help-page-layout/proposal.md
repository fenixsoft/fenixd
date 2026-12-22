# Proposal: revise-help-page-layout

## Why

帮助中心页（`/help`）经 fenix-ui-debug 批注环（round 1，2026-12-04）收集到 8 条界面意见：站内搜索框独占整行过宽、右栏「本页目录」常驻挤占正文区、左目录标题文字冗余、目录分组/条目字号与间距密度失当、文档标题括号后缀在目录中形成噪音、「文档反馈」条目无人使用。按用户批注与澄清答复修订页面布局与样式，提升阅读密度与信息层级。

## What Changes

全部改动限于帮助中心页前端（桌面分支为主，移动端布局不变）：

- **搜索框上移标题栏**：站内搜索框从正文头部独立行移入统一标题栏 `filters` 槽位（桌面顶栏右上角 / embed 行壳位行右端自动分流），宽度收窄为 280px、small 28px 档；位于常驻主题切换图标左侧。移动端搜索位置不变（正文卡上方）。
- **本页目录折叠**：右栏小节目录（TOC）列默认收起（不渲染），标题栏新增「本页目录」图标按钮（位于搜索框与主题切换图标之间）切换展开/收起；正文区宽度随之变化。无小节标题的文档不渲染按钮与列。
- **左目录瘦身**：移除左侧文档目录列顶部「文档目录」标题文字；分组标题字号 12→13px；文档条目字号 14→13px、按钮上下 padding 8→5px（字号落 DESIGN.md 阶 11/12/13/14 档）。
- **TOC 条目间距**：右栏本页目录条目上下各 +2px（li 增 padding）。
- **目录标题括号剥离**：文档目录按钮文本（桌面侧栏与移动抽屉共用的 HelpMenu）剥离标题尾部一组括号后缀（全角/半角），如「Fenix Harness 全新环境部署手册（Linux / Windows × …）」只显示主标题；仅目录按钮显示面生效，正文 H1、搜索结果、本页目录、后端 meta 均不动。
- **移除文档反馈条**：阅读区页脚「这篇文档对您有帮助吗？」反馈组件整体移除（组件、调用、`help.index.feedback*` 双语词条）；后端 `POST /api/help/feedback` 端点与 `.fenix/help_feedback.jsonl` 落盘链路保留不动。

## Capabilities

### New Capabilities

（无——全部为 help-center 既有能力的形态演化，不新增能力。）

### Modified Capabilities

- `help-center`：标题栏控件落位（搜索框+目录按钮入 filters 槽位）、右栏 TOC 折叠交互（默认收起+按钮切换）、左目录密度样式（字号/间距/标题移除）、目录按钮括号剥离、反馈入口移除（「文档反馈通道」条款由页面 MUST 提供入口改为页面 MUST NOT 渲染入口、端点保留）。

## Impact

- `core/dashboard/static/src/pages/help/index.tsx`：桌面分支布局重排（filters 槽位声明、tocOpen 状态、左目录标题移除、括号剥离 helper）、FeedbackBar 调用与组件移除
- `core/dashboard/static/src/pages/help/help.css`：分组标题/条目字号与间距
- `core/dashboard/static/src/locales/zh-CN.ts` / `en-US.ts`：feedback 词条清理（按钮 tooltip 复用既有 `help.index.pageToc` 词条，零新增键）
- 守卫测试：`core/dashboard/static/tests/helpPageScroll.test.mjs` 钉定的 HELP_TOC_STICKY_TOP 56/60 常数与 flex 行结构不受影响（TOC 列保留）；`intlIdsRegistered` 词条守卫随词条清理同步
- 后端零改动：`core/dashboard/routes/help_routes.py` 反馈端点、文档/图片端点、HELP_DOC_ORDER 注册守卫全部不动
- 既有 SPEC 交付物 `POST /api/help/feedback`（expand-help-docs-coverage-ux）端点行为不变，仅失去页面触发入口

## Docs Impact

```yaml
impacted_docs: []
knowledge_pages:
  - spec/knowledge/domains/docs-help/help-center.md
  - spec/knowledge/domains/dashboard-frontend/unified-page-title-bar.md
no_impact: docs/help 各篇对帮助中心的描述在本变后仍准确——08 号手册「帮助页自身用法」描述的目录+正文布局、移动端抽屉、URL 直链形态不变；反馈仅移除页面入口，POST /api/help/feedback 端点与 .fenix/help_feedback.jsonl 落盘保留，17 号安全隐私篇与 18 号 API 参考的描述继续成立；help-center 与 unified-page-title-bar 两知识页随本变更 tasks §4 回填更新
```
