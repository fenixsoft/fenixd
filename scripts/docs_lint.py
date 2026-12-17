#!/usr/bin/env python3
"""docs_lint.py — 帮助文档机械检查器（expand-help-docs-coverage-ux 4.1）。

对 docs/help/ 全目录执行五项检查，任一失败以非零退出码结束并逐条输出违规
（文件路径 + 行号 + 违规描述）：

1. 相对链接解析：`.md` 文件内指向 `.md` 的相对链接（含 `../` 前缀）解析到
   真实存在的文件（以当前文档所在目录为基，与帮助中心前端页内导航同口径）；
2. 锚点解析：链接中的 `#锚点` 片段能在目标文档的标题 slug 中找到——slug
   算法与帮助中心前端渲染的 heading id 一致（design D6：小写化、去标点保留
   CJK、空白转连字符、重复标题 -1/-2 去重；前端单源
   core/dashboard/static/src/pages/help/helpUtils.ts，两端一致性由本检查器
   对全库零违规基线回归兜底）；
3. 图片在场：`![...](相对路径)` 引用的图片文件存在于 docs/help/ 目录树内；
4. 哨兵值双写检测：内置哨兵清单（design D4，每条 = 正则模式 + 口径描述 +
   基准文件），哨兵口径在基准文件之外的文档命中即告警（列出全部命中位置）；
5. 知识页↔代码一致性：spec/knowledge/domains/docs-help/ 知识页引用的代码
   锚点（反引号 `file.py` + 括注符号名形态）在代码树中能检索到同名文件与
   符号（只校验存在性，不校验行号漂移——design D5）。

独立运行：``python3 scripts/docs_lint.py``（对当前仓库跑全量检查）。
pytest 门：tests/test_docs_lint.py 包装本模块入口，随 full-suite 执行。

新增哨兵的维护口径见知识页 spec/knowledge/domains/docs-help/docs-lint.md：
新数值口径入哨兵是文档任务的伴随动作。
"""
from __future__ import annotations

import argparse
import posixpath
import re
import sys
from collections.abc import Iterator
from pathlib import Path

# 仓库根（scripts/ 上一级）；docs/help 与知识页目录均由其派生，测试可注入覆盖
REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs" / "help"
KNOWLEDGE_DIR = REPO_ROOT / "spec" / "knowledge" / "domains" / "docs-help"

# 排除目录：图片资产不作为文档参与扫描
EXCLUDED_DIRS = {"images"}

# 哨兵清单（design D4）：正则模式匹配「键名 + 数值口径声明（缺省/默认/模板）」
# 的同行形态——只拦口径声明双写，放过键名指路与现象举例（如 FAQ 的
# `shutdown_drain_seconds: 0` 处置例子），保证零误报。基准文件 = P1 重叠内容
# 单源收敛后的唯一数值口径文档（治理数值 → 07；配置数值 → 09-config）。
SENTINELS: list[dict] = [
    {
        "pattern": r"escalation_cooldown_minutes[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "Administrator 唤起冷却期（admin.escalation_cooldown_minutes）数值口径",
        "baseline": "guides/07-governance-safeguards.md",
    },
    {
        "pattern": r"impl_run_budget[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "实现尝试预算（agents.impl_run_budget）数值口径",
        "baseline": "reference/09-config.md",
    },
    {
        "pattern": r"max_turns[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "run 最大轮数（agents.max_turns）数值口径",
        "baseline": "reference/09-config.md",
    },
    {
        "pattern": r"daily_run_limit[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "每日运行上限（agents.daily_run_limit）数值口径",
        "baseline": "reference/09-config.md",
    },
    {
        "pattern": r"shutdown_drain_seconds[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "计划性关停排水窗（admin.shutdown_drain_seconds）数值口径",
        "baseline": "reference/09-config.md",
    },
]

# 知识页代码锚点形态：反引号代码路径 + 紧随全角括注的符号清单（/ 分隔）。
# 仅校验 .py/.ts/.tsx/.mjs/.sh/.yaml/.yml/.json 代码后缀路径（.md 为文档互引，
# 归帮助文档链接检查口径，不在本检查器范围）。
_CODE_PATH_RE = re.compile(r"`([^`\n]+\.(?:py|ts|tsx|mjs|sh|yaml|yml|json))`(?:\s*（([^）\n]*)）)?")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")

