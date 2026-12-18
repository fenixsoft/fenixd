import { InfoCircleOutlined } from '@ant-design/icons';
import { Area } from '@ant-design/plots';
import { Card, Progress, Tooltip, Typography } from 'antd';
import type { ReactNode } from 'react';
// 文案经 useIntl（add-framework-i18n-zh-en 3.4：本页自有静态中文文案迁 i18n
// 目录；渲染期经 useIntl 取当前 locale 文案）
import { useIntl } from '@umijs/max';
import type { OverviewTotals, TokenUsageItem } from '@/services/dashboard';
// 百分比帮助函数单源（code-review item 0ccf867a0bdb）：原与 ProjectCards 各持
// 逐字相同的本地定义，收敛到 @/utils/percent（对齐 @/utils/duration 抽单源先例）
import { pct } from '@/utils/percent';
// Token 数值压缩格式单源（code-review item 9f5c2aa7de40）：原本地 compactTokens
// 与 @/utils/format 的 compactWan 万/亿、K/M/B 阶梯及提前升档阈值逐字同口径但已
// 漂移——本地版缺 Number.isFinite 非有限值守卫（NaN 直出「NaN」进 DOM），locale
// 判定 ==='en-US' 与单源 isEnLocale 的 startsWith('en') 口径不一致；删除本地副本
// 改消费单源（渲染期求值，语言切换即时生效语义不变），后续修口径只改单源
import { compactWan } from '@/utils/format';
import { useDshPalette, useThemeScheme } from '@/utils/themeHooks';

/**
 * 统计卡行（复刻 ant-design-pro analysis 页 IntroduceRow 各卡布局）。
 * 4 卡（与 JSX 渲染顺序一致）：SPEC总数(总销售额) / 任务进度(运营活动效果) /
 *       Token消耗(卡3·访问量·面积图) / 活跃Agent(卡4·归一化单行堆叠条)。
 * 头部 title 为 ant-card-head-title（随 antd ThemeConfig 按档取色）；
 * 正文内保留浅灰自绘眉题；文字一律文本色，语义色只用于状态值。
 */
const CARD_BODY = { padding: '16px 24px' } as const;

// 眉题/图例次级灰双档化（2026-11-25 用户指令「深色档下『SPEC 总数』『任务进度』
// 等标题文字为黑色看不清楚，应当为白色」）：浅档维持原 rgba(0,0,0,*) 逐字节不变；
// 深档原黑系 alpha 在 #232324 卡底不可读，改取 theme.ts 单源深档次级文字
// （dsh label-secondary 系）。配色单源红线：深档值只经 pal 取值，不落新字面量。
function useDimColor(lightValue: string): string {
  const pal = useDshPalette();
  const scheme = useThemeScheme();
  return scheme === 'dark' ? pal.textSecondary : lightValue;
}

function Tile({
  title,
  tooltip,
  children,
}: {
  title: string;
  tooltip?: string;
  children: ReactNode;
}) {
  // outlined 描边恢复（2026-11-04 用户指令「统计卡应保留边框」）：4 张统计卡是
  // 独立数据卡而非布局包裹卡，边框属卡片语义；页级 box-shadow:none 曾抹掉最后
  // 卡感（borderless 连 .ant-card-bordered 类名都没有，去边框规则本打不到）。
  // 描边值走 global.less 概览豁免规则（同 DSH_BORDER_SECONDARY）。
  const dimGray = useDimColor('rgba(0,0,0,0.45)');
  return (
    <Card
      variant="outlined"
      title={title}
      extra={
        tooltip ? (
          <Tooltip title={tooltip}>
            <InfoCircleOutlined style={{ color: dimGray }} />
          </Tooltip>
        ) : undefined
      }
      styles={{ body: CARD_BODY, header: { borderBottom: 'none', paddingInline: 16 } }}
    >
      {/* 原有自绘标题行：浅灰小字（头部 title 为 ant-card-head-title，深档随
          ThemeConfig 白字；眉题深档取 dimGray 白系，浅档 rgba(0,0,0,0.45) 不变） */}
      {/* [fenix-ignore:b030eabc4dc8] 非迁移残留：头部标题+正文浅灰眉题系 commit 92f919697「双轨定稿」的有意视觉层次，窄屏眉题由 global.less 隐藏、由头部 title 承担语义 */}
      <div className="overview-tile-eyebrow" style={{ fontSize: 14, color: dimGray, marginBottom: 4 }}>{title}</div>
      {children}
    </Card>
  );
}

