"""tests/test_backfill_spec_title_en.py — backfill_spec_title_en.py 行为单测。

夹具全部走临时目录（tmp_path），不触碰真实 spec/changes/ 树。
覆盖：title: 行后插入、无 title: 行时末尾追加、既有 title_en 原位替换、
幂等重跑、YAML 不安全值拒绝且文件零触碰、未知 SPEC 名拒绝且不创建文件、
list 对散兵的输出、verify 完整/不完整集合的退出码。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "backfill_spec_title_en.py"
_spec = importlib.util.spec_from_file_location("backfill_spec_title_en", _SCRIPT_PATH)
backfill = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("backfill_spec_title_en", backfill)
_spec.loader.exec_module(backfill)


def _make_spec(root: Path, name: str, body: str) -> Path:
    """写一个 spec/changes/<name>/.spec.yaml 夹具并返回其路径。"""
    path = root / "spec" / "changes" / name / ".spec.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


WITH_TITLE = (
    "schema: spec-driven\n"
    "created: 2026-12-16\n"
    "mode: full\n"
    "# 手工注释行应保留\n"
    "title: 中文展示标题\n"
)


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    return tmp_path


# ── set：title: 行后插入 ────────────────────────────────────────────────


def test_set_inserts_right_after_title_line(root: Path) -> None:
    path = _make_spec(root, "demo-spec", WITH_TITLE)
    assert backfill.set_title(root, "demo-spec", "English display title") == 0
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines.index("title_en: English display title") == lines.index("title: 中文展示标题") + 1
    # 其余字节原样：注释、mode、键序不动，yaml 读回取值正确
    assert "# 手工注释行应保留" in text
    data = yaml.safe_load(text)
    assert data["title"] == "中文展示标题"
    assert data["title_en"] == "English display title"
    assert data["mode"] == "full"


# ── set：无 title: 行时末尾追加 ─────────────────────────────────────────


def test_set_appends_when_no_title_line(root: Path) -> None:
    body = "schema: spec-driven\ncreated: 2026-12-16\n"
    path = _make_spec(root, "no-title-spec", body)
    assert backfill.set_title(root, "no-title-spec", "Appended at end") == 0
    text = path.read_text(encoding="utf-8")
    assert text.endswith("title_en: Appended at end\n")
    data = yaml.safe_load(text)
    assert data["title_en"] == "Appended at end"


# ── set：既有 title_en 原位替换 ─────────────────────────────────────────


def test_set_replaces_existing_title_en_in_place(root: Path) -> None:
    body = WITH_TITLE + "title_en: Stale English title\n"
    path = _make_spec(root, "replace-spec", body)
    assert backfill.set_title(root, "replace-spec", "Fresh English title") == 0
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    # 替换发生在原位置（title: 之后一行），不产生第二行、不移动
    assert lines.count("title_en: Fresh English title") == 1
    assert "Stale English title" not in text
    assert lines.index("title_en: Fresh English title") == lines.index("title: 中文展示标题") + 1


# ── set：幂等重跑 ───────────────────────────────────────────────────────


def test_set_is_idempotent(root: Path) -> None:
    path = _make_spec(root, "idem-spec", WITH_TITLE)
    assert backfill.set_title(root, "idem-spec", "Same English title") == 0
    first = path.read_bytes()
    assert backfill.set_title(root, "idem-spec", "Same English title") == 0
    assert path.read_bytes() == first


# ── set：YAML 不安全值拒绝，文件零触碰 ──────────────────────────────────


@pytest.mark.parametrize(
    "unsafe",
    [
        '"quoted title"',  # 引号形态会被去引号，读回不一致
        "[bracketed]",  # 流序列
        "{mapped: yes}",  # 流映射
        "colon: inside",  # 含 ": " 序列
    ],
)


def test_set_refuses_yaml_unsafe_title(root: Path, unsafe: str) -> None:
    path = _make_spec(root, "unsafe-spec", WITH_TITLE)
    before = path.read_bytes()
    assert backfill.set_title(root, "unsafe-spec", unsafe) != 0
    assert path.read_bytes() == before  # 文件未触碰


def test_set_accepts_plain_scalar_with_backslash(root: Path) -> None:
    # plain scalar 不处理反斜杠转义，读回一致即放行（机械关卡以 safe_load 读回为准）
    path = _make_spec(root, "bs-spec", WITH_TITLE)
    assert backfill.set_title(root, "bs-spec", "Path\\like value") == 0
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["title_en"] == "Path\\like value"


# ── set：未知 SPEC 名拒绝，不创建任何文件 ───────────────────────────────


def test_set_refuses_unknown_name_without_creating_files(root: Path) -> None:
    assert backfill.set_title(root, "ghost-spec", "Ghost English title") != 0
    assert not (root / "spec" / "changes" / "ghost-spec").exists()
    assert not (root / "spec" / "changes" / "ghost-spec" / ".spec.yaml").exists()


# ── list：散兵盘点 ──────────────────────────────────────────────────────


def test_list_reports_stragglers_only(root: Path) -> None:
    _make_spec(root, "a-done", WITH_TITLE + "title_en: Already English\n")
    _make_spec(root, "b-missing", WITH_TITLE)
    _make_spec(root, "c-empty-en", WITH_TITLE + "title_en: \"\"\n")  # 空白值视为缺失
    # stray 目录（无 .spec.yaml）不属于活跃集
    (root / "spec" / "changes" / "stray-proto").mkdir(parents=True)
    assert backfill.list_missing(root) == ["b-missing", "c-empty-en"]
    assert backfill.main(["--root", str(root), "list"]) == 0


# ── verify：完整/不完整集合的退出码 ─────────────────────────────────────


def test_verify_exits_zero_on_complete_set(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "a", WITH_TITLE + "title_en: Title A\n")
    _make_spec(root, "b", WITH_TITLE + "title_en: Title B\n")
    assert backfill.main(["--root", str(root), "verify"]) == 0
    assert "2 checked" in capsys.readouterr().out


def test_verify_exits_nonzero_on_incomplete_set(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "ok", WITH_TITLE + "title_en: Fine\n")
    _make_spec(root, "lacking", WITH_TITLE)  # 缺 title_en
    _make_spec(root, "no-title", "schema: spec-driven\ntitle_en: English only\n")  # 缺 title
    assert backfill.main(["--root", str(root), "verify"]) == 1
    captured = capsys.readouterr()
    assert "lacking" in captured.out and "no-title" in captured.out
    assert "2 failed" in captured.err


def test_verify_counts_active_only(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "only-one", WITH_TITLE + "title_en: Only\n")
    (root / "spec" / "changes" / "stray").mkdir(parents=True)
    assert backfill.main(["--root", str(root), "verify"]) == 0
    assert "1 checked" in capsys.readouterr().out
