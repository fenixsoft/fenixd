// add-knowledge-atlas 4.1/4.2：KnowledgeTab 纯函数与渲染单测。
// 运行：cd core/dashboard/static && node --test tests/knowledgeTab.test.mjs
// 无 jsdom：经 esbuild 把 KnowledgeTab（tsx 依赖链）打包为临时 ESM（react/
// react-dom/antd/dayjs 保持 external），react-dom/server SSR 渲染断言：
// - resolveKnowledgePath：相对链接归一化（../、./、白名单外、越出真相源根、
//   外部协议/锚点）→ 白名单路径或 null；
// - knowledgeCrumbs：面包屑层级项（target='index' 回总目录 / 域导航页路径 /
//   null 当前层纯文本）+ titles 查表展示中文名、缺键/null/空串回退 slug；
// - crumbTitleLookup：index titles 与 adrs[].title 合并为单表（ADR 键剥 .md）；
// - archiveSpecName：spec/archive 归档链接 → 剥日期前缀的 spec 名（供
//   SpecDocModal 经后端归档回退解析），非归档链接 null；
// - active=false → 不渲染任何内容（未选中零渲染，按需加载门控）；
// - active=true 初挂（SSR 不跑 effect）→ loading 占位，不发请求即无异常。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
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

// 产物落 node_modules/.tmp-knowledge-tab-test/：external 裸说明符需从
// node_modules 旁解析（/tmp 下 ERR_MODULE_NOT_FOUND，同 knowledgeSettings）。
const outdir = join(ROOT, 'node_modules', '.tmp-knowledge-tab-test');

// 测试桩：@umijs/max 的 useIntl 最小实现（i18n 修复轮 batch-P：KnowledgeTab
// 现经 useIntl 取文案，直载打包需替身；目录即 zh-CN 真相源，en 档不参与断言）。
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

const umiMaxStubPlugin = {
  name: 'stub-umi-max',
  setup(build) {
    build.onResolve({ filter: /^@umijs[\\/]max$/ }, () => ({ path: umiMaxStubPath }));
  },
};

let bundleUrl = null;
async function loadTab() {
  if (!bundleUrl) {
    mkdirSync(outdir, { recursive: true });
    writeFileSync(umiMaxStubPath, umiMaxStubSource, 'utf-8');
    const outfile = join(outdir, 'tab.mjs');
    await esbuild.build({
      entryPoints: [join(ROOT, 'src/pages/projects/components/KnowledgeTab.tsx')],
      outfile,
      bundle: true,
      format: 'esm',
      jsx: 'automatic',
      platform: 'node',
      external: ['react', 'react-dom', 'antd', 'dayjs', '@ant-design/icons'],
      alias: { '@': join(ROOT, 'src'), '@@': join(ROOT, 'src/.umi'), '@umijs/max': join(HERE, 'fixtures', 'umi-max-stub.mjs') },
      // banner 注入真实 require（dashboard-shell-first-loading 打回修复轮 R2）：
      // 依赖链经 prismLight → react-syntax-highlighter，其 dist/cjs 为 webpack
      // 编译产物、内含 esbuild 无法静态提升的 require——ESM 输出下运行期抛
      // 「Dynamic require of "react" is not supported」，bundle 一加载即炸、12 条
      // SSR 断言全体无法执行。esbuild 的 __require 首选 typeof require !==
      // 'undefined' 分支，注入 createRequire 后动态外部依赖回落 node CJS 通道
      banner: {
        js: "import { createRequire } from 'node:module'; const require = createRequire(import.meta.url);",
      },
      plugins: [umiMaxStubPlugin],
      logLevel: 'silent',
    });
    bundleUrl = pathToFileURL(outfile).href;
  }
  return import(bundleUrl);
}

function renderTab(mod, props) {
  return renderToStaticMarkup(
    React.createElement(
      ConfigProvider,
      null,
      React.createElement(mod.default, props),
    ),
  );
}

