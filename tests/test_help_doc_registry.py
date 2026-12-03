"""tests/test_help_doc_registry.py — HELP_DOC_ORDER 注册守卫（fix-help-center-delivery 2.1）。

docs/help/ 根目录实际 .md 全集与 core.dashboard.server.HELP_DOC_ORDER 强一致（双向）：
- 漏登（新增文档未登记阅读动线清单）→ 本测试失败并列出文件名；
- 幽灵登记（清单登记了磁盘上不存在的文件名）→ 失败并列出条目；
- 16-prototype-annotation.md 显式在清单断言（1.2 补登的防回退锚）。

排序兜底（help_routes._api_help_docs 对未登记者字典序追加，D3 保留为显示层
容错）不删除；「兜底不可达」由本守卫机械保证——新增文档不登记 HELP_DOC_ORDER
必然在此失败，不会静默靠兜底通过。

注：本守卫按平铺目录（根目录一层 ``*.md``）断言；P1 IA 分组重组迁移时须
同步升级为递归 ``**/*.md`` + 组内路径清单（design.md Risks 已声明该演进点）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.dashboard.server import HELP_DOC_NAME_RE, HELP_DOC_ORDER, HELP_DOCS_DIR


def _actual_doc_names() -> set:
    """docs/help/ 根目录实际 .md 文件名集合（与 _api_help_docs 同一收集口径）。"""
    help_dir = HELP_DOCS_DIR.resolve()
    assert help_dir.is_dir(), f"帮助文档目录缺失: {help_dir}"
    return {
        p.name for p in help_dir.iterdir()
        if p.is_file() and HELP_DOC_NAME_RE.match(p.name)
    }


def test_no_unregistered_docs():
    """docs/help/ 每个 .md 都登记在 HELP_DOC_ORDER，失败信息列出未登记文件名。"""
    unregistered = sorted(_actual_doc_names() - set(HELP_DOC_ORDER))
    assert not unregistered, (
        "docs/help/ 存在未登记 HELP_DOC_ORDER 的文档（新增文档必须登记阅读动线清单，"
        "清单位于 core/dashboard/server.py HELP_DOC_ORDER）: "
        f"{unregistered}"
    )


def test_no_ghost_registry_entries():
    """HELP_DOC_ORDER 不含 docs/help/ 下不存在的幽灵条目，失败信息列出条目。"""
    ghosts = sorted(set(HELP_DOC_ORDER) - _actual_doc_names())
    assert not ghosts, (
        f"HELP_DOC_ORDER 登记了 docs/help/ 下不存在的文档（幽灵条目）: {ghosts}"
    )


def test_registry_has_no_duplicates():
    assert len(HELP_DOC_ORDER) == len(set(HELP_DOC_ORDER)), (
        "HELP_DOC_ORDER 存在重复登记条目"
    )


def test_prototype_annotation_registered():
    """16-prototype-annotation.md 已登记（阅读动线：置于 15 号之前）。"""
    assert "16-prototype-annotation.md" in HELP_DOC_ORDER
    assert HELP_DOC_ORDER.index("16-prototype-annotation.md") \
        < HELP_DOC_ORDER.index("15-dsh-harness-runbook.md")
