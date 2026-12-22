// commandCenter.test.mjs — 指挥中心纯助手单元测试（add-command-center 4.5）。
// 覆盖 specs「验收与红线」要求的纯函数：sparkline 14 日分桶、null 指标
// 格式化（null→「—」、0 保留）、车道状态→徽标映射、choices 选项 destructive
// 判定。零依赖，node 原生 type-stripping 加载 .ts。
// 运行：cd core/dashboard/static && node --test tests/commandCenter.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  fmtMetric,
  fmtRate,
  fmtUsd,
  fmtTokens,
  fmtDurationSeconds,
  fmtShortTs,
  laneBadge,
  outcomeBadge,
  severityBadge,
  sparklineHeights,
  isDestructiveChoice,
  columnLabel,
  laneLabel,
  activityLineState,
  windowLabels,
  SPEC_CELL_HOVER_BG,
  SPEC_CELL_SELECTED_BG,
  LANE_CARD_MIN_WIDTH,
  SCREEN_CHROME_OFFSET,
  specRoundLabel,
  specEntryLabel,
  isSpecInList,
  filterSpecEntries,
  laneSpecRounds,
} from '../src/pages/command-center/shared.ts';

// ── null 指标格式化（null→「—」、0 保留） ────────────────────────────────

test('fmtMetric：null/undefined → 「—」（分母零口径语义，禁显 0）', () => {
  assert.equal(fmtMetric(null), '—');
  assert.equal(fmtMetric(undefined), '—');
});

test('fmtMetric：0 保留为「0」非占位符（真实零与不可得语义不同）', () => {
  assert.equal(fmtMetric(0), '0');
  assert.equal(fmtMetric(7), '7');
});

test('fmtRate：null → 「—」；0 → 0.0%；比率按百分比一位小数', () => {
  assert.equal(fmtRate(null), '—');
  assert.equal(fmtRate(undefined), '—');
  assert.equal(fmtRate(0), '0.0%');
  assert.equal(fmtRate(0.8), '80.0%');
  assert.equal(fmtRate(1), '100.0%');
  assert.equal(fmtRate(1 / 3), '33.3%');
});

test('fmtUsd：null → 「—」；0 → $0.00（真实零成本保留）', () => {
  assert.equal(fmtUsd(null), '—');
  assert.equal(fmtUsd(0), '$0.00');
  assert.equal(fmtUsd(5), '$5.00');
  assert.equal(fmtUsd(1.2), '$1.20');
  assert.equal(fmtUsd(1234.5), '$1,234.50');
});

test('fmtTokens：null → 「—」；0 保留；千分位分隔', () => {
  assert.equal(fmtTokens(null), '—');
  assert.equal(fmtTokens(0), '0');
  assert.equal(fmtTokens(1000000), '1,000,000');
});

test('fmtDurationSeconds：null → 「—」；秒/分/时紧凑格式', () => {
  assert.equal(fmtDurationSeconds(null), '—');
  assert.equal(fmtDurationSeconds(0), '0s');
  assert.equal(fmtDurationSeconds(45), '45s');
  assert.equal(fmtDurationSeconds(90), '1m30s');
  assert.equal(fmtDurationSeconds(3600), '1h');
  assert.equal(fmtDurationSeconds(3720), '1h2m');
});

test('fmtShortTs：null → 「—」；无效串原样回退不抛错', () => {
  assert.equal(fmtShortTs(null), '—');
  assert.equal(fmtShortTs(''), '—');
  assert.equal(fmtShortTs('not-a-ts'), 'not-a-ts');
  const out = fmtShortTs('2026-10-25T12:00:00+00:00');
  assert.match(out, /^\d{2}-\d{2} \d{2}:\d{2}$/);
});

// ── 车道状态 → 徽标映射 ──────────────────────────────────────────────────

test('laneBadge：working → 绿「运行中」；idle → 灰「空闲」', () => {
  assert.equal(laneBadge('working').text, '运行中');
  assert.equal(laneBadge('working').color, 'var(--fenix-success)');
  assert.equal(laneBadge('idle').color, 'var(--fenix-text-tertiary)');
});

test('laneBadge：未知状态回退「空闲」（非 working 即 idle 口径）', () => {
  assert.equal(laneBadge('').text, '空闲');
});

