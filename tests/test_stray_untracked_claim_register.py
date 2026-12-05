"""evo-untracked-stray-content-claim 单测（tasks.md 3.1）。

五类覆盖（对齐 tests/test_stray_first_sight_deliverable_guard.py 工装先例）：
- 认领执行器（1.3）：写 claimed_dirs 分区（零 git 写、无提交、.gitignore
  不动）+ resolve_note 形态（清单被覆盖的升级信号核销、注记载 registry
  变更详情）+ 守卫（info 信号拒绝 / 清单外 paths 拒绝）+ 陈旧清单三态
  分流（消失 / 已变 tracked 跳过不推导前缀）
- 盘点剔除（1.1）：认领后同路径退出盘点面并注记 evidence（「已认领登记
  （<时刻>）」）；未认领路径行为不变；全部认领 → claimed-clean 双表复位
- claimed 前缀推导边界（1.3）：散文件无 untracked 祖先取文件路径本身；
  拒绝含 tracked 内容的祖先目录与仓库根；``.`` 前缀 tmp 子目录收敛认领
  粒度（不 claim 外层项目源码目录）
- 首现草案分类（2.1）：内容目录（.md/.html 源、非 ``.`` 前缀 tmp 惯例）
  改建议「核对归属后提交入库或认领登记」、无草案；``.`` 前缀 tmp 子目录
  草案收敛到子目录根；普通运行时产物目录草案行为回归锚（逐字形态）
- 既有语义回归锚：白名单脱落（whitelist 分区）与归因探测既有行为不变；
  认领分区写不株连同文件其它分区（持久化分区隔离 + 载入恢复）
"""

import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from core.admin_store import AdminStore, SIGNAL
from core.dashboard.data.admin_actions import execute_adjudication_choice
from core.dashboard.data.admin_stray_wip import _derive_claimed_dir_prefixes
from core.worktree_manager.stray_wip import (
    UNTRACKED_ESCALATED_SIGNAL_TYPE,
    UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE,
    UNTRACKED_SIGNAL_TYPE,
    WHITELIST_UNTRACKED_SIGNAL_TYPE,
    MainTreeStrayWipSweeper,
)
from core.worktree_manager.types import WipOccupantInfo

# /tmp 可能被外部清扫进程周期性清空（test_maintree_stray_wip_sweep 同款
# 规避）。统一用仓库内 .history/tmp（gitignored），MUST NOT 改写全局
# tempfile.tempdir。
_HISTORY_TMP = Path(__file__).resolve().parent.parent / ".history" / "tmp"
_HISTORY_TMP.mkdir(parents=True, exist_ok=True)

# 盘点配置：阈值 2（控制越阈面）、宽限 0（耗尽即升级，告警当轮兑现）。
_SWEEP_CFG = {
    "admin": {
        "maintree_stray_wip_grace_minutes": 0.0,
        "maintree_untracked_stray_threshold": 2,
    }
}


def _mkdtemp(prefix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(_HISTORY_TMP)))


def _git(*args, cwd, check=True):
    r = subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=check, capture_output=True, text=True,
    )
    return r.stdout


def _make_repo() -> Path:
    """主树仓：.fenix 白名单约定（.fenix/* 整体忽略 + verify.yaml 放行）。

    运行时状态区（AdminStore / registry）必须被忽略，否则盘点把框架自身
    落盘当散件（test_stray_whitelist_untracked 同款约定）。
    """
    repo = _mkdtemp("stray-claim-") / "proj"
    repo.mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / ".gitignore").write_text(
        ".fenix/*\n!.fenix/verify.yaml\n", encoding="utf-8"
    )
    (repo / "keep.txt").write_text("keep", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def _head(repo) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()


def _porcelain(repo) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True, text=True,
    ).stdout


def _write_strays(repo, names):
    for n in names:
        p = repo / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"stray {n}\n", encoding="utf-8")


