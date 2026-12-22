"""pipeline.py — VerificationPipeline 门面组装 + 三阶段验证主流程（refactor-verification-module D2/D4）。

本模块承载 VerificationPipeline 门面骨架与 `_run_three_stage_verification`
（1165 行大函数，**整体搬移不拆分**，内部逻辑不动）。全部职责组已按 D2 分组
表迁入独立子模块（report_gate / branch_guard / infra_classify / scenario_gate /
serving / judge_gate / escalation / legacy / verdict_evidence），本模块以
薄委托方法保留全部既有 `self.<方法名>` 调用形态。

SPEC 状态经门面回引 self._context.state_machine（design D3 规则 3）；本轮缓存态
_last_scenario_diff / _last_interaction_contract 随组件同迁（design D3 规则 1），
门面经 property 委托保持原路径可用。

"""

from pathlib import Path
from datetime import datetime, timezone
import functools
import json
import math
import re
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

# judge-scenario-repair：judge 原地场景修复预算（_SCENARIO_REPAIR_MAX_ROUNDS）
# 单点定义见 core.state_machine（与 escalation.py 同源，防两侧调参漂移）。

# D9：`ensure_main_tree_deps` / `run_prepare_steps` / `load_verify_contract` /
# `rewrite_scenarios_origin` 不再在此模块顶层绑定——调用点经包命名空间
# （`import core.pm_engine.verification as _facade`）延迟解析，使
# `patch("core.pm_engine.verification.<name>")` 语义保持（见 __init__.py）。
# 本模块不再从 verify_contract 顶层绑定任何名字（此前的 5 个服务器/依赖
# 名为单体拆分遗留死导入，已移除）。

# fix-verdict-read-failclosed D3：与 runner 产物硬门共用同一 status 白名单单一来源
# （prompt_builder 定义、两侧 import，避免双实现漂移）。
# fix-verdict-read-failclosed D3：PLANNER_RESULT_STATUS_WHITELIST 随裁决读取
# 迁至 report_gate.py（verification/report_gate.py 消费）。
# fix-verdict-retry-misattribution D3：frozen 门 error 文案与 runner.py 派发门共用
# 同一导出常量（防文案改动使匹配失效），取消判定沿用 AgentRunResult.cancelled 结构化
# 字段（非字符串匹配）。
from core.agent_runner.runner import FROZEN_TERMINATED_ERROR_PREFIX

# code-review item 17e5cb41806e：provider 熔断判定文案与生产源
# （provider_circuit._circuit_open_error）共用同一导出常量（与上方
# FROZEN_TERMINATED_ERROR_PREFIX 同一约定，防 provider_circuit 侧措辞
# 调整使本文件多处子串匹配静默失效、熔断轮误走 blocked fail-closed）。
from core.agent_runner.provider_circuit import PROVIDER_CIRCUIT_ERROR_MARKER

# code-review item b3d583fb6c4f：应用不可达门禁写入 tester_run 的伪标记（非真实
# run_id）。消费方口径已核（2026-10）：event_bus._recover_testing 有意不按
# tester_run 硬挡（docstring 明示本标记形态）；event_bus implemented 分支 /
# family / queue 仅做 truthy 判空或置 None 清锚；dashboard summary 原样透传、
# 前端无消费（无按值关联 AgentRun 或链接渲染）；state_machine.transition 的
# trigger_run_id 仅作流水留痕不回查 run。下游若新增「按 tester_run 关联
# AgentRun / 渲染链接」逻辑，须按本常量值豁免。
TESTER_RUN_BLOCKED_APP_UNREACHABLE = "blocked:app-unreachable"

from core.timelib import from_epoch

# 验证在飞互斥信号（evo-scenario-exec-tree-isolation 2.1）：主树执行轮执行窗
# 前后 mark/clear，merge-back 侧（core/worktree_manager/mergeback.py）有界
# 等待消费；执行根日志边沿标记对常量亦单源于此（pipeline 落笔、mergeback
# 兜底探测，两侧共用同一出处防措辞漂移）。worktree_manager 包不反向依赖
# pm_engine，无循环导入。
from core.worktree_manager.mergeback import (  # noqa: E402
    VERIFY_EXEC_DONE_MARKER,
    VERIFY_EXEC_START_MARKER,
    clear_verification_inflight,
    mark_verification_inflight,
)

# verified 收口清零/复位字段集已收敛单源（code-review item e143213f2b45）：
# 各计数/豁免/旗标字段常量改经 fastlane.VERIFIED_RESET_FIELDS 统一引用
# （与 legacy 车道同表），门面不再直引；唯一清零点=verified 落定与
# unfreeze_spec 的语义不变。
from core.state_machine import (
    SCENARIO_REPAIR_EXHAUSTED_FIELD,
    # 纯归因停泊位（evo-pure-attribution-parking-recovery-guard 1.1）：字段名
    # 单源定义在 state_machine（与 FROZEN_HOLD_FIELD 既有写点同源）
    FROZEN_HOLD_FIELD,
    # judge 硬上限修复推进豁免（evo-judge-rerun-cap-repair-exempt 1.2：受理
    # 写点置旗标，单点定义与 judge_gate 消费点同源）
    JUDGE_CAP_EXEMPT_MAX,
    JUDGE_CAP_EXEMPT_USED_FIELD,
    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD,
    # judge 场景修复申报计数留痕三字段（fix-judge-budget-counters-alignment
    # D3/D4：受理门写点维护，单点定义与 judge_gate 告警取数同源）
    JUDGE_REPAIR_CLAIMS_FIELD,
    JUDGE_REPAIR_REJECTED_FIELD,
    JUDGE_REPAIR_LAST_SUMMARY_FIELD,
    # env 豁免 STATE 字段/修订生命周期字段单源（evo-fix-env-exemption-gate-
    # conflict-and-scenario-revision-exit：与 admin_actions/escalation 同源）
    SCENARIO_REVISION_PENDING_FIELD,
    # judge-scenario-repair：修复预算单点定义在 state_machine（与 escalation.py 同源）
    _SCENARIO_REPAIR_MAX_ROUNDS,
)

# refactor-verification-module 阶段3.3：infra 失败归因/历史/回拨组已迁 infra_classify.py。
# reclassify_infra_rounds 由 verification/__init__ 从 infra_classify 再导出，门面
# 不保留类内委托（消费方走 engine.py 同名方法）。
from core.pm_engine.verification.infra_classify import (
    _append_fail_history,
    _clear_fail_history,
    _detect_uniform_verify_failure,
    _failed_scenario_ids,
    _fail_history_path,
    _normalize_fail_signature,
    _read_fail_history,
    _record_infra_failure,
    _scenario_classification_distribution,
    _verifier_error_is_infra,
    enrich_failure_class,
)

# refactor-verification-module 阶段3.4：场景冻结/交互契约/静态检查组已迁 scenario_gate.py，
# 7 个方法以薄委托保留在门面（见类内同名方法）。
from core.pm_engine.verification.scenario_gate import (
    _apply_interaction_contract,
    _apply_scenario_freeze,
    _render_scenario_change_section_to_report,
    _run_contract_static_check,
    _run_scenario_static_check,
    _write_verify_contract_missing,
    atomic_write_text,
    preflight_contract_serve_sync,
)

# add-pipeline-throughput-governance 4.x：bug-found 小缺陷 fastlane（三条件判定
# /code-fix 承接/子集重验）独立模块，经门面转发注册表暴露为管线方法。
from core.pm_engine.verification.fastlane import (
    evaluate_fastlane,
    dispatch_minor_defect_fastlane,
    fastlane_decision_path,
    merge_subset_report,
    union_subset_ids,
    _scenario_view,
    VERIFIED_RESET_FIELDS,
)

# refactor-verification-module 阶段3.6：judge 派发门/重跑上限/降级上下文组已迁 judge_gate.py，
# 8 个方法与 _MAX_JUDGE_RERUNS 常量以薄委托保留在门面（见类内同名方法）。
from core.pm_engine.verification.judge_gate import (
    _MAX_JUDGE_RERUNS,
    _all_green_fast_path,
    _budget_conserve_state,
    _clear_degrade_context,
    _judge_charge_verdict_retry,
    _judge_dispatch_gate,
    _judge_hard_cap_freeze,
    _judge_rerun_count,
    _last_planner_cost_usd,
    _last_planner_run_cost,
    # 布尔 STATE 字面量读法单源（code-review item ace41e622f21：
    # _scenario_revision_reentry 的本地字面量清单并入此单源）。
    _state_flag_true,
    _write_degrade_context,
)

def _parallel_plan_scenario_def(sc) -> dict:
    """场景元素 → 定义视图 dict（add-verify-lane-throughput 4.2 内部助手）。

    生产路径场景元素是 ``load_scenarios`` 产出的 TestScenario 对象（属性访问
    、``to_dict()`` 序列化），dict 仅见于测试/合成路径。裁剪与合成只读定义
    字段（id/description/depends_on）作指纹与出处判定，本助手把两种形态归一
    为 dict 视图；非法元素返回 {}（调用方按未标记处理，fail-closed 照跑）。
    """
    if isinstance(sc, dict):
        return sc
    to_dict = getattr(sc, "to_dict", None)
    if callable(to_dict):
        try:
            d = to_dict()
            return d if isinstance(d, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
    return {}


# 场景定义视图 → sid 的无 id 兜底常量（code-review item b81fe155c73b）：裁剪侧
# （_prune_rescan_scenarios 的缓存键/执行集标识）与合成侧
# （_merge_cached_scenario_results 的排序查表）此前各写一份兜底（"#{i}" vs ""），
# 同一无 id 场景两处键不同、报告顺序与裁剪决策可能错位——收敛本助手单点维护。
_SCENARIO_SID_FALLBACK_FMT = "#{i}"


def _parallel_plan_scenario_sid(d: dict, index: int) -> str:
    """场景定义视图 → sid（裁剪缓存键与合成排序共用的单源口径）。

    scenario_id 缺省回退 id，两者皆缺回退位置标识 ``#{index}``（裸 str(None)
    会生成字面量 "None" 键，可写盘但永不被消费侧命中）。两侧调用点遍历的是
    同一 full 场景列表、枚举序一致，位置兜底因此可对位。
    """
    return str(
        d.get("scenario_id") or d.get("id") or _SCENARIO_SID_FALLBACK_FMT.format(i=index)
    )


# refactor-verification-module 阶段3.5：serving 工作树/实例/端口组已迁 serving.py，
# 18 个方法以薄委托保留在门面（见类内同名方法）。
from core.pm_engine.verification.serving import (
    _current_instance_base_url,
    _current_verify_round,
    _dist_probe_block_report,
    _ensure_app_reachable,
    _ensure_serving_worktree,
    _evict_spec_serving,
    _finalize_static,
    _open_boot_log,
    _port_responds,
    _probe_dist_freshness,
    _read_boot_log_tail,
    _register_serving_instance,
    _remove_serving_worktree,
    _rewrite_scenario_port,
    _serve_command_in_main,
    _serve_command_in_worktree,
    _serve_repair_branch_instance,
    _serve_static_in_main,
    _serve_static_in_worktree,
    _serving_port_for_spec,
    _unregister_serving_instance,
)

# refactor-verification-module 阶段3.7：escalation/legacy/verdict_evidence 三组已迁。
from core.pm_engine.verification.escalation import (
    _clear_inconclusive_reverify_flag,
    _env_whitewash_gate,
    _escalate_env_blocked,
    _escalate_scenario_defect_reroute,
    _escalate_scenario_repair_exhausted,
    _handle_env_blocked_inconclusive,
    _handle_env_exemption_handshake,
    _handle_judge_env_declared,
    _handle_verdict_env_exemption_inconclusive,
    _judge_bugs_declare_env,
    _schedule_scenario_repair_reverify,
    _SCENARIO_REPAIR_REVERIFY_DELAY_SECONDS,
    _scenario_defect_reroute_gate,
    _speculative_bug_found_gate,
    _update_warning_streaks,
    _verdict_env_exemption_level2,
    _warning_stale_triage_alert,
    _write_inconclusive_loop_signal,
)
from core.pm_engine.verification.legacy import (
    _discard_if_not_testing,
    _run_legacy_verification,
)
from core.pm_engine.verification.verdict_evidence import (
    _clear_requeue_manifest,
    _clear_resynthesis_directive,
    _clear_verdict_violations,
    _escalate_dedup_resynthesis,
    _handle_attr_dedup_rejection,
    _handle_scenario_requeue,
    _persist_verdict_cache,
    _read_resynthesis_directive,
    _record_verdict_adoption,
    _resynthesis_directive_path,
    _resynthesis_directive_scenarios,
    _verified_gate_refuses,
    _verified_verdict_persisted,
    _verify_verdict_evidence,
    _verdict_violations_evidence,
    _verdict_violations_path,
    _write_resynthesis_directive,
    _write_verdict_violations,
)

# refactor-verification-module 阶段3：verification/ 子包已成立，
# core.pm_engine.verification.context 自然可解析。
from core.pm_engine.verification.context import PipelineContext

# refactor-verification-module 阶段3.1：裁决读取/报告闸门组已迁 report_gate.py，
# VerdictReadResult 与 7 个读取/闸门函数以薄委托方法保留在门面（见类内同名方法）。
from core.pm_engine.verification.report_gate import (
    VerdictReadResult,
    _check_verification_gate,
    _ensure_verification_report,
    _read_planner_result,
    _read_verdict,
    _read_verifier_result,
    _read_verify_report,
    _verifier_result_is_stale,
    verify_progress_dir,
)

# refactor-verification-module 阶段3.2：分支门/交付物门组已迁 branch_guard.py，
# 模块级函数 re-export（被 engine.py / admin_monitor / test_pm_verification 消费）；
# 类内方法以薄委托保留在门面（见类内同名方法）。
from core.pm_engine.verification.branch_guard import (
    _branch_commit_count,
    _branch_merged_into_tree,
    _deliverable_gate_missing,
    _disputed_deliverables,
    _extract_replan_error_items as _bg_extract_replan_error_items,
    _implementation_branch_has_commits,
    _implementer_zero_change,
    _replan_errors_unconsumed as _bg_replan_errors_unconsumed,
    _tasks_md_relint_from_branch,
    _tasks_md_relint_from_worktree,
    resolve_env_blocked_reset_path,
)

# 常量归属 serving 组，此处 re-export
from core.pm_engine.verification.serving import (
    LEGACY_START_PROBE_ATTEMPTS,
    LEGACY_START_PROBE_INTERVAL_SECONDS,
    POST_READY_SETTLE_SECONDS,
)

# 常量归属 branch_guard 组，此处 re-export（code-review item c852ab20c86e：
# 自文件末尾上移至顶部 import 区与 serving 常量同址集中，末尾只留模块级
# 常量定义）
from core.pm_engine.verification.branch_guard import ENV_BLOCK_MERGE_CHECK_TIMEOUT_SECONDS


# ── 冻结场景损坏升级文案单源（code-review item 928d8348a5be）────────────
def _corrupt_freeze_options(
    spec_name: str, extra: str = "", reason: str = "冻结场景文件损坏或验收失败"
) -> str:
    """「冻结场景文件损坏或验收失败」处置选项文案（_load_frozen_or_escalate
    五个升级点复用单源，防内联复制漂移）；extra 拼接在②之后的附加条目
    （如迁移轮的第③条回退指引）；reason 为首句原因（code-review item
    a81f30195697：空集分支以「冻结场景文件为空（无任何场景）」复用同一
    ①②选项单源，防内联副本漂移）。
    """
    return (
        f"{reason}。处置选项：① 确认场景集已过时 → "
        f"删除 .fenix/verify-progress/{spec_name}/test_scenarios.json "
        "批准重新出题；② 文件可修复 → 修复后保持冻结。" + extra
    )


def _safe_read_entry(pipeline, spec_name: str, where: str) -> dict:
    """容错读取 STATE 条目（本模块 D6 复核读点统一降级，code-review item
    e4fedafff17a）。

    比照 legacy._safe_read_entry（code-review item 580f0d3c2d31）/
    judge_gate._safe_read_entry（fe8239b65464）同款防御口径：read_one 经
    read_all 直读 STATE.md，磁盘 IO/权限异常会直接穿出——pipeline 入口判据
    （_check_entry_status）与 D6 复核读点裸调会在验证轮主路径被 IO 抖动上抛
    中断，被 engine 外层守卫放大为整轮失败 + legacy 降级。读失败按空条目降级
    继续（status 缺省 ''≠'testing' → 按丢弃/保守处置，方向保守），仅 WARNING
    留排查线索（``where`` 标注读点）。
    """
    try:
        return pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — STATE 读失败按空条目降级，不中断验证轮
        pipeline._context.logger.warning(
            "pm_engine",
            f"验证车道读 STATE 失败（按空条目降级，不中断 D6 状态复核）"
            f"'{spec_name}' ({where}): {type(e).__name__}: {e}",
        )
        return {}


# ── 场景修订 re-entry（evo-fix-env-exemption-gate-conflict-… 2.2）────────
# 定义于 pipeline 门面（消费 pipeline._context 的 enqueue/state_machine/logger，
# 与其余 lifecycle 助手同范式），经下方绑定 dict 挂为 pipeline 方法供
# escalation 升级停车入口调用（pipeline._scenario_revision_reentry）。
def _scenario_revision_reentry(pipeline, spec_name: str) -> bool:
    """修订 re-entry 先于升级：场景修订待重验时先放行一次重验，不升级停车。

    ``revise_scenario_reverify`` 执行器落修订场景、置
    ``SCENARIO_REVISION_PENDING_FIELD`` 旗标并重入验证车道；若修订后首轮仍
    失败、再度到达升级停车入口（级二豁免握手停车），本守卫消费旗标并追加
    一次重验——给修订后的场景集一次收敛机会（修订 re-entry 先于升级）。
    旗标单次消费：追加轮再失败则正常升级停车（修订不无限续命）；verified
    落定与人工复位同样清旗标。

    Returns: True=已接管（调用方 MUST NOT 再停车/落 verdict）；False=无待
    重验修订（调用方按既有路径继续）。
    """
    entry = _safe_read_entry(pipeline, spec_name, "scenario-revision-reentry 待重验旗标读取")
    # 布尔字面量口径复用单源 judge_gate._state_flag_true（code-review
    # item ace41e622f21：本地 ("true", "1", "yes") 第二清单与单源
    # ("true", "1") 集合不一致且 "yes" 为死分支——写侧只落布尔
    # True/False，将来口径修正只改单源不再漏改本处）。
    if not _state_flag_true(entry, SCENARIO_REVISION_PENDING_FIELD):
        return False
    # 写点前状态复核（code-review item edcd9ebc12c7，与同文件全部结果写点
    # 同口径收敛于 _discard_if_not_testing）：入口 read_one 旗标核对到本写点
    # 之间的窗口内 spec 可能被人工复位/并发 attempt 接管——非 testing 时不
    # 覆写人工现场、不派发幽灵 verifier，并声明接管以抑制调用方升级停车
    # （True 而非 False：返回 False 会让调用方继续走 _escalate_inconclusive_
    # parking 的无复核 status=implemented 写点，覆写风险原样转移）；悬置
    # 待重验旗标由 verified 落定与人工复位的既有清旗标路径收敛。
    if _discard_if_not_testing(pipeline, spec_name, None, "scenario-revision-reentry"):
        return True
    if not pipeline._context.state_machine.update_spec(
        spec_name,
        {
            SCENARIO_REVISION_PENDING_FIELD: False,
            "status": "implemented",
            "tester_run": None,
            "error": (
                "场景修订后重验仍未收敛：修订 re-entry 先于升级，"
                "追加一次重验（再失败将升级停车转人工）"
            ),
            "_in_inconclusive_reverify": True,
        },
    ):
        # 落盘失败（条目缺失/零字段生效）：不派发幽灵 verifier，按未接管
        # 返回交还调用方既有路径（升级停车对缺失条目同口径零写入）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"'{spec_name}' 场景修订 re-entry 写点未落盘"
            f"（update_spec 返回 False），不追加重验",
        )
        return False
    pipeline._context.logger.warning(
        "pm_engine",
        f"'{spec_name}' 场景修订 re-entry 先于升级：消费待重验旗标，"
        f"追加一次重验",
    )
    pipeline._context.enqueue(spec_name, "verifier")
    return True


# ── 执行树隔离（evo-scenario-exec-tree-isolation 1.1）─────────────────────
# 快照执行根目录（project_root 相对；.fenix/ gitignore 排除不入库）。
EXEC_SNAPSHOT_DIR_REL = ".fenix/verify-snapshot"
# worktree add/remove 硬超时（对齐 serving worktree 60s 口径）。
EXEC_SNAPSHOT_GIT_TIMEOUT_SECONDS = 60
# 锚位稳态复跑有界参数（3.1：一次为限、失败子集重跑、超时兜底）。
ANCHOR_RERUN_MAX_NODES = 50
ANCHOR_RERUN_TIMEOUT_SECONDS = 600
# 源码锚位类断言特征词（getsource/行号错位形态——触发收窄，防遮蔽真实
# 锚位缺陷；design「稳态复跑遮蔽真实缺陷」风险段的收窄口径）。
ANCHOR_FAILURE_SIGNATURES = (
    "getsource",
    "co_firstlineno",
    "firstlineno",
    "源码锚位",
    "行号错位",
)


def scenario_kind(sc) -> str:
    """场景 kind 读取（dict / TestScenario 双形态容错；缺省 web）。"""
    if isinstance(sc, dict):
        return str(sc.get("kind", "web") or "web")
    return str(getattr(sc, "kind", "web") or "web")


def exec_set_needs_exec_tree_isolation(scenarios) -> bool:
    """执行集是否含 pytest/cli 类场景（1.1 隔离触发条件）。

    只有 cli 类场景在文件系统上读取源码树（inspect.getsource 按
    co_firstlineno 切磁盘文件的锚位断言、cwd 相对读取）；web/api 轮经
    实例与 HTTP 触达，主树源码漂移不影响其判定，不触发快照。
    """
    for sc in scenarios or []:
        if isinstance(sc, dict) or hasattr(sc, "kind"):
            if scenario_kind(sc) == "cli":
                return True
    return False


def create_exec_snapshot_worktree(pipeline, spec_name: str) -> dict:
    """一次性快照执行根创建（1.1）。

    基线 = 主树 HEAD 干净基线（``git worktree add --detach <path> HEAD``）：
    主树未提交 WIP SHALL NOT 进入快照（不 stash、不改写主树现场，与主树
    WIP 归因单源语义对齐）。产物准备沿用 serving worktree 同一
    provision+prepare 路径——build artifacts 不在 git，快照内重跑契约
    prepare（纯 cli 轮既有「prepare 在主树执行」的分叉落点在此显式约定：
    主树 prepare 照旧供环境门/主树消费，快照执行根的 prepare 产物落快照，
    deps 为 venv 级可共享、provision 幂等复用）。不可行时回退主树
    （kind="main-tree", root=None），reason 留痕。

    Returns:
        {"root": Path|None, "kind": "snapshot"|"main-tree", "reason": str,
         "project_root": str, "add_seconds": float, "provision_seconds": float,
         "prepare_seconds": float}
    """
    ctx = {
        "root": None,
        "kind": "main-tree",
        "reason": "",
        "project_root": "",
        "add_seconds": 0.0,
        "provision_seconds": 0.0,
        "prepare_seconds": 0.0,
    }
    context = getattr(pipeline, "_context", None)
    logger = getattr(context, "logger", None)
    config_reader = getattr(context, "config_reader", None)
    project_root = getattr(context, "project_root", None)

    def _fallback(reason: str) -> dict:
        # 回退主树统一告警留痕（tasks 1.1「回退主树并留告警留痕」）：reason
        # 落 ctx 供调用方/阶段2 START 标记消费，同时落 WARNING 告警——配置门
        # 关闭（运维显式决策）不走此处，避免每轮常规告警噪音。
        ctx["reason"] = reason
        logger and logger.warning(
            "pm_engine",
            f"快照不可行回退主树 '{spec_name}': {reason}",
        )
        return ctx

    if project_root is None:
        return _fallback("pipeline context 无 project_root，快照不可行")
    ctx["project_root"] = str(project_root)
    try:
        _raw = config_reader("verify.exec_tree_snapshot", True) if config_reader else True
    except Exception:  # noqa: BLE001 — 配置读侧故障按缺省启用（fail-open 与 serving 同向）
        _raw = True
    # 配置面脏值防御（code-review item ac4a5bdafea3，比照 judge_gate.
    # _budget_conserve_state 的 bool/非数值排除与 _state_flag_true 字面量归一
    # 口径）：bool 直接采用；str 按字面量归一（"true"/"1" 为启用，其余含
    # "false"/"0"/"no" 视为关闭——裸 bool() 会把非空字符串替身恒判启用，
    # 用户显式关闭快照隔离的配置被静默忽略）；其余类型回退缺省启用。
    if isinstance(_raw, bool):
        enabled = _raw
    elif isinstance(_raw, str):
        enabled = _raw.strip().lower() in ("true", "1")
    else:
        enabled = True
    if not enabled:
        ctx["reason"] = "verify.exec_tree_snapshot=false（配置关闭快照隔离）"
        return ctx
    # spec 名过路径分量校验（与 serving worktree 同一守卫，防 worktree add
    # 被引到快照目录之外）
    from core.pm_engine.verification.serving import _spec_name_path_error

    unsafe = _spec_name_path_error(spec_name)
    if unsafe:
        return _fallback(f"spec 名不合法: {unsafe}")
    snap_root = Path(project_root) / EXEC_SNAPSHOT_DIR_REL
    try:
        snap_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return _fallback(f"快照目录创建失败: {e}")
    # 后缀用纳秒时间戳（与 serving worktree 同款：秒级后缀在「上轮清理失败
    # 目录残留 + 本轮同秒重建」时撞名，worktree add 因路径已存在直接失败）
    wt = snap_root / f"{spec_name}-{time.time_ns()}"
    # ── 快照基线切修复分支（evo-fix-fastlane-reverify-repair-visibility 1.4）──
    # 本轮受理上下文在册（fastlane 受理重验）且修复分支 tip 可解析时，快照
    # 基线改从修复分支 tip 切（替代 HEAD），消除 cli 子集对分支内修复的同类
    # 盲区（基线 HEAD 不含分支提交 ⇒ 锚位断言读不到修复后源码）。tip 解析
    # 失败（分支被外部清理等）按 HEAD 基线零感知回落——空转对账（1.3）在
    # 失败面兜底，快照层不为分支不可达制造新失败模式。
    _baseline = "HEAD"
    _repair_ref = None
    _rcache_snap = getattr(pipeline, "__dict__", {}).get("_fastlane_repair_context", {})
    _rc_snap = (
        _rcache_snap.get(spec_name)
        if isinstance(_rcache_snap, dict) else None
    )
    if isinstance(_rc_snap, dict):
        _branch = str(_rc_snap.get("branch") or "").strip()
        if _branch:
            try:
                _tip_res = subprocess.run(
                    ["git", "-C", str(project_root), "rev-parse", "--verify", _branch],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=EXEC_SNAPSHOT_GIT_TIMEOUT_SECONDS,
                )
                if _tip_res.returncode == 0 and _tip_res.stdout.strip():
                    _repair_ref = _tip_res.stdout.strip()
                    _baseline = _repair_ref
                else:
                    logger and logger.warning(
                        "pm_engine",
                        f"受理重验快照基线解析修复分支失败（按 HEAD 回落）"
                        f"'{spec_name}': {_branch} — "
                        f"{(_tip_res.stderr or _tip_res.stdout).strip()[-120:]}",
                    )
            except (OSError, subprocess.SubprocessError) as _e:
                logger and logger.warning(
                    "pm_engine",
                    f"受理重验快照基线解析修复分支异常（按 HEAD 回落）"
                    f"'{spec_name}': {_branch}: {type(_e).__name__}: {_e}",
                )
    t0 = time.monotonic()
    try:
        r = subprocess.run(
            ["git", "-C", str(project_root), "worktree", "add", "--detach", str(wt), _baseline],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=EXEC_SNAPSHOT_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return _fallback(f"快照 worktree 创建失败: {type(e).__name__}: {e}")
    ctx["add_seconds"] = round(time.monotonic() - t0, 2)
    if r.returncode != 0:
        return _fallback(
            f"快照 worktree 创建失败: {(r.stderr or r.stdout).strip()[-200:]}"
        )
    ctx["root"] = wt
    ctx["kind"] = "snapshot"
    if _repair_ref:
        ctx["repair_baseline"] = _repair_ref
    # ── 产物准备（分叉落点显式约定）：deps 为 venv 级可共享（provision 幂等
    # 复用主树供给），prepare 步骤在快照内重跑——build artifacts 不在 git，
    # 主树 prepare 产物不随快照迁移。D9：经包命名空间延迟解析，patch(
    # "core.pm_engine.verification.run_prepare_steps") 语义保持。
    import core.pm_engine.verification as _facade

    # 契约读取异常与 prepare 失败同口径回退主树（code-review item
    # 3f250c9c9431）：load_verify_contract 对文件缺失/解析失败本就返回 None
    # （合法无契约，走下方 prepare_steps 空集），到达 except 的只剩读取侧真
    # 异常——契约 prepare 是否必需已不可知，而裸快照无 deps 与 build
    # artifacts，cli 类场景必系统性伪失败（伪失败会沿失败链误打回实现轮），
    # 不以未 prepare 的快照开跑。
    try:
        contract = _facade.load_verify_contract(str(project_root), logger)
    except Exception as e:  # noqa: BLE001 — 读取真异常不可按无契约开跑裸快照
        release_exec_snapshot_worktree(ctx, logger)
        ctx["root"] = None
        ctx["kind"] = "main-tree"
        return _fallback(f"快照内验证契约读取失败: {type(e).__name__}: {e}")
    prepare_steps = getattr(contract, "prepare", None) if contract is not None else None
    if prepare_steps:
        try:
            from core.verify_contract import (
                provision_worktree_node_modules,
                resolve_deps_mode,
            )

            mode = (
                resolve_deps_mode(contract, config_reader("verify.deps_mode", ""))
                if config_reader
                else resolve_deps_mode(contract, "")
            )
            # provision 供给独立计段（code-review item 5cbce539e451）：依赖
            # 供给可长达数分钟，混进 prepare_seconds 会让执行根日志无法区分
            # 「供给慢」与「prepare 慢」——两段分开随 START 标记一并透出。
            _t_prov = time.monotonic()
            provision_worktree_node_modules(
                wt,
                project_root,
                sorted({(s.cwd or ".") for s in prepare_steps}),
                mode=mode,
                logger=logger,
            )
            ctx["provision_seconds"] = round(time.monotonic() - _t_prov, 2)
            t1 = time.monotonic()
            err = _facade.run_prepare_steps(contract, wt)
            ctx["prepare_seconds"] = round(time.monotonic() - t1, 2)
            if err:
                release_exec_snapshot_worktree(ctx, logger)
                ctx["root"] = None
                ctx["kind"] = "main-tree"
                return _fallback(f"快照内契约 prepare 失败: {err}")
        except Exception as e:  # noqa: BLE001 — 供给/prepare 异常同回退口径（不炸穿阶段2）
            release_exec_snapshot_worktree(ctx, logger)
            ctx["root"] = None
            ctx["kind"] = "main-tree"
            return _fallback(f"快照内依赖供给/prepare 异常: {type(e).__name__}: {e}")
    return ctx


def release_exec_snapshot_worktree(ctx, logger=None) -> None:
    """一次性快照执行根清理（1.1：执行后清理；失败留 WARNING 非阻塞）。

    ``git worktree remove --force`` 优先（同步清 .git/worktrees 元数据）；
    失败退 rmtree + prune 兜底（悬挂元数据防累积）。主树轮 ctx（root=None）
    幂等空操作。
    """
    if not isinstance(ctx, dict) or ctx.get("root") is None:
        return
    wt = Path(ctx["root"])
    git_dir = ctx.get("project_root") or str(wt.parent.parent.parent)
    try:
        r = subprocess.run(
            ["git", "-C", git_dir, "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=EXEC_SNAPSHOT_GIT_TIMEOUT_SECONDS,
        )
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-200:])
        logger and logger.info("pm_engine", f"快照执行根已清理 '{wt}'")
        return
    except Exception as e:  # noqa: BLE001 — 清理失败非阻塞，兜底回收后留痕
        shutil.rmtree(wt, ignore_errors=True)
        try:
            subprocess.run(
                ["git", "-C", git_dir, "worktree", "prune"],
                capture_output=True,
                timeout=EXEC_SNAPSHOT_GIT_TIMEOUT_SECONDS,
            )
        except Exception:  # noqa: BLE001
            pass
        logger and logger.warning(
            "pm_engine",
            f"快照执行根清理回退（rmtree+prune）'{wt}': {e}",
        )


# ── 源码锚位失败稳态复跑（evo-scenario-exec-tree-isolation 3.1）───────────
_FAILED_NODE_RE = re.compile(r"(?:FAILED|ERROR)\s+(\S+::\S+)")


def _scenario_result_is_cli(sc: dict) -> bool:
    """场景结果是否 cli 类（步骤 action=="run" 是 cli Runner 的唯一签名）。"""
    steps = sc.get("step_results")
    if isinstance(steps, list):
        for st in steps:
            if isinstance(st, dict) and st.get("action") == "run":
                return True
    return False


