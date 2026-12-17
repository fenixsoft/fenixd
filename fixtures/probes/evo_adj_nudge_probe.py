"""evo-add-adjudication-choice-coverage-and-stale-nudge 场景探针（CLI 形态）。

每个子命令在隔离临时项目上驱动真实代码路径，stdout 输出扁平 JSON
（供场景 json_output 断言）；探针自身异常以非零退出呈现。
"""
import atexit
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from core.admin_store import SIGNAL, AdminStore, ESCALATION  # noqa: E402
from tests.helpers import FakeLogger  # noqa: E402

# ── 内部接口依赖清单（code-review item 400326408cbf）────────────────────────
# 本探针依赖下述 tests 夹具私有符号与 core 私有方法驱动被测行为；上游重构
# （tests/test_code_fix.py 夹具改名/移签名，core/admin_monitor.py 内部属性或
# 方法调整）时 MUST 同步维护本清单，否则探针 ImportError/AttributeError 非零
# 退出——场景门虽可发现，但缺清单时定位成本高：
#   1. tests.test_code_fix._CFG_ON（模块级 dict，tests/test_code_fix.py；
#      code-fix 闸门开启配置，_run_guard 消费）
#   2. tests.test_code_fix._FakeRunner（假 runner 类，同文件；实例属性
#      fix_calls / regression_calls 记录调用，_run_guard 计数断言）
#   3. tests.test_code_fix._item（条目工厂函数，同文件）
#   4. tests.test_code_fix._write_items（items 落盘助手，同文件）
#   5. tests.test_code_fix._write_verify_yaml（verify.yaml 落盘助手，同文件；
#      with_regression=False 驱动 missing 态）
#   6. AdminMonitor.__new__ 绕过构造器后手工装配实例属性 store / logger
#      （属性名同 core/admin_monitor.py 构造器；guard 之外的 nudge/nudge_cap/
#      nudge_empty/bump 四个 cmd_* 共用该装配形态）
#   7. AdminMonitor._attach_stale_alert_nudge（实例方法，core/admin_monitor.py；
#      nudge 系列断言「24h 超龄催办」证据文本与裁决选项注入）
#   8. AdminMonitor._bump_stale_severity（实例方法，同文件；bump 场景断言两次
#      调用计数与严重度迁移）

TMP_BASE = REPO / ".history" / "tmp"
TMP_BASE.mkdir(parents=True, exist_ok=True)


def _tmp_project(prefix: str) -> Path:
    p = Path(tempfile.mkdtemp(prefix=prefix, dir=str(TMP_BASE)))
    _TMP_PROJECTS.append(p)
    return p


# 本探针创建的临时项目目录登记（code-review item b67ed07f7132）：全部子命令
# （含断言失败与异常退出路径）结束时统一递归清理，防 .history/tmp 反复运行
# 堆积 STATE.md/verify-progress/admin 记录等文件。
_TMP_PROJECTS: list[Path] = []


@atexit.register
def _cleanup_tmp_projects() -> None:
    """退出时清理本探针创建的临时项目目录。

    atexit 在解释器正常退出（含未捕获异常/断言失败退出）时都会执行，覆盖
    子命令全部退出路径；SIGKILL 强杀除外（该形态残留可接受，同 tempfile
    口径）。ignore_errors=True 保证清理动作不反向影响退出码与 stdout JSON。
    """
    for p in _TMP_PROJECTS:
        shutil.rmtree(p, ignore_errors=True)


def _mk_proot(prefix: str, specs: dict) -> Path:
    """最小 STATE.md 项目根（形态对齐 tests/test_adjudication_choices）。"""
    proot = _tmp_project(prefix)
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    lines = ["# Fenix Project State", "", "## Specs", ""]
    for name, fields in specs.items():
        lines.append(f"### {name}")
        for k, v in fields.items():
            lines.append(f"- {k}: {v}")
        lines.append("")
    (proot / ".fenix" / "STATE.md").write_text("\n".join(lines), encoding="utf-8")
    return proot


def _freeze(proot: Path, spec: str, error: str):
    from core.state_machine import StateMachine, project_state_logger

    sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))
    sm.update_spec(spec, {"frozen": True, "status": "blocked", "error": error})


def _entry(proot: Path, spec: str) -> dict:
    from core.dashboard.data import parse_state

    return parse_state(proot)[spec]


