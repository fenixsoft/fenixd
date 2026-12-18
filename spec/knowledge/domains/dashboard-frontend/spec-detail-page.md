<!-- knowledge: capability=spec-detail-page rev=4 sources=spec/archive/2026-09-08-add-v3-spec-detail-page,spec/archive/2026-12-14-fix-dashboard-dark-theme-ui-defects,spec/changes/add-dashboard-shell-first-loading -->

# SPEC 详情页

SPEC 详情页（projects/detail）：常驻信息区 + 四页签（运行时间轴 / 场景结果 / Bug 列表 / 失败截图）。

## 现行规则

- 路由 `/projects/:name/:spec`；SPEC 列表行内 spec 名称可点击进入；详情页提供返回列表导航（回 `/projects/:name`）；头部展示 spec 名称、状态与元信息。
- 顶部常驻信息区不随页签切换消失：error 横幅（`spec.error` 非空时渲染红色横幅，为空不渲染）、验证结论（verdict）、验证进度、Token 用量（tokens_in/out 与成本可用性，成本不可用时展示「成本不可用（网关未回传）」）、任务清单（tasks.md 分组与勾选状态）。
- 「运行时间轴」页签按时间序展示生命周期事件（状态迁移节点含回退原因）与运行记录节点（agent 类型、状态）；运行节点可展开查看该次运行的 LLM 对话流（经 `/api/runs/<run_id>/watch` 系端点，按需加载，不随页面打开全量拉取）。
- 「场景结果」页签展示汇总行（通过/警告/失败/错误计数）与场景卡片（状态、scenario_id、描述），失败场景可展开断言（✓/✗ 与消息）与失败步骤明细；`report.json` 损坏或不可读时展示专门错误语义「report.json 损坏或不可读」，无场景数据时展示「暂无场景结果」空态——两种语义区分不混用。
- 「Bug 列表」页签展示 bug 卡片（severity/来源/描述/关联场景/断言类型/证据）及关联截图缩略图；「失败截图」页签展示全部失败截图缩略图，点击任意缩略图打开全屏 lightbox 预览（`/screenshots/<project>/<spec>/<file>`，可关闭）。
- 无数据的页签保持可见可点，点开展示对应空态文案（暂无 Bug / 暂无失败截图）。
- 子页签计数徽标（场景结果/缺陷/失败截图）行内流形态（浅/深档同理）：`position: static` + `transform: none` + inline-block + `marginInlineStart`，压掉 antd Badge 缺省角标定位（absolute + translate(50%,-50%) 会以负边距上提盖住页签文字），徽标随文字排版落文字右侧不遮挡页签文字；count=0 时 antd 缺省不渲染徽标属既有语义。
- **首载槽级骨架（加载模型见 [[dashboard-shell-first-loading]]）**：页面主体无整页 `Spin` 门、无 `loading` 态整页替换——`detail === null` 为占位唯一键：标题栏照常（name / spec 取自路由）、顶部卡栈每卡槽 `detail ? <真实卡> : <同几何骨架卡>`（骨架槽复用 `.spec-bento-card`）、页签条渲染（计数徽标 count=0 缺省不显示）、当前页签体骨架；`ModeTag`、告警信息条、时间轴内集成验证入口等依赖 detail 的标签 / 控件随槽隐藏。槽级条件渲染为主，`SpecDetail | null` 不下沉到子组件逐处判空（子组件契约保持接收非空 `detail`）。SPEC 快速切换（同实例不重挂载）时 `detail`/`error` 复位 null 骨架重现，不沿用上一 SPEC 内容。首载失败（`error && detail === null`）数据区原位错误 Alert + 重试（common.retry，重试经 `getSpecDetail` + `applyDetailRef` 直拉）；`detail !== null` 的后台刷新失败维持静默保留旧视图。
- **告警请求时序**：`getAlerts()`（全项目告警，前端过滤）在 `detail` 首次非空后发射一次（`alertsLaunchedRef` 一次键；判定以 `detail !== null` 为键，REST 或 SSE `applyDetail` 任一通道先落地同样触发，不以 REST loading 收口为键）；admin_activities SSE 事件的按需重拉与清除/裁决后的刷新调用点不变；卸载守卫与 nameSpecRef 迟到守卫保留。MUST NOT 改用 `/api/alerts?project=` 分支（该分支口径不同：全记录、无 project 字段、无 choices 注入，会使裁决下拉退化为「知道了」形态）。
- **SSE 先到交错口径**：SSE `detail` 事件可先于 REST 响应落地——`applyDetail` 填入、骨架消失；随后 REST 快照被既有 `appliedSeq` 时序守卫丢弃并 `scheduleRePull` 补偿重拉收敛，页面不回退旧态——均为既有行为，无新增状态（`useStreamEvents` / `applyDetail` JSON 判等 / `appliedSeq` / `scheduleRePull` 零改动）。

## 溯源

- 2026-09-08 add-v3-spec-detail-page（spec/archive/2026-09-08-add-v3-spec-detail-page） — 建立 /projects/:name/:spec 路由与常驻信息区（error 横幅 / verdict / 进度 / Token / 任务清单）、四页签内容契约（时间轴按需加载对话流、场景双空态语义、Bug 卡片与截图 lightbox）
- 2026-11-25 fix-dashboard-dark-theme-ui-defects（spec/archive/2026-12-14-fix-dashboard-dark-theme-ui-defects/） — 新增子页签计数徽标行内流形态规则：徽标 offset 改行内流（static + marginInlineStart），不再以负边距上提遮挡页签文字
- 2026-12-18 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 整页 Spin 门退役改首载槽级骨架（标题栏/卡框/页签条首帧、依赖 detail 控件随槽隐藏、切换 SPEC 复位骨架、失败原位 Alert+重试）、告警请求延后到 detail 首次非空、SSE 先到交错沿用 appliedSeq 既有守卫口径
- 2026-12-19 add-dashboard-shell-first-loading（spec/changes/add-dashboard-shell-first-loading/） — 蒸馏定稿：规则段 SPEC 引用与变更叙述措辞清洗归位溯源段，规则内容不变