# markdown 提取正则（与前端解析同口径的常见形态子集）
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")

# ── 第⑥项「可读性与读者身份」规则（rewrite-help-docs-for-users）─────────────
# R1 规范语言：词边界用 ASCII 标识符边界（不用 \b——CJK 属 \w，紧邻中文的
# "框架MUST" 在 \b 下无边界会漏报）
_R1_RE = re.compile(
    r"(?<![A-Za-z0-9_])(MUST NOT|MUST|SHALL|SHOULD NOT|SHOULD|REQUIRED)(?![A-Za-z0-9_])"
)
# R2 源码行号锚：反引号内 `:4126` / `L4126`，以及 path.py:123 形态
_R2_INLINE_RE = re.compile(r"`([^`\n]+)`")
_R2_TICK_RE = re.compile(r"^[:L][0-9]{2,5}$")
_R2_PATH_RE = re.compile(r"[\w./-]+\.(?:py|ts|tsx|js|mjs):\d+")
# R3 内部 SPEC slug：动词前缀 + 至少两段 kebab；fix-/evo- 不命中
_R3_RE = re.compile(
    r"(?<![a-z0-9-])"
    r"(?:add|remove|restructure|expand|revise|redesign|interrupt|refactor)"
    r"(?:-[a-z0-9]+){2,}(?![a-z0-9-])"
)
# R4 私有符号 / R5 源码模块路径：反引号内形态
_R4_RE = re.compile(r"^_[A-Za-z0-9_]+$")
_R5_RE = re.compile(r"^(?:core|tests|scripts)/\S*$")

READABILITY_EXEMPT_FILES = {"CHANGELOG.md"}


def is_readability_exempt(rel: str) -> bool:
    """R4/R5 豁免面：reference/ 目录全部文档与根级 CHANGELOG.md。
    英文覆盖层 en/<同名路径> 继承中文稿的豁免面（bilingual-help-docs：豁免按内容类别
    而非语言判定）。"""
    rel = rel.replace("\\", "/")
    rel = rel[3:] if rel.startswith("en/") else rel
    return rel.startswith("reference/") or rel in READABILITY_EXEMPT_FILES


def _iter_inline_code(line: str) -> Iterator[str]:
    """产出行内反引号代码片段内容（不跨行；未闭合反引号按字面忽略）。"""
    for m in _R2_INLINE_RE.finditer(line):
        yield m.group(1)


def check_r1_spec_language(line: str, exempt: bool = False) -> list[str]:
    """R1 规范语言（无豁免）：MUST / MUST NOT / SHALL / SHOULD / REQUIRED。"""
    return _R1_RE.findall(line)


def check_r2_line_anchor(line: str, exempt: bool = False) -> list[str]:
    """R2 源码行号锚（无豁免）：反引号内 `:4126`/`L4126` 与 path.py:123。"""
    hits: list[str] = []
    for token in _iter_inline_code(line):
        stripped = token.strip()
        if _R2_TICK_RE.match(stripped):
            hits.append(stripped)
    for m in _R2_PATH_RE.finditer(line):
        hits.append(m.group(0))
    return hits


def check_r3_internal_slug(line: str, exempt: bool = False) -> list[str]:
    """R3 内部 SPEC slug（无豁免）：动词前缀 + ≥2 段 kebab。"""
    return _R3_RE.findall(line)


def check_r4_private_symbol(line: str, exempt: bool = False) -> list[str]:
    """R4 私有符号：反引号内以 `_` 开头的标识符（查阅面豁免）。"""
    if exempt:
        return []
    return [
        token
        for token in _iter_inline_code(line)
        if _R4_RE.match(token.strip())
    ]


def check_r5_source_path(line: str, exempt: bool = False) -> list[str]:
    """R5 源码模块路径：反引号内 core/、tests/、scripts/ 开头（查阅面豁免）。"""
    if exempt:
        return []
    return [
        token
        for token in _iter_inline_code(line)
        if _R5_RE.match(token.strip())
    ]