def _registry_payload(repo) -> dict:
    """盘上注册表 payload（文件尚未产生＝空表，供零登记断言容错）。"""
    path = repo / ".fenix" / "stray_untracked_registry.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _records(repo, signal_type=None) -> list:
    return [
        r
        for r in AdminStore(repo).read_all()
        if r.get("kind") == SIGNAL
        and (signal_type is None or r.get("signal_type") == signal_type)
    ]


def _append_escalated(repo, files: list) -> dict:
    """升级信号记录（认领执行器清单单源：evidence「文件清单(N):」段）。"""
    return AdminStore(repo).append(
        {
            "kind": SIGNAL,
            "signal_type": UNTRACKED_ESCALATED_SIGNAL_TYPE,
            "spec": None,
            "severity": "major",
            "description": "主树 untracked 散件滞留升级（测试夹具）",
            "evidence": (
                "项目名=proj; first_seen=2026-12-01T00:00:00Z; "
                f"文件清单({len(files)}): {', '.join(files)}; "
                "零触碰注记: 测试夹具"
            ),
            "source": "maintree-stray-wip-sweep",
            "recommended_action": "测试夹具",
        }
    )


class _WmProbe:
    """WorktreeManager 探针壳（test_stray_untracked_session_attribution 同款）。

    sweep 依赖 _main_tree_lock、_list_dirty_tracked_files 与
    identify_wip_occupant 及其 helper；identify 可注入计数替身（缺省用
    G4/G8 mixin 的真实现场）。
    """

    from core.worktree_manager.mergeback import G4MergebackMixin as _G4
    from core.worktree_manager.queries import G8QueryMixin as _G8
    from core.worktree_manager.stash_guard import G6StashGuardMixin as _G6

    class Inner(_G4, _G6, _G8):
        def __init__(self, root, identify=None):
            self.project_root = Path(root)
            self._main_tree_lock = threading.Lock()
            if identify is not None:
                self.identify_wip_occupant = identify

    def __init__(self, root, identify=None):
        self.impl = self.Inner(root, identify)

    def __getattr__(self, name):
        return getattr(self.impl, name)


def _make_sweeper(repo, identify=None) -> MainTreeStrayWipSweeper:
    return MainTreeStrayWipSweeper(
        repo, _WmProbe(repo, identify), config=_SWEEP_CFG, logger=None,
    )


def _claim_via_executor(repo, files: list) -> dict:
    """经完整分发链认领（admin_actions 分发分支接线覆盖）：先落升级信号
    记录作清单单源，再执行 claim_register_untracked_stray。"""
    _append_escalated(repo, files)
    return execute_adjudication_choice(
        repo, "", "claim_register_untracked_stray",
        signal_type=UNTRACKED_ESCALATED_SIGNAL_TYPE,
    )


def _session_info(entries):
    """会话归因命中形态（test_stray_untracked_session_attribution 同款）。"""
    return WipOccupantInfo(
        True,
        [{
            "run_ids": [], "spec": "", "branch": "", "worktree": "/main",
            "files": sorted(entries)[:1],
            "kind": "interactive-session",
            "session": {
                "identity": "isess <isess@t>",
                "signals": ["transcript-active+path-mention"],
            },
        }],
        sorted(entries),
        source=WipOccupantInfo.SOURCE_MAINTREE_SESSION,
    )


# ── 1. 认领执行器写分区 + resolve_note 形态（1.3）───────────────────────


