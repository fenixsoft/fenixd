// [fenix-ignore:e9f0824ca781] 修复批内重组 3589 行大文件（类型/展示纯函数拆子模块 + re-export）需人肉对账几十个消费文件且本批禁跑 tsc/单测验证，回归风险大于收益，留待专项重构。
// Fenix Dashboard v3 API 封装 — 复用 v1 后端（/api/*，同源直连，开发期经 umi proxy）

// SPEC 状态值域单源在 pages/projects/listFilters.ts（LIST_STATUS_KEYS），
// 此处仅引入其字面量类型做 STATUS_META 键域的编译期穷尽约束（type-only，
// 不增加运行时依赖）。
import type { ListStatus } from '../pages/projects/listFilters';
import { withApiBase } from '../utils/embedMount.ts';
import { currentAcceptLanguage } from '../utils/localePreference.ts';
// 文案经 useIntl/getIntl（i18n 修复轮 batch-A：本文件静态中文文案迁 i18n 目录）
// ——服务层非组件，经 utils/intlText.ts 渲染期取值（namespace import 保 raw node
// 测试链可直载，详见 intlText.ts 头注）。
import { intlText } from '../utils/intlText.ts';

export type DaemonHealth = string;

export interface ProjectSummary {
  name: string;
  path: string;
  daemon: DaemonHealth;
  hosting: string;
  spec_count: number;
  status_counts: Record<string, number>;
  task_done: number;
  task_total: number;
  problems: number;
  active_runs: number;
  scenario_count: number;
  updated: number;
  /** 中文简介（project.description）；英文简介见 description_en，展示侧按界面
   *  语言档选择（utils/projectDescription.ts pickProjectDescription） */
  description?: string;
  description_en?: string;
  exists?: boolean;
  discovered?: boolean;
  error?: string;
}

export interface OverviewTotals {
  spec_count: number;
  task_done: number;
  task_total: number;
  problems: number;
  active_runs: number;
  spec_updated_today: number;
  spec_updated_week: number;
  active_runs_by_type: Record<string, number>;
  status_counts: Record<string, number>;
}

export interface TokenUsageItem {
  project: string;
  spec: string;
  tokens: number;
  updated: string;
}

export interface OverviewData {
  projects: ProjectSummary[];
  totals: OverviewTotals;
  token_usage: { recent: TokenUsageItem[] };
}

/** 请求超时（毫秒）。code-review item 9985f4b5f79a：旧实现 fetch 无 signal/
    timeout，后端挂起（daemon 重启/supervisor 排水/网络黑洞）时 Promise 永不
    settle，UI 转圈无出路。统一 30s；个别长耗时端点经 request 第三参覆盖。 */
const REQUEST_TIMEOUT_MS = 30000;

/** per-call 超时下界（毫秒，code-review item 0f5003043aca）：request 对传入
    timeoutMs 按此钳制——0/负值会让 setTimeout(fn, 0) 在 fetch 发起前就触发
    abort，请求必然失败且文案「请求超时（>0s）」排障误导；现无合法调用需要
    <1s 的超时窗口。 */
const MIN_REQUEST_TIMEOUT_MS = 1000;

// per-call 超时对照表（code-review item a21b19e73181）：「端点 → 服务端预算
// 秒」单源。客户端 per-call 超时一律经 serverBudgetTimeoutMs 派生为
// 预算*1000 + 30s 余量，不再逐常量手工推导——服务端调参只改本表，客户端
// 超时自动跟随，避免服务端上调预算后客户端先行超时误报失败（item
// c9e2a7e67173 事故形态）。键为端点 path（不含 query）。
const SERVER_BUDGET_SECONDS = {
  '/api/quality/ocr-install': 300, // install_ocr 同步 `npm install -g`（_INSTALL_TIMEOUT）
  '/api/project/describe': 120, // _api_project_describe 同步 headless claude
  '/api/regression/autodraft': 900, // AUTODRAFT_TIMEOUT_SECONDS：起草+自证真跑全量回归
} as const;

/** 服务端预算余量（毫秒）：盖住响应传输/JSON 解析等固定开销即可；独立于
    REQUEST_TIMEOUT_MS（统一超时调参不应牵动余量）。 */
const SERVER_BUDGET_GRACE_MS = 30000;

/** 端点的服务端预算（秒）→ 客户端 per-call 超时（毫秒）：足额预算 + 余量。
    参数经 keyof 收紧到表内键，端点漏入表即编译报错——新长耗时端点先补表。 */
function serverBudgetTimeoutMs(endpoint: keyof typeof SERVER_BUDGET_SECONDS): number {
  return SERVER_BUDGET_SECONDS[endpoint] * 1000 + SERVER_BUDGET_GRACE_MS;
}

/** ocr 一键安装的 per-call 超时（毫秒，code-review item bbd22d435c3e）：
    服务端 install_ocr 同步执行 `npm install -g`，统一 30s 超时会让用户看到
    「安装失败：请求超时」而安装仍在跑（重试又得「安装进行中」）。预算与
    余量推导单点在 SERVER_BUDGET_SECONDS 对照表，客户端等到服务端真实结论。 */
const OCR_INSTALL_TIMEOUT_MS = serverBudgetTimeoutMs('/api/quality/ocr-install');

/** 项目简介再生成的 per-call 超时（毫秒，code-review item c9e2a7e67173）：
    服务端 _api_project_describe 在 HTTP 线程内同步跑 headless claude，统一
    30s 超时会先行中止、把仍在跑的生成误报为「请求超时」（重试又撞同项目
    互斥锁的「生成进行中」）。预算与余量推导单点在 SERVER_BUDGET_SECONDS
    对照表，客户端等到服务端真实结论。 */
const PROJECT_DESCRIBE_TIMEOUT_MS = serverBudgetTimeoutMs('/api/project/describe');

/** SSE 事件流端点（业务端点，跨视图组件复用——code-review item ba13417eb1ff：
    以共享服务层常量单源，视图不再各自硬编码字面量）。经 embedMount 单点
    前缀化（add-dashboard-embed-mode 1.2）：apiBase 缺省时仍为根相对
    '/api/stream'，逐字节现状。 */
export const STREAM_URL = withApiBase('/api/stream');

/** API 错误：携带 HTTP 状态码与错误类别（code-review item e49991904b1f：
    旧实现把所有失败压成裸 Error，调用方无法区分网络/鉴权/业务/服务端）。 */
export class ApiError extends Error {
  status: number;
  kind: 'network' | 'timeout' | 'cancelled' | 'auth' | 'client' | 'server' | 'unknown';
  /** 后端错误体携带的稳定机器可读业务错误码（缺省 undefined；
      code-review item 934af264345f：客户端控制流按 code 分支，
      不依赖中文消息子串——措辞/locale 改动不再静默丢失定向提示）。 */
  code?: string;
  constructor(message: string, status: number, kind: ApiError['kind'], code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.kind = kind;
    if (code !== undefined) this.code = code;
  }
}

/** 后端错误体形状（code-review item e49991904b1f：此前 await res.json() 得 any）。 */
interface ApiErrorBody {
  error?: string;
  code?: string;
}

/** HTTP 状态码 → 错误类别（code-review item 8806027630b2：旧实现为 3 层
    嵌套三元链，难读且被项目审查清单禁止）。 */
function classifyHttpKind(status: number): ApiError['kind'] {
  if (status === 401 || status === 403) return 'auth';
  if (status >= 500) return 'server';
  if (status >= 400) return 'client';
  return 'unknown';
}

// ── ETag 条件请求缓存（add-dashboard-paging-and-etag 3.1）──────────────
// 模块级 Map<path+Accept-Language 合成键, {etag, data}>：GET 命中缓存时随请求携带
// If-None-Match，服务端数据源未变回 304（空 body）时返回缓存数据的结构化
// 拷贝——对调用方完全透明（仍拿到完整 T，且调用方原地变异不会污染缓存），
// 省掉响应体传输与 JSON 解析。仅 200 且
// 响应带 ETag 头时写缓存；304 判定先于 !res.ok（304 非 ok，误入错误分支会
// 把「数据未变」报成失败）。生命周期 = 页面会话（刷新即清），数据源变更由
// 服务端签名翻转兜底，无需手动失效；容量有上限（ETAG_CACHE_MAX，写满淘汰
// 最旧键），超长驻留会话内存占用有界。
const etagCache = new Map<string, { etag: string; data: unknown }>();
// 容量上限（code-review item 7e546940fab6）：run-tail 翻页（offset_from_end
// 递增）/跨项目跨 spec 文档浏览会持续新增缓存键（单键值含整页 run 事件的
// 完整解析体），无上限则超长驻留会话内存无界增长；写满按插入序淘汰最旧。
const ETAG_CACHE_MAX = 100;

/** 缓存键单源（code-review item 3bd2205725c6）：path 之外并入请求
    Accept-Language——后端按该头本地化错误/消息字段（backend-message-i18n），
    ETag 签名却只随数据源翻转（base.py 签名函数入参仅 query/路径，不含请求
    头）。键不含语言时，切换语言后的同 path GET 仍携旧条目 If-None-Match
    命中 304，服务端文案停留在旧语言直到下次数据变更。304 读键与 200 写键
    共用本函数，键形不漂移。 */
function etagKey(path: string, lang: string): string {
  return `${path}\n${lang}`;
}

/** 测试钩子：清空 ETag 缓存（单测隔离用；生产代码勿调用）。 */
export function _clearEtagCache(): void {
  etagCache.clear();
}

/** 结构化拷贝 + 环境兜底（code-review item c344db17617f）：structuredClone 需
    Chrome 98+/Safari 15.4+/Node 17+，与上方 isAbort 的环境放宽同理——旧 Safari、
    部分 fetch polyfill、SSR 下的老版 undici 缺失该 API 时裸调用每次都抛
    ReferenceError。退回 JSON 往返：缓存数据恒为 JSON.parse 产物（纯 JSON 值），
    往返无损。200 写缓存（item 7974604e6c4b）与 304 命中两处共用本函数单源。 */
function cloneCached<T>(value: T): T {
  return typeof structuredClone === 'function'
    ? structuredClone(value)
    : (JSON.parse(JSON.stringify(value)) as T);
}

/** X-Bundle-Rev 陈旧 bundle 自愈守卫（fix-specs-api-latency 同族热修）：
    服务端在所有 JSON 响应附 X-Bundle-Rev（dist/index.html 的 mtime_ns+size），
    首响应记录基线、后续响应比对，漂移即闩锁触发一次整页 reload——rebuild 后
    旧标签页不再以陈旧 JS 请求新数据（此前 1s 超时塌缩事故里旧标签页在
    SSE/30s 心跳下持续报「请求超时」且无自愈通道）。reload 一次后新 bundle
    以新 rev 为基线，不会循环。测试经 _setBundleRev/_resetBundleRevGuard 注入。 */
let bundleRevBaseline: string | null = null;
let bundleRevReloadArmed = false;
let bundleRevReloadFn: () => void = () => {
  if (typeof window !== 'undefined') window.location.reload();
};

/** 测试钩子：注入 reload 桩（生产勿调用）。 */
export function _setBundleRev(opts: { reload?: () => void }): void {
  // 运行时门禁（code-review item c3049909462e）：此前仅注释约束「生产勿调用」，
  // 误用零留痕。webpack ImportMetaPlugin 只 define import.meta.env.NODE_ENV
  // （随构建 mode 取值，dist 实测整体替换为 {NODE_ENV:"production"}，无 DEV
  // 键），生产构建下此判定成立 → console.warn 留痕（warn-only 不阻断，保持
  // 行为兼容）；umi dev 下为 "development" 静默放行；node --test 直跑本文件
  // （tests/bundleRevGuard.test.mjs）没有 import.meta.env，可选链兜底为
  // undefined 同样静默，测试零噪音。
  if ((import.meta as { env?: { NODE_ENV?: string } }).env?.NODE_ENV === 'production') {
    console.warn(
      '[dashboard] _setBundleRev 是测试钩子（生产勿调用）：生产构建中被调用，已放行并留痕',
    );
  }
  if (opts.reload) bundleRevReloadFn = opts.reload;
}
Object.defineProperty(_setBundleRev, '__state', {
  get: () => ({ baseline: bundleRevBaseline, armed: bundleRevReloadArmed }),
});

/** 测试钩子：清空 rev 守卫状态（单测隔离用；生产勿调用）。 */
export function _resetBundleRevGuard(): void {
  bundleRevBaseline = null;
  bundleRevReloadArmed = false;
  bundleRevReloadFn = () => {
    if (typeof window !== 'undefined') window.location.reload();
  };
}

function noteBundleRev(res: Response): void {
  if (bundleRevReloadArmed) return; // 闩锁：一次会话只触发一次 reload
  const rev = res.headers.get('X-Bundle-Rev');
  if (!rev) return; // 头缺席（非 dashboard 服务端/代理剥离）不比对，旧行为零变化
  if (bundleRevBaseline === null) {
    bundleRevBaseline = rev;
    return;
  }
  if (rev !== bundleRevBaseline) {
    bundleRevReloadArmed = true;
    console.warn(
      `[dashboard] 检测到前端已更新（X-Bundle-Rev ${bundleRevBaseline} → ${rev}），整页刷新加载新版本`,
    );
    bundleRevReloadFn();
  }
}

async function request<T>(
  path: string,
  init?: RequestInit,
  opts?: { timeoutMs?: number },
): Promise<T> {
  // AbortController 超时（code-review item 9985f4b5f79a）。与调用方自带
  // signal 组合：item 08d0dff8eb09——旧实现 `init?.signal ?? controller.signal`
  // 只保留一个信号，调用方传自己 signal 时内部超时定时器永不到达 fetch。
  // 改为把外部 signal 的 abort 转发给内部 controller（两信号叠加，任一
  // 触发均生效），fetch 恒用内部 signal。
  const controller = new AbortController();
  // 超时保护覆盖到 body 消费完毕（item eebe470f0864）：旧实现 finally 的
  // clearTimeout 在响应头一到达就执行，body 下方 await res.json()/res.text()
  // 期间 abort 定时器已消失——后端先发头再挂起（流式/hung handler）时
  // promise 永挂。timer 现于最外层 finally（整段读毕）才清。
  let timedOut = false;
  // 下界钳制（code-review item 0f5003043aca）：getRegressionFixResult 等轮询
  // 封装把「剩余预算」由调用方算出后透传，预算算尽或算术失误会传入 0/负数
  // （NaN/Infinity 同为合法 number，setTimeout 对两者分别退化为立即触发/
  // 溢出归零）。非有限值落回 REQUEST_TIMEOUT_MS 缺省（见下方回归锚说明），
  // 有限值取 max(raw, 下界)——保证任何调用路径下超时窗口均有效。
  const rawTimeoutMs = opts?.timeoutMs;
  // fallback 须为 REQUEST_TIMEOUT_MS（回归锚 tests/requestTimeoutFallback.test.mjs）：
  // code-fix 00bd36bda 曾把未传参分支误落 MIN_REQUEST_TIMEOUT_MS，全站默认
  // 超时塌缩到 1s，SPEC 列表 0.4~0.7s 常规延迟频撞「请求超时（>1s）」。
  const timeoutMs = Math.max(
    typeof rawTimeoutMs === 'number' && Number.isFinite(rawTimeoutMs)
      ? rawTimeoutMs
      : REQUEST_TIMEOUT_MS,
    MIN_REQUEST_TIMEOUT_MS,
  );
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const externalSignal = init?.signal;
  const forwardExternalAbort = () => controller.abort(externalSignal?.reason);
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort(externalSignal.reason);
    else externalSignal.addEventListener('abort', forwardExternalAbort);
  }
  // abort 分类（item 08d0dff8eb09）：只有内部定时器真正触发过才归 timeout，
  // 调用方经外部 signal 的主动取消（unmount/切页）归 cancelled，不再误标
  // 成 >30s 超时。
  const classifyAbort = () =>
    timedOut
      ? new ApiError(intlText('services.request.timeout', { seconds: timeoutMs / 1000 }), 0, 'timeout')
      : new ApiError(intlText('services.request.cancelled'), 0, 'cancelled');
  // abort 判定放宽（item bcf32b5cce85）：`instanceof DOMException` 在非标准
  // 环境（旧 Safari、部分 fetch polyfill、SSR 下的 undici 老版本）会把 abort
  // 抛出的普通 Error 漏判成「网络请求失败」。改为名称判定（AbortError 名称
  // 跨环境稳定）+ signal.aborted 兜底（覆盖非 DOMException 形态的取消），
  // 下方三处 catch 统一走本谓词；非 abort 异常仍归 'network' 不变。
  const isAbort = (e: unknown) =>
    (e as { name?: string })?.name === 'AbortError' || controller.signal.aborted;
  // ETag 条件请求（add-dashboard-paging-and-etag 3.1）：仅无副作用的 GET 走
  // 缓存通道——缓存命中时带 If-None-Match，304 在 !res.ok 判定**之前**短路
  // 返回缓存数据（304 非 ok，落入错误分支会把「数据未变」误报失败）。
  const isGet = (init?.method ?? 'GET').toUpperCase() === 'GET';
  // 统一附带 Accept-Language（add-framework-i18n-zh-en 6.1）：后端按请求头
  // 解析展示消息语言（backend-message-i18n），语言切换后新请求携带新值
  // （currentAcceptLanguage 读 umi_locale 生效档，setLocale 同步写键）。
  // 取值单次捕获（code-review item 3bd2205725c6）：下方 304 读键与 200 写键
  // 用同一 lang 经 etagKey 合成键，保证读写键对称（语言切换后旧键自然失配，
  // 新语言走 200 落新条目）。
  const lang = currentAcceptLanguage();
  const cachedEntry = isGet ? etagCache.get(etagKey(path, lang)) : undefined;
  try {
    // Headers 装配纳入 try（code-review item 7b5052a8a861）：超时定时器与
    // 外部 abort 监听器已在上方装配，new Headers 对非法头名/头值同步抛
    // TypeError 的路径若留在 try 外，finally 不执行——定时器挂到 timeoutMs
    // 不清理、外部 signal 永久持有监听器直至 GC。纳入后任何同步抛错路径
    // 均经 finally 清理。
    const reqHeaders = new Headers(init?.headers);
    if (cachedEntry) reqHeaders.set('If-None-Match', cachedEntry.etag);
    reqHeaders.set('Accept-Language', lang);
    let res: Response;
    try {
      // fetch 路径经 embedMount 单点前缀化（add-dashboard-embed-mode 1.2）：
      // apiBase 缺省恒等返回；etagCache 键仍以原始 path 为基（etagKey 并入
      // 语言，apiBase 全会话不变，键域不因前缀漂移，缺省行为零变化）。
      res = await fetch(withApiBase(path), { ...init, headers: reqHeaders, signal: controller.signal });
    } catch (e) {
      // 网络失败 / 超时区分（e49991904b1f）
      if (isAbort(e)) throw classifyAbort();
      throw new ApiError(
        intlText('services.request.networkFailed', {
          reason: e instanceof Error ? e.message : String(e),
        }),
        0,
        'network',
      );
    }
    // 陈旧 bundle 守卫：200/304/错误响应统一在此比对（304 短路分支返回缓
    // 存数据也必须参与——数据未变不代表 bundle 未变）
    noteBundleRev(res);
    if (cachedEntry && res.status === 304) {
      // 304 返回结构化拷贝（code-review item e4a589e90e6c）：缓存条目是共享
      // 单例，直接返回引用会让调用方的原地变异（push/sort/改字段）写进
      // etagCache，其后该键每次 304 命中都拿到被污染数据且存活到淘汰。缓存
      // 数据恒为 JSON.parse 产物（纯 JSON 值），cloneCached 必然可拷贝，
      // 且与 200 路径「每次拿全新对象」的透明度对齐。
      return cloneCached(cachedEntry.data) as T;
    }
    // 304 但无缓存条目（code-review item 42bfcbe6a921）：请求未携带
    // If-None-Match 时服务端回 304 属违反 HTTP 语义的异常形态（纯防御，
    // 现网不可达），此时无缓存数据可返回；若落入下方 !res.ok 分支会透出
    // 裸「HTTP 304」且 classifyHttpKind 归 'unknown'，语义不明。显式按
    // 「缓存失效」抛出（kind 归 'server'，与上方 204/205 无体响应的纯
    // 防御分支同理：异常形态责任在服务端）。
    if (res.status === 304) {
      throw new ApiError(intlText('services.request.cacheInvalid'), 304, 'server');
    }
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      let code: string | undefined;
      try {
        const body = (await res.json()) as ApiErrorBody;
        if (body?.error) msg = body.error;
        if (body?.code) code = body.code;
      } catch (e) {
        // 错误体消费期间的 abort（挂起的错误响应被超时/取消中止，item
        // eebe470f0864 同理）同样纳入分类——不得被当作「非 JSON 错误体」
        // 静默改写成 HTTP 状态码错误。
        if (isAbort(e)) throw classifyAbort();
        // 非 JSON 错误体，保留 HTTP 状态码信息
      }
      throw new ApiError(msg, res.status, classifyHttpKind(res.status), code);
    }
    // 204/205 无体响应（code-review item be91f3a413fe）：不得以 undefined 冒充
    // T——`undefined as T` 让声明泛型对空 body 撒谎，解构类型化结果的调用方
    // （const {ok} = await …）编译通过、运行时 TypeError。本文件对外恒抛
    // ApiError（item 29fcb06957b6），无体响应对「期望 JSON 体」的端点即契约
    // 违约，归 server 类显式抛出（服务端处理器经 _json/_error 恒写 JSON 体，
    // 本分支纯防御，现网行为不变）。
    if (res.status === 204 || res.status === 205) {
      throw new ApiError(intlText('services.response.noBody', { status: res.status }), res.status, 'server');
    }
    let text: string;
    try {
      text = await res.text();
    } catch (e) {
      // body 消费期间的 abort（挂起流被超时中止）同样纳入分类（item
      // eebe470f0864）——不得永挂，也不得误报为网络失败。
      if (isAbort(e)) throw classifyAbort();
      throw new ApiError(
        intlText('services.response.readFailed', {
          reason: e instanceof Error ? e.message : String(e),
        }),
        res.status,
        'network',
      );
    }
    if (!text) {
      throw new ApiError(intlText('services.response.emptyBody', { status: res.status }), res.status, 'server');
    }
    let data: T;
    try {
      data = JSON.parse(text) as T;
    } catch {
      // 契约：本文件对外恒抛 ApiError（code-review item 29fcb06957b6）——
      // 裸 Error 会让按 e.kind/e.status 分支的调用方静默落空。200 但体非法
      // JSON 属服务端异常形态，归 'server'。
      throw new ApiError(intlText('services.response.notJson', { status: res.status }), res.status, 'server');
    }
    // 仅 200 且响应携带 ETag 头时写缓存（错误响应服务端本就不挂 ETag；
    // 无 ETag 头的 GET 保持原行为，零副作用）。
    if (isGet && res.status === 200) {
      const etag = res.headers.get('ETag');
      if (etag) {
        // 写满先淘汰最旧键（Map 保持插入序，首键即最旧）；已存在键覆盖写
        // 不增条数，跳过淘汰以免误伤。
        if (!etagCache.has(etagKey(path, lang)) && etagCache.size >= ETAG_CACHE_MAX) {
          const oldest = etagCache.keys().next().value;
          if (oldest !== undefined) etagCache.delete(oldest);
        }
        // 存克隆副本而非 data 本体（code-review item 7974604e6c4b）：返回值
        // 与缓存条目共享引用时，调用方的原地变异（push/sort/改字段）会写进
        // 缓存单例，其后该键每次 304 命中经 cloneCached 返回的都是被污染
        // 数据且存活到淘汰——与文件头「调用方原地变异不会污染缓存」的声明
        // 相悖。存克隆、返回原对象，200/304 两条路径均与缓存解耦。
        etagCache.set(etagKey(path, lang), { etag, data: cloneCached(data) });
      }
    }
    return data;
  } finally {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener('abort', forwardExternalAbort);
  }
}

