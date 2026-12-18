/**
 * 处置链页签（redesign-chain-panel-ui：bento 卡片重绘）
 *
 * UI 真相源：specs/redesign-chain-panel-ui/prototype/index.html（视觉/布局/
 * 交互以原型为准）。Admin→Arbiter→Human 自动处置链的观测面，五段 bento——
 * 统计行（5 磁贴）→ 人工队列（置首，空则整卡不渲染，内嵌裁决面板）→
 * 链在办（行卡 + 点击处置过程视图）→ 签名配额（按 spec 分组 + 双芯片）→
 * 上升件全量（行卡 + 分段筛选 + 详情抽屉）。数据源 /api/chain
 * （data/admin_alerts.py chain_overview 单读聚合）；项目筛选 Select 由宿主页
 * （activities）在统一标题栏 filters 槽位渲染，本组件只持有数据与轮询。
 *
 * 只读纪律（分层）：视图主面零写动作；唯一执行面是人工队列内嵌裁决（复用
 * alert-resolve 闭环端点，与「告警记录」同款交互），上升件全量/详情抽屉为
 * 纯只读预览。30s 轮询对齐人观测频率；页签失活即卸载，轮询随卸载自动停止。
 *
 * 有意偏离原型的两处（对齐仓库单源而非原型近似值）：严重度配色沿用
 * alert-shared SEV_COLOR 单源（major=orange，与告警记录页签同词表，不引入
 * 跨页签双色）；时间格式化沿用 fmtDate（MM-DD HH:mm:ss，比原型 MM-DD HH:mm
 * 多秒位，属既有共享组件精度）。
 */
import { Alert, App as AntdApp, Button, Drawer, Empty, Input, Popover, Radio, Select, Tag, Timeline } from 'antd';
// 「壳先出」共用骨架预设（add-dashboard-shell-first-loading 1.1/4.2）：数据未到
// 时链在办/签名配额/上升件卡体的静态占位单源
import { PageSkeletonTableRows } from '@/components/PageSkeleton';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from 'react';
// 文案经 useIntl / getIntl（add-framework-i18n-zh-en 3.4：本页自有静态中文文案
// 迁 i18n 目录；sevTag/outcomeChips 等模块级纯函数渲染期取值走 getIntl）
import { getIntl, useIntl } from '@umijs/max';
import { getChainOverview, markAlertHandled, autoExecBadge, autoExecCountdown, statusMeta } from '@/services/dashboard';
import type {
  AlertChoice,
  AlertItem,
  ChainEscalationItem,
  ChainInFlightItem,
  ChainOverviewData,
  ChainSignatureQuota,
} from '@/services/dashboard';
import { AlertPayloadEditor, payloadNeedsEditor } from '@/hooks/useAlertAdjudication';
import { AlertAdjudicationExec, alertResolveMsgOf, choiceSelOf, noteOf, useAlertAdjudication } from '@/hooks/useAlertAdjudication';
import type { AlertAdjudication } from '@/hooks/useAlertAdjudication';
import AdminRunModal from './AdminRunModal';
import { SEV_COLOR, SEV_LABEL, fmtDate, signalTypeLabel } from '@/components/alert-shared';
import { fmtDuration } from '@/utils/duration';
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const DSH_BG_SOFT = 'var(--fenix-bg-soft)';
const DSH_ERROR = 'var(--fenix-error)';
const DSH_LINK = 'var(--fenix-link)';
const DSH_TEXT = 'var(--fenix-text)';
const DSH_TEXT_CAPTION = 'var(--fenix-text-caption)';
const DSH_TEXT_SECONDARY = 'var(--fenix-text-secondary)';
const DSH_TEXT_TERTIARY = 'var(--fenix-text-tertiary)';
const DSH_WARNING = 'var(--fenix-warning)';
import { useIsMobile } from '@/hooks/useIsMobile';

// 轮询周期：与设置页链配置热更新（30s）同拍——观测面无需更快
const REFRESH_MS = 30_000;

// DSH token 色（code-review item 9c524b0c1927：由字面值双写改为 '@/theme'
// 单源 import，消除主题改色漂移面；hair/hover/chipHair 在 theme.ts 无单源键
// ——DSH_SPLIT/DSH_BORDER 系是黑 alpha 档中性灰，与这三枚蓝灰原型色不同调，
// 保留原型字面值。chipHair 仅消费于 EscDetailDrawer 裁决选项芯片描边的
// 非 destructive 档（code-review item 12f23435e91e 收编登记））
const T = {
  text: DSH_TEXT,
  text2: DSH_TEXT_SECONDARY,
  text3: DSH_TEXT_TERTIARY,
  text4: DSH_TEXT_CAPTION,
  // 横线/悬停/小标签边双档化（2026-11-25 用户指令「亮横线降亮度做浅灰」）：
  // 值经 global.less --fenix-chain-* 双档（浅档历史字节，深档 #545557 浅灰）
  hair: 'var(--fenix-chain-hair)',
  soft: DSH_BG_SOFT,
  hover: 'var(--fenix-chain-hover)',
  chipHair: 'var(--fenix-chain-chip-hair)',
  err: DSH_ERROR,
  warn: DSH_WARNING,
  link: DSH_LINK,
} as const;

// 原型小标签统一形态（11px / 18px 行高 / 6px 水平内边距）
const tagSm = { fontSize: 11, lineHeight: '18px', padding: '0 6px' } as const;

// 相位标签迁 i18n 目录（add-framework-i18n-zh-en 3.4）：存键名，phaseLabel
// 渲染期经 getIntl 取当前 locale 文案（zh 目录值与原字面逐字一致）
const PHASE_META: Record<string, { labelId: string; color: string }> = {
  admin: { labelId: 'ops.chain.phase.admin', color: 'blue' },
  arbiter: { labelId: 'ops.chain.phase.arbiter', color: 'purple' },
};

function phaseLabel(phase?: string): string {
  const meta = phase ? PHASE_META[phase] : undefined;
  return meta ? getIntl().formatMessage({ id: meta.labelId }) : phase || '—';
}

// 链终点短标签（endpoint_kind 封闭词表；未知值回退原文不臆造归因）。
// 标签迁 i18n 目录：存键名，endpointLabel 渲染期经 getIntl 取当前 locale 文案
const ENDPOINT_META: Record<string, string> = {
  'quota-exhausted': 'ops.chain.endpoint.quotaExhausted',
  'dead-man-permanent': 'ops.chain.endpoint.deadManPermanent',
  'arbiter-escalated': 'ops.chain.endpoint.arbiterEscalated',
  'arbiter-unavailable': 'ops.chain.endpoint.arbiterUnavailable',
};

function endpointLabel(kind: string): string {
  const id = ENDPOINT_META[kind];
  return id ? getIntl().formatMessage({ id }) : kind;
}

/** 签名展示主体（按 granularity 分派）：subject 粒度显主体键、type 粒度
 * 显「(类型级)」、spec 粒度显 spec——各自缺失回退占位文案（占位文案迁
 * i18n 目录，渲染期经 getIntl 取值） */
function subjectLabel(row: { spec?: string; subject?: string; granularity: string }) {
  const intl = getIntl();
  if (row.granularity === 'subject') return row.subject || intl.formatMessage({ id: 'ops.chain.subject.missingKey' });
  if (row.granularity === 'type') return intl.formatMessage({ id: 'ops.chain.subject.typeLevel' });
  return row.spec || intl.formatMessage({ id: 'ops.chain.subject.unknown' });
}

function sevTag(sev?: string) {
  return (
    <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color={SEV_COLOR[sev || ''] || 'default'}>
      {SEV_LABEL[sev || ''] || sev || getIntl().formatMessage({ id: 'common.status.unknown' })}
    </Tag>
  );
}