test('resolveKnowledgePath：总目录基准（null）解析域内/adr 链接', async (t) => {
  const mod = await loadTab();
  const resolve = mod.resolveKnowledgePath;
  assert.equal(resolve(null, 'domains/pickup/_domain.md'), 'domains/pickup/_domain.md');
  assert.equal(resolve(null, 'adr/ADR-001-x.md'), 'adr/ADR-001-x.md');
  assert.equal(resolve(null, './domains/d/page.md'), 'domains/d/page.md');
});

test('resolveKnowledgePath：能力页基准归一化 .. 与 ./', async (t) => {
  const mod = await loadTab();
  const resolve = mod.resolveKnowledgePath;
  assert.equal(
    resolve('domains/pickup/scheduled-spec-pickup.md', 'other-page.md'),
    'domains/pickup/other-page.md',
  );
  assert.equal(
    resolve('domains/pickup/scheduled-spec-pickup.md', '../pickup2/x.md'),
    'domains/pickup2/x.md',
  );
  assert.equal(resolve('domains/pickup/x.md', '../../adr/ADR-002-y.md'), 'adr/ADR-002-y.md');
  assert.equal(resolve('domains/pickup/x.md', '#锚点'), null);
});

test('resolveKnowledgePath：越界/非法一律 null', async (t) => {
  const mod = await loadTab();
  const resolve = mod.resolveKnowledgePath;
  assert.equal(resolve(null, '../../etc/passwd'), null, '越出真相源根');
  assert.equal(resolve(null, '/abs/path.md'), null, '绝对路径');
  assert.equal(resolve(null, 'https://example.com/x.md'), null, '外部 http');
  assert.equal(resolve(null, 'mailto:a@b.c'), null, 'mailto');
  assert.equal(resolve(null, '//example.com/x'), null, '协议相对');
  assert.equal(resolve(null, ''), null, '空串');
  assert.equal(resolve(null, 'graph/graph.html'), null, '白名单外前缀');
  assert.equal(resolve(null, 'index.md'), null, '根下 index 不在白名单');
});

test('knowledgeCrumbs：能力页 → 总目录/域导航可点，当前页纯文本', async (t) => {
  const mod = await loadTab();
  assert.deepEqual(mod.knowledgeCrumbs('domains/pickup/scheduled-spec-pickup.md'), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'pickup', target: 'domains/pickup/_domain.md' },
    { title: 'scheduled-spec-pickup', target: null },
  ]);
});

test('knowledgeCrumbs：域导航页域名即当前层，纯文本', async (t) => {
  const mod = await loadTab();
  assert.deepEqual(mod.knowledgeCrumbs('domains/pickup/_domain.md'), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'pickup', target: null },
  ]);
});

test('knowledgeCrumbs：ADR 页 ADR 层回索引页 adr/index.md', async (t) => {
  const mod = await loadTab();
  assert.deepEqual(mod.knowledgeCrumbs('adr/ADR-001-spawn-injection.md'), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'ADR', target: 'adr/index.md' },
    { title: 'ADR-001-spawn-injection', target: null },
  ]);
});

test('knowledgeCrumbs：adr/index.md 索引自身，ADR 层即当前层', async (t) => {
  const mod = await loadTab();
  assert.deepEqual(mod.knowledgeCrumbs('adr/index.md'), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'ADR', target: null },
  ]);
});

test('crumbTitleLookup：titles 与 adrs[].title 合并为单表（ADR 键剥 .md）', async (t) => {
  const mod = await loadTab();
  const lookup = mod.crumbTitleLookup({
    titles: {
      'domains/pickup': '拣选域',
      'domains/pickup/scheduled-spec-pickup': '定时拣选',
      'domains/d1': null,
    },
    adrs: [
      { file: 'ADR-001-x.md', title: 'ADR-001：标题甲', status: 'accepted', superseded_by: null },
      { file: 'ADR-002-y.md', title: null, status: 'accepted', superseded_by: null },
    ],
  });
  assert.deepEqual(lookup, {
    'domains/pickup': '拣选域',
    'domains/pickup/scheduled-spec-pickup': '定时拣选',
    'domains/d1': null,
    'adr/ADR-001-x': 'ADR-001：标题甲',
  });
  assert.deepEqual(mod.crumbTitleLookup(null), {}, 'null index → 空表');
});

