"""evo-stray-wip-escalation-claim-closeout 单测（tasks.md 2.1）。

进程内真实 git 仓库夹具（test_stray_wip_claim_reconcile 同款脚手架）覆盖：
- 正向：指纹文件集全部入库后同族 escalation 被降级注写（severity=info、
  close_cause=degraded-by-claim、注记含佐证 commit hash、handled 仍 False）
- disposition 留痕条目不被写回（既有文档化排除设计不变）
- 部分文件未入库不写回（跟随 signal 判定，保守保留）
- 部分命中跟随：仅跟随已命中 signal 名下 escalation（design 边界）
- store 层白名单：非本族/已 handled 条目不可经 demote_escalations_for_claim
  写回
"""

import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.admin_store import (
    CLAIM_RESOLVE_BY,
    DEGRADED_BY_CLAIM,
    DISPOSITION,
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
    base = Path(_mkdtemp("stray-esc-closeout-"))
    repo = base / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=repo)
    for i in range(1, n + 1):
        (repo / f"f{i}.tsx").write_text("base", encoding="utf-8")
    (repo / ".gitignore").write_text(".fenix/\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def _dirty(repo, files, content=None):
    for i, f in enumerate(files):
        text = content[i] if isinstance(content, (list, tuple)) else (
            content if content is not None else f"wip {f}"
        )
        (repo / f).write_text(text, encoding="utf-8")


def _commit(repo, files, msg):
    _git("add", "--", *files, cwd=repo)
    _git("commit", "-q", "-m", msg, cwd=repo)
    return _git("log", "-1", "--format=%H", "--", *files, cwd=repo).stdout.strip()


def _make_sweeper(repo) -> MainTreeStrayWipSweeper:
    cfg = {"admin": {"maintree_stray_wip_grace_minutes": 0.0}}
    from tests.test_maintree_stray_wip_sweep import _WmProbe

    return MainTreeStrayWipSweeper(repo, _WmProbe(repo), config=cfg)


def _family_evidence(files, token) -> str:
    """仿真 _write_alert 写侧 evidence 形态（含「指纹=」段与清单段）。"""
    return (
        "项目名=proj; first_seen=2026-12-04T00:00:00Z; 滞留=31.0分钟; "
        f"宽限=30分钟; 指纹={token}; "
        f"文件清单({len(files)}): {', '.join(files)}; 归因证据: 测试"
    )


def _append_signal(repo, files, token) -> dict:
    """落一条悬置 signal 条目（基线 created=1h 前，结构化文件集 + 指纹段）。"""
    store = AdminStore(repo)
    rec = store.append(
        {
            "kind": SIGNAL,
            "signal_type": SIGNAL_TYPE,
            "severity": "major",
            "spec": None,
            "escalated": True,
            "created": (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat(),
            "description": "测试悬置升级条目",
            "evidence": _family_evidence(files, token),
            "fingerprint_files": list(files),
            "source": "maintree-stray-wip-sweep",
        }
    )
    assert rec is not None
    return rec


def _append_escalation(repo, files, token, severity="critical") -> dict:
    """落一条同族未处理 escalation 条目（evidence 逐字拷贝 signal 形态）。"""
    store = AdminStore(repo)
    rec = store.append(
        {
            "kind": ESCALATION,
            "signal_type": SIGNAL_TYPE,
            "severity": severity,
            "spec": None,
            "created": (
                datetime.now(timezone.utc) - timedelta(minutes=30)
            ).isoformat(),
            "description": "测试升级人工告警",
            "evidence": _family_evidence(files, token),
            "action_taken": "Administrator 升级人工",
            "recommended_action": "人工处置",
        }
    )
    assert rec is not None
    return rec


def _read_record(repo, alert_id) -> dict:
    for rec in AdminStore(repo).read_all():
        if rec.get("id") == alert_id:
            return rec
    raise AssertionError(f"record {alert_id} not found")


class TestEscalationFollowDemotion(unittest.TestCase):
    """2.1 正向三例：全入库降级注写 / disposition 排除 / 部分入库保留。"""

    def test_full_claim_demotes_family_escalation(self):
        """指纹文件集全部入库 → 同族 escalation 降级注写（handled 仍 False）。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        sig = _append_signal(repo, ["f1.tsx", "f2.tsx"], "aaaa1111bbbb2222")
        esc = _append_escalation(
            repo, ["f1.tsx", "f2.tsx"], "aaaa1111bbbb2222"
        )
        sha = _commit(repo, ["f1.tsx", "f2.tsx"], "human claim wave")
        result = _make_sweeper(repo).sweep()
        self.assertEqual(result["status"], "clean")
        # signal 条目照旧核销（既有路径不变）。
        sig2 = _read_record(repo, sig["id"])
        self.assertTrue(sig2.get("handled"))
        self.assertEqual(sig2.get("handled_by"), CLAIM_RESOLVE_BY)
        # 同族 escalation 降级注写：severity=info、close_cause 署名、
        # 注记含佐证 commit hash 与「标的物已消解」、handled 保持 False
        # （已解待确认——人工确认后才走 mark_handled 闭环）。
        esc2 = _read_record(repo, esc["id"])
        self.assertEqual(esc2.get("severity"), "info")
        self.assertEqual(esc2.get("close_cause"), DEGRADED_BY_CLAIM)
        note = esc2.get("resolve_note") or ""
        self.assertIn("标的物已消解", note)
        self.assertIn(sha, note)
        self.assertFalse(esc2.get("handled"))
        self.assertIsNone(esc2.get("handled_at"))
        self.assertIsNone(esc2.get("handled_by"))

    def test_disposition_entry_not_written_back(self):
        """disposition 留痕条目不被认领路径写回（白名单只扩 escalation）。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx"])
        sig = _append_signal(repo, ["f1.tsx"], "cccc3333dddd4444")
        esc = _append_escalation(repo, ["f1.tsx"], "cccc3333dddd4444")
        store = AdminStore(repo)
        disp = store.append(
            {
                "kind": DISPOSITION,
                "signal_type": SIGNAL_TYPE,
                "severity": "major",
                "spec": "proj",
                "description": "处置留痕",
                "action_taken": "人工处置中",
                "result": "pending",
            }
        )
        _commit(repo, ["f1.tsx"], "human claim f1")
        _make_sweeper(repo).sweep()
        self.assertTrue(_read_record(repo, sig["id"]).get("handled"))
        # escalation 跟随降级、disposition 逐位保留（零字段变化）。
        self.assertEqual(_read_record(repo, esc["id"]).get("severity"), "info")
        disp2 = _read_record(repo, disp["id"])
        self.assertEqual(disp2, disp)
        self.assertFalse(disp2.get("handled"))
        self.assertIsNone(disp2.get("close_cause"))
        self.assertIsNone(disp2.get("resolve_note"))

    def test_partial_coverage_keeps_escalation(self):
        """部分文件未入库 → signal 不核销，同族 escalation 不写回。"""
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f2.tsx"])
        sig = _append_signal(repo, ["f1.tsx", "f2.tsx"], "eeee5555ffff6666")
        esc = _append_escalation(
            repo, ["f1.tsx", "f2.tsx"], "eeee5555ffff6666", severity="major"
        )
        _commit(repo, ["f1.tsx"], "partial claim")
        _make_sweeper(repo).sweep()
        self.assertFalse(_read_record(repo, sig["id"]).get("handled"))
        # 逐位保留：severity/handled/注记全不变（升级节奏与人工队列可见性
        # 不变，防半处置假闭环）。
        esc2 = _read_record(repo, esc["id"])
        self.assertEqual(esc2, esc)
        self.assertEqual(esc2.get("severity"), "major")
        self.assertFalse(esc2.get("handled"))
        self.assertIsNone(esc2.get("resolve_note"))


class TestPartialHitFollow(unittest.TestCase):
    """design 边界：同域多条 signal 部分命中时仅跟随已命中条目。"""

    def test_only_hit_signal_escalation_demoted(self):
        repo = _make_repo()
        _dirty(repo, ["f1.tsx", "f3.tsx"])
        sig_a = _append_signal(repo, ["f1.tsx"], "aaaa1111aaaa1111")
        sig_b = _append_signal(repo, ["f3.tsx"], "bbbb2222bbbb2222")
        esc_a = _append_escalation(repo, ["f1.tsx"], "aaaa1111aaaa1111")
        esc_b = _append_escalation(repo, ["f3.tsx"], "bbbb2222bbbb2222")
        # 只入库 A 名下文件集（B 部分入库）。
        _commit(repo, ["f1.tsx"], "claim A only")
        _make_sweeper(repo).sweep()
        self.assertTrue(_read_record(repo, sig_a["id"]).get("handled"))
        self.assertFalse(_read_record(repo, sig_b["id"]).get("handled"))
        # A 名下 escalation 跟随降级；B 名下保留原状。
        self.assertEqual(_read_record(repo, esc_a["id"]).get("severity"), "info")
        self.assertEqual(_read_record(repo, esc_b["id"]), esc_b)
        self.assertEqual(
            _read_record(repo, esc_b["id"]).get("severity"), "critical"
        )


class TestStoreDemoteEscalationsForClaim(unittest.TestCase):
    """1.2 store 层：白名单单族 / 已处理不可覆盖 / 幂等。"""

    def test_whitelist_family_and_handled_only(self):
        repo = _make_repo()
        store = AdminStore(repo)
        rec_family = store.append(
            {"kind": ESCALATION, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        rec_other = store.append(
            {
                "kind": ESCALATION,
                "signal_type": "maintree_untracked_stray_stale",
                "spec": None,
            }
        )
        rec_sig = store.append(
            {"kind": SIGNAL, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        rec_handled = store.append(
            {"kind": ESCALATION, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        store.mark_handled(rec_handled["id"])
        demoted = store.demote_escalations_for_claim(
            SIGNAL_TYPE,
            [
                {"id": rec_family["id"], "resolve_note": "降级本族"},
                {"id": rec_other["id"], "resolve_note": "不该生效（非本族）"},
                {"id": rec_sig["id"], "resolve_note": "不该生效（非 escalation）"},
                {
                    "id": rec_handled["id"],
                    "resolve_note": "不该生效（已 handled）",
                },
            ],
        )
        self.assertEqual(demoted, 1)
        fam = _read_record(repo, rec_family["id"])
        self.assertEqual(fam.get("severity"), "info")
        self.assertEqual(fam.get("close_cause"), DEGRADED_BY_CLAIM)
        self.assertEqual(fam.get("resolve_note"), "降级本族")
        self.assertFalse(fam.get("handled"))  # 保持待人工确认
        # 非本族/非升级族记录零触碰（severity 保持 append 注入的缺省原值、
        # 无降级署名与注记）。
        other = _read_record(repo, rec_other["id"])
        self.assertEqual(other.get("severity"), "major")
        self.assertIsNone(other.get("close_cause"))
        self.assertIsNone(other.get("resolve_note"))
        sig = _read_record(repo, rec_sig["id"])
        self.assertIsNone(sig.get("close_cause"))
        self.assertIsNone(sig.get("resolve_note"))
        handled = _read_record(repo, rec_handled["id"])
        self.assertTrue(handled.get("handled"))
        self.assertIsNone(handled.get("close_cause"))

    def test_repeated_demotion_idempotent_note_overwrite(self):
        """幂等：重复命中注记覆盖自身结果无副作用（handled 仍 False 可再写）。"""
        repo = _make_repo()
        store = AdminStore(repo)
        rec = store.append(
            {"kind": ESCALATION, "signal_type": SIGNAL_TYPE, "spec": None}
        )
        first = store.demote_escalations_for_claim(
            SIGNAL_TYPE, [{"id": rec["id"], "resolve_note": "第一轮降级"}]
        )
        self.assertEqual(first, 1)
        second = store.demote_escalations_for_claim(
            SIGNAL_TYPE, [{"id": rec["id"], "resolve_note": "第二轮再命中"}]
        )
        self.assertEqual(second, 1)
        rec2 = _read_record(repo, rec["id"])
        self.assertEqual(rec2.get("resolve_note"), "第二轮再命中")
        self.assertEqual(rec2.get("severity"), "info")
        self.assertFalse(rec2.get("handled"))


if __name__ == "__main__":
    unittest.main()
