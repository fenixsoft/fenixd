"""test_code_review_writeoff_chain.py — 快照核销观测集跨链累计与保护带测试
（fix-review-writeoff-chain-and-terminal-dedup 1.1/1.2/1.3 / 4.1）

覆盖：

- ``resolve_snapshot`` 保护带（单函数直调）：first_seen_at 晚于保护时刻的
  open 条目不核销（protected 计数、状态与全部字段不变、不参与相似对账
  迁移）、早于保护时刻的照常核销、in_spec/ignored 不受影响、不可解析保护
  时刻按无保护带并留痕、first_seen_at 缺失按受保护并留痕；
- ``run_code_review`` 续审路径（最小 runner 替身驱动，聚合读取/落账/核销
  链路全走生产代码，台账断言走真实读侧）：
  - 主 run 入账 28 条 open + 续审 run 携带 ``redispatch_of`` 完成 36 文件、
    产物齐全 → 观测集跨链累计，28 条全部 open（复现 12-19 事故形态不复发）；
  - 主 run 产物行 findings 损坏（覆盖行在、发现行丢失）→ 保护带仍保
    28 条 open；
  - 祖先产物整体损坏（行均不可解析）→ 按空集并入观测集并 WARNING 留痕，
    保护带兜底 28 条 open；
  - 链前 3 天入账、本链未再观测的 open 条目被核销（snapshot_closed）；
  - ``redispatch_of`` 为空的普通全仓 run 无保护带，昨夜未修条目照常核销。
"""

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.code_review import fingerprint, read_items, resolve_snapshot, upsert_findings
from core.agent_runner.maintenance_runs import run_code_review

MAIN_RUN = "code-review-1797609703"
RESUME_RUN = "code-review-1797616407"


def _make_repo() -> Path:
    root = Path(tempfile.mkdtemp(prefix="cr-writeoff-chain-"))
    (root / ".fenix" / "code-review").mkdir(parents=True, exist_ok=True)
    (root / ".fenix" / "runs").mkdir(parents=True, exist_ok=True)
    return root


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _write_manifest(proot, run_id, files, requested_at=None, redispatch_of=None):
    (proot / ".fenix" / "code-review" / f"manifest-{run_id}.json").write_text(
        json.dumps({
            "run_id": run_id, "scope": "full", "review_kind": "scheduled",
            "window_start": None, "redispatch_of": redispatch_of,
            "files": list(files),
            "requested_at": requested_at or _iso(_now()),
        }, ensure_ascii=False),
        encoding="utf-8")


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


class _Runner:
    """最小 runner 替身：_run_agent 写真实 out 产物（逐行可携 findings）。"""

    def __init__(self, proot, run_id, rows):
        self.project_root = Path(proot)
        self.logger = _FakeLogger()
        self.config = {}
        self._run_id = run_id
        self._rows = list(rows)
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

    # 显式签名镜像生产 _log_run_metrics（runner.py）：替身保真守卫禁 **kwargs
    def _log_run_metrics(self, *, run_id, spec_name, agent_type,
                         duration_seconds, turns, usage_info, terminal,
                         provider=None, model=None, latency=None,
                         toolface=None):
        self.metrics.append(dict(
            run_id=run_id, spec_name=spec_name, agent_type=agent_type,
            duration_seconds=duration_seconds, turns=turns,
            usage_info=usage_info, terminal=terminal, provider=provider,
            model=model, latency=latency, toolface=toolface,
        ))


def _finding(file_, i, prefix="主 run 发现缺陷"):
    return {
        "file": file_, "category": "correctness",
        "title": f"{prefix} {i}：回调依赖遗漏导致旧值渲染",
        "severity": "major", "description": "d", "suggestion": "s",
        "evidence": "e", "line": 10 + i,
    }


