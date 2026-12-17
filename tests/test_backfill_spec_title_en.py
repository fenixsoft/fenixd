"""tests/test_backfill_spec_title_en.py — backfill_spec_title_en.py 行为单测。

夹具全部走临时目录（tmp_path），不触碰真实 spec/changes/ 树。
覆盖：title: 行后插入、无 title: 行时末尾追加、既有 title_en 原位替换、
幂等重跑、YAML 不安全值拒绝且文件零触碰、未知 SPEC 名拒绝且不创建文件、
list 对散兵的输出、verify 完整/不完整集合的退出码；
默认根解析三态（cwd 含 spec/changes/、无 spec/changes/ 回退脚本仓库并提示、
--root 优先）与 report 的缺失/齐备退出码、不可读项目跳过、main 接线
（add-spec-metadata-defaults-and-lint 3.1/3.2/3.3）。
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


# ── 默认根解析（3.1：--root > 含 spec/changes/ 的 cwd > 脚本所在仓库）────


def test_default_root_is_cwd_when_spec_changes_exists(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "proj"
    (proj / "spec" / "changes").mkdir(parents=True)
    assert backfill.resolve_default_root(cwd=proj) == proj
    assert capsys.readouterr().err == ""


def test_default_root_falls_back_to_script_repo_with_stderr_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    resolved = backfill.resolve_default_root(cwd=empty)
    assert resolved == backfill.SCRIPT_REPO_ROOT
    err = capsys.readouterr().err
    assert "回退脚本所在仓库根" in err
    assert str(empty) in err and str(backfill.SCRIPT_REPO_ROOT) in err


def test_root_flag_takes_priority_and_skips_fallback_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    proj = tmp_path / "proj"
    _make_spec(proj, "mine", WITH_TITLE + "title_en: English\n")
    monkeypatch.chdir(empty)
    assert backfill.main(["--root", str(proj), "list"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""  # --root 显式命中，不产生回退提示
    assert captured.out == ""  # proj 内无缺失项


def test_default_root_via_main_resolves_cwd_with_spec_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "proj"
    _make_spec(proj, "missing-en", WITH_TITLE)
    monkeypatch.chdir(proj)
    assert backfill.main(["list"]) == 0
    assert capsys.readouterr().out == "missing-en\n"


# ── report：跨项目只读报告（3.2）───────────────────────────────────────


COMPLETE = WITH_TITLE + "title_en: English title\nlocale: zh\n"


def test_report_lists_missing_fields_and_exits_one(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "ok-spec", COMPLETE)
    _make_spec(root, "lacking-spec", WITH_TITLE)  # 缺 title_en 与 locale
    assert backfill.report([{"name": "proj", "path": str(root)}]) == 1
    out = capsys.readouterr().out
    assert "proj\tlacking-spec\ttitle_en, locale" in out
    assert "ok-spec" not in out  # 齐备 SPEC 不产出行


def test_report_exits_zero_when_all_complete(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "ok-spec", COMPLETE)
    assert backfill.report([{"name": "proj", "path": str(root)}]) == 0
    assert capsys.readouterr().out == ""


def test_report_skips_unreadable_project_and_continues(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "ok-spec", COMPLETE)
    ghost = root / "ghost-project"  # 注册表里路径不存在 → 无法检查
    assert backfill.report(
        [
            {"name": "ghost", "path": str(ghost)},
            "junk-entry",  # 非映射条目跳过不抛错
            {"name": "proj", "path": str(root)},
        ]
    ) == 0
    out = capsys.readouterr().out
    assert "ghost\t无法检查" in out
    assert "junk-entry" not in out


def test_report_sees_locale_only_missing(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "en-only", WITH_TITLE + "title_en: English title\n")  # 只缺 locale
    assert backfill.report([{"name": "proj", "path": str(root)}]) == 1
    assert "proj\ten-only\tlocale" in capsys.readouterr().out


# ── report：main 接线（sys.path 注入 + Registry 局部 import，3.2）───────


def _stub_registry(monkeypatch: pytest.MonkeyPatch, projects: list) -> None:
    import types

    reg_mod = types.ModuleType("core.dashboard.registry")
    reg_mod.Registry = lambda: types.SimpleNamespace(list_projects=lambda: projects)
    monkeypatch.setitem(sys.modules, "core.dashboard.registry", reg_mod)


def test_main_report_wires_registry_and_propagates_exit_code(root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _make_spec(root, "lacking-spec", WITH_TITLE)
    _stub_registry(monkeypatch, [{"name": "proj", "path": str(root)}])
    assert backfill.main(["report"]) == 1
    assert "proj\tlacking-spec" in capsys.readouterr().out


def test_main_report_import_failure_exits_nonzero(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # sys.modules 占位 None 模拟 import 失败；必须落在被 import 的精确模块名
    # 上——`from core.dashboard.registry import Registry` 命中 sys.modules 缓存
    # 时不会先 import 父包，只占位 "core" 拦不住已缓存的真模块。
    monkeypatch.setitem(sys.modules, "core.dashboard.registry", None)
    assert backfill.main(["report"]) != 0
    assert "core 包" in capsys.readouterr().err
