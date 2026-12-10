// ArchitectureTab.tsx — 项目页「架构蓝图」分面（add-project-architecture-tab 2.2）
//
// 承载 floorplan 按需生成的项目架构图视图：
// - active 门控：仅在选中本分面时拉取 GET /api/architecture/status，未选中零
//   请求（对齐 QualityTab/RegressionTab 按需加载语义）；系统不在任何时机自动
//   触发生成（spec「不自动生成」，纯手动按钮）。
// - 首载占位：首个状态响应返回前 status 为 null 时渲染 Spin 而非 none 引导态
//   （避免 ready 项目在窗口内被误触重生成覆盖旧图）；
// - 四态渲染（后端状态机 none/generating/ready/failed）：
//   1) none：空态文案（引导到标题栏右上角「刷新架构图」按钮）；
//   2) generating：生成中提示 + 3s 轮询状态；
//   3) ready：全幅 <iframe sandbox="allow-scripts">（不带 allow-same-origin，
//      产物脚本与主站 cookie/DOM 隔离，design D6）。iframe 直接渲染导出的
//      自包含单文件 HTML（floorplan --export 产物，见 architectureDiagramUrl
//      注释）。
//   4) failed：错误信息展示。
//   「刷新架构图」按钮统一上移标题栏右上角（2026-11-25 用户指令）：本组件经
//   forwardRef + useImperativeHandle 暴露 refresh()，经 onControlChange 上报
//   generating/triggering 供父级渲染按钮态；none/generating/failed 态内不再
//   各自渲染按钮。
// - ready 全幅定高（2026-11-25 用户指令「不留左右上下边距，最大面积显示」）：
//   高度 = 视口 − 页面 chrome 至 Tabs 导航行底（FRAME_OFFSET_* 全幅档，实测
//   推导见常数注释），容器负 margin 抵消 Tabs 导航 margin-bottom 16 与页面
//   内容区左右 padding，架构图铺满内容区直至视口底缘。
import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Alert, App, Button, Card, Space, Spin, Typography } from 'antd';
import { useIntl } from '@umijs/max';
import {
  ApiError,
  architectureDiagramUrl,
  getArchitectureStatus,
  refreshArchitecture,
} from '@/services/dashboard';
import type { ArchitectureStatus } from '@/services/dashboard';
import { useIsMobile } from '@/hooks/useIsMobile';
import { isEmbedMode } from '@/utils/embedMount';
// 分面顶层卡体桌面 8px 档单源（2026-11-12 用户指令：对齐「功能开发」分面，
// 参照 2026-11-11 QualityTab 先例；移动端保持缺省 24px 见助手注释）
import { facetCardStyles } from './facetCardStyles';

interface ArchitectureTabProps {
  project: string;
  active: boolean;
  /** 状态快照上行（标题栏按钮态）：generating/triggering 变化时回调一次 */
  onControlChange?: (ctl: { generating: boolean; triggering: boolean }) => void;
}

/** forwardRef 句柄：标题栏「刷新架构图」按钮经 ref 触发本组件的受理流程 */
export interface ArchitectureTabHandle {
  refresh: () => void;
}

// ── 模块级命名常量（对齐 RegressionTab 5130098995b7 范式）────────────
const POLL_INTERVAL_MS = 3000;
// ready 全幅态高度 = 视口 − 页面 chrome 至 Tabs 导航行底（2026-11-25 实测
// 推导，取代旧 FRAME_OFFSET_DESKTOP/MOBILE 定高档）：
// - standalone：顶栏 56 + Tabs 导航 46 = 102（桌面与移动同值——390px 实测
//   标题行并入顶栏行渲染，导航行底同为 102；容器 margin-top:-16 抵消导航
//   缺省 margin-bottom 16，顶缘贴导航行底）；
// - embed 档（dsh 面板桥，desktop/mobile 同值）：行壳位 60 + Tabs 导航 46 = 106。
// 底缘直落视口底（children-container padding-block-end 已归零，pageChrome
// 旧档内含的底部 32 slack 不再保留）。超短视口由 minHeight 保底。
const FRAME_OFFSET_FULLBLEED = isEmbedMode() ? 106 : 102;
// 横向负 margin 抵消 children-container padding-inline（theme.ts
// dshLayoutToken.paddingInlinePageContainerContent=15；global.less <768
// 全站 12px 档）——架构图左右铺满视口（embed 档行壳位布局同 padding 体系）。
const FULLBLEED_MARGIN_INLINE_DESKTOP = -15;
const FULLBLEED_MARGIN_INLINE_MOBILE = -12;
// 抵消 Tabs 导航缺省 margin-bottom 16（2026-11-25 实测 .ant-tabs-nav
// margin: 0 0 16px，桌面/移动/embed 三档同值）
const FULLBLEED_MARGIN_TOP = -16;
const FRAME_MIN_HEIGHT = 320;

