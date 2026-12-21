"""base.py — H0 HTTP 底座（refactor-giant-classes D1/D3/D5）。

原为 DashboardHandler 的 HTTP 底座方法（`core/dashboard/server.py`），
原样搬移为 mixin（方法体零改动）。

D5 约定：各组方法采用 mixin 模式，DashboardHandler 继承各组 mixin
（MRO 中资源组排在 BaseHTTPRequestHandler 之前）。

D3 patch 缝隙：
- `MAX_POST_BODY` 常量仍定义在 `core.dashboard.server` 命名空间（测试
  monkeypatch 该命名空间属性）——本模块经 `core.dashboard.server`
  命名空间延迟解析；
- `_GZIP_EXT`/`_GZIP_MIN` 类常量随本 mixin 迁移（无外部 patch 依赖）。

H1 路由分派链（`_handle_api`/`_handle_api_post`/`_handle_api_delete`）
随各资源子路由摘出后收敛为表驱动（design D1 表 C H1，task 4.5）——
本模块即承载 H0 HTTP 底座**与**该 H1 表驱动分派链（三张路由表 + 全部适配
函数），二者同处本文件。
"""

from __future__ import annotations

import gzip
import hmac
import ipaddress
import json
import logging
import os
import re as _re
import socket
import urllib.parse

# fenixd. 层级字面量（tests/test_logger_no_bypass.py：core/ 禁 __name__ 旁路）
logger = logging.getLogger("fenixd.dashboard.routes.base")


# ── 变更类请求 Host 允许列表（code-review item c88388db6ddc）─────────
# 职责边界（code-review item 55190bdd8fb6 改写）：本允许列表**仅防浏览器
# 侧 DNS rebinding，不构成鉴权**——Host 头对任意非浏览器客户端
# （curl/脚本）可任意伪造，公网隧道部署下不能把它当写端点的安全边界用。
# 变更类请求的真实凭据闸是下方 FENIX_DASHBOARD_TOKEN token 校验
# （_write_token_allowed，token 配置态才生效）；两者在 _handle_inner
# 派发入口串联：Host 允许列表管 rebinding 面，token 管凭据。token 未
# 配置时行为与本闸引入前完全一致——此时生产部署应在 frp 隧道层配
# Basic Auth（见 _write_token_allowed 未配置分支的一次性 WARNING）。
#
# 放行规则（item c88388db6ddc 原样保留）：
# - 本常量即主机名白名单种子（大小写不敏感、含任意端口变体）：localhost
#   与 frp 隧道主机名 home.icyfenix.cn（部署事实，来源=用户全局 CLAUDE.md；
#   换域名/加域名改本常量即可）；
# - 回环与 IP 字面量 Host（127.0.0.1/[::1]/局域网 IP，含端口变体）按
#   「浏览器 rebinding 攻击不可能产生 IP 字面量 Host」放行——不削弱防御
#   且兼容局域网 IP 直访；
# - Host 头缺失（HTTP/1.0 客户端）放行——浏览器必带 Host，缺失形态不构成
#   rebinding 面；
# - 其余 Host 的变更类请求 403 并留一行日志。
WRITE_METHOD_HOST_ALLOWLIST = ("localhost", "home.icyfenix.cn")

# ── 变更类请求访问 token（code-review item 55190bdd8fb6）─────────────
# 写类端点的独立凭据通道：部署方经环境变量 FENIX_DASHBOARD_TOKEN 配置
# 访问 token 后，变更类请求（POST/DELETE 等非 GET/HEAD/OPTIONS）须携带
# X-Fenix-Token 头（或 ?token= 查询参数）且值匹配，否则 403。读类请求
# 与 /proto/、/screenshots/ 等公网原型评审通道零影响——token 配置与否
# 都不破坏公网评审与仪表盘正常使用。读通道的风险收敛另见 static_routes
# /files/ 通道的源码型后缀 token 态闸（item 883813eccc97）。
DASHBOARD_TOKEN_ENV_VAR = "FENIX_DASHBOARD_TOKEN"
_WRITE_TOKEN_HEADER = "X-Fenix-Token"

# token 未配置态的一次性 WARNING 标记（进程级，避免每请求刷日志）
_TOKEN_GATE_WARNED = False


# ── H1 路由分派链（design D1 表 C H1，task 4.5）──────────────────────
# 表驱动 + 按资源委派。路由表条目含可扫描 pattern 字面量（design D4
# task 4.6 gen-route-map 扫描源），按注册顺序匹配。精确路由优先于
# 前缀/后缀（表序即优先级），MUST NOT 让裸后缀 matcher 前置精确 matcher。
# POST 链 4 个裸 endswith（/start /stop /restart /install-hosting）
# 是方法**最后 4 个分支**，须排在 /api/project/describe 之后（保留陷阱）。
# DELETE 的 /api/projects/<name> 在独立方法中。
#
# 条目结构: (kind, pattern, handler)  —— 3 元组（code-review item 46526caaf62f：
# 旧注释写作 4 元组含 json_flag，但 _dispatch_table 实际按 3 值解包，照旧注释
# 写 4 元组会在请求期 ValueError: too many values to unpack）
#   kind   ∈ {"exact", "regex", "suffix"}
#   pattern: 路由字面量（精确匹配串 / 正则 pattern / 后缀串）
#   handler: handler 函数引用（self, path, query, m） → None（handler 自写响应）
#
# 参数化路径用 regex capture group（/api/specs/<spec>、/api/runs/<id>、
# /api/alerts/<id>/handled、/api/projects/<name>）。


# ── GET 路由适配函数 ──────────────────────────────────────────────────

# ── ETag 签名函数（add-dashboard-paging-and-etag 1.2/1.3）────────────
# 约定：(s, q, m) → str | None。None = 该请求不参与协商（数据源无法廉价/
# 完整签名，或项目缺失——其响应本就是错误体），适配层既不协商也不挂 ETag
# 头（宁缺 304 不假 304）。304 短路发生在 route handler 调用之前（兼容
# _api_config_get 等自含响应 handler），见 _dispatch_table。
#
# ?project=X 变体的签名只依赖 X 的数据源（spec 契约）；跨项目聚合端点的
# 签名叠加 registry 项目清单（聚合集合本身是响应形状的一部分）。

def _resolve_project_for_sig(s, query):
    """签名函数共用的只读项目解析：缺失/未知/不存在项目返回 None。

    不复用 _project_or_user_scope：它在失败分支自写 404 响应，签名阶段绝
    不能写响应（协商可能命中 304 短路）。_project_from_query 则是纯查询
    （只做字典查找返回 dict/None，不写任何响应，调用方须自行处理 None
    分支，code-review item 81fe3c75b483），但不核验 exists 且把「无参」
    与「不存在」折叠为同一 None——故就地内联，缺失/未知/不存在统一返回
    None 供签名层降级。
    """
    name = query.get("project", [None])[0]
    if not name:
        return None
    project = s.server.project_by_name(name)
    if project is None or not project.get("exists"):
        return None
    return project


def _sig_overview(s, q, m):
    from pathlib import Path

    from core.dashboard import data as dashboard_data
    from core.dashboard.data import signature as _sig

    parts = []
    for p in s.server.projects():
        # 项目清单本身（name/path/discovered/fixture 标记）参与哈希：
        # registry 列表变化必翻签名（聚合集合是响应形状的一部分）
        parts.append(
            (p.get("name"), p.get("path"), p.get("discovered"), p.get("fixture"))
        )
        if not p.get("exists"):
            continue
        proot = Path(p["path"])
        # 项目数据源签名组件复用 SummaryIndex 槽内聚合（fix-dashboard-page-
        # load-performance D2）：project_signature 探针未变 → 直接复用槽内
        # 聚合签名（与 /api/specs 同槽同源，免每请求重付聚合哈希）；探针翻变
        # → get_with_signature 重算回填。槽签名不可得（None）时回退
        # project_signature 直算（宁缺不假，降级纪律同构）。
        slot_sig = None
        summary_index = getattr(s.server, "summary_index", None)
        if summary_index is not None:
            try:
                slot_sig = summary_index.overview_slot_signature(proot)
            except Exception:  # noqa: BLE001 —— 签名降级面（同 _route_etag 纪律）
                logger.exception("overview 槽签名复用失败，回退 project_signature")
                slot_sig = None
        parts.append(slot_sig if slot_sig is not None else _sig.project_signature(proot))
        # daemon/托管态探针的 TTL memo 值直接参与哈希（宁多勿漏）：memo 翻转
        # 必须翻转 ETag，否则概览 daemon/hosting 列假 304
        parts.append(dashboard_data.daemon_health(proot))
        parts.append(dashboard_data.hosting_state(proot))
    parts.append(_sig.registry_signature(s.server.registry))
    return _sig.combine(parts)


def _sig_spec_detail(s, q, m):
    from pathlib import Path

    from core.dashboard import data as dashboard_data
    from core.dashboard.data import signature as _sig

    project = _resolve_project_for_sig(s, q)
    if project is None:
        return None
    spec = urllib.parse.unquote(m.group(1))
    proot = Path(project["path"])
    # spec 不存在（活跃 STATE、归档清单、归档目录均无命中）→ 响应恒为
    # 错误体，不参与协商（错误响应不挂 ETag）
    entry = s.server.summary_index.state_snapshot(proot).get(spec)
    if entry is None:
        entry = dashboard_data.parse_archived_state(proot).get(spec)
    if entry is None and dashboard_data.resolve_spec_dir(proot, spec) is None:
        return None
    return _sig.spec_detail_signature(proot, spec)


def _aggregate_alerts_sig(s, sig_fn):
    """跨项目告警类聚合签名（code-review item a71bde47b10c 提取的单点循环）。

    与 _api_alerts 同口径跳过 fixture/不存在项目，聚合集合（registry）参与
    哈希——_sig_alerts 与 _sig_admin_activities 归档分支共用同一实现，
    「同口径、不得分叉」由单点保证，新增聚合端点复用本助手而非再抄一份。
    """
    from pathlib import Path

    from core.dashboard.data import signature as _sig

    parts = [_sig.registry_signature(s.server.registry)]
    for p in s.server.projects():
        if p.get("fixture") or not p.get("exists"):
            continue
        parts.append(sig_fn(Path(p["path"])))
    return _sig.combine(parts)


def _sig_alerts(s, q, m):
    from pathlib import Path

    from core.dashboard.data import signature as _sig

    project = _resolve_project_for_sig(s, q)
    if project is not None:
        return _sig.admin_alerts_signature(Path(project["path"]))
    # 两种 None 须区分（比照 _sig_config，code-review item 6580b243990d）：
    # 带 project 但解析不到（未知/不存在）→ 响应本就是 200+error 错误体
    # （_api_alerts 有意 200 契约），返回 None 退出协商——否则错误体会挂上
    # 随任意项目告警翻转的聚合 ETag，携带 If-None-Match 的条件请求永不稳定
    # 命中，且跨 URL 共享同一假签名（宁缺 304 不假 304）；仅 query 缺
    # project 才是合法聚合作用域。
    if q.get("project", [None])[0]:
        return None
    # 跨项目聚合：同口径循环单点在 _aggregate_alerts_sig
    return _aggregate_alerts_sig(s, _sig.admin_alerts_signature)


