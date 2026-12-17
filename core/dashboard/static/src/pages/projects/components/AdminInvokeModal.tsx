import { Alert, App, AutoComplete, Button, Modal, Spin, theme, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useIntl } from '@umijs/max';
import { ApiError, getAdminActivities, invokeSpecAdmin } from '@/services/dashboard';
import { ClaudeOutputPane } from '@/components/claude-msg';
import { TERMINAL_RUN_STATUSES } from '@/components/claude-msg/ClaudeOutputPane';
import { MaximizeTitle, useMaximizeModal } from '@/components/useMaximizeModal';

const { Text } = Typography;

interface AdminInvokeModalProps {
  project: string;
  spec: string;
  open: boolean;
  onClose: () => void;
}

const POLL_INTERVAL_MS = 3000;
// 定位阶段最大轮询时长：invoke 受理后 daemon 异步落 run，正常数秒内即可定位到；
// 超时仍未定位（daemon 崩溃/请求丢失）则停止轮询，等待层改报超时并恢复输入可用，
// 避免弹窗打开期间无限空转（code-review item 1d0089ad568d）
const LOCATE_TIMEOUT_MS = 60000;
// 定位成功后的停滞兜底：run 落盘后、写终态前 daemon 崩溃/重启会让该 run 恒为
// 非终态，ClaudeOutputPane 永不上报终态，「处置进行中」会在弹窗打开期间永久
// 禁用输入与发起按钮。定位成功后持续该时长既无新事件也未到终态，视为处置可能
// 已中断：解除进行中并提示可重新发起（量级须覆盖长工具执行期间的输出静默，
// 取 5 分钟，远大于正常流式事件间隔，code-review item c808030f8929）
const RUN_STALL_TIMEOUT_MS = 300000;
// 事件数达到 8 才揭示输出区：LLM prefill 阶段无可见输出，过早切换会先呈现
// 一段空白面板，保持等待动画直到确有内容可看。重连已有输出的 run 时尾部
// 事件立即计入 eventCount，几乎立即揭示。
const REVEAL_EVENT_THRESHOLD = 8;

