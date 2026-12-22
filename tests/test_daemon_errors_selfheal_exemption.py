"""test_daemon_errors_selfheal_exemption.py — 自愈签名豁免与源头聚合测试
（evo-daemon-errors-selfheal-exemption tasks 1.1/1.2/2.1/3.1）

覆盖：
- ① WIP 重叠签名重复 ERROR 不产生 critical 且日志行保留（豁免只压制升级）。
- ② 非豁免签名（新错误形态 / 同前缀不同组件）仍正常升级。
- ③ merge-back 重试窗口内重复拦截聚合：3 次拦截仅 1 条 ERROR + 2 条聚合 INFO。
- ④ 豁免命中计数可读（get_selfheal_exempt_hit_counts 审计面）。

admin_monitor 经 __new__ 直构 + 日志 fixture 驱动（对齐
test_codefix_conn_error_cooldown / test_admin_dispatch_escalation 形态）；
_wip_overlap_gate 经 __new__ 直构 + 探针 stub 驱动（零真实 git 触达）。
"""

import json
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.pm_engine.promotion import TASKS_LINT_MSG_PREFIX  # noqa: E402

# /tmp 可能被外部清扫进程周期性清空。统一用仓库内 .history/tmp（gitignored）。
_HISTORY_TMP = Path(__file__).resolve().parent.parent / ".history" / "tmp"
_HISTORY_TMP.mkdir(parents=True, exist_ok=True)


def _mkdtemp(prefix: str) -> str:
    import tempfile
    return tempfile.mkdtemp(prefix=prefix, dir=str(_HISTORY_TMP))


WIP_BLOCK_PREFIX = (
    "Merge-back blocked by WIP overlap precheck (policy=escalate)"
)
PROMOTION_LINT_PREFIX = "Promotion lint failed"


class _RecLogger:
    """收集 info/warning/error 调用的替身 logger（按级别分桶留断言基底）。"""

    def __init__(self):
        self.infos = []
        self.warnings = []
        self.errors = []

    def info(self, component, msg, *a, **k):
        self.infos.append((component, msg))

    def warning(self, component, msg, *a, **k):
        self.warnings.append((component, msg))

    def error(self, component, msg, *a, **k):
        self.errors.append((component, msg))


def _make_monitor(tmp_path):
    """__new__ 直构 AdminMonitor（对齐既有 daemon_errors 测试形态）。"""
    from core.admin_monitor import AdminMonitor
    from core.admin_store import AdminStore

    mon = AdminMonitor.__new__(AdminMonitor)
    mon.project_root = Path(tmp_path)
    mon.logger = _RecLogger()
    mon.store = AdminStore(Path(tmp_path), None)
    # _started_at 拨远：关闭重启冷却窗（长驻 daemon 常态），豁免分支直判
    mon._started_at = time.time() - 24 * 3600
    mon._daemon_fp_escalated_at = {}
    mon._daemon_fp_last_failure = {}
    return mon


def _write_error_log(tmp_path, entries):
    """写入 fenix-harness.log 形态的单行 JSON ERROR 序列（[(component, msg, ts)]）。"""
    log = Path(tmp_path) / ".fenix" / "logs" / "fenix-harness.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for component, msg, ts in entries:
        lines.append(json.dumps({
            "level": "ERROR",
            "timestamp": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "component": component,
            "message": msg,
        }, ensure_ascii=False))
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log


