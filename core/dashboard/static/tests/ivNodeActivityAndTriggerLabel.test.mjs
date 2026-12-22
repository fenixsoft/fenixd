// 时间轴集成验证节点的进度行与「发起集成验证」按钮文案单测
//（2026-12-14 用户指令：「当前所进行的事情要在上方进度条中显示；进度条宽度
// 调整为 100%」「触发集成验证按钮改名为“发起集成验证”」）。
// 运行：cd core/dashboard/static && node --test tests/ivNodeActivityAndTriggerLabel.test.mjs
//
// 当前进度行只显示「场景进度 x/y」且整块 maxWidth:360。现在：进度块占满
// 节点宽；进度行追加后端下发的 current_scenario（当前执行中的场景名），
// 全部场景已出判词但仍活跃时显示收尾态；容器创建阶段仍显示创建提示。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { ivProgressLine } from '../src/utils/ivProgress.ts';
import zhCN from '../src/locales/zh-CN.ts';
import enUS from '../src/locales/en-US.ts';
import { ROOT, loadSsrBundle } from './fixtures/ssrBundle.mjs';

const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ConfigProvider } = require('antd');

const fmt = (id, values) => {
  let text = zhCN[id] ?? id;
  for (const [k, v] of Object.entries(values || {})) text = text.replaceAll(`{${k}}`, String(v));
  return text;
};

// ── 进度行文案（纯函数）────────────────────────────────────────────────

test('进行中且后端下发 current_scenario：场景进度 · 当前：<场景名>', () => {
  const line = ivProgressLine(
    { kind: 'integration-verify', time: '', status: 'running', phase: 'agent', current_scenario: '交付物冒烟: agents/code-fix.md' },
    { done: 0, total: 2 },
    fmt,
  );
  assert.equal(line, '场景进度 0/2 · 当前：交付物冒烟: agents/code-fix.md');
});

test('全部场景已出判词、轮次仍活跃：显示收尾态', () => {
  const line = ivProgressLine(
    { kind: 'integration-verify', time: '', status: 'running', phase: 'agent' },
    { done: 2, total: 2 },
    fmt,
  );
  assert.equal(line, `场景进度 2/2 · ${zhCN['projects.timeline.iv.finalizing']}`);
  assert.ok(!line.includes('undefined'), '不得把缺失的文案键渲染成 undefined');
});

test('未进入 agent 阶段（容器创建中）仍显示创建提示，不被当前场景文案顶掉', () => {
  const line = ivProgressLine(
    { kind: 'integration-verify', time: '', status: 'running', phase: 'creating', current_scenario: '不该出现' },
    { done: 0, total: 2 },
    fmt,
  );
  assert.equal(line, zhCN['projects.iv.phase.creating']);
  assert.ok(!line.includes('不该出现'));
});

test('无当前场景且尚有场景待执行：只显示场景进度', () => {
  const line = ivProgressLine(
    { kind: 'integration-verify', time: '', status: 'running', phase: 'agent' },
    { done: 0, total: 2 },
    fmt,
  );
  assert.equal(line, '场景进度 0/2');
});

// ── 节点渲染（SSR）────────────────────────────────────────────────────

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
    tmpName: 'iv-activity',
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

test('进行中节点渲染当前执行场景，进度块不再限宽（占满节点）', async () => {
  const html = await renderTimelineHtml([ivNode({ current_scenario: '交付物冒烟: agents/code-fix.md' })]);
  assert.ok(html.includes('交付物冒烟: agents/code-fix.md'), '节点内显示当前执行的场景名');
  assert.ok(html.includes('当前：交付物冒烟: agents/code-fix.md'), '带「当前：」前缀');
  assert.ok(!html.includes('max-width:360px'), '进度块不得再限宽 360');
});

test('后端未下发 current_scenario 时节点不渲染「当前：」', async () => {
  const html = await renderTimelineHtml([ivNode()]);
  assert.ok(!html.includes('当前：'));
});

// ── 按钮改名 ───────────────────────────────────────────────────────────

test('「触发集成验证」按钮改名为「发起集成验证」', () => {
  assert.equal(zhCN['projects.detail.iv.trigger'], '发起集成验证');
  assert.equal(enUS['projects.detail.iv.trigger'], 'Start Integration Verify');
  for (const catalog of [zhCN, enUS]) {
    assert.ok(!Object.values(catalog).includes('触发集成验证'), '旧按钮文案不得残留为独立文案');
    assert.ok(!Object.values(catalog).includes('Trigger Integration Verify'));
  }
  // 确认弹层的「发起」确认键与按钮动词一致
  assert.equal(zhCN['projects.detail.iv.triggerOkText'], '发起');
});
