// 连续截图图库判定与 .help-gallery 样式守卫（2026-12-19 用户指令：参照 dev.icyfenix.cn
// 首页 FIG. 7/8/9 的缩略卡控件，markdown 两张及以上图片连续展示时并排、避免垂直平铺）。
// 零依赖 node:test：直载 helpGallery.ts 纯函数 + 解析 help.css 相关规则 + 对 docs/help
// 中英文稿做集成核对（归并段数与 Markdown 结构同步）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';
import { findImageGalleries, galleryColumns } from '../src/pages/help/helpGallery.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const HELP_ROOT = join(HERE, '../../../../docs/help');
const FONT_WHITELIST = new Set([11, 12, 13, 14, 16, 18, 28]);

function run(content, docDir = 'getting-started/') {
  return findImageGalleries(content, docDir);
}

test('两张隔空行的独立截图归并为一个图库（首行 / 成员行查表）', () => {
  const g = run('# 标题\n\n![甲](../images/a.png)\n\n![乙](../images/b.png)\n\n正文\n');
  assert.equal(g.galleries.length, 1);
  assert.deepEqual(g.galleries[0].items.map((i) => [i.line, i.src, i.alt]), [
    [3, '../images/a.png', '甲'],
    [5, '../images/b.png', '乙'],
  ]);
  assert.equal(g.galleries[0].startLine, 3);
  assert.equal(g.galleries[0].endLine, 5);
  assert.equal(g.byStartLine.get(3), g.galleries[0]);
  assert.deepEqual([...g.memberLines].sort(), [3, 5]);
});

test('直接相邻（软换行同段）与三 / 四张隔空行的图片各归并为一个图库', () => {
  const adj = run('![甲](a.png)\n![乙](b.png)\n');
  assert.equal(adj.galleries.length, 1);
  assert.equal(adj.galleries[0].items.length, 2);
  const four = run('![1](a.png)\n\n\n![2](b.png)\n\n![3](c.png)\n\n![4](d.png)\n');
  assert.equal(four.galleries.length, 1);
  assert.equal(four.galleries[0].items.length, 4);
  // 图片行之间允许任意多个空行（两空行同样不打断归并）
  assert.deepEqual([...four.memberLines].sort((x, y) => x - y), [1, 4, 6, 8]);
});

test('图片之间夹文字 / 标题 / 表格即截断：单张不成为图库', () => {
  const g = run('![甲](a.png)\n\n说明文字\n\n![乙](b.png)\n');
  assert.equal(g.galleries.length, 0);
  assert.equal(g.memberLines.size, 0);
  const h = run('![甲](a.png)\n\n## 小节\n\n![乙](b.png)\n');
  assert.equal(h.galleries.length, 0);
  // 三张中间夹文字：前两张成库，第三张独立
  const m = run('![1](a.png)\n\n![2](b.png)\n\n文字\n\n![3](c.png)\n');
  assert.equal(m.galleries.length, 1);
  assert.deepEqual(m.galleries[0].items.map((i) => i.line), [1, 3]);
});

test('语义 SVG 门面图不进图库并截断归并段（缩略化会使图内文字不可读）', () => {
  const mixed = run('![闭环](../diagrams/loop-four-steps.svg)\n\n![台账](../images/ledger.png)\n', 'getting-started/');
  assert.equal(mixed.galleries.length, 0);
  // 门面图夹在两张截图之间：前后各剩一张，均不成库
  const sandwich = run('![甲](a.png)\n\n![图](../diagrams/x.svg)\n\n![乙](b.png)\n', 'getting-started/');
  assert.equal(sandwich.galleries.length, 0);
  // 英文覆写层目录为基：../../diagrams/en/x.svg 同样判为门面图
  const en = run('![diagram](../../diagrams/en/x.svg)\n\n![shot](../../images/a.png)\n', 'en/getting-started/');
  assert.equal(en.galleries.length, 0);
  // images/ 下的 .svg 不是门面图，照常归并
  const svgImg = run('![甲](../images/a.svg)\n\n![乙](../images/b.png)\n', 'guides/');
  assert.equal(svgImg.galleries.length, 1);
});

test('非独立成行的图片不归并：下一行紧跟正文 / 围栏内 / 列表项 / 引用块 / 缩进行', () => {
  const trailing = run('![甲](a.png)\n紧跟正文\n\n![乙](b.png)\n');
  assert.equal(trailing.galleries.length, 0);
  const fence = run('```text\n![甲](a.png)\n\n![乙](b.png)\n```\n');
  assert.equal(fence.galleries.length, 0);
  const list = run('- ![甲](a.png)\n- ![乙](b.png)\n');
  assert.equal(list.galleries.length, 0);
  const quote = run('> ![甲](a.png)\n>\n> ![乙](b.png)\n');
  assert.equal(quote.galleries.length, 0);
  const indented = run('  ![甲](a.png)\n\n  ![乙](b.png)\n');
  assert.equal(indented.galleries.length, 0);
});

test('galleryColumns：≤4 张每张一列，>4 张按每行 ≤4 均衡分行，窄屏收为 2 列', () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12].map((n) => galleryColumns(n).cols),
    [1, 2, 3, 4, 3, 3, 4, 4, 3, 4, 4]);
  assert.deepEqual([2, 3, 4].map((n) => galleryColumns(n).colsNarrow), [2, 2, 2]);
  assert.equal(galleryColumns(0).cols, 1);
});

