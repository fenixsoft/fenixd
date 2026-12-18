// PipelineBoard.tsx — 指挥中心「交付流水线」屏（add-command-center 4.2）。
//
// 五列泳道（drafted/ready/implementing/verifying/pushed，后端单点桶映射）
// + 项目筛选（2026-10-28 上移壳层页签右侧全局下拉，本屏经 props 接收）；
// implementing 卡存在在飞 run 时渲染 running lane 与开始时间；卡片点击跳
// 既有 SPEC 详情页 /projects/:name/:spec。
//
// 2026-10-28 用户定稿：定高屏（视口减壳层 chrome），body 不滚动——滚动条
// 下沉到各赛道内部，哪条赛道卡片超高哪条赛道自己出纵向滚动条
// （.cmdcenter-lanescroll，浅灰细杆样式单点在 index.tsx 页级 style）。
// 2026-11-04 嵌入改版：定高扣减值从 78（纯页签区）换为壳层口径单源
// shared.SCREEN_CHROME_OFFSET。
// 文案经 useIntl/intlText（i18n 修复轮 batch-C：本文件静态中文文案迁 i18n 目录）。

import { useEffect } from 'react';
import { history, useIntl } from '@umijs/max';
import { Alert, Tag } from 'antd';
import { commandCenterPipeline, statusMeta } from '@/services/dashboard';
import type { CommandCenterPipeline, CommandCenterPipelineCard } from '@/services/dashboard';
import { useScreenResource } from './useScreen';
import { ScreenErrorPlaceholder, ScreenLoading } from './ScreenStates';
import {
  BG,
  CARD_FRAME_BORDER,
  CARD_FRAME_SHADOW,
  GREEN,
  PANEL_BORDER,
  SCREEN_CHROME_OFFSET,
  TEXT_MAIN,
  TEXT_SUB,
  columnLabel,
  fmtShortTs,
  laneLabel,
} from './shared';

function PipelineCard({
  card,
}: {
  card: CommandCenterPipelineCard;
}) {
  const intl = useIntl();
  const href = `/projects/${encodeURIComponent(card.project)}/${encodeURIComponent(card.spec)}`;
  const open = () => history.push(href);
  return (
    // 真实 <a href>（494879caa95a）：恢复 Ctrl/Cmd+点击、右键新标签打开等原生
    // 链接能力；普通左键 preventDefault 走 SPA 跳转，修饰键/非左键保留原生行为
    <a
      href={href}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        e.preventDefault();
        open();
      }}
      tabIndex={0}
      // fix f6f8c29f1b59: 键盘激活须同时响应 Enter 与 Space（同 activities 页
      // anchorActivate 口径）；Space 须 preventDefault 防激活同时滚动页面
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          open();
        }
      }}
      style={{
        // Bento 磁贴框（2026-11-06 用户指令：卡片框对齐 bento 样式，shared 单源）
        border: `1px solid ${CARD_FRAME_BORDER}`,
        borderRadius: 12,
        boxShadow: CARD_FRAME_SHADOW,
        padding: '8px 10px',
        background: BG,
        cursor: 'pointer',
        // a 元素默认下划线/链接色与磁贴卡样式冲突，对齐原 div 呈现
        textDecoration: 'none',
        color: 'inherit',
        display: 'flex',
        flexDirection: 'column',
        gap: 6,
        // flexShrink 0：卡片恒按内容高度渲染，超高由赛道滚动区承接
        flexShrink: 0,
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <span style={{ fontWeight: 600 }}>{card.spec}</span>
        <Tag style={{ marginInlineEnd: 0 }}>{card.project}</Tag>
      </div>
      <div style={{ fontSize: 12, color: TEXT_SUB }}>
        {/* 权威单点：services/dashboard.ts statusMeta()（未知状态原样透出） */}
        {statusMeta(card.status).label}
      </div>
      {card.running ? (
        <div
          style={{
            fontSize: 12,
            color: GREEN,
            borderTop: `1px solid ${PANEL_BORDER}`,
            paddingTop: 6,
          }}
        >
          {intl.formatMessage(
            { id: 'commandCenter.pipeline.inflight' },
            { lane: laneLabel(card.running.lane), time: fmtShortTs(card.running.started_at) },
          )}
        </div>
      ) : null}
    </a>
  );
}