test('outcomeBadge：classify_run 口径中文标签；未知/空值原样透出不丢信息', () => {
  assert.equal(outcomeBadge('done').text, '成功');
  assert.equal(outcomeBadge('done').color, 'var(--fenix-success)');
  assert.equal(outcomeBadge('error').color, 'var(--fenix-error)');
  assert.equal(outcomeBadge('interrupted').text, '已中断');
  assert.equal(outcomeBadge('superseded').text, '已取代');
  assert.equal(outcomeBadge('gate-blocked').text, '门禁拦截');
  assert.equal(outcomeBadge('weird-status').text, 'weird-status');
  assert.equal(outcomeBadge(null).text, '—');
});

test('severityBadge：critical/major/minor 徽标；未知原样透出', () => {
  assert.equal(severityBadge('critical').text, '严重');
  assert.equal(severityBadge('critical').color, 'var(--fenix-error)');
  assert.equal(severityBadge('major').color, 'var(--fenix-warning)');
  assert.equal(severityBadge('minor').color, 'var(--fenix-link)');
  assert.equal(severityBadge('other').text, 'other');
  assert.equal(severityBadge(null).text, '未知');
});

// ── sparkline 14 日分桶 ──────────────────────────────────────────────────

test('sparklineHeights：14 日计数按最大值归一（旧→新序保持）', () => {
  const heights = sparklineHeights([0, 2, 1, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 8]);
  assert.equal(heights.length, 14);
  assert.equal(heights[13], 100); // 峰值日满高
  assert.equal(heights[3], 50); // 4/8 半高
  assert.equal(heights[1], 25); // 2/8 四分之一高
  assert.equal(heights[0], 0); // 零计数零高度
});

test('sparklineHeights：全零活动 → 全零高度（不除零）', () => {
  assert.deepEqual(sparklineHeights([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]), [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  ]);
});

test('sparklineHeights：负数/非有限输入按 0 计（脏形态设防）', () => {
  const heights = sparklineHeights([-3, NaN, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 10]);
  assert.equal(heights[0], 0);
  assert.equal(heights[1], 0);
  assert.equal(heights[2], 50);
  assert.equal(heights[13], 100);
});

// ── choices 选项 destructive 判定 ────────────────────────────────────────

test('isDestructiveChoice：注册表 destructive:true 单源判定', () => {
  assert.equal(isDestructiveChoice({ id: 'retry', destructive: true }), true);
  assert.equal(isDestructiveChoice({ id: 'retry', destructive: false }), false);
});

test('isDestructiveChoice：历史快照缺字段按已知不可逆 id 回退', () => {
  // abandon 为已知不可逆选项（快照缺失 destructive 字段的历史告警）
  assert.equal(isDestructiveChoice({ id: 'abandon' }), true);
  assert.equal(isDestructiveChoice({ id: 'skip_review_gate' }), true);
  assert.equal(isDestructiveChoice({ id: 'delete_untracked_stray' }), true);
  // 普通选项缺字段 → 非破坏性
  assert.equal(isDestructiveChoice({ id: 'retry' }), false);
  assert.equal(isDestructiveChoice({ id: 'ack_self_heal', destructive: undefined }), false);
});

test('isDestructiveChoice：空输入安全返回 false', () => {
  assert.equal(isDestructiveChoice(null), false);
  assert.equal(isDestructiveChoice(undefined), false);
});

// ── 标签映射 ─────────────────────────────────────────────────────────────

test('columnLabel：五列中文标签；未知 key 原样透出', () => {
  assert.equal(columnLabel('drafted'), '需求评审');
  assert.equal(columnLabel('ready'), '待实现');
  assert.equal(columnLabel('implementing'), '实现中');
  assert.equal(columnLabel('verifying'), '验证中');
  assert.equal(columnLabel('pushed'), '已推送');
  assert.equal(columnLabel('other'), 'other');
});

test('laneLabel：花名册 lane 中文标签；未登记 lane 原样透出（「其他」分区）', () => {
  assert.equal(laneLabel('planner'), '需求规划');
  assert.equal(laneLabel('implementer'), '实现');
  // 2026-10-28 五线重划补齐/改名（judge 按用户定稿改质量裁决；testing/scan
  // 已取消出卡，标签随删 → 原样透出口径）
  assert.equal(laneLabel('judge'), '质量裁决');
  assert.equal(laneLabel('scan'), 'scan');
  assert.equal(laneLabel('testing'), 'testing');
  assert.equal(laneLabel('planner-plan'), '场景生成');
  assert.equal(laneLabel('planner-judge'), '场景验证');
  assert.equal(laneLabel('verifier'), '验证');
  assert.equal(laneLabel('evolution'), '自改进');
  assert.equal(laneLabel('self-review'), '自省');
  assert.equal(laneLabel('verifier-x'), 'verifier-x');
});

