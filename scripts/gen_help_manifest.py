#!/usr/bin/env python3
"""gen_help_manifest.py — 生成 docs/help/manifest.json（帮助文档清单的单一真相源导出）。

消费方：fenixd-website 构建管线（文档中心卡片分组 / 左侧导航 / 双语标题）与任何需要
"与 Dashboard 帮助中心同序同标题"的外部渲染器。清单按 HELP_DOC_ORDER 阅读动线排序，
分组名双语，标题取中文稿与英文覆盖层（docs/help/en/<同名路径>）的 H1。

用法：
    python3 scripts/gen_help_manifest.py            # 生成（入库）
    python3 scripts/gen_help_manifest.py --check    # 校验现有文件与重生成结果一致（随 pytest 全量门）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

HELP_DIR = REPO_ROOT / "docs" / "help"
MANIFEST = HELP_DIR / "manifest.json"

# 分组双语名（与前端词条 help.index.group.* 同源；新增分组须同步两处）
GROUP_LABELS = {
    "getting-started": ("入门", "Getting Started"),
    "scenarios": ("场景", "Scenarios"),
    "guides": ("指南", "Guides"),
    "reference": ("参考", "Reference"),
    "runbooks": ("运维手册", "Runbooks"),
    "": ("附录", "Appendix"),
}

_H1_RE = re.compile(r"^# (.+?)\s*$", re.M)


def _h1(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # 逐行扫描并用 ``` 围栏状态机跳过代码块内的 `#` 注释行，避免其先于真 H1 被误匹配
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            m = _H1_RE.match(line)
            if m:
                return m.group(1).strip()
    return None


def build_manifest(docs_dir: Path = HELP_DIR, order: list[str] | None = None) -> dict:
    if order is None:
        from core.dashboard.server import HELP_DOC_ORDER  # noqa: WPS433 — 单源导入
        order = list(HELP_DOC_ORDER)
    docs = []
    seen_groups: list[str] = []
    for name in order:
        zh = docs_dir / name
        en = docs_dir / "en" / name
        group = name.split("/", 1)[0] if "/" in name else ""
        if group not in seen_groups:
            seen_groups.append(group)
        docs.append({
            "name": name,
            "group": group,
            "title": _h1(zh) or name[:-3],
            "title_en": _h1(en) if en.is_file() else None,
        })
    groups = []
    for key in seen_groups:
        zh_label, en_label = GROUP_LABELS.get(key, (key, key))
        groups.append({"key": key, "label_zh": zh_label, "label_en": en_label})
    return {"schema": 1, "docs": docs, "groups": groups}


def render(manifest: dict) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="校验现有 manifest.json 与重生成结果一致")
    args = parser.parse_args(argv)
    manifest = build_manifest()  # 只构建一次，生成与计数共用同一份结果，避免读到不一致状态
    content = render(manifest)
    if args.check:
        if not MANIFEST.is_file():
            print(f"--check 失败：{MANIFEST} 不存在（先运行生成模式入库）")
            return 1
        current = MANIFEST.read_text(encoding="utf-8")
        if current != content:
            print("manifest.json --check: 与 HELP_DOC_ORDER / 文档标题不一致（运行 python3 scripts/gen_help_manifest.py 重新生成）")
            return 1
        print("manifest.json --check: OK")
        return 0
    MANIFEST.write_text(content, encoding="utf-8")
    print(f"manifest.json 已生成：{len(manifest['docs'])} 篇")
    return 0


if __name__ == "__main__":
    sys.exit(main())
