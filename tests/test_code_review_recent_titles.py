"""已报标题对照（narrow-review-fix-loop）测试。

覆盖：对照文件生成（近 30 天过滤、任意 status、每文件 20 条上限倒序、
含 alias_titles）、prompt 中 {recent_titles_path} 被填充、生成失败降级
空文件不阻断派发、success 与 error 两条收尾路径均删除文件。

运行：python -m pytest tests/test_code_review_recent_titles.py
"""

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _mk_repo() -> Path:
    td = Path(tempfile.mkdtemp(prefix="rtitles-"))
    (td / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    return td


def _item(file, title, *, last_seen_at, status="open", aliases=None, i=0) -> dict:
    from core.code_review import fingerprint

    return {
        "item_id": f"iid-{file.replace('/', '-')}-{i}",
        "project": "p",
        "review_id": "code-review-0",
        "review_kind": "scheduled",
        "reviewed_at": last_seen_at,
        "spec": "",
        "status": status,
        "spec_name": None,
        "first_seen_at": last_seen_at,
        "last_seen_at": last_seen_at,
        "file": file,
        "line": 1,
        "severity": "major",
        "category": "correctness",
        "title": title,
        "description": "d",
        "suggestion": "s",
        "evidence": "e",
        "fingerprint": fingerprint(file, "correctness", title),
        "alias_titles": aliases or [],
    }


def _write_items(repo: Path, records: list) -> None:
    from core.code_review import items_path

    path = items_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)


class TestBuildRecentTitles(unittest.TestCase):
    """build_recent_titles 纯读侧生成（对照文件生成场景）。"""

    def setUp(self):
        self.repo = _mk_repo()

    def tearDown(self):
        shutil.rmtree(str(self.repo.parent), ignore_errors=True)

    def test_window_filter_and_any_status(self):
        from core.code_review import build_recent_titles

        old = (NOW - timedelta(days=31)).isoformat()
        recent = (NOW - timedelta(days=1)).isoformat()
        _write_items(self.repo, [
            _item("core/a.py", "三十一天前的旧标题。", last_seen_at=old, i=0),
            _item("core/a.py", "昨天的 open 标题。", last_seen_at=recent, i=1),
            _item("core/a.py", "昨天的 resolved 标题。", last_seen_at=recent,
                  status="resolved", i=2),
            _item("core/a.py", "昨天的 ignored 标题。", last_seen_at=recent,
                  status="ignored", i=3),
        ])
        out = build_recent_titles(self.repo, now=NOW)
        titles = out.get("core/a.py") or []
        self.assertEqual(sorted(titles), sorted([
            "昨天的 open 标题。", "昨天的 resolved 标题。", "昨天的 ignored 标题。",
        ]), "近 30 天过滤 + 任意 status")
        self.assertNotIn("三十一天前的旧标题。", titles)

    def test_per_file_limit_desc_order_with_aliases(self):
        from core.code_review import build_recent_titles

        recent = (NOW - timedelta(days=1)).isoformat()
        older = (NOW - timedelta(days=2)).isoformat()
        records = []
        # 22 条近 30 天条目（1 天前起逐分钟更旧）；倒序取前 20 条
        for i in range(22):
            records.append(_item(
                "core/a.py", f"标题 {i}。",
                last_seen_at=(NOW - timedelta(days=1, minutes=i)).isoformat(), i=i))
        # 最旧的一条带别名（两天前，按倒序排 23 位，恰好被截掉）
        records.append(_item(
            "core/a.py", "带别名的第 23 条。", last_seen_at=older, i=22,
            aliases=["别名甲。", "别名乙。"]))
        # 另一条带别名（两小时前，比全部标题条目都新，稳进前 20；别名全量带入）
        records.append(_item(
            "core/a.py", "在截断内带别名的一条。",
            last_seen_at=(NOW - timedelta(hours=2)).isoformat(), i=23,
            aliases=["内层别名。"]))
        _write_items(self.repo, records)
        out = build_recent_titles(self.repo, now=NOW)
        titles = out.get("core/a.py") or []
        # 前 20 = 带别名新条目（1）+ 标题 0..18（19 条）；其余截掉
        self.assertEqual(titles[0], "在截断内带别名的一条。")
        self.assertIn("内层别名。", titles)
        self.assertNotIn("带别名的第 23 条。", titles)
        self.assertNotIn("别名甲。", titles)
        self.assertNotIn("别名乙。", titles)
        # 标题条目取最近 19 条：标题 19/20/21 被截掉
        self.assertIn("标题 0。", titles)
        self.assertIn("标题 18。", titles)
        self.assertNotIn("标题 19。", titles)
        self.assertNotIn("标题 20。", titles)
        self.assertNotIn("标题 21。", titles)
        # 倒序：标题 0（较新）在标题 18 之前
        self.assertLess(titles.index("标题 0。"), titles.index("标题 18。"))

    def test_ledger_read_failure_empty(self):
        from core.code_review import build_recent_titles

        # items.jsonl 损坏：读降级按空对照（fail-open，不抛）
        (self.repo / ".fenix" / "code-review" / "items.jsonl").write_text(
            "broken{{", encoding="utf-8")
        out = build_recent_titles(self.repo, now=NOW)
        self.assertEqual(out, {})