export async function getOverview(): Promise<OverviewData> {
  return request<OverviewData>('/api/overview');
}

// ── playgroup 工位（add-playgroup-integration 1.2/2.1：只读探测面 + 日志尾读）──
// 字段为后端 data/playgroup 白名单透出口径（SSH/凭据面不下发）；
// viewer 只给 available 布尔，前端 iframe 走同源反代路径（design D3）。

export interface PlaygroupEndpoint {
  id: string;
  kind: string;
  health: string;
  viewer_available: boolean;
  driver_daemon: boolean;
  /** add-iv-workstation-flavors：工位形态 id（旧 registry 缺字段后端补 windows） */
  flavor: string;
  /** 实况类型：vnc（桌面/Android 画面）| terminal（只读终端）| null（无 viewer） */
  viewer_kind: 'vnc' | 'terminal' | null;
  /** 端点登记了 terminal 字段（终端页地址仍由 viewer 承载） */
  terminal_available: boolean;
}

export interface PlaygroupSummary {
  installed: boolean;
  playgroup_version: string | null;
  capabilities: Record<string, boolean> | null;
  endpoints: PlaygroupEndpoint[];
}

export interface PlaygroupLogEntry {
  ts?: string;
  command?: string;
  endpoint?: string;
  args?: string;
  result?: string;
  duration_ms?: number;
  outcome?: string;
}

export interface PlaygroupLogs {
  installed: boolean;
  endpoint: string;
  entries: PlaygroupLogEntry[];
  skipped: number;
  file_found: boolean;
}

export async function getPlaygroupSummary(): Promise<PlaygroupSummary> {
  return request<PlaygroupSummary>('/api/playgroup/summary');
}

export async function getPlaygroupLogs(endpoint: string): Promise<PlaygroupLogs> {
  return request<PlaygroupLogs>(`/api/playgroup/logs/${encodeURIComponent(endpoint)}`);
}

export function startProject(name: string) {
  return request(`/api/projects/${encodeURIComponent(name)}/start`, { method: 'POST' });
}

export function stopProject(name: string) {
  return request(`/api/projects/${encodeURIComponent(name)}/stop`, { method: 'POST' });
}

/** 优雅重启项目 daemon：写 .fenix/restart_request，supervisor 排水后拉起 */
export function restartProjectDaemon(name: string) {
  return request<{ ok: boolean; error?: string }>(
    `/api/projects/${encodeURIComponent(name)}/restart`, { method: 'POST' });
}

/** 安装 supervisor 托管：停止裸 daemon → 经 supervisor 启动 */
export function installHosting(name: string) {
  return request(`/api/projects/${encodeURIComponent(name)}/install-hosting`, { method: 'POST' });
}

/** 同步/清空用户级设置：sync=把用户级 config.yaml 中 page 页签对应的受管键覆盖
 *  写入项目级；clear=删除项目级该页签受管键（清空后沿用用户级/默认值）。
 *  page 恒走 JSON body、不进 URL，故不套 encodeURIComponent（本文件其余动态值
 *  均拼入 query/path 侧）；值域受后端 _SYNC_PAGE_KEYS（core/dashboard/data/
 *  config_admin.py）白名单约束，勿沿用本签名把 page 改拼进 URL（code-review
 *  item 9fb0a09c7848） */
export function syncConfigFromUser(
  project: string,
  page: string,
  action: 'sync' | 'clear' = 'sync',
): Promise<ConfigData> {
  return request<ConfigData>(`/api/config/sync-from-user?project=${encodeURIComponent(project)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ page, action }),
  });
}

// ── add-agent-model-quick-assign 4.1：快速分配（整体覆盖全部 Agent 角色）──

/** 快速分配目标：本作用域（由前端按当前设置页作用域展开为 user/project）或指定项目 */
export type QuickAssignTarget = { scope: 'user' } | { scope: 'project'; project: string };

/** 分配模板：角色级默认模型（可省略=不写）+ provider+模型候选链（行序即回退顺序） */
export interface QuickAssignAssignment {
  model?: string;
  provider: { provider: string; model?: string }[];
}

/** provider 定义来源作用域（design D3：服务端从该作用域读定义，不在请求里传定义） */
export type QuickAssignSourceScope =
  | { scope: 'user'; project?: never }
  | { scope: 'project'; project: string };

/** 单目标写入结果：失败含 error；成功含写入路径（与后端 quick_assign_models 回执一致） */
export interface QuickAssignResult {
  scope: 'user' | 'project';
  project?: string;
  ok: boolean;
  error?: string;
  path?: string;
}

export interface QuickAssignResponse {
  ok: boolean;
  results: QuickAssignResult[];
}

/** 快速分配：POST /api/config/quick-assign（执行含部分失败恒 200，逐项结果在 body） */
export function quickAssignConfig(payload: {
  assignment: QuickAssignAssignment;
  targets: QuickAssignTarget[];
  source_scope: QuickAssignSourceScope;
}): Promise<QuickAssignResponse> {
  return request<QuickAssignResponse>('/api/config/quick-assign', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function deleteProject(name: string) {
  return request(`/api/projects/${encodeURIComponent(name)}`, { method: 'DELETE' });
}

// ── 运维记录（/api/admin-activities，与 v1 运维记录页同源） ──

export interface ActivityItem {
  // 后端 AdminStore._normalize_entry 对全部记录 setdefault("id", …)，运行时恒有值（activities 页 Timeline key）
  id: string;
  escalation_id?: string;
  project?: string;
  spec?: string;
  severity?: string;
  signal_type?: string;
  summary?: string;
  actions_taken?: string;
  result?: string;
  recommended_action?: string;
  created?: string;
  handled?: boolean;
  handled_by?: string;
  handled_at?: string;
  resolve_note?: string;
  status?: string;
  admin_run_id?: string;
  // add-harness-brand-projection 3.2：admin 车道 run 的 harness（run_metrics
  // 旁路行透出；存量记录/指标行缺键不下发，前端走回退链缺省 claude）
  harness?: string;
  // fix-admin-disposition-empty-shell：失败处置自解释——error 携带 CLI 失败原因
  error?: string;
}

export interface ProjectActivities {
  name: string;
  activities: ActivityItem[];
}

export interface AdminActivitiesData {
  projects?: ProjectActivities[];
  project?: string;
  activities?: ActivityItem[];
  spec?: string;
  /** add-dashboard-paging-and-etag 2.1：带 page 请求时的服务端分页元数据
      （total=过滤后总条数；projects[] 仅含当前页记录，按项目分组、组内保持
      全局相对顺序）。缺省 page 请求不下发这些字段（向后兼容）。 */
  total?: number;
  page?: number;
  page_size?: number;
  has_more?: boolean;
  /** ?project 不存在/未就绪时的**有意 200** 错误体（调用方按 error 分支） */
  error?: string;
}

/** 读取运维记录。page/pageSize 成对下发时走服务端分页（默认 50、上限 200，
 *  跨项目全局排序后切片）；缺省时响应结构与改造前一致。 */
export async function getAdminActivities(
  project?: string,
  spec?: string,
  page?: number,
  pageSize?: number,
): Promise<AdminActivitiesData> {
  const q = new URLSearchParams();
  if (project) q.set('project', project);
  if (spec) q.set('spec', spec);
  if (page != null && pageSize != null) {
    q.set('page', String(page));
    q.set('page_size', String(pageSize));
  }
  const qs = q.toString();
  return request<AdminActivitiesData>(`/api/admin-activities${qs ? `?${qs}` : ''}`);
}

// ── 人工升级告警（/api/alerts，与 v1 横幅同源） ──

export interface AlertItem {
  id: string;
  project?: string;
  spec?: string;
  severity?: string;
  created?: string;
  /** add-provider-validation-alert-governance 4.1：根因标签（产生方在入账时
   * 按封闭映射标注：model-chain/harness-cli/init-stray/contract/daemon-error/
   * unknown；缺省 = 存量记录或映射外，前端按 unknown 兜底渲染） */
  cause?: string;
  description?: string;
  evidence?: string;
  action_taken?: string;
  recommended_action?: string;
  handled?: boolean;
  handled_by?: string;
  handled_at?: string;
  resolve_note?: string;
  /** add-human-adjudication-choices：裁决选项集（发射点快照；无该字段=非裁决类，只出「知道了」） */
  choices?: AlertChoice[];
  /** 调查叙事（读侧按 alert_id 合并的侧车内容）。consolidate-alerts-to-ops-page：
   * 调查叙事生成链已退役——该字段仅在历史侧车报告与 arbiter 车道写入的
   * 调查报告存在时出现，新告警不再产生。纯增强字段，不承载任何机器语义。 */
  narrative?: { text: string; model: string | null; at: string };
}

export interface AlertChoice {
  /** 稳定选项 id（同信号内唯一），alert-resolve 提交用 */
  id: string;
  /** 中文短标签（下拉框显示） */
  label: string;
  /** 一句话说明执行内容（下拉选项次行 / 二次确认文案） */
  desc?: string;
  /** 映射的后端动词标识（前端仅展示，不据此分派） */
  action?: string;
  /** 不可逆/越权语义标记（abandon/skip_review_gate）：前端据它决定执行前
   * 二次确认（code-review item 19f72b875e8f）；历史告警快照可能缺该字段 */
  destructive?: boolean;
  /** 载荷必填标记（revise_scenario_reverify）：前端据它把附注通道切换为
   * 载荷编辑器并在形不合法时禁用执行（evo-add-adjudication-choice-coverage-
   * and-stale-nudge 问题2）；历史告警快照可能缺该字段 */
  requires_payload?: boolean;
}

export interface AlertsData {
  alerts: AlertItem[];
  total_unhandled?: number;
  resolved?: AlertItem[];
  error?: string;
}

export async function getAlerts(): Promise<AlertsData> {
  return request<AlertsData>('/api/alerts');
}

/** 轻量计数响应（fix-dashboard-page-load-performance D5）：服务端按徽标口径
 *  （未处理且 choices 非空）计数，响应 {"count": n} 恒 ≤1KB——取代徽标管线
 *  每次加载/SSE 事件重拉全量 235KB /api/alerts 只为 filter 计数的形态。 */
export interface AlertsCountData {
  count: number;
}

export async function getAlertsCount(): Promise<AlertsCountData> {
  return request<AlertsCountData>('/api/alerts/count');
}

/** 轻量链计数响应（badge 口径 = 处置链人工队列数，2026-12-04 用户指令）：
 *  服务端镜像 ChainPanel queue useMemo 过滤（queue 内 choices 非空子集），
 *  响应 {"count": n} 恒 ≤1KB。取代 getAlertsCount 的徽标数据源地位；
 *  alerts/count 保留为「未处理且 choices 非空告警数」的独立读出口。 */
export interface ChainCountData {
  count: number;
}

export async function getChainCount(): Promise<ChainCountData> {
  return request<ChainCountData>('/api/chain/count');
}

/** project 必填守卫单源（code-review item 8c08f9d5e34f）：原先
 *  markAlertHandled/resolveAlert 各持一份逐字重复的守卫块（ApiError 构造
 *  与注释双重复），收拢于此——日后调整缺省错误码/文案只改本处；asserts
 *  断言让调用点判空收窄不变。fnName 拼入消息保留定位信息。 */
function requireProject(
  project: string | undefined,
  fnName: string,
): asserts project is string {
  // 改抛 ApiError 对齐本文件「对外恒抛 ApiError」契约（code-review item
  // cf487bc6ec59、29fcb06957b6）：ApiError 是 Error 子类，现网调用面均为
  // instanceof Error 泛捕获，行为兼容；status=400/kind='client' 与后端
  // 「缺 project 恒 400」语义一致，code 供调用方按稳定机器码分支。
  // 时序口径（code-review item 340ca8442dff）：本守卫在调用表达式处同步
  // throw；三个消费封装（markAlertHandled/revertAlertSupersede/resolveAlert）
  // 均为 async 函数，同步 throw 落在 async 体内统一收敛为 rejected promise
  // 通道——await+try/catch 与 `.catch()` 两种消费面时序一致，ApiError 的
  // status/kind/code 分类通道不丢失。
  if (!project) {
    throw new ApiError(
      intlText('services.request.missingProject', { fnName }),
      400,
      'client',
      'missing_project',
    );
  }
}

export async function markAlertHandled(project: string | undefined, id: string) {
  // 后端硬约束：_api_alert_handled 对缺 project 无条件 400（"unknown project"），
  // 告警均按项目归档（AdminStore per-project），不存在项目无关的告警发射点。
  // 签名无法收紧为必填——现网调用面（AlertBanner/activities/SPEC 详情）传的是
  // AlertItem.project（可选字段，类型 string | undefined）——改为封装内对空值
  // 显式报错，避免静默发出确定性失败的请求（code-review item 54cd19ca3bb3）。
  requireProject(project, 'markAlertHandled');
  const q = `?project=${encodeURIComponent(project)}`;
  return request(`/api/alerts/${encodeURIComponent(id)}/handled${q}`, { method: 'POST' });
}

/** add-provider-validation-alert-governance 4.3：人工撤销 superseded 失效标记，
 * 恢复未处理态（误失效纠错面）。仅 handled_by=superseded 的记录生效；
 * 其余终态后端 404（"alert is not in superseded state"）如实上报。 */
export async function revertAlertSupersede(project: string | undefined, id: string) {
  requireProject(project, 'revertAlertSupersede');
  const q = `?project=${encodeURIComponent(project)}`;
  return request(`/api/alerts/${encodeURIComponent(id)}/revert-supersede${q}`, {
    method: 'POST',
  });
}

/** add-human-adjudication-choices 5.1：人工裁决一次选择完成处置闭环。
 * 成功 = 动作执行 + 状态推进 + 告警 handled + 处置留痕一次完成；
 * 失败抛 ApiError（msg 含已执行步骤说明），告警保持未处理可重试。 */
export interface AlertResolveResult {
  ok?: boolean;
  id?: string;
  choice_id?: string;
  action?: string;
  steps?: string[];
  marked?: boolean;
  /** 后端留痕写入是否成功（留痕失败不回滚动作，后端仅 WARNING 留痕）；
   * 前端据此组织成功文案，不再假称「留痕已写入」（item 896c7e54dafd） */
  disposition_logged?: boolean;
  note?: string;
}

export async function resolveAlert(
  project: string | undefined,
  alertId: string,
  choiceId: string,
  note = '',
): Promise<AlertResolveResult> {
  // 后端硬约束：_api_alert_resolve 对缺 project 无条件 400（"missing project"），
  // 告警均按项目归档，不存在项目无关的可裁决发射点。签名无法收紧为必填——
  // 现网调用面（useAlertAdjudication）传的是 AlertItem.project（可选字段，
  // 类型 string | undefined）——改为封装内对空值显式报错，避免类型层邀请
  // 非法调用（code-review item 54cd19ca3bb3）。
  requireProject(project, 'resolveAlert');
  // project 只走 body 通道（code-review item 7045ef4ae4c7）：POST 载荷本就
  // 内聚 project/alert_id/choice_id/note，旧的 ?project= 双通道系冗余
  //（后端 query 优先、body 兜底，两通道并存只会邀请日后失配）
  return request<AlertResolveResult>('/api/alert-resolve', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project, alert_id: alertId, choice_id: choiceId, note }),
  });
}

export function clearAllAlerts() {
  return request('/api/alerts/clear', { method: 'POST' });
}

// ── 处置链视图（/api/chain，add-escalation-chain-admin-arbiter 5.2，只读） ──

/** 链在办件（escalation_chain_state.json in_flight 区，admin_monitor 兜底看护同源） */
export interface ChainInFlightItem {
  chain_id: string;
  signature: string;
  spec?: string | null;
  phase: string;
  started_at?: string;
  /** 1.1 富化：同签名最近上升件描述截断 160 字符（无上升件 null，显「—」） */
  problem?: string | null;
  /** 1.1 富化：签名配额联查（签名无计数条目 null——前端显「—」不伪 0） */
  admin_attempts_used?: number | null;
  arbiter_rulings?: number | null;
  admin_cap?: number;
  arbiter_cap?: number;
  /** 1.1 富化：run 标识尽力提取（链台账→pending disposition 回落，不可得 null） */
  run_id?: string | null;
  /** 来源项目名（路由层行级注入：单项目与跨项目聚合分支均在办件注入） */
  project?: string;
}

/** 签名配额水位（spec=null 信号附 subject/granularity 主体键投影） */
export interface ChainSignatureQuota {
  signature: string;
  spec?: string;
  subject?: string;
  granularity: 'spec' | 'subject' | 'type';
  admin_attempts: number;
  admin_cap: number;
  arbiter_rulings: number;
  arbiter_cap: number;
  exhausted: boolean;
  last_seen?: string;
  last_spec_status?: string;
  /** 1.1 富化：同签名链上结果计数（总数/待人工，组头聚合与结果标签用） */
  esc_total: number;
  esc_pending: number;
  project?: string;
}

/** 链关联上升件（链终点直写、携带 chain 关联键；close_cause 区分收口来源） */
export interface ChainEscalationItem {
  id: string;
  project?: string;
  spec?: string | null;
  signal_type?: string;
  severity?: string;
  created?: string;
  description?: string;
  /** 上升件登记时从注册表快照下发的裁决选项（5.2 抽屉只读预览用） */
  choices?: AlertChoice[];
  evidence?: string;
  recommended_action?: string;
  handled?: boolean;
  handled_by?: string;
  handled_at?: string;
  close_cause?: string | null;
  /** 自动执行投影（add-adjudication-auto-exec 5.1 读侧下发；absent/null =
   * 投影不可得或非 escalation 记录）——executed 徽标与 grace 倒计时派生键 */
  auto_exec?: {
    executed: boolean;
    recommended_choice?: string | null;
    risk_tier?: string | null;
    skip_reason?: string | null;
    anchor_at?: string | null;
    due_at?: string | null;
    created_at?: string;
  } | null;
  /** 链上下文（escalation_chain 链终点直写；arbiter_rulings/admin_attempts_used
   * 为终点时刻配额计数，admin_trail 条目含 run_id/result/success/error/handoff） */
  chain?: {
    chain_id?: string;
    signature?: string;
    granularity?: string;
    endpoint_kind?: string;
    endpoint_reason?: string;
    admin_attempts_used?: number;
    arbiter_rulings?: number;
    admin_trail?: {
      run_id?: string;
      result?: string;
      success?: boolean;
      error?: string;
      escalate?: boolean;
      choice_id?: string;
      handoff?: string;
      handoff_reason?: string;
    }[];
    handoff_reason?: string;
    arbiter_run_id?: string;
    arbiter_ledger_ids?: (string | number)[];
  };
}

export interface ChainSummary {
  in_flight: number;
  signatures: number;
  quota_exhausted: number;
  escalations: number;
  queue: number;
}

export interface ChainOverviewData {
  project?: string;
  summary: ChainSummary;
  in_flight: ChainInFlightItem[];
  signatures: ChainSignatureQuota[];
  escalations: ChainEscalationItem[];
  queue: ChainEscalationItem[];
  /** 缺省跨项目聚合分支的逐项目摘要与总额（?project 单项目分支不下发） */
  total?: ChainSummary;
  projects?: { name: string; summary: ChainSummary }[];
  /** ?project 不存在/未就绪时的**有意 200** 错误体（调用方按 error 分支） */
  error?: string;
}

/** 读取处置链视图（只读；缺省跨项目聚合） */
export async function getChainOverview(project?: string): Promise<ChainOverviewData> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<ChainOverviewData>(`/api/chain${qs}`);
}

// ── 裁决自动执行徽标/倒计时（add-adjudication-auto-exec 5.2，纯逻辑） ──

/**
 * 自动执行徽标（executed=handled_by=auto-policy）：独立徽标而非静默混入
 * 人工闭环——「已收口」绿标只表达终态，本徽标表达「执行者是策略引擎」。
 * 未自动执行的记录返回 null（不渲染）。
 */
export function autoExecBadge(
  esc?: Pick<ChainEscalationItem, 'auto_exec'> | null,
): { label: string; color: string } | null {
  if (!esc?.auto_exec?.executed) return null;
  return { label: intlText('services.autoExec.badge'), color: 'cyan' };
}

/**
 * grace 否决窗倒计时标注（满足条件的 pending 告警）：投影给出明确推荐
 * （recommended_choice）且为可逆档（reversible-experiment，与策略引擎
 * 判据②同词表）且 due_at 可解析时下发；窗口未满返回剩余时长标注（纯函数
 * 不自带秒级 tick，文本随调用方重渲染/轮询周期刷新，消费点 ChainPanel 为
 * 30s 轮询粒度，code-review item 497a6fc4e80e），已满显示
 * 「等待自动执行」（引擎 60s 轮询到点即执行）。非 pending（已收口/已
 * 执行）、推荐不明确、非可逆档一律 null（不渲染，避免误导人工）。
 */
export function autoExecCountdown(
  esc?: Pick<ChainEscalationItem, 'auto_exec' | 'handled'> | null,
  now: Date = new Date(),
): { text: string; done: boolean } | null {
  const p = esc?.auto_exec;
  if (!p || p.executed || esc?.handled) return null;
  if (!p.recommended_choice || p.risk_tier !== 'reversible-experiment') return null;
  if (!p.due_at) return null;
  const due = Date.parse(p.due_at);
  if (!Number.isFinite(due)) return null;
  const diffMs = due - now.getTime();
  if (diffMs <= 0) return { text: intlText('services.autoExec.waiting'), done: true };
  const totalSec = Math.floor(diffMs / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return {
    text: intlText('services.autoExec.countdown', { time: h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}` }),
    done: false,
  };
}