class TestClaimRegisterExecutor(unittest.TestCase):
    def test_writes_partition_without_git_writes_or_commit(self):
        """认领零 git 写、零 .gitignore 追加：HEAD 不动、porcelain 逐字节一致，
        registry 只增 claimed_dirs 分区、清单文件本体不触碰。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md", "articles/d2.md"])
        head0, porc0 = _head(repo), _porcelain(repo)
        gi0 = (repo / ".gitignore").read_text(encoding="utf-8")
        r = _claim_via_executor(repo, ["articles/d1.md", "articles/d2.md"])
        self.assertTrue(r["ok"], r.get("error"))
        # 零 git 写：HEAD 与工作区 porcelain 前后逐字节一致（无提交、无
        # staged/untracked 面 any 变化——清单文件本体未动）
        self.assertEqual(_head(repo), head0)
        self.assertEqual(_porcelain(repo), porc0)
        self.assertEqual(
            (repo / ".gitignore").read_text(encoding="utf-8"), gi0
        )
        # 分区形态：路径键控 + 三审计字段齐备
        claimed = _registry_payload(repo)["claimed_dirs"]
        self.assertEqual(sorted(claimed), ["articles"])
        entry = claimed["articles"]
        self.assertEqual(
            sorted(entry), ["claimed_at", "claimed_by", "first_seen_iso"]
        )
        self.assertTrue(entry["claimed_at"])
        self.assertEqual(
            entry["claimed_by"], "adjudication:claim_register_untracked_stray"
        )
        # 步骤留痕明示零触碰面与登记明细
        steps = "；".join(r["steps"])
        self.assertIn("零 git 写", steps)
        self.assertIn("零 .gitignore 追加", steps)
        self.assertIn("claimed_dirs", steps)
        self.assertIn("articles", steps)

    def test_resolve_note_backfills_covered_signal(self):
        """清单被前缀面覆盖的未处理升级信号核销，resolve_note 载 registry
        变更详情（审计留痕＝claimed_dirs 条目 + resolve_note）。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md"])
        _claim_via_executor(repo, ["articles/d1.md"])
        recs = _records(repo, UNTRACKED_ESCALATED_SIGNAL_TYPE)
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertTrue(rec["handled"])
        note = rec.get("resolve_note") or ""
        self.assertIn("认领登记核销", note)
        self.assertIn("registry 变更详情", note)
        self.assertIn("claimed_dirs", note)
        self.assertIn("articles", note)
        self.assertIn("零 git 写", note)

    def test_rejects_info_signal_and_outside_paths(self):
        """绑定白名单守卫：info 信号拒绝零登记；清单外 paths 拒绝（D2）。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md"])
        # info 姊妹信号不可触达认领执行器（经映射层查无此 action 绑定 →
        # 或执行器白名单拒绝，两种形态均须零登记零 git 写）
        _append_escalated(repo, ["articles/d1.md"])
        r = execute_adjudication_choice(
            repo, "", "claim_register_untracked_stray",
            signal_type="maintree_untracked_stray_stale",
        )
        self.assertFalse(r["ok"])
        self.assertEqual(_registry_payload(repo).get("claimed_dirs") or {}, {})
        # 程序化 paths 白名单（执行器直调形态）：清单外拒绝零登记
        from core.dashboard.data.admin_stray_wip import (
            _exec_claim_register_untracked_stray,
        )
        r3 = _exec_claim_register_untracked_stray(
            repo, "", UNTRACKED_ESCALATED_SIGNAL_TYPE, paths=["evil.txt"],
        )
        self.assertFalse(r3["ok"])
        self.assertIn("清单外", r3["error"])
        self.assertNotIn("evil.txt", _registry_payload(repo).get(
            "claimed_dirs", {}))

    def test_stale_manifest_skips_vanished_and_tracked(self):
        """陈旧清单三态分流：已消失 / 已变 tracked 条目跳过、不为其推导
        前缀；仅合格条目参与认领；构成逐项披露。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md", "gone.txt"])
        _append_escalated(repo, ["articles/d1.md", "gone.txt"])
        # gone.txt 消失；articles/d1.md 之后被提交跟踪（另一裁决先后组合）
        (repo / "gone.txt").unlink()
        subprocess.run(
            ["git", "-C", str(repo), "add", "articles/d1.md"],
            check=True, capture_output=True,
        )
        r = execute_adjudication_choice(
            repo, "", "claim_register_untracked_stray",
            signal_type=UNTRACKED_ESCALATED_SIGNAL_TYPE,
        )
        # 唯一合格条目已变 tracked → 无可认领，明确 error 零登记
        self.assertFalse(r["ok"])
        self.assertIn("无可认领登记", r["error"])
        self.assertIn("已变 tracked", r["error"])
        self.assertIn("已不在磁盘", r["error"])
        self.assertEqual(_registry_payload(repo).get("claimed_dirs") or {}, {})
        # 恢复 untracked 态后重试：tracked 条目跳过、消失条目跳过、其余认领。
        # 新清单三态齐备：d1 恢复 untracked（合格）、t.js 已 add（tracked）、
        # gone.txt 消失。
        subprocess.run(
            ["git", "-C", str(repo), "reset", "-q", "--", "articles/d1.md"],
            check=True, capture_output=True,
        )
        _write_strays(repo, ["mixed/t.js"])
        subprocess.run(
            ["git", "-C", str(repo), "add", "mixed/t.js"],
            check=True, capture_output=True,
        )
        _append_escalated(repo, ["articles/d1.md", "mixed/t.js", "gone.txt"])
        r2 = execute_adjudication_choice(
            repo, "", "claim_register_untracked_stray",
            signal_type=UNTRACKED_ESCALATED_SIGNAL_TYPE,
        )
        self.assertTrue(r2["ok"], r2.get("error"))
        self.assertEqual(r2["claimed_dirs"], ["articles"])
        steps = "；".join(r2["steps"])
        self.assertIn("已不在磁盘", steps)

    def test_claim_write_preserves_other_partitions(self):
        """分区隔离：认领写不株连同文件其它分区（whitelist 既有条目跨写
        存活），载入路径恢复 claimed 分区（读写成对）。"""
        repo = _make_repo()
        reg_path = repo / ".fenix" / "stray_untracked_registry.json"
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        reg_path.write_text(
            json.dumps(
                {
                    "untracked": {},
                    "first_sight_dirs": {},
                    "whitelist": {
                        "fp1": {
                            "first_seen": 1.0,
                            "first_seen_iso": "2026-12-01T00:00:00Z",
                            "files": [".fenix/verify.yaml"],
                            "rules": {".fenix/verify.yaml": "!.fenix/verify.yaml"},
                            "escalated_at": "2026-12-01T00:00:01Z",
                        },
                    },
                },
                ensure_ascii=False, indent=2, sort_keys=True,
            ),
            encoding="utf-8",
        )
        _write_strays(repo, ["articles/d1.md"])
        self.assertTrue(_claim_via_executor(repo, ["articles/d1.md"])["ok"])
        payload = _registry_payload(repo)
        self.assertEqual(sorted(payload["claimed_dirs"]), ["articles"])
        self.assertIn("fp1", payload["whitelist"])  # 分区隔离
        # 载入恢复：新 sweeper 经 _load_untracked_registry 恢复认领分区
        fresh = MainTreeStrayWipSweeper(repo, None)
        fresh._load_untracked_registry()
        self.assertIn("articles", fresh._claimed_dirs)