def _sig_admin_activities(s, q, m):
    from pathlib import Path

    from core.dashboard.data import signature as _sig
    # 延迟导入消费共享谓词（code-review item a4760fa5f62f）：archived 判定
    # 与 _api_admin_activities 收敛 alert_routes.is_archived_query 单源，
    # 字面口径不再靠注释纪律同步；函数内导入避免经 routes 包 __init__ 的
    # mixin re-export 与 server.py 导入图成环（同本文件签名函数既有
    # 延迟导入范式）。
    from core.dashboard.routes.alert_routes import is_archived_query

    # ?archived=1 数据源切换为归档旁路文件（admin_alerts_archive.jsonl，见
    # _api_admin_activities），签名须与响应数据源对齐（code-review item
    # 3da93afce0c9）：归档文件独立变化（活跃写回失败、人工/外部改动归档）
    # 时 ETag 必须翻转，否则携带 If-None-Match 的归档页假 304。archived
    # 判定与 _api_admin_activities 共用同一谓词单源，不随任一侧独立放宽。
    if is_archived_query(q):
        project = _resolve_project_for_sig(s, q)
        if project is not None:
            base = _sig.admin_alerts_archive_signature(Path(project["path"]))
        elif q.get("project", [None])[0]:
            # 带 project 但解析不到 → 响应本就是 200+error 错误体（_api_
            # admin_activities/_api_archived_activities 与 _api_alerts 同一
            # 有意 200 契约），退出协商（同 _sig_alerts 的两种 None 区分）
            return None
        else:
            # 跨项目聚合：与 _sig_alerts 聚合分支同一循环（单点 _aggregate_alerts_sig）
            base = _aggregate_alerts_sig(s, _sig.admin_alerts_archive_signature)
    else:
        # 活跃路径：数据源与 /api/alerts 同一文件（admin_alerts.json）。
        # 本端点响应表示还随 ?spec=（服务端过滤）/?page=/?page_size=（切片）
        # 变化，/api/alerts 不消费这些参数（_sig_alerts 故不并入），见末尾。
        base = _sig_alerts(s, q, m)
        if base is None:
            # 错误体退出协商由 _sig_alerts 判定，None 直传（勿入 combine：
            # None 部件会哈希出 ETag，破坏「None=不参与协商」语义）
            return None
    # 签名与响应表示一一对应（code-review item 4522e48e239d）：spec/page/
    # page_size 的原始值并入稳定串后组合——原始值直入哈希（非法值归一属更细
    # 粒度方向：语义等价变体宁少 304，不可跨变体假 304）；缺省时该串恒定，
    # 无参请求仍共享同一 ETag。archived 分支响应同样随这三参变化，统一并入。
    return _sig.combine(
        [
            base,
            "|".join(
                f"{k}={q.get(k, [''])[0] or ''}"
                for k in ("spec", "page", "page_size")
            ),
        ]
    )


def _sig_config(s, q, m):
    from core.dashboard.data import signature as _sig

    # 两种 None 须区分（code-review item c96182fb5abc）：仅 query 缺 project
    # 参数才是合法用户级作用域（_api_config_get 契约）；带了 project 但解析
    # 为 None（未知/不存在项目，响应本应是 404 错误体）返回 None 退出协商
    # ——否则用户级 ETag 会把 404 短路成空 304（宁缺 304 不假 304）。
    if not q.get("project", [None])[0]:
        # 缺 project 参数 = 合法用户级作用域，签名只依赖用户级 config.yaml
        return _sig.config_signature(None)
    project = _resolve_project_for_sig(s, q)
    if project is None:
        return None
    return _sig.config_signature(project["path"])


def _if_none_match_hit(header_value: str, etag: str) -> bool:
    """RFC 7232 If-None-Match 比对：`*` 命中任意；列表逐项比对；弱化符 W/ 剥离。"""
    # 裸逗号切分成立的前提：内部 ETag（_route_etag 包裹的签名哈希）不含逗号
    # （code-review item 691adb60fb10）。RFC 7232 允许含逗号的带引号 opaque
    # ETag（如 "a,b"），届时须改引号感知解析（逐段扫描引号边界而非裸切分）；
    # 当前最坏后果仅是漏匹配回退 200 全量响应，不会假 304。
    for candidate in header_value.split(","):
        candidate = candidate.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False


def _get_projects(s, p, q, m):
    s._json(s._api_projects())

def _get_overview(s, p, q, m):
    s._json(s._api_overview())

def _get_specs(s, p, q, m):
    # _api_specs 是自含响应 handler（fix-specs-api-latency 3.1：内部自写
    # _json/_write_304，协商在 handler 内联完成）——适配器裸调用勿再包
    # _json：自含 handler 再包一层会 keep-alive 双写响应污染下一请求
    # （同 _get_config 注记）。
    s._api_specs(q)

def _get_spec_detail(s, p, q, m):
    spec = urllib.parse.unquote(m.group(1))
    s._json(s._api_spec_detail(spec, q))

def _get_runs_watch(s, p, q, m):
    # 后缀判定先于 unquote（code-review item 2ceb4df0981b）：%2F 编码斜杠解码后
    # 才会现身，若解码后再判后缀，"foo%2Fwatch" 会被误剥成 watch 订阅并改道到
    # id "foo"；以编码形态判定 is_watch，解码后含 / 的 id 统一走下方 400 防线
    raw = m.group(1)
    is_watch = raw.endswith("/watch")
    rest = urllib.parse.unquote(raw)
    run_id = rest[: -len("/watch")] if is_watch else rest
    # 空 id 与尾斜杠变体显式 400（code-review item be55988449c1）：/api/runs//watch
    # 剥后缀得空串、/api/runs/foo/ 整体落成尾斜杠 id，原先静默下传靠下游
    # 200+error 字典兜底。run_id 白名单（runs.py 325d0b089a9d）排除路径分隔符，
    # 合法 id 既不会为空也不会以 / 结尾，本校验不伤合法请求；解码后含 / 的
    # id（%2F 编码斜杠，item 2ceb4df0981b）同防线显式 400
    if not run_id or "/" in run_id:
        s._error(400, "Invalid run id")
        return
    if is_watch:
        s._json(s._api_run_watch(run_id, q, watch=True))
    else:
        s._json(s._api_run(run_id, q))

def _get_run_prompt(s, p, q, m):
    """GET /api/runs/<run_id>/prompt（add-run-prompt-viewer 2.2）。

    注册在 ^/api/runs/(.+)$ 之前的更具体参数化路由（_dispatch_table 按注册
    顺序首中即派发）。空 id、尾斜杠变体与解码后含 / 的 id 显式 400，与
    _get_runs_watch 同款防线（run_id 白名单排除路径分隔符，合法 id 既不为空
    也不含 /）。
    """
    run_id = urllib.parse.unquote(m.group(1))
    # 与 _get_runs_watch 同款判定（code-review item 1504e374e314）：正则 (.+)
    # 可横吞路径分隔符（GET /api/runs/foo/bar/prompt 或 %2F 编码形态），仅查
    # 尾斜杠漏掉内部斜杠 id，会静默下传靠下游 200+error 字典兜底
    if not run_id or "/" in run_id:
        s._error(400, "Invalid run id")
        return
    s._json(s._api_run_prompt(run_id, q))


def _get_events(s, p, q, m):
    s._json(s._api_events(q))

def _get_alerts(s, p, q, m):
    s._json(s._api_alerts(q))

def _get_alerts_count(s, p, q, m):
    s._json(s._api_alerts_count(q))

def _get_chain(s, p, q, m):
    s._json(s._api_chain(q))

def _get_chain_count(s, p, q, m):
    s._json(s._api_chain_count(q))

def _get_admin_activities(s, p, q, m):
    s._json(s._api_admin_activities(q))

def _get_config(s, p, q, m):
    # _api_config_get 是自含响应 handler（code-review item 89d191770258）：未知
    # 项目自写 _error（404）、成功路径自写 _json——不得再包 _json 双重写响应
    # （keep-alive 下残留第二响应 200+null 污染下一请求，同 _get_prompts 注记）
    s._api_config_get(q)

def _get_hooks_audit(s, p, q, m):
    s._json(s._api_hooks_audit(q))

def _get_prompts(s, p, q, m):
    # _api_prompts_get 是自含响应 handler：读失败自写 _error（可读 500）——
    # 不得再包 _json 双重写响应（keep-alive 下残留第二响应 200+null 污染
    # 下一请求，同 _get_spec_doc 注记）
    s._api_prompts_get(q)

def _get_todo(s, p, q, m):
    s._api_todo_get(q)

def _get_verify_yaml(s, p, q, m):
    s._api_verify_yaml_get(q)

def _get_verify_yaml_template(s, p, q, m):
    s._api_verify_yaml_template()

def _get_spec_doc(s, p, q, m):
    # _api_spec_doc 是自含响应 handler：成功写 _json、错误分支自写 _error——
    # 不得再包 _json 双重写响应（keep-alive 下残留第二响应 200+null 污染
    # 下一请求，BUG-01 修复合入）
    s._api_spec_doc(q)

def _get_help_docs(s, p, q, m):
    s._json(s._api_help_docs())

def _get_help_doc(s, p, q, m):
    s._api_help_doc(q)

def _get_help_image(s, p, q, m):
    # _api_help_image 是自含响应 handler：成功分支自写图片字节、错误分支自写
    # _error——不得再包 _json 双重写响应（keep-alive 下残留第二响应 200+null
    # 污染下一请求，同 _get_spec_doc 注记）
    s._api_help_image(q)

# expand-help-docs-coverage-ux 3.4：帮助文档反馈落盘
def _post_help_feedback(s, p, q, m):
    s._api_help_feedback_post(q)

def _get_evolution_items(s, p, q, m):
    s._api_evolution_items(q)

def _get_evolution_analysis(s, p, q, m):
    s._api_evolution_analysis(q)

def _get_evolution_draft(s, p, q, m):
    s._api_evolution_draft(q)

def _get_evolution_accept_status(s, p, q, m):
    s._api_evolution_accept_status(q)

def _get_quality_ocr_status(s, p, q, m):
    s._json(s._api_quality_ocr_status_get(q))

def _get_code_review_items(s, p, q, m):
    s._api_code_review_items(q)

def _get_code_review_progress(s, p, q, m):
    s._api_code_review_progress(q)

def _get_code_review_fix_progress(s, p, q, m):
    s._api_code_review_fix_progress(q)

def _get_code_review_fix_run_result(s, p, q, m):
    s._api_code_review_fix_run_result(q)

def _get_code_review_run_result(s, p, q, m):
    s._api_code_review_run_result(q)

# ── regression（add-test-regression-tab）──────────────────────────

def _get_regression_result(s, p, q, m):
    s._api_regression_result(q)

def _get_regression_config(s, p, q, m):
    s._api_regression_config(q)

# 回归自动修复判定结果只读（add-regression-auto-fix，GET，无副作用）
def _get_regression_fix_result(s, p, q, m):
    s._api_regression_fix_result(q)

# ── architecture（add-project-architecture-tab）──────────────────

def _get_architecture_status(s, p, q, m):
    s._api_architecture_status(q)

# diagram 下发是自含响应 handler：ready 走 _send_file（自写 200），未生成
# 自写 _json(404)——不得再包 _json 双重写响应（keep-alive 下残留第二响应
# 200+null 污染下一请求，同 _get_config 注记）
def _get_architecture_diagram(s, p, q, m):
    s._api_architecture_diagram(q)

# ── knowledge（add-knowledge-atlas）──────────────────────────────

def _get_knowledge_index(s, p, q, m):
    s._api_knowledge_index(q)

def _get_knowledge_file(s, p, q, m):
    s._api_knowledge_file(q)

def _get_arbiter_status(s, p, q, m):
    s._api_arbiter_status_get(q)

# ── project-files（add-project-home-tab）─────────────────────────

def _get_project_files_list(s, p, q, m):
    s._api_project_files_list(q)

def _get_project_files_content(s, p, q, m):
    s._api_project_files_content(q)

def _get_project_files_download(s, p, q, m):
    s._api_project_files_download(q)

def _get_project_files_raw(s, p, q, m):
    s._api_project_files_raw(q)

# ── self-update（add-auto-update 3.1）────────────────────────────

def _get_update_status(s, p, q, m):
    s._api_update_status(q)

def _post_update_check(s, p, q, m):
    s._api_update_check_post(q)

def _post_update_apply(s, p, q, m):
    s._api_update_apply_post(q)

def _get_update_mirror(s, p, q, m):
    s._api_update_mirror_get(q)

