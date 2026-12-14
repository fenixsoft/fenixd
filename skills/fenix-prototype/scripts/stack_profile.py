#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""栈画像侦察（fenix-prototype · 任务 1.1）。

对目标工程做只读侦察，产出「栈画像 JSON」供原型生成 prompt 注入：

- 依赖清单识别组件库与版本（package.json 的 dependencies / devDependencies）；
- 主题 / 设计 token 提取（CSS 自定义属性、antd ConfigProvider theme tokens、
  tailwind 配置、DESIGN.md 摘录）；
- 画像判定：v1 实现 React+antd 画像；识别不出受支持栈时返回 ``unknown``
  并给出降级标记（纯 HTML/CSS 仿样、显式「视觉参照、无约束力」）。

零第三方依赖（python 标准库），对目标工程零写入、不要求工程可构建。
画像接口留扩展位：新栈在 ``PROFILE_PROBES`` 注册一个 probe 即可，
判定主流程与其余输出 schema 不变。

用法::

    python3 stack_profile.py --project <工程目录> [--output <path>] [--pretty]

退出码：0 = 侦察成功（含 unknown 降级画像，属正常产物）；2 = 用法/目录/落盘错误；
3 = 工具自身未捕获异常（崩溃兜底，stderr 输出 ok:false JSON）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# 同目录 skill 脚本：可精确化判定复用 bootstrap_vendor.pinned（单源同口径）。
# script 直跑时脚本目录自动在 sys.path，测试由 tests 显式插入 scripts 目录；
# 依赖单向：本模块顶层 import bootstrap_vendor，pinned 以模块属性在使用点
# 延后取值；bootstrap_vendor 对本模块的反向依赖已收口为其 run() 内函数级
# 延迟导入，导入期无循环，任一脚本直跑均安全
import bootstrap_vendor

# Windows 控制台编码兜底（proto_serve.py 同款）：画像 JSON 含从工程源文件
# 提取的任意文本（CSS 变量值、antd token 值、DESIGN.md 摘录，可含 emoji 等
# 不可 GBK 编码字符），SSH 会话/旧式控制台下 stdout 默认回落本地 ANSI 代码页
# （cp1252/cp936），print 直接 UnicodeEncodeError 崩溃（__main__ 兜底向
# stderr 输出 ok:false JSON 也可能再度编码失败）。保编码不换，仅把不可
# 编码字符替换掉。
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

SCHEMA_VERSION = "fenix-prototype/stack-profile@1"

# 扫描排除目录：永不进入（vendor/构建产物/运行时目录与本能力无关）
SKIP_DIRS = {
    "node_modules", "dist", "build", ".git", ".fenix", ".history",
    ".claude", "coverage", ".pytest_cache", "__pycache__", "vendor",
    "third_party", "thirdparty",
    # 前端框架构建产物（Next/Nuxt/SvelteKit/Storybook/Turbo/Parcel 等）
    ".next", ".output", ".nuxt", "out", "storybook-static",
    ".svelte-kit", ".turbo", ".parcel-cache",
    # Python 虚拟环境/依赖目录（前后端同仓时 site-packages 第三方包随附的
    # 样式文件会占满类别上限挤掉真实源码；前导点目录在排序中先于 src/ 入桶）
    ".venv", "venv", "env", ".tox", "site-packages",
}

# 各类别扫描的文件上限（侦察是尽力而为，不为全仓遍历烧时间）
MAX_FILES_PER_CATEGORY = 400

# 单个主题文件的读取字节上限：超出只读头部做正则匹配并在 warnings 注明截断
# （防 vendor 主题包、误提交的构建产物等巨型打包 CSS/JS 单文件读入数十 MB）
MAX_SCAN_FILE_BYTES = 2 * 1024 * 1024

# 主题相关文件扩展名
STYLE_EXTS = {".css", ".less", ".scss"}
CODE_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}


# ---------------------------------------------------------------------------
# 依赖清单识别
# ---------------------------------------------------------------------------

def find_manifest(project: Path) -> Path | None:
    """定位依赖清单。v1 支持 package.json；留扩展位（go.mod / requirements.txt 等）。"""
    candidate = project / "package.json"
    if candidate.is_file():
        return candidate
    return None


