// SpecTimeline.tsx — SPEC 详情「运行时间轴」渲染（原 detail.tsx 内联 renderTimeline，
// code-review item fa5ce9f79354 抽出：主文件保留数据流与页签编排，state/admin/
// verify/run 四类节点与盒式卡片的渲染编排集中于此）。行为与抽取前严格等价：
// 原组件内闭包依赖（isMobile/name/cancelNotices 与终止 run/最大化运行记录/
// 打开验证报告回调）改为显式 props 注入。
// 文案经 useIntl（i18n 修复轮 batch-P：本文件静态中文文案迁 i18n 目录）。
//
// 复用运维记录页的时间轴控件（Timeline + 盒式卡片子项：头部时间+标签行，正文着色边框）。
import { Button, Collapse, Progress, Tag, theme, Timeline, Typography } from 'antd';
import { FullscreenOutlined } from '@ant-design/icons';
import { Fragment } from 'react';
import { useIntl } from '@umijs/max';
import IntegrationVerifyInline from './IntegrationVerifyInline';
import type { CSSProperties, ReactNode } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { IV_ROUND_STATUS_META, statusMeta } from '@/services/dashboard';
import type { SpecDetail } from '@/services/dashboard';
import { ClaudeOutputPane, HarnessBrandProvider } from '@/components/claude-msg';
import { OutlinedTag } from '@/components/StatusTag';
import { SEV_LABEL } from '@/components/alert-shared';
import { fmtDuration } from '@/utils/duration';
// 集成验证实况文案单源（add-iv-workstation-flavors 2.3）：形态显示名 / 实况
// 类型提示键纯函数，终端形态不出现 VNC 专属措辞
import { ivFlavorLabelKey, ivTimelineHintKey, resolveViewerKind } from '@/utils/ivViewerKind';
// 日期时间格式化单源（utils/datetime.ts，code-review item 13ec66ff34fe）：
// 时间轴节点头部时间原为组件内 fmtTime 局部实现，与 ArchitectureTab/
// RegressionTab 逐字重复；引用处以 fallback '' 保持「空值经 dayjs Invalid
// 回退原文（空串渲染为空）」的既有行为不变
import { fmtDateTime } from '@/utils/datetime';
import { ivProgressLine } from '@/utils/ivProgress';
// 按档调色板（theme.ts 单源 dshPalette）：时间轴磁贴卡底/描边双档 token 消费
import { useDshPalette, useThemeScheme } from '@/utils/themeHooks';
// 状态语义色/角色映射共享常量（add-spec-topology-bigscreen 3.1 等价纯迁移）：
// 常量与纯函数单源自 utils/runVisual，渲染输出与迁移前严格等价
// （tests/runVisual.test.mjs 纯函数单测背书）；formatUsd 以 re-export 保持
// detail.tsx 既有 import 路径零改动。
import { agentLabel, arbiterOutcomeLabel, formatUsd, reasonTone, runDotColor } from '@/utils/runVisual';
import { ocrJoinNote, renderGateI18n } from '../qualityGates';
// 共享 markdownComponents 单源自 components/markdown-shared（code-review item
// af6c616d4e6c）：不再经 ./SpecDocModal re-export 中转，与 SpecDocModal 自身的
// 消费方式对齐
import { markdownComponents } from '@/components/markdown-shared';

type TimelineItem = NonNullable<SpecDetail['timeline']>[number];

// add-model-billing-cost-display（design D5）：金额格式化单源已迁
// utils/runVisual（add-spec-topology-bigscreen 3.1 等价纯迁移）；此处
// re-export 保持 detail.tsx 既有 import 路径（./components/SpecTimeline）零改动。
export { formatUsd };

// 回退原因含「verification report」时渲染为链接（点击打开验证报告弹窗）
// 链接文本用捕获的原文（code-review item 9b337eac9aa8）：/i 大小写不敏感匹配，
// m[2] 保留 reason 原文的词组大小写形态（如 'Verification Report'），前端不静默改写
const VERIFICATION_LINK_RE = /^(.*?)(verification report)(.*)$/i;

// ── Bento 磁贴阴影通道：不再本地定义色值——描边/卡底走 theme.ts 双档
// timelineTileBg/timelineTileBorder（fix-dashboard-dark-theme-ui-defects 3.1，
// 浅档=2026-11-06 Bento 磁贴原值逐字节不变，深档对齐 spec-detail 卡族消除
// 「白卡黑底引文框」双层反转）；阴影走 global.less --fenix-tile-shadow-* 双档
// 变量（浅档通道 rgba(15,23,42,.05/.03) 与原 OV_TILE_SHADOW 字面值逐字节一致，
// 深档自动切黑 alpha，与 .ov-bento 镜像同源）。圆角固定 12px 见 DESIGN.md
// 通用条款。

// remarkPlugins 提为模块级常量（code-review item 0a666cf57a47）：比照 SpecDocModal
// SPEC_DOC_REMARK_PLUGINS / KnowledgeTab KNOWLEDGE_REMARK_PLUGINS 先例复用同一引用，
// 避免每次渲染（SSE 增量刷新、父页状态变化引发的时间轴整体重渲染）新建数组
// 导致 react-markdown 对 run summary 重新 parse
const TIMELINE_REMARK_PLUGINS = [remarkGfm];

// arbiter 处置结论着色（add-arbiter-quality-display 任务 2.3）：自主处置绿
// （框架已收敛）、升级人工橙（待人工接管）；未知 kind 走中性 default Tag。
// 分支选择以 if/else 表达（code-review item 7471b4865219：禁止嵌套三元）。
function arbiterOutcomeTone(kind: string): string {
  if (kind === 'disposition') return 'green';
  if (kind === 'escalation') return 'orange';
  return 'default';
}

// 处置动作/升级理由行的字段标签（escalation 语义为「升级理由」，其余为
// 「处置动作」；同样 if/else 表达）。i18n 修复轮 batch-P：返回 intl id，
// 消费处经 intl.formatMessage 解析（模块级函数无 React 上下文）。
function arbiterActionFieldLabel(kind: string): string {
  if (kind === 'escalation') return 'projects.timeline.arbiter.escalationField';
  return 'projects.timeline.arbiter.actionField';
}

