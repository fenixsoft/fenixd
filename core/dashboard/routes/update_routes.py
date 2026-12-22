"""update_routes.py — H18 更新面（add-auto-update 3.1）。

dashboard 更新状态 API 三路由（design D7）：读侧轮询 status.json、同步检查、
受理分离编排。引擎单源在 ``core/self_update.py``（检查）与
``core/self_update_apply.py``（应用编排分离进程）——本 mixin 只做 HTTP 面
适配，无第二份实现。

错误文案口径（对齐 settings_routes 既有纪律）：OSError 等内部细节不随响应
透出（可含服务器绝对路径），固定语境文案 + logger 留痕；check 的业务性失败
（远端查询双腿全败等）是**业务结果**而非 HTTP 错误——200 + error 字段回传，
与 _api_alerts「有意 200 契约」同型；apply 的 409 为并发受理冲突（带稳定
机器码 ``update-locked``，前端按 code 分支禁用按钮）。
"""

from __future__ import annotations

import logging

# fenixd. 层级字面量（tests/test_logger_no_bypass.py：core/ 禁 __name__ 旁路）
logger = logging.getLogger("fenixd.dashboard.routes.update_routes")


class H18UpdateRoutesMixin:
    """H18 self-update（add-auto-update 3.1，design D7 三路由）。"""

    def _api_update_status(self, q: dict) -> None:
        """GET /api/update/status：读框架级更新状态（缺文件 → never-checked 形态）。

        附带 ``enabled``（update.enabled 实际配置；code-review 4863dab23225）：
        mirror 读侧失败时前端「自动检查」行以此兜底判定禁用态，不再以
        mirrorData 是否加载成功为唯一判据。下发形状由 ``_status_payload``
        单源（POST /api/update/check 复用同一装饰）。
        """
        from core.self_update import read_status

        self._json(self._status_payload(read_status(), self._enabled()))

    def _status_payload(self, st, enabled: bool) -> dict:
        """状态下发形状单源（GET 读侧与 POST 检查响应共用）。

        用户实测（2026-12-22）：前端「立即检查」成功后直接 ``setData(res.status)``
        消费 POST 响应，而 POST 曾回 status.json 原样——没有本函数的 ``checked``
        装饰，``data.checked`` 为 undefined 命中卡片 ``!data?.checked`` 分支，
        点完检查反而渲染「尚未执行过更新检查」空态，直到 30s 轮询被 GET 形状
        覆盖才消失。两条路由 MUST 下发同一形状。
        """
        import json as _json

        from core.self_update import (
            PROGRESS_PATH,
            STATUS_PATH,
            refresh_live_versions,
        )

        st = refresh_live_versions(st)
        if not st:
            # never-checked 形态：前端据此渲染「尚未检查」空态而非报错
            return {
                "checked": False,
                "status_path": str(STATUS_PATH.name),
                "framework": None,
                "plugins": None,
                "apply": None,
                "progress": None,
                "enabled": enabled,
            }
        return {**st, "checked": True,
                "apply_stale": self._apply_running_stale(
                    self._apply_segment(st)),
                "progress": self._read_download_progress(
                    self._apply_segment(st), PROGRESS_PATH, _json),
                "enabled": enabled}

    @staticmethod
    def _enabled() -> bool:
        """update.enabled 实际配置；配置损坏回引擎缺省（logger 留痕）。"""
        from core.self_update import load_update_config

        try:
            return bool(load_update_config().enabled)
        except Exception:  # noqa: BLE001 — 配置损坏回引擎缺省
            logger.exception("update status config read failed")
            return True  # 引擎缺省 enabled=True（键缺失=启用周期检查）

    @staticmethod
    def _apply_segment(st) -> dict:
        """status.apply 段类型归一（code-review item 9c8369085a4f）。

        status.json 为外部可写共享状态，read_status 只保证顶层是 dict；
        手工编辑出合法 JSON 但 apply 为字符串/列表时，对其 .get 会
        AttributeError 兜成不透明 500——非 dict 一律按空段降级（与「数据
        源损坏降级 / 固定文案」容错口径一致）。
        """
        seg = (st or {}).get("apply")
        return seg if isinstance(seg, dict) else {}

    @staticmethod
    def _apply_running_stale(apply_state: dict) -> bool:
        """running 且最后活动超龄（编排进程疑似被硬杀未收尾）→ UI 提示可重触发。"""
        if apply_state.get("phase") != "running":
            return False
        from core.self_update_apply import apply_running_orphaned

        return apply_running_orphaned(apply_state)

    @staticmethod
    def _read_download_progress(apply_state: dict, progress_path, json_mod):
        """apply 进行中才透出下载进度（progress.json；异常面一律降级 None）。"""
        if apply_state.get("phase") not in ("queued", "running"):
            return None
        try:
            raw = json_mod.loads(progress_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or not raw.get("asset"):
            return None
        return raw

    def _api_update_check_post(self, q: dict) -> None:
        """POST /api/update/check：同步单次检查并回写状态（复用引擎）。

        检查失败（网络/限流/双腿全败）是业务结果：200 + ok=false + 可读
        message（与状态文件 last_error 一致），前端据此刷新卡片失败态。
        ``status`` 经 ``_status_payload`` 装饰——前端 ``setData(res.status)``
        直接消费，形状 MUST 与 GET /api/update/status 一致（含 checked /
        enabled / apply_stale / progress），否则点完检查会误渲染「尚未执行
        过更新检查」空态（2026-12-22 用户实测）。
        """
        from core.self_update import run_check

        try:
            status = run_check("dashboard")
        except Exception:  # noqa: BLE001 — 引擎已知自吞，此处为防御性兜底
            logger.exception("update check crashed")
            self._error(500, "检查执行异常，请查看服务端日志")
            return
        enabled = self._enabled()
        if status.get("skipped") == "locked":
            # 锁被占回包装形态非检查结果：本次未执行按业务结果 ok:false，内层现态
            # 透传（同走装饰：有现态 checked=True、无现态回 never-checked 形状；
            # 下发包装体会污染前端卡片）
            self._json({"ok": False, "error": "他方检查进行中，本次未执行",
                        "status": self._status_payload(status.get("status") or {}, enabled)})
            return
        if status.get("last_error"):
            self._json({"ok": False, "error": status["last_error"],
                        "status": self._status_payload(status, enabled)})
            return
        self._json({"ok": True, "status": self._status_payload(status, enabled)})

    def _api_update_apply_post(self, q: dict) -> None:
        """POST /api/update/apply：受理分离编排进程（进行中/锁占用 409）。"""
        from core.self_update_apply import spawn_apply

        try:
            result = spawn_apply(source="dashboard")
        except Exception:  # noqa: BLE001 — 受理面未知异常固定文案
            logger.exception("update apply spawn failed")
            self._error(500, "更新编排受理异常，请查看服务端日志")
            return
        if result.get("ok"):
            self._json({"ok": True, "pid": result.get("pid"),
                        "message": "更新编排已受理，进度见更新卡"})
            return
        if result.get("conflict"):
            # 稳定机器码（前端按 code 分支禁用按钮，不依赖文案子串）
            self._coded_error(409, result.get("error") or "更新编排已在进行中",
                              "update-locked")
            return
        # spawn 失败的 error 含异常原文（OSError 可含绝对路径），仅留痕不透出
        logger.error("update apply rejected: %s", result.get("error"))
        self._error(500, "更新编排受理失败，请查看服务端日志")

    def _api_update_mirror_get(self, q: dict) -> None:
        """GET /api/update/mirror：当前下载源 + 代理 + 预设清单。

        读侧宽松（config 损坏回缺省镜像通道不阻断页面）；mirror 为空串 =
        显式官方直连，键缺失由 load_update_config 解析为缺省镜像（ghfast，
        代理态非空 proxy 时为官方直连——design D3 读侧推导）。返回值过
        ``normalize_mirror`` 归一（剥尾斜杠等），保证与预设 URL 逐字
        相等、前端 Radio 能命中预设——手工编辑过的 config（如带尾斜杠）否则
        会误显示成「自定义」；无法归一的垃圾值原样返回（如实显示为自定义）。

        ``proxy``（add-update-proxy）：更新出口代理当前值，同口径归一
        （``normalize_proxy``，None 时原样）；空串 = 未配置。
        """
        from core.self_update import (
            UPDATE_MIRROR_DEFAULT,
            UPDATE_MIRROR_PRESETS,
            load_update_config,
            normalize_mirror,
            normalize_proxy,
        )

        try:
            cfg = load_update_config()
            raw = cfg.mirror or ""
            proxy_raw = cfg.proxy or ""
            enabled = bool(cfg.enabled)
        except Exception:  # noqa: BLE001 — 配置损坏时回缺省镜像，logger 留痕
            logger.exception("update mirror config read failed")
            raw = UPDATE_MIRROR_DEFAULT
            proxy_raw = ""
            enabled = True  # 引擎缺省 enabled=True（键缺失=启用周期检查）
        mirror = normalize_mirror(raw)
        if mirror is None:
            mirror = raw
        proxy = normalize_proxy(proxy_raw)
        if proxy is None:
            proxy = proxy_raw
        self._json({"mirror": mirror, "presets": UPDATE_MIRROR_PRESETS,
                    "enabled": enabled, "proxy": proxy})

    def _api_update_auto_check_post(self, q: dict) -> None:
        """POST /api/update/auto-check：切换自动检查开关（update.enabled）。

        落盘单源 ``config_admin.write_update_enabled``（与设置页保存/下载源
        同锁，防并发整文件重写互覆盖）；保存即生效（周期检查器每轮编排受理
        时读配置），无需重启。"""
        from core.dashboard.data.config_admin import write_update_enabled

        body = self._read_json_body()
        if body is None:
            return  # 4xx 已写（非 JSON/超限），按 _read_json_body 契约直接返回
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            self._coded_error(400, "enabled 必须为布尔值", "invalid-enabled")
            return
        try:
            result = write_update_enabled(enabled)
        except OSError:
            logger.exception("update auto-check persist failed")
            self._error(500, "自动检查配置写入失败，请查看服务端日志")
            return
        if not result.get("ok"):
            logger.error("update auto-check persist rejected: %s", result.get("error"))
            self._coded_error(400, "用户级 config.yaml 状态异常，请先手工修正后再切换自动检查",
                              "config-invalid")
            return
        self._json({"ok": True, "enabled": enabled})

    def _api_update_mirror_post(self, q: dict) -> None:
        """POST /api/update/mirror：切换下载源（写用户级 config.yaml）。

        校验单源 ``core.self_update.normalize_mirror``（非法值 400 +
        ``invalid-mirror`` 稳定机器码）；落盘单源 ``config_admin.
        write_update_mirror``（与设置页保存同锁，防并发重写互覆盖）。
        保存即对下一次「一键更新」生效（编排进程受理时读配置），无需重启。
        """
        from core.dashboard.data.config_admin import write_update_mirror
        from core.self_update import normalize_mirror

        body = self._read_json_body()
        if body is None:
            return  # 4xx 已写（非 JSON/超限），按 _read_json_body 契约直接返回
        mirror = body.get("mirror")
        normalized = normalize_mirror(
            mirror if isinstance(mirror, str) else None
        )
        if normalized is None:
            self._coded_error(
                400, "mirror 值非法：仅接受 https 主机前缀（可带 /https://github.com 尾巴）",
                "invalid-mirror")
            return
        try:
            result = write_update_mirror(normalized)
        except OSError:
            logger.exception("update mirror persist failed")
            self._error(500, "下载源配置写入失败，请查看服务端日志")
            return
        if not result.get("ok"):
            # error 可能含 yaml 异常原文（可含路径），留痕不透出；配置文件
            # 状态问题属用户可修复（手工修正 config.yaml），400 + 稳定机器码
            logger.error("update mirror persist rejected: %s", result.get("error"))
            self._coded_error(400, "用户级 config.yaml 状态异常，请先手工修正后再切换下载源",
                              "config-invalid")
            return
        self._json({"ok": True, "mirror": normalized})

    def _api_update_proxy_post(self, q: dict) -> None:
        """POST /api/update/proxy：保存/清除更新出口代理（写用户级 config.yaml）。

        校验单源 ``core.self_update.normalize_proxy``（非字符串/非法值 400 +
        ``invalid-proxy`` 稳定机器码，空串 = 清除合法）；落盘单源
        ``config_admin.write_update_proxy``（与下载源写面同锁，防并发重写
        互覆盖）。保存即对下一次检查/编排受理生效（引擎读配置面），无需
        重启；不触碰 mirror 键（design D3 读侧推导缺省）。
        """
        from core.dashboard.data.config_admin import write_update_proxy
        from core.self_update import normalize_proxy

        body = self._read_json_body()
        if body is None:
            return  # 4xx 已写（非 JSON/超限），按 _read_json_body 契约直接返回
        proxy = body.get("proxy")
        if not isinstance(proxy, str):
            self._coded_error(400, "proxy 必须为字符串（http://[user:pass@]host:port）",
                              "invalid-proxy")
            return
        normalized = normalize_proxy(proxy)
        if normalized is None:
            self._coded_error(
                400,
                "proxy 值非法：仅接受 http(s)://[user:pass@]host:port（端口必填，"
                "socks 不支持，路径尾巴/查询/片段不允许）",
                "invalid-proxy")
            return
        try:
            result = write_update_proxy(normalized)
        except OSError:
            logger.exception("update proxy persist failed")
            self._error(500, "代理配置写入失败，请查看服务端日志")
            return
        if not result.get("ok"):
            # error 可能含 yaml 异常原文（可含路径），留痕不透出；配置文件
            # 状态问题属用户可修复（手工修正 config.yaml），400 + 稳定机器码
            logger.error("update proxy persist rejected: %s", result.get("error"))
            self._coded_error(400, "用户级 config.yaml 状态异常，请先手工修正后再保存代理",
                              "config-invalid")
            return
        self._json({"ok": True, "proxy": normalized})

    def _api_update_proxy_check_post(self, q: dict) -> None:
        """POST /api/update/proxy-check：经代理探测 GitHub 双主机可达性。

        格式非法（非字符串/``normalize_proxy`` 为 None）→ 400 +
        ``invalid-proxy`` 且**不发起探测**；否则调引擎单源
        ``core.self_update.proxy_check``（不读不写配置，design D4 与保存
        解耦）。探测失败是业务结果而非 HTTP 错误——恒 200 + ok/latency_ms/
        error（与 /api/update/check 口径一致），异常自吞转 ok:false。
        """
        from core.self_update import normalize_proxy, proxy_check

        body = self._read_json_body()
        if body is None:
            return  # 4xx 已写（非 JSON/超限），按 _read_json_body 契约直接返回
        proxy = body.get("proxy")
        if not isinstance(proxy, str) or normalize_proxy(proxy) is None:
            self._coded_error(
                400, "proxy 值非法：仅接受 http(s)://[user:pass@]host:port（端口必填）",
                "invalid-proxy")
            return
        try:
            result = proxy_check(proxy)
        except Exception as e:  # noqa: BLE001 — 探测异常自吞转业务结果
            logger.exception("update proxy check crashed")
            result = {"ok": False, "latency_ms": None, "error": str(e)}
        self._json({"ok": bool(result.get("ok")),
                    "latency_ms": result.get("latency_ms"),
                    "error": result.get("error")})

    def _api_update_desktop_rebind_post(self, q: dict) -> None:
        """POST /api/update/desktop-rebind：desktop profile 显式挂接新版根。

        §12.4 手动半步的程序化等价（design D6 保持：编排仍不自动改写
        desktop，本端点是用户显式点击）。无 desktop profile → 404；
        在飞编排 → 409（pnpm install 与编排停起服务并发面隔离）；
        新版根缺失/exports 校验失败 → 500 带可读 detail。
        """
        from core.self_update import read_status

        st = read_status()
        apply_state = self._apply_segment(st)
        if apply_state.get("phase") in ("queued", "running"):
            self._coded_error(409, "更新编排进行中，挂接请在编排结束后重试",
                              "update-locked")
            return
        from core.self_update_apply import rebind_desktop_profile

        # 写前重读复核（code-review item a6481c57af3c，比照 dismiss 端点的
        # item 7fcc68c4f1f6 口径）：入口快照判空闲与 pnpm install 实际起跑
        # 之间若 spawn_apply 恰好受理新一轮编排（phase 已翻 queued/running），
        # 两端点会并发操作服务停起/安装面。复核不过回同一 409 形态，竞态
        # 窗口收敛到复核读与挂接执行之间（与 dismiss 的残余窗口同源；
        # 编排互斥由 apply.lock 既有锁面承担）。
        cur = self._apply_segment(read_status()).get("phase")
        if cur in ("queued", "running"):
            self._coded_error(409, "更新编排进行中，挂接请在编排结束后重试",
                              "update-locked")
            return

        try:
            result = rebind_desktop_profile()
        except Exception:  # noqa: BLE001 — 挂接面未知异常固定文案
            logger.exception("desktop rebind crashed")
            self._error(500, "desktop 挂接执行异常，请查看服务端日志")
            return
        status = result.get("status")
        if status == "absent":
            self._coded_error(404, result.get("detail") or "未发现 desktop profile",
                              "no-desktop-profile")
            return
        if status == "failed":
            # failed detail 内嵌 pnpm stderr/stdout 截断原文与 exports 目标绝对
            # 路径，按本模块脱敏纪律固定文案 + logger 留痕，不随响应透出
            logger.error("desktop rebind failed: %s", result.get("detail"))
            self._error(500, "desktop 挂接失败，请查看服务端日志")
            return
        self._json({"ok": True, **result})

    def _api_update_dismiss_post(self, q):
        """POST /api/update/dismiss：清理「更新完成/失败」卡（m04956）。

        status 的 apply 段是持久台账——success/failed 后卡片恒显直到下一次
        apply。本端点把 success/failed 段落回 idle（清卡即持久，重开页面不再
        回显）；queued/running 进行中拒清（防误触把在飞编排从 UI 抹掉）。
        failed 亦可视需要关闭（2026-11-30 用户反馈：失败卡无关闭按钮恒驻
        更新页；真实失败不受影响——下一轮检查/apply 会照常重建状态面）。
        幂等：无可清段也回 ok。
        """
        from core.self_update import mark_apply_phase, read_status

        st = read_status() or {}
        phase = self._apply_segment(st).get("phase")
        if phase not in ("success", "failed"):
            self._json({"ok": True, "dismissed": False})
            return
        # 写前重读复核（code-review item 7fcc68c4f1f6）：快照判终态与置
        # idle 落盘之间若新一轮 apply 恰好受理（phase 已翻 queued/running），
        # 放弃本次清卡——apply 段是整段覆盖写，无条件置 idle 会把在飞编排
        # 相位抹掉。复核不过回既有 dismissed=False 形态（幂等语义不变），
        # 竞态窗口收敛到复核读与 mark_apply_phase 落盘之间。
        cur = self._apply_segment(read_status()).get("phase")
        if cur not in ("success", "failed"):
            self._json({"ok": True, "dismissed": False})
            return
        try:
            mark_apply_phase("idle")
        except Exception:  # noqa: BLE001 — 台账写面异常固定文案
            logger.exception("update dismiss crashed")
            self._error(500, "清理失败，请稍后重试")
            return
        self._json({"ok": True, "dismissed": True})
