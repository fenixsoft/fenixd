"""integration_verify_routes.py — H20 集成验证路由（add-integration-verify 3.1）。

三个端点（路由表注册见 routes/base.py，mixin 挂载见 server.py DashboardHandler
基类链——与既有 H2..H19 mixin 同一惯例）：

- ``GET /api/integration-verify/specs/<name>/rounds?project=`` — 轮次列表
  （merged_round_view：台账 + 实时判词流合并）+ 工位探测标志。
- ``POST /api/integration-verify/specs/<name>/trigger?project=`` — done SPEC
  追加一轮；工位未安装时 200 + ``{ok:false, installed:false}``（非 5xx，
  spec「未安装降级 200+标志」）；受理后写文件信号由 daemon 车道消费。
- ``POST /api/integration-verify/specs/<name>/rounds/<n>/stop?project=`` —
  终止活跃轮；同样经文件信号由 daemon 车道消费（轮执行线程在 daemon 侧）。

沿既有 routes 鉴权与错误惯例：project 解析缺失 404、缺参 404；playgroup 侧
故障不产生 5xx（探测在 core.integration_verify 数据层折叠为未安装语义）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger("fenixd.dashboard.routes.integration_verify_routes")

# SPEC 名 charset 白名单（拼台账路径防穿越；与 STATE spec 名实际形态一致：
# [a-z0-9-] 为主，放宽到点号下划线）
SPEC_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class H20IntegrationVerifyRoutesMixin:
    """H20 集成验证车道路由。"""

    def _iv_spec_valid(self, spec: str) -> bool:
        """SPEC 名 charset 白名单校验——模块头 SPEC_NAME_RE 的接线点。

        base.py 路由适配注释承诺的 handler 侧「charset 初筛防路径穿越」：
        路由正则 [^/]+ 匹配的是未解码 path，unquote 后的 spec 可携带 / 与
        ..（code-review 881f278dc75a / edfeb705ae47——此前 SPEC_NAME_RE 定义
        后从未被引用，直拼 iv_dir 台账路径构成任意目录 JSON 读取面）。
        不匹配一律 400 拒绝，读取/写入路径一律不触达。
        """
        return bool(re.fullmatch(SPEC_NAME_RE, spec or ""))

    # ── GET /api/integration-verify/specs/<name>/rounds ───────────────

    def _api_iv_rounds(self, spec: str, query) -> None:
        """轮次列表 + 探测标志（未安装恒 200 + installed:false，非错误）。"""
        if not self._iv_spec_valid(spec):
            self._error(400, "invalid spec name")
            return
        project = self._project_from_query(query)
        if project is None or not project.get("exists"):
            self._error(404, "project not found")
            return
        proot = Path(project["path"])
        try:
            from core import integration_verify as iv_mod
        except Exception as e:  # noqa: BLE001 — 模块加载故障不 5xx（error 字段留痕）
            logger.warning("integration-verify 模块加载失败: %s", e)
            self._json({
                "installed": False,
                "rounds": [],
                "rounds_error": "integration_verify 模块加载失败",
            })
            return
        # 台账读取与逐轮视图分层容错（item 6cb947c895e5）：台账整体失败保留
        # probe 探测的 installed 真值另加 rounds_error 字段——工位实际已安装
        # 而仅台账损坏/半写时，不再把读取故障折叠成 installed:false 伪装成
        # 「工位未安装」（与探测抖动分支的区分口径一致）；单轮视图解析失败
        # 跳过该轮 WARNING 留痕，不让单轮拖垮时间轴整体。
        try:
            ledger = iv_mod.read_rounds(proot, spec)
        except Exception as e:  # noqa: BLE001 — 台账读取故障不 5xx
            logger.warning("integration-verify rounds 台账读取失败: %s", e)
            try:
                probe = iv_mod.probe_workstation()
            except Exception as pe:  # noqa: BLE001 — 探测故障按未安装语义
                logger.warning("integration-verify 工位探测失败（按未安装折算）: %s", pe)
                probe = {"installed": False}
            self._json({
                "installed": bool(probe.get("installed")),
                "rounds": [],
                "rounds_error": f"rounds 台账读取失败: {type(e).__name__}",
            })
            return
        rounds = []
        for r in ledger:
            try:
                view = iv_mod.merged_round_view(proot, spec, r["round"])
            except Exception as e:  # noqa: BLE001 — 单轮解析失败跳过留痕
                logger.warning(
                    "integration-verify 第 %s 轮视图解析失败（跳过该轮）: %s",
                    r["round"], e)
                continue
            if view is not None:
                rounds.append(view)
        try:
            probe = iv_mod.probe_workstation()
        except Exception as e:  # noqa: BLE001 — 探测故障按未安装语义（code-review
            # 3ed1287f7fb5：探测与台账读取分 try——台账读取成功而探测抖动时
            # 不再把已读到的轮次时间轴清成空态，排障可区分「没跑过」与「抖动」）
            logger.warning("integration-verify 工位探测失败（按未安装折算）: %s", e)
            probe = {"installed": False}
        self._json({"installed": bool(probe.get("installed")), "rounds": rounds})

    # ── POST /api/integration-verify/specs/<name>/trigger ─────────────

    def _api_iv_trigger(self, spec: str, query) -> None:
        """done SPEC 追加轮触发：写文件信号，daemon 车道消费执行。

        语义（spec「done SPEC 手动触发一次性轮」+「未安装时点击有反馈」+
        「弹窗页脚重新发起」）：
        - SPEC 非 done/pushed/integrating → 403（追加轮仅对终态与
          integrating 重发开放）；
        - 工位未安装 → 200 + {ok:false, installed:false}（前端提示，不发起）；
        - daemon 未托管 → 409 / 未运行（stopped）→ 400（hosting_guard 共享
          守卫，与 code_review/regression 触发族同口径）；
        - 已有未消费信号 → 409（单槽信号，防重复触发）；
        - 受理 → 200 + {ok:true, requested:true}（触发来源由消费端按状态定）。
        """
        if not self._iv_spec_valid(spec):
            self._error(400, "invalid spec name")
            return
        project = self._project_from_query(query)
        if project is None or not project.get("exists"):
            self._error(404, "project not found")
            return
        proot = Path(project["path"])
        # SPEC 状态校验（STATE 直读；沿 data 层 parse_state 惯例）
        try:
            from core.dashboard.data.state import parse_state

            entry = parse_state(proot).get(spec)
        except Exception:  # noqa: BLE001 — STATE 读取故障按缺条目处理
            entry = None
        if not isinstance(entry, dict):
            self._error(404, "spec not found")
            return
        # 受理域：done/pushed（追加轮，非 gate）+ integrating（用户重发，gate 轮
        # ——立项声明 SPEC 停留 integrating 时弹窗页脚「重新发起」通道，design D1；
        # 轮终态经回调按消费时刻状态定 gate 语义， STATE 在消费端二次校验）
        if entry.get("status") not in ("done", "pushed", "integrating"):
            self._error(403, "追加集成验证轮仅对 done/pushed/integrating SPEC 开放")
            return
        # 工位探测（未安装 200+标志而非 5xx，spec 硬性语义）
        try:
            from core import integration_verify as iv_mod

            probe = iv_mod.probe_workstation()
        except Exception:  # noqa: BLE001 — 探测故障按未安装语义
            probe = {"installed": False}
        if not probe.get("installed"):
            self._json({
                "ok": False,
                "installed": False,
                "reason": "工位未安装（playgroup 探测未命中），未发起轮次",
            })
            return
        # 工位形态（add-iv-workstation-flavors 1.3）：显式参数非法 400；缺省
        # 取配置 iv.flavor（缺失/非法归一 windows）。就绪判定复用同一次
        # probe 的 capabilities；未就绪受理为 200 + flavor_unavailable，不写
        # 信号（spec「轮次形态选择受理」）。strip 后空白按缺省归一（item
        # 7a4a4f97332a，与数据层 _signal_flavor/normalize_iv_flavor 的
        # 「缺失/空白 → 缺省」口径一致，避免 ?flavor= 在路由层 400、在数据层
        # 却按缺省处理的同值异义）。
        raw_flavor = (query.get("flavor", [None])[0] or "").strip() or None
        if raw_flavor is not None and not iv_mod.is_valid_iv_flavor(raw_flavor):
            self._error(400, f"invalid flavor: {raw_flavor}")
            return
        if raw_flavor:
            flavor = raw_flavor
        else:
            try:
                from core.config import ConfigLoader

                configured = ConfigLoader.get(
                    ConfigLoader.resolve_config(proot), "iv.flavor", "windows")
            except Exception:  # noqa: BLE001 — 配置读取故障按缺省形态
                configured = "windows"
            flavor = iv_mod.normalize_iv_flavor(configured)
        if not iv_mod.flavor_available(flavor, probe.get("capabilities")):
            self._json({
                "ok": False,
                "installed": True,
                "flavor_unavailable": True,
                "flavor": flavor,
                "reason": f"该工位形态未就绪（{flavor}），未发起轮次",
            })
            return
        # daemon 托管状态守卫（复用 hosting_guard 共享守卫，与 code_review/
        # regression 触发族四端点同口径，item 68a4642c95a0——此前内联
        # state != managed 一律 409「恢复托管后重试」，daemon 已托管未运行
        # （stopped）时会把排障引向「恢复托管」而非「启动 daemon」；前置拦截
        # 依据不变：非 managed 时信号无人消费，防永久滞留锁死单槽信号）
        from core.dashboard.routes.hosting_guard import _guard_hosting_state

        guard = _guard_hosting_state(proot, "集成验证信号")
        if guard is not None:
            self._error(*guard)
            return
        # 写信号（单槽：已有未消费信号 409）
        try:
            from core import integration_verify as iv_mod

            written = iv_mod.write_trigger_request(proot, spec, flavor=flavor)
        except Exception as e:  # noqa: BLE001 — 信号写入失败如实回报
            self._error(500, f"触发信号写入失败: {type(e).__name__}")
            return
        if not written:
            self._error(409, "已有未消费的触发信号（等待 daemon 拾取），请稍后")
            return
        self._json({
            "ok": True,
            "requested": True,
            "spec": spec,
            "flavor": flavor,
            "message": "已受理：daemon 将发起新的集成验证轮（新容器工位追加，"
                       "不影响既有 done 结论，容器用后即毁）",
        })

    # ── POST /api/integration-verify/specs/<name>/rounds/<n>/stop ─────

    def _api_iv_stop(self, spec: str, round_no: int, query) -> None:
        """终止活跃轮：写文件信号，daemon 车道消费（中断会话 + 销毁容器）。

        语义：轮不存在 404；已终态 200 + {ok:false}（幂等拒绝）；受理
        200 + {ok:true}。终止非失败判词——立项声明 SPEC 停留 integrating。
        """
        if not self._iv_spec_valid(spec):
            self._error(400, "invalid spec name")
            return
        project = self._project_from_query(query)
        if project is None or not project.get("exists"):
            self._error(404, "project not found")
            return
        proot = Path(project["path"])
        try:
            from core import integration_verify as iv_mod

            record = iv_mod.read_round(proot, spec, round_no)
        except Exception as e:  # noqa: BLE001 — 台账读取故障如实回报 500（与
            # rounds 读侧「降级 200+空载荷」有意不同：stop 须读到轮次记录
            # 才能校验终态再写终止信号，读不到时无法受理，降级空载荷会被
            # 下方 record is None 分支伪装成「轮次不存在」误导排障）
            logger.warning("integration-verify stop 读取失败: %s", e)
            self._error(500, "轮次台账读取失败")
            return
        if record is None:
            self._error(404, f"轮次不存在: {spec} #{round_no}")
            return
        if record.get("status") in ("passed", "failed", "stopped"):
            self._json({
                "ok": False,
                "reason": f"轮次已终态（{record.get('status')}），无需终止",
            })
            return
        # 有意不设 trigger 同款 hosting_state 守卫（item c7486eb51587）：
        # stop 受理对象是台账显示活跃（未终态）的轮，活跃轮的执行线程就在
        # daemon 侧——能受理终止本身即说明 daemon 刚在跑或刚崩溃，两种形态
        # 下信号都仍有意义：daemon 在跑则主循环即时拾取；daemon 崩溃则该
        # 信号恰好在复启后被消费成崩溃残局轮的收尾（置 stopped + 销毁容器）。
        # 滞留信号无「误终止」风险：消费端 consume_pending_requests 对 stop
        # 自带「轮须存在且未终态 + stop_round 幂等拒绝」校验，对已终态轮次
        # 的滞留信号会拒绝留痕而非终止。前置 409 反而会把崩溃残局轮锁死在
        # running——与 trigger「凭空发起新轮、daemon 缺席时滞留纯有害」的
        # 守卫依据语义不同，故 stop 有意不守卫。
        try:
            from core import integration_verify as iv_mod

            written = iv_mod.write_stop_request(proot, spec, round_no)
        except Exception as e:  # noqa: BLE001 — 信号写入失败如实回报
            self._error(500, f"终止信号写入失败: {type(e).__name__}")
            return
        if not written:
            self._error(409, "已有未消费的终止信号（等待 daemon 拾取），请稍后")
            return
        self._json({
            "ok": True,
            "requested": True,
            "spec": spec,
            "round": round_no,
            "message": "已受理：daemon 将终止该轮（中断 agent 会话并销毁容器）",
        })
