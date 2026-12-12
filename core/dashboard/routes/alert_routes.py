"""alert_routes.py — H6 alerts/admin-activities。

原为 DashboardHandler 的路由方法（`core/dashboard/server.py`），
原样搬移为 mixin（方法体零改动）。

D5 约定：各组方法采用 mixin 模式，DashboardHandler 继承各组 mixin。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from core.dashboard import data as dashboard_data
from core.timelib import parse_ts


logger = logging.getLogger("fenixd.dashboard.routes.alert_routes")

# alert-resolve 复合序列的 per-alert 串行化锁（code-review item 3c57cd9db3e8）：
# handler 跑在 ThreadingHTTPServer（最多 64 并发线程）上，而「handled 快照检查 →
# 执行映射动作 → mark handled」是复合序列，AdminStore 的锁/flock 只串行化单次
# 写入——两个同告警并发 POST（如双击）可同时通过检查、把动作执行两遍
#（double abandon / force_advance / raise_budget 预算翻两倍）并落重复
# DISPOSITION 留痕。dashboard 为单进程，进程内 per-alert_id 锁即足够：
# 同告警的第二请求阻塞到第一请求完成 mark 后再读快照，命中 409 不重复执行。
_ADJUDICATION_LOCKS_GUARD = threading.Lock()
_ADJUDICATION_LOCKS: dict = {}

# 活动分页契约（add-alerts-archive-and-overview-cache 2.2 引入；活跃与归档
# 路径共用同一常量单源，code-review item 05811a19064d）：与活跃路径同构的
# 分页语义，缺省 50、上限 200（防止一次拉穿全部归档记录）。
_ACTIVITY_PAGE_DEFAULT_SIZE = 50
_ACTIVITY_PAGE_MAX_SIZE = 200


def is_archived_query(query) -> bool:
    """?archived=1 数据源切换判定（活跃/归档旁路唯一字面口径）。

    响应层（_api_admin_activities）与 ETag 签名层（base.py
    _sig_admin_activities）共用本谓词作单源：两侧判定若各自写字面量，
    一旦某侧放宽（如加 "yes"）就会令签名数据源与响应数据源错位——归档页
    假 304 或漏 304。base.py 侧经函数内延迟导入消费，避免经 routes 包
    __init__ 的 mixin re-export 与 server.py 导入图成环。
    """
    return (query.get("archived", [None])[0] or "").lower() in ("1", "true")


def _adjudication_lock(alert_id: str) -> threading.Lock:
    """按 alert_id 取（懒建）进程内互斥锁。

    条目只对 store.read_all 命中的 alert_id 创建（code-review item
    5cc1d3d14d22）：各调用方在进锁前先做锁外存在性预检，携带随机/不存在
    alert_id 的请求（404 路径无动作可执行、无需串行化）不再产生锁条目，
    字典仅随真实告警增长、不随任意请求无界撑大。
    """
    with _ADJUDICATION_LOCKS_GUARD:
        lock = _ADJUDICATION_LOCKS.get(alert_id)
        if lock is None:
            lock = threading.Lock()
            _ADJUDICATION_LOCKS[alert_id] = lock
        return lock


# ── 跨项目全局排序（add-dashboard-paging-and-etag 2.1，design D3）────────
# 现状「未处理置顶 → created 倒序」的全局合并排序在前端 allActivities useMemo
# （activities/index.tsx）完成；服务端分页必须把该语义搬到切片之前，否则
# 「任意页 ≡ 全量响应对应区段」不成立。逐条复刻前端比较器：
#   1. handled === false 置顶优先（严格 False；undefined/null 不置顶）；
#   2. created 经 dayjs 解析为毫秒时间戳倒序——非法/缺失归一 0（fix
#      f6adbe97c806 同款，valueOf() NaN 修正的 Python 对偶）；
#   3. 平局保持既有序（Python sorted 与 ES2019+ Array.sort 同为稳定排序，
#      前端对服务端已排序页的再次排序为恒等操作）。


def _activity_created_ts(raw) -> float:
    """created 字段 → 秒级时间戳；非法/缺失归一 0（与前端归一语义一致）。"""
    if not raw:
        return 0.0
    # SPEC-B 批③：解析收拢 parse_ts（唯一入口；Z/±HH:MM 同口径，失败归 0
    # 不变）。AdminStore 产 ISO 恒为 aware；naive 值按 timelib 唯一策略
    # （本地时区）解读，原显式 naive→UTC 退役。
    parsed = parse_ts(str(raw).strip())
    return parsed.timestamp() if parsed is not None else 0.0


def _sort_activities_frontend(items: list) -> None:
    """按前端 allActivities 语义原地全局排序（置顶 → created 倒序，稳定）。"""
    items.sort(
        key=lambda a: (
            0 if a.get("handled") is False else 1,
            -_activity_created_ts(a.get("created")),
        )
    )


class H6AlertRoutesMixin:
    """H6 alerts/admin-activities。"""

    def _aggregatable_projects(self) -> list:
        """可进人工聚合视图的项目列表：跳过 fixture 项目与不存在项目。

        聚合口径单源（code-review item f0e4a302f6cf）：_api_alerts、
        _api_admin_activities（分页/非分页分支）与 _api_archived_activities
        四处复用，口径调整只改此处。fixture-project-governance：夹具项目
        的告警/处置记录属验证噪音，不进人工聚合。
        """
        return [
            p
            for p in self.server.projects()
            if not p.get("fixture") and p.get("exists")
        ]

    def _api_alerts(self, query) -> dict:
        """读取 Administrator 告警。

        ?project=<name> → 该项目全部告警/处置记录 + 摘要；
        缺省 → 跨项目聚合所有未处理升级告警（供顶部横幅），并附已解决
        告警（resolved，add-alert-auto-resolve D5 视图分组用）。

        错误契约为**有意 200**：?project 指向不存在/未就绪项目时返回
        ``{"error": "project not found"}`` 字典（HTTP 仍 200）——适配函数
        ``_get_alerts`` 是 ``_json(返回值)`` 包裹式，此处若改 ``self._error``
        直写会叠加第二响应（keep-alive 污染，同 base.py _get_prompts 注记），
        且 200+error 形态已被 test_api_alerts_unknown_project 钉住。与写路径
        （_api_alert_handled/_api_alert_resolve 的 _error(4xx) 直写）约定不同，
        本读路径调用方按 body.error 判错（前端 AlertBanner 即 ``if (!d.error)``）。
        """
        project_name = query.get("project", [None])[0]
        if project_name:
            project = self.server.project_by_name(project_name)
            if project is None or not project.get("exists"):
                return {"error": "project not found"}
            proot = Path(project["path"])
            # 双读取舍声明（code-review item f6df4e96673e）：缺省聚合分支已收敛
            # alerts_overview 单读（d3d6a32a1091），本分支有意保留 get_alerts +
            # alerts_summary 各自一次 read_all。原因：本分支 alerts 契约是
            # 「该项目全部告警/处置记录」（get_alerts = 全 kind 全量 + 叙事侧车
            # 合并），而 alerts_overview 只派生 summary/unhandled/resolved 三
            # 视图——未处理 SIGNAL、非自愈已处理 SIGNAL 与 DISPOSITION 记录
            # 均不在任何视图内且 resolved 截断 50，无法等价派生全量段；summary
            # 侧 alerts_summary 另有免侧车合并的轮询热路径取舍（90e30c16a030）。
            # 收敛单读须扩 alerts_overview 契约新增 all-records 视图，超出本
            # 条目最小改动范围，故保留双读并在此声明。
            return {
                "project": project["name"],
                "alerts": dashboard_data.get_alerts(proot),
                "summary": dashboard_data.alerts_summary(proot),
            }

        projects_out = []
        all_unhandled = []
        all_resolved = []
        total = 0
        for p in self._aggregatable_projects():
            proot = Path(p["path"])
            # 单读聚合（code-review item d3d6a32a1091）：每项目一次 read_all
            # 在同一份记录列表上派生 summary/unhandled/resolved 三视图，替代
            # 此前三函数各自独立读同一 admin.jsonl（3×项目数 次全量文件读）
            view = dashboard_data.alerts_overview(proot)
            summary = view["summary"]
            projects_out.append({"name": p["name"], **summary})
            total += summary["unhandled_count"]
            for a in view["unhandled"]:
                item = dict(a)
                item["project"] = p["name"]
                all_unhandled.append(item)
            # add-alert-auto-resolve D5：已解决告警随横幅 payload 下发，
            # 前端折叠为「已解决 (N)」区（按 handled_by 区分自动解决/人工处理）
            for a in view["resolved"]:
                item = dict(a)
                item["project"] = p["name"]
                all_resolved.append(item)
        # 排序复用 _activity_created_ts 时间戳归一键（同 _sort_activities_frontend
        # 口径，code-review item 05340542c3fb）：字符串倒序在 Z/+00:00 后缀混排时
        # 会排错；非法/缺失归 0，倒序下落末位
        all_unhandled.sort(
            key=lambda a: _activity_created_ts(a.get("created")), reverse=True
        )
        all_resolved.sort(
            key=lambda a: _activity_created_ts(a.get("handled_at") or a.get("created")),
            reverse=True,
        )
        return {
            "total_unhandled": total,
            "projects": projects_out,
            "alerts": all_unhandled,
            "resolved": all_resolved,
        }

    def _api_alerts_count(self, query) -> dict:
        """GET /api/alerts/count — 运维菜单徽标轻量计数（fix-dashboard-page-
        load-performance D5）。

        解析主体与 ``_api_alerts`` 聚合分支**同源单点**：同一
        ``_aggregatable_projects``（跨项目聚合、夹具/不存在项目跳过）与同一
        ``alerts_overview`` 单读派生视图，仅消费 unhandled 的 choices 非空
        计数、不再组装全量列表——徽标口径（未处理且携带非空裁决 choices）与
        全量端点客户端过滤严格等价（等价性由 test_dashboard_api 守卫钉死），
        响应 ``{"count": n}`` 恒 ≤1KB（基线全量响应 235KB/次，徽标管线每次
        页面加载与 SSE 事件重拉只为算这个数）。

        计数谓词与前端 useOpsAlertBadge 既有过滤逐字对齐：
        ``Array.isArray(a.choices) && a.choices.length > 0`` 的服务端等价形
        （choices 非列表视同知情类不计入）。
        """
        count = 0
        for p in self._aggregatable_projects():
            view = dashboard_data.alerts_overview(Path(p["path"]))
            for a in view["unhandled"]:
                ch = a.get("choices")
                if isinstance(ch, list) and len(ch) > 0:
                    count += 1
        return {"count": count}

    def _api_chain(self, query) -> dict:
        """处置链只读视图（add-escalation-chain-admin-arbiter 5.2）。

        ?project=<name> → 该项目链聚合（data 层 chain_overview 单读；
        在办件行级注入 ``project``——BUG-01 修复，前端处置过程弹窗分支的
        项目名依据）；缺省 → 跨项目聚合（同 _api_alerts 缺省分支口径：
        跳过 fixture/不存在项目，在办件/签名水位/上升件逐条注入
        ``project`` 字段，summary 逐项累加）。

        错误契约同 _api_alerts（**有意 200**）：?project 指向不存在/未就绪
        项目时返回 ``{"error": "project not found"}`` 字典（HTTP 仍 200，
        调用方按 body.error 判错）。零写动作——视图是观测面，本端点不提供
        任何链状态变更入口（链状态只由链运行时与管理配置通道演进）。
        """
        project_name = query.get("project", [None])[0]
        if project_name:
            project = self.server.project_by_name(project_name)
            if project is None or not project.get("exists"):
                return {"error": "project not found"}
            proot = Path(project["path"])
            view = dashboard_data.chain_overview(proot)
            # redesign-chain-panel-ui 验证修复 BUG-01：单项目分支在办行级
            # 注入 project——聚合分支逐行注入而本分支原先只有顶层 project
            # 键，前端在办行点击（it.run_id && it.project）在筛选模式下恒
            # 落降级抽屉，AdminRunModal 处置过程分支不可达。signatures/
            # escalations 行级注入系聚合分支既有形状，本分支不跟随（非本次
            # 失败根因，两分支行级形状差异勿在本端点顺手拉平）
            # 防御性拷贝与聚合分支写法对齐：chain_overview 当前每次调用
            # 新建 dict（原地写安全），拷贝以免疫数据层未来引入缓存
            in_flight_rows = []
            for item in view["in_flight"]:
                row = dict(item)
                row["project"] = project["name"]
                in_flight_rows.append(row)
            view["in_flight"] = in_flight_rows
            return {"project": project["name"], **view}

        projects_out = []
        summary_keys = ("in_flight", "signatures", "quota_exhausted", "escalations", "queue")
        totals = {k: 0 for k in summary_keys}
        in_flight = []
        signatures = []
        escalations = []
        for p in self._aggregatable_projects():
            proot = Path(p["path"])
            view = dashboard_data.chain_overview(proot)
            projects_out.append({"name": p["name"], **view["summary"]})
            for key in summary_keys:
                totals[key] += int(view["summary"].get(key) or 0)
            for section, bucket in (
                ("in_flight", in_flight),
                ("signatures", signatures),
                ("escalations", escalations),
            ):
                for item in view[section]:
                    row = dict(item)
                    row["project"] = p["name"]
                    bucket.append(row)
        escalations.sort(
            key=lambda r: _activity_created_ts(r.get("created")), reverse=True
        )
        in_flight.sort(
            key=lambda r: _activity_created_ts(r.get("started_at")), reverse=True
        )
        return {
            "total": totals,
            "projects": projects_out,
            "in_flight": in_flight,
            "signatures": signatures,
            "escalations": escalations,
            "queue": [r for r in escalations if not r.get("handled")],
        }

    def _api_chain_count(self, query) -> dict:
        """GET /api/chain/count — 运维菜单徽标轻量计数（badge 口径 = 处置
        链人工队列数，2026-12-04 用户指令）。

        徽标数字应与处置链页「人工队列」（Manual queue）磁贴一致：badge
        不再计「未处理且 choices 非空」的全部告警（原徽标语义，仍是
        ``/api/alerts/count`` 的口径——该端点保留为告警侧独立读出口）。

        解析主体与 ``_api_chain`` 聚合分支**同源单点**：同一
        ``_aggregatable_projects``（跨项目聚合、夹具/不存在项目跳过）与同一
        ``chain_overview`` 单读视图（读侧注册表回退在 queue 推导前已应用，
        链终点存量滞留件同帧计入）。人工队列口径 = ``queue``（未 handled
        上升件）内 choices 非空子集——与前端 ChainPanel queue useMemo 过滤
        ``(e.choices?.length ?? 0) > 0`` 逐字对齐（原「前端是唯一收口面」的
        服务端镜像；choices 缺省/显式 ``[]`` 视同知情类不计入）。等价性由
        test_dashboard_api 守卫钉死；响应 ``{"count": n}`` 恒 ≤1KB（不挂
        ETag，同 ``/api/alerts/count`` 的协商豁免理由）。
        """
        count = 0
        for p in self._aggregatable_projects():
            view = dashboard_data.chain_overview(Path(p["path"]))
            for r in view["queue"]:
                ch = r.get("choices")
                if isinstance(ch, list) and len(ch) > 0:
                    count += 1
        return {"count": count}

    def _api_admin_activities(self, query) -> dict:
        """读取 Administrator 活动记录（运维记录时间线）。

        ?project=<name> → 该项目全部处置活动（未处理升级关联置顶）；
        带 ?spec=<name> → 仅返回该 SPEC 相关记录（add-admin-invoke-dialog，
        服务端过滤）；缺省 → 跨项目聚合，按项目分组返回。

        分页（add-dashboard-paging-and-etag 2.1，design D3）：``page``（1 起）
        与 ``page_size``（默认 50，上限 200，非法回退默认）在**合并排序之后**
        切片；带 ``page`` 时响应追加 ``total``/``page``/``page_size``/``has_more``，
        ``projects[]`` 仅含当前页记录（按项目分组、组内保持全局相对顺序，
        平铺后即全局序）；跨项目全局排序（未处理置顶 → created 非法/缺失
        归一 0 后倒序）逐条复刻前端 allActivities 语义，置顶先于切片。缺省
        ``page`` 时响应结构与改造前逐字段一致（向后兼容，老调用方零改动）。

        archived=1（add-alerts-archive-and-overview-cache 2.2）→ 改读归档
        旁路文件（.fenix/admin_alerts_archive.jsonl），同构分页契约
        ``{"archived": true, "total", "page", "page_size", "has_more",
        "activities"}``：先 spec 过滤后分页，时间倒序；带 ?project= 时只读
        该项目归档，缺省时跨项目聚合（跳过 fixture 项目、逐条注入
        project 字段，与缺省活跃聚合同口径）合并后统一排序再分页。缺省
        （不带 archived）响应零变化。

        错误契约同 _api_alerts（**有意 200**）：?project 不存在/未就绪时返回
        ``{"error": "project not found"}`` 字典——适配函数
        ``_get_admin_activities`` 为 _json 包裹式，不能改 self._error 直写
        （会双重写响应），调用方按 body.error 判错。
        """
        project_name = query.get("project", [None])[0]
        spec_name = query.get("spec", [None])[0]
        # 判定消费共享谓词 is_archived_query（与 base.py 签名层同源，防字面
        # 口径分叉——见谓词 docstring，code-review item a4760fa5f62f）
        if is_archived_query(query):
            return self._api_archived_activities(project_name, spec_name, query)
        page, page_size = self._parse_page_params(
            query.get("page", [None])[0],
            query.get("page_size", [None])[0],
            # 与归档路径共用同一常量单源承载「缺省 50、上限 200」契约
            #（code-review item 05811a19064d，防两处字面量静默分叉）
            default_size=_ACTIVITY_PAGE_DEFAULT_SIZE,
            max_size=_ACTIVITY_PAGE_MAX_SIZE,
        )
        if project_name:
            project = self.server.project_by_name(project_name)
            if project is None or not project.get("exists"):
                return {"error": "project not found"}
            proot = Path(project["path"])
            activities = dashboard_data.get_admin_activities(proot, spec=spec_name)
            if page is None:
                # 非分页分支同分页口径：透出前也做时间戳归一排序，保证同
                # 端点两种模式记录顺序一致（code-review item 00d16b77fc6c）
                _sort_activities_frontend(activities)
                return {
                    "project": project["name"],
                    "spec": spec_name or "",
                    "activities": activities,
                }
            # 单项目路径同样按前端语义排序后切片（对 get_admin_activities 的
            # 「字符串 created 倒序」做时间戳归一校正，非法值归末位）
            _sort_activities_frontend(activities)
            total = len(activities)
            start = (page - 1) * page_size
            return {
                "project": project["name"],
                "spec": spec_name or "",
                "activities": activities[start : start + page_size],
                "total": total,
                "page": page,
                "page_size": page_size,
                "has_more": start + page_size < total,
            }

        if page is not None:
            # 分页路径：跨项目合并 → 全局排序（前端语义）→ 切片 → 按项目
            # 分组（首现顺序 = 全局相对顺序，平铺还原全局序）
            merged: list = []
            for p in self._aggregatable_projects():
                acts = dashboard_data.get_admin_activities(Path(p["path"]), spec=spec_name)
                # 先 dict(a) 拷贝再注入 project（code-review item
                # adcf402ca17a，对齐 _api_alerts 的防御性拷贝写法）
                for a in acts:
                    item = dict(a)
                    item["project"] = p["name"]
                    merged.append(item)
            _sort_activities_frontend(merged)
            total = len(merged)
            start = (page - 1) * page_size
            chunk = merged[start : start + page_size]
            projects_out: list = []
            by_name: dict = {}
            for a in chunk:
                bucket = by_name.get(a["project"])
                if bucket is None:
                    bucket = {"name": a["project"], "activities": []}
                    by_name[a["project"]] = bucket
                    projects_out.append(bucket)
                bucket["activities"].append(a)
            return {
                "projects": projects_out,
                "total": total,
                "page": page,
                "page_size": page_size,
                "has_more": start + page_size < total,
            }

        projects_out = []
        for p in self._aggregatable_projects():
            acts = dashboard_data.get_admin_activities(Path(p["path"]), spec=spec_name)
            # 先 dict(a) 拷贝再注入 project（code-review item adcf402ca17a）
            items = []
            for a in acts:
                item = dict(a)
                item["project"] = p["name"]
                items.append(item)
            # 非分页分支同分页口径：组内也做时间戳归一排序（组序仍按项目
            # 枚举序，code-review item 00d16b77fc6c）
            _sort_activities_frontend(items)
            projects_out.append({"name": p["name"], "activities": items})
        return {"projects": projects_out}

    def _api_archived_activities(self, project_name, spec_name, query) -> dict:
        """archived=1 归档只读出口（spec「归档只读出口」Requirement）。

        读侧经 get_archived_activities（JSONL 容错读、可选 spec 过滤、时间
        倒序），本方法只负责聚合口径与分页切片：has_more = total >
        page*page_size（同构活跃分页语义，先过滤后分页）。聚合口径与缺省
        活跃聚合一致：跳过 fixture 项目与不存在项目、逐条注入 project。
        """
        # 分页钳制收敛 _parse_page_params 单点（code-review item
        # 365cdcfb05d8），与活跃路径共用同一常量单源（_api_admin_activities）
        page, page_size = self._parse_page_params(
            query.get("page", [None])[0],
            query.get("page_size", [None])[0],
            default_size=_ACTIVITY_PAGE_DEFAULT_SIZE,
            max_size=_ACTIVITY_PAGE_MAX_SIZE,
            # 归档响应恒分页（total/page/page_size/has_more 必在）：page
            # 缺席回退 1，而非活跃路径的 None=全量兼容模式
            default_page=1,
        )

        if project_name:
            project = self.server.project_by_name(project_name)
            if project is None or not project.get("exists"):
                return {"error": "project not found"}
            records = dashboard_data.get_archived_activities(
                Path(project["path"]), spec=spec_name
            )
        else:
            records = []
            for p in self._aggregatable_projects():
                for r in dashboard_data.get_archived_activities(Path(p["path"]), spec=spec_name):
                    item = dict(r)
                    item["project"] = p["name"]
                    records.append(item)
            # get_archived_activities 单项目内已倒序；跨项目合并后统一倒序
            # （时间戳归一键同活跃口径，code-review item 05340542c3fb）
            records.sort(key=lambda r: _activity_created_ts(r.get("created")), reverse=True)

        total = len(records)
        start = (page - 1) * page_size
        return {
            "archived": True,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_more": total > page * page_size,
            "activities": records[start:start + page_size],
        }


    def _require_alert_target(self, project, alert_id: str, not_found_msg: str):
        """告警写端点共用的「AdminStore 构造 → read_all 存在性预检 → 404 直写」
        前奏（code-review item 5bcda72c8ca2）：_api_alert_handled /
        _api_alert_revert_supersede / _api_alert_resolve 三处内联同构，收敛
        单源防校验面漂移（共同安全契约：不存在的 alert_id 不得进入写动作）。

        形态对照 spec_routes._spec_query_or_error：预检命中返回
        (project, store, alert)；未命中已发送 404 并返回 None。404 文案由
        调用方传入——三端点现值不同（"alert not found or already handled"
        vs "alert not found"），逐字保持不收敛。项目解析与 alert_id 非空
        校验在各端点存在实质差异（400 "unknown project" vs "missing
        project"、"missing alert id" vs "alert_id and choice_id are
        required"），不属共同段，保留在各端点内。返回的 alert 是锁外快照；
        进锁后的判定以调用方锁内复检为准（resolve 的 check→execute→mark
        串行化契约）。存在性预检在锁外（code-review item 5cc1d3d14d22）：
        不存在的 alert_id 不建锁条目，防随机 id 请求撑大 _ADJUDICATION_LOCKS。
        """
        from core.admin_store import AdminStore

        store = AdminStore(Path(project["path"]), logger)
        alert = next((r for r in store.read_all() if r.get("id") == alert_id), None)
        if alert is None:
            self._error(404, not_found_msg)
            return None
        return project, store, alert


    def _api_alert_handled(self, alert_id: str, query) -> None:
        """标记某条告警为已处理；成功后广播让前端横幅刷新。

        kind 分派在 ``mark_alert_handled``（ESCALATION→mark_handled，
        SIGNAL→mark_signal_handled）：不可裁决 SIGNAL 记录（alert-resolve
        400 文案指引本路径，code-review item 08f4820799eb）亦可经此闭环。
        注解 ``-> None``：全部路径经 ``self._error``/``self._json`` 直写
        响应、不返回值（code-review item dc1b749f1743）。
        """
        project = self._project_from_query(query)
        if project is None:
            self._error(400, "unknown project")
            return
        if not project.get("exists"):
            # 404「资源不存在」语义，与 _api_alert_resolve 及全仓写路径统一，
            # 不再与 resolve 的同条件 404 分叉（code-review item 60ca51790701）
            self._error(404, "project not found")
            return
        if not alert_id:
            self._error(400, "missing alert id")
            return
        # 存在性预检在锁外（code-review item 5cc1d3d14d22，与 _api_alert_resolve
        # 同款）：不存在的 alert_id 不建锁条目，防随机 id 请求撑大
        # _ADJUDICATION_LOCKS；命中后进锁再标记，串行化不变量不变。
        resolved = self._require_alert_target(
            project, alert_id, "alert not found or already handled"
        )
        if resolved is None:
            return
        # 与 alert-resolve 共用同一把 per-alert 锁（code-review item 459f38a3f141）：
        # mark 若不持锁，可在 resolve 持锁通过 409 快照检查、正执行映射动作的窗口
        # 内插入把告警标记 handled，令 resolve 仍把动作执行完——「已 handled 告警
        # 不执行动作」的不变量被破坏。收敛到同锁后两个方向均串行化：本路径先抢到
        # 锁则 resolve 后读快照命中 409；resolve 先完成则本路径 mark 幂等返回
        # False（404 如实上报）。mark_alert_handled 内部只走 store 级锁，无重入。
        with _adjudication_lock(alert_id):
            try:
                marked = dashboard_data.mark_alert_handled(
                    Path(project["path"]), alert_id
                )
            except Exception:
                # mark 失败兜底（code-review item 254d94c3d435）：store 层写入做
                # 文件 IO + flock，异常裸逃落 _handle_inner 通用 500，破坏本端点
                # docstring 自述的「全部路径经 self._error/self._json 直写响应」
                # 契约；对齐 alert-resolve 同操作守卫（item 07598f6d04ef）转
                # 结构化错误，不外泄裸异常文本。
                logger.exception("alert handled 标记写入异常 alert=%s", alert_id)
                self._error(500, "handled 标记写入失败（告警保持未处理，可重试）")
                return
            if not marked:
                self._error(404, "alert not found or already handled")
                return
        try:
            self.server.sse_hub.broadcast(
                {
                    "project": project["name"],
                    "type": "alerts",
                    "summary": dashboard_data.alerts_summary(Path(project["path"])),
                }
            )
        except Exception as e:
            # 广播失败留痕（code-review item 95ab3853f55d）：旧 `except: pass`
            # 把（含 payload 形态错误等编程错误的）一切失败静默吞掉，持续失败的
            # 广播无迹可查。降级为 WARNING 不阻断已成功的处置动作。
            logger.warning("SSE 广播失败（告警已处置，横幅可能滞后）: %s", e)
        self._json({"ok": True, "id": alert_id})


    def _api_alert_revert_supersede(self, alert_id: str, query) -> None:
        """POST /api/alerts/<id>/revert-supersede?project=<name> — 撤销失效标记。

        add-provider-validation-alert-governance 4.3：superseded（同根因批量
        失效）的误失效人工纠错面——恢复未处理态、重新进入待处理视图与升级链
        口径。判定单点在 ``AdminStore.revert_supersede``（仅 superseded 态
        生效，其余终态 404 如实上报）。成功后广播刷新横幅。撤销写动作与
        同文件其余告警写端点同口径持有 per-alert 锁：锁内快照复核仍处
        superseded 态后再写入（code-review item 983fa4732cce）。
        """
        project = self._project_from_query(query)
        if project is None:
            self._error(400, "unknown project")
            return
        if not project.get("exists"):
            self._error(404, "project not found")
            return
        if not alert_id:
            self._error(400, "missing alert id")
            return
        # AdminStore 构造+read_all 存在性预检+404 直写收拢
        # _require_alert_target（code-review item 5bcda72c8ca2）
        resolved = self._require_alert_target(project, alert_id, "alert not found")
        if resolved is None:
            return
        _, store, _ = resolved

        from core.admin_store import SUPERSEDED_BY

        # 与 _api_alert_handled / _api_alert_resolve / _api_alerts_clear 同一
        # per-alert 锁口径（code-review item 983fa4732cce）：superseded 撤销也是
        # 告警状态写动作，不持锁则可在 resolve 持锁通过 409 快照检查、正执行
        # 映射动作的窗口内并发翻转同一告警状态；双击 revert 的自并发同样收敛
        # 到锁内串行，不再只靠 store 级单写锁兜底（不变量见 _api_alert_handled
        # 处注释）。
        with _adjudication_lock(alert_id):
            # 锁内快照复核仍处 superseded 态（对齐 resolve 锁内复检形态，
            # _require_alert_target 返回的 alert 是锁外快照）：预检到进锁之间
            # 记录可能已被并发处置/回退，复核不过即 404，与 store 层拒回退
            # 路径同文案如实上报（store.revert_supersede 自身仍在写锁内复验
            # 同一前提，此处复核为对齐串行化口径并尽早退出）。
            alert = next(
                (r for r in store.read_all() if r.get("id") == alert_id), None
            )
            if alert is None or alert.get("handled_by") != SUPERSEDED_BY:
                self._error(404, "alert is not in superseded state")
                return
            try:
                reverted = dashboard_data.revert_superseded_alert(
                    Path(project["path"]), alert_id
                )
            except Exception:
                # store 层写入（文件 IO + flock）异常守卫（code-review item
                # 254d94c3d435）：对齐 alert-resolve 同操作口径（item 07598f6d04ef）
                # 转结构化错误，不外泄裸异常文本。
                logger.exception("alert superseded 撤销写入异常 alert=%s", alert_id)
                self._error(500, "撤销失效标记写入失败（告警状态未变，可重试）")
                return
            if not reverted:
                # 非 superseded 态（人工处置/自愈/auto-resolve 等终态）不可经本
                # 入口回退——404 如实上报，不静默假成功
                self._error(404, "alert is not in superseded state")
                return
        try:
            self.server.sse_hub.broadcast(
                {
                    "project": project["name"],
                    "type": "alerts",
                    "summary": dashboard_data.alerts_summary(Path(project["path"])),
                }
            )
        except Exception as e:
            logger.warning("SSE 广播失败（告警已撤销失效标记）: %s", e)
        self._json({"ok": True, "id": alert_id, "reverted": True})

    def _api_alert_resolve(self, query) -> None:
        """POST /api/alert-resolve — 人工裁决一次选择完成处置闭环（4.1）。

        body ``{project, alert_id, choice_id, note?}``。按序：
        (1) 校验告警存在且未 handled，按 alert ``signal_type`` 从注册表校验
        ``choice_id`` 合法（记录内 choices 优先，缺失回退注册表；不可裁决
        信号合法集为空 → 直接 400，不放行执行器的注册表级反查）；(2) 执行
        choice 映射动作（``execute_adjudication_choice`` 共享执行器）；(3)
        标记告警 handled（ESCALATION 走 ``mark_handled``，SIGNAL 走
        ``mark_signal_handled``）并落 DISPOSITION 处置留痕（choice_id/note/
        动作步骤摘要）；(4) SSE 广播刷新横幅。

        (1)→(3) 全程持有 per-alert 进程内锁（code-review item 3c57cd9db3e8）：
        handler 跑在 ThreadingHTTPServer 上，store 锁只串行化单次写入，不锁
        复合序列——不串行化则同告警并发 POST 可双双通过 handled 快照检查、
        把动作执行两遍。任一步失败返回结构化错误且不标记 handled；已执行的
        前序动作在错误信息中如实报告（不做虚假回滚声明）。注解 ``-> None``：
        全部路径经 ``self._error``/``self._json`` 直写响应、不返回值
        （code-review item 5df694db80ea）。
        """
        project_name = (query.get("project", [None])[0]) or None
        body = self._read_json_body()
        if body is None:
            return
        alert_id = str(body.get("alert_id") or "").strip()
        choice_id = str(body.get("choice_id") or "").strip()
        # 类型防线（code-review item fbbbd13c7cc7，对齐 run_routes._api_run_cancel
        # 对 reason 的 400 先例）：dict/list/数字/布尔等非字符串 note 直接 400，
        # 避免 str() 静默强转把 Python repr 形态脏数据（如 "{'a': 1}"）落进
        # DISPOSITION 留痕与 summary 审计轨迹；缺省（键不存在/None）仍按未提供处理。
        body_note = body.get("note")
        if body_note is not None and not isinstance(body_note, str):
            self._error(400, "note must be a string")
            return
        note = body_note or ""
        if not project_name:
            project_name = str(body.get("project") or "").strip()
        if not project_name:
            self._error(400, "missing project")
            return
        project = self.server.project_by_name(project_name)
        if project is None or not project.get("exists"):
            self._error(404, "project not found")
            return
        if not alert_id or not choice_id:
            self._error(400, "alert_id and choice_id are required")
            return
        proot = Path(project["path"])

        from core.admin_store import DISPOSITION, SIGNAL
        from core.dashboard.data.adjudication_choices import choices_for

        # 存在性预检在锁外（code-review item 5cc1d3d14d22）：本端点曾对任意
        # 非空 alert_id 先建锁再查存在性（404 也建锁），循环携带随机 alert_id
        # 的请求可让 _ADJUDICATION_LOCKS 无界增长。404 无动作可执行、无需
        # 串行化，改为先只读预检；命中后才进锁，锁内仍以下方快照复检为准
        # （409 幂等语义不变，check→execute→mark 串行化不受影响）。
        # AdminStore 构造+read_all 预检+404 直写收拢 _require_alert_target
        #（code-review item 5bcda72c8ca2）；store 取自返回值，锁内快照复检
        # 与标记/留痕复用同一实例（与原就地构造等价）。
        resolved = self._require_alert_target(project, alert_id, "alert not found")
        if resolved is None:
            return
        _, store, _ = resolved

        # check(handled 快照)→execute→mark 全程串行化（见 docstring）
        with _adjudication_lock(alert_id):
            alert = next((r for r in store.read_all() if r.get("id") == alert_id), None)
            if alert is None:
                self._error(404, "alert not found")
                return
            if alert.get("handled"):
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language 展开
                self._error(409, "alert already handled（不重复执行动作）",
                            key="error.alert_already_handled")
                return

            signal_type = str(alert.get("signal_type") or "")
            spec = str(alert.get("spec") or "")
            # choice 合法性：记录内 choices 优先（发射点快照），键缺失/None 回退
            # 注册表。显式空列表 [] 不回退（code-review item 9c88822928cb）：
            # `or` 判空会把显式 [] 快照与缺失混同——AdminStore._normalize_entry
            # 合法保留 []（仅非列表/元素非 dict 才归一 None），若发射点注册表为空
            # （快照即 []、本意不可裁决），之后注册表为该 signal_type 新增了
            # choice，本告警就会被放行执行 abandon/force_advance 等破坏性动词，
            # 恰好绕过 item 14b854aeccf9 堵住的口子。isinstance 区分「键缺失/归一
            # None」（回退注册表）与「显式空快照」（[] 走下方既有「无合法 choice
            # 集」400 拒绝路径，不可裁决而非崩溃）。
            # 合法集为空（不可裁决信号：桶 0/自愈类、signal_type 缺失——
            # choices_for() 返回空元组且记录无快照）→ 直接 400 拒绝（code-review
            # item 14b854aeccf9）：此前的空集直通会让 execute_adjudication_choice
            # 的注册表级反查接受任意已注册 choice_id（含 abandon/force_advance/
            # skip_review_gate 等破坏性动词）执行到本告警 spec 上，与端点契约相悖。
            ch = alert.get("choices")
            record_choices = ch if isinstance(ch, list) else choices_for(signal_type)
            valid_ids = [c.get("id") for c in record_choices if isinstance(c, dict)]
            if not valid_ids:
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language 展开
                self._error(
                    400,
                    f"该告警不可人工裁决（signal_type={signal_type or '缺失'}，无合法 "
                    "choice 集）：知情/自愈类信号请用「标记已处理」完成处置",
                    key="error.alert_not_adjudicable",
                    signal_type=signal_type or "缺失",
                )
                return
            if choice_id not in valid_ids:
                legal = "、".join(
                    f"{c.get('id')}({c.get('label')})"
                    for c in record_choices
                    if isinstance(c, dict)
                )
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language 展开
                self._error(400, f"非法 choice_id '{choice_id}'，该信号合法选项：{legal}",
                            key="error.invalid_choice_id",
                            choice_id=choice_id, legal=legal)
                return

            # 执行映射动作（共享执行器：与 Administrator 处置消费同一路径）
            try:
                result = dashboard_data.execute_adjudication_choice(
                    proot, spec, choice_id, note=note, signal_type=signal_type
                )
            except Exception:
                # 动作执行异常：不标记 handled。不外泄裸异常文本（对齐 base.py
                # 泛化文案策略与 regression_routes 同款）：str(e) 可能携带内部
                # 路径/权限细节，客户端收固定文案，细节经上一行日志留痕。
                logger.exception("alert-resolve 动作执行异常 alert=%s", alert_id)
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language 展开
                self._error(500, "动作执行异常（告警保持未处理，可重试裁决）",
                            key="error.adjudication_exec_failed")
                return
            steps = result.get("steps") or []
            if not result.get("ok"):
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language
                # 展开（detail 含既有 error 文本与已执行步骤拼接，zh 逐字不变）
                _detail = f"{result.get('error') or '动作未成功执行'}" + (
                    f"（已执行步骤：{'；'.join(steps)}）" if steps else ""
                )
                self._error(
                    400,
                    _detail + "（告警保持未处理，可调整后重试）",
                    key="error.adjudication_not_ok",
                    detail=_detail,
                )
                return

            # handled 标记：kind 差异约定（ESCALATION→mark_handled，
            # SIGNAL→mark_signal_handled 直接更新 handled 字段）
            try:
                marked = (
                    store.mark_signal_handled(alert_id)
                    if alert.get("kind") == SIGNAL
                    else store.mark_handled(alert_id)
                )
            except Exception:
                # mark 失败兜底（code-review item 07598f6d04ef）：此步做文件 IO +
                # flock，异常裸逃会破坏端点结构化错误契约，且此时映射动作已执行
                # 成功——客户端若按既有「可重试裁决」文案重试，会把 abandon/
                # force_advance/raise_budget 等动作再执行一遍（per-alert 锁只防
                # 并发 double-apply，防不了这种错误路径上的顺序重放）。返回结构化
                # 错误并如实告知「动作已执行但 handled 标记未落盘」（对齐留痕失败
                # 分支 896c7e54dafd 的如实告知口径），不外泄裸异常文本。
                logger.exception("alert-resolve handled 标记写入异常 alert=%s", alert_id)
                # add-framework-i18n-zh-en 4.4：文案经消息目录，按 Accept-Language 展开
                self._error(
                    500,
                    "动作已执行成功，但 handled 标记写入失败"
                    "（告警仍显示未处理；请勿直接重试裁决，以免动作重复执行）",
                    key="error.handled_mark_failed",
                )
                return

            # 处置留痕：DISPOSITION 记录（choice_id/note/动作步骤摘要，
            # 对 dashboard admin 活动区可见，作为裁决审计轨迹）
            disposition_logged = False
            try:
                written = store.append(
                    {
                        "kind": DISPOSITION,
                        "signal_type": signal_type or None,
                        "spec": spec or None,
                        "severity": alert.get("severity"),
                        "description": alert.get("description"),
                        "action_taken": "；".join(steps),
                        "result": "success",
                        "recommended_action": "",
                        "summary": f"人工裁决 {choice_id}（{result.get('action')}）"
                        + (f"：{note}" if note else ""),
                        "choice_id": choice_id,
                        "note": note,
                        "source": "alert-resolve",
                        "error": "",
                    }
                )
                # append 拒写契约（AdminStore.append 文件损坏留底被下限保护拒写
                # 时返回 None、记录未落盘，item 2570ca391771）：以返回值判定而非
                # 仅异常，防拒写无异常时 disposition_logged 假 True（code-review
                # item 7449befad4f2）
                disposition_logged = written is not None
            except Exception as e:
                # 留痕失败不回滚已执行的动作与 handled 标记，如实告知
                #（结果经 disposition_logged 下发，前端不再假称「留痕已写入」，
                # code-review item 896c7e54dafd）
                logger.warning("alert-resolve 处置留痕写入失败 alert=%s: %s", alert_id, e)

        try:
            self.server.sse_hub.broadcast(
                {
                    "project": project["name"],
                    "type": "alerts",
                    "summary": dashboard_data.alerts_summary(proot),
                }
            )
        except Exception as e:
            logger.warning("SSE 广播失败（告警已处置，横幅可能滞后）: %s", e)
        resp = {
            "ok": True,
            "id": alert_id,
            "choice_id": choice_id,
            "action": result.get("action"),
            "steps": steps,
            "marked": bool(marked),
            "disposition_logged": disposition_logged,
            "note": note,
        }
        if not marked:
            # mark 幂等返回 False（code-review item b0a65fc4cf01）：per-alert 锁
            # 只串行化 HTTP 侧，daemon auto-resolve（AdminStore.auto_resolve 直写
            # store、不取本锁）可在快照检查通过后、mark 前把告警先行闭环——此时
            # 本请求的映射动作已执行生效，仅显式提示「告警已被并行闭环」，客户端
            # 不再把 marked=false 误读为「未闭环」。
            resp["warning"] = (
                "动作已执行，但该告警已被并行路径先行闭环（handled 标记非本次"
                "请求写入）；请以处置留痕为准核对"
            )
        self._json(resp)

    def _api_alerts_clear(self):
        """清理所有事件：把全部项目未处理升级告警标记为已处理；逐项目广播刷新横幅。

        与 `_api_alerts` / `_api_admin_activities` 一致地**跳过 fixture 项目**
        （code-review item cb7a35748089）：夹具告警为验证噪音、本就不进人工聚合
        视图，但旧实现仍对其 mark_all_alerts_handled 并广播其摘要——用户「清理
        可见横幅」会静默改写隐藏的夹具状态，且破坏夹具 reset 契约（夹具告警
        只应经 bin/fixture_scheduling_showcase.py --reset 复位）。
        """
        cleared = 0
        failed = 0
        # 聚合口径单源（code-review item 6c70c29fa1d5）：fixture/exists 过滤
        # 收敛 _aggregatable_projects，不再内联复写谓词
        for p in self._aggregatable_projects():
            proot = Path(p["path"])
            # 与 _api_alert_handled / alert-resolve 同一 per-alert 锁口径
            # （code-review item 05bbe3368891）：mark_all_alerts_handled 内部
            # 只走 store 级锁，可在 resolve 持锁通过 409 快照检查、正执行映射
            # 动作的窗口内把告警插入标记 handled，令 resolve 仍把 abandon/
            # force_advance 等动作执行完（不变量见 _api_alert_handled 处注释）。
            # 先取未处理告警 id，逐个持 _adjudication_lock 后再标记：本路径先
            # 抢到锁则 resolve 后读快照命中 409 不执行动作；resolve 先完成则
            # mark 幂等返回 False 不计数。
            for alert in dashboard_data.get_unhandled_alerts(proot):
                alert_id = str(alert.get("id") or "")
                if not alert_id:
                    continue
                with _adjudication_lock(alert_id):
                    # 逐告警捕获（code-review item 254d94c3d435）：store 层写入
                    # 做文件 IO + flock，单条异常不再中断剩余告警/剩余项目的
                    # 清理；失败计数随响应透出，客户端可感知部分完成状态。
                    try:
                        if dashboard_data.mark_alert_handled(proot, alert_id):
                            cleared += 1
                    except Exception as e:
                        failed += 1
                        logger.warning(
                            "清理告警标记失败 project=%s alert=%s: %s",
                            p["name"],
                            alert_id,
                            e,
                        )
            try:
                self.server.sse_hub.broadcast(
                    {
                        "project": p["name"],
                        "type": "alerts",
                        "summary": dashboard_data.alerts_summary(proot),
                    }
                )
            except Exception as e:
                # 广播失败留痕（code-review item 95ab3853f55d），同 _api_alert_handled。
                logger.warning(
                    "SSE 广播失败（告警已清理，横幅可能滞后）: %s", e
                )
        self._json({"ok": True, "cleared": cleared, "failed": failed})