export default function PipelineBoard({
  active,
  project,
  onProjects,
}: {
  active: boolean;
  /** 项目筛选：''=全部项目（服务端缺省聚合范围；壳层页签右侧全局下拉注入） */
  project: string;
  /** 项目全集上报（供壳层全局下拉合并）。按数据引用触发：60s 轮询每次成功
   * 即回调（不按内容判等），内容级去重由壳层 reportProjects 落地 */
  onProjects?: (projects: string[]) => void;
}) {
  const intl = useIntl();
  const { data, error, retry } = useScreenResource<CommandCenterPipeline>(
    () => commandCenterPipeline(project || undefined),
    active,
    // 筛选切换即时重拉（project 变化经 refreshKey 触发激活 effect；BUG-01
    // 修复——specs「交付流水线筛选」Scenario：切换后仅剩该项目卡片）
    project,
  );
  // 项目全集上报给壳层（页签右侧全局下拉数据源）
  useEffect(() => {
    if (data?.projects) onProjects?.(data.projects);
  }, [data, onProjects]);
  if (error && !data) return <ScreenErrorPlaceholder error={error} onRetry={retry} />;
  // 壳先出（add-dashboard-shell-first-loading 4.3）：整屏 Spin 退役，pipeline
  // 变体五列列头照常（shared 单源）+ 卡片位骨架
  if (!data) return <ScreenLoading variant="pipeline" />;
  // 后端对未知项目返回 200+error 字典（routes/command_center_routes.py 有意
  // 兼容契约：改 404 会翻转成整页错误），useScreenResource 只透传 HTTP 层
  // error——内嵌 error 字段在此消费并内联透出，避免错误响应落入五列「暂无」
  // 空态与「无卡片」混淆（错误体不带 columns，不得进下方列渲染）
  // （code-review 2fa6c691401c）
  if (data.error) {
    return (
      <Alert
        style={{ marginBottom: 12, flexShrink: 0 }}
        type="warning"
        showIcon
        message={intl.formatMessage({ id: 'commandCenter.pipeline.queryFailed' }, { error: data.error })}
      />
    );
  }
  // 异常响应兜底（090a223d3161）：200 响应缺 columns 或列缺 cards 时按空数组
  // 处理（Array.isArray 守卫同 OrgGrid activity_14d / shared.isSpecInList 口径），
  // 不抛 TypeError 白屏；空列自然落「暂无」与计数 0
  const columns = Array.isArray(data.columns) ? data.columns : [];
  return (
    // 定高屏（与组织总览同款扣减口径，单源 shared.SCREEN_CHROME_OFFSET）：
    // 页面 body 不滚动，滚动下沉到各赛道——哪条赛道卡片超高，哪条赛道自己
    // 出纵向滚动条（2026-10-28 用户定稿）
    <div
      className="cmdcenter-hscroll"
      style={{
        height: `calc(100vh - ${SCREEN_CHROME_OFFSET}px)`,
        display: 'flex',
        flexDirection: 'column',
        // 横向滚动兜底（与组织总览 OrgGrid 同款容器口径）：列宽
        // minmax(220px,1fr) + 网格 minWidth(=5*220+4*12 列间距=1148)，
        // 视口不足 1148px 时五列不再被挤压换行，改由本层出横向滚动条；
        // 纵向仍按 2026-10-28 定稿下沉到各赛道内部滚动
        overflowX: 'auto',
        overflowY: 'hidden',
      }}
    >
      {error ? (
        <Alert
          style={{ marginBottom: 12, flexShrink: 0 }}
          type="warning"
          showIcon
          message={intl.formatMessage({ id: 'commandCenter.pipeline.refreshFailed' }, { error })}
        />
      ) : null}
      <div
        style={{
          flex: 1,
          minHeight: 0,
          display: 'grid',
          gridTemplateColumns: 'repeat(5, minmax(220px, 1fr))',
          gap: 12,
          // 5 列 ×220px 下限 + 4×12 间距；不足时外层 cmdcenter-hscroll 承接横向滚动
          minWidth: 1148,
        }}
      >
        {columns.map((col) => {
          // 列内 cards 同口径兜底（缺 cards 的列按空列渲染）
          const cards = Array.isArray(col.cards) ? col.cards : [];
          return (
          <div
            key={col.key}
            style={{
              // Bento 磁贴框（2026-11-06 用户指令，shared 单源）
              border: `1px solid ${CARD_FRAME_BORDER}`,
              borderRadius: 12,
              boxShadow: CARD_FRAME_SHADOW,
              padding: 10,
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              minHeight: 0,
              overflow: 'hidden',
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                color: TEXT_SUB,
                fontSize: 13,
                flexShrink: 0,
              }}
            >
              <span style={{ fontWeight: 600, color: TEXT_MAIN }}>{columnLabel(col.key)}</span>
              <span>{cards.length}</span>
            </div>
            {/* 赛道滚动区：卡片列表独立滚动，赛道头/计数恒可见 */}
            <div
              className="cmdcenter-lanescroll"
              style={{
                flex: 1,
                minHeight: 0,
                overflowY: 'auto',
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
              }}
            >
              {/* 17fa0abb326d：拼索引兜底，防后端漂移出同列重复卡片时 React 重复 key 告警 */}
              {cards.map((c, i) => (
                <PipelineCard key={`${c.project}/${c.spec}/${i}`} card={c} />
              ))}
              {!cards.length ? (
                <div style={{ color: TEXT_SUB, fontSize: 12, textAlign: 'center', padding: '12px 0' }}>
                  {intl.formatMessage({ id: 'commandCenter.pipeline.emptyColumn' })}
                </div>
              ) : null}
            </div>
          </div>
          );
        })}
      </div>
    </div>
  );
}