def _post_update_mirror(s, p, q, m):
    s._api_update_mirror_post(q)

def _post_update_desktop_rebind(s, p, q, m):
    s._api_update_desktop_rebind_post(q)

def _post_update_dismiss(s, p, q, m):
    s._api_update_dismiss_post(q)

def _post_update_auto_check(s, p, q, m):
    s._api_update_auto_check_post(q)

def _post_update_proxy(s, p, q, m):
    s._api_update_proxy_post(q)

def _post_update_proxy_check(s, p, q, m):
    s._api_update_proxy_check_post(q)


# ── POST 路由适配函数 ─────────────────────────────────────────────────

def _post_config(s, p, q, m):
    s._api_config_post(q)

def _post_config_sync(s, p, q, m):
    s._api_config_sync_from_user(q)

# add-agent-model-quick-assign 2.2：快速分配（整体覆盖全部 Agent 角色模型分配）
def _post_config_quick_assign(s, p, q, m):
    s._api_config_quick_assign(q)

def _post_config_llm_health_check(s, p, q, m):
    s._api_config_llm_health_check_post(q)

def _post_quality_ocr_install(s, p, q, m):
    s._api_quality_ocr_install_post(q)

def _post_prompts(s, p, q, m):
    s._api_prompts_post(q)

def _post_todo(s, p, q, m):
    s._api_todo_post(q)

def _post_verify_yaml(s, p, q, m):
    s._api_verify_yaml_post(q)

def _post_verify_yaml_autodraft(s, p, q, m):
    s._api_verify_yaml_autodraft_post(q)

def _post_spec_error_clear(s, p, q, m):
    s._api_spec_error_clear(q)

def _post_spec_priority(s, p, q, m):
    s._api_spec_priority(q)

def _post_spec_delete(s, p, q, m):
    s._api_spec_delete(q)

def _post_spec_admin_invoke(s, p, q, m):
    s._api_spec_admin_invoke(q)

def _post_run_cancel(s, p, q, m):
    s._api_run_cancel(q)

def _post_spec_freeze(s, p, q, m):
    s._api_spec_freeze(q)

def _post_spec_unfreeze(s, p, q, m):
    s._api_spec_unfreeze(q)

def _post_spec_start_after(s, p, q, m):
    s._api_spec_start_after(q)

def _post_spec_activate(s, p, q, m):
    s._api_spec_activate(q)

def _post_spec_resume(s, p, q, m):
    s._api_spec_resume(q)

def _post_spec_freeze_config(s, p, q, m):
    s._api_spec_freeze_config(q)

def _post_spec_budget(s, p, q, m):
    s._api_spec_budget(q)

def _post_spec_archive(s, p, q, m):
    s._api_spec_archive(q)

def _post_spec_promote(s, p, q, m):
    s._api_spec_promote(q)

def _post_spec_task_reflow(s, p, q, m):
    s._api_spec_task_reflow(q)

def _post_spec_re_review(s, p, q, m):
    s._api_spec_re_review(q)

def _post_spec_approve_push(s, p, q, m):
    s._api_spec_approve_push(q)

def _post_alerts_clear(s, p, q, m):
    s._api_alerts_clear()

def _post_evolution_accept(s, p, q, m):
    s._api_evolution_accept()

def _post_evolution_reject(s, p, q, m):
    s._api_evolution_reject()

def _post_evolution_delete(s, p, q, m):
    s._api_evolution_delete()

def _post_evolution_clear_todo(s, p, q, m):
    s._api_evolution_clear_todo()

def _post_alert_handled(s, p, q, m):
    alert_id = urllib.parse.unquote(m.group(1))
    s._api_alert_handled(alert_id, q)

def _post_alert_revert_supersede(s, p, q, m):
    # add-provider-validation-alert-governance 4.3：superseded 失效标记撤销
    alert_id = urllib.parse.unquote(m.group(1))
    s._api_alert_revert_supersede(alert_id, q)

def _post_alert_resolve(s, p, q, m):
    s._api_alert_resolve(q)

def _post_run_watch(s, p, q, m):
    # 路由 pattern ^/api/runs/(.+)/watch$ 已消费 /watch 后缀，group(1) 即 run
    # id 本体——不得再剥（code-review item 9d6e8392b667：照搬 GET 适配器的
    # 二次剥离会把 run id 截断，SSE 增量订阅静默失效）；GET 适配器正则
    # ^/api/runs/(.+)$ 的 group(1) 含后缀，那里的剥离才是必要的
    rest = urllib.parse.unquote(m.group(1))
    # 与 GET 侧同款 400 防线（code-review item 6b99ff925fed）：空 id 与尾斜杠
    # 变体（group(1) 形如 'foo/'，含路径分隔符）原先静默下传靠下游 200+error
    # 字典兜底，run_id 白名单排除路径分隔符，本校验不伤合法请求
    if not rest or "/" in rest:
        s._error(400, "Invalid run id")
        return
    s._json(s._api_run_watch(rest, q, watch=True))

def _post_project_describe(s, p, q, m):
    s._api_project_describe(q)

def _post_proto_feedback(s, p, q, m):
    # add-proto-dashboard-serving：fenix-prototype 原型批注落盘适配
    # （POST /api/proto/<project>/<spec>/feedback，serve_prototype.py
    # 独立服务器退役后的替代通道）；unquote 后交 H10 处理
    s._api_proto_feedback(
        urllib.parse.unquote(m.group(1)),
        urllib.parse.unquote(m.group(2)),
        q,
    )

def _post_uidebug_feedback(s, p, q, m):
    # add-fenix-ui-debug：界面调试批注落盘适配（POST
    # /api/uidebug/<project>/<session>/feedback）；unquote 后交 H10 处理
    s._api_uidebug_feedback(
        urllib.parse.unquote(m.group(1)),
        urllib.parse.unquote(m.group(2)),
        q,
    )

def _get_uidebug_feedback(s, p, q, m):
    # add-fenix-ui-debug：批注列表适配（GET 同路径）；unquote 口径同 POST 侧
    s._api_uidebug_feedback_get(
        urllib.parse.unquote(m.group(1)),
        urllib.parse.unquote(m.group(2)),
    )

# ── playgroup（add-playgroup-integration 1.2）─────────────────────────

def _get_playgroup_summary(s, p, q, m):
    s._json(s._api_playgroup_summary())

def _get_playgroup_logs(s, p, q, m):
    # 端点名 unquote 后交 handler 白名单校验（charset + data 层防穿越双保险）
    s._api_playgroup_logs(urllib.parse.unquote(m.group(1)))

def _get_playgroup_viewer(s, p, q, m):
    # group(1)=端点名、group(2)=viewer 内路径后缀（含前导 /，可为 "/"）；
    # 查询串不经 m——handler 从 self.path 原文取（WS 握手与 noVNC 参数透传）
    s._api_playgroup_viewer(
        urllib.parse.unquote(m.group(1)),
        urllib.parse.unquote(m.group(2)),
    )

def _del_uidebug_feedback(s, p, q, m):
    # add-fenix-ui-debug：批注删除适配（DELETE 同路径，id 走查询参数）
    s._api_uidebug_feedback_delete(
        urllib.parse.unquote(m.group(1)),
        urllib.parse.unquote(m.group(2)),
        q,
    )

# ── integration-verify（add-integration-verify 3.1）───────────────────

def _get_iv_rounds(s, p, q, m):
    # spec 名 unquote 后交 handler 白名单校验（charset 初筛防路径穿越）
    s._api_iv_rounds(urllib.parse.unquote(m.group(1)), q)

def _post_iv_trigger(s, p, q, m):
    s._api_iv_trigger(urllib.parse.unquote(m.group(1)), q)

def _post_iv_stop(s, p, q, m):
    # group(1)=spec 名、group(2)=轮次号（\d+ 限定，非数字不达 handler）
    s._api_iv_stop(urllib.parse.unquote(m.group(1)), int(m.group(2)), q)

def _post_code_review_run(s, p, q, m):
    s._api_code_review_run(q)

def _post_code_review_fix_run(s, p, q, m):
    s._api_code_review_fix_run(q)

def _post_regression_run(s, p, q, m):
    s._api_regression_run(q)

# 定向子集回归触发信号（add-regression-issues-rerun，写文件信号 scope=issues，
# daemon 消费端按快照计算 nodeid 子集、fail-closed 回退全量）
def _post_regression_run_issues(s, p, q, m):
    s._api_regression_run_issues(q)

def _post_regression_autodraft(s, p, q, m):
    s._api_regression_autodraft_post(q)

# 回归自动修复触发信号（add-regression-auto-fix，写文件信号，daemon 消费）
def _post_regression_fix(s, p, q, m):
    s._api_regression_fix(q)

# architecture：受理触发生成（add-project-architecture-tab，后台线程，
# 不在 HTTP 线程内同步等待）
def _post_architecture_refresh(s, p, q, m):
    s._api_architecture_refresh(q)

def _post_code_review_generate_spec(s, p, q, m):
    s._api_code_review_generate_spec(q)

def _post_code_review_items_status(s, p, q, m):
    s._api_code_review_items_status(q)

# 4 个裸 endswith —— 排在 /api/project/describe 之后（保留顺序陷阱）

def _post_start(s, p, q, m):
    s._api_project_lifecycle("start", p, q)

def _post_stop(s, p, q, m):
    s._api_project_lifecycle("stop", p, q)

def _post_restart(s, p, q, m):
    s._api_project_lifecycle("restart", p, q)

def _post_install_hosting(s, p, q, m):
    s._api_project_lifecycle("install-hosting", p, q)


# ── DELETE 路由适配函数 ───────────────────────────────────────────────

def _del_run_watch(s, p, q, m):
    # 同 _post_run_watch（code-review item 9d6e8392b667）：group(1) 不含
    # /watch 后缀，二次剥离会把 run id 截断致注销错 id
    rest = urllib.parse.unquote(m.group(1))
    # 同 _post_run_watch（code-review item 6b99ff925fed）：空 id 与含 /
    # 变体显式 400，与 GET/POST 侧入参校验口径对齐
    if not rest or "/" in rest:
        s._error(400, "Invalid run id")
        return
    s._json(s._api_run_watch(rest, q, watch=False))

def _del_project(s, p, q, m):
    # m.group(1) 不消费（code-review item ddeae9121380）：_api_project_delete
    # 同 _api_project_lifecycle，自整条 path 经 _resolve_project_or_400 解析
    # 项目名（内部 unquote），传裸名反而失配——故保持整条 path 原样下传
    s._api_project_delete(p, q)


