"""tests/test_dashboard_playgroup.py — playgroup 数据面与路由契约测试。

覆盖（add-playgroup-integration 1.3）：
- 探测双面语义（registry 缺失/损坏/不可解析、describe 超时/非零退出/
  installed:false → 统一未安装语义；双面命中 → 公开字段白名单载荷，
  SSH/凭据字段零泄漏）
- TTL 缓存（命中不再 spawn 子进程；force 强制重探；reset 清空）
- JSONL 尾读（最新在前、坏行容忍与 skipped 计数、尾窗伪影行不计、
  白名单字段与长字段截断、防穿越端点名拒绝）
- API 契约：未安装恒 200 + installed:false 空载荷（summary 与 logs）、
  installed 载荷形态、非法端点名 400
- viewer 反代 SSRF：未登记端点 / viewer 未登记（null）→ 404 拒绝；
  HTTP 转发（真实上游 + 查询串透传）；WebSocket 升级透传（握手 Host
  改写 + 帧双向回声）

探测路径全部经参数注入（home/repo_dir）或模块属性打桩隔离，测试不依赖
真实 ~/.fenix-playgroup（缺席机器同样全绿）。
"""
import http.server
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard import server as server_mod
from core.dashboard.data import playgroup as playgroup_data
from core.dashboard.registry import Registry

# _TestServer 已收敛至 tests/conftest.py（get 接口签名一致）
from conftest import _TestServer

# 模块导入期快照：autouse fixture 会把 describe_playgroup 打成「未安装」桩，
# 子进程封装实测用例经本引用恢复真身
_REAL_DESCRIBE = playgroup_data.describe_playgroup


@pytest.fixture()
def server_fx(tmp_path):
    proot = tmp_path / "proj-a"
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    reg = Registry(config_path=tmp_path / "dashboard.yaml")
    reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
              "scan_dirs": []})
    srv = _TestServer(reg, server_mod.STATIC_DIR)
    yield proot, srv
    srv.stop()


@pytest.fixture(autouse=True)
def _isolated_playgroup_env(tmp_path, monkeypatch):
    """探测面整体隔离到 tmp_path：home 注入 + describe 缺省未安装 + 缓存清空。

    read_registry / read_log_tail / get_viewer_target 均经
    _resolve_playgroup_home 解析家目录——monkeypatch 该单点即全链隔离；
    各用例可用注册表文件与 describe 打桩按需覆盖缺省形态。
    """
    home = tmp_path / "pg-home"
    home.mkdir()
    monkeypatch.setattr(
        playgroup_data, "_resolve_playgroup_home",
        lambda h=None: Path(h) if h is not None else home,
    )
    # 缺省 describe 面未命中（缺席基线）；双面用例自行覆盖本桩
    monkeypatch.setattr(
        playgroup_data, "describe_playgroup",
        lambda repo_dir=None, timeout=playgroup_data.DESCRIBE_TIMEOUT_SECONDS: None,
    )
    playgroup_data.reset_playgroup_cache()
    yield home
    playgroup_data.reset_playgroup_cache()


def _write_registry(home: Path, endpoints: list) -> None:
    home.joinpath("registry.json").write_text(
        json.dumps({"schema_version": 1, "endpoints": endpoints}),
        encoding="utf-8",
    )


_GOOD_ENDPOINT = {
    "id": "win11",
    "kind": "container",
    "ssh": {"host": "127.0.0.1", "port": 2223, "user": "fenixwork"},
    "driver": "MCP over SSH",
    "viewer": "http://127.0.0.1:8007",
    "creds_file": "/x/.env",
    "creds_key": "WINDOWS_PASSWORD",
    "health": "healthy",
    "driver_daemon": True,
}


# ── 探测双面语义（design D1）────────────────────────────────────────

