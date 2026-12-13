# -*- coding: utf-8 -*-
"""test_dashboard_project_files_routes.py — /files/ 工作区根直射路由测试。

add-project-files-serving：GET /files/<project>/<relpath> 把**已注册工作区根**
映射到 URL 路径段，伺服工作区内白名单后缀文件。与 /proto/（钉死在
.fenix/prototypes/<spec>/）的区别是不限定子目录，页面相对引用按工作区根
解析；服务于 fenix-ppt 这类「工作区即产物、deck 直接伺服源目录」的场景。

用 conftest._TestServer 直起实例（同 test_dashboard_prototype_routes），
覆盖：happy path（嵌套子目录 / 含空格文件名 / 无尾斜杠 301 / 根目录）、
../ 相对引用可达、防穿越（「..」、NUL、symlink 越界）、后缀白名单、
未注册项目 404、非 /api/ POST 405 不变量。
"""

from pathlib import Path

import pytest

from conftest import Registry, _TestServer, make_project

DECK_INDEX = "<!doctype html><html><body><h1>deck</h1></body></html>"
SLIDE_HTML = "<!doctype html><html><body><p>slide-01</p></body></html>"
BASE_CSS = "/* base */\nbody{margin:0}\n"


def _make_ws(tmp_path: Path) -> tuple[Path, _TestServer]:
    """注册一个 ws-a 工作区，铺 deck（slides/ 子目录）与共享 assets/。"""
    root = make_project(tmp_path)
    deck = root / "mydeck"
    (deck / "slides").mkdir(parents=True)
    (deck / "index.html").write_text(DECK_INDEX, encoding="utf-8")
    (deck / "slides" / "01-cover.html").write_text(SLIDE_HTML, encoding="utf-8")
    assets = root / "assets"
    (assets / "themes").mkdir(parents=True)
    (assets / "base.css").write_text(BASE_CSS, encoding="utf-8")
    (assets / "themes" / "clean.css").write_text("/* t */\n", encoding="utf-8")
    (assets / "my font.woff2").write_bytes(b"wOF2fake")
    (assets / "runtime.js").write_text("// rt\n", encoding="utf-8")
    # 不该外泄的文件
    (root / "secret.py").write_text("PASSWORD = 'x'\n", encoding="utf-8")
    (root / "cfg.yaml").write_text("port: 1\n", encoding="utf-8")
    cfg = tmp_path / "dashboard.yaml"
    reg = Registry(config_path=cfg)
    reg.save({"port": 8787, "projects": [{"name": "ws-a", "path": str(root)}],
              "scan_dirs": []})
    return root, _TestServer(reg, tmp_path)


@pytest.fixture()
def ws_srv(tmp_path):
    root, srv = _make_ws(tmp_path)
    yield root, srv
    srv.stop()