def _scenario_failure_text(sc: dict) -> str:
    """场景结果全量序列化文本（失败证据检索面：步骤 stdout/stderr + 断言
    消息全覆盖，避免逐键枚举漂移）。"""
    try:
        return json.dumps(sc, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return ""


def extract_failed_node_ids(text: str) -> list:
    """从 pytest 输出提取失败用例 node id（FAILED/ERROR 摘要行，去尾部原因）。

    有界：最多 ANCHOR_RERUN_MAX_NODES 个（保序去重），防失控输出放大复跑
    成本——超限即截断（剩余用例留在原失败里走既有链路，不遮蔽）。
    """
    ids = []
    for m in _FAILED_NODE_RE.finditer(text or ""):
        nid = m.group(1).split(" - ", 1)[0].strip()
        # 形态守卫（code-review item a81d5561caf0，对齐 _fix_diff_files 的
        # commit 形态校验防注入先例）：token 来自场景失败文本，受控失败输出
        # 可携带「--deselect=<真实失败用例>」「--junitxml=path::x」等选项形态
        # 单 token；以 "-" 开头的 token 会被 pytest 当作命令行选项解析（剔除
        # 真实失败用例洗白复跑结果 / 向任意路径写文件），fail-closed 丢弃、
        # 不纳入复跑清单——真实失败保留在原失败证据里走既有链路，不遮蔽。
        # 合法 node id 恒含 "::"（_FAILED_NODE_RE 已约束）且不以 "-" 开头。
        if nid.startswith("-"):
            continue
        if nid and nid not in ids:
            ids.append(nid)
        if len(ids) >= ANCHOR_RERUN_MAX_NODES:
            break
    return ids


def _looks_like_anchor_failure(text: str) -> bool:
    return any(sig in (text or "") for sig in ANCHOR_FAILURE_SIGNATURES)


def rerun_failed_nodes_in_main_tree(
    project_root, node_ids, timeout: int = ANCHOR_RERUN_TIMEOUT_SECONDS
) -> dict:
    """失败用例子集稳态复跑（主树当前态；有界超时；3.1）。

    稳态 = 主树当前态（并发合回已收尾或被互斥推迟后的窗口）；人工版先例
    即 arbiter 档案「主树复跑 2 passed」。返回
    {"ok": bool, "rc": int, "tail": 输出尾部, "seconds": 耗时, "cmd": str}。
    """
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        *node_ids,
    ]
    t0 = time.monotonic()
    try:
        r = subprocess.run(
            cmd,
            cwd=str(project_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return {
            "ok": False,
            "rc": -1,
            "tail": f"{type(e).__name__}: {e}",
            "seconds": round(time.monotonic() - t0, 1),
            "cmd": " ".join(cmd),
        }
    tail = ((r.stdout or "") + "\n" + (r.stderr or ""))[-2000:]
    return {
        "ok": r.returncode == 0,
        "rc": r.returncode,
        "tail": tail,
        "seconds": round(time.monotonic() - t0, 1),
        "cmd": " ".join(cmd),
    }


def rerun_anchor_transient_failures(context, spec_name: str, report, node_runner=None) -> dict:
    """阶段2 聚合点：源码锚位类失败稳态复跑甄别（3.1，一次为限）。

    触发收窄：cli 类场景 + fail + 失败证据呈源码锚位类特征（getsource/
    行号错位）+ 可提取 pytest 失败用例 node id——四条全中才复跑，防遮蔽
    真实锚位缺陷。复跑在主树当前态对失败子集执行**一次**：通过 → 按瞬态
    留痕（场景改判 pass、summary 不计 fail → judge 不因此重跑；summary
    退化形态除外——保持真实失败不改判，见 WARNING 留痕）；仍败/
    超时/异常 → 保持真实失败进既有链路。report 已含 anchor_transient_reruns
    （重复聚合防御）时直接返回。

    node_runner 可注入替身（测试）；缺省 rerun_failed_nodes_in_main_tree。
    """
    if not isinstance(report, dict) or report.get("anchor_transient_reruns") is not None:
        return report
    scenarios = report.get("scenarios")
    if not isinstance(scenarios, list):
        return report
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else None
    logger = getattr(context, "logger", None)
    reruns = []
    for sc in scenarios:
        if not isinstance(sc, dict) or sc.get("status") != "fail":
            continue
        if not _scenario_result_is_cli(sc):
            continue
        text = _scenario_failure_text(sc)
        if not _looks_like_anchor_failure(text):
            continue
        node_ids = extract_failed_node_ids(text)
        if not node_ids:
            reruns.append({
                "scenario_id": sc.get("scenario_id"),
                "outcome": "skipped",
                "reason": "呈锚位特征但未提取到失败用例 node id，保持真实失败",
            })
            continue
        runner = node_runner or rerun_failed_nodes_in_main_tree
        result = runner(context.project_root, node_ids)
        entry = {
            "scenario_id": sc.get("scenario_id"),
            "node_ids": node_ids,
            "rc": result.get("rc"),
            "rerun_seconds": result.get("seconds"),
        }
        if result.get("ok"):
            # code-review item 63247c3d2b40：场景改判、assertion 留痕与 summary
            # 成对调整三者收口到同一前置条件——summary 两键可 int 归一且
            # failed>0 时三者一并执行；退化形态保持场景原 fail 状态不改判，
            # 仅 WARNING 留痕。原先「改判先行、summary 调整单独退化跳过」的
            # 形态经 _run_stage2_gates 按 transient 留痕落盘后，会产出
            # scenarios 全 pass 而 summary.failed 仍为旧值的自相矛盾盘上报告。
            # code-review item c2625296e997：failed 递减与 passed 递增收口为
            # 同一前置条件——summary 处于单键缺失/脏值的退化形态（见
            # _run_stage2_gates 的 _summary_int 注释）时只动一侧会产出与
            # scenarios 清单不对账的摘要，门禁 fail_count 与全绿快道判定
            # 消费失真。两键均可按 _summary_int 口径 int 归一（failed 归一后
            # 须为正整数）才改判；不可归一整体跳过并 WARNING 留痕，避免
            # 半更新。
            failed_val = passed_val = None
            if isinstance(summary, dict):
                try:
                    failed_val = int(summary.get("failed", 0) or 0)
                    passed_val = int(summary.get("passed", 0) or 0)
                except (TypeError, ValueError, OverflowError):
                    failed_val = passed_val = None
            if failed_val is not None and failed_val > 0:
                sc["status"] = "pass"
                # code-review item 9d425fea4db6：键已存在且值为 None 时 setdefault
                # 返回 None，.append 抛 AttributeError 沿 _run_stage2_gates 主流程
                # 穿透触发整轮回滚——按列表形态归一再追加。
                assertion_results = sc.get("assertion_results")
                if not isinstance(assertion_results, list):
                    assertion_results = []
                    sc["assertion_results"] = assertion_results
                assertion_results.append({
                    "type": "anchor_steady_rerun",
                    "pass": True,
                    "layer": 4,
                    "message": "源码锚位类断言失败稳态复跑通过 — 按瞬态留痕"
                               "（不计 fail、不驱动 judge 重跑）",
                })
                summary["failed"] = failed_val - 1
                summary["passed"] = passed_val + 1
                entry["outcome"] = "transient"
            else:
                logger and logger.warning(
                    "pm_engine",
                    f"[阶段2] 锚位瞬态改判 '{sc.get('scenario_id')}' 的 summary"
                    f" failed/passed 键缺失或脏值，保持场景原 fail 状态不改判"
                    f"（保留原摘要，避免与 scenarios 清单不对账）",
                )
                entry["outcome"] = "skipped"
                entry["reason"] = (
                    "复跑通过但 summary 退化形态，保持真实失败不改判"
                )
        else:
            entry["outcome"] = "still-failed"
            entry["tail"] = str(result.get("tail", ""))[-400:]
        reruns.append(entry)
    if reruns:
        report["anchor_transient_reruns"] = reruns
        transient = sum(1 for e in reruns if e.get("outcome") == "transient")
        logger and logger.info(
            "pm_engine",
            f"[阶段2] 锚位稳态复跑甄别 '{spec_name}': {len(reruns)} 命中，"
            f"{transient} 瞬态转 pass，"
            f"{sum(1 for e in reruns if e.get('outcome') == 'still-failed')} 仍败保真实失败",
        )
    return report


class VerificationPipeline:
    """验证流水线组件（门面 PMEngine 的组合组件）。"""

    def __init__(self, pm, context: "PipelineContext | None" = None):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）
        # refactor-verification-module D1：显式依赖注入。context 可选——
        # 缺省时由 pm 推导（保持既有 VerificationPipeline(pm) 位置调用可用，
        # 任务 1.8 构造签名兼容基线）。注入后经 context 访问外部依赖，
        # MUST NOT 再直接回引 self._pm.<private>。
        self._context = context if context is not None else PipelineContext.from_pm(pm)

    # ── 门面转发注册表（refactor-facade-delegation D2 / facade-inventory.md）──
    # 实例式转发（85 个）：{门面方法名: 模块级函数}，函数以 pipe（self）为首参。
    # 注册表以源码内联 dict 声明（静态可读），`__getattr__` 命中时返回
    # functools.partial(func, self)（不注入多余 self）。
    _FORWARDER_REGISTRY: dict[str, object] = {
        "_read_verify_report": _read_verify_report,
        "_ensure_verification_report": _ensure_verification_report,
        "_check_verification_gate": _check_verification_gate,
        "_verifier_result_is_stale": _verifier_result_is_stale,
        "_read_verifier_result": _read_verifier_result,
        "_read_planner_result": _read_planner_result,
        "_read_verdict": _read_verdict,
        "_branch_commit_count": _branch_commit_count,
        "_implementation_branch_has_commits": _implementation_branch_has_commits,
        "_implementer_zero_change": _implementer_zero_change,
        "_deliverable_gate_missing": _deliverable_gate_missing,
        "_tasks_md_relint_from_branch": _tasks_md_relint_from_branch,
        "_tasks_md_relint_from_worktree": _tasks_md_relint_from_worktree,
        "_disputed_deliverables": _disputed_deliverables,
        "_verifier_error_is_infra": _verifier_error_is_infra,
        "enrich_failure_class": enrich_failure_class,
        "_record_infra_failure": _record_infra_failure,
        "_detect_uniform_verify_failure": _detect_uniform_verify_failure,
        "_fail_history_path": _fail_history_path,
        "_read_fail_history": _read_fail_history,
        "_append_fail_history": _append_fail_history,
        "_clear_fail_history": _clear_fail_history,
        "_scenario_classification_distribution": _scenario_classification_distribution,
        "_failed_scenario_ids": _failed_scenario_ids,
        "_apply_scenario_freeze": _apply_scenario_freeze,
        "_apply_interaction_contract": _apply_interaction_contract,
        "_render_scenario_change_section_to_report": _render_scenario_change_section_to_report,
        "_write_verify_contract_missing": _write_verify_contract_missing,
        "_run_scenario_static_check": _run_scenario_static_check,
        "_run_contract_static_check": _run_contract_static_check,
        # evo-verify-contract-serve-sync-precheck 1.2：出题产物写盘/验收前置
        # 校验（info 一次性信号，不阻断不 replan）
        "_preflight_contract_serve_sync": preflight_contract_serve_sync,
        "_ensure_serving_worktree": _ensure_serving_worktree,
        "_serve_static_in_main": _serve_static_in_main,
        "_serve_static_in_worktree": _serve_static_in_worktree,
        "_serve_command_in_worktree": _serve_command_in_worktree,
        "_serve_command_in_main": _serve_command_in_main,
        # evo-fix-fastlane-reverify-repair-visibility 1.1：fastlane 受理重验
        # 在修复 worktree 内构建被测实例并注册 serving 条目（fastlane_repair
        # 印记），执行根经既有 serving-worktree 决策路收编修复分支。
        "_serve_repair_branch_instance": _serve_repair_branch_instance,
        "_finalize_static": _finalize_static,
        "_remove_serving_worktree": _remove_serving_worktree,
        "_register_serving_instance": _register_serving_instance,
        "_unregister_serving_instance": _unregister_serving_instance,
        "_evict_spec_serving": _evict_spec_serving,
        "_current_instance_base_url": _current_instance_base_url,
        "_ensure_app_reachable": _ensure_app_reachable,
        "_open_boot_log": _open_boot_log,
        "_read_boot_log_tail": _read_boot_log_tail,
        "_rewrite_scenario_port": _rewrite_scenario_port,
        "_serving_port_for_spec": _serving_port_for_spec,
        "_current_verify_round": _current_verify_round,
        "_handle_env_blocked_inconclusive": _handle_env_blocked_inconclusive,
        "_write_inconclusive_loop_signal": _write_inconclusive_loop_signal,
        # fix-env-exemption-exit-reachability D3：inconclusive 重验旗标单一
        # 清除助手（judge 非全 env 结论三处路由点共用）
        "_clear_inconclusive_reverify_flag": _clear_inconclusive_reverify_flag,
        "_env_whitewash_gate": _env_whitewash_gate,
        "_escalate_env_blocked": _escalate_env_blocked,
        # fix-verdict-env-exemption-handshake：裁决豁免握手（级二判据/同源
        # inconclusive 处置/尾段拦截）与 serving dist 新鲜度探针
        "_verdict_env_exemption_level2": _verdict_env_exemption_level2,
        "_handle_verdict_env_exemption_inconclusive": (
            _handle_verdict_env_exemption_inconclusive
        ),
        "_handle_env_exemption_handshake": _handle_env_exemption_handshake,
        # evo-fix-env-exemption-gate-conflict-… 2.2：场景修订 re-entry 先于
        # 升级（升级停车入口消费待重验旗标）
        "_scenario_revision_reentry": _scenario_revision_reentry,
        "_probe_dist_freshness": _probe_dist_freshness,
        "_dist_probe_block_report": _dist_probe_block_report,
        "_update_warning_streaks": _update_warning_streaks,
        "_warning_stale_triage_alert": _warning_stale_triage_alert,
        "_scenario_defect_reroute_gate": _scenario_defect_reroute_gate,
        "_escalate_scenario_defect_reroute": _escalate_scenario_defect_reroute,
        "_handle_judge_env_declared": _handle_judge_env_declared,
        "_judge_bugs_declare_env": _judge_bugs_declare_env,
        "_speculative_bug_found_gate": _speculative_bug_found_gate,
        "_run_legacy_verification": _run_legacy_verification,
        "_verify_verdict_evidence": _verify_verdict_evidence,
        "_verdict_violations_evidence": _verdict_violations_evidence,
        "_write_verdict_violations": _write_verdict_violations,
        "_clear_verdict_violations": _clear_verdict_violations,
        "_verdict_violations_path": _verdict_violations_path,
        "_resynthesis_directive_path": _resynthesis_directive_path,
        "_read_resynthesis_directive": _read_resynthesis_directive,
        "_clear_resynthesis_directive": _clear_resynthesis_directive,
        "_resynthesis_directive_scenarios": _resynthesis_directive_scenarios,
        "_write_resynthesis_directive": _write_resynthesis_directive,
        "_escalate_dedup_resynthesis": _escalate_dedup_resynthesis,
        "_handle_attr_dedup_rejection": _handle_attr_dedup_rejection,
        "_handle_scenario_requeue": _handle_scenario_requeue,
        "_clear_requeue_manifest": _clear_requeue_manifest,
        "_record_verdict_adoption": _record_verdict_adoption,
        "_persist_verdict_cache": _persist_verdict_cache,
        "_verified_verdict_persisted": _verified_verdict_persisted,
        "_verified_gate_refuses": _verified_gate_refuses,
        "_judge_charge_verdict_retry": _judge_charge_verdict_retry,
        "_judge_dispatch_gate": _judge_dispatch_gate,
        "_judge_hard_cap_freeze": _judge_hard_cap_freeze,
        "_judge_rerun_count": _judge_rerun_count,
        "_all_green_fast_path": _all_green_fast_path,
        "_last_planner_cost_usd": _last_planner_cost_usd,
        "_last_planner_run_cost": _last_planner_run_cost,
        "_write_degrade_context": _write_degrade_context,
        "_clear_degrade_context": _clear_degrade_context,
        # add-pipeline-throughput-governance 4.x：bug-found 小缺陷 fastlane
        "_evaluate_fastlane": evaluate_fastlane,
        "_dispatch_minor_defect_fastlane": dispatch_minor_defect_fastlane,
        "_fastlane_decision_path": fastlane_decision_path,
    }

    # 静态式转发（5 个，首参非 pipe）：MUST NOT 进入 _FORWARDER_REGISTRY——
    # partial(func, self) 对无 self 首参函数会多注一个 self 直接 TypeError；
    # 以类级别名（staticmethod 别名）保留 `Cls.<名>` 与 `self.<名>` 两条解析路径
    # （design D7）。

    def __getattr__(self, name: str):
        """懒惰兜底：既有测试以 `VerificationPipeline.__new__` 部分构造（只设
        `_pm`，绕过 `__init__`），首次访问 `_context` 时由 `_pm` 推导并缓存，
        保持「测试零修改」约束（design D10：context 由 pm 内部推导亦成立）。

        增量扩展（refactor-facade-delegation D2）：`_context` 分支优先；
        未命中时查询门面转发注册表，返回 partial(func, self)；未知名
        MUST `raise AttributeError`（hasattr/getattr(..., default) 语义正确）。"""
        if name == "_context":
            ctx = PipelineContext.from_pm(self._pm)
            self._context = ctx
            return ctx
        func = type(self)._FORWARDER_REGISTRY.get(name)
        if func is not None:
            return functools.partial(func, self)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __dir__(self):
        """IDE 补全增强（refactor-facade-delegation Open Question / tasks 5.1）：
        返回既有属性 + 注册表键，缓解 `__getattr__` 委托下 dir() 不显示转发名。"""
        return sorted(set(super().__dir__()) | set(type(self)._FORWARDER_REGISTRY))

    # ── report_gate 薄委托（refactor-verification-module D2b 规则 2：runner.py
    # 内部调用点 MUST 保持 self.<方法名> 形式，实现委托至模块级函数）──

    # ── branch_guard 薄委托（见 report_gate 注释 D2b 规则 2）──

    # D7 类级别名：取代 @staticmethod def 转发壳（无签名无 docstring，双份签名消除）
    _extract_replan_error_items = staticmethod(_bg_extract_replan_error_items)

    _replan_errors_unconsumed = staticmethod(_bg_replan_errors_unconsumed)

    # ── infra_classify 薄委托（见 report_gate 注释 D2b 规则 2）──

    _normalize_fail_signature = staticmethod(_normalize_fail_signature)

    # ── serving 薄委托（见 report_gate 注释 D2b 规则 2）──

    _port_responds = staticmethod(_port_responds)

    # ── escalation 薄委托 ──

    # ── legacy 薄委托 ──

    # ── verdict_evidence 薄委托 ──

    # ── judge_gate 薄委托（见 report_gate 注释 D2b 规则 2）──

    def _check_entry_status(self, spec_name: str) -> bool:
        """入口状态判据（fix-daemon-lifecycle-races D6）：非 testing 返回 False。

        返回 True 表示 spec 处于 testing，可继续本流水线；False 表示结果应丢弃
        （DEBUG 注明当前状态，不执行任何迁移/回退/派发）。覆盖 stale-result 防护
        拨回 implemented、并发双路径中先到者已推进、以及一切状态漂移变体。

        读侧经 _safe_read_entry 降级（code-review item e4fedafff17a，对齐
        legacy 车道 _discard_if_not_testing 的 580f0d3c2d31 同款）：STATE 读
        失败按空条目降级，status 缺省 ''≠testing → 保守丢弃本轮（WARNING
        留痕），不让 IO 抖动沿入口炸穿整轮。
        """
        _entry_status = _safe_read_entry(self, spec_name, "入口状态判据").get("status", "")
        if _entry_status != "testing":
            self._context.logger.debug(
                "pm_engine",
                f"Verify result discarded for '{spec_name}': spec is "
                f"'{_entry_status}', not testing at pipeline entry — dropped",
            )
            return False
        return True

    # 并发验证轮互斥（code-review item 886f158ffa7c）：importlib.reload 非
    # 线程安全，同一实例可并发跑不同 spec 的验证轮（派发在锁外），两个并发
    # 轮同时 reload 时互相改写 sys.modules，另一轮在 _execute_stage2 函数
    # 体内执行的 `from core.verify_engine import VerifyEngine` 可能解析到
    # 半初始化模块。
    # 模块重载是进程全局副作用，锁定义为类属性以覆盖同进程全部 pipeline
    # 实例：reload 段全程持锁（锁内仅 reload/import_module 与日志留痕，
    # 无重入路径）。
    # 保护范围如实声明（code-review item 9a936cc6529d）：本锁仅串行化
    # reload 与 reload——并发轮自己的 reload 在锁内等待既有 reload 完成后
    # 才执行，但 _execute_stage2 函数体内的 import 在锁外执行、不取本锁，
    # 与并发轮 reload 之间残留窄竞窗（概率低；异常沿调用链上穿触发整轮
    # 回滚 + legacy 降级）。
    _VERIFY_ENGINE_RELOAD_LOCK = threading.Lock()

    def _reload_verify_engine_modules(self) -> None:
        """重新加载验证引擎模块，确保使用最新代码（D4：局部 import 留在函数体内）。

        Fenix Harness 作为常驻进程运行，Python 会缓存已导入的模块，实现者更新代码后
        缓存不会自动失效，必须显式重新加载。注意：子模块必须先于父包重新加载
        （依赖顺序）。

        第二循环（fix-fix-fix-fix 遗留；表述修正见 code-review item
        bf4ff4bcf5f6）：对各模块再做一次 importlib.import_module——对
        sys.modules 中已存在的模块它只返回既有条目、绝不重读磁盘，因此
        **不具备**「reload 失败后从磁盘恢复」的能力；实际作用仅为失败可见性
        探测（import 失败记 WARNING）且幂等无副作用。reload 失败时 sys.modules
        留存旧代码属已知局限（上循环 WARNING 留痕「将沿用旧代码」）。测试靠
        patch("core.verify_engine.VerifyEngine") 生效正因 import 在函数体内于
        调用时执行——提取时 MUST 保留 import 于本方法体内（D4）。

        并发互斥（code-review item 886f158ffa7c）：本方法 reload 段全程持
        类级 ``_VERIFY_ENGINE_RELOAD_LOCK``，串行化进程内全部验证轮的模块
        热重载（importlib.reload 非线程安全）。保护范围仅 reload 与
        reload：_execute_stage2 函数体内 import 在锁外执行，与并发轮
        reload 之间残留窄竞窗（code-review item 9a936cc6529d，见锁定义处
        注释）。
        """
        import importlib
        import sys

        with self._VERIFY_ENGINE_RELOAD_LOCK:
            _verify_modules = [
                "core.verify_engine.visual_diff",
                "core.verify_engine.browser",
                # admin 修 2026-09-06：web_runner 持有 `from .browser import
                # BrowserManager` 的旧类引用（reload 不会更新其他模块已导入的
                # 名称），不 reload 它则 browser.py 的更新经 WebRunner 实例化
                # 路径完全不生效（add-spec-hooks admin 处置实测：browser 首帧
                # 等待修复被旧 BrowserManager 类屏蔽）。须先于 engine reload。
                "core.verify_engine.web_runner",
                # admin 修 2026-09-07：三个 runner 一并 reload——此前 cli/api
                # runner 不在列表内，其代码修复同样不生效；配合 runner.py 的
                # 同模块重注册放行（否则装饰器对已注册 kind raise、reload 整体
                # 失败且被下方静默吞掉，sys.modules 留存旧类）。
                "core.verify_engine.cli_runner",
                "core.verify_engine.api_runner",
                "core.verify_engine.assertions",
                "core.verify_engine.scenarios",
                "core.verify_engine.scenario_static_check",
                "core.verify_engine.engine",
                "core.verify_engine",
            ]
            for mod_name in _verify_modules:
                if mod_name in sys.modules:
                    try:
                        importlib.reload(sys.modules[mod_name])
                    except Exception as e:
                        # reload 失败绝不可静默：sys.modules 将留存旧代码，admin
                        # 的引擎修复看似已生效实则被旧类屏蔽（本类根因曾静默潜伏
                        # 至 fix-mobile-touch-disclosure 轮才暴露）。降级告警留痕。
                        self._context.logger.warning(
                            "pm_engine",
                            f"verify_engine 模块热重载失败 '{mod_name}'（将沿用旧代码）: "
                            f"{type(e).__name__}: {e}",
                        )

            # 第二循环：失败可见性探测（code-review item bf4ff4bcf5f6 修正表述）。
            # import_module 对 sys.modules 已存在的模块只返回既有条目、不重读磁盘，
            # 此处**不能**恢复 reload 失败留存的旧代码（reload 失败已在上循环
            # WARNING 留痕）；作用仅为幂等探测 import 可用性，并对失败记 WARNING
            # 而非静默 pass。
            for mod_name in _verify_modules:
                try:
                    # 条件放宽（code-review item eb64219d5fa8）：旧守卫 `not in sys.modules`
                    # 使本循环永远无法恢复「importlib.reload 失败」的模块（失败的 reload
                    # 会把旧条目留在 sys.modules 中），与方法 docstring 声称的「reload 后
                    # 重导入」矛盾。改为对**所有**目标模块尝试 import_module（已存在则
                    # 直接返回既有模块，幂等无副作用），并对失败记 WARNING 而非静默 pass
                    # （静默会让调用方继续跑陈旧/半加载的引擎代码——正是本方法要防的形态）。
                    importlib.import_module(mod_name)
                except Exception as e:
                    self._context.logger.warning(
                        "pm_engine",
                        f"模块重导入失败 {mod_name}（继续，可能残留陈旧代码）: "
                        f"{type(e).__name__}: {e}",
                    )

    def _handle_verdict_evidence_rejection(self, spec_name: str, verdict_ret: dict) -> None:
        """裁决证据分类校验失败处置（add-verdict-evidence-taxonomy D1-D5）。

        judge 已在 report.json 增强每个非 PASS 场景的 classification/evidence。
        此处确定性校验：不合规 → 走既有 judge 重试一次（同 run_planner 调用）；
        二次仍不合规 → cause=violations，blocked-env + 告警（与 verify-report-gate
        阻断语义一致，宁可不推进也不带病采纳）。重试派发被 frozen/取消拦截 =
        人工已接管 → 静默让位（零写入零告警）；派发失败/异常/产物丢失 → 温和
        处置不发 verdict_evidence_invalid。合规后按分类-状态映射强制重写 status（D3）。
        """
        cause = verdict_ret.get("cause", "violations")
        violations = verdict_ret.get("violations") or []
        dispatch_error = verdict_ret.get("dispatch_error") or ""
        if cause == "requeue_error":
            # ── 回炉闭环自身异常折算（code-review item 6d5db0d31b）──
            # _rejection_closure 处置自身异常（如 directive 计数字段损坏时
            # int() 抛 ValueError）折算为此独立 cause。异常发生在闭环内部，
            # _escalate_dedup_resynthesis 未到达——spec 既未 blocked 也无
            # admin 升级记录，仍停留 testing。此处按真实状态记日志对账
            # （不宣称「已 blocked」），零写入零告警，等下轮重验或 stuck
            # 探测兜底。
            self._context.logger.warning(
                "pm_engine",
                f"批量归因查重回炉闭环自身异常 '{spec_name}' — 未升级（spec 仍"
                f" testing，无 blocked/admin 升级记录），保持原状等待下轮重验: "
                f"{dispatch_error}",
            )
            return
        if cause == "batch_attribution_dedup":
            # ── 批量归因查重拒绝采纳（fix-verdict-dedup-resynthesis D1/D2）──
            # 查重拒绝已由 _verify_verdict_evidence 内部完成「落盘违规 →
            # 派发重合成 judge → 回灌校验」闭环；本分支仅剩的语义是「重合成
            # 预算耗尽已升级 blocked」——_handle_attr_dedup_rejection 已置
            # blocked + admin 告警，此处仅 WARNING 对账，不重复写 error。
            # report.json 实际已在盘上（judge 自己写的），拒绝的是状态机
            # 采纳而非落盘——不再「保持 testing 静默等待」（170 分钟自锁
            # 与全量重跑罚金的根因已消除）。
            # 元素形态非受控保证（code-review item 93d4fac73764）：与下方
            # 失败历史处同口径加 isinstance 守卫，非 dict 时降级为空串对账，
            # 不以 AttributeError 中断本分支。
            detail = (
                violations[0].get("reason")
                if isinstance(violations, list)
                and violations
                and isinstance(violations[0], dict)
                else ""
            )
            # 对账文案按 blocked 落盘事实改写（code-review item
            # b66b884fa71f）：升级出口返回 dict 附 blocked_persisted 键——
            # blocked 落盘容错分支（update_spec 返回 False/抛异常）下 spec
            # 仍 testing，不得宣称「已 blocked」；缺键旧形态兜 True 保持
            # 既有文案。WARNING 级别与告警面不变（admin 升级告警已在升级
            # 出口照发，本分支仅日志对账）。
            blocked_persisted = bool(verdict_ret.get("blocked_persisted", True))
            if blocked_persisted:
                self._context.logger.warning(
                    "pm_engine",
                    f"批量归因查重拒绝采纳 '{spec_name}'（重合成预算耗尽）— "
                    f"已 blocked 等待人工裁决: {detail}",
                )
            else:
                self._context.logger.warning(
                    "pm_engine",
                    f"批量归因查重拒绝采纳 '{spec_name}'（重合成预算耗尽）— "
                    f"blocked 未落盘（SPEC 条目缺失/写盘失败），未 blocked、"
                    f"spec 仍 testing，升级告警已照发等待人工介入: {detail}",
                )
            return
        if cause in ("dispatch_frozen", "dispatch_cancelled"):
            # ── 让位语义（design D2 / fix-verdict-retry-misattribution）──
            # frozen 门/取消旗标 = 人工已接管：不发任何人工升级告警；留痕已在
            # 上游方法内以 INFO 完成，此处补充采纳侧结论供日志对账。
            # hold 标记持久化（code-review item 21d58d557f9b）：与首派 judge
            # 车道 _yield_on_agent_failure 及 _read_verdict_failclosed 的
            # fail-closed 重派路径（同文件 1560-1586）对齐同一写字段集合——
            # frozen → mark_frozen_hold（不落 _frozen_hold 则解冻后
            # unfreeze_spec 的续做判定不触发，b7f86878b739）；cancelled →
            # error + _cancelled_hold（fix-cancel-holdstate-recovery D1：不落
            # 标记则恢复链路 event_bus 派发早退/admin_monitor 取消保持/
            # unfreeze 续做判定不按人工接管语义处置，可能对刚被取消/冻结的
            # spec 直接自动重派）。此前本车道仅 INFO 留痕零写入，与同一函数
            # 调用链内首派车道让位持久化语义分叉——重派 judge（常态 15-50
            # 分钟）期间的人工冻结/取消不带 hold 标记。
            # cancel hold 写盘成败（code-review item 7e433a6e00e7）：frozen
            # 分支无 cancel 写点缺省成立，cancelled 分支按实际返回值回填。
            _cancel_hold_persisted = True
            _frozen_hold_persisted = True
            if cause == "dispatch_frozen":
                # frozen 分支与 _yield_on_agent_failure 同口径：mark_frozen_hold
                # 不改 status、不清锚点（保持原状），无 _discard_if_not_testing
                # 前置（冻结语义对任何当前状态成立）。
                # 返回值核对（code-review item 178cc76313ef，对齐同函数
                # cancelled 分支 7e433a6e00e7 惯例）：False = SPEC 条目缺失，
                # 或条目在窗口内已被并发解冻（frozen 已清，防御性放弃写入）
                # ——标记未落盘时解冻后 unfreeze_spec 续做判定
                # （_resolve_preserved_branch）不触发，恢复链路按无标记
                # 语义处置。
                _frozen_hold_persisted = self._context.state_machine.mark_frozen_hold(
                    spec_name,
                    "judge 重派因 spec 冻结让位（进度保全，解冻后续做）",
                )
                if not _frozen_hold_persisted:
                    self._context.logger.warning(
                        "pm_engine",
                        f"'{spec_name}' frozen hold 标记写盘放弃："
                        f" mark_frozen_hold 返回 False（SPEC 条目缺失/窗口内"
                        f" 已并发解冻防御性放弃）— _frozen_hold 未落盘，解冻后"
                        f" unfreeze_spec 续做判定（_resolve_preserved_branch）"
                        f" 不触发，恢复链路将按无标记语义处置",
                    )
            else:
                # 人工取消 hold-state（item 21d58d557f9b，证据校验重派车道
                # 对齐首派 _yield_on_agent_failure 写字段集合）：写盘前状态
                # 复核同款——窗口内 spec 已漂移出 testing（admin 冻结/改态）
                # 时静默让位不落盘（判据已 DEBUG 留痕），不在漂移态留
                # _cancelled_hold 幽灵标记。
                if _discard_if_not_testing(self, spec_name, None, "dispatch_cancelled"):
                    return
                cancelled_err = "run 被人工取消（judge 重派车道让位）"
                # 返回值核对（code-review item 7e433a6e00e7，对齐同文件
                # 0e6e822b6a92/4c676401654b 写点惯例）：False = 条目缺失/
                # 原子写失败——标记未落盘时恢复链路按无标记语义处置。
                _cancel_hold_persisted = self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "error": cancelled_err,
                        # 取消保持持久标记（fix-cancel-holdstate-recovery D1）。
                        "_cancelled_hold": True,
                    },
                )
                if not _cancel_hold_persisted:
                    self._context.logger.warning(
                        "pm_engine",
                        f"'{spec_name}' 取消 hold 标记写盘失败：update_spec 返回"
                        f" False（条目缺失/原子写失败）— error/_cancelled_hold"
                        f" 未落盘，恢复链路（event_bus 派发早退/admin_monitor"
                        f" 取消保持/unfreeze 续做判定）将按无标记语义处置",
                    )
            if cause == "dispatch_cancelled":
                _hold_claim = (
                    "已落 cancel hold 标记"
                    if _cancel_hold_persisted
                    else "cancel hold 标记写盘失败未落盘"
                )
            else:
                _hold_claim = (
                    "已落 frozen hold 标记"
                    if _frozen_hold_persisted
                    else "frozen hold 标记写盘失败未落盘"
                )
            self._context.logger.info(
                "pm_engine",
                f"裁决证据校验重试派发被"
                f"{'取消旗标' if cause == 'dispatch_cancelled' else 'frozen 门'}"
                f"拦截 '{spec_name}' — 让位：{_hold_claim}，"
                f"不写 blocked、不发告警（cause={cause}）",
            )
            return
        if cause == "dispatch_failed":
            # ── 派发故障温和处置（design D1）──
            # 网关拒绝/预算闸门等：写 error 留痕但不动 status、不写 blocked、
            # 不发 verdict_evidence_invalid（「二次违反证据契约」语义不得被
            # 派发故障冒用）；spec 保持 testing 等待下轮重验。
            self._context.logger.warning(
                "pm_engine",
                f"裁决重试 judge 派发失败 '{spec_name}' — 保持 testing，"
                f"留 error 待下轮重验: {dispatch_error}",
            )
            # 写 error 前二次核对（code-review item 0a515935ee9b）：重试派发
            # 距 _dispatch_judge_or_reuse 内 D6 检查可能已隔数分钟，窗口内
            # spec 被人工复位/冻结接管时该写点会覆写较新状态 error——非
            # testing 时 DEBUG 丢弃（与 report_missing 分支同口径）。
            _apply_status = _safe_read_entry(self, spec_name, where="_handle_verdict_evidence_rejection").get("status", "")
            if _apply_status != "testing":
                self._context.logger.debug(
                    "pm_engine",
                    f"裁决重试 judge 派发失败但 spec 已非 testing（当前 "
                    f"'{_apply_status}'）'{spec_name}' — 丢弃，不写 error",
                )
                return
            # error 写点局部容错（code-review item 1f149d3178e1，对齐同函数
            # blocked 分支写点惯例 cb332a6c2a9c/ccd3ffdf1a59）：本写点仅留痕
            # 不改 status、spec 保持 testing，磁盘满/权限等 IO 异常若上抛会沿
            # 采纳处置链穿出、被引擎守卫放大为整轮回滚——包 try 降级 WARNING
            # 如实留痕「error 未落盘」；返回 False（条目缺失/原子写失败）同样
            # 补对账日志。
            try:
                _error_persisted = self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "error": f"裁决重试 judge 派发失败（非证据不合规）：{dispatch_error}",
                    },
                )
            except Exception as e:
                self._context.logger.warning(
                    "pm_engine",
                    f"error 留痕未落盘（写盘异常，非阻塞，spec 保持 testing）"
                    f"'{spec_name}': {type(e).__name__}: {e}",
                )
            else:
                if not _error_persisted:
                    self._context.logger.warning(
                        "pm_engine",
                        f"error 落盘失败：update_spec 返回 False（条目缺失/"
                        f"原子写失败）'{spec_name}' — 状态未变更（保持 testing），"
                        f"error 未落盘",
                    )
            return
        if cause == "dispatch_exception":
            # ── 异常早退（design D1 / D7）──
            # 上游已确保不复读旧 report.json、不打「重试后仍不合规」；此处
            # 同样不按违规处置——留 error 保持 testing，异常多属瞬态。
            self._context.logger.error(
                "pm_engine",
                f"裁决证据校验重试异常早退 '{spec_name}' — 保持 testing，"
                f"留 error 待下轮重验: {dispatch_error}",
            )
            # 写 error 前二次核对（code-review item 0a515935ee9b）：重试派发
            # 距 _dispatch_judge_or_reuse 内 D6 检查可能已隔数分钟，窗口内
            # spec 被人工复位/冻结接管时该写点会覆写较新状态 error——非
            # testing 时 DEBUG 丢弃（与 report_missing 分支同口径）。
            _apply_status = _safe_read_entry(self, spec_name, where="_handle_verdict_evidence_rejection").get("status", "")
            if _apply_status != "testing":
                self._context.logger.debug(
                    "pm_engine",
                    f"裁决重试 judge 异常早退但 spec 已非 testing（当前 "
                    f"'{_apply_status}'）'{spec_name}' — 丢弃，不写 error",
                )
                return
            # error 写点局部容错（code-review item 1f149d3178e1，与上方
            # dispatch_failed 分支同款）：磁盘满/权限等 IO 异常不得沿采纳处置
            # 链上抛回滚整轮——降级 WARNING 如实留痕「error 未落盘」；返回
            # False（条目缺失/原子写失败）同样补对账日志。
            try:
                _error_persisted = self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "error": (
                            f"裁决重试 judge 异常（非证据不合规，未复检旧产物）："
                            f"{dispatch_error}"
                        ),
                    },
                )
            except Exception as e:
                self._context.logger.warning(
                    "pm_engine",
                    f"error 留痕未落盘（写盘异常，非阻塞，spec 保持 testing）"
                    f"'{spec_name}': {type(e).__name__}: {e}",
                )
            else:
                if not _error_persisted:
                    self._context.logger.warning(
                        "pm_engine",
                        f"error 落盘失败：update_spec 返回 False（条目缺失/"
                        f"原子写失败）'{spec_name}' — 状态未变更（保持 testing），"
                        f"error 未落盘",
                    )
            return
        if cause == "report_missing":
            # ── 重试成功但产物不可读（design D1）──
            # fail-closed：无法确定性校验合规即不推进，阻断交人工；信号沿用
            # 裁决结果不可读通道，不发 verdict_evidence_invalid（非违规判定）。
            # 写 blocked 前二次核对（code-review item 5d28c6b0fe51）：judge 重试
            # 为长耗时操作，窗口内 spec 可能已被人工复位/冻结接管——非 testing
            # 时 DEBUG 丢弃，不覆盖较新状态（同入口 _apply_status 判据口径）。
            _apply_status = _safe_read_entry(self, spec_name, where="_handle_verdict_evidence_rejection").get("status", "")
            if _apply_status != "testing":
                self._context.logger.debug(
                    "pm_engine",
                    f"裁决重试产物不可读但 spec 已非 testing（当前 "
                    f"'{_apply_status}'）'{spec_name}' — 丢弃，不阻断",
                )
                return
            self._context.logger.error(
                "pm_engine",
                f"裁决重试 judge 成功但 report.json 不可读 '{spec_name}' — "
                f"阻断为 blocked（fail-closed，不按违规处置）",
            )
            # blocked 落盘核对（code-review item cb332a6c2a9c，比照 legacy.
            # _block_legacy_verdict 的 33abefe13a94/ad803fa72d56 硬化）：False =
            # 条目缺失/原子写失败；"_stripped" in applied = status 写被并发冻结
            # 剥离（error 已随更新落盘）。两种形态 blocked 均未生效，跳过下方
            # 「已 blocked 等待人工裁决」critical 告警（人工会被引向不存在的
            # blocked 现场），降级 WARNING 如实留痕。
            _applied: dict = {}
            _blocked_persisted = self._context.state_machine.update_spec(
                spec_name,
                {
                    "status": "blocked",
                    "error": (
                        f"验证裁决重试后 report.json 不可读（产物缺失，非证据不合规），"
                        f"已 blocked 等待人工裁决"
                    ),
                },
                applied_out=_applied,
            )
            if not _blocked_persisted:
                self._context.logger.warning(
                    "pm_engine",
                    f"blocked 落盘失败：update_spec 返回 False（条目缺失/"
                    f"原子写失败）'{spec_name}' — 状态未变更，跳过 critical "
                    f"升级告警",
                )
                return
            if "_stripped" in _applied:
                self._context.logger.warning(
                    "pm_engine",
                    f"blocked 未生效：update_spec 返回 True 但 status='blocked' "
                    f"写被并发冻结剥离（error 已随更新落盘）'{spec_name}' "
                    f"— 状态未变更，跳过 critical 升级告警",
                )
                return
            # 告警通道自身失败不得抛穿 blocked 收口（code-review item
            # ccd3ffdf1a59）：上方 update_spec blocked 已落盘为 fail-closed
            # 终态，notifier 异常若上抛会沿 engine except e2 回滚整轮——
            # ERROR 留痕后继续原控制流（return）。
            try:
                self._context.escalation_notifier(
                    spec_name=spec_name,
                    signal_type="verdict_result_unreadable",
                    severity="critical",
                    description=(
                        f"'{spec_name}' 裁决重试后 report.json 不可读，已 blocked "
                        f"等待人工裁决（非证据不合规）"
                    ),
                    evidence=(
                        f"spec={spec_name}; cause=report_missing; report="
                        f".fenix/verify-progress/{spec_name}/report.json"
                    ),
                    recommended_action=(
                        "检查 judge 重试轮是否覆写/破坏了 report.json（产物门禁外的"
                        "缺失路径）；修复产物后重置验证或重跑"
                    ),
                )
            except Exception as e:
                self._context.logger.error(
                    "pm_engine",
                    f"blocked 升级告警发送失败（非阻塞，blocked 已落盘）"
                    f"'{spec_name}': {type(e).__name__}: {e}",
                )
            return
        if cause != "violations":
            # ── 未知 cause 保守处置（design risk：fail-closed）──
            # 前向兼容防护：枚举之外的 cause 值按 violations 同等保守处置
            # （blocked + 告警），并 ERROR 留痕——不静默放行。
            self._context.logger.error(
                "pm_engine",
                f"裁决证据校验未知 cause '{cause}' '{spec_name}' — 按 violations "
                f"保守处置（fail-closed）: {verdict_ret}",
            )
        # ── cause=violations（真·二次违规）：保留既有语义 blocked + 告警 ──
        # 写 blocked 前二次核对（code-review item 5d28c6b0fe51）：judge 重试为
        # 长耗时操作，窗口内 spec 可能已被人工复位/冻结接管——非 testing 时
        # DEBUG 丢弃，不覆盖较新状态（同入口 _apply_status 判据口径）。核对
        # 先于失败历史侧车写入（code-review item de5187db298b）：spec 已被人工
        # 复位/接管时结果整体丢弃，失败历史不得先行落账污染升级分型与轮间
        # diff（与 report_missing 分支同口径）。
        _apply_status = _safe_read_entry(self, spec_name, where="_handle_verdict_evidence_rejection").get("status", "")
        if _apply_status != "testing":
            self._context.logger.debug(
                "pm_engine",
                f"裁决证据二次违规但 spec 已非 testing（当前 "
                f"'{_apply_status}'）'{spec_name}' — 丢弃，不阻断",
            )
            return
        # 本轮回合计入失败历史侧车（cause_type=evidence-invalid），供升级闸门
        # 分型与轮间 diff（fix-verdict-retry-misattribution D6）。
        # 统一口径（code-review item eb8d814fcb3b）：violations 元素形态非受控
        # 保证（可能混入非 dict 元素），下方文案/告警宣称的违规数与失败历史
        # 入账场景数同源——均基于过滤后的 dict 条目，防「宣称数 > 入账数」
        # 人工对账失败侧车时对不上。
        dict_violations = [v for v in violations if isinstance(v, dict)]
        self._append_fail_history(
            spec_name,
            "evidence-invalid",
            [
                v.get("scenario_id") or v.get("id") or "?"
                for v in dict_violations
            ],
        )
        self._context.logger.error(
            "pm_engine",
            f"裁决证据分类二次校验仍失败 '{spec_name}' — 阻断推进为 blocked-env"
            f"（{len(dict_violations)} 项违规）",
        )
        # blocked 落盘核对（code-review item cb332a6c2a9c，比照 legacy.
        # _block_legacy_verdict 的 33abefe13a94/ad803fa72d56 硬化）：False =
        # 条目缺失/原子写失败；"_stripped" in applied = status 写被并发冻结
        # 剥离（error 已随更新落盘）。两种形态 blocked 均未生效，跳过下方
        # 「已 blocked 等待人工裁决」critical 告警，降级 WARNING 如实留痕。
        _applied: dict = {}
        _blocked_persisted = self._context.state_machine.update_spec(
            spec_name,
            {
                "status": "blocked",
                "error": (
                    f"验证裁决证据分类校验连续失败：report.json 非 PASS 场景缺 "
                    f"classification/evidence，重试一次仍不合规"
                    f"（{len(dict_violations)} 项违规），已 blocked 等待人工裁决"
                ),
            },
            applied_out=_applied,
        )
        if not _blocked_persisted:
            self._context.logger.warning(
                "pm_engine",
                f"blocked 落盘失败：update_spec 返回 False（条目缺失/"
                f"原子写失败）'{spec_name}' — 状态未变更，跳过 critical 升级告警",
            )
            return
        if "_stripped" in _applied:
            self._context.logger.warning(
                "pm_engine",
                f"blocked 未生效：update_spec 返回 True 但 status='blocked' "
                f"写被并发冻结剥离（error 已随更新落盘）'{spec_name}' "
                f"— 状态未变更，跳过 critical 升级告警",
            )
            return
        # 告警通道自身失败不得抛穿 blocked 收口（code-review item
        # ccd3ffdf1a59）：update_spec blocked 已落盘，notifier 异常若上抛
        # 会沿 engine except e2 回滚整轮——ERROR 留痕后继续原控制流。
        try:
            self._context.escalation_notifier(
                spec_name=spec_name,
                signal_type="verdict_evidence_invalid",
                severity="critical",
                description=(
                    f"'{spec_name}' 验证裁决证据分类校验连续失败"
                    f"（{len(dict_violations)} 项违规），已 blocked 等待人工裁决"
                ),
                evidence=self._verdict_violations_evidence(spec_name, violations),
                recommended_action=(
                    "检查 planner-judge 是否遵守 prompt 第4步（对全部非 PASS 场景补 "
                    "classification/evidence）；人工重置后重跑验证"
                ),
            )
        except Exception as e:
            self._context.logger.error(
                "pm_engine",
                f"blocked 升级告警发送失败（非阻塞，blocked 已落盘）"
                f"'{spec_name}': {type(e).__name__}: {e}",
            )
        return

    def _read_verdict_guarded(self, spec_name: str, run_result=None):
        """_read_verdict + 共享回退陈旧护栏（code-review item eb76bcf8e306）。

        judge 主车道读取裁决：per-spec primary 缺失、_read_verdict 实际落到
        主树共享回退文件时，补一道 _verifier_result_is_stale 复核（与 legacy
        车道同款判据/签名形态）——同一 spec 此前 legacy 轮写入的共享裁决
        （role=verifier、spec 戳匹配、mtime 早于本轮 run 起点）不再仅凭
        role/spec 戳被直接采信，命中即转「不可读」交由调用方既有的
        重派 judge 一次 → 二次仍不可读 blocked 链，不新增处置分支。
        primary 存在（本轮 judge 正常写出产物）或无共享文件时零改动直通；
        run_result 缺省（兼容旧调用形态）或其 run_id 不可解析时按
        _verifier_result_is_stale 既有退化语义放行（WARNING 留痕）。
        """
        verifier_result = self._read_verdict(spec_name)
        if not verifier_result.ok or run_result is None:
            return verifier_result
        from core.pm_engine.verification.report_gate import (
            verify_progress_result_paths,
        )

        primary, shared = verify_progress_result_paths(self, spec_name)
        # [fenix-ignore:55bffbf0f5d0] judge success 以产物硬门为前置（result_gate mtime 新鲜度门 + 派发前留档改名），primary 残留不可能被采信；稳定性复用系设计内采信，套 stale 复核反误触 run_id 不可解析退化计数
        if primary.exists() or not shared.exists():
            return verifier_result
        # 单次读取贯穿戳校验与 mtime 陈旧判定（code-review item 4f8399493b45）：
        # 复核复用 _read_verdict 首次解析并实际采信的那份内容（随
        # VerdictReadResult.data 携带），不再对共享文件二次 read_text——否则
        # 两次读取之间文件被并发覆写时，陈旧复核判定的是新内容的新鲜度、
        # 采纳的却是旧内容。getattr 兜底兼容缺 data 属性的桩替身（回退既有
        # 重读行为）。
        if self._verifier_result_is_stale(
            run_result,
            shared,
            spec_name,
            data=getattr(verifier_result, "data", None),
        ):
            self._context.logger.warning(
                "pm_engine",
                f"共享回退裁决陈旧/归属不明 '{spec_name}' — 按不可读处置"
                f"（走重派 judge 一次链）: {shared}",
            )
            return VerdictReadResult.failure("stale-shared", f"{shared}")
        return verifier_result

    def _read_verdict_failclosed(self, spec_name: str, judge_run=None):
        """裁决读取与 fail-closed 防护（fix-verdict-read-failclosed D4）。

        judge_run：本轮 judge run 结果（供 _read_verdict_guarded 对共享回退
        命中做 mtime 陈旧复核，code-review item eb76bcf8e306）；缺省时跳过
        该复核（仅 role/spec 戳校验，兼容既有调用形态）。

        本段承载：warning streak 升级、_read_verdict 结构化三态读取、结果应用处
        最终状态核对（D6）、裁决不可读重派一次→二次仍不可读 blocked + critical
        告警（重派 judge 的派发异常同样折算为二次不可读归因，不外溢）。
        任一失败路径返回 None（丢弃）；成功返回 (verifier_result, verifier_status,
        verdict_judge_run)——第三元素为实际产出所读裁决产物的 judge run 对象
        （首轮不可读重派成功路径为 retry_judge，否则为入参首轮 judge_run）；
        调用方以它写 tester_run/trigger_run_id，防审计/关联错位到白跑的首轮
        （code-review item 1f072888eb4d）。
        """
        # ── 阶段3+ warning 连续悬置追踪与升级（design D4 / D5）──
        # 裁决采纳处更新连续计数侧车；达 2 轮的 warning 场景发 triage 升级告警，
        # 并写入下一轮 planner prompt 的优先复核清单（triage_recheck.json）。
        try:
            triage_hits = self._update_warning_streaks(spec_name)
            if triage_hits:
                self._warning_stale_triage_alert(spec_name, triage_hits)
        except Exception as e:
            self._context.logger.warning(
                "pm_engine",
                f"warning_streaks 更新跳过（异常不阻断采纳）'{spec_name}': {e}",
            )

        # 读取判定结果（fix-verdict-read-failclosed：结构化三态；
        # evo-verifier-result-single-source R1：统一走 _read_verdict 入口，
        # 主树共享回退须过 role/spec 戳校验——implementer 残留不采信；
        # eb76bcf8e306：共享回退命中再补 mtime 陈旧复核，与 legacy 车道对齐）
        # 实际产出裁决产物的 judge run（code-review item 1f072888eb4d）：
        # 首轮默认；下方重派成功路径切换为 retry_judge。
        _verdict_judge_run = judge_run
        verifier_result = self._read_verdict_guarded(spec_name, judge_run)
        verifier_status = verifier_result.status if verifier_result.ok else None
        # ── 结果状态判据（fix-daemon-lifecycle-races D6，结果应用处最终核对）──
        # 前道守卫之后的取证校验/重试窗口内 spec 亦可能漂移，此处兜底：非 testing
        # → DEBUG 丢弃，不迁移/不派生/不重派。
        _apply_status = _safe_read_entry(self, spec_name, where="_read_verdict_failclosed").get("status", "")
        if _apply_status != "testing":
            self._context.logger.debug(
                "pm_engine",
                f"Stale/foreign verify result discarded for '{spec_name}' "
                f"(current state '{_apply_status}', result {verifier_status}) — "
                f"spec no longer in testing, result dropped",
            )
            return None
        # ── 裁决不可读 → fail-closed（fix-verdict-read-failclosed D4）──
        # 结果文件缺失/非法 JSON/status 白名单外一律不得晋级 verified（历史事故：
        # add-verify-contract-autodraft 裸换行非法 JSON → None → else 分支 →
        # verified → done → auto-push）。处置：重派 judge 一次 → 复读；二次仍不可读
        # → blocked + critical 告警（含解析错误原文与结果文件完整路径），不推进
        # bug-found、不派生 fix。重试前复用入口状态判据（非 testing 丢弃，与
        # stale-result 防护同构，不新增竞态面）。
        if not verifier_result.ok:
            retry_status = _safe_read_entry(self, spec_name, where="_read_verdict_failclosed").get("status", "")
            if retry_status == "testing":
                self._context.logger.warning(
                    "pm_engine",
                    f"裁决结果不可读 '{spec_name}'（reason={verifier_result.reason}）"
                    f"— 重派 judge 一次后复读: {verifier_result.detail}",
                )
                # 轮内记账（code-review item 68d9074a2c0f，judge_gate.py 调用点
                # 规则）：此路径直接 run_planner 不经 gate，与 _verify_verdict_evidence
                # 重派路径同口径——反复不可读的结果文件若不记账可绕过轮内 2 次
                # 与全局 5 次重裁决阈值。空 violations 必然落入 "real" 分支
                # （记轮内 +1 与生命周期 _judge_real_dispatches）。
                self._judge_charge_verdict_retry(spec_name, [])
                # 派发异常兜底（code-review item 8a3261d1caac）：run_planner 内部
                # 抛错不得外溢到 engine 层 legacy 降级旁路——本方法 docstring 承诺
                # 任一失败路径走 fail-closed 丢弃/blocked。与 verdict_evidence 同款
                # 「dispatch_exception 归因，禁止复读旧产物」：retry_judge 置 None
                # 跳过让位/复读分支，异常归因写入 retry_failure，复用下方既有
                # retry_failure 留痕与 blocked 归因路径。
                try:
                    retry_judge = self._pm.agent_runner.run_planner(spec_name, "judge")
                except Exception as e:
                    retry_judge = None
                    retry_failure = f"dispatch_exception: {type(e).__name__}: {e}"
                    self._context.logger.warning(
                        "pm_engine",
                        f"重派 judge 派发异常 '{spec_name}' — 按二次不可读 "
                        f"fail-closed 处置: {retry_failure}",
                    )
                else:
                    # 派发未抛异常：此处仅占位清空——成功/失败归因统一由下方
                    # retry_judge.success 分支处置（非让位类失败在「通用失败
                    # 留痕」处承接 retry_judge.error，见 code-review item
                    # 6afab3e3a4d4）。
                    retry_failure = ""
                # ── 结果侧让位（code-review item 93fa1398fed0）──
                # 重派 judge 被冻结终止/人工取消/provider 熔断时按让位语义处置
                # （判定/写字段单源：_yield_on_agent_failure），与
                # _dispatch_judge_or_reuse（frozen/cancelled/circuit-open）
                # 及 _handle_verdict_evidence_rejection（dispatch_frozen/
                # dispatch_cancelled）同口径：不携旧「不可读」结论落入下方
                # blocked 写入、不发 critical 告警。冻结 hold 保持原
                # status=testing，下方 != "testing" 守卫拦不住该覆写，须在此
                # 显式让位（人工已接管不写 blocked 不发告警）。
                if retry_judge is not None and not retry_judge.success:
                    yield_reason, _yield_err = self._yield_on_agent_failure(
                        spec_name, retry_judge)
                    if yield_reason == "frozen_terminated":
                        self._context.logger.info(
                            "pm_engine",
                            f"重派 judge run 因 spec 冻结被终止 '{spec_name}' — "
                            f"让位：写 hold 保全现场，不写 blocked、不发告警: "
                            f"{retry_judge.error or ''}",
                        )
                        return None
                    if yield_reason == "cancelled":
                        self._context.logger.info(
                            "pm_engine",
                            f"重派 judge run 被人工取消 '{spec_name}' — 让位："
                            f"写取消保持标记（保持 testing），不写 blocked、"
                            f"不发告警: {retry_judge.error or ''}",
                        )
                        return None
                    if yield_reason == "provider_circuit":
                        self._context.logger.warning(
                            "pm_engine",
                            f"Provider circuit open — 重派 judge 被抑制 "
                            f"'{spec_name}'，保持 testing 等待下轮重验: "
                            f"{retry_judge.error}",
                        )
                        return None
                    # ── 通用失败留痕（code-review item 6afab3e3a4d4）──
                    # 非让位类重派失败（网关 5xx/超时等通用 run 失败）：MUST NOT
                    # 把根因整体丢弃成「重派 judge 一次后仍不可读」的旧产物解析
                    # 错误——真实失败原因入 blocked error/evidence，供人工排障归因。
                    retry_failure = retry_judge.error or ""
                    self._context.logger.warning(
                        "pm_engine",
                        f"重派 judge 失败（非让位类）'{spec_name}' — 按二次不可读 "
                        f"fail-closed 处置，真实根因入 blocked 留痕: {retry_failure}",
                    )
                if retry_judge is not None and retry_judge.success:
                    # 裁决产物来自重派轮（code-review item 1f072888eb4d）：
                    # 采纳尾段 tester_run/trigger_run_id 须记重派轮 run id。
                    _verdict_judge_run = retry_judge
                    verifier_result = self._read_verdict_guarded(spec_name, retry_judge)
                    verifier_status = verifier_result.status if verifier_result.ok else None
                    # 重派成功且裁决可读同样须核对（code-review item
                    # db9a50bcf07a）：重派 judge 常态 15-50 分钟，窗口内 spec
                    # 可能已被人工复位（stale-result 防护拨回）或冻结接管后又
                    # 重入 testing——stale 裁决直落 return 会交由下游
                    # _apply_bug_found/_apply_verified 的 transition 覆写新一轮
                    # 状态。与下方二次不可读分支 _apply_status 判据同口径：
                    # 非 testing 时 DEBUG 丢弃本次结果，不交下游。
                    _apply_status = _safe_read_entry(self, spec_name, where="_read_verdict_failclosed").get("status", "")
                    if _apply_status != "testing":
                        self._context.logger.debug(
                            "pm_engine",
                            f"裁决重派后可读但 spec 已非 testing（当前 "
                            f"'{_apply_status}'）'{spec_name}' — 丢弃，不阻断",
                        )
                        return None
                    # ── 重派轮产物证据分类校验（code-review item cbef6c3847ca）──
                    # 主路径（_run_three_stage_verification 阶段3+）在进入本函数前
                    # 已对 judge 产物强制 _verify_verdict_evidence（不合规重派一次、
                    # 二次仍不合规 blocked）；本 D4 重派轮新写盘的 report.json 若只
                    # 复读不校验，不合规 classification/evidence 会绕过该防线直接
                    # 进入 _apply_bug_found/_apply_verified 采纳尾段（下游改道门/
                    # speculative 门按缺失 classification 保守放行）——「宁可不推进
                    # 也不带病采纳」语义在该路径失效。此处与主路径同构补一道校验：
                    # 不合格走既有 _handle_verdict_evidence_rejection 处置链（其内部
                    # 已完成让位/温和/blocked 各 cause 分型，所有出口均为零采纳，
                    # 与本函数失败路径 return None 丢弃语义同向），处置后按丢弃收口。
                    verdict_ret = self._verify_verdict_evidence(spec_name, retry_judge=True)
                    if not verdict_ret["ok"]:
                        self._handle_verdict_evidence_rejection(spec_name, verdict_ret)
                        return None
                    # 内部重派轮归因覆盖（code-review item f1ebc603886e，对齐
                    # 主路径 d1ca2a793956 口径）：_verify_verdict_evidence 在
                    # 重派轮产物仍不合规时内部再派 judge 并以重派轮产物完成
                    # 采纳，实际采纳 run 经 dispatch_run_id 随返回 dict 带出
                    # ——不回写会让下游 _apply_bug_found/_apply_verified 以
                    # 白跑的首个重派 run 记账（tester_run/trigger_run_id 错位；
                    # 下游仅消费 run_id，轻量载体足够）。
                    _rerun_run_id = verdict_ret.get("dispatch_run_id")
                    if _rerun_run_id:
                        _verdict_judge_run = SimpleNamespace(run_id=_rerun_run_id)
                    # 校验合规会按分类-状态映射强制重写 report.json 的 status
                    # （verdict_evidence D3 采纳收口），复读一次使 verifier_status
                    # 与盘上产物一致（与主路径「先校验后读取」顺序对齐）；复读
                    # 失败（校验与复读间产物被破坏的窄窗口）落入下方二次不可读
                    # fail-closed 分支 blocked，不推进采纳。
                    verifier_result = self._read_verdict_guarded(spec_name, retry_judge)
                    verifier_status = verifier_result.status if verifier_result.ok else None
            else:
                # 非 testing 丢弃（code-review item 3219564e2f22）：本节 docstring
                # 明言「重试前复用入口状态判据（非 testing 丢弃，与 stale-result
                # 防护同构）」，但旧实现仅「非 testing 就不重派」，随后仍无条件走
                # fail-closed blocked 写入——spec 已离开 testing（admin 复位为
                # implemented / 解冻）时该 blocked 会覆盖更新的状态。与上方
                # _apply_status 判据同口径：非 testing 直接丢弃本次结果、不写状态。
                self._context.logger.debug(
                    "pm_engine",
                    f"裁决不可读但 spec 已非 testing（当前 '{retry_status}'）"
                    f"'{spec_name}' — 丢弃本次结果，不阻断",
                )
                return None
            if not verifier_result.ok:
                # 写 blocked 前二次核对（code-review item 5d28c6b0fe51）：重派
                # judge 常态 15-50 分钟，窗口内 spec 可能已被人工复位/冻结接管
                # （frozen 门被此重派路径有意绕过；结果侧 frozen 终止/取消/
                # 熔断已在重派返回处显式让位）——非 testing 时 DEBUG 丢弃，
                # 不覆盖较新状态（同上方 _apply_status 判据口径）。
                _apply_status = _safe_read_entry(self, spec_name, where="_read_verdict_failclosed").get("status", "")
                if _apply_status != "testing":
                    self._context.logger.debug(
                        "pm_engine",
                        f"裁决二次仍不可读但 spec 已非 testing（当前 "
                        f"'{_apply_status}'）'{spec_name}' — 丢弃，不阻断",
                    )
                    return None
                # 重派失败真实根因入 blocked（code-review item 6afab3e3a4d4）：
                # 通用失败（非让位类）时 error/evidence 携带 retry_judge.error，
                # 避免人工排障只见旧产物解析错误而误导归因。
                _retry_failure_note = (
                    f"；重派 judge 失败原因: {retry_failure}" if retry_failure else ""
                )
                self._context.logger.error(
                    "pm_engine",
                    f"裁决结果二次仍不可读 '{spec_name}' — 阻断为 blocked"
                    f"（reason={verifier_result.reason}）: {verifier_result.detail}"
                    f"{_retry_failure_note}",
                )
                # blocked 落盘核对（code-review item cb332a6c2a9c，比照 legacy.
                # _block_legacy_verdict 的 33abefe13a94/ad803fa72d56 硬化）：
                # False = 条目缺失/原子写失败；"_stripped" in applied = status
                # 写被并发冻结剥离（error 已随更新落盘）。两种形态 blocked 均
                # 未生效，跳过下方「已 blocked 等待人工裁决」critical 告警，
                # 降级 WARNING 如实留痕。
                _applied: dict = {}
                _blocked_persisted = self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "status": "blocked",
                        "error": (
                            f"验证裁决结果文件不可读（重派 judge 一次后仍不可读，"
                            f"reason={verifier_result.reason}）：{verifier_result.detail}"
                            f"{_retry_failure_note}"
                        ),
                    },
                    applied_out=_applied,
                )
                if not _blocked_persisted:
                    self._context.logger.warning(
                        "pm_engine",
                        f"blocked 落盘失败：update_spec 返回 False（条目缺失/"
                        f"原子写失败）'{spec_name}' — 状态未变更，跳过 critical "
                        f"升级告警",
                    )
                    return None
                if "_stripped" in _applied:
                    self._context.logger.warning(
                        "pm_engine",
                        f"blocked 未生效：update_spec 返回 True 但 "
                        f"status='blocked' 写被并发冻结剥离（error 已随更新"
                        f"落盘）'{spec_name}' — 状态未变更，跳过 critical "
                        f"升级告警",
                    )
                    return None
                # result_file 取实际读取路径（code-review item ff325de4988d /
                # 359da5d900bd）：_read_verdict 在 primary 缺失时回退主树共享
                # 文件，evidence 若硬编码 primary 路径，在共享回退文件损坏或
                # 重派窗口内 primary 产物刚被写出的场景下即与实际不可读产物
                # 位置错位、误导人工排障——blocked 写点处按 primary.exists()
                # 现场解析一次再生成 evidence（本函数唯一解析点）。
                from core.pm_engine.verification.report_gate import (
                    verify_progress_result_paths,
                )

                _vfp_primary, _vfp_shared = verify_progress_result_paths(self, spec_name)
                _blocked_result_path = _vfp_primary if _vfp_primary.exists() else _vfp_shared
                # 告警通道自身失败不得抛穿 blocked 收口（code-review item
                # ccd3ffdf1a59）：update_spec blocked 已落盘，notifier 异常
                # 若上抛会沿 engine except e2 回滚整轮——ERROR 留痕后继续
                # 原控制流（return None）。
                try:
                    self._context.escalation_notifier(
                        spec_name=spec_name,
                        signal_type="verdict_result_unreadable",
                        severity="critical",
                        description=(
                            f"'{spec_name}' 验证裁决结果文件不可读，已 blocked 等待人工裁决"
                            f"（reason={verifier_result.reason}）"
                        ),
                        evidence=(
                            f"spec={spec_name}; result_file={_blocked_result_path}; "
                            f"parse_error={verifier_result.detail}"
                            + (f"; retry_failure={retry_failure}" if retry_failure else "")
                        ),
                        recommended_action=(
                            "检查 planner-judge 是否以合法 JSON 写入结果文件（字符串内换行/"
                            "引号/控制字符须转义，建议以代码 json.dump 生成而非手工拼接）；"
                            "修复文件后重置验证或重跑"
                        ),
                    )
                except Exception as e:
                    self._context.logger.error(
                        "pm_engine",
                        f"blocked 升级告警发送失败（非阻塞，blocked 已落盘）"
                        f"'{spec_name}': {type(e).__name__}: {e}",
                    )
                return None
        return verifier_result, verifier_status, _verdict_judge_run

    # ── B9: bug-found 应用（编排骨架，等价搬移）────────────────────────
    # D1 B9 段落：5 道守卫 → infra 归因（前置到 transition 之前）→ transition
    # → spawn 抑制守卫。
    # 旧锚点 verifier_status=='bug-found' 分支体，此处提取为独立方法（D4）。
    def _apply_bug_found(self, spec_name: str, judge_result, report,
                         _repair_depth: int) -> None:
        """处理 verifier_status=='bug-found' 分支：归因门禁 → infra 归因（前置）→ transition → spawn 抑制。

        等价搬移自 _run_three_stage_verification 的 bug-found 分支体，保持控制流逐条等价。
        内部多个 return 为提前退出主函数语义；调用者 MUST 在 return 之后显式 return。
        """
        # fix-env-exemption-exit-reachability D3：judge 申报结论非全 env
        # （bug-found 路由）→ 清除 inconclusive 重验旗标，恢复 judge 生命周期
        # 正计（正常路由的 judge 消耗照旧计入 _judge_rerun_count 生命周期账）。
        self._clear_inconclusive_reverify_flag(spec_name)
        # ── 归因分级门禁（add-verdict-credibility-gate / design D2 / Task 2.2）──
        # 打回依据全部为 speculative（推测级）时抑制 bug-found 打回：
        # 转重验一次或写 error「归因证据不足待人工复核」，不得带推测
        # 信号打回 implementer（B2/B7：宁可多一次重验也不可带假信号打回，
        # 本次事故直接教训）。
        if self._speculative_bug_found_gate(spec_name):
            return
        # judge 自述环境问题守卫：judge 自己把根因描述为环境/基础设施问题时，
        # 属「验证没能发生」而非「验证发现了缺陷」，不得流转 bug-found
        # 派生伪 fix 级联（admin 处置 2026-08-28 failover 相对 URL 伪失败实证）。
        if self._judge_bugs_declare_env(spec_name) and self._handle_judge_env_declared(
            spec_name
        ):
            return
        # ── 场景缺陷改道门（add-scenario-defect-triage-gate D1/D2/D3）──
        # judge 申报 bug-found 后、打回 implementer 前，读 report.json 场景
        # classification 分布：非 PASS 场景全部显式 test-defect/flaky 且
        # product-bug=0 → 纯场景缺陷清单，拒绝打回 implementer（不再烧实现轮
        # 修场景文件——add-spec-status-modal-budget 事故的直接教训），定向重派
        # judge 一次走 scenario-repaired 原地修复通道。None/未知值/含任一
        # product-bug 一律不走改道（保守，D1）。重派计入 _SCENARIO_REPAIR_
        # MAX_ROUNDS 预算（与 scenario-repaired 重入共用 _repair_depth）。
        if self._scenario_defect_reroute_gate(spec_name, _repair_depth, judge_result):
            return
        # 验证报告产物闸门（add-verify-report-gate）：裁决 Agent 漏写报告时
        # 由框架合成兜底，合成失败则阻断推进（下游修复引用的路径必然可读）
        report_blocker = self._ensure_verification_report(spec_name)
        if report_blocker:
            # 写点前状态复核（code-review item 5cbe3d1c8e6d，与 plan-ready
            # 分支同口径收敛于 _discard_if_not_testing）：_read_verdict_failclosed
            # 入口核对到本写点之间隔着场景缺陷改道门/报告合成等多次文件读，
            # 窗口内 spec 被人工冻结/复位接管时 DEBUG 丢弃，不覆写较新状态
            # 的 error/tester_run（阻断分支不经 transition，无 TOCTOU 保护）。
            if _discard_if_not_testing(self, spec_name, judge_result, "bug-found"):
                return
            # tester_run 与 _apply_verified 同类阻断分支同口径（code-review item
            # 28e2f027965e）：阻断轮亦留 run 关联，dashboard/排障不错失采纳路径。
            # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
            # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "tester_run": judge_result.run_id,
                    "error": report_blocker,
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"主路径 bug-found 报告闸门阻断写盘失败：update_spec 返回"
                    f" False（条目缺失/原子写失败）'{spec_name}' — error 未落盘，"
                    f"spec 仍停留 testing",
                )
            self._context.logger.error(
                "pm_engine",
                f"验证报告闸门: '{spec_name}' 阻止推进 bug-found — {report_blocker}",
            )
            return
        # ── verified 一次性放行门（judge-rerun-stability R2）──
        # 已 verified 且场景集未变 → 拒绝降级为 bug-found（人工 reset
        # 回 testing 后 legacy/planner 误判防护；与 D6 stale-result 防护
        # 正交共存——D6 处理非 testing 的 stale 丢弃，R2 处理 testing 内的
        # 历史 verified 防降级）。
        if self._verified_gate_refuses(spec_name, "bug-found"):
            return
        # ── 统一失败归因入口（evo-infra-failure-budget-exempt R1/R3）──
        # MUST 在 bug-found transition 之前（code-review item b7f63a96e628，
        # 与 legacy 路径 12bd5b177792 同构）：enrich_failure_class 比上游
        # 早期 infra 判定点（仅 provider circuit open / chain exhausted /
        # 网关切换类错误）多匹配 worktree/merge conflict/tree dirty 标记，
        # judge error 含这些文本时判 infra——若先流转 bug-found 再归因，
        # infra 分支「不流转 bug-found、不派生 fix」即失效（spec 停在
        # bug-found 却不派生 fix）。三态分类后，product/unknown 照常流转
        # bug-found（unknown 按 product 保守处置，照常累计
        # _verify_fail_rounds）；infra 拦截：按 infra 记账（预算退款 +
        # _verify_infra_rounds + _infra_failure_count + 台账），不流转
        # bug-found、不派生 fix，由 full_scan recovery 兜底重排。
        failure_class = self.enrich_failure_class(
            spec_name,
            error_text=getattr(judge_result, "error", "") or "",
        )
        if failure_class == "infra":
            self._context.logger.warning(
                "pm_engine",
                f"归因入口判 infra：'{spec_name}' 按 infra 记账，"
                f"不流转 bug-found、不派生 fix",
            )
            # 退款锚点回退 implementer_run（不传 run_id，87cfffac1d3c 契约）：
            # judge attempt run id 作锚点会使每个 attempt 各自退款一次、按实现
            # run 的幂等去重失效；attempt id 经 ledger_run_id 只进失败台账，
            # 与 legacy/escalation 合规调用点同口径。
            self._record_infra_failure(
                spec_name,
                "infra at attribution entry (judge)",
                ledger_run_id=getattr(judge_result, "run_id", "") or "",
            )
            return
        # fix-observability-gaps 2.2：planner-judge 判定 bug-found（自动来源）
        # transition 返回值校验（与 spec_review.py consume_review_result 同款）：
        # 前置守卫链与 transition 之间存在 TOCTOU 窗口（报告闸门/洗白门禁/
        # ocr gate 多次读文件），窗口内 spec 被人工冻结/复位致非法转移被拒时，
        # 保留原状——不覆写 error/tester_run、不派生子 fix（伪 fix 级联防护）。
        accepted = self._context.state_machine.transition(
            spec_name, "bug-found",
            trigger_run_id=judge_result.run_id, agent_type="planner-judge", channel="auto",
        )
        if not accepted:
            self._context.logger.warning(
                "pm_engine",
                f"bug-found transition 被拒（转移非法，疑似冻结/并发接管）"
                f"'{spec_name}' — 保留原状，不覆写字段、不派生 fix",
            )
            return
        # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
        # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败——
        # 如实留痕，不改处置结论（bug-found 状态已由 transition 生效，
        # tester_run/error/复位字段缺失可由 dashboard/台账对账）。
        if not self._context.state_machine.update_spec(
            spec_name,
            {
                "tester_run": judge_result.run_id,
                "error": "Verification found bugs — see verification report",
                # 明确非环境性失联：复位 inconclusive 计数（环境恢复后从零重算）
                "_inconclusive_attempts": 0,
                # 计数清零处同步清签名比较基准（与 escalation speculative 抑制
                # 写点同款显式空串回写）：_last_inconclusive_signature 与
                # _inconclusive_attempts 同生命周期，不回写会残留上一 episode
                # 的旧签名，实现修复后重新验证再遇 blocked-env 同签名复现时，
                # escalation 提前升级停车按「环境未变化」误判跳过剩余重验。
                "_last_inconclusive_signature": "",
                # add-verify-parallel-backoff / design D2：bug-found 属健康轮
                # 判定（非 inconclusive），降档并行度同轮复位。
                "_verify_parallel_override": None,
            },
        ):
            self._context.logger.warning(
                "pm_engine",
                f"主路径 bug-found 采纳写盘失败：update_spec 返回 False"
                f"（条目缺失/原子写失败）'{spec_name}' — tester_run/error/"
                f"复位字段未落盘（bug-found 状态已由 transition 生效）",
            )
        # 裁决采纳后落盘 verdict 稳定性轮次（judge-rerun-stability R1）
        self._record_verdict_adoption(spec_name, "bug-found", report)
        # 本轮场景集变更小节追加到验证报告（spec 需求 2.3）
        self._render_scenario_change_section_to_report(spec_name)
        self._context.logger.warning(
            "pm_engine",
            f"Verifier found bugs in '{spec_name}', transitioning to bug-found",
        )
        # ── 修复申报指纹门·派单侧（evo-add-repair-claim-fingerprint-gate 1.1）──
        # bug-found 派发分叉两路（fastlane 轻量修复 / fix SPEC 派生·原地打回）
        # 前，把被修场景失败指纹（场景 id + 失败签名 hash，读裁决面既有指纹
        # 口径 scenario_fingerprint，不新造指纹体系）持久化到 STATE
        # （_repair_dispatch_fingerprint）作受理点比对基线，并注入两路派发
        # 上下文（fastlane detail / 验证修复段·fix SPEC proposal）。无基线
        # （报告缺失/无失败场景）置 null 不阻断派发；MUST 每轮覆写——异常时
        # 显式清字段防旧轮 envelope 残留成陈旧基线假拒收。
        try:
            from core.pm_engine.verification.repair_claim_gate import (
                attach_dispatch_fingerprint,
            )

            attach_dispatch_fingerprint(
                self, spec_name,
                dispatch_run_id=getattr(judge_result, "run_id", "") or "",
            )
        except Exception as _fp_err:  # noqa: BLE001 — 附单失败不阻断派发
            self._context.logger.warning(
                "pm_engine",
                f"派单指纹附单异常 '{spec_name}'（不阻断派发）: {_fp_err!r}",
            )
        # ── 守卫二（fix-repair-lane-dedup / design 守卫二）spawn 抑制已移除
        # （code-review item e1d3410c1e73，原「跳过派生子 fix」死分支）：其
        # ready/implementing 判据在现行状态机下结构性不可达——VALID_TRANSITIONS
        # 中 bug-found 的唯一入边是 TESTING（另有 bug-found→bug-found 幂等短路
        # 返回 True），transition(spec_name, "bug-found") 返回 True 时转移前
        # 状态只可能是 testing 或 bug-found，与 ready/implementing（重实现在飞）
        # 在单 spec 语义下互斥，分支永不执行；原「读 transition 前状态使抑制
        # 生效」的快照与注释同与状态机现实不符，一并移除。
        # 到达 bug-found 归因（全部门禁已过、归因已前置到 transition 之前
        # 且非 infra）＝ product 类——unknown 按 product 保守处置，台账
        # failure_class 记 product。
        # ── bug-found 小缺陷 fastlane（add-pipeline-throughput-governance 4.1/4.2）──
        # 三条件全满足（失败场景数=1 + judge 影响面≤3 文件 + 无争议）→ code-fix
        # 轻量修复 + 子集重验，不派生 fix SPEC；任一不满足 / 承接失败 / 判定异常
        # → 既有 bug-found→fix SPEC 整轮路径原样。判定与路径选择全程落盘
        # （fastlane_decision.json + 日志）可追溯；连续 2 次失败强制回落整轮。
        try:
            _fastlane_decision = self._evaluate_fastlane(spec_name)
            if _fastlane_decision.get("eligible"):
                _fastlane_lane = self._dispatch_minor_defect_fastlane(
                    spec_name, _fastlane_decision
                )
                if _fastlane_lane.get("dispatched"):
                    return
        except Exception as _fastlane_err:
            self._context.logger.warning(
                "pm_engine",
                f"fastlane 判定/承接异常 '{spec_name}'（回落整轮 fix SPEC 路径）: "
                f"{_fastlane_err!r}",
            )
        self._context.on_spec_bug_found(
            spec_name,
            failure_class="product",
            run_id=getattr(judge_result, "run_id", "") or "",
        )

    # ── B10: verified 应用（编排骨架，等价搬移）────────────────────────
    # D1 B10 段落：进度核对 / 报告闸 / 洗白门 → transition（7 计数器归零）→ 采纳落盘。
    def _apply_verified(self, spec_name: str, judge_result, report) -> None:
        """处理 verifier_status!='bug-found'（verified）分支：进度核对 → transition → 7 计数器归零。

        等价搬移自 _run_three_stage_verification 的 verified 分支体。
        内部 return 为提前退出主函数语义；调用者 MUST 在 return 之后显式 return。
        """
        # ── 裁决 env 豁免握手（verdict-env-exemption-handshake，judge 采纳尾段）──
        # 进度核对/报告闸门/洗白门禁/transition 之前的拦截点：级二命中（裁决
        # 后失败全部为环境性）时 MUST NOT 落 verified——无 admin 放行处置记录
        # 转 inconclusive 重验（该轮不再到达洗白门禁，同一轮两道裁决后防线
        # 不叠加动作）；查得放行记录保留处置回链后放行。级二不命中零改动
        # 直通（含全绿快道合成报告——无豁免对象，快道不受影响）。
        # 传 None（code-review item 90032212ad27）：级二判定与放行回链均以盘上
        # judge 增强后的 report.json 为准（引擎内存 report 只有 status、无
        # assertion_triage/classification，直传会让每个失败场景落 non_env、
        # 级二恒不命中；且放行分支会把内存 report save_report 覆写盘上裁决
        # 产物）——入参非 None 会跳过 load_report，故 MUST 传 None 走读盘，
        # 与 legacy 车道（_read_verify_report 读盘传入）口径一致。
        if self._handle_env_exemption_handshake(spec_name, None):
            return
        # fix-env-exemption-exit-reachability D3：verified 放行（握手查得新鲜
        # 放行处置记录）= judge 申报结论非全 env 之一 → 清除 inconclusive 重验
        # 旗标恢复正计（级二命中时握手已提前 return，旗标保留到人工处置）。
        self._clear_inconclusive_reverify_flag(spec_name)
        # D6: testing→verified 前置进度核对：done>=total 才晋级
        vblocker = self._check_verification_gate(spec_name)
        if vblocker:
            # 写点前状态复核（code-review item 5cbe3d1c8e6d，与 plan-ready
            # 分支同口径收敛于 _discard_if_not_testing）：入口核对到本写点
            # 之间隔着豁免握手/进度核对等多次文件读，窗口内 spec 被人工
            # 冻结/复位接管时 DEBUG 丢弃，不覆写较新状态的 error/tester_run
            # （阻断分支不经 transition，无 TOCTOU 保护）。
            if _discard_if_not_testing(self, spec_name, judge_result, "verified"):
                return
            # 不完整：按 verifier 失败处理，写 error 摘要，不晋级 verified
            # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
            # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "tester_run": judge_result.run_id,
                    "error": vblocker,
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"主路径 verified 进度核对阻断写盘失败：update_spec 返回"
                    f" False（条目缺失/原子写失败）'{spec_name}' — error 未落盘，"
                    f"spec 仍停留 testing",
                )
            self._context.logger.warning(
                "pm_engine",
                f"验证未完成 '{spec_name}'，阻止晋级 verified: {vblocker}",
            )
            return
        # 验证报告产物闸门（add-verify-report-gate）
        report_blocker = self._ensure_verification_report(spec_name)
        if report_blocker:
            # 写点前状态复核（code-review item 5cbe3d1c8e6d，与上方进度核对
            # 写点及 plan-ready 分支同款 _discard_if_not_testing）。
            if _discard_if_not_testing(self, spec_name, judge_result, "verified"):
                return
            # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
            # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "tester_run": judge_result.run_id,
                    "error": report_blocker,
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"主路径 verified 报告闸门阻断写盘失败：update_spec 返回"
                    f" False（条目缺失/原子写失败）'{spec_name}' — error 未落盘，"
                    f"spec 仍停留 testing",
                )
            self._context.logger.error(
                "pm_engine",
                f"验证报告闸门: '{spec_name}' 阻止晋级 verified — {report_blocker}",
            )
            return
        # verified 洗白门禁（help-center 0/15 verified 事故防线）：
        # 0 通过或 env 失败不得放行，升级 admin 处置
        if not self._env_whitewash_gate(spec_name):
            return
        # add-impl-ocr-parallel-lane（任务 4.2）：testing 出口 ocr join 门禁。
        # defer → 车道未就绪，spec 停留 testing（车道完成回调唤醒重评，tester
        # 不重派）；reject → gate 档打回已在门禁内完成。两支都不再继续推进。
        # 门禁经 context 成员委托 Dispatcher（D10 惯例，不回引门面私有）；
        # 桩 context 未接线时缺省恒放行。
        ocr_decision = self._context.ocr_join_gate(spec_name, "planner-judge")
        if ocr_decision != "pass":
            return
        # fix-observability-gaps 2.2：planner-judge 判定 verified（自动来源）
        # transition 返回值校验（与 spec_review.py consume_review_result 同款）：
        # 前置守卫链与 transition 之间存在 TOCTOU 窗口（进度核对/报告闸门/
        # 洗白门禁/ocr gate 多次读文件），窗口内 spec 被人工冻结/复位致非法
        # 转移被拒时，保留原状——不覆写字段、不推进采纳/auto-push 链。
        accepted = self._context.state_machine.transition(
            spec_name, "verified",
            trigger_run_id=judge_result.run_id, agent_type="planner-judge", channel="auto",
        )
        if not accepted:
            self._context.logger.warning(
                "pm_engine",
                f"verified transition 被拒（转移非法，疑似冻结/并发接管）"
                f"'{spec_name}' — 保留原状，不覆写字段、不推进收尾",
            )
            return
        # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
        # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败——
        # 如实留痕，不改处置结论（verified transition 已生效，收尾链照常
        # 继续；tester_run/error 清零复位字段缺失可由台账对账）。
        if not self._context.state_machine.update_spec(
            spec_name,
            {
                "tester_run": judge_result.run_id,
                "error": None,
                # verified 收口清零/复位字段集单源（code-review item
                # e143213f2b45，fastlane.VERIFIED_RESET_FIELDS）：含
                # inconclusive/fail/infra/redo/env-block/infra-retry 计数、
                # 降档并行度复位、豁免与修订旗标、fastlane 连败计数
                # （efbdab0801f3）；与 legacy 车道 verified 收口同引一张表，
                # 字段演进只改该表，清零键序与单字段语义注释同在表内。
                **VERIFIED_RESET_FIELDS,
            },
        ):
            self._context.logger.warning(
                "pm_engine",
                f"主路径 verified 收口字段写盘失败：update_spec 返回"
                f" False（条目缺失/原子写失败）'{spec_name}' — "
                f"tester_run/error 清零复位字段未落盘（transition 已生效）",
            )
        # 裁决采纳后落盘 verdict 稳定性轮次（judge-rerun-stability R1）
        self._record_verdict_adoption(spec_name, "verified", report)
        # 失败历史侧车随 verified 终态清空（fix-verdict-retry-misattribution D6）
        self._clear_fail_history(spec_name)
        # 本轮场景集变更小节追加到验证报告（spec 需求 2.3）
        self._render_scenario_change_section_to_report(spec_name)
        self._context.on_spec_verified(spec_name)

    # ── 预算近满收敛复验（add-token-budget-escalation-tiers 3.1/3.3）──────
    # 验证计划/路径选择点接入预算触发源：ratio 达 agents.token_conserve_ratio
    # （浮点 (0,1]，缺省关闭）时下一轮验证切收敛复验——只复验「失败场景 ∪
    # depends_on 前置链（递归）∪ 下游场景」子集（union_subset_ids 复用 fastlane
    # 子集计算基建，不要求 fastlane 原闸门），子集结果经 merge_subset_report
    # 并入前次全量报告（judge 看到的不是缩水报告）并注明收敛模式与子集范围。

    def _budget_conserve_decision(self, spec_name: str, has_frozen: bool,
                                  _repair_depth: int = 0) -> dict:
        """预算近满收敛复验判定 + 通道优先级仲裁（3.1/3.3，判定不产生状态变更）。

        通道优先级仲裁（落日志）：场景修订重验 > 预算收敛复验 > 全量重跑
        （排程重验等全量口径轮在近满时让位收敛子集）。空子集守卫：无既存
        失败场景可收（首轮验证/前次全绿后的排程重验）时回落全量口径并落
        日志，MUST NOT 以空子集出具验证结论。

        Returns:
            {"active": 本轮切收敛子集, "subset_ids": [...], "reason": str,
             "ratio": float|None, "threshold": float|None}
        """
        ctx = self._context
        conserve = _budget_conserve_state(self, spec_name)

        def _inactive(reason: str) -> dict:
            return {
                "active": False,
                "subset_ids": [],
                "reason": reason,
                "ratio": conserve.get("ratio"),
                "threshold": conserve.get("threshold"),
            }

        if not conserve["enabled"]:
            return _inactive("agents.token_conserve_ratio 未配置（缺省关闭），收敛复验不生效")
        if not conserve["near_full"]:
            return _inactive(
                f"预算比例 {conserve['ratio']:.2f} 未达阈值 "
                f"{conserve['threshold']:.2f}，收敛复验不生效"
            )
        # ── 通道优先级仲裁（3.3）：场景修订重验 > 预算收敛复验 > 全量重跑 ──
        # 场景修订重验（scenario-repaired 重入轮，_repair_depth>=1）优先：
        # 本轮执行集由修订重验通道全量口径接管，预算收敛让位（仲裁落日志）。
        if _repair_depth > 0:
            ctx.logger.info(
                "pm_engine",
                f"复验通道仲裁 '{spec_name}'：场景修订重验 > 预算收敛复验"
                f"（ratio={conserve['ratio']:.2f} 已达阈值 "
                f"{conserve['threshold']:.2f}）— 本轮按场景修订重验全量口径执行",
            )
            return _inactive("场景修订重验通道优先（仲裁：修订重验 > 预算收敛）")
        if not has_frozen:
            # 首轮验证（无冻结场景集，场景文件尚不存在/本轮出题）：无既存
            # 结论可收子集，回落全量口径（空子集守卫同源）
            ctx.logger.info(
                "pm_engine",
                f"收敛复验空子集守卫 '{spec_name}'：首轮验证（无冻结场景集），"
                "回落全量口径，不以空子集出具验证结论",
            )
            return _inactive("首轮验证无冻结场景集，空子集守卫回落全量")
        failed_ids = [str(s) for s in self._failed_scenario_ids(spec_name) if s]
        if not failed_ids:
            # 前次全绿后的排程重验等：无既存失败场景可收 → 回落全量并落日志
            ctx.logger.info(
                "pm_engine",
                f"收敛复验空子集守卫 '{spec_name}'：近满触发"
                f"（ratio={conserve['ratio']:.2f} >= {conserve['threshold']:.2f}）"
                "但既存结论无失败场景可收，回落全量口径，不以空子集出具验证结论",
            )
            return _inactive("空子集守卫：无既存失败场景可收，回落全量")
        subset_ids = union_subset_ids(ctx, spec_name, failed_ids)
        if not subset_ids:
            ctx.logger.info(
                "pm_engine",
                f"收敛复验空子集守卫 '{spec_name}'：子集计算为空，回落全量口径",
            )
            return _inactive("空子集守卫：子集计算为空，回落全量")
        ctx.logger.info(
            "pm_engine",
            f"复验通道仲裁 '{spec_name}'：预算收敛复验生效"
            f"（ratio={conserve['ratio']:.2f} >= {conserve['threshold']:.2f}，"
            f"agents.token_conserve_ratio）；排程重验等全量口径让位收敛子集"
            f"（{len(subset_ids)}/{len(failed_ids)} 失败场景，子集 {len(subset_ids)} 个），"
            f"仲裁：修订重验 > 预算收敛 > 全量",
        )
        return {
            "active": True,
            "subset_ids": subset_ids,
            "reason": "预算近满收敛复验（失败场景 ∪ 前置链 ∪ 下游）",
            "ratio": conserve["ratio"],
            "threshold": conserve["threshold"],
        }

    def _execute_budget_conserve_round(self, spec_name: str, verify_dir,
                                       decision: dict) -> tuple:
        """收敛复验轮执行（3.1）：子集执行 + merge_subset_report 合并落盘。

        返回与 _execute_stage2 同形五元组 (env_error, report, app_reachable,
        reach_note, aborted)。上一轮全量报告 MUST 在子集执行前读取（fastlane
        _fastlane_reverify_and_converge 同款口径：引擎经 _execute_stage2 会把
        仅含子集场景的报告覆写规范 report.json）。子集执行任何失败（场景文件
        不可读/写盘失败/环境错误/报告残缺）回落全量口径执行并落日志——收敛
        通道是治理优化，不得因子集路径故障出不了验证结论。合并报告注明收敛
        模式与子集范围（token_conserve 段），先落盘再返回（judge 读盘报告与
        内存报告一致）。
        """
        ctx = self._context
        from core.verify_engine.scenarios import load_scenarios

        full_path = verify_dir / "test_scenarios.json"
        subset_ids = [str(s) for s in decision.get("subset_ids") or []]
        try:
            scenarios = load_scenarios(full_path)
        except (ValueError, OSError) as e:
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验回落全量 '{spec_name}'（场景文件不可读: {e!r}）",
            )
            return self._execute_stage2(spec_name, verify_dir, full_path)
        want = set(subset_ids)
        subset = [s for s in scenarios if _scenario_view(s)[0] in want]
        if not subset:
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验回落全量 '{spec_name}'（子集场景不在场景集，id 漂移）",
            )
            return self._execute_stage2(spec_name, verify_dir, full_path)
        # TestScenario 对象走 to_dict() 序列化（load_scenarios 契约），dict 原样
        subset_payload = [s.to_dict() if hasattr(s, "to_dict") else s for s in subset]
        subset_path = verify_dir / "test_scenarios.token-conserve.json"
        from core.pm_engine.verification.scenario_gate import atomic_write_text

        try:
            atomic_write_text(
                subset_path, json.dumps(subset_payload, ensure_ascii=False, indent=2)
            )
        except OSError as e:
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验回落全量 '{spec_name}'（子集场景文件写盘失败: {e!r}）",
            )
            return self._execute_stage2(spec_name, verify_dir, full_path)
        # 上一轮全量报告先读（子集执行会覆写规范 report.json，fastlane 同款）
        from core.verdict_check import load_report, save_report

        prev_report = load_report(ctx.project_root, spec_name)
        env_error, report, app_reachable, reach_note, aborted = self._execute_stage2(
            spec_name, verify_dir, subset_path, skip_prune=True
        )
        if aborted:
            return env_error, report, app_reachable, reach_note, True
        if env_error is not None or not isinstance(report, dict):
            # 回落整轮前回写上一轮全量报告（子集执行可能已覆写规范 report.json，
            # fastlane _restore_prev_report 同款对称口径）
            if prev_report is not None:
                try:
                    save_report(ctx.project_root, spec_name, prev_report)
                except OSError as e:
                    ctx.logger.warning(
                        "pm_engine",
                        f"收敛复验回落回写上一轮报告失败 '{spec_name}': {e!r}",
                    )
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验回落全量 '{spec_name}'"
                f"（子集执行失败: env_error={env_error!r}, "
                f"report={'残缺' if not isinstance(report, dict) else 'ok'}）",
            )
            return self._execute_stage2(spec_name, verify_dir, full_path)
        # 场景覆盖核对（fastlane subset_reverify 同款）：报告实跑 id 集须覆盖
        # 子集集且非空，否则回落全量
        executed = {
            str(sc.get("scenario_id") or sc.get("id") or "")
            for sc in report.get("scenarios") or []
            if isinstance(sc, dict)
        }
        if not executed or not want.issubset(executed):
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验回落全量 '{spec_name}'（子集报告场景覆盖不全）",
            )
            return self._execute_stage2(spec_name, verify_dir, full_path)
        # 合并子集报告并入前次全量报告（子集外场景沿用前次结论），注明收敛
        # 模式与子集范围——judge 与人工裁决需要知道本轮不是全量
        merged = merge_subset_report(prev_report, report)
        merged["token_conserve"] = {
            "mode": "converge-reverify",
            "note": (
                "预算近满收敛复验：实跑子集见 scenarios（失败 ∪ depends_on "
                "前置链 ∪ 下游），其余场景沿用上一轮原判定"
            ),
            "threshold": decision.get("threshold"),
            "ratio": decision.get("ratio"),
            "failed_ids_source": decision.get("reason"),
            "subset_ids": subset_ids,
        }
        try:
            save_report(ctx.project_root, spec_name, merged)
        except Exception as e:  # noqa: BLE001 — 落盘失败 fail-open（沿用子集报告继续门禁链）
            ctx.logger.warning(
                "pm_engine",
                f"收敛复验合并报告写盘失败 '{spec_name}'（沿用子集报告继续）: "
                f"{type(e).__name__}: {e}",
            )
        ctx.logger.info(
            "pm_engine",
            f"[阶段2] 预算收敛复验 '{spec_name}'：实跑 {len(subset_ids)} 场景 + "
            f"沿用上一轮 {merged.get('summary', {}).get('carried_over', 0)} 场景"
            "（合并报告已注明收敛模式与子集范围）",
        )
        return env_error, merged, app_reachable, reach_note, False

    # ── B1: 冻结加载 + 损坏升级（等价搬移）─────────────────────────────
    # D1 B1 段落：加载冻结场景集；若损坏则 escalate env_blocked 并返回 aborted 标记，
    # 调用者 MUST return 终止本流水线。
    def _load_frozen_or_escalate(self, spec_name: str, verify_dir) -> tuple:
        """加载冻结场景文件，损坏时升级 env_blocked 并返回 (None, True)；正常返回 (frozen, False)。

        等价搬移自 _run_three_stage_verification 的冻结加载 + 腐化升级段落。
        frozen 为列表（冻结场景集）或 None（无冻结、走出题）；aborted=True
        表示损坏已升级，调用者 MUST return 终止流水线。

        evo-frozen-scenario-contract-versioning（本 SPEC）：冻结集按条目级
        contract_version 路由契约迁移——读原始 JSON → 版本路由 → 迁移 →
        写回 → 最后才 load_scenarios 验收（**迁移 MUST 先于验收执行**，否则
        旧集先被判 corrupt 直接升级人工）。全场景过时（aborted=
        'all_scenarios_stale'）自动删除冻结文件并回落出题通道；未登记迁移段
        （aborted='no_migration_path'）与其余损坏维持既有 corrupt →
        env_blocked 人工通道（fail-closed）。写回失败轮（code-review item
        4f886aa7c126）另经实例属性 _stage2_scenarios_override 随行携带内存
        迁移集，供 _execute_stage2 本轮一次性消费。
        """
        # D4：import 留在函数体内（core.verify_engine.scenarios 在
        # _reload_verify_engine_modules 的 reload 清单内，函数体内调用时解析
        # 才能拿到最新模块）
        from core.verify_engine.scenarios import (
            CURRENT_CONTRACT_VERSION,
            TestScenario,
            frozen_contract_version,
            load_scenarios,
            migrate_frozen_contract,
            migrate_scenario_schema,
            prepare_scenarios_for_write,
            validate_scenario_dicts,
        )

        # 写回失败标记（code-review item 10c5c089ee92）：契约迁移写回失败时，
        # 步骤 4 改以内存迁移结果走验收——盘上此刻仍是未迁移旧场景集，读盘
        # 会把迁移本要修正的旧端口/URL 原样跑完整轮。
        write_back_failed = False
        # 写回失败轮随行携带的阶段2 内存迁移集（code-review item 4f886aa7c126）：
        # 步骤 4 产出的内存 frozen 若只用于验收，_execute_stage2 仍无条件
        # load_scenarios 读盘，本轮消费的还是未迁移旧集。经实例属性携带
        # （返回二元组契约被测试解包消费，扩元组属签名变更）、stage2 一次性
        # 读取消费，见 _execute_stage2 消费点。以 spec_name 键控 dict 承载
        # （code-review item e1b9182aa7dc：watch/scan 线程锁外派发，同一
        # pipeline 实例可并发跑不同 spec 的验证轮，标量属性会跨轮串扰）。
        self.__dict__.setdefault("_stage2_scenarios_override", {})[spec_name] = None

        # ── 场景冻结复用（scenario-reuse-on-reenter，2026-09-04）──
        # 冻结集一经生成即跨轮一致的量尺：重入验证（打回/修复轮/重试）直接
        # 复用，绝不重新出题——planner 单轮 2h/30M token 级成本只支付一次。
        # 冻集变更的唯一通道：admin 裁决（扩展/豁免）或人工删除冻结文件批准
        # 重新出题，以及本 SPEC 的契约自动迁移（机械补齐，无人工介入）。
        path = verify_dir / "test_scenarios.json"
        if not path.is_file():
            return None, False
        # ── 步骤 1：读冻结文件原始 JSON 数组（未过 load_scenarios 验收）──
        # 文件不可解析（JSON 语法错）不属契约漂移 → 沿用既有 corrupt →
        # env_blocked（维持人工，D2.3）。
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
            self._context.logger.error(
                "pm_engine",
                f"冻结场景文件解析失败 '{spec_name}'（不属契约漂移，维持人工）: "
                f"{type(e).__name__}: {e}",
            )
            self._escalate_env_blocked(
                spec_name,
                [
                    _corrupt_freeze_options(spec_name),
                    f"解析异常：{type(e).__name__}: {str(e)[:300]}",
                ],
                title="场景计划争议",
            )
            # 早退前清侧车（code-review item d88ca1de3992，同 64c771aed8d5
            # 清理口径）：本轮到不了 _execute_stage2 消费点，None 占位条目
            # 在此 pop，防滞留实例字典。
            self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
            return None, True
        if not isinstance(raw, list):
            # 顶层 dict 包裹机械拯救接线（fix-frozen-scenario-dict-salvage 1.1，
            # design D1/D2）：非数组时先调既有单点拯救助手——顶层为「dict 且含
            # scenarios 数组」→ 解包重验 → 以纯数组原子重写落地（D4：留痕由
            # 助手既有 WARNING 承担，本读端不新增日志形态）。拯救成功则按解包
            # 结果继续既有 frozen_contract_version 迁移与装载；不可拯救（None）
            # 落回既有 corrupt → env_blocked 分支（错误文案与处置选项不变，
            # design D3 fail-closed）。
            salvaged = self._salvage_top_level_dict(path)
            if salvaged is not None:
                # 拯救已把文件原子重写为纯数组（内存与磁盘一致）——以重读的
                # 纯数组 dict 条目替换 raw 继续既有契约迁移与装载（拯救返回值
                # 为 TestScenario 对象列表，后续 frozen_contract_version/
                # migrate_frozen_contract 消费的是原始 dict 条目）。
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
                    # 重读异常兜底 fail-closed（design D3）：与下方不可拯救
                    # 同通道收敛，不放大拯救面。
                    self._context.logger.error(
                        "pm_engine",
                        f"冻结场景顶层拯救落地重读失败 '{spec_name}'（维持人工）: "
                        f"{type(e).__name__}: {e}",
                    )
                    self._escalate_env_blocked(
                        spec_name,
                        [
                            _corrupt_freeze_options(spec_name),
                            f"场景文件格式错误: 期望 JSON 数组，实际为 "
                            f"{type(raw).__name__}",
                        ],
                        title="场景计划争议",
                    )
                    # 早退前清侧车（code-review item d88ca1de3992，同
                    # 64c771aed8d5 清理口径）：同上，防占位条目滞留实例字典。
                    self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
                    return None, True
            else:
                # 根节点非数组不属契约漂移 → 维持既有 corrupt → env_blocked
                self._escalate_env_blocked(
                    spec_name,
                    [
                        _corrupt_freeze_options(spec_name),
                        f"场景文件格式错误: 期望 JSON 数组，实际为 {type(raw).__name__}",
                    ],
                    title="场景计划争议",
                )
                # 早退前清侧车（code-review item d88ca1de3992，同
                # 64c771aed8d5 清理口径）：同上，防占位条目滞留实例字典。
                self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
                return None, True

        # ── 步骤 2：集内 contract_version 最小值路由（缺失/非整型=1）──
        # 取 min 保守迁移（任一旧条目都走迁移）；>= 当前版本 → 幂等零操作
        # （不迁移、不写回、不备份，D4）。
        set_version = frozen_contract_version(raw)
        migrated = False
        if set_version < CURRENT_CONTRACT_VERSION:
            migrated = True
            # 步骤 3：迁移前备份原文件（回退口 D4 配套；随下次成功迁移覆盖）。
            # tmp+replace 原子写（共用 scenario_gate 助手，与下方写回同口径）：
            # 裸写中途中断会留截断 .bak，而下方升级文案把「恢复 .bak」列为
            # 人工恢复选项，截断备份按该指引恢复会二次损坏冻结集（code-review
            # item 5e7b6f7304a2）。
            try:
                atomic_write_text(
                    verify_dir / f"test_scenarios.json.contract-v{set_version}.bak",
                    path.read_text(encoding="utf-8"),
                )
            except (OSError, UnicodeDecodeError) as e:
                self._context.logger.warning(
                    "pm_engine",
                    f"冻结契约迁移备份失败 '{spec_name}'（不阻断迁移）: {e}",
                )
            base_url = self._current_instance_base_url(spec_name)
            # 迁移段内部异常兜底（code-review item 07488d9c8b8b）：登记迁移段
            # 对未预见条目形态抛异常时（当前唯一 _migrate_contract_to_v2 已
            # 自防御，风险面向后续迁移段演进），与本函数其余损坏路径同口径
            # 收敛 corrupt → env_blocked 人工通道（fail-closed）——裸调上抛
            # 会沿 _run_three_stage_verification 到 engine 层按整轮失败处置
            # （可触发 legacy 降级再验），违背本函数 docstring 契约。
            try:
                result = migrate_frozen_contract(raw, base_url=base_url)
            except Exception as e:  # noqa: BLE001 — 与下方写回失败兜底同口径
                _entry_brief = ", ".join(
                    str(item.get("id") or item.get("name") or "?")
                    for item in raw[:5]
                    if isinstance(item, dict)
                )
                self._context.logger.error(
                    "pm_engine",
                    f"冻结契约迁移异常 '{spec_name}'（维持人工通道）: "
                    f"{type(e).__name__}: {e}",
                )
                self._escalate_env_blocked(
                    spec_name,
                    [
                        _corrupt_freeze_options(spec_name),
                        f"契约迁移异常: {type(e).__name__}: {str(e)[:300]}"
                        f"（条目摘要：共 {len(raw)} 条，contract_version="
                        f"{set_version}，前几条: {_entry_brief or '无'}）",
                    ],
                    title="场景计划争议",
                )
                # 早退前清侧车（code-review item d88ca1de3992，同
                # 64c771aed8d5 清理口径）：同上，防占位条目滞留实例字典。
                self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
                return None, True
            if result["aborted"] == "all_scenarios_stale":
                # D3：全场景过时（含空集）→ 删除冻结文件、本轮回落到既有
                # 出题分支——不置 blocked/env_blocked、不递归调用
                # _run_three_stage_verification（返回 (None, False) 由主循环
                # 以 frozen=None 走 planner 出题通道）。
                try:
                    path.unlink()
                except OSError as e:
                    self._context.logger.error(
                        "pm_engine",
                        f"契约升级全场景过时 '{spec_name}' 旧冻结文件删除失败"
                        f"（下轮重试删除）: {e}",
                    )
                self._context.logger.info(
                    "pm_engine",
                    f"契约升级全场景过时、已自动重新出题 '{spec_name}'，"
                    f"旧场景数={len(raw)}，旧 contract_version={set_version}",
                )
                return None, False
            if result["aborted"] == "no_migration_path":
                # D5 fail-closed：未登记版本段不猜不跳过 → 维持既有
                # corrupt → env_blocked 人工通道
                self._context.logger.error(
                    "pm_engine",
                    f"冻结契约迁移无路径 '{spec_name}'（contract_version="
                    f"{set_version} → {CURRENT_CONTRACT_VERSION} 未登记迁移段）"
                    "— 维持人工通道",
                )
                self._escalate_env_blocked(
                    spec_name,
                    [
                        _corrupt_freeze_options(spec_name),
                        f"契约迁移无可用路径（contract_version={set_version} → "
                        f"{CURRENT_CONTRACT_VERSION} 未登记迁移段，fail-closed）",
                    ],
                    title="场景计划争议",
                )
                # 早退前清侧车（code-review item d88ca1de3992，同
                # 64c771aed8d5 清理口径）：同上，防占位条目滞留实例字典。
                self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
                return None, True
            if result["pending_replan"]:
                # 部分迁移：被剔除场景不参与本轮，剩余场景继续（D2.3）
                self._context.logger.warning(
                    "pm_engine",
                    f"冻结契约迁移部分成功 '{spec_name}'："
                    f"{len(result['pending_replan'])} 个场景无法定位 URL，"
                    f"待重排（本轮剔除）: {result['pending_replan']}",
                )
            # 写回冻结文件（数组形态 + 条目盖 schema_version/contract_version
            # 戳）；写回失败 ERROR 留痕并照常以内存迁移结果继续（不退回
            # corrupt，下次加载再迁一次即幂等，D4 写回原子性）。
            write_back = None
            try:
                write_back = prepare_scenarios_for_write(result["migrated"])
                # tmp+replace 原子写（共用 scenario_gate 助手）：裸写中途中断
                # 会留截断 JSON，下轮 _load_frozen_or_escalate 按「解析失败 →
                # 人工通道」误处置（code-review item 157daf7507c0）。
                atomic_write_text(
                    path,
                    json.dumps(write_back, ensure_ascii=False, indent=2),
                )
            except Exception as e:  # noqa: BLE001 — D4：写回失败不改变本轮内存结果
                # prepare 已产出内存结果、仅写盘失败 → 以内存结果验收；
                # prepare 自身失败（无内存结果）→ 保持读盘旧集（唯一可行来源）。
                write_back_failed = write_back is not None
                self._context.logger.error(
                    "pm_engine",
                    f"冻结契约迁移写回失败 '{spec_name}'（以内存迁移结果继续，"
                    f"下次加载再迁）: {type(e).__name__}: {e}",
                )
            # 迁移日志与审计（spec R3）：场景总数/成功迁移数/移除过时数/
            # contract_version 变更
            self._context.logger.info(
                "pm_engine",
                f"冻结契约迁移完成 '{spec_name}': 场景总数={len(raw)}，"
                f"成功迁移数={len(result['migrated'])}，移除过时数="
                f"{len(result['pending_replan'])}，contract_version "
                f"{set_version}→{CURRENT_CONTRACT_VERSION}",
            )

        # ── 步骤 4：以最终场景集走既有验收（读盘 = 写回后的文件）──
        # 写回失败（item 10c5c089ee92）改以内存迁移结果收尾：与 load_scenarios
        # 同源管线（schema 迁移 + 读端校验 + 反序列化），校验失败同样走下方
        # ValueError corrupt → env_blocked 通道，不另设旁路。
        try:
            if write_back_failed:
                raw_mem = migrate_scenario_schema(write_back)
                mem_errors = validate_scenario_dicts(raw_mem)
                if mem_errors:
                    raise ValueError(
                        f"场景文件包含 {len(mem_errors)} 个错误:\n"
                        + "\n".join(f"  - {e}" for e in mem_errors)
                    )
                frozen = [TestScenario.from_dict(item) for item in raw_mem]
                # 写回失败轮随行携带内存迁移集（item 4f886aa7c126）：阶段2
                # 本轮消费它而非盘上未迁移旧集（消费点见 _execute_stage2）。
                self.__dict__.setdefault("_stage2_scenarios_override", {})[spec_name] = frozen
            else:
                frozen = load_scenarios(path)
        except ValueError as e:
            # 迁移后仍失败（合成 navigate 可能仍不满足其他规则）→ 既有
            # corrupt → env_blocked；迁移过的集附第③条回退指引（D4 风险：
            # MUST NOT 静默吞掉或再自动重出题，可能掩盖真实场景缺陷）。
            detail = str(e)
            base_opts = _corrupt_freeze_options(spec_name)
            if migrated:
                base_opts += (
                    "③ 如需恢复迁移前集合：删除 "
                    f".fenix/verify-progress/{spec_name}/test_scenarios.json 与 "
                    f"test_scenarios.json.contract-v{set_version}.bak 的对应项后由 planner "
                    "重出题 / 或把 .bak 恢复为原文件。"
                )
            self._escalate_env_blocked(
                spec_name,
                [
                    base_opts,
                    f"验收差异清单：{detail[:600]}" if detail else "验收差异清单：无",
                ],
                title="场景计划争议",
            )
            # 早退前清侧车（code-review item 64c771aed8d5，同 88d58ec1565d
            # 清理口径）：本轮到不了 _execute_stage2 消费点，写回失败轮随行
            # 携带的内存迁移集在此 pop，防滞留实例字典（常驻进程累积）。
            self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
            return None, True
        except Exception as e:
            self._context.logger.error(
                "pm_engine",
                f"冻结场景文件加载异常 '{spec_name}': {type(e).__name__}: {e}",
            )
            self._escalate_env_blocked(
                spec_name,
                [
                    _corrupt_freeze_options(spec_name),
                    f"load_scenarios 非验收路径异常: {type(e).__name__}: {e}",
                ],
                title="场景计划争议",
            )
            # 早退前清侧车（code-review item 64c771aed8d5，同 88d58ec1565d
            # 清理口径）：同上，防内存迁移集滞留实例字典。
            self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
            return None, True
        if not frozen:
            # 空集不出现在迁移后（空文件/全过时已被 all_scenarios_stale
            # 分支删除回落到出题），防御性维持既有 corrupt 语义（reason 换
            # 空集首句，①②选项复用单源——code-review item a81f30195697）
            self._escalate_env_blocked(
                spec_name,
                [
                    _corrupt_freeze_options(
                        spec_name, reason="冻结场景文件为空（无任何场景）"
                    ),
                ],
                title="场景计划争议",
            )
            # 早退前清侧车（code-review item 64c771aed8d5，同 88d58ec1565d
            # 清理口径）：同上，防内存迁移集滞留实例字典。
            self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
            return None, True
        return frozen, False

    # ── B8: scenario-repaired 重入（等价搬移）─────────────────────────
    # D1 B8 段落：修复预算 / 冻结记账 / 空集拒绝 / 递归调用。
    # 返回 True 表示已处理（调用者 MUST return）；返回 False 表示非
    # scenario-repaired 状态，调用者继续后续分支。
    def _handle_scenario_repaired(self, spec_name: str, verifier_status: str,
                                  _repair_depth: int) -> bool:
        """处理 scenario-repaired 通道：预算检查 → 受理门 → 冻结记账 → 空集拒绝 → 尾递归重入。

        等价搬移自 _run_three_stage_verification B8 段落，保持尾递归调用原样。
        返回 True 表示调用者 MUST return（已重入或预算耗尽/受理门拒收/空集
        拒绝提前退出）；返回 False 表示非 scenario-repaired，调用者继续后续
        分支。

        fix-judge-budget-counters-alignment D1：预算耗尽状态（STATE 持久字段
        ``_scenario_repair_exhausted_rounds >= 1``，跨 episode / 跨 daemon 重启）
        下本通道以无修复纯归因模式运行——修复申报一律拒收（场景文件不改写、
        不触发重执行重入，见下方受理门），judge 裁决产物照常落盘。
        """
        if verifier_status != "scenario-repaired":
            return False
        # fix-env-exemption-exit-reachability D3：scenario-repaired 重入决策点
        # = judge 申报结论非全 env 之一 → 清除 inconclusive 重验旗标恢复正计。
        self._clear_inconclusive_reverify_flag(spec_name)
        if _repair_depth >= _SCENARIO_REPAIR_MAX_ROUNDS:
            # ── fix-recovery-path-blockers D3/D4/D5：预算耗尽两态处置 ──
            # 先读跨轮持久计数、再分两条不同文案写（MUST NOT 先写旧文案再
            # 补写新文案——后者会把首次排程的「下次重验时刻」立即覆盖掉，
            # Dashboard/CLI 直读 error 字段，可观测目标即落空）。计数生命周期：
            # verified 落定 + 人工 unfreeze_spec 两处清零；admin 处置复位 /
            # 中间转换不清零（D4，防「毒 spec 借复位重置计数无限循环」）。
            try:
                exhausted_rounds = int(
                    _safe_read_entry(self, spec_name, where="_handle_scenario_repaired").get(
                        SCENARIO_REPAIR_EXHAUSTED_FIELD, 0
                    )
                    or 0
                )
            except (TypeError, ValueError, OverflowError):
                exhausted_rounds = 0
            if exhausted_rounds == 0:
                # 首次耗尽：落显式重验日程（排程定时器 + _dispatch_backoff_until
                # 兜底）+ 计数递增为 1，保持 testing；MUST NOT 升级人工、
                # MUST NOT 原地重入（设计 D3：立即原地重入会绕过
                # _SCENARIO_REPAIR_MAX_ROUNDS 的防护语义）。
                # 写点前状态复核（code-review item 42f875d80d33，与 plan-ready
                # 分支同口径收敛于 _discard_if_not_testing）：入口核对到本写点
                # 之间窗口内 spec 可能被人工复位/并发 attempt 接管——非 testing
                # 时 DEBUG 丢弃并结束，不覆写较新状态、不排程幽灵重验。
                if _discard_if_not_testing(self, spec_name, None, "scenario-repaired"):
                    return True
                retry_at = int(time.time()) + _SCENARIO_REPAIR_REVERIFY_DELAY_SECONDS
                retry_iso = from_epoch(retry_at).isoformat()
                _schedule_scenario_repair_reverify(self, spec_name)
                # 返回值核对（code-review item 4c676401654b，对齐同文件
                # 0e6e822b6a92 写点惯例）：False = 条目缺失/原子写失败。
                if self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "error": (
                            f"judge 场景原地修复预算耗尽（{_SCENARIO_REPAIR_MAX_ROUNDS} 轮）"
                            f"— 已排程重验（{retry_iso}），不再消耗实现预算"
                        ),
                        SCENARIO_REPAIR_EXHAUSTED_FIELD: 1,
                    },
                ):
                    self._context.logger.warning(
                        "pm_engine",
                        f"'{spec_name}' judge 场景修复预算耗尽 "
                        f"（{_SCENARIO_REPAIR_MAX_ROUNDS} 轮）— 已排程重验"
                        f"（{retry_iso}），不再重入",
                    )
                else:
                    # 写盘失败对账：排程定时器已落但耗尽计数未持久——下轮
                    # 受理门按未耗尽放行重入，不落「已排程重验」宣称性日志
                    # （dashboard 不再显示与盘上状态不符的陈旧信息）。
                    self._context.logger.warning(
                        "pm_engine",
                        f"'{spec_name}' judge 场景修复预算耗尽排程写盘失败："
                        f"update_spec 返回 False（条目缺失/原子写失败）— "
                        f"排程已落、error/计数未落盘，下轮按未耗尽重入",
                    )
            else:
                # 再次耗尽（已给过一次重验仍不收敛）：走既有升级通道呼叫人工，
                # 保持 testing，不排程（升级通道见 _escalate_scenario_repair_exhausted）。
                # 写点前状态复核（code-review item 42f875d80d33，同上）：
                # 非 testing 时 DEBUG 丢弃并结束，不覆写较新状态、不误发升级。
                if _discard_if_not_testing(self, spec_name, None, "scenario-repair-exhausted"):
                    return True
                # 返回值核对（code-review item 4c676401654b，同上）：False 时
                # WARNING 留痕并跳过「已升级人工」宣称性日志（升级告警通道
                # _escalate_scenario_repair_exhausted 不受写盘成败影响）。
                if self._context.state_machine.update_spec(
                    spec_name,
                    {
                        "error": (
                            f"judge 场景原地修复预算耗尽（{_SCENARIO_REPAIR_MAX_ROUNDS} 轮）"
                            f"且重验后仍不收敛 — 升级人工裁决，spec 保持 testing"
                        ),
                    },
                ):
                    self._context.logger.error(
                        "pm_engine",
                        f"'{spec_name}' judge 场景修复预算再次耗尽 "
                        f"（{_SCENARIO_REPAIR_MAX_ROUNDS} 轮）— 升级人工，不再排程",
                    )
                else:
                    self._context.logger.warning(
                        "pm_engine",
                        f"'{spec_name}' judge 场景修复预算再次耗尽写盘失败："
                        f"update_spec 返回 False（条目缺失/原子写失败）— "
                        f"error 未落盘，升级告警通道照常",
                    )
                _escalate_scenario_repair_exhausted(self, spec_name)
            return True
        # ── fix-judge-budget-counters-alignment D1：修复通道受理门（无修复
        # 纯归因模式）──
        # 耗尽状态以 STATE 持久字段为准（跨 episode / 跨 daemon 重启持久），
        # 不以进程内 _repair_depth 为准：排程重验新 episode（含重启后恢复路径
        # 重入）的 judge 修复申报一律拒收——场景文件不改写（不进
        # _apply_scenario_freeze 写回）、不触发重执行重入；judge 裁决产物
        # 照常落盘（test-defect 仅记录在案）。机械门挂受理点而非 judge
        # prompt——prompt 层约束会被模型漂移突破，受理点 fail-closed。
        # 拒收 MUST 提前退出裁决采纳尾段（返回 True，比照上方空集拒绝先例：
        # error 留痕、spec 保持 testing），MUST NOT 返回 False——调用方平铺
        # 尾段（plan-ready/bug-found 守卫后落 _apply_verified）依赖
        # 「scenario-repaired 已由专门分支消费」前提，拒收返回 False 会穿透
        # 守卫未重执行即假收敛为 verified。
        try:
            gate_exhausted_rounds = int(
                _safe_read_entry(self, spec_name, where="_handle_scenario_repaired").get(
                    SCENARIO_REPAIR_EXHAUSTED_FIELD, 0
                )
                or 0
            )
        except (TypeError, ValueError, OverflowError):
            gate_exhausted_rounds = 0
        if gate_exhausted_rounds >= 1:
            # 写点前状态复核（code-review item 42f875d80d33）：FROZEN_HOLD_FIELD
            # 停泊位被 admin_monitor.spec_is_undriven 与 Recovery 共享消费，
            # 漂移态置位会抑制正常恢复链路——非 testing 时 DEBUG 丢弃并结束，
            # 不记账、不置幽灵停泊位。
            if _discard_if_not_testing(self, spec_name, None, "scenario-repair-exhausted"):
                return True
            # 生命周期修复申报计数 + 耗尽后拒收单独计数（D3 预算口径字段，
            # 写点维护；失败不阻断拒收主路径）+ 最近申报摘要留痕（硬上限
            # 告警取数，D4）。
            _record_repair_claim(self, spec_name, rejected=True)
            # ── 纯归因停泊位（evo-pure-attribution-parking-recovery-guard
            # 1.1）── 拒收转无修复纯归因时置 `_frozen_hold` 停泊位（复用既有
            # 字段，零新增 schema），spec 不再停留「无驱动 testing 态」——
            # 停泊后 orphaned_state 探测不判无驱动异常、Recovery 恢复路径不
            # 自动重派验证（停泊检查落 admin_monitor.spec_is_undriven 共享
            # 判定单点，二者同源消费）。边界约定（design 停泊位判定口径）：
            # `frozen` 字段 MUST NOT 置位——一切派发由 frozen 挡、blocked_stuck
            # 豁免、unfreeze 流程与 dashboard 用户冻结标签等冻结连带语义均为
            # 用户冻结专用，停泊是框架有意等待态，二者不同面；_frozen_hold
            # 单独置位按既有字段注释（state_machine FROZEN_HOLD_FIELD 段）不
            # 挡任何链路，不可调度性由无驱动判定单点的停泊检查 + testing 态
            # 本无周期驱动达成。停泊原因经 error 留痕（dashboard/人工核查面），
            # 退出锚点三处：人工处置（unfreeze）、新修复 run 落地、场景集
            # 变更（state_machine 咽喉接线，见 unfreeze_spec/update_spec）。
            # 返回值核对（code-review item 4c676401654b，同上）：停泊位写盘
            # 失败时 spec 实际仍处无停泊位的无驱动 testing 态（正是
            # evo-pure-attribution-parking-recovery-guard 要避免的形态），
            # MUST NOT 落「已停泊」宣称性日志。
            if self._context.state_machine.update_spec(
                spec_name,
                {
                    "error": (
                        "judge 修复预算已耗尽（无修复纯归因模式）— 拒收本次 "
                        "scenario-repaired 申报，场景文件不改写、不重入执行，"
                        "转纯归因停泊（_frozen_hold 保持位，退出锚点：人工"
                        "处置/新修复 run 落地/场景集变更）"
                    ),
                    FROZEN_HOLD_FIELD: True,
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 修复预算已耗尽，转纯归因停泊 — 拒收 judge "
                    f"scenario-repaired 申报（场景文件不改写、不重入执行，"
                    f"test-defect 仅记录于裁决产物；停泊退出锚点：人工处置/"
                    f"新修复 run 落地/场景集变更）",
                )
            else:
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 纯归因停泊位写盘失败：update_spec 返回 "
                    f"False（条目缺失/原子写失败）— FROZEN_HOLD_FIELD/error "
                    f"未落盘，spec 仍处无停泊位 testing 态",
                )
            return True
        # ── judge-repair-scenario-writeback-gate D1/D2：受理预检（fail-closed
        # 整批结构校验门）──
        # judge 原地修复协议直改 test_scenarios.json，写入瞬间无任何校验；本
        # 预检在采纳前对盘上场景集原始 JSON 数组过与结构化写端
        # （_exec_revise_scenario_reverify 步骤 4）同源的 validate_scenario_dicts
        # 整批校验，任一条非法（含 per-kind 词表违规，如 run 步骤入 api 场景）
        # 即拒收本轮修复——不沿用 _apply_scenario_freeze 的「剔除继续」语义
        # （修订通道预算有限，带病采纳=把潜伏问题推迟到验收期，本次事故实证
        # 形态），不再等验收期才拦。
        # 接线形态照抄上方耗尽拒收分支先例：error 留痕（含「写端校验失败拒收」
        # 文案 + 错误清单前 3 条，裁剪口径同 admin_actions）、spec 保持 testing、
        # 记账 rejected=True、返回 True（MUST NOT 返回 False——调用方平铺尾段
        # 依赖「scenario-repaired 已由专门分支消费」前提，返回 False 会穿透
        # 守卫未重执行即假收敛为 verified）；错误清单经既有 prev-error 注入链
        # 回传下轮 judge 定向重修，预算口径不变（消耗既有修复轮，不新增轮次）。
        # 优先级：耗尽拒收（上方）> 本门预检——耗尽持久态下仍是无修复纯归因
        # 模式语义，不受本门影响。
        precheck_errors = self._precheck_repaired_scenarios(spec_name)
        if precheck_errors:
            # 写点前状态复核（code-review item 42f875d80d33，同上方耗尽拒收
            # 写点）：非 testing 时 DEBUG 丢弃并结束，不覆写较新状态。
            if _discard_if_not_testing(self, spec_name, None, "scenario-repair-precheck"):
                return True
            _record_repair_claim(self, spec_name, rejected=True)
            reject_detail = "；".join(precheck_errors[:3])
            # 返回值核对（code-review item 4c676401654b，同上）：False 时
            # WARNING 留痕并跳过「已拒收」宣称性日志。
            if self._context.state_machine.update_spec(
                spec_name,
                {
                    "error": (
                        "judge 修复写端校验失败拒收（validate_scenario_dicts 共 "
                        f"{len(precheck_errors)} 条违规，前 3 条: {reject_detail}）"
                        "— 本轮修复不采纳、场景集不收编、不重入执行，保持 "
                        "testing，按错误清单定向重修后重新申报"
                    ),
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' judge scenario-repaired 申报被写端校验门拒收 "
                    f"（共 {len(precheck_errors)} 条违规，场景集不收编、不重入执行）: "
                    f"{reject_detail}",
                )
            else:
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 写端校验拒收写盘失败：update_spec 返回 "
                    f"False（条目缺失/原子写失败）— error 未落盘，保持 testing",
                )
            return True
        freeze_except_reason = None
        try:
            # judge-repair-scenario-writeback-gate D3：受理采纳成对落盘——
            # pair_writeback=True 要求受理采纳写回满足成对纪律（备份与主文件
            # 同版本戳成对覆盖，含声明移除轮）；planner 产出收编路径（
            # pipeline 内另一调用点）不传该参、剔除继续语义零变化。
            freeze_result = self._apply_scenario_freeze(
                spec_name, pair_writeback=True
            )
        except Exception as e:
            # 冻结记账属辅助治理，异常不阻断修复重入
            self._context.logger.warning(
                "pm_engine",
                f"修复轮场景冻结记账跳过 '{spec_name}'（异常不阻断）: {e}",
            )
            freeze_result = None
            # 异常面记账（code-review item c53b006d9770）：写回异常与下方
            # freeze_skipped 早退同语义面——异常若发生在冻结写回落盘之前，
            # 盘上仍是 judge 修复前旧集，重入轮消费的并非 judge 修复集（
            # 「修复集未实际收编重执行」，与 1b66493bb66c 拒收口径对齐）。
            # 此前异常路径落 freeze_result=None 被受理分支误计受理并发放
            # 一次性修复豁免旗标，封顶治理口径被虚增侵蚀。
            freeze_except_reason = f"{type(e).__name__}: {e}"
        if isinstance(freeze_result, dict) and freeze_result.get("aborted"):
            # ── 空集显式兜底（evo-planner-scenario-schema-alignment 3.7）──
            # judge 原地修复后场景集为空（写前预校验整批拒绝）：MUST 拒绝
            # 本次重入、保持原状并留痕，MUST NOT 以空集或未过滤文件继续
            # 进入阶段2（0 场景报告会被洗白门 fail-open 放行判 verified）。
            # 写点前状态复核（code-review item 42f875d80d33，同上方拒收写点）：
            # 非 testing 时 DEBUG 丢弃并结束，不覆写较新状态。
            if _discard_if_not_testing(self, spec_name, None, "scenario-repair-empty-set"):
                return True
            # code-review item bf7214c29b17：空集兜底拒收轮按拒收记账（受理
            # 记账已后置到 freeze 成功之后）——拒收轮 MUST NOT 计受理、MUST
            # NOT 发放一次性 judge 修复豁免（rejected=True 不置旗标），使
            # _judge_repair_rejected_rounds 如实反映该轮结局，与上方耗尽/
            # 写端校验拒收分支同口径。
            _record_repair_claim(self, spec_name, rejected=True)
            reject_detail = "、".join(freeze_result.get("rejected") or [])[:400]
            # 返回值核对（code-review item 4c676401654b，同上）：False 时
            # WARNING 留痕并跳过「已拒收」宣称性日志。
            if self._context.state_machine.update_spec(
                spec_name,
                {
                    "error": (
                        f"judge 原地修复后场景集为空（写前预校验整批拒绝，共 "
                        f"{freeze_result.get('total', 0)} 条）— 拒绝本次重入，"
                        f"保持 testing 待人工/下轮处置: {reject_detail}"
                    ),
                },
            ):
                self._context.logger.error(
                    "pm_engine",
                    f"judge 场景修复后无合法场景 '{spec_name}' — 拒绝重入，"
                    f"0 场景不进入阶段2: {reject_detail}",
                )
            else:
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 空集拒收写盘失败：update_spec 返回 False"
                    f"（条目缺失/原子写失败）— error 未落盘，保持 testing",
                )
            return True
        # code-review item 1b66493bb66c：早退形态判别——_apply_scenario_freeze
        # 在场景文件缺失/解析失败/顶层非列表三个早退路径返回带
        # ``freeze_skipped`` 标记的 dict（非 aborted、也非冻结成功）：本轮
        # judge 修复申报未经真实冻结收编，重入轮对损坏文件只会走
        # corrupt→env_blocked 人工升级（_load_frozen_or_escalate）、对缺失
        # 文件走出题通道，均未把 judge 修复集重执行——属 bf7214c29b17 固化的
        # 「实际未重入执行的轮按拒收收口」语义面：按 rejected=True 记账（受理
        # 计数照常 +1、拒收计数 +1）且 MUST NOT 发放一次性 judge 修复豁免
        # 旗标，封顶口径不被侵蚀；重入本身照常进行，corrupt→env_blocked
        # 升级通道语义不变。
        freeze_skipped_reason = (
            freeze_result.get("freeze_skipped")
            if isinstance(freeze_result, dict)
            else None
        )
        if freeze_skipped_reason or freeze_except_reason:
            _record_repair_claim(self, spec_name, rejected=True)
            _fail_reason = (
                f"freeze_skipped={freeze_skipped_reason}"
                if freeze_skipped_reason
                else f"冻结写回异常: {freeze_except_reason}"
            )
            self._context.logger.warning(
                "pm_engine",
                f"'{spec_name}' judge scenario-repaired 申报轮冻结收编失败"
                f"（{_fail_reason}，修复集未确认收编重执行）— 按拒收记账、"
                f"不发修复豁免旗标，重入照常"
                f"{'（损坏文件走 corrupt→env_blocked 升级）' if freeze_skipped_reason else ''}",
            )
        else:
            # 受理：生命周期修复申报计数照常递增（受理与拒收均计，D3/D4 预算
            # 口径字段）+ 最近申报摘要留痕；失败不阻断既有受理路径。
            # code-review item bf7214c29b17：受理记账后置到 _apply_scenario_freeze
            # 成功（非 aborted、非 freeze_skipped 早退）之后——freeze 空集兜底
            # 拒收轮实际未重入执行、按「拒收」收口，受理记账前置会为该轮发放
            # 一次性 judge 修复豁免旗标并计受理，与「拒收轮不置旗标」的封顶
            # 语义漂移；该拒收轮已由上方 abort 分支按 rejected=True 记账。
            _record_repair_claim(self, spec_name, rejected=False)
            self._context.logger.info(
                "pm_engine",
                f"[阶段3+] judge 场景原地修复采纳 '{spec_name}' — 重入执行"
                f"（第 {_repair_depth + 1}/{_SCENARIO_REPAIR_MAX_ROUNDS} 次修复）",
            )
        # 尾递归调用保持原样——调用者 MUST return 以终止当前调用
        self._run_three_stage_verification(spec_name, _repair_depth=_repair_depth + 1)
        return True

    def _precheck_repaired_scenarios(self, spec_name: str) -> list:
        """受理预检（judge-repair-scenario-writeback-gate D1）：盘上修复集整批校验。

        读 ``test_scenarios.json`` 原始 JSON 数组（冻结复用读点同款容错口径）
        逐条过 ``validate_scenario_dicts``（与结构化写端
        ``_exec_revise_scenario_reverify`` 步骤 4 同源，含旧 schema 迁移与
        per-kind 词表），返回逐条错误清单供拒收分支留痕与回传重修。

        空列表 = 预检通过或不适用——文件不存在 / 解析失败 / 顶层非数组时不在
        此拒收（维持既有 corrupt → env_blocked 语义不变，由冻结加载通道统一
        处置）。携带非空 ``remove_reason`` 的声明条目豁免逐条校验（与
        ``_apply_scenario_freeze`` 3.3 移除声明豁免同口径：声明形态本就不是
        可执行场景，planner-judge.md 原地修复协议第 1 步明确允许 judge 写回
        此类条目，冻结收编按移除声明消费）——其余条目任一非法即错误清单非空，
        调用方据此拒收本轮修复。
        """
        # 延迟导入防环（与 scenario_gate 消费 verify_progress_dir 同款）
        from core.pm_engine.verification.report_gate import verify_progress_dir
        from core.verify_engine.scenarios import validate_scenario_dicts

        scenarios_path = verify_progress_dir(self, spec_name) / "test_scenarios.json"
        if not scenarios_path.is_file():
            return []
        try:
            raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return []
        if not isinstance(raw, list):
            return []
        errors: list = []
        for idx, item in enumerate(raw):
            if (
                isinstance(item, dict)
                and isinstance(item.get("remove_reason"), str)
                and item["remove_reason"]
            ):
                continue
            errs = validate_scenario_dicts([item])
            if not errs:
                continue
            if isinstance(item, dict):
                item_id = str(item.get("id") or f"[{idx}]")
                errors.append(f"{item_id}（{'；'.join(errs[:2])}）")
            else:
                errors.append(f"[{idx}]非对象({type(item).__name__})")
        return errors

    # ── 修复轮重验场景集裁剪（add-verify-lane-throughput 4.2，design 决策 6）──
    # 前提三条件（任一不满足即全量，fail-open）：非首轮（_verify_fail_rounds>0）、
    # 缓存有有效 PASS 条目、上轮 report.json 可读出失败集。执行集 = 失败 ∪
    # 失效（四元组不匹配/出处缺失/出处触碰 fix diff）∪ 其 depends_on 递归闭包
    # （前置链上溯 + 下游依赖方下探，与 fastlane.subset_scenario_ids 同口径）；
    # 其余场景采信缓存判定（合成报告时标注 cached_source）。
    def _fix_diff_files(self, head_at_write: str):
        """head_at_write..HEAD 的修复 diff 文件集；无法计算返回 None（fail-closed）。"""
        # commit 形态校验（code-review item 2a2c27eff327）：head_at_write 来自
        # .fenix 下可写的 verdict 缓存 _meta，直接拼 git argv 会被形如
        # --output=/path 的值当作选项解析（受限任意路径写）。非 commit 形态按
        # 「无法计算」返回 None，与既有 fail-closed 语义一致。
        if not re.fullmatch(r"[0-9a-fA-F]{7,40}", head_at_write):
            return None
        try:
            out = subprocess.run(
                # -c core.quotepath=false（code-review item 57421baad79a）：
                # 与 extract_scenario_source_files 的原样路径口径一致——默认
                # quotepath=true 把非 ASCII 路径输出为带引号八进制转义串，
                # 交集必不命中，失效场景被误采信缓存跳过（违反 4.3 存疑即照
                # 跑）。先例：core/knowledge_backfill.py 同款 -c。
                ["git", "-c", "core.quotepath=false", "diff",
                 "--name-only", f"{head_at_write}..HEAD"],
                cwd=str(self._context.project_root),
                capture_output=True,
                text=True,
                # 固化解码口径（code-review item de067b5e1d70）：随 locale 的
                # 默认编码遇非 ASCII 路径（core.quotepath=false 原样输出字节）
                # 抛 UnicodeDecodeError，不在下方 (OSError, SubprocessError)
                # 捕获清单内——穿透兜底使裁剪静默退化全量。与仓库既有
                # encoding="utf-8", errors="replace" 惯例对齐。
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if out.returncode == 0:
                return {ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()}
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def _prune_rescan_scenarios(self, spec_name: str, scenarios: list):
        """计算本轮实际执行子集与可采信缓存条目（4.2 主体）。

        返回 (executed_scenarios, cached_results, note)：
        - executed_scenarios：传给引擎的场景列表（全量或裁剪子集）；
        - cached_results：{sid: 上轮 PASS 场景判定}——非空即本轮发生了裁剪，
          引擎跑完后由 _merge_cached_scenario_results 合成全量报告；
        - note：决策说明（日志用）。

        任一前提不满足 / 中途异常 → 原样全量返回（fail-open，缓存消费绝不
        产生新增打回，见 4.3）。

        场景元素兼容两种形态：``load_scenarios`` 产物是 TestScenario 对象
        （生产路径），dict 仅见于测试/合成路径——定义读取经
        ``_parallel_plan_scenario_def`` 归一，**传给引擎的元素保持原对象**
        （dfn= definition 视图，仅作指纹/出处/依赖读取）。
        """
        from core.verdict_check import (
            _is_non_pass,
            compute_build_fingerprint,
            compute_verify_config_fingerprint,
            extract_scenario_source_files,
            load_verdict_cache,
            verdict_cache_entry_valid,
        )

        full = [sc for sc in (scenarios or []) if sc is not None]
        defs = [_parallel_plan_scenario_def(sc) for sc in full]
        ids = [_parallel_plan_scenario_sid(d, i) for i, d in enumerate(defs)]

        def _full(note: str):
            return full, {}, note

        try:
            entry = self._context.state_machine.read_one(spec_name) or {}
            try:
                fail_rounds = int(entry.get("_verify_fail_rounds", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                fail_rounds = 0
            if fail_rounds <= 0:
                return _full("首轮验证（fail_rounds=0），全量执行")

            cache = load_verdict_cache(self._context.project_root, spec_name)
            entries = {k: v for k, v in cache.items() if k != "_meta"}
            if not entries:
                return _full("无 verdict 缓存，全量执行")

            prev_path = verify_progress_dir(self, spec_name) / "report.json"
            try:
                prev = json.loads(prev_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                return _full("上轮 report.json 不可读，全量执行")
            prev_scenarios = prev.get("scenarios") if isinstance(prev, dict) else None
            if not isinstance(prev_scenarios, list):
                return _full("上轮 report 无场景列表，全量执行")
            # 键口径与 ids/cached_results 侧同源（code-review item 6e25a84c03c0，
            # _parallel_plan_scenario_sid 的 b81fe155c73b 单源）：上轮场景缺
            # scenario_id 仅带 id（或两者皆缺）时不再生成字面量 "None" 键致
            # 失败集与缓存采信查表双双落空、裁剪静默失效——同函数内枚举序
            # 对位，位置兜底可命中。
            prev_by_id = {
                _parallel_plan_scenario_sid(
                    _parallel_plan_scenario_def(sc), i
                ): sc
                for i, sc in enumerate(prev_scenarios)
                if isinstance(sc, dict)
            }
            failed_ids = {
                sid
                for sid, sc in prev_by_id.items()
                if _is_non_pass(sc.get("status"))
            }

            build_fp = compute_build_fingerprint(self._context.project_root)
            config_fp = compute_verify_config_fingerprint(self._context.project_root)
            meta = cache.get("_meta") if isinstance(cache.get("_meta"), dict) else {}
            head_at_write = str(meta.get("head_at_write") or "")
            fix_files = self._fix_diff_files(head_at_write) if head_at_write else None

            cached_results = {}
            seed_executed = set(failed_ids)
            for sc, d, sid in zip(full, defs, ids):
                if sid in seed_executed:
                    continue  # 失败场景恒重跑
                centry = entries.get(sid)
                if not verdict_cache_entry_valid(centry, d, build_fp, config_fp):
                    seed_executed.add(sid)  # 四元组不匹配/分量缺失 → 失效
                    continue
                prev_sc = prev_by_id.get(sid)
                if not isinstance(prev_sc, dict) or prev_sc.get("status") not in (
                    "pass",
                    "passed",
                ):
                    seed_executed.add(sid)  # 无上轮 PASS 判定可采信
                    continue
                if fix_files is None:
                    seed_executed.add(sid)  # 修复 diff 不可算（fail-closed）
                    continue
                source_files = extract_scenario_source_files(d.get("description"))
                if not source_files:
                    seed_executed.add(sid)  # 出处标注缺失（fail-closed：存疑即照跑）
                    continue
                if source_files & fix_files:
                    seed_executed.add(sid)  # 失效条件②：fix diff 触碰出处文件
                    continue
                cached_results[sid] = prev_sc

            if not cached_results:
                return _full("无可采信缓存条目，全量执行")

            # depends_on 递归闭包：执行集须含失败∪失效场景的前置链与下游依赖方
            dep_map = {
                sid: [str(x) for x in (d.get("depends_on") or [])] for d, sid in zip(defs, ids)
            }
            closure = set(seed_executed)
            frontier = list(seed_executed)
            known = set(ids)
            while frontier:
                sid = frontier.pop()
                for dep in dep_map.get(sid, []):
                    if dep and dep not in closure and dep in known:
                        closure.add(dep)
                        frontier.append(dep)
            # 下游下探（与 fastlane.subset_scenario_ids 同款不动点迭代，
            # code-review item d8cd847d55c5）：以闭包内任一场景为 depends_on
            # 前置的场景并入执行集。build 指纹只哈希依赖清单（不含源码），代码
            # 修复不改清单时依赖方缓存四元组仍有效、出处文件未被 fix diff 触碰
            # 即被采信免跑——修复波及未在场景出处标注中声明的共享行为时依赖方
            # 漏验。与 fastlane 子集口径（「下游纳入防修复波及依赖方而漏验」）
            # 对齐同一不动点语义；新增下游成员不再反向上溯其前置（fastlane
            # 同款，前置已随失败集上溯入集）。下探只扩大执行集（被征用的缓存
            # 采信让位于真实执行），fail-open 全量兜底不变。
            changed = True
            while changed:
                changed = False
                for sid in known:
                    if sid in closure:
                        continue
                    if any(dep in closure for dep in dep_map.get(sid, [])):
                        closure.add(sid)
                        changed = True
            # 被闭包征用为前置/下游的缓存场景改为真实执行（其采信资格让位）
            for sid in list(cached_results):
                if sid in closure:
                    del cached_results[sid]

            if not cached_results:
                return _full("闭包征用后无可采信缓存条目，全量执行")
            executed = [sc for sc, sid in zip(full, ids) if sid in closure]
            # executed 允许为空（fail_rounds>0 但上轮全 pass 的收敛态）：全缓存
            # 采信零执行出报告（任务 4.2 字面语义），由调用方走零执行合成路径。
            note = (
                f"修复轮重验裁剪：执行 {len(executed)}/{len(full)}"
                f"（缓存采信 {len(cached_results)}，失败 {len(failed_ids & closure)}）"
            )
            return executed, cached_results, note
        except Exception as e:  # noqa: BLE001 — 裁剪层任何异常不得阻断验证
            return full, {}, f"裁剪异常（fail-open 全量执行）: {type(e).__name__}: {e}"

    def _merge_cached_scenario_results(
        self, spec_name: str, report: dict, full_scenarios: list, cached_results: dict
    ) -> dict:
        """裁剪执行后合成全量报告并覆写 report.json（4.2 收尾）。

        执行结果 + 缓存采信条目（沿用上轮 PASS 场景完整判定，标注
        ``cached_source="verdict_cache"``）；摘要按引擎 _build_report 同口径
        重算（blocked-env 计入 warnings）。覆写必须在 engine.run 之后——引擎
        只写了子集报告。写盘失败不抛（fail-open：子集 report.json 已在盘，
        judge 按子集裁决，采信条目本轮缺席仅损失效率）。
        """
        from core.verdict_check import save_report

        # 报告键与裁剪缓存键同源（code-review item 84c25f12379b）：统一走
        # _parallel_plan_scenario_sid 单源口径，字面量 str(None) 键会让无 id
        # 场景的引擎副本与缓存副本（"#{i}" 兜底键）互不命中、重复入报告。
        merged = {
            _parallel_plan_scenario_sid(_parallel_plan_scenario_def(sc), i): sc
            for i, sc in enumerate(report.get("scenarios") or [])
            if isinstance(sc, dict)
        }
        for sid, prev in cached_results.items():
            if sid in merged:
                continue  # 引擎实际跑了（防御，以执行结果为准）
            cc = dict(prev)
            cc["cached_source"] = "verdict_cache"
            merged[sid] = cc
        ordered = []
        for i, sc in enumerate(full_scenarios):
            d = _parallel_plan_scenario_def(sc)
            sid = _parallel_plan_scenario_sid(d, i)
            if sid in merged:
                ordered.append(merged.pop(sid))
        ordered.extend(merged.values())  # 防御：报告多出的 sid 保留尾部

        summary = {
            "total": len(ordered),
            "passed": 0,
            "warnings": 0,
            "failed": 0,
            "errors": 0,
            "blocked_env": 0,
        }
        for sc in ordered:
            st = sc.get("status")
            if st in ("pass", "passed"):
                summary["passed"] += 1
            elif st == "warning":
                summary["warnings"] += 1
            elif st in ("fail", "failed"):
                summary["failed"] += 1
            elif st == "error":
                summary["errors"] += 1
            elif st == "blocked-env":
                summary["blocked_env"] += 1
            # 兜底档按取值反选（code-review item 04e83150eb6a，比照
            # fastlane.merge_subset_report 同款口径、对齐 engine._build_report
            # 的 legal_tiers）：缺 status 键或取值不在任何约定分档的条目计入
            # errors，保证 total 恒等于各分档之和，fail_count 不因未知态少计
            else:
                summary["errors"] += 1
        summary["warnings"] += summary["blocked_env"]
        report["scenarios"] = ordered
        report["summary"] = summary
        report["resumed_from_cache"] = sorted(cached_results)
        report["pruned_execution"] = {
            "executed": len(ordered) - len(cached_results),
            "resumed": len(cached_results),
        }
        try:
            save_report(self._context.project_root, spec_name, report)
        except Exception as e:  # noqa: BLE001 — save_report 的序列化异常同样 fail-open
            self._context.logger.warning(
                "pm_engine",
                f"裁剪合成全量报告写盘失败 '{spec_name}'（沿用子集报告）: "
                f"{type(e).__name__}: {e}",
            )
        self._context.logger.info(
            "pm_engine",
            f"[阶段2] 裁剪重验合成全量报告 '{spec_name}': 执行 "
            f"{len(ordered) - len(cached_results)} + 缓存采信 {len(cached_results)}"
            f" = {len(ordered)} 场景",
        )
        return report

    def _salvage_top_level_dict(self, scenarios_path):
        """顶层 dict 包裹形态机械拯救（evo-scenario-product-toplevel-contract 2.2）。

        验收失败归因点专用单点接入：test_scenarios.json 顶层为「dict 且含
        scenarios 数组」时解包 → 重过既有全部场景校验 → 以解包后的纯数组
        原子重写落地（非仅内存采纳——fastlane/verdict_evidence/冻结装载等
        其余 load_scenarios 读端与冻结层顶层读端按既有语义自然恢复，故其余
        读端一律不接本助手）。解包前顶层键与条目数 WARNING 留痕（design D4：
        解包属框架改写 agent 产物，须可审计；契约已双侧明示，dict 包裹即
        agent 违约，解包只作一次性止损，不弱化契约约束）。

        不可拯救 / 解包后仍非法 / 落地写失败 → 返回 None，调用方照常按原
        错误进入 replan（design D1：解包后仍不合法 MUST 照常拒收）。
        """
        from core.verify_engine.scenarios import salvage_scenarios_file

        try:
            scenarios, info = salvage_scenarios_file(scenarios_path)
        except (ValueError, OSError) as e:
            # 不可拯救形态留 info 痕（早退路径不零痕迹），调用方按原错误走 replan
            self._context.logger.info(
                "pm_engine",
                f"场景文件顶层拯救不适用 '{scenarios_path}': "
                f"{type(e).__name__}: {str(e)[:200]}",
            )
            return None
        self._context.logger.warning(
            "pm_engine",
            f"场景文件顶层拯救 '{scenarios_path}': 解包前顶层键 "
            f"{info['top_keys']}、{info['entry_count']} 条场景解包重验通过，"
            "已以纯数组原子重写落地（顶层 dict 包裹违反顶层交付契约，"
            "机械解包仅一次性止损）",
        )
        return scenarios

    def _replan_feedback_text(self, replan_feedback: str, spec_name: str) -> str:
        """渲染 REPLAN_FEEDBACK.md 全文（evo-scenario-product-toplevel-contract 2.2）。

        按失败类别生成收尾指引：格式类（场景文件顶层形状/条目结构非法，
        经 _replan_error_format_class 侧车按失败发生阶段判定，不解析错误
        文本——design D3）给「最小修复」指引（错误类别 + 修复动作），
        MUST NOT 指示全量重建——「一层包裹错误放大成 25 场景全量重建」即
        本 SPEC 要杜绝的浪费形态；内容类缺失（场景整体缺失等）保留
        「重新输出全部场景」既有指示，行为不回归。侧车按 spec_name 键控
        读取（code-review item e1b9182aa7dc 并发验证轮隔离）。
        """
        if self.__dict__.get("_replan_error_format_class", {}).get(spec_name, False):
            tail = (
                "\n\n本轮失败类别：**格式类**（场景文件顶层形状或条目结构非法）。\n"
                "最小修复：保持已合法的场景条目原样，只修正上方逐条错误指向的"
                "顶层形状或报错条目——test_scenarios.json 顶层必须是纯 JSON 数组，"
                'MUST NOT 用 {"scenarios": […]} 之类 dict 包裹；修正后整体重写'
                "文件一次（保持合法 JSON 数组），MUST NOT 全量重建场景；"
                "navigate 的 value 必须为绝对 URL。\n"
            )
        else:
            tail = "\n\n重新输出全部场景；navigate 的 value 必须为绝对 URL。\n"
        return (
            "# 场景验收反馈（上一轮未通过，必须逐条修正）\n\n"
            + replan_feedback
            + tail
        )

    # ── B3: 阶段2 引擎执行段（等价搬移，不含 env_error 回写段）──────
    # D1 B3 段落（D2：引擎执行段可提，env_error 回写段含 continue/break 留循环体）。
    # 加载场景 → 应用可达性自愈 → 静态缺陷扫描 → VerifyEngine 创建/运行。
    # D4：VerifyEngine / load_scenarios 的 import 保留在本方法体内（运行时函数体内），
    # 测试靠 patch("core.verify_engine.VerifyEngine") 在本方法执行时生效。
    def _execute_stage2(self, spec_name: str, verify_dir, scenarios_path,
                        skip_prune: bool = False):
        """阶段2 引擎执行段（等价搬移自循环体内 B3）。

        返回五元组 (env_error, report, app_reachable, reach_note, aborted)：
        - aborted=True：应用不可达 fail-fast，调用者 MUST return 终止流水线
        - env_error 非 None：环境错误，调用者走 replan 回写段
        - env_error=None, report 非 None：引擎执行完成，调用者继续 B4 门禁
        - skip_prune=True：跳过修复轮缓存裁剪（_prune_rescan_scenarios），
          以传入场景集原样作为本轮执行集（fastlane 子集重验用，兑现模块
          docstring「绕过缓存逻辑」不变量）
        - _stage2_scenarios_override（实例属性，code-review item 4f886aa7c126）：
          冻结契约迁移写回失败轮由 _load_frozen_or_escalate 随行携带的内存
          迁移集，本方法一次性读取消费后即清位——盘上该轮仍是未迁移旧集，
          读盘会把迁移本要修正的旧端口/URL 原样跑完整轮
        """
        import asyncio
        from core.verify_engine import VerifyEngine
        from core.verify_engine.scenarios import load_scenarios

        env_error = None
        report = None
        app_reachable = True
        reach_note = ""
        user_blocked = False
        # user_blocked 侧车（code-review item ad95fc9cdbdd）：B4 应用不可达门禁
        # 须与本处 fail-fast 共享同一「需用户参与」预留判定位。返回五元组契约
        # 已被 fastlane 子集重验解包消费，扩元组属跨文件签名变更（超本组边界），
        # 故经实例属性携带、门禁调用点读取（缺省 False 兜底）。以 spec_name
        # 键控 dict 承载（code-review item e1b9182aa7dc：并发验证轮隔离，
        # 理由同 _stage2_scenarios_override 注）。轮次入口 pop 清残留
        # （code-review item 88d58ec1565d）：读侧缺省 False 兜底，清键与置
        # False 等价，防已归档/删除 spec 的条目常驻累积。
        self.__dict__.get("_stage2_user_blocked", {}).pop(spec_name, None)

        # 写回失败轮消费内存迁移集（code-review item 4f886aa7c126）：
        # _load_frozen_or_escalate 契约迁移写回失败时盘上仍是未迁移旧集，
        # 下方两处 load_scenarios 读盘会把迁移本要修正的旧端口/URL 原样跑
        # 完整轮——该轮改消费随行携带的内存迁移集（已过同源验收 + from_dict
        # 解析，与 load_scenarios 产物同构）。一次性读取即清位，防 replan
        # 循环后续轮误消费陈旧 override。
        _override_cache = self.__dict__.setdefault("_stage2_scenarios_override", {})
        scenarios_override = _override_cache.get(spec_name)
        _override_cache.pop(spec_name, None)  # 一次性读取即清位（pop 连键清理，防整份场景列表滞留常驻累积——code-review item 88d58ec1565d）

        # ── 阶段2: 验证引擎执行 ──
        self._context.logger.info("pm_engine", f"[阶段2] 验证引擎执行: {spec_name}")

        # 场景文件验收失败（相对 URL/结构非法）＝ 明确的环境错误：
        # 退回 plan 阶段重新生成，不走 raise 穿透、更不判 bug-found。
        # 格式类失败分类侧车（evo-scenario-product-toplevel-contract 2.2）：仿
        # _stage2_user_blocked 先例经实例属性携带（五元组返回契约冻结）——
        # 场景文件结构验收阶段（顶层形状/条目结构 ValueError）为格式类，
        # REPLAN_FEEDBACK 据此给「最小修复」指引；分类按失败发生阶段判定，
        # 不解析错误文本（design D3）。以 spec_name 键控 dict 承载
        # （code-review item e1b9182aa7dc：并发验证轮隔离，理由同上）。
        # 入口 pop 清残留（code-review item 88d58ec1565d）：读侧缺省 False
        # 兜底，清键与置 False 等价。
        self.__dict__.get("_replan_error_format_class", {}).pop(spec_name, None)
        # FileNotFoundError 同收口（code-review item 3d051b000228）：
        # load_scenarios 对缺失文件抛 FileNotFoundError（非 ValueError），
        # 验证轮在飞期间文件被删（_corrupt_freeze_options 选项①「删除
        # test_scenarios.json 批准重新出题」的 admin 处置）竞窗命中时
        # 同走 env_error → replan / 升级温和通道，不炸穿到 engine 层触发
        # 整轮回滚 + legacy 降级（对齐 _load_frozen_or_escalate 的兜底
        # 口径；缺失文件顶层拯救不适用——助手内部 OSError 兜底返回
        # None，照常进下方 env_error 赋值）。捕获口径放宽为 (OSError,
        # ValueError)（code-review item fc137ecba530）：权限/目录/IO 等
        # 其余 OSError 子类同走温和通道，与 _load_frozen_or_escalate 读端
        # 全量口径一致。
        try:
            if scenarios_override is not None:
                scenarios = scenarios_override
            else:
                scenarios = load_scenarios(scenarios_path)
        except (OSError, ValueError) as e:
            # 顶层拯救助手（evo-scenario-product-toplevel-contract 2.2）：判定
            # 失败前先尝试「dict 且含 scenarios 数组」唯一形态的机械解包——
            # 解包重过全部校验通过即以纯数组原子重写落地（其余读端与冻结层
            # 顶层读端按既有语义自然恢复）并留痕，本次验收视同通过；其余形态
            # 照常按原错误进入 replan。拯救单点接入本归因点，其余读端不接助手。
            scenarios = self._salvage_top_level_dict(scenarios_path)
            if scenarios is None:
                env_error = f"场景文件验收失败: {e}"
                # 格式类侧车仅结构校验类失败置位（code-review item e80953f17bdc）：
                # 格式类判据见上方注释（顶层形状/条目结构 ValueError），OSError
                # 类（如选项①删除场景文件的 FileNotFoundError）属内容缺失，
                # 保持内容类渲染「重新输出全部场景」指引，不误给最小修复指引。
                if isinstance(e, ValueError):
                    self.__dict__.setdefault("_replan_error_format_class", {})[spec_name] = True
        # ── 空集独立拒绝（code-review item cc5036090a52）──
        # load_scenarios 对空数组验收通过并返回 []（不拒空集），空集防线此前
        # 完全依赖 _apply_scenario_freeze 的 aborted 结构化信号；freeze 异常被
        # 调用点吞为 None（fail-open 放行）时防线缺席——0 场景经 engine.run([])
        # 产出无 env_error 的全绿报告，会被洗白门 fail-open 放行判 verified。
        # 此处不依赖 freeze 返回值，对加载结果独立拒绝：空集同走 env_error →
        # replan / 预算耗尽显式结束通道（与 freeze aborted 消费口径一致），
        # 空集任何情况下不进引擎执行。
        if env_error is None and isinstance(scenarios, list) and not scenarios:
            env_error = "场景文件验收通过但为空集（0 场景）— 拒绝以空集进入阶段2 执行"

        if env_error is None:
            # ── 阶段2.5: 应用可达性自愈（最终用户验证必选）──
            # 场景执行前确保应用可被浏览器访问；不可达时自动启动 commands.start、
            # 端口冲突换端口重试。自愈失败由下方验证门禁兜底，不静默判定通过。
            app_reachable, user_blocked, reach_note = self._ensure_app_reachable(spec_name)
            self.__dict__.setdefault("_stage2_user_blocked", {})[spec_name] = user_blocked
            self._context.logger.info(
                "pm_engine",
                f"[阶段2] 应用可达性: {'OK' if app_reachable else '不可达'} — {reach_note or '无 navigate 依赖'}",
            )

            # ── 可达性自愈失败即本轮 fail-fast（add-verify-unreachable-failfast D1）──
            # 自愈失败（就绪探针超时 / prepare 失败 / 契约缺失）属确定性环境错误，
            # 继续跑整轮场景只会空转烧钱、由判定链末段兜底还易误拒。此处直接短路：
            # 场景执行数=0、不重读场景、不创建/运行 VerifyEngine、不退回 plan 重排，
            # 复用既有 _escalate_env_blocked 升级通道（落 blocked → 自动呼叫
            # Administrator → 连续 2 轮冻结转人工）。evidence 用 reach_note（已由
            # add-verify-preflight-gate D3 内嵌 boot.log 尾部）。user_blocked 守卫：
            # 「需用户参与（收验证码/登录）」预留判定位恒 False，将来实现后不得被
            # 短路自动判 blocked，故显式含 not user_blocked。
            #
            # evo-verify-infra-retry-lane：本调用点是 infra_retry 标记的**全仓
            # 唯一传点**（D6 决策单点化）——prepare 失败/可达性 fail-fast（0 场景
            # 执行短路）在升级通道入口先咨询 infra-retry 限次决议：未达缺省 2 次
            # 预算即旁路返回 "redispatch"（不计 env 冻结轮、不写 blocked/status、
            # 不呼叫 admin），经既有 verifier 派发入口（D5）廉价重派；超预算落穿
            # 恢复全价升级。场景执行期的 env 阻塞（_handle_env_blocked_inconclusive）
            # 不带此标记，仍走既有全价升级——车道只覆盖 0 场景执行的确定性短路轮。
            if not app_reachable and not user_blocked:
                self._context.logger.error(
                    "pm_engine",
                    f"[阶段2] 应用不可达，本轮 fail-fast（场景执行数=0）'{spec_name}': "
                    f"{reach_note}",
                )
                decision = self._escalate_env_blocked(
                    spec_name,
                    [reach_note],
                    title="验证环境阻塞（应用不可达）",
                    infra_retry=True,
                )
                if decision == "redispatch":
                    # ── infra-retry 车道收口（D5）：经既有 verifier 派发入口
                    # 重新入队，不绕派发队列直调。接线缺失（schedule_infra_
                    # retry_redispatch=None）或派发异常 fail-open 回落 context
                    # 直接 enqueue——本轮仍按 aborted 收口，记账/决议已在上游
                    # 完成，不因机械路径故障升级为全价轮。
                    self._context.logger.warning(
                        "pm_engine",
                        f"[阶段2] infra-retry 车道命中，廉价重派验证 '{spec_name}'"
                        f"（{reach_note}）",
                    )
                    schedule = getattr(
                        self._context, "schedule_infra_retry_redispatch", None
                    )
                    try:
                        if schedule is not None:
                            schedule(spec_name)
                        else:
                            self._context.enqueue(spec_name, "verifier")
                    except Exception as exc:
                        self._context.logger.error(
                            "pm_engine",
                            f"[阶段2] infra-retry 重派触发失败，回落直接入队 "
                            f"'{spec_name}': {exc}",
                        )
                        # 二次兜底对齐 legacy 车道同款路径（code-review item
                        # bbf7c1936cad）：回落入队再抛不穿出 _execute_stage2
                        # （本轮记账/决议已在上游完成），仅 ERROR 留痕，spec
                        # 保持 testing 由 recovery 兜底重排。
                        try:
                            self._context.enqueue(spec_name, "verifier")
                        except Exception as exc2:
                            self._context.logger.error(
                                "pm_engine",
                                f"[阶段2] infra-retry 回落入队失败（保持 testing "
                                f"由 recovery 兜底重排）'{spec_name}': {exc2}",
                            )
                return None, None, False, "", True

            # 自愈可能改写场景文件端口（场景声明端口 → 框架分配端口）：
            # 上方 load 先于自愈，内存场景仍持声明端口，改写只落文件、对本次
            # 执行无效 → 全场景对失联端口 navigate 整轮伪失败
            # （add-v3-spec-detail-page：24 场景导航 localhost:8000 全灭）。
            # 故自愈后必须重读场景文件再执行。
            # 写回失败轮例外（item 4f886aa7c126）：盘上是未迁移旧集，重读即
            # 回退迁移——保持内存迁移集执行；自愈端口改写只落盘上旧集，本轮
            # 不反映，下轮写回成功后由自愈再改写。
            if scenarios_override is None:
                # 子集轮自愈改写同步（code-review item cfbdda93f5cd）：自愈的
                # 端口/origin 改写只落规范 test_scenarios.json（serving 侧
                # 单源硬编码），非规范子集文件（token-conserve/fastlane）收
                # 不到——子集轮按子集文件重读会让执行集仍持声明旧端口，与
                # 上方记载的 add-v3-spec-detail-page 整轮伪失败事故同型。
                # 故子集轮改按规范文件重读、再按子集 id 集过滤重建执行集；
                # 规范文件读失败或过滤为空（id 漂移）fail-open 回落子集文件
                # 重读（既有口径），不新增 env_error 路径。
                _canonical_scenarios_path = (
                    verify_progress_dir(self, spec_name) / "test_scenarios.json"
                )
                _subset_round = scenarios_path != _canonical_scenarios_path
                # FileNotFoundError 同收口（code-review item 3d051b000228）：
                # 首载后文件在飞被删（选项①竞窗）同走 env_error → replan
                # 温和通道，不炸穿整轮回滚（口径同上方首载读点）。捕获口径
                # 同步放宽为 (OSError, ValueError)（code-review item
                # fc137ecba530），其余 OSError 子类一并温和收口。
                try:
                    if _subset_round:
                        _subset_ids = {_scenario_view(s)[0] for s in scenarios}
                        _canonical = load_scenarios(_canonical_scenarios_path)
                        _filtered = [
                            s
                            for s in _canonical
                            if _scenario_view(s)[0] in _subset_ids
                        ]
                        if _filtered:
                            scenarios = _filtered
                        else:
                            scenarios = load_scenarios(scenarios_path)
                    else:
                        scenarios = load_scenarios(scenarios_path)
                except (OSError, ValueError) as e:
                    env_error = f"自愈改写后场景文件验收失败: {e}"
                    # 同属场景文件结构验收阶段 → 格式类（design D3 按失败
                    # 发生阶段判定；该读点文件已过首载拯救/校验，一般仅
                    # 自愈改写引入的形状损伤会走到这里）。OSError 类属内容
                    # 缺失，不置格式类（code-review item e80953f17bdc，口径
                    # 同首载读点）。
                    if isinstance(e, ValueError):
                        self.__dict__.setdefault("_replan_error_format_class", {})[spec_name] = True
                # 空集独立拒绝（code-review item cc5036090a52）：同首载点，
                # 自愈改写后重读得空集（0 场景）同样 MUST NOT 进引擎执行。
                if env_error is None and isinstance(scenarios, list) and not scenarios:
                    env_error = (
                        "自愈改写后场景文件为空集（0 场景）— 拒绝以空集进入阶段2 执行"
                    )

        if env_error is None:
            # ── 场景静态缺陷扫描（add-scenario-defect-triage-gate D3）──
            # 在场景集冻结完成后、执行前调用：findings 只作情报落盘
            # （scenario_static_findings.json）+ judge prompt 定向注入，
            # fail-open——任何异常记 WARNING，不阻断验证执行。
            self._run_scenario_static_check(spec_name)

            # ── 修复轮重验场景集裁剪（add-verify-lane-throughput 4.2）──
            # 失败∪受影响∪前置链照跑，其余采信缓存判定；任一前提不满足
            # 即原样全量（fail-open，绝不因裁剪产生新增打回）。
            if skip_prune:
                # fastlane 子集重验（subset_reverify）显式绕过缓存逻辑（模块
                # docstring 不变量）：子集场景集原样作为本轮执行集，不消费
                # verdict 缓存——代码修复不改 package.json → 构建指纹不变，
                # 未触达文件的并入下游场景会被上轮 PASS 缓存采信免跑，修复
                # 波及回归漏验。
                executed_scenarios, cached_results, prune_note = scenarios, {}, (
                    "fastlane 子集重验：显式跳过缓存裁剪，子集全量执行"
                )
            else:
                executed_scenarios, cached_results, prune_note = self._prune_rescan_scenarios(
                    spec_name, scenarios
                )
            self._context.logger.info("pm_engine", f"[阶段2] {prune_note} '{spec_name}'")

            if not executed_scenarios and cached_results:
                # ── 零执行全缓存采信（add-verify-lane-throughput 4.2）──
                # 裁剪后执行集为空（上轮已全 pass 的收敛态）：不构造引擎、
                # 不启动浏览器，直接以全缓存条目合成全量报告（执行 0 + 采信 N）。
                self._context.logger.info(
                    "pm_engine",
                    f"[阶段2] 裁剪后零执行（全缓存采信 {len(cached_results)} 场景）"
                    f"'{spec_name}' — 跳过引擎直接合成报告",
                )
                empty_report = {
                    "spec": spec_name,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "effective_parallel": self._context.config_reader(
                        "verify.max_parallel", 5
                    ),
                    "summary": {"total": 0, "passed": 0, "warnings": 0,
                                "failed": 0, "errors": 0, "blocked_env": 0},
                    "scenarios": [],
                }
                report = self._merge_cached_scenario_results(
                    spec_name, empty_report, scenarios, cached_results
                )
                return None, report, app_reachable, reach_note, False

            # 场景执行根决策（evo-scenario-exec-tree-isolation 1.1/1.2 单点）：
            # ① serving worktree 轮：沿用既有语义（CLI 步骤缺省 cwd 落验证树，
            #    seed 写入落验证树而非主树）。
            # ② 无 serving worktree 且执行集含 pytest/cli 类场景：创建一次性
            #    快照 worktree 作为执行根（基线=主树 HEAD 干净基线，主树 WIP
            #    不入快照、不 stash 主树现场），快照内产物准备走 serving 同一
            #    provision+prepare 路径，执行后 finally 清理；快照不可行回退
            #    主树并留痕（reason 见执行根日志与 report.exec_root）。
            # ③ 其余（纯 web/api 集、快照回退或配置关闭）：主树执行——执行窗
            #    登记在飞信号（2.1 合回互斥消费）；serving/snapshot 轮主树
            #    不被读取，不登记（不阻塞合回）。
            # 三缝共用本决策点（1.2）：scenario-repaired 重入、排程重验
            # （escalation._reverify_timers 到期重派）、unfreeze 重验全部汇流
            # 回 _run_three_stage_verification → 本阶段2；生产侧 VerifyEngine
            # 构造点唯一（tests 单源 AST 守卫固化），无并行决策点。
            scenario_root = None
            # ── fastlane 受理重验执行根（evo-fix-fastlane-reverify-repair-visibility
            # 1.1/1.3）──本轮受理上下文在册（受理段写入：本轮存在已受理修复＝
            # fastlane 台账 status=fixed 事实随上下文携带）且修复 worktree 存活
            # 时，执行根优先指向修复分支构建实例：serving 条目由受理段
            # （fastlane._ensure_repair_branch_serving）注册到同一
            # ``_contract_static_servers`` 缓存——下方既有 serving-worktree 分支
            # 原样承接，不新建实例体系。修复条目带 ``fastlane_repair`` 印记：
            # 目录失活（外部清扫竞窗）时不收编死路径，落空走既有决策，1.3
            # 空转对账在失败面兜底；exec_root_saw_repair 印记供空转对账判定
            # 「本轮执行根是否实际包含修复」。
            _repair_ctx_cache = self.__dict__.get("_fastlane_repair_context", {})
            _repair_ctx = (
                _repair_ctx_cache.get(spec_name)
                if isinstance(_repair_ctx_cache, dict) else None
            )
            _sv_cache = self.__dict__.get("_contract_static_servers", {})
            _sv_entry = _sv_cache.get(spec_name)
            if (
                isinstance(_sv_entry, dict)
                and _sv_entry.get("fastlane_repair")
                and isinstance(_repair_ctx, dict)
            ):
                _rp_wt = _sv_entry.get("wt_path")
                if _rp_wt and Path(_rp_wt).is_dir():
                    scenario_root = Path(_rp_wt)
                    _repair_ctx["exec_root_saw_repair"] = True
                else:
                    self._context.logger.warning(
                        "pm_engine",
                        f"受理重验修复 worktree 失活（不收编死路径，执行根落回"
                        f"既有决策，空转对账兜底）'{spec_name}': {_rp_wt}",
                    )
            elif isinstance(_sv_entry, dict):
                _wt_path = _sv_entry.get("wt_path")
                if _wt_path:
                    scenario_root = Path(_wt_path)
            snapshot_ctx = None
            exec_root_kind = "serving-worktree" if scenario_root is not None else "main-tree"
            if scenario_root is None and exec_set_needs_exec_tree_isolation(executed_scenarios):
                snapshot_ctx = create_exec_snapshot_worktree(self, spec_name)
                if snapshot_ctx.get("root") is not None:
                    scenario_root = snapshot_ctx["root"]
                    exec_root_kind = "snapshot"
                    # 1.4：快照基线改从修复分支 tip 切（受理上下文在册且
                    # create_exec_snapshot_worktree 实际采用）＝执行根含修复，
                    # 与 serving 形态同口径登记空转对账印记。
                    if (
                        snapshot_ctx.get("repair_baseline")
                        and isinstance(_repair_ctx, dict)
                    ):
                        _repair_ctx["exec_root_saw_repair"] = True
                else:
                    exec_root_kind = "main-tree"
            if exec_root_kind == "snapshot":
                self._context.logger.info(
                    "pm_engine",
                    f"{VERIFY_EXEC_START_MARKER} snapshot '{spec_name}' ← "
                    f"{snapshot_ctx['root']} (worktree add "
                    f"{snapshot_ctx.get('add_seconds', 0)}s, provision "
                    f"{snapshot_ctx.get('provision_seconds', 0)}s, prepare "
                    f"{snapshot_ctx.get('prepare_seconds', 0)}s)",
                )
            elif exec_root_kind == "main-tree":
                _fallback = (snapshot_ctx or {}).get("reason") if snapshot_ctx else ""
                _why = f"（{_fallback}）" if _fallback else "（纯 web/api 集或快照不适用，不隔离）"
                self._context.logger.info(
                    "pm_engine",
                    f"{VERIFY_EXEC_START_MARKER} main-tree '{spec_name}'{_why}",
                )
            else:
                _rp_note = (
                    "（fastlane 受理重验：执行根=修复分支实例）"
                    if isinstance(_sv_entry, dict) and _sv_entry.get("fastlane_repair")
                    else ""
                )
                self._context.logger.info(
                    "pm_engine",
                    f"{VERIFY_EXEC_START_MARKER} serving-worktree '{spec_name}'{_rp_note}",
                )
            try:
                engine = VerifyEngine(
                    spec_name,
                    self._context.project_root,
                    self._context.logger,
                    self._pm.config,
                    scenario_root=scenario_root,
                )
                # add-verify-parallel-backoff / design D1（读端）：spec attrs 的
                # `_verify_parallel_override` 非空时覆盖 max_parallel 配置值——
                # 该字段仅由 inconclusive 重验链路（连续 blocked-env 降档）写入、
                # 健康轮自动复位，构造签名不变，既有测试兼容。降档来源标记随
                # 引擎启动日志与 report 顶层 effective_parallel 透出（D3）。
                _parallel_override = _safe_read_entry(self, spec_name, where="_execute_stage2").get(
                    "_verify_parallel_override"
                )
                if _parallel_override is not None:
                    try:
                        # bool 是 int 子类，int(False)=0 / int(True)=1 不抛异常
                        # 会静默把并行度映射成 0/1——显式路由进下方 WARNING 兜底，
                        # 兑现注释「不把布尔语义映射为特定并行度」的宣称
                        # （code-review item ca54c13920a4）。
                        if isinstance(_parallel_override, bool):
                            raise TypeError("布尔值不映射为特定并行度")
                        engine.max_parallel = int(_parallel_override)
                        engine._parallel_override_active = True
                    except (TypeError, ValueError):
                        # evo-fix-verify-parallel-override-type 2.2：留痕补字段来源
                        # ——值取自 spec attrs（read_one 条目），repr 不退化
                        # （写侧守卫＋parse 归一后正常轮到不了这里，仅兜锁外内存
                        # 写等旁路坏值；不把布尔语义映射为特定并行度）。
                        self._context.logger.warning(
                            "pm_engine",
                            f"降档并行度解析失败 '{spec_name}' "
                            f"(_verify_parallel_override={_parallel_override!r}，"
                            f"取自 spec attrs)，沿用配置并行度",
                        )
                # 契约统一供给 base_url（design verify-runner-engine base_url 统一供给）：
                # 取代「从候选场景 navigate 步骤文本正则考古」——serve 流程已知
                # 实例地址，直接分发各 Runner（web/api URL origin 改写依据、
                # 环境门探针定位依据）。无实例形态（纯 cli）为空串无害空操作。
                engine.base_url = self._current_instance_base_url(spec_name)
                # ── serving dist 新鲜度探针（serving-dist-freshness-probe 2.2）──
                # 场景开跑前执行一次（场景间不重复）：判滞后先自动重建（构建契约
                # 与 merge-back 同源）；重建失败 MUST NOT 以陈旧 dist 静默开跑——
                # 合成全批 blocked-env 报告，该轮按环境性失联语义走既有
                # blocked-env/inconclusive 路径处置（重验轮探针先行，重建成功即
                # 真实复跑；穷尽走 B7 升级通道），供豁免握手与 admin 升级链消费。
                probe_err = self._probe_dist_freshness(spec_name)
                if probe_err:
                    block_report = self._dist_probe_block_report(
                        spec_name, executed_scenarios, probe_err
                    )
                    return None, block_report, app_reachable, reach_note, False
                # ── 主树执行轮在飞登记（evo-scenario-exec-tree-isolation 2.1）──
                # 仅 main-tree 轮登记（serving/snapshot 轮主树不被读取）；
                # 收尾 finally 必清——任何退出形态（含异常）都不残留悬挂登记。
                if exec_root_kind == "main-tree":
                    mark_verification_inflight(self._context.project_root, spec_name)
                try:
                    # admin 修 2026-12-04（docs-sync-gates 场景争议处置）：入参
                    # 统一 dict 形态——并发验证轮的模块热重载（
                    # _reload_verify_engine_modules，每轮入口执行）会在 A 轮
                    # 「阶段1 加载场景」与「阶段2 执行」之间被 B 轮入口再次
                    # 执行，A 轮持有的 TestScenario 实例即成旧类对象，本函数
                    # 体内 import 的（reload 后）engine.run 规范化循环
                    # isinstance 全失配 → 全部走「跳过非场景对象」→ 零场景
                    # env 假失败（docs-sync-gates 16:15:00 实证：加载 16:13:31
                    # 与执行 16:15:00 之间被 add-chain 轮 reload 16:14:19 插入）。
                    # dict 是跨身份稳定交换形态，引擎对 dict 有设计内完备解析
                    # 路径（from_dict + 验收错误通道），且 from_dict 在 reload
                    # 后类内构造，入口之后全程同身份。reload 锁仅串行化
                    # reload 与 reload，不覆盖本窗口（锁定义处「窄竞窗」注释
                    # 的实际影响面修正）。
                    report = asyncio.run(engine.run(
                        [s.to_dict() if hasattr(s, "to_dict") else s
                         for s in executed_scenarios]
                    ))
                finally:
                    if exec_root_kind == "main-tree":
                        clear_verification_inflight(self._context.project_root, spec_name)
                    # 执行根收尾边沿（2.1 日志边沿兜底探测的 DONE 侧）：任何
                    # 退出形态都落笔，防悬挂启动边沿被误判为仍在飞。
                    self._context.logger.info(
                        "pm_engine",
                        f"{VERIFY_EXEC_DONE_MARKER} {exec_root_kind} '{spec_name}'",
                    )
                # 执行根留痕随报告透出（审计面：隔离语义是否生效可从 report
                # 直接核，不必考古日志）。
                if isinstance(report, dict):
                    report.setdefault(
                        "exec_root",
                        {
                            "kind": exec_root_kind,
                            "path": str(scenario_root)
                            if scenario_root is not None
                            else str(self._context.project_root),
                        },
                    )
                # code-review item ade37392bad2：与上方 exec_root 写入守卫
                # 对齐——report 非 dict（引擎异常形态/测试替身）不在此处
                # AttributeError 穿透；此处仅对 dict 取 env_error 键，报告形状
                # 守卫由调用方 _run_three_stage_verification_body 在进入阶段2
                # 门禁前接管（非 dict 且无 env_error → env_error 温和收口通道，
                # code-review item f1f5f12a9e70），MUST NOT 把非 dict 直接交给
                # _run_stage2_gates 的 summary 取数。
                env_error = (
                    report.get("env_error") if isinstance(report, dict) else None
                )
                if env_error is None and cached_results:
                    # 裁剪生效：合成「执行结果+缓存采信」全量报告并覆写
                    # report.json（engine.run 只写了子集）。env 轮不合成——
                    # 环境错误轮走 replan/降级链，子集报告足以承载。
                    # 4.3：合成链任何异常 → 沿用引擎子集报告（fail-open），
                    # 缓存消费全链零新增打回（judge 按子集照常裁决）。
                    try:
                        report = self._merge_cached_scenario_results(
                            spec_name, report, scenarios, cached_results
                        )
                    except Exception as e:  # noqa: BLE001
                        self._context.logger.warning(
                            "pm_engine",
                            f"裁剪合成全量报告异常（沿用子集报告）'{spec_name}': "
                            f"{type(e).__name__}: {e}",
                        )
            finally:
                # 一次性快照执行根清理（1.1）：任何退出形态（probe 早退/
                # 引擎异常/正常收尾）都回收，防 .fenix/verify-snapshot/ 与
                # .git/worktrees 元数据累积。主树/serving 轮 ctx 为空幂等。
                release_exec_snapshot_worktree(snapshot_ctx, self._context.logger)

        return env_error, report, app_reachable, reach_note, False

    # ── B4: 阶段2 门禁 + 全绿快道（等价搬移）──────────────────────────
    # D1 B4 段落：汇总日志 / 不可达门禁 / 失联门禁 / 同因哨 / 全绿快道。
    # 返回 (fail_count, judge_result, aborted)：aborted=True 表示门禁触发，
    # 调用者 MUST return 终止流水线；judge_result 非 None 为快道合成结果，
    # None 表示未命中快道、需真实派发 judge。
    def _run_stage2_gates(self, spec_name: str, report, app_reachable: bool,
                          reach_note: str, user_blocked: bool = False) -> tuple:
        """阶段2 门禁链 + 全绿快道（等价搬移自 _run_three_stage_verification B4）。

        汇总日志 → 不可达门禁 → 环境性失联门禁 → 全场景同因哨 → 全绿快道。
        任一门禁触发即 (_, None, True) 返回，调用者 MUST return。
        user_blocked：阶段2.5 可达性自愈的「需用户参与」预留判定位（与
        _execute_stage2 fail-fast 同源，code-review item ad95fc9cdbdd）；
        True 时应用不可达门禁不自动判 blocked。
        """
        # ── 源码锚位失败稳态复跑甄别（evo-scenario-exec-tree-isolation 3.1）──
        # 阶段2 聚合点（design「[阶段2] 完成」一带）：门禁消费 summary 之前
        # 先做瞬态甄别——锚位类假失败复跑通过即转 pass，不进 failed 计数，
        # 不驱动 judge 重跑（fix 预算不因假失败空烧）；仍败保持真实失败。
        # 一次为限由函数内 anchor_transient_reruns 重复聚合防御保证。
        report = rerun_anchor_transient_failures(self._context, spec_name, report)
        # ── 锚位瞬态改判落盘（code-review item ddb2a32165db）──
        # 上一步只改内存报告，而裁决证据门（_verify_verdict_evidence）、洗白
        # 门与 judge 均按盘上 report.json 校验：不落盘时「全部失败属锚位瞬态
        # → fail_count=0 → 全绿快道机械 verified」后证据门读盘必不合规（judge
        # 被迫空跑一轮，docstring 要避免的 fix 预算空烧照旧发生）；混有真实
        # 失败时 judge 也会按盘上失败态给瞬态场景误分类（可能派生伪 fix）。
        # 改判发生（存在 transient 留痕）即把内存报告（含 anchor_steady_rerun
        # 断言留痕与 summary 调整，逐一对照 rerun_anchor_transient_failures 的
        # 内存改判逻辑）经 save_report 原子写回盘上，使采纳链与改判后状态
        # 一致。写失败保守回落：_anchor_persist_ok=False → 不触发全绿快道，
        # judge 按盘上失败原态正常分类，绝不带「内存已改判、盘上仍失败」的
        # 分裂形态进快道。
        _anchor_persist_ok = True
        if isinstance(report, dict) and any(
            isinstance(e, dict) and e.get("outcome") == "transient"
            for e in (report.get("anchor_transient_reruns") or [])
        ):
            try:
                from core.verdict_check import save_report

                save_report(self._context.project_root, spec_name, report)
            except Exception as e:  # noqa: BLE001 — 写失败保守回落走常规 judge
                _anchor_persist_ok = False
                self._context.logger.warning(
                    "pm_engine",
                    f"[阶段2] 锚位瞬态改判落盘失败 '{spec_name}' — 盘上保持失败"
                    f"原态，本轮不触发全绿快道（保守走常规 judge）: "
                    f"{type(e).__name__}: {e}",
                )
        # code-review item e12b871aced5：summary 形状防御——三个 report 来源
        # （engine.run / 裁剪合成 / dist 探针块报告）正常均含 summary 全键，
        # 改 .get 取值只兜上游报告结构演进/测试替身注入精简 report 的退化
        # 形态（缺键按 0 计，不再 KeyError 沿主流程穿透）；正常路径数值不变。
        summary = report.get("summary") or {}

        def _summary_int(key: str) -> int:
            # 同源 int 容错（code-review item 33ad34a0745f，口径对齐
            # infra_classify._detect_uniform_verify_failure 与 judge_gate.
            # _all_green_fast_path 的 73f3b554171b 防御）：脏值（报告结构演进/
            # 测试替身注入字符串）按 0 计不入加总，下方不可达门禁比较与快道
            # 分档校验消费同一归一值——不再出现字符串拼接（"2"+"1"→"21"）
            # 致门禁比较失真。
            try:
                return int(summary.get(key, 0) or 0)
            except (TypeError, ValueError, OverflowError):
                return 0

        fail_count = _summary_int("failed") + _summary_int("errors")
        self._context.logger.info(
            "pm_engine",
            f"[阶段2] 完成: {summary.get('total', 0)}场景, "
            f"{summary.get('passed', 0)}通过, "
            f"{summary.get('warnings', 0)}警告, "
            f"{fail_count}失败",
        )

        # ── 阶段2 验证门禁：应用不可达且场景全失败时不判定 verified ──
        # 最终用户验证为必选项：若自愈后应用仍不可达、0 场景通过，则本次验证
        # 并未真正触达最终用户可见功能，不得静默判定 verified/done；将问题与
        # 已尝试的解决方案写入 error 暴露（而非 "0通过/31失败" 却标完成）。
        if (
            not app_reachable
            and _summary_int("passed") == 0
            and fail_count == _summary_int("total")
        ):
            # 「需用户参与」型不可达让位（code-review item ad95fc9cdbdd）：
            # user_blocked 预留判定位与阶段2.5 fail-fast 处（_execute_stage2
            # 「需用户参与（收验证码/登录）」守卫）共享——该型不可达将来实现后
            # 同样不得被本门禁自动判 blocked：DEBUG 留痕后跳过升级，交由下方
            # 环境性失联门禁/同因哨与 judge 按报告处置。当前 user_blocked 恒
            # False，此分支不触发（埋线对齐）。
            if user_blocked:
                self._context.logger.debug(
                    "pm_engine",
                    f"验证门禁: '{spec_name}' 应用不可达但属用户参与型"
                    f"（user_blocked）— 不自动判 blocked，跳过本门禁: {reach_note}",
                )
            else:
                # ── 纵深防御写点（code-review item eceab97ec436）：当前主流程
                # 不可达——唯一调用点 _run_three_stage_verification 的
                # app_reachable 实参来自 _execute_stage2，其 fail-fast 段
                # （「not app_reachable and not user_blocked」→ aborted=True）
                # 已把该组合短路，能到达本门禁的 not app_reachable 必伴随
                # user_blocked=True（走上方让位分支）。保留本写点作 fail-fast
                # 条件将来放宽时的兜底；注意其升级语义与 fail-fast 车道已分叉
                # （不走 infra-retry 限次决议、写伪 tester_run 标记），启用前
                # 应先对齐口径。写点带前置状态复核（见下）——本写点与其他
                # 兄弟写点同款，非 testing 时 DEBUG 丢弃不落盘。
                # 写点前状态复核（code-review item 85d75403eb94，与全文件兄弟
                # 写点同口径收敛于 _discard_if_not_testing）：防复核链与写盘
                # 之间窗口内 spec 被人工复位/冻结接管/并发 attempt 接管后在
                # 漂移态上覆写 error 与伪 tester_run 标记——非 testing 时
                # DEBUG 丢弃并结束本轮（aborted=True → 调用者 MUST return，
                # 不再派发 judge）。
                if _discard_if_not_testing(self, spec_name, None, "stage2-unreachable"):
                    return fail_count, None, True
                # 返回值核对（code-review item 7e433a6e00e7，对齐同文件
                # 0e6e822b6a92/4c676401654b 写点惯例）：False = 条目缺失/
                # 原子写失败。
                if not self._context.state_machine.update_spec(
                    spec_name,
                    {
                        # 伪标记非真实 run_id（消费方豁免口径见常量定义处）。
                        "tester_run": TESTER_RUN_BLOCKED_APP_UNREACHABLE,
                        "error": f"验证无法执行（最终用户验证未完成）: {reach_note or '应用不可达'}",
                    },
                ):
                    # 写盘失败对账：error/tester_run 未落盘（升级告警通道
                    # _escalate_env_blocked 不受写盘成败影响照发）。
                    self._context.logger.warning(
                        "pm_engine",
                        f"验证门禁不可达写盘失败：update_spec 返回 False"
                        f"（条目缺失/原子写失败）'{spec_name}' — error/"
                        f"tester_run 未落盘，升级告警通道照发",
                    )
                self._context.logger.error(
                    "pm_engine",
                    f"验证门禁: '{spec_name}' 应用不可达，未判定 verified — {reach_note}",
                )
                # 死端修复（admin 2026-09-07，notes-standalone-sync 卡 testing 事故）：
                # 此前的裸 return 使 spec 永久滞留 testing——blocked:app-unreachable
                # 标记全库无消费者，且冻结场景集路径（scenario-reuse-on-reenter）
                # 不会重新出题，BLOCKER CHECK 的 auto-recovery 只会原样重验并再次
                # 撞门禁，形成每 stuck_threshold 一次的无效静默重试循环。按冻结
                # 复用路径同款语义升级：blocked + 自动呼叫 Administrator 处置验证
                # 基建（场景 URL/serve 配置属 admin 职权，planner 无法自愈）。
                self._escalate_env_blocked(
                    spec_name,
                    [
                        f"应用不可达，验证无法执行（冻结场景集下自动重验无效，需 admin "
                        f"修正场景 URL/serve 配置）: {(reach_note or '应用不可达')[:200]}"
                    ],
                    title="验证环境阻塞",
                )
                return fail_count, None, True

        # ── 阶段2.6 环境性失联门禁（verify-environment-sanity-gate / design D2）──
        # 全批 blocked-env → inconclusive：回 testing 重派新 attempt，不判 bug-found、
        # 不产生 repeated_failures 信号。阻断后直接 return（跳过 judge / 终态判定）。
        if self._handle_env_blocked_inconclusive(spec_name, report):
            return fail_count, None, True

        # ── 阶段2.7 全场景同因失败哨（2026-08-28）──
        # pass=0 且全部失败场景错误签名一致 → 疑环境/场景问题，呼叫 admin 介入
        # 判断；不判 bug-found、不派生 fix；连续 3 轮同因自动 blocked。
        if self._detect_uniform_verify_failure(spec_name, report):
            return fail_count, None, True

        # ── 阶段3 快道：全绿机械 verified（judge 效率治理 2026-09-06）──
        # 0 失败且 0 警告时 judge 无信息增量（无分类对象；洗白门禁仅在
        # 「0 通过或 env 失败」可触发，全绿恒无违规）——跳过 LLM 裁决
        # （常态 15-50 分钟），合成结果文件后走与 judge 完全同源的采纳
        # 尾段（进度核对/报告闸门/洗白门禁/transition）。tester_run 记
        # mechanical-all-green 留痕。
        # 锚位改判落盘失败时保守回落（code-review item ddb2a32165db）：不触发
        # 快道——_all_green_fast_path 返回 None 的既有语义即「存在失败/警告，
        # 走常规 judge」，judge 按盘上失败原态正常分类。
        judge_result = (
            self._all_green_fast_path(spec_name, report, fail_count)
            if _anchor_persist_ok
            else None
        )
        return fail_count, judge_result, False

    # ── agent run 失败三让位单源（code-review item 04f7f14b2b54）──────
    # 首次派发（下方 _dispatch_judge_or_reuse）与裁决复读重派（fail-closed
    # 重派段）的 frozen_terminated / cancelled / provider 熔断三让位分支此前
    # 近乎逐行复制、仅日志措辞不同，靠注释约束同源易漂移——判定口径与写字段
    # 集合收敛本助手单点维护，调用点只保留各自差异化的日志文案。
    def _yield_on_agent_failure(self, spec_name: str, result) -> tuple:
        """judge/planner run 失败三让位（frozen/cancelled/provider 熔断）单源。

        返回 (让位原因, 写入 spec 的 error 文本)：原因 ∈ {"frozen_terminated",
        "cancelled", "provider_circuit"}；(None, "") 表示非让位类失败，调用点
        按各自车道语义处置（首次派发 raise → legacy 降级；重派路径写 blocked
        留痕）。

        判定口径：frozen_terminated/cancelled 用 ``is True``（防 MagicMock
        替身自动生成 truthy 属性误判让位，生产结果为显式 bool）；熔断按
        PROVIDER_CIRCUIT_ERROR_MARKER 子串匹配（与 FROZEN_TERMINATED_ERROR_PREFIX
        同一约定，防措辞漂移使匹配静默失效）。

        写字段集合（与让位语义「不写 blocked、不发告警」兼容；cancelled/
        provider_circuit 两分支写盘前经 _discard_if_not_testing 状态复核——
        与 legacy.py 同款：spec 已漂移出 testing 时 DEBUG 丢弃不落盘、静默
        让位，仍返回让位原因走调用方静默退出路径，不误 raise 进 legacy 降级）：
        - frozen_terminated → mark_frozen_hold（补 hold 标记：不落 _frozen_hold
          则解冻后 unfreeze_spec 的续做判定 _resolve_preserved_branch →
          _recovery_resume 不触发，重派侧 code-review item b7f86878b739；
          mark_frozen_hold 不改 status、不清锚点，保持原状）；
        - cancelled → error + _cancelled_hold 持久标记（fix-cancel-holdstate-
          recovery D1：只留 testing 原状不落标记，恢复链路 event_bus 派发早退 /
          admin_monitor 不按取消保持语义处置）；
        - provider_circuit → error + _record_infra_failure（evo-infra-failure-
          budget-exempt R2：熔断属 infra，归因入口前早退点挂预算退款与记账，
          与阶段1 circuit-open 同款；保持 testing 等待下轮重验，不按结构性
          失败处置为 blocked）。
        """
        if getattr(result, "frozen_terminated", False) is True:
            j_err = result.error or ""
            frozen_err = (
                f"judge run 因 spec 冻结被终止（进度已保全，解冻后续做）"
                f"{': ' + j_err if j_err else ''}"
            )
            # 返回值核对（code-review item 2f26de17165d，对齐同函数
            # cancelled/provider_circuit 分支 7e433a6e00e7 与
            # _handle_verdict_evidence_rejection frozen 分支 178cc76313ef
            # 惯例）：False = SPEC 条目缺失，或条目在窗口内已被并发解冻
            # （frozen 已清，防御性放弃写入）——_frozen_hold 未落盘时解冻
            # 后 unfreeze_spec 续做判定（_resolve_preserved_branch）不触发，
            # 恢复链路将按无标记语义处置。
            _frozen_hold_persisted = self._context.state_machine.mark_frozen_hold(
                spec_name, frozen_err
            )
            if not _frozen_hold_persisted:
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' frozen hold 标记写盘放弃："
                    f" mark_frozen_hold 返回 False（SPEC 条目缺失/窗口内"
                    f" 已并发解冻防御性放弃）— _frozen_hold 未落盘，解冻后"
                    f" unfreeze_spec 续做判定（_resolve_preserved_branch）"
                    f" 不触发，恢复链路将按无标记语义处置",
                )
            return "frozen_terminated", frozen_err
        if getattr(result, "cancelled", False) is True:
            c_err = result.error or ""
            cancelled_err = f"run 被人工取消：{c_err}" if c_err else "run 被人工取消"
            # ── 在飞 agent 结果状态复核（与 legacy.py cancelled 分支同款，
            # fix-cancel-holdstate-recovery D1）：run 失败期间 spec 可能已漂移
            # 出 testing（admin 冻结/改态），直接写会把取消 error 覆写到漂移后
            # 状态、并在非 testing 的 spec 上留 _cancelled_hold 幽灵持久标记，
            # 干扰后续 cancel-holdstate recovery 判定。非 testing 静默让位
            # （判据已 DEBUG 留痕）：不落盘，仍返回让位原因。
            if _discard_if_not_testing(self, spec_name, result, "cancelled"):
                return "cancelled", cancelled_err
            # 返回值核对（code-review item 7e433a6e00e7，对齐同文件
            # 0e6e822b6a92/4c676401654b 写点惯例）：False = 条目缺失/
            # 原子写失败——标记未落盘时恢复链路按无标记语义处置。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "error": cancelled_err,
                    # 取消保持持久标记（fix-cancel-holdstate-recovery D1）。
                    "_cancelled_hold": True,
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' 取消 hold 标记写盘失败：update_spec 返回"
                    f" False（条目缺失/原子写失败）— error/_cancelled_hold"
                    f" 未落盘，恢复链路（event_bus 派发早退/admin_monitor"
                    f" 取消保持/unfreeze 续做判定）将按无标记语义处置，"
                    f"spec 保持 testing 原状",
                )
            return "cancelled", cancelled_err
        if PROVIDER_CIRCUIT_ERROR_MARKER in (result.error or ""):
            # ── 在飞 agent 结果状态复核（与 legacy.py infra 分支同款）：
            # 结果应用前 spec 已非 testing → 静默让位不落盘：不覆写漂移后
            # 状态的 error、终态 SPEC 不记 infra 噪音账（附带预算豁免记账
            # 副作用对终态无意义）。判据已 DEBUG 留痕，仍返回让位原因。
            if _discard_if_not_testing(self, spec_name, result, "provider_circuit"):
                return "provider_circuit", result.error
            # 返回值核对（code-review item 7e433a6e00e7，对齐同文件
            # 0e6e822b6a92/4c676401654b 写点惯例）：False = 条目缺失/
            # 原子写失败。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "error": result.error,
                },
            ):
                # 写盘失败对账：error 留痕未落盘（保持 testing 等待重验与
                # infra 记账 _record_infra_failure 均不受写盘成败影响照常）。
                self._context.logger.warning(
                    "pm_engine",
                    f"'{spec_name}' provider 熔断 error 留痕写盘失败："
                    f"update_spec 返回 False（条目缺失/原子写失败）— "
                    f"error 未落盘，保持 testing 等待重验、infra 记账照常",
                )
            # 退款锚点回退 implementer_run（不传 run_id，87cfffac1d3c 契约）：
            # 本分支被 judge 首派/重派与 plan 首派三条车道共用，result 均为
            # attempt run 结果——attempt run id 作锚点会使每个 attempt 各自
            # 退款一次、按实现 run 的幂等去重失效；attempt id 经
            # ledger_run_id 只进失败台账，与 legacy/escalation 合规调用点同口径。
            self._record_infra_failure(
                spec_name,
                result.error,
                ledger_run_id=getattr(result, "run_id", "") or "",
            )
            return "provider_circuit", result.error
        return None, ""

    # ── B5: judge 派发与失败三让位 + D6 二次状态核对（等价搬移）──────
    # D1 B5 段落：_judge_dispatch_gate / judge 失败三让位分支 / D6 二次状态核对。
    # 返回 judge_result（成功）或 None（让位/核对不过，调用者 MUST return）。
    def _dispatch_judge_or_reuse(self, spec_name: str, judge_result) -> object:
        """judge 派发与失败三让位 + D6 二次状态核对（等价搬移自 B5）。

        快道未命中（judge_result None）→ 真实派发 judge（含稳定性复用门）；
        失败三让位（取消 hold-state / circuit 熔断 / 冻结让位）静默退出；
        无让位则 raise RuntimeError（触发外层 legacy 降级，与既有一致）。
        D6：judge run 完成时刻再核 spec 状态，非 testing 静默丢弃。
        """
        if judge_result is None:
            # ── 阶段3: Planner 判定结果 ──
            self._context.logger.info("pm_engine", f"[阶段3] Planner 判定: {spec_name}")
            # ── judge-rerun-stability R1：稳定性复用 + 重跑上限前置守卫 ──
            # 连续两轮 verdict 一致且 spec 戳/report.json 未变 → 复用上次结果
            # 不新起 judge run（叫停 add-web-ui 类 11 次空转重派）；judge run
            # 总数超上限（_MAX_JUDGE_RERUNS=5）→ blocked 转人工裁决。
            gate = self._judge_dispatch_gate(spec_name)
            if gate is False:
                return None  # 硬上限：已 blocked 等待人工裁决
            # None 双重语义（code-review 905f2fcb8def）：放行派发已记账 / report 缺失放行不记账——MUST NOT 据 None 反推已记账，契约见 judge_gate._judge_dispatch_gate docstring。
            if gate is None:
                judge_result = self._pm.agent_runner.run_planner(spec_name, "judge")
            else:
                judge_result = gate  # 稳定性复用合成结果

        if not judge_result.success:
            # ── 失败三让位（判定/写字段单源：_yield_on_agent_failure，与
            # fail-closed 重派路径同口径）── frozen_terminated（spec 级 >
            # run 级，在 cancelled 之前）/ cancelled / provider 熔断的让位
            # 处置（含 hold 标记补写与 infra 记账）见助手；此处仅保留首次
            # 派发车道的日志文案（熔断期不得 raise → legacy 降级 → bug-found
            # → 伪 fix 级联）。
            yield_reason, yield_err = self._yield_on_agent_failure(
                spec_name, judge_result)
            if yield_reason == "frozen_terminated":
                self._context.logger.warning(
                    "pm_engine",
                    f"Planner judge run 因 spec 冻结被终止 — hold-state "
                    f"'{spec_name}'（保持原状）: {yield_err}",
                )
                return None
            if yield_reason == "cancelled":
                self._context.logger.warning(
                    "pm_engine",
                    f"Planner judge run 被人工取消 — hold-state '{spec_name}' "
                    f"(保持 testing): {yield_err}",
                )
                return None
            if yield_reason == "provider_circuit":
                self._context.logger.warning(
                    "pm_engine",
                    f"Provider circuit open — planner judge suppressed for "
                    f"'{spec_name}', holding testing (recovery re-dispatch): "
                    f"{yield_err}",
                )
                return None
            # ── 首轮 frozen 让位分支（fix-verdict-retry-misattribution D4）──
            # judge 首次派发于冻结前、run 在飞期间 spec 被人工冻结、run 完成返回
            # frozen 失败：与 cancelled「保持 testing 只写 error」及 circuit-open
            # 「抑制」同型——INFO 留痕后静默退出，不 raise、不重派、不改状态。
            # 判据与 runner.py 派发门共用导出常量（design D3 文案同源）。
            if (judge_result.error or "").startswith(FROZEN_TERMINATED_ERROR_PREFIX):
                self._context.logger.info(
                    "pm_engine",
                    f"Planner judge run 完成时 spec 已冻结 — 让位退出 '{spec_name}'"
                    f"（在飞 run 结果按 frozen 处置，不重派不改状态）: "
                    f"{judge_result.error}",
                )
                return None
            raise RuntimeError(f"Planner judge 失败: {judge_result.error}")

        # ── 在飞 verify 结果状态判据（fix-daemon-lifecycle-races D6）──
        # judge run 完成时刻再次核对 spec 状态：在飞旧 verify run 完成时若 spec
        # 已被重置（stale-result 防护拨回 implemented / 并发新 attempt 已接管），
        # 结果按 DEBUG 静默丢弃——不走失败迁移、不触发 fallback 重派整轮 verifier
        # （02:13 事故：implemented→verified 被拒后回退转 testing 重派）。
        # 读侧经 _safe_read_entry 降级（code-review item e4fedafff17a）：STATE
        # 读失败按空条目降级 → status ''≠testing → 同口径 DEBUG 丢弃本轮结果，
        # 不让 IO 抖动上抛回滚整轮。
        _apply_status = _safe_read_entry(
            self, spec_name, "judge run 完成时刻 D6 二次状态核对"
        ).get("status", "")
        if _apply_status != "testing":
            self._context.logger.debug(
                "pm_engine",
                f"Stale/foreign verify result discarded for '{spec_name}' "
                f"(run {judge_result.run_id}, current state '{_apply_status}', "
                f"result not yet read, run success) — spec no longer in testing, result dropped",
            )
            return None
        return judge_result

    # ── 并行出题产物消费（add-verify-lane-throughput 1.3）──────────────────

    # 在飞并行出题的有界等待：轮询间隔与超时（配置键
    # verify.parallel_planning_wait_timeout，秒）。超时即取消在飞 run 转串行
    # 重出，杜绝「并行出题 run 与串行重出同时可写 test_scenarios.json」。
    _PARALLEL_PLAN_WAIT_POLL_SECONDS = 5.0
    _PARALLEL_PLAN_WAIT_TIMEOUT_DEFAULT = 900

    def _consume_parallel_plan_product(self, spec_name: str, verify_dir) -> bool:
        """testing 进入时消费并行出题产物（就绪短路 / 损坏回落 / 在飞等待）。

        返回 False 表示并行出题在飞且状态已迁移（人工接管），调用方 MUST
        return 丢弃本流水线；返回 True 表示可继续正常流程（产物有效 → 下方
        冻结复用分支直接命中 = 零出题短路；产物缺失/损坏已隔离 → frozen=None
        走既有串行出题回落通道）。

        判定全部以并行出题状态标记（parallel_plan.json）为准，无标记/已消费
        → 行为与现状一致（frozen 复用或串行出题，零新逻辑）。任何异常
        fail-open 返回 True（回落正常流程，绝不因消费校验故障打断验证轮）。
        fail-open 与单写者不变量的张力（code-review item 2fb4a707ce88）：已
        确认在飞（进入 dispatched 等待）的轮次在 fail-open 前尽力清理（取消
        在飞 run + 隔离半成品 + 标记 discarded，各项自兜异常），清理失败时
        单写者不变量不再保证——WARNING 点名并发写风险；未确认在飞（首读
        标记即异常/产物已就绪）不清理，盲隔离会误删上一轮冻结集或已就绪产物。
        """
        # code-review item 2fb4a707ce88：是否已确认存在在飞并行 run（进入
        # dispatched 等待分支）——fail-open 尽力清理的门槛，避免盲隔离误删
        # 上一轮冻结集/已就绪产物。
        _inflight_observed = False
        try:
            lane = self._context.parallel_plan_lane
            marker = lane.read_marker(spec_name) or {}
            status = marker.get("status")
            if status in (None, "consumed"):
                return True
            if status == "dispatched":
                # ── 在飞：有界等待（spec Scenario「testing 进入时并行出题仍在飞」）──
                _inflight_observed = True
                deadline = time.monotonic() + self._parallel_plan_wait_timeout()
                prefix = f"planner-plan-{spec_name}-"
                _liveness_gap_logged = False
                while time.monotonic() < deadline:
                    # 等待期间状态迁移（人工接管）→ 丢弃本流水线（D6 同语义）
                    _wait_status = (
                        self._context.state_machine.read_one(spec_name) or {}
                    ).get("status")
                    if _wait_status != "testing":
                        self._context.logger.debug(
                            "pm_engine",
                            f"Parallel plan wait aborted for '{spec_name}' "
                            f"(current state '{_wait_status}') — spec no longer "
                            f"in testing, pipeline dropped",
                        )
                        return False
                    # 标记重读前置（code-review item 7eb06bcdfd58）：产物就绪
                    # （status != dispatched，如 completed）即短路退出等待循环，
                    # 无论存活探测是否可用——下方 hasattr 缺失分支旧实现直接
                    # sleep+continue 跳过标记重读，run 已正常写出产物仍空转到
                    # 超时出口才兜底消费（缺省 900 秒/轮固定白等）。
                    marker = lane.read_marker(spec_name) or {}
                    status = marker.get("status")
                    if status != "dispatched":
                        break
                    # run 已死（daemon 重启丢队列/attempt 收尾未写标记）→ 停等。
                    # 停等前重读一次标记：run 写出 completed 标记与从
                    # 在飞登记表移除之间存在竞窗，沿用上一轮轮询读到的
                    # 陈旧 dispatched 会走超时分支，对刚完成的有效产物执行
                    # stop+quarantine 并触发一次不必要的串行重出。重读后按最新
                    # 状态分流：completed 落下方产物消费分支，仅确仍 dispatched
                    # 才取消并隔离。
                    # code-review item f0aa2cd44923：存活探测落空（runner 桩/
                    # 代差未暴露 is_run_alive）≠ run 已死。旧代码 None or {}
                    # 落空即按存活集为空 break 停等 → 取消在飞 run + 隔离半成品，
                    # 把接线故障误判成 run 死亡。ERROR 留痕（每次等待至多一条）
                    # 后跳过存活分支继续轮询：真 run 正常写出 completed 标记
                    # 仍按产物就绪消费；真死亡/超时由下方超时出口按既有语义
                    # 兜底（取消转串行）。
                    # code-review item 305dcbb105c3：判活改查 AgentRunner 公开
                    # 接口 is_run_alive，不读 _running_agents 私有登记表。
                    if not hasattr(self._pm.agent_runner, "is_run_alive"):
                        if not _liveness_gap_logged:
                            _liveness_gap_logged = True
                            self._context.logger.error(
                                "pm_engine",
                                f"并行出题在飞等待存活探测不可用 '{spec_name}' — "
                                f"agent_runner 未暴露 is_run_alive（接线缺口/桩），"
                                f"跳过「run 已死」判定继续轮询，不取消在飞 run",
                            )
                        time.sleep(self._PARALLEL_PLAN_WAIT_POLL_SECONDS)
                        continue
                    if not self._pm.agent_runner.is_run_alive(prefix):
                        marker = lane.read_marker(spec_name) or {}
                        break
                    time.sleep(self._PARALLEL_PLAN_WAIT_POLL_SECONDS)
                if marker.get("status") == "dispatched":
                    # 超时出口同样重读一次标记（与 run 死亡分支同款防护）：run
                    # 可能在最后一次轮询读取与超时判定之间刚写出 completed 标记，
                    # 按最新状态分流，仅确仍 dispatched 才取消并隔离，否则落下
                    # 走产物消费/回落通道。
                    marker = lane.read_marker(spec_name) or {}
                    if marker.get("status") == "dispatched":
                        # 超时（或 run 死亡未写标记）：取消在飞 run、隔离半成品、
                        # 转串行重出（既有回落通道）。
                        lane.stop(spec_name, "并行出题等待超时，取消后转串行重出")
                        lane.quarantine(
                            spec_name, "testing 等待并行出题超时，半成品隔离"
                        )
                        lane.write_marker(
                            spec_name,
                            {"status": "discarded", "reason": "wait_timeout"},
                        )
                        self._context.logger.warning(
                            "pm_engine",
                            f"并行出题等待超时 '{spec_name}' — 已取消在飞 run 并"
                            f"隔离半成品，转串行重出",
                        )
                        return True
                status = marker.get("status")
            if status == "completed":
                # ── 产物就绪：过既有校验（可解析 + load_scenarios 验收）→ 短路 ──
                # code-review item 8ede379f5ede：本分支消费校验的异常 MUST NOT
                # 落外层 fail-open——进入过 dispatched 等待的轮次此时
                # _inflight_observed 仍为 True，外层兜底会执行「取消在飞 run +
                # 隔离 + consume_error 标记」清理语义，把已就绪有效产物误隔离
                # 后转串行重出且 marker reason 掩盖真实原因（如竞窗下产物文件
                # 被删时 load_scenarios 只捕 ValueError，OSError 会穿透）。
                # 局部捕获按产物校验失败走下方既有 quarantine+串行回落通道，
                # 留真实 reason。_preflight_contract_serve_sync 全程 fail-open
                # 自兜异常，无逃逸路径，不另加守卫。
                try:
                    ok, reason = self._validate_parallel_product(
                        spec_name, verify_dir
                    )
                except Exception as e:  # noqa: BLE001 — 按校验失败回落，不走外层在飞清理
                    ok, reason = (
                        False,
                        f"产物校验异常: {type(e).__name__}: {str(e)[:180]}",
                    )
                if ok:
                    # ── 出题产物验收点前置校验（evo-verify-contract-serve-sync-precheck 1.2）──
                    # 并行产物过既有验收（可解析 + load_scenarios）即按产物 kind 集
                    # 预检契约 serve/ready 段位：命中出单条 info 一次性信号（沉淀不
                    # 召唤，携定向补段情报）。并行产物可能在 implementing 期就已在盘
                    # ——实现期即可安排补段。不阻断消费短路、不触发 replan；下方
                    # 消费前统一挂点（_run_contract_static_check）仍为最后防线。
                    self._preflight_contract_serve_sync(spec_name)
                    lane.write_marker(
                        spec_name, {"status": "consumed", "consumed_scenarios": reason}
                    )
                    self._context.logger.info(
                        "pm_engine",
                        f"[阶段1] 并行出题产物就绪，短路出题直接进场景执行 "
                        f"'{spec_name}'（{reason} 个场景）",
                    )
                    return True
                # 损坏/契约不匹配：隔离坏产物 + 串行重出（既有回落通道，
                # 场景 Scenario「并行产物损坏回落串行出题」）
                lane.quarantine(spec_name, f"产物校验不过: {reason}")
                lane.write_marker(
                    spec_name, {"status": "discarded", "reason": str(reason)[:200]}
                )
                self._context.logger.warning(
                    "pm_engine",
                    f"并行出题产物校验不过 '{spec_name}' — 已隔离并转串行重出: "
                    f"{reason}",
                )
                return True
            # failed / cancelled / frozen / discarded：产物已被车道隔离，走串行
            self._context.logger.info(
                "pm_engine",
                f"并行出题未产出可用场景 '{spec_name}'（status={status}）— "
                f"按既有串行出题路径执行",
            )
            return True
        except Exception as e:  # fail-open：消费校验异常不阻断验证轮
            # code-review item 2fb4a707ce88：异常若发生在 dispatched 等待/取消/
            # 隔离中途，直接回落串行重出会让未被取消的在飞 run 与串行 planner
            # 并发写同一 test_scenarios.json。此处尽力清理（stop 取消在飞 run +
            # 隔离半成品 + 标记 discarded，各项自兜异常，清理失败不阻断回落）；
            # lane 变量在 _inflight_observed 为真时必已绑定（进入 dispatched
            # 分支以 read_marker 成功为前提），无 NameError 风险。
            if _inflight_observed:
                for _cleanup in (
                    lambda: lane.stop(spec_name, "并行出题消费异常，尽力取消在飞 run"),
                    lambda: lane.quarantine(
                        spec_name, "并行出题消费异常，半成品尽力隔离"
                    ),
                    lambda: lane.write_marker(
                        spec_name, {"status": "discarded", "reason": "consume_error"}
                    ),
                ):
                    try:
                        _cleanup()
                    except Exception:  # noqa: BLE001 — 清理自身失败不阻断 fail-open
                        pass
            self._context.logger.warning(
                "pm_engine",
                f"并行出题产物消费异常 '{spec_name}'（回落正常流程"
                + (
                    "，尽力清理已执行，若清理失败则在飞 run 未取消，"
                    "串行重出存在并发写 test_scenarios.json 风险"
                    if _inflight_observed
                    else "，未确认在飞 run，若实际在飞则存在并发写 "
                    "test_scenarios.json 风险"
                )
                + f"）: {type(e).__name__}: {e}",
            )
            return True

    def _parallel_plan_wait_timeout(self) -> float:
        raw = self._context.config_reader(
            "verify.parallel_planning_wait_timeout",
            self._PARALLEL_PLAN_WAIT_TIMEOUT_DEFAULT,
        )
        try:
            v = float(raw)
        except (TypeError, ValueError, OverflowError):
            # OverflowError：巨型整数（YAML/JSON 合法 int）超出 float 表示
            # 范围，按缺省回退而非穿出（对齐 hook_engine timeout 归一的同
            # 字段捕获口径）。
            return float(self._PARALLEL_PLAN_WAIT_TIMEOUT_DEFAULT)
        # 非有限值守卫：YAML .inf、字符串 "inf"、溢出字面量 1e400 经 float()
        # 变 ±inf，放行会使 _consume_parallel_plan_product 的 deadline =
        # time.monotonic() + inf 恒为 inf——在飞并行出题等待永不超时，
        # 「超时即取消转串行重出」的有界等待兜底失效；NaN 一并按缺省回退
        # （对齐 hook_engine 与 config.py 的 .nan/.inf 守卫先例）。
        if not math.isfinite(v):
            return float(self._PARALLEL_PLAN_WAIT_TIMEOUT_DEFAULT)
        return max(0.0, v)

    def _validate_parallel_product(self, spec_name: str, verify_dir) -> tuple:
        """并行产物就绪校验（同一文件、既有校验口径：可解析 + 验收通过）。

        Returns: (True, 场景数) 或 (False, 失败原因)。import 留函数体内（D4：
        scenarios 模块在 _reload_verify_engine_modules reload 清单内）。
        """
        from core.verify_engine.scenarios import load_scenarios

        path = verify_dir / "test_scenarios.json"
        if not path.is_file():
            return False, "产物文件缺失"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
            return False, f"JSON 不可解析: {type(e).__name__}"
        if not isinstance(raw, list):
            return False, f"根节点非数组（{type(raw).__name__}）"
        try:
            scenarios = load_scenarios(path)
        except ValueError as e:
            return False, f"场景验收失败: {str(e)[:200]}"
        return True, len(scenarios)

    def _run_three_stage_verification(self, spec_name: str, _repair_depth: int = 0):
        """三步验证流水线主逻辑（入口包装，code-review item 91a5a6198931）。

        主体在 _run_three_stage_verification_body：其早退 return 十余处，三个按
        spec_name 键控的实例字典侧车（_stage2_scenarios_override /
        _stage2_user_blocked / _replan_error_format_class）此前依赖各早退分支
        逐点手动 pop，已两度漏补（code-review item 88d58ec1565d 补漏）。本包装
        以 try/finally 在唯一出口一次性清位——任何早退/异常路径之后三个侧车
        不再残留该 spec 的键，对不再进入验证轮的 spec 不再随行携带整份场景
        列表侧车常驻进程内存。轮内消费语义零变化：三个侧车在本流程内的全部
        读点（_load_frozen_or_escalate 写入 → _execute_stage2 入口一次性消费、
        _replan_feedback_text 格式类分支读取、B4 门禁 user_blocked 读取）均
        发生在 finally 触发之前；读侧缺省兜底、消费点入口 pop 与散布的防御性
        pop/set 全部保留（与 finally 清位幂等共存）。
        """
        try:
            return self._run_three_stage_verification_body(spec_name, _repair_depth)
        finally:
            self.__dict__.get("_stage2_scenarios_override", {}).pop(spec_name, None)
            self.__dict__.get("_stage2_user_blocked", {}).pop(spec_name, None)
            self.__dict__.get("_replan_error_format_class", {}).pop(spec_name, None)

    def _run_three_stage_verification_body(self, spec_name: str, _repair_depth: int = 0):
        """三步验证流水线主逻辑（主体；早退侧车清位由入口包装 finally 承担）。"""
        # 入口状态判据：非 testing → 丢弃本流水线结果（D6，见 _check_entry_status）
        if not self._check_entry_status(spec_name):
            return

        # 重新加载验证引擎模块（D4：VerifyEngine/load_scenarios 的 import 保持
        # 在运行时函数体内——_execute_stage2 方法体内执行，测试靠
        # patch("core.verify_engine.VerifyEngine") 生效）。
        self._reload_verify_engine_modules()

        # ── 阶段1+2: Planner↔场景验收闭环（2026-08-28）──
        # 场景验收（绝对 navigate URL/完整性）失败 → 写 REPLAN_FEEDBACK.md 退回
        # plan 阶段重新生成，上限 2 次重排；连续失败保持 implemented + error
        # 可见（验收失败属环境/任务书问题，绝非产品缺陷，绝不流转 bug-found）。
        # verify-progress 拼接收敛到 report_gate.verify_progress_dir 单源
        # （code-review item 7ce25c46042b；净化后与引擎写侧同目录），主流程
        # verify_dir / _prune_rescan_scenarios prev_path / scenarios_path 三处
        # 同款替换。
        verify_dir = verify_progress_dir(self, spec_name)
        replan_left = 2
        # 记录初始预算：预算耗尽分支渲染已执行重排次数（彼时 replan_left 恒为 0，
        # 直接插值会恒显示「0 次用尽」，与实际已重排次数不符）。
        initial_replan_budget = replan_left
        replan_feedback = None
        # fix-replan-feedback-injection：上一轮验收错误原文——连续两轮一字不差说明
        # planner 未消费反馈（重跑即纯烧钱），升级为 ERROR 提示人工关注。
        prev_replan_error = None
        report = None
        app_reachable = True
        reach_note = ""
        # ── 并行出题产物消费（add-verify-lane-throughput 1.3）──
        # 先于冻结加载：产物就绪且过既有校验 → 标记 consumed，下方冻结复用
        # 分支直接命中（零出题短路）；产物缺失/损坏 → 已隔离，frozen=None 走
        # 既有串行出题回落通道；并行出题仍在飞 → 有界等待或取消后串行重出，
        # 全程保证任意时刻至多一个 planner-plan run 可写 test_scenarios.json。
        # 返回 False = 等待期间状态已迁移（人工接管），丢弃本流水线。
        if not self._consume_parallel_plan_product(spec_name, verify_dir):
            return

        # ── 契约 serve 一致性门（evo-add-scenario-serve-consistency-preflight 1.2）──
        # 消费前统一挂点，覆盖冻结复用与并行产物两条短路路径：test_scenarios.json
        # 在盘（冻结集或并行产物）即先过契约静态检查再消费，kind 集与契约能力
        # 不匹配时 serve 缺失打回（_write_verify_contract_missing 信号通道 +
        # env 阻塞升级，返回 True → 终止本轮流水线，不触发 planner replan）。
        # 产物未落盘（纯新鲜出题轮）此处零情报放行，主路径挂点在出题验收后。
        if self._run_contract_static_check(spec_name):
            return

        # ── 场景冻结加载 + 损坏升级（见 _load_frozen_or_escalate）──
        frozen, _frozen_aborted = self._load_frozen_or_escalate(spec_name, verify_dir)
        if _frozen_aborted:
            return
        while True:
            if frozen is not None:
                # ── 冻结复用：跳过整段出题，覆盖缺口按计划争议升级 ──
                self._context.logger.info(
                    "pm_engine",
                    f"[阶段1] 场景冻结复用（{len(frozen)} 个场景），跳过重新出题: " f"{spec_name}",
                )
                cov = self._apply_interaction_contract(spec_name)
                if cov is not None and not cov.get("ok"):
                    self._context.logger.error(
                        "pm_engine",
                        f"冻结场景覆盖缺口 '{spec_name}'（修复新增可交互元素？）"
                        f"— 场景变更须 admin 裁决，不自动重排: {cov.get('uncovered')}",
                    )
                    self._escalate_env_blocked(
                        spec_name,
                        [
                            f"冻结场景未覆盖可交互元素: {cov.get('uncovered')}。"
                            "处置选项：① 扩展冻结场景集；② 声明纯展示；"
                            "③ 删除冻结文件批准重新出题。"
                        ],
                        title="场景计划争议",
                    )
                    # 早退前清侧车（code-review item 88d58ec1565d）：本轮到不了
                    # _execute_stage2 消费点，写回失败轮随行携带的整份内存迁移
                    # 集在此 pop，防滞留实例字典至下轮（常驻进程累积）。
                    self.__dict__.get("_stage2_scenarios_override", {}).pop(
                        spec_name, None
                    )
                    return
                # 覆盖完整 → 落入下方阶段2（共享执行段）
            else:
                if replan_feedback is not None:
                    fb = verify_dir / "REPLAN_FEEDBACK.md"
                    try:
                        fb.parent.mkdir(parents=True, exist_ok=True)
                        # 按失败类别生成收尾指引（evo-scenario-product-toplevel-
                        # contract 2.2）：格式类给「最小修复」指引，内容类保留
                        # 「重新输出全部场景」（见 _replan_feedback_text）。
                        # tmp+replace 原子写（与本模块其余回读侧车同口径）：
                        # 裸写中途中断会留截断反馈，planner 读到半截指引降低
                        # 重排针对性（code-review item 992faf1c4026）。
                        atomic_write_text(
                            fb,
                            self._replan_feedback_text(replan_feedback, spec_name),
                        )
                    except OSError as e:
                        # 反馈写入失败不中止验证轮（code-review item
                        # 18400c48083e）：磁盘满/权限等 OSError 若上抛会被外层
                        # engine 捕获整轮回滚，而反馈缺失仅降低重排针对性
                        # （planner 照常重出题）——WARNING 留痕后继续重排流程
                        # （与下方验收通过处 unlink 捕 OSError 同口径）。
                        self._context.logger.warning(
                            "pm_engine",
                            f"REPLAN_FEEDBACK.md 写入失败 '{spec_name}'"
                            f"（非阻塞，重排继续，仅丢失针对性反馈）: "
                            f"{type(e).__name__}: {e}",
                        )
                # ── 阶段1 派 run 前状态重查（fasttrack-orphan-planner-race）──
                # D6 入口检查只覆盖 pipeline 进入时刻；竞态窗口内 fast-track
                # advance（_fast_track_advance_to_verified）可能已把 spec 推过
                # verified/done/pushed——此刻再派 planner run 即成孤儿
                # （2026-09-08 fix-verify-cli-cwd-isolation：已 pushed 后场景生成
                # run 白跑 14min）。非 testing 一律丢弃，与 D6 同语义（注明当前
                # 状态，不迁移不回退不派发）；replan 重排轮次同样经过本检查点。
                _stage1_status = _safe_read_entry(self, spec_name, where="_run_three_stage_verification_body").get(
                    "status", ""
                )
                if _stage1_status != "testing":
                    self._context.logger.warning(
                        "pm_engine",
                        f"[阶段1] Planner 派发前状态重查丢弃 '{spec_name}': spec is "
                        f"'{_stage1_status}', not testing at planner dispatch — "
                        "dropped (orphan-planner guard)",
                    )
                    return
                self._context.logger.info("pm_engine", f"[阶段1] Planner 生成场景: {spec_name}")
                # 路由地图前置生成（add-planner-efficiency：planner-route-map 1.1）：
                # 阶段1 进入处接入，对 impl worktree 生成/复用路由地图（HEAD 键控、
                # fail-open——生成器缺失/失败不阻塞）。planner 出题 prompt 组装前
                # 的最终保障在 runner 的 worktree 创建点，此处为前置早生成。
                self._pm.agent_runner.ensure_planner_route_map(spec_name)
                plan_result = self._pm.agent_runner.run_planner(spec_name, "plan")

                if not plan_result.success:
                    # ── 失败三让位（判定/写字段单源：_yield_on_agent_failure，
                    # code-review item d2bce687564b，与 judge 车道
                    # _dispatch_judge_or_reuse 同口径）── frozen_terminated
                    # （spec 级 > run 级，在 cancelled 之前；助手补
                    # mark_frozen_hold 锚点，解冻时 unfreeze_spec 据此走
                    # _resolve_preserved_branch 续做恢复，原 code-review item
                    # 3a96e083bf0d 的让位语义不变）/ cancelled（error +
                    # _cancelled_hold 保持标记，add-run-cancel D4）/ provider
                    # 熔断（error + infra 记账，fix-fix-stashpop-deadlock +
                    # evo-infra-failure-budget-exempt R2）的写字段集合均由
                    # 助手单点承载；此处仅保留 plan 车道的日志文案（不得
                    # raise → legacy 降级 → bug-found → 伪 fix 级联）。
                    yield_reason, yield_err = self._yield_on_agent_failure(
                        spec_name, plan_result)
                    if yield_reason == "frozen_terminated":
                        self._context.logger.warning(
                            "pm_engine",
                            f"Planner plan run 因 spec 冻结被终止 — hold-state "
                            f"'{spec_name}'（进度已保全，解冻后续做，不降级不重派）: "
                            f"{yield_err}",
                        )
                        return
                    if yield_reason == "cancelled":
                        self._context.logger.warning(
                            "pm_engine",
                            f"Planner plan run 被人工取消 — hold-state '{spec_name}' "
                            f"(保持 testing): {yield_err}",
                        )
                        return
                    if yield_reason == "provider_circuit":
                        self._context.logger.warning(
                            "pm_engine",
                            f"Provider circuit open — planner suppressed for '{spec_name}', "
                            f"holding testing (recovery re-dispatch): {yield_err}",
                        )
                        return
                    raise RuntimeError(f"Planner plan 失败: {plan_result.error}")

                # 验证 Planner 是否成功生成场景文件
                plan_read = self._read_planner_result(spec_name)
                # fix-verdict-read-failclosed：plan 结果不可读（缺失/非法/白名单外）
                # 与「非 plan-ready」同判——阶段1 本就 fail-closed（≠plan-ready 即
                # 降级 legacy），不可读绝不等于「场景已生成」（fail-open 的反面）。
                if not plan_read.ok or plan_read.status != "plan-ready":
                    # fix-planner-invalid-output-alert：planner run 成功收工却无有效产出
                    # ＝ 整轮 planner 时长/成本白烧，必须显式留痕（error 字段 + ERROR 级
                    # 日志），否则只在降级 WARNING 里一笔带过，浪费不可见。
                    plan_status_text = (
                        f"不可读({plan_read.reason}: {plan_read.detail})"
                        if not plan_read.ok
                        else f"'{plan_read.status}'"
                    )
                    # 时长统一空值守卫（code-review item 30f5b0c0c57e）：与下方
                    # _write_degrade_context 同口径——float 归一 + 转换异常整体
                    # 容错（code-review item 40dfb9c3b42e），非数值脏值按 0.0
                    # 计，防 f-string 除法 TypeError 把既定降级路径炸成整轮异常。
                    try:
                        _dur = float(plan_result.duration_seconds or 0)
                    except (TypeError, ValueError):
                        _dur = 0.0
                    _dur_min = _dur / 60
                    # 写点前状态复核（与本方法其余结果写点同口径收敛于
                    # _discard_if_not_testing）：入口核对到本写点之间隔着
                    # 整轮 planner run，窗口内 spec 可能被人工复位/并发
                    # attempt 接管并写入处置说明——非 testing 时 DEBUG
                    # 丢弃并直接结束，不覆写较新的 error 字段。
                    if _discard_if_not_testing(
                        self, spec_name, None, "planner-invalid-output"
                    ):
                        return
                    # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy
                    # 车道 68e657c999fe/46a958493b68 口径）：False = 条目缺失/
                    # 原子写失败——WARNING 留痕，不改降级处置结论。
                    if not self._context.state_machine.update_spec(
                        spec_name,
                        {
                            "error": (
                                f"Planner 场景生成无效（status={plan_status_text}，run="
                                f"{plan_result.run_id}，{_dur_min:.1f}min）"
                                f"— 降级旧版验证流程"
                            ),
                        },
                    ):
                        self._context.logger.warning(
                            "pm_engine",
                            f"主路径 planner 无效产出写盘失败：update_spec 返回"
                            f" False（条目缺失/原子写失败）'{spec_name}' — "
                            f"error 未落盘",
                        )
                    self._context.logger.error(
                        "pm_engine",
                        f"Planner 未生成有效场景 '{spec_name}'（status={plan_status_text}，"
                        f"run={plan_result.run_id}，白烧 "
                        f"{_dur_min:.1f}min）— 降级旧版 verifier",
                    )
                    # add-planready-artifact-gate D3：降级前落盘上下文
                    # （供 verify_report 合成路径注入降级标注，G3）。
                    self._write_degrade_context(
                        spec_name,
                        reason=(f"Planner 未生成有效场景，status={plan_status_text}"),
                        run_id=plan_result.run_id,
                        duration_seconds=_dur,
                    )
                    raise RuntimeError(f"Planner 未生成有效场景，status={plan_status_text}")

                # add-planready-artifact-gate D3：plan-ready 校验通过（新一轮验证
                # 正常启动）→ 删除陈旧 degrade_context.json，防旧降级事实污染后续
                # 正常报告（成功时才清理，失败/重验路径历史留痕）。
                self._clear_degrade_context(spec_name)

                # ── 出题产物写盘前置校验（evo-verify-contract-serve-sync-precheck 1.2）──
                # planner-plan 产物刚落盘（plan-ready 已确认）：按产物 kind 集预检
                # .fenix/verify.yaml serve/ready 段位，命中即出单条 verify_contract_
                # missing 信号（实现期 info 级一次性，沉淀不召唤，evidence 携带定向
                # 补段情报）——kind 集扩容与契约段位的同步缺口在出题轮内暴露，不等
                # 消费期打回。不阻断产物落盘、不触发 planner replan；下方消费期
                # serve 一致性门保留为最后防线、行为不变（1.4：前置去重不抑制门）。
                self._preflight_contract_serve_sync(spec_name)

                # ── 契约 serve 一致性门（planner-contract-findings D4 +
                # evo-add-scenario-serve-consistency-preflight 1.2）──
                # planner-plan 产物验收通过后（出题完成处）：对验证契约做只读
                # 一致性检查并落盘 contract_findings.json（既有三条规则 fail-open
                # 留痕不阻断出题）；serve 缺失 cross finding 打回——走
                # _write_verify_contract_missing 通道阻断场景执行、派发
                # Administrator 起草，不触发 planner replan（重排出题无助于
                # 契约缺口）。
                if self._run_contract_static_check(spec_name):
                    return

                # ── 场景集冻结（add-verify-scenario-freeze）──
                # 首轮写入 / 修复轮 diff 校验（design D3：确定性，planner 不可绕过）。
                # 在场景执行前应用：以持久化集约束 planner 产出，缺场景补齐后继续验证。
                # （冻结复用路径不经过此处——冻结集即原班场景，无需再约束产出。）
                try:
                    freeze_result = self._apply_scenario_freeze(spec_name)
                except Exception as e:
                    # 冻结逻辑属辅助治理，绝不阻断验证主流程
                    self._context.logger.warning(
                        "pm_engine",
                        f"场景集冻结处理跳过 '{spec_name}'（异常不阻断验证）: {e}",
                    )
                    freeze_result = None
                if isinstance(freeze_result, dict) and freeze_result.get("aborted"):
                    # ── 空集显式兜底（evo-planner-scenario-schema-alignment 3.5/3.7）──
                    # 写回合法子集后「全部非法」不再触发阶段2 load_scenarios 报错
                    # （既有退回路径依赖的正是该报错），空集信号经结构化返回值承载：
                    # 0 场景经 engine.run([]) 产出无 env_error 的全绿报告，会被洗白
                    # 门 fail-open 放行判 verified——MUST NOT 以 0 场景进入阶段2。
                    reject_detail = "、".join(freeze_result.get("rejected") or [])
                    fb_text = (
                        f"场景写前预校验整批拒绝：本轮 planner 产出全部非法"
                        f"（写盘前逐条预检，未生成任何可执行场景），共 "
                        f"{freeze_result.get('total', 0)} 条。逐条原因："
                        f"{reject_detail[:600]}。请按 prompt 注入段「场景断言/"
                        f"操作必填字段」的必填字段与合法样例修正后重新输出全部场景。"
                    )
                    if replan_left > 0:
                        replan_feedback = fb_text
                        # 内容类缺失（写前预校验整批拒绝，design D3）：保留
                        # 全量重建指示，不按格式类生成最小修复指引。
                        self.__dict__.setdefault("_replan_error_format_class", {})[spec_name] = False
                        replan_left -= 1
                        self._context.logger.error(
                            "pm_engine",
                            f"场景集为空（写前预校验整批拒绝）'{spec_name}' — "
                            f"退回 plan 阶段（剩余重排 {replan_left} 次）: "
                            f"{reject_detail[:200]}",
                        )
                        continue
                    # 3.7 预算耗尽分支：MUST NOT 落入下方「预算耗尽即继续验证」
                    # fall-through（对空集即等于携 0 场景进入阶段2 执行与裁决）。
                    # 比照 env_error 退回的预算耗尽分支（本方法 env_error 段
                    # replan_left<=0 分支：预算耗尽即置 implemented + error 显式结束）：
                    # 置 implemented + error 显式结束本轮，ERROR 留痕。
                    # 写点前状态复核（code-review item f7ccfa9ba109，与 plan-ready
                    # 写点及 legacy 各结果应用分支同口径收敛于
                    # _discard_if_not_testing）：入口核对到本写点之间隔着
                    # 整轮 planner run 与写前预校验，窗口内 spec 可能被人工
                    # 复位/并发 attempt 接管/终态收敛——非 testing 时 DEBUG
                    # 丢弃并直接结束，不覆写较新状态。
                    if _discard_if_not_testing(
                        self, spec_name, None, "freeze-reject-budget-exhausted"
                    ):
                        return
                    # 返回值核对（code-review item 0e6e822b6a92，对齐同文件
                    # 其余结果写点 68e657c999fe/46a958493b68 口径）：False =
                    # 条目缺失/原子写失败——WARNING 留痕，跳过「显式结束
                    # （保持 implemented）」宣称性日志（日志宣称不得与落盘
                    # 事实分叉）。
                    if not self._context.state_machine.update_spec(
                        spec_name,
                        {
                            "status": "implemented",
                            "tester_run": None,
                            "error": (
                                f"场景写前预校验整批拒绝且重排预算耗尽"
                                f"（已重排 {initial_replan_budget - replan_left} 次）: "
                                f"{reject_detail[:280]}"
                            ),
                        },
                    ):
                        self._context.logger.warning(
                            "pm_engine",
                            f"空集兜底预算耗尽收口写盘失败：update_spec 返回 False"
                            f"（条目缺失/原子写失败）'{spec_name}' — "
                            f"error/status 未落盘，spec 仍停留 testing",
                        )
                    else:
                        self._context.logger.error(
                            "pm_engine",
                            f"场景集为空且重排预算耗尽 '{spec_name}' — 显式结束本轮"
                            f"（保持 implemented 等待人工），0 场景不进入阶段2: "
                            f"{reject_detail[:200]}",
                        )
                    return

                # ── 交互契约覆盖校验（add-interaction-contract-and-per-assert-triage 1.3）──
                # 可交互元素既无场景覆盖又无纯展示声明 → 写反馈退回 plan 补齐
                # （复用场景验收退回路径）；重排预算耗尽后不阻断验证，违规留痕。
                contract = self._apply_interaction_contract(spec_name)
                if contract is not None and not contract.get("ok"):
                    if replan_left > 0:
                        replan_feedback = contract.get("feedback") or ""
                        # 内容类缺失（交互契约覆盖缺口，design D3 同空集兜底
                        # 口径）：比照上方空集分支复位格式类侧车——上一验证
                        # 轮格式类失败置 True 后预算耗尽 return 残留 True 时，
                        # 本分支发生在 _execute_stage2 复位点之前，不复位会把
                        # 内容类反馈渲染成「最小修复」指引（code-review item
                        # 9d08c65949f2）。
                        self.__dict__.setdefault("_replan_error_format_class", {})[spec_name] = False
                        replan_left -= 1
                        self._context.logger.warning(
                            "pm_engine",
                            f"交互契约覆盖不完整 '{spec_name}' — 退回 plan 阶段"
                            f"（剩余重排 {replan_left} 次）: {contract.get('uncovered')}",
                        )
                        continue
                    self._context.logger.error(
                        "pm_engine",
                        f"交互契约重排预算耗尽 '{spec_name}' — 违规留痕继续验证: "
                        f"{contract.get('uncovered')}",
                    )

            # ── 契约消费期轻量自证（design D2）──
            # mtime 变化后的首验轮执行（serve 段合法性 + 现有实例 ready 鉴别力
            # 自检，不执行 prepare、不起实例）；自证失败 = 契约错误 fail-fast，
            # 不进入场景执行（场景执行数=0），走 verify_contract_missing 信号
            # 通道呼叫 Administrator。契约缺失/纯 cli 形态返回 None 天然放行。
            selfcheck_err = None
            try:
                from core.verify_contract import selfcheck_contract_light

                selfcheck_err = selfcheck_contract_light(
                    self._context.project_root,
                    self._context.logger,
                    base_url=self._current_instance_base_url(spec_name),
                    # 与 serving 层同口径（serving._ensure_serving_worktree 调用
                    # 侧的 static_scope 读取）：worktree 作用域下 serve.root 的
                    # 存在性以 serving worktree 侧为准（code-review item
                    # 1846f874b03c），主树侧缺失不在此判死
                    static_scope=str(
                        self._context.config_reader("verify.static_scope", "main") or "main"
                    )
                    .strip()
                    .lower(),
                )
            except Exception as e:
                # 自证自身异常 fail-open：不因自证代码缺陷牵连验证主流程
                self._context.logger.warning(
                    "pm_engine", f"契约轻量自证跳过 '{spec_name}'（异常不阻断验证）: {e}"
                )
            if selfcheck_err:
                self._context.logger.error(
                    "pm_engine",
                    f"契约轻量自证失败 '{spec_name}' — fail-fast 阻断场景执行: " f"{selfcheck_err}",
                )
                self._write_verify_contract_missing(
                    spec_name,
                    f"{selfcheck_err}（契约消费期轻量自证失败，场景执行数为 0）",
                    f"项目根={self._context.project_root}; 自证类型=轻量(mtime 门+serve 段)"
                    f"+ready 鉴别力",
                    recommended_action=(
                        "Administrator 修正 .fenix/verify.yaml 验证契约：按错误信息"
                        "中的段落与原因修正（serve 段字段/static root 目录/ready 探针"
                        "配置），修正后 git 提交 → spec 复位 ready 触发重验证"
                    ),
                )
                self._escalate_env_blocked(
                    spec_name,
                    [selfcheck_err],
                    title="验证环境阻塞（契约轻量自证失败）",
                )
                # 早退前清侧车（code-review item 88d58ec1565d）：同覆盖缺口
                # 早退口径——本轮到不了 _execute_stage2 消费点。
                self.__dict__.get("_stage2_scenarios_override", {}).pop(
                    spec_name, None
                )
                return

            # ── 阶段2: 验证引擎执行（见 _execute_stage2，D2：env_error 回写段留循环体）──
            # add-token-budget-escalation-tiers 3.1/3.3：验证计划/路径选择点接入
            # 预算触发源——ratio 达 agents.token_conserve_ratio（配置启用）时切
            # 收敛复验子集（失败 ∪ 前置链 ∪ 下游），空子集/仲裁让位回落全量口径
            # （判定与仲裁落日志见 _budget_conserve_decision）；缺省（未配置）
            # 走既有全量路径零变化。
            _conserve = self._budget_conserve_decision(
                spec_name, frozen is not None, _repair_depth
            )
            if _conserve.get("active"):
                env_error, report, app_reachable, reach_note, _stage2_aborted = (
                    self._execute_budget_conserve_round(spec_name, verify_dir, _conserve)
                )
            else:
                scenarios_path = verify_progress_dir(self, spec_name) / "test_scenarios.json"
                env_error, report, app_reachable, reach_note, _stage2_aborted = self._execute_stage2(
                    spec_name, verify_dir, scenarios_path
                )
            if _stage2_aborted:
                return

            # code-review item f1f5f12a9e70：报告形状守卫——引擎异常形态/
            # 测试替身返回非 dict report 时，_run_stage2_gates 的 summary 取数
            # 会 AttributeError 穿透整轮（升级为整轮回滚 + legacy 降级），与
            # 「温和收口」语义相反。无 env_error 的非 dict 报告按环境错误通道
            # 收口（退回 plan 重排 / 升级，MUST NOT 静默放行），不得进入门禁。
            if env_error is None and not isinstance(report, dict):
                env_error = (
                    "验证引擎返回报告形态异常（非 dict，实际 "
                    f"{type(report).__name__}）— 按环境错误温和收口，退回 "
                    "plan 重排 / 升级通道"
                )

            if env_error:
                # ── 重跑消费硬门（fix-frozen-scenario-orphan-reservoir D5）──
                # 验收失败退回 plan 重跑前，先比对上一轮错误清单：本轮错误与上轮
                # 相同或为上轮超集 → planner 未消费反馈，**不再 continue 重跑**
                # （重跑即纯烧钱），直接走 _escalate_env_blocked 分级升级
                # （blocked → admin 自动处置 → 阈值冻结转人工）。
                # 错误实质性消除（数量减少或主体变化）→ 预算内照常重跑。
                cur_items = self._extract_replan_error_items(env_error)
                prev_items = (
                    self._extract_replan_error_items(prev_replan_error)
                    if prev_replan_error
                    else None
                )
                if self._replan_errors_unconsumed(prev_items, cur_items):
                    self._context.logger.error(
                        "pm_engine",
                        f"场景验收错误与上轮相同或为上轮超集 '{spec_name}' — "
                        f"planner 未消费反馈（{len(prev_items)} 条错误一条未消），"
                        f"拒绝重跑，升级 admin 自动处置: {env_error[:200]}",
                    )
                    self._escalate_env_blocked(
                        spec_name,
                        [
                            f"场景验收连续失败且 planner 未消费反馈（错误清单与上一轮"
                            f"相同或为上轮超集，重跑即纯烧钱）。处置选项：① 修复场景"
                            f"文件（test_scenarios.json 写回须过结构校验门，且与 "
                            f"scenarios.json 同源坏条目同步清理，双文件一致）；"
                            f"② 删除冻结集批准重新出题。"
                        ],
                        title="场景计划争议",
                    )
                    return
                prev_replan_error = env_error
                if replan_left <= 0:
                    # 写点前状态复核（code-review item f7ccfa9ba109，与 plan-ready
                    # 写点及上方空集兜底写点同口径收敛于 _discard_if_not_testing）：
                    # 最近一次状态核查距此隔着完整一轮 stage2 引擎执行，窗口内
                    # spec 可能被人工复位/并发 attempt 接管/终态收敛——非
                    # testing 时 DEBUG 丢弃并直接结束，不覆写较新状态。
                    if _discard_if_not_testing(
                        self, spec_name, None, "env-replan-budget-exhausted"
                    ):
                        return
                    # 返回值核对（code-review item 0e6e822b6a92，对齐同文件
                    # 其余结果写点 68e657c999fe/46a958493b68 口径）：False =
                    # 条目缺失/原子写失败——WARNING 留痕，跳过「保持
                    # implemented 等待人工」宣称性日志（日志宣称不得与落盘
                    # 事实分叉）。
                    if not self._context.state_machine.update_spec(
                        spec_name,
                        {
                            "status": "implemented",
                            "tester_run": None,
                            "error": (
                                f"场景验收连续失败（退回 plan "
                                f"{initial_replan_budget - replan_left} 次仍不通过）: "
                                f"{env_error[:280]}"
                            ),
                        },
                    ):
                        self._context.logger.warning(
                            "pm_engine",
                            f"场景验收重排预算耗尽收口写盘失败：update_spec 返回"
                            f" False（条目缺失/原子写失败）'{spec_name}' — "
                            f"error/status 未落盘，spec 仍停留 testing",
                        )
                    else:
                        self._context.logger.error(
                            "pm_engine",
                            f"场景验收连续失败 '{spec_name}' — 保持 implemented 等待人工: "
                            f"{env_error}",
                        )
                    return
                if frozen is not None:
                    # 冻结复用路径：执行期场景异常不重新出题（量尺一致原则），
                    # 升级 admin 裁决
                    self._context.logger.error(
                        "pm_engine",
                        f"冻结场景执行异常 '{spec_name}' — 不重新出题，升级 admin "
                        f"裁决: {env_error}",
                    )
                    self._escalate_env_blocked(
                        spec_name,
                        [f"冻结场景执行环境异常: {str(env_error)[:200]}"],
                        title="场景计划争议",
                    )
                    return
                replan_feedback = env_error
                replan_left -= 1
                self._context.logger.warning(
                    "pm_engine",
                    f"场景验收未通过 '{spec_name}' — 退回 plan 阶段"
                    f"（剩余重排 {replan_left} 次）: {env_error}",
                )
                continue

            # 验收通过：清理反馈文件（下次全新验证不受旧反馈干扰）
            try:
                (verify_dir / "REPLAN_FEEDBACK.md").unlink()
            except OSError:
                pass
            break

        # ── B4: 阶段2 门禁 + 全绿快道（见 _run_stage2_gates）──
        fail_count, judge_result, _gates_aborted = self._run_stage2_gates(
            spec_name, report, app_reachable, reach_note,
            user_blocked=self.__dict__.get("_stage2_user_blocked", {}).get(spec_name, False),
        )
        if _gates_aborted:
            return
        # ── B5: judge 派发与失败三让位 + D6 二次状态核对（见 _dispatch_judge_or_reuse）──
        judge_result = self._dispatch_judge_or_reuse(spec_name, judge_result)
        if judge_result is None:
            return

        # ── 阶段3+ 裁决证据分类校验与重试（add-verdict-evidence-taxonomy D1-D5；
        #    fix-verdict-retry-misattribution D1/D2/D5/D7）──
        verdict_ret = self._verify_verdict_evidence(spec_name, retry_judge=True)
        if not verdict_ret["ok"]:
            self._handle_verdict_evidence_rejection(spec_name, verdict_ret)
            return
        # ── 阶段3+ 裁决采纳（judge 通道）──
        verdict_read = self._read_verdict_failclosed(spec_name, judge_run=judge_result)
        if verdict_read is None:
            return
        # 第三元素=实际产出裁决产物的 judge run（重派成功时为 retry_judge，
        # code-review item 1f072888eb4d）：下游采纳尾段以它记账。
        verifier_result, verifier_status, verdict_judge_run = verdict_read
        # 重派轮归因覆盖（code-review item d1ca2a793956）：_verify_verdict_evidence
        # 在首轮产物不合规时内部经 run_planner 重派新 judge 并以重派轮产物完成
        # 采纳（verdict_evidence 重试链），重派 run_id 经 dispatch_run_id 随
        # 返回 dict 带出——下游采纳尾段（tester_run/trigger_run_id）以重派
        # run 记账，不再错位到白跑的首轮 run（与上方 1f072888eb4d 修复口径
        # 对齐；下游仅消费 run_id，轻量载体足够）。
        _rerun_run_id = verdict_ret.get("dispatch_run_id")
        if _rerun_run_id:
            verdict_judge_run = SimpleNamespace(run_id=_rerun_run_id)
        # ── 阶段3+ 场景原地修复通道（judge-scenario-repair，见 _handle_scenario_repaired）──
        if self._handle_scenario_repaired(spec_name, verifier_status, _repair_depth):
            return
        # code-review bcb9a3b4d640：plan-ready 裁决＝验证未完成，不按通过收口
        # （与 legacy 车道 06ca08e65666 防线对齐）。judge 读侧白名单含 plan-ready
        # （与 planner-plan 读取路径共享单一来源，MUST NOT 改白名单本身），judge
        # 输出契约漂移产出 plan-ready 时若落入下方 else → _apply_verified，会在
        # 进度核对/报告闸门/洗白门禁可能全过的报告上被假收敛为 verified——
        # plan-ready＝场景已（重）生成、执行阶段尚未真实跑过。比照 legacy
        # 「验证未完成」分支：保持 testing 留 error、WARNING 留痕，由
        # full_scan recovery 兜底重排重验。scenario-repaired/bug-found 已由
        # 上方专门分支消费，此守卫只拦 plan-ready，落到此后的平铺尾段即纯
        # verified。
        if verifier_status == "plan-ready":
            # 写点前状态复核（code-review item 07b2d311e10d，与 legacy
            # 「验证未完成」分支同口径收敛于 _discard_if_not_testing）：
            # _read_verdict_failclosed 入口核对到本写点之间隔着证据校验/
            # 不可读重派（judge 重派常态 15-50 分钟）与场景修复通道等长
            # 耗时步骤，窗口内 spec 可能被人工复位/冻结接管/并发 attempt
            # 接管——非 testing 时 DEBUG 丢弃，不覆写较新状态的
            # error/tester_run。
            if _discard_if_not_testing(self, spec_name, verdict_judge_run, verifier_status):
                return
            # 返回值核对（code-review item 0e6e822b6a92，对齐 legacy 车道
            # 68e657c999fe/46a958493b68 口径）：False = 条目缺失/原子写失败。
            if not self._context.state_machine.update_spec(
                spec_name,
                {
                    "tester_run": verdict_judge_run.run_id,
                    "error": (
                        f"验证未完成：裁决 status={verifier_status}"
                        f"（场景计划裁决不按通过收口），保持 testing 待重验"
                    ),
                },
            ):
                self._context.logger.warning(
                    "pm_engine",
                    f"主路径 plan-ready 拦截写盘失败：update_spec 返回 False"
                    f"（条目缺失/原子写失败）'{spec_name}' — error 未落盘，"
                    f"spec 仍停留 testing",
                )
            self._context.logger.warning(
                "pm_engine",
                f"验证未完成 '{spec_name}'：plan-ready 裁决不按通过收口"
                f"（status={verifier_status}），保持 testing 待重验",
            )
            return
        if verifier_status == "bug-found":
            self._apply_bug_found(spec_name, verdict_judge_run, report, _repair_depth)
            return
        self._apply_verified(spec_name, verdict_judge_run, report)
        return


