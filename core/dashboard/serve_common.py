"""serve_common.py — dashboard 探活/端口候选链/CLI 输出助手单源。

fenix-prototype 与 fenix-ui-debug 两个 skill 的 ``*_serve.py`` 地址生成脚本
共用同一批 dashboard 探活与输出助手：端口候选链（``--dashboard-port`` >
``~/.config/fenix-harness/dashboard.yaml`` 顶层 ``port:`` regex 解析 > 8787 默认）、
``/api/projects`` 存活判定、项目注册匹配（realpath 口径）、hint 命令行路径
引用、结构化 JSON 输出与失败退出码。这批助手历史上在两脚本里逐字双份维护
且已现实现漂移（fetch 三态 vs 状态码折叠、shlex import 位置、引用纪律口径
两套并存），本模块下沉为单点（与会话落盘 :mod:`core.dashboard.uidebug_io`
同层），两脚本改 import 单源，漂移面收敛于此。

脚本位置相关的能力（dashboard 入口脚本查找）以 ``repo_root`` 参数化：入口
查找随部署根而变，serve 脚本以各自 ``__file__`` 推导的仓库根传入；本模块
不感知任何脚本自己的位置。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shlex
import urllib.error
import urllib.request
from pathlib import Path

from core.platform import api as pal

DEFAULT_PORT = 8787
PROBE_TIMEOUT = 2.0        # /api/projects 探测窗口
VERIFY_TIMEOUT = 5.0       # wrapper / 原型页可达性验证窗口


def parse_yaml_port(text: str) -> int | None:
    """从 dashboard.yaml 文本解析顶层 ``port:``（无缩进、跳过注释行）。

    只认顶层键（缩进行是 projects 等子键下的内容，不误吞）；解析失败或
    越界返回 None，调用方落回默认端口。
    """
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1].isspace():
            continue  # 缩进行：非顶层键
        m = re.match(r"^port:\s*(\d{1,5})\s*(?:#.*)?$", line.strip())
        if m:
            port = int(m.group(1))
            return port if 1 <= port <= 65535 else None
    return None


def config_port_candidates(explicit: int | None, config_path: Path,
                           default_port: int = DEFAULT_PORT) -> list[int]:
    """端口候选链：显式 > 用户配置 > 默认；去重保序。

    ``default_port`` 参数化而非闭着读本模块常量：proto_serve 侧测试以
    ``monkeypatch.setattr(proto_serve, "DEFAULT_PORT", ...)`` 钉死候选链
    （隔离宿主机常驻 8787 实例的干扰），serve 脚本以自身模块全局传入，
    补丁才落到链上。
    """
    ports: list[int] = []
    if explicit:
        ports.append(explicit)
    try:
        from_yaml = parse_yaml_port(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # ValueError：坏编码（GBK 等）触发 UnicodeDecodeError，按解析失败
        # 同口径静默落回默认端口，不升级为工具崩溃
        from_yaml = None
    if from_yaml:
        ports.append(from_yaml)
    ports.append(default_port)
    return list(dict.fromkeys(ports))


def _fetch(url: str, timeout: float,
           headers: dict | None = None) -> tuple[int | None, bytes | None]:
    """GET 取（状态码, 响应体）：HTTPError（4xx/5xx）状态码可知照常透出，
    传输层失败（DNS/拒绝/超时/畸形响应）返回 (None, None)。HTTPError 是
    URLError 子类，须先于 URLError 捕获；候选端口上跑非 HTTP 服务吐出的
    垃圾字节触发 http.client.HTTPException 族（BadStatusLine 等，非
    OSError 子类），按传输层失败同口径折叠；非法 URL 的 ValueError 同按
    传输层失败折叠（与 uidebug 侧原口径一致，proto 侧从「异常逃逸崩退出
    1」收敛为「失联重试定性」）。"""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, http.client.HTTPException, OSError,
            ValueError):
        # HTTPException（BadStatusLine/LineTooLong/IncompleteRead 等）不
        # 是 OSError 子类，须显式列出：不折叠会在端口候选链探测非 HTTP
        # 服务时外泄裸 traceback，serve 脚本崩退出 1 而非定性「不存活」
        return None, None


def fetch_status(url: str, timeout: float) -> int | None:
    """GET 取最终状态码（urllib 自动跟随重定向；代理侧 30x 的 Location
    已被 rebase 回 dashboard 同源，因此跟随仍落在代理通道内）。4xx/5xx
    状态码可知照常透出；传输层失败（DNS/拒绝/超时）返回 None。"""
    status, _body = _fetch(url, timeout)
    return status


def fetch_json(url: str, timeout: float) -> tuple[int | None, object | None]:
    """GET 并解析 JSON；HTTP 4xx/5xx 透出状态码，传输层失败返回
    (None, None)，解码失败返回 (status, None)。"""
    status, body = _fetch(url, timeout, headers={"Accept": "application/json"})
    if status is None:
        return None, None
    if body is None:
        # HTTPError 路径：无成功响应体可解码
        return status, None
    try:
        return status, json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return status, None


def probe_dashboard(port: int) -> dict | None:
    """探测 <port> 上是否存活 fenix dashboard：/api/projects 返回 200 且
    JSON 含 projects 列表（与 fenix-dashboard skill 的存活判定同口径）；
    4xx/5xx、传输层失败与非预期 payload 一律 None（三态区分细节在
    fetch_json 的返回里，供调用方需要时下钻）。"""
    status, payload = fetch_json(f"http://127.0.0.1:{port}/api/projects",
                                 PROBE_TIMEOUT)
    if status == 200 and isinstance(payload, dict) \
            and isinstance(payload.get("projects"), list):
        return payload
    return None


def match_registered_project(projects: list, root: Path) -> str | None:
    """在 /api/projects 结果里按项目根路径（realpath 口径）匹配注册名。"""
    real = os.path.realpath(str(root))
    for entry in projects:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        # path 缺失/为空/非字符串时直接跳过：realpath("") 会退化为当前
        # 工作目录且不抛异常，调用方以 ``--project .`` 出题时该条目会被
        # 误判命中并生成指向错误注册名的访问地址
        if not isinstance(path, str) or not path.strip():
            continue
        try:
            entry_real = os.path.realpath(os.path.expanduser(path))
        except (OSError, ValueError):
            continue
        if entry_real == real:
            name = entry.get("name")
            return str(name) if name else None
    return None


def quote_cmd_path(p) -> str:
    """hint 命令行路径引用：POSIX 用 shlex.quote，Windows cmd.exe 不认单
    引号退回双引号（Windows 路径不含双引号字符）。框架仓被第三方安装在
    含空格目录（win32 带空格路径常见）时，照抄执行的命令不被 shell 拆词
    （code-review item 0658175de18d：launch/注册 hint 的框架脚本路径与
    项目根路径共用同一引用纪律，不再两种引用并存）。"""
    return '"%s"' % p if pal.IS_WINDOWS else shlex.quote(str(p))


def dashboard_entry_script(repo_root: Path) -> Path | None:
    """框架 dashboard 入口脚本：优先主树 bin/，退回 .fenix/bin 自举软链。

    入口脚本路径随部署根而变，不在此固化：serve 脚本以各自 ``__file__``
    推导的仓库根传入（``Path(__file__).resolve()`` 穿透 skill 软链落在
    框架主树，主树根即部署根）。
    """
    repo_root = Path(repo_root)
    for cand in (repo_root / "bin" / "fenix_dashboard.py",
                 repo_root / ".fenix" / "bin" / "fenix_dashboard.py"):
        if cand.is_file():
            return cand
    return None


def launch_hint(repo_root: Path) -> str:
    """dashboard 不存活时的拉起指引（拉起/巡检职责归 fenix-dashboard
    skill 与 systemd unit ``fenix-dashboard.service``，本指引仅供手工
    兜底）。"""
    dashboard_py = dashboard_entry_script(repo_root)
    lines = []
    if dashboard_py:
        lines.append(
            f"python3 {quote_cmd_path(dashboard_py)} --serve  # 前台手工实例")
    lines.append("sudo systemctl start fenix-dashboard  # systemd 承载")
    return "；或 ".join(lines)


def emit_json(payload: dict, pretty: bool) -> None:
    print(json.dumps(payload, ensure_ascii=False,
                     indent=2 if pretty else None))


def fail(code: int, error: str, message: str, hint: str | None = None,
         pretty: bool = False, extra: dict | None = None) -> int:
    """结构化失败输出（``ok: false`` JSON）并返回退出码，与 ``*_serve.py``
    的退出码语义表配套。"""
    payload: dict = {"ok": False, "error": error, "message": message}
    if hint:
        payload["hint"] = hint
    if extra:
        payload.update(extra)
    emit_json(payload, pretty)
    return code