def read_dependencies(manifest: Path) -> dict[str, str]:
    """读 package.json 的 dependencies + devDependencies 合并表（name -> version range）。"""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    # JSON 语法合法但顶层非 object（如被截断重写为 [] 的清单）时按解析失败
    # 降级为空表，与下方对 block/name/version 的逐层 isinstance 校验同口径，
    # 不让 AttributeError 穿到 __main__ 兜底按「工具自身异常」收场。
    if not isinstance(data, dict):
        return {}
    deps: dict[str, str] = {}
    for key in ("dependencies", "devDependencies"):
        block = data.get(key)
        if isinstance(block, dict):
            for name, version in block.items():
                if isinstance(name, str) and isinstance(version, str):
                    deps.setdefault(name, version)
    return deps


# ---------------------------------------------------------------------------
# 栈判定（probe 注册表 = 扩展位）
# ---------------------------------------------------------------------------

class StackProbe:
    """单个栈的判定探针。新栈支持：子类化并注册进 ``PROFILE_PROBES``。"""

    name: str = ""

    def detect(self, deps: dict[str, str]) -> dict | None:
        """命中返回画像要素 dict，未命中返回 None。"""
        raise NotImplementedError


class ReactAntdProbe(StackProbe):
    """v1：React + antd 浏览器组件栈（本仓 dashboard 吃狗粮实证）。"""

    name = "react-antd"

    def detect(self, deps: dict[str, str]) -> dict | None:
        if "react" not in deps or "antd" not in deps:
            return None
        react_version = deps["react"]
        antd_version = deps["antd"]
        confidence = "high" if "react-dom" in deps else "low"
        framework = {"name": "react", "version": react_version}
        if "react-dom" in deps:
            framework["dom_version"] = deps["react-dom"]
        # 可精确化判定与 bootstrap_vendor.pinned 单源同口径：含范围比较操作符
        # （< / >）、OR（||）或任意空白分隔的复合 range 返回 None，须提前标注
        # vendor/CDN 降级提示，避免降级被笼统的安装失败掩盖
        unpinnable = [
            f"{dep}@{version}" for dep, version in (
                ("react", react_version), ("antd", antd_version),
            ) if bootstrap_vendor.pinned(version) is None
        ]
        detected = {
            "profile": self.name,
            "framework": framework,
            "component_library": {"name": "antd", "version": antd_version},
            "confidence": confidence,
        }
        if unpinnable:
            # 画像层面标注形态，避免下游 vendor/CDN 降级被笼统的安装失败掩盖
            detected["warnings"] = [
                "版本 range 不可精确化（" + "、".join(unpinnable)
                + "）：vendor/CDN 路径可能降级",
            ]
        return detected


#: 探针注册表（顺序即优先级）。扩展新栈在此追加，不改判定主流程。
PROFILE_PROBES: list[StackProbe] = [ReactAntdProbe()]


# ---------------------------------------------------------------------------
# 主题 / 设计 token 提取
# ---------------------------------------------------------------------------

def _iter_pruned_files(project: Path):
    """按 SKIP_DIRS 在遍历层剪枝的文件枚举（排除目录整棵不进入遍历）。

    os.walk + ``dirs[:]`` 就地剪枝使 node_modules/.git/dist 等巨型目录在
    枚举阶段即被跳过，而非全树枚举产出后再逐路径过滤（侦察尽力而为，
    不为全仓遍历烧时间）。目录与文件名排序保证遍历顺序确定。
    """
    for root, dirs, names in os.walk(project):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            yield Path(root) / name


def _iter_source_files(
    project: Path,
    exts: set[str],
    limit: int = MAX_FILES_PER_CATEGORY,
    *,
    files: list[Path],
):
    """受控遍历：在预遍历清单上按扩展名过滤并套用上限（顺序稳定）。

    ``files`` 必传：传入 ``_walk_source_files`` 产出的已预遍历清单
    （已按 SKIP_DIRS 剪枝、分桶封顶），供同一画像内的多个收集器共享
    一次遍历结果；本函数不再自带全树遍历兜底，避免同一文件里并存
    「全树物化排序」与「单次受控遍历」两套纪律。
    """
    count = 0
    for path in files:
        if not path.is_file():
            continue
        if path.suffix.lower() not in exts:
            continue
        count += 1
        if count > limit:
            break
        yield path


