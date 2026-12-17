import { Tag } from 'antd';
import type { ReactNode } from 'react';
// v1 风格状态徽标：透明底 + 彩色文字 + 45% 透明度同色描边
// 色相取 theme.ts 宿主对齐状态色（dsh state palette；DESIGN.md「宿主对齐基线」）；
// aqua 青=出题语义 SPEC 指定色，与 progressPhase TRACK_CYAN 同 ramp，豁免对齐。
// dashboard-dark-theme 4.2：TONE_HEX 改经 useDshPalette 按档取值——浅档值与
// 改造前逐字节一致（零回退）；深档 link→#7aaaff、error→#f25a5a（design.md D2
// 映射表），success/warning/aqua 双档同值（alpha 描边 `${hex}73` 深档 hex 同构）。
import { useDshPalette, useThemeScheme } from '@/utils/themeHooks';

/** 出题语义 SPEC 指定青（豁免对齐），双档同值。 */
const TONE_AQUA = '#13c2c2';

/** muted 态描边/填充灰：浅档 #595959（现状）；深档 #8b8f94 为本组件独立保留
 *  取值（仅描边/填充用途，非正文文字），与 OV_TEXT_TERTIARY_DARK 不同值不同
 *  途——后者已在 fix-dashboard-dark-theme-ui-defects 5.1 校准为 #adb2b8（原
 *  #8b8f94 判正文对比度不足），此处取值有意不变以免改变现有渲染。 */
const MUTED_NEUTRAL = { light: '#595959', dark: '#8b8f94' } as const;

export function OutlinedTag({
  tone,
  children,
  filled,
}: {
  tone: keyof ReturnType<typeof useToneHex>;
  children: ReactNode;
  filled?: boolean;
}) {
  const hex = useToneHex()[tone];
  const scheme = useThemeScheme();
  const shared = {
    marginInlineEnd: 0,
    borderRadius: 10,
    fontSize: 12,
  } as const;
  if (filled) {
    // ant-tag-filled：浅色同色系填充底 + 原色文字（antd useColor 对自定义 hex 计算 l=0.95 背景）。
    // 深档改自绘同色 alpha 填充（dashboard-dark-theme 4.3 六页核查：antd filled
    // 对自定义 hex 恒算浅色 l=0.95 底，深档下呈白块残留——约 10% alpha 底
    // （0x1a≈10.2%，即 `${hex}1a`）+ 原色文字在深底可读且语义色相不变）；浅档保持 antd filled 渲染逐字节不变。
    const filledStyle = { ...shared, fontWeight: 'normal' } as const;
    if (scheme === 'dark') {
      return hex ? (
        <Tag style={{ ...filledStyle, color: hex, borderColor: `${hex}73`, background: `${hex}1a` }}>
          {children}
        </Tag>
      ) : (
        <Tag style={{ ...filledStyle, color: MUTED_NEUTRAL.dark, borderColor: MUTED_NEUTRAL.dark, background: 'rgba(255, 255, 255, 0.08)' }}>
          {children}
        </Tag>
      );
    }
    return hex ? (
      <Tag variant="filled" color={hex} style={filledStyle}>
        {children}
      </Tag>
    ) : (
      <Tag variant="filled" color={MUTED_NEUTRAL.light} style={filledStyle}>
        {children}
      </Tag>
    );
  }
  return hex ? (
    <Tag style={{ ...shared, color: hex, borderColor: `${hex}73`, background: 'transparent' }}>
      {children}
    </Tag>
  ) : (
    // muted 态灰底 tag 在灰色背景（#fafafa 卡片等）中会隐形，补深灰描边
    <Tag style={{ ...shared, borderColor: MUTED_NEUTRAL[scheme] }}>{children}</Tag>
  );
}

/** tone→色相表（渲染期按档构建；浅档值与改造前 TONE_HEX 逐字节一致）。 */
function useToneHex() {
  const pal = useDshPalette();
  return {
    muted: null,
    info: pal.link,
    warning: pal.warning,
    critical: pal.error,
    good: pal.success,
    aqua: TONE_AQUA,
  } as const;
}