# GET 路由表条目：3 元组 (kind, pattern, handler)，或 4 元组第 4 位挂 ETag
# 签名函数（add-dashboard-paging-and-etag 1.2：GET 读端点注册表支持挂签名
# 函数）。_dispatch_table 按 len 容错解包，3 元组条目零改动仍有效。
_API_GET_ROUTES = [
    # 精确路由（原 _handle_api if/elif 顺序保持优先级）
    ("exact", "/api/projects",         _get_projects),
    ("exact", "/api/overview",         _get_overview, _sig_overview),
    # specs 是自含响应 handler（fix-specs-api-latency 3.1：get_with_signature
    # 同趟取数 + handler 内联协商，304 摘出表驱动通道）——3 元组条目，签名
    # 与 page/page_size 的拼装随 handler 本体（原 _sig_specs 迁入 spec_routes）
    ("exact", "/api/specs",            _get_specs),
    # 参数化前缀（regex）
    ("regex", r"^/api/specs/([^/]+)$", _get_spec_detail, _sig_spec_detail),
    # run 注入提示词读取（add-run-prompt-viewer 2.2）：更具体参数化路由
    # 必须注册在 ^/api/runs/(.+)$ 之前（_dispatch_table 按注册顺序首中即派发，
    # 兜底条目 (.+) 会吞掉 /prompt 后缀路径）
    ("regex", r"^/api/runs/(.+)/prompt$", _get_run_prompt),
    ("regex", r"^/api/runs/(.+)$",     _get_runs_watch),
    ("exact", "/api/events",           _get_events),
    ("exact", "/api/alerts",           _get_alerts, _sig_alerts),
    # 徽标轻量计数端点（fix-dashboard-page-load-performance D5）：解析主体与
    # _api_alerts 同源（alert_routes mixin 单点复用 _aggregatable_projects/
    # alerts_overview），响应 {"count": n} ≤1KB——1KB 体协商无收益，不挂
    # ETag 签名（3 元组条目，设计明示）。
    ("exact", "/api/alerts/count",     _get_alerts_count),
    # 处置链只读视图（add-escalation-chain-admin-arbiter 5.2，GET 无副作用；
    # 人观测频率页面，未挂 ETag 签名——3 元组条目，_dispatch_table 容错解包）
    ("exact", "/api/chain",            _get_chain),
    ("exact", "/api/chain/count",      _get_chain_count),
    ("exact", "/api/admin-activities", _get_admin_activities, _sig_admin_activities),
    # config 是自含响应 handler（_api_config_get 自写 _json/_error）——其 304
    # 短路与 200 的 ETag 头同样经适配层（_dispatch_table 短路在 handler 调用
    # 之前；_json 附带 _pending_etag），无需改动 handler 本体
    ("exact", "/api/config",           _get_config, _sig_config),
    ("exact", "/api/hooks/audit",      _get_hooks_audit),
    ("exact", "/api/prompts",          _get_prompts),
    ("exact", "/api/todo",             _get_todo),
    ("exact", "/api/verify-yaml",      _get_verify_yaml),
    ("exact", "/api/verify-yaml-template", _get_verify_yaml_template),
    ("exact", "/api/spec-doc",         _get_spec_doc),
    ("exact", "/api/help/docs",        _get_help_docs),
    ("exact", "/api/help/doc",         _get_help_doc),
    ("exact", "/api/help/image",       _get_help_image),
    ("exact", "/api/evolution/items",  _get_evolution_items),
    ("exact", "/api/evolution/analysis", _get_evolution_analysis),
    ("exact", "/api/evolution/draft",  _get_evolution_draft),
    # 异步接受任务状态轮询（2026-11-16 批量同意超时事故：accept 后台化后
    # 前端经本端点轮询真实终态，进程重启后无任务记录 404，前端回退同步刷新）
    ("exact", "/api/evolution/accept-status", _get_evolution_accept_status),
    # 质量页签：open-code-review 安装状态（GET，无副作用）
    ("exact", "/api/quality/ocr-status", _get_quality_ocr_status),
    # code-review（add-code-review-agent-and-quality-tab）：台账与进度（GET，无副作用）
    ("exact", "/api/code-review/items", _get_code_review_items),
    ("exact", "/api/code-review/progress", _get_code_review_progress),
    # code-review 自动修复进度（add-code-review-auto-fix，GET，无副作用）
    ("exact", "/api/code-review/fix-progress", _get_code_review_fix_progress),
    # 手动「立即自动修复」判定结果只读（add-code-fix-manual-trigger，GET，无副作用）
    ("exact", "/api/code-review/fix-run-result", _get_code_review_fix_run_result),
    # 手动触发审查的受理判定结果只读（add-code-review-trigger-ack，GET，无副作用）
    ("exact", "/api/code-review/run-result", _get_code_review_run_result),
    # regression（add-test-regression-tab）：最近一次回归快照（GET，无副作用）
    ("exact", "/api/regression/result", _get_regression_result),
    # regression：verify.yaml regression 段配置状态（GET，无副作用）
    ("exact", "/api/regression/config", _get_regression_config),
    # regression 自动修复判定结果只读（add-regression-auto-fix，GET，无副作用）
    ("exact", "/api/regression/fix-result", _get_regression_fix_result),
    # architecture（add-project-architecture-tab）：生成状态（GET，无副作用）
    ("exact", "/api/architecture/status", _get_architecture_status),
    # architecture：diagram.html 下发（自含响应 handler，未生成回 404 结构化错误）
    ("exact", "/api/architecture/diagram", _get_architecture_diagram),
    # knowledge（add-knowledge-atlas）：真相源只读端点（GET，无副作用；
    # graph 下发端点已随 graphify 功能取消下线）
    ("exact", "/api/knowledge/index", _get_knowledge_index),
    ("exact", "/api/knowledge/file",   _get_knowledge_file),
    # Arbiter 车道运行时状态（add-arbiter-lane 5.2：设置页 arbiter 面板
    # 状态区只读数据源——开关/预算/队列/台账摘要）
    ("exact", "/api/arbiter/status",   _get_arbiter_status),
    # project-files（add-project-home-tab）：项目文件浏览四通道（GET，无副
    # 作用；文件树含实时 git 属性，签名不廉价——3 元组条目不参与 304 协商，
    # 宁缺 304 不假 304；download/raw 自写响应不走 _json）
    ("exact", "/api/project-files/list", _get_project_files_list),
    ("exact", "/api/project-files/content", _get_project_files_content),
    ("exact", "/api/project-files/download", _get_project_files_download),
    ("exact", "/api/project-files/raw", _get_project_files_raw),
    # self-update（add-auto-update 3.1）：更新状态只读（GET，无副作用；状态
    # 文件低频变化且读侧需看 checked 布尔——3 元组不参与 304 协商）
    ("exact", "/api/update/status", _get_update_status),
    # 下载源读侧（2026-11-28 设置页自选）：当前值 + 预设清单（配置损坏回缺省）
    ("exact", "/api/update/mirror", _get_update_mirror),
    # add-fenix-ui-debug：界面调试批注列表（读侧惰性补 id，面板「已提交
    # 意见」与 agent 回收共用；无 ETag 签名——列表随批注增删改频繁变化）
    ("regex", r"^/api/uidebug/([^/]+)/([^/]+)/feedback$", _get_uidebug_feedback),
    # playgroup（add-playgroup-integration 1.2）：工位只读数据面（GET 无副作用；
    # viewer 反代含 WebSocket 隧道长连接——regex 条目 group(2)= 路径后缀，
    # 无 ETag 签名，探测面 TTL 缓存在 data 层）
    ("exact", "/api/playgroup/summary", _get_playgroup_summary),
    ("regex", r"^/api/playgroup/logs/([^/]+)$", _get_playgroup_logs),
    ("regex", r"^/api/playgroup/viewer/([^/]+)(/.*)$", _get_playgroup_viewer),
    # integration-verify（add-integration-verify 3.1）：轮次列表（只读台账；
    # spec 名白名单校验在 handler，探测标志随载荷下发，无 ETag 签名）
    ("regex", r"^/api/integration-verify/specs/([^/]+)/rounds$", _get_iv_rounds),
]

_API_POST_ROUTES = [
    # 精确路由（原顺序保持）
    ("exact", "/api/config",              _post_config),
    ("exact", "/api/config/sync-from-user", _post_config_sync),
    # 快速分配（add-agent-model-quick-assign 2.2）：同一份模板整体覆盖全部
    # Agent 角色的 agents.models，支持本作用域/多项目目标与 provider 自动补齐
    ("exact", "/api/config/quick-assign", _post_config_quick_assign),
    # LLM Provider 健康检测（add-provider-health-check）：daemon 代理探测
    # {baseurl}/v1/messages（纯只读、无副作用、不落盘密钥；探测失败恒 200 业务数据）
    ("exact", "/api/config/llm-health-check", _post_config_llm_health_check),
    # 质量页签：一键安装 open-code-review（POST，同步执行 npm install -g）
    ("exact", "/api/quality/ocr-install", _post_quality_ocr_install),
    ("exact", "/api/prompts",             _post_prompts),
    ("exact", "/api/todo",                _post_todo),
    ("exact", "/api/verify-yaml",         _post_verify_yaml),
    ("exact", "/api/verify-yaml-autodraft", _post_verify_yaml_autodraft),
    ("exact", "/api/spec-error-clear",    _post_spec_error_clear),
    ("exact", "/api/spec-priority",       _post_spec_priority),
    ("exact", "/api/spec-delete",         _post_spec_delete),
    ("exact", "/api/spec-admin-invoke",   _post_spec_admin_invoke),
    ("exact", "/api/run-cancel",          _post_run_cancel),
    ("exact", "/api/spec-freeze",         _post_spec_freeze),
    ("exact", "/api/spec-unfreeze",       _post_spec_unfreeze),
    ("exact", "/api/spec-start-after",    _post_spec_start_after),
    ("exact", "/api/spec-activate",        _post_spec_activate),
    ("exact", "/api/spec-resume",         _post_spec_resume),
    ("exact", "/api/spec-freeze-config",  _post_spec_freeze_config),
    ("exact", "/api/spec-budget",         _post_spec_budget),
    ("exact", "/api/spec-archive",        _post_spec_archive),
    ("exact", "/api/spec-promote",        _post_spec_promote),
    ("exact", "/api/spec-task-reflow",    _post_spec_task_reflow),
    ("exact", "/api/spec-re-review",      _post_spec_re_review),
    ("exact", "/api/spec-approve-push",   _post_spec_approve_push),
    ("exact", "/api/alerts/clear",        _post_alerts_clear),
    # expand-help-docs-coverage-ux 3.4：帮助文档反馈落盘（追加写 .fenix/help_feedback.jsonl）
    ("exact", "/api/help/feedback",       _post_help_feedback),
    # add-human-adjudication-choices 4.1：告警内嵌下拉「选完即闭环」裁决端点
    ("exact", "/api/alert-resolve",       _post_alert_resolve),
    ("exact", "/api/evolution/accept",    _post_evolution_accept),
    ("exact", "/api/evolution/reject",    _post_evolution_reject),
    ("exact", "/api/evolution/delete",    _post_evolution_delete),
    ("exact", "/api/evolution/clear-todo", _post_evolution_clear_todo),
    # 参数化 regex（/handled、/revert-supersede 和 /watch）
    ("regex", r"^/api/alerts/([^/]+)/handled$", _post_alert_handled),
    ("regex", r"^/api/alerts/([^/]+)/revert-supersede$", _post_alert_revert_supersede),
    ("regex", r"^/api/runs/(.+)/watch$",        _post_run_watch),
    # add-proto-dashboard-serving：fenix-prototype 原型批注落盘（regex 条目，
    # 无后缀冲突；非 /api/ 的 POST 在 H0 分派层即 405，不达此表）
    ("regex", r"^/api/proto/([^/]+)/([^/]+)/feedback$", _post_proto_feedback),
    # add-fenix-ui-debug：界面调试批注落盘（同上 regex 形态）
    ("regex", r"^/api/uidebug/([^/]+)/([^/]+)/feedback$", _post_uidebug_feedback),
    # /api/project/describe（精确，排在 endswith 之前）
    ("exact", "/api/project/describe",   _post_project_describe),
    # code-review（add-code-review-agent-and-quality-tab）：手动触发 / generate-spec / 状态流转
    ("exact", "/api/code-review/run", _post_code_review_run),
    # 手动「立即自动修复」信号（add-code-fix-manual-trigger，写文件信号，daemon 消费）
    ("exact", "/api/code-review/fix-run", _post_code_review_fix_run),
    ("exact", "/api/code-review/generate-spec", _post_code_review_generate_spec),
    ("exact", "/api/code-review/items/status", _post_code_review_items_status),
    # regression（add-test-regression-tab）：手动触发（写文件信号，daemon 消费）
    ("exact", "/api/regression/run", _post_regression_run),
    # regression 定向子集触发（add-regression-issues-rerun，写 scope=issues
    # 信号，daemon 消费端算子集、fail-closed 回退全量）
    ("exact", "/api/regression/run-issues", _post_regression_run_issues),
    # regression：AI 补写 regression 段（写 AdminStore 信号，巡检唤起 Administrator）
    ("exact", "/api/regression/autodraft", _post_regression_autodraft),
    # regression 自动修复触发信号（add-regression-auto-fix，写文件信号，daemon 消费）
    ("exact", "/api/regression/fix", _post_regression_fix),
    # architecture：受理触发生成（add-project-architecture-tab，后台线程，
    # 不在 HTTP 线程内同步等待）
    ("exact", "/api/architecture/refresh", _post_architecture_refresh),
    # self-update（add-auto-update 3.1）：同步检查 + 受理分离编排（409 冲突
    # 经 _coded_error 带 update-locked 机器码）
    ("exact", "/api/update/check", _post_update_check),
    ("exact", "/api/update/apply", _post_update_apply),
    # 下载源自选（2026-11-28 dashboard 设置页）：写用户级 config.yaml 的
    # update.mirror（非法值 400 + invalid-mirror 机器码）
    ("exact", "/api/update/mirror", _post_update_mirror),
    # desktop profile 显式挂接新版插件根（§12.4 手动半步一键化，design D6
    # 保持——编排不自动改写，仅用户点击触发）
    ("exact", "/api/update/desktop-rebind", _post_update_desktop_rebind),
    # 自动检查开关（2026-11-30 用户实测反馈）：写用户级 config.yaml 的
    # update.enabled（非布尔 400 + invalid-enabled 机器码）
    ("exact", "/api/update/auto-check", _post_update_auto_check),
    # 更新出口代理（add-update-proxy 4.2/4.3）：写用户级 config.yaml 的
    # update.proxy（非字符串/非法格式 400 + invalid-proxy 机器码；探测
    # 失败是业务结果恒 200）
    ("exact", "/api/update/proxy", _post_update_proxy),
    ("exact", "/api/update/proxy-check", _post_update_proxy_check),
    # 清理「更新完成」卡（m04956）：apply success 段落回 idle——清卡即
    # 持久；进行中/失败段拒清
    ("exact", "/api/update/dismiss", _post_update_dismiss),
    # integration-verify（add-integration-verify 3.1）：done 追加轮触发 /
    # 活跃轮终止（写文件信号 daemon 消费；regex 条目置于裸 endswith 之前）
    ("regex", r"^/api/integration-verify/specs/([^/]+)/trigger$", _post_iv_trigger),
    ("regex", r"^/api/integration-verify/specs/([^/]+)/rounds/(\d+)/stop$", _post_iv_stop),
    # 裸 endswith（4 个，MUST 排最后——保留顺序陷阱）
    # suffix handler 的 m 恒为 True（_route_match 对 suffix 返回布尔标识而非
    # Match 对象），不得消费
    ("suffix", "/start",        _post_start),
    ("suffix", "/stop",         _post_stop),
    ("suffix", "/restart",      _post_restart),
    ("suffix", "/install-hosting", _post_install_hosting),
]

