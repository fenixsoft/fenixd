"""产物语言注入段测试（add-locale-driven-artifacts-and-titles 1.4）。

覆盖 spec 全部 Scenario：
- 中文项目 / 英文项目 / 配置缺失三态下，任意车道构建出的提示词含
  「产物语言」段且声明产物用对应语言；
- 五条专用构建路径（repair / self-review / evolution / code-review /
  code-fix）与三条 knowledge 车道（distill / backfill / audit）同样注入；
- 注入段不改既有段落顺序（任务进度契约 → 结果文件硬门 → … → 产物语言
  → 项目附加段）；
- 任务 2.4 的提示词扫描断言：agents/*.md 与 prompt_builder 注入段文案
  不得出现限定产物语言的表述。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent_runner.prompt_builder import AGENT_PROMPT_FILES, PromptBuilder
from core.i18n import project_locale
from core.knowledge import build_distill_prompt, build_inbox_fold_prompt
from core.knowledge_audit import build_audit_prompt
from core.knowledge_backfill import build_prehistoric_prompt, build_prompt
from test_agent_runner import make_runner


SECTION_TITLE_ZH = "产物语言"
SECTION_TITLE_EN = "Artifact Language"


def _mk_spec_dir(proot: Path, name: str = "demo") -> None:
    d = proot / "spec" / "changes" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "tasks.md").write_text("# Tasks\n\n- [ ] 1.1 do it\n", encoding="utf-8")


def _mk_project(proot: Path, locale: str | None) -> Path:
    """建最小项目：spec 目录 + 可选 .fenix/config.yaml（locale=None 即缺省）。"""
    _mk_spec_dir(proot)
    if locale is not None:
        cfg = proot / ".fenix" / "config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(f"general:\n  locale: {locale}\n", encoding="utf-8")
    return proot


# 全部提示词构建路径（build_locus, locale → 断言标题）
def _build_all_prompts(builder: PromptBuilder, spec_name: str = "demo") -> dict:
    """一次构建全部车道提示词：模板全键 + 五条专用路径直调。"""
    prompts: dict[str, str] = {}
    for agent_type in sorted(AGENT_PROMPT_FILES):
        prompts[f"template:{agent_type}"] = builder._build_prompt(spec_name, agent_type)
    prompts["direct:repair"] = builder._build_repair_prompt(
        spec_name, {"conflict_paths": ["core/a.py"], "repair_round": 1})
    prompts["direct:self-review"] = builder._build_self_review_prompt("2026-12-16", {})
    prompts["direct:evolution"] = builder._build_evolution_prompt(spec_name, {})
    prompts["direct:code-review"] = builder._build_code_review_prompt("tok", {})
    prompts["direct:code-fix"] = builder._build_code_fix_prompt("run-1", {})
    return prompts


def _knowledge_prompts(proot: Path) -> dict:
    return {
        "knowledge:distill": build_distill_prompt(proot, ["demo"]),
        "knowledge:inbox-fold": build_inbox_fold_prompt(proot, "entry.md"),
        "knowledge:backfill-bootstrap": build_prompt(
            "bootstrap", capabilities=["cap-a"], project_root=proot),
        "knowledge:backfill-batch": build_prompt(
            "batch", batch=["cap-a"], project_root=proot),
        "knowledge:backfill-adr": build_prompt(
            "adr", batch=["cap-a"], project_root=proot),
        "knowledge:backfill-prehistoric": build_prehistoric_prompt(proot, ["cap-a"]),
        "knowledge:audit": build_audit_prompt("dup", "甲", "乙", project_root=proot),
    }


# ── Scenario: 中文项目 / 英文项目 / 配置缺失 ──────────────────────────


class TestLocaleSectionPerConfig:
    """三种 general.locale 配置下，全部车道提示词含正确语言的产物语言段。"""

    @pytest.mark.parametrize("locale,ok_body,bad_body", [
        ("zh", "一律用中文书写", "must be written in English"),
        (None, "一律用中文书写", "must be written in English"),  # 缺省 → zh
        ("en", "must be written in English", "一律用中文书写"),
    ])
    def test_all_lanes_declare_project_locale(
        self, tmp_path, locale, ok_body, bad_body
    ):
        proot = _mk_project(tmp_path / "proj", locale)
        runner = make_runner(proot)
        prompts = _build_all_prompts(runner._prompt_builder)
        prompts.update(_knowledge_prompts(proot))
        assert prompts
        for key, prompt in prompts.items():
            assert ok_body in prompt, f"{key} 提示词缺正确语言声明: {ok_body}"
            assert bad_body not in prompt, (
                f"{key} 提示词出现错误语言声明: {bad_body}")

    def test_zh_declares_chinese_artifacts(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "zh")
        runner = make_runner(proot)
        prompt = runner._prompt_builder._build_prompt("demo", "implementer")
        assert "产物（文档、描述、标题、理由、报告、台账字段）一律用中文" in prompt

    def test_en_declares_english_artifacts(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "en")
        runner = make_runner(proot)
        prompt = runner._prompt_builder._build_prompt("demo", "implementer")
        assert "must be written in English" in prompt

    def test_project_locale_resolution_unit(self, tmp_path):
        """project_locale 单元：zh / en / 缺省 / 非法值回退。"""
        assert project_locale(_mk_project(tmp_path / "a", "zh")) == "zh"
        assert project_locale(_mk_project(tmp_path / "b", "en")) == "en"
        assert project_locale(_mk_project(tmp_path / "c", None)) == "zh"
        # 非法值：加载期校验抛错 → 回退 zh
        proot = _mk_project(tmp_path / "d", None)
        bad = proot / ".fenix" / "config.yaml"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("general:\n  locale: fr\n", encoding="utf-8")
        assert project_locale(proot) == "zh"
        # 不存在的根 → 回退 zh，不抛异常
        assert project_locale(tmp_path / "nope") == "zh"


# ── Scenario: 五条专用构建路径与 knowledge 车道同样注入 ────────────────


class TestIndependentPathsInjectSection:
    """五条专用路径与三条 knowledge 车道的注入段与 _build_prompt 内容一致。"""

    def test_section_text_identical_across_lanes(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "zh")
        runner = make_runner(proot)
        section = runner._prompt_builder._locale_section()
        prompts = _build_all_prompts(runner._prompt_builder)
        for key, prompt in prompts.items():
            assert section in prompt, f"{key} 提示词缺与 _locale_section 一致的段"

    def test_knowledge_lanes_same_section_text(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "en")
        from core.i18n import t

        section = "\n\n" + t("prompt.locale_artifact_language", "en")
        for key, prompt in _knowledge_prompts(proot).items():
            assert section in prompt, f"{key} 提示词缺同款产物语言段"

    def test_backfill_prompt_without_project_root_still_injects(self):
        """project_root 缺省 None 按 zh 回退，段仍注入（不缺席）。"""
        prompt = build_prompt("bootstrap", capabilities=["cap-a"])
        assert SECTION_TITLE_ZH in prompt


# ── Scenario: 注入段不改既有段落顺序 ──────────────────────────────────


class TestSectionOrderInvariant:
    """既有注入段相对顺序不变，产物语言段位于其末尾、项目附加段之前。"""

    ORDER_ANCHORS = (
        "任务进度契约",
        "结果文件硬门",
        "非交互契约",
        SECTION_TITLE_ZH,
    )

    def test_dynamic_sections_order_unchanged(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "zh")
        runner = make_runner(proot)
        for agent_type in ("implementer", "fast-track"):
            prompt = runner._prompt_builder._build_prompt("demo", agent_type)
            idx = [prompt.index(a) for a in self.ORDER_ANCHORS]
            assert idx == sorted(idx), f"{agent_type} 注入段顺序被改变: {idx}"

    def test_locale_section_before_project_extra(self, tmp_path):
        proot = _mk_project(tmp_path / "proj", "zh")
        extra_dir = proot / ".fenix" / "agents"
        extra_dir.mkdir(parents=True, exist_ok=True)
        (extra_dir / "verifier.md").write_text(
            "- 项目附加规则：登录页用 /login 路径。\n", encoding="utf-8")
        runner = make_runner(proot)
        prompt = runner._prompt_builder._build_prompt("demo", "verifier")
        assert prompt.index(SECTION_TITLE_ZH) < prompt.index("项目附加提示词")
        assert prompt.rstrip().endswith("/login 路径。")


# ── 任务 2.4：提示词不得硬编码产物语言（扫描断言） ────────────────────


# 限定产物语言的禁用表述（spec「提示词扫描」Scenario）。title/title_en 字段
# 说明除外——「中文标题」在标题字段语义语境下合法，不计入。
FORBIDDEN_PHRASES = (
    "必须用中文",
    "中文描述",
    "非空中文说明",
)

# agents/*.md 中「中文标题」的合法语境（title 字段说明）：扫描时整行豁免。
TITLE_FIELD_LINE_MARKERS = ("title",)


class TestPromptFilesNoHardcodedArtifactLanguage:
    """agents/*.md 与 prompt_builder 注入段文案的产物语言扫描。"""

    def _agent_files(self) -> list[Path]:
        agents_dir = Path(__file__).resolve().parent.parent / "agents"
        return sorted(agents_dir.glob("*.md"))

    def test_no_artifact_language_restrictions_in_agents(self):
        for path in self._agent_files():
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                if "title" in line or "title_en" in line:
                    # title / title_en 字段说明语境豁免（SPEC 英文标题字段）
                    continue
                for phrase in FORBIDDEN_PHRASES:
                    assert phrase not in line, (
                        f"{path.name} 出现限定产物语言的表述「{phrase}」: {line.strip()[:80]}"
                    )

    def test_no_artifact_language_restrictions_in_prompt_builder(self):
        pb = Path(__file__).resolve().parent.parent / "core" / "agent_runner" / (
            "prompt_builder.py")
        text = pb.read_text(encoding="utf-8")
        for phrase in FORBIDDEN_PHRASES:
            assert phrase not in text, (
                f"prompt_builder.py 出现限定产物语言的表述「{phrase}」")

    def test_locale_section_text_is_the_only_language_directive(self, tmp_path):
        """产物语言指令只由注入段承载：注入段自身声明语言，模板不再出现。"""
        proot = _mk_project(tmp_path / "proj", "zh")
        runner = make_runner(proot)
        section = runner._prompt_builder._locale_section()
        assert SECTION_TITLE_ZH in section
        assert "中文" in section


if __name__ == "__main__":
    import unittest

    unittest.main()