class _ChainBase(unittest.TestCase):
    """续审链场景公共装配：主 run（28 发现文件 + 36 剩余文件）入账。"""

    def setUp(self):
        self.proot = _make_repo()
        self.main_files = [f"src/a{i}.py" for i in range(28)]
        self.remaining_files = [f"src/b{i}.py" for i in range(36)]
        self.all_files = self.main_files + self.remaining_files
        # 链根 requested_at 早于主 run 入账时刻 1 分钟——28 条 first_seen_at
        # 全部晚于保护锚（保护带语义：本链开始之后入账的条目）
        self.requested_at = _iso(_now() - timedelta(minutes=1))
        _write_manifest(self.proot, MAIN_RUN, self.all_files,
                        requested_at=self.requested_at)
        self.main_findings = [
            _finding(f, i) for i, f in enumerate(self.main_files)]
        rows = [
            {"file": f, "findings": [self.main_findings[i]]}
            for i, f in enumerate(self.main_files)
        ]
        (self.proot / ".fenix" / "code-review" / f"out-{MAIN_RUN}.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf-8")
        upsert_findings(self.proot, self.main_findings,
                        review_id=MAIN_RUN, review_kind="scheduled")

    def tearDown(self):
        shutil.rmtree(str(self.proot), ignore_errors=True)

    def _run_resume(self, resume_files, resume_findings=None, run_id=RESUME_RUN):
        # 续审 run 产物：resume_files 全覆盖，findings 挂在首个文件（可空）
        rows = []
        for j, f in enumerate(resume_files):
            rows.append({
                "file": f,
                "findings": [resume_findings] if j == 0 and resume_findings else [],
            })
        runner = _Runner(self.proot, run_id, rows)
        result = run_code_review(
            runner, list(resume_files), review_kind="scheduled",
            window_start=None, scope="full", redispatch_of=MAIN_RUN)
        return result, runner

    def _items(self):
        return read_items(self.proot)

    def _main_item_ids(self):
        return {
            hashlib.sha1(
                f"{self.proot.name}|{f['file']}|"
                f"{fingerprint(f['file'], f['category'], f['title'])}".encode()
            ).hexdigest()[:12]
            for f in self.main_findings
        }

    def _seed_old_item(self, title="链前旧缺陷：HTTP 超时未设上限", days=3):
        # 直接落盘一条 first_seen 在链开始 N 天前的 open 条目（本链不再观测）
        fp = fingerprint("src/legacy.py", "correctness", title)
        rec = {
            "item_id": hashlib.sha1(
                f"{self.proot.name}|src/legacy.py|{fp}".encode()).hexdigest()[:12],
            "project": self.proot.name, "review_id": "code-review-old",
            "review_kind": "scheduled",
            "reviewed_at": _iso(_now() - timedelta(days=days)), "spec": "",
            "status": "open", "spec_name": None,
            "first_seen_at": _iso(_now() - timedelta(days=days)),
            "last_seen_at": _iso(_now() - timedelta(days=days)),
            "file": "src/legacy.py", "line": 5, "severity": "minor",
            "category": "correctness", "title": title,
            "description": "d", "suggestion": "s", "evidence": "e",
            "fingerprint": fp,
        }
        path = self.proot / ".fenix" / "code-review" / "items.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec["item_id"]