// ── 项目 SPEC 列表（/api/specs，与 v1 项目视图同源） ──

export interface SpecSummary {
  name: string;
  status: string | null;
  mode?: 'fast-track' | 'full' | null;
  /**
   * add-spec-chinese-title：SPEC 主标题（display name，纯展示）。id/name 关系：
   * 英文名 name = id（一切寻址/排序/交互的键不变），本字段仅消费在名称列
   * 副标题行与名称关键字过滤命中两处；数据源为 /api/specs 条目透传的
   * .spec.yaml title 字段（项目 locale 语言），缺失为 null/undefined。
   */
  title?: string | null;
  /**
   * add-locale-driven-artifacts-and-titles 3.3：SPEC 英文标题（可选，与
   * title 双语双字段透传）。展示按界面语言选择（utils/specTitle.ts
   * pickSpecTitle：当前语言缺失回退另一语言），搜索两种标题都命中。
   */
  title_en?: string | null;
  /**
   * add-spec-level-locale-override 2.2：SPEC 级产物语言（.spec.yaml 可选
   * locale 字段，zh/en）。纯数据透传（design D5：不加徽章/筛选等展示元素），
   * 缺失或非法为 null。
   */
  locale?: string | null;
  /** add-spec-archive：是否已归档（活跃目录 spec/changes/<name>/ 不存在即 true） */
  archived?: boolean;
  priority: number | null;
  created: string | null;
  updated: string | null;
  error: string | null;
  /** add-spec-scheduling-controls D6：定时拾取时间（ISO8601 UTC 或 null，未到期前不被 daemon 拾取） */
  start_after?: string | null;
  /** add-spec-scheduling-controls D6：冻结定时解冻目标时间（ISO8601 UTC 或 null，null=永久冻结） */
  frozen_until?: string | null;
  /**
   * 冻结态（后端单点判定：结构化 frozen 字段优先，回退「用户指令冻结：」文本前缀）。
   * 自动冻结（内容完整性闸门 / 预算闸门 / env 阻塞）不带文本前缀，只认 error
   * 会漏判——前端 MUST 用该字段判定冻结，不得自行 startsWith。
   */
  frozen?: boolean;
  /**
   * add-blocked-repairing-display：blocked SPEC 处置相位（后端单点判定，与 frozen
   * 同模式，前端只消费不重复判定）。repairing=在飞处置 agent（admin-/arbiter- run
   * /链在办件）、queued=自愈队列挂起待处置件（pending disposition/deferred 让行）、
   * null=等待人工面（含人工升级件/冻结转人工）。仅 status=blocked 时有值，其余
   * 状态恒 null。显示层 only：真实状态恒 blocked，筛选/计数不受影响。
   */
  blocked_phase?: 'repairing' | 'queued' | null;
  /** add-task-progress-verify-phase：任务进度列阶段——"verify" 仅当 status==testing；
   * add-quality-gates-visibility 增 "gates"（implementing 收尾 / testing ocr 在飞），
   * 其余 "impl"（判定单点在后端） */
  progress_phase?: 'verify' | 'impl' | 'gates';
  /** add-task-progress-verify-phase：verify 阶段当前步骤文案（验证引擎 current，非空才渲染） */
  verify_current?: string;
  /**
   * add-quality-gates-visibility：门禁阶段（"gates"）——implementing 收尾
   * （任务全勾且门禁文件可见未了结）或 testing 且 ocr 车道在飞（判定单点在后端
   * spec_summary）。gates 阶段下任务进度列展示门禁完成度 gates_done/gates_total。
   */
  gates_done?: number;
  gates_total?: number;
  /** gates 阶段当前进展文案（running 门或 failed 归因，非空才渲染） */
  gates_current?: string;
  task_done: number;
  task_total: number;
  /** run 层实时进度（fix-implementer-task-progress D3）：不依赖 tasks.md 编号 */
  run_progress?: { done: number; total: number; current?: string[] } | null;
  /**
   * 存活心跳（2026-09-15 原地补充）：run_progress 依赖 TaskCreate/TaskUpdate，
   * 该工具族虽经 CLAUDE_CODE_ENABLE_TODO_TOOLS=1 恢复，但实现期间 agent 未必
   * 立刻建 Task、历史 run 也可能无事件。本字段以「产物是否仍在写」
   * 提供不依赖任务工具的存活线索，前端据此在进度单元显示「进行中」。
   */
  run_activity?: { active: boolean; last_event_seconds_ago: number | null } | null;
  verify_done: number;
  verify_total: number;
  verify_error: string | null;
  /** verification-phase-progress：出题进度（testing 且执行未开始时后端统计场景文件已落盘数；其余 null） */
  generation?: { done: number; total: number } | null;
  scenario_count: number;
  total_duration: number;
  latest_run: string | null;
  latest_run_status: string | null;
  /** add-spec-review-gate D10：最近方案评审 run ID（reviewing 态必有值，评审相关 blocked 亦可回看） */
  reviewer_run?: string | null;
  /** add-spec-status-modal-budget D3：实现尝试预算已用次数（_impl_run_budget_used，缺省 0） */
  budget_used?: number;
  /** add-spec-status-modal-budget D3：per-spec 覆盖值（正整数或 null=跟随全局） */
  budget_override?: number | null;
  /** add-spec-status-modal-budget D3：有效预算（覆盖 > 全局 > 缺省，与闸门同源解析，前端不重复实现） */
  budget_effective?: number;
  /** open-impl-budget-ceiling：有效上限（agents.impl_run_budget_max，前端输入框 max 与此同源） */
  budget_max?: number;
  /** add-spec-manual-activation D12：前置依赖（规范化后，null=无依赖，否则逗号分隔依赖名串） */
  depends_on?: string | null;
  /**
   * 取消保持态（add-cancelled-spec-resume-action D4）：SPEC 因人工取消 run 被
   * daemon 置为有意等待（_cancelled_hold: true），全部自动恢复链路对其跳过，
   * 唯一出路是「恢复运行」显式复位。后端单点归一化布尔，前端据此条件渲染。
   */
  cancelled_hold?: boolean;
}

// v1 兼容契约：未知/不存在项目返回 200 + {error, specs: []}（无 project 键，
// 有意不走 404），列表页按响应体 error 字段分支渲染
export async function getSpecs(project: string): Promise<{ project?: string; specs: SpecSummary[]; error?: string }> {
  return request(`/api/specs?project=${encodeURIComponent(project)}`);
}

// SPEC 行内操作（与 v1 右键菜单/文档弹窗同源端点）

