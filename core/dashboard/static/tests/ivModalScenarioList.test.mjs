// 集成验证弹窗场景清单单测（2026-12-11 fenix-ui-debug 批注会话 dashboard-spec-detail，
// 用户指令「#3 按建议修正、全部不立项原地修复」）：
//   #3「操作日志（playgroup JSONL 尾读）」面板从弹窗移除——场景清单占满弹窗
//      宽度（完整日志仍经页脚「查看完整 JSONL 日志」打开）；
//   #4 场景行文字自动换行：修复前判词备注是不受宽度约束的单行 CSS 省略
//      （round 28 的 578/789 字备注实测排成 3895px/5323px 单行，场景名被挤到
//      0 宽不可见），改为场景名 + 状态 Tag 一行、时间戳与备注整行换行。
// 运行：cd core/dashboard/static && node --test tests/ivModalScenarioList.test.mjs
// 无 jsdom：经 esbuild 把 IntegrationVerifyModal（tsx 依赖链）打包为临时 ESM
// （react/react-dom/antd 保持 external），services/dashboard 与 @umijs/max
// 以桩模块顶替——先例 specTimelineChainNodes.test.mjs。场景清单是纯展示
// 组件（具名导出 IvScenarioList），直接 SSR 渲染断言；antd Modal 内容经
// Portal 渲染、SSR 无输出，弹窗层面的「日志面板已移除」以源码断言钉住。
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

