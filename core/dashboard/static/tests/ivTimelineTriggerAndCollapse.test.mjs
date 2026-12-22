// 时间轴集成验证交互单测（2026-12-11 fenix-ui-debug 批注会话 dashboard-spec-detail，
// 用户指令「不立项原地修复」）：
//   #1「发起集成验证」按钮（当时名「触发集成验证」，2026-12-14 改名）从 SPEC
//      头部移到运行时间轴右下角（点击仍生成集成验证节点）；
//   #2 已结束（通过/失败/终止）的集成验证节点默认收起「查看集成验证过程」，只有
//      进行中（排队/运行）的默认展开并直接嵌入 VNC。
// 运行：cd core/dashboard/static && node --test tests/ivTimelineTriggerAndCollapse.test.mjs
// 无 jsdom：经 esbuild 把 SpecTimeline（tsx 依赖链）打包为临时 ESM（react/
// react-dom/antd/dayjs/@ant-design/icons 保持 external），services/dashboard
// 以 onResolve 插件指向桩模块（SSR 不跑 effect，桩只为模块链完整）、
// @umijs/max 桩的 useIntl 取 zh-CN 目录——先例 specTimelineChainNodes.test.mjs。
// react-dom/server SSR 渲染断言（Collapse 非激活面板不渲染内容体、激活面板带
// ant-collapse-item-active 类）；detail.tsx 的接线以源码位置断言钉住。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const esbuild = require('esbuild');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ConfigProvider } = require('antd');

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');

// services/dashboard 桩（组件 import 链完整即可；SSR 不触发数据加载）。
const outdir = join(ROOT, 'node_modules', '.tmp-iv-timeline-test');
const stubPath = join(outdir, 'services-stub.mjs');
const stubSource = `
export class ApiError extends Error {
  constructor(message, code, status) { super(message); this.code = code; this.status = status; }
}
export const request = async () => ({});
export const STREAM_URL = '/api/stream';
export const statusMeta = (status) => ({ label: status || '未知', tone: 'muted' });
export const getSpecDoc = async () => ({ content: '', missing: true });
export const getRunTail = async () => ({ events: [], total: 0 });
export const getRunPrompt = async () => ({ run_id: '', prompt: null, recorded_at: null, project: '' });
export const registerRunWatch = () => () => {};
export const fixRegression = async () => ({ ok: true });
export const getRegressionFixResult = async () => ({ status: 'none' });
export const getRegressionResult = async () => ({ status: 'never_run' });

export const IV_ROUND_STATUS_META = {
  queued: { color: 'default', key: 'projects.iv.round.status.queued' },
  running: { color: 'processing', key: 'projects.iv.round.status.running' },
  passed: { color: 'success', key: 'projects.iv.round.status.passed' },
  failed: { color: 'error', key: 'projects.iv.round.status.failed' },
  stopped: { color: 'warning', key: 'projects.iv.round.status.stopped' },
};
`;

// @umijs/max 桩：useIntl 最小实现——从唯一中文目录 src/locales/zh-CN 取值
// + {name} 文本插值（仅测试桩，非完整 ICU）。
const umiMaxStubPath = join(outdir, 'umiMaxStub.ts');
const umiMaxStubSource = `
import zhCN from '../../src/locales/zh-CN';
const catalog = zhCN as Record<string, string>;
export function useIntl() {
  return {
    locale: 'zh-CN',
    formatMessage: (desc: { id: string }, values?: Record<string, unknown>) => {
      let text = catalog[desc.id] ?? desc.id;
      if (values) {
        for (const [k, v] of Object.entries(values)) text = text.replaceAll('{' + k + '}', String(v));
      }
      return text;
    },
  };
}
export const getIntl = useIntl;
`;

const servicesStubPlugin = {
  name: 'stub-services-dashboard',
  setup(build) {
    build.onResolve({ filter: /services[\\/]dashboard$/ }, () => ({ path: stubPath }));
  },
};

const umiMaxStubPlugin = {
  name: 'stub-umi-max',
  setup(build) {
    build.onResolve({ filter: /^@umijs[\\/]max$/ }, () => ({ path: umiMaxStubPath }));
  },
};

