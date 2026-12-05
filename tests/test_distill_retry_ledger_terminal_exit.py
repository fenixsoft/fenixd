"""test-distill-retry-ledger-terminal-exit — 蒸馏重试台账终局出口两组机制
（evo-distill-retry-ledger-terminal-exit 3.1）。

覆盖（对齐 SPEC 验收四条）：

- 归因签名注记（1.1）：登记行尾注记形态（cause=unrecognized_model + 被拒
  模型裸名 / 无识别签名 cause=unknown model=-）、不含 ISO 时刻、同一失败
  形态重复登记被整行幂等去重（append_todo_line 兼容）。
- 注记解析与兼容（1.2）：多条注记合并解析、行名解析（_retry_line_names）
  与勾选语义（_check_off_todo_line / _stale_distill_retry_lines）不受行尾
  注记影响。
- 判决复审改判（2.1）：双证据命中改判重派（勾选旧行 + adjudicated 注记 +
  pending 台账落盘）、成功证据缺一/窗外不命中、模型不一致/未配置保守跳过、
  R4 非瞬态反例（cause=unknown 与无注记存量行）、adjudicated 幂等（同一行
  至多改判一次）、pending 相交防重（只补注记不重派）、确定性门控拒绝只注
  记停循环、派发内部异常重登新行且旧行不改判、归档产物目录同样构成证据。
- 龄期封顶挂起（2.2）：超 14 天无相交 pending 转 suspended（停催办、退出
  stale）、suspended 行不改判、复位（移除注记重新计入催办）、pending 相交
  不封顶、注记失败 fail-open 仍催办、改判先于挂起。
- fail-open（R6）：pending 台账损坏、run 产物损坏/缺失、扫描异常、todo.md
  异常均按无证据/不改判收口，不阻塞检查点。

测试隔离：tmpdir 每用例新建；配置经项目级 ``.fenix/config.yaml`` 显式写入
（knowledge.model + enabled），项目级深合并覆盖用户级，无用户配置污染；
蒸馏源目录用 ``spec/archive/<名>`` 态（门控双态之一）；dispatcher 经
``dispatch_distill_batch(dispatcher=…)`` 注入替身绕开 pytest 环境守卫。
"""

import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import core.knowledge as kn

TODAY = date.today()
# 确定性区间（对齐 test_distill_retry_ledger_aging 同款口径）：真实时刻下
# D_MID 龄期恒在 (48h, 72h)——stale 且 warning；D_SUSP 龄期恒 (15d, 16d)
# ——超 RETRY_SUSPEND_AFTER（14d）；D_UNDER 恒 (13d, 14d)——未及封顶。
D_MID = (TODAY - timedelta(days=2)).isoformat()
D_OLD = (TODAY - timedelta(days=3)).isoformat()
D_SUSP = (TODAY - timedelta(days=15)).isoformat()
D_UNDER = (TODAY - timedelta(days=13)).isoformat()

N1 = "terminal-exit-alpha"
N2 = "terminal-exit-beta"
MODEL = "glm-test-model"
# 命中拒识形态的失败 reason（提取裸名 = glm-test-model，与配置 MODEL 一致）
REASON_UNREC = (
    "run 失败（exit 1）: stderr tail: [claude-code:unrecognized_model] "
    f"{MODEL} is not recognized"
)
REASON_PLAIN = "run 失败: 链接越出知识真相源目录"


def _line(names: str, reason: str = REASON_UNREC, note: "str | None" = None) -> str:
    """登记形态台账行（note=None 按生产侧 _build_distill_retry_note 组注记；
    note="" 为无注记存量行形态）。"""
    line = f"- [ ] knowledge-distill 重试：归档 {names} — {reason}"
    if note is None:
        note = kn._build_distill_retry_note(reason)
    if note:
        line = f"{line} {note}"
    return line


class _StubDispatcher:
    """dispatch_distill_batch 的 dispatcher 注入替身：记录调用、可控行为。

    dispatched=True 时复刻既有入口 DistillManager.dispatch 的 pending 台账
    落盘副作用（dispatch→_ledger_append 既有单测另行覆盖，此处只为支撑
    pending 相交防重断言的台账形态）。
    """

    def __init__(self, dispatched=True, exc=None):
        self.calls = []
        self.dispatched = dispatched
        self.exc = exc

    def dispatch(self, proot, names):
        self.calls.append((str(proot), list(names)))
        if self.exc is not None:
            raise self.exc
        if self.dispatched:
            with kn._pending_ledger_lock(proot):
                batches = kn._read_pending_ledger(proot)
                batches.append(
                    {"names": list(names), "queued_at": f"{TODAY.isoformat()}T00:00:00"}
                )
                kn._write_pending_ledger(proot, batches)
        return {"dispatched": bool(self.dispatched), "queued": list(names)}


class TerminalExitTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.root = Path(self.tmpdir)
        (self.root / ".fenix" / "logs").mkdir(parents=True)
        self.todo_path = self.root / ".fenix" / "todo.md"
        self.state_path = self.root / ".fenix" / "knowledge-distill-retry-state.json"

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_config(self, model=MODEL, enabled=True):
        """项目级配置（深合并覆盖用户级，隔离宿主真实配置）。"""
        lines = ["knowledge:", f"  enabled: {'true' if enabled else 'false'}"]
        if model:
            lines.append(f"  model: {model}")
        (self.root / ".fenix" / "config.yaml").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def _write_todo(self, *lines_with_dates) -> None:
        """按 (日期节, 行) 序写 todo.md（行归位指定日期节）。"""
        chunks = []
        for d, line in lines_with_dates:
            chunks.append(f"## {d}\n\n### 知识真相源\n{line}\n")
        self.todo_path.write_text("\n".join(chunks), encoding="utf-8")

    def _todo_text(self) -> str:
        return self.todo_path.read_text(encoding="utf-8")

    def _make_source(self, name=N1):
        """蒸馏源目录（门控双态 archive/ 侧）。"""
        (self.root / "spec" / "archive" / name).mkdir(parents=True, exist_ok=True)

    def _write_run_result(
        self, reg_date: str, archive: bool = False, ok_type: str = "result"
    ):
        """蒸馏批 run 产物（result 终态行，timestamp 落登记日当日正午）。"""
        runs = self.root / ".fenix" / "runs"
        if archive:
            runs = runs / "archive"
        runs.mkdir(parents=True, exist_ok=True)
        ev = {
            "type": ok_type,
            "names": [N1],
            "commit": "abc1234",
            "rounds": 1,
            "timestamp": f"{reg_date}T12:00:00",
        }
        (runs / "knowledge-distiller-run-1.jsonl").write_text(
            json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def _seed_pending(self, names=(N1,)):
        kn._write_pending_ledger(
            self.root, [{"names": list(names), "queued_at": f"{D_OLD}T00:00:00"}]
        )

    def _alerts(self) -> list:
        path = self.root / ".fenix" / "admin_alerts.json"
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))


# ── 1.1 归因签名注记登记 ─────────────────────────────────────────────


class TestNoteRegistration(TerminalExitTestBase):
    def test_register_appends_attribution_note(self):
        """登记命中拒识形态的失败：行尾注记携带 cause=unrecognized_model 与
        被拒模型裸名，且不含 ISO 时刻。"""
        kn._register_todo_retry(self.root, [N1], REASON_UNREC)
        text = self._todo_text()
        self.assertIn("cause=unrecognized_model", text)
        self.assertIn(f"model={MODEL}", text)
        line = [ln for ln in text.splitlines() if "knowledge-distill 重试" in ln][0]
        # 严格注记形态：仅 cause/model 两个确定性键、无第三键（即无 ISO 时刻）
        self.assertRegex(line, r"<!-- distill-retry: cause=[a-z_]+ model=\S+ -->$")

    def test_register_unknown_cause_fail_open(self):
        """无识别签名：cause=unknown model=-（fail-open，R2 改判不触发）。"""
        kn._register_todo_retry(self.root, [N1], REASON_PLAIN)
        text = self._todo_text()
        self.assertIn("cause=unknown", text)
        self.assertIn("model=-", text)

    def test_register_dedupe_same_failure_form(self):
        """同一失败形态重复登记不新增行（注记确定性字段，整行幂等去重兼容）。"""
        kn._register_todo_retry(self.root, [N1], REASON_UNREC)
        kn._register_todo_retry(self.root, [N1], REASON_UNREC)
        lines = [
            ln
            for ln in self._todo_text().splitlines()
            if "knowledge-distill 重试" in ln
        ]
        self.assertEqual(len(lines), 1, "重复登记被整行去重吞掉")

    def test_register_different_rejected_model_not_deduped(self):
        """被拒模型名不同 = 不同失败形态：各自成行（去重不被注记误吞）。"""
        reason_b = (
            "run 失败（exit 1）: stderr tail: [claude-code:unrecognized_model] "
            "other-model-x is not recognized"
        )
        kn._register_todo_retry(self.root, [N1], REASON_UNREC)
        kn._register_todo_retry(self.root, [N1], reason_b)
        lines = [
            ln
            for ln in self._todo_text().splitlines()
            if "knowledge-distill 重试" in ln
        ]
        self.assertEqual(len(lines), 2)
        models = {kn._parse_distill_retry_note(ln).get("model") for ln in lines}
        self.assertEqual(models, {MODEL, "other-model-x"}, "不同被拒模型各自成行")

    def test_note_model_strips_alias_suffix(self):
        """被拒名带会话档位别名后缀（[1M]）：注记存剥后裸名（与
        knowledge.model 配置同形，供改判侧精确比对）。"""
        note = kn._build_distill_retry_note(
            f"run 失败: [claude-code:unrecognized_model] {MODEL}[1M]"
        )
        self.assertIn(f"model={MODEL} -->", note)
        self.assertNotIn("[1M]", note)


