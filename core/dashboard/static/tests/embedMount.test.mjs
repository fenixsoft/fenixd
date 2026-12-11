// 嵌入挂载启动参数单点测试（add-dashboard-embed-mode 3.1/3.2/3.3）。
// 形态沿用 etagCache.test.mjs 先例：node 原生 type-stripping 直载 .ts 源码 +
// mock globalThis.fetch。前缀化场景以「先注入（globalThis.location / 测试注入口）
// 后动态 import」覆盖 import 期求值的 STREAM_URL（模块缓存经 query specifier
// 绕开，得到全新模块实例）。
// 运行：cd core/dashboard/static && node --test tests/embedMount.test.mjs
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import {
  withApiBase,
  isEmbedMode,
  embedThemeParam,
  embedLocaleParam,
  _setEmbedSearchParamsForTest,
} from '../src/utils/embedMount.ts';
import {
  getOverview,
  getAlerts,
  clearAllAlerts,
  architectureDiagramUrl,
  _clearEtagCache,
  STREAM_URL as STREAM_URL_DEFAULT,
} from '../src/services/dashboard.ts';

// ── fetch mock：记录每次调用 URL，按脚本队列回放响应（etagCache.test.mjs 同款）──

let calls = [];
let responses = [];

function mockFetch(url) {
  calls.push({ url });
  const spec = responses.length > 1 ? responses.shift() : responses[0];
  if (!spec) throw new Error('mock fetch: 响应队列已空');
  if (spec.fail) return Promise.reject(spec.fail);
  return Promise.resolve({
    ok: spec.status >= 200 && spec.status < 300,
    status: spec.status,
    headers: { get: () => null },
    text: async () => spec.body ?? '',
  });
}

beforeEach(() => {
  calls = [];
  responses = [{ status: 200, body: '{"ok":true}' }];
  globalThis.fetch = mockFetch;
  _clearEtagCache();
  _setEmbedSearchParamsForTest(null);
});

// ════ 3.1 参数解析与拼接 ════

test('withApiBase：apiBase 缺省恒等返回（逐字节不变）', () => {
  _setEmbedSearchParamsForTest(null); // 无 location（node 缺省）= 无参数启动
  assert.equal(withApiBase('/api/overview'), '/api/overview');
  assert.equal(withApiBase('/api/stream'), '/api/stream');
  assert.equal(withApiBase('api/rel'), 'api/rel');
  assert.equal(withApiBase(''), '');
});

test('withApiBase：前缀拼接 + 尾部多斜杠归一', () => {
  _setEmbedSearchParamsForTest('?apiBase=/fenix-dashboard');
  assert.equal(withApiBase('/api/stream'), '/fenix-dashboard/api/stream');
  assert.equal(withApiBase('/api/architecture/diagram?p=1'), '/fenix-dashboard/api/architecture/diagram?p=1');
  // base 尾部斜杠归一：不产生双斜杠
  _setEmbedSearchParamsForTest('?apiBase=/fenix-dashboard/');
  assert.equal(withApiBase('/api/stream'), '/fenix-dashboard/api/stream');
  _setEmbedSearchParamsForTest('?apiBase=/fenix-dashboard//');
  assert.equal(withApiBase('/api/stream'), '/fenix-dashboard/api/stream');
  // 仅 '/' 的 base 归一后为空 = 恒等
  _setEmbedSearchParamsForTest('?apiBase=/');
  assert.equal(withApiBase('/api/stream'), '/api/stream');
  // path 缺头斜杠时补齐
  _setEmbedSearchParamsForTest('?apiBase=/fenix-dashboard');
  assert.equal(withApiBase('api/x'), '/fenix-dashboard/api/x');
});

test('isEmbedMode：embed=1 判定嵌入，缺省/embed=0 为独立访问', () => {
  _setEmbedSearchParamsForTest(null);
  assert.equal(isEmbedMode(), false);
  _setEmbedSearchParamsForTest('?embed=1');
  assert.equal(isEmbedMode(), true);
  _setEmbedSearchParamsForTest('?embed=0');
  assert.equal(isEmbedMode(), false);
  _setEmbedSearchParamsForTest('?embed=true'); // 仅字面 '1' 生效
  assert.equal(isEmbedMode(), false);
});