class TestResumeChainObservationCumulative(_ChainBase):
    def test_resume_keeps_chain_ingested_items_open(self):
        # 主 run 28 条 open + 续审完成 36 剩余文件（携 1 条新发现）→ 观测集
        # 跨链累计，28 条全部保持 open（12-19 事故形态不复发）
        resume_finding = _finding(
            self.remaining_files[0], 0, prefix="续审新发现缺陷")
        result, runner = self._run_resume(
            self.remaining_files, resume_findings=resume_finding)
        self.assertTrue(result.success)
        self.assertEqual(result.snapshot_closed, 0)
        self.assertFalse(runner.logger.has("全仓快照核销锁定"))
        items = self._items()
        main_ids = self._main_item_ids()
        self.assertEqual(len(items), 29, "28 条主 run 条目 + 1 条续审新条目")
        for iid in main_ids:
            rec = items[iid]
            self.assertEqual(rec["status"], "open", f"{iid} 被误核销")
            self.assertNotIn("resolution", rec)

    def test_missing_main_findings_rows_band_still_protects(self):
        # 主 run 产物行的 findings 字段损坏（覆盖行仍在 → 覆盖门解锁，
        # 但发现提取为空）→ 保护带仍保 28 条 open（双保险的第二道）
        path = self.proot / ".fenix" / "code-review" / f"out-{MAIN_RUN}.jsonl"
        rows = []
        # 覆盖行保留（file 字段在 → 覆盖 28 文件），findings 损坏（非列表
        # → 发现提取跳过）
        for f in self.main_files:
            rows.append({"file": f, "findings": "corrupted"})
        for f in self.remaining_files:
            rows.append({"file": f, "findings": []})
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
            encoding="utf-8")
        resume_finding = _finding(
            self.remaining_files[0], 99, prefix="续审新发现缺陷")
        result, runner = self._run_resume(
            self.remaining_files, resume_findings=resume_finding)
        self.assertTrue(result.success)
        items = self._items()
        for iid in self._main_item_ids():
            self.assertEqual(items[iid]["status"], "open", "保护带未保全链内新入账条目")
        self.assertEqual(result.snapshot_closed, 0)
        self.assertTrue(runner.logger.has("保护带保全 28 条"),
                        "保护带保全计数未留痕")

    def test_corrupt_main_product_empty_set_with_warning(self):
        # 祖先产物整体损坏（行均不可解析）→ 按空集并入观测集并 WARNING
        # 留痕；续审按「剃余失败回退全量清单」形态覆盖全 manifest 解锁覆盖门
        (self.proot / ".fenix" / "code-review" / f"out-{MAIN_RUN}.jsonl").write_text(
            "{broken json line\n\x00\x01another broken\n", encoding="utf-8")
        resume_finding = _finding(
            self.all_files[0], 0, prefix="续审新发现缺陷")
        result, runner = self._run_resume(
            self.all_files, resume_findings=resume_finding)
        self.assertTrue(runner.logger.has("产物行缺失或损坏"),
                        "祖先产物损坏未按空集留痕")
        items = self._items()
        for iid in self._main_item_ids():
            self.assertEqual(items[iid]["status"], "open", "保护带未兜底")
        self.assertEqual(result.snapshot_closed, 0)

    def test_pre_chain_item_still_writeoff(self):
        # 链前 3 天入账、本链未再观测的 open 条目：不被保护带误保，照常核销
        # （续审携一条新发现使观测集非空，核销分支可达；旧条目不在观测集内）
        old_id = self._seed_old_item()
        resume_finding = _finding(
            self.remaining_files[0], 0, prefix="续审新发现缺陷")
        result, runner = self._run_resume(
            self.remaining_files, resume_findings=resume_finding)
        items = self._items()
        rec = items[old_id]
        self.assertEqual(rec["status"], "resolved", "链前条目应被核销")
        self.assertEqual(rec.get("resolution"), "snapshot_closed")
        for iid in self._main_item_ids():
            self.assertEqual(items[iid]["status"], "open")
        self.assertEqual(result.snapshot_closed, 1)