# ── 1.2 注记解析与既有语义兼容 ───────────────────────────────────────


class TestNoteParsingCompat(TerminalExitTestBase):
    def test_parse_merges_multiple_notes(self):
        """多条注记逐条合并；同名键后者覆盖（状态迁移注记追加在行尾）。"""
        line = _line(N1) + " <!-- distill-retry: adjudicated=2026-12-01 -->"
        parsed = kn._parse_distill_retry_note(line)
        self.assertEqual(
            parsed,
            {
                "cause": "unrecognized_model",
                "model": MODEL,
                "adjudicated": "2026-12-01",
            },
        )

    def test_parse_absent_or_foreign_comment(self):
        """无注记 / 非 distill-retry 的 HTML 注释：均按空表收口。"""
        self.assertEqual(kn._parse_distill_retry_note(_line(N1, note="")), {})
        self.assertEqual(
            kn._parse_distill_retry_note("- [ ] 普通行 <!-- 其他注释 x=1 -->"), {}
        )

    def test_retry_line_names_ignores_trailing_note(self):
        """行名解析不受行尾注记影响（_RETRY_LINE_NAMES_RE 锚定行首）。"""
        line = _line(f"{N1}, {N2}")
        self.assertEqual(kn._retry_line_names(line), [N1, N2])
        self.assertEqual(
            kn._retry_line_names(line + " <!-- distill-retry: suspended=2026-12-01 -->"),
            [N1, N2],
        )

    def test_stale_scan_sees_annotated_line(self):
        """_stale_distill_retry_lines 对带注记的未勾选行照常计入（含日期）。"""
        self._write_todo((D_MID, _line(N1)))
        stale = kn._stale_distill_retry_lines(self.root)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0][1].isoformat(), D_MID)
        self.assertEqual(
            kn._parse_distill_retry_note(stale[0][0]).get("cause"),
            "unrecognized_model",
        )

    def test_check_off_preserves_note(self):
        """勾选回写保留行尾注记；已勾选行幂等跳过（勾选语义不变）。"""
        line = _line(N1)
        self._write_todo((D_MID, line))
        self.assertTrue(kn._check_off_todo_line(self.root, line))
        text = self._todo_text()
        self.assertIn("- [x]", text)
        self.assertIn("cause=unrecognized_model", text)
        self.assertFalse(kn._check_off_todo_line(self.root, line), "已勾选幂等跳过")


# ── 2.1 判决复审改判 ─────────────────────────────────────────────────


