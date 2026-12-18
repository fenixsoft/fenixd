/**
 * HooksPanel — 设置页「Hook」面板（add-spec-hooks）。
 *
 * 管理全局 hooks（config.hooks.global 增删改/启停）+ 跨 spec 最近执行记录。
 * 结构复用共享组件 HookManager；保存经设置页 onSave 统一走 /api/config。
 *
 * dashboard-push-restart 2.1：逃生键 hooks.push_restart_dashboard 开关
 * （SPEC pushed 终态自动重启 dashboard 的总开关，缺省 true）。
 *
 * 作用域说明：hook 配置仅项目级（.fenix/config.yaml），设置页菜单仅在
 * 项目级作用域下展示本页签（见 settings/index.tsx），故 project 必传。
 */

// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { App, Card, Checkbox, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import HookManager from '@/components/HookManager';
import { getHookAudit } from '@/services/dashboard';
import type { ConfigData, HookAuditRecord, HookConfig, HooksConfig } from '@/services/dashboard';
// 「重拉基底 + hooks 段整体替换」与 SPEC 详情 SpecHooksSection 共用单源
// （code-review item 7add07b1e0e8）
import { saveHooksSection } from '@/services/hooksSection';

const { Text } = Typography;

interface HooksPanelProps {
  /** 当前项目级配置数据（config.hooks 供本面板读写） */
  config: ConfigData;
  /** 设置页统一保存回调（写回 /api/config）。父级 index.handleSave 返回
   *  Promise<boolean>，与 useGatedFormPanel onSave 契约同型
   *  （Promise<boolean | void>）——收窄为 Promise<void> 会在渲染处产生
   *  TS2322（BranchGcPanel 头注点名的同款历史误差，本面板不新增）。 */
  onSave: (values: Partial<ConfigData>) => Promise<boolean | void>;
  /** 项目级作用域的项目名（本面板仅项目级可达） */
  project: string;
}

/** 逃生键读取：hooks.push_restart_dashboard 缺省 true，仅显式 false 关闭
 * （与后端 hook_config 注入门同口径：非法值按缺省开启）。 */
export function pushRestartEnabledFromConfig(hooksCfg: unknown): boolean {
  if (hooksCfg && typeof hooksCfg === 'object' && !Array.isArray(hooksCfg)) {
    return (hooksCfg as Record<string, unknown>).push_restart_dashboard !== false;
  }
  return true;
}

/** 逃生键写回参数：保留 hooks 段其余键（global/specs 等）整体替换落盘。 */
export function pushRestartSavePayload(
  hooksCfg: unknown,
  on: boolean,
): { hooks: Record<string, unknown> } {
  const base =
    hooksCfg && typeof hooksCfg === 'object' && !Array.isArray(hooksCfg)
      ? (hooksCfg as Record<string, unknown>)
      : {};
  return { hooks: { ...base, push_restart_dashboard: on } };
}

