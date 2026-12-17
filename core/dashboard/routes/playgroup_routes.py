"""playgroup_routes.py — H19 playgroup 工位只读路由（add-playgroup-integration 1.2）。

三个 GET 端点（路由表注册见 routes/base.py _API_GET_ROUTES，mixin 挂载见
server.py DashboardHandler 基类链——与既有 H2..H18 mixin 同一惯例）：

- ``GET /api/playgroup/summary`` — 探测汇总（installed + 端点公开字段白名单）；
  未安装恒 200 + ``installed:false`` 空载荷（spec「API 路由契约」，不 5xx）。
- ``GET /api/playgroup/logs/<endpoint>`` — JSONL 操作日志尾读（最新在前、
  坏行计 skipped）；端点名 charset 白名单 + resolve 归属校验双防线。
- ``GET /api/playgroup/viewer/<endpoint>/<path>`` — noVNC viewer 同源反代
  （design D3）：仅转发 registry 登记 viewer 地址（SSRF 白名单源
  ``playgroup_data.get_viewer_target``）；普通 GET 经 http.client 转发，
  WebSocket 升级请求走原始 TCP 双向隧道透传握手与帧（noVNC websockify）。

解耦硬约束（design D5）：本模块与 data/playgroup 同属 playgroup 集成面，
fenix 核心车道 MUST NOT import（守卫测试固化）；全部故障映射 200 空载荷
或 4xx，MUST NOT 5xx、MUST NOT 拖垮其他路由（探测子进程 5s 超时 + TTL 缓存
在 data 层承担）。

viewer 反代错误语义：上游不可达/未登记一律 404（spec 明令 playgroup 侧故障
不产生 5xx；iframe 对 4xx 与 5xx 的降级呈现一致，语义损失可接受）。
"""

from __future__ import annotations

import logging
import re
import socket
import threading
import urllib.parse

from core.dashboard.data import playgroup as playgroup_data

logger = logging.getLogger("fenixd.dashboard.routes.playgroup_routes")

# 端点名 charset 白名单（registry 端点 id 实测形态 [a-z0-9-]+ 的放宽面）：
# 拒绝路径分隔符与空白——logs 端点用其拼文件名，viewer 端点用其查 registry，
# 双端点共用同一初筛；``..`` 字面量被下一行显式排除 + logs 端点 resolve
# 归属校验兜底（与 help_routes 同构双保险）
PLAYGROUP_ENDPOINT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# viewer HTTP 转发响应体字节上限（noVNC 静态资产 KB 级；上限只为防御
# 上游异常时读入超大 body 拖住 HTTP 线程，超出即截断）
_VIEWER_PROXY_MAX_BODY = 16 * 1024 * 1024
# viewer HTTP 转发连接超时（秒）：viewer 与 dashboard 同机（127.0.0.1 绑定），
# 10s 足够覆盖本地静态资产读取
_VIEWER_PROXY_TIMEOUT_SECONDS = 10.0
# viewer target_path 控制字符拒绝面（code-review e4d58fba5fec）：与 http.client
# 对请求 URL 的 InvalidURL 校验（[\x00-\x20\x7f]）同一拒绝面——CR/LF/裸空格/
# C0 控制字符/DEL 一律 400 拒绝。_proxy_viewer_http 路径本受 http.client 校验
# 天然保护；WebSocket 隧道路径以原始字节自拼请求行（无任何解析层兜底），缺
# 同等防线即构成请求行注入/请求走私（dashboard 为无鉴权管理 API，攻击成本低），
# 故在入口对拼接结果（base_path + path_suffix + 查询串）统一校验，两条路径
# 防线对齐。
_VIEWER_TARGET_FORBIDDEN_RE = re.compile(r"[\x00-\x20\x7f]")
# viewer 白名单透传头名（两条转发路径共用；HTTP 转发取前三个，WS 握手另含
# 其余及 Sec-WebSocket-* 前缀）。头 value 的 CR/LF/NUL 拒绝面（code-review
# 3726ca42f994）：http.server 对 obs-fold（续行）头保留内嵌 CRLF，白名单头值
# 直接拼进上游请求（http.client putheader 与 WS 原始字节自拼请求行均放行）
# 可注入额外头行击穿「剥离凭证头、白名单透传」安全决策，故转发前统一 400。
_VIEWER_FORWARDED_EXACT_HEADERS = frozenset(
    ("accept", "accept-language", "referer", "upgrade", "connection", "origin")
)
_VIEWER_HEADER_VALUE_FORBIDDEN_RE = re.compile(r"[\r\n\x00]")


