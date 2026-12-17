"""tests/test_docs_lint.py — 帮助文档检查器 pytest 门（expand-help-docs-coverage-ux 4.2/5.2）。

两层结构：
1. **真实库零违规**（full-suite 门 + D6 slug 基线）：scripts/docs_lint.py 五项
   检查对当前 docs/help/ 全库零违规；llms.txt 覆盖断言（索引集合与文档全集
   双向一致，排除 images/、CHANGELOG.md、llms.txt 自身）随本文件执行；
   gen_llms_txt.py --check 拦截漂移。
2. **检查器自身有效性**：tmp 构造断链/锚点断链/图片缺失/哨兵双写/知识页符号
   缺失用例，验证检查入口能捕获各类违规（失败输出与独立运行一致——同一
   run_lint 入口，逐条含文件+行号+描述）。
"""
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.docs_lint import REPO_ROOT, run_lint, check_style
from scripts.gen_llms_txt import collect_docs, generate, parse_readme_descriptions

# ── 真实库零违规（full-suite 门 + D6 基线）─────────────────────────────


def test_full_repo_docs_lint_zero_violations():
    """docs/help 全库五项检查零违规（D6 slug 基线回归兜底：前端 slug/锚点
    算法漂移、新增断链、哨兵口径扩散、知识页符号漂移均在此显形）。"""
    violations = run_lint(repo_root=REPO_ROOT)
    assert not violations, (
        "docs lint 存在违规（python3 scripts/docs_lint.py 独立运行可见同款明细）:\n"
        + "\n".join(violations)
    )


def test_llms_txt_covers_all_docs_bidirectionally():
    """llms.txt 覆盖断言：索引记录集合与文档全集双向一致（排除 images/、
    CHANGELOG.md、llms.txt 自身）；逐条含相对路径与简介。"""
    docs_dir = REPO_ROOT / "docs" / "help"
    llms_path = docs_dir / "llms.txt"
    assert llms_path.is_file(), "docs/help/llms.txt 不存在（运行 scripts/gen_llms_txt.py 生成入库）"
    text = llms_path.read_text(encoding="utf-8")
    indexed = {
        m.group(2)
        for m in __import__("re").finditer(r"\[([^\]]+)\]\(([^)]+\.md)\)", text)
    }
    expected = set(collect_docs(docs_dir))
    missing = sorted(expected - indexed)
    extra = sorted(indexed - expected)
    assert not missing, f"llms.txt 未收录的文档: {missing}"
    assert not extra, f"llms.txt 索引了不存在的文档: {extra}"
    # 每条记录含一句话简介（非空冒号后段）
    for line in text.splitlines():
        if line.startswith("- ["):
            assert ": " in line, f"索引条目缺简介: {line}"


def test_gen_llms_txt_check_detects_drift(tmp_path):
    """--check 拦截漂移：文档全集变化后未重新生成 → 非零退出并列出未收录路径。"""
    import scripts.gen_llms_txt as g

    docs = tmp_path / "help"
    docs.mkdir()
    (docs / "README.md").write_text(
        "# 帮助中心\n\n| # | 文档 | 一句话简介 |\n|---|------|-----------|\n"
        "| 01 | [快速上手](getting-started/01-quick-start.md) | 端到端流程 |\n",
        encoding="utf-8",
    )
    (docs / "getting-started").mkdir()
    (docs / "getting-started" / "01-quick-start.md").write_text("# 快速上手\n", encoding="utf-8")
    (docs / "llms.txt").write_text(generate(docs), encoding="utf-8")
    # 全集新增一篇但未重新生成 → --check 非零
    (docs / "getting-started" / "02-new.md").write_text("# 新文档\n", encoding="utf-8")
    rc = g.main(["--check", "--docs-dir", str(docs)])
    assert rc != 0
    # 重新生成后 --check 通过
    (docs / "llms.txt").write_text(generate(docs), encoding="utf-8")
    assert g.main(["--check", "--docs-dir", str(docs)]) == 0


def test_llms_txt_fallback_for_off_table_docs(tmp_path):
    """表外条目兜底：README 自身不在分组表内时用内置固定简介，不因表外失败。"""
    docs = tmp_path / "help"
    docs.mkdir()
    (docs / "README.md").write_text("# 帮助中心\n\n（无表格）\n", encoding="utf-8")
    content = generate(docs)
    assert "(README.md): " in content
    line = next(l for l in content.splitlines() if l.startswith("- [README]"))
    assert line.split(": ", 1)[1]  # 简介非空


# ── 检查器自身有效性（tmp 构造各类违规）────────────────────────────────