# ── 2. 认领后盘点剔除注记 / 未认领路径行为不变（1.1）───────────────────


class TestClaimedInventoryFiltering(unittest.TestCase):
    def test_claimed_prefix_filtered_with_annotation(self):
        """认领后同路径退出盘点面（阈值计数/建档/首现归组均不见），剩余
        越阈集合告警 evidence 注记「已认领登记（<时刻>）」。"""
        repo = _make_repo()
        _write_strays(
            repo,
            ["articles/d1.md", "articles/d2.md", "build-x/o.js", "build-x/p.js"],
        )
        sweeper = MainTreeStrayWipSweeper(repo, None)
        registered, err = sweeper.register_claimed_dirs(
            ["articles"], claimed_by="adjudication:claim_register_untracked_stray"
        )
        self.assertEqual((registered, err), (["articles"], ""))
        r = _make_sweeper(repo).sweep()
        u = r["untracked"]
        # 剔除生效：认领前缀下条目不进清单，未认领路径行为不变
        self.assertEqual(u["files"], ["build-x/o.js", "build-x/p.js"])
        self.assertEqual(u["status"], "alerted")  # 未认领散件照常走既有流
        self.assertIn("claimed_note", u)
        self.assertIn("已认领登记（", u["claimed_note"])
        self.assertIn("articles", u["claimed_note"])
        # 注记随告警 evidence 下发（info 滞留告警流，grace=0 当轮兑现）
        recs = _records(repo, UNTRACKED_SIGNAL_TYPE)
        self.assertTrue(recs)
        self.assertIn("认领剔除注记", recs[0]["evidence"])
        self.assertIn("已认领登记（", recs[0]["evidence"])
        # 首现面同样只见未认领目录
        fs = _records(repo, UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE)
        dirs = {s.split("目录集合=", 1)[1].split(";", 1)[0]
                for s in (r0["evidence"] for r0 in fs)}
        self.assertEqual(dirs, {"build-x"})

    def test_all_claimed_returns_claimed_clean_and_resets(self):
        """全部条目被剔除＝claimed-clean：双表复位（零散件轮同款语义）。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md"])
        # 先制造一条在册计时条目（未认领形态走一轮建档）
        _make_sweeper(repo).sweep()
        payload0 = _registry_payload(repo)
        self.assertTrue(payload0["untracked"], "前置：首轮应建档")
        sweeper = MainTreeStrayWipSweeper(repo, None)
        sweeper.register_claimed_dirs(["articles"], claimed_by="t")
        r = _make_sweeper(repo).sweep()
        u = r["untracked"]
        self.assertEqual(u["status"], "claimed-clean")
        self.assertEqual(u["files"], [])
        self.assertEqual(u["count"], 0)
        self.assertIn("已认领登记（", u["claimed_note"])
        # 复位生效：untracked 计时注册表整表清除
        self.assertEqual(_registry_payload(repo)["untracked"], {})
        self.assertEqual(_registry_payload(repo)["first_sight_dirs"], {})

    def test_unclaimed_flow_untouched_without_claims(self):
        """无认领注册表时盘点行为逐位不变（零开销直通回归锚）。"""
        repo = _make_repo()
        _write_strays(repo, ["build-x/o.js", "build-x/p.js"])
        r = _make_sweeper(repo).sweep()
        u = r["untracked"]
        self.assertEqual(u["status"], "alerted")
        self.assertEqual(u["files"], ["build-x/o.js", "build-x/p.js"])
        self.assertEqual(u.get("claimed_note", ""), "")  # 零剔除＝空注记
        self.assertEqual(_registry_payload(repo).get("claimed_dirs"), {})


# ── 3. claimed 前缀推导边界（1.3）─────────────────────────────────────


class TestClaimedPrefixDerivation(unittest.TestCase):
    def _indexed(self, repo) -> set:
        out = _git("ls-files", "-z", cwd=repo)
        return {p for p in out.split("\0") if p}

    def test_plain_stray_file_takes_file_path_itself(self):
        """散文件无 untracked 祖先（全部祖先含 tracked 文件）→ 前缀取文件
        路径本身（MUST NOT claim 含 tracked 内容的祖先目录）。"""
        repo = _make_repo()
        (repo / "src").mkdir()
        (repo / "src" / "main.tsx").write_text("tracked", encoding="utf-8")
        _git("add", "src/main.tsx", cwd=repo)
        _git("commit", "-q", "-m", "src", cwd=repo)
        (repo / "src" / "note.md").write_text("stray", encoding="utf-8")
        prefixes = _derive_claimed_dir_prefixes(["src/note.md"], self._indexed(repo))
        self.assertEqual(prefixes, ["src/note.md"])
        self.assertNotIn("src", prefixes)  # tracked 祖先目录不可 claim

    def test_top_level_stray_file_never_claims_repo_root(self):
        """顶层散文件（无任何祖先目录）→ 前缀取文件路径本身，仓库根/空键
        永不出现在前缀集（防遮蔽真实无主散件的底线）。"""
        repo = _make_repo()
        (repo / "loose.log").write_text("stray", encoding="utf-8")
        prefixes = _derive_claimed_dir_prefixes(["loose.log"], self._indexed(repo))
        self.assertEqual(prefixes, ["loose.log"])
        for bad in ("", ".", "/"):
            self.assertNotIn(bad, prefixes)
        # register_claimed_dirs 兜底：仓库根/空键直接拒绝
        sweeper = MainTreeStrayWipSweeper(repo, None)
        registered, err = sweeper.register_claimed_dirs(
            ["", "."], claimed_by="t")
        self.assertEqual((registered, err), ([], "无可登记的认领目录（输入为空或全部为仓库根/空键）"))

    def test_dot_tmp_subdir_converges_claim_granularity(self):
        """``.`` 前缀 tmp 子目录优先作规范化根（共享判据）：清单条目在
        site/.tmp-build 下、site 本身全 untracked → 认领 site/.tmp-build，
        不 claim 外层项目源码目录 site。"""
        repo = _make_repo()
        prefixes = _derive_claimed_dir_prefixes(
            ["site/.tmp-build/bundle.js"], self._indexed(repo)
        )
        self.assertEqual(prefixes, ["site/.tmp-build"])
        self.assertNotIn("site", prefixes)

    def test_shallow_untracked_dir_root_for_content_dir(self):
        """普通内容目录（无 ``.`` 前缀成分）维持最浅全 untracked 祖先判据：
        articles/ 全 untracked → 认领 articles（同路径整目录退出盘点面）。"""
        repo = _make_repo()
        prefixes = _derive_claimed_dir_prefixes(
            ["articles/d1.md", "articles/d2.md"], self._indexed(repo)
        )
        self.assertEqual(prefixes, ["articles"])


# ── 4. 首现草案分类与粒度（2.1）───────────────────────────────────────


class TestFirstSightContentClassification(unittest.TestCase):
    def _first_sight_records(self, repo) -> list:
        return _records(repo, UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE)

    def test_content_dir_suggests_commit_or_claim_without_draft(self):
        """内容目录（.md 源、非 ``.`` 前缀 tmp 惯例）：不落「运行时产物」
        草案，改建议核对归属后提交入库或认领登记。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/draft.md", "articles/img.bin"])
        r = _make_sweeper(repo).sweep()
        self.assertEqual(r["untracked"]["first_sight"]["status"], "prompted")
        recs = self._first_sight_records(repo)
        self.assertEqual(len(recs), 1)
        self.assertNotIn("gitignore草案", recs[0]["evidence"])
        self.assertIn("内容目录注记", recs[0]["evidence"])
        self.assertIn("不应预防性 ignore", recs[0]["evidence"])
        self.assertIn(
            "仅建议核对归属后提交入库或认领登记", recs[0]["description"]
        )
        self.assertIn("claim_register_untracked_stray", recs[0]["recommended_action"])
        self.assertNotIn(".gitignore", recs[0]["recommended_action"])

    def test_hidden_tmp_subdir_draft_converges_to_subdir(self):
        """``.`` 前缀 tmp 子目录（site/.tmp-build）在 site 全 untracked 时
        草案以该子目录为根：不产生 site/ 整目录草案（站点源码不被卷入）；
        site 顶层 .html 源目录走内容目录分支（无草案）。"""
        repo = _make_repo()
        _write_strays(
            repo,
            ["site/index.html", "site/.tmp-build/bundle.js"],
        )
        r = _make_sweeper(repo).sweep()
        recs = self._first_sight_records(repo)
        by_dir = {
            seg.split("目录集合=", 1)[1].split(";", 1)[0]: seg
            for rec in recs
            for seg in [rec["evidence"]]
        }
        self.assertIn("site", by_dir)
        self.assertIn("site/.tmp-build", by_dir)
        # tmp 子目录：草案收敛到子目录根
        self.assertIn("gitignore草案: site/.tmp-build/", by_dir["site/.tmp-build"])
        # 外层源码目录：内容目录分支，无草案（整目录草案 MUST NOT 出现）
        self.assertIn("内容目录注记", by_dir["site"])
        self.assertNotIn("gitignore草案: site/", by_dir["site"])

    def test_regression_plain_runtime_dir_draft_unchanged(self):
        """回归锚：普通运行时产物目录草案行为与现行逐字一致（无 .md/.html
        源 → gitignore草案 + 成因注释 + 建议预防性 ignore）。"""
        repo = _make_repo()
        _write_strays(repo, ["build-foo/o.js"])
        _make_sweeper(repo).sweep()
        recs = self._first_sight_records(repo)
        self.assertEqual(len(recs), 1)
        self.assertIn("gitignore草案: build-foo/", recs[0]["evidence"])
        self.assertIn("运行时产物目录", recs[0]["evidence"])
        self.assertIn("仅建议预防性 ignore", recs[0]["description"])
        self.assertIn("追加至 .gitignore", recs[0]["recommended_action"])