/** 卡1：SPEC 总数 — 复刻 analysis 总销售额卡（大数字 + 周同比/日同比位置放今日/近7天更新小字）。
 * totals=null（壳先出占位，add-dashboard-shell-first-loading 4.1）时数值缺口显
 * 「—」不显 0（null 口径红线）；totals 已到但单字段缺失仍走既有 `?? 0` 兜底
 * （数据已到语义，契约漂移容错不变）。 */
function SpecCountTile({ totals }: { totals: OverviewTotals | null }) {
  const intl = useIntl();
  return (
    <Tile
      title={intl.formatMessage({ id: 'overview.kpi.specCount' })}
      tooltip={intl.formatMessage({ id: 'overview.kpi.specCountTooltip' })}
    >
      <div style={{ fontSize: 28, fontWeight: 600, lineHeight: '40px', margin: '4px 0 6px' }}>
        {totals ? (totals.spec_count ?? 0) : '—'}
      </div>
      <div style={{ minHeight: 46, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px 12px' }}>
        <span style={{ whiteSpace: 'nowrap' }}>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'overview.kpi.updatedToday' })}</Typography.Text>
          <Typography.Text strong>{totals ? (totals.spec_updated_today ?? 0) : '—'}</Typography.Text>
        </span>
        <span style={{ whiteSpace: 'nowrap' }}>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'overview.kpi.updatedWeek' })}</Typography.Text>
          <Typography.Text strong>{totals ? (totals.spec_updated_week ?? 0) : '—'}</Typography.Text>
        </span>
      </div>
    </Tile>
  );
}

/** 卡2：任务进度 — 复刻 analysis 运营活动效果卡（大数字左 + 已完成右 + 渐变进度条）。
 * totals=null 时百分比/完成数显「—」、进度条不渲染（0% 进度条属显 0 语义）。 */
function TaskProgressTile({ totals }: { totals: OverviewTotals | null }) {
  const intl = useIntl();
  const progress = totals ? pct(totals.task_done ?? 0, totals.task_total ?? 0) : null;
  return (
    <Tile title={intl.formatMessage({ id: 'overview.kpi.taskProgress' })}>
      <div className="overview-tile-numrow" style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', margin: '4px 0 10px', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 28, fontWeight: 600, lineHeight: '40px' }}>{progress != null ? `${progress}%` : '—'}</span>
        <span>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'overview.kpi.done' })}</Typography.Text>
          <Typography.Text strong>
            {totals ? `${totals.task_done ?? 0} / ${totals.task_total ?? 0}` : '— / —'}
          </Typography.Text>
        </span>
      </div>
      {progress != null ? (
        <Progress
          percent={progress}
          strokeColor={{ '0%': '#108ee9', '100%': '#87d068' }}
          status="active"
        />
      ) : (
        <div style={{ minHeight: 8 }} />
      )}
    </Tile>
  );
}

// 活跃 Agent 类型展示分类（按 core/agent_runner/run_files.py RUN_ID_AGENT_PREFIXES 值域归族：
// impl-ocr 归实现（fast-track 车道复用 impl- 前缀），code-review 归评审，code-fix/repair 归修复；
// planner/planner-plan 归「规划」，planner-judge 归「评审」（judge 裁决车道，
// 与 dispute-judge/spec-review 同族）；administrator 为运维；未知类型归「其它」）
// 图例标签迁 i18n 目录（add-framework-i18n-zh-en 3.4）：存键名，渲染期经
// useIntl 取当前 locale 文案（zh 目录值与原字面逐字一致）
const AGENT_CATS: [keys: string[], labelId: string][] = [
  [['implementer', 'impl-ocr'], 'overview.agentCat.impl'],
  [['planner', 'planner-plan'], 'overview.agentCat.planning'],
  [['planner-judge', 'spec-review', 'dispute-judge', 'code-review'], 'overview.agentCat.review'],
  [['verifier'], 'overview.agentCat.verify'],
  [['tester'], 'overview.agentCat.testing'],
  [['code-fix', 'repair'], 'overview.agentCat.repair'],
  [['administrator'], 'overview.agentCat.ops'],
];

