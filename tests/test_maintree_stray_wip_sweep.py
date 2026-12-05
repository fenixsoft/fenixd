"""evo-add-maintree-stray-wip-sweep 单测（tasks.md 3.1）。

进程内真实 git 仓库夹具覆盖：
- 滞留 tracked 改动宽限耗尽恰发一次告警；重复盘点不重复告警
- mtime 被批量重写而内容不变时 first_seen 不归零（内容指纹计时口径）
- 在飞实现车道命中时不计时不告警（归因复用 identify_wip_occupant 真实现场）
- 改动消失后状态复位；主树锁被占用时本轮放弃
- 每次盘点/告警前后 ``git status --porcelain`` 输出逐字节一致（零触碰）
- admin_monitor 三表登记完备性（防摄取门漏登记回归）
"""

import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.admin_store import AdminStore, SIGNAL
from core.worktree_manager.stray_wip import (
    SIGNAL_TYPE,
    UNTRACKED_ESCALATED_SIGNAL_TYPE,
    UNTRACKED_SIGNAL_TYPE,
    MainTreeStrayWipSweeper,
    grace_minutes,
    untracked_stray_size_threshold_bytes,
    untracked_stray_threshold,
)

# /tmp 可能被外部清扫进程周期性清空（test_code_fix 同款规避）。统一用仓库内
# .history/tmp（gitignored），MUST NOT 改写全局 tempfile.tempdir。
_HISTORY_TMP = Path(__file__).resolve().parent.parent / ".history" / "tmp"
_HISTORY_TMP.mkdir(parents=True, exist_ok=True)


def _mkdtemp(prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix, dir=str(_HISTORY_TMP))


def _git(*args, cwd, check=True):
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=check, capture_output=True, text=True,
    )


def _status(repo) -> str:
    """主树工作区状态原文（零触碰对账基准，逐字节比较）。"""
    return subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(repo), check=True, capture_output=True, text=True,
    ).stdout


class _WmProbe:
    """WorktreeManager 探针壳：混入盘点/归因所需 mixin（真实实现，非替身）。

    sweep 依赖 _main_tree_lock（stash_guard 锁纪律）、_list_dirty_tracked_files
    （tracked-only 口径）与 identify_wip_occupant 及其 helper（mergeback +
    queries mixin，test_mergeback_wip_coordination._IdentifyProbe 同款装配），
    无需完整 WorktreeManager 装配。
    """

    from core.worktree_manager.mergeback import G4MergebackMixin as _G4
    from core.worktree_manager.queries import G8QueryMixin as _G8
    from core.worktree_manager.stash_guard import G6StashGuardMixin as _G6

    class Inner(_G4, _G6, _G8):
        def __init__(self, root):
            self.project_root = Path(root)
            self._main_tree_lock = threading.Lock()

    def __init__(self, root):
        self.impl = self.Inner(root)

    def __getattr__(self, name):
        return getattr(self.impl, name)