class TestProbeSemantics:
    def test_registry_missing_not_installed(self, tmp_path, monkeypatch):
        # registry 面（文件不存在）未命中 → 未安装，且零子进程（快速路径）
        calls = []
        monkeypatch.setattr(
            playgroup_data, "describe_playgroup",
            lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(AssertionError("不应 spawn describe")),
        )
        payload = playgroup_data.get_playgroup_summary(home=tmp_path / "nope")
        assert payload["installed"] is False
        assert payload["endpoints"] == []
        assert calls == []

    def test_registry_corrupt_not_installed(self, tmp_path):
        home = tmp_path / "pg"
        home.mkdir()
        (home / "registry.json").write_text("{not json", encoding="utf-8")
        payload = playgroup_data.get_playgroup_summary(home=home)
        assert payload["installed"] is False

    def test_describe_timeout_maps_not_installed(self, tmp_path, monkeypatch):
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [_GOOD_ENDPOINT])

        def _hang(repo_dir=None, timeout=5.0):
            raise subprocess.TimeoutExpired(cmd="describe", timeout=timeout)

        monkeypatch.setattr(playgroup_data, "describe_playgroup", _hang)
        payload = playgroup_data.get_playgroup_summary(home=home)
        assert payload["installed"] is False
        assert payload["endpoints"] == []

    def test_describe_installed_false_maps_not_installed(self, tmp_path, monkeypatch):
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [_GOOD_ENDPOINT])
        monkeypatch.setattr(
            playgroup_data, "describe_playgroup",
            lambda repo_dir=None, timeout=5.0: {"installed": False},
        )
        payload = playgroup_data.get_playgroup_summary(home=home)
        assert payload["installed"] is False

    def test_double_hit_payload_whitelist(self, tmp_path, monkeypatch):
        """双面命中：公开载荷只含白名单字段，SSH/凭据面零泄漏。"""
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [_GOOD_ENDPOINT])
        monkeypatch.setattr(
            playgroup_data, "describe_playgroup",
            lambda repo_dir=None, timeout=5.0: {
                "installed": True,
                "playgroup_version": "0.1.0",
                "capabilities": {"cli": True, "viewer": True},
                "endpoints": [
                    _GOOD_ENDPOINT,
                    {"id": "physical", "kind": "physical", "viewer": None,
                     "health": "healthy", "driver_daemon": True},
                    {"id": "img-verify", "kind": "container",
                     "viewer": "http://127.0.0.1:8009",
                     "health": "unreachable", "driver_daemon": None},
                ],
            },
        )
        payload = playgroup_data.get_playgroup_summary(home=home)
        assert payload["installed"] is True
        assert payload["playgroup_version"] == "0.1.0"
        assert payload["capabilities"] == {"cli": True, "viewer": True}
        by_id = {e["id"]: e for e in payload["endpoints"]}
        # 字段白名单：任何端点条目不携带 ssh/creds 形态敏感面
        for ep in payload["endpoints"]:
            assert set(ep) == {
                "id", "kind", "health", "viewer_available", "driver_daemon",
                "flavor", "viewer_kind", "terminal_available",
            }
        assert "fenixwork" not in json.dumps(payload)
        assert "WINDOWS_PASSWORD" not in json.dumps(payload)
        assert by_id["win11"]["health"] == "healthy"
        assert by_id["win11"]["viewer_available"] is True
        # 旧 registry 缺 flavor/terminal：缺省 windows + vnc + terminal false
        assert by_id["win11"]["flavor"] == "windows"
        assert by_id["win11"]["viewer_kind"] == "vnc"
        assert by_id["win11"]["terminal_available"] is False
        # viewer 为 null 的物理机端点：viewer_available False（不可看实况）
        assert by_id["physical"]["viewer_available"] is False
        # unreachable 端点照常入列表（前端降级样式），字段不缺失
        assert by_id["img-verify"]["health"] == "unreachable"
        assert by_id["img-verify"]["driver_daemon"] is False

    def test_describe_subprocess_injection(self, tmp_path, monkeypatch):
        """子进程封装以 repo_dir 注入实测：成功/非零退出/超时三形态。"""
        monkeypatch.setattr(playgroup_data, "describe_playgroup", _REAL_DESCRIBE)
        repo = tmp_path / "repo"
        (repo / "playgroup").mkdir(parents=True)
        (repo / "playgroup" / "__init__.py").write_text("", encoding="utf-8")
        # 形态一：正常 JSON 输出
        (repo / "playgroup" / "__main__.py").write_text(
            "import json,sys\nprint(json.dumps({'installed': True, 'endpoints': []}))\n",
            encoding="utf-8",
        )
        ok = playgroup_data.describe_playgroup(repo_dir=str(repo), timeout=10)
        assert ok == {"installed": True, "endpoints": []}
        # 形态二：非零退出
        (repo / "playgroup" / "__main__.py").write_text(
            "import sys\nsys.exit(3)\n", encoding="utf-8"
        )
        assert playgroup_data.describe_playgroup(repo_dir=str(repo), timeout=10) is None
        # 形态三：超时
        (repo / "playgroup" / "__main__.py").write_text(
            "import time\ntime.sleep(5)\n", encoding="utf-8"
        )
        assert playgroup_data.describe_playgroup(repo_dir=str(repo), timeout=0.5) is None
        # 形态四：repo 不存在（playgroup 代码缺席）
        assert playgroup_data.describe_playgroup(
            repo_dir=str(tmp_path / "absent"), timeout=10
        ) is None


