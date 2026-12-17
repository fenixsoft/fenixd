// 项目简介双语选择（project-description-bilingual）行为契约。
//
// 摘要（/api/projects、/api/overview）原样下发 description（中文）与
// description_en（英文）两键，展示侧按界面语言档选择；本测试钉死：
//   1. 英文档优先英文、中文档优先中文；
//   2. 所选语言为空时回退另一语言（有一种就显示，不伪装「暂无简介」）；
//   3. 两语言皆空返回空串（调用方展示占位文案）；
//   4. null/undefined 字段与结构体安全；
//   5. 台账搜索文本同时覆盖中英文。
// 运行：cd core/dashboard/static && node --test tests/projectDescription.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  isEnglishLocale,
  pickProjectDescription,
  projectDescriptionSearchText,
} from '../src/utils/projectDescription.ts';

test('英文档优先英文、中文档优先中文', () => {
  const p = { description: '中文简介', description_en: 'English desc' };
  assert.equal(pickProjectDescription(p, 'en-US'), 'English desc');
  assert.equal(pickProjectDescription(p, 'zh-CN'), '中文简介');
  // en 前缀宽面判定（en-GB 等地区变体同样落英文档）
  assert.equal(pickProjectDescription(p, 'en-GB'), 'English desc');
  assert.equal(isEnglishLocale('en'), true);
  assert.equal(isEnglishLocale('zh-CN'), false);
  assert.equal(isEnglishLocale(undefined), false);
});

test('所选语言为空时回退另一语言', () => {
  // 仅中文：英文界面回退中文
  assert.equal(pickProjectDescription({ description: '中文简介' }, 'en-US'), '中文简介');
  assert.equal(pickProjectDescription({ description: '中文简介', description_en: '' }, 'en-US'), '中文简介');
  // 仅英文：中文界面回退英文
  assert.equal(pickProjectDescription({ description_en: 'English desc' }, 'zh-CN'), 'English desc');
  assert.equal(pickProjectDescription({ description: '', description_en: 'English desc' }, 'zh-CN'), 'English desc');
});

test('两语言皆空返回空串（调用方展示占位）', () => {
  assert.equal(pickProjectDescription({}, 'zh-CN'), '');
  assert.equal(pickProjectDescription({ description: '', description_en: '  ' }, 'en-US'), '');
  assert.equal(pickProjectDescription(undefined, 'en-US'), '');
  assert.equal(pickProjectDescription(null, 'zh-CN'), '');
  // null 字段形态（摘要降级行 / 旧后端缺键）安全
  assert.equal(pickProjectDescription({ description: null, description_en: null }, 'zh-CN'), '');
  // 非字符串形态（配置快照被写成数字等）安全，按空串处理（与 llmHealth.ts asTrimmedString 口径对齐）
  assert.equal(pickProjectDescription({ description: 123, description_en: null }, 'zh-CN'), '');
  assert.equal(pickProjectDescription({ description: '中文', description_en: 456 }, 'en-US'), '中文');
});

test('首尾空白裁剪后判定', () => {
  assert.equal(pickProjectDescription({ description: '  中文  ', description_en: ' \n ' }, 'en-US'), '中文');
  assert.equal(pickProjectDescription({ description: 'zh', description_en: ' en ' }, 'en-US'), 'en');
});

test('台账搜索文本同时覆盖中英文两键', () => {
  const p = { description: '桌面测试工位运行时', description_en: 'Desktop Test Workstation Runtime' };
  const text = projectDescriptionSearchText(p);
  assert.equal(text, '桌面测试工位运行时 desktop test workstation runtime');
  assert.ok(text.includes('workstation'));
  assert.ok(text.includes('工位'));
  assert.equal(projectDescriptionSearchText(undefined), ' ');
  assert.equal(projectDescriptionSearchText({ description: null, description_en: null }), ' ');
});