def _make_repo(spec: str = "spec-x", ts: int = 1700000000, with_holder=False):
    """主树仓（+ 可选在飞车道 worktree 分支现场）。

    - 主树 `a.tsx` 有未提交修改（散件 WIP）；
    - with_holder=True 时额外建 worktree 目录名 ``impl-<spec>-<ts>``、分支
      ``fenix/<spec>-<ts>``，分支上提交了对 `a.tsx` 的修改（车道分支改动侧，
      与主树散件求交命中）；
    - `b.tsx` 全场无改动（反例对照）。

    Returns: (主树 Path, worktree Path 或 None)
    """
    base = Path(_mkdtemp("stray-scene-"))
    repo = base / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=repo)
    (repo / "a.tsx").write_text("base", encoding="utf-8")
    (repo / "b.tsx").write_text("base", encoding="utf-8")
    # 生产形态对齐：.fenix/ 运行时状态目录（AdminStore 告警落盘处）不入库
    # （主仓 .gitignore 同款），零触碰对账不被框架自身状态目录噪音污染。
    (repo / ".gitignore").write_text(".fenix/\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    wt = None
    if with_holder:
        wt = base / f"impl-{spec}-{ts}"
        branch = f"fenix/{spec}-{ts}"
        _git("worktree", "add", "-b", branch, str(wt), "HEAD", cwd=repo)
        (wt / "a.tsx").write_text("branch change", encoding="utf-8")
        _git("commit", "-aq", "-m", "branch wip", cwd=wt)
    # 主树未提交修改（散件 WIP）
    (repo / "a.tsx").write_text("main wip", encoding="utf-8")
    return repo, wt


def _make_sweeper(repo, grace=30.0, logger=None) -> MainTreeStrayWipSweeper:
    cfg = {"admin": {"maintree_stray_wip_grace_minutes": grace}}
    return MainTreeStrayWipSweeper(
        repo, _WmProbe(repo), config=cfg, logger=logger,
    )


def _stale_alerts(repo) -> list:
    return [
        r
        for r in AdminStore(repo).read_all()
        if r.get("kind") == SIGNAL and r.get("signal_type") == SIGNAL_TYPE
    ]


class _CaptureLogger:
    """盘点器日志通道捕获（_log 以 getattr(logger, level)(channel, msg) 调用）。"""

    def __init__(self):
        self.infos: list = []
        self.warnings: list = []

    def info(self, channel, msg):
        self.infos.append(msg)

    def warning(self, channel, msg):
        self.warnings.append(msg)


def _make_session_repo_fixture():
    """主树仓：近窗提交（作者=本仓配置身份 isess <isess@t>，触碰 a.tsx）+ a.tsx 散件。"""
    repo, _wt = _make_repo()
    subprocess.run(["git", "config", "user.name", "isess"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "isess@t"], cwd=str(repo), check=True, capture_output=True)
    # 近窗提交必须以仓库配置身份落作者（-c 注入会覆盖，归因身份判据失配）
    (repo / "a.tsx").write_text("session committed work", encoding="utf-8")
    subprocess.run(
        ["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-q", "-m", "session work"], cwd=str(repo),
        check=True, capture_output=True,
    )
    # 恢复散件脏态（与 _make_repo 后同内容：a.tsx 主树直改未提交）
    (repo / "a.tsx").write_text("main wip", encoding="utf-8")
    return repo


class TestGraceConfig(unittest.TestCase):
    """宽限配置解析（ConfigLoader 点号键，对齐 code_fix._orphan_grace_minutes）。"""

    def test_default_and_fallbacks(self):
        self.assertEqual(grace_minutes({}), 30.0)
        self.assertEqual(
            grace_minutes({"admin": {"maintree_stray_wip_grace_minutes": 0}}),
            0.0,
        )
        self.assertEqual(
            grace_minutes({"admin": {"maintree_stray_wip_grace_minutes": 45}}),
            45.0,
        )
        # 解析失败/负值/NaN/inf/超一天上限 → 缺省（禁「无限期静默等待」极端）
        for bad in ("x", None, -5, float("nan"), float("inf"), 24 * 60 + 1):
            self.assertEqual(
                grace_minutes({"admin": {"maintree_stray_wip_grace_minutes": bad}}),
                30.0,
                msg=f"bad={bad!r}",
            )


class TestSweepLifecycle(unittest.TestCase):
    """盘点主流程：建档 → 宽限 → 一次性告警 → 复位（真实 git 仓库现场）。"""

    def test_grace_exhausted_alerts_exactly_once(self):
        repo, _ = _make_repo()
        before = _status(repo)
        sw = _make_sweeper(repo, grace=30.0)

        # 宽限内：只建档不告警
        r1 = sw.sweep()
        self.assertEqual(r1["status"], "orphan-timed")
        self.assertEqual(_stale_alerts(repo), [])

        # 宽限耗尽：恰发一次告警
        fp = r1["fingerprint"]
        sw._registry[fp]["first_seen"] = time.time() - 3600
        r2 = sw.sweep()
        self.assertEqual(r2["status"], "alerted")
        alerts = _stale_alerts(repo)
        self.assertEqual(len(alerts), 1)
        rec = alerts[0]
        self.assertEqual(rec["severity"], "major")
        self.assertIsNone(rec["spec"])
        evidence = rec.get("evidence") or ""
        # evidence 含文件清单 / first_seen / 归因证据 / 盲区注记 / 零触碰注记
        self.assertIn("项目名=proj", evidence)
        self.assertIn("first_seen=", evidence)
        self.assertIn("a.tsx", evidence)
        self.assertIn("无主陈旧 WIP", evidence)
        from core.worktree_manager.types import WipOccupantInfo

        self.assertIn(WipOccupantInfo.BLIND_SPOT_NOTE, evidence)
        self.assertIn("未执行 stash/checkout/clean/reset", evidence)
        self.assertIn("git add/commit", rec.get("recommended_action") or "")

        # evo-add-commit-stray-wip-choice 3.3：记录附 choices 快照（发射点
        # 快照，注册表缺键回退不适用于本桶）、recommended_action 带出选项 id
        # evo-recurring-stray-remediation 1.1：桶内追加 untrack_stray_wip 根治项
        choices = rec.get("choices")
        self.assertIsInstance(choices, list)
        self.assertEqual(
            [c.get("id") for c in choices],
            ["commit_stray_wip", "untrack_stray_wip"],
        )
        self.assertFalse(choices[0]["spec_scoped"])
        self.assertIn("commit_stray_wip", rec.get("recommended_action") or "")

        # 重复盘点不重复告警（同指纹一次性去重）
        r3 = sw.sweep()
        self.assertEqual(r3["status"], "orphan-timed")
        self.assertEqual(len(_stale_alerts(repo)), 1)
        # 零触碰：全流程主树状态逐字节一致
        self.assertEqual(_status(repo), before)

    def test_grace_zero_escalates_immediately(self):
        repo, _ = _make_repo()
        sw = _make_sweeper(repo, grace=0.0)
        r = sw.sweep()
        self.assertEqual(r["status"], "alerted")
        self.assertEqual(len(_stale_alerts(repo)), 1)

    def test_mtime_batch_rewrite_keeps_first_seen(self):
        """mtime 被批量重写而内容不变：first_seen 不归零（D1 指纹计时口径）。"""
        repo, _ = _make_repo()
        sw = _make_sweeper(repo, grace=30.0)
        r1 = sw.sweep()
        fp = r1["fingerprint"]
        first_seen = sw._registry[fp]["first_seen"]
        self.assertGreater(first_seen, 0)

        # autostash pop 形态的批量 mtime 重写（纳秒级同刻，内容不变）
        same_ts = time.time() - 12345.678
        for f in ("a.tsx", "b.tsx"):
            os.utime(repo / f, (same_ts, same_ts))
        r2 = sw.sweep()
        self.assertEqual(r2["fingerprint"], fp)
        self.assertEqual(sw._registry[fp]["first_seen"], first_seen)
        self.assertEqual(_stale_alerts(repo), [])

    def test_content_change_new_fingerprint_fresh_timing(self):
        """内容变化 → 新指纹：旧条目清除、新条目重新起算（不沿用旧 first_seen）。"""
        repo, _ = _make_repo()
        sw = _make_sweeper(repo, grace=30.0)
        r1 = sw.sweep()
        old_fp = r1["fingerprint"]
        sw._registry[old_fp]["first_seen"] = time.time() - 3600

        (repo / "a.tsx").write_text("main wip v2", encoding="utf-8")
        r2 = sw.sweep()
        self.assertNotEqual(r2["fingerprint"], old_fp)
        self.assertNotIn(old_fp, sw._registry)
        self.assertEqual(len(sw._registry), 1)
        self.assertGreater(sw._registry[r2["fingerprint"]]["first_seen"], 0)
        # 新条目 fresh 起算（≈本轮盘点时刻），不沿用旧 first_seen
        self.assertGreater(
            sw._registry[r2["fingerprint"]]["first_seen"], time.time() - 60
        )
        self.assertEqual(_stale_alerts(repo), [])

    def test_change_disappears_resets_state(self):
        """改动消失（指纹不再出现）：注册表条目清除，不告警不残留。"""
        repo, _ = _make_repo()
        sw = _make_sweeper(repo, grace=30.0)
        r1 = sw.sweep()
        fp = r1["fingerprint"]
        sw._registry[fp]["first_seen"] = time.time() - 3600

        # 散件被人工提交（测试现场模拟处置；sweep 本身不触碰主树）
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "-m", "manual commit", cwd=repo)
        r2 = sw.sweep()
        self.assertEqual(r2["status"], "clean")
        self.assertEqual(sw._registry, {})
        self.assertEqual(_stale_alerts(repo), [])

    def test_untracked_only_change_not_counted(self):
        """tracked-only 口径：纯 untracked 散件不计入（空集直接返回 clean）。"""
        repo, _ = _make_repo()
        _git("checkout", "-q", "--", "a.tsx", cwd=repo)
        (repo / "build_noise.log").write_text("untracked", encoding="utf-8")
        sw = _make_sweeper(repo, grace=0.0)
        r = sw.sweep()
        self.assertEqual(r["status"], "clean")
        self.assertEqual(sw._registry, {})
        self.assertEqual(_stale_alerts(repo), [])

    def test_main_tree_lock_busy_abandons_round(self):
        """主树锁被占用（merge-back 临界区）：本轮放弃，条目保留交下轮。"""
        repo, _ = _make_repo()
        probe = _WmProbe(repo)
        sw = MainTreeStrayWipSweeper(repo, probe, config=None, logger=None)
        with probe._main_tree_lock:
            self.assertIsNone(sw.sweep())
        self.assertEqual(sw._registry, {})
        self.assertEqual(_stale_alerts(repo), [])
        # 锁释放后下一轮正常建档
        r = sw.sweep()
        self.assertEqual(r["status"], "orphan-timed")
        self.assertEqual(len(sw._registry), 1)