# ── 5. 既有语义回归锚（whitelist 分区 / 归因探测零改动）────────────────


class TestExistingSemanticsRegressionAnchors(unittest.TestCase):
    def test_whitelist_patrol_untouched_by_claim(self):
        """白名单脱落流零触碰：认领登记在场时，``!`` 放行却脱落索引的路径
        照常报 major（whitelist_untracked），且放行项不计入散件剔除面。"""
        repo = _make_repo()
        (repo / ".fenix").mkdir()
        (repo / ".fenix" / "verify.yaml").write_text(
            "verify: baseline\n", encoding="utf-8"
        )
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "-m", "init-verify", cwd=repo)
        # 脱落（git rm --cached 场景）+ 内容目录散件 + 认领
        subprocess.run(
            ["git", "rm", "--cached", "-q", ".fenix/verify.yaml"],
            cwd=str(repo), check=True, capture_output=True,
        )
        _write_strays(repo, ["articles/d1.md"])
        self.assertTrue(_claim_via_executor(repo, ["articles/d1.md"])["ok"])
        r = _make_sweeper(repo).sweep()
        w = r["whitelist_untracked"]
        self.assertEqual(w["status"], "alerted")
        self.assertEqual(w["files"], [".fenix/verify.yaml"])  # 脱落语义不变
        u = r["untracked"]
        self.assertEqual(u["status"], "claimed-clean")  # 散件面只剩认领条目
        wl = _records(repo, WHITELIST_UNTRACKED_SIGNAL_TYPE)
        self.assertEqual(len(wl), 1)
        # 分区共存：认领写后 whitelist 分区照常落盘
        payload = _registry_payload(repo)
        self.assertTrue(payload["whitelist"])
        self.assertIn("articles", payload["claimed_dirs"])

    def test_attribution_probe_semantics_unchanged(self):
        """归因探测零改动：认领剔除后 identify 只见剩余条目，会话归因命中
        仍复位计时、返回 session-attributed（不进宽限告警）。"""
        repo = _make_repo()
        _write_strays(repo, ["articles/d1.md", "build-x/o.js", "build-x/p.js"])
        sweeper = MainTreeStrayWipSweeper(repo, None)
        sweeper.register_claimed_dirs(["articles"], claimed_by="t")
        seen = {}

        def identify(files, run_ids=()):
            seen["files"] = list(files)
            return _session_info(["build-x/o.js", "build-x/p.js"])

        r = _make_sweeper(repo, identify=identify).sweep()
        u = r["untracked"]
        self.assertEqual(u["status"], "session-attributed")
        # 探测入参＝剔除后的剩余清单（认领条目不进归因面）
        self.assertEqual(seen["files"], ["build-x/o.js", "build-x/p.js"])
        self.assertEqual(u["files"], ["build-x/o.js", "build-x/p.js"])
        # 计时条目被归因命中 pop（复位时钟语义不变）
        self.assertEqual(_registry_payload(repo)["untracked"], {})


if __name__ == "__main__":
    unittest.main()
