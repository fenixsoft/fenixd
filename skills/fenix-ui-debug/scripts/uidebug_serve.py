#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""界面调试会话地址生成（fenix-ui-debug · dashboard 承载）。

不独立启动 HTTP 服务器：目标页反向代理（GET /uidebug/<project>/<session>/~/<path>）、
批注器资产（GET /uidebug-assets/annotator.js）与批注落盘
（POST /api/uidebug/<project>/<session>/feedback）均由 fenix dashboard
常驻进程承载。本脚本把「任意 http(s) URL」注册为项目下的调试会话
（写 ``<project>/.fenix/ui-debug/<session>/session.json``），探测存活
dashboard、验证 wrapper 与代理入口可达，输出客户端可直接打开的地址。

不自行拉起 dashboard（拉起/巡检职责归 fenix-dashboard skill）；未存活时
输出结构化错误与拉起指引。

用法::

    python3 uidebug_serve.py --project <项目根目录> --url <目标页 URL>
                             [--session 名字] [--dashboard-port N]
                             [--round N] [--pretty]
    python3 uidebug_serve.py --project <项目根目录> --archive --session 名字

会话名缺省由 target host:port slug 化（``localhost-3000`` 形态）；同名
会话重跑直接覆盖 session.json（重指 target 是传入新 URL 的正常路径）。

轮次归档（注册即归档）：注册第 N 轮时把 ``round < N`` 的历史批注从
feedback.json 迁入同目录 ``feedback.round-<r>.json``（``{"round": r,
"feedback": [...]}`` 形态），面板「已提交意见」只留当前轮——否则历史跨轮
累积、与新意见混列。归档在探活之前落盘（与 session.json「先落盘再验证」
同序），重跑幂等（按 id 去重合并）。``--archive`` 不限轮次全部归档：不带
``--url`` 为归档专用模式（不探活 dashboard，须给 ``--session``）；带
``--url`` 则先全部归档再注册。结果随 ``archive`` 字段输出，``archive.note``
非 null 为损坏文件隔离提示，须转述给用户。

端口候选链（逐个探测，首个存活且已注册目标项目的实例生效；全部存活
实例都未注册目标项目才判未注册）：
``--dashboard-port`` > ``~/.config/fenix-harness/dashboard.yaml`` 顶层 ``port:``
（regex 解析，不引入 YAML 依赖）> 8787 默认。

退出码：0 = ok（``url`` 字段可直接交用户打开）；2 = 输入错误（项目根不
存在 / URL 与 ``--archive`` 都未给 / URL 非法或非 http(s) / session 名非法
或缺省不可推导 / ``--round`` 小于 1）；
3 = dashboard 不存活
（含探活通过但验证阶段失联的 ``dashboard-lost-after-probe`` 形态）；
4 = 项目未注册（hint 指引 ``--add-project``；仅当全部存活候选实例都
未注册目标项目才判 4）；5 = uidebug wrapper 验证失败（dashboard 存活
但 /uidebug/ 路由返回 4xx/5xx——dashboard 版本过旧）；6 = 目标页不可达
（代理返回 502 或上游回答非 200——target 地址/端口/路径不对；或验证请
求传输层失联〔重试后状态码仍不可知〕）；1 = 工具自身异常（含归档落盘失败
``feedback-archive-failed``；崩溃路径向 stderr 输出 ``ok: false`` JSON，
不占用上方语义）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from pathlib import Path

# Windows 控制台编码兜底（fenix-init 同款）：SSH 会话/旧式控制台下 stdout
# 默认回落本地 ANSI 代码页（cp1252/cp936），中文报告 print/write 直接
# UnicodeEncodeError 崩溃。保编码不换，仅把不可编码字符替换掉。
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

# 框架目录自举：本脚本位于 <仓库根>/skills/fenix-ui-debug/scripts/ 下，
# 仓库根即框架主树（bin/fenix_dashboard.py 同树；第三方项目经 .fenix 软链
# 自举时仓库根下是 .fenix/bin/fenix_dashboard.py）
REPO_ROOT = Path(__file__).resolve().parents[3]
# 单源复用框架内的会话落盘/校验逻辑（normalize/write/load 全在
# core.dashboard.uidebug_io）与 dashboard 探活/端口候选链/输出助手（同层
# core.dashboard.serve_common）；skill 脚本不内联复制校验/探活规则
sys.path.insert(0, str(REPO_ROOT))


