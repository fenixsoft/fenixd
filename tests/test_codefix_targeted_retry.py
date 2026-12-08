"""定向重试轮单测（add-codefix-targeted-retry 4.1-4.5）。

覆盖：
- 4.1 首轮全量回归 passed → 零定向轮（现状路径零变化）
- 4.2 首轮失败 k 例 → 定向轮子集回归只执行 k 例、passed → 合回核销
- 4.3 修测试路径：``fix_scope=test`` 标注落产物行（编排透传不丢弃）
- 4.4 耗尽 3 轮 → 现场即弃（档案含 branch/tip_sha/最后一轮明细引用、
  worktree 清理、链继续）
- 4.5 非 pytest 命令或映射失败 → 回退全量重试（fail-closed）

另覆盖配套纯函数：junit → nodeid 映射（1.1/1.2，classname 主导、file 属性
仅存在时校验、歧义 fail-closed）与门面子集命令替换（2.1，取代既有收集
位置参数、MUST NOT 尾部追加）。
"""

import json
import subprocess
import tempfile
import types
import unittest
from pathlib import Path


def _mkdtemp(prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix)


def _make_project_root() -> Path:
    td = Path(_mkdtemp("cfix-tr-"))
    (td / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    return td


def _make_git_repo() -> Path:
    """构造带一个初始提交的临时 git 仓（模拟 worktree，与 test_code_fix 同型）。"""
    repo = Path(_mkdtemp("cfix-tr-wt-"))
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("init", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"],
        cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def _write_items(project_root, records):
    path = Path(project_root) / ".fenix" / "code-review" / "items.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(
        json.dumps(records[k], ensure_ascii=False) + "\n" for k in sorted(records)
    )
    path.write_text(content, encoding="utf-8")


def _item(item_id, status="open", first_seen_at=None, **extra):
    rec = {"item_id": item_id, "status": status, "file": f"{item_id}/{item_id}.py",
           "line": 1, "severity": "major", "category": "correctness",
           "title": f"title {item_id}", "description": f"desc {item_id}",
           "suggestion": f"sug {item_id}", "fingerprint": f"fp-{item_id}"}
    if first_seen_at is not None:
        rec["first_seen_at"] = first_seen_at
    rec.update(extra)
    return rec


def _write_verify_yaml(proot: Path):
    body = (
        "prepare:\n  - run: 'true'\n"
        "serve:\n  kind: static\n  root: site\n"
        "ready:\n  url: /\n  expect: 200\n"
        "regression:\n"
        "  cmd: \"python3 -m pytest tests/ -q --junit-xml=.fenix/regression/junit.xml\"\n"
        "  output: \".fenix/regression/junit.xml\"\n"
    )
    (proot / ".fenix" / "verify.yaml").write_text(body, encoding="utf-8")


_CFG_ON = {"admin": {"code_review_fix": {"enabled": True, "batch_size": 20}}}


class _FakeLogger:
    def info(self, component, msg, *a, **k):
        pass

    def warning(self, component, msg, *a, **k):
        pass

    def error(self, component, msg, *a, **k):
        pass


class _FakeWM:
    """fake worktree_manager：create 建真 git 仓并预置 tests/test_x.py 夹具。"""

    def __init__(self):
        self.create_calls = []
        self.merge_calls = []
        self.cleanup_calls = []

    def create(self, spec_name, agent_type="implementer"):
        self.create_calls.append((spec_name, agent_type))
        repo = _make_git_repo()
        # 模拟被修项目的测试模块（nodeid 映射的存在性判定需要）
        tests = repo / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_x.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
        (repo / ".fenix" / "regression").mkdir(parents=True, exist_ok=True)
        return repo

    def merge_back(self, wt_path):
        self.merge_calls.append(str(wt_path))
        return types.SimpleNamespace(success=True, error="")

    def cleanup(self, wt_path, success=True):
        self.cleanup_calls.append((str(wt_path), success))


class _FakeRunner:
    """fake AgentRunner：回归状态/失败明细按调用序供给，记录子集传参。"""

    def __init__(self, project_root, regression_statuses=None, failure_sets=None,
                 out_statuses=None):
        self.project_root = Path(project_root)
        self.logger = _FakeLogger()
        self._running_agents = {}
        self.worktree_manager = _FakeWM()
        self.config = {}
        self.fix_calls = []           # (worktree, n_items, failure_summary, run_id)
        self.regression_calls = []    # (project_root, lock_root)
        self.subset_calls = []        # 每次 run_regression 的 subset_nodeids（或 None）
        self.regression_statuses = regression_statuses or ["passed"]
        self.failure_sets = failure_sets or []
        self.out_statuses = out_statuses or []
        self._reg_no = 0
        self._run_no = 0

    def _get_config(self, key, default=None):
        return self.config.get(key, default)

    def run_code_fix(self, worktree_root, items, run_id=None, failure_summary=""):
        self._run_no += 1
        rid = run_id or f"code-fix-fake-{self._run_no}"
        self.fix_calls.append((str(worktree_root), len(items), failure_summary, rid))
        statuses = self.out_statuses[self._run_no - 1] \
            if self._run_no - 1 < len(self.out_statuses) else (
                self.out_statuses[-1] if self.out_statuses else ["fixed"])
        rows = []
        for idx, it in enumerate(items):
            row = {"item_id": it["item_id"],
                   "status": statuses[idx % len(statuses)] if statuses else "fixed",
                   "file": it.get("file", "")}
            extra = (self.out_statuses_extra or {}).get(idx) \
                if getattr(self, "out_statuses_extra", None) else None
            if extra:
                row.update(extra)
            rows.append(row)
        out = Path(worktree_root) / ".fenix" / "code-review" / f"fix-out-{rid}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        if any(r["status"] == "fixed" for r in rows):
            (Path(worktree_root) / f"touched-{rid}.txt").write_text(
                "fix", encoding="utf-8")
            subprocess.run(
                ["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"],
                cwd=worktree_root, check=True, capture_output=True)
            subprocess.run(
                ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                 "-m", f"fix-{rid}"], cwd=worktree_root, check=True, capture_output=True)
        return types.SimpleNamespace(
            run_id=rid, success=True,
            fixed=sum(1 for r in rows if r["status"] == "fixed"),
            skipped=sum(1 for r in rows if r["status"] == "skipped"),
            error="", output="done")

    def run_regression(self, spec, reason="manual", project_root=None, lock_root=None,
                       subset_nodeids=None):
        self._reg_no += 1
        self.regression_calls.append((str(project_root), str(lock_root)))
        self.subset_calls.append(list(subset_nodeids) if subset_nodeids else None)
        status = self.regression_statuses[min(
            self._reg_no - 1, len(self.regression_statuses) - 1)]
        failures = self.failure_sets[min(
            self._reg_no - 1, len(self.failure_sets) - 1)] if self.failure_sets else []
        return types.SimpleNamespace(
            run_id=f"regression-fake-{self._reg_no}",
            status=status, snapshot={"failures": failures}, error="")


