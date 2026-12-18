"""二级相似去重（narrow-review-fix-loop）测试。

覆盖：措辞漂移合并（条目数不增、alias_titles 含新措辞、fingerprint/
item_id/status 不变、merged_similar=1）、resolved 命中不重开且
recurrence_count=1、open 命中不计数、行距超窗不合并、低相似不合并、
别名表命中、别名上限 5、候选上限 50、缺 line 不比对、准入丢弃的发现
不参与相似合并。

运行：python -m pytest tests/test_code_review_dedup_similarity.py
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_ORIG_TITLE = "loadItems 的 useCallback 依赖遗漏 intl，切换语言后失败提示仍用旧语言"
_DRIFT_TITLE = "loadProjects 的 useCallback 依赖列表遗漏 intl，失败提示可能用旧语言渲染"


def _mk_repo() -> Path:
    td = Path(tempfile.mkdtemp(prefix="dedup-"))
    (td / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    return td


def _finding(**kw) -> dict:
    base = {
        "file": "core/a.py", "category": "correctness", "title": _DRIFT_TITLE,
        "severity": "major", "description": "d", "suggestion": "s",
        "evidence": "e", "line": 118,
    }
    base.update(kw)
    return base


def _read_items(repo: Path) -> dict:
    from core.code_review import read_items

    return {it["item_id"]: it for it in read_items(repo).values()}


class TestSimilarityDedup(unittest.TestCase):
    def setUp(self):
        self.repo = _mk_repo()

    def tearDown(self):
        shutil.rmtree(str(self.repo.parent), ignore_errors=True)

    def _seed(self, findings, review_id="code-review-1"):
        from core.code_review import upsert_findings

        return upsert_findings(self.repo, findings, review_id, "scheduled")

    def test_drift_merge_no_new_item(self):
        # 措辞漂移合并：条目数不增、alias_titles 含新措辞、fingerprint/
        # item_id/status 不变、merged_similar=1
        from core.code_review import fingerprint, upsert_findings

        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        orig = next(iter(_read_items(self.repo).values()))
        stats = upsert_findings(
            self.repo, [_finding(title=_DRIFT_TITLE, line=118)],
            "code-review-2", "scheduled")
        self.assertEqual(stats["merged_similar"], 1)
        self.assertEqual(stats["inserted"], 0)
        items = _read_items(self.repo)
        self.assertEqual(len(items), 1)
        rec = items[orig["item_id"]]
        self.assertEqual(rec["fingerprint"], orig["fingerprint"])
        self.assertEqual(
            rec["fingerprint"],
            fingerprint("core/a.py", "correctness", _ORIG_TITLE),
            "存量指纹保持原措辞口径，不随合并改写",
        )
        self.assertEqual(rec["status"], "open")
        self.assertEqual(rec["first_seen_at"], orig["first_seen_at"])
        self.assertIn(_DRIFT_TITLE, rec.get("alias_titles") or [])
        self.assertNotEqual(rec["last_seen_at"], orig["last_seen_at"])

    def test_resolved_hit_counts_recurrence_not_reopened(self):
        # resolved 命中不重开且 recurrence_count 由缺省变 1
        from core.code_review import fingerprint

        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        orig = next(iter(_read_items(self.repo).values()))
        # 直接写盘置 resolved（模拟快照核销产物）
        path = self.repo / ".fenix" / "code-review" / "items.jsonl"
        orig["status"] = "resolved"
        orig["resolution"] = "snapshot_closed"
        path.write_text(json.dumps(orig, ensure_ascii=False) + "\n", encoding="utf-8")

        stats = self._seed([_finding(title=_DRIFT_TITLE, line=118)], "code-review-2")
        self.assertEqual(stats["merged_similar"], 1)
        self.assertEqual(stats["inserted"], 0)
        rec = _read_items(self.repo)[orig["item_id"]]
        self.assertEqual(rec["status"], "resolved")
        self.assertEqual(rec.get("recurrence_count"), 1)

    def test_open_hit_no_recurrence_count(self):
        # open 命中不计数（recurrence_count 不出现）
        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        self._seed([_finding(title=_DRIFT_TITLE, line=118)], "code-review-2")
        rec = next(iter(_read_items(self.repo).values()))
        self.assertEqual(rec["status"], "open")
        self.assertIsNone(rec.get("recurrence_count"))

    def test_far_line_distance_not_merged(self):
        # 行距 80 超出 ±30 行窗：高相似（≈0.79）措辞按新条目插入
        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        stats = self._seed([_finding(title=_DRIFT_TITLE, line=200)], "code-review-2")
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["merged_similar"], 0)
        self.assertEqual(len(_read_items(self.repo)), 2)

    def test_low_similarity_not_merged(self):
        # 相似度 ≈0.40（低于 0.55 阈值）：按新条目插入
        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        stats = self._seed([_finding(title="完全无关的另一类标题：构建产物目录未忽略。", line=121)],
                           "code-review-2")
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["merged_similar"], 0)
        self.assertEqual(len(_read_items(self.repo)), 2)

    def test_alias_table_hit(self):
        # 别名表命中：新措辞与候选的 alias_titles（而非当前 title）相似——
        # 条目 title 已被人工改写为完全不同的措辞，比对只能经别名命中
        #（design D5 的链式漂移防线：旧措辞锚留在别名表内）
        import json as _json

        from core.code_review import upsert_findings

        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        iid = next(iter(_read_items(self.repo)))
        path = self.repo / ".fenix" / "code-review" / "items.jsonl"
        rec = dict(_read_items(self.repo)[iid])
        rec["title"] = "完全重写过的另一版标题，与最初措辞毫无相似。"
        rec["alias_titles"] = [_ORIG_TITLE]
        path.write_text(_json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        stats = self._seed([_finding(title=_DRIFT_TITLE, line=121)], "code-review-3")
        self.assertEqual(stats["merged_similar"], 1)
        self.assertEqual(stats["inserted"], 0)
        items = _read_items(self.repo)
        self.assertEqual(len(items), 1)
        rec2 = items[iid]
        # 当前 title 不被相似合并改写，新措辞进别名表
        self.assertEqual(rec2["title"], "完全重写过的另一版标题，与最初措辞毫无相似。")
        self.assertIn(_DRIFT_TITLE, rec2.get("alias_titles") or [])

    def test_alias_limit_five(self):
        # 别名上限 5：超出丢最早
        from core.code_review import upsert_findings

        base_title = "初始措辞甲：回调依赖遗漏导致旧值渲染。"
        self._seed([_finding(title=base_title, line=120)])
        iid = next(iter(_read_items(self.repo)))
        for i in range(7):
            upsert_findings(
                self.repo,
                [_finding(title=f"初始措辞甲：回调依赖遗漏导致旧值渲染的变体{i}。",
                          line=120)],
                f"code-review-drift-{i}", "scheduled")
        rec = _read_items(self.repo)[iid]
        aliases = rec.get("alias_titles") or []
        self.assertEqual(len(aliases), 5)
        # 最早两条被丢弃，最新五条在表内
        self.assertNotIn("初始措辞甲：回调依赖遗漏导致旧值渲染的变体0。", aliases)
        self.assertNotIn("初始措辞甲：回调依赖遗漏导致旧值渲染的变体1。", aliases)
        self.assertIn("初始措辞甲：回调依赖遗漏导致旧值渲染的变体6。", aliases)
        self.assertEqual(len(_read_items(self.repo)), 1, "漂移全程不新增条目")

    def test_candidate_cap_fifty(self):
        # 候选上限 50：每条发现最多比对 50 个最近邻候选（按行距升序）。
        # 60 个互不相似（两两 ratio < 0.5）的 hex 标题条目，行 1000..1059；
        # 探针落行 1030 时行窗内 60 个候选全在，但只有行距最近的 50 个参与
        # 比对——行距 30 的 0 号候选（其余 59 个均更近）被截断不比对。
        import hashlib

        from core.code_review import upsert_findings

        hexes = [hashlib.sha1(str(i).encode()).hexdigest()[:32] for i in range(60)]
        seed = [
            _finding(title=f"处理错误 {h}", line=1000 + i, file="core/b.py",
                     category="correctness")
            for i, h in enumerate(hexes)
        ]
        upsert_findings(self.repo, seed, "code-review-seed", "scheduled")
        self.assertEqual(len(_read_items(self.repo)), 60, "互不相似的候选全量插入")

        def _probe(i):
            h = hexes[i][:-1] + ("z" if hexes[i][-1] != "z" else "y")
            return upsert_findings(
                self.repo,
                [_finding(title=f"处理错误 {h}", line=1030, file="core/b.py",
                          category="correctness")],
                f"code-review-probe-{i}", "scheduled")

        # 30 号候选行距 0（排序首位）：照常相似合并
        stats_near = _probe(30)
        self.assertEqual(stats_near["merged_similar"], 1)
        self.assertEqual(stats_near["inserted"], 0)
        # 0 号候选行距 30（59 个候选都比它近，排第 60 位）：超出 50 上限不比对
        stats_far = _probe(0)
        self.assertEqual(stats_far["merged_similar"], 0, "远端候选被候选上限截断")
        self.assertEqual(stats_far["inserted"], 1)

    def test_missing_line_candidates_skipped(self):
        # 缺 line（0/None）的既有条目不参与相似比对
        from core.code_review import upsert_findings

        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        iid = next(iter(_read_items(self.repo)))
        # 直接改写盘上条目 line=0
        path = self.repo / ".fenix" / "code-review" / "items.jsonl"
        rec = dict(next(iter(_read_items(self.repo).values())))
        rec["line"] = 0
        path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        stats = upsert_findings(
            self.repo, [_finding(title=_DRIFT_TITLE, line=118)],
            "code-review-2", "scheduled")
        self.assertEqual(stats["merged_similar"], 0)
        self.assertEqual(stats["inserted"], 1)
        items = _read_items(self.repo)
        self.assertEqual(len(items), 2)
        self.assertIn(iid, items)
        self.assertNotIn(_DRIFT_TITLE, items[iid].get("alias_titles") or [])

    def test_admission_dropped_not_in_similarity(self):
        # 准入丢弃的发现不参与相似合并（两级去重之前先过准入门）
        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        iid = next(iter(_read_items(self.repo)))
        stats = self._seed(
            [_finding(title=_DRIFT_TITLE, line=118,
                      severity="info", category="consistency")],
            "code-review-2")
        self.assertEqual(stats["skipped_admission"], 1)
        self.assertEqual(stats["merged_similar"], 0)
        self.assertEqual(stats["inserted"], 0)
        items = _read_items(self.repo)
        self.assertEqual(len(items), 1)
        self.assertNotIn(_DRIFT_TITLE, items[iid].get("alias_titles") or [])

    def test_in_spec_hit_no_recurrence(self):
        # in_spec 命中不重开不计数（复发的计数只对 resolved/ignored）
        self._seed([_finding(title=_ORIG_TITLE, line=120)])
        iid = next(iter(_read_items(self.repo)))
        path = self.repo / ".fenix" / "code-review" / "items.jsonl"
        rec = dict(_read_items(self.repo)[iid])
        rec["status"] = "in_spec"
        rec["spec_name"] = "fix-cr-some"
        path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        stats = self._seed([_finding(title=_DRIFT_TITLE, line=118)], "code-review-2")
        self.assertEqual(stats["merged_similar"], 1)
        rec2 = _read_items(self.repo)[iid]
        self.assertEqual(rec2["status"], "in_spec")
        self.assertIsNone(rec2.get("recurrence_count"))
        self.assertEqual(rec2.get("spec_name"), "fix-cr-some")


if __name__ == "__main__":
    unittest.main()
