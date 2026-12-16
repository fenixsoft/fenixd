// 质量门禁渲染语义映射单元测试（add-quality-gates-visibility 任务 4.3 + 5.2）。
// 零依赖，node 原生 type-stripping 加载 .ts。
// 运行：cd core/dashboard/static && node --test tests/qualityGates.test.mjs
//
// 覆盖：
// - 4.3 状态→渲染语义映射：done 计数含 skipped、failed 归因展示、空态与不渲染
//   条件、未知 gate-id 容错不崩、ocr 车道三态映射呈现；
// - 5.2 gates 阶段渲染映射（phasePct/strokeColorFor/trailColorFor）+ impl/verify
//   渲染零回归断言。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  gateChecked,
  gateCounted,
  gateDesc,
  gateDetailI18n,
  gateDetailText,
  gateSuffix,
  gateTextColor,
  isGateI18nNode,
  normalizeGateItems,
  ocrJoinNote,
  renderGateI18n,
  shouldRenderGatesCard,
} from '../src/pages/projects/qualityGates.ts';
import {
  GATES_STROKE,
  GATES_TRAIL,
  phasePct,
  renderPercent,
  strokeColorFor,
  trailColorFor,
} from '../src/pages/projects/progressPhase.ts';

const gi = (status, extra = {}) => ({ id: 'full-suite', desc: '全量回归测试', status, ...extra });

// ── 4.3：done 计数含 skipped（gateCounted/gateChecked 同口径） ──────────

test('passed 与 skipped 计入完成度，其余三态不计入', () => {
  assert.equal(gateCounted(gi('passed')), true);
  assert.equal(gateCounted(gi('skipped')), true);
  assert.equal(gateCounted(gi('failed')), false);
  assert.equal(gateCounted(gi('running')), false);
  assert.equal(gateCounted(gi('pending')), false);
  assert.equal(gateCounted(gi('unknown')), false);
});

test('勾选视觉与计数同口径：skipped 勾选（已了结）', () => {
  assert.equal(gateChecked(gi('skipped')), true);
  assert.equal(gateChecked(gi('passed')), true);
  assert.equal(gateChecked(gi('pending')), false);
});

// ── 4.3：failed 归因展示 ─────────────────────────────────────────────

test('failed 红色文字 + detail 归因辅助文案', () => {
  const item = gi('failed', { detail: '交付物声明对账缺件' });
  assert.equal(gateTextColor(item), '#cf1322');
  assert.equal(gateDetailText(item), '交付物声明对账缺件');
});

test('failed 无 detail 时辅助文案为空串（不渲染占位）', () => {
  assert.equal(gateDetailText(gi('failed')), '');
});

test('pending/unknown 灰色；passed 无着色；passed detail 透传为辅助文案', () => {
  assert.equal(gateTextColor(gi('pending')), '#999');
  assert.equal(gateTextColor(gi('unknown')), '#999');
  assert.equal(gateTextColor(gi('passed')), undefined);
  assert.equal(
    gateDetailText(gi('passed', { detail: '审查完成：发现 2 条、处置 2 条' })),
    '审查完成：发现 2 条、处置 2 条',
  );
  assert.equal(gateDetailText(gi('passed', { detail: '通过 214，失败 0' })), '通过 214，失败 0');
});

test('running 不渲染 detail（状态由「进行中」后缀承载，detail 为同义文案）', () => {
  assert.equal(gateDetailText(gi('running', { detail: 'ocr 并行审查进行中' })), '');
});

// ── 4.3：状态后缀标识 ────────────────────────────────────────────────

test('running「进行中」/ skipped「不适用」/ unknown「无记录」后缀', () => {
  // i18n 修复轮 batch-P：gateSuffix 返回 intl 目录键（消费方 formatMessage 解析）
  assert.equal(gateSuffix(gi('running')), 'projects.qualityGates.suffixRunning');
  assert.equal(gateSuffix(gi('skipped')), 'projects.qualityGates.suffixSkipped');
  assert.equal(gateSuffix(gi('unknown')), 'projects.qualityGates.suffixUnknown');
  assert.equal(gateSuffix(gi('passed')), '');
  assert.equal(gateSuffix(gi('failed')), '');
  assert.equal(gateSuffix(gi('pending')), '');
});

// ── 4.3：空态与不渲染条件 ────────────────────────────────────────────

test('drafted/ready 且 exists=false 不渲染 Card', () => {
  assert.equal(shouldRenderGatesCard('drafted', false), false);
  assert.equal(shouldRenderGatesCard('ready', false), false);
});