def _walk_source_files(project: Path) -> tuple[list[Path], bool]:
    """单次受控遍历，产出跳过 SKIP_DIRS 的文件清单（顺序稳定，尽力而为）。

    遍历即按扩展名分桶（仅收集下游收集器消费的样式/代码两类）并套用
    ``MAX_FILES_PER_CATEGORY`` 上限，不把整棵文件树物化进内存；排除目录在
    遍历层剪枝（node_modules 等整棵不进入），桶内按路径排序保证确定性。
    返回 ``(清单, 是否因上限截断)``。
    """
    style: list[Path] = []
    code: list[Path] = []
    truncated = False
    for path in _iter_pruned_files(project):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in STYLE_EXTS:
            bucket = style
        elif suffix in CODE_EXTS:
            bucket = code
        else:
            continue
        if len(bucket) >= MAX_FILES_PER_CATEGORY:
            truncated = True
            if (len(style) >= MAX_FILES_PER_CATEGORY
                    and len(code) >= MAX_FILES_PER_CATEGORY):
                break
            continue
        bucket.append(path)
        if (len(style) >= MAX_FILES_PER_CATEGORY
                and len(code) >= MAX_FILES_PER_CATEGORY):
            break
    return sorted(style) + sorted(code), truncated


def _read_text_capped(
    path: Path, project: Path, warnings: list[str] | None = None
) -> str:
    """读取单个主题源文件内容做正则匹配；超过 ``MAX_SCAN_FILE_BYTES`` 只读头部。

    侦察尽力而为：vendor 主题包、误提交的构建产物等巨型打包 CSS/JS 单文件
    即可读入数十 MB，与「不为全仓遍历烧时间/内存」的定位不符，故超出上限只
    保留头部（``:root`` 级自定义属性与 theme.token 配置通常集中在文件前部），
    并在 ``warnings`` 注明截断，避免下游把截断后的提取结果误当全量画像。
    """
    try:
        if path.stat().st_size <= MAX_SCAN_FILE_BYTES:
            return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    try:
        with open(path, "rb") as fh:
            head = fh.read(MAX_SCAN_FILE_BYTES)
    except OSError:
        return ""
    if warnings is not None:
        rel = path.relative_to(project).as_posix()
        warnings.append(
            f"主题文件超过 {MAX_SCAN_FILE_BYTES // (1024 * 1024)}MB 上限，"
            f"仅读取头部做 token 提取：{rel}"
        )
    # 头部按字节截断可能切断多字节字符，errors="replace" 兜底
    return head.decode("utf-8", errors="replace")


#: 只提取「视觉约束相关」的 CSS 自定义属性（前缀命中即收，防 token 表爆炸）。
#: 值不强制以 ``;`` 收尾（末条声明可省略分号）；排除 ``{}`` 与换行，
#: 防无分号时跨声明吞并后续内容。
_INTERESTING_CUSTOM_PROP = re.compile(
    r"--([a-z0-9-]*(?:primary|accent|background|foreground|radius|font|muted|border|"
    r"card|popover|secondary|destructive|ring|input|chart|sidebar)[a-z0-9-]*)\s*:\s*([^;{}\n]+)",
    re.IGNORECASE,
)

# antd ConfigProvider theme tokens：``token: { colorPrimary: '#xxx', ... }``
_ANTD_TOKEN_BLOCK = re.compile(r"token\s*:\s*\{([^{}]*)\}", re.DOTALL)
# 值捕获允许完整吞下括号组（``\([^)]*\)`` 优先于单字符类匹配）：antd token
# 大量使用带逗号的颜色函数值（如 ``colorText: 'rgba(0, 0, 0, 0.88)'``），
# 若值遇逗号即停会把残值（``rgba(0``）当合法颜色传给下游，生成损坏的视觉约束。
# 两分支首字符集互斥（第二分支排除括号，括号只能走 ``\([^)]*\)`` 分支，
# code-review item 954a33a5458a）：消除同位置双歧义后匹配退化为线性，畸形
# token 块（长串无闭合括号）不再触发每个值起点一次 O(n) 失败扫描的平方级
# 放大。行为面变化：未闭合括号的残值（如 ``rgba(0``）不再被捕获为「合法」
# 值传下游（整体不匹配即跳过该 token），与上方防残值入画像的初衷一致。
_ANTD_TOKEN_KEY = re.compile(
    r"(color[A-Za-z]+|borderRadius[A-Za-z]*|fontSize[A-Za-z]*)\s*:\s*['\"]?"
    r"((?:\([^)]*\)|[^,'\"}\n()])+)"
)