# ── env 族信号类型常量（add-blocked-reverify-lane D2）────────────────
# 本文件在此仅保留常量：复位路径判定（BLOCKED→TESTING 重验直通道，实现分支
# 已合并 vs 既有 BLOCKED→READY 全量重实现）实现在 branch_guard.
# resolve_env_blocked_reset_path（模块级函数，非 VerificationPipeline 方法）；
# 本常量的消费者是 admin_monitor——据此组装 DISPOSITION_AUTO_RESET_SIGNAL_
# TYPES，处置收尾经 branch_guard 的守卫判定复位，两处共享同一守卫判定，
# 避免语义漂移。

# env 族信号类型：仅这些信号触发的 blocking 复位才适用重验直通道判定，其余
# 信号（如 blocked_stuck 等）的复位语义不动。
ENV_BLOCK_SIGNAL_TYPES = ("verify_env_blocked", "verify_env_inconclusive")


# ── judge 场景修复申报计数留痕（fix-judge-budget-counters-alignment D3/D4）──
# 受理门（_handle_scenario_repaired）写点维护的预算口径字段，供 judge_gate
# `_judge_hard_cap_freeze` 硬上限冻结告警 evidence 直接取数（具名 STATE 来源，
# 不依赖日志回捞）。清零点与 `_judge_rerun_count` 同族：verified 落定
# （verdict_evidence._record_verdict_adoption verified 分支）+ 人工 unfreeze_spec。