@pytest.fixture()
def lint_env(tmp_path):
    """最小帮助文档树 + 空知识页目录的检查环境（repo_root=tmp）。"""
    root = tmp_path / "repo"
    docs = root / "docs" / "help"
    knowledge = root / "spec" / "knowledge" / "domains" / "docs-help"
    knowledge.mkdir(parents=True)
    (docs / "getting-started").mkdir(parents=True)
    (docs / "images").mkdir()
    (docs / "README.md").write_text(
        "# 帮助中心\n\n指向 [指南](getting-started/01-guide.md) 与 [指南小节](getting-started/01-guide.md#小节甲)。\n",
        encoding="utf-8",
    )
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n正文。\n\n![示意图](../images/pic.png)\n",
        encoding="utf-8",
    )
    (docs / "images" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return root, docs, knowledge


def test_clean_tree_passes(lint_env):
    root, docs, _ = lint_env
    assert run_lint(repo_root=root, docs_dir=docs) == []


def test_broken_link_detected(lint_env):
    root, docs, _ = lint_env
    (docs / "README.md").write_text(
        "# 帮助中心\n\n指向 [不存在](getting-started/99-missing.md)。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("99-missing.md" in x and "README.md:3" in x for x in v), v


def test_broken_anchor_detected(lint_env):
    root, docs, _ = lint_env
    (docs / "README.md").write_text(
        "# 帮助中心\n\n指向 [指南](getting-started/01-guide.md#不存在的小节)。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("锚点不存在" in x and "#不存在的小节" in x for x in v), v


def test_in_doc_anchor_resolves_cjk_slug(lint_env):
    root, docs, _ = lint_env
    # CJK 锚点与 slug 算法：本篇 #小节甲 命中（零违规基线的 D6 同款口径）
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n跳转 [甲](#小节甲)。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("01-guide.md" in x for x in v), v
    # 锚点拼错（不存在的 slug）被捕获
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n跳转 [乙](#小节乙)。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("锚点不存在（本篇）：#小节乙" in x for x in v), v


def test_missing_image_detected(lint_env):
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n![缺失](../images/gone.png)\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("图片文件不存在" in x and "gone.png" in x for x in v), v


def test_inline_code_link_example_not_flagged(lint_env):
    """反引号内的 markdown 链接写法示例是文档内容，不是真实引用（检查 1/3
    剥离行内代码后不参与链接/图片扫描；行外真实链接仍正常检查）。"""
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n正文。\n\n写法示范：`[标题](不存在.md)` 保持字面。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("01-guide.md" in x for x in v), v
    # 剥离不放过真违规：行外真实坏链仍被捕获
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n写法示范：`[标题](不存在.md)` 保持字面。\n\n指向 [缺](缺失.md)。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("缺失.md" in x for x in v), v


def test_heading_slug_strips_image_and_underline_emphasis(lint_env):
    """标题纯文本提取与前端 inlinePlainText 同口径（图片整段剔除、下划线强调
    剥标记）：含图片/下划线强调的标题与前端渲染算出同一 id，锚点命中不误报。"""
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n正文。\n\n"
        "## 图标加图片的标题 ![图](../images/pic.png)\n\n"
        "## 下划线 _emph_ 标题\n\n跳转 [甲](#图标加图片的标题) 与 [乙](#下划线-emph-标题)。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("01-guide.md" in x for x in v), v


def test_sentinel_spread_detected(lint_env):
    root, docs, knowledge = lint_env
    # 基准文件之外的文档声明同一数值口径 → 哨兵双写违规
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n预算键 `agents.impl_run_budget` 代码缺省 6（勿改口径）。\n",
        encoding="utf-8",
    )
    sentinels = [{
        "pattern": r"impl_run_budget[^\n]{0,40}(?:代码缺省|缺省|默认|模板)\s*\d",
        "desc": "实现尝试预算数值口径",
        "baseline": "reference/09-config.md",
    }]
    v = run_lint(repo_root=root, docs_dir=docs, knowledge_dir=knowledge, sentinels=sentinels)
    assert any("哨兵双写" in x and "实现尝试预算" in x for x in v), v
    # 恢复夹具原内容（前半段的哨兵正文覆盖了 01-guide，README 的跨文档锚点依赖其标题）
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n正文。\n\n![示意图](../images/pic.png)\n",
        encoding="utf-8",
    )
    # 同口径只在基准内声明不报（基准排除口径）
    (docs / "reference").mkdir(exist_ok=True)
    (docs / "reference" / "09-config.md").write_text(
        "# 配置参考\n\n`agents.impl_run_budget` 代码缺省 6。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs, knowledge_dir=knowledge, sentinels=sentinels)
    assert not any("哨兵双写" in x for x in v), v


def test_knowledge_code_anchor_missing_symbol_detected(lint_env):
    root, docs, knowledge = lint_env
    (root / "core").mkdir()
    (root / "core" / "real_mod.py").write_text("def real_symbol():\n    pass\n", encoding="utf-8")
    # 符号在场的锚点：零违规
    (knowledge / "help-docs.md").write_text(
        "# 帮助文档集\n\n实现：`core/real_mod.py`（real_symbol）。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs, knowledge_dir=knowledge)
    assert v == [], v
    # 符号缺失：违规列出符号名
    (knowledge / "help-docs.md").write_text(
        "# 帮助文档集\n\n实现：`core/real_mod.py`（ghost_symbol）。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs, knowledge_dir=knowledge)
    assert any("ghost_symbol" in x for x in v), v
    # 文件缺失：违规列出路径
    (knowledge / "help-docs.md").write_text(
        "# 帮助文档集\n\n实现：`core/missing_mod.py`。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs, knowledge_dir=knowledge)
    assert any("missing_mod.py" in x and "文件不存在" in x for x in v), v


def test_violation_output_matches_standalone_run(lint_env, capsys):
    """pytest 用例失败输出与独立运行一致：同一 run_lint 入口产出的违规行含
    文件+行号+描述三要素。"""
    root, docs, _ = lint_env
    (docs / "README.md").write_text(
        "# 帮助中心\n\n断链 [x](getting-started/99-missing.md)。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert len(v) == 1
    line = v[0]
    assert line.startswith("README.md:") and "99-missing.md" in line


# ── 第⑥项「可读性与读者身份」与知识页链接放行（rewrite-help-docs-for-users 2.2）──

from scripts.docs_lint import (  # noqa: E402
    check_r1_spec_language,
    check_r2_line_anchor,
    check_r3_internal_slug,
    check_r4_private_symbol,
    check_r5_source_path,
)


def test_readability_r1_spec_language(lint_env):
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n框架 MUST 将停摆归入两类。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("01-guide.md:5" in x and "R1" in x and "MUST" in x for x in v), v
    # 围栏内同一文本不报
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n```\n框架 MUST 将停摆归入两类。\n```\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("R1" in x for x in v), v


def test_readability_r2_line_anchor(lint_env):
    root, docs, _ = lint_env
    assert check_r2_line_anchor("admin_monitor（`:4126` 对 frozen 跳过）")
    assert check_r2_line_anchor("见 `L4126` 处")
    assert check_r2_line_anchor("见 core/admin_monitor.py:4126")
    assert not check_r2_line_anchor("见 `core/admin_monitor.py` 模块")
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\nadmin_monitor（`:4126` 对 frozen 跳过）与 core/admin_monitor.py:4126。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert len([x for x in v if "R2" in x]) == 2, v


def test_readability_r3_slug(lint_env):
    assert check_r3_internal_slug("见 add-freeze-stop-inflight-agents 与 interrupt-recovery-preserve")
    assert check_r3_internal_slug("interrupt-recovery-preserve")
    assert not check_r3_internal_slug("fix-login-retry")
    assert not check_r3_internal_slug("evo-stale-code")
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\nadd-freeze-stop-inflight-agents、interrupt-recovery-preserve、"
        "fix-login-retry、evo-stale-code。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    r3 = [x for x in v if "R3" in x]
    assert len(r3) == 2, v
    assert not any("fix-login-retry" in x or "evo-stale-code" in x for x in r3), r3


def test_readability_r4_r5_reference_exemption(lint_env):
    root, docs, _ = lint_env
    (docs / "reference").mkdir(exist_ok=True)
    body = "# 参考\n\n`_frozen_hold` 与 `core/state_machine.py`。\n"
    (docs / "reference" / "10-artifacts.md").write_text(body, encoding="utf-8")
    (docs / "getting-started" / "03-lifecycle.md").write_text(
        "# 生命周期\n\n`_frozen_hold` 与 `core/state_machine.py`。\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("10-artifacts.md" in x for x in v), v
    hits = [x for x in v if "03-lifecycle.md" in x]
    assert any("R4" in x and "_frozen_hold" in x for x in hits), hits
    assert any("R5" in x and "core/state_machine.py" in x for x in hits), hits
    # 根级 CHANGELOG.md 同豁免
    assert check_r4_private_symbol("`_frozen_hold`", exempt=True) == []
    assert check_r5_source_path("`core/state_machine.py`", exempt=True) == []


def test_readability_user_vocabulary_allowed(lint_env):
    root, docs, _ = lint_env
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n"
        "`agents.impl_run_budget`、`spec/changes/<name>/`、`.fenix/STATE.md`、"
        "`blocked`、`/fenix-new`、`bin/fenix_cli.py`。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("R1" in x or "R2" in x or "R3" in x or "R4" in x or "R5" in x for x in v), v


def test_link_check_allows_existing_repo_knowledge_md(lint_env):
    root, docs, knowledge = lint_env
    (knowledge / "help-docs.md").write_text("# 帮助文档集\n\n正文。\n", encoding="utf-8")
    (docs / "README.md").write_text(
        "# 帮助中心\n\n指向 [知识页](../../spec/knowledge/domains/docs-help/help-docs.md)。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("help-docs.md" in x for x in v), v


def test_link_check_rejects_escape_root_and_missing_repo_md(lint_env):
    root, docs, _ = lint_env
    (docs / "README.md").write_text(
        "# 帮助中心\n\n越界 [外](../../../outside.md) 与缺失 [无](../../spec/knowledge/domains/docs-help/missing.md)。\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("README.md" in x and "outside.md" in x for x in v), v
    assert any("README.md" in x and "missing.md" in x for x in v), v


# ── 第⑦项 文风（S1–S9，2026-12-16 用户裁决去 AI 味回潮守卫）────────────────

def test_style_s1_s2_s3_line_rules():
    content = (
        "# 篇\n\n读完这篇，你能判断路线。\n\n"
        "当 SPEC 到达 done——也就是验证通过——时。\n\n"
        "什么时候你会用到：…\n\n对用户意味着什么：…\n\n问题是 x 所以 y。\n\n"
        "```\n# 注释 —— 代码块内也判\n```\n"
    )
    v = check_style("getting-started/01-guide.md", content)
    # S1 逐行报：正文一行（含两个破折号）+ 代码块一行 = 2
    assert sum("S1" in x for x in v) == 2, v
    assert any("S2" in x and ":3 " in x for x in v), v
    assert sum("S3" in x for x in v) == 3, v  # 什么时候你会用到 / 对用户意味着什么 / 问题是…所以


def test_style_s4_boldlead_limit():
    six = "# 篇\n\n" + "\n".join(f"- **项{i}**：说明。" for i in range(1, 7)) + "\n"
    v = check_style("guides/01-guide.md", six)
    assert any("S4" in x and "6 条" in x for x in v), v
    five = "# 篇\n\n" + "\n".join(f"- **项{i}**：说明。" for i in range(1, 6)) + "\n"
    assert not any("S4" in x for x in check_style("guides/01-guide.md", five))


def test_style_s5_s8_density_min_chars_and_exempt():
    short = "# 篇\n\n" + "甲：乙（丙）。" * 10 + "\n"  # 高密度但 < 300 字：不判
    assert not any(f" S{s}" in x for x in check_style("getting-started/01-guide.md", short) for s in (5, 6, 7, 8))
    dense = "# 篇\n\n" + ("冒号：标签（括注）。一类、二类、三类。" * 60) + "\n"
    assert not any(f" S{s}" in x for s in (5, 6, 7, 8) for x in check_style("reference/01-guide.md", dense))  # 查阅面豁免
    v = check_style("getting-started/01-guide.md", dense)
    for s in (5, 6, 7, 8):
        assert any(f" S{s} " in x for x in v), (s, v)


def test_style_s9_consecutive_one_sentence_paragraphs():
    body = "# 篇\n\n第一段只有一句。\n\n第二段也只有一句。\n\n第三段还是只有一句。\n\n第四段有两句。第四段确实有两句。\n"
    v = check_style("guides/01-guide.md", body)
    assert any("S9" in x and "3 段" in x for x in v), v
    ok = "# 篇\n\n第一段只有一句。\n\n第二段也只有一句。\n\n第三段有两句。第三段确实有两句。\n"
    assert not any("S9" in x for x in check_style("guides/01-guide.md", ok))



# ── 第⑧项 双语配对（bilingual-help-docs，2026-12-17）────────────────────────────

def test_bilingual_not_checked_without_en_dir(lint_env):
    root, docs, _ = lint_env  # 无 en/ 目录：契约未激活
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("双语" in x for x in v), v


def test_bilingual_missing_en_and_orphan_en(lint_env):
    root, docs, _ = lint_env
    (docs / "en" / "getting-started").mkdir(parents=True)
    (docs / "en" / "README.md").write_text("# Help Center\n\nSee [guide](getting-started/01-guide.md).\n", encoding="utf-8")
    (docs / "en" / "orphan.md").write_text("# Orphan\n\nNo Chinese source.\n", encoding="utf-8")
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("getting-started/01-guide.md 双语缺英文版" in x for x in v), v
    assert any("en/orphan.md 英文覆盖层无中文原稿" in x for x in v), v


def test_bilingual_heading_count_mismatch(lint_env):
    root, docs, _ = lint_env
    (docs / "en" / "getting-started").mkdir(parents=True)
    (docs / "en" / "README.md").write_text("# Help Center\n\nSee [guide](getting-started/01-guide.md).\n", encoding="utf-8")
    # 中文稿有 2 个标题（# 指南 / ## 小节甲），英文稿漏译小节
    (docs / "en" / "getting-started" / "01-guide.md").write_text(
        "# Guide\n\nBody.\n\n![diagram](../../images/pic.png)\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert any("en/getting-started/01-guide.md 双语标题数不一致：中文 2 个 / 英文 1 个" in x for x in v), v


def test_bilingual_changelog_exempt_and_pairs_pass(lint_env):
    root, docs, _ = lint_env
    (docs / "CHANGELOG.md").write_text("# 变更记录\n\n- 条目。\n", encoding="utf-8")
    (docs / "en" / "getting-started").mkdir(parents=True)
    (docs / "en" / "README.md").write_text("# Help Center\n\nSee [guide](getting-started/01-guide.md).\n", encoding="utf-8")
    (docs / "en" / "getting-started" / "01-guide.md").write_text(
        "# Guide\n\n## Section A\n\nBody.\n\n![diagram](../../images/pic.png)\n", encoding="utf-8"
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("双语" in x for x in v), v  # CHANGELOG 豁免；其余配对且标题数一致


def test_repo_root_relative_knowledge_link_form(lint_env):
    """知识页链接统一写 spec/knowledge/…（无 ../ 前缀，中英文稿同写法）：lint 按仓库根解析放行。"""
    root, docs, _ = lint_env
    kp = root / "spec" / "knowledge" / "domains" / "x" / "page.md"
    kp.parent.mkdir(parents=True)
    kp.write_text("# Page\n\n## Rules\n\nbody\n", encoding="utf-8")
    (docs / "getting-started" / "01-guide.md").write_text(
        "# 指南\n\n## 小节甲\n\n见 [Rules](spec/knowledge/domains/x/page.md#rules) 与 [坏锚点](spec/knowledge/domains/x/page.md#missing)。\n\n![示意图](../images/pic.png)\n",
        encoding="utf-8",
    )
    (docs / "en" / "getting-started").mkdir(parents=True)
    (docs / "en" / "README.md").write_text("# Help\n\n[guide](getting-started/01-guide.md)\n", encoding="utf-8")
    (docs / "en" / "getting-started" / "01-guide.md").write_text(
        "# Guide\n\n## Section A\n\nSee [Rules](spec/knowledge/domains/x/page.md#rules).\n\n![diagram](../../images/pic.png)\n",
        encoding="utf-8",
    )
    v = run_lint(repo_root=root, docs_dir=docs)
    assert not any("spec/knowledge/domains/x/page.md#rules" in x for x in v), v            # zh 与 en 的仓库根相对链接均放行
    assert not any("en/getting-started/01-guide.md" in x for x in v), v                     # en 稿同样放行
    assert any("#missing" in x for x in v), v                                               # 目标存在但锚点缺失仍报


# ── 帮助文档清单 manifest.json（bilingual-help-docs / fenixd-website 消费的单源导出）────

def test_help_manifest_in_sync():
    """docs/help/manifest.json 与 HELP_DOC_ORDER 顺序、分组、双语 H1 标题一致（--check 同门）。"""
    import subprocess
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "gen_help_manifest.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_help_manifest_shape():
    import json
    m = json.loads((REPO_ROOT / "docs" / "help" / "manifest.json").read_text(encoding="utf-8"))
    from core.dashboard.server import HELP_DOC_ORDER
    assert [d["name"] for d in m["docs"]] == list(HELP_DOC_ORDER)
    by = {d["name"]: d for d in m["docs"]}
    assert by["README.md"]["group"] == "" and by["README.md"]["title_en"] == "Fenix Help Center"
    assert by["guides/07-governance-safeguards.md"]["group"] == "guides"
    assert by["CHANGELOG.md"]["title_en"] is None  # 无英文版的文档 title_en 为 null
    assert {g["key"] for g in m["groups"]} >= {"getting-started", "scenarios", "guides", "reference", "runbooks", ""}