function parseRules(css) {
  const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [];
  for (const m of stripped.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const decls = m[2]
      .split(';')
      .map((d) => d.trim())
      .filter(Boolean)
      .map((d) => {
        const i = d.indexOf(':');
        return { prop: d.slice(0, i).trim().toLowerCase(), value: d.slice(i + 1).trim() };
      });
    rules.push({ selector: m[1].trim(), decls });
  }
  return rules;
}

test('help.css .help-gallery 规则：字号落阶、颜色全 var(--)、零动画、缩略框 contain 不裁切', () => {
  const css = readFileSync(join(HERE, '../src/pages/help/help.css'), 'utf8');
  const rules = parseRules(css).filter((r) => r.selector.includes('help-gallery'));
  assert.ok(rules.length >= 4, '未解析到 .help-gallery 相关规则');
  const colorProps = new Set(['color', 'background', 'background-color', 'border-color']);
  const seen = new Map();
  for (const { selector, decls } of rules) {
    for (const { prop, value } of decls) {
      assert.ok(!prop.startsWith('animation') && prop !== 'transition', `${selector}: 禁止 ${prop}`);
      if (prop === 'font-size') {
        const m = /^(\d+(?:\.\d+)?)px$/.exec(value);
        assert.ok(m && FONT_WHITELIST.has(Number(m[1])), `${selector}: font-size ${value} 不在合法字号阶`);
      }
      if (colorProps.has(prop)) {
        const v = value.replace(/\s*!important$/, '').trim();
        assert.ok(/^var\(--[A-Za-z0-9-]+\)$/.test(v), `${selector}: ${prop} 使用非 token 颜色「${value}」`);
      }
      seen.set(`${selector}|${prop}`, value);
    }
  }
  // 缩略框按 contain 完整呈现：宽高都 auto 且受 max 约束，不得出现 object-fit: cover 裁切
  assert.equal(seen.get('.help-gallery .help-gallery-thumb .ant-image-img|width'), 'auto');
  assert.equal(seen.get('.help-gallery .help-gallery-thumb .ant-image-img|max-width'), '100%');
  assert.equal(seen.get('.help-gallery .help-gallery-thumb .ant-image-img|max-height'), '100%');
  assert.ok(!/object-fit:\s*cover/.test(css.split('.help-gallery {')[1] || ''), '图库缩略框不得裁切（object-fit: cover）');
  // 图注 line-clamp 的底部留白归卡身（图注自带底 padding 会露出被截断的半行）
  assert.equal(seen.get('.help-gallery .help-gallery-item .help-figure-caption|padding'), '8px 10px 0');
  assert.ok(/\.help-gallery-item\s*\{[^}]*padding-bottom:\s*8px/.test(css), '图库卡须以 padding-bottom 承接图注底部留白');
  // 窄屏断点收为 2 列（变量 --help-gallery-cols-narrow）
  assert.ok(/@media \(max-width: 768px\)[\s\S]*?\.help-gallery\s*\{[^}]*--help-gallery-cols-narrow/.test(css), '缺窄屏 2 列断点');
});

// ── 集成核对：docs/help 中英文稿的归并段与 Markdown 结构同步 ──

function walkMd(dir, skip = new Set()) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      // zh 遍历跳过 en/ 英文覆写层（另起一遍按 en/ 目录为基核对）
      if (skip.has(name)) continue;
      out.push(...walkMd(p, skip));
    } else if (name.endsWith('.md')) out.push(p);
  }
  return out;
}

test('docs/help 图库命中清单（zh / en 同构；门面图相邻的截图对不成库）', () => {
  const expected = {
    'getting-started/01-quick-start.md': 0, // 门面图 + 截图：门面图截断，不成库
    'getting-started/02-concepts.md': 1, // 人工决策点两图
    'getting-started/23-first-spec-tutorial.md': 2, // 第 4 步两图 + 预期结果两图
    'getting-started/25-meet-the-agents.md': 0, // 截图 + 门面图：不成库
    'guides/08-dashboard.md': 2, // SPEC 详情两图 + 设置页三图
    'guides/21-playgroup-workstation.md': 1, // 四形态实况四图
  };
  for (const lang of ['', 'en/']) {
    const root = lang ? join(HELP_ROOT, 'en') : HELP_ROOT;
    // docDir 以实际取到的文档路径为基（英文稿带 en/ 前缀，图片写 ../../、门面图写 ../../diagrams/en/）
    const docDirOf = (rel) => lang + (rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/') + 1) : '');
    for (const p of walkMd(root, new Set(['en']))) {
      const rel = relative(root, p).split('\\').join('/');
      const g = findImageGalleries(readFileSync(p, 'utf8'), docDirOf(rel));
      const want = expected[rel] ?? 0;
      assert.equal(g.galleries.length, want, `${lang}${rel}: 图库数 ${g.galleries.length}（预期 ${want}）`);
    }
    // 21 篇四形态实况：恰一个 4 张图库（一行 4 张）
    const four = findImageGalleries(readFileSync(join(root, 'guides/21-playgroup-workstation.md'), 'utf8'), `${lang}guides/`);
    assert.equal(four.galleries[0]?.items.length, 4, `${lang}21-playgroup-workstation: 应为 4 张图库`);
    // 08 篇设置页三图：恰一个 3 张图库
    const dash = findImageGalleries(readFileSync(join(root, 'guides/08-dashboard.md'), 'utf8'), `${lang}guides/`);
    assert.deepEqual(dash.galleries.map((x) => x.items.length), [2, 3], `${lang}08-dashboard: 图库张数序列`);
  }
});
