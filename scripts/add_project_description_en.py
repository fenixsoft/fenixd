#!/usr/bin/env python3
"""add_project_description_en.py — 为存量项目补写英文简介 project.description_en。

背景（project-description-bilingual）：项目简介改为中英双语两键落盘
（``project.description`` 中文 / ``project.description_en`` 英文），Dashboard 按界面
语言自动切换显示。fenix-setup 新初始化项目直接生成双语；本脚本给**存量**项目
补英文简介——文案由调用方提供（翻译既有中文简介，不重新生成，保持与原简介
同义）。

与 Dashboard 写路径（config_admin.write_config：safe_dump 整文件重写）不同，
本脚本做**格式保留的行级插入**：只在中国简介块之后插入一行
``description_en: "..."``，文件其余字节原样保留（手工维护的注释/键序/排版不丢）。

用法::

    # 扫描：列出 dashboard 注册项目（及 --extra-root 追加项）中「中文有值、英文缺失」的项目
    python3 scripts/add_project_description_en.py --scan

    # 预演 + 应用：plan 为 {\"<项目根目录>\": \"<英文简介>\"} 的 JSON 文件
    python3 scripts/add_project_description_en.py --plan plan.json            # 缺省 dry-run
    python3 scripts/add_project_description_en.py --plan plan.json --write

    # 单项目
    python3 scripts/add_project_description_en.py --project-root /path --en "..." [--write]

幂等：目标项目已有非空 description_en 时跳过（--overwrite 才覆盖）；中文简介为空
的项目跳过（没有可翻译的源文案）。写入后重新解析校验两键取值，失败不落盘。
退出码：0 全部成功/跳过；1 任一项目失败或 plan 键在扫描集中无对应文件。

独立运行（仅依赖 PyYAML），不 import core 包。
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - 环境缺依赖时的可读提示
    print("错误：需要 PyYAML（pip3 install pyyaml）", file=sys.stderr)
    sys.exit(2)


DEFAULT_REGISTRY = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / "fenix-harness" / "dashboard.yaml"


def _config_path(root: Path) -> Path:
    return root / ".fenix" / "config.yaml"


def _load_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 顶层不是对象")
    return data


def registry_project_roots(registry_path: Path) -> list[Path]:
    """dashboard 注册项目的根目录（注册表缺失 → 空集，由 --extra-root 补充）。"""
    if not registry_path.exists():
        return []
    with registry_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    roots: list[Path] = []
    for item in data.get("projects") or []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            roots.append(Path(item["path"]))
    return roots


def scan(roots: list[Path]) -> list[dict]:
    """返回 [{root, name, description}]：中文有值且英文缺失的项目（去重、保序）。"""
    seen: set[str] = set()
    out: list[dict] = []
    for root in roots:
        key = str(root.resolve()) if root.exists() else str(root)
        if key in seen:
            continue
        seen.add(key)
        path = _config_path(root)
        if not path.is_file():
            continue
        try:
            data = _load_yaml(path)
        except Exception as e:  # noqa: BLE001 — 扫描面逐项容错，报错不中断
            out.append({"root": str(root), "name": None, "description": None, "error": f"解析失败: {e}"})
            continue
        project = data.get("project")
        project = project if isinstance(project, dict) else {}
        zh = project.get("description")
        en = project.get("description_en")
        if isinstance(zh, str) and zh.strip() and not (isinstance(en, str) and en.strip()):
            out.append({"root": str(root), "name": project.get("name"), "description": zh})
    return out


def _find_block(lines: list[str], key: str) -> tuple[int, int, int]:
    """定位 ``project.<key>`` 块，返回 (块起始下标, 块末尾后下标, 键缩进宽度)。

    块 = ``<key>:`` 行 + 其后所有缩进更深的续行（yaml.dump 的长 plain 标量折行、
    引号标量反斜杠续行、块标量 ``|`` 的内容行都满足「缩进更深」）。块标量内容中
    允许出现空行，空行不算块结束；普通标量（plain 折行 / 引号续行）仍以空行收尾。
    未找到抛 ValueError。
    """
    in_project = False
    project_indent = -1
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if not in_project:
            if line.strip() == "project:" and indent == 0:
                in_project = True
                project_indent = indent
            continue
        if indent <= project_indent:
            break  # project 块结束
        stripped = line.strip()
        if stripped == f"{key}:" or stripped.startswith(f"{key}:") or stripped.startswith(f"{key} :"):
            # 块标量（|/>）内容允许含空行，空行在块内而非块结束；普通标量
            # （plain 折行 / 引号续行）块内无空行（yaml.dump 产物），空行即收尾
            is_block_scalar = stripped.split(":", 1)[1].strip()[:1] in ("|", ">")
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if not nxt.strip():
                    if is_block_scalar:
                        j += 1  # 块标量内容含空行：继续吞到缩进回落，不能把空行当块结束
                        continue
                    break  # 空行结束标量
                n_indent = len(nxt) - len(nxt.lstrip(" "))
                if n_indent <= indent:
                    break
                j += 1
            return i, j, indent
    raise ValueError(f"未找到 project.{key} 键")


def _find_insertion_index(lines: list[str]) -> tuple[int, int]:
    """定位 project.description 块末尾，返回 (插入下标, description 键缩进宽度)。"""
    _start, end, indent = _find_block(lines, "description")
    return end, indent


def add_description_en(root: Path, en: str, overwrite: bool = False) -> tuple[str, str]:
    """为单个项目插入 description_en。返回 (status, detail)，status ∈ added/skipped/error。

    格式保留：仅在中文简介块后插入一行；原子替换（临时文件 + fsync + os.replace），
    保留原文件权限位；写前解析校验目标值，写后重新解析复核。
    """
    path = _config_path(root)
    if not path.is_file():
        return "skipped", f"配置文件不存在：{path}"
    text = path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        return "error", f"YAML 解析失败：{e}"
    project = data.get("project") if isinstance(data, dict) else None
    project = project if isinstance(project, dict) else {}
    zh = project.get("description")
    if not (isinstance(zh, str) and zh.strip()):
        return "skipped", "中文简介为空，没有可翻译的源文案"
    existing = project.get("description_en")
    if isinstance(existing, str) and existing.strip() and not overwrite:
        return "skipped", "description_en 已存在（--overwrite 可覆盖）"
    en = (en or "").strip()
    if not en:
        return "skipped", "英文文案为空"

    lines = text.splitlines(keepends=True)
    # JSON 双引号串是合法 YAML 双引号标量（\\n / \\" / \\uXXXX 转义同构），非 ASCII 原样保留
    try:
        if isinstance(existing, str) and existing.strip():
            # overwrite 路径：原位替换既有 description_en 块（不能插入第二行——
            # YAML 同级重复键）
            start, end, key_indent = _find_block(lines, "description_en")
            replace_at, drop = start, end - start
        else:
            insert_at, key_indent = _find_insertion_index(lines)
            replace_at, drop = insert_at, 0
    except ValueError as e:
        return "error", str(e)
    new_line = " " * key_indent + "description_en: " + json.dumps(en, ensure_ascii=False) + "\n"
    if replace_at > 0 and not lines[replace_at - 1].endswith("\n"):
        lines[replace_at - 1] += "\n"  # 文件末行无换行时补齐，防插入行粘连
    new_lines = lines[:replace_at] + [new_line] + lines[replace_at + drop:]
    new_text = "".join(new_lines)

    # 写前校验：新文本可解析且两键取值正确
    try:
        check = yaml.safe_load(new_text) or {}
    except yaml.YAMLError as e:
        return "error", f"插入后 YAML 不可解析（未写入）：{e}"
    cp = check.get("project") if isinstance(check, dict) else None
    cp = cp if isinstance(cp, dict) else {}
    if cp.get("description") != zh or cp.get("description_en") != en:
        return "error", "插入后取值校验不一致（未写入）"
    # 除 project.description_en 外其余内容逐键等价（两份都摘掉该键再比，覆盖路径同样成立）
    cmp_old = yaml.safe_load(text) or {}
    cmp_new = yaml.safe_load(new_text) or {}
    for cmp in (cmp_old, cmp_new):
        if isinstance(cmp.get("project"), dict):
            cmp["project"] = {k: v for k, v in cmp["project"].items() if k != "description_en"}
    if cmp_old != cmp_new:
        return "error", "插入后除 description_en 外的配置内容发生变化（未写入）"

    mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".config-", suffix=".yaml.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    # 写后复核
    after = _load_yaml(path)
    ap = after.get("project") if isinstance(after, dict) else {}
    if not isinstance(ap, dict) or ap.get("description_en") != en:
        return "error", "写后复核失败：description_en 取值不符"
    return "added", f"{path}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="为存量项目补写英文简介 project.description_en（格式保留的行级插入）")
    parser.add_argument("--plan", type=Path, help='JSON 文件：{"<项目根>": "<英文简介>", ...}')
    parser.add_argument("--project-root", type=Path, help="单项目：项目根目录")
    parser.add_argument("--en", help="单项目：英文简介")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY, help="dashboard 注册表路径（扫描用）")
    parser.add_argument("--extra-root", action="append", default=[], type=Path, help="扫描时追加的项目根（可多次）")
    parser.add_argument("--scan", action="store_true", help="只扫描列出待补项目，不写入")
    parser.add_argument("--write", action="store_true", help="真正写入（缺省 dry-run）")
    parser.add_argument("--overwrite", action="store_true", help="已有 description_en 时覆盖")
    args = parser.parse_args(argv)

    roots = registry_project_roots(args.registry) + args.extra_root
    if args.scan:
        items = scan(roots)
        if not items:
            print("没有待补英文简介的项目（中文有值且英文缺失）")
            return 0
        print(f"待补英文简介的项目 {len(items)} 个：")
        for it in items:
            name = it.get("name") or Path(it["root"]).name
            if it.get("error"):
                print(f"  - {name} ({it['root']}): {it['error']}")
                continue
            print(f"  - {name} ({it['root']})")
            print(f"      zh: {it['description']}")
        return 0

    plan: dict[str, str] = {}
    if args.plan:
        try:
            with args.plan.open("r", encoding="utf-8") as f:
                plan = json.load(f)
        except json.JSONDecodeError as e:
            parser.error(f"--plan 文件不是合法 JSON：{e}")
        if not isinstance(plan, dict) or not all(isinstance(v, str) for v in plan.values()):
            parser.error('--plan 文件须为 JSON 对象：{"<项目根目录>": "<英文简介>"}')
    if args.project_root:
        if args.en is None:
            parser.error("--project-root 须与 --en 同用")
        plan[str(args.project_root)] = args.en
    if not plan:
        parser.error("须指定 --scan、--plan 或 --project-root/--en")

    failed = False
    for root_str, en in plan.items():
        root = Path(root_str)
        if not args.write:
            path = _config_path(root)
            try:
                if not path.is_file():
                    status, detail = "skipped", f"配置文件不存在：{path}"
                else:
                    data = _load_yaml(path)
                    p = data.get("project") if isinstance(data.get("project"), dict) else {}
                    if isinstance(p.get("description_en"), str) and p["description_en"].strip() and not args.overwrite:
                        status, detail = "skipped", "description_en 已存在"
                    elif not (isinstance(p.get("description"), str) and p["description"].strip()):
                        status, detail = "skipped", "中文简介为空"
                    else:
                        status, detail = "would-add", f"{path}"
            except Exception as e:  # noqa: BLE001
                status, detail = "error", str(e)
        else:
            try:
                status, detail = add_description_en(root, en, overwrite=args.overwrite)
            except Exception as e:  # noqa: BLE001
                status, detail = "error", f"{type(e).__name__}: {e}"
        print(f"[{status}] {root_str}: {detail}")
        if status == "error":
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
