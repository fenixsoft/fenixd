// 集成验证节点的「创建中」文案与 VNC 页脚单一入口
//（2026-12-14 用户指令：「准备时会出现『容器创建中 · 磁盘播种约 5-15 分钟，完成后
// 自动接入实况』，优化后这个描述已经不准确了，将『 · 磁盘播种约 5-15 分钟』删去」
// 「VNC 下方有一个按钮和一个超链接都是打开窗口，只要保留按钮就行」）。
// 运行：cd core/dashboard/static && node --test tests/ivCreatingTextAndVncEntry.test.mjs
//
// 背景：轮次工位改由金盘 overlay 直引导后，容器创建实测 13–18 秒，不再有整盘
// 播种；页脚「VNC 实况 · 端点 …」只是状态说明，开窗入口只留「弹出实况窗口」按钮。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import zhCN from '../src/locales/zh-CN.ts';
import enUS from '../src/locales/en-US.ts';
import { ROOT, loadSsrBundle } from './fixtures/ssrBundle.mjs';

const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ConfigProvider } = require('antd');

const CREATING_KEY = 'projects.iv.phase.creating';

// ── 创建中文案（目录）─────────────────────────────────────────────────

test('创建中文案不再带磁盘播种耗时（金盘 overlay 直引导，实测十余秒）', () => {
  assert.equal(zhCN[CREATING_KEY], '容器创建中，完成后自动接入实况');
  assert.equal(enUS[CREATING_KEY], 'Container provisioning — live view connects when ready');
  for (const catalog of [zhCN, enUS]) {
    for (const stale of ['磁盘播种', '5-15', '5–15', 'HDD', 'min on']) {
      assert.ok(!catalog[CREATING_KEY].includes(stale), `${CREATING_KEY} 不得再提 ${stale}`);
    }
    assert.ok(catalog[CREATING_KEY].length > 0, '创建中提示不得被删空');
  }
  // 其余集成验证文案未被顺带改动（播种字样只允许出现在历史说明里，不出现在任何 IV 文案）
  for (const [key, value] of Object.entries(zhCN)) {
    if (key.startsWith('projects.iv.') || key.startsWith('projects.timeline.iv.')) {
      assert.ok(!value.includes('磁盘播种'), `${key} 仍残留「磁盘播种」`);
    }
  }
});

// ── VNC 页脚单一入口（SSR）───────────────────────────────────────────

function ivNode(overrides = {}) {
  return {
    kind: 'integration-verify',
    time: '2026-12-14T10:39:10',
    round: 37,
    status: 'running',
    endpoint: 'iv-spec-x-37',
    trigger: 'done追加',
    elapsed: null,
    progress: { done: 0, total: 2 },
    phase: 'agent',
    gate: true,
    reason: '',
    ...overrides,
  };
}

async function renderTimelineHtml(items) {
  const mod = await loadSsrBundle({
    entry: 'src/pages/projects/components/SpecTimeline.tsx',
    tmpName: 'iv-vnc-entry',
  });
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
      }),
    ),
  );
}

test('运行中节点的 VNC 页脚只有「弹出实况窗口」一个开窗入口，没有超链接', async () => {
  const html = await renderTimelineHtml([ivNode()]);
  const liveLabel = zhCN['projects.iv.live.desktop'].replace('{endpoint}', 'iv-spec-x-37');
  const labelAt = html.indexOf(liveLabel);
  assert.ok(labelAt >= 0, '页脚应显示「VNC 实况 · 端点 …」');
  const expandAt = html.indexOf(zhCN['projects.iv.vnc.expand'], labelAt);
  assert.ok(expandAt > labelAt, '页脚应有「弹出实况窗口」按钮');
  // 片段 = 页脚说明 + 弹出按钮（含按钮闭合），这段里不得出现任何 <a>
  const footer = html.slice(labelAt, html.indexOf('</button>', expandAt) + 9);
  assert.equal((footer.match(/<a[\s>]/g) || []).length, 0, '页脚不得有超链接形态的开窗入口');
  assert.equal((footer.match(/<button[\s>]/g) || []).length, 1, '页脚只留一个弹窗按钮（重载按钮在其后）');
  assert.ok(footer.includes('<button'), '弹出按钮是 button 元素');
});
