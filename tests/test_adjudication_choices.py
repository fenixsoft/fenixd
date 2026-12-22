"""add-human-adjudication-choices 全链路测试。

覆盖 tasks.md 7.1 五块：
1. 注册表完整性（8 类信号选项集、未注册空集、字段四件套）；
2. 告警记录 choices 写入与无字段兼容（AdminStore 归一化 / 去重不因新字段误判）；
3. 三个新裁决动词（reset_verification / force_advance / skip_review_gate）
   的前置校验拒绝 / 成功路径 / 留痕断言；
4. alert-resolve 端点闭环（成功 / 非法 choice / 重复处置 / 动作失败不假成功）；
5. 发射点逐信号断言（注册表覆盖的 signal_type 写告警必含 choices；
   build_artifact_paths_missing 断言 mergeback SIGNAL 记录携 choices）；
   另覆盖 4.2 Administrator 处置 choice_id 执行路径。
"""
import http.client
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.admin_store import AdminStore, DISPOSITION, ESCALATION, SIGNAL
from core.dashboard.data.adjudication_choices import (
    ADJUDICATION_CHOICES,
    SIGNAL_CHANNEL_SIGNAL_TYPES,
    choices_for,
    is_adjudicable,
    registered_signal_types,
)

from tests.helpers import FakeLogger

# 注册表覆盖的 8 类信号（与 proposal 信号表一致；id 集断言逐信号精确匹配）
_EXPECTED_CHOICE_IDS = {
    "impl_budget_exhausted": {"continue_auto_fix", "manual_fixed_reverify", "force_advance", "abandon"},
    "judge_rerun_cap": {"manual_fixed_reverify", "force_advance", "abandon"},
    "verify_fail_escalation": {"continue_auto_fix", "manual_fixed_reverify", "force_advance", "abandon"},
    "redispatch_loop_detected": {"continue_auto_fix", "manual_fixed_reverify", "force_advance", "abandon"},
    "spec-review-rejected": {"revise_reproposal", "force_advance", "abandon"},
    "spec-review-incomplete": {"retry_review", "skip_review_gate", "abandon"},
    "token_budget": {"ignore", "freeze_stop_loss", "raise_budget"},
    # fix-global-signal-choice-execution 1.3：桶尾追加非作用域收口 ack_self_heal
    "build_artifact_paths_missing": {"open_config", "declare_no_artifacts", "ack_self_heal"},
    # fix-env-exemption-exit-reachability 4.1：env 豁免握手 inconclusive 停车族
    # evo-fix-env-exemption-gate-conflict-… 2.1：追加场景修订重验出口
    "inconclusive_loop": {"grant_env_exemption", "revise_scenario_reverify",
                          "manual_fixed_reverify", "abandon"},
    # evo-add-commit-stray-wip-choice 1.1：主树散件 WIP 提交（全局信号桶）
    # evo-recurring-stray-remediation 1.1：追加复发型散件当场根治 untrack 选项
    "maintree_stray_wip_stale": {"commit_stray_wip", "untrack_stray_wip"},
    # evo-stray-untracked-escalation 3.2：untracked 散件认领裁决（全局信号
    # 桶；姊妹 info 信号维持无桶——只告警不处置）
    # evo-untracked-stray-content-claim 1.2：扩容收编认领·登记白名单第四裁决
    "maintree_untracked_stray_escalated": {
        "archive_untracked_stray", "ignore_untracked_stray", "delete_untracked_stray",
        "claim_register_untracked_stray",
    },
    # register-revise-scenario-choice-on-intervention-signals 1.3：场景争议
    # 升级两信号获得裁决选项集（revise_scenario_reverify 三桶单源共享）
    "manual-intervention": {"revise_scenario_reverify"},
    "verify_env_blocked": {"revise_scenario_reverify"},
    # evo-register-warning-stale-triage-bucket 1.3：验证 warning 悬置分诊桶
    # （ack_triage 留痕收口 + revise_scenario_reverify 单源共享）
    "warning_stale_triage": {"ack_triage", "revise_scenario_reverify"},
    # evo-env-fix-reverify-linkage 1.3：blocked_stuck 悬置升级单选项桶
    # （manual_fixed_reverify：已修复→重置验证重跑复位直通道）
    "blocked_stuck": {"manual_fixed_reverify"},
    # add-chain-signal-buckets 1.1：链终点信号两裁决桶（升级面新增
    # signal_type 注册表同步登记，终结缺桶结构性空转）
    "verify_repeat_failure": {"ignore", "manual_fixed_reverify", "force_advance", "abandon"},
    "scenario_defect_reroute_exhausted": {
        "revise_scenario_reverify", "continue_auto_fix", "manual_fixed_reverify", "abandon",
    },
    # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：env 处置回执
    # 校验失败二选（读侧注册表回退注入）+ 回归契约缺段全局三选（过渡 shim）
    "env_fix_receipt_unverified": {"env_fix_confirm_resolved", "env_fix_reenv_reverify"},
    "verify_regression_missing": {
        "disable_regression_lane", "draft_minimal_regression", "waive_regression_missing",
    },
}
# 桶 0（知情/自愈类）：注册表不覆盖，告警不携 choices
_BUCKET0_SIGNAL_TYPES = ("stale_code", "transient_break_storm", "run_infra_failure", "run_cancelled")


def _write_state(proot: Path, specs: dict) -> None:
    """最小 STATE.md（同 test_dashboard_freeze 夹具形态）。"""
    lines = ["# Fenix Project State", "", "## Specs", ""]
    for name, fields in specs.items():
        lines.append(f"### {name}")
        for k, v in fields.items():
            lines.append(f"- {k}: {v}")
        lines.append("")
    (proot / ".fenix" / "STATE.md").write_text("\n".join(lines), encoding="utf-8")


_STATE_FIELDS = lambda status, error="null": {
    "status": status,
    "priority": 2,
    "created": "2026-01-01T00:00:00+00:00",
    "updated": "2026-01-02T00:00:00+00:00",
    "error": error,
    "depends_on": "null",
}


def _make_proot(tmp_path: Path) -> Path:
    proot = tmp_path / "proj-adj"
    (proot / ".fenix").mkdir(parents=True)
    _write_state(proot, {
        "spec-frozen": _STATE_FIELDS("blocked", "placeholder"),
        "spec-rejected": _STATE_FIELDS("blocked", "placeholder"),
        "spec-normal": _STATE_FIELDS("implementing"),
        "spec-done": _STATE_FIELDS("done"),
    })
    return proot


def _freeze(proot: Path, spec: str, error: str, **extra):
    """模拟 freeze_for_human 冻结形态（blocked + frozen 标记 + 站点 error 文案）。"""
    from core.state_machine import StateMachine, project_state_logger

    sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))
    updates = {"frozen": True, "status": "blocked", "error": error}
    updates.update(extra)
    sm.update_spec(spec, updates)


