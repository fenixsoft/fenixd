"""add-review-full-cadence：周期审查全仓兜底周期测试。

覆盖（tasks.md 4.1）：

- 配置读取：``get_code_review_config`` full_every_days 缺省 7 / 显式 0 /
  正整数与数字串接受 / 非法值回退缺省 + ``_warn_reader_once`` 告警留痕
  （显式 null 豁免告警）；
- ``full_cadence_due`` 四态：水位缺失（含脏串）、差 6 天未到期、差 7 天
  到期、0 关闭恒不到期；
- 检查点分流（``_collect_code_review_checkpoint_manifest`` 共享收集函数）：
  到期按全仓收集且日志含 ``full_cadence_due``（含首夜 ``days_since_full=
  none`` 形态）、未到期 window 档行为逐字节不变、scope=full 不判定、
  早退即时接管（standalone 形态）继承同一到期口径；
- 水位推进（run_code_review 收尾核销解锁判定点单源）：scheduled 全仓档
  覆盖完整写、早退续审链补齐写、覆盖缺口未收敛不写、error 收场不写、
  manual_full 写、window 档 run 不写；写水位不复位既有
  last_run_date / last_run_at；
- ``config_admin`` 校验：前置校验拒绝负数/非整数/bool/字符串、接受 0 与
  正整数、缺省回显经读取器取 7、受管合并落盘。

替身注入形态沿用 tests/test_code_review_scope_config.py（fake
run_code_review + code_review_executor=None 同步执行）与
tests/test_code_review_writeoff_chain.py（最小 runner 替身驱动
run_code_review，聚合/落账/核销/收尾链路全走生产代码）；全部文件落
tempfile 临时目录，不触真实用户级配置。
"""

import json
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.code_review import (
    full_cadence_due,
    read_code_review_state,
    save_code_review_state,
    write_pending_writeoff,
)
from core.timelib import now_local


def _make_repo(prefix: str = "cr-full-cadence-") -> Path:
    root = Path(tempfile.mkdtemp(prefix=prefix))
    (root / ".fenix").mkdir(parents=True, exist_ok=True)
    return root


# ── 1. 配置读取 ───────────────────────────────────────────────────


class TestConfigFullEveryDays(unittest.TestCase):
    """get_code_review_config full_every_days 读取器。"""

    def _cfg(self, code_review):
        from core.config import ConfigLoader

        return ConfigLoader.get_code_review_config(
            {"admin": {"code_review": code_review}})

    def test_missing_defaults_to_7(self):
        # 键缺失（含整段缺失）回缺省 7
        self.assertEqual(self._cfg({})["full_every_days"], 7)
        self.assertEqual(
            self._cfg({"enabled": True, "max_files": 100})["full_every_days"], 7)
        self.assertEqual(
            self._cfg({"full_every_days": None})["full_every_days"], 7)

    def test_zero_disables(self):
        self.assertEqual(self._cfg({"full_every_days": 0})["full_every_days"], 0)
        self.assertEqual(
            self._cfg({"full_every_days": "0"})["full_every_days"], 0)

    def test_positive_int_and_numeric_string(self):
        self.assertEqual(self._cfg({"full_every_days": 3})["full_every_days"], 3)
        self.assertEqual(
            self._cfg({"full_every_days": "14"})["full_every_days"], 14)
        # 整值浮点按整数接受（与同函数 max_files/manual_full_open_warn 同口径）
        self.assertEqual(
            self._cfg({"full_every_days": 7.0})["full_every_days"], 7)

    def test_invalid_falls_back_with_warning(self):
        from core.config import _CONFIG_READER_WARNED

        for bad in ("weekly", -2, True, 1.5, ""):
            _CONFIG_READER_WARNED.clear()
            with mock.patch("core.config._logger.warning") as w:
                val = self._cfg({"full_every_days": bad})["full_every_days"]
                self.assertEqual(val, 7, f"{bad!r} 应回缺省 7")
                self.assertTrue(
                    w.called, f"{bad!r} 非法值应沿 _warn_reader_once 留痕")
                self.assertIn("full_every_days", w.call_args[0][0])

    def test_explicit_null_silent(self):
        # 显式 null（YAML 冒号留空）＝缺省语义，不告警（族口径豁免）
        from core.config import _CONFIG_READER_WARNED

        _CONFIG_READER_WARNED.clear()
        with mock.patch("core.config._logger.warning") as w:
            val = self._cfg({"full_every_days": None})["full_every_days"]
        self.assertEqual(val, 7)
        self.assertFalse(w.called)


