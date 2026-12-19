// 「壳先出、数据后填」回潮守卫（add-dashboard-shell-first-loading 3.4 / 6.1）。
// 两道守卫入库：SSR 行为级直测（detail=null 渲染详情页组件）+ 源码结构级正则
// （best-effort；行为级 web 场景为准，见设计 D4）。
// 运行：cd core/dashboard/static && node --test tests/shellFirstLoadingGuard.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadSsrBundle } from './fixtures/ssrBundle.mjs';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => readFileSync(join(ROOT, p), 'utf-8');
const lineOf = (src, idx) => src.slice(0, idx).split('\n').length;

/** 从 start（开括号下标）做括号配平，返回闭括号下标；失配返回 -1。 */
function matchBracket(src, start, openCh, closeCh) {
  let depth = 0;
  for (let i = start; i < src.length; i++) {
    const ch = src[i];
    if (ch === openCh) depth++;
    else if (ch === closeCh) {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}
const matchBrace = (src, start) => matchBracket(src, start, '{', '}');
const matchParen = (src, start) => matchBracket(src, start, '(', ')');

// ── Guard 1：整页 Spin 门回潮检测（源码结构级）──────────────────────────
// 页面组件主体（src/pages/*/index.tsx + src/pages/projects/detail.tsx）内禁止
// 「if (loading…) 块内直接 return ( 一个不含 Skeleton/PageSkeleton 的 Spin」
// ——数据未到不再允许整页/整块 Spin 早退（D2 规则 1；占位以 data===null 为
// 键、loading 只作内联提示）。best-effort 正则（嵌套分支以骨架/Spin 内容判定，
// 不做完整 AST）。

const PAGE_FILES = [
  'src/pages/activities/index.tsx',
  'src/pages/command-center/index.tsx',
  'src/pages/help/index.tsx',
  'src/pages/overview/index.tsx',
  'src/pages/projects/index.tsx',
  'src/pages/settings/index.tsx',
  'src/pages/projects/detail.tsx',
];

/** 提取 return ( … ) 的 JSX 源文；失配时退回余文（best-effort）。 */
function returnJsxOf(block, retMatch) {
  const open = block.indexOf('(', retMatch.index);
  if (open < 0) return block.slice(retMatch.index);
  const close = matchParen(block, open);
  return block.slice(open, close >= 0 ? close + 1 : undefined);
}

function loadingSpinGateViolations(src) {
  const violations = [];
  // 形态 A：if (loading…) { … return ( … ) … }
  const braced = /if\s*\(\s*loading[^()\n]*\)\s*\{/g;
  let m;
  while ((m = braced.exec(src))) {
    const openBrace = src.indexOf('{', m.index);
    const closeBrace = matchBrace(src, openBrace);
    if (closeBrace < 0) break;
    const block = src.slice(openBrace, closeBrace + 1);
    const ret = /return\s*\(/.exec(block);
    if (!ret) continue;
    const jsx = returnJsxOf(block, ret);
    if (/<Spin/.test(jsx) && !/Skeleton/.test(jsx)) {
      violations.push(`${lineOf(src, m.index)}（braced）`);
    }
  }
  // 形态 B：if (loading…) return ( … );（无花括号单语句）
  const bare = /if\s*\(\s*loading[^()\n]*\)\s*return\s*\(/g;
  while ((m = bare.exec(src))) {
    const jsx = returnJsxOf(src, m);
    if (/<Spin/.test(jsx) && !/Skeleton/.test(jsx)) {
      violations.push(`${lineOf(src, m.index)}（bare）`);
    }
  }
  return violations;
}

test('Guard：页面组件主体无「if(loading) 直接 return Spin」整页门', () => {
  const problems = [];
  for (const f of PAGE_FILES) {
    for (const v of loadingSpinGateViolations(read(f))) {
      problems.push(`${f}:${v}`);
    }
  }
  assert.deepEqual(problems, [], `发现整页 Spin 门回潮：\n${problems.join('\n')}`);
});

// ── Guard 2：Skeleton 静态形态（MUST NOT active）──────────────────────────
// PageSkeleton.tsx 与全部 src/pages/**/*.tsx 中 <Skeleton（含 .Avatar/.Button
// 等子元素）不带 active（DESIGN.md 静态渲染红线；antd 仅 active 为真时挂
// -active 动效类）。帮助页三处存量 <Skeleton active> 为 proposal Open Questions
// 登记的存量偏离、本期零改动，以静态豁免清单（文件 + 行号）排除；清单外新增
// 用点即守卫失败（行号漂移同样失败——更新清单须同步评估是否引入了新偏离）。

const SKELETON_SCAN_ROOTS = ['src/pages', 'src/components/PageSkeleton.tsx'];
const SKELETON_ACTIVE_EXEMPT = {
  // 行号随打回修复轮 R2 图注 intl 化（buildHelpComponents 增 formatMessage 形参、
  // figureCaption 改 intl 接线）整体下移 6 行：1241/1258/1279 → 1247/1264/1285；
  // 2026-12-19 连续截图图库（HelpGallery 组件 + p 组件图库拦截 + helpGallery 导入）
  // 整体下移 64 行：1247/1264/1285 → 1311/1328/1349（三处仍为清单 / 单篇 / 未就绪
  // 三个加载态骨架，图库自身零 Skeleton）
  'src/pages/help/index.tsx': [1311, 1328, 1349],
};

function* walkFiles(dir, ext) {
  for (const name of readdirSync(join(ROOT, dir))) {
    const rel = `${dir}/${name}`;
    const st = statSync(join(ROOT, rel));
    if (st.isDirectory()) yield* walkFiles(rel, ext);
    else if (name.endsWith(ext)) yield rel;
  }
}

test('Guard：<Skeleton> 静态形态——active 仅限帮助页豁免清单', () => {
  const problems = [];
  for (const root of SKELETON_SCAN_ROOTS) {
    const files = statSync(join(ROOT, root)).isDirectory()
      ? [...walkFiles(root, '.tsx')]
      : [root];
    for (const f of files) {
      const src = read(f);
      const lines = src.split('\n');
      const hits = [];
      lines.forEach((ln, i) => {
        if (/<Skeleton(\.[A-Za-z]+)?[^>]*\bactive\b/.test(ln)) {
          hits.push(i + 1);
        }
      });
      const exempt = SKELETON_ACTIVE_EXEMPT[f] ?? [];
      for (const h of hits) {
        if (!exempt.includes(h)) problems.push(`${f}:${h}`);
      }
    }
  }
  assert.deepEqual(problems, [], `发现豁免清单外的 <Skeleton active> 用点：\n${problems.join('\n')}`);
});

// ── Guard 3：详情页挂载期不再拉取全量摘要 ─────────────────────────────
// detail.tsx 内 getSpecs( 调用 MUST NOT 出现在 useEffect 体内（D3.1 按需化：
// 下拉数据经 specSwitchCache 首次展开时拉取，调用点在 useCallback 的
// loadSpecSwitchList——挂载期 effect 拉取回潮即守卫失败）。

test('Guard：detail.tsx 的 getSpecs( 不在 useEffect 体内', () => {
  const src = read('src/pages/projects/detail.tsx');
  const problems = [];
  const re = /useEffect\s*\(/g;
  let m;
  while ((m = re.exec(src))) {
    const open = src.indexOf('(', m.index);
    const close = matchParen(src, open);
    if (close < 0) break;
    if (src.slice(open, close + 1).includes('getSpecs(')) {
      problems.push(lineOf(src, m.index));
    }
  }
  assert.deepEqual(problems, [], `getSpecs( 回潮进 useEffect：${problems.join(', ')}`);
});

// ── Guard 4：指挥中心 ScreenLoading 三处调用带 variant ────────────────────
// 整屏 Spin 占位退役后，ScreenLoading MUST 以屏别变体渲染「屏幕框架 + 卡片
// 骨架」（4.3）；新增调用不带 variant 会静默落到 org 兜底形态——逐调用点钉住。

const SCREEN_LOADING_CALLERS = [
  'src/pages/command-center/OrgGrid.tsx',
  'src/pages/command-center/PipelineBoard.tsx',
  'src/pages/command-center/ExecutionLedger.tsx',
];

test('Guard：指挥中心 ScreenLoading 调用均带 variant', () => {
  const problems = [];
  for (const f of SCREEN_LOADING_CALLERS) {
    const src = read(f);
    const calls = [...src.matchAll(/<ScreenLoading\b[^>]*>/g)].map((mm) => mm[0]);
    if (calls.length !== 1) problems.push(`${f}: 期望恰 1 处调用，实为 ${calls.length}`);
    for (const c of calls) {
      if (!/variant=/.test(c)) problems.push(`${f}: ${c.trim()}`);
    }
  }
  assert.deepEqual(problems, [], `ScreenLoading variant 缺失：\n${problems.join('\n')}`);
});

// ── 3.4：SSR 直测——detail=null 渲染详情页（壳先出槽级骨架）─────────────
// 以 detail=null 首帧渲染详情页组件（mock 路由参数 demo-project/demo-spec 与
// services 桩，见 fixtures/ssrBundle.mjs）：断言渲染不抛错、输出含 antd 骨架
// 类名（静态形态、无 -active 动效类）、不含 ant-spin（整页 Spin 门退役）与
// 「暂无」假空态文案。

test('SSR：detail=null 渲染详情页——骨架先出、无 Spin 门、无假空态', async () => {
  const { default: SpecDetailPage } = await loadSsrBundle({
    entry: 'src/pages/projects/detail.tsx',
    tmpName: 'shell-first-loading-detail',
  });
  const React = (await import('react')).default;
  const { renderToString } = await import('react-dom/server');
  let html;
  let renderError = null;
  try {
    html = renderToString(React.createElement(SpecDetailPage));
  } catch (e) {
    renderError = e;
  }
  assert.equal(renderError, null, `detail=null 渲染抛错：${renderError?.stack || renderError}`);
  // 页面主体照常挂载（spec-detail-page 壳挂点；标题栏经 PageTitleBar 注册槽
  // 落 ProLayout 顶栏，SSR 裸渲染不含该槽——「标题栏照常」由 8.1 行为探针承载）
  assert.ok(html.includes('spec-detail-page'), '页面主体壳未挂载');
  // 数据区为骨架（antd Skeleton 类名）
  assert.ok(html.includes('ant-skeleton'), '未渲染骨架占位');
  assert.ok(!html.includes('ant-skeleton-active'), '骨架携带动效类（active 形态回潮）');
  // 无整页 Spin 门
  assert.ok(!html.includes('ant-spin'), '渲染输出含 ant-spin（整页 Spin 门回潮）');
  // 无假空态文案（「暂无」族空态为数据已到语义，占位期不得出现）
  assert.ok(!html.includes('暂无'), '渲染输出含「暂无」假空态文案');
});
