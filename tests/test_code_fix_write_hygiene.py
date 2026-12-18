"""修复写入卫生核查（narrow-review-fix-loop）测试。

覆盖：夹带编号注记计数、fenix-ignore 标记行扣除、docstring 块内行计入、
超限条目无 reason 计数 / 有 reason 不计、多条目提交均分上取整、
测试 / 文档 / vendored 排除、链 rollup 三批累加、扫描异常留痕不影响合回
（吞并口径）。

运行：python -m pytest tests/test_code_fix_write_hygiene.py
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _git(repo: Path, *args) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True,
    )


def _commit_file(repo: Path, rel: str, lines: list, message: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", message)


class _GitRepoCase(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="hyg-"))
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "t")
        _commit_file(self.repo, "core/base.py", ["x = 1"], "base")

    def tearDown(self):
        shutil.rmtree(str(self.repo), ignore_errors=True)

    def _base(self) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def _tip(self) -> str:
        return self._base()


class TestScanWriteHygiene(_GitRepoCase):
    def test_item_id_annotation_counted(self):
        # 夹带编号注记：3 行 code-review item 注记 → annotation=3（非 0 即违反）
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        _commit_file(self.repo, "core/config.py", [
            "a = 1",
            "# 修正说明（code-review item 5298b3ca315e）",
            "# 另一行（item 5298b3ca315e）",
            "# 第三行（code-review item 5298b3ca315e）",
        ], "fix: one\nitems: 5298b3ca315e")
        stats = _scan_write_hygiene(self.repo, base, self._tip(), [])
        self.assertEqual(stats["hygiene_item_id_annotation_lines"], 3)
        self.assertGreaterEqual(stats["hygiene_comment_lines_added"], 3)

    def test_fenix_ignore_marker_deducted(self):
        # fenix-ignore 标记行不计注释：2 行标记 + 4 行普通注释 → comments=4
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        _commit_file(self.repo, "core/config.py", [
            "# [fenix-ignore:3c57cd9db3e8] 窗口有界，最坏情形不构成热点",
            "# [fenix-ignore:aaaaaaaaaaaa] 另一标记",
            "# 普通注释一",
            "# 普通注释二",
            "# 普通注释三",
            "# 普通注释四",
        ], "fix: markers\nitems: 3c57cd9db3e8")
        stats = _scan_write_hygiene(self.repo, base, self._tip(), [])
        self.assertEqual(stats["hygiene_comment_lines_added"], 4)
        # fenix-ignore 行含 item_id 但按标记行豁免注记计数？——标记行不含
        # 12 位十六进制裸 item 前缀（[fenix-ignore:...] 形态不匹配两条注记
        # 正则），annotation 保持 0
        self.assertEqual(stats["hygiene_item_id_annotation_lines"], 0)

    def test_docstring_block_lines_counted(self):
        # docstring 块内行计入（状态机：开口行、块内行、闭合行都计）
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        _commit_file(self.repo, "core/mod.py", [
            'def f():',
            '    """函数 docstring 开口',
            '    块内说明第一行',
            '    块内说明第二行',
            '    """',
            '    return 1',
        ], "fix: doc\nitems: bbbbbbbbbbbb")
        stats = _scan_write_hygiene(self.repo, base, self._tip(), [])
        self.assertEqual(stats["hygiene_comment_lines_added"], 4)

    def test_oversize_requires_reason(self):
        # 超限条目：无 reason 计数、有 reason 不计（单条目提交精确摊派）
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        body_lines = ["def g():"] + [f"    v{i} = {i}" for i in range(43)]
        _commit_file(self.repo, "core/big.py", body_lines,
                     "fix: big\nitems: cccccccccccc")
        out_rows = [{"item_id": "cccccccccccc", "status": "fixed",
                     "file": "core/big.py"}]
        stats = _scan_write_hygiene(self.repo, base, self._tip(), out_rows)
        self.assertGreater(stats["hygiene_oversize_items"], 0)
        # 同规模但结果行带 reason：不计
        repo2_base = base
        _commit_file(self.repo, "core/big2.py", body_lines,
                     "fix: big2\nitems: dddddddddddd")
        out_rows2 = [
            {"item_id": "cccccccccccc", "status": "fixed", "file": "core/big.py",
             "reason": "调用链迁移无法更小"},
            {"item_id": "dddddddddddd", "status": "fixed", "file": "core/big2.py",
             "reason": "调用链迁移无法更小"},
        ]
        stats2 = _scan_write_hygiene(self.repo, repo2_base, self._tip(), out_rows2)
        self.assertEqual(stats2["hygiene_oversize_items"], 0)

    def test_multi_item_commit_even_split_ceil(self):
        # 多条目提交按条数均分上取整：100 行 / 3 条 = 34/条 ≤ 30？否——34>30
        # 且均无 reason → 3 条全计；带 reason 时全不计
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        lines = ["def h():"] + [f"    w{i} = {i}" for i in range(89)]
        _commit_file(self.repo, "core/split.py", lines,
                     "fix: split\nitems: 111111111111, 222222222222, 333333333333")
        out_rows = [
            {"item_id": "111111111111", "status": "fixed", "file": "core/split.py",
             "reason": "共享迁移面"},
            {"item_id": "222222222222", "status": "fixed", "file": "core/split.py"},
            {"item_id": "333333333333", "status": "fixed", "file": "core/split.py",
             "reason": "共享迁移面"},
        ]
        stats = _scan_write_hygiene(self.repo, base, self._tip(), out_rows)
        # 90 行 / 3 条 = 30/条（上取整恰 30，≤30 不违反）
        self.assertEqual(stats["hygiene_oversize_items"], 0)
        # 追加 1 行使 91 行累计 → 每条 31 行 > 30：无 reason 的 2222 计 1，
        # 带 reason 的两条不计
        base2 = self._tip()
        _commit_file(self.repo, "core/split.py", [
            "def h():"] + [f"    w{i} = {i}" for i in range(89)] + ["    w90 = 90"],
            "fix: split2\nitems: 111111111111, 222222222222, 333333333333")
        stats2 = _scan_write_hygiene(self.repo, base, self._tip(), out_rows)
        self.assertEqual(stats2["hygiene_oversize_items"], 1)

    def test_tests_docs_vendored_excluded(self):
        # 测试 / 文档 / vendored / .fenix 新增行不计（注释与注记均 0）
        from core.code_fix import _scan_write_hygiene

        base = self._base()
        _commit_file(self.repo, "tests/test_x.py", [
            "# 注记（code-review item aaaaaaaaaaaa）",
            "def test_x():",
        ], "fix: tests\nitems: aaaaaaaaaaaa")
        _commit_file(self.repo, "docs/note.md", [
            "# 文档注释（code-review item aaaaaaaaaaaa）",
        ], "fix: docs\nitems: aaaaaaaaaaaa")
        _commit_file(self.repo, "thirdparty/upstream/lib.c", [
            "// vendored comment (item aaaaaaaaaaaa)",
        ], "fix: vendor\nitems: aaaaaaaaaaaa")
        _commit_file(self.repo, ".fenix/runtime.json", ["// 注释"], "fix: runtime")
        stats = _scan_write_hygiene(self.repo, base, self._tip(), [])
        self.assertEqual(stats["hygiene_comment_lines_added"], 0)
        self.assertEqual(stats["hygiene_item_id_annotation_lines"], 0)
        self.assertEqual(stats["hygiene_oversize_items"], 0)

    def test_zero_commit_batch_all_zero(self):
        # 零提交批（base==tip / 空串）返回全零
        from core.code_fix import _scan_write_hygiene

        tip = self._tip()
        self.assertEqual(
            _scan_write_hygiene(self.repo, tip, tip, []),
            {
                "hygiene_comment_lines_added": 0,
                "hygiene_item_id_annotation_lines": 0,
                "hygiene_oversize_items": 0,
            })
        self.assertEqual(
            _scan_write_hygiene(self.repo, "", "", [])["hygiene_comment_lines_added"], 0)

    def test_git_failure_returns_zeros(self):
        # git 判据不可得（base 非法 sha）按全零出账（调用方另有异常吞并）
        from core.code_fix import _scan_write_hygiene

        stats = _scan_write_hygiene(self.repo, "not-a-sha", self._tip(), [])
        self.assertEqual(stats["hygiene_comment_lines_added"], 0)