// 分类调色板（按 AGENT_CATS 顺序 + 其它），已过 dataviz 六项校验（light 模式，8 色，
// 含 CVD 相邻对；「修复」品红 #c41d7f 与相邻 测试绿/运维棕 配对 normal≥15/CVD≥8 全过，
// 最差相邻对 运维棕↔品红 deutan 11.9）；
// 橙/绿对白底对比度 WARN 由柱顶直接数值标签缓解
const AGENT_PALETTE = ['#1677ff', '#fa8c16', '#08979c', '#722ed1', '#52c41a', '#c41d7f', '#8c5f0f', '#eb2f96'];

// 段内数值标签的最小占比阈值（code-review item d406b8eb16d6）：占比低于约 12% 的段
// 放不下 fontSize 11/fontWeight 600 的白字数值（可读下限），改由悬浮 title 承载数值
const SEGMENT_LABEL_MIN_SHARE = 0.12;

/** 归一化单行堆叠条（part-to-whole）：分段宽度按占比，段内白字数值，2px 间隙，悬浮显示类型/数值/占比 */
function NormalizedBar({
  data,
  total,
}: {
  data: { type: string; value: number; color: string }[];
  total: number;
}) {
  const intl = useIntl();
  return (
    <div style={{ display: 'flex', height: 20, borderRadius: 4, overflow: 'hidden', gap: 2 }}>
      {data.map((d) => {
        const share = total > 0 ? d.value / total : 0;
        return (
          <div
            key={d.type}
            title={intl.formatMessage(
              { id: 'overview.agentCat.segmentTooltip' },
              { type: d.type, value: d.value, pct: Math.round(share * 100) },
            )}
            style={{
              flex: d.value,
              background: d.color,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: 11,
              fontWeight: 600,
              color: '#fff',
            }}
          >
            {share >= SEGMENT_LABEL_MIN_SHARE ? d.value : ''}
          </div>
        );
      })}
    </div>
  );
}

/** 卡4：活跃 Agent — 大数字 + 行内图例 + 归一化单行堆叠条（normalized stacked bar）。
 * totals=null 时大数字显「—」、图例与堆叠条不渲染（「暂无活跃 Run」空态文案
 * 为数据已到语义，占位期不得出现——add-dashboard-shell-first-loading A1）。 */