def _repair_claim_summary(pipeline, spec_name: str) -> str:
    """最近一次 judge 修复申报摘要（judge 裁决产物场景 id 级截断，D4）。

    取自 judge 裁决产物 report.json 非 PASS 场景 id 清单（场景 id 级别即可，
    SPEC 条款）；产物缺失/不可读/结构异常一律返回空串（fail-open，摘要仅
    告警取数用途，缺失方向在 evidence 以「无记录」文案呈现）。异常全吞：
    本函数位于受理门/拒收写点路径上，任何取数失败不得阻断受理主流程。
    """
    try:
        from core.verdict_check import load_report

        report = load_report(pipeline._context.project_root, spec_name) or {}
        ids: list = []
        for sc in report.get("scenarios") or []:
            if not isinstance(sc, dict):
                continue
            if str(sc.get("status") or "") in ("pass", "passed"):
                continue
            sid = str(sc.get("scenario_id") or sc.get("id") or "")
            if sid and sid not in ids:
                ids.append(sid)
        if not ids:
            return ""
        return "、".join(ids)[:200]
    except Exception as e:  # noqa: BLE001 — 摘要取数失败不阻断受理主路径
        try:
            pipeline._context.logger.warning(
                "pm_engine",
                f"修复申报摘要取数失败 '{spec_name}'（留空，不阻断）: "
                f"{type(e).__name__}: {e}",
            )
        except Exception:  # noqa: BLE001 — 日志失败静默
            pass
        return ""


