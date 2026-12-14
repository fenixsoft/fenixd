// ivViewerKind.ts — 集成验证实况文案键映射纯函数（add-iv-workstation-flavors 2.3）。
//
// 观察面只消费两类输入：summary 端点的 viewer_kind（vnc | terminal）与轮次
// flavor。组件内不做条件文案拼接，统一经本文件取 i18n 键（双语成对登记于
// locales/zh-CN.ts 与 en-US.ts），终端形态不出现任何 VNC 专属措辞。
//
// 形态值域（IvFlavor / IV_FLAVOR_VALUES）以 ivFlavor.ts 为单一真相源，本文件
// 不自持副本：新增形态漏改文案表会在 FLAVOR_LABEL_KEYS 的 satisfies 穷举检查
// 处编译报错，不再静默回退 windows。
//
// 纯函数、无 React 依赖，便于 esbuild + node 直接执行单测。
import { IV_FLAVOR_VALUES, type IvFlavor } from './ivFlavor.ts';

export type { IvFlavor };

export type IvViewerKind = 'vnc' | 'terminal';

// 文案键编译期穷举锁定到 IvFlavor 值域（先例：services/dashboard.ts 的
// satisfies Record<ListStatus, …>）——新增形态未登记文案时此处编译失败。
const FLAVOR_LABEL_KEYS = {
  windows: 'projects.iv.flavor.windows',
  'windows-ssh': 'projects.iv.flavor.windows-ssh',
  'linux-ssh': 'projects.iv.flavor.linux-ssh',
  android: 'projects.iv.flavor.android',
} satisfies Record<IvFlavor, string>;

export function isIvViewerKind(value: unknown): value is IvViewerKind {
  return value === 'vnc' || value === 'terminal';
}

/** 形态值归一：合法值原样、缺失/非法回退 windows（旧台账缺字段语义）。 */
export function normalizeIvFlavor(value: unknown): IvFlavor {
  return typeof value === 'string' && (IV_FLAVOR_VALUES as readonly string[]).includes(value)
    ? (value as IvFlavor)
    : 'windows';
}

/** 形态显示名 i18n 键（节点 meta / 选择器选项共用）。 */
export function ivFlavorLabelKey(value: unknown): string {
  return FLAVOR_LABEL_KEYS[normalizeIvFlavor(value)];
}

/** 形态 → 实况类型（SSH 形态为只读终端，其余为 noVNC 画面）。 */
export function viewerKindFromFlavor(value: unknown): IvViewerKind {
  const flavor = normalizeIvFlavor(value);
  return flavor === 'windows-ssh' || flavor === 'linux-ssh' ? 'terminal' : 'vnc';
}

/** 端点 viewer_kind 优先；summary 未命中（终态轮端点已销毁等）回退形态推导。 */
export function resolveViewerKind(
  endpointViewerKind: unknown,
  flavor: unknown,
): IvViewerKind {
  return isIvViewerKind(endpointViewerKind)
    ? endpointViewerKind
    : viewerKindFromFlavor(flavor);
}

/** 实况标题键（入口卡 / 内嵌帧标题 / 弹出窗口语义）：桌面实况 / Android 画面 / 终端实况。 */
export function ivLiveTitleKey(kind: IvViewerKind, flavor: unknown): string {
  if (kind === 'terminal') return 'projects.iv.live.terminal';
  return normalizeIvFlavor(flavor) === 'android'
    ? 'projects.iv.live.android'
    : 'projects.iv.live.desktop';
}

/** 内嵌实况提示键（终端形态不含 noVNC / 桌面措辞）。 */
export function ivEmbeddedHintKey(kind: IvViewerKind, flavor: unknown): string {
  if (kind === 'terminal') return 'projects.iv.hint.terminal';
  return normalizeIvFlavor(flavor) === 'android'
    ? 'projects.iv.hint.android'
    : 'projects.iv.hint.desktop';
}

/** 活跃轮时间轴节点提示键：终端形态措辞独立，不用 VNC 字样。 */
export function ivTimelineHintKey(kind: IvViewerKind): string {
  return kind === 'terminal'
    ? 'projects.timeline.iv.viewHintTerminal'
    : 'projects.timeline.iv.viewHint';
}