test('drafted 但文件已可见（fast-track 提前落盘）仍渲染', () => {
  assert.equal(shouldRenderGatesCard('drafted', true), true);
});

test('其余状态 exists=false 恒渲染（空态兜底）', () => {
  assert.equal(shouldRenderGatesCard('implementing', false), true);
  assert.equal(shouldRenderGatesCard('testing', false), true);
  assert.equal(shouldRenderGatesCard('verified', false), true);
  assert.equal(shouldRenderGatesCard(null, false), true);
});

// ── 4.3：未知 gate-id / 异常形状容错不崩 ─────────────────────────────

test('items 非数组（null/undefined/对象）归一为空数组', () => {
  assert.deepEqual(normalizeGateItems(null), []);
  assert.deepEqual(normalizeGateItems(undefined), []);
  assert.deepEqual(normalizeGateItems({}), []);
});

test('未知 gate-id 原样保留，缺 desc 回退 id，缺 status 回退 unknown', () => {
  const out = normalizeGateItems([{ id: 'my-gate' }]);
  assert.equal(out.length, 1);
  assert.equal(out[0].id, 'my-gate');
  assert.equal(out[0].desc, 'my-gate');
  assert.equal(out[0].status, 'unknown');
  assert.equal(gateSuffix(out[0]), 'projects.qualityGates.suffixUnknown');
});

test('项非对象被剔除、null 项不崩', () => {
  const out = normalizeGateItems([null, 'x', 42, gi('passed')]);
  assert.equal(out.length, 1);
  assert.equal(out[0].status, 'passed');
});

test('detail 非字符串（后端异常形状）归一为字符串', () => {
  const out = normalizeGateItems([{ id: 'a', desc: 'b', status: 'failed', detail: { k: 1 } }]);
  assert.equal(out[0].detail, '[object Object]');
});

// ── 4.3：ocr 车道三态映射呈现 ────────────────────────────────────────
// 车道产物 running/completed/unavailable 由后端合成为 code-review 门
// running/passed/skipped；前端按六态语义呈现：

test('ocr 在飞：合成 running → 「进行中」标识，不计入完成度', () => {
  const item = { id: 'code-review', desc: 'ocr 代码审查与处置', status: 'running' };
  assert.equal(gateSuffix(item), 'projects.qualityGates.suffixRunning');
  assert.equal(gateCounted(item), false);
  assert.equal(gateChecked(item), false);
});

test('ocr completed：合成 passed → 勾选，发现/处置计数透传为辅助文案', () => {
  const item = {
    id: 'code-review',
    desc: 'ocr 代码审查与处置',
    status: 'passed',
    detail: '审查完成：发现 2 条、处置 2 条',
  };
  assert.equal(gateChecked(item), true);
  assert.equal(gateDetailText(item), '审查完成：发现 2 条、处置 2 条');
});

test('ocr unavailable：合成 skipped → 勾选+「不适用」，计入完成度（已了结而非未做）', () => {
  const item = {
    id: 'code-review',
    desc: 'ocr 代码审查与处置',
    status: 'skipped',
    detail: 'ocr 审查环境不可用',
  };
  assert.equal(gateChecked(item), true);
  assert.equal(gateSuffix(item), 'projects.qualityGates.suffixSkipped');
  assert.equal(gateCounted(item), true);
});

// ── 5.2：gates 阶段渲染映射 ──────────────────────────────────────────

test('gates 阶段 phasePct 用门禁完成度（gates_done/gates_total）', () => {
  assert.equal(
    phasePct({ progress_phase: 'gates', task_done: 0, task_total: 0, verify_done: 0, verify_total: 0, gates_done: 4, gates_total: 6 }),
    67,
  );
});

test('gates 阶段字段缺失回退 0/0 → 0%（不崩）', () => {
  assert.equal(
    phasePct({ progress_phase: 'gates', task_done: 3, task_total: 5, verify_done: 0, verify_total: 0 }),
    0,
  );
});

test('gates 阶段进度条门禁橙描边 + 淡橙底轨', () => {
  assert.equal(GATES_STROKE, '#fa8c16');
  assert.equal(strokeColorFor(false, false, true), '#fa8c16');
  assert.equal(trailColorFor(false, false, true), GATES_TRAIL);
  assert.equal(GATES_TRAIL, '#fff7e6');
});