# ── 2. full_cadence_due 纯函数 ────────────────────────────────────


class TestFullCadenceDue(unittest.TestCase):
    def _state_with_age(self, days):
        return {"last_full_run_at": (now_local() - timedelta(days=days))
                .replace(microsecond=0).isoformat()}

    def test_missing_watermark_due(self):
        # 水位缺失（design D4 首夜一次性全仓）→ (True, None)
        self.assertEqual(full_cadence_due({}, 7), (True, None))
        self.assertEqual(
            full_cadence_due({"last_full_run_at": ""}, 7), (True, None))
        # 脏值（解析失败）＝无法确认有全仓，同缺失口径
        self.assertEqual(
            full_cadence_due({"last_full_run_at": "garbage"}, 7), (True, None))

    def test_six_days_not_due(self):
        self.assertEqual(full_cadence_due(self._state_with_age(6), 7),
                         (False, 6))

    def test_seven_days_due(self):
        self.assertEqual(full_cadence_due(self._state_with_age(7), 7),
                         (True, 7))
        self.assertEqual(full_cadence_due(self._state_with_age(30), 7),
                         (True, 30))

    def test_zero_disabled_never_due(self):
        # 0 = 关闭兜底：水位缺失与远期水位均恒不到期
        self.assertEqual(full_cadence_due({}, 0), (False, None))
        self.assertEqual(
            full_cadence_due({"last_full_run_at": "2020-01-01T00:00:00+08:00"},
                             0),
            (False, None))

    def test_fixed_now_parameter(self):
        # now 参数显式注入：2026-12-13 → 2026-12-20 恰差 7 个本地日历日
        state = {"last_full_run_at": "2026-12-13T00:00:00+08:00"}
        self.assertEqual(
            full_cadence_due(state, 7,
                             now=datetime(2026, 12, 20, 1, 0, 0)),
            (True, 7))
        self.assertEqual(
            full_cadence_due(state, 7,
                             now=datetime(2026, 12, 19, 23, 0, 0)),
            (False, 6))


# ── 3. 检查点分流（共享收集函数） ─────────────────────────────────


class MagicMockResult:
    run_id = "code-review-1"
    success = True
    inserted = 0
    updated = 0
    resolved = 0
    error = ""


