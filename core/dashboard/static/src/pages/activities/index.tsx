import { PageContainer } from '@ant-design/pro-components';
import { PageTitleBar } from '@/components/PageTitleBar';
import {
  App,
  Button,
  Card,
  Collapse,
  Empty,
  Input,
  List,
  Pagination,
  Popover,
  Select,
  Tabs,
  Tag,
  Timeline,
  Typography,
} from 'antd';
// 「壳先出」共用骨架预设（add-dashboard-shell-first-loading 1.1/4.2）
import { PageSkeletonTableRows, PageSkeletonTimeline } from '@/components/PageSkeleton';
import dayjs from 'dayjs';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
// 文案经 useIntl / getIntl（add-framework-i18n-zh-en 3.4：本页自有静态中文文案
// 迁 i18n 目录；resultPill 等模块级纯函数渲染期取值走 getIntl）
import { getIntl, useIntl, useModel } from '@umijs/max';
import Markdown from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import AdminRunModal from './components/AdminRunModal';
import { useDshPalette } from '@/utils/themeHooks';
import ChainPanel from './components/ChainPanel';
import { markdownComponents } from '@/pages/projects/components/SpecDocModal';
import { clearAllAlerts, getAdminActivities, getAlerts, revertAlertSupersede } from '@/services/dashboard';
import type {
  AdminActivitiesData,
  ActivityItem,
  AlertItem,
  AlertsData,
  ProjectActivities,
} from '@/services/dashboard';
import { useIsMobile } from '@/hooks/useIsMobile';
// 裁决选择题交互单源（add-human-adjudication-choices；v2 AlertList 同源）：
// 选择态/附注/执行确认三件套随 hook 走，移植 m-ops r2 告警行形态时复用
import { AlertAdjudicationExec, AlertPayloadEditor, choiceSelOf, noteOf, payloadNeedsEditor, useAlertAdjudication } from '@/hooks/useAlertAdjudication';
// 乐观遮蔽/标记已处理收敛共享 hook（code-review items d9c50f5bcc38、
// e673281b0b03）：本页告警记录与概览横幅曾同源复用；横幅已随
// consolidate-alerts-to-ops-page 4.3 退役，本页为唯一消费者
import { useOptimisticAlerts } from '@/hooks/useOptimisticAlerts';
// SSE 单源连接共享 hook（样板收敛 code-review item 97a49df83a67）：
// EventSource 装配在本仓库第 4 处复制，连接管理/解析守卫/重连降级接线移交单源
import { useStreamEvents } from '@/hooks/useStreamEvents';
// 告警标题/明细/SEV 常量与 fmtDate 收敛单源（code-review item 5478d16d70c7；
// variant="page" 保留本页既有布局：spec 蓝标签、明细字段分行、完整年月日）
import {
  AlertActionColumn,
  AlertLines,
  AlertReportButton,
  AlertTitle,
  CAUSE_LABEL,
  fmtDate,
  hasNarrativeReport,
  signalTypeLabel,
} from '@/components/alert-shared';
// 刷新节流窗口常量与 spec 列表/详情页共用单源（code-review item 0f1ca17ed327）
import { REFRESH_THROTTLE_MS } from '@/utils/refreshPolicy';

// SSE 连续重连失败阈值（fix 8fa2edf72bc5）：EventSource 自动重连期间 error 事件
// 会频繁触发，累积到阈值才展示「实时刷新已断开」提示条，避免瞬态抖动闪烁
const SSE_DOWN_THRESHOLD = 3;

// 服务端分页页大小：每页 15 条（add-dashboard-paging-and-etag 3.2，design D2
// 的前端切片改为服务端切片——排序与翻页单点在后端，前端只渲染当前页）
const PAGE_SIZE = 15;

// 标签原始值 → 显示值（对齐 v1 RESULT_META / sevLabel；未收录值原样显示）。
// 标签迁 i18n 目录（add-framework-i18n-zh-en 3.4）：存键名，渲染期经 getIntl
// 取当前 locale 文案（zh 目录值与原字面逐字一致；failed 复用 common.status.failed）
const RESULT_META: Record<string, { labelId: string; color: string }> = {
  resolved: { labelId: 'ops.result.resolved', color: 'green' },
  'partially-resolved': { labelId: 'ops.result.partiallyResolved', color: 'orange' },
  escalated: { labelId: 'ops.result.escalated', color: 'red' },
  failed: { labelId: 'common.status.failed', color: 'red' },
  interrupted: { labelId: 'ops.result.interrupted', color: 'red' },
  pending: { labelId: 'ops.result.pending', color: 'default' },
  'in-progress': { labelId: 'ops.result.inProgress', color: 'blue' },
  diagnosed: { labelId: 'ops.result.diagnosed', color: 'blue' },
};

const PRE_WRAP: React.CSSProperties = { whiteSpace: 'pre-wrap' };

// remarkPlugins 提为模块级常量（code-review item 4b308c9443d2）：每次渲染新建
// 数组引用会让 react-markdown 对每张卡片的 summary/actions_taken/
// recommended_action 重复 parse 与转换（SSE 节流刷新 500ms 全卡片树重渲染），
// 三处共用同一引用。
const ACTIVITY_REMARK_PLUGINS = [remarkGfm, remarkBreaks];

function resultPill(result?: string) {
  if (!result) return null;
  const lower = result.toLowerCase();
  // 词表命中分支自有键防御（code-review item 4c1946a59baa，口径同 kindLabel/
  // assertionLabel 的 hasOwnProperty 防御）：RESULT_META 是对象字面量，result
  // 为后端自由文本，裸索引命中 Object.prototype 继承键（constructor/toString
  // 等）时 meta 取到函数对象、labelId undefined，formatMessage 抛错致整卡
  // 渲染失败；未命中自有键即落下方关键词配色兜底
  const meta = Object.prototype.hasOwnProperty.call(RESULT_META, lower) ? RESULT_META[lower] : undefined;
  if (meta) return <Tag color={meta.color}>{getIntl().formatMessage({ id: meta.labelId })}</Tag>;
  // 未收录的自由文本结果：保留 v1 关键词配色兜底
  let color = 'default';
  if (lower.includes('成功') || lower.includes('success')) color = 'green';
  else if (lower.includes('失败') || lower.includes('fail') || lower.includes('error')) color = 'red';
  else if (lower.includes('处理') || lower.includes('handled')) color = 'blue';
  return <Tag color={color}>{result}</Tag>;
}

function signalTag(signalType?: string) {
  if (!signalType) return null;
  // 词表单源 alert-shared SIGNAL_TYPE_LABEL（2026-11-13 并表：原本地
  // SIGNAL_LABEL 14 条迁入共享全集，未收录代号原码兜底）
  return <Tag color="purple">{signalTypeLabel(signalType)}</Tag>;
}