test('gates 阶段门禁完成度计数文案含 skipped（4 + 2 skipped = 6/6）', () => {
  // 后端 done 含 skipped；前端 gates_done/gates_total 直读不二次加工
  const record = { progress_phase: 'gates', task_done: 9, task_total: 9, verify_done: 0, verify_total: 0, gates_done: 6, gates_total: 6 };
  assert.equal(phasePct(record), 100);
});

// ── ocr 收尾审查 finding#1 修补：renderPercent 具名函数（替代嵌套三元） ──

test('renderPercent：gates 分支走门禁完成度', () => {
  assert.equal(
    renderPercent({ progress_phase: 'gates', task_done: 9, task_total: 9, verify_done: 0, verify_total: 0, gates_done: 1, gates_total: 6 }, null),
    17,
  );
});

test('renderPercent：verify 分支 gen 出题进度封顶 100%', () => {
  const rec = { progress_phase: 'verify', task_done: 9, task_total: 9, verify_done: 0, verify_total: 0 };
  assert.equal(renderPercent(rec, { done: 3, total: 10 }), 30);
  assert.equal(renderPercent(rec, { done: 99, total: 10 }), 100);
  assert.equal(renderPercent(rec, null), 0);
});

test('renderPercent：impl 分支任务完成度', () => {
  assert.equal(
    renderPercent({ progress_phase: 'impl', task_done: 1, task_total: 4, verify_done: 5, verify_total: 5 }, null),
    25,
  );
});

// ── 5.2：impl/verify 渲染零回归断言 ──────────────────────────────────

test('impl 阶段 phasePct 用任务完成度（含 progress_phase 缺省回退）', () => {
  assert.equal(
    phasePct({ progress_phase: 'impl', task_done: 1, task_total: 4, verify_done: 0, verify_total: 0 }),
    25,
  );
  assert.equal(
    phasePct({ task_done: 2, task_total: 3, verify_done: 9, verify_total: 9 }),
    67,
  );
});

test('verify 阶段 phasePct 用验证完成度', () => {
  assert.equal(
    phasePct({ progress_phase: 'verify', task_done: 9, task_total: 9, verify_done: 1, verify_total: 2 }),
    50,
  );
});

test('配色零回归：impl 蓝、verify 绿、出题青优先', () => {
  assert.equal(strokeColorFor(false, false), '#1677ff');
  assert.equal(strokeColorFor(false, true), '#52c41a');
  assert.equal(strokeColorFor(true, true), '#13c2c2');
  assert.equal(strokeColorFor(true, false), '#13c2c2');
  assert.equal(trailColorFor(false, false), '#e6f4ff');
  assert.equal(trailColorFor(false, true), 'rgb(225, 236, 215)');
  assert.equal(trailColorFor(true, true), '#e6fffb'); // 出题态淡青底轨（antd cyan-1）
});

test('pct 边界：total=0 → 0%，四舍五入', () => {
  assert.equal(phasePct({ task_done: 0, task_total: 0, verify_done: 0, verify_total: 0 }), 0);
  assert.equal(phasePct({ task_done: 2, task_total: 3, verify_done: 0, verify_total: 0 }), 67);
});

// ── add-timeline-ocr-lane-visibility 任务 2.4：testing 停等注记纯函数 ──────

test('ocrJoinNote：running → 注记文案', () => {
  // i18n 修复轮 batch-P：返回 intl 目录键（消费方 SpecTimeline formatMessage 解析）
  assert.equal(ocrJoinNote('running'), 'projects.qualityGates.ocrJoinNote');
});

test('ocrJoinNote：pending/skipped/completed/unknown → null（前端零渲染）', () => {
  assert.equal(ocrJoinNote('pending'), null);
  assert.equal(ocrJoinNote('skipped'), null);
  assert.equal(ocrJoinNote('completed'), null);
  assert.equal(ocrJoinNote('unknown'), null);
});

test('ocrJoinNote：空串/缺失状态 → null（历史节点无注记）', () => {
  assert.equal(ocrJoinNote(''), null);
  assert.equal(ocrJoinNote(undefined), null);
});

// ── quality-gates-i18n：框架文案 i18n 结构按界面语言渲染 ──────────────────

