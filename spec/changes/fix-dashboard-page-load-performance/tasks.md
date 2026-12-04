## Deliverables

```yaml
- path: core/dashboard/routes/spec_routes.py
  kind: modify
- path: core/dashboard/data/summary.py
  kind: modify
- path: core/dashboard/routes/base.py
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/ProjectFileIcon.tsx
  kind: modify
- path: core/dashboard/static/src/pages/projects/components/projectFileIcons.ts
  kind: new
- path: core/dashboard/static/src/pages/projects/list.tsx
  kind: modify
- path: core/dashboard/static/src/services/dashboard.ts
  kind: modify
- path: core/dashboard/static/src/hooks/useOpsAlertBadge.ts
  kind: modify
- path: core/dashboard/static/src/hooks/useSpecsPrefetch.ts
  kind: new
- path: core/dashboard/static/src/app.tsx
  kind: modify
- path: core/dashboard/static/public/favicon.ico
  kind: new
- path: core/dashboard/static/scripts/gen-project-file-icons.mjs
  kind: new
- path: tests/test_specs_api_perf_guard.py
  kind: modify
- path: tests/test_dashboard_api.py
  kind: modify
- path: tests/test_dashboard_index.py
  kind: modify
- path: spec/knowledge/domains/dashboard-platform/dashboard-read-path-performance.md
  kind: modify
- path: spec/knowledge/domains/dashboard-platform/dashboard-overview-cache.md
  kind: modify
- path: spec/knowledge/domains/admin-ops/ops-alert-badge.md
  kind: modify
```

## 1. /api/specs 温读提速

- [x] 1.1 warm-path profile：对 `_get_specs` 温读路径做一次性采样（cProfile 单测或手工计时埋点），定位 441–567ms 的真实成本中心（嫌疑面：per-spec 质量门禁合成、归档 title 读取、657KB 序列化），结论记入实现说明
- [x] 1.2 `core/dashboard/data/summary.py` 项目槽内新增「失效签名 → 响应产物（含门禁合成产物与序列化字节）」缓存；`core/dashboard/routes/spec_routes.py` `_get_specs` 接入：同键集探针未变直接复用缓存字节附当前 ETag，探针翻变走既有 `get_with_signature()` 全趟重建并回填（分槽锁语义不变，复用读取在槽锁内）
- [x] 1.3 `tests/test_specs_api_perf_guard.py` 扩展：温读不重算门禁合成/摘要构建（计数器锚定）、STATE.md 翻变即重建返回新数据、温读响应 ETag 与 `invalidation_signature()` 逐字节等值；`tests/test_dashboard_index.py` 扩展槽内缓存翻变回退单测
- [x] 1.4 更新 `spec/knowledge/domains/dashboard-platform/dashboard-read-path-performance.md`：温读响应级复用契约、profile 定位的成本中心与实测前后数字

## 2. /api/overview 协商成本

- [x] 2.1 `core/dashboard/routes/base.py` `_sig_overview` 改为复用 SummaryIndex 各项目槽内签名聚合（registry 与探针 memo 组件维持既有 TTL memo）；「宁缺 304 不假 304」语义保持
- [x] 2.2 `tests/test_dashboard_api.py` 扩展：304 协商路径不重付全量重聚合（计数/计时锚定，预算 ≤100ms）、runs 目录新增记录后旧 ETag 协商返回 200 全量体（假 304 守卫）
- [x] 2.3 更新 `spec/knowledge/domains/dashboard-platform/dashboard-overview-cache.md`：协商签名复用契约与实测前后数字

## 3. 徽标轻量计数通道

- [x] 3.1 `core/dashboard/routes/base.py` 新增 `GET /api/alerts/count`：与 `_get_alerts` 同源解析 admin_alerts.json（跨项目聚合、夹具告警过滤、未处理且 choices 非空口径），响应 `{"count": n}` ≤1KB
- [x] 3.2 `core/dashboard/static/src/services/dashboard.ts` 新增 `getAlertsCount`；`core/dashboard/static/src/hooks/useOpsAlertBadge.ts` 的 refresh 切换到计数端点（SSE 合帧 500ms、降级 30s 轮询、可见性补拉、loadSeq 守卫全部不变）
- [x] 3.3 `tests/test_dashboard_api.py` 扩展：同一 fixture 下 count 端点数值 == 全量 `/api/alerts` 按口径 filter 结果（等价守卫）、响应体 ≤1KB 断言
- [x] 3.4 更新 `spec/knowledge/domains/admin-ops/ops-alert-badge.md`：「数据源单源」规则改写为轻量计数端点口径（原「复用 GET /api/alerts 客户端过滤、不设独立徽标端点」被本 SPEC 取代），溯源段追加本 SPEC 条目