READABILITY_RULES: list[tuple[str, str, object]] = [
    ("R1", "规范语言", check_r1_spec_language),
    ("R2", "源码行号锚", check_r2_line_anchor),
    ("R3", "内部 SPEC slug", check_r3_internal_slug),
    ("R4", "私有符号", check_r4_private_symbol),
    ("R5", "源码模块路径", check_r5_source_path),
]

# ── 第⑦项「文风」规则（2026-12-16 用户裁决 F1–F9，去 AI 味回潮守卫）──────────
# 行级规则（S1–S3）逐行报；文档级规则（S4–S9）每篇至多各报一条，附量测值。
_S2_RE = re.compile(r"读完这篇，你能|读完这篇你能回答")
_S3_RE = re.compile(r"什么时候你会用到|对用户意味着什么|问题是[^。\n]{0,40}所以")
_S4_RE = re.compile(r"^[-*]\s+\*\*[^*]+\*\*\s*[：:]")
_S7_RE = re.compile(r"[一二两三四五六七八九十]+\s*[类件步层种条个道重番]")
_S8_RE = re.compile(r"[^、\n]{1,12}、[^、\n]{1,12}、[^、\n]{1,12}(?![、])")
STYLE_DENSITY_EXEMPT = ("reference/", "runbooks/")
STYLE_DENSITY_FILES_EXEMPT = {"CHANGELOG.md"}
STYLE_LIMITS = {"S5": ("全角冒号", 8.0), "S6": ("全角括号", 6.0), "S7": ("数字前缀名词", 1.5), "S8": ("三项并列", 2.0)}
STYLE_BOLDLEAD_MAX = 5
STYLE_ONESENT_RUN = 3
# 有序列表行：1–2 位数字序号 +「.」或「)」+ 空格（_style_prose_paragraphs 剔除
# 列表行用；三位数及以上序号在常规文档中不产生，两位数「10. 」是常见形态）
_OL_RE = re.compile(r"^\d{1,2}[.)] ")


def is_style_density_exempt(rel: str) -> bool:
    """S5–S8 密度豁免面：查阅面（reference/、runbooks/）与根级 CHANGELOG.md；
    英文覆盖层 en/ 同路径继承同等豁免。"""
    rel = rel.replace("\\", "/")
    rel = rel[3:] if rel.startswith("en/") else rel
    return rel.startswith(STYLE_DENSITY_EXEMPT) or rel in STYLE_DENSITY_FILES_EXEMPT


def _style_prose_paragraphs(content: str) -> list[tuple[int, str]]:
    """从（非代码块）行流中切出正文段落 [(起始行号, 段落文本)]：剔除标题、表格行、
    列表/引用行；密度与单句段落判定都以此为基。"""
    lines = list(_iter_prose_lines(content))
    paras: list[tuple[int, str]] = []
    cur: list[str] = []
    start = 0
    def flush():
        nonlocal cur
        if cur:
            paras.append((start, "\n".join(cur)))
        cur = []
    for lineno, bare in lines:
        # 图片行（![alt](src)）与 HTML 注释不是正文段落，不计单句段落；有序
        # 列表行判定改用 _OL_RE 正则（code-review item a2812a3938a6）——旧
        # bare[:2] 切片判定只认「N. 」三字符形态，「10. 」及以上两位数序号行
        # 被当正文段落参与 S9 单句段落统计（旧判定还会误剔「10 分钟后超时」
        # 这类裸两位数字开头的正文行，新口径一并纠正）
        if not bare or bare.startswith(("#", "|", "-", "*", ">", "+", "![", "<!--")) or _OL_RE.match(bare):
            flush()
            continue
        if not cur:
            start = lineno
        cur.append(bare)
    flush()
    return paras


def _count_sentences(text: str) -> int:
    """句数：中文终止标点，或 ASCII `.!?` 后接空白/行尾（英文段落；小数与版本号
    如 v0.2.31 后无空白不切——bilingual-help-docs 英文覆盖层若只按中文标点切，
    每段恒 1 句会让 S9 对任何三段英文连续误报）。"""
    parts = re.split(r"[。！？]|(?<=[.!?])\s+", text)
    return len([s for s in parts if len(s.strip()) >= 2])