// ── Agent 卡活动行状态三分（2026-10-28 LaneCard 重设计；2026-10-29 多 spec
//    并行滚动显示改 attributables 列表口径，点击 spec 名开运行记录）──────

test('activityLineState：working+attributables → specs（列表透传供点击开运行记录）', () => {
  const items = [
    { project: 'fenix-harness', spec: 'fix-a', run_id: 'impl-fix-a-1' },
    { project: 'fenix-harness', spec: 'fix-b', run_id: 'impl-fix-b-2' },
  ];
  assert.deepEqual(activityLineState({ status: 'working', attributables: items }), {
    kind: 'specs',
    items,
  });
});

test('activityLineState：脏元素防御（缺 spec 剔除；空 run_id 保留在飞验证归属）', () => {
  assert.deepEqual(
    activityLineState({
      status: 'working',
      attributables: [
        { project: 'p', spec: '', run_id: 'r1' },
        { project: 'p', spec: 'keep', run_id: 'r2' },
      ],
    }),
    { kind: 'specs', items: [{ project: 'p', spec: 'keep', run_id: 'r2' }] },
  );
  assert.deepEqual(activityLineState({ status: 'working', attributables: [] }), { kind: 'running' });
  assert.deepEqual(activityLineState({ status: 'working', attributables: null }), { kind: 'running' });
});

// 在飞验证归属（add-command-center-verify-stats 2.2）：verify-progress 折入
// 的在飞条目无 run 文件，run_id 为空——既有 `!!run_id` 过滤会丢弃该条目，
// 放宽后保留出 specs 列表（渲染端 legacy 空路径显名不可点，回归对照）。
test('activityLineState：空 run_id 归属条目保留（在飞验证归属出 specs 且不可点形态）', () => {
  assert.deepEqual(
    activityLineState({
      status: 'working',
      attributables: [{ project: 'fenix-harness', spec: 'add-verify-stats', run_id: '' }],
    }),
    {
      kind: 'specs',
      items: [{ project: 'fenix-harness', spec: 'add-verify-stats', run_id: '' }],
    },
  );
  // 空 run_id 与带 run_id 条目混排：都保留（run 侧 + 在飞验证并行）
  const items = [
    { project: 'p', spec: 'impl-spec', run_id: 'impl-1' },
    { project: 'p', spec: 'verify-spec', run_id: '' },
  ];
  assert.deepEqual(activityLineState({ status: 'working', attributables: items }), {
    kind: 'specs',
    items,
  });
});

test('activityLineState：working 无归属 → running（「执行中」）', () => {
  assert.deepEqual(activityLineState({ status: 'working', attributables: null }), { kind: 'running' });
});

test('activityLineState：旧后端兜底（attributables 缺键回退 attributable 单条，run_id 置空不可点）', () => {
  assert.deepEqual(
    activityLineState({
      status: 'working',
      attributable: { project: 'fenix-harness', spec: 'fenix-prototype' },
    }),
    {
      kind: 'specs',
      items: [{ project: 'fenix-harness', spec: 'fenix-prototype', run_id: '' }],
    },
  );
  // 两字段都在时 attributables 优先（新后端正常路径不受兜底影响）
  assert.deepEqual(
    activityLineState({
      status: 'working',
      attributables: [{ project: 'p', spec: 'new', run_id: 'r1' }],
      attributable: { project: 'p', spec: 'legacy' },
    }),
    { kind: 'specs', items: [{ project: 'p', spec: 'new', run_id: 'r1' }] },
  );
  // 兼容字段 spec 为空不兜底（防死行）
  assert.deepEqual(
    activityLineState({ status: 'working', attributable: { project: 'p', spec: '' } }),
    { kind: 'running' },
  );
});

test('activityLineState：idle → rest（「待命 · 等待信号」；attributables 有值也忽略）', () => {
  assert.deepEqual(
    activityLineState({ status: 'idle', attributables: [{ project: 'p', spec: 's', run_id: 'r' }] }),
    { kind: 'rest' },
  );
  assert.deepEqual(activityLineState({ status: 'idle', attributables: null }), { kind: 'rest' });
});

test('activityLineState：未知状态按「非 working 即 idle」口径走 rest（与 laneBadge 同源）', () => {
  assert.deepEqual(activityLineState({ status: '', attributables: null }), { kind: 'rest' });
  assert.deepEqual(activityLineState({ status: 'frozen', attributables: null }), { kind: 'rest' });
});

// ── 时间窗标签（2026-10-28 页签右侧时间下拉）─────────────────────────────