// 构建期生成的 css（claude-msg/index.ts 的 './tailwind.gen.css'）以空模块顶替
const generatedCssStubPlugin = {
  name: 'stub-generated-css',
  setup(build) {
    build.onResolve({ filter: /\.gen\.css$/ }, (args) => ({ path: args.path, namespace: 'css-stub' }));
    build.onLoad({ filter: /.*/, namespace: 'css-stub' }, () => ({ contents: '', loader: 'css' }));
  },
};

let bundleUrl = null;
async function loadTimeline() {
  if (!bundleUrl) {
    rmSync(outdir, { recursive: true, force: true });
    mkdirSync(outdir, { recursive: true });
    writeFileSync(stubPath, stubSource, 'utf-8');
    writeFileSync(umiMaxStubPath, umiMaxStubSource, 'utf-8');
    const outfile = join(outdir, 'timeline.mjs');
    await esbuild.build({
      entryPoints: [join(ROOT, 'src/pages/projects/components/SpecTimeline.tsx')],
      outfile,
      bundle: true,
      format: 'esm',
      banner: {
        js: "import { createRequire as __cr } from 'node:module'; const require = __cr(import.meta.url);",
      },
      jsx: 'automatic',
      platform: 'node',
      external: ['react', 'react-dom', 'antd', 'dayjs', '@ant-design/icons', 'react-markdown', 'remark-gfm'],
      alias: { '@': join(ROOT, 'src'), '@@': join(ROOT, 'src/.umi'), '@umijs/max': join(HERE, 'fixtures', 'umi-max-stub.mjs') },
      plugins: [servicesStubPlugin, generatedCssStubPlugin, umiMaxStubPlugin],
      logLevel: 'silent',
    });
    bundleUrl = pathToFileURL(outfile).href;
  }
  return import(bundleUrl);
}

async function renderTimelineHtml(items, extraProps = {}) {
  const mod = await loadTimeline();
  return renderToStaticMarkup(
    React.createElement(
      ConfigProvider,
      null,
      React.createElement(mod.default, {
        timeline: items,
        isMobile: false,
        name: 'fenix-harness',
        spec: 'spec-x',
        cancelNotices: {},
        onCancelRun: () => {},
        onViewRecord: () => {},
        onOpenVerificationReport: () => {},
        onOpenIntegrationVerify: () => {},
        ...extraProps,
      }),
    ),
  );
}

// 后端 core/dashboard/data/timeline.py 集成验证节点形态（kind="integration-verify"）
function ivNode(overrides = {}) {
  return {
    kind: 'integration-verify',
    time: '2026-12-11T08:54:10',
    round: 28,
    status: 'passed',
    endpoint: 'iv-spec-x-28',
    trigger: 'done追加',
    elapsed: 2400,
    progress: { done: 2, total: 2 },
    phase: '',
    gate: true,
    reason: '',
    ...overrides,
  };
}

// ── #2 默认展开态随轮次活跃态 ──────────────────────────────────────────

for (const status of ['passed', 'failed', 'stopped']) {
  test(`已结束轮（${status}）默认收起「查看集成验证过程」，不渲染内嵌面板内容`, async () => {
    const html = await renderTimelineHtml([ivNode({ status })]);
    assert.ok(html.includes('查看集成验证过程'), '折叠头仍在（用户可手动展开）');
    assert.ok(!html.includes('ant-collapse-item-active'), '已结束轮不得默认激活面板');
    assert.ok(!html.includes('已冻结'), '内嵌面板内容（冻结态提示）不得渲染');
    assert.ok(!html.includes('打开完整视图'), '面板内「打开完整视图」入口不得渲染');
  });
}