class TestAdjudication(TerminalExitTestBase):
    def _full_setup(self, reg_date=D_MID, archive=False):
        self._write_config()
        self._make_source()
        self._write_run_result(reg_date, archive=archive)
        line = _line(N1)
        self._write_todo((reg_date, line))
        stub = _StubDispatcher()
        return line, stub

    def test_full_evidence_redispatches_and_checks_off(self):
        """双证据齐备：经 dispatch_distill_batch 重派（替身记录调用）、旧行
        勾选 + adjudicated 注记、pending 台账同步落盘、退出 stale 不催办。"""
        line, stub = self._full_setup()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(stub.calls[0][1], [N1])
        text = self._todo_text()
        self.assertIn("- [x]", text)
        self.assertIn(
            f"<!-- distill-retry: adjudicated={TODAY.isoformat()} -->", text
        )
        self.assertIn("cause=unrecognized_model", text, "登记态注记保留")
        self.assertEqual(
            kn._read_pending_ledger(self.root)[0]["names"], [N1], "pending 台账落盘"
        )
        self.assertEqual(r.get("adjudicated"), [f"{N1}（登记 {D_MID}）"])
        self.assertNotIn(line, text.splitlines(), "旧行已勾选变形退出 stale")
        self.assertEqual(self._alerts(), [], "改判行不再催办")

    def test_archived_run_artifact_counts_as_evidence(self):
        """成功证据在 .fenix/runs/archive/ 归档目录同样命中。"""
        line, stub = self._full_setup(archive=True)
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(len(stub.calls), 1)

    def test_missing_success_evidence_keeps_reminder(self):
        """同车道登记日窗无成功终态行：不改判，行保留催办（R2 缺一不改判）。"""
        line, stub = self._full_setup()
        shutil.rmtree(self.root / ".fenix" / "runs")
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertNotIn("adjudicated", self._todo_text())
        self.assertTrue(r["reminded"], "证据缺失行仍催办")

    def test_evidence_outside_registration_window_skipped(self):
        """成功终态行 timestamp 落登记日窗之外（次日）：不构成同窗证据。"""
        self._write_config()
        self._make_source()
        other_day = (date.fromisoformat(D_MID) + timedelta(days=1)).isoformat()
        self._write_run_result(other_day)
        line = _line(N1)
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertNotIn("adjudicated", self._todo_text())

    def test_model_mismatch_skips(self):
        """被拒模型名与当前 knowledge.model 不一致：保守不改判（R4）。"""
        self._write_config(model="another-model-y")
        self._make_source()
        self._write_run_result(D_MID)
        self._write_todo((D_MID, _line(N1)))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertTrue(r["reminded"])

    def test_model_unconfigured_skips(self):
        """knowledge.model 未配置：视为无同模型证据，不改判（fail-open）。"""
        self._write_config(model=None)
        self._make_source()
        self._write_run_result(D_MID)
        self._write_todo((D_MID, _line(N1)))
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])

    def test_non_transient_cause_skips(self):
        """R4 反例：cause=unknown（非瞬态面）不改判——证据齐备也不重派。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = _line(N1, reason=REASON_PLAIN)
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertNotIn("adjudicated", self._todo_text())

    def test_legacy_line_without_note_skips(self):
        """无注记存量行（本 SPEC 之前登记）：归因不可验，保守不改判。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = _line(N1, note="")
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])

    def test_adjudicated_note_is_idempotent(self):
        """同一行至多改判一次：带 adjudicated 注记的行复审跳过、不重复派发。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = (
            _line(N1)
            + f" <!-- distill-retry: adjudicated={(TODAY - timedelta(days=1)).isoformat()} -->"
        )
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [], "已改判行不得重复派发")
        self.assertEqual(
            kn._parse_distill_retry_note(
                [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
            ).get("adjudicated"),
            (TODAY - timedelta(days=1)).isoformat(),
            "既有 adjudicated 注记不被覆盖",
        )

    def test_pending_intersect_annotates_without_redispatch(self):
        """pending 台账已有相交批次：只补注记不重复派发（防「已派发未注记」
        崩溃窗口），行未勾选仍欠账催办。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = _line(N1)
        self._write_todo((D_MID, line))
        self._seed_pending()
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [], "pending 相交不得重复派发")
        cur = [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        self.assertIn("[ ]", cur, "只补注记不勾选")
        self.assertIn(f"adjudicated={TODAY.isoformat()}", cur)
        self.assertTrue(r["reminded"], "行仍欠账继续催办")
        # 第二周期：adjudicated 幂等 + pending 相交双防重，零派发
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])

    def test_gate_rejection_annotates_without_checkoff(self):
        """确定性门控拒绝（蒸馏源目录缺失）：只追加注记停止 300s 循环重试，
        行保留催办；后续周期不再重试派发。"""
        self._write_config()
        self._write_run_result(D_MID)  # 不建源目录 → archive-dir-missing
        line = _line(N1)
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [], "门控拒绝发生在派发入口内，替身不达")
        cur = [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        self.assertIn("[ ]", cur)
        self.assertIn(f"adjudicated={TODAY.isoformat()}", cur)
        self.assertTrue(r["reminded"])
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [], "注记后不再循环重试")

    def test_dispatch_error_reregisters_new_line_without_adjudication(self):
        """派发入口内部异常：旧行不改判（下周期重试），入口既有失败路径
        重登新行（注记按新 reason 归因 cause=unknown）。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = _line(N1)
        self._write_todo((D_MID, line))
        stub = _StubDispatcher(exc=RuntimeError("boom"))
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(len(stub.calls), 1)
        text = self._todo_text()
        self.assertTrue(line in text.splitlines(), "旧行未勾选未注记（下周期重试）")
        self.assertNotIn("adjudicated", text)
        self.assertIn("派发失败: boom", text, "入口既有路径重登新行")
        new_line = [ln for ln in text.splitlines() if "派发失败" in ln][0]
        self.assertEqual(
            kn._parse_distill_retry_note(new_line).get("cause"), "unknown"
        )
        self.assertTrue(r["reminded"])


# ── 2.2 龄期封顶挂起 ─────────────────────────────────────────────────


class TestSuspension(TerminalExitTestBase):
    def test_over_threshold_suspends_and_stops_reminder(self):
        """超 14 天且无相交 pending：追加 suspended 注记并退出 stale——封顶
        轮发射该行最后一次催办（major），自下一检查点起催办停发。"""
        line = _line(N1)
        self._write_todo((D_SUSP, line))
        r = kn.check_retry_ledger_age(self.root)
        self.assertTrue(r["reminded"], "封顶轮为该行最后一次催办发射")
        self.assertEqual(len(self._alerts()), 1)
        cur = [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        self.assertIn(f"<!-- distill-retry: suspended={TODAY.isoformat()} -->", cur)
        self.assertIn("[ ]", cur, "挂起不勾选，台账行保留")
        self.assertEqual(r.get("suspended"), [f"{N1}（登记 {D_SUSP}）"])
        # 下一检查点：suspended 行已剔除，不再催办
        r2 = kn.check_retry_ledger_age(self.root)
        self.assertFalse(r2["reminded"])
        self.assertEqual(len(self._alerts()), 1, "挂起后停止催办发射")

    def test_under_threshold_not_suspended(self):
        """未及阈值（13 天）：不挂起，照常催办（major，>72h）。"""
        self._write_todo((D_UNDER, _line(N1)))
        r = kn.check_retry_ledger_age(self.root)
        self.assertTrue(r["reminded"])
        self.assertNotIn("suspended", kn._parse_distill_retry_note(
            [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        ))
        self.assertEqual(self._alerts()[0]["severity"], "major")

    def test_suspended_excluded_from_subsequent_scans(self):
        """suspended 行退出 stale 集合：后续扫描不催办、不参与指纹/升级。"""
        line = _line(N1)
        self._write_todo((D_SUSP, line))
        kn.check_retry_ledger_age(self.root)
        self.assertEqual(len(self._alerts()), 1)
        r2 = kn.check_retry_ledger_age(self.root)
        self.assertFalse(r2["reminded"])
        self.assertNotIn("suppressed", r2, "stale 为空走空表早退，非节流抑制")
        self.assertEqual(len(self._alerts()), 1, "挂起后零发射")

    def test_reset_by_removing_note_resumes_reminder(self):
        """复位：人工移除 suspended 注记后重新计入催办（行文本变化 → 指纹
        变化放行；跨日检查点发射复位轮催办，随后重新封顶）。"""
        line = _line(N1)
        self._write_todo((D_SUSP, line))
        kn.check_retry_ledger_age(self.root)
        self.assertEqual(len(self._alerts()), 1)
        # 人工复位：整行回退为无挂起注记形态；下一（跨日）检查点重新计入
        self._write_todo((D_SUSP, line))
        tomorrow = kn.now_local() + timedelta(days=1)
        with mock.patch.object(kn, "now_local", return_value=tomorrow):
            r = kn.check_retry_ledger_age(self.root)
        self.assertTrue(r["reminded"], "复位后重新计入催办")
        self.assertEqual(len(self._alerts()), 2)
        # 复位轮催办后因仍超龄且无自动重试路径被重新封顶（挂起后置于发射）
        cur = [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        self.assertIn("suspended=", cur)

    def test_suspended_line_skips_adjudication(self):
        """suspended 行不参与改判：双证据齐备也不重派（R3）。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_SUSP)
        line = _line(N1) + " <!-- distill-retry: suspended=2026-11-20 -->"
        self._write_todo((D_SUSP, line))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertFalse(r["reminded"], "suspended 行零催办")

    def test_pending_intersect_blocks_suspension(self):
        """pending 台账有相交批次（自动重试路径在册）：不封顶，继续催办。"""
        self._seed_pending()
        self._write_todo((D_SUSP, _line(N1)))
        r = kn.check_retry_ledger_age(self.root)
        self.assertTrue(r["reminded"])
        cur = [ln for ln in self._todo_text().splitlines() if N1 in ln][0]
        self.assertNotIn("suspended=", cur)

    def test_adjudication_precedes_suspension(self):
        """改判复审先于挂起判定：超龄行若双证据齐备，先改判重派而非封顶。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_SUSP)
        line = _line(N1)
        self._write_todo((D_SUSP, line))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(len(stub.calls), 1, "本可改判的行不被先封顶")
        self.assertEqual(r.get("adjudicated"), [f"{N1}（登记 {D_SUSP}）"])
        self.assertNotIn("suspended", self._todo_text())

    def test_annotation_failure_fail_open_keeps_reminder(self):
        """挂起注记写盘失败：fail-open 保持现行为仍催办，下周期重试。"""
        self._write_todo((D_SUSP, _line(N1)))
        with mock.patch.object(
            kn, "_annotate_todo_retry_line", return_value=False
        ):
            r = kn.check_retry_ledger_age(self.root)
        self.assertTrue(r["reminded"], "注记失败不丢催办")
        self.assertEqual(r.get("suspended"), None)


# ── R6 fail-open ─────────────────────────────────────────────────────


class TestFailOpen(TerminalExitTestBase):
    def test_corrupt_pending_ledger_treated_empty(self):
        """pending 台账损坏：按空表收口 → 相交检测不命中，改判照常派发。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        self._write_todo((D_MID, _line(N1)))
        (self.root / ".fenix" / "knowledge-distill-pending.json").write_text(
            "{not-json", encoding="utf-8"
        )
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(len(stub.calls), 1, "台账损坏按无相交批次收口")

    def test_corrupt_run_artifact_no_evidence(self):
        """run 产物损坏（非 JSON 行）：按无证据收口，不改判不异常。"""
        self._write_config()
        self._make_source()
        runs = self.root / ".fenix" / "runs"
        runs.mkdir(parents=True)
        (runs / "knowledge-distiller-run-1.jsonl").write_text(
            "garbage line\n\x00\xff bad bytes\n", encoding="utf-8", errors="replace"
        )
        self._write_todo((D_MID, _line(N1)))
        stub = _StubDispatcher()
        r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertTrue(r["reminded"])

    def test_scanner_exception_fails_open(self):
        """证据扫描自身异常：按无证据收口（R6），检查点不阻塞。"""
        self._write_todo((D_MID, _line(N1)))
        stub = _StubDispatcher()
        with mock.patch.object(
            kn, "_distill_result_dates", side_effect=OSError("scan exploded")
        ):
            r = kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])
        self.assertTrue(r["reminded"])

    def test_missing_todo_fail_open(self):
        """todo.md 缺失：空表收口零动作，返回既有契约形态。"""
        r = kn.check_retry_ledger_age(self.root)
        self.assertEqual(r, {"reminded": False, "stale": [], "closed": []})

    def test_unreadable_todo_annotation_fails_open(self):
        """todo.md 不可读（非 UTF-8）：注记回写 fail-open 返回 False，
        行保留催办。"""
        self.todo_path.write_bytes(b"- [ ] knowledge-distill \xff\xfe broken\n")
        ok = kn._annotate_todo_retry_line(
            self.root, "- [ ] knowledge-distill �\xfe broken", "<!-- x -->"
        )
        self.assertFalse(ok)

    def test_line_name_parse_failure_never_dispatches(self):
        """行名解析失败：不派发（空名单交给空批防御），保守收口。"""
        self._write_config()
        self._make_source()
        self._write_run_result(D_MID)
        line = (
            "- [ ] knowledge-distill 重试：异常形态行 "
            "<!-- distill-retry: cause=unrecognized_model model=glm-test-model -->"
        )
        self._write_todo((D_MID, line))
        stub = _StubDispatcher()
        kn.check_retry_ledger_age(self.root, dispatcher=stub)
        self.assertEqual(stub.calls, [])


if __name__ == "__main__":
    unittest.main()
