// help 搜索索引切片（sliceSections）与 TOC 收录序一致性 + 标题取文口径守卫。
//
// code-review item 2a04b2395aec：sliceSections 分界层级曾写成 `hm[1].length
// <= 3`（h1 亦命中），而下方消费的 headings 来自 extractTocHeadings（只收
// h2/h3）——全部帮助文档首行都是 h1 主标题，首个 h1 吃掉 headings[0]，其后
// 所有小节的 title/anchor 整体后错一位、尾部小节整体丢弃。锁定「恰好 h2/h3」
// 不回潮（9fed2f12cae3 上一轮收紧的漏网之鱼）。
// code-review item 3a7a34a88b16：inlinePlainText 曾把 ![alt](x) 替换为锚文本
// alt，而渲染侧 img 组件产出无 children 的 <img>、nodeText 取空串——含图片
// 标题两侧 slug 失配、TOC/搜索锚点与 DOM id 错位。锁定「图片整段剔除」不回潮。
//
// sliceSections 在 index.tsx（含 JSX，node 原生 type-stripping 无法加载
// .tsx），index.tsx 侧按 helpPageScroll.test.mjs 习语做源码扫描锁定分界条件
// 表达式；行为侧以 helpUtils.ts 真实逻辑锁定消费前提与取文口径（同
// agentModels.test.mjs 习语）。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { extractTocHeadings, inlinePlainText } from '../src/pages/help/helpUtils.ts';

const STATIC_ROOT = join(import.meta.dirname, '..');
const readHelpPage = () => readFileSync(join(STATIC_ROOT, 'src', 'pages', 'help', 'index.tsx'), 'utf8');

// 含 h1 首行（全部帮助文档的真实形态）+ h4 干扰项的样例文档
const H1_FIRST_DOC = [
  '# fenixd 部署手册',
  '',
  'intro 正文（不属于任何小节）',
  '',
  '## Install',
  '',
  'install 正文',
  '',
  '### Config',
  '',
  'config 正文',
  '',
  '#### 深层细节',
  '',
  'h4 正文',
].join('\n');

test('extractTocHeadings 只收 h2/h3：h1 首行与 h4 不进收录序（sliceSections 消费前提）', () => {
  assert.deepEqual(
    extractTocHeadings(H1_FIRST_DOC).map((h) => [h.level, h.text, h.id]),
    [
      [2, 'Install', 'install'],
      [3, 'Config', 'config'],
    ],
  );
});

test('sliceSections 分界层级恰为 h2/h3：h1/h4-h6 不得消耗 headings 槽位（2a04b2395aec）', () => {
  const text = readHelpPage();
  assert.match(text, /hm\[1\]\.length === 2 \|\| hm\[1\]\.length === 3/);
  // 上一轮收紧的 `<= 3` 误含 h1（length=1），不得回潮
  assert.doesNotMatch(text, /hm\[1\]\.length <= 3/);
});

test('inlinePlainText 对图片整段剔除：与渲染侧 nodeText（<img> 无文本子节点）同口径（3a7a34a88b16）', () => {
  assert.equal(inlinePlainText('![截图](images/x.png)'), '');
  assert.equal(inlinePlainText('部署 ![架构图](../images/arch.png) 步骤'), '部署  步骤');
  // 链接仍取锚文本（渲染侧 <a> 有文本子节点，口径不变）
  assert.equal(inlinePlainText('见 [配置参考](09-config.md) 一节'), '见 配置参考 一节');
});