test('运行中轮默认展开并直接嵌入桌面实况', async () => {
  const html = await renderTimelineHtml([
    ivNode({ round: 29, status: 'running', endpoint: 'iv-spec-x-29', progress: { done: 1, total: 2 } }),
  ]);
  assert.ok(html.includes('ant-collapse-item-active'), '运行中轮默认激活面板');
  // add-iv-workstation-flavors：内嵌帧标题按 viewer_kind/flavor 取文案
  assert.ok(html.includes('桌面实况'), '内嵌桌面实况标题');
  assert.ok(html.includes('iv-spec-x-29'), '内嵌帧仍指向该端点');
  assert.ok(html.includes('/api/playgroup/viewer/iv-spec-x-29/'), '实况反代地址');
});

test('运行中的终端轮文案为终端实况且不含 VNC 专属措辞', async () => {
  const html = await renderTimelineHtml([
    ivNode({
      round: 31, status: 'running', endpoint: 'iv-spec-x-31', flavor: 'linux-ssh',
      progress: { done: 1, total: 2 },
    }),
  ]);
  assert.ok(html.includes('终端实况'), '终端轮内嵌帧标题');
  assert.ok(html.includes('Linux SSH'), '节点 meta 展示工位形态');
  assert.ok(html.includes('点击节点查看终端实况'), '节点提示为终端措辞');
  assert.ok(!html.includes('VNC'), '终端轮不得出现 VNC 字样');
});

test('排队/创建中轮默认展开（容器创建中提示）', async () => {
  const html = await renderTimelineHtml([
    ivNode({ round: 30, status: 'queued', phase: 'creating', endpoint: '' }),
  ]);
  assert.ok(html.includes('ant-collapse-item-active'), '排队轮默认激活面板');
  assert.ok(html.includes('容器创建中'), '创建中提示');
});

// ── #1 触发按钮落在时间轴右下角 ────────────────────────────────────────

test('SpecTimeline 把 footer 插槽渲染在时间轴末尾、右对齐', async () => {
  const marker = 'IV-TRIGGER-SLOT-MARKER';
  const html = await renderTimelineHtml([ivNode()], {
    footer: React.createElement('span', { 'data-testid': 'iv-trigger-slot' }, marker),
  });
  assert.ok(html.includes(marker), 'footer 插槽内容必须渲染');
  assert.ok(html.includes('justify-content:flex-end'), 'footer 右对齐（时间轴右下角）');
  assert.ok(
    html.indexOf(marker) > html.indexOf('集成验证 · 第 28 轮'),
    'footer 位于最后一个节点之后',
  );
  const without = await renderTimelineHtml([ivNode()]);
  assert.ok(!without.includes(marker), '未传 footer 时不渲染插槽');
});

test('detail 页把集成验证发起按钮（文案 id projects.detail.iv.trigger）接进时间轴 footer，不再渲染在头部右簇', () => {
  const src = readFileSync(join(ROOT, 'src/pages/projects/detail.tsx'), 'utf8');
  const label = "'projects.detail.iv.trigger'";
  const bodyAt = src.indexOf('const renderTimeline = () => {');
  const bodyEnd = src.indexOf('// 页签配置', bodyAt);
  assert.ok(bodyAt > 0 && bodyEnd > bodyAt, 'detail.tsx 仍有 renderTimeline');
  // 按钮文案 id 唯一出现处须落在 renderTimeline 函数体内：头部右簇（title
  // 元素，定义在 renderTimeline 之前）不再承载该按钮，也不得头部/时间轴双份
  assert.equal(src.split(label).length - 1, 1, '触发按钮文案 id 恰出现一次（不得头部/时间轴双份）');
  const labelAt = src.indexOf(label);
  assert.ok(labelAt > bodyAt && labelAt < bodyEnd, '触发按钮须由时间轴区渲染（renderTimeline 内）');
  const body = src.slice(bodyAt, bodyEnd);
  assert.ok(/footer=\{ivTriggerEntry\}/.test(body), 'SpecTimeline footer 插槽接入入口');
  // 时间轴为空的降级分支：空态之下同样渲染入口，入口不因时间轴无数据而丢失
  assert.ok(
    /if \(!timeline\.length\) \{[\s\S]*?<Empty[\s\S]*?ivTriggerEntry[\s\S]*?\}[\s\S]*?<SpecTimeline/.test(body),
    '空时间轴分支须在空态下保留触发入口',
  );
});
