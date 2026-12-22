// 集成验证节点/弹窗用「查看运行记录」控件（ClaudeOutputPane）显示 agent 过程
//（2026-12-14 用户指令：「显示思考过程……实际上 fenix dashboard 是有专门的显示
// 控件的……时间轴 agent 节点中的『查看运行记录』功能，他就是用来显示 agent 运行
// 过程的。另外，你将它与 vnc 的高度调节为一致。在弹出窗口显示时，用 tab 页签来
// 显示 vnc 和思考过程」）。
// 运行：cd core/dashboard/static && node --test tests/ivRunRecordPane.test.mjs
//
// 上一版自造的纯文本面板（IvAgentActivityPane + /rounds/<n>/agent 轮询）已退役。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createRequire } from 'node:module';
import zhCN from '../src/locales/zh-CN.ts';
import enUS from '../src/locales/en-US.ts';
import { ROOT, loadSsrBundle } from './fixtures/ssrBundle.mjs';

const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ConfigProvider } = require('antd');

// ── 退役：自造面板与尾读地址不得残留 ──────────────────────────────────

test('自造的纯文本活动面板与尾读地址单点已移除', () => {
  const comp = join(ROOT, 'src/pages/projects/components');
  assert.equal(existsSync(join(comp, 'IvAgentActivityPane.tsx')), false, 'IvAgentActivityPane.tsx 须删除');
  assert.equal(existsSync(join(comp, 'ivAgentActivity.ts')), false, 'ivAgentActivity.ts 须删除');
  for (const f of ['IntegrationVerifyInline.tsx', 'IntegrationVerifyModal.tsx', 'SpecTimeline.tsx']) {
    const src = readFileSync(join(comp, f), 'utf8');
    assert.ok(!/IvAgentActivityPane|ivAgentActivity\b|rounds\/\$?\{?[^}]*\}?\/agent|\/agent\?/.test(src), `${f} 不得再引用自造面板/尾读地址`);
  }
  for (const catalog of [zhCN, enUS]) {
    assert.ok(!('projects.iv.agent.title' in catalog), '自造面板的文案键须移除');
  }
});

// ── 源码契约：内嵌面板用运行记录控件、与 VNC 等高 ─────────────────────

test('时间轴节点内嵌面板：VNC 与运行记录控件左右分栏，运行记录容器与 VNC 帧同高', () => {
  const src = readFileSync(join(ROOT, 'src/pages/projects/components/IntegrationVerifyInline.tsx'), 'utf8');
  assert.match(src, /ClaudeOutputPane/, 'agent 过程经运行记录控件显示');
  assert.match(src, /HarnessBrandProvider/, '品牌投影与普通 run 节点同口径');
  assert.match(src, /runId=\{[^}]*run_?id[^}]*\}/i, 'run_id 取自时间轴轮次节点');
  assert.match(src, /alignItems: 'stretch'/, '两栏等高（stretch），不是各自顶对齐');
  assert.match(src, /gridTemplateColumns/, '左右分栏');
  // 运行记录容器要有高度约束（ClaudeOutputPane 依赖父容器限高滚动）
  assert.match(src, /minHeight: 0/);
});

test('弹窗：VNC 与运行记录以页签切换', () => {
  const src = readFileSync(join(ROOT, 'src/pages/projects/components/IntegrationVerifyModal.tsx'), 'utf8');
  assert.match(src, /IvRoundTabs/, '页签容器具名导出（可 SSR 断言）');
  assert.match(src, /<Tabs[\s>]/, '用 antd Tabs');
  assert.match(src, /projects\.iv\.tabs\.vnc/, 'VNC 页签文案键');
  assert.match(src, /projects\.iv\.tabs\.record/, '运行记录页签文案键');
});

test('文案：页签标题中英文均登记', () => {
  assert.equal(zhCN['projects.iv.tabs.vnc'], '桌面实况');
  assert.equal(zhCN['projects.iv.tabs.record'], 'Agent 过程');
  assert.ok(enUS['projects.iv.tabs.vnc'] && enUS['projects.iv.tabs.record']);
});

// ── SSR：节点与页签容器 ────────────────────────────────────────────────

