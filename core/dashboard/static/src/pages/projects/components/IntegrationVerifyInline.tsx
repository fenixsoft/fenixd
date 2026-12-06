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
import { Button, Spin, Tag, Typography, theme } from 'antd';
import { useEffect, useState, type SyntheticEvent } from 'react';
import { useIntl } from '@umijs/max';

export default function IntegrationVerifyInline({
  endpoint,
  status,
  phase,
  spec,
  roundNo,
  onOpenFull,
}: {
  endpoint: string;
  status: string;
  phase?: string;
  spec: string;
  roundNo: number;
  onOpenFull: () => void;
}) {
  const intl = useIntl();
  const { token } = theme.useToken();
  const isActive = status === 'queued' || status === 'running';
  const creating = isActive && phase === 'creating';
  // 自愈刷新限定在未出画窗口期（code-review item 4eb69e2ba1ff）：容器 create
  // 尾段端点尚未注册时 viewer 反代返回 not registered 文案，15s 自愈覆盖该
  // 窗口；onLoad 对失败文案同样触发（错误体也是同源文档），故以文档文本含
  // 反代失败签名判「未出画」、否则判画面就绪并停止周期重载——正常态不再
  // 每 15s 整帧重挂、反复断开重连 noVNC 流。
  const [tick, setTick] = useState(0);
  const [frameReady, setFrameReady] = useState(false);
  useEffect(() => {
    if (!isActive || !endpoint || frameReady) return;
    const t = setInterval(() => setTick((v) => v + 1), 15000);
    return () => clearInterval(t);
  }, [isActive, endpoint, frameReady]);

  const handleFrameLoad = (e: SyntheticEvent<HTMLIFrameElement>) => {
    const text = e.currentTarget.contentDocument?.documentElement?.textContent ?? '';
    setFrameReady(!text.includes('playgroup viewer not registered'));
  };

  const openPopup = () => {
    if (!endpoint) return;
    window.open(
      `/api/playgroup/viewer/${encodeURIComponent(endpoint)}/`,
      'ivvnc',
      'width=960,height=620',
    );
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
        endpoint ? (
          <>
            <iframe
              key={`${endpoint}-${tick}`}
              title={`iv-vnc-${spec}-${roundNo}`}
              src={`/api/playgroup/viewer/${encodeURIComponent(endpoint)}/`}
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
                {intl.formatMessage({ id: 'projects.iv.vnc.live' }, { endpoint })} ·{' '}
                {intl.formatMessage({ id: 'projects.iv.vnc.embeddedHint' })}
              </Typography.Text>
              <Button size="small" onClick={openPopup}>
                {intl.formatMessage({ id: 'projects.iv.vnc.expand' })}
              </Button>
            </div>
          </>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.iv.inline.starting' })}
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
