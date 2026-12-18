import { useEffect } from 'react';
import { history } from '@umijs/max';
// 相对 .ts 扩展导入（add-dashboard-shell-first-loading 5.1：shouldLaunchSpecs-
// Prefetch 导出供 specsPrefetchPolicy.test.mjs 以 node type-stripping 直载，
// '@/services' 别名在该通道不可解析——shared.ts/.ts 扩展导入既有先例口径；
// services/dashboard 为非组件服务层，import 链全 .ts 相对路径 node 可载）
import { getSpecs } from '../services/dashboard.ts';

/**
 * SPEC 列表页路由级数据预取（fix-dashboard-page-load-performance D4 /
 * task 4.2）。
 *
 * 背景：`/api/specs` 由列表组件挂载 effect 触发，被路由 chunk 下载串行推迟
 * ~0.9s（umi/max 无 remix 式 route loader）。本模块在壳级挂载（app.tsx
 * rootContainer），监听路由切换——**仅当从列表页域外切换进 SPEC 列表页**
 * （`/projects/:name`，与 list.tsx useParams 同源的路由段解析）时发射
 * `getSpecs(activeProject)`，数据请求与路由 chunk 下载并行，串行瀑布消除；
 * 其余路由导航不触发（避免无关页面导航也重拉全量 657KB 响应），首屏直达与
 * 列表页域内移动（列表 ↔ 详情子路由）均不发射（无并行收益、避免无人消费
 * 的多余请求）。
 *
 * 路由监听用 umi history 单例订阅（`history.listen`；`@umijs/max` 构建期
 * 别名到 .umi/exports 的 `./core/history` 再导出，单例与路由器同源）而非
 * React Router 的 useLocation——壳级挂载点 rootContainer 位处 Router 上下
 * 文**外**，hook 形态的 useLocation 在该层抛「Router context 缺失」且整树
 * 崩溃（2026-12-04 冷加载探针实证）。
 *
 * **事件源修正（原地打回第 1 轮 BUG-03）**：首版监听原生 `hashchange`，
 * 但 umi 4 hash 路由的真实菜单导航经 history.pushState 完成、原生
 * hashchange 不发射（验证活体探针实证：trusted 点击导航后 window.__hc=0、
 * 预取 0 命中、点击窗口 10 请求全为路由 chunk；原生 location.hash 赋值
 * 路径预取可达——监听器活着但事件源错，预取成死代码）。history 单例是
 * 路由器自身的订阅通道：pushState 导航、back/forward、原生 hash 赋值三路
 * 全部触发 listen，且与 Router 上下文无关。
 *
 * 预取产物为模块级 in-flight 缓存（跨路由切换共享的单飞行语义）：
 * - 消费：list.tsx 挂载 load 经 `takeSpecsPrefetch(name)` 一次性取出（取出
 *   即删）——未就绪则 await（即并行后的等待）、已就绪零等待；loadSeq 迟到
 *   丢弃、loadNameRef 写侧守卫、SSE patch 合并语义全部原样（预取只替换
 *   数据源获取时机，不新建状态机，切项目竞态由既有守卫兜住）。
 * - 过期与残留：条目带发射时刻，取出时超 TTL（10s）即弃（陈旧数据不得
 *   顶替新鲜加载）；离开列表页域时整体清空；落定后仍未消费的残留经延迟
 *   自清（比对条目引用防误删新条目）。
 */

interface PrefetchEntry {
  promise: Promise<{ project?: string; specs?: unknown[]; error?: string }>;
  ts: number;
}

// 预取有效期：覆盖「点击导航 → chunk 执行完成 → 列表页挂载 load 起跑」的
// 正常时序（秒级），超期视为陈旧（场景：预取后路由又被切走、很久后才回来）
const PREFETCH_TTL_MS = 10_000;

const inflight = new Map<string, PrefetchEntry>();

/** 列表页域判定：/projects/:name（含 :spec 详情子路由）同域 */
function inProjectsArea(pathname: string): boolean {
  const segs = pathname.split('/').filter(Boolean);
  return segs.length >= 2 && segs[0] === 'projects';
}

/**
 * 预取发射判定纯函数（add-dashboard-shell-first-loading 5.1 / D3.3，导出供
 * specsPrefetchPolicy.test.mjs 直测）：路由从 `prev` 切到 `cur` 时是否发射
 * `getSpecs(activeProject)`。
 *
 * 发射条件限定为**跨域进入列表页目标**（dashboard-frontend-load-budget 契约
 * 措辞同步收窄）：目标路径带 `:spec` 段（`/projects/<name>/<spec>` 详情直达，
 * 含指挥中心流水线卡 href、概览跳转、后退/前进）MUST NOT 发射——预取产物
 * 只有列表页消费（全仓 takeSpecsPrefetch 消费方仅 list.tsx），详情页不消费，
 * 发射只会产生无人消费的数百 KB 请求并与关键 getSpecDetail 同窗争用服务端。
 * 域判定 inProjectsArea、TTL/取即删/既有守卫语义不变。
 *
 * 五形态：
 * - 域外 → 列表页目标（`/projects/<name>`，不带 :spec 段）：true（发射）；
 * - 域外 → 详情页目标（`/projects/<name>/<spec>`）：false（收窄新增）；
 * - 域内移动（列表↔详情互切）：false（既有规则）；
 * - 离开列表页域：false（调用方另清 inflight）；
 * - 首帧（prev === ''）：false（chunk 已在首包，无并行收益）。
 */