test('两参数组合互不干扰：embed 只管壳层、apiBase 只管前缀', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/fenix-dashboard');
  assert.equal(isEmbedMode(), true);
  assert.equal(withApiBase('/api/overview'), '/fenix-dashboard/api/overview');
  // 只有 apiBase：不进嵌入形态
  _setEmbedSearchParamsForTest('?apiBase=/fenix-dashboard');
  assert.equal(isEmbedMode(), false);
  assert.equal(withApiBase('/api/overview'), '/fenix-dashboard/api/overview');
  // 只有 embed：无前缀
  _setEmbedSearchParamsForTest('?embed=1');
  assert.equal(isEmbedMode(), true);
  assert.equal(withApiBase('/api/overview'), '/api/overview');
});

test('注入可复位：null 恢复读 location（node 无 location = 缺省）', () => {
  _setEmbedSearchParamsForTest('?apiBase=/p&embed=1');
  assert.equal(withApiBase('/api/x'), '/p/api/x');
  assert.equal(isEmbedMode(), true);
  _setEmbedSearchParamsForTest(null);
  assert.equal(withApiBase('/api/x'), '/api/x');
  assert.equal(isEmbedMode(), false);
});

// ════ dashboard-dark-theme 2.1：theme 第三参数 ════
//
// 宿主解析后的初始主题档：值域白名单 dark|light，缺省/非法回退 undefined=
// 未注入（主题按独立逻辑解析）。参数承载 location.search（hash 之前），与
// apiBase/embed 同等不随 hash 导航变化——hash 路由只改 location.hash，search
// 原样保留，惰性缓存首次解析后钉住，重复读取恒稳定。

test('embedThemeParam：缺省/非法值回退未注入（undefined）', () => {
  _setEmbedSearchParamsForTest(null);
  assert.equal(embedThemeParam(), undefined, '无 location = 未注入');
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/p');
  assert.equal(embedThemeParam(), undefined, '无 theme 参数 = 未注入');
  _setEmbedSearchParamsForTest('?theme=purple');
  assert.equal(embedThemeParam(), undefined, '值域白名单外 = 未注入');
  _setEmbedSearchParamsForTest('?theme=DARK');
  assert.equal(embedThemeParam(), undefined, '大小写敏感（桥接侧传具体档）');
  _setEmbedSearchParamsForTest('?theme=');
  assert.equal(embedThemeParam(), undefined);
});

test('embedThemeParam：合法值注入 dark/light', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/fenix-dashboard&theme=dark');
  assert.equal(embedThemeParam(), 'dark');
  _setEmbedSearchParamsForTest('?embed=1&theme=light');
  assert.equal(embedThemeParam(), 'light');
});

test('三参数组合互不干扰：theme 注入不影响 apiBase/embed 解析', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/fenix-dashboard&theme=dark');
  assert.equal(embedThemeParam(), 'dark');
  assert.equal(isEmbedMode(), true);
  assert.equal(withApiBase('/api/overview'), '/fenix-dashboard/api/overview');
  // 与无 theme 参数时逐字节一致（embed-mount spec「apiBase/embed 解析结果
  // 与无 theme 参数时逐字节一致」）
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/fenix-dashboard');
  assert.equal(isEmbedMode(), true);
  assert.equal(withApiBase('/api/overview'), '/fenix-dashboard/api/overview');
  assert.equal(embedThemeParam(), undefined);
});

test('惰性缓存钉住：theme 解析一次后重复读取稳定（search 不随 hash 导航变化）', () => {
  // hash 路由导航只改 location.hash（'#/projects' → '#/settings'），search
  // 原样保留——本模块一次性解析并缓存，导航后读取不重算、结果恒稳定
  _setEmbedSearchParamsForTest('?embed=1&apiBase=/p&theme=dark');
  const first = embedThemeParam();
  assert.equal(first, 'dark');
  assert.equal(embedThemeParam(), first, '重复读取取缓存值');
  assert.equal(withApiBase('/api/x'), '/p/api/x', '同缓存内 apiBase 解析一致');
});