export function setSpecPriority(project: string, spec: string, priority: number) {
  return request(
    `/api/spec-priority?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ priority }) },
  );
}

export function deleteSpec(project: string, spec: string) {
  // add-freeze-stop-inflight-agents 6.1：返回类型扩展——该 spec 有在跑 agent
  // 时后端异步受理返回 {accepted: true, stopping: N}（202）；无在跑 agent 时
  // 为既有同步删除结果。
  return request<{ ok: boolean; accepted?: boolean; stopping?: number; archived?: boolean; archive_path?: string | null }>(
    `/api/spec-delete?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

export function clearSpecError(project: string, spec: string) {
  return request(
    `/api/spec-error-clear?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

export function invokeSpecAdmin(project: string, spec: string, prompt?: string) {
  return request(
    `/api/spec-admin-invoke?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(prompt ? { prompt } : {}),
    },
  );
}

export function freezeSpec(project: string, spec: string) {
  // add-freeze-stop-inflight-agents 6.1：返回类型扩展——冻结操作后端返回
  // 已停止的在跑 agent 计数（stopped_agents，0/缺省 = 无在跑 agent）。
  return request<{ ok: boolean; frozen?: boolean; stopped_agents?: number; error?: string | null }>(
    `/api/spec-freeze?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

export function unfreezeSpec(project: string, spec: string) {
  return request(
    `/api/spec-unfreeze?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── SPEC 人工晋升 drafted → ready（add-draft-promotion-gate D4） ──

export interface PromoteResult {
  ok: boolean;
  found: boolean;
  violations?: string[];
  reason?: string;
  error?: string;
}

/** 人工晋升 drafted SPEC（软化+lint+transition ready） */
export function promoteSpec(project: string, spec: string) {
  return request<PromoteResult>(
    `/api/spec-promote?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── SPEC 重新评审（add-spec-review-gate D8） ──

export interface ReReviewResult {
  ok: boolean;
  project?: string;
  spec?: string;
  error?: string;
}

/** 重新评审 blocked SPEC（评审相关 blocked → reviewing，开放条件后端校验） */
export function reReviewSpec(project: string, spec: string) {
  return request<ReReviewResult>(
    `/api/spec-re-review?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── SPEC 审批推送（add-spec-approve-push-modal） ──

export interface ApprovePushResult {
  ok: boolean;
  project?: string;
  spec?: string;
  created?: string;
  error?: string;
}

/** 审批推送 done SPEC（写文件信号，daemon 主循环拾取后执行 approve_push） */
export function approveSpecPush(project: string, spec: string) {
  return request<ApprovePushResult>(
    `/api/spec-approve-push?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── SPEC 任务缺口人工回炉（fix-impl-tasks-completion-gate P1′/D8） ──

export interface TaskReflowResult {
  ok: boolean;
  spec?: string;
  status?: string;
  gap_tasks?: string[];
  reason?: string;
  error?: string;
}

/** 把 task-gap 拦截滞留 verified 的 SPEC 复位为 ready（daemon 重新派发实现者） */
export function reflowSpec(project: string, spec: string) {
  return request<TaskReflowResult>(
    `/api/spec-task-reflow?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── SPEC 定时拾取 / 冻结管理（add-spec-scheduling-controls D5/D6） ──

export interface StartAfterResult {
  ok: boolean;
  project: string;
  spec: string;
  start_after: string | null;
  /** 清空定时时即时唤醒信号写出失败（fix-scheduling-kick-single-slot D3）：非空时须提示「由下次扫描派发」 */
  warning?: string;
  error?: string;
}

/** 设置/清除 SPEC 定时拾取时间（value=ISO8601 UTC / null 清除 / "manual" 设为待激活） */
export function setSpecStartAfter(project: string, spec: string, value: string | null) {
  return request<StartAfterResult>(
    `/api/spec-start-after?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value }),
    },
  );
}

// ── SPEC 手工激活（add-spec-manual-activation D10/D12-D11） ──

export interface ActivateResult {
  ok: boolean;
  project: string;
  spec: string;
  start_after: string | null;
  /** 即时唤醒信号写出失败（fix-scheduling-kick-single-slot D3）：非空时须提示「由下次扫描派发」 */
  warning?: string;
  reason?: string;
  error?: string;
}

/** 激活待激活 SPEC（start_after manual → null 并即时唤醒派发；非待激活返回 {ok:false, reason}） */
export function activateSpec(project: string, spec: string) {
  return request<ActivateResult>(
    `/api/spec-activate?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

/** 恢复取消保持态 SPEC 结果（add-cancelled-spec-resume-action D4） */
export interface ResumeSpecResult {
  ok: boolean;
  project?: string;
  spec?: string;
  /** 降级标志：无可保留分支，已降级全新重派 */
  degraded?: boolean;
  /** 降级原因（degraded=true 时）或拒绝原因（ok=false 时） */
  reason?: string;
  /** 即时唤醒信号写出失败：非空时须提示「由下次扫描派发」 */
  warning?: string;
  error?: string;
}

/**
 * 恢复取消保持态 SPEC（复位 ready + 保留分支续做/降级全新重派 + 即时唤醒派发）。
 * 非取消保持态/冻结态/wm 不可用返回 {ok:false, reason}（幂等拒绝，STATE 零变更）。
 */
export function resumeSpec(project: string, spec: string) {
  return request<ResumeSpecResult>(
    `/api/spec-resume?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

export interface FreezeConfigResult {
  ok: boolean;
  project: string;
  spec: string;
  mode: 'permanent' | 'scheduled' | 'unfreeze';
  frozen_until: string | null;
  unfrozen?: boolean;
  error?: string;
}

/**
 * 冻结管理配置：permanent=永久冻结（清定时解冻）；
 * scheduled=设置定时解冻时间（until=ISO8601 UTC，已过去立即解冻）；
 * unfreeze=立即解冻。仅对冻结 spec 生效。
 */
export function setSpecFreezeConfig(
  project: string,
  spec: string,
  mode: 'permanent' | 'scheduled' | 'unfreeze',
  until?: string | null,
) {
  return request<FreezeConfigResult>(
    `/api/spec-freeze-config?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode, until: until ?? null }),
    },
  );
}

export function archiveSpec(project: string, spec: string) {
  return request<{ ok: boolean; from: string; to: string }>(
    `/api/spec-archive?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    { method: 'POST' },
  );
}

// ── per-spec 实现尝试预算覆盖（add-spec-status-modal-budget D3） ──

export interface SpecBudgetResult {
  ok: boolean;
  project: string;
  spec: string;
  budget: number | null;
  error?: string;
}

/** 设置/清除 SPEC 的实现尝试预算覆盖（budget=正整数写入，上限 agents.impl_run_budget_max；null 清除，恢复跟随全局） */
export function setSpecBudget(project: string, spec: string, budget: number | null) {
  return request<SpecBudgetResult>(
    `/api/spec-budget?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ budget }),
    },
  );
}

/** add-run-cancel：发起 run 取消请求（POST /api/run-cancel） */
export function cancelRun(project: string, runId: string, reason?: string) {
  return request<{ requested: boolean; project: string; run_id: string; created?: string }>(
    `/api/run-cancel?project=${encodeURIComponent(project)}&run_id=${encodeURIComponent(runId)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: reason || '' }),
    },
  );
}

export async function getSpecDoc(
  project: string,
  spec: string,
  doc: 'proposal' | 'design' | 'tasks' | 'verification' | 'scenarios',
): Promise<{ found: boolean; content: string }> {
  return request(
    `/api/spec-doc?project=${encodeURIComponent(project)}&spec=${encodeURIComponent(spec)}&doc=${encodeURIComponent(doc)}`,
  );
}

// ── SPEC 详情（/api/specs/<spec>?project=，聚合 verdict/verify/tasks/timeline/scenarios/bugs/screenshots/token_usage） ──

/**
 * 后端框架组装文案的 i18n 结构（quality-gates-i18n）：载荷跨客户端共享且经 SSE
 * 广播（无请求语境），后端不在路由层按 Accept-Language 改写，而是随 zh 文案一并
 * 下发结构、前端按自身界面语言渲染（渲染单源 pages/projects/qualityGates.ts
 * renderGateI18n）。节点形态：
 *   - string：自由文本（落盘归因原文），原样透传
 *   - { key, params? }：前端目录文案 + 参数（参数值可为嵌套节点）
 *   - { join, sep }：子节点渲染后以分隔符拼接（丢弃空串）
 */
export type GateI18nNode =
  | string
  | number
  | { key: string; params?: Record<string, GateI18nNode> }
  | { join: GateI18nNode[]; sep: 'comma' | 'enum' };

export interface SpecDetail {
  name: string;
  project: string;
  status: string | null;
  mode?: 'fast-track' | 'full' | null;
  priority: number | null;
  created: string | null;
  updated: string | null;
  error: string | null;
  branch?: string | null;
  depends_on?: string | null;
  // add-spec-subtitle-and-row-click（task 1.1）：主标题——id/name 关系同
  // SpecSummary.title：英文名（name）是唯一键，标题是 .spec.yaml 的纯
  // 展示字段（项目 locale 语言），数据源为 /api/specs/<spec> 详情响应透传，
  // 缺失为 null（副标题行不渲染）。
  title?: string | null;
  // add-locale-driven-artifacts-and-titles 3.3：英文标题（可选，双语双字段），
  // 展示按界面语言选择并回退，同 SpecSummary.title_en。
  title_en?: string | null;
  // add-spec-level-locale-override 2.2：SPEC 级产物语言（纯数据透传，同
  // SpecSummary.locale，不加展示元素）。
  locale?: string | null;
  // add-spec-detail-duration：累计耗时（秒），与列表页耗时列同源同口径
  total_duration?: number;
  // 验证结论 — 对应后端 data.py parse_verdict() 返回结构
  verdict?: {
    exists: boolean;
    status: string;
    status_detail: string;
    conclusion: string;
    summary?: {
      passed: string | null;
      failed: string | null;
      errors: string | null;
      product_bugs: string | null;
      env_issues: string | null;
    };
  };
  // 验证进度 — 后端字段名 verify_progress（parse_verify_progress() 返回结构）
  verify_progress?: {
    exists: boolean;
    done: number;
    total: number;
    current?: string;
    step?: string | null;
    error?: string | null;
  };
  // 质量门禁 — add-quality-gates-visibility：parse_quality_gates() 返回结构，
  // items 恒 6 道且顺序同后端 GATE_ORDER（前端不排序；门名/框架归因按界面语言
  // 经 desc_key / detail_i18n 渲染——quality-gates-i18n）
  quality_gates?: {
    exists: boolean;
    done: number;
    total: number;
    current?: string;
    /** 进展文案的 i18n 结构（后端框架模板组装时携；渲染见 renderGateI18n） */
    current_i18n?: GateI18nNode;
    items: Array<{
      id: string;
      desc: string;
      /** 门名前端目录键（projects.qualityGates.gate.<id>）；zh desc 保留为回退 */
      desc_key?: string;
      status: 'passed' | 'failed' | 'running' | 'pending' | 'skipped' | 'unknown';
      detail?: string;
      /** 框架模板组装的 detail 携结构；缺省 = detail 是落盘自由文本，原样透传 */
      detail_i18n?: GateI18nNode;
    }>;
  };
  // verification-phase-progress：出题进度（生成阶段 verify_progress 为空态时有值）
  generation?: { done: number; total: number } | null;
  // run 层实时进度 — run_task_progress() 返回结构（不依赖 tasks.md 编号）
  run_progress?: { done: number; total: number; current?: string[] } | null;
  // 存活心跳 — run_activity() 返回结构（不依赖任务工具，产物是否仍在写）
  run_activity?: { active: boolean; last_event_seconds_ago: number | null } | null;
  // 任务清单 — parse_tasks() 返回的分组数组（非 {groups} 包装）
  tasks?: Array<{
    title: string;
    done: number;
    total: number;
    tasks: Array<{
      id: string;
      desc: string;
      done: boolean;
    }>;
  }>;
  // tasks.md 空解析显式提示（task-track R3）— 存在但未解析出任务分组时非空
  tasks_note?: string | null;
  // 时间轴 — 状态节点字段为 from/to，运行节点为 agent_type，admin 运维节点
  // 为 record_kind/severity/handled/result，验证执行节点为 total/passed 等
  // （get_spec_timeline 返回结构）
  timeline?: Array<{
    // fix-timeline-chain-nodes-invisible：处置链事件节点（kind="chain"，
    // add-escalation-chain-admin-arbiter 5.1 链事件台账联查派生）
    // integration-verify（add-integration-verify 4.1）：集成验证轮次节点
    kind: 'state' | 'run' | 'admin' | 'verify' | 'chain' | 'integration-verify';
    time: string;
    from?: string;
    to?: string;
    // 状态节点回退方向单源（get_spec_timeline 按生命周期序下发）：true=回退转移；
    // 存量/归档数据可能缺失，详情页缺失时回退旧判定（带 reason 即视为回退）
    backward?: boolean;
    // 折叠状态节点：完整状态序列（首尾与 from/to 一致，中间状态不省略）
    chain?: string[];
    reason?: string;
    run_id?: string;
    agent_type?: string;
    status?: string;
    duration_seconds?: number;
    spec?: string;
    // add-harness-brand-projection 3.1：run meta 的 harness（run_metrics 旁路
    // 行透出；存量 run 缺省 claude，前端回退链消费）
    harness?: string;
    // 验证执行节点：verify_engine 报告摘要（report.json 仅引擎验证写入）
    total?: number;
    passed?: number;
    failed?: number;
    warnings?: number;
    errors?: number;
    env_error?: string;
    // 运行节点：ClaudeCode 最后一条总结（result 事件的 result 字段，兜底 assistant 文本）
    summary?: string;
    // 运行节点：实际驱动的 LLM（provider_marker 的 model@provider，failover 取最后一个）
    llm?: string;
    // 运行节点：spec 当前实现重试轮次（仅最新 run 节点携带，>0 时出现；_timeline_with_retry）
    retry_count?: number;
    retry_max?: number;
    // add-model-billing-cost-display：可计价 run 的本地计算成本（$；不可计价不渲染）
    cost_usd?: number;
    // ocr 车道 run 节点（add-timeline-ocr-lane-visibility）：审查对象摘要
    // （转录 start 事件 message：分支与 from..to 审查区间；缺失不下发不渲染）
    lane_summary?: string;
    // arbiter run 节点（add-arbiter-quality-display）：处置台账联查命中时
    // 下发的结构化处理记录（root_cause/action_or_upgrade 后端已截断 200
    // 字符；台账缺失/未命中 fail-open 不下发，前端零渲染）
    arbiter?: {
      kind: string;
      root_cause?: string;
      action_or_upgrade?: string;
      signal_type?: string;
    };
    // 最新「→ testing」状态节点（add-timeline-ocr-lane-visibility）：ocr 门
    // 当前状态（与质量门禁 Card 同源合成；非 running 前端零渲染注记）
    ocr_gate?: { status: string; detail?: string; detail_i18n?: GateI18nNode };
    // 立项原话（add-timeline-origin-request）：首个 state 节点携带的
    // /fenix-new 立项原话（spec 目录 request.md 原文；文件缺失/空白/读异常
    // 不下发，其余节点不携带，前端不渲染任何占位）
    origin_request?: string;
    // admin 运维节点（add-timeline-admin-events）：escalation/disposition 事件
    record_kind?: 'escalation' | 'disposition';
    signal_type?: string;
    severity?: string;
    description?: string;
    handled?: boolean;
    result?: string;
    // 处置链事件节点（fix-timeline-chain-nodes-invisible）：链事件台账联查
    // 字段（kind="chain"）；summary 复用上方字段（台账 action_or_upgrade
    // 截断 200，与 run 节点 summary 共型）
    chain_kind?: string;
    chain_id?: string;
    signature?: string;
    // 集成验证轮次节点（add-integration-verify 4.1，kind="integration-verify"）：
    // 轮次台账字段透传（round/endpoint/trigger/status/progress；elapsed 复用
    // duration_seconds 字段名，gate/scenario_source/reason 弹窗语境消费）
    round?: number;
    endpoint?: string;
    trigger?: string;
    /** add-iv-workstation-flavors：本轮工位形态（旧台账缺字段按 windows） */
    flavor?: string;
    elapsed?: number;
    progress?: { done: number; total: number };
    // 阶段（timeline.py 节点字段 phase：queued → creating → agent；时间轴节点
    // 的「容器创建中」提示与当前事项文案都按它分流——后端一直在下发，类型
    // 此前漏声明）
    phase?: string;
    gate?: boolean;
    scenario_source?: string;
    // 失败节点注记：首个 fail 判词的场景序号（无判词不下发）
    failed_at_scenario?: number;
    // 当前执行事项（仅进行中且 agent 阶段下发）：按声明序首个尚无判词的
    // 场景名，全部场景已出判词 / 创建中 / 终态轮不下发（timeline.py
    // _iv_current_scenario）
    current_scenario?: string;
  }>;
  // add-integration-verify（任务 4.3）：立项集成验证声明徽标（.spec.yaml
  // integration_verify: true 时 true；spec_detail fail-open 下发）
  integration_verify_declared?: boolean;
  // 场景结果 — report.json 的 scenarios 平铺数组（parse_report）
  scenarios?: Array<{
    scenario_id: string;
    description?: string;
    status: 'pass' | 'warning' | 'fail' | 'error';
    // 场景 kind（web/cli/api；multi-kind-report-compat，缺省 web）
    kind?: string;
    step_results?: Array<{
      success: boolean;
      action?: string;
      description?: string;
      detail?: string;
      error?: string;
    }>;
    assertion_results?: Array<{
      pass?: boolean;
      type?: string;
      label?: string;
      message?: string;
      detail?: string;
      error?: string;
      actual?: string | number | object;
      // 引擎按类型输出的字段（web: core/verify_engine/assertions.py；
      // cli/api: cli_assertions.py / api_assertions.py 口径），见 detail.tsx assertionDetail
      selector?: string;
      expected?: string | number | object;
      text?: string;
      attribute?: string;
      mode?: string;
      errors?: string[];
      filtered_network?: string[];
      matched?: string[];
      parent?: string;
      child?: string;
      relation?: string;
      actual_count?: number;
      compare_selector?: string;
      z_index_self?: number;
      z_index_compare?: number;
      operator?: string;
      // cli
      path?: string;
      exists?: boolean;
      glob?: string;
      count?: number;
      stream?: string;
      negate?: boolean;
      actual_snippet?: string;
      // api
      header?: string;
      hit_count?: number;
      min?: number;
    }>;
    screenshots?: string[];
  }>;
  // report.json 元信息（损坏时 error 非空）
  report?: {
    exists?: boolean;
    error?: string | null;
    timestamp?: string | null;
    summary?: {
      total?: number;
      passed?: number;
      warnings?: number;
      failed?: number;
      errors?: number;
      blocked_env?: number;
    };
    // 降级标注（add-planready-artifact-gate D4）：框架合成报告时从
    // degrade_context.json 注入 report.json 顶层 degrade_annotation；
    // 无降级时缺省（前端不渲染）
    degrade_annotation?: {
      reason?: string;
      run_id?: string;
      duration_seconds?: number;
      cost_usd?: number | null;
      degraded_at?: string;
    };
  };
  // Bug 列表
  bugs?: Array<{
    id: string;
    severity: 'critical' | 'major' | 'minor' | 'info';
    source?: string;
    description: string;
    scenario?: string;
    assertion?: string;
    evidence?: string;
    screenshots?: string[];
  }>;
  // 被分类过滤（非 product-bug）的失败/错误场景摘要 — 后端
  // parse_filtered_failures() 返回结构（fix-verify-verdict-visibility）
  filtered_failures?: Array<{
    scenario_id: string;
    classification?: 'test-defect' | 'flaky' | 'env' | string;
    evidence_summary?: string;
    screenshots?: string[];
    status_corrected?: boolean;
    status?: 'fail' | 'failed' | 'error' | string;
  }>;
  // 失败截图 — list_screenshots() 返回 {file,size,mtime} 对象数组（非纯文件名）
  screenshots?: Array<{
    file: string;
    size?: number;
    mtime?: string;
  }>;
  // Token 用量 — cost_usd 仅网关真实回传时存在（金额展示不伪造）；
  // cache 分项为 null 表示该 spec 未记录过分项数据（历史条目），前端不显示缓存括号
  token_usage?: {
    tokens_in: number;
    tokens_out: number;
    cache_creation_input_tokens?: number | null;
    cache_read_input_tokens?: number | null;
    cost_usd?: number | null;
    cost_available?: boolean;
  };
  // add-model-billing-cost-display：SPEC 级成本合计（本地计算口径）。
  // 计费开关关闭时后端不下发该字段；computed_usd 为 null = 全部 run 不可计价
  cost_summary?: {
    computed_usd: number | null;
    priced_runs: number;
    unpriced_runs: number;
  };
}

export async function getSpecDetail(project: string, spec: string): Promise<SpecDetail> {
  return request<SpecDetail>(
    `/api/specs/${encodeURIComponent(spec)}?project=${encodeURIComponent(project)}`,
  );
}

// ── SPEC 协作拓扑（/api/specs/<spec>/topology，add-spec-topology-bigscreen） ──
//
// 后端单点派生（core/dashboard/data/topology.py），前端零拓扑推导：节点
// stage/lane/role 与 kpis 口径全部由服务端下发，本文件仅承载传输形态。

// 七阶段列（管线视图列序；值域与后端 STAGES 一致）
export type TopologyStage = 'demand' | 'plan' | 'dev' | 'review' | 'test' | 'ops' | 'delivery';
// 八泳道（协作时序视图行序；交付终点不单设泳道 → lane=null）
export type TopologyLane = 'user' | 'pm' | 'demand' | 'plan' | 'dev' | 'review' | 'test' | 'ops';
export type TopologyNodeKind = 'run' | 'verify' | 'user' | 'pm' | 'approve' | 'delivery';
export type TopologyEdgeType = 'handoff' | 'dispatch' | 'retry' | 'approve';

export interface TopologyNode {
  id: string;
  kind: TopologyNodeKind;
  stage: TopologyStage;
  lane: TopologyLane | null;
  // 角色中文名（后端按 RUN_ID_AGENT_PREFIXES 权威源归列；未知前缀为 'unknown'）
  role: string;
  label: string;
  // 节点主时间（ISO；run=started / verify=轮开始 / user=创建 / delivery=pushed 时刻）
  time?: string;
  // run 节点字段
  run_id?: string;
  base_run_id?: string;
  attempt?: number;
  transient_retry?: number;
  agent_type?: string;
  status?: string;
  duration_seconds?: number | null;
  llm?: string;
  harness?: string;
  summary?: string;
  reason?: string;
  // run 实际归属 SPEC（fix 家族子 SPEC 为 fix-<parent>，前端据此渲染 🔧 角标）
  spec?: string;
  fix?: boolean;
  // 可计价 run 的本地计算成本（$；不可计价不下发，与 timeline run 节点同口径）
  cost_usd?: number;
  // verify 节点统计（仅与现存 report.json 配对的末轮携带）
  total?: number;
  passed?: number;
  failed?: number;
  warnings?: number;
  errors?: number;
  env_error?: string;
  // dispatch 归位锚点（improve-spec-topology-pipeline-view 2.2，仅 run 首节点
  // 携带）：started 落在 transitions 相邻转移时刻区间 [t_i, t_{i+1}) 时为转移
  // 节点 id `tr:<i+1>`；缺省 = 无法定位，管线视图回退自 PMEngine 主节点画边
  dispatch_anchor?: string;
}

export interface TopologyEdge {
  from: string;
  to: string;
  type: TopologyEdgeType;
}

// PMEngine 状态转移（不折叠原始序列；channel=写侧来源标记 auto/manual）
export interface TopologyTransition {
  time: string;
  from: string;
  to: string;
  channel?: string | null;
}

export interface TopologyAdminEvent {
  time: string;
  kind: string;
  record_kind?: string;
  signal_type?: string | null;
  severity?: string | null;
  description?: string;
  handled?: boolean;
  result?: string | null;
}

export interface TopologyUserAction {
  time: string;
  action: string;
}

export interface SpecTopologyKpis {
  // done/pushed 读 STATE 固化快照，其余实时求和（秒）
  total_duration: number | null;
  // 全部 run 不可计价时为 null（与 cost_summary_from_timeline 同语义）
  total_cost_usd: number | null;
  dispatched: number;
  completed: number;
  retried: number;
}

export interface SpecTopology {
  spec: string;
  project?: string;
  status: string | null;
  archived: boolean;
  kpis: SpecTopologyKpis;
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  transitions: TopologyTransition[];
  admin_events?: TopologyAdminEvent[];
  user_actions?: TopologyUserAction[];
  // 与 detail 同族错误契约：未知项目/spec 未命中维持 200 + error 字典
  error?: string;
}

export async function getSpecTopology(project: string, spec: string): Promise<SpecTopology> {
  return request<SpecTopology>(
    `/api/specs/${encodeURIComponent(spec)}/topology?project=${encodeURIComponent(project)}`,
  );
}

// ── 管理指挥中心（/api/command-center/*，add-command-center 3.1）──
//
// 后端单点聚合（core/dashboard/data/command_center.py：KPI 四指标 + 组织
// 网格 + 交付流水线 + 执行台账 + 裁决收件箱五类只读数据），前端零推导，
// 本文件仅承载传输形态。null 语义：比率/成本 null = 分母零或不可计价，
// 前端按「—」渲染（不得显示 0）。

// KPI 四指标 + 网关配置态（GET /api/command-center/kpi）
export interface CommandCenterKpi {
  project: string | null;
  projects: string[];
  delivered_specs_7d: number;
  human_intervention_rate_7d: number | null;
  run_success_rate_7d: number | null;
  cost_per_spec_7d: number | null;
  gateway_health: { configured: boolean; providers: number };
  error?: string;
}

// 组织网格车道卡（花名册全量 ∪ 观测 lane；attributables 为在飞 run 归属
// 列表（started 降序、同 spec 去重取最新），run_id 供点击 spec 名打开运行
// 记录弹窗（2026-10-29 多 spec 并行）；attributable 为兼容字段（最新一条，
// 无 run_id）。runs/success_rate/cost 为时间窗口径（2026-10-28
// today/7d/all，窗口由 org 响应 window 回显））
export interface CommandCenterLaneCard {
  lane: string;
  zone: string;
  status: 'working' | 'idle';
  runs: number;
  success_rate: number | null;
  cost: number | null;
  activity_14d: number[];
  last_activity_ts: string | null;
  attributable: { project: string; spec: string } | null;
  // 容忍旧后端（未重启时缺键，读侧 activityLineState 兜底 running）
  attributables?: { project: string; spec: string; run_id: string }[] | null;
}

// 静态汇报线（模块级冻结结构，非配置项）
export interface CommandCenterEdge {
  from: string;
  to: string;
}

// 产品团队汇总卡（2026-10-28 追加）：需求数量=窗口内创建的活跃 SPEC 数；
// runs_total/duration_total/cost_total=窗口内全车道合计（时长为秒，
// run_metrics 指标口径回退 mtime 推算；全未计价 → null → 「—」）。
// specs=同窗活跃 SPEC 名单（add-command-center-spec-view 1.1，created 新→旧
// 由后端排序下发；可选键——旧后端缺键时前端兜底视为空名单）
export interface CommandCenterTeamSummary {
  spec_count: number;
  runs_total: number;
  duration_total: number;
  cost_total: number | null;
  specs?: { project: string; spec: string }[];
}

export interface CommandCenterOrg {
  project: string | null;
  projects: string[];
  window: string;
  // 容忍新旧前后端窗口（后端未重启时缺键）
  summary?: CommandCenterTeamSummary;
  zones: { zone: string; cards: CommandCenterLaneCard[] }[];
  edges: CommandCenterEdge[];
  error?: string;
}

// 交付流水线卡（原生 SpecStatus；implementing 卡存在在飞 run 时附 running）
export interface CommandCenterPipelineCard {
  project: string;
  spec: string;
  status: string;
  running?: { lane: string; started_at: string };
}

export interface CommandCenterPipeline {
  project: string | null;
  projects: string[];
  columns: { key: string; cards: CommandCenterPipelineCard[] }[];
  error?: string;
}

// 执行台账行（trigger 为既有调度记录数据缺口，null 不硬造）
export interface CommandCenterLedgerRow {
  project: string;
  spec: string;
  lane: string;
  outcome: string;
  duration: number | null;
  tokens: number | null;
  cost: number | null;
  started_at: string | null;
  trigger: string | null;
}

export interface CommandCenterLedger {
  project: string | null;
  projects: string[];
  rows: CommandCenterLedgerRow[];
  error?: string;
}

// 裁决收件箱卡（choices 为告警记录内只读快照；执行走既有 POST
// /api/alert-resolve，本端点纯装配）
export interface CommandCenterInboxChoice {
  id: string;
  label: string;
  desc?: string;
  action?: string;
  destructive?: boolean;
  [key: string]: unknown;
}

export interface CommandCenterInboxCard {
  id: string;
  project: string;
  spec?: string;
  run_id?: string;
  kind?: string;
  signal_type?: string;
  severity?: string;
  /** 调查叙事（侧车合并产物，形态与 AlertItem.narrative 一致）。仅当告警
   * 已合并历史侧车或 arbiter 报告时携带；生成链已退役、无生成中语义。 */
  narrative?: { text: string; model: string | null; at: string };
  choices: CommandCenterInboxChoice[];
  created_at?: string;
}

export interface CommandCenterInbox {
  project: string | null;
  projects: string[];
  cards: CommandCenterInboxCard[];
  error?: string;
}

function ccQuery(project?: string, windowParam?: string): string {
  const q = new URLSearchParams();
  if (project) q.set('project', project);
  if (windowParam) q.set('window', windowParam);
  const s = q.toString();
  return s ? `?${s}` : '';
}

export async function commandCenterKpi(project?: string): Promise<CommandCenterKpi> {
  return request<CommandCenterKpi>(`/api/command-center/kpi${ccQuery(project)}`);
}

export async function commandCenterOrg(project?: string, window?: string): Promise<CommandCenterOrg> {
  return request<CommandCenterOrg>(`/api/command-center/org${ccQuery(project, window)}`);
}

export async function commandCenterPipeline(project?: string): Promise<CommandCenterPipeline> {
  return request<CommandCenterPipeline>(`/api/command-center/pipeline${ccQuery(project)}`);
}

export async function commandCenterLedger(project?: string): Promise<CommandCenterLedger> {
  return request<CommandCenterLedger>(`/api/command-center/ledger${ccQuery(project)}`);
}

export async function commandCenterInbox(project?: string): Promise<CommandCenterInbox> {
  return request<CommandCenterInbox>(`/api/command-center/inbox${ccQuery(project)}`);
}

// spec 视图轮次行（add-command-center-spec-view 3.1）：seq 为全史编号、
// inflight 为在飞判定，均由后端单点下发、前端零推导；started_ts 为 run
// started ISO 串。
export interface CommandCenterSpecRound {
  seq: number;
  run_id: string;
  started_ts: string | null;
  inflight: boolean;
}

// spec 视图车道（花名册全量出列：零 run 车道也带 rounds: []）
export interface CommandCenterSpecRunsLane {
  lane: string;
  zone: string;
  rounds: CommandCenterSpecRound[];
}

// GET /api/command-center/spec-runs 响应（纯只读端点；错误契约与五端点
// 同族：未知项目/必填缺失 → 200 + error 字典）
export interface CommandCenterSpecRuns {
  project: string;
  spec: string;
  window: string;
  lanes: CommandCenterSpecRunsLane[];
  error?: string;
}

export async function commandCenterSpecRuns(
  project: string,
  window: string | undefined,
  spec: string,
): Promise<CommandCenterSpecRuns> {
  const q = new URLSearchParams();
  q.set('project', project);
  q.set('spec', spec);
  if (window) q.set('window', window);
  return request<CommandCenterSpecRuns>(`/api/command-center/spec-runs?${q.toString()}`);
}

// ── 运行流（/api/runs/<run_id> 系列端点，与 v1 run watch 同源） ──

export interface RunEvent {
  type: string;
  run_id: string;
  agent?: string;
  status?: string;
  content?: string;
  // SDK 侧结构化事件形态（type:"system" + subtype，add-run-record-readability D1）
  subtype?: string;
  // stderr 事件原始行
  line?: string;
  // 任务生命周期/心跳事件载荷（task_started/notification、tool_progress）
  tool_use_id?: string;
  parent_tool_use_id?: string;
  elapsed_time_seconds?: number;
  // 终态事件原因：error 事件为 error，interrupted/cancelled 事件为 reason
  error?: string;
  reason?: string;
  timestamp?: string;
  thinking?: boolean;
  reset?: boolean;
  events?: RunEvent[];
  total_events?: number;
}

export interface RunDetail {
  run_id: string;
  status: string;
  error?: string;
  events: RunEvent[];
  total_events: number;
}

// run 注入提示词读取响应（add-run-prompt-viewer 3.2）：prompt 为 null 表示
// 无记录（历史 run 早于功能上线 / 产物缺失），error 非空表示读取失败
//（数据层 unreadable 口径），两者由弹窗分别呈现
export interface RunPrompt {
  ok?: boolean;
  run_id: string;
  prompt: string | null;
  recorded_at: string | null;
  project: string;
  error?: string;
}

// 读取 run 注入提示词（add-run-prompt-viewer 3.2）：按钮点击按需调用
//（非轮询），端点 200 字典契约——prompt:null（无记录）不抛错，由弹窗提示
export async function getRunPrompt(runId: string, project: string): Promise<RunPrompt> {
  return request<RunPrompt>(
    `/api/runs/${encodeURIComponent(runId)}/prompt?project=${encodeURIComponent(project)}`,
  );
}

// 读取 run 尾部窗口：tail=尾部条数（默认 300），offsetFromEnd=窗口右端距流尾的
// 偏移（add-run-record-readability 4.3 向前分页；缺省 0 = 既有尾部截取语义）。
// 返回 total_events 为 run 流总事件行数（面板计数「共 M 条」）。
export async function getRunTail(
  runId: string,
  project: string,
  tail: number = 300,
  offsetFromEnd: number = 0,
): Promise<RunDetail> {
  const offsetQuery = offsetFromEnd > 0 ? `&offset_from_end=${offsetFromEnd}` : '';
  return request<RunDetail>(
    `/api/runs/${encodeURIComponent(runId)}?project=${encodeURIComponent(project)}&tail=${tail}${offsetQuery}`,
  );
}

export async function registerRunWatch(runId: string, project: string, cid: string): Promise<void> {
  await request(
    `/api/runs/${encodeURIComponent(runId)}/watch?project=${encodeURIComponent(project)}&cid=${encodeURIComponent(cid)}`,
    { method: 'POST' },
  );
}

export async function unregisterRunWatch(runId: string, project: string, cid: string): Promise<void> {
  await request(
    `/api/runs/${encodeURIComponent(runId)}/watch?project=${encodeURIComponent(project)}&cid=${encodeURIComponent(cid)}`,
    { method: 'DELETE' },
  );
}

// ── SPEC 状态元数据（展示标签 + 语义色，与 v1 STATUS_META 对齐） ──

export type StatusTone = 'muted' | 'info' | 'warning' | 'critical' | 'good' | 'aqua';

// 键域编译期锁定：satisfies Record<ListStatus, …> 强制键集与 listFilters 的
// LIST_STATUSES 值域完全一致——缺键（漏配元数据）与多键（值域已删除/拼写错）
// 均在此处编译报错；导出签名保持 Record<string, …> 不变。声明键序无消费语义
// （全库仅经 statusMeta() 索引访问），与 LIST_STATUSES 的顺序差异不影响行为。
// i18n 修复轮 batch-A：label 改 getter 存消息 id 经 intlText 取值（访问期翻译=
// 渲染期取值，语言切换即时生效；getter 为自有可枚举属性，键枚举/hasOwnProperty
// 语义不变，既有消费方零改动）。
export const STATUS_META: Record<string, { label: string; tone: StatusTone }> = {
  get drafted() { return { label: intlText('services.status.drafted'), tone: 'muted' }; },
  get ready() { return { label: intlText('services.status.ready'), tone: 'info' }; },
  get implementing() { return { label: intlText('services.status.implementing'), tone: 'warning' }; },
  get implemented() { return { label: intlText('services.status.implemented'), tone: 'aqua' }; },
  get testing() { return { label: intlText('services.status.testing'), tone: 'info' }; },
  get verified() { return { label: intlText('services.status.verified'), tone: 'good' }; },
  // add-integration-verify 4.5：集成验证阶段（真实工位轮次执行中；aqua 与
  // reviewing/implemented 同族进行中语气，非终态绿）
  get integrating() { return { label: intlText('services.status.integrating'), tone: 'aqua' }; },
  get 'bug-found'() { return { label: intlText('services.status.bugFound'), tone: 'critical' }; },
  get blocked() { return { label: intlText('services.status.blocked'), tone: 'critical' }; },
  get done() { return { label: intlText('services.status.done'), tone: 'good' }; },
  get pushed() { return { label: intlText('services.status.pushed'), tone: 'good' }; },
  // add-spec-review-gate D1：方案评审中（dedicated tone 独立于其他 info 暖色）
  get reviewing() { return { label: intlText('services.status.reviewing'), tone: 'aqua' }; },
} satisfies Record<ListStatus, { label: string; tone: StatusTone }>;

export function statusMeta(status: string): { label: string; tone: StatusTone } {
  // 自有键判定（code-review item faae7855f046）：裸方括号取值沿原型链，
  // status 恰为 'constructor'/'toString' 等继承键名时命中的是 Object 原型
  // 上的函数（真值），绕过 `||` 回退并返回无 label/tone 的函数对象；移入
  // Object.hasOwn 使此类非法值统一落入下方回退分支（「未知」占位）。与
  // blockedPhaseMeta 同类先例（item 3722da2b924e）同口径；target=esnext
  // （tsconfig），ES2022 Object.hasOwn 可用。
  if (Object.hasOwn(STATUS_META, status)) return STATUS_META[status];
  return { label: status || intlText('common.status.unknown'), tone: 'muted' };
}

// ── blocked SPEC 处置相位标签（add-blocked-repairing-display 任务 2.1） ──

// 相位→标签/tone 映射（值域锁死后端单点判定 blocked_phase：repairing/queued；
// 其余一切经 statusMeta 原样回退）。tone 选型（design 决策 5）：修复中=进行中蓝
// （info，与「验证中」同类语义）、排队中=等待橙（warning）、阻塞维持 critical 红。
// 三态可区分：前两者 MUST NOT 沿用阻塞的 critical 红。键域刻意不含 null/非法值
// ——回退路径统一走 statusMeta（现状行为），不在此造第二份「阻塞」元数据。
const BLOCKED_PHASE_META: Record<'repairing' | 'queued', { label: string; tone: StatusTone }> = {
  get repairing() { return { label: intlText('services.blockedPhase.repairing'), tone: 'info' }; },
  get queued() { return { label: intlText('services.blockedPhase.queued'), tone: 'warning' }; },
};

/**
 * blocked SPEC 的状态标签渲染辅助（列表状态列/移动卡片、详情页头部与 spec 快速
 * 切换下拉三处共用同一单源，禁复制分支）。
 *
 * status=blocked 且相位命中（repairing/queued）时覆盖标签；blocked_phase 缺席/
 * null/非法值（存量前端缓存/增量 patch 竞态）→ statusMeta 原样（回退「阻塞」
 * critical 红，行为与现状一致）；非 blocked 状态渲染完全不变。
 */
export function blockedPhaseMeta(
  record?: { status?: string | null; blocked_phase?: 'repairing' | 'queued' | null } | null,
): { label: string; tone: StatusTone } {
  const phase = record?.blocked_phase;
  // 自有键判定（code-review item 3722da2b924e）：`in` 沿原型链判定，
  // 'constructor'/'toString' 等继承键名恒命中并回退出 Object 构造函数
  // （.label/.tone 得 undefined，fail-open 失效）；Object.hasOwn 使非法值
  // 统一落入下方 statusMeta 回退（「阻塞」critical 红），守卫意图才成立。
  // target=esnext（tsconfig），ES2022 Object.hasOwn 可用。
  if (record?.status === 'blocked' && phase && Object.hasOwn(BLOCKED_PHASE_META, phase)) {
    return BLOCKED_PHASE_META[phase as 'repairing' | 'queued'];
  }
  return statusMeta(record?.status || '');
}

// ── 配置管理（/api/config，复用 v1 后端） ──

export interface LlmProvider {
  name: string;
  baseurl: string;
  apikey: string;
  // 与后端 YAML 字段一致：默认模型为 model，env 为运行时注入子进程的环境变量
  model?: string;
  env?: Record<string, string>;
  // improve-provider-billing-config（task 3.1）：计费配置内嵌 Provider 对象
  billing?: ProviderBilling;
}

// improve-provider-billing-config（task 3.1）：内嵌 billing 的价格行——归属于
// 所属 Provider 卡片（不再含 provider 字段），行内模型名 + 4 项单价
export interface ProviderBillingPrice {
  model: string;
  /** 每百万输入 token 费用（$/1M tokens） */
  input_per_million: number;
  /** 每百万输出 token 费用（$/1M tokens） */
  output_per_million: number;
  /** 每百万缓存命中 token 费用（$/1M tokens） */
  cache_read_per_million: number;
  /** 每百万缓存写入 token 费用（$/1M tokens） */
  cache_creation_per_million: number;
}

export interface ProviderBilling {
  /** 卡片级计费开关（缺省 false；关闭时价格区隐藏、该卡片不参与成本计算） */
  enabled?: boolean;
  prices?: ProviderBillingPrice[];
}

export interface LlmConfig {
  providers?: LlmProvider[];
}

// 后端 normalize_agent_models 规范化视图：provider 链统一为对象数组，
// model 为解析后值（元素自带 > 角色级 > provider 默认），无法解析时为 null
export interface AgentModelChainElement {
  provider: string;
  model?: string | null;
}

export interface AgentModelAssignment {
  model?: string | null;
  provider: string | AgentModelChainElement | AgentModelChainElement[];
}

export interface AgentsModels {
  [role: string]: AgentModelAssignment;
}

export interface AgentsConfig {
  models?: AgentsModels;
  /** 子代理模型覆盖（agents.subagent_model_override）：非空时，直连 Provider 车道的
   * 隔离 settings.json 的 env 子代理 tier 映射（CLAUDE_CODE_SUBAGENT_MODEL 等）使用
   * 该值而非 provider 默认模型；留空 = 使用 provider model */
  subagent_model_override?: string;
  max_concurrent?: number;
  max_turns?: number;
  run_timeout_seconds?: number;
  daily_run_limit?: number;
  token_budget_millions?: number;
  impl_run_budget?: number;
  /** open-impl-budget-ceiling：实现尝试预算的可配置上限（agents.impl_run_budget_max，缺省 100，硬天花板 1000） */
  impl_run_budget_max?: number;
  /** 重启重验预算（agents.verify_redo_budget，缺省 3）：daemon 重启恢复路径累计重验次数上限 */
  verify_redo_budget?: number;
  /** 同因重派熔断阈值（agents.max_same_cause_redispatches，缺省 3，范围 1-100）：
   * 同一 spec 连续以同一归因（归一化指纹）判失败重派达该阈值 → 冻结转人工，不再自动重派 */
  max_same_cause_redispatches?: number;
  /** 瞬断治理（fix-provider-transient-backoff D6）：原地退避秒序列（逗号分隔，缺省 30,60,120） */
  transient_backoff_schedule?: string;
  /** 瞬断终态 dispatch 排程等待秒（缺省 600） */
  transient_redispatch_delay_seconds?: number;
  /** 全局同错误指纹熔断阈值（窗口内次数，缺省 3；0=关闭） */
  transient_break_threshold?: number;
  /** 熔断滑动窗口秒（缺省 600） */
  transient_break_window_seconds?: number;
  /** 熔断冷却秒（缺省 600） */
  transient_break_cooldown_seconds?: number;
  /** fast-track 派发前规模预检（agents.scale_precheck）：总开关 + 两阈值 */
  scale_precheck?: ScalePrecheckConfig;
}

/** 规模预检配置（agents.scale_precheck）：fast-track 派发前按规模分档 */
export interface ScalePrecheckConfig {
  /** 总开关：关闭后预检完全不执行（既不提高 extension 预算也不降级完整模式） */
  enabled?: boolean;
  /** higher 档阈值（严格大于才升档，缺省 30）：超过则提高 extension 上限，仍走 fast-track */
  higher_threshold?: number;
  /** full 档阈值（严格大于才降级，缺省 45）：超过则 mode 改写为 full，改走完整模式 */
  full_threshold?: number;
}

export interface GatesConfig {
  approve_mode?: 'manual' | 'auto';
  /** 草稿晋升模式（add-draft-promotion-gate）：manual 时 drafted SPEC 停留草稿态等待人工放行（/fenix-ready / 项目页按钮 / CLI promote） */
  promote_mode?: 'manual' | 'auto';
  /** 方案评审模式（add-spec-review-gate）：auto=默认全量评审，never=完全关闭 */
  spec_review_mode?: 'auto' | 'never';
  /** start_after 门控覆盖范围（add-start-after-scope-config）：dispatch（缺省）= 只约束实现派发链（旧行为），full = 同时约束晋升/评审入口 */
  start_after_scope?: 'full' | 'dispatch';
}

export interface VerifyConfig {
  /** static 验证契约的服务范围：main=主树（方案 1，默认）| worktree=验证 worktree（方案 2） */
  static_scope?: 'main' | 'worktree';
  /** worktree node_modules 供给模式：hardlink=主树硬链接副本（默认，共享 inode）| prefer-offline=npm 缓存安装 */
  deps_mode?: 'prefer-offline' | 'hardlink';
  /** planner 生成节流：全框架同时在出题的 planner 数上限（0/缺省=不节流） */
  planner_max_concurrent?: number;
  /** serving 目录自动回收（fix-verify-serving-disk-reclaim）：enabled=false 时禁用
   *  .fenix/verify-serving/ 目录与 boot.log 的生命周期清扫（缺省 true） */
  serving_reclaim?: { enabled?: boolean };
  /** 实现阶段末尾代码质量审查开关（impl-code-review-gate）：开启后实现者会在
   *  收尾阶段调用 bin/ocr_review.py（ocr）审查本次改动并自行修正真实问题；
   *  缺省 false，需环境已安装 ocr，未安装时自动跳过 */
  impl_code_review?: boolean;
  /** 收尾审查 ocr LLM 单请求超时秒（add-impl-code-review-tuning，缺省 600，
   *  正整数；写入 run 级 ocr provider 配置 custom_providers.fenix-impl.timeout_sec，
   *  确定性生效） */
  impl_code_review_timeout_sec?: number;
  /** ocr 车道级硬超时秒（add-impl-ocr-parallel-lane，缺省 2400，正整数）：
   *  run 级整体墙钟上限，与单请求超时 impl_code_review_timeout_sec
   *  按键分离，MUST NOT 共用（design D2） */
  impl_code_review_lane_timeout_sec?: number;
  /** 收尾审查 ocr 并发子任务上限（add-impl-code-review-tuning，缺省 4——
   *  add-impl-ocr-parallel-lane 由 2 上调；正整数；经提示词命令示例
   *  --concurrency <n> 承载，实现者须照抄命令示例） */
  impl_code_review_concurrency?: number;
  /** 全仓审查并发（add-code-review-concurrency-and-429-resilience，缺省 4，
   *  正整数）：控制全仓审查 run（manual_full/manual_window/scheduled）的
   *  并行审查度——提示词侧子代理扇出上限 + ocr scan --concurrency 双通道
   *  同键注入 */
  repo_code_review_concurrency?: number;
  /** 收尾审查 ocr 力度预设（add-impl-code-review-tuning，缺省 'low'；经提示词
   *  命令示例 --effort <v> 承载，实现者须照抄命令示例） */
  impl_code_review_effort?: 'low' | 'medium' | 'high';
  /** 实现分支合并后异步 ocr 车道的 join 裁决双档模式
   *  （add-impl-ocr-parallel-lane，缺省 'gate'）：gate=车道发现非 rejected
   *  findings 时打回修复轮（上限 1 轮，超限转台账）；advisory=findings 一律
   *  写 code-review 台账、join 永不打回 */
  impl_code_review_mode?: 'gate' | 'advisory';
}

export interface SelfReviewConfig {
  /** 每日自省总开关（add-daily-self-review，缺省 false） */
  enabled?: boolean;
  /** 每晚执行时间 HH:MM（缺省 02:00） */
  run_at?: string;
  /** 是否把既有 todo.md 全文注入自省 prompt（缺省 false） */
  read_todo?: boolean;
}

/** 周期性代码审查（admin.code_review；add-code-review-agent-and-quality-tab） */
export interface CodeReviewConfig {
  /** 是否启用周期性代码审查（缺省 false；手动触发不受此开关约束） */
  enabled?: boolean;
  /** 全仓审查 manifest 上限（正整数，缺省 500）：超过截断 */
  max_files?: number;
  /** 审查范围（add-code-review-scope-config）：window（缺省）| full，非法值回退 window */
  scope?: 'window' | 'full';
  /** 台账准入两档（narrow-review-fix-loop）：defect（缺省，只装有限缺陷集）
   *  | all（兼容旧口径全量入账），非法值回退 defect */
  ledger_admission?: string;
  /** 停滞告警阈值（分钟，正整数，缺省 15；add-code-review-sharded-out） */
  stall_alert_minutes?: number;
  /** 触发时点（add-code-review-run-at，HH:MM）：缺省回退 admin.self_review.run_at，
   *  后端恒回显生效值（get_code_review_config 单源回退） */
  run_at?: string;
  /** 全仓兜底周期（天，add-review-full-cadence）：scope=window 时周期审查按
   *  last_full_run_at 水位判到期改跑全仓档；正整数天数或 0=关闭，缺省 7；
   *  仅 scope=window 生效 */
  full_every_days?: number;
}

/** 自动修复代码问题（admin.code_review_fix；add-code-review-auto-fix） */
export interface CodeReviewFixConfig {
  /** 自动修复总开关（缺省 false = 全链路零动作） */
  enabled?: boolean;
  /** 每批修复的台账条目数（正整数，缺省 20；1–1000 仅为设置页输入控件约束，
   *  后端不设上界） */
  batch_size?: number;
  /** 定向回归开关（缺省 true——配置缺席或非法均视为开；读侧按 !== false
   *  归一口径，与 QualityPanel 4.3 注释一致；add-codefix-affinity-batching） */
  targeted_regression?: boolean;
  /** severity 分级门限总开关（缺省 false = 关闭：当天发现的所有内容当天
   *  处理，不按严重度挂起；evo-add-codefix-severity-batch-gate，2026-10-11
   *  补缺省翻转与 Dashboard 界面） */
  severity_batch_gate_enabled?: boolean;
  /** 发现分级处置门限（词表 critical/major/minor/info，缺省 major；仅
   *  severity_batch_gate_enabled 开启时生效） */
  min_immediate_severity?: string;
  /** 周批节奏天数（正整数，缺省 7；仅 severity_batch_gate_enabled 开启时
   *  生效——低于门限条目挂起距首挂起锚达该天数后整组放行） */
  minor_batch_cadence?: number;
}

/** 周期性全量回归（admin.regression；add-test-regression-tab） */
export interface RegressionConfig {
  /** 是否启用周期性全量回归（缺省 false；手动触发不受此开关约束） */
  enabled?: boolean;
}

// add-settings-system-tab：系统页签受管 admin.* 键（read_config 白名单，
// 键集合以后端 _managed_admin_keys 为准）
export interface AdminConfig {
  /** 自动自愈总开关（缺省 true） */
  enabled?: boolean;
  /** 自愈监视器巡检周期（分钟，缺省 5） */
  interval_minutes?: number;
  /** 同 spec 同类困境信号的唤起冷却（分钟，缺省 60） */
  escalation_cooldown_minutes?: number;
  /** merge 熔断阈值（复用 agents.merge_breaker_threshold，缺省 2） */
  merge_breaker_threshold?: number;
  /** 计划性重启排水窗口（秒，0=快速停机，缺省 1800） */
  shutdown_drain_seconds?: number;
  /** 验证失败（bug-found）修复方式（add-bug-repair-mode-config，缺省 inplace）：
   * inplace=原地打回（缺省）；derive=派生 fix-* 子 SPEC */
  bug_repair_mode?: 'inplace' | 'derive';
  /** stuck 处置后静默期（分钟，缺省 120）：result=resolved/partially-resolved
   *  处置后同 (spec, signal_type) 在窗口内不产信号（0=不静默） */
  stuck_silence_minutes?: number;
  /** 告警自愈安静窗口（分钟，add-alert-self-heal-marking，缺省 1440）：基础设施
   *  瞬态族告警签名安静多久后自动标「已自愈」转已处理 */
  self_heal_quiet_minutes?: number;
  // consolidate-alerts-to-ops-page：叙事三键（narrative_enabled/
  // narrative_timeout_seconds/narrative_model）已随调查叙事生成链退役移除
}

// add-stale-code-selfheal：代码陈旧自愈配置节（enabled 缺省 true /
// idle_confirm_seconds 缺省 600，evo-reduce-stale-code-selfheal-noise）
export interface StaleCodeSelfhealConfig {
  /** 陈旧自愈总开关（缺省 true）：陈旧 + 配置启用 + 托管 + 连续空闲达阈值 → 触发重启 */
  enabled?: boolean;
  /** 连续空闲确认秒数（缺省 600）：陈旧状态 + 启用 + 托管 + 空闲持续达到该时长后 touch restart_request */
  idle_confirm_seconds?: number;
}

// add-merged-branch-gc：已合并分支 GC 配置节（enabled 缺省 true /
// retention_days 缺省 7，与 ConfigLoader.get_branch_gc_config 缺省同步）
export interface BranchGcConfig {
  /** 分支 GC 总开关（缺省 true）：false 时整个 GC 环节跳过，行为与引入前一致 */
  enabled?: boolean;
  /** 宽限期天数（缺省 7，最小 1）：分支 tip 提交早于该宽限期才会被回收 */
  retention_days?: number;
}

// ── 框架自进化（add-framework-self-evolution）───────────────────────

/** self_evolution 配置节（全局用户级键：auto_accept / max_items_per_run / spec_run_at） */
export interface SelfEvolutionConfig {
  /** 允许框架自改进（缺省 false）：打开后自动接受全部判定值得立项的条目 */
  auto_accept?: boolean;
  /** 每轮分析条目上限（1..200，缺省 20） */
  max_items_per_run?: number;
  /**
   * 立项后的 SPEC 执行时刻（缺省 null = 立即执行）。
   * "HH:mm" 表示「每日该时刻执行」——本地时区解释，立项时把新 SPEC 排到下一个
   * 该时刻（STATE.start_after），到点前不派发。
   */
  spec_run_at?: string | null;
}

// ── Arbiter 全局决策者车道（add-arbiter-lane）───────────────────────

/** arbiter 配置节（与 ConfigLoader.get_arbiter_config 归一值一致；现六键
 * （含 max_consecutive_infra_failures / preflight_ttl），键集以后端归一函数为准） */
export interface ArbiterConfig {
  /** 总开关（缺省 true）：false 时冻结/升级边走既有 narrative+人工路径，
   * 全路径与引入 Arbiter 之前一致（关闭态零侵扰） */
  enabled?: boolean;
  /** 单次调查 run 墙钟预算秒（缺省 1800） */
  budget_wallclock_s?: number;
  /** 单次调查 run token 预算（缺省 1000000） */
  budget_tokens?: number;
  /** 同触发连败死人开关阈值（缺省 2） */
  max_consecutive_failures?: number;
}

/** 处置链配置节（add-escalation-chain-admin-arbiter 5.3，四键经
 * get_chain_config 归一——非法值回退缺省，回显与生效值一致） */
export interface ChainConfig {
  /** Admin 尝试配额（次/签名，缺省 2） */
  admin_attempts?: number;
  /** Arbiter 拍板配额（次/签名，缺省 3——单源 core/config.py
   *  get_chain_config / CHAIN_ARBITER_RULINGS_DEFAULT，2026-11-03 由 2 上调） */
  arbiter_rulings?: number;
  /** 配额复位窗（天，缺省 7；SPEC 状态翻转即时清零不待窗满） */
  reset_window_days?: number;
  /** 信号黑名单（kill switch：命中信号绕过处置链直达人工，缺省空） */
  blacklist?: string[];
}

/** Arbiter 车道运行时状态（GET /api/arbiter/status） */
export interface ArbiterStatus {
  config?: ArbiterConfig;
  lane?: {
    enabled?: boolean;
    queue_depth?: number;
    active_signatures?: string[];
    failure_counts?: Record<string, number>;
    dispositioned_total?: number;
    deadmanned_total?: number;
    error?: string;
  } | null;
  ledger?: {
    total?: number;
    kinds?: Record<string, number>;
    recent?: Array<{
      id?: string;
      created?: string;
      kind?: string;
      spec?: string;
      signature?: string;
      alert_id?: string;
      run_id?: string;
    }>;
    error?: string;
  };
  project?: string | null;
}

/** 建议改进项摘要（GET /api/evolution/items 列表元素） */
export interface EvolutionItem {
  id: string;
  project: string;
  date_section: string;
  section: string;
  title: string;
  verdict?: {
    problem_exists: string;
    suggestion_sound: string;
    worth_spec: boolean;
    rationale: string;
  };
  status: string;
  has_draft: boolean;
  spec_name?: string;
  /** 文档来源：'draft'（草稿目录存在）/ 'spec'（草稿不存在但可从 SPEC 目录读回）/ null（两者皆无） */
  doc_source?: 'draft' | 'spec' | null;
  created_at: string;
  decided_at?: string;
}

/** 条目状态 → 展示文案映射（spec「状态文案映射」；batch-A 起经 intlText 渲染期取值） */
export const EVOLUTION_STATUS_LABELS: Record<string, string> = Object.setPrototypeOf(
  {
    get pending() { return intlText('services.evolutionStatus.pending'); },
    get analyzed() { return intlText('services.evolutionStatus.analyzed'); },
    get draft_failed() { return intlText('services.evolutionStatus.draftFailed'); },
    get accepted() { return intlText('services.evolutionStatus.accepted'); },
    get auto_accepted() { return intlText('services.evolutionStatus.autoAccepted'); },
    get rejected() { return intlText('services.evolutionStatus.rejected'); },
    get accept_failed() { return intlText('services.evolutionStatus.acceptFailed'); },
  },
  null,
);
// null 原型（code-review item faae7855f046）：消费侧（SuggestedImprovementsPanel
// 等文件，不在本文件内）以裸 `LABELS[s] || s` 取值，status 恰为
// 'constructor'/'toString' 等继承键名时会命中 Object 原型函数（真值）绕过回退。
// 断原型链使继承键名恒得 undefined、落入消费侧 `|| s` 原样回退，守卫意图
// 成立且无需改动消费方；自有 getter（渲染期取值）不受影响。

/** 草稿文档白名单（GET /api/evolution/draft 的 doc 参数） */
export const EVOLUTION_DOCS = ['proposal', 'design', 'tasks', 'spec'] as const;
export type EvolutionDoc = typeof EVOLUTION_DOCS[number];

export async function getEvolutionItems(project?: string): Promise<{ items: EvolutionItem[] }> {
  const q = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<{ items: EvolutionItem[] }>(`/api/evolution/items${q}`);
}

/** Arbiter 车道运行时状态（GET /api/arbiter/status，add-arbiter-lane 5.2） */
export async function getArbiterStatus(project?: string): Promise<ArbiterStatus> {
  const q = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<ArbiterStatus>(`/api/arbiter/status${q}`);
}

export async function getEvolutionAnalysis(
  itemId: string,
): Promise<{ found: boolean; content: string }> {
  return request<{ found: boolean; content: string }>(
    `/api/evolution/analysis?item_id=${encodeURIComponent(itemId)}`,
  );
}

export async function getEvolutionDraft(
  itemId: string,
  doc: EvolutionDoc,
): Promise<{ found: boolean; content: string }> {
  return request<{ found: boolean; content: string }>(
    `/api/evolution/draft?item_id=${encodeURIComponent(itemId)}&doc=${encodeURIComponent(doc)}`,
  );
}

export async function acceptEvolutionItem(
  itemId: string,
  startAfter?: string | null,
): Promise<{ ok: boolean; status?: string; spec_name?: string; error?: string }> {
  // request() 直传 RequestInit 给 fetch，须以 body 字段携带 JSON 请求体
  // （与既有 POST 封装同形态，勿用 axios 风格 data 键——fetch 不识别）
  //
  // start_after：新 SPEC 的定时拾取时刻（UTC ISO）。null/缺省 = 立项后立即执行。
  // 「立即」必须显式传 null（而非省略），才能与「未指定」区分——设置页的
  // spec_run_at 可能配着定时，用户却在弹窗里选了立即。
  return request<{ ok: boolean; status?: string; spec_name?: string; error?: string }>('/api/evolution/accept', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ item_id: itemId, start_after: startAfter ?? null }),
  });
}

/** 异步接受任务状态（GET /api/evolution/accept-status，2026-11-16 批量同意超时事故） */
export interface EvolutionAcceptJobStatus {
  phase: 'running' | 'done';
  started_at?: number;
  finished_at?: number | null;
  result: { ok: boolean; status?: string; spec_name?: string; error?: string } | Record<string, never>;
}

/**
 * 异步接受：POST async:true 立即返回 {queued}，接受动作转入服务端后台线程。
 * 单条 accept 慢时 >30s（git 提交 + STATE 注册 + todo 回写），同步请求会撞
 * 客户端 30s 超时 / frp 隧道 502，且「响应丢了 ≠ 失败」——后端可能已成功。
 * 异步化后每次 HTTP 交互都短，终态经轮询必然可达。
 * retry: draft_failed 条目原地重入（服务端锁内清失败原因置回 pending 再走接受链）。
 */
export async function acceptEvolutionItemAsync(
  itemId: string,
  startAfter?: string | null,
  retry?: boolean,
): Promise<{ queued: boolean; item_id: string; already_running?: boolean }> {
  return request<{ queued: boolean; item_id: string; already_running?: boolean }>('/api/evolution/accept', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      item_id: itemId,
      start_after: startAfter ?? null,
      async: true,
      ...(retry ? { retry: true } : {}),
    }),
  });
}

/** 轮询异步接受任务状态（无任务记录 404 → ApiError，调用方按需兜底） */
export async function getEvolutionAcceptStatus(itemId: string): Promise<EvolutionAcceptJobStatus> {
  return request<EvolutionAcceptJobStatus>(
    `/api/evolution/accept-status?item_id=${encodeURIComponent(itemId)}`,
  );
}

export async function rejectEvolutionItem(
  itemId: string,
): Promise<{ ok: boolean; status?: string; error?: string }> {
  return request<{ ok: boolean; status?: string; error?: string }>('/api/evolution/reject', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ item_id: itemId }),
  });
}

export async function deleteEvolutionItem(
  itemId: string,
): Promise<{ ok: boolean; status?: string; error?: string }> {
  // 硬删：条目移出 items.jsonl 且不写墓碑，todo.md 中同名记录可能在下一轮
  // 分析 run 重新入库（UI 确认弹窗须明示）。
  return request<{ ok: boolean; status?: string; error?: string }>('/api/evolution/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ item_id: itemId }),
  });
}

export async function clearAllEvolutionTodo(): Promise<{
  ok: boolean;
  cleared: string[];
  skipped: { project: string; reason: string }[];
  failed: { project: string; error: string }[];
}> {
  // 全局动作：清空所有项目的 .fenix/todo.md（不传项目参数）。
  // 仅清 todo.md 上游文件，不触碰 items.jsonl，故条目列表不受影响。
  return request<{
    ok: boolean;
    cleared: string[];
    skipped: { project: string; reason: string }[];
    failed: { project: string; error: string }[];
  }>('/api/evolution/clear-todo', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
}

// ── SPEC 状态事件 hook 订阅（add-spec-hooks，存 .fenix/config.yaml hooks 段） ──

export type HookAction =
  | 'restart-daemon'
  | 'restart-dashboard'
  | 'commit'
  | 'push'
  | 'commit-push'
  | 'webhook'
  | 'shell';

export interface HookConfig {
  /** 短随机 id（前端生成），UI 增删改的稳定 key */
  id: string;
  enabled?: boolean;
  /** 订阅的事件类型（十状态枚举，非空） */
  events: string[];
  action: HookAction;
  /** webhook 必填：POST 目标 URL */
  url?: string;
  /** shell 必填：命令行（bash -c 执行） */
  command?: string;
  /** commit/commit-push 可选：提交信息模板（缺省 `[fenix] hook: {spec} {event}`） */
  message?: string;
  /** commit/commit-push 可选：git pathspec 数组（缺省仅收口 spec 与 .fenix/STATE.md） */
  paths?: string[];
  /** shell 缺省 60 / webhook 缺省 10 */
  timeout_seconds?: number;
  /** restart-dashboard 可选：目标 tmux 会话名（缺省 fenix-dashboard） */
  target?: string;
}

export interface HooksConfig {
  global?: HookConfig[];
  specs?: Record<string, HookConfig[]>;
}

export const HOOK_ACTION_LABELS: Record<HookAction, string> = Object.setPrototypeOf(
  {
    get 'restart-daemon'() { return intlText('services.hookAction.restartDaemon'); },
    get 'restart-dashboard'() { return intlText('services.hookAction.restartDashboard'); },
    get commit() { return intlText('services.hookAction.commit'); },
    get push() { return intlText('services.hookAction.push'); },
    get 'commit-push'() { return intlText('services.hookAction.commitPush'); },
    get webhook() { return intlText('services.hookAction.webhook'); },
    get shell() { return intlText('services.hookAction.shell'); },
  },
  null,
);
// null 原型（code-review item 9871b17fa164）：消费侧（HookManager.tsx，不在本
// 文件内）以裸 `LABELS[a] || a` 取值，而 HookAuditRecord.action 显式容忍
// HookAction | string；action 恰为 'constructor'/'toString' 等继承键名时会命中
// Object 原型函数（真值）绕过回退，函数对象入 React 子节点渲染即崩。断原型链
// 使继承键名恒得 undefined、落入消费侧 `|| a` 原样回退；自有 getter 与
// Object.entries 枚举（选项下拉）均不受影响。口径同 EVOLUTION_STATUS_LABELS。

export interface ConfigData {
  llm: LlmConfig;
  agents: AgentsConfig;
  gates: GatesConfig;
  /** 验证契约：详见 .fenix/verify.yaml 与 core/verify_contract.py */
  verify?: VerifyConfig;
  /** add-spec-archive D5：自动归档阈值（0 = 禁用，默认 50） */
  archive?: { auto_threshold: number };
  /** add-knowledge-atlas：知识真相源总开关 + add-knowledge-atlas-maintenance：
   维护车道开关（缺省均 true；graph_enabled 已随 graphify 取消下线，不再读写） */
  knowledge?: { enabled?: boolean; audit_enabled?: boolean };
  /** add-harness-adapter-layer 6.3：agent 进程边界选型（claude|dsh，缺省
   claude；dsh 已随 add-dsh-adapter-integration 部署，保存与派发健康检查同词表）。
   区别于 agents 段（per-agent 行为配置） */
  agent?: { harness?: string };
  /** add-iv-workstation-flavors：集成验证工位形态缺省（后端归一，缺失/非法
   *  回显 windows；详情页确认层据此预选，设置页不提供编辑 UI） */
  iv?: { flavor?: string };
  /** add-daily-self-review：每日自省（admin.self_review 现四键：enabled/run_at/
   *  read_todo/todo_head_restore，键集以 get_self_review_config 归一为准） */
  self_review?: SelfReviewConfig;
  /** add-settings-system-tab：系统配置（admin.* 受管键） */
  admin?: AdminConfig;
  /** add-spec-hooks：两级 hook 订阅配置（global + specs） */
  hooks?: HooksConfig;
  /** add-stale-code-selfheal：代码陈旧自愈（enabled / idle_confirm_seconds） */
  stale_code_selfheal?: StaleCodeSelfhealConfig;
  /** evo-merge-back-wip-artifact-scope / fix-artifact-paths-hardcoded-default：
   构建产物路径（项目级可编辑）+ 三态标志（has_build_artifacts：undefined=未裁决 /
   true=有产物按路径判定 / false=已声明无产物） */
  // has_build_artifacts 三态（code-review item deed1f27d507）：后端
  // worktree_config_view 恒发该键，未裁决取 None → JSON null（非 undefined），
  // 故类型含 null。
  // add-merged-branch-gc：分支 GC 两键（后端恒发 branch_gc 子段，经
  // get_branch_gc_config 归一——非法值回退缺省，回显与生效值一致）
  worktree?: {
    build_artifact_paths?: string[];
    has_build_artifacts?: boolean | null;
    branch_gc?: BranchGcConfig;
  };
  /** add-framework-self-evolution：自进化配置（auto_accept / max_items_per_run） */
  self_evolution?: SelfEvolutionConfig;
  /** add-arbiter-lane：全局决策者车道（经 get_arbiter_config 归一——
   * 非法值回退缺省，回显与生效值一致；现六键，键集以后端归一函数为准） */
  arbiter?: ArbiterConfig;
  /** add-escalation-chain-admin-arbiter 5.3：处置链四键（经 get_chain_config
   * 归一——非法值回退缺省，回显与生效值一致） */
  chain?: ChainConfig;
  /** add-code-review-agent-and-quality-tab：周期性代码审查（admin.code_review 现六键，
   *  键集以 get_code_review_config 归一为准；设置页「质量」页签读写；项目页
   *  「代码审查」分面只读触发按钮与进度） */
  code_review?: CodeReviewConfig;
  /** add-test-regression-tab：周期性全量回归（admin.regression；设置页「质量」页签开关） */
  regression?: RegressionConfig;
  /** add-code-review-auto-fix：自动修复代码问题（admin.code_review_fix 两键，
   *  设置页「质量」页签读写；项目页「代码审查」分面呈现进度） */
  code_review_fix?: CodeReviewFixConfig;
  scope: 'user' | 'project';
  raw_exists: boolean;
  sources: Record<string, string>;
  error?: string;
  project?: string;
  description?: string;
  /** 英文简介（project.description_en，设置页项目简介面板编辑） */
  description_en?: string;
  saved?: boolean;
  path?: string;
  /** sync-from-user action=clear 返回：实际删除的项目级键（{section: {key: 原值}}）；
   *  null = 项目级文件不存在（本来就没有覆盖） */
  cleared?: Record<string, Record<string, unknown>> | null;
}

export async function getConfig(project?: string): Promise<ConfigData> {
  const q = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<ConfigData>(`/api/config${q}`);
}

export async function saveConfig(
  project: string | undefined,
  payload: Partial<ConfigData>,
): Promise<ConfigData> {
  const q = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<ConfigData>(`/api/config${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

/** AI 重新生成项目简介回包：description / description_en 为落盘后的生效值
 *  （生成缺某语言时该语言保留既有值），面板据此回填草稿并以同值二次保存。 */
export interface RegenerateDescriptionResult {
  ok: boolean;
  description?: string;
  description_en?: string;
  error?: string;
}

export async function regenerateProjectDescription(project: string): Promise<RegenerateDescriptionResult> {
  // per-call 超时（code-review item c9e2a7e67173）：后端同步跑 headless
  // claude，预算单源在 SERVER_BUDGET_SECONDS 对照表（服务端调参只改表）。
  return request<RegenerateDescriptionResult>(
    `/api/project/describe?project=${encodeURIComponent(project)}`,
    { method: 'POST' },
    { timeoutMs: PROJECT_DESCRIBE_TIMEOUT_MS },
  );
}

// ── code-review（add-code-review-agent-and-quality-tab）──────────────

export interface CodeReviewItem {
  item_id: string;
  project: string;
  review_id: string;
  review_kind: string;
  reviewed_at: string;
  spec: string;
  file: string;
  line: number;
  // 含漂移值 high/medium/low（ocr scan 原样透传落台账，实测 80/543 条），
  // 与 QualityTab SEVERITY_COLOR/过滤下拉的读侧归一口径注释对齐
  severity: 'critical' | 'high' | 'major' | 'medium' | 'minor' | 'low' | 'info';
  category: string;
  title: string;
  description: string;
  suggestion: string;
  evidence: string;
  fingerprint: string;
  status: 'open' | 'in_spec' | 'resolved' | 'ignored';
  // 核销来源标记（evo-code-review-snapshot-writeoff-integrity R4）：仅
  // resolved 条目携带——'code-fix-auto'=合回修复核销 / 'snapshot_closed'=
  // 快照核销（本轮未再观测而关闭，非修复成果）；缺失=存量历史条目，前端
  // 按快照关闭口径解读（后端不回填改写）
  resolution?: string | null;
  // 复发链指针（fix-review-writeoff-chain-and-terminal-dedup 3.2）：终态
  // 相似命中新建条目指向的既有条目 item_id；仅复发新建条目携带，后端无
  // 归一/不补缺省——缺字段的存量条目不渲染「复发自」标签（零迁移）
  recurrence_of?: string;
  spec_name: string | null;
  first_seen_at: string;
  last_seen_at: string;
  resolved_at?: string | null;
}

/** 最近一轮审查落账统计（narrow-review-fix-loop；read_progress.ingest_stats 透出，
 *  文件缺失/损坏时后端回 null） */
export interface CodeReviewIngestStats {
  run_id: string;
  at: string;
  /** 准入档位：defect | all */
  policy: string;
  inserted: number;
  updated: number;
  merged_similar: number;
  skipped_admission: number;
}

export interface CodeReviewProgress {
  running: boolean;
  review_id: string | null;
  review_kind: string | null;
  total: number;
  done: number;
  current: string | null;
  /** 最近一轮审查落账统计（narrow-review-fix-loop）；无数据/损坏为 null */
  ingest_stats?: CodeReviewIngestStats | null;
}

/** add-code-review-agent-and-quality-tab：读取问题台账（默认仅 open，可逗号选状态）。
 *  2026-09-24：severity/page/pageSize 可选下发——表格分页 server-side，返回
 *  过滤后 total；不传 page/pageSize 时后端回退全量（旧消费者兼容）。
 *  sortBy/sortOrder 可选下发——两列排序同样 server-side（与过滤/分页同层）：
 *  分页形态下客户端 sorter 只重排当页 10 行，排序语义失真。后端白名单外值
 *  回退默认排序（severity 升序）。 */
export async function getCodeReviewItems(
  project: string,
  opts?: {
    statuses?: string[];
    severity?: string;
    page?: number;
    pageSize?: number;
    sortBy?: 'severity' | 'status';
    sortOrder?: 'asc' | 'desc';
  },
): Promise<{ items: CodeReviewItem[]; total?: number }> {
  const statusQ =
    opts?.statuses && opts.statuses.length
      ? `&status=${encodeURIComponent(opts.statuses.join(','))}`
      : '';
  const severityQ = opts?.severity ? `&severity=${encodeURIComponent(opts.severity)}` : '';
  const sortQ =
    opts?.sortBy ? `&sort_by=${opts.sortBy}&sort_order=${opts.sortOrder || 'asc'}` : '';
  // 分页参数判空与 getAdminActivities 同口径（code-review item 5a2cbd5c0537）：
  // 用 != null 显式判空而非真值判断，避免 page=0/pageSize=0 被当成「未传」
  // 静默降级为不分页请求（当前分页 1-based、0 非合法入参，无现网缺陷）。
  const pageQ =
    opts?.page != null && opts?.pageSize != null
      ? `&page=${opts.page}&page_size=${opts.pageSize}`
      : '';
  return request<{ items: CodeReviewItem[]; total?: number }>(
    `/api/code-review/items?project=${encodeURIComponent(project)}${statusQ}${severityQ}${sortQ}${pageQ}`,
  );
}

/** add-code-review-agent-and-quality-tab：读取审查运行进度 */
export async function getCodeReviewProgress(
  project: string,
  timeoutMs?: number,
): Promise<CodeReviewProgress> {
  return request<CodeReviewProgress>(
    `/api/code-review/progress?project=${encodeURIComponent(project)}`,
    undefined,
    timeoutMs === undefined ? undefined : { timeoutMs },
  );
}

/** 自动修复进度（add-code-review-auto-fix；GET /api/code-review/fix-progress） */
export interface CodeReviewFixProgress {
  running: boolean;
  phase: 'idle' | 'selecting' | 'fixing' | 'regressing' | 'retrying' | 'merging'
    | 'blocked' | 'failed';
  total: number;
  done: number;
  current: string;
  batch_no: number;
  reason: string;
  activation_id: string;
  /** add-code-fix-item-level-progress：本批已处置条数（明细不可得时 null） */
  item_done: number | null;
  /** 最近一条处置结果摘要（明细不可得/尚未产生时 null） */
  current_item: CodeReviewFixProgressCurrentItem | null;
  /** 本批条目数（批上下文缺失时 null，条级文案分母） */
  batch_total: number | null;
  /**
   * add-code-fix-startup-stage-visibility：准备期启动阶段（读侧实时合成，
   * 批处于 fixing/retrying 且 out 零有效行时非空；不激活/不可知时 null）。
   * item_done 为 null 时本字段驱动进度卡准备段渲染。
   */
  startup_stage: CodeReviewFixProgressStartupStage | null;
}

/** add-code-fix-startup-stage-visibility：启动阶段（waited_minutes 取不到 birth time 时为 null） */
export interface CodeReviewFixProgressStartupStage {
  stage: string;
  waited_minutes: number | null;
}

/** add-code-fix-item-level-progress：最近一条处置结果摘要（title/line 由台账回查补全，降级时缺省） */
export interface CodeReviewFixProgressCurrentItem {
  item_id: string;
  /** status/file 由后端从 agent 产物行拷贝（仅校验 item_id），可合法为 null（D4 降级语义） */
  status: string | null;
  file: string | null;
  title?: string;
  line?: number;
}

/** add-code-review-auto-fix：读取自动修复进度（无副作用，缺失文件返回缺省态） */
export async function getCodeReviewFixProgress(project: string): Promise<CodeReviewFixProgress> {
  return request<CodeReviewFixProgress>(
    `/api/code-review/fix-progress?project=${encodeURIComponent(project)}`,
  );
}

/** add-code-review-agent-and-quality-tab：手动触发审查（full=全仓库 / window=本周期）。409 时抛错带后端文案 */
export function triggerCodeReview(project: string, scope: 'full' | 'window', confirm = false) {
  return request<{ ok: boolean; scope: string; requested_at: string }>(
    `/api/code-review/run?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope, confirm }),
    },
  );
}

/** add-code-review-trigger-ack：审查触发受理判定结果（GET
 *  /api/code-review/run-result 透传 .fenix/code_review_request_result.json）
 *
 * wire 契约：缺省态（文件缺失/损坏）后端返回**全 null 字段对象**
 * （requested_at/status/reason/message/finished_at 均为 null，运行时真值为
 * null 而非字段缺席）。前端以 ``requested_at`` 真值且与本次触发返回的
 * ``requested_at`` 一致回链判定是否本次结果；``status`` 三值：
 * started（已投递执行）/ dropped（被守卫拒绝）/ failed（已受理但前置失败）。
 */
export interface CodeReviewRunResult {
  requested_at?: string | null;
  status?: 'started' | 'dropped' | 'failed' | null;
  reason?: string | null;
  message?: string | null;
  finished_at?: string | null;
}

/** add-code-review-trigger-ack：读取审查触发受理判定结果（无副作用，缺失返回缺省态） */
export async function getCodeReviewRunResult(
  project: string,
  timeoutMs?: number,
): Promise<CodeReviewRunResult> {
  return request<CodeReviewRunResult>(
    `/api/code-review/run-result?project=${encodeURIComponent(project)}`,
    undefined,
    timeoutMs === undefined ? undefined : { timeoutMs },
  );
}

/** 手动「自动修复」触发判定结果（add-code-fix-manual-trigger；
 *  GET /api/code-review/fix-run-result 透传 .fenix/code_fix_request_result.json）
 *
 * wire 契约：缺省态（文件缺失/损坏/未消费完）后端返回**全 null 字段对象**
 * （request_created/triggered/reason/message/finished_at 均为 null，与
 * CodeReviewRunResult 缺省形态一致——item 351a32cc7049 统一两侧口径；
 * 前身 74c58ba954c8 曾按空对象 {} 如实声明可选）。前端以 ``request_created``
 * 真值且与本次触发返回的 ``requested_at`` 一致回链判定是否本次结果，
 * null 缺省恒不匹配。
 */
export interface CodeFixRunResult {
  request_created?: string | null;
  triggered?: boolean | null;
  reason?: string | null;
  message?: string | null;
  finished_at?: string | null;
}

/** add-code-fix-manual-trigger：手动触发自动修复（写文件信号，daemon 消费）。
 *  受理返回 200 {ok, requested_at}；409（并发/残留未消费信号）抛错带后端文案。 */
export function triggerCodeFixRun(project: string) {
  // [fenix-ignore:468d69c4a34a] 问题已不存在：本封装已带空对象 body（与同族
  // triggerCodeReview/triggerRegression 同口径），Content-Type 声明名副其实。
  return request<{ ok: boolean; requested_at: string }>(
    `/api/code-review/fix-run?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
  );
}

/** add-code-fix-manual-trigger：读取手动触发判定结果（无副作用，缺失返回缺省态） */
export async function getCodeFixRunResult(
  project: string,
  timeoutMs?: number,
): Promise<CodeFixRunResult> {
  return request<CodeFixRunResult>(
    `/api/code-review/fix-run-result?project=${encodeURIComponent(project)}`,
    undefined,
    timeoutMs === undefined ? undefined : { timeoutMs },
  );
}

/** add-code-review-agent-and-quality-tab：把选中条目批量生成修复 SPEC
 *
 * ``startAfter`` 三态（与设置页「同意立项」同一语义，见 ScheduleFields）：
 * 缺省/undefined = 立即执行；``"manual"`` = 待激活；UTC ISO = 定时拾取。
 * 显式传 null 亦为立即执行——后端按「缺省/null/空串 → 立即」归一。
 */
export function generateFixSpec(
  project: string,
  itemIds: string[],
  startAfter?: string | null,
) {
  return request<{
    ok: boolean;
    spec_name: string;
    skipped: Array<{ item_id: string; reason: string }>;
    error?: string;
    start_after?: string | null;
  }>(
    `/api/code-review/generate-spec?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_ids: itemIds, start_after: startAfter ?? null }),
    },
  );
}

/** add-code-review-agent-and-quality-tab：逐条人工状态流转（ignored / open 清除归属） */
export function setCodeReviewItemStatus(project: string, itemId: string, status: 'ignored' | 'open') {
  return request<{ ok: boolean; item_id: string; status: string; error?: string }>(
    `/api/code-review/items/status?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ item_id: itemId, status }),
    },
  );
}

// ── agent 提示词（add-agent-prompt-files 任务 3.2）─────────────────────

export interface AgentPrompt {
  type: string;
  file: string;
  content: string;
}

export interface ProjectPromptsMeta {
  name: string;
  path: string;
  extras: Record<string, string>;
}

export interface PromptsData {
  /** 项目缺档等场景接口以 HTTP 200 返回 {error: "..."}，此时不含 agents */
  agents?: AgentPrompt[];
  project?: ProjectPromptsMeta;
  error?: string;
}

export async function getPrompts(project?: string): Promise<PromptsData> {
  const q = project ? `?project=${encodeURIComponent(project)}` : '';
  return request<PromptsData>(`/api/prompts${q}`);
}

export async function saveProjectPrompt(
  project: string,
  agentType: string,
  content: string,
): Promise<{ ok: boolean; agent_type: string; path: string }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ ok: boolean; agent_type: string; path: string }>(`/api/prompts${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent_type: agentType, content }),
  });
}

// ── 项目 todo.md（/api/todo，设置页「自省」面板查看与编辑）──

export interface TodoData {
  project: string;
  path: string;
  /** 文件尚不存在（自省未运行过）时为 false，content 为空串 */
  exists: boolean;
  content: string;
}

export async function getTodo(project: string): Promise<TodoData> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<TodoData>(`/api/todo${q}`);
}

export async function saveTodo(
  project: string,
  content: string,
): Promise<{ ok: boolean; project: string; path: string }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ ok: boolean; project: string; path: string }>(`/api/todo${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  });
}

// ── 项目 verify.yaml（/api/verify-yaml，设置页「项目简介」面板查看与编辑）──

export interface VerifyYamlData {
  project: string;
  path: string;
  /** 文件尚不存在时为 false，content 为空串 */
  exists: boolean;
  content: string;
}

export async function getVerifyYaml(project: string): Promise<VerifyYamlData> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<VerifyYamlData>(`/api/verify-yaml${q}`);
}

