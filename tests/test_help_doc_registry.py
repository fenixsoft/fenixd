"""tests/test_help_doc_registry.py — HELP_DOC_ORDER 注册守卫。

restructure-help-docs-ia 1.5：文档集按 IA 分组迁入 getting-started/guides/
reference/runbooks 四组后，守卫升级为**递归全集**断言。

docs/help/ 递归实际 .md 全集（``**/*.md``，排除 images/ 目录）与
core.dashboard.server.HELP_DOC_ORDER（组内相对路径形态）强一致（双向）：

- 漏登（新增文档未登记阅读动线清单）→ 本测试失败并列出相对路径；
- 幽灵登记（清单登记了磁盘上不存在的相对路径）→ 失败并列出条目；
- 根级 README.md 与 install.md 显式在清单断言（索引与附录的防回退锚）。

排序兜底（help_routes._api_help_docs 对未登记者字典序追加，D3 保留为显示层
容错）不删除；「兜底不可达」由本守卫机械保证——新增文档不登记 HELP_DOC_ORDER
必然在此失败，不会静默靠兜底通过。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard.server import HELP_DOC_NAME_RE, HELP_DOC_ORDER, HELP_DOCS_DIR

# 静态图片目录：保持根级且不参与文档注册（守卫限定 .md 全集并显式排除）
_EXCLUDED_DIRS = {"images"}


def _actual_doc_paths() -> set:
    """docs/help/ 递归实际 .md 相对路径集合（POSIX 形态，排除 images/）。"""
    help_dir = HELP_DOCS_DIR.resolve()
    assert help_dir.is_dir(), f"帮助文档目录缺失: {help_dir}"
    paths = set()
    for p in help_dir.rglob("*.md"):
        if not p.is_file():
            continue
        rel = p.relative_to(help_dir)
        if rel.parts and rel.parts[0] in _EXCLUDED_DIRS:
            continue
        posix = rel.as_posix()
        assert HELP_DOC_NAME_RE.match(posix), f"非法文档相对路径: {posix}"
        paths.add(posix)
    return paths


def test_no_unregistered_docs():
    """每个递归 .md 都登记在 HELP_DOC_ORDER，失败信息列出未登记相对路径。"""
    unregistered = sorted(_actual_doc_paths() - set(HELP_DOC_ORDER))
    assert not unregistered, (
        "docs/help/ 存在未登记 HELP_DOC_ORDER 的文档（新增文档必须登记阅读动线清单，"
        "清单位于 core/dashboard/server.py HELP_DOC_ORDER）: "
        f"{unregistered}"
    )


def test_no_ghost_registry_entries():
    """HELP_DOC_ORDER 不含 docs/help/ 下不存在的幽灵条目，失败信息列出条目。"""
    ghosts = sorted(set(HELP_DOC_ORDER) - _actual_doc_paths())
    assert not ghosts, (
        f"HELP_DOC_ORDER 登记了 docs/help/ 下不存在的文档（幽灵条目）: {ghosts}"
    )


def test_registry_has_no_duplicates():
    assert len(HELP_DOC_ORDER) == len(set(HELP_DOC_ORDER)), (
        "HELP_DOC_ORDER 存在重复登记条目"
    )


def test_root_index_and_appendix_registered():
    """根级 README.md（索引）与附录区文档（install.md / CHANGELOG.md）必须在清单中登记。"""
    assert "README.md" in HELP_DOC_ORDER
    assert "install.md" in HELP_DOC_ORDER
    # CHANGELOG.md 附录位锚（expand-help-docs-coverage-ux 2.1：install.md 之后）
    assert "CHANGELOG.md" in HELP_DOC_ORDER
    assert HELP_DOC_ORDER.index("CHANGELOG.md") > HELP_DOC_ORDER.index("install.md")


def test_reading_flow_group_order():
    """阅读动线：README → getting-started → scenarios → guides → reference → runbooks → 附录。"""
    group_rank = {
        "": 0,                     # 根级 README
        "getting-started": 1,
        "scenarios": 2,
        "guides": 3,
        "reference": 4,
        "runbooks": 5,
    }
    appendix_entries = {"install.md", "CHANGELOG.md"}  # 附录区（根级非索引文档）
    ranks = []
    for name in HELP_DOC_ORDER:
        if name in appendix_entries:
            ranks.append(6)        # 附录压尾
            continue
        group = name.split("/", 1)[0] if "/" in name else ""
        ranks.append(group_rank[group])
    assert ranks == sorted(ranks), f"HELP_DOC_ORDER 分组动线乱序: {HELP_DOC_ORDER}"