class _CaptureRunner:
    _running_agents = {}

    def __init__(self):
        self.calls = []

    def run_code_review(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        return MagicMockResult()


class _FakeLogger:
    def __init__(self):
        self.records = []

    def info(self, tag, message):
        self.records.append(f"INFO {tag} {message}")

    def warning(self, tag, message):
        self.records.append(f"WARNING {tag} {message}")

    def error(self, tag, message):
        self.records.append(f"ERROR {tag} {message}")

    def has(self, needle: str) -> bool:
        return any(needle in r for r in self.records)


class _SplitHarness:
    """AdminMonitor 替身注入（沿 scope_config _MonitorHarness）。

    与范本的差异：read_code_review_state / save_code_review_state **不**
    mock——到期判定与防重写入走真实状态文件，水位由测试直接落盘。
    """

    def __init__(self, cr_cfg):
        from core.admin_monitor import AdminMonitor

        self.repo = _make_repo()
        self.logger = _FakeLogger()
        self.runner = _CaptureRunner()
        self.mon = AdminMonitor(
            {
                "admin": {
                    "code_review": cr_cfg,
                    "self_review": {"enabled": True, "run_at": "00:00"},
                    "code_review_fix": {"night_quiet_window": "off"},
                }
            },
            None,
            str(self.repo),
            self.logger,
            agent_runner=self.runner,
            code_review_executor=None,
        )
        self._patches = [
            mock.patch(
                "core.code_review.compute_window",
                return_value=(datetime(2026, 12, 20, 2, 0, 0), "self_review")),
            mock.patch(
                "core.code_review.collect_manifest",
                side_effect=self._fake_collect),
        ]
        self._pm = [p.start() for p in self._patches]

    def _fake_collect(self, root, scope="window", window_start=None):
        # 原地 append（测试实例断言 self.h.collect_calls 同一对象）
        self.collect_calls.append((scope, window_start))
        if scope == "full":
            return ["src/a.py", "src/b.py", "src/c.py"]
        return ["src/delta.py"]

    def dispose(self):
        for p in self._patches:
            p.stop()
        shutil.rmtree(str(self.repo), ignore_errors=True)


_ANCHOR_RUN = "code-review-anchor-1"


class TestCheckpointCadenceSplit(unittest.TestCase):
    """_collect_code_review_checkpoint_manifest 到期分流（每日检查点路径）。"""

    def setUp(self):
        self.h = _SplitHarness({
            "enabled": True, "scope": "window", "full_every_days": 7,
        })
        self.collect_calls = []
        self.h.collect_calls = self.collect_calls

    def tearDown(self):
        self.h.dispose()

    def _collect(self, cr_cfg=None):
        return self.h.mon._collect_code_review_checkpoint_manifest(
            cr_cfg or {
                "enabled": True, "scope": "window", "full_every_days": 7,
            })

    def test_first_night_missing_watermark_goes_full(self):
        # 水位缺失（首夜）：全仓收集 + window_start=None + 日志
        # full_cadence_due=true, days_since_full=none
        scope, ws, _kind, manifest = self._collect()
        self.assertEqual(scope, "full")
        self.assertIsNone(ws)
        self.assertEqual(manifest, ["src/a.py", "src/b.py", "src/c.py"])
        self.assertEqual(self.collect_calls, [("full", None)])
        self.assertTrue(self.h.logger.has("full_cadence_due=true"))
        self.assertTrue(self.h.logger.has("days_since_full=none"))

    def test_not_due_window_dispatch_unchanged(self):
        # 未到期（水位 2 天前）：window 收集，日志无 full_cadence_due
        save_code_review_state(
            self.h.repo, None,
            last_full_at=(now_local() - timedelta(days=2)).isoformat())
        scope, ws, _kind, manifest = self._collect()
        self.assertEqual(scope, "window")
        self.assertIsNotNone(ws)
        self.assertEqual(manifest, ["src/delta.py"])
        self.assertEqual(self.collect_calls, [("window", ws)])
        self.assertFalse(self.h.logger.has("full_cadence_due"))

    def test_seven_days_elapsed_goes_full_with_days(self):
        # 差 8 天（≥ 7）：到期改全仓，日志 days_since_full=8
        save_code_review_state(
            self.h.repo, None,
            last_full_at=(now_local() - timedelta(days=8)).isoformat())
        scope, ws, _kind, _manifest = self._collect()
        self.assertEqual(scope, "full")
        self.assertIsNone(ws)
        self.assertTrue(self.h.logger.has("full_cadence_due=true"))
        self.assertTrue(self.h.logger.has("days_since_full=8"))

    def test_scope_full_skips_judgement(self):
        # scope=full 不判定（水位新鲜也不打 full_cadence_due 日志）。
        # window_start 保持 compute_window 值（既有行为——置 None 由
        # worker 侧 review_scope 条件兜底，本函数不重复改写）
        save_code_review_state(
            self.h.repo, None,
            last_full_at=(now_local() - timedelta(days=1)).isoformat())
        scope, ws, _kind, _manifest = self._collect({
            "enabled": True, "scope": "full", "full_every_days": 7,
        })
        self.assertEqual(scope, "full")
        self.assertIsNotNone(ws)
        self.assertFalse(self.h.logger.has("full_cadence_due"))

    def test_zero_disabled_stays_window(self):
        # 0 = 关闭兜底：水位缺失也不改跑全仓
        scope, ws, _kind, manifest = self._collect({
            "enabled": True, "scope": "window", "full_every_days": 0,
        })
        self.assertEqual(scope, "window")
        self.assertIsNotNone(ws)
        self.assertEqual(manifest, ["src/delta.py"])
        self.assertFalse(self.h.logger.has("full_cadence_due"))

    def test_takeover_inherits_due_semantics(self):
        # 早退即时接管（standalone 形态）继承同一到期口径：水位缺失时
        # 接管清单按全仓收集剃余（宁多勿漏），派发 kwargs
        # scope="full" / window_start=None
        write_pending_writeoff(self.h.repo, {
            "run_id": _ANCHOR_RUN,
            "reason": "coverage_gap",
            "gap": {"uncovered": 1, "total": 2, "ratio": 0.5, "files": []},
            "gap_kind": "other",
            "attempts": 0,
            "at": datetime.now(timezone.utc).isoformat(),
        })
        # 锚 run 的 manifest 落盘（剃余按锚链覆盖展开；无产物行 → 剩余=全清单）
        (self.h.repo / ".fenix" / "code-review").mkdir(parents=True,
                                                       exist_ok=True)
        (self.h.repo / ".fenix" / "code-review"
         / f"manifest-{_ANCHOR_RUN}.json").write_text(json.dumps({
             "run_id": _ANCHOR_RUN, "scope": "full",
             "review_kind": "scheduled", "window_start": None,
             "redispatch_of": None,
             "files": ["src/a.py", "src/b.py"],
             "requested_at": datetime.now(timezone.utc).isoformat(),
         }), encoding="utf-8")
        result = self.h.mon._consume_writeoff_anchor(
            reason_hint="early_exit", takeover_t0=time.time())
        self.assertEqual(result["reason"], "writeoff_resume_dispatched")
        self.assertEqual(len(self.h.runner.calls), 1)
        kwargs = self.h.runner.calls[0]["kwargs"]
        self.assertEqual(kwargs["scope"], "full")
        self.assertIsNone(kwargs["window_start"])
        self.assertTrue(self.h.logger.has("full_cadence_due=true"))


# ── 4. 水位推进（run_code_review 收尾单源） ───────────────────────


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finding(file_, i, prefix="全仓兜底发现缺陷"):
    return {
        "file": file_, "category": "correctness",
        "title": f"{prefix} {i}：空引用未判导致收尾崩溃",
        "severity": "major", "description": "d", "suggestion": "s",
        "evidence": "e", "line": 10 + i,
    }


class _WatermarkRunner:
    """最小 runner 替身（沿 writeoff_chain _Runner）：_run_agent 写真实产物。"""

    def __init__(self, proot, run_id, rows, agent_error=None):
        self.project_root = Path(proot)
        self.logger = _FakeLogger()
        self.config = {}
        self._run_id = run_id
        self._rows = list(rows)
        self._agent_error = agent_error
        self.metrics = []

    def _unique_code_review_run_id(self):
        return self._run_id

    def _build_prompt(self, run_id, agent_type, detail=None):
        return "prompt"

    def _get_agent_model_assignment(self, name):
        return None

    def _get_admin_model(self):
        return "test-model"

    def _run_agent(self, prompt, root, run_id, model_override, env_overrides,
                   max_turns=None, spec_name=None, agent_type=None):
        if self._agent_error is not None:
            raise RuntimeError(self._agent_error)
        path = (self.project_root / ".fenix" / "code-review"
                / f"out-{run_id}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in self._rows),
            encoding="utf-8")
        return ("output", 3, "session", {}, None)

    def _extract_usage_info(self, x):
        return {}

    def _accumulate_code_review_tokens(self, run_id, usage):
        return None

    def _read_code_review_out(self, project_root, run_id):
        from core.agent_runner import maintenance_runs

        return maintenance_runs._read_code_review_out(self, project_root, run_id)

    def _log_run_metrics(self, *, run_id, spec_name, agent_type,
                         duration_seconds, turns, usage_info, terminal,
                         provider=None, model=None, latency=None,
                         toolface=None):
        self.metrics.append(dict(run_id=run_id))


FULL_FILES = [f"src/a{i}.py" for i in range(4)]


def _full_rows(run_id_files, with_findings=False):
    rows = []
    for j, f in enumerate(run_id_files):
        rows.append({
            "file": f,
            "findings": [_finding(f, j)] if with_findings else [],
        })
    return rows


class _WatermarkBase(unittest.TestCase):
    def setUp(self):
        self.proot = _make_repo("cr-watermark-")
        (self.proot / ".fenix" / "code-review").mkdir(parents=True,
                                                      exist_ok=True)

    def tearDown(self):
        shutil.rmtree(str(self.proot), ignore_errors=True)

    def _watermark(self):
        return read_code_review_state(self.proot)


class TestWatermarkAdvance(_WatermarkBase):
    """收尾核销解锁判定点单源写水位（tasks.md 4.1 水位推进六态）。"""

    def _run(self, manifest, rows, review_kind="scheduled",
             window_start=None, scope="full", redispatch_of=None,
             agent_error=None, run_id="code-review-wm-1"):
        from core.agent_runner.maintenance_runs import run_code_review

        runner = _WatermarkRunner(self.proot, run_id, rows,
                                  agent_error=agent_error)
        result = run_code_review(
            runner, list(manifest), review_kind=review_kind,
            window_start=window_start, scope=scope,
            redispatch_of=redispatch_of)
        return result, runner

    def test_scheduled_full_complete_writes_watermark(self):
        # scheduled 全仓档（window_start=None）覆盖完整收尾 → 写
        result, runner = self._run(FULL_FILES, _full_rows(FULL_FILES))
        self.assertTrue(result.success)
        wm = self._watermark()
        self.assertIn("last_full_run_at", wm)
        self.assertTrue(runner.logger.has("全仓兜底水位推进"))

    def test_manual_full_writes_watermark(self):
        # manual_full 主 run 覆盖完整 → 写（人工兜底等价重置周期）
        result, runner = self._run(
            FULL_FILES, _full_rows(FULL_FILES, with_findings=True),
            review_kind="manual_full")
        self.assertTrue(result.success)
        self.assertIn("last_full_run_at", self._watermark())

    def test_resume_chain_complete_writes_watermark(self):
        # 早退续审链补齐写：主 run 只覆盖前 2 文件（部分覆盖，锁），续审
        # run（redispatch_of 指回）补齐后 2 文件 → 链累计覆盖完整，续审
        # 收尾（链守卫解锁即写）
        main_files = FULL_FILES[:2]
        main_rows = _full_rows(main_files)
        from core.agent_runner.maintenance_runs import run_code_review

        main_runner = _WatermarkRunner(self.proot, "code-review-wm-main",
                                       main_rows)
        run_code_review(main_runner, list(FULL_FILES),
                        review_kind="scheduled", window_start=None,
                        scope="full")
        self.assertNotIn("last_full_run_at", self._watermark(),
                         "主 run 部分覆盖（缺口锁定）不写水位")
        resume_files = FULL_FILES[2:]
        resume_runner = _WatermarkRunner(self.proot, "code-review-wm-resume",
                                         _full_rows(resume_files))
        result = run_code_review(
            resume_runner, list(resume_files), review_kind="scheduled",
            window_start=None, scope="full",
            redispatch_of="code-review-wm-main")
        self.assertTrue(result.success)
        self.assertIn("last_full_run_at", self._watermark(),
                      "续审链补齐覆盖完整收尾写水位")

    def test_coverage_gap_locked_no_write(self):
        # 覆盖缺口未收敛（锁定）：manifest 4 文件只覆盖 1 → 守卫锁定不写
        result, _runner = self._run(
            FULL_FILES, _full_rows(FULL_FILES[:1]))
        self.assertFalse(result.success)  # 缺口降格 partial
        self.assertNotIn("last_full_run_at", self._watermark())

    def test_error_no_write(self):
        # error 收场：_run_agent 抛异常走抢救分支，绝不写水位
        result, _runner = self._run(
            FULL_FILES, [], agent_error="网关 429 打死 run")
        self.assertFalse(result.success)
        self.assertNotIn("last_full_run_at", self._watermark())

    def test_window_run_no_write(self):
        # window 档 run（window_start 非 None，只增不核销）不经过解锁分支
        result, _runner = self._run(
            ["src/delta.py"], _full_rows(["src/delta.py"]),
            review_kind="scheduled", window_start=datetime(2026, 12, 19, 2, 0),
            scope="window")
        self.assertTrue(result.success)
        self.assertNotIn("last_full_run_at", self._watermark())

    def test_manual_window_no_write(self):
        # manual_window（窗口手动档）同样不写
        result, _runner = self._run(
            ["src/delta.py"], _full_rows(["src/delta.py"]),
            review_kind="manual_window",
            window_start=datetime(2026, 12, 19, 2, 0), scope="window")
        self.assertTrue(result.success)
        self.assertNotIn("last_full_run_at", self._watermark())

    def test_write_keeps_existing_run_date_fields(self):
        # 写水位 MUST NOT 复位既有 last_run_date / last_run_at（合并写）
        save_code_review_state(self.proot, "2026-12-19")
        before = read_code_review_state(self.proot)
        self.assertEqual(before["last_run_date"], "2026-12-19")
        result, _runner = self._run(
            FULL_FILES, _full_rows(FULL_FILES), run_id="code-review-wm-2")
        self.assertTrue(result.success)
        after = self._watermark()
        self.assertIn("last_full_run_at", after)
        # 既有防重字段保留（写水位调用 date_str=None，不复位）
        self.assertEqual(after["last_run_date"], "2026-12-19")
        self.assertEqual(after["last_run_at"], before["last_run_at"])


# ── 5. config_admin 校验 ──────────────────────────────────────────


class TestConfigAdminFullEveryDays(unittest.TestCase):
    def setUp(self):
        self.tmp = _make_repo("cr-config-admin-")
        (self.tmp / ".fenix").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def _write(self, patch):
        from core.dashboard.data import config_admin

        return config_admin.write_config(str(self.tmp), patch)

    def _read_yaml(self):
        import yaml

        return yaml.safe_load(
            (self.tmp / ".fenix" / "config.yaml").read_text(encoding="utf-8"))

    def test_write_config_rejects_invalid(self):
        for bad in (-1, 2.5, True, "7"):
            r = self._write({"code_review": {"full_every_days": bad}})
            self.assertFalse(r.get("ok"), f"{bad!r} 应被前置校验拒绝")
            self.assertIn("full_every_days", r.get("error", ""))

    def test_write_config_accepts_zero_and_positive(self):
        self.assertTrue(self._write(
            {"code_review": {"full_every_days": 0}})["ok"])
        self.assertEqual(
            self._read_yaml()["admin"]["code_review"]["full_every_days"], 0)
        self.assertTrue(self._write(
            {"code_review": {"full_every_days": 3}})["ok"])
        self.assertEqual(
            self._read_yaml()["admin"]["code_review"]["full_every_days"], 3)

    def test_default_echo_via_reader(self):
        # 缺省回显经 get_code_review_config({}) 单源（full_every_days=7）
        from core.dashboard.data import config_admin

        view = config_admin._default_echo_view("project")
        self.assertEqual(view["code_review"]["full_every_days"], 7)

    def test_nested_admin_patch_same_guard(self):
        # 嵌套 admin.code_review（同步用户级设置构造形态）同口径校验
        r = self._write({"admin": {"code_review": {"full_every_days": -1}}})
        self.assertFalse(r.get("ok"))


if __name__ == "__main__":
    unittest.main()
