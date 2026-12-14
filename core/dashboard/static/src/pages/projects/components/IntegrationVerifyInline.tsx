// IntegrationVerifyInline.tsx — 集成验证轮次「节点内嵌实况」轻面板。
//
// 用户指令（2026-12-06 会话 m02998）：「VNC界面应该嵌入在运行时间轴中，
// 不是显示在界面最上方」——对齐 run 节点「查看运行记录」的内嵌 Collapse
// 形态（SpecTimeline RunNode 同款：ghost Collapse 内嵌、限高滚动、全屏
// 按钮开完整弹窗作副入口）。
//
// 数据零请求：endpoint 直接取时间轴 item（timeline.py 节点构造已做
// endpoint || expected_endpoint 归并，运行中未映射轮也有端点可示）；
// 完整数据（场景判词/日志尾读/终止与重发起操作）在弹窗副入口。
import { ReloadOutlined } from '@ant-design/icons';
import { Button, Spin, Tag, Typography, theme } from 'antd';
import { useEffect, useState, type SyntheticEvent } from 'react';
import { useIntl } from '@umijs/max';
import { ivViewerUrl } from './ivViewerUrl';
import {
  ivEmbeddedHintKey,
  ivLiveTitleKey,
  viewerKindFromFlavor,
  type IvViewerKind,
} from '@/utils/ivViewerKind';

export default function IntegrationVerifyInline({
  endpoint,
  status,
  phase,
  spec,
  roundNo,
  viewerKind,
  flavor,
  onOpenFull,
}: {
  endpoint: string;
  status: string;
  phase?: string;
  spec: string;
  roundNo: number;
  viewerKind?: IvViewerKind | null;
  flavor?: string;
  onOpenFull: () => void;
}) {
  const intl = useIntl();
  const { token } = theme.useToken();
  // 实况类型（add-iv-workstation-flavors 2.3）：父级注入 summary viewer_kind，
  // 缺失时回退轮次形态推导；null = 已登记端点但无 viewer（不提供实况入口，
  // 反代保持既有未登记 404 语义）。终端形态文案不含 VNC 专属措辞。
  const noViewer = viewerKind === null;
  const kind = viewerKind || viewerKindFromFlavor(flavor);
  const liveTitle = intl.formatMessage({ id: ivLiveTitleKey(kind, flavor) }, { endpoint });
  const embeddedHint = intl.formatMessage({ id: ivEmbeddedHintKey(kind, flavor) });
  const isActive = status === 'queued' || status === 'running';
  const creating = isActive && phase === 'creating';
  // 自愈刷新限定在未出画窗口期（code-review item 4eb69e2ba1ff）：容器 create
  // 尾段端点尚未注册时 viewer 反代返回 not registered 文案，15s 自愈覆盖该
  // 窗口；onLoad 对失败文案同样触发（错误体也是同源文档），故以文档文本含
  // 反代失败签名判「未出画」、否则判画面就绪并停止周期重载——正常态不再
  // 每 15s 整帧重挂、反复断开重连 noVNC 流。签名有二（playgroup_routes.py
  // 已文档化契约）：SSRF 白名单拒绝的 not registered、上游 viewer 不可达
  // （端口未存活/容器已停）映射的 upstream unavailable。
  const [tick, setTick] = useState(0);
  const [frameReady, setFrameReady] = useState(false);
  useEffect(() => {
    if (!isActive || !endpoint || frameReady) return;
    const t = setInterval(() => setTick((v) => v + 1), 15000);
    return () => clearInterval(t);
  }, [isActive, endpoint, frameReady]);

  const handleFrameLoad = (e: SyntheticEvent<HTMLIFrameElement>) => {
    const text = e.currentTarget.contentDocument?.documentElement?.textContent ?? '';
    // 两个反代 404 失败签名任一命中都判未出画、保留 15s 自愈重载
    // （item 89cba7b0ed48）：只认 not registered 时，viewer 容器在轮次中途
    // 死亡会加载 upstream unavailable 错误体，被判画面就绪、停掉自愈，
    // 用户整轮面对死错误帧且无任何恢复。
    setFrameReady(
      !text.includes('playgroup viewer not registered') &&
        !text.includes('playgroup viewer upstream unavailable'),
    );
  };

  const openPopup = () => {
    if (!endpoint) return;
    // 嵌入态感知（dsh 同源反代前缀 + 固定 WebSocket 升级路由），见 ivViewerUrl.ts
    window.open(ivViewerUrl(endpoint), 'ivvnc', 'width=960,height=620');
  };

  // 手动兜底重载（code-review item f9e255a97719）：周期自愈在画面就绪后停表
  // 是有意设计（避免正常态反复断开重连 noVNC 流），代价是 viewer 若在此后
  // 轮次中途死亡，已加载帧静默冻结且无加载触发；此按钮 bump tick 复用既有
  // key 重挂机制，frameReady 随新一次 onLoad 走既有判定流程复位。
  const reloadFrame = () => {
    setTick((v) => v + 1);
  };

  return (
    <div
      style={{
        maxHeight: 480,
        overflow: 'auto',
        border: `1px solid ${token.colorBorderSecondary}`,
        borderRadius: 8,
        padding: 8,
      }}
    >
      {creating ? (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '12px 0' }}>
          <Spin size="small" />
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.iv.phase.creating' })}
          </Typography.Text>
        </div>
      ) : isActive ? (
        endpoint && !noViewer ? (
          <>
            {/* add-iv-workstation-flavors 2.3：终端帧不依赖远端分辨率，按容器
                宽 + 既有兜底比例（16:9）渲染；地址仍只经 ivViewerUrl 单点。 */}
            <iframe
              key={`${endpoint}-${tick}`}
              title={liveTitle}
              src={ivViewerUrl(endpoint)}
              onLoad={handleFrameLoad}
              style={{
                display: 'block',
                width: '100%',
                aspectRatio: '16 / 9',
                maxHeight: 420,
                border: 'none',
                borderRadius: 6,
                background: '#000',
              }}
            />
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                marginTop: 6,
                flexWrap: 'wrap',
              }}
            >
              <span
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: '50%',
                  background: token.colorError,
                  flexShrink: 0,
                }}
              />
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {liveTitle} · {embeddedHint}
              </Typography.Text>
              <Button size="small" onClick={openPopup}>
                {intl.formatMessage({ id: 'projects.iv.vnc.expand' })}
              </Button>
              <Button
                size="small"
                type="text"
                icon={<ReloadOutlined />}
                onClick={reloadFrame}
                title={intl.formatMessage({ id: 'projects.iv.vnc.reload' })}
                aria-label={intl.formatMessage({ id: 'projects.iv.vnc.reload' })}
              />
            </div>
          </>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {noViewer
              ? intl.formatMessage({ id: 'projects.iv.live.unavailable' })
              : intl.formatMessage({ id: 'projects.iv.inline.starting' })}
          </Typography.Text>
        )
      ) : (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>
            {intl.formatMessage({ id: 'projects.iv.vnc.frozen' })}
          </Tag>
          {endpoint ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {endpoint}
            </Typography.Text>
          ) : null}
        </div>
      )}
      <div style={{ marginTop: 8 }}>
        <Button size="small" type="link" onClick={onOpenFull} style={{ paddingInline: 0 }}>
          {intl.formatMessage({ id: 'projects.iv.inline.fullView' })}
        </Button>
      </div>
    </div>
  );
}
