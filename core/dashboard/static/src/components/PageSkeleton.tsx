import { Skeleton } from 'antd';
import type { CSSProperties, ReactNode } from 'react';

/**
 * 共用骨架预设（add-dashboard-shell-first-loading 1.1）——「壳先出、数据后填」
 * 加载模型的全站占位单源：七条路由的数据区占位复用本文件的四个预设
 * （cards / descriptions / table-rows / timeline），避免七页七套骨架。
 *
 * 宪法红线（DESIGN.md / SPEC dashboard-shell-first-loading）：
 * - **静态形态**：所有 antd `Skeleton` 一律不带 `active`（禁 CSS animation /
 *   transition 的静态渲染红线；数据落地走重渲染不走动画）。tests/
 *   shellFirstLoadingGuard.test.mjs 钉住本文件与全部 pages 不出现
 *   `active`（help 页三处存量偏离以静态豁免清单排除）。
 * - **配色单源**：磁贴底/发丝边/投影不落本文件字面量——卡片预设外壳复用
 *   global.less `.ov-bento` 磁贴类（bg/border/radius 12px/shadow 经
 *   --fenix-* CSS 变量取 theme.ts token 族，深浅档自动随动）；antd Skeleton
 *   的灰阶取 ConfigProvider token（theme.ts dshThemeConfig 单源播种）。
 * - **几何贴近终态**：各页按终态行数/卡高传参，数据到达后布局不跳。
 *
 * 数值指标类缺口不用本组件：KPI 统计卡数值按 null 口径红线显示「—」
 * （见 overview IntroduceRow），不画骨架块。
 */

/** Bento 磁贴卡外壳：`.ov-bento`（global.less 单源：白底+发丝边+12px 圆角+投影），
 * 内边距与概览统计卡/详情顶栈卡同档（24px 纵向、20px 横向窄档）。 */
const TILE_STYLE: CSSProperties = { padding: '16px 20px' };

function BentoTile({
  height,
  children,
  style,
}: {
  height?: number | string;
  children: ReactNode;
  style?: CSSProperties;
}) {
  return (
    <div className="ov-bento" style={{ ...TILE_STYLE, ...style, ...(height != null ? { minHeight: height } : null) }}>
      {children}
    </div>
  );
}

export interface PageSkeletonCardsProps {
  /** 磁贴张数（贴近终态卡数） */
  count?: number;
  /** 每卡内容行数（标题行之外） */
  lines?: number;
  /** 每卡最小高度（px 或 CSS 长度；贴近终态卡高防布局跳动） */
  minHeight?: number;
  /** 是否显示卡内标题骨架行 */
  title?: boolean;
}

/**
 * `cards` 预设：N 张 Bento 卡（12px 圆角磁贴）——概览统计卡、详情顶栈卡栈、
 * 配置面板卡等卡槽占位。
 */
export function PageSkeletonCards({
  count = 1,
  lines = 3,
  minHeight,
  title = true,
}: PageSkeletonCardsProps) {
  return (
    <>
      {Array.from({ length: count }, (_, i) => (
        <BentoTile key={i} height={minHeight}>
          <Skeleton
            title={title ? { width: '40%' } : false}
            paragraph={{ rows: lines, width: ['80%', '65%', '50%'].slice(0, lines) }}
          />
        </BentoTile>
      ))}
    </>
  );
}

export interface PageSkeletonDescriptionsProps {
  /** 描述行数（贴近终态字段数） */
  rows?: number;
}

/**
 * `descriptions` 预设：描述列表形态（label 列窄行 + 值行交错）——详情页签体
 * 元信息、面板表单区等「字段逐行读」表面占位。
 */
export function PageSkeletonDescriptions({ rows = 6 }: PageSkeletonDescriptionsProps) {
  const widths = Array.from({ length: rows }, (_, i) => (i % 2 === 0 ? '35%' : '62%'));
  return (
    <Skeleton title={false} paragraph={{ rows, width: widths }} />
  );
}

export interface PageSkeletonTableRowsProps {
  /** 行数（贴近终态行数；表头由宿主表自带 loading 覆盖层承担，本预设只画行块） */
  rows?: number;
}

/**
 * `table-rows` 预设：表格行块形态——用于非 antd Table 的台账/列表表面占位
 * （antd Table 本体一律走 `loading` 覆盖层而非骨架行，SPEC 硬约束；
 * 运维页告警记录列表等自绘行表面用本预设）。
 */
export function PageSkeletonTableRows({ rows = 5 }: PageSkeletonTableRowsProps) {
  return (
    <>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} style={{ padding: '10px 0', borderBottom: '1px solid var(--fenix-row-divider, transparent)' }}>
          <Skeleton title={false} paragraph={{ rows: 1, width: i % 3 === 2 ? '55%' : '85%' }} />
        </div>
      ))}
    </>
  );
}

export interface PageSkeletonTimelineProps {
  /** 时间线条目数（贴近终态节点数） */
  items?: number;
}

/**
 * `timeline` 预设：时间线形态（圆点头 + 双行卡体）——运维记录页签、详情页
 * 运行时间轴等竖向流占位。
 */
export function PageSkeletonTimeline({ items = 4 }: PageSkeletonTimelineProps) {
  return (
    <>
      {Array.from({ length: items }, (_, i) => (
        <div key={i} style={{ display: 'flex', gap: 12, padding: '8px 0', alignItems: 'flex-start' }}>
          {/* Skeleton.Avatar 独立渲染不带 active prop 即静态（antd 仅在 active
              为真时挂 -active 动效类，见 antd es/skeleton/Avatar.js） */}
          <Skeleton.Avatar size={32} />
          <div style={{ flex: 1, minWidth: 0 }}>
            <Skeleton title={false} paragraph={{ rows: 2, width: ['70%', '45%'] }} />
          </div>
        </div>
      ))}
    </>
  );
}