def slug_session(netloc: str) -> str:
    """由 target host:port slug 化缺省会话名：非 [A-Za-z0-9._-] 一律折叠
    为「-」；纯点号串（形如 ``http://../x`` 解析出的 netloc ``..``）折叠
    为「-」后 strip 落空，最终回落缺省名 ``debug``。产物恒过 session 段
    校验（显式拒绝「.」「..」）。"""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", netloc.strip().lower())
    if slug.strip(".") == "":
        slug = "-"
    return slug.strip("-") or "debug"


def build_urls(port: int, project: str, session: str, entry: str,
               round_: int, entry_query: str = "") -> tuple[str, str]:
    """拼 wrapper 与代理入口地址（段逐个 percent 编码，query 串不动；
    中文注册名原样内插会让 http.client 编码请求行时抛 UnicodeEncodeError，
    与 proto_serve.build_url 同款纪律）。entry 已是 URL 形态
    （split_target_url → normalize_entry 保留原始 percent-encoding），safe
    含「%」保住既有 %XX 转义只补编码裸空格/非 ASCII——代理侧 sub_path
    按「percent-encoding 原样透传」拼上游（build_upstream_url 不做
    unquote/re-quote），%→%25 会让上游收到字面 %XX 串而请求落空。入口
    query（token URL 等鉴权参数）随 wrapper 的 proto_round 一并挂上。"""
    project_seg = urllib.parse.quote(project, safe="")
    session_seg = urllib.parse.quote(session, safe="")
    entry_seg = urllib.parse.quote(entry, safe="/%") if entry else ""
    wrapper = f"http://127.0.0.1:{port}/uidebug/{project_seg}/{session_seg}"
    if entry_query:
        wrapper += "?" + entry_query + f"&proto_round={round_}"
    else:
        wrapper += f"?proto_round={round_}"
    proxy = f"http://127.0.0.1:{port}/uidebug/{project_seg}/{session_seg}/~/"
    if entry_seg:
        proxy += entry_seg
    if entry_query:
        proxy += "?" + entry_query
    return wrapper, proxy