export async function saveVerifyYaml(
  project: string,
  content: string,
): Promise<{ ok: boolean; project: string; path: string }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ ok: boolean; project: string; path: string }>(`/api/verify-yaml${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  });
}

export async function getVerifyYamlTemplate(): Promise<{ path: string; template: string }> {
  return request(`/api/verify-yaml-template`);
}

// ── 质量页签：open-code-review 安装探测与一键安装 ──────────────────────

export interface OcrStatus {
  installed: boolean;
  bin: string | null;
  version: string | null;
}

export async function getOcrStatus(): Promise<OcrStatus> {
  return request<OcrStatus>(`/api/quality/ocr-status`);
}

export async function installOcr(): Promise<{
  ok: boolean;
  version: string | null;
  error?: string | null;
}> {
  // 补 error 字段（code-review item 52c15fcd9bc1）：后端失败路径返回
  // {ok:false, error:"…", version:null}，前端旧类型缺 error 使调用方无法透出原因。
  // per-call 超时（code-review item bbd22d435c3e）：服务端同步安装，预算
  // 单源在 SERVER_BUDGET_SECONDS 对照表（服务端调参只改表）。
  return request<{ ok: boolean; version: string | null; error?: string | null }>(
    `/api/quality/ocr-install`,
    { method: 'POST' },
    { timeoutMs: OCR_INSTALL_TIMEOUT_MS },
  );
}

export async function autodraftVerifyYaml(
  project: string,
  overwrite: boolean,
): Promise<{ ok: boolean; project: string; status: 'dispatched' | 'skipped'; message: string }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{
    ok: boolean;
    project: string;
    status: 'dispatched' | 'skipped';
    message: string;
  }>(`/api/verify-yaml-autodraft${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ overwrite }),
  });
}

