// VNC 实况帧尺寸推导单源（2026-12-14 用户指令「VNC 窗口不要显示边框和左右
// 黑边，按照桌面大小显示宽度，左对齐」）。
//
// 修复前的形态：iframe 同时写 width:100% + aspect-ratio:16/9 + max-height——
// 高度被封顶时宽度仍占满，帧被拉成远宽于桌面的比例（约 3.5:1）；noVNC 把
// 远端桌面等比缩放后居中，两侧露出大片黑边。尺寸改为按远端桌面真实分辨率
// 等比推导：高 = min(封顶, 容器宽 / 桌面比例)，宽 = 高 × 比例——帧内不留
// 左右黑边；高封顶生效时帧窄于容器，作为块级元素自然左对齐。

export interface VncDesktopSize {
  width: number;
  height: number;
}

export interface FrameSize {
  width: number;
  height: number;
}

/** 远端桌面分辨率未知时的兜底比例（与修复前的可见尺寸一致）。 */
const FALLBACK_RATIO = 16 / 9;

/**
 * 推导 VNC 帧的像素尺寸。
 *
 * containerWidth 为帧所在容器的可用宽，maxHeight 为帧高封顶，desktop 为远端
 * 桌面分辨率（未知 / 畸形按 16:9 兜底）。容器宽未测得（SSR、首帧未测量）
 * 返回 0×0，由调用方回落 CSS 缺省形态。
 */
export function fitVncFrame(
  containerWidth: number,
  maxHeight: number,
  desktop?: VncDesktopSize | null,
): FrameSize {
  if (!(containerWidth > 0) || !(maxHeight > 0)) return { width: 0, height: 0 };
  const desktopRatio =
    desktop && desktop.width > 0 && desktop.height > 0
      ? desktop.width / desktop.height
      : FALLBACK_RATIO;
  // 比例健全带（1:10 ~ 10:1，真实桌面最细长不过 32:9 ≈ 3.6 量级）：超出视为
  // 坏值，整体按未知桌面走 16:9 兜底——否则高封顶生效后 width 会被压成亚像素
  // （round2 落 0 时更是产出不在「0×0 触发调用方回落 CSS 缺省」契约内的 0×N），
  // 帧不可见（code-review item bf16f7a44f76）
  const ratio =
    desktopRatio >= 0.1 && desktopRatio <= 10 ? desktopRatio : FALLBACK_RATIO;
  const height = Math.min(maxHeight, containerWidth / ratio);
  // 两位小数：抹掉浮点噪声，亚像素级足够（不取整——取整会破坏比例）
  const round2 = (v: number) => Math.round(v * 100) / 100;
  return { width: round2(height * ratio), height: round2(height) };
}
