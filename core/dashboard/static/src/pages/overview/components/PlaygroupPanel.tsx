import { Badge, Card, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
// 文案经 useIntl（add-playgroup-integration 2.2：双语键成对登记 zh/en 两目录）
import { useIntl } from '@umijs/max';
import {
  getPlaygroupLogs,
  getPlaygroupSummary,
} from '@/services/dashboard';
import type {
  PlaygroupEndpoint,
  PlaygroupLogEntry,
  PlaygroupLogs,
} from '@/services/dashboard';

/**
 * Playgroup 工位条件面板（add-playgroup-integration 2.1，design D2/D3/D4）。
 *
 * - 条件挂载：summary 未安装 / 加载中 / 探测失败 → 渲染 null 整块隐藏
 *   （不报错、不崩溃、不拖慢首屏——面板契约）；
 * - 工位状态卡：端点名 + 形态/健康/驱动徽标；unreachable 端点降级样式并列
 *   渲染，不阻塞其他端点；
 * - viewer 实况：healthy 且登记 viewer 的端点嵌同源反代 iframe（design D3，
 *   noVNC path= 参数指向反代 WS 通道，frp 远程访问一条 8787 通道全通）；
 * - JSONL 操作日志时间线：进入面板时拉取（design D4 纯 HTTP），倒序展示、
 *   坏行计 skipped 提示。
 *
 * 交互契约：本面板纯展示——无按钮、无行点击；iframe 为外部 viewer 应用内容
 * （spec「viewer 实况」定义的唯一交互面）。视觉沿 overview 统计卡惯例
 * （outlined 卡、卡头无边框、灰字走 antd token），无动画/过渡（DESIGN.md
 * 静态渲染红线），数值 tabular-nums（字号阶 11/12/14）。
 */

const CARD_BODY = { padding: '16px 24px' } as const;
// 时间线展示条数上限（后端每次尾读 50 条；面板只展开最近 10 条防长列表，
// 余量以「显示最近 N / 共 M 条」注记如实呈现）
const TIMELINE_SHOWN = 10;
const IFRAME_HEIGHT = 320;

// kind/health → i18n 键白名单映射（数据驱动标签的单源形态，IntroduceRow
// AGENT_CATS 同族）：值域外回退原文直显，不裸键名
const KIND_LABEL: Record<string, string> = {
  container: 'overview.playgroup.kind.container',
  physical: 'overview.playgroup.kind.physical',
};
const HEALTH_LABEL: Record<string, string> = {
  healthy: 'overview.playgroup.health.healthy',
  unreachable: 'overview.playgroup.health.unreachable',
  unknown: 'overview.playgroup.health.unknown',
};

// noVNC iframe src（design D3 同源反代）：path= 指向反代 WS 通道
// （/api/playgroup/viewer/<endpoint>/websockify），host/port 缺省取 iframe
// location（= dashboard origin）——本机与 frp 远程访问同一参数形态成立。
// path MUST 带前导斜杠（绝对路径）：noVNC 相对 iframe URL 解析相对 path，
// 会拼出 /api/playgroup/viewer/<id>/api/playgroup/viewer/<id>/websockify 重复段（404）。
function viewerSrc(endpointId: string): string {
  const wsPath = `/api/playgroup/viewer/${encodeURIComponent(endpointId)}/websockify`;
  return `/api/playgroup/viewer/${encodeURIComponent(endpointId)}/vnc.html?autoconnect=1&resize=scale&path=${wsPath}`;
}

function formatTs(ts?: string): string {
  if (!ts) return '—';
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString();
}

function formatDuration(ms?: number): string {
  if (typeof ms !== 'number' || Number.isNaN(ms)) return '—';
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
}

/** 端点状态卡：名称 + 形态/健康/驱动徽标 + viewer 实况 + 操作时间线。 */
function EndpointBlock({ ep, logs }: { ep: PlaygroupEndpoint; logs?: PlaygroupLogs }) {
  const intl = useIntl();
  const healthy = ep.health === 'healthy';
  const kindId = KIND_LABEL[ep.kind];
  const healthId = HEALTH_LABEL[ep.health];
  const entries = logs?.entries ?? [];
  const shown = entries.slice(0, TIMELINE_SHOWN);
  return (
    <div>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '4px 10px',
          marginBottom: 8,
        }}
      >
        <Typography.Text strong style={{ fontSize: 14 }}>
          {ep.id}
        </Typography.Text>
        <Tag>{kindId ? intl.formatMessage({ id: kindId }) : ep.kind}</Tag>
        {healthy ? (
          <Tag color="success">
            {healthId ? intl.formatMessage({ id: healthId }) : ep.health}
          </Tag>
        ) : (
          // unreachable 降级样式：error 语义色标注不可达，不阻塞其他端点
          <Tag color="error">
            {healthId ? intl.formatMessage({ id: healthId }) : ep.health}
          </Tag>
        )}
        <Badge
          status={ep.driver_daemon ? 'success' : 'default'}
          text={
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {intl.formatMessage({
                id: ep.driver_daemon
                  ? 'overview.playgroup.driver.daemonOn'
                  : 'overview.playgroup.driver.daemonOff',
              })}
            </Typography.Text>
          }
        />
        {healthy && ep.viewer_available ? (
          <Tag color="processing">{intl.formatMessage({ id: 'overview.playgroup.viewer.live' })}</Tag>
        ) : null}
      </div>
      {healthy && ep.viewer_available ? (
        <div style={{ borderRadius: 12, overflow: 'hidden' }}>
          <iframe
            title={`playgroup-viewer-${ep.id}`}
            src={viewerSrc(ep.id)}
            width="100%"
            height={IFRAME_HEIGHT}
            style={{ border: 'none', display: 'block' }}
          />
        </div>
      ) : null}
      <div style={{ marginTop: 8 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {intl.formatMessage({ id: 'overview.playgroup.timeline.title' })}
        </Typography.Text>
        {shown.length === 0 ? (
          <div style={{ marginTop: 4 }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: 'overview.playgroup.timeline.empty' })}
            </Typography.Text>
          </div>
        ) : (
          <>
            {shown.map((entry, i) => (
              <TimelineRow key={`${entry.ts ?? 'na'}-${i}`} entry={entry} />
            ))}
            <div style={{ marginTop: 4, display: 'flex', gap: 12 }}>
              {entries.length > TIMELINE_SHOWN ? (
                <Typography.Text type="secondary" style={{ fontSize: 11, fontVariantNumeric: 'tabular-nums' }}>
                  {intl.formatMessage(
                    { id: 'overview.playgroup.timeline.shown' },
                    { shown: TIMELINE_SHOWN, total: entries.length },
                  )}
                </Typography.Text>
              ) : null}
              {logs && logs.skipped > 0 ? (
                <Typography.Text type="secondary" style={{ fontSize: 11, fontVariantNumeric: 'tabular-nums' }}>
                  {intl.formatMessage(
                    { id: 'overview.playgroup.timeline.skipped' },
                    { count: logs.skipped },
                  )}
                </Typography.Text>
              ) : null}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/** 时间线单行：时间 · 动作 · 参数摘要 · 结果 · 耗时（倒序由 entries 保证）。 */
function TimelineRow({ entry }: { entry: PlaygroupLogEntry }) {
  const intl = useIntl();
  const ok = entry.outcome === 'ok';
  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'baseline',
        gap: 10,
        padding: '3px 0',
        fontSize: 12,
        fontVariantNumeric: 'tabular-nums',
      }}
    >
      <Typography.Text type="secondary" style={{ fontSize: 12, flexShrink: 0, fontVariantNumeric: 'tabular-nums' }}>
        {formatTs(entry.ts)}
      </Typography.Text>
      <Tag style={{ flexShrink: 0 }}>{entry.command || '—'}</Tag>
      <span
        title={entry.args || undefined}
        style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
      >
        {entry.args || '—'}
      </span>
      <Badge
        status={ok ? 'success' : 'default'}
        text={
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {entry.outcome || '—'}
          </Typography.Text>
        }
      />
      <Typography.Text type="secondary" style={{ fontSize: 12, flexShrink: 0, fontVariantNumeric: 'tabular-nums' }}>
        {formatDuration(entry.duration_ms)}
      </Typography.Text>
    </div>
  );
}