def _entry(proot: Path, spec: str) -> dict:
    from core.dashboard.data import parse_state

    return parse_state(proot)[spec]


# ── 1. 注册表完整性 ──────────────────────────────────────────────────────


class TestRegistry:
    def test_covers_exactly_19_signal_types(self):
        # evo-register-warning-stale-triage-bucket：13 → 14
        # （新增 warning_stale_triage 分诊桶）
        # evo-env-fix-reverify-linkage 1.3：14 → 15（新增 blocked_stuck 桶）
        # add-chain-signal-buckets 1.1：15 → 17（新增链终点信号
        # verify_repeat_failure / scenario_defect_reroute_exhausted 两桶）
        # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：17 → 19
        # （新增 env_fix_receipt_unverified / verify_regression_missing 两桶）
        assert set(registered_signal_types()) == set(_EXPECTED_CHOICE_IDS)
        assert len(ADJUDICATION_CHOICES) == len(_EXPECTED_CHOICE_IDS) == 19

    def test_per_signal_choice_id_sets(self):
        for sig, expected in _EXPECTED_CHOICE_IDS.items():
            got = {c["id"] for c in choices_for(sig)}
            assert got == expected, f"{sig} 选项集漂移: {got}"

    def test_choice_fields_four_piece_and_unique_ids(self):
        for sig, choices in ADJUDICATION_CHOICES.items():
            ids = [c["id"] for c in choices]
            assert len(ids) == len(set(ids)), f"{sig} 内选项 id 不唯一"
            for c in choices:
                for field in ("id", "label", "desc", "action"):
                    assert isinstance(c.get(field), str) and c[field].strip(), (
                        f"{sig}/{c.get('id')} 缺字段 {field}"
                    )

    def test_spec_scoped_declared_per_choice(self):
        """fix-global-signal-choice-execution 1.1：逐项作用域显式声明。"""
        for sig, choices in ADJUDICATION_CHOICES.items():
            for c in choices:
                assert isinstance(c.get("spec_scoped"), bool), (
                    f"{sig}/{c.get('id')} 缺 spec_scoped 显式声明"
                )
        # spec 作用域（动作语义针对具体 spec 状态机）：retry_review 等
        assert choices_for("spec-review-incomplete")[0]["spec_scoped"] is True
        assert choices_for("impl_budget_exhausted")[3]["spec_scoped"] is True  # abandon
        # 非作用域（仅确认/观察/写项目配置/主树 git 写）：全局信号唯一可执行面
        nonscoped = {
            c["action"] for chs in ADJUDICATION_CHOICES.values() for c in chs
            if not c["spec_scoped"]
        }
        assert nonscoped == {
            "ignore", "raise_budget", "open_config",
            "declare_no_artifacts", "ack_self_heal", "commit_stray_wip",
            "untrack_stray_wip",
            # evo-stray-untracked-escalation 3.2：untracked 散件认领裁决
            # evo-untracked-stray-content-claim 1.2：扩容收编认领·登记白名单
            "archive_untracked_stray", "ignore_untracked_stray",
            "delete_untracked_stray", "claim_register_untracked_stray",
            # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：回归
            # 提醒车道全局三选（action 与 id 同名新动词）
            "disable_regression_lane", "draft_minimal_regression",
            "waive_regression_missing",
        }

    def test_unregistered_returns_empty_tuple(self):
        for sig in _BUCKET0_SIGNAL_TYPES + ("unknown_type",):
            assert choices_for(sig) == ()
            assert not is_adjudicable(sig)
        assert choices_for(None) == ()
        assert choices_for("") == ()

    def test_signal_channel_types(self):
        # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：
        # verify_regression_missing 同为 SIGNAL 通道（Administrator 契约 +
        # 24h 附载消费，不入告警区）
        assert SIGNAL_CHANNEL_SIGNAL_TYPES == (
            "build_artifact_paths_missing", "verify_regression_missing",
        )


class TestChainSignalBuckets:
    """add-chain-signal-buckets 1.2：链终点信号两裁决桶登记断言。"""

    # 链上 Admin 拍板面（choices_for_admin_chain = 注册表全量滤除
    # ADMIN_CHAIN_EXCLUDED_CHOICE_IDS 人类专属排除集）的期望白名单面：
    # verify_repeat_failure 桶 force_advance/abandon 被滤除；
    # scenario_defect_reroute_exhausted 桶仅 abandon 被滤除；
    # verify_regression_missing 桶 disable/waive 两项（项目级持久静默，
    # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1 入人类专属
    # 排除集）被滤除，链上 Admin 仅可选 draft_minimal_regression。
    _EXPECTED_ADMIN_CHAIN_FACES = {
        "verify_repeat_failure": {"ignore", "manual_fixed_reverify"},
        "scenario_defect_reroute_exhausted": {
            "revise_scenario_reverify", "continue_auto_fix", "manual_fixed_reverify",
        },
        "verify_regression_missing": {"draft_minimal_regression"},
    }

    def test_buckets_registered_and_adjudicable(self):
        from core.dashboard.data.adjudication_choices import is_adjudicable

        assert is_adjudicable("verify_repeat_failure") is True
        assert is_adjudicable("scenario_defect_reroute_exhausted") is True
        assert choices_for("verify_repeat_failure") != ()
        assert choices_for("scenario_defect_reroute_exhausted") != ()

    def test_verify_repeat_failure_choice_ids_exact(self):
        from core.dashboard.data.adjudication_choices import choices_for

        got = {c["id"] for c in choices_for("verify_repeat_failure")}
        assert got == {"ignore", "manual_fixed_reverify", "force_advance", "abandon"}

    def test_scenario_defect_choice_ids_exact_and_payload_gate(self):
        """四选项精确 + revise_scenario_reverify requires_payload 载荷门原样生效。"""
        from core.dashboard.data.adjudication_choices import choices_for

        by_id = {c["id"]: c for c in choices_for("scenario_defect_reroute_exhausted")}
        assert set(by_id) == {
            "revise_scenario_reverify", "continue_auto_fix",
            "manual_fixed_reverify", "abandon",
        }
        assert by_id["revise_scenario_reverify"]["requires_payload"] is True
        # ② 出口语义：打回 implementer（与发射点 recommended_action 文案互为印证）
        assert "implementer" in by_id["continue_auto_fix"]["desc"]

    def test_admin_chain_allowlist_faces(self):
        """链上 Admin 白名单面：人类专属排除集过滤后各桶仅剩非排除集子集。"""
        from core.dashboard.data.adjudication_choices import choices_for_admin_chain

        for sig, expected in self._EXPECTED_ADMIN_CHAIN_FACES.items():
            got = {c["id"] for c in choices_for_admin_chain(sig)}
            assert got == expected, f"{sig} 链上白名单面漂移: {got}"

    def test_registry_frozen_mapping_proxy(self):
        """import 后注册表外层与全部选项均为 MappingProxyType（只读契约）。"""
        from types import MappingProxyType

        from core.dashboard.data.adjudication_choices import ADJUDICATION_CHOICES

        assert isinstance(ADJUDICATION_CHOICES, MappingProxyType)
        for sig, choices in ADJUDICATION_CHOICES.items():
            assert isinstance(choices, tuple)
            for c in choices:
                assert isinstance(c, MappingProxyType), f"{sig} 选项未冻结"


