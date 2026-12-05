"""evo-stray-escalation-claim-closeout 单测（tasks.md 2.1）。

进程内真实 git 仓库夹具（test_stray_wip_claim_reconcile 同款脚手架）覆盖
五类用例 + store 写回守卫 + 回提取缓存语义：
- 文件集全部入库即核销并回填 SHA（handled_by=auto-resolve-claim-escalation、
  resolve_note 附认领提交 SHA 与「标的物已消解」注记）
- 部分入库不核销且升级节奏不变（记录逐位保留）
- evidence 回提取失败保守跳过（条目保留原状）
- 孤儿处置组升级（无文件集）不受影响（fail-closed 人工出口零变化）
- 已 handled 条目（人工处置在先）不覆写
- store 层白名单守卫：仅 kind=ESCALATION、本族、未 handled 可经
  auto_resolve_claim_escalation 写回
- 回提取缓存：成功按条目 id 缓存、失败不缓存；缓存只冻结文件集提取、
  覆盖判定每轮新鲜（缓存不冻结核销时机）
"""

import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.admin_store import (
    CLAIM_RESOLVE_ESCALATION_BY,
    ESCALATION,
    SIGNAL,
    AdminStore,
)
from core.worktree_manager.stray_wip import (
    SIGNAL_TYPE,
    MainTreeStrayWipSweeper,
)

# /tmp 可能被外部清扫进程周期性清空（test_stray_wip_claim_reconcile 同款
# 规避）。统一用仓库内 .history/tmp（gitignored），MUST NOT 改写全局
# tempfile.tempdir。
_HISTORY_TMP = Path(__file__).resolve().parent.parent / ".history" / "tmp"
_HISTORY_TMP.mkdir(parents=True, exist_ok=True)


def _mkdtemp(prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix, dir=str(_HISTORY_TMP))


def _git(*args, cwd, check=True):
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=check, capture_output=True, text=True,
    )