test('windowLabels：三窗标签组齐全（实例数/成功率/成本 + 团队三格）', () => {
  assert.deepEqual(windowLabels('today'), {
    run: '今日实例数', rate: '今日成功率', cost: '今日成本',
    teamSpecs: '需求数量 · 今日',
    teamRuns: 'Agent 实例数 · 今日', teamDuration: '运行时长 · 今日', teamCost: '总成本 · 今日',
  });
  assert.deepEqual(windowLabels('7d'), {
    run: '7 日实例数', rate: '7 日成功率', cost: '成本 · 7 日',
    teamSpecs: '需求数量 · 7 日',
    teamRuns: 'Agent 实例数 · 7 日', teamDuration: '运行时长 · 7 日', teamCost: '总成本 · 7 日',
  });
  assert.deepEqual(windowLabels('all'), {
    run: '全量实例数', rate: '全量成功率', cost: '全量成本',
    teamSpecs: '需求数量 · 全量',
    teamRuns: 'Agent 实例数 · 全量', teamDuration: '运行时长 · 全量', teamCost: '总成本 · 全量',
  });
});

test('windowLabels：未知窗口回落 7 日组（防御脏值）', () => {
  assert.equal(windowLabels('bogus').rate, '7 日成功率');
});

// ── spec 视图纯助手（add-command-center-spec-view 3.2）──────────────────

test('specRoundLabel：`spec名 · 第N轮`（seq 全史编号后端下发）', () => {
  assert.equal(specRoundLabel('spec-x', 10), 'spec-x · 第10轮');
  assert.equal(specRoundLabel('fix-a', 1), 'fix-a · 第1轮');
});

test('specEntryLabel：全部项目视图 project/spec 消歧；单项目只显 spec 名', () => {
  assert.equal(specEntryLabel({ project: 'proj-a', spec: 'fix-x' }, true), 'proj-a/fix-x');
  assert.equal(specEntryLabel({ project: 'proj-a', spec: 'fix-x' }, false), 'fix-x');
});

test('isSpecInList：选中态与 summary.specs 匹配判定', () => {
  const list = [
    { project: 'proj-a', spec: 'fix-x' },
    { project: 'proj-b', spec: 'fix-x' },
  ];
  assert.equal(isSpecInList(list, 'proj-a', 'fix-x'), true);
  assert.equal(isSpecInList(list, 'proj-b', 'fix-x'), true);
  assert.equal(isSpecInList(list, 'proj-c', 'fix-x'), false);
  assert.equal(isSpecInList(list, 'proj-a', 'fix-y'), false);
});

test('isSpecInList：缺键兜底空名单；project/spec 空值恒 false', () => {
  assert.equal(isSpecInList(undefined, 'proj-a', 'fix-x'), false);
  assert.equal(isSpecInList(null, 'proj-a', 'fix-x'), false);
  assert.equal(isSpecInList([], 'proj-a', 'fix-x'), false);
  assert.equal(isSpecInList([{ project: 'p', spec: 's' }], '', 's'), false);
  assert.equal(isSpecInList([{ project: 'p', spec: 's' }], 'p', ''), false);
});

test('filterSpecEntries：空查询全量返回；project/spec 拼接串大小写不敏感过滤', () => {
  const list = [
    { project: 'proj-a', spec: 'fix-x' },
    { project: 'proj-b', spec: 'fix-x' },
    { project: 'proj-a', spec: 'add-y' },
  ];
  assert.deepEqual(filterSpecEntries(list, ''), list);
  assert.deepEqual(filterSpecEntries(list, '  '), list);
  assert.deepEqual(filterSpecEntries(list, 'add'), [{ project: 'proj-a', spec: 'add-y' }]);
  assert.deepEqual(
    filterSpecEntries(list, 'b/fix'),
    [{ project: 'proj-b', spec: 'fix-x' }],
  );
  assert.deepEqual(filterSpecEntries(list, 'FIX-X'), list.filter((e) => e.spec === 'fix-x'));
  assert.deepEqual(filterSpecEntries(list, 'no-hit'), []);
});

test('filterSpecEntries：缺键兜底空数组；脏元素（缺 spec）剔除', () => {
  assert.deepEqual(filterSpecEntries(undefined, ''), []);
  assert.deepEqual(filterSpecEntries(null, ''), []);
  assert.deepEqual(
    filterSpecEntries([{ project: 'p', spec: 'keep' }, { project: 'p', spec: '' }], ''),
    [{ project: 'p', spec: 'keep' }],
  );
});