// ════ 3.2 缺省行为逐字节回归（无参数启动 = 现状） ════

test('缺省：封装调用产出与改造前逐字节一致的根相对 URL', async () => {
  await getOverview();
  assert.equal(calls[0].url, '/api/overview');
  await getAlerts();
  assert.equal(calls[1].url, '/api/alerts');
  await clearAllAlerts(); // POST 同样无前缀
  assert.equal(calls[2].url, '/api/alerts/clear');
});

test('缺省：STREAM_URL 恒为 /api/stream', () => {
  assert.equal(STREAM_URL_DEFAULT, '/api/stream');
});

test('缺省：architectureDiagramUrl 产出根相对 iframe src（无演示参数）', () => {
  assert.equal(
    architectureDiagramUrl('demo'),
    '/api/architecture/diagram?project=demo',
  );
});

// ════ 3.3 前缀化回归（先注入后动态 import，query specifier 取全新实例） ════

test('apiBase=/fenix-dashboard：STREAM_URL 与封装调用全部带前缀', async () => {
  // 先注入（生产读取路径：globalThis.location.search），再动态 import——
  // import 期求值的 STREAM_URL 才能拿到前缀。
  globalThis.location = { search: '?embed=1&apiBase=/fenix-dashboard' };
  _setEmbedSearchParamsForTest(null); // 清空惰性缓存，强制以新 location 重新解析
  try {
    const fresh = await import('../src/services/dashboard.ts?embed-prefixed');
    assert.equal(fresh.STREAM_URL, '/fenix-dashboard/api/stream');

    responses = [{ status: 200, body: '{"ok":true}' }];
    calls = [];
    await fresh.getOverview();
    assert.equal(calls[0].url, '/fenix-dashboard/api/overview');
    calls = [];
    await fresh.getAlerts();
    assert.equal(calls[0].url, '/fenix-dashboard/api/alerts');

    // 服务层构造的下发 URL（iframe src，不经 fetch）同单点前缀化
    assert.equal(
      fresh.architectureDiagramUrl('demo'),
      '/fenix-dashboard/api/architecture/diagram?project=demo',
    );

    // 前缀下 isEmbedMode 同一解析源：embed=1 与 apiBase 组合互不干扰
    const mount = await import('../src/utils/embedMount.ts');
    assert.equal(mount.isEmbedMode(), true);
  } finally {
    _setEmbedSearchParamsForTest(null);
    delete globalThis.location;
  }
});

test('ClaudeOutputPane 引用单源：无硬编码流端点，EventSource 走 STREAM_URL', async () => {
  const paneSource = await readFile(
    new URL('../src/components/claude-msg/ClaudeOutputPane.tsx', import.meta.url),
    'utf8',
  );
  assert.ok(!paneSource.includes('/api/stream'), '不得再出现硬编码流端点字面量');
  assert.ok(paneSource.includes('new EventSource(STREAM_URL)'), 'EventSource 须经 services 单源');
});