def _failure(classname, name, message="boom", **extra):
    f = {"classname": classname, "name": name, "file": "",
         "line": 0, "time": 0.0, "kind": "failure", "message": message}
    f.update(extra)
    return f


class TestMapJunitFailuresToNodeids(unittest.TestCase):
    """junit 失败用例 → nodeid 映射（1.1/1.2，D1：classname 主导、fail-closed）。"""

    def test_module_level_function(self):
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        items, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x", "test_a")], exec_root=root)
        self.assertTrue(ok)
        self.assertEqual(items, [{"nodeid": "tests/test_x.py::test_a", "summary": "boom"}])

    def test_class_chain_appended(self):
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        items, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x.TestFoo", "test_bar")], exec_root=root)
        self.assertTrue(ok)
        self.assertEqual(items[0]["nodeid"], "tests/test_x.py::TestFoo::test_bar")

    def test_missing_file_attr_is_expected_not_failure(self):
        """pytest junitxml 不产 file 属性属预期形态，MUST NOT 因此判映射失败。"""
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        f = _failure("tests.test_x", "test_a")
        f.pop("file")
        items, ok = cf._map_junit_failures_to_nodeids([f], exec_root=root)
        self.assertTrue(ok)
        self.assertEqual(items[0]["nodeid"], "tests/test_x.py::test_a")

    def test_file_attr_mismatch_fails(self):
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        _, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x", "test_a", file="tests/other.py")], exec_root=root)
        self.assertFalse(ok, "file 属性存在且与重构不一致 → 映射失败")

    def test_module_file_missing_fails_closed(self):
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))  # 无 tests/test_x.py
        _, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x", "test_a")], exec_root=root)
        self.assertFalse(ok)

    def test_ambiguous_boundaries_fail_closed(self):
        """tests/test_x.py 与 tests/test_x/TestFoo.py 并存 → 歧义判失败。"""
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests" / "test_x").mkdir(parents=True)
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        (root / "tests" / "test_x" / "TestFoo.py").write_text("x=1", encoding="utf-8")
        _, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x.TestFoo", "test_bar")], exec_root=root)
        self.assertFalse(ok)

    def test_missing_classname_fails(self):
        import core.code_fix as cf

        _, ok = cf._map_junit_failures_to_nodeids([_failure("", "test_a")])
        self.assertFalse(ok)

    def test_non_python_form_fails_with_exec_root(self):
        """Java 形态 classname 在执行根模式下无对应模块文件 → fail-closed。

        （生产路径编排侧恒传 worktree 为 exec_root；无 exec_root 的启发式
        模式对大小写混合段无法判定，由文件存在性兜底。）
        """
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        _, ok = cf._map_junit_failures_to_nodeids(
            [_failure("com.example.SomeSuite", "testA")], exec_root=root)
        self.assertFalse(ok)

    def test_any_failure_unmapped_fails_whole_set(self):
        """子集 MUST 覆盖全部失败用例：任一失败 → 整体判失败（fail-closed）。"""
        import core.code_fix as cf

        root = Path(_mkdtemp("cfix-map-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        _, ok = cf._map_junit_failures_to_nodeids(
            [_failure("tests.test_x", "test_a"), _failure("tests.missing", "test_b")],
            exec_root=root)
        self.assertFalse(ok)


class TestMapSnapshotIssuesToNodeids(unittest.TestCase):
    """快照异常用例 → 定向子集封装（add-regression-issues-rerun 1.3）。

    failures + long_tests 并集、剥离 file 键、去重、整体 fail-closed。
    """

    def _root_with_tests(self):
        root = Path(_mkdtemp("cfix-snap-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        return root

    def test_union_dedup_stable_order(self):
        """failures 与 long_tests 同例 → 按 nodeid 去重且保持稳定顺序。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        snapshot = {
            "failures": [
                {"name": "test_a", "classname": "tests.test_x", "file": "tests.test_x",
                 "line": 1, "time": 0.1, "kind": "failure", "message": "boom"},
            ],
            "long_tests": [
                # 与 failures 同一用例（同 nodeid）→ 去重为一条
                {"name": "test_a", "classname": "tests.test_x", "file": "tests.test_x",
                 "line": 1, "time": 12.0},
                {"name": "test_slow", "classname": "tests.test_x", "file": "tests.test_x",
                 "line": 9, "time": 30.0},
            ],
        }
        nodeids, ok = cf.map_snapshot_issues_to_nodeids(snapshot, exec_root=root)
        self.assertTrue(ok)
        self.assertEqual(nodeids, [
            "tests/test_x.py::test_a",
            "tests/test_x.py::test_slow",
        ])

    def test_dot_classname_file_fallback_maps_ok(self):
        """file=点分 classname 兜底形态（真实快照）可映射成功——剥离 file 生效：
        带入会被 _map_junit_failures_to_nodeids 的 file 一致性校验恒判失败。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        snapshot = {
            "failures": [
                {"name": "test_a", "classname": "tests.test_x",
                 "file": "tests.test_x", "line": 1, "time": 0.1,
                 "kind": "failure", "message": "boom"},
            ],
            "long_tests": [],
        }
        nodeids, ok = cf.map_snapshot_issues_to_nodeids(snapshot, exec_root=root)
        self.assertTrue(ok, "file 键已被封装剥离，MUST NOT 触发一致性校验失败")
        self.assertEqual(nodeids, ["tests/test_x.py::test_a"])

    def test_missing_classname_fails_whole_set(self):
        """long_tests 缺 classname（存量旧快照）→ 整体 ok=False（fail-closed）。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        snapshot = {
            "failures": [
                {"name": "test_a", "classname": "tests.test_x", "line": 1,
                 "time": 0.1, "kind": "failure"},
            ],
            "long_tests": [
                {"name": "test_slow", "file": "tests/test_x.py", "line": 9,
                 "time": 30.0},  # 无 classname
            ],
        }
        nodeids, ok = cf.map_snapshot_issues_to_nodeids(snapshot, exec_root=root)
        self.assertFalse(ok)
        self.assertEqual(nodeids, [])

    def test_non_dict_entry_fails_whole_set(self):
        """非 dict 条目 → 整体 ok=False。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        snapshot = {
            "failures": ["tests/test_x.py::test_a"],
            "long_tests": [],
        }
        nodeids, ok = cf.map_snapshot_issues_to_nodeids(snapshot, exec_root=root)
        self.assertFalse(ok)
        self.assertEqual(nodeids, [])

    def test_non_dict_snapshot_and_bad_list_shapes_fail_closed(self):
        """snapshot 非 dict / 快照键非列表 → fail-closed（不抛异常）。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        nodeids, ok = cf.map_snapshot_issues_to_nodeids("not-a-dict", exec_root=root)
        self.assertFalse(ok)
        self.assertEqual(nodeids, [])
        nodeids, ok = cf.map_snapshot_issues_to_nodeids(
            {"failures": "oops", "long_tests": []}, exec_root=root)
        self.assertFalse(ok)
        self.assertEqual(nodeids, [])

    def test_empty_issues_map_to_empty_ok(self):
        """failures/long_tests 均空 → ([], True)（结果空由调用方按回退全量处置）。"""
        import core.code_fix as cf

        nodeids, ok = cf.map_snapshot_issues_to_nodeids(
            {"failures": [], "long_tests": []})
        self.assertTrue(ok)
        self.assertEqual(nodeids, [])


class TestSnapshotFailuresForMapping(unittest.TestCase):
    """映射输入归一（喂侧剥离 file 键）与 code-fix 内部路径钉子。

    快照 ``file`` 是 ``parse_junit_xml`` 的点分 classname 兜底，原样喂
    ``_map_junit_failures_to_nodeids`` 会被 file 一致性校验恒判失败
    （fix-codefix-mapping-dotted-file-poison：定向重试恒回全量、真实失败
    被伪装成 anomaly 的根因）。
    """

    def _root_with_tests(self):
        root = Path(_mkdtemp("cfix-mapnorm-"))
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text("x=1", encoding="utf-8")
        return root

    def test_ingest_failure_round_dotted_file_maps_ok(self):
        """2.1：点分 file 兜底形态经 _ingest_failure_round 映射成功——
        mapped=True、落盘明细 fallback_full=False 且 items 非空、nodeid
        为 tests/test_x.py::TestFoo::test_bar（子集语义恢复）。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        reg = types.SimpleNamespace(
            run_id="regression-dotted-1", status="failed",
            snapshot={"failures": [
                {"name": "test_bar", "classname": "tests.test_x.TestFoo",
                 "file": "tests.test_x", "line": 1, "time": 0.1,
                 "kind": "failure", "message": "boom"},
            ]})
        items, mapped, detail_rel, cumulative = cf._ingest_failure_round(
            root, reg, [], exec_root=root)
        self.assertTrue(mapped, "file 键已剥离，MUST NOT 触发一致性校验失败")
        self.assertEqual(
            [i["nodeid"] for i in items],
            ["tests/test_x.py::TestFoo::test_bar"])
        self.assertTrue(detail_rel)
        payload = json.loads((root / detail_rel).read_text(encoding="utf-8"))
        self.assertFalse(payload["fallback_full"])
        self.assertTrue(payload["items"])
        self.assertEqual(payload["items"], items)
        self.assertEqual(cumulative, items, "明细进轮间累计集（定向轮可注入）")

    def test_normalize_does_not_mutate_input_snapshot(self):
        """2.2：归一入口不改原快照——新列表 + 逐条浅拷贝，传入列表及条目
        file 键处理后原样保留（快照同源供展示/落盘）。"""
        import core.code_fix as cf

        failures = [
            {"name": "test_bar", "classname": "tests.test_x.TestFoo",
             "file": "tests.test_x", "line": 1, "time": 0.1,
             "kind": "failure", "message": "boom"},
            "not-a-dict",
        ]
        snapshot = {"failures": failures}
        before = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)

        entries = cf._snapshot_failures_for_mapping(failures)

        # 新列表 + dict 条目为浅拷贝（非原条目对象）
        self.assertIsNot(entries, failures)
        self.assertIsNot(entries[0], failures[0])
        self.assertEqual(
            entries[0],
            {k: v for k, v in failures[0].items() if k != "file"},
            "归一结果剥离 file 键")
        # 非 dict 条目原样透传
        self.assertEqual(entries[1], "not-a-dict")
        # 传入列表及条目逐字原样（file 键仍在场）
        self.assertEqual(
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True), before)
        self.assertIn("file", failures[0])

    def test_real_failure_with_dotted_file_not_anomaly(self):
        """2.4：真实测试失败（status=failed + 点分 file 可映射明细）经
        _is_regression_anomaly 判 False——不进熔断计数；对照非 dict 条目 /
        缺 classname 形态仍判 True（fail-closed 口径不变）。"""
        import core.code_fix as cf

        root = self._root_with_tests()
        reg = types.SimpleNamespace(run_id="r", status="failed", snapshot={})
        dotted = {"name": "test_bar", "classname": "tests.test_x.TestFoo",
                  "file": "tests.test_x", "message": "boom"}
        items, mapped = cf._map_junit_failures_to_nodeids(
            cf._snapshot_failures_for_mapping([dotted]), exec_root=root)
        self.assertTrue(mapped)
        self.assertFalse(cf._is_regression_anomaly(reg, items),
                         "真实测试失败 MUST NOT 进熔断计数")
        for bad in (["not-a-dict"], [{"name": "test_bar"}]):
            bad_items, bad_ok = cf._map_junit_failures_to_nodeids(
                cf._snapshot_failures_for_mapping(bad), exec_root=root)
            self.assertFalse(bad_ok, f"{bad!r} 形态映射 fail-closed")
            self.assertTrue(
                cf._is_regression_anomaly(reg, bad_items),
                f"{bad!r} 形态无可用明细仍计 anomaly（口径不变）")


class TestApplyPytestSubset(unittest.TestCase):
    """门面子集命令替换（2.1，D2）：取代既有收集位置参数，MUST NOT 尾部追加。"""

    def test_shell_cmd_targets_replaced_flags_kept(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        out = _apply_pytest_subset(
            "python3 -m pytest tests/ -q --junit-xml=.fenix/regression/junit.xml",
            ["tests/test_x.py::test_a", "tests/test_x.py::TestFoo::test_b"],
        )
        self.assertEqual(
            out,
            "python3 -m pytest tests/test_x.py::test_a "
            "tests/test_x.py::TestFoo::test_b -q --junit-xml=.fenix/regression/junit.xml",
        )

    def test_argv_cmd_replaced(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        out = _apply_pytest_subset(
            ["python3", "-m", "pytest", "tests/", "-q"],
            ["tests/test_x.py::test_a"],
        )
        self.assertEqual(out, ["python3", "-m", "pytest", "tests/test_x.py::test_a", "-q"])

    def test_multiple_targets_collapsed(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        out = _apply_pytest_subset(
            "pytest tests/ tests2/ -q", ["tests/test_x.py::test_a"])
        self.assertEqual(out, "pytest tests/test_x.py::test_a -q",
                         "多收集目标应全被取代（并集语义下多目标=全量退化）")

    def test_value_option_args_not_treated_as_targets(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        out = _apply_pytest_subset(
            "pytest tests/ -k 'foo or bar' -q", ["tests/test_x.py::test_a"])
        self.assertEqual(
            out, "pytest tests/test_x.py::test_a -k 'foo or bar' -q",
            "带值选项（-k 及其值）逐字保留，仅收集目标被取代")

    def test_non_pytest_cmd_returns_none(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        self.assertIsNone(_apply_pytest_subset(
            "npm test -- --junit", ["tests/test_x.py::test_a"]))
        self.assertIsNone(_apply_pytest_subset(
            ["go", "test", "./..."], ["tests/test_x.py::test_a"]))

    def test_no_targets_returns_none(self):
        """无既有收集位置参数 → 无法以「取代」语义注入，fail-closed 回退全量。"""
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        self.assertIsNone(_apply_pytest_subset("pytest -q", ["tests/test_x.py::test_a"]))

    def test_shell_operators_return_none(self):
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        self.assertIsNone(_apply_pytest_subset(
            "pytest tests/ -q | tee out.log", ["tests/test_x.py::test_a"]))

    def test_attached_shell_operators_return_none(self):
        """无空格附着的控制操作符（code-review item fa2b3b5eab6e）：shlex
        不拆分 ``tests/;`` 等附着 token，独立 token 精确匹配拦不住 → 任一
        token 含 ``;``/``|``/``&`` 字面即 fail-closed 回退全量，链式检查
        步骤（mypy 等）不得被静默改写丢弃。"""
        from core.agent_runner.maintenance_runs import _apply_pytest_subset

        for cmd in (
            "pytest tests/; ./check.sh",
            "pytest tests/; mypy .",
            "pytest tests/&&echo done",
            "pytest tests/|tee out.log",
            "pytest tests/&lint",
        ):
            self.assertIsNone(
                _apply_pytest_subset(cmd, ["tests/test_x.py::test_a"]),
                f"附着 shell 操作符形态应 fail-closed 回退全量: {cmd!r}",
            )


class TestFacadeSubsetRegression(unittest.TestCase):
    """run_regression 门面 subset_nodeids 透传（2.1）：替换生效或 fail-closed。"""

    def _spec(self, cmd):
        from core.verify_contract import RegressionSpec

        return RegressionSpec(
            cmd=cmd, output=".fenix/regression/junit.xml",
            timeout_seconds=600,
        )

    class _Runner:
        project_root = Path("/tmp")
        logger = None

    def _capture(self, cmd):
        """捕获门面传给 run_and_write_regression 的 spec.cmd 与 run_scope。

        门面对 run_and_write_regression 是函数内 import（每次调用从
        core.regression 取当前对象），故 patch core.regression 侧。
        """
        import core.regression as reg_mod
        import core.agent_runner.maintenance_runs as mr
        captured = {}
        orig = reg_mod.run_and_write_regression

        def fake(root, spec, logger=None, lock_root=None, run_scope=None):
            captured["cmd"] = spec.cmd
            captured["root"] = root
            captured["lock_root"] = lock_root
            captured["run_scope"] = run_scope
            return {"status": "passed", "cmd": str(spec.cmd)}

        reg_mod.run_and_write_regression = fake
        try:
            mr.run_regression(
                self._Runner(), self._spec(cmd), reason="code-fix",
                project_root="/wt", lock_root="/main",
                subset_nodeids=["tests/test_x.py::test_a"])
        finally:
            reg_mod.run_and_write_regression = orig
        return captured

    def test_subset_replaces_targets(self):
        captured = self._capture(
            "python3 -m pytest tests/ -q --junit-xml=.fenix/regression/junit.xml")
        self.assertIn("tests/test_x.py::test_a", captured["cmd"])
        self.assertNotIn("tests/ ", captured["cmd"] + " ")  # 目录收集目标已消失
        self.assertIn("-q", captured["cmd"])
        # 执行根与锁根透传语义逐字不变
        self.assertEqual(captured["root"], "/wt")
        self.assertEqual(captured["lock_root"], "/main")

    def test_subset_effective_stamps_run_scope_issues(self):
        """add-regression-issues-rerun 2.1：子集改写生效 → 封装层收到
        run_scope="issues"（快照据此落定向子集标记）。"""
        captured = self._capture(
            "python3 -m pytest tests/ -q --junit-xml=.fenix/regression/junit.xml")
        self.assertEqual(captured["run_scope"], "issues")

    def test_non_pytest_falls_back_to_full(self):
        captured = self._capture("npm test -- --junit")
        self.assertEqual(captured["cmd"], "npm test -- --junit",
                         "非 pytest 形态忽略子集跑全量（fail-closed）")
        # add-regression-issues-rerun 2.1：回退全量是真全量 → run_scope=None
        # （快照不落标记，门禁可正常采信）
        self.assertIsNone(captured["run_scope"])


class TestTargetedRetryLoop(unittest.TestCase):
    """编排级定向轮循环（4.1-4.5）。"""

    def _orch(self, runner, proot, **cfg_extra):
        from core.code_fix import CodeFixOrchestrator

        cfg = {"admin": {"code_review_fix": dict(_CFG_ON["admin"]["code_review_fix"],
                                                 **cfg_extra)}}
        return CodeFixOrchestrator(runner, proot, config=cfg, logger=None)

    def test_first_pass_zero_targeted_rounds(self):
        """4.1：首轮全量回归 passed → 零定向轮（现状路径零变化）。"""
        from core.code_fix import read_progress
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(proot, regression_statuses=["passed"])
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 1, "仅首轮 run")
        self.assertEqual(len(runner.regression_calls), 1, "仅首轮回归")
        self.assertEqual(runner.subset_calls, [None], "MUST NOT 传子集")
        self.assertEqual(len(runner.worktree_manager.merge_calls), 1, "合回一次")
        self.assertEqual(read_items(proot)["a"]["status"], "resolved")
        prog = read_progress(proot)
        self.assertEqual(prog["done"], 1)
        self.assertNotIn("定向重试", prog.get("current") or "")

    def test_first_fail_subset_regression_then_merge(self):
        """4.2：首轮失败 k 例 → 定向轮子集回归只执行 k 例、passed → 合回核销。"""
        from core.code_fix import read_progress
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        fails = [_failure("tests.test_x", "test_a"),
                 _failure("tests.test_x.TestFoo", "test_bar")]
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "passed"],
            failure_sets=[fails],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 2, "首轮 + 1 个定向轮")
        self.assertEqual(len(runner.regression_calls), 2)
        # 子集 = 首轮失败集（k=2 例，nodeid 经 classname 主导重构）
        self.assertEqual(
            runner.subset_calls,
            [None, ["tests/test_x.py::test_a", "tests/test_x.py::TestFoo::test_bar"]],
        )
        # 定向轮注入累计明细（nodeid + 摘要）
        injected = runner.fix_calls[1][2]
        self.assertIn("tests/test_x.py::test_a", injected)
        self.assertIn("boom", injected)
        self.assertIn("MUST NOT", injected, "注入文本带只修失败相关的硬指令")
        self.assertEqual(len(runner.worktree_manager.merge_calls), 1, "合回一次")
        self.assertEqual(read_items(proot)["a"]["status"], "resolved")
        self.assertEqual(read_progress(proot)["done"], 1)
        # 明细结构化落盘（1.1）：首轮回归非 passed 时一份、文件名含该轮回归 run_id
        detail = proot / ".fenix" / "code-review" / "fix-reg-failures-regression-fake-1.json"
        self.assertTrue(detail.is_file())
        payload = json.loads(detail.read_text(encoding="utf-8"))
        self.assertEqual(payload["source_run_id"], "regression-fake-1")
        self.assertFalse(payload["fallback_full"])
        self.assertEqual(
            [i["nodeid"] for i in payload["items"]],
            ["tests/test_x.py::test_a", "tests/test_x.py::TestFoo::test_bar"],
        )

    def test_round_items_dotted_file_not_anomaly_breaker(self):
        """2.3：定向轮 round_items 提取点（第二调用点）同形态映射成功——
        点分 file 真实失败不再被误计 anomaly：修复前回归 2/3 的 round_items
        恒空、两连即熔断现场即弃（fix_calls=2、无合回）；修复后链按轮数
        上限推进至 passed 合回。"""
        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        fails = [{"name": "test_bar", "classname": "tests.test_x.TestFoo",
                  "file": "tests.test_x.TestFoo", "line": 1, "time": 0.1,
                  "kind": "failure", "message": "boom"}]
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "failed", "failed", "passed"],
            failure_sets=[fails],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 4,
                         "首轮 + 3 个定向轮（两连真实失败 MUST NOT 触发熔断）")
        self.assertEqual(
            runner.subset_calls,
            [None] + [["tests/test_x.py::TestFoo::test_bar"]] * 3,
            "各定向轮均按首轮失败子集回归（映射成功、非 fallback_full）")
        self.assertEqual(len(runner.worktree_manager.merge_calls), 1, "合回一次")

    def test_fix_scope_test_marked_on_out_row(self):
        """4.3：修测试路径——产物行 ``fix_scope=test`` 标注经编排读取透传保留。"""
        from core.code_fix import read_fix_out, read_progress
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "passed"],
            failure_sets=[[_failure("tests.test_x", "test_a")]],
        )
        # 定向轮产物行带 fix_scope=test（agent 判定为测试自身缺陷）
        runner.out_statuses_extra = {0: {"fix_scope": "test"}}
        self._orch(runner, proot).checkpoint()
        retry_run_id = runner.fix_calls[1][3]
        rows = read_fix_out(runner.worktree_manager.merge_calls[0], retry_run_id)
        self.assertEqual(rows[0].get("fix_scope"), "test", "标注随产物行透传（审计可用）")
        # 标注不影响核销：fix 条目照常 resolved
        self.assertEqual(read_items(proot)["a"]["status"], "resolved")
        self.assertEqual(read_progress(proot)["done"], 1)

    def test_exhausted_rounds_discard_with_detail_ref(self):
        """4.4：耗尽 3 轮 → 现场即弃（档案含 branch/tip_sha/最后一轮明细引用）。"""
        from core.code_fix import (load_failed_batches, read_progress,
                                   release_retryable_failed_batches,
                                   write_fix_reg_failures)
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {
            "a": _item("a", first_seen_at="2026-01-01T00:00:00Z"),
            "b": _item("b", first_seen_at="2026-02-01T00:00:00Z"),
        })
        _write_verify_yaml(proot)
        fails = [_failure("tests.test_x", "test_a")]
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "failed", "failed", "failed", "passed"],
            failure_sets=[fails],
            out_statuses=[["fixed"]],
        )
        # batch_size=1：批 a 耗尽现场即弃后，链继续推进批 b（b 照常核销）
        self._orch(runner, proot, batch_size=1).checkpoint()
        # 缺省 targeted_retry_max=3：批 a = 首轮 + 3 定向轮（4 run/4 回归），
        # 链继续 → 批 b 首轮通过（第 5 次 run/回归）
        self.assertEqual(len(runner.fix_calls), 5)
        self.assertEqual(len(runner.regression_calls), 5)
        self.assertEqual(runner.subset_calls,
                         [None] + [["tests/test_x.py::test_a"]] * 3 + [None])
        self.assertEqual(len(runner.worktree_manager.merge_calls), 1,
                         "仅批 b 合回；批 a 耗尽现场即弃 MUST NOT 合回")
        self.assertEqual(read_items(proot)["a"]["status"], "open", "条目保持 open")
        # 现场即弃：批 a cleanup（success=False）；批 b 成功收尾（success=True）
        self.assertEqual(len(runner.worktree_manager.cleanup_calls), 2)
        self.assertFalse(runner.worktree_manager.cleanup_calls[0][1])
        self.assertTrue(runner.worktree_manager.cleanup_calls[1][1])
        self.assertEqual(read_items(proot)["b"]["status"], "resolved")
        failed = load_failed_batches(proot)
        self.assertEqual(len(failed), 1)
        rec = failed[0]
        self.assertEqual(rec["reason"], "regression_failed_twice")
        self.assertTrue(rec["branch"])
        self.assertTrue(rec["tip_sha"])
        # 最后一轮明细引用：文件名含最后一轮回归 run_id 且文件已落盘
        self.assertTrue(rec.get("detail_ref"), "档案 MUST 含最后一轮明细引用")
        self.assertIn("fix-reg-failures-regression-fake-4.json", rec["detail_ref"])
        self.assertTrue((proot / rec["detail_ref"]).is_file())
        # reg_form 入档（evo-add-codefix-anomaly-redispatch-budget 1.1）：耗尽
        # 轮有真实失败面 → mapped；重试收敛事实快照随档留存
        self.assertEqual(rec["reg_form"], "mapped")
        self.assertEqual(rec["reg_detail"],
                         {"anomaly_streak": 0, "retry_rounds": 3,
                          "breaker_triggered": False})
        # 既有行为回归（1.2）：mapped 保持 FAIL_RETRY_MAX 预算——fail_count=1
        # 预算内 → 新链启动照常自动释放（下轮自动重试，分档不改变 mapped 行为）
        self.assertEqual(release_retryable_failed_batches(proot), 1)
        prog = read_progress(proot)
        self.assertEqual(prog["phase"], "blocked")
        self.assertIn("下轮自动重试", prog["current"])

    def test_map_failure_falls_back_to_full_regression(self):
        """4.5：映射失败（classname 非 Python 模块形态）→ 回退全量重试。"""
        from core.code_fix import read_progress
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "passed"],
            failure_sets=[[_failure("com.example.Suite", "testA")]],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 2, "首轮 + 定向轮")
        # 映射失败 → subset_nodeids=None（回退全量，fail-closed）
        self.assertEqual(runner.subset_calls, [None, None])
        # 明细落盘置 fallback_full 标记（1.2）
        detail = proot / ".fenix" / "code-review" / "fix-reg-failures-regression-fake-1.json"
        self.assertTrue(detail.is_file())
        payload = json.loads(detail.read_text(encoding="utf-8"))
        self.assertTrue(payload["fallback_full"])
        # 定向轮仍合回核销（全量重试通过 = 回归门通过）
        self.assertEqual(read_items(proot)["a"]["status"], "resolved")
        prog = read_progress(proot)
        self.assertEqual(prog["done"], 1)

    def test_targeted_retry_max_config_bounds_rounds(self):
        """配置生效：targeted_retry_max=2 → 耗尽 2 轮（1 首轮+2 定向轮）。"""
        from core.code_fix import load_failed_batches

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed"],
            failure_sets=[[_failure("tests.test_x", "test_a")]],
        )
        self._orch(runner, proot, targeted_retry_max=2).checkpoint()
        self.assertEqual(len(runner.fix_calls), 3, "1 首轮 + 2 定向轮")
        self.assertEqual(len(runner.regression_calls), 3)
        self.assertEqual(load_failed_batches(proot)[0]["item_ids"], ["a"])


