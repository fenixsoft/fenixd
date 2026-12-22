#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原型伺服地址生成（fenix-prototype · dashboard 承载，add-proto-dashboard-serving）。

不独立启动 HTTP 服务器：原型静态伺服（GET /proto/<project>/<spec>/...）与
批注落盘（POST /api/proto/<project>/<spec>/feedback）由 fenix dashboard
常驻进程承载。本脚本探测存活 dashboard、按项目根路径解析其注册名、验证
原型 URL 可达，输出客户端可直接打开的地址（dashboard 端口为常驻稳定端口，
沿用既有访问通道即可直达，无需为原型临时开洞）。

不自行拉起 dashboard（拉起/巡检职责归 fenix-dashboard skill 与 systemd
unit ``fenix-dashboard.service``）；未存活时输出结构化错误与拉起指引。

用法::

    python3 proto_serve.py --project <项目根目录> --spec <spec 名>
                           [--dashboard-port N] [--round N] [--pretty]

端口候选链（逐个探测，首个存活且已注册目标项目的实例生效；全部存活
实例都未注册目标项目才判未注册）：
``--dashboard-port`` > ``~/.config/fenix-harness/dashboard.yaml`` 顶层 ``port:``
（regex 解析，不引入 YAML 依赖）> 8787 默认。

