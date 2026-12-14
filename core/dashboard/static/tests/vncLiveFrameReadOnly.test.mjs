// 集成验证 VNC 内嵌帧是纯观察的（2026-12-14 用户指令「vnc 窗口修改为是纯观察的，
// 现在 vnc 窗口是一个可操控环境」）。
// 运行：cd core/dashboard/static && node --test tests/vncLiveFrameReadOnly.test.mjs
//
// 两层防线：地址单点恒带 noVNC 的 view_only=1（ivViewerUrl，见其测试；真机实证
// 带参时「View Only」勾选）；内嵌 iframe 自身不吃指针事件、不进 Tab 焦点序列——
// noVNC 设置面板里的「View Only」开关、剪贴板、Ctrl-Alt-Del 等控件都在 iframe
// 内，光靠 view_only 参数观察者仍能把它点回可操控。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { loadSsrBundle } from './fixtures/ssrBundle.mjs';

const require = createRequire(import.meta.url);
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

test('内嵌帧：iframe 不接受指针事件、不进入 Tab 焦点序列', async () => {
  const mod = await loadSsrBundle({
    entry: 'src/pages/projects/components/VncLiveFrame.tsx',
    tmpName: 'vnc-frame-readonly',
  });
  const html = renderToStaticMarkup(
    React.createElement(mod.default, {
      src: '/api/playgroup/viewer/iv-spec-x-1/?view_only=1',
      title: 'iv-vnc-spec-x-1',
    }),
  );
  const iframe = html.match(/<iframe[^>]*>/)?.[0] ?? '';
  assert.ok(iframe, '应渲染 iframe');
  assert.ok(iframe.includes('pointer-events:none'), 'iframe 不得接受指针事件');
  assert.match(iframe, /tabindex="-1"/i, 'iframe 不得进入 Tab 焦点序列');
  assert.ok(iframe.includes('src="/api/playgroup/viewer/iv-spec-x-1/?view_only=1"'), '地址原样作为 src');
});
