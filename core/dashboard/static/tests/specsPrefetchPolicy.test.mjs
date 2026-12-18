// 壳级预取发射判定纯函数直测（add-dashboard-shell-first-loading 5.1/5.2）。
// 经共用 SSR 脚手架 esbuild 捆绑加载（useSpecsPrefetch 模块链顶层有
// `import { history } from '@umijs/max'`——裸 node type-stripping 无法解析该
// 具名导出，走 fixtures/umi-max-stub.mjs 桩 + esbuild 捆绑通道，与组件级
// 守卫测试同一脚手架；被测函数本身零 React/umi 依赖）。
// 运行：cd core/dashboard/static && node --test tests/specsPrefetchPolicy.test.mjs
//
// 五用例（dashboard-frontend-load-budget「路由数据预取时序」收窄后的发射
// 条件：跨域进入**列表页目标**（不带 :spec 段）才发射）：
// - 域外 → 列表页目标：true（发射，数据请求与路由 chunk 并行）；
// - 域外 → 详情页目标（:spec 段）：false（收窄新增——产物无人消费，不与
//   getSpecDetail 争用）；
// - 域内移动（列表↔详情）：false（既有规则不变）；
// - 离开列表页域：false（调用方另清 inflight）；
// - 首帧（prev 空串基线）：false（chunk 已在首包，避免与挂载 load 双请求）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadSsrBundle } from './fixtures/ssrBundle.mjs';

const mod = await loadSsrBundle({ entry: 'src/hooks/useSpecsPrefetch.ts', tmpName: 'specs-prefetch-policy' });
const { shouldLaunchSpecsPrefetch } = mod;

test('域外 → 列表页目标：发射', () => {
  assert.equal(shouldLaunchSpecsPrefetch('/overview', '/projects/foo'), true, '概览进列表页');
  assert.equal(shouldLaunchSpecsPrefetch('/settings', '/projects/foo'), true, '配置进列表页');
  assert.equal(shouldLaunchSpecsPrefetch('/command-center', '/projects/foo'), true, '指挥中心进列表页');
});

test('域外 → 详情页目标（:spec 段）：不发射（收窄新增）', () => {
  assert.equal(shouldLaunchSpecsPrefetch('/overview', '/projects/foo/bar-spec'), false, '概览直达详情');
  assert.equal(shouldLaunchSpecsPrefetch('/command-center', '/projects/foo/bar-spec'), false, '流水线卡直达详情');
});

test('域内移动：不发射（既有规则）', () => {
  assert.equal(shouldLaunchSpecsPrefetch('/projects/foo', '/projects/foo/bar-spec'), false, '列表进详情');
  assert.equal(shouldLaunchSpecsPrefetch('/projects/foo/bar-spec', '/projects/foo'), false, '详情回列表');
  assert.equal(shouldLaunchSpecsPrefetch('/projects/foo/a', '/projects/foo/b'), false, '详情互切');
});

test('离开列表页域：不发射', () => {
  assert.equal(shouldLaunchSpecsPrefetch('/projects/foo', '/overview'), false, '回概览');
  assert.equal(shouldLaunchSpecsPrefetch('/projects/foo/bar', '/settings'), false, '详情去配置');
});

test('首帧（prev 空串基线）：不发射', () => {
  assert.equal(shouldLaunchSpecsPrefetch('', '/projects/foo'), false, '首帧基线进列表页');
  assert.equal(shouldLaunchSpecsPrefetch('', '/projects/foo/bar'), false, '首帧基线进详情页');
});
