// localeChannel.ts — 嵌入态语言 postMessage 通道（i18n 宿主跟随轮）。
//
// host→iframe 单向广播：消息形状 `{ kind:'fenix-locale',
// locale:'zh-CN'|'en-US' }`。kind 命名空间沿用既有 iframe 集成消息
// `fenix-dashboard:*` 同款 `fenix-locale` 短形；事件校验链与监听骨架由
// utils/hostChannel.ts 单源承担（dashboard-dark-theme 2.2 themeChannel 先例
// 的同款收敛，两通道不再各自维护逐行同构副本）。按双仓镜像值纪律，桥接侧
// （dsh-plugins fenix-dsh-dashboard-bridge localeFollow.ts）常量字面量
// MUST 与 LOCALE_MESSAGE_KIND 逐字节一致。
//
// iframe 侧四层校验（hostChannel.ts 骨架，任一不满足静默忽略、不报错）：
// event.source === window.parent + event.origin === 本页 origin + kind 白名单
// + locale 值域。origin 层依据：嵌入宿主经同源前缀反代与 iframe 同 origin
// （embedBridge.ts 安全口径同款），跨 origin 页面直开 embed=1 的宿主广播
// 一律拒绝。
// 校验通过交 utils/localePreference.applyHostLocale 应用宿主档（嵌入态才
// 生效，不读写 localStorage——宿主优先且不污染独立偏好）。
//
// 独立访问零监听（startLocaleChannel 即返 noop disposer）；监听器经返回的
// disposer 随 React 生命周期对称清理。
//
// 宿主侧语言快照形状：dsh-client-locale LocaleRuntime getSnapshot().active
// （'zh'|'en'）——桥接侧映射为 fenix 档（zh→zh-CN、en→en-US）后广播，本侧
// 白名单与本地偏好档同值域，零映射负担。

import { startHostChannel } from './hostChannel.ts';
import { applyHostLocale } from './localePreference.ts';

// [fenix-ignore:b3a6807ed715] kind 短形为双仓镜像冻结契约（dsh-plugins 桥接侧同钉 fenix-locale），本仓单侧改命名空间形会静默断连，须两仓协调演进
/** 语言广播消息 kind（双仓镜像值：桥接侧字面量与本值逐字节一致）。 */
export const LOCALE_MESSAGE_KIND = 'fenix-locale';

export interface LocaleMessage {
  kind: typeof LOCALE_MESSAGE_KIND;
  locale: 'zh-CN' | 'en-US';
}

/** kind 白名单 + locale 值域校验（kind 不符或 locale 出域即 false）。 */
export function isValidLocaleMessage(data: unknown): data is LocaleMessage {
  if (typeof data !== 'object' || data === null) return false;
  const d = data as { kind?: unknown; locale?: unknown };
  return d.kind === LOCALE_MESSAGE_KIND && (d.locale === 'zh-CN' || d.locale === 'en-US');
}

/** 启动宿主语言监听：embed=1 时挂 window message 监听（校验链见文件头，骨架
 * 见 utils/hostChannel.ts），返回 disposer（拆监听）；独立访问 / 非 DOM 环境
 * （node 测试直载）不监听，返回 noop。注：嵌入态与否以启动时刻 embedMount
 * 判定为准（themeChannel 同口径）。 */
export function startLocaleChannel(): () => void {
  return startHostChannel<LocaleMessage>({
    kind: LOCALE_MESSAGE_KIND,
    validate: isValidLocaleMessage,
    apply: (msg) => applyHostLocale(msg.locale),
  });
}
