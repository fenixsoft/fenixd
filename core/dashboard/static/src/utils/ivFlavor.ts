// ivFlavor.ts — 集成验证工位形态选项推导（add-iv-workstation-flavors 2.2）。
//
// 确认层（详情页「发起集成验证」与轮次弹窗「重新发起」共用）的可用形态 =
// {windows} ∪ {/api/playgroup/summary 的 capabilities 中为真的形态键}：
// capabilities.windows_ssh → windows-ssh、linux_ssh → linux-ssh、
// android → android。展示名/文案键映射属 ivViewerKind.ts（同族纯函数，
// 复用本文件导出的 IvFlavor / IV_FLAVOR_VALUES 单一值域，不自持副本），
// 本文件只做选项与缺省选中推导。
//
// 纯函数、无 React 依赖，便于 esbuild + node 直接执行单测。
export const IV_FLAVOR_VALUES = ['windows', 'windows-ssh', 'linux-ssh', 'android'] as const;
export type IvFlavor = (typeof IV_FLAVOR_VALUES)[number];

// 能力键 → 形态（顺序即选择器选项顺序，windows 恒在首位另行追加）
const FLAVOR_CAPABILITIES: ReadonlyArray<{ flavor: IvFlavor; capability: string }> = [
  { flavor: 'windows-ssh', capability: 'windows_ssh' },
  { flavor: 'linux-ssh', capability: 'linux_ssh' },
  { flavor: 'android', capability: 'android' },
];

export function isIvFlavor(value: unknown): value is IvFlavor {
  return typeof value === 'string' && (IV_FLAVOR_VALUES as readonly string[]).includes(value);
}

/** capabilities → 可用形态选项；windows 恒可用，能力键为真才追加新形态。 */
export function ivFlavorOptions(
  capabilities: Record<string, boolean> | null | undefined,
): IvFlavor[] {
  const options: IvFlavor[] = ['windows'];
  if (capabilities && typeof capabilities === 'object') {
    for (const { flavor, capability } of FLAVOR_CAPABILITIES) {
      if (capabilities[capability] === true) options.push(flavor);
    }
  }
  return options;
}

/** 缺省选中：配置值在可用选项内则取配置，越界/非法回退 windows。 */
export function selectIvFlavor(
  options: readonly string[],
  configured: unknown,
): IvFlavor {
  if (isIvFlavor(configured) && options.includes(configured)) return configured;
  return 'windows';
}
