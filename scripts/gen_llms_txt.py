#!/usr/bin/env python3
"""gen_llms_txt.py — 帮助文档 llms.txt 通道生成器（expand-help-docs-coverage-ux 5.1）。

两种模式：
- 无参数生成：按 docs/help 当前文档全集重写 ``docs/help/llms.txt``（每篇文档
  一条记录：相对路径 + 一句话简介）；
- ``--check``：重新生成内容与现有文件逐行比对，不一致时非零退出并列出差异。

简介单源（design D7）：解析 README 分组目录表取每篇的一句话描述，不另维护
第二份描述；README 自身（索引不入自身分组表）必走内置固定简介，
install.md 条目则为 README 解析失败路径的防御性冗余（正常路径由 README
附录表供给同文简介）。

收录口径（与 tests/test_docs_lint.py 覆盖断言一致）：递归全部 `.md`，
排除 ``images/``（图片资产）、``CHANGELOG.md``（变更记录非阅读文档）与
``llms.txt`` 自身。
"""
from __future__ import annotations

import argparse
import difflib
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = REPO_ROOT / "docs" / "help"

# 生成落盘复用 core.fs_utils.atomic_write_text 原子写单点（mkstemp 唯一临时
# 文件 + fsync + os.replace），避免 write_text 先截断后写在磁盘满/中断时留下
# 截断的 llms.txt；sys.path 注入后导入为 scripts/verify-bug-repair-drive-engine.py
# 同式先例（core.platform 后端同为 stdlib-only，导入无重依赖）。
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.fs_utils import atomic_write_text  # noqa: E402

# 与覆盖断言/守卫同口径的排除集
EXCLUDED_DIRS = {"images", "en"}
EXCLUDED_FILES = {"CHANGELOG.md", "llms.txt"}

# README 分组目录表行：| 01 | [标题](路径) | 简介 | 或附录形态 | [标题](路径) | 简介 |
_TABLE_ROW_RE = re.compile(r"^\s*\|(?:[^|]*\|)+\s*$")
_LINK_IN_ROW_RE = re.compile(r"\[([^\]]+)\]\(([^)]+\.md)\)")
# 表格分隔行（|---|---| 等）：整行仅由 |、-、空白构成。精确 fullmatch 识别，
# 不能用子串 "in" 判断——简介文本本身含 "---" 的数据行会被整行误跳过
_TABLE_SEP_ROW_RE = re.compile(r"\|[-\s|]+\|")

# README 解析失败（OSError/无表格）时的固定简介兜底：README.md 为索引自身
# 不入表必兜底；install.md 正常路径由 README 附录表供给，此处为防御性冗余
_FALLBACK_DESCRIPTIONS: dict[str, str] = {
    "README.md": "帮助中心总索引：分组目录、阅读路径与以代码为准声明",
    "install.md": "在干净的 Linux / Windows 机器上从零安装 Fenix Harness 与全部依赖",
}

# 生成文件头（llms.txt 约定：一级标题 + 说明）
_HEADER = """# Fenix 帮助中心

> Agent 可读的文档索引。由 `scripts/gen_llms_txt.py` 生成，勿手工编辑；
> 新增/移除帮助文档后运行该脚本重新生成（`--check` 随 pytest 全量门校验漂移）。

"""


def collect_docs(docs_dir: Path) -> list[str]:
    """docs/help/ 递归 .md 相对路径全集（POSIX 形态，排除资产/变更记录/自身）。"""
    out = []
    for p in sorted(docs_dir.rglob("*.md")):
        if not p.is_file():
            continue
        rel = p.relative_to(docs_dir).as_posix()
        parts = p.relative_to(docs_dir).parts
        if parts and parts[0] in EXCLUDED_DIRS:
            continue
        if rel in EXCLUDED_FILES:
            continue
        out.append(rel)
    return out


def parse_readme_descriptions(readme_path: Path) -> dict[str, str]:
    """解析 README 分组目录表：相对路径 → 一句话简介（表格行内最后一个链接
    之后的文本段）。解析不到表格时返回空 dict（全量走兜底）。"""
    try:
        text = readme_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    desc: dict[str, str] = {}
    for line in text.split("\n"):
        if not _TABLE_ROW_RE.match(line) or _TABLE_SEP_ROW_RE.fullmatch(line):
            continue
        links = list(_LINK_IN_ROW_RE.finditer(line))
        if not links:
            continue
        title, path = links[0].group(1), links[0].group(2)
        # 简介 = 最后一个链接之后的文本段（表格行尾列）：按最后一个链接的
        # 匹配终点截取，行内同一路径重复出现时也不会像字面 index 那样
        # 误定位到第一处导致尾列取错
        tail = line[links[-1].end():]
        summary = tail.replace("|", "").strip()
        desc[path] = summary or title
    return desc


def generate(docs_dir: Path) -> str:
    """按当前文档全集生成 llms.txt 内容（条目顺序：README 置顶，其余按
    collect_docs 的 POSIX 路径序）。"""
    descriptions = parse_readme_descriptions(docs_dir / "README.md")
    rels = collect_docs(docs_dir)
    # README 置顶（索引位），其余保持路径序；docs_dir 无 README.md 时跳过
    # 该条，避免索引指向不存在的文档
    if (docs_dir / "README.md").is_file():
        rels = ["README.md"] + [r for r in rels if r != "README.md"]
    lines = [ _HEADER.rstrip("\n"), "" ]
    for rel in rels:
        summary = descriptions.get(rel) or _FALLBACK_DESCRIPTIONS.get(rel) or ""
        lines.append(f"- [{Path(rel).stem}]({rel}): {summary}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成/校验 docs/help/llms.txt")
    parser.add_argument("--check", action="store_true", help="校验现有 llms.txt 与文档全集一致（不一致非零退出）")
    parser.add_argument("--docs-dir", default=str(DOCS_DIR), help="帮助文档目录（默认仓库内 docs/help）")
    args = parser.parse_args(argv)
    docs_dir = Path(args.docs_dir)
    # 写盘/校验路径与收集口径同源：都从 docs_dir 派生，注入 --docs-dir
    # 不会越界改写仓库内文件。
    llms_txt = docs_dir / "llms.txt"
    content = generate(docs_dir)
    if args.check:
        if not llms_txt.exists():
            print(f"--check 失败：{llms_txt} 不存在（先运行生成模式入库）")
            return 2
        try:
            existing = llms_txt.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"--check 失败：llms.txt 读取失败: {exc}")
            return 2
        except UnicodeDecodeError as exc:
            # UnicodeDecodeError 是 ValueError 子类而非 OSError，需单独捕获；
            # llms.txt 被外部以非 UTF-8 编码保存时仍走受控失败出口而非裸 traceback
            print(f"--check 失败：llms.txt 非 UTF-8 编码，解码失败: {exc}")
            return 2
        if existing == content:
            print("llms.txt --check: OK")
            return 0
        diff = difflib.unified_diff(
            existing.splitlines(), content.splitlines(),
            fromfile="llms.txt(现状)", tofile="llms.txt(应为)", lineterm="",
        )
        for line in diff:
            print(line)
        print("llms.txt --check: 与文档全集不一致（运行 python3 scripts/gen_llms_txt.py 重新生成）")
        return 1
    try:
        atomic_write_text(llms_txt, content)
    except OSError as exc:
        print(f"llms.txt 写入失败：{exc}")
        return 2
    n = content.count("\n- [")
    print(f"llms.txt 已生成：{n} 条索引")
    return 0


if __name__ == "__main__":
    sys.exit(main())
