// 语义 SVG 内联判定与 .fenix-diagram 词表守卫（rewrite-help-docs-for-users 2.6）。
// 零依赖 node:test：直载 helpDiagram.ts 纯函数 + 解析 help.css 相关规则。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { resolveDiagramSrc } from '../src/pages/help/helpDiagram.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const WHITELIST = new Set([11, 12, 13, 14, 16, 18, 28]);

test('resolveDiagramSrc: ../diagrams/*.svg 在文档目录下解析为 diagrams/ 内联', () => {
  const r = resolveDiagramSrc('../diagrams/state-machine.svg', 'getting-started/');
  assert.equal(r.inline, true);
  assert.equal(r.name, 'diagrams/state-machine.svg');
});

test('resolveDiagramSrc: 非 diagrams/ 或非 .svg 或外链不内联', () => {
  assert.equal(resolveDiagramSrc('../images/x.svg', 'getting-started/').inline, false);
  assert.equal(resolveDiagramSrc('https://x/y.svg', 'getting-started/').inline, false);
  assert.equal(resolveDiagramSrc('../diagrams/x.png', 'getting-started/').inline, false);
  assert.equal(resolveDiagramSrc('../diagrams/x.svg', 'getting-started/../../..').inline, false);
});

function parseDiagramRules(css) {
  const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [];
  for (const m of stripped.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = m[1].trim();
    if (!selector.includes('.fenix-diagram') && !/(^|[\s,])\.fd-/.test(selector)) continue;
    const decls = m[2]
      .split(';')
      .map((d) => d.trim())
      .filter(Boolean)
      .map((d) => {
        const i = d.indexOf(':');
        return { prop: d.slice(0, i).trim().toLowerCase(), value: d.slice(i + 1).trim() };
      });
    rules.push({ selector, decls });
  }
  return rules;
}

test('help.css .fenix-diagram 词表：字号落阶、颜色全 var(--)、零动画', () => {
  const css = readFileSync(join(HERE, '../src/pages/help/help.css'), 'utf8');
  const rules = parseDiagramRules(css);
  assert.ok(rules.length > 0, '未解析到 .fenix-diagram 相关规则');
  const colorProps = new Set(['color', 'background', 'background-color', 'fill', 'stroke', 'border-color']);
  for (const { selector, decls } of rules) {
    for (const { prop, value } of decls) {
      assert.ok(!prop.startsWith('animation') && prop !== 'transition', `${selector}: 禁止 ${prop}`);
      if (prop === 'font-size') {
        const m = /^(\d+(?:\.\d+)?)px$/.exec(value);
        assert.ok(m && WHITELIST.has(Number(m[1])), `${selector}: font-size ${value} 不在合法字号阶`);
      }
      if (colorProps.has(prop)) {
        const v = value.replace(/\s*!important$/, '').trim();
        assert.ok(
          /^var\(--[A-Za-z0-9-]+\)$/.test(v) || v === 'none' || v === 'transparent' || v === 'currentColor',
          `${selector}: ${prop} 使用非 token 颜色「${value}」`,
        );
      }
    }
  }
  assert.ok(!/#[0-9a-fA-F]{3,8}\b/.test(css.split('.fenix-diagram')[1] || ''), '词表区出现十六进制颜色');
  assert.ok(!/rgba?\(/.test(css.split('.fenix-diagram')[1] || ''), '词表区出现 rgb 字面量');
});