def check_style(rel: str, content: str) -> list[str]:
    """第⑦项文风：S1 破折号 / S2 公式化开头 / S3 模板句式（行级，含代码块）；
    S4 粗体前导列表 ≤5；S5–S8 密度（千字，查阅面豁免）；S9 连续单句段落 ≥3。"""
    out: list[str] = []
    for lineno, raw in enumerate(content.split("\n"), start=1):
        if "——" in raw:
            out.append(f"{rel}:{lineno} 文风 S1 破折号：全角「——」改逗号/句号/括号/冒号")
        if _S2_RE.search(raw):
            out.append(f"{rel}:{lineno} 文风 S2 公式化开头：删「读完这篇，你能…」句式")
        for hit in _S3_RE.findall(raw):
            out.append(f"{rel}:{lineno} 文风 S3 模板句式：{hit[:24]}")
    prose = list(_iter_prose_lines(content))
    bold = [(n, b) for n, b in prose if _S4_RE.match(b)]
    if len(bold) > STYLE_BOLDLEAD_MAX:
        out.append(f"{rel}:{bold[STYLE_BOLDLEAD_MAX][0]} 文风 S4 粗体前导列表：{len(bold)} 条 > {STYLE_BOLDLEAD_MAX}，改表格或自然段")
    paras = _style_prose_paragraphs(content)
    # 密度基数与文风指标脚本同口径：非代码块行剔标题与表格行，保留列表/引用行与行内代码
    body = "\n".join(b for _, b in prose if not b.startswith(("#", "|")))
    chars = len(re.sub(r"\s", "", body)) or 1
    k = chars / 1000
    # 密度对极短文档无统计意义（测试夹具、索引页）：正文 < 300 字不判 S5–S8
    if not is_style_density_exempt(rel) and chars >= 300:
        counts = {
            "S5": len(re.findall("：", body)) / k,
            "S6": len(re.findall("（", body)) / k,
            "S7": len(_S7_RE.findall(body)) / k,
            "S8": len(_S8_RE.findall(body)) / k,
        }
        for sid, (name, lim) in STYLE_LIMITS.items():
            if counts[sid] > lim:
                out.append(f"{rel}:1 文风 {sid} {name}：{counts[sid]:.1f}/千字 > {lim}（{int(chars)} 字）")
    run = best = run_start = 0
    best_start = 0
    for lineno, ptext in paras:
        if _count_sentences(ptext) <= 1:
            run += 1
            if run == 1:
                run_start = lineno
            if run > best:
                best, best_start = run, run_start
        else:
            run = 0
    if best >= STYLE_ONESENT_RUN:
        out.append(f"{rel}:{best_start} 文风 S9 连续单句段落：{best} 段（阈值 {STYLE_ONESENT_RUN}），合并为多句段落")
    return out


def github_slug(text: str) -> str:
    """GitHub 风格 slug：小写化、去标点（保留 Unicode 字母/数字/空格/连字符/
    下划线，CJK 保留）、空白转连字符；剔除后为空回退 "section"（与前端
    helpUtils.githubSlug 同算法，D6 单源约定）。"""
    slug = text.strip().lower()
    slug = re.sub(r"[^\w\s-]", "", slug, flags=re.UNICODE)
    slug = re.sub(r"\s+", "-", slug)
    return slug or "section"


def _iter_prose_lines(content: str) -> Iterator[tuple[int, str]]:
    """逐行产出 (行号, 去前导空格行)，跳过围栏代码块（```/~~~，缩进≤3 开合）
    与缩进≥4 的代码块行——标题提取（检查 2）与链接/图片扫描（检查 1/3）共用
    的代码块行过滤器，代码块内示例型 markdown 链接/图片/`#` 行不参与判定。"""
    in_fence = False
    fence_marker = ""
    for lineno, raw_line in enumerate(content.split("\n"), start=1):
        expanded = raw_line.replace("\t", "    ")
        bare = expanded.lstrip(" ")
        indent = len(expanded) - len(bare)
        if indent <= 3 and bare.startswith(("```", "~~~")):
            marker = bare[:3]
            if not in_fence:
                in_fence, fence_marker = True, marker
            elif marker == fence_marker:
                in_fence, fence_marker = False, ""
            continue
        if in_fence or indent >= 4:
            continue
        yield lineno, bare


