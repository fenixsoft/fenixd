// Markdown 围栏代码块语言映射守卫（2026-12-16「文档代码块引入语言高亮」）。
// 零依赖 node:test 直载纯函数模块（同 helpDiagramInline.test.mjs 习语；Node ≥22.18 type-stripping）。
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { languageFromCodeClassName, PRISM_LANGUAGE_IDS } from '../src/components/markdownCodeLang.ts';

test('languageFromCodeClassName: 文档常用语言映射到注册 id', () => {
  assert.equal(languageFromCodeClassName('language-yaml'), 'yaml');
  assert.equal(languageFromCodeClassName(['language-bash']), 'bash');
  assert.equal(languageFromCodeClassName(['language-powershell']), 'powershell');
  assert.equal(languageFromCodeClassName(['language-json']), 'json');
  assert.equal(languageFromCodeClassName('language-markdown'), 'markdown');
  // 别名归一
  assert.equal(languageFromCodeClassName('language-sh'), 'bash');
  assert.equal(languageFromCodeClassName('language-yml'), 'yaml');
  assert.equal(languageFromCodeClassName('language-js'), 'javascript');
  assert.equal(languageFromCodeClassName('language-ts'), 'typescript');
});

test('languageFromCodeClassName: 纯文本、无类名与未知语言返回 null（调用方渲染纯文本 pre）', () => {
  assert.equal(languageFromCodeClassName('language-text'), null);
  assert.equal(languageFromCodeClassName(['language-plaintext']), null);
  assert.equal(languageFromCodeClassName(undefined), null);
  assert.equal(languageFromCodeClassName([]), null);
  assert.equal(languageFromCodeClassName(['hljs', 'other']), null);
  assert.equal(languageFromCodeClassName('language-klingon'), null);
});

test('PRISM_LANGUAGE_IDS: 覆盖 docs/help 全部围栏语言且无重复', () => {
  const ids = new Set(PRISM_LANGUAGE_IDS);
  assert.equal(ids.size, PRISM_LANGUAGE_IDS.length);
  for (const id of ['bash', 'yaml', 'json', 'powershell', 'markdown', 'python', 'typescript', 'javascript']) {
    assert.ok(ids.has(id), `缺少 ${id}`);
  }
});