_API_DELETE_ROUTES = [
    ("regex",  r"^/api/runs/(.+)/watch$", _del_run_watch),
    ("regex",  r"^/api/projects/([^/]+)$", _del_project),
    # add-fenix-ui-debug：按 id 删单条批注（DELETE /api/uidebug/<p>/<s>/feedback?id=）
    ("regex",  r"^/api/uidebug/([^/]+)/([^/]+)/feedback$", _del_uidebug_feedback),
]


def _route_match(kind, pattern, path):
    """路由匹配：exact/regex 返回 Match 对象，suffix 返回 True（简单匹配标识），无匹配返回 None。"""
    if kind == "exact":
        return _re.fullmatch(_re.escape(pattern), path)
    elif kind == "regex":
        return _re.fullmatch(pattern, path)
    elif kind == "suffix":
        if path.endswith(pattern):
            return True  # 简单匹配标识
    return None


def _json_body_has_unencodable_str(body) -> bool:
    """检测 JSON body 递归结构内是否含无法以 UTF-8 编码的字符串（lone surrogate）。

    手工构造的 ``\\ud800`` 形态转义可合法通过 json.loads 落成含代理对的
    Python str（isinstance(str) 校验不拦），后续任何 UTF-8 落盘（config/
    todo.md/verify.yaml/agents 提示词等写端点经 fs_utils.atomic_write_text
    文本模式 f.write）在编码阶段抛 UnicodeEncodeError（ValueError 族，非
    OSError），穿过各写端点的 except OSError 守卫落通用 500 兜底，响应
    不透明。单点在此拒绝（读端点同理：代理对无法回读无法回显），与
    verify.yaml 对抗性输入一律可读拒绝口径一致（code-review item
    b81524ab46d6）。显式栈迭代而非递归：不对对抗性深嵌套输入新增
    RecursionError 暴露面。
    """
    stack = [body]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