/** 耗时格式化：分钟不可得显「—」不伪 0；数值段改走 utils.duration 共享单源
 * fmtDuration（code-review item 50f7d9f31fde：硬编码 m/h 单位经 i18n 词条取值，
 * 与全站时长口径一致） */
function fmtDur(min: number | null) {
  if (min == null) return '—';
  return fmtDuration(min * 60);
}

/** 入链耗时（started_at → 分钟；脏值/缺失 null——显「—」不伪 0） */
function elapsedMin(startedAt?: string) {
  const t = startedAt ? Date.parse(startedAt) : NaN;
  return Number.isFinite(t) ? Math.max(0, Math.round((Date.now() - t) / 60000)) : null;
}

/** 该签名在办件梯（Admin n/N → Arbiter n/N → 人工；当前相强调、已过相置灰）。
 * used null（签名无计数条目，联查 fail-open）显「—/N」不伪 0 */
function InFlightStepper({ it }: { it: ChainInFlightItem }) {
  const intl = useIntl();
  const steps = [
    { key: 'admin', label: 'Admin', used: it.admin_attempts_used, cap: it.admin_cap, hasBar: true },
    { key: 'arbiter', label: 'Arbiter', used: it.arbiter_rulings, cap: it.arbiter_cap, hasBar: true },
    { key: 'manual', label: intl.formatMessage({ id: 'ops.chain.step.manual' }), used: null as number | null, cap: null as number | null, hasBar: false },
  ];
  const curIdx = steps.findIndex((s) => s.key === it.phase);
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
      {steps.map((s, i) => {
        // 嵌套三元展开为 if/else（项目清单禁嵌套三元，code-review item 97ea9c6cbb9c）
        let state = 'future';
        if (i === curIdx) {
          state = 'cur';
        } else if (curIdx > i) {
          state = 'done';
        }
        // 嵌套三元展开为 if/else（项目清单禁嵌套三元，code-review item 97ea9c6cbb9c）
        let labelColor: string;
        if (state === 'cur') {
          labelColor = T.text;
        } else if (state === 'done') {
          labelColor = T.text3;
        } else {
          labelColor = T.text4;
        }
        // 嵌套三元展开为 if/else（项目清单禁嵌套三元，code-review item 97ea9c6cbb9c）
        let barColor: string | null = null;
        if (s.hasBar) {
          if (state === 'cur') {
            barColor = T.warn;
          } else if (state === 'done') {
            barColor = T.text3;
          } else {
            barColor = 'transparent';
          }
        }
        return (
          <span key={s.key} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
            <span style={{ color: labelColor, fontWeight: state === 'cur' ? 600 : 400 }}>{s.label}</span>
            {s.cap != null && (
              <span className="ov-mono" style={{ color: T.text3, fontVariantNumeric: 'tabular-nums' }}>
                {s.used ?? '—'}/{s.cap}
              </span>
            )}
            {barColor !== null && (
              <span style={{ width: 72, height: 4, borderRadius: 2, background: T.hair, overflow: 'hidden', display: 'inline-block' }}>
                <span style={{ display: 'block', height: '100%', width: '100%', background: barColor }} />
              </span>
            )}
            {i < steps.length - 1 && <span style={{ color: T.text4, fontSize: 12 }}>→</span>}
          </span>
        );
      })}
    </div>
  );
}

/** 配额静态填充条（56×4）：耗尽红/顶格橙/正常灰 */
function quotaBarColor(used: number, cap: number, exhausted: boolean) {
  if (exhausted) return T.err;
  if (cap > 0 && used >= cap) return T.warn;
  return T.text3;
}

function QuotaChip({ label, used, cap, exhausted }: { label: string; used: number; cap: number; exhausted: boolean }) {
  const pct = cap > 0 ? Math.min(100, Math.round((used * 100) / cap)) : 0;
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
      <span style={{ fontSize: 11, color: T.text3 }}>{label}</span>
      <span className="ov-mono" style={{ fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
        {used}/{cap}
      </span>
      <span style={{ width: 56, height: 4, borderRadius: 2, background: T.hair, overflow: 'hidden', display: 'inline-block' }}>
        <span style={{ display: 'block', height: '100%', width: `${pct}%`, borderRadius: 2, background: quotaBarColor(used, cap, exhausted) }} />
      </span>
    </span>
  );
}

/** 签名链上结果标签（原型 outcomeChips）：待人工红/已收口绿/耗尽红/顶格橙/无上升件灰字 */
function outcomeChips(s: ChainSignatureQuota) {
  const intl = getIntl();
  const chips: ReactNode[] = [];
  const closed = s.esc_total - s.esc_pending;
  if (s.esc_pending > 0)
    chips.push(
      <Tag key="p" style={{ ...tagSm, marginInlineEnd: 0 }} color="volcano">
        {intl.formatMessage({ id: 'ops.chain.chip.pendingManual' }, { count: s.esc_pending })}
      </Tag>,
    );
  if (closed > 0)
    chips.push(
      <Tag key="c" style={{ ...tagSm, marginInlineEnd: 0 }} color="green">
        {intl.formatMessage({ id: 'ops.chain.chip.closed' }, { count: closed })}
      </Tag>,
    );
  if (s.exhausted)
    chips.push(
      <Tag key="e" style={{ ...tagSm, marginInlineEnd: 0 }} color="red">
        {intl.formatMessage({ id: 'ops.chain.endpoint.quotaExhausted' })}
      </Tag>,
    );
  else if (s.admin_cap > 0 && s.admin_attempts >= s.admin_cap)
    chips.push(
      <Tag key="af" style={{ ...tagSm, marginInlineEnd: 0 }} color="orange">
        {intl.formatMessage({ id: 'ops.chain.chip.adminFull' })}
      </Tag>,
    );
  else if (s.arbiter_cap > 0 && s.arbiter_rulings >= s.arbiter_cap)
    chips.push(
      <Tag key="rf" style={{ ...tagSm, marginInlineEnd: 0 }} color="orange">
        {intl.formatMessage({ id: 'ops.chain.chip.arbiterFull' })}
      </Tag>,
    );
  if (!chips.length)
    chips.push(
      <span key="n" style={{ fontSize: 12, color: T.text4 }}>
        {intl.formatMessage({ id: 'ops.chain.chip.none' })}
      </span>,
    );
  return chips;
}

// fix e68e3a3cb707: 可点行/下钻元素补键盘可达——对齐本页 anchorActivate 助手
// （activities/index.tsx fix 15e5748a5a7c）与 OrgGrid LaneActionRow 口径：
// Enter/Space 激活，Space preventDefault 防激活同时滚动页面
function keyActivate(handler: () => void) {
  return (e: ReactKeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handler();
    }
  };
}

// ── 上升件行（人工队列 / 全量共用，原型 EscRow） ──

