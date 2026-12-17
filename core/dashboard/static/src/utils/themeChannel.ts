// themeChannel.ts — 嵌入态主题 postMessage 通道（dashboard-dark-theme 2.2 /
// design.md D4 实时层）。
//
// host→iframe 单向广播：消息形状 `{ kind:'fenix-dashboard:theme',
// theme:'dark'|'light' }`。kind 命名空间沿用既有 iframe 集成消息
// `fenix-dashboard:*`（embedBridge.ts HOST_NEW_SESSION_KIND =
// 'fenix-dashboard:new-session' 先例）；按双仓镜像值纪律，桥接侧
// （dsh-plugins fenix-dsh-dashboard-bridge，独立立项 add-bridge-theme-channel）
// 常量字面量 MUST 与 THEME_MESSAGE_KIND 逐字节一致。
//
// 事件校验链与监听骨架由 utils/hostChannel.ts 单源承担（localeChannel.ts 同款
// 收敛，本文件不再维护逐行同构副本）：四层校验（任一不满足静默忽略、不报错）
// event.source === window.parent + event.origin === 本页 origin + kind 白名单
// + theme 值域。origin 层依据：嵌入宿主经同源前缀反代与 iframe 同 origin
// （embedBridge.ts 安全口径同款），跨 origin 页面直开 embed=1 的宿主广播一律
// 拒绝。
// 校验通过交 utils/themePreference.applyHostTheme 应用宿主档（嵌入态才生效，
// 不读写 localStorage——宿主优先且不污染独立偏好）。
//
// 独立访问零监听（startThemeChannel 即返 noop disposer）；监听器经返回的
// disposer 随 React 生命周期对称清理。

import { startHostChannel } from './hostChannel.ts';
import { applyHostTheme } from './themePreference.ts';

/** 主题广播消息 kind（双仓镜像值：桥接侧字面量与本值逐字节一致）。 */
export const THEME_MESSAGE_KIND = 'fenix-dashboard:theme';

export interface ThemeMessage {
  // [fenix-ignore:b3a6807ed715] 同族 kind 风格统一属跨仓协议演进：fenix-locale 为双仓镜像值（dsh-plugins 桥接侧逐字节一致），须待协议演进时双侧同步改，本仓单侧不修
  kind: typeof THEME_MESSAGE_KIND;
  theme: 'dark' | 'light';
}

/** kind 白名单 + theme 值域校验（kind 不符或 theme 出域即 false）。 */
export function isValidThemeMessage(data: unknown): data is ThemeMessage {
  if (typeof data !== 'object' || data === null) return false;
  const d = data as { kind?: unknown; theme?: unknown };
  return d.kind === THEME_MESSAGE_KIND && (d.theme === 'dark' || d.theme === 'light');
}

/** 启动宿主主题监听：embed=1 时挂 window message 监听（校验链见文件头，骨架
 * 见 utils/hostChannel.ts），返回 disposer（拆监听）；独立访问 / 非 DOM 环境
 * （node 测试直载）不监听，返回 noop。注：嵌入态与否以启动时刻 embedMount
 * 判定为准（文档生命周期常量，与 PageTitleBar 壳位判定同口径）。 */
export function startThemeChannel(): () => void {
  return startHostChannel<ThemeMessage>({
    kind: THEME_MESSAGE_KIND,
    validate: isValidThemeMessage,
    apply: (msg) => applyHostTheme(msg.theme),
  });
}
