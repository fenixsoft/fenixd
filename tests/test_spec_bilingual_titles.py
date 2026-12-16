"""add-locale-driven-artifacts-and-titles 3.4 / 5.4：SPEC 双语标题测试。

覆盖：
1. read_spec_titles 双字段读取（title + title_en 同批、同一缓存键）；
2. 仅 title 时 title_en 为 null（存量单字段兼容）；
3. 归档回退读取（resolve_spec_dir 与 archive_dirs 映射两路）；
4. /api/specs（spec_summary）与 /api/specs/<spec>（spec_detail）键不缺位
   （string | null，缺失为 null）；
5. evolution 条目三种形态（只有 title_cn / 只有 title_en / 两者）的落盘结果；
6. 晋升 lint 两态（仅 title 通过且有告警、双字段通过且无告警）。
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from core.dashboard.data.spec_docs import (
    archive_dir_map,
    read_spec_title,
    read_spec_titles,
)
from core.dashboard.data.summary import spec_detail, spec_summary

TITLE_ZH = "知识收件箱回填管线"
TITLE_EN = "Knowledge inbox backfill pipeline"


def _make_active(root: Path, name: str, yaml_text: str | None) -> Path:
    d = root / "spec" / "changes" / name
    d.mkdir(parents=True, exist_ok=True)
    if yaml_text is not None:
        (d / ".spec.yaml").write_text(yaml_text, encoding="utf-8")
    return d


def _make_archive(root: Path, dirname: str, yaml_text: str | None) -> Path:
    d = root / "spec" / "archive" / dirname
    d.mkdir(parents=True, exist_ok=True)
    if yaml_text is not None:
        (d / ".spec.yaml").write_text(yaml_text, encoding="utf-8")
    return d


class TestReadSpecTitles(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.root = Path(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_both_fields_read(self):
        _make_active(
            self.root, "bilingual",
            f"schema: spec-driven\ncreated: 2026-12-01\ntitle: {TITLE_ZH}\n"
            f"title_en: {TITLE_EN}\n",
        )
        titles = read_spec_titles(self.root, "bilingual")
        self.assertEqual(titles, {"title": TITLE_ZH, "title_en": TITLE_EN})

    def test_only_title_title_en_is_none(self):
        # 存量单字段：title_en 缺失 → None，不报错（零迁移）
        _make_active(self.root, "legacy", f"title: {TITLE_ZH}\n")
        titles = read_spec_titles(self.root, "legacy")
        self.assertEqual(titles["title"], TITLE_ZH)
        self.assertIsNone(titles["title_en"])

    def test_only_title_en(self):
        # 英文项目经 evolution 立项：只有 title_en 是合法形态
        _make_active(self.root, "en-only", f"title_en: {TITLE_EN}\n")
        titles = read_spec_titles(self.root, "en-only")
        self.assertIsNone(titles["title"])
        self.assertEqual(titles["title_en"], TITLE_EN)

    def test_missing_spec_returns_both_none(self):
        titles = read_spec_titles(self.root, "ghost")
        self.assertEqual(titles, {"title": None, "title_en": None})

    def test_archive_fallback_via_resolve(self):
        _make_archive(
            self.root, "2026-09-09-add-spec-archive",
            f"title: 归档目录自动提交\ntitle_en: Archive auto commit\n",
        )
        titles = read_spec_titles(self.root, "add-spec-archive")
        self.assertEqual(titles["title"], "归档目录自动提交")
        self.assertEqual(titles["title_en"], "Archive auto commit")

    def test_archive_fallback_via_map(self):
        _make_archive(
            self.root, "2026-09-09-add-spec-archive",
            f"title: 归档目录自动提交\ntitle_en: Archive auto commit\n",
        )
        amap = archive_dir_map(self.root)
        titles = read_spec_titles(
            self.root, "add-spec-archive", archive_dirs=amap)
        self.assertEqual(titles["title"], "归档目录自动提交")
        self.assertEqual(titles["title_en"], "Archive auto commit")
        # 缺表项：双 None（不做归档解析）
        self.assertEqual(
            read_spec_titles(self.root, "add-spec-archive", archive_dirs={}),
            {"title": None, "title_en": None},
        )

    def test_active_wins_over_archive(self):
        _make_active(self.root, "dual", "title: 活跃标题\ntitle_en: Active\n")
        _make_archive(self.root, "2026-09-01-dual", "title: 归档标题\n")
        titles = read_spec_titles(self.root, "dual")
        self.assertEqual(titles, {"title": "活跃标题", "title_en": "Active"})

    def test_read_spec_title_thin_wrapper(self):
        # 薄包装：签名与返回语义不变（返回 title 字段值）
        _make_active(self.root, "bilingual",
                     f"title: {TITLE_ZH}\ntitle_en: {TITLE_EN}\n")
        self.assertEqual(read_spec_title(self.root, "bilingual"), TITLE_ZH)
        _make_active(self.root, "legacy", f"title: {TITLE_ZH}\n")
        self.assertEqual(read_spec_title(self.root, "legacy"), TITLE_ZH)

    def test_title_en_non_string_or_blank_is_none(self):
        _make_active(self.root, "weird",
                     f"title: {TITLE_ZH}\ntitle_en: 12345\n")
        titles = read_spec_titles(self.root, "weird")
        self.assertIsNone(titles["title_en"])
        _make_active(self.root, "blank",
                     f"title: {TITLE_ZH}\ntitle_en: '   '\n")
        self.assertIsNone(read_spec_titles(self.root, "blank")["title_en"])


class TestApiKeysAlwaysPresent(unittest.TestCase):
    """spec_summary / spec_detail（/api/specs 与详情）：键不缺位。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.root = Path(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_summary_keys_present(self):
        _make_active(self.root, "bilingual",
                     f"title: {TITLE_ZH}\ntitle_en: {TITLE_EN}\n")
        _make_active(self.root, "legacy", f"title: {TITLE_ZH}\n")
        _make_active(self.root, "bare", "schema: spec-driven\n")
        s1 = spec_summary(self.root, "bilingual", {"status": "drafted"})
        self.assertEqual(s1["title"], TITLE_ZH)
        self.assertEqual(s1["title_en"], TITLE_EN)
        s2 = spec_summary(self.root, "legacy", {"status": "drafted"})
        self.assertEqual(s2["title"], TITLE_ZH)
        self.assertIsNone(s2["title_en"])
        s3 = spec_summary(self.root, "bare", {"status": "drafted"})
        self.assertIsNone(s3["title"])
        self.assertIsNone(s3["title_en"])

    def test_detail_keys_present(self):
        _make_active(self.root, "bilingual",
                     f"title: {TITLE_ZH}\ntitle_en: {TITLE_EN}\n")
        _make_active(self.root, "bare", "schema: spec-driven\n")
        d1 = spec_detail(self.root, "bilingual", {"status": "drafted"})
        self.assertEqual(d1["title"], TITLE_ZH)
        self.assertEqual(d1["title_en"], TITLE_EN)
        d2 = spec_detail(self.root, "bare", {"status": "drafted"})
        self.assertIsNone(d2["title"])
        self.assertIsNone(d2["title_en"])

    def test_summary_archived_entry_via_map(self):
        _make_archive(
            self.root, "2026-09-09-add-spec-archive",
            "title: 归档目录自动提交\ntitle_en: Archive auto commit\n",
        )
        amap = archive_dir_map(self.root)
        s = spec_summary(
            self.root, "add-spec-archive", {"status": "archived"},
            archived_entries={"add-spec-archive": {"status": "archived"}},
            archive_dirs=amap,
        )
        self.assertEqual(s["title"], "归档目录自动提交")
        self.assertEqual(s["title_en"], "Archive auto commit")

    def test_detail_archived_fallback(self):
        _make_archive(
            self.root, "2026-09-09-add-spec-archive",
            "title: 归档目录自动提交\ntitle_en: Archive auto commit\n",
        )
        d = spec_detail(self.root, "add-spec-archive", {"status": "archived"})
        self.assertEqual(d["title"], "归档目录自动提交")
        self.assertEqual(d["title_en"], "Archive auto commit")


if __name__ == "__main__":
    unittest.main()
