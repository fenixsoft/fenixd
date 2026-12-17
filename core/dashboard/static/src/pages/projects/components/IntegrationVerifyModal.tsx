// IntegrationVerifyModal.tsx — 集成验证轮次实况弹窗（add-integration-verify 4.2）。
//
// UI 真相源：spec/changes/add-integration-verify/prototype/（vendor 级原型，
// 用户已批准，锚 iv-modal/iv-modal-meta/iv-modal-vnc/iv-modal-scenarios/
// iv-modal-footer）。视觉遵循仓库根 DESIGN.md（theme.ts 单源 token、静态渲染
// 禁动画、tabular-nums）。
//
// 结构（对齐原型）：meta 条（触发来源/容器/执行车道/时长）→ VNC 实况入口卡
// （默认收起：状态点 + 端点 + 「弹出实况窗口」，window.open 经同源反代
// viewer/logs 地址单源 ivViewerUrl/ivLogsUrl 弹独立窗口（嵌入态感知，见
// ivViewerUrl.ts）；失败/终止轮=已冻结·日志回放语义）→ 运行中轮场景进度条
// → 集成场景清单（占满弹窗宽度）→ 页脚操作
//
// 2026-12-14 用户指令：「显示思考过程……用『查看运行记录』控件……在弹出窗口显示
// 时，用 tab 页签来显示 vnc 和思考过程」——VNC 入口卡与 agent 过程收进页签
// （IvRoundTabs）：「桌面实况」= 原 VncEntry；「Agent 过程」= 运行记录控件
// ClaudeOutputPane（轮次会话落标准 run 记录，run_id = iv-<spec>-<round>）。
//（活跃轮 终止验证；失败/被终止轮 重新发起集成验证；查看完整 JSONL 日志）。
//
// 2026-12-11 批注会话 dashboard-spec-detail 用户指令（supersede 原型左列场景
// 清单 + 右列操作日志的双列布局）：操作日志面板（原型的日志列锚）移除——长
// 判词备注曾把场景行撑出列盒、被日志列遮挡；完整日志仍经页脚「查看完整
// JSONL 日志」打开。场景行改为文字自动换行（见 IvScenarioList）。
//
// 数据：getIntegrationVerifyRounds 轮询刷新（活跃轮 3s 节拍；终态停表）。
// 弹窗由用户点击手势打开（时间轴节点点击）。
import { App, Button, Modal, Popconfirm, Progress, Select, Space, Tabs, Tag, theme, Typography } from 'antd';
import { useCallback, useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { useIntl } from '@umijs/max';
import {
  getIntegrationVerifyRounds,
  getPlaygroupSummary,
  IV_ROUND_STATUS_META,
  stopIntegrationVerifyRound,
  triggerIntegrationVerify,
} from '@/services/dashboard';
import type { IvRound } from '@/services/dashboard';
import { fmtDuration } from '@/utils/duration';
import {
  ivEmbeddedHintKey,
  ivFlavorLabelKey,
  ivLiveTitleKey,
  resolveViewerKind,
  viewerKindFromFlavor,
  type IvViewerKind,
} from '@/utils/ivViewerKind';
import { ClaudeOutputPane, HarnessBrandProvider } from '@/components/claude-msg';
import { ivLogsUrl, ivViewerUrl } from './ivViewerUrl';
import VncLiveFrame from './VncLiveFrame';

// 活跃轮轮询节拍（3s：进度/场景判词同屏刷新，无整页刷新）
const POLL_MS = 3000;

// 端点取值 helper（code-review item 97d470cce215）：实际映射端点优先回落
// 声明端点，两者皆空返回空串——VncEntry 与 openFullLogs 共用同一回退口径
// （openFullLogs 原先只取 endpoint、漏 expected_endpoint 回退）。
function roundEndpoint(round: { endpoint?: string; expected_endpoint?: string } | null | undefined): string {
  return round?.endpoint || round?.expected_endpoint || '';
}

// 轮次状态 → Tag 色/文案键：单源自 services/dashboard 的
// IV_ROUND_STATUS_META（与 SpecTimeline 时间轴节点同源，code-review item
// 17e758ef4c9c）；未知值走中性 default 兜底不报错。

// 场景判词状态 → Tag（通过/失败/跳过；运行中与待执行由场景序推算）。
// 纯映射函数：label 由调用方传 intl 解析器注入（模块级函数无 React 上下文，
// SpecTimeline arbiterActionFieldLabel 同款纪律——存 intl id 渲染期解析）
function scenarioStatusMeta(kind: string, fmt: (id: string) => string): { color: string; label: string } {
  if (kind === 'pass') return { color: 'success', label: fmt('projects.iv.scenario.status.pass') };
  if (kind === 'fail') return { color: 'error', label: fmt('projects.iv.scenario.status.fail') };
  if (kind === 'skip') return { color: 'default', label: fmt('projects.iv.scenario.status.skip') };
  if (kind === 'running') return { color: 'processing', label: fmt('projects.iv.scenario.status.running') };
  return { color: 'default', label: fmt('projects.iv.scenario.status.pending') };
}

// 场景清单（纯展示，具名导出供单测直接 SSR）：场景名 + 状态 Tag 一行，时间戳
// 与判词备注在其下整行换行（此前的单行 CSS 省略没有宽度约束——round 28 的
// 578/789 字备注实测排成 3895px/5323px 单行，场景名被挤到 0 宽；2026-12-11
// 批注会话 dashboard-spec-detail 用户指令「文字自动换行、表格占满容器」）。
// 场景判词状态：有判词取判词；无判词且序号为进行中轮进度下一位标「运行中」；
// 其余「待执行」。
export function IvScenarioList({
  scenarios,
  verdicts,
  isActive,
  progress,
}: {
  scenarios: NonNullable<IvRound['scenarios']>;
  verdicts: NonNullable<IvRound['verdicts']>;
  isActive: boolean;
  progress: { done: number; total: number };
}) {
  const intl = useIntl();
  const { token } = theme.useToken();
  const verdictByNo = new Map<number, { status: string; note?: string; ts?: string }>();
  verdicts.forEach((v, i) => {
    verdictByNo.set(Number(v.scenario || i + 1), { status: String(v.status || 'pending'), note: v.note, ts: v.ts });
  });
  return (
    <div data-proto-id="iv-modal-scenarios">
      <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 6 }}>
        {intl.formatMessage({ id: 'projects.iv.scenarios.title' })}
      </div>
      {scenarios.length === 0 && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {intl.formatMessage({ id: 'projects.iv.scenarios.empty' })}
        </Typography.Text>
      )}
      {scenarios.map((s, i) => {
        const no = Number(s.id || i + 1);
        const v = verdictByNo.get(no);
        let kind = v?.status || 'pending';
        if (!v && isActive && no === (progress.done || 0) + 1) kind = 'running';
        const meta = scenarioStatusMeta(kind, (id) => intl.formatMessage({ id }));
        return (
          <div key={no} style={{ padding: '7px 0', borderBottom: `1px solid ${token.colorBorderSecondary}` }}>
            <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8 }}>
              <Typography.Text style={{ fontSize: 13, minWidth: 0, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                {no}. {s.name}
              </Typography.Text>
              <Tag color={meta.color} style={{ fontSize: 12, marginInlineEnd: 0, flexShrink: 0 }}>{meta.label}</Tag>
            </div>
            {v?.ts || v?.note ? (
              <div className="tnum" style={{ display: 'flex', alignItems: 'baseline', flexWrap: 'wrap', gap: '2px 10px', marginTop: 2 }}>
                {v?.ts && (
                  <span style={{ fontSize: 11, color: token.colorTextTertiary, whiteSpace: 'nowrap' }}>{v.ts}</span>
                )}
                {v?.note && (
                  <span
                    style={{
                      fontSize: 12, flex: '1 1 320px', minWidth: 0,
                      whiteSpace: 'pre-wrap', overflowWrap: 'anywhere',
                      color: v.status === 'fail' ? token.colorError : token.colorTextSecondary,
                    }}
                  >
                    {v.note}
                  </span>
                )}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

function RoundStatusTag({ status }: { status: string }) {
  const intl = useIntl();
  const known = Object.prototype.hasOwnProperty.call(IV_ROUND_STATUS_META, status)
    ? IV_ROUND_STATUS_META[status]
    : null;
  return (
    <Tag color={known ? known.color : 'default'} style={{ fontSize: 12, marginInlineEnd: 0 }}>
      {known ? intl.formatMessage({ id: known.key }) : status}
    </Tag>
  );
}

// VNC 实况（round2 修订：运行轮默认嵌入展开——时间轴节点点开即见 Windows
// 桌面实时操作，另留弹出独立窗口按钮；失败/终止轮=已冻结，日志回放取证）
function VncEntry({
  round, frozen, viewerKind, flavor, noViewer = false,
}: {
  round: IvRound; frozen: boolean;
  viewerKind: IvViewerKind; flavor: string; noViewer?: boolean;
}) {
  const intl = useIntl();
  const { message } = App.useApp();
  const [blocked, setBlocked] = useState(false);
  const endpointLabel = roundEndpoint(round) || '-';
  // 文案按实况类型取键（add-iv-workstation-flavors 2.3）：终端形态不含 VNC
  // 专属措辞；入口卡与内嵌/弹出窗口共用同一标题。
  const liveTitle = intl.formatMessage(
    { id: ivLiveTitleKey(viewerKind, flavor) }, { endpoint: endpointLabel });
  const embeddedHint = intl.formatMessage({ id: ivEmbeddedHintKey(viewerKind, flavor) });
  const openWindow = () => {
    // 活跃轮 → 同源反代 noVNC 实况；终态轮（容器已毁）→ 完整 JSONL 日志回放
    // （design Non-Goals：无 VNC 录像存储，末帧+JSONL 回放承担失败取证）
    const endpoint = roundEndpoint(round);
    if (!endpoint) {
      // 空端点不拼 URL（后端 400 invalid playgroup endpoint，窗口内只见
      // 错误体）：infra 失败轮未创建容器、端点全空即属此态
      message.warning(intl.formatMessage({ id: 'projects.iv.endpointNotReady' }));
      return;
    }
    // 嵌入态感知单源（code-review item 409f5cdc4635，IntegrationVerifyInline
    // 迁移先例）：地址不经 services 层 fetch、withApiBase 前缀化在此自理——
    // dsh 面板桥嵌入形态下根相对路径落在反代前缀外 404（窗口黑屏/错误体）
    const url = frozen ? ivLogsUrl(endpoint) : ivViewerUrl(endpoint);
    const w = window.open(url, 'ivvnc', 'width=960,height=620');
    setBlocked(!w);
  };
  const rawEndpoint = roundEndpoint(round);
  // 自愈重载（code-review item 2ff2609f93f7，对齐 IntegrationVerifyInline 的
  // item 4eb69e2ba1ff 同款机制）：活跃轮容器 create 尾段端点尚未注册 / viewer
  // 上游不可达窗口期，iframe 加载到反代错误文案帧后常驻——弹窗内此前无任何
  // 重挂机制，需手动重开弹窗才恢复。15s 周期 bump tick 触发帧 key 重挂，
  // onLoad 按文档文本含反代失败签名判「未出画」、否则判画面就绪并停表——
  // 正常态不每 15s 整帧重挂、反复断开重连 noVNC 流。签名与 Inline 同源
  // （playgroup_routes.py 已文档化契约）。
  const [tick, setTick] = useState(0);
  const [frameReady, setFrameReady] = useState(false);
  useEffect(() => {
    if (frozen || noViewer || !rawEndpoint || frameReady) return;
    const t = setInterval(() => setTick((v) => v + 1), 15000);
    return () => clearInterval(t);
  }, [frozen, noViewer, rawEndpoint, frameReady]);
  const handleFrameLoad = (e: SyntheticEvent<HTMLIFrameElement>) => {
    const text = e.currentTarget.contentDocument?.documentElement?.textContent ?? '';
    setFrameReady(
      !text.includes('playgroup viewer not registered') &&
        !text.includes('playgroup viewer upstream unavailable'),
    );
  };
  if (!frozen) {
    // 空端点守卫（code-review item 064e3150dfd9，IntegrationVerifyInline
    // 同款形态）：首拉返回前（fallback round 端点置空）或端点尚未映射时
    // 不渲染 iframe——viewer 反代对空端点恒 400 invalid playgroup endpoint，
    // 黑底帧内常驻错误文本直至映射成功；此处回落「启动中」占位
    if (!rawEndpoint) {
      return (
        <div
          data-proto-id="iv-modal-vnc"
          style={{
            border: '1px solid var(--fenix-hairline)', borderRadius: 6,
            padding: '8px 12px', background: 'var(--fenix-ov-bg-soft, rgba(0,0,0,0.02))',
          }}
        >
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.iv.inline.starting' })}
          </Typography.Text>
        </div>
      );
    }
    if (noViewer) {
      // 端点已登记但未提供 viewer（如 SSH 工位未配终端页）：不渲染 iframe，
      // 反代对该端点保持未登记 404 语义（add-iv-workstation-flavors 2.3）
      return (
        <div
          data-proto-id="iv-modal-vnc"
          style={{
            border: '1px solid var(--fenix-hairline)', borderRadius: 6,
            padding: '8px 12px', background: 'var(--fenix-ov-bg-soft, rgba(0,0,0,0.02))',
          }}
        >
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.iv.live.unavailable' })}
          </Typography.Text>
        </div>
      );
    }
    return (
      <div data-proto-id="iv-modal-vnc">
        {/* 嵌入态感知单源地址（ivViewerUrl，code-review item 409f5cdc4635）：
            根相对路径在 dsh 面板桥嵌入形态落在反代前缀外，iframe 黑屏。
            终端帧不依赖远端分辨率，沿既有 16:9 兜底比例（add-iv-workstation-flavors
            2.3）；桌面 / Android 画面按远端分辨率等比推导、纯观察（VncLiveFrame） */}
        {viewerKind === 'terminal' ? (
          <iframe
            key={`${endpointLabel}-${tick}`}
            title={liveTitle}
            src={ivViewerUrl(endpointLabel)}
            onLoad={handleFrameLoad}
            style={{
              display: 'block', width: '100%', aspectRatio: '16 / 9', maxHeight: 480,
              border: 'none', borderRadius: 6, background: '#000',
            }}
          />
        ) : (
        <VncLiveFrame
          src={ivViewerUrl(endpointLabel)}
          title={liveTitle}
          maxHeight={480}
          frameKey={`${endpointLabel}-${tick}`}
          onFrameLoad={handleFrameLoad}
        />
        )}
        <div style={{
          display: 'flex', alignItems: 'center', gap: 10,
          marginTop: 6, flexWrap: 'wrap',
        }}>
          <span style={{
            display: 'inline-block', width: 6, height: 6, borderRadius: 999,
            background: '#ec1313',
          }} />
          <span className="tnum" style={{ fontSize: 12, color: 'inherit' }}>
            {liveTitle}
          </span>
          <span style={{ flex: 1, minWidth: 160, fontSize: 11, color: 'var(--fenix-ov-text-tertiary, #81858c)' }}>
            {embeddedHint}
          </span>
          <Button size="small" onClick={openWindow}>
            {intl.formatMessage({ id: 'projects.iv.vnc.expand' })}
          </Button>
          {blocked && (
            <Typography.Text type="warning" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: 'projects.iv.vnc.popupBlocked' })}
            </Typography.Text>
          )}
        </div>
      </div>
    );
  }
  return (
    <div
      data-proto-id="iv-modal-vnc"
      style={{
        display: 'flex', alignItems: 'center', gap: 10,
        border: '1px solid var(--fenix-hairline)', borderRadius: 6,
        padding: '8px 12px', background: 'var(--fenix-ov-bg-soft, rgba(0,0,0,0.02))',
        flexWrap: 'wrap',
      }}
    >
      {/* 仅 frozen===true 可达（上方 !frozen 分支已提前返回，code-review
          item b5997d4ddee4）：点色/文案直接写冻结臂字面值，无实况分支 */}
      <span style={{
        display: 'inline-block', width: 6, height: 6, borderRadius: 999,
        background: 'var(--fenix-ov-text-tertiary, #81858c)',
      }} />
      <span className="tnum" style={{ fontSize: 12, color: 'inherit' }}>
        {liveTitle}
      </span>
      <span style={{ flex: 1, minWidth: 160, fontSize: 11, color: 'var(--fenix-ov-text-tertiary, #81858c)' }}>
        {intl.formatMessage({ id: 'projects.iv.vnc.frozen' })}
      </span>
      <Button size="small" onClick={openWindow}>
        {frozen
          ? intl.formatMessage({ id: 'projects.iv.vnc.replayBtn' })
          : intl.formatMessage({ id: 'projects.iv.vnc.expand' })}
      </Button>
      {blocked && (
        <Typography.Text type="warning" style={{ fontSize: 12 }}>
          {intl.formatMessage({ id: 'projects.iv.vnc.popupBlocked' })}
        </Typography.Text>
      )}
    </div>
  );
}

/** 弹窗页签：桌面实况（VncEntry）与 agent 过程（运行记录控件）。
 *
 * 具名导出以便 SSR 断言（antd Modal 在无 DOM 的 SSR 下不渲染内容）。两个页签
 * 的内容区同高（flex 列 + minHeight:0）：运行记录控件依赖父容器高度约束，
 * 在页签内限高滚动；切回「桌面实况」VNC 帧不重挂（Tabs 默认保留已挂载页签，
 * noVNC 连接不断、画面不黑）。
 */
export function IvRoundTabs({
  round, frozen, project, runId, harness, viewerKind, flavor, noViewer, activeTab, onTabChange,
}: {
  round: IvRound;
  frozen: boolean;
  project: string;
  runId: string;
  harness?: string;
  /** 工位形态 / 实况类型 / 无 viewer（add-iv-workstation-flavors）：透传给页签内的 VncEntry */
  viewerKind?: IvViewerKind | null;
  flavor?: string;
  noViewer?: boolean;
  activeTab?: string;
  onTabChange?: (key: string) => void;
}) {
  const intl = useIntl();
  const { token } = theme.useToken();
  const bodyStyle: React.CSSProperties = {
    display: 'flex',
    flexDirection: 'column',
    minHeight: 0,
  };
  return (
    <Tabs
      size="small"
      activeKey={activeTab}
      onChange={onTabChange}
      items={[
        {
          key: 'vnc',
          label: intl.formatMessage({ id: 'projects.iv.tabs.vnc' }),
          children: (
            <div style={bodyStyle}>
              <VncEntry
                round={round}
                frozen={frozen}
                viewerKind={viewerKind || viewerKindFromFlavor(flavor)}
                flavor={flavor || 'windows'}
                noViewer={noViewer}
              />
            </div>
          ),
        },
        {
          key: 'record',
          label: intl.formatMessage({ id: 'projects.iv.tabs.record' }),
          children: (
            <div className="claude-msg-portal" style={{ ...bodyStyle, height: 520, overflow: 'auto' }}>
              <HarnessBrandProvider harness={harness}>
                <ClaudeOutputPane key={runId} runId={runId} project={project} />
              </HarnessBrandProvider>
            </div>
          ),
        },
      ]}
    />
  );
}

export default function IntegrationVerifyModal({
  open,
  project,
  spec,
  round,
  flavorOptions,
  defaultFlavor,
  viewerKinds,
  onClose,
}: {
  open: boolean;
  project: string;
  spec: string;
  // 打开时刻的时间轴轮次快照（弹窗内经轮询刷新为最新版本）
  round: (Partial<IvRound> & { round: number }) | null;
  // add-iv-workstation-flavors 2.3：与详情页头部共用同一形态选项/缺省推导；
  // 仅一个可用形态时保持现直接重发行为（不渲染选择器）
  flavorOptions?: string[];
  defaultFlavor?: string;
  // 端点实况类型（summary viewer_kind；null = 已登记但无 viewer）
  viewerKinds?: Record<string, 'vnc' | 'terminal' | null>;
  onClose: () => void;
}) {
  const intl = useIntl();
  const { token } = theme.useToken();
  const { message } = App.useApp();
  const [data, setData] = useState<IvRound | null>(null);
  const [stopping, setStopping] = useState(false);
  const [retriggering, setRetriggering] = useState(false);
  // 重发形态选择（多形态时受控弹层承载 Select；单形态直接重发）
  const [retriggerSelectOpen, setRetriggerSelectOpen] = useState(false);
  const [retriggerFlavor, setRetriggerFlavor] = useState<string>(defaultFlavor || 'windows');
  // 弹窗打开时刷新 summary viewer_kind（detail 的 map 是页面加载时快照）；
  // 后端 TTL 缓存使重复拉取廉价。
  const [freshViewerKinds, setFreshViewerKinds] = useState<Record<string, 'vnc' | 'terminal' | null>>({});
  const hasMultipleFlavors = (flavorOptions?.length || 1) > 1;

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    void getPlaygroupSummary()
      .then((summary) => {
        if (cancelled) return;
        const kinds: Record<string, 'vnc' | 'terminal' | null> = {};
        for (const ep of summary?.endpoints || []) kinds[ep.id] = ep.viewer_kind ?? null;
        setFreshViewerKinds(kinds);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [open]);

  useEffect(() => {
    setRetriggerFlavor(defaultFlavor || 'windows');
  }, [defaultFlavor]);
  // 弹窗页签（桌面实况 / Agent 过程）：缺省桌面实况；跨轮次打开不重置用户选择
  const [ivTab, setIvTab] = useState('vnc');

  const roundNo = round?.round ?? 0;

  // 请求序号守卫（对齐 QualityTab loadSeqRef / RegressionTab / ArchitectureTab
  // seqRef，code-review item 8b3682f17539）：load 打开时与 handleStop 后直调、
  // interval 又每 3s 触发一次，请求耗时超过一个节拍时两轮 load 重叠，较早
  // 发起但较晚返回的响应会把较新的轮次状态/场景判词覆盖回旧值（终态被旧帧
  // 改回 running 后 interval 重新恢复拉取）。入口取号，setData 前复核仍是
  // 最新一次，过期响应丢弃。
  const loadSeqRef = useRef(0);
  // 在飞去重计数（对齐 RegressionTab/ArchitectureTab 计数器口径）：上一轮
  // load 未落定时 interval 跳过本轮 tick，避免在飞请求随 3s 节拍堆积（seq
  // 守卫只拦过期响应写状态，不拦请求堆积本身）。计数而非布尔：打开首拉与
  // handleStop 刷新可与在飞轮询重叠，先落定的旧请求在 finally 提前复位会让
  // 仍在飞的新请求失去去重保护。用 ref 而非 state：不参与渲染，关闭清理
  // 路径无需额外复位（入口 +1 与 finally −1 严格成对，不泄漏）。
  const loadInFlightRef = useRef(0);
  // 当前轮次身份哨（code-review item 0e046bfd0e01，对齐 ArchitectureTab
  // projectRef c344de7395c7 同款）：handleStop 的受理往返期间切换轮次后，
  // 点击时渲染捕获的 load 仍绑定旧 roundNo，其请求落定时 seq 最新，seq 守卫
  // 拦不住，旧轮快照会写进新轮视图（标题已是新轮次）；旧轮快照为终态时终态
  // 停表 effect 还会清掉新轮的轮询定时器，错位无法自愈直至重开弹窗。经 ref
  // 读取最新轮次供 load 写入前复核。
  const currentRoundRef = useRef(roundNo);
  useEffect(() => {
    currentRoundRef.current = roundNo;
  }, [roundNo]);

  const load = useCallback(async () => {
    if (!roundNo) return;
    const seq = ++loadSeqRef.current;
    loadInFlightRef.current += 1;
    try {
      const resp = await getIntegrationVerifyRounds(project, spec);
      if (seq !== loadSeqRef.current) return; // 过期响应丢弃（陈旧覆盖防护）
      // 身份哨复核（见上方 currentRoundRef 注释）：请求在途时已切换轮次则
      // 丢弃旧轮快照，新轮轮询 effect 已自行首拉
      if (roundNo !== currentRoundRef.current) return;
      setData(resp.rounds.find((r) => r.round === roundNo) || null);
    } catch {
      // 轮询失败静默保留上次快照（网络抖动不打断弹窗）
    } finally {
      loadInFlightRef.current -= 1;
    }
  }, [project, spec, roundNo]);

  // 跨轮次切换清态（code-review item 69ed161def70，口径同 ArchitectureTab
  // b015dc9cde42 / CodeFixProgressCard 1d0b747da6b2）：弹窗随 detail.tsx 常驻
  // 挂载（仅 open/round 受控），data 只在 load 响应里写入——先后打开不同轮次
  // 时上一轮终态快照滞留到新轮首拉返回（标题写新轮次却挂旧轮状态 Tag、
  // 误显终止/重新发起按钮），新轮首拉持续失败时（catch 静默保留快照）旧帧
  // 无限期滞留。对 roundNo 专门 effect 清空 data，回落 running 缺省形态
  // 直至新轮数据到达。声明序在轮询 effect 之前：roundNo 变化时清空先于新
  // 轮询首拉执行，不会误清新轮刚取到的快照；同一轮次重开不消态（快照归属
  // 轮次未变，轮询 effect 因 open 变化重启即刷新）。
  useEffect(() => {
    setData(null);
  }, [roundNo]);

  // 轮询定时器句柄（终态停表 effect 据此清表，见下方）
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  // 打开即拉一次；活跃轮 3s 轮询（终态停表，见下方 status effect）；关闭
  // 清表。首载失败（dataRef 仍空）也续拉——否则首请求失败后每 tick 都因
  // status 为 undefined 跳过 load，轮询永久停摆在默认 running 形态无法
  // 自愈（code-review item a261f1594659）。tick 前置在飞去重：上一轮 load
  // 未落定则跳过本轮（loadInFlightRef 计数口径，见上方声明）。
  useEffect(() => {
    if (!open || !roundNo) return;
    void load();
    const timer = setInterval(() => {
      if (loadInFlightRef.current > 0) return;
      const st = dataRef.current?.status;
      if (!dataRef.current || st === 'queued' || st === 'running') void load();
    }, POLL_MS);
    pollTimerRef.current = timer;
    return () => {
      clearInterval(timer);
      pollTimerRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, roundNo, load]);

  // 轮询回调读最新 data（不进依赖避免 interval 反复重建）
  const dataRef = useRef<IvRound | null>(null);
  useEffect(() => {
    dataRef.current = data;
  }, [data]);

  // 终态停表（文件头/节拍注释声明「活跃轮 3s 节拍；终态停表」，code-review
  // item bb60b1f8310a）：此前终态仅 tick 内跳过 load，interval 本身仍每 3s
  // 空转唤醒。观测到终态即清掉定时器；弹窗关闭/轮次切换由轮询 effect 的
  // cleanup 清表，重开时重建。终态不可逆（seq 守卫拦住旧帧回写 running），
  // 本 effect 无需重建定时器。
  useEffect(() => {
    if (!data) return;
    const st = data.status;
    if (st !== 'queued' && st !== 'running' && pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, [data]);

  if (!round) return null;
  const status = data?.status || 'running';
  const isActive = status === 'queued' || status === 'running';
  const isFrozen = status !== 'queued' && status !== 'running';
  const scenarios = data?.scenarios || [];
  const verdicts = data?.verdicts || [];
  const progress = data?.progress || { done: 0, total: scenarios.length || 0 };
  const dur = data?.duration_seconds ?? null;
  const infraFailed = status === 'failed' && data?.failure_kind === 'infra';
  // 轮次形态与实况类型（add-iv-workstation-flavors 2.3）：summary 新快照优先，
  // 其次父页快照；端点未命中（终态轮已销毁）回退轮次 flavor 推导。null =
  // 端点已登记但无 viewer（不提供实况入口）。
  const roundFlavor = data?.flavor || round?.flavor || 'windows';
  const roundEndpointId = roundEndpoint(data || (round as IvRound | null));
  const mergedViewerKinds = { ...(viewerKinds || {}), ...freshViewerKinds };
  const endpointKind = roundEndpointId
    && Object.prototype.hasOwnProperty.call(mergedViewerKinds, roundEndpointId)
    ? mergedViewerKinds[roundEndpointId]
    : undefined;
  const viewerKind = resolveViewerKind(endpointKind, roundFlavor);
  const viewerKnownNoPage = endpointKind === null;

  const handleStop = async () => {
    setStopping(true);
    try {
      await stopIntegrationVerifyRound(project, spec, roundNo);
      void load();
    } catch (e) {
      // 受理失败（409 单槽冲突/网络）当场提示（RunCancelModal/QualityTab
      // message.error 同口径）；原注释所指「调用侧兜底」并不存在，静默会让
      // 用户无从得知终止未受理（code-review item ff1bc3c6fe3f）
      message.error(
        intl.formatMessage(
          { id: 'projects.iv.footer.stopFailed' },
          { msg: e instanceof Error ? e.message : String(e) },
        ),
      );
    } finally {
      setStopping(false);
    }
  };

  const handleRetrigger = async (flavor?: string) => {
    setRetriggering(true);
    try {
      const resp = await triggerIntegrationVerify(project, spec, flavor);
      if (resp.ok) {
        onClose();
      } else if (resp.flavor_unavailable) {
        // 200 + ok:false 的契约内受理拒绝：提示形态未就绪，不发起轮次
        message.warning(intl.formatMessage(
          { id: 'projects.detail.iv.flavorUnavailable' },
          { flavor: resp.flavor || flavor || retriggerFlavor },
        ));
      } else if (resp.installed === false) {
        // 200 + ok:false（工位未安装等）是契约内的受理拒绝而非异常：
        // 按 reason 提示，对齐 detail.tsx handleIvTrigger 分支口径——
        // 静默会让按钮转圈结束回到原样，用户无法区分已受理与被拒
        //（code-review item df02cf84cdee）
        message.warning(resp.reason || intl.formatMessage({ id: 'projects.detail.iv.notInstalled' }));
      } else {
        message.warning(resp.reason || intl.formatMessage({ id: 'projects.detail.iv.triggerFailed' }, { msg: 'unknown' }));
      }
    } catch {
      // 非受理（403/409）静默保留弹窗；头部按钮通道有完整提示语境
    } finally {
      setRetriggering(false);
    }
  };

  const openFullLogs = () => {
    const endpoint = roundEndpoint(data);
    if (!endpoint) {
      // endpoint 与 expected_endpoint 均空（含首拉返回前）时不打开 URL；
      // 仅落 expected_endpoint 时按 roundEndpoint 回退口径照常打开
      // （后端 400 invalid playgroup endpoint，窗口内只见错误体；code-review
      // item 97d470cce215，VncEntry openWindow 同款守卫）
      message.warning(intl.formatMessage({ id: 'projects.iv.endpointNotReady' }));
      return;
    }
    const w = window.open(
      ivLogsUrl(endpoint),
      'ivlogs', 'width=960,height=620',
    );
    if (!w) {
      // 拦截时降级提示（VncEntry blocked 同款文案语义；原空分支无任何反馈，
      // code-review item cb51c63250ce）
      message.warning(intl.formatMessage({ id: 'projects.iv.vnc.popupBlocked' }));
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      width={1120}
      title={
        <span style={{ fontSize: 16, fontWeight: 600 }}>
          {intl.formatMessage({ id: 'projects.iv.modal.title' }, { spec, round: roundNo })}
          {' '}
          <RoundStatusTag status={status} />
        </span>
      }
      footer={
        <Space size={8} style={{ display: 'flex', justifyContent: 'flex-end' }}>
          {isActive && (
            <Popconfirm
              title={intl.formatMessage({ id: 'projects.iv.footer.stopConfirmTitle' })}
              description={intl.formatMessage({ id: 'projects.iv.footer.stopConfirm' })}
              okText={intl.formatMessage({ id: 'projects.iv.footer.stopOk' })}
              cancelText={intl.formatMessage({ id: 'common.cancel' })}
              onConfirm={handleStop}
            >
              <Button danger size="small" loading={stopping}>
                {intl.formatMessage({ id: 'projects.iv.footer.stop' })}
              </Button>
            </Popconfirm>
          )}
          {isFrozen && (
            <Button
              type="primary"
              size="small"
              loading={retriggering}
              onClick={() => {
                // 多形态：受控弹层选形态（复用 ivFlavor 选项/缺省推导）；
                // 单形态：保持现直接重发行为与请求形态（不传 flavor）。
                if (hasMultipleFlavors) {
                  setRetriggerFlavor(defaultFlavor || 'windows');
                  setRetriggerSelectOpen(true);
                } else {
                  void handleRetrigger();
                }
              }}
            >
              {intl.formatMessage({ id: 'projects.iv.footer.retrigger' })}
            </Button>
          )}
          <Modal
            open={retriggerSelectOpen}
            title={intl.formatMessage({ id: 'projects.detail.iv.triggerTitle' })}
            okText={intl.formatMessage({ id: 'projects.detail.iv.triggerOkText' })}
            cancelText={intl.formatMessage({ id: 'common.cancel' })}
            confirmLoading={retriggering}
            onOk={() => {
              setRetriggerSelectOpen(false);
              void handleRetrigger(retriggerFlavor);
            }}
            onCancel={() => setRetriggerSelectOpen(false)}
          >
            <div style={{ fontSize: 12, color: 'var(--fenix-ov-text-secondary, #5f6368)', marginBottom: 12 }}>
              {intl.formatMessage({ id: 'projects.detail.iv.triggerDesc' })}
            </div>
            <div style={{ fontSize: 13, marginBottom: 6 }}>
              {intl.formatMessage({ id: 'projects.detail.iv.flavorLabel' })}
            </div>
            <Select
              value={retriggerFlavor}
              onChange={(v) => setRetriggerFlavor(v)}
              style={{ width: '100%' }}
              options={(flavorOptions || ['windows']).map((flavor) => ({
                value: flavor,
                label: intl.formatMessage({ id: ivFlavorLabelKey(flavor) }),
              }))}
            />
          </Modal>
          <Button size="small" type="text" onClick={openFullLogs}>
            {intl.formatMessage({ id: 'projects.iv.footer.viewLogs' })}
          </Button>
          <Button size="small" onClick={onClose}>
            {intl.formatMessage({ id: 'common.close' })}
          </Button>
        </Space>
      }
    >
      <div data-proto-id="iv-modal">
        {/* meta 条（iv-modal-meta） */}
        <div
          data-proto-id="iv-modal-meta"
          style={{
            fontSize: 12, color: token.colorTextTertiary,
            background: token.colorBgLayout, border: `1px solid ${token.colorBorderSecondary}`,
            borderRadius: 6, padding: '8px 12px', marginBottom: 14,
            display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center',
          }}
        >
          <span>{intl.formatMessage({ id: 'projects.iv.meta.trigger' })}：{data?.trigger || '-'}</span>
          <span className="tnum">{intl.formatMessage({ id: 'projects.iv.meta.container' })}：{data?.endpoint || data?.expected_endpoint || '-'}</span>
          {data?.endpoint_mapped && (
            <Tag style={{ fontSize: 11, marginInlineEnd: 0 }}>
              {intl.formatMessage({ id: 'projects.iv.meta.endpointMapped' })}
            </Tag>
          )}
          <span>{intl.formatMessage({ id: 'projects.iv.meta.lane' })}</span>
          {data?.scenario_source && (
            <span>{intl.formatMessage({ id: 'projects.iv.meta.scenarioSource' })}：{data.scenario_source}</span>
          )}
          {!!dur && dur > 0 && (
            <span className="tnum">{intl.formatMessage({ id: 'projects.iv.elapsed' }, { dur: fmtDuration(dur) })}</span>
          )}
          {status === 'stopped' && data?.operator && (
            <Typography.Text type="warning" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: 'projects.iv.stoppedBy' }, { operator: data.operator })}
            </Typography.Text>
          )}
        </div>
        {infraFailed && (
          <Typography.Text type="warning" style={{ fontSize: 12, display: 'block', marginBottom: 10 }}>
            {intl.formatMessage({ id: 'projects.iv.infraFailed' })}
          </Typography.Text>
        )}
        {!!data?.reason && !infraFailed && (
          <Typography.Text type={status === 'failed' ? 'danger' : 'secondary'} style={{ fontSize: 12, display: 'block', marginBottom: 10 }}>
            {data.reason}
          </Typography.Text>
        )}
        {/* 页签：桌面实况（VNC 入口卡；失败/终止轮冻结语义）｜Agent 过程（运行记录控件）。
            工位形态 / 实况类型 / 无 viewer 透传给页签内的 VncEntry */}
        <IvRoundTabs
          round={data || { ...round, endpoint: '', spec, trigger: '', status } as IvRound}
          frozen={isFrozen}
          project={project}
          runId={data?.run_id || round.run_id || `iv-${spec}-${roundNo}`}
          harness={data?.run_harness || round.run_harness}
          viewerKind={viewerKind}
          flavor={roundFlavor}
          noViewer={viewerKnownNoPage}
          activeTab={ivTab}
          onTabChange={setIvTab}
        />
        {/* 运行中轮场景进度条（原型 iv-modal 进度段） */}
        {isActive && (progress.total || 0) > 0 && (
          <div style={{ margin: '10px 2px 12px' }}>
            <div style={{ fontSize: 12, color: token.colorTextTertiary, marginBottom: 4 }} className="tnum">
              {intl.formatMessage({ id: 'projects.iv.progress' }, { done: progress.done, total: progress.total })}
            </div>
            <Progress
              percent={Math.round(((progress.done || 0) / progress.total) * 100)}
              size="small"
              showInfo={false}
              strokeColor={token.colorPrimary}
              trailColor={token.colorBorderSecondary}
            />
          </div>
        )}
        {/* 场景清单（iv-modal-scenarios）：占满弹窗宽度，文字自动换行 */}
        <IvScenarioList
          scenarios={scenarios}
          verdicts={verdicts}
          isActive={isActive}
          progress={progress}
        />
      </div>
    </Modal>
  );
}