class TestPlainFullRunNoBand(unittest.TestCase):
    def test_plain_run_writeoff_recent_unfixed_item(self):
        # 普通全仓 run（redispatch_of 为空）：无保护带，昨夜入账、本轮未再
        # 观测的未修条目照常核销（既有口径不变）
        proot = _make_repo()
        try:
            manifest = ["src/one.py"]
            fp = fingerprint("src/old.py", "correctness", "昨夜未修条目：日志轮转未清理")
            first_seen = _iso(_now() - timedelta(days=1))
            old_rec = {
                "item_id": hashlib.sha1(
                    f"{proot.name}|src/old.py|{fp}".encode()).hexdigest()[:12],
                "project": proot.name, "review_id": "code-review-yesterday",
                "review_kind": "scheduled", "reviewed_at": first_seen,
                "spec": "", "status": "open", "spec_name": None,
                "first_seen_at": first_seen, "last_seen_at": first_seen,
                "file": "src/old.py", "line": 3, "severity": "minor",
                "category": "correctness", "title": "昨夜未修条目：日志轮转未清理",
                "description": "d", "suggestion": "s", "evidence": "e",
                "fingerprint": fp,
            }
            path = proot / ".fenix" / "code-review" / "items.jsonl"
            path.write_text(json.dumps(old_rec, ensure_ascii=False) + "\n",
                            encoding="utf-8")
            finding = _finding("src/one.py", 0, prefix="本轮新发现缺陷")
            runner = _Runner(proot, "code-review-plain", [
                {"file": "src/one.py", "findings": [finding]}])
            result = run_code_review(
                runner, manifest, review_kind="scheduled", window_start=None,
                scope="full", redispatch_of=None)
            self.assertTrue(result.success)
            self.assertGreaterEqual(result.snapshot_closed, 1, "昨夜未修条目应照常核销")
            items = read_items(proot)
            self.assertEqual(items[old_rec["item_id"]]["status"], "resolved")
            self.assertEqual(
                items[old_rec["item_id"]].get("resolution"), "snapshot_closed")
            self.assertFalse(runner.logger.has("保护带保全"))
        finally:
            shutil.rmtree(str(proot), ignore_errors=True)