class TestRunDispatchRecentTitles(unittest.TestCase):
    """run_code_review 派发链：对照文件生成、prompt 填充、降级、收尾清理。"""

    def setUp(self):
        self.repo = _mk_repo()
        self.run_id = "code-review-1790250000"

    def tearDown(self):
        shutil.rmtree(str(self.repo.parent), ignore_errors=True)

    def _runner(self, boom_agent=False):
        from core.agent_runner import maintenance_runs as mr

        runner = type("R", (), {})()
        runner.project_root = self.repo
        runner.logger = None
        runner._unique_code_review_run_id = lambda: self.run_id
        runner._build_prompt = lambda *a, **k: "PROMPT"
        runner._get_agent_model_assignment = lambda name: None
        runner._get_admin_model = lambda: "test-model"
        runner._extract_usage_info = lambda x: {}
        runner._accumulate_code_review_tokens = lambda run_id, usage: None
        runner._read_code_review_out = lambda project_root, rid: mr._read_code_review_out(
            runner, project_root, rid)
        if boom_agent:
            def _boom(*a, **k):
                raise RuntimeError("API Error: Request rejected (429) boom")
            runner._run_agent = _boom
        else:
            # _run_agent 返回 result5（failover helper 再拼 provider 两元）
            def _ok(*a, **k):
                return ("done", 1, None, {}, {"rounds": 0, "stalls": 0, "max": None})
            runner._run_agent = _ok
        return runner

    def test_generation_and_prompt_fill_and_cleanup_on_success(self):
        from core.code_review import (
            read_progress, recent_titles_path, upsert_findings,
        )
        from core.agent_runner.prompt_builder import PromptBuilder

        upsert_findings(self.repo, [
            {"file": "core/config.py", "category": "correctness",
             "title": "已入账的旧发现。", "severity": "major",
             "description": "d", "suggestion": "s", "evidence": "e", "line": 1},
        ], "code-review-seed", "scheduled")
        result = self._run_dispatch()
        self.assertTrue(result.success)
        tpath = recent_titles_path(self.repo, self.run_id)
        # run 收尾（success）删除对照文件
        self.assertFalse(tpath.exists(), "success 收尾删除对照文件")
        # 派发 detail 携带 recent_titles_path 键（prompt_builder 填充源）
        detail = self._captured.get("detail") or {}
        self.assertEqual(detail.get("recent_titles_path"), str(tpath))
        # 真实 PromptBuilder 单趟填充：占位符渲染为对照路径、无残留
        pm = type("P", (), {"project_root": self.repo, "config": {}})()
        prompt = PromptBuilder(pm)._build_code_review_prompt(
            self.run_id,
            detail={
                "manifest": ["core/config.py"],
                "review_window": "（全仓）",
                "out_path": str(
                    self.repo / ".fenix" / "code-review" / f"out-{self.run_id}.jsonl"),
                "repo_concurrency": 2,
                "recent_titles_path": str(tpath),
            },
        )
        self.assertIn(str(tpath), prompt)
        self.assertNotIn("{recent_titles_path}", prompt)
        # 进度读侧不因对照文件缺失受影响
        self.assertIsNotNone(read_progress(self.repo))

    def test_error_path_cleanup_and_generation(self):
        from core.code_review import recent_titles_path

        result = self._run_dispatch(boom_agent=True)
        self.assertFalse(result.success)
        # error 收尾同样删除对照文件
        self.assertFalse(
            recent_titles_path(self.repo, self.run_id).exists(),
            "error 收尾删除对照文件",
        )

    def test_generation_failure_degrades_empty_file(self):
        # 台账读失败（损坏）→ build_recent_titles 空 dict → 空对照文件照常
        # 原子写出、派发不阻断
        (self.repo / ".fenix" / "code-review" / "items.jsonl").write_text(
            "broken{{", encoding="utf-8")
        result = self._run_dispatch()
        self.assertTrue(result.success, "生成降级不阻断派发")
        detail = self._captured.get("detail") or {}
        self.assertIn("recent_titles_path", detail)

    # ── 内部工具 ────────────────────────────────────────────────────

    def _run_dispatch(self, boom_agent=False):
        """经真实 run_code_review 派发一轮（manifest 两文件，主产物预置两行
        空 findings 结果——产物硬门按聚合行数判存在性）。"""
        from core.agent_runner import maintenance_runs as mr

        self._captured = {}
        runner = self._runner(boom_agent=boom_agent)

        def _capture(run_id, agent_type, detail=None, **kwargs):
            self._captured["detail"] = detail or {}
            return "PROMPT"

        runner._build_prompt = _capture
        out = self.repo / ".fenix" / "code-review" / f"out-{self.run_id}.jsonl"
        out.write_text(
            "".join(
                json.dumps({"file": f, "findings": []}, ensure_ascii=False) + "\n"
                for f in ("core/config.py", "core/main.py")
            ),
            encoding="utf-8",
        )
        return mr.run_code_review(
            runner, ["core/config.py", "core/main.py"], "scheduled")


if __name__ == "__main__":
    unittest.main()
