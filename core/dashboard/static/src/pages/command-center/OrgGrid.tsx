// OrgGrid.tsx — 指挥中心「组织总览」屏（add-command-center 4.1；2026-10-28
// LaneCard 按设计文档 docs/superpowers/specs/2026-10-28-agent-card-redesign-design.md
// 重设计，参照 ability.ai/trinity 卡片结构；同日用户追加：图标恒彩、五线
// 重划（后端 ROSTER 单源）、分区纵向卡片列且相对面板居中、产品团队汇总卡
// +五条连接线、原「汇报线（静态）」卡取消）。
//
// 顶部产品团队汇总卡（需求数量/Agent 运行·今日/总成本·7 日，数据源为后端
// org 响应 summary 块）+ 车道分区纵列（花名册全量出卡，零 run 车道可见；
// 花名册外观测 lane 落「其他」分区——后端单点派生，本屏零推导）。卡片五段
// 结构：图标徽章+车道名/状态徽标+lane id / 活动行（working+attributable 显
// spec 名、working 无归属显「执行中」、idle 显「待命 · 等待信号」）/ 三格
// 大数值指标（今日 run/7 日成功率/成本·7 日，null→「—」红线）/ 14 日静态
// 柱点 sparkline+最近活动页脚。图标用既有依赖 @ant-design/icons（lane→组件
// 映射置本文件——shared.ts 禁 antd import 的 node --test 直载红线），恒彩
// 蓝系（不随状态变灰）。连接线为静态 SVG 一次性量取渲染（禁动画——specs
// 「静态渲染红线」，本卡同样无 animation/transition，hover 纯色切换）。
// working 且可归属 SPEC 的卡点击跳 /projects/:name/:spec（不可得禁用点击）。
//
// 2026-10-29 用户追加三项：①活动行去 ▶ 前缀；②在飞归属列表化（后端
// attributables，started 降序、同 spec 去重取最新）支持多 spec 并行——活动
// 行限高（≈3 行）手动滚动（.cmdcenter-lanescroll 深色滚动条，禁动画红线），
// 整卡钻取 /projects/:name/:spec 取消，改为点击 spec 名开运行记录弹窗
// （复用 spec 时间轴「查看运行记录」的 RunRecordModal；harness 元数据不
// 带，品牌走回退链缺省中性「AI Assistant」）；③团队卡与五线间距
// 14→24px、连线描边加深加粗（LINK_STROKE + 1.5）。
// 文案经 useIntl/intlText（i18n 修复轮 batch-C：本文件静态中文文案迁 i18n 目录）。

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useIntl } from '@umijs/max';
import { Alert, Input, Popover } from 'antd';
import {
  BulbOutlined,
  BookOutlined,
  BugOutlined,
  CheckCircleOutlined,
  CodeOutlined,
  CompassOutlined,
  ControlOutlined,
  DiffOutlined,
  ExperimentOutlined,
  EyeOutlined,
  FileTextOutlined,
  FileUnknownOutlined,
  RiseOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  SolutionOutlined,
} from '@ant-design/icons';
import { commandCenterOrg, commandCenterSpecRuns } from '@/services/dashboard';
import type {
  CommandCenterLaneCard,
  CommandCenterOrg,
  CommandCenterSpecRuns,
} from '@/services/dashboard';
import RunRecordModal from '@/pages/projects/components/RunRecordModal';
import { useScreenResource } from './useScreen';
import { ScreenErrorPlaceholder, ScreenLoading } from './ScreenStates';
import {
  ACCENT,
  AVATAR_BG,
  AVATAR_BORDER,
  CARD_BG,
  CARD_FRAME_BORDER,
  CARD_FRAME_SHADOW,
  FONT_MONO,
  GREEN,
  GREEN_DIM_BG,
  GREEN_DIM_BG_HOVER,
  LINK_STROKE,
  LANE_CARD_MIN_WIDTH,
  METRIC_DIVIDER,
  PANEL_BORDER,
  REST_BORDER,
  SCREEN_CHROME_OFFSET,
  SPEC_CELL_HOVER_BG,
  SPEC_CELL_SELECTED_BG,
  TEXT_SUB,
  TimeWindow,
  activityLineState,
  filterSpecEntries,
  fmtDurationSeconds,
  fmtMetric,
  fmtRate,
  fmtShortTs,
  fmtUsd,
  isSpecInList,
  laneBadge,
  laneLabel,
  laneSpecRounds,
  sparklineHeights,
  specEntryLabel,
  specRoundLabel,
  windowLabels,
} from './shared';
import type {
  ActivityLineState,
  AttributableRun,
  SpecEntry,
  SpecRound,
} from './shared';

// 车道图标映射（@ant-design/icons 6.3.2 均已核实存在；花名册外未知 lane
// 回退 FileUnknownOutlined）。置本文件原因见文件头注。评审族四图标按用户
// 定稿差异化（Solution 会签/Diff 代码差异/SafetyCertificate 验证盾/Control
// 裁决台），避免同款文档风四连。
const LANE_ICONS: Record<string, typeof CodeOutlined> = {
  planner: CompassOutlined,
  'spec-review': SolutionOutlined,
  'planner-plan': BulbOutlined,
  'planner-judge': SafetyCertificateOutlined,
  implementer: CodeOutlined,
  'code-fix': BugOutlined,
  verifier: CheckCircleOutlined,
  judge: ControlOutlined,
  'code-review': DiffOutlined,
  'self-review': EyeOutlined,
  administrator: SettingOutlined,
  evolution: RiseOutlined,
  // add-distill-run-artifacts 3.2：蒸馏产出知识资产页，BookOutlined 语义贴切
  // （@ant-design/icons 6.3.2 已核实存在；花名册内车道不落 FileUnknownOutlined 兜底）
  'knowledge-distiller': BookOutlined,
  ocr: FileTextOutlined,
};