function ActivityCard({ a, onViewRun, isMobile }: { a: ActivityItem; onViewRun?: (a: ActivityItem) => void; isMobile?: boolean }) {
  const pal = useDshPalette();
  const intl = useIntl();
  const unhandled = a.handled === false;
  // fix-admin-disposition-empty-shell：失败处置自解释——error 携带 CLI 失败原因，
  // 由下方独立红色区块渲染一次；空 summary 兜底行只保留处置/结果，避免重复。
  const errText = a.error || '';

  // 移动端渐进披露：isMobile && summary.length > 300 时折叠
  const [expanded, setExpanded] = useState(false);
  const shouldFold = isMobile && (a.summary || '').length > 300;

  const body = a.summary ? (
    <div
      style={{
        marginBottom: 8,
        fontSize: 13,
        lineHeight: 1.9,
        maxHeight: shouldFold && !expanded ? 88 : undefined,
        overflow: shouldFold && !expanded ? 'hidden' : undefined,
        position: shouldFold && !expanded ? 'relative' : undefined,
        maskImage: shouldFold && !expanded ? 'linear-gradient(to bottom, black 60%, transparent 100%)' : undefined,
        WebkitMaskImage: shouldFold && !expanded ? 'linear-gradient(to bottom, black 60%, transparent 100%)' : undefined,
      }}
    >
      {/* fix 17c024ffff30: summary 与 actions_taken/recommended_action 统一插件集，
          叙述文本单换行折行口径一致 */}
      <Markdown remarkPlugins={ACTIVITY_REMARK_PLUGINS} components={markdownComponents}>
        {a.summary}
      </Markdown>
    </div>
  ) : (
    <div style={{ ...PRE_WRAP, marginBottom: 8, color: pal.activityFallbackText }}>
      {intl.formatMessage(
        { id: 'ops.activity.noSummary' },
        { actions: a.actions_taken || '—', result: a.result || '—' },
      )}
    </div>
  );

  return (
    <div
      data-testid="activity-card"
      style={
        isMobile
          ? // 移动端直接行（2026-11-07 运维页移动定稿移植，prototype/m-ops.html r2
            // 批注「宽度有限，去卡片直接显示内容」）：去卡壳，样式交行容器
            { padding: '12px 0', borderRadius: 0 }
          : {
              padding: 12,
              borderRadius: 8,
              // 深档双档化（2026-11-25 深色验收）：面/边走 pal 双档，浅档字节不变
              border: `1px solid ${unhandled ? pal.activityCardErrorBorder : pal.activityCardBorder}`,
              background: unhandled ? pal.activityCardErrorBg : pal.activityCardBg,
            }
      }
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtDate(a.created)}
        </Typography.Text>
        {a.project && <Tag>{a.project}</Tag>}
        {a.spec && <Tag color="blue">{a.spec}</Tag>}
        {signalTag(a.signal_type)}
        {resultPill(a.result)}
        {unhandled && <Tag color="red">{intl.formatMessage({ id: 'ops.activity.needsDecision' })}</Tag>}
        {a.admin_run_id && a.project && onViewRun && (
          <Button type="link" size="small" className="touch-expand" onClick={() => onViewRun(a)}>
            {intl.formatMessage({ id: 'ops.activity.viewRun' })}
          </Button>
        )}
      </div>
      {errText ? (
        <div style={{ ...PRE_WRAP, marginBottom: 8, fontSize: 13, lineHeight: 1.65 }}>
          <Typography.Text type="danger">
            {intl.formatMessage({ id: 'ops.activity.failureReason' }, { err: errText })}
          </Typography.Text>
        </div>
      ) : null}
      {body}
      {shouldFold && (
        <div style={{ textAlign: 'right', marginTop: 4 }}>
          <Button type="link" size="small" className="touch-expand" onClick={() => setExpanded(!expanded)}>
            {expanded ? intl.formatMessage({ id: 'ops.activity.collapse' }) : intl.formatMessage({ id: 'ops.activity.expand' })}
          </Button>
        </div>
      )}
      {a.actions_taken && (
        <div style={{ marginBottom: 4, fontSize: 13, lineHeight: 1.65 }}>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'ops.activity.actionsTaken' })}</Typography.Text>
          <Markdown remarkPlugins={ACTIVITY_REMARK_PLUGINS} components={markdownComponents}>
            {a.actions_taken}
          </Markdown>
        </div>
      )}
      {a.recommended_action && (
        <div style={{ fontSize: 13, lineHeight: 1.65 }}>
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'ops.activity.recommended' })}</Typography.Text>
          <Markdown remarkPlugins={ACTIVITY_REMARK_PLUGINS} components={markdownComponents}>
            {a.recommended_action}
          </Markdown>
        </div>
      )}
    </div>
  );
}

function ActivityTimeline({
  activities,
  total,
  current,
  onPageChange,
  onViewRun,
  isMobile,
}: {
  activities: ActivityItem[];
  /** 服务端过滤后总条数（add-dashboard-paging-and-etag 3.2：分页计数单源） */
  total: number;
  current: number;
  onPageChange: (page: number) => void;
  onViewRun?: (a: ActivityItem) => void;
  isMobile?: boolean;
}) {
  const intl = useIntl();
  const pal = useDshPalette();
  if (!activities || activities.length === 0) {
    return <Empty description={intl.formatMessage({ id: 'ops.empty.activities' })} />;
  }

  // 服务端分页：activities 已是当前页切片（跨项目全局序），前端不再二次切片
  if (isMobile) {
    // 移动端直接行呈现（2026-11-07 运维页移动定稿移植，prototype/m-ops.html r2
    // 批注「宽度有限，去卡片直接显示内容」）：去 Timeline 轨与小卡壳，行间
    // 发丝线分隔，内容净宽让给正文；桌面 Timeline+卡片形态不变
    return (
      <div>
        {activities.map((a, i) => (
          <div key={a.id} style={{ borderTop: i === 0 ? undefined : `1px solid ${pal.activityCardBorder}` }}>
            <ActivityCard a={a} onViewRun={onViewRun} isMobile={isMobile} />
          </div>
        ))}
        {total > PAGE_SIZE ? (
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 16 }}>
            <Pagination
              current={current}
              pageSize={PAGE_SIZE}
              total={total}
              onChange={onPageChange}
              showSizeChanger={false}
            />
          </div>
        ) : null}
      </div>
    );
  }
  return (
    <div>
      <Timeline
        items={activities.map((a) => ({
          key: a.id,
          color: a.handled === false ? 'red' : 'gray',
          children: <ActivityCard a={a} onViewRun={onViewRun} isMobile={isMobile} />,
        }))}
      />
      {total > PAGE_SIZE ? (
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 16 }}>
          <Pagination
            current={current}
            pageSize={PAGE_SIZE}
            total={total}
            onChange={onPageChange}
            showSizeChanger={false}
          />
        </div>
      ) : null}
    </div>
  );
}

// 页签键（2026-11-05 处置链并入运维页，用户指令）：chain=处置链观测（原
// /chain 独立页迁入）、auto=自动运维记录、alert=告警记录。
// update=更新面板已迁出（2026-11-28 用户指令）：运维页职责是「基于 fenix
// 框架开发的工程」的运维，fenix 自身更新归设置页「自动更新」页签
// （pages/settings/components/UpdatePanel.tsx）。
type TabKey = 'chain' | 'auto' | 'alert';

// 首屏页签：URL ?tab= 预选（/chain 老深链重定向携带 tab=chain），缺省处置链
//（2026-11-05 用户定调）。hash 路由，query 位于 location.hash 的 '?' 之后
function initialTab(): TabKey {
  const tab = new URLSearchParams(window.location.hash.split('?')[1] || '').get('tab');
  return tab === 'auto' || tab === 'alert' ? tab : 'chain';
}

// 加载失败来源（fix 2ca9c5ff7be6）：alerts=人工告警接口，activities=运维记录接口。
// 两路失败共用一个 error state，但横幅按来源区分文案，避免仅告警失败时
// 运维时间线照常渲染却误报「运维记录加载失败」
type LoadError = { source: 'alerts' | 'activities'; message: string };