// ── LLM Provider 健康检测（add-provider-health-check，/api/config/llm-health-check）──

/** 健康检测结果：ok=true 时 model 回显请求的模型名；失败按四分类
    （http_error 带 status / connection_error / timeout / empty_reply）。 */
export interface LlmHealthCheckResult {
  ok: boolean;
  latency_ms: number;
  error_kind?: 'http_error' | 'connection_error' | 'timeout' | 'empty_reply' | null;
  status?: number | null;
  error?: string | null;
  model?: string | null;
}

/** LLM Provider 健康检测：daemon 代理对 {baseurl}/v1/messages 发最小消息请求
    （后端 15s 超时，默认 30s 请求超时可覆盖，无需 per-call 调整）。 */
export async function checkLlmHealth(params: {
  baseurl: string;
  apikey: string;
  model: string;
}): Promise<LlmHealthCheckResult> {
  return request<LlmHealthCheckResult>(`/api/config/llm-health-check`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
}

// ── SPEC 状态事件 hook 审计（add-spec-hooks，/api/hooks/audit） ──

export interface HookAuditRecord {
  ts: string;
  spec: string;
  event: string;
  from_status?: string | null;
  to_status?: string | null;
  hook_id?: string | null;
  action: HookAction | string;
  scope: 'global' | 'spec';
  status: 'success' | 'failure' | 'noop' | 'skipped';
  detail?: string;
  duration_ms?: number;
}

export interface HookAuditData {
  project?: string | null;
  audit: HookAuditRecord[];
}

export async function getHookAudit(
  project: string,
  spec?: string,
  limit = 20,
): Promise<HookAuditData> {
  const q = new URLSearchParams();
  q.set('project', project);
  if (spec) q.set('spec', spec);
  q.set('limit', String(limit));
  return request<HookAuditData>(`/api/hooks/audit?${q.toString()}`);
}

// ── 帮助中心（/api/help/*，读取框架仓库 docs/help/）──

export interface HelpDocMeta {
  /** 相对 docs/help/ 的 POSIX 路径（如 guides/07-governance-safeguards.md） */
  name: string;
  title: string;
  /** 英文覆盖层 docs/help/en/<同名路径> 的 H1（bilingual-help-docs）；无英文版时缺省 */
  title_en?: string;
  /** 组标识：路径首段目录名；根级文档为空字符串 */
  group?: string;
}

export interface HelpDocItem extends HelpDocMeta {
  content: string;
}

export async function getHelpDocs(): Promise<{ docs: HelpDocMeta[] }> {
  return request<{ docs: HelpDocMeta[] }>('/api/help/docs');
}

export async function getHelpDoc(name: string): Promise<HelpDocItem> {
  const q = `?name=${encodeURIComponent(name)}`;
  return request<HelpDocItem>(`/api/help/doc${q}`);
}

/**
 * 按界面语言取帮助文档（bilingual-help-docs）：英文界面先取英文覆盖层 `en/<name>`，
 * 404/缺省时回落中文基础路径并标 `fallback: true`；中文界面直接取基础路径。
 * 返回的 `name` 是实际取到的路径（可能带 en/ 前缀），供图片/图内相对路径解析。
 */
export async function getHelpDocLocalized(name: string, locale: string): Promise<HelpDocItem & { fallback: boolean }> {
  if (/^en/i.test(locale || '') && !name.startsWith('en/')) {
    try {
      const en = await request<HelpDocItem>(`/api/help/doc?name=${encodeURIComponent(`en/${name}`)}`);
      return { ...en, fallback: false };
    } catch {
      const zh = await getHelpDoc(name);
      return { ...zh, fallback: true };
    }
  }
  const d = await getHelpDoc(name);
  return { ...d, fallback: false };
}

/** 帮助文档反馈（expand-help-docs-coverage-ux 3.5）：verdict ∈ {useful, useless}，comment 可选 ≤500 字符 */
export async function postHelpFeedback(payload: {
  doc: string;
  verdict: 'useful' | 'useless';
  comment?: string;
}): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>('/api/help/feedback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

// ── 项目级自由会话（dashboard-live-session） ───────────────────────────────

// 会话事件是 claude CLI stream-json 原始事件（与 RunEvent 同构），扩展
// 会话侧字段（uuid 去重键 / session_id 归属）。
// 继承 RunEvent 使 runEventsToChatMessages(events) 可直接接收 SessionEvent[]。
export interface SessionEvent extends RunEvent {
  uuid?: string;
  session_id?: string;
  isReplay?: boolean;
  message?: unknown;
}

export interface SessionInfo {
  id: string;
  started_at: number;
}

export interface SessionState {
  session: SessionInfo | null;
  events: SessionEvent[];
  truncated?: boolean;
  error?: string;
  // f6396e93c224：子进程 stderr 尾部行（claude 子进程排障出口，status 端点回传）
  stderr_tail?: string[];
}

export async function startSession(project: string): Promise<{ session: SessionInfo }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ session: SessionInfo }>(`/api/session/start${q}`, { method: 'POST' });
}