#: token 块长度上限（字符）：合法 theme.token 配置远小于此；超长块只可能
#: 是压缩产物误入 token 块等病态形态，跳过不做提取——线性化后病态块上
#: 仍存在按 key 起点数量放大的扫描面，此处兜底（code-review item
#: 954a33a5458a 第二道防线）。
_MAX_TOKEN_BLOCK_CHARS = 64 * 1024

# fontFamily 的标准写法是逗号分隔的字体栈（如 ``'Segoe UI', -apple-system,
# sans-serif``），不能套用上方「值遇逗号即停」的捕获口径（栈会被截断成
# 首段，首字符即引号时甚至整体丢失）：放宽为整行捕获，止于换行 / 块结束 /
# 下一 token 键（单行块内逗号分隔的后续 token），混入的结尾逗号由
# _clean_font_stack 剥掉。
_ANTD_TOKEN_FONTFAMILY = re.compile(
    r"(fontFamily)\s*:\s*([^\n}]+?)\s*(?=[}\n]|$|,[ \t]*[A-Za-z]+[ \t]*:)"
)


def _clean_font_stack(value: str) -> str:
    """剥掉 fontFamily 捕获混入的结尾逗号与成对外层引号，保留栈内逗号。"""
    cleaned = value.strip().rstrip(",").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "'\"":
        cleaned = cleaned[1:-1].strip()
    return cleaned


