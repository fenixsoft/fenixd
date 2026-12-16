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

from scripts.docs_lint import REPO_ROOT, run_lint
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
    # 根级 install.md / CHANGELOG.md 同豁免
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