class H0BaseMixin:
    """H0 HTTP 底座（design D1 表 C H0）。"""

    # 文本类才值得 gzip（图片/字体本身已二进制压缩）；svg mimetypes 给
    # image/*，故按后缀白名单而非 ctype 判断
    _GZIP_EXT = {".js", ".css", ".html", ".htm", ".svg", ".json", ".md", ".txt", ".map"}
    _GZIP_MIN = 860  # 小于阈值的响应不值得压缩

    # 请求体读取 socket 超时（秒，code-review item c8eb14f69a14）：handler 与
    # DashboardHTTPServer 均未设 timeout 属性（ThreadingHTTPServer 缺省 None），
    # 既有注释「阻塞 worker 线程至 socket 超时」的天然上界（_handle 503 分支、
    # 413 分支、drain 超限分支）实际不存在——声明合法 Content-Length 却只发
    # 部分字节后停滞的客户端可无限期占住请求槽位。类级全局 timeout 会误伤
    # SSE 长连接与空闲 keep-alive，故只经 _read_body_bytes_with_timeout 对
    # body 读取窗口局部生效（先例同 sse_routes 的写超时处置）。
    _BODY_READ_TIMEOUT_SECONDS = 30.0

    # ── 服务端分页参数解析单源（add-dashboard-paging-and-etag 2.1/2.2）──

    @staticmethod
    def _parse_page_params(
        page_raw, size_raw, default_size: int, max_size: int, *, default_page=None
    ):
        """解析 page/page_size 查询参数，返回 (page | None, page_size)。

        - page **缺席** → default_page（缺省 None：全量兼容路径，响应不带
          任何分页字段，与改造前逐字段一致；归档路径传 1——响应恒分页）。
        - page 在场但非法（非整数/<1）→ 回退 1（分页响应形态保留）。
        - page_size 缺席 → default_size；非法（非整数/<1）→ 回退 default_size；
          超过 max_size → 截到 max_size。
        """
        default_size = min(default_size, max_size)
        page = default_page
        if page_raw is not None:
            try:
                page = int(str(page_raw).strip())
            except (TypeError, ValueError):
                page = 1
            if page < 1:
                page = 1
        size = default_size
        if size_raw is not None:
            try:
                size = int(str(size_raw).strip())
            except (TypeError, ValueError):
                size = default_size
            else:
                if size < 1:
                    size = default_size
                elif size > max_size:
                    size = max_size
        return page, size

    def _coded_error(self, status: int, msg: str, code: str) -> None:
        """带稳定机器可读 ``code`` 的错误响应（H4/H11/H12 三路由 mixin 共享
        单源，code-review item 7e3d5adae969 上提）。

        前端控制流按业务错误码分支，不依赖中文消息子串（先例：item
        813aa61cb08f / fbdb437a22a0 / 934af264345f），错误码经
        ApiError.code 承载。
        """
        self._json({"error": msg, "code": code}, status)

    def _mark_response_started(self):
        """标记本请求已开始写响应（供 _handle 的 500 兜底判断是否可再写）。

        code-review item 9de3d3095e85：`_handle_inner` 的裸 `except Exception`
        会对**响应已开始**的 socket 再写第二个响应（如 body 写中途 BrokenPipe/
        OSError），在 keep-alive 连接上发出第二条状态行/体，污染下一次交换。
        `_json`/`_error`/`_send_file` 响应前调用本方法登记。
        """
        self._response_started = True

    # ── H1 表驱动路由分派（design D1 表 C H1，task 4.5）────────────────

    def _dispatch_table(self, table, path, query):
        """按表遍历匹配并委派（按注册顺序，精确优先）。

        条目容错解包 3/4 元组（第 4 位为 ETag 签名函数，见 _API_GET_ROUTES
        注记）。签名函数在场时先做条件请求协商（add-dashboard-paging-and-etag
        1.2）：If-None-Match 命中 → 在 route handler 调用**之前**写 304 短路
        （兼容 _api_config_get 等自含响应 handler——等返回值再拦截对它们无效）；
        未命中 → 200 全量路径，ETag 经 _pending_etag 由 _json 附带（仅 200
        成功响应携带，错误响应不挂）；_json 发头前按签名上下文复核一次，
        两趟读取间隙内数据已变化的丢弃 ETag（宁缺 304 不假 304，
        code-review item dba2f23f1f9d）。
        """
        for entry in table:
            m = _route_match(entry[0], entry[1], path)
            if m is None:
                continue
            handler = entry[2]
            sig_fn = entry[3] if len(entry) > 3 else None
            etag = self._route_etag(sig_fn, query, m) if sig_fn is not None else None
            if etag is not None and _if_none_match_hit(
                self.headers.get("If-None-Match", ""), etag
            ):
                self._write_304(etag)
                return
            # keep-alive 下 handler 实例跨请求复用：_pending_etag 必须 finally
            # 清零，防泄漏到同连接下一请求
            self._pending_etag = etag
            # 签名上下文留给 _json 发头前复核（code-review item dba2f23f1f9d）：
            # 上方签名计算与 handler 取数生成响应体是两趟读取，间隙内数据变化
            # 会让旧签名错标新体（客户端缓存后数据回摆即复放假 304）
            self._pending_etag_ctx = (sig_fn, query, m) if etag is not None else None
            try:
                handler(self, path, query, m)
            finally:
                self._pending_etag = None
                self._pending_etag_ctx = None
            return
        self._error(404, "Not Found")

    def _route_etag(self, sig_fn, query, m) -> str | None:
        """计算路由 ETag；签名函数缺失/抛错/返回空 → None（降级无条件 200 路径）。

        签名失败按「宁缺 304 不假 304」降级：返回 None 则不协商、不挂 ETag 头，
        行为与改造前完全一致。异常经 logger.exception 服务端留痕。
        """
        try:
            etag = sig_fn(self, query, m)
        except Exception:  # noqa: BLE001
            logger.exception("ETag 签名计算失败，本请求降级为无条件 200 路径")
            return None
        if not etag:
            return None
        return f'"{etag}"'

    def _write_304(self, etag: str) -> None:
        """写 304 空体响应（与 _json 同一写出纪律，keep-alive 不污染）。

        304 本身无体且按 RFC 7230 §3.3.3 由头结束界定分帧（不写 wfile，与
        _json 的 HEAD 分支同口径），不发 Content-Length：规范要求其值必须
        等于对应 200 将发送的体长，恒写 0 属协议语义偏差
        （code-review item 06228e8ac652）。Cache-Control 与 _json 一致
        （no-cache：ETag 协商是唯一复用通道，不引入启发式缓存）。
        Vary 与 200 路径对齐：RFC 7232 §4.1 要求 304 复制对应 200 本应
        携带的 Vary（_json 经 _maybe_gzip 无条件发送，code-review item
        52fce875f77e）。
        """
        self._mark_response_started()
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Vary", "Accept-Encoding")
        _bundle_rev = self._bundle_rev()
        if _bundle_rev is not None:
            self.send_header("X-Bundle-Rev", _bundle_rev)
        # 同 _error：close_connection 在场（客户端带 Connection: close 请求
        # 头、SSE 终结后连接的策略性关闭等）时本 304 也随连接关闭，须声明
        # Connection: close，否则客户端会复用已被服务器关闭的连接重放
        # If-None-Match。
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()

    def _handle_api(self, path: str, query: dict):
        self._dispatch_table(_API_GET_ROUTES, path, query)

    def _handle_api_post(self, path: str, query: dict):
        self._dispatch_table(_API_POST_ROUTES, path, query)

    def _handle_api_delete(self, path: str, query: dict):
        self._dispatch_table(_API_DELETE_ROUTES, path, query)

    # ── H0 HTTP 底座（原 H0 方法，method body zero-move）─────────────────

    def do_GET(self):
        self._handle(method="GET")

    def do_HEAD(self):
        self._handle(method="HEAD")

    def do_POST(self):
        self._handle(method="POST")

    def do_DELETE(self):
        self._handle(method="DELETE")

    def log_message(self, fmt, *args):
        # 静默访问日志，避免污染运行终端
        pass

    def _handle(self, method: str = "GET"):
        # Transfer-Encoding: chunked 请求体：此前一刀切 411 拒绝（本模块读体
        # 与排空只认 Content-Length），但客户端链路上的中间代理会把带体 POST
        # 改写成 chunked 分块（2026-11-28 客户端实测：设置页保存下载源恒
        # 「保存失败：Length Required」）——改为对 POST 解码分块体后照常
        # 派发；解码即整体消费，残留不可能失步，但仍置 close_connection=True
        # （分块连接不复用，比照 413 处置口径）。其余方法/非 chunked 的
        # Transfer-Encoding 值维持 411 拒绝。
        # 派发前置段（chunked 解码 / 411 拒绝 / 503 快速拒绝）与 _handle_inner
        # 同口径包断连守卫（code-review item 8f4bf59b3d9e）：这些路径的错误写出
        # （_read_chunked_request_body 的 except 处理器内 _error(408) 写出再抛、
        # 411/503 直接写出）发生在 _handle_inner 的兜底 try 之前，except 处理器
        # 内新抛的异常不会被同一 try 再捕获——客户端断连时 BrokenPipeError 会
        # 穿出 _handle 落到 socketserver.handle_error 打印完整 traceback。
        # _try_acquire_request_slot 为纯内存记账无 socket IO，纳入守卫无副作用。
        try:
            _te = self.headers.get("Transfer-Encoding")
            if _te:
                if method == "POST" and _te.strip().lower() == "chunked":
                    body = self._read_chunked_request_body()
                    if body is None:
                        return
                    self._chunked_body = body
                else:
                    self.close_connection = True
                    self._error(411, "Length Required")
                    return
            # 线程上限（dashboard-connection-limit D6）
            # [fenix-ignore:b5f8357989ed] 本分支仅在 acquire 返回 False 时进入（http_server._try_acquire 上限判定先于计数自增，失败不增计数）：全程未持槽位，503/断连 return 均无泄露，补 release 反致未 acquire 先 release 的重复释放（旁路上限）
            if not self.server._try_acquire_request_slot():
                # 快速拒绝路径同样处于「新请求」边界，先复位每请求状态再判断排空
                # （code-review item c0cf0404d004）：_request_body_consumed 的常规
                # 复位在 _handle_inner 开头，而本分支在其之前执行——keep-alive 第二
                # 个请求时计数器仍持上一请求的已消费字节数，若该值 ≥ 本请求
                # Content-Length，_drain_remaining_request_body 算得 remaining≤0
                # 跳过读取，重新引入正文失步（残留字节被当下一请求解析）。
                self._request_body_consumed = 0
                # 超大声明 Content-Length 比照 413 处置（code-review item
                # 4f09f474f524，同 _read_json_body 413 分支的无界 read 防御）：
                # 本分支 _request_body_consumed 恒为 0，remaining＝整个声明长度，
                # 对攻击者声明的超大 Content-Length（实际不发数据）盲排会阻塞
                # worker 线程至 socket 超时。超限时置 close_connection=True 跳过
                # 排空（drain 对该标记 no-op），连接关闭后残留作废；仅对合理
                # 大小的残留排空。
                try:
                    _declared = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    _declared = 0
                    # Content-Length 不可解析时 _drain_remaining_request_body 里同一处
                    # int() 同样失败得 remaining=0 而跳过排空，客户端已发出的 body 字节
                    # 会残留 keep-alive 连接被下一请求当请求行（BUG-01 同类失步）。
                    # 比照 _read_json_body（code-review item 8beb499acc56）置
                    # close_connection=True，让残留字节随连接关闭作废。
                    self.close_connection = True
                from core.dashboard import server as _server_mod

                if _declared > getattr(_server_mod, "MAX_POST_BODY", 256 * 1024):
                    self.close_connection = True
                # 快速拒绝前 MUST 排空请求体（code-review item 265e22d75797）：HTTP/1.1
                # keep-alive 下未读的 body 字节会被当作下一请求的请求行解析——正是
                # POST/DELETE 分支下方小心规避的 BUG-01 失步类。
                self._drain_remaining_request_body()
                self._error(503, "server busy")
                return
        except (BrokenPipeError, ConnectionError, OSError) as exc:
            # 断连客户端属预期常态，按「BrokenPipeError 静默」纪律只留 debug
            # 级一条（无 traceback），与 _handle_inner 兜底口径对齐；此时槽位
            # 尚未获取（503 拒绝分支本身即 acquire 失败路径），无泄露之虞。
            logger.debug(
                "pre-dispatch error write aborted (client gone): %s",
                type(exc).__name__,
            )
            return
        try:
            self._handle_inner(method)
        finally:
            self.server._release_request_slot()

    def _write_host_allowed(self) -> bool:
        """变更类请求 Host 允许列表校验（code-review item c88388db6ddc）。

        职责边界：仅防浏览器侧 DNS rebinding，**不构成鉴权**（Host 头可被
        非浏览器客户端任意伪造），凭据闸见 _write_token_allowed。

        放行规则见 WRITE_METHOD_HOST_ALLOWLIST 常量注释：Host 头缺失放行、
        允许列表主机名（大小写不敏感、含端口变体）放行、IP 字面量放行，
        其余拒绝。判定只读请求头，无副作用。
        """
        host = self.headers.get("Host")
        if not host:
            # HTTP/1.0 客户端无 Host；浏览器必带 Host，缺失形态不构成
            # rebinding 面，放行。
            return True
        raw = host.strip().lower()
        # 候选集：原值 + 剥端口值（IPv6 括号形态单独剥；裸 host:port 按
        # 最后一个冒号剥，裸 IPv6 多冒号整体原样进候选，由 IP 字面量规则兜住）
        candidates = {raw}
        if raw.startswith("["):
            candidates.add(raw[1:].split("]", 1)[0])
        elif ":" in raw:
            candidates.add(raw.rsplit(":", 1)[0])
        if any(c in WRITE_METHOD_HOST_ALLOWLIST for c in candidates):
            return True
        for c in candidates:
            try:
                ipaddress.ip_address(c)
                # IP 字面量（回环/局域网直访）：rebinding 攻击不可能产生
                # IP 字面量 Host，放行不削弱防御。
                return True
            except ValueError:
                continue
        return False

    def _dashboard_access_token(self) -> str:
        """访问 token 单源（code-review item 55190bdd8fb6）。

        每次调用时读环境变量（不缓存到实例/类属性）：部署方改环境变量
        即时生效，测试可 monkeypatch。未配置/空白均视为未配置。
        """
        return os.environ.get(DASHBOARD_TOKEN_ENV_VAR, "").strip()

    def _write_token_allowed(self) -> bool:
        """变更类请求 token 凭据校验（code-review item 55190bdd8fb6）。

        - token 未配置：本闸 no-op 放行，行为与未引入本机制前完全一致
          （公网原型评审与仪表盘正常使用不受影响）；首个变更类请求留
          一行一次性 WARNING——此时写端点仅剩 Host 允许列表（仅防 DNS
          rebinding）防护，公网隧道生产部署应在 frp 隧道层配 Basic Auth。
        - token 已配置：要求 X-Fenix-Token 头（或 ?token= 查询参数）与
          配置值匹配，不匹配返回 False（调用方 403）。Host 允许列表是
          rebinding 防御，不是鉴权——凭据校验收敛在本单点。
        """
        global _TOKEN_GATE_WARNED
        token = self._dashboard_access_token()
        if not token:
            if not _TOKEN_GATE_WARNED:
                _TOKEN_GATE_WARNED = True
                logger.warning(
                    "FENIX_DASHBOARD_TOKEN 未配置：写类端点仅剩 Host 允许"
                    "列表防护（仅防 DNS rebinding，不构成鉴权）；公网隧道"
                    "生产部署应在 frp 隧道层配 Basic Auth"
                )
            return True
        supplied = (self.headers.get(_WRITE_TOKEN_HEADER) or "").strip()
        if not supplied:
            supplied = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query
            ).get("token", [""])[0].strip()
        # 恒定时间比较（凭据比较惯例）；双方均已 strip，空值与配置值必不匹配
        return hmac.compare_digest(
            supplied.encode("utf-8"), token.encode("utf-8")
        )

    def _handle_inner(self, method: str = "GET"):
        # 每请求复位 body 消费计数（BUG-01 排空判定基准；keep-alive 下同连接多请求）
        self._request_body_consumed = 0
        # 每请求复位响应已开始标记（code-review item 970c8c0c63b5）：handler
        # 实例在 keep-alive 下跨请求复用，_response_started 若不复位，首个
        # 请求置 True 后后续每个请求的 500 兜底都看到过时 True 而静默跳过
        # ——在写任何字节前失败的请求收不到任何响应。
        self._response_started = False
        # 变更类请求 Host 允许列表闸（code-review item c88388db6ddc）：写类
        # 端点校验收敛在派发入口单点，不在各端点逐点校验（与
        # regression_routes 既有 threat model 注记同口径）。职责仅防浏览器
        # 侧 DNS rebinding，不构成鉴权（Host 可伪造）——凭据闸是其下方的
        # token 校验。仅在闸失败时排空残留 body（与下方 405 分支同口径防
        # keep-alive 失步）后 403，读类请求零影响。
        if method not in ("GET", "HEAD", "OPTIONS") and not self._write_host_allowed():
            logger.warning(
                "dashboard 写类请求 Host 不在允许列表，已拒绝: Host=%s",
                (self.headers.get("Host") or "")[:120],
            )
            self._drain_remaining_request_body()
            self._error(403, "Forbidden")
            return
        # 变更类请求 token 凭据闸（code-review item 55190bdd8fb6）：Host 允
        # 许列表对非浏览器客户端可伪造，不能当鉴权用——token 配置态要求
        # X-Fenix-Token 头（或 ?token= 参数）匹配；未配置态本闸 no-op，
        # 行为与引入前一致。同样仅在闸失败时排空残留 body 后 403。
        if method not in ("GET", "HEAD", "OPTIONS") and not self._write_token_allowed():
            logger.warning(
                "dashboard 写类请求 token 校验失败，已拒绝: path=%s",
                urllib.parse.urlparse(self.path).path[:120],
            )
            self._drain_remaining_request_body()
            self._error(403, "Forbidden")
            return
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path.startswith("/api/"):
                if path == "/api/stream":
                    if method == "GET":
                        try:
                            self._handle_sse()
                        finally:
                            # SSE 流终结后连接刻意复用（sse_routes 不置
                            # close_connection），GET 携带 body（curl -X GET -d、
                            # 部分代理）时残留字节会被下一请求当请求行解析
                            # （BUG-01 同类缺口），与其余派发分支同口径排空；
                            # 常规无 body 请求为 no-op 零开销
                            self._drain_remaining_request_body()
                        return
                    # 排空 body 后再回 405（code-review item 265e22d75797）
                    self._drain_remaining_request_body()
                    self._error(405, "Method Not Allowed")
                    return
                if method not in ("GET", "HEAD", "POST", "DELETE"):
                    # 排空 body 后再回 405（code-review item aace0e7e91b6）：
                    # 非 GET/HEAD/POST/DELETE 方法不落入 GET 表分派，与静态
                    # 资源分支的 405 口径对齐。防御性保留：现行调用图只有
                    # do_GET/do_HEAD/do_POST/do_DELETE 四入口，本分支恒不可
                    # 达，仅当未来新增 do_<method> 入口转发到 _handle 时才
                    # 会触发（code-review item fa099831a4e0）。
                    self._drain_remaining_request_body()
                    self._error(405, "Method Not Allowed")
                    return
                if method == "POST":
                    try:
                        self._handle_api_post(path, query)
                    finally:
                        # handler 错误路径提前返回未消费 body 时排空残留字节，
                        # 防 keep-alive 复用下残留体被下一请求当请求行（BUG-01）
                        self._drain_remaining_request_body()
                elif method == "DELETE":
                    try:
                        self._handle_api_delete(path, query)
                    finally:
                        self._drain_remaining_request_body()
                else:
                    try:
                        self._handle_api(path, query)
                    finally:
                        # GET/HEAD 携带 body（curl -X GET -d、部分 GraphQL/代理
                        # 客户端）时同样排空残留字节，防 keep-alive 复用下残留体
                        # 被下一请求当请求行（BUG-01 同类缺口）
                        self._drain_remaining_request_body()
                return

            if method != "GET" and method != "HEAD":
                # 排空 body 后再回 405（code-review item 265e22d75797）
                self._drain_remaining_request_body()
                self._error(405, "Method Not Allowed")
                return

            try:
                if path == "/" or path == "/index.html":
                    self._serve_static("dist/index.html")
                elif path.startswith("/screenshots/"):
                    self._serve_screenshot(path)
                elif path.startswith("/proto/"):
                    # add-proto-dashboard-serving：fenix-prototype 原型静态
                    # 伺服（须先于 SPA fallback——无扩展名原型路径不得被
                    # 前端路由接管）
                    self._serve_prototype(path)
                elif path.startswith("/files/"):
                    # add-project-files-serving：已注册工作区根直射
                    # （fenix-ppt 等「工作区即产物」场景；同须先于 SPA
                    # fallback）
                    self._serve_project_file(path)
                elif path.startswith("/uidebug"):
                    # add-fenix-ui-debug：任意 URL 界面调试批注（wrapper 页 /
                    # 反向代理 / 批注器资产；同须先于 SPA fallback）
                    self._serve_uidebug(path)
                else:
                    stripped = path.lstrip("/")
                    last_seg = stripped.rsplit("/", 1)[-1]
                    # SPA history fallback（2026-10-28，指挥中心 ?project/window
                    # 深链直达）：无扩展名的非 api GET 路径一律回 index.html，
                    # 交前端路由接管；带扩展名（静态资源形态）与 api/ 前缀
                    # （未知 API 保持 JSON 404 契约）不回退，资源缺失照旧 404。
                    if stripped == "api" or stripped.startswith("api/") or "." in last_seg:
                        self._serve_static(stripped)
                    else:
                        self._serve_static("dist/index.html")
            finally:
                # GET/HEAD 静态派发同样在响应后排空残留 body（BUG-01 同类缺口，
                # 常规 GET 无 body 时为 no-op 零开销）
                self._drain_remaining_request_body()
        except BrokenPipeError:
            pass
        except Exception:  # noqa: BLE001
            # 不外泄裸异常文本（code-review item 1a2a0bd78662）：`{e}` 会把
            # 内部路径/存储细节透给 HTTP 客户端，与 code_review_routes 既有
            # 泛化文案策略同款——对外固定文案，详情经 logger.exception
            # （含 traceback）留服务端日志。
            logger.exception("Internal Server Error")
            # 仅在响应尚未开始时才补写 500（code-review item 9de3d3095e85）：
            # handler 已开始写响应（body 中途 BrokenPipe/OSError）时再写第二个
            # 响应会在 keep-alive 连接上发出第二条状态行/体、污染下一次交换。
            if not getattr(self, "_response_started", False):
                try:
                    self._error(500, "Internal Server Error")
                except Exception:
                    pass

    def _read_body_bytes_with_timeout(self, size: int, reader=None) -> bytes:
        """rfile.read 的局部读超时包装（code-review item c8eb14f69a14）。

        reader 缺省为 rfile.read；chunked 解码路径（code-review item
        7a5d9660665f）传入 rfile.readline，逐行读取复用同一超时纪律。

        settimeout 只约束单次 recv 等待（与 llm_health 同一口径）：覆盖本条目
        场景「发送部分字节后停滞」（停滞中的 recv 到点抛 socket.timeout），
        不承诺字节滴漏场景的全阶段墙上时限。读取前对 connection 局部设超时、
        读完/异常恢复原值；连接已带更紧超时（如 SSE 流终结后复用的连接，
        见 sse_routes 注记）时尊重原值不放大；原值为 0（非阻塞模式，
        code-review item f4683d58df07）同样改写为局部超时——否则读停滞既无
        超时约束，BlockingIOError 也不在下方捕获口径内。超时即置 close_connection=True
        ——停滞半截的 body 残留不可信，随连接关闭作废（与 413/超限分支同
        口径），再上抛由调用方处置（_read_json_body 回 408、drain 静默放弃）。
        """
        conn = self.connection
        original_timeout = None
        try:
            original_timeout = conn.gettimeout()
            if (
                original_timeout is None
                or original_timeout == 0
                or original_timeout > self._BODY_READ_TIMEOUT_SECONDS
            ):
                conn.settimeout(self._BODY_READ_TIMEOUT_SECONDS)
            return (reader or self.rfile.read)(size)
        except (socket.timeout, TimeoutError, BlockingIOError):
            # BlockingIOError（非阻塞残留场景的防御，f4683d58df07）：与超时
            # 分支同口径置 close_connection=True，半截残留随连接关闭作废。
            self.close_connection = True
            raise
        finally:
            try:
                conn.settimeout(original_timeout)
            except OSError:
                pass

    def _read_chunked_request_body(self) -> bytes | None:
        """解码 Transfer-Encoding: chunked 请求体（RFC 7230 §4.1）。

        成功返回完整解码字节串；任何失败路径已自行写错误响应（400/408/413）
        并返回 None。全程置 close_connection=True：分块请求一律不复用连接，
        解码残留（含 trailer 段解析偏差）随连接关闭作废，杜绝 BUG-01 同类
        keep-alive 失步。大小上限与 _read_json_body 的 Content-Length 路径
        同源（MAX_POST_BODY）。全部读取（chunk-size 行/块数据/块终止符/
        trailer 行）经 _read_body_bytes_with_timeout 的 30 秒局部读超时
        （code-review item 7a5d9660665f）：客户端发出合法 chunk-size 行后
        停滞不再无限期占用 worker 线程，超时上抛由下方既有 408 分支统一
        处置，与 Content-Length 路径（c8eb14f69a14）同口径。
        """
        from core.dashboard import server as _server_mod
        max_body = getattr(_server_mod, "MAX_POST_BODY", 256 * 1024)
        # trailer 段字节上界：逐次读超时管不住「快速滴漏、永不出现空行」的
        # trailer 行（每行都在 30 秒窗口内到达），无上界 while True 仍可让
        # worker 线程滞留；超界按报文分帧畸形走既有 ValueError→400 分支。
        max_trailer_bytes = 8192
        self.close_connection = True
        chunks: list[bytes] = []
        total = 0

        def _timed_readline(limit: int) -> bytes:
            return self._read_body_bytes_with_timeout(limit, self.rfile.readline)

        try:
            while True:
                size_line = _timed_readline(1024)
                if not size_line:
                    raise ConnectionError("truncated chunk-size line")
                size_str = size_line.strip().split(b";", 1)[0]
                size = int(size_str, 16)
                if size < 0:
                    raise ValueError("negative chunk size")
                if size == 0:
                    # 最后一块：读到 trailer 段结束（空行）为止（带上界）
                    trailer_total = 0
                    while True:
                        trailer = _timed_readline(1024)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                        trailer_total += len(trailer)
                        if trailer_total > max_trailer_bytes:
                            raise ValueError("oversized trailer section")
                    break
                total += size
                if total > max_body:
                    self._error(413, "Request body too large")
                    return None
                data = self._read_body_bytes_with_timeout(size)
                if data is None or len(data) < size:
                    raise ConnectionError("truncated chunk data")
                chunks.append(data)
                # 每块数据后的 CRLF
                if _timed_readline(1024) not in (b"\r\n", b"\n"):
                    raise ValueError("missing chunk terminator")
            return b"".join(chunks)
        except ValueError:
            # 非法 hex 块大小 / 缺块终止符——报文分帧已不可解析
            self._error(400, "Invalid chunked encoding")
            return None
        except (ConnectionError, socket.timeout, TimeoutError, BlockingIOError):
            # 客户端半途断流/停滞——连接已置不可复用，残留随关闭作废
            self._error(408, "Request body timeout")
            return None

    def _read_json_body(self) -> dict | None:
        """读取并解析 JSON 请求体，做大小限制。

        失败路径（Content-Length 不可解析/空体/超限/非法 JSON/非对象体/
        含 UTF-8 无法编码的 lone surrogate 字符/超深嵌套触发 RecursionError）
        已自行写错误响应（400/413）并返回 None，调用方必须判空后终止。
        """
        # chunked 分块体：_handle 入口已整体解码为 _chunked_body（含 413/400
        # 上限与分帧校验），此处直接消费同一套 JSON 校验口径。
        chunked_body = getattr(self, "_chunked_body", None)
        if chunked_body is not None:
            self._chunked_body = None
            self._request_body_consumed = len(chunked_body)
            if not chunked_body:
                self._error(400, "Empty request body")
                return None
            try:
                body = json.loads(chunked_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                self._error(400, "Invalid JSON body")
                return None
            if not isinstance(body, dict):
                self._error(400, "Request body must be a JSON object")
                return None
            if _json_body_has_unencodable_str(body):
                self._error(400, "Request body contains unencodable characters")
                return None
            return body
        from core.dashboard import server as _server_mod
        max_body = getattr(_server_mod, "MAX_POST_BODY", 256 * 1024)
        try:
            content_length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            # 报文分帧已不可解析，且 _drain_remaining_request_body 里同一处
            # int() 再次失败得 content_length=0 → remaining=0 跳过排空，客户端
            # 若实际发了体字节会在 keep-alive 复用时被当下一个请求的请求行
            # （BUG-01 同类失步）。比照 413 分支置 close_connection=True，让
            # 残留字节随连接关闭作废（code-review item 8beb499acc56）。
            self.close_connection = True
            self._error(400, "Invalid Content-Length")
            return None
        if content_length < 0:
            # 负值 Content-Length（畸形请求，code-review item 55fe2a400f24）：
            # _drain_remaining_request_body 算得 remaining 为负必然跳过排空，
            # 客户端已发出的 body 字节会残留 keep-alive 连接、被下一请求当
            # 请求行解析（BUG-01 同类失步）。比照上方 ValueError 与 413 分支
            # 置 close_connection=True，残留字节随连接关闭作废。
            self.close_connection = True
            self._error(400, "Invalid Content-Length")
            return None
        if content_length == 0:
            self._error(400, "Empty request body")
            return None
        if content_length > max_body:
            # 413 不排空（code-review item 9cbdd2e25696）：残留交 finally 排空
            # 时会对攻击者声明的超大 Content-Length（实际无数据发送）执行无界
            # rfile.read(remaining)，阻塞 worker 线程达 socket 超时、占用请求
            # 槽/连接预算。改为标记连接不可复用（close_connection），排空跳过、
            # 响应后关闭连接让客户端重连，body 残留随之作废。
            self.close_connection = True
            self._error(413, "Request body too large")
            return None
        try:
            raw = self._read_body_bytes_with_timeout(content_length)
            # BUG-01：标记本请求已消费的 body 字节（POST/DELETE 派发后
            # _drain_remaining_request_body 据此计算残留）
            self._request_body_consumed = content_length
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                self._error(400, "Request body must be a JSON object")
                return None
            # lone surrogate 单点拒绝（code-review item b81524ab46d6）：
            # \udXXX 形态转义合法通过 json.loads 与 isinstance(str) 校验，
            # 却在后续 UTF-8 落盘（todo.md/verify.yaml/prompts/config 写端点）
            # 编码阶段抛 UnicodeEncodeError（非 OSError）穿写守卫落通用 500
            # ——此处统一转可读 400，与同文件 verify.yaml 对抗性输入可读
            # 拒绝口径一致。
            if _json_body_has_unencodable_str(body):
                self._error(400, "Request body contains unencodable characters")
                return None
            return body
        except (socket.timeout, TimeoutError, BlockingIOError):
            # 请求体读取停滞超时（code-review item c8eb14f69a14）：不再无限期
            # 占住 worker 线程与请求槽位。连接已被 _read_body_bytes_with_timeout
            # 置 close_connection=True，半截残留随连接关闭作废（不排空）。
            # BlockingIOError 并入同口径（code-review item a5d3544df631）：
            # 助手对非阻塞连接（原 timeout==0，f4683d58df07 形态）读体停滞
            # 亦以该异常上抛，捕获元组须与其上抛口径对齐，否则异常穿出本
            # 方法落 _handle_inner 兜底成 500 + 误导日志，违背 408 契约。
            self._error(408, "Request body timeout")
            return None
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            # 超深嵌套 JSON（code-review item 9e966bf709fb）：json.loads 对
            # 对抗性超嵌套体（256KB 内 "["*100000 即可）会先于语法判定抛
            # RecursionError，不在捕获口径内则穿 _handle_inner 兜底成 500 +
            # 服务端 exception 噪音，客户端拿不到可读 400。并入既有 JSON
            # 解析失败的 400 拒绝路径，与 _json_body_has_unencodable_str
            # 显式栈迭代规避 RecursionError 暴露面的对抗性输入威胁模型及
            # 「对抗性输入一律可读拒绝」口径对齐。
            self._error(400, "Invalid JSON body")
            return None

    def _drain_remaining_request_body(self):
        """POST/DELETE 处理后排空未消费的请求体字节（BUG-01 keep-alive 排空）。

        handler 在错误路径（如 project/spec 校验失败）提前返回而未读 body 时，
        残留字节会在 keep-alive 连接复用下被当作下一请求的请求行读取，解析为
        ``{...}POST /api/...`` 之类的非法命令 → 501 Unsupported method。
        排空后连接回到干净状态；已消费（_read_json_body 读满）时为 no-op。
        """
        if getattr(self, "close_connection", False):
            # 连接已标记不可复用（如 413 超大 body，code-review item
            # 9cbdd2e25696）：残留字节随连接关闭作废，不再盲排（无界 read
            # 阻塞 worker 线程）。
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            # 不可解析 Content-Length（code-review item c68e83d427e1）：仅按 0
            # 处理会让已发出的 body 字节残留 keep-alive 连接、被下一请求当请求
            # 行解析（协议失步）。比照 _handle 快速拒绝分支与 _read_json_body
            # 的同型处置置 close_connection=True，残留字节随连接关闭作废。
            content_length = 0
            self.close_connection = True
        if content_length < 0:
            # 负值 Content-Length（code-review item 55fe2a400f24）：remaining
            # 为负会跳过排空，客户端已发出的 body 字节残留 keep-alive 连接、
            # 被下一请求当请求行解析（BUG-01 同类失步）。比照上方 ValueError
            # 分支与 _read_json_body 同型处置置 close_connection=True，残留
            # 字节随连接关闭作废；_handle 快速拒绝分支与未走 _read_json_body
            # 的 POST/DELETE 路由（负值声明同样过不了 remaining>0 判定）均经
            # 本单点覆盖。
            self.close_connection = True
            return
        remaining = content_length - getattr(self, "_request_body_consumed", 0)
        if remaining > 0:
            # 残留长度上界（code-review item 5761d9f2f5c3）：handler 走 query
            # 校验早退而未调用 _read_json_body 的 POST/DELETE 路由（如
            # _post_run_watch、_post_alerts_clear 等），Content-Length 从未
            # 做上限校验；对攻击者声明的超大值（实际不发数据）下方
            # rfile.read(remaining) 会盲等阻塞 worker 线程至 socket 超时，
            # 并发打满请求槽后服务整体不可用。与 413 分支（9cbdd2e25696）
            # 及 _handle 快速拒绝分支同口径：超限置 close_connection=True
            # 跳过排空，残留字节随连接关闭作废。
            from core.dashboard import server as _server_mod

            if remaining > getattr(_server_mod, "MAX_POST_BODY", 256 * 1024):
                self.close_connection = True
                return
            try:
                self._read_body_bytes_with_timeout(remaining)
            except Exception:  # noqa: BLE001 连接已断/异常则放弃排空，不影响主响应
                # 读停滞超时（c8eb14f69a14）已由 _read_body_bytes_with_timeout
                # 置 close_connection=True：半截残留随连接关闭作废，不再盲等
                # 占死 worker 线程
                pass

    def _wants_gzip(self) -> bool:
        # q-value 语义（code-review item 2e38f637456e）："gzip;q=0" 按
        # RFC 7231 表示客户端不接受 gzip，仅做子串匹配会照常压缩返回。
        # 轻量解析：对 gzip 标记到下一逗号为止的参数段检查 q<=0 即排除；
        # 解析异常回退原「含 gzip 子串即压缩」行为（fail-open）。
        accept = self.headers.get("Accept-Encoding", "").lower()
        if "gzip" not in accept:
            return False
        try:
            for part in accept.split(","):
                codings = part.strip().split(";")
                if codings[0].strip() != "gzip":
                    continue
                for param in codings[1:]:
                    name, _, value = param.partition("=")
                    if name.strip() == "q" and float(value.strip()) <= 0:
                        return False
                return True
        except ValueError:
            pass
        return True

    def _maybe_gzip(self, body: bytes) -> bytes:
        # Vary 无条件发送（code-review item f812b5255a66）：响应是否压缩随
        # Accept-Encoding 变化，非压缩副本缺 Vary 时中介缓存可能将其复用给
        # 支持 gzip 的下游客户端。收敛在本单点，压缩分支不再重复发。
        self.send_header("Vary", "Accept-Encoding")
        if len(body) >= self._GZIP_MIN and self._wants_gzip():
            self.send_header("Content-Encoding", "gzip")
            return gzip.compress(body, 5)
        return body

    def _bundle_rev(self) -> str | None:
        """前端 bundle 版本指纹（X-Bundle-Rev 响应头单源）。

        取 dist/index.html 的 ``(mtime_ns, size)``——rebuild 必替换文件，mtime
        翻转（size 变更位兜底等长替换角）。所有 JSON 响应（_json/_write_304/
        _error 三点）附此头，前端 request() 记录基线、后续比对，漂移即整页
        reload——rebuild 后旧标签页不再以陈旧 JS 持续请求（2026-11-08 超时
        塌缩事故族的自愈面：旧标签页在 SSE/30s 心跳下持续报「请求超时」且
        无自愈通道）。每响应一次 stat（O(1) 廉价，不做 memo）；stat 失败返回
        None 不附头（前端对缺席头不比对，行为与无此机制时一致——降级纪律与
        「宁缺 304 不假 304」同构）。
        """
        try:
            st = (self.server.static_dir / "dist" / "index.html").stat()
        except OSError:
            return None
        return f"{st.st_mtime_ns}:{st.st_size}"

    def _json(self, payload, status: int = 200):
        # 非有限值（inf/NaN）在序列化单点快速失败，经 _handle_inner 兜底 500 留痕
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        self._send_json_body(body, status)

    def _send_json_body(self, body: bytes, status: int = 200):
        """已序列化 JSON 字节的统一写出通道（_json 的发送半程单点）。

        _json（现算现序列化）与温读复用路径（fix-dashboard-page-load-
        performance D1：槽内缓存字节直发，免重序列化）共用本通道——响应头
        纪律（ETag 消费/Content-Type/Cache-Control/X-Bundle-Rev/gzip/
        Content-Length/close_connection）单源，缓存直发与现算路径逐字节同构。
        """
        self._mark_response_started()
        self.send_response(status)
        # 条件请求通道（add-dashboard-paging-and-etag 1.2）：200 成功响应附带
        # ETag（_dispatch_table 在 handler 前挂 _pending_etag，此处消费并清零
        # ——自含响应 handler（_api_config_get 内部调 _json）同样命中本路径）。
        # 非 200 状态（错误响应）不挂 ETag：消费即弃，不发送。
        etag = getattr(self, "_pending_etag", None)
        if etag:
            self._pending_etag = None
            sig_ctx = getattr(self, "_pending_etag_ctx", None)
            self._pending_etag_ctx = None
            if status == 200:
                if sig_ctx is not None and self._route_etag(*sig_ctx) != etag:
                    # 签名与响应体两趟读取之间数据源已变化（code-review item
                    # dba2f23f1f9d）：旧签名挂上新体即错标，客户端缓存后数据
                    # 回摆会被 If-None-Match 复放成假 304。按「宁缺 304 不假
                    # 304」纪律不挂 ETag，本响应降级为无条件 200（含复核计算
                    # 失败的降级路径，统一走 _route_etag 单点）。304 短路收益
                    # 不受影响——复核只在确实生成 200 体时多算一次 stat 级签名。
                    logger.debug(
                        "ETag 签名与响应体生成之间数据源变化，本响应不挂 ETag"
                    )
                else:
                    self.send_header("ETag", etag)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        _bundle_rev = self._bundle_rev()
        if _bundle_rev is not None:
            self.send_header("X-Bundle-Rev", _bundle_rev)
        body = self._maybe_gzip(body)
        self.send_header("Content-Length", str(len(body)))
        # 与 _error/_write_304 三点对齐的关闭纪律：close_connection 在场时
        # 响应后服务器即关闭连接，须声明 Connection: close，否则 HTTP/1.1
        # 客户端会在已关闭连接上复用重放下一请求（code-review item 05ba70add47f）。
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, code: int, msg: str, key: str | None = None, **kw):
        """写错误响应（响应结构/HTTP 状态零变化，200+error 形态既有守卫保持）。

        add-framework-i18n-zh-en 4.3：可选 ``key``（core.i18n.CATALOG 消息键）
        时按请求 ``Accept-Language`` 头解析 locale 并经目录展开——调用方逐点
        把用户可见中文消息替换为键（backend-message-i18n「展示型字符串经目录
        输出」）；未传 key 的存量调用零改动（msg 原文输出）。key 不在目录时
        保留 msg 原文（t() 对未知键原样返回键名，此处据其防裸键名暴露）。
        """
        if key:
            from core.i18n import resolve_locale, t

            locale = resolve_locale(self.headers.get("Accept-Language"))
            expanded = t(key, locale, **kw)
            if expanded != key:
                msg = expanded
        body = json.dumps({"error": msg}, ensure_ascii=False).encode("utf-8")
        self._mark_response_started()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        # 与 _json/_write_304 三点对齐的缓存纪律（code-review item c80c569a6181）：
        # 4xx 错误体按 RFC 7234 属可启发式缓存响应，no-cache 关闭中介缓存通道。
        self.send_header("Cache-Control", "no-cache")
        _bundle_rev = self._bundle_rev()
        if _bundle_rev is not None:
            self.send_header("X-Bundle-Rev", _bundle_rev)
        self.send_header("Content-Length", str(len(body)))
        # close_connection=True 的分支（411/413/读体停滞超时/超限快速拒绝等，
        # 见 _handle 与 _read_json_body 各处置点）响应后服务器即关闭连接：
        # HTTP/1.1 缺 Connection: close 会被客户端当可复用连接，复用已死
        # 连接的非幂等请求（POST）只能收到连接层错误而非本 4xx 语义。
        # send_header 对 Connection 的特判会同步置 close_connection，与既有
        # 标记一致，无副作用。
        if getattr(self, "close_connection", False):
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)