class TestHolderAttribution(unittest.TestCase):
    """在飞实现车道命中：不计时不告警（identify_wip_occupant 真实现场）。"""

    SPEC = "spec-x"
    TS = 1700000000

    def test_holder_hit_no_timing_no_alert(self):
        repo, _wt = _make_repo(spec=self.SPEC, ts=self.TS, with_holder=True)
        run_id = f"impl-{self.SPEC}-{self.TS}-a1"
        sw = _make_sweeper(repo, grace=0.0)
        # grace=0：若无主会立即告警——命中持有者则必须零告警零建档
        r = sw.sweep(running_run_ids=[run_id])
        self.assertEqual(r["status"], "holder")
        self.assertEqual(r["holder_run_ids"], [run_id])
        self.assertEqual(sw._registry, {})
        self.assertEqual(_stale_alerts(repo), [])
        # 重复盘点仍不计时
        r2 = sw.sweep(running_run_ids=[run_id])
        self.assertEqual(r2["status"], "holder")
        self.assertEqual(_stale_alerts(repo), [])

    def test_zero_hit_without_lanes_times_and_alerts(self):
        """同一现场、无在飞车道：零命中 → 按无主走宽限（盲区方向对照）。"""
        repo, _wt = _make_repo(spec=self.SPEC, ts=self.TS, with_holder=True)
        sw = _make_sweeper(repo, grace=0.0)
        r = sw.sweep(running_run_ids=[])
        self.assertEqual(r["status"], "alerted")
        self.assertEqual(len(_stale_alerts(repo)), 1)

    def test_engine_wrapper_supplies_run_ids_and_wm(self):
        """engine 包装方法供 run_ids 与 WorktreeManager 句柄（2.1 接线契约）。

        以未绑定调用最小装配 PMEngine.sweep_maintree_stray_wip：断言包装方法
        把 agent_runner._running_agents 的 run_ids 传入归因、句柄透传盘点器，
        且无 _active_runs 空闲预检（在飞场景仍执行盘点，design D2）。
        """
        from core.pm_engine.engine import PMEngine

        repo, _wt = _make_repo(spec=self.SPEC, ts=self.TS, with_holder=True)
        probe = _WmProbe(repo)

        class _FakeRunner:
            _running_agents = {f"impl-{self.SPEC}-{self.TS}-a1": object()}
            worktree_manager = probe

        class _FakeEngine:
            agent_runner = _FakeRunner()
            project_root = repo
            config = {"admin": {"maintree_stray_wip_grace_minutes": 0.0}}
            logger = None
            _stray_wip_sweeper = None

        fake = _FakeEngine()
        r = PMEngine.sweep_maintree_stray_wip(fake)
        self.assertEqual(r["status"], "holder")
        # 盘点器按 wm 句柄缓存（first_seen 注册表进程内持有）
        self.assertIs(fake._stray_wip_sweeper.worktree_manager, probe)
        # 缓存复用：再次调用不重建（注册表延续）
        sw_first = fake._stray_wip_sweeper
        PMEngine.sweep_maintree_stray_wip(fake)
        self.assertIs(fake._stray_wip_sweeper, sw_first)


