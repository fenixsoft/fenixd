## Deliverables

```yaml
- path: core/dashboard/static/src/components/PageSkeleton.tsx
  kind: new
- path: core/dashboard/static/src/pages/projects/specSwitchCache.ts
  kind: new
- path: core/dashboard/static/src/app.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/detail.tsx
  kind: modify
- path: core/dashboard/static/src/pages/overview/index.tsx
  kind: modify
- path: core/dashboard/static/src/pages/overview/components/IntroduceRow.tsx
  kind: modify
- path: core/dashboard/static/src/pages/activities/index.tsx
  kind: modify
- path: core/dashboard/static/src/pages/activities/components/ChainPanel.tsx
  kind: modify
- path: core/dashboard/static/src/pages/command-center/ScreenStates.tsx
  kind: modify
- path: core/dashboard/static/src/pages/command-center/OrgGrid.tsx
  kind: modify
- path: core/dashboard/static/src/pages/command-center/PipelineBoard.tsx
  kind: modify
- path: core/dashboard/static/src/pages/command-center/ExecutionLedger.tsx
  kind: modify
- path: core/dashboard/static/src/pages/settings/components/UpdatePanel.tsx
  kind: modify
- path: core/dashboard/static/src/pages/settings/components/SuggestedImprovementsPanel.tsx
  kind: modify
- path: core/dashboard/static/src/hooks/useSpecsPrefetch.ts
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: core/dashboard/static/tests/shellFirstLoadingGuard.test.mjs
  kind: new
- path: core/dashboard/static/tests/specSwitchCache.test.mjs
  kind: new
- path: core/dashboard/static/tests/specsPrefetchPolicy.test.mjs
  kind: new
- path: spec/knowledge/domains/dashboard-frontend/dashboard-shell-first-loading.md
  kind: new
- path: spec/knowledge/domains/dashboard-frontend/dashboard-frontend-load-budget.md
  kind: modify
- path: spec/knowledge/domains/dashboard-frontend/spec-detail-quick-switch.md
  kind: modify
- path: spec/knowledge/domains/dashboard-frontend/spec-detail-page.md
  kind: modify
- path: spec/knowledge/domains/dashboard-frontend/_domain.md
  kind: modify
- path: docs/superpowers/specs/2026-12-18-dashboard-shell-first-loading-design.md
  kind: modify
```

## 1. 骨架基建

- [x] 1.1 新建 `src/components/PageSkeleton.tsx`：导出共用骨架预设（`cards`（N 张 Bento 卡，12px 圆角、配色取 theme.ts token）、`descriptions`、`table-rows`、`timeline`），全部基于 antd `Skeleton` 静态形态（MUST NOT 传 `active`），几何贴近各页终态；`pnpm test` 全绿
- [x] 1.2 新建 `src/pages/projects/specSwitchCache.ts`：模块级按项目缓存 `{ list, ts }`，导出 `getSpecSwitchCache(project)` / `setSpecSwitchCache(project, list)` / `isSpecSwitchCacheStale(entry, now, ttlMs=30_000)` 纯函数；新建 `tests/specSwitchCache.test.mjs` 直测命中/过期/按项目隔离三用例

## 2. 壳层不阻塞

- [x] 2.1 `app.tsx` `getInitialState` 改为同步返回 `{ projects: [] }`；在 `layout()` 内新增布局层组件（layout effect）后台调用 `getOverview()` 并 `setInitialState({ projects })`（MUST NOT 在 `rootContainer` 内调用——位于 model provider 之外）；保留既有失败 console.warn 降级；侧栏「项目」子菜单随 `initialState.projects` 填充
- [x] 2.2 核实 `/projects` 裸路径占位→`history.replace` 重定向、运维页项目选择器、概览页自身 `load()` 三个消费面在 projects 稍后填充下的行为与设计 D1 一致（概览页可复用启动 promise，可选）；记录核实结论于实现说明

## 3. SPEC 详情页