/** 14 日活动柱点 sparkline：静态 SVG 逐日矩形（旧→新），无动画属性。 */
function ActivitySparkline({ activity }: { activity: number[] }) {
  const intl = useIntl();
  const heights = sparklineHeights(activity);
  const barW = 5;
  const gap = 2;
  const h = 18;
  const width = activity.length * (barW + gap);
  return (
    <svg
      width={width}
      height={h}
      viewBox={`0 0 ${width} ${h}`}
      role="img"
      aria-label={intl.formatMessage({ id: 'commandCenter.org.sparklineAria' })}
      style={{ display: 'block' }}
    >
      {heights.map((hpct, i) => {
        const bh = Math.max(hpct > 0 ? 2 : 1, Math.round((hpct / 100) * h));
        return (
          <rect
            key={i}
            x={i * (barW + gap)}
            y={h - bh}
            width={barW}
            height={bh}
            fill={hpct > 0 ? ACCENT : PANEL_BORDER}
          />
        );
      })}
    </svg>
  );
}

/** 三格指标单元格：数值大字（tabular-nums）+ 标签小字；divided 加左竖分隔；
 * dim 用于 idle 卡整体降调（数值走副色，同定稿原型）；center 用于产品团队
 * 卡（2026-10-28 用户定稿内容居中）。clickHint 用于需求数量格可点击态
 * （add-command-center-spec-view 4.2：值下 dotted 下划线轻量视觉暗示 +
 * 选中态值提亮为 ACCENT）。 */
function MetricCell({
  value,
  label,
  divided,
  dim,
  center,
  clickHint,
  selected,
}: {
  value: string;
  label: string;
  divided?: boolean;
  dim?: boolean;
  center?: boolean;
  clickHint?: boolean;
  selected?: boolean;
}) {
  return (
    <div
      style={{
        flex: 1,
        minWidth: 0,
        textAlign: center ? 'center' : undefined,
        ...(divided
          ? { borderLeft: `1px solid ${METRIC_DIVIDER}`, paddingLeft: 12 }
          : {}),
      }}
    >
      <div
        style={{
          fontSize: 18,
          fontWeight: 600,
          fontVariantNumeric: 'tabular-nums',
          lineHeight: 1.15,
          color: selected ? ACCENT : dim ? TEXT_SUB : undefined,
          ...(clickHint
            ? {
                display: 'inline-block',
                borderBottom: `1px dotted ${selected ? ACCENT : TEXT_SUB}`,
                paddingBottom: 1,
              }
            : {}),
        }}
      >
        {value}
      </div>
      <div style={{ fontSize: 11.5, color: TEXT_SUB, marginTop: 3, whiteSpace: 'nowrap' }}>{label}</div>
    </div>
  );
}

/** spec 选择下拉内容（add-command-center-spec-view 4.2）：搜索框本地过滤
 * + 限高滚动列表（.cmdcenter-lanescroll 深色滚动条；静态红线无动画）。
 * 条目排序由后端 summary.specs 下发（created 新→旧）；全部项目视图条目
 * `project/spec` 消歧、单项目只显 spec 名（shared.specEntryLabel）。
 * 搜索词受控于调用方（code-review feca3dc3ae8d）：Popover 隐藏不销毁内容，
 * 内部 state 会跨开合保留残词，由调用方在打开分支重置保证每次打开从全量
 * 名单开始。 */
function SpecPicker({
  entries,
  allProjects,
  query,
  onQueryChange,
  onPick,
}: {
  entries: SpecEntry[];
  allProjects: boolean;
  query: string;
  onQueryChange: (q: string) => void;
  onPick: (entry: SpecEntry) => void;
}) {
  const intl = useIntl();
  const [hoverKey, setHoverKey] = useState<string | null>(null);
  const filtered = filterSpecEntries(entries, query);
  return (
    <div style={{ width: 264 }}>
      <Input
        size="small"
        placeholder={intl.formatMessage({ id: 'commandCenter.org.searchSpec' })}
        allowClear
        value={query}
        onChange={(e) => onQueryChange(e.target.value)}
      />
      <div
        className="cmdcenter-lanescroll"
        style={{
          marginTop: 8,
          maxHeight: 240,
          overflowY: 'auto',
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'stretch',
          gap: 2,
        }}
      >
        {filtered.length ? (
          filtered.map((e) => {
            const key = `${e.project}/${e.spec}`;
            return (
              <div
                key={key}
                title={key}
                onClick={() => onPick(e)}
                role="link"
                tabIndex={0}
                onKeyDown={(ev) => {
                  if (ev.key === 'Enter' || ev.key === ' ') {
                    ev.preventDefault();
                    onPick(e);
                  }
                }}
                onMouseEnter={() => setHoverKey(key)}
                onMouseLeave={() => setHoverKey(null)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  minHeight: 24,
                  padding: '3px 8px',
                  borderRadius: 5,
                  cursor: 'pointer',
                  background: hoverKey === key ? GREEN_DIM_BG_HOVER : 'transparent',
                }}
              >
                <span
                  style={{
                    color: ACCENT,
                    fontFamily: FONT_MONO,
                    fontSize: 12.5,
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                >
                  {specEntryLabel(e, allProjects)}
                </span>
              </div>
            );
          })
        ) : (
          <div style={{ fontSize: 12, color: TEXT_SUB, padding: '6px 8px' }}>
            {intl.formatMessage({ id: 'commandCenter.org.pickerEmpty' })}
          </div>
        )}
      </div>
    </div>
  );
}

/** 车道卡可点行（code-review 776263a67375：spec 视图轮次列表与实时模式在飞
 * 归属列表两段近乎逐行重复的行渲染单源收编）：行结构/键盘可达/hover 高亮/
 * 省略号样式集中此处，调用点只注入差异化字段。键盘可达对齐
 * PipelineBoard.PipelineCard 既有模式——可点行补 role+tabIndex+Enter，禁点
 * 行（onOpen 缺省，run_id 缺失兜底）不进 tab 序。hover 态收归行组件自身，
 * LaneCard 不再维护平行 hover state。键盘激活对齐 activities 页
 * anchorActivate 修复模式（Enter+Space 同触发，Space preventDefault 防滚动）。
 * 静态红线：无 animation/transition，
 * hover 纯色切换。 */
function LaneActionRow({
  title,
  label,
  trailing,
  onOpen,
}: {
  title: string;
  label: ReactNode;
  /** 右侧附注节点（轮次列表的 started 时间；缺省=无附注） */
  trailing?: ReactNode;
  /** 打开运行记录；缺省=禁点行 */
  onOpen?: () => void;
}) {
  const [hovered, setHovered] = useState(false);
  const clickable = !!onOpen;
  return (
    <div
      title={title}
      onClick={onOpen}
      role={clickable ? 'button' : undefined}
      tabIndex={clickable ? 0 : undefined}
      onKeyDown={
        onOpen
          ? (e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onOpen();
              }
            }
          : undefined
      }
      onMouseEnter={clickable ? () => setHovered(true) : undefined}
      onMouseLeave={clickable ? () => setHovered(false) : undefined}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        minHeight: 19,
        padding: '1px 5px',
        borderRadius: 4,
        cursor: clickable ? 'pointer' : 'default',
        background: clickable && hovered ? GREEN_DIM_BG_HOVER : 'transparent',
      }}
    >
      <span
        style={{
          flex: 1,
          minWidth: 0,
          color: ACCENT,
          fontFamily: FONT_MONO,
          fontSize: 12.5,
          whiteSpace: 'nowrap',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
        }}
      >
        {label}
      </span>
      {trailing}
    </div>
  );
}

