// SPEC 中文标题副标题测试（add-spec-chinese-title 任务 2.4）。
// 零依赖 node:test（同 qualityGates.test.mjs 习语：纯逻辑直测 + 源码扫描钉
// JSX 接线；渲染行为由 npm run build 与浏览器冒烟覆盖）。
//
// 覆盖：
// - specKeywordHit 匹配语义（英文名 OR 中文标题、大小写不敏感、无标题退化、
//   空关键词恒过）；
// - v1 list.tsx 名称列副标题接线：有 title 渲染守卫、无 title 不渲染（falsy
//   三元）、次级视觉（字号/色/单行省略）、副标题在 Why 悬浮 Popover 之外不
//   承载交互、树形缩进对齐（副标题与主行同单元格同包裹层，桌面表格消费
//   SpecNameCell——移动卡片经 add-spec-list-mobile-style 改自绘磁贴卡不再
//   共用，新卡结构锚独立钉住）；
// - SpecSummary 类型透传字段；
// - 详情标题栏中文标题下方行（add-spec-subtitle-and-row-click 任务 1.1/1.3
//   原 subtitle 槽形态经 2026-11-06 用户指令「中文标题放在英文标题下方」改版
//   收进 richTitle 内部）：详情页零 subtitle 槽、块级第二行次级视觉（字号/
//   色/单行省略）、移动端页级 gate、SpecDetail 类型透传。
// （v2 projectDetail/specDetail 两节与 combineSpecSubtitle 四分支测试随 v2
//   界面域 2026-11-07 退役删除——消费方页面已不存在。）
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { specKeywordHit } from '../src/pages/projects/specTitle.ts';

const STATIC_ROOT = join(import.meta.dirname, '..');
const readSrc = (rel) => readFileSync(join(STATIC_ROOT, rel), 'utf-8');

// ── specKeywordHit：id/name 关系下标题参与匹配的唯一例外 ──────────────

test('英文名命中保留（既有行为不变）', () => {
  assert.equal(specKeywordHit('add-knowledge-inbox-pipeline', '知识收件箱回填管线', 'inbox'), true);
  assert.equal(specKeywordHit('add-foo', null, 'foo'), true);
});

test('中文标题命中保留（英文名不含关键词）', () => {
  assert.equal(specKeywordHit('add-knowledge-inbox-pipeline', '知识收件箱回填管线', '收件箱'), true);
  assert.equal(specKeywordHit('add-foo', '知识收件箱回填管线', '回填'), true);
});

test('大小写不敏感：标题含拉丁字符时同样折小写匹配', () => {
  assert.equal(specKeywordHit('add-foo', 'Dashboard 优化体验', 'dashboard'), true);
  assert.equal(specKeywordHit('add-foo', 'Dashboard 优化体验', 'DASHBOARD'), true);
});

test('双不命中剔除；无标题退化仅英文名参与', () => {
  assert.equal(specKeywordHit('add-foo', '知识收件箱回填管线', 'zzz'), false);
  assert.equal(specKeywordHit('add-foo', null, '收件箱'), false);
  assert.equal(specKeywordHit('add-foo', undefined, '收件箱'), false);
  assert.equal(specKeywordHit('add-foo', '', '收件箱'), false);
});

test('空关键词不过滤（恒保留）', () => {
  assert.equal(specKeywordHit('add-foo', null, ''), true);
  assert.equal(specKeywordHit('add-foo', '标题', ''), true);
});

// ── v1 list.tsx：名称列副标题接线 ────────────────────────────────────

const listSrc = readSrc('src/pages/projects/list.tsx');