function ActiveAgentTile({ totals }: { totals: OverviewTotals | null }) {
  const intl = useIntl();
  const byType = totals?.active_runs_by_type || {};
  const total = totals ? (totals.active_runs ?? 0) : null;
  const catTotal = AGENT_CATS.reduce((s, [keys]) => s + keys.reduce((x, k) => x + (byType[k] || 0), 0), 0);
  // 口径漂移守卫（code-review item 1bc6575b3de5）：服务端 active_runs 与
  // active_runs_by_type 口径漂移（byType 之和 > total）时，以 max(total, catTotal)
  // 作分段占比分母，保证条形各段 share 之和不超过 100%（大数字仍显示 total 本值）
  // totals=null 占位期：total 为 null，计算回退 0（图例/堆叠条由下方 ready 门隐藏）
  const totalNum = total ?? 0;
  const barTotal = Math.max(totalNum, catTotal);
  const other = Math.max(0, totalNum - catTotal);
  const legendGray = useDimColor('rgba(0,0,0,0.65)');
  const data = [
    ...AGENT_CATS.map(([keys, labelId], i) => ({
      type: intl.formatMessage({ id: labelId }),
      value: keys.reduce((s, k) => s + (byType[k] || 0), 0),
      color: AGENT_PALETTE[i],
    })),
    { type: intl.formatMessage({ id: 'overview.agentCat.other' }), value: other, color: AGENT_PALETTE[AGENT_CATS.length] },
  ].filter((d) => d.value > 0);
  return (
    <Tile
      title={intl.formatMessage({ id: 'overview.kpi.activeAgent' })}
      tooltip={intl.formatMessage({ id: 'overview.kpi.activeAgentTooltip' })}
    >
      <div
        className="overview-tile-numrow"
        style={{
          display: 'flex',
          // 窄卡换行（同 Token 卡 2026-11-16 用户指令）：撤销 nowrap + overflow:hidden
          // 的裁剪承载，类型图例整体（inline-flex 单元）放不下时换行到数字下一行；
          // 图例自身也开 wrap 兜底类型极多场景，宽视口不触发、观感不变
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '4px 6px',
          margin: '4px 0 10px',
        }}
      >
        <span style={{ fontSize: 28, fontWeight: 600, lineHeight: '40px' }}>{total != null ? total : '—'}</span>
        <span style={{ display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
          {data.map((d) => (
            <span
              key={d.type}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 2,
                fontSize: 11,
                color: legendGray,
              }}
            >
              <span
                style={{
                  width: 6,
                  height: 6,
                  background: d.color,
                  borderRadius: 2,
                  display: 'inline-block',
                }}
              />
              {d.type}
            </span>
          ))}
        </span>
      </div>
      <div style={{ minHeight: 20 }}>
        {totals == null ? null : data.length ? (
          <NormalizedBar data={data} total={barTotal} />
        ) : (
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'overview.kpi.noActiveRuns' })}</Typography.Text>
        )}
      </div>
    </Tile>
  );
}

/** 卡3：Token 消耗 — 复刻 analysis 访问量卡（大数字合计 + 平滑面积图展示近 20 个 spec）。
 * dataReady=false（totals=null 占位期，add-dashboard-shell-first-loading 4.1）时
 * 合计/均值显「—」、面积图与「暂无数据」空态不渲染（空态文案为数据已到语义）。 */