# ── TTL 缓存（design D1）────────────────────────────────────────────

class TestTtlCache:
    def test_cache_hit_skips_subprocess(self, monkeypatch):
        calls = {"describe": 0, "registry": 0}

        def _registry(registry_path=None, home=None):
            calls["registry"] += 1
            return {"endpoints": []}

        def _describe(repo_dir=None, timeout=5.0):
            calls["describe"] += 1
            return {"installed": True, "endpoints": []}

        monkeypatch.setattr(playgroup_data, "read_registry", _registry)
        monkeypatch.setattr(playgroup_data, "describe_playgroup", _describe)
        p1 = playgroup_data.get_playgroup_summary()
        p2 = playgroup_data.get_playgroup_summary()
        assert p1 is p2  # TTL 内命中缓存（同一载荷对象）
        assert calls == {"describe": 1, "registry": 1}
        # force 强制重探
        playgroup_data.get_playgroup_summary(force=True)
        assert calls == {"describe": 2, "registry": 2}
        # reset 清空
        playgroup_data.reset_playgroup_cache()
        playgroup_data.get_playgroup_summary()
        assert calls == {"describe": 3, "registry": 3}

    def test_injected_paths_bypass_cache(self, tmp_path):
        # 注入形态（测试隔离通道）不进缓存：同参数两次调用各探测一次
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [])
        before = playgroup_data.read_registry(home=home)
        assert before["endpoints"] == []
        a = playgroup_data.get_playgroup_summary(home=home)
        b = playgroup_data.get_playgroup_summary(home=home)
        assert a is not b
        assert a["installed"] is False and b["installed"] is False


# ── JSONL 尾读（design D4）──────────────────────────────────────────

class TestLogTail:
    def test_tail_newest_first_and_skip_bad_lines(self, tmp_path):
        home = tmp_path / "pg"
        (home / "logs").mkdir(parents=True)
        raw_lines = [
            json.dumps({"ts": "t1", "command": "exec", "endpoint": "win11",
                        "args": "hostname", "result": "ok", "outcome": "ok"}),
            "not a json line",  # 坏行 1
            json.dumps(["array"]),  # 坏行 2（顶层非 dict）
            json.dumps({"ts": "t2", "command": "drive", "endpoint": "win11",
                        "args": "get_desktop_state", "result": "r" * 5000,
                        "duration_ms": 12.5, "outcome": "ok"}),
            '{"truncated_half_line',  # 坏行 3（并发截断半行）
        ]
        path = home / "logs" / "win11.jsonl"
        path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
        res = playgroup_data.read_log_tail("win11", home=home)
        assert res["file_found"] is True
        assert res["skipped"] == 3
        assert [e["ts"] for e in res["entries"]] == ["t2", "t1"]  # 最新在前
        # 白名单字段 + 长字段截断（载荷卫生）
        entry = res["entries"][0]
        assert set(entry) <= set(playgroup_data._LOG_ENTRY_FIELDS)
        assert entry["result"].startswith("r")
        assert len(entry["result"]) < 1000
        assert entry["duration_ms"] == 12.5

    def test_limit_bounds_entries(self, tmp_path):
        home = tmp_path / "pg"
        (home / "logs").mkdir(parents=True)
        path = home / "logs" / "win11.jsonl"
        path.write_text(
            "\n".join(
                json.dumps({"ts": f"t{i}", "command": "exec"}) for i in range(10)
            ) + "\n",
            encoding="utf-8",
        )
        res = playgroup_data.read_log_tail("win11", home=home, limit=3)
        assert len(res["entries"]) == 3
        assert [e["ts"] for e in res["entries"]] == ["t9", "t8", "t7"]
        assert res["skipped"] == 0

    def test_file_missing_empty_payload(self, tmp_path):
        home = tmp_path / "pg"
        (home / "logs").mkdir(parents=True)
        res = playgroup_data.read_log_tail("ghost", home=home)
        assert res == {"endpoint": "ghost", "entries": [], "skipped": 0,
                       "file_found": False}

    def test_traversal_endpoint_rejected(self, tmp_path):
        for bad in ("../etc", "..", ".", "a/b", "a\\b", ""):
            res = playgroup_data.read_log_tail(bad, home=tmp_path)
            assert res["entries"] == []
            assert res["file_found"] is False

    def test_tail_window_boundary_drops_partial_line(self, tmp_path):
        """超大文件尾窗切中的首半行丢弃且不计 skipped（窗口伪影非坏行）。"""
        home = tmp_path / "pg"
        (home / "logs").mkdir(parents=True)
        path = home / "logs" / "big.jsonl"
        # 首行写成超长半行（> 2MB 窗口），其后是完好的尾部条目
        giant = "x" * (playgroup_data._LOG_TAIL_WINDOW_BYTES + 1024)
        tail_entries = [
            json.dumps({"ts": "t-older", "command": "exec", "outcome": "ok"}),
            json.dumps({"ts": "t-newest", "command": "exec", "outcome": "ok"}),
        ]
        path.write_text(
            giant + "\n" + "\n".join(tail_entries) + "\n", encoding="utf-8"
        )
        res = playgroup_data.read_log_tail("big", home=home)
        assert [e["ts"] for e in res["entries"]] == ["t-newest", "t-older"]
        assert res["skipped"] == 0


