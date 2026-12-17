"""SPEC 级产物语言测试（add-spec-level-locale-override 4.1）。

覆盖：
- ``core.spec_mode.read_spec_locale``：zh / en / 非法 / 缺失字段 / 文件缺失 /
  解析失败 / 非法 spec 名的返回值（合法值或 None，不抛错）；
- ``core.i18n.spec_locale`` 优先级链：SPEC 覆盖项目、SPEC 无字段回退项目、
  空 spec_name 直接回退项目；
- ``/api/specs`` 列表项与详情的 ``locale`` 透传（string | null，键不缺位）；
- 晋升 lint：``locale: fr`` 报违规（含处方）、``en`` 与缺失通过；
- 晋升 lint：`title` 通过分支对缺失 `locale` 记一条告警且不阻塞
  （add-spec-metadata-defaults-and-lint 4.1）；
- 脚手架：``new_change`` 在无 ``general.locale``（缺省 zh）与
  ``general.locale: en`` 两种项目下写出的 ``locale`` 行；
- evolution 落盘 ``.spec.yaml`` 含 ``locale`` 行（值取项目 locale）。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.i18n import project_locale, spec_locale
from core.pm_engine.promotion import lint_locale_dir, lint_title_dir
from core.spec_mode import read_spec_locale


def _mk_project(root: Path, locale: str | None = None) -> Path:
    """建最小项目：可选 .fenix/config.yaml（locale=None 即缺省）。"""
    if locale is not None:
        cfg = root / ".fenix" / "config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(f"general:\n  locale: {locale}\n", encoding="utf-8")
    return root


def _mk_spec(root: Path, name: str = "demo", spec_yaml: str | None = None) -> Path:
    """建 spec 目录，可选写入 .spec.yaml 内容。"""
    d = root / "spec" / "changes" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "tasks.md").write_text("# Tasks\n\n- [ ] 1.1 do it\n", encoding="utf-8")
    if spec_yaml is not None:
        (d / ".spec.yaml").write_text(spec_yaml, encoding="utf-8")
    return d


# ── read_spec_locale 各形态 ────────────────────────────────────────────


class TestReadSpecLocale:
    def test_zh_and_en(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        # 两个独立 spec 名各写一档——同一 spec 原地回写同尺寸内容会撞读侧
        # 签名缓存的已知窗口（键取 stat、mtime_ns 同刻 + size 不变即命中旧值，
        # spec_mode 缓存注释明示接受现状），测试避免依赖写入时序。
        _mk_spec(root, "zh-demo", spec_yaml="schema: spec-driven\nlocale: zh\n")
        _mk_spec(root, "en-demo", spec_yaml="schema: spec-driven\nlocale: en\n")
        assert read_spec_locale(root, "zh-demo") == "zh"
        assert read_spec_locale(root, "en-demo") == "en"

    def test_invalid_value_returns_none(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root, spec_yaml="schema: spec-driven\nlocale: fr\n")
        assert read_spec_locale(root, "demo") is None

    def test_missing_field_returns_none(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root, spec_yaml="schema: spec-driven\nmode: full\n")
        assert read_spec_locale(root, "demo") is None

    def test_missing_file_returns_none(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root)
        assert read_spec_locale(root, "demo") is None
        # SPEC 目录整个不存在同样 None，不抛错
        assert read_spec_locale(root, "ghost") is None

    def test_parse_failure_returns_none(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root, spec_yaml="a: [unclosed\n  b: :\n")
        assert read_spec_locale(root, "demo") is None

    def test_invalid_spec_name_returns_none(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root)
        # 路径成分 / 非 str：命名守卫拒绝，不抛错
        assert read_spec_locale(root, "../evil") is None
        assert read_spec_locale(root, None) is None
        assert read_spec_locale(root, 123) is None


# ── spec_locale 优先级链 ───────────────────────────────────────────────


class TestSpecLocalePriority:
    def test_spec_overrides_project(self, tmp_path):
        # 项目 en + SPEC zh → SPEC 覆盖
        root = _mk_project(tmp_path / "a", "en")
        _mk_spec(root, spec_yaml="schema: spec-driven\nlocale: zh\n")
        assert spec_locale(root, "demo") == "zh"

    def test_spec_field_missing_falls_back_to_project(self, tmp_path):
        root = _mk_project(tmp_path / "a", "en")
        _mk_spec(root, spec_yaml="schema: spec-driven\n")
        assert spec_locale(root, "demo") == "en"
        # 项目缺省（zh）+ SPEC 无字段 → zh
        root2 = _mk_project(tmp_path / "b", None)
        _mk_spec(root2, spec_yaml="schema: spec-driven\n")
        assert spec_locale(root2, "demo") == "zh"

    def test_invalid_spec_value_falls_back_to_project(self, tmp_path):
        root = _mk_project(tmp_path / "a", "en")
        _mk_spec(root, spec_yaml="schema: spec-driven\nlocale: fr\n")
        assert spec_locale(root, "demo") == "en"

    def test_empty_spec_name_falls_back_to_project(self, tmp_path):
        root = _mk_project(tmp_path / "a", "en")
        _mk_spec(root)
        assert spec_locale(root, "") == "en"
        assert spec_locale(root, None) == "en"
        # 空 spec_name 不触碰 .spec.yaml（SPEC locale: zh 也不覆盖）
        (root / "spec" / "changes" / "demo" / ".spec.yaml").write_text(
            "schema: spec-driven\nlocale: zh\n", encoding="utf-8")
        assert spec_locale(root, "") == "en"

    def test_project_locale_untouched(self, tmp_path):
        root = _mk_project(tmp_path / "a", "en")
        assert project_locale(root) == "en"


# ── /api/specs 列表与详情透传 ──────────────────────────────────────────


class TestApiPassthrough:
    def _summary(self, root, name="demo", status="drafted"):
        from core.dashboard.data import spec_detail, spec_summary

        return (
            spec_summary(root, name, {"status": status}),
            spec_detail(root, name, {"status": status}),
        )

    def test_locale_passthrough_and_null_shape(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root, spec_yaml="schema: spec-driven\ntitle: 演示标题\nlocale: en\n")
        summary, detail = self._summary(root)
        # string 透传
        assert summary["locale"] == "en"
        assert detail["locale"] == "en"

    def test_missing_is_null_key_present(self, tmp_path):
        root = _mk_project(tmp_path / "a")
        _mk_spec(root, spec_yaml="schema: spec-driven\ntitle: 演示标题\n")
        summary, detail = self._summary(root)
        # 缺失为 null 且键不缺位
        assert "locale" in summary
        assert "locale" in detail
        assert summary["locale"] is None
        assert detail["locale"] is None


# ── 晋升 lint 取值校验 ─────────────────────────────────────────────────


class TestPromotionLocaleLint:
    def test_fr_is_violation_with_prescription(self, tmp_path):
        d = _mk_spec(tmp_path / "a", spec_yaml="schema: spec-driven\nlocale: fr\n")
        violations = lint_locale_dir(d)
        assert len(violations) == 1
        assert "zh" in violations[0] and "en" in violations[0]
        assert "处方" in violations[0]

    def test_en_passes(self, tmp_path):
        d = _mk_spec(tmp_path / "a", spec_yaml="schema: spec-driven\nlocale: en\n")
        assert lint_locale_dir(d) == []

    def test_missing_passes(self, tmp_path):
        d = _mk_spec(tmp_path / "a", spec_yaml="schema: spec-driven\n")
        assert lint_locale_dir(d) == []
        # 文件缺失同样通过（缺失＝不覆盖）
        assert lint_locale_dir(tmp_path / "a" / "spec" / "changes" / "ghost") == []

    def test_null_value_is_violation(self, tmp_path):
        d = _mk_spec(tmp_path / "a", spec_yaml="schema: spec-driven\nlocale:\n")
        assert len(lint_locale_dir(d)) == 1


# ── 晋升 lint：title 通过分支的 locale 缺失告警 ─────────────────────────


class _RecordingLogger:
    """收集 warning 消息的最小 logger（消息为最后一个位置参数）。"""

    def __init__(self):
        self.warnings: list[str] = []

    def warning(self, *args):
        self.warnings.append(args[-1] if args else "")


class TestTitleLintLocaleMissingWarning:
    def _dir(self, tmp_path: Path, body: str) -> Path:
        d = tmp_path / "spec" / "changes" / "demo"
        d.mkdir(parents=True)
        (d / ".spec.yaml").write_text(body, encoding="utf-8")
        return d

    def test_missing_locale_warns_once_and_passes(self, tmp_path):
        # title/title_en 齐备，只缺 locale → 恰一条 locale 缺失告警
        d = self._dir(tmp_path, "schema: spec-driven\ntitle: 演示标题\ntitle_en: English title\n")
        lg = _RecordingLogger()
        assert lint_title_dir(d, "demo", lg) == []  # 不阻塞晋升
        assert len(lg.warnings) == 1
        assert "locale 缺失" in lg.warnings[0]

    def test_present_locale_no_locale_warning(self, tmp_path):
        d = self._dir(tmp_path, "schema: spec-driven\ntitle: 演示标题\nlocale: en\n")
        lg = _RecordingLogger()
        assert lint_title_dir(d, "demo", lg) == []
        assert not any("locale" in w for w in lg.warnings)

    def test_title_missing_violation_does_not_warn_locale(self, tmp_path):
        # title 缺失走违规 return 的分支不重复告警 locale（违规已拦截晋升）
        d = self._dir(tmp_path, "schema: spec-driven\n")
        lg = _RecordingLogger()
        assert len(lint_title_dir(d, "demo", lg)) == 1
        assert not any("locale" in w for w in lg.warnings)

    def test_fr_is_violation_via_value_gate_not_missing_warning(self, tmp_path):
        # 非法取值由 _lint_locale 独立承担违规，title 门不产 locale 缺失告警
        d = _mk_spec(
            tmp_path / "a",
            spec_yaml="schema: spec-driven\ntitle: 演示标题\ntitle_en: English title\nlocale: fr\n",
        )
        lg = _RecordingLogger()
        assert lint_title_dir(d, "demo", lg) == []
        assert not any("locale" in w for w in lg.warnings)
        assert len(lint_locale_dir(d)) == 1


# ── 脚手架：new_change 默认写 locale 行 ────────────────────────────────


class TestScaffoldDefaultLocale:
    def test_default_project_writes_zh(self, tmp_path):
        from core.spec_gen import new_change

        root = _mk_project(tmp_path / "a")  # 无 general.locale（缺省 zh）
        d = new_change(root, "loc-zh-demo")
        text = (d / ".spec.yaml").read_text(encoding="utf-8")
        assert "locale: zh\n" in text
        # 行序契约：locale 紧随 created 行之后
        lines = text.splitlines()
        created_idx = next(i for i, l in enumerate(lines) if l.startswith("created:"))
        assert lines.index("locale: zh") == created_idx + 1

    def test_en_project_writes_en(self, tmp_path):
        from core.spec_gen import new_change

        root = _mk_project(tmp_path / "a", "en")
        d = new_change(root, "loc-en-demo")
        text = (d / ".spec.yaml").read_text(encoding="utf-8")
        assert "locale: en\n" in text
        assert "locale: zh" not in text


# ── evolution 落盘含 locale 行 ─────────────────────────────────────────


class TestEvolutionDraftLocale:
    def _item(self):
        return {
            "item_id": "a" * 12,
            "spec": {
                "name": "evo-locale-demo",
                "capability": "cap-x",
                "proposal_md": "p",
                "design_md": "d",
                "spec_md": "s",
                "tasks_md": "t",
            },
        }

    def _materialize(self, root: Path):
        from core.evolution import materialize_draft

        return materialize_draft(self._item(), root)

    def test_draft_carries_project_locale(self, tmp_path):
        root = _mk_project(tmp_path, "en")
        d, reason = self._materialize(root)
        assert reason == ""
        text = (d / ".spec.yaml").read_text(encoding="utf-8")
        assert "locale: en\n" in text

    def test_default_project_locale_is_zh(self, tmp_path):
        root = _mk_project(tmp_path, None)
        d, reason = self._materialize(root)
        assert reason == ""
        assert "locale: zh\n" in (d / ".spec.yaml").read_text(encoding="utf-8")

    def test_spec_yaml_text_invalid_locale_omits_line(self, tmp_path):
        from core.evolution import spec_yaml_text

        assert "locale:" not in spec_yaml_text("2026-12-17")
        assert "locale:" not in spec_yaml_text("2026-12-17", locale="fr")
        assert "locale: en\n" in spec_yaml_text("2026-12-17", locale="en")


if __name__ == "__main__":
    pytest.main([__file__])