/** 车道卡虚线占位框（code-review 12b6e93b0fec：「加载中 / 未运行 / 待命」
 * 三处占位分支 style 逐字重复三份，仿 LaneActionRow 776263a67375 单源收编
 * 先例：占位视觉（字号/颜色/虚线框）集中此处，调用点只注入文案，避免后续
 * 调整需同步改三处、漏改即三态不一致。 */
function DashedPlaceholder({ children }: { children: ReactNode }) {
  return (
    <div
      style={{
        fontSize: 12,
        color: TEXT_SUB,
        minHeight: 19,
        display: 'flex',
        alignItems: 'center',
        padding: '5px 8px',
        borderRadius: 6,
        border: `1px dashed ${REST_BORDER}`,
      }}
    >
      {children}
    </div>
  );
}

/** 车道卡活动区（原四分支 JSX 三元嵌套链拆具名组件早退分支：项目清单
 * 禁嵌套三元，code-review item 97ea9c6cbb9c）。分支结构与原三元链逐一
 * 对应、求值顺序不变：specSel 非空时按轮次数据三态（未到数据=「加载中」
 * 占位 / 有轮次=轮次列表 / 空=「未运行」）；specSel 为空按实时模式
 * activity 三态（待命 / 执行中 / 在飞归属列表）。 */
function LaneActivityBody({
  specSel,
  specRounds,
  activity,
  onOpenRun,
}: {
  specSel: { project: string; spec: string } | null;
  specRounds: SpecRound[] | null;
  activity: ActivityLineState;
  onOpenRun: (run: AttributableRun) => void;
}) {
  const intl = useIntl();
  if (specSel) {
    if (specRounds === null) {
      return (
        <DashedPlaceholder>
          {intl.formatMessage({ id: 'commandCenter.org.roundsLoading' })}
        </DashedPlaceholder>
      );
    }
    if (specRounds.length) {
      return (
        <div
          className="cmdcenter-lanescroll"
          style={{
            background: GREEN_DIM_BG,
            borderRadius: 6,
            padding: '4px 5px',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'stretch',
            gap: 2,
            maxHeight: 75,
            overflowY: 'auto',
          }}
        >
          {specRounds.map((r) => {
            // run_id 空 = 旧后端形态防御（保留行但禁点，零伪造红线）
            const key = `${r.seq}-${r.run_id || 'na'}`;
            return (
              <LaneActionRow
                key={key}
                title={intl.formatMessage({ id: 'commandCenter.org.roundTitle' }, { seq: r.seq, time: fmtShortTs(r.started_ts) })}
                label={specRoundLabel(specSel.spec, r.seq)}
                trailing={
                  <span style={{ fontSize: 11, color: TEXT_SUB, flexShrink: 0 }}>
                    {fmtShortTs(r.started_ts)}
                  </span>
                }
                onOpen={
                  r.run_id
                    ? () =>
                        onOpenRun({
                          project: specSel.project,
                          spec: specSel.spec,
                          run_id: r.run_id,
                        })
                    : undefined
                }
              />
            );
          })}
        </div>
      );
    }
    return (
      <DashedPlaceholder>
        {intl.formatMessage({ id: 'commandCenter.org.notRun' })}
      </DashedPlaceholder>
    );
  }
  if (activity.kind === 'rest') {
    return (
      <DashedPlaceholder>
        {intl.formatMessage({ id: 'commandCenter.org.standby' })}
      </DashedPlaceholder>
    );
  }
  if (activity.kind === 'running') {
    return (
      <div
        style={{
          fontSize: 13,
          color: GREEN,
          background: GREEN_DIM_BG,
          minHeight: 19,
          display: 'flex',
          alignItems: 'center',
          padding: '5px 8px',
          borderRadius: 6,
        }}
      >
        {intl.formatMessage({ id: 'commandCenter.org.executing' })}
      </div>
    );
  }
  return (
    <div
      className="cmdcenter-lanescroll"
      style={{
        background: GREEN_DIM_BG,
        borderRadius: 6,
        padding: '4px 5px',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'stretch',
        gap: 2,
        maxHeight: 75,
        overflowY: 'auto',
      }}
    >
      {activity.items.map((it) => (
        <LaneActionRow
          key={`${it.project}/${it.spec}`}
          title={`${it.project}/${it.spec}`}
          label={it.spec}
          // run_id 空 = 旧后端兜底形态（仅显名字，开不了运行记录）
          onOpen={it.run_id ? () => onOpenRun(it) : undefined}
        />
      ))}
    </div>
  );
}