# ── viewer 反代目标解析（SSRF 白名单源）─────────────────────────────

class TestViewerTarget:
    def test_registered_viewer_parsed(self, tmp_path):
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [_GOOD_ENDPOINT])
        t = playgroup_data.get_viewer_target("win11", home=home)
        assert t == {"scheme": "http", "host": "127.0.0.1", "port": 8007,
                     "base_path": ""}

    def test_unregistered_or_null_viewer_rejected(self, tmp_path):
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [
            _GOOD_ENDPOINT,
            {"id": "physical", "viewer": None},
        ])
        assert playgroup_data.get_viewer_target("ghost", home=home) is None
        assert playgroup_data.get_viewer_target("physical", home=home) is None

    def test_registry_missing_rejected(self, tmp_path):
        assert playgroup_data.get_viewer_target("win11", home=tmp_path / "nope") is None

    def test_non_http_scheme_rejected(self, tmp_path):
        home = tmp_path / "pg"
        home.mkdir()
        _write_registry(home, [{"id": "weird", "viewer": "ftp://127.0.0.1:21"}])
        assert playgroup_data.get_viewer_target("weird", home=home) is None


# ── API 契约（HTTP 层）──────────────────────────────────────────────

class TestPlaygroupApi:
    def test_summary_not_installed_200_empty(self, server_fx):
        """缺席机器：summary 恒 200 + installed:false 空载荷（非 5xx）。"""
        _, srv = server_fx
        status, data = srv.get("/api/playgroup/summary")
        assert status == 200
        assert data["installed"] is False
        assert data["endpoints"] == []

    def test_summary_installed_shape(self, server_fx, _isolated_playgroup_env, monkeypatch):
        home = _isolated_playgroup_env
        _write_registry(home, [_GOOD_ENDPOINT])
        monkeypatch.setattr(
            playgroup_data, "describe_playgroup",
            lambda repo_dir=None, timeout=5.0: {
                "installed": True, "playgroup_version": "0.1.0",
                "capabilities": {"cli": True}, "endpoints": [_GOOD_ENDPOINT],
            },
        )
        _, srv = server_fx
        status, data = srv.get("/api/playgroup/summary")
        assert status == 200
        assert data["installed"] is True
        assert data["endpoints"][0]["id"] == "win11"

    def test_logs_not_installed_200_empty(self, server_fx):
        _, srv = server_fx
        status, data = srv.get("/api/playgroup/logs/win11")
        assert status == 200
        assert data["installed"] is False
        assert data["entries"] == []

    def test_logs_installed_reads_tail(self, server_fx, _isolated_playgroup_env, monkeypatch):
        home = _isolated_playgroup_env
        _write_registry(home, [_GOOD_ENDPOINT])
        monkeypatch.setattr(
            playgroup_data, "describe_playgroup",
            lambda repo_dir=None, timeout=5.0: {
                "installed": True, "endpoints": [_GOOD_ENDPOINT],
            },
        )
        (home / "logs").mkdir(exist_ok=True)
        (home / "logs" / "win11.jsonl").write_text(
            json.dumps({"ts": "t1", "command": "exec", "endpoint": "win11",
                        "args": "hostname", "result": "ok", "outcome": "ok"}) + "\n",
            encoding="utf-8",
        )
        _, srv = server_fx
        status, data = srv.get("/api/playgroup/logs/win11")
        assert status == 200
        assert data["installed"] is True
        assert data["entries"][0]["args"] == "hostname"

    def test_logs_invalid_endpoint_400(self, server_fx):
        _, srv = server_fx
        # charset 白名单外（含解码后路径分隔符的 %2F 编码形态）
        status, _ = srv.get("/api/playgroup/logs/a%2Fb")
        assert status == 400
        status, _ = srv.get("/api/playgroup/logs/bad%20name")
        assert status == 400