const ArchitectureTab = forwardRef<ArchitectureTabHandle, ArchitectureTabProps>(
  function ArchitectureTab({ project, active, onControlChange }: ArchitectureTabProps, ref) {
  const intl = useIntl();
  const { message } = App.useApp();
  const isMobile = useIsMobile();
  const [status, setStatus] = useState<ArchitectureStatus | null>(null);
  // 状态请求在途标志（code-review item b61807ad6400）：loadStatus 入口置位、
  // 全部在飞落定后复位（见 finally）；status 仍为 null 时渲染 Spin 占位而非
  // none 引导态。用 state 而非 loadInFlightRef：ref 不触发重渲染。
  const [statusLoading, setStatusLoading] = useState(false);
  const [triggering, setTriggering] = useState(false);
  // 在途态 ref 镜像（code-review item 8b6724c9a25f，范式同 RegressionTab
  // 3c9de7427788 的 markTriggering）：state 置位到下一次渲染前不生效，
  // 同一事件循环内双击「刷新架构图」时第二个 handleRefresh 读到的
  // triggering 仍是旧 false，两份 POST refreshArchitecture 并发下发——
  // 重入守卫改读同步写入的 ref；置位与 finally 复位都经下方 markTriggering
  // 同步写双份，避免在途态卡死。渲染口径（loading/onControlChange）仍读 state。
  const triggeringRef = useRef(false);
  const markTriggering = (v: boolean) => {
    triggeringRef.current = v;
    setTriggering(v);
  };
  // 最近一次状态读取失败的可见错误态（code-review item 55aea63bbe02）：轮询
  // 止损只停定时器的话，本地 status 停在最后一次成功快照，generating 态会
  // 一直渲染「生成中」且按钮置灰，toast 消失后无任何错误展示与恢复入口。
  // 这里把失败暴露为常驻错误条 + 重试读取按钮；仅记录「进度读取失败」，
  // 不改写 status，与后端 failed 态（生成失败）语义不混淆。下一次成功读取
  // 或切换项目即清除，不恢复自动重试。
  const [readError, setReadError] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  // 请求序号守卫（对齐 QualityTab/RegressionTab）：轮询与手动刷新并发时
  // 较慢的早期响应不得覆盖较新数据。
  const seqRef = useRef(0);
  // 在飞去重计数（code-review item 7756f9675f6a）：generating 轮询的 3s
  // interval 每 tick 原本无条件发起请求，统一请求超时 30s 下后端挂起时在飞
  // 请求最多堆积约 10 个（seq 守卫只拦过期响应写状态，不拦请求堆积本身）。
  // loadStatus 入口 +1、finally −1，interval tick 见计数非零则跳过本轮，等
  // 在飞请求全部落定后再发下一轮。用计数而非布尔标志（item e0ed13fb88cb）：
  // 手动「重试读取」与在飞轮询重叠时两个请求共用一个布尔，先落定的旧请求
  // 会在 finally 提前复位、使仍在飞的新请求失去去重保护。用 ref 而非 state：
  // 不参与渲染，卸载/切离清理路径无需额外复位（在飞响应本就被 seq/active
  // 守卫丢弃，入口 +1 与 finally −1 严格成对，不泄漏）。
  const loadInFlightRef = useRef(0);
  // active 快照（模式同 loadStatusRef）：await 返回后闭包里的 active 可能
  // 已过期（请求在途时切离分面），离面复核以 ref 中的最新值为准。
  const activeRef = useRef(active);
  useEffect(() => {
    activeRef.current = active;
  }, [active]);

  // 四态判定（提升到 hook 区，供 onControlChange 上行 effect 与渲染分支共用）
  const state = status?.state ?? 'none';
  const generating = state === 'generating';

  const loadStatus = useCallback(async () => {
    if (!active || !project) return;
    const seq = ++seqRef.current;
    loadInFlightRef.current += 1;
    setStatusLoading(true);
    try {
      const data = await getArchitectureStatus(project);
      // seq 之外再复核最新 active：请求在途时切离分面则直接放弃，否则
      // generating 态会在此处新起 3s 轮询定时器，且之后每次 tick 因闭包
      // active=false 入口 early-return，定时器离面后永久空转（违背
      // 「离开分面停止轮询」语义）。
      if (seq !== seqRef.current || !activeRef.current) return;
      setStatus(data);
      setReadError(null);
      // generating → 3s 轮询；其余态停轮询
      if (data.state === 'generating') {
        if (pollTimerRef.current === null) {
          pollTimerRef.current = window.setInterval(() => {
            // 在飞去重（7756f9675f6a）：仍有请求未落定则跳过本轮 tick，
            // 避免后端挂起时在飞请求随 interval 堆积
            if (loadInFlightRef.current > 0) return;
            void loadStatusRef.current();
          }, POLL_INTERVAL_MS);
        }
      } else if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    } catch (e) {
      // 失败分支与成功分支同口径复核最新 active：切离分面后无新请求自增
      // seq，仅靠 seq 复核拦不住在飞失败响应——离面后不再弹 toast/写
      // readError（用户已看不见本分面的错误条）。
      if (seq !== seqRef.current || !activeRef.current) return;
      // 轮询失败止损（对齐 RegressionTab e419d82ceb2b）：持久后端错误时
      // 不再每 3s 重复打请求并重复弹同一 toast
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      // 止损之外同步落地可见错误条（55aea63bbe02）：自动刷新已停，但生成
      // 不因此中断，需给用户持续的错误展示与手动重试读取入口
      const errMsg = e instanceof Error ? e.message : String(e);
      setReadError(errMsg);
      message.error(intl.formatMessage({ id: 'projects.architecture.loadFailed' }, { msg: errMsg }));
    } finally {
      // 成功/失败两条路径都递减在飞计数（7756f9675f6a / e0ed13fb88cb）：计
      // 数归零即全部在飞请求落定，与响应落定顺序无关（先落定的旧请求不再
      // 提前放行仍在飞的新请求）。失败路径止损会停定时器，递减仅影响后续
      // 手动重试读取；成功路径归零后下一 tick 恢复放行。
      loadInFlightRef.current -= 1;
      // 占位复位（b61807ad6400）沿用同一计数口径：归零才复位，先落定的旧
      // 请求不提前解除仍在飞新请求的首载占位
      if (loadInFlightRef.current === 0) setStatusLoading(false);
    }
  }, [active, project, message, intl]);

  // 最新 loadStatus 经 ref 供长生命周期 interval 调用（RegressionTab
  // 828b713abd5b 同款）：轮询目标始终跟随当前 active/project，避免项目
  // 切换后旧 interval 继续轮询上个项目。
  const loadStatusRef = useRef(loadStatus);
  useEffect(() => {
    loadStatusRef.current = loadStatus;
  }, [loadStatus]);

  // 当前 project 身份哨（code-review item c344de7395c7，对齐 RegressionTab
  // f538e7f059ec 同款）：handleRefresh 的受理往返期间切换项目后，点击时渲染
  // 捕获的 loadStatus 仍绑定旧 project，其请求发出时 seq 最新、activeRef 为
  // 真，seq 与 active 双守卫均拦不住，旧项目快照会写进当前视图。经 ref 读取
  // 最新身份供受理落定后复核。
  const projectRef = useRef(project);
  useEffect(() => {
    projectRef.current = project;
  }, [project]);

  // 跨项目切换清态（code-review item b015dc9cde42，口径同 RegressionTab
  // 0efd50f9753f / CodeFixProgressCard 1d0b747da6b2）：本组件随 Tab 常驻挂载，
  // project 变化只重启 active 门控的加载 effect、不卸载组件，组件级 status 会
  // 保留上一项目最后一次快照——新项目首个响应返回前仍渲染旧项目状态，而此刻
  // 「刷新架构图」按钮实际作用于新项目，所见与所指不一致；新项目请求失败时
  // 旧状态会持续滞留。对 project 专门 effect 清空 status，回落 none 引导态
  // 直至新项目数据到达。声明序在加载 effect 之前：project 变化时清空先于
  // 新请求响应执行，不会误清新项目刚取到的数据。
  useEffect(() => {
    setStatus(null);
    setReadError(null);
  }, [project]);

  // active 门控：进入分面加载，离开分面停止轮询（未选中零请求）
  useEffect(() => {
    if (!active || !project) return;
    void loadStatus();
  }, [active, project, loadStatus]);

  // 切离分面清理轮询
  useEffect(() => {
    if (!active && pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, [active]);

  // 卸载清理轮询
  useEffect(() => {
    return () => {
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, []);

  // ── 手动触发（spec：仅手动按钮触发，不自动生成）────────────────
  const handleRefresh = async () => {
    // 重入守卫读 ref 镜像而非 state（8b6724c9a25f，口径同 RegressionTab
    // handleTrigger）：state 到下一次渲染前不生效，同帧双击（中央按钮或
    // 标题栏按钮经 handleRefreshRef 触发）两调用都会通过守卫
    if (triggeringRef.current) return;
    markTriggering(true);
    try {
      await refreshArchitecture(project);
      // 受理副作用前核对项目身份（对齐 RegressionTab handleTrigger 的
      // f538e7f059ec 守卫口径）：POST 往返期间切换项目后，受理提示与状态
      // 刷新会落在切换后项目的视图上——身份已变化即直接返回（新项目的
      // active 门控 effect 已自行发起读取；finally 仍复位 triggering）
      if (projectRef.current !== project) return;
      message.success(intl.formatMessage({ id: 'projects.architecture.acceptedGenerating' }));
      // 立即拉取 generating 态 → 3s 轮询接管。经 ref 调最新闭包（同
      // RegressionTab handleTrigger 口径）：受理往返期间渲染期捕获的
      // loadStatus 仍绑定旧 project，刷新目标始终跟随当前 active/project
      void loadStatusRef.current();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // 单飞拒绝（稳定 HTTP 语义，不做中文消息子串匹配）：提示并拉取
        // 最新状态，由 generating 态轮询接管进度；身份核对口径同成功分支
        if (projectRef.current !== project) return;
        message.warning(intl.formatMessage({ id: 'projects.architecture.generatingBusy' }));
        void loadStatusRef.current();
      } else {
        // 通用错误分支补同款身份核对（code-review item a8cbb1d950a0，口径
        // 对齐上方成功/409 分支）：POST 往返期间切换项目后，旧项目的失败
        // 提示不落在切换后项目上下文；finally 仍复位 triggering
        if (projectRef.current !== project) return;
        const errMsg = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'projects.architecture.triggerFailed' }, { msg: errMsg }));
      }
    } finally {
      markTriggering(false);
    }
  };

  // 最新 handleRefresh 经 ref 供 useImperativeHandle 稳定句柄调用（模式同
  // loadStatusRef）：标题栏按钮触发时始终走当前 project/triggering 闭包。
  const handleRefreshRef = useRef(handleRefresh);
  useEffect(() => {
    handleRefreshRef.current = handleRefresh;
  });

  // 标题栏句柄（2026-11-25 用户指令「刷新按钮放标题栏右上角」）：父级经
  // ref 触发本组件受理流程，无需感知内部状态机。
  useImperativeHandle(
    ref,
    () => ({
      refresh: () => {
        void handleRefreshRef.current();
      },
    }),
    [],
  );

  // 状态快照上行（标题栏按钮 loading/disabled 态）：签名去重后才回调——
  // 父级 onControlChange 若为内联箭头，无去重会形成 setState→重渲染→新箭头
  // →effect 重跑→再 setState 的环；同签名短路后仅在真实状态迁移时上行。
  const lastCtlSigRef = useRef('');
  useEffect(() => {
    const sig = `${generating}|${triggering}`;
    if (sig === lastCtlSigRef.current) return;
    lastCtlSigRef.current = sig;
    onControlChange?.({ generating, triggering });
  }, [generating, triggering, onControlChange]);

  if (!active) return null;

  // ── 首载在途占位（code-review item b61807ad6400）────────────────
  // status 为 null 且状态请求在途时渲染 Spin，不出 none 引导态：否则进入分面
  // 首个 getArchitectureStatus 响应返回前（网络慢时秒级）ready 项目会短暂呈现
  // 「尚未生成架构图」，窗口内误触直接触发 refreshArchitecture 重生成并覆盖
  // 旧图（后端 409 单飞只保护 generating 中，不保护 ready 覆盖）。请求失败时
  // statusLoading 已复位，回落 none 引导态 + readErrorBanner 呈现错误与重试
  // 入口。
  if (status === null && statusLoading) {
    return (
      <Card variant="borderless" styles={facetCardStyles(isMobile)}>
        <div style={{ textAlign: 'center', padding: 32 }}>
          <Spin />
        </div>
      </Card>
    );
  }

  // ── 读取失败错误条（code-review item 55aea63bbe02）──────────────
  // 四态之上叠加展示：仅标注「进度读取失败」，不改写四态语义（尤其不复用
  // failed 态，避免与真实生成失败混淆）；「重试读取」只重新拉状态，不触
  // 发新的生成。
  const readErrorBanner = readError ? (
    <Alert
      type="error"
      showIcon
      message={intl.formatMessage({ id: 'projects.architecture.readFailedTitle' })}
      description={intl.formatMessage({ id: 'projects.architecture.readFailedDesc' }, { err: readError })}
      action={
        <Button size="small" onClick={() => void loadStatus()}>
          {intl.formatMessage({ id: 'projects.architecture.retryRead' })}
        </Button>
      }
    />
  ) : null;

  // ── 四态渲染 ────────────────────────────────────────────────────
  // none/failed 态居中快操（2026-11-25 用户指令「按钮显示在内容区域中央，
  // 以便用户快速操作」）：容器沿用 ready 全幅几何（负 margin 抵页面留白 +
  // 视口定高，见 FRAME_OFFSET_* 注释），按钮与说明文案垂直水平居中；标题栏
  // 按钮同态在场，两处入口行为一致（同走 handleRefresh，triggering/loading
  // 与 disabled 同步）。generating 态不设中央按钮（生成中不可重复触发）。
  const fullBleedStyle: CSSProperties = {
    display: 'flex',
    flexDirection: 'column',
    height: isMobile
      ? `calc(100dvh - ${FRAME_OFFSET_FULLBLEED}px)`
      : `calc(100vh - ${FRAME_OFFSET_FULLBLEED}px)`,
    minHeight: FRAME_MIN_HEIGHT,
    margin: `${FULLBLEED_MARGIN_TOP}px ${isMobile ? FULLBLEED_MARGIN_INLINE_MOBILE : FULLBLEED_MARGIN_INLINE_DESKTOP}px 0`,
  };
  // 居中快操按钮：loading/disabled 与标题栏按钮同源（triggering/generating）
  const centerRefreshButton = (
    <Button
      type="primary"
      size="large"
      loading={triggering}
      disabled={generating}
      onClick={() => void handleRefresh()}
    >
      {intl.formatMessage({ id: 'projects.architecture.refresh' })}
    </Button>
  );
  const centeredBody = (children: ReactNode) => (
    <div
      style={{
        flex: 1,
        minHeight: 0,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 16,
        padding: 24,
        textAlign: 'center',
      }}
    >
      {children}
    </div>
  );

  if (state === 'none') {
    return (
      <div style={fullBleedStyle}>
        {readErrorBanner}
        {centeredBody(
          <>
            <Typography.Text strong style={{ fontSize: 16 }}>
              {intl.formatMessage({ id: 'projects.architecture.noneTitle' })}
            </Typography.Text>
            {centerRefreshButton}
            <Typography.Text type="secondary" style={{ maxWidth: 560 }}>
              {intl.formatMessage({ id: 'projects.architecture.noneDesc' })}
            </Typography.Text>
          </>,
        )}
      </div>
    );
  }

  if (state === 'generating') {
    return (
      <Card variant="borderless" styles={facetCardStyles(isMobile)}>
        <Space direction="vertical" style={{ width: '100%' }} size={16}>
          {readErrorBanner}
          <Space>
            <Spin size="small" />
            <Typography.Text strong>{intl.formatMessage({ id: 'projects.architecture.generatingTitle' })}</Typography.Text>
          </Space>
          <Typography.Text type="secondary">
            {intl.formatMessage({ id: 'projects.architecture.generatingDesc' })}
          </Typography.Text>
        </Space>
      </Card>
    );
  }

  if (state === 'failed') {
    return (
      <div style={fullBleedStyle}>
        {readErrorBanner}
        {centeredBody(
          <>
            <Typography.Text strong style={{ fontSize: 16 }}>
              {intl.formatMessage({ id: 'projects.architecture.failedTitle' })}
            </Typography.Text>
            <Typography.Text type="secondary" style={{ maxWidth: 560 }}>
              {status?.error || intl.formatMessage({ id: 'projects.architecture.failedFallback' })}
            </Typography.Text>
            {centerRefreshButton}
          </>,
        )}
      </div>
    );
  }

  // ready：全幅 iframe 沙箱渲染（2026-11-25 用户指令「不留左右上下边距，
  // 最大面积显示」）——容器负 margin 抵消 Tabs 导航下边距与页面内容区左右
  // padding（全幅档高度常数推导见 FRAME_OFFSET_* 注释），iframe 铺满直至
  // 视口底缘。key 取 generated_at：再生成完成后新时间戳强制 iframe 重新
  // 加载新产物。readErrorBanner 在流内压缩 iframe 高度（罕见态，不溢出）。
  if (state === 'ready') {
    return (
      <div style={fullBleedStyle}>
        {readErrorBanner}
        <iframe
          key={status?.generated_at ?? 'ready'}
          src={architectureDiagramUrl(project)}
          sandbox="allow-scripts"
          title={intl.formatMessage({ id: 'projects.architecture.iframeTitle' })}
          style={{ width: '100%', flex: 1, minHeight: 0, border: 0 }}
        />
      </div>
    );
  }

  // 未知 state（code-review item e62750771b7a）：只有显式匹配 ready 才渲染
  // iframe，契约漂移引入的未知取值不再静默落入 ready 渲染陈旧产物图且不进
  // 轮询。此处按 ArchitectureStatus.state 四态封闭声明本不可达，仅作运行时
  // 兜底：以 readErrorBanner 同形态占位（Alert + 重试读取）把漂移暴露出来。
  return (
    <Card variant="borderless" styles={facetCardStyles(isMobile)}>
      <Alert
        type="warning"
        showIcon
        message={intl.formatMessage({ id: 'projects.architecture.unknownStateTitle' })}
        description={intl.formatMessage(
          { id: 'projects.architecture.unknownStateDesc' },
          { state: String(status?.state) },
        )}
        action={
          <Button size="small" onClick={() => void loadStatus()}>
            {intl.formatMessage({ id: 'projects.architecture.retryRead' })}
          </Button>
        }
      />
    </Card>
  );
});

export default ArchitectureTab;