function EscRow({
  esc,
  sig,
  onClick,
}: {
  esc: ChainEscalationItem;
  /** 同签名配额条目（联查上限；缺省 null 上限显「—」不伪 0） */
  sig: ChainSignatureQuota | null;
  onClick: () => void;
}) {
  // 链痕计数（chain_context 终点时刻配额快照；链外记录缺 chain 显「—」）
  const usedAdmin = esc.chain?.admin_attempts_used;
  const usedArb = esc.chain?.arbiter_rulings;
  // 自动执行徽标与 grace 倒计时（add-adjudication-auto-exec 5.2）：徽标
  // 独立于「已收口」（表达执行者是策略引擎，非静默混入人工闭环）；倒计时
  // 仅满足条件的 pending 告警渲染（推荐明确 + 可逆档）
  const autoBadge = autoExecBadge(esc);
  const countdown = autoExecCountdown(esc);
  const intl = useIntl();
  return (
    <div
      // 类名供 global.less 挂 :focus-visible 键盘焦点环（伪类无法内联）
      className="ov-esc-row"
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={keyActivate(onClick)}
      style={{ padding: '10px 14px', cursor: 'pointer' }}
      onMouseEnter={(e) => (e.currentTarget.style.background = T.hover)}
      onMouseLeave={(e) => (e.currentTarget.style.background = '')}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {sevTag(esc.severity)}
        {/* 2026-11-13 用户指令：事件代号改中文名（未收录回退原码），原码
            title 悬停可见 */}
        <span style={{ fontSize: 13, fontWeight: 600 }} title={esc.signal_type}>
          {signalTypeLabel(esc.signal_type)}
        </span>
        <span style={{ fontSize: 12, color: T.text3 }}>
          {esc.spec || intl.formatMessage({ id: 'ops.chain.subject.specFallback' })} · {esc.project || '—'}
        </span>
        {esc.chain?.endpoint_kind && (
          <Tag style={{ ...tagSm, marginInlineEnd: 0 }}>{endpointLabel(esc.chain.endpoint_kind)}</Tag>
        )}
        {esc.handled ? (
          <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color="green">{intl.formatMessage({ id: 'ops.chain.tag.closed' })}</Tag>
        ) : (
          <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color="volcano">{intl.formatMessage({ id: 'ops.chain.tag.pendingManual' })}</Tag>
        )}
        {autoBadge && (
          <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color={autoBadge.color}>{autoBadge.label}</Tag>
        )}
        {countdown && (
          <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color={countdown.done ? 'gold' : 'geekblue'}>
            {countdown.text}
          </Tag>
        )}
        <span className="ov-ellipsis" style={{ flex: 1 }} />
        <span style={{ fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums' }}>
          {fmtDate(esc.created, { withYear: false })}
        </span>
      </div>
      <div
        style={{
          marginTop: 5,
          color: T.text,
          fontSize: 13,
          lineHeight: '20px',
          display: '-webkit-box',
          WebkitLineClamp: 2,
          WebkitBoxOrient: 'vertical',
          overflow: 'hidden',
        }}
      >
        {esc.description || '—'}
      </div>
      <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums' }}>
        <span>
          Admin {usedAdmin ?? '—'}/{sig?.admin_cap ?? '—'} → Arbiter {usedArb ?? '—'}/{sig?.arbiter_cap ?? '—'}
        </span>
        {(esc.choices?.length ?? 0) > 0 && (
          <span>{intl.formatMessage({ id: 'ops.chain.choiceCount' }, { count: esc.choices!.length })}</span>
        )}
        {/* fix 4f74105ecd21: 仅超长才截断加省略号，短 id 完整展示（与在办行口径一致） */}
        {esc.chain?.chain_id && (
          <span className="ov-mono">
            {esc.chain.chain_id.length > 22 ? `${esc.chain.chain_id.slice(0, 22)}…` : esc.chain.chain_id}
          </span>
        )}
      </div>
    </div>
  );
}

/** 上升件详情抽屉（640px 只读预览，原型 EscDrawer）：描述/证据/链痕
 * Timeline/建议处置/裁决选项只读 + 只读纪律提示；抽屉零执行按钮 */
function EscDetailDrawer({
  esc,
  sig,
  onClose,
}: {
  esc: ChainEscalationItem | null;
  sig: ChainSignatureQuota | null;
  onClose: () => void;
}) {
  const isMobile = useIsMobile();
  const intl = useIntl();
  const steps: { color: string; children: ReactNode }[] = [];
  if (esc) {
    steps.push({
      color: 'gray',
      children: (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.timeline.entered' })}</div>
          <div className="ov-mono" style={{ fontSize: 11, color: T.text3 }}>{esc.chain?.chain_id || '—'}</div>
          <div style={{ fontSize: 12, color: T.text3 }}>
            {intl.formatMessage(
              { id: 'ops.chain.timeline.signature' },
              { signature: esc.chain?.signature || '—', date: fmtDate(esc.created, { withYear: false }) },
            )}
          </div>
        </div>
      ),
    });
    steps.push({
      color: 'blue',
      children: (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            {intl.formatMessage(
              { id: 'ops.chain.timeline.adminPhase' },
              { used: esc.chain?.admin_attempts_used ?? '—', cap: sig?.admin_cap ?? '—' },
            )}
          </div>
          {esc.chain?.handoff_reason && (
            <div style={{ color: T.text2, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
              {esc.chain.handoff_reason}
            </div>
          )}
        </div>
      ),
    });
    steps.push({
      color: 'purple',
      children: (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            {intl.formatMessage(
              { id: 'ops.chain.timeline.arbiterPhase' },
              { used: esc.chain?.arbiter_rulings ?? '—', cap: sig?.arbiter_cap ?? '—' },
            )}
          </div>
          {esc.chain?.arbiter_run_id && (
            <div className="ov-mono" style={{ fontSize: 11, color: T.text3 }}>run {esc.chain.arbiter_run_id}</div>
          )}
        </div>
      ),
    });
    steps.push({
      color: esc.handled ? 'green' : 'red',
      children: (
        <div>
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            {esc.handled
              ? intl.formatMessage({ id: 'ops.chain.timeline.endpointClosed' })
              : intl.formatMessage({ id: 'ops.chain.timeline.endpointPending' })}
          </div>
          <div style={{ fontSize: 12, color: T.text3 }}>
            {(esc.chain?.endpoint_kind ? endpointLabel(esc.chain.endpoint_kind) : '—')
              + (esc.handled ? ` · ${fmtDate(esc.handled_at, { withYear: false })}` : '')
              + (esc.handled && esc.close_cause ? ` · ${esc.close_cause}` : '')}
          </div>
          {esc.chain?.endpoint_reason && (
            <div style={{ color: T.text2, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
              {esc.chain.endpoint_reason}
            </div>
          )}
        </div>
      ),
    });
  }
  return (
    <Drawer
      open={!!esc}
      onClose={onClose}
      width={isMobile ? '100%' : 640}
      destroyOnHidden
      title={
        esc && (
          <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
            {sevTag(esc.severity)}
            <span style={{ fontSize: 14, fontWeight: 600 }}>{signalTypeLabel(esc.signal_type)}</span>
            {/* 原码保留在抽屉（用户指令改中文名后，日志/后端排障仍按代号检索） */}
            {esc.signal_type && (
              <span className="ov-mono" style={{ fontSize: 12, color: T.text3, fontWeight: 400 }}>
                {esc.signal_type}
              </span>
            )}
          </span>
        )
      }
    >
      {esc && (
        <div>
          <div style={{ fontSize: 12, color: T.text3 }}>
            {esc.spec || intl.formatMessage({ id: 'ops.chain.subject.specFallback' })} · {esc.project || '—'} · {fmtDate(esc.created, { withYear: false })}
            {esc.handled ? ` → ${fmtDate(esc.handled_at, { withYear: false })}` : ''}
          </div>
          <div style={{ marginTop: 14 }}>
            <div style={{ fontSize: 12, fontWeight: 600, color: T.text3, marginBottom: 6 }}>{intl.formatMessage({ id: 'ops.chain.detail.description' })}</div>
            <div style={{ fontSize: 13, lineHeight: '21px', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
              {esc.description || '—'}
            </div>
          </div>
          {esc.evidence && (
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: T.text3, marginBottom: 6 }}>{intl.formatMessage({ id: 'ops.chain.detail.evidence' })}</div>
              <div
                className="ov-mono"
                style={{
                  background: T.soft,
                  border: `1px solid ${T.hair}`,
                  borderRadius: 8,
                  padding: '10px 12px',
                  fontSize: 12,
                  lineHeight: '19px',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                  color: T.text2,
                }}
              >
                {esc.evidence}
              </div>
            </div>
          )}
          <div style={{ marginTop: 14 }}>
            <div style={{ fontSize: 12, fontWeight: 600, color: T.text3, marginBottom: 6 }}>{intl.formatMessage({ id: 'ops.chain.detail.chainTrail' })}</div>
            <Timeline items={steps} />
          </div>
          {esc.recommended_action && (
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: T.text3, marginBottom: 6 }}>{intl.formatMessage({ id: 'ops.chain.detail.recommended' })}</div>
              <div style={{ fontSize: 13, lineHeight: '21px', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                {esc.recommended_action}
              </div>
            </div>
          )}
          {(esc.choices?.length ?? 0) > 0 && (
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: T.text3, marginBottom: 6 }}>
                {intl.formatMessage({ id: 'ops.chain.detail.choicesReadonly' }, { count: esc.choices!.length })}
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {esc.choices!.map((c: AlertChoice, i: number) => (
                  <div
                    key={c.id || i}
                    style={{
                      border: `1px solid ${c.destructive ? T.err : T.chipHair}`,
                      borderRadius: 8,
                      padding: '6px 10px',
                      maxWidth: '100%',
                    }}
                  >
                    <div style={{ fontSize: 12, fontWeight: 600, color: c.destructive ? T.err : T.text }}>{c.label}</div>
                    {c.desc && <div style={{ fontSize: 11, color: T.text3, marginTop: 2 }}>{c.desc}</div>}
                  </div>
                ))}
              </div>
            </div>
          )}
          <div
            style={{
              marginTop: 12,
              padding: '8px 12px',
              background: T.soft,
              borderRadius: 8,
              fontSize: 12,
              color: T.text2,
            }}
          >
            {intl.formatMessage({ id: 'ops.chain.detail.readonlyNotice' })}
          </div>
        </div>
      )}
    </Drawer>
  );
}

// ── 人工队列行（EscRow + 内嵌裁决面板，round3 面板式三段布局） ──

function QueueRow({
  esc,
  sig,
  first,
  onOpen,
  onRefresh,
}: {
  esc: ChainEscalationItem;
  sig: ChainSignatureQuota | null;
  first: boolean;
  onOpen: () => void;
  onRefresh: () => void;
}) {
  // 每行独立裁决实例（MobileAlertRow 同款惯例）：hook 状态按告警 id 分键，
  // 行卡生命周期内互不串扰；执行成功经 onRefresh 重拉队列（该项移除）
  const adj = useAlertAdjudication();
  const { message } = AntdApp.useApp();
  const intl = useIntl();
  const isMobile = useIsMobile();
  const alert = esc as unknown as AlertItem;
  // 选择题/执行回显读取经 hook 导出的 choiceSelOf/alertResolveMsgOf 自有键
  // 防御（code-review item cae956fca7d0）：同 note 通道 noteOf 口径，id 撞
  // 继承键时裸读会取到原型函数对象，msg 恒真值渲染空 div
  const selChoiceId = choiceSelOf(adj, esc.id);
  const selChoice = (esc.choices || []).find((c) => c.id === selChoiceId);
  const msg = alertResolveMsgOf(adj, esc.id);
  // 消息色调映射（嵌套三元展开为 if/else：项目清单禁嵌套三元，
  // code-review item 97ea9c6cbb9c）
  let msgColor: string | undefined = undefined;
  if (msg?.tone === 'error') {
    msgColor = T.err;
  } else if (msg?.tone === 'warning') {
    msgColor = T.warn;
  } else if (msg) {
    msgColor = T.text3;
  }
  const hasChoices = (esc.choices?.length ?? 0) > 0;

  // 标记已处理防重（code-review item 4207183c0835）：state 是本次渲染快照，
  // 双击间隔小于一帧时两次调用都读到旧值、各自发出重复请求；ref 在请求发出前
  // 同步置位、finally 清除（useAlertAdjudication.handleResolve 的
  // resolvingIdsRef 同款口径），state 仅驱动按钮 loading 视图
  const handledInFlightRef = useRef(false);
  const [handlingHandled, setHandlingHandled] = useState(false);

  const handleMarkHandled = async () => {
    if (handledInFlightRef.current) return;
    handledInFlightRef.current = true;
    setHandlingHandled(true);
    try {
      await markAlertHandled(esc.project, esc.id);
      message.success(intl.formatMessage({ id: 'ops.alerts.markHandledDone' }));
      onRefresh();
    } catch (err) {
      // 失败提示与「告警记录」页签同款动作同模板口径（code-review item 24779ea816d1）
      message.error(
        intl.formatMessage({ id: 'ops.alerts.markFailed' }, { err: err instanceof Error ? err.message : String(err) }),
      );
    } finally {
      handledInFlightRef.current = false;
      setHandlingHandled(false);
    }
  };

  return (
    <div>
      <EscRow esc={esc} sig={sig} onClick={onOpen} />
      <div
        {...(first ? { 'data-proto-id': 'chain-queue-adjudication' } : {})}
        style={{
          margin: '8px 14px 12px 14px',
          background: T.soft,
          border: `1px solid ${T.hair}`,
          borderRadius: 8,
          padding: '10px 12px',
          display: 'flex',
          flexDirection: isMobile ? 'column' : 'row',
          gap: 12,
          alignItems: 'stretch',
        }}
      >
        <div style={isMobile ? undefined : { flex: '0 0 64px', fontSize: 12, fontWeight: 600, color: T.text2, paddingTop: 4 }}>
          {intl.formatMessage({ id: 'ops.chain.adjudicate.title' })}
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          {hasChoices ? (
            <>
              <Select
                size="small"
                style={{ width: '100%' }}
                placeholder={intl.formatMessage({ id: 'ops.chain.adjudicate.choicePlaceholder' })}
                value={selChoiceId || undefined}
                onChange={(v: string) => adj.setAlertChoiceSels((m) => ({ ...m, [esc.id]: v }))}
                options={(esc.choices || []).map((c) => ({ value: c.id, label: c.label, title: c.desc }))}
              />
              {/* requires_payload 选项（revise_scenario_reverify）以载荷编辑器
                  替换 basis 输入（maxLength=200 会截断 JSON 载荷；问题2：
                  过去手写 JSON 点执行才被后端 400，现预填模板+内联校验） */}
              {payloadNeedsEditor(selChoice) ? (
                <Popover
                  title={intl.formatMessage({ id: 'ops.alerts.payloadTitle' })}
                  trigger="click"
                  content={<AlertPayloadEditor alert={alert} adj={adj} />}
                >
                  <Button size="small" style={{ marginTop: 6 }}>
                    {intl.formatMessage({ id: 'ops.alerts.payload' })}
                    {/* note 读取经 hook 导出的 noteOf 自有键防御（code-review
                        item fa8fc6a4a774，同 MobileAlertRow 口径）：esc.id 命中
                        继承键时裸读会取到原型函数对象误判真值 */}
                    {noteOf(adj, esc.id) ? intl.formatMessage({ id: 'ops.alerts.noteFilled' }) : ''}
                  </Button>
                </Popover>
              ) : (
                <Input
                  size="small"
                  style={{ width: '100%', marginTop: 6 }}
                  maxLength={200}
                  placeholder={intl.formatMessage({ id: 'ops.chain.adjudicate.basisPlaceholder' })}
                  value={noteOf(adj, esc.id)}
                  onChange={(e) => adj.setAlertNotes((m) => ({ ...m, [esc.id]: e.target.value }))}
                />
              )}
              {selChoice?.desc && (
                <div style={{ fontSize: 12, color: T.text3, marginTop: 5 }}>{selChoice.desc}</div>
              )}
            </>
          ) : (
            // 防御兜底（code-review item 465c4054e989）：queue 在组件内单点过滤
            // choices 非空（见 queue useMemo 注释「前端是唯一收口面」），本分支在
            // 现口径下不可达；若未来队列口径放开允许无选项告警入队，由此承接占位
            <div style={{ fontSize: 12, color: T.text4 }}>{intl.formatMessage({ id: 'ops.chain.adjudicate.noChoices' })}</div>
          )}
          {msg && (
            <div style={{ fontSize: 12, color: msgColor, marginTop: 5 }}>{msg.text}</div>
          )}
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 88 }}>
          {hasChoices && <AlertAdjudicationExec alert={alert} adj={adj} onResolved={onRefresh} />}
          <Button size="small" loading={handlingHandled} onClick={() => void handleMarkHandled()}>
            {intl.formatMessage({ id: 'ops.alerts.markHandled' })}
          </Button>
        </div>
      </div>
    </div>
  );
}

// spec 分组（redesign-chain-panel-ui 3.1）：签名按「项目+主体键」归组，
// 组序待人工数→上升数→last_seen 降序（待人工优先）
interface QuotaGroup {
  key: string;
  label: string;
  project: string;
  lastSpecStatus: string;
  sigs: ChainSignatureQuota[];
  escTotal: number;
  escPending: number;
  lastSeen: string;
}

// 签名配额列表客户端分页页大小（add-chain-quota-paging：每页 10 行）
const QUOTA_PAGE_SIZE = 10;

function buildQuotaGroups(sigs: ChainSignatureQuota[]): QuotaGroup[] {
  const map = new Map<string, QuotaGroup>();
  for (const s of sigs) {
    const label = subjectLabel(s);
    const project = s.project || '—';
    const key = `${project}::${label}`;
    let g = map.get(key);
    if (!g) {
      g = { key, label, project, lastSpecStatus: '', sigs: [], escTotal: 0, escPending: 0, lastSeen: '' };
      map.set(key, g);
    }
    g.sigs.push(s);
    g.escTotal += s.esc_total;
    g.escPending += s.esc_pending;
    if ((s.last_seen || '') > g.lastSeen) {
      g.lastSeen = s.last_seen || '';
      g.lastSpecStatus = s.last_spec_status || '';
    }
  }
  return [...map.values()].sort(
    (a, b) =>
      b.escPending - a.escPending ||
      b.escTotal - a.escTotal ||
      (b.lastSeen || '').localeCompare(a.lastSeen || ''),
  );
}

export default function ChainPanel({
  project,
}: {
  /** 单项目聚合筛选（宿主页持有并同步到标题栏 Select，undefined=全部项目） */
  project?: string;
}) {
  const isMobile = useIsMobile();
  const { message } = AntdApp.useApp();
  const intl = useIntl();
  const [data, setData] = useState<ChainOverviewData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  // fix 43351def1296: load 自增请求序号——project 变化时 useEffect 重建轮询，
  // 旧项目的在飞请求可能晚于新项目响应落地，过期响应直接丢弃不落状态，
  // 防旧项目链在办/配额/上升件覆盖当前筛选（activities 页 loadSeqRef 同款口径）
  const loadSeqRef = useRef(0);

  const load = useCallback(async (name?: string) => {
    const seq = ++loadSeqRef.current;
    try {
      const view = await getChainOverview(name);
      if (seq !== loadSeqRef.current) return;
      // fix 6fe630a044a7: 服务端对 ?project 指向不存在/未就绪项目返回**有意 200**
      // 错误体 {"error": "project not found"}（alert_routes.py _api_chain 契约、
      // ChainOverviewData.error 注释均声明「调用方按 error 分支」）——直接落盘会
      // 渲染成全「—」统计格与空态文案，误导用户以为链上确无数据。走既有错误
      // 横幅（「处置链刷新失败：」前缀）透出并保留上一帧数据（catch 分支同款
      // fail-soft），不清屏
      if (view.error) {
        setError(view.error);
        return;
      }
      setData(view);
      setError('');
    } catch (err) {
      // 观测面 fail-soft（command-center useScreen 同款口径）：刷新失败保留
      // 上一帧数据仅置 error，由页首内联 Alert 透出，不静默吞掉
      // 过期请求的失败同样不落状态，防旧项目错误横幅盖掉新项目数据
      if (seq !== loadSeqRef.current) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      // fix 6e3faa904945: 收尾置 false 同样纳入序号守卫（activities/index.tsx
      // fix 9fc948945fc7 同款口径）——旧请求不得抢在并发新请求之前撤加载指示
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    // fix 6e3faa904945 意图保留（project 切换重建轮询时旧项目数据不再持续
    // 可见），手段随 add-dashboard-shell-first-loading 4.2 更换：原 `<Spin
    // spinning>` 遮罩退役（遮罩下「链在办（0）」「暂无链在办」DOM 文本仍在，
    // 违反假空态红线 A1），改随数据复位 null 渲染卡壳骨架（视觉中性等价）。
    // 30s 轮询重拉不置 true / 不复位数据，防周期性闪烁（后台刷新不回退占位，
    // D2）；挂载时与初始 state true 重复赋值由 React 同值 bailout 吸收
    setLoading(true);
    setData(null);
    load(project);
    const timer = setInterval(() => load(project), REFRESH_MS);
    return () => clearInterval(timer);
  }, [load, project]);

  const inFlight = useMemo(() => data?.in_flight || [], [data]);
  const signatures = useMemo(() => data?.signatures || [], [data]);
  const escalations = useMemo(() => data?.escalations || [], [data]);
  // 人工队列口径（2026-11-13 用户指令）：只显「需要人工处置且有明确处置
  // 选项」的上升件——choices 为空的未收口件只有「标记已处理」一种动作，
  // 属普通告警，留在告警记录页签处置，不进队列。仅「待人工」磁贴消费本
  // 口径（queue.length）；全量分段计数不消费本口径，走下方 pendingTotal
  // 的口径分离（未收口件总数，见 pendingTotal 注释）；后端 queue 未过滤
  // choices，前端是唯一收口面。
  const queue = useMemo(
    () => (data?.queue || []).filter((e) => (e.choices?.length ?? 0) > 0),
    [data],
  );

  // 签名配额索引：EscRow/抽屉按「项目::签名」联查上限（退化按裸签名）
  const sigIdx = useMemo(() => {
    const m = new Map<string, ChainSignatureQuota>();
    for (const s of signatures) {
      m.set(s.signature, s);
      if (s.project) m.set(`${s.project}::${s.signature}`, s);
    }
    return m;
  }, [signatures]);
  const sigFor = useCallback(
    (esc: ChainEscalationItem) =>
      sigIdx.get(`${esc.project || ''}::${esc.chain?.signature || ''}`) ||
      sigIdx.get(esc.chain?.signature || '') ||
      null,
    [sigIdx],
  );

  // 签名配额客户端分页（add-chain-quota-paging D2/D3）：分页对象=扁平签名行，
  // 每页 10 行切渲染切片，当前页切片再经 buildQuotaGroups 分组（组头计数为
  // 页内聚合）。标题徽标与 sigIdx 联查仍消费全量 signatures（D4 全量口径
  // 不动），条目 ≤10（N≤1）不渲染翻页控件
  const [quotaPage, setQuotaPage] = useState(0);
  const quotaTotalPages = Math.max(1, Math.ceil(signatures.length / QUOTA_PAGE_SIZE));
  // 数据集变化（切换项目筛选/刷新重拉）时把本地页码钳制到有效页界（D3）
  useEffect(() => {
    setQuotaPage((p) => Math.min(Math.max(p, 0), quotaTotalPages - 1));
  }, [quotaTotalPages]);
  const quotaPageSigs = useMemo(
    () => signatures.slice(quotaPage * QUOTA_PAGE_SIZE, (quotaPage + 1) * QUOTA_PAGE_SIZE),
    [signatures, quotaPage],
  );
  const quotaGroups = useMemo(() => buildQuotaGroups(quotaPageSigs), [quotaPageSigs]);

  // 分段筛选（5.1）：全部/待人工/已收口（含计数，Radio.Group button 深色激活）
  const [escFilter, setEscFilter] = useState<'all' | 'pending' | 'closed'>('all');
  // 分段谓词（嵌套三元展开为 if/else：项目清单禁嵌套三元，code-review item 97ea9c6cbb9c）
  const escShown = useMemo(() => {
    return escalations.filter((e) => {
      if (escFilter === 'all') return true;
      if (escFilter === 'pending') return !e.handled;
      return !!e.handled;
    });
  }, [escalations, escFilter]);
  // 全量分段计数（2026-11-13 口径分离）：待人工=未收口件总数（含无裁决
  // 选项的普通告警——全量是审计面，不做 choices 过滤）；queue 已按
  // choices 过滤（人工队列口径），不能再当未收口总数用，否则无选项的
  // 待处置件会被误计进「已收口」。
  const pendingTotal = useMemo(() => escalations.filter((e) => !e.handled).length, [escalations]);

  const [selEsc, setSelEsc] = useState<ChainEscalationItem | null>(null);
  const [selRun, setSelRun] = useState<{ project: string; spec?: string; runId: string } | null>(null);

  /** 该签名最近上升件（待人工优先，否则 created 最新——3.3 下钻/2.2 降级共用） */
  const pickLatestEsc = useCallback(
    (signature: string, sourceProject?: string) => {
      // fix 66d55c25a770: 项目归属严格匹配——签名配额行/在办行带明确项目标签，
      // 下钻只开同项目上升件；project 缺失的上升件不得无条件命中（归因错位），
      // sourceProject 缺省（配额行未富化 project）时宁可不开，不得退化为全池取最新
      if (!sourceProject) return null;
      const cands = escalations.filter(
        (e) => e.chain?.signature === signature && e.project === sourceProject,
      );
      if (!cands.length) return null;
      const pendingCands = cands.filter((e) => !e.handled);
      const pool = pendingCands.length ? pendingCands : cands;
      return [...pool].sort((a, b) => (b.created || '').localeCompare(a.created || ''))[0];
    },
    [escalations],
  );

  // 3.3 信号名下钻：打开该签名最近上升件详情抽屉
  const openSig = useCallback(
    (s: ChainSignatureQuota) => {
      const found = pickLatestEsc(s.signature, s.project);
      if (found) {
        setSelEsc(found);
        return;
      }
      // fix 5809b742e8ab: 未命中上升件时明示降级（与 openRunView 双不可得提示同口径），
      // 避免配额行点击无反应时用户无法区分「数据缺失」与「点击失效」
      message.info(intl.formatMessage({ id: 'ops.chain.replay.noEscalations' }));
    },
    [intl, pickLatestEsc, message],
  );

  // 2.2 在办行点击：run_id 可得 → AdminRunModal（80vw/72vh 流式转录窗）；
  // 否则降级打开该签名最近上升件的详情抽屉（复用 5.2）；双不可得如实提示
  const openRunView = useCallback(
    (it: ChainInFlightItem) => {
      if (it.run_id && it.project) {
        setSelRun({ project: it.project, spec: it.spec || undefined, runId: it.run_id });
        return;
      }
      const found = it.signature ? pickLatestEsc(it.signature, it.project) : null;
      if (found) {
        setSelEsc(found);
        return;
      }
      message.info(intl.formatMessage({ id: 'ops.chain.replay.noRunNoEsc' }));
    },
    [intl, pickLatestEsc, message],
  );

  // 统计行派生指标（6.1，前端算——escalations/signatures 同请求下发无双源）
  const stats = useMemo(() => {
    const inflAdm = inFlight.filter((i) => i.phase === 'admin').length;
    const inflArb = inFlight.filter((i) => i.phase === 'arbiter').length;
    const queueMajor = queue.filter((e) => e.severity === 'major' || e.severity === 'critical').length;
    const nowMs = Date.now();
    // fix 77d927643fb2: 补下界 nowMs - t >= 0 排除未来时间戳（时钟漂移/脏数据致 created 晚于当前），
    // 负差值原先因 <= 24h 恒真而误计入近24h上升件数
    const within24 = escalations.filter((e) => {
      if (!e.created) return false;
      const t = new Date(e.created).getTime();
      return Number.isFinite(t) && nowMs - t >= 0 && nowMs - t <= 24 * 3600 * 1000;
    }).length;
    const sigsN = signatures.length;
    const linkedSigs = signatures.filter((s) => s.esc_total > 0);
    const linked = linkedSigs.length;
    const linkedPending = linkedSigs.reduce((n, s) => n + s.esc_pending, 0);
    const adminFull = signatures.filter((s) => s.admin_cap > 0 && s.admin_attempts >= s.admin_cap).length;
    const arbFull = signatures.filter((s) => s.arbiter_cap > 0 && s.arbiter_rulings >= s.arbiter_cap).length;
    // null 指标占位口径（数据未到显「—」，0 与「口径不可得」语义不同）
    const v = (n: number) => (data ? String(n) : '—');
    // fix 7da4c80b7e39: sub 与主值同口径按 data 判空占位，加载帧不渲染确定 0 值
    const sv = (s: string) => (data ? s : '—');
    return [
      { label: intl.formatMessage({ id: 'ops.chain.stat.inFlight' }), value: v(inFlight.length), sub: sv(intl.formatMessage({ id: 'ops.chain.stat.adminArbSub' }, { admin: inflAdm, arbiter: inflArb })) },
      { label: intl.formatMessage({ id: 'ops.chain.stat.pendingManual' }), value: v(queue.length), sub: sv(queueMajor > 0 ? intl.formatMessage({ id: 'ops.chain.stat.majorWith' }, { count: queueMajor }) : intl.formatMessage({ id: 'ops.chain.stat.majorNone' })) },
      { label: intl.formatMessage({ id: 'ops.chain.stat.escalations' }), value: v(escalations.length), sub: sv(intl.formatMessage({ id: 'ops.chain.stat.recent24h' }, { count: within24 })) },
      { label: intl.formatMessage({ id: 'ops.chain.stat.signatures' }), value: v(sigsN), sub: sv(intl.formatMessage({ id: 'ops.chain.stat.quotaFull' }, { admin: adminFull, arbiter: arbFull })) },
      {
        label: intl.formatMessage({ id: 'ops.chain.stat.linkedEsc' }),
        value: v(linked),
        sub: sv(intl.formatMessage({ id: 'ops.chain.stat.quotaPct' }, { pct: sigsN ? Math.round((linked * 100) / sigsN) : 0, pending: linkedPending })),
      },
    ];
  }, [data, inFlight, queue, escalations, signatures, intl]);

  // 卡头分隔横线撤除（2026-11-25 用户指令「横线直接不显示」；卡体仍有外框）
  const cardHd = { display: 'flex', alignItems: 'center', gap: 8, padding: '12px 16px' } as const;

  return (
    <>
      {/* 刷新失败保留旧数据 + 内联 Alert（command-center 各屏同款形态）；
          首载失败（data===null 且不在飞）时附重试入口（对齐自动运维记录页签
          失败分支口径；轮询每 30s 自愈重拉仍在跑） */}
      {error ? (
        <Alert
          style={{ marginBottom: 12 }}
          type="warning"
          showIcon
          message={intl.formatMessage({ id: 'ops.chain.refreshFailed' }, { err: error })}
          action={
            data === null && !loading ? (
              <Button size="small" onClick={() => void load(project)}>
                {intl.formatMessage({ id: 'common.retry' })}
              </Button>
            ) : undefined
          }
        />
      ) : null}

        {/* 统计行（5 磁贴，bento） */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: isMobile ? 'repeat(2, 1fr)' : 'repeat(5, 1fr)',
            gap: 12,
            marginBottom: 12,
          }}
        >
          {stats.map((s) => (
            <div key={s.label} className="ov-bento" style={{ padding: '14px 16px' }}>
              <div style={{ fontSize: 12, color: T.text3 }}>{s.label}</div>
              <div className="ov-num" style={{ fontSize: 28, fontWeight: 600, lineHeight: '40px' }}>
                {s.value}
              </div>
              <div className="ov-num" style={{ fontSize: 11, color: T.text4 }}>
                {s.sub}
              </div>
            </div>
          ))}
        </div>

        {/* 数据未到（add-dashboard-shell-first-loading 4.2）：卡壳骨架（标题计数
            缺口显「—」）；「链在办（0）」「暂无链在办」「无签名记录」等计数/空态
            分支仅数据已到后渲染（原 <Spin spinning> 遮罩下 DOM 文本仍在的形态
            一并退役）。首载失败（不在飞）卡区留白——错误与重试已由上方 Alert
            承载，30s 轮询自愈重拉仍在跑 */}
        {data === null ? (
          loading ? (
            <>
              <div className="ov-bento" style={{ marginBottom: 12 }}>
                <div style={cardHd}>
                  <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.inFlight.title' }, { count: '—' })}</div>
                  <span className="ov-ellipsis" style={{ flex: 1 }} />
                  <div style={{ fontSize: 12, color: T.text3 }}>{intl.formatMessage({ id: 'ops.chain.inFlight.subtitle' })}</div>
                </div>
                <div style={{ padding: '4px 16px 10px' }}>
                  <PageSkeletonTableRows rows={3} />
                </div>
              </div>
              <div className="ov-bento" style={{ marginBottom: 12 }}>
                <div style={cardHd}>
                  <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.quota.title' }, { count: '—' })}</div>
                  <span className="ov-ellipsis" style={{ flex: 1 }} />
                  <div style={{ fontSize: 12, color: T.text3 }}>{intl.formatMessage({ id: 'ops.chain.quota.subtitle' })}</div>
                </div>
                <div style={{ padding: '4px 16px 10px' }}>
                  <PageSkeletonTableRows rows={3} />
                </div>
              </div>
              <div className="ov-bento" style={{ marginBottom: 12 }}>
                <div style={cardHd}>
                  <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.all.title' }, { count: '—' })}</div>
                </div>
                <div style={{ padding: '4px 16px 10px' }}>
                  <PageSkeletonTableRows rows={3} />
                </div>
              </div>
            </>
          ) : null
        ) : (
          <>
        {/* 人工队列（置首；无待人工件整卡不渲染——round1 批注） */}
        {queue.length > 0 && (
          <div className="ov-bento" style={{ marginBottom: 12 }}>
            <div style={cardHd}>
              <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.queue.title' }, { count: queue.length })}</div>
              <span className="ov-ellipsis" style={{ flex: 1 }} />
              <div style={{ fontSize: 12, color: T.text3 }}>{intl.formatMessage({ id: 'ops.chain.queue.subtitle' })}</div>
            </div>
            <div>
              {queue.map((e, i) => (
                <QueueRow
                  key={e.id}
                  esc={e}
                  sig={sigFor(e)}
                  first={i === 0}
                  onOpen={() => setSelEsc(e)}
                  onRefresh={() => void load(project)}
                />
              ))}
            </div>
          </div>
        )}

        {/* 链在办（行卡：标识行→2 行 clamp 描述→静态链进度→mono 元信息行） */}
        <div className="ov-bento" style={{ marginBottom: 12 }}>
          <div style={cardHd}>
            <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.inFlight.title' }, { count: inFlight.length })}</div>
            <span className="ov-ellipsis" style={{ flex: 1 }} />
            <div style={{ fontSize: 12, color: T.text3 }}>{intl.formatMessage({ id: 'ops.chain.inFlight.subtitle' })}</div>
          </div>
          <div style={{ padding: '4px 16px 10px' }}>
            {inFlight.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={intl.formatMessage({ id: 'ops.chain.inFlight.empty' })} />
            ) : (
              inFlight.map((it, i) => {
                // 签名后缀同上升件单元格口径：取 '::' 后全部剩余分段（code-review item 791ef5b2cb55）
                const sigTail = (it.signature || '').split('::').slice(1).join('::');
                return (
                  <div
                    key={it.chain_id || it.signature || `in-flight-${i}`}
                    // 类名供 global.less 挂 :focus-visible 键盘焦点环（伪类无法内联）
                    className="ov-inflight-row"
                    onClick={() => openRunView(it)}
                    role="button"
                    tabIndex={0}
                    onKeyDown={keyActivate(() => openRunView(it))}
                    onMouseEnter={(e) => (e.currentTarget.style.background = T.hover)}
                    onMouseLeave={(e) => (e.currentTarget.style.background = '')}
                    style={{
                      padding: '12px 0',
                      cursor: 'pointer',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <Tag style={{ ...tagSm, marginInlineEnd: 0 }} color={it.phase === 'admin' ? 'blue' : 'purple'}>
                        {phaseLabel(it.phase)}
                      </Tag>
                      <span style={{ fontSize: 13, fontWeight: 600 }}>{it.spec || intl.formatMessage({ id: 'ops.chain.inFlight.noSpec' })}</span>
                      {sigTail && (
                        /* 2026-11-13 用户指令：签名后缀代号显中文名（与上升件
                            单元格同 signalTypeLabel 口径），完整签名 title 悬停 */
                        <span style={{ fontSize: 12, color: T.text3 }} title={it.signature}>
                          · {signalTypeLabel(sigTail)}
                        </span>
                      )}
                      <span className="ov-ellipsis" style={{ flex: 1 }} />
                      <span style={{ fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums' }}>
                        {intl.formatMessage({ id: 'ops.chain.inFlight.elapsed' }, { duration: fmtDur(elapsedMin(it.started_at)) })}
                      </span>
                    </div>
                    <div
                      style={{
                        marginTop: 6,
                        lineHeight: '20px',
                        display: '-webkit-box',
                        WebkitLineClamp: 2,
                        WebkitBoxOrient: 'vertical',
                        overflow: 'hidden',
                      }}
                    >
                      {it.problem || '—'}
                    </div>
                    <div style={{ marginTop: 8 }}>
                      <InFlightStepper it={it} />
                    </div>
                    <div
                      className="ov-mono"
                      style={{ marginTop: 8, fontSize: 11, color: T.text4, display: 'flex', gap: 14, flexWrap: 'wrap' }}
                    >
                      <span>{intl.formatMessage({ id: 'ops.chain.inFlight.runRef' }, { runId: it.run_id || '—' })}</span>
                      <span>{intl.formatMessage({ id: 'ops.chain.inFlight.enteredChain' }, { time: fmtDate(it.started_at, { withYear: false }) })}</span>
                      <span>{it.chain_id || '—'}</span>
                      <span className="ov-ellipsis" style={{ flex: 1 }} />
                      <span style={{ color: T.link }}>{intl.formatMessage({ id: 'ops.chain.inFlight.replayLink' })}</span>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* 签名配额与上升（按 spec 分组 + 配额双芯片 + 链上结果标签） */}
        <div className="ov-bento" style={{ marginBottom: 12 }}>
          <div style={cardHd}>
            <div style={{ fontSize: 14, fontWeight: 600 }}>
              {intl.formatMessage({ id: 'ops.chain.quota.title' }, { count: signatures.length })}
            </div>
            <span className="ov-ellipsis" style={{ flex: 1 }} />
            <div style={{ fontSize: 12, color: T.text3 }}>{intl.formatMessage({ id: 'ops.chain.quota.subtitle' })}</div>
          </div>
          <div style={{ padding: '4px 16px 10px' }}>
            {!isMobile && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'minmax(0,1fr) 260px minmax(0,1.2fr) 120px',
                  gap: 12,
                  padding: '8px 12px 2px',
                }}
              >
                {[intl.formatMessage({ id: 'ops.chain.col.signature' }), intl.formatMessage({ id: 'ops.chain.col.quota' }), intl.formatMessage({ id: 'ops.chain.col.outcome' })].map((h) => (
                  <span key={h} style={{ fontSize: 11, color: T.text3 }}>{h}</span>
                ))}
                <span style={{ fontSize: 11, color: T.text3, textAlign: 'right' }}>{intl.formatMessage({ id: 'ops.chain.col.lastSeen' })}</span>
              </div>
            )}
            {quotaGroups.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={intl.formatMessage({ id: 'ops.chain.empty.signatures' })} />
            ) : (
              quotaGroups.map((g) => (
                <div key={g.key}>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 8,
                      flexWrap: 'wrap',
                      background: T.soft,
                      borderRadius: 8,
                      padding: '7px 12px',
                      margin: '10px 0 2px',
                    }}
                  >
                    <span className="ov-mono" style={{ fontSize: 13, fontWeight: 600 }}>{g.label}</span>
                    <Tag style={{ ...tagSm, marginInlineEnd: 0 }}>{g.project}</Tag>
                    {g.lastSpecStatus && (
                      /* SPEC 状态代号经 STATUS_META 标签映射转译（未知值回退原码，
                          code-review item 2ac65a4e6ddb） */
                      <Tag style={{ ...tagSm, marginInlineEnd: 0 }}>{statusMeta(g.lastSpecStatus).label}</Tag>
                    )}
                    <span className="ov-ellipsis" style={{ flex: 1 }} />
                    <span style={{ fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums' }}>
                      {intl.formatMessage({ id: 'ops.chain.quotaGroup.summary' }, { count: g.sigs.length, total: g.escTotal })}
                      {g.escPending > 0 ? intl.formatMessage({ id: 'ops.chain.quotaGroup.pendingSuffix' }, { count: g.escPending }) : ''}
                    </span>
                  </div>
                  {g.sigs.map((s) => (
                    <div
                      key={s.signature}
                      data-testid="quota-row"
                      style={
                        isMobile
                          ? { display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 12px' }
                          : {
                              display: 'grid',
                              gridTemplateColumns: 'minmax(0,1fr) 260px minmax(0,1.2fr) 120px',
                              gap: 12,
                              alignItems: 'center',
                              padding: '8px 12px',
                            }
                      }
                    >
                      {/* 3.3 有上升件信号名可点击下钻（详情抽屉）；无上升件纯展示。
                          2026-11-13 用户指令：单元格显信号中文名（signalTypeLabel
                          未收录回退原码；签名 `::` 后缀为代号，subject/type 签名
                          首段带主体键限定同取后缀），完整签名挂 title 悬停可见 */}
                      {(() => {
                        const sigName = s.signature.split('::').slice(1).join('::') || s.signature;
                        const sigDisplay = signalTypeLabel(sigName);
                        return s.esc_total > 0 ? (
                          <span
                            className="ov-siglink ov-ellipsis"
                            style={{ fontSize: 12 }}
                            title={intl.formatMessage({ id: 'ops.chain.quotaRow.replayTitle' }, { signature: s.signature })}
                            onClick={(e) => {
                              e.stopPropagation();
                              openSig(s);
                            }}
                            role="button"
                            tabIndex={0}
                            onKeyDown={keyActivate(() => openSig(s))}
                          >
                            {sigDisplay}
                          </span>
                        ) : (
                          <span className="ov-ellipsis" style={{ fontSize: 12 }} title={s.signature}>
                            {sigDisplay}
                          </span>
                        );
                      })()}
                      <span style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                        <QuotaChip label="Admin" used={s.admin_attempts} cap={s.admin_cap} exhausted={s.exhausted} />
                        <QuotaChip label="Arb" used={s.arbiter_rulings} cap={s.arbiter_cap} exhausted={s.exhausted} />
                        {s.granularity !== 'spec' && (
                          <Tag style={{ fontSize: 10, lineHeight: '16px', padding: '0 5px', marginInlineEnd: 0 }}>
                            {s.granularity === 'type'
                              ? intl.formatMessage({ id: 'ops.chain.quotaRow.typeLevel' })
                              : intl.formatMessage({ id: 'ops.chain.quotaRow.subjectLevel' })}
                          </Tag>
                        )}
                      </span>
                      <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>{outcomeChips(s)}</span>
                      <span
                        style={{ fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums', textAlign: 'right' }}
                        title={s.last_seen}
                      >
                        {fmtDate(s.last_seen, { withYear: false })}
                      </span>
                    </div>
                  ))}
                </div>
              ))
            )}
            {/* 翻页控件（D3）：仅 >10 条（N>1）渲染；页脚居中紧凑文本按钮，
                首页禁用上一页、末页禁用下一页；页码钳制见 quotaPage effect */}
            {quotaTotalPages > 1 && (
              <div
                data-testid="quota-pager"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 12,
                  padding: '10px 0 2px',
                  marginTop: 6,
                }}
              >
                <Button
                  type="text"
                  size="small"
                  data-testid="quota-pager-prev"
                  disabled={quotaPage <= 0}
                  onClick={() => setQuotaPage((p) => Math.max(0, p - 1))}
                >
                  {intl.formatMessage({ id: 'ops.chain.pager.prev' })}
                </Button>
                <span
                  data-testid="quota-pager-info"
                  style={{ fontSize: 12, color: T.text3, fontVariantNumeric: 'tabular-nums' }}
                >
                  {intl.formatMessage({ id: 'ops.chain.pager.info' }, { current: quotaPage + 1, total: quotaTotalPages })}
                </span>
                <Button
                  type="text"
                  size="small"
                  data-testid="quota-pager-next"
                  disabled={quotaPage >= quotaTotalPages - 1}
                  onClick={() => setQuotaPage((p) => Math.min(quotaTotalPages - 1, p + 1))}
                >
                  {intl.formatMessage({ id: 'ops.chain.pager.next' })}
                </Button>
              </div>
            )}
          </div>
        </div>

        {/* 上升件全量（行卡 + 分段筛选 Radio.Group 深色激活） */}
        <div className="ov-bento" style={{ marginBottom: 12 }}>
          <div style={cardHd}>
            <div style={{ fontSize: 14, fontWeight: 600 }}>{intl.formatMessage({ id: 'ops.chain.all.title' }, { count: escalations.length })}</div>
            <span className="ov-ellipsis" style={{ flex: 1 }} />
            <Radio.Group
              size="small"
              value={escFilter}
              onChange={(e) => setEscFilter(e.target.value as 'all' | 'pending' | 'closed')}
              optionType="button"
              className="ov-radio-dark"
              options={[
                { value: 'all', label: intl.formatMessage({ id: 'ops.chain.filter.all' }, { count: escalations.length }) },
                { value: 'pending', label: intl.formatMessage({ id: 'ops.chain.chip.pendingManual' }, { count: pendingTotal }) },
                { value: 'closed', label: intl.formatMessage({ id: 'ops.chain.chip.closed' }, { count: escalations.length - pendingTotal }) },
              ]}
            />
          </div>
          <div>
            {escShown.length === 0 ? (
              <div style={{ padding: '18px 16px' }}>
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={intl.formatMessage({ id: 'ops.chain.empty.noMatch' })} />
              </div>
            ) : (
              escShown.map((e) => (
                <EscRow key={e.id} esc={e} sig={sigFor(e)} onClick={() => setSelEsc(e)} />
              ))
            )}
          </div>
        </div>
          </>
        )}

      {/* 详情抽屉（5.2 只读预览）与在办处置过程窗（2.2 AdminRunModal 复用） */}
      <EscDetailDrawer esc={selEsc} sig={selEsc ? sigFor(selEsc) : null} onClose={() => setSelEsc(null)} />
      <AdminRunModal
        project={selRun?.project || ''}
        spec={selRun?.spec}
        adminRunId={selRun?.runId || ''}
        open={!!selRun}
        onClose={() => setSelRun(null)}
      />
    </>
  );
}