# ── viewer 反代（HTTP 转发 + WebSocket 隧道）────────────────────────

class _FakeViewerHandler(http.server.BaseHTTPRequestHandler):
    """最小假 viewer：记录命中路径，/vnc.html 回 200 文本，其余 404。"""

    hit_paths: list = []

    def do_GET(self):  # noqa: N802
        type(self).hit_paths.append(self.path)
        if self.path.startswith("/vnc.html"):
            body = b"<html>noVNC</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b"nope"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


class TestViewerProxy:
    def test_ssrf_unregistered_endpoint_404(self, server_fx, monkeypatch):
        monkeypatch.setattr(
            playgroup_data, "get_viewer_target", lambda endpoint, home=None: None
        )
        _, srv = server_fx
        status, _ = srv.get("/api/playgroup/viewer/ghost/")
        assert status == 404

    def test_ssrf_null_viewer_endpoint_404(self, server_fx, monkeypatch):
        # 物理机端点 viewer 未登记：同样 404 拒绝，不建立转发连接
        monkeypatch.setattr(
            playgroup_data, "get_viewer_target", lambda endpoint, home=None: None
        )
        _, srv = server_fx
        status, _ = srv.get("/api/playgroup/viewer/physical/")
        assert status == 404

    def test_http_relay_with_query(self, server_fx, monkeypatch):
        """普通 GET 转发：命中真实上游、查询串透传、body 原样回程。"""
        fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeViewerHandler)
        port = fake.server_address[1]
        thread = threading.Thread(target=fake.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(
                playgroup_data, "get_viewer_target",
                lambda endpoint, home=None: {
                    "scheme": "http", "host": "127.0.0.1", "port": port,
                    "base_path": "",
                },
            )
            _, srv = server_fx
            status, ctype, body = srv.get(
                "/api/playgroup/viewer/win11/vnc.html?autoconnect=1", raw=True
            )
            assert status == 200
            assert b"noVNC" in body
            assert "text/html" in ctype
            assert _FakeViewerHandler.hit_paths[-1] == "/vnc.html?autoconnect=1"
        finally:
            fake.shutdown()
            fake.server_close()

    def test_websocket_upgrade_tunnel(self, server_fx, monkeypatch):
        """WS 升级透传：握手 Host 改写、101 与帧双向搬运、会话结束 handler 返回。"""
        # 假 websockify：读握手头 → 回 101 → 之后收到的字节逐字节回声（帧透传）
        recv_holder = {}

        def fake_ws_server():
            srv_sock = socket.socket()
            srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv_sock.bind(("127.0.0.1", 0))
            srv_sock.listen(1)
            recv_holder["port"] = srv_sock.getsockname()[1]
            recv_holder["ready"].set()
            conn, _ = srv_sock.accept()
            recv_holder["conn"] = conn
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            recv_holder["handshake"] = buf
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
            )
            conn.settimeout(5)
            try:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    conn.sendall(data)  # 回声 = 帧透传判定
            except OSError:
                pass
            conn.close()
            srv_sock.close()

        recv_holder["ready"] = threading.Event()
        t = threading.Thread(target=fake_ws_server, daemon=True)
        t.start()
        assert recv_holder["ready"].wait(5)
        port = recv_holder["port"]
        monkeypatch.setattr(
            playgroup_data, "get_viewer_target",
            lambda endpoint, home=None: {
                "scheme": "http", "host": "127.0.0.1", "port": port,
                "base_path": "",
            },
        )
        _, srv = server_fx
        # 原始 socket 客户端发 WS 握手（经 dashboard 反代路径 + 查询串）
        client = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
        client.settimeout(10)
        client.sendall(
            f"GET /api/playgroup/viewer/win11/websockify?path=ws HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{srv.port}\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        # 读到 101（反代透传上游握手）
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = client.recv(4096)
            assert chunk, "隧道未透传握手响应"
            buf += chunk
        assert b"101 Switching Protocols" in buf
        # 上游收到的握手：Host 已改写为 viewer 地址、路径与查询串透传
        assert recv_holder["handshake"] is not None
        handshake = recv_holder["handshake"].decode("latin-1")
        assert handshake.startswith("GET /websockify?path=ws HTTP/1.1")
        assert f"Host: 127.0.0.1:{port}" in handshake
        assert "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" in handshake
        # 帧（裸字节）双向透传：发 → 原样回
        payload = b"\x81\x05hello"
        client.sendall(payload)
        echo = b""
        while len(echo) < len(payload):
            chunk = client.recv(4096)
            assert chunk, "隧道未透传帧"
            echo += chunk
        assert echo == payload
        client.close()
        t.join(timeout=5)


# ── 端点形态字段透出（add-iv-workstation-flavors 1.2）──────────────────


class TestEndpointFlavorFields:
    """summary 端点白名单新增 flavor / viewer_kind / terminal_available。"""

    @staticmethod
    def _summary(endpoints):
        return playgroup_data._build_summary_payload(
            {"endpoints": endpoints},
            {"installed": True, "endpoints": endpoints, "capabilities": {}},
        )

    def test_three_viewer_kinds(self):
        payload = self._summary([
            {"id": "win11", "flavor": "windows",
             "viewer": "http://127.0.0.1:8007", "terminal": None},
            {"id": "and1", "flavor": "android",
             "viewer": "http://127.0.0.1:8008", "terminal": None},
            {"id": "lin1", "flavor": "linux-ssh",
             "viewer": "http://127.0.0.1:8009",
             "terminal": "http://127.0.0.1:8009/terminal"},
        ])
        by_id = {e["id"]: e for e in payload["endpoints"]}
        assert by_id["win11"]["viewer_kind"] == "vnc"
        assert by_id["and1"]["viewer_kind"] == "vnc"
        assert by_id["lin1"]["viewer_kind"] == "terminal"
        assert by_id["lin1"]["terminal_available"] is True
        assert by_id["win11"]["terminal_available"] is False

    def test_ssh_endpoint_without_viewer_is_null(self):
        payload = self._summary([
            {"id": "lin2", "flavor": "linux-ssh", "terminal": "http://x/t"},
        ])
        ep = payload["endpoints"][0]
        assert ep["viewer_kind"] is None
        # terminal_available 按 terminal 字段原样（前端不提供终端实况入口）
        assert ep["terminal_available"] is True

    def test_missing_flavor_defaults_to_windows(self):
        payload = self._summary([
            {"id": "old", "viewer": "http://127.0.0.1:8010"},
        ])
        ep = payload["endpoints"][0]
        assert ep["flavor"] == "windows"
        assert ep["viewer_kind"] == "vnc"
        assert ep["terminal_available"] is False

    def test_capabilities_passthrough_without_fabrication(self):
        payload = playgroup_data._build_summary_payload(
            {"endpoints": []},
            {"installed": True, "endpoints": [],
             "capabilities": {"windows_ssh": True, "linux_ssh": False}},
        )
        assert payload["capabilities"] == {"windows_ssh": True, "linux_ssh": False}
        assert "android" not in payload["capabilities"]

    def test_flavor_from_registry_when_describe_omits(self):
        """形态字段只在 registry 原文登记时按 id 合并（describe 已有值优先）。"""
        payload = playgroup_data._build_summary_payload(
            {"endpoints": [{
                "id": "lin", "flavor": "linux-ssh", "terminal": "http://x/t",
            }]},
            {"installed": True, "capabilities": {},
             "endpoints": [{"id": "lin", "viewer": "http://127.0.0.1:8012"}]},
        )
        ep = payload["endpoints"][0]
        assert ep["flavor"] == "linux-ssh"
        assert ep["viewer_kind"] == "terminal"
        assert ep["terminal_available"] is True

    def test_sensitive_fields_not_exposed(self):
        payload = self._summary([{
            "id": "lin3", "flavor": "linux-ssh",
            "viewer": "http://127.0.0.1:8011",
            "ssh": {"host": "127.0.0.1", "port": 2223, "user": "u"},
            "adb": {"host": "127.0.0.1", "port": 5037},
            "creds_file": "/x/.env", "creds_key": "K",
        }])
        dumped = json.dumps(payload)
        assert "creds" not in dumped
        assert '"ssh"' not in dumped and '"adb"' not in dumped