const outdir = join(ROOT, 'node_modules', '.tmp-iv-modal-test');
const stubPath = join(outdir, 'services-stub.mjs');
const stubSource = `
export class ApiError extends Error {
  constructor(message, code, status) { super(message); this.code = code; this.status = status; }
}
export const request = async () => ({});
export const STREAM_URL = '/api/stream';
export const statusMeta = (status) => ({ label: status || '未知', tone: 'muted' });
export const getIntegrationVerifyRounds = async () => ({ installed: true, rounds: [] });
export const getPlaygroupSummary = async () => ({ installed: true, capabilities: null, endpoints: [] });
export const getPlaygroupLogs = async () => ({ entries: [], skipped: 0 });
export const triggerIntegrationVerify = async () => ({ ok: true });
export const stopIntegrationVerifyRound = async () => ({ ok: true });
// 运行记录控件 ClaudeOutputPane（弹窗页签「Agent 过程」内，2026-12-14）依赖链上的
// 具名导出：缺导出会让打包当场失败
export const getRunTail = async () => ({ run_id: '', status: 'running', events: [], total_events: 0 });
export const getRunPrompt = async () => ({ ok: true, run_id: '', prompt: null, recorded_at: null, project: '' });
export const registerRunWatch = async () => {};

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

const generatedCssStubPlugin = {
  name: 'stub-generated-css',
  setup(build) {
    build.onResolve({ filter: /\.gen\.css$/ }, (args) => ({ path: args.path, namespace: 'css-stub' }));
    build.onLoad({ filter: /.*/, namespace: 'css-stub' }, () => ({ contents: '', loader: 'css' }));
  },
};

let bundleUrl = null;
async function loadModal() {
  if (!bundleUrl) {
    rmSync(outdir, { recursive: true, force: true });
    mkdirSync(outdir, { recursive: true });
    writeFileSync(stubPath, stubSource, 'utf-8');
    writeFileSync(umiMaxStubPath, umiMaxStubSource, 'utf-8');
    const outfile = join(outdir, 'modal.mjs');
    await esbuild.build({
      entryPoints: [join(ROOT, 'src/pages/projects/components/IntegrationVerifyModal.tsx')],
      outfile,
      bundle: true,
      format: 'esm',
      banner: {
        js: "import { createRequire as __cr } from 'node:module'; const require = __cr(import.meta.url);",
      },
      jsx: 'automatic',
      platform: 'node',
      external: ['react', 'react-dom', 'antd', 'dayjs', '@ant-design/icons'],
      alias: { '@': join(ROOT, 'src'), '@@': join(ROOT, 'src/.umi'), '@umijs/max': join(HERE, 'fixtures', 'umi-max-stub.mjs') },
      plugins: [servicesStubPlugin, generatedCssStubPlugin, umiMaxStubPlugin],
      logLevel: 'silent',
    });
    bundleUrl = pathToFileURL(outfile).href;
  }
  return import(bundleUrl);
}

// round 28 真实形态：两条交付物冒烟场景、长判词备注（长度对齐线上数据量级）
const NOTE_1 = '工位(iv-evo-code-fix-wave-precommit-gate-28, healthy)真实落位+冒烟通过：源仓 HEAD 6807708ef 经 git archive 子集包(core/agents/tests/conftest/fenixd.py/pytest.ini, tar 21964800B)播种到工位，容器 healthy、交付物在源树落位；按声明顺序对两条交付物冒烟场景逐项执行，首轮即过；'.repeat(3);
const NOTE_2 = '工位真实执行通过：交付物 9337B 工位侧 sha256 678060b77c62cb42d646d82e023f05925c80e4136b17ae6d5dc5ddb04ef1202b 与源仓 HEAD 6807708ef 基线逐字节一致；'.repeat(4);
const SCENARIOS = [
  { id: '1', name: '交付物冒烟: agents/code-fix.md' },
  { id: '2', name: '交付物冒烟: tests/test_code_fix_contract_wave_gate.py' },
];

async function renderListHtml(props) {
  const mod = await loadModal();
  const list = mod.IvScenarioList;
  assert.equal(typeof list, 'function', 'IntegrationVerifyModal 须具名导出纯展示组件 IvScenarioList');
  return renderToStaticMarkup(
    React.createElement(ConfigProvider, null, React.createElement(list, props)),
  );
}

// ── #4 场景行文字换行 ─────────────────────────────────────────────────

test('场景名与判词备注整行换行：无单行 CSS 省略，备注 pre-wrap、时间戳不断行', async () => {
  const html = await renderListHtml({
    scenarios: SCENARIOS,
    verdicts: [
      { scenario: 1, status: 'pass', note: NOTE_1, ts: '2026-12-11T01:52:30.000Z' },
      { scenario: 2, status: 'pass', note: NOTE_2, ts: '2026-12-11T02:05:10.000Z' },
    ],
    isActive: false,
    progress: { done: 2, total: 2 },
  });
  assert.ok(!html.includes('ant-typography-ellipsis'), '场景清单不得使用单行 CSS 省略（无宽度约束即溢出）');
  assert.ok(html.includes('white-space:pre-wrap'), '备注须整行换行');
  assert.ok(html.includes('white-space:nowrap'), '时间戳 token 不得被折断');
  assert.ok(html.includes('1. 交付物冒烟: agents/code-fix.md'), '场景名完整渲染');
  assert.ok(html.includes('2. 交付物冒烟: tests/test_code_fix_contract_wave_gate.py'), '长场景名完整渲染');
  assert.ok(html.includes(NOTE_1) && html.includes(NOTE_2), '长备注全文渲染（不再省略/悬浮提示）');
  // 状态 Tag 文案按 >label< 精确计数（备注正文里也会出现「通过」字样）
  assert.equal(html.split('>通过<').length - 1, 2, '两条通过判词各渲染状态 Tag');
  assert.ok(html.includes('data-proto-id="iv-modal-scenarios"'), '场景清单原型锚保留');
});

test('运行中轮：无判词且序号在进度下一位的场景标「运行中」，其余「待执行」', async () => {
  const html = await renderListHtml({
    scenarios: [...SCENARIOS, { id: '3', name: '第三场景' }],
    verdicts: [{ scenario: 1, status: 'pass', note: '首场景通过', ts: '2026-12-11T01:52:30.000Z' }],
    isActive: true,
    progress: { done: 1, total: 3 },
  });
  assert.equal(html.split('ant-tag-processing').length - 1, 1, '恰一个场景着运行中色');
  assert.ok(html.includes('运行中') && html.includes('待执行'), '运行中/待执行文案渲染');
  // 场景 2 运行中、场景 3 待执行：按文档序断言 Tag 文案顺序
  const order = ['通过', '运行中', '待执行'].map((label) => html.indexOf(`>${label}<`));
  assert.ok(order.every((i) => i > 0) && order[0] < order[1] && order[1] < order[2], `Tag 文案按场景序：${order}`);
});

test('失败判词备注着错误色，通过备注为次级色', async () => {
  const html = await renderListHtml({
    scenarios: SCENARIOS,
    verdicts: [
      { scenario: 1, status: 'fail', note: '失败备注', ts: '2026-12-11T01:52:30.000Z' },
      { scenario: 2, status: 'pass', note: '通过备注', ts: '2026-12-11T02:05:10.000Z' },
    ],
    isActive: false,
    progress: { done: 2, total: 2 },
  });
  const failAt = html.indexOf('失败备注');
  const passAt = html.indexOf('通过备注');
  assert.ok(failAt > 0 && passAt > failAt, '两条备注均渲染');
  // 备注元素的 color 即其起始 <span style="color:…">：两者色值不同（失败红/通过次级）
  const colorOf = (at) => {
    const open = html.lastIndexOf('<span', at);
    const m = html.slice(open, at).match(/color:([^;"]+)/);
    return m ? m[1] : null;
  };
  assert.ok(colorOf(failAt), '失败备注带显式色');
  assert.notEqual(colorOf(failAt), colorOf(passAt), '失败与通过备注色值不同');
});

test('无声明场景时渲染空态提示', async () => {
  const html = await renderListHtml({ scenarios: [], verdicts: [], isActive: false, progress: { done: 0, total: 0 } });
  assert.ok(html.includes('本轮无声明场景'), '空态文案');
});

// ── #3 操作日志面板移除 ───────────────────────────────────────────────

test('弹窗不再渲染操作日志面板：日志尾读与专属文案键一并退役', () => {
  const src = readFileSync(join(ROOT, 'src/pages/projects/components/IntegrationVerifyModal.tsx'), 'utf8');
  assert.ok(!src.includes('iv-modal-logs'), '操作日志原型锚不得残留');
  assert.ok(!src.includes('getPlaygroupLogs'), '日志尾读请求不得残留（移除面板后属无谓轮询）');
  assert.ok(!src.includes('projects.iv.logs.'), '日志面板文案引用不得残留');
  for (const loc of ['zh-CN', 'en-US']) {
    const catalog = readFileSync(join(ROOT, `src/locales/${loc}.ts`), 'utf8');
    assert.ok(!catalog.includes("'projects.iv.logs."), `${loc} 目录须移除日志面板文案键`);
  }
  assert.ok(src.includes('projects.iv.footer.viewLogs'), '页脚「查看完整 JSONL 日志」入口保留');
});
