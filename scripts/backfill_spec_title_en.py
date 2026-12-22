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

    # 跨项目报告：遍历 Dashboard 注册项目，列出各自缺 title_en / locale 的
    # 活跃 SPEC（任一缺失退出 1；只读不写文件）
    python3 scripts/backfill_spec_title_en.py report

活跃集口径：``spec/changes/<name>/.spec.yaml`` 存在的目录（无 .spec.yaml 的
stray 目录，如仅含 prototype 的 redesign-command-center-ledger/，不属于集合）。
归档集 spec/archive/ 不在处理范围。

默认项目根（add-spec-metadata-defaults-and-lint 3.1）：``--root`` 显式指定 >
当前目录（其下存在 ``spec/changes/`` 时）> 脚本所在仓库；回退脚本所在仓库时
在 stderr 打印解析到的根，避免「在别的项目下运行却作用于 Fenix Harness」的静默错误。

`set` 的安全纪律：
- `<name>` 无对应 `.spec.yaml` → 退出非 0，不创建、不触碰任何文件；
- `<title>` 经 yaml.safe_load 读回与原串不一致（引号开头、``: `` 序列、行尾
  反斜杠等 YAML 易碎形态）→ 退出非 0，不落盘；
- 已有 `title_en:` 行时原位替换该行（不移动位置）；幂等，可随时重跑。

list/set/verify 独立运行（仅依赖 PyYAML），不 import core 包；`report` 是
本脚本首个依赖 core 的子命令——仅在 report 分支先把脚本所在仓库根注入
sys.path 再局部 import `core.dashboard.registry`（`Registry()` 无参构造取
用户级注册表，与 cwd 无关；add-spec-metadata-defaults-and-lint 3.2 / D4），
import 失败退出非 0 并提示。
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
    于 Fenix Harness」的静默错误（proposal Why 段）。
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


def report(projects: list[dict]) -> int:
    """跨项目报告（add-spec-metadata-defaults-and-lint 3.2 / design D4）：只读。

    遍历 Dashboard 注册项目（`Registry().list_projects()` 的 `name` / `path`
    条目），对每个项目复用 `list` 的枚举口径（`active_spec_files`）列出缺少
    `title_en` 或 `locale` 的活跃 SPEC，输出 `项目名\\tSPEC 名\\t缺失字段`。
    项目路径不可读（path 非法或 `spec/changes/` 不存在）按「无法检查」提示
    并继续，不抛错；`.spec.yaml` 解析失败视同两字段全缺（信号从宽）。任一
    缺失退出码 1，全部齐备退出码 0；不写任何文件。
    """
    any_missing = False
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        raw_name = proj.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else "<unnamed>"
        raw_path = proj.get("path")
        root = Path(raw_path) if isinstance(raw_path, str) and raw_path.strip() else None
        if root is None or not (root / "spec" / "changes").is_dir():
            print(f"{name}\t无法检查（spec/changes/ 不存在或项目路径不可读）")
            continue
        for spec_path in active_spec_files(root):
            data = _load_spec(spec_path)
            missing: list[str] = []
            if data is None or not _title_value(data, "title_en"):
                missing.append("title_en")
            if data is None or "locale" not in data:
                missing.append("locale")
            if missing:
                any_missing = True
                print(f"{name}\t{spec_path.parent.name}\t{', '.join(missing)}")
    return 1 if any_missing else 0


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

    # 写前校验（对齐 scripts/add_project_description_en.py 的做法：先解析后
    # 落盘）：新文本必须可解析、title_en 取值正确、除 title_en 外顶层内容与
    # 原文件等价——`title:` 行嵌套缩进等结构错乱在落盘前拦截，不留损坏文件。
    try:
        check = yaml.safe_load(new_raw)
    except yaml.YAMLError as e:
        print(f"错误：插入后 YAML 不可解析（未写入，{path}）：{e}", file=sys.stderr)
        return 1
    try:
        old_data = yaml.safe_load(raw)
    except yaml.YAMLError:
        old_data = None  # 原文件本就不可解析：仅要求新文本可解析且 title_en 正确
    if not isinstance(check, dict) or _title_value(check, "title_en") != title:
        print(f"错误：插入后 title_en 取值校验不一致（未写入，{path}）", file=sys.stderr)
        return 1
    if isinstance(old_data, dict):
        stripped_old = {k: v for k, v in old_data.items() if k != "title_en"}
        stripped_new = {k: v for k, v in check.items() if k != "title_en"}
        if stripped_old != stripped_new:
            print(f"错误：插入后除 title_en 外的内容发生变化（未写入，{path}）", file=sys.stderr)
            return 1

    # 原子替换：临时文件写入后 flush + fsync 落盘再 os.replace，进程崩溃或
    # 掉电都不留半截/空文件（同 gen_llms_txt.py 的原子写纪律；本脚本独立运行
    # 不 import core，故行内实现而非复用 core.fs_utils.atomic_write_text）。
    fd, tmp_name = tempfile.mkstemp(prefix=".backfill-title-en-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(new_raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    # 写后校验：整文件重新解析，两键取值必须正确，否则报错退出非 0。
    data = _load_spec(path)
    if data is None or _title_value(data, "title_en") != title:
        print(f"错误：写入后读回校验失败（{path}），请人工核查", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="仓库根目录（缺省取当前目录——其下存在 spec/changes/ 时；否则回退脚本所在仓库并在 stderr 提示）",
    )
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

    if args.command == "report":
        # 本脚本首个 import core 的子命令（add-spec-metadata-defaults-and-lint
        # D4）：仅在 report 分支把脚本所在仓库根注入 sys.path 后局部 import，
        # list/set/verify 保持独立运行不触碰 core 包。
        if str(SCRIPT_REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(SCRIPT_REPO_ROOT))
        try:
            from core.dashboard.registry import Registry
        except ImportError as e:
            print(
                f"错误：report 依赖脚本所在仓库（{SCRIPT_REPO_ROOT}）的 core 包，"
                f"import 失败：{e}",
                file=sys.stderr,
            )
            return 2
        try:
            # Registry() 无参构造取用户级注册表（~/.config/fenix-harness/dashboard.yaml），
            # 与 cwd 无关（core/evolution.py、core/self_update_apply.py 同款先例）。
            projects = Registry().list_projects()
        except Exception as e:  # noqa: BLE001 — 注册表读失败统一非 0 退出并留痕
            print(f"错误：读取 Dashboard 项目注册表失败：{e}", file=sys.stderr)
            return 2
        return report(projects)

    return 1  # pragma: no cover - argparse required=True 保证不可达


if __name__ == "__main__":
    sys.exit(main())