export default function AdminInvokeModal({ project, spec, open, onClose }: AdminInvokeModalProps) {
  const intl = useIntl();
  const { message } = App.useApp();
  // 输出容器边框/底色随主题 token（code-review item 0fbfce7b5de0，同
  // detail.tsx FilteredFailuresBlock 8c78ce04ebcc / SpecTimeline b64f38deac7d
  // 口径）；useToken 只能在组件内调用
  const { token } = theme.useToken();
  const [prompt, setPrompt] = useState('');
  const [sending, setSending] = useState(false);
  const [invoked, setInvoked] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const [eventCount, setEventCount] = useState(0);
  // Administrator 串行处理：发起时若上一次处置尚未完成，本次请求排队等候拾取
  const [queued, setQueued] = useState(false);
  // 本次处置是否已到终态（终态词表见 handleRunStatus）：终态后按钮与输入框恢复可用
  const [runDone, setRunDone] = useState(false);
  // runDone 的同步镜像：handleRunStatus 据此识别 false→true 迁移。ClaudeOutputPane
  // 会对同一终态反复上报（初载 loadTail、SSE 重连后的 hello 重同步、逐条终态事件），
  // run 结束后输入框已恢复可用，重复上报不得把用户正在输入的下一条提示词无声清空
  // （code-review item b165d0c1b6da）；ref 随下方各 setRunDone(false) 复位点同步复位，
  // 新一轮处置到终态时仍能清空一次
  const runDoneRef = useRef(false);
  // 定位阶段超时：超过 LOCATE_TIMEOUT_MS 仍未发现本次处置的 run，停止轮询、
  // 等待层改报超时并恢复输入可用
  const [locateTimedOut, setLocateTimedOut] = useState(false);
  // 定位成功后的停滞：超过 RUN_STALL_TIMEOUT_MS 无新事件且未到终态（daemon 在
  // run 落盘后、写终态前崩溃留下的孤儿 run，code-review item c808030f8929），
  // 解除「进行中」并提示可重新发起
  const [runStalled, setRunStalled] = useState(false);
  // runStalled 的同步镜像：handleRunStatus 据此识别停滞解除后迟到的终态上报——
  // 此时输入已恢复可用、用户可能正在输入下一条提示词，终态迁移不得再无声清空
  // 输入框（与 runDoneRef 同型，b165d0c1b6da 的同类保护）
  const runStalledRef = useRef(false);
  // 停滞判定时刻的事件数水位（code-review item 29f72dbe6d0e）：判定后事件数
  // 增长越过该水位即证明输出已恢复、停滞推断被证伪，由下方 effect 解除停滞；
  // 每次停滞触发时以当时 eventCount 覆写，读取前必先被写入，无需随各复位点清理
  const stalledAtEventRef = useRef(0);
  // 「处置进行中」（inProgress = invoked && !runDone && !locateTimedOut）的同步
  // 镜像：回车延后触发的 handleSend 回调持有按键那帧的闭包，读 state 拿到的是
  // 旧值——终态事件恰在按键与回调之间被处理时，守卫会按旧值误判「处置进行中」
  // 把本次发送无声吞掉；ref 随下方各迁移点同步维护，守卫入口只读 ref
  // （与 sendingRef 同型，code-review item 37dba271763e）
  const inProgressRef = useRef(false);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 在飞标志（同步防重入）：回车经 setTimeout 延后触发，同帧连发的第二次回车
  // 调度出的回调读 sending state 拿到的仍是旧闭包值，守卫会被绕过；ref 跨渲染
  // 帧共享且在 handleSend 入口同步读写才拦得住，sending state 仅负责 loading
  // 渲染（code-review item 61645635a2a4）
  const sendingRef = useRef(false);
  // 回车延后发送的定时器句柄（code-review item e29ba13e11c4）：Enter 经
  // setTimeout 延后一拍触发 handleSend，句柄未追踪时用户回车后同帧关弹窗，
  // 回调仍会在下一宏任务执行——彼时 sendingRef/inProgressRef 均已复位、
  // promptRef 仍持输入文本（ref 不随卸载复位），全部守卫通过即静默发起一次
  // 有成本的服务端处置；记录句柄并在关闭/卸载路径 clearTimeout 作废
  const enterSendTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 本轮发起的服务端时刻锚点（ms，取 invoke 响应携带的 created）：轮询只采用此后
  // 产生的 run，避免 daemon 尚未落 pending 时取到历史 run；409（已有处置进行中）
  // 时放宽为接受现有最新 run。容差只留 1 秒（两侧 created 同为 daemon 主机时钟，
  // run 落盘恒晚于 invoke 受理，1 秒仅覆盖记录写入顺序抖动与小幅时钟回拨）：
  // 加宽到数秒会把上一 run 秒败后快速重发场景下的历史 run 误认成本次 run，
  // 定位随即终止、新处置全程不可见（code-review item 42fa874cf957）
  const invokeTimeRef = useRef(0);
  const acceptAnyRunRef = useRef(false);
  // 回车发送经 setTimeout 延后触发（等下拉选中项的 onChange 回写），
  // 用 ref 读取最新输入值，避免闭包拿到旧值。ref 在 effect 内同步、渲染
  // 保持纯净（同 CodeFixProgressCard onSettledRef
  // 模式）：setState 后提交期先跑 effect，晚于其触发的 setTimeout 回调
  // 读到的必是已同步的最新值，时序等价
  const promptRef = useRef('');
  useEffect(() => {
    promptRef.current = prompt;
  }, [prompt]);
  const { modalProps, maximizeButton, isFullscreen } = useMaximizeModal({
    defaultWidth: '80vw',
    defaultBodyHeight: '72vh',
    extraBodyStyle: { display: 'flex', flexDirection: 'column', paddingTop: 12 },
  });

  // 定位超时/输出停滞同样解除「进行中」：输入与按钮恢复可用，允许直接重新发起
  const inProgress = invoked && !runDone && !locateTimedOut && !runStalled;
  // 输出区是否已揭示：事件数达标即揭示（重连已有输出时尾部事件立即计入，几乎立即
  // 成立）；run 已到终态也强制揭示——秒败等极短 run 事件数可能永远达不到阈值，
  // 否则等待层 Spin 会永久悬挂，遮挡已产出的失败输出（code-review item 9c95d9076c6b）。
  // 零事件终态由 ClaudeOutputPane 空态分支给出「该 run 无事件记录」提示，不会露白
  const revealed = runDone || eventCount >= REVEAL_EVENT_THRESHOLD;

  // 常用问题模板（spec 名替换 XX）
  const templates = [
    { value: intl.formatMessage({ id: 'projects.adminInvoke.templateCheckProgress' }, { spec }) },
    { value: intl.formatMessage({ id: 'projects.adminInvoke.templateInvestigate' }, { spec }) },
  ];

  // 打开时重置，并探测该 spec 是否已有进行中的 Admin 处置（自动重连）；
  // 关闭时作废延后发送定时器（code-review item e29ba13e11c4），其余轮询类
  // 定时器均已随各自 effect 清理移除
  useEffect(() => {
    if (!open) {
      if (enterSendTimerRef.current !== null) {
        window.clearTimeout(enterSendTimerRef.current);
        enterSendTimerRef.current = null;
      }
      return;
    }
    setPrompt('');
    setSending(false);
    sendingRef.current = false;
    setInvoked(false);
    setLocateTimedOut(false);
    setRunStalled(false);
    setRunId(null);
    setEventCount(0);
    setQueued(false);
    setRunDone(false);
    runDoneRef.current = false;
    runStalledRef.current = false;
    inProgressRef.current = false;
    invokeTimeRef.current = 0;
    acceptAnyRunRef.current = false;
    // 自动重连：最新处置记录为 pending 时直接接管其输出流，避免误关弹窗后
    // 无处找回会话。用户在探测返回前发起时分两种情况：
    // 409 场景——invokeTimeRef 仍为复位值 0，探测与 409 失败定位的是同一
    // 个 pending run，结果收敛，无需加锁；
    // 成功场景——探测在途期间旧 run 已完成、invoke 受理成功（服务端无
    // pending、不返回 409），迟到的探测响应仍携带快照里的 pending 旧 run：
    // 照写会把 runId 钉到旧 run 上，轮询 effect 因 runId 非空不再为本次新
    // run 定位，旧 run 终态上报还会借 runDoneRef 的 false→true 迁移无声
    // 清空用户正在输入的下一条提示词，新处置全程不可见。invokeTimeRef 非
    // 0 即已被成功发起更新（唯一非 0 写入点是 handleSend 成功路径），此时
    // 放弃本次探测结果，交由定位轮询按 created 锚点收敛
    // （code-review item a0268f45fc8b）
    let stopped = false;
    void (async () => {
      try {
        const d = await getAdminActivities(project, spec);
        if (stopped) return;
        // 探测响应早于本次成功发起（快照已失真）：放弃本次结果，见上方竞态论证
        if (invokeTimeRef.current !== 0) return;
        const latest = (d.activities || [])[0];
        if (latest?.admin_run_id && latest?.status === 'pending') {
          acceptAnyRunRef.current = true;
          setInvoked(true);
          inProgressRef.current = true;
          setRunId(latest.admin_run_id);
        }
      } catch {
        // 探测失败按无进行中处置处理，正常显示输入视图
      }
    })();
    return () => {
      stopped = true;
      // 卸载（或 project/spec 变化重开重置）时作废尚未触发的延后发送
      // （code-review item e29ba13e11c4）
      if (enterSendTimerRef.current !== null) {
        window.clearTimeout(enterSendTimerRef.current);
        enterSendTimerRef.current = null;
      }
    };
  }, [open, project, spec]);

  // 已发起：轮询定位本次处置的 admin run（daemon 异步启动，invoke 响应不含 run_id）
  useEffect(() => {
    if (!open || !invoked || runId || locateTimedOut) return;
    let stopped = false;
    const startAt = Date.now();
    const poll = async () => {
      // 定位超时：停止轮询，等待层改报超时、输入恢复可用（可重新发起）
      if (Date.now() - startAt >= LOCATE_TIMEOUT_MS) {
        if (!stopped) {
          inProgressRef.current = false;
          setLocateTimedOut(true);
        }
        return;
      }
      try {
        const d = await getAdminActivities(project, spec);
        const latest = (d.activities || [])[0];
        const rid = latest?.admin_run_id;
        const createdMs = latest?.created ? new Date(latest.created).getTime() : NaN;
        // created 缺失或不可解析时锚点比较失效——NaN 与锚点比较恒 false，本次 run
        // 只能空转到定位超时（code-review item a4d95fb3ed1f）：此时按 acceptAny
        // 同口径降级放行最新记录，与 handleSend 侧 created NaN 回退守卫对齐
        if (
          rid &&
          (acceptAnyRunRef.current || Number.isNaN(createdMs) || createdMs >= invokeTimeRef.current - 1000)
        ) {
          if (!stopped) {
            setRunId(rid);
            setQueued(false);
          }
          return;
        }
        // 最新记录是发起前就在处理的 pending → 本请求排队中，更新提示文案
        if (!stopped && rid && latest?.status === 'pending') {
          setQueued(true);
        }
      } catch {
        // 解析失败保持等待态，下轮再试（与 v1 处置弹窗策略一致）
      }
      if (!stopped) {
        pollTimerRef.current = setTimeout(poll, POLL_INTERVAL_MS);
      }
    };
    void poll();
    return () => {
      stopped = true;
      if (pollTimerRef.current) {
        clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [open, invoked, runId, locateTimedOut, project, spec]);

  // 定位成功后的停滞兜底（code-review item c808030f8929）：孤儿 pending run 恒为
  // 非终态时 ClaudeOutputPane 永不上报 TERMINAL_RUN_STATUSES，「进行中」会把输入
  // 与按钮锁死到弹窗关闭。eventCount 在依赖里，任一新事件即重置计时——持续
  // RUN_STALL_TIMEOUT_MS 既无新事件也未上报终态才触发；runDone/runStalled 置位、
  // 重新发起（runId 置空）或弹窗关闭时由清理函数移除计时器；停滞置位后输出
  // 恢复的解除与计时重置由下方 effect 承接（code-review item 29f72dbe6d0e）
  useEffect(() => {
    if (!open || !runId || runDone || runStalled) return;
    let stopped = false;
    const timer = setTimeout(() => {
      if (stopped) return;
      // 记录判定时刻的事件数水位，供下方解除 effect 识别「判定后输出恢复」；
      // 计时器随每次 eventCount 变化重新武装，触发时闭包值即当前值
      stalledAtEventRef.current = eventCount;
      inProgressRef.current = false;
      runStalledRef.current = true;
      setRunStalled(true);
      message.warning(intl.formatMessage({ id: 'projects.adminInvoke.stalledWarning' }));
    }, RUN_STALL_TIMEOUT_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [open, runId, runDone, runStalled, eventCount, message, intl]);

  // 停滞判定后输出恢复（事件数越过判定时刻水位）即解除停滞（code-review item
  // 29f72dbe6d0e）：停滞只是「可能已中断」的兜底推断，run 继续产出事件即被
  // 证伪，叠加在恢复输出之上的错误条/等待层停滞文案随解除消失；runStalled
  // 翻转使上方 effect 重新武装计时。解除即回到「进行中」，输入与按钮重新
  // 锁回，须同步 inProgressRef 供回车守卫读取。runStalledRef 保持置位不清：
  // 停滞解除至终态到达之间用户可能已在输入提示词，迟到的终态仍不得无声
  // 清空（由 handleRunStatus 终态分支复位）
  useEffect(() => {
    if (!runStalled || eventCount <= stalledAtEventRef.current) return;
    inProgressRef.current = true;
    setRunStalled(false);
  }, [runStalled, eventCount]);

  const handleRunStatus = (status: string) => {
    // interrupted/cancelled：终态但非崩溃（daemon 停机/人工取消），同样解除
    // 「处置进行中」——否则被取消的 admin run 会把按钮永久锁死。
    // frozen-terminated（item ce8a84164320）/stall-budget-terminated（item
    // 87adf6f381d5，复用 ClaudeOutputPane 导出的 TERMINAL_RUN_STATUSES，单一出处）：
    // spec 冻结终止、停滞判停终止的原始 classify 串——REST 初载 / hello 重同步
    // 路径直报后端 classify status，不经 TERMINAL_EVENT_STATUS 转译，不识别会
    // 把冻结终止/停滞判停终止的 admin run 锁死弹窗
    if (TERMINAL_RUN_STATUSES.has(status)) {
      inProgressRef.current = false;
      setRunDone(true);
      // 只在 runDone false→true 迁移时清空一次（code-review item b165d0c1b6da）：
      // 同一终态会被 ClaudeOutputPane 反复上报（初载 loadTail、SSE 重连后的 hello
      // 重同步、逐条终态事件），run 结束后弹窗保持打开、输入框已恢复可用，重连
      // 重同步再次上报终态时不得清掉用户正在输入的下一条提示词
      if (!runDoneRef.current && !runStalledRef.current) {
        // 处置完成、按钮恢复可用时同步清空输入框，便于直接输入下一个提示词；
        // 停滞兜底已解除进行中时例外——用户可能已在输入下一条提示词，迟到的
        // 终态上报不得无声清空（runStalledRef，code-review item c808030f8929）
        setPrompt('');
      }
      runDoneRef.current = true;
      // 停滞后迟到的终态同样解除停滞标记（code-review item 29f72dbe6d0e）：
      // 否则「处置可能已中断」错误条常驻在已完成的输出上，runStalledRef 也
      // 留待下一次发起才复位。上方输入框守卫读的是复位前的 runStalledRef，
      // 停滞窗口内输入的提示词仍不被本终态清空；后续重复终态上报已被
      // runDoneRef 拦截，此处复位不影响该保护
      runStalledRef.current = false;
      setRunStalled(false);
    }
  };

  // 单源纪律（code-review item 5cdeb435c17f）：handleSend 成功路径与 409 冲突路径
  // 的「输出定位状态」复位序列逐行相同，收拢到本 helper，后续新增复位项（如
  // stalledAtEventRef 类水位）只改一处，不再两路径各写一份造成行为漂移。两分支仅
  // acceptAnyRunRef 方向不同——成功发起后只接受 created 晚于 invokeTimeRef 锚点的
  // run（false），409 接管既有 run 时放宽为接受现有最新 run（true）；成功路径的
  // invokeTimeRef 锚点写入由调用方先行完成。setQueued(false) 的 409 场景语义：
  // 本次请求已被拒、弹窗正在接管既有 run，不得沿用上一轮定位轮询遗留的「已排队」
  // 文案（code-review item 0f58484f89b1）
  const resetRunTracking = (opts: { acceptAny: boolean }) => {
    acceptAnyRunRef.current = opts.acceptAny;
    setRunId(null);
    setEventCount(0);
    setQueued(false);
    setRunDone(false);
    runDoneRef.current = false;
    setLocateTimedOut(false);
    setRunStalled(false);
    runStalledRef.current = false;
    setInvoked(true);
    inProgressRef.current = true;
  };

  const handleSend = async () => {
    // sending 在途守卫：回车经 setTimeout 延后触发且按住会连发，首个请求在途
    // （invoked 尚未置位）时后续回车会重复 POST，且第二次 409 会被误判冲突。
    // 同帧连发的第二次回车调度出的回调读 sending state 拿到的仍是旧闭包值，
    // 守卫会被绕过，须用 ref 同步读写（sending state 仅负责 loading 渲染）
    if (sendingRef.current) return;
    const text = promptRef.current.trim();
    if (!text) {
      message.warning(intl.formatMessage({ id: 'projects.adminInvoke.promptRequired' }));
      return;
    }
    // 处置进行中不允许重复发起（按钮已禁用，此处拦住回车路径）；
    // 定位超时例外——输入已恢复可用，允许直接重新发起。
    // 读 ref 不读 state：延后回调可能持有按键那帧的闭包，state 旧值会把恰在
    // 按键与回调之间到终态的处置误判为仍在进行（code-review item 37dba271763e）
    if (inProgressRef.current) return;
    sendingRef.current = true;
    setSending(true);
    try {
      const res = (await invokeSpecAdmin(project, spec, text)) as
        | { created?: string | null }
        | undefined;
      // 定位锚点取服务端 created（invoke 响应携带的请求落盘时刻）：轮询侧比较的
      // 活动记录 created 同样产自 daemon 主机时钟，两侧同源即与浏览器本地时钟
      // 无关——否则浏览器时钟快 5 秒以上时新 run 的 created 恒小于
      // invokeTimeRef.current - 5000，定位条件永不成立，界面无限停留在等待层
      // （code-review item c49899d6afd3）。缺失/不可解析时回退本地时钟。
      const createdMs = res?.created ? new Date(res.created).getTime() : NaN;
      invokeTimeRef.current = Number.isNaN(createdMs) ? Date.now() : createdMs;
      resetRunTracking({ acceptAny: false });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      // 已有处置进行中按结构化字段判定（code-review item bfc474d8431a）：
      // services 层对非 2xx 恒抛带 HTTP 状态码的 ApiError，仅按 err.status===409
      // 分支即可完整覆盖冲突场景；后端该 409 未下发稳定 code（比对
      // QualityTab/RunCancelModal 的 _coded_error 路径），不按错误文案子串
      // 匹配——措辞恰含「409/已有」的非冲突错误不再误入接管轮询态
      // （code-review item 19ef18942d3f，对齐 QualityTab/RegressionTab 范式）。
      const isConflict = err instanceof ApiError && err.status === 409;
      if (isConflict) {
        // 已有处置进行中：与成功路径同样复位输出定位状态。若 runId 仍指向已终态的
        // 旧 run，轮询 effect 的守卫会因 runId 非空直接退出，界面停留在旧输出上；
        // 清空后由轮询 effect 借 acceptAnyRunRef 重新定位到进行中的 run
        message.info(intl.formatMessage({ id: 'projects.adminInvoke.conflictInfo' }));
        resetRunTracking({ acceptAny: true });
      } else {
        message.error(intl.formatMessage({ id: 'projects.adminInvoke.invokeFailed' }, { msg }));
      }
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  return (
    <Modal
      title={
        <MaximizeTitle
          text={intl.formatMessage({ id: 'projects.adminInvoke.title' }, { spec })}
          extra={
            eventCount > 0 && (
              <span style={{ fontSize: 12, color: token.colorTextQuaternary, fontWeight: 400, marginLeft: 8 }}>
                {intl.formatMessage({ id: 'projects.adminInvoke.eventCount' }, { n: eventCount })}
              </span>
            )
          }
          button={maximizeButton}
          isFullscreen={isFullscreen}
        />
      }
      open={open}
      onCancel={onClose}
      footer={null}
      destroyOnHidden
      {...modalProps}
    >
      <div
        style={{
          flex: 1,
          minHeight: 0,
          position: 'relative',
          overflow: 'hidden',
          border: `1px solid ${token.colorBorderSecondary}`,
          borderRadius: 8,
          background: token.colorBgLayout,
        }}
      >
        {/* 输出面板：run 定位后立即挂载并开始收流；揭示前隐藏，避免 prefill 空白期露白 */}
        {runId && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              padding: 12,
              visibility: revealed ? 'visible' : 'hidden',
            }}
          >
            <ClaudeOutputPane
              key={runId}
              runId={runId}
              project={project}
              onEventsCount={setEventCount}
              onRunStatus={handleRunStatus}
              waitingText={intl.formatMessage({ id: 'projects.adminInvoke.waitingText' })}
            />
            {/* 停滞常驻警示：输出区已揭示（revealed）后等待层整层被移除，其内的
                停滞文案不可达（code-review item e2d11d075423），故在输出区顶部
                独立叠加一份；与等待层内那份由 revealed 互斥，任意时刻至多一份可见 */}
            {runStalled && !locateTimedOut && revealed && (
              <Alert
                type="error"
                showIcon
                style={{ position: 'absolute', top: 12, left: 12, right: 12, zIndex: 10 }}
                message={intl.formatMessage({ id: 'projects.adminInvoke.stalledAlert' }, { minutes: RUN_STALL_TIMEOUT_MS / 60000 })}
              />
            )}
          </div>
        )}
        {/* 等待层：事件数达到阈值即移除 */}
        {invoked && (!runId || !revealed) && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 12,
            }}
          >
            {locateTimedOut ? (
              <Text type="danger">
                {intl.formatMessage({ id: 'projects.adminInvoke.locateTimeout' }, { seconds: LOCATE_TIMEOUT_MS / 1000 })}
              </Text>
            ) : runStalled ? (
              <Text type="danger">
                {intl.formatMessage({ id: 'projects.adminInvoke.stalledAlert' }, { minutes: RUN_STALL_TIMEOUT_MS / 60000 })}
              </Text>
            ) : (
              <>
                <Spin />
                <Text type="secondary">
                  {queued
                    ? intl.formatMessage({ id: 'projects.adminInvoke.queuedWaiting' })
                    : intl.formatMessage({ id: 'projects.adminInvoke.waitingStart' })}
                </Text>
              </>
            )}
          </div>
        )}
        {!invoked && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: 24,
            }}
          >
            <Text type="secondary">
              {intl.formatMessage({ id: 'projects.adminInvoke.promptHint' })}
            </Text>
          </div>
        )}
      </div>
      <div style={{ marginTop: 12, display: 'flex', gap: 8 }}>
        <AutoComplete
          style={{ flex: 1 }}
          value={prompt}
          onChange={setPrompt}
          options={templates}
          placeholder={intl.formatMessage({ id: 'projects.adminInvoke.promptPlaceholder' })}
          disabled={inProgress}
          defaultActiveFirstOption={false}
          notFoundContent={null}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
              // antd6 AutoComplete 不支持 onPressEnter（属性被静默忽略）；
              // 延后一拍发送，让下拉中回车选中模板时的 onChange 先回写最新值。
              // 句柄记录进 enterSendTimerRef，弹窗关闭/组件卸载时作废
              //（code-review item e29ba13e11c4）
              if (enterSendTimerRef.current !== null) {
                window.clearTimeout(enterSendTimerRef.current);
              }
              enterSendTimerRef.current = setTimeout(() => {
                enterSendTimerRef.current = null;
                void handleSend();
              }, 0);
            }
          }}
          // Modal 内浮层默认挂 body 会被 Modal 容器遮挡，挂到触发器父级
          getPopupContainer={(trigger) => trigger.parentElement || document.body}
        />
        {inProgress ? (
          <Button disabled style={{ minWidth: 104 }}>
            {intl.formatMessage({ id: 'projects.adminInvoke.inProgress' })}
          </Button>
        ) : (
          <Button
            type="primary"
            style={{ minWidth: 104 }}
            loading={sending}
            onClick={() => void handleSend()}
          >
            {intl.formatMessage({ id: 'projects.adminInvoke.invoke' })}
          </Button>
        )}
      </div>
    </Modal>
  );
}