class TestZeroTouch(unittest.TestCase):
    """零触碰契约：盘点/告警全程主树状态逐字节一致，无 stash 条目产生。"""

    def test_status_byte_identical_across_full_flow(self):
        repo, _ = _make_repo()
        before = _status(repo)
        stash_before = _git("stash", "list", cwd=repo).stdout
        head_before = _git("rev-parse", "HEAD", cwd=repo).stdout
        sw = _make_sweeper(repo, grace=30.0)

        seen = []
        seen.append(sw.sweep()["status"])
        self.assertEqual(_status(repo), before)
        fp = sw._registry and next(iter(sw._registry))
        sw._registry[fp]["first_seen"] = time.time() - 3600
        seen.append(sw.sweep()["status"])  # 告警轮
        self.assertEqual(_status(repo), before)
        seen.append(sw.sweep()["status"])
        self.assertEqual(_status(repo), before)
        self.assertEqual(seen, ["orphan-timed", "alerted", "orphan-timed"])
        # stash 栈零变化（未 stash）
        self.assertEqual(_git("stash", "list", cwd=repo).stdout, stash_before)
        # HEAD 未动（未 checkout/reset/commit）
        self.assertEqual(_git("rev-parse", "HEAD", cwd=repo).stdout, head_before)


def _make_untracked_repo(names, sizes=None):
    """主树仓：tracked 干净 + names 列出的 untracked 散件（sizes 逐文件字节）。

    evo-stray-untracked-escalation 升级链路现场：a.tsx 已提交无改动，散件
    全部以 untracked 形态在场；.gitignore 兜住 .fenix/（AdminStore 状态目录
    不污染盘点口径）。
    """
    base = Path(_mkdtemp("stray-unesc-"))
    repo = base / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=repo)
    (repo / "a.tsx").write_text("base", encoding="utf-8")
    (repo / ".gitignore").write_text(".fenix/\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    for n in names:
        size = int((sizes or {}).get(n, 32))
        (repo / n).write_text("x" * size, encoding="utf-8")
    return repo


def _make_untracked_sweeper(repo, grace=30.0, threshold=None, size_threshold=None):
    admin = {"maintree_stray_wip_grace_minutes": grace}
    if threshold is not None:
        admin["maintree_untracked_stray_threshold"] = threshold
    if size_threshold is not None:
        admin["maintree_untracked_stray_size_threshold_bytes"] = size_threshold
    return MainTreeStrayWipSweeper(
        repo, _WmProbe(repo), config={"admin": admin}, logger=None,
    )


def _escalation_alerts(repo) -> list:
    """第二档升级信号记录（read_all 倒序 → 最新在前）。"""
    return [
        r
        for r in AdminStore(repo).read_all()
        if r.get("kind") == SIGNAL
        and r.get("signal_type") == UNTRACKED_ESCALATED_SIGNAL_TYPE
    ]


def _untracked_info_alerts(repo) -> list:
    return [
        r
        for r in AdminStore(repo).read_all()
        if r.get("kind") == SIGNAL
        and r.get("signal_type") == UNTRACKED_SIGNAL_TYPE
    ]


class TestUntrackedEscalation(unittest.TestCase):
    """第二档升级链路（evo-stray-untracked-escalation 4.1）：
    24h 触发 / 体积阈值独立触发 / 只升级一次 / info 信号维持一次性。"""

    NAMES = [f"stray_{i}.log" for i in range(6)]

    def test_stale_24h_triggers_escalation_once_info_stays_one_shot(self):
        repo = _make_untracked_repo(self.NAMES)
        before = _status(repo)
        sw = _make_untracked_sweeper(repo, grace=30.0)

        # 第一轮：越过 entry 阈值建档计时，宽限未到不告警；体积随注册表输出
        r1 = sw.sweep()
        u1 = r1["untracked"]
        self.assertEqual(u1["status"], "timed")
        self.assertEqual(_untracked_info_alerts(repo), [])
        self.assertEqual(_escalation_alerts(repo), [])
        fp = u1["fingerprint"]
        entry = sw._untracked_registry[fp]
        self.assertGreater(u1["total_bytes"], 0)
        self.assertEqual(entry["total_bytes"], u1["total_bytes"])
        self.assertEqual(
            entry["sizes_bytes"],
            {n: (repo / n).stat().st_size for n in self.NAMES},
        )

        # 回拨 first_seen 25 小时：一轮内 info 一次性告警 + 24h 路径升级同发
        entry["first_seen"] = time.time() - 25 * 3600
        r2 = sw.sweep()
        self.assertEqual(r2["untracked"]["status"], "escalated")
        info, esc = _untracked_info_alerts(repo), _escalation_alerts(repo)
        self.assertEqual(len(info), 1)   # info 信号仍一次性（未被升级替代）
        self.assertEqual(len(esc), 1)
        rec = esc[0]
        self.assertEqual(rec["severity"], "major")
        self.assertIsNone(rec["spec"])
        evidence = rec.get("evidence") or ""
        self.assertTrue(evidence.startswith("项目名=proj"))
        self.assertIn("体积合计=", evidence)
        self.assertIn("文件清单(6):", evidence)
        self.assertIn("滞留时长≥24小时", evidence)
        # 升级记录附四裁决 choices 快照（发射点快照，注册表单源；
        # evo-untracked-stray-content-claim 1.2 扩容收编认领·登记白名单）
        self.assertEqual(
            [c.get("id") for c in rec.get("choices") or []],
            ["archive_untracked_stray", "ignore_untracked_stray",
             "delete_untracked_stray", "claim_register_untracked_stray"],
        )
        recommended = rec.get("recommended_action") or ""
        for cid in ("archive_untracked_stray", "ignore_untracked_stray",
                    "delete_untracked_stray", "claim_register_untracked_stray"):
            self.assertIn(cid, recommended)
        self.assertIn("24 小时", rec.get("description") or "")
        # 注册表双档标记：escalated_signal_at 落档
        self.assertTrue(sw._untracked_registry[fp].get("escalated_signal_at"))

        # 重复盘点：升级与 info 均不重复（同指纹一次性）
        r3 = sw.sweep()
        self.assertEqual(r3["untracked"]["status"], "timed")
        self.assertEqual(len(_escalation_alerts(repo)), 1)
        self.assertEqual(len(_untracked_info_alerts(repo)), 1)
        # 零触碰：全流程主树状态逐字节一致
        self.assertEqual(_status(repo), before)

    def test_size_threshold_triggers_independent_of_elapsed(self):
        """体积路径独立判定：elapsed≈0（未达 24h、宽限未到、info 未发）时
        体积超阈值即升级——MUST NOT 被 24h 门控（spec 验收场景 2）。"""
        repo = _make_untracked_repo(
            ["big_dump.bin", "big_dump2.bin", "small.log"],
            sizes={"big_dump.bin": 2048, "big_dump2.bin": 2048, "small.log": 8},
        )
        sw = _make_untracked_sweeper(
            repo, grace=30.0, threshold=2, size_threshold=1024,
        )
        r = sw.sweep()
        u = r["untracked"]
        # 首轮即升级：elapsed ≈ 0 < 24h，体积路径未被滞留时长门控
        self.assertEqual(u["status"], "escalated")
        self.assertLess(u["elapsed_minutes"], 60)
        self.assertEqual(u["total_bytes"], 2048 + 2048 + 8)
        self.assertEqual(u["size_threshold_bytes"], 1024)
        esc = _escalation_alerts(repo)
        self.assertEqual(len(esc), 1)
        self.assertIn("集合体积≥1024字节", esc[0].get("evidence") or "")
        # info 信号未发（宽限未到）——升级不以 info 告警为前置
        self.assertEqual(_untracked_info_alerts(repo), [])
        # 只升级一次
        r2 = sw.sweep()
        self.assertEqual(r2["untracked"]["status"], "timed")
        self.assertEqual(len(_escalation_alerts(repo)), 1)

    def test_fingerprint_disappearance_resets_escalation(self):
        """指纹消失复位：同一集合再现视为新滞留集合，可再次升级。"""
        repo = _make_untracked_repo(self.NAMES)
        sw = _make_untracked_sweeper(repo, grace=30.0)
        r1 = sw.sweep()
        sw._untracked_registry[r1["untracked"]["fingerprint"]]["first_seen"] -= 25 * 3600
        self.assertEqual(sw.sweep()["untracked"]["status"], "escalated")
        self.assertEqual(len(_escalation_alerts(repo)), 1)
        # 散件全部消失 → 注册表复位
        for n in self.NAMES:
            (repo / n).unlink()
        r2 = sw.sweep()
        self.assertNotIn("untracked", r2)
        self.assertEqual(sw._untracked_registry, {})
        # 再现 → 新集合重新起算并可再升级（旧 escalated_signal_at 不拖新集合）
        for n in self.NAMES:
            (repo / n).write_text("y" * 32, encoding="utf-8")
        r3 = sw.sweep()
        fp3 = r3["untracked"]["fingerprint"]
        sw._untracked_registry[fp3]["first_seen"] -= 25 * 3600
        r4 = sw.sweep()
        self.assertEqual(r4["untracked"]["status"], "escalated")
        self.assertEqual(len(_escalation_alerts(repo)), 2)

    def test_below_threshold_set_neither_alerts_nor_escalates(self):
        """entry 阈值之下：降噪闸门兜底——不 info 告警也不升级（成本 containment）。"""
        repo = _make_untracked_repo(["a.log", "b.log"])
        sw = _make_untracked_sweeper(repo, grace=0.0, size_threshold=1)
        r = sw.sweep()
        self.assertEqual(r["untracked"]["status"], "below-threshold")
        self.assertEqual(_untracked_info_alerts(repo), [])
        self.assertEqual(_escalation_alerts(repo), [])


class TestEscalationSizeThresholdConfig(unittest.TestCase):
    """体积阈值配置解析（ConfigLoader 点号键，守卫回退对齐 entry 阈值范式）。"""

    def test_default_and_fallbacks(self):
        self.assertEqual(untracked_stray_size_threshold_bytes({}), 524288000)
        self.assertEqual(untracked_stray_size_threshold_bytes(None), 524288000)
        for bad in (0, -1, "abc", None, float("inf"), float("nan"), 0.5):
            self.assertEqual(
                untracked_stray_size_threshold_bytes(
                    {"admin": {"maintree_untracked_stray_size_threshold_bytes": bad}}
                ),
                524288000,
                msg=f"bad={bad!r}",
            )

    def test_valid_values(self):
        self.assertEqual(
            untracked_stray_size_threshold_bytes(
                {"admin": {"maintree_untracked_stray_size_threshold_bytes": 1024}}
            ),
            1024,
        )
        self.assertEqual(
            untracked_stray_size_threshold_bytes(
                {"admin": {"maintree_untracked_stray_size_threshold_bytes": "2048"}}
            ),
            2048,
        )

    def test_entry_threshold_reader_unchanged(self):
        """既有 entry 阈值读取器不回归（升级建设不改动 info 降噪口径）。"""
        self.assertEqual(untracked_stray_threshold({}), 5)


class _MonitorSMStub:
    """AdminMonitor 测试用最小 StateMachine 替身（test_inconclusive_loop
    _MonitorSM 同款：read_one 返回 status 条目）。"""

    def __init__(self, statuses=None):
        self._statuses = statuses or {}

    def read_one(self, spec):
        return {"status": self._statuses.get(spec, "")}


class _IngestStoreStub:
    """AdminStore 轻量替身：记录 append/mark_escalated 调用（摄取测试用）。"""

    def __init__(self, records):
        self.records = [dict(r, id=f"rec-{i}") for i, r in enumerate(records)]
        self.escalated = []

    def read_all(self):
        return [dict(r) for r in self.records]

    def mark_escalated(self, alert_id):
        self.escalated.append(alert_id)
        for r in self.records:
            if r.get("id") == alert_id:
                r["escalated"] = True
                return True
        return False


class _FakeMonitorLogger:
    def info(self, tag, msg, extra=None):
        pass

    def warning(self, tag, msg, extra=None):
        pass


class TestAdminMonitorRegistration(unittest.TestCase):
    """三表登记完备性（防摄取门漏登记回归：漏 STORED_SIGNAL_TYPES 则落空）。"""

    def test_three_tables_registered(self):
        from core.admin_monitor import (
            SIGNAL_RECOMMENDATION,
            SIGNAL_SEVERITY,
            STORED_SIGNAL_TYPES,
        )

        self.assertIn(SIGNAL_TYPE, SIGNAL_SEVERITY)
        self.assertEqual(SIGNAL_SEVERITY[SIGNAL_TYPE], "major")
        self.assertIn(SIGNAL_TYPE, SIGNAL_RECOMMENDATION)
        self.assertTrue(SIGNAL_RECOMMENDATION[SIGNAL_TYPE].strip())
        self.assertIn(SIGNAL_TYPE, STORED_SIGNAL_TYPES)
        # 姊妹信号同族对账：同为「无主陈旧 WIP 宽限耗尽」人工告警族
        self.assertEqual(
            SIGNAL_SEVERITY[SIGNAL_TYPE],
            SIGNAL_SEVERITY["mergeback_wip_orphan_stuck"],
        )
        # evo-stray-untracked-escalation 2.1：第二档升级信号三表同步——
        # severity major、处置指引非空、STORED_SIGNAL_TYPES 收录接入自动唤起
        self.assertEqual(
            SIGNAL_SEVERITY[UNTRACKED_ESCALATED_SIGNAL_TYPE], "major",
        )
        self.assertTrue(
            SIGNAL_RECOMMENDATION[UNTRACKED_ESCALATED_SIGNAL_TYPE].strip(),
        )
        self.assertIn(UNTRACKED_ESCALATED_SIGNAL_TYPE, STORED_SIGNAL_TYPES)
        # 姊妹 info 信号维持两表登记、不收录（降噪裁定不因升级建设破防）
        self.assertEqual(SIGNAL_SEVERITY[UNTRACKED_SIGNAL_TYPE], "info")
        self.assertNotIn(UNTRACKED_SIGNAL_TYPE, STORED_SIGNAL_TYPES)

    def test_alert_record_ingestible_shape(self):
        """落盘记录满足摄取门前提：kind=SIGNAL、signal_type 收录、证据带项目名。"""
        repo, _ = _make_repo()
        _make_sweeper(repo, grace=0.0).sweep()
        recs = _stale_alerts(repo)
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual(rec["signal_type"], SIGNAL_TYPE)
        # evidence 以「项目名=」开头（admin_monitor._detect_family_explosion
        # 无 spec 形态按该字段解析，未解析出 spec 的记录会被丢弃）
        self.assertTrue((rec.get("evidence") or "").startswith("项目名="))
        from core.admin_store import evidence_project

        self.assertEqual(evidence_project(rec["evidence"]), "proj")

    def test_escalation_alert_ingestible_shape(self):
        """升级记录满足摄取门前提：kind=SIGNAL、证据带项目名、清单段可解析。"""
        names = [f"stray_{i}.log" for i in range(6)]
        repo = _make_untracked_repo(names)
        sw = _make_untracked_sweeper(repo, grace=30.0)
        r = sw.sweep()
        sw._untracked_registry[r["untracked"]["fingerprint"]]["first_seen"] -= 25 * 3600
        sw.sweep()
        esc = _escalation_alerts(repo)
        self.assertEqual(len(esc), 1)
        rec = esc[0]
        self.assertEqual(rec["signal_type"], UNTRACKED_ESCALATED_SIGNAL_TYPE)
        self.assertEqual(rec["severity"], "major")
        self.assertTrue((rec.get("evidence") or "").startswith("项目名="))
        from core.admin_store import evidence_project
        from core.dashboard.data.admin_actions import parse_stray_wip_manifest

        self.assertEqual(evidence_project(rec["evidence"]), "proj")
        # 清单段解析兼容（认领执行器清单单源，parse_stray_wip_manifest 复用）
        self.assertEqual(parse_stray_wip_manifest(rec["evidence"]), names)

    def test_escalation_ingestion_resolves_project_and_invokes(self):
        """摄取唤起端到端（design 风险条目回归）：项目名解析清单漏加新类型
        → spec=None 记录被丢弃、唤起静默落空。升级记录（spec=None，evidence
        带「项目名=」）须被 _detect_family_explosion 摄取、解析出项目名并
        唤起 Administrator 恰一次。"""
        from unittest import mock

        from core.admin_monitor import AdminMonitor

        store = _IngestStoreStub([
            {
                "kind": SIGNAL,
                "signal_type": UNTRACKED_ESCALATED_SIGNAL_TYPE,
                "spec": None,
                "severity": "major",
                "description": "主树 untracked 散件滞留升级",
                "evidence": (
                    "项目名=proj; first_seen=2026-10-07T00:00:00Z; "
                    "文件清单(1): a.log; 升级触发: 滞留时长≥24小时"
                ),
                "recommended_action": "认领处置",
            }
        ])
        mon = AdminMonitor(
            {}, _MonitorSMStub({}), Path(_mkdtemp("stray-mon-")),
            _FakeMonitorLogger(),
            store=store, agent_runner=mock.MagicMock(),
        )
        with mock.patch.object(
            mon, "_invoke_administrator", return_value=None,
        ) as invoke:
            raw = mon._detect_family_explosion()
        self.assertEqual(len(raw), 1, "升级记录应被摄取（项目名解析出 spec）")
        self.assertEqual(raw[0]["signal_type"], UNTRACKED_ESCALATED_SIGNAL_TYPE)
        self.assertEqual(raw[0]["spec"], "proj")
        self.assertEqual(len(store.escalated), 1)
        self.assertEqual(invoke.call_count, 1)
        # 二次摄取不重复（已 escalated）
        self.assertEqual(mon._detect_family_explosion(), [])


class TestSessionAttributionDowngrade(unittest.TestCase):
    """会话归因散件盘点侧降级（evo-add-maintree-interactive-session-attribution 3.2）。

    活会话归因命中 → 不发 major 告警、info 留痕（status=session-attributed）；
    配置 keep 回退（或非法值守卫）→ 视同零命中仍发 major（现状行为）。
    """

    def _make_session_repo(self):
        return _make_session_repo_fixture()

    def _sweeper(self, repo, grace=30.0, action=None):
        admin = {"maintree_stray_wip_grace_minutes": grace}
        if action is not None:
            admin["maintree_session_attribution_action"] = action
        return MainTreeStrayWipSweeper(
            repo, _WmProbe(repo), config={"admin": admin}, logger=None,
        )

    def test_session_hit_no_major_info_trace_only(self):
        """活会话归因命中：不发 major 告警，info 留痕（grace=0 反证零告警）。"""
        repo = self._make_session_repo()
        before = _status(repo)
        sw = self._sweeper(repo, grace=0.0)
        r = sw.sweep()
        self.assertEqual(r["status"], "session-attributed")
        self.assertEqual(_stale_alerts(repo), [])
        # 计时/复位与在飞车道命中分支同型：pop 计时条目、指纹消失即复位
        self.assertEqual(sw._registry, {})
        self.assertEqual(_status(repo), before)

    def test_keep_fallback_still_alerts_major(self):
        """配置 keep 回退：会话归因视同零命中，仍按现状发 major 告警。"""
        repo = self._make_session_repo()
        sw = self._sweeper(repo, grace=0.0, action="keep")
        self.assertEqual(sw.sweep()["status"], "alerted")
        alerts = _stale_alerts(repo)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["severity"], "major")
        # evidence 仍透传 describe() 会话线索（回退不吞线索）
        self.assertIn("主树活交互会话", alerts[0].get("evidence") or "")

    def test_invalid_action_guard_falls_back_to_keep(self):
        """非法配置值守卫回退 keep：配置事故 MUST NOT 静默吞 major。"""
        repo = self._make_session_repo()
        sw = self._sweeper(repo, grace=0.0, action="bogus")
        self.assertEqual(sw.sweep()["status"], "alerted")
        self.assertEqual(len(_stale_alerts(repo)), 1)