// 真实目录的最小切片（zh/en 各一份），经 fmt 注入模拟 useIntl().formatMessage
const ZH = {
  'projects.qualityGates.gate.full-suite': '全量回归测试',
  'projects.qualityGates.detail.terminalExempt': 'SPEC 已终态，全量回归跟踪移交主树',
  'projects.qualityGates.detail.counts': '通过 {passed}，失败 {failed}',
  'projects.qualityGates.detail.countsWithReason': '{counts}（{reason}）',
  'projects.qualityGates.detail.regressionProduct': '框架侧回归产物 .fenix/regression/last-run.json（分支指纹匹配）',
  'projects.qualityGates.detail.findings': '发现 {count} 条',
  'projects.qualityGates.detail.dispositions': '处置 {count} 条',
  'projects.qualityGates.detail.reviewDoneWith': '审查完成：{parts}',
  'projects.qualityGates.detail.reviewDone': '审查完成',
  'projects.qualityGates.current.running': '{desc}：进行中',
  'projects.qualityGates.current.failed': '{desc}：未通过{extra}',
  'projects.qualityGates.current.failedExtra': '（{detail}）',
  'common.sep.comma': '，',
  'common.sep.enum': '、',
};
const EN = {
  'projects.qualityGates.gate.full-suite': 'Full regression suite',
  'projects.qualityGates.detail.terminalExempt': 'SPEC is in a terminal state; regression tracking has moved to the main tree',
  'projects.qualityGates.detail.counts': '{passed} passed, {failed} failed',
  'projects.qualityGates.detail.countsWithReason': '{counts} ({reason})',
  'projects.qualityGates.detail.regressionProduct': 'Framework regression artifact .fenix/regression/last-run.json (branch fingerprint matched)',
  'projects.qualityGates.detail.findings': '{count} findings',
  'projects.qualityGates.detail.dispositions': '{count} dispositions',
  'projects.qualityGates.detail.reviewDoneWith': 'Review complete: {parts}',
  'projects.qualityGates.detail.reviewDone': 'Review complete',
  'projects.qualityGates.current.running': '{desc}: in progress',
  'projects.qualityGates.current.failed': '{desc}: failed{extra}',
  'projects.qualityGates.current.failedExtra': ' ({detail})',
  'common.sep.comma': ', ',
  'common.sep.enum': ', ',
};
const fmtOf = (dict) => (id, values) => {
  assert.ok(id in dict, `目录缺键 ${id}`);
  return dict[id].replace(/\{(\w+)\}/g, (_, k) => {
    assert.ok(values && k in values, `插值缺参 ${k}`);
    return values[k];
  });
};
const zh = fmtOf(ZH);
const en = fmtOf(EN);

test('renderGateI18n：固定文案节点按目录语言渲染', () => {
  const node = { key: 'projects.qualityGates.detail.terminalExempt' };
  assert.equal(renderGateI18n(node, zh), 'SPEC 已终态，全量回归跟踪移交主树');
  assert.equal(renderGateI18n(node, en), 'SPEC is in a terminal state; regression tracking has moved to the main tree');
});

test('renderGateI18n：参数插值与嵌套节点、数字参数', () => {
  const counts = { key: 'projects.qualityGates.detail.counts', params: { passed: 13, failed: 0 } };
  assert.equal(renderGateI18n(counts, zh), '通过 13，失败 0');
  assert.equal(renderGateI18n(counts, en), '13 passed, 0 failed');
  const wrapped = { key: 'projects.qualityGates.detail.countsWithReason', params: { counts, reason: 'agent 原文' } };
  assert.equal(renderGateI18n(wrapped, zh), '通过 13，失败 0（agent 原文）');
  assert.equal(renderGateI18n(wrapped, en), '13 passed, 0 failed (agent 原文)');
});

test('renderGateI18n：join 以语言分隔符拼接并丢弃空串；自由文本原样透传', () => {
  const parts = { join: [{ key: 'projects.qualityGates.detail.regressionProduct' }, { key: 'projects.qualityGates.detail.counts', params: { passed: 2, failed: '?' } }, ''], sep: 'comma' };
  assert.equal(renderGateI18n(parts, zh), '框架侧回归产物 .fenix/regression/last-run.json（分支指纹匹配），通过 2，失败 ?');
  assert.equal(renderGateI18n(parts, en), 'Framework regression artifact .fenix/regression/last-run.json (branch fingerprint matched), 2 passed, ? failed');
  const review = {
    key: 'projects.qualityGates.detail.reviewDoneWith',
    params: {
      parts: {
        join: [
          { key: 'projects.qualityGates.detail.findings', params: { count: 2 } },
          { key: 'projects.qualityGates.detail.dispositions', params: { count: 1 } },
        ],
        sep: 'enum',
      },
    },
  };
  assert.equal(renderGateI18n(review, zh), '审查完成：发现 2 条、处置 1 条');
  assert.equal(renderGateI18n(review, en), 'Review complete: 2 findings, 1 dispositions');
  assert.equal(renderGateI18n('落盘自由文本', en), '落盘自由文本');
  assert.equal(renderGateI18n(7, en), '7');
});

