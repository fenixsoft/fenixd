"""project_routes.py — H2 project management。

原为 DashboardHandler 的路由方法（`core/dashboard/server.py`），
原样搬移为 mixin（方法体零改动）。

D5 约定：各组方法采用 mixin 模式，DashboardHandler 继承各组 mixin。

「项目不存在」状态码的三种变体归属（code-review item ae3374a73d7a，集中
记载防后续端点抄写漂移；前端均按 result.ok/.error 分支，三变体功能等价）：
1) 项目级文件端点统一走 _project_query_or_error——缺参 400、未知/目录缺失
   一律 404 "project not found"（本文件共用口径，新增端点优先抄此）；
2) _api_project_describe 为 400/404 双档（registry 未知 400 "unknown
   project"、目录缺失 404 "project not found"），契约由
   TestProjectDescribeAPI 钉死（见该处 [fenix-ignore:c6597d26ac7c]）；
3) 路径式端点 _api_project_lifecycle / _api_project_delete（经
   _resolve_project_or_400）对未知/未监控项目回 400「项目不存在或未监控」，
   由 test_start_stop_unknown_project_returns_400 /
   test_restart_unknown_project_returns_400 /
   test_install_hosting_unknown_project_400 钉住 400 契约，属既有约定
   不擅改 404。
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import re
import threading
import time
import urllib.parse
from pathlib import Path

from core.dashboard import data as dashboard_data
# project-description-bilingual：简介生成端点执行失败文案（HTTP 200 + {error}
# 契约）经消息目录按请求 Accept-Language 展开——zh 值与改造前字面量逐字一致
from core.i18n import t
from core.dashboard.routes.route_i18n import _i18n_locale
# 单文件数据源签名单点（code-review item c0c4df6ac475）：_overview_project_sig
# 的单文件失效键改用 signature.file_sig 公开名（与原 summary._stat_sig 逐字
# 等价，同为 (mtime_ns, size) / 不可 stat 返回 None），不再跨组消费下划线
# 私有名。模块级导入无环：signature.py 顶部仅 stdlib，其对门面的引用均在
# 函数内延迟解析（与 routes/base.py 的 ETag 签名链路同一模块来源）。
from core.dashboard.data import signature
# add-harness-adapter-layer 4.1：项目简介 describe 一次性 spawn 收编进
# harness/one_shot。env 剔除语义（code-review item 0ea03763257b：HTTP 线程内
# spawn claude 若不传 env，dashboard 进程环境里的 agent-run 专用键——
# FENIX_RUN_PROJECT_ROOT / FENIX_RUN_WORKTREE / CLAUDE_CODE_ENABLE_TODO_TOOLS，
# agent 自测拉起的 dashboard 即携带——会原样进入子进程，其中
# CLAUDE_CODE_ENABLE_TODO_TOOLS 还会实际改变子进程工具面）由 adapter
# build_env 的 ENV_MODE_CLEAN 口径承接（os.environ.copy() 减 banned keys，
# 与原 architecture_routes._build_spawn_env 逐字等价）。
from core.agent_runner.harness import (
    ENV_MODE_CLEAN,
    PROMPT_TRANSPORT_ARGV,
    ClaudeAdapter,
    SpawnRequest,
)
from core.agent_runner.harness.one_shot import run_one_shot

logger = logging.getLogger("fenixd.dashboard.routes.project_routes")

# 同项目简介生成互斥注册表（code-review item 9c8e2c44f682）：_api_project_describe
# 在 HTTP 线程内同步等待 claude CLI 最长 120 秒，同项目并发点击会叠加占用
# base.py 的请求槽位（耗尽时对全部请求返回 503）。锁按项目名缓存复用；项目
# 删除时在 _api_project_delete 成功路径弹出对应条目（code-review item
# fcca0c5efd45），注册表只累积现役项目名。
_DESCRIBE_LOCKS: dict[str, threading.Lock] = {}
_DESCRIBE_LOCKS_GUARD = threading.Lock()

# 跨项目 describe 在途总数闸（code-review item 35f020e244eb）：_DESCRIBE_LOCKS
# 只对同项目去重，互斥面没有跨项目上限——每个在途 describe 都在 HTTP 线程内
# 同步等待 claude CLI 最长 120 秒、独占一个 MAX_SERVER_THREADS=64 的请求槽，
# N 个不同项目各点一次「生成简介」即叠占 N 个槽位；叠满时 base.py 对全部
# 请求（含无关端点）返回 503，持续到最慢一次 CLI 往返结束。进程级计数封顶
# min(4, MAX_SERVER_THREADS//4)，超限立即按既有 200+{error} 契约回拥挤文案，
# 单项目互斥语义不变。
_DESCRIBE_INFLIGHT = 0
_DESCRIBE_INFLIGHT_LOCK = threading.Lock()


def _try_acquire_describe_slot() -> bool:
    """尝试占用一个 describe 在途名额；达到总量上限时拒绝。

    容量 min(4, MAX_SERVER_THREADS//4) 每次调用经 core.dashboard.server
    命名空间延迟解析（与 http_server._try_acquire_request_slot 同款 D3
    patch 缝隙口径：测试 monkeypatch MAX_SERVER_THREADS 时本闸同步收窄，
    不得模块导入时静态绑定）；下限钳 1——线程上限被 patch 成 <4 的测试
    场景下 2//4=0 会把 describe 全量禁死，违背「单项目互斥语义不变」。
    """
    from core.dashboard import server as _server_mod

    max_inflight = max(1, min(4, getattr(_server_mod, "MAX_SERVER_THREADS", 64) // 4))
    global _DESCRIBE_INFLIGHT
    with _DESCRIBE_INFLIGHT_LOCK:
        if _DESCRIBE_INFLIGHT >= max_inflight:
            return False
        _DESCRIBE_INFLIGHT += 1
        return True


def _release_describe_slot():
    """归还一个 describe 在途名额；必须与成功的 try-acquire 一一配对。"""
    global _DESCRIBE_INFLIGHT
    with _DESCRIBE_INFLIGHT_LOCK:
        if _DESCRIBE_INFLIGHT <= 0:
            # 记账异常可观测（同款论证见 http_server._release_request_slot 的
            # item e5b3900dbc71）：release 未与 acquire 配对时无声钳回 0 会
            # 掩盖错误并滑向上限旁路（≥ 上限判定永不触发），钳制同时留痕。
            logger.warning(
                "describe 在途名额记账异常：release 未与 acquire 配对（当前计数=%d），已钳回 0",
                _DESCRIBE_INFLIGHT,
            )
        _DESCRIBE_INFLIGHT = max(0, _DESCRIBE_INFLIGHT - 1)


# ── 项目简介双语生成（project-description-bilingual）────────────────────
# 简介以中英两键落盘（project.description / project.description_en），展示侧按
# 界面语言档选择。AI 生成端点一次 spawn 产出双语：prompt 要求只输出一个
# JSON 对象 {"zh": "...", "en": "..."}；LLM 偶发带代码块围栏/前后缀说明文字，
# 解析按「原文 → 去围栏 → 首尾花括号截取」三候选依次尝试；全部失败再按行
# 标签（zh:/en:）解析；仍失败则整段当中文简介、英文留空（=沿用改造前纯文本
# 输出形态，端点据此保留英文既有值），不因格式漂移把整次生成判失败。
_DESCRIBE_ZH_KEYS = ("zh", "zh-cn", "zh_cn", "cn", "中文", "chinese")
_DESCRIBE_EN_KEYS = ("en", "en-us", "en_us", "english", "英文")
_DESCRIBE_LABEL_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?[*_`]*\s*([A-Za-z_-]+|中文|英文)\s*[*_`]*\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE,
)


def _build_describe_prompt(project_name: str, proot: Path, content: str) -> str:
    """拼双语简介指令 prompt（必须携带项目名与路径——README 主题重叠的项目
    若无项目身份信息会生成彼此的简介）。"""
    return f"""你是一个项目简介生成器。请为项目「{project_name}」（位于 {proot}）生成一句约100字的中文项目简介，并给出对应的英文简介（英文须是地道、自然的意译，而非逐字直译，长度与中文相当）。

以下是该项目说明文件的内容：
{content}

要求：
1. 生成的简介必须围绕项目「{project_name}」本身，是纯文本，不要包含任何标记语言
2. 说明文件内容可能与同生态其他项目相似甚至过时：若它无法体现本项目的独特功能，
   请查看项目目录中的实际文件（如 package.json 的 name/description、pyproject.toml、
   主要源码结构）来确认项目定位，简介以项目实际功能为准
3. 简介应该概括该项目的主要用途和特点，注意区分于同生态下的其他项目
4. 中文简介长度控制在100字左右，英文简介与中文同义
5. 只输出一个 JSON 对象，不要输出任何其他内容，也不要用代码块包裹，格式如下：
{{"zh": "中文简介", "en": "English description"}}"""


def _strip_code_fence(text: str) -> str:
    """去掉 ```json … ``` 形态的代码块围栏（无围栏原样返回）。"""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    body = stripped[3:]
    nl = body.find("\n")
    if nl != -1:
        body = body[nl + 1 :]
    if body.rstrip().endswith("```"):
        body = body.rstrip()[:-3]
    return body.strip()


def _desc_field(obj: dict, keys: tuple) -> str:
    """从 JSON 对象按候选键取非空字符串简介（键大小写不敏感）。"""
    lowered = {str(k).lower(): v for k, v in obj.items()}
    for key in keys:
        v = lowered.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _parse_labeled_lines(text: str) -> tuple[str | None, str | None]:
    """按行标签（``zh: …`` / ``en: …``，含中文标签与加粗包裹）解析双语简介。

    返回 (zh, en)；任一语言无命中行为 None（调用方据此判定是否采用本形态）。
    """
    zh = en = None
    for line in text.splitlines():
        m = _DESCRIBE_LABEL_LINE_RE.match(line)
        if not m:
            continue
        label = m.group(1).lower()
        if label in _DESCRIBE_ZH_KEYS and zh is None:
            zh = m.group(2).strip()
        elif label in _DESCRIBE_EN_KEYS and en is None:
            en = m.group(2).strip()
    return zh, en


def _parse_bilingual_description(stdout: str | None) -> tuple[str, str]:
    """LLM 输出 → (中文简介, 英文简介)；两段皆空表示生成失败。

    解析优先级见模块段注释。整段纯文本回退只落中文（英文留空），由端点决定
    保留英文既有值。
    """
    text = (stdout or "").strip()
    if not text:
        return "", ""
    candidates = [text]
    unfenced = _strip_code_fence(text)
    if unfenced != text:
        candidates.append(unfenced)
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for cand in candidates:
        try:
            # strict=False：放宽字符串内的裸换行等控制字符（LLM 偶发把多行简介
            # 直接写进 JSON 字符串），合法 JSON 的解析结果不变
            obj = json.loads(cand, strict=False)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return _desc_field(obj, _DESCRIBE_ZH_KEYS), _desc_field(obj, _DESCRIBE_EN_KEYS)
    zh, en = _parse_labeled_lines(text)
    if zh is not None or en is not None:
        return zh or "", en or ""
    return text, ""


def _truncate_description(value: str, project_name: str, field: str) -> str:
    """落盘前按字节截断到 4KB（与输入侧 README 8KB/回退 4KB 截断同量级）。

    CLI 异常输出（如误回显全文）无上限，原样写入会把 config.yaml 的简介撑到
    任意大并随 read_effective_config 等读侧传播；超限经服务端日志留痕，按字节
    截断后 errors="ignore" 解码——丢弃截断处的不完整多字节字符（replace 会以
    3 字节 U+FFFD 顶替 1~2 字节残片，重编码反而超出上限）。
    """
    raw = value.encode("utf-8")
    if len(raw) <= 4096:
        return value
    logger.warning(
        "生成的简介超 4KB，落盘前截断（project=%s, field=%s, bytes=%d）",
        project_name,
        field,
        len(raw),
    )
    return raw[:4096].decode("utf-8", errors="ignore")

# ── /api/overview 结果缓存（add-alerts-archive-and-overview-cache 3.1）──────
# D3「TTL 或 签名」双键取或：TTL 窗口内直接命中；超 TTL 但「项目集合 + 全部
# 项目数据源签名」未变且仍在同一时钟刻度内时直接复用（签名 stat 比聚合便宜
# 1~2 个量级；刻度维度使缓存随时间自然失效，见 _api_overview item
# ce75392d257d 注释）。概览页
# 由 2s SSE 心跳驱动重拉，此前每次请求都冷算 project_summary 聚合（实测稳定
# ~200ms）。D4 单槽即可：overview 响应全局一份（无 project 参数维度）；
# 防写撕裂用简单 threading.Lock（读竞态最坏多算一次，无正确性风险）。
_OVERVIEW_CACHE_TTL = 2.0  # 与 watcher.REFRESH_HEARTBEAT 对齐
_OVERVIEW_CACHE: dict = {}  # 单槽 {sig, projects_key, time_slice, computed_at, payload}
_OVERVIEW_CACHE_LOCK = threading.Lock()


def _overview_project_sig(proot: Path) -> dict:
    """单项目数据源签名（stat-only，不解析内容）。

    复用既有 (path, mtime_ns, size) 失效键模式（signature.file_sig 单文件
    签名单点 + summary 公开别名 runs_by_spec_sigs 的分组扫描，不引入第二套
    扫描）。code-review item c0c4df6ac475 归一：docstring 原悬置的
    「signature.py 落地后归一复用其导出」已兑现——单文件签名与本函数口径
    逐字等价，直接复用其公开名；runs 按 spec 分组签名在 signature.py 无
    等价导出（tree_sigs 为整树相对路径元组集，文件集与返回结构均不同），
    维持 summary 单源、经公开别名引用。覆盖 overview 聚合的文件型数据源：
    STATE.md（spec 清单/状态）、各 spec tasks.md（任务计数）、
    runs 目录（active_runs）、config.yaml（description）。daemon_health /
    hosting_state 等动态源不入签名，陈旧上界由 _api_overview 缓存键的
    60 秒时钟刻度兜底（分钟级，item ce75392d257d）。
    """
    sigs: dict = {}
    for p in (proot / ".fenix" / "STATE.md", proot / ".fenix" / "config.yaml"):
        s = signature.file_sig(p)
        if s is not None:
            sigs[str(p)] = s
    try:
        for p in (proot / "spec" / "changes").glob("*/tasks.md"):
            s = signature.file_sig(p)
            if s is not None:
                sigs[str(p)] = s
    except OSError:
        pass
    # runs 目录探测守卫（code-review item 11de95748b57）：runs_by_spec_sigs
    # 内部 runs_dir/arc 的 is_dir() 是裸 pathlib 探测（仅吞 ENOENT 族，
    # EACCES/EIO 直接上抛，口径见 watcher._is_dir 注释），异常沿 _overview_sig
    # → _api_overview 无捕获穿出会被 base.py 通用兜底转成整个概览端点 500，
    # 与 overview()「单项目异常隔离」契约及同文件 _api_projects 的单项目降级
    # 口径漂移。失败降级为该贡献空集（口径同 _runs_by_spec_sigs 内部 glob 的
    # OSError 分支），签名键消失即翻转缓存、探测恢复后自然重算，返回形状不变。
    try:
        for by_spec in dashboard_data.runs_by_spec_sigs(proot).values():
            sigs.update(by_spec)
    except OSError:
        pass
    return sigs


def _overview_sig(projects: list) -> dict:
    """全部注册项目数据源签名的合并视图（键冠项目名防跨项目撞键）。"""
    merged: dict = {}
    for p in projects:
        if not p.get("exists"):
            continue
        for k, v in _overview_project_sig(Path(p["path"])).items():
            merged[f"{p['name']}::{k}"] = v
    return merged


class H2ProjectRoutesMixin:
    """H2 project management。"""

    def _api_projects(self) -> dict:
        projects = []
        for p in self.server.projects():
            if not p.get("exists"):
                projects.append(
                    {
                        "name": p["name"],
                        "path": p["path"],
                        "discovered": p.get("discovered", False),
                        "exists": False,
                        "daemon": "stopped",
                        "hosting": "stopped",
                        "error": "项目路径不存在",
                    }
                )
                continue
            try:
                s = dashboard_data.project_summary(p["name"], p["path"])
                s["discovered"] = p.get("discovered", False)
                s["exists"] = True
                projects.append(s)
            except Exception as exc:  # noqa: BLE001 —— 单项目失败降级，端点仍返回 200
                # 不外泄裸异常文本（code-review item 2a32ba26780c）：str(exc)
                # 可能携带内部路径细节，与 _api_project_describe 的泛化文案
                # 策略同款——细节降级经服务端日志留痕，客户端收固定文案。
                logger.warning(
                    "项目摘要计算降级（project=%s）: %s: %s",
                    p["name"],
                    type(exc).__name__,
                    exc,
                )
                projects.append(dashboard_data.degraded_project(p, "摘要计算失败"))
        return {"projects": projects}


    def _api_overview(self) -> dict:
        projects = self.server.projects()
        # 清单标记并入缓存键（code-review item 651a9ae154ce）：discovered /
        # fixture 与 base.py _sig_overview 的「项目清单标记参与哈希」口径对齐
        # ——否则对已扫描发现的项目 add_project（discovered True→False）或
        # remove_project（False→True）时 name/path/exists 均不变，旧 payload
        # 会被 TTL 快路径与签名复用路径无限期续期（复用还刷新 computed_at），
        # 而 ETag 签名已翻转，客户端持新 ETag 拿到旧内容。
        projects_key = tuple(
            sorted(
                (
                    p["name"],
                    p["path"],
                    bool(p.get("exists")),
                    bool(p.get("discovered")),
                    bool(p.get("fixture")),
                )
                for p in projects
            )
        )
        # 快路径：TTL 窗口内直接命中（免全量签名 stat）
        with _OVERVIEW_CACHE_LOCK:
            cached_ts = _OVERVIEW_CACHE.get("computed_at")
            if (
                cached_ts is not None
                and _OVERVIEW_CACHE.get("projects_key") == projects_key
                and time.monotonic() - cached_ts < _OVERVIEW_CACHE_TTL
            ):
                return copy.deepcopy(_OVERVIEW_CACHE["payload"])

        # TTL 已过：签名未变且仍在同一 60 秒时钟刻度内才复用（D3 双键取或 +
        # 刻度维度，code-review item ce75392d257d）。此前复用即刷新
        # computed_at，TTL 被无限续期：daemon_health / hosting_state 等不入
        # 签名的动态源（第三方 daemon 崩溃不产生任何签名文件变更）与按墙钟
        # 计算的 spec_updated_today/week 跨日后均可无限期滞留陈旧值；混入量化
        # 刻度后，跨刻度的首个 TTL 过期请求即重算，动态字段陈旧上界分钟级。
        now_slice = int(time.time() // 60)
        sig = _overview_sig(projects)
        with _OVERVIEW_CACHE_LOCK:
            if (
                _OVERVIEW_CACHE.get("projects_key") == projects_key
                and _OVERVIEW_CACHE.get("sig") == sig
                and _OVERVIEW_CACHE.get("time_slice") == now_slice
            ):
                _OVERVIEW_CACHE["computed_at"] = time.monotonic()
                return copy.deepcopy(_OVERVIEW_CACHE["payload"])

        payload = dashboard_data.overview(projects)
        with _OVERVIEW_CACHE_LOCK:
            _OVERVIEW_CACHE.clear()
            _OVERVIEW_CACHE.update(
                {
                    "projects_key": projects_key,
                    "sig": sig,
                    # 取重算完成时刻的刻度：payload 与记录刻度同片，跨刻度
                    # 后首个 TTL 过期请求必走重算
                    "time_slice": int(time.time() // 60),
                    "computed_at": time.monotonic(),
                    "payload": payload,
                }
            )
        # 返回前拷贝：命中/写入的缓存 payload 不得被下游原地修改（响应序列化
        # 之外任何持有方改写都会污染缓存）
        return copy.deepcopy(payload)


    def _project_query_or_error(self, query, what: str):
        """文件级项目端点共用校验：缺 project 400、项目未知/不存在 404。

        通过返回项目 dict；失败已发送错误响应并返回 None。
        """
        name = query.get("project", [None])[0]
        if not name:
            self._error(
                400,
                f"缺少 project 参数（{what}为项目级文件）",
                key="error.project_missing_context",
                context=what,
            )
            return None
        project = self.server.project_by_name(name)
        if project is None or not project.get("exists"):
            self._error(404, "project not found")
            return None
        return project


    def _project_or_user_scope(self, query):
        """config 端点共用项目解析（code-review item 1291b3b1f3f1）：三处
        config 端点（_api_config_get / _api_config_post /
        _api_config_sync_from_user）各自内联的「缺参回退用户级、在场但解析
        不到项目 404」判定收敛为行为单源，防端点间漂移。

        判参口径（code-review item 40ec5f6b6c5e，先例 b9e7765dc1de）：
        _project_from_query 把「无 project 查询参数」与「project 名不在
        registry（笔误/项目已删/registry TTL 缓存过期）」折叠成 None——直接
        以 None 判用户级分支会把 ?project=<笔误名> 折进用户级配置。故先看
        参数是否在场：缺席才回退用户级；在场但 project 为 None 或
        not exists → _error(404, "project not found")（资源不存在语义）。

        返回 (project, project_param)，调用方判定：
        - ``project_param and project is None``：404 已由本助手发送，调用方
          直接 return 终止处理；
        - ``project is None``（缺参）：用户级作用域；
        - 其余：project 为有效项目 dict（exists 已核验）。
        （与 _project_query_or_error 的区别：后者缺参即 400，二态返回；
        config 端点缺参是合法用户级作用域，须三态，故独立成助手。）
        """
        project_param = query.get("project", [None])[0]
        project = self._project_from_query(query) if project_param else None
        if project_param and (project is None or not project.get("exists")):
            self._error(404, "project not found")
            return None, project_param
        return project, project_param


    def _resolve_project_or_400(self, path: str, prefix: str, require_exists: bool = True):
        """从 /api/projects/<name>[/start|/stop|/restart|/install-hosting] 或
        /api/projects/<name> 解析项目名。

        路径可能带动作后缀，先剥离再按项目名匹配。
        项目不存在（不在监控列表）返回 None；require_exists 时目录不存在也返回 None，
        调用方发 400。删除接口传 require_exists=False 以支持移除缺失项目。
        """
        if not path.startswith(prefix):
            return None
        name = urllib.parse.unquote(path[len(prefix) :])
        # 剥离可能的动作后缀（/start、/stop、/restart、/install-hosting）
        for suffix in ("/start", "/stop", "/restart", "/install-hosting"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        if not name:
            return None
        project = self.server.project_by_name(name)
        if project is None or (require_exists and not project.get("exists")):
            return None
        return project


    def _api_project_lifecycle(self, action: str, path: str, query: dict):
        """POST /api/projects/<name>/start|stop|restart|install-hosting。成功广播 refresh。

        restart 走 supervisor 优雅重启协议（写 .fenix/restart_request，与
        hook restart-daemon 同构）：daemon 自行排水退出后由 supervisor 拉起，
        dashboard 进程不直接杀/拉 daemon。fix-supervisor-hosting-chain 5.2：
        restart 前校验托管态，unmanaged（裸 daemon）时拒绝——写信号无人消费
        会静默滞留，MUST NOT 视作成功。

        install-hosting（5.2）：对 unmanaged 项目执行「停止裸 daemon → 经
        supervisor 启动」转入 managed；对 managed 幂等返回已托管（不重启）；
        对 stopped 等价于启动。复用 stop_daemon/start_daemon，不绕过它们
        直接操作进程或 tmux。

        并发串行（fix-supervisor-hosting-chain 验证修复 BUG-01）：同一项目的
        全部生命周期动作经 .fenix/lifecycle.lock 串行——验证实证并发的
        install/stop 互踩会让一路的 SIGKILL 兜底误杀另一路刚拉起的 supervisor，
        致托管永远无法成立。锁超时返回可读错误，不挂死 HTTP 线程。
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3 缝隙命名空间延迟解析
        project = self._resolve_project_or_400(path, "/api/projects/")
        if project is None:
            self._error(400, "项目不存在或未监控", key="error.project_not_monitored")
            return
        with _server_mod._project_lifecycle_lock(project["path"]) as _acquired:
            if not _acquired:
                self._json({"ok": False, "error": "该项目正有另一启停操作进行中，请稍后重试"})
                return
            self._run_project_lifecycle_locked(action, project)



    def _run_project_lifecycle_locked(self, action: str, project: dict):
        """_api_project_lifecycle 的锁内实现（调用方已持有项目生命周期锁）。"""
        from core.dashboard import server as _server_mod  # noqa: E402 — D3 缝隙命名空间延迟解析
        try:
            if action == "start":
                result = _server_mod.start_daemon(project["path"])
            elif action == "stop":
                result = _server_mod.stop_daemon(project["path"])
            elif action == "install-hosting":
                result = self._install_hosting_locked(project)
            elif action == "restart":
                # 消费方校验（D8 同源）：unmanaged = 进程在跑但无 supervisor，
                # restart_request 无人消费；拒绝而非写信号后静默滞留。
                # 探测异常（导入失败等）同样不放行：降级 stopped 会绕过校验，
                # 对实际 unmanaged 的 daemon 谎报成功——按 unmanaged 同样拒绝
                try:
                    from core.fenix_session import hosting_state as _hosting_state

                    hosting = _hosting_state(project["path"])
                except Exception:
                    hosting = "unmanaged"
                if hosting == "unmanaged":
                    result = {
                        "ok": False,
                        "error": (
                            "本项目 daemon 未受 supervisor 托管，重启请求"
                            "不会被消费。经 Dashboard 项目页「安装托管」"
                            "或 /fenix-setup 恢复 supervisor 托管后重试"
                        ),
                    }
                elif hosting != "managed":
                    # item 01ce76f667c2：stopped（daemon 未运行）同样拒绝，
                    # 与同族信号端点（hosting_guard._guard_hosting_state 的
                    # 400「daemon 未运行」）口径一致——冷启动时已在盘的
                    # restart_request 会在下次拉起后被立即消费成一次用户
                    # 并未请求的排水重启，滞留超时还会触发 admin 升级误报。
                    result = {"ok": False, "error": "daemon 未运行，请先启动 daemon"}
                else:
                    req_path = Path(project["path"]) / ".fenix" / "restart_request"
                    try:
                        req_path.parent.mkdir(parents=True, exist_ok=True)
                        req_path.touch()
                        # item 9cb06db5b428：不带 requested 键——成功响应只转发
                        # ok/session/already/was_running，自造该键到不了客户端
                        # （前端 restartProjectDaemon 类型也只有 {ok, error}）。
                        result = {"ok": True, "error": None, "session": None}
                    except OSError as e:
                        # 不外泄裸异常文本（code-review item 18e71e70c018）：str(e)
                        # 可能携带 .fenix/restart_request 完整路径与 errno 细节，
                        # 客户端收固定文案，详情经服务端日志留痕（同外层 except 口径）。
                        logger.warning(
                            "写入 restart_request 失败（project=%s）: %s: %s",
                            project["name"],
                            type(e).__name__,
                            e,
                        )
                        result = {"ok": False, "error": "写入 restart_request 失败"}
            else:
                # item 9340641988bd：显式拒绝未知动作，不再裸 else 兜底为
                # restart——路由派发面（base.py 路由表）新增动作而本分发
                # 漏改时，静默写 restart_request 会触发 daemon 排水重启，
                # 故障表现与根因相距很远；两侧失同步在此显式失败可观测。
                result = {"ok": False, "error": f"未知动作 {action}"}
        except Exception as e:  # 环境异常（tmux 不可用等）→ 返回错误对象，不 500
            # 不外泄裸异常文本（code-review item 2a32ba26780c）：环境异常的
            # str(e) 可能携带内部路径/tmux 错误细节，与 _api_project_describe
            # 的泛化文案策略同款——细节降级经服务端日志留痕，客户端收固定文案。
            logger.warning(
                "项目生命周期操作异常（action=%s project=%s）: %s: %s",
                action,
                project["name"],
                type(e).__name__,
                e,
            )
            self._json({"ok": False, "error": "操作失败"})
            return
        if not result.get("ok"):
            if action in ("start", "stop"):
                # 返回值分支同款降级（code-review item 48251584dbe5）：启停函数
                # 返回的 error 内嵌裸 OSError 原文与绝对路径（如 f"写 .fenix/stop
                # 失败: {e}"、tmux stderr），与本文件 _install_hosting_locked /
                # _api_project_delete 的泛化策略对齐——客户端收按动作区分的固定
                # 文案，细节经服务端日志留痕。install-hosting/restart/未知动作
                # 的 error 均为本文件内自造的固定文案（restart 未托管指引须原样
                # 达客户端），维持透传。
                logger.warning(
                    "%s daemon 失败（project=%s）: %s",
                    "启动" if action == "start" else "停止",
                    project["name"],
                    result.get("error", "未知错误"),
                )
                self._json(
                    {
                        "ok": False,
                        "error": (
                            "启动 daemon 失败" if action == "start" else "停止 daemon 失败"
                        ),
                    }
                )
            else:
                self._json({"ok": False, "error": result.get("error", "未知错误")})
            return
        # 成功：广播 refresh，概览在自动刷新周期内跟随更新 daemon 状态
        try:
            self.server.sse_hub.broadcast({"type": "refresh"})
        except Exception as e:
            # 广播失败留痕（code-review item a1a8d368e884）：对齐 alert_routes
            # 95ab3853f55d 口径——裸 `except: pass` 把（含编程错误的）一切失败
            # 静默吞掉，持续失败的广播无迹可查。降级 WARNING 不阻断已成功的启停。
            logger.warning("SSE 广播失败（操作已成功，概览可能滞后）: %s", e)
        self._json(
            {
                "ok": True,
                "session": result.get("session"),
                "already": result.get("already", False),
                "was_running": result.get("was_running", False),
            }
        )



    def _install_hosting_locked(self, project: dict) -> dict:
        """安装 supervisor 托管：停止裸 daemon → 经 supervisor 启动。

        非 HTTP 端点（原 _api_ 前缀为独立端点时代残留，code-review item
        efe9b726c60b）：返回 dict 由 _run_project_lifecycle_locked 的
        install-hosting 分支转发，对外端点是 _api_project_lifecycle。

        fix-supervisor-hosting-chain D6：存量项目（fenix-server、scheduling-
        showcase）的托管修复路径。对 managed 幂等返回已托管（不重启）；对
        stopped 等价于启动；对 unmanaged 停裸 daemon 后经 supervisor 拉起。
        复用 stop_daemon/start_daemon，强制走同一对已被测试覆盖的启停函数，
        不出现第三套启停实现。
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3 缝隙命名空间延迟解析
        try:
            from core.fenix_session import hosting_state as _hosting_state

            hosting = _hosting_state(project["path"])
        except Exception:
            # 探测异常降级 stopped 并继续执行，与 restart 分支（异常→unmanaged
            # 拒绝）的口径有意不同：restart 只写信号交给既有 daemon 消费，误放行
            # 会信号静默滞留却谎报成功；install-hosting 不依赖信号消费方，直接
            # stop_daemon+start_daemon 真实执行安装，成败由启停函数自报，探测
            # 异常时放行不会假成功。本接口还是 restart 错误文案指定的修复入口，
            # fail-closed 会让探测坏掉时修复路径恰好不可用。代价：瞬时异常叠加
            # 实际 managed 时多做一次停/起（短暂中断，终态仍 managed）。
            hosting = "stopped"
        if hosting == "managed":
            # 不带 hosting 键（code-review item 13088c37c22d）：lifecycle 成功
            # 响应只转发 ok/session/already/was_running，前端也不消费本端点
            # 响应体，透传托管态属死数据；托管态以项目列表轮询为准。
            return {"ok": True, "error": None, "already": True}
        # unmanaged / stopped：先停裸 daemon（幂等），再经 supervisor 启动。
        # 返回值分支同款降级（code-review item d46b9929bb4e）：启停函数返回的
        # error 内嵌裸 OSError 原文与绝对路径（如 f"写 .fenix/stop 失败: {e}"、
        # tmux stderr），与本文件 except 分支的泛化策略对齐——客户端收固定
        # 文案，细节经服务端日志留痕。
        stop_result = _server_mod.stop_daemon(project["path"])
        if not stop_result.get("ok"):
            logger.warning(
                "停止裸 daemon 失败（project=%s）: %s",
                project["name"],
                stop_result.get("error", "未知错误"),
            )
            return {"ok": False, "error": "停止裸 daemon 失败"}
        start_result = _server_mod.start_daemon(project["path"])
        if not start_result.get("ok"):
            logger.warning(
                "经 supervisor 启动失败（project=%s）: %s",
                project["name"],
                start_result.get("error", "未知错误"),
            )
            return {"ok": False, "error": "经 supervisor 启动失败"}
        return {"ok": True, "error": None, "already": False}



    def _api_project_delete(self, path: str, query: dict):
        """DELETE /api/projects/<name> —— 软删除：停止 daemon + 写入忽略列表。

        缺失项目（目录已不存在，exists=false）也允许删除：跳过停止 daemon，
        先写入忽略列表再从监控列表移除（code-review item d9d96f508c57）。
        """
        from core.dashboard import server as _server_mod  # noqa: E402 — D3 缝隙命名空间延迟解析
        project = self._resolve_project_or_400(path, "/api/projects/", require_exists=False)
        if project is None:
            self._error(400, "项目不存在或未监控", key="error.project_not_monitored")
            return
        # 与启停动作共享生命周期锁：delete 内含 stop_daemon + 注册表移除/忽略
        # 写入，并发 install/stop 时不得绕过串行（fix-supervisor-hosting-chain
        # 验证修复）。移除与忽略写入同置锁内（code-review item d66d3a9f717a）：
        # 若留在锁外，等待同一把锁的 start/install-hosting 会在删除方释放锁后、
        # 忽略写入前抢锁拉起 daemon，删除方随后照常注销+忽略并返回 ok——最终
        # 留下一个对 dashboard 不可见、不再被监控的孤儿 daemon。缺失项目（目录
        # 已不存在）无 daemon 可停，走 nullcontext 跳过锁：锁实现会在缺失目录
        # 创建 .fenix/，不得为已删项目复活目录。
        errors = []
        exists = bool(project.get("exists"))
        lock_cm = (
            _server_mod._project_lifecycle_lock(project["path"])
            if exists
            else contextlib.nullcontext(True)
        )
        with lock_cm as _acquired:
            if not _acquired:
                self._json({"ok": False, "error": "该项目正有另一启停操作进行中，请稍后重试"})
                return
            if exists:
                try:
                    stop_result = _server_mod.stop_daemon(project["path"])
                    if not stop_result.get("ok"):
                        # 返回值分支同款降级（code-review item d46b9929bb4e）：
                        # stop_daemon 返回的 error 内嵌裸异常原文与绝对路径，
                        # 客户端收固定文案，细节经服务端日志留痕。
                        logger.warning(
                            "停止 daemon 失败（project=%s）: %s",
                            project["name"],
                            stop_result.get("error", "未知错误"),
                        )
                        errors.append("停止 daemon 失败")
                except Exception as e:
                    # 不外泄裸异常文本（code-review item 1825f4bcd251）：str(e)
                    # 可能携带内部路径/命令/errno 细节，客户端收固定文案，
                    # 详情经服务端日志留痕（同 _run_project_lifecycle_locked 口径）。
                    logger.warning(
                        "停止 daemon 异常（project=%s）: %s: %s",
                        project["name"],
                        type(e).__name__,
                        e,
                    )
                    errors.append("停止 daemon 失败")
                if errors:
                    self._json({"ok": False, "error": "；".join(errors)})
                    return
            # 2) 写入忽略列表 + 移除显式注册项（忽略优先：先忽略后移除，
            # code-review item d9d96f508c57——add_ignored 幂等且失败时项目
            # 仍在监控列表、状态未变，本次请求可 meaningful 重试；若先移除
            # 后忽略，忽略写入失败会留下「已注销未忽略」中间态，重试即
            # 400「项目不存在或未监控」，只能等发现扫描扫回后再删）。
            try:
                add_result = self.server.registry.add_ignored(project["path"])
                if not add_result[0]:
                    # 返回值分支同款降级（code-review item d46b9929bb4e）：
                    # registry 的 load/save error 内嵌裸异常原文与绝对路径，
                    # 客户端收固定文案，细节经服务端日志留痕。
                    logger.warning(
                        "写入忽略列表失败（path=%s）: %s",
                        project["path"],
                        add_result[1],
                    )
                    errors.append("写入忽略列表失败")
            except Exception as e:
                # 不外泄裸异常文本（code-review item 1825f4bcd251）：同停止 daemon
                # 分支，客户端收固定文案，异常详情经服务端日志留痕。
                logger.warning(
                    "写入忽略列表异常（path=%s）: %s: %s",
                    project["path"],
                    type(e).__name__,
                    e,
                )
                errors.append("写入忽略列表失败")
            if errors:
                # 忽略写入失败即中止（d9d96f508c57）：项目尚未移出监控列表，
                # 客户端直接重试即可，不产生「已注销未忽略」中间态。
                self._json({"ok": False, "error": "；".join(errors)})
                return
            try:
                self.server.registry.remove_project(project["path"])
            except Exception as e:
                # 移除失败留痕（code-review item de01de91d3a7）：忽略优先语义下
                # 不阻断删除，但项目可能残留于显式注册列表，须可追查。
                logger.warning(
                    "移除显式注册项失败（path=%s）: %s: %s",
                    project["path"],
                    type(e).__name__,
                    e,
                )
        # 成功：清理 describe 互斥锁注册表（code-review item fcca0c5efd45），
        # 已删项目名的锁条目不再随项目增删残留。整段持 _DESCRIBE_LOCKS_GUARD
        # 完成 get/试抢/pop，不被并发 setdefault 插入；非阻塞试抢到手说明无
        # 在途 describe 持有或排队等待，弹出安全，不从在途请求脚下 pop。试抢
        # 失败则跳过清理（该次请求 finally 释放后条目留待同名片再次删除时回收）。
        # 项目此刻已移出 registry，新 describe 在 _project_from_query 即被 400
        # 拦截，不会再 setdefault 同名条目。
        with _DESCRIBE_LOCKS_GUARD:
            describe_lock = _DESCRIBE_LOCKS.get(project["name"])
            if describe_lock is not None and describe_lock.acquire(blocking=False):
                describe_lock.release()
                del _DESCRIBE_LOCKS[project["name"]]
        # 成功：失效 projects() 缓存（settle 后首次 /api/overview 立即反映真值，
        # 否则 TTL 内的旧缓存让已删项目「消失→重现→10s 后再消失」），再广播 refresh
        try:
            self.server.invalidate_projects_cache()
        except Exception as e:
            # 缓存失效失败留痕（code-review item a1a8d368e884）：不阻断已完成的
            # 删除，旧缓存最长残留一个 TTL，须可追查。
            logger.warning("失效 projects 缓存失败（项目已删除）: %s", e)
        try:
            self.server.sse_hub.broadcast({"type": "refresh"})
        except Exception as e:
            # 广播失败留痕（code-review item a1a8d368e884），同 alert_routes
            # 95ab3853f55d 口径，不阻断已完成的删除。
            logger.warning("SSE 广播失败（项目已删除，概览可能滞后）: %s", e)
        self._json({"ok": True, "path": project["path"]})

    # ── 项目简介生成端点 ────────────────────────────────────────



    def _api_project_describe(self, query):
        """POST /api/project/describe?project=<name>

        由后端调用 headless claude CLI 生成项目简介（project-description-bilingual：
        一次 spawn 产出中英双语）。
        - 读项目根 README.md（≤8KB 截断，缺失时改读 package.json/pyproject.toml 前 4KB）
        - 拼双语指令 prompt（要求只输出 {"zh","en"} JSON 对象）
        - run_one_shot：claude -p <prompt>（argv 传输），cwd=项目根，timeout=120
        - 解析见 _parse_bilingual_description：JSON 三候选 → 行标签 → 整段当中文
        - 成功经 write_config 落盘返回 {ok, description, description_en}（回包为
          落盘后的生效值：生成缺某语言时该语言保留既有值，不静默清空）
        - 非零退出/超时/空输出返回 {error} 且不改 config；执行失败文案经消息目录
          按请求 Accept-Language 展开（无头回退 zh）

        错误契约（code-review item 1063825b9910）：本端点两种错误约定并存
        为有意设计——project 校验失败走 _error(400/404) 状态码；执行失败
        （超时/CLI 失败/写配置失败）走 HTTP 200 + {error} 字典。前端
        regenerateProjectDescription 统一按 result.ok/.error 分支（4xx 会被
        request 层抛异常、反而破坏现约），故执行失败不改用 _error。
        """
        # [fenix-ignore:c6597d26ac7c] 400/404 双档口径是被
        # tests/test_dashboard_api.py::TestProjectDescribeAPI 钉死的既有契约：
        # registry 未知（笔误/已删）→ 400 "unknown project"，已注册但目录
        # 缺失 → 404 "project not found"。与共用助手 _project_query_or_error
        # 的统一口径（未知/不存在一律 404）差异系有意保留，改用共用助手会
        # 破坏 test_describe_unknown_project_returns_400。
        # 缺参先判（code-review item e98f750f2df9，文案口径对齐
        # _project_query_or_error）：缺参（前端漏拼 query）与名字笔误共用
        # "unknown project" 无法区分排查方向；状态码仍 400，不动上方
        # c6597d26ac7c 钉住的双档契约
        name = query.get("project", [None])[0]
        if not name:
            # add-framework-i18n-zh-en：文案经消息目录（code-review item
            # 4df8620b3280，key/context 用法对齐 _project_query_or_error 同
            # 语义分支）；400 状态码与下方 unknown project 分档契约
            # （c6597d26ac7c）不变
            self._error(
                400,
                "缺少 project 参数（项目简介生成为项目级文件）",
                key="error.project_missing_context",
                context="项目简介生成",
            )
            return
        project = self._project_from_query(query)
        if project is None:
            self._error(400, "unknown project")
            return
        if not project.get("exists"):
            self._error(404, "project not found")
            return

        # 同项目互斥去重（code-review item 9c8e2c44f682）：避免并发重复点击
        # 叠加占用 HTTP 请求槽。非阻塞抢锁，已被同项目在途请求持有则立即返回
        # （与执行失败同款契约：HTTP 200 + {error}，前端按 result.error 分支）。
        # 跨项目总量闸（code-review item 35f020e244eb，见模块级定义处）先于
        # 单项目锁获取：两者均非阻塞 try-acquire、任一失败立即返回，不存在
        # 循环等待面，无死锁；释放逆序（先单项目锁后总量闸，见下方 finally）。
        # 先总量闸还使注定被拒的请求不再向 _DESCRIBE_LOCKS setdefault 新条目。
        if not _try_acquire_describe_slot():
            self._json({"error": t("error.describe_busy", _i18n_locale(self))})
            return
        with _DESCRIBE_LOCKS_GUARD:
            describe_lock = _DESCRIBE_LOCKS.setdefault(project["name"], threading.Lock())
        if not describe_lock.acquire(blocking=False):
            # 同项目在途：归还刚占的总量名额再返回，保持 200+{error} 契约
            _release_describe_slot()
            self._json({"error": t("error.describe_in_progress", _i18n_locale(self))})
            return
        try:
            proot = Path(project["path"])
            # 读取项目文件内容
            content = ""
            try:
                # exists() 探测也纳入守卫（code-review item 5329479ac63b）：
                # pathlib 仅吞 ENOENT 族，exists() 遇 EACCES/EIO 直接上抛，
                # 此前裸探测穿出无 except 的 try（仅 finally 释放锁）后被派发
                # 层通用兜底转成不透明 500，破坏本端点「执行失败走 HTTP 200 +
                # {error}」契约（4xx/5xx 会被前端 request 层抛异常）。同族
                # 先例：settings_routes._read_project_doc 的 item 185956449849
                # 守卫（彼处为 GET 端点走 _error(500)，本端点按自身契约回
                # {error}）。
                readme_path = proot / "README.md"
                if readme_path.exists():
                    try:
                        # open+f.read 只读取截断上限量（item 4ce0bd6b84e2）：
                        # read_bytes() 会先把整个文件载入内存再切片，异常超大
                        # README（误提交的日志/数据文件）造成 HTTP 线程内存尖峰。
                        with readme_path.open("rb") as f:
                            raw = f.read(8192)  # ≤8KB 截断
                        # errors="replace" 按设计吞掉坏字节、不会抛
                        # UnicodeDecodeError（code-review item 61f4c7a973a6），
                        # 只守卫读取失败的 OSError。
                        content = raw.decode("utf-8", errors="replace")
                    except OSError:
                        content = ""
                else:
                    # 缺失时改读 package.json/pyproject.toml 前 4KB
                    for fallback in ["package.json", "pyproject.toml"]:
                        fallback_path = proot / fallback
                        if fallback_path.exists():
                            try:
                                # 同上：只读上限量，不整文件载入后再切片
                                with fallback_path.open("rb") as f:
                                    raw = f.read(4096)  # 前 4KB
                                # 同上：errors="replace" 不会抛
                                # UnicodeDecodeError（code-review item
                                # 61f4c7a973a6），只守卫 OSError。
                                content = raw.decode("utf-8", errors="replace")
                                break
                            except OSError:
                                continue
            except OSError as e:
                # 不外泄裸异常文本（code-review item 2a32ba26780c 同款策略）：
                # str(e) 可能携带内部路径与 errno 细节，详情经服务端日志留痕
                # （此处补上此前缺失的项目语境），客户端收固定文案。
                logger.warning(
                    "读取项目说明文件异常（project=%s）: %s: %s",
                    project["name"],
                    type(e).__name__,
                    e,
                )
                self._json({"error": t("error.describe_read_failed", _i18n_locale(self))})
                return

            # 拼双语指令 prompt（构造单源 _build_describe_prompt，必须携带项目名
            # 与路径——README 主题重叠的项目若无项目身份信息会生成彼此的简介）
            # [fenix-ignore:c43d75c419ec] 本调用点不带 bypassPermissions（异于 knowledge.py/regression_routes 同族），写入类工具默认被拒，输出仅落 description 展示字段，注入面影响有限，维持现约。
            prompt = _build_describe_prompt(project["name"], proot, content)

            # 调用 headless claude CLI——经 harness one_shot 收编（add-harness-
            # adapter-layer 4.1）：argv 传 prompt（prompt_transport=ARGV，紧随
            # -p 的现状形态）、output_format=None（不带 --output-format）、不带
            # permission-mode、clean env 口径（item 0ea03763257b，见模块头注释）、
            # 显式 utf-8/replace 解码（item ee8f460deb54）与非交互 DEVNULL stdin
            # 全部是 SpawnRequest/SpawnSpec 字段；命令构造唯一入口在
            # claude_adapter.build_spawn_spec。
            # [fenix-ignore:c43d75c419ec] 本调用点不带 bypassPermissions（异于
            # knowledge.py/regression_routes 同族），写入类工具默认被拒，输出仅落
            # description 展示字段，注入面影响有限，维持现约。
            # 有意偏差：start_new_session=True（subprocess.run 现状无独立进程组）
            # ——超时收割随之从「杀单进程」升级为「杀整组」，方向更安全，且与其余
            # 四个一次性 spawn 点同构。
            try:
                result = run_one_shot(
                    ClaudeAdapter(),
                    SpawnRequest(
                        prompt,
                        cwd=str(proot),
                        prompt_transport=PROMPT_TRANSPORT_ARGV,
                        output_format=None,
                        env_mode=ENV_MODE_CLEAN,
                    ),
                    timeout=120,
                )
            except Exception as e:
                # 不外泄裸异常文本（code-review item 0936be83135a）：str(e) 可能
                # 携带内部路径/命令细节，与 code_review_routes 的泛化文案策略同款
                # ——细节降级经服务端日志留痕，客户端收通用消息。OneShotCommunicateError
                # 包装的通信期异常解包 original 留真实异常名。
                orig = getattr(e, "original", e)
                logger.warning(
                    "调用 claude CLI 异常（project=%s）: %s: %s",
                    project["name"],
                    type(orig).__name__,
                    orig,
                )
                self._json({"error": t("error.describe_cli_failed", _i18n_locale(self))})
                return

            # 检查返回结果
            if result.timed_out:
                # 超时收割（one_shot 内已完成两段式进程组清场）
                self._json({"error": t("error.describe_timeout", _i18n_locale(self))})
                return
            if result.returncode != 0:
                logger.warning(
                    "claude CLI 非零退出码（project=%s）: %s",
                    project["name"],
                    result.returncode,
                )
                self._json({"error": t("error.describe_cli_failed", _i18n_locale(self))})
                return

            description, description_en = _parse_bilingual_description(result.stdout)
            if not description and not description_en:
                self._json({"error": t("error.describe_empty", _i18n_locale(self))})
                return

            # 落盘前长度截断（code-review item 654753a47272；两种语言各自独立
            # 截断，口径与说明见 _truncate_description）
            description = _truncate_description(description, project["name"], "description")
            description_en = _truncate_description(description_en, project["name"], "description_en")

            # 生成缺某语言（LLM 只回了中文的纯文本回退形态）时该语言保留既有值
            # ——宁保留旧值不静默清空；回包携落盘后的生效值，前端据此回填草稿
            # 并以同值二次保存（幂等）。读侧异常视图 description* 恒为空串。
            existing = dashboard_data.read_effective_config(proot)
            final_zh = description or str(existing.get("description") or "")
            final_en = description_en or str(existing.get("description_en") or "")
            patch = {}
            if description:
                patch["description"] = description
            if description_en:
                patch["description_en"] = description_en

            # 写入配置（patch 只携非空语言键：既有值的语言不被触碰）
            write_result = dashboard_data.write_config(proot, patch, scope="project")
            if not write_result["ok"]:
                # 不外泄裸异常文本：write_result['error'] 可能内嵌 OSError/
                # YAMLError 原文（含服务端绝对路径/errno 细节），与同文件其余
                # 异常分支的泛化文案策略同款——细节降级经服务端日志留痕。
                logger.warning(
                    "配置写入失败（project=%s）: %s",
                    project["name"],
                    write_result.get("error", "未知错误"),
                )
                self._json({"error": t("error.describe_write_failed", _i18n_locale(self))})
                return

            self._json({"ok": True, "description": final_zh, "description_en": final_en})
        finally:
            # 逆序释放（先单项目锁后总量闸），与获取顺序镜像
            describe_lock.release()
            _release_describe_slot()


    def _project_from_query(self, query):
        name = query.get("project", [None])[0]
        if not name:
            return None
        return self.server.project_by_name(name)