// 处置链事件标签/着色映射（fix-timeline-chain-nodes-invisible 任务 1.1）：
// chain_kind → 里程碑标签 + 语义着色（闭环绿 / 上升·复现橙 / 转单金 /
// 派发蓝 / choice 失败红，设计 D2）；台账未来新增而前端未跟的未知形态走
// 中性「处置链」灰标签兜底，不报错（对齐 arbiterOutcomeTone 的 default 语气）。
// i18n 修复轮 batch-P：label 存 intl id（projects.timeline.chain.*），
// ChainNode 渲染时经 intl.formatMessage 解析。
const CHAIN_KIND_META: Record<string, { label: string; color: string }> = {
  'chain-dispatch': { label: 'projects.timeline.chain.dispatch', color: 'blue' },
  'chain-handoff': { label: 'projects.timeline.chain.handoff', color: 'gold' },
  'chain-closed': { label: 'projects.timeline.chain.closed', color: 'green' },
  'chain-escalated': { label: 'projects.timeline.chain.escalated', color: 'orange' },
  'chain-recurrence': { label: 'projects.timeline.chain.recurrence', color: 'orange' },
  'chain-choice-failed': { label: 'projects.timeline.chain.choiceFailed', color: 'red' },
};

// 键查找用 hasOwnProperty 自有键防御（口径同 AdminNode 的 SEV_LABEL，
// code-review item 5f9331c7ecae）：后端下发 'constructor' 等畸形 chain_kind
// 时普通对象查找命中原型链继承键。圆点色与标签着色同源（color）；
// 'default' 非 Timeline dot 合法色，圆点侧归一 gray（unknown 兜底）。
// 分支选择以 if/else 表达（先例：arbiterOutcomeTone，禁止嵌套三元）。
function chainKindMeta(chainKind: string): { label: string; color: string; dot: string } {
  const known = Object.prototype.hasOwnProperty.call(CHAIN_KIND_META, chainKind)
    ? CHAIN_KIND_META[chainKind]
    : null;
  if (known) {
    return { label: known.label, color: known.color, dot: known.color };
  }
  return { label: 'projects.timeline.chain.fallback', color: 'default', dot: 'gray' };
}

// 回退节点判定谓词（code-review item 77b2b6634542）：StateNode 的「↩ 状态回退」
// orange 徽标与主渲染 timeline.map 回调的圆点 colorWarning 着色共用此单一来源，
// 防止两处内联各自演化导致徽标与圆点着色不一致。判定口径：后端 backward 字段
// 单源，缺失时回退旧 !!reason 判定兼容存量/归档数据（语义固化，勿改口径）
function isRollbackNode(item: TimelineItem): boolean {
  return item.backward === true || (item.backward === undefined && !!item.reason);
}

// 状态转移节点的输出信息用默认黑色正文（此前 secondary 灰色不易读），链接分支保留可点
function ReasonText({ reason, onOpenReport }: { reason: string; onOpenReport: () => void }) {
  const m = reason.match(VERIFICATION_LINK_RE);
  if (!m) return <Typography.Text>{reason}</Typography.Text>;
  return (
    <Typography.Text>
      {m[1]}
      <a
        role="button"
        tabIndex={0}
        onClick={onOpenReport}
        onKeyDown={(e) => {
          // 键盘可达（code-review item 5a09c657773d）：裸 a 无 href 不进焦点序，
          // 比照告警展开/清除链接（item 5c90f027199a）补 role/tabIndex/onKeyDown，
          // Enter/Space 触发打开验证报告弹窗，preventDefault 防空格滚动页面
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onOpenReport();
          }
        }}
      >
        {/* 链接文本渲染 m[2] 捕获的原文，与 reason 逐字一致（item 9b337eac9aa8） */}
        {m[2]}
      </a>
      {m[3]}
    </Typography.Text>
  );
}

// ── 四类节点渲染组件（code-review item e71de07a25a4）：原 ~400 行内联 map 回调
// 拆为具名节点组件（StateNode/AdminNode/VerifyNode/RunNode），Timeline items 的
// map 回调只做 kind 分发、圆点着色与 props 组装；共享局部（cardBox/headRow/
// fmtTime/token）经 props 显式传入，各分支 JSX 与拆分前等价，渲染输出不变。
type TimelineNodeShared = {
  item: TimelineItem;
  cardBox: (urgent: boolean) => CSSProperties;
  headRow: CSSProperties;
  fmtTime: (v: string) => string;
  token: ReturnType<typeof theme.useToken>['token'];
  // 节点内嵌盒（立项原话引文框/arbiter 台账块/Agent 总结盒）2026-11-25 用户
  // 指令不设底色（原 quoteBg 双档底整体撤除），盒内容直接落在磁贴上
};