class TestStrayWipCommitChoice:
    """evo-add-commit-stray-wip-choice 3.1：maintree_stray_wip_stale 桶登记。"""

    def test_bucket_registered_and_adjudicable(self):
        assert is_adjudicable("maintree_stray_wip_stale") is True
        assert choices_for("maintree_stray_wip_stale") != ()

    def test_choice_shape_and_semantics(self):
        """四字段齐备 + spec_scoped=False 硬约束（design D1：全局信号
        spec 恒 None，spec_scoped 动作会被全局信号守卫拒、永远执行不了）。"""
        choice = next(
            c for c in choices_for("maintree_stray_wip_stale")
            if c["id"] == "commit_stray_wip"
        )
        assert choice["id"] == "commit_stray_wip"
        assert choice["action"] == "commit_stray_wip"
        assert choice["label"].strip() and choice["desc"].strip()
        assert choice["spec_scoped"] is False
        assert choice.get("destructive", False) is False  # 提交可回溯，非 destructive
        # 语义按处置记录 suggested_choice 原文：与 stash 类动作互斥、附提交 hash
        assert "stash" in choice["desc"]
        assert "hash" in choice["desc"]

    def test_resolve_choice_in_bucket_exact_match(self):
        from core.dashboard.data.adjudication_choices import resolve_choice

        choice, reason = resolve_choice("commit_stray_wip", "maintree_stray_wip_stale")
        assert reason == ""
        assert choice is not None
        assert choice["action"] == "commit_stray_wip"
        assert choice["spec_scoped"] is False

    def test_resolve_choice_reverse_lookup_reachable_then_guarded(self):
        """design D4：未注册信号可经非作用域全表反查解析到本动作（解析层
        放行通道存在），git 写暴露面由执行器 signal_type 绑定守卫收口。"""
        from core.dashboard.data.adjudication_choices import resolve_choice

        # 注册桶内其它 id 不跨信号放行（对照）
        choice, reason = resolve_choice("retry_review", "maintree_stray_wip_stale")
        assert choice is None and reason == "not-in-bucket"
        # 未注册 signal_type 经反查可解析（非作用域动作）——执行器守卫兜底
        choice, reason = resolve_choice("commit_stray_wip", "maintree_untracked_stray_stale")
        assert reason == ""
        assert choice["action"] == "commit_stray_wip"


class TestStrayWipUntrackChoice:
    """evo-recurring-stray-remediation 3.1：maintree_stray_wip_stale 桶扩
    untrack_stray_wip（复发型散件当场根治）。"""

    def test_bucket_registered_and_adjudicable(self):
        assert is_adjudicable("maintree_stray_wip_stale") is True
        assert "untrack_stray_wip" in {c["id"] for c in choices_for("maintree_stray_wip_stale")}

    def test_choice_shape_and_semantics(self):
        """四字段齐备 + spec_scoped=False 硬约束（全局信号 spec 恒 None，
        spec_scoped 动作会被全局信号守卫拒、永远执行不了）。"""
        by_id = {c["id"]: c for c in choices_for("maintree_stray_wip_stale")}
        choice = by_id["untrack_stray_wip"]
        assert choice["action"] == "untrack_stray_wip"
        assert choice["label"].strip() and choice["desc"].strip()
        assert choice["spec_scoped"] is False
        # 出库提交可整体 revert 回溯，非 destructive（不需要前端二次确认门）
        assert choice.get("destructive", False) is False
        # 语义：git rm --cached + .gitignore 根治
        assert "rm --cached" in choice["desc"]
        assert "gitignore" in choice["desc"]

    def test_resolve_choice_in_bucket_exact_match(self):
        from core.dashboard.data.adjudication_choices import resolve_choice

        choice, reason = resolve_choice("untrack_stray_wip", "maintree_stray_wip_stale")
        assert reason == ""
        assert choice is not None
        assert choice["action"] == "untrack_stray_wip"
        assert choice["spec_scoped"] is False

    def test_coexists_with_commit_choice_without_conflict(self):
        """与 _COMMIT_STRAY_WIP 并存不冲突：同桶两项、id/action 各自唯一、
        提交与根治语义可区分（提交留基线 / untrack 断根）。"""
        choices = choices_for("maintree_stray_wip_stale")
        ids = [c["id"] for c in choices]
        assert ids == ["commit_stray_wip", "untrack_stray_wip"]
        actions = [c["action"] for c in choices]
        assert len(set(actions)) == len(actions) == 2
        commit_c = next(c for c in choices if c["id"] == "commit_stray_wip")
        untrack_c = next(c for c in choices if c["id"] == "untrack_stray_wip")
        assert commit_c["spec_scoped"] is False and untrack_c["spec_scoped"] is False

    def test_signal_type_binding_guard_rejects_other_signals(self):
        """非 maintree_stray_wip_stale 信号（姊妹 info 信号/未注册信号）拒绝
        执行且零 git 写——resolve_choice 非作用域全表反查通道对任意未注册
        信号可达本动作，git 写暴露面由执行器绑定守卫收口（design D4 同款）。
        守卫在任何 git 读/写之前 fail-closed，非 git 目录即可断言零副作用。"""
        import tempfile

        from core.dashboard.data.admin_actions import execute_adjudication_choice

        history_tmp = (
            Path(__file__).resolve().parent.parent / ".history" / "tmp"
        )
        # 自供给（fresh worktree 无主树残留的 .history/tmp）：目录由仓库约定
        # 提供不入库，测试不得假设其已存在
        history_tmp.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="untrack-guard-", dir=str(history_tmp)))
        for st in ("maintree_untracked_stray_stale", "daemon_errors",
                   "random_unregistered", ""):
            r = execute_adjudication_choice(
                str(tmp), None, "untrack_stray_wip", signal_type=st,
            )
            assert r["ok"] is False, f"signal_type={st!r} 应拒绝"
            assert "仅限" in r["error"]
            assert r["action"] == "untrack_stray_wip"


# ── 2. 告警记录 choices 写入与无字段兼容 ─────────────────────────────────


