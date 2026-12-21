import { App, Alert, Button, Card, Descriptions, Input, Progress, Radio, Space, Spin, Switch, Tag, Timeline, Typography } from 'antd';
// 「壳先出」共用骨架预设（add-dashboard-shell-first-loading 1.1/4.4）：面板级
// Spin 退役后检查卡内的静态占位单源
import { PageSkeletonDescriptions } from '@/components/PageSkeleton';
import dayjs from 'dayjs';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useIntl } from '@umijs/max';
import {
  ApiError,
  applyUpdate,
  checkUpdate,
  checkUpdateProxy,
  dismissUpdateDone,
  getUpdateMirror,
  getUpdateStatus,
  setUpdateAutoCheck,
  setUpdateMirror,
  setUpdateProxy,
} from '@/services/dashboard';
import type {
  UpdateApplyState,
  UpdateMirrorData,
  UpdateStatusData,
  UpdateTargetStatus,
} from '@/services/dashboard';
// 文案经 useIntl/getIntl（i18n 修复轮 batch-A：本文件静态中文文案迁 i18n 目录）
import { intlText } from '@/utils/intlText.ts';
// 显式色从 theme.ts 单源取（ThemePanel 头注释同款纪律）：apply 结果卡内
// 警示/错误描述行经 useDshPalette 按档取色，随浅/深主题自适应
import { useDshPalette } from '@/utils/themeHooks';

// 节标题说明用（2026-11-28 设置页同构改版引入裸 <Text>）。MUST 解构——裸
// 标识符 Text 在浏览器运行时解析到 DOM 全局 Text 接口，JSX 经自动运行时
// 以函数调用（jsx(Text, …)）触发「Please use the 'new' operator」白屏，
// 原组件只用 Typography.Text 全限定形态故此前未暴露
const { Text } = Typography;

// 轮询间隔：常态 30s（对齐 ChainPanel 节拍）；apply 编排进行中加速 2s，
// 让阶段推进（下载/校验/停起/换装）近实时可见
const REFRESH_MS = 30000;
const APPLY_REFRESH_MS = 2000;

// 形态标识（spec：artifact 可一键更新；source 显示 git pull 指引、无更新按钮）
const FORM_META: Record<string, { label: string; color: string }> = {
  get artifact() { return { label: intlText('ops.update.form.artifact'), color: 'blue' }; },
  get source() { return { label: intlText('ops.update.form.source'), color: 'purple' }; },
  get unknown() { return { label: intlText('ops.update.form.unknown'), color: 'default' }; },
};

function formTag(form?: string | null) {
  if (!form) return null;
  const meta = FORM_META[form] ?? FORM_META.unknown;
  return <Tag color={meta.color}>{meta.label}</Tag>;
}

function availabilityTag(target?: UpdateTargetStatus | null) {
  if (!target) return null;
  if (target.form === 'source') return null; // 源码形态无可更新判定
  if (!target.remote_version) return null;
  return target.update_available
    ? <Tag color="orange">{intlText('ops.update.avail.updateable', { version: target.remote_version })}</Tag>
    : <Tag color="green">{intlText('ops.update.avail.latest')}</Tag>;
}

function fmtTs(v?: string | null) {
  if (!v) return '—';
  const d = dayjs(v);
  return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : v;
}

// 预设 id → i18n 文案键（引擎 UPDATE_MIRROR_PRESETS 的 id 单源对齐；未知 id
// 回退显示原始 id，后端扩预设而前端未发版时不白屏）
const MIRROR_LABEL: Record<string, string> = {
  official: 'ops.update.mirror.preset.official',
  ghfast: 'ops.update.mirror.preset.ghfast',
  ghproxy: 'ops.update.mirror.preset.ghproxy',
};

/** 「自动更新」页签（add-auto-update 3.2；2026-11-28 用户指令自运维页迁入
 *  设置页——运维页职责是「基于 fenix 框架开发的工程」的运维，fenix 自身
 *  更新归设置页）：框架/插件版本、检查与应用编排状态、「立即检查」「一键
 *  更新」两动作。半自动边界：检查自动、应用 MUST 经 Modal.confirm 用户确认
 *  后触发（spec 更新状态展示 Requirement）。 */
