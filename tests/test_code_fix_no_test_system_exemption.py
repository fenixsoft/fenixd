"""test_code_fix_no_test_system_exemption.py — 修复车道无测试体系豁免口测试
（evo-code-fix-no-test-system-exemption task 2.1）

覆盖：
- 四探针 helper（_probe_test_system）判定矩阵：package.json scripts.test /
  pyproject.toml / requirements*.txt 的 pytest / go.mod / pom.xml 各正向
  证据命中；缺文件/缺键/空串/解析失败判否。
- 豁免口（R1）：无测试体系夹具项目缺 regression 段 → checkpoint 不发信号、
  不置 blocked、不派批，progress 记 phase=idle / reason=no_test_system 且
  current 携带人类可读说明，提前退出检查点（不进投递路径）。
- 有测试体系行为不变（R2）：requirements*.txt 声明 pytest / package.json
  test script 的夹具项目缺 regression 段仍 fail-closed 发信号置 blocked。
- regression 段存在时全链路行为不变（不触发豁免、不触发缺段信号）。
- 豁免边界（R3）：verify_contract_missing 等其他 blocked 路径不受影响
  （契约整体缺失时有测试体系痕迹仍发信号）。

MUST NOT 真跑 agent——全部用 fake runner / 临时目录 / 记录型假 executor。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# /tmp 可能被外部清扫进程周期性清空。统一用仓库内 .history/tmp（gitignored）。
_HISTORY_TMP = Path(__file__).resolve().parent.parent / ".history" / "tmp"
_HISTORY_TMP.mkdir(parents=True, exist_ok=True)


class _FakeLogger:
    def __getattr__(self, name):
        return lambda *a, **k: None


class _RecExecutor:
    """记录 submit 的假线程池（不执行任务——豁免口 MUST NOT 走到投递）。"""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, ctx=None):
        # 显式双参形态（fn[, ctx]）对齐生产调用点 submit(fn) /
        # submit(fn, ctx) 双形态，并满足替身保真守卫零豁免纪律
        # （不收 *args/**kwargs——变长形参会静默吸收实参数量不符）。
        self.jobs.append(fn)


def _mkdtemp(prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix, dir=str(_HISTORY_TMP))


def _make_project_root():
    td = Path(_mkdtemp("cfixnts-"))
    (td / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    return td


def _item(item_id):
    return {"item_id": item_id, "status": "open", "file": f"{item_id}/{item_id}.py",
            "line": 1, "severity": "major", "category": "correctness",
            "title": f"title {item_id}", "description": f"desc {item_id}",
            "suggestion": f"sug {item_id}", "fingerprint": f"fp-{item_id}"}


def _write_items(project_root, records):
    path = Path(project_root) / ".fenix" / "code-review" / "items.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(
        json.dumps(records[k], ensure_ascii=False) + "\n" for k in sorted(records)
    )
    path.write_text(content, encoding="utf-8")


def _write_verify_yaml(proot: Path, with_regression=True):
    body = (
        "prepare:\n  - run: 'true'\n"
        "serve:\n  kind: static\n  root: site\n"
        "ready:\n  url: /\n  expect: 200\n"
    )
    if with_regression:
        body += (
            "regression:\n"
            "  cmd: \"true\"\n"
            "  output: \".fenix/regression/junit.xml\"\n"
        )
    (proot / ".fenix" / "verify.yaml").write_text(body, encoding="utf-8")


def _make_runner(project_root):
    """最小 AgentRunner（__new__ 绕过 __init__，对齐既有测试的装配法）。"""
    from core.agent_runner import runner as runner_mod

    r = runner_mod.AgentRunner.__new__(runner_mod.AgentRunner)
    r.config = {}
    r.worktree_manager = None
    r.state_machine = None
    r.project_root = Path(project_root)
    r.logger = _FakeLogger()
    r._running_agents = {}
    return r


def _spy_submit_runner(project_root):
    """runner 替身：只记录 run_code_fix / run_regression 是否被调（不真跑）。"""
    from unittest.mock import MagicMock

    r = _make_runner(project_root)
    r.run_code_fix = MagicMock(side_effect=AssertionError("豁免口 MUST NOT 派批"))
    r.run_regression = MagicMock(side_effect=AssertionError("豁免口 MUST NOT 派回归"))
    return r


_CFG_ON = {"admin": {"code_review_fix": {"enabled": True, "batch_size": 20}}}


def _read_signal_types(proot):
    from core.admin_store import AdminStore

    store = AdminStore(proot, logger=None)
    return [r.get("signal_type") for r in store.read_all()]


# ── 四探针 helper 判定矩阵 ─────────────────────────────────────────


class TestProbeTestSystem(unittest.TestCase):
    def _probe(self, proot):
        from core.code_fix import _probe_test_system

        return _probe_test_system(proot)

    def test_empty_root_all_probes_miss(self):
        """空项目根（仅 .fenix）四探针全否 → False（豁免前提成立）。"""
        proot = _make_project_root()
        self.assertFalse(self._probe(proot))

    def test_package_json_test_script_hits(self):
        proot = _make_project_root()
        (proot / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": "jest"}}), encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_package_json_empty_test_script_misses(self):
        """scripts.test 空串 = 无正向证据 → 判否。"""
        proot = _make_project_root()
        (proot / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": ""}}), encoding="utf-8")
        self.assertFalse(self._probe(proot))

    def test_package_json_no_scripts_key_misses(self):
        proot = _make_project_root()
        (proot / "package.json").write_text(
            json.dumps({"name": "x"}), encoding="utf-8")
        self.assertFalse(self._probe(proot))

    def test_package_json_broken_json_misses(self):
        """解析失败判否（要求正向证据，不臆测）。"""
        proot = _make_project_root()
        (proot / "package.json").write_text("{not json", encoding="utf-8")
        self.assertFalse(self._probe(proot))

    def test_pyproject_pytest_ini_options_hits(self):
        proot = _make_project_root()
        (proot / "pyproject.toml").write_text(
            "[tool.pytest.ini_options]\naddopts = '-q'\n", encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_pyproject_pytest_dependency_hits(self):
        proot = _make_project_root()
        (proot / "pyproject.toml").write_text(
            "[project]\ndependencies = ['requests', 'pytest>=7']\n",
            encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_pyproject_without_pytest_misses(self):
        proot = _make_project_root()
        (proot / "pyproject.toml").write_text(
            "[project]\ndependencies = ['requests']\n", encoding="utf-8")
        self.assertFalse(self._probe(proot))

    def test_requirements_txt_pytest_hits(self):
        proot = _make_project_root()
        (proot / "requirements.txt").write_text(
            "requests\npytest==7.4.0\n", encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_requirements_dev_txt_pytest_hits(self):
        """requirements*.txt 通配（任一文件），不限于 requirements.txt。"""
        proot = _make_project_root()
        (proot / "requirements-dev.txt").write_text("pytest-django\n",
                                                    encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_requirements_without_pytest_misses(self):
        proot = _make_project_root()
        (proot / "requirements.txt").write_text("requests\nflask\n", encoding="utf-8")
        self.assertFalse(self._probe(proot))

    def test_go_mod_hits(self):
        proot = _make_project_root()
        (proot / "go.mod").write_text("module x\n\ngo 1.21\n", encoding="utf-8")
        self.assertTrue(self._probe(proot))

    def test_pom_xml_hits(self):
        proot = _make_project_root()
        (proot / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        self.assertTrue(self._probe(proot))


# ── 豁免口（R1）：无测试体系 → 结案不派批 ──────────────────────────


class TestNoTestSystemExemption(unittest.TestCase):
    def test_no_test_system_closes_without_signal_or_dispatch(self):
        """无测试体系夹具项目缺 regression 段：不发信号、progress 记
        no_test_system（running=False / phase=idle / current 非空）、
        checkpoint 不派批（run_code_fix / run_regression 均不被调）、
        提前退出（单飞不复位为已投递态、executor 零任务）。"""
        from core.code_fix import CodeFixOrchestrator, read_progress

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=False)  # 契约有效仅缺段
        runner = _spy_submit_runner(proot)
        executor = _RecExecutor()
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON,
                                   logger=None, executor=executor)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "no_test_system"})
        # 不发任何信号（AdminStore 空）
        self.assertEqual(_read_signal_types(proot), [])
        # 不派批：投递路径未被触达
        executor.jobs  # noqa: B018 — 属性存在即零任务语义由长度断言承担
        self.assertEqual(executor.jobs, [])
        # progress 结案态
        prog = read_progress(proot)
        self.assertFalse(prog["running"])
        self.assertEqual(prog["phase"], "idle")
        self.assertEqual(prog["reason"], "no_test_system")
        self.assertTrue(prog["current"].strip(),
                        "current MUST 携带人类可读结案说明（dashboard 仅在 "
                        "blocked 渲染 reason 行，idle 态靠 current 可见）")

    def test_requirements_pytest_still_signals(self):
        """仅 requirements*.txt 声明 pytest 的项目缺 regression 段：探针命中
        → 保持 fail-closed，写 verify_regression_missing 信号并置 blocked。"""
        from core.code_fix import CodeFixOrchestrator, read_progress

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=False)
        (proot / "requirements.txt").write_text("pytest==7.4.0\n", encoding="utf-8")
        runner = _spy_submit_runner(proot)
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "regression_section_missing"})
        self.assertIn("verify_regression_missing", _read_signal_types(proot))
        self.assertNotIn("verify_contract_missing", _read_signal_types(proot),
                         "契约有效 MUST NOT 写 verify_contract_missing")
        prog = read_progress(proot)
        self.assertEqual(prog["phase"], "blocked")
        self.assertEqual(prog["reason"], "regression_section_missing")

    def test_package_json_test_script_still_signals(self):
        """带 package.json test script 的项目缺 regression 段：仍发信号。"""
        from core.code_fix import CodeFixOrchestrator

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=False)
        (proot / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": "vitest run"}}),
            encoding="utf-8")
        runner = _spy_submit_runner(proot)
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "regression_section_missing"})
        self.assertIn("verify_regression_missing", _read_signal_types(proot))


# ── R2：regression 段存在时行为不变 ────────────────────────────────


class TestRegressionPresentUnchanged(unittest.TestCase):
    def test_regression_present_skips_exemption_and_missing_signal(self):
        """契约含 regression 段（即使项目同时带测试体系痕迹）：checkpoint
        既不走豁免口也不写缺段信号——进入正常投递路径（批 worker 经
        记录型假 executor 承接，不在本测试展开）。"""
        from core.code_fix import CodeFixOrchestrator, read_progress

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=True)
        (proot / "requirements.txt").write_text("pytest\n", encoding="utf-8")
        runner = _spy_submit_runner(proot)
        executor = _RecExecutor()
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON,
                                   logger=None, executor=executor)
        res = orch.checkpoint()
        self.assertNotEqual(res.get("reason"), "no_test_system")
        self.assertNotEqual(res.get("reason"), "regression_section_missing")
        self.assertNotIn("verify_regression_missing", _read_signal_types(proot))
        self.assertNotIn("verify_contract_missing", _read_signal_types(proot))
        # 正常投递：批 worker 已提交 executor（真实链路由批 worker 驱动）
        self.assertEqual(len(executor.jobs), 1)
        prog = read_progress(proot)
        self.assertNotEqual(prog["reason"], "no_test_system")


# ── R3：豁免边界——其他 blocked 路径不受影响 ───────────────────────


class TestExemptionBoundary(unittest.TestCase):
    def test_contract_missing_with_pytest_still_signals(self):
        """契约整体缺失（无 verify.yaml）：即便项目有 pytest 痕迹也不豁免——
        豁免仅在契约成功加载且仅 regression 为 None 时生效。"""
        from core.code_fix import CodeFixOrchestrator, read_progress

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        # 不写 verify.yaml；项目根放 requirements.txt（探针命中）
        (proot / "requirements.txt").write_text("pytest\n", encoding="utf-8")
        runner = _spy_submit_runner(proot)
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "regression_contract_missing"})
        self.assertIn("verify_contract_missing", _read_signal_types(proot))
        self.assertNotIn("verify_regression_missing", _read_signal_types(proot))
        prog = read_progress(proot)
        self.assertEqual(prog["phase"], "blocked")
        self.assertEqual(prog["reason"], "regression_contract_missing")

    def test_contract_missing_without_test_system_also_signals(self):
        """契约整体缺失且无测试体系：同样发 verify_contract_missing——
        契约缺失与「无测试体系省略 regression 段」是不同问题（prepare/
        serve/ready 仍需 Administrator 起草），豁免口不越界吞掉该信号。"""
        from core.code_fix import CodeFixOrchestrator

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        # 无 verify.yaml、无任何测试体系痕迹
        runner = _spy_submit_runner(proot)
        orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "regression_contract_missing"})
        self.assertIn("verify_contract_missing", _read_signal_types(proot))

    def test_disabled_switch_precedes_exemption(self):
        """车道总开关关闭：先于守卫返回 disabled，豁免口不改变优先级。"""
        from core.code_fix import CodeFixOrchestrator

        proot = _make_project_root()
        _write_items(proot, {"a": _item("a")})
        _write_verify_yaml(proot, with_regression=False)
        runner = _spy_submit_runner(proot)
        orch = CodeFixOrchestrator(
            runner, proot,
            config={"admin": {"code_review_fix": {"enabled": False}}},
            logger=None)
        res = orch.checkpoint()
        self.assertEqual(res, {"triggered": False, "reason": "disabled"})


if __name__ == "__main__":
    unittest.main()