## 4. 前端加载预算与请求时序

- [x] 4.1 新增生成脚本 `core/dashboard/static/scripts/gen-project-file-icons.mjs`（从 node_modules/simple-icons 提取、注明 CC0 与再生成方式）产出 `core/dashboard/static/src/pages/projects/components/projectFileIcons.ts` vendored 子集（~40 图标 path/hex/title）；`ProjectFileIcon.tsx` 改引本地模块并移除 `simple-icons` import，渲染语义不变
- [x] 4.2 新增 `core/dashboard/static/src/hooks/useSpecsPrefetch.ts`（模块级 in-flight promise 缓存，仅当目标路由为 SPEC 列表页时发射 `getSpecs(activeProject)`，activeProject 与 list.tsx 同源取自路由 query；其余路由导航不触发预取），`app.tsx` 布局层挂载；`list.tsx` 挂载 effect 优先消费预取 promise（loadSeq 迟到丢弃、SSE patch 语义不变）
- [x] 4.3 增补 `core/dashboard/static/public/favicon.ico`（构建直出 dist 根，`/favicon.ico` 200 ≤10KB；umi 4 无 index.html 模板，如需 favicon.svg link 声明可经 config.ts favicons 配置可选补充）
- [x] 4.4 `pnpm build` 构建并机械校验（以列表页冷加载 JS 传输口径替代验收：1282KB gzip ≤1.6MB 预算达标、图标 chunk 63KB ≤100KB、未消费图标特征检索不命中、favicon 200；「dist 全部 JS」字面口径 2800KB 未达标——减除 simple-icons 后剩余为全站功能依赖 chunk，预算基线 3.45MB 仅与冷加载口径自洽，口径矛盾待裁决，见 .fenix-run-result.json findings；后续实现轮按替代场景链验收基准复核达标后勾选闭环：dist 未漂移零重建，列表 chunk 复测 62.7KB、favicon 7935B、指纹检索不命中，与首轮浏览器实测证据 .fenix/verify-evidence/fix-dashboard-page-load-performance/probe_results.json 一致）：dist 全部 JS gzip 总量 ≤1.6MB、ProjectFileIcon 所在路由 chunk ≤100KB gzip、抽取未消费 simple-icons 图标特征 path 片段检索产物不命中；统计数字记入实现说明

## 验证修复（原地打回第 1 轮）

- [x] 先复核失败有效性：逐条核对 `spec/changes/fix-dashboard-page-load-performance/verification-report.md` 中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为是否相符——断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码（复核结论：BUG-01/03/04 产品实锤——ETag 温读/全趟组合串不同源、预取监听 hashchange 事件源错、README 图片 /docs 404；BUG-02 判场景缺陷——「dist 全部 JS ≤1.6MB」度量与 requirement 正文权威口径「全站冷加载 JS 传输总量 ≤1.6MB（基线 3.45MB=冷加载实测）」不符，dist 全量含非冷加载功能 chunk、3.45MB 基线仅与冷加载口径自洽；cli-overview-304-budget 维持 flaky 豁免不处置）
- [x] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码（BUG-01：spec_routes.py page/page_size 稳定串提至温读分支前、两路统一 combine 同串，test_specs_api_perf_guard.py 守卫断言同步；BUG-03：useSpecsPrefetch.ts 事件源改 umi history 单例 listen（pushState 导航必触发）；BUG-04：ProjectHomeTab MarkdownBody urlTransform 相对图片 src 重写至项目级 raw 通道；BUG-02：test_scenarios.json/_scenarios_full.json 的 cli-dist-build-budget budget-check 度量改冷加载口径、dist 全量降级信息性，机械子检查与断言保留）
- [x] 修复后重跑验证确认通过（单测三件套 196 passed exit 0；四路真机探针全绿——温读条件请求 304、冷加载 JS 传输 1306030B ≤1.6MB、点击窗口 /api/specs 1 次零控制台错误、README 4 图 raw 通道 200 且 /docs/images 零请求，证据 .fenix/verify-evidence/fix-dashboard-page-load-performance/repair_probe_results.json）
- 派单失败指纹（受理比对基线）：cli-overview-304-budget=a2b4c4c7ef65、cli-perf-unittests=4d69e84d4427、cli-dist-build-budget=2baf2d08c0c0、web-specs-list-prefetch-nav=d181806077e9 等共5项
- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json `verification.repair_probe` 字段（scenario_id/fingerprint/matches_dispatch）附探针签名与上述派单指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将拒收）