export default function PlaygroupPanel() {
  const intl = useIntl();
  const [summary, setSummary] = useState<PlaygroupSummary | null>(null);
  const [logsByEndpoint, setLogsByEndpoint] = useState<Record<string, PlaygroupLogs>>({});

  useEffect(() => {
    let cancelled = false;
    (async () => {
      let data: PlaygroupSummary;
      try {
        data = await getPlaygroupSummary();
      } catch {
        // 探测失败按未安装处理：整块隐藏（面板契约：不报错、不崩溃）
        return;
      }
      if (cancelled) return;
      setSummary(data);
      if (!data.installed) return;
      // 各端点日志尾读并行拉取；单端点失败仅缺该端点时间线，不阻塞面板
      const results = await Promise.allSettled(
        data.endpoints.map((ep) => getPlaygroupLogs(ep.id)),
      );
      if (cancelled) return;
      const next: Record<string, PlaygroupLogs> = {};
      data.endpoints.forEach((ep, i) => {
        const r = results[i];
        if (r.status === 'fulfilled') next[ep.id] = r.value;
      });
      setLogsByEndpoint(next);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 加载中 / 未安装 → 渲染 null 整块隐藏（design D2 条件挂载）
  if (!summary || !summary.installed) {
    return null;
  }

  return (
    <Card
      variant="outlined"
      title={intl.formatMessage({ id: 'overview.playgroup.title' })}
      extra={
        summary.playgroup_version ? (
          <Typography.Text type="secondary" style={{ fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
            {`v${summary.playgroup_version}`}
          </Typography.Text>
        ) : undefined
      }
      styles={{ body: CARD_BODY, header: { borderBottom: 'none', paddingInline: 16 } }}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
        {summary.endpoints.map((ep) => (
          <EndpointBlock key={ep.id} ep={ep} logs={logsByEndpoint[ep.id]} />
        ))}
      </div>
    </Card>
  );
}