interface ViewingRun {
  project: string;
  spec?: string;
  runId: string;
  // add-harness-brand-projection 3.2：run meta 的 harness（admin 车道 run 经
  // run_metrics 旁路行透出；存量记录缺失 → undefined → 中性品牌（AI Assistant））
  harness?: string;
}

// 移动端告警直接行（2026-11-07 运维页移动定稿移植，prototype/m-ops.html r2
// ops-alert-list 行形态）：SEV 标题行 + AlertLines 明细单源 + 裁决 choices
// （Select 全宽 + 附注 + 执行）或标记已处理全宽；调查报告入口保留在动作区
// （原型无此件的既有功能面，移植声明的小偏离）。
function MobileAlertRow({
  a,
  onMarkHandled,
  onResolved,
}: {
  a: AlertItem;
  onMarkHandled: (a: AlertItem) => void;
  onResolved: () => void;
}) {
  const adj = useAlertAdjudication();
  const intl = useIntl();
  const pal = useDshPalette();
  const [noteOpen, setNoteOpen] = useState(false);
  const hasChoices = (a.choices || []).length > 0;
  /* requires_payload 选项（revise_scenario_reverify）以载荷编辑器替换附注
     通道（问题2：过去手写 JSON 点执行才被后端 400，现预填模板+内联校验） */
  // 选择题读取经 hook 导出的 choiceSelOf 自有键防御（code-review item
  // 79cb1e1a82e6）：同 note 通道 noteOf 口径，id 撞继承键时裸读会取到原型
  // 函数对象，value 显示异常且 needsConfirm 误判；下方 Select value 同走
  const selChoice = (a.choices || []).find((c) => c.id === choiceSelOf(adj, a.id));
  const payloadMode = payloadNeedsEditor(selChoice);
  return (
    <div style={{ padding: '10px 0' }}>
      <AlertTitle item={a} variant="page" />
      <AlertLines item={a} variant="page" />
      {hasChoices ? (
        <>
          <Select
            size="small"
            placeholder={intl.formatMessage({ id: 'ops.alerts.choicePlaceholder' })}
            style={{ width: '100%', marginTop: 8 }}
            value={choiceSelOf(adj, a.id) || undefined}
            onChange={(v) => adj.setAlertChoiceSels((s) => ({ ...s, [a.id]: v }))}
            options={(a.choices || []).map((c) => ({ value: c.id, label: c.label, title: c.desc }))}
          />
          <div style={{ display: 'flex', gap: 12, marginTop: 8, alignItems: 'center' }}>
            <Popover
              title={intl.formatMessage({
                id: payloadMode ? 'ops.alerts.payloadTitle' : 'ops.alerts.noteTitle',
              })}
              trigger="click"
              open={noteOpen}
              onOpenChange={setNoteOpen}
              content={
                payloadMode ? (
                  <AlertPayloadEditor alert={a} adj={adj} />
                ) : (
                  <div style={{ width: 260 }}>
                    <Input.TextArea
                      rows={2}
                      // note 读取经 hook 导出的 noteOf 自有键防御（code-review
                      // item 8a697255430f）：告警 id 命中继承键时裸读会取到
                      // 原型函数对象，误显「已填」并作 TextArea value
                      value={noteOf(adj, a.id)}
                      onChange={(e) => adj.setAlertNotes((s) => ({ ...s, [a.id]: e.target.value }))}
                      placeholder={intl.formatMessage({ id: 'ops.alerts.notePlaceholder' })}
                    />
                  </div>
                )
              }
            >
              <a
                className="touch-expand"
                role="button"
                tabIndex={0}
                onKeyDown={anchorActivate(() => setNoteOpen(true))}
                style={{ fontSize: 12, color: pal.activityFallbackText }}
              >
                {intl.formatMessage({ id: payloadMode ? 'ops.alerts.payload' : 'ops.alerts.note' })}
                {noteOf(adj, a.id) ? intl.formatMessage({ id: 'ops.alerts.noteFilled' }) : ''}
              </a>
            </Popover>
            {hasNarrativeReport(a) ? <AlertReportButton text={a.narrative.text} /> : null}
            <span style={{ flex: 1 }} />
            <AlertAdjudicationExec alert={a} adj={adj} onResolved={onResolved} />
          </div>
        </>
      ) : (
        <div style={{ display: 'flex', gap: 12, marginTop: 8, alignItems: 'center' }}>
          {hasNarrativeReport(a) ? <AlertReportButton text={a.narrative.text} /> : null}
          <span style={{ flex: 1 }} />
          <Button size="small" onClick={() => onMarkHandled(a)}>
            {intl.formatMessage({ id: 'ops.alerts.markHandled' })}
          </Button>
        </div>
      )}
    </div>
  );
}

// fix 15e5748a5a7c: role="button" 锚点有 tabIndex 可聚焦但回车/空格默认不触发
// onClick——补 keydown 激活；Space 须 preventDefault 防触发同时滚动页面
function anchorActivate(handler: () => void) {
  return (e: ReactKeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handler();
    }
  };
}

