// VNC 实况帧尺寸单测（2026-12-14 用户指令「VNC 窗口不要显示边框和左右黑边，
// 按照桌面大小显示宽度，左对齐」）。
// 运行：cd core/dashboard/static && node --test tests/vncFrameFit.test.mjs
//
// 修复前的形态：iframe width:100% + aspect-ratio 16/9 + max-height 420 三者
// 并存时高度被封顶、宽度仍占满，帧被拉成约 3.5:1；noVNC 在其中把远端桌面
//（如 1024×640）等比缩放后居中，两侧露出大片黑边。现在帧的宽高按远端桌面
// 的真实分辨率等比推导：宽随桌面比例、高封顶，帧内不留左右黑边；高封顶
// 生效时帧窄于容器，作为块级元素左对齐。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createRequire } from 'node:module';
import { fitVncFrame } from '../src/utils/vncFrame.ts';
import { ROOT, loadSsrBundle } from './fixtures/ssrBundle.mjs';

const require = createRequire(import.meta.url);

test('宽容器 + 高封顶：帧宽随桌面比例收窄（1024×640 → 672×420，不再占满拉宽）', () => {
  const fit = fitVncFrame(1478, 420, { width: 1024, height: 640 });
  assert.deepEqual(fit, { width: 672, height: 420 });
});

test('容器比桌面比例更窄：按容器宽等比缩，高随之', () => {
  const fit = fitVncFrame(340, 420, { width: 1024, height: 640 });
  assert.deepEqual(fit, { width: 340, height: 212.5 });
});

test('16:9 桌面在 16:9 容器内：高封顶与宽同时贴合', () => {
  const fit = fitVncFrame(747, 420, { width: 1280, height: 720 });
  assert.equal(fit.height, 420);
  assert.ok(fit.width <= 747 && fit.width > 746, `宽度贴合容器：${fit.width}`);
  assert.ok(Math.abs(fit.width / fit.height - 1280 / 720) < 0.002, '帧比例 = 桌面比例');
});

test('竖屏桌面：高封顶后帧更窄，仍保持桌面比例', () => {
  const fit = fitVncFrame(1478, 420, { width: 768, height: 1024 });
  assert.equal(fit.height, 420);
  assert.equal(fit.width, 315);
});

test('桌面分辨率未知：按 16:9 兜底（修复前的可见尺寸不变）', () => {
  const fit = fitVncFrame(1478, 420, null);
  assert.equal(fit.height, 420);
  assert.ok(Math.abs(fit.width - 420 * (16 / 9)) < 0.01);
  // 畸形分辨率同样走兜底
  assert.deepEqual(fitVncFrame(1478, 420, { width: 0, height: 0 }), fit);
});

test('容器宽未测得（SSR / 首帧）：返回 0×0，由调用方回落 CSS 缺省', () => {
  assert.deepEqual(fitVncFrame(0, 420, { width: 1024, height: 640 }), { width: 0, height: 0 });
});

test('极端畸形桌面比例：超出健全带按 16:9 兜底，不产出亚像素/0 宽帧', () => {
  // bf16f7a44f76：1×2000 之类坏值原实现高封顶后 width 落亚像素（更极端落 0），
  // 帧不可见；现超带（1:10 ~ 10:1 之外）整体回落 16:9，与未知桌面同形
  const unknown = fitVncFrame(1478, 420, null);
  assert.deepEqual(fitVncFrame(1478, 420, { width: 1, height: 2000 }), unknown);
  assert.deepEqual(fitVncFrame(1478, 420, { width: 2000, height: 1 }), unknown);
  // 带缘（恰 1:10）仍按桌面比例：高封顶、宽 = 高 × 0.1，可见帧
  assert.deepEqual(fitVncFrame(1478, 420, { width: 100, height: 1000 }), {
    width: 42,
    height: 420,
  });
});

// ── 组件层：无边框、无黑底，两处 VNC 嵌入面共用 ────────────────────────

test('VncLiveFrame 渲染：iframe 无边框无黑底，地址走调用方给的 viewer 地址', async () => {
  const mod = await loadSsrBundle({
    entry: 'src/pages/projects/components/VncLiveFrame.tsx',
    tmpName: 'vnc-frame',
  });
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const html = renderToStaticMarkup(
    React.createElement(mod.default, {
      src: '/api/playgroup/viewer/iv-spec-x-37/',
      title: 'iv-vnc-spec-x-37',
      maxHeight: 420,
    }),
  );
  assert.ok(html.includes('<iframe'), '渲染 iframe');
  assert.ok(html.includes('src="/api/playgroup/viewer/iv-spec-x-37/"'), 'viewer 地址原样进 iframe');
  assert.ok(html.includes('iv-vnc-spec-x-37'), 'iframe title');
  const iframeTag = html.slice(html.indexOf('<iframe'), html.indexOf('</iframe>'));
  assert.ok(iframeTag.includes('border:none'), 'iframe 无边框');
  assert.ok(!iframeTag.includes('background'), 'iframe 不再带黑底');
  assert.ok(!iframeTag.includes('border:1px'), '不得残留 1px 边框');
});

test('时间轴内嵌与弹窗 VNC 入口卡都改用 VncLiveFrame（不再各自手写 iframe）', () => {
  for (const rel of [
    'src/pages/projects/components/IntegrationVerifyInline.tsx',
    'src/pages/projects/components/IntegrationVerifyModal.tsx',
  ]) {
    const src = readFileSync(join(ROOT, rel), 'utf8');
    assert.ok(src.includes('VncLiveFrame'), `${rel} 桌面/Android 画面须使用 VncLiveFrame`);
    // 桌面画面不得再手写 iframe：裸 <iframe 只允许出现在终端形态分支
    // （add-iv-workstation-flavors 2.3：终端帧不依赖远端分辨率，沿 16:9 兜底比例）
    const iframeCount = (src.match(/<iframe\b/g) || []).length;
    assert.ok(iframeCount <= 1, `${rel} 至多一个 <iframe（终端形态分支）`);
    if (iframeCount === 1) {
      const at = src.indexOf('<iframe');
      const before = src.slice(Math.max(0, at - 600), at);
      assert.ok(/kind === 'terminal'|viewerKind === 'terminal'/.test(before),
        `${rel} 的 <iframe 必须位于终端形态分支内`);
    }
  }
  const inline = readFileSync(
    join(ROOT, 'src/pages/projects/components/IntegrationVerifyInline.tsx'), 'utf8');
  // 实况态容器不再带边框（创建中/冻结态的提示框不在本指令范围）
  assert.ok(!/style=\{\{\s*maxHeight:\s*480,\s*overflow:\s*'auto',\s*border:/.test(inline),
    '内嵌面板容器不得对所有状态一刀切带边框');
});