def _record_repair_claim(pipeline, spec_name: str, *, rejected: bool,
                         dispatch_fingerprint=None,
                         fresh_fingerprint=None) -> None:
    """受理门写点记账：生命周期修复申报计数 +1，拒收轮单独计数 +1，摘要留痕。

    - ``_judge_repair_claim_rounds``：受理与拒收均递增（D3 预算口径字段，
      锁内原子 bump，与 `_judge_rerun_count` 同族范式）；
    - ``_judge_repair_rejected_rounds``：受理门**全部拒收来源**均递增（并非
      仅耗尽后拒收轮）：耗尽拒收（修复预算耗尽，无修复纯归因模式证据）/
      写端校验拒收（judge-repair-scenario-writeback-gate 预检整批结构校验
      失败）/ 空集兜底拒收（修复后场景集为空）/ 受理指纹门拒收
      （repair_claim_gate 指纹未变化）/ 冻结早退拒收（freeze_skipped：
      场景文件缺失/损坏致冻结收编早退，修复集未实际收编重执行；同一记账
      点兼含冻结写回异常轮，code-review item 84cec5d792d7）。消费方（硬上限冻结告警 evidence）
      读到的是混合拒收来源计数，MUST NOT 按「仅耗尽后」字面读作纯归因证据；
    - ``_judge_repair_last_summary``：最近一次申报摘要（report.json 非 PASS
      场景 id 级截断），硬上限冻结告警取数源。

    evo-add-repair-claim-fingerprint-gate 1.2（可选指纹留痕，既有三处
    test-defect 通道调用点不传、行为零变化）：``dispatch_fingerprint`` /
    ``fresh_fingerprint`` 为受理指纹门比对双方指纹 dict（repair_claim_gate
    受理点传入）——派单指纹随受理记账留存（``_judge_repair_last_dispatch_fp``）
    并留痕新鲜侧（``_judge_repair_last_fresh_fp``，id 级截断摘要），供审计
    回查与下轮比对基线回看。

    全程容错：计数/摘要属观测留痕，任何失败仅 WARNING 留痕，不阻断受理或
    拒收主路径。
    """
    deltas = {JUDGE_REPAIR_CLAIMS_FIELD: 1}
    if rejected:
        deltas[JUDGE_REPAIR_REJECTED_FIELD] = 1
    try:
        pipeline._context.state_machine.bump_counters(spec_name, deltas)
    except Exception as e:  # noqa: BLE001 — 记账失败不阻断受理/拒收主路径
        pipeline._context.logger.warning(
            "pm_engine",
            f"修复申报计数 bump 失败 '{spec_name}'（不阻断，计数不可得）: "
            f"{type(e).__name__}: {e}",
        )
    try:
        summary = _repair_claim_summary(pipeline, spec_name)
        updates = {JUDGE_REPAIR_LAST_SUMMARY_FIELD: summary or None}
        # evo-judge-rerun-cap-repair-exempt 1.2：修复申报受理（rejected=False）
        # 的同一受理原子写中置一次性豁免旗标——豁免消费计数未达封顶才置位
        # （封顶后受理不再给额度，超上限恢复既有 hard cap 冻结）。拒收轮
        # （rejected=True）不置旗标。置位点唯一 = 本受理写点（机械、有 impl
        # run 事实支撑），MUST NOT 接任何人工/复位通道（state_machine 字段
        # 注释防毒口径）。
        #
        # 置位 CAS 收进 .STATE.md.lock 单一临界区（code-review item
        # 8b09ba60c12d，与消费侧 judge_gate._consume_judge_cap_repair_exempt
        # 经 15f8c082fa73 整改出的锁内 CAS 同范式）：原先「read_one 锁外读
        # 豁免消费计数 → update_spec 锁外写旗标」的 check-then-act 分处两次
        # 独立临界区，同 spec 两个并发受理轮（manual-intervention 与
        # blocked_stuck 双通道并存）可同时读到 used=JUDGE_CAP_EXEMPT_MAX-1
        # 并双置位，消费侧各自 used+1 后越过生命周期封顶、多烧一次 judge
        # 修复轮预算。现 used 读取、封顶判定与旗标置位（随摘要同一份
        # _apply_updates_entry 回写）在 _mutate_locked 锁内单点完成——后到方
        # 读到先到方提交后的最新条目，按既有封顶口径拒发。摘要在锁外先算好
        # （持锁窗口不含 I/O），旗标与摘要留痕同一原子写、同生同灭无半写，
        # 实现回归知识页「受理同一原子写置旗标」的规则口径；整个 mutation
        # 失败（含落盘 IO）由外层 except 按既有「留痕失败不阻断」WARNING
        # 口径吞并（封顶额度方向保守：不置位 = 本轮不发放）。
        if rejected:
            pipeline._context.state_machine.update_spec(spec_name, updates)
        else:
            sm = pipeline._context.state_machine
            applied: dict = {}
            spec_missing: dict = {}

            def _mutate(specs):
                entry = specs.get(spec_name)
                # 缺失条目不写不改不落盘，带出锁外按 update_spec 既有
                # 「SPEC not found」WARNING 口径留痕。
                if not isinstance(entry, dict):
                    spec_missing["hit"] = True
                    return False, False
                try:
                    exempt_used = int(
                        entry.get(JUDGE_CAP_EXEMPT_USED_FIELD, 0) or 0
                    )
                except (TypeError, ValueError):
                    exempt_used = 0  # 脏值按 0 兜底（与消费侧取数同防御口径）
                if exempt_used < JUDGE_CAP_EXEMPT_MAX:
                    updates[JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD] = True
                # 封顶后不置旗标（不再发放豁免额度，超上限恢复既有 hard cap
                # 冻结），摘要留痕仍随同一次原子写落盘（硬上限冻结告警
                # evidence 的具名 STATE 取数源，MUST NOT 因封顶丢摘要）。
                # [fenix-ignore:3b67cfc130a9] 两落点组合语义相反（本侧无条件摘要写+条件增补旗标 vs judge_gate 全有全无门写+双字段原子），单字段公开原语无法机械统一、强拆会重开既有单临界区 CAS 已封窗口，私有契约已在下方注释声明，留待结构专项
                found = sm._apply_updates_entry(
                    specs, spec_name, updates, applied
                )
                return found, found

            # 契约声明（同 judge_gate._consume_judge_cap_repair_exempt）：
            # _mutate_locked / _apply_updates_entry / _log_update_applied 属
            # StateMachine 锁内原子转换路径的跨模块事实契约——置位 CAS 语义
            # 依赖三者签名与 .STATE.md.lock 锁语义不变，StateMachine 侧重构
            # （改名/挪位/改签名）MUST 同步本文件。
            if not sm._mutate_locked(_mutate):
                if spec_missing.get("hit"):
                    sm.logger.warning(
                        "state_machine", f"SPEC not found: {spec_name}"
                    )
            else:
                sm._log_update_applied(spec_name, applied)
    except Exception as e:  # noqa: BLE001 — 摘要留痕失败不阻断主路径
        pipeline._context.logger.warning(
            "pm_engine",
            f"修复申报摘要留痕失败 '{spec_name}'（不阻断）: "
            f"{type(e).__name__}: {e}",
        )
    if dispatch_fingerprint is not None or fresh_fingerprint is not None:
        # 指纹留痕（可选键，观测审计字段；失败不阻断受理/拒收主路径）
        from core.pm_engine.verification.repair_claim_gate import (
            JUDGE_REPAIR_LAST_DISPATCH_FP_FIELD,
            JUDGE_REPAIR_LAST_FRESH_FP_FIELD,
            fingerprint_brief,
        )

        try:
            fp_fields = {}
            if dispatch_fingerprint is not None:
                fp_fields[JUDGE_REPAIR_LAST_DISPATCH_FP_FIELD] = (
                    fingerprint_brief(dispatch_fingerprint) or None
                )
            if fresh_fingerprint is not None:
                fp_fields[JUDGE_REPAIR_LAST_FRESH_FP_FIELD] = (
                    fingerprint_brief(fresh_fingerprint) or None
                )
            if fp_fields:
                pipeline._context.state_machine.update_spec(spec_name, fp_fields)
        except Exception as e:  # noqa: BLE001 — 指纹留痕失败不阻断主路径
            pipeline._context.logger.warning(
                "pm_engine",
                f"修复申报指纹留痕失败 '{spec_name}'（不阻断）: "
                f"{type(e).__name__}: {e}",
            )