// 状态节点：头部保留「状态转移」标签，from → to 中文标签（同 SPEC 列表 statusMeta）换行显示在内容区；
// 折叠节点携带 chain（完整状态序列）时全链展开渲染，中间状态不省略
// （fast-track 连跳 implemented→testing→verified→done→pushed 只显示一头一尾会掩盖真实途经状态）
// 回退方向单源后端 backward 字段（缺失时回退旧判定兼容存量/归档数据）：
// 带 reason 的前向节点（如恢复直写行的精确 error）不再挂「↩ 状态回退」徽标
function StateNode({
  item, cardBox, headRow, fmtTime, token, onOpenReport,
}: TimelineNodeShared & { onOpenReport: () => void }) {
  const intl = useIntl();
  const isRollback = isRollbackNode(item);
  // 命名防混淆红线（fix-timeline-chain-nodes-invisible 任务 1.3）：此处的
  // item.chain 是 state 折叠节点的「状态序列」字段，与处置链事件节点
  // （kind === 'chain'，ChainNode 分支）无关——链节点判定仅以
  // item.kind === 'chain' 为准，本分支消费逻辑零改动，勿按字段名互串。
  const chainStatuses: string[] = (item.chain && item.chain.length > 1)
    ? item.chain
    : [item.from || '', item.to || ''];
  const statusSeq = chainStatuses.map((s, i) => (
    <Fragment key={`${s}-${i}`}>
      {i > 0 && <Typography.Text type="secondary">→</Typography.Text>}
      <OutlinedTag tone={statusMeta(s || '').tone}>{s ? statusMeta(s).label : '?'}</OutlinedTag>
    </Fragment>
  ));
  // testing 停等注记（add-timeline-ocr-lane-visibility 任务 2.3）：最新
  // 「→ testing」节点在 ocr 门 running 时显示（后端仅对该节点下发 ocr_gate，
  // 其余状态 ocrJoinNote 返回 null 零渲染）；detail 为门禁合成同源辅助文案
  // i18n 修复轮 batch-P：ocrJoinNote 返回 intl id，此处解析（null 兜底不变）
  const ocrNoteId = ocrJoinNote(item.ocr_gate?.status);
  const ocrNote = ocrNoteId ? intl.formatMessage({ id: ocrNoteId }) : null;
  return (
    <div style={cardBox(false)}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Tag>{intl.formatMessage({ id: 'projects.timeline.stateTransfer' })}</Tag>
        {isRollback && <Tag color="orange">{intl.formatMessage({ id: 'projects.timeline.rollbackTag' })}</Tag>}
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {statusSeq}
      </div>
      {/* 立项原话展示块（add-timeline-origin-request 任务 3.2）：首个
          state 节点（含折叠链）携带非空 origin_request 时，在 from→to
          状态行下方渲染原文——样式与 run 节点 Agent 输出总结盒同源
          （token 边框/底色盒式卡片 + 默认正文色，用户定调弃用此前的
          次级灰色小字引用形态，顺带消除硬编码浅色在暗色主题下的
          亮色补丁）；多行原文 white-space: pre-wrap 保留换行完整显示；
          字段缺失或空字符串不渲染任何展示块结构。
          用户定调（2026-10-30）不限高不滚动，原文完整撑开展示
          （覆盖 design D3 的限高滚动兜底） */}
      {item.origin_request && (
        <div
          className="spec-origin-request-quote"
          style={{
            // 2026-11-06 用户指令：去描边（节点本体已是磁贴，盒式边框属双重
            // chrome），上边距 10→6；2026-11-25 用户指令：不设底色（原
            // token.colorBgContainer→quoteBg 双档底亦撤），原文直接落在磁贴上
            marginTop: 6,
            padding: '8px 12px',
            fontSize: 13,
          }}
        >
          <Typography.Text style={{ whiteSpace: 'pre-wrap' }}>
            {item.origin_request}
          </Typography.Text>
        </div>
      )}
      {ocrNote && (
        <div style={{ whiteSpace: 'pre-wrap', marginTop: 10 }}>
          <Typography.Text type="warning" style={{ fontSize: 13 }}>
            {ocrNote}
            {/* 括注用半角 ASCII 括号（code-review item e8d62418e0c6 同型）：文案已随
                locale 切换，括号标点写死 CJK 全角会在 en 语区残留全角排版。
                detail 按界面语言渲染 i18n 结构（quality-gates-i18n），无结构回退原文 */}
            {item.ocr_gate?.detail
              ? `(${renderGateI18n(item.ocr_gate.detail_i18n, (id, values) => intl.formatMessage({ id }, values)) || item.ocr_gate.detail})`
              : ''}
          </Typography.Text>
        </div>
      )}
      {isRollback && (
        <div style={{ whiteSpace: 'pre-wrap', marginTop: 10 }}>
          <ReasonText reason={item.reason || intl.formatMessage({ id: 'projects.timeline.rollbackReason' })} onOpenReport={onOpenReport} />
        </div>
      )}
    </div>
  );
}

// 运维事件节点（add-timeline-admin-events）：紧凑卡片——标题行
// （时间 + 运维处置/升级告警 Tag + severity 着色 + 状态 Tag）+ 摘要
// （description，与其他节点同口径：默认 14px、pre-wrap 可换行）。
// 不渲染 summary markdown 全文（完整四段总结仍由运维记录页承载）。
function AdminNode({ item, cardBox, headRow, fmtTime }: TimelineNodeShared) {
  const intl = useIntl();
  const isEscalation = item.record_kind === 'escalation';
  const sev = String(item.severity || '');
  // severity 着色复用运维记录页语义：critical 红 / major 橙 / 其余灰
  // 分支选择以 if/else 表达（code-review item 93d38a7f6847）：嵌套三元
  // 违反前端「禁止嵌套三元」规则（先例：statusTag 7471b4865219）
  let sevColor: string;
  if (sev === 'critical') {
    sevColor = 'red';
  } else if (sev === 'major') {
    sevColor = 'orange';
  } else {
    sevColor = 'default';
  }
  // 状态 Tag：disposition 终态（resolved 等）绿「已解决」、pending 蓝「处置中」、
  // result 缺失中性「未知状态」（状态不明不宣示已解决）；
  // escalation handled 绿「已处理」、未处理橙
  const dispResult = String(item.result || '');
  const dispDone = !!dispResult && dispResult !== 'pending';
  // 分支选择以 if/else 表达（code-review item 7471b4865219）：嵌套三元
  // 违反前端「禁止嵌套三元」规则（先例：MessageItem avatarFor fd9e3ef421b4）
  let statusTag: ReactNode;
  if (isEscalation) {
    statusTag = item.handled
      ? <Tag color="green" style={{ marginInlineEnd: 0 }}>{intl.formatMessage({ id: 'projects.timeline.handled' })}</Tag>
      : <Tag color="orange" style={{ marginInlineEnd: 0 }}>{intl.formatMessage({ id: 'projects.timeline.unhandled' })}</Tag>;
  } else if (dispDone) {
    statusTag = <Tag color="green" style={{ marginInlineEnd: 0 }}>{intl.formatMessage({ id: 'projects.timeline.resolved' })}</Tag>;
  } else if (dispResult) {
    statusTag = <Tag color="blue" style={{ marginInlineEnd: 0 }}>{intl.formatMessage({ id: 'projects.timeline.disposing' })}</Tag>;
  } else {
    statusTag = <Tag style={{ marginInlineEnd: 0 }}>{intl.formatMessage({ id: 'projects.timeline.unknownStatus' })}</Tag>;
  }
  return (
    <div style={cardBox(false)}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Tag>{isEscalation
          ? intl.formatMessage({ id: 'projects.timeline.escalationAlert' })
          : intl.formatMessage({ id: 'projects.timeline.opsDisposition' })}</Tag>
        <Tag color={sevColor} style={{ marginInlineEnd: 0 }}>
          {/* SEV_LABEL 查找用 hasOwnProperty 自有键防御（code-review item
              5f9331c7ecae，口径同 codeFixGuidance.isKnownReason）：后端下发
              'constructor' 等畸形 severity 时普通对象查找命中原型链继承键
              拿到函数，作为子节点渲染会抛运行时错 */}
          {Object.prototype.hasOwnProperty.call(SEV_LABEL, sev) ? SEV_LABEL[sev] : sev || intl.formatMessage({ id: 'projects.timeline.unknownShort' })}
        </Tag>
        {statusTag}
      </div>
      <Typography.Text style={{ whiteSpace: 'pre-wrap', display: 'block' }}>
        {item.description || ''}
      </Typography.Text>
    </div>
  );
}

