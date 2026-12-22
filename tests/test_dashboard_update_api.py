"""Dashboard 更新面三路由测试（add-auto-update 3.1）。

GET /api/update/status（缺文件 never-checked / 有文件回显）、
POST /api/update/check（业务失败 200+error、成功 200+ok）、
POST /api/update/apply（受理 200、并发 409+update-locked 机器码）。
真实 HTTP 验证（server_fx 临时端口），引擎函数经模块属性 monkeypatch 注入。

隔离：update 引擎的 ``STATUS_PATH``/``UPDATE_DIR`` 为 core.self_update 模块
级常量——测试 monkeypatch 到临时目录，全部读写落沙箱，不触真实 ~/.fenix。
"""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.self_update as self_update_mod  # noqa: E402
import core.self_update_apply as apply_mod  # noqa: E402


@pytest.fixture()
def update_env(monkeypatch, tmp_path):
    """状态文件路径 monkeypatch 到临时 update 目录。"""
    udir = tmp_path / "update-state"
    udir.mkdir()
    monkeypatch.setattr(self_update_mod, "UPDATE_DIR", udir)
    monkeypatch.setattr(self_update_mod, "STATUS_PATH", udir / "status.json")
    monkeypatch.setattr(self_update_mod, "PROGRESS_PATH", udir / "progress.json")
    monkeypatch.setattr(self_update_mod, "AUDITS_PATH", udir / "audits.jsonl")
    monkeypatch.setattr(self_update_mod, "APPLY_LOCK_PATH", udir / "apply.lock")
    return udir


