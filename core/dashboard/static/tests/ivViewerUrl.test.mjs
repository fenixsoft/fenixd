// 集成验证 noVNC 实况地址单点测试（嵌入形态感知，2026-12-11）。
// 形态沿用 embedMount.test.mjs 先例：node 原生 type-stripping 直载 .ts 源码 +
// 测试注入口切换嵌入形态（注入须先于 ivViewerUrl 调用——embedMount 模块级惰性
// 缓存按首次访问钉住，_setEmbedSearchParamsForTest 会清缓存）。
//
// 背景：dashboard 经 dsh 的 fenix-dashboard-bridge 以 `/fenix-dashboard/` 前缀
// 同源反代嵌入；普通 API 请求经 withApiBase 前缀化，而 VNC 地址曾写死根相对
// 路径——嵌入视图里落到 dsh 根路径（bridge 前缀外 404 "not found"，iframe 黑屏）。
// 且 dsh WebServer 只把 WebSocket 升级交给精确路径路由：嵌入态须让 noVNC 连到
// 固定升级路由 `/api/playgroup/viewer/websockify?endpoint=<端点>`（bridge 注册并
// 改写回 dashboard 动态路径）。独立形态零变化（相对 websockify）。
//
// 运行：cd core/dashboard/static && node --test tests/ivViewerUrl.test.mjs
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { _setEmbedSearchParamsForTest } from '../src/utils/embedMount.ts';
import { ivViewerUrl, ivLogsUrl, IV_VIEWER_WEBSOCKET_PATH } from '../src/pages/projects/components/ivViewerUrl.ts';

beforeEach(() => _setEmbedSearchParamsForTest(null));

// ═════ 纯观察：一律 view_only=1（2026-12-14 用户指令「vnc 窗口修改为是纯观察的，
// 现在是一个可操控环境」）═════
//
// noVNC 以查询串 view_only 初始化只读（真机实证：带参时设置面板「View Only」
// 勾选、不带时不勾选）；工位由 agent 经 playgroup CLI 操作，观察者的键鼠不得
// 进入被测桌面。地址经单点拼装 → 时间轴内嵌帧与「弹出实况窗口」同时生效。

test('独立形态：页面地址带 view_only=1（纯观察），noVNC 用相对 websockify', () => {
  assert.equal(ivViewerUrl('iv-demo-1'), '/api/playgroup/viewer/iv-demo-1/?view_only=1');
  assert.equal(ivViewerUrl('iv-evo-code-fix-wave-precommit-gate-35'), '/api/playgroup/viewer/iv-evo-code-fix-wave-precommit-gate-35/?view_only=1');
  assert.equal(ivViewerUrl('iv-a.b_c'), '/api/playgroup/viewer/iv-a.b_c/?view_only=1');
});

// ═════ JSONL 日志回放页地址（ivLogsUrl，code-review item 409f5cdc4635）═════

test('ivLogsUrl 独立形态：与既有契约逐字节一致（根相对 logs 路径）', () => {
  assert.equal(ivLogsUrl('iv-demo-1'), '/api/playgroup/logs/iv-demo-1');
  assert.equal(ivLogsUrl('iv-a.b_c'), '/api/playgroup/logs/iv-a.b_c');
});

test('ivLogsUrl 嵌入形态：页面地址经 apiBase 前缀化（纯 HTTP 文档，无 path 参数）', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=%2Ffenix-dashboard');
  assert.equal(ivLogsUrl('iv-demo-1'), '/fenix-dashboard/api/playgroup/logs/iv-demo-1');
});

// ═════ 嵌入形态：前缀化 + 固定升级路由 ═════

test('嵌入形态：页面地址经 apiBase 前缀化；path 参数指向同前缀的固定 WebSocket 升级路由并带端点名', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=%2Ffenix-dashboard');
  const url = new URL(ivViewerUrl('iv-demo-1'), 'http://home.example.com:3080');
  assert.equal(url.pathname, '/fenix-dashboard/api/playgroup/viewer/iv-demo-1/');
  assert.deepEqual([...url.searchParams.keys()], ['path', 'view_only']);
  assert.equal(url.searchParams.get('view_only'), '1');
  assert.equal(
    url.searchParams.get('path'),
    '/fenix-dashboard/api/playgroup/viewer/websockify?endpoint=iv-demo-1',
  );
  // noVNC 以 new URL(path, location.href) 解析 → 落在 dsh 同源的固定升级路由
  const wsUrl = new URL(url.searchParams.get('path'), url.href);
  assert.equal(wsUrl.origin, 'http://home.example.com:3080');
  assert.equal(wsUrl.pathname, `/fenix-dashboard${IV_VIEWER_WEBSOCKET_PATH}`);
  assert.equal(wsUrl.searchParams.get('endpoint'), 'iv-demo-1');
});

test('嵌入形态但宿主未注入 apiBase：不加前缀，path 指向根相对固定升级路由', () => {
  _setEmbedSearchParamsForTest('?embed=1');
  assert.equal(
    ivViewerUrl('iv-demo-1'),
    '/api/playgroup/viewer/iv-demo-1/?path=%2Fapi%2Fplaygroup%2Fviewer%2Fwebsockify%3Fendpoint%3Div-demo-1&view_only=1',
  );
});

test('端点名特殊字符经 encodeURIComponent，页面查询串只含 path 与 view_only', () => {
  _setEmbedSearchParamsForTest('?embed=1&apiBase=%2Ffenix-dashboard');
  const url = new URL(ivViewerUrl('iv-a b&c'), 'http://h');
  // 页面路径里的端点名已转义（空格与 & 不穿透查询串）
  assert.equal(url.pathname, '/fenix-dashboard/api/playgroup/viewer/iv-a%20b%26c/');
  assert.deepEqual([...url.searchParams.keys()], ['path', 'view_only']);
  assert.equal(
    url.searchParams.get('path'),
    '/fenix-dashboard/api/playgroup/viewer/websockify?endpoint=iv-a%20b%26c',
  );
});

// ═════ 源码契约：地址只经单点拼装 ═════

test('源码契约：时间轴内嵌面板与弹窗不再写死 viewer 地址，统一经 ivViewerUrl', async () => {
  const inline = await readFile(
    new URL('../src/pages/projects/components/IntegrationVerifyInline.tsx', import.meta.url),
    'utf8',
  );
  assert.doesNotMatch(inline, /\/api\/playgroup\/viewer\//);
  assert.match(inline, /ivViewerUrl\(/);
  // 弹窗三处地址同收敛单源（code-review item 409f5cdc4635，测试标题已声明的
  // 「弹窗」至此补齐）：viewer 页面经 ivViewerUrl、logs 回放页经 ivLogsUrl，
  // 不再手拼根相对路径（嵌入形态落反代前缀外 404 的同款缺陷）。
  const modal = await readFile(
    new URL('../src/pages/projects/components/IntegrationVerifyModal.tsx', import.meta.url),
    'utf8',
  );
  assert.doesNotMatch(modal, /\/api\/playgroup\/viewer\//);
  assert.doesNotMatch(modal, /\/api\/playgroup\/logs\//);
  assert.match(modal, /ivViewerUrl\(/);
  assert.match(modal, /ivLogsUrl\(/);
});