def extract_headings(content: str) -> list[tuple[int, str, str]]:
    """提取 markdown 全部 ATX 标题（#–######），返回 [(level, text, id)]。

    与前端渲染管线一致的两个口径（D6）：
    - 围栏代码块（```/~~~，缩进≤3）与缩进≥4 的代码块内 `#` 行不参与；
    - slug 去重计数覆盖全部层级标题（渲染时 h1–h6 共享同一计数序，
      只模拟 h2/h3 会与 DOM 实际 id 错位）。
    """
    counts: dict[str, int] = {}
    out: list[tuple[int, str, str]] = []
    for _, bare in _iter_prose_lines(content):
        m = _HEADING_RE.match(bare.rstrip())
        if not m:
            continue
        level = len(m.group(1))
        text = _inline_plain(m.group(2))
        if not text:
            continue
        base = github_slug(text)
        n = counts.get(base, 0)
        counts[base] = n + 1
        anchor = base if n == 0 else f"{base}-{n}"
        out.append((level, text, anchor))
    return out


def _inline_plain(md: str) -> str:
    """剥离行内格式为纯文本（与前端 helpUtils.inlinePlainText 口径对齐）：
    图片整段剔除（前端 replace 成空串——图片不产出文本节点）、链接取锚文本、
    星号强调与行内代码剥标记保留内容；下划线强调按前端同款 Unicode 词边界
    剥离（CommonMark 词内 _ 不构成强调；[^\W_] 即字母/数字不含下划线，与前端
    (?<![\p{L}\p{N}]) 语义一致，避免 ASCII \w 误剥 CJK 紧邻形态）。两端同口径
    保证标题 slug 一致（github_slug 与前端 githubSlug 都保留下划线，纯文本
    阶段的下划线强调必须先剥净，否则含图片/下划线强调的标题两端算出不同
    id，锚点校验假阳性/漏报）。"""
    md = re.sub(r"!\[([^\]]*)\]\([^)]*\)", "", md)
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"(?<![^\W_])__([^_]+)__(?![^\W_])", r"\1", md)
    md = re.sub(r"(?<![^\W_])_([^_]+)_(?![^\W_])", r"\1", md)
    md = md.replace("**", "").replace("`", "")
    return md.strip()