退出码：0 = ok（``url`` 字段可直接交用户打开）；2 = 输入错误（项目根不
存在 / 原型目录缺失 / 目录内无 html / ``--round`` 小于 1）；
3 = dashboard 不存活（含探活通过
但验证阶段失联的 ``dashboard-lost-after-probe`` 形态）；4 = 项目未注册
（hint 指引 ``--add-project``；仅当全部存活候选实例都未注册目标项目才
判 4）；5 = 原型 URL 验证失败（dashboard 存活但 /proto/ 路由返回
4xx/5xx——dashboard 版本过旧或 spec 名不符；传输层失联〔状态码不可知〕
不落此码）；1 = 工具自身未捕获异常（崩溃路径向 stderr 输出 ``ok: false``
JSON，不占用上方语义）。
"""

from __future__ import annotations

import argparse
import json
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

# 框架目录自举：本脚本位于 <仓库根>/skills/fenix-prototype/scripts/ 下，
# 仓库根即框架主树（bin/fenix_dashboard.py 同树；第三方项目经 .fenix 软链
# 自举时仓库根下是 .fenix/bin/fenix_dashboard.py）
REPO_ROOT = Path(__file__).resolve().parents[3]
# 单源复用框架内的 dashboard 探活/端口候选链/输出助手（core.dashboard
# .serve_common，与会话落盘 uidebug_io 同层；skill 脚本不内联复制探活与
# 引用纪律规则）。接缝装配与 uidebug_serve.py 同构（sys.path 指向仓库根，
# ``Path(__file__).resolve()`` 穿透 skill 软链落在框架主树）；导入放模块
# 顶层（异于 uidebug_serve 收进 main 内）：测试以 ``proto_serve.<助手>``
# 模块属性直调这批助手，main() 对 DEFAULT_PORT 的裸名引用也须经本模块
# 全局才能吃到测试的 monkeypatch 补丁（钉死候选链）。导入包崩溃兜底
# （__main__ 的 try 兜不到模块导入期）：框架树不完整（core 包缺失 / .fenix
# 自举软链断链 / serve_common 自身异常）时按兜底同款口径输出 ok:false
# JSON 后退 1，不产生裸 traceback（docstring 退出码 1 的承诺）。
sys.path.insert(0, str(REPO_ROOT))

try:
    from core.dashboard.serve_common import (  # noqa: E402
        DEFAULT_PORT,
        VERIFY_TIMEOUT,
        config_port_candidates,
        dashboard_entry_script,
        emit_json as _emit,
        fail as _fail,
        fetch_json,
        launch_hint,
        match_registered_project,
        parse_yaml_port,
        probe_dashboard,
        quote_cmd_path as _quote_cmd_path,
    )
except Exception as _import_exc:  # noqa: BLE001
    print(json.dumps({"ok": False,
                      "error": f"工具自身异常：{type(_import_exc).__name__}: "
                               f"{_import_exc}"},
                     ensure_ascii=False), file=sys.stderr)
    sys.exit(1)


def build_url(port: int, project: str, spec: str, page: str, round_: int) -> str:
    """拼客户端可直接打开的原型地址。

    index.html 用目录形态（尾斜杠，页面相对资源以其为基解析）；非 index
    页直指文件。轮次经 ``proto_round`` 查询参数携带（annotator.js 的轮次
    来源链第一优先）。

    路径段逐段 percent 编码后再拼（quote 只作用于路径段，query 串不动）：
    中文 spec 名 / 项目注册名在本仓语境并不罕见，原样内插会让 http.client
    编码请求行时抛 UnicodeEncodeError——属 ValueError 族，会被 fetch_json
    的传输层兜底折叠成「失联」误报（定性全面劣化），编码前置规避。服务端
    按单次 unquote 解析路径，与 annotator.js 按 pathname 原样推导批注端点
    的口径一致。
    """
    project_seg = urllib.parse.quote(project, safe="")
    spec_seg = urllib.parse.quote(spec, safe="")
    # page 可能是子目录形态（rglob 相对路径带 /）：保留 / 只编码段内字符
    page_seg = urllib.parse.quote(page, safe="/")
    if page == "index.html":
        path = f"/proto/{project_seg}/{spec_seg}/"
    else:
        path = f"/proto/{project_seg}/{spec_seg}/{page_seg}"
    return f"http://127.0.0.1:{port}{path}?proto_round={round_}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="生成经 fenix dashboard 伺服的原型访问地址（不独立起服）")
    parser.add_argument("--project", required=True,
                        help="Fenix Harness 项目根目录（须已在 dashboard 注册）")
    parser.add_argument("--spec", required=True, help="spec 名（原型目录名）")
    parser.add_argument("--dashboard-port", type=int, default=None,
                        help="dashboard 端口（缺省走配置与默认端口探测）")
    parser.add_argument("--round", type=int, default=1,
                        help="迭代轮次（写入 URL proto_round 参数，须 ≥1，"
                             "默认 1）")
    parser.add_argument("--pretty", action="store_true", help="JSON 缩进输出")
    parser.add_argument("--json", action="store_true",
                        help="兼容旧 serve_prototype.py 调用形态的占位开关；"
                             "本脚本输出恒为 JSON，此开关无副作用")
    args = parser.parse_args(argv)

    # 非 ≥1 轮次会被下游静默偏离（annotator.js 的 resolveRound 对负数等
    # 非 \d+ 值回落默认轮次 1，0 则原样落盘成不存在的轮次），脚本仍退 0
    # 造成轮次静默不符，输入侧拒绝（与 uidebug_serve.py invalid-round 同款
    # 口径）
    if args.round < 1:
        return _fail(2, "invalid-round",
                     f"--round 须为 ≥1 的整数（实际 {args.round}）",
                     pretty=args.pretty)

    root = Path(args.project).expanduser()
    proto_dir = root / ".fenix" / "prototypes" / args.spec
    if not root.is_dir():
        return _fail(2, "project-root-missing",
                     f"项目根不存在或不是目录：{root}", pretty=args.pretty)
    if not proto_dir.is_dir():
        return _fail(2, "prototype-dir-missing",
                     f"原型目录不存在：{proto_dir}",
                     hint="先按 SKILL.md §3 生成原型到 .fenix/prototypes/<spec>/",
                     pretty=args.pretty)
    pages = sorted(str(p.relative_to(proto_dir))
                   for p in proto_dir.rglob("*.html") if p.is_file())
    if not pages:
        return _fail(2, "no-html",
                     f"原型目录内没有任何 .html 文件：{proto_dir}",
                     pretty=args.pretty)
    page = "index.html" if (proto_dir / "index.html").is_file() else pages[0]

    config_path = Path.home() / ".config" / "fenix-harness" / "dashboard.yaml"
    tried: list[int] = []
    alive_ports: list[int] = []
    validation_failures: list[tuple[int, int, str]] = []
    # DEFAULT_PORT 以本模块全局显式传入：测试 monkeypatch 本模块属性钉死
    # 候选链（隔离宿主机常驻 8787 实例），传参补丁才落到链上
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
            # 多实例环境下（daemon dashboard 高位端口 / 用户级 8787 各自
            # 维护注册表）目标项目可能注册在靠后的实例上
            continue
        url = build_url(port, name, args.spec, page, args.round)
        # 端到端验证：不带 query 直取页面 URL，须 200 才交付（否则用户拿到
        # 的是打不开的地址；4xx/5xx 通常意味着 dashboard 版本过旧或 spec
        # 名不符；传输层失联〔状态码不可知〕与 4xx/5xx 区分开，重试一次
        # 再定性，避免瞬时抖动误报）
        page_url = url.split("?", 1)[0]
        status, _ = fetch_json(page_url, VERIFY_TIMEOUT)
        if status is None:
            status, _ = fetch_json(page_url, VERIFY_TIMEOUT)
        if status is None:
            return _fail(3, "dashboard-lost-after-probe",
                         f"dashboard 探活通过但验证阶段失联（端口 {port}）：{url}",
                         hint="dashboard 可能在探活与验证间隙退出或连接瞬时"
                              "失败，请重试或检查 dashboard 进程状态",
                         pretty=args.pretty)
        if status != 200:
            # 已注册但 /proto/ 验证非 200：不立即判 5——多实例环境下目标
            # 项目可能同时注册在多个存活实例上（靠前实例 dashboard 版本过
            # 旧、无 /proto/ 路由必 404），与未注册分支同型继续探后续候选
            # 端口（code-review item ae2752f64778）；全部候选验证失败后
            # 按首个失败原因落退出码 5。
            validation_failures.append((port, status, url))
            continue
        _emit({"ok": True, "url": url,
               "dashboard": f"http://127.0.0.1:{port}", "port": port,
               "project": name, "spec": args.spec, "page": page,
               "proto_dir": str(proto_dir), "files": pages,
               "round": args.round}, args.pretty)
        return 0
    if validation_failures:
        port, status, url = validation_failures[0]
        return _fail(5, "proto-url-unreachable",
                     f"dashboard 存活但原型 URL 验证失败（HTTP {status}）：{url}",
                     hint="确认 dashboard 已升级到含 /proto/ 伺服的版本，"
                          "或核对 spec 名；多实例环境下可核对各存活实例"
                          "的 dashboard 版本",
                     pretty=args.pretty)
    if alive_ports:
        add_py = dashboard_entry_script(REPO_ROOT)
        # hint 供用户照抄执行：项目根与框架脚本路径统一走 _quote_cmd_path
        # 引用（含空格路径不被 shell 拆词，引用纪律单源）
        quoted_root = _quote_cmd_path(root)
        add_hint = (f"python3 {_quote_cmd_path(add_py)} "
                    f"--add-project {quoted_root}"
                    if add_py else
                    f"用框架 bin/fenix_dashboard.py --add-project {quoted_root} 注册")
        return _fail(4, "project-not-registered",
                     f"dashboard 存活（端口：{alive_ports}）但项目未注册：{root}",
                     hint=add_hint,
                     pretty=args.pretty)
    return _fail(3, "dashboard-not-alive",
                 f"dashboard 不存活（探测端口：{tried}）",
                 hint=launch_hint(REPO_ROOT),
                 pretty=args.pretty)


if __name__ == "__main__":
    # 崩溃兜底：输出 JSON 由生成管线消费，未预期异常（探测/验证段被畸形
    # 数据触发的类型错误等）不得退化为 traceback + 未文档化退出码。退出码
    # 1 未被上方 0/2/3/4/5 占用，专留工具自身异常（向 stderr 输出 ok:false
    # JSON，与 anchor_tools.py / bootstrap_vendor.py 同款口径）；argparse
    # 的用法错误走 SystemExit(2)，不落入本兜底。
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False,
                          "error": f"工具自身异常：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