class TestAdminStoreChoices:
    @pytest.fixture()
    def store(self, tmp_path):
        proot = tmp_path / "proj-store"
        (proot / ".fenix").mkdir(parents=True)
        return AdminStore(proot, FakeLogger())

    def test_append_with_choices_roundtrip(self, store):
        choices = list(choices_for("impl_budget_exhausted"))
        rec = store.append({
            "kind": ESCALATION, "signal_type": "impl_budget_exhausted",
            "spec": "spec-a", "severity": "critical", "choices": choices,
        })
        got = [r for r in store.read_all() if r["id"] == rec["id"]][0]
        assert got["choices"] == choices

    def test_append_illegal_choices_normalized_to_none(self, store):
        for bad in ("not-a-list", {"k": "v"}, ["str-elem"], [1, 2]):
            rec = store.append({
                "kind": ESCALATION, "signal_type": "token_budget",
                "spec": "spec-a", "severity": "warning", "choices": bad,
            })
            got = [r for r in store.read_all() if r["id"] == rec["id"]][0]
            assert got["choices"] is None, f"非法 choices {bad!r} 应归一为 None"

    def test_record_without_choices_field_compatible(self, store):
        rec = store.append({
            "kind": ESCALATION, "signal_type": "stuck",
            "spec": "spec-a", "severity": "critical",
        })
        got = [r for r in store.read_all() if r["id"] == rec["id"]][0]
        assert not got.get("choices")  # 无字段按无选项处理，不抛异常

    def test_merge_signal_dedup_ignores_choices(self, store):
        """去重只比对 (spec, signal_type, status_hash)：choices 差异不判为新状态。"""
        base = {"kind": SIGNAL, "signal_type": "stuck", "spec": "spec-a"}
        rec1, is_new1 = store.merge_signal({**base, "choices": list(choices_for("token_budget"))}, "h1")
        rec2, is_new2 = store.merge_signal({**base, "choices": None}, "h1")
        assert is_new1 is True and is_new2 is False
        assert rec1["id"] == rec2["id"]
        same = [r for r in store.read_all() if r["id"] == rec1["id"]]
        assert len(same) == 1  # 不产生重复记录

    def test_mark_signal_handled_only_matches_signal_kind(self, store):
        sig = store.append({"kind": SIGNAL, "signal_type": "stuck", "spec": "spec-a"})
        esc = store.append({"kind": ESCALATION, "signal_type": "stuck", "spec": "spec-b"})
        assert store.mark_signal_handled(sig["id"]) is True
        assert store.mark_signal_handled(sig["id"]) is False  # 幂等
        assert store.mark_signal_handled(esc["id"]) is False  # ESCALATION 不匹配
        assert store.mark_handled(esc["id"]) is True
        records = {r["id"]: r for r in store.read_all()}
        assert records[sig["id"]]["handled"] is True
        assert records[esc["id"]]["handled"] is True


# ── 3. 发射点接线（中心 + 直写两处 + 桶 0 确认） ─────────────────────────


class TestEmissionWiring:
    @pytest.fixture()
    def proot(self, tmp_path):
        proot = tmp_path / "proj-emit"
        (proot / ".fenix").mkdir(parents=True)
        return proot

    def _latest(self, proot: Path, signal_type: str) -> dict:
        recs = [r for r in AdminStore(proot, FakeLogger()).read_all()
                if r.get("signal_type") == signal_type]
        assert recs, f"未找到 signal_type={signal_type} 的告警记录"
        return recs[0]

    def test_center_wired_signals_carry_choices(self, proot):
        """桶 2 升级族全部经 family._send_human_escalation_alert 中心接线：
        注册表覆盖的 signal_type 写告警必含 choices（覆盖 2.1/2.3/2.4/2.5）。"""
        from core.pm_engine.family import FamilyGovernor

        gov = FamilyGovernor.__new__(FamilyGovernor)
        gov._pm = SimpleNamespace(project_root=proot, logger=FakeLogger())
        # evo-add-adjudication-choice-coverage-and-stale-nudge 3.2：排除集改用
        # SIGNAL_CHANNEL_SIGNAL_TYPES 单源——新增 SIGNAL 通道信号不再被误断言
        # 为 ESCALATION（verify_regression_missing 生产发射点写 kind=SIGNAL，
        # 不经 family 中心 choices 快照单点）；token_budget 维持显式排除
        # （独立直写通道，2.6 有专属测试）。
        wired = [
            s for s in registered_signal_types()
            if s not in ("token_budget", *SIGNAL_CHANNEL_SIGNAL_TYPES)
        ]
        for sig in wired:
            gov._send_human_escalation_alert(
                "spec-x", sig, "critical", "d", "e", "r",
            )
            rec = self._latest(proot, sig)
            assert rec.get("choices") == list(choices_for(sig)), f"{sig} 告警未携 choices"
            assert rec["kind"] == ESCALATION

    def test_bucket0_signal_no_choices_key(self, proot):
        """桶 0 确认（2.7 后半）：非注册表信号写告警不携带 choices。"""
        from core.pm_engine.family import FamilyGovernor

        gov = FamilyGovernor.__new__(FamilyGovernor)
        gov._pm = SimpleNamespace(project_root=proot, logger=FakeLogger())
        for sig in _BUCKET0_SIGNAL_TYPES:
            gov._send_human_escalation_alert("spec-x", sig, "major", "d", "e", "r")
            rec = self._latest(proot, sig)
            assert not rec.get("choices"), f"桶 0 信号 {sig} 不应携 choices"

    def test_token_budget_alert_carries_choices(self, proot):
        """2.6：token 预算告警直写 AdminStore，携 choices；记录保持未处理进
        待办队列（item ded34cd04dc5）——born-handled 会让选项永不可裁决。"""
        from core.agent_runner.token_budget import TokenAccountant

        ta = TokenAccountant(SimpleNamespace(project_root=proot, logger=FakeLogger()))
        ta._send_token_alert("spec-x", 60_000_000, 50.0, "warning", "预算 100% 警告")
        rec = self._latest(proot, "token_budget")
        assert rec.get("choices") == list(choices_for("token_budget"))
        assert not rec.get("handled")

    def test_mergeback_signal_carries_choices(self, proot):
        """2.7 前半：build_artifact_paths_missing 写 kind=SIGNAL 记录携 choices。"""
        from core.worktree_manager.mergeback import G4MergebackMixin

        mgr = G4MergebackMixin.__new__(G4MergebackMixin)
        mgr.project_root = proot
        mgr.logger = FakeLogger()
        mgr._artifacts = SimpleNamespace(is_config_unresolved=lambda: True)
        mgr._spec_from_branch = lambda branch: "spec-x"
        mgr._maybe_signal_build_artifact_paths_missing("worktree/spec-x")
        rec = self._latest(proot, "build_artifact_paths_missing")
        assert rec["kind"] == SIGNAL
        assert rec.get("choices") == list(choices_for("build_artifact_paths_missing"))


# ── 4. 三个新裁决动词 ────────────────────────────────────────────────────