test('knowledgeCrumbs：titles 查表展示中文名（域/能力页/ADR）', async (t) => {
  const mod = await loadTab();
  const titles = {
    'domains/pickup': '拣选域',
    'domains/pickup/scheduled-spec-pickup': '定时拣选',
    'adr/ADR-001-spawn-injection': 'ADR-001：标题甲',
  };
  assert.deepEqual(mod.knowledgeCrumbs('domains/pickup/scheduled-spec-pickup.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: '拣选域', target: 'domains/pickup/_domain.md' },
    { title: '定时拣选', target: null },
  ]);
  assert.deepEqual(mod.knowledgeCrumbs('domains/pickup/_domain.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: '拣选域', target: null },
  ]);
  assert.deepEqual(mod.knowledgeCrumbs('adr/ADR-001-spawn-injection.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'ADR', target: 'adr/index.md' },
    { title: 'ADR-001：标题甲', target: null },
  ]);
});

test('knowledgeCrumbs：titles 缺键/null/空串回退 slug（target 不受影响）', async (t) => {
  const mod = await loadTab();
  const titles = {
    'domains/pickup': null,
    'domains/d2/page-c': '',
    'adr/ADR-001-spawn-injection': null,
  };
  assert.deepEqual(mod.knowledgeCrumbs('domains/pickup/scheduled-spec-pickup.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'pickup', target: 'domains/pickup/_domain.md' },
    { title: 'scheduled-spec-pickup', target: null },
  ]);
  assert.deepEqual(mod.knowledgeCrumbs('domains/d2/page-c.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'd2', target: 'domains/d2/_domain.md' },
    { title: 'page-c', target: null },
  ]);
  assert.deepEqual(mod.knowledgeCrumbs('adr/ADR-001-spawn-injection.md', titles), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'ADR', target: 'adr/index.md' },
    { title: 'ADR-001-spawn-injection', target: null },
  ]);
  // 无 titles 参数（缺省 {}）同回退：旧调用形态兼容
  assert.deepEqual(mod.knowledgeCrumbs('adr/index.md'), [
    { title: 'projects.knowledge.crumb.index', target: 'index' },
    { title: 'ADR', target: null },
  ]);
});

test('archiveSpecName：归档链接剥日期前缀得 spec 名，非归档链接 null', async (t) => {
  const mod = await loadTab();
  const fn = mod.archiveSpecName;
  assert.equal(
    fn('spec/archive/2026-09-02-add-multi-project-monitoring/'),
    'add-multi-project-monitoring',
    '带尾斜杠',
  );
  assert.equal(
    fn('spec/archive/2026-09-02-add-multi-project-monitoring'),
    'add-multi-project-monitoring',
    '不带尾斜杠',
  );
  assert.equal(
    fn('spec/archive/2026-09-29-evo-foo-a1b2c3/'),
    'evo-foo-a1b2c3',
    '非日期的撞名后缀不剥',
  );
  assert.equal(fn('domains/pickup/_domain.md'), null, '真相源页路径');
  assert.equal(fn('https://example.com/spec/archive/x/'), null, '外部 URL');
  assert.equal(fn('#锚点'), null, '页内锚点');
  assert.equal(fn('spec/archive/'), null, '空目录名');
});

test('active=false 不渲染（未选中零请求零渲染）', async (t) => {
  const mod = await loadTab();
  const html = renderTab(mod, { project: 'p1', active: false });
  assert.equal(html, '');
});

test('active=true 初挂渲染 loading 占位（SSR 不执行 effect，无请求异常）', async (t) => {
  const mod = await loadTab();
  const html = renderTab(mod, { project: 'p1', active: true });
  assert.ok(html.includes('knowledge-loading'), '应渲染 loading 占位');
});

test('收尾：清理临时产物目录', () => {
  rmSync(outdir, { recursive: true, force: true });
  assert.ok(true);
});