// 处置链事件节点（fix-timeline-chain-nodes-invisible 任务 1.2）：链事件台账
// 联查节点（get_spec_timeline kind="chain"，add-escalation-chain-admin-arbiter
// 5.1 后端已交付；此前前端落兜底守卫渲染为空 listitem——处置链节点实际不可见，
// 用户误判「没有 arbiter 处理节点」）。紧凑卡片：标题行（时间 + 链里程碑中文
// 标签 Tag + signal_type 副标签）+ 正文一行 summary（台账 action_or_upgrade
// 摘要，后端已截断 200 字符）。对齐 admin 节点紧凑范式，不渲染 markdown 全文
// （完整台账仍由运维页处置链视图承载）。纯展示块，无任何交互形态。
function ChainNode({ item, cardBox, headRow, fmtTime }: TimelineNodeShared) {
  const intl = useIntl();
  const meta = chainKindMeta(item.chain_kind || '');
  return (
    <div style={cardBox(false)}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>
          {intl.formatMessage({ id: meta.label })}
        </Tag>
        {!!item.signal_type && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {item.signal_type}
          </Typography.Text>
        )}
      </div>
      <Typography.Text style={{ whiteSpace: 'pre-wrap', display: 'block' }}>
        {item.summary || ''}
      </Typography.Text>
    </div>
  );
}

// 验证执行节点（verify_engine 确定性执行，非 agent run）：原时间轴
// 不可见导致 testing→verified 连跳被误读为「跳过验证」
// （fix-provider-transient-backoff 事故）。节点不着红：有失败也可能
// 被 judge 判定通过（裁决权在 judge），失败数只在内容行文字着色。
// 橙=有失败/警告/env 受阻，绿=全过。
function VerifyNode({ item, cardBox, headRow, fmtTime, token }: TimelineNodeShared) {
  const intl = useIntl();
  const vDur =
    item.duration_seconds !== null && item.duration_seconds !== undefined
      ? fmtDuration(item.duration_seconds)
      : '';
  // 统计明细（N 场景/通过/失败/错误/警告）放内容区正文行：数字着色、
  // total/passed 恒展示（0 场景/通过 0 是有效信息）、failed/errors/warnings
  // 0 值省略，分隔符对齐列表页 VerifyCell 悬浮汇总口径；耗时放标题行
  // 数字着色走语义 token（code-review 180d01dc3edb，对齐 b64f38deac7d
  // token 化口径）：通过 colorSuccess、失败/错误 colorError、警告
  // colorWarning，随主题定制变化
  const statParts: ReactNode[] = [];
  if (item.total !== null && item.total !== undefined) {
    statParts.push(<span key="total">{intl.formatMessage({ id: 'projects.timeline.stat.total' }, { n: item.total })}</span>);
  }
  if (item.passed !== null && item.passed !== undefined) {
    statParts.push(<span key="passed" style={{ color: token.colorSuccess }}>{intl.formatMessage({ id: 'projects.timeline.stat.passed' }, { n: item.passed })}</span>);
  }
  if (!!item.failed) {
    statParts.push(<span key="failed" style={{ color: token.colorError }}>{intl.formatMessage({ id: 'projects.timeline.stat.failed' }, { n: item.failed })}</span>);
  }
  if (!!item.errors) {
    statParts.push(<span key="errors" style={{ color: token.colorError }}>{intl.formatMessage({ id: 'projects.timeline.stat.errors' }, { n: item.errors })}</span>);
  }
  if (!!item.warnings) {
    statParts.push(<span key="warnings" style={{ color: token.colorWarning }}>{intl.formatMessage({ id: 'projects.timeline.stat.warnings' }, { n: item.warnings })}</span>);
  }
  return (
    <div style={cardBox(false)}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Typography.Text style={{ fontSize: 12 }}>{intl.formatMessage({ id: 'projects.timeline.verifyTitle' })}</Typography.Text>
        {vDur && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.timeline.duration' }, { dur: vDur })}
          </Typography.Text>
        )}
      </div>
      {statParts.length > 0 && (
        <div style={{ fontSize: 14 }}>
          {statParts.map((node, i) => (
            <Fragment key={i}>
              {/* code-review 180d01dc3edb：分隔符走 colorTextQuaternary
                  （原 rgba(0,0,0,0.45) 在暗色主题深底上几乎不可见） */}
              {i > 0 && <span style={{ color: token.colorTextQuaternary }}> · </span>}
              {node}
            </Fragment>
          ))}
        </div>
      )}
      {item.env_error && (
        <div style={{ whiteSpace: 'pre-wrap', marginTop: 4 }}>
          <Typography.Text type="warning" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.timeline.envBlocked' }, { msg: item.env_error })}
          </Typography.Text>
        </div>
      )}
    </div>
  );
}

