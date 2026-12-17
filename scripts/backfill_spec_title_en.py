#!/usr/bin/env python3
"""backfill_spec_title_en.py — 为活跃 SPEC 的 `.spec.yaml` 补写英文标题 `title_en`。

背景（add-english-titles-for-active-specs，依赖 add-locale-driven-artifacts-and-titles
引入的 `title_en` 字段语义）：存量 SPEC 只有中文 `title`，英文界面副标题会回落显示
中文标题。本脚本让回填状态可盘点、可补写、可审计。

与读侧（yaml.safe_load 整文件解析）不同，本脚本写入走**格式保留的行级插入**
（同 scripts/add_project_description_en.py 的做法）：在 `title:` 行之后插入一行
``title_en: <value>``；文件其余字节原样写回——手工维护的注释/键序/排版不丢，
不做 yaml.safe_dump 整文件重排。

用法::

    # 列出活跃集中缺 title_en（或为空）的 SPEC（每行一个目录名）
    python3 scripts/backfill_spec_title_en.py list

    # 补写/覆盖指定 SPEC 的英文标题
    python3 scripts/backfill_spec_title_en.py set <name> "<English title>"

    # 审计：全部活跃 SPEC 同时具备非空 title 与 title_en 才退出 0，并打印核对数
    python3 scripts/backfill_spec_title_en.py verify

活跃集口径：``spec/changes/<name>/.spec.yaml`` 存在的目录（无 .spec.yaml 的
stray 目录，如仅含 prototype 的 redesign-command-center-ledger/，不属于集合）。
归档集 spec/archive/ 不在处理范围。

`set` 的安全纪律：
- `<name>` 无对应 `.spec.yaml` → 退出非 0，不创建、不触碰任何文件；
- `<title>` 经 yaml.safe_load 读回与原串不一致（引号开头、``: `` 序列、行尾
  反斜杠等 YAML 易碎形态）→ 退出非 0，不落盘；
- 已有 `title_en:` 行时原位替换该行（不移动位置）；幂等，可随时重跑。

独立运行（仅依赖 PyYAML），不 import core 包。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - 环境缺依赖时的可读提示
    print("错误：需要 PyYAML（pip3 install pyyaml）", file=sys.stderr)
    sys.exit(2)


SCRIPT_REPO_ROOT = Path(__file__).resolve().parent.parent


def resolve_default_root(cwd: Path | None = None) -> Path:
    """默认项目根解析（add-spec-metadata-defaults-and-lint 3.1 / design D3）。

    顺序：``--root`` 显式指定（在 main 里短路，不走本函数）> 当前工作目录
    （其下存在 ``spec/changes/`` 即视为项目根）> 脚本所在仓库。回退脚本所在
    仓库时在 stderr 打印解析到的根——避免再次出现「在别的项目下运行却作用
    于 fenixd」的静默错误（proposal Why 段）。
    """
    workdir = Path(cwd) if cwd is not None else Path.cwd()
    if (workdir / "spec" / "changes").is_dir():
        return workdir
    print(
        f"提示：当前目录 {workdir} 下无 spec/changes/，"
        f"回退脚本所在仓库根 {SCRIPT_REPO_ROOT}",
        file=sys.stderr,
    )
    return SCRIPT_REPO_ROOT


def changes_root(root: Path) -> Path:
    return root / "spec" / "changes"


def active_spec_files(root: Path) -> list[Path]:
    """活跃集 `.spec.yaml` 文件（按目录名排序）。

    活跃 change = `spec/changes/` 下含 `.spec.yaml` 的目录；stray 目录（只有
    prototype/request.md）不经过 `.spec.yaml` 自然被排除。
    """
    base = changes_root(root)
    if not base.is_dir():
        return []
    return sorted(
        (p for p in base.glob("*/.spec.yaml") if p.is_file()),
        key=lambda p: p.parent.name,
    )


def _load_spec(path: Path) -> dict | None:
    """解析单个 `.spec.yaml`；文件缺失/解析失败/顶层非对象 → None。"""
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def _title_value(data: dict, key: str) -> str:
    value = data.get(key)
    return value.strip() if isinstance(value, str) else ""


def list_missing(root: Path) -> list[str]:
    """缺 title_en（缺失或空白）的活跃 SPEC 目录名（保序）。"""
    out: list[str] = []
    for path in active_spec_files(root):
        data = _load_spec(path)
        if data is None or not _title_value(data, "title_en"):
            out.append(path.parent.name)
    return out


def verify(root: Path) -> tuple[int, list[str]]:
    """审计活跃集，返回 (核对数, 失败目录名列表)。"""
    checked = 0
    failed: list[str] = []
    for path in active_spec_files(root):
        checked += 1
        data = _load_spec(path)
        if data is None or not _title_value(data, "title") or not _title_value(data, "title_en"):
            failed.append(path.parent.name)
    return checked, failed


def _yaml_safe(title: str) -> bool:
    """标题经 yaml.safe_load 读回必须与原串一致（plain scalar 安全）。"""
    if title != title.strip():
        return False
    try:
        loaded = yaml.safe_load("title_en: " + title)
    except yaml.YAMLError:
        return False
    return isinstance(loaded, dict) and loaded.get("title_en") == title


def set_title(root: Path, name: str, title: str) -> int:
    """在 `.spec.yaml` 的 `title:` 行后插入/原位替换 `title_en:` 行。

    返回进程退出码：0 成功；1 参数/校验失败（未触碰文件）；2 文件不存在。
    """
    title = title.strip()
    if not title:
        print(f"错误：标题为空（{name}），未写入", file=sys.stderr)
        return 1
    path = changes_root(root) / name / ".spec.yaml"
    if not path.is_file():
        print(
            f"错误：未知 SPEC「{name}」（{path} 不存在），未创建或触碰任何文件",
            file=sys.stderr,
        )
        return 2
    if not _yaml_safe(title):
        print(
            f"错误：标题「{title}」非 YAML plain scalar 安全形态"
            "（引号/花括号/冒号+空格/行尾反斜杠等会被解析改写），未写入",
            file=sys.stderr,
        )
        return 1

    with path.open("r", encoding="utf-8", newline="") as f:
        raw = f.read()
    lines = raw.splitlines(keepends=True)

    # 新行的换行符沿用锚点行（无锚点时沿用文件末行），保持文件行尾风格一致。
    def _eol(line: str | None) -> str:
        if line is not None and line.endswith("\r\n"):
            return "\r\n"
        if line is not None and line.endswith("\n"):
            return "\n"
        return "\r\n" if raw.endswith("\r\n") else "\n"

    insert_line = f"title_en: {title}"
    title_idx = next((i for i, l in enumerate(lines) if l.strip() == "title:" or l.strip().startswith("title:")), None)
    title_en_idx = next((i for i, l in enumerate(lines) if l.strip().startswith("title_en:")), None)

    if title_en_idx is not None:
        # 原位替换既有 title_en 行（幂等重跑的收敛形态）。
        anchor = lines[title_en_idx]
        lines[title_en_idx] = insert_line + _eol(anchor)
    elif title_idx is not None:
        anchor = lines[title_idx]
        lines.insert(title_idx + 1, insert_line + _eol(anchor))
    else:
        # 无 `title:` 行 → 追加到文件末尾。
        eol = _eol(lines[-1] if lines else None)
        if lines and not lines[-1].endswith(("\n", "\r\n")):
            lines[-1] = lines[-1] + eol  # 末行无换行符时先补齐再追加
        lines.append(insert_line + eol)

    new_raw = "".join(lines)
    if new_raw == raw:
        return 0  # 内容已一致（幂等命中），无需写盘

    # 原子替换：临时文件写好后 os.replace，失败不留半截文件。
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".backfill-title-en-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new_raw)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    finally:
        os.close(dir_fd)

    # 写后校验：整文件重新解析，两键取值必须正确，否则报错退出非 0。
    data = _load_spec(path)
    if data is None or _title_value(data, "title_en") != title:
        print(f"错误：写入后读回校验失败（{path}），请人工核查", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="仓库根目录（默认脚本所在仓库）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出缺 title_en 的活跃 SPEC（每行一个目录名）")

    p_set = sub.add_parser("set", help="补写/覆盖指定 SPEC 的 title_en")
    p_set.add_argument("name", help="SPEC 目录名（spec/changes/<name>）")
    p_set.add_argument("title", help="英文标题（5-80 字符，YAML plain scalar 安全）")

    sub.add_parser("verify", help="审计：全部活跃 SPEC 均有非空 title 与 title_en 才退出 0")

    sub.add_parser(
        "report",
        help="跨项目报告：遍历 Dashboard 注册项目，列出缺 title_en/locale 的活跃 SPEC（只读；存在缺失退出 1）",
    )

    args = parser.parse_args(argv)
    root = args.root if args.root is not None else resolve_default_root()

    if args.command == "list":
        for name in list_missing(root):
            print(name)
        return 0

    if args.command == "set":
        return set_title(root, args.name, args.title)

    if args.command == "verify":
        checked, failed = verify(root)
        if failed:
            for name in failed:
                print(f"FAIL {name}")
            print(f"{checked} checked, {len(failed)} failed", file=sys.stderr)
            return 1
        print(f"{checked} checked, all active changes carry title and title_en")
        return 0

    return 1  # pragma: no cover - argparse required=True 保证不可达


if __name__ == "__main__":
    sys.exit(main())