test('v1 SpecNameCell：有标题渲染副标题（pickSpecTitle 选择 + 次级视觉单行省略）', () => {
  // add-locale-driven-artifacts-and-titles 4.2：副标题守卫从 record.title 三元
  // 改为 pickSpecTitle 结果（双语按界面语言选择，双缺失空串不渲染）
  assert.ok(listSrc.includes("import { pickSpecTitle, specTitleSearchText } from '@/utils/specTitle';"), '应从 utils/specTitle 单源导入双语选择与搜索文本');
  assert.ok(listSrc.includes('{subtitle ? ('), 'SpecNameCell 应以 pickSpecTitle 结果三元守卫副标题渲染');
  assert.ok(listSrc.includes('const subtitle = pickSpecTitle(record, record.name, intl.locale);'), '副标题文本应经 pickSpecTitle 按界面语言选择');
  assert.ok(listSrc.includes('className="spec-title-sub"'), '副标题应有稳定类名锚');
  // 次级视觉：12px（主行 16px）+ tertiary 文字色 + 单行省略三件套
  const block = listSrc.slice(listSrc.indexOf('spec-title-sub') - 200, listSrc.indexOf('spec-title-sub') + 500);
  assert.ok(block.includes('fontSize: 12'), '副标题字号应小于主行（12px < 16px）');
  assert.ok(block.includes('token.colorTextTertiary'), '副标题应为 tertiary 文字色');
  assert.ok(block.includes("textOverflow: 'ellipsis'"), '副标题应单行省略');
  assert.ok(block.includes("whiteSpace: 'nowrap'"), '副标题应不换行');
});

test('v1 副标题在 Why 悬浮 Popover 之外（不承载点击/悬停交互）', () => {
  // 先切出 SpecNameCell 区域再定位（文件后部还有验证列 Popover，不可全文件搜索）
  const cellStart = listSrc.indexOf('function SpecNameCell(');
  const cellEnd = listSrc.indexOf('// ── 验证列悬浮提示');
  const cell = listSrc.slice(cellStart, cellEnd);
  const popoverEnd = cell.indexOf('</Popover>');
  const subStart = cell.indexOf('{subtitle ? (');
  assert.ok(popoverEnd > 0 && subStart > popoverEnd, '副标题渲染应位于 </Popover> 之后（Why 悬浮仅挂主行 span）');
});

test('v1 树形缩进对齐：副标题与主行同包裹层，桌面表格消费 SpecNameCell（缩进随单元格）', () => {
  const cellStart = listSrc.indexOf('function SpecNameCell(');
  const cellEnd = listSrc.indexOf('// ── 验证列悬浮提示');
  const cell = listSrc.slice(cellStart, cellEnd);
  assert.ok(cell.includes('{ minWidth: 0 }'), '主行+副标题应共用 minWidth:0 包裹层（缩进随单元格）');
  assert.ok(cell.includes('<div style={{ minWidth: 0 }}>'), '包裹层应在 SpecNameCell 内');
  // add-spec-list-mobile-style 3.1：移动卡片改自绘磁贴卡不再共用 SpecNameCell
  // （桌面列恰 1 处消费，桌面缩进随单元格语义不变）
  const uses = [...listSrc.matchAll(/<SpecNameCell project=\{project\} record=\{record\}( dense)? \/>/g)].length;
  assert.equal(uses, 1, `桌面表格列应恰 1 处消费 SpecNameCell（实际 ${uses} 处）`);
});

// ── v1 移动卡片结构锚（add-spec-list-mobile-style 3.1 改钉：移动卡自绘磁贴
// 卡逐区块钉住——英文名主行/中文标题次行/胶囊行/树形缩进 └ + 26px）──

function mobileCardBlock(src) {
  const cardStart = src.indexOf('data-testid="spec-mobile-card"');
  assert.ok(cardStart > 0, '移动卡应有 spec-mobile-card 稳定锚（整卡点击面）');
  // 主行/次行/胶囊行三区块都位于阶段进度区之前，以进度区类名前缀收口
  return src.slice(cardStart, src.indexOf('spec-card-progress', cardStart));
}

test('v1 移动卡片：英文名主行 14px/600 单行省略，└ 前缀灰符随 fix-* 树层级', () => {
  const block = mobileCardBlock(listSrc);
  assert.ok(block.includes('className="spec-card-name"'), '英文名主行应有 spec-card-name 稳定锚');
  assert.ok(block.includes('fontWeight: 600'), '主行应 600 半粗（14px/600）');
  assert.ok(block.includes("textOverflow: 'ellipsis'") && block.includes("whiteSpace: 'nowrap'"), '主行应单行省略');
  assert.ok(block.includes('└'), 'fix-* 子卡应有 └ 前缀灰符');
  assert.ok(block.includes('level > 0 ? 26 : 14'), 'fix-* 子卡应缩进 26px（根卡 14px，buildTree 树形层级透传）');
});