function ivNode(overrides = {}) {
  return {
    kind: 'integration-verify', time: '2026-12-14T10:39:10', round: 43, status: 'running',
    endpoint: 'iv-evo-code-fix-wave-precommit-gate-43', trigger: 'done追加', elapsed: null,
    progress: { done: 0, total: 2 }, phase: 'agent', gate: true, reason: '',
    run_id: 'iv-evo-code-fix-wave-precommit-gate-43', harness: 'claude', ...overrides,
  };
}

async function renderTimelineHtml(items) {
  const mod = await loadSsrBundle({ entry: 'src/pages/projects/components/SpecTimeline.tsx', tmpName: 'iv-run-record-pane' });
  return renderToStaticMarkup(React.createElement(
    ConfigProvider, null,
    React.createElement(mod.default, {
      timeline: items, isMobile: false, name: 'fenix-harness', spec: 'evo-code-fix-wave-precommit-gate', cancelNotices: {},
      onCancelRun: () => {}, onViewRecord: () => {}, onOpenVerificationReport: () => {}, onOpenIntegrationVerify: () => {},
    }),
  ));
}

test('运行中节点：VNC 实况与运行记录控件同时在节点里', async () => {
  const html = await renderTimelineHtml([ivNode()]);
  const live = html.indexOf(zhCN['projects.iv.live.desktop'].replace('{endpoint}', 'iv-evo-code-fix-wave-precommit-gate-43'));
  assert.ok(live >= 0, 'VNC 页脚在节点里');
  assert.match(
    html,
    new RegExp(`<iframe[^>]*title="${zhCN['projects.iv.live.desktop'].replace('{endpoint}', 'iv-evo-code-fix-wave-precommit-gate-43')}"`),
    'VNC 帧在节点里（标题为桌面形态文案）',
  );
  // 运行记录控件 SSR 首屏是它自己的加载态（取数在 effect 里，SSR 不跑副作用；
  // 加载完成后才出现「显示思考过程」工具条）——加载态文案同样只有该控件会渲染
  const paneAt = html.indexOf(zhCN['claudeMsg.outputPane.loadingRun']);
  assert.ok(paneAt > live, '运行记录控件在节点里、位于 VNC 之后');
  // 自造面板的痕迹不得残留
  assert.ok(!html.includes(zhCN['projects.iv.tabs.record']), '节点里不再出现自造面板标题');
});

test('创建中的节点不渲染运行记录控件', async () => {
  const html = await renderTimelineHtml([ivNode({ phase: 'creating', endpoint: '' })]);
  assert.ok(!html.includes(zhCN['claudeMsg.outputPane.loadingRun']));
});

test('弹窗页签容器：两个页签；缺省激活桌面实况，切到 Agent 过程挂载运行记录控件', async () => {
  const mod = await loadSsrBundle({ entry: 'src/pages/projects/components/IntegrationVerifyModal.tsx', tmpName: 'iv-round-tabs' });
  const Tabs = mod.IvRoundTabs;
  assert.equal(typeof Tabs, 'function');
  const round = {
    round: 43, status: 'running', endpoint: 'iv-evo-code-fix-wave-precommit-gate-43',
    spec: 'evo-code-fix-wave-precommit-gate', trigger: 'done追加', run_id: 'iv-evo-code-fix-wave-precommit-gate-43',
  };
  const render = (activeTab) => renderToStaticMarkup(React.createElement(
    ConfigProvider, null,
    React.createElement(Tabs, {
      round, frozen: false, project: 'fenix-harness', runId: round.run_id, harness: 'claude', activeTab,
      viewerKind: 'vnc', flavor: 'windows',
    }),
  ));

  const vncTab = render('vnc');
  assert.ok(vncTab.includes(zhCN['projects.iv.tabs.vnc']) && vncTab.includes(zhCN['projects.iv.tabs.record']), '两个页签标题都在');
  assert.match(vncTab, /ant-tabs-tab/, 'antd Tabs');
  assert.match(vncTab, /<iframe[^>]*view_only=1/, '缺省页签内是只读实况帧');
  assert.ok(!vncTab.includes(zhCN['claudeMsg.outputPane.loadingRun']), '未激活的页签内容不渲染（Tabs 缺省行为）');

  // antd Tabs 在 SSR 下只渲染激活页签的内容：显式激活 Agent 过程
  const recordTab = render('record');
  assert.ok(recordTab.includes(zhCN['claudeMsg.outputPane.loadingRun']), 'Agent 过程页签内是运行记录控件');
  assert.match(recordTab, /display:flex/, '页签内容区 flex 列布局（给运行记录控件高度约束）');
});