/** 车道卡（2026-10-28 重设计五段结构，定稿原型
 * .history/agent-card-prototype.html）：2026-10-29 整卡钻取取消，点击目标
 * 收敛到活动行 spec 条目（onOpenRun 开运行记录弹窗）。三格指标标签随时间
 * 窗变（windowLabels）。静态红线：无 animation/transition，hover 纯色切换。
 * 2026-10-30 spec 视图分支（add-command-center-spec-view 4.3）：specSel
 * 非空时活动区替换为该车道对该 SPEC 的轮次列表/未运行/加载占位——其余四段
 * （头行/三格指标/sparkline/页脚）保持实时口径不动。
 * 2026-11-04 自适应改版：固定宽退役，卡宽随分区列（grid 轨道）拉伸——
 * 列下限 LANE_CARD_MIN_WIDTH、上限不限（CSS minmax 实现，禁脚本算宽）。 */
function LaneCard({
  card,
  win,
  onOpenRun,
  specSel,
  specRounds,
}: {
  card: CommandCenterLaneCard;
  win: TimeWindow;
  onOpenRun: (run: AttributableRun) => void;
  /** spec 视图选中态（null=实时模式，走既有三分渲染） */
  specSel: { project: string; spec: string } | null;
  /** 该车道轮次（spec-runs 未到数据时为 null → 显「加载中」占位） */
  specRounds: SpecRound[] | null;
}) {
  const intl = useIntl();
  const L = windowLabels(win);
  const badge = laneBadge(card.status);
  const activity = activityLineState(card);
  const working = card.status === 'working';
  // 自有键判定隔离原型链（同 shared.laneLabel，code-review item 9a893bc1068a）：
  // 继承键取值非 undefined，裸索引 ?? 兜底不生效会以非组件值渲染崩溃
  const IconComp = Object.prototype.hasOwnProperty.call(LANE_ICONS, card.lane)
    ? LANE_ICONS[card.lane]
    : FileUnknownOutlined;
  return (
    <div
      style={{
        // 宽度随分区列拉伸（grid 轨道 minmax(270px,1fr) 下限单源
        // LANE_CARD_MIN_WIDTH），纵向 flex 列默认 stretch 即满列宽
        minWidth: LANE_CARD_MIN_WIDTH,
        // Bento 磁贴框（2026-11-06 用户指令：卡片框对齐 bento 样式，shared 单源）
        border: `1px solid ${CARD_FRAME_BORDER}`,
        borderRadius: 12,
        boxShadow: CARD_FRAME_SHADOW,
        padding: '13px 14px 11px',
        background: CARD_BG,
        display: 'flex',
        flexDirection: 'column',
        gap: 10,
      }}
    >
      {/* 头行：图标徽章 + 车道名/状态徽标 + lane id */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div
          style={{
            width: 38,
            height: 38,
            borderRadius: 10,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            flexShrink: 0,
            // 图标恒彩（2026-10-28 定稿）：不随 working/idle 变灰
            color: ACCENT,
            background: AVATAR_BG,
            border: `1px solid ${AVATAR_BORDER}`,
          }}
        >
          <IconComp style={{ fontSize: 18 }} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
            <span style={{ fontSize: 15, fontWeight: 600 }}>{laneLabel(card.lane)}</span>
            <span
              style={{
                fontSize: 12,
                color: badge.color,
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                flexShrink: 0,
              }}
            >
              <span
                style={{
                  width: 6,
                  height: 6,
                  borderRadius: 3,
                  background: badge.color,
                  display: 'inline-block',
                }}
              />
              {badge.text}
            </span>
          </div>
          <div style={{ fontSize: 12, color: TEXT_SUB, marginTop: 2, letterSpacing: 0.3, fontFamily: FONT_MONO }}>
            {card.lane}
          </div>
        </div>
      </div>
      {/* 活动行（灵魂）：spec 视图选中时替换为轮次列表（add-command-center-
          spec-view 4.3：`spec名 · 第N轮` 最新在前、点击行开运行记录弹窗、
          在飞轮次照常入列可点开、run_id 缺失禁点兜底；无 run 显灰虚线框
          「未运行」；spec-runs 未到数据显「加载中」占位——均无动画）。
          实时模式保持既有三分：在飞 spec 列表（点击开运行记录）/ 执行中 /
          待命虚线框。多 spec 并行时限高 ≈3 行手动滚动（.cmdcenter-lanescroll
          深色滚动条；静态红线无动画）。整卡点击已取消（2026-10-29），点击
          目标收敛到 spec 条目自身。 */}
      {/* 活动区四分支（原 JSX 三元嵌套链拆具名组件：项目清单禁嵌套三元，
          code-review item 97ea9c6cbb9c），分支结构见 LaneActivityBody */}
      <LaneActivityBody
        specSel={specSel}
        specRounds={specRounds}
        activity={activity}
        onOpenRun={onOpenRun}
      />
      {/* 三格指标：null→「—」（红线），0 保留；idle 卡降调；窗口口径标签 */}
      <div style={{ display: 'flex' }}>
        <MetricCell value={fmtMetric(card.runs)} label={L.run} dim={!working} />
        <MetricCell value={fmtRate(card.success_rate)} label={L.rate} divided dim={!working} />
        <MetricCell value={fmtUsd(card.cost)} label={L.cost} divided dim={!working} />
      </div>
      {/* 页脚：14 日 sparkline + 最近活动时间 */}
      <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 10, paddingTop: 2 }}>
        {/* 缺键兜底（同卡片 attributables 口径）：activity_14d 缺失或漂移为非数组
            真值时降级空数组全零柱点（Array.isArray 守卫同 isSpecInList/laneSpecRounds
            口径，旧后端/新前端混跑不异常） */}
        <ActivitySparkline activity={Array.isArray(card.activity_14d) ? card.activity_14d : []} />
        <span style={{ fontSize: 12, color: TEXT_SUB, whiteSpace: 'nowrap' }}>
          {intl.formatMessage({ id: 'commandCenter.org.lastActivity' }, { time: fmtShortTs(card.last_activity_ts) })}
        </span>
      </div>
    </div>
  );
}