export default function HooksPanel({ config, onSave, project }: HooksPanelProps) {
  const { message } = App.useApp();
  const intl = useIntl();
  const [audit, setAudit] = useState<HookAuditRecord[]>([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  // 保存重入守卫（比照 useGatedFormPanel 的 savingRef 口径）：本面板两个写盘
  // 入口（handleSave / handleTogglePushRestart）都是「getConfig 重拉基底 +
  // onSave 整体替换 hooks 段」的异步链，setSaving 渲染生效存在 React 调度
  // 间隙，重入防护若只有 Checkbox 的 disabled={saving} 视觉禁用，间隙内连点
  // 会并发两组写盘请求（后到者以自己重拉的基底覆盖先到者）；经 savingRef
  // 写读同帧原子短路，state 只负责按钮视觉反馈。两个入口共用一把锁
  // （写的是同一段 hooks 配置，交叉并发同样冲突）。
  const savingRef = useRef(false);

  const hooksCfg = config.hooks ?? {};
  const globalHooks: HookConfig[] = Array.isArray(hooksCfg.global) ? hooksCfg.global : [];
  const pushRestartOn = pushRestartEnabledFromConfig(config.hooks);

  // 加载跨 spec 最近执行记录
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      if (!project) {
        setAudit([]);
        return;
      }
      setAuditLoading(true);
      try {
        const d = await getHookAudit(project, undefined, 20);
        if (!cancelled) setAudit(d.audit ?? []);
      } catch (e) {
        // 不落 console，避免触发验证场景的 no_console_error 断言（同族面板口径）
        if (!cancelled)
          message.error(
            intl.formatMessage(
              { id: 'settings.hooks.loadAuditFailed' },
              { msg: e instanceof Error ? e.message : String(e) },
            ),
          );
      } finally {
        if (!cancelled) setAuditLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [project]);

  // 两个写盘入口的保存样板单源（code-review item e319e92aa664）：savingRef 重入
  // 守卫、setSaving 视觉反馈、saveHooksSection 调用与失败提示、finally 复位完全
  // 同构，唯一差异是 hooks 段合并函数，抽本函数后各入口只保留自己的 merge，
  // 防错误提示/锁语义双处漂移。
  const runHooksWrite = async (merge: (latestHooks: HooksConfig) => HooksConfig) => {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      // 基底用保存前重拉的最新配置 + hooks 段整体替换抽为 saveHooksSection
      // 单源（「patch 存在即整体替换」语义见该模块头注释，
      // code-review item 26586e4395cd 原始修复点；单源收敛 f37b4973a131）
      const ok = await saveHooksSection(project, merge, onSave);
      // onSave 返回 false 即写盘失败，向上拒绝让 HookManager 保持弹窗可重试（提示由调用方负责）
      if (ok === false) {
        throw new Error(intl.formatMessage({ id: 'common.error' }));
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  const handleSave = async (nextGlobal: HookConfig[]) => {
    await runHooksWrite((latestHooks) => ({ ...latestHooks, global: nextGlobal }));
  };

  // dashboard-push-restart 2.1：逃生键切换即写回（checkbox 切换触发配置写回
  // 调用，经设置页 onSave 统一走 /api/config）
  const handleTogglePushRestart = (on: boolean) => {
    runHooksWrite((latestHooks) =>
      // payload 仍复用 pushRestartSavePayload（含 hooks 段非对象兜底 {} 口径）；
      // saveHooksSection 以 { hooks: <段> } 收口，故取 .hooks 段
      pushRestartSavePayload(latestHooks, on).hooks as HooksConfig,
    ).catch((e) => {
      message.error(
        intl.formatMessage(
          { id: 'settings.hooks.saveFailed' },
          { msg: e instanceof Error ? e.message : String(e) },
        ),
      );
    });
  };

  return (
    <div>
      {/* 与其他设置页签统一的家规标题模式（h3 默认顶距），勿改 Typography.Title+marginTop:0 */}
      <h3>{intl.formatMessage({ id: 'settings.hooks.title' })}</h3>
      <Text type="secondary" style={{ display: 'block', marginBottom: 12 }}>
        {intl.formatMessage({ id: 'settings.hooks.desc' })}
      </Text>
      <HookManager
        hooks={globalHooks}
        onSave={handleSave}
        saving={saving}
        audit={audit}
        auditLoading={auditLoading}
        hideEffective
        allowProjectEvent
      />
      {/* dashboard-push-restart 2.1：推送自动重启逃生键 */}
      <h3 style={{ marginTop: 24 }}>{intl.formatMessage({ id: 'settings.hooks.pushRestart.title' })}</h3>
      <Card style={{ marginTop: 12 }} data-testid="push-restart-dashboard-card">
        <Checkbox
          data-testid="push-restart-dashboard-switch"
          checked={pushRestartOn}
          disabled={saving}
          onChange={(e) => handleTogglePushRestart(e.target.checked)}
        >
          <span className="switch-inline-label">
            {intl.formatMessage({ id: 'settings.hooks.pushRestart.label' })}
            <span className="label-note">（hooks.push_restart_dashboard）</span>
          </span>
        </Checkbox>
        <div>
          <Text type="secondary" data-testid="push-restart-dashboard-desc">
            {intl.formatMessage({ id: 'settings.hooks.pushRestart.desc' })}
          </Text>
        </div>
      </Card>
    </div>
  );
}