// 运行节点：头部时间 + Agent 标签 + 状态/成本/重试/耗时标注 + 活跃 run「终止」
// 操作，正文承载终态原因、ocr 车道摘要、arbiter 处置台账联查块、ClaudeCode
// 总结 markdown 与「查看运行记录」折叠面板。
function RunNode({
  item, cardBox, headRow, fmtTime, token, isMobile, name, cancelNotices, onCancelRun, onViewRecord,
}: TimelineNodeShared & {
  isMobile: boolean;
  name: string;
  cancelNotices: Record<string, string>;
  onCancelRun: (runId: string) => void;
  onViewRecord: (runId: string, harness?: string) => void;
}) {
  const intl = useIntl();
  const scheme = useThemeScheme();
  const st = item.status || '';
  const isErr = st === 'error';
  // 门禁拒绝（add-timeline-gate-failure-display D5）：产物硬门失败终止本次
  // attempt 的独立终态，语义等同 error（失败）——不并入失败分支会落入下方
  // 绿色兜底，重现「门禁连续拒绝显示成一串顺利收工绿点」的误导
  const isGateBlocked = st === 'gate-blocked';
  // 原地重试弃置件（superseded）：本身不是失败终态（圆点/Tag 仍绿——失败归因由
  // 紧随其后的 gate-blocked 节点承担，避免同一次失败出现两个红节点），但带原因
  // 时由 reasonTone 渲染中性色「原地重试：」行，MUST NOT 呈现为无原因绿点
  const isFailed = isErr || isGateBlocked;
  const reasonView = reasonTone(st);
  // interrupted/cancelled：已终结但非崩溃（daemon 停机/启动清扫补写/
  // 人工取消），橙色区别于 error 红；不处理会落入 else 误显成功绿
  const isRunning = st === 'running' || st === 'empty';
  // 圆点着色五分支单源（add-spec-topology-bigscreen 3.1 等价迁移至
  // runDotColor：error/gate-blocked 红、interrupted/cancelled 橙、
  // stale 灰、running/empty 蓝、其余绿兜底——渲染输出与迁移前一致）
  const dotColor = runDotColor(st);
  const dur =
    item.duration_seconds !== null && item.duration_seconds !== undefined
      ? fmtDuration(item.duration_seconds)
      : '';
  const isFix = item.spec && String(item.spec).startsWith('fix-');

  return (
    <div style={cardBox(isFailed)}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Typography.Text style={{ fontSize: 12 }}>{agentLabel(item)}</Typography.Text>
        {item.llm && <Tag color="blue" style={{ marginInlineEnd: 0 }}>{item.llm}</Tag>}
        {/* add-model-billing-cost-display：可计价 run 成本标注（样式同 llm Tag；
            不可计价节点不下发 cost_usd，不渲染，避免历史节点噪音） */}
        {item.cost_usd !== null && item.cost_usd !== undefined && (
          <Tag color="green" style={{ marginInlineEnd: 0 }}>{formatUsd(item.cost_usd)}</Tag>
        )}
        {(item.retry_count ?? 0) > 0 && (
          <Tag color="orange" style={{ marginInlineEnd: 0 }}>
            {intl.formatMessage({ id: 'projects.timeline.retries' }, { count: item.retry_count ?? 0 })}{item.retry_max ? `/${item.retry_max}` : ''}
          </Tag>
        )}
        {/* 配色单一来源复用 dotColor（含 isAborted 橙色分支），与圆点语义一致 */}
        <Tag color={dotColor} style={{ marginInlineEnd: 0 }}>
          {isGateBlocked ? intl.formatMessage({ id: 'projects.timeline.gateBlocked' }) : st || intl.formatMessage({ id: 'projects.timeline.unknownStatus' })}
        </Tag>
        {isFix && <Tag color="orange">🔧 {item.spec}</Tag>}
        {dur && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.timeline.duration' }, { dur })}
          </Typography.Text>
        )}
        {/* add-run-cancel（4.2）：活跃 run 提供「终止」操作，确认弹窗确认后才发起 */}
        {isRunning && item.run_id && (
          <Button
            size="small"
            danger
            type="text"
            onClick={() => onCancelRun(item.run_id!)}
          >
            {intl.formatMessage({ id: 'projects.timeline.cancelRun' })}
          </Button>
        )}
        {/* cancelNotices 查表同文件其余后端无类型字段查表口径（SEV_LABEL 等）：
            hasOwnProperty 自有键防御，run_id 来自后端，避免命中继承键 */}
        {item.run_id &&
          Object.prototype.hasOwnProperty.call(cancelNotices, item.run_id) &&
          cancelNotices[item.run_id] && (
            <Typography.Text type="success" style={{ fontSize: 12 }}>
              {cancelNotices[item.run_id]}
            </Typography.Text>
          )}
      </div>
      {/* 终态原因（run 产物 error/interrupted/cancelled/superseded/
          gate-blocked 事件的人类可读原因）：不展开运行记录即可见死因；
          运行中/成功 run 下发空串不渲染。
          error 与门禁拒绝（gate-blocked）红色（同节点圆点语义）；门禁拒绝
          前缀与失败原因区分，便于一眼分清「产物门拒绝」与「运行崩了」；
          superseded 为被弃置的中间产物，中性色 + 「原地重试：」前缀；
          interrupted/cancelled 已终结非崩溃用橙色 */}
      {!!item.reason && (
        <div style={{ marginBottom: 8 }}>
          <Typography.Text type={reasonView.tone} style={{ fontSize: 13 }}>
            {reasonView.prefix}
            {item.reason}
          </Typography.Text>
        </div>
      )}
      {/* ocr 车道审查对象摘要（add-timeline-ocr-lane-visibility 任务 2.3）：
          转录 start 事件 message（分支与 from..to 审查区间）；缺失不渲染 */}
      {item.lane_summary && (
        <div style={{ marginBottom: 8 }}>
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            {item.lane_summary}
          </Typography.Text>
        </div>
      )}
      {/* arbiter 处置台账联查块（add-arbiter-quality-display 任务 2.3）：
          命中台账条目的 arbiter run 节点渲染「结论 Tag（着色区分自主
          处置/升级人工）+ 根因摘要行 + 处置动作/升级理由摘要行」；
          字段缺失静默省略对应行；无 arbiter 字段的节点零渲染（与
          现状逐字节等价）。纯展示块，无任何交互形态。 */}
      {item.arbiter && (
        <div
          style={{
            marginBottom: 8,
            padding: '8px 12px',
            border: `1px solid ${token.colorBorderSecondary}`,
            borderRadius: 8,
            fontSize: 13,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Tag color={arbiterOutcomeTone(item.arbiter.kind)} style={{ marginInlineEnd: 0 }}>
              {arbiterOutcomeLabel(item.arbiter.kind)}
            </Tag>
          </div>
          {!!item.arbiter.root_cause && (
            <div style={{ marginTop: 4, whiteSpace: 'pre-wrap' }}>
              <Typography.Text style={{ fontSize: 13 }}>
                {intl.formatMessage({ id: 'projects.timeline.arbiter.rootCause' }, { cause: item.arbiter.root_cause })}
              </Typography.Text>
            </div>
          )}
          {!!item.arbiter.action_or_upgrade && (
            <div style={{ marginTop: 4, whiteSpace: 'pre-wrap' }}>
              <Typography.Text style={{ fontSize: 13 }}>
                {intl.formatMessage({ id: arbiterActionFieldLabel(item.arbiter.kind) })}{item.arbiter.action_or_upgrade}
              </Typography.Text>
            </div>
          )}
        </div>
      )}
      {/* ClaudeCode 最后一条总结（result 字段，markdown）：不展开运行记录即可掌握结论。
          2026-11-06 用户指令：去描边（节点本体已是磁贴）、上左右内边距收紧——
          padding 8px 12px → 0px 12px；2026-11-25 用户指令：不设底色（quoteBg
          双档底撤除），总结直接落在磁贴上 */}
      {item.summary && (
        <div
          style={{
            marginBottom: 8,
            padding: '0px 12px',
            fontSize: 13,
          }}
        >
          <Markdown remarkPlugins={TIMELINE_REMARK_PLUGINS} components={markdownComponents}>
            {item.summary}
          </Markdown>
        </div>
      )}
      {item.run_id && (
        <Collapse
          ghost
          size="small"
          items={[
            {
              key: 'run-stream',
              label: (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  {intl.formatMessage({ id: 'projects.timeline.viewRunRecord' })}
                  <Button
                    type="text"
                    size="small"
                    title={intl.formatMessage({ id: 'projects.timeline.maximizeView' })}
                    icon={<FullscreenOutlined />}
                    onClick={(e) => {
                      e.stopPropagation();
                      onViewRecord(item.run_id!, item.harness);
                    }}
                  />
                </span>
              ),
              // ClaudeOutputPane 依赖父容器高度约束，这里限高滚动避免时间轴被长运行拉穿
              children: (
                <div
                  className="claude-msg-portal"
                  /* 二轮验收（2026-11-25 用户指令「运行记录跟随主题」）：撤亮锁，
                     pane 深档经 global.less [data-fenix-theme='dark'] 变量组覆盖；
                     wrapper 底深档透明落页面基色（token.colorBorderSecondary
                     antd token 双档自动跟随），浅档字节不变 */
                  style={{ maxHeight: 480, overflow: 'auto', border: `1px solid ${token.colorBorderSecondary}`, borderRadius: 8, padding: isMobile ? 4 : 8, background: scheme === 'dark' ? 'transparent' : token.colorBgLayout }}
                >
                  {/* 品牌投影（add-harness-brand-projection 3.1）：内嵌 pane 与
                      最大化弹窗同口径注入 run 节点的 harness */}
                  <HarnessBrandProvider harness={item.harness}>
                    <ClaudeOutputPane runId={item.run_id!} project={name} />
                  </HarnessBrandProvider>
                </div>
              ),
            },
          ]}
        />
      )}
    </div>
  );
}

// add-model-billing-cost-display（design D5）：金额格式化（formatUsd）已等价
// 迁至 @/utils/runVisual（add-spec-topology-bigscreen 3.1），本文件经顶部
// import + re-export 单点转发，detail.tsx 既有 import 路径零改动。

// 集成验证轮次节点（add-integration-verify 4.1，kind="integration-verify"）：
// 轮次号 + 状态 Tag + 容器端点/时长/触发来源元信息行；活跃轮场景进度条 +
// 「点击节点查看 VNC 实况」提示；失败节点附失败于场景 N 注记。布局与组件
// 选型对齐 prototype/ 锚 iv-timeline / iv-node-integration-running /
// iv-node-integration-failed（节点由用户点击手势打开弹窗——交互契约：
// onOpenIntegrationVerify 由父页注入）。轮次状态 → Tag 色/文案键单源自
// services/dashboard 的 IV_ROUND_STATUS_META（与 IntegrationVerifyModal 弹窗
// 头部同源，code-review item 17e758ef4c9c）；未知值走中性 default 兜底。

function IntegrationVerifyNode({
  item, cardBox, headRow, fmtTime, token, onOpen, name, spec, viewerKinds,
}: TimelineNodeShared & {
  onOpen: (item: TimelineItem) => void; name: string; spec?: string;
  viewerKinds?: Record<string, 'vnc' | 'terminal' | null>;
}) {
  const intl = useIntl();
  const status = String(item.status || '');
  // 轮次形态与实况类型（add-iv-workstation-flavors 2.3）：summary 的
  // viewer_kind 优先，端点已销毁（终态轮）时回退轮次 flavor 推导
  const flavor = item.flavor || 'windows';
  // null 表示 summary 已登记该端点但无 viewer（不提供实况入口）；undefined
  // 表示 summary 未命中（终态轮端点已销毁等）→ 回退形态推导
  // endpoint 来自后端无类型字段，查表同文件其余后端无类型字段查表口径
  // （cancelNotices/SEV_LABEL 等）：hasOwnProperty 自有键防御，避免命中继承键
  const endpointViewerKind = item.endpoint && viewerKinds
    && Object.prototype.hasOwnProperty.call(viewerKinds, item.endpoint)
      ? viewerKinds[item.endpoint]
      : undefined;
  const viewerKind = resolveViewerKind(endpointViewerKind, flavor);
  const known = Object.prototype.hasOwnProperty.call(IV_ROUND_STATUS_META, status)
    ? IV_ROUND_STATUS_META[status]
    : null;
  const roundNo = item.round ?? 0;
  const progress = item.progress || { done: 0, total: 0 };
  const isActive = status === 'queued' || status === 'running';
  const ivDur = item.duration_seconds ?? item.elapsed ?? null;
  const durText = ivDur && ivDur > 0 ? fmtDuration(ivDur) : '';
  // 失败于场景 N 注记（失败节点）：取首个 fail 判词的 scenario 序号（后端
  // reason 已含摘要，场景号从 progress/verdicts 推不出时省略注记）
  const failedAt = status === 'failed' ? (item.failed_at_scenario ?? null) : null;
  // 用户指令（2026-12-06 m02998）：VNC 嵌在时间轴节点内展开（对齐 run 节点
  // 「查看运行记录」内嵌 Collapse 形态），不再整卡点击弹窗；完整弹窗降级为
  // 折叠头右侧全屏按钮副入口（onOpen 手势保留在该按钮上）
  return (
    <div style={{ ...cardBox(status === 'failed') }}>
      <div style={headRow}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {fmtTime(item.time)}
        </Typography.Text>
        <Typography.Text strong style={{ fontSize: 13 }}>
          {intl.formatMessage({ id: 'projects.timeline.iv.title' }, { round: roundNo })}
        </Typography.Text>
        <Tag color={known ? known.color : 'default'} style={{ marginInlineEnd: 0 }}>
          {known ? intl.formatMessage({ id: known.key }) : status || intl.formatMessage({ id: 'projects.timeline.unknownStatus' })}
        </Tag>
        {item.gate && (
          <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>
            {intl.formatMessage({ id: 'projects.timeline.iv.gate' })}
          </Tag>
        )}
      </div>
      <div className="tnum" style={{ fontSize: 11, color: token.colorTextTertiary, marginBottom: 2 }}>
        {[
          item.endpoint || '',
          // 工位形态显示名（Windows 桌面 / Windows SSH / Linux SSH / Android）
          intl.formatMessage({ id: ivFlavorLabelKey(flavor) }),
          durText ? intl.formatMessage({ id: 'projects.timeline.iv.duration' }, { dur: durText }) : '',
          item.trigger || '',
          failedAt != null ? intl.formatMessage({ id: 'projects.timeline.iv.failedAt' }, { n: failedAt }) : (item.reason || ''),
        ].filter(Boolean).join(' · ')}
      </div>
      {/* 进行中轮进度块：占满节点宽，进度行带当前执行事项（2026-12-14 用户
          指令「当前所进行的事情要在上方进度条中显示；进度条宽度调整为
          100%」；文案拼装单源 ivProgressLine） */}
      {isActive && (progress.total || 0) > 0 && (
        <div style={{ marginTop: 4 }}>
          <Progress
            percent={Math.round(((progress.done || 0) / progress.total) * 100)}
            size="small"
            showInfo={false}
            strokeColor={token.colorPrimary}
            trailColor={token.colorBorderSecondary}
          />
          <div className="tnum" style={{ fontSize: 11, color: token.colorTextTertiary, marginTop: 2 }}>
            {ivProgressLine(item, progress, (id, values) => intl.formatMessage({ id }, values))}
          </div>
        </div>
      )}
      {isActive && (
        <div style={{ fontSize: 11, color: token.colorTextTertiary, marginTop: 2 }}>
          {intl.formatMessage({ id: ivTimelineHintKey(viewerKind) })}
        </div>
      )}
      {name && spec && (
        <Collapse
          // 默认展开态随轮次活跃态（2026-12-11 批注会话 dashboard-spec-detail 用户
          // 指令）：进行中（排队/运行）默认展开——节点内直接可见 VNC 实况；已结束
          //（通过/失败/终止）默认收起，用户可手动展开回看。key 绑活跃态：轮次在
          // 页面上由进行中跃迁为已结束时 Collapse 重挂载、按新缺省态收起（手动
          // 展开过的已结束轮在同一活跃态内保持手动态，轮询重渲染不扰动）。
          key={isActive ? 'iv-inline-live' : 'iv-inline-finished'}
          ghost
          size="small"
          defaultActiveKey={isActive ? [`iv-inline-${roundNo}`] : []}
          items={[
            {
              key: `iv-inline-${roundNo}`,
              label: (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  {intl.formatMessage({ id: 'projects.timeline.iv.viewRecord' })}
                  <Button
                    type="text"
                    size="small"
                    title={intl.formatMessage({ id: 'projects.timeline.maximizeView' })}
                    icon={<FullscreenOutlined />}
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpen(item);
                    }}
                  />
                </span>
              ),
              children: (
                <IntegrationVerifyInline
                  endpoint={item.endpoint || ''}
                  status={status}
                  phase={item.phase || ''}
                  spec={spec}
                  roundNo={roundNo}
                  viewerKind={endpointViewerKind === null ? null : viewerKind}
                  flavor={flavor}
                  project={name}
                  runId={item.run_id}
                  onOpenFull={() => onOpen(item)}
                />
              ),
            },
          ]}
        />
      )}
    </div>
  );
}