class TestRegressionAnomalyBreaker(unittest.TestCase):
    """回归异常熔断（add-codefix-parse-error-breaker 3.1-3.3）。"""

    def _orch(self, runner, proot, **cfg_extra):
        from core.code_fix import CodeFixOrchestrator

        cfg = {"admin": {"code_review_fix": dict(_CFG_ON["admin"]["code_review_fix"],
                                                 **cfg_extra)}}
        return CodeFixOrchestrator(runner, proot, config=cfg, logger=None)

    def _alerts(self, proot):
        from core.admin_store import AdminStore

        return [r for r in AdminStore(proot, logger=None).read_all()
                if r.get("signal_type") == "code_fix_regression_failed"]

    def test_breaker_after_two_parse_errors(self):
        """3.1：连续 2 轮 parse_error → 熔断提前终止（第 3 轮 run 不派发）。

        现场即弃收口、档案 reason=regression_parse_error_breaker、告警恰好
        一次且 retry_rounds=实际执行轮数（1）。
        """
        from core.admin_store import AdminStore
        from core.code_fix import (load_failed_batches, read_progress,
                                   release_retryable_failed_batches)
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a", first_seen_at="2026-01-01T00:00:00Z")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["parse_error", "parse_error"],
            failure_sets=[[]],
        )
        self._orch(runner, proot).checkpoint()
        # 首轮 parse_error（计数 1）→ 定向轮 1 回归 parse_error（计数 2 达
        # 阈值）→ 熔断：下一轮 run 与全量回归 MUST NOT 再派发
        self.assertEqual(len(runner.fix_calls), 2, "首轮 + 定向轮 1，熔断短路")
        self.assertEqual(len(runner.regression_calls), 2, "熔断后不再跑回归")
        self.assertEqual(runner.worktree_manager.merge_calls, [],
                         "现场即弃 MUST NOT 合回")
        self.assertEqual(len(runner.worktree_manager.cleanup_calls), 1)
        self.assertFalse(runner.worktree_manager.cleanup_calls[0][1],
                         "现场即弃 cleanup（success=False）")
        self.assertEqual(read_items(proot)["a"]["status"], "open", "条目保持 open")
        failed = load_failed_batches(proot)
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["reason"], "regression_parse_error_breaker")
        self.assertTrue(failed[0]["branch"] and failed[0]["tip_sha"],
                        "branch/tip_sha 追溯线索在场")
        self.assertIn("regression-fake-2", failed[0].get("detail_ref") or "",
                      "档案含最后一轮（异常轮）明细引用")
        self.assertTrue((proot / failed[0]["detail_ref"]).is_file())
        # reg_form 入档（evo-add-codefix-anomaly-redispatch-budget 1.1）：熔断
        # 收口档案标注异常形态（零失败面），重试收敛事实快照随档
        self.assertEqual(failed[0]["reg_form"], "anomaly")
        self.assertEqual(failed[0]["reg_detail"],
                         {"anomaly_streak": 2, "retry_rounds": 1,
                          "breaker_triggered": True})
        # 分档预算=1（1.2）：fail_count=1 已耗尽 → 新链启动不再自动释放
        # （既有单 run 熔断行为本身逐位不动，仅入档形态与预算分档变化）
        self.assertEqual(release_retryable_failed_batches(proot), 0)
        alerts = self._alerts(proot)
        # 常规收口告警 + anomaly 预算停派告警并存（复用同一通道、同类型）：
        # 熔断收口档案 reg_form=anomaly，fail_count=1 即达分档预算
        # （ANOMALY_FAIL_RETRY_MAX=1）→ 停派告警随入档发一次。
        self.assertEqual(len(alerts), 2,
                         "常规收口告警 + 预算停派告警各一条（并存不互斥）")
        regular = [a for a in alerts if "定向重试" in a["description"]]
        budget = [a for a in alerts if a["description"].startswith(
            "code-fix 批回归终局为零失败面")]
        self.assertEqual(len(regular), 1, "常规收口告警恰一条")
        self.assertIn("1 轮定向重试", regular[0]["description"],
                      "retry_rounds 按实际执行轮数（1）如实传入")
        self.assertEqual(len(budget), 1, "anomaly 预算停派告警恰一条")
        self.assertIn("reg_form=anomaly", budget[0]["evidence"])
        self.assertIn("停止自动重派", budget[0]["description"])
        # anomaly 首记即达分档预算：既有触顶机制同步登记待人工（todo + 触顶告警）
        exhausted = [r for r in AdminStore(proot, logger=None).read_all()
                     if r.get("signal_type") == "code_fix_retry_budget_exhausted"]
        self.assertEqual(len(exhausted), 1, "触顶告警恰一条（预算 1 即达上限）")
        self.assertIn("（1 轮）", exhausted[0]["description"],
                      "触顶文案按生效预算动态呈现")
        todo_path = proot / ".fenix" / "todo.md"
        self.assertTrue(todo_path.exists(), "达分档预算 MUST 登记 todo 人工项")
        self.assertIn("自动重试 1 轮均失败", todo_path.read_text(encoding="utf-8"))
        prog = read_progress(proot)
        self.assertEqual(prog["phase"], "blocked")
        self.assertIn("需人工排查", prog["current"],
                      "收敛文案按分档预算判 maxed（anomaly 已耗尽）")

    def test_breaker_on_empty_detail_failures(self):
        """3.1 变体：failed 但明细为空（junit 可解析零失败记录）同属异常
        形态 → 连续 2 次熔断。"""
        from core.code_fix import load_failed_batches

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a", first_seen_at="2026-01-01T00:00:00Z")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["failed", "failed"],
            failure_sets=[[]],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 2, "熔断短路（第 3 轮不派发）")
        failed = load_failed_batches(proot)
        self.assertEqual(failed[0]["reason"], "regression_parse_error_breaker")

    def test_real_failures_reset_streak_exhaust_normally(self):
        """3.2：parse_error 后跟有明细真实失败 → 计数清零、走满既有轮数、
        收口 reason 仍为 regression_failed_twice。"""
        from core.code_fix import load_failed_batches
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a", first_seen_at="2026-01-01T00:00:00Z")})
        _write_verify_yaml(proot)
        fails = [_failure("tests.test_x", "test_a")]
        runner = _FakeRunner(
            proot,
            regression_statuses=["parse_error", "failed", "failed", "failed"],
            failure_sets=[[], fails, fails, fails],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 4, "1 首轮 + 3 定向轮走满（未熔断）")
        self.assertEqual(len(runner.regression_calls), 4)
        self.assertEqual(read_items(proot)["a"]["status"], "open")
        failed = load_failed_batches(proot)
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["reason"], "regression_failed_twice",
                         "真实失败清零计数 → 轮数耗尽收口语义逐字不变")
        alerts = self._alerts(proot)
        self.assertEqual(len(alerts), 1)
        self.assertIn("3 轮定向重试", alerts[0]["description"],
                      "retry_rounds=3（走满轮数）")

    def test_regression_passed_after_anomaly_merges_normally(self):
        """3.3：任一轮回归 passed → 正常合回核销与现状逐字一致，熔断零参与
        （窗口内单次 parse_error 不影响既有通过路径）。"""
        from core.code_fix import load_failed_batches, read_progress
        from core.code_review import read_items

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot)
        runner = _FakeRunner(
            proot,
            regression_statuses=["parse_error", "passed"],
            failure_sets=[[]],
        )
        self._orch(runner, proot).checkpoint()
        self.assertEqual(len(runner.fix_calls), 2, "首轮 + 1 定向轮")
        self.assertEqual(len(runner.worktree_manager.merge_calls), 1, "正常合回")
        self.assertEqual(read_items(proot)["a"]["status"], "resolved")
        self.assertEqual(read_progress(proot)["done"], 1)
        self.assertEqual(load_failed_batches(proot), [], "无失败档案（熔断零参与）")
        self.assertEqual(self._alerts(proot), [], "通过路径零告警")


if __name__ == "__main__":
    unittest.main()