class TestResetVerification:
    def test_rejects_non_frozen_spec(self, tmp_path):
        proot = _make_proot(tmp_path)
        from core.dashboard.data import reset_verification

        r = reset_verification(proot, "spec-normal", signal_type="judge_rerun_cap")
        assert not r["ok"]
        assert "未处于冻结/blocked" in r["error"]
        assert _entry(proot, "spec-normal")["status"] == "implementing"

    def test_rejects_non_verify_chain_signal(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-incomplete: 评审尝试已达上限")
        from core.dashboard.data import reset_verification

        r = reset_verification(proot, "spec-frozen", signal_type="spec-review-incomplete")
        assert not r["ok"]
        assert "不属验证链" in r["error"]
        assert _entry(proot, "spec-frozen")["status"] == "blocked"

    def test_rejects_review_rejected_freeze_by_error_text(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-rejected: 方向不成立（原状态 reviewing）")
        from core.dashboard.data import reset_verification

        r = reset_verification(proot, "spec-frozen")  # 无 signal_type → error 文本判别
        assert not r["ok"]
        assert "不属验证链" in r["error"]

    def test_success_on_judge_rerun_cap_freeze(self, tmp_path):
        proot = _make_proot(tmp_path)
        vp = proot / ".fenix" / "verify-progress" / "spec-frozen"
        vp.mkdir(parents=True)
        (vp / "test_scenarios.json").write_text("{}", encoding="utf-8")
        (vp / "_scenarios_full.json").write_text("{}", encoding="utf-8")
        (vp / "tokens.json").write_text("{}", encoding="utf-8")
        _freeze(proot, "spec-frozen", "judge_rerun_cap: judge 重跑达上限（原状态 testing）",
                _judge_rerun_count=3, _judge_cap_frozen=True, _verify_fail_rounds=2)
        from core.dashboard.data import reset_verification

        r = reset_verification(proot, "spec-frozen", note="环境已修复",
                               signal_type="judge_rerun_cap")
        assert r["ok"] is True
        assert r["target_status"] == "ready"  # 无 branch → BLOCKED→READY 回实现
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "ready"
        assert not entry.get("frozen")
        assert entry["error"] is None
        # 计数器复位按 StateMachine 读语义断言（布尔归一在生产读者侧完成；
        # dashboard parse_state 对 _ 前缀键保留原始字符串，勿用其断言真值）
        from core.state_machine import StateMachine, project_state_logger

        raw = StateMachine(proot / ".fenix" / "STATE.md",
                           project_state_logger(proot)).read_one("spec-frozen")
        assert int(raw.get("_judge_rerun_count") or 0) == 0
        assert not raw.get("_judge_cap_frozen")
        assert int(raw.get("_verify_fail_rounds") or 0) == 0
        # 场景/进度文件被删（精确 spec 名），生命周期审计侧车 tokens.json 保留
        assert not (vp / "test_scenarios.json").exists()
        assert not (vp / "_scenarios_full.json").exists()
        assert (vp / "tokens.json").exists()
        # 执行步骤明细 + note 留痕
        assert any("已删除" in s for s in r["steps"])
        assert any("计数" in s for s in r["steps"])
        assert any("裁决依据：环境已修复" in s for s in r["steps"])


class TestForceAdvance:
    def test_rejects_normal_state_spec(self, tmp_path):
        proot = _make_proot(tmp_path)
        from core.dashboard.data import force_advance

        r = force_advance(proot, "spec-normal", note="x")
        assert not r["ok"]
        assert "未处于冻结/blocked" in r["error"]
        assert _entry(proot, "spec-normal")["status"] == "implementing"

    def test_rejects_unsupported_target(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽")
        from core.dashboard.data import force_advance

        r = force_advance(proot, "spec-frozen", target_status="pushed")
        assert not r["ok"]
        assert "不支持的目标状态" in r["error"]
        assert _entry(proot, "spec-frozen")["status"] == "blocked"

    def test_advance_frozen_to_done_with_trace(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽（原状态 implementing）")
        from core.dashboard.data import force_advance

        r = force_advance(proot, "spec-frozen", note="缺口可接受")
        assert r["ok"] is True
        assert r["status"] == "done"
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "done"
        assert not entry.get("frozen")
        assert entry["error"] is None
        # 留痕：步骤明细 + STATE 日志通道含人工豁免标记与 note 原文
        assert any("人工豁免推进" in s and "缺口可接受" in s for s in r["steps"])
        log_text = (proot / ".fenix" / "logs" / "fenix-harness.log").read_text(encoding="utf-8")
        assert "Transition: spec-frozen blocked → done" in log_text
        assert "人工豁免推进" in log_text and "缺口可接受" in log_text

    def test_rejects_user_directive_freeze(self, tmp_path):
        # 用户指令冻结（FREEZE_ERROR_PREFIX 前缀）形态被前置拒绝（与同模块
        # 六个姊妹裁决动词同口径）：机器冻结用例（上方 impl_budget_exhausted
        # 站点文案）不能证明用户冻结不绕门，本用例钉死「先解冻再裁决」。
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "用户指令冻结：原状态 blocked · 成本止损")
        from core.dashboard.data import force_advance

        r = force_advance(proot, "spec-frozen", note="缺口可接受")
        assert not r["ok"]
        assert "用户指令冻结" in r["error"]
        assert "须先解冻" in r["error"]
        # 冻结面原样保留（未静默解冻直推 done）
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "blocked"
        assert entry.get("frozen")
        assert (entry.get("error") or "").startswith("用户指令冻结：")


class TestSkipReviewGate:
    def test_rejects_review_rejected_freeze(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-rejected", "spec-review-rejected: 方向不成立（原状态 reviewing）")
        from core.dashboard.data import skip_review_gate

        r = skip_review_gate(proot, "spec-rejected", note="x")
        assert not r["ok"]
        assert "不支持跳过" in r["error"]
        assert _entry(proot, "spec-rejected")["status"] == "blocked"

    def test_rejects_non_review_freeze(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "judge_rerun_cap: judge 重跑达上限")
        from core.dashboard.data import skip_review_gate

        r = skip_review_gate(proot, "spec-frozen", note="x")
        assert not r["ok"]
        assert "spec-review-incomplete" in r["error"]

    def test_success_on_review_incomplete_freeze(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-incomplete: 评审尝试已达上限（原状态 reviewing）",
                _review_attempts=3, reviewer_run="run-x")
        from core.dashboard.data import skip_review_gate

        r = skip_review_gate(proot, "spec-frozen", note="模型链已修复")
        assert r["ok"] is True
        assert r["status"] == "ready"
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "ready"
        assert not entry.get("frozen")
        assert entry["error"] is None
        assert int(entry.get("_review_attempts") or 0) == 0
        assert not entry.get("reviewer_run")
        assert entry.get("reviewer_run") is None
        # 留痕：人工授权跳过评审 + note
        assert any("人工授权跳过评审" in s and "模型链已修复" in s for s in r["steps"])

    def test_success_on_reviewing_structured_frozen(self, tmp_path):
        """BUG-01 回归：结构化 frozen=True 是独立判据，reviewing+frozen 可跳过。

        SPEC 语义形态（specs/adjudication-actions「状态 reviewing + frozen」）：
        冻结起源态 reviewing 直接携结构化冻结标记时，原实现首行
        ``status != 'blocked'`` 提前返回误判未冻结，CLI/API/Web 三条消费
        通道全被拒（验证 5 场景聚合 Bug）。
        """
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-incomplete: 评审尝试已达上限",
                status="reviewing", _review_attempts=3, reviewer_run="run-x")
        from core.dashboard.data import skip_review_gate

        r = skip_review_gate(proot, "spec-frozen", note="模型链已修复")
        assert r["ok"] is True
        assert r["status"] == "ready"
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "ready"
        assert not entry.get("frozen")
        assert entry["error"] is None
        assert int(entry.get("_review_attempts") or 0) == 0

    def test_reject_rejected_freeze_on_reviewing_structured_frozen(self, tmp_path):
        """BUG-01 回归：reviewing+frozen 的评审否决冻结走专属拒绝分支而非「未冻结」。"""
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-rejected", "spec-review-rejected: 方向不成立（原状态 reviewing）",
                status="reviewing")
        from core.dashboard.data import skip_review_gate

        r = skip_review_gate(proot, "spec-rejected", note="x")
        assert not r["ok"]
        assert "不支持跳过" in r["error"]
        entry = _entry(proot, "spec-rejected")
        assert entry["status"] == "reviewing"
        assert entry.get("frozen") is True


# ── 5. choice 映射执行器（含 4.2 消费路径） ──────────────────────────────


class TestExecuteAdjudicationChoice:
    def test_illegal_choice_for_registered_signal_rejected(self, tmp_path):
        proot = _make_proot(tmp_path)
        from core.dashboard.data import execute_adjudication_choice

        r = execute_adjudication_choice(proot, "spec-frozen", "force_advance",
                                        signal_type="token_budget")
        assert not r["ok"]
        assert "不在信号 'token_budget' 的选项集内" in r["error"]

    def test_force_advance_via_executor(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽")
        from core.dashboard.data import execute_adjudication_choice

        r = execute_adjudication_choice(proot, "spec-frozen", "force_advance",
                                        note="缺口可接受", signal_type="impl_budget_exhausted")
        assert r["ok"] is True
        assert r["action"] == "force_advance"
        assert _entry(proot, "spec-frozen")["status"] == "done"

    def test_ignore_noop_success(self, tmp_path):
        proot = _make_proot(tmp_path)
        from core.dashboard.data import execute_adjudication_choice

        r = execute_adjudication_choice(proot, "spec-normal", "ignore",
                                        signal_type="token_budget")
        assert r["ok"] is True
        assert _entry(proot, "spec-normal")["status"] == "implementing"

    def test_freeze_stop_loss_action_failure_not_fake_success(self, tmp_path):
        """动作失败不假成功：终态 spec 冻结止损被拒（ok=False + error）。"""
        proot = _make_proot(tmp_path)
        from core.dashboard.data import execute_adjudication_choice

        r = execute_adjudication_choice(proot, "spec-done", "freeze_stop_loss",
                                        signal_type="token_budget")
        assert r["ok"] is False
        assert r["error"]
        assert _entry(proot, "spec-done")["status"] == "done"  # 状态不变

    def test_abandon_soft_deletes(self, tmp_path):
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-incomplete: 评审尝试已达上限")
        from core.dashboard.data import execute_adjudication_choice

        r = execute_adjudication_choice(proot, "spec-frozen", "abandon",
                                        note="不要了", signal_type="spec-review-incomplete")
        assert r["ok"] is True
        from core.dashboard.data import parse_state

        assert "spec-frozen" not in parse_state(proot)

    def test_apply_choice_execution_admin_path(self, tmp_path):
        """4.2：Administrator 处置记录 choice_id 非空 → 执行路径触达。

        evo-block-admin-direct-exclusive-choice：人类拍板面专属 choice
        （force_advance）在执行机器入口被守卫拒绝（ok=false + skipped），
        spec 状态机不被触碰——直派/自动执行 agent 通道不再越权执行
        人类专属裁决（原用例断言 force_advance 真执行至 done，该行为
        已按本 SPEC 收口为越界拦截）。
        """
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽")
        from core.agent_runner.result_gate import AdminDisposition
        from core.admin_monitor import AdminMonitor

        mon = AdminMonitor.__new__(AdminMonitor)
        mon.project_root = proot
        mon.logger = FakeLogger()
        disp = AdminDisposition(run_id="r1", choice_id="force_advance",
                                actions_taken="缺口可接受的依据")
        outcome = mon._apply_choice_execution(
            {"signal_type": "impl_budget_exhausted", "spec": "spec-frozen"}, disp)
        assert outcome is not None
        assert not outcome["ok"]
        assert outcome.get("skipped")
        assert "人类拍板面专属" in (outcome.get("error") or "")
        assert _entry(proot, "spec-frozen")["status"] == "blocked"

    def test_apply_choice_execution_empty_choice_noop(self, tmp_path):
        """choice_id 缺省（存量处置记录）不触发任何动作。"""
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽")
        from core.agent_runner.result_gate import AdminDisposition
        from core.admin_monitor import AdminMonitor

        mon = AdminMonitor.__new__(AdminMonitor)
        mon.project_root = proot
        mon.logger = FakeLogger()
        mon._apply_choice_execution(
            {"signal_type": "impl_budget_exhausted", "spec": "spec-frozen"},
            AdminDisposition(run_id="r1"))
        assert _entry(proot, "spec-frozen")["status"] == "blocked"  # 未动

    def test_apply_choice_execution_global_signal_scoped_choice_skipped(self, tmp_path):
        """fix-global-signal-choice-execution 2.1：全局信号 × spec 作用域 choice
        被跳过（not-ok + skipped），spec 状态机未被触碰——终态回写按 not-ok
        拦截，信号不回写 resolved。spec=None 与占位 'global' 两形态均覆盖。"""
        proot = _make_proot(tmp_path)
        _freeze(proot, "spec-frozen", "spec-review-incomplete: 评审尝试已达上限")
        from core.agent_runner.result_gate import AdminDisposition
        from core.admin_monitor import AdminMonitor
        from core.dashboard.data.adjudication_choices import is_global_spec

        mon = AdminMonitor.__new__(AdminMonitor)
        mon.project_root = proot
        mon.logger = FakeLogger()
        for gspec in (None, "global"):
            assert is_global_spec(gspec)
            outcome = mon._apply_choice_execution(
                {"signal_type": "spec-review-incomplete", "spec": gspec},
                AdminDisposition(run_id="r1", choice_id="retry_review"),
            )
            assert outcome is not None and outcome["ok"] is False
            assert outcome.get("skipped") is True
            assert outcome.get("action") == "retry_review"
            # 真实 spec 状态机未被触碰（retry_review 的解冻未发生）
            assert _entry(proot, "spec-frozen")["status"] == "blocked"

    def test_apply_choice_execution_global_signal_nonscoped_choice_executes(self, tmp_path):
        """fix-global-signal-choice-execution 1.3：全局信号保留非作用域收口
        ——未注册 signal_type（daemon_errors）经非 spec_scoped 全表反查放行，
        ack_self_heal 照常执行，全局信号收口不断路。"""
        proot = _make_proot(tmp_path)
        from core.agent_runner.result_gate import AdminDisposition
        from core.admin_monitor import AdminMonitor

        mon = AdminMonitor.__new__(AdminMonitor)
        mon.project_root = proot
        mon.logger = FakeLogger()
        outcome = mon._apply_choice_execution(
            {"signal_type": "daemon_errors", "spec": "global"},
            AdminDisposition(run_id="r1", choice_id="ack_self_heal"),
        )
        assert outcome["ok"] is True
        assert outcome["action"] == "ack_self_heal"


class TestRequiresPayloadChoice:
    """fix-admin-choice-payload-and-scenario-pairing 1.1：注册表 requires_payload
    单源——revise_scenario_reverify 声明置位、未声明选项缺省 False、未注册 id
    兜底 False；载荷要求判定收敛注册表（choice_requires_payload 助手）。"""

    def test_revise_scenario_reverify_declares_requires_payload(self):
        from core.dashboard.data.adjudication_choices import resolve_choice

        choice, reason = resolve_choice(
            "revise_scenario_reverify", "inconclusive_loop")
        assert reason == ""
        assert choice is not None
        assert choice["requires_payload"] is True

    def test_helper_exact_bucket_true(self):
        from core.dashboard.data.adjudication_choices import choice_requires_payload

        assert choice_requires_payload(
            "revise_scenario_reverify", "inconclusive_loop") is True

    def test_undeclared_choice_defaults_false(self):
        """未声明 requires_payload 的选项按 False 处理（缺省无需载荷）。"""
        from core.dashboard.data.adjudication_choices import (
            choice_requires_payload,
            resolve_choice,
        )

        for cid, sig in (("manual_fixed_reverify", "impl_budget_exhausted"),
                         ("force_advance", "impl_budget_exhausted"),
                         ("abandon", "spec-review-incomplete"),
                         ("ack_self_heal", "daemon_errors")):
            choice, reason = resolve_choice(cid, sig)
            assert reason == "", f"{cid} 应可解析"
            assert not choice.get("requires_payload", False), (
                f"{cid} 未声明 requires_payload，缺省须按 False 处理")
            assert choice_requires_payload(cid, sig) is False

    def test_unregistered_id_defaults_false(self):
        """choice 未注册 / 不在桶内 / 空 id：解析异常兜底 False，不拦处置。"""
        from core.dashboard.data.adjudication_choices import choice_requires_payload

        assert choice_requires_payload("nope", "inconclusive_loop") is False
        # revise_scenario_reverify 是 spec_scoped 动作：未注册 signal_type 反查
        # 被收紧拒解析（scoped-no-reverse）→ None → 兜底 False
        assert choice_requires_payload(
            "revise_scenario_reverify", "daemon_errors") is False
        assert choice_requires_payload("", "inconclusive_loop") is False

    def test_only_revise_scenario_reverify_declares_payload(self):
        """全表仅 revise_scenario_reverify 置 true：五桶共享同一单源常量
        （register-revise-scenario-choice-on-intervention-signals 1.3 三桶 +
        evo-register-warning-stale-triage-bucket 新增 warning_stale_triage +
        add-chain-signal-buckets 1.1 新增 scenario_defect_reroute_exhausted），
        恰五处 (sig, id) 声明且 id 同一，无第六处。"""
        declared = {
            (sig, c["id"])
            for sig, choices in ADJUDICATION_CHOICES.items()
            for c in choices
            if c.get("requires_payload")
        }
        assert declared == {
            ("inconclusive_loop", "revise_scenario_reverify"),
            ("manual-intervention", "revise_scenario_reverify"),
            ("verify_env_blocked", "revise_scenario_reverify"),
            ("warning_stale_triage", "revise_scenario_reverify"),
            ("scenario_defect_reroute_exhausted", "revise_scenario_reverify"),
        }

    def test_declaration_is_pure_static_bool(self):
        """注册表保持纯静态：声明位为模块常量内的布尔静态声明。"""
        for sig, choices in ADJUDICATION_CHOICES.items():
            for c in choices:
                if "requires_payload" in c:
                    assert isinstance(c["requires_payload"], bool), (
                        f"{sig}/{c['id']} requires_payload 须为布尔静态声明")

    def test_helper_resolve_exception_falls_back_false(self, monkeypatch):
        """resolve_choice 抛异常时助手兜底 False（不拦处置，执行器兜底）。"""
        from core.dashboard.data import adjudication_choices as mod

        def boom(cid, sig=""):
            raise RuntimeError("registry unavailable")

        monkeypatch.setattr(mod, "resolve_choice", boom)
        assert mod.choice_requires_payload(
            "revise_scenario_reverify", "inconclusive_loop") is False


class TestScenarioDisputeSignalBuckets:
    """register-revise-scenario-choice-on-intervention-signals 2.1-2.4：
    manual-intervention / verify_env_blocked 两信号桶注册场景修订重验出口
    ——Administrator 自动处置通道经 resolve_choice 桶内精确解析可达，不再因
    scoped-no-reverse 被拒（2026-10-30 evo-refine-midflight-outlier-dims、
    2026-11-03 add-knowledge-inbox-pipeline 两次实弹缺口）。"""

    _NEW_BUCKETS = ("manual-intervention", "verify_env_blocked")

    def test_resolve_hits_new_buckets_with_payload_gate(self):
        """2.1：两新桶内精确命中，返回 dict 拷贝且 requires_payload /
        spec_scoped 置位（载荷门与作用域语义与 inconclusive_loop 逐字一致）。"""
        from core.dashboard.data.adjudication_choices import resolve_choice

        for sig in self._NEW_BUCKETS:
            choice, reason = resolve_choice("revise_scenario_reverify", sig)
            assert reason == "", f"{sig} 应命中"
            assert isinstance(choice, dict)
            assert choice["id"] == "revise_scenario_reverify"
            assert choice["action"] == "revise_scenario_reverify"
            assert choice["requires_payload"] is True
            assert choice["spec_scoped"] is True

    def test_three_buckets_resolve_identically(self):
        """2.2：三桶解析返回的选项 dict 逐项相等（跨桶单源不漂移）。"""
        from core.dashboard.data.adjudication_choices import resolve_choice

        base = resolve_choice("revise_scenario_reverify", "inconclusive_loop")
        assert base[1] == "" and base[0] is not None
        for sig in self._NEW_BUCKETS:
            got = resolve_choice("revise_scenario_reverify", sig)
            assert got == base, f"{sig} 解析与 inconclusive_loop 漂移: {got}"

    def test_guards_do_not_regress(self):
        """2.3：未注册信号解析该 id 仍 scoped-no-reverse（全表反查收紧语义
        与注册前一致）；已注册桶内不含该 id 仍 not-in-bucket（不跨信号放行）。"""
        from core.dashboard.data.adjudication_choices import resolve_choice

        assert resolve_choice("revise_scenario_reverify", "daemon_errors") == (
            None, "scoped-no-reverse")
        assert resolve_choice("revise_scenario_reverify", "spec-review-rejected") == (
            None, "not-in-bucket")

    def test_choice_requires_payload_true_on_new_buckets(self):
        """2.4：载荷门单源判定在两新桶均为 True。"""
        from core.dashboard.data.adjudication_choices import choice_requires_payload

        for sig in self._NEW_BUCKETS:
            assert choice_requires_payload("revise_scenario_reverify", sig) is True


# ── 6. alert-resolve 端点闭环 ────────────────────────────────────────────


class _AdjTestServer:
    """真实 DashboardHTTPServer + JSON POST 助手（对齐 test_admin._AlertTestServer）。"""

    def __init__(self, proot: Path, tmp_path: Path):
        from core.dashboard.registry import Registry
        from core.dashboard.server import DashboardHTTPServer, find_free_port

        cfg = tmp_path / "dashboard.yaml"
        reg = Registry(config_path=cfg)
        reg.save({"port": 8787,
                  "projects": [{"name": "proj-adj", "path": str(proot)}],
                  "scan_dirs": [str(tmp_path / "scan-empty")]})
        static_dir = Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static"
        self.port = find_free_port(30000)
        self.httpd = DashboardHTTPServer(("127.0.0.1", self.port), reg, static_dir)
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()

    def post_json(self, path: str, payload: dict):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = json.dumps(payload).encode("utf-8")
        try:
            conn.request("POST", path, body=body,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def resolve_fx(tmp_path):
    proot = _make_proot(tmp_path)
    _freeze(proot, "spec-frozen", "impl_budget_exhausted: 预算耗尽（原状态 implementing）",
            _impl_run_budget_used=5)
    store = AdminStore(proot, FakeLogger())
    esc = store.append({
        "kind": ESCALATION, "signal_type": "impl_budget_exhausted",
        "spec": "spec-frozen", "severity": "critical",
        "description": "实现预算耗尽", "evidence": "n=5",
        "choices": list(choices_for("impl_budget_exhausted")),
    })
    srv = _AdjTestServer(proot, tmp_path)
    try:
        yield proot, store, srv, esc
    finally:
        srv.stop()


class TestAlertResolveEndpoint:
    def _post(self, srv, esc_id, choice_id, note="", project="proj-adj"):
        return srv.post_json("/api/alert-resolve", {
            "project": project, "alert_id": esc_id, "choice_id": choice_id,
            "note": note,
        })

    def test_full_loop_success(self, resolve_fx):
        """一次选择 = 动作执行 + 状态推进 + handled + 处置留痕。"""
        proot, store, srv, esc = resolve_fx
        status, data = self._post(srv, esc["id"], "force_advance", note="缺口可接受")
        assert status == 200
        assert data["ok"] is True
        assert data["action"] == "force_advance"
        entry = _entry(proot, "spec-frozen")
        assert entry["status"] == "done" and not entry.get("frozen")
        records = store.read_all()
        alert = [r for r in records if r["id"] == esc["id"]][0]
        assert alert["handled"] is True
        disps = [r for r in records if r.get("kind") == DISPOSITION
                 and r.get("source") == "alert-resolve"]
        assert len(disps) == 1
        assert disps[0]["choice_id"] == "force_advance"
        assert disps[0]["note"] == "缺口可接受"
        assert "冻结解除" in disps[0]["action_taken"]

    def test_illegal_choice_rejected_400_with_legal_set(self, resolve_fx):
        proot, store, srv, esc = resolve_fx
        status, data = self._post(srv, esc["id"], "nope")
        assert status == 400
        assert "合法选项" in data["error"]
        assert "force_advance" in data["error"]  # 错误说明合法选项集
        # 告警未 handled、spec 状态不变
        alert = [r for r in store.read_all() if r["id"] == esc["id"]][0]
        assert not alert.get("handled")
        assert _entry(proot, "spec-frozen")["status"] == "blocked"

    def test_cross_signal_choice_rejected(self, resolve_fx):
        """choice 不在告警 signal_type 选项集内 → 400（记录内 choices 优先校验）。"""
        proot, store, srv, esc = resolve_fx
        status, data = self._post(srv, esc["id"], "skip_review_gate")
        assert status == 400
        assert not _entry(proot, "spec-frozen").get("status") == "ready"

    def test_duplicate_resolve_conflict_409(self, resolve_fx):
        proot, store, srv, esc = resolve_fx
        status, _ = self._post(srv, esc["id"], "force_advance")
        assert status == 200
        status2, data2 = self._post(srv, esc["id"], "force_advance")
        assert status2 == 409
        disps = [r for r in store.read_all()
                 if r.get("kind") == DISPOSITION and r.get("source") == "alert-resolve"]
        assert len(disps) == 1  # 不重复执行动作

    def test_action_failure_not_marked_handled(self, tmp_path):
        """动作失败：结构化错误含已执行步骤说明，告警保持未处理。"""
        proot = _make_proot(tmp_path)
        store = AdminStore(proot, FakeLogger())
        esc = store.append({
            "kind": ESCALATION, "signal_type": "token_budget",
            "spec": "spec-done", "severity": "warning",  # 终态 spec：止损动作必败
            "description": "预算 100%", "evidence": "ratio=120%",
            "choices": list(choices_for("token_budget")),
        })
        srv = _AdjTestServer(proot, tmp_path)
        try:
            status, data = srv.post_json("/api/alert-resolve", {
                "project": "proj-adj", "alert_id": esc["id"],
                "choice_id": "freeze_stop_loss", "note": "",
            })
            assert status == 400
            assert "终态" in data["error"]
            alert = [r for r in store.read_all() if r["id"] == esc["id"]][0]
            assert not alert.get("handled")  # 不假成功
            assert _entry(proot, "spec-done")["status"] == "done"
        finally:
            srv.stop()

    def test_unknown_alert_404_and_unknown_project_404(self, resolve_fx):
        proot, store, srv, esc = resolve_fx
        status, _ = self._post(srv, "nonexistent-id", "force_advance")
        assert status == 404
        status2, _ = self._post(srv, esc["id"], "force_advance", project="nope")
        assert status2 == 404