// 「已解决」「已失效」两折叠组共用的紧凑行渲染（fix 96c8a9acf748：两段 map
// 原近乎逐行复制，收编单源防增改字段须双处同改的漂移面）。已失效态按数据
// 推导（handled_by === 'superseded'）而非组内恒值复制：Tag 色/文案与撤销
// 入口由此单点表达，行为与原两段逐一等价（resolvedOnly 组该判定恒 false、
// superseded 组恒 true 由上游 filter 保证）。
function MobileClosedAlertRow({
  a,
  onRevertSupersede,
}: {
  a: AlertItem;
  onRevertSupersede: (a: AlertItem) => void;
}) {
  const intl = useIntl();
  const pal = useDshPalette();
  const isSuperseded = a.handled_by === 'superseded';
  return (
    <div style={{ display: 'flex', gap: 10, padding: '7px 0', alignItems: 'center' }}>
      <Tag style={{ marginInlineEnd: 0, flexShrink: 0 }} color={isSuperseded ? 'default' : 'green'}>
        {isSuperseded
          ? intl.formatMessage({ id: 'ops.alerts.superseded' })
          : intl.formatMessage({ id: 'ops.alerts.resolved' })}
      </Tag>
      <span
        style={{
          fontSize: 12.5,
          minWidth: 0,
          flex: 1,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {a.description || a.id}
      </span>
      {hasNarrativeReport(a) ? <AlertReportButton text={a.narrative.text} /> : null}
      {isSuperseded ? (
        <a
          role="button"
          tabIndex={0}
          onClick={() => onRevertSupersede(a)}
          onKeyDown={anchorActivate(() => onRevertSupersede(a))}
          style={{ fontSize: 12, flexShrink: 0 }}
        >
          {intl.formatMessage({ id: 'ops.alerts.revertSupersede' })}
        </a>
      ) : null}
      <span style={{ fontSize: 12, color: pal.activityFallbackText, flexShrink: 0 }}>
        {fmtDate(a.handled_at || a.created, { withYear: false })}
      </span>
    </div>
  );
}

// 告警记录移动 pane（prototype/m-ops.html r2）：未处理直接行 +「已解决」「已失效」
// 两个紧凑折叠组（已解决默认展开；已失效默认收起，对齐桌面 Collapse 的弱化呈现；
// 报告入口保留）；桌面 List+Collapse 不变
function MobileAlertPane({
  unhandled,
  resolved,
  onMarkHandled,
  onRevertSupersede,
  onResolved,
}: {
  unhandled: AlertItem[];
  resolved: AlertItem[];
  onMarkHandled: (a: AlertItem) => void;
  onRevertSupersede: (a: AlertItem) => void;
  onResolved: () => void;
}) {
  const pal = useDshPalette();
  const intl = useIntl();
  const [resolvedOpen, setResolvedOpen] = useState(true);
  // superseded（已失效）独立折叠组默认收起（对齐桌面 Collapse defaultActiveKey
  // ['resolved'] 的弱化呈现口径，误失效条目不随「已解决」默认全展开）
  const [supersededOpen, setSupersededOpen] = useState(false);
  // 同桌面 AlertPanel 口径拆组：superseded 不再混入「已解决」组渲染
  const superseded = resolved.filter((a) => a.handled_by === 'superseded');
  const resolvedOnly = resolved.filter((a) => a.handled_by !== 'superseded');
  return (
    <div>
      {unhandled.length ? (
        unhandled.map((a, i) => (
          <div key={a.id} style={i ? { borderTop: `1px solid ${pal.activityCardBorder}` } : undefined}>
            <MobileAlertRow a={a} onMarkHandled={onMarkHandled} onResolved={onResolved} />
          </div>
        ))
      ) : (
        <div style={{ padding: '8px 0 4px', fontSize: 12.5, color: pal.activityFallbackText }}>
          {intl.formatMessage({ id: 'ops.alerts.noUnhandled' })}
        </div>
      )}
      {resolvedOnly.length ? (
        <div style={{ borderTop: `1px solid ${pal.activityCardBorder}`, marginTop: 4, paddingTop: 4 }}>
          <a
            role="button"
            tabIndex={0}
            onClick={() => setResolvedOpen((o) => !o)}
            onKeyDown={anchorActivate(() => setResolvedOpen((o) => !o))}
            style={{ fontSize: 12, color: pal.activityFallbackText, display: 'inline-block', padding: '4px 2px' }}
          >
            {resolvedOpen
              ? intl.formatMessage({ id: 'ops.alerts.collapseResolved' })
              : intl.formatMessage({ id: 'ops.alerts.resolvedCount' }, { count: resolvedOnly.length })}
          </a>
          {resolvedOpen
            ? resolvedOnly.map((a) => (
                <MobileClosedAlertRow key={a.id} a={a} onRevertSupersede={onRevertSupersede} />
              ))
            : null}
        </div>
      ) : null}
      {superseded.length ? (
        <div style={{ borderTop: `1px solid ${pal.activityCardBorder}`, marginTop: 4, paddingTop: 4 }}>
          {/* 组头常显计数（同桌面 Collapse 组标签口径；无「收起已失效」既有词表键，
              开合态由行显隐表达，不新增词表） */}
          <a
            role="button"
            tabIndex={0}
            onClick={() => setSupersededOpen((o) => !o)}
            onKeyDown={anchorActivate(() => setSupersededOpen((o) => !o))}
            style={{ fontSize: 12, color: pal.activityFallbackText, display: 'inline-block', padding: '4px 2px' }}
          >
            {intl.formatMessage({ id: 'ops.alerts.supersededGroup' }, { count: superseded.length })}
          </a>
          {supersededOpen
            ? superseded.map((a) => (
                <MobileClosedAlertRow key={a.id} a={a} onRevertSupersede={onRevertSupersede} />
              ))
            : null}
        </div>
      ) : null}
    </div>
  );
}

function AlertPanel({
  alertsData,
  optimistic,
  causeFilter,
  onCauseFilterChange,
  onMarkHandled,
  onRevertSupersede,
  onMaskAll,
  onResolved,
  isMobile,
  loading,
}: {
  alertsData: AlertsData | null;
  optimistic: string[];
  causeFilter: string;
  onCauseFilterChange: (v: string) => void;
  onMarkHandled: (a: AlertItem) => void;
  onRevertSupersede: (a: AlertItem) => void;
  onMaskAll: (ids: string[]) => void;
  onResolved: () => void;
  isMobile?: boolean;
  loading?: boolean;
}) {
  // 清理所有事件（consolidate-alerts-to-ops-page 5.1，自概览横幅迁入）：反馈
  // 实例经 App.useApp() 取上下文（SystemPanel 同口径，静态 message 不经
  // App/ConfigProvider 上下文）
  const { message, modal } = App.useApp();
  const intl = useIntl();
  // 全局视图：不按项目过滤，仅剔除乐观移除的条目
  const visible = (a: AlertItem) => !optimistic.includes(a.id);
  // 根因筛选（add-provider-validation-alert-governance 4.3）：state 提升宿主页
  //（页签失活即卸载本面板，提升后筛选选择跨页签切换保持，与处置链 project 同款）；
  // '' = 全部；cause 缺席的存量记录按 unknown 归组（后端 4.6 首轮回填前的旧账本）
  const byCause = (a: AlertItem) => !causeFilter || (a.cause || 'unknown') === causeFilter;
  const unhandled = (alertsData?.alerts || []).filter(visible).filter(byCause);
  const resolvedAll = (alertsData?.resolved || []).filter(visible).filter(byCause);
  // superseded（同根因批量失效）拆独立折叠组：默认收起、灰态呈现 + 撤销入口，
  // 与真正的「已解决」终态视觉区分（误失效可纠错，不与解决语义混淆）
  const superseded = resolvedAll.filter((a) => a.handled_by === 'superseded');
  const resolved = resolvedAll.filter((a) => a.handled_by !== 'superseded');

  const collapseItems = [];
  if (resolved.length) {
    collapseItems.push({
      key: 'resolved',
      label: intl.formatMessage({ id: 'ops.alerts.resolvedGroup' }, { count: resolved.length }),
      children: (
        <List
          size="small"
          dataSource={resolved}
          renderItem={(a) => (
            <List.Item
              /* 已解决告警保留调查报告入口（处置后补叙照常落盘，
                 历史完整性）；无报告时不传 actions，不出空壳列 */
              actions={
                hasNarrativeReport(a)
                  ? [
                      <AlertActionColumn key="report">
                        <AlertReportButton text={a.narrative.text} />
                      </AlertActionColumn>,
                    ]
                  : undefined
              }
            >
              <List.Item.Meta
                title={<AlertTitle item={a} resolved variant="page" />}
                description={<AlertLines item={a} variant="page" />}
              />
            </List.Item>
          )}
        />
      ),
    });
  }
  if (superseded.length) {
    collapseItems.push({
      key: 'superseded',
      label: intl.formatMessage({ id: 'ops.alerts.supersededGroup' }, { count: superseded.length }),
      children: (
        <List
          size="small"
          dataSource={superseded}
          renderItem={(a) => (
            <List.Item
              /* 已失效条目：撤销入口（误失效人工纠错面，恢复未处理态）+
                 调查报告入口照常保留（失效不影响历史可读性） */
              actions={[
                <AlertActionColumn key="ops">
                  {hasNarrativeReport(a) && <AlertReportButton text={a.narrative.text} />}
                  <Button size="small" onClick={() => onRevertSupersede(a)} data-testid="alert-revert-supersede">
                    {intl.formatMessage({ id: 'ops.alerts.revertSupersede' })}
                  </Button>
                </AlertActionColumn>,
              ]}
            >
              <List.Item.Meta
                title={<AlertTitle item={a} resolved variant="page" />}
                description={<AlertLines item={a} variant="page" />}
              />
            </List.Item>
          )}
        />
      ),
    });
  }

  // 首载占位（dashboard-shell-first-loading 4.2 / D2）：alertsData 尚为 null 且
  // 首请求在飞时渲染列表骨架——原整块 Spin 分支退役（占位以数据缺失为键、手段
  // 换静态骨架），防闪「暂无人工告警」空态的目的不变（空态文案为数据已到语义，
  // 占位期不得出现——A1 红线）；已有数据不受 loading 影响（后台刷新不回退占位）
  if (loading && !alertsData) {
    return (
      <div style={{ padding: '8px 0' }}>
        <PageSkeletonTableRows rows={5} />
      </div>
    );
  }

  const causeSelect = (
    <Select
      size="small"
      value={causeFilter}
      onChange={onCauseFilterChange}
      style={{ minWidth: 140 }}
      data-testid="alert-cause-filter"
      options={[
        { value: '', label: intl.formatMessage({ id: 'ops.alerts.allCauses' }) },
        ...Object.entries(CAUSE_LABEL).map(([value, label]) => ({ value, label })),
      ]}
    />
  );

  // 「清理所有事件」（consolidate-alerts-to-ops-page 5.1，自概览横幅迁入）：
  // 影响全部项目的破坏性批量操作（后端逐条 mark_alert_handled，标记单向不可
  // 撤销，AdminMonitor 不会对同一告警重新升级）——先 modal.confirm 说明影响
  // 范围，文案逐字沿用横幅现文案。N 按后端全量口径取 total_unhandled（
  // item b278f6e832bf：不做可见列表钳制，如实呈现影响范围）
  const clearAllCount = alertsData?.total_unhandled ?? (alertsData?.alerts || []).length;
  const handleClearAll = async () => {
    try {
      await clearAllAlerts();
      // item 3a15188eb8a9: 清理成功即对当前未处理列表整体写入乐观遮蔽（复用
      // useOptimisticAlerts 的 id 遮蔽机制，与逐条「标记已处理」同口径），压缩
      // 确认到 load 回写之间桌面未处理 List 与移动端 MobileAlertPane 仍按旧数据
      // 全量可见的瞬态窗口；遮蔽收敛（load 确认消失 / 超时兜底）由 hook 统一负责
      onMaskAll((alertsData?.alerts || []).map((a) => a.id));
      message.success(intl.formatMessage({ id: 'ops.alerts.clearedAll' }));
    } catch (err) {
      message.error(
        intl.formatMessage(
          { id: 'ops.alerts.clearFailed' },
          { err: err instanceof Error ? err.message : String(err) },
        ),
      );
    }
    onResolved();
  };
  const confirmClearAll = () => {
    modal.confirm({
      title: intl.formatMessage({ id: 'ops.alerts.clearAll' }),
      content: (
        <div style={{ whiteSpace: 'pre-wrap' }}>
          {intl.formatMessage({ id: 'ops.alerts.clearAllQuestion' }, { count: clearAllCount })}
          {intl.formatMessage({ id: 'ops.alerts.clearAllBody' })}
        </div>
      ),
      okText: intl.formatMessage({ id: 'ops.alerts.clearAllOk' }),
      okButtonProps: { danger: true },
      cancelText: intl.formatMessage({ id: 'common.cancel' }),
      // 不返回 promise：立即关弹窗，清理在后台进行（与项目删除同款）
      onOk: () => {
        void handleClearAll();
      },
    });
  };
  // 顶部操作栏按钮（根因筛选右侧，danger）：两形态共用同一确认闭包。
  // item be5b048f1a0b：alertsData 为 null（告警数据从未成功上屏，如首载失败）时
  // clearAllCount 回退为 0，确认弹窗会呈现「清理 0 条」，但 clearAllAlerts 实际
  // 清理的是后端全部项目的未处理告警（单向不可撤销）——禁用清理入口避免误导确认
  const clearAllButton = (
    <Button
      size="small"
      danger
      onClick={confirmClearAll}
      data-testid="alert-clear-all"
      disabled={alertsData === null}
    >
      {intl.formatMessage({ id: 'ops.alerts.clearAll' })}
    </Button>
  );

  // 首载失败占位（dashboard-shell-first-loading 打回修复 BUG-01 / D2 假空态
  // 红线 A1 + 数据依赖控件红线 A3）：告警首载失败后 alertsData 恒为 null（load
  // 仅 !alerts.error 才上屏）且 loading 已收尾——该形态即「告警数据从未上屏」，
  // MUST NOT 落入下方空态早退（「暂无人工告警」为数据已到语义、disabled
  // clear-all 为数据依赖控件，两者同屏即假空态违例）。对齐自动运维页签失败
  // 分支口径（item 5e5b727da5f5）：原位失败占位 + 重试，错误详情由页级横幅
  // 承载不在此重复；根因筛选为宿主提升态、非数据依赖，占位期照常渲染——
  // causeFilter 非空时用户也须有「全部根因」复位入口（空态早退同款考量），
  // 重试复用 onResolved（语义同为触发宿主 load() 重拉）。
  // 位置约束：MUST 在 causeSelect 定义之后（本分支引用它——真机探针实锤过
  // 放定义前的形态在生产压缩下 const→var 提升为 undefined，工具行静默空渲染）
  // [fenix-ignore:be717e18dc3d] 告警失败占位分支已在本行拦截（!loading && !alertsData 即失败占位+重试），空态早退对失败形态不可达
  if (!loading && !alertsData) {
    return (
      <div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, padding: '4px 0' }}>
          {causeSelect}
        </div>
        <Empty description={intl.formatMessage({ id: 'ops.alerts.loadFailed' })}>
          <Button size="small" onClick={onResolved}>
            {intl.formatMessage({ id: 'common.retry' })}
          </Button>
        </Empty>
      </div>
    );
  }

  // 空态早退（item bc523accd9b4）：工具行（根因筛选 + 清理入口）须在空态分支内
  // 一并渲染——causeFilter 提升宿主页、跨页签切换保持，若筛选无任何匹配告警时
  // 把 Select 连同清理按钮整面吞掉，页内将没有「全部根因」复位入口，只能整页
  // 刷新才能找回；桌面/移动共用同款右对齐工具行，空态本身无左侧内容不区分
  if (!unhandled.length && !resolvedAll.length) {
    return (
      <div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, padding: '4px 0' }}>
          {causeSelect}
          {clearAllButton}
        </div>
        <Empty
          description={
            causeFilter
              ? intl.formatMessage({ id: 'ops.alerts.noneForCause' })
              : intl.formatMessage({ id: 'ops.alerts.none' })
          }
        />
      </div>
    );
  }

  if (isMobile) {
    return (
      <div>
        {/* 移动端工具行：根因筛选 + 清理入口同行两端（design D3） */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, padding: '4px 0' }}>
          {causeSelect}
          {clearAllButton}
        </div>
        <MobileAlertPane
          unhandled={unhandled}
          resolved={resolvedAll}
          onMarkHandled={onMarkHandled}
          onRevertSupersede={onRevertSupersede}
          onResolved={onResolved}
        />
      </div>
    );
  }

  return (
    <div>
      {/* 桌面顶部操作栏：清理入口在根因筛选右侧（design D3） */}
      <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, padding: '4px 0' }}>
        {causeSelect}
        {clearAllButton}
      </div>
      <List
        size="small"
        dataSource={unhandled}
        locale={{
          emptyText: causeFilter
            ? intl.formatMessage({ id: 'ops.alerts.noUnhandledForCause' })
            : intl.formatMessage({ id: 'ops.alerts.noUnhandledEmpty' }),
        }}
        renderItem={(a) => (
          <List.Item
            actions={[
              /* 操作按钮竖排列（查看调查报告/标记已处理同列、随最宽者等宽）。
                 桌面裁决闭环（Select+附注+执行）曾有意收敛在概览横幅；横幅已随
                 consolidate-alerts-to-ops-page 退役，本面板按 SPEC 范围只承接
                 「清理所有事件」批量入口（顶部操作栏），逐条人工裁决闭环的
                 移动端行内形态（MobileAlertRow）保留不变 */
              <AlertActionColumn key="ops">
                {hasNarrativeReport(a) && <AlertReportButton text={a.narrative.text} />}
                <Button size="small" onClick={() => onMarkHandled(a)}>
                  {intl.formatMessage({ id: 'ops.alerts.markHandled' })}
                </Button>
              </AlertActionColumn>,
            ]}
          >
            <List.Item.Meta title={<AlertTitle item={a} variant="page" />} description={<AlertLines item={a} variant="page" />} />
          </List.Item>
        )}
      />
      {collapseItems.length ? (
        <Collapse
          ghost
          /* 已解决组默认展开（既有行为）；已失效组默认收起（弱化呈现，
             展开后才有逐条撤销入口） */
          defaultActiveKey={['resolved']}
          items={collapseItems}
        />
      ) : null}
    </div>
  );
}