export async function getSession(project: string): Promise<SessionState> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<SessionState>(`/api/session${q}`);
}

export async function sendSessionMessage(project: string, text: string): Promise<{ ok: boolean }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ ok: boolean }>(`/api/session/send${q}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
}

export async function stopSession(project: string): Promise<{ ok: boolean }> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<{ ok: boolean }>(`/api/session/stop${q}`, { method: 'POST' });
}

export async function registerSessionWatch(project: string, cid: string): Promise<void> {
  const q = `?project=${encodeURIComponent(project)}&cid=${encodeURIComponent(cid)}`;
  await request(`/api/session/watch${q}`, { method: 'POST' });
}

export async function unregisterSessionWatch(project: string, cid: string): Promise<void> {
  const q = `?project=${encodeURIComponent(project)}&cid=${encodeURIComponent(cid)}`;
  await request(`/api/session/watch${q}`, { method: 'DELETE' });
}

// ── 会话补全数据源（add-session-composer 3.1） ───────────────────────────
// 两个封装均「错误吞掉返回空数组」：补全是输入辅助能力，端点失败/非 git/
// 无会话一律降级为无候选，MUST NOT 打断输入。

/** 项目文件相对路径列表（@ 提及候选；git ls-files，上限 5000）。 */
export async function fetchSessionFiles(project: string): Promise<string[]> {
  const q = `?project=${encodeURIComponent(project)}`;
  try {
    const data = await request<string[]>(`/api/session/files${q}`);
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}

export interface SessionCommands {
  slash_commands: string[];
  skills: string[];
}

/** 斜杠命令/skill 列表（/ 补全候选；取自会话 init 事件缓存）。 */
export async function fetchSessionCommands(project: string): Promise<SessionCommands> {
  const q = `?project=${encodeURIComponent(project)}`;
  try {
    const data = await request<Partial<SessionCommands>>(`/api/session/commands${q}`);
    return {
      slash_commands: Array.isArray(data?.slash_commands) ? data.slash_commands : [],
      skills: Array.isArray(data?.skills) ? data.skills : [],
    };
  } catch {
    return { slash_commands: [], skills: [] };
  }
}

// ── 全量回归（add-test-regression-tab）────────────────────────────────

/** 单个失败/错误用例（JUnit XML 的 failure/error 子元素）。kind 区分
 *  failure（断言失败）与 error（执行错误）；time 为用例耗时（秒）。 */
export interface RegressionFailure {
  name: string;
  file: string;
  line: number;
  time: number;
  kind: 'failure' | 'error';
  message: string;
}

/** 长耗时用例（time > long_test_threshold_seconds，含通过的用例）。 */
export interface RegressionLongTest {
  name: string;
  file: string;
  line: number;
  time: number;
}

/**
 * 运行中执行进度（read_progress 三级口径）：
 * - percent 非 null + estimated=false → stdout 终端标记的真实进度
 * - percent 非 null + estimated=true  → 已耗时/上次总耗时的估算进度
 * - percent null → 进度未知（前端渲染不确定动画条）
 */
export interface RegressionProgress {
  elapsed_seconds?: number | null;
  percent?: number | null;
  estimated?: boolean;
  total_estimate?: number | null;
  last_duration_seconds?: number | null;
}

/** GET /api/regression/result 快照（design D6 结构）。
 *
 * status 五态：passed（全绿）/ failed（有失败或错误）/ timeout（硬超时中止）/
 * parse_error（XML 缺失或不可解析，附 reason）/ never_run（尚未执行过）。
 * running 为读侧补充的「是否正在执行」标记（marker 新鲜度判定），
 * 供分面在跨刷新后仍能显示运行中态（task 5.6：MUST NOT 依赖前端本地计时）。
 */
export interface RegressionResult {
  status: 'passed' | 'failed' | 'timeout' | 'parse_error' | 'never_run';
  running?: boolean;
  progress?: RegressionProgress;
  cmd?: string;
  output?: string;
  started_at?: string;
  finished_at?: string;
  duration_seconds?: number;
  total?: number;
  passed?: number;
  failed?: number;
  errors?: number;
  skipped?: number;
  long_test_threshold_seconds?: number;
  failures?: RegressionFailure[];
  long_tests?: RegressionLongTest[];
  reason?: string;
  /** add-regression-issues-rerun：定向子集标记——仅子集改写实际生效时后端
   *  stamp "issues"；缺失即真全量产物（门禁/分面按全量口径采信） */
  run_scope?: string;
}

/** 读取项目最近一次全量回归快照（分面 active 门控轮询）。 */
export async function getRegressionResult(project: string): Promise<RegressionResult> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<RegressionResult>(`/api/regression/result${q}`);
}

/** 手动触发一次全量回归（POST /api/regression/run）。409/400 时抛错带后端文案 */
export function triggerRegression(project: string) {
  return request<{ ok: boolean; requested_at: string }>(
    `/api/regression/run?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
  );
}

/** add-regression-issues-rerun：手动触发定向子集回归
 *  （POST /api/regression/run-issues，只重跑快照 failures+long_tests 用例
 *  并集；无法定向时 daemon 消费端 fail-closed 回退全量）。409/400 时抛错
 *  带稳定 code（同族 triggerRegression 口径，body 空对象与同族一致）。 */
export function triggerRegressionIssues(project: string) {
  return request<{ ok: boolean; requested_at: string }>(
    `/api/regression/run-issues?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
  );
}

/** add-regression-auto-fix：手动「自动修复回归问题」触发判定结果
 *  （GET /api/regression/fix-result 透传 .fenix/regression_fix_request_result.json）
 *
 * wire 契约：结果文件缺失/损坏时后端返回 ``{"status": "none"}`` 缺省态
 * （MUST NOT 404 报错）。前端以 ``request_created`` 真值且与本次触发返回的
 * ``requested_at`` 一致回链判定是否本次结果，陈旧残留不当作本次反馈。
 */
export interface RegressionFixRunResult {
  status?: string;
  request_created?: string | null;
  triggered?: boolean;
  reason?: string;
  message?: string;
  finished_at?: string | null;
}

/** add-regression-auto-fix：手动触发回归问题自动修复
 *  （写文件信号，daemon 消费）。受理返回 200 {ok, requested_at}；
 *  400（regression_never_run / regression_no_issues，ApiError.code 承载稳定
 *  错误码）/ 409（并发/残留未消费信号）抛错带后端文案。 */
export function fixRegression(project: string) {
  return request<{ ok: boolean; requested_at: string }>(
    `/api/regression/fix?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
  );
}

/** add-regression-auto-fix：读取回归修复触发判定结果（无副作用，缺失返回缺省态）
 *
 * timeoutMs：轮询方（RegressionTab handleFix）传入剩余预算，避免缺省 30s
 * 统一超时令挂起请求把单轮迭代膨胀到 30s+，总等待远超轮询声明的 30s 上限
 * （code-review item 082b4f2fb7bc）。缺省不传时行为不变（REQUEST_TIMEOUT_MS）。 */
export async function getRegressionFixResult(
  project: string,
  timeoutMs?: number,
): Promise<RegressionFixRunResult> {
  return request<RegressionFixRunResult>(
    `/api/regression/fix-result?project=${encodeURIComponent(project)}`,
    undefined,
    timeoutMs === undefined ? undefined : { timeoutMs },
  );
}

/** 手动触发判定结果回链判读统一入口（code-review / code-fix / regression-fix
 * 三端点共用）。
 *
 * 三个「手动触发 → 轮询受理判定结果」封装（getCodeReviewRunResult /
 * getCodeFixRunResult / getRegressionFixResult）的缺省态（结果文件缺失/损坏）
 * wire 契约与回链键名：
 *   - CodeReviewRunResult：缺省态为**全 null 字段对象**（requested_at/status/
 *     reason/message/finished_at 均 null，运行时真值 null 而非缺席），回链键
 *     ``requested_at``；
 *   - CodeFixRunResult：缺省态同为**全 null 字段对象**（与 code-review 统一，
 *     item 351a32cc7049），回链键 ``request_created``；
 *   - RegressionFixRunResult：缺省态为 ``{"status": "none"}``（MUST NOT 404），
 *     回链键 ``request_created``。
 * 三种缺省态在回链判读上运行时行为一致：回链键真值缺失/为 null，必然不匹配
 * 本次触发返回的 ``requested_at``。本函数收敛「是否本次触发结果」判读，新
 * 消费者直接调用，勿再自行区分键名与缺省形态。
 */
export function isTriggerResultForRequest(
  snap: CodeReviewRunResult | CodeFixRunResult | RegressionFixRunResult,
  wantedAt: string,
): boolean {
  // 键名二择：code-review 用 requested_at，code-fix/regression-fix 用
  // request_created（缺省态下该键为 null/缺席，恒不匹配本次触发时间）。
  // 两键均为可选字段，`in` 收窄的后置分支仍保留可选字段成员，故直接按
  // 可选键逐次取值（先 requested_at 后 request_created），不依赖收窄。
  const triggerAt: string | null | undefined =
    (snap as { requested_at?: string | null }).requested_at ??
    (snap as { request_created?: string | null }).request_created;
  return !!triggerAt && triggerAt === wantedAt;
}