# ── 1. registry ──────────────────────────────────────────────────────────
def cmd_registry() -> dict:
    from core.dashboard.data.admin_actions import VERIFY_CHAIN_SIGNAL_TYPES
    from core.dashboard.data.adjudication_choices import (
        _assert_registry_consistency,
        choices_for,
        choices_for_admin_chain,
        is_human_exclusive_choice,
        registered_signal_types,
    )

    _assert_registry_consistency()
    reg = set(registered_signal_types())
    legacy17 = {
        "impl_budget_exhausted", "judge_rerun_cap", "verify_fail_escalation",
        "redispatch_loop_detected", "spec-review-rejected", "spec-review-incomplete",
        "token_budget", "build_artifact_paths_missing", "inconclusive_loop",
        "maintree_stray_wip_stale", "maintree_untracked_stray_escalated",
        "manual-intervention", "verify_env_blocked", "warning_stale_triage",
        "blocked_stuck", "verify_repeat_failure", "scenario_defect_reroute_exhausted",
    }
    return {
        "registered_count": len(reg),
        "has_env": "env_fix_receipt_unverified" in reg,
        "has_regression": "verify_regression_missing" in reg,
        "env_ids": [c["id"] for c in choices_for("env_fix_receipt_unverified")],
        "regr_ids": [c["id"] for c in choices_for("verify_regression_missing")],
        "env_actions": [c["action"] for c in choices_for("env_fix_receipt_unverified")],
        "regr_nonscoped": all(
            c["spec_scoped"] is False for c in choices_for("verify_regression_missing")
        ),
        "regr_shim_desc": all(
            "过渡 shim" in c["desc"] and "根治件" in c["desc"]
            for c in choices_for("verify_regression_missing")
        ),
        "chain_face": [c["id"] for c in choices_for_admin_chain("verify_regression_missing")],
        "human_exclusive_disable": is_human_exclusive_choice("disable_regression_lane"),
        "human_exclusive_waive": is_human_exclusive_choice("waive_regression_missing"),
        "sig_channel": list(__import__(
            "core.dashboard.data.adjudication_choices",
            fromlist=["SIGNAL_CHANNEL_SIGNAL_TYPES"]).SIGNAL_CHANNEL_SIGNAL_TYPES),
        "verify_chain_gate": "env_fix_receipt_unverified" in VERIFY_CHAIN_SIGNAL_TYPES,
        "legacy17_intact": legacy17 <= reg,
        "consistency_ok": True,
    }


# ── 2. env_choice ────────────────────────────────────────────────────────
def cmd_env_choice() -> dict:
    from core.dashboard.data.admin_actions import execute_adjudication_choice

    proot = _mk_proot("envch-", {
        "spec-done": {"status": "done", "priority": 2,
                      "created": "2026-01-01T00:00:00+00:00",
                      "updated": "2026-01-02T00:00:00+00:00", "error": "null",
                      "depends_on": "null"},
        "spec-normal": {"status": "implementing", "priority": 2,
                        "created": "2026-01-01T00:00:00+00:00",
                        "updated": "2026-01-02T00:00:00+00:00", "error": "null",
                        "depends_on": "null"},
        "spec-frozen": {"status": "blocked", "priority": 2,
                        "created": "2026-01-01T00:00:00+00:00",
                        "updated": "2026-01-02T00:00:00+00:00", "error": "null",
                        "depends_on": "null"},
    })
    r_confirm = execute_adjudication_choice(
        str(proot), "spec-done", "env_fix_confirm_resolved",
        signal_type="env_fix_receipt_unverified")
    r_reenv_normal = execute_adjudication_choice(
        str(proot), "spec-normal", "env_fix_reenv_reverify",
        signal_type="env_fix_receipt_unverified")
    r_reenv_done = execute_adjudication_choice(
        str(proot), "spec-done", "env_fix_reenv_reverify",
        signal_type="env_fix_receipt_unverified")
    vp = proot / ".fenix" / "verify-progress" / "spec-frozen"
    vp.mkdir(parents=True)
    for f in ("test_scenarios.json", "_scenarios_full.json", "tokens.json"):
        (vp / f).write_text("{}", encoding="utf-8")
    _freeze(proot, "spec-frozen", "env_fix_receipt_unverified: 回执校验失败")
    r_reenv_frozen = execute_adjudication_choice(
        str(proot), "spec-frozen", "env_fix_reenv_reverify",
        signal_type="env_fix_receipt_unverified")
    r_global = execute_adjudication_choice(
        str(proot), None, "env_fix_confirm_resolved",
        signal_type="env_fix_receipt_unverified")
    return {
        "confirm_ok": r_confirm.get("ok"),
        "confirm_status": _entry(proot, "spec-done")["status"],
        "reenv_nonfrozen_ok": r_reenv_normal.get("ok"),
        "reenv_nonfrozen_hint": "未处于冻结/blocked" in str(r_reenv_normal.get("error") or ""),
        "reenv_nonfrozen_status": _entry(proot, "spec-normal")["status"],
        "reenv_terminal_ok": r_reenv_done.get("ok"),
        "reenv_terminal_status": _entry(proot, "spec-done")["status"],
        "reenv_frozen_ok": r_reenv_frozen.get("ok"),
        "reenv_frozen_status": _entry(proot, "spec-frozen")["status"],
        "reenv_scenarios_deleted": not (vp / "test_scenarios.json").exists(),
        "global_scoped_rejected_ok": r_global.get("ok"),
        "global_scoped_hint": "不可执行 spec 作用域动作" in str(r_global.get("error") or ""),
    }