test('renderGateI18n：进展文案（running / failed 带 detail 括注、空 extra）', () => {
  const running = { key: 'projects.qualityGates.current.running', params: { desc: { key: 'projects.qualityGates.gate.full-suite' } } };
  assert.equal(renderGateI18n(running, zh), '全量回归测试：进行中');
  assert.equal(renderGateI18n(running, en), 'Full regression suite: in progress');
  const failed = {
    key: 'projects.qualityGates.current.failed',
    params: {
      desc: { key: 'projects.qualityGates.gate.full-suite' },
      extra: { key: 'projects.qualityGates.current.failedExtra', params: { detail: '缺少关键路径' } },
    },
  };
  assert.equal(renderGateI18n(failed, zh), '全量回归测试：未通过（缺少关键路径）');
  assert.equal(renderGateI18n(failed, en), 'Full regression suite: failed (缺少关键路径)');
  const failedNoExtra = { key: 'projects.qualityGates.current.failed', params: { desc: { key: 'projects.qualityGates.gate.full-suite' }, extra: '' } };
  assert.equal(renderGateI18n(failedNoExtra, zh), '全量回归测试：未通过');
  assert.equal(renderGateI18n(failedNoExtra, en), 'Full regression suite: failed');
});

test('renderGateI18n：null/undefined 节点 → 空串；未知键交由 fmt（umi 回退 zh 目录，不裸露）', () => {
  assert.equal(renderGateI18n(null, zh), '');
  assert.equal(renderGateI18n(undefined, zh), '');
  // fmt 为 useIntl 薄包装时未知键由 umi 回退 zh 目录（en 目录 spread 底座契约）；
  // 本模块不吞不抛，行为完全交给 fmt
  const lenient = (id) => `<${id}>`;
  assert.equal(renderGateI18n({ key: 'no.such.key' }, lenient), '<no.such.key>');
});

test('gateDesc / gateDetailI18n：有目录键按语言渲染，无键回退 zh 原文；自由文本 detail 无结构', () => {
  const keyed = { id: 'full-suite', desc: '全量回归测试', desc_key: 'projects.qualityGates.gate.full-suite', status: 'skipped', detail: 'SPEC 已终态，全量回归跟踪移交主树', detail_i18n: { key: 'projects.qualityGates.detail.terminalExempt' } };
  assert.equal(gateDesc(keyed, en), 'Full regression suite');
  assert.equal(gateDesc(keyed, zh), '全量回归测试');
  const legacy = { id: 'my-gate', desc: '自定义门', status: 'passed' };
  assert.equal(gateDesc(legacy, en), '自定义门');
  assert.deepEqual(gateDetailI18n(keyed), { key: 'projects.qualityGates.detail.terminalExempt' });
  assert.equal(gateDetailI18n(legacy), null);
  assert.equal(gateDetailI18n({ ...legacy, detail: '落盘自由文本' }), null);
});

test('normalizeGateItems：desc_key / detail_i18n 透传，非法结构剔除', () => {
  const out = normalizeGateItems([
    { id: 'full-suite', desc: '全量回归测试', desc_key: 'projects.qualityGates.gate.full-suite', status: 'skipped', detail_i18n: { key: 'projects.qualityGates.detail.terminalExempt' } },
    { id: 'x', desc: 'y', status: 'passed', detail_i18n: 'not-a-node' },
    { id: 'z', desc: 'w', status: 'passed', detail_i18n: { join: ['a', ''], sep: 'comma' } },
  ]);
  assert.equal(out[0].desc_key, 'projects.qualityGates.gate.full-suite');
  assert.deepEqual(out[0].detail_i18n, { key: 'projects.qualityGates.detail.terminalExempt' });
  assert.equal('detail_i18n' in out[1], false);
  assert.deepEqual(out[2].detail_i18n, { join: ['a', ''], sep: 'comma' });
  assert.equal(isGateI18nNode(null), false);
  assert.equal(isGateI18nNode({}), false);
  assert.equal(isGateI18nNode(42), true);
});