def _write_status(udir: Path, payload: dict) -> None:
    (udir / "status.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class TestUpdateStatusRoute:
    def test_never_checked_shape(self, server_fx, update_env):
        proot, srv = server_fx
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["checked"] is False
        assert body["framework"] is None
        assert body["apply"] is None

    def test_apply_stale_flag_semantics(self, server_fx, update_env):
        # running 且最后活动超龄 → apply_stale=True（UI 提示可重触发）；
        # 新鲜 running / 终态 / 缺时间戳 → False（宁拒不误清）
        from core.self_update import APPLY_LOCK_STALE_S
        from core.timelib import now_utc, to_storage

        _, srv = server_fx
        old = to_storage(now_utc() - timedelta(seconds=APPLY_LOCK_STALE_S + 60))
        fresh = to_storage(now_utc() - timedelta(minutes=5))
        _write_status(update_env, {"apply": {"phase": "running",
                                             "started_at": old}})
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["apply_stale"] is True
        _write_status(update_env, {"apply": {"phase": "running",
                                             "started_at": fresh}})
        _, body = srv.get("/api/update/status")
        assert body["apply_stale"] is False
        _write_status(update_env, {"apply": {"phase": "running"}})
        _, body = srv.get("/api/update/status")
        assert body["apply_stale"] is False
        _write_status(update_env, {"apply": {"phase": "failed",
                                             "finished_at": old}})
        _, body = srv.get("/api/update/status")
        assert body["apply_stale"] is False

    def test_existing_status_roundtrip(self, server_fx, update_env):
        proot, srv = server_fx
        _write_status(update_env, {
            "framework": {"form": "artifact", "local_version": "v0.1.7",
                          "remote_version": "v0.1.8", "update_available": True},
            "plugins": {"form": "artifact", "local_version": "v0.1.2",
                        "update_available": False},
            "last_check_at": "2026-11-25T00:00:00Z",
            "apply": {"phase": "idle"},
        })
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["checked"] is True
        assert body["framework"]["update_available"] is True
        assert body["plugins"]["local_version"] == "v0.1.2"

    def test_malformed_apply_segment_degrades(self, server_fx, update_env):
        # code-review item 9c8369085a4f：apply 段为合法 JSON 非对象（手工
        # 编辑产物）时按空段降级，不再 AttributeError 兜成不透明 500
        _, srv = server_fx
        _write_status(update_env, {"checked": True, "apply": "running"})
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["apply_stale"] is False
        assert body["progress"] is None


class TestUpdateCheckRoute:
    def test_check_success(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx

        def fake_run_check(source, **kw):
            assert source == "dashboard"
            return {"framework": {"update_available": True}, "last_error": None}

        monkeypatch.setattr(self_update_mod, "run_check", fake_run_check)
        status, body = srv.post("/api/update/check")
        assert status == 200
        assert body["ok"] is True
        assert body["status"]["framework"]["update_available"] is True

    def test_check_business_failure_is_200_with_error(self, server_fx,
                                                      update_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(self_update_mod, "run_check", lambda *a, **k: {
            "framework": {}, "plugins": {}, "last_error":
                "查询 fenixsoft/fenix-harness releases/latest 失败: GitHub API 限流",
        })
        status, body = srv.post("/api/update/check")
        # 业务失败是检查结果而非 HTTP 错误（200 契约），前端按 ok 分支
        assert status == 200
        assert body["ok"] is False
        assert "限流" in body["error"]

    def test_check_success_status_carries_same_shape_as_get(self, server_fx,
                                                            update_env, monkeypatch):
        # 用户实测（2026-12-22）：点「立即检查」后卡片反而渲染「尚未执行过更新
        # 检查」空态——前端 setData(res.status) 直接消费本响应，而 status 曾是
        # status.json 原样（无 GET 侧装饰字段），data.checked 为 undefined 命中
        # `!data?.checked` 分支，直到 30s 轮询才被 GET 形状覆盖。POST 下发的
        # status MUST 与 GET /api/update/status 同形状（装饰单源）。
        _, srv = server_fx
        monkeypatch.setattr(self_update_mod, "run_check", lambda *a, **k: {
            "framework": {"update_available": True}, "last_error": None,
            "last_check_at": "2026-12-22T00:00:00Z"})
        status, body = srv.post("/api/update/check")
        assert status == 200 and body["ok"] is True
        st = body["status"]
        assert st["checked"] is True
        assert isinstance(st["enabled"], bool)
        assert st["apply_stale"] is False
        assert st["progress"] is None
        assert st["framework"]["update_available"] is True

    def test_check_failure_status_carries_checked_true(self, server_fx, update_env,
                                                       monkeypatch):
        # 失败分支同样被前端 setData 消费：last_error 已落盘（检查确实执行过），
        # status 缺 checked 会与「上次检查失败」Alert 并列渲染「从未检查」矛盾空态
        _, srv = server_fx
        monkeypatch.setattr(self_update_mod, "run_check", lambda *a, **k: {
            "framework": {}, "plugins": {}, "last_error": "GitHub API 限流"})
        status, body = srv.post("/api/update/check")
        assert body["ok"] is False
        assert body["status"]["checked"] is True

    def test_check_locked_inner_status_decorated(self, server_fx, update_env,
                                                 monkeypatch):
        # 锁被占：内层现态透传也走同一装饰——有现态 checked=True；无现态（首次
        # 检查即撞锁）回 never-checked 形状而非裸 {}（裸 {} 同样命中前端空态但
        # 语义上应是「尚未检查」而非「检查结果为空」）
        _, srv = server_fx
        monkeypatch.setattr(self_update_mod, "run_check", lambda *a, **k: {
            "skipped": "locked",
            "status": {"framework": {}, "last_check_at": "2026-12-22T00:00:00Z"}})
        status, body = srv.post("/api/update/check")
        assert body["ok"] is False
        assert body["status"]["checked"] is True
        monkeypatch.setattr(self_update_mod, "run_check",
                            lambda *a, **k: {"skipped": "locked", "status": {}})
        _, body = srv.post("/api/update/check")
        assert body["status"]["checked"] is False
        assert body["status"]["framework"] is None


class TestUpdateApplyRoute:
    def test_apply_accepted(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(apply_mod, "spawn_apply",
                            lambda **kw: {"ok": True, "pid": 4321})
        status, body = srv.post("/api/update/apply")
        assert status == 200
        assert body["ok"] is True
        assert body["pid"] == 4321

    def test_apply_conflict_409_with_machine_code(self, server_fx, update_env,
                                                  monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(apply_mod, "spawn_apply", lambda **kw: {
            "ok": False, "conflict": True, "error": "更新编排已在进行中"})
        status, body = srv.get("/api/update/status")  # 前置连接复用预热
        status, body = srv.post("/api/update/apply")
        assert status == 409
        assert body["code"] == "update-locked"

    def test_apply_spawn_failure_500(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(apply_mod, "spawn_apply", lambda **kw: {
            "ok": False, "conflict": False, "error": "编排进程拉起失败"})
        status, body = srv.post("/api/update/apply")
        assert status == 500
        assert "error" in body


@pytest.fixture()
def mirror_env(monkeypatch, tmp_path):
    """配置写读两端都指到临时文件（落盘单源 config_admin.USER_CONFIG_PATH；
    回读单源 self_update.USER_CONFIG_DIR——生产同为 ~/.fenix/config.yaml）。"""
    cfgdir = tmp_path / "fenix-config"
    cfgdir.mkdir()
    import core.dashboard.data as dash_data
    monkeypatch.setattr(dash_data, "USER_CONFIG_PATH", cfgdir / "config.yaml")
    monkeypatch.setattr(self_update_mod, "USER_CONFIG_DIR", cfgdir)
    return cfgdir


class TestUpdateMirrorRoute:
    """下载源自选两路由（2026-11-28 dashboard 设置页）。

    校验单源 core.self_update.normalize_mirror；落盘单源 config_admin.
    write_update_mirror（与设置页保存同 _CONFIG_WRITE_LOCK）。
    """

    def test_get_defaults_mirror(self, server_fx, mirror_env):
        # 2026-11-28 默认镜像通道：键缺失 → GET 回缺省镜像（ghfast）
        proot, srv = server_fx
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == self_update_mod.UPDATE_MIRROR_DEFAULT
        assert [p["id"] for p in body["presets"]] == ["official", "ghfast", "ghproxy"]

    def test_post_preset_persists_and_get_roundtrip(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/mirror", {
            "mirror": "https://ghfast.top/https://github.com"})
        assert status == 200
        assert body["ok"] is True
        assert body["mirror"] == "https://ghfast.top/https://github.com"
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["mirror"] == "https://ghfast.top/https://github.com"
        # 回读走引擎 load_update_config（编排进程同一路径，保存即生效）
        assert self_update_mod.load_update_config().mirror \
            == "https://ghfast.top/https://github.com"
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == "https://ghfast.top/https://github.com"

    def test_post_custom_tail_and_trailing_slash_normalized(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/mirror", {
            "mirror": "https://my-proxy.local:8443/https://github.com/"})
        assert status == 200
        assert body["mirror"] == "https://my-proxy.local:8443/https://github.com"

    def test_post_empty_back_to_official(self, server_fx, mirror_env):
        # 空串持久化为显式键（≠ 键缺失）：引擎 load 读回 ""（官方直连），
        # GET 回 ""（Radio 落在官方）——键缺失才会走缺省镜像通道。
        proot, srv = server_fx
        assert srv.post_json("/api/update/mirror", {
            "mirror": "https://ghfast.top/https://github.com"})[0] == 200
        status, body = srv.post_json("/api/update/mirror", {"mirror": ""})
        assert status == 200
        assert body["mirror"] == ""
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["mirror"] == ""
        assert self_update_mod.load_update_config().mirror == ""
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == ""

    def test_get_normalizes_hand_edited_value_to_preset(self, server_fx, mirror_env):
        # 2026-11-28 v0.2.4：GET 回读过 normalize_mirror 归一（剥尾斜杠等），
        # 保证与预设 URL 逐字相等——手工编辑 config 写出的带尾斜杠镜像否则
        # 会被前端 Radio 误显示成「自定义」（客户端真机截图抓出）。
        proot, srv = server_fx
        import yaml
        cfgp = mirror_env / "config.yaml"
        cfgp.write_text(
            "update:\n  mirror: https://ghfast.top/https://github.com/\n",
            encoding="utf-8")
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == "https://ghfast.top/https://github.com"

    def test_get_invalid_garbage_returns_raw_for_custom_display(
            self, server_fx, mirror_env):
        # 无法归一的垃圾值原样返回：Radio 如实落「自定义」且输入框显示该值，
        # 不静默改写用户手工写的内容。
        proot, srv = server_fx
        import yaml
        cfgp = mirror_env / "config.yaml"
        cfgp.write_text("update:\n  mirror: not a url at all\n",
                        encoding="utf-8")
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == "not a url at all"

    def test_post_invalid_rejected_400_machine_code(self, server_fx, mirror_env):
        proot, srv = server_fx
        for bad in ("http://x.com", "https://u:p@h.com/x", "a b",
                    "https://h.com/a?b=c"):
            status, body = srv.post_json("/api/update/mirror", {"mirror": bad})
            assert status == 400, bad
            assert body.get("code") == "invalid-mirror", bad

    def test_post_non_string_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/mirror", {"mirror": 123})
        assert status == 400
        assert body.get("code") == "invalid-mirror"

    def test_post_missing_body_key_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/mirror", {})
        assert status == 400
        assert body.get("code") == "invalid-mirror"

    def test_post_preserves_other_config_keys(self, server_fx, mirror_env):
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text(
            "update:\n  interval_hours: 6\nmodel:\n  provider: deepseek\n",
            encoding="utf-8")
        status, body = srv.post_json("/api/update/mirror", {
            "mirror": "https://ghfast.top/https://github.com"})
        assert status == 200
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["interval_hours"] == 6
        assert data["model"]["provider"] == "deepseek"

    def test_post_non_mapping_config_refused_400(self, server_fx, mirror_env):
        # 顶层非映射拒改（write_config 同款防线），400 + config-invalid 机器码
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text("- a\n- b\n", encoding="utf-8")
        status, body = srv.post_json("/api/update/mirror", {
            "mirror": "https://ghfast.top/https://github.com"})
        assert status == 400
        assert body.get("code") == "config-invalid"
        # 原文件未被覆盖
        assert (mirror_env / "config.yaml").read_text(encoding="utf-8") == "- a\n- b\n"


class TestUpdateProgressRoute:
    """GET /api/update/status 的 progress 透出口径：仅 apply 进行中，异常面降级。"""

    def _write(self, udir: Path, name: str, payload: dict) -> None:
        (udir / name).write_text(json.dumps(payload), encoding="utf-8")

    def test_running_phase_exposes_progress(self, server_fx, update_env):
        _, srv = server_fx
        udir = update_env
        self._write(udir, "status.json", {"apply": {"phase": "running"}})
        self._write(udir, "progress.json", {
            "asset": "fenix-harness-v0.2.2.tar.gz", "stage": "download",
            "downloaded": 5242880, "total": 13510665, "percent": 38.8,
            "attempt": 1, "updated_at": "2026-11-28T06:00:00+00:00"})
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["progress"]["asset"] == "fenix-harness-v0.2.2.tar.gz"
        assert body["progress"]["percent"] == 38.8

    def test_terminal_phase_hides_progress(self, server_fx, update_env):
        _, srv = server_fx
        udir = update_env
        self._write(udir, "status.json", {"apply": {"phase": "failed"}})
        self._write(udir, "progress.json", {"asset": "a.gz", "stage": "download"})
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["progress"] is None

    def test_no_progress_file_yields_null(self, server_fx, update_env):
        _, srv = server_fx
        udir = update_env
        self._write(udir, "status.json", {"apply": {"phase": "running"}})
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["progress"] is None

    def test_corrupt_progress_file_degrades(self, server_fx, update_env):
        _, srv = server_fx
        udir = update_env
        self._write(udir, "status.json", {"apply": {"phase": "running"}})
        (udir / "progress.json").write_text("{broken", encoding="utf-8")
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["progress"] is None

    def test_non_dict_or_assetless_payload_rejected(self, server_fx, update_env):
        _, srv = server_fx
        udir = update_env
        self._write(udir, "status.json", {"apply": {"phase": "running"}})
        self._write(udir, "progress.json", {"stage": "download"})  # 无 asset
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["progress"] is None

    def test_never_checked_shape_carries_progress_null(self, server_fx, update_env):
        _, srv = server_fx
        status, body = srv.get("/api/update/status")
        assert status == 200
        assert body["checked"] is False
        assert body["progress"] is None


class TestChunkedRequestBody:
    """Transfer-Encoding: chunked 请求体支持（2026-11-28 客户端 411 修复）。

    客户端链路中间代理把带体 POST 改写成 chunked 分块，服务端一刀切 411
    导致设置页保存下载源恒失败——服务端改为解码分块体后照常派发。
    用原始 socket 发报文（http.client 不便手工造 chunked 帧）。
    """

    @staticmethod
    def _raw_request(port: int, request: bytes) -> tuple[int, str]:
        import socket as _socket
        with _socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(request)
            sock.shutdown(_socket.SHUT_WR)
            received = b""
            while True:
                part = sock.recv(65536)
                if not part:
                    break
                received += part
        head, _, body = received.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        return int(status_line.split()[1]), body.decode("utf-8", "replace")

    def _chunked_post(self, srv, payload: bytes | None, te: str = "chunked") -> tuple[int, str]:
        head = (
            f"POST /api/update/mirror HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\nContent-Type: application/json\r\n"
            f"Transfer-Encoding: {te}\r\nConnection: close\r\n\r\n"
        ).encode("latin-1")
        body = b""
        if payload is not None:
            body += hex(len(payload))[2:].encode() + b"\r\n" + payload + b"\r\n0\r\n\r\n"
        return self._raw_request(srv.port, head + body)

    def test_chunked_post_json_succeeds(self, server_fx, mirror_env):
        _, srv = server_fx
        payload = json.dumps({"mirror": "https://ghfast.top/https://github.com"}).encode()
        status, body = self._chunked_post(srv, payload)
        assert status == 200, body
        assert json.loads(body)["ok"] is True
        # 落盘验证：真实写进了用户级 config
        import yaml
        cfg = yaml.safe_load((mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert cfg["update"]["mirror"] == "https://ghfast.top/https://github.com"

    def test_chunked_empty_body_rejected(self, server_fx, mirror_env):
        _, srv = server_fx
        status, body = self._chunked_post(srv, b"")
        assert status == 400
        assert "Empty request body" in body

    def test_chunked_invalid_json_rejected(self, server_fx, mirror_env):
        _, srv = server_fx
        status, body = self._chunked_post(srv, b"{not-json")
        assert status == 400
        assert "Invalid JSON" in body

    def test_chunked_malformed_frame_rejected(self, server_fx, mirror_env):
        # 块大小行非合法 hex → 400 Invalid chunked encoding
        _, srv = server_fx
        head = (
            "POST /api/update/mirror HTTP/1.1\r\nHost: x\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("latin-1")
        status, body = self._raw_request(srv.port, head + b"zzzz\r\nhello\r\n0\r\n\r\n")
        assert status == 400
        assert "chunked" in body

    def test_chunked_oversize_rejected_413(self, server_fx, mirror_env):
        _, srv = server_fx
        big = b"x" * (256 * 1024 + 1)
        status, body = self._chunked_post(srv, big)
        assert status == 413
        assert "too large" in body

    def test_non_chunked_te_still_411(self, server_fx, mirror_env):
        _, srv = server_fx
        status, body = self._chunked_post(srv, b"{}", te="gzip")
        assert status == 411

    def test_get_with_te_still_411(self, server_fx, mirror_env):
        _, srv = server_fx
        head = (
            "GET /api/update/mirror HTTP/1.1\r\nHost: x\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("latin-1")
        status, _ = self._raw_request(srv.port, head)
        assert status == 411


class TestDesktopRebindRoute:
    """POST /api/update/desktop-rebind（v0.2.20 §12.4 一键挂接）。"""

    def test_inflight_apply_locked(self, server_fx, update_env):
        proot, srv = server_fx
        _write_status(update_env, {"apply": {"phase": "running",
                                             "started_at": "2026-11-29T00:00:00Z",
                                             "stages": []}})
        status, body = srv.post_json("/api/update/desktop-rebind", {})
        assert status == 409
        assert body["code"] == "update-locked"

    def test_absent_desktop_profile(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(
            apply_mod, "rebind_desktop_profile",
            lambda **kw: {"status": "absent", "detail": "未发现 desktop profile"})
        status, body = srv.post_json("/api/update/desktop-rebind", {})
        assert status == 404
        assert body["code"] == "no-desktop-profile"

    def test_failed_reports_error(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(
            apply_mod, "rebind_desktop_profile",
            lambda **kw: {"status": "failed", "detail": "未发现已就位的新版本根——"})
        status, body = srv.post_json("/api/update/desktop-rebind", {})
        # 端点契约（41578ffd4 脱敏收紧，code-review item 775fb4db2995）：
        # failed detail 内嵌 pnpm stderr/stdout 截断原文与 exports 绝对路径，
        # 按本模块脱敏纪律不随响应透出——500 + 固定文案，detail 仅 logger
        # 留痕；前端 catch 分支仍呈现失败而非伪装成功。
        assert status == 500
        assert "desktop 挂接失败" in body["error"]
        assert "新版本根" not in body["error"], "failed detail 不得随响应透出"

    def test_success_passthrough(self, server_fx, update_env, monkeypatch):
        proot, srv = server_fx
        seen = {}

        def fake_rebind(**kw):
            seen.update(kw)
            return {"status": "success", "version": "v0.1.6",
                    "detail": "fenix-dsh-auth → new", "errors": []}

        monkeypatch.setattr(apply_mod, "rebind_desktop_profile", fake_rebind)
        status, body = srv.post_json("/api/update/desktop-rebind", {})
        assert status == 200
        assert body["ok"] is True and body["version"] == "v0.1.6"
        assert body["status"] == "success"


class TestUpdateDismissRoute:
    """清理「更新完成」卡（m04956）：apply success 段落回 idle——清卡即
    持久；进行中/失败段拒清；幂等。"""

    def test_dismiss_success_phase(self, server_fx, update_env):
        _, srv = server_fx
        _write_status(update_env, {"apply": {"phase": "success",
                                             "version": "v0.2.22"}})
        status, body = srv.post_json("/api/update/dismiss", None)
        assert status == 200
        assert body == {"ok": True, "dismissed": True}
        import json
        st = json.loads((update_env / "status.json").read_text(encoding="utf-8"))
        assert st["apply"]["phase"] == "idle"

    def test_dismiss_running_refused(self, server_fx, update_env):
        # 在飞编排绝不可被清卡动作抹掉
        _, srv = server_fx
        _write_status(update_env, {"apply": {"phase": "running"}})
        status, body = srv.post_json("/api/update/dismiss", None)
        assert status == 200
        assert body["dismissed"] is False
        import json
        st = json.loads((update_env / "status.json").read_text(encoding="utf-8"))
        assert st["apply"]["phase"] == "running"

    def test_dismiss_failed_allowed(self, server_fx, update_env):
        # failed 卡可关闭（2026-11-30 用户反馈：失败卡无关闭按钮恒驻更新页；
        # 真实失败不受影响——下一轮检查/apply 会照常重建状态面）
        _, srv = server_fx
        _write_status(update_env, {"apply": {"phase": "failed",
                                             "error": "[preflight] x"}})
        status, body = srv.post_json("/api/update/dismiss", None)
        assert status == 200
        assert body == {"ok": True, "dismissed": True}
        import json
        st = json.loads((update_env / "status.json").read_text(encoding="utf-8"))
        assert st["apply"]["phase"] == "idle"

    def test_dismiss_idempotent_no_apply(self, server_fx, update_env):
        _, srv = server_fx
        status, body = srv.post_json("/api/update/dismiss", None)
        assert status == 200
        assert body == {"ok": True, "dismissed": False}


class TestUpdateAutoCheckRoute:
    """自动检查开关（2026-11-30 用户实测反馈：更新表格后需要开关）。"""

    def test_get_mirror_carries_enabled_default(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["enabled"] is True  # 键缺失引擎缺省启用

    def test_post_persists_enabled_false(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/auto-check", {"enabled": False})
        assert status == 200
        assert body == {"ok": True, "enabled": False}
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["enabled"] is False
        # 回读走引擎 load_update_config（周期检查同一路径，保存即生效）
        assert self_update_mod.load_update_config().enabled is False
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["enabled"] is False

    def test_post_enabled_true_back(self, server_fx, mirror_env):
        proot, srv = server_fx
        srv.post_json("/api/update/auto-check", {"enabled": False})
        status, body = srv.post_json("/api/update/auto-check", {"enabled": True})
        assert status == 200
        assert body["enabled"] is True
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["enabled"] is True

    def test_post_non_bool_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/auto-check", {"enabled": "yes"})
        assert status == 400
        assert body.get("code") == "invalid-enabled"
        assert not (mirror_env / "config.yaml").exists()

    def test_post_missing_key_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/auto-check", {})
        assert status == 400
        assert body.get("code") == "invalid-enabled"

    def test_top_level_guard(self, server_fx, mirror_env):
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text("- just\n- a list\n",
                                                encoding="utf-8")
        status, body = srv.post_json("/api/update/auto-check", {"enabled": True})
        assert status == 400
        assert body.get("code") == "config-invalid"
        assert "- just" in (mirror_env / "config.yaml").read_text(encoding="utf-8")


class TestUpdateProxyRoute:
    """更新出口代理两路由 + mirror 读侧扩 proxy 字段（add-update-proxy）。

    校验单源 ``core.self_update.normalize_proxy``；落盘单源 ``config_admin.
    write_update_proxy``（与 write_update_mirror 同锁同原子写）；探测入口
    ``core.self_update.proxy_check``（注入缝 monkeypatch，零触网）。
    """

    VALID_PROXY = "http://127.0.0.1:7890"

    def test_get_mirror_carries_proxy_default_empty(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["proxy"] == ""  # 未配置 = 空串

    def test_get_mirror_proxy_normalizes_trailing_slash(self, server_fx,
                                                        mirror_env):
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text(
            "update:\n  proxy: http://127.0.0.1:7890/\n", encoding="utf-8")
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["proxy"] == self.VALID_PROXY

    def test_get_mirror_proxy_garbage_returned_raw(self, server_fx, mirror_env):
        # 无法归一的垃圾值原样返回（与 mirror 同口径：如实显示自定义）
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text(
            "update:\n  proxy: not a url at all\n", encoding="utf-8")
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["proxy"] == "not a url at all"

    def test_post_proxy_persists_and_roundtrip(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})
        assert status == 200
        assert body == {"ok": True, "proxy": self.VALID_PROXY}
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["proxy"] == self.VALID_PROXY
        assert self_update_mod.load_update_config().proxy == self.VALID_PROXY
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["proxy"] == self.VALID_PROXY

    def test_post_proxy_trailing_slash_normalized(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/proxy", {
            "proxy": "http://127.0.0.1:7890/"})
        assert status == 200
        assert body["proxy"] == self.VALID_PROXY
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["proxy"] == self.VALID_PROXY  # 归一值落盘

    def test_post_proxy_empty_clears(self, server_fx, mirror_env):
        proot, srv = server_fx
        assert srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})[0] == 200
        status, body = srv.post_json("/api/update/proxy", {"proxy": ""})
        assert status == 200
        assert body == {"ok": True, "proxy": ""}
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        # 空串持久化为显式键（永不删除，与 mirror 同形态纪律）
        assert data["update"]["proxy"] == ""
        status, body = srv.get("/api/update/mirror")
        assert body["proxy"] == ""

    def test_post_proxy_invalid_rejected_400_machine_code(self, server_fx,
                                                          mirror_env):
        proot, srv = server_fx
        for bad in ("socks5://127.0.0.1:1080", "127.0.0.1:7890",
                    "http://127.0.0.1", "http://127.0.0.1:7890/path",
                    "http://127.0.0.1:7890?a=b"):
            status, body = srv.post_json("/api/update/proxy", {"proxy": bad})
            assert status == 400, bad
            assert body.get("code") == "invalid-proxy", bad
        # 不落盘
        assert not (mirror_env / "config.yaml").exists()

    def test_post_proxy_non_string_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        for bad in (123, None, True, ["http://127.0.0.1:7890"]):
            status, body = srv.post_json("/api/update/proxy", {"proxy": bad})
            assert status == 400, bad
            assert body.get("code") == "invalid-proxy", bad

    def test_post_proxy_missing_key_rejected(self, server_fx, mirror_env):
        proot, srv = server_fx
        status, body = srv.post_json("/api/update/proxy", {})
        assert status == 400
        assert body.get("code") == "invalid-proxy"

    def test_post_proxy_preserves_other_config_keys(self, server_fx,
                                                    mirror_env):
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text(
            "update:\n  interval_hours: 6\n  mirror: https://ghfast.top/https://github.com\n"
            "model:\n  provider: deepseek\n",
            encoding="utf-8")
        status, body = srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})
        assert status == 200
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["interval_hours"] == 6
        assert data["update"]["mirror"] == "https://ghfast.top/https://github.com"
        assert data["model"]["provider"] == "deepseek"

    def test_post_proxy_non_mapping_config_refused_400(self, server_fx,
                                                       mirror_env):
        proot, srv = server_fx
        (mirror_env / "config.yaml").write_text("- a\n- b\n", encoding="utf-8")
        status, body = srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})
        assert status == 400
        assert body.get("code") == "config-invalid"
        assert (mirror_env / "config.yaml").read_text(encoding="utf-8") == "- a\n- b\n"

    def test_proxy_check_ok_is_200(self, server_fx, mirror_env, monkeypatch):
        proot, srv = server_fx
        calls = []

        def fake_proxy_check(proxy, **kw):
            calls.append({"proxy": proxy, "kw": kw})
            return {"ok": True, "latency_ms": 123, "error": None}

        monkeypatch.setattr(self_update_mod, "proxy_check", fake_proxy_check)
        status, body = srv.post_json("/api/update/proxy-check", {
            "proxy": self.VALID_PROXY})
        assert status == 200
        assert body == {"ok": True, "latency_ms": 123, "error": None}
        assert calls[0]["proxy"] == self.VALID_PROXY

    def test_proxy_check_failure_is_200_with_error(self, server_fx,
                                                   mirror_env, monkeypatch):
        proot, srv = server_fx
        monkeypatch.setattr(self_update_mod, "proxy_check", lambda p, **kw: {
            "ok": False, "latency_ms": 45,
            "error": "api.github.com: connection refused"})
        status, body = srv.post_json("/api/update/proxy-check", {
            "proxy": self.VALID_PROXY})
        # 探测失败是业务结果而非 HTTP 错误（与 /api/update/check 口径一致）
        assert status == 200
        assert body["ok"] is False
        assert "api.github.com" in body["error"]

    def test_proxy_check_invalid_format_not_probed(self, server_fx,
                                                   mirror_env, monkeypatch):
        proot, srv = server_fx

        def must_not_probe(*a, **k):
            raise AssertionError("proxy_check must not be called")

        monkeypatch.setattr(self_update_mod, "proxy_check", must_not_probe)
        status, body = srv.post_json("/api/update/proxy-check", {
            "proxy": "socks5://127.0.0.1:1080"})
        assert status == 400
        assert body.get("code") == "invalid-proxy"

    def test_proxy_check_non_string_not_probed(self, server_fx, mirror_env,
                                               monkeypatch):
        proot, srv = server_fx

        def must_not_probe(*a, **k):
            raise AssertionError("proxy_check must not be called")

        monkeypatch.setattr(self_update_mod, "proxy_check", must_not_probe)
        status, body = srv.post_json("/api/update/proxy-check", {"proxy": 123})
        assert status == 400
        assert body.get("code") == "invalid-proxy"

    def test_proxy_state_mirror_default_integration(self, server_fx,
                                                    mirror_env):
        # 代理态缺省集成（design D3 读侧推导）：保存 proxy 后 mirror 键缺失
        # 场景 → GET mirror 回 ""（官方站点缺省）
        proot, srv = server_fx
        assert srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})[0] == 200
        status, body = srv.get("/api/update/mirror")
        assert status == 200
        assert body["mirror"] == ""
        assert body["proxy"] == self.VALID_PROXY
        # 清除代理 → 缺省源回到缺省镜像
        assert srv.post_json("/api/update/proxy", {"proxy": ""})[0] == 200
        status, body = srv.get("/api/update/mirror")
        assert body["mirror"] == self_update_mod.UPDATE_MIRROR_DEFAULT

    def test_explicit_mirror_untouched_by_proxy_save(self, server_fx,
                                                     mirror_env):
        # 用户显式选择不被代理保存改写（spec：代理只改「未表达」时的缺省）
        proot, srv = server_fx
        assert srv.post_json("/api/update/mirror", {
            "mirror": "https://ghfast.top/https://github.com"})[0] == 200
        assert srv.post_json("/api/update/proxy", {
            "proxy": self.VALID_PROXY})[0] == 200
        import yaml
        data = yaml.safe_load(
            (mirror_env / "config.yaml").read_text(encoding="utf-8"))
        assert data["update"]["mirror"] == "https://ghfast.top/https://github.com"
        status, body = srv.get("/api/update/mirror")
        assert body["mirror"] == "https://ghfast.top/https://github.com"