test('SPEC 详情截图 URL 单源走 withApiBase：嵌入态 img src 不落宿主根路径', async () => {
  const detailSource = await readFile(
    new URL('../src/pages/projects/detail.tsx', import.meta.url),
    'utf8',
  );
  // screenshotUrl 产出 <img src> 直连后端截图路由（不经 fetch）：嵌入态
  // （apiBase=/fenix-dashboard/ 前缀）不经单点前缀化会以根相对形态打到宿主
  // 根路径 /screenshots/… → 宿主 404 裂图（2026-12-04 用户报告「测试截图
  // 无法显示」；help 图片 / architectureDiagramUrl / project-files raw 同先例，
  // embed-mount 域规则：全部后端下发 URL MUST 经唯一单点拼接）
  assert.match(
    detailSource,
    /const screenshotUrl = \(project: string, spec: string, file: string\) =>\s*\n\s*withApiBase\(/,
    'screenshotUrl 返回值必须经 withApiBase 前缀化单源',
  );
});

// ════ unified-page-title-bar：embed=1 壳层语义 ════
//
// embed 形态的页面标识不再有 PageContainer 页头承接（全站摘除、面包屑退役），
// 统一标题栏行壳位成为 embed 下标题/副标题/过滤项的唯一归宿。源码扫描锚定
// 判定链与归宿（运行形态由 pageTitleBar.test.mjs 的 store 直载测试与浏览器
// 冒烟覆盖）。

test('embed 壳位判定链：isEmbedMode() 是行壳位判定式首项（embed=1 → 本体渲染）', async () => {
  const barSource = await readFile(
    new URL('../src/components/PageTitleBar.tsx', import.meta.url),
    'utf8',
  );
  assert.match(
    barSource,
    /const rowSlot = isEmbedMode\(\);/,
    'embed 必须落行壳位（2026-11-06 移动端并入顶栏后判定式仅剩 embed）',
  );
  // 判定为真后本体渲染行壳位（顶栏壳位 return null 只覆盖 standalone 桌面档）
  assert.match(barSource, /if \(!rowSlot\) return null;/);
  assert.match(barSource, /data-testid="page-title-bar-row"/);
});

test('embed 行壳位承载完整标题链：标题 + 条件副标题 + 过滤项同一行内嵌', async () => {
  const barSource = await readFile(
    new URL('../src/components/PageTitleBar.tsx', import.meta.url),
    'utf8',
  );
  // 行壳位 JSX 内三内部件齐备（title 恒渲染、subtitle/filters 条件渲染）
  assert.match(barSource, /<TitleNode title=\{props\.title\} \/>/);
  assert.match(barSource, /\{props\.subtitle != null && !isMobile \? <SubtitleNode subtitle=\{props\.subtitle\} \/> : null\}/);
  assert.match(barSource, /\{props\.filters \? <FiltersNode filters=\{props\.filters\} wrap \/> : null\}/);
});

test('embed 下顶栏插槽静默退场：app.tsx 插槽接线仍在（standalone 形态共用），行壳位互斥由 store 层保证', async () => {
  const appSource = await readFile(
    new URL('../src/app.tsx', import.meta.url),
    'utf8',
  );
  // headerContentRender/actionsRender 插槽接线（embed 行壳位下 HeaderSlot/FiltersSlot
  // 因无注册 meta 渲染 null——PageTitleBar 行壳位时注册 null）
  assert.match(appSource, /headerContentRender: \(\) => <PageTitleBarHeaderSlot \/>/);
  assert.match(appSource, /actionsRender: \(\) => \[<PageTitleBarFiltersSlot key="filters" \/>\]/);
  // 面包屑旧链路不得回潮（embed 下同样由行壳位承接位置指示）
  const code = appSource.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
  assert.doesNotMatch(code, /HeaderCrumb|crumbItems|breadcrumbRender/);
});

// ── locale 参数（i18n 宿主跟随轮：宿主初始语言档白名单解析）──────────

test('locale 参数白名单解析：zh-CN/en-US 原样，缺省/白名单外为 undefined', () => {
  _setEmbedSearchParamsForTest('?embed=1&locale=zh-CN');
  assert.equal(embedLocaleParam(), 'zh-CN');
  _setEmbedSearchParamsForTest('?embed=1&locale=en-US');
  assert.equal(embedLocaleParam(), 'en-US');
  _setEmbedSearchParamsForTest('?embed=1');
  assert.equal(embedLocaleParam(), undefined, '缺省=未注入');
  _setEmbedSearchParamsForTest('?embed=1&locale=ja-JP');
  assert.equal(embedLocaleParam(), undefined, '白名单外=未注入');
  _setEmbedSearchParamsForTest('?embed=1&locale=');
  assert.equal(embedLocaleParam(), undefined, '空值=未注入');
  _setEmbedSearchParamsForTest(null);
});
