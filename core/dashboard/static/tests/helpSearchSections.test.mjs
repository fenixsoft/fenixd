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
// code-review item 96bd0bbdcafe：围栏判定曾取前 3 字符等值判定闭合，4+ 反引号
// 围栏内的 ``` 行提前闭合、「```bash」带 info string 行被误判闭合——围栏内
// `#` 行被误提为标题、锚点与 DOM 错位。锁定 CommonMark 口径（同一字符、长度
// ≥开启长度、闭合行后仅空白）不回潮。
// code-review item 3669a02127f2：inlinePlainText 曾未剥离 `_x_`/`__x__` 下划线
// 强调（渲染侧剥标记），标题 slug 与 DOM id 失配。锁定下划线剥离 + 词内下划线
// 保持字面不回潮。
// code-review item fc23ee6043ce：inlinePlainText 曾先剥强调后剥行内代码标记，
// 代码 span 内的 `_x_` 被误剥——CommonMark 中 code span 内为字面量、渲染
// nodeText 保留原文，提取 slug 与 DOM id 失配。锁定「代码 span 先占位保护、
// 内部强调保持字面」不回潮。
// code-review item 0439bb2be1ce：sliceSections 的围栏/标题扫描已收敛至
// helpUtils.createHelpLineScanner 单一函数（与 extractHeadings 共用），index.tsx
// 不再保留行级判定副本；分界层级表达式随收敛改为 hm.level 形态，源码扫描断言
// 同步更新。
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
  '# Fenix Harness 部署手册',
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
  assert.match(text, /hm\.level === 2 \|\| hm\.level === 3/);
  // 上一轮收紧的 `<= 3` 误含 h1（length=1），不得回潮
  assert.doesNotMatch(text, /hm\.level <= 3/);
  // 0439bb2be1ce：行级扫描单一函数收敛，sliceSections 不再复制围栏/标题判定副本
  assert.match(readFileSync(join(STATIC_ROOT, 'src', 'pages', 'help', 'helpUtils.ts'), 'utf8'), /export function createHelpLineScanner/);
  assert.match(text, /createHelpLineScanner\(\)/);
  assert.doesNotMatch(text, /fenceMarker/);
});

test('围栏判定为 CommonMark 口径：长度不足闭合与带 info string 的 ``` 行不提前闭合（96bd0bbdcafe）', () => {
  // ① 4 反引号围栏内的 ``` 行（长度 < 开启长度）不是闭合：其后 `#` 行仍在围栏内
  const longFence = [
    '## Before',
    '',
    '````',
    '```',
    '# 围栏内伪标题（长度不足闭合，不得提取）',
    '````',
    '',
    '## After',
  ].join('\n');
  assert.deepEqual(
    extractTocHeadings(longFence).map((h) => h.text),
    ['Before', 'After'],
  );
  // ② 闭合围栏后只能有空白：「```bash」带 info string 的行不是合法闭合围栏
  const infoString = [
    '## Before',
    '',
    '```ts',
    'const a = 1;',
    '```bash',
    '# 围栏内伪标题（带 info string 不闭合，不得提取）',
    '```',
    '',
    '## After',
  ].join('\n');
  assert.deepEqual(
    extractTocHeadings(infoString).map((h) => h.text),
    ['Before', 'After'],
  );
});

test('inlinePlainText 剥离下划线强调：与渲染侧 nodeText（em/strong 剥标记）同口径（3669a02127f2）', () => {
  assert.equal(inlinePlainText('_foo_'), 'foo');
  assert.equal(inlinePlainText('__foo__'), 'foo');
  assert.equal(inlinePlainText('前 _中_ 后'), '前 中 后');
  // 词内下划线不构成强调（CommonMark）：渲染保持字面，slug 同样保留下划线
  assert.equal(inlinePlainText('foo_bar_baz'), 'foo_bar_baz');
  assert.equal(inlinePlainText('snake_case_name'), 'snake_case_name');
  // CJK 紧邻的词内 _ 同样失格（JS \w 不含 CJK，边界判定须 Unicode 感知）
  assert.equal(inlinePlainText('装_config_配'), '装_config_配');
});

test('inlinePlainText 行内代码 span 内强调保持字面：与渲染侧 nodeText（code span 保留原文）同口径（fc23ee6043ce）', () => {
  assert.equal(inlinePlainText('`_foo_`'), '_foo_');
  assert.equal(inlinePlainText('`__a_b__`'), '__a_b__');
  assert.equal(inlinePlainText('配置 `_run_id` 字段'), '配置 _run_id 字段');
  // span 外强调照常剥离，span 内不受影响
  assert.equal(inlinePlainText('_x_ 与 `_y_`'), 'x 与 _y_');
  // 代码 span 内的链接语法同样是字面量（渲染 nodeText 保留原样，非取锚文本）
  assert.equal(inlinePlainText('`[a](b)`'), '[a](b)');
});

test('inlinePlainText 对图片整段剔除：与渲染侧 nodeText（<img> 无文本子节点）同口径（3a7a34a88b16）', () => {
  assert.equal(inlinePlainText('![截图](images/x.png)'), '');
  assert.equal(inlinePlainText('部署 ![架构图](../images/arch.png) 步骤'), '部署  步骤');
  // 链接仍取锚文本（渲染侧 <a> 有文本子节点，口径不变）
  assert.equal(inlinePlainText('见 [配置参考](09-config.md) 一节'), '见 配置参考 一节');
});