/** 有效 regression 段的解析字段（GET /api/regression/config）。 */
export interface RegressionSpecView {
  /** 执行命令：str（shell）或 list（argv）；cwd 为项目根 */
  cmd: string | string[];
  /** 命令产出的 JUnit XML 路径（相对项目根） */
  output: string;
  timeout_seconds: number;
  format: string;
  long_test_threshold_seconds: number;
}

/** verify.yaml regression 段配置状态（权威判定走后端 load_verify_contract）。 */
export interface RegressionConfigStatus {
  project: string;
  /** .fenix/verify.yaml 文件是否存在 */
  exists: boolean;
  /** 契约文件存在且可解析（load_verify_contract 非 None） */
  contract_valid: boolean;
  /** 有效 regression 段字段；无段 / 整段无效 → null */
  regression: RegressionSpecView | null;
  /** 同步 AI 生成是否在途（后端单飞锁 locked()）。质量页签组件条件渲染
   *  （切页签即卸载、本地 loading state 丢失），重挂载重拉本端点据此恢复
   *  按钮 loading 态并防重复触发。 */
  autodraft_in_flight: boolean;
}

/** 读取项目 verify.yaml 的 regression 段配置状态（设置页「质量」页签）。 */
export async function getRegressionConfig(project: string): Promise<RegressionConfigStatus> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<RegressionConfigStatus>(`/api/regression/config${q}`);
}

/** regression 段 AI 同步生成的 per-call 超时（毫秒）。后端在 HTTP 线程内同步
 *  跑 headless claude 起草 + 自证（自证会按 cmd 真跑一次全量回归），预算与
 *  余量推导单点在 SERVER_BUDGET_SECONDS 对照表——参照 OCR_INSTALL_TIMEOUT_MS
 *  先例，让用户等到服务端真实结论而非 30s 假失败。 */
export const REGRESSION_AUTODRAFT_TIMEOUT_MS = serverBudgetTimeoutMs(
  '/api/regression/autodraft',
);

/** 同步 AI 生成 regression 段（POST /api/regression/autodraft）。
 *  success = 已落位 verify.yaml；skipped = 段已配置，无需生成；
 *  no_test_system = 项目无可用测试体系，未臆造命令。
 *  执行失败（超时/CLI 失败/自证未落位）= HTTP 200 + {ok: false, error}
 *  （describe 同款错误契约，细节走服务端日志）。 */
export async function autodraftRegression(
  project: string,
): Promise<
  | { ok: true; project: string; status: 'success' | 'skipped' | 'no_test_system'; message: string }
  | { ok: false; error: string }
> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<
    | { ok: true; project: string; status: 'success' | 'skipped' | 'no_test_system'; message: string }
    | { ok: false; error: string }
  >(
    `/api/regression/autodraft${q}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
    { timeoutMs: REGRESSION_AUTODRAFT_TIMEOUT_MS },
  );
}

// ── add-project-architecture-tab：项目架构图（floorplan 按需生成）────

/** 项目架构图生成状态（GET /api/architecture/status，后端四态机）。
 *  component_count 语义为 floorplan architecture.json 顶层子系统节点数。 */
export interface ArchitectureStatus {
  project?: string;
  state: 'none' | 'generating' | 'ready' | 'failed';
  started_at?: string | null;
  generated_at?: string | null;
  error?: string | null;
  duration_ms?: number | null;
  component_count?: number | null;
}

/** 读取项目架构图生成状态（分面 active 门控；generating 期间 3s 轮询）。 */
export async function getArchitectureStatus(
  project: string,
): Promise<ArchitectureStatus> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<ArchitectureStatus>(`/api/architecture/status${q}`);
}

/** 手动触发架构图生成（POST /api/architecture/refresh）。仅受理——生成在
 *  后台线程进行；同项目在飞时后端回 409（ApiError.status 承载，前端按
 *  状态码分支，不做中文消息子串匹配）。 */
export function refreshArchitecture(project: string) {
  return request<{ ok: boolean; state: string }>(
    `/api/architecture/refresh?project=${encodeURIComponent(project)}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
  );
}

/** 架构图产物下发端点 URL（iframe sandbox 加载；未生成时端点回 404
 *  结构化错误，前端仅在 state==='ready' 时渲染 iframe）。产物为 floorplan
 *  导出的自包含单文件 HTML（--export，无外部请求），iframe 直接整页渲染。
 *  下发 URL 经 embedMount 单点前缀化（add-dashboard-embed-mode 1.2）：该
 *  地址不经 fetch 也不属 STREAM_URL，是 iframe src 的第三处旁路，前缀化
 *  范围须覆盖。 */
export function architectureDiagramUrl(project: string): string {
  return withApiBase(`/api/architecture/diagram?project=${encodeURIComponent(project)}`);
}

// ── add-knowledge-atlas：项目知识真相源（只读视图）──────────────────

/** 域清单条目（GET /api/knowledge/index 的 domains[]）。 */
export interface KnowledgeDomain {
  name: string;
  /** 域内能力页文件名清单（不含 _domain.md）。 */
  pages: string[];
  nav_exists: boolean;
}

/** ADR 清单条目（index 响应的 adrs[]，后端解析文件头）。 */
export interface KnowledgeAdrEntry {
  file: string;
  title: string | null;
  status: string;
  superseded_by: string | null;
}

/** 候选区（spec/knowledge/_inbox/）积压画像：count=滞留候选条数，
 *  oldest_stay_days=最老条目滞留整天数（mtime 起算；空区恒 0）。 */
export interface KnowledgeInboxBacklog {
  count: number;
  oldest_stay_days: number;
}

/** 项目知识总目录（GET /api/knowledge/index；未初始化 initialized=false）。 */
export interface KnowledgeIndexData {
  project?: string;
  initialized: boolean;
  index_md: string | null;
  domains: KnowledgeDomain[];
  adrs: KnowledgeAdrEntry[];
  /** 页路径剥 .md → 首 H1 标题（面包屑中文名数据源）；无 H1/读取失败为
   *  null。仅域与能力页（domains/<域>、domains/<域>/<页>）；ADR 标题经
   *  adrs[].title 另取。 */
  titles: Record<string, string | null>;
  /** 候选区积压画像（add-knowledge-inbox-pipeline 6.2）；画像失败为 null
   *  （降级，不阻断总目录下发）。 */
  inbox_backlog: KnowledgeInboxBacklog | null;
}

/** 读取项目知识总目录（分面 active 门控；未初始化为占位结构，非错误）。 */
export async function getKnowledgeIndex(project: string): Promise<KnowledgeIndexData> {
  const q = `?project=${encodeURIComponent(project)}`;
  return request<KnowledgeIndexData>(`/api/knowledge/index${q}`);
}

/** 读取真相源单文件（GET /api/knowledge/file；path 白名单 domains/ 与 adr/
 *  前缀，越界与 .. 后端恒 400）。 */
export async function getKnowledgeFile(
  project: string,
  path: string,
): Promise<{ project?: string; path: string; content: string }> {
  const q = `?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`;
  return request<{ project?: string; path: string; content: string }>(
    `/api/knowledge/file${q}`,
  );
}

// ── add-project-home-tab：项目首页页签（项目文件浏览三通道）─────────

/** 单条目最近提交（短 hash / subject / ISO 时间；目录条目取其下最近提交）。 */
export interface ProjectFileCommit {
  hash: string;
  message: string;
  time: string;
}

/** 整仓最近一次提交（仅根目录查询附带；空仓为 null）。 */
export interface ProjectLatestCommit {
  author: string;
  hash: string;
  time: string;
}

/** 目录列表条目（dir=true 为目录，目录先行由后端排序保证）。 */
export interface ProjectFileEntry {
  name: string;
  dir: boolean;
  /** 文件实际字节数（os.stat）；目录与读取失败为 null（目录不做递归汇总）。 */
  bytes: number | null;
  /** 纯 git 忽略项条目（2026-11-11）：全忽略目录/忽略文件为 true，前端灰色呈现。 */
  hidden?: boolean;
  last_commit: ProjectFileCommit | null;
}

/** GET /api/project-files/list 响应：git 可见文件集合上构建的目录列表。
 *  非 git 项目 non_git=true 且 entries 空；超出上限时后端附
 *  truncated_count。latest/readme 仅根目录查询非 null。 */
export interface ProjectFilesListData {
  branch: string | null;
  latest: ProjectLatestCommit | null;
  entries: ProjectFileEntry[];
  readme: string | null;
  non_git: boolean;
  truncated_count?: number;
}

/** GET /api/project-files/content 响应：文本至 256 KiB 截断；binary=true
 *  时 content 为 null（前 8 KiB 含 NUL 判定）。bytes 恒为文件实值字节数。 */
export interface ProjectFileContentData {
  content: string | null;
  lines: number;
  bytes: number;
  truncated: boolean;
  binary: boolean;
}

/** 目录列表（项目首页页签；path 缺省为仓库根）。 */
export async function fetchProjectFileList(
  project: string,
  path = "",
): Promise<ProjectFilesListData> {
  const q = `?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`;
  return request<ProjectFilesListData>(`/api/project-files/list${q}`);
}

/** 文件内容（gitignored 文件按磁盘实况照常服务；越界 400 / 非文件 404
 *  由 request 抛 ApiError）。 */
export async function fetchProjectFileContent(
  project: string,
  path: string,
): Promise<ProjectFileContentData> {
  const q = `?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`;
  return request<ProjectFileContentData>(`/api/project-files/content${q}`);
}

/** 文件下载直链（Content-Disposition attachment；经 embedMount 单点前缀
 *  化——该地址不经 fetch，浏览器直接导航下载，同 architectureDiagramUrl
 *  旁路先例）。 */
export function fetchProjectFileDownloadUrl(project: string, path: string): string {
  const q = `?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`;
  return withApiBase(`/api/project-files/download${q}`);
}

/** 文件图片内联直链（project-home-tab 增强：raw 通道仅服务图片扩展白
 *  名单，Content-Type 按扩展名精确下发供 <img> 直显；同 download 走
 *  withApiBase 前缀化单点——地址不经 fetch，浏览器直接导航加载）。 */
export function fetchProjectFileRawUrl(project: string, path: string): string {
  const q = `?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`;
  return withApiBase(`/api/project-files/raw${q}`);
}

// ── self-update（add-auto-update 3.2）────────────────────────────────

/** 单目标（框架 / dsh-plugins）更新状态（status.json 段形状）。 */
export interface UpdateTargetStatus {
  form: string;
  local_version: string | null;
  remote_version: string | null;
  remote_tag?: string | null;
  tarball_url?: string | null;
  zip_url?: string | null;
  update_available: boolean;
  reason?: string;
  profiles?: Record<
    string,
    { plugin_root: string | null; version: string | null; form: string }
  >;
  /** desktop profile 检出清单（design D6：编排不自动改写，需按文档手动） */
  desktop_profiles?: string[];
}

/** 应用编排状态段（apply 段；phase 与后端 APPLY_PHASE_* 词表一致）。 */
export interface UpdateApplyState {
  phase: 'idle' | 'queued' | 'running' | 'success' | 'failed';
  trigger?: string;
  stages?: { stage: string; ok: boolean; detail: string; ts: string }[];
  started_at?: string;
  finished_at?: string;
  version?: string;
  old_dir?: string;
  error?: string;
  failed_stage?: string;
  rollback?: boolean;
  rollback_restored?: boolean;
  plugins?: {
    status: string;
    detail?: string;
    version?: string;
    desktop_rebind?: { status: string; detail?: string; version?: string } | null;
  };
  plugins_error?: string;
  framework?: string;
}

/** 下载进度（GET /api/update/status 的 progress；仅 apply 进行中非空）。 */
export interface UpdateDownloadProgress {
  asset: string;
  stage?: 'download' | 'verify';
  downloaded?: number | null;
  total?: number | null;
  percent?: number | null;
  attempt?: number;
  updated_at?: string;
}

/** 框架级更新状态（GET /api/update/status；checked=false 为 never-checked）。 */
export interface UpdateStatusData {
  checked: boolean;
  framework?: UpdateTargetStatus | null;
  plugins?: UpdateTargetStatus | null;
  last_check_at?: string | null;
  last_success_at?: string | null;
  last_error?: string | null;
  failure_count?: number;
  next_check_after?: string | null;
  /** 自动检查开关实际配置（update.enabled；与 /api/update/mirror 的 enabled
   *  同源——mirror 读侧失败时「自动检查」行据此兜底判定禁用态） */
  enabled?: boolean;
  apply?: UpdateApplyState | null;
  /** running 且最后活动超龄（编排进程疑似被硬杀未收尾）——UI 提示可重触发 */
  apply_stale?: boolean;
  progress?: UpdateDownloadProgress | null;
}

/** 更新状态只读端点（运维页更新卡轮询数据源）。 */
export async function getUpdateStatus(): Promise<UpdateStatusData> {
  return request<UpdateStatusData>('/api/update/status');
}

/** 同步单次检查（业务失败 200 + ok=false，不抛 HTTP 错误）。 */
export function checkUpdate(): Promise<{
  ok: boolean;
  error?: string;
  status: UpdateStatusData;
}> {
  return request('/api/update/check', { method: 'POST' });
}

/** 一键更新受理（并发冲突 409 + code=update-locked，经 ApiError 抛出）。 */
export function applyUpdate(): Promise<{
  ok: boolean;
  pid?: number;
  message?: string;
}> {
  return request('/api/update/apply', { method: 'POST' });
}

export interface UpdateMirrorPreset {
  id: string;
  url: string;
}

export interface UpdateMirrorData {
  /** 当前生效的 update.mirror 配置值；空串 = GitHub 官方直连。 */
  mirror: string;
  presets: UpdateMirrorPreset[];
  /** 自动检查开关（update.enabled；键缺失引擎缺省 true）。 */
  enabled: boolean;
  /** 更新出口代理（update.proxy）；空串 = 未配置。 */
  proxy: string;
}

/** 下载源读侧（GET /api/update/mirror；配置损坏服务端回缺省，不抛错）。 */
export function getUpdateMirror(): Promise<UpdateMirrorData> {
  return request<UpdateMirrorData>('/api/update/mirror');
}

/** 保存/清除更新出口代理（写用户级 config.yaml 的 update.proxy，对下一次
 *  检查与更新生效；非法格式 400 + code=invalid-proxy，经 ApiError 抛出；
 *  空串 = 清除代理）。 */
export function setUpdateProxy(proxy: string): Promise<{
  ok: boolean;
  proxy: string;
}> {
  return request<{ ok: boolean; proxy: string }>('/api/update/proxy', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy }),
  });
}

/** 更新出口代理连通性检查（探测失败是业务结果：200 + ok/latency_ms/error，
 *  不抛 HTTP 错误；非法格式 400 + code=invalid-proxy，经 ApiError 抛出）。
 *  服务端不读不写配置——与保存解耦（design D4）。 */
export function checkUpdateProxy(proxy: string): Promise<{
  ok: boolean;
  latency_ms?: number | null;
  error?: string | null;
}> {
  return request<{
    ok: boolean;
    latency_ms?: number | null;
    error?: string | null;
  }>('/api/update/proxy-check', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ proxy }),
  });
}

/** 切换下载源（写用户级 config.yaml 的 update.mirror，对下一次更新生效；
 *  非法值 400 + code=invalid-mirror，经 ApiError 抛出）。 */
export function setUpdateMirror(mirror: string): Promise<{
  ok: boolean;
  mirror: string;
}> {
  return request<{ ok: boolean; mirror: string }>('/api/update/mirror', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mirror }),
  });
}

/** 切换自动检查开关（写用户级 config.yaml 的 update.enabled，保存即生效；
 *  非布尔 400 + code=invalid-enabled，经 ApiError 抛出）。 */
export function setUpdateAutoCheck(enabled: boolean): Promise<{
  ok: boolean;
  enabled: boolean;
}> {
  return request<{ ok: boolean; enabled: boolean }>('/api/update/auto-check', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
}

/** desktop profile 显式挂接新版插件根（§12.4 手动半步一键化；
 *  无 desktop profile → 404 code=no-desktop-profile，经 ApiError 抛出）。 */
export function rebindDesktopPlugins(): Promise<{
  ok: boolean;
  status: string;
  version?: string;
  detail?: string;
}> {
  return request<{
    ok: boolean;
    status: string;
    version?: string;
    detail?: string;
  }>('/api/update/desktop-rebind', { method: 'POST' });
}

/** 清理「更新完成」卡（把 status 的 apply success 段落回 idle——清卡即
 *  持久，重开页面不再回显；进行中/失败段拒清，幂等）。 */
export function dismissUpdateDone(): Promise<{
  ok: boolean;
  dismissed: boolean;
}> {
  return request<{ ok: boolean; dismissed: boolean }>('/api/update/dismiss', {
    method: 'POST',
  });
}

// ── 集成验证（add-integration-verify 3.1：rounds/trigger/stop 三端点）──
// 轮次记录字段为后端 merged_round_view 透传（.fenix/iv/<spec>/<n>.json 台账
// + 实时判词流合并）；trigger/stop 为文件信号受理（daemon 车道消费执行）。

export interface IvScenarioVerdict {
  scenario?: number;
  name?: string;
  status: 'pass' | 'fail' | 'skip' | string;
  note?: string;
  ts?: string;
}

export interface IvRound {
  spec: string;
  round: number;
  trigger: string;
  /** add-iv-workstation-flavors：本轮工位形态（旧台账缺字段按 windows） */
  flavor?: string;
  status: 'queued' | 'running' | 'passed' | 'failed' | 'stopped' | string;
  phase?: string;
  endpoint: string;
  expected_endpoint?: string;
  endpoint_mapped?: boolean;
  gate?: boolean;
  scenarios?: Array<{ id?: string; name?: string }>;
  scenario_source?: string;
  started_at?: string;
  finished_at?: string | null;
  duration_seconds?: number | null;
  progress?: { done: number; total: number };
  verdicts?: IvScenarioVerdict[];
  summary?: string;
  failure_kind?: 'infra' | 'scenario' | 'agent' | null;
  reason?: string;
  operator?: string | null;
  /** 轮次会话的 run 记录 id（iv-<spec>-<round>）：agent 过程经运行记录控件
   *  ClaudeOutputPane 读取（与其 SSE 增量订阅同一套读路径） */
  run_id?: string;
  /** run 记录的 harness（品牌投影；轮次会话恒为 claude） */
  run_harness?: string;
}

export interface IvRoundsResponse {
  installed: boolean;
  rounds: IvRound[];
}

// 集成验证轮次状态 → Tag 色/文案键单源（code-review item 17e758ef4c9c：原
// SpecTimeline.tsx IV_ROUND_STATUS_META 与 IntegrationVerifyModal.tsx
// ROUND_STATUS_META 逐字重复双写，收敛于此共同消费）。键域锁死后端 IvRound
// status 枚举（终端四态 + 排队瞬态）；文案键由消费方渲染期经 useIntl 解析，
// 未知值走中性 default 兜底不报错（兜底渲染两消费面各自既有形态不变）。
export const IV_ROUND_STATUS_META: Record<string, { color: string; key: string }> =
  Object.setPrototypeOf(
    {
      queued: { color: 'default', key: 'projects.iv.round.status.queued' },
      running: { color: 'processing', key: 'projects.iv.round.status.running' },
      passed: { color: 'success', key: 'projects.iv.round.status.passed' },
      failed: { color: 'error', key: 'projects.iv.round.status.failed' },
      stopped: { color: 'warning', key: 'projects.iv.round.status.stopped' },
    },
    null,
  );
// null 原型（code-review item a1fa1d79cbb6）：现两消费方（SpecTimeline.tsx /
// IntegrationVerifyModal.tsx，不在本文件内）均有 hasOwnProperty 守卫，但新增
// 裸读消费点若命中 'constructor'/'toString' 等继承键名会取到 Object 原型函数。
// 断原型链使继承键名恒得 undefined；自有键取值与消费方守卫均不受影响。
// 口径同 EVOLUTION_STATUS_LABELS / HOOK_ACTION_LABELS。

export async function getIntegrationVerifyRounds(
  project: string,
  spec: string,
): Promise<IvRoundsResponse> {
  return request<IvRoundsResponse>(
    `/api/integration-verify/specs/${encodeURIComponent(spec)}/rounds?project=${encodeURIComponent(project)}`,
  );
}

export interface IvTriggerResponse {
  ok: boolean;
  requested?: boolean;
  installed?: boolean;
  reason?: string;
  message?: string;
  /** add-iv-workstation-flavors：请求形态未就绪（200 + ok:false，不写信号） */
  flavor_unavailable?: boolean;
  flavor?: string;
}

/** done SPEC 追加一轮集成验证（写文件信号 daemon 消费）。工位未安装时
 *  后端恒 200 + {ok:false, installed:false}（调用方按 reason 提示，无 5xx）。
 *  形态未就绪时 200 + {ok:false, flavor_unavailable:true, flavor}。
 *  ``flavor`` 仅在多形态确认层选择后携带（单形态请求逐字节不变）。 */
export function triggerIntegrationVerify(
  project: string,
  spec: string,
  flavor?: string,
): Promise<IvTriggerResponse> {
  const flavorQuery = flavor ? `&flavor=${encodeURIComponent(flavor)}` : '';
  return request<IvTriggerResponse>(
    `/api/integration-verify/specs/${encodeURIComponent(spec)}/trigger?project=${encodeURIComponent(project)}${flavorQuery}`,
    { method: 'POST' },
  );
}

export interface IvStopResponse {
  ok: boolean;
  requested?: boolean;
  reason?: string;
  message?: string;
}

/** 终止活跃轮（写文件信号 daemon 消费：中断 agent 会话 + 销毁容器）。 */
export function stopIntegrationVerifyRound(
  project: string,
  spec: string,
  round: number,
): Promise<IvStopResponse> {
  return request<IvStopResponse>(
    `/api/integration-verify/specs/${encodeURIComponent(spec)}/rounds/${round}/stop?project=${encodeURIComponent(project)}`,
    { method: 'POST' },
  );
}
