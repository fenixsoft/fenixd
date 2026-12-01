// hostChannel.ts — 嵌入态 host→iframe postMessage 广播通道共享骨架
// （themeChannel.ts / localeChannel.ts 单源收敛：两通道原先各自维护逐行同构
// 的事件校验链与监听骨架，origin 校验 / disposer 语义演进时须双点人肉同步，
// 今收敛为本单源，code-review 8b6dddf2134d / e5f2b4892e2a）。
//
// 监听骨架四层校验（任一不满足静默忽略、不报错）：event.source ===
// window.parent + event.origin === 本页 origin + kind 先行匹配（opts.kind，
// 各通道白名单常量）+ 消息全量校验（opts.validate，各通道 isValid*Message
// 承担 kind 白名单 + 值域）。origin 层依据：嵌入宿主经同源前缀反代与 iframe
// 同 origin（embedBridge.ts 安全口径同款），跨 origin 页面直开 embed=1 的
// 宿主广播一律拒绝。
// 独立访问零监听（即返 noop disposer）；监听器经返回的 disposer 随 React
// 生命周期对称清理。

import { isEmbedMode } from './embedMount.ts';

/** 事件校验（source 层）：非父窗口来源（同页 iframe 嵌套、其它窗口伪造）
 * 一律忽略。注意：window.parent 恒存在（顶层文档 parent === window），
 * 顶层自发消息可过本层，该情形实际由 startHostChannel 的 isEmbedMode
 * 门控排除——embed=1 仅宿主 iframe 深链携带，顶层直开通常不带（本层
 * 不构成对该情形的防线，勿据此推断校验链强度）。 */
export function isFromParentWindow(event: MessageEvent): boolean {
  return event.source === (globalThis as unknown as { window?: Window }).window?.parent;
}

/** 事件校验（origin 层）：宿主 origin 白名单 = 本页 origin——嵌入宿主经同源
 * 前缀反代与 iframe 同 origin（embedBridge.ts 安全口径同款），合法广播的
 * event.origin 恒等本页 origin；跨 origin 页面直开 embed=1 的宿主脚本广播
 * 一律拒绝。本页 origin 不可知时（node 直载测试环境无 location，readSearch
 * 同款防御式取值）该层不生效——真实浏览器 location.origin 恒为字符串，
 * 本层恒生效。 */
export function isFromSelfOrigin(event: MessageEvent): boolean {
  const selfOrigin = (globalThis as unknown as { location?: { origin?: string } }).location?.origin;
  if (typeof selfOrigin !== 'string') return true;
  return event.origin === selfOrigin;
}

/** 启动宿主广播监听（themeChannel / localeChannel 共享骨架）：embed=1 时挂
 * window message 监听（校验链见文件头），返回 disposer（拆监听）；独立访问 /
 * 非 DOM 环境（node 测试直载）不监听，返回 noop。注：嵌入态与否以启动时刻
 * embedMount 判定为准（文档生命周期常量）。 */
export function startHostChannel<T>(opts: {
  /** 通道 kind 白名单常量（先行匹配的路由过滤；权威的 kind 白名单 + 值域
   * 校验由 validate 承担，本字段仅先行短路明确异 kind 的广播）。 */
  kind: string;
  /** 消息全量校验（各通道 isValid*Message：kind 白名单 + 值域）。 */
  validate: (data: unknown) => data is T;
  /** 校验通过后的宿主档应用（applyHostTheme / applyHostLocale）。 */
  apply: (msg: T) => void;
}): () => void {
  const w = globalThis as unknown as {
    window?: {
      addEventListener?: (type: 'message', listener: (event: MessageEvent) => void) => void;
      removeEventListener?: (type: 'message', listener: (event: MessageEvent) => void) => void;
    };
  };
  if (!isEmbedMode() || typeof w.window?.addEventListener !== 'function') {
    return () => {};
  }
  const handler = (event: MessageEvent): void => {
    if (!isFromParentWindow(event)) return;
    if (!isFromSelfOrigin(event)) return;
    if ((event.data as { kind?: unknown } | null | undefined)?.kind !== opts.kind) return;
    if (!opts.validate(event.data)) return;
    opts.apply(event.data);
  };
  w.window!.addEventListener('message', handler);
  return () => {
    w.window?.removeEventListener?.('message', handler);
  };
}