export default function OrgGrid({
  active,
  project,
  win,
  onProjects,
  specView,
  onSpecViewChange,
}: {
  active: boolean;
  /** 项目筛选：''=全部项目（服务端缺省聚合范围） */
  project: string;
  /** 时间窗（today/7d/all），约束三格指标与团队汇总口径 */
  win: TimeWindow;
  /** 项目全集上报（供页签右侧项目下拉）。按数据引用触发：60s 轮询每次成功
   * 即回调（不按内容判等），内容级去重由壳层 reportProjects 落地 */
  onProjects?: (projects: string[]) => void;
  /** spec 视图选中态（add-command-center-spec-view 4.1：宿主提升+深链 URL） */
  specView?: { project: string; spec: string } | null;
  /** 选中态回写宿主（置 null=退出，宿主同步清 URL 参数） */
  onSpecViewChange?: (v: { project: string; spec: string } | null) => void;
}) {
  const intl = useIntl();
  const { data, error, retry } = useScreenResource<CommandCenterOrg>(
    () => commandCenterOrg(project || undefined, win),
    active,
    // 筛选变化即时重拉（同 PipelineBoard refreshKey 口径）
    `${project}|${win}`,
  );
  // spec 视图选中态（宿主提升；缺省 null 兼容无宿主直用场景）
  const specSel = specView ?? null;
  // 下拉名单数据源 = org 响应 summary.specs（缺键兜底视为空名单，旧后端/
  // 新前端混跑不异常——shared.isSpecInList 内部防御）
  const specsList = data?.summary?.specs;
  // 隐式退出（add-command-center-spec-view 4.1/隐式退出规则）：选中态下
  // org 数据到达后所选 (spec_project, spec) 不在当前名单（项目筛选 × 时间窗
  // 变化后）→ 自动退出；深链直达校验不过同此规则（清参数回实时模式）。
  // data 未到不判（首载/刷新中不误退）。
  useEffect(() => {
    if (!specSel || !data) return;
    if (!isSpecInList(specsList, specSel.project, specSel.spec)) {
      onSpecViewChange?.(null);
    }
  }, [specSel, data, specsList, onSpecViewChange]);
  // spec-runs 资源（add-command-center-spec-view 4.3）：走 useScreenResource
  // 既有口径——active=屏激活且选中，refreshKey=`project|win|spec`，60s 轮询
  // 与序号防乱序随既有 hook；失败保留上轮数据（屏级 Alert 既有模式）。
  const {
    data: specRuns,
    error: specRunsError,
  } = useScreenResource<CommandCenterSpecRuns>(
    () => {
      if (!specSel) {
        return Promise.reject(new Error(intl.formatMessage({ id: 'commandCenter.org.specViewNotSelected' })));
      }
      const selKey = `${specSel.project}|${specSel.spec}`;
      return commandCenterSpecRuns(specSel.project, win, specSel.spec).catch((e) => {
        // 失败瞬间直接记录归属：同文案连续失败时 hook setError 同值短路不经归属 effect
        setSpecRunsErrorOwner(selKey);
        throw e;
      });
    },
    active && !!specSel,
    `${project}|${win}|${specSel?.project ?? ''}|${specSel?.spec ?? ''}`,
  );
  // 选中态与响应一致性守卫：响应回显 (project, spec) 与当前选中不符（切换
  // spec 瞬间的上一选择残留数据）时按「未到数据」处理，不拿旧轮次套新 label
  const specRunsForSel =
    specRuns && specSel && specRuns.project === specSel.project && specRuns.spec === specSel.spec
      ? specRuns
      : null;
  // 错误体展示与选中一致性解耦（code-review 3aa8740ff4d1）：project-not-found
  // 错误体（_command_center_scope 有意 200 契约）只回显 project 不带 spec，
  // specRunsForSel 会因 spec undefined 判不一致返回 null，错误 Alert 被守卫
  // 吞掉、车道活动区停留「加载中」。错误透出仅需 project 匹配即可锁定当前
  // 选中语境（前端请求恒带 project+spec）；lanes 渲染仍走 specRunsForSel
  // 严格守卫，错误体不带 lanes 不受影响
  const specRunsErrorForSel =
    specRuns && specSel && specRuns.project === specSel.project ? specRuns : null;
  // HTTP 层 specRunsError 的选中归属守卫（code-review fd4f398473e8）：hook 的
  // 请求序号守卫只保证过期响应不落状态，已在状态中的旧错误会保留到新请求
  // settle 才清除——切换 specSel 后静默重拉的窗口期内直读会把上一选择的
  // 失败提示透出到当前选中语境（同上 856d8fca7fca 对内嵌 error 字典变体的
  // project 匹配守卫思路）。不改 useScreenResource 公共返回契约，本屏以
  // state 记录错误到达瞬间的选中键，Alert 渲染前比对当前 specSelKey 再透出
  const [specRunsErrorOwner, setSpecRunsErrorOwner] = useState('');
  useEffect(() => {
    if (!specRunsError) return;
    setSpecRunsErrorOwner(specSel ? `${specSel.project}|${specSel.spec}` : '');
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 归属只在错误到达瞬间记录，刻意不含 specSel：选中变化不得重录归属
  }, [specRunsError]);
  // 需求数量格下拉开合（受控 Popover；选中态点击=退出而非重开下拉）
  const [pickerOpen, setPickerOpen] = useState(false);
  // 下拉搜索词受控提升至此（code-review feca3dc3ae8d）：Popover 隐藏不销毁
  // 内容，SpecPicker 内部 state 跨开合保留残词——打开分支重置，见 onOpenChange
  const [pickerQuery, setPickerQuery] = useState('');
  const [specCellHover, setSpecCellHover] = useState(false);
  // 运行记录弹窗（2026-10-29 多 spec 并行）：点击活动行 spec 名打开，复用
  // spec 时间轴「查看运行记录」的 RunRecordModal（harness 元数据不带，品牌
  // 回退链缺省中性「AI Assistant」）。state 置本屏——轮询换 data 引用不
  // 卸载组件，打开状态在刷新间保持。
  const [runView, setRunView] = useState<AttributableRun | null>(null);

  // 项目全集上报给宿主（页签右侧下拉数据源）
  useEffect(() => {
    if (data?.projects) onProjects?.(data.projects);
  }, [data, onProjects]);
  const containerRef = useRef<HTMLDivElement>(null);
  const teamRef = useRef<HTMLDivElement>(null);
  const zoneRefs = useRef<(HTMLElement | null)[]>([]);
  const [links, setLinks] = useState<{ x1: number; y1: number; x2: number; y2: number }[]>([]);

  // 产品团队卡 → 五线连接线：静态一次性量取（禁动画红线，无 transition/
  // animation；数据每次刷新（轮询换 data 引用）与 spec 视图切换时重量——
  // specSel 切换改变 LaneCard 活动区高度，当前锚点（团队卡底部/分区顶）
  // 虽不受影响，随切换重量一次，避免后续布局演进让锚点依赖卡片列内容高度
  // 时连接线静默错位）。
  // 容器尺寸监听（2026-11-04 用户指令：收起侧栏等外部容器宽度变化后连线
  // 必须保持对齐）用 ResizeObserver 挂 containerRef——内容区宽度随壳层
  // 侧栏折叠/展开变化时不触发 window resize（视口尺寸没变），仅监听窗口
  // 会漏掉这类变化致连线错位（11-04 用户实测翻车）；RO 观察容器自身盒尺
  // 寸，覆盖窗口 resize 与壳层布局变化两类来源。RO 初次 observe 即回调
  // 一次，与下方手动 measure 首测重叠无害（幂等）。
  // hooks 置于早退分支前（rules of hooks）；specSel 以序列化标量入 deps
  // （对象身份不可稳定比较，标量与 spec-runs refreshKey 同口径）；量取在
  // layout effect 内、setLinks 触发的重渲染不再进本 effect，无回环。
  const specSelKey = specSel ? `${specSel.project}|${specSel.spec}` : '';
  useLayoutEffect(() => {
    if (!data) return;
    const measure = () => {
      const cont = containerRef.current;
      const team = teamRef.current;
      if (!cont || !team) return;
      const cb = cont.getBoundingClientRect();
      const tb = team.getBoundingClientRect();
      // 映射源按当前分区数截断：zoneRefs 只写不清，分区数收缩（项目筛选
      // 等，组件未卸载）时数组 length 残留旧渲染槽位，先截断再量取，杜绝
      // 任何与当前渲染错位的陈旧引用画出幽灵连线（code-review b676fecbdc81）
      const zonesNow = data?.zones;
      zoneRefs.current.length = Array.isArray(zonesNow) ? zonesNow.length : 0;
      const x1 = tb.left + tb.width / 2 - cb.left;
      const y1 = tb.bottom - cb.top;
      setLinks(
        zoneRefs.current
          .filter((el): el is HTMLElement => !!el)
          .map((el) => {
            const b = el.getBoundingClientRect();
            return { x1, y1, x2: b.left + b.width / 2 - cb.left, y2: b.top - cb.top };
          }),
      );
    };
    measure();
    const ro = new ResizeObserver(measure);
    if (containerRef.current) ro.observe(containerRef.current);
    return () => ro.disconnect();
  }, [data, specSelKey]);

  if (error && !data) return <ScreenErrorPlaceholder error={error} onRetry={retry} />;
  // 壳先出（add-dashboard-shell-first-loading 4.3）：整屏 Spin 退役，org 变体
  // 屏幕框架 + 卡片骨架（分区标题为花名册派生数据面，标题位骨架条）
  if (!data) return <ScreenLoading variant="org" />;
  // 后端对未知项目返回 200+error 字典（routes/command_center_routes.py 有意
  // 兼容契约：改 404 会翻转成整页错误），useScreenResource 只透传 HTTP 层
  // error——内嵌 error 字段在此消费并整页透出，避免错误响应落入分区
  // 「无卡片」空态被静默吞掉（错误体不带 zones，不得进下方渲染）
  // （code-review e8779917ea12，同 PipelineBoard data.error 先例）
  if (data.error) {
    return (
      <Alert
        style={{ marginBottom: 12 }}
        type="warning"
        showIcon
        message={intl.formatMessage({ id: 'commandCenter.org.queryFailed' }, { error: data.error })}
      />
    );
  }
  // 团队卡四格标签与 LaneCard 的 L 同口径取一次复用，不再四处重复求值
  // windowLabels(win)（code-review 8ec64a33e3b3）
  const L = windowLabels(win);
  // 组织图行内容最小宽（2026-11-04 自适应改版）：分区列 grid 轨道下限之和
  // （N×270 + (N-1)×14 列距 + 2×32 行内边距）。containerRef 以此为 minWidth
  // 下限——块级 auto 宽 + minWidth 天然表达 max(100%, 该值)：宽视口随壳层
  // 内容区流式撑满，窄视口定宽出横向滚动；连接线 SVG 坐标层随之全程铺满
  // 内容宽，零脚本量宽。
  // zones 缺失/非数组兜底（契约漂移、旧后端 200 响应缺 zones 时直读
  // .length/.map 会抛 TypeError 整屏崩溃；与同文件 activity_14d/summary.specs
  // 的 Array.isArray 兜底同口径），空数组自然落零分区空态——ORG_MIN_WIDTH、
  // grid 列数与渲染统一走本兜底值（code-review 937daf9f5bc7）
  const zones: CommandCenterOrg['zones'] = Array.isArray(data.zones) ? data.zones : [];
  const ORG_MIN_WIDTH =
    zones.length * LANE_CARD_MIN_WIDTH + (zones.length - 1) * 14 + 64;
  // 需求数量格底色（嵌套三元展开为 if/else 局部变量：项目清单禁嵌套三元，
  // code-review item 97ea9c6cbb9c）——选中态常亮 > hover 提亮 > 透明，
  // 判序与原三元链一致
  let specCellBg: string = 'transparent';
  if (specSel) {
    specCellBg = SPEC_CELL_SELECTED_BG;
  } else if (specCellHover) {
    specCellBg = SPEC_CELL_HOVER_BG;
  }
  return (
    <div>
      {/* 后台刷新失败保留旧数据（静默轮询恢复），内联提示不阻塞视图 */}
      {error ? (
        <Alert
          style={{ marginBottom: 12 }}
          type="warning"
          showIcon
          message={intl.formatMessage({ id: 'commandCenter.org.refreshFailed' }, { error })}
        />
      ) : null}
      {/* spec-runs 刷新失败（add-command-center-spec-view 4.3）：保留上轮
          数据既有口径，屏级 Alert 内联提示；归属比对防切换 specSel 静默重拉
          窗口期透出上一选择的旧错误（code-review fd4f398473e8） */}
      {specSel && specRunsError && specRunsErrorOwner === specSelKey ? (
        <Alert
          style={{ marginBottom: 12 }}
          type="warning"
          showIcon
          message={intl.formatMessage({ id: 'commandCenter.org.specRoundsRefreshFailed' }, { error: specRunsError })}
        />
      ) : null}
      {/* spec-runs 响应内嵌 error 字典（未知项目/必填缺失的 200 同族契约）：
          与 specRunsError 同形态内联透出，否则静默落「加载中」占位空态；
          错误体不进 lanes 渲染仍由 specRunsForSel 一致性守卫保证
          （code-review e8779917ea12）。Alert 消费 specRunsErrorForSel
          守卫结果而非原始 specRuns——切换选中后新响应到达前旧响应（含旧
          错误体）仍残留于 hook data，直读会把上一选择的错误透出到当前
          选中语境（code-review 856d8fca7fca）；错误守卫按 project 匹配，
          覆盖只回显 project 的 project-not-found 错误体
          （code-review 3aa8740ff4d1） */}
      {specSel && specRunsErrorForSel?.error ? (
        <Alert
          style={{ marginBottom: 12 }}
          type="warning"
          showIcon
          message={intl.formatMessage({ id: 'commandCenter.org.specRoundsQueryFailed' }, { error: specRunsErrorForSel.error })}
        />
      ) : null}
      {/* 双向滚动容器（2026-10-28 定稿：五线不换行，宽度不足出横向滚动条；
          定高=视口减壳层 chrome，纵向也走本容器——两条滚动条常驻视口边缘
          可见，不再藏在内容底部折叠线之下；内容层 containerRef 随滚动整体
          平移，连接线坐标层与卡片同源不脱节） */}
      <div
        // 扣减值单源 shared.SCREEN_CHROME_OFFSET（ProLayout 顶栏 / embed 行壳位
        // + 页面 padding-top + 页签条；unified-page-title-bar 页头退役后重算并
        // 实拍校准，口径见 shared.ts 注释）
        style={{
          height: `calc(100vh - ${SCREEN_CHROME_OFFSET}px)`,
          overflow: 'auto',
        }}
        className="cmdcenter-hscroll"
      >
        <div
          ref={containerRef}
          style={{ position: 'relative', minWidth: ORG_MIN_WIDTH }}
        >
          {/* 产品团队汇总卡（2026-10-28 追加；三格指标口径见后端 summary 派生） */}
          <div
            ref={teamRef}
            style={{
              position: 'relative',
              width: 'fit-content',
              minWidth: 560,
              // 下间距即连接线垂直段长度（2026-10-29 用户定稿 14→24px：原
              // 折线垂直段太短）
              margin: '0 auto 24px',
              // Bento 磁贴框（2026-11-06 用户指令，shared 单源）
              border: `1px solid ${CARD_FRAME_BORDER}`,
              borderRadius: 12,
              boxShadow: CARD_FRAME_SHADOW,
              background: CARD_BG,
              padding: '12px 18px 10px',
            }}
          >
            <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 8, textAlign: 'center' }}>
              {project
                ? intl.formatMessage({ id: 'commandCenter.org.teamNamed' }, { project })
                : intl.formatMessage({ id: 'commandCenter.org.teamAll' })}
            </div>
            <div style={{ display: 'flex', gap: 20 }}>
              {/* 需求数量格 = spec 视图入口（add-command-center-spec-view
                  4.2）：cursor pointer + hover 纯色提亮 + 值下 dotted 下划线
                  暗示；选中态底色常亮标识当前模式。toggle 语义：选中态再点
                  =退出（经 onOpenChange 单点分派，避免双击双发）；未选中态
                  点击弹 antd Popover 下拉（开箱动画与全站 antd Modal 既有
                  口径一致，不属静态渲染红线约束的列表 DOM）。键盘可达对齐
                  LaneActionRow / activities 页 anchorActivate 口径：
                  role=button+tabIndex+Enter/Space 激活（code-review
                  8d253bb2c6fb）。 */}
              <Popover
                trigger="click"
                placement="bottom"
                open={pickerOpen}
                onOpenChange={(o) => {
                  if (specSel) {
                    // 选中态点击 = 退出 spec 视图回实时模式（不弹下拉）
                    if (o) onSpecViewChange?.(null);
                    return;
                  }
                  // 打开分支重置搜索词（code-review feca3dc3ae8d）：残词过滤
                  // 会让下次打开的残集被误读为「无活跃 SPEC」空态
                  if (o) setPickerQuery('');
                  setPickerOpen(o);
                }}
                content={
                  <SpecPicker
                    entries={specsList ?? []}
                    allProjects={!project}
                    query={pickerQuery}
                    onQueryChange={setPickerQuery}
                    onPick={(e) => {
                      onSpecViewChange?.({ project: e.project, spec: e.spec });
                      setPickerOpen(false);
                    }}
                  />
                }
              >
                <div
                  role="button"
                  tabIndex={0}
                  // 键盘激活同 LaneActionRow / anchorActivate 口径（Enter+
                  // Space 同触发，Space preventDefault 防滚动；code-review
                  // 8d253bb2c6fb）：状态变更与 Popover click 触发路径等效——
                  // 选中态激活=退出 spec 视图（onOpenChange 选中态分支同款），
                  // 未选中态=开合 SPEC 下拉（打开分支重置搜索词，同
                  // onOpenChange 打开分支）
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      if (specSel) {
                        onSpecViewChange?.(null);
                      } else if (pickerOpen) {
                        setPickerOpen(false);
                      } else {
                        setPickerQuery('');
                        setPickerOpen(true);
                      }
                    }
                  }}
                  onMouseEnter={() => setSpecCellHover(true)}
                  onMouseLeave={() => setSpecCellHover(false)}
                  style={{
                    flex: 1,
                    minWidth: 0,
                    cursor: 'pointer',
                    borderRadius: 6,
                    padding: '2px 8px',
                    margin: '-2px -8px',
                    background: specCellBg,
                  }}
                >
                  <MetricCell
                    value={fmtMetric(data.summary?.spec_count)}
                    label={L.teamSpecs}
                    center
                    clickHint
                    selected={!!specSel}
                  />
                </div>
              </Popover>
              <MetricCell
                value={fmtMetric(data.summary?.runs_total)}
                label={L.teamRuns}
                divided
                center
              />
              <MetricCell
                value={fmtDurationSeconds(data.summary?.duration_total)}
                label={L.teamDuration}
                divided
                center
              />
              <MetricCell
                value={fmtUsd(data.summary?.cost_total)}
                label={L.teamCost}
                divided
                center
              />
            </div>
          </div>
          {/* 连接线静态 SVG（衬底；卡片定位元素后绘自然覆盖其上）。折线形：
              自团队卡底部中点垂直下行至中位线，水平横移至目标列中点，再
              垂直接入列顶（2026-10-28 用户定稿改折线连接）。描边为半透明
              色——逐条画整段折线会让共享段（干道/水平母线）叠画多层而
              加深受色（2026-10-29 用户取证「颜色不一致」），故按几何去重
              拆三组各画一次：干道一条 + 母线一条 + 各列垂尾，色值恒匀。
              2026-10-29 用户定稿加深加粗（LINK_STROKE + 1.5）。 */}
          {links.length ? (
            <svg
              width="100%"
              height="100%"
              style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}
              role="img"
              aria-label={intl.formatMessage({ id: 'commandCenter.org.linksAria' })}
            >
              {(() => {
                const { x1, y1 } = links[0];
                // 母线中位线基准取各列接顶高度 y2 的最小值而非第 0 列值
                // （code-review edeef74ad012）：当前 grid alignItems:'start'
                // 使各分区 section 顶对齐、y2 恒等，数值与原第 0 列取值完全
                // 一致（零视觉变化）；未来分区顶部不等高时母线仍锚定最高列
                // 顶，各列垂尾自母线向下接入各自 l.y2 不悬空。上方
                // links.length 短路已保证非空，无需空数组防御。
                const my = (y1 + Math.min(...links.map((l) => l.y2))) / 2;
                const xs = links.map((l) => l.x2);
                const left = Math.min(...xs, x1);
                const right = Math.max(...xs, x1);
                return (
                  <g stroke={LINK_STROKE} strokeWidth={1.5} fill="none">
                    <path d={`M${x1} ${y1} L${x1} ${my}`} />
                    <path d={`M${left} ${my} L${right} ${my}`} />
                    {links.map((l, i) => (
                      <path key={i} d={`M${l.x2} ${my} L${l.x2} ${l.y2}`} />
                    ))}
                  </g>
                );
              })()}
            </svg>
          ) : null}
          {/* 分区纵列（2026-10-28 定稿五线纵列单行不换行；2026-11-04 用户
              指令改自适应：grid 均分——列宽 minmax(270px,1fr)，下限单源
              LANE_CARD_MIN_WIDTH、上限不限；行左右各留 32px 内边距，剩余
              宽度全部分配给卡片，纯 CSS 实现禁脚本算宽。窄视口由外层
              containerRef minWidth 兜底出横向滚动，与流水线屏
              minmax+minWidth 同款习语） */}
          <div
            style={{
              position: 'relative',
              display: 'grid',
              // repeat() 计数须为正整数：花名册空响应兜底 1 列，防 repeat(0,…
              // ) 非法 CSS 使整条 grid-template-columns 声明失效（code-review
              // bc5583bbf2c3；零分区时无子项渲染，轨数不影响空数据呈现）
              gridTemplateColumns: `repeat(${Math.max(1, zones.length)}, minmax(${LANE_CARD_MIN_WIDTH}px, 1fr))`,
              gap: 14,
              padding: '0 32px',
              boxSizing: 'border-box',
              alignItems: 'start',
            }}
          >
            {zones.map((z, i) => {
              // 分区内 cards 同口径兜底：缺 cards / 漂移为非数组的分区按零
              // 卡片渲染（同 PipelineBoard col.cards 先例），与上方 zones 兜
              // 底针对的契约漂移同源，直读 .map 会抛 TypeError 整屏崩溃
              // （code-review 55132506a89f）
              const cards = Array.isArray(z.cards) ? z.cards : [];
              return (
              <section
                key={z.zone}
                ref={(el) => {
                  zoneRefs.current[i] = el;
                }}
              >
                <div
                  style={{
                    fontSize: 13,
                    fontWeight: 600,
                    color: TEXT_SUB,
                    marginBottom: 8,
                    textAlign: 'center',
                  }}
                >
                  {z.zone}
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  {cards.map((c) => {
                    // 该车道轮次派生（嵌套三元展开为 if/else 局部变量：项目
                    // 清单禁嵌套三元，code-review item 97ea9c6cbb9c）——
                    // 判序与原三元链一致（先 specSel 后 specRunsForSel），
                    // 双真值才取轮次，否则 null
                    let laneRounds: SpecRound[] | null = null;
                    if (specSel && specRunsForSel) {
                      laneRounds = laneSpecRounds(specRunsForSel.lanes, c.lane);
                    }
                    return (
                      <LaneCard
                        key={c.lane}
                        card={c}
                        win={win}
                        onOpenRun={setRunView}
                        specSel={specSel}
                        specRounds={laneRounds}
                      />
                    );
                  })}
                </div>
              </section>
              );
            })}
          </div>
        </div>
      </div>
      {/* 运行记录弹窗（spec 时间轴「查看运行记录」同款最大化窗口） */}
      <RunRecordModal
        runId={runView?.run_id ?? null}
        project={runView?.project ?? ''}
        onClose={() => setRunView(null)}
      />
    </div>
  );
}
