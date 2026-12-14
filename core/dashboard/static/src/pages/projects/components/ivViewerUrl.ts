// ivViewerUrl.ts — 集成验证 noVNC 实况与 JSONL 日志回放地址单点（嵌入形态感知，
// 2026-12-11；logs 助手 2026-12-12 code-review item 409f5cdc4635 补齐）。
//
// 为什么需要单点：dashboard 经 dsh 的 fenix-dashboard-bridge 以 `/fenix-dashboard/`
// 前缀同源反代嵌入 dsh web；普通 API 请求经 embedMount.withApiBase 前缀化，而 VNC
// 地址曾写死根相对路径 `/api/playgroup/viewer/<endpoint>/`——嵌入视图里落到 dsh
// 根路径（bridge 前缀外 404 "not found"，时间轴内嵌 iframe 黑屏）。
//
// 第二层：noVNC 的画面流走 WebSocket，而 dsh WebServer 只把升级请求交给精确路径
// 注册的 registerUpgrade 路由（未命中直接销毁连接），逐轮不同的
// `/api/playgroup/viewer/<endpoint>/websockify` 无法逐条注册。bridge 因此注册**一条
// 固定**路由 `<apiBase>/api/playgroup/viewer/websockify`，端点名经查询串携带；
// 嵌入态给 noVNC 页面传 `path` 参数（noVNC 以 new URL(path, location.href) 解析
// WebSocket 地址）指向它，bridge 再改写回 dashboard 的动态路径。
//
// 纯观察（2026-12-14 用户指令「vnc 窗口修改为是纯观察的，现在 vnc 窗口是一个
// 可操控环境」）：viewer 地址恒带 `view_only=1`——noVNC 以查询串初始化只读
//（真机实证：带参时设置面板「View Only」勾选，不带时不勾选）。工位由 agent 经
// playgroup CLI 操作，观察者的键鼠不得进入被测桌面；地址经本单点拼装，时间轴
// 内嵌帧与「弹出实况窗口」同时生效。独立形态（直连 dashboard）noVNC 仍用相对
// `websockify`。
import { isEmbedMode, withApiBase } from '../../../utils/embedMount.ts';

/** 固定 WebSocket 升级路径（上游相对路径，不含桥接前缀）；端点名经查询串 endpoint= 携带。 */
export const IV_VIEWER_WEBSOCKET_PATH = '/api/playgroup/viewer/websockify';

/** noVNC 只读参数（纯观察）。 */
export const IV_VIEWER_READONLY_QUERY = 'view_only=1';

/** noVNC 实况页地址（时间轴内嵌 iframe 与「弹出实况窗口」共用；恒带 view_only=1）。 */
export function ivViewerUrl(endpoint: string): string {
  const page = withApiBase(`/api/playgroup/viewer/${encodeURIComponent(endpoint)}/`);
  const params: string[] = [IV_VIEWER_READONLY_QUERY];
  if (isEmbedMode()) {
    const websocket = `${withApiBase(IV_VIEWER_WEBSOCKET_PATH)}?endpoint=${encodeURIComponent(endpoint)}`;
    // 整体转义：noVNC getQueryVar 以 [^&#]* 捕获原值后 decodeURIComponent，未转义的
    // `?`/`=`/`&` 会截断或污染参数
    params.unshift(`path=${encodeURIComponent(websocket)}`);
  }
  return `${page}?${params.join('&')}`;
}

/** 集成验证 JSONL 日志回放页地址（弹窗终态轮「弹出实况窗口」与页脚「查看完整
 *  JSONL 日志」共用，code-review item 409f5cdc4635）。地址经 window.open 浏览器
 *  直接导航、不经 services 层 fetch，withApiBase 前缀化须在此自理（先例：
 *  services 层 projectFileRawUrl 同款口径）。纯 HTTP 文档（JSONL 尾读），无
 *  viewer 页的 WebSocket 升级问题；独立形态（缺省 apiBase）逐字节零变化。 */
export function ivLogsUrl(endpoint: string): string {
  return withApiBase(`/api/playgroup/logs/${encodeURIComponent(endpoint)}`);
}