export function shouldLaunchSpecsPrefetch(prev: string, cur: string): boolean {
  // 首帧基线（prev 空串形态）：不发射——首帧 chunk 已在首包、无并行收益，
  // 避免与列表页挂载 load 双请求（既有「首屏直达不发射」规则的纯函数表达；
  // startSpecsPrefetch 启动即登记基线、listen 仅随导航发射，此形态为防御性
  // 判定 + 直测锚点）
  if (prev === '') return false;
  if (!inProjectsArea(cur)) {
    // 离开列表页域：不发射（调用方清 inflight 防残留陈旧数据）
    return false;
  }
  // 域内移动（列表 ↔ 详情）或首帧：不发射
  if (inProjectsArea(prev)) return false;
  // 跨域进入：目标带 :spec 段（详情直达）不发射——产物无人消费（D3.3）
  const segs = cur.split('/').filter(Boolean);
  if (segs.length >= 3) return false;
  // 跨域进入列表页目标：发射（畸形项目段由调用方解码容错）
  return true;
}

/** 当前 hash 路由路径（`#/projects/x` → `/projects/x`；无 hash → '/'），
 *  剥离 query 段（与 umi history location.pathname 同口径——预取判定只关
 *  心路径段，query 参与比较会让 ?tab 切换误判为导航）。decodeURIComponent
 *  可能因畸形编码抛错，调用方各自容错。 */
function currentRoutePath(): string {
  const h = window.location.hash;
  const p = h.startsWith('#') ? h.slice(1) || '/' : '/';
  return p.split('?')[0];
}

function maybeLaunchPrefetch(prev: string, cur: string): void {
  if (!inProjectsArea(cur)) {
    // 离开列表页域：预取不再被消费，整体清空防残留陈旧数据
    if (inflight.size > 0) inflight.clear();
    return;
  }
  // 发射判定收窄为纯函数（add-dashboard-shell-first-loading 5.1）：目标带
  // :spec 段（详情直达）不再发射——详见 shouldLaunchSpecsPrefetch 注记
  if (!shouldLaunchSpecsPrefetch(prev, cur)) return;
  // 跨域进入列表页目标：解析 activeProject（与 list.tsx useParams 同源
  // 的路由段；畸形编码退 null 不发射）
  const segs = cur.split('/').filter(Boolean);
  let project: string | null = null;
  try {
    project = decodeURIComponent(segs[1]);
  } catch {
    project = null;
  }
  if (!project || inflight.has(project)) return;
  const entry: PrefetchEntry = { promise: getSpecs(project), ts: Date.now() };
  inflight.set(project, entry);
  // 落定后仍未消费的残留延迟自清（比对引用防误删同项目新条目）
  void entry.promise.catch(() => {}).then(() => {
    window.setTimeout(() => {
      const curEntry = inflight.get(project);
      if (curEntry === entry && Date.now() - entry.ts > PREFETCH_TTL_MS) {
        inflight.delete(project);
      }
    }, PREFETCH_TTL_MS);
  });
}

/**
 * 取出（消费即删）该项目路由段的预取 promise；无预取或已超 TTL 返回 null
 * （调用方回退自身 getSpecs，行为与无预取时一致）。
 */
export function takeSpecsPrefetch(
  project: string,
): Promise<{ project?: string; specs?: unknown[]; error?: string } | null> | null {
  const entry = inflight.get(project);
  if (!entry) return null;
  inflight.delete(project);
  if (Date.now() - entry.ts > PREFETCH_TTL_MS) return null;
  return entry.promise;
}

let started = false;
let refCount = 0;
let prevRoute = '';
let unsubHistory: (() => void) | null = null;

/** 启动壳级路由监听（引用计数式）：首帧仅登记基线不发射（chunk 已在首包，无
 *  并行收益，避免与挂载 load 双请求）；此后每次路由导航（history v5 listen
 *  回调收 {action, location} update）按跨域判定发射/清理。每次调用返回各自
 *  对称的 dispose（幂等，可安全重复调用），全部持有方释放（计数归零）才真正
 *  注销 history.listen——首个持有者先卸载不会关掉其余持有方仍依赖的监听。 */
export function startSpecsPrefetch(): () => void {
  refCount += 1;
  if (!started) {
    started = true;
    prevRoute = currentRoutePath();
    unsubHistory = history.listen(({ location }) => {
      const cur = location.pathname;
      if (cur === prevRoute) return;
      maybeLaunchPrefetch(prevRoute, cur);
      prevRoute = cur;
    });
  }
  let disposed = false;
  return () => {
    if (disposed) return;
    disposed = true;
    refCount -= 1;
    if (refCount > 0) return;
    if (unsubHistory !== null) {
      unsubHistory();
      unsubHistory = null;
    }
    started = false;
  };
}

/** React 挂载形态（任务书约定的 hook 名；供 Router 内层级未来复用）：
 *  组件挂载时启动壳级监听、卸载时停用。app.tsx 布局层实际经
 *  `startSpecsPrefetch()` 直接挂载（rootContainer 位处 Router 上下文外）。 */
export function useSpecsPrefetch(): null {
  useEffect(() => startSpecsPrefetch(), []);
  return null;
}