def _make_repo(n=4):
    """主树仓：f1..fN 已入库基线 + .fenix/ 忽略（AdminStore 落盘处）。"""
    repo = Path(_mkdtemp("stray-esc-closeout-")) / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=repo)
    for i in range(1, n + 1):
        (repo / f"f{i}.tsx").write_text("base", encoding="utf-8")
    (repo / ".gitignore").write_text(".fenix/\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def _dirty(repo, files):
    """把 files 置为 tracked 未提交改动（散件 WIP 形态）。"""
    for f in files:
        (repo / f).write_text(f"wip {f}", encoding="utf-8")


def _commit(repo, files, msg):
    _git("add", "--", *files, cwd=repo)
    _git("commit", "-q", "-m", msg, cwd=repo)
    return _git("log", "-1", "--format=%H", "--", *files, cwd=repo).stdout.strip()


def _make_sweeper(repo) -> MainTreeStrayWipSweeper:
    cfg = {"admin": {"maintree_stray_wip_grace_minutes": 0.0}}
    from tests.test_maintree_stray_wip_sweep import _WmProbe

    return MainTreeStrayWipSweeper(repo, _WmProbe(repo), config=cfg)


def _craft_escalation(repo, files=None, *, evidence_manifest=True,
                      structured=False, handled=False, handled_by=None,
                      signal_type=SIGNAL_TYPE, hours_ago=1.0) -> dict:
    """手工落一条悬置升级条目（基线 created=hours_ago 前）。

    升级条目生产形态无结构化指纹字段，文件集只在 evidence「文件清单(N):」
    段（structured=True 额外携带结构化字段，验双形态均参与探测）；
    files=None 即孤儿处置组升级形态（evidence 无文件清单）。
    """
    store = AdminStore(repo)
    manifest = (
        f"文件清单({len(files)}): {', '.join(files)}; "
        if files and evidence_manifest
        else ""
    )
    payload = {
        "kind": ESCALATION,
        "signal_type": signal_type,
        "severity": "major",
        "spec": None,
        "created": (
            datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        ).isoformat(),
        "description": "测试悬置升级条目",
        "evidence": f"项目名=proj; first_seen=x; {manifest}归因证据: 测试",
        "source": "maintree-stray-wip-sweep",
    }
    if files is not None and structured:
        payload["fingerprint_files"] = list(files)
    if handled:
        payload["handled"] = True
        payload["handled_by"] = handled_by or "human"
        payload["handled_at"] = "2026-01-01T00:00:00+00:00"
        payload["resolve_note"] = "人工已处置"
    rec = store.append(payload)
    assert rec is not None
    return rec


def _read_record(repo, alert_id) -> dict:
    for rec in AdminStore(repo).read_all():
        if rec.get("id") == alert_id:
            return rec
    raise AssertionError(f"record {alert_id} not found")


class TestEscalationClaimResolve(unittest.TestCase):
    """正向核销：文件集全部入库 + 集合 clean → 收口并回填认领提交 SHA。"""

    def test_full_claim_resolves_with_sha(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        # 人工以提交认领全部指纹文件 → 工作区全 clean（tracked 空集形态：
        # 空集早退不得吞掉升级条目判定，与 signal 扫描段同款插桩红线）。
        sha = _commit(repo, ["f1.tsx", "f2.tsx"], "human claim wave")
        result = _make_sweeper(repo).sweep()
        self.assertEqual(result["status"], "clean")
        rec2 = _read_record(repo, rec["id"])
        self.assertTrue(rec2.get("handled"))
        self.assertEqual(rec2.get("handled_by"), CLAIM_RESOLVE_ESCALATION_BY)
        self.assertTrue(rec2.get("handled_at"))
        note = rec2.get("resolve_note") or ""
        self.assertIn(sha, note)
        self.assertIn("标的物已消解", note)
        self.assertIn(
            "人工已以提交认领主树直改形态，请确认是否仍需建立 worktree 车道",
            note,
        )

    def test_multi_wave_claim_resolves_with_latest_sha(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        _commit(repo, ["f1.tsx"], "human claim wave 1")
        _make_sweeper(repo).sweep()
        self.assertFalse(_read_record(repo, rec["id"]).get("handled"))
        sha_b = _commit(repo, ["f2.tsx"], "human claim wave 2")
        _make_sweeper(repo).sweep()
        rec2 = _read_record(repo, rec["id"])
        self.assertTrue(rec2.get("handled"))
        note = rec2.get("resolve_note") or ""
        self.assertIn(sha_b, note)

    def test_structured_field_escalation_also_resolves(self):
        """结构化字段形态的升级条目（防御未来生产形态）同走本探测。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx"], structured=True)
        self.assertIsNotNone(rec.get("fingerprint_files"))
        _commit(repo, ["f1.tsx"], "human claim structured")
        _make_sweeper(repo).sweep()
        rec2 = _read_record(repo, rec["id"])
        self.assertTrue(rec2.get("handled"))
        self.assertEqual(rec2.get("handled_by"), CLAIM_RESOLVE_ESCALATION_BY)

    def test_claim_before_record_creation_stays_suspended(self):
        """边缘形态（design 边界）：认领提交早于升级条目创建 → 保守悬置。

        升级链在提交后才成条时，覆盖判定基线取条目自身 created——基线前
        提交不算覆盖，行为等于现状（继续悬置），不以放宽基线换取覆盖面。
        """
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        _commit(repo, ["f1.tsx"], "claim before escalation exists")
        rec = _craft_escalation(repo, ["f1.tsx"], hours_ago=0.0)
        _make_sweeper(repo).sweep()
        rec2 = _read_record(repo, rec["id"])
        self.assertFalse(rec2.get("handled"))
        self.assertIsNone(rec2.get("resolve_note"))

    def test_mixed_signal_and_escalation_both_resolved(self):
        """同轮同族 signal 与 escalation 各走各的写回署名。"""
        from core.admin_store import CLAIM_RESOLVE_BY

        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        store = AdminStore(repo)
        sig = store.append(
            {
                "kind": SIGNAL,
                "signal_type": SIGNAL_TYPE,
                "severity": "major",
                "spec": None,
                "escalated": True,
                "created": (
                    datetime.now(timezone.utc) - timedelta(hours=1)
                ).isoformat(),
                "description": "底层信号条目",
                "evidence": "项目名=proj; 文件清单(2): f1.tsx, f2.tsx",
                "fingerprint_files": ["f1.tsx", "f2.tsx"],
                "source": "test",
            }
        )
        esc = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        _commit(repo, ["f1.tsx", "f2.tsx"], "human claim both")
        _make_sweeper(repo).sweep()
        sig2 = _read_record(repo, sig["id"])
        esc2 = _read_record(repo, esc["id"])
        self.assertEqual(sig2.get("handled_by"), CLAIM_RESOLVE_BY)
        self.assertEqual(esc2.get("handled_by"), CLAIM_RESOLVE_ESCALATION_BY)


class TestEscalationConservative(unittest.TestCase):
    """保守反例：部分入库/仍脏/回提取失败/非本族逐位保留零核销。"""

    def _assert_record_untouched(self, repo, rec_before):
        rec2 = _read_record(repo, rec_before["id"])
        # 逐位保留：整条记录零字段变化（handled 族不写、升级节奏/描述/
        # evidence/created 全不变），升级节奏与人工队列可见性不变。
        self.assertEqual(rec2, rec_before)
        self.assertFalse(rec2.get("handled"))

    def test_partial_coverage_keeps_entry(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        _commit(repo, ["f1.tsx"], "partial claim")
        _make_sweeper(repo).sweep()
        self._assert_record_untouched(repo, rec)

    def test_fully_covered_but_dirty_keeps_entry(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        _commit(repo, ["f1.tsx", "f2.tsx"], "claim all")
        # 全覆盖之后集合内又出现新脏改动 → 仍脏不核销（防半处置假闭环）。
        (repo / "f2.tsx").write_text("wip again", encoding="utf-8")
        _make_sweeper(repo).sweep()
        self._assert_record_untouched(repo, rec)

    def test_extraction_failure_keeps_entry(self):
        """回提取失败（evidence 无清单段）保守跳过，失败不进缓存。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx"], evidence_manifest=False)
        _commit(repo, ["f1.tsx"], "claim f1")
        sweeper = _make_sweeper(repo)
        sweeper.sweep()
        self._assert_record_untouched(repo, rec)
        self.assertNotIn(rec["id"], sweeper._escalation_claim_files_cache)

    def test_orphan_group_escalation_unaffected(self):
        """孤儿处置组升级（evidence 无文件集）不受影响：fail-closed 出口。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        rec = _craft_escalation(repo, files=None)
        _commit(repo, ["f1.tsx"], "claim f1")
        sweeper = _make_sweeper(repo)
        sweeper.sweep()
        self._assert_record_untouched(repo, rec)
        # 回提取自然失败 → 不进缓存（evidence 修订后下轮可重试）。
        self.assertNotIn(rec["id"], sweeper._escalation_claim_files_cache)

    def test_non_family_escalation_untouched(self):
        """白名单单族：非 maintree_stray_wip_stale 族升级不可被触碰。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        rec = _craft_escalation(
            repo, ["f1.tsx"], signal_type="maintree_untracked_stray_stale"
        )
        _commit(repo, ["f1.tsx"], "claim f1")
        _make_sweeper(repo).sweep()
        self._assert_record_untouched(repo, rec)


class TestHandledEntryNotOverwritten(unittest.TestCase):
    """已处置不覆写：人工处置在先的升级条目零变化。"""

    def test_human_handled_entry_not_overwritten(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        rec = _craft_escalation(
            repo, ["f1.tsx"], handled=True, handled_by="human"
        )
        _commit(repo, ["f1.tsx"], "claim f1")
        _make_sweeper(repo).sweep()
        rec2 = _read_record(repo, rec["id"])
        self.assertEqual(rec2, rec)
        self.assertEqual(rec2.get("handled_by"), "human")
        self.assertEqual(rec2.get("resolve_note"), "人工已处置")


class TestStoreAutoResolveClaimEscalation(unittest.TestCase):
    """store 层守卫：仅 kind=ESCALATION、本族、未 handled 可经本路径写回。"""

    def test_kind_family_and_unhandled_gates(self):
        repo = _make_repo()
        store = AdminStore(repo)
        esc_ok = store.append(
            {"kind": ESCALATION, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        esc_other_family = store.append(
            {
                "kind": ESCALATION,
                "signal_type": "maintree_untracked_stray_stale",
                "spec": None,
            }
        )
        sig_same_family = store.append(
            {"kind": SIGNAL, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        esc_handled = store.append(
            {
                "kind": ESCALATION,
                "signal_type": SIGNAL_TYPE,
                "spec": None,
                "handled": True,
                "handled_by": "human",
                "handled_at": "x",
                "resolve_note": "人工在先",
            }
        )
        resolved = store.auto_resolve_claim_escalation(
            SIGNAL_TYPE,
            [
                {"id": esc_ok["id"], "resolve_note": "核销升级"},
                {"id": esc_other_family["id"], "resolve_note": "不该生效"},
                {"id": sig_same_family["id"], "resolve_note": "不该生效"},
                {"id": esc_handled["id"], "resolve_note": "不该覆写"},
            ],
        )
        self.assertEqual(resolved, 1)

        def by_id(rid):
            return next(
                r for r in store.read_all() if r.get("id") == rid
            )

        ok = by_id(esc_ok["id"])
        self.assertTrue(ok.get("handled"))
        self.assertEqual(ok.get("handled_by"), CLAIM_RESOLVE_ESCALATION_BY)
        self.assertEqual(ok.get("resolve_note"), "核销升级")
        self.assertFalse(by_id(esc_other_family["id"]).get("handled"))
        self.assertFalse(by_id(sig_same_family["id"]).get("handled"))
        handled = by_id(esc_handled["id"])
        self.assertEqual(handled.get("handled_by"), "human")
        self.assertEqual(handled.get("resolve_note"), "人工在先")

    def test_zero_hit_writes_nothing(self):
        repo = _make_repo()
        store = AdminStore(repo)
        self.assertEqual(
            store.auto_resolve_claim_escalation(
                SIGNAL_TYPE, [{"id": "nonexistent", "resolve_note": "n"}]
            ),
            0,
        )


class TestExtractionCache(unittest.TestCase):
    """回提取缓存（1.1）：成功按条目 id 缓存、失败不缓存、缓存不冻结核销。"""

    def test_success_cached_and_coverage_judged_fresh(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        rec = _craft_escalation(repo, ["f1.tsx", "f2.tsx"])
        sweeper = _make_sweeper(repo)
        # 第一轮部分入库（仅 f1）：提取成功进缓存，覆盖判定保守保留。
        _commit(repo, ["f1.tsx"], "claim f1")
        sweeper.sweep()
        self.assertFalse(_read_record(repo, rec["id"]).get("handled"))
        self.assertIn(rec["id"], sweeper._escalation_claim_files_cache)
        self.assertEqual(
            sweeper._escalation_claim_files_cache[rec["id"]], frozenset(
                {"f1.tsx", "f2.tsx"}
            )
        )
        # 第二轮集合内又脏（f1 改写未提交）：缓存命中照样参与新鲜覆盖
        # 判定——仍脏不核销。
        (repo / "f1.tsx").write_text("wip again", encoding="utf-8")
        sweeper.sweep()
        self.assertFalse(_read_record(repo, rec["id"]).get("handled"))
        # 第三轮全入库且 clean：缓存命中的条目按当轮 git 事实核销——
        # 缓存只冻结文件集提取，不冻结核销时机。
        _commit(repo, ["f1.tsx", "f2.tsx"], "claim all")
        sweeper.sweep()
        rec2 = _read_record(repo, rec["id"])
        self.assertTrue(rec2.get("handled"))
        self.assertEqual(rec2.get("handled_by"), CLAIM_RESOLVE_ESCALATION_BY)


if __name__ == "__main__":
    unittest.main()
