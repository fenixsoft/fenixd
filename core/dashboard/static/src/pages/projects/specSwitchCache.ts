// SPEC 详情快速切换下拉的按项目数据缓存（add-dashboard-shell-first-loading 1.2
// / D3.1）：模块级 Map，SPA 会话期存活。
//
// 背景：下拉数据源 `GET /api/specs?project=`（全量 SPEC 摘要，数百 KB）原在
// 详情页挂载期并发拉取，与关键 `getSpecDetail` 在 Python 单进程 GIL 下争用、
// 把 82KB 的关键请求饿死（并发 806ms vs 去除后 88ms）。改为下拉**首次展开**
// 时才按需拉取 + 本缓存做 stale-while-revalidate：
// - 命中且未过期（30s TTL）：立即渲染缓存列表，零请求；
// - 命中但过期：立即渲染缓存列表，同窗后台重校验、响应后原地更新；
// - 无缓存：面板内 loading，响应后渲染并写入缓存。
// 失败不写缓存（下次展开重试）；不做 SSE 失效（守 SSE 语义零改动边界），
// 新建/归档 SPEC 最多 30s 后在下次展开时反映。
//
// 纯函数模块（零运行时 import，与 qualityGates.ts 同款口径）：SpecSummary 仅
// type-import，Node type-stripping 擦除后无依赖，specSwitchCache.test.mjs
// 以 node:test 直接加载本 .ts 断言（import 路径带 .ts 扩展名）。

import type { SpecSummary } from '@/services/dashboard';

/** 单项目缓存条目：上次成功拉取的列表 + 写入时刻（ms epoch）。 */
export interface SpecSwitchCacheEntry {
  list: SpecSummary[];
  ts: number;
}

/** 缓存有效期：覆盖「同一详情页会话内的反复展开」，超期后台重校验（设计 D3.1
 * 作者裁定值 30s；不做 SSE 失效，新建/归档最多 30s 延迟反映）。 */
export const SPEC_SWITCH_CACHE_TTL_MS = 30_000;

// 模块级按项目缓存（组件生命周期之外，SPA 会话期存活）
const cache = new Map<string, SpecSwitchCacheEntry>();

/** 读项目缓存条目；无缓存返回 null。 */
export function getSpecSwitchCache(project: string): SpecSwitchCacheEntry | null {
  return cache.get(project) ?? null;
}

/** 写项目缓存（仅成功响应路径调用；失败路径不写，下次展开重试）。 */
export function setSpecSwitchCache(project: string, list: SpecSummary[]): void {
  cache.set(project, { list, ts: Date.now() });
}

/**
 * 纯函数判定：缓存条目相对 `now` 是否已过期（超过 `ttlMs`）。
 * 消费方语义：命中未过期 → 立即渲染零请求；已过期 → 先渲染再后台重校验。
 */
export function isSpecSwitchCacheStale(
  entry: SpecSwitchCacheEntry,
  now: number = Date.now(),
  ttlMs: number = SPEC_SWITCH_CACHE_TTL_MS,
): boolean {
  return now - entry.ts > ttlMs;
}
