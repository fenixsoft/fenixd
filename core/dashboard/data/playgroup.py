"""playgroup.py — playgroup 工位只读数据面（add-playgroup-integration 1.1）。

fenixd-playgroup（独立仓，设计真相源 docs/plans/2026-12-02-fenixd-playgroup.md）
交付的 Windows 测试工位在 dashboard 侧的只读探测与操作日志读取层。

解耦硬约束（design D5）：本模块只被 dashboard playgroup 路由
（core/dashboard/routes/playgroup_routes.py）消费；fenix 核心车道（daemon/
派发/验证/实现）MUST NOT import 本模块——边界由
tests/test_core_playgroup_decoupling_guard.py 守卫固化。playgroup 缺席的
机器上本模块全部函数安全返回未安装语义，不抛错、不告警、不重试。

外部契约（只读消费，MUST NOT 修改对方仓任何文件）：
- ``~/.fenix-playgroup/registry.json``（0600）— 工位 manifest；
- ``python3 -m playgroup describe --json``（cwd=/root/fenixd-playgroup）—
  manifest + 活性校验（fenix 探测面）；
- ``~/.fenix-playgroup/logs/<endpoint>.jsonl`` — 操作日志（纯只读尾读）。

未安装语义统一（design D1）：registry 缺失/不可解析、describe 子进程失败/
超时、describe 返回 ``installed:false`` 三类命中任意一条，一律映射为
``installed:false`` 空载荷（HTTP 层 200），不区分具体原因。
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

# describe 子进程超时（design D1；提额后 30s，依据见下）；超时即按未安装处理，不重试
DESCRIBE_TIMEOUT_SECONDS = 30.0
# 30s 预算依据（round 11 实证）：describe 默认深探测对每个不可达端点付
# ~3s TCP 超时（playgroup/endpoint.py tcp_probe timeout=3.0），physical 与
# img-verify 同时不可达时叠加 5.6s，5.0 旧预算必超 → 探测面整体折叠为
# installed:false → 集成验证轮误判「工位未安装」、面板误显未安装。
# 最坏面（3 端点全超时）≈ 10s，30s 留足裕度且仍受 60s TTL 缓存兜底。
# 探测结果进程内缓存 TTL（design D1：避免每次面板渲染 spawn 子进程）
CACHE_TTL_SECONDS = 60.0
# 日志尾读默认条数（design D4：尾部最近 50 条，倒序）
DEFAULT_LOG_TAIL_LIMIT = 50
# 日志尾读窗口字节上限：JSONL 为操作流水（单行 KB 级），2MB 窗口足以覆盖
# 默认 50 条 + 大量坏行扫描余量，同时为超大历史文件兜住内存与读取耗时
_LOG_TAIL_WINDOW_BYTES = 2 * 1024 * 1024
# 日志条目字段截断上限（载荷卫生）：JSONL 的 args/result 可能携带大段命令
# 输出（常为 list/dict，超限时先序列化为字符串再截断）；时间线只做摘要展示，
# 原文完整性由 JSONL 文件本体承担（只读不动）
_LOG_FIELD_TRUNC = 600
# 日志条目透传字段白名单：JSONL 由对方仓写入，未来新增字段（可能含敏感面）
# 不自动透传进 dashboard API
_LOG_ENTRY_FIELDS = ("ts", "command", "endpoint", "args", "result", "duration_ms", "outcome")

# fenixd-playgroup 仓检出位置（describe 的运行 cwd；只读消费既有 CLI 契约）
DEFAULT_PLAYGROUP_REPO_DIR = "/root/fenixd-playgroup"


def _resolve_playgroup_home(home) -> Path:
    """playgroup 家目录（``~/.fenix-playgroup``）；注入参数供测试隔离。"""
    if home is not None:
        return Path(home)
    return Path.home() / ".fenix-playgroup"


def read_registry(registry_path=None, home=None) -> "dict | None":
    """读 registry.json，返回解析后的 dict；缺失/不可读/不可解析 → None。

    探测双面之一（design D1）：None 即「registry 面未命中」。文件缺失是最
    常见形态（playgroup 未安装机器），OSError 一律吞掉返回 None。
    """
    if registry_path is not None:
        p = Path(registry_path)
    else:
        p = _resolve_playgroup_home(home) / "registry.json"
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # UnicodeDecodeError 是 ValueError 子类而非 OSError：registry 被
        # 手工损坏/编码错误时同样按「registry 面未命中」返回 None，不上抛
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def describe_playgroup(repo_dir=None, timeout=DESCRIBE_TIMEOUT_SECONDS) -> "dict | None":
    """跑 ``python3 -m playgroup describe --json``，成功返回 dict，失败 → None。

    探测双面之二（design D1）：子进程超时、非零退出、stdout 非 JSON、
    顶层非 dict、playgroup 代码不存在（OSError）等一切失败统一返回 None，
    与 registry 面未命中同语义（未安装），不做区分、不重试。
    """
    cwd = str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "playgroup", "describe", "--json"],
            cwd=cwd,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _not_installed_payload() -> dict:
    """未安装语义的统一空载荷（HTTP 层恒 200，spec「API 路由契约」）。"""
    return {
        "installed": False,
        "playgroup_version": None,
        "capabilities": None,
        "endpoints": [],
    }


# ── 探测汇总 + 进程内 TTL 缓存（design D1）────────────────────────────

# 仅缺省探测路径（home/repo_dir 均未注入）的结果进缓存；注入形态（测试隔离）
# 直连不缓存，避免测试间经模块级缓存串扰。
_SUMMARY_CACHE: dict = {"ts": 0.0, "payload": None, "key": None}
_CACHE_LOCK = threading.Lock()


def reset_playgroup_cache() -> None:
    """清空进程内探测缓存（测试隔离与部署热重载用；幂等）。"""
    with _CACHE_LOCK:
        _SUMMARY_CACHE["ts"] = 0.0
        _SUMMARY_CACHE["payload"] = None
        _SUMMARY_CACHE["key"] = None


# 端点形态 → 实况类型（add-iv-workstation-flavors）：有 viewer 时
# windows / android 走 noVNC（vnc），windows-ssh / linux-ssh 走只读终端页
# （terminal）；未知/缺字段按 windows（vnc）。
_TERMINAL_FLAVORS = ("windows-ssh", "linux-ssh")


def _public_endpoint(ep: object) -> "dict | None":
    """registry/describe 端点条目 → dashboard API 公开字段白名单。

    registry 原文含 SSH host/port/user 与 creds_file/creds_key 引用，一律
    不透出（dashboard 经 frp 对公网可见，凭据面只留在对方仓 0600 文件内）。
    viewer 只透可用布尔不透 URL：前端 iframe 走同源反代路径（design D3），
    无需知道 127.0.0.1 真实端口。

    形态字段（add-iv-workstation-flavors）：``flavor`` 缺字段按 windows；
    ``viewer_kind`` 由 flavor + 是否有 viewer 推导（vnc | terminal | null），
    前端页签/文案只消费该单点，不重复推导；``terminal_available`` 独立表示
    端点登记了 ``terminal`` 字段（终端页地址仍由 viewer 承载）。
    """
    if not isinstance(ep, dict):
        return None
    viewer = ep.get("viewer")
    flavor = str(ep.get("flavor") or "windows")
    if not viewer:
        viewer_kind = None
    elif flavor in _TERMINAL_FLAVORS:
        viewer_kind = "terminal"
    else:
        viewer_kind = "vnc"
    return {
        "id": str(ep.get("id") or ""),
        "kind": str(ep.get("kind") or ""),
        "health": str(ep.get("health") or "unknown"),
        "viewer_available": bool(viewer),
        "driver_daemon": ep.get("driver_daemon") is True,
        "flavor": flavor,
        "viewer_kind": viewer_kind,
        "terminal_available": bool(ep.get("terminal")),
    }


def _build_summary_payload(registry: dict, describe: dict) -> dict:
    """registry + describe 双面命中后组装公开载荷（白名单字段单点）。"""
    caps = describe.get("capabilities")
    capabilities = None
    if isinstance(caps, dict):
        capabilities = {str(k): bool(v) for k, v in caps.items()}
    # 形态字段可能只登记在 registry 原文（describe 端点条目未必透传）：
    # 按 id 合并 flavor / terminal 兜底（describe 已有值优先，不覆盖）
    registry_eps: dict = {}
    for rep in registry.get("endpoints") or []:
        if isinstance(rep, dict) and rep.get("id"):
            registry_eps[str(rep["id"])] = rep
    endpoints = []
    for ep in describe.get("endpoints") or []:
        if isinstance(ep, dict):
            rep = registry_eps.get(str(ep.get("id") or ""))
            if isinstance(rep, dict):
                enriched = dict(ep)
                for key in ("flavor", "terminal"):
                    if enriched.get(key) is None and rep.get(key) is not None:
                        enriched[key] = rep[key]
                ep = enriched
        pub = _public_endpoint(ep)
        if pub is not None and pub["id"]:
            endpoints.append(pub)
    return {
        "installed": True,
        "playgroup_version": (
            str(describe["playgroup_version"])
            if describe.get("playgroup_version") is not None
            else None
        ),
        "capabilities": capabilities,
        "endpoints": endpoints,
    }


def get_playgroup_summary(home=None, repo_dir=None, force=False) -> dict:
    """playgroup 探测汇总（双面探测 + TTL 60s 进程内缓存，design D1）。

    返回::

        {"installed": bool, "playgroup_version": str|None,
         "capabilities": dict|None,
         "endpoints": [{"id","kind","health","viewer_available","driver_daemon",
                        "flavor","viewer_kind","terminal_available"}]}
        （endpoints 字段清单以 _public_endpoint 白名单为单源）

    未安装语义统一：registry 缺失/不可解析、describe 失败/超时/installed:false
    任一命中 → ``installed:false`` 空载荷。registry 面未命中时**跳过子进程**
    （文件都不在必然未安装，缺席机器零 spawn——测试环境与生产缺席机器的
    快速路径）。注入 home/repo_dir 的调用（测试隔离）绕过缓存直连。
    ``force=True`` 无视 TTL 强制重探（测试用）。
    """
    cacheable = home is None and repo_dir is None
    cache_key = None if not cacheable else "default"
    if cacheable and not force:
        with _CACHE_LOCK:
            hit = (
                _SUMMARY_CACHE["payload"] is not None
                and _SUMMARY_CACHE["key"] == cache_key
                and (time.monotonic() - _SUMMARY_CACHE["ts"]) < CACHE_TTL_SECONDS
            )
            if hit:
                return _SUMMARY_CACHE["payload"]
    payload = _probe_summary(home=home, repo_dir=repo_dir)
    if cacheable:
        with _CACHE_LOCK:
            _SUMMARY_CACHE["ts"] = time.monotonic()
            _SUMMARY_CACHE["payload"] = payload
            _SUMMARY_CACHE["key"] = cache_key
    return payload


def _probe_summary(home=None, repo_dir=None) -> dict:
    """双面探测本体（无缓存）：registry 面 → describe 面 → 组装载荷。

    探测链任何意外异常（含注入/桩函数上抛的 TimeoutExpired 等）一律折叠为
    未安装语义——本函数是「playgroup 侧故障 MUST NOT 5xx」契约的数据层兜底。
    """
    try:
        registry = read_registry(home=home)
        if registry is None:
            return _not_installed_payload()
        describe = describe_playgroup(repo_dir=repo_dir)
        if describe is None or describe.get("installed") is not True:
            # describe 超时/失败/installed:false 与 registry 缺失同语义（design D1）
            return _not_installed_payload()
        return _build_summary_payload(registry, describe)
    except Exception:  # noqa: BLE001 — 探测面故障一律未安装语义，不上抛
        return _not_installed_payload()


# ── viewer 反代目标解析（design D3，SSRF 白名单源）────────────────────

def get_viewer_target(endpoint: str, home=None) -> "dict | None":
    """返回 registry **登记**的 viewer 反代目标；未登记/无 viewer → None。

    返回::

        {"scheme": "http"|"https", "host": str, "port": int, "base_path": str}

    SSRF 防线单源（spec「viewer 实况」）：反代只允许转发到 registry 原文
    ``viewer`` 字段登记的地址——本函数是该白名单的唯一解析入口，路由层
    MUST NOT 接受任何用户提供的 host/port。viewer 为 null（物理机端点）、
    endpoint 不在 registry、URL scheme 非 http/https、缺 host 或 URL 本身
    非法（超界/非数字端口、坏 IPv6 等致 urlsplit/port 抛 ValueError）均返回
    None（调用方映射 4xx 拒绝，不建立转发连接）。
    """
    endpoint = str(endpoint or "")
    if not endpoint:
        return None
    registry = read_registry(home=home)
    if registry is None:
        return None
    # endpoints 形态守卫：registry 手工编辑可写入标量真值（true/5 等），
    # 直接迭代抛 TypeError 成 500；与 _public_endpoint 的形态守卫同口径，
    # 非列表一律按未登记处理（None → 调用方 4xx，不 5xx）
    endpoints = registry.get("endpoints")
    if not isinstance(endpoints, list):
        return None
    viewer = None
    for ep in endpoints:
        if isinstance(ep, dict) and str(ep.get("id") or "") == endpoint:
            viewer = ep.get("viewer")
            break
    if not viewer or not isinstance(viewer, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(viewer)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        # registry 手工编辑可写入坏 viewer 原文（超界端口/非数字端口/坏
        # IPv6 等）——与 scheme 非法同口径拒绝（4xx 语义），不上抛致 5xx
        return None
    return {
        "scheme": scheme,
        "host": parsed.hostname,
        "port": port,
        "base_path": parsed.path or "",
    }


# ── JSONL 操作日志尾读（design D4，纯只读）────────────────────────────

def _sanitize_log_entry(entry: dict) -> dict:
    """JSONL 条目 → 白名单字段 + 超长值截断（载荷卫生，见模块头注记）。"""
    out: dict = {}
    for key in _LOG_ENTRY_FIELDS:
        if key not in entry:
            continue
        value = entry[key]
        if isinstance(value, str):
            text = value
        else:
            # 结构化值（args/result 常为 list/dict）序列化后按同一上限测长，
            # 超限才替换为截断串（短值如 duration_ms 保持原类型透传）；
            # 序列化失败兜底 str()
            try:
                text = json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                text = str(value)
        if len(text) > _LOG_FIELD_TRUNC:
            value = text[:_LOG_FIELD_TRUNC] + f"…(+{len(text) - _LOG_FIELD_TRUNC} 字符)"
        out[key] = value
    return out


def read_log_tail(endpoint: str, home=None, limit: int = DEFAULT_LOG_TAIL_LIMIT) -> dict:
    """读 ``<home>/logs/<endpoint>.jsonl`` 尾部最近 ``limit`` 条（最新在前）。

    返回::

        {"endpoint": str, "entries": [...最新在前...],
         "skipped": int, "file_found": bool}

    - 坏行（并发追加截断的半行/非 JSON/顶层非 dict）跳过并计入 ``skipped``，
      不中断收集（spec「坏行容忍」）；
    - 纯只读：不写、不轮转、不截断日志文件（spec「JSONL 操作日志时间线」）；
    - 文件缺失（端点未产生过日志）→ ``file_found: False`` 空载荷（非错误）；
    - 超大文件只读尾部 ``_LOG_TAIL_WINDOW_BYTES`` 窗口，窗口切进的半行丢弃
      且不计入 skipped（那是窗口伪影，不是对方写入的坏行）。
    """
    endpoint = str(endpoint or "")
    empty = {"endpoint": endpoint, "entries": [], "skipped": 0, "file_found": False}
    # 防穿越初筛（路由层还有 charset 白名单 + resolve 归属校验双保险）：
    # 端点名不允许路径分隔符、空字节与相对段字面量
    if (
        not endpoint
        or "/" in endpoint
        or "\\" in endpoint
        or endpoint in (".", "..")
        or "\x00" in endpoint
    ):
        return empty
    logs_dir = _resolve_playgroup_home(home) / "logs"
    p = logs_dir / f"{endpoint}.jsonl"
    try:
        size = p.stat().st_size
    except OSError:
        return empty
    if size == 0:
        return {"endpoint": endpoint, "entries": [], "skipped": 0, "file_found": True}
    window = min(size, _LOG_TAIL_WINDOW_BYTES)
    try:
        with p.open("rb") as f:
            if window < size:
                f.seek(size - window)
            raw = f.read()
    except OSError:
        return empty
    lines = raw.split(b"\n")
    if window < size and lines:
        # 尾窗切中的首行是上半截伪影：整行丢弃、不计 skipped（见 docstring）
        lines = lines[1:]
    entries: list = []
    skipped = 0
    # 从最后一行向前扫（最新在前），collecting 至 limit；坏行计数继续扫描
    for line in reversed(lines):
        if len(entries) >= limit:
            break
        stripped = line.strip()
        if not stripped:
            continue
        try:
            entry = json.loads(stripped.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            # 超深嵌套行 json 解析抛 RecursionError（非 ValueError），同按坏行跳过
            skipped += 1
            continue
        if not isinstance(entry, dict):
            skipped += 1
            continue
        entries.append(_sanitize_log_entry(entry))
    return {
        "endpoint": endpoint,
        "entries": entries,
        "skipped": skipped,
        "file_found": True,
    }