export default function ActivitiesPage() {
  const pal = useDshPalette();
  const { message } = App.useApp();
  const intl = useIntl();
  const isMobile = useIsMobile();
  const [data, setData] = useState<AdminActivitiesData | null>(null);
  const [alertsData, setAlertsData] = useState<AlertsData | null>(null);
  // 乐观遮蔽单源（items d9c50f5bcc38、e673281b0b03）：optimistic、收敛 effect
  //（确认消失/超时兜底）与 markHandled 包装都在共享 hook 内，与横幅同源
  const { optimistic, markHandled, maskIds } = useOptimisticAlerts(alertsData);
  const [activeTab, setActiveTab] = useState<TabKey>(initialTab);
  // 处置链页签的单项目聚合筛选：state 提升到宿主页——Select 在标题栏筛选槽
  // 渲染（页签失活即卸载 ChainPanel，提升后筛选选择跨页签切换保持）
  const [project, setProject] = useState<string | undefined>(undefined);
  // 告警页签的根因筛选：同款提升到宿主页（页签失活即卸载 AlertPanel，
  // 提升后筛选选择跨页签切换保持）
  const [causeFilter, setCauseFilter] = useState('');
  // 项目选择器选项取全局 initialState.projects（原 /chain 页同源口径）
  const { initialState } = useModel('@@initialState');
  const projectOptions = initialState?.projects || [];
  const [current, setCurrent] = useState(1);
  const [viewingRun, setViewingRun] = useState<ViewingRun | null>(null);
  const [error, setError] = useState<LoadError | null>(null);
  const [loading, setLoading] = useState(true);
  const lastRefreshRef = useRef(0);
  // add-dashboard-paging-and-etag 3.2：服务端分页当前页（ref 供 SSE 刷新路径
  // 读取最新页码，不经 setState 闭包；与 current state 同步变更）
  const pageRef = useRef(1);
  // fix 4ffc804c77cd: 节流尾沿补拉定时器句柄（useRef 保存防闭包失效，卸载时统一清理）
  const refreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // fix 01635701025b: load 自增请求序号——SSE 刷新与用户翻页触发的 load 可能并发
  // 在飞，仅最新一次请求允许落状态，旧响应到达时直接丢弃，防旧页覆盖新页
  const loadSeqRef = useRef(0);
  // fix 8fa2edf72bc5: SSE 断流失败态——es 只挂 onmessage 时持续重连失败（代理故障、
  // daemon 停止）期间页面无任何提示，运维记录可能长时间停在陈旧数据而用户无感知。
  // 连续失败达 SSE_DOWN_THRESHOLD 才置位；连接恢复由 onopen / onmessage 自动消除
  const [streamDown, setStreamDown] = useState(false);
  // fix 4c4b14d4b674: 区分断流形态——CLOSED（浏览器已永久放弃重连，只能手动刷新
  // 恢复）与 CONNECTING（自动重连中）提示文案不同；连接恢复时两态一并复位
  const [streamLost, setStreamLost] = useState(false);
  const sseFailCountRef = useRef(0);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const fetchPage = (page: number) => getAdminActivities(undefined, undefined, page, PAGE_SIZE);
      const pageAtStart = pageRef.current;
      // fix 2ca9c5ff7be6: 告警接口的请求级失败（reject）归一到 alerts.error 通道，
      // 与响应级 error 同路径处理——只阻断告警数据上屏，不拖垮运维记录渲染
      // code-review item 7dc0791dcba5: 改 Promise.allSettled 双 settle——运维记录
      // 接口同时失败时不再让 Promise.all 短路进外层 catch、把已归一的告警错误
      // 整体丢弃；双失败横幅合并两侧来源文案
      const [activitiesRes, alertsRes] = await Promise.allSettled([
        fetchPage(pageAtStart),
        getAlerts(),
      ]);
      // fix 7d23b9e8d1bc: 过期检查提前到所有 await 之后、越界回退之前——过期请求
      // 直接丢弃，不改写 pageRef/setCurrent、不触发补拉，避免旧响应把页码改成 1
      // 而破坏新请求的 `pageRef.current === pageAtStart` 守卫，致越界页被直接上屏
      if (seq !== loadSeqRef.current) return;
      // 告警侧失败归一（原 getAlerts().catch 形态等价搬移）
      const alerts: AlertsData =
        alertsRes.status === 'fulfilled'
          ? alertsRes.value
          : {
              alerts: [],
              error:
                alertsRes.reason instanceof Error ? alertsRes.reason.message : String(alertsRes.reason),
            };
      if (activitiesRes.status === 'rejected') {
        // 运维记录接口失败：合并透出两侧原因（双失败时告警侧不再被整体丢弃）
        // fix 5d51d0d16083: 落横幅前先上屏告警一路已成功拉取的数据——否则告警
        // fulfilled 时数据随 rejected 分支整体丢弃，告警视图误渲染空态
        if (!alerts.error) setAlertsData(alerts);
        const actMsg =
          activitiesRes.reason instanceof Error
            ? activitiesRes.reason.message
            : String(activitiesRes.reason);
        setError({
          source: 'activities',
          message: alerts.error
            ? getIntl().formatMessage({ id: 'ops.error.combinedLoadFailed' }, { actMsg, err: alerts.error })
            : actMsg,
        });
        return;
      }
      let d = activitiesRes.value;
      // 总条数收缩导致当前页越界时回退第 1 页重拉一次（design D5 语义保留：
      // SSE 刷新保持页码，仅越界回退；第 1 页恒 ≤ 总页数，不会循环）。
      // 在飞期间用户已翻页（pageRef 变化）则本请求已过期，回退交给新请求处理
      const totalPages = d.total != null ? Math.max(1, Math.ceil(d.total / PAGE_SIZE)) : null;
      if (totalPages != null && pageAtStart > totalPages && pageRef.current === pageAtStart) {
        pageRef.current = 1;
        setCurrent(1);
        try {
          d = await fetchPage(1);
        } catch (e) {
          // fix af1b26684e93: 补拉第 1 页失败时按进入 load 时的快照回滚页码——
          // setData 不会执行、时间线仍上屏 pageAtStart 的旧页内容，分页指示须与
          // 其保持一致；pageRef 已非 1 说明用户在飞翻页，回滚交新请求处理勿覆盖。
          // 回滚后 rethrow，错误横幅仍由外层 catch 统一落位
          if (pageRef.current === 1) {
            pageRef.current = pageAtStart;
            setCurrent(pageAtStart);
          }
          throw e;
        }
      }
      // 二次检查保留：越界补拉第 1 页是第二个 await，期间可能有新请求启动，
      // 状态写入前仍需复核序号（非越界路径为幂等复查，无窗口）
      if (seq !== loadSeqRef.current) return;
      setData(d);
      if (!alerts.error) {
        setAlertsData(alerts);
        setError(null);
      } else {
        // fix df39d8bbc138: 告警加载失败必须提示，不能静默——否则首载失败显示误导性空态
        // fix 2ca9c5ff7be6: 标注来源为告警接口，横幅不再误称「运维记录加载失败」
        setError({ source: 'alerts', message: alerts.error });
      }
    } catch (e) {
      // 过期请求的失败同样不落状态，避免旧请求错误覆盖新请求结果
      if (seq !== loadSeqRef.current) return;
      // 告警失败已归一到 alerts.error 通道，走到这里只剩运维记录接口失败
      setError({ source: 'activities', message: e instanceof Error ? e.message : String(e) });
    } finally {
      // fix 9fc948945fc7: 收尾置 false 同样纳入序号守卫——旧请求先完成时
      // 不抢在并发中的新请求之前撤掉加载指示，避免首屏短暂闪空态
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, []);

  // SSE 实时刷新（对齐 v1：alerts/refresh 事件触发重拉，保持页签与滚动；
  // 端点经 useStreamEvents 走 services/dashboard 的 STREAM_URL 单源，不写字面量）。
  // 样板收敛（code-review item 97a49df83a67）：连接管理 / JSON 解析守卫（含
  // 字面量 "null" 报文丢弃）/ 卸载 close 移交共享 hook，本页只留事件过滤与
  // 尾沿节流；onopen/onerror 语义逐点保持原有差异
  const registerStreamEvent = useStreamEvents<{ type?: string }>({
    // fix 8fa2edf72bc5: 连接（重新）建立即复位失败计数并消除断流提示条
    onOpen: () => {
      sseFailCountRef.current = 0;
      setStreamDown(false);
      setStreamLost(false);
    },
    // fix 8fa2edf72bc5: 自动重连期间 error 频繁触发（readyState===CONNECTING 表示
    // 正在重连），累积连续失败达阈值才提示，避免瞬态抖动闪烁；CLOSED（非 200 响应
    // 等浏览器已放弃重连）直接提示。恢复由上方 onOpen / onmessage 自动消除。
    // fix 4c4b14d4b674: CLOSED 后浏览器不会再自动重连（onopen/onmessage 不会再触发），
    // 提示条须区分文案引导手动刷新，不再宣称「正在尝试重连」
    onError: (es) => {
      sseFailCountRef.current += 1;
      if (es.readyState === EventSource.CLOSED) {
        setStreamDown(true);
        setStreamLost(true);
      } else if (sseFailCountRef.current >= SSE_DOWN_THRESHOLD) {
        setStreamDown(true);
        setStreamLost(false);
      }
    },
  });

  useEffect(() => {
    void load();
    // 报文经 hook 的解析与非对象守卫后到达此处（原 onmessage 守卫段移交单源）；
    // 回调在 effect 内注册可捕获 load 闭包，与原 onmessage 形态一致
    registerStreamEvent((msg) => {
      // fix 8fa2edf72bc5: 能收到消息即连接存活——复位计数并消除断流提示条
      sseFailCountRef.current = 0;
      setStreamDown(false);
      setStreamLost(false);
      if (msg.type !== 'alerts' && msg.type !== 'refresh') return;
      // fix 4ffc804c77cd: 节流改尾沿触发——窗口内事件不再直接丢弃，改为排一次
      // 尾沿补拉（pending 已排程则合并），避免静默期尾部变更滞留到下个事件才上屏
      if (refreshTimerRef.current !== null) return;
      const now = Date.now();
      const elapsed = now - lastRefreshRef.current;
      if (elapsed < REFRESH_THROTTLE_MS) {
        refreshTimerRef.current = setTimeout(() => {
          refreshTimerRef.current = null;
          lastRefreshRef.current = Date.now();
          void load();
        }, REFRESH_THROTTLE_MS - elapsed);
        return;
      }
      lastRefreshRef.current = now;
      void load();
    });
    // 卸载同步清理尾沿补拉定时器；EventSource 连接泄漏防护（原 es.close）
    // 由 useStreamEvents 的卸载清理承担（同一 commit 的 cleanup 阶段执行）
    return () => {
      if (refreshTimerRef.current !== null) {
        clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
    };
  }, [load, registerStreamEvent]);

  const handleMarkHandled = useCallback(
    async (a: AlertItem) => {
      // markHandled（hook 单源）：成功返回 null、失败已回滚并返回错误文案、
      // 'duplicate'＝同 id 在飞防重命中（首个请求仍在飞，提示由首调用接续）
      const err = await markHandled(a);
      if (err === 'duplicate') return;
      if (err == null) message.success(intl.formatMessage({ id: 'ops.alerts.markHandledDone' }));
      else message.error(intl.formatMessage({ id: 'ops.alerts.markFailed' }, { err }));
      void load();
    },
    [load, markHandled, message],
  );

  // add-provider-validation-alert-governance 4.3：superseded 失效标记撤销
  // （误失效人工纠错面，恢复未处理态）。a.project 全局视图必有（后端聚合
  // 下发），缺失走 requireProject 的显式报错而非静默发失败请求。
  const handleRevertSupersede = useCallback(
    async (a: AlertItem) => {
      try {
        await revertAlertSupersede(a.project, a.id);
        message.success(intl.formatMessage({ id: 'ops.alerts.revertDone' }));
      } catch (e) {
        message.error(
          intl.formatMessage({ id: 'ops.alerts.revertFailed' }, { err: e instanceof Error ? e.message : String(e) }),
        );
      }
      void load();
    },
    [load, message],
  );

  const projects: ProjectActivities[] = useMemo(() => data?.projects ?? [], [data]);

  // 分页响应的 projects[] 平铺回全局单数组（服务端已按组内全局相对顺序下发，
  // 平铺即当前页全局序）。客户端排序保留为幂等防御（handled===false 置顶 →
  // created 倒序，与后端 _sort_activities_frontend 同语义）：服务端语义漂移
  // 时显示仍正确，排序单点在服务端（add-dashboard-paging-and-etag 3.2）。
  const allActivities = useMemo(() => {
    const flattened: ActivityItem[] = [];
    for (const p of projects) {
      for (const a of p.activities ?? []) {
        flattened.push({ ...a, project: a.project || p.name });
      }
    }
    return flattened.sort((x, y) => {
      if (x.handled === false && y.handled !== false) return -1;
      if (x.handled !== false && y.handled === false) return 1;
      // fix f6adbe97c806: created 存在但非法时 valueOf() 返回 NaN，须归一为 0 再比较
      const xt = x.created && dayjs(x.created).isValid() ? dayjs(x.created).valueOf() : 0;
      const yt = y.created && dayjs(y.created).isValid() ? dayjs(y.created).valueOf() : 0;
      return yt - xt;
    });
  }, [projects]);

  // 服务端翻页：更新页引用并重拉当前页（新页数据到达前保留旧页内容，不闪空态）
  const handlePageChange = useCallback(
    (page: number) => {
      pageRef.current = page;
      setCurrent(page);
      void load();
    },
    [load],
  );

  const handleViewRun = useCallback(
    (a: ActivityItem) => setViewingRun({ project: a.project || '', spec: a.spec, runId: a.admin_run_id || '', harness: a.harness }),
    [],
  );

  // 自动运维记录页签内容：首载时间线骨架 + 服务端分页的当前页时间线（total 为服务端
  // 过滤后总条数）。原嵌套 Card 已随 Radio→Tabs 改版去掉——页签容器本身在 Card 内
  const renderAutoPane = () => {
    // 首载占位（dashboard-shell-first-loading 4.2 / D2）：data===null 且首请求
    // 在飞时渲染时间线骨架——原整块 Spin 分支退役；防闪「暂无运维记录」空态的
    // 目的不变（空态文案为数据已到语义，占位期不得出现——A1 红线）
    if (loading && !data) {
      return (
        <div style={{ padding: '8px 0' }}>
          <PageSkeletonTimeline items={5} />
        </div>
      );
    }
    // item 5e5b727da5f5: 首载失败（运维记录接口报错且无任何已上屏数据）渲染
    // 失败占位 + 重试入口——不再落进 ActivityTimeline 的「暂无运维记录」空态，
    // 避免与页级「运维记录加载失败」横幅同屏并存误导；已有数据时失败仍仅由
    // 横幅提示、旧页内容保留（既有口径不变）
    if (error?.source === 'activities' && !data) {
      return (
        <Empty description={intl.formatMessage({ id: 'ops.error.activitiesLoadFailed' }, { err: error.message })}>
          <Button size="small" onClick={() => void load()}>
            {intl.formatMessage({ id: 'common.retry' })}
          </Button>
        </Empty>
      );
    }
    return (
      <ActivityTimeline
        activities={allActivities}
        total={data?.total ?? allActivities.length}
        current={current}
        onPageChange={handlePageChange}
        onViewRun={handleViewRun}
        isMobile={isMobile}
      />
    );
  };

  return (
    // activities-page 标记类：页级 chrome 作用域挂点（overview-page 同族模式，
    // 2026-11-13 用户指令「运维页左右侧间距减少 15px」的内容区归零规则落点）
    <div className="activities-page">
      {/* 统一标题栏声明（unified-page-title-bar 2.1）：副标题罩住三页签数据面；
          处置链页签激活时筛选槽放单项目聚合 Select（原 /chain 页顶栏筛选位形态） */}
      <PageTitleBar
        title={intl.formatMessage({ id: 'ops.title' })}
        subtitle={intl.formatMessage({ id: 'ops.subtitle' })}
        filters={
          activeTab === 'chain' ? (
            <Select
              allowClear
              placeholder={intl.formatMessage({ id: 'ops.filterAllProjects' })}
              style={{ minWidth: 200 }}
              value={project}
              onChange={(v) => setProject(v)}
              options={projectOptions.map((name) => ({ value: name, label: name }))}
            />
          ) : undefined
        }
      />
      <PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
      {/* fix 8fa2edf72bc5: SSE 连续重连失败提示条——断连期间实时刷新静默失效，
          运维记录/告警可能停留在陈旧数据；连接恢复后由 onopen / onmessage 自动消除。
          两横幅仅属自动运维记录/告警记录两路数据（处置链有独立 fail-soft Alert，
          数据不同源不混报），处置链页签激活时不展示 */}
      {activeTab !== 'chain' && streamDown ? (
        <div style={{ marginBottom: 16 }}>
          <Card styles={{ body: isMobile ? { padding: '12px 4px' } : undefined }}>
            {/* fix 4c4b14d4b674: 按断流形态区分文案——CLOSED（浏览器已放弃重连）
                引导手动刷新，CONNECTING（自动重连中）保留原提示 */}
            <Typography.Text type="warning">
              {streamLost
                ? intl.formatMessage({ id: 'ops.stream.lost' })
                : intl.formatMessage({ id: 'ops.stream.reconnecting' })}
            </Typography.Text>
          </Card>
        </div>
      ) : null}
      {activeTab !== 'chain' && error ? (
        <div style={{ marginBottom: 16 }}>
          <Card styles={{ body: isMobile ? { padding: '12px 4px' } : undefined }}>
            {/* fix 2ca9c5ff7be6: 按失败来源区分文案（运维记录 / 人工告警），避免误导失败范围 */}
            <div style={{ color: pal.activityCardErrorBorder }}>
              {error.source === 'alerts'
                ? intl.formatMessage({ id: 'ops.error.alertsLoadFailed' }, { err: error.message })
                : intl.formatMessage({ id: 'ops.error.activitiesLoadFailed' }, { err: error.message })}
            </div>
          </Card>
        </div>
      ) : null}
      {/* 三页签（2026-11-05 处置链并入，用户指令）：页签内容按激活态条件渲染——
          处置链页签失活即卸载（30s 轮询随卸载停止，项目筛选在宿主页保持），
          自动运维/告警状态本就在宿主页，重挂零成本 */}
      {/* 卡体顶 24px 归零（2026-11-05 用户指令「页签上方空白减少 24px」）：
          该空白恰为 Card body 默认 padding-top（实测页头带 56→页签栏 80），
          页签栏贴卡体顶沿即可。移动端每侧 16px（2026-11-07 用户指令两段收敛：
          「左右边距太宽」24→12 后「改到 16px」——antd body 缺省 24 + 外层
          容器 12，body 左右收到 4px 使每侧合计 16px）；桌面 24px 惯例不变 */}
      <Card variant="borderless" styles={{ body: isMobile ? { padding: '0 4px 12px' } : { paddingTop: 0 } }}>
        <Tabs
          data-testid="view-mode-switch"
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as TabKey)}
          items={[
            {
              key: 'chain',
              label: intl.formatMessage({ id: 'ops.tabs.chain' }),
              children: activeTab === 'chain' ? <ChainPanel project={project} /> : null,
            },
            {
              key: 'auto',
              label: intl.formatMessage({ id: 'ops.tabs.auto' }),
              children: activeTab === 'auto' ? renderAutoPane() : null,
            },
            {
              key: 'alert',
              label: intl.formatMessage({ id: 'ops.tabs.alert' }),
              children:
                activeTab === 'alert' ? (
                  <AlertPanel
                    alertsData={alertsData}
                    loading={loading}
                    optimistic={optimistic}
                    causeFilter={causeFilter}
                    onCauseFilterChange={setCauseFilter}
                    onMarkHandled={(a) => void handleMarkHandled(a)}
                    onRevertSupersede={(a) => void handleRevertSupersede(a)}
                    onMaskAll={maskIds}
                    onResolved={() => void load()}
                    isMobile={isMobile}
                  />
                ) : null,
            },
          ]}
        />
      </Card>
      {viewingRun && (
        <AdminRunModal
          project={viewingRun.project}
          spec={viewingRun.spec}
          adminRunId={viewingRun.runId}
          harness={viewingRun.harness}
          open={!!viewingRun}
          onClose={() => setViewingRun(null)}
        />
      )}
      </PageContainer>
    </div>
  );
}
