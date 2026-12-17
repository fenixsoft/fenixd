// VncLiveFrame.tsx — 集成验证 VNC 实况帧（时间轴节点内嵌面板与弹窗 VNC
// 入口卡共用；2026-12-14 用户指令「VNC 窗口不要显示边框和左右黑边，按照
// 桌面大小显示宽度，左对齐」）。
//
// 帧尺寸按远端桌面的真实分辨率等比推导（fitVncFrame）：viewer 与 dashboard
// 同源（地址单源 ivViewerUrl），帧加载后轮询读 noVNC 画面 canvas 的帧缓冲
// 尺寸——canvas.width/height 即桌面分辨率，noVNC 的视口缩放只改 CSS 尺寸
// 不动它；读不到（未出画 / 反代错误体 / 跨源）按 16:9 兜底。容器宽首帧测量
// + ResizeObserver 跟随。帧本身不画边框、不铺黑底。
//
// 纯观察（2026-12-14 用户指令「vnc 窗口修改为是纯观察的，现在 vnc 窗口是一个
// 可操控环境」）：iframe 不吃指针事件、不进 Tab 焦点序列——地址单点已带 noVNC
// 的 view_only=1，但 noVNC 设置面板里的「View Only」开关等控件都在 iframe 内，
// 不封指针事件的话观察者仍能把它点回可操控。帧内画面的尺寸轮询走同源 DOM 读，
// 不依赖指针事件。
import { useEffect, useEffectEvent, useRef, useState, type SyntheticEvent } from 'react';
import { fitVncFrame } from '@/utils/vncFrame';

// 桌面分辨率轮询节拍：RFB 连接、远端改分辨率都要跟到；同源 DOM 读一次的
// 成本可忽略
const DESKTOP_POLL_MS = 500;

function readDesktopSize(doc: Document | null | undefined): { width: number; height: number } | null {
  if (!doc) return null;
  // noVNC 把画面画进 <canvas>（另有一枚鼠标光标小 canvas）——取面积最大者
  let best: HTMLCanvasElement | null = null;
  for (const canvas of Array.from(doc.querySelectorAll('canvas'))) {
    if (
      canvas.width > 0 &&
      canvas.height > 0 &&
      (!best || canvas.width * canvas.height > best.width * best.height)
    ) {
      best = canvas;
    }
  }
  return best ? { width: best.width, height: best.height } : null;
}

export default function VncLiveFrame({
  src,
  title,
  maxHeight = 420,
  frameKey = 0,
  onFrameLoad,
  onFrameSize,
}: {
  src: string;
  title: string;
  /** 帧高封顶（px）；宽随桌面比例，最高到这个高度 */
  maxHeight?: number;
  /** 重挂键：调用方自愈重载时递增，iframe 整帧重载 */
  frameKey?: number | string;
  /** iframe load 透传（调用方据文档文本判画面是否就绪） */
  onFrameLoad?: (event: SyntheticEvent<HTMLIFrameElement>) => void;
  /** 推导出的帧像素尺寸变化（宽/高随容器宽与远端桌面分辨率变化）——
   *  调用方据此让并排的另一栏与之等高 */
  onFrameSize?: (size: { width: number; height: number }) => void;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [wrapWidth, setWrapWidth] = useState(0);
  const [desktop, setDesktop] = useState<{ width: number; height: number } | null>(null);

  // 容器宽：首帧同步测量 + ResizeObserver 跟随（节点折叠展开、窗口缩放）
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => setWrapWidth(el.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // 远端桌面分辨率：同源读 canvas 帧缓冲尺寸；同值不重渲染
  useEffect(() => {
    const read = () => {
      try {
        const next = readDesktopSize(frameRef.current?.contentDocument);
        if (next) {
          setDesktop((prev) =>
            prev && prev.width === next.width && prev.height === next.height ? prev : next,
          );
        }
      } catch {
        // 导航中 / 跨源：保持上次值，下一拍再读
      }
    };
    read();
    const timer = setInterval(read, DESKTOP_POLL_MS);
    return () => clearInterval(timer);
  }, [src]);

  // 重挂（frameKey 自愈/手动重载）或换端点（src 变更）后 contentDocument
  // 短暂是空白页，上方轮询读到 null 不落库会沿用上一帧的旧桌面分辨率——
  // 新画面出画前按上一端点的分辨率排版。复位为 null 回落 16:9 兜底
  // （code-review item 8595c0470a01）；置于轮询 effect 之后，src 变更的同一
  // 次提交里复位最后执行，压过轮询首拍可能读到的旧文档值。
  useEffect(() => {
    setDesktop(null);
  }, [src, frameKey]);

  const fit = fitVncFrame(wrapWidth, maxHeight, desktop);
  // 容器宽未测得（SSR / 首帧）：回落修复前的 CSS 形态，测量后即刻切换
  const measured = fit.width > 0;
  // 尺寸回调用 useEffectEvent 承载：effect 内始终读到本次提交的最新回调，
  // 渲染期零副作用，也避免把回调放进上方 effect 的依赖
  const emitFrameSize = useEffectEvent((size: { width: number; height: number }) => {
    onFrameSize?.(size);
  });
  useEffect(() => {
    if (measured) emitFrameSize(fit);
  }, [measured, fit.width, fit.height]);
  return (
    <div ref={wrapRef} style={{ width: '100%' }}>
      <iframe
        ref={frameRef}
        key={frameKey}
        title={title}
        src={src}
        onLoad={onFrameLoad}
        tabIndex={-1}
        style={{
          display: 'block',
          pointerEvents: 'none',
          width: measured ? `${fit.width}px` : '100%',
          height: measured ? `${fit.height}px` : undefined,
          aspectRatio: measured ? undefined : '16 / 9',
          maxHeight,
          border: 'none',
        }}
      />
    </div>
  );
}