export default function UpdatePanel({ isMobile }: { isMobile?: boolean }) {
  const { message, modal } = App.useApp();
  const intl = useIntl();
  const pal = useDshPalette();
  const [data, setData] = useState<UpdateStatusData | null>(null);
  // 首载失败标记（code-review item 774b1ba26de1）：load 的 catch 原本对所有
  // 失败静默，data 停留 null 时面板渲染成「从未执行过检查」的正常空态，用户
  // 无法区分「后端确实没检查过」与「请求失败/daemon 掉线」，排查方向被带偏。
  // 首载失败渲染错误 Alert + 重试入口；轮询期失败仍静默保留旧数据。
  const [loadError, setLoadError] = useState(false);
  // data 镜像 ref：load 是 useCallback([]) 稳定引用，闭包内 data 恒为首帧
  // null；失败分支需按「当前是否已有数据」区分首载失败与轮询失败
  const dataRef = useRef<UpdateStatusData | null>(null);
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [applying, setApplying] = useState(false);
  // 下载源（自选官方/镜像）：一次性读侧（非轮询；保存后本地同步归一值）
  const [mirrorData, setMirrorData] = useState<UpdateMirrorData | null>(null);
  const [mirrorSaving, setMirrorSaving] = useState(false);
  // 自动检查开关请求进行中（2026-11-30 用户反馈：表格后需要开关）
  const [autoSaving, setAutoSaving] = useState(false);
  // 自定义镜像输入草稿（选中「自定义」Radio 时显示；初值=当前生效值）
  const [customDraft, setCustomDraft] = useState('');
  // 代理区输入草稿（add-update-proxy：初值=已保存 proxy，检查测草稿不先落盘）
  const [proxyDraft, setProxyDraft] = useState('');
  // 代理「检查」流程进行中（checkUpdateProxy → setUpdateProxy → 重拉读侧
  // 串行链路，design D4 通过即保存）
  const [proxyChecking, setProxyChecking] = useState(false);
  // 「自定义」Radio 是纯 UI 选择态（不落盘，待「保存」按钮）——Radio.Group
  // 受控值由 mirrorData 推导，选自定义必须走独立开关，否则点选后被推导值
  // 顶回、输入框永远不出现（真机 playwright 抓出）
  const [customActive, setCustomActive] = useState(false);
  // apply 进行中期的加速轮询标记（phase 落终态后回到常态节拍）
  const applyActive =
    data?.apply?.phase === 'queued' || data?.apply?.phase === 'running';

  const load = useCallback(async () => {
    try {
      const st = await getUpdateStatus();
      dataRef.current = st;
      setData(st);
      setLoadError(false);
    } catch {
      // 轮询失败静默保留旧数据（下次轮询自愈）；仅尚无任何数据的首载失败置
      // 错误标记（错误 Alert + 重试入口），不再把请求失败渲染成「从未执行过
      // 检查」的误导性空态
      if (dataRef.current === null) setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = setInterval(() => void load(), applyActive ? APPLY_REFRESH_MS : REFRESH_MS);
    return () => clearInterval(timer);
  }, [load, applyActive]);

  useEffect(() => {
    // 读侧失败静默（下载源区不渲染即可，不打断更新卡主链路）
    // 自定义草稿同步灌入当前值：config 里存着不匹配预设的手工镜像时 Radio
    // 推导为「自定义」，输入框必须显示该值而非空白（否则用户看不出当前
    // 生效的是什么都——客户端真机截图抓出）
    getUpdateMirror()
      .then((d) => {
        setMirrorData(d);
        setCustomDraft(d.mirror || '');
        setProxyDraft(d.proxy || '');
      })
      .catch(() => {});
  }, []);

  // 当前 Radio 选中值：自定义开关打开 → custom；否则命中预设 id → 预设；
  // 非空但未命中 → 自定义；空 → 官方
  const mirrorRadio = customActive
    ? 'custom'
    : mirrorData
      ? mirrorData.presets.find((p) => p.url === mirrorData.mirror)?.id
        ?? (mirrorData.mirror ? 'custom' : 'official')
      : undefined;

  // 重入守卫（比照 SyncFromUserButton inFlight / useGatedFormPanel savingRef
  // 口径，code-review item 572e87486ba8）：setMirrorSaving 渲染生效存在 React
  // 调度间隙，同帧内双击「保存」或连点 Radio 可让两个镜像写入并发在飞、
  // 成功 toast 弹两条——经 ref 同帧写读原子短路，state 只负责视觉态。
  const mirrorInFlight = useRef(false);

  const applyMirror = useCallback(async (value: string) => {
    if (mirrorInFlight.current) return;
    mirrorInFlight.current = true;
    setMirrorSaving(true);
    try {
      const res = await setUpdateMirror(value);
      // 回显服务端归一化值（trim/去尾斜杠），保证 Radio 命中预设
      setMirrorData((prev) => (prev ? { ...prev, mirror: res.mirror } : prev));
      // code-review item 6574e70e916b：自定义路径保存成功后草稿须同步归一值、
      // 归一值命中预设时须复位自定义开关——否则 Radio 恒显「自定义」、输入框
      // 留未归一草稿，刷新后又跳回预设，与本行上方注释宣称的前后表现不符
      setCustomDraft(res.mirror);
      if (mirrorData?.presets.some((p) => p.url === res.mirror)) setCustomActive(false);
      message.success(intl.formatMessage({ id: 'ops.update.mirror.saved' }));
    } catch (e) {
      message.error(
        intl.formatMessage(
          { id: 'ops.update.mirror.saveFailed' },
          { reason: e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }) },
        ),
      );
    } finally {
      mirrorInFlight.current = false;
      setMirrorSaving(false);
    }
  }, [intl, message, mirrorData]);

  // 自定义镜像「保存」（code-review item 3ada7552d179）：保存前轻量校验，
  // 非空要求 http(s) 前缀且可被 URL 解析（不过 message.warning、不发写盘请求）；
  // 空串语义等同回退官方源，经 modal.confirm 明示后再提交（对齐 handleApply
  // 的确认先例）
  const saveCustomMirror = useCallback(() => {
    const value = customDraft.trim();
    if (value) {
      let parsed: URL | null = null;
      try {
        parsed = new URL(value);
      } catch {
        parsed = null;
      }
      if (!/^https?:\/\//.test(value) || !parsed) {
        message.warning(intl.formatMessage({ id: 'ops.update.mirror.invalidUrl' }));
        return;
      }
      void applyMirror(value);
      return;
    }
    modal.confirm({
      title: intl.formatMessage({ id: 'ops.update.mirror.save' }),
      content: intl.formatMessage({ id: 'ops.update.mirror.emptyConfirm' }),
      okText: intl.formatMessage({ id: 'ops.update.mirror.save' }),
      cancelText: intl.formatMessage({ id: 'common.cancel' }),
      onOk: () => {
        void applyMirror('');
      },
    });
  }, [customDraft, applyMirror, message, modal, intl]);

  // ── 代理区（add-update-proxy：「下载源」区上方）────────────────────────
  // 重入守卫（同 mirrorInFlight 口径，code-review item 572e87486ba8 同款）：
  // proxyChecking 渲染生效存在 React 调度间隙，同帧双击「检查」可让探测+
  // 保存链路并发在飞——ref 同帧写读原子短路，state 只负责视觉态
  const proxyInFlight = useRef(false);

  // 保存/清除代理后重拉读侧，同步 mirrorData 与两处草稿（下载源 Radio 按
  // 代理态缺省规则刷新、customDraft/proxyDraft 同步服务端归一值）；custom
  // 激活态下新 mirror 命中预设则复位（复用 applyMirror 既有逻辑口径）
  const refreshAfterProxyWrite = useCallback(async () => {
    const d = await getUpdateMirror();
    setMirrorData(d);
    setCustomDraft(d.mirror || '');
    setProxyDraft(d.proxy || '');
    if (customActive && d.presets.some((p) => p.url === d.mirror)) {
      setCustomActive(false);
    }
  }, [customActive]);

  // 「检查」= 测输入框草稿 + 通过即保存（design D4）：先 checkUpdateProxy
  // （服务端不读不写配置）→ ok 才 setUpdateProxy 落盘 → 重拉读侧；失败只
  // 回显原因、不落盘。清除走 handleProxyClear。
  const handleProxyCheck = useCallback(async () => {
    const draft = proxyDraft.trim();
    if (proxyInFlight.current || !draft) return;
    proxyInFlight.current = true;
    setProxyChecking(true);
    try {
      const res = await checkUpdateProxy(draft);
      if (!res.ok) {
        // 探测失败是业务结果（200 + error），不落盘
        message.error(
          intl.formatMessage(
            { id: 'ops.update.proxy.failed' },
            { reason: res.error ?? intl.formatMessage({ id: 'ops.update.unknownReason' }) },
          ),
        );
        return;
      }
      message.success(
        intl.formatMessage({ id: 'ops.update.proxy.ok' }, { ms: res.latency_ms ?? 0 }),
      );
      await setUpdateProxy(draft);
      await refreshAfterProxyWrite();
    } catch (e) {
      message.error(
        intl.formatMessage(
          { id: 'ops.update.proxy.failed' },
          { reason: e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }) },
        ),
      );
    } finally {
      proxyInFlight.current = false;
      setProxyChecking(false);
    }
  }, [proxyDraft, intl, message, refreshAfterProxyWrite]);

  // 清除代理：modal.confirm 明示后写空串并重拉读侧（「清除」按钮消失、
  // 缺省下载源按无代理态回镜像）
  const handleProxyClear = useCallback(() => {
    modal.confirm({
      title: intl.formatMessage({ id: 'ops.update.proxy.clear' }),
      content: intl.formatMessage({ id: 'ops.update.proxy.clearConfirm' }),
      okText: intl.formatMessage({ id: 'ops.update.proxy.clear' }),
      cancelText: intl.formatMessage({ id: 'common.cancel' }),
      onOk: async () => {
        if (proxyInFlight.current) return;
        proxyInFlight.current = true;
        setProxyChecking(true);
        try {
          await setUpdateProxy('');
          await refreshAfterProxyWrite();
          message.success(intl.formatMessage({ id: 'ops.update.proxy.cleared' }));
        } catch (e) {
          message.error(
            intl.formatMessage(
              { id: 'ops.update.proxy.failed' },
              { reason: e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }) },
            ),
          );
        } finally {
          proxyInFlight.current = false;
          setProxyChecking(false);
        }
      },
    });
  }, [intl, message, modal, refreshAfterProxyWrite]);

  // 自动检查开关（update.enabled）：保存即生效，本地同步布尔驱动 Switch
  // 重入守卫（同 mirrorInFlight 口径）：antd Switch 的 loading 不禁点击，
  // 同帧双击可并发两个写盘请求、成功 toast 弹两条——ref 同帧写读原子短路。
  const autoCheckInFlight = useRef(false);

  const applyAutoCheck = useCallback(async (value: boolean) => {
    if (autoCheckInFlight.current) return;
    autoCheckInFlight.current = true;
    setAutoSaving(true);
    try {
      const res = await setUpdateAutoCheck(value);
      setMirrorData((prev) => (prev ? { ...prev, enabled: res.enabled } : prev));
      message.success(intl.formatMessage({ id: 'ops.update.autoCheck.saved' }));
    } catch (e) {
      message.error(
        e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }),
      );
    } finally {
      autoCheckInFlight.current = false;
      setAutoSaving(false);
    }
  }, [intl, message]);

  // 「立即检查」重入守卫（同 mirrorInFlight 口径）：checking state 渲染生效
  // 存在调度间隙，同帧双击可并发两个 checkUpdate 请求（检查触发后端执行，
  // 重复触发只能靠后端锁兜底）——ref 同帧写读原子短路，state 只负责视觉态。
  const checkInFlight = useRef(false);

  const handleCheck = useCallback(async () => {
    if (checkInFlight.current) return;
    checkInFlight.current = true;
    setChecking(true);
    try {
      const res = await checkUpdate();
      setData(res.status);
      // 同步镜像 ref 与首载失败旗标：否则首载失败后「立即检查」成功时错误
      // Alert 会与最新数据并列滞留到下一轮轮询（且轮询失败会再误判首载失败）
      dataRef.current = res.status;
      setLoadError(false);
      if (res.ok) {
        message.success(intl.formatMessage({ id: 'ops.update.checkDone' }));
      } else {
        message.warning(intl.formatMessage({ id: 'ops.update.checkFailed' }, { reason: res.error ?? intl.formatMessage({ id: 'ops.update.unknownReason' }) }));
      }
    } catch (e) {
      message.error(intl.formatMessage({ id: 'ops.update.checkRequestFailed' }, { reason: e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }) }));
    } finally {
      checkInFlight.current = false;
      setChecking(false);
    }
  }, [intl, message]);

  // 清理「更新完成」卡（m04956）：POST dismiss 把 success 段落回 idle，
  // 之后 load() 拉新状态——卡片持久消失，重开页面不再回显。清理失败静默
  // （Alert 自身已视觉关闭，重新进入页面时若仍在可再点 X）。
  const handleDismissDone = useCallback(async () => {
    try {
      await dismissUpdateDone();
    } catch {
      // 静默：台账写面失败下次 load 仍会回显，可重试
    }
    await load();
  }, []);

  const handleApply = useCallback(() => {
    modal.confirm({
      title: intl.formatMessage({ id: 'ops.update.confirmTitle' }),
      content: (
        <>
          {intl.formatMessage({ id: 'ops.update.confirmBody' })}
        </>
      ),
      okText: intl.formatMessage({ id: 'ops.update.startUpdate' }),
      cancelText: intl.formatMessage({ id: 'common.cancel' }),
      onOk: async () => {
        setApplying(true);
        try {
          await applyUpdate();
          message.success(intl.formatMessage({ id: 'ops.update.acceptQueued' }));
          await load();
        } catch (e) {
          if (e instanceof ApiError && e.code === 'update-locked') {
            message.warning(intl.formatMessage({ id: 'ops.update.alreadyRunning' }));
          } else {
            message.error(intl.formatMessage({ id: 'ops.update.acceptFailed' }, { reason: e instanceof ApiError ? e.message : intl.formatMessage({ id: 'ops.update.networkError' }) }));
          }
        } finally {
          setApplying(false);
        }
      },
    });
  }, [intl, modal, message, load]);

  if (loading && !data) {
    // 壳先出（add-dashboard-shell-first-loading 4.4 / D2）：面板级 Spin 退役
    // ——节标题与说明（分区框架）照常首帧渲染，检查卡内渲染共用静态骨架
    // （几何贴近终态 Descriptions 检查面）；数据到达后经既有 setState 原位填充
    return (
      <div data-testid="update-panel">
        <h3>{intl.formatMessage({ id: 'ops.update.sectionTitle' })}</h3>
        <Text type="secondary">{intl.formatMessage({ id: 'ops.update.sectionDesc' })}</Text>
        <Card style={{ marginTop: 12 }}>
          <PageSkeletonDescriptions rows={5} />
        </Card>
      </div>
    );
  }

  const fw = data?.framework ?? null;
  const plugins = data?.plugins ?? null;
  const apply = data?.apply ?? null;
  // 可更新判定含插件边（v0.2.18 用户实测反馈：框架最新但插件可更新时按钮
  // 被禁用、旁侧却显示插件「可更新 → v0.1.6」自相矛盾）。编排侧 is_newer
  // 硬门保证重复点击幂等（框架已最新时只走插件边）。
  const fwCanApply = fw?.form === 'artifact' && fw.update_available;
  const pluginsCanApply = Boolean(plugins?.update_available);
  const canApply = Boolean((fwCanApply || pluginsCanApply) && !applyActive);
  const renderApplyState = (a: UpdateApplyState | null | undefined) => {
    if (!a || a.phase === 'idle') return null;
    if (a.phase === 'success') {
      return (
        <Alert
          type="success"
          showIcon
          closable
          onClose={() => void handleDismissDone()}
          message={intl.formatMessage({ id: 'ops.update.done' }, { version: a.version ?? '' })}
          description={
            <>
              <div>{intl.formatMessage({ id: 'ops.update.rollbackKept' }, { dir: a.old_dir ? String(a.old_dir).split(/[\\/]/).pop() : '' })}</div>
              {a.plugins?.status === 'success' && (
                <div>{intl.formatMessage({ id: 'ops.update.pluginsUpdated' }, { version: a.plugins.version })}</div>
              )}
              {a.plugins?.desktop_rebind?.status === 'success' && (
                <div>{intl.formatMessage({ id: 'ops.update.desktopRebindDone' }, { version: a.plugins.desktop_rebind.version ?? '' })}</div>
              )}
              {a.plugins?.desktop_rebind?.status === 'failed' && (
                <div style={{ color: pal.warning }}>
                  {intl.formatMessage({ id: 'ops.update.desktopRebindFailSoft' }, { reason: a.plugins.desktop_rebind.detail ?? '' })}
                </div>
              )}
              {a.plugins?.status === 'skipped' && <div>{a.plugins.detail}</div>}
              {a.plugins_error && (
                <div style={{ color: pal.error }}>{intl.formatMessage({ id: 'ops.update.pluginsFailed' }, { err: a.plugins_error })}</div>
              )}
              {a.framework === 'skipped' && (
                <div>{intl.formatMessage({ id: 'ops.update.frameworkSkipped' }, { version: a.version ?? '' })}</div>
              )}
            </>
          }
          style={{ marginTop: 16 }}
        />
      );
    }
    if (a.phase === 'failed') {
      return (
        <Alert
          type="error"
          showIcon
          message={a.failed_stage
            ? intl.formatMessage({ id: 'ops.update.applyFailedStage' }, { stage: a.failed_stage })
            : intl.formatMessage({ id: 'ops.update.applyFailed' })}
          description={
            <>
              <div>{a.error}</div>
              {a.rollback && (
                <div>
                  {a.rollback_restored
                    ? intl.formatMessage({ id: 'ops.update.rollbackDone' })
                    : intl.formatMessage({ id: 'ops.update.rollbackIncomplete' })}
                </div>
              )}
              {a.plugins_error && <div>{intl.formatMessage({ id: 'ops.update.pluginsSide' }, { err: a.plugins_error })}</div>}
            </>
          }
          closable
          onClose={handleDismissDone}
          style={{ marginTop: 16 }}
        />
      );
    }
    // queued / running：阶段进度 + 下载字节进度条（progress 仅进行中由后端透出）
    const pg = data?.progress ?? null;
    const fmtMb = (n?: number | null) =>
      n == null ? '' : `${(n / 1024 / 1024).toFixed(1)} MB`;
    // 当前动作提示（m05097 用户反馈：下载完只见「更新进行中」无当前动作）：
    // stages 在各阶段完成时才落盘，按既定阶段序由已完成数推导当前阶段；
    // 首阶段（下载与校验）未落盘前同样显示为当前动作
    const stageIntl: Record<string, string> = {
      staging: 'ops.update.stage.staging',
      stop: 'ops.update.stage.stop',
      swap: 'ops.update.stage.swap',
      start: 'ops.update.stage.start',
      cleanup: 'ops.update.stage.cleanup',
    };
    const stageOrder = ['staging', 'stop', 'swap', 'start', 'cleanup'];
    const doneCount = (a.stages ?? []).filter((s) => s.ok).length;
    const currentStage = stageOrder[Math.min(doneCount, stageOrder.length - 1)];
    const stageLabel = (name: string) =>
      stageIntl[name]
        ? intl.formatMessage({ id: stageIntl[name] })
        : name;
    return (
      <Card size="small" style={{ marginTop: 16 }} title={
        <Space><Spin size="small" />{intl.formatMessage({ id: 'ops.update.running' }, { phase: intl.formatMessage({ id: a.phase === 'queued' ? 'ops.update.phase.queued' : 'ops.update.phase.running' }) })}</Space>
      }>
        {data?.apply_stale && (
          <Alert
            type="warning"
            showIcon
            message={intl.formatMessage({ id: 'ops.update.staleHint' })}
            style={{ marginBottom: 16 }}
            data-testid="update-apply-stale"
          />
        )}
        {pg && (
          <div style={{ marginBottom: 16 }} data-testid="update-download-progress">
            <Progress
              percent={pg.percent ?? 0}
              status="active"
              size="small"
            />
            <Text type="secondary" style={{ fontSize: 12 }}>
              {pg.stage === 'verify'
                ? intl.formatMessage({ id: 'ops.update.verifying' }, { asset: pg.asset })
                : intl.formatMessage({ id: 'ops.update.downloading' }, {
                  asset: pg.asset,
                  done: fmtMb(pg.downloaded),
                  total: pg.total != null ? fmtMb(pg.total) : '?',
                  percent: pg.percent != null ? pg.percent : '--',
                })}
            </Text>
          </div>
        )}
        <Text type="secondary" style={{ marginBottom: 8, display: 'block' }}>
          {intl.formatMessage(
            { id: 'ops.update.stage.current' },
            { label: intl.formatMessage({ id: stageIntl[currentStage] }) })}
        </Text>
        <Timeline
          items={(a.stages ?? []).map((s) => ({
            color: s.ok ? 'green' : 'red',
            children: (
              <>
                <Typography.Text strong>{stageLabel(s.stage)}</Typography.Text>
                {s.detail && (
                  <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }} ellipsis>
                    {s.detail}
                  </Typography.Paragraph>
                )}
              </>
            ),
          }))}
        />
      </Card>
    );
  };

  return (
    <div data-testid="update-panel">
      {/* 设置页面板同构（MiscSettingsPanel 先例）：h3 节标题 + 次要说明置于
          卡外，内容收纳进 Card——原运维页裸排布局（Alert/Descriptions 直接铺
          页面）迁入设置页后按同域口径收拢；apply 编排状态（成功/失败 Alert、
          进行中 Timeline 卡）置于检查卡**上方**（m04956：完成卡在检查卡上，
          先看到上次结果再看检查面；成功卡带清理 X） */}
      <h3>{intl.formatMessage({ id: 'ops.update.sectionTitle' })}</h3>
      <Text type="secondary">{intl.formatMessage({ id: 'ops.update.sectionDesc' })}</Text>
      {renderApplyState(apply)}
      <Card style={{ marginTop: 12 }}>
        {loadError ? (
          <Alert
            type="error"
            showIcon
            message={intl.formatMessage({ id: 'ops.update.statusLoadFailed' })}
            description={intl.formatMessage({ id: 'ops.update.statusLoadFailedHint' })}
            action={
              <Button size="small" onClick={() => void load()}>
                {intl.formatMessage({ id: 'ops.update.statusLoadRetry' })}
              </Button>
            }
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {/* 首载失败态不再并列渲染「从未执行过检查」（code-review item
            23b16d197058）：loadError Alert 已明示加载失败，info 空态提示与之
            矛盾，用户无法判断该信哪条 */}
        {!loadError && !data?.checked ? (
          <Alert
            type="info"
            showIcon
            message={intl.formatMessage({ id: 'ops.update.neverChecked' })}
            description={intl.formatMessage({ id: 'ops.update.neverCheckedHint' })}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {fw?.form === 'source' ? (
          <Alert
            type="info"
            showIcon
            message={intl.formatMessage({ id: 'ops.update.sourceFormBanner' })}
            description={intl.formatMessage({ id: 'ops.update.sourceFormHint' })}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {data?.last_error ? (
          <Alert
            type="warning"
            showIcon
            message={intl.formatMessage({ id: 'ops.update.lastCheckFailed' })}
            description={data.last_error}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        {/* 首载失败态无任何数据（code-review item 23b16d197058）：全「—」的
            空值 Descriptions 与错误 Alert 并列同为误导，一并跳过；已有数据
            （含轮询失败保留旧数据）不受影响照常渲染 */}
        {(!loadError || data) && (
          <Descriptions
            size="small"
            column={isMobile ? 1 : 2}
            bordered
            items={[
              {
                key: 'fw', label: intl.formatMessage({ id: 'ops.update.fwLabel' }),
                children: (
                  <Space wrap>
                    <Typography.Text strong>{fw?.local_version ?? '—'}</Typography.Text>
                    {fw?.remote_version && <span>← {fw.remote_version}</span>}
                    {formTag(fw?.form)}
                    {availabilityTag(fw)}
                  </Space>
                ),
              },
              {
                key: 'plugins', label: intl.formatMessage({ id: 'ops.update.pluginsLabel' }),
                children: (
                  <Space wrap>
                    <Typography.Text strong>{plugins?.local_version ?? '—'}</Typography.Text>
                    {plugins?.remote_version && <span>← {plugins.remote_version}</span>}
                    {formTag(plugins?.form)}
                    {availabilityTag(plugins)}
                    {fw?.form === 'source' && plugins?.form !== 'source'
                      && plugins?.update_available && plugins?.remote_version && (
                      // source 框架形态下「一键更新」不渲染（apply 编排对 source
                      // 形态框架边硬失败收口），插件可更新标签旁补手动更新指引，
                      // 消除「显示可更新却无处可更」死角（code-review 1daf10db557f）
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {intl.formatMessage({ id: 'ops.update.pluginManualHint' })}
                      </Typography.Text>
                    )}
                  </Space>
                ),
              },
              {
                key: 'last_check', label: intl.formatMessage({ id: 'ops.update.lastCheck' }),
                children: fmtTs(data?.last_check_at ?? null),
              },
              {
                key: 'next', label: intl.formatMessage({ id: 'ops.update.autoCheck' }),
                // 禁用态判定优先 mirror 读侧（开关切换即时回显）；mirror 读侧
                // 失败（mirrorData null）回退 status 返回体的 enabled 实际配置
                //（code-review 4863dab23225：原以 mirrorData 加载成功为唯一
                // 判据，读侧静默失败时 enabled=false 会误显示「已启用」）
                children: !(mirrorData ? mirrorData.enabled : (data?.enabled ?? true))
                  ? intl.formatMessage({ id: 'ops.update.scheduleDisabled' })
                  : data?.next_check_after
                    ? intl.formatMessage({ id: 'ops.update.backoffNext' }, { time: fmtTs(data.next_check_after) })
                    : intl.formatMessage({ id: 'ops.update.scheduleEnabled' }),
              },
            ]}
          />
        )}
        {/* desktop profile 插件待手动更新提示（design D6：编排不自动改写
            desktop profile——Electron 桌面版专属管理；v0.2.18 用户实测反馈
            补页面级指引，消除「已更新至」与表格「可更新」的视角矛盾。
            v0.2.20：挂接动作一键化——显式点击触发引擎 rebind（改 link +
            pnpm install + exports 校验），不再要求 CLI 手工装配） */}
        {/* 下载源自选（2026-11-28 用户指令）：官方/镜像预设 Radio + 自定义
            输入。只读侧失败不渲染本区（mirrorData null）；保存写用户级
            config.yaml 的 update.mirror，对下一次「一键更新」即时生效 */}
        {mirrorData && (
          <div style={{ marginTop: 16 }}>
            {/* 代理区（add-update-proxy：置于「下载源」标题上方）——检查 =
                测输入框草稿（服务端不落盘），通过即保存生效并重拉读侧；
                失败只回显原因。已保存代理时旁出「清除」小按钮（写空串） */}
            <Typography.Text strong>
              {intl.formatMessage({ id: 'ops.update.proxy.title' })}
            </Typography.Text>
            <Typography.Text
              type="secondary"
              style={{ display: 'block', marginTop: 4, fontSize: 12 }}
            >
              {intl.formatMessage({ id: 'ops.update.proxy.desc' })}
            </Typography.Text>
            {/* 行容器用普通 flex div 而非 antd Space：Space 的 .ant-space-item
                包裹层自撑内容宽（min-width:auto），Input 的 maxWidth:'100%'
                以 item 宽为基准解析而失效——窄屏（<768px）输入框恒 360px
                越界（真机 playwright 量测抓出）。普通 flex 子元素的百分比
                maxWidth 以行容器内容盒为基准，窄屏正确收缩到不越界。 */}
            <div
              style={{
                marginTop: 8,
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                gap: 8,
                maxWidth: '100%',
              }}
            >
              <Input
                data-testid="update-proxy-input"
                value={proxyDraft}
                onChange={(e) => setProxyDraft(e.target.value)}
                placeholder={intl.formatMessage({ id: 'ops.update.proxy.placeholder' })}
                style={{ width: 360, maxWidth: '100%' }}
                disabled={proxyChecking}
              />
              <Button
                data-testid="update-proxy-check-btn"
                loading={proxyChecking}
                disabled={!proxyDraft.trim()}
                onClick={() => void handleProxyCheck()}
              >
                {intl.formatMessage({ id: 'ops.update.proxy.check' })}
              </Button>
              {mirrorData.proxy && (
                <Button
                  type="link"
                  data-testid="update-proxy-clear-btn"
                  disabled={proxyChecking}
                  onClick={handleProxyClear}
                >
                  {intl.formatMessage({ id: 'ops.update.proxy.clear' })}
                </Button>
              )}
            </div>
            <Typography.Text strong style={{ display: 'block', marginTop: 12 }}>
              {intl.formatMessage({ id: 'ops.update.mirror.title' })}
            </Typography.Text>
            <div style={{ marginTop: 8 }}>
              <Radio.Group
                value={mirrorRadio}
                disabled={mirrorSaving}
                onChange={(e) => {
                  const id = String(e.target.value);
                  if (id === 'custom') {
                    setCustomDraft(mirrorData.mirror);
                    setCustomActive(true);
                    return; // 自定义不即存，待「保存」按钮
                  }
                  setCustomActive(false);
                  const preset = mirrorData.presets.find((p) => p.id === id);
                  if (preset) void applyMirror(preset.url);
                }}
              >
                <Space wrap size={16}>
                  {mirrorData.presets.map((p) => (
                    <Radio key={p.id} value={p.id}>
                      {MIRROR_LABEL[p.id]
                        ? intl.formatMessage({ id: MIRROR_LABEL[p.id] })
                        : p.id /* 未知预设 id 回退原始 id，不冒充「自定义」标签 */}
                    </Radio>
                  ))}
                  <Radio value="custom">
                    {intl.formatMessage({ id: 'ops.update.mirror.preset.custom' })}
                  </Radio>
                </Space>
              </Radio.Group>
              {mirrorRadio === 'custom' && (
                <Space style={{ marginTop: 8, display: 'flex' }} wrap>
                  <Input
                    value={customDraft}
                    onChange={(e) => setCustomDraft(e.target.value)}
                    placeholder="https://<mirror>/https://github.com"
                    style={{ width: 360, maxWidth: '100%' }}
                    disabled={mirrorSaving}
                  />
                  <Button
                    loading={mirrorSaving}
                    onClick={saveCustomMirror}
                  >
                    {intl.formatMessage({ id: 'ops.update.mirror.save' })}
                  </Button>
                </Space>
              )}
            </div>
            {/* 自动检查开关（2026-11-30 用户反馈：下载源区后需要开关；
                保存即生效，engine 周期检查每轮编排受理时读配置） */}
            <div style={{ marginTop: 12, display: 'flex', alignItems: 'center', gap: 8 }}>
              <Switch
                checked={mirrorData.enabled}
                loading={autoSaving}
                onChange={(v) => void applyAutoCheck(v)}
              />
              <Typography.Text>
                {intl.formatMessage({ id: 'ops.update.autoCheck' })}
              </Typography.Text>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {mirrorData.enabled
                  ? intl.formatMessage({ id: 'ops.update.scheduleEnabled' })
                  : intl.formatMessage({ id: 'ops.update.scheduleDisabled' })}
              </Typography.Text>
            </div>
            <Typography.Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12 }}>
              {intl.formatMessage({ id: 'ops.update.mirror.desc' })}
            </Typography.Text>
          </div>
        )}
        <Space
          // 2026-11-28 批注 round 2（uidebug dashboard 会话 #1）：动作行靠右
          // 对齐——Space 默认 inline-flex 收缩贴左，改块级 flex + flex-end
          // 把「立即检查」等动作推到面板右缘（与台账/表格动作惯例一致）。
          style={{ marginTop: 16, display: 'flex', justifyContent: 'flex-end' }}
          wrap
        >
          <Button onClick={() => void handleCheck()} loading={checking}>
            {intl.formatMessage({ id: 'ops.update.checkNow' })}
          </Button>
          {fw?.form === 'artifact' && (
            <Button
              type="primary"
              data-testid="update-apply-btn"
              disabled={!canApply}
              loading={applying}
              onClick={handleApply}
            >
              {intl.formatMessage({ id: 'ops.update.applyNow' })}
            </Button>
          )}
          {fw?.form === 'artifact' && !fwCanApply && !pluginsCanApply && (
            <Typography.Text type="secondary">{intl.formatMessage({ id: 'ops.update.upToDateNoApply' })}</Typography.Text>
          )}
        </Space>
      </Card>
    </div>
  );
}