class TestProjectFilesServing:
    """GET /files/<project>/<relpath> 静态伺服。"""

    def test_nested_deck_index_trailing_slash(self, ws_srv):
        _, srv = ws_srv
        status, ctype, body = srv.get("/files/ws-a/mydeck/", raw=True)
        assert status == 200
        assert "text/html" in ctype
        assert DECK_INDEX.encode() in body

    def test_nested_deck_index_no_slash_301(self, ws_srv):
        _, srv = ws_srv
        status, headers, body = srv.get_ex("/files/ws-a/mydeck?x=1")
        assert status == 301
        assert headers.get("Location") == "/files/ws-a/mydeck/?x=1"
        assert body == b""

    def test_subdir_page(self, ws_srv):
        _, srv = ws_srv
        status, ctype, body = srv.get("/files/ws-a/mydeck/slides/01-cover.html", raw=True)
        assert status == 200
        assert "text/html" in ctype
        assert b"slide-01" in body

    def test_shared_assets_relative_to_workspace_root(self, ws_srv):
        # deck 页面用 ../../assets/ 引用工作区根下共享资产：URL 按工作区根
        # 解析即 /files/ws-a/assets/...，无需改写路径（源码型 .js 不在此
        # 断言：其放行受 token 态闸约束，见下方两个专项用例）
        _, srv = ws_srv
        status, ctype, body = srv.get("/files/ws-a/assets/base.css", raw=True)
        assert status == 200
        assert "text/css" in ctype
        assert BASE_CSS.encode() in body
        status, ctype, body = srv.get("/files/ws-a/assets/themes/clean.css", raw=True)
        assert status == 200
        status, ctype, _ = srv.get("/files/ws-a/assets/my%20font.woff2", raw=True)
        assert status == 200
        assert "font/woff2" in ctype

    def test_source_assets_gated_without_token(self, ws_srv):
        # code-review item 883813eccc97（security）：/files/ 通道源码型资产
        # （.js/.mjs）仅在 token 配置态放行；token 未配置（公网隧道未鉴权
        # 态）一律 404，与「文件不存在」不可区分
        _, srv = ws_srv
        assert srv.get("/files/ws-a/assets/runtime.js", raw=True)[0] == 404

    def test_source_assets_served_when_token_configured(self, ws_srv, monkeypatch):
        # token 配置态（运营方已按鉴权态部署）：源码型资产照常伺服。
        # token 单源在 base._dashboard_access_token 每请求读环境变量，
        # _TestServer 进程内直起，monkeypatch 即时生效
        monkeypatch.setenv("FENIX_DASHBOARD_TOKEN", "test-token")
        _, srv = ws_srv
        status, ctype, _ = srv.get("/files/ws-a/assets/runtime.js", raw=True)
        assert status == 200
        assert "javascript" in ctype

    def test_workspace_root_redirects_to_index(self, ws_srv):
        # /files/ws-a/ 直指工作区根：无 index.html 时 404（不越界读 .fenix）
        _, srv = ws_srv
        status, _, _ = srv.get("/files/ws-a/", raw=True)
        assert status == 404

    def test_traversal_rejected(self, ws_srv):
        _, srv = ws_srv
        for p in (
            "/files/ws-a/../etc/passwd",
            "/files/ws-a/mydeck/../../secret.py",
            "/files/ws-a/%2e%2e/%2e%2e/etc/passwd",
        ):
            status, _, _ = srv.get(p, raw=True)
            assert status in (403, 404), p

    def test_nul_rejected_not_500(self, ws_srv):
        _, srv = ws_srv
        status, _, _ = srv.get("/files/ws-a/mydeck/%00.html", raw=True)
        assert status in (403, 404)

    def test_symlink_escape_rejected(self, ws_srv, tmp_path):
        root, srv = ws_srv
        outside = tmp_path / "outside.txt"
        outside.write_text("leak", encoding="utf-8")
        link = root / "mydeck" / "leak.txt"
        try:
            link.symlink_to(outside)
        except OSError:
            pytest.skip("symlink not permitted")
        status, _, body = srv.get("/files/ws-a/mydeck/leak.txt", raw=True)
        assert status == 403
        assert b"leak" not in body

    def test_extension_whitelist(self, ws_srv):
        # 白名单外后缀（源码 / yaml 配置）404，与「文件不存在」不可区分
        _, srv = ws_srv
        assert srv.get("/files/ws-a/secret.py", raw=True)[0] == 404
        assert srv.get("/files/ws-a/cfg.yaml", raw=True)[0] == 404

    def test_unregistered_project_404(self, ws_srv):
        _, srv = ws_srv
        assert srv.get("/files/nope/mydeck/", raw=True)[0] == 404

    def test_project_segment_unsafe_403(self, ws_srv):
        _, srv = ws_srv
        assert srv.get("/files/..%2F/etc/x.html", raw=True)[0] in (403, 404)

    def test_post_not_allowed(self, ws_srv):
        _, srv = ws_srv
        status, _ = srv.post("/files/ws-a/mydeck/")
        assert status == 405

    def test_no_store_cache_header(self, ws_srv):
        _, srv = ws_srv
        status, headers, _ = srv.get_ex("/files/ws-a/mydeck/index.html")
        assert status == 200
        assert "no-store" in headers.get("Cache-Control", "")

    def test_fenix_internal_files_not_served(self, ws_srv):
        # code-review item dba6c30c98f2（security）：.fenix/ 下内部 JSON 状态
        # （admin_alerts / feedback.json 等）不经本通道读出——以 . 开头的
        # 隐藏路径段一律拒绝，与 /proto/ 通道对 feedback.json 的设防同口径
        root, srv = ws_srv
        (root / ".fenix" / "prototypes" / "s1").mkdir(parents=True, exist_ok=True)
        (root / ".fenix" / "admin_alerts.json").write_text(
            '{"secret": 1}', encoding="utf-8")
        (root / ".fenix" / "prototypes" / "s1" / "feedback.json").write_text(
            '{"anchor": 1}', encoding="utf-8")
        assert srv.get(
            "/files/ws-a/.fenix/admin_alerts.json", raw=True)[0] in (403, 404)
        assert srv.get(
            "/files/ws-a/.fenix/prototypes/s1/feedback.json",
            raw=True)[0] in (403, 404)
        # URL 编码的隐藏段（%2E = .）同样拒绝
        assert srv.get(
            "/files/ws-a/%2Efenix/admin_alerts.json", raw=True)[0] in (403, 404)
