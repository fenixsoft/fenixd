"""settings_routes.py — H5 settings/prompts/todo/verify-yaml。

原为 DashboardHandler 的路由方法（`core/dashboard/server.py`），
原样搬移为 mixin（方法体零改动）。

D5 约定：各组方法采用 mixin 模式，DashboardHandler 继承各组 mixin。

错误文案口径（code-review item cf2adb6709f5）：OSError 分支对外回固定
语境文案（哪个文件/哪一步失败），异常原文经 logger.warning 服务端留痕、
不随响应透出——OSError 文本含服务器绝对路径，对齐 base.py 500 兜底
「不外泄裸异常文本」（item 1a2a0bd78662）。UnicodeDecodeError / YAML
语法错误的详情不含内部路径且对用户自修有用，仍随响应透出。

豁免范围（code-review item 884ee75483ef）：本口径只约束 HTTP 响应体，
不约束 AdminStore 记录（管理通道 / UI 运维页）——verify-yaml-autodraft
端点有意把契约解析异常摘要（含 OSError 时可携带的绝对路径）写入
signal 的 evidence 字段供 Administrator 定位成因（code-review item
d190fab69dc9，见 _api_verify_yaml_autodraft_post 的「契约状态=」分支），
该透出面属上述豁免的一部分，非纪律违反。
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import yaml

from core.dashboard import data as dashboard_data
from core.dashboard.llm_health import run_llm_health_check
from core.dashboard.ocr_status import check_ocr_installed, install_ocr
# 原子写收口单点（别名 import 对齐 scenario_gate 先例，item 0974649bc54b）：
# 别名避免与本模块同名薄委托助手语义混淆，fs_utils 只依赖 stdlib 无环风险
from core.fs_utils import atomic_write_text as _fs_atomic_write_text
# verify_contract 的 logger 期望 warning(component, message) 双参形态，stdlib
# Logger 裸传会触发 % 格式错配（TypeError）；复用回归路由的既有适配器
# （item b192cd3fe295 先例），避免重复实现漂移。
# _autodraft_lock 同行先例 import（item 3848e19a7732）：verify.yaml 手动保存
# 的在途起草守卫与 /api/regression/autodraft 的单飞锁同源，蓝图间顶层 import
# 已有 _ContractLoggerAdapter 先例，无循环（对方不 import 本模块）。
from core.dashboard.routes.regression_routes import _ContractLoggerAdapter, _autodraft_lock
from core.admin_store import AdminStore, SIGNAL, evidence_project  # noqa: E402
from core.agent_runner.prompt_builder import (
    AGENT_PROMPT_DIR,
    AGENT_PROMPT_FILES,
    project_agents_dir,
)

# fenixd. 层级字面量（tests/test_logger_no_bypass.py：core/ 禁 __name__ 旁路）
logger = logging.getLogger("fenixd.dashboard.routes.settings_routes")


def _atomic_write_text(target: Path, content: str) -> None:
    """整文件原子覆写（薄委托 fs_utils 收口单点，code-review item
    0974649bc54b）：mkstemp 唯一临时名 + fsync + os.replace + 尽力而为
    fsync 父目录的纪律单点维护于 core.fs_utils。此前本地自持副本从不
    chmod（产物恒 mkstemp 缺省 0600）且 rename 后不 fsync 父目录，与
    单点纪律漂移，就此删除。

    权限口径 inherit_existing_mode=True（仓库「新文件 0644/继承既有模式」，
    verify_report 口径）：覆写既有 verify.yaml/todo.md/agents 提示词时
    继承原权限（运维刻意收紧的 0600 不被静默重置），新文件放宽 0644——
    todo.md 双写者（daemon 侧同走 fs_utils）权限不再来回跳动。
    """
    _fs_atomic_write_text(target, content, inherit_existing_mode=True)


def _warn_if_todo_overwrite_empties(target: Path, project_root: Path, content: str) -> None:
    """todo.md 覆空留痕：覆写为空内容而 HEAD 版非空时落 WARNING（尽力而为）。

    project_root 必须由调用方显式传入（项目根，git 仓库所在目录），
    不从 target 层级反推——target 的构造层级是调用方布局决策。

    与 daemon 侧回写前自愈同形态检测（evo-self-review-todo-head-restore R3），
    但 dashboard 覆写以 UI 提交内容为准、只留痕不回退——覆盖前以 project_root
    为 cwd git show HEAD:.fenix/todo.md（30 秒超时，与 self_review._commit_todo
    同口径），失败（项目非 git 仓库/无 HEAD 版本/超时）跳过对比，不阻塞保存。
    """
    if content.strip():
        return
    try:
        head = subprocess.run(
            ["git", "-C", str(project_root), "show", "HEAD:.fenix/todo.md"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if head.returncode == 0 and head.stdout.strip():
        logger.warning(
            "dashboard 覆写 todo.md 为空内容而 HEAD 版非空（%d 字节），台账历史可能丢失；"
            "如系误操作可自 git 恢复",
            len(head.stdout),
        )


def _validate_verify_yaml(content: str) -> str | None:
    """verify.yaml 写前校验（_write_project_doc 的 validate 钩子）。

    与 todo.md 的关键差异：保存前做校验——
    1. YAML 语法必须可解析（坏 YAML 会被 load_verify_contract 按「无契约」
       静默回退，用户以为契约生效了实则没有，编辑器必须当场拦截）；
    2. 顶层必须为字段映射或空（列表/标量同样静默失效）。
    宽捕获同 load_verify_contract 口径：对抗性/深度嵌套输入可抛
    RecursionError 等非 YAMLError 异常，一律按 400 可读拒绝而非 500。
    返回错误文案（400 拒绝保存）或 None（通过）。
    """
    try:
        data = yaml.safe_load(content)
    except Exception as e:
        return f"YAML 语法错误，拒绝保存（坏契约会被框架按「无契约」静默回退）: {e}"
    if data is not None and not isinstance(data, dict):
        return (
            f"verify.yaml 顶层必须是字段映射（prepare/serve/ready），"
            f"当前为 {type(data).__name__}——非映射契约会被框架静默失效"
        )
    return None


class H5SettingsRoutesMixin:
    """H5 settings/prompts/todo/verify-yaml。"""

    def _api_config_get(self, query) -> None:
        """GET /api/config — 配置读取（自含响应，code-review item 89d191770258）。

        未知项目旧实现经适配器 _get_config 包 _json 回 200+{"error": ...}，
        与同文件 POST 端点（_error 400/404）形态漂移；前端 request() 仅在
        !res.ok 时抛 ApiError，200 错误载荷被当成功数据静默渲染。改为自含
        响应：未知项目 _error(404)，成功路径自写 _json（与 _api_prompts_get /
        _api_todo_get 同款，避免适配器再包 _json 在 keep-alive 下双重写响应）。
        """
        # 缺参回退用户级 / 在场但解析不到项目 404：判定单源共用助手
        # _project_or_user_scope（code-review item 1291b3b1f3f1，判参口径
        # 见该助手），404 已由助手发送时此处仅需终止处理。
        project, project_param = self._project_or_user_scope(query)
        if project_param and project is None:
            return
        if project is None:
            # 无项目 → 用户级配置（scope=user，不再返回 unknown project）
            self._json(dashboard_data.read_config(None, scope="user"))
            return
        config = dashboard_data.read_effective_config(project["path"])
        config["project"] = project["name"]
        self._json(config)


    def _api_config_post(self, query):
        body = self._read_json_body()
        if body is None:
            return

        # 缺参 / 未知项目区分（code-review item b9e7765dc1de）：缺参=合法
        # 用户级写入（不写任何 scope）；在场但解析失败一律 404 拒绝（资源
        # 不存在语义）。判定单源共用助手 _project_or_user_scope
        # （code-review item 1291b3b1f3f1），404 已由助手发送时此处仅需
        # 终止处理；缺参不经过 404 分支，落入下方用户级分支。
        project, project_param = self._project_or_user_scope(query)
        if project_param and project is None:
            return
        if project is None:
            # 用户模式：写 ~/.fenix/config.yaml
            result = dashboard_data.write_config(None, body, scope="user")
        else:
            result = dashboard_data.write_config(project["path"], body, scope="project")

        # code-review item 71084192fc43：回执键一律 .get 容错（对齐下方
        # sync-from-user 口径）——数据层契约演进缺键时 400 分支不退化为 500。
        if not result.get("ok"):
            self._error(400, result.get("error") or "配置写入失败")
            return

        # 成功后返回最新配置（读回以确认）+ scope / 写入路径
        if project is None:
            config = dashboard_data.read_config(None, scope="user")
        else:
            config = dashboard_data.read_effective_config(project["path"])
            config["project"] = project["name"]
        config["saved"] = True
        config["scope"] = result.get("scope", "user" if project is None else "project")
        config["path"] = result.get("path", "")
        self._json(config)


    def _api_arbiter_status_get(self, query):
        """GET /api/arbiter/status — Arbiter 车道运行时状态（add-arbiter-lane 5.2）。

        设置页 arbiter 面板状态区只读数据源（恒 200 自含 JSON）：
        - config：四键生效值（经 ConfigLoader 归一，与 /api/config 回显同源）；
        - lane：车道运行时面（enabled/队列深度/在飞签名/连败计数——经
          ArbiterLane 单例快照；车道未装配时 enabled=false 零侵扰形态）；
        - ledger：处置台账摘要（总条数 + 各 kind 计数 + 最近 5 条五段元数据）。
        本端点只读，不触碰车道状态、不落任何文件。
        """
        project, project_param = self._project_or_user_scope(query)
        if project_param and project is None:
            return
        # 用户级口径（code-review item 27bc013c5701）：root 仅 project 在场时
        # 解析——user 作用域不落 Path.cwd()，与上方 config 段（scope=user）同源；
        # lane/台账段随下方门控一并跳过。
        root = Path(project["path"]) if project else None
        try:
            if project is not None:
                from core.config import ConfigLoader

                config = ConfigLoader.get_arbiter_config(
                    ConfigLoader.resolve_config(root)
                )
            else:
                # 用户级口径（code-review item ef19583cc9ba）：不以 Path.cwd() 为
                # resolve_config 根——daemon 从非仓库目录启动时 cwd 下多半无项目
                # 级配置，恰落在无关目录时又会并入他项目级 arbiter 段，回显随
                # 启动目录漂移而非稳定用户级语义。对齐 _api_config_get 口径改走
                # read_config(scope="user")：其回显已含经 get_arbiter_config 归一
                # 的 arbiter 段（单源 ~/.fenix/config.yaml，scope_root 忽略）。
                config = dashboard_data.read_config(None, scope="user").get("arbiter")
        except Exception as e:
            # 错误文案口径（code-review item 25436bdc6686）：异常原文含
            # 服务器绝对路径，logger 留痕、不随响应透出
            logger.warning("arbiter 配置读取失败: %s", e)
            config = {"error": "arbiter 配置读取失败"}
        # user 作用域不读车道/台账（code-review item 27bc013c5701）：cwd 根下
        # get_lane 会以启动目录为键惰性新建零态单例并顶替模块全局 _LANE、台账
        # 恒读不到。lane=None 前端按未装配渲染（ArbiterPanel 状态卡仅在
        # project 在场时渲染，消费点均走可选链），台账返回空摘要。
        lane_view = None
        ledger_summary = {"total": 0, "kinds": {}, "recent": []}
        if project is not None:
            try:
                from core.pm_engine.arbiter import get_lane

                lane = get_lane(root)
                if lane is not None:
                    # 快照组装（含锁纪律）由属主 ArbiterLane.snapshot() 承担，
                    # 本端点只消费返回值（code-review 21372fd6d003）
                    lane_view = lane.snapshot()
            except Exception as e:
                logger.warning("arbiter 车道状态读取失败: %s", e)
                lane_view = {"error": "arbiter 车道状态读取失败"}
            try:
                from core.pm_engine.arbiter import load_arbiter_ledger

                entries = load_arbiter_ledger(root)
                ledger_summary["total"] = len(entries)
                for rec in entries:
                    kind = str(rec.get("kind") or "unknown")
                    ledger_summary["kinds"][kind] = (
                        ledger_summary["kinds"].get(kind, 0) + 1
                    )
                for rec in entries[-5:]:
                    ledger_summary["recent"].append(
                        {
                            "id": rec.get("id"),
                            "created": rec.get("created"),
                            "kind": rec.get("kind"),
                            "spec": rec.get("spec"),
                            "signature": rec.get("signature"),
                            "alert_id": rec.get("alert_id"),
                            "run_id": rec.get("run_id"),
                        }
                    )
            except Exception as e:
                logger.warning("arbiter 台账读取失败: %s", e)
                ledger_summary = {"error": "arbiter 台账读取失败"}
        self._json(
            {
                "config": config,
                "lane": lane_view,
                "ledger": ledger_summary,
                "project": project["name"] if project else None,
            }
        )

    def _api_config_llm_health_check_post(self, query):
        """POST /api/config/llm-health-check — LLM Provider 健康检测
        （add-provider-health-check，纯探测无副作用）。

        入参为显式三字段（design D3）：body {"baseurl", "apikey", "model"}，
        不做 provider 名解析——解析逻辑（表单 Provider 列表优先、回退已保存
        配置、模型解析链）全部在前端完成，后端保持无状态纯探测。探测失败也是
        业务数据（恒 200 自含返回），仅缺参 400 不发上游请求（spec「缺参拦截」）。
        """
        body = self._read_json_body()
        if body is None:
            return
        missing = [
            k
            for k in ("baseurl", "apikey", "model")
            if not isinstance(body.get(k), str) or not body.get(k, "").strip()
        ]
        if missing:
            self._error(400, f"缺少必填字段: {'、'.join(missing)}")
            return
        self._json(
            run_llm_health_check(
                body["baseurl"].strip(),
                body["apikey"].strip(),
                body["model"].strip(),
            )
        )

    def _api_config_sync_from_user(self, query):
        """POST /api/config/sync-from-user?project=<name>  body: {"page": "<页标识>", "action": "sync"|"clear"}

        action=sync（缺省）：把用户级 config.yaml 中 page 页签对应的受管键覆盖
        写入项目级配置（「同步用户级设置」按钮）。
        action=clear：从项目级 config.yaml 删除 page 页签受管键（「清空」按钮，
        清空后用户级/默认值自然生效）。page 白名单见 data._SYNC_PAGE_KEYS；
        成功返回最新项目级生效配置（读回以确认）。
        """
        body = self._read_json_body()
        if body is None:
            return
        # 缺参 / 未知项目区分（口径同上 _api_config_post）：缺参 400
        # （sync-from-user 必须挂到具体项目）；在场但解析不到 404。判定单源
        # 共用助手 _project_or_user_scope（code-review item 1291b3b1f3f1），
        # 404 已由助手发送时此处仅需终止处理。
        project, project_param = self._project_or_user_scope(query)
        if project_param and project is None:
            return
        if project is None:
            self._error(400, "缺少 project 参数（配置同步必须挂到具体项目）")
            return
        page = body.get("page")
        if not isinstance(page, str) or not page:
            self._error(400, "body.page 必须为页面标识字符串")
            return
        action = body.get("action", "sync")
        if action not in ("sync", "clear"):
            self._error(400, f"body.action 必须为 sync|clear: {action!r}")
            return
        if action == "clear":
            result = dashboard_data.clear_project_page_keys(project["path"], page)
            cleared_field, fail_word = "cleared", "清空"
        else:
            result = dashboard_data.sync_config_from_user(project["path"], page)
            cleared_field, fail_word = "synced", "同步"
        if not result.get("ok"):
            self._error(400, result.get("error") or f"{fail_word}失败")
            return
        config = dashboard_data.read_effective_config(project["path"])
        config["project"] = project["name"]
        config["saved"] = True
        config[cleared_field] = result.get(cleared_field)
        self._json(config)

    def _api_config_quick_assign(self, query):
        """POST /api/config/quick-assign — 快速分配（add-agent-model-quick-assign 2.1）。

        body: {"assignment": {"model"?: str, "provider": [{"provider", "model"?}]},
               "targets": [{"scope": "user"} | {"scope": "project", "project": <名>}],
               "source_scope": {"scope": "user"} | {"scope": "project", "project": <名>}}

        请求级非法（assignment/targets/source_scope 形态非法、项目名
        未注册/不可解析）→ 400 且不调用数据层、不写任何目标；执行
        阶段（含部分目标失败）恒 200 逐项回报（spec 部分成功语义）。
        """
        body = self._read_json_body()
        if body is None:
            return
        # 非 dict body 已由 base._read_json_body 统一 400「Request body must
        # be a JSON object」并返回 None（chunked 与 Content-Length 两路径同
        # 保证），此处不再冗余判型（item 2a1751b9c432，对齐其余 POST 端点
        # 直接消费 body 的口径）。

        # ── assignment 校验 ──
        assignment = body.get("assignment")
        if not isinstance(assignment, dict):
            self._error(400, "body.assignment 必须为对象")
            return
        role_model = assignment.get("model")
        if role_model is not None and not isinstance(role_model, str):
            self._error(400, "body.assignment.model 必须为字符串或缺省")
            return
        rows = assignment.get("provider")
        if not isinstance(rows, list) or not rows:
            self._error(400, "body.assignment.provider 必须为非空数组")
            return
        for i, row in enumerate(rows):
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("provider"), str)
                or not row["provider"].strip()
            ):
                self._error(400, f"body.assignment.provider[{i}].provider 必须为非空字符串")
                return
            row_model = row.get("model")
            if row_model is not None and not isinstance(row_model, str):
                self._error(400, f"body.assignment.provider[{i}].model 必须为字符串或缺省")
                return

        # ── targets 校验 + (scope, project) 去重 ──
        raw_targets = body.get("targets")
        if not isinstance(raw_targets, list) or not raw_targets:
            self._error(400, "body.targets 必须为非空数组")
            return
        targets = []
        seen = set()
        for i, t in enumerate(raw_targets):
            if not isinstance(t, dict) or t.get("scope") not in ("user", "project"):
                self._error(400, f"body.targets[{i}].scope 必须为 user|project")
                return
            if t["scope"] == "user":
                if ("user", None) in seen:
                    continue
                seen.add(("user", None))
                targets.append({"scope": "user"})
                continue
            name = t.get("project")
            if not isinstance(name, str) or not name.strip():
                self._error(400, f"body.targets[{i}].project 必须为非空字符串")
                return
            proj = self.server.project_by_name(name)
            if proj is None or not proj.get("exists"):
                self._error(400, f"项目未注册或不存在: {name}")
                return
            if ("project", name) in seen:
                continue
            seen.add(("project", name))
            targets.append({"scope": "project", "project": name, "root": proj["path"]})

        # ── source_scope 校验（design D3/D2：必填）──
        raw_source = body.get("source_scope")
        if not isinstance(raw_source, dict) or raw_source.get("scope") not in ("user", "project"):
            self._error(400, 'body.source_scope 必须为 {"scope": "user"} 或 {"scope": "project", "project": <名>}')
            return
        if raw_source["scope"] == "user":
            source_scope = {"scope": "user"}
        else:
            sname = raw_source.get("project")
            if not isinstance(sname, str) or not sname.strip():
                self._error(400, "body.source_scope.project 必须为非空字符串")
                return
            sproj = self.server.project_by_name(sname)
            if sproj is None or not sproj.get("exists"):
                self._error(400, f"source_scope 项目未注册或不存在: {sname}")
                return
            source_scope = {"scope": "project", "project": sname, "root": sproj["path"]}

        # 执行含部分失败恒 200（逐项结果由数据层回报）
        self._json(dashboard_data.quick_assign_models(assignment, targets, source_scope))


    def _api_prompts_get(self, query) -> None:
        """GET /api/prompts[?project=<name>] — agent 提示词读取（自含响应）。

        缺省 → 仅通用层文件（用户级只读视图）；带 project → 追加项目级
        .fenix/agents/ 附加内容，project 在场但解析不到/不存在 → 404。
        通用层一律只读，端点不提供通用层写入。

        读失败转可读 500（code-review item 113782f1517d）：通用层或项目
        extras 文件的权限/IO 错误静默降级空串会让 UI 显示空白编辑器、与
        真空提示词无法区分——与同文件 todo.md/verify.yaml 读取器一致。
        """
        agents = []
        for atype, fname in AGENT_PROMPT_FILES.items():
            path = AGENT_PROMPT_DIR / fname
            try:
                content = path.read_text(encoding="utf-8") if path.is_file() else ""
            except OSError as e:
                logger.warning("提示词读取失败（%s）: %s", atype, e)
                self._error(500, f"提示词读取失败（{atype}）")
                return
            except UnicodeDecodeError as e:
                self._error(500, f"提示词读取失败（{atype}，文件编码非 UTF-8）: {e}")
                return
            agents.append({"type": atype, "file": fname, "content": content})
        out: dict = {"agents": agents}
        # 判定单源共用助手 _project_or_user_scope（code-review item
        # 5170ba611ac1）：_project_from_query 把「无 project 参数」与
        # 「project 名不在 registry」折叠成 None，直接以 None 判用户级会把
        # 笔误/已删项目名静默折进用户级 extras——缺参才回退用户级，在场但
        # 解析不到/不存在 404 已由助手发送（口径同同文件 POST 端点，item
        # 89d191770258），此处仅需终止处理。
        project, project_param = self._project_or_user_scope(query)
        if project_param and project is None:
            return
        if project is None:
            self._json(out)
            return
        proot = Path(project["path"])
        try:
            extras = {
                atype: self._read_project_extra(proot, atype)
                for atype in AGENT_PROMPT_FILES
            }
        except OSError as e:
            logger.warning("项目附加提示词读取失败（%s）: %s", project["name"], e)
            self._error(500, "项目附加提示词读取失败")
            return
        except UnicodeDecodeError as e:
            self._error(500, f"项目附加提示词读取失败（文件编码非 UTF-8）: {e}")
            return
        out["project"] = {
            "name": project["name"],
            "path": project["path"],
            # 所有项目一视同仁（含 Fenix Harness 自身）；仅废弃软链布局 extras 为空串
            "extras": extras,
        }
        self._json(out)


    @staticmethod
    def _read_project_extra(proot: Path, agent_type: str) -> str:
        agents_dir = project_agents_dir(proot)
        if agents_dir is None:
            return ""
        path = agents_dir / AGENT_PROMPT_FILES[agent_type]
        if not path.is_file():
            return ""
        # 读失败不吞（item 113782f1517d）：OSError / UnicodeDecodeError 由
        # _api_prompts_get 转可读 500——静默空串与真空提示词无法区分。
        return path.read_text(encoding="utf-8")


    def _api_prompts_post(self, query):
        """POST /api/prompts?project=<name> — 保存项目附加提示词。

        body: {"agent_type": <白名单键>, "content": <自由 Markdown>}。
        写入 <项目根>/.fenix/agents/<agent-type>.md（该目录唯一写入口，
        框架运行时代码不写项目级目录）；.fenix/agents 解析为通用层目录的
        废弃软链布局拒绝（403，项目通道永不触碰通用层）。
        """
        body = self._read_json_body()
        if body is None:
            return
        # 项目解析收敛共用助手 _project_query_or_error（code-review item
        # cdeb53ab76fd）：缺参 400、未知/不存在 404 单源同修
        project = self._project_query_or_error(query, "项目附加提示词")
        if project is None:
            return
        agent_type = body.get("agent_type")
        if not isinstance(agent_type, str) or agent_type not in AGENT_PROMPT_FILES:
            self._error(400, f"非法 agent_type（白名单外）: {agent_type}")
            return
        proot = Path(project["path"])
        agents_dir = project_agents_dir(proot)
        if agents_dir is None:
            self._error(
                403,
                "项目 .fenix/agents 解析为框架通用层 agents/（废弃自引用软链布局），"
                "项目通道禁止写入通用提示词",
            )
            return
        content = body.get("content")
        if not isinstance(content, str):
            self._error(400, "content 必须为字符串（自由 Markdown，不做 schema 校验）")
            return
        target = agents_dir / AGENT_PROMPT_FILES[agent_type]
        # 写失败（只读 checkout/权限/磁盘满）转可读 500（code-review item
        # 767838aa8f46）：旧实现让 mkdir/write_text 的 OSError 逃到通用分派
        # handler，产出不透明的 "Internal Server Error: ..."，与同文件
        # todo.md / verify.yaml 写者（均 try/except OSError → 可读 500）不一致。
        try:
            _atomic_write_text(target, content)
        except OSError as e:
            logger.warning("提示词写入失败（%s）: %s", agent_type, e)
            self._error(500, "提示词写入失败")
            return
        self._json({"ok": True, "agent_type": agent_type, "path": str(target)})


    def _read_project_doc(self, project: dict, what: str) -> None:
        """读取 <项目根>/.fenix/<what> 共用体（自含响应）。

        code-review item d02a3b4bfecf：todo.md 与 verify.yaml 两个 GET 端点
        除文件名/文案外逐行同构（exists 判定、OSError/UnicodeDecodeError
        分支、响应形状），收敛单源防单边漂移（item 113782f1517d 的
        「读失败转可读 500」当时即需双处回填）。what 既是 .fenix/ 下的
        相对文件名也是错误文案语境名（现有调用二者同值）。
        """
        target = Path(project["path"]) / ".fenix" / what
        content = ""
        try:
            # is_file() 探测也纳入守卫（code-review item 185956449849）：
            # pathlib 只吞 ENOENT/ENOTDIR/EBADF/ELOOP，stat 遇 EIO/EBUSY
            # 会上抛，与 read_text 同走「{what} 读取失败」可读 500（口径同
            # _api_prompts_get 的 try 包裹先例），不落通用 500 兜底。
            exists = target.is_file()
            if exists:
                content = target.read_text(encoding="utf-8")
        except OSError as e:
            logger.warning("%s 读取失败（%s）: %s", what, project["name"], e)
            self._error(500, f"{what} 读取失败")
            return
        except UnicodeDecodeError as e:
            self._error(500, f"{what} 读取失败（文件编码非 UTF-8）: {e}")
            return
        self._json(
            {"project": project["name"], "path": str(target), "exists": exists, "content": content}
        )

    def _write_project_doc(self, project: dict, content: str, what: str, validate=None) -> None:
        """整文件覆写 <项目根>/.fenix/<what> 共用体（自含响应）。

        validate：可选写前校验钩子（同形端点的差异点，如 verify.yaml 的
        _validate_verify_yaml），返回错误文案则 400 拒绝保存、返回 None 放行。

        todo.md 目标（evo-self-review-todo-head-restore R3）：与 daemon 回写
        持同一把 with_file_lock（.<name>.lock），成功写入落 INFO 留痕（路径
        +字节数），覆写为空内容而 HEAD 版非空时落 WARNING——此前整文件覆写
        不持锁、成功零日志，是未留痕写者中风险最高的一处。留痕尽力而为：
        git show 失败跳过 HEAD 对比、照常保存，不阻塞写入。非 todo.md 目标
        行为不变。
        """
        if validate is not None:
            err = validate(content)
            if err is not None:
                self._error(400, err)
                return
        target = Path(project["path"]) / ".fenix" / what
        is_todo = what == "todo.md"
        if is_todo:
            _warn_if_todo_overwrite_empties(target, Path(project["path"]), content)

        def _write() -> None:
            _atomic_write_text(target, content)

        try:
            if is_todo:
                # 与 daemon 回写（self_review/evolution 共用 fs_utils）同一把
                # flock：裸写会用陈旧副本覆盖并发落下的自省追加/处理标记
                from core.fs_utils import with_file_lock  # noqa: PLC0415 —— 与 daemon 回写共用同一把锁

                with_file_lock(target, _write)
            else:
                _write()
        except OSError as e:
            logger.warning("%s 保存失败（%s）: %s", what, project["name"], e)
            self._error(500, f"{what} 保存失败")
            return
        if is_todo:
            logger.info(
                "dashboard 覆写 %s（%s，%d 字节）",
                what,
                target,
                len(content.encode("utf-8")),
            )
        self._json({"ok": True, "project": project["name"], "path": str(target)})

    def _api_todo_get(self, query) -> None:
        """GET /api/todo?project=<name> — 项目 todo.md 读取（设置页「自省」面板）。

        路径固定为 <项目根>/.fenix/todo.md，不接受任意路径参数。
        文件尚不存在（自省未运行过）返回空串 + exists=false。
        """
        project = self._project_query_or_error(query, "todo.md")
        if project is None:
            return
        self._read_project_doc(project, "todo.md")


    def _api_todo_post(self, query):
        """POST /api/todo?project=<name> — 保存项目 todo.md（整文件覆写）。

        body: {"content": <自由 Markdown>}。文件不存在时自动创建；
        daemon 自省会追加写入此文件，覆写保存以 UI 提交内容为准。
        """
        # 写类端点鉴权统一收敛在 base.py 派发入口的 Host 允许列表闸
        # （code-review item c88388db6ddc），各写端点不逐点校验。
        body = self._read_json_body()
        if body is None:
            return
        project = self._project_query_or_error(query, "todo.md")
        if project is None:
            return
        content = body.get("content")
        if not isinstance(content, str):
            self._error(400, "content 必须为字符串（自由 Markdown，不做 schema 校验）")
            return
        self._write_project_doc(project, content, "todo.md")


    def _api_verify_yaml_get(self, query) -> None:
        """GET /api/verify-yaml?project=<name> — 验证契约文件读取（设置页「项目简介」面板）。

        路径固定为 <项目根>/.fenix/verify.yaml，不接受任意路径参数。
        文件尚不存在返回空串 + exists=false（前端提示可从模板创建）。
        """
        project = self._project_query_or_error(query, "verify.yaml")
        if project is None:
            return
        self._read_project_doc(project, "verify.yaml")


    def _api_verify_yaml_post(self, query):
        """POST /api/verify-yaml?project=<name> — 保存验证契约（整文件覆写）。

        body: {"content": <自由 YAML>}。不做字段级 schema 校验：加载器对未知
        字段宽容，字段语义在模板注释里。写前校验（YAML 语法可解析 + 顶层
        字段映射）单源在 _validate_verify_yaml，经 _write_project_doc 的
        validate 钩子接入。
        """
        body = self._read_json_body()
        if body is None:
            return
        project = self._project_query_or_error(query, "verify.yaml")
        if project is None:
            return
        content = body.get("content")
        if not isinstance(content, str):
            self._error(400, "content 必须为字符串（自由 YAML，不做字段级 schema 校验）")
            return
        # 同项目 autodraft 单飞守卫（item 3848e19a7732）：AI 起草在途（最长
        # 900 秒）最终整文件落位 verify.yaml，手动保存落在 claude 读取之后、
        # 落位之前会被起草结果静默覆盖，反向则起草基于过期内容落位覆盖用户
        # 刚保存的修改。前端在途禁用只挂在回归卡片按钮上，此处服务端兜底：
        # 复用 regression_routes 的 per-project 单飞锁（键在 _autodraft_lock
        # 内 resolve，与 autodraft 端点同源命中）。旧实现 .locked() 探测通过
        # 后即放行写入，检测与落盘之间有竞态窗口（code-review item
        # cc484080a4b6）：窗口内 autodraft 端点可拿到锁基于旧内容起草，落位
        # 仍覆盖用户刚保存的修改。现改为 acquire(blocking=False) 真互斥——
        # 拿不到锁（起草确在途）按 /api/regression/autodraft 的在途拒绝同款
        # 口径 409（self._error）；拿到锁则覆盖整个 _write_project_doc 落盘
        # 过程持锁、finally 释放，窗口内发起的 autodraft 会在该锁上自然 409，
        # 检测与写入成为原子（autodraft 端点自身行为不变）。
        lock = _autodraft_lock(Path(project["path"]))
        if not lock.acquire(blocking=False):
            self._error(409, "该项目的 AI 生成正在进行中，请稍候")
            return
        try:
            self._write_project_doc(
                project, content, "verify.yaml", validate=_validate_verify_yaml
            )
        finally:
            lock.release()


    def _api_verify_yaml_template(self) -> None:
        """GET /api/verify-yaml-template — 契约模板原文（设置页「插入模板」按钮）。

        模板单一来源 = core/verify_contract_template.yaml（fenix-init 生成、
        setup skill 复制均引用同一文件）；全部配置行注释 = 惰性 YAML。
        """
        # FRAMEWORK_ROOT 单一来源（code-review item 19f4609a3160）：旧实现经
        # `Path(__file__).resolve().parents[2]` 从子模块反推仓库布局（routes →
        # dashboard → core），与 server.FRAMEWORK_ROOT 重复且在模块搬迁时易漂移；
        # 复用 server 暴露的常量（其它 route 模块亦如此惰性解析），并保持对
        # monkeypatch FRAMEWORK_ROOT 的测试缝一致。
        from core.dashboard import server as _server_mod

        template = _server_mod.FRAMEWORK_ROOT / "core" / "verify_contract_template.yaml"
        try:
            content = template.read_text(encoding="utf-8")
        except OSError as e:
            logger.warning("契约模板读取失败: %s", e)
            self._error(500, "契约模板读取失败")
            return
        self._json({"path": str(template), "template": content})


    def _api_verify_yaml_autodraft_post(self, query: dict):
        """POST /api/verify-yaml-autodraft?project=<name> — 触发 AI 起草验证契约。

        项目解析复用现有 verify-yaml 端点路径（未知项目 404）；
        load_verify_contract 轻量判定——契约缺失/解析失败（contract is None）写
        verify_contract_missing SIGNAL；契约可解析且带覆盖确认（overwrite=true）改写
        verify_contract_redraft SIGNAL（fix-verify-contract-signal-semantics B：
        语义拆分，missing 回归纯缺失语义，覆盖重起草不再旁路 missing）。
        两者均为 AdminStore.append，source=ui-manual、overwrite 标记、spec 字段留空、
        项目名入 evidence，响应 dispatched；
        契约有效且无 overwrite 响应 skipped（附「契约已有效」文案）不写信号；
        写前在途去重（D2）：同项目同 signal_type 未消费信号已存在则不重复写，
        响应仍 dispatched 且 message 注明已有在途请求；
        写盘失败回 500 + 固定文案（OSError 见 item 4bd26f653108；损坏留底
        拒写经 store.last_write_refusal 与在途区分，item be0d21670e4d）。
        contract is None 时 evidence 附「契约状态=」成因（code-review item
        d190fab69dc9）：缺失 vs 解析失败（含异常摘要）vs 内容无效 vs 旧布局
        （项目根存在 verify.yaml，item 0edc1544e7f8），合并写
        verify_contract_missing 的语义不变，仅补充证据信息。
        """
        body = self._read_json_body()
        if body is None:
            return
        project = self._project_query_or_error(query, "verify-yaml-autodraft")
        if project is None:
            return
        proot = Path(project["path"])
        from core.verify_contract import CONTRACT_FILENAME, load_verify_contract

        # is_file() 探测纳入守卫（code-review item 7117ad21bc7c）：load_verify_contract
        # 内部对契约路径的裸 is_file() 探测不在任何 try 内（pathlib 只吞
        # ENOENT/ENOTDIR/EBADF/ELOOP，stat 遇 EIO/EBUSY/EACCES 会上抛），对齐
        # _read_project_doc（item 185956449849）与本端点下方 cpath 探测（item
        # bfed4d535d40）的既有口径——探测异常按 contract is None 的
        # 「解析失败:」契约状态（含异常摘要）写入 evidence，不落通用 500 兜底。
        load_error = None
        try:
            contract = load_verify_contract(
                proot, logger=_ContractLoggerAdapter(logger)
            )
        except OSError as e:
            contract = None
            load_error = e
        # 严格只认布尔 true（对齐 _api_code_review_run 的 confirm 闸门口径）：
        # bool() 任意非空真值（如字符串 "false"）都为真会绕过覆盖确认——
        # 本闸门针对改写既有有效 verify.yaml，被绕过即未确认触发重起草。
        overwrite = body.get("overwrite") is True
        if contract is not None and not overwrite:
            # 有效契约且无覆盖确认 → skipped
            self._json(
                {
                    "ok": True,
                    "project": project["name"],
                    "status": "skipped",
                    "message": "契约已有效，无需自动起草。如需覆盖，请确认覆盖意图后重试。",
                }
            )
            return
        # 契约缺失/解析失败 → verify_contract_missing；契约有效且带覆盖确认 → verify_contract_redraft
        signal_type = "verify_contract_missing" if contract is None else "verify_contract_redraft"
        store = AdminStore(proot, logger=None)
        evidence_detail = f"项目名={project['name']}"
        if overwrite:
            evidence_detail += "; 覆盖确认=是"
        if contract is None:
            # 成因区分（code-review item d190fab69dc9）：load_verify_contract 有意
            # 把「文件缺失」与「文件存在但无效」合并返回 None，此处不改合并语义
            # （signal_type 仍为 verify_contract_missing），仅在 evidence 里附
            # 「契约状态=」让用户/Administrator 免于自行打开文件复查。四态：
            # 文件缺失 / 旧布局（项目根 verify.yaml 未被加载，item 0edc1544e7f8）/
            # 解析失败（含异常摘要，OSError 一并归入）/
            # 内容无效（YAML 可解析但契约校验未通过，如顶层非映射、ready 段非法）。
            # 摘要 MUST 剔除 ";" 与换行——下游按 ";" 分段解析 evidence 的
            # 「项目名=」字段（admin_monitor 摄取 / admin_store.evidence_project /
            # 本端点 _is_inflight 均然），污染分隔符会破坏项目名提取与在途判重。
            if load_error is not None:
                # 载入阶段 stat 已报错（item 7117ad21bc7c）：直接取该异常摘要，
                # 不再对同一契约路径二次探测（大概率同错，徒增一次失败 stat）。
                brief = " ".join(str(load_error).split()).replace(";", "，")[:160]
                contract_status = f"解析失败: {brief}"
            else:
                cpath = proot / ".fenix" / "verify.yaml"
                # is_file() 探测纳入守卫（code-review item bfed4d535d40）：
                # pathlib 只吞 ENOENT/ENOTDIR/EBADF/ELOOP，stat 遇 EACCES/EIO
                # 会上抛，此前裸探测让异常穿到通用分派兜底产出不透明 500——
                # 对齐 _read_project_doc 的 is_file() 守卫口径（item 185956449849）
                # 收进 try，按既有「解析失败:」契约状态口径（含异常摘要，
                # OSError 一并归入）写入 evidence，不落通用 500 兜底。
                try:
                    if not cpath.is_file():
                        # 旧布局探测（code-review item 0edc1544e7f8）：load_verify_contract
                        # 对「文件缺失」与「verify.yaml 仍在项目根而 .fenix 为实体目录
                        # 的旧布局」同样返回 None，仅报「文件缺失」会把用户排查方向
                        # 引向与真相相反的结论。判据复用 verify_contract.py 旧布局
                        # 守卫（项目根 verify.yaml 存在且 .fenix 非软链）。
                        root_yaml = proot / CONTRACT_FILENAME
                        if root_yaml.is_file() and not (proot / ".fenix").is_symlink():
                            contract_status = "旧布局：契约文件位于项目根而非 .fenix/"
                        else:
                            contract_status = "文件缺失"
                    else:
                        yaml.safe_load(cpath.read_text(encoding="utf-8"))
                        contract_status = "内容无效（YAML 可解析但契约校验未通过）"
                except Exception as e:
                    brief = " ".join(str(e).split()).replace(";", "，")[:160]
                    contract_status = f"解析失败: {brief}"
            evidence_detail += f"; 契约状态={contract_status}"
        # 在途去重（D2）：同项目同 signal_type 未消费信号已存在 → 不重复写。
        # 异类型互不抑制（missing 在途不挡 redraft——契约被修正后确认覆盖是新意图）；
        # 已被巡检拾取（escalated）或已 handled 的历史信号不抑制（用户可再次请求）。
        # code-review item ff064d68996f：`handled=True` 生产上只对 kind=ESCALATION
        # 写入（AdminStore 各 mark_* 均先判 kind == ESCALATION），而 SIGNAL 记录
        # 恒 handled=False——单凭 `not handled` 判「在途」会让「一旦写过一条该类型
        # 信号就永久去重」：Administrator 早已起草完成后用户再点仍被拒。故在途
        # 定义收紧为「未被巡检拾取（not escalated）且未 handled」，已被拾取的记录
        # 不再抑制新的用户请求。
        # 项目名匹配 MUST 用显式分隔而非裸子串（code-review item dd98b4dea114）：
        # 旧实现 `f"项目名={name}" in evidence`，当项目名是另一个在途信号项目名的
        # **前缀**时（`项目名=proj` 命中 `项目名=proj2; 覆盖确认=是`）会误判在途，
        # 端点回 dispatched 却不写信号——用户等一个永不会来的草稿。改写为按字段
        # 解析：取 `项目名=` 到下一个 `;` 之间的值做**全等**比较。
        # 「项目名=」字段解析单源：core.admin_store.evidence_project
        # （原本地嵌套副本已收敛，mergeback / code_fix 同款）。

        def _is_inflight(r: dict) -> bool:
            return (
                r.get("kind") == SIGNAL
                and r.get("signal_type") == signal_type
                and not r.get("handled")
                and not r.get("escalated")
                and evidence_project(r.get("evidence")) == project["name"]
            )

        # 在途查重与写入在单次排他锁内完成（code-review item 0d7c2ef12e33）：
        # 旧 read_all() 查重后 append() 是 check-then-act（两次独立锁获取），
        # 并发同参 POST 可都观测空在飞集、各自落一条重复信号。
        # 写失败（磁盘满/权限等 OSError）转可读 500（code-review item
        # 4bd26f653108）：对齐同文件 _api_prompts_post 口径——固定语境文案
        # 对外、异常原文经 logger.warning 服务端留痕，不让 OSError 逃到通用
        # 兜底产出不透明的 "Internal Server Error"。
        try:
            rec = store.append_if_absent(
                {
                    "kind": SIGNAL,
                    "signal_type": signal_type,
                    "spec": None,
                    "severity": "major",
                    "description": "AI 起草验证契约请求（UI 手动触发）",
                    "evidence": evidence_detail,
                    "source": "ui-manual",
                    "overwrite": overwrite,
                    "recommended_action": "Administrator 将在下一轮巡检拾取（数分钟内），结果见运维记录；完成后可点重新加载查看新契约。",
                },
                _is_inflight,
            )
        except OSError as e:
            logger.warning("AI 起草请求写入失败（%s）: %s", project["name"], e)
            self._error(500, "AI 起草请求写入失败")
            return
        if rec is None and store.last_write_refusal is not None:
            # 拒写≠在途（code-review item be0d21670e4d）：append_if_absent 返回
            # None 有两义——在途已存在（skip_unchanged 跳过写回）与告警文件
            # 损坏留底被下限保护拒写（refuse_returns_none，记录未落盘）。后者
            # 复用「已有在途」文案会把本次起草触发静默丢失伪装成已排队
            # （Administrator 永不会拾取）；经 store.last_write_refusal 区分，
            # 拒写回可读 500，原因串经 logger 留服务端日志、不随响应透出。
            logger.warning(
                "AI 起草请求写入被拒（%s）: %s",
                project["name"],
                store.last_write_refusal,
            )
            self._error(500, "AI 起草请求写入失败（记录未落盘，请稍后重试）")
            return
        if rec is None:
            self._json(
                {
                    "ok": True,
                    "project": project["name"],
                    "status": "dispatched",
                    "message": "已有在途的验证契约处理请求，无需重复触发；Administrator 将在下一轮巡检拾取（数分钟内），结果见运维记录。",
                }
            )
            return
        self._json(
            {
                "ok": True,
                "project": project["name"],
                "status": "dispatched",
                "message": "已提交 AI 起草请求，Administrator 将在下一轮巡检拾取（数分钟内），结果见运维记录；完成后可点重新加载查看新契约。",
            }
        )


    # ── 质量页签：open-code-review 安装探测与一键安装 ──────────────────

    def _api_quality_ocr_status_get(self, query) -> dict:
        """GET /api/quality/ocr-status — ocr 安装状态（质量页签门控）。

        返回 {"installed", "bin", "version"}；探测口径见 core.dashboard.ocr_status
        （shutil.which("ocr")，与 bin/ocr_review.py 包装器的 PATH 解析同源）。
        无项目参数依赖——ocr 是机器级环境，与作用域/项目无关。

        响应契约例外（code-review item 9b1d814cb3af）：本文件其余端点均
        self._json/_error 自含发送并返回 None，唯本端点 return dict，由
        分派层包装序列化（routes/base.py _get_quality_ocr_status：
        s._json(handler(q))）。勿改回自含发送——该分派包装会对返回值
        再调一次 _json，自含发送将导致同一响应双次发送。
        """
        return check_ocr_installed()

    def _api_quality_ocr_install_post(self, query) -> None:
        """POST /api/quality/ocr-install — 一键安装 open-code-review。

        执行 `npm install -g @alibaba-group/open-code-review`（固定字面量，
        无用户输入拼接）。失败（含权限不足）返回 400 + 可读错误与 npm 输出尾部，
        由用户自行 sudo 安装（不做提权）。成功返回最新版本串供 UI 立即刷新。
        """
        result = install_ocr()
        # code-review item d721dbdfd6f3：回执键一律 .get 容错（对齐 _api_config_post
        # 口径）——数据层契约演进缺键时 400 分支不退化为不透明 500。
        if not result.get("ok"):
            # npm 原始报错（如 EACCES 权限不足）尾部并入错误文案透出，
            # 便于用户自行 sudo 安装；错误体仍是单行可读字符串。
            msg = result.get("error") or "安装失败"
            tail = (result.get("output") or "").strip()
            if tail:
                last_line = tail.splitlines()[-1].strip()
                if last_line and last_line not in msg:
                    msg = f"{msg}：{last_line}"
            self._error(400, msg)
            return
        self._json({"ok": True, "version": result.get("version"), "output": result.get("output") or ""})