// 集成验证轮次状态 → 时间轴圆点色（add-integration-verify 4.1）：运行中/排队
// 蓝、失败红、通过绿、终止橙，unknown 兜底 gray。比照 CHAIN_KIND_META 先例提为
// 模块级查找表（code-review item 1d868e72849f：原四层嵌套三元违反本文件
// 「禁止嵌套三元」口径）；键查找 hasOwnProperty 自有键防御（同 chainKindMeta，
// code-review item 5f9331c7ecae 口径）。
const IV_ROUND_DOT_COLOR: Record<string, string> = {
  running: 'blue',
  queued: 'blue',
  failed: 'red',
  passed: 'green',
  stopped: 'orange',
};

function ivRoundDotColor(status: string): string {
  if (Object.prototype.hasOwnProperty.call(IV_ROUND_DOT_COLOR, status)) {
    return IV_ROUND_DOT_COLOR[status];
  }
  return 'gray';
}

export default function SpecTimeline({
  timeline,
  isMobile,
  name,
  spec,
  cancelNotices,
  onCancelRun,
  onViewRecord,
  onOpenVerificationReport,
  onOpenIntegrationVerify,
  viewerKinds,
  footer,
}: {
  timeline: TimelineItem[];
  isMobile: boolean;
  name: string;
  spec?: string;
  cancelNotices: Record<string, string>;
  onCancelRun: (runId: string) => void;
  onViewRecord: (runId: string, harness?: string) => void;
  onOpenVerificationReport: () => void;
  onOpenIntegrationVerify: (item: TimelineItem) => void;
  /** 集成验证端点实况类型（summary viewer_kind；缺失回退轮次 flavor 推导） */
  viewerKinds?: Record<string, 'vnc' | 'terminal' | null>;
  // 时间轴右下角插槽（2026-12-11 批注会话 dashboard-spec-detail 用户指令）：
  // 「发起集成验证」入口由父页注入——点击后新轮节点追加在时间轴末尾，入口
  // 紧邻其产物；按钮语义（确认弹层/在飞防重/未安装提示）仍归父页
  footer?: ReactNode;
}) {
  // 底色/边框历史口径（code-review item b64f38deac7d 曾将硬编码浅色
  // #fafafa/#fff/#f0f0f0 全部 token 化以消除暗色主题亮色补丁）；2026-11-06
  // Bento 磁贴形态指令让非急态磁贴回用纯白底——该指令对浅档继续有效（发丝边
  // + 12 圆角 + 软阴影 + 纯白底形态不变）；深档原「亮色补丁属有意取舍」口径
  // 已被 fix-dashboard-dark-theme-ui-defects（2026-11-25 用户验收反馈）取代：
  // 深档改走 theme.ts 双档卡族（bg #232324 系 + 白 alpha 描边，同 spec-detail
  // 卡族），不再留白卡×黑底引文框的反转形态。急态红边/红底仍走
  // colorError/colorErrorBg 语义 token 不动。useToken 只能在组件内调用
  // （同 SessionPanel.tsx 惯例）
  const { token } = theme.useToken();
  const pal = useDshPalette();
  const cardBox = (urgent: boolean): CSSProperties => ({
    padding: isMobile ? 8 : 12,
    // Bento 磁贴形态（2026-11-06 用户指令：节点各自成磁贴）：浅档发丝边 + 12
    // 圆角 + 软阴影 + 纯白底（theme.ts 双档 token 浅档值）；深档卡底/描边随
    // palette 切换（D2 同 spec-detail 卡族）；urgent（失败 run / 门禁拒绝）
    // 保留警示描边与红软底——数据语义色不随视觉换轨
    borderRadius: 12,
    border: urgent ? `1px solid ${token.colorError}` : `1px solid ${pal.timelineTileBorder}`,
    background: urgent ? token.colorErrorBg : pal.timelineTileBg,
    boxShadow:
      '0 1px 3px var(--fenix-tile-shadow-a), 0 1px 2px var(--fenix-tile-shadow-b)',
  });
  const headRow: CSSProperties = {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    marginBottom: 8,
    flexWrap: 'wrap',
  };
  // 时间轴头部时间格式化（utils/datetime.ts 单源，code-review item
  // 13ec66ff34fe）：fallback '' 补空值早退且保持原「空值回退原文」行为
  const fmtTime = (v: string) => fmtDateTime(v, '');

  return (
    <>
      <Timeline
        items={timeline.map((item) => {
          // kind 分发（code-review item e71de07a25a4）：四类节点渲染拆为上方
          // 具名组件，map 回调只做 kind 分发、圆点着色与 props 组装；共享局部
          // 经 props 显式传入，各分支 JSX 与拆分前等价，渲染输出不变
          const shared = { item, cardBox, headRow, fmtTime, token };
          if (item.kind === 'state') {
            // 回退圆点走语义 token.colorWarning（code-review 180d01dc3edb，对齐
            // b64f38deac7d token 化口径）：与 StateNode 内「↩ 状态回退」orange
            // Tag 同语气；runDotColor 以 status 为输入、回退是方向语义非状态，
            // 故不直接复用
            const isRollback = isRollbackNode(item);
            return {
              color: isRollback ? token.colorWarning : 'gray',
              children: <StateNode {...shared} onOpenReport={onOpenVerificationReport} />,
            };
          }

          if (item.kind === 'admin') {
            return { color: 'blue', children: <AdminNode {...shared} /> };
          }

          // 验证执行节点圆点：橙=有失败/警告/env 受阻，绿=全过（口径详见
          // VerifyNode 头注）
          if (item.kind === 'verify') {
            const vFailed = (item.failed || 0) + (item.errors || 0);
            const hasIssue = vFailed > 0 || !!item.env_error;
            const vWarn = (item.warnings || 0) > 0;
            return {
              color: hasIssue || vWarn ? 'orange' : 'green',
              children: <VerifyNode {...shared} />,
            };
          }

          // 处置链事件节点（fix-timeline-chain-nodes-invisible 任务 1.2）：
          // 分支置于兜底守卫之前——链节点此前落守卫降级为裸灰点（无卡片体）。
          // 圆点色与链标签着色同源（chainKindMeta 单源，设计 D2）；unknown
          // 兜底的 'default' 非 Timeline dot 合法色，圆点侧归一 gray
          if (item.kind === 'chain') {
            const meta = chainKindMeta(item.chain_kind || '');
            return { color: meta.dot, children: <ChainNode {...shared} /> };
          }

          // 集成验证轮次节点（add-integration-verify 4.1）：失败节点红色磁贴
          // （urgent 描边同失败 run 语义），其余状态中性磁贴；圆点运行中蓝/
          // 失败红/通过绿/终止橙/排队蓝，点击打开轮次弹窗（用户点击手势）
          if (item.kind === 'integration-verify') {
            return {
              color: ivRoundDotColor(String(item.status || '')),
              children: (
                <IntegrationVerifyNode
                  {...shared}
                  name={name}
                  spec={spec}
                  viewerKinds={viewerKinds}
                  onOpen={onOpenIntegrationVerify}
                />
              ),
            };
          }

          // 兜底守卫（add-timeline-admin-events）：以上各 kind 分支未处理的
          // 已知/未知 kind 一律降级为灰点（只留时间轴圆点，不渲染卡片体），
          // 不报错崩渲染
          if (item.kind !== 'run') {
            return { color: 'gray' };
          }

          // 运行节点：圆点着色五分支单源 runDotColor（详见 RunNode 头注）
          return {
            color: runDotColor(item.status || ''),
            children: (
              <RunNode
                {...shared}
                isMobile={isMobile}
                name={name}
                cancelNotices={cancelNotices}
                onCancelRun={onCancelRun}
                onViewRecord={onViewRecord}
              />
            ),
          };
        })}
        />
      {/* footer 插槽：时间轴右下角（见 props 注释） */}
      {footer ? (
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>{footer}</div>
      ) : null}
    </>
  );
}