class TestSessionAttributionLogDedup(unittest.TestCase):
    """会话归因留痕去重（evo-maintree-stray-attribution-log-dedup 2.1）。

    三态留痕状态机：首次/状态变化落全量行、稳定期小时聚合行、解除闭环。
    60 分钟窗口用 ``_attr_last_log_ts`` 回拨注入（进程内内存态，免真实等待）。
    """

    def _sweeper(self, repo, grace=30.0):
        logger = _CaptureLogger()
        sw = MainTreeStrayWipSweeper(
            repo,
            _WmProbe(repo),
            config={"admin": {"maintree_stray_wip_grace_minutes": grace}},
            logger=logger,
        )
        return sw, logger

    @staticmethod
    def _attribution_lines(log):
        return [m for m in log.infos if "归因到主树活交互会话" in m]

    @staticmethod
    def _release_lines(log):
        return [m for m in log.infos if "会话归因解除" in m]

    def test_stable_attribution_logs_once_then_silent(self):
        """同文件同占用者连续多轮盘点仅首轮 1 条留痕（R1）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        for _ in range(3):
            self.assertEqual(sw.sweep()["status"], "session-attributed")
        self.assertEqual(len(self._attribution_lines(log)), 1)

    def test_hour_window_emits_single_aggregate_with_count(self):
        """跨 60 分钟窗口后恰 1 条聚合行且含正确重复计数，随后窗口重置（R2）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        sw.sweep()  # 首轮全量行
        sw.sweep()  # 稳定轮：静默计数（count=1）
        sw._attr_last_log_ts -= 3600  # 回拨跨窗（内存态注入，免真实等待）
        sw.sweep()  # 聚合行：N=2（自上次留痕起含本轮的归因观测轮数）
        agg = [m for m in log.infos if "重复归因" in m]
        self.assertEqual(len(agg), 1)
        self.assertIn("近 1h 重复归因 2 次", agg[0])
        self.assertIn("a.tsx", agg[0])
        # 窗口重置：随后稳定轮无任何新增行
        marked = len(log.infos)
        sw.sweep()
        self.assertEqual(len(log.infos), marked)

    def test_file_set_change_logs_new_full_line(self):
        """文件集变化（散件增员）触发一条新全量行（R1 状态变化）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        sw.sweep()
        (repo / "b.tsx").write_text("more wip", encoding="utf-8")
        self.assertEqual(sw.sweep()["status"], "session-attributed")
        full = self._attribution_lines(log)
        self.assertEqual(len(full), 2)
        self.assertIn("b.tsx", full[1])

    def test_occupier_change_logs_new_full_line(self):
        """占用者会话标识变化触发一条新全量行（R1 状态变化，归因保持）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        sw.sweep()
        # 仅改 email：name 不变仍与近窗提交作者匹配（任一字段相等即算），
        # 归因保持而 identity（占用者会话标识）变化
        subprocess.run(
            ["git", "config", "user.email", "isess2@t"],
            cwd=str(repo), check=True, capture_output=True,
        )
        self.assertEqual(sw.sweep()["status"], "session-attributed")
        self.assertEqual(len(self._attribution_lines(log)), 2)

    def test_release_on_files_disappeared_no_repeat(self):
        """归因解除（文件消失）：clean 轮恰 1 条解除行，且不逐轮重复（R3）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        sw.sweep()
        self.assertEqual(len(self._attribution_lines(log)), 1)
        subprocess.run(
            ["git", "checkout", "--", "a.tsx"],
            cwd=str(repo), check=True, capture_output=True,
        )
        self.assertEqual(sw.sweep()["status"], "clean")
        self.assertEqual(len(self._release_lines(log)), 1)
        marked = len(log.infos)
        sw.sweep()
        self.assertEqual(len(log.infos), marked)  # 解除行不逐轮重写

    def test_release_on_occupier_cleared_then_reattribute(self):
        """占用者清空触发解除行；解除后同会话再归因落新全量行（R3 闭环）。"""
        repo = _make_session_repo_fixture()
        sw, log = self._sweeper(repo)
        sw.sweep()
        # 占用者清空：name/email 全改，无任何近窗提交匹配 → 零命中走无主宽限
        subprocess.run(["git", "config", "user.name", "other"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "other@t"], cwd=str(repo), check=True, capture_output=True)
        self.assertEqual(sw.sweep()["status"], "orphan-timed")
        self.assertEqual(len(self._release_lines(log)), 1)
        # 解除后恢复原身份：键与解除前同值，仍必须落新全量行（不得被抑制吞掉）
        subprocess.run(["git", "config", "user.name", "isess"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "isess@t"], cwd=str(repo), check=True, capture_output=True)
        self.assertEqual(sw.sweep()["status"], "session-attributed")
        self.assertEqual(len(self._attribution_lines(log)), 2)


class TestClaimDetectionZeroRegression(unittest.TestCase):
    """evo-add-stray-wip-claim-reconcile 3.3：既有 sweep 零回归。

    认领核销探测是纯消费端增量：处置侧协议（零触碰、升级节奏、同指纹
    一次性）、指纹归一、registry 复位、sweep 返回值契约逐位不变。
    """

    def _craft_pending_claim(self, repo, files) -> dict:
        from datetime import datetime, timedelta, timezone

        rec = AdminStore(repo).append(
            {
                "kind": SIGNAL,
                "signal_type": SIGNAL_TYPE,
                "severity": "major",
                "spec": None,
                "escalated": True,
                "created": (
                    datetime.now(timezone.utc) - timedelta(hours=1)
                ).isoformat(),
                "description": "悬置升级条目（测试）",
                "evidence": (
                    f"项目名=proj; 文件清单({len(files)}): "
                    f"{', '.join(files)}; 归因证据: 测试"
                ),
                "fingerprint_files": list(files),
                "source": "maintree-stray-wip-sweep",
            }
        )
        assert rec is not None
        return rec

    def _family_records(self, repo) -> list:
        return [
            r for r in AdminStore(repo).read_all()
            if r.get("signal_type") == SIGNAL_TYPE
        ]

    def test_disposal_protocol_unchanged_with_pending_claim(self):
        """悬置条目在场且指纹仍脏：零触碰 + 升级节奏 + 同指纹一次性不变。"""
        repo, _ = _make_repo()  # a.tsx 脏（既有夹具默认形态）
        pending = self._craft_pending_claim(repo, ["a.tsx"])
        before_status = _status(repo)
        sw = _make_sweeper(repo, grace=0.0)
        self.assertEqual(sw.sweep()["status"], "alerted")
        # 零触碰：盘点前后 git status 逐字节一致（零触碰契约不因探测增量漂移）。
        self.assertEqual(_status(repo), before_status)
        # 升级节奏照旧：本轮照常发射新 major 告警（消费端增量不减升级发生）。
        recs = self._family_records(repo)
        self.assertEqual(len(recs), 2)  # 悬置条目 + 本轮新告警
        new_alert = next(r for r in recs if r["id"] != pending["id"])
        self.assertFalse(new_alert.get("handled"))
        self.assertIn("文件清单(1): a.tsx", new_alert.get("evidence") or "")
        # 指纹归一不变：evidence 指纹段保持 16 位十六进制短指纹形态。
        self.assertRegex(new_alert.get("evidence") or "", r"指纹=[0-9a-f]{16}")
        # 悬置条目仍脏（指纹集 ∩ 当刻脏集非空）→ 不核销。
        pending_after = next(
            r for r in self._family_records(repo) if r["id"] == pending["id"]
        )
        self.assertFalse(pending_after.get("handled"))
        # 同指纹一次性：重复盘点不重复告警。
        self.assertEqual(sw.sweep()["status"], "orphan-timed")
        self.assertEqual(len(self._family_records(repo)), 2)

    def test_claim_resolution_keeps_result_contract_and_registry_reset(self):
        """核销轮：sweep 返回值契约不变（clean 三键形态）+ registry 复位。"""
        repo, _ = _make_repo()
        pending = self._craft_pending_claim(repo, ["a.tsx"])
        subprocess.run(
            ["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-q", "-m", "human claim a.tsx"],
            cwd=str(repo), check=True, capture_output=True,
        )
        sw = _make_sweeper(repo, grace=0.0)
        result = sw.sweep()
        # 返回值契约逐位不变：tracked 空集轮仍是既有 clean 形态（tracked
        # 三键 + 既有白名单流附加键，探测增量不新增结果键、不改既有键）。
        self.assertEqual(
            result,
            {
                "status": "clean",
                "files": [],
                "fingerprint": "",
                "whitelist_untracked": {"status": "clean", "files": [],
                                        "count": 0},
            },
        )
        # 核销写回照常（插桩在空集早退之前的红线由本断言背书）。
        pending_after = next(
            r for r in self._family_records(repo) if r["id"] == pending["id"]
        )
        self.assertTrue(pending_after.get("handled"))
        self.assertEqual(pending_after.get("handled_by"), "auto-resolve-claim")
        # registry 复位行为不变：改动消失后计时条目清空（不残留）。
        self.assertEqual(sw._registry, {})


if __name__ == "__main__":
    unittest.main()