class TestSelfHealSignatureExemption(unittest.TestCase):
    """daemon_errors 自愈签名豁免（spec R1/R3，tasks 1.1/1.2）。"""

    def test_1_wip_overlap_repeat_errors_exempted_and_log_kept(self):
        """①WIP 重叠签名窗口内复现 2 次：不升级、ERROR 日志行原样保留。"""
        now = time.time()
        msg = (
            f"{WIP_BLOCK_PREFIX}: 2 main-tree tracked file(s) with uncommitted "
            "changes overlap branch 'fenix/x-123' changes: ['a.py']. 处置：提交或 stash"
        )
        tmp = Path(_mkdtemp("selfheal-wip-"))
        _write_error_log(tmp, [
            ("worktree_manager", msg, now - 120),
            ("worktree_manager", msg, now - 25),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(signals, [], "豁免签名重复 ERROR MUST 跳过 critical 升级")
        # 1.2：日志行原样保留（豁免不删/不改写 daemon 日志）
        raw = (tmp / ".fenix" / "logs" / "fenix-harness.log").read_text(encoding="utf-8")
        self.assertEqual(raw.count('"level": "ERROR"'), 2, "ERROR 日志行 MUST 保留")
        self.assertEqual(raw.count(WIP_BLOCK_PREFIX), 2)
        # 升级面零产出：无 critical 文案经 logger 落痕
        self.assertFalse(mon.logger.errors)

    def test_2_non_exempt_new_signature_still_escalates(self):
        """②非豁免签名（构造新错误形态）窗口内复现 2 次：照常升级 critical。"""
        now = time.time()
        msg = "unrecognized_model provider=glm request_id=~ stream aborted"
        tmp = Path(_mkdtemp("selfheal-new-"))
        _write_error_log(tmp, [
            ("agent_runner", msg, now - 60),
            ("agent_runner", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(len(signals), 1, "非豁免签名 MUST 照常升级")
        sig = signals[0]
        self.assertEqual(sig["signal_type"], "daemon_errors")
        self.assertIn("建议检查根因并重启 daemon", sig["description"])
        for _c, m in mon.logger.infos:
            self.assertNotIn("自愈签名豁免", m, "非豁免指纹 MUST NOT 落豁免留痕")

    def test_2b_same_prefix_wrong_component_still_escalates(self):
        """②b 同前缀异组件（component 等值失配）：不命中豁免，照常升级。"""
        now = time.time()
        msg = f"{WIP_BLOCK_PREFIX}: overlap ['a.py']"
        tmp = Path(_mkdtemp("selfheal-comp-"))
        _write_error_log(tmp, [
            ("pm_engine", msg, now - 60),
            ("pm_engine", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            len(signals), 1,
            "组件不匹配（worktree_manager 之外）MUST NOT 享受豁免",
        )

    def test_2c_promotion_lint_signature_exempted(self):
        """②c promotion lint 签名（注册表第 2 条）：重复 ERROR 同样豁免。"""
        now = time.time()
        msg = f"{PROMOTION_LINT_PREFIX} 'spec-x': {TASKS_LINT_MSG_PREFIX}"
        tmp = Path(_mkdtemp("selfheal-plint-"))
        _write_error_log(tmp, [
            ("pm_engine", msg, now - 64),
            ("pm_engine", msg, now - 63),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(signals, [], "promotion lint 签名 MUST 豁免升级")
        self.assertTrue(
            any("promotion-lint-failed" in m for _c, m in mon.logger.infos),
            "豁免命中 MUST 落 INFO 留痕（含签名名）",
        )

    def test_4_exempt_hit_counter_readable(self):
        """④豁免命中计数可读：审计面按签名累计命中次数。"""
        now = time.time()
        wip_msg = f"{WIP_BLOCK_PREFIX}: overlap ['a.py']"
        lint_msg = f"{PROMOTION_LINT_PREFIX} 'spec-y': err"
        tmp = Path(_mkdtemp("selfheal-count-"))
        _write_error_log(tmp, [
            ("worktree_manager", wip_msg, now - 120),
            ("worktree_manager", wip_msg, now - 100),
            ("pm_engine", lint_msg, now - 60),
            ("pm_engine", lint_msg, now - 50),
        ])
        mon = _make_monitor(tmp)
        self.assertEqual(mon.get_selfheal_exempt_hit_counts(), {})

        mon._detect_daemon_errors(now)

        counts = mon.get_selfheal_exempt_hit_counts()
        # 命中语义 = 指纹级豁免决策（逐指纹循环内 append 前判定，每检测轮每
        # 指纹至多 +1），非按日志条数——窗口内 2 条同签名 ERROR 聚合为该指纹
        # 的一次豁免决策
        self.assertEqual(
            counts.get("wip-overlap-precheck-escalate"), 1,
            "WIP 签名该指纹本轮豁免决策计 1 次",
        )
        self.assertEqual(counts.get("promotion-lint-failed"), 1)
        # 只读副本：外部改写不回灌实例计数器
        counts["wip-overlap-precheck-escalate"] = 999
        self.assertEqual(
            mon.get_selfheal_exempt_hit_counts().get("wip-overlap-precheck-escalate"),
            1,
        )


class TestProviderFailureSelfhealSignatures(unittest.TestCase):
    """provider 链失败族签名（evo-provider-failure-selfheal-signatures 3.1）。

    message_contains 双子串 AND：稳定无样本文案「0 rounds（无 API 往返样本）」
    + provider 标记（带上下文 token 的 402/429、Insufficient Balance、
    unrecognized_model、model-chain-unavailable），component 等值，无前缀键。
    """

    NO_SAMPLE = "0 rounds（无 API 往返样本）"

    def _provider_msg(self, run_id: str, latency_line: str, tail: str) -> str:
        return (
            "run failed: claude CLI failed: Exit code: 1 | latency: "
            f"run {run_id}: {latency_line} | stderr_tail: {tail}"
        )

    def _assert_provider_hit_count(self, mon, expected_name, expected_count):
        counts = mon.get_selfheal_exempt_hit_counts()
        self.assertEqual(
            counts.get(expected_name), expected_count,
            f"签名 {expected_name} 命中计数 MUST 为 {expected_count}（审计面）",
        )

    # ① code-fix 组件「402 Insufficient Balance + 0 rounds」不升级且日志保留
    def test_1_codefix_402_insufficient_balance_exempted(self):
        now = time.time()
        msg = self._provider_msg(
            "code-fix-1795986223", self.NO_SAMPLE,
            "API Error 402: Insufficient Balance",
        )
        tmp = Path(_mkdtemp("provider-codefix-402-"))
        _write_error_log(tmp, [
            ("code-fix", msg, now - 120),
            ("code-fix", msg, now - 25),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            signals, [],
            "code-fix 0-rounds+Insufficient Balance MUST 豁免 daemon_errors 升级",
        )
        raw = (tmp / ".fenix" / "logs" / "fenix-harness.log").read_text(encoding="utf-8")
        self.assertEqual(raw.count('"level": "ERROR"'), 2, "ERROR 日志行 MUST 保留")
        self.assertIn("Insufficient Balance", raw)
        self.assertFalse(mon.logger.errors, "豁免 MUST NOT 产 critical 文案")
        counts = mon.get_selfheal_exempt_hit_counts()
        provider_hits = {
            k: v for k, v in counts.items() if k.startswith("provider-failure-")
        }
        self.assertEqual(
            sum(provider_hits.values()), 1,
            "豁免命中计数 MUST +1（按指纹每检测轮至多一次）",
        )
        self.assertTrue(
            any(
                "自愈签名豁免" in m and "provider-failure-" in m
                for _c, m in mon.logger.infos
            ),
            "豁免命中 MUST 落 INFO 留痕（含签名名）",
        )

    # ② Fenix Harness 组件 unrecognized_model 形态不升级
    def test_2_fenixd_unrecognized_model_exempted(self):
        now = time.time()
        msg = self._provider_msg(
            "fenix-harness-1795987000", self.NO_SAMPLE,
            "[claude-code:unrecognized_model] model glm-4.6 not found",
        )
        tmp = Path(_mkdtemp("provider-fenix-harness-um-"))
        _write_error_log(tmp, [
            ("fenixd", msg, now - 60),
            ("fenixd", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            signals, [],
            "Fenix Harness 0-rounds+unrecognized_model MUST 豁免 daemon_errors 升级",
        )
        self._assert_provider_hit_count(
            mon, "provider-failure-fenixd-unrecognized-model", 1,
        )

    # ③ 负例：rounds>0 的真实 run 失败仍正常升级
    def test_3_real_failure_with_rounds_still_escalates(self):
        now = time.time()
        msg = self._provider_msg(
            "code-fix-1795988000",
            "142 rounds, median 3.2s, p90 78s, max 185s, stalls>60s=15 (26%)",
            "API Error 402: Insufficient Balance",
        )
        tmp = Path(_mkdtemp("provider-real-fail-"))
        _write_error_log(tmp, [
            ("code-fix", msg, now - 60),
            ("code-fix", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            len(signals), 1,
            "rounds>0 的真实产品缺陷失败 MUST 不命中 0-rounds 签名、照常升级",
        )
        self.assertEqual(signals[0]["signal_type"], "daemon_errors")
        self.assertIn("建议检查根因并重启 daemon", signals[0]["description"])
        self.assertEqual(mon.get_selfheal_exempt_hit_counts(), {})

    # ⑤ message_contains 列表部分命中不豁免（两个方向）
    def test_5_partial_message_contains_not_exempted(self):
        now = time.time()
        # 方向 a：有 0-rounds 文案但无 provider 标记
        no_provider = self._provider_msg(
            "code-fix-1795988100", self.NO_SAMPLE, "connection reset by peer",
        )
        tmp_a = Path(_mkdtemp("provider-partial-a-"))
        _write_error_log(tmp_a, [
            ("code-fix", no_provider, now - 60),
            ("code-fix", no_provider, now - 30),
        ])
        mon_a = _make_monitor(tmp_a)
        self.assertEqual(
            len(mon_a._detect_daemon_errors(now)), 1,
            "仅 0-rounds 文案无 provider 标记 MUST NOT 豁免",
        )

        # 方向 b：有 provider 标记但 rounds>0（无 0-rounds 文案）
        provider_only = self._provider_msg(
            "code-fix-1795988200",
            "57 rounds, median 2.0s, p90 30s, max 61s, stalls>60s=1 (2%)",
            "API Error 429: rate limit exceeded",
        )
        tmp_b = Path(_mkdtemp("provider-partial-b-"))
        _write_error_log(tmp_b, [
            ("code-fix", provider_only, now - 60),
            ("code-fix", provider_only, now - 30),
        ])
        mon_b = _make_monitor(tmp_b)
        self.assertEqual(
            len(mon_b._detect_daemon_errors(now)), 1,
            "仅 provider 标记无 0-rounds 文案 MUST NOT 豁免",
        )

    # ④ 既有两条前缀签名回归不变
    def test_4_legacy_prefix_signatures_regression(self):
        from core.admin_monitor import _match_selfheal_signature

        self.assertEqual(
            _match_selfheal_signature(
                "worktree_manager", f"{WIP_BLOCK_PREFIX}: overlap ['a.py']",
            )["name"],
            "wip-overlap-precheck-escalate",
        )
        self.assertEqual(
            _match_selfheal_signature(
                "pm_engine", f"{PROMOTION_LINT_PREFIX} 'spec-x': err",
            )["name"],
            "promotion-lint-failed",
        )
        # 前缀未命中（同组件其他 ERROR）MUST 不豁免
        self.assertIsNone(
            _match_selfheal_signature("worktree_manager", "unrelated error"),
        )
        self.assertIsNone(
            _match_selfheal_signature("pm_engine", "promotion lint passed"),
        )

    # ⑥ 仅 component+message_contains（无 message_prefix）匹配不抛异常、
    #    双子串全命中才豁免（message_prefix 转可选的 sig.get 缺省语义回归）
    def test_6_prefix_optional_and_semantics(self):
        from core.admin_monitor import _match_selfheal_signature

        base = (
            "run failed: claude CLI failed | latency: run code-fix-1: "
            f"{self.NO_SAMPLE} | stderr_tail: "
        )
        # 单子串不命中（AND 语义）
        self.assertIsNone(
            _match_selfheal_signature("code-fix", base + "timeout"),
        )
        # 双子串全命中 → 命中 provider 族条目（无 message_prefix 键，零异常）
        hit = _match_selfheal_signature(
            "code-fix", base + "model-chain-unavailable",
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["name"], "provider-failure-code-fix-model-chain-unavailable")
        self.assertNotIn("message_prefix", hit)
        # 组件等值仍为必要维度
        self.assertIsNone(
            _match_selfheal_signature(
                "agent_runner", base + "model-chain-unavailable",
            ),
        )


class TestProviderChainExemptionSupplement(unittest.TestCase):
    """provider 链失败豁免签名族补全两条（evo-add-daemon-errors-provider-chain-exemption 2.1）。

    对应两起实测误报的补全形态：
    - 11-27 code-fix marker-only（只含 [model-chain-unavailable]、无 0 rounds
      文案——provider 族双 marker AND 不命中，新增单锚条目承接）；
    - 11-28 Fenix Harness 产物缺失 0-rounds 死（「产物文件未写出」+ 完整稳定文案
      「0 rounds（无 API 往返样本）」、无任何 provider 标记）。
    外加防过宽负例与注册表结构回归。
    """

    ZERO_ROUNDS = "0 rounds（无 API 往返样本）"

    def _codefix_marker_only_msg(self, run_id="code-fix-1795811476"):
        return (
            f"code-fix run 失败（run {run_id}）: [model-chain-unavailable] "
            "车道 code-fix（spec=code-review-fix）链上全部 2 个候选处于"
            "冷却/不可用（未启动进程）"
        )

    def _evo_zero_rounds_msg(self, run_id="evo-1795890520", rounds_line=None):
        tail = rounds_line or self.ZERO_ROUNDS
        return (
            f"自进化分析 run {run_id} 失败（水位不推进）: 产物文件未写出: "
            "[Errno 2] No such file or directory（CLI 退出异常: claude CLI "
            f"failed: Exit code: 1 | latency: run {run_id}: {tail}）"
        )

    # ① 11-27 实测形态：code-fix marker-only 重复 ERROR 不升级
    def test_1_codefix_marker_only_exempted(self):
        now = time.time()
        msg = self._codefix_marker_only_msg()
        tmp = Path(_mkdtemp("supp-codefix-marker-"))
        _write_error_log(tmp, [
            ("code-fix", msg, now - 120),
            ("code-fix", msg, now - 25),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            signals, [],
            "11-27 code-fix marker-only 形态（无 0 rounds 文案）MUST 豁免升级",
        )
        raw = (tmp / ".fenix" / "logs" / "fenix-harness.log").read_text(encoding="utf-8")
        self.assertEqual(raw.count('"level": "ERROR"'), 2, "ERROR 日志行 MUST 保留")
        self.assertFalse(mon.logger.errors, "豁免 MUST NOT 产 critical 文案")
        counts = mon.get_selfheal_exempt_hit_counts()
        self.assertEqual(
            counts.get("codefix-chain-unavailable-marker-only"), 1,
            "新条目豁免决策 MUST +1（按指纹每检测轮至多一次）",
        )
        self.assertTrue(
            any(
                "自愈签名豁免" in m and "codefix-chain-unavailable-marker-only" in m
                for _c, m in mon.logger.infos
            ),
            "豁免命中 MUST 落 INFO 留痕（含签名名）",
        )

    # ② 11-28 实测形态：Fenix Harness 产物缺失+0 rounds（无 provider 标记）不升级
    def test_2_evo_product_missing_zero_rounds_exempted(self):
        now = time.time()
        msg = self._evo_zero_rounds_msg()
        tmp = Path(_mkdtemp("supp-evo-0r-"))
        _write_error_log(tmp, [
            ("fenixd", msg, now - 60),
            ("fenixd", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            signals, [],
            "11-28 Fenix Harness 产物缺失+0-rounds 形态（无 provider 标记）MUST 豁免升级",
        )
        counts = mon.get_selfheal_exempt_hit_counts()
        self.assertEqual(counts.get("evo-product-missing-zero-rounds"), 1)
        # 不误入既有 provider 族条目（无 provider 标记）
        self.assertEqual(
            {k for k in counts if k.startswith("provider-failure-")}, set(),
            "无 provider 标记 MUST NOT 命中 provider 族条目",
        )

    # ③ 防过宽负例：evo 真契约失败（rounds>0）仍升级
    def test_3_evo_real_contract_failure_still_escalates(self):
        now = time.time()
        msg = self._evo_zero_rounds_msg(
            run_id="evo-1795890600",
            rounds_line="142 rounds, median 3.2s, p90 78s, max 185s",
        )
        tmp = Path(_mkdtemp("supp-evo-real-"))
        _write_error_log(tmp, [
            ("fenixd", msg, now - 60),
            ("fenixd", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            len(signals), 1,
            "evo 真契约失败（有 API 往返样本）MUST NOT 豁免、照常升级",
        )
        self.assertEqual(signals[0]["signal_type"], "daemon_errors")
        self.assertIn("建议检查根因并重启 daemon", signals[0]["description"])
        self.assertEqual(mon.get_selfheal_exempt_hit_counts(), {})

    # ③b 防过宽负例：裸「10 rounds」文案不得被 evo 条目豁免
    # （「10 rounds」含子串「0 rounds」——若锚退化为裸「0 rounds」本例必误豁免，
    # 即 design 明令禁止的双向护栏）
    def test_3b_bare_10_rounds_not_exempted(self):
        now = time.time()
        msg = self._evo_zero_rounds_msg(
            run_id="evo-1795890700",
            rounds_line="10 rounds, median 2.8s, p90 41s",
        )
        tmp = Path(_mkdtemp("supp-evo-10r-"))
        _write_error_log(tmp, [
            ("fenixd", msg, now - 60),
            ("fenixd", msg, now - 30),
        ])
        mon = _make_monitor(tmp)

        signals = mon._detect_daemon_errors(now)

        self.assertEqual(
            len(signals), 1,
            "裸「10 rounds」文案 MUST NOT 命中完整稳定文案锚、照常升级",
        )
        self.assertEqual(mon.get_selfheal_exempt_hit_counts(), {})

    # ④ 既有签名族回归：注册表全集结构与既有条目零漂移
    def test_4_registry_full_set_structure_unchanged(self):
        from core.admin_monitor import SELF_HEAL_ERROR_SIGNATURES
        from core.agent_runner.provider_circuit import (
            MODEL_CHAIN_UNAVAILABLE_MARKER,
        )

        names = [s["name"] for s in SELF_HEAL_ERROR_SIGNATURES]
        # 12 既有条目 + 本 SPEC 两条
        self.assertEqual(len(names), 14)
        # 既有两条前缀签名仍居前且键结构不变
        self.assertEqual(names[0], "wip-overlap-precheck-escalate")
        self.assertEqual(names[1], "promotion-lint-failed")
        self.assertIn("message_prefix", SELF_HEAL_ERROR_SIGNATURES[0])
        self.assertIn("message_prefix", SELF_HEAL_ERROR_SIGNATURES[1])
        # provider 族既有 10 条名字零漂移
        provider_names = [n for n in names if n.startswith("provider-failure-")]
        self.assertEqual(len(provider_names), 10)
        self.assertIn("provider-failure-code-fix-model-chain-unavailable", provider_names)
        self.assertIn("provider-failure-fenixd-unrecognized-model", provider_names)
        # 新增两条居尾、marker 单源（is 同一常量对象，非双写字面量）
        self.assertEqual(names[-2], "codefix-chain-unavailable-marker-only")
        self.assertEqual(names[-1], "evo-product-missing-zero-rounds")
        codefix_entry = SELF_HEAL_ERROR_SIGNATURES[-2]
        self.assertEqual(codefix_entry["component"], "code-fix")
        self.assertIs(
            codefix_entry["message_contains"][0], MODEL_CHAIN_UNAVAILABLE_MARKER,
            "marker MUST 单源 import（同一常量对象），禁止双写字面量",
        )
        evo_entry = SELF_HEAL_ERROR_SIGNATURES[-1]
        self.assertEqual(evo_entry["component"], "fenixd")
        self.assertEqual(
            evo_entry["message_contains"],
            ["产物文件未写出", self.ZERO_ROUNDS],
            "evo 条目 MUST 用完整稳定文案锚（裸 0 rounds 禁用）",
        )
        # 两条 consumer 均注明自愈消费者（R3）
        self.assertIn("候选环回退重派", codefix_entry["consumer"])
        self.assertIn("检查点", evo_entry["consumer"])


class _GateStubManager:
    """_wip_overlap_gate 探针宿主：最小协作面 stub（零真实 git 触达）。"""

    def __init__(self, logger):
        self.logger = logger
        self.project_root = Path(_mkdtemp("selfheal-gate-"))
        self._wip_gate_aligned_artifacts = []

    # 探针协作面
    def _maybe_signal_build_artifact_paths_missing(self, branch):
        return None

    def _merge_precheck_bypass_enabled(self):
        return False

    def _detect_wip_overlap(self, branch):
        return ["docs/a.md"]

    def _wip_gate_policy(self):
        return "escalate"

    @property
    def _artifacts(self):
        class _A:
            @staticmethod
            def paths_in(overlap):
                return []

            @staticmethod
            def non_artifacts_in(overlap):
                return list(overlap)

        return _A()


class TestMergebackRetryCoalescing(unittest.TestCase):
    """merge-back 重试窗口内重复拦截聚合（spec R2，task 2.1）。"""

    def _gate(self):
        logger = _RecLogger()
        return _GateStubManager(logger), logger

    def test_3_three_interceptions_one_error_two_coalesced_infos(self):
        """③同次合回重试 3 次拦截：仅 1 条 ERROR + 2 条聚合 INFO。"""
        from core.worktree_manager.mergeback import G4MergebackMixin

        mgr, logger = self._gate()
        first_at = time.time() - 300
        gate = G4MergebackMixin._wip_overlap_gate

        r0 = gate(mgr, "fenix/x-123")
        r1 = gate(
            mgr, "fenix/x-123",
            merge_retry_count=1, merge_retry_first_at=first_at,
        )
        r2 = gate(
            mgr, "fenix/x-123",
            merge_retry_count=2, merge_retry_first_at=first_at,
        )

        # 拦截判定行为不变（3 次全部 wip_gate_blocked=True）
        for r in (r0, r1, r2):
            blocked, overlap = r
            self.assertIsNotNone(blocked)
            self.assertTrue(getattr(blocked, "wip_gate_blocked", False))
            self.assertEqual(overlap, ["docs/a.md"])
        # 日志分级：首条 ERROR（首阻取证）+ 2 条聚合 INFO
        self.assertEqual(len(logger.errors), 1, "首阻 MUST 保持 1 条 ERROR")
        self.assertIn(WIP_BLOCK_PREFIX, logger.errors[0][1])
        self.assertEqual(
            len(logger.infos), 2, "重试序号>0 的重复拦截 MUST 降级聚合 INFO",
        )
        self.assertIn("retry=1", logger.infos[0][1])
        self.assertIn("距首阻", logger.infos[0][1])
        self.assertIn("retry=2", logger.infos[1][1])
        # 聚合行保留完整拦截文案（grep 原前缀仍可检索）
        self.assertIn(WIP_BLOCK_PREFIX, logger.infos[0][1])

    def test_3b_missing_accounting_defaults_to_error(self):
        """③b 记账缺字段（0/None）= 首阻形态：保持 ERROR 落行。"""
        from core.worktree_manager.mergeback import G4MergebackMixin

        mgr, logger = self._gate()
        gate = G4MergebackMixin._wip_overlap_gate
        gate(mgr, "fenix/x-123", merge_retry_count=0)
        gate(mgr, "fenix/x-123", merge_retry_count=0, merge_retry_first_at=None)
        self.assertEqual(len(logger.errors), 2)
        self.assertFalse(logger.infos)


if __name__ == "__main__":
    unittest.main()