# ── 3. lane_exec ─────────────────────────────────────────────────────────
def cmd_lane_exec() -> dict:
    from core.dashboard.data.admin_actions import (
        _write_regression_lane_marker,
        execute_adjudication_choice,
    )

    proot = _tmp_project("lane-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    proj = proot.name
    now = datetime.now(timezone.utc)
    store.append({"kind": SIGNAL, "signal_type": "verify_regression_missing",
                  "spec": None, "severity": "major", "escalated": True,
                  "evidence": f"项目名={proj}; batch#1", "description": "旧",
                  "created": (now - timedelta(hours=48)).isoformat()})
    store.append({"kind": SIGNAL, "signal_type": "verify_regression_missing",
                  "spec": None, "severity": "major", "escalated": True,
                  "evidence": f"项目名={proj}; batch#2", "description": "新",
                  "created": (now - timedelta(hours=10)).isoformat()})
    r_disable = execute_adjudication_choice(
        str(proot), None, "disable_regression_lane", note="噪音过多",
        signal_type="verify_regression_missing")
    marker1 = json.loads((proot / ".fenix" / "regression_lane.json").read_text(encoding="utf-8"))
    r_waive = execute_adjudication_choice(
        str(proot), None, "waive_regression_missing",
        signal_type="verify_regression_missing")
    marker2 = json.loads((proot / ".fenix" / "regression_lane.json").read_text(encoding="utf-8"))
    r_illegal = _write_regression_lane_marker(str(proot), "bogus", "")
    r_draft = execute_adjudication_choice(
        str(proot), None, "draft_minimal_regression",
        signal_type="verify_regression_missing")
    recs = {x["id"]: x for x in store.read_all()
            if x.get("signal_type") == "verify_regression_missing"}
    by_age = sorted(recs.values(), key=lambda x: x["created"])
    # 失败路径：空项目无记录
    proot2 = _tmp_project("lane2-")
    (proot2 / ".fenix").mkdir(parents=True, exist_ok=True)
    r_draft_nomatch = execute_adjudication_choice(
        str(proot2), None, "draft_minimal_regression",
        signal_type="verify_regression_missing")
    # 跨项目 evidence 不误清
    proot3 = _tmp_project("lane3-")
    (proot3 / ".fenix").mkdir(parents=True, exist_ok=True)
    store3 = AdminStore(proot3, FakeLogger())
    other = store3.append({"kind": SIGNAL, "signal_type": "verify_regression_missing",
                           "spec": None, "severity": "major", "escalated": True,
                           "evidence": "项目名=other-project; x"})
    r_draft_cross = execute_adjudication_choice(
        str(proot3), None, "draft_minimal_regression",
        signal_type="verify_regression_missing")
    still = [x for x in store3.read_all() if x["id"] == other["id"]][0]
    return {
        "disabled_ok": r_disable.get("ok"),
        "disabled_mode": marker1.get("mode"),
        "disabled_reason": marker1.get("reason"),
        "waived_ok": r_waive.get("ok"),
        "waived_mode": marker2.get("mode"),
        "illegal_ok": r_illegal.get("ok"),
        "draft_ok": r_draft.get("ok"),
        "draft_cleared_latest": by_age[1].get("escalated") is False,
        "draft_old_kept": by_age[0].get("escalated") is True,
        "draft_nomatch_ok": r_draft_nomatch.get("ok"),
        "draft_cross_ok": r_draft_cross.get("ok"),
        "draft_cross_kept": still.get("escalated") is True,
    }


# ── 4. guard ─────────────────────────────────────────────────────────────
def _run_guard(proot: Path) -> dict:
    from core.code_fix import CodeFixOrchestrator, read_progress
    from tests.test_code_fix import (  # 复用既有夹具助手
        _CFG_ON, _FakeRunner, _item, _write_items, _write_verify_yaml,
    )

    # 有测试体系正向证据（与 tests/test_code_fix.py 同口径）：main 豁免口
    # （ADR-397 no_test_system）四探针先行，无痕迹会在 marker 判读前短路为
    # no_test_system 结案——临时项目须补 requirements.txt 才能驱动 marker
    # 三态与 missing/corrupt 两态的真实代码路径。
    (proot / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    _write_items(proot, {"a": _item("a")})
    _write_verify_yaml(proot, with_regression=False)
    runner = _FakeRunner(proot)
    orch = CodeFixOrchestrator(runner, proot, config=_CFG_ON, logger=None)
    res = orch.checkpoint()
    prog = read_progress(proot)
    store = AdminStore(proot, logger=None)
    sig_count = sum(1 for r in store.read_all()
                    if r.get("signal_type") == "verify_regression_missing")
    return {
        "reason": res.get("reason"),
        "triggered": bool(res.get("triggered")),
        "blocked": prog.get("phase") == "blocked",
        "signal_emitted": sig_count,
        "fix_calls": len(runner.fix_calls),
        "reg_calls": len(runner.regression_calls),
    }


def cmd_guard() -> dict:
    out = {}
    for state in ("missing", "disabled", "waived", "corrupt"):
        proot = _tmp_project(f"guard-{state}-")
        (proot / ".fenix").mkdir(parents=True, exist_ok=True)
        marker = {"missing": None, "disabled": {"mode": "disabled"},
                  "waived": {"mode": "waived"}, "corrupt": "{bad"}[state]
        if marker is not None:
            (proot / ".fenix" / "regression_lane.json").write_text(
                marker if isinstance(marker, str) else json.dumps(marker),
                encoding="utf-8")
        out[state] = _run_guard(proot)
    return out


# ── 5. nudge ─────────────────────────────────────────────────────────────
def cmd_nudge() -> dict:
    from core.admin_monitor import AdminMonitor

    proot = _tmp_project("nudge-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    now = datetime.now(timezone.utc)
    store.append({"kind": SIGNAL, "signal_type": "verify_regression_missing",
                  "spec": None, "severity": "major",
                  "created": (now - timedelta(hours=30)).isoformat()})
    store.append({"kind": ESCALATION, "signal_type": "env_fix_receipt_unverified",
                  "spec": "spec-b", "severity": "major",
                  "created": (now - timedelta(hours=26)).isoformat()})
    store.append({"kind": ESCALATION, "signal_type": "impl_budget_exhausted",
                  "spec": "spec-a", "severity": "major",
                  "created": (now - timedelta(hours=25)).isoformat()})
    store.append({"kind": ESCALATION, "signal_type": "stuck3",
                  "spec": "s3", "severity": "major",
                  "created": (now - timedelta(hours=27)).isoformat()})
    store.append({"kind": ESCALATION, "signal_type": "token_budget",
                  "spec": "spec-f", "severity": "warning",
                  "created": (now - timedelta(hours=2)).isoformat()})
    store.append({"kind": ESCALATION, "signal_type": "judge_rerun_cap",
                  "spec": "spec-g", "severity": "major", "handled": True,
                  "created": (now - timedelta(hours=48)).isoformat()})
    mon = AdminMonitor.__new__(AdminMonitor)
    mon.store = store
    mon.logger = FakeLogger()
    sig = {"signal_type": "blocked_stuck", "spec": "spec-x",
           "evidence": "base-ev", "chain_choices": [{"id": "manual_fixed_reverify"}]}
    out = mon._attach_stale_alert_nudge(sig)
    ev = str(out.get("evidence") or "")
    body = ev.split("【24h 超龄催办】", 1)
    body_txt = body[1] if len(body) > 1 else ""
    reg_ids = ["env_fix_confirm_resolved", "env_fix_reenv_reverify",
               "disable_regression_lane", "draft_minimal_regression",
               "waive_regression_missing"]
    stuck_line = next((ln for ln in body_txt.splitlines() if "/stuck3]" in ln), "")
    return {
        "caller_untouched": sig["evidence"] == "base-ev",
        "is_copy": out is not sig,
        "chain_choices_kept": out.get("chain_choices") == sig["chain_choices"],
        "attached": "【24h 超龄催办】" in ev,
        "all_registered_choices": all(cid in ev for cid in reg_ids),
        "unregistered_no_choices": ("可选裁决" not in stuck_line) if stuck_line else False,
        "fresh_excluded": "token_budget" not in ev,
        "handled_excluded": "judge_rerun_cap" not in ev,
    }


def _nudge_fixture(count: int = 6):
    proot = _tmp_project("nudgecap-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    now = datetime.now(timezone.utc)
    for i in range(count):
        store.append({"kind": ESCALATION, "signal_type": f"stuck{i}",
                      "spec": f"s{i}", "severity": "major",
                      "created": (now - timedelta(hours=24 + i)).isoformat()})
    return store


def cmd_nudge_cap() -> dict:
    """5 条上限与龄期降序：仅 6 条同型未注册告警（24~29h），最年轻被截去。"""
    from core.admin_monitor import AdminMonitor

    store = _nudge_fixture(6)
    mon = AdminMonitor.__new__(AdminMonitor)
    mon.store = store
    mon.logger = FakeLogger()
    ev = str(mon._attach_stale_alert_nudge({"signal_type": "blocked_stuck"}).get("evidence") or "")
    body = ev.split("【24h 超龄催办】", 1)
    body_txt = body[1] if len(body) > 1 else ""
    positions = [body_txt.find(f"stuck{i}]") for i in range(6)]
    return {
        "cap_five": "以下 5 条告警" in body_txt,
        "youngest_dropped": positions[0] == -1,
        "order_desc": positions[1] != -1 and all(
            positions[i] != -1 and positions[i + 1] != -1 and positions[i] > positions[i + 1]
            for i in range(1, 5)
        ),
    }


def cmd_nudge_empty() -> dict:
    """零满足龄期条目：evidence 原样（附载为空，与引入本机制前一致）。"""
    from core.admin_monitor import AdminMonitor

    proot = _tmp_project("nudge-empty-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    now = datetime.now(timezone.utc)
    store.append({"kind": ESCALATION, "signal_type": "stuck", "spec": "s",
                  "severity": "major",
                  "created": (now - timedelta(hours=2)).isoformat()})
    mon = AdminMonitor.__new__(AdminMonitor)
    mon.store = store
    mon.logger = FakeLogger()
    sig = {"signal_type": "blocked_stuck", "evidence": "ev"}
    out = mon._attach_stale_alert_nudge(sig)
    return {"evidence_unchanged": out.get("evidence") == "ev"}


# ── 6. bump ──────────────────────────────────────────────────────────────
def cmd_bump() -> dict:
    from core.admin_monitor import AdminMonitor

    proot = _tmp_project("bump-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    now = datetime.now(timezone.utc)

    def add(kind, stype, sev, hours, handled=False):
        return store.append({"kind": kind, "signal_type": stype, "spec": None,
                             "severity": sev, "handled": handled,
                             "created": (now - timedelta(hours=hours)).isoformat()})

    major_esc = add(ESCALATION, "verify_fail_escalation", "major", 73)
    major_sig = add(SIGNAL, "verify_regression_missing", "major", 80)
    crit = add(ESCALATION, "impl_budget_exhausted", "critical", 90)
    warn = add(ESCALATION, "token_budget", "warning", 90)
    minor = add(SIGNAL, "build_artifact_paths_missing", "minor", 90)
    info = add(ESCALATION, "stuck", "info", 90)
    under = add(ESCALATION, "judge_rerun_cap", "major", 71.9)
    handled = add(ESCALATION, "blocked_stuck", "major", 90, handled=True)
    mon = AdminMonitor.__new__(AdminMonitor)
    mon.store = store
    mon.logger = FakeLogger()
    first = mon._bump_stale_severity()
    recs1 = {r["id"]: r for r in store.read_all()}
    second = mon._bump_stale_severity()
    recs2 = {r["id"]: r for r in store.read_all()}

    def untouched(rec, snap2):
        r = snap2[rec["id"]]
        return (r["severity"] == rec["severity"]
                and not r.get("stale_severity_bumped_at"))

    return {
        "first_count": first,
        "second_count": second,
        "esc_bumped_critical": recs2[major_esc["id"]]["severity"] == "critical",
        "esc_marker": bool(recs2[major_esc["id"]].get("stale_severity_bumped_at")),
        "sig_bumped_critical": recs2[major_sig["id"]]["severity"] == "critical",
        "sig_marker": bool(recs2[major_sig["id"]].get("stale_severity_bumped_at")),
        "marker_stable": (recs1[major_esc["id"]].get("stale_severity_bumped_at")
                          == recs2[major_esc["id"]].get("stale_severity_bumped_at")),
        "critical_untouched": untouched(crit, recs2),
        "warning_untouched": untouched(warn, recs2),
        "minor_untouched": untouched(minor, recs2),
        "info_untouched": untouched(info, recs2),
        "under72_untouched": untouched(under, recs2),
        "handled_excluded": untouched(handled, recs2),
    }


# ── 7. single_source ─────────────────────────────────────────────────────
def cmd_single_source() -> dict:
    from core.admin_auto_exec import auto_exec_projection
    from core.dashboard.data.adjudication_choices import (
        choice_risk_tier,
        choices_for,
        registered_signal_types,
    )
    from core.self_review import (
        UNHANDLED_ESCALATION_AGING_HOURS,
        _unhandled_escalation_aging,
    )

    now = datetime.now(timezone.utc)
    records = [
        {"kind": ESCALATION, "handled": False,
         "created": (now - timedelta(hours=30)).isoformat()},
        {"kind": SIGNAL, "handled": False,
         "created": (now - timedelta(hours=30)).isoformat()},
    ]
    aged_default = _unhandled_escalation_aging(records, now)
    aged_signal = _unhandled_escalation_aging(records, now, kind=SIGNAL)
    proot = _tmp_project("src-")
    (proot / ".fenix").mkdir(parents=True, exist_ok=True)
    store = AdminStore(proot, FakeLogger())
    rec = store.append({
        "kind": ESCALATION, "signal_type": "verify_regression_missing",
        "spec": None, "severity": "major",
        "recommended_action": "建议执行 draft_minimal_regression 补最小测试体系",
        "choices": list(choices_for("verify_regression_missing")),
    })
    proj = auto_exec_projection(dict(rec), grace_minutes=30)
    return {
        "aging_hours": UNHANDLED_ESCALATION_AGING_HOURS,
        "default_escalation_only": (
            len(aged_default) == 1 and aged_default[0][1]["kind"] == ESCALATION
        ),
        "signal_kind_scan": (
            len(aged_signal) == 1 and aged_signal[0][1]["kind"] == SIGNAL
        ),
        "legacy17_intact": len(registered_signal_types()) == 19,
        "all_state_advance": all(
            choice_risk_tier(c) == "state-advance"
            for sig in ("env_fix_receipt_unverified", "verify_regression_missing")
            for c in choices_for(sig)
        ),
        "projection_choice": proj.get("recommended_choice"),
        "projection_tier": proj.get("risk_tier"),
    }


COMMANDS = {
    "registry": cmd_registry,
    "env_choice": cmd_env_choice,
    "lane_exec": cmd_lane_exec,
    "guard": cmd_guard,
    "nudge": cmd_nudge,
    "nudge_cap": cmd_nudge_cap,
    "nudge_empty": cmd_nudge_empty,
    "bump": cmd_bump,
    "single_source": cmd_single_source,
}

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    fn = COMMANDS.get(name)
    if fn is None:
        print(json.dumps({"error": f"unknown subcommand {name!r}",
                          "available": sorted(COMMANDS)}, ensure_ascii=False))
        sys.exit(2)
    result = fn()
    print(json.dumps(result, ensure_ascii=False, indent=1))