function TokenTile({ recent, dataReady = true }: { recent: TokenUsageItem[]; dataReady?: boolean }) {
  const intl = useIntl();
  const sum = recent.reduce((s, r) => s + r.tokens, 0);
  // 面积图渐变起点按档取值（code-review item ed9514cfc0d6）：浅档维持原 white
  // 逐字节不变；深档原纯白端在 bgElevated 系卡底上形成刺眼亮斑，改取 theme.ts
  // 单源卡底色 pal.bgElevated 与卡底无缝衔接（配色单源红线：深档值只经 pal 取值
  // 不落新字面量；G2 canvas 渐变不支持 CSS var()，走本文件 useDimColor 同款
  // useThemeScheme+useDshPalette 按档取值通道，分流先例 ProgressBarTile strokeColor）
  const pal = useDshPalette();
  const scheme = useThemeScheme();
  const areaStart = scheme === 'dark' ? pal.bgElevated : 'white';
  // recent 为 updated 倒序（最新在前）；面积图 x 轴从旧到新 → 反转，最新在最右
  // 同名 spec 去重（code-review item 59a16a8b1857）：同名 spec 除最新一次外
  // （n ≥ 2，n 按最新往旧数）以 `${spec}·${project}·${n}` 追加序号后缀，保证
  // G2 类目轴 x 值唯一——同一 (spec, project) 在窗口内出现两次时，原
  // `${spec}·${project}` 拼接会把两次映射到同一类目（面积图同挂两点致连线/填充
  // 畸变）；序号后缀同时降低与含 · 字面 spec 名的碰撞面。按 spec 全局计数
  // （跨项目同名同样错开）。序号从原始（最新在前）顺序统计（8d76a55453c9）：
  // 最新一次保留纯名——最新点在最右、悬浮最常被查看，应展示「当前活跃」的原始名
  const left = new Map<string, number>();
  for (const r of recent) left.set(r.spec, (left.get(r.spec) || 0) + 1);
  const data = recent
    .slice()
    .reverse()
    .map((r) => {
      // 剩余出现次数（含本点）= 本点按最新往旧数的发生序号：最新为 1
      const n = left.get(r.spec) || 1;
      left.set(r.spec, n - 1);
      const spec = n === 1 ? r.spec : `${r.spec}·${r.project}·${n}`;
      return { spec, tokens: r.tokens };
    });
  return (
    <Tile
      title={intl.formatMessage({ id: 'overview.kpi.tokenUsage' })}
      tooltip={intl.formatMessage({ id: 'overview.kpi.tokenUsageTooltip' })}
    >
      <div
        className="overview-tile-numrow"
        style={{
          display: 'flex',
          // 窄卡换行（2026-11-16 用户指令：小宽度下卡片数字行需要换行，如 Token
          // 消耗卡「245.5万 平均每 SPEC …」曾 nowrap 溢出卡缘截断）；宽卡内容放得
          // 下时不触发换行，PC 宽视口观感不变。注释 span 自带 nowrap 保证
          // 「平均每 SPEC X」作为整体参与换行，不在词中间断开
          flexWrap: 'wrap',
          alignItems: 'baseline',
          justifyContent: 'space-between',
          gap: '4px 8px',
          margin: '4px 0 6px',
        }}
      >
        <span style={{ fontSize: 28, fontWeight: 600, lineHeight: '40px' }}>{dataReady ? compactWan(sum) : '—'}</span>
        <span style={{ whiteSpace: 'nowrap' }}>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'overview.kpi.avgPerSpec' })}</Typography.Text>
          <Typography.Text strong>
            {dataReady ? compactWan(recent.length ? Math.round(sum / recent.length) : 0) : '—'}
          </Typography.Text>
        </span>
      </div>
      <div style={{ height: 46 }}>
        {!dataReady ? null : data.length ? (
          <Area
            data={data}
            xField="spec"
            yField="tokens"
            shapeField="smooth"
            height={46}
            axis={false}
            padding={-20}
            autoFit
            style={{
              fill: `linear-gradient(-90deg, ${areaStart} 0%, #1677ff 100%)`,
              fillOpacity: 0.6,
            }}
          />
        ) : (
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'common.empty.default' })}</Typography.Text>
        )}
      </div>
    </Tile>
  );
}

/** 卡5：问题/阻塞 已按需求删除（阻塞信息保留在项目列表行内） */

export default function IntroduceRow({
  totals: totalsProp,
  tokenRecent,
}: {
  // totals 可空（add-dashboard-shell-first-loading 4.1）：概览页壳先出占位期
  // 以 totals=null 渲染——数值缺口显「—」不显 0（null 口径红线）
  totals: OverviewTotals | null;
  tokenRecent: TokenUsageItem[];
}) {
  // item 9a04a96c354f：totals 缺失/非对象（旧后端或异常响应的契约漂移形态）时
  // 归一空对象——各 Tile 字段消费均有 `?? 0` / `|| {}` 兜底链（同 token_usage
  // 的 ?. 兜底口径），归一后磁贴显示 0 值而非 totals.spec_count 直接 TypeError 整页崩溃。
  // null（数据未到的占位形态）保持 null 语义不归一——「—」缺口与 `?? 0`
  // 契约漂移兜底是两种语义（dashboard-shell-first-loading A1），不得混淆。
  const totals = totalsProp && typeof totalsProp === 'object' ? totalsProp : (totalsProp === null ? null : ({} as OverviewTotals));
  return (
    // 网格布局迁 global.less（2026-11-06 用户指令：移动端对齐 v2 概览 2×2 磁贴，
    // inline 样式会挡住移动断点媒体查询；桌面 auto-fit 口径不变）
    <div className="overview-intro-row">
      <SpecCountTile totals={totals} />
      <TaskProgressTile totals={totals} />
      <TokenTile recent={tokenRecent} dataReady={totals != null} />
      <ActiveAgentTile totals={totals} />
    </div>
  );
}