class H19PlaygroupRoutesMixin:
    """H19 playgroup 工位只读路由。"""

    # ── GET /api/playgroup/summary ────────────────────────────────────

    def _api_playgroup_summary(self) -> dict:
        """探测汇总：data 层双面探测 + TTL 缓存（见 playgroup_data）。

        任何 playgroup 侧故障已在 data 层折叠为未安装语义，本层不抛错、
        恒 200（spec「summary 在未安装机器返回空数据标志」）。
        """
        return playgroup_data.get_playgroup_summary()

    # ── GET /api/playgroup/logs/<endpoint> ────────────────────────────

    def _api_playgroup_logs(self, endpoint: str) -> None:
        """JSONL 操作日志尾读（最新在前）。未安装 → 200 空载荷（非 404：
        spec「API 未安装返回 200+空载荷」，前端按 installed 标志整块隐藏）。"""
        endpoint = str(endpoint or "")
        if (
            not endpoint
            or not re.fullmatch(PLAYGROUP_ENDPOINT_RE, endpoint)
            or endpoint in (".", "..")
        ):
            self._error(400, "invalid playgroup endpoint")
            return
        # resolve 归属校验（与 help_routes._api_help_doc 同构的第二道防线，
        # 兑现模块头「charset 白名单 + resolve 归属校验双防线」承诺）：
        # 解析后目标文件必须仍位于 logs 目录内
        logs_dir = (
            playgroup_data._resolve_playgroup_home(None) / "logs"
        ).resolve()
        target = (logs_dir / f"{endpoint}.jsonl").resolve()
        if not target.is_relative_to(logs_dir):
            self._error(400, "invalid playgroup endpoint")
            return
        summary = playgroup_data.get_playgroup_summary()
        if not summary.get("installed"):
            self._json(
                {
                    "installed": False,
                    "endpoint": endpoint,
                    "entries": [],
                    "skipped": 0,
                    "file_found": False,
                }
            )
            return
        result = playgroup_data.read_log_tail(endpoint)
        result["installed"] = True
        self._json(result)

    # ── GET /api/playgroup/viewer/<endpoint>/<path>（design D3）───────

    def _api_playgroup_viewer(self, endpoint: str, rest: str) -> None:
        """viewer 同源反代：仅转发 registry 登记 viewer 地址（防 SSRF）。

        - endpoint 未登记 / viewer 未登记（物理机端点 viewer=null）→ 404
          拒绝，不建立转发连接（spec「非 registry 地址被代理拒绝」）；
        - 仅 GET/HEAD 放行（其余方法 405；方法校验先于 Upgrade 分支——
          code-review 0e518bd14052：非 GET 请求携带 Upgrade 头不得借道
          隧道绕过方法纪律、被静默改写为 GET）；
        - GET + Upgrade:websocket → 原始 TCP 双向隧道（握手字节与后续帧全
          透传），本 handler 阻塞至隧道断开才返回（连接由隧道独占，比照
          SSE 长连接先例占用请求线程；noVNC 每页面恰一条 WS，量级可接受）；
        - 其余普通 GET/HEAD → http.client 转发（响应体截断上限见模块常量）。
        """
        endpoint = str(endpoint or "")
        if (
            not endpoint
            or not re.fullmatch(PLAYGROUP_ENDPOINT_RE, endpoint)
            or endpoint in (".", "..")
        ):
            self._error(400, "invalid playgroup endpoint")
            return
        target = playgroup_data.get_viewer_target(endpoint)
        if target is None:
            # 未登记地址：SSRF 白名单拒绝（不区分「端点不存在」与「无 viewer」，
            # 不给探测面喂信息）
            self._error(404, "playgroup viewer not registered")
            return
        path_suffix = rest if rest.startswith("/") else f"/{rest or ''}"
        raw_query = urllib.parse.urlsplit(self.path).query
        target_path = target["base_path"].rstrip("/") + path_suffix
        if raw_query:
            target_path += f"?{raw_query}"
        if _VIEWER_TARGET_FORBIDDEN_RE.search(target_path):
            # 控制字符注入拒绝面（code-review e4d58fba5fec）：rest 经路由层
            # unquote 后可能携带 CR/LF 等字面量；HTTP 路径由 http.client 的
            # InvalidURL 校验兜底，隧道路径自拼请求行无解析层保护，统一在
            # 入口 400 拒绝（错误语义与 endpoint charset 校验的 400 同构）
            self._error(400, "invalid playgroup viewer path")
            return
        if self.command not in ("GET", "HEAD"):
            self._drain_remaining_request_body()
            self._error(405, "Method Not Allowed")
            return
        # 头值控制字符拒绝面（code-review 3726ca42f994）：仅校验待透传的白名单
        # 头名，命中 CR/LF/NUL（obs-fold 内嵌 CRLF）即 400，两条转发路径统一
        for name, value in self.headers.items():
            lowered = name.lower()
            if (
                lowered in _VIEWER_FORWARDED_EXACT_HEADERS
                or lowered.startswith("sec-websocket-")
            ) and _VIEWER_HEADER_VALUE_FORBIDDEN_RE.search(value or ""):
                self._error(400, "invalid playgroup viewer header")
                return
        upgrade = (self.headers.get("Upgrade") or "").strip().lower()
        if "websocket" in upgrade:
            self._proxy_viewer_websocket(target, target_path)
            return
        self._proxy_viewer_http(target, target_path)

    def _proxy_viewer_http(self, target: dict, target_path: str) -> None:
        """普通 HTTP GET/HEAD 转发（http.client，上游状态码透传 + 体截断上限）。"""
        import http.client

        conn_cls = (
            http.client.HTTPSConnection
            if target["scheme"] == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(target["host"], target["port"], timeout=_VIEWER_PROXY_TIMEOUT_SECONDS)
        fwd_headers = {"Host": f"{target['host']}:{target['port']}"}
        for name in ("Accept", "Accept-Language", "Referer"):
            value = self.headers.get(name)
            if value:
                fwd_headers[name] = value
        try:
            conn.request(self.command or "GET", target_path, headers=fwd_headers)
            resp = conn.getresponse()
            data = resp.read(_VIEWER_PROXY_MAX_BODY)
            content_type = resp.getheader("Content-Type") or "application/octet-stream"
        except (OSError, http.client.HTTPException) as exc:
            # 上游 viewer 不可达（端口未存活/容器已停）：按模块头注记映射
            # 404 不产生 5xx；详情 logger.debug 留痕（低价值高频噪音）
            logger.debug("playgroup viewer 转发失败（%s）: %s", target_path, exc)
            self._error(404, "playgroup viewer upstream unavailable")
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass
        self._mark_response_started()
        # 上游状态码透传（code-review f7edf94d993b）：不再把上游 404/500 洗成
        # 200——客户端（noVNC/浏览器）可按状态码走降级分支，与上方「上游不可达
        # 映射 404」显式分支语义对称；reason 沿用上游短语（空则回落状态表）。
        self.send_response(int(resp.status), resp.reason or None)
        self.send_header("Content-Type", content_type)
        # 实时口径：viewer 资产不引入中介缓存（与全站 no-cache 纪律一致）
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def _proxy_viewer_websocket(self, target: dict, target_path: str) -> None:
        """WebSocket 升级请求透传：原始 TCP 双向隧道（design D3 主路径）。

        握手请求按白名单重建（仅替换 Host 指向 viewer 真实地址）——只透传
        Sec-WebSocket-Key/Version/Subprotocol/Extensions 等握手字段与
        Upgrade/Connection/Origin，剥离 Cookie/Authorization 等其余请求头
        （code-review ac2d4c905cfc：与 uidebug_proxy.cookie_header_from 同款
        安全决策——dashboard 与其他面板可能同源部署，浏览器在 dashboard
        origin 下的会话 cookie 不得随握手外泄给 registry 登记 viewer 主机；
        与 _proxy_viewer_http 白名单形态对齐）。101 响应与后续帧不经解析
        直接双向搬运（零协议实现，websockify 语义不受影响）。
        本方法阻塞至双向隧道任一侧断开（连接生命周期 = 隧道生命周期；
        noVNC websockify 会话级长连接，比照 SSE 长连接占用请求线程先例）。
        """
        client = self.connection
        lines = [f"GET {target_path} HTTP/1.1"]
        # 白名单透传（凭证剥离面见 docstring）：Sec-WebSocket-* 前缀覆盖
        # Key/Version/Protocol(Subprotocol)/Extensions，缺 Key/Upgrade/
        # Connection 任一项握手即失败，故全部保留
        for name, value in self.headers.items():
            lowered = name.lower()
            if lowered == "host":
                continue
            if lowered.startswith("sec-websocket-") or lowered in (
                "upgrade",
                "connection",
                "origin",
            ):
                lines.append(f"{name}: {value}")
        lines.append(f"Host: {target['host']}:{target['port']}")
        try:
            upstream = socket.create_connection(
                (target["host"], target["port"]), timeout=_VIEWER_PROXY_TIMEOUT_SECONDS
            )
            upstream.settimeout(None)
            client.settimeout(None)
            # 头部为 ASCII/latin-1 面（http.server 已按 latin-1 解析），replace 兜底
            upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace"))
            # 握手同段尾随早期帧收编（code-review item ff6d9cdbda87）：http.server
            # 经带缓冲的 self.rfile 解析请求头，客户端随握手同一 TCP 段先发的
            # WebSocket 帧（RFC 6455 允许不等 101 即发帧）可能滞留 rfile 缓冲区，
            # 裸 _pump 只从 connection 读会丢弃这些字节致双向挂起。临时非阻塞
            # peek 取残留（空缓冲返回 b'' 不阻塞），先写 upstream 再启动双向泵。
            pending = b""
            rfile = getattr(self, "rfile", None)
            if rfile is not None and hasattr(rfile, "peek"):
                try:
                    client.setblocking(False)
                    try:
                        buffered = rfile.peek(65536)
                    finally:
                        client.settimeout(None)
                    if buffered:
                        pending = rfile.read(len(buffered))
                except (OSError, ValueError):
                    pending = b""
            if pending:
                upstream.sendall(pending)
        except OSError as exc:
            logger.debug("playgroup viewer WS 上游连接失败: %s", exc)
            self._error(404, "playgroup viewer upstream unavailable")
            return
        # 隧道期连接不复用（双向字节流已失控，HTTP 层分帧失义）
        self._mark_response_started()
        self.close_connection = True

        def _pump(src, dst) -> None:
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                # 任一侧断开即半关两端，逼停对向泵的阻塞 recv
                for s in (src, dst):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        t_up = threading.Thread(
            target=_pump, args=(client, upstream), daemon=True, name="playgroup-ws-c2u"
        )
        t_down = threading.Thread(
            target=_pump, args=(upstream, client), daemon=True, name="playgroup-ws-u2c"
        )
        t_up.start()
        t_down.start()
        # handler 不返回 = 连接保持（见 docstring）；两泵均退出（会话终结）
        # 后才交还请求线程
        t_up.join()
        t_down.join()
