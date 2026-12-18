// SPEC 快速切换下拉按项目缓存单元测试（add-dashboard-shell-first-loading 1.2）。
// 零依赖，node 原生 type-stripping 加载 .ts（import 路径带 .ts 扩展名）。
// 运行：cd core/dashboard/static && node --test tests/specSwitchCache.test.mjs
//
// 覆盖三用例：
// - 命中：写入后读取同条目，TTL 内判定未过期（展开零请求直接渲染）；
// - 过期：超过 30s TTL 判定过期（展开先渲染缓存再后台重校验）、TTL 边界
//   （恰等 TTL）不过期；
// - 按项目隔离：项目 A 写入不影响项目 B 读取（B 无缓存返回 null），A 覆写
//   只更新 A 自身条目。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  SPEC_SWITCH_CACHE_TTL_MS,
  getSpecSwitchCache,
  isSpecSwitchCacheStale,
  setSpecSwitchCache,
} from '../src/pages/projects/specSwitchCache.ts';

const spec = (name) => ({ name, status: 'implementing', archived: false });

test('缓存命中：写入后可读回同一条目，TTL 内未过期', () => {
  const now = 1_000_000;
  const list = [spec('alpha'), spec('beta')];
  setSpecSwitchCache('proj-a', list);
  // 写入时刻固定（ts 来自 Date.now()，但过期判定为纯函数：以条目 ts 回推 now）
  const entry = getSpecSwitchCache('proj-a');
  assert.ok(entry, '命中缓存');
  assert.equal(entry.list, list, '列表引用原样（不拷贝不重建）');
  assert.equal(isSpecSwitchCacheStale({ list, ts: now }, now + SPEC_SWITCH_CACHE_TTL_MS), false, '恰等 TTL 不过期');
  assert.equal(isSpecSwitchCacheStale({ list, ts: now }, now + SPEC_SWITCH_CACHE_TTL_MS + 1), true, '超 TTL 判过期');
});

test('过期语义：自定义 now/ttl 参数下 stale-while-revalidate 判定正确', () => {
  assert.equal(isSpecSwitchCacheStale({ list: [], ts: 0 }, 30_000), false, '缺省 ttl=30s：t=30s 整点未过期');
  assert.equal(isSpecSwitchCacheStale({ list: [], ts: 0 }, 30_001), true, '缺省 ttl=30s：t=30s+1ms 过期');
  assert.equal(isSpecSwitchCacheStale({ list: [], ts: 0 }, 5_000, 10_000), false, '自定义 ttl：未超期');
  assert.equal(isSpecSwitchCacheStale({ list: [], ts: 0 }, 10_001, 10_000), true, '自定义 ttl：超期');
});

test('按项目隔离：A 写入对 B 不可见，覆写只更新 A 自身', () => {
  assert.equal(getSpecSwitchCache('proj-b'), null, 'B 无缓存返回 null');
  setSpecSwitchCache('proj-a', [spec('alpha')]);
  const aFirst = getSpecSwitchCache('proj-a');
  setSpecSwitchCache('proj-c', [spec('gamma')]);
  assert.equal(getSpecSwitchCache('proj-b'), null, 'A/C 写入后 B 仍无缓存');
  setSpecSwitchCache('proj-a', [spec('alpha-2')]);
  const aSecond = getSpecSwitchCache('proj-a');
  assert.equal(aSecond.list.length, 1, 'A 覆写生效');
  assert.notEqual(aSecond, aFirst, 'A 覆写产生新条目（旧条目不被原地复用）');
  assert.equal(getSpecSwitchCache('proj-c').list[0].name, 'gamma', 'C 条目不受 A 覆写影响');
});
