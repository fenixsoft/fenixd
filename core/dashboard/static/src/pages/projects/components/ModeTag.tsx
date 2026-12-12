import { Tag } from 'antd';
import { useIntl } from '@umijs/max';

/**
 * 「快速/完整模式」标记单源（code-review item 504cf2d4b647）：现仅详情页
 * （标题旁标记、SPEC 切换列表执行模式列）共用同一判据/文案/配色——
 * fast-track → cyan「快速模式」，其余（含存量无 mode 字段的 spec）
 * 按缺省 full 展示「完整模式」。调整详情页模式语义只改此处。
 *
 * 列表页桌面「模式」列与移动卡片已由 list.tsx 的 ModePill 承担
 * （add-spec-list-mobile-style D2），与本组件文案键（projects.list.mode.*：
 * 快速/标准 对 projects.modeTag.*：快速模式/完整模式）及配色
 * （warning 橙/muted 对 cyan/default）已分叉；调整列表页呈现请改 ModePill。
 *
 * compact：详情页 SPEC 切换列表行内的小号形态（12px/紧凑 padding）。
 */
export function ModeTag({ mode, compact = false }: { mode?: string | null; compact?: boolean }) {
  const intl = useIntl();
  const isFast = mode === 'fast-track';
  return (
    <Tag
      color={isFast ? 'cyan' : 'default'}
      style={
        compact
          ? { marginInlineEnd: 0, fontSize: 12, lineHeight: '18px', paddingInline: 5, paddingBlock: 0 }
          : { marginInlineEnd: 0 }
      }
    >
      {isFast ? intl.formatMessage({ id: 'projects.modeTag.fast' }) : intl.formatMessage({ id: 'projects.modeTag.full' })}
    </Tag>
  );
}