test('v1 移动卡片：标题次行 12px 次级单行省略，pickSpecTitle 双缺失不渲染（缺失=无该行）', () => {
  const block = mobileCardBlock(listSrc);
  // add-locale-driven-artifacts-and-titles 4.2：次行守卫从 record.title 三元
  // 改为 pickSpecTitle 结果（双语按界面语言选择，双缺失空串不渲染）
  assert.ok(block.includes('{pickSpecTitle(record, record.name, intl.locale) ? ('), '标题次行应以 pickSpecTitle 结果三元守卫渲染');
  const cnAt = block.indexOf('className="spec-card-cn"');
  assert.ok(cnAt > 0, '标题次行应有 spec-card-cn 稳定锚');
  const cnBlock = block.slice(cnAt, cnAt + 400);
  assert.ok(cnBlock.includes('fontSize: 12'), '次行字号应次级（12px）');
  assert.ok(cnBlock.includes("textOverflow: 'ellipsis'") && cnBlock.includes("whiteSpace: 'nowrap'"), '次行应单行省略');
});

test('v1 移动卡片：语义胶囊行（状态 dot 胶囊/等待组 pill/模式 ModePill 单源/⋮ 更多 32px 触控）', () => {
  const block = mobileCardBlock(listSrc);
  assert.ok(block.includes('className="spec-card-pills"'), '胶囊行应有 spec-card-pills 稳定锚');
  assert.ok(block.includes('<Pill tone={m.tone} dot>'), '状态胶囊应 tone 色对带色点（999 软底）');
  assert.ok(block.includes('<StatusWaitGroup record={record} pill />'), '等待标记应灰软底 pill 形态');
  assert.ok(block.includes('<ModePill mode={record.mode} />'), '模式应走 ModePill 单源（与桌面模式列同源）');
  assert.ok(block.includes("aria-label={t('projects.list.moreActions')}") && block.includes('minWidth: 32, height: 32'), '⋮ 更多应 32px 触控目标（aria 经 intl id projects.list.moreActions）');
});

test('v1 移动卡片：整卡点击进详情（specDetailPath 单源），⋮ 菜单/清除按钮 stopPropagation 不被吞', () => {
  const cardStart = listSrc.indexOf('data-testid="spec-mobile-card"');
  // List.Item 开标签属性序列整体切出：从 <List.Item 到紧随 onClick 的 style={{
  // 为止（按锚点切片而非固定字符窗——948ea55e8 加 onKeyDown 键盘进详情后
  // onClick 距 data-testid 已 500+ 字符，固定 400 窗会把真在的 onClick 切出窗外
  // 误报；属性序列有多长不应影响判定）
  const itemBlock = listSrc.slice(listSrc.lastIndexOf('<List.Item', cardStart), listSrc.indexOf('style={{', cardStart));
  assert.ok(itemBlock.includes('onClick={() => history.push(specDetailPath(project, record.name))}'), '整卡点击应经 specDetailPath 单源跳详情');
  // 键盘可达（Enter/Space）与点击同落 specDetailPath 单源（onClick + onKeyDown 两处）
  assert.ok(itemBlock.includes("if (e.key === 'Enter' || e.key === ' ')"), '整卡应响应 Enter/Space 键盘进详情');
  assert.equal(itemBlock.split('specDetailPath(project, record.name)').length - 1, 2, 'onClick 与 onKeyDown 应各走一次 specDetailPath 单源');
  const pillsAt = listSrc.indexOf('className="spec-card-pills"', cardStart);
  const pillsBlock = listSrc.slice(pillsAt, listSrc.indexOf('spec-card-progress', pillsAt));
  assert.ok(pillsBlock.includes('stopPropagation'), '行内交互（⋮ 菜单/清除）应 stopPropagation 不被整卡点击吞并');
});

test('v1 名称关键字过滤经 specKeywordHit 单源（标题命中）', () => {
  assert.ok(listSrc.includes("import { specKeywordHit } from './specTitle';"), '应从 specTitle 单源导入');
  // add-locale-driven-artifacts-and-titles 4.3：匹配文本 = spec +
  // specTitleSearchText（两种标题拼接），另一语言标题同样命中
  assert.ok(listSrc.includes('specKeywordHit(s.name, specTitleSearchText(s), kw)'), '过滤应命中英文名 OR 两种标题');
  assert.ok(!listSrc.includes('!s.name.toLowerCase().includes(kw)'), '裸英文名包含匹配应已被单源替换');
});

