// 集成验证实况文案键映射纯函数单测（add-iv-workstation-flavors 2.3）。
//
// 覆盖：形态归一、viewer_kind 优先/回退、形态显示名键、三类实况标题与提示
// 键、终端形态不含 VNC 专属文案键；并断言所有映射键已在 zh-CN 目录登记
// （en-US 覆盖由 localePreference.test.mjs 的 enOverrides ⊆ zh 守卫承担）。
// 运行：cd core/dashboard/static && node --test tests/ivViewerKind.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeIvFlavor,
  ivFlavorLabelKey,
  viewerKindFromFlavor,
  resolveViewerKind,
  ivLiveTitleKey,
  ivEmbeddedHintKey,
  ivTimelineHintKey,
} from '../src/utils/ivViewerKind.ts';
import zhCN from '../src/locales/zh-CN.ts';

test('形态归一：合法原样、缺失/非法回退 windows', () => {
  assert.equal(normalizeIvFlavor('android'), 'android');
  assert.equal(normalizeIvFlavor('linux-ssh'), 'linux-ssh');
  assert.equal(normalizeIvFlavor(undefined), 'windows');
  assert.equal(normalizeIvFlavor('macos'), 'windows');
});

test('形态 → 实况类型：SSH 为终端，其余为 vnc', () => {
  assert.equal(viewerKindFromFlavor('windows'), 'vnc');
  assert.equal(viewerKindFromFlavor('android'), 'vnc');
  assert.equal(viewerKindFromFlavor('windows-ssh'), 'terminal');
  assert.equal(viewerKindFromFlavor('linux-ssh'), 'terminal');
});

test('端点 viewer_kind 优先，缺失回退形态推导', () => {
  assert.equal(resolveViewerKind('terminal', 'windows'), 'terminal');
  assert.equal(resolveViewerKind('vnc', 'linux-ssh'), 'vnc');
  assert.equal(resolveViewerKind(null, 'linux-ssh'), 'terminal');
  assert.equal(resolveViewerKind(undefined, 'android'), 'vnc');
});

test('形态显示名键', () => {
  assert.equal(ivFlavorLabelKey('windows'), 'projects.iv.flavor.windows');
  assert.equal(ivFlavorLabelKey('windows-ssh'), 'projects.iv.flavor.windows-ssh');
  assert.equal(ivFlavorLabelKey('linux-ssh'), 'projects.iv.flavor.linux-ssh');
  assert.equal(ivFlavorLabelKey('android'), 'projects.iv.flavor.android');
});

test('三类实况标题：桌面 / Android 画面 / 终端', () => {
  assert.equal(ivLiveTitleKey('vnc', 'windows'), 'projects.iv.live.desktop');
  assert.equal(ivLiveTitleKey('vnc', 'android'), 'projects.iv.live.android');
  assert.equal(ivLiveTitleKey('terminal', 'linux-ssh'), 'projects.iv.live.terminal');
});

test('终端提示键不含 VNC 措辞', () => {
  assert.equal(ivEmbeddedHintKey('terminal', 'linux-ssh'), 'projects.iv.hint.terminal');
  assert.equal(ivTimelineHintKey('terminal'), 'projects.timeline.iv.viewHintTerminal');
  assert.doesNotMatch(ivEmbeddedHintKey('terminal', 'linux-ssh'), /vnc/i);
  assert.doesNotMatch(ivTimelineHintKey('terminal'), /vnc/i);
});

test('全部映射键已在 zh-CN 目录登记', () => {
  const keys = new Set();
  for (const flavor of ['windows', 'windows-ssh', 'linux-ssh', 'android', 'macos', undefined]) {
    keys.add(ivFlavorLabelKey(flavor));
    for (const kind of ['vnc', 'terminal']) {
      keys.add(ivLiveTitleKey(kind, flavor));
      keys.add(ivEmbeddedHintKey(kind, flavor));
      keys.add(ivTimelineHintKey(kind));
    }
  }
  keys.add('projects.iv.live.unavailable');
  for (const key of keys) {
    assert.ok(
      Object.prototype.hasOwnProperty.call(zhCN, key),
      `zh-CN 缺少键: ${key}`,
    );
  }
});
