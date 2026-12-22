// 项目/SPEC 深链 tab 题测试（2026-12-15 用户需求「网页 title 显示项目名与
// spec」）。零依赖 node:test（同 specRowClick.test.mjs 习语：纯逻辑直测 +
// 源码扫描钉 app.tsx 接线；渲染行为由 npm run build 与浏览器冒烟覆盖）。
//
// 覆盖：
// - projectPathTitle 组合口径：SPEC 列表（两段）`项目 · 项目词`、SPEC 详情
//   （三段）`spec · 项目`、encodeURIComponent 段解码、畸形 % 段回落原段、
//   /projects 根与更深 junk 路径返回 null（调用方回落页题目录键链路）；
// - app.tsx 接线：pageTitleRender 消费 projectPathTitle（命中组合、不命中
//   回落页题单词），「项目」页题键链路与菜单单源同键不变。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { projectPathTitle } from '../src/utils/tabTitle.ts';

const STATIC_ROOT = join(import.meta.dirname, '..');
const readApp = () => readFileSync(join(STATIC_ROOT, 'src', 'app.tsx'), 'utf-8');

// ── 纯逻辑直测 ───────────────────────────────────────────────────────

test('projectPathTitle：SPEC 列表两段 → 项目名 · 页题词', () => {
  assert.equal(projectPathTitle('/projects/fenix-harness', '项目'), 'fenix-harness · 项目');
  assert.equal(projectPathTitle('/projects/fenix-harness', 'Projects'), 'fenix-harness · Projects');
});

test('projectPathTitle：SPEC 详情三段 → spec · 项目名', () => {
  assert.equal(projectPathTitle('/projects/fenix-harness/add-iv-workstation-flavors', '项目'), 'add-iv-workstation-flavors · fenix-harness');
  assert.equal(projectPathTitle('/projects/ppt/evo-distill-retry-ledger-terminal-exit', 'Projects'), 'evo-distill-retry-ledger-terminal-exit · ppt');
});

test('projectPathTitle：encodeURIComponent 段解码，畸形 % 段回落原段', () => {
  assert.equal(projectPathTitle('/projects/foo%20bar/add-x', '项目'), 'add-x · foo bar');
  assert.equal(projectPathTitle('/projects/100%zz/add-x', '项目'), 'add-x · 100%zz');
});

test('projectPathTitle：非两/三段形态返回 null（/projects 根、更深 junk、非 /projects 前缀）', () => {
  assert.equal(projectPathTitle('/projects', '项目'), null);
  assert.equal(projectPathTitle('/projects/', '项目'), null);
  assert.equal(projectPathTitle('/projects/a/b/c', '项目'), null);
  assert.equal(projectPathTitle('/overview', '项目'), null);
  assert.equal(projectPathTitle('', '项目'), null);
});

// ── app.tsx 接线扫描 ────────────────────────────────────────────────

test('app.tsx pageTitleRender 消费 projectPathTitle：命中组合、不命中回落页题单词', () => {
  const app = readApp();
  assert.match(app, /import \{ projectPathTitle \} from '\.\/utils\/tabTitle';/);
  assert.match(
    app,
    /return projectPathTitle\(pathname, word\) \?\? word;/,
    'pageTitleRender 必须组合深链 tab 题，未命中回落页题单词',
  );
  // 「项目」页题键链路与菜单单源同键（add-framework-i18n-zh-en 3.1）不变
  assert.match(app, /if \(pathname\.startsWith\('\/projects'\)\) return 'menu\.projects';/);
});