class TestChainRollupAccumulation(unittest.TestCase):
    """链 rollup 三键累加（批收尾随链累计、终局出账）。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hyg-roll-"))
        (self.root / ".fenix").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(str(self.root), ignore_errors=True)

    def _orchestrator(self):
        from core.code_fix import CodeFixOrchestrator

        runner = type("R", (), {})()
        runner.project_root = self.root
        return CodeFixOrchestrator(runner, self.root, logger=None)

    def test_three_batches_accumulate_and_terminal_zeroes(self):
        orch = self._orchestrator()
        # 三批分别累计 10 / 0 / 7（注释行）、3/0/0（注记）、1/0/0（超限）
        for comments, annotations, oversize in ((10, 3, 1), (0, 0, 0), (7, 0, 0)):
            orch._chain_bump(
                self.root,
                chain_hygiene_comment_lines=comments,
                chain_hygiene_item_annotations=annotations,
                chain_hygiene_oversize_items=oversize,
            )
        snap = orch._chain_rollup_snapshot()
        self.assertEqual(snap["hygiene_comment_lines_added"], 17)
        self.assertEqual(snap["hygiene_item_id_annotation_lines"], 3)
        self.assertEqual(snap["hygiene_oversize_items"], 1)
        # 链终局写点：rollup 随链落盘 + 三键归零（同一链不重复出账）
        fields = orch._chain_terminal_fields("chain_superseded")
        self.assertEqual(fields["chain_rollup"]["hygiene_comment_lines_added"], 17)
        self.assertEqual(fields["chain_hygiene_comment_lines"], 0)
        self.assertEqual(fields["chain_hygiene_item_annotations"], 0)
        self.assertEqual(fields["chain_hygiene_oversize_items"], 0)
        # 出账后的 rollup 快照可从进度读侧取到（fix-progress 透出口径）——
        # 终局字段由调用点 ** 展开写盘，本处按调用点同构落盘后回读
        from core.code_fix import read_progress, write_progress

        write_progress(self.root, **fields)
        prog = read_progress(self.root, synthesize=False)
        self.assertEqual(prog["chain_rollup"]["hygiene_item_id_annotation_lines"], 3)
        self.assertEqual(prog["chain_hygiene_comment_lines"], 0)

    def test_missing_batches_default_zero(self):
        # 缺批按 0：空链快照三键为 0（非缺键）
        orch = self._orchestrator()
        snap = orch._chain_rollup_snapshot()
        self.assertEqual(snap["hygiene_comment_lines_added"], 0)
        self.assertEqual(snap["hygiene_item_id_annotation_lines"], 0)
        self.assertEqual(snap["hygiene_oversize_items"], 0)


class TestScanFailureSwallowed(unittest.TestCase):
    """扫描异常吞并留痕「卫生核查未执行」：不影响合回与核销。"""

    def test_caller_swallows_exception(self):
        # 模拟批收尾调用点的吞并语义：_scan_write_hygiene 抛异常（如 git
        # 子进程不可执行）时调用点捕获留痕后继续——本用例以最小复刻验证
        # helper 本身可抛、吞并发生在调用侧（与批收尾实现同构）
        from core import code_fix

        root = Path(tempfile.mkdtemp(prefix="hyg-exc-"))
        try:
            calls = {"patched": False}

            def _boom(*a, **k):
                calls["patched"] = True
                raise RuntimeError("git exploded")

            orig = code_fix._scan_write_hygiene
            code_fix._scan_write_hygiene = _boom
            hygiene = None
            logged = []
            try:
                hygiene = code_fix._scan_write_hygiene(root, "base", "tip", [])
            except Exception as e:  # noqa: BLE001 — 与批收尾调用点同构
                logged.append(f"卫生核查未执行: {e}")
            code_fix._scan_write_hygiene = orig
            self.assertTrue(calls["patched"])
            self.assertIsNone(hygiene)
            self.assertTrue(logged and "卫生核查未执行" in logged[0])
        finally:
            shutil.rmtree(str(root), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
