// ScreenStates.tsx — 指挥中心各屏加载/错误占位（add-command-center 3.3）。
// 文案经 useIntl（code-review 修复轮补迁：错误占位静态中文文案迁 i18n 目录，
// 重试复用既有 common.retry）。
//
// 独立错误降级单点：任一屏加载失败渲染占位 + 重试按钮，不拖垮其他屏与
// 顶栏（specs「导航与默认 Tab」/「独立降级」Requirement）。独立成文件避免
// 与 index.tsx 的组件 import 成环。
// 2026-11-04 白底改版：占位框属布局包裹域（非数据卡），按 11-04 内容区
// 平铺方向去描边/底色，只保留居中排布与副色文案。
// add-dashboard-shell-first-loading 4.3：原整屏 `Spin` 占位退役（占位以
// data===null 为键、框架首帧渲染），改为「屏幕框架 + 卡片骨架」——按
// org/pipeline/ledger 三屏各一变体：流水线五列列头照常（shared
// PIPELINE_COLUMN_LABELS 单源）、台账九列列头照常（ExecutionLedger 的
// columns 常量经 props 注入，避免 ScreenStates 反向 import 该屏成环）、
// 组织屏分区标题为后端花名册派生（数据面）故标题位落骨架条；卡片位一律
// PageSkeleton 共用预设（静态形态，MUST NOT active）。列头/分区计数缺口
// 显「—」（null 口径红线）。

import { Button, Skeleton, Table } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ReloadOutlined } from '@ant-design/icons';
import { useIntl } from '@umijs/max';
import { PageSkeletonCards, PageSkeletonDescriptions } from '@/components/PageSkeleton';
import type { CommandCenterLedgerRow } from '@/services/dashboard';
import {
  CARD_FRAME_BORDER,
  CARD_FRAME_SHADOW,
  PIPELINE_COLUMN_LABELS,
  TEXT_MAIN,
  TEXT_SUB,
  columnLabel,
} from './shared';

const boxStyle: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  alignItems: 'center',
  justifyContent: 'center',
  gap: 12,
  padding: 56,
  color: TEXT_SUB,
};

/** 屏别变体（dashboard-shell-first-loading 4.3）：三处 `if (!data) return
 *  <ScreenLoading>` 调用点 MUST 传入对应 variant。 */
export type ScreenVariant = 'org' | 'pipeline' | 'ledger';

/** 屏内卡片骨架磁贴组：PageSkeleton cards 预设（.ov-bento 磁贴与 CARD_FRAME
 * 同族 Bento 形态：白底/发丝边/12px 圆角/投影，配色单源红线一致）。 */
function CardSkeletonTiles({ count, minHeight, lines }: { count: number; minHeight: number; lines?: number }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <PageSkeletonCards count={count} lines={lines ?? 3} minHeight={minHeight} />
    </div>
  );
}

/** 流水线骨架：五列泳道列头照常（shared 单源标签 + 计数「—」），列内卡片位
 * 骨架磁贴（几何镜像 PipelineBoard 列容器：minmax(220px,1fr)×5 + 1148 下限）。 */
function PipelineSkeleton() {
  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(5, minmax(220px, 1fr))',
        gap: 12,
        minWidth: 1148,
      }}
    >
      {Object.keys(PIPELINE_COLUMN_LABELS).map((key) => (
        <div
          key={key}
          style={{
            border: `1px solid ${CARD_FRAME_BORDER}`,
            borderRadius: 12,
            boxShadow: CARD_FRAME_SHADOW,
            padding: 10,
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, flexShrink: 0 }}>
            <span style={{ fontWeight: 600, color: TEXT_MAIN }}>{columnLabel(key)}</span>
            {/* 列计数缺口显「—」：数据未到不渲染 0（null 口径红线） */}
            <span style={{ color: TEXT_SUB }}>—</span>
          </div>
          <CardSkeletonTiles count={2} minHeight={110} />
        </div>
      ))}
    </div>
  );
}

/** 组织骨架：产品团队汇总卡框 + 分区列骨架——分区标题为后端花名册派生
 * （数据面，无静态常量可渲染），标题位落居中骨架条；车道卡位骨架磁贴
 * （几何镜像 OrgGrid：minmax(270px,1fr) 分区列 + 卡片纵向列）。 */
function OrgSkeleton() {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div
        style={{
          border: `1px solid ${CARD_FRAME_BORDER}`,
          borderRadius: 12,
          boxShadow: CARD_FRAME_SHADOW,
          padding: '10px 14px',
        }}
      >
        <PageSkeletonDescriptions rows={2} />
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(270px, 1fr))', gap: 14 }}>
        {[0, 1, 2].map((i) => (
          <section key={i}>
            <div style={{ display: 'flex', justifyContent: 'center', marginBottom: 8 }}>
              <Skeleton title={false} paragraph={{ rows: 1, width: '42%' }} style={{ width: 90 }} />
            </div>
            <CardSkeletonTiles count={2} minHeight={150} lines={4} />
          </section>
        ))}
      </div>
    </div>
  );
}

/** 台账骨架：九列列头照常（调用点注入 ExecutionLedger 的 columns 单源）+
 * antd loading 覆盖层（表格占位走覆盖层而非骨架行，SPEC 硬约束）；
 * 空态文案不渲染（「暂无数据」为数据已到语义，覆盖层遮不住 DOM 文本）。 */
function LedgerSkeleton({ columns }: { columns: ColumnsType<CommandCenterLedgerRow> }) {
  return (
    <Table<CommandCenterLedgerRow>
      size="small"
      rowKey={() => 'ledger-skeleton'}
      columns={columns}
      dataSource={[]}
      loading
      pagination={false}
      locale={{ emptyText: <span aria-hidden /> }}
    />
  );
}

/** 首屏加载占位：屏幕框架 + 卡片骨架（add-dashboard-shell-first-loading 4.3，
 * 原整屏 Spin 退役；`ScreenErrorPlaceholder` 错误降级形态不变）。 */
export function ScreenLoading({
  variant,
  ledgerColumns,
}: {
  variant: ScreenVariant;
  /** ledger 变体的列头单源（ExecutionLedger 模块级 columns 常量传入——
   * ScreenStates 反向 import 该屏会成环，经 props 注入保持单向依赖）。 */
  ledgerColumns?: ColumnsType<CommandCenterLedgerRow>;
}) {
  if (variant === 'pipeline') return <PipelineSkeleton />;
  if (variant === 'ledger') return <LedgerSkeleton columns={ledgerColumns ?? []} />;
  return <OrgSkeleton />;
}

/** 加载失败占位：错误原因 + 重试按钮（独立降级，不拖垮其他屏）。 */
export function ScreenErrorPlaceholder({ error, onRetry }: { error: string; onRetry: () => void }) {
  const intl = useIntl(); // hook 订阅 locale 变更（useIntl 全树订阅纪律）
  return (
    <div style={boxStyle}>
      <span>{intl.formatMessage({ id: 'commandCenter.screen.loadFailed' }, { error })}</span>
      <Button icon={<ReloadOutlined />} onClick={onRetry}>
        {intl.formatMessage({ id: 'common.retry' })}
      </Button>
    </div>
  );
}