def extract_css_custom_props(
    project: Path,
    files: list[Path] | None = None,
    warnings: list[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """提取 CSS 自定义属性（less/scss/css 同口径），返回 (tokens, sources)。

    收集口径是全文件按名称前缀命中即收（含局部/主题覆盖块，如 ``.dark``
    主题覆盖、组件类内局部 token），不定位 ``:root`` 块：下游勿把主题局部
    覆盖值当全局基调，整体按「快照、非生效值」解读。
    键名保留原始大小写：CSS 自定义属性名按规范大小写敏感，统一转小写会让
    下游按画像生成 ``var(--xxx)`` 时引用不存在的变量而静默回退；去重另用
    小写键比较。
    """
    tokens: dict[str, str] = {}
    seen_lower: set[str] = set()
    sources: list[str] = []
    if files is None:
        # 外部直调未传清单时同样走 _walk_source_files 的单次受控遍历
        # （分桶封顶、不物化整棵文件树）；截断标记与 unknown 画像同口径不消费。
        files, _ = _walk_source_files(project)
    for path in _iter_source_files(project, STYLE_EXTS, files=files):
        text = _read_text_capped(path, project, warnings)
        found = {f"--{name.strip()}": value.strip()
                 for name, value in _INTERESTING_CUSTOM_PROP.findall(text)}
        if found:
            # 先扫到的文件优先（sorted 遍历保证确定性）；不覆盖已有键。
            # 注意这是「先到优先的快照」口径，非 CSS 层叠生效值：跨文件
            # 重复声明同一 token（如基础主题 + 覆盖主题）时，真实层叠顺序
            # 中后加载文件的声明会覆盖先加载的，而 sorted 路径顺序只是
            # 确定性近似、不等于真实加载顺序，快照可能收录已被覆盖的旧值。
            # 文件内重复声明则相反（dict 推导后出现覆盖先出现），两层级
            # 口径并存，消费侧按「快照、非生效值」解读。
            # 去重按小写比较：--PrimaryColor 与 --primarycolor 视为同一声明，
            # 收录先扫到的原始大小写键，保证下游 var() 引用可还原。
            for key, value in found.items():
                lower = key.lower()
                if lower in seen_lower:
                    continue
                seen_lower.add(lower)
                tokens[key] = value
            rel = path.relative_to(project).as_posix()
            if rel not in sources:
                sources.append(rel)
    return tokens, sources


def extract_antd_tokens(
    project: Path,
    files: list[Path] | None = None,
    warnings: list[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """提取代码里 antd ConfigProvider 的 theme.token 配置，返回 (tokens, sources)。"""
    tokens: dict[str, str] = {}
    sources: list[str] = []
    if files is None:
        # 外部直调未传清单时同样走 _walk_source_files 的单次受控遍历
        # （分桶封顶、不物化整棵文件树）；截断标记与 unknown 画像同口径不消费。
        files, _ = _walk_source_files(project)
    for path in _iter_source_files(project, CODE_EXTS, files=files):
        text = _read_text_capped(path, project, warnings)
        if "token" not in text:
            continue
        found: dict[str, str] = {}
        for block in _ANTD_TOKEN_BLOCK.findall(text):
            if len(block) > _MAX_TOKEN_BLOCK_CHARS:
                continue
            for key, value in _ANTD_TOKEN_KEY.findall(block):
                found.setdefault(key, value.strip())
            for key, value in _ANTD_TOKEN_FONTFAMILY.findall(block):
                found.setdefault(key, _clean_font_stack(value))
        if found:
            # 跨文件先到优先：与 extract_css_custom_props 同口径的「快照、
            # 非运行时实际生效值」（antd theme.token 以代码中最终执行的
            # ConfigProvider 配置为准，本快照按先扫到的文件收录）；文件内
            # 同键重复由 found.setdefault 逐条填充，同样是先到先得（后出现
            # 的同键值被丢弃），两层级优先方向一致；css 收集器文件内则是
            # dict 推导后出现覆盖先出现，两处文件内口径方向相反，消费侧
            # 均按「快照、非生效值」解读
            for key, value in found.items():
                tokens.setdefault(key, value)
            rel = path.relative_to(project).as_posix()
            if rel not in sources:
                sources.append(rel)
    return tokens, sources


_DESIGN_DOC_CANDIDATES = ("DESIGN.md", "docs/DESIGN.md", "doc/DESIGN.md")
_DESIGN_KEYWORD = re.compile(
    r"颜色|色彩|配色|字体|字号|间距|圆角|布局|color|colour|font|spacing|radius|layout",
    re.IGNORECASE,
)


def extract_design_doc(
    project: Path, warnings: list[str] | None = None
) -> dict | None:
    """提取 DESIGN.md 摘录（标题 + 含视觉关键词的行，封顶 40 行）。

    读取复用 ``_read_text_capped``：截断纪律与主题文件同口径（2MB 上限），
    误把大型生成产物命名为 DESIGN.md 时只读头部并在 ``warnings`` 注明，
    读取防线不在同一文件内出现两套口径。
    """
    for rel in _DESIGN_DOC_CANDIDATES:
        path = project / rel
        if not path.is_file():
            continue
        lines = _read_text_capped(path, project, warnings).splitlines()
        extract: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#") or _DESIGN_KEYWORD.search(stripped):
                extract.append(stripped)
            if len(extract) >= 40:
                break
        return {"path": rel, "extract": extract}
    return None


# ---------------------------------------------------------------------------
# 画像组装
# ---------------------------------------------------------------------------

def build_profile(project: Path) -> dict:
    """组装栈画像 JSON（识别失败返回 unknown + 降级标记，不抛错）。"""
    warnings: list[str] = []
    manifest = find_manifest(project)

    if manifest is None:
        return _unknown_profile(
            project,
            [f"未找到依赖清单 package.json：{project}"],
        )

    deps = read_dependencies(manifest)
    if not deps:
        return _unknown_profile(project, ["依赖清单存在但未能解析出任何依赖项"])

    detected: dict | None = None
    for probe in PROFILE_PROBES:
        detected = probe.detect(deps)
        if detected is not None:
            break

    if detected is None:
        return _unknown_profile(
            project,
            ["依赖清单未识别出受支持的浏览器组件库（v1 支持 React+antd）"],
        )

    # probe 在 detect 阶段标记的形态提示（如版本 range 不可精确化）并入画像 warnings
    warnings.extend(detected.get("warnings") or [])

    # 一次受控遍历，三类收集器共享（侦察是尽力而为，不为全仓遍历烧三遍时间）
    walked, walk_truncated = _walk_source_files(project)
    css_tokens, css_sources = extract_css_custom_props(project, walked, warnings)
    antd_tokens, antd_sources = extract_antd_tokens(project, walked, warnings)
    design_doc = extract_design_doc(project, warnings)
    if walk_truncated:
        warnings.append("源文件扫描达到类别上限，主题/样例收集已截断（侦察尽力而为）")

    # low-confidence 告警在 profile 构造前并入（code-review item ba5e156c091e）：
    # 构造后再 append 仅因字典持有同一 list 引用才进入输出，后置突变与构造点
    # 分离，后续重构（移构造/拷贝列表）易静默丢失该告警。
    if detected["confidence"] == "low":
        warnings.append("检测到 react + antd 但未发现 react-dom，渲染入口需生成时确认")

    profile = {
        "schema": SCHEMA_VERSION,
        "profile": detected["profile"],
        "detected": True,
        "confidence": detected["confidence"],
        "framework": detected["framework"],
        "component_library": detected["component_library"],
        "theme": {
            "css_custom_props": css_tokens,
            "antd_tokens": antd_tokens,
            "sources": css_sources + antd_sources,
        },
        "design_doc": design_doc,
        "samples": _sample_pages(project, walked),
        "generation": {
            "mode": "real-components",
            "binding": "binding",
            "annotation": None,
        },
        "degradation": None,
        "warnings": warnings,
    }
    return profile


def _unknown_profile(project: Path, reasons: list[str]) -> dict:
    """unknown 画像：显式降级为纯 HTML/CSS 仿样并标注无约束力。"""
    # 与 detected 路径同口径：复用 _walk_source_files 的单次受控遍历
    # （分桶封顶、不物化整棵文件树）；walk 截断标记不进入 unknown 画像输出。
    warnings = list(reasons)
    walked, _ = _walk_source_files(project)
    return {
        "schema": SCHEMA_VERSION,
        "profile": "unknown",
        "detected": False,
        "confidence": "none",
        "framework": None,
        "component_library": None,
        "theme": {"css_custom_props": {}, "antd_tokens": {}, "sources": []},
        "design_doc": extract_design_doc(project, warnings),
        "samples": _sample_pages(project, walked),
        "generation": {
            "mode": "plain-html",
            "binding": "none",
            "annotation": "视觉参照、无约束力",
        },
        "degradation": {
            "level": "plain-html",
            "reasons": reasons,
        },
        "warnings": warnings,
    }


#: 现有页面样例：按路径段匹配（任一路径段等于页面目录名），封顶 8 个。
#: 整段比较避免裸子串误命中（如 myapp/、webapp/ 含 "app/"、settings/pages-config/ 含 "pages/"）。
_PAGE_DIR_SEGMENTS = {"app", "pages", "routes", "views"}


def _sample_pages(project: Path, files: list[Path] | None = None) -> list[str]:
    samples: list[str] = []
    if files is None:
        # 与其余收集器同口径：未传清单时走 _walk_source_files 单次受控遍历。
        files, _ = _walk_source_files(project)
    for path in _iter_source_files(project, CODE_EXTS,
                                   limit=MAX_FILES_PER_CATEGORY, files=files):
        rel = path.relative_to(project).as_posix()
        if set(rel.split("/")) & _PAGE_DIR_SEGMENTS:
            samples.append(rel)
            if len(samples) >= 8:
                break
    return samples


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fenix-prototype 栈画像侦察")
    parser.add_argument("--project", default=".", help="目标工程根目录（默认当前目录）")
    parser.add_argument("--output", default=None, help="画像 JSON 落盘路径（默认打印 stdout）")
    parser.add_argument("--pretty", action="store_true", help="缩进美化输出")
    args = parser.parse_args(argv)

    project = Path(args.project).expanduser()
    if not project.is_dir():
        print(json.dumps({"ok": False, "error": f"工程目录不存在：{args.project}"},
                         ensure_ascii=False), file=sys.stderr)
        return 2

    profile = build_profile(project)
    text = json.dumps(profile, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.output:
        out_path = Path(args.output)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"ok": False, "error": f"画像落盘失败：{exc}"},
                             ensure_ascii=False), file=sys.stderr)
            return 2
    else:
        print(text)
    return 0


if __name__ == "__main__":
    # 崩溃兜底：画像 JSON 由管线按退出码消费，未捕获异常不得退化为
    # traceback + 未登记退出码。与同目录 anchor_tools.py / bootstrap_vendor.py
    # 同款口径：独立退出码 3 + stderr ok:false JSON，不占用 0/2 既有语义；
    # argparse 的用法错误走 SystemExit(2)，不落入本兜底。
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False,
                          "error": f"工具自身异常：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        sys.exit(3)