// ── SpecSummary 类型透传 ─────────────────────────────────────────────

test('SpecSummary 增加 title 可空类型（数据源注释标注 id/name 关系）', () => {
  const svc = readSrc('src/services/dashboard.ts');
  assert.ok(svc.includes('title?: string | null;'), 'SpecSummary 应含 title?: string | null');
  assert.ok(svc.includes('add-spec-chinese-title'), '类型注释应标注能力来源与 id/name 关系');
});

// ── v1 detail.tsx：详情标题栏中文标题下方行（2026-11-06 用户指令「中文标题
// 放在英文标题下方」改版；原 add-spec-subtitle-and-row-click 1.2 subtitle 槽
// 形态退役——下方行收进 richTitle 富节点内部，不经 subtitle 槽）──

const detailSrc = readSrc('src/pages/projects/detail.tsx');

test('v1 详情三处 PageTitleBar 声明零 subtitle 槽（中文标题已收进富标题下方行）', () => {
  const decls = [...detailSrc.matchAll(/<PageTitleBar[\s\S]*?\/>/g)].map((m) => m[0]);
  // 计数 4→3（add-dashboard-shell-first-loading 3.1）：整页 loading 早退分支
  // 已随「壳先出」模型退役（原参数缺失/loading/error/主内容四分支 → 三分支，
  // loading 态并入主内容分支的槽级骨架渲染）
  assert.equal(decls.length, 3, 'detail.tsx 应恰有三处 PageTitleBar 声明（参数缺失/首载失败/主内容）');
  assert.equal(detailSrc.includes('subtitle='), false, '不应再经 subtitle 槽声明中文标题（槽位行尾跟随非详情形态）');
});

test('v1 详情标题下方行：richTitle 内块级第二行（pickSpecTitle 选择 + 次级视觉单行省略 + 移动端 gate + 缺失容错）', () => {
  // add-locale-driven-artifacts-and-titles 4.2：下方行守卫从 detail?.title
  // 改为 pickSpecTitle 结果（双语按界面语言选择，双缺失空串不渲染）
  assert.ok(detailSrc.includes("import { pickSpecTitle } from '@/utils/specTitle';"), '应从 utils/specTitle 单源导入双语选择');
  const at = detailSrc.indexOf('{!isMobile && detailTitle ? (');
  assert.ok(at > 0, '标题下方行应以 !isMobile + pickSpecTitle 结果双条件守卫渲染');
  const block = detailSrc.slice(at, detailSrc.indexOf(') : null}', at) + 8);
  assert.ok(block.includes("display: 'block'"), '下方行应为块级第二行');
  assert.ok(block.includes('fontSize: 12'), '下方行字号应次级（12px）');
  assert.ok(block.includes('token.colorTextTertiary'), '下方行应为 tertiary 文字色');
  assert.ok(block.includes("textOverflow: 'ellipsis'"), '下方行应单行省略');
  assert.ok(block.includes("whiteSpace: 'nowrap'"), '下方行应不换行');
  assert.ok(detailSrc.includes('const detailTitle = pickSpecTitle(detail, spec, intl.locale);'), '下方行数据源应为 pickSpecTitle 按界面语言选择的结果');
});

// ── SpecDetail 类型透传 ─────────────────────────────────────────────

test('SpecDetail 增加 title 可空类型（注释标注 id/name 关系与详情 API 透传来源）', () => {
  const svc = readSrc('src/services/dashboard.ts');
  const start = svc.indexOf('export interface SpecDetail');
  const iface = svc.slice(start, svc.indexOf('\n}', start));
  assert.ok(iface.includes('title?: string | null;'), 'SpecDetail 应含 title?: string | null');
  assert.ok(iface.includes('add-spec-subtitle-and-row-click'), '字段注释应标注能力来源');
  assert.ok(iface.includes('/api/specs/<spec>'), '字段注释应标注详情 API 透传来源');
});