- [x] 3.1 `detail.tsx` 删除 `if (loading) return <Spin>` 整页门与 `loading` 门对应的错误分支：改为 `detail === null` 时标题栏照常、顶部卡栈每卡槽渲染 `PageSkeleton` 预设（卡片槽级条件渲染 `detail ? <Card/> : <Skeleton/>`，子组件契约保持接收非空 `detail`）、页签条渲染（计数徽标缺省不显示）、当前页签体骨架；`ModeTag` 随槽隐藏；数据依赖操作按钮随槽不渲染；错误分支改为 `error && detail === null` 原位 Alert + 重试；SPEC 快速切换（同实例）时 `detail`/`error` 复位 null
- [x] 3.2 快速切换下拉改按需：移除挂载期 `getSpecs(name)` effect；`▾` 箭头常驻（删除 `otherSpecs.length > 0` 渲染条件）；首次展开（`onOpenChange` true）时经 `specSwitchCache` 读缓存——命中且未过期直接渲染、过期同窗后台重校验原地更新、无缓存 loading；过滤语义不变（排除当前 SPEC 与 archived）；无其他 SPEC 与接口失败共用面板内空态，新增 intl 键（如 `projects.detail.switch.empty`）在 zh-CN.ts / en-US.ts 双登记
- [x] 3.3 告警请求退出争用窗口：`loadSpecAlerts` 改为 `detail` 首次非空后发射一次（以 `detail !== null` 为键，SSE `applyDetail` 先到同样触发），MUST NOT 改用 `/api/alerts?project=`；保留既有卸载守卫与 nameSpecRef 迟到守卫；`useStreamEvents` / `applyDetail` / `appliedSeq` / `scheduleRePull` 零改动
- [x] 3.4 用 `tests/fixtures/ssrBundle.mjs` 以 `detail=null` 渲染详情页组件（mock 路由参数与 services），断言渲染不抛错、输出含骨架类名、不含 `ant-spin` 与「暂无」文案；并入 `tests/shellFirstLoadingGuard.test.mjs`

## 4. 其它页面占位

- [x] 4.1 概览 `overview/index.tsx` `renderBody`：删除 `loading && !data` 整卡 Spin 分支；`data === null` 时 `IntroduceRow` 以 `totals=null` 渲染（数值「—」，MUST NOT 显示 0）+ `ProjectTable` loading 覆盖层；`data !== null` 始终渲染数据；首载失败原位 Alert + 重试。`IntroduceRow.tsx` 现状各数值 tile 为 `totals.spec_count ?? 0`（显 0 语义）且 `totals` prop 类型不可空（传 null 抛错），MUST 同步改造：类型放宽为可空、数值缺口显「—」不显 0
- [x] 4.2 运维 `activities/index.tsx`：两处页签体 Spin（`AlertPanel` 的 `loading && !alertsData` 门、`renderAutoPane` 的 `loading && !data` 门）改为 `PageSkeleton` 列表骨架 / 时间线骨架；页签条、项目选择器、过滤控件首帧渲染；`ChainPanel.tsx`（链路页签）现状 `<Spin spinning>` 包裹 + 遮罩下渲染「链在办（0）」计数标题与「暂无链在办」`Empty` 空态，API 挂起时 DOM 文本仍在、违反假空态红线，MUST 改为数据未到（chain 数据 `null`）时签体渲染骨架、空态与计数分支仅数据已到后渲染；保留既有「首载失败渲染失败占位 + 重试」分支（`data === null` 判定）
- [x] 4.3 指挥中心：`ScreenStates.tsx` 的 `ScreenLoading` 改为「屏幕框架 + 卡片骨架」，新增 `variant: 'org' | 'pipeline' | 'ledger'`（分区标题 / 列头照常，卡片位 `PageSkeleton`）；`OrgGrid.tsx:823`、`PipelineBoard.tsx:133`、`ExecutionLedger.tsx:308` 三处 `if (!data) return <ScreenLoading>` 传入对应 variant；KPI 条空值沿用「—」；`ScreenErrorPlaceholder` 不变
- [x] 4.4 配置 `UpdatePanel.tsx` 与 `SuggestedImprovementsPanel.tsx`：面板级 `if (loading && !data) return <Spin>` 改为面板卡内 `PageSkeleton` 预设；左菜单 / 分区框架 / `useGatedFormPanel` 按需门控保持
- [x] 4.5 核实配置页表单区在 config 到达前的可编辑性：若既有 `useGatedFormPanel` / `useSectionBackfill` 回填不能保证「用户已编辑字段不被覆盖」，则首载期（`data === null`）表单区 `disabled`；结论与处置记入实现说明

## 5. 壳级预取收窄

