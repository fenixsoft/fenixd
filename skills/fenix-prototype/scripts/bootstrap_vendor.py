#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vendor 预打包与三级降级判定（fenix-prototype · 任务 1.2）。

先做环境自检（node / npm / 代理 / 既有缓存），再按栈画像侦察到的版本把
react + antd 预打包进 **skill 自维护、与工程无关** 的 vendor 缓存；输出三级
降级判定，每一级在输出 JSON 中显式可见：

    1. ``vendor``  预打包缓存（本次命中或新打包写入）
    2. ``cdn``     CDN ESM 兜底（缓存不可用、网络可达时）
    3. ``plain``   纯 HTML/CSS 仿样（显式标注「视觉参照、无约束力」）

缓存落盘于 gitignore 覆盖的运行时目录 ``.fenix/prototype-vendor/``（依赖
仓根既有的 ``.fenix/*`` 整体忽略规则），MUST NOT 落仓内 ``skills/`` 入库；
输出中附 ``cache.git_ignored`` 自查结果兜底校验。

node 是优先条件而非硬假设：node/npm 缺失或打包失败时逐级降级，不硬崩。
零第三方依赖；本脚本对目标工程零写入（除缓存目录，及本地 node_modules
打包路径在工程 ``node_modules/.cache/`` 下的临时工作目录外——该目录随
node_modules 通行被 gitignore，打包后即清理）。

用法::

    python3 bootstrap_vendor.py --project <工程目录> [--cache-dir <dir>]
                                [--offline] [--install-timeout <sec>] [--pretty]

退出码：0 = 判定完成（含 plain 降级，属正常产物）；2 = 用法/目录错误
（判定 JSON 落盘失败亦为 2，与 stack_profile.py 口径对齐）；
3 = 工具自身未捕获异常（崩溃路径向 stderr 输出 ``ok: false`` JSON，不
占用 0/2 语义）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Windows 控制台编码兜底（proto_serve.py 同款）：判定 JSON 含降级路径日志
# 与 npm/esbuild 的原始输出摘录（可含非本代码页字符），SSH 会话/旧式控制台
# 下 stdout 默认回落本地 ANSI 代码页（cp1252/cp936），print 直接
# UnicodeEncodeError 崩溃（__main__ 兜底向 stderr 输出 ok:false JSON 也可能
# 再度编码失败）。保编码不换，仅把不可编码字符替换掉。
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

SCHEMA_VERSION = "fenix-prototype/vendor-bootstrap@1"

#: 三级降级的用户可见标签（生成时必须向用户说明所用层级）
LEVEL_LABELS = {
    "vendor": "预打包 vendor 缓存（真实组件，具约束力）",
    "cdn": "CDN ESM 兜底（真实组件，具约束力；依赖外网可达）",
    "plain": "纯 HTML/CSS 仿样（视觉参照、无约束力）",
}

CDN_BASE = "https://esm.sh"
CDN_TIMEOUT_SEC = 8

#: npmjs 直连超时/失败时的镜像重试（国内网络环境下 npmjs 元数据解析常超时）
MIRROR_REGISTRY = "https://registry.npmmirror.com"


# ---------------------------------------------------------------------------
# 环境自检
# ---------------------------------------------------------------------------

def _redact_proxy_url(value: str) -> str:
    """抹去代理 URL 内嵌的 userinfo（``http://user:pass@host:port`` → ``http://***@host:port``）。

    代理 URL 常以 ``user:pass@host`` 形式内嵌凭据，自检只需要代理的存在性与
    指向（scheme/host/port），凭据不进入输出 JSON（会打印 stdout 或落盘）。
    """
    if "@" not in value:
        return value
    scheme, sep, rest = value.partition("://")
    if sep:
        return f"{scheme}://{re.sub(r'[^/]*@', '***@', rest, count=1)}"
    return re.sub(r"^[^/]*@", "***@", value, count=1)


def self_check() -> dict:
    """环境自检：node / npm 可用性与版本、代理环境变量。缺失不报错，只如实上报。"""
    node_path = shutil.which("node")
    npm_path = shutil.which("npm")
    node_version = npm_version = None
    if node_path:
        try:
            node_version = subprocess.run([node_path, "--version"], capture_output=True,
                                          text=True, timeout=15).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            node_version = None
    if npm_path:
        try:
            npm_version = subprocess.run([npm_path, "--version"], capture_output=True,
                                         text=True, timeout=15).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            npm_version = None
    proxy = {k: _redact_proxy_url(os.environ[k]) for k in
             ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY")
             if os.environ.get(k)}
    return {
        "node": {"available": node_path is not None and bool(node_version),
                 "path": node_path, "version": node_version},
        "npm": {"available": npm_path is not None and bool(npm_version),
                "path": npm_path, "version": npm_version},
        "proxy_env": proxy,
    }


# ---------------------------------------------------------------------------
# 版本与缓存
# ---------------------------------------------------------------------------

def pinned(version_range: str) -> str | None:
    """``^6.6.0`` / ``~19.2.7`` / ``19.2.7`` → ``6.6.0``（按画像版本精确缓存）。

    prerelease 后缀保留为完整精确版本（``19.2.7-beta.1`` → ``19.2.7-beta.1``）：
    该串本身即可精确安装，截断成稳定段会静默装到错误版本、缓存键也随之漂移。
    无法从中提取精确版本的 range 返回 None：原样拼进 ``react@<range>`` 会产出
    错误的安装参数，调用方须显式跳过 npm 精确安装路径再降级。该类除
    ``>=18 <20`` 这类无点号 range 外，还包括复合 range（``>=18.0.0 <19.0.0``、
    ``^18.0.0 || ^19.0.0`` 等含范围比较操作符 / OR / 空白分隔多版本段的输入）：
    截取首个带点版本段会把 npm 精确安装与缓存键静默锚到范围下界而非范围
    意图版本，与无点号形态同走「不可精确化」降级路径。
    """
    s = (version_range or "").strip()
    # 范围比较操作符（>= > <= <）/ OR（||）/ 任意空白分隔（npm range、
    # hyphen range、操作符后带空格）均视为复合 range：意图是「满足约束的
    # 最新版」，截取首个带点版本段会静默窄化安装与缓存键口径，一律返回
    # None 走不可精确化降级（调用方日志显式可见），不做截取
    if not s or re.search(r"[<>]|\|\|", s) or re.search(r"\s", s):
        return None
    match = re.search(r"\d+\.\d+(\.\d+)?(-[0-9A-Za-z.-]+)?", s)
    return match.group(0) if match else None


def cache_key(react_version: str, antd_version: str) -> str:
    # 不可精确化的 range 回退原串作缓存键，避免不同 range 共享同一缓存目录；
    # 兜底串先净化为单级安全目录名——原串来自目标工程的版本声明（不受信），
    # 含 / 或 .. 时原样拼接会在 cache_root 下构造越界多级路径
    def _fallback(v: str) -> str:
        return re.sub(r"[^A-Za-z0-9._-]", "_", v)
    return (f"react-{pinned(react_version) or _fallback(react_version)}"
            f"-antd-{pinned(antd_version) or _fallback(antd_version)}")


def cache_manifest_read(cache_dir: Path) -> dict | None:
    manifest = cache_dir / "manifest.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # manifest.json 可能被外部改写成合法 JSON 非对象（[]、"x" 等）：非 dict
    # 一律按缓存不可用处理（返回 None），cache_lookup 走「未命中重新打包」降级
    return data if isinstance(data, dict) else None


def cache_lookup(cache_root: Path, react_version: str, antd_version: str) -> dict | None:
    """按精确版本查缓存；manifest 版本不匹配或产物完整性复核失败视为未命中。

    兼容「指针条目」（缓存键口径）：本地 node_modules 打包路径以**实际安装
    版本**建键落盘（如 react-18.3.1-antd-5.21.2），与查询侧按画像 range pin
    计算的键（^18.2.0 → react-18.2.0-…）不同；write_cache 会在查询键目录
    同步落一份指针 manifest（``alias_to`` 指向实际版本条目）。本函数读到
    指针即跟随到目标条目，以目标 manifest 与产物做完整性复核，使零网络
    路径产物可被复用。实际版本与查询 pin 本就允许不同（本地路径语义），
    跟随后只保留主版本段一致守卫（react / antd 跨主版本渲染契约不兼容，
    不跨主版本复用产物）；指针损坏、目标缺失或主段不一致一律按未命中。
    """
    entry = cache_root / cache_key(react_version, antd_version)
    manifest = cache_manifest_read(entry)
    aliased = False
    alias_to = manifest.get("alias_to") if isinstance(manifest, dict) else None
    if isinstance(alias_to, str) and alias_to:
        # 指针目标只接受单级目录名（白名单），拒绝内嵌分隔符的越界构造；
        # Path("..").name 仍为 ".."（.name 不展开父目录点名），须显式排除，
        # 否则 cache_root / ".." 会越界指向缓存根的父目录
        if alias_to in ("..", ".") or Path(alias_to).name != alias_to:
            return None
        target = cache_root / alias_to
        target_manifest = cache_manifest_read(target)
        if target_manifest is None or not (target / "vendor.js").is_file():
            return None
        entry, manifest = target, target_manifest
        aliased = True
    if manifest is None or not (entry / "vendor.js").is_file():
        return None
    if aliased:
        query_react = pinned(react_version)
        query_antd = pinned(antd_version)
        actual_react = pinned(str(manifest.get("react", "")))
        actual_antd = pinned(str(manifest.get("antd", "")))
        # 任一侧无法精确化即无法验证主段一致：按未命中（宁可重打包，不误复用）
        if not (query_react and query_antd and actual_react and actual_antd):
            return None
        if actual_react.split(".")[0] != query_react.split(".")[0] or \
                actual_antd.split(".")[0] != query_antd.split(".")[0]:
            return None
    else:
        # 不可精确化的 range 查询无法与 manifest 值做版本比对（两侧同为 None
        # 会恒真空过守卫），叠加缓存键净化回退非单射可碰撞，会把另一 range
        # 打包的产物错当本 range 命中：直接按未命中处理，与 aliased 分支
        # 「任一侧无法精确化即未命中」同口径（宁可重打包，不误复用错版产物）
        query_react = pinned(react_version)
        query_antd = pinned(antd_version)
        if not (query_react and query_antd):
            return None
        if pinned(str(manifest.get("react", ""))) != query_react:
            return None
        if pinned(str(manifest.get("antd", ""))) != query_antd:
            return None
    # 完整性复核：manifest 与 vendor.js 两步落盘非原子，进程在写入间隙被杀
    # 可能留下「旧 manifest + 截断产物」组合；先比大小再做 sha256，不一致
    # 按未命中处理，避免把损坏产物以 vendor（具约束力）层级下发。
    try:
        data = (entry / "vendor.js").read_bytes()
    except OSError:
        return None
    expected_bytes = manifest.get("bytes")
    if isinstance(expected_bytes, int) and len(data) != expected_bytes:
        return None
    expected_sha = manifest.get("sha256")
    if isinstance(expected_sha, str) and expected_sha and \
            hashlib.sha256(data).hexdigest() != expected_sha:
        return None
    return {"dir": entry, "manifest": manifest}


def write_cache(cache_root: Path, versions: dict, vendor_js: Path,
                node_version: str | None, alias_key: str | None = None) -> Path:
    """把打包产物写入缓存并生成 manifest（含 sha256 与实际打包版本）。

    产物与 manifest 均先写临时文件再原子 replace：保证「manifest 在即产物
    完整」不变量，进程在写入间隙被杀不会留下截断的 vendor.js 或半截 manifest。

    ``alias_key``（查询键指针，缓存键口径）：本地 node_modules 打包路径以
    **实际安装版本**建键，与调用方按画像 range pin 计算的查询键不同；传入
    ``alias_key`` 且与实际键不同时，在查询键目录同步落一份指针 manifest
    （``alias_to`` 指向本条目），供 cache_lookup 跟随复用零网络打包产物。
    指针为 best-effort：落盘失败只损失下次复用机会（回退为重新打包），
    不影响本条目自身有效性。npm 精确安装路径两键天然一致，不会写指针。
    若同键旧条目的 manifest 被指针覆盖，其遗留 vendor.js 成为无完整性
    消费方的孤儿文件，无害（不参与命中判定）。

    ``versions`` 携带 ``version_unverified``（本地实测版本读取失败回退画像
    range 串）时在 manifest 显式登记该标记，避免回退键位被误读成实测版本。
    """
    entry = cache_root / cache_key(versions["react"], versions["antd"])
    entry.mkdir(parents=True, exist_ok=True)
    data = vendor_js.read_bytes()
    vendor_tmp = entry / f"vendor.js.tmp-{os.getpid()}"
    vendor_tmp.write_bytes(data)
    os.replace(vendor_tmp, entry / "vendor.js")
    manifest = {
        "react": versions["react"],
        "react-dom": versions.get("react-dom", versions["react"]),
        "antd": versions["antd"],
        "vendor_js": "vendor.js",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "tool": {"name": "esbuild", "version": versions.get("esbuild", "unknown")},
        "node_version": node_version,
        "created": datetime.now(timezone.utc).isoformat(),
    }
    if versions.get("version_unverified"):
        manifest["version_unverified"] = True
    manifest_tmp = entry / f"manifest.json.tmp-{os.getpid()}"
    manifest_tmp.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(manifest_tmp, entry / "manifest.json")
    if alias_key and alias_key != entry.name:
        try:
            pointer_dir = cache_root / alias_key
            pointer_dir.mkdir(parents=True, exist_ok=True)
            pointer = {
                "alias_to": entry.name,
                "react": versions["react"],
                "antd": versions["antd"],
                "created": datetime.now(timezone.utc).isoformat(),
            }
            pointer_tmp = pointer_dir / f"manifest.json.tmp-{os.getpid()}"
            pointer_tmp.write_text(
                json.dumps(pointer, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            os.replace(pointer_tmp, pointer_dir / "manifest.json")
        except OSError:
            # 指针缺失只影响下次复用（cache_lookup 按未命中处理，重新打包），
            # 不构成缓存写入失败
            pass
    return entry


def git_ignored(path: Path) -> bool | None:
    """自查路径是否被 gitignore 覆盖（路径不在任何 git 仓内返回 None）。

    check-ignore 的 ignore 规则按路径所属 git 仓解析：先用最近的现存祖先
    目录定位其仓根，再以该仓根为 cwd 执行。脱离仓语境（脚本进程 cwd 不在
    仓内、或属于另一个仓）执行会使自查结果失真成误报源。
    """
    anchor = path
    while not anchor.is_dir() and anchor.parent != anchor:
        anchor = anchor.parent
    try:
        top = subprocess.run(["git", "-C", str(anchor), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if top.returncode != 0:
            return None
        repo_root = Path(top.stdout.strip() or ".").resolve()
        target = path.resolve()
        try:
            check_path = str(target.relative_to(repo_root))
        except ValueError:
            check_path = str(target)
        proc = subprocess.run(["git", "check-ignore", "-q", "--", check_path],
                              capture_output=True, timeout=10, cwd=str(repo_root))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# 打包（node 路径）与 CDN 探测
# ---------------------------------------------------------------------------

VENDOR_ENTRY_JS = """\
// fenix-prototype vendor 入口：把 react / react-dom / antd 暴露为浏览器全局，
// 供单文件原型 HTML 以真实组件渲染（antd v5+ 无浏览器全局构建，必须打包）。
import * as React from "react";
import { createRoot } from "react-dom/client";
import * as antd from "antd";

window.React = React;
window.ReactDOM = { createRoot };
window.antd = antd;
"""


def _installed_version(node_modules: Path, package: str) -> str | None:
    pkg_json = node_modules / package / "package.json"
    if not pkg_json.is_file():
        return None
    try:
        version = json.loads(pkg_json.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None
    # version 键缺失 / null / 非字符串一律返回 None（而非折叠成空串）：调用方
    # 依赖 None 判定「实测版本读取失败」并回退画像 range 串、登记 version_unverified
    return version if isinstance(version, str) and version else None


def _esbuild_version(esbuild_bin: Path) -> str:
    """读取 esbuild --version（现网输出裸版本号，如 ``0.21.5``，无前缀）。"""
    try:
        proc = subprocess.run([str(esbuild_bin), "--version"], capture_output=True,
                              text=True, timeout=15)
        return (proc.stdout or "").strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def _run_esbuild(esbuild_bin: Path, entry: Path, outfile: Path,
                 timeout: float, log: list[str]) -> Path | None:
    log.append("esbuild-bundle: iife 打包 react+react-dom+antd → vendor.js")
    try:
        proc = subprocess.run(
            [str(esbuild_bin), str(entry), "--bundle", "--format=iife",
             f"--outfile={outfile}", "--log-level=warning", "--jsx=automatic"],
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.append("bundle-fail: esbuild 打包超时，本步放弃")
        return None
    if proc.returncode != 0 or not outfile.is_file():
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        log.append("bundle-fail: esbuild 打包失败（rc=%d）：%s"
                   % (proc.returncode, " / ".join(tail) or "无输出"))
        return None
    log.append("bundle-ok: 打包完成")
    return outfile


def find_local_node_modules(project: Path) -> Path | None:
    """从 project 逐级向上找含 react + antd 的既有 node_modules（零网络打包入口）。"""
    cur = project.resolve()
    for _ in range(6):
        candidate = cur / "node_modules"
        if (candidate / "antd" / "package.json").is_file() and \
           (candidate / "react" / "package.json").is_file():
            return candidate
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _persist_bundle(outfile: Path, log: list[str]) -> Path | None:
    """把打包产物挪出 TemporaryDirectory，落系统临时文件（调用方缓存后清理）。

    中转落盘的 OSError（磁盘满 / 临时目录不可写等）在此收口：此刻打包虽已
    成功，产物无法中转即等同本路径失败，记 bundle-fail 后返回 None 交由
    调用方继续 CDN / 仿样降级（文件头「逐级降级不硬崩」契约，不向上穿透
    成退出码 3 硬崩）；mkstemp 已创建的空临时文件一并清理不泄漏。
    """
    dest: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix="fenix-vendor-", suffix=".js")
        os.close(fd)
        dest = Path(name)
        shutil.copyfile(outfile, dest)
        return dest
    except OSError as exc:
        log.append(f"bundle-fail: 打包产物中转落盘失败"
                   f"（{type(exc).__name__}: {exc}），本步放弃，转 CDN / 仿样降级")
        if dest is not None:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
        return None


def bundle_with_node(project: Path, react_version: str, antd_version: str,
                     install_timeout: float,
                     ) -> tuple[Path | None, dict | None, list[str]]:
    """按画像版本预打包 react+antd。成功返回 (vendor_js, 实际打包版本 dict, log)。

    两条路径逐级尝试，每步显式记入 log（降级可见性要求）：

    1. npm 精确安装（默认 registry 超时/失败 → 镜像 registry 重试一次）；
    2. 本地既有 node_modules 直接打包（零网络；实际安装版本可能与画像 range
       不同，以 package.json 实测版本入 manifest 并记录）。

    全部失败返回 (None, None, log)，由调用方继续向 CDN / 仿样降级。
    """
    log: list[str] = []
    npm = shutil.which("npm")
    if not npm:
        log.append("bundle-fail: npm 不可用，跳过 npm 精确安装路径")
    react_pin = pinned(react_version)
    antd_pin = pinned(antd_version)
    if npm and (react_pin is None or antd_pin is None):
        log.append(f"bundle-fail: 版本 range 不可精确化"
                   f"（react@{react_version} antd@{antd_version}），"
                   "跳过 npm 精确安装路径，转本地 node_modules 打包")
        npm = None

    try:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="fenix-proto-vendor-")
    except OSError as exc:
        # TMPDIR 指向不存在/不可写目录、磁盘满等 mkdtemp 失败：与同函数其余
        # 降级路径同型收口，不让异常沿 run() 上穿 __main__ 兜底成退出码 3
        # 硬崩（文件头「逐级降级不硬崩」契约），交由调用方继续 CDN / 仿样降级
        log.append(f"bundle-fail: 临时工作目录创建失败"
                   f"（{type(exc).__name__}: {exc}），转 CDN / 仿样降级")
        return None, None, log
    with tmp_ctx as tmp:
        tmp_dir = Path(tmp)
        if npm:
            for registry in (None, MIRROR_REGISTRY):
                label = registry or "默认 registry"
                log.append(f"npm-install[{label}]: react@{react_pin} "
                           f"react-dom@{react_pin} antd@{antd_pin} "
                           f"esbuild（timeout={install_timeout:g}s）")
                cmd = [npm, "install", "--prefix", str(tmp_dir), "--no-save", "--no-audit",
                       "--no-fund", "--loglevel=error",
                       f"react@{react_pin}",
                       f"react-dom@{react_pin}",
                       f"antd@{antd_pin}",
                       "esbuild"]
                if registry:
                    cmd += ["--registry", registry]
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True,
                                          timeout=install_timeout)
                except subprocess.TimeoutExpired:
                    log.append(f"bundle-fail[{label}]: npm install 超时"
                               f"（>{install_timeout:g}s），换下一路径")
                    continue
                except OSError as exc:
                    # npm 可执行文件存在但无法执行（EACCES / 挂载 noexec /
                    # nvm shim 断链等抛 OSError）：与超时同型收口，换下一
                    # 路径重试，不让异常穿透 bundle_with_node 与 run() 落到
                    # __main__ 兜底成退出码 3 硬崩（文件头「逐级降级不硬崩」契约）
                    log.append(f"bundle-fail[{label}]: npm install 执行异常"
                               f"（{type(exc).__name__}: {exc}），换下一路径")
                    continue
                if proc.returncode != 0:
                    tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-2:]
                    log.append(f"bundle-fail[{label}]: npm install 失败（rc=%d）：%s"
                               % (proc.returncode, " / ".join(tail) or "无输出"))
                    continue
                esbuild_bin = tmp_dir / "node_modules" / ".bin" / "esbuild"
                if os.name == "nt":
                    # Windows 下 .bin/esbuild 无扩展名产物是 POSIX sh shim
                    # （npm 同步生成的 cmd.exe 形态是 .cmd 文件），由
                    # CreateProcess 直接执行必报 WinError 193：vendor 打包
                    # 路径在文档声称支持的 Windows 平台上实际不可达。显式
                    # 记平台归因，避免静默跌到 CDN/plain 层被误读为网络/
                    # 环境故障；平台问题与 registry 无关，不再重试镜像
                    log.append(f"bundle-fail[{label}]: Windows 下 .bin/esbuild 为 "
                               "POSIX sh shim 无法直接执行，本地打包路径在本平台"
                               "不可用，转本地 node_modules 路径")
                    break
                if not esbuild_bin.is_file():
                    # 「install rc=0 但 .bin/esbuild 缺失」多为平台二进制可选
                    # 依赖（@esbuild/<platform>）从 registry 拉取失败的典型形态，
                    # 属 registry 相关故障：与超时 / rc!=0 同型换镜像重试，
                    # 不在本轮直接放弃（最后一轮自然落到本地 node_modules 路径）
                    log.append(f"bundle-fail[{label}]: npm install 后无 esbuild "
                               "可执行文件（主包成功但平台二进制可选依赖可能"
                               "拉取失败），换下一路径重试")
                    continue
                entry = tmp_dir / "vendor-entry.js"
                try:
                    entry.write_text(VENDOR_ENTRY_JS, encoding="utf-8")
                    outfile = _run_esbuild(esbuild_bin, entry, tmp_dir / "vendor.js",
                                           install_timeout, log)
                except (OSError, subprocess.SubprocessError) as exc:
                    # .bin/esbuild 缺失或不可执行（esbuild 平台二进制包装安装
                    # 脚本部分失败、/tmp 以 noexec 挂载等）的 OSError 与本地
                    # 路径（下方）同型防护：不向上穿透硬崩，转下一降级路径
                    log.append(f"bundle-fail[{label}]: npm 路径执行异常"
                               f"（{type(exc).__name__}: {exc}），"
                               "转本地 node_modules 路径")
                    break
                if outfile is not None:
                    persisted = _persist_bundle(outfile, log)
                    if persisted is not None:
                        return persisted, {
                            "react": react_pin,
                            "react-dom": react_pin,
                            "antd": antd_pin,
                            "esbuild": _esbuild_version(esbuild_bin),
                        }, log
                # 打包失败或产物中转落盘失败：均与 registry 无关（同入口同
                # 依赖树，结果确定），换镜像重装重打只会白耗一轮安装超时，
                # 直接转本地路径
                log.append("bundle-fail: 打包/落盘失败与 registry 无关，"
                           "不再重试镜像 registry，转本地 node_modules 路径")
                break

        # npm 精确安装不可用 → 本地既有 node_modules 直接打包（零网络）
        local = find_local_node_modules(project)
        if local is None:
            log.append("local-modules-miss: 工程及上级目录未找到含 react+antd 的 node_modules")
            return None, None, log
        local_antd = _installed_version(local, "antd")
        local_react = _installed_version(local, "react")
        # 实测版本读取失败（package.json 损坏 / version 键缺失 / 读取竞态）
        # 回退画像 range 串：此时缓存键与产物真实内容的对应关系无法核实，
        # 以 version_unverified 显式登记（write_cache 落入 manifest），避免
        # 回退键位被当成实测版本消费；缓存仍写——作废一次成功的零网络打包
        # 产物只会把 vendor 层推向 CDN / 仿样，得不偿失
        version_unverified = local_antd is None or local_react is None
        if local_antd is None:
            local_antd = antd_version
        if local_react is None:
            local_react = react_version
        log.append(f"local-modules-hit: 复用本地 {local}（antd@{local_antd} react@{local_react}，"
                   "实际安装版本可能与画像 range 有差异，以实测为准）")
        if version_unverified:
            log.append("local-modules-version-unverified: 本地实测版本读取失败，"
                       "回退画像 range 串，manifest 标记 version_unverified")
        esbuild_bin = local / ".bin" / "esbuild"
        if os.name == "nt":
            # 与 npm 路径同款平台归因：本地 .bin 产物同样是无扩展名 POSIX
            # sh shim，Windows 下 CreateProcess 无法执行（WinError 193），
            # 显式记平台归因后按契约转 CDN / 仿样降级
            log.append("bundle-fail: Windows 下 .bin/esbuild 为 POSIX sh shim "
                       "无法直接执行，本地打包路径在本平台不可用，"
                       "转 CDN / 仿样降级")
            return None, None, log
        if not esbuild_bin.is_file():
            log.append("bundle-fail: 本地 node_modules 无 esbuild 可执行文件")
            return None, None, log
        # 本地打包：入口必须落在 node_modules 解析范围内——用其下 .cache 工作目录
        # （node_modules 通行被 gitignore，散件零风险），产物经系统临时文件中转
        work = local / ".cache" / f"fenix-proto-work-{os.getpid()}"
        outfile = None
        try:
            work.mkdir(parents=True, exist_ok=True)
            entry = work / "vendor-entry.js"
            entry.write_text(VENDOR_ENTRY_JS, encoding="utf-8")
            outfile = _run_esbuild(esbuild_bin, entry, tmp_dir / "vendor.js",
                                   install_timeout, log)
        except (OSError, subprocess.SubprocessError) as exc:
            # mkdir / 入口写入 / esbuild 执行的 OSError（权限、只读、跨设备等）
            # 不向上穿透硬崩，记 bundle-fail 后交由调用方继续 CDN / 仿样降级
            log.append(f"bundle-fail: 本地 node_modules 打包异常"
                       f"（{type(exc).__name__}: {exc}），本步放弃")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if outfile is None:
            return None, None, log
        persisted = _persist_bundle(outfile, log)
        if persisted is None:
            return None, None, log
        return persisted, {
            "react": pinned(local_react) or local_react,
            "react-dom": pinned(local_react) or local_react,
            "antd": pinned(local_antd) or local_antd,
            "esbuild": _esbuild_version(esbuild_bin),
            "version_unverified": version_unverified,
        }, log


def cdn_urls(react_version: str, antd_version: str) -> dict[str, str] | None:
    """CDN ESM 兜底资源清单（importmap 用）。

    版本未知（画像缺 version 键得到空串）时返回 None：空串照拼会产出
    ``react@``、``antd@?deps=react@,react-dom@`` 畸形 URL，探测失败原因
    也会误报成网络层问题而非版本未知，调用方据 None 跳过 CDN 层降级。
    """
    if not react_version or not antd_version:
        return None
    # pinned 提取不出精确版本时回退的原串须净化：原串来自目标工程
    # package.json（不受信），原样拼 URL 会把 </script>、引号等注入
    # importmap HTML 或破坏 importmap JSON；白名单与 cache_key._fallback
    # 同款，两处对同一输入的信任定级保持一致
    def _fallback(v: str) -> str:
        return re.sub(r"[^A-Za-z0-9._-]", "_", v)
    react = pinned(react_version) or _fallback(react_version)
    antd = pinned(antd_version) or _fallback(antd_version)
    return {
        "react": f"{CDN_BASE}/react@{react}",
        "react-dom": f"{CDN_BASE}/react-dom@{react}",
        # React 18 起 createRoot 仅由 react-dom/client 子路径导出，包根入口
        # 无该具名导出：importmap 的 "react-dom/client" 须映射到 /client 子
        # 路径入口，映射到包根会让模块脚本加载即抛 SyntaxError（cdn 层失效）
        "react-dom/client": f"{CDN_BASE}/react-dom@{react}/client",
        "antd": f"{CDN_BASE}/antd@{antd}"
                f"?deps=react@{react},react-dom@{react}",
    }


def cdn_probe(react_version: str, antd_version: str, timeout: float = CDN_TIMEOUT_SEC,
              _opener=None) -> tuple[bool, str | None]:
    """探测 CDN ESM 可达性（GET 主资源，仅校验状态码即断开，不读响应体）。失败返回 (False, 原因)。"""
    urls = cdn_urls(react_version, antd_version)
    if urls is None:
        # 版本未知：不向 esm.sh 发注定失败的无意义请求，降级原因如实落
        # 「版本未知」（经 run() 的 degradation_path 呈现），而非误导性的
        # 「HTTP 状态非 2xx」
        return False, "版本未知（画像未识别出 react/antd 版本）"
    # 除 antd 主资源外再探 react-dom/client 子路径入口：importmap 的
    # createRoot 依赖该子路径，仅探 antd 无法发现子路径映射缺失或错误
    probe_urls = (urls["antd"], urls["react-dom/client"])
    try:
        for url in probe_urls:
            if _opener is not None:
                with _opener(url, timeout=timeout) as resp:
                    ok = 200 <= resp.status < 300
            else:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "fenix-prototype-bootstrap"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    ok = 200 <= resp.status < 300
            if not ok:
                return False, "HTTP 状态非 2xx"
        return True, None
    except Exception as exc:  # 网络层任何失败都只降级，不硬崩
        return False, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# 三级降级判定（纯函数，可确定性测试）
# ---------------------------------------------------------------------------

def decide_level(*, has_supported_stack: bool, cache_hit: bool, node_ok: bool,
                 bundle_succeeded: bool, cdn_ok: bool) -> str:
    """三级降级判定：vendor 缓存 → 现打包 → CDN ESM → 纯 HTML 仿样。

    ``node_ok`` 不参与层级判定：本地 node_modules 打包路径（esbuild 为平台
    原生二进制）不依赖 node/npm，打包成功本身即证明产物可用；node_ok 仅由
    调用方用于降级路径日志（解释走了哪条打包路径）。
    """
    if not has_supported_stack:
        return "plain"
    if cache_hit:
        return "vendor"
    if bundle_succeeded:
        return "vendor"
    if cdn_ok:
        return "cdn"
    return "plain"


def vendor_script_snippet(vendor_js_rel: str) -> str:
    """vendor 层的原型引用片段：vendor.js 与原型 HTML 同目录（生成时复制）。"""
    return f'<script src="{vendor_js_rel}"></script>'


def cdn_importmap_snippet(react_version: str, antd_version: str) -> str:
    """CDN 层的原型引用片段：importmap + 模块脚本（antd 裸名映射到 esm.sh）。"""
    urls = cdn_urls(react_version, antd_version)
    if urls is None:
        # 版本未知时无 CDN 资源可映射（run() 侧 level 门下不可达，此处兜底
        # 保持返回类型契约），返回空串而非产出畸形 importmap
        return ""
    # imports 映射用 json.dumps 构造而非手工拼接：URL 内嵌版本串来自不受信
    # 画像输入，手工拼 JSON 会因引号/花括号破坏 importmap 语法或注入脚本标签
    importmap = json.dumps({
        "imports": {
            "react": urls["react"],
            "react-dom/client": urls["react-dom/client"],
            "antd": urls["antd"],
        }
    }, indent=2)
    return (
        f'<script type="importmap">\n{importmap}\n'
        "</script>\n"
        '<script type="module">\n'
        '  import * as React from "react";\n'
        '  import { createRoot } from "react-dom/client";\n'
        '  import * as antd from "antd";\n'
        "  window.React = React; window.ReactDOM = { createRoot }; window.antd = antd;\n"
        "</script>"
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run(project: Path, cache_dir: Path, offline: bool = False,
        install_timeout: float = 300.0, cdn_probe_fn=cdn_probe,
        bundle_fn=None) -> dict:
    """执行环境自检 + 缓存/打包/降级判定，返回输出 JSON（dict）。

    ``cdn_probe_fn`` / ``bundle_fn`` 为测试注入点（默认真实探测/真实打包）。
    """
    # 函数级延迟导入，单向化对 stack_profile 的依赖：stack_profile 顶层反向
    # import 本模块（复用 pinned 单源同口径），本模块若保持顶层导入，脚本以
    # __main__ 直跑时（SKILL.md §2 的调用形态）stack_profile 会发现
    # bootstrap_vendor 不在 sys.modules 而把本模块重新完整执行一遍，再次触发
    # 本导入时 stack_profile 尚停在自身导入行、build_profile 未定义 →
    # ImportError 直跑即崩。移入 run() 后导入期为单向
    # （stack_profile → bootstrap_vendor），任一脚本直跑均安全。
    from stack_profile import build_profile

    if bundle_fn is None:
        bundle_fn = bundle_with_node
    selfcheck = self_check()
    profile = build_profile(project)
    has_stack = bool(profile.get("detected"))

    react_version = antd_version = None
    if has_stack:
        react_version = profile["framework"].get("version", "")
        antd_version = profile["component_library"].get("version", "")

    degradation_path: list[str] = []
    cache_entry = None
    cache_hit = False
    if has_stack:
        query_key = cache_key(react_version, antd_version)
        hit = cache_lookup(cache_dir, react_version, antd_version)
        if hit is not None:
            cache_hit = True
            cache_entry = hit
            degradation_path.append(
                f"vendor-cache-hit: {query_key} 命中，直接复用")
        else:
            degradation_path.append(
                f"vendor-cache-miss: {query_key} 未命中，尝试现打包")
    else:
        degradation_path.append("stack-unknown: 画像识别失败，跳过缓存与打包，直落仿样")

    vendor_js = None
    bundled_versions = None
    if has_stack and not cache_hit:
        node_ok = selfcheck["node"]["available"] and selfcheck["npm"]["available"]
        if not node_ok:
            degradation_path.append("node-missing: node/npm 不可用（node 是优先条件非硬假设），"
                                    "跳过 npm 精确安装路径，尝试本地 node_modules 打包")
        vendor_js, bundled_versions, bundle_log = bundle_fn(
            project, react_version, antd_version, install_timeout)
        degradation_path.extend(bundle_log)
        if vendor_js is not None and bundled_versions is not None:
            try:
                entry = write_cache(cache_dir, bundled_versions, vendor_js,
                                    selfcheck["node"]["version"],
                                    alias_key=query_key)
            except (OSError, ValueError) as exc:
                # 缓存目录不可写（权限/只读/.fenix 被普通文件占据等）不硬崩，
                # 与「node/npm 缺失或打包失败时逐级降级」同一契约：记原因后
                # 作废本次产物，继续 CDN / 仿样降级
                degradation_path.append(
                    f"vendor-cache-write-fail: 缓存写入失败"
                    f"（{type(exc).__name__}: {exc}），本次打包产物作废，"
                    "继续 CDN / 仿样降级")
                try:
                    Path(str(vendor_js)).unlink(missing_ok=True)
                except OSError:
                    pass
                vendor_js = None
            else:
                cache_entry = {"dir": entry, "manifest": cache_manifest_read(entry)}
                degradation_path.append(f"vendor-cache-write: 已写入缓存 {entry.name}")
                # 打包产物已复制入缓存，清理系统临时落点（只清系统临时目录内的）
                try:
                    vj = Path(str(vendor_js))
                    # macOS 上 gettempdir() 返回 /var/folders/... 而 resolve()
                    # 解析符号链接后为 /private/var/folders/...，两侧须统一
                    # resolve 后再比对，否则前缀恒不匹配、临时文件泄漏
                    if Path(tempfile.gettempdir()).resolve() in vj.resolve().parents:
                        vj.unlink(missing_ok=True)
                except OSError:
                    pass

    cdn_ok = False
    cdn_reason = None
    # 探测仅在「缓存未命中且打包失败」时才有意义：cdn_ok 只在这种分支参与
    # 判定；缓存命中已定 vendor 层，探测白付网络等待且结果不会被消费
    if has_stack and not cache_hit and vendor_js is None and not offline:
        cdn_ok, cdn_reason = cdn_probe_fn(react_version, antd_version)
        degradation_path.append(
            f"cdn-probe: {'可达' if cdn_ok else '不可达（' + str(cdn_reason) + '）'}")
    elif has_stack and cache_hit:
        degradation_path.append(
            "cdn-probe: 缓存命中已定 vendor 层，跳过 CDN 探测（结果不参与判定）")
    elif has_stack and not cache_hit and vendor_js is not None:
        degradation_path.append(
            "cdn-probe: 打包成功（bundle-ok）已定 vendor 层，"
            "跳过 CDN 探测（结果不参与判定）")
    elif has_stack and offline and not cache_hit and vendor_js is None:
        degradation_path.append("cdn-probe: --offline 跳过 CDN 探测")

    level = decide_level(
        has_supported_stack=has_stack,
        cache_hit=cache_hit,
        node_ok=selfcheck["node"]["available"] and selfcheck["npm"]["available"],
        bundle_succeeded=vendor_js is not None,
        cdn_ok=cdn_ok,
    )
    if level == "plain" and has_stack:
        degradation_path.append("plain-fallback: 三级全落空 → 纯 HTML/CSS 仿样（视觉参照、无约束力）")

    assets: dict = {}
    if level == "vendor" and cache_entry is not None:
        assets = {
            "vendor_js": str((cache_entry["dir"] / "vendor.js").resolve()),
            "manifest": str((cache_entry["dir"] / "manifest.json").resolve()),
            "snippet": vendor_script_snippet("vendor.js"),
            "note": "生成原型时把 vendor.js 复制进原型目录与 HTML 同放",
        }
    elif level == "cdn":
        assets = {
            "urls": cdn_urls(react_version, antd_version),
            "snippet": cdn_importmap_snippet(react_version, antd_version),
            # importmap 裸名导入无 integrity 属性可用（SRI 不适用于 ES module
            # 映射），供应链风险只能显式标注供生成侧提示用户
            "note": "CDN 资源无完整性校验（importmap 直接执行 esm.sh 返回内容，"
                    "无 SRI）：CDN 被劫持或返回被篡改 JS 时将在浏览器执行任意代码，"
                    "生成原型时须向用户说明该风险",
        }

    ignored = git_ignored(cache_dir)
    if ignored is False:
        degradation_path.append(
            f"cache-ignore-warning: 缓存目录 {cache_dir} 未被 gitignore 覆盖，"
            "请确认在仓根运行或调整 --cache-dir，MUST NOT 使缓存入库")

    return {
        "schema": SCHEMA_VERSION,
        "ok": True,
        "level": level,
        "level_label": LEVEL_LABELS[level],
        "degradation_path": degradation_path,
        "environment": selfcheck,
        "profile": {
            "detected": profile.get("detected", False),
            "profile": profile.get("profile"),
            "react_version": react_version,
            "antd_version": antd_version,
        },
        "cache": {
            "dir": str(cache_dir),
            "hit": cache_hit,
            "entry": str(cache_entry["dir"].resolve()) if cache_entry else None,
            "manifest": cache_entry["manifest"] if cache_entry else None,
            "git_ignored": ignored,
        },
        "assets": assets,
        "generation": profile.get("generation"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fenix-prototype vendor 预打包与三级降级判定")
    parser.add_argument("--project", default=".", help="目标工程根目录（默认当前目录）")
    parser.add_argument("--cache-dir", default=".fenix/prototype-vendor",
                        help="vendor 缓存目录（默认 .fenix/prototype-vendor，gitignore 覆盖）")
    parser.add_argument("--offline", action="store_true",
                        help="跳过 CDN 探测（离线判定，缓存未命中直接落仿样）")
    parser.add_argument("--install-timeout", type=float, default=300.0,
                        help="npm install / esbuild 单步超时秒数（默认 300）")
    parser.add_argument("--output", default=None, help="判定 JSON 落盘路径（默认打印 stdout）")
    parser.add_argument("--pretty", action="store_true", help="缩进美化输出")
    args = parser.parse_args(argv)

    project = Path(args.project).expanduser()
    if not project.is_dir():
        print(json.dumps({"ok": False, "error": f"工程目录不存在：{args.project}"},
                         ensure_ascii=False), file=sys.stderr)
        return 2

    result = run(project, Path(args.cache_dir), offline=args.offline,
                 install_timeout=args.install_timeout)
    text = json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None,
                      default=str)
    if args.output:
        out_path = Path(args.output)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"ok": False, "error": f"判定 JSON 落盘失败：{exc}"},
                             ensure_ascii=False), file=sys.stderr)
            return 2
    else:
        print(text)
    return 0


if __name__ == "__main__":
    # 崩溃兜底：输出 JSON 由 SKILL.md 管线消费，未捕获异常不得退化为
    # traceback + 空 stdout。以独立退出码 3 终止并向 stderr 输出 ok:false
    # JSON（与 anchor_tools.py 同款口径，不占用 0/2 既有语义）；argparse
    # 的用法错误走 SystemExit(2)，不落入本兜底。
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False,
                          "error": f"工具自身异常：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(3)