class TestResolveSnapshotProtectBand(unittest.TestCase):
    """resolve_snapshot 保护带单函数直调（无 runner）。"""

    def setUp(self):
        self.repo = _make_repo()

    def tearDown(self):
        shutil.rmtree(str(self.repo), ignore_errors=True)

    def _item(self, title, first_seen, status="open", file_="src/a.py",
              category="correctness", **kw):
        fp = kw.pop("fingerprint", None) or fingerprint(file_, category, title)
        rec = {
            "item_id": hashlib.sha1(
                f"{self.repo.name}|{file_}|{fp}".encode()).hexdigest()[:12],
            "project": self.repo.name, "review_id": "code-review-x",
            "review_kind": "scheduled", "reviewed_at": first_seen, "spec": "",
            "status": status, "spec_name": None, "first_seen_at": first_seen,
            "last_seen_at": first_seen, "file": file_, "line": 10,
            "severity": "major", "category": category, "title": title,
            "description": "d", "suggestion": "s", "evidence": "e",
            "fingerprint": fp,
        }
        rec.update(kw)
        return rec

    def _seed(self, recs):
        path = self.repo / ".fenix" / "code-review" / "items.jsonl"
        with path.open("w", encoding="utf-8") as f:
            for rec in recs:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def test_after_protect_not_closed(self):
        # first_seen_at 晚于保护时刻：不核销、状态与全部字段不变、protected=1
        rec = self._item("链内新入账：判空恒为真", _iso(_now() - timedelta(minutes=1)))
        self._seed([rec])
        counts = resolve_snapshot(
            self.repo, [], protect_first_seen_after=_iso(_now() - timedelta(hours=1)))
        self.assertEqual(counts["snapshot_closed"], 0)
        self.assertEqual(counts["protected"], 1)
        items = read_items(self.repo)
        out = items[rec["item_id"]]
        self.assertEqual(out["status"], "open")
        self.assertNotIn("resolution", out)
        self.assertEqual(out["first_seen_at"], rec["first_seen_at"])
        self.assertEqual(out["last_seen_at"], rec["last_seen_at"])
        self.assertEqual(out["fingerprint"], rec["fingerprint"])

    def test_before_protect_still_closed(self):
        # first_seen_at 早于保护时刻：照常核销（保护带只保链内新入账）
        rec = self._item("链前旧缺陷：连接未关闭", _iso(_now() - timedelta(days=3)))
        self._seed([rec])
        counts = resolve_snapshot(
            self.repo, [], protect_first_seen_after=_iso(_now() - timedelta(hours=1)))
        self.assertEqual(counts["snapshot_closed"], 1)
        self.assertEqual(counts["protected"], 0)
        out = read_items(self.repo)[rec["item_id"]]
        self.assertEqual(out["status"], "resolved")
        self.assertEqual(out.get("resolution"), "snapshot_closed")

    def test_unparseable_protect_no_band(self):
        # 保护时刻不可解析：按无保护带核销并 warn-once 留痕
        rec = self._item("保护锚坏档：越界读取", _iso(_now() - timedelta(minutes=1)))
        self._seed([rec])
        garbage = f"not-a-timestamp-{uuid.uuid4()}"
        with self.assertLogs("fenixd.code_review", level="WARNING") as cm:
            counts = resolve_snapshot(
                self.repo, [], protect_first_seen_after=garbage)
        self.assertEqual(counts["snapshot_closed"], 1, "不可解析锚应退化为无保护带")
        self.assertEqual(counts["protected"], 0)
        self.assertTrue(any("不可解析" in line for line in cm.output))

    def test_missing_first_seen_protected(self):
        # first_seen_at 缺失/不可解析：按受保护处理并留痕（宁锁勿白洗）
        rec = self._item("首见锚坏档：空指针解引用", _iso(_now() - timedelta(days=3)))
        del rec["first_seen_at"]
        self._seed([rec])
        with self.assertLogs("fenixd.code_review", level="WARNING") as cm:
            counts = resolve_snapshot(
                self.repo, [],
                protect_first_seen_after=_iso(_now() - timedelta(hours=1)))
        self.assertEqual(counts["snapshot_closed"], 0)
        self.assertEqual(counts["protected"], 1)
        self.assertTrue(
            any("first_seen_at 缺失或不可解析" in line for line in cm.output))
        self.assertEqual(read_items(self.repo)[rec["item_id"]]["status"], "open")

    def test_in_spec_and_ignored_unaffected(self):
        # in_spec / ignored 条目不受保护带影响（本就不核销，计数也不含它们）
        in_spec = self._item("已挂 SPEC：内存泄漏", _iso(_now()),
                             status="in_spec", spec_name="fix-cr-x")
        ignored = self._item("已忽略：误报样例", _iso(_now()), status="ignored")
        self._seed([in_spec, ignored])
        counts = resolve_snapshot(
            self.repo, [],
            protect_first_seen_after=_iso(_now() - timedelta(hours=1)))
        self.assertEqual(counts["snapshot_closed"], 0)
        self.assertEqual(counts["protected"], 0, "非 open 条目不进保护带计数")
        items = read_items(self.repo)
        self.assertEqual(items[in_spec["item_id"]]["status"], "in_spec")
        self.assertEqual(items[ignored["item_id"]]["status"], "ignored")

    def test_protected_item_not_migrated(self):
        # 被保护条目不参与相似对账领用：相似观测不迁移其指纹，字段全不变
        rec = self._item(
            "loadItems 的 useCallback 依赖遗漏 intl，切换语言后失败提示仍用旧语言",
            _iso(_now() - timedelta(minutes=1)))
        self._seed([rec])
        obs = [{
            "file": rec["file"], "category": rec["category"],
            "title": "loadProjects 的 useCallback 依赖列表遗漏 intl，失败提示可能用旧语言渲染",
            "fingerprint": fingerprint(
                rec["file"], rec["category"],
                "loadProjects 的 useCallback 依赖列表遗漏 intl，失败提示可能用旧语言渲染"),
        }]
        counts = resolve_snapshot(
            self.repo, obs,
            protect_first_seen_after=_iso(_now() - timedelta(hours=1)))
        self.assertEqual(counts["snapshot_closed"], 0)
        self.assertEqual(counts["protected"], 1)
        out = read_items(self.repo)[rec["item_id"]]
        self.assertEqual(out["fingerprint"], rec["fingerprint"], "被保护条目指纹不得被迁移")
        self.assertEqual(out["title"], rec["title"])
        self.assertEqual(out["status"], "open")


if __name__ == "__main__":
    unittest.main()
