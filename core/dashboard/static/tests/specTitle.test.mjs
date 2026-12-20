// SPEC 标题双语选择（add-locale-driven-artifacts-and-titles 4.4）行为契约。
//
// 标题以 title / title_en 两字段落盘、/api/specs 原样下发两键，展示侧按界面
// 语言档选择；本测试钉死：
//   1. 英文界面取英文标题、中文界面取中文标题；
//   2. 当前语言标题缺失回退另一语言（有一种就显示）；
//   3. 两种标题皆空返回空串（调用方不渲染副标题行，主行已显示 spec name）；
//   4. null/undefined 字段与结构体安全；
//   5. 搜索文本同时覆盖中英文标题。
// 运行：cd core/dashboard/static && node --test tests/specTitle.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  isEnglishLocale,
  pickSpecTitle,
  specTitleSearchText,
} from '../src/utils/specTitle.ts';

const bilingual = { title: '知识收件箱回填管线', title_en: 'Knowledge inbox backfill pipeline' };

test('英文界面取英文标题、中文界面取中文标题', () => {
  assert.equal(pickSpecTitle(bilingual, 'add-knowledge-inbox', 'en-US'), 'Knowledge inbox backfill pipeline');
  assert.equal(pickSpecTitle(bilingual, 'add-knowledge-inbox', 'zh-CN'), '知识收件箱回填管线');
  // en 前缀宽面判定（en-GB 等地区变体同样落英文档）
  assert.equal(pickSpecTitle(bilingual, 'add-knowledge-inbox', 'en-GB'), 'Knowledge inbox backfill pipeline');
  assert.equal(isEnglishLocale('en-US'), true);
  assert.equal(isEnglishLocale('zh-CN'), false);
  assert.equal(isEnglishLocale(undefined), false);
});

test('当前语言标题缺失回退另一语言', () => {
  // 英文标题缺失：英文界面回退中文标题
  assert.equal(pickSpecTitle({ title: '知识收件箱回填管线' }, 'n', 'en-US'), '知识收件箱回填管线');
  assert.equal(pickSpecTitle({ title: '知识收件箱回填管线', title_en: '' }, 'n', 'en-US'), '知识收件箱回填管线');
  // 中文标题缺失：中文界面回退英文标题
  assert.equal(pickSpecTitle({ title_en: 'English title' }, 'n', 'zh-CN'), 'English title');
  assert.equal(pickSpecTitle({ title: '', title_en: 'English title' }, 'n', 'zh-CN'), 'English title');
});

test('两种标题皆空返回空串（调用方不渲染副标题行）', () => {
  assert.equal(pickSpecTitle({}, 'spec-name', 'zh-CN'), '');
  assert.equal(pickSpecTitle({ title: '', title_en: '  ' }, 'spec-name', 'en-US'), '');
  assert.equal(pickSpecTitle(undefined, 'spec-name', 'en-US'), '');
  assert.equal(pickSpecTitle(null, 'spec-name', 'zh-CN'), '');
  // null 字段形态（后端键不缺位但值为 null）安全
  assert.equal(pickSpecTitle({ title: null, title_en: null }, 'spec-name', 'zh-CN'), '');
  // 非字符串形态（.spec.yaml 快照被人工直写成数字等）安全，按空串处理（与 pickProjectDescription 同款守卫）
  assert.equal(pickSpecTitle({ title: 123, title_en: null }, 'spec-name', 'zh-CN'), '');
  assert.equal(pickSpecTitle({ title: {}, title_en: 456 }, 'spec-name', 'en-US'), '');
  assert.equal(pickSpecTitle({ title: 123, title_en: 'English title' }, 'spec-name', 'en-US'), 'English title');
});

test('首尾空白裁剪后判定', () => {
  assert.equal(pickSpecTitle({ title: '  中文标题  ', title_en: ' \n ' }, 'n', 'zh-CN'), '中文标题');
  assert.equal(pickSpecTitle({ title: 'zh', title_en: ' en ' }, 'n', 'en-US'), 'en');
});

test('搜索文本同时覆盖中英文标题', () => {
  const text = specTitleSearchText(bilingual);
  assert.equal(text, '知识收件箱回填管线 knowledge inbox backfill pipeline');
  assert.ok(text.includes('inbox'));
  assert.ok(text.includes('收件箱'));
  assert.equal(specTitleSearchText(undefined), ' ');
  assert.equal(specTitleSearchText({ title: null, title_en: null }), ' ');
});