def main(argv: list[str] | None = None) -> int:
    # 框架包导入放 main 内：任何导入失败落 __main__ 崩溃兜底（退出码 1），
    # 不产生 traceback。serve_common 探活/输出助手以别名延用脚本内原名，
    # 调用点零改
    from core.dashboard import uidebug_io
    from core.dashboard.prototype_io import FeedbackWriteRejected
    from core.dashboard.serve_common import (
        DEFAULT_PORT,
        VERIFY_TIMEOUT,
        config_port_candidates,
        dashboard_entry_script,
        emit_json as _emit,
        fail as _fail,
        fetch_status,
        launch_hint,
        match_registered_project,
        probe_dashboard,
        quote_cmd_path as _quote_cmd_path,
    )

    parser = argparse.ArgumentParser(
        description="把任意 http(s) URL 注册为 fenix dashboard 批注框架的"
                    "界面调试会话（不独立起服）")
    parser.add_argument("--project", required=True,
                        help="Fenix Harness 项目根目录（须已在 dashboard 注册）")
    parser.add_argument("--url", default=None,
                        help="要接入批注框架的目标页 URL（末段视为入口文档；"
                             "与 --archive 至少给一个）")
    parser.add_argument("--archive", action="store_true",
                        help="归档当前会话全部批注（不限轮次）到 "
                             "feedback.round-<r>.json 并清空 feedback.json；"
                             "不带 --url 时为归档专用模式（不探活，须给 "
                             "--session），带 --url 时先归档再注册")
    parser.add_argument("--session", default=None,
                        help="会话名（注册模式缺省由 target host:port slug 化；"
                             "归档专用模式必填）")
    parser.add_argument("--dashboard-port", type=int, default=None,
                        help="dashboard 端口（缺省走配置与默认端口探测）")
    parser.add_argument("--round", type=int, default=1,
                        help="迭代轮次（写入 URL proto_round 参数，须 ≥1，"
                             "默认 1）")
    parser.add_argument("--pretty", action="store_true", help="JSON 缩进输出")
    parser.add_argument("--json", action="store_true",
                        help="本脚本输出恒为 JSON，此开关无副作用")
    args = parser.parse_args(argv)
    if not args.url and not args.archive:
        parser.error("--url 必填（或改用 --archive 归档专用模式）")

    # 非 ≥1 轮次会被下游静默忽略（dashboard 侧按 \d+ 解析 proto_round、
    # wrapper 侧 >0 才挂载），脚本仍退 0 造成轮次静默丢失，输入侧拒绝
    if args.round < 1:
        return _fail(2, "invalid-round",
                     f"--round 须为 ≥1 的整数（实际 {args.round}）",
                     pretty=args.pretty)

    root = Path(args.project).expanduser()
    if not root.is_dir():
        return _fail(2, "project-root-missing",
                     f"项目根不存在或不是目录：{root}", pretty=args.pretty)

    target = entry = entry_query = ""
    if args.url:
        split = uidebug_io.split_target_url(args.url)
        if split is None:
            return _fail(2, "invalid-url",
                         f"目标 URL 非法或非 http(s)：{args.url!r}",
                         hint="须为 http:// 或 https:// 且含 host；末段按入口"
                              "文档拆分（例：http://127.0.0.1:3000/app/page2 → "
                              "target http://127.0.0.1:3000/app + 入口 page2）",
                         pretty=args.pretty)
        target, entry, entry_query = split

    session = args.session
    if not session and target:
        # 缺省会话名只由 hostname（+ 非默认端口时端口）slug 化：netloc 含
        # userinfo 时（如 http://user:secret@host:3000/app）凭据会随整体
        # slug 进入会话目录名、wrapper URL 与失败输出的 session_file 路径；
        # 凭据仍随 target 原值写入 session.json 供代理鉴权，不受影响
        _parts = urllib.parse.urlsplit(target)
        try:
            _port = _parts.port
        except ValueError:  # 畸形端口（target 校验不触达 .port）：退回仅 hostname
            _port = None
        _hostport = _parts.hostname or ""
        if _port is not None and _port != {"http": 80,
                                           "https": 443}.get(_parts.scheme):
            _hostport = f"{_hostport}:{_port}"
        session = slug_session(_hostport)
    if not session:
        return _fail(2, "session-required",
                     "--archive 归档专用模式须给 --session（无 --url 时无法"
                     "由 target 推导会话名）", pretty=args.pretty)
    if not uidebug_io.session_segment_safe(session):
        return _fail(2, "invalid-session",
                     f"会话名非法（须为单段路径、无「.」「..」组件）："
                     f"{session!r}", pretty=args.pretty)

    # 轮次归档：注册第 N 轮迁出 round < N 的历史批注（当前轮留任）；
    # --archive 不限轮次全部迁出。损坏隔离提示随 archive.note 回流
    try:
        archive = uidebug_io.archive_feedback(
            uidebug_io.session_dir(root, session),
            None if args.archive else (args.round if args.url else None))
    except (FeedbackWriteRejected, OSError) as exc:
        return _fail(1, "feedback-archive-failed",
                     f"批注归档失败（会话 {session}）：{exc}",
                     hint="feedback.json 可能是不含 feedback 列表的 JSON "
                          "object 或目录不可写；会话状态未改变，处理后重跑",
                     pretty=args.pretty)
    if not args.url:
        _emit({"ok": True, "project_root": str(root), "session": session,
               "archive": archive}, args.pretty)
        return 0

    # 先落盘再验证：路由与验证都依赖 session.json 已存在；同名会话重跑
    # 直接覆盖（重指 target 是传入新 URL 的正常路径）
    session_file = uidebug_io.write_session(root, session, target, entry,
                                            entry_query)

    config_path = Path.home() / ".config" / "fenix-harness" / "dashboard.yaml"
    tried: list[int] = []
    alive_ports: list[int] = []
    wrapper_failures: list[tuple[int, int, str]] = []
    # DEFAULT_PORT 经 main 内 from-import 每次调用从 serve_common 重新
    # 绑定（本模块无同名模块属性，异于 proto_serve 的顶层导入）：测试补
    # 丁应打在 core.dashboard.serve_common.DEFAULT_PORT 钉死候选链（隔离
    # 宿主机常驻 8787 实例），重绑定值随显式传参落到链上
    for port in config_port_candidates(args.dashboard_port, config_path,
                                       DEFAULT_PORT):
        tried.append(port)
        payload = probe_dashboard(port)
        if payload is None:
            continue
        alive_ports.append(port)
        name = match_registered_project(payload["projects"], root)
        if name is None:
            # 存活但未注册目标项目：不立即判 4，继续探后续候选端口——
            # 多实例环境下目标项目可能注册在靠后的实例上
            continue
        wrapper_url, proxy_url = build_urls(port, name, session, entry,
                                            args.round, entry_query)
        # 端到端验证 ① wrapper 页 200（dashboard 侧路由健康）；② 代理入口
        # 200（会话解析 + 上游 target 全链路可达）。传输层失联重试一次再
        # 定性，避免瞬时抖动误报。
        wrapper_page = wrapper_url.split("?", 1)[0]
        status = fetch_status(wrapper_page, VERIFY_TIMEOUT)
        if status is None:
            status = fetch_status(wrapper_page, VERIFY_TIMEOUT)
        if status is None:
            return _fail(3, "dashboard-lost-after-probe",
                         f"dashboard 探活通过但验证阶段失联（端口 {port}）："
                         f"{wrapper_url}",
                         hint="dashboard 可能在探活与验证间隙退出或连接瞬时"
                              "失败，请重试或检查 dashboard 进程状态",
                         pretty=args.pretty)
        if status != 200:
            # wrapper 非 200（dashboard 版本过旧无 /uidebug/ 路由等）：
            # 与未注册分支同型继续探后续候选端口，全部候选失败后按首个
            # 失败原因落退出码 5
            wrapper_failures.append((port, status, wrapper_url))
            continue
        # 代理入口：502=代理明确报告上游不可达；其余非 200=上游回答异常
        # （target base 路径不对等）
        up_status = fetch_status(proxy_url, VERIFY_TIMEOUT)
        if up_status is None:
            up_status = fetch_status(proxy_url, VERIFY_TIMEOUT)
        if up_status == 502:
            return _fail(6, "target-unreachable",
                         f"目标页不可达（代理返回 502）：{target}",
                         hint="确认 target 地址/端口可从本机访问（curl "
                              f"{target} 自检）；会话文件已写入 "
                              f"{session_file}，target 恢复后重跑本脚本即可",
                         pretty=args.pretty)
        if up_status is None:
            return _fail(6, "target-unreachable",
                         f"目标页验证传输层失联：{target}",
                         hint=f"curl {target} 自检网络连通性；会话文件已"
                              f"写入 {session_file}",
                         pretty=args.pretty)
        if up_status != 200:
            return _fail(6, "target-unhealthy",
                         f"目标页回答 HTTP {up_status}（预期 200）：{proxy_url}"
                         f" → {target}",
                         hint="核对 target base 路径与入口文档是否存在；会"
                              f"话文件已写入 {session_file}",
                         pretty=args.pretty)
        _emit({"ok": True, "url": wrapper_url, "proxy_url": proxy_url,
               "dashboard": f"http://127.0.0.1:{port}", "port": port,
               "project": name, "session": session, "target": target,
               "entry": entry, "entry_query": entry_query,
               "session_file": str(session_file),
               "round": args.round, "archive": archive}, args.pretty)
        return 0
    if wrapper_failures:
        port, status, url = wrapper_failures[0]
        return _fail(5, "uidebug-url-unreachable",
                     f"dashboard 存活但 uidebug wrapper 验证失败（HTTP "
                     f"{status}）：{url}",
                     hint="确认 dashboard 已升级到含 /uidebug/ 路由的版本；"
                          "多实例环境下可核对各存活实例的 dashboard 版本",
                     pretty=args.pretty)
    if alive_ports:
        add_py = dashboard_entry_script(REPO_ROOT)
        quoted_root = _quote_cmd_path(root)
        add_hint = (f"python3 {_quote_cmd_path(add_py)} "
                    f"--add-project {quoted_root}"
                    if add_py else
                    f"用框架 bin/fenix_dashboard.py --add-project {quoted_root} 注册")
        return _fail(4, "project-not-registered",
                     f"dashboard 存活（端口：{alive_ports}）但项目未注册："
                     f"{root}",
                     hint=add_hint,
                     pretty=args.pretty)
    return _fail(3, "dashboard-not-alive",
                 f"dashboard 不存活（探测端口：{tried}）",
                 hint=launch_hint(REPO_ROOT),
                 pretty=args.pretty)


if __name__ == "__main__":
    # 崩溃兜底：输出 JSON 由生成管线消费，未预期异常不得退化为 traceback +
    # 未文档化退出码。退出码 1 未被上方 0/2/3/4/5/6 占用，专留工具自身
    # 异常（向 stderr 输出 ok:false JSON）；argparse 的用法错误走
    # SystemExit(2)，不落入本兜底。
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False,
                          "error": f"工具自身异常：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