def iter_doc_files(docs_dir: Path) -> list[Path]:
    """docs/help/ 递归 .md 全集（排除 images/ 等资产目录，POSIX 排序稳定）。"""
    if not docs_dir.is_dir():
        return []
    files = []
    for p in sorted(docs_dir.rglob("*.md")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(docs_dir).parts
        if rel_parts and rel_parts[0] in EXCLUDED_DIRS:
            continue
        files.append(p)
    return files


def resolve_from_doc(current_rel: str, target: str) -> str:
    """以当前文档所在目录为基解析相对目标（与前端 resolveFromDoc 同口径）。"""
    if target.startswith("/"):
        return target.lstrip("/")
    base = posixpath.dirname(current_rel)
    return posixpath.normpath(posixpath.join(base, target)) if base or target else target


# ── 第⑧项「双语配对」（bilingual-help-docs，2026-12-17 用户指令：以后文档同时产生两种语言）──
# 英文覆盖层 docs/help/en/<同名路径>：每篇中文文档（CHANGELOG 除外）必须有同名英文版，反之亦然；
# 且 ATX 标题数一致（漏译小节的机械信号）。链接/锚点/图片/文风等既有检查对 en/ 同样生效。
BILINGUAL_EXEMPT_FILES = {"CHANGELOG.md"}


def check_bilingual_pairs(docs_dir: Path, texts: dict) -> list[str]:
    """第⑧项：英文覆盖层 en/ 与中文基础文档一一配对且标题数一致。
    texts: {Path: content}（docs/help 递归全集，排除 images/）；返回违规列表（含文件相对路径）。"""
    out: list[str] = []
    # 标题计数与 extract_headings（检查 2）同口径（code-review item 77e3f5af6fad）：
    # 围栏/缩进代码块内的 `#` 注释行不是标题，裸计数会把中英文稿代码块注释行数
    # 差异（翻译时常见：代码原样保留、注释语言不变）误报为「疑似漏译小节」
    heading_count = lambda s: len(extract_headings(s))  # noqa: E731
    for f, content in texts.items():
        rel = _rel(docs_dir, f)
        if rel.startswith("en/") or rel in BILINGUAL_EXEMPT_FILES or rel == "llms.txt":
            continue
        en_path = docs_dir / "en" / rel
        if not en_path.is_file():
            out.append(f"{rel} 双语缺英文版：缺 en/{rel}（bilingual-help-docs：新文档必须同时交付中英文）")
            continue
        try:
            en_content = en_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            out.append(f"en/{rel} 读取失败: {exc}")
            continue
        zh_h, en_h = heading_count(content), heading_count(en_content)
        if zh_h != en_h:
            out.append(f"en/{rel} 双语标题数不一致：中文 {zh_h} 个 / 英文 {en_h} 个（疑似漏译小节）")
    en_files = {f: c for f, c in texts.items() if _rel(docs_dir, f).startswith("en/")}
    for f in en_files:
        rel = _rel(docs_dir, f)
        base_rel = rel[3:]
        if base_rel in BILINGUAL_EXEMPT_FILES:
            continue
        if not (docs_dir / base_rel).is_file():
            out.append(f"{rel} 英文覆盖层无中文原稿：{base_rel} 不存在")
    return out


def run_lint(
    repo_root: Path | None = None,
    docs_dir: Path | None = None,
    knowledge_dir: Path | None = None,
    sentinels: list[dict] | None = None,
) -> list[str]:
    """执行五项检查，返回违规列表（空 = 通过）。测试注入 tmp 目录复用同入口。"""
    root = (repo_root or REPO_ROOT).resolve()
    docs = (docs_dir or (root / "docs" / "help")).resolve()
    knowledge = (knowledge_dir or (root / "spec" / "knowledge" / "domains" / "docs-help")).resolve()
    sentinel_list = sentinels if sentinels is not None else SENTINELS
    violations: list[str] = []

    files = iter_doc_files(docs)
    texts: dict[Path, str] = {}
    for f in files:
        try:
            texts[f] = f.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            violations.append(f"{_rel(docs, f)}:0 读取失败: {exc}")
            texts[f] = ""
    heading_ids: dict[Path, set[str]] = {
        f: {h[2] for h in extract_headings(t)} for f, t in texts.items()
    }

    for f, content in texts.items():
        rel = _rel(docs, f)
        # 检查 1/3 与 extract_headings（检查 2）共用围栏/缩进代码块行过滤器
        for lineno, line in _iter_prose_lines(content):
            # 行内代码先剥离（code-review item ad580425afc8）：反引号内展示的
            # markdown 链接/图片写法示例（如「[标题](文件.md)」）不是真实引用，
            # 不剥离会被链接/图片正则命中并对不存在目标报违规——漏一条文档就
            # 要改代码的假阳性。不成对落单的反引号不被该正则消费（渲染器对
            # 未闭合反引号按字面处理），保持字面行参与扫描。
            line = re.sub(r"`[^`]*`", "", line)
            for img in _IMAGE_RE.finditer(line):
                target = img.group(2)
                if target.startswith(("http://", "https://", "data:", "mailto:")):
                    continue
                resolved = resolve_from_doc(rel, target.split("#")[0])
                if not resolved:
                    continue
                tp = (docs / resolved).resolve()
                if not tp.is_relative_to(docs.resolve()):
                    violations.append(f"{rel}:{lineno} 图片引用越出 docs/help/：{target}")
                    continue
                if not tp.is_file():
                    violations.append(f"{rel}:{lineno} 图片文件不存在：{target}")
            # 链接扫描前先剥离图片片段（code-review item 045883c68495）：
            # 嵌套图片形态 [![alt](a.png)](b.md) 的内层 ] 会把 _LINK_RE 的
            # [^\]]* 提前截断，匹配到的是内层图片目标而非外层链接目标，外层
            # .md 死链既不被图片检查也不被链接检查覆盖。剥离口径与上方图片
            # 检查同源（_IMAGE_RE）：内层图片目标仍由图片检查覆盖，外层链接
            # 目标在此补检；不含图片的行剥离后与原文一致，行为不变。
            for link in _LINK_RE.finditer(_IMAGE_RE.sub("", line)):
                target = link.group(2)
                if target.startswith(("http://", "https://", "mailto:", "data:")):
                    continue
                file_part, _, anchor = target.partition("#")
                if not file_part:
                    # 纯页内锚点：必须在本文档标题 slug 集合内
                    if anchor and anchor not in heading_ids.get(f, set()):
                        violations.append(
                            f"{rel}:{lineno} 锚点不存在（本篇）：#{anchor}"
                        )
                    continue
                if not file_part.endswith(".md"):
                    continue  # 非 .md 相对目标（如截图 HTML）不在检查范围
                resolved = resolve_from_doc(rel, file_part)
                tp = (docs / resolved).resolve()
                if not tp.is_relative_to(docs.resolve()) and rel.startswith("en/"):
                    # 英文覆盖层的仓库相对链接（如 ../../../spec/knowledge/…）与中文稿同写法：
                    # 越出 docs/help 的目标按中文稿所在位置解析（en/ 只是镜像层，不改变仓库相对深度）
                    resolved = resolve_from_doc(rel[3:], file_part)
                    tp = (docs / resolved).resolve()
                elif (
                    file_part
                    and not file_part.startswith((".", "/"))
                    and tp.is_relative_to(docs.resolve())
                    and not tp.is_file()
                    and (root / file_part).exists()
                ):
                    # 仓库根相对写法（如 spec/knowledge/…，无 ../ 前缀；2026-12-17 用户指令中英文稿
                    # 统一此写法）：按文档目录解析会落到 docs/help/<组>/spec/… 不存在，改按仓库根
                    # 解析，随后走下方「越出 docs/help 的仓库相对链接」放行逻辑
                    tp = (root / file_part).resolve()
                if not tp.is_relative_to(docs.resolve()):
                    # 知识页仓库相对链接：解析后落在仓库根内且目标存在即放行
                    if not tp.is_relative_to(root):
                        violations.append(f"{rel}:{lineno} 链接越出仓库根：{target}")
                        continue
                    if not tp.is_file():
                        violations.append(f"{rel}:{lineno} 链接目标不存在：{target}")
                        continue
                    if anchor:
                        if tp not in heading_ids:
                            try:
                                heading_ids[tp] = {
                                    h[2] for h in extract_headings(
                                        tp.read_text(encoding="utf-8", errors="replace")
                                    )
                                }
                            except OSError:
                                heading_ids[tp] = set()
                        if anchor not in heading_ids[tp]:
                            violations.append(
                                f"{rel}:{lineno} 锚点不存在（{_rel(root, tp)}）：#{anchor}"
                            )
                    continue
                if not tp.is_file():
                    violations.append(f"{rel}:{lineno} 链接目标不存在：{target}")
                    continue
                if anchor and anchor not in heading_ids.get(tp, set()):
                    violations.append(
                        f"{rel}:{lineno} 锚点不存在（{resolved}）：#{anchor}"
                    )

    # 检查 4：哨兵值双写（基准文件之外的命中即扩散）
    for s in sentinel_list:
        pattern = re.compile(s["pattern"])
        baseline = s.get("baseline", "")
        hits: list[tuple[str, int]] = []
        for f, content in texts.items():
            rel = _rel(docs, f)
            if rel == baseline:
                continue
            # 口径（code-review item 726fb4f02ca6）：走 _iter_prose_lines 剔除
            # 围栏/缩进代码块行——代码块里完整展示的「键名+缺省值」是示例写法，
            # 不是真实数值口径声明，裸扫会对声明式示例误报哨兵扩散告警。
            # 行内代码有意不剥（与检查 1/3/6 的差异点）：真实双写声明形态恰是
            # 「`键名` 代码缺省 N」——键名在反引号内、数值声明在反引号外，剥行内
            # 代码会把键名 token 一并剥掉导致哨兵恒不命中（既有口径声明行反引号
            # 外必有「缺省/默认/模板 + 数字」判据，行内键名不构成误报面）。
            for lineno, bare in _iter_prose_lines(content):
                if pattern.search(bare):
                    hits.append((rel, lineno))
        if hits:
            loc = "、".join(f"{r}:{n}" for r, n in hits)
            violations.append(
                f"哨兵双写：{s['desc']} 在基准（{baseline}）之外的文档命中 → {loc}"
            )

    # 检查 6：可读性与读者身份（R1–R5，rewrite-help-docs-for-users）
    for f, content in texts.items():
        rel = _rel(docs, f)
        exempt = is_readability_exempt(rel)
        for lineno, line in _iter_prose_lines(content):
            for rule_id, rule_name, checker in READABILITY_RULES:
                hits = checker(line, exempt)
                for hit in hits:
                    violations.append(
                        f"{rel}:{lineno} 可读性 {rule_id} {rule_name}：{hit}"
                    )

    # 检查 7：文风（S1–S9，2026-12-16 用户裁决去 AI 味回潮守卫）
    for f, content in texts.items():
        violations.extend(check_style(_rel(docs, f), content))

    # 检查 8：双语配对（bilingual-help-docs：en/ 覆盖层与中文基础文档一一对应、标题数一致）。
    # 契约随 en/ 目录存在而生效（真实仓库已双语；无 en/ 的文档集——如测试夹具——不判）
    if (docs / "en").is_dir():
        violations.extend(check_bilingual_pairs(docs, texts))

    # 检查 5：知识页 ↔ 代码符号存在性（只查存在性，design D5）
    if knowledge.is_dir():
        for kf in sorted(knowledge.glob("*.md")):
            try:
                ktext = kf.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                violations.append(f"{_rel(root, kf)}:0 读取失败: {exc}")
                continue
            krel = _rel(root, kf)
            # 知识页同样经围栏/缩进代码块行过滤器再扫描（code-review item
            # 9951d934f67c）：与文档侧链接/标题扫描同口径——fenced 代码块内
            # 展示的反引号示例路径不是真实代码锚点，直接扫原文会对不存在于
            # 代码树的示例路径误报违规。违规上报不含行号（只校验存在性），
            # 故 prose 行按 \n 拼接后整体扫描即可（_CODE_PATH_RE 两个捕获组
            # 均不跨行，拼接扫描与逐行扫描等价）。
            kprose = "\n".join(bare for _, bare in _iter_prose_lines(ktext))
            for m in _CODE_PATH_RE.finditer(kprose):
                code_rel = m.group(1)
                syms = [x.strip() for x in (m.group(2) or "").split("/") if x.strip()]
                code_abs = (root / code_rel).resolve()
                if not code_abs.is_file():
                    violations.append(f"{krel} 代码锚点文件不存在：{code_rel}")
                    continue
                if not syms:
                    continue
                try:
                    code_text = code_abs.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    code_text = ""
                for sym in syms:
                    if not _IDENT_RE.match(sym):
                        continue  # 中文注记等非标识符形态不校验
                    # 词边界判定存在性（code-review item 17e77c74b160）：纯
                    # 子串包含会把 run 误命中 runtime/running 等更长标识符，
                    # 已失效符号静默漏报；re.escape 兜住含正则元字符的符号名。
                    if not re.search(r"\b" + re.escape(sym) + r"\b", code_text):
                        violations.append(
                            f"{krel} 代码锚点符号不存在：{code_rel} 中找不到 {sym}"
                        )

    return violations


def _rel(base: Path, p: Path) -> str:
    try:
        return p.relative_to(base).as_posix()
    except ValueError:
        return str(p)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="帮助文档机械检查器（五项检查）")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="仓库根（默认脚本上级目录）")
    args = parser.parse_args(argv)
    violations = run_lint(repo_root=Path(args.repo_root))
    if violations:
        for v in violations:
            print(f"VIOLATION: {v}")
        print(f"docs lint: {len(violations)} violation(s)")
        return 1
    print("docs lint: OK (0 violations)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