test('laneSpecRounds：按 lane 提取轮次；缺卡/缺键兜底空数组', () => {
  const lanes = [
    { lane: 'judge', zone: '质量线', rounds: [{ seq: 5, run_id: 'r5', started_ts: 't5', inflight: false }] },
    { lane: 'implementer', zone: '交付线', rounds: [] },
  ];
  assert.deepEqual(laneSpecRounds(lanes, 'judge'), [
    { seq: 5, run_id: 'r5', started_ts: 't5', inflight: false },
  ]);
  assert.deepEqual(laneSpecRounds(lanes, 'implementer'), []);
  assert.deepEqual(laneSpecRounds(lanes, 'no-such'), []);
  assert.deepEqual(laneSpecRounds(undefined, 'judge'), []);
  assert.deepEqual(laneSpecRounds(null, 'judge'), []);
});

test('spec 视图派生色常量：ACCENT 同族弱底且 hover 与选中态可区分', () => {
  assert.equal(typeof SPEC_CELL_HOVER_BG, 'string');
  assert.equal(typeof SPEC_CELL_SELECTED_BG, 'string');
  assert.notEqual(SPEC_CELL_HOVER_BG, SPEC_CELL_SELECTED_BG);
});

// ── 2026-11-04 白底嵌入改版守卫（源码扫描，同 pageChrome.test.mjs 习语）──
// 改版内容：黑改白 + 脱壳改 ProLayout 内容区嵌入 + Agent 卡缩宽 90%。
// 本节锁定改版四要素不回潮：配色单源、嵌入形态、卡宽单源、视口扣减单源。

test('Agent 卡最小宽度单源=270（2026-11-04 用户指令：自适应分布，上限不限）', () => {
  assert.equal(LANE_CARD_MIN_WIDTH, 270);
});

test('连接线必须挂 ResizeObserver（收起侧栏等容器宽度变化重对齐，禁只监听 window resize）', () => {
  const text = readFileSync(
    join(import.meta.dirname, '..', 'src', 'pages', 'command-center', 'OrgGrid.tsx'),
    'utf8',
  );
  assert.match(text, /new ResizeObserver\(measure\)/);
  assert.doesNotMatch(text, /addEventListener\('resize'/);
});

test('分区行必须是 minmax 自适应 grid（固定卡宽/脚本算宽禁回潮）', () => {
  const text = readFileSync(
    join(import.meta.dirname, '..', 'src', 'pages', 'command-center', 'OrgGrid.tsx'),
    'utf8',
  );
  assert.ok(
    text.includes('minmax(${LANE_CARD_MIN_WIDTH}px, 1fr)'),
    '分区列轨道必须消费 LANE_CARD_MIN_WIDTH 单源 minmax(270px,1fr)',
  );
});

test('定高屏视口扣减单源=SCREEN_CHROME_OFFSET（壳层 chrome 口径，禁回退纯页签值 78）', () => {
  // unified-page-title-bar 2.4：页头摘除后壳层 chrome 重算——standalone =
  // 顶栏 56 + 页面 padding-top 8 + 页签条 62 = 126；embed = 行壳位 60 +
  // 8 + 62 = 130（2026-11-05 用户定调行壳位 embed 档 48→60；isEmbedMode()
  // 双档，node 环境 location 缺失 → false 取 standalone 值）。旧值 182（含
  // PageContainer 页头 72）/ 118 见 git 历史。
  assert.equal(SCREEN_CHROME_OFFSET, 126);
});

test('页面配色单源挂 theme.ts（暗色 IOC 独立色板禁回潮）', () => {
  const text = readFileSync(
    join(import.meta.dirname, '..', 'src', 'pages', 'command-center', 'shared.ts'),
    'utf8',
  );
  assert.match(text, /from '\.\.\/\.\.\/theme\.ts'/);
});

test('指挥中心必须是 ProLayout 嵌入页（routes.ts 禁 layout:false 脱壳回潮）', () => {
  const text = readFileSync(join(import.meta.dirname, '..', 'config', 'routes.ts'), 'utf8');
  const at = text.indexOf("path: '/command-center'");
  assert.ok(at >= 0, 'routes.ts 必须保留 /command-center 路由');
  // 拓扑大屏等脱壳路由合法存在，本守卫只锁定指挥中心路由块自身
  assert.doesNotMatch(text.slice(at, at + 220), /layout:\s*false/);
});

test('指挥中心页级禁暗色算法与 html/body 注入（嵌入页不得泄漏全应用）', () => {
  const text = readFileSync(
    join(import.meta.dirname, '..', 'src', 'pages', 'command-center', 'index.tsx'),
    'utf8',
  );
  assert.doesNotMatch(text, /darkAlgorithm/);
  assert.doesNotMatch(text, /html,\s*body/);
});