- [x] 5.1 `useSpecsPrefetch.ts`：从 `maybeLaunchPrefetch` 抽出纯函数 `shouldLaunchSpecsPrefetch(prev: string, cur: string): boolean`（域判定 `inProjectsArea` 不变；目标路径带 `:spec` 段即 `/projects/<name>/<spec>` 返回 false），`maybeLaunchPrefetch` 改为消费该函数；导出供直测
- [x] 5.2 新建 `tests/specsPrefetchPolicy.test.mjs`：直测 `shouldLaunchSpecsPrefetch`——域外→列表页 true、域外→详情页 false、域内移动 false、离开域 false、首帧 false 五用例；`pnpm test` 全绿

## 6. 回潮守卫

- [x] 6.1 新建 `tests/shellFirstLoadingGuard.test.mjs` 源码结构守卫：对 `src/pages/*/index.tsx` 与 `src/pages/projects/detail.tsx` 页面组件主体做正则，禁止 `if (loading…)` 块内直接 `return (` 一个不含 Skeleton/PageSkeleton 的 Spin；断言 `PageSkeleton.tsx` 与全部 `src/pages/**/*.tsx` 中新引入的 `<Skeleton` 不带 `active`——帮助页 `src/pages/help/index.tsx` 三处存量 `<Skeleton active>`（1241/1258/1279 行，proposal Open Questions 已登记的存量偏离、本期零改动）以静态豁免清单排除，清单外新增 `active` 用点即守卫失败；断言 `detail.tsx` 内 `getSpecs(` 调用不在 `useEffect` 体内；断言三处指挥中心 `ScreenLoading` 调用带 `variant`
- [x] 6.2 既有守卫全绿：`pnpm test`（含 `intlIdsRegistered` 对新 intl 键的登记检查、`noHardcodedZh`）与仓库 Python 测试中与 dashboard 前端相关的既有直测无回归

## 7. 知识页与设计文档同步

- [x] 7.1 新建知识页 `spec/knowledge/domains/dashboard-frontend/dashboard-shell-first-loading.md`（含 knowledge 注码头 capability=dashboard-shell-first-loading、sources 指向本 SPEC 与设计文档、规则段 = 全站占位规则 / 壳层不阻塞 / 逐页要求 / 守卫、代码锚点段、溯源段）
- [x] 7.2 更新 `dashboard-frontend-load-budget.md`「路由数据预取时序」条：发射条件措辞改为「跨域进入列表页目标（不带 :spec 段）」，补「直达详情不发射」规则与溯源
- [x] 7.3 更新 `spec-detail-quick-switch.md`：箭头常驻、按需拉取、30s 缓存 stale-while-revalidate、失败与「无其他 SPEC」共用空态；更新 `spec-detail-page.md`：首载槽级骨架、告警延后、SSE 交错口径；在 `_domain.md` 能力页表登记 `dashboard-shell-first-loading` 一行（简介 + 更新时间）

## 8. 构建与自证

- [x] 8.1 `pnpm build` 成功；构建后以 headless Chromium（playwright）对 `dist` 伺服实例（`core/dashboard/static/dist` + 本机 dashboard 服务）做挂起式自证探针：路由拦截挂起全部 `/api/**`，依次进入 7 条路由，记录每页「标题栏 + 骨架可见」截图与 `ant-spin` 整页门缺席断言到 `.fenix/verify-evidence/add-dashboard-shell-first-loading/probe_results.json`；放行后记录详情页网络时序（挂载期无 `/api/specs?project=`、`/api/alerts` 晚于主体详情数据落地（`detail` 首次非空，REST 或 SSE 任一通道；正常 REST 先到时序等价于晚于 `getSpecDetail` 响应完成）、展开下拉后才出现 `/api/specs?project=`）；探针脚本落 `.history/`（不提交）
- [x] 8.2 冷加载 JS 传输总量复核 ≤1.6MB gzip（骨架不引新依赖，antd Skeleton 已在产物内），数字记入实现说明
- [x] 8.3 实现说明（`.fenix-run-result.json` findings / 实现说明文件）记录：2.2 三个消费面核实结论、4.5 配置页表单可编辑性处置、M2 网络时序探针结果；frp 路径时序探测属外部隧道依赖，不在本任务内（由验证车道按需探测）

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/add-dashboard-shell-first-loading/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码
- [x] 修复后重跑验证确认通过
- 派单失败指纹（受理比对基线）：ops-alert-tab-data-missing-frame=0e1d758813fb、frontend-guard-full-suite=9b4f607e228c
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
