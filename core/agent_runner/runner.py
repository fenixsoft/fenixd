"""
runner.py — AgentRunner 门面（Agent execution engine for Fenix Harness）.

Spawns claude CLI subprocesses to run implementer and verifier Agents.
Handles result parsing, retry logic, and token/turn budget control.
"""

import json
import logging
import os
import functools
import re
import shutil
import socket
import subprocess
import tempfile
import sys
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any

from core.platform import api as pal
from core.git_base_branch import resolve_base_branch
from core.agent_runner.prompt_builder import (
    PromptBuilder,
    planner_result_path,
    spec_review_result_path,
    SPEC_REVIEW_RESULT_STATUS_WHITELIST,
)

# fix-verdict-read-failclosed D2（新鲜度宽限）与 add-planready-artifact-gate D2
# （planner-plan status 白名单）的常量定义随消费者迁 core/agent_runner/result_gate.py
# （D2b 规则 3），此处 re-export 保持既有导入路径与补丁缝隙（D6）。
from core.agent_runner.result_gate import (  # noqa: F401
    AgentArtifactGateError,
    AdminDisposition,
    AgentRunResult,
    EvolutionResult,
    FrozenTerminatedError,
    RunCancelledError,
    SelfReviewResult,
    _ARTIFACT_ERR_STALE,
    _ARTIFACT_FRESHNESS_GRACE_SECONDS,
    _PLANREADY_STATUSES,
    _append_crosscheck_skipped,
    _check_agent_result_artifact,
    _check_artifact_json_file,
    _check_impl_code_review_artifact,
    _check_impl_result_artifact,
    _check_quality_gates_soft,
    _check_repo_code_review_artifact,
    _check_partial_consistency,
    _check_success_completion,
    _check_taskupdate_crosscheck,
    _format_gap_list,
    _invalid_completed_ids,
    _read_init_tools,
    classify_and_enrich_artifact_error,
    salvage_result_from_transcript,
    _check_host_changes_summary_soft,
    HOST_CHANGES_REGISTRY_NAME,
    host_change_object_path,
    parse_host_changes_registry,
)
# run 级 API 延迟统计纯函数与常量迁 core/agent_runner/latency.py（D4），
# re-export 维持 bin/analyze_run_latency.py / tests/test_run_latency_stats.py 的
# 既有导入路径（D6）；`_default_ts_parser` 在 runner.py 保留一行委托（见下）。
from core.agent_runner.latency import (  # noqa: F401
    LATENCY_STALL_SECONDS,
    STALL_ROUND_WARN_SECONDS,
    STALL_ROUND_ESCALATE_SECONDS,
    _default_ts_parser as _latency_default_ts_parser,
    entry_is_tool_result as _entry_is_tool_result,
    _percentile,
    classify_round_stall,
    in_round_stall_info_band,
    format_latency_summary,
    iter_events,
    latency_samples_from_events,
    latency_stats,
)
from core.agent_runner.liveness import (
    AGENT_TERMINATE_GRACE_SECONDS,
    LIVE_ATTEMPT_STREAM_WINDOW_SECONDS,
    LivenessSupervisor,
    _file_has_terminal_event,
    death_kind_marker,
)
from core.agent_runner.session import SessionTracker
# attempt 在飞子进程清场经自保护守卫整组收割（code-review item
# 0c4d156555a2；ADR-291 守卫纪律，与 liveness/maintenance_runs/
# _kill_ocr_process_group 先例同源单点）。
from core.fs_utils import atomic_write_text
from core.proc_utils import guard_killpg
# add-harness-adapter-layer：harness 适配层（命令构造/env 路由平移目标；
# design D8 单向依赖——runner 消费 harness，harness 不反向 import runner）
from core.agent_runner.harness import (
    ENV_MODE_AGENT_RUN,
    HARNESS_CLI_UNAVAILABLE_MARKER,
    HARNESS_EXECUTABLE_NAMES,
    HarnessHealthError,
    HarnessNotDeployedError,
    ISOLATED_SETTINGS_SCHEMA_VERSION as _ISOLATED_SETTINGS_SCHEMA_VERSION,
    SpawnRequest,
    build_isolated_settings,
    ensure_agent_config_dir,
    get_current_adapter,
    precheck_harness_executable,
    resolve_adapter_from_config,
    set_current_adapter,
)
# fix-spawn-attribution-hardening A4：确定性 spawn 失败分类与终态文案单源
# （纯逻辑层，不 import runner，顶层导入无环）
from core.agent_runner import failure_model
# provider-fallback-dispatch-gate 1.1/1.2/2.2：回落角色凭据探针词表、
# TTL 缓存与回落冻结告警通路（lane_preflight 顶层只 import 标准库，
# 顶层导入无环；probe 判定词表与闸消费同源，禁另立口径）
from core.agent_runner.lane_preflight import (
    FALLBACK_VERDICT_INDETERMINABLE,
    FALLBACK_VERDICT_MISSING,
    FALLBACK_VERDICT_OK,
    PROBE_HEALTH_TIMEOUT_S,
    PROBE_LANE_ROLES,
    LanePreflightCache,
    ensure_provider_fallback_alert,
    resolve_provider_fallback_alert,
)

# 回落冻结告警/拒派文案的回落链描述（verdict → 文案，静态映射——拦截路径
# 不现算探针取数，防 TTL 缓存窗口内缓存 verdict 与现算结论不一致产生自相
# 矛盾文案；细节判据见 lane_preflight.probe_default_chain_credentials）
_FALLBACK_CHAIN_DESC = {
    FALLBACK_VERDICT_MISSING: (
        "harness 默认链凭据缺失（环境继承路由有 baseurl 无 key——无 key 的"
        "默认路由，MISSING_CREDENTIAL 秒挂同因）"),
    FALLBACK_VERDICT_INDETERMINABLE: (
        "harness 默认链凭据本地不可判定（dsh profile 默认档或无路由痕迹的"
        "环境继承，本地无解析面）"),
}
from core.timelib import from_epoch, parse_ts
from core.agent_runner.provider_circuit import (
    MODEL_CHAIN_UNAVAILABLE_MARKER,
    PROVIDER_CIRCUIT_4XX,
    PROVIDER_CIRCUIT_COOLDOWN_SECONDS,
    PROVIDER_CIRCUIT_THRESHOLD,
    PROVIDER_CIRCUIT_WINDOW_SECONDS,
    PROVIDER_DAILY_ATTEMPTS_WARN,
    PROVIDER_QUOTA_FROZEN_MARKER,
    PROVIDER_RATELIMIT_COOLDOWN_SECONDS,
    PROVIDER_SWITCH_COOLDOWN_SECONDS,
    RATELIMIT_REDISPATCH_MAX,
    ProviderCircuit,
    annotate_model_chain_unavailable,
    is_code_fix_conn_error,
)
from core.agent_runner.run_files import (
    RESTART_CHECKPOINT_FLAG_SUFFIX,
    archive_spec_runs,
    append_run_error,
    append_run_line,
    read_restart_checkpoint_flag,  # noqa: F401 — 读取侧（maintenance_runs/prompt_builder 消费）经 runner re-export（D2b 规则 4）
    restart_checkpoint_flag_path,
    run_spec_part,
)
from core.agent_runner.token_budget import TokenAccountant
from core.agent_runner.v2_server import V2ServerManager
from core.wip_checkpoint import (
    ANCHOR_CANCEL,
    ANCHOR_EXTENSION_TAIL,
    ANCHOR_FREEZE_HOLD,
    ANCHOR_STALL_BUDGET,
    ANCHOR_TIMEOUT,
    ANCHOR_TRANSIENT_BACKOFF,
    ANCHOR_TURN_LIMIT,
    commit_wip_checkpoint,
)


# DEFAULT_GATEWAY_MODEL 随 _get_admin_model 迁 maintenance_runs.py（D2b 规则 3），
# re-export 保持内部使用点与既有导入路径；维护型 run 实现同迁，此处一行委托。
from core.agent_runner.maintenance_runs import (
    ADMIN_DISPOSITION_GLOB,
    ADMIN_DISPOSITION_PREFIX,
    DEFAULT_GATEWAY_MODEL,
    DEFAULT_OCR_BIN,
    _accumulate_code_fix_tokens,
    _accumulate_code_review_tokens,
    _accumulate_evolution_tokens,
    _accumulate_self_review_tokens,
    _apply_provider_env,
    _clear_admin_disposition,
    _clear_self_review_out,
    _delete_admin_disposition,
    _delete_evolution_out,
    _delete_self_review_out,
    _get_admin_model,
    _log_lane_run_metrics,
    _read_admin_disposition,
    _read_code_review_out,
    _read_self_review_out,
    _stderr_tail_summary,
    _unique_code_review_run_id,
    admin_disposition_path,
    clamp_turn_cap,
    run_administrator,
    run_arbiter,
    run_code_review,
    run_code_fix,
    run_evolution,
    run_impl_ocr,
    run_regression,
    run_self_review,
)

# ── spawn 单源转发与测试缝保留（add-platform-abstraction-layer 5.1）──────
# 本模块 spawn 位点经 pal.spawn_detached 单源（独立进程组纪律上收
# core.platform.linux）。既有测试以三种形态消费/打桩本模块 subprocess 名，
# shadow 形态对三类逐一保真：
# 1. 命名空间整体替换型（9 文件：monkeypatch.setattr(runner_mod,
#    "subprocess", SimpleNamespace(Popen=替身, …))）——spawn 调用 MUST 保持
#    subprocess.Popen 词面经本名字命中桩（pal. 前缀会脱靶到真 pal，替身
#    不生效、读流环卡死）；模块属性整体替换直接接管，不经代理。
# 2. Popen 形态契约型（test_harness_claude_snapshot golden 快照：
#    patch runner.subprocess.Popen 属性后断言 kwargs 含 start_new_session
#    等主树 Popen 键）——spawn 调用点保持 Popen 形态词面
#    （start_new_session= 键），new_session 翻译收编在转发函数内，
#    替身/桩看到的主树键集逐位不变。
# 3. stdlib 模块属性打桩型（test_planner_route_map 超时 fail-open：
#    monkeypatch.setattr(subprocess, "run", ...) 打共享模块属性）——
#    run/PIPE/TimeoutExpired/SubprocessError 不做函数对象快照绑定，
#    __getattr__ 每次透读 stdlib 模块**当前属性值**：桩 setattr 到共享
#    模块后本名照常命中，恢复后自动还原；非打桩期与 stdlib 真身同一
#    对象（modules_contract 身份断言保持）。
# 此 shadow 仅本模块命名空间生效，不触碰共享 subprocess 模块。
_subprocess_stdlib = subprocess


def _popen_via_pal(cmd, *args, **kwargs):
    """spawn 缝转发：收主树 Popen 形态契约（start_new_session= 键），翻译为
    pal 单源 new_session；缺省 False ≡ stdlib Popen 缺省（无独立组）语义。"""
    return pal.spawn_detached(cmd, *args,
                              new_session=bool(
                                  kwargs.pop("start_new_session", False)),
                              **kwargs)


class _SubprocessSeamProxy:
    """subprocess 名 shadow 代理（形态契约见上方分节注释）。"""

    def __getattr__(self, name):
        if name == "Popen":
            return _popen_via_pal
        return getattr(_subprocess_stdlib, name)


subprocess = _SubprocessSeamProxy()  # noqa: F811 —— 测试缝 shadow（见上注）

# ── 路由地图生成（add-planner-efficiency：planner-route-map）─────────────
# 项目声明生成器协议（design D1）：
# - 生成器位于项目根 `bin/gen-route-map.py`（worktree 内，随 impl 分支入库）；
#   执行源优先主树（project_root）同名副本、主树未声明才回退 worktree 副本
#   并 WARNING 留痕（code-review item 57aca24a78db：worktree 副本由
#   implementer agent 直写，属 LLM authored 代码，不无条件取得 daemon 执行面）；
# - 框架以 worktree 为 cwd、单参（worktree 根）调用，stdout 为人类可读
#   Markdown（条目含 `文件:行号` 出处），超时默认 60s；
# - 非零退出/超时/缺生成器 = 失败 fail-open：不阻塞验证管线，记 warning
#   （planner 回退逐轮 grep 现状）。
# - 产物 `<worktree>/.fenix/route-map.md` 以 worktree HEAD 为复用键：
#   HEAD 未变（replan 循环/重验）跳过生成器；HEAD 变更重新生成。
ROUTE_MAP_TIMEOUT_SECONDS = 60
ROUTE_MAP_REL = ".fenix/route-map.md"
ROUTE_MAP_HEAD_MARKER_REL = ".fenix/.route-map-head"
ROUTE_MAP_GENERATOR_REL = "bin/gen-route-map.py"

# ── 派发拦截 error 文案常量（fix-verdict-retry-misattribution D3）────────
# frozen 门 error 文案与 verification.py 的 frozen 判定共用此导出常量（防文案
# 改动使匹配失效）；取消旗标路径沿用 AgentRunResult.cancelled 结构化字段（非
# 字符串匹配），其 error 前缀同样抽为常量以便统改。对外文案与常量抽取前逐字一致。
FROZEN_TERMINATED_ERROR_PREFIX = "spec frozen"
CANCELLED_BY_ADMIN_ERROR_PREFIX = "cancelled by admin"

# 原地重试让位失败的前缀标记（fix-verdict-dedup-resynthesis D4）：重派前状态
# 复查命中（status 迁出本 agent 预期态 / frozen / _cancelled_hold）时返回的
# 语义化失败 error 以此标记开头，消费侧（verification.py 重试派发三分支外的
# 其它失败分支）按温和处置识别为「人工接管让位」而非网关故障。
RETRY_YIELDED_ERROR_PREFIX = "[retry-yielded]"

# ── run 停滞预算复合判停（evo-add-run-stop-loss 2.1，缺省关闭）────────
# 判停阈值常量（120s 级单次往返为 stall 样本；占比与无进展窗经
# agents.run_stall_budget_* 配置，见 core/config.py 单点归一化）。
RUN_STALL_ROUND_SECONDS = 120.0        # 单次往返 ≥120s 计入 stall 样本
RUN_STALL_RATIO_MIN_SAMPLES = 2        # 占比判据最小完成样本数（防单样本退化）
RUN_STALL_RATIO_TRIGGER = 0.5          # stall 占比门槛（达到一半）
# 判停终态 error 前缀（对齐 [retry-yielded] 的「前缀即语义标签」约定）；
# 终态日志与 run jsonl 据此机械识别「判停止损」而非网关故障。
RUN_STALL_BUDGET_ERROR_PREFIX = "[run-stall-budget]"


class RunStallBudgetExceededError(Exception):
    """run 触发停滞预算复合判停时抛出（evo-add-run-stop-loss 2.1）。

    与 RunCancelledError / FrozenTerminatedError 并列的独立终止通道：
    不重试、不计秒挂、不触发 provider 切换、不触发 in-place retry 重派——
    命中即终止整个重试链（否则止损被自动重派放大）。携带 criterion
    （命中判据名：consecutive_slow_rounds / stall_ratio_no_progress）。
    """

    def __init__(self, criterion: str = "", detail: str = ""):
        self.criterion = criterion
        self.detail = detail
        super().__init__(f"run stall budget exceeded ({criterion}): {detail}")

# ── add-timeline-gate-failure-display：门禁归因落 run jsonl 的截断上限 ────
# 门禁归因文案（含 [artifact-structural]/[task-gate] 标签、gate 名与目标路径）
# 落进 run jsonl 前必须先截断：append_run_line 的单行原子性只在行数据不超过
# TextIOWrapper 内部缓冲（默认约 8 KiB）时才成立，超缓冲大行会绕过缓冲分发为
# 多次 raw write，与并发 writer 交错产生半行 JSON（run_files.py:56-71 注释）。
#
# 单位 = **字符（code point）**，MUST NOT 当字节读并按字节截断：实现用字符切片
# ``error[:_GATE_ERROR_TRUNCATE]``，UTF-8 下 1024 字符最坏 ≤4 KiB，仍低于 8 KiB
# 单行缓冲阈值，字符口径即已满足「不外溢」。用例断言口径与之统一为「字符数
# ≤1024 且 UTF-8 编码后 ≤4096 字节」。
_GATE_ERROR_TRUNCATE = 1024

# ── 秒挂冷却到期复诵（evo-add-instant-fail-cooldown-full-lane-gate 2.2）──────
# 到期复诵翻倍次数上限（独立于秒挂连击 count，勿混用）与单次冷却时长封顶
# （秒）：300→600→1200→2400 封顶，防饿死边界——最坏一个封顶窗内必恢复派发
# （design D「兼容与风险」，与既有悬空超时兜底保持足够代差）。翻倍判定本身
# 以「窗内有无新失败」（last_fail_at > cooldown_started_at）为准，指纹字段仅
# 用于续冷却留痕与未来复诵扩展，不阻塞恢复。
_INSTANT_FAIL_MAX_DOUBLINGS = 3
_INSTANT_FAIL_COOLDOWN_CAP_SECONDS = 2400.0

# ── add-impl-code-review-gate：ocr 包装器默认可执行名 ──────────────────
# add-impl-ocr-parallel-lane：消费点随 run_impl_ocr 迁 maintenance_runs.py
# （D2b 规则 3，同 DEFAULT_GATEWAY_MODEL），DEFAULT_OCR_BIN 改由上方导入块
# re-export，保持既有导入路径可用（ocr 可执行文件的默认裸名，包装器
# bin/ocr_review.py 以 os.execvp 解析 PATH）。

# agent_type → spec 预期态（fix-verdict-dedup-resynthesis D4）：该 agent 正在
# 跑时 spec 应处于此态；被人工接管（status 迁移/blocked/frozen 等）后，退避
# 结束的原地重派必须让位（19:48 事故 $4.77 白烧的直接原因）。未列出的
# agent_type 不做 status 判定（保持现状重试语义，fail-open）。
EXPECTED_SPEC_STATUS_BY_AGENT = {
    "implementer": "implementing",
    "fast-track": "implementing",
    "repair": "implementing",
    "planner-judge": "testing",
    "verifier": "testing",
}

# evo-verifier-result-single-source：agent_type → 主树共享文件 role 戳映射。
# _execute_agent 拷回 worktree 根 .fenix-run-result.json 到主树共享
# .fenix/.fenix-run-result.json 时按此注入 role 与 spec 戳，供裁决读侧
# （pm_engine._read_verdict）隔离 implementer 残留（role≠verifier 一律不
# 采信）；未列出的 agent_type（无结果文件契约，如 dispute-judge）不注入
# role 兜底。role 取值 = 实际写者全集：implementer | verifier | planner |
# judge | repair（fast-track 属 implementer 变体，语义同 implementer）。
AGENT_TYPE_TO_ROLE = {
    "implementer": "implementer",
    "fast-track": "implementer",
    "verifier": "verifier",
    "planner-plan": "planner",
    "planner-judge": "judge",
    "repair": "repair",
}

# ── planner 生成节流（add-planner-efficiency：planner-generation-throttle）──
# 配置键 `verify.planner_max_concurrent`：0/缺省=不节流（现状）；正整数=跨
# verify 管线的 planner 阶段级并发上限。信号量在 `run_planner` 入口（design
# D2：全部 planner 路径——完整管线+fast-track+重排——的单一咽喉），一处包裹
# 全覆盖；取消/异常经 try/finally 释放不泄漏。按配置惰性重建（热更新生效）。
#
# 模块级状态（进程内全局）：
# - 多 run 并发（worker 池）共享同一信号量，节流语义是「全框架同时在出题的
#   planner 数」，与派发层 agents.max_concurrent 语义正交（本限制是管线内
#   新增的第二道门，不动 parallelism-config/priority-parallel-scheduler）。
# - 配置读取走 AgentRunner._get_config（每次现读），重建只在上限值变化时发生；
#   值为 0/缺省时信号量为 None（不节流路径零开销）。
_PLANNER_SEMAPHORE: threading.BoundedSemaphore | None = None
_PLANNER_SEMAPHORE_LIMIT: int = 0
_PLANNER_SEMAPHORE_LOCK = threading.Lock()
# 排队等待保活事件节流：每 THROTTLED_WAIT_HEARTBEAT_SECONDS（60 秒）至多写
# 一次 throttled-wait（run 流保持新鲜，防 recovery watch 把「已派发、在持槽
# 等待」误判为 stuck/dispatch_stalled）。
THROTTLED_WAIT_HEARTBEAT_SECONDS = 60.0
# 排队期取消感知切片（code-review item da172f03bf66）：单次 sem.acquire 的超时
# 粒度。若以心跳周期（60s）为单次 acquire 超时，排队期到达的取消请求最迟要等
# 当前 60s 等待超时返回才被感知，取消延迟被放大到分钟级且持续占住排队位；拆成
# 小片循环累计等待，每片超时返回即复查取消旗标。保活心跳节流口径不变。
_PLANNER_THROTTLE_CANCEL_POLL_SECONDS = 5.0

# 主树 verify-progress 目录非其工作区的车道（fix-impl-code-review-writepath D2）：
# 这三条车道的 verify-progress 产物全在 worktree 内或别处——implementer 的
# code-review.json 在 worktree（门读 wt_path、_copyback 单向 worktree→主树）、
# repair 与 implementer 同工作区、spec-review 写 .fenix/spec-review/。主树
# `<project_root>/.fenix/verify-progress` 不是它们的工作区，_run_agent 不再为
# 它们注入 `--add-dir`，只给 verifier/planner/fast-track/dispute-judge/
# administrator/arbiter 等确有主树 verify-progress 落点的车道保留
# （add-arbiter-lane 2.1：arbiter 全链视野取证——daemon 日志/run 归档转录/
# STATE/主树 spec 目录——本就工作在主树，主树 --add-dir 是其职责前提，与
# administrator 同口径；核查点注释清单见 admin_monitor 互斥守卫三处）。
_NO_MAIN_TREE_VERIFY_PROGRESS_LANES = ("implementer", "repair", "spec-review")


def _route_map_head(wt_path: Path) -> str:
    """读取 worktree 当前 HEAD（git rev-parse），失败返回空串（不阻断生成）。"""
    try:
        res = subprocess.run(
            ["git", "-C", str(wt_path), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def ensure_route_map(wt_path: Path, project_root: Path, logger,
                     timeout: float | None = None) -> Path | None:
    """生成/复用 `<wt_path>/.fenix/route-map.md`（HEAD 键控、fail-open）。

    add-planner-efficiency（planner-route-map D1）。执行项目声明生成器
    `bin/gen-route-map.py`（worktree 为 cwd、单参 worktree 根），产物供
    planner prompt 注入（已知入口索引、非穷尽清单）。执行源信任边界
    （code-review item 57aca24a78db）：优先主树（project_root，daemon 管辖、
    不经 impl 分支覆盖）的同名声明副本；仅当主树尚未声明（生成器随 impl
    分支先行入库、未合回主树）时回退 worktree 副本并 WARNING 留痕。

    - 无生成器（主树与 worktree 均未声明）→ None（fail-open，planner
      逐轮 grep 现状）；
    - worktree HEAD 未变且地图已在（.route-map-head 标记一致）→ 复用，
      不重复执行生成器；
    - 生成器非零退出/超时/异常 → warning + None（不阻塞验证管线）。

    Args:
        wt_path: impl worktree 根（生成器执行上下文：cwd 与单参）。
        project_root: 主项目根（执行源首选：主树声明副本优先，见上）。
        logger: 日志器（component=agent_runner）。
        timeout: 生成器单次执行超时（缺省 ROUTE_MAP_TIMEOUT_SECONDS=60s）。

    Returns:
        地图文件路径（存在/生成成功）或 None（fail-open 无地图）。
    """
    # [fenix-ignore:7b0cef897613] or 兜底属留档风格点——当前全部调用方传正值或不传，参数未开放给配置/外部输入，0 秒超时对子进程生成器无意义
    timeout = timeout or ROUTE_MAP_TIMEOUT_SECONDS
    wt_generator = Path(wt_path) / ROUTE_MAP_GENERATOR_REL
    if not wt_generator.is_file():
        logger.debug(
            "agent_runner",
            f"route-map: 项目未声明生成器 {ROUTE_MAP_GENERATOR_REL} — fail-open",
        )
        return None
    # 执行源信任边界收敛（code-review item 57aca24a78db）：生成器属 LLM
    # authored 代码且 impl worktree 由 implementer agent（bypassPermissions）
    # 直写，worktree 副本不能无条件取得 daemon 进程执行面。默认执行主树
    # （project_root）同名声明副本；主树尚未声明时回退 worktree 副本并
    # WARNING 留痕（内容不受主树托管，留审计线索）。失败处理口径不变
    # （fail-open，不阻断 planner 派发）。
    generator = Path(project_root) / ROUTE_MAP_GENERATOR_REL
    if generator.is_file():
        generator_source = "主树"
    else:
        generator = wt_generator
        generator_source = "worktree"
        logger.warning(
            "agent_runner",
            f"route-map: 主树未声明生成器，回退执行 impl worktree 副本"
            f"（agent 可写，内容不受主树托管）: {generator}",
        )
    out = Path(wt_path) / ROUTE_MAP_REL
    marker = Path(wt_path) / ROUTE_MAP_HEAD_MARKER_REL
    head = _route_map_head(wt_path)
    # HEAD 键控复用：地图与 HEAD 标记同时存在且标记 == 当前 HEAD → 跳过生成器
    if head and out.is_file() and marker.is_file():
        try:
            if marker.read_text(encoding="utf-8").strip() == head:
                logger.debug("agent_runner", f"route-map: HEAD 未变复用 {out}")
                return out
        except OSError:
            pass
    try:
        result = subprocess.run(
            [sys.executable, str(generator), str(wt_path)],
            capture_output=True, text=True, timeout=timeout,
            cwd=str(wt_path),
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "agent_runner",
            f"route-map 生成器超时（>{int(timeout)}s）— fail-open: {generator}",
        )
        return None
    if result.returncode != 0:
        logger.warning(
            "agent_runner",
            f"route-map 生成器失败（exit={result.returncode}）— fail-open: "
            f"{generator}\n{(result.stderr or '').strip()[:300]}",
        )
        return None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        # 原子写（对齐 _copyback_run_result._write_atomic 手法）：write_text
        # 直接覆盖写在中途崩溃/磁盘满时残留截断地图，而上方复用检查只验
        # marker 内容与 out.is_file()、不验地图完整性——截断地图会被 HEAD
        # 键控复用且永不重生成；mkstemp+os.replace 保证发布点前后全有全无。
        # 次序保持先地图后标记（标记是复用判据，必须最后落）。
        atomic_write_text(out, result.stdout, apply_mode=False, fsync_parent=False)
        if head:
            atomic_write_text(marker, head, apply_mode=False, fsync_parent=False)
    except OSError as e:
        logger.warning("agent_runner", f"route-map 写入失败（fail-open）: {e}")
        return None
    # text=True 下 result.stdout 是 str，len() 为字符数；按 utf-8 编码统计
    # 真实字节数（与 write_text 落盘体积同口径），避免排障估算产物体积被误导。
    logger.info(
        "agent_runner",
        f"route-map 生成完成（{generator_source}副本执行）: {out}"
        f"（{len(result.stdout.encode('utf-8'))} 字节, "
        f"HEAD={head[:12] or 'unknown'}）",
    )
    return out

# ── 轮次上限活性感知续期（add-turn-limit-anchor-c design D2）────────────────
# 轮询环判定 run 触达 max_turns 上限时，按封闭决策矩阵（分支提交活性 / 尾部
# 窗口 tool_result 流量活性）判定续期或终止——有活性且续期未达封顶 → extend
# 上限量；无活性或封顶 → kill + 锚点 C 收口。机制与超时路径
# _supervision_deadline_action（improve-run-lifecycle-governance D3）同构。
# 参数依据（design D2）：每次续期步长 = max_turns 的 25%（400 → +100 轮），
# 封顶 2 次（理论最大 600 轮）——保守取值：无活性 run 一次都续不到，最坏墙钟
# 增幅 = 200 轮 ≈ +26-42min，仅对真活性 run 发生。配置常量落模块级（不进
# config.yaml，参照 AGENT_TERMINATE_GRACE_SECONDS 先例——框架生命周期内部
# 治理参数，后续有需求再暴露配置）。活性判定窗口复用延迟采样口径（60s）。
TURN_EXTENSION_STEP_FRACTION = 0.25
TURN_EXTENSION_MAX = 2
TURN_EXTENSION_WINDOW_SECONDS = 60.0

# 实现车道 agent_type 集合（evo-add-impl-run-budget-sizing D6）：轮数预算
# sizing（_impl_turn_budget）与 kill_early 末位扩容守卫（_turn_limit_action）
# 仅对实现车道生效——dispute-judge / spec-review 等评审与裁决车道 run 内
# 勾选进度恒零，不限车道则 kill_early 开启项目内必被误杀。与
# _salvage_impl_result 的实现车道判定同口径。
IMPL_LANE_AGENT_TYPES = ("implementer", "fast-track")

# 收尾宽限适用车道集合（evo-add-admin-run-wrapup-contract 1.1）：与上方
# IMPL_LANE_AGENT_TYPES 平行的「非实现车道」枚举。轮数/墙钟末次扩容点对
# 该集合内且 run 内自建任务全部 completed 的 run 发一次性收尾宽限（处置
# 记录收尾保护——admin-pack2-official-encoder-1791196033 在写最终记录的
# 瞬间被轮数上限击杀的事故修复）。实现车道（IMPL_LANE_AGENT_TYPES）不在
# 其中：其预算/早停由 kill_early 与 sizing 管辖，两集合不相交（design
# 「与 D6 早停不互相触发」）；impl-ocr 属实现族语义，同此理由有意排除。
# 判据自带收窄：run 无 TaskCreate 记录（清单为空）不触发，故集合覆盖面
# 宽于实际触发面（planner/verifier 等极少建任务的车道天然不触发）。
WRAPUP_GRACE_AGENT_TYPES = (
    "administrator",
    # add-arbiter-lane 2.1：全局决策者车道同属处置族（非实现车道）——调查
    # 报告收尾与 admin 处置记录同享一次性收尾宽限；不在 IMPL_LANE_AGENT_TYPES
    # （两集合不相交，design「与 D6 早停不互相触发」）。
    "arbiter",
    "dispute-judge",
    "spec-review",
    "self-review",
    "code-review",
    "code-fix",
    "verifier",
    "tester",
    "planner-plan",
    "planner-judge",
    "planner",
    "repair",
    "knowledge-distiller",
)

# 墙钟侧宽限折算下/上限（秒）（evo-add-admin-run-wrapup-contract 1.2）：
# 发放量 = 宽限轮数 × 该 run 近期平均每轮墙钟，clamp 到本区间——下限防
# 「每轮 3s 的快车道 run 折算出 60s 宽限」形同虚设，上限防慢车道折算出
# 数小时级单笔宽限（总墙钟仍受 absolute_max + 一次性抬升约束，见
# _supervision_deadline_action 的 grace lift 注记）。
WRAPUP_GRACE_MIN_SECONDS = 300.0
WRAPUP_GRACE_MAX_SECONDS = 3600.0


def _bookkeeping_tool_share(tool_metrics: dict | None) -> float | None:
    """整 run 累计簿记占比（evo-add-impl-run-budget-sizing 2.2，design D5）。

    ``TaskCreate+TaskUpdate`` 占全部工具调用比，从 ``_run_agent`` 已维护的
    ``tool_metrics`` 直方图派生（整 run 累计、无尾窗粒度——与 proposal 实证
    口径一致）；工具调用总数为 0 时记 None（无法判定不注记）。直方图键即
    转录 tool_use content block 的工具名。纯读侧派生，不重扫转录。
    """
    hist = (tool_metrics or {}).get("tool_uses")
    if not isinstance(hist, dict):
        return None
    # code-review item 7923d95ae87d：先快照再迭代——stdout 读线程会并发向该
    # 直方图插入新工具名键（_run_agent 读侧 tool_uses 累计处），边迭代边被
    # 他线程插新键会抛 RuntimeError(dictionary changed size during iteration)，
    # 落入轮询环 except 把健康 run 误判为 run thread crashed。单次 dict 拷贝
    # 由 GIL 保证原子，快照后的迭代与写侧解耦。
    hist = dict(hist)
    total = sum(v for v in hist.values() if isinstance(v, (int, float)))
    if total <= 0:
        return None
    booked = sum(v for k, v in hist.items()
                 if k in ("TaskCreate", "TaskUpdate")
                 and isinstance(v, (int, float)))
    return booked / total

# _run_agent 的 stderr 环形缓冲容量（code-review item 0cbb6c8176cd）：与 stdout
# 同治理（stdout 已不累积，item 85d9e72b64b3），只保留近期行供 _denoise_stderr
# 拼装 error 文本与瞬断分类（classify_transient_error）使用，不随 run 时长无界
# 增长。取值依据：error 文本取末 5 行、瞬断分类按全量文本匹配 switch pattern，
# 正常 run 的 stderr 远低于该量级；子进程失控刷 stderr 时更早的行本就被噪音
# 淹没，截断不影响死因归因。
_STDERR_TAIL_MAX_LINES = 500

# ── extension 末位自动保全（add-fast-track-scale-precheck D3）────────────────
# fast-track 超时预算用尽前（extension #2 收尾前）自动触发一次 WIP checkpoint
# 保全：已完成轮次的工作不随超时无保全作废。触发条件为『extension 末位窗口』
# ——run 剩余时间进入该提前量（supervision deadline - now < 该值）判定进入末位，
# 先调 commit_wip_checkpoint（消息契约 fenix(wip): checkpoint extension-tail <spec>）
# 再走既有超时收口。提前量取值 30min：与 SUPERVISION_DEFAULTS 的单次续期
# extension_seconds=1800 对齐（proposal「如剩余时间窗口 <30min」），末位窗口恰好
# 覆盖最后一个 extension 的收尾段。配置常量落模块级（不进 config.yaml，参照
# TURN_EXTENSION_WINDOW_SECONDS 先例——框架生命周期内部治理参数）。
EXTENSION_TAIL_WINDOW_SECONDS = 1800.0

def _default_ts_parser(entry: dict):
    """默认 timestamp 解析器：委托 core.agent_runner.latency 实现（D4）。"""
    return _latency_default_ts_parser(entry)


def _metrics_latency(stall_latency) -> "dict | None":
    """终态 run_metrics 行 latency 实参归一（evo-add-api-stall-disposition-closeout 1.2）。

    公共透传 helper（design D1：两条终态链同修、避免散改漂移）：把 ``_run_agent``
    返回 5 元组第 5 元素（run 末延迟摘要 stats）归一为 ``_log_run_metrics`` 的
    ``latency`` 实参——dict 原样透传；其余（``_run_agent`` 抛出路径的 None、
    异常形态）一律归 None，由 ``_log_run_metrics`` 既有零样本回退
    （latency_rounds=0 / latency_stalls=0 / latency_max=None）兜底，零样本
    回退语义保持不变。非成功终态的全部 ``_log_run_metrics`` 调用点经本 helper
    透传；``_run_agent`` 之前早退的调用点无样本上下文（实参即 None），同样
    走零样本回退。
    """
    if isinstance(stall_latency, dict):
        return stall_latency
    return None


# evo-code-fix-api-timeout-salvage 1.1：CLI 合成的单轮 API 请求超时终态文本
# （超长单请求超时 → CLI 写出该文本并以 Exit 1 终局）。
API_TIMEOUT_RESULT_TEXT = "Request timed out"


def is_api_timeout_signature(last_result) -> bool:
    """判别末次 result 事件是否单轮 API 请求超时签名（evo-code-fix-api-timeout-salvage 1.1）。

    两形态命中（判别单源，车道层只读标记不重复解析，design D1）：
    - 末次 result 事件 ``terminal_reason == "api_error"``（结构化终态标记）；
    - result 文本含 CLI 合成的 "Request timed out"（synthetic 超时文本）。

    ``last_result`` 为空（崩溃/强杀路径无 result 事件）恒 False——超时强杀有
    自己的异常通道（timeout_error / turn_limit_error），不落入本判别。
    """
    if not last_result:
        return False
    if str(last_result.get("terminal_reason") or "") == "api_error":
        return True
    return API_TIMEOUT_RESULT_TEXT in str(last_result.get("result") or "")


@dataclass
class _AttemptState:
    """attempt 周期共享状态对象（design D3）。

    承载 `_execute_agent_inner` 内跨块共享的局部标量，替代「十几个标量的
    隐式元组」直接传参。逐字段映射原局部变量读写点，MUST NOT 改变读写
    顺序或作用域（等价搬移）；状态对象生命周期限于本函数（attempt 循环
    期间），MUST NOT 提升为实例属性（避免跨 run 泄漏）。

    ⚠️ usage_info 暂不回写：真实源在 _execute_agent_inner 的同名局部变量
    （见字段处标注，code-review item 41e028ab3b35）——后续方法提取把读写点
    迁到 st 侧前 MUST 先补齐回写点，否则会拿到初始 dict 的陈旧值。

    已知豁免（code-review item f5aa32e39316）：产物门失败路径有意保留
    _run_agent 实测 usage（区别于早期抛错按 0 计），若下一 attempt 经顶部
    守卫（frozen/取消/chain_exhausted/熔断等）早退 return，该实测 usage 因
    无回写点在 attempt 顶 reload 时仍取建态初值、未入账即丢弃
    （_accumulate_token_usage 仅在 _finalize_success / _exhausted_result
    两收口调用）——此窄路径漏账登记为已知豁免，不做回写+终态外口补累加：
    回写会改变取消/冻结路径「usage 按 0 不入账」的既定观测语义，且成功/
    失败两收口同经 finally 需另引入「已入账」旗标防双计，风险大于收益。

    turns 同属该豁免（code-review item 59b80650a12b）：字段与 usage_info
    同为「建态初值 + attempt 顶 reload、全文件无回写点」，_run_agent 实测
    num_turns 只活在同名局部变量——上一 attempt 已产生真实轮数而下一
    attempt 顶部早退（frozen/取消/接管让位）或 _prepare_worktree 终态失败
    时，_log_run_metrics 按 0 记账、run 级指标行 turns 失真。修正方向
    （_run_agent 返回后回写 st）与上方 usage 豁免同理：会翻转取消/冻结
    路径「按 0 记账」的既定观测语义并有双计风险，维持现状仅登记。

    session_id / session_provider / transient_retries / resume_failures
    死字段已删除（code-review item 41e028ab3b35 / 5bea5c21acee）：建态后
    无回写点也从不读取，真实状态只活在同名局部变量里。
    """

    # 当前 attempt 使用的 worktree 路径（读 53 次，最高频共享标量）
    wt_path: Optional[Path] = None
    # 本轮候选 provider 名（链选择前 None，供 frozen 提前返回使用）
    provider_name: Optional[str] = None
    # 当前模型名
    model: Optional[str] = None
    # run 级链指针（design D1）：仅本次 run 的 attempt 间记忆切换进度，跨 run
    # 由 _select_chain_candidate 重新选点。-1 表示尚未选定
    chain_cursor: int = -1
    # ⚠️ 暂不回写、真实源在局部变量（code-review item 41e028ab3b35）：
    # usage_info 建态后无回写点，真实状态只活在 _execute_agent_inner 的同名
    # 局部变量里（_run_agent 返回的 usage_info 经局部变量流转）。字段仅承载
    # 建态初值供顶部别名读取，MUST NOT 把读写点迁到 st 侧（会拿到初始 dict）。
    # transient_retries / resume_failures / session_id / session_provider 字段
    # 已移除（建态后从不回写也从不读取的死字段，code-review item
    # 41e028ab3b35 / 5bea5c21acee）：真实状态是 _execute_agent_inner 的局部
    # 变量（session 经 _run_agent 返回值与续跑提取回填），与状态对象无关。
    # worktree-reuse：fast-track 终态失败保留的复用遗产路径
    kept_wt_path: Optional[Path] = None
    # add-run-cancel D3/D5：本轮 run 是否被人工取消
    cancelled_flag: bool = False
    cancel_reason: str = ""
    # add-freeze-stop-inflight-agents D1：本轮 run 是否因 spec 冻结被终止
    # （与 cancelled_flag 并列、互不读写——dispatch 据此写 _frozen_hold
    # 而非 _cancelled_hold）。
    frozen_terminated_flag: bool = False
    # evo-add-run-stop-loss 2.1：本轮 run 是否因停滞预算判停被终止
    # （与 frozen_terminated_flag 并列：不重试、终止整个重试链）
    stall_budget_flag: bool = False
    # shutdown-interrupted 守卫（2026-09-09 事故）
    shutdown_interrupted: bool = False
    # run 终态指标落盘需 usage_info（早夭分支引用前初始化，unobserved 语义）
    usage_info: dict = field(default_factory=dict)
    # 同上：预检早夭分支无 turns 值，统一顶部初始化
    turns: int = 0
    # 用于 "provider switched" 跨 attempt 打点
    last_provider_used: Optional[str] = None
    # design D3：上次 attempt 实际使用的模型名（model_changed 日志留痕）。
    # run 级生命周期（跨 attempt 记忆、run 结束即弃）——原为 AgentRunner 实例
    # 属性，并发 run 共享实例使 A run 写入被 B run 读作「上次模型」、model_changed
    # 日志跨 run 串扰（code-review item 62847f876c87），故与 last_provider_used
    # 同置 st、生命周期口径一致。
    last_model_used: Optional[str] = None
    # add-impl-selfcheck-model-probe（2.1/2.2）：本 run 内 unrecognized_model
    # 拒模型命中计数（全链不可用归因里报告规模用）与「链尾仍被拒」旗标
    # （置位后 attempt 预算立即收场——对同一拒模型再起必败进程是纯浪费）。
    chain_reject_hits: int = 0
    chain_rejected_exhausted: bool = False
    # spec 锁 owner 归属（fix-worktree-lock-release-degrade-gate D1/D2）：
    # 本 run 链最近一次经 create() 成功取得 worktree 时登记的持锁 run_id
    # （attempt_run_id 形态）。终态收尾据此做 owner 校验释放——跨 attempt
    # 复用（attempt 1 持锁、attempt 2+ reuse 不再 create）后终态，仍能以
    # 原始 owner 命中。None = 本链从未经 create 取得（继承/repair 载体等），
    # 终态不发起释放（不传 owner 的释放会误放他人锁，禁用）。
    lock_owner_run_id: Optional[str] = None


# 派发前连通预检顺延异常前缀（单源，code-review item 66ae52298a43）：
# _dispatch_connectivity_preflight 抛出的 RuntimeError 以本前缀开头；
# _execute_agent_inner catch-all 与车道候选环（_run_agent_with_chain_failover）
# 两处豁免通道共享同一常量防文案漂移。
CONNECTIVITY_PREFLIGHT_DEFERRED_PREFIX = (
    "dispatch deferred: connectivity preflight failed"
)


def _attach_candidate_context(exc: Exception, provider_name, model_override,
                              chain_index: int, chain_len: int,
                              failed_candidates: list) -> None:
    """车道候选环失败归因上下文挂载（add-maintenance-lane-provider-failover）。

    把「最后尝试候选 provider/model 与链信息」additive 挂到上抛异常——车道
    except 块据此回填终态归因的 provider 维度与 429 重派意图的链信息
    （R5/R6）。已挂载的字段不覆盖；异常对象不可挂属性（个别 C 层异常）时
    静默跳过，不影响原样上抛语义。
    """
    try:
        if getattr(exc, "provider_name", None) is None:
            exc.provider_name = provider_name
        if getattr(exc, "model_override", None) is None:
            exc.model_override = model_override
        exc.chain_index = chain_index
        exc.chain_len = chain_len
        exc.failed_candidates = list(failed_candidates)
    except Exception:  # noqa: BLE001 — 挂载失败不改变上抛语义
        pass


class AgentRunner:
    """
    Execute Agents via claude CLI subprocess.

    Manages retry logic, run limits, and result tracking.
    """

    # shutdown 守卫信号（shutdown-interrupted guard）：daemon 关停入口置位
    # （fenixd.shutdown），时序上早于一切子进程 SIGTERM——attempt 循环失败分支
    # 据此把「框架主动终止」与「网关瞬断」区分开。类属性缺省 False：绕过
    # __init__ 的测试构造（__new__）无需逐处补默认。
    shutting_down = False

    # ── 门面转发注册表（refactor-facade-delegation D2 / facade-inventory.md）──
    # 实例式转发（52 个）：{门面方法名: (子对象属性名, 目标方法名)} 或
    # {门面方法名: self 首参模块函数}。子对象属性为惰性 property（`_liveness`
    # 等，正常查找命中不触发 `__getattr__`），经 `getattr(self, 子对象属性名)`
    # 触发惰性构造；`__getattr__` 返回 `getattr(子对象, 目标方法名)`/partial。
    # 注册表以源码内联 dict 声明（静态可读）；未知名 MUST `raise AttributeError`
    # （hasattr/getattr(..., default) 语义正确）；dunder 名 MUST NOT 转发。
    _FORWARDER_REGISTRY: dict[str, object] = {
        "_build_prompt": ("_prompt_builder", "_build_prompt"),
        "_build_legacy_section": ("_prompt_builder", "_build_legacy_section"),
        "_legacy_dirty_snapshot": ("_prompt_builder", "_legacy_dirty_snapshot"),
        "_scenario_freeze_section": ("_prompt_builder", "_scenario_freeze_section"),
        "_interaction_contract_section": ("_prompt_builder", "_interaction_contract_section"),
        "_triage_recheck_section": ("_prompt_builder", "_triage_recheck_section"),
        "_verdict_rejection_section": ("_prompt_builder", "_verdict_rejection_section"),
        "_circuit_state": ("_provider_circuit", "_circuit_state"),
        "is_circuit_open": ("_provider_circuit", "is_circuit_open"),
        "is_switch_cooldown": ("_provider_circuit", "is_switch_cooldown"),
        # add-code-review-concurrency-and-429-resilience：限流冷却到期时刻查询
        # （ratelimit_redispatch 意图登记消费）
        "switch_cooldown_until": ("_provider_circuit", "switch_cooldown_until"),
        "_record_switch_cooldown": ("_provider_circuit", "_record_switch_cooldown"),
        # evo-quota-reset-dispatch-freeze 2.1：候选链冻结画像查询（queue 派发
        # 闸门与 chain_exhausted 配额归因共用同一判据单源）
        "provider_chain_freeze_report": ("_provider_circuit", "chain_freeze_report"),
        # add-impl-selfcheck-model-probe（2.1）：拒模型识别告警经组件单点，
        # 门面转发保持与其它 provider 记账原语同机制。
        "_record_unrecognized_model": ("_provider_circuit", "record_unrecognized_model"),
        "_write_provider_marker": ("_provider_circuit", "_write_provider_marker"),
        "_record_daily_provider_attempt": ("_provider_circuit", "_record_daily_provider_attempt"),
        "_circuit_open_error": ("_provider_circuit", "_circuit_open_error"),
        "_record_provider_4xx": ("_provider_circuit", "_record_provider_4xx"),
        "_record_provider_probe": ("_provider_circuit", "_record_provider_probe"),
        "record_transient_break": ("_provider_circuit", "record_transient_error"),
        "is_global_transient_break_active": ("_provider_circuit", "is_global_transient_break"),
        # evo-fix-transient-break-unseal-backoff 1.2：解封节奏闸态/单条准入/
        # 错峰积压放完回调（engine 门面经同名方法消费，fail-open 口径见彼处）。
        "transient_unseal_gate": ("_provider_circuit", "transient_unseal_gate"),
        "admit_unseal_dispatch": ("_provider_circuit", "admit_unseal_dispatch"),
        "note_unseal_release_drained": ("_provider_circuit", "note_release_drained"),
        "is_signal_kill_cooldown": ("_provider_circuit", "is_signal_kill_cooldown"),
        "signal_kill_cooldown_until": ("_provider_circuit", "signal_kill_cooldown_until"),
        "_signal_kill_counts": ("_provider_circuit", "signal_kill_counts"),
        "_record_signal_kill": ("_provider_circuit", "record_signal_kill"),
        "_accumulate_token_usage": ("_token_accountant", "_accumulate_token_usage"),
        "_check_token_budget": ("_token_accountant", "_check_token_budget"),
        "_send_token_alert": ("_token_accountant", "_send_token_alert"),
        "_record_verify_progress_tokens": ("_token_accountant", "_record_verify_progress_tokens"),
        "_v2_ensure_state": ("_v2_server", "_v2_ensure_state"),
        "_v2_launch_for_worktree": ("_v2_server", "_v2_launch_for_worktree"),
        "_v2_inject_env": ("_v2_server", "_v2_inject_env"),
        "_v2_stop_for_worktree": ("_v2_server", "_v2_stop_for_worktree"),
        "_v2_stop_all": ("_v2_server", "_v2_stop_all"),
        "has_live_attempt": ("_liveness", "has_live_attempt"),
        "sweep_dangling_runs": ("_liveness", "sweep_dangling_runs"),
        "_pgrep_live_attempt": ("_liveness", "_pgrep_live_attempt"),
        "_stream_recent": ("_liveness", "_stream_recent"),
        # evo-spec-concurrency-flight-guard D0：共享「在飞评审 run」判定
        # （引擎/队列两处派发落点经门面访问，避免第二套漂移实现）
        "reviewer_in_flight": ("_liveness", "reviewer_in_flight"),
        "note_run_extension": ("_liveness", "note_run_extension"),
        "get_extension_baseline": ("_liveness", "get_extension_baseline"),
        "_liveness_snapshot": ("_liveness", "_liveness_snapshot"),
        "_judge_liveness": ("_liveness", "_judge_liveness"),
        "_supervision_settings": ("_liveness", "_supervision_settings"),
        "_supervision_judge_timeout": ("_liveness", "_supervision_judge_timeout"),
        "_supervision_deadline_action": ("_liveness", "_supervision_deadline_action"),
        "wait_for_running_agents": ("_liveness", "wait_for_running_agents"),
        "run_administrator": run_administrator,
        # add-arbiter-lane 2.1：全局决策者车道同走门面（对齐 run_administrator
        # 先例——orchestrator 侧经 runner.run_arbiter(trigger) 派发，测试以
        # 实例属性打桩有效）。run_arbiter 实现同迁 maintenance_runs.py，
        # 车道终态指标行由其内部 _log_lane_run_metrics 收尾。
        "run_arbiter": run_arbiter,
        "run_self_review": run_self_review,
        "run_evolution": run_evolution,
        "run_code_review": run_code_review,
        # code-review 车道三 helper 同走门面（code-review item 0c9577c146d9）：
        # run_code_review 内部经 runner.<helper> 调用（实例属性打桩有效）——
        # 直接调模块函数会绕过 __getattr__，打桩被静默忽略。
        "_unique_code_review_run_id": _unique_code_review_run_id,
        "_read_code_review_out": _read_code_review_out,
        "_accumulate_code_review_tokens": _accumulate_code_review_tokens,
        # add-code-review-auto-fix（task 6.4）：code-fix 运维车道同处注册。
        # 两条派发通道预算/计数口径不同（code-review item d7ef500f9b91）：
        # - run_code_fix 转发表车道：不经 _execute_agent（不占 spec 维度预算、
        #   不计入每日 agent run 计数），仅经本转发表被编排器调用；
        # - fastlane 轻量车道（evo-fix-fastlane-items-dispatch 1.1）：fastlane
        #   经 _execute_agent(spec_name, "code-fix", ...) 走标准 attempt 循环，
        #   与常规 agent 同口径——受 _check_daily_limit 闸门、_finalize_success
        #   的 _daily_run_count 自增与 _accumulate_token_usage(spec_name) 入账，
        #   「不占预算/不计日限」的豁免对该通道不成立。
        # token 归账 helper 同注册（code-review item 4f76ed361dfb，对齐上方
        # _accumulate_code_review_tokens 门面先例——run_code_fix 内部经
        # runner.<名> 调用，D2b 规则 2，实例属性打桩有效）。
        "run_code_fix": run_code_fix,
        "_accumulate_code_fix_tokens": _accumulate_code_fix_tokens,
        "run_regression": run_regression,
        # add-impl-ocr-parallel-lane（任务 3.1/3.2）：ocr 审查车道同处注册——
        # 不走 _execute_agent（不占 spec 预算、不计每日 run 计数），仅经本
        # 转发表被派发接线（queue join 评估）调用。
        "run_impl_ocr": run_impl_ocr,
        "_get_admin_model": _get_admin_model,
        "_check_agent_result_artifact": _check_agent_result_artifact,
        "_check_impl_code_review_artifact": _check_impl_code_review_artifact,
        "_check_impl_result_artifact": _check_impl_result_artifact,
        # add-quality-gates-visibility：quality-gates.json 宽松对账（仅 WARNING，
        # 零拦截——登记供门面转发，与其它 _check_* 同机制）
        "_check_quality_gates_soft": _check_quality_gates_soft,
        # evo-add-host-change-governance 2.3：run-result host_changes 汇总字段
        # 警告级校验（fail-open，缺失不拒绝结果）——同机制门面转发。
        "_check_host_changes_summary_soft": _check_host_changes_summary_soft,
        "_check_success_completion": _check_success_completion,
        "_check_partial_consistency": _check_partial_consistency,
        "_check_taskupdate_crosscheck": _check_taskupdate_crosscheck,
    }

    def __getattr__(self, name: str):
        """门面转发统一委托（refactor-facade-delegation D1/D2）。

        注册表内实例式转发经此解析；未知名 / dunder 名 `raise AttributeError`。
        惰性 property（`_liveness` 等）是类属性，正常查找命中，不会走到这里。"""
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}")
        target = type(self)._FORWARDER_REGISTRY.get(name)
        if target is None:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}")
        if isinstance(target, tuple):
            sub_attr, meth = target
            return getattr(getattr(self, sub_attr), meth)
        return functools.partial(target, self)

    def __dir__(self):
        """IDE 补全增强（refactor-facade-delegation Open Question / tasks 5.1）：
        返回既有属性 + 注册表键，缓解 `__getattr__` 委托下 dir() 不显示转发名。"""
        return sorted(set(super().__dir__()) | set(type(self)._FORWARDER_REGISTRY))


    # ── 静态式转发类级别名（refactor-facade-delegation D7 / tasks 3.3）──
    # 首参非 self 的 @staticmethod 式转发（12 个）与目标不以 self 为首参的
    # 模块函数转发（3 个：_read_admin_disposition / _read_self_review_out /
    # _check_artifact_json_file）MUST NOT 走实例 __getattr__ 的 partial 路径
    # （partial 会多注一个 self → TypeError）；以类级别名保留 `Cls.<名>` 与
    # `self.<名>` 两条解析路径（staticmethod 描述符经类/实例访问返回原函数，
    # 不重复签名、无 docstring，spec「双份签名不再存在」）。
    _entry_is_tool_result = staticmethod(_entry_is_tool_result)
    _format_gap_list = staticmethod(_format_gap_list)
    _invalid_completed_ids = staticmethod(_invalid_completed_ids)
    _read_init_tools = staticmethod(_read_init_tools)
    parse_api_error_status = staticmethod(ProviderCircuit.parse_api_error_status)
    classify_switch_error = staticmethod(ProviderCircuit.classify_switch_error)
    # add-code-review-concurrency-and-429-resilience：429 限流分类与切换类同源转发
    classify_ratelimit_error = staticmethod(ProviderCircuit.classify_ratelimit_error)
    # evo-quota-reset-dispatch-freeze 1.1：限流报文重置时刻解析同源转发
    parse_quota_reset_epoch = staticmethod(ProviderCircuit.parse_quota_reset_epoch)
    classify_unrecognized_model_error = staticmethod(
        ProviderCircuit.classify_unrecognized_model_error)
    classify_transient_error = staticmethod(ProviderCircuit.classify_transient_error)
    _summarize_snapshot = staticmethod(LivenessSupervisor._summarize_snapshot)
    _parse_verdict_json = staticmethod(LivenessSupervisor._parse_verdict_json)
    _resumable_session_id = staticmethod(SessionTracker._resumable_session_id)
    _extract_session_id = staticmethod(SessionTracker._extract_session_id)
    _extract_usage_info = staticmethod(SessionTracker._extract_usage_info)
    # 目标不以 self 为首参（模块函数转发，非注入）
    _read_admin_disposition = staticmethod(_read_admin_disposition)
    _read_self_review_out = staticmethod(_read_self_review_out)
    _check_artifact_json_file = staticmethod(_check_artifact_json_file)

    # ── run 级 adapter 解析（code-review item 8e8c974197cd）─────────────
    # 取值口径对齐 _run_agent spawn 装配侧（bb55449a1a7b，7706-7709）：按
    # 归一化 base run_id 查 _execute_agent 预登记的 _run_resolved_adapter；
    # 无登记（直调一次性车道 / 测试替身 / 极早路径）回退进程级
    # get_current_adapter()。错误判别读点不直读进程级全局——harness 在
    # claude/dsh 间热切换且存在在飞 run 时，全局可能已是别的 run 的
    # adapter（配置热更新窗口内 set_current_adapter 以最后一次为准），
    # dsh 特有死会话文案落到 claude 判别器则谓词恒 False。
    def _resolved_adapter_for_run(self, run_id: str | None = None):
        """按 run 取派发点解析的 adapter；无 run 上下文/无登记回退进程级全局。"""
        if not run_id:
            return get_current_adapter()
        _resolved = getattr(self, "_run_resolved_adapter", {}).get(
            self._normalize_run_id(run_id))
        return (_resolved if _resolved is not None
                else get_current_adapter())

    # ── resume 死 session 判定（单一真源，code-review item 3b795bcc82c7）──
    # attempt 环（弃用死 session 换新重跑）与瞬断分类（排除在网关瞬断之外）
    # 两处 MUST 恒等共用本谓词，防口径分裂漂移。
    def _is_resume_dead_session(self, error: str,
                                run_id: str | None = None) -> bool:
        """error 是否为 resume 死 session（会话已失效、续跑必秒挂）。

        claude 通道：字面量 ``No conversation found with session ID``（上一次
        attempt 切换 provider 后 session 留在旧 CLAUDE_CONFIG_DIR）；
        dsh 通道（add-dsh-adapter-integration 4.1）：``--session-id`` 严格采纳
        失败（未知 id/被持有/cwd 不符）经 adapter duck-typing
        ``is_resume_dead_error`` 判别——claude 无该方法，既有字面判定零改动。
        判别 adapter 按 run 取（code-review item 8e8c974197cd）：读进程级
        全局会在 harness 热切换窗口取到别的 run 的 adapter——dsh 死会话
        文案被 claude 判别器评估则谓词恒 False，死 session 不被清除，后续
        attempt 带死 id ``--resume`` 反复秒挂烧尽重试预算；run_id 缺省
        None（无 run 上下文的调用）保持进程级全局回退不变。
        """
        if not error:
            return False
        _resume_dead_check = getattr(
            self._resolved_adapter_for_run(run_id),
            "is_resume_dead_error", None)
        return (
            "No conversation found with session ID" in error
            or (_resume_dead_check is not None
                and _resume_dead_check(error)))

    def __init__(self, config: dict, worktree_manager, state_machine,
                 project_root: Path, logger):
        self.config = config
        self.worktree_manager = worktree_manager
        self.state_machine = state_machine
        self.project_root = project_root
        self.logger = logger

        # 在跑 agent 登记表（run_id → Popen）。跨线程共享（fix-admin-run-blocks-
        # mainloop tasks 4.4）：admin run 在 worker 池线程登记/摘除，主循环派发的
        # implementer/verifier 在主线程登记；liveness 监督与 shutdown 关停均以
        # list(...) 快照迭代、pop 带 default——全部单键原子操作，无读改写竞态，
        # 不加锁（持锁跨 grace 等待窗口反而引入死锁面）。
        # _daily_run_count 为跨 run 共享计数：_finalize_success 在 run-worker
        # 线程（worker 池，多 run 并发）执行 += 1（读-改-写三步），故以
        # _daily_count_lock 互斥——否则并发自增互相丢失更新会少记，放宽
        # agents.daily_run_limit 软护栏（code-review item 152ca97a293a）。
        # admin run 不经过该自增路径。
        self._running_agents: Dict[str, subprocess.Popen] = {}
        self._daily_run_count = 0
        # 人工取消旗标集合（add-run-cancel D1）：键为基础 run_id（已剥 -a<n>
        # attempt 后缀）。由 cancel_run 登记、_run_agent 轮询环/attempt 循环
        # 顶部消费、run 收尾清理。跨线程共享（dashboard/daemon 线程写、worker
        # 线程读），以独立锁保护——锁协议口径（code-review item ca1907460e27）：
        # 写侧与成对维护（cancel_run 登记写、_cancel_clear/_cancel_flags_gc
        # 清理、_cancel_is_requested 判定）持 _cancel_requested_lock；
        # _cancel_meta 的消费侧单键 get 容忍锁外直读（单键原子性由 GIL 保证，
        # 本表仅约定单键操作、不做锁外读改写——最坏读到尚未写入/刚被清理的
        # 空 meta，取消原因等观测字段偶发为空，属良性竞态，不为观测性读取
        # 引入锁开销）。惰性 property（测试 __new__ 绕过 __init__）。
        self._cancel_requested = set()
        self._cancel_meta = {}
        self._cancel_requested_lock = threading.Lock()
        # run 收尾互斥锁（code-review item 183ded7b526a）：注册表 pop 与停机
        # interrupted 标记写入互斥（协议详见 _run_finalize_lock property 注释）。
        self._run_finalize_lock = threading.Lock()
        # 日计数自增互斥锁（code-review item 152ca97a293a）：worker 池多 run
        # 并发收工自增 _daily_run_count（+= 读改写需互斥，协议见 613 行注释）。
        self._daily_count_lock = threading.Lock()
        # 秒挂计数表互斥锁（code-review item 557ef1ce8559）：worker 线程
        # （_record_instant_fail 自增 / _finalize_success 成功重置）与派发侧
        # 线程（is_instant_fail_cooldown 到期清零）并发进出 _instant_fail，
        # setdefault+自增读改写需互斥（协议见 _instant_fail_lock property
        # 注释）。
        self._instant_fail_lock = threading.Lock()
        # 判停状态表互斥锁（code-review item 54ee68cac30b）：reader 线程
        # （stdout/stderr 各一，经 _stall_budget_record_sample）与各 run 轮询
        # 环线程（经 _stall_budget_state_for）并发建态/清理/摘除
        # _stall_budget_states，协议见 _stall_budget_lock property 注释。
        self._stall_budget_lock = threading.Lock()
        # 轮次上限分支活性基线（add-turn-limit-anchor-c D2）：run_id →
        # {"commit_count": int, "base_head": str}（base_head=首次判定时快照的
        # 主树 HEAD，rev-list 恒定基线，code-review item 10f8a23b5d67）。
        # __init__ 即建态——消除 _turn_limit_action
        # 首次进入的 hasattr 惰性初始化竞态（AgentRunner 实例被多个 worker
        # 线程共享，两线程同见缺失会各建一个 dict、后写者空 dict 覆盖前者，
        # 先写入的分支计数证据被孤立丢失，code-review item 26852ea34c26）。
        # 测试以 ``AgentRunner.__new__`` 绕过 __init__ 的实例仍由
        # _turn_limit_action 的原子惰性回退兜底。
        self._turn_branch_state: Dict[str, dict] = {}
        # run 级 harness 品牌登记（add-harness-brand-projection 2.1）：
        # {base_run_id: adapter.name}——派发装配时（_execute_agent 前置健康
        # 检查段 / 一次性车道 _run_agent spawn 装配段）把该 run 的 adapter.name
        # 记入，_log_run_metrics 收尾从本登记取值写入 run_metrics 行的
        # ``harness`` 键（品牌投影真相源）。MUST NOT 在收尾时刻读进程级
        # get_current_adapter()：_current_adapter 为进程级全局、重复注入以最后
        # 一次为准，并发 run 收尾会取到别的 run 的 adapter 串号。登记随 run
        # 终态外口摘除（_execute_agent finally / maintenance·admin 车道的
        # _log_lane_run_metrics / dispute-judge·spec-review 直调车道各自收尾
        # finally，code-review item 7d45c6cd8be2）。
        self._run_harness: Dict[str, str] = {}
        # run 级工具面预检登记（evo-review-empty-product-redispatch 4.1）：
        # {base_run_id: 预检结果 dict}——_run_agent spawn 装配点后把该 run 的
        # 工具面预检结果记入，供失败面摘要（maintenance_runs gate_err 分支
        # .get 只读取证）与 _log_run_metrics 收尾消费（消费即摘除，对齐
        # _run_harness 摘除口径：不摘则长驻 daemon 下登记无界增长）。惰性
        # 回退（__dict__.setdefault）对齐 _register_run_harness 惯例。
        self._run_toolface: Dict[str, dict] = {}
        # run 级回落归因登记（add-harness-default-key-fallback 2.2）：
        # {base_run_id: "harness-default"}——_run_agent spawn 装配时判定
        # SpawnRequest 无 provider 链（env_overrides 链键缺席，与 adapter 内
        # 三要素链键判定同源）登记，_log_run_metrics 收尾消费（消费即摘除，
        # 对齐 _run_toolface 摘除口径）写入 run_metrics 行 provider_source 键；
        # 显式链 run 不登记、metrics 行无该键（读侧缺省=显式链，不重载既有
        # provider/model 键语义）。键空间与 _run_toolface 同为归一化 base
        # run_id；全车道必经 _run_agent，判定单点覆盖 dispatch 家族与直调
        # 一次性车道（无分配 else 分支无需各自登记）。
        self._run_provider_source: Dict[str, str] = {}
        # 本 run 派发点解析的 adapter 实例（code-review item bb55449a1a7b）：
        # _run_agent spawn 装配按 _normalize_run_id(run_id) 查此登记取值，
        # 不读进程级全局；键空间与 _run_harness 同为 base run_id，随其同一
        # finally 外口摘除。值为 adapter 对象（区别于 _run_harness 的名串）。
        self._run_resolved_adapter: Dict[str, object] = {}
        # 延迟失明 WARNING 一次性去重登记（evo-add-dsh-events-latency-
        # timestamps 1.2）：键 (harness, 事件形态)。实例级集合——生产每进程
        # 单 runner 实例拓扑下即进程内收敛（原无去重 14 天累计 178 条刷屏）；
        # 实例级使 pytest 每用例新建 runner 天然隔离（tests/
        # test_run_latency_stats.py:354 失明用例断言 ≥1 条 WARNING——MUST NOT
        # 用模块级集合实现「进程级」，那会让任何更早用例触发同键告警即把它
        # primed 掉，制造同进程收集顺序依赖；去重模式参照既有实例级日去重
        # _daily_provider_warned）。
        self._latency_blind_warned_keys: set = set()
        # 轮次分支基线互斥锁（code-review item 339b589c0bee）：_turn_limit_action
        # 建态侧的 24h 过期清理迭代与 _execute_agent 终态外口 forget 的摘除迭代
        # 并发互斥（协议见 _turn_branch_state_lock property 注释）。
        self._turn_branch_state_lock = threading.Lock()
        # 车道登记表（design D2）：__init__ 即建态——车道线程（queue
        # _start_impl_ocr_lane 每 spec 一线程）并发首次 register 时不得走
        # _lane_registry 的建态分支（两线程同见 None 会各建一个 dict、后一次
        # __dict__ 赋值静默顶掉前者 → 先登记的车道从排水集合消失，重启即被
        # 当无主回收）。单键 set/pop 原子，对齐 _running_agents 不加锁。
        self._lane_processes: Dict[str, tuple] = {}
        # per-run 终态回调表（add-mergeback-wip-active-coordination D2）：
        # base_run_id → {subscriber → callback}。挂在 _execute_agent 终态收口
        # 处触发；defer 批合回消费者据此注册持有者 run 监听实现事件驱动重试。
        # 二级 dict 按 subscriber 键覆盖（同订阅方重复注册不累积）；fire 时
        # 整键 pop 消费。表操作由专用锁互斥（code-review item 9e299b7026fc）：
        # 不加锁时收口侧 pop 恰落在注册侧 setdefault 与写入回调之间，回调会
        # 写进已被摘键的孤儿 dict——注册侧立即触发 pop 不到键、收口侧触发又
        # 已错过，双轨同时失效静默丢失。
        self._run_terminal_callbacks: Dict[str, Dict[str, object]] = {}
        self._run_terminal_callbacks_lock = threading.Lock()
        # 六个组合组件 __init__ 即建态（code-review item 4eb5704d2970）：对齐
        # _lane_processes/_turn_branch_state 的既有「__init__ 即建态」纪律——
        # property 惰性首建是 get→构造→__dict__ 赋值的三步无锁序列，daemon
        # 启动窗口多 worker 并发首访（并发收工触达 _provider_circuit 等）会
        # 各建一实例、后赋值者胜出，先到实例上累积的状态（provider 熔断计数、
        # 信号死法冷却、日 provider 尝试、extension 基线等）静默丢失。六组件
        # 构造均零参（仅门面回引）+ 纯内存建态，__init__ 单线程窗口预建无
        # 副作用；not-in-__dict__ 复核使已建实例不被二次构造覆盖（幂等），
        # property 惰性分支保留为 AgentRunner.__new__ 测试替身兜底（语义不变）。
        if "_prompt_builder_instance" not in self.__dict__:
            self.__dict__["_prompt_builder_instance"] = PromptBuilder(self)
        if "_provider_circuit_instance" not in self.__dict__:
            self.__dict__["_provider_circuit_instance"] = ProviderCircuit(self)
        if "_token_accountant_instance" not in self.__dict__:
            self.__dict__["_token_accountant_instance"] = TokenAccountant(self)
        if "_v2_server_instance" not in self.__dict__:
            self.__dict__["_v2_server_instance"] = V2ServerManager(self)
        if "_liveness_instance" not in self.__dict__:
            self.__dict__["_liveness_instance"] = LivenessSupervisor(self)
        if "_session_instance" not in self.__dict__:
            self.__dict__["_session_instance"] = SessionTracker(self)

    # ── 公开存活查询（code-review item 305dcbb105c3）─────────────────
    # 跨组件判活（verification pipeline 并行出题等待）改查本公开接口，不再
    # 直读 _running_agents 私有登记表——内部重构改名时类型检查可捕获。
    def is_run_alive(self, run_id_prefix: str) -> bool:
        """在飞登记表中存在以 ``run_id_prefix`` 开头的 run_id 即存活。

        前缀匹配而非整键相等：run_id 带 ``-a<n>`` attempt 后缀，调用方
        （并行出题等待）只持有 ``planner-plan-<spec>-`` 基础前缀。登记表经
        ``__dict__`` 取（``AgentRunner.__new__`` 绕过 __init__ 的测试构造
        同样安全，对齐 _turn_branch_state 的惰性回退惯例）。
        """
        registry = self.__dict__.get("_running_agents") or {}
        # 迭代前取 list() 快照（对齐 _running_agents 其余消费点惯例）：并发 run
        # 在 _run_agent spawn 成功后向同一登记表写入新键，迭代中途字典变长会抛
        # RuntimeError，使无害的判活查询异常上抛。
        return any(
            isinstance(aid, str) and aid.startswith(run_id_prefix)
            for aid in list(registry)
        )

    # ── 取消旗标惰性 property（add-run-cancel）────────────────────
    # 测试普遍以 ``AgentRunner.__new__`` 绕过 ``__init__`` 构造，沿用
    # _instant_fail 的惰性初始化模式：首次访问即时建态。

    @property
    def _cancel_requested(self) -> set:
        inst = self.__dict__.get("_cancel_requested_state")
        if inst is None:
            inst = set()
            self.__dict__["_cancel_requested_state"] = inst
        return inst

    @_cancel_requested.setter
    def _cancel_requested(self, value):
        self.__dict__["_cancel_requested_state"] = value

    @property
    def _cancel_meta(self) -> dict:
        inst = self.__dict__.get("_cancel_meta_state")
        if inst is None:
            inst = {}
            self.__dict__["_cancel_meta_state"] = inst
        return inst

    @_cancel_meta.setter
    def _cancel_meta(self, value):
        self.__dict__["_cancel_meta_state"] = value

    @property
    def _cancel_requested_lock(self) -> threading.Lock:
        inst = self.__dict__.get("_cancel_requested_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_cancel_requested_lock_state"] = inst
        return inst

    @_cancel_requested_lock.setter
    def _cancel_requested_lock(self, value):
        self.__dict__["_cancel_requested_lock_state"] = value

    @property
    def _stall_budget_states(self) -> dict:
        """run 停滞预算判停状态表（evo-add-run-stop-loss 2.1）。

        惰性 property（测试 ``__new__`` 绕过 ``__init__``，对齐
        _cancel_requested 模式）：键为归一化 base_run_id（含 epoch），值结构见
        _stall_budget_state_for。统计随 run 生命周期累积、不随 attempt 重置；
        终态外口经 _stall_budget_forget 摘除。
        """
        inst = self.__dict__.get("_stall_budget_states_state")
        if inst is None:
            inst = {}
            self.__dict__["_stall_budget_states_state"] = inst
        return inst

    @_stall_budget_states.setter
    def _stall_budget_states(self, value):
        self.__dict__["_stall_budget_states_state"] = value

    @property
    def _run_finalize_lock(self) -> threading.Lock:
        """run 收尾互斥锁（code-review item 183ded7b526a）：注册表 pop 与停机
        interrupted 标记写入的互斥点。liveness.wait_for_running_agents 停机写
        标记持本锁完成「注册表成员复核 + 末行终态复核 + 追加」临界区，本类
        _run_agent finally 段的注册表 pop 持本锁执行——run 线程的 result 等
        终态落盘严格后于该 pop（同线程顺序），锁排他即保证 daemon 的复核-追加
        临界区与「pop → 终态落盘」序列不交错：pop 先于临界区则复核必不通过
        （跳过标记），后于临界区则 result 落在标记之后（末行仍是 result）。
        堵住原先「两重复核通过后、追加前 run 线程完成 pop+落盘，interrupted
        成为文件末行、成功 run 被下游末行口径判成 interrupted」的第三类窗口。
        惰性 property（测试 __new__ 绕过 __init__，对齐 _cancel_requested_lock
        模式）。
        """
        inst = self.__dict__.get("_run_finalize_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_run_finalize_lock_state"] = inst
        return inst

    @_run_finalize_lock.setter
    def _run_finalize_lock(self, value):
        self.__dict__["_run_finalize_lock_state"] = value

    @property
    def _daily_count_lock(self) -> threading.Lock:
        """日计数自增互斥锁（code-review item 152ca97a293a）：worker 池多 run
        并发 _finalize_success 自增 _daily_run_count 的互斥点（+= 读改写，
        不加锁并发自增丢失更新致计数偏小、放宽 daily_run_limit 软护栏）。
        惰性 property（测试 __new__ 绕过 __init__，对齐 _run_finalize_lock
        模式）。
        """
        inst = self.__dict__.get("_daily_count_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_daily_count_lock_state"] = inst
        return inst

    @_daily_count_lock.setter
    def _daily_count_lock(self, value):
        self.__dict__["_daily_count_lock_state"] = value

    @property
    def _instant_fail_lock(self) -> threading.Lock:
        """秒挂计数表互斥锁（code-review item 557ef1ce8559）：_instant_fail 的
        setdefault/自增/重置/到期清零触点互斥——worker 线程（_record_instant_
        fail 自增、_finalize_success 成功重置）与派发侧线程（is_instant_fail_
        cooldown 到期清零）并发访问同一 spec 条目时，无锁读改写会互相丢失更新、
        放宽秒挂冷却软护栏（对齐 _daily_run_count 先例，code-review item
        152ca97a293a）。惰性 property（测试 __new__ 绕过 __init__，对齐
        _daily_count_lock 模式）。
        """
        inst = self.__dict__.get("_instant_fail_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_instant_fail_lock_state"] = inst
        return inst

    @_instant_fail_lock.setter
    def _instant_fail_lock(self, value):
        self.__dict__["_instant_fail_lock_state"] = value

    @property
    def _stall_budget_lock(self) -> threading.Lock:
        """判停状态表互斥锁（code-review item 54ee68cac30b）：
        _stall_budget_states 建态/清理/摘除/读取的互斥点——reader 线程
        （stdout/stderr 各一，经 _stall_budget_record_sample）与各 run 轮询
        环线程（经 _stall_budget_state_for）并发进出；无锁时 24h 清理迭代
        撞并发建键会抛 RuntimeError 沿 _run_agent 外层 except 把在飞 run
        误判成 run thread crashed，并发首建还会互顶丢样本计数。惰性
        property（测试 __new__ 绕过 __init__，对齐 _daily_count_lock 模式）。
        """
        inst = self.__dict__.get("_stall_budget_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_stall_budget_lock_state"] = inst
        return inst

    @_stall_budget_lock.setter
    def _stall_budget_lock(self, value):
        self.__dict__["_stall_budget_lock_state"] = value

    @property
    def _turn_branch_state_lock(self) -> threading.Lock:
        """轮次分支基线互斥锁（code-review item 339b589c0bee）：_turn_branch_state
        建态/24h 清理迭代（_turn_limit_action）与摘除迭代（_turn_branch_state_
        forget）的互斥点——无锁时清理迭代撞并发建键/摘除会抛 RuntimeError 沿
        _run_agent 外层 except 把在飞 run 误判成 run thread crashed（对齐
        _stall_budget_lock 先例，code-review item 54ee68cac30b）。惰性 property
        （测试 __new__ 绕过 __init__）。
        """
        inst = self.__dict__.get("_turn_branch_state_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_turn_branch_state_lock_state"] = inst
        return inst

    @_turn_branch_state_lock.setter
    def _turn_branch_state_lock(self, value):
        self.__dict__["_turn_branch_state_lock_state"] = value

    # ── run_id 归一化助手（add-run-cancel D1/D3）──────────────────

    @staticmethod
    def _normalize_run_id(run_id: str) -> str:
        """剥掉尾部连续多组 -a<n>（attempt）/ -r<n>（瞬态重试）后缀，返回基础 run_id。

        ``cancel_run`` 按基础 run_id 登记旗标，轮询环/attempt 循环按基础 run_id
        检查——两者使用同一归一化函数，保证匹配一致。瞬态重试子循环产生形如
        ``<base>-a1-r1`` 的在飞 run_id（fix-provider-transient-backoff），故归一化
        需连续剥离 ``-a<n>`` / ``-r<n>`` 任意组合（``(?:-a\\d+|-r\\d+)+$``），使
        登记键与两类消费点收敛到同一 base 键。无后缀时原样返回（幂等）。

        风险注释：spec 名若以 ``-a<n>``/``-r<n>`` 字面形态结尾会被多剥——与既有
        ``-a\\d+$`` 剥离同级风险，本项目 kebab-case spec 名无此形态（设计已登记）。
        """
        return re.sub(r"(?:-a\d+|-r\d+)+$", "", run_id)

    @staticmethod
    def _safe_spec_component(spec_name: str) -> str:
        """spec 名作路径成分的净化单点（同 verify_engine.path_safety 口径）。

        覆盖本文件全部 spec 名派生路径（dispute-judge 落盘、verify-progress
        拷回与断点文件、host_changes 落点）：病理 spec 名（含 ``/``、``\\``、
        纯点成分等）下不再写读分裂到裸 spec_name 目录；正常 kebab-case 名
        safe_component 恒等、路径不变。
        """
        from core.verify_engine.path_safety import safe_component

        return safe_component(spec_name)

    def _cancel_is_requested(self, base_run_id: str) -> bool:
        """base_run_id 是否命中取消旗标（锁内判定，幂等读）。

        入参先做同一归一化再精确匹配：消费点传入的键形态不一（attempt 循环顶
        传 run 级 id、轮询环传 attempt/子 run id，后者可能带 ``-r<n>`` 瞬态重试
        后缀），归一化后与 ``cancel_run`` 登记键收敛到同一 base 键。
        """
        base_run_id = self._normalize_run_id(base_run_id)
        with self._cancel_requested_lock:
            return base_run_id in self._cancel_requested

    def _cancel_clear(self, base_run_id: str) -> None:
        """run 收尾清理取消旗标（幂等，防泄漏）。

        入参先做与 ``_cancel_is_requested`` / ``cancel_run`` 登记侧同一的
        归一化（code-review item 0732b9279c86）：清理与判定收敛到同一 base
        键——后续新增调用点误传带 ``-a<n>``/``-r<n>`` 后缀的 id 时，旗标与
        meta 不再静默残留（否则仅靠 _cancel_flags_gc 的 TTL 兜底回收）。
        当前全部调用点（run 收尾/attempt 顶守卫/耗尽路径/冻结取消路径）均传
        基础 run_id，归一化幂等、行为不变。
        """
        base_run_id = self._normalize_run_id(base_run_id)
        with self._cancel_requested_lock:
            self._cancel_requested.discard(base_run_id)
            self._cancel_meta.pop(base_run_id, None)

    def _cancel_flags_gc(self) -> None:
        """取消旗标兜底回收（code-review item 6e26df18a720）。

        not_running 分支登记的旗标，唯一清除入口 ``_cancel_clear`` 的全部
        调用点都位于 run 复活后的执行路径上——被取消的 run 此后永不复活
        （spec 归档 / run_id 不再重派 / epoch 不轮转回来）时，条目既不会
        被清理也无 TTL 或容量上限，随管理员取消次数无界滞留。挂在本低频
        管理入口（cancel_run）顺带淘汰 created_ts 超 24h 且无活跃 attempt
        的陈旧条目（先例：_turn_limit_action / _stall_budget_state_for 的
        「建态时顺带 24h 过期淘汰」；纯内存、不新起线程、不加周期扫描）。

        「无活跃 attempt」门槛保证不摘任何在飞 run 仍待消费的旗标——含
        epoch 键的启动守卫语义不变，仅回收确定无人消费的驻留条目。缺
        created_ts 的条目（测试 ``__new__`` 直写 _cancel_meta 等）不淘汰。
        """
        now = time.time()
        stale: list[str] = []
        # 惰性回退对齐 is_run_alive / _run_id_in_flight 口径（code-review
        # item 2389bde1182f）：``AgentRunner.__new__`` 绕过 __init__ 的测试
        # 直构实例上本方法不 AttributeError。
        running_registry = getattr(self, "_running_agents", None) or {}
        with self._cancel_requested_lock:
            for k, v in self._cancel_meta.items():
                ts = v.get("created_ts") if isinstance(v, dict) else None
                if ts is None or now - float(ts) <= 86400.0:
                    continue
                # 仍有活跃 attempt（同 cancel_run 的 ``-`` 边界匹配口径）→
                # 旗标随时会被轮询环/启动守卫消费并随收尾清理，不摘
                if any(aid == k or aid.startswith(k + "-")
                       for aid in list(running_registry.keys())):
                    continue
                stale.append(k)
            for k in stale:
                self._cancel_requested.discard(k)
                self._cancel_meta.pop(k, None)

    # ── 人工取消原语（add-run-cancel D1）─────────────────────────

    def _append_cancel_audit(self, base_id: str, description: str,
                             evidence: str, recommended_action: str) -> None:
        """cancel_run 两分支共用的 minor 级审计追加（code-review item
        67b2dae1d8b3 DRY 收敛）：kind/signal_type/spec 推断/severity 与
        「写失败仅 debug 非阻塞留痕」契约单点维护，仅 description/evidence
        /recommended_action 由分支按场景传参（attempt 间隙 vs 命中活跃
        attempt），审计字段口径不再靠双处手工同步。
        """
        try:
            from core.admin_store import AdminStore, SIGNAL
            store = AdminStore(self.project_root, self.logger)
            # 从 run_id 推断 spec（与 run_spec_part 同逻辑）；解析失败留空不强解
            spec_name = run_spec_part(base_id)
            store.append({
                "kind": SIGNAL,
                "signal_type": "run_cancelled",
                "spec": spec_name if spec_name != base_id else None,
                "severity": "minor",
                "description": description,
                "evidence": evidence,
                "recommended_action": recommended_action,
            })
        except Exception as e:
            self.logger.debug(
                "agent_runner",
                f"cancel_run 审计记录写入失败（非阻塞）: {e}",
            )

    def cancel_run(self, run_id: str, reason: str = "", by: str = "admin") -> dict:
        """外部专用 run 粒度终止原语——登记取消旗标，由属主线程执行终止。

        **仅供外部管理动作调用**（dashboard API / 文件信号消费方）；状态机及
        一切自动链路（transition、recovery、stuck auto-recovery、gate、freeze）
        MUST NOT 调用本方法。

        本方法自身 MUST NOT 执行任何状态转换、MUST NOT 写任何 spec 的 status
        字段；终止动作由持有该 run 的 worker 线程在 _run_agent 轮询环内完成
        （调用线程不做跨线程 kill）。

        Returns:
            {"status": "cancel_requested", "attempts": [...], "base_run_id": str}
            — 命中活跃 attempt；
            {"status": "not_running", "base_run_id": str, "flag_registered": bool}
            — 未命中（evo-add-run-stop-loss 1.1 起仍按 base_id 登记取消旗标，
            flag_registered=True；旗标键含 epoch，仅本 run 的复活/重派 attempt
            会被启动守卫拦截，无跨 run 泄漏）。
        """
        base_id = self._normalize_run_id(run_id)

        # 兜底回收（code-review item 6e26df18a720）：not_running 登记的旗标
        # 清除入口全在复活路径上，永不复活的 run 条目无界滞留——借本低频
        # 管理入口顺带按 created_ts 淘汰超 24h 且无活跃 attempt 的陈旧条目。
        self._cancel_flags_gc()

        # 按基础 run_id 匹配所有活跃 attempt；带 ``-`` 边界（同 _run_id_in_flight
        # 口径）防 base id 前缀撞上其他更长 run_id 的 attempt（如 impl-x-100
        # 不得命中 impl-x-1000-a1）而误报 cancel_requested。
        # 惰性回退对齐 is_run_alive / _run_id_in_flight 口径（code-review
        # item 2389bde1182f）：__new__ 直构实例上不 AttributeError。
        running_agents = getattr(self, "_running_agents", None) or {}
        matched_attempts = [
            aid for aid in list(running_agents.keys())
            if aid == base_id or aid.startswith(base_id + "-")
        ]

        if not matched_attempts:
            # evo-add-run-stop-loss 1.1（A）：attempt 间隙取消。2026-09-25
            # planner-plan 事故：取消恰好落在 attempt 退出与下一 attempt（或
            # in-place retry -r<n>）重派之间的间隙，原 not_running 分支不登记
            # 旗标直接返回，重派的 attempt 复活再跑 36 分钟（run 级成本全部
            # 沉没）。现按 base_id 登记旗标（复用 add-run-cancel 的归一化、
            # 幂等集合与 reason/by 元数据），随后复活/重派的 attempt 在启动
            # 守卫（_attempt_top_guards）与 in-place retry 让位复查处命中即
            # 有序终止；在飞 attempt（若有）照常走轮询环取消，行为不变。
            with self._cancel_requested_lock:
                self._cancel_requested.add(base_id)
                self._cancel_meta[base_id] = {
                    "reason": reason, "by": by, "created_ts": time.time()}
            self.logger.warning(
                "agent_runner",
                f"cancel_run: run '{base_id}' 无活跃 attempt，已登记取消旗标"
                f"（attempt 间隙取消，复活/重派 attempt 将被启动守卫拦截；"
                f"reason={reason!r}, by={by}）",
            )
            # minor 级审计（code-review item 1434c8966a1b）：attempt 间隙取消
            # 与命中活跃 attempt 同为外部人工取消动作，台账留痕口径统一——
            # 间隙场景恰是 evo-add-run-stop-loss 1.1 拦截的高价值场景，缺席
            # 则事后无法从审计流还原该次人工干预。（共用追加单点见
            # _append_cancel_audit，code-review item 67b2dae1d8b3。）
            self._append_cancel_audit(
                base_id,
                description=(
                    f"人工取消 run '{base_id}'（attempt 间隙，无活跃 attempt）"
                    f"—— reason={reason!r}, by={by}"
                ),
                evidence=(
                    f"base_run_id={base_id}; attempts=0; "
                    f"reason={reason}; by={by}"
                ),
                recommended_action=(
                    "run 已登记取消旗标（attempt 间隙：无持有线程可收口）——"
                    "复活/重派的 attempt 将在启动守卫（_attempt_top_guards）"
                    "与 in-place retry 让位复查处命中即有序终止；spec 保持原"
                    "状态，由 stuck 检测/恢复扫描按既有节奏接管。"
                ),
            )
            return {
                "status": "not_running",
                "base_run_id": base_id,
                "flag_registered": True,
            }

        # 登记旗标（幂等——同一 base_id 多次调用不重复计数）
        with self._cancel_requested_lock:
            self._cancel_requested.add(base_id)
            self._cancel_meta[base_id] = {
                "reason": reason, "by": by, "created_ts": time.time()}

        self.logger.info(
            "agent_runner",
            f"cancel_run: 已登记取消旗标 '{base_id}'，命中活跃 attempt "
            f"{matched_attempts}（reason={reason!r}, by={by}）",
        )

        # minor 级审计（add-run-cancel D1 / spec「取消动作审计留痕」；
        # 共用追加单点见 _append_cancel_audit，code-review item 67b2dae1d8b3）
        self._append_cancel_audit(
            base_id,
            description=(
                f"人工取消 run '{base_id}'（活跃 attempt: {matched_attempts}）"
                f"—— reason={reason!r}, by={by}"
            ),
            evidence=(
                f"base_run_id={base_id}; attempts={len(matched_attempts)}; "
                f"reason={reason}; by={by}"
            ),
            recommended_action=(
                "run 已登记取消旗标，由持有线程完成 terminate/kill 与 cancelled "
                "终态落盘；spec 保持原状态，由 stuck 检测/恢复扫描按既有节奏接管。"
                "取消收口前已尽力执行 WIP checkpoint（锚点 cancel）：attempt 的"
                "未提交改动以 'fenix(wip): checkpoint cancel <spec>' 提交进入 "
                "attempt 分支，可从分支恢复；无 worktree 载体（attempt 间隙）或"
                "主树车道则无保全。worktree 目录去向按车道：fast-track/transient "
                "等车道经 keep_for_reuse 登记为复用遗产保留（宽限期后回收），"
                "其余车道维持既有收口处置，分支与 wip 提交不受影响"
            ),
        )

        return {
            "status": "cancel_requested",
            "attempts": matched_attempts,
            "base_run_id": base_id,
        }


    # V2 per-run 隔离测试服务（add-worktree-test-server）已迁 V2ServerManager
    # 组件（core/agent_runner/v2_server.py，经 _v2_server 属性访问）；provider
    # 熔断（fix-stashpop-deadlock）已迁 ProviderCircuit 组件
    # （core/agent_runner/provider_circuit.py）。本节仅保留下方 _now 助手。

    def _now(self) -> float:
        """单调时间戳（测试可覆写）。用 time.monotonic 避免时钟回拨影响窗口。"""
        return time.monotonic()

    # ── 秒挂退避熔断状态表（cli-retry-backoff）───────────────────────
    # 惰性 property：测试普遍以 ``AgentRunner.__new__`` 绕过 ``__init__`` 构造，
    # 直接访问 self._instant_fail 会 AttributeError。沿用组合组件惰性初始化模式，
    # 首次访问即时建表（__init__ 内的赋值经 setter 落地同一 backstore）。

    @property
    def _instant_fail(self) -> Dict[str, dict]:
        inst = self.__dict__.get("_instant_fail_state")
        if inst is None:
            inst = {}
            self.__dict__["_instant_fail_state"] = inst
        return inst

    @_instant_fail.setter
    def _instant_fail(self, value):
        self.__dict__["_instant_fail_state"] = value

    @_instant_fail.deleter
    def _instant_fail(self):
        self.__dict__.pop("_instant_fail_state", None)


    # ── provider 切换冷却（add-provider-failover：failover-dispatch） ──────────


    def run_implementer(self, spec_name: str,
                        pre_wt_path: Path | None = None) -> AgentRunResult:
        """
        Run the implementer Agent for a SPEC.

        Steps:
        1. Create worktree
        2. Build claude prompt
        3. Execute via subprocess
        4. Parse result
        5. Clean up worktree
        6. Return result

        interrupt-recovery-preserve（D4）：``pre_wt_path`` 非 None 时**不创建新
        worktree**，直接在指定 worktree 内续做（恢复保留分支的 resume 续做）。
        worktree 生命周期由调用层（dispatch）解析与登记，成功/失败清理语义与
        既有 repair 路径一致。
        """
        run_id = f"impl-{spec_name}-{int(time.time())}"
        return self._execute_agent(spec_name, "implementer", run_id,
                                   pre_wt_path=pre_wt_path)

    def run_verifier(self, spec_name: str) -> AgentRunResult:
        """Run the verifier Agent for a SPEC."""
        run_id = f"verify-{spec_name}-{int(time.time())}"
        return self._execute_agent(spec_name, "verifier", run_id)

    def run_planner(self, spec_name: str, mode: str) -> AgentRunResult:
        """Run the Planner Agent for a SPEC.

        Args:
            spec_name: SPEC名称
            mode: "plan"（生成测试场景）或 "judge"（判定验证结果）
        """
        if mode not in ("plan", "judge"):
            raise ValueError(f"mode 必须是 'plan' 或 'judge'，实际: {mode}")
        run_id = f"planner-{mode}-{spec_name}-{int(time.time())}"
        if mode == "judge":
            # evo-add-judge-result-predispatch-rename 1.1：派发前留档——上轮
            # judge 结果文件残留会把 exit 0 的正常裁决轮整轮作废（2026-10-05
            # potplayer-base 事故：新鲜度硬门拦陈旧残留 → superseded 整体重跑）。
            # 硬门 fail-closed 语义不变，缺口在上游：轮与轮之间不留痕上轮裁决
            # 产物。此处改名失败仅 WARNING 不阻断派发（节流/非节流两条派发
            # 路径的汇合点，单点覆盖 pipeline.py 两个 run_planner 调用点）。
            self._archive_prev_judge_result(spec_name)
        sem = self._planner_throttle_semaphore()
        if sem is None:
            # 未开启节流：直接派发（现状行为）
            return self._execute_agent(spec_name, f"planner-{mode}", run_id)
        # ── 节流持槽等待（add-planner-efficiency：planner-generation-throttle）──
        # 持槽等待期间不派发 attempt——run 尚未创建，先写保活事件到预生成
        # run 文件（防 recovery watch 在长等待中把「已派发但未启动」误判为
        # 无进度/stuck；design D2 备选方案，见 _planner_throttle_acquire）。
        # 返回 False = 排队期命中取消旗标：未获取信号量，直接收口为取消结果
        #（不派发、不 release 未持有的信号量；code-review item 384d41a7e2fa）。
        if not self._planner_throttle_acquire(spec_name, run_id, sem):
            # 取键先归一化（code-review item 22156e558ea2）：与 cancel_run 登记、
            # _cancel_is_requested 判定、_cancel_clear 清理收敛到同一 base 键，
            # 防未来调用方传带 -a/-r 后缀 id 时 reason 静默 miss 退化空串。
            _meta = self._cancel_meta.get(self._normalize_run_id(run_id), {})
            _reason = _meta.get("reason", "")
            self._cancel_clear(run_id)
            # fix-observability-gaps 1.1 / code-review item e77ac696cbb7：排队期
            # 取消也是终态，补写结构化指标行，与其它取消终态路径
            #（_attempt_top_guards / _exhausted_result）口径对齐（run 未派发，
            # duration/turns/usage 均 0，provider/model 未知传 None）。
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=f"planner-{mode}",
                duration_seconds=0.0, turns=0, usage_info={},
                terminal="cancelled", provider=None, model=None,
            )
            return AgentRunResult(
                run_id, spec_name, f"planner-{mode}",
                success=False, duration_seconds=0.0,
                error=(CANCELLED_BY_ADMIN_ERROR_PREFIX
                       + (f": {_reason}" if _reason else "")),
                cancelled=True,
            )
        try:
            return self._execute_agent(spec_name, f"planner-{mode}", run_id)
        finally:
            # 取消/异常均释放信号量（不泄漏占位导致后续 spec 永久排队）
            sem.release()

    def _archive_prev_judge_result(self, spec_name: str,
                                   fallback_unlink: bool = False) -> bool:
        """将 per-spec judge 结果文件原子改名 prev-judge-result.json 留档。

        evo-add-judge-result-predispatch-rename：仿 core/pm_engine/family.py
        prev-impl-result.json 先例（os.replace 原子改名）。两个消费点共用本
        单一实现（MUST NOT 各写一份路径/改名逻辑漂移）：

        - run_planner mode=="judge" 派发前留档（fallback_unlink=False：改名
          失败仅 WARNING，归档语义下不删原文件）；
        - _handle_artifact_gate_retry 命中陈旧残留进入原地重试前清理
          （fallback_unlink=True：清理优先于归档，改名失败退化为删除，使
          再败归因退化为「结果文件缺失」并防同一陈旧文件烧光重试预算）。

        作用域收敛（2026-10-06 评审修补）：路径经
        ``planner_result_path(root, spec, "planner-judge")`` 重建（与产物硬门
        校验侧同源，MUST NOT 从 error 归因文案解析路径）；仅触碰该单文件，
        跨 spec 共享根文件 ``.fenix/.fenix-run-result.json``（实现收尾契约
        唯一落点）与 report.json/tokens.json 等跨轮产物一律不触碰。

        Returns:
            True=已改名（或退化删除）成功；False=无遗留文件或改名失败
            （失败已 WARNING 留痕，调用方一律不阻断派发/重试）。
        """
        result_path = planner_result_path(self.project_root, spec_name,
                                          "planner-judge")
        archive_path = result_path.parent / "prev-judge-result.json"
        try:
            os.replace(result_path, archive_path)
        except FileNotFoundError:
            return False  # 无遗留文件属常态（零影响路径）
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"judge 结果文件改名留档失败 '{spec_name}'"
                f"（不阻断派发/重试）: {result_path} → {archive_path} ({e})",
            )
            if not fallback_unlink:
                return False
            try:
                result_path.unlink()
            except OSError as e2:
                self.logger.warning(
                    "agent_runner",
                    f"judge 陈旧结果文件删除失败 '{spec_name}'"
                    f"（不阻断重试）: {result_path} ({e2})",
                )
                return False
            self.logger.warning(
                "agent_runner",
                f"judge 陈旧结果文件已删除（改名失败后退化清理）"
                f" '{spec_name}': {result_path}",
            )
            return True
        self.logger.info(
            "agent_runner",
            f"judge 结果文件已改名留档 '{spec_name}': "
            f"{result_path} → {archive_path}",
        )
        return True

    # [fenix-ignore:db627727c48c] 与 run_spec_review 的镜像骨架抽取属约 450 行一次性车道大重构：成功收口差异段咬合紧密（dispute 的 run stamp 原子补写 vs review 的读侧 mtime 新鲜度门），无人值守批处理下回归风险高于收益
    def run_dispute_judge(self, spec_name: str, judge_input: dict,
                          run_id: str | None = None) -> AgentRunResult:
        """Run the Dispute Judge Agent for a SPEC (deliverable-declaration-triage D3).

        收工守卫判缺件后、打回/重派前由 dispatch 调用：轻量**单轮只读**裁决者。
        与 planner-judge 同属 judge 范式，但**不创建 worktree**（design D3：
        主树只读上下文，--add-dir 主树、无 worktree、无写权限任务书）：

        - run_id 前缀 ``dispute-judge-<spec>-<ts>``（_RUN_PREFIXES 同步扩展，
          见 run_files.py 前缀元组与 admin_monitor._RUN_PREFIXES，两处同源）；
          调用方（dispatch）可注入预生成 run_id——终审期间 spec 的 error 字段须
          先行携带该 id（D5：blocked + 「LLM 终审进行中」阻断重派竞态）；
        - 输入（缺件清单 + spec 语境摘录 + 实现 run findings + basename 候选）
          由调用方组装为 ``judge_input`` dict，本方法落盘
          ``.fenix/verify-progress/<spec>/dispute_judge_input.json`` 并经 prompt
          指示 judge 读取；
        - 输出契约：``.fenix/verify-progress/<spec>/dispute_judge_result.json``
          顶层 ``status: "success"`` + ``verdicts: [{element, verdict,
          actual_path, reasoning, confidence}]``（verdict 四取一
          typo|reference|missing|unclear）；派发前会 unlink 上一轮结果文件
          （陈旧裁决防护：本轮未落新文件时读取侧按等价 unclear 兜底，不消费
          上一轮裁决）；
        - 裁决的机械执行（D4）由调用方（dispatch）完成——本方法只派发与收工。

        镜像结构锚点（code-review item bd2b7a402b0e）：本方法与 run_spec_review
        的「模型路由与缺省模型兜底 → env_overrides 装配 → provider marker 写入
        → max_turns 钳制 → spawn → 瞬断/切换/产物硬门 except 链 → finally 摘除
        harness 登记」骨架为复制粘贴关系（仅提示词/agent_type/期望产物不同）
        ——新增一类共性行为（env 注入项、可重试错误分类等）MUST 两处同步修改，
        历史上已多次被迫双处同步修补（先例 b5f807775ab0 / 7d45c6cd8be2）。

        Args:
            spec_name: SPEC 名。
            judge_input: 裁决输入 dict（missing/spec_context/findings 等）。
            run_id: 预生成 run id（派发前已写入 spec error 的场景）；省略则
                本方法生成 ``dispute-judge-<spec>-<ts>``。

        Returns:
            AgentRunResult（success 仅表示 run 正常收工；裁决语义合法性由调用方
            读取结果文件校验——run 失败/超时/输出不合法等价 unclear）。
        """
        run_id = run_id or f"dispute-judge-{spec_name}-{int(time.time())}"
        # 目录成分净化（code-review item 07c69f301902，与读侧
        # adjudication._read_dispute_verdicts 的 safe_component 口径单点收敛，
        # 并与 prompt_builder dispute 分支的 {dispute_input_path}/
        # {dispute_result_path} 注入值三方同源）：病理 spec 名下输入落盘、
        # 结果 unlink / run stamp 补写与 prompt 注入不再指向裸 spec_name
        # 目录、写读不分裂；正常 kebab-case 名 safe_component 恒等、路径不变。
        # 净化入口已收敛到 _safe_spec_component 共享助手（本文件其余 spec 名
        # 派生路径同口径，code-review item 3c5351120a80）。
        vp_dir = (
            self.project_root
            / ".fenix"
            / "verify-progress"
            / self._safe_spec_component(spec_name)
        )
        input_path = vp_dir / "dispute_judge_input.json"
        try:
            vp_dir.mkdir(parents=True, exist_ok=True)
            # 原子替换（mkstemp + os.replace，与模块内 config 落盘 /
            # _copyback_run_result 同款手法）：写盘中途崩溃/掉电不留半截
            # dispute_judge_input.json 被下一轮 judge 或读取侧误消费。
            fd, tmp_name = tempfile.mkstemp(
                prefix=".dispute_judge_input.", suffix=".tmp", dir=str(vp_dir))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            judge_input or {}, ensure_ascii=False, indent=2))
                os.replace(tmp_path, input_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
        # 序列化失败同口收口（code-review item fc01ea81627f）：judge_input 由
        # dispatch 组装传入，含不可 JSON 序列化对象（set/datetime/自建对象）
        # 时 json.dumps 抛 TypeError、循环引用抛 ValueError——不纳入捕获面则
        # 以裸异常穿透本方法，车道调用方拿到非契约错误形态。与 OSError 一并
        # 落既有「dispute judge 输入落盘失败」结构化失败结果。
        except (OSError, TypeError, ValueError) as e:
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=0.0,
                error=f"dispute judge 输入落盘失败: {e}",
            )

        # 派发前清除上一轮结果文件（陈旧裁决防护，与 engine
        # 「Ignoring stale result file」同取向）：结果文件按 spec 固定路径跨轮
        # 复用且内容不带 run id，若本轮 judge 收工但未落新文件（未按输出契约
        # 写盘/写盘中断），读取侧会把上一轮裁决误当作本轮结论消费。派发前
        # unlink 使「本轮未写 = 文件不存在」，读取侧（_read_dispute_verdicts）
        # 自然按等价 unclear 兜底。删除失败不阻断派发（文件不存在属常态；
        # 其他异常 debug 级留痕）。
        result_path = vp_dir / "dispute_judge_result.json"
        try:
            result_path.unlink()
            self.logger.debug(
                "agent_runner",
                f"已清除上一轮 dispute judge 结果文件 '{spec_name}': {result_path}",
            )
        except FileNotFoundError:
            pass
        except OSError as e:
            self.logger.debug(
                "agent_runner",
                f"清除上一轮 dispute judge 结果文件失败 '{spec_name}'"
                f"（不阻断派发）: {e}",
            )

        try:
            prompt = self._build_prompt(
                spec_name, "dispute-judge",
                detail={"dispute_input_path": str(input_path)},
            )
        except Exception as e:
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=0.0,
                error=f"dispute judge prompt 构建失败: {e}",
            )

        # 模型路由 + 车道候选环（add-maintenance-lane-provider-failover 3.8，
        # 与 run_spec_review 3.7 镜像同步）：已分配 provider 按完整链逐候选
        # 执行（切换类失败换下一候选、marker 真实链下标）；未分配走默认网关
        # （cc-switch）单次，--model 用官方模型名常量，由网关映射到可用模型。
        # provider_name/model_override 预置链首语义：成功由候选环返回值覆盖，
        # 取消/冻结/判停等与候选无关的收口路径保持改造前「链首或 None」取值
        # 逐字段一致；链耗尽 catch-all 由异常属性回填最后尝试候选。
        assignment = self._get_agent_model_assignment("dispute-judge")
        provider_name = None
        model_override = None
        if assignment:
            provider_name = assignment[0][0]["name"]
            model_override = assignment[0][1]

        # 类型钳制收敛单点（63835b81527f 修复的 DRY 收敛，code-review item
        # b52339ebef51）：agents.max_turns 非法值回落缺省 300，钳制缘由与
        # 口径见 _clamped_max_turns。
        max_turns = self._clamped_max_turns()

        start_time = time.time()
        # 终态富指标行素材（code-review item e29d74671fe4，比照 maintenance_runs
        # run_arbiter 先例）：turns/usage/latency 仅收工路径由候选环返回值回填，
        # 失败收口按零样本语义取初值；run_ok 逐收口分支置位（与 AgentRunResult.
        # success 同源）。started_monotonic 单独取 monotonic 时钟——_log_lane_
        # run_metrics 按该钟计 duration，不与 start_time 的 wall clock 混用。
        _lane_started_monotonic = time.monotonic()
        turns = 0
        usage_info: dict = {}
        _stall_latency = None
        run_ok = False
        try:
            output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = self._run_agent_with_chain_failover(
                run_id=run_id,
                spec_name=spec_name,
                agent_type="dispute-judge",
                assignment=assignment,
                prompt=prompt,
                cwd=self.project_root,
                fallback_model=DEFAULT_GATEWAY_MODEL,
                max_turns=max_turns,
            )
            run_ok = True
            # 收工后补写 run stamp（code-review item 01d1335a9902）：结果文件按
            # spec 固定路径跨轮复用且内容不带 run id——派发前 unlink 失败 +
            # 本轮 judge 未写盘时，读取侧会误消费上一轮裁决。此处确定性补写
            # run_id，读取侧（_read_dispute_verdicts）据此做 stamp 严格匹配
            # （对齐 engine._cleanup_shared_result_file 范式）。补写失败仅留痕：
            # 读取侧 run stamp 校验不过 → 等价 unclear 兜底（fail-closed）。
            try:
                _rp = vp_dir / "dispute_judge_result.json"
                if _rp.exists():
                    _rd = json.loads(_rp.read_text(encoding="utf-8"))
                    if isinstance(_rd, dict):
                        _rd["run_id"] = run_id
                        # 原子重写（code-review item fd3afe24cdf0）：共享结果
                        # 文件跨轮复用，write_text 中途被杀/掉电会留截断 JSON，
                        # mkstemp + os.replace 与 _copyback_run_result 的
                        # _write_atomic 同款手法。
                        _fd, _tmp_name = tempfile.mkstemp(
                            prefix=".dispute-judge-result.", suffix=".tmp",
                            dir=str(vp_dir),
                        )
                        _tmp_path = Path(_tmp_name)
                        try:
                            with os.fdopen(_fd, "w", encoding="utf-8") as _f:
                                _f.write(json.dumps(
                                    _rd, ensure_ascii=False, indent=2))
                            os.replace(_tmp_path, _rp)
                        finally:
                            if _tmp_path.exists():
                                try:
                                    _tmp_path.unlink()
                                except OSError:
                                    pass
            except Exception as _e:
                self.logger.warning(
                    "agent_runner",
                    f"dispute judge 结果补写 run stamp 失败 '{spec_name}'"
                    f"（读取侧按等价 unclear 兜底）: {_e}",
                )
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=True, duration_seconds=time.time() - start_time,
                turns_used=turns, output=output or "",
                provider_used=provider_name, model_used=model_override,
            )
        except RunCancelledError as e:
            # code-review item b5f807775ab0：人工取消专用收口（对齐主车道
            # _execute_agent_inner 的 R9 三型收口）——置位结构化 cancelled=True，
            # 不再降级为普通失败令 dispatch 消费侧只能靠 error 文本间接区分
            # 「被人工终止」与「真失败」。
            self.logger.warning(
                "agent_runner",
                f"dispute judge run 被人工取消 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=time.time() - start_time,
                error=CANCELLED_BY_ADMIN_ERROR_PREFIX
                + (f": {e.reason}" if e.reason else ""),
                cancelled=True,
                provider_used=provider_name, model_used=model_override,
            )
        except FrozenTerminatedError as e:
            # code-review item b5f807775ab0：冻结终止专用收口——独立
            # frozen_terminated 结构化字段（主车道 dispatch 据此写 _frozen_hold
            # 而非 _cancelled_hold），与取消通道并列、互不读写。
            self.logger.warning(
                "agent_runner",
                f"dispute judge run 因 spec 冻结被终止 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=time.time() - start_time,
                error=FROZEN_TERMINATED_ERROR_PREFIX
                + (f": {e.reason}" if e.reason else ""),
                frozen_terminated=True,
                provider_used=provider_name, model_used=model_override,
            )
        except RunStallBudgetExceededError as e:
            # code-review item b5f807775ab0：停滞判停止损专用收口——AgentRunResult
            # 无独立字段，对齐主车道「前缀即语义标签」约定（[run-stall-budget]
            # 供终态日志机械识别），不再混入普通失败文本。
            self.logger.warning(
                "agent_runner",
                f"dispute judge run 停滞判停止损 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=time.time() - start_time,
                error=RUN_STALL_BUDGET_ERROR_PREFIX
                + f" 命中判据 {e.criterion}: {e.detail}",
                provider_used=provider_name, model_used=model_override,
            )
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"dispute judge run 失败 '{spec_name}'（等价 unclear）: {e}",
            )
            # 链耗尽/非切换失败异常携带最后尝试候选（车道候选环 additive
            # 挂载）——终态 provider 维度取最后尝试候选而非链首（R5；镜像
            # run_spec_review catch-all 同步）。
            provider_name = getattr(e, "provider_name", None) or provider_name
            model_override = getattr(e, "model_override", None) or model_override
            return AgentRunResult(
                run_id, spec_name, "dispute-judge",
                success=False, duration_seconds=time.time() - start_time,
                error=str(e),
                provider_used=provider_name, model_used=model_override,
                # 归因桥接（对齐 run_spec_review catch-all 同口径）：_run_agent
                # 失败路径已在异常上挂 api_error_status / conn_error（挂载先例见
                # _run_agent 的 exc 挂载段），catch-all 从异常对象回填，不再只落
                # error=str(e)——stderr 经降噪后文本分类对瞬态归因不可靠，结构化
                # 字段是失败分类层唯一可靠的供给来源。stderr_tail 复用
                # maintenance_runs._stderr_tail_summary 读异常原始 stderr_lines
                # （降噪前原文），exit_code 读异常退出码。非 API 错误异常不携带
                # 这些属性，getattr 缺省 None 自然回退文本分类，行为不变。
                api_error_status=getattr(e, "api_error_status", None),
                conn_error=getattr(e, "conn_error", None),
                stderr_tail=_stderr_tail_summary(getattr(e, "stderr_lines", None)),
                exit_code=getattr(e, "exit_code", None),
            )
        finally:
            # 终态富指标行（code-review item e29d74671fe4，比照 run_arbiter 的
            # _log_lane_run_metrics 收尾咽喉先例）：本车道此前只有 _run_agent
            # 内置 context metrics 行（无 terminal/provider/harness 键），离群
            # 初筛与品牌投影读侧缺维度。落点在本 finally 顶、登记摘除之前——
            # _log_run_metrics 仍能从 _run_harness / _run_toolface 登记消费
            # 品牌/工具面维度（消费即摘除的既有口径），落行失败由其内部吞掉
            # 不阻断下方登记摘除。组装期早退（输入落盘/prompt 构建失败）不经
            # 本 finally，零 turns/零时长行不落（对齐 helper 组装期早退不落
            # 行约定）。
            _log_lane_run_metrics(
                self,
                run_id=run_id,
                spec_name=spec_name,
                agent_type="dispute-judge",
                started_monotonic=_lane_started_monotonic,
                turns=turns,
                usage_info=usage_info,
                run_ok=run_ok,
                provider_name=provider_name,
                latency=_stall_latency,
            )
            # 品牌登记随直调车道终态外口摘除（code-review item 7d45c6cd8be2，
            # 对齐 _execute_agent finally 的惰性回退写法）：本车道不经
            # _execute_agent 终态外口（终态指标行见上方 _log_lane_run_metrics
            # 收尾），不摘则
            # _run_harness 条目（run_id → adapter 名）随 dispute-judge run 数
            # 在长驻 daemon 中无界累积。覆盖成功/取消/冻结/判停/异常全部
            # 收口；组装期早退（_run_agent 从未进入）无登记，pop 幂等无副作用。
            # 键归一化（code-review item 7b9ef30fd308）：登记侧
            # _register_run_harness 按归一化 base 键写入（下方两表 pop 同
            # 口径），pop 键与登记键空间收敛——调用方注入带 -a<n>/-r<n> 后缀
            # id 时原样 pop 摘不到（长驻 daemon 下登记无界增长）。
            getattr(self, "_run_harness", {}).pop(
                self._normalize_run_id(run_id), None)
            # 工具面/回落归因登记随本终态 finally 一并摘除（code-review item
            # b1648030cbd6）：两表唯一既有摘除点在 _log_run_metrics（消费即
            # 摘除），而 _run_agent spawn 装配对本车道必然写入 _run_toolface
            # （_probe_spawn_toolface）、无显式链时还写 _run_provider_source
            # ——本车道全程不经该收尾，不摘则长驻 daemon 下登记无界增长
            # （键经 _normalize_run_id 归一，对齐两表登记键空间；pop 幂等，
            # 组装期早退无登记时零副作用）。
            _dj_base = self._normalize_run_id(run_id)
            getattr(self, "_run_toolface", {}).pop(_dj_base, None)
            getattr(self, "_run_provider_source", {}).pop(_dj_base, None)
            # dsh 会话归档投递（add-dsh-session-title-archive 3.3）：直调车道
            # 不经 _execute_agent 终态外口，随本终态 finally 挂钩（成功/失败
            # 终态全覆盖；登记无键时内部静默零动作，异常内部 fail-open）。
            self._dsh_session_tidy_on_terminal(run_id)

    def run_spec_review(self, spec_name: str, run_id: str | None = None) -> AgentRunResult:
        """Run the Spec Review Agent for a SPEC (add-spec-review-gate).

        方案评审门禁：drafted → reviewing 晋升后由 PM Engine 派发。
        与 run_dispute_judge 同属判官范式：不创建 worktree，cwd=主树，--add-dir 主树。

        - run_id 前缀 ``spec-review-<spec>-<ts>``（_RUN_PREFIXES 同步扩展）；
        - 评审者直接读取 SPEC 目录下的文档，无需额外输入 JSON；
        - 输出契约：``.fenix/spec-review/<spec>/.fenix-run-result.json``
          顶层 ``status`` 三取一（approved/repaired/rejected）+ findings/repairs 等；
        - 结果硬门复用 _check_agent_result_artifact。

        镜像结构锚点（code-review item bd2b7a402b0e）：本方法与 run_dispute_judge
        的「模型路由与缺省模型兜底 → env_overrides 装配 → provider marker 写入
        → max_turns 钳制 → spawn → 瞬断/切换/产物硬门 except 链 → finally 摘除
        harness 登记」骨架为复制粘贴关系（仅提示词/agent_type/期望产物不同）
        ——新增一类共性行为（env 注入项、可重试错误分类等）MUST 两处同步修改，
        历史上已多次被迫双处同步修补（先例 b5f807775ab0 / 7d45c6cd8be2）。

        Args:
            spec_name: SPEC 名。
            run_id: 预生成 run id；省略则生成 ``spec-review-<spec>-<ts>``。

        Returns:
            AgentRunResult（success 仅表示 run 正常收工；评审语义合法性由调用方
            读取结果文件校验）。
        """
        run_id = run_id or f"spec-review-{spec_name}-{int(time.time())}"
        result_path = spec_review_result_path(self.project_root, spec_name)
        # 陈旧结果防护与 run_dispute_judge 的口径差异说明（code-review item
        # 08f8f073c62a）：本车道结果路径同样按 spec 固定跨轮复用，但不做派发前
        # unlink + 收工补 run stamp——读侧消费（consume_review_result →
        # _check_agent_result_artifact）已按「结果文件 mtime ≥ 本轮 attempt 启动
        # 时刻」做新鲜度硬门（fix-verdict-read-failclosed D2 同款，fail-closed：
        # 陈旧残留被拦截走重试，不会替本轮放行）；固定路径残留令
        # salvage_result_from_transcript 因 target.exists() 放弃捞回亦为
        # fail-closed（不覆盖既有产物），正确性不受影响。dispute-judge 读侧
        # （_read_dispute_verdicts）按 run stamp 严格匹配，故走 unlink + 补
        # stamp 口径——两车道防护机制不同但同为 fail-closed。
        # 确保结果目录存在（与 run_dispute_judge 同口径：目录创建失败收口为
        # 结构化失败结果，OSError 不裸冒泡给调用方）
        try:
            result_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=0.0,
                error=f"spec review 结果目录创建失败: {e}",
            )

        try:
            prompt = self._build_prompt(
                spec_name, "spec-review",
                detail={"result_path": str(result_path)},
            )
        except Exception as e:
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=0.0,
                error=f"spec review prompt 构建失败: {e}",
            )

        # 模型路由 + 车道候选环（add-maintenance-lane-provider-failover 3.7，
        # 与 run_dispute_judge 3.8 镜像同步）：复用 agents.models.spec-review
        # 完整链逐候选执行（切换类失败换下一候选、marker 真实链下标；未分配
        # 走默认网关单次）。provider_name/model_override 预置链首语义：成功由
        # 候选环返回值覆盖，取消/冻结/判停等与候选无关的收口路径保持改造前
        # 「链首或 None」取值逐字段一致；链耗尽 catch-all 由异常属性回填最后
        # 尝试候选。
        assignment = self._get_agent_model_assignment("spec-review")
        provider_name = None
        model_override = None
        if assignment:
            provider_name = assignment[0][0]["name"]
            model_override = assignment[0][1]

        # 类型钳制收敛单点（63835b81527f 修复的 DRY 收敛，code-review item
        # b52339ebef51）：agents.max_turns 非法值回落缺省 300，钳制缘由与
        # 口径见 _clamped_max_turns。
        max_turns = self._clamped_max_turns()

        start_time = time.time()
        # 终态富指标行素材（code-review item e29d74671fe4，镜像 run_dispute_
        # judge 同款装配）：turns/usage/latency 仅收工路径由候选环返回值回填，
        # 失败收口按零样本语义取初值；run_ok 逐收口分支置位（与 AgentRunResult.
        # success 同源）。started_monotonic 单独取 monotonic 时钟——_log_lane_
        # run_metrics 按该钟计 duration，不与 start_time 的 wall clock 混用。
        _lane_started_monotonic = time.monotonic()
        turns = 0
        usage_info: dict = {}
        _stall_latency = None
        run_ok = False
        try:
            output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = self._run_agent_with_chain_failover(
                run_id=run_id,
                spec_name=spec_name,
                agent_type="spec-review",
                assignment=assignment,
                prompt=prompt,
                cwd=self.project_root,
                fallback_model=DEFAULT_GATEWAY_MODEL,
                max_turns=max_turns,
            )
            run_ok = True
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=True, duration_seconds=time.time() - start_time,
                turns_used=turns, output=output or "",
                provider_used=provider_name, model_used=model_override,
            )
        except RunCancelledError as e:
            # code-review item b5f807775ab0：人工取消专用收口（对齐主车道
            # _execute_agent_inner 的 R9 三型收口）——置位结构化 cancelled=True，
            # 不再降级为普通失败令 dispatch 消费侧只能靠 error 文本间接区分
            # 「被人工终止」与「真失败」。
            self.logger.warning(
                "agent_runner",
                f"spec review run 被人工取消 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=time.time() - start_time,
                error=CANCELLED_BY_ADMIN_ERROR_PREFIX
                + (f": {e.reason}" if e.reason else ""),
                cancelled=True,
                provider_used=provider_name, model_used=model_override,
            )
        except FrozenTerminatedError as e:
            # code-review item b5f807775ab0：冻结终止专用收口——独立
            # frozen_terminated 结构化字段（主车道 dispatch 据此写 _frozen_hold
            # 而非 _cancelled_hold），与取消通道并列、互不读写。
            self.logger.warning(
                "agent_runner",
                f"spec review run 因 spec 冻结被终止 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=time.time() - start_time,
                error=FROZEN_TERMINATED_ERROR_PREFIX
                + (f": {e.reason}" if e.reason else ""),
                frozen_terminated=True,
                provider_used=provider_name, model_used=model_override,
            )
        except RunStallBudgetExceededError as e:
            # code-review item b5f807775ab0：停滞判停止损专用收口——AgentRunResult
            # 无独立字段，对齐主车道「前缀即语义标签」约定（[run-stall-budget]
            # 供终态日志机械识别），不再混入普通失败文本。下方 catch-all 的
            # api_error_status/conn_error 透传（evo-fix-spec-review-infra-
            # attribution-bridge 1.2）不受影响：三类终止异常本就不携带这两个
            # 属性，专用分支先行命中后 catch-all 只收真正的失败通道。
            self.logger.warning(
                "agent_runner",
                f"spec review run 停滞判停止损 '{spec_name}': {e}",
            )
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=time.time() - start_time,
                error=RUN_STALL_BUDGET_ERROR_PREFIX
                + f" 命中判据 {e.criterion}: {e.detail}",
                provider_used=provider_name, model_used=model_override,
            )
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"spec review run 失败 '{spec_name}': {e}",
            )
            # 链耗尽/非切换失败异常携带最后尝试候选（车道候选环 additive
            # 挂载）——终态 provider 维度取最后尝试候选而非链首（R5；镜像
            # run_dispute_judge catch-all 同步）。
            provider_name = getattr(e, "provider_name", None) or provider_name
            model_override = getattr(e, "model_override", None) or model_override
            return AgentRunResult(
                run_id, spec_name, "spec-review",
                success=False, duration_seconds=time.time() - start_time,
                error=str(e),
                provider_used=provider_name, model_used=model_override,
                # evo-fix-spec-review-infra-attribution-bridge 1.2：归因桥接——
                # _run_agent 失败路径已在异常上挂 api_error_status / conn_error
                # （挂载先例见本文件 _run_agent 的 exc 挂载段），catch-all 从
                # 异常对象回填进 AgentRunResult，不再只落 error=str(e)：stderr
                # 经 _denoise_stderr 降噪后只剩 "Exit code: 1"，文本分类对限流
                # 类失败恒 False，结构化字段是失败分类层（spec_review 车道
                # _classify_run_failure）唯一可靠的供给瞬态归因来源。非 API 错误
                # 异常（取消/冻结终止等）不携带这两个属性，getattr 缺省 None
                # 自然回退文本分类，行为不变。
                api_error_status=getattr(e, "api_error_status", None),
                conn_error=getattr(e, "conn_error", None),
                # evo-add-review-failure-attribution 1.1：失败行归因括注素材
                # 并列透出——stderr_tail 复用 maintenance_runs._stderr_tail_
                # summary 读异常原始 stderr_lines（降噪前原文，追溯用非判别
                # 用），exit_code 读异常退出码（对齐 exc.exit_code 挂载先例）。
                # 不改共享底座错误文本（error=str(e) 原样保留，proposal
                # Out of Scope：全车道指纹骨架不动）。
                stderr_tail=_stderr_tail_summary(getattr(e, "stderr_lines", None)),
                exit_code=getattr(e, "exit_code", None),
            )
        finally:
            # 终态富指标行（code-review item e29d74671fe4，镜像 run_dispute_
            # judge 同款收尾）：本车道此前只有 _run_agent 内置 context metrics
            # 行（无 terminal/provider/harness 键）。落点在本 finally 顶、登记
            # 摘除之前——_log_run_metrics 仍能从 _run_harness / _run_toolface
            # 登记消费品牌/工具面维度（消费即摘除的既有口径），落行失败由其
            # 内部吞掉不阻断下方登记摘除。组装期早退（目录创建/prompt 构建
            # 失败）不经本 finally，零 turns/零时长行不落（对齐 helper 组装
            # 期早退不落行约定）。
            _log_lane_run_metrics(
                self,
                run_id=run_id,
                spec_name=spec_name,
                agent_type="spec-review",
                started_monotonic=_lane_started_monotonic,
                turns=turns,
                usage_info=usage_info,
                run_ok=run_ok,
                provider_name=provider_name,
                latency=_stall_latency,
            )
            # 品牌登记随直调车道终态外口摘除（code-review item 7d45c6cd8be2，
            # 对齐 _execute_agent finally 的惰性回退写法）：本车道不经
            # _execute_agent 终态外口（终态指标行见上方 _log_lane_run_metrics
            # 收尾），不摘则
            # _run_harness 条目（run_id → adapter 名）随 spec-review run 数
            # 在长驻 daemon 中无界累积。覆盖成功/取消/冻结/判停/异常全部
            # 收口；组装期早退（_run_agent 从未进入）无登记，pop 幂等无副作用。
            # 键归一化（code-review item 7b9ef30fd308，镜像 dispute-judge
            # finally 同口径）：登记侧 _register_run_harness 按归一化 base 键
            # 写入（下方两表 pop 同口径），pop 键与登记键空间收敛——调用方
            # 注入带 -a<n>/-r<n> 后缀 id 时原样 pop 摘不到（长驻 daemon 下
            # 登记无界增长）。
            getattr(self, "_run_harness", {}).pop(
                self._normalize_run_id(run_id), None)
            # 工具面/回落归因登记随本终态 finally 一并摘除（code-review item
            # b1648030cbd6，镜像 dispute-judge finally 同口径）：上方 _log_run_
            # metrics 收尾已对两表消费即摘除，此处 pop 为登记缺失/打桩替身
            # 未落行时的兜底——spawn 装配登记的 _run_toolface /
            # _run_provider_source 键不摘则长驻 daemon 下无界增长（键经
            # _normalize_run_id 归一；pop 幂等，组装期早退零副作用）。
            _sr_base = self._normalize_run_id(run_id)
            getattr(self, "_run_toolface", {}).pop(_sr_base, None)
            getattr(self, "_run_provider_source", {}).pop(_sr_base, None)
            # dsh 会话归档投递（add-dsh-session-title-archive 3.3）：同
            # dispute-judge 直调车道——不经 _execute_agent 终态外口，随本
            # 终态 finally 挂钩。
            self._dsh_session_tidy_on_terminal(run_id)

    def _planner_throttle_semaphore(self) -> Optional[threading.BoundedSemaphore]:
        """按配置惰性重建 planner 节流信号量（0/缺省=不节流）。

        add-planner-efficiency（planner-generation-throttle 2.1）：配置键
        ``verify.planner_max_concurrent``。热更新生效——每次 run_planner
        重新读配置，上限变化即重建 BoundedSemaphore。
        返回 None 表示未开启节流（调用方不获取、直接派发）。

        热更新权衡（code-review item 0c7a13607c46 登记）：重建不迁移旧实例
        上的既有占位——旧信号量仍持槽在跑的 planner run 不占新实例槽位
        （新实例以满槽启动），旧 run 全部收工之前实际并发 = 旧持槽数 +
        新上限，可短暂越过新配置上限（如 2→1 时瞬时并发 3）。精确收敛需
        记录旧实例内部计数并按差额构造补偿信号量，复杂度不划算：节流属
        软保护、越限窗口仅为旧 run 剩余时长，按「注释登记不补偿」处置。
        """
        global _PLANNER_SEMAPHORE, _PLANNER_SEMAPHORE_LIMIT
        limit = self._get_config("verify.planner_max_concurrent", 0) or 0
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 0
        if limit <= 0:
            return None
        with _PLANNER_SEMAPHORE_LOCK:
            if _PLANNER_SEMAPHORE is None or _PLANNER_SEMAPHORE_LIMIT != limit:
                # 重建不迁移旧实例占位（权衡登记见 docstring）：过渡窗口内
                # 实际并发可短暂越过新上限（旧持槽数 + 新上限）。
                _PLANNER_SEMAPHORE = threading.BoundedSemaphore(limit)
                _PLANNER_SEMAPHORE_LIMIT = limit
                self.logger.info(
                    "agent_runner",
                    f"planner 生成节流启用：跨管线并发上限 {limit} "
                    f"（verify.planner_max_concurrent）",
                )
            return _PLANNER_SEMAPHORE

    def _planner_throttle_acquire(self, spec_name: str, run_id: str,
                                  sem: threading.BoundedSemaphore) -> bool:
        """持槽等待信号量直至获取，或排队期命中取消旗标提前放弃（可观测 +
        等待期保活，design D2 备选方案）。

        Returns: True=已获取（调用方 finally MUST release）；False=排队期命中
        取消旗标（未获取，调用方 MUST NOT release、直接收口为取消结果）。

        - 排队无时长上限：本方法无限等待直至 acquire 成功（返回 True）或
          排队期命中取消旗标（返回 False）才返回，等待期靠保活心跳维持
          run 流新鲜；
        - ``sem`` 必须传入调用方经 _planner_throttle_semaphore() 取得的同一
          实例——acquire 与调用方 finally 的 release 须落在同一对象。若在此
          处无锁重读模块全局，热更新重建信号量的窗口内会 acquire 到新对象、
          release 落到旧对象（旧对象无对应 acquire 时抛 ValueError 且新对象
          槽位泄漏）；
        - 排队可观测：等待开始时打 INFO 日志（spec 名 + 并发上限），
          时间轴可审计；
        - 等待期保活：run 尚未启动（_execute_agent 内才创建 attempt run），
          以带超时的 acquire 轮询获取，等待期间按心跳周期向预生成 run 文件
          追加 ``throttled-wait`` 事件行——保持 run 流新鲜，避免等待超过
          stuck 阈值（160min）且无写入时被 recovery watch 误判为
          stuck/dispatch_stalled（spec「排队不被误判」Scenario）。
        - 排队期取消（code-review item 384d41a7e2fa）：每轮轮询检查取消旗标，
          命中即返回 False——取消意图不再被延迟到 acquire 成功后才在 attempt
          顶守卫收口，也不再在等待期占一个 planner 并发名额把其它排队的
          planner 无谓推后；RunCancelledError 本身仍不可达（无子进程可终止），
          已获取路径的释放义务由调用方 finally 承担。
        """
        self.logger.info(
            "agent_runner",
            f"planner 节流排队中: spec={spec_name} run={run_id} "
            f"并发上限 {_PLANNER_SEMAPHORE_LIMIT}（持槽等待）",
        )
        # 预生成 run 文件：等待期保活事件写入目标（避免无文件可写）
        runs_dir = self.project_root / ".fenix" / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_file = runs_dir / f"{run_id}.jsonl"
        try:
            run_file.touch(exist_ok=True)
        except OSError:
            pass
        deadline = time.monotonic() + THROTTLED_WAIT_HEARTBEAT_SECONDS
        while True:
            # 排队期取消检查（code-review item 384d41a7e2fa）：命中即放弃排队，
            # 补一条 cancelled 终态行（文件已建，末行不应停在排队/保活事件上）
            # 后返回未获取标记——调用方跳过派发且不 release 未持有的信号量。
            if self._cancel_is_requested(run_id):
                # 取键归一化（code-review item e2bc9f6456fe）：对齐 run_planner
                # 排队取消收口（item 22156e558ea2）口径，旗标判定与 meta 取值
                # 收敛到同一 base 键，防带 -a/-r 后缀 id 时 reason/by 静默退化。
                meta = self._cancel_meta.get(self._normalize_run_id(run_id), {})
                try:
                    append_run_line(run_file, {
                        "type": "cancelled",
                        "reason": meta.get("reason", ""),
                        "by": meta.get("by", "admin"),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError:
                    pass
                self.logger.info(
                    "agent_runner",
                    f"planner 节流排队期命中取消旗标: spec={spec_name} "
                    f"run={run_id}——放弃排队（未获取信号量，不派发）",
                )
                return False
            # 单次 acquire 拆成小片（code-review item da172f03bf66）：片超时
            # 返回即回到循环顶复查取消旗标，排队期取消请求最迟一个切片内被
            # 感知（原 60s 单片粒度会把感知延迟放大到分钟级且持续占住排队
            # 位）；保活心跳仍按下方 deadline 口径约每 60s 一次，节流/保活
            # 语义不变。
            if sem.acquire(timeout=_PLANNER_THROTTLE_CANCEL_POLL_SECONDS):
                # 获取成功，补一次保活事件标记正式开始
                try:
                    append_run_line(run_file, {
                        "type": "throttled-wait",
                        "event": "acquired",
                        "spec": spec_name,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError:
                    pass
                return True
            # 等待仍在继续：保活心跳（约每 60s 一次），run 流保持新鲜
            if time.monotonic() >= deadline:
                deadline = time.monotonic() + THROTTLED_WAIT_HEARTBEAT_SECONDS
                try:
                    append_run_line(run_file, {
                        "type": "throttled-wait",
                        "event": "heartbeat",
                        "spec": spec_name,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError:
                    pass

    def ensure_planner_route_map(self, spec_name: str) -> Path | None:
        """阶段1 前置接入：对 spec 当前使用的 impl worktree 生成/复用路由地图。

        add-planner-efficiency（planner-route-map 1.1）。verification.py 阶段1
        进入处调用；复用键=worktree HEAD（未变跳过）。worktree 尚未创建
        （首轮 planner 派发前没有 planner worktree）时无操作返回 None——
        真正的生成兜底在 ``_execute_agent_inner`` planner 分支（worktree 创建
        后、prompt 组装前，HEAD 键控）。两者共用 ``ensure_route_map``，幂等。

        Returns: 地图文件路径或 None（fail-open / 无可用 worktree）。
        """
        if not spec_name:
            return None
        try:
            wt = self.worktree_manager.find_implementer_worktree(spec_name)
        except Exception:
            return None
        if wt is None:
            return None
        try:
            return ensure_route_map(Path(wt), self.project_root, self.logger)
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"route-map 生成异常（fail-open）'{spec_name}': {e}",
            )
            return None

    def run_fast_track(self, spec_name: str, pre_wt_path: Path | None = None) -> AgentRunResult:
        """Run the Fast-Track Agent for a SPEC (single run: implement + verify).

        Fast-track run 同时完成实现与验证（实现+场景设计+验证+判定）。
        生成的分支与成功路径 merge 语义与 implementer 一致；budget 沿用
        impl_run_budget（走 impl- 前缀 run_id，复用既有计数/对账路径）。

        Args:
            spec_name: SPEC 名称。
            pre_wt_path: 可选。非 None 时在既有 worktree 内续做
                （interrupt-recovery-preserve 恢复续做），不创建新 worktree；
                语义与 ``run_implementer`` 的 pre_wt_path 相同。
        """
        run_id = f"impl-{spec_name}-{int(time.time())}"
        return self._execute_agent(
            spec_name, "fast-track", run_id, pre_wt_path=pre_wt_path
        )

    def run_repair(self, spec_name: str, wt_path: Path,
                   conflict_summary: dict | None = None) -> AgentRunResult:
        """Run the Repair Agent for a SPEC in an existing worktree.

        add-merge-back-repair-lane D5：merge-back 语义冲突失败后，在实现分支
        一侧原地修复（把 main 合进分支、解决冲突、跑测试、commit）。与普通
        implementer 的差异：
        - run_id 前缀 ``repair-<spec>-<ts>``（Dashboard/runs 可辨识，不计入
          fix 族谱；repair<->fix 异名不触发同根互斥）；
        - **不创建新 worktree**：使用调度层解析好的 repair 载体（原地或换壳）；
        - token 记所属 spec 名下（走既有 ``_accumulate_token_usage`` ——
          repair agent 的消耗计入实现预算，design「repair 轮计入该 spec 的
          实现预算」）；
        - worktree 生命周期交由调用层（dispatch）管理：成功与失败都不清理
          worktree（worktree_kept=True），保证多轮 repair 可原地复用或终态回收。

        Args:
            spec_name: SPEC 名称。
            wt_path: repair 载体 worktree 路径（调度层经三态解析）。
            conflict_summary: 冲突分类摘要 dict（prompt 注入，缺省 {}）。
        """
        run_id = f"repair-{spec_name}-{int(time.time())}"
        return self._execute_agent(
            spec_name, "repair", run_id,
            pre_wt_path=wt_path,
            conflict_summary=conflict_summary or {},
        )

    def _clear_admin_disposition(self, disp_path: Path):
        _clear_admin_disposition(disp_path)

    def _delete_admin_disposition(self, disp_path: Path):
        _delete_admin_disposition(disp_path)

    def _clear_self_review_out(self, out_path: Path):
        _clear_self_review_out(out_path)

    def _delete_self_review_out(self, out_path: Path):
        _delete_self_review_out(out_path)

    def _accumulate_self_review_tokens(self, date_str: str, usage_info: dict) -> None:
        _accumulate_self_review_tokens(self, date_str, usage_info)

    def _delete_evolution_out(self, out_path: Path):
        _delete_evolution_out(out_path)

    def _accumulate_evolution_tokens(self, run_id: str, usage_info: dict) -> None:
        _accumulate_evolution_tokens(self, run_id, usage_info)

    def _build_isolated_settings(self, provider_model: str = "") -> dict:
        """构造隔离 settings.json：enabledPlugins / hooks / env 子代理模型映射（spec D2/D3）。

        code-review item de34cae90516：实现单一来源在
        core.agent_runner.harness.claude_adapter，本方法仅薄委托（self.project_root
        /self.config 注入显式参数），签名与产物不变，调用点零改动。

        从 ~/.claude/settings.json 复制 enabledPlugins（缺省 superpowers）。hooks 从
        .fenix/agent-settings.json 复制（PreToolUse block-image-read）。不复制宿主
        ~/.claude/settings.json 的 env 模型名映射——那属于 cc-switch 网关、对直连
        Provider 无用且有毒化子代理解析的风险（如陈旧 hy3）。Provider 的
        ANTHROPIC_MODEL/BASE_URL/API_KEY 经进程 env 注入。

        fix-agent-lane-efficiency D1：当传入 provider_model（直连 Provider 车道）时，
        额外注入一段**按该 provider 重算**的 env 模型映射——CLAUDE_CODE_SUBAGENT_MODEL
        与 ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL 均映射到 provider 自身模型，
        取值优先级为 agents.subagent_model_override（非空）→ provider_model。这使
        子代理 tier 解析永不回落到宿主 cc-switch 的官方模型名（直连 Provider 无此
        模型 → model_not_found 404）。provider_model 为空（未分配 provider，走默认
        网关）时不写任何 env——该路径行为与变更前逐字节一致。
        """
        return build_isolated_settings(
            self.project_root, provider_model, getattr(self, "config", None))

    # fix-agent-lane-efficiency D1：隔离 settings.json 内容版本标记。旧版本（无 env
    # 子代理模型映射）settings.json 在已部署机器上已存在（_ensure_agent_config_dir 现行
    # 「marker 已存在即 return」会永不重建）——实现版本标记 + 内容不匹配时原子重写，
    # 使新映射在存量隔离目录上也生效。code-review item de34cae90516：常量只保留
    # core.agent_runner.harness.claude_adapter 一份定义，此处类属性转发维持既有
    # 消费面（双份独立定义会被另一侧旧实现按内容不匹配来回重写同一 settings.json）。
    ISOLATED_SETTINGS_SCHEMA_VERSION = _ISOLATED_SETTINGS_SCHEMA_VERSION

    def _ensure_agent_config_dir(self, provider_name: str, provider_model: str = "") -> Path:
        """按需生成并返回 Provider 的隔离配置目录（spec D1/D2/D5）。

        code-review item de34cae90516：实现单一来源在
        core.agent_runner.harness.claude_adapter（此前 runner 侧保留的逐行等价
        副本与生产车道实际写入口双源并存），本方法仅薄委托——self.project_root
        /self.config 注入显式参数，签名与产物不变，调用点零改动。

        目录：.fenix/agent-config/<provider_name>/，含 settings.json 与指向
        ~/.claude 的 skills/plugins symlink（源目录不存在则跳过，优雅降级）。
        幂等：settings.json 已存在且内容与将写入内容一致（含 schema 版本标记）则
        跳过重建；存在旧版/内容不匹配时原子重写（tempfile + os.replace，保留既有
        symlink）。并发首次创建由原子 mkdir + temp+rename 写文件兜底。

        fix-agent-lane-efficiency D1：传入 provider_model（直连 Provider 车道）时
        settings.json 含按 provider 重算的 env 子代理模型映射；存量旧 settings.json
        （无 env 段）会被内容比对识别并原子重写为最新映射。
        """
        return ensure_agent_config_dir(
            self.project_root, provider_name, provider_model,
            getattr(self, "config", None))

    # ── add-impl-code-review-gate：run 级 ocr 配置写入 ─────────────────────
    # 写一份 run 级 .opencodereview/config.json 到 provider 隔离目录的
    # ocrcfg/ 子目录，使 ocr 复用分配给本次 implementer run 的那个 provider
    #（baseurl/apikey/model 与 fenix 记账同源）。包装器 bin/ocr_review.py 把
    # HOME 指向该子目录后 exec ocr，ocr 读 $HOME/.opencodereview/config.json。

    def _ocr_home_for_provider(self, provider_name: str) -> Path:
        """返回包含 .opencodereview/config.json 的 HOME 目录（即 ocrcfg/ 本身）。

        不变量：返回值 P 满足 (P / ".opencodereview" / "config.json").is_file()
        当写入成功；ocr 只认 $HOME/.opencodereview/config.json，HOME 指到父
        目录则配置文件永远读不到（design D2）。
        """
        return self.project_root / ".fenix" / "agent-config" / provider_name / "ocrcfg"

    def _write_run_ocr_config(self, provider: dict, model: str) -> Optional[Path]:
        """写 run 级 ocr 配置，返回 HOME 目录路径（失败返回 None）。

        在 _ensure_agent_config_dir 建立的 provider 隔离目录下建 ocrcfg/
        子目录，写 .opencodereview/config.json（原子替换，同款 _ensure_agent_config_dir
        手法）。provider 名固定为 "fenix-impl"（避免与 ocr 内置预设名撞名）；
        url 原样透传 provider["baseurl"]（不追加版本后缀，实测 ocr 自行拼
        /v1/messages）。

        ``timeout_sec`` 来源：``ConfigLoader.get_impl_code_review_timeout_sec``
        解析 ``verify.impl_code_review_timeout_sec`` 的结果（缺省 600，秒）。
        语义：ocr LLM 单请求超时（连响应头都算在内）——不配置时 ocr 走其内置
        300s 默认，实测 8 路并发 + 300s 单请求超时会撞穿首字节等待导致大面积
        文件级 timeout（duration_to_headers_ms 恰 300000）；注入后确定性生效
        （探针实验：timeout_sec=20 时 duration_to_headers_ms≈20000）。

        Args:
            provider: 已选定的 provider dict（含 name/baseurl/apikey）
            model: 本轮实际生效的模型名（与 fenix 记账同源）
        Returns:
            HOME 目录路径（ocrcfg/ 本身），或写入失败时 None
        """
        try:
            from core.config import ConfigLoader as _CLOCR

            provider_name = provider.get("name", "unknown")
            home_dir = self._ocr_home_for_provider(provider_name)
            ocr_cfg_dir = home_dir / ".opencodereview"
            ocr_cfg_dir.mkdir(parents=True, exist_ok=True)
            config_path = ocr_cfg_dir / "config.json"
            config_data = {
                "provider": "fenix-impl",
                "custom_providers": {
                    "fenix-impl": {
                        "api_key": provider.get("apikey", ""),
                        "url": provider.get("baseurl", ""),
                        "protocol": "anthropic",
                        "model": model,
                        # add-impl-code-review-tuning：ocr LLM 单请求超时（秒），
                        # 与 api_key/url/protocol/model 同批原子写入。
                        "timeout_sec": _CLOCR.get_impl_code_review_timeout_sec(
                            self.config
                        ),
                    }
                },
            }
            # 原子替换（code-review item a340597064c9：mkstemp 唯一临时名——
            # 固定 .config.json.tmp 并发写同一路径时交错截断写坏 config.json，
            # 与 _copyback_run_result 的 _write_atomic 同款手法）
            fd, tmp_name = tempfile.mkstemp(
                prefix=".config.json.", suffix=".tmp", dir=str(ocr_cfg_dir))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(config_data, ensure_ascii=False, indent=2))
                os.replace(tmp_path, config_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            return home_dir
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"[impl-code-review-gate] _write_run_ocr_config 失败，跳过 ocr 注入: {e}",
                {"provider": provider.get("name", "unknown"), "model": model},
            )
            return None

    def _select_chain_candidate(self, chain, spec_name: str, agent_type: str,
                                 now: float | None = None,
                                 skip_indexes=None) -> int:
        """在候选链上选择首个「未熔断且未处于 switch 冷却」的候选下标（add-provider-failover）。

        design D3：链选择跳过 switch-cooldown 中或 4xx 熔断中的候选；返回值用于落点。
        全部候选都冷却 → 返回 -1（调用方据 chain_exhausted 失败语义处理，不启动进程、
        不计入 spec 重试消耗）。

        Args:
            chain: ConfigLoader.get_agent_model_assignment 返回的候选链
                （list[(provider_dict, model)]），可为空。
            skip_indexes: 本 run 内已尝试候选下标集合（add-maintenance-lane-
                provider-failover：车道候选环的单 run 内换候选保证——候选
                尝试上限=链长且 MUST NOT 重复同一候选；簿记面 fail-open（无
                冷却记账）时选择器不得依赖冷却状态前进，由调用方传已试下标
                兜底。dispatch attempt 环不传（其链前进依赖冷却记账既有语义）。
        """
        now = self._now() if now is None else now
        for idx, (provider, _model) in enumerate(chain):
            if skip_indexes and idx in skip_indexes:
                continue
            name = provider["name"]
            if self.is_circuit_open(name, now=now):
                continue
            if self.is_switch_cooldown(name, now=now):
                continue
            return idx
        return -1

    # ── 维护/判官范式车道候选环（add-maintenance-lane-provider-failover D1）──
    # 车道侧单 run 候选环的唯一实现：六条 LLM 维护车道经
    # maintenance_runs._run_lane_agent_with_failover 薄封装进入，判官范式
    # 车道（run_spec_review / run_dispute_judge）直接调用。复用 dispatch
    # attempt 环的判定/冷却原语（_switch_signal_text / classify_* /
    # _record_switch_cooldown / _record_unrecognized_model），不与 attempt
    # 环共享计数状态——车道不绑 worktree/spec 重试/result gate 语义
    # （design D1 备选 B 否决理由）。
    # 候选失败时须保留到终态归因的结构化属性（api_error_status /
    # result_text / stderr_lines / exit_code / conn_error / api_timeout）：
    # code-review 429 重派归因（claude_api_error_status）、admin 证据四件套
    # （_admin_failure_evidence）与判官范式 catch-all 归因桥接都从异常对象
    # 读这些键；链耗尽聚合异常按此清单逐项拷贝。
    _FAILOVER_PRESERVED_EXC_ATTRS = (
        "api_error_status", "result_text", "stderr_lines", "exit_code",
        "conn_error", "api_timeout",
    )

    def _run_agent_with_chain_failover(
        self, run_id: str, spec_name: str, agent_type,
        assignment, prompt: str, cwd,
        fallback_model=None,
        provider_env: Dict[str, str] | None = None,
        post_provider_env: Dict[str, str] | None = None,
        max_turns: int | None = None,
        marker_spec_name: str | None = None,
        marker_agent_type: str | None = None,
    ) -> tuple:
        """车道单 run 候选环：按链逐候选执行 `_run_agent`，切换类失败换下一候选。

        design D1/D3/D5/D6/D7（add-maintenance-lane-provider-failover）：

        - ``assignment`` 为空 → 既有回退语义单次执行（``fallback_model``，
          不写 provider_marker，行为与未配置 ``agents.models`` 时逐字段一致，
          R1/R7）；
        - 非空链 → 逐候选：``_select_chain_candidate`` 选首个未熔断且未处于
          switch/限流冷却的候选（跳过不可用候选）→ provider env 组装
          （``_apply_provider_env`` → ``post_provider_env`` 后置合并，D7：
          evolution 等车道专属 env 的顺序不变量）→ 写 provider_marker（真实
          ``chain_index``/``chain_len`` + additive ``attempt``）→ ``_run_agent``
          （解包 5 元）；
        - 候选以切换类错误失败（判定单源 ``_switch_signal_text`` +
          ``classify_switch_error``，R3：MUST NOT 读降噪文本反推）→ 429 记
          限流冷却（``PROVIDER_RATELIMIT_COOLDOWN_SECONDS``）、拒模型记
          ``_record_unrecognized_model`` + switch 冷却、其余切换类记 switch
          冷却，换下一候选；候选尝试上限 = 链长（R2）；
        - 非切换错误（4xx 配额/鉴权、业务失败、超时等）原样上抛（R4）；
        - 全链冷却/耗尽 → 抛含 ``[model-chain-unavailable]`` 的 RuntimeError
          且不再启动进程（D6）；链尾候选以切换类失败耗尽时，聚合异常保留
          最后一次失败的各结构化属性（429 终局重派归因依赖，D5/R4 of
          code-review 车道）；
        - 簿记面（marker 写点 / 冷却与拒模型记账 / 当日 attempt 计数）对
          替身 runner 缺方法 fail-open（getattr 探测，R7）；判定原语
          （``_switch_signal_text`` 等）不 fail-open——缺失即 AttributeError
          fail-loud（design Risks：旧代码单独 cherry-pick 不得静默回退）。

        Returns:
            5 元组 ``(output, turns, session_id, usage_info, stall_latency)``
            （与 ``_run_agent`` 逐字段同形）+ ``provider_name``（实际候选
            provider 名；回退路径 None）+ ``model_override``（实际模型名；
            回退路径为 ``fallback_model``），共 7 元。
        """
        chain = list(assignment) if assignment else []
        if not chain:
            env = dict(provider_env or {})
            if post_provider_env:
                env.update(post_provider_env)
            output, turns, session_id, usage_info, stall_latency = self._run_agent(
                prompt, cwd, run_id, fallback_model, env,
                max_turns=max_turns, spec_name=spec_name, agent_type=agent_type,
            )
            return output, turns, session_id, usage_info, stall_latency, None, fallback_model

        chain_len = len(chain)
        attempt = 0
        failed_candidates: list[dict] = []
        tried_indexes: set[int] = set()
        last_exc: Exception | None = None
        last_error_text = ""
        reject_hits = 0
        # 车道名（日志/归因）：个别车道 _run_agent 不传 agent_type（超时覆盖
        # 查询面保持现状）但观测与归因文案仍须点名车道——取 marker 车道名，
        # 缺省回落 spec_name。
        lane_name = agent_type or marker_agent_type or spec_name
        while attempt < chain_len:
            idx = self._select_chain_candidate(chain, spec_name, agent_type,
                                               skip_indexes=tried_indexes)
            if idx < 0:
                break  # 全链冷却：廉价失败，不启动进程（D6）
            provider, model_override = chain[idx]
            attempt += 1
            provider_name = provider.get("name")
            # 当日 provider attempt 计数（design D5 / spec 4.2）：与 dispatch
            # attempt 环（_resolve_provider_candidate）同口径——本候选环每次实际
            # 尝试候选前计一次。缺此记账时，经本环派发的 dispute-judge / spec-review
            # 与维护车道对 pm.failover.daily_attempts_warn 的当日超额 WARNING 失明。
            # 簿记面 fail-open（R7）：替身 runner 缺方法时 getattr 探测跳过。
            daily_attempt_fn = getattr(self, "_record_daily_provider_attempt", None)
            if callable(daily_attempt_fn):
                daily_attempt_fn(provider_name)
            env = dict(provider_env or {})
            _apply_provider_env(env, provider, model_override, self)
            if post_provider_env:
                env.update(post_provider_env)
            marker_fn = getattr(self, "_write_provider_marker", None)
            if callable(marker_fn):
                # marker 专用 spec/agent 名（缺省与 _run_agent 同名）：个别
                # 车道 _run_agent 不传 agent_type（超时覆盖查询面保持现状）
                # 但 marker 仍须写车道名（self-review/evolution 先例）。
                try:
                    marker_fn(run_id,
                              marker_spec_name if marker_spec_name is not None else spec_name,
                              marker_agent_type if marker_agent_type is not None else agent_type,
                              provider_name,
                              model_override, idx, chain_len, attempt)
                except Exception as e:  # noqa: BLE001 — 观测增强，写失败不阻断
                    self.logger.warning(
                        "agent_runner",
                        f"provider_marker 写入失败 {run_id}（车道候选环，不阻断）: {e}",
                    )
            try:
                output, turns, session_id, usage_info, stall_latency = self._run_agent(
                    prompt, cwd, run_id, model_override, env,
                    max_turns=max_turns, spec_name=spec_name, agent_type=agent_type,
                )
            except Exception as e:
                error = str(e)
                # ── 终止专用异常豁免（code-review item 821ad7d821d0）──
                # RunCancelledError / FrozenTerminatedError /
                # RunStallBudgetExceededError 三类终止通道（主车道专用 except
                # 先于 catch-all 的排列即同款正确形态）是终止语义的最强形态
                # 非切换错误；但 str 携带自由文本（取消 reason 是管理员经
                # cancel_run 传入的任意文案、冻结 reason 含 spec 名、判停
                # detail 含统计快照），会命中 classify_switch_error 词表被误判
                # 切换类——provider 被误记 switch/限流冷却（实例级共享状态，
                # 殃及其它 run 派发）且换候选重新 spawn：取消旗标已在 _run_agent
                # 轮询环 finally 于 raise 前清除，被取消的 run 会在新 provider
                # 上完整重跑，取消/冻结/判停语义失效。原样上抛（经
                # _attach_candidate_context 挂归因），不进切换判定、不记冷却、
                # 不推进候选。
                if isinstance(e, (RunCancelledError, FrozenTerminatedError,
                                  RunStallBudgetExceededError)):
                    _attach_candidate_context(
                        e, provider_name, model_override, idx, chain_len,
                        failed_candidates)
                    raise
                # ── 派发前连通预检顺延豁免（code-review item 66ae52298a43）──
                # 与 _execute_agent_inner catch-all 同口径：预检 RuntimeError
                # 的 detail 携带 gaierror 原文（如「Name or service not known」），
                # 会命中 SWITCH_ERROR_CONN_PATTERNS 被 classify_switch_error
                # 误判切换类——逐候选记 300 秒 switch 冷却并烧尽整条链，聚合
                # 异常被误标 [model-chain-unavailable]；冷却记账是实例级共享
                # 状态，误记会让随后共享同一链的全部车道派发 chain_exhausted
                # 廉价失败（每天网络断供窗口现实可达）。进程从未启动、未向
                # provider 发出任何请求：原样上抛（经 _attach_candidate_context
                # 挂归因），不记 switch/限流冷却、不推进候选。
                if error.startswith(CONNECTIVITY_PREFLIGHT_DEFERRED_PREFIX):
                    _attach_candidate_context(
                        e, provider_name, model_override, idx, chain_len,
                        failed_candidates)
                    raise
                # 切换判定单源（R3）：富信号文本（error + result_text +
                # api_error_status）喂 classify_switch_error；降噪文本反推
                # 与 stderr 噪声行回填均禁止。
                switch_signal = self._switch_signal_text(error, e)
                if not self.classify_switch_error(switch_signal):
                    # 非切换错误：原样上抛（R4）——归因上下文 additive 挂载
                    # （车道 except 据此回填 provider 维度；挂载失败不改变
                    # 上抛语义，个别不可挂属性的异常静默跳过）。
                    _attach_candidate_context(
                        e, provider_name, model_override, idx, chain_len,
                        failed_candidates)
                    raise
                failed_candidates.append({
                    "provider": provider_name, "model": model_override,
                    "chain_index": idx,
                })
                # 单 run 内换候选保证（R2）：已试下标本地记账——簿记面 fail-open
                #（无冷却记账）时选择器不得重复选同一候选烧链。
                tried_indexes.add(idx)
                last_exc = e
                last_error_text = error
                is_ratelimit = self.classify_ratelimit_error(switch_signal)
                is_reject = self.classify_unrecognized_model_error(switch_signal)
                cooldown_fn = getattr(self, "_record_switch_cooldown", None)
                if is_ratelimit:
                    # 429 限流冷却：独立常量时长（复用 switch 冷却通道，D3）；
                    # 报文携带重置时间戳时冻结至重置时刻（evo-quota-reset-
                    # dispatch-freeze 1.1：冷却到期取 max(固定冷却, 重置时刻)，
                    # 解析失败/已过期回退固定冷却）
                    if callable(cooldown_fn):
                        cooldown_fn(
                            provider_name,
                            cooldown_seconds=PROVIDER_RATELIMIT_COOLDOWN_SECONDS,
                            reset_epoch=self.parse_quota_reset_epoch(switch_signal),
                        )
                else:
                    if is_reject:
                        reject_hits += 1
                        record_reject = getattr(
                            self, "_record_unrecognized_model", None)
                        if callable(record_reject):
                            record_reject(
                                provider_name, model_override, run_id, spec_name)
                    # 其余切换类（拒模型/5xx/连接类）：默认 switch 短冷却
                    if callable(cooldown_fn):
                        cooldown_fn(provider_name)
                if is_ratelimit:
                    reason = "429"
                elif is_reject:
                    reason = "unrecognized_model"
                else:
                    code = self.parse_api_error_status(switch_signal)
                    reason = "5xx" if (code is not None and 500 <= code <= 599) else "conn"
                # 换候选日志（R5）：车道 / 前候选 / 后候选 / 原因。
                # 冷却刚记账后重选即得下一可用候选（状态未变，与循环顶部
                # 重选同一结果）；无可用候选如实标注。
                nxt = self._select_chain_candidate(chain, spec_name, agent_type,
                                                   skip_indexes=tried_indexes)
                next_desc = (
                    f"{chain[nxt][0].get('name')}@{chain[nxt][1]}（chain_index={nxt}）"
                    if nxt >= 0 else "无可用候选（全链冷却）"
                )
                self.logger.info(
                    "agent_runner",
                    f"provider switched（车道候选环）: agent_type={lane_name} "
                    f"spec={spec_name} run={run_id} 前候选="
                    f"{provider_name}@{model_override}（chain_index={idx}，"
                    f"原因={reason}）→ 后候选={next_desc}（attempt {attempt}/{chain_len}）",
                )
                continue
            return (output, turns, session_id, usage_info, stall_latency,
                    provider_name, model_override)

        # 全链冷却 / 耗尽（D6）：廉价失败，不启动新进程。链上确有候选尝试过
        # 时，聚合异常保留最后一次失败的各结构化属性（429 终局重派归因与
        # 判官范式归因桥接依赖）；链尾候选为拒模型时按 dispatch 环同款语义
        # 注入「全链模型不可用」标注（派发读侧据此跳过同因重派）。
        if last_error_text:
            head = (
                f"车道 {lane_name}（spec={spec_name}）链上 {chain_len} 个候选全部"
                f"尝试失败（失败候选: {failed_candidates}）"
            )
            if reject_hits and failed_candidates:
                body = annotate_model_chain_unavailable(
                    last_error_text,
                    failed_candidates[-1]["provider"],
                    failed_candidates[-1]["model"],
                    reject_hits,
                )
            else:
                body = f"{MODEL_CHAIN_UNAVAILABLE_MARKER} {head}：{last_error_text}"
            fail = RuntimeError(body)
            if last_exc is not None:
                for attr in self._FAILOVER_PRESERVED_EXC_ATTRS:
                    val = getattr(last_exc, attr, None)
                    if val is not None:
                        setattr(fail, attr, val)
            # 车道归因取数（429 终局重派按链解析，D5/R6）：最后尝试候选与
            # 链信息挂异常对象——run_code_review 据此更新 provider_name 与
            # 重派意图的 chain_len / 失败候选列表。
            if failed_candidates:
                fail.provider_name = failed_candidates[-1].get("provider")
                fail.model_override = failed_candidates[-1].get("model")
            fail.chain_len = chain_len
            fail.failed_candidates = list(failed_candidates)
            raise fail
        raise RuntimeError(
            f"{MODEL_CHAIN_UNAVAILABLE_MARKER} 车道 {lane_name}（spec={spec_name}）"
            f"链上全部 {chain_len} 个候选处于冷却/不可用（未启动进程）"
        )

    def _worktree_path_valid(self, wt_path: Path) -> bool:
        """worktree 路径存在性快检（fix-resume-stale-worktree 3a）。

        目录存在且仍是可解析的 git 工作树；任何异常（权限/超时）按失效处置，
        由调用方走各自回退路径（新建/显式失败）。
        """
        try:
            if not wt_path.is_dir():
                return False
            proc = subprocess.run(
                ["git", "-C", str(wt_path), "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, timeout=10,
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _is_main_worktree(self, wt_path: Path) -> bool:
        """判断 wt_path 是否为主工作树（而非 git 链接 worktree）。

        两重判据，任一命中即主树：
        - 解析后等于 project_root（dispute-judge / spec-review / 维护型等
          无 worktree 车道直接以主树为 cwd）；
        - ``git rev-parse --git-common-dir`` 与 ``--git-dir`` 指向同一路径
          （链接 worktree 的 git-dir 是 ``<common>/worktrees/<name>`` 子目录，
          仅主工作树二者同源）。
        任何异常（权限/超时）按"非主树"处置——返回 False 交由既有失效/
        降级路径兜底，不改变调用方行为。
        """
        try:
            if wt_path.resolve() == self.project_root.resolve():
                return True
            proc = subprocess.run(
                ["git", "-C", str(wt_path),
                 "rev-parse", "--git-common-dir", "--git-dir"],
                capture_output=True, text=True, timeout=10,
            )
            if proc.returncode != 0:
                return False
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            return len(lines) == 2 and lines[0] == lines[1]
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _check_terminal_no_commit_gate(self, spec_name: str, agent_type: str,
                                       branch, wt_dirty: list,
                                       sub_run_id: str) -> None:
        """终态零提交门判定（add-impl-terminal-nocommit-gate D2）。

        仅 implementer 车道生效：分支相对解析基线零新提交（基线经共享解析器
        ``resolve_base_branch`` 取——origin/HEAD → 本地 main → master → 回退
        "main"，evo-fix-resume-base-branch-portability 4.1；``git rev-list
        --count <基线>..branch`` == 0）且 worktree dirty 取证非空时，抛携带
        `[terminal-no-commit]` 前缀与机械归因文案的 `AgentArtifactGateError`，
        进入既有原地退避重试通道（锚点 B WIP 提交 + 退避 + resume 续做）。

        放行（不拦）情形：分支有新提交、零提交且 worktree 干净（真空转归既有
        零变更哨管辖）、fast-track/repair/verifier 车道、rev-list 失败
        （fail-open——门自身故障绝不打断正常收口）。
        """
        if agent_type != "implementer" or not wt_dirty:
            return
        if not branch:
            return
        try:
            base = resolve_base_branch(self.project_root)
            rc = subprocess.run(
                ["git", "-C", str(self.project_root), "rev-list",
                 "--count", f"{base}..{branch}"],
                capture_output=True, text=True, timeout=15,
            )
            zero_commit = (
                rc.returncode == 0 and int(rc.stdout.strip() or "0") == 0)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            zero_commit = False  # fail-open：不因门故障误拦
        if not zero_commit:
            return
        attribution = self._classify_terminal_no_commit(sub_run_id)
        raise AgentArtifactGateError(
            f"[terminal-no-commit] 归因:{attribution} — "
            f"implementer 正常终态但分支零提交且 worktree 有 "
            f"{len(wt_dirty)} 个未提交产物；进入退避通道：WIP "
            f"提交保全 + 原地退避 + 同 worktree resume 续做"
        )

    # ── 终态零提交门机械归因（add-impl-terminal-nocommit-gate D3）──────────
    # 归因为纯文本机械匹配、零 LLM：读 run 转录最后一条含 text 块的 assistant
    # 消息，看其是否含「假工具调用」特征——模型把工具调用写成了正文（XML
    # `<function_calls>` 形态或 markdown fenced code 形态），SDK 不从 text 解析
    # 工具 → `end_turn`「自然完成」→ 成功判定但零提交（2026-09-10 双事故根因）。
    # 归因仅用于 audit 与日志语义区分，不改变处置路径（resume 对两种原因均正确）。
    _TERMINAL_NO_COMMIT_TOOL_PATTERN = (
        r"(?:<function_calls>"
        r"|```\s*(?:(?:Edit|Write|Bash|NotebookEdit)\b|<invoke))"
    )

    def _classify_terminal_no_commit(self, sub_run_id: str) -> str:
        """机械归因：run 转录末轮 assistant text 的假工具调用特征判定。

        - text 含 ``<function_calls>``（XML 内嵌工具调用）→ 「格式回退截断」
        - text 含 markdown fenced code 紧随工具名（Edit/Write/Bash/NotebookEdit）
          或 ``<invoke`` → 「格式回退截断」
        - 无上述特征 → 「未提交即收工」
        - 转录缺失/损坏 → 降级「未提交即收工」（fail-open）

        基准为持续更新扫描中最后一条 assistant text 块（stream-json 逐行追加，
        末轮即最后读到的一个 text 块）；找不到任何 assistant text 时同样降级为
        「未提交即收工」。
        """
        last_text: str = ""
        run_file = self.project_root / ".fenix" / "runs" / f"{sub_run_id}.jsonl"
        # code-review item f162ad769793：与 _ratelimit_terminal_hit /
        # _turn_traffic_active / _run_was_interrupted / _extract_session_id
        # 同口径（item 088031da0670）改尾部 64KiB 窗口 +
        # decode('utf-8','replace') 读取——末轮 assistant text 恒在文件尾部
        # 附近，长 run 转录（数十 MB）全量逐行 JSON 解析属无谓的内存/IO
        # 尖峰。窗口起点截断的首行 json.loads 失败按既有损坏行口径跳过；
        # 归因仅作 audit/日志语义区分，极端巨块 text 被窗口截断时降级
        # 「未提交即收工」，不改变处置路径（fail-open 不变）。
        try:
            size = run_file.stat().st_size
            with run_file.open("rb") as f:
                if size > 65536:
                    f.seek(size - 65536)
                raw = f.read().decode("utf-8", "replace")
        except OSError:
            return "未提交即收工"
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            if d.get("type") != "assistant":
                continue
            # message 为非 dict 载荷（JSON 字符串/数字/列表等）时不调
            # .get，防 AttributeError 逸出「转录损坏不抛异常」的防御
            # 口径；对齐 result_gate.salvage_result_from_transcript
            # （code-review item 9d6b7e60f36a）。
            msg = d.get("message")
            content = (msg.get("content")
                       if isinstance(msg, dict) else None)
            for c in content or []:
                if isinstance(c, dict) and c.get("type") == "text":
                    last_text = c.get("text") or ""
        if re.search(
                self._TERMINAL_NO_COMMIT_TOOL_PATTERN,
                last_text, re.IGNORECASE):
            return "格式回退截断"
        return "未提交即收工"

    # ── spec-review 结果捞回（2026-09-15 事故修复）──────────────────────
    # 评审 run 正常收工但从未调用 Write，把结果 JSON 当正文 fenced 代码块吐出
    # （与 _classify_terminal_no_commit 同族的「假工具调用」死法）。框架代写：
    # 从转录末轮 assistant text 抽最后一个 fenced JSON，status 在白名单内即落盘
    # ——把「整轮白烧重试」降为「零成本回收」。抽不出/status 非法/文件已存在
    # 一律不动，交由硬门与读侧按既有语义处理。
    #
    # fix-impl-resultfile-contract-gap D4：实现泛化为车道无关
    # （salvage_result_from_transcript，落 result_gate.py），本方法保留为薄
    # 包装——spec-review 路径与白名单行为逐字不变（core/pm_engine/spec_review.py
    # :191/220 反射调用点与 tests/test_review_circuit_breaker.py 打桩对象继续
    # 可用）。成功日志由泛化实现内部写出（含 spec/run_id/status，不静默）。

    def _salvage_spec_review_result(self, spec_name: str,
                                    run_id: str | None) -> bool:
        """尝试从评审 run 转录捞回结果并落盘（薄包装，委派泛化实现）。

        Returns: True 表示已代写落盘；False 表示无可用 JSON / status 非法 /
            文件已存在（不覆盖既有产物）。
        """
        return salvage_result_from_transcript(
            self.project_root, spec_name, run_id, "spec-review",
            statuses=SPEC_REVIEW_RESULT_STATUS_WHITELIST)

    def _salvage_impl_result(self, spec_name: str, run_id: str | None,
                             wt_path: Path | None, agent_type: str) -> bool:
        """实现者车道（implementer / fast-track）结果文件捞回薄包装。

        fix-impl-resultfile-contract-gap 3.4：run 自然收工但从未写结果文件时，
        从转录末轮 fenced JSON 代写落盘到 ``<wt_path>/.fenix-run-result.json``
        （`_IMPL_RESULT_STATUSES` 是类属性，白名单经 ``statuses`` 参数传入，
        不得导出为模块常量）。``wt_path`` 为 None（测试/异常场景）MUST no-op
        返回 False，MUST NOT 抛错。
        """
        if wt_path is None:
            return False
        return salvage_result_from_transcript(
            self.project_root, spec_name, run_id, agent_type,
            wt_path=wt_path, statuses=self._IMPL_RESULT_STATUSES)

    # ── 公开契约别名（code-review item 9e1197a61f51）────────────────────
    # SpecReviewManager 等跨对象消费者不再直取下划线私有成员（私有名原为
    # 事实契约：runner 侧重构签名/语义时调用方静态检查不可见，失败形态是
    # 运行期 AttributeError）。别名经 ``self.<私有名>`` 委派——实例/子类
    # 打桩（测试替身挂私有名）继续生效，行为与直取私有名逐字等价。

    def check_result_artifact(
        self, spec_name: str, agent_type: str,
        run_started_at: float | None = None,
        wt_path: Path | None = None,
        is_resumed_worktree: bool = False,
    ) -> str | None:
        """产物硬门公开契约（``_check_agent_result_artifact`` 别名）。"""
        return self._check_agent_result_artifact(
            spec_name, agent_type, run_started_at=run_started_at,
            wt_path=wt_path, is_resumed_worktree=is_resumed_worktree,
        )

    def salvage_spec_review_result(self, spec_name: str,
                                   run_id: str | None) -> bool:
        """评审结果捞回公开契约（``_salvage_spec_review_result`` 别名）。"""
        return self._salvage_spec_review_result(spec_name, run_id)

    def _wip_checkpoint_commit_safe(self, spec_name: str, wt_path, anchor: str,
                                    exclude_main_tree: bool = False) -> None:
        """WIP 保全内核（code-review item b812e741e04b：三锚点助手单点化）。

        统一「None 跳过 → _worktree_path_valid 校验 →（可选主树排除）→
        commit_wip_checkpoint → 失败 WARNING 兜底」调用序列；日志文案以
        anchor 插值（三个锚点常量值即各自原前缀文案），收敛前后可观测输出
        逐字等价。失败仅 WARNING 降级，绝不阻断调用方的收口/退避/轮询流程。
        """
        if wt_path is None:
            return
        if not self._worktree_path_valid(wt_path):
            self.logger.debug(
                "agent_runner",
                f"WIP checkpoint ({anchor}) skip: worktree "
                f"{wt_path} not a valid git worktree for '{spec_name}'",
            )
            return
        if exclude_main_tree and self._is_main_worktree(wt_path):
            self.logger.debug(
                "agent_runner",
                f"WIP checkpoint ({anchor}) skip: {wt_path} is the main "
                f"worktree (no dedicated worktree lane) for '{spec_name}'",
            )
            return
        try:
            commit_wip_checkpoint(
                wt_path, spec_name, anchor, self.logger)
        except Exception as e:
            # 兜底：commit_wip_checkpoint 理论上不抛，防御性捕获保证调用方
            # 流程不被阻断
            self.logger.warning(
                "agent_runner",
                f"WIP checkpoint ({anchor}) failed for '{spec_name}': "
                f"{e} — non-blocking",
            )

    def _wip_checkpoint_before_backoff(self, spec_name: str, wt_path) -> None:
        """锚点 B（add-impl-wip-checkpoint D3）：transient 原地退避前的 WIP 提交。

        attempt 循环判定瞬断、写入 ``transient_retry`` 记录后、进入
        ``time.sleep(backoff)`` 前调用——此刻子进程已退出、worktree 静默可
        证明。对当前 attempt 使用的 worktree 执行 ``fenix(wip): checkpoint
        transient-backoff <spec>`` 提交：即便 daemon 在退避窗口内死亡重启，
        该分支上已有可恢复提交，recovery 走保留续做而非降级重建。

        无 worktree 载体（pre_wt_path 为 None 且本 attempt 未建且不等于复用
        路径）或路径已失效时跳过——现行行为逐字节不变。失败由 helper 内部
        WARNING 降级，不阻断退避循环。
        """
        # 收敛单点（code-review item b812e741e04b）：调用序列与日志文案见内核
        self._wip_checkpoint_commit_safe(spec_name, wt_path,
                                         ANCHOR_TRANSIENT_BACKOFF)

    def _wip_checkpoint_on_forced_kill(self, spec_name: str, wt_path,
                                       anchor: str = ANCHOR_TURN_LIMIT) -> None:
        """锚点 C（add-turn-limit-anchor-c D1）：强杀收口前的 WIP 提交。

        turn-limit / timeout / stall-budget 三强杀路径共用（stall-budget 为
        code-review item c162e63ba9b2 从 kill 前挪入本时序并引入独立锚点
        ANCHOR_STALL_BUDGET）：轮询环已 kill 子进程、读线程
        已 join（finally 语义保证 worktree 静默）后、``append_run_error``
        之前调用——此刻 agent 已可证明不再写盘（事故取证：第 12 提交与
        SIGKILL 同秒落盘，kill 前提交可能纳入半写文件）。对当前 attempt
        使用的 worktree 执行 ``fenix(wip): checkpoint <anchor> <spec>``
        提交，零提交型 run 的现场（builtin a1 84min 未提交产物）得以保全，
        后续 attempt resume 或降级重建均可从该提交恢复。

        第三种调用形态（add-freeze-stop-inflight-agents D1，锚点
        freeze-hold）：frozen 终止——SIGTERM→grace→SIGKILL 收口序列完成之后
        调用（code-review item e4c14616187f 对齐 item c162e63ba9b2 时序约定；
        旧实现放在 ``proc.terminate()`` 之前、子进程仍存活时提交——冻结即停、
        无下一 attempt 退避窗口补交，kill 前提交一旦撞在飞 agent 的
        index.lock 便静默丢失保全，或纳入半写文件污染后续 resume/salvage
        现场）。冻结即停、不再有下一 attempt 的退避窗口保全机会，故冻结
        命中即在本时序提交未落盘现场；失败仅 WARNING，不阻断冻结终止。

        无 worktree 载体或路径失效时跳过（与锚点 A/B 同语义，幂等）。
        主工作树同样跳过（fix-main-tree-wip-checkpoint）：dispute-judge /
        spec-review / 维护型等无 worktree 车道的 cwd 就是 project_root，
        而 _worktree_path_valid 对主树恒 True——对主树 WIP 提交会把无关
        脏状态卷进主分支历史，故 WIP 保全只对拥有专属 worktree 的车道执行。
        失败由 helper 内部 WARNING 降级（git 超时/失败不阻断收口流程）。
        """
        # 收敛单点（code-review item b812e741e04b）：强杀路径额外排除主树车道
        self._wip_checkpoint_commit_safe(
            spec_name, wt_path, anchor, exclude_main_tree=True)

    def _wip_checkpoint_on_extension_tail(self, spec_name: str, wt_path) -> None:
        """extension 末位窗口保全（add-fast-track-scale-precheck D3）。

        fast-track run 剩余时间进入末位窗口（remaining <
        ``EXTENSION_TAIL_WINDOW_SECONDS``）时调用：先 commit_wip_checkpoint
        （消息契约 ``fenix(wip): checkpoint extension-tail <spec>``）保全已
        完成轮次工作，run 继续轮询；超时到点后走既有收口，已完成工作不随
        超时无保全作废。

        无 worktree 载体或路径失效时跳过（与锚点 A/B/C 同语义，幂等）。
        失败由 helper 内部 WARNING 降级（git 超时/失败不阻断轮询与收口，
        任务 3.2：保全失败仅 WARNING，既有超时收口照常执行）。
        """
        # 收敛单点（code-review item b812e741e04b）：调用序列与日志文案见内核
        self._wip_checkpoint_commit_safe(spec_name, wt_path,
                                         ANCHOR_EXTENSION_TAIL)

    def _turn_branch_state_forget(self, run_id: str) -> None:
        """run 收尾摘除该 run 的轮次分支基线（code-review item b9f426346304）。

        ``_turn_branch_state`` 按 run_id（每次 run 唯一）记忆分支提交基线，
        仅 ``_turn_limit_action`` 在 run 存续期消费；run 终态后不摘除会在
        长跑 daemon 内随 run 数无界累积（实例级泄漏）。

        code-review item 9dc9195cbd73：摘除由 ``_execute_agent`` 的终态
        finally 统一调用（任意终态路径都经此外口，替代原先仅 success /
        exhausted 两收口的遗漏）；且 ``_turn_limit_action`` 经 ``_run_agent``
        以 attempt/sub-run 派生 id（``<run_id>-a<n>[-r<m>]``）记键，摘除须
        连带本 run 派生的全部子键。摘除失败不阻断收口。
        """
        state = getattr(self, "_turn_branch_state", None)
        if state:
            try:
                # 持 _turn_branch_state_lock：与 _turn_limit_action 建态侧的
                # 24h 清理迭代互斥（code-review item 339b589c0bee，对齐
                # _stall_budget_forget 摘除持锁惯例），防摘除撞迭代。
                with self._turn_branch_state_lock:
                    prefix = f"{run_id}-"
                    for key in [k for k in state
                                if k == run_id or k.startswith(prefix)]:
                        state.pop(key, None)
            except Exception:  # noqa: BLE001 — 清理失败绝不影响 run 收尾
                pass

    def _turn_limit_action(self, run_file: Path, spec_name: str | None,
                           run_id: str, turn_extensions_used: int,
                           wt_path, agent_type: str | None = None,
                           *, max_turns: int | None = None,
                           bookkeeping_share: float | None = None,
                           task_progress_snapshot: dict | None = None) -> dict:
        """轮次上限到期后的监督决策（add-turn-limit-anchor-c design D2）：续期 or 终止。

        封闭矩阵（先封顶后活性，与超时路径 ``_supervision_deadline_action``
        （improve-run-lifecycle-governance D3）同构但计数独立）：
          1. 已用满 ``TURN_EXTENSION_MAX`` → 无条件 kill（封顶语义）；
          2. 分支活性：工作树分支相对 run 起点（主树 HEAD）有提交，且较上次
             判定有增量 → extend；
          3. 流量活性：run 文件尾部 ``TURN_EXTENSION_WINDOW_SECONDS`` 窗口内
             有新 ``tool_result`` 事件（按 ``_entry_is_tool_result`` 统一识别——
             真实转录 ``user`` 包裹 ``tool_result`` block，兼容顶层
             ``tool_result`` 事件，复用 ``_parse_event_timestamp`` 口径）
             → extend；
          4. 双无活性 → kill。

        任一活性证据命中即续期（design D2「任一命中即 extend」）；rev-list
        失败 fail-open（分支状态不可知不判死，视为有活性——封顶次数兜住最坏
        情况）。判定只在命中轮次上限的轮询轮执行（rev-list 不在常规 1s 轮询
        路径上，无周期拖慢）。

        Returns: {"action": "extend"|"kill", "extension_index",
                  "turn_step", "evidence", "new_turn_cap", "remaining_tasks"}
        """
        # 生产路径 __init__ 已建态；此处原子惰性回退仅供测试以 ``__new__`` 绕过
        # __init__ 的实例——dict.setdefault 单键原子（GIL），并发首次进入共享
        # 同一 dict，不再出现后写者空 dict 覆盖前者丢分支活性证据的竞态
        #（code-review item 26852ea34c26）。
        self.__dict__.setdefault("_turn_branch_state", {})
        turn_step = int((max_turns or 0) * TURN_EXTENSION_STEP_FRACTION)
        base = {
            "extension_index": turn_extensions_used,
            "turn_step": turn_step,
        }

        # ── 剩余工作量观测（evo-add-impl-run-budget-sizing 2.1）──────────
        # 判定前读剩余未勾选任务数（main 树 parse_tasks_md 单点正则口径，
        # design D4——与 result_gate 硬门、_task_completion_blocker 同源）。
        # 缺失/异常记 None 并在 evidence 注明 unavailable，不抛出——观测面
        # 故障不改变既有活性矩阵判定；该字段只增观测面，不参与判定语义
        # （tasks.md 缺失 → parse_tasks_md 返回空 → unavailable）。
        remaining_tasks: int | None = None
        current_checked: frozenset = frozenset()
        if spec_name:
            try:
                from core.run_task_track import parse_tasks_md
                _all_ids, _checked_ids = parse_tasks_md(self.project_root, spec_name)
                if _all_ids:
                    current_checked = frozenset(_checked_ids)
                    remaining_tasks = len(_all_ids) - len(_checked_ids)
            except Exception:
                remaining_tasks = None

        # ── 簿记占比观测（2.2，design D5：只观测不改判）──────────────────
        # 占比由调用点从 _run_agent 已维护的 tool_metrics 直方图派生传入
        # （整 run 累计口径——直方图无尾窗粒度，与 proposal 实证一致；方法内
        # 不重扫转录）。≥ 阈值时在轮次上限判定点写 WARNING（本判定只在命中
        # 轮次上限的轮询轮执行，同点评估一次，不在常规轮询路径周期性发出）
        # 并在 evidence 注记。占比高是低效/打转信号但非失败证据（大 spec 首轮
        # 建任务簿记天然高），MUST NOT 因此单独改变 extend/kill 结论。观测面
        # 不受 turn_budget_sizing.enabled 门控（spec 明示恒开）。
        bookkeeping_note = ""
        if bookkeeping_share is not None:
            from core.fast_track_result import get_turn_budget_sizing_config
            _share_threshold = get_turn_budget_sizing_config(
                self.config)["bookkeeping_share_threshold"]
            if bookkeeping_share >= _share_threshold:
                self.logger.warning(
                    "agent_runner",
                    f"Turn limit decision for '{spec_name}' ({run_id}): "
                    f"bookkeeping share {bookkeeping_share:.2f} >= threshold "
                    f"{_share_threshold:.2f}（TaskCreate+TaskUpdate 占全部工具"
                    f"调用，整 run 累计口径）——低效/打转信号，仅注记不改判定",
                    {"run_id": run_id, "spec": spec_name,
                     "bookkeeping_share": bookkeeping_share,
                     "threshold": _share_threshold},
                )
                bookkeeping_note = (
                    f"bookkeeping_share={bookkeeping_share:.2f}"
                    f">={_share_threshold:.2f}")

        def _annotated(evidence: str) -> str:
            """evidence 统一注记（2.1/2.2）：簿记占比告警注记 + remaining_tasks。"""
            parts = [evidence]
            if bookkeeping_note:
                parts.append(bookkeeping_note)
            parts.append(
                "remaining_tasks="
                + ("unavailable" if remaining_tasks is None
                   else str(remaining_tasks)))
            return " | ".join(parts)

        if turn_extensions_used >= TURN_EXTENSION_MAX:
            # ── 一次性收尾宽限（evo-add-admin-run-wrapup-contract 1.1）──
            # 轮数末次扩容点：非实现车道且 run 内自建任务全部 completed 的
            # run，先于既有击杀发一次性收尾宽限（默认 20 轮，可配）——处置/
            # 评审车道在收尾写作阶段的最后一刻被击杀会丢整段处置结论，宽限
            # 窗口专门留给「写完收尾产物」。判据与防重复都在
            # _wrapup_grace_grant 单点；发放标记与墙钟侧共用同一状态槽。
            # 发放失败/条件不满足 → 走既有击杀路径（evidence 逐字保留，
            # budget._is_exemptable_reason 按 reason/evidence 子串匹配豁免
            # 口径，宽限观测只经 _annotated 进 evidence 不改既有子串）。
            _grant = self._wrapup_grace_grant(
                agent_type, run_id, run_file, spec_name)
            if _grant is not None:
                _grace_turns = int(_grant["turns"])
                return {
                    **base,
                    "action": "extend",
                    "extension_index": turn_extensions_used,
                    "evidence": _annotated(
                        f"wrapup_grace granted: lane '{agent_type}' "
                        f"run-created tasks all completed "
                        f"({_grant['created']}/{_grant['created']}) — "
                        f"one-time wrapup window +{_grace_turns} turns"),
                    "new_turn_cap": (max_turns or 0)
                    + turn_extensions_used * turn_step + _grace_turns,
                    "remaining_tasks": remaining_tasks,
                }
            return {
                **base,
                "action": "kill",
                "evidence": _annotated(
                    f"turn extension budget exhausted "
                    f"({turn_extensions_used}/{TURN_EXTENSION_MAX})"),
                "new_turn_cap": (max_turns or 0)
                + turn_extensions_used * turn_step,
                "remaining_tasks": remaining_tasks,
            }

        # ── 末位扩容拆停守卫（3.1，design D6：缺省关闭、条件多重与）──────
        # 命中时提前走既有 turn-limit kill 收口（含 WIP 保全锚点，零新增收口
        # 实现）；判定先于活性矩阵——末次扩容点续期不济即收口，不再消耗一次
        # 「有活性但干不成事」的续期配额。enabled 为 false（含缺省）时
        # _turn_kill_early_evidence 恒空串，对其余输入的 extend/kill 结论与
        # 引入前逐位一致。
        early_kill_evidence = self._turn_kill_early_evidence(
            agent_type, turn_extensions_used, remaining_tasks, current_checked,
            task_progress_snapshot)
        if early_kill_evidence:
            return {
                **base,
                "action": "kill",
                "evidence": _annotated(early_kill_evidence),
                "new_turn_cap": (max_turns or 0)
                + turn_extensions_used * turn_step,
                "remaining_tasks": remaining_tasks,
            }

        # ── 活性证据 a：分支提交增量（主树 HEAD 在首次判定时快照进状态槽
        #    作 run 起点基线，code-review item 10f8a23b5d67——基线不随主树
        #    前移漂移，防主树合回本分支提交时 rev-list 计数骤减误判无增量）──
        # 主树排除（code-review item 06555d95b123）：dispute-judge /
        # spec-review / administrator 等无 worktree 车道经 _run_agent 直传
        # cwd=project_root 触达轮次上限，base_head 与 branch_tip 同取主树
        # HEAD——run 存续期内主树上任何外部提交（他 run merge-back、定时
        # evolution/knowledge 等）都会被 rev-list 计数误判为本 run 的提交
        # 活性、给停滞 run 发虚假续期证据。与 _wip_checkpoint_on_forced_kill
        # 的 exclude_main_tree 同口径：主树不是这些车道的工作区，跳过分支
        # 提交证据（branch_alive 保持 False），仅依赖证据 b 的 tool_result
        # 流量活性判定。
        branch_alive = False
        branch_evidence = ""
        if (wt_path is not None and self._worktree_path_valid(wt_path)
                and not self._is_main_worktree(wt_path)):
            try:
                # code-review item 339b589c0bee：查-建-清理迭代持
                # _turn_branch_state_lock——键缺失时顺带淘汰 created_ts 超
                # 24h 的陈旧条目，兜底 dispute-judge / spec-review / 维护型
                # 等直调 _run_agent 车道（不经 _execute_agent 终态外口
                # forget）触达轮次上限后的条目泄漏（对齐 _stall_budget_state_for
                # 同款过期淘汰；无锁清理迭代撞并发建键/摘除会抛 RuntimeError
                # 误判 run crashed）。临界区内仅纯内存 dict 操作，无阻塞调用
                #（两段临界区之间只夹 git 子进程调用，不嵌套持锁）。
                with self._turn_branch_state_lock:
                    states = self._turn_branch_state
                    state = states.get(run_id)
                    if state is None:
                        _now = time.time()
                        # 活跃豁免（code-review item 03a5aa8024e2，对齐
                        # _cancel_flags_gc 先例）：键仍被在飞 run 消费（同
                        # ``-`` 边界匹配 attempt 派生键）时跳过摘除——超长
                        # run 的轮次基线不被他线程清理迭代整键摘走（防下次
                        # 判定以彼时主树 HEAD 重照 base_head 漂移）。
                        _inflight = list((getattr(self, "_running_agents",
                                                  None) or {}).keys())
                        for k in [k for k, v in states.items()
                                  if _now - float(v.get("created_ts") or _now)
                                  > 86400.0
                                  and not any(aid == k or aid.startswith(k + "-")
                                              for aid in _inflight)]:
                            states.pop(k, None)
                        state = states.setdefault(run_id, {})
                        state.setdefault("created_ts", _now)
                    base_sha = state.get("base_head")
                if base_sha is None:
                    # 首次判定：现取主树 HEAD 快照进状态槽，后续 rev-list 恒
                    # 以该快照为基线——run 起点基线不随判定时点主树前移漂移
                    base_head = subprocess.run(
                        ["git", "-C", str(self.project_root), "rev-parse", "HEAD"],
                        capture_output=True, text=True, timeout=15,
                    )
                    if base_head.returncode != 0 or not base_head.stdout.strip():
                        raise subprocess.SubprocessError(
                            f"rev-parse failed: base={base_head.returncode}")
                    base_sha = base_head.stdout.strip()
                    # code-review item 32f432da25a5：快照取得即固化进状态槽
                    # （独立小临界区，先于 branch_tip/rev-list 两步）——首次
                    # 判定若后续 git 步骤瞬时失败走 fail-open，基线也已落槽，
                    # 下次成功判定不会以彼时主树 HEAD 重照基线（setdefault
                    # 幂等，与下方 else 分支的兜底写语义一致）。
                    with self._turn_branch_state_lock:
                        # 孤儿防护（code-review item 03a5aa8024e2）：第一段
                        # 锁释放到本段之间 state 可已被并发清理摘除——重新
                        # 取键，取不到则放弃本轮回写（下轮判定重建态重照
                        # 基线），消除孤儿 dict 写窗口。
                        state = self._turn_branch_state.get(run_id)
                        if state is not None:
                            state.setdefault("base_head", base_sha)
                branch_tip = subprocess.run(
                    ["git", "-C", str(wt_path), "rev-parse", "HEAD"],
                    capture_output=True, text=True, timeout=15,
                )
                if branch_tip.returncode != 0 or not branch_tip.stdout.strip():
                    raise subprocess.SubprocessError(
                        f"rev-parse failed: tip={branch_tip.returncode}")
                rc = subprocess.run(
                    ["git", "-C", str(wt_path), "rev-list", "--count",
                     f"{base_sha}..{branch_tip.stdout.strip()}"],
                    capture_output=True, text=True, timeout=15,
                )
                if rc.returncode != 0 or not rc.stdout.strip():
                    raise subprocess.SubprocessError(
                        f"rev-list failed: {rc.stderr.strip() or rc.stdout.strip()}")
                count = int(rc.stdout.strip())
            except (subprocess.SubprocessError, OSError,
                    subprocess.TimeoutExpired, ValueError) as e:
                # fail-open：git 不可用/慢/版本异常时不得判死（封顶次数兜底）
                branch_alive = True
                self.logger.debug(
                    "agent_runner",
                    f"turn-limit branch liveness check unavailable for "
                    f"'{spec_name}' ({run_id}): {e} — fail-open as alive",
                )
            else:
                with self._turn_branch_state_lock:
                    # 孤儿防护（code-review item 03a5aa8024e2）：第一段锁与
                    # 本段之间夹两次 git 子进程调用，state 可已被并发清理
                    # 摘成孤儿——重新取键；取不到则放弃本轮回写，按既有
                    # fail-open 惯例视为存活（观察力缺失不构成判死依据，
                    # 防误杀；下轮判定重建态重照基线）。
                    state = self._turn_branch_state.get(run_id)
                    if state is None:
                        branch_alive = True
                        prev = None
                    else:
                        # setdefault 幂等：并发首次判定以先到的快照为准
                        state.setdefault("base_head", base_sha)
                        prev = state.get("commit_count")
                        if prev is None:
                            # 首次判定：以快照的 run 起点基线计分支新提交
                            branch_alive = count > 0
                        else:
                            branch_alive = count > prev  # 较上次判定有增量
                        state["commit_count"] = count
                if branch_alive:
                    branch_evidence = f"branch commits {prev or 0}→{count}"

        # ── 活性证据 b：尾部窗口 tool_result 流量 ──
        traffic_alive = self._turn_traffic_active(run_file)
        evidence_parts = []
        if branch_alive:
            evidence_parts.append(branch_evidence or "branch commits present")
        if traffic_alive:
            evidence_parts.append(
                f"tool_result traffic in last {int(TURN_EXTENSION_WINDOW_SECONDS)}s")

        if branch_alive or traffic_alive:
            new_index = turn_extensions_used + 1
            return {
                **base,
                "action": "extend",
                "extension_index": new_index,
                "evidence": _annotated(
                    " or ".join(evidence_parts) or "liveness evidence"),
                "new_turn_cap": (max_turns or 0) + new_index * turn_step,
                "remaining_tasks": remaining_tasks,
            }
        return {
            **base,
            "action": "kill",
            "evidence": _annotated(
                "no liveness: no branch commits and no tool_result traffic "
                f"within {int(TURN_EXTENSION_WINDOW_SECONDS)}s"),
            "new_turn_cap": (max_turns or 0) + turn_extensions_used * turn_step,
            "remaining_tasks": remaining_tasks,
        }

    def _turn_kill_early_evidence(self, agent_type, turn_extensions_used,
                                  remaining_tasks, current_checked,
                                  task_progress_snapshot) -> str:
        """末位扩容拆停守卫判据（evo-add-impl-run-budget-sizing 3.1，design D6）。

        命中返回 kill evidence 文本（调用方复用既有 turn-limit kill + WIP 保全
        收口），否则返回空串（空串 = 不触发，落入既有活性矩阵）。条件缺一
        不可：

        - ``agents.turn_budget_sizing.kill_early.enabled`` 为 true（缺省关闭，
          沿 run_stall_budget 缺省关闭灰度先例）；
        - 仅实现车道（``IMPL_LANE_AGENT_TYPES``）——dispute-judge / spec-review
          等评审与裁决车道 run 内勾选进度恒零，不限车道则开启项目内必被误杀；
        - 本次判定为最后一次可用扩容（extension_index+1 == TURN_EXTENSION_MAX）；
        - 剩余未勾选任务数 ≥ ``kill_early.remaining_tasks_threshold``；
        - run 期间任务勾选进度占比 ≤ ``kill_early.progress_floor``——进度 =
          run 启动点快照后新勾选 ÷ 启动时未勾选；分母 0 视为进度健康不判；
          无启动快照基线（无数字任务/快照失败）不判——保守不误杀。

        enabled 为 false（含缺省）时恒返回空串——同输入同输出逐位一致。
        """
        from core.fast_track_result import (
            DEFAULT_KILL_EARLY_PROGRESS_FLOOR,
            DEFAULT_KILL_EARLY_REMAINING_TASKS_THRESHOLD,
            get_turn_budget_sizing_config,
        )
        ke = get_turn_budget_sizing_config(self.config).get("kill_early") or {}
        if not ke.get("enabled"):
            return ""
        if agent_type not in IMPL_LANE_AGENT_TYPES:
            return ""
        if turn_extensions_used + 1 != TURN_EXTENSION_MAX:
            return ""
        if remaining_tasks is None:
            return ""
        remaining_threshold = ke.get(
            "remaining_tasks_threshold", DEFAULT_KILL_EARLY_REMAINING_TASKS_THRESHOLD)
        if remaining_tasks < remaining_threshold:
            return ""
        snap = task_progress_snapshot if isinstance(task_progress_snapshot, dict) else {}
        start_checked = snap.get("checked_ids")
        start_unchecked = snap.get("unchecked")
        if not isinstance(start_checked, (set, frozenset)) \
                or not isinstance(start_unchecked, int):
            return ""  # 无启动基线 → 不判不济（保守不误杀）
        if start_unchecked <= 0:
            return ""  # 分母 0：启动时已全勾，进度健康不判（design D6）
        progress_floor = ke.get(
            "progress_floor", DEFAULT_KILL_EARLY_PROGRESS_FLOOR)
        progress = (len(frozenset(current_checked or ()) - start_checked)
                    / start_unchecked)
        if progress > progress_floor:
            return ""
        return (
            f"early-split: last extension ({turn_extensions_used + 1}/"
            f"{TURN_EXTENSION_MAX}) with remaining_tasks={remaining_tasks} "
            f">= {remaining_threshold} and run progress {progress:.2f} <= "
            f"{progress_floor} — renewal unlikely to finish remaining work; "
            f"salvage via WIP checkpoint")

    # ── 一次性收尾宽限（evo-add-admin-run-wrapup-contract 1.1/1.2）────────
    # 轮数侧（_turn_limit_action 扩容封顶分支）与墙钟侧
    #（liveness._supervision_deadline_action 的 max_extensions 用满分支）共用
    # 的发放判定/状态单点：车道 ∈ WRAPUP_GRACE_AGENT_TYPES（非实现车道）且
    # run 内自建任务全部 completed 且该 run 未发放过。判据数据源 =
    # run_task_track.parse_run_task_done（run 产物 TaskCreate/TaskUpdate 解析，
    # D2 单点口径）；**禁用 spec tasks.md 的 remaining_tasks**——那是 impl
    # 车道交付面观测，对 admin/评审 run 的在途收尾工作零对应（design 明示
    # 数据源错位，evo-add-admin-run-wrapup-contract proposal 问题 1）。

    def _wrapup_grace_state_entry(self, run_id: str) -> dict:
        """收尾宽限共享状态槽（``_turn_branch_state[run_id]``，单点）。

        「是否已发放」标记与发放量（wrapup_grace_seconds，墙钟侧 absolute_max
        一次性抬升消费）都落本槽——轮数侧与墙钟侧共用同一状态（design 1.2），
        任意一侧发放后另一侧不再重复发放。槽体复用轮次分支基线 dict（同一
        run_id 键）：run 终态经 _turn_branch_state_forget 摘除、直调车道由既
        有 24h 清理兜底，宽限状态不新增泄漏面。``__new__`` 绕过 ``__init__``
        的测试实例按 _turn_limit_action 同款惰性回退建态；互斥锁由
        _turn_branch_state_lock property 自带惰性建锁供给，不在此显式建锁
        （绕过描述符写实例字典同名键属死存储，code-review item 3190e2d0f3df）。
        """
        self.__dict__.setdefault("_turn_branch_state", {})
        # 互斥锁不在此显式建态：_turn_branch_state_lock 是数据描述符 property
        # （自带惰性建锁），绕过描述符往实例字典写同名键属死存储、永不被读取。
        with self._turn_branch_state_lock:
            entry = self._turn_branch_state.setdefault(run_id, {})
            entry.setdefault("created_ts", time.time())
        return entry

    def _run_created_tasks_all_completed(self, run_file) -> "tuple[bool, int]":
        """run 内自建任务是否全部 completed（收尾宽限判据，1.1）。

        数据源 = ``run_task_track.parse_run_task_done``（run 产物
        TaskCreate/TaskUpdate 解析单点）：判据 = created_count > 0 且全部创建
        下标均已 TaskUpdate completed。清单为空（run 无 TaskCreate 记录）→
        ``(False, 0)``——不触发宽限，维持既有击杀（dispute-judge / spec-review
        等不建任务的车道行为与引入前逐位一致）。解析/读文件异常 → 同样
        ``(False, 0)``（观测面故障不改变既有击杀路径，fail-closed 不误发放）。

        Returns:
            (all_completed, created_count)
        """
        try:
            from core.run_task_track import parse_run_task_done
            done = parse_run_task_done(Path(run_file))
            created = int(done.get("created_count") or 0)
            flat_done = done.get("flat_done") or set()
        except Exception:  # noqa: BLE001 — 观测面故障不改变既有击杀路径
            return False, 0
        if created <= 0:
            return False, created
        return len(flat_done) >= created, created

    def _wrapup_grace_grant(self, agent_type: str | None, run_id: str,
                            run_file, spec_name: str | None,
                            avg_turn_seconds: float | None = None
                            ) -> "dict | None":
        """一次性收尾宽限发放判定（evo-add-admin-run-wrapup-contract 1.1/1.2）。

        条件缺一不发（任一不满足返回 None → 调用方走既有击杀路径）：

        - ``agents.wrapup_grace.enabled``（缺省开启，轮数/墙钟两侧共用同一
          开关键）且 ``turns`` > 0；
        - ``agent_type`` ∈ ``WRAPUP_GRACE_AGENT_TYPES``（非实现车道）；
        - run 内自建任务全部 completed（``_run_created_tasks_all_completed``；
          清单为空不发）；
        - 该 run 未发放过（标记 ``wrapup_grace_granted`` 落
          ``_turn_branch_state[run_id]``，与墙钟侧共用同一状态槽）。

        Args:
            avg_turn_seconds: 该 run 近期平均每轮墙钟（墙钟侧折算口径入参，
              轮数侧不传）。有效时按「宽限轮数 × avg」折算发放秒数并 clamp
              到 ``[WRAPUP_GRACE_MIN_SECONDS, WRAPUP_GRACE_MAX_SECONDS]``，
              随发放标记落 ``wrapup_grace_seconds`` 供墙钟侧 absolute_max
              一次性抬升（发放的宽限窗口必须真实可用）。

        Returns:
            None（不发放）或 ``{"turns": int, "created": int,
            "seconds": float | None}``。
        """
        from core.fast_track_result import get_wrapup_grace_config
        cfg = get_wrapup_grace_config(self.config)
        if not cfg["enabled"] or cfg["turns"] <= 0:
            return None
        if agent_type not in WRAPUP_GRACE_AGENT_TYPES:
            return None
        all_done, created = self._run_created_tasks_all_completed(run_file)
        if not all_done:
            return None
        entry = self._wrapup_grace_state_entry(run_id)
        seconds: float | None = None
        if avg_turn_seconds is not None and avg_turn_seconds > 0:
            seconds = float(cfg["turns"]) * float(avg_turn_seconds)
            seconds = min(max(seconds, WRAPUP_GRACE_MIN_SECONDS),
                          WRAPUP_GRACE_MAX_SECONDS)
        elif avg_turn_seconds is not None:
            # 墙钟侧入参无效（≤0）→ 宽限秒数无法折算（code-review item
            # 96b3bbd7b7d8）：不置一次性发放标记即返回。「已发放过」与「尝试
            # 过但无可折算数据」必须区分——此形态下 run 实际未获得任何宽限
            # （两侧消费方均按未发放处理），置位会永久拦下后续发放机会；不
            # 标记则后续监督判定拿到有效均值时可重试折算。轮数侧不传 avg
            # （宽限以轮数计，seconds 保持 None），是合法发放形态，不受此限。
            return None
        with self._turn_branch_state_lock:
            if entry.get("wrapup_grace_granted"):
                return None
            entry["wrapup_grace_granted"] = True
            if seconds is not None:
                # 仅真实折算出正宽限秒数时落键（原实现把 None 折叠成伪
                # 0.0，墙钟侧 _wrapup_grace_absolute_max_lift 读 0.0 同样
                # 不抬升，落 None 更诚实）；轮数侧只发轮数，不落秒数键。
                entry["wrapup_grace_seconds"] = float(seconds)
        self.logger.info(
            "agent_runner",
            f"wrapup grace granted for '{spec_name}' ({run_id}): "
            f"lane={agent_type}, run-created tasks all completed "
            f"({created}/{created}), turns=+{cfg['turns']}"
            + (f", seconds={seconds:.0f}" if seconds is not None else ""),
            {"run_id": run_id},
        )
        return {"turns": int(cfg["turns"]), "created": created,
                "seconds": seconds}

    def _turn_traffic_active(self, run_file: Path,
                             window_seconds: float = TURN_EXTENSION_WINDOW_SECONDS
                             ) -> bool:
        """尾部窗口内 run 文件是否有新 tool_result 流量（design D2 活性证据 b）。

        读文件尾部 64KiB（与 SessionTracker._extract_session_id 同窗口径），
        逐行解析：``_entry_is_tool_result``（统一识别——真实转录以 ``user``
        事件包裹 ``tool_result`` content block 承载，兼容顶层 ``tool_result``
        事件）且 timestamp 落在 ``now - window_seconds`` 内 → 有流量活性。
        事件无时间戳时回退文件 mtime 判定（与 liveness._liveness_snapshot
        同口径，纯 stderr 流不失真）。文件缺失/不可读 → False（无流量活性）。
        """
        cutoff = time.time() - max(0.0, window_seconds)
        try:
            size = run_file.stat().st_size
            if size == 0:
                return False
            with run_file.open("rb") as f:
                if size > 65536:
                    f.seek(size - 65536)
                tail = f.read().decode("utf-8", "replace")
        except OSError:
            return False
        mtime_ok = False
        try:
            mtime_ok = run_file.stat().st_mtime >= cutoff
        except OSError:
            pass
        for line in tail.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            if not _entry_is_tool_result(entry):
                continue
            ts = self._parse_event_timestamp(entry)
            if ts is None:
                if mtime_ok:
                    return True  # 无时间戳：文件在窗口内已写入即算流量
                continue
            if ts >= cutoff:
                return True
        return False

    def _execute_agent(self, spec_name: str, agent_type: str, run_id: str,
                       pre_wt_path: Path | None = None,
                       conflict_summary: dict | None = None,
                       detail: dict | None = None) -> AgentRunResult:
        """Core agent execution logic with retry support.

        fix-fenix-token-waste（worktree 保留语义以 fix-provider-transient-
        backoff D3 现行为准，code-review item 97ec6912598e 同步）：
        - 每次 attempt 使用独立 run_id（-a<attempt>），产物文件与尝试一一对应
        - 全部 agent_type 跨 attempt 复用同一 worktree（_finalize_failure_keep
          失败保留 + _prepare_worktree 复用前路径校验，失效改走新建），
          仅 implementer 族额外 `claude --resume` 续跑会话（其余车道复用
          目录但会话全新）；repair 载体失效显式失败交还调度层
        - max_turns 在 _run_agent 内强制

        add-provider-failover（design D1/D2/D3/D4/D5）：
        - 该 agent_type 的 provider 分配为**按序候选链**；每次 attempt 启动前用
          _select_chain_candidate 选首个未冷却候选（链指针为 run 级：仅本次 run
          的 attempt 间记忆切换进度，跨 run 由 _select_chain_candidate 重新选点）。
        - 切换类错误（classify_switch_error）失败 → 该 provider 进入 switch 短冷却，同 run
          后续 attempt 自动前进到下一候选；仅当 provider 未变时才 --resume 原会话
          （fix 跨 provider resume：session 在旧 CLAUDE_CONFIG_DIR，切换后续跑必然
          'No conversation found' 秒挂）；4xx 配额类维持既有熔断不前进。
        - 全链冷却 → 直接失败返回（chain_exhausted，不启动进程、不消耗 spec 重试）。
        - 切换后 CLAUDE_CONFIG_DIR 隔离目录随候选同步切换；run jsonl 写 provider_marker；
          AgentRunResult 带 provider_used/model_used；每 provider 当日计数超阈值告警。

        add-merge-back-repair-lane（D5）：repair run 传入 ``pre_wt_path``
        （调度层解析好的实现分支载体 worktree）与 ``conflict_summary``
        （prompt 注入）。pre_wt_path 非 None 时**不创建新 worktree**，
        直接在该 worktree 内工作——repair 原地修复语义。

        evo-fix-fastlane-items-dispatch 1.1：``detail`` 新参——code-fix 车道
        与 repair 同样透传 prompt 注入 detail（fastlane 派发前把失败场景转单
        的 items 随调用方经此注入，见 fastlane.dispatch_minor_defect_fastlane
        / dispatch_pre_freeze_fastlane）。repair 仍走 ``conflict_summary``
        形参（既有调用面不变）；code-fix 的 ``detail`` 直通
        ``_build_code_fix_prompt`` 的 ``detail``（items 白名单序列化 +
        顶层键失败上下文标记）。其余 agent_type 不消费该参数。

        verify-process-lifecycle（D1/D2 终态收割）：运行作用域维护 used_wts
        （本 run 创建/复用的 wt_path）与 handed_off（deliberate keep 集合——
        fast-track/repair 延迟分支、keep_for_reuse、取消 keep）。任意终态
        （成功/失败/取消/frozen 早退/chain_exhausted/熔断拦截/日限 raise/未预期
        异常）由本方法 finally 对 ``used_wts - handed_off`` 且仍在注册表的条目
        执行收割（_v2_stop_for_worktree + _kill_worktree_strays，幂等，双调无害）。
        """
        used_wts: set = set()
        handed_off: set = set()
        # ── harness 前置健康检查（add-harness-adapter-layer 6.2）─────────
        # dispatch 前解析 agent.harness 并装配进程级当前 adapter：
        # - claude 正常路径把解析结果装配给全进程 spawn 面（run 车道
        #   _run_agent 与五处一次性 spawn 均经 get_current_adapter）；
        # - dsh（add-dsh-adapter-integration 5.1 注册）在此执行 dispatch
        #   前置健康检查（dsh --version 白名单 + Bundle 挂载探测，
        #   duck-typing：adapter 暴露 check_health 即执行），不满足 fail-fast
        #   拒派——不启动进程、不建 worktree、不消耗 spec 重试预算，错误
        #   文案含修复指引；MUST NOT 静默回退 claude 代跑。
        # 每次 dispatch 现读现配即热更新语义：改值对下次 dispatch 生效，
        # 在飞 run 已在 _run_agent 开头捕获旧 adapter 实例，不受影响。
        try:
            _resolved_adapter = resolve_adapter_from_config(self.config)
        except HarnessNotDeployedError as e:
            self.logger.warning(
                "agent_runner", f"harness 前置健康检查拦截 dispatch: {e}")
            return AgentRunResult(
                run_id, spec_name, agent_type, success=False,
                duration_seconds=0.0, error=str(e),
            )
        except Exception as e:
            # code-review item e0715ea72f98：装配意外异常同样收口为结构化拒派
            # ——本段位于 _register_run_harness 与 try/finally 之前（无资源
            # 泄漏），裸冒泡会让调用方拿到原始异常而非 fail-fast 拒派口径的
            # AgentRunResult。
            self.logger.warning(
                "agent_runner", f"harness 前置装配意外失败（fail-fast 拒派）: {e}")
            return AgentRunResult(
                run_id, spec_name, agent_type, success=False,
                duration_seconds=0.0,
                error=f"harness 前置装配意外失败: {e}",
            )
        # ── harness binary 可达性自检（add-dispatch-precheck-true-fallback 2.1）──
        # 按 agent.harness 选型解析可执行名（单源 HARNESS_EXECUTABLE_NAMES），
        # shutil.which 探测；不可达短路该次 dispatch（不建 worktree、不起进程、
        # 不消耗 attempt 预算），错误证据带 [harness-cli-unavailable] 归因标记
        # + 修复指引（可执行名、当前 PATH 摘要、「检查 PATH / systemd
        # EnvironmentFile」）；升级信号豁免面（2.3）按标记豁免。可达时零日志
        # 零噪音放行（which 为微秒级文件系统探测）。探测先于 check_health 的
        # 子进程级健康检查（dsh --version），缺二进制时不再空起一次子进程。
        _harness_exec = HARNESS_EXECUTABLE_NAMES[_resolved_adapter.name]
        _precheck_error = precheck_harness_executable(_harness_exec)
        if _precheck_error:
            self.logger.warning(
                "agent_runner",
                f"harness 前置可达性自检拦截 dispatch: {_precheck_error}")
            return AgentRunResult(
                run_id, spec_name, agent_type, success=False,
                duration_seconds=0.0, error=_precheck_error,
            )
        # code-review item c61316983c04：前置健康检查复用共享闸唯一实现
        # （provider-fallback-dispatch-gate 2.1）——签名预判调用形态 +
        # PROBE_HEALTH_TIMEOUT_S 子进程短超时 + adapter 级 TTL 缓存结论，
        # 不再逐 dispatch 无缓存直调 check_health（dsh 缺省 20s 超时收口为
        # 5s 口径，且结论入共享缓存、同 dispatch 内 _run_agent 闸不二次
        # 起探测子进程）。claude 通道无 check_health 成员零动作放行（闸内
        # duck-typing 同口径）。
        _health_reject = self._shared_adapter_health_gate(_resolved_adapter)
        if _health_reject is not None:
            # 闸已把 HarnessHealthError 与意外异常统一收口为结构化拒派文案
            # （意外异常形态带「harness 健康检查意外失败」前缀，code-review
            # item e0715ea72f98 同口径）——按前缀分列日志保持既有留痕口径。
            if _health_reject.startswith("harness 健康检查意外失败"):
                self.logger.warning(
                    "agent_runner",
                    f"harness 前置健康检查意外失败（fail-fast 拒派）: "
                    f"{_health_reject.partition(': ')[2]}")
            else:
                self.logger.warning(
                    "agent_runner",
                    f"harness 前置健康检查拦截 dispatch: {_health_reject}")
            return AgentRunResult(
                run_id, spec_name, agent_type, success=False,
                duration_seconds=0.0, error=_health_reject,
            )
        set_current_adapter(_resolved_adapter)
        # add-harness-brand-projection 2.1：派发装配时把本 run 的 adapter.name
        # 记入 run 自身上下文（run_metrics 收尾取值真相源）——此刻装配的
        # adapter 即本 run 的实际驱动者，后续所有 attempt 与收尾路径均从
        # 本登记取值，不读进程级全局（防并发 run 收尾串号）。
        self._register_run_harness(run_id, _resolved_adapter)
        # code-review item bb55449a1a7b：本 run 解析的 adapter 实例入 run 级
        # 登记（键同 _run_harness），_run_agent spawn 装配按 run_id 取用——
        # 不经形参透传（_execute_agent_inner/_run_agent 是测试替身替换面，
        # 加参会破既有替身签名），也不读进程级全局。
        # code-review item f38245031515：登记键归一化到基础 run_id——与本文件
        # 同族登记表口径对齐（_register_run_harness 内部单点归一 11455、
        # _run_toolface/_run_provider_source 恒按归一键登记与摘除），_run_agent
        # 7693 取键亦恒经归一；attempt 形态 id 直调本方法时不再登记成孤儿键
        # 而静默回落进程级 get_current_adapter()。归一幂等，base 形态零变化。
        self.__dict__.setdefault("_run_resolved_adapter", {})[
            self._normalize_run_id(run_id)] = _resolved_adapter
        try:
            return self._execute_agent_inner(
                spec_name, agent_type, run_id,
                pre_wt_path=pre_wt_path, conflict_summary=conflict_summary,
                detail=detail,
                used_wts=used_wts, handed_off=handed_off,
            )
        finally:
            # add-harness-brand-projection 2.1：品牌登记随 run 终态外口摘除
            #（覆盖 success/exhausted 两收口之外的全部早退终态 return），防
            # 长驻 daemon 下登记无界增长；惰性回退对齐 _run_harness 声明处。
            # 键归一化（code-review item f7823d22d402，对齐 dispute-judge/
            # spec-review 两处车道 finally 同口径）：登记侧
            # _register_run_harness 按归一化 base 键写入（下方三表 pop 同
            # 口径），pop 键与登记键空间收敛——调用方注入带 -a<n>/-r<n> 后缀
            # id 直调本方法时原样 pop 摘不到（长驻 daemon 下登记无界增长）。
            getattr(self, "_run_harness", {}).pop(
                self._normalize_run_id(run_id), None)
            # adapter 实例登记与品牌登记同生命周期（bb55449a1a7b）；摘除键与
            # 登记键同为归一化 base run_id（code-review item f38245031515）。
            getattr(self, "_run_resolved_adapter", {}).pop(
                self._normalize_run_id(run_id), None)
            # 工具面/回落归因登记兜底补摘（code-review item b1648030cbd6）：
            # 两表消费即摘除的唯一既有入口是 _log_run_metrics，日限 raise
            # 等不经指标收尾的早退路径会漏——本 finally 统一补摘（键 base
            # run_id 经归一；_log_run_metrics 已 pop 的键此处零副作用，
            # 不改变指标行内容）。
            getattr(self, "_run_toolface", {}).pop(
                self._normalize_run_id(run_id), None)
            getattr(self, "_run_provider_source", {}).pop(
                self._normalize_run_id(run_id), None)
            # 轮次分支基线按 run 摘除（code-review item b9f426346304 /
            # 9dc9195cbd73）：统一在 run 终态外口摘除，覆盖 success/exhausted
            # 两收口之外的全部早退终态 return（frozen/取消/熔断/链耗尽/让位）。
            self._turn_branch_state_forget(run_id)
            # evo-add-run-stop-loss 1.1：取消旗标随 run 终态外口幂等清理——
            # 覆盖「not_running 间隙登记后 run 未再复活即自然收尾」的路径
            # （旗标键含 epoch，不清理也不跨 run 误伤，摘除仅为生命周期
            # 卫生）；与 success/exhausted/守卫/轮询环四处既有清理互为幂等。
            self._cancel_clear(run_id)
            # evo-add-run-stop-loss 2.1：判停统计随 run 终态外口摘除（键含
            # epoch 不清理也不跨 run 误伤，摘除仅为生命周期卫生；建态时另有
            # 24h 过期淘汰兜底非派发链路的直调泄漏）。
            self._stall_budget_forget(run_id)
            # per-run 终态回调触发（add-mergeback-wip-active-coordination D2）：
            # 终态收口处（成功/失败/取消/冻结/熔断等任意终态都经本 finally）
            # 消费回调表——持有者 run 收尾即唤醒 defer 批合回事件驱动重试。
            try:
                self._fire_run_terminal_callbacks(run_id)
            except Exception as e:
                self.logger.warning(
                    "agent_runner", f"run 终态回调触发异常（不阻断结果返回）: {e}")
            # dsh 会话归档投递（add-dsh-session-title-archive 3.3）：任意终态
            # 路径都经本外口（成功/失败/取消/冻结/熔断/链耗尽）。方法内部自
            # 包裹 fail-open（异常 WARN 留痕不外冒），登记无键（run 从未
            # spawn）时静默零动作。
            self._dsh_session_tidy_on_terminal(run_id)
            try:
                self._v2_harvest_used_worktrees(used_wts, handed_off)
            except Exception as e:
                self.logger.warning(
                    "agent_runner", f"终态收割异常（不阻断结果返回）: {e}")

    def _execute_agent_inner(self, spec_name: str, agent_type: str, run_id: str,
                             pre_wt_path: Path | None = None,
                             conflict_summary: dict | None = None,
                             detail: dict | None = None,
                             used_wts: set | None = None,
                             handed_off: set | None = None) -> AgentRunResult:
        """派发循环主体（verify-process-lifecycle）：维护收割集合并返回结果。

        收割义务由外层 _execute_agent 的 try/finally 承担；本层仅登记
        used_wts（本 run 创建/复用的 wt_path）与 handed_off（有意交接集合），
        不自行清理——任意终态漏网（异常/早退）都回到外层 finally 收口。

        spawn 装配的 adapter 取值不走本层形参（bb55449a1a7b）：
        _execute_agent_inner/_run_agent 是测试替身替换面，加参会破替身签名；
        _run_agent 按 run_id 查 _execute_agent 预登记的 _run_resolved_adapter。
        """
        if used_wts is None:
            used_wts = set()
        if handed_off is None:
            handed_off = set()
        max_retries = self._get_config("agents.max_retries", 3)
        # 误配置下限钳制：小于 1 的值（0/负数）会使 attempt 循环体不执行，
        # 收口处 _exhausted_result 引用未绑定的 error 抛 UnboundLocalError，
        # 失败形态与真实死因（配置非法）无关，故钳为 1（至少执行一次
        # attempt）；None/非整数值经 except 回落缺省 3。
        try:
            max_retries = max(1, int(max_retries))
        except (TypeError, ValueError):
            max_retries = 3
        start_time = time.time()

        # ── R0: 跨 attempt 共享状态对象（design D3 _AttemptState）─────────
        # 逐字段映射原 14 个局部标量，为后续方法提取提供显式传参载体。
        # 当前阶段（Task 4.1）：创建实例并映射初始值，保留原同名局部变量
        # 作为 st 字段的别名——函数体读写点暂不改为 st.xxx（等价搬移），
        # 后续提取方法时（4.2-4.6）逐块替换读写点为 st.xxx。
        st = _AttemptState(
            wt_path=pre_wt_path,
            provider_name=None,
            model=None,
            chain_cursor=-1,
            last_provider_used=None,
            kept_wt_path=None,
            usage_info=self._extract_usage_info(None),
            turns=0,
            cancelled_flag=False,
            cancel_reason="",
            shutdown_interrupted=False,
            frozen_terminated_flag=False,
            stall_budget_flag=False,
        )
        # 别名：原变量名 → st 字段（保留，函数体暂不改为 st.xxx）
        wt_path = st.wt_path
        # session_id/session_provider 的 st 死字段已删除（code-review item
        # 5bea5c21acee）：建态后无回写点，真实状态只活在同名局部变量（顶部
        # None 起步，由 _run_agent 返回值与续跑提取回填），直接局部初始化。
        session_id = None
        session_provider = None
        # evo-add-verifier-infra-death-triage 1.2：verifier 车道结构化归因
        # 素材（catch-all 从捕获异常对象提取；与上方 error 局部变量同款
        # 「末次失败留痕」跨 attempt 语义——后续 attempt 成功则随成功终态
        # 自然弃用，再败则被新异常覆写）。None 起步：未捕获到即不透传。
        last_stderr_tail = None
        last_exit_code = None
        # A4 确定性 spawn 缺件旗标（fix-spawn-attribution-hardening D2）：
        # catch-all 命中确定性闭集即置位——跳过剩余 attempt 预算直接收口
        # （error 已带 [infra-deterministic] 标记 + 修复指引，dispatch 读侧
        # 按标记持态 + 预算退款）。
        infra_deterministic = False
        # spawn 前置闸拒派旗标（code-review item 64ba6b60705d）：catch-all
        # 命中 [provider-fallback-frozen] / [harness-health-gate] 拒派文案即
        # 置位——进程从未启动的确定性失败，跳过剩余 attempt 预算直接收口
        #（error 原文带闸归因标记，dispatch 读侧按标记持态）。
        dispatch_gate_rejected = False
        # evo-add-api-stall-disposition-closeout 1.2：本 run latency 统计
        # （_run_agent 返回 5 元组第 5 元素，随每次派发覆写；末次 attempt 的
        # stats 即收尾口径）。注意与 turns/usage_info 不同：二者无回写点，
        # 每 attempt 顶部自 st 建态初值重载，实测值不跨 attempt 留存
        # （_AttemptState docstring 已知豁免登记，code-review item
        # 59b80650a12b——原「末次值跨 attempt 留存」表述与实现不符，予以
        # 修正）。None 起步：首个 attempt 派发前早退的终态路径无样本上下文，
        # 经 _metrics_latency 归 None 走 _log_run_metrics 零样本回退。
        run_latency_stats = None
        # chain_cursor 不设本地别名（code-review item 41e028ab3b35）：实际
        # 读写全部经 st.chain_cursor（provider_marker / 链推进 /
        # _resolve_provider_candidate），原别名从未被消费，已删除。
        last_provider_used = st.last_provider_used
        kept_wt_path = st.kept_wt_path
        provider_name = st.provider_name
        model = st.model
        usage_info = st.usage_info
        turns = st.turns
        # model_changed 日志留痕（design D3）改用 run 级 st.last_model_used
        #（字段缺省 None，无需实例属性复位；code-review item 62847f876c87）
        cancelled_flag = st.cancelled_flag
        cancel_reason = st.cancel_reason
        shutdown_interrupted = st.shutdown_interrupted
        frozen_terminated_flag = st.frozen_terminated_flag
        stall_budget_flag = st.stall_budget_flag

        # ── impl run 轮数预算 sizing（evo-add-impl-run-budget-sizing 1.2）──
        # run 启动点一次计算注入（design D1：sizing 落在 runner 启动点而非
        # pm_engine 派发点）；顺带快照任务进度作 kill_early 基线（3.1，同一
        # 读点）。非实现车道返回 (base, None)，行为与引入前一致。
        # code-review item ed91ddc31160：原调用点位于 attempt 循环体内逐
        # attempt 重算——kill_early「run 启动点任务进度快照」基线随 attempt
        # 前移、进度分母只在末次 attempt 窗口内计量，与 _impl_turn_budget /
        # _task_progress_snapshot「只在 run 启动点调用一次」的幂等契约不符，
        # 上移到循环之前（循环内不再重复读取；sizing/STATE 读取与快照均
        # 幂等，仅执行时点前移）。
        effective_turn_cap, _task_progress_snap = self._impl_turn_budget(
            spec_name, agent_type)

        for attempt in range(1, max_retries + 1):
            attempt_run_id = f"{run_id}-a{attempt}"
            # ── attempt 顶守卫（frozen / 取消旗标，见 _attempt_top_guards）──
            _early = self._attempt_top_guards(
                spec_name=spec_name, agent_type=agent_type,
                run_id=run_id, attempt=attempt, max_retries=max_retries,
                start_time=start_time, turns=turns, usage_info=usage_info,
                st=st, handed_off=handed_off,
                latency=run_latency_stats,
            )
            if _early is not None:
                return _early
            cancel_reason = st.cancel_reason
            kept_wt_path = st.kept_wt_path
            wt_path = st.wt_path
            provider_name = st.provider_name
            model = st.model
            usage_info = st.usage_info
            turns = st.turns
            # cli-retry-backoff：秒挂按 attempt 实际存活时长判定（进程时长近似，
            # 包含 worktree 创建到失败，60s 级判定不敏感于准备开销）。
            attempt_started_at = time.time()
            self.logger.info(
                "agent_runner",
                f"Running {agent_type} for '{spec_name}' (attempt {attempt}/{max_retries})",
                {"run_id": attempt_run_id},
            )

            # Check daily run limit
            self._check_daily_limit()

            # ── 候选链解析与选择（add-provider-failover，见 _resolve_provider_candidate）──
            provider, model, chain, _early = self._resolve_provider_candidate(
                spec_name, agent_type, run_id, attempt_run_id, start_time,
                turns, usage_info, st,
                latency=run_latency_stats,
            )
            if _early is not None:
                return _early
            provider_name = st.provider_name

            # ── R3: worktree 复用/新建（等价搬移，D1 R3 表，部分可提取）────────
            # 路径校验 / create 失败重试让位 / used_wts 登记 / dev-server /
            # provider_marker / 路由地图。跨边界 continue（create 失败重试）
            # 与 return（让位/失败）经返回值回传，调用者据以决策。
            wt_path, reuse_worktree, _early, _do_continue = self._prepare_worktree(
                spec_name=spec_name, agent_type=agent_type,
                attempt=attempt, attempt_run_id=attempt_run_id,
                max_retries=max_retries, start_time=start_time,
                turns=turns, usage_info=usage_info,
                provider_name=provider_name, model=model,
                wt_path=wt_path, run_id=run_id,
                st=st, used_wts=used_wts,
                latency=run_latency_stats,
            )
            if _do_continue:
                continue
            if _early is not None:
                return _early
            last_provider_used = st.last_provider_used

            # ── 观测：run jsonl 写 provider_marker（design D5 / spec failover-dispatch） ──
            # attempt 启动时写入，指明所用 provider/model 与链内下标，事后可追溯实际网关。
            if provider_name is not None:
                self._write_provider_marker(
                    attempt_run_id, spec_name, agent_type,
                    provider_name, model, st.chain_cursor, len(chain),
                )

            # ── 路由地图生成（add-planner-efficiency：planner-route-map 1.1） ──
            # planner 阶段以 impl worktree 为源执行项目声明生成器（HEAD 键控复用、
            # fail-open）。在 prompt 组装前调用——地图是 planner 出题时的入口索引，
            # 必须在提示词注入前就绪（design D1 生成点=阶段1 进入处）。生成器缺失/
            # 失败/超时不阻塞派发（planner 回退逐轮 grep 现状）。judge 不生成地图
            # （判定不出题，无需入口索引）。
            if agent_type == "planner-plan" and wt_path is not None:
                try:
                    ensure_route_map(wt_path, self.project_root, self.logger)
                except Exception as e:
                    self.logger.warning(
                        "agent_runner",
                        f"route-map 生成异常（fail-open，不阻断 planner 派发）: {e}",
                    )


            # ── 原地重试子循环（fix-provider-transient-backoff D1） ──
            # 瞬断类失败时同一 attempt 内指数退避重试：provider 不变、不触发 switch
            # 冷却、不推进 chain_cursor、不递增 attempt 计数。run_id 加 r{n} 后缀
            # 产生独立产物文件；session 从上一子产物提取续 --resume。
            transient_retries = 0  # 本 attempt 已原地重试次数（预算 = 退避序列长度）
            transient_budget = self._parse_transient_backoff_schedule(
                self._get_config("agents.transient_backoff_schedule", "30,60,120"))
            resume_failures = 0  # resume 失败计数（首次命中即弃用死 session，见下）
            sub_run_id = attempt_run_id

            while True:
                if transient_retries > 0:
                    # session 续跑（fix-provider-transient-backoff D1 / task 2.2）：
                    # 换新 sub_run_id 前从上一子产物提取 session_id 回填——瞬断
                    # 抛错时 _run_agent 返回值元组不解包、下方成功回填点
                    # （if run_session_id）不执行，而预算耗尽的 break 路径提取
                    # （下方 fix-provider-transient-backoff D2 块）只在 attempt
                    # 层收口，覆盖不到子循环内的 r{n} 重试；不补提取则重试以
                    # 全新 session 重跑、上一子产物轮次进度丢失。repair 照旧
                    # 排除（载体生命周期归调度层，同 break 路径口径）；产物未
                    # 落 session 事件（首拍即死）时提取为 None，本次重试维持
                    # 全新会话，行为不变。
                    if error and agent_type != "repair":
                        _prev_sid = self._extract_session_id(
                            self.project_root / ".fenix" / "runs"
                            / f"{sub_run_id}.jsonl")
                        if _prev_sid:
                            session_id = _prev_sid
                            session_provider = provider_name
                    # 换新 sub_run_id = 弃置旧产物文件（fix-retry-orphan-active-runs
                    # 交叉引用）：两处原地重试通道（provider 瞬断 / artifact-gate）
                    # 在 transient_retry 落盘后均已向旧文件补写 superseded 终态，
                    # 故此处换新不留下无终态尸体；daemon 退避窗口内死亡由
                    # interrupted 补写接续（末行仍终态）。
                    sub_run_id = f"{attempt_run_id}-r{transient_retries}"
                try:
                    if agent_type == "repair":
                        # repair prompt 注入冲突摘要（add-merge-back-repair-lane D5）
                        prompt = self._build_prompt(
                            spec_name, agent_type, detail=conflict_summary or {},
                            wt_path=wt_path,
                        )
                    elif agent_type == "code-fix":
                        # code-fix prompt 注入修复条目 detail（evo-fix-fastlane-
                        # items-dispatch 1.1）：fastlane 派发前把失败场景转单的
                        # items 随本参直通 _build_code_fix_prompt（items 白名单
                        # 序列化 + 顶层键失败上下文标记）。不传（None）时行为与
                        # 引入前一致（空 detail → 空 items 回退）。
                        prompt = self._build_prompt(
                            spec_name, agent_type, detail=detail or {},
                            wt_path=wt_path,
                        )
                    else:
                        prompt = self._build_prompt(
                            spec_name, agent_type, wt_path=wt_path)
                    env_overrides: Dict[str, str] = {}
                    # add-worktree-test-server（D1 注入）：把该 worktree 专属 dev-server 地址
                    # 注入 agent 运行环境，使 Playwright baseURL 指向 worktree 副本而非主 8787。
                    # 未启动 dev-server（端口冲突/启动失败）时不注入，测试回退缺省 8787。
                    env_overrides.update(self._v2_inject_env(wt_path))
                    if provider is not None:
                        model_override = model
                        # 注入口径单源（code-review item a44d8e2a10f4）：与维护车道
                        # 及候选环（_run_agent_with_chain_failover）共用
                        # _apply_provider_env——ANTHROPIC 四件套（BASE_URL/API_KEY/
                        # MODEL/CLAUDE_CONFIG_DIR 隔离目录，add-agent-llm-isolation
                        # D1 / add-provider-failover D4）+ provider.env 合并。注入口径
                        # 变化只改单点；本车道差异项（下方 ocr 注入、无 provider 时的
                        # 默认网关回退）留在调用侧追加。
                        _apply_provider_env(env_overrides, provider, model_override, self)
                        # add-impl-code-review-gate：run 级 ocr provider 注入——
                        # 复用分配给本 run 的 provider（baseurl/apikey/model 与
                        # fenix 记账同源，model 取 model_override 即本分支生效值）；
                        # 开关关闭 / 写入失败时跳过（审查环境缺失不影响实现 run 主体）。
                        from core.config import ConfigLoader as _CLOCR

                        try:
                            if _CLOCR.get_impl_code_review_enabled(self.config):
                                ocr_home = self._write_run_ocr_config(provider, model_override)
                                # code-review item 4be9e75d983a：写入失败时三项
                                # 一并跳过（对齐注释声明的「写入失败时跳过」语义）
                                # ——仍注入 BIN 会让 ocr 车道失去 run 级 provider
                                # 隔离、回落全局/陈旧配置，审查流量打到与本次 run
                                # 记账不同的 provider 致 token 归因失真（留痕见
                                # _write_run_ocr_config 内的 WARNING）。
                                if ocr_home is not None:
                                    env_overrides["FENIX_OCR_HOME"] = str(ocr_home)
                                    env_overrides["FENIX_OCR_BIN"] = DEFAULT_OCR_BIN
                                    # ocr node 启动器的版本检查开关——HOME 重定向到 run 级
                                    # 目录后避免 detached 拉起联网 update.js 的游离请求
                                    env_overrides["OCR_NO_UPDATE"] = "1"
                        except Exception as e:
                            self.logger.warning(
                                "agent_runner",
                                f"[impl-code-review-gate] ocr 配置注入异常，跳过: {e}",
                                {"run_id": attempt_run_id},
                            )
                    else:
                        # 未分配 agent（含 Administrator）走默认网关（cc-switch），--model 用
                        # 官方模型名常量，由 cc-switch 网关自行映射到可用模型。
                        model_override = DEFAULT_GATEWAY_MODEL
                    # evo-api-stall-signal-grading 1.3：第 5 元素承接本 run
                    # latency 统计（run 末延迟摘要同一 stats），随成功调用点
                    # 传 _finalize_success → _log_run_metrics。
                    output, turns, run_session_id, usage_info, run_latency_stats = self._run_agent(
                        prompt, wt_path, sub_run_id, model_override, env_overrides,
                        resume_session_id=self._resumable_session_id(
                            session_id, session_provider, provider_name, reuse_worktree,
                        ),
                        max_turns=effective_turn_cap,
                        spec_name=spec_name,
                        agent_type=agent_type,
                        task_progress_snapshot=_task_progress_snap,
                    )
                    if run_session_id:
                        session_id = run_session_id
                        session_provider = provider_name
                    # fix-impl-resultfile-contract-gap D4：实现者车道 fenced-JSON
                    # 结果捞回——run 自然收工（_run_agent 正常返回）但结果文件
                    # 未落盘时，从转录末轮 fenced JSON 代写落盘。插入点 MUST 在
                    # 拷回块之前：既有拷回块按 agent_type 注入 role/spec 戳并写
                    # 主树副本，捞回若在其后执行，代写文件将不带 role 且主树无
                    # 副本（与「落盘视图同构」要求相悖）。wt_path 不可得时 no-op。
                    if agent_type in ("implementer", "fast-track") and wt_path is not None:
                        self._salvage_impl_result(
                            spec_name, sub_run_id, wt_path, agent_type)
                    # fix-verdict-read-failclosed D1（拷回前置）：_run_agent 返回后、
                    # 产物硬门**之前**立即拷回 worktree 验证产物——门检对象必须是本轮
                    # run 真实写出的结果文件。历史事故（add-verify-contract-autodraft）：
                    # 拷回晚于门检，门验到主树上一轮残留旧合法文件而放行，随后拷回把
                    # 非法 JSON（裸换行）落到主树 → 读侧 fail-open 放行 → auto-push。
                    # 语义：主树缺失或 worktree 版本 mtime 较新才拷贝（mtime 守卫与
                    # 原「成功时拷回」块相同，防止 worktree 复用继承的陈旧产物回灌覆盖
                    # 主树较新的冻结场景集）；目录不存在零动作。拷回幂等、前置无副作用。
                    # evo-verifier-result-single-source R2（写入隔离）：主树共享文件是
                    # 跨 agent 共享单例，拷回时按 agent_type 注入 role 与 spec 戳——
                    # 裁决读侧只认 role=verifier 的共享文件，implementer/planner/judge/
                    # repair 的残留（含旧格式无 role）一律不采信为验证裁决。JSON 无法
                    # 解析时维持原始字节拷回（不注入，避免破坏字节；下游产物硬门会
                    # 拦截非法 JSON，读侧按 parse 归因）。
                    self._copyback_run_result(spec_name, agent_type, wt_path)
                    self._copyback_verify_progress(wt_path, spec_name)
                    # evo-add-host-change-governance 2.1：宿主变更登记拷回留痕
                    # （result-bearing run 落主树 .fenix/host_changes/<spec>.json；
                    # 登记缺失零动作，击杀类终止不经过此处——终态记录点直读 worktree）
                    self._copyback_host_changes(spec_name, wt_path)
                    # add-judge-artifact-gate D1：planner 产物存在性硬门——成功判定
                    # 从「进程 exit 0」升级为「exit 0 且结果文件落盘且可解析」；
                    # 不满足抛 AgentArtifactGateError，落入下方瞬态退避重试通道
                    # （复用 fix-provider-transient-backoff，不消耗 validate_report
                    # 的「裁决重试一次」预算）。
                    gate_err = self._check_agent_result_artifact(
                        spec_name, agent_type, run_started_at=attempt_started_at,
                        wt_path=wt_path, is_resumed_worktree=reuse_worktree)
                    if gate_err:
                        raise AgentArtifactGateError(gate_err)
                    # add-impl-terminal-nocommit-gate（D2）：终态零提交门——
                    # 判定 MUST 落在 while 循环 try 体内（成功 break 之前、
                    # 拷回与产物硬门之后），抛出的 AgentArtifactGateError 才能
                    # 被本层 except AgentArtifactGateError 接住，经
                    # _handle_artifact_gate_retry 的 [terminal-no-commit] 分支
                    # 走锚点 B WIP 提交 + 原地退避 + 同 worktree resume 续做。
                    # 此前判定误置于 _finalize_success（break 之后的 return
                    # 调用、except 作用域之外），异常会裸抛穿调度层、重试通道
                    # 不可达。wt_dirty 取证口径与 _finalize_success 相同
                    # （git status --porcelain，失败按空列表 fail-open）。
                    if agent_type == "implementer":
                        # fix-nocommit-gate-git-forensics-failopen：复用
                        # _git_status_porcelain 取证（OSError/SubprocessError
                        # 按空列表 fail-open），git 超时/缺失不吞已到手的
                        # 成功终态——与本注释上方声明的口径一致。
                        _nc_dirty = self._git_status_porcelain(wt_path)
                        self._check_terminal_no_commit_gate(
                            spec_name=spec_name, agent_type=agent_type,
                            branch=self.worktree_manager.get_branch_name(wt_path),
                            wt_dirty=_nc_dirty, sub_run_id=sub_run_id)
                    success = True
                    error = None
                    break  # 原地重试子循环：成功退出 while
                except RunCancelledError as e:
                    # add-run-cancel D5：RunCancelledError 专用捕获——不重试、不计秒挂、
                    # 不触发 provider 链切换，直接返回 cancelled=True 失败结果。
                    # 取消旗标已在 _run_agent 轮询环内确认并清理 _running_agents，
                    # 此处只负责结果收口。
                    # 兜底保全（add-run-cancel-wip-checkpoint 1.2）：轮询环锚点
                    # cancel 已在 kill 序列后提交过；此处 wt_path 尚在作用域且早于
                    # 循环后任何分型清理，可得则再补一次（空变更自动跳过，幂等；
                    # 助手自带 exclude_main_tree=True，主树车道跳过；失败仅
                    # WARNING 降级、不阻断取消收口）。
                    self._wip_checkpoint_on_forced_kill(
                        spec_name, wt_path, anchor=ANCHOR_CANCEL)
                    output = ""
                    turns = 0
                    success = False
                    cancelled_flag = True
                    cancel_reason = e.reason
                    error = CANCELLED_BY_ADMIN_ERROR_PREFIX + (f": {e.reason}" if e.reason else "")
                    self.logger.info(
                        "agent_runner",
                        f"{agent_type} for '{spec_name}' run 被人工取消"
                        f"（attempt {attempt}）：{error}",
                    )
                    usage_info = self._extract_usage_info(None)
                    break  # 原地重试子循环：取消退出 while
                except FrozenTerminatedError as e:
                    # add-freeze-stop-inflight-agents D1/D3：冻结终止专用捕获
                    # ——不重试、不计秒挂、不触发 provider 链切换，与取消同列但
                    # 走独立 frozen_terminated 结果通道（dispatch 写 _frozen_hold）。
                    output = ""
                    turns = 0
                    success = False
                    frozen_terminated_flag = True
                    error = (FROZEN_TERMINATED_ERROR_PREFIX
                             + (f": {e.reason}" if e.reason else ""))
                    self.logger.info(
                        "agent_runner",
                        f"{agent_type} for '{spec_name}' run 因 spec 冻结被终止"
                        f"（attempt {attempt}）：{error}",
                    )
                    usage_info = self._extract_usage_info(None)
                    break  # 原地重试子循环：冻结退出 while
                except RunStallBudgetExceededError as e:
                    # evo-add-run-stop-loss 2.1：停滞判停专用捕获——不重试、
                    # 不计秒挂、不触发 provider 链切换，与取消/冻结并列的独立
                    # 终止通道。stall_budget_flag 使 no-retry 条件立即收场
                    #（终止整个重试链：止损被瞬态重试/in-place retry 重派
                    # 放大即失去意义），run 以 [run-stall-budget] 前缀失败终态。
                    output = ""
                    turns = 0
                    success = False
                    stall_budget_flag = True
                    error = (RUN_STALL_BUDGET_ERROR_PREFIX
                             + f" 命中判据 {e.criterion}: {e.detail}")
                    self.logger.info(
                        "agent_runner",
                        f"{agent_type} for '{spec_name}' run 停滞判停止损"
                        f"（attempt {attempt}）：{error}",
                    )
                    usage_info = self._extract_usage_info(None)
                    break  # 原地重试子循环：判停止损退出 while
                except AgentArtifactGateError as e:
                    # add-judge-artifact-gate D1：exit 0 但产物缺失/为空/非法 JSON
                    # → 按瞬态失败走既有原地退避重试（见 _handle_artifact_gate_retry）。
                    # 跨边界 return（让位）/ continue（原地重试）/ break（预算耗尽）
                    # 经返回值驱动，调用者据此决策（D2）。
                    output = ""
                    # code-review item d178a0386584：turns 保留 _run_agent 实测值
                    #（两处 gate 抛出点均在 _run_agent 返回之后，turns 已是本轮
                    # 实测）——与 usage_info 同口径（_handle_artifact_gate_retry：
                    # usage 保留实测值，区别于早期抛错按 0 计），消除同一 metrics
                    # 行 turns=0 而 usage 非 0 的双口径矛盾。
                    success = False
                    (error, transient_retries, _gate_yielded,
                     _gate_retry, _gate_break) = self._handle_artifact_gate_retry(
                        e, spec_name=spec_name, agent_type=agent_type,
                        run_id=run_id, attempt=attempt,
                        attempt_run_id=attempt_run_id, sub_run_id=sub_run_id,
                        provider_name=provider_name, model=model, wt_path=wt_path,
                        transient_retries=transient_retries,
                        transient_budget=transient_budget,
                        start_time=start_time, turns=turns,
                        usage_info=usage_info,
                        latency=run_latency_stats,
                    )
                    if _gate_yielded is not None:
                        return _gate_yielded
                    if _gate_retry:
                        continue
                    if _gate_break:
                        break  # 原地预算耗尽 → 退出 while，attempt 层继续重试
                except Exception as e:
                    output = ""
                    turns = 0
                    success = False
                    error = str(e)
                    # evo-add-verifier-infra-death-triage 1.2：verifier 车道
                    # （主车道）catch-all 同挂结构化归因回填（对齐 spec-review
                    # 车道 catch-all 同机制）：_run_agent 失败路径已在异常上挂
                    # stderr_lines / exit_code（挂载先例见 _run_agent 的 exc
                    # 挂载段），此处提取留痕、终态经 _exhausted_result 透传进
                    # AgentRunResult——失败分类层（infra 死亡分流台账标注）
                    # 与人工排障不再只依赖降噪后 error 文本。非进程失败异常
                    # （取消/冻结终止等专用通道）不经过本分支，素材保持 None。
                    last_stderr_tail = _stderr_tail_summary(
                        getattr(e, "stderr_lines", None))
                    last_exit_code = getattr(e, "exit_code", None)
                    # ── A4 确定性 spawn 缺件一跳终态（fix-spawn-attribution-hardening
                    # D2/Requirement「确定性 spawn 失败分类」）────────────────
                    # spawn 阶段 FileNotFoundError（errno 2/3，WinError 2/3 同源）
                    # ＝环境缺件（部署态不会秒级自愈）：先于秒挂计数/瞬断判定/
                    # 原地重试全链短路——不计秒挂、不判瞬断、不排原地重试、不换
                    # 候选，error 注入 [infra-deterministic] 标记 + 修复指引后
                    # 置旗标退出 attempt 循环（_exhausted_result 收口；dispatch
                    # 读侧按标记持态：预算退款、不重派、不升级仲裁）。分类闭集
                    # 与文案单源在 core/agent_runner/failure_model（错误分类表
                    # 挂 agent_runner 失败建模处，runner/dispatch 消费同一实现）。
                    if failure_model.is_deterministic_spawn_failure(e):
                        error = failure_model.infra_deterministic_error(
                            getattr(e, "filename", None), e)
                        infra_deterministic = True
                        self.logger.warning(
                            "agent_runner",
                            f"{agent_type} for '{spec_name}' deterministic spawn "
                            f"failure (attempt {attempt}) — terminal one-hop, "
                            f"skip instant-fail/transient/retry chain: "
                            f"{error[:200]}",
                        )
                        break  # 退出原地重试子循环 → attempt 层按旗标收口
                    # ── spawn 前置闸拒派一跳终态（code-review item 64ba6b60705d）──
                    # [provider-fallback-frozen]（回落冻结闸，repair ∈
                    # PROBE_LANE_ROLES 经此触达）与 [harness-health-gate]
                    # （版本白名单闸）在 _run_agent 开头 raise RuntimeError，
                    # 进程从未启动、runs 产物未建——确定性失败，同 dispatch
                    # 的后续 attempt 重跑必再撞同一闸。此前该异常被本
                    # catch-all 当普通进程失败：0 秒计入秒挂连续计数（与闸
                    # 「拦截 run 零进程零产物、不产生秒挂 run」口径相悖）、
                    # 每次间还各 sleep(10) 白耗。先于 _record_instant_fail
                    # 短路（对齐上方 infra_deterministic 通道）：不计秒挂、
                    # 不判瞬断、不切链，置旗标退出 attempt 循环交
                    # _exhausted_result 收口。
                    if ("[provider-fallback-frozen]" in error
                            or "[harness-health-gate]" in error):
                        dispatch_gate_rejected = True
                        self.logger.warning(
                            "agent_runner",
                            f"{agent_type} for '{spec_name}' rejected by spawn "
                            f"pre-gate (attempt {attempt}) — terminal one-hop, "
                            f"skip instant-fail/retry chain: {error[:200]}",
                        )
                        break  # 退出原地重试子循环 → attempt 层按旗标收口
                    # ── 派发前连通预检顺延一跳终态（code-review item 1484191af795）──
                    # _dispatch_connectivity_preflight（_run_agent spawn 前置段，
                    # 维护车道白名单中唯一经本 attempt 循环的是 code-fix）DNS
                    # 不可达时先于 Popen 抛 RuntimeError("dispatch deferred: ...")：
                    # 进程从未启动、未向 provider 发出任何请求。此前该异常被本
                    # catch-all 当真实进程失败：存活≈探测时长计入秒挂连续计数、
                    # 错误 detail（gaierror「Name or service not known」/join
                    # 超时）命中 SWITCH_ERROR_CONN_PATTERNS 误记 provider switch
                    # 冷却且链指针前进——与预检 docstring「不产生秒死 run 与升级
                    # 告警噪音」契约相悖。同上方两闸豁免一跳终态：不计秒挂、不判
                    # 瞬断、不进切链冷却，置旗标退出 attempt 循环交
                    # _exhausted_result 收口（本轮顺延由车道既有重触发节奏接续）。
                    if error.startswith(
                            CONNECTIVITY_PREFLIGHT_DEFERRED_PREFIX):
                        dispatch_gate_rejected = True
                        self.logger.warning(
                            "agent_runner",
                            f"{agent_type} for '{spec_name}' deferred by "
                            f"connectivity preflight (attempt {attempt}) — "
                            f"terminal one-hop, skip instant-fail/transient/"
                            f"switch-cooldown chain: {error[:200]}",
                        )
                        break  # 退出原地重试子循环 → attempt 层按旗标收口
                    # ── shutdown-interrupted 守卫（2026-09-09 事故）──
                    # 框架主动终止/daemon 濒死期间的失败不是网关的错：不做瞬断
                    # 判定、不排原地重试、不记瞬断熔断。SIGTERM 死法（exit≠0 +
                    # 无 result + stderr 仅 [claude-code: 诊断行）会被通道2 误判
                    # provider-transient——排僵尸原地重试与下一 daemon recovery
                    # 重派赛跑、污染全局瞬断指纹计数。shutting_down 置位早于一切
                    # SIGTERM（无竞态主信号）；产物 interrupted 标记为辅（覆盖
                    # 外部终止已带标记的形态）。先于 _record_instant_fail：濒死
                    # 期间的快速死亡不计 spec 秒挂计数。
                    if self.shutting_down or self._run_was_interrupted(
                            self.project_root / ".fenix" / "runs"
                            / f"{sub_run_id}.jsonl"):
                        error = f"[shutdown-interrupted] {error}"
                        shutdown_interrupted = True
                        usage_info = self._extract_usage_info(None)
                        self.logger.warning(
                            "agent_runner",
                            f"{agent_type} for '{spec_name}' terminated by daemon "
                            f"shutdown (attempt {attempt}) — skip transient "
                            f"classify/retry (shutdown-interrupted guard)",
                        )
                        break  # 原地重试子循环：退出 while，attempt 层收口
                    # evo-sigterm-source-tracking-cooldown：信号死法来源判定
                    #（闭集）。已在 shutdown 守卫之后——shutting_down/产物
                    # interrupted 先行短路；框架自身终止（supervision 超时/
                    # 轮次上限强杀）与 cancel 路径各自排除；其余 143/负信号 →
                    # 注入 [signal-kill: …] 标签并计入该 spec 信号冷却计数。
                    # 先于 _record_instant_fail：信号死法若同时是秒挂，两条
                    # 通道对同一事件各自计数（双记仅累加，冷却截止互不覆盖）。
                    error = self._record_signal_kill_or_label(
                        spec_name, error, getattr(e, "exit_code", None),
                        framework_terminate=getattr(
                            e, "framework_terminate", False))
                    # cli-retry-backoff（2.1）：attempt 失败按存活时长判定秒挂并累计。
                    # 仅「进程确实启动过」的失败才判定（worktree 创建失败等进程未起的
                    # 分支走上方 return/continue，不进入本法）；框架主动 SIGTERM 由
                    # _run_was_interrupted 识别不计入。
                    self._record_instant_fail(
                        spec_name,
                        time.time() - attempt_started_at,
                        # 与上方 shutdown 守卫同源取在飞产物文件：interrupted
                        # 终态补写在 sub_run_id（原地重试后 ≠ attempt_run_id）
                        self.project_root / ".fenix" / "runs" / f"{sub_run_id}.jsonl",
                        # evo-add-instant-fail-cooldown-full-lane-gate 2.1：
                        # 失败原文供归一化故障指纹记账（路径/端口/run id 归一化）
                        error=error,
                        # evo-instant-fail-storm-alert-closeout 2.2：秒挂死亡
                        # 取证素材——降噪前 stderr 原文尾行摘要（上方 catch-all
                        # 已从异常挂载提取）＋ worktree 状态快照
                        stderr_tail=last_stderr_tail or "",
                        worktree_path=wt_path,
                    )
                    # add-cost-observability（D1）+ add-turn-limit-anchor-c（D4）：
                    # _run_agent 抛错（超时/kill/非 0 退出/rc==0 但 result 标记
                    # error），stream-json 终态已被丢弃，usage 不可观测（unobserved
                    # 语义，非确认为零——对照 a2 实测成本证明真实消耗大概率非零），
                    # 仅 DEBUG 留痕。文案不得再写「tokens counted as 0」防审计误导。
                    usage_info = self._extract_usage_info(None)
                    self.logger.debug(
                        "agent_runner",
                        f"{agent_type} for '{spec_name}' ended in error — usage "
                        f"unobserved (no result terminal event; real consumption "
                        f"likely non-zero, add-cost-observability): {error}",
                    )
                    # 4xx 熔断计数 + 瞬断判定（见 _record_4xx_or_transient）；
                    # 透传 attempt 元信息（spec_name / attempt_run_id，均在该
                    # 作用域内）供瞬断记账聚合注入（evo-transient-storm-alert-context D1）
                    error, is_transient, _may_switch = self._record_4xx_or_transient(
                        error, provider_name,
                        getattr(e, "stderr_lines", None),
                        getattr(e, "exit_code", None),
                        getattr(e, "has_result", None),
                        spec_name=spec_name,
                        run_id=attempt_run_id,
                        exc=e,
                    )
                    # 瞬断原地退避重试（见 _maybe_in_place_retry；跨边界
                    # continue 回到 while 顶部 / return 让位经返回值驱动，D2）。
                    transient_retries, _yielded, _do_retry = self._maybe_in_place_retry(
                        spec_name=spec_name, agent_type=agent_type,
                        run_id=run_id, attempt=attempt,
                        attempt_run_id=attempt_run_id, sub_run_id=sub_run_id,
                        provider_name=provider_name, model=model, wt_path=wt_path,
                        is_transient=is_transient,
                        transient_retries=transient_retries,
                        transient_budget=transient_budget,
                        start_time=start_time, turns=turns,
                        usage_info=usage_info,
                        latency=run_latency_stats,
                    )
                    if _yielded is not None:
                        return _yielded
                    if _do_retry:
                        continue  # 回到 while 顶部重跑同一 attempt（新 sub_run_id）
                    # 非瞬断或原地预算耗尽 → 现行切换逻辑
                    # add-provider-failover（design D2/D3）：切换类错误 → 该 provider
                    # 进入 switch 短冷却，同 run 后续 attempt 前进到下一候选（跨
                    # provider 不 resume，见 _resumable_session_id）。
                    # 4xx 配额/鉴权类不触发（维持既有熔断语义、链指针不动）。
                    # 切链闸门 MUST 复用结构化双源信号（2026-11-09 事故：
                    # glm 周额度耗尽，429 只出现在 result 事件的
                    # api_error_status / result 文本里，降噪后 error 仅剩
                    # `Exit code: 1`——单凭 error 文本判定恒 False，链指针
                    # 一次都不前进，deepseek 候选从未被尝试，任务全部阻塞）。
                    # 口径见 error-attribution-denoise：dispatch 分类不得读
                    # 降噪文本反推，必须用原始 stderr 或结构化标记；噪声行
                    # （[claude-code:unrecognized_model]，成功 run 同样在场）
                    # 不参与回填。
                    switch_signal = self._switch_signal_text(error, e)
                    # 瞬断不进切链冷却通道（既有退避不变的完整语义）：能以
                    # is_transient=True 落到此处者只剩 5xx/连接类（429/拒模型
                    # 已在 _record_4xx_or_transient 前置短路返回）——其恢复
                    # 通道是原地退避 + 终态保留 [provider-transient] 标签供
                    # dispatch 读侧路由（transient-dispatch-gating D4）。记
                    # switch 冷却会让下一 attempt 的冷却筛选直接
                    # chain_exhausted 且错误文本失去瞬断标签，把合法恢复预算
                    # 变成廉价失败（单候选链实证：
                    # test_network_transient_backoff_unchanged）。白烧危害面
                    # （冷却期内 spawn 必撞同源 429/拒模型）仅存在于非瞬态
                    # 切换错误上。
                    if (_may_switch and not is_transient
                            and self.classify_switch_error(switch_signal)):
                        # add-impl-selfcheck-model-probe（2.1）：unrecognized_model
                        # 命中即记 WARNING（provider/model/run_id，供链摘除决策）。
                        # 链尾模型仍被拒 → 归因注入「全链模型不可用」语义（2.2，
                        # 派发器据此跳过同因重派）并置旗标：attempt 预算立即收场，
                        # 对同一拒模型再起必败进程是纯浪费。
                        if self.classify_unrecognized_model_error(switch_signal):
                            self._record_unrecognized_model(
                                provider_name, model, attempt_run_id, spec_name)
                            st.chain_reject_hits += 1
                            if st.chain_cursor + 1 >= len(chain):
                                error = annotate_model_chain_unavailable(
                                    error, provider_name, model, st.chain_reject_hits)
                                st.chain_rejected_exhausted = True
                        # add-code-review-concurrency-and-429-resilience（D3）：
                        # 429 限流冷却走同一通道但用独立常量时长（非
                        # switch_cooldown_seconds 配置），便于限流调参；
                        # 报文携带重置时间戳时冻结至重置时刻（evo-quota-reset-
                        # dispatch-freeze 1.1，解析失败/已过期回退固定冷却）。
                        if self.classify_ratelimit_error(switch_signal):
                            self._record_switch_cooldown(
                                provider_name,
                                cooldown_seconds=PROVIDER_RATELIMIT_COOLDOWN_SECONDS,
                                reset_epoch=self.parse_quota_reset_epoch(switch_signal),
                            )
                        else:
                            self._record_switch_cooldown(provider_name)
                        # 仅当链上还有后续候选才前进指针；链尾候选（含单候选
                        # 链）进入切换/限流冷却时显式把指针推出界（code-review
                        # item 9db824f6d620）：_resolve_provider_candidate 仅在
                        # cursor < 0 或 >= len(chain) 时才走
                        # _select_chain_candidate 的冷却跳过/全链耗尽判定——
                        # cursor 停在链尾（原注释所称「下一 attempt 判定
                        # chain_exhausted」的路径不可达）会让同 run 后续 attempt
                        # 绕过冷却直接复用同一 provider 白烧重试（429 不在
                        # is_circuit_open 之列）。本分支上方必刚记录过冷却，
                        # 推出界后下一 attempt 落入 _select_chain_candidate：
                        # 冷却未到期 → chain_exhausted 廉价失败（不启动进程、
                        # 不消耗 spec 重试）；到期后 → 重选该候选正常恢复。
                        # 瞬态失败不进本分支（上方切链闸门已按
                        # not is_transient 排除）：原地退避预算耗尽后
                        # attempt 层复用同一候选重试是瞬断治理的既有恢复
                        # 通道（既有退避不变、[provider-transient] 标签须
                        # 存续到终态供 dispatch 读侧路由），既不切链也不记
                        # 冷却。
                        if st.chain_cursor + 1 < len(chain):
                            st.chain_cursor += 1
                        else:
                            st.chain_cursor = len(chain)
                    # fix-provider-transient-backoff（D2）：implementer 失败后从产物尾部
                    # 提取 session_id 供续跑（attempt 间 worktree 保留扩展到全部
                    # agent_type，session 随同现场保留）。repair 有意排除：载体由调度层
                    # 三态解析（原地或换壳）、失败交还调度层重新解析，worktree 生命周期
                    # 与续跑决策均在调度层——旧 session 绑定旧载体的会话现场，对换壳
                    # 后的新载体不可复用。
                    if error and agent_type != "repair":
                        run_file = self.project_root / ".fenix" / "runs" / f"{sub_run_id}.jsonl"
                        sid = self._extract_session_id(run_file)
                        if sid:
                            session_id = sid
                            session_provider = provider_name
                    # fix 跨 provider resume：resume 报「会话不存在」说明该 session_id 已失效
                    # （典型：上一次 attempt 切换了 provider，session 在旧 CLAUDE_CONFIG_DIR 里），
                    # 若不清除，后续 attempt 会带着死 id 反复秒挂、烧尽全部重试。
                    # add-dsh-adapter-integration 4.1：dsh ``--session-id`` 严格
                    # 采纳语义的失败（未知 id/被持有/cwd 不符）同属 resume 死
                    # session——adapter 经 duck-typing 暴露判别（claude 无该方法，
                    # 既有字面判定零改动），回退新 session 重跑并留痕。
                    # 判定谓词收敛单点（code-review item 3b795bcc82c7）：
                    # _is_resume_dead_session 与瞬断分类共用。判别 adapter
                    # 按 run 取（code-review item 8e8c974197cd），run_id 为
                    # 基础形态、登记键空间一致。
                    if self._is_resume_dead_session(error, run_id=run_id):
                        # 首次 resume 失败即弃用死 session（code-review item
                        # 62a08c7663fa）：本分支位于非瞬断路径 break 之前、且
                        # 每个 attempt 顶部 resume_failures 归零，计数实际最多
                        # 累到 1——原「连续 2 次」阈值分支不可达，注释与行为
                        # 按实际语义（首次即换全新会话）收口。
                        resume_failures += 1
                        _dead_session_id = session_id
                        session_id = None
                        session_provider = None
                        # dsh 通道回退留痕带 fenix-<run_id> 记账键（design D3
                        # 命名空间；claude adapter 无该方法则缺省不拼）。
                        # 取值同点收敛 per-run 口径（code-review item
                        # 8e8c974197cd，对齐 bb55449a1a7b）。
                        _bookkeeping_key_fn = getattr(
                            self._resolved_adapter_for_run(run_id),
                            "session_bookkeeping_key", None)
                        _bookkeeping_note = (
                            f" bookkeeping_key={_bookkeeping_key_fn(sub_run_id)}"
                            if _bookkeeping_key_fn is not None else ""
                        )
                        self.logger.warning(
                            "agent_runner",
                            f"Resume dead session x{resume_failures} for '{spec_name}' — "
                            f"dead session_id={_dead_session_id!r} cleared"
                            f"{_bookkeeping_note}, "
                            f"switching to fresh session for subsequent attempts",
                        )
                    break  # 非瞬断（或预算耗尽）退出 while 循环

            # 记录分支名（在 cleanup 之前，cleanup 会从 _wt_branches 中移除）
            branch = self.worktree_manager.get_branch_name(wt_path) if success else None

            if success:
                return self._finalize_success(
                    spec_name=spec_name, agent_type=agent_type,
                    run_id=run_id, attempt_run_id=attempt_run_id,
                    attempt=attempt, start_time=start_time,
                    turns=turns, usage_info=usage_info,
                    provider_name=provider_name, model=model,
                    wt_path=wt_path, output=output,
                    branch=branch,
                    handed_off=handed_off,
                    # evo-api-stall-signal-grading 1.3：本 run latency 统计随
                    # 成功终态入 _log_run_metrics（提前终态路径不传、维持
                    # 零样本回退 0/0/None）。
                    latency=run_latency_stats,
                )
            else:
                # ── 失败终态分型（见 _finalize_failure_keep，D1 R8）──
                # 重试等待（attempt 内剩余预算）vs 终态 keep 分型。跨边界
                # break 决策经返回值回传；kept_wt_path / wt_path 经状态对象回写。
                st.wt_path = wt_path
                st.kept_wt_path = kept_wt_path
                should_break = self._finalize_failure_keep(
                    spec_name=spec_name, agent_type=agent_type,
                    attempt=attempt, attempt_run_id=attempt_run_id,
                    max_retries=max_retries, start_time=start_time,
                    provider_name=provider_name, model=model,
                    error=error, cancelled_flag=cancelled_flag,
                    shutdown_interrupted=shutdown_interrupted,
                    frozen_terminated_flag=frozen_terminated_flag,
                    stall_budget_flag=stall_budget_flag,
                    # 确定性必败终态跳过重试等待（code-review item 95f0cbdf9f4d）：
                    # 与 cancelled/frozen/stall 同列立即收场，不再白等 10 秒。
                    skip_retry_wait=(infra_deterministic
                                     or st.chain_rejected_exhausted
                                     or dispatch_gate_rejected),
                    st=st, handed_off=handed_off,
                )
                wt_path = st.wt_path
                kept_wt_path = st.kept_wt_path
                # add-impl-selfcheck-model-probe（2.2）：链尾拒模型已注入
                # [model-chain-unavailable] 归因 → 同因重派必然撞同一拒模型链，
                # 剩余 attempt 预算立即放弃（error 已带归因，走 _exhausted_result
                # 既有失败终态路径）。
                # spawn 前置闸拒派同列一跳终态（code-review item 64ba6b60705d）：
                # 确定性拒派对剩余 attempt 预算无意义，立即收场。
                if (should_break or st.chain_rejected_exhausted
                        or infra_deterministic or dispatch_gate_rejected):
                    break

        return self._exhausted_result(
            spec_name, agent_type, run_id, max_retries, start_time,
            error=error, turns=turns, usage_info=usage_info,
            provider_name=provider_name, model=model,
            cancelled_flag=cancelled_flag, shutdown_interrupted=shutdown_interrupted,
            frozen_terminated_flag=frozen_terminated_flag,
            kept_wt_path=kept_wt_path,
            latency=run_latency_stats,
            # evo-add-verifier-infra-death-triage 1.2：末次 catch-all 捕获的
            # 结构化归因素材透传进终态结果对象（verifier 车道消费）。
            stderr_tail=last_stderr_tail, exit_code=last_exit_code,
        )

    # ── R3: worktree 复用/新建（等价搬移，D1 R3 表，部分可提取）──────
    # 路径校验 / create 失败重试让位 / used_wts 登记 / dev-server / provider_marker
    # / 路由地图。跨边界 continue（create 失败重试）与 return（让位/失败）
    # 经返回值 (do_continue, early_result) 回传，调用者据以决策。
    def _prepare_worktree(self, spec_name: str, agent_type: str, attempt: int,
                          attempt_run_id: str, max_retries: int, start_time: float,
                          turns: int, usage_info: dict, provider_name, model,
                          wt_path, run_id: str,
                          st: _AttemptState, used_wts: set,
                          latency: dict | None = None) -> tuple:
        """worktree 复用/新建准备（等价搬移自 R3）。

        返回四元组 (wt_path, reuse_worktree, early_result, do_continue)：
        - do_continue=True → 调用者 MUST continue（create 失败重试等待后回到 attempt
          循环顶部，跳过本次剩余 attempt 内步骤）
        - early_result 非 None → 调用者 MUST return early_result
        - 否则 wt_path 已就绪，reuse_worktree 指示是否复用模式，调用者继续执行
        """
        # fast-track 与 implementer 同语义：跨 attempt 复用同一 worktree（失败续跑）。
        # repair 沿用同一语义：repair run 的 attempt 复用同一个 repair worktree
        #（add-merge-back-repair-lane——worktree 由调度层解析，内部 attempt 不重造）。
        # fix-resume-stale-worktree（todo 09-04 失误#3 处方 3a）：复用前校验路径
        # 真实存在——恢复清理/孤儿回收可能在 attempt 间隙删除目录，盲复用以
        # [Errno 2] 秒挂白烧一次重试额度。失效处置：implementer/fast-track 丢弃
        # 引用改走新建分支路径；repair 载体失效显式失败交还调度层重新解析
        # （repair 语义要求在实现分支内修复，换新分支即失去载体意义）。
        # code-review item ecb716eb5dd8：复用前路径校验扩到全部 agent_type——
        # _finalize_failure_keep 已把 attempt 间 worktree 保留扩展到全部
        # agent_type，verifier/planner-plan/planner-judge 在 attempt≥2 同样经
        # st.wt_path 复用上一 attempt 目录；失效时不校验会以 Popen cwd
        # FileNotFoundError 秒挂白烧重试额度，故一并改走新建（repair 除外，
        # 维持载体失效显式失败交还调度层）。
        reuse_worktree = False
        if wt_path is not None:
            if self._worktree_path_valid(wt_path):
                # reuse_worktree（--resume 续跑会话）语义仅 implementer 族
                # 保持：这些车道跨 attempt resume 上一会话；其余车道
                # （verifier/planner-plan/planner-judge 等）复用目录但会话
                # 全新（不 --resume）——语义注记：复用目录≠续跑会话。
                reuse_worktree = agent_type in (
                    "implementer", "fast-track", "repair")
            elif agent_type == "repair":
                error_msg = (f"repair worktree {wt_path} lost between attempts "
                             f"— need fresh carrier resolution")
                self.logger.error("agent_runner", error_msg)
                self._log_run_metrics(
                    run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                    duration_seconds=time.time() - start_time, turns=turns,
                    usage_info=usage_info, terminal="failure",
                    provider=provider_name, model=model,
                    # closeout 1.2：非成功终态经公共 helper 透传 latency
                    # （早退无样本上下文时为 None → 零样本回退，下同）。
                    latency=_metrics_latency(latency),
                )
                return wt_path, reuse_worktree, AgentRunResult(
                    attempt_run_id, spec_name, agent_type,
                    success=False, duration_seconds=time.time() - start_time,
                    error=error_msg, provider_used=provider_name, model_used=model,
                ), False
            else:
                self.logger.warning(
                    "agent_runner",
                    f"Worktree {wt_path} for '{spec_name}' no longer exists "
                    f"(deleted between attempts) — fresh create instead of resume",
                )
                wt_path = None

        # 跨 attempt 切换打点（design D5 / spec failover-dispatch「切换留痕」）：
        # 本次实际使用的 provider 与上一次不同 → 输出 "provider switched" 日志；
        # 当 model 也发生变更时附带 `model_changed: <old>→<new>`（design D3）。
        # 放在 reuse_worktree 判断之后、运行之前，确保本次 dispatch 的 provider 已确定。
        if st.last_provider_used is not None and provider_name is not None \
                and provider_name != st.last_provider_used:
            switch_msg = (
                f"provider switched {st.last_provider_used} → {provider_name} "
                f"for '{spec_name}'"
            )
            last_model = st.last_model_used
            if model and last_model and model != last_model:
                switch_msg += f" — model_changed: {last_model}→{model}"
            self.logger.info("agent_runner", switch_msg)
        # 记忆本次使用的模型名（供下次 attempt 切换时判定 model_changed，design D3）；
        # 存 run 级 st，不挂实例（code-review item 62847f876c87，防并发 run 串扰）。
        if model:
            st.last_model_used = model
        # 更新记忆：下次 attempt 据以判断切换并打点（design D5）。
        st.last_provider_used = provider_name

        # Create or reuse worktree
        if wt_path is None:
            # evo-add-worktree-acquire-backoff（design 1/2）：create 失败不再
            # 「sleep(5) 一次 + 单一判定」，改由 _prepare_worktree 内分探针
            # 处置——锁活跃（并行 run 持同 spec:agent_type 锁）走短退避等待
            # 重试（不消耗 attempt 重试额度，等持锁方排空）；frozen/
            # _cancelled_hold/status 迁出预期态三种人工接管态立即让位不进
            # 退避；其余失败保持既有 attempt 层重试语义。
            wt_path, acquire_yield = self._create_worktree_with_backoff(
                spec_name, agent_type, owner_run_id=attempt_run_id)
            if wt_path is None:
                error_msg = "Failed to create worktree"
                self.logger.error("agent_runner", error_msg)
                if acquire_yield in ("human-takeover",
                                     "lock-backoff-exhausted"):
                    # 退避耗尽仍锁活跃 / 人工接管让位 → 既有 gave up 终态
                    #（错误文案保持 fix-restart-dual-dispatch 既有签名）
                    self._log_run_metrics(
                        run_id=run_id, spec_name=spec_name,
                        agent_type=agent_type,
                        duration_seconds=time.time() - start_time,
                        turns=turns, usage_info=usage_info,
                        terminal="failure", provider=provider_name,
                        model=model,
                        latency=_metrics_latency(latency),
                    )
                    return wt_path, False, AgentRunResult(
                        attempt_run_id, spec_name, agent_type,
                        success=False,
                        duration_seconds=time.time() - start_time,
                        error=f"{error_msg} (gave up: parallel run or manual freeze)",
                        provider_used=provider_name, model_used=model,
                    ), False
                if attempt < max_retries:
                    time.sleep(5)
                    return wt_path, False, None, True  # do_continue
                self._log_run_metrics(
                    run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                    duration_seconds=time.time() - start_time, turns=turns,
                    usage_info=usage_info, terminal="failure",
                    provider=provider_name, model=model,
                    latency=_metrics_latency(latency),
                )
                return wt_path, False, AgentRunResult(
                    attempt_run_id, spec_name, agent_type,
                    success=False, duration_seconds=time.time() - start_time,
                    error=error_msg, provider_used=provider_name, model_used=model,
                ), False
            # spec 锁 owner 归属登记（fix-worktree-lock-release-degrade-gate
            # D1）：本次 create 成功即持锁，owner=本 attempt run_id；终态收尾
            # （_finalize_failure_keep）据此做 owner 校验释放。
            st.lock_owner_run_id = attempt_run_id
            # verify-process-lifecycle（D1）：登记本 run 使用的 worktree，
            # 供外层 finally 对未交接集合执行终态收割。
            used_wts.add(wt_path)
            # add-worktree-test-server（D2 派发前启动）：worktree 创建成功后立即
            # 为其启动专属 dev-server，供本次 attempt 的测试请求命中 worktree 副本。
            self._v2_launch_for_worktree(wt_path)
        else:
            # code-review item 1ef5865f9802：按 reuse_worktree 取值区分文案——
            # 仅 implementer 族为 --resume 续跑会话；verifier/planner 等车道
            # 复用目录但会话全新（语义注记：复用目录≠续跑会话）。
            reuse_mode = "resume" if reuse_worktree else "reuse dir"
            self.logger.info(
                "agent_runner",
                f"Reusing worktree {wt_path} for '{spec_name}' "
                f"(attempt {attempt}, {reuse_mode})",
            )
            used_wts.add(wt_path)
            # add-worktree-test-server（D7 幂等 ensure，code-review item
            # 83d395247704）：复用分支同样补启专属 dev-server——repair 载体
            # （pre_wt_path）、recovery 恢复续做与 transient 终态 keep 复用
            # 认领等入口均从本分支进入，而上一终态 keep 前已
            # _v2_stop_for_worktree 停掉 server；不补启则 _v2_inject_env 返回
            # 空、agent 测试静默回退主树 8787。launch 为幂等 ensure（存活
            # 条目零开销直接返回），与新建分支同口径。
            self._v2_launch_for_worktree(wt_path)
            if agent_type == "fast-track":
                # 跨 attempt 复用同一 worktree：补记继承痕迹（prompt 注入用）
                self.worktree_manager.mark_reused(
                    spec_name, wt_path,
                    self.worktree_manager.get_branch_name(wt_path) or "",
                )
        return wt_path, reuse_worktree, None, False

    # ── evo-add-worktree-acquire-backoff：锁让路退避取得 worktree ──────
    # 退避序列（design 1）：锁活跃导致的 create 失败按该序列等待重试，
    # 在 _prepare_worktree 内完成、不消耗 attempt 重试额度；耗尽才交还
    # 调用方走既有 gave up 终态。
    WORKTREE_ACQUIRE_BACKOFF_SEQUENCE = (30, 60, 120)
    # 自适应预算缺省（evo-add-verify-dispatch-single-flight 3.1）：peer 预计
    # run 时长（judge 车道实测 835-988s 同窗，取 900）与预算封顶（占住本 run
    # worker 线程的上界）。配置键 worktree.acquire_backoff_peer_run_seconds /
    # worktree.acquire_backoff_max_budget_seconds 可覆盖；锁龄不可知时保守回
    # 固定序列预算（既有 210s 定额语义不变，零回退约束）。
    ACQUIRE_BACKOFF_PEER_RUN_DEFAULT_SECONDS = 900.0
    ACQUIRE_BACKOFF_BUDGET_CAP_DEFAULT_SECONDS = 1200.0

    def _worktree_lock_age(self, spec_name: str, agent_type: str):
        """同 spec:agent_type worktree 锁持有龄（秒）；不可知返回 None。

        ``_lock_since`` 由 lifecycle.create 持锁时登记（键
        ``f"{spec_name}:{agent_type}"``，lifecycle.py:77/:158）；测试桩
        （MagicMock 属性）或形态不合法 → None（调用方保守回固定序列预算）。
        """
        lock_since = getattr(self.worktree_manager, "_lock_since", None)
        if lock_since is None:
            return None
        try:
            started = lock_since.get(f"{spec_name}:{agent_type}")
        except Exception:
            return None
        if isinstance(started, bool) or not isinstance(started, (int, float)):
            return None
        return max(0.0, time.time() - float(started))

    def _worktree_acquire_backoff_budget(self, spec_name: str, agent_type: str) -> dict:
        """碰撞退避自适应预算解析（evo-add-verify-dispatch-single-flight 3.1）。

        预算 = min(配置封顶, max(固定序列总长, peer 剩余时长估计))，其中
        peer 剩余 = peer 预计 run 时长 − 锁龄。三态：
        - fixed：锁龄不可知（桩/缺 ``_lock_since`` 登记）→ 固定序列总长，
          既有 210s 定额语义不变；
        - adaptive：锁龄 < peer 预计时长 → 预算按 peer 剩余延长（封顶截断），
          实测 peer 835-988s vs 固定 210s 必然耗尽的失配由此消除；
        - early-giveup：锁龄已超 peer 预计时长 → 预算归零快速放弃（持锁
          peer 大概率滞留/僵死，再按序列空转无收益，交 gave up 通道＋锁
          治理孤儿清扫兜底）。

        配置畸形只降级回缺省值，不炸退避循环（口径对齐 _aging_bonus 读取器）。
        """
        seq = self.WORKTREE_ACQUIRE_BACKOFF_SEQUENCE
        fixed_total = float(sum(seq))
        peer_default = self.ACQUIRE_BACKOFF_PEER_RUN_DEFAULT_SECONDS
        cap_default = self.ACQUIRE_BACKOFF_BUDGET_CAP_DEFAULT_SECONDS
        try:
            raw_peer = self._get_config(
                "worktree.acquire_backoff_peer_run_seconds", None)
            raw_cap = self._get_config(
                "worktree.acquire_backoff_max_budget_seconds", None)
        except Exception:
            raw_peer = raw_cap = None
        try:
            peer_estimate = (float(raw_peer) if raw_peer is not None
                             else peer_default)
        except (TypeError, ValueError):
            peer_estimate = peer_default
        try:
            cap = float(raw_cap) if raw_cap is not None else cap_default
        except (TypeError, ValueError):
            cap = cap_default
        peer_estimate = max(0.0, peer_estimate)
        cap = max(0.0, cap)
        lock_age = self._worktree_lock_age(spec_name, agent_type)
        detail = {"lock_age": lock_age, "peer_estimate": peer_estimate, "cap": cap}
        if lock_age is None:
            detail.update(budget=fixed_total, mode="fixed")
            return detail
        peer_remaining = peer_estimate - lock_age
        if peer_remaining <= 0:
            detail.update(budget=0.0, mode="early-giveup")
            return detail
        detail.update(budget=min(cap, max(fixed_total, peer_remaining)),
                      mode="adaptive")
        return detail

    def _create_worktree_with_backoff(self, spec_name: str,
                                      agent_type: str,
                                      owner_run_id: Optional[str] = None) -> tuple:
        """create worktree，锁活跃时按短退避序列等待重试
        （evo-add-worktree-acquire-backoff design 1/2）。

        create 返回 None 后按原因分探针分流（不改
        _should_give_up_before_retry 既有签名与语义）：
        - 人工接管态（frozen / _cancelled_hold / status 迁出预期态，经
          check_lock=False 探针）：立即让位，不进退避——人工接管语义
          不可自动穿越；
        - 锁活跃（has_active_lock 探针，并行 run 持同 spec:agent_type
          锁）：按 WORKTREE_ACQUIRE_BACKOFF_SEQUENCE 退避等待重试
          （预算按锁龄自适应延长或提前放弃、配置封顶，
          evo-add-verify-dispatch-single-flight 3.1；锁龄不可知时保持
          固定序列定额），每轮重探前复查人工接管态（等待期间被冻结/
          取消保持/status 迁出，含并行 run 完成后的状态迁移，即立即
          让位，不得在锁释放后照常取得 worktree——先例：
          provider-transient 退避的重派前复查）；锁释放后下一轮
          create 即取得。
        - 其余失败原因（非锁、非人工接管）：不等待，交还调用方按
          既有 attempt 层语义处理。

        owner_run_id（fix-worktree-lock-release-degrade-gate D1）：透传给
        create() 登记锁 owner 归属（两个 create 调用点均传），终态释放按
        该归属校验；缺省 None 维持现状。

        返回 (wt_path, acquire_yield)：
        - wt_path 非 None → 取得成功，acquire_yield 为 None；
        - wt_path 为 None → acquire_yield 为让位/失败原因：
          "human-takeover"（人工接管让位）/
          "lock-backoff-exhausted"（退避耗尽仍锁活跃）/
          "create-failed"（其它失败原因）
        """
        wt_path = self.worktree_manager.create(
            spec_name, agent_type, owner_run_id=owner_run_id)
        if wt_path is not None:
            return wt_path, None
        # 分探针 1：人工接管态立即让位（check_lock=False——锁由下方独立分流）
        if self._should_give_up_before_retry(spec_name, agent_type,
                                             check_lock=False):
            return None, "human-takeover"
        # 分探针 2：非锁活跃（git 失败等其它原因）不进退避
        wm = self.worktree_manager
        if wm is None or not wm.has_active_lock(spec_name, agent_type):
            return None, "create-failed"
        seq = self.WORKTREE_ACQUIRE_BACKOFF_SEQUENCE
        # 自适应预算（evo-add-verify-dispatch-single-flight 3.1）：按锁龄解析
        # 本轮退避预算；预算归零（early-giveup）即快速放弃，不烧固定序列。
        plan = self._worktree_acquire_backoff_budget(spec_name, agent_type)
        budget = plan["budget"]
        if budget <= 0:
            self.logger.warning(
                "agent_runner",
                f"Worktree acquire for '{spec_name}' ({agent_type}) gives up "
                f"without waiting: lock age {plan['lock_age']:.0f}s exceeds "
                f"peer run estimate {plan['peer_estimate']:.0f}s "
                f"(adaptive backoff early give-up, cap {plan['cap']:.0f}s) "
                f"(evo-add-verify-dispatch-single-flight 3.1)",
            )
            return None, "lock-backoff-exhausted"
        # 逐轮等待时长：固定序列优先消耗预算；预算仍有余（adaptive 延长）按
        # 末步粒度顺延重探；末轮可被预算截短（总等待恰为预算，封顶生效）。
        waits = []
        remaining = float(budget)
        for backoff in seq:
            wait = min(backoff, remaining)
            waits.append(int(wait) if float(wait).is_integer() else wait)
            remaining -= wait
        while remaining > 0:
            wait = min(seq[-1], remaining)
            waits.append(int(wait) if float(wait).is_integer() else wait)
            remaining -= wait
        for round_no, backoff in enumerate(waits, start=1):
            self.logger.warning(
                "agent_runner",
                f"Worktree create for '{spec_name}' ({agent_type}) blocked "
                f"by active spec lock — waiting {backoff}s before re-probe "
                f"({round_no}/{len(waits)}, adaptive budget {budget:.0f}s "
                f"[{plan['mode']}]) "
                f"(evo-add-worktree-acquire-backoff)",
            )
            time.sleep(backoff)
            # 每轮重探前复查人工接管态：等待期间 spec 被冻结/取消保持/
            # status 迁出预期态 → 立即让位，不得照常取得 worktree。
            if self._should_give_up_before_retry(spec_name, agent_type,
                                                 check_lock=False):
                self.logger.warning(
                    "agent_runner",
                    f"Worktree acquire for '{spec_name}' ({agent_type}) "
                    f"yields during lock backoff: spec 已被人工/其它链路"
                    f"接管",
                )
                return None, "human-takeover"
            wt_path = self.worktree_manager.create(
                spec_name, agent_type, owner_run_id=owner_run_id)
            if wt_path is not None:
                self.logger.info(
                    "agent_runner",
                    f"Worktree for '{spec_name}' ({agent_type}) acquired "
                    f"after lock wait ({round_no}/{len(waits)}) — peer run "
                    f"released spec lock",
                )
                return wt_path, None
            # 锁已释放但 create 仍失败（命名重试撞满、git 错误等）→
            # 交还调用方按既有 attempt 层语义处理，不再空转退避。
            if not wm.has_active_lock(spec_name, agent_type):
                return None, "create-failed"
        return None, "lock-backoff-exhausted"

    # ── R6 子步 1: 4xx 熔断计数 + 瞬断判定（等价搬移，D1 R6 表）──────
    # 纯副作用：4xx 计数 / 半开探针闭合失败记账 / 瞬断判定 / 全局瞬断指纹记账。
    # 无跨边界 continue/break/return（D2 边界），可安全提取。
    # 模块级名 PROVIDER_CIRCUIT_4XX / PROVIDER_CIRCUIT_THRESHOLD / 实例方法
    # 均保持从 runner.py 模块全局访问（D7 patch 缝隙）。
    def _record_4xx_or_transient(self, error, provider_name,
                                 exc_stderr, exc_exit, exc_has_result,
                                 spec_name=None, run_id=None,
                                 exc=None) -> tuple:
        """4xx 熔断计数 + 瞬断判定（等价搬移自 R6 的 `if provider_name:` 段）。

        返回 (error, is_transient, may_switch)：error 可能被注入
        `[provider-transient]` 前缀（瞬断终态/重试共用标记，
        transient-dispatch-gating D4）；is_transient 供调用者决定是否走原地
        退避重试；may_switch 指示调用者是否可尝试 switch 冷却——原 `else:`
        分支（provider 在位且 code 非 4xx）语义，4xx/无 provider 均不得触发
        switch（维持既有熔断语义、链指针不动）。无跨边界控制流。

        spec_name/run_id 为瞬断记账的 attempt 元信息（evo-transient-storm-alert-
        context D1）：缺省 None → 空串占位正常记账，既有调用零改动。

        exc 为 attempt 循环捕获的原始异常（code-review item ea09a0794248）：
        缺省 None → 既有单源文本判定；挂载了 api_error_status / result_text
        的失败异常（_run_agent 失败路径挂载段）参与 429/4xx 双源回退判定。
        """
        if not provider_name:
            return error, False, False
        # evo-sigterm-source-tracking-cooldown：信号死法（[signal-kill: …] 前缀）
        # 不入瞬断通道——不归 [provider-transient]、不排原地重试、不记全局瞬断
        # 指纹（信号死法的重试与冷却由信号冷却通道（spec 维度）管辖，反复撞
        # 运气至预算耗尽的形态即由该通道熔断）。
        if error and error.startswith("[signal-kill:"):
            return error, False, False
        # add-impl-selfcheck-model-probe（2.1）：unrecognized_model 是 provider
        # 明确返回的**确定性拒模型**，判定须先于 4xx 解析——拒模型常伴随 404
        # 形态（unrecognized_model 对应 404），先走 4xx 分支会误入熔断计数且
        # 不切链。命中：非瞬态（不进原地退避重试、不记全局瞬断指纹、不递增
        # 同因重派计数）、may_switch=True（调用方沿链前进 + switch 短冷却，
        # 复用 add-provider-failover 既有机制，无平行切换路径）。WARNING 告警
        # 与链尾归因标注在调用方 attempt 循环（该作用域有 model / run_id）。
        if error and self.classify_unrecognized_model_error(error):
            return error, False, True
        # add-code-review-concurrency-and-429-resilience（D3）：429 限流是暂时性
        # 配额压力——非瞬态（不进原地退避重试：冷却期内原地重试同一账号只会
        # 继续撞 429，纯烧预算）、may_switch=True（调用方沿链前进 + 限流冷却，
        # 复用 switch 冷却通道）。判定 MUST 先于 4xx 解析与瞬断通道——429 形态
        # 常伴随「exit 1 + 无 result + 诊断行」（瞬断通道 2 会把它误判瞬断进
        # 原地重试）；且 429 不在 PROVIDER_CIRCUIT_4XX 内，天然不进熔断计数。
        if error and self.classify_ratelimit_error(error):
            return error, False, True
        # code-review item ea09a0794248：归因双源回退——文本匹配未命中时消费
        # 异常挂载的结构化 api_error_status / result_text（归因序与
        # _ratelimit_terminal_hit ①文本 ②api_error_status ③result_text 对齐）。
        # 429 仅经 result 事件表达（降噪文本不含 429 字样）时，单靠文本会漏判
        # 为普通失败，按普通失败 sleep 后原地重试同一账号直至 attempt 预算
        # 耗尽。api_error_status 判型与 _ratelimit_terminal_hit._is_429_status
        # 同口径：int 429 / 裸数字字符串 / 含状态码文本；bool 是 int 子类显式
        # 排除。
        _exc_code = None
        _exc_status = getattr(exc, "api_error_status", None)
        if _exc_status is not None and not isinstance(_exc_status, bool):
            if isinstance(_exc_status, str):
                _exc_code = self.parse_api_error_status(_exc_status)
                if _exc_code is None:
                    _digits = _exc_status.strip()
                    _exc_code = int(_digits) if _digits.isdigit() else None
            else:
                _exc_code = _exc_status
        _exc_result_text = getattr(exc, "result_text", "") or ""
        # 拒模型双源回退（与 429 同口径，2026-11-09 事故同批补）：真实拒
        # 模型形态是 HTTP 400/404 正文（只进入 result 事件的 result 字段），
        # 降噪后的 error 只剩 `Exit code: 1`；若不先于 4xx code 解析回退，
        # 会被误判为 4xx 配额/鉴权失败——计熔断、may_switch=False，链永不
        # 前进。unrecognized_model 判定先于 4xx 是本函数既有纪律（单源文本
        # 版见上方「add-impl-selfcheck-model-probe」注释）。
        if _exc_result_text and self.classify_unrecognized_model_error(_exc_result_text):
            return error, False, True
        if _exc_code == 429 or (
                _exc_result_text
                and self.classify_ratelimit_error(_exc_result_text)):
            return error, False, True
        code = self.parse_api_error_status(error)
        # 结构化回退（code-review item ea09a0794248）：降噪文本解析不出状态码
        # 时用异常挂载的 api_error_status 补足（429 已在上方短路，此处只会命中
        # PROVIDER_CIRCUIT_4XX 内的 4xx）。
        if code is None and _exc_code is not None:
            code = _exc_code
        if code is not None and code in PROVIDER_CIRCUIT_4XX:
            # 4xx 熔断计数（fix-stashpop-deadlock：provider-fault-fuse）。
            # 仅对「已分配 provider」且错误文本能解析出 HTTP 4xx 的情况计数（design D4）；
            # 5xx/网络错误不计数（瞬态，走既有 retry）。解析不到 code 视为失败、不计数。
            was_half_open = False
            _circ_st = self.provider_circuits.get(provider_name)
            if _circ_st and _circ_st.get("count", 0) >= PROVIDER_CIRCUIT_THRESHOLD \
                    and _circ_st.get("cooldown_until", 0) > 0 \
                    and _circ_st["cooldown_until"] <= self._now():
                # 半开探针仍 4xx → 重新冷却（design D4），不重复计数。
                was_half_open = True
            self._record_provider_4xx(provider_name, code)
            if was_half_open:
                self._record_provider_probe(provider_name, success=False)
            return error, False, False
        # fix-provider-transient-backoff（D1）：瞬断判定独立于
        # classify_switch_error——降噪后 error 文本可能不含
        # unrecognized_model 字样（D5 已过滤），判定必须依赖原始
        # stderr 信号（异常携带的 stderr_lines / has_result）。
        # resume 死 session（No conversation found）不属网关瞬断，
        # 排除在瞬断判定之外（其处置走下方 session 清理兜底）。
        exc_stderr = exc_stderr or []
        # add-dsh-adapter-integration 4.1：dsh --session-id 采纳失败同属
        # resume 死 session（不属网关瞬断）；adapter duck-typing 判别，
        # claude 通道既有字面判定零改动。判定谓词收敛单点（code-review
        # item 3b795bcc82c7）：_is_resume_dead_session 与 attempt 环共用。
        # 判别 adapter 按 run 取（code-review item 8e8c974197cd）；run_id
        # 为 attempt 形态 id，经谓词内归一化收敛到 base 登记键。
        resume_dead = self._is_resume_dead_session(error, run_id=run_id)
        is_transient = (
            not resume_dead and self.classify_transient_error(
                exc_stderr,
                exc_exit if exc_exit is not None else 1,
                bool(exc_has_result)))
        if is_transient:
            # 瞬断终态/重试共用标记（transient-dispatch-gating D4）：写侧统一
            # 在 error 头部注入 `[provider-transient]`，供 dispatch 读侧识别
            # 与终态 keep_for_reuse 判定（task 3.2 / 4.1）。
            if "[provider-transient]" not in error:
                error = f"[provider-transient] {error}"
            # 全局瞬断错误指纹计数（fix-provider-transient-backoff D4）：
            # 每次瞬断失败记账到全局熔断；达阈值触发全局派发冻结。
            # 指纹源用原始 stderr（降噪后 error 可能丢 unrecognized_model
            # 字样），与 D2 判定同源。attempt 元信息（spec/run_id/provider）
            # 透传记账（evo-transient-storm-alert-context D1，供触发时聚合
            # 注入告警上下文——对指纹归一化免疫）。
            try:
                self.record_transient_break(
                    "\n".join(str(l) for l in exc_stderr) or error,
                    spec=spec_name,
                    run_id=run_id,
                    provider=provider_name,
                )
            except Exception as _break_err:
                self.logger.debug(
                    "agent_runner",
                    f"global transient break 记账失败（不阻断）: {_break_err}",
                )
        return error, is_transient, True  # may_switch：else 分支（provider 在位且 code 非 4xx）

    def _switch_signal_text(self, error, exc) -> str:
        """切链判定用的富信号文本：降噪 error + 结构化 429/拒模型回填。

        2026-11-09 事故（glm 周/月额度耗尽，链上的 deepseek 候选从未被尝试、
        任务整夜阻塞）：429 证据只存在于 run 产物的 result 事件（异常挂载的
        ``api_error_status`` / ``result_text``），而 ``_denoise_stderr`` 之后
        error 只剩 ``claude CLI failed: Exit code: 1``——attempt 循环的切链
        闸门只读 error 文本 → ``classify_switch_error`` 恒 False，链指针不动。
        本方法把结构化字段并入判定文本，供闸门与冷却类型判定共用；error 本身
        保持原样传给下游（不改归因/派发读侧语义）。

        MUST NOT 回填原始 stderr 诊断行：``[claude-code:unrecognized_model]``
        是 CLI 启动期定噪（glm/deepseek 链成功 run 同样在场），裸匹配等价于
        「exit 1 即切链」，会误伤 4xx/鉴权等不切换语义（口径见
        cli-stderr-noise-filtering / error-attribution-denoise）。

        Args:
            error: 降噪后的错误文本（不在本方法内改写）。
            exc: attempt 循环捕获的原始异常（可能挂载 api_error_status /
                result_text；缺省或缺字段时返回 error 原文）。

        Returns:
            判定文本：error + result_text 正文；``api_error_status`` 归一化
            为 429 时追加标准 ``HTTP 429`` 形态（result 事件只给状态码时
            文本分类器仍能命中）。
        """
        parts = [error or ""]
        if exc is not None:
            result_text = getattr(exc, "result_text", "") or ""
            if result_text:
                parts.append(str(result_text))
            status = getattr(exc, "api_error_status", None)
            if status is not None and not isinstance(status, bool):
                code = status
                if isinstance(status, str):
                    code = self.parse_api_error_status(status)
                    if code is None and status.strip().isdigit():
                        code = int(status.strip())
                if code == 429:
                    parts.append("HTTP 429")
        return "\n".join(p for p in parts if p)

    # ── 429 限流终态归因与重派意图登记（add-code-review-concurrency-and-429-resilience D4）──
    def _ratelimit_terminal_hit(self, run_id: str, error: str,
                                          api_error_status=None,
                                          result_text: str = "") -> bool:
        """429 终态归因双源判定（evo-add-code-review-ratelimit-resume 1.1）。

        归因优先级（design 归因双源）：
        ① 异常文本分类（既有单源，``classify_ratelimit_error``）；
        ② result 事件回退——异常挂载的 ``api_error_status``（=429 或可解析为
           429 的文本形态）与 ``result`` 文本（命中限流签名）；
        ③ run jsonl result 事件兜底读取（富归因未挂载的历史调用方路径；
           仅终局一次读取，design Risks：IO 可忽略）。

        任一命中即限流终局。全源未命中（普通失败）False。
        """
        def _is_429_status(value) -> bool:
            # api_error_status 字段的落盘形态：int 429 / 裸数字字符串 "429"
            # （result 事件原样序列化）/ 含状态码的错误文本（"HTTP 429" 族，
            # parse_api_error_status 单源解析）。bool 是 int 子类显式排除。
            if value is None or isinstance(value, bool):
                return False
            if isinstance(value, str):
                code = self.parse_api_error_status(value)
                if code is None:
                    digits = value.strip()
                    code = int(digits) if digits.isdigit() else None
                return code == 429
            return value == 429

        if error and self.classify_ratelimit_error(error):
            return True
        if _is_429_status(api_error_status):
            return True
        if result_text and self.classify_ratelimit_error(result_text):
            return True
        # ③ run jsonl 兜底：取**末个** type=result 事件（多次 result 的 run 以
        # 最终终态为准），api_error_status=429 或 result 文本命中限流签名判 429。
        # result 事件由轮询环原样落盘（dict(last_result)），429 文案就在其中；
        # 无 result 事件（崩溃/强杀）恒 False——回退不伪造归因。
        run_file = self.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
        # code-review item 088031da0670：与 _turn_traffic_active /
        # SessionTracker._extract_session_id 同口径改尾部 64KiB 窗口读取——
        # result 事件由轮询环恒落在文件末行附近，长 run 转录（数十 MB）全量
        # 读入属无谓的内存/IO 尖峰；窗口内取「末个」result 事件语义等价。
        try:
            size = run_file.stat().st_size
            with run_file.open("rb") as f:
                if size > 65536:
                    f.seek(size - 65536)
                raw = f.read().decode("utf-8", "replace")
        except OSError:
            return False
        last_event = None
        for line in raw.splitlines():
            line = line.strip()
            if '"type": "result"' not in line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                # code-review item 39f9902e47f8：与读侧（本文件 result 事件
                # 消费处 entry.get("type") == "result"）同口径复核 type 字段
                # ——转录伪命中行（嵌入代码/JSON 样例/prompt 回显）仅含字面
                # 子串，不复核会顶替真实 result 事件伪造 429 归因。
                if ev.get("type") != "result":
                    continue
                last_event = ev
        if last_event is None:
            return False
        if _is_429_status(last_event.get("api_error_status")):
            return True
        return bool(self.classify_ratelimit_error(
            str(last_event.get("result") or "")))

    def _ratelimit_redispatch_on_terminal(self, run_id: str, error: str,
                                          provider_name: str | None = None,
                                          spec_name: str = "",
                                          api_error_status=None,
                                          result_text: str = "",
                                          chain_len: int | None = None,
                                          failed_candidates=None) -> dict | None:
        """run 终态归因为 429 限流时登记 ``ratelimit_redispatch`` 意图（design D4）。

        分工（design D4）：runner 只负责终态归因与意图登记——
        ① provider 进限流冷却（复用 switch 冷却通道与候选跳过语义，独立常量
        PROVIDER_RATELIMIT_COOLDOWN_SECONDS）：同 run/其它派发的链选择在冷却期
        跳过该候选（不启动 claude、不烧 429）；
        ② run jsonl 标注重派缘由（type=ratelimit_redispatch，含最早冷却到期
        时刻，spec failover-dispatch delta「运行记录 SHALL 标注重派缘由」）。

        意图 dict 经结果信封（CodeReviewResult.ratelimit_redispatch）上交消费
        侧（run_code_review 唯一生产调用方 admin_monitor._worker），由其在冷却
        到期后延迟重投递；重派上限（RATELIMIT_REDISPATCH_MAX=1）与单飞守卫由
        消费侧执行（run 已终态死亡，进程内无人续跑）。本函数对同一 run_id 只
        登记一次（jsonl 幂等：已有标注即不再登记；重派后的 run 是新 run_id，
        由消费侧上限守卫兜底，不会无限重派）。

        返回意图 dict（reason/provider/cooldown_until/cooldown_until_epoch）；
        非 429 / 空错误 / 已登记 → None。

        Args:
            run_id: 终态失败的 run 标识（jsonl 标注落点）。
            error: 终态错误文本（降噪后；分类判定同源 classify_ratelimit_error）。
            provider_name: 本次 run 实际使用的 provider（限流冷却落点；未知时
                跳过冷却记账、意图冷却到期时刻回退常量时长推算）。
            spec_name: 归属 spec（code-review 车道传 "code-review"）。
            api_error_status: 非零退出分支挂异常的 result 事件
                ``api_error_status``（evo-add-code-review-ratelimit-resume 1.1；
                文本分类未命中时的回退源之一，run_code_review 传入）。
            result_text: 非零退出分支挂异常的 result 事件 ``result`` 文本（同
                上；命中限流签名即判 429）。
            chain_len: 候选环链长（add-maintenance-lane-provider-failover R6：
                终端 429 归因携带链信息；空链单发/挂载缺失时 None → 意图省略
                该键，读侧向后兼容）。
            failed_candidates: 候选环失败候选清单（同上；None → 省略）。
        """
        # evo-add-code-review-ratelimit-resume 1.1：归因双源——文本分类未命中
        # 时回退 result 事件（富归因参数 → run jsonl 兜底）判 429。
        if not self._ratelimit_terminal_hit(
                run_id, error, api_error_status=api_error_status,
                result_text=result_text):
            return None
        from core.agent_runner.provider_circuit import PROVIDER_RATELIMIT_COOLDOWN_SECONDS as _RL_CD

        run_file = self.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
        # 幂等：同 run 已登记过即不再登记（重派后的 run 是新 run_id，消费侧
        # 上限守卫兜底——这里防的是同 run 重复登记刷屏）。
        try:
            if run_file.exists():
                # errors="replace" 与 _ratelimit_terminal_hit 同口径
                #（code-review item 7bb22dff92e9）：run jsonl 由多线程追加，
                # 极端场景下被截断的多字节序列会令严格解码抛
                # UnicodeDecodeError（ValueError 族，不被下方 except 捕获），
                # 沿 code-review 车道调用链上抛打断意图登记——本函数设计意图
                # 是所有失败仅丢留痕不阻断。
                # code-review item 088031da0670：幂等标注行由本函数 append、
                # 恒在文件尾部，尾部 64KiB 窗口读取（与 _ratelimit_terminal_hit
                # / _turn_traffic_active 同口径）语义等价，免去长 run 全量重读。
                size = run_file.stat().st_size
                with run_file.open("rb") as f:
                    if size > 65536:
                        f.seek(size - 65536)
                    tail = f.read().decode("utf-8", "replace")
                for line in tail.splitlines():
                    if '"type": "ratelimit_redispatch"' not in line:
                        continue
                    # 子串预筛命中后复核 JSON type（code-review item
                    # 4abf03800e3a，与 _ratelimit_terminal_hit 的 39f9902e47f8
                    # 同口径）：嵌入代码/JSON 样例/prompt 回显的伪命中行不得
                    # 顶替真实事件——解析失败或 type 不符继续扫描后续行，防
                    # 真实 429 的重投递意图被误判「已登记」而丢失。
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    # 同 type 双写入端字段过滤（code-review item
                    # 49a079d225f9）：run_code_review 对 redispatch_of 非空的
                    # 启动写任务 5.2 审计注记（仅 run_id/spec/redispatch_of/
                    # reason），而本函数落盘的意图事件恒带 cooldown_until/
                    # cooldown_until_epoch/max_redispatches——只认后者为
                    # 「已登记」。否则 writeoff 锚续审/stall 重派 run 真因
                    # 429 快速失败时，头部启动注记必落 64KiB 尾窗，真实 429
                    # 的意图登记与 provider 限流冷却被静默吞掉（消费侧
                    # admin_monitor 只读结果信封意图、无 run 文件侧回退）。
                    if (isinstance(ev, dict)
                            and ev.get("type") == "ratelimit_redispatch"
                            and "cooldown_until_epoch" in ev
                            and "max_redispatches" in ev):
                        return None
        except OSError:
            pass
        now = time.time()
        cooldown_until = 0.0
        if provider_name:
            try:
                cooldown_until = self.switch_cooldown_until(provider_name)
            except Exception:  # noqa: BLE001 — 冷却查询失败回退常量推算
                cooldown_until = 0.0
        # 时钟口径统一：switch_cooldown_until 返回的是 monotonic 时刻而非
        # epoch 秒，不得与 epoch now 直接比较/格式化。在效冷却按剩余单调差值
        # 换算成 epoch 截止；无冷却/已到期/查询失败（返回 0）回退常量时长
        # 推算——与原回退值同口径，延迟语义不变。
        _mono_now = self._now()
        if cooldown_until > _mono_now:
            cooldown_until = now + (cooldown_until - _mono_now)
        else:
            cooldown_until = now + _RL_CD
        # ① provider 进限流冷却（复用 switch 冷却通道与候选跳过语义；时长用
        # 独立常量——spec 限流冷却通道，design D3）。
        if provider_name:
            try:
                self._record_switch_cooldown(
                    provider_name, cooldown_seconds=_RL_CD)
            except Exception:  # noqa: BLE001 — 冷却记账失败不阻断意图登记
                pass
        # ② run jsonl 标注重派缘由（冷却到期时刻双格式：iso 供人读、epoch 供
        # 消费侧算延迟；写失败仅丢留痕，不阻断意图上交）。链信息（chain_len/
        # 失败候选）additive 携带（add-maintenance-lane-provider-failover R6：
        # 重派消费复跑按当时冷却重新解析链，意图留痕供终态归因与诊断）。
        intent_event: dict = {
            "type": "ratelimit_redispatch",
            "run_id": run_id,
            "spec": spec_name,
            "provider": provider_name,
            "reason": "429 ratelimit",
            "cooldown_until": from_epoch(cooldown_until).isoformat(),
            "cooldown_until_epoch": cooldown_until,
            "max_redispatches": RATELIMIT_REDISPATCH_MAX,
        }
        if chain_len is not None:
            intent_event["chain_len"] = chain_len
        if failed_candidates is not None:
            intent_event["failed_candidates"] = failed_candidates
        try:
            append_run_line(run_file, intent_event)
        except OSError:
            pass
        self.logger.info(
            "agent_runner",
            f"Ratelimit redispatch intent registered (add-code-review-"
            f"concurrency-and-429-resilience) — run={run_id} spec={spec_name!r} "
            f"provider={provider_name!r} cooldown_until="
            f"{from_epoch(cooldown_until).isoformat()}"
            + (f" chain_len={chain_len} 失败候选={failed_candidates}"
               if chain_len is not None else ""),
        )
        intent = {
            "reason": "429 ratelimit",
            "provider": provider_name,
            "run_id": run_id,
            "cooldown_until": from_epoch(cooldown_until).isoformat(),
            "cooldown_until_epoch": cooldown_until,
            "max_redispatches": RATELIMIT_REDISPATCH_MAX,
        }
        if chain_len is not None:
            intent["chain_len"] = chain_len
        if failed_candidates is not None:
            intent["failed_candidates"] = failed_candidates
        return intent

    # ── R6 子步 2: 瞬断原地退避重试（等价搬移，D1 R6 表，Task 5.1）──────
    # 仅处理「is_transient 且原地预算未耗尽」时的瞬断重试段：写 transient_retry
    # / superseded 事件留痕、锚点 B WIP 提交、按退避序列 sleep、退避后让位复查。
    # 跨边界控制流（continue 回 while 顶部 / return 让位）经返回值驱动，调用者
    # MUST 据此决策（D2）：
    #   - yielded 非 None → 调用者 MUST return yielded（让位语义化失败）
    #   - do_retry=True   → 调用者 MUST continue（回到 while 顶部重跑同一 attempt）
    #   - 否则（非瞬断或预算耗尽）→ 调用者继续走现行 switch 冷却逻辑
    # 模块级名（append_run_line / datetime / timezone / time / RETRY_YIELDED_...
    # AgentRunResult）均保持从 runner.py 模块全局访问（D7 patch 缝隙）。
    # ── code-review item 1775ec625193：原地重试落盘退避样板单点化 ────────
    # _maybe_in_place_retry（provider 瞬断）与 _handle_artifact_gate_retry
    # （artifact-gate）原各自内联同一序列：transient_retry 事件落盘 +
    # superseded 终态补写 + WARNING 日志 + 锚点 B WIP 提交 + time.sleep
    # (backoff) + _should_give_up_before_retry / _parallel_plan_marker_
    # discarded 双让位复查。两份逐字近似副本历史上已漂移（gate 通道事件带
    # reason/error 字段而 provider 通道未同步），收敛为单点后差异点全部
    # 参数化（事件附加字段 / 日志文案三段 / 通道标签），落盘与让位处置行为
    # 与两通道原实现逐字等价（与 _yielded_in_place_retry_result 收敛方向
    # 一致）。
    def _in_place_retry_backoff_yield(
            self, spec_name: str, agent_type: str, run_id: str,
            attempt: int, attempt_run_id: str, sub_run_id: str,
            provider_name, model, wt_path,
            transient_retries: int, transient_budget: list,
            start_time: float, turns: int, usage_info: dict,
            retry_channel: str, log_prefix: str, log_scope: str,
            design_tag: str, retry_event_extra: dict,
            superseded_event_extra: dict,
            latency: dict | None = None) -> tuple:
        """原地重试共用内核：transient_retry + superseded 落盘 + 锚点 B WIP
        + sleep(backoff) + 双让位复查（两通道差异点经参数注入）。

        - retry_channel：让位结果构造的通道标签（进 warning 日志前缀）；
        - log_prefix / log_scope / design_tag：退避 WARNING 日志三段式文案
          （f"{prefix} for '{spec}' (attempt {n}, {scope}) — in-place retry
          {i}/{total} after {backoff}s backoff ({tag})"）；
        - retry_event_extra / superseded_event_extra：两事件各自附加字段
          （provider 通道为空 dict；gate 通道带门禁归因 reason / error，
          截断口径见 _GATE_ERROR_TRUNCATE）。

        返回三元组 (transient_retries, yielded, do_retry)：
        - yielded 非 None → 调用者 MUST return yielded（重派前复查命中让位）
        - do_retry=True   → 调用者 MUST continue（回到子循环顶部重跑同一 attempt）
        """
        backoff = transient_budget[transient_retries]
        transient_retries += 1
        # 留痕写失败不改变重试决策（code-review item 449ab5cb953f：对齐
        # _planner_throttle_acquire/_ratelimit_redispatch_on_terminal 口径）
        try:
            append_run_line(
                self.project_root / ".fenix" / "runs"
                / f"{sub_run_id}.jsonl", {
                    "type": "transient_retry",
                    "spec": spec_name,
                    "provider": provider_name,
                    "backoff_seconds": backoff,
                    "retry_number": transient_retries,
                    **retry_event_extra,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"transient_retry 留痕写入失败（不阻断退避重试）: {e}",
            )
        # fix-retry-orphan-active-runs D1：superseded 终态补写——本文件末行
        # 恒为终态，恢复「终态后置」不变量。写侧紧跟 transient_retry = 本文件
        # 终态，重试在新 sub_run_id 文件继续（见 _execute_agent_inner 原地
        # 重试子循环 while 顶部 sub_run_id 换新注释处交叉引用）；daemon 退避
        # 窗口内死亡由 interrupted 补写接续（末行仍终态）。
        try:
            append_run_line(
                self.project_root / ".fenix" / "runs"
                / f"{sub_run_id}.jsonl", {
                    "type": "superseded",
                    "spec": spec_name,
                    "provider": provider_name,
                    **superseded_event_extra,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"superseded 留痕写入失败（不阻断退避重试）: {e}",
            )
        self.logger.warning(
            "agent_runner",
            f"{log_prefix} for '{spec_name}' (attempt {attempt}, "
            f"{log_scope}) — in-place retry "
            f"{transient_retries}/{len(transient_budget)} "
            f"after {backoff}s backoff ({design_tag})",
        )
        # 锚点 B（add-impl-wip-checkpoint D3）：transient_retry
        # 记录写后、sleep 前的静默窗口 WIP 提交——即便 daemon 在
        # 退避窗口内死亡，分支上已有可恢复提交（无载体则跳过）。
        self._wip_checkpoint_before_backoff(spec_name, wt_path)
        time.sleep(backoff)
        # fix-verdict-dedup-resynthesis D4：退避期间 spec 可能被
        # 人工/其它链路接管（status 迁出预期态/frozen/hold）——重派前复查，
        # 命中即让位（返回语义化失败，不再产生新的 transient_retry 重派，
        # 19:48 事故 $4.77 白烧根因）。gate 通道让位分支 MUST NOT 追加
        # gate-blocked——弃置原因是「spec 已被接管」而非门禁判定，本文件
        # 终态已由上方 superseded（带 error）承担（_append_gate_blocked
        # docstring 同款约束）。
        if self._should_give_up_before_retry(
                spec_name, agent_type, check_lock=False):
            return transient_retries, self._yielded_in_place_retry_result(
                spec_name, agent_type, run_id, attempt_run_id,
                provider_name, model, start_time, turns, usage_info,
                retry_channel=retry_channel,
                yields_reason="spec 已被接管",
                error_reason="spec 已被接管（status 迁出预期态或 frozen/hold）",
                design_ref="fix-verdict-dedup-resynthesis D4",
                latency=latency,
            ), False
        # evo-add-run-stop-loss 1.2（B）：planner-plan 增查并行出题标记——
        # discarded（产物隔离/转串行收尾伴生写入）即放弃重派（本次事故的
        # 复活正是产物硬门通道）；在途（dispatched）或无标记（未注入/读取
        # 失败）不命中，重试照常。
        if self._parallel_plan_marker_discarded(spec_name, agent_type):
            return transient_retries, self._yielded_in_place_retry_result(
                spec_name, agent_type, run_id, attempt_run_id,
                provider_name, model, start_time, turns, usage_info,
                retry_channel=retry_channel,
                yields_reason="并行出题标记已 discarded（产物已隔离/转串行）",
                error_reason="并行出题标记已 discarded（产物已隔离/转串行出题）",
                design_ref="evo-add-run-stop-loss 1.2",
                latency=latency,
            ), False
        return transient_retries, None, True

    def _maybe_in_place_retry(self, spec_name: str, agent_type: str, run_id: str,
                              attempt: int, attempt_run_id: str, sub_run_id: str,
                              provider_name, model, wt_path, is_transient: bool,
                              transient_retries: int, transient_budget: list,
                              start_time: float, turns: int, usage_info: dict,
                              latency: dict | None = None) -> tuple:
        """瞬断原地退避重试决策（等价搬移自 R6 的 `if (is_transient ...)` 段）。

        返回三元组 (transient_retries, yielded, do_retry)：
        - yielded 非 None → 调用者 MUST return yielded（重派前复查命中让位）
        - do_retry=True → 调用者 MUST continue（原地重试，新 sub_run_id）
        - 否则 → 非瞬断或预算耗尽，调用者走现行 switch 冷却逻辑。
        """
        if not (is_transient and transient_retries < len(transient_budget)):
            return transient_retries, None, False
        # 原地退避重试：写 transient_retry 事件留痕，按退避序列
        # 下一档 sleep，然后 while 循环顶部以同 provider 重跑该
        # attempt（不递增 attempt、不触发 switch 冷却、不改 chain_cursor）。
        # 落盘/WIP/sleep/双让位复查序列与 gate 通道共用内核
        #（code-review item 1775ec625193）；本通道事件无附加字段。
        return self._in_place_retry_backoff_yield(
            spec_name=spec_name, agent_type=agent_type, run_id=run_id,
            attempt=attempt, attempt_run_id=attempt_run_id,
            sub_run_id=sub_run_id, provider_name=provider_name,
            model=model, wt_path=wt_path,
            transient_retries=transient_retries,
            transient_budget=transient_budget,
            start_time=start_time, turns=turns, usage_info=usage_info,
            retry_channel="Provider-transient retry",
            log_prefix="Transient error",
            log_scope=f"provider {provider_name}",
            design_tag="fix-provider-transient-backoff",
            retry_event_extra={}, superseded_event_extra={},
            latency=latency,
        )

    def _append_gate_blocked(self, *, sub_run_id: str, spec_name: str,
                             provider_name, error: str, reason: str,
                             agent_type: str) -> None:
        """追加门禁终态事件 ``gate-blocked``（add-timeline-gate-failure-display D2）。

        调用时机 = 门禁失败**终止当前 attempt 产物文件**的两条分支（结构类原地
        预算耗尽 / 任务完成度类 `[task-gate]`）。写入即追加，故为文件末行——维持
        框架「终态后置」不变量（该文件此后无任何写入者：attempt 终止，重试在新
        sub_run_id 文件继续）。

        ``reason`` 按分支取值（`artifact_gate` / `task_gate`），MUST NOT 一律填
        同一个值——读侧/时间轴据它区分门类。**退避后让位分支 MUST NOT 调用本
        方法**：该分支弃置原因是「spec 已被接管」而非门禁判定，其终态已由
        ``superseded``（带 error）承担；再追加会把「被接管」误标成「门禁拒绝」，
        且同一次失败在时间轴上出现两个失败节点。

        ``provider`` 写 ``provider_name or ""``：provider 为 None（配置缺失/
        链耗尽）时仍可序列化，下游解析不因 null 异常。
        """
        # 留痕写失败不改变门禁终态处置（code-review item 449ab5cb953f：
        # 对齐 _planner_throttle_acquire/_ratelimit_redispatch_on_terminal 口径）
        try:
            append_run_line(
                self.project_root / ".fenix" / "runs" / f"{sub_run_id}.jsonl", {
                    "type": "gate-blocked",
                    "spec": spec_name,
                    "provider": provider_name or "",
                    "reason": reason,
                    "error": error[:_GATE_ERROR_TRUNCATE],
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"gate-blocked 留痕写入失败（不阻断门禁终态处置）: {e}",
            )
        self.logger.warning(
            "agent_runner",
            f"Artifact gate for '{spec_name}' ({agent_type}) terminal: "
            f"gate-blocked (reason={reason}) for {sub_run_id}",
        )

    # ── code-review item b17006b33827：退避后让位收口单点化 ─────────────
    # 两条原地重试通道（_maybe_in_place_retry / _handle_artifact_gate_retry）
    # 在 sleep(backoff) 之后的让位处置——「_should_give_up_before_retry 接管
    # 让位」与「_parallel_plan_marker_discarded 让位」——原本各自内联一份完整
    # 样板（warning 日志 + _log_run_metrics + RETRY_YIELDED_ERROR_PREFIX 结果
    # 构造逐字重复，共四份），单改一处极易漂移。收敛为单点后调用点只传通道
    # 标签与让位原因文案，日志文案、metrics 记账与结果构造保持逐字等价。
    def _yielded_in_place_retry_result(
            self, spec_name: str, agent_type: str, run_id: str,
            attempt_run_id: str, provider_name, model, start_time: float,
            turns: int, usage_info: dict, retry_channel: str,
            yields_reason: str, error_reason: str, design_ref: str,
            latency: dict | None = None):
        """构造退避后让位的语义化失败结果（含 warning 日志与 run metrics 记账）。

        - retry_channel：调用通道标签（"Provider-transient retry" /
          "Artifact-gate retry"），进 warning 日志前缀；
        - yields_reason：让位原因（进日志）；
        - error_reason：让位原因完整表述（带 RETRY_YIELDED_ERROR_PREFIX 进
          AgentRunResult.error）；
        - design_ref：处置依据设计编号，日志与 error 共用。
        """
        self.logger.warning(
            "agent_runner",
            f"{retry_channel} for '{spec_name}' "
            f"({agent_type}) yields: {yields_reason}"
            f"，放弃重派（{design_ref}）",
        )
        self._log_run_metrics(
            run_id=run_id, spec_name=spec_name,
            agent_type=agent_type,
            duration_seconds=time.time() - start_time,
            turns=turns, usage_info=usage_info,
            terminal="failure", provider=provider_name,
            model=model,
            latency=_metrics_latency(latency),
        )
        return AgentRunResult(
            attempt_run_id, spec_name, agent_type,
            success=False,
            duration_seconds=time.time() - start_time,
            error=(
                f"{RETRY_YIELDED_ERROR_PREFIX} {error_reason}"
                f"，重试让位（{design_ref}）"),
            provider_used=provider_name, model_used=model,
        )

    # ── R5: except 产物门（等价搬移，D1 R5 表，Task 5.3）────────────
    # add-judge-artifact-gate D1：exit 0 但产物缺失/为空/非法 JSON → 按瞬态
    # 失败走既有原地退避重试（fix-provider-transient-backoff 通道原样复用，
    # 不新增重试机制；不消耗 validate_report 的「裁决重试一次」预算）。
    # run 已完整执行（exit 0），不计数秒挂；usage 保留 _run_agent 实测值
    # （区别于早期抛错按 0 计）。跨边界控制流（return 让位 / continue 重试 /
    # break 预算耗尽）经返回值驱动，调用者 MUST 据此决策（D2）。
    # 模块级名（classify_and_enrich_artifact_error / append_run_line /
    # datetime / timezone / time / RETRY_YIELDED_ERROR_PREFIX /
    # AgentRunResult）均保持从 runner.py 模块全局访问（D7 patch 缝隙）。
    def _handle_artifact_gate_retry(self, e, spec_name: str, agent_type: str,
                                    run_id: str, attempt: int,
                                    attempt_run_id: str, sub_run_id: str,
                                    provider_name, model, wt_path,
                                    transient_retries: int,
                                    transient_budget: list,
                                    start_time: float, turns: int,
                                    usage_info: dict,
                                    latency: dict | None = None) -> tuple:
        """except AgentArtifactGateError 处置（等价搬移自 R5 段）。

        返回五元组 (error, transient_retries, yielded_result, do_continue,
        do_break)：
        - yielded_result 非 None → 调用者 MUST return yielded_result（让位）
        - do_continue=True → 调用者 MUST continue（原地重试）
        - do_break=True → 调用者 MUST break（原地预算耗尽，attempt 层继续重试）

        add-timeline-gate-failure-display D1/D2：本方法在终止当前 attempt 文件的
        两条 do_break 分支（结构类原地预算耗尽 / 任务完成度类）写入 ``gate-blocked``
        终态事件（末行，带截断后的 error 与分支归因 reason），并在原地重试分支的
        ``transient_retry`` / ``superseded`` payload 里带上同一 error 文案；让位
        分支不写 ``gate-blocked``（详见 ``_append_gate_blocked``）。
        """
        error = str(e)
        self.logger.warning(
            "agent_runner",
            f"Artifact gate failed for '{spec_name}' ({agent_type}): {error}",
        )
        # evo-sigterm-source-tracking-cooldown：产物硬门失败停止全局瞬断**指纹**
        # 记账（对齐 runner.py [terminal-no-commit] carve-out 先例——产物硬门失败
        # 是「格式回退/忘提交/未收工」类而非网关瞬断，不入瞬断指纹通道）。两类
        # 按各自既有契约隔离，MUST NOT 混为一谈：
        # - 任务完成度类（[task-gate] 前缀，result_gate.py:559-716）：MUST NOT
        #   注入 [provider-transient] 标签、MUST NOT 记全局瞬断指纹、MUST NOT
        #   消耗原地瞬态退避预算——重试由既有 gate 降级语义
        #   （TASK_GATE_DEGRADE_THRESHOLD=2）与 attempt 层重试承担；
        # - 结构类（文件缺失/为空/非法 JSON/顶层非对象/status 白名单外，无前缀）：
        #   保留既有原地退避重试与 [provider-transient] 标签（test_agent_runner_
        #   gate.py 契约），仅新增结构类机械归因标签 + 停止全局瞬断指纹记账。
        is_task_gate = error.startswith("[task-gate]")
        is_terminal_nocommit = error.startswith("[terminal-no-commit]")
        if not is_task_gate:
            if "[provider-transient]" not in error:
                error = f"[provider-transient] {error}"
        if not is_task_gate and not is_terminal_nocommit:
            # 结构类机械归因标签（供读侧与任务完成度类区分）
            error = f"[artifact-structural] {error}"
        # fix-impl-resultfile-contract-gap 4.2：结果文件缺失归因——
        # 复用终态机械特征区分「格式回退截断」/「未收工即停」（只改
        # 局部变量 error；产物硬门失败不入全局瞬断指纹通道——见上方
        # evo-sigterm 口径，error 仅作终态归因与 transient_retry/
        # superseded 事件载荷，归因文案不另受指纹源约束）。
        if agent_type in ("implementer", "fast-track"):
            error = classify_and_enrich_artifact_error(
                self, error, agent_type, sub_run_id)
        # 任务完成度类：不进原地瞬态退避预算 → 退出 while，attempt 层继续重试
        #（不消耗 transient_budget；重试由 gate 降级与 attempt 层承担）。
        # add-timeline-gate-failure-display D2：终止本 attempt 文件前追加门禁
        # 终态——reason 按分支取 task_gate（任务完成度门），MUST NOT 写
        # artifact_gate（那是产物结构门的归因，混用会让读侧无法区分门类）。
        if is_task_gate:
            self._append_gate_blocked(
                sub_run_id=sub_run_id, spec_name=spec_name,
                provider_name=provider_name, error=error,
                reason="task_gate", agent_type=agent_type,
            )
            return error, transient_retries, None, False, True
        # evo-add-judge-result-predispatch-rename 1.2：陈旧残留重试前清理——
        # 2026-10-05 potplayer-base 事故第二缺口：硬门命中「结果文件早于本轮
        # 启动（陈旧残留）」后整体重跑路径不清理陈旧文件，最坏烧光全部原地
        # 重试预算（每次都是整轮 $1 级重跑，同一文件反复命中）。此处进入原地
        # 重试/预算耗尽回退 attempt 层之前同步改名（失败退化删除），使再败
        # 归因退化为「结果文件缺失」。作用域收敛（2026-10-06 评审修补）：该
        # 通道全 agent_type 通用（implementer/fast-track/spec-review/planner-plan
        # 均流经），改名/删除仅当 agent_type=="planner-judge" 且路径经
        # planner_result_path 重建（_archive_prev_judge_result 内单一实现，
        # 不从 error 归因文案解析路径）；跨 spec 共享根文件
        # .fenix/.fenix-run-result.json 及其他 agent_type 产物不受影响。
        # 「陈旧」判定复用 result_gate 侧共享常量（消费方按同一常量判定的
        # 既有约定），不新写字面量。
        if agent_type == "planner-judge" and _ARTIFACT_ERR_STALE in error:
            self._archive_prev_judge_result(spec_name, fallback_unlink=True)
        if transient_retries >= len(transient_budget):
            # 原地预算耗尽 → 退出 while，attempt 层继续重试。
            # add-timeline-gate-failure-display D2：同理追加门禁终态（结构类 →
            # reason=artifact_gate）。缺此步该文件末行仍是 CLI 的 result
            # （is_error:false），classify_run 会把门禁拒绝判成 done（绿点误导）。
            self._append_gate_blocked(
                sub_run_id=sub_run_id, spec_name=spec_name,
                provider_name=provider_name, error=error,
                reason="artifact_gate", agent_type=agent_type,
            )
            return error, transient_retries, None, False, True
        # 原地退避重试：落盘/WIP/sleep/双让位复查与 provider 瞬断通道共用
        # 内核（code-review item 1775ec625193）。差异点经参数注入：事件带
        # 门禁归因 reason/error 附加字段（add-timeline-gate-failure-display
        # D1：本文件被弃置后读侧只能从事件取原因，归因 MUST 一并带上，
        # 截断口径见 _GATE_ERROR_TRUNCATE），日志文案与通道标签取 gate 值。
        _gate_error_trunc = error[:_GATE_ERROR_TRUNCATE]
        transient_retries, _gate_yielded, _gate_retry = (
            self._in_place_retry_backoff_yield(
                spec_name=spec_name, agent_type=agent_type, run_id=run_id,
                attempt=attempt, attempt_run_id=attempt_run_id,
                sub_run_id=sub_run_id, provider_name=provider_name,
                model=model, wt_path=wt_path,
                transient_retries=transient_retries,
                transient_budget=transient_budget,
                start_time=start_time, turns=turns, usage_info=usage_info,
                retry_channel="Artifact-gate retry",
                log_prefix="Artifact gate",
                log_scope=agent_type,
                design_tag="add-judge-artifact-gate",
                retry_event_extra={
                    "reason": "artifact_gate",
                    "error": _gate_error_trunc,
                },
                superseded_event_extra={"error": _gate_error_trunc},
                latency=latency,
            ))
        return error, transient_retries, _gate_yielded, _gate_retry, False

    # ── R1: attempt 顶守卫（等价搬移，D1 R1 表，部分可提取）──────────
    # frozen 终止 / 取消旗标（worktree 三型处置）。写回变量（cancel_reason /
    # kept_wt_path / wt_path）经 _AttemptState 回写，调用者 MUST 在返回后
    # 同步局部变量。返回 AgentRunResult（早退终态）或 None（继续执行）。
    def _attempt_top_guards(self, spec_name: str, agent_type: str, run_id: str,
                            attempt: int, max_retries: int, start_time: float,
                            turns: int, usage_info: dict,
                            st: _AttemptState, handed_off: set,
                            latency: dict | None = None):
        """attempt 顶部守卫（等价搬移自 _execute_agent_inner R1）。

        frozen 命中 → 终止重试链返回 frozen 失败结果；取消旗标命中 → worktree
        三型处置（fast-track keep / repair keep / 其余 cleanup）后返回 cancelled
        失败结果。均不进入下一 attempt。写回变量经 st：调用者 MUST 在返回后
        同步局部变量 cancel_reason / kept_wt_path / wt_path。
        """
        # lifecycle-hygiene 4.1：每轮 attempt 启动前统一检查 spec 结构化 frozen
        # 字段——frozen 为真立即终止重试链（不派发 attempt、不创建 worktree），
        # run 以失败收场保留错误记录。覆盖 judge failover 换网关重试等全部重试
        # 路径，不止 worktree 失败路径；未冻结行为零变化。
        if self._spec_is_frozen(spec_name):
            self.logger.warning(
                "agent_runner",
                f"spec '{spec_name}' frozen — 终止 {agent_type} 自动重试链"
                f"（attempt {attempt}/{max_retries}），不派发 attempt",
            )
            # fix-observability-gaps 1.1：frozen 早夭也是终态，写指标（unobserved）
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=time.time() - start_time, turns=turns,
                usage_info=usage_info, terminal="frozen",
                provider=st.provider_name, model=st.model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=time.time() - start_time,
                error=(f"{FROZEN_TERMINATED_ERROR_PREFIX} — auto-retry terminated "
                       f"(attempt {attempt}/{max_retries})"),
                frozen_terminated=True,
                provider_used=st.provider_name, model_used=st.model,
            )
        # add-run-cancel D3：attempt 循环顶部检查取消旗标（与 frozen 检查同
        # 位置，覆盖 attempt 间隙/准备阶段）——命中立即返回，不派发后续
        # attempt、不创建本 attempt 的 worktree；残留 worktree 按终态失败
        # 同语义清理。
        if self._cancel_is_requested(run_id):
            # 取键归一化（code-review item 1e67deafae83）：对齐 run_planner
            # 排队取消收口（item 22156e558ea2）/ _planner_throttle_acquire
            # （item e2bc9f6456fe）既有口径，旗标判定与 meta 取值收敛到同一
            # base 键，防未来调用方传带 -a/-r 后缀 id 时 reason 静默退化空串。
            meta = self._cancel_meta.get(self._normalize_run_id(run_id), {})
            st.cancel_reason = meta.get("reason", "")
            self.logger.warning(
                "agent_runner",
                f"run '{run_id}' 取消旗标命中，终止 {agent_type} 重试链"
                f"（attempt {attempt}/{max_retries}），不派发 attempt",
            )
            if st.wt_path is not None:
                self._v2_stop_for_worktree(st.wt_path)
                if agent_type == "fast-track":
                    self.worktree_manager.keep_for_reuse(
                        spec_name, st.wt_path, agent_type=agent_type)
                    st.kept_wt_path = st.wt_path
                    # 取消 keep：目录+分支有意保留供下轮复用，不参与终态收割
                    handed_off.add(st.wt_path)
                elif agent_type == "repair":
                    # 终态失败保留现场：dispatch 层负责回收（fallback 清理）
                    st.kept_wt_path = st.wt_path
                    handed_off.add(st.wt_path)
                else:
                    # 取消收口前保全未提交现场（code-review item e5236f4e1d6d，
                    # 对齐轮询环取消收口 add-run-cancel-wip-checkpoint 1.2）：
                    # 失败重试路径的 worktree 通常留有上一轮未提交改动，直接
                    # cleanup 会静默销毁；助手自带 exclude_main_tree=True
                    # （无载体/主树车道自动跳过），失败仅 WARNING 降级。
                    self._wip_checkpoint_on_forced_kill(
                        spec_name, st.wt_path, anchor=ANCHOR_CANCEL)
                    self.worktree_manager.cleanup(st.wt_path, success=False)
            self._cancel_clear(run_id)
            # fix-observability-gaps 1.1：attempt 顶部取消也是终态，写指标
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=time.time() - start_time, turns=turns,
                usage_info=usage_info, terminal="cancelled",
                provider=st.provider_name, model=st.model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=time.time() - start_time,
                error=(CANCELLED_BY_ADMIN_ERROR_PREFIX
                       + (f": {st.cancel_reason}" if st.cancel_reason else "")),
                cancelled=True,
                provider_used=st.provider_name, model_used=st.model,
                worktree_path=st.kept_wt_path,
                worktree_kept=st.kept_wt_path is not None,
            )
        # code-review item 822a68a98e80：attempt 间重派前复查人工接管态——
        # 上一个 attempt 失败后的 sleep(10)/create 退避窗口内，spec 可能被
        # admin 接管（status 迁出预期态 / _cancelled_hold）。该复查原只覆盖
        # 原地退避（_maybe_in_place_retry）与 create 失败探针两条路径；attempt
        # 间重派复用既有 worktree、不触达 create 探针，会把接管后的 spec 照派
        # 白烧 token。此处使 attempt 间重派与原地退避共用同一接管复查口径
        #（fix-verdict-dedup-resynthesis D4「退避结束的重派必须让位」）。
        # check_lock=False：attempt ≥2 时锁由本 run 自持（worktree 复用路径），
        # has_active_lock 会把自家锁判成并行 run 而令全部多 attempt run 误让位，
        # 故与原地退避同口径只判「人工接管」态；attempt 1 不复查，保持既有
        # 派发语义。
        if attempt > 1 and self._should_give_up_before_retry(
                spec_name, agent_type, check_lock=False):
            self.logger.warning(
                "agent_runner",
                f"{agent_type} retry for '{spec_name}' yields: spec 已被接管"
                f"（status 迁出预期态或 frozen/hold），"
                f"attempt 间重派让位（fix-verdict-dedup-resynthesis D4）",
            )
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=time.time() - start_time, turns=turns,
                usage_info=usage_info, terminal="failure",
                provider=st.provider_name, model=st.model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=time.time() - start_time,
                error=(f"{RETRY_YIELDED_ERROR_PREFIX} spec 已被接管"
                       f"（status 迁出预期态或 frozen/hold），"
                       f"attempt 间重派让位"),
                provider_used=st.provider_name, model_used=st.model,
            )
        return None

    def _git_status_porcelain(self, wt_path: Path) -> list:
        """worktree dirty 取证（git status --porcelain，成功终态收割用）。

        取证失败（git 超时/缺失等 OSError/SubprocessError）fail-open 返回空
        列表：取证环节绝不吞掉已到手的成功终态（与 _worktree_path_valid /
        _check_terminal_no_commit_gate 对同类 git 调用的 fail-open 口径一致）。
        """
        try:
            _st = subprocess.run(
                ["git", "-C", str(wt_path), "status", "--porcelain"],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if _st.returncode != 0:
            return []
        return [l for l in _st.stdout.splitlines() if l.strip()]

    # ── R7: 成功终态（等价搬移，D1 R7 表）─────────────────────────────
    # 半开探针闭合 / wt_dirty 取证 / worktree 分型 / token 入账。
    # 终态零提交门不在此处（except 作用域之外不可达重试通道），已上移至
    # _execute_agent_inner 的 while 循环 try 体内。
    # 纯终态收割：无跨边界 continue/break（attempt 循环直接 return），可提取。
    # ── dsh 会话归档投递（add-dsh-session-title-archive 3.3）────────────
    # run 终态外口把 _run_agent 登记的 session_id 投递给归档器（design D2：
    # 子进程 helper，daemon 零协议面）。整段 fail-safe：投递是纯卫生侧车，
    # 任何异常 WARN 留痕，MUST NOT 影响 run 终态指标行、门禁与主链路。

    def _register_dsh_session_id(self, run_id: str, session_id: str | None) -> None:
        """终态 session_id 逐 attempt 登记（键归一 base run_id）。

        fix-dsh-tidy-attempt-sessions：同一 run 的多次 attempt（``-a<n>``/
        ``-r<n>`` 重试）各 spawn 独立 dsh 会话，登记值收敛为**列表追加**——
        此前内联纯赋值逐 attempt 覆盖，终态只剩末次 attempt 的会话可归档，
        前序会话漏归档、堆积 web 未分组。同 id 幂等（resume 重放同会话不
        重复）；None 尝试不擦除既有捕获（前序 id 仍可归档）；首个 attempt
        即 None → None 哨兵（消费侧 WARN 面，区别于键不在 = run 从未
        spawn）。登记纯观测，MUST NOT 影响任何终态语义。
        """
        registry = self.__dict__.setdefault("_run_dsh_session_id", {})
        key = self._normalize_run_id(str(run_id))
        if not session_id:
            if key not in registry:
                registry[key] = None
            return
        current = registry.get(key)
        if isinstance(current, list):
            if session_id not in current:
                current.append(session_id)
        elif isinstance(current, str):
            # 旧 str 形态防御（跨版本进程内存态）：并入列表不丢前序 id。
            registry[key] = [current] if current == session_id else [current, session_id]
        else:
            # 键不在（首个捕获 attempt）或 None 哨兵 → 起列表。
            registry[key] = [session_id]

    def _dsh_session_tidy_on_terminal(self, run_id: str) -> None:
        """run 终态收尾的 dsh 会话归档投递（任意终态路径经 _execute_agent
        finally 调用；dispute-judge/spec-review 直调车道在 _run_agent 返回后
        调用）。

        语义（spec dsh-session-hygiene）：
        - 非 dsh harness（claude/缺省）：零动作——无 helper 调用、无队列活动；
        - 开关关闭（agent.dsh_session_tidy: false）：投递暂停、队列不清空；
        - 终态未捕获 session_id（session 事件缺失）：不入队（无归档目标），
          仅 WARN 留痕；
        - run 从未 spawn（登记无键：frozen/熔断/链耗尽等提前终态）：静默
          零动作（无会话可言，WARN 反成噪音）；
        - 多次 attempt（fix-dsh-tidy-attempt-sessions）：登记值为列表（每次
          attempt 独立 spawn 的会话 id），终态**全量按序投递**。
        """
        try:
            registry = getattr(self, "_run_dsh_session_id", None)
            if not isinstance(registry, dict):
                return
            key = self._normalize_run_id(str(run_id))
            if key not in registry:
                # 从未 spawn（frozen/熔断/链耗尽等提前终态；含幂等重入）——
                # 无会话可言，静默零动作（WARN 反成噪音）。
                return
            # 「键在值 None」= dsh spawn 了但 session 事件缺失（WARN 面见下）。
            captured = registry.pop(key)
            from core.config import ConfigLoader

            if ConfigLoader.get_harness(self.config) != "dsh":
                return
            session_ids = captured if isinstance(captured, list) else (
                [captured] if isinstance(captured, str) else [])
            if not session_ids:
                # None 哨兵（或空列表防御）：dsh run 终态但 session 事件
                # 缺失——接受噪音：无归档目标，MUST NOT 入队。
                self.logger.warning(
                    "agent_runner",
                    f"dsh run '{run_id}' 终态未捕获 session_id（session 事件"
                    f"缺失），会话归档跳过（不入队）",
                )
                return
            if not ConfigLoader.get_dsh_session_tidy_enabled(self.config):
                return  # 投递暂停：不清队列、不调用 helper（spec 3.2）
            from core.dsh_session_tidy import DshSessionTidySubmitter

            submitter = DshSessionTidySubmitter(
                project_root=self.project_root,
                web_url=ConfigLoader.get_dsh_web_url(self.config),
                dsh_home=str(ConfigLoader.get(self.config, "agent.dsh_home", "") or ""),
                logger=self.logger,
            )
            for session_id in session_ids:
                outcome = submitter.submit(str(session_id))
                if outcome == "archived":
                    self.logger.info(
                        "agent_runner",
                        f"dsh 会话已归档（run '{run_id}'，session {session_id}）",
                    )
                elif outcome == "queued":
                    self.logger.info(
                        "agent_runner",
                        f"dsh 会话归档入队重试（run '{run_id}'，session "
                        f"{session_id}；web 离线/瞬态，后台 backoff 消费）",
                    )
                # fatal / abandoned：submitter 内部已 WARN 留痕，终态侧静默。
        except Exception as e:  # noqa: BLE001 — 归档侧车绝不影响 run 终态
            try:
                self.logger.warning(
                    "agent_runner",
                    f"dsh 会话归档投递异常（fail-open，不影响 run 终态）"
                    f"run '{run_id}': {e}",
                )
            except Exception:  # noqa: BLE001 — logger 二次异常静默
                pass

    def _is_fastlane_repair_run(self, agent_type: str, run_id: str) -> bool:
        """是否 fastlane 轻量修复 run（受理重验延迟清理判据，1.2 判据单点）。

        前缀常量单源在 fastlane.FASTLANE_RUN_ID_PREFIX（受理段派发写点）；
        延迟导入消费（模块加载期导入会经 core.pm_engine 包 __init__ 拉起
        engine 依赖链，与 agent_runner 加载序耦合——run 终态时点全链已就绪，
        延迟导入零风险）。导入失败按字面量兜底（注释锚定同一字符串，防
        单源缺口静默漂移；该形态仅测试桩场景可达）。
        """
        if agent_type != "code-fix":
            return False
        rid = str(run_id or "")
        try:
            from core.pm_engine.verification.fastlane import FASTLANE_RUN_ID_PREFIX

            return rid.startswith(FASTLANE_RUN_ID_PREFIX)
        except Exception:  # noqa: BLE001 — 兜底字面量与 fastlane 常量逐字一致
            return rid.startswith("code-fix-fastlane-")

    def _finalize_success(self, spec_name: str, agent_type: str, run_id: str,
                          attempt_run_id: str, attempt: int, start_time: float,
                          turns: int, usage_info: dict, provider_name, model,
                          wt_path: Path, output: str,
                          branch, handed_off: set,
                          latency: dict | None = None) -> AgentRunResult:
        """成功终态收割（等价搬移，D1 R7）。

        半开探针闭合 → wt_dirty 取证 → worktree 分型清理 → token 入账 →
        结构化指标 → 返回 success 结果。

        ``latency``（evo-api-stall-signal-grading 1.3）：本 run latency 统计
        （_run_agent 返回 tuple 第 5 元素携带的同一 stats），以 ``latency=``
        传 _log_run_metrics，使成功终态 run metrics 日志行的
        latency_rounds/latency_stalls/latency_max 反映实际值；None（理论不可
        达——成功必经 _run_agent 返回）时 _log_run_metrics 自带零样本回退。
        """
        # 半开探针闭合（fix-stashpop-deadlock）：若该 provider 此前已进入熔断但
        # 冷却已到期（半开），此派发成功即视为网关恢复，闭合熔断（design D4）。
        if provider_name:
            _circ = self.provider_circuits.get(provider_name)
            if _circ and _circ.get("cooldown_until", 0) > 0 and _circ["cooldown_until"] <= self._now():
                self._record_provider_probe(provider_name, success=True)
        # model-chain supersede 观测点（add-provider-validation-alert-governance
        # 4.2，design D5）：成功终态即「派发成功」实测证据；观测点另一半「校验
        # 干净加载」由 _maybe_supersede_model_chain_alerts 现查（当前 config 无
        # 未注册 provider 引用）。两半齐备时同根因未处理告警单事务批量失效。
        # fail-open：触发器缺陷不阻断成功收尾。
        try:
            self._maybe_supersede_model_chain_alerts()
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"model-chain supersede 触发器异常（fail-open，不阻断成功收尾）: {e}",
            )
        # add-worktree-test-server（D2 终态回收）：worktree 清理前先回收其 dev-server。
        # fast-track 例外：成功不清理——硬校验/守卫在 dispatch 层判定，失败时
        # 保留 worktree 供重派继承（worktree-reuse）；通过则由 dispatch 在
        # merge 后统一清理。dev-server 随 dispatch 层处置一并回收。
        # evo-add-host-change-governance 2.1：成功终态记录点（先于 worktree
        # 清理读取，cleanup(success=True) 会删目录）——登记仅留痕不告警。
        self._trace_host_changes_on_success(spec_name, wt_path)
        wt_dirty: list = []
        if agent_type in ("implementer", "fast-track"):
            # fix-zero-change-blindspot：cleanup 前取证 worktree dirty 状态
            #（仅 implementer / fast-track——零变更哨对两者都生效）。
            wt_dirty = self._git_status_porcelain(wt_path)
        elif agent_type == "repair":
            # repair 现场取证：冲突解决是否已 commit（dispatch 层据此
            # 判断 re-merge-back 前的现场状态，add-merge-back-repair-lane）。
            wt_dirty = self._git_status_porcelain(wt_path)
        # add-impl-terminal-nocommit-gate（D2）：终态零提交门已上移至
        # _execute_agent_inner 的 while 循环 try 体内（成功 break 之前、拷回
        # 与产物硬门之后）——本方法由 break 之后的 return 调用，位于
        # except AgentArtifactGateError 作用域之外，在此抛错会裸抛穿调度层、
        # [terminal-no-commit] 重试通道不可达。此处 wt_dirty 取证保留，供
        # worktree 分型处置与 worktree_dirty 结果上报。
        # add-merge-back-repair-lane：repair 与 fast-track 同语义，
        # 成功不清理 worktree——冲突解决成果仍在分支上，交给 dispatch
        # 层的 re-merge-back 决定终态；多轮 repair 需原地复用现场。
        if agent_type in ("fast-track", "repair"):
            # 延迟清理：worktree 与 dev-server 均由 dispatch 层处置；
            # 有意交接 → 不参与本 run 终态收割
            handed_off.add(wt_path)
        elif agent_type == "code-fix" and self._is_fastlane_repair_run(
            agent_type, run_id
        ):
            # fastlane 受理重验延迟清理（evo-fix-fastlane-reverify-repair-visibility
            # 1.2）：fastlane 轻量修复（run_id 前缀 code-fix-fastlane-，派发写点
            # fastlane.dispatch_minor_defect_fastlane 单源）成功后不按既有
            # cleanup(success=True) 即时删目录——修复分支实例是紧随其后的子集
            # 重验的执行根（受理段在修复 worktree 内构建被测实例），重验前清理
            # 即「修复对受理重验结构性不可见」（12-03 实测 cleanup 与 reverify
            # 相隔约 47s）。清理移交 pm_engine 侧受理段在重验终态后执行
            # （fastlane._teardown_repair_reverify_context：实例拆除 + worktree
            # remove + 分支保留供 merge-back，与 cleanup(success=True) 终态一致）；
            # 交接 → 不参与本 run 终态收割。run_id 前缀是车道判据单源（其他
            # code-fix 载具如 code-review-fix 不受影响，照走既有 cleanup）。
            handed_off.add(wt_path)
            self.logger.info(
                "agent_runner",
                f"fastlane 修复延迟清理 '{spec_name}'：worktree 保留供受理重验"
                f"（执行根含修复），重验终态后由受理段回收 {wt_path}",
            )
        else:
            self._v2_stop_for_worktree(wt_path)
            # 成果继承（fix-redispatch-loop-governance D4）：implementer 成功
            # 路径先 cleanup 再返回（dispatch 层拿到结果时现场已被删除），故 keep
            # 判定必须落在此处、cleanup(success=True) 之前。partial 且诚实退出
            # 收敛**不成立**的 run（确有未申报缺口）将被 spec 层判失败重派——
            # 保留 worktree 现场与分支成果供下轮经 _take_reusable_worktree 认领
            #（同一目录同一分支，不再从零重建）。判据单点复用
            # core.run_task_track.honest_exit_convergence_gap（与 dispatch.
            # _honest_exit_gap 同一实现点，MUST NOT 重写第二套收敛推导）；判定/
            # 保留抛异常 fail-open 走既有 cleanup（保留失败绝不阻断 run 收工）。
            # MUST NOT 影响正常成功推进路径的 cleanup(success=True) 语义。
            if self._should_keep_worktree_for_partial(spec_name, wt_path):
                try:
                    self.worktree_manager.keep_for_reuse(
                        spec_name, wt_path, agent_type=agent_type)
                    handed_off.add(wt_path)
                    self.logger.info(
                        "agent_runner",
                        f"partial 非收敛 '{spec_name}'：保留 worktree 供下轮"
                        f"重派继承 {wt_path}",
                    )
                except Exception as e:  # noqa: BLE001 — 保留失败 fail-open
                    self.logger.warning(
                        "agent_runner",
                        f"partial keep 保留失败 '{spec_name}'（fail-open 走既有"
                        f"cleanup）: {e}",
                    )
                    self.worktree_manager.cleanup(wt_path, success=True)
            else:
                # 成功：清理 worktree（保留分支供 merge-back），返回结果
                self.worktree_manager.cleanup(wt_path, success=True)
        duration = time.time() - start_time
        # 跨 run 共享计数自增互斥（code-review item 152ca97a293a）：worker 池
        # 多 run 并发收工，+= 读改写不加锁会丢失更新。
        with self._daily_count_lock:
            self._daily_run_count += 1
        # cli-retry-backoff（2.1/2.2）：成功收工重置秒挂连续计数（非连续不累积）
        self._reset_instant_fail(spec_name)
        # evo-sigterm-source-tracking-cooldown：成功收工重置信号死法连续计数
        #（连续信号死法链被打断；若该 spec 曾因信号死法进入冷却，冷却到期由
        # dispatch 闸门侧自动恢复，此处只清计数状态）。
        self._reset_signal_kill(spec_name)
        self.logger.info(
            "agent_runner",
            f"{agent_type} succeeded for '{spec_name}'",
            {"run_id": attempt_run_id, "attempt": attempt, "turns": turns,
             "provider": provider_name, "model": model},
        )
        # add-cost-observability（D1）：收工成功 → 累加 usage 到 STATE 内部字段
        self._accumulate_token_usage(spec_name, usage_info)
        # 验证链侧车：planner/judge run 的 usage 逐轮追加（D3）
        self._record_verify_progress_tokens(spec_name, agent_type, usage_info)
        # fix-observability-gaps 1.1：成功收尾写结构化指标（duration/usage/cost）。
        # run_id 记基础 run_id（run 级指标，含全部 attempt 的整条 run 耗时；
        # 读侧按剥 attempt 后缀后的 base 匹配 run 文件）。
        self._log_run_metrics(
            run_id=run_id, spec_name=spec_name, agent_type=agent_type,
            duration_seconds=duration, turns=turns, usage_info=usage_info,
            terminal="success", provider=provider_name, model=model,
            # evo-api-stall-signal-grading 1.3：成功终态传实际 latency 统计。
            latency=latency,
        )
        # run 收尾清理取消旗标（add-run-cancel D5：正常完成也清，防泄漏）
        self._cancel_clear(run_id)
        # worktree_path 回传（evo-fix-fastlane-reverify-repair-visibility 1.2）：
        # fast-track/repair 既有延迟清理面之外，fastlane 受理重验延迟清理的
        # code-fix run 同样回传 wt_path——受理段（pm_engine fastlane）据此
        # 定位修复分支实例的执行根与终态回收对象。
        _hand_off_wt = self._is_fastlane_repair_run(agent_type, run_id) or (
            agent_type in ("fast-track", "repair")
        )
        return AgentRunResult(
            attempt_run_id, spec_name, agent_type,
            success=True, duration_seconds=duration,
            turns_used=turns, output=output,
            branch=branch, provider_used=provider_name, model_used=model,
            worktree_dirty=wt_dirty,
            worktree_path=(wt_path if _hand_off_wt else None),
        )

    def _should_keep_worktree_for_partial(self, spec_name: str, wt_path) -> bool:
        """「partial 且诚实退出收敛不成立」→ 保留 worktree 供下轮重派继承（D4 判据单点）。

        读 worktree 内结果文件（缺失 → 主树共享文件回退，与 engine._read_implementer_result
        同语义）；``status == "partial"`` 且 ``honest_exit_convergence_gap`` 判
        **不**收敛（缺口有未申报项 / 申报含非法项 / 无申报）→ True。

        判据 MUST 复用 ``core.run_task_track.honest_exit_convergence_gap``（与
        dispatch._honest_exit_gap 同一个实现点），MUST NOT 重写第二套收敛推导
        （否则违反 honest-exit-convergence 的「缺口口径单点」要求，并把读源回退的
        洞重新开在 runner 侧）。任何异常 fail-open 返回 False（走既有 cleanup），
        保留失败不阻断 run 收工（liveness 兜底）。
        """
        try:
            result_path = wt_path / ".fenix-run-result.json"
            if not result_path.exists():
                result_path = self.project_root / ".fenix" / ".fenix-run-result.json"
                if not result_path.exists():
                    return False
            data = json.loads(result_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return False
            # stamp 严格校验（fail-closed，与 engine._read_implementer_result 同口径）：
            # 共享 .fenix/.fenix-run-result.json 是跨 spec 单例，无 stamp 残留
            # 不得被误采信为当前 spec 的结果（worktree 文件同规则收紧）。
            if data.get("spec") != spec_name:
                return False
            if data.get("status") != "partial":
                # 仅 partial 形态纳入 keep；success/error 走既有 cleanup 语义
                #（正常成功推进路径 cleanup(success=True) 不变）。
                return False
            from core.run_task_track import honest_exit_convergence_gap

            converged = bool(honest_exit_convergence_gap(data, self.project_root, spec_name))
            return not converged
        except Exception as e:  # noqa: BLE001 — 判定异常 fail-open
            self.logger.debug(
                "agent_runner",
                f"partial keep 判定异常（fail-open 走既有 cleanup）'{spec_name}': {e}",
            )
            return False

    # ── R8: 失败终态分型（等价搬移，D1 R8 表）────────────────────────
    # 重试等待 vs 终态 keep 分型。跨边界 break 决策经返回值回传；
    # kept_wt_path / wt_path 经 _AttemptState 回写（调用者 MUST 同步局部变量）。
    def _finalize_failure_keep(self, spec_name: str, agent_type: str,
                               attempt: int, attempt_run_id: str,
                               max_retries: int, start_time: float,
                               provider_name, model,
                               error, cancelled_flag: bool,
                               shutdown_interrupted: bool,
                               st: _AttemptState, handed_off: set,
                               frozen_terminated_flag: bool = False,
                               stall_budget_flag: bool = False,
                               skip_retry_wait: bool = False) -> bool:
        """失败终态分型（等价搬移，D1 R8）：重试等待 or 终态 keep。

        返回 True 表示 should_break（cancelled_flag or shutdown_interrupted or
        stall_budget_flag 触发的终态——attempt 循环 MUST break）；返回 False
        表示已 sleep(10) 等待重试，调用者继续下一轮 attempt。
        方法内通过 st 回写 st.kept_wt_path / st.wt_path，调用者 MUST 同步
        局部变量 kept_wt_path / wt_path。

        ``skip_retry_wait``（code-review item 95f0cbdf9f4d）：调用者侧的
        确定性必败终态（infra_deterministic / st.chain_rejected_exhausted /
        dispatch_gate_rejected——进程未起或必败，重试无意义）传 True 跳过
        sleep(10) 重试等待，直接落到终态分型分支收口，不再白等拖延终态
        metrics 落盘与结果返回。
        """
        self.logger.warning(
            "agent_runner",
            f"{agent_type} failed for '{spec_name}' (attempt {attempt})",
            {"run_id": attempt_run_id, "error": error, "provider": provider_name},
        )
        # 失败后的 worktree 处理（worktree-reuse：fast-track 与 implementer
        # 同语义，跨 attempt 复用同一 worktree 续跑）：
        # - implementer / fast-track / repair 且还有重试：保留 worktree（连同其
        #   dev-server），下次 attempt 续跑；dev-server 随之复用，不重复启停。
        # - fast-track 终态失败：保留目录与分支登记为复用遗产，下轮重派在同一
        #   worktree 继承上一轮成果（不再从零重做）。
        # - repair 终态失败：保留 worktree（add-merge-back-repair-lane：
        #   worktree 生命周期交由 dispatch 层——fallback 或下一轮复用）。
        # - 其他 / 终态失败：清理 worktree 并回收其 dev-server，下次 attempt 全新创建。
        # add-run-cancel D5：取消（cancelled_flag）时不再进入下一 attempt——
        # 走终态清理路径后 break，由循环后的 cancelled 收口返回 cancelled=True。
        # add-freeze-stop-inflight-agents（D2/task 1.6）：冻结终止
        # （frozen_terminated_flag）MUST 同样 break——不进入下一 attempt、不
        # sleep(10) 重试；worktree 按 shutdown_interrupted 同款「保留现场」处理
        #（implementer 亦保留：既有 else 分支的 cleanup(success=False) 会删除
        # implementer 的 worktree 目录，使 WIP 保全与解冻后续做双双落空）。
        if attempt < max_retries and not cancelled_flag \
                and not shutdown_interrupted and not frozen_terminated_flag \
                and not stall_budget_flag and not skip_retry_wait:
            time.sleep(10)  # Wait before retry
            # fix-provider-transient-backoff（D3）：attempt 间 worktree
            # 保留扩展到全部 agent_type——各车道复用前均过 _prepare_worktree
            # 的复用前路径校验（item ecb716eb5dd8 起覆盖全部 agent_type），
            # 不再清工作树。dev-server 随之复用，不重复启停（复用分支的
            # 幂等 launch 兜底补启）。
            return False
        # evo-add-host-change-governance 2.1：失败终态记录点（error/killed/
        # 超时/轮次上限/判停/取消/冻结统一收尾段，先于 worktree 分型清理）——
        # 读 worktree 根宿主变更登记，非空即派发回滚义务告警。击杀类终止无
        # run-result，登记文件是唯一权威载体；worktree 在下方分型处置中可能
        # 被 cleanup(success=False) 删除，MUST 先读。attempt 间重试等待
        # （上方 return False）不经过此处，仅终态派发一次。
        self._dispatch_host_change_rollback_on_failure(
            spec_name, attempt_run_id, st.wt_path)
        self._v2_stop_for_worktree(st.wt_path)
        if shutdown_interrupted:
            # daemon 濒死：保留现场交 recovery/排水保全处置——
            # cleanup 会销毁待保全的未提交工作（checkpoint 锚点 A
            # 的保护对象）；keep_for_reuse 的复用认领语义也不适用
            # （续做与否由下一 daemon recovery 单源决定）。
            st.kept_wt_path = st.wt_path
            handed_off.add(st.wt_path)
        elif frozen_terminated_flag:
            # add-freeze-stop-inflight-agents task 1.6：冻结终止「保留现场」——
            # WIP 保全（锚点 freeze-hold）已在轮询环内完成，worktree 目录与
            # 分支必须原样保留供解冻后续做（_frozen_hold + _recovery_resume
            # 依据 branch/implementer_run 锚点）。含 implementer 在内的全部
            # agent_type 均走此分支，MUST NOT 落入 cleanup(success=False)。
            # 登记为在册 worktree（keep_for_reuse 路径形态即目录保留），使
            # stale_sweep 的 _branch_protected_by_state 扩展判据（frozen +
            # _frozen_hold → branch 受保护）能够兜底跨 daemon 重启。
            st.kept_wt_path = st.wt_path
            handed_off.add(st.wt_path)
            try:
                if st.wt_path is not None:
                    self.worktree_manager.keep_for_reuse(
                        spec_name, st.wt_path, agent_type=agent_type)
            except Exception as e:
                # keep_for_reuse 失败不阻断冻结终止收口（目录已保留，
                # 登记仅影响跨 daemon 重启的回收保护）
                self.logger.debug(
                    "agent_runner",
                    f"freeze-terminated keep_for_reuse failed for "
                    f"'{spec_name}': {e}",
                )
        elif agent_type == "fast-track":
            self.worktree_manager.keep_for_reuse(
                spec_name, st.wt_path, agent_type=agent_type)
            st.kept_wt_path = st.wt_path
            # 终态失败保留复用遗产：下轮在同一 worktree 继承成果，
            # 目录+分支有意保留 → 不参与终态收割（dev-server 已停）
            handed_off.add(st.wt_path)
        elif agent_type == "repair":
            # 终态失败保留现场：dispatch 层负责回收（fallback 清理）
            st.kept_wt_path = st.wt_path
            handed_off.add(st.wt_path)
        elif error and "[provider-transient]" in error:
            # fix-provider-transient-backoff（D3）：transient 终态失败保留现场
            # 供下轮认领（替代 cleanup(success=False)）——复用遗产机制，
            # 下轮经 _take_reusable_worktree 认领同一目录与分支继承现场。
            # 非 transient 终态失败维持现行清理，避免真实缺陷现场被误续用。
            self.worktree_manager.keep_for_reuse(
                spec_name, st.wt_path, agent_type=agent_type)
            st.kept_wt_path = st.wt_path
            handed_off.add(st.wt_path)
            self.logger.warning(
                "agent_runner",
                f"Transient terminal failure for '{spec_name}' — worktree "
                f"{st.wt_path} kept for reuse (fix-provider-transient-backoff)",
            )
        else:
            self.worktree_manager.cleanup(st.wt_path, success=False)
        # ── 终态释放 spec 锁（fix-worktree-lock-release-degrade-gate D2）────
        # run 到达失败类终态（框架终态单源 RUN_TERMINAL_EVENT_TYPES 口径：
        # 本收口段只被失败终态触达——成功走 _finalize_success 既有清理路径，
        # 中间弃置件 superseded 的原地重试在上方 return False 提前返回，不经
        # 此处）时释放本 run 持有的 spec:agent_type 锁。既有 cleanup /
        # keep_for_reuse 收尾在 finally 段已摘锁（本调用幂等 no-op），此处的
        # 增量价值在收尾键解析失败（分支/目录名反推不出 spec）、worktree
        # 不在活动登记表（cleanup 提前返回不经过摘锁段）等泄漏形态。owner
        # 校验释放：仅本链经 create() 持锁（st.lock_owner_run_id 非 None）才
        # 发起，归属不一致（锁已被陈锁清扫放行给后继 run）no-op + DEBUG，
        # 杜绝误放他人锁。释放失败不阻断终态收尾（异常吞并留痕）。
        if st.lock_owner_run_id is not None:
            try:
                released = self.worktree_manager.release_spec_lock(
                    spec_name, agent_type,
                    owner_run_id=st.lock_owner_run_id,
                )
                if released:
                    self.logger.info(
                        "agent_runner",
                        f"Terminal-state spec lock released for '{spec_name}' "
                        f"({agent_type}, owner={st.lock_owner_run_id}) "
                        f"(fix-worktree-lock-release-degrade-gate)",
                    )
            except Exception as e:
                self.logger.warning(
                    "agent_runner",
                    f"Terminal-state spec lock release failed for "
                    f"'{spec_name}' ({agent_type}): {e} — 由 acquire 陈锁"
                    f"存活清扫兜底",
                )
        st.wt_path = None
        # evo-add-run-stop-loss 2.1：停滞判停与取消/停机/冻结同列 should_break
        #（终止整个重试链）。worktree 去向按上方分支序分型（code-review item
        # 1c9cf5a65edd 注释对齐）：fast-track/repair 分支不排除判停旗标，判停
        # run 照走各自 keep_for_reuse/handed_off 保留现场（复用继承语义）；
        # implementer 等其余车道（非 provider-transient）走默认 else cleanup。
        # 判停 run 的未提交改动已由 WIP 保全锚点在强杀前收走，保留与清理均
        # 不损失受保护内容。
        return (cancelled_flag or shutdown_interrupted
                or frozen_terminated_flag or stall_budget_flag)

    # ── R2: 候选链解析与选择（等价搬移，D1 R2 表）─────────────────────
    # 模型分配 → 指针推进 → 全链耗尽/4xx 熔断拦截 → 记当日 attempt。
    # chain_cursor 经状态对象（_AttemptState.chain_cursor）读写（D1 粘合表：
    # R2 写 R2/R4/R7 读）；早退分支（circuit/chain_exhausted）返回 early_result，
    # 调用者 MUST return。返回 (provider, model, chain, early_result)。
    def _resolve_provider_candidate(self, spec_name: str, agent_type: str,
                                    run_id: str, attempt_run_id: str,
                                    start_time: float, turns: int,
                                    usage_info: dict, st: _AttemptState,
                                    latency: dict | None = None) -> tuple:
        """候选链解析与选择（等价搬移，D1 R2）。

        无 provider 分配（chain 空）→ (None, None, [], None)（默认网关路径）；
        选中未熔断 → (provider, model, chain, None) 并回写 st.provider_name /
        st.model / st.chain_cursor；早退（circuit / chain_exhausted）→
        (None, None, chain, AgentRunResult)，调用者 MUST return early_result。
        """
        chain = self._get_agent_model_assignment(agent_type) or []
        if not chain:
            # add-provider-validation-alert-governance D3：先问链解析单源——
            # 「无分配」（角色无 models 条目）与「分配失效」（有条目但校验后链
            # 空）在此划界：前者维持既有默认网关回落（下方 return）；后者为
            # 配置错误态，不回落、不登记 harness-default 回落形态（adapter 的
            # 回落 WARN 因不 spawn 天然不触发），按 [model-chain-unavailable]
            # 既有语义归因直接失败（不启动进程、不创建 worktree、与 circuit
            # 拦截同型不计入重试消耗——chain_exhausted=True + 归因标记使派发
            # 器跳过同因重派）。
            resolution = self._get_agent_chain_resolution(agent_type)
            if resolution.get("status") == "invalid":
                raw_provider = resolution.get("raw_provider")
                try:
                    raw_json = json.dumps(raw_provider, ensure_ascii=False)
                except (TypeError, ValueError):
                    raw_json = str(raw_provider)
                chain_err = (
                    f"{MODEL_CHAIN_UNAVAILABLE_MARKER} 角色 {agent_type} 模型链分配失效"
                    f"（{resolution.get('invalid_reason') or '校验后链为空'}）——"
                    f"原始链条目={raw_json}；请修正 agents.models.{agent_type}.provider"
                    f"（或经 Dashboard 设置页修正/移除该分配）"
                )
                self.logger.warning(
                    "agent_runner",
                    f"Suppressed {agent_type} dispatch for '{spec_name}': {chain_err}",
                )
                self._log_run_metrics(
                    run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                    duration_seconds=time.time() - start_time, turns=turns,
                    usage_info=usage_info, terminal="chain_exhausted",
                    provider=None, model=None,
                    latency=_metrics_latency(latency),
                )
                return None, None, [], AgentRunResult(
                    attempt_run_id, spec_name, agent_type,
                    success=False, duration_seconds=time.time() - start_time,
                    error=chain_err, chain_exhausted=True,
                )
            # 无 provider 分配：走默认网关（cc-switch），无链可选。provider_name=None。
            st.provider_name = None
            st.model = None
            return None, None, chain, None
        # 链指针推进：上次因切换类失败已前移的，保持前移（design D1/D3）；
        # 否则从头选首个未冷却候选。4xx 熔断拦截态也算"不可用"跳过。
        # 上界守卫：chain 每 attempt 现读配置重建，运行中配置热更新缩短候选链时，
        # 遗留 cursor 可能 >= len(chain)，此时重选落点而非以未捕获 IndexError 崩溃；
        # 重选仍为 -1 则落入下方 chain_exhausted/circuit 分支。
        if st.chain_cursor < 0 or st.chain_cursor >= len(chain):
            st.chain_cursor = self._select_chain_candidate(chain, spec_name, agent_type)
        elif self.is_switch_cooldown(chain[st.chain_cursor][0]["name"]):
            # code-review item 80864302a53f：界内 cursor 落点（上一次切换失败
            # 前移后的保留落点）同样要过 switch/限流冷却筛选——冷却记账是
            # 实例级共享状态（并发 run 与 code-review 等维护车道都会写），另一
            # run 刚把本候选打进 429/switch 冷却时照常 spawn 会秒挂 429（429
            # 不在 is_circuit_open 之列，与链尾 item 9db824f6d620 同型白烧路
            # 径）。带当前冷却态重选；重选 -1 落入下方 chain_exhausted 廉价
            # 失败分支（不启动进程、不计入 spec 重试消耗）。
            st.chain_cursor = self._select_chain_candidate(chain, spec_name, agent_type)
        if st.chain_cursor < 0:
            # 无可用候选。区分两类根因（design D3 / spec failover-dispatch）：
            # - 全部候选仅因 4xx 熔断（is_circuit_open）被跳过 → 维持既有
            #   "provider circuit open" 错误语义（不污染 error 文本、便于 admin/dashboard
            #   区分 provider 故障），报告首个 4xx 熔断候选。
            # - 否则（含 switch 冷却 / 全链冷却）→ chain_exhausted 失败语义，
            #   不启动进程、不计入 spec 重试消耗。
            first_4xx_open = None
            for (provider, _m) in chain:
                if self.is_circuit_open(provider["name"]):
                    first_4xx_open = provider["name"]
                    break
            if first_4xx_open is not None:
                circuit_err = self._circuit_open_error(first_4xx_open)
                self.logger.warning(
                    "agent_runner",
                    f"Suppressed {agent_type} dispatch for '{spec_name}': {circuit_err}",
                )
                self._log_run_metrics(
                    run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                    duration_seconds=time.time() - start_time, turns=turns,
                    usage_info=usage_info, terminal="circuit",
                    provider=first_4xx_open, model=None,
                    latency=_metrics_latency(latency),
                )
                return None, None, chain, AgentRunResult(
                    attempt_run_id, spec_name, agent_type,
                    success=False, duration_seconds=time.time() - start_time,
                    error=circuit_err, provider_used=first_4xx_open,
                )
            exhausted_err = (
                f"provider chain exhausted for {agent_type} '{spec_name}': "
                f"all {len(chain)} candidates in switch/4xx cooldown"
            )
            # 配额冻结归因注记（evo-quota-reset-dispatch-freeze 2.1）：全链
            # 冷却中存在重置时刻已知的配额冻结候选时，注入 [provider-quota-
            # frozen] 语义标记（provider/重置时刻清单）——chain_exhausted
            # 廉价失败语义不变（不启动进程、不计入重试消耗），归因让派发器
            # 读侧与事后审计可区分「配额冻结等待窗口」与普通链耗尽。
            # freeze_report 异常 fail-open：注记丢失不改变既有失败语义。
            try:
                _freeze_report = self.provider_chain_freeze_report(chain)
            except Exception:  # noqa: BLE001 — 归因注记 fail-open
                _freeze_report = None
            if _freeze_report:
                _quota_frozen = [
                    f for f in _freeze_report.get("switch_frozen", [])
                    if f.get("reset_wall")
                ]
                if _quota_frozen:
                    _detail = "；".join(
                        f"{f['name']} 冻结至 {from_epoch(f['reset_wall']).isoformat()}"
                        for f in _quota_frozen
                    )
                    exhausted_err = (
                        f"{PROVIDER_QUOTA_FROZEN_MARKER} provider 链配额冻结"
                        f"（{_detail}）——重置时刻前不派发；{exhausted_err}"
                    )
            self.logger.error("agent_runner", exhausted_err)
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=time.time() - start_time, turns=turns,
                usage_info=usage_info, terminal="chain_exhausted",
                provider=None, model=None,
                latency=_metrics_latency(latency),
            )
            return None, None, chain, AgentRunResult(
                attempt_run_id, spec_name, agent_type,
                success=False, duration_seconds=time.time() - start_time,
                error=exhausted_err, chain_exhausted=True,
            )
        provider, model = chain[st.chain_cursor]
        st.provider_name = provider["name"]
        st.model = model

        # ── 4xx 熔断拦截（fix-stashpop-deadlock：provider-fault-fuse） ──
        # 仅对当前选中候选生效；若已熔断（冷却未到期），直接失败返回、不启动 claude、
        # 不创建 worktree/autostash、不计入 spec 连续失败重试（design D5）。冷却到期后
        # 首个真实派发作为半开探针（design D4）。
        if self.is_circuit_open(st.provider_name):
            circuit_err = self._circuit_open_error(st.provider_name)
            self.logger.warning(
                "agent_runner",
                f"Suppressed {agent_type} dispatch for '{spec_name}': {circuit_err}",
            )
            # 不创建 worktree、不进入重试计数。直接以熔断错误返回。
            # fix-observability-gaps 1.1：circuit 拦截终态写指标
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=time.time() - start_time, turns=turns,
                usage_info=usage_info, terminal="circuit",
                provider=st.provider_name, model=st.model,
                latency=_metrics_latency(latency),
            )
            return None, None, chain, AgentRunResult(
                attempt_run_id, spec_name, agent_type,
                success=False, duration_seconds=time.time() - start_time,
                error=circuit_err, provider_used=st.provider_name, model_used=st.model,
            )

        # 选中且未熔断 → 计一次当日 attempt（design D5 / spec 4.2），后续跨 attempt
        # 切换打点依赖 last_provider_used。
        self._record_daily_provider_attempt(st.provider_name)
        return provider, model, chain, None

    # ── R9: 循环后收口（D1 R9 表，可无副作用提取）────────────────────
    # 全重试耗尽三型返回 + token 入账。等价搬移自 _execute_agent_inner
    # 的 for 循环后段；参数显式传递 attempt 循环后的最终局部变量值。
    def _exhausted_result(self, spec_name: str, agent_type: str, run_id: str,
                          max_retries: int, start_time: float,
                          error=None, turns: int = 0, usage_info=None,
                          provider_name=None, model=None,
                          cancelled_flag: bool = False,
                          shutdown_interrupted: bool = False,
                          frozen_terminated_flag: bool = False,
                          kept_wt_path=None,
                          stderr_tail=None, exit_code=None,
                          latency: dict | None = None) -> AgentRunResult:
        """全重试耗尽三型返回（等价搬移，D1 R9）：cancelled / shutdown / 全失败。

        evo-add-verifier-infra-death-triage 1.1/1.2：
        - ``turns_used=turns`` 回填真实累计 assistant 轮数（原恒缺省 0）——终局
          失败结果与 ``_log_run_metrics(turns=turns)`` 同口径，使消费层（验证
          裁决）可区分「全无产出」与「有进度后失败」；
        - ``stderr_tail``/``exit_code`` 结构化归因素材透传（对齐 spec-review
          车道既有回填机制，调用方自 catch-all 捕获的异常对象提取）。
        """
        # All retries exhausted
        duration = time.time() - start_time
        # run 收尾（add-run-cancel D5）：清理取消旗标，防泄漏。
        # cancelled_flag 为 True 时（RunCancelledError 已 break 到此处）
        # 返回 cancelled=True 结果；否则走既有终态失败返回。
        self._cancel_clear(run_id)
        if cancelled_flag:
            # fix-observability-gaps 1.1：取消收尾写结构化指标
            # （run_id 记基础 run_id，读侧按 base 匹配）
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=duration, turns=turns, usage_info=usage_info,
                terminal="cancelled", provider=provider_name, model=model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=duration,
                turns_used=turns,
                error=error,
                cancelled=True,
                provider_used=provider_name, model_used=model,
                worktree_path=kept_wt_path,
                worktree_kept=kept_wt_path is not None,
            )
        if frozen_terminated_flag:
            # add-freeze-stop-inflight-agents D1/D3：冻结终止独立收口——与取消
            # 同列（不重试、不重派由 dispatch 侧保证）但走独立 frozen_terminated
            # 结果字段（dispatch 写 _frozen_hold 而非 _cancelled_hold）。
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=duration, turns=turns, usage_info=usage_info,
                terminal="frozen", provider=provider_name, model=model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=duration,
                turns_used=turns,
                error=error,
                frozen_terminated=True,
                provider_used=provider_name, model_used=model,
                worktree_path=kept_wt_path,
                worktree_kept=kept_wt_path is not None,
            )
        if shutdown_interrupted:
            # shutdown-interrupted 终态：error 已带 [shutdown-interrupted] 前缀；
            # usage 按 0（异常早夭同源）且不入账（对齐取消路径，避免濒死写 STATE）。
            # fix-observability-gaps 1.1：中断收尾写结构化指标（含真实 duration）
            self._log_run_metrics(
                run_id=run_id, spec_name=spec_name, agent_type=agent_type,
                duration_seconds=duration, turns=turns, usage_info=usage_info,
                terminal="shutdown", provider=provider_name, model=model,
                latency=_metrics_latency(latency),
            )
            return AgentRunResult(
                run_id, spec_name, agent_type,
                success=False, duration_seconds=duration,
                turns_used=turns,
                error=error,
                provider_used=provider_name, model_used=model,
                worktree_path=kept_wt_path,
                worktree_kept=kept_wt_path is not None,
                # evo-add-verifier-infra-death-triage 1.2：shutdown 中断同属进程
                # 失败终态，catch-all 捕获的结构化归因素材（若有）一并透传。
                stderr_tail=stderr_tail, exit_code=exit_code,
            )
        # add-cost-observability（D1）：终态失败也累加（末次 attempt 的 usage，
        # 异常早夭时为 0），保证预算告警在失败轮同样累计、不漏计。
        self._accumulate_token_usage(spec_name, usage_info)
        # 验证链侧车（D3）：终态失败的 planner run 同样逐轮追加
        self._record_verify_progress_tokens(spec_name, agent_type, usage_info)
        # fix-observability-gaps 1.1：全失败终态写结构化指标
        self._log_run_metrics(
            run_id=run_id, spec_name=spec_name, agent_type=agent_type,
            duration_seconds=duration, turns=turns, usage_info=usage_info,
            terminal="failure", provider=provider_name, model=model,
            latency=_metrics_latency(latency),
        )
        return AgentRunResult(
            run_id, spec_name, agent_type,
            success=False, duration_seconds=duration,
            # evo-add-verifier-infra-death-triage 1.1：回填真实累计 assistant
            # 轮数（原恒缺省 0）——与上方 _log_run_metrics(turns=turns) 同口径，
            # 验证裁决消费层据此区分「全无产出（进程级死亡）」与「有进度后失败」。
            turns_used=turns,
            error=f"All {max_retries} attempts failed. Last error: {error}",
            provider_used=provider_name, model_used=model,
            worktree_path=kept_wt_path,
            worktree_kept=kept_wt_path is not None,
            # evo-add-verifier-infra-death-triage 1.2：verifier 车道（主车道）
            # 失败终态同挂结构化归因素材（对齐 spec-review 车道既有回填机制）：
            # stderr_tail = catch-all 捕获异常的原始 stderr_lines 尾行摘要，
            # exit_code = 进程退出码；调用方未捕获时为 None，既有行为不变。
            stderr_tail=stderr_tail, exit_code=exit_code,
        )

    # ── token 累计与预算告警（add-cost-observability D1 / D4）──────────────────

    def _copyback_verify_progress(self, wt_path: Path, spec_name: str) -> None:
        """_run_agent 正常返回即拷回（先于产物硬门，失败 run 同样保留进度）：
        把 worktree 的 per-spec 验证产物目录逐文件拷回主树同路径。

        add-worktree-verify-progress-copyback（D2 mtime 守卫 / D3 fail-open /
        D4 零动作）：worktree `.fenix/verify-progress/<spec>/` 不存在时直接返回
        （不创建主树目录、不打日志）；存在时逐文件 copy2——主树同路径缺失或
        worktree 版本 mtime 较新才拷贝，主树较新则跳过（防止 worktree 复用继承的
        陈旧产物回灌覆盖主树较新的冻结场景集）。单文件 OSError 仅记 WARNING 后
        继续，不抛出、不阻塞 run 收尾。
        """
        wt_vp = wt_path / ".fenix" / "verify-progress" / self._safe_spec_component(spec_name)
        if not wt_vp.is_dir():
            return
        root_vp = (self.project_root / ".fenix" / "verify-progress"
                   / self._safe_spec_component(spec_name))
        # code-review item 61091db463ad：rglob 生成器遍历级 OSError（如子目录
        # 权限拒绝）原在循环语句处抛出并外泄，会让已成功收工的 run 被误判失败
        # ——循环整体兜底，兑现 docstring「不抛出、不阻塞 run 收尾」承诺。
        try:
            for src in wt_vp.rglob("*"):
                if not src.is_file():
                    continue
                dst = root_vp / src.relative_to(wt_vp)
                try:
                    if not dst.exists() or src.stat().st_mtime_ns > dst.stat().st_mtime_ns:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)
                except OSError:
                    self.logger.warning(
                        "agent_runner",
                        f"verify-progress copyback failed for '{spec_name}' "
                        f"(add-worktree-verify-progress-copyback): "
                        f"{src} -> {dst}",
                    )
        except OSError as exc:
            self.logger.warning(
                "agent_runner",
                f"verify-progress copyback aborted for '{spec_name}' "
                f"(traversal error, add-worktree-verify-progress-copyback): {exc}",
            )
            return

    # ── R4 子段: 结果文件 role/spec 戳拷回（D1 R4 表，零粘合可提取）──────
    # 仅覆盖「worktree .fenix-run-result.json → 主树共享文件」的戳注入 + 拷回
    # 子段（design D2：无写点、无跨边界控制流、无 return——可无副作用提取）。
    # try 体其余部分与末句 break 留循环体内（D2）。模块级名 json / 常量
    # AGENT_TYPE_TO_ROLE 保持从 runner.py 模块全局访问（D7 patch 缝隙）。
    def _copyback_run_result(self, spec_name: str, agent_type: str, wt_path: Path) -> None:
        """把 worktree 的结果文件按 agent_type 注入 role/spec 戳后拷回主树共享文件。

        等价搬移自 _execute_agent_inner 内层 try 体的戳拷回子段（D1 R4）：
        - 主树共享文件是跨 agent 共享单例，拷回时按 agent_type 注入 role 与
          spec 戳（evo-verifier-result-single-source R2 写入隔离）——裁决读侧
          只认 role=verifier 的共享文件。
        - JSON 无法解析或非 UTF-8 字节时维持原始字节拷回（不注入，避免破坏
          字节；非 UTF-8 读取降级不外抛，拷回环节绝不改变 run 终态）。
        - OSError 静默（与既有行为一致）；目录不存在零动作。
        - 主树共享文件是跨 agent 共享单例，多 run 并发收工时拷回交错会写坏
          JSON，故写盘走 temp 文件 + os.replace 原子替换（同
          _ensure_agent_config_dir 的 _write_atomic 手法）。
        """
        wt_result = wt_path / ".fenix-run-result.json"
        root_result = self.project_root / ".fenix" / ".fenix-run-result.json"

        def _write_atomic(dest: Path, data: str | bytes) -> None:
            # W2 收敛：mkstemp 唯一临时文件 + os.replace 原子写单源于
            # core.fs_utils.atomic_write_text；现行口径经参数显式表达——
            # 二进制落盘（str 按 utf-8 落、bytes 原始字节不因文本模式编解码
            # 抛 UnicodeEncodeError）、不 chmod（产物保持 mkstemp 0600）、
            # 不刷父目录。
            atomic_write_text(dest, data, apply_mode=False, fsync_parent=False)

        if wt_result.exists():
            # fix-code-review 21a9e198cdb8：mtime 守卫（与 _copyback_verify_progress
            # 同口径，对齐调用点 mtime 守卫注释语义）——主树共享文件缺失或
            # worktree 版本 st_mtime_ns 较新才拷回；否则（worktree 复用
            # kept_for_reuse/跨 attempt 续跑继承的陈旧产物）跳过并 debug 留痕，
            # 防止上一轮旧结果回灌覆盖主树较新内容（如 verifier 刚拷回的
            # role=verifier 裁决被 implementer 回灌抹掉）。stat 失败按拷回环节
            # 既有 OSError 契约静默跳过（宁缺勿错，不拷回）。
            try:
                _root_not_older = root_result.exists() and (
                    wt_result.stat().st_mtime_ns
                    <= root_result.stat().st_mtime_ns)
            except OSError:
                _root_not_older = True
            if _root_not_older:
                self.logger.debug(
                    "agent_runner",
                    f"run-result copyback skipped for '{spec_name}' "
                    f"({agent_type}): worktree copy not newer than "
                    f"main-tree shared file (mtime guard)",
                )
                return
            try:
                raw_bytes = wt_result.read_bytes()
                try:
                    raw: str | None = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    raw = None  # 非 UTF-8 字节：跳过注入，降级原始字节拷回
                role = AGENT_TYPE_TO_ROLE.get(agent_type)
                if role is not None and raw is not None:
                    try:
                        payload = json.loads(raw)
                        if isinstance(payload, dict):
                            payload["role"] = role
                            payload["spec"] = spec_name
                            _write_atomic(
                                root_result,
                                json.dumps(
                                    payload, ensure_ascii=False, indent=2),
                            )
                            raw_bytes = None  # 已注入写盘，跳过原始拷回
                    except (json.JSONDecodeError, ValueError):
                        pass  # 非法 JSON：fall through 原始字节拷回
                if raw_bytes is not None:
                    _write_atomic(root_result, raw_bytes)
            except OSError:
                pass

    # ── evo-add-host-change-governance 2.1 ────────────────────────
    # 宿主变更登记（worktree 根 host_changes.json）：result-bearing run 拷回
    # 留痕 + 失败终态回滚义务告警 + 成功终态留痕。登记权威载体在 worktree
    # （击杀类终止无 run-result，登记文件是唯一权威载体）；拷回仅为主树留痕
    # 视图，不承担击杀场景（击杀时拷回不发生，终态记录点直接读 worktree）。

    def _copyback_host_changes(self, spec_name: str, wt_path: Path) -> None:
        """把 worktree 根宿主变更登记文件拷回主树留痕（result-bearing run）。

        落点 `.fenix/host_changes/<spec>.json`：per-spec 文件而非共享单例，
        防多 spec 并发收工互相覆盖留痕。mtime 守卫与 _copyback_verify_progress
        同口径（主树缺失或 worktree 较新才拷，防复用 worktree 的陈旧登记回灌）；
        登记不存在零动作零日志；任何 OSError 仅 WARNING，不阻断 run 收尾。
        """
        try:
            wt_reg = Path(wt_path) / HOST_CHANGES_REGISTRY_NAME
            if not wt_reg.is_file():
                return
            dst = (self.project_root / ".fenix" / "host_changes"
                   / f"{self._safe_spec_component(spec_name)}.json")
            if (dst.exists()
                    and wt_reg.stat().st_mtime_ns <= dst.stat().st_mtime_ns):
                return
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wt_reg, dst)
        except OSError as e:
            self.logger.warning(
                "agent_runner",
                f"host_changes copyback failed for '{spec_name}' "
                f"(evo-add-host-change-governance): {e}",
            )

    def _dispatch_host_change_rollback_on_failure(
            self, spec_name: str, run_id: str, wt_path) -> None:
        """失败终态记录点：读 worktree 根宿主变更登记，非空即派发回滚义务告警。

        覆盖 error/killed/超时/轮次上限/判停（含取消/冻结）全部失败终态——
        统一收尾段 _finalize_failure_keep 的终态分支调用，MUST 先于 worktree
        清理：击杀类终止（无 CLI result）不存在 run-result，登记文件是唯一
        权威载体，worktree 被 cleanup(success=False) 删除后即丢失。派发经
        AdminStore.dispatch_host_change_rollback_alert（去重键=spec+变更对象
        路径，只告警不执行回滚）；任何异常 fail-open 仅 WARNING——告警通道
        故障不放大为终态路径的新失败面。
        """
        if wt_path is None:
            return
        try:
            changes = parse_host_changes_registry(
                Path(wt_path) / HOST_CHANGES_REGISTRY_NAME)
            if not changes:
                # 缺失/非法/空清单 → 零告警零开销（design 防护：无宿主变更
                # 的 run 零新增开销）。
                return
            from core.admin_store import AdminStore

            store = AdminStore(self.project_root, self.logger)
            rec = store.dispatch_host_change_rollback_alert(
                spec_name, changes, run_id=run_id)
            if rec is not None:
                self.logger.warning(
                    "agent_runner",
                    f"'{spec_name}' 失败终态且宿主变更登记非空（{len(changes)} 项）"
                    f"— 已派发回滚义务告警 id={rec.get('id')}"
                    f"（evo-add-host-change-governance，只告警不执行回滚）",
                )
            else:
                # 在途去重命中或拒写：仅留痕，不重复派发
                self.logger.info(
                    "agent_runner",
                    f"'{spec_name}' 失败终态宿主变更登记 {len(changes)} 项 — 回滚"
                    f"义务告警已在途（去重未重复派发）或拒写（evo-add-host-change-"
                    f"governance）",
                )
        except Exception as e:  # noqa: BLE001 — 告警通道故障 fail-open
            self.logger.warning(
                "agent_runner",
                f"宿主变更回滚义务告警派发失败（fail-open，不阻断终态收口）"
                f"'{spec_name}': {e}",
            )

    def _trace_host_changes_on_success(self, spec_name: str, wt_path) -> None:
        """成功终态记录点：宿主变更登记仅留痕、不告警（成功终态不派发回滚义务）。

        先于 worktree 清理读取（成功路径 cleanup(success=True) 会删目录）；
        登记缺失/非法/空 → 零动作零开销。异常 fail-open 仅 DEBUG。
        """
        if wt_path is None:
            return
        try:
            changes = parse_host_changes_registry(
                Path(wt_path) / HOST_CHANGES_REGISTRY_NAME)
            if not changes:
                return
            paths = ";".join(
                p for p in (
                    host_change_object_path(c) for c in changes
                ) if p)
            self.logger.info(
                "agent_runner",
                f"'{spec_name}' 成功终态，宿主变更登记 {len(changes)} 项留痕"
                f"（不告警，回滚指引以登记文件与 run 结果汇总为准）: {paths}",
            )
        except Exception as e:  # noqa: BLE001 — 留痕读取故障 fail-open
            self.logger.debug(
                "agent_runner",
                f"宿主变更登记留痕读取失败（fail-open）'{spec_name}': {e}",
            )

    # ── 维护车道派发前连通预检（evo-night-window-guard-coverage-closure 3.1/3.2）──
    # 白名单：仅维护车道派发做探测顺延；dispatch 族（spec/impl/dispute-judge/
    # spec-review）、regression 与交互式 run 不做探测顺延（proposal Out of
    # Scope「不动 spec-review/regression 车道派发时点」）。evolution/self-
    # review/code-review 三条维护车道直调 _run_agent 时**不传 agent_type**
    # （maintenance_runs 五处直调仅 administrator/code-fix 带 agent_type），
    # 按 spec_name 归一并入白名单；dispatch 族恒传 agent_type 且 spec_name
    # 为用户 spec 名，agent_type 优先归一即天然排除。
    _DISPATCH_PROBE_LANES = frozenset({
        "evolution", "code-review", "code-fix", "administrator", "self-review",
        # add-arbiter-lane 2.1：全局决策者车道直调 _run_agent（agent_type 直
        # 传），与 admin 同款派发前连通预检——网关瞬断时顺延本轮派发（不
        # Popen、无秒死 run），预检失败不计入 arbiter 死人开关连败计数。
        "arbiter",
    })
    # getaddrinfo 为阻塞调用、无原生超时参数：独立守护线程 join 判超时
    # （设计口径 2-3 秒）；超时按失败顺延，悬挂线程随 daemon 生命周期滞留
    # 可接受。
    _DISPATCH_PROBE_TIMEOUT_S = 2.5

    def _dispatch_probe_lane(self, agent_type, spec_name) -> Optional[str]:
        """维护车道白名单归一：命中返回车道名，否则 None（不探测）。

        agent_type 优先（administrator/code-fix 直传）；未传 agent_type 的
        直调车道（evolution/self-review/code-review）按 spec_name 归一——
        dispatch 族/spec 名不在此集合，恒返回 None（不探测）。
        """
        lane = str(agent_type or "").strip()
        if lane:
            return lane if lane in self._DISPATCH_PROBE_LANES else None
        sn = str(spec_name or "").strip()
        return sn if sn in self._DISPATCH_PROBE_LANES else None

    # ── 共享 spawn 前置闸（provider-fallback-dispatch-gate 1.2/2.1/2.2）──
    # 回落冻结闸探针结论 TTL（秒）——与 LanePreflightCache 缺省同源口径：
    # TTL 内复用探针结论，配置热重载（补显式链/补默认链凭据/放行键）经
    # TTL 重探自然感知（design：进程内即可，无需持久化）。
    PROVIDER_FALLBACK_GATE_TTL_S = 300.0
    # 版本前置检查（check_health）结论的 adapter 级缓存 TTL（秒）——
    # 同上同源：TTL 内多次 spawn 只起一次探测子进程（design：MUST NOT
    # 每次 spawn 重复起 dsh --version 子进程；子进程超时口径同
    # PROBE_HEALTH_TIMEOUT_S）。
    ADAPTER_HEALTH_GATE_TTL_S = 300.0
    # 2.2 显式放行兜底键（design Risks 承诺的误判兜底）：经 ConfigLoader.get
    # 点号键读取（无需改 config schema），冻结闸消费该键对回落派发放行。
    # 键名即语义：确认回落形态合法的部署显式打开（真值口径：Python truthy
    # ——bool True/字符串 "true"/"1" 均放行）。
    PROVIDER_FALLBACK_ALLOW_KEY = "agents.allow_harness_default_fallback"

    def _provider_fallback_dispatch_gate(self, agent_type) -> Optional[str]:
        """回落角色首派发冻结闸（provider-fallback-dispatch-gate 1.2/2.2）。

        挂 ``_run_agent`` 共享 spawn 前置段——arbiter/repair 等直调车道不经
        ``_execute_agent``，只有此处能覆盖事故车道；段内 ``agent_type`` 在场
        可作角色闸。拦截条件（三者同时成立）：

        - 角色在探针角色集内（:data:`PROBE_LANE_ROLES`——冻结角色范围与探针
          角色集一致，其余角色与交互式 run 不受影响）；
        - 角色未分配显式链（回落形态，判定单源
          ``ConfigLoader.get_agent_model_assignment``）；
        - 默认链凭据 verdict 非 ok（探针结论经 TTL 缓存消费）。

        拦截动作：首派发拒绝（返回拒派文案由调用点抛 RuntimeError，不 spawn、
        不建 runs 产物）+ 单条告警（含角色与回落链，按角色去重；后续命中
        bump 既有条目计数）。放行路径（verdict ok 合法回落/显式链/放行键）
        幂等触发在案告警自动关闭（解冻对称语义）。闸自身逻辑故障 fail-open
        放行并 WARNING（探针体内部异常已由 probe_lane_health 按 unhealthy
        fail-closed 兜底——闸不成为新单点故障源）。

        Returns: None=放行；str=拒派文案（含 ``[provider-fallback-frozen]``
        归因标记与修复指引）。
        """
        try:
            from core.config import ConfigLoader

            if agent_type not in PROBE_LANE_ROLES:
                return None
            cfg = self.config or {}
            # 2.2 显式放行兜底：误判场景人工放行面（design Risks）
            if ConfigLoader.get(cfg, self.PROVIDER_FALLBACK_ALLOW_KEY, False):
                self._resolve_frozen_fallback_alert(agent_type, "allow-key")
                return None
            # 显式链角色旁路（显式链不误伤——既有探针行为同时不变）
            if ConfigLoader.get_agent_model_assignment(cfg, agent_type):
                self._resolve_frozen_fallback_alert(agent_type, "explicit-chain")
                return None
            cache = self.__dict__.setdefault(
                "_provider_fallback_gate_cache",
                LanePreflightCache(self.PROVIDER_FALLBACK_GATE_TTL_S),
            )
            health = cache.get_or_probe(cfg, self.logger)
            verdict = (getattr(health, "fallback_verdicts", None) or {}).get(
                agent_type, FALLBACK_VERDICT_OK)
            if verdict == FALLBACK_VERDICT_OK:
                # 合法回落（回落到可用链仍放行，D3 保留语义）——解冻对称
                # 关闭在案告警（无在案条目零写回）
                self._resolve_frozen_fallback_alert(agent_type, "verdict-ok")
                return None
            # 回落链描述按缓存 verdict 静态生成（不现算 probe_default_chain_
            # credentials——TTL 缓存 verdict 与现算结论在热重载窗口内可能
            # 不一致，现算 detail 会产出「凭据缺失但 detail 称齐备」的自相
            # 矛盾文案；热重载感知由 TTL 重探统一承担，不在文案层另行取数）
            chain_detail = _FALLBACK_CHAIN_DESC.get(verdict, verdict)
            ensure_provider_fallback_alert(
                self.project_root, self.logger, role=agent_type,
                chain_desc=chain_detail, verdict=verdict,
            )
            reason_word = (
                "缺失" if verdict == FALLBACK_VERDICT_MISSING else "不可判定")
            return (
                f"[provider-fallback-frozen] {agent_type} 角色回落 harness "
                f"默认链且凭据{reason_word}（verdict={verdict}），首派发已冻结"
                f"拦截：{chain_detail}。修复默认链凭据或为该角色分配显式 "
                f"provider 链即自动解冻；确认回落合法可配置 "
                f"{self.PROVIDER_FALLBACK_ALLOW_KEY}=true 显式放行"
            )
        except Exception as e:
            try:
                self.logger.warning(
                    "agent_runner",
                    f"回落冻结闸自身异常（fail-open 放行）: {e}",
                )
            except Exception:
                pass
            return None

    def _resolve_frozen_fallback_alert(self, role: str, reason: str) -> None:
        """解冻对称收口：放行路径自动关闭该角色在案回落冻结告警。

        reason ∈ {"allow-key", "explicit-chain", "verdict-ok"}（闸三放行路径
        ）。fail-open 由 resolve_provider_fallback_alert 内部兜底；无在案条
        目时零写回（read_all 一次的开销仅发生在闸放行路径，拦截路径不读）。
        """
        resolve_provider_fallback_alert(
            self.project_root, self.logger, role=role,
            note=f"{role} 回落冻结解除（放行路径={reason}），闸放行，告警自动关闭",
        )

    def _shared_adapter_health_gate(self, adapter) -> Optional[str]:
        """版本前置检查挂共享 spawn 前置段（provider-fallback-dispatch-gate 2.1）。

        检查逻辑复用 adapter 声明的 ``check_health``（dsh=版本白名单 + Bundle
        挂载探测），不新写；结论按 adapter 级 TTL 缓存复用——TTL 内多次
        spawn（含 spec-review/dispute-judge 直调车道逐 spawn）不重复起
        ``dsh --version`` 子进程。claude 通道无 check_health 成员零动作放行
        （duck-typing，与 lane_preflight ①级/_execute_agent 前置同口径）。
        子进程短超时口径同 :data:`PROBE_HEALTH_TIMEOUT_S`。

        DNS 连通预检白名单（``_DISPATCH_PROBE_LANES``）对 dispatch 族的排除
        维持不变（独立机制，本闸不触碰）；arbiter 前置闸已覆盖项保持。

        Returns: None=放行；str=拒派文案（含 ``[harness-health-gate]`` 前缀
        由调用点拼装）。
        """
        health_check = getattr(adapter, "check_health", None)
        if health_check is None:
            return None
        cache = self.__dict__.setdefault("_adapter_health_gate_cache", {})
        name = str(getattr(adapter, "name", "") or id(adapter))
        now = time.monotonic()
        cached = cache.get(name)
        if cached is not None and (now - cached[1]) < self.ADAPTER_HEALTH_GATE_TTL_S:
            return cached[0]  # None=放行；str=上次失败结论复用（不起子进程）
        # 签名预判调用形态（复用 lane_preflight 单源预判：不走 except
        # TypeError 试探回退——体内 TypeError 会被误判为「无 timeout 形参」
        # 并二次执行探测）；体内异常收口为拒派文案（与 _execute_agent
        # 「意外异常同样收口为结构化拒派」同口径）。
        from core.agent_runner.lane_preflight import _callable_accepts_timeout_kwarg

        if _callable_accepts_timeout_kwarg(health_check):
            try:
                health_check(timeout=PROBE_HEALTH_TIMEOUT_S)
                error = None
            except HarnessHealthError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 — 结构化拒派兜底
                error = f"harness 健康检查意外失败: {e}"
        else:
            try:
                health_check()
                error = None
            except HarnessHealthError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 — 结构化拒派兜底
                error = f"harness 健康检查意外失败: {e}"
        cache[name] = (error, now)
        return error

    @staticmethod
    def _api_probe_host(env) -> str:
        """从 spawn env 提取 API base 域名（探测目标）；无法判定返回空串。

        spawn env（agent-run 口径 = os.environ 副本 + env_overrides）里的
        ``ANTHROPIC_BASE_URL`` 即子进程实际打往的 API 入口；未配置（空串/
        缺键/env 非 dict）时无可判定探测目标 → 返回空串由调用方 fail-open
        放行。urlsplit 对 ``host:port`` 裸形态补 ``//`` 前缀再解析。
        """
        raw = ""
        for src in (env if isinstance(env, dict) else {}, os.environ):
            try:
                raw = str(src.get("ANTHROPIC_BASE_URL") or "").strip()
            except Exception:  # noqa: BLE001 — 非法 env 形态按无目标处理
                raw = ""
            if raw:
                break
        if not raw:
            return ""
        try:
            parts = urllib.parse.urlsplit(raw if "//" in raw else f"//{raw}")
            return parts.hostname or ""
        except ValueError:
            return ""

    def _probe_dns_host(self, host: str) -> "tuple[bool, str, Optional[BaseException]]":
        """getaddrinfo 连通探测；返回 ``(ok, reason, infra_error)`` 三元组。

        - ``(True, "", None)``＝解析成功（链路连通）；
        - ``(False, reason, None)``＝探测失败（``socket.gaierror`` DNS 解析
          失败 ENOTFOUND/EAI_AGAIN 等，或 join 超时）→ 调用方顺延本轮派发；
        - ``(..., infra_error)``＝探测实现自身异常（非 DNS 语义/无线程结果）
          → 调用方 fail-open 放行派发。

        getaddrinfo 为阻塞调用、无原生超时参数 → 独立守护线程执行、
        join(2.5s) 判超时（超时按失败顺延，悬挂线程随 daemon 生命周期滞留
        可接受）。与 provider_circuit 瞬断冻结正交：彼为事后 ENOTFOUND 熔断
        分类，此为派发前预检。
        """
        holder: dict = {}

        def _resolve() -> None:
            try:
                socket.getaddrinfo(host, 443)
                holder["ok"] = True
            except BaseException as exc:  # noqa: BLE001 — 分类交由调用方
                holder["err"] = exc

        worker = threading.Thread(
            target=_resolve, name=f"dns-probe-{host}", daemon=True)
        worker.start()
        worker.join(self._DISPATCH_PROBE_TIMEOUT_S)
        if worker.is_alive():
            return False, f"timeout>{self._DISPATCH_PROBE_TIMEOUT_S:.0f}s", None
        if holder.get("ok"):
            return True, "", None
        err = holder.get("err")
        if isinstance(err, socket.gaierror):
            return False, f"getaddrinfo failed: {err}", None
        return False, "", err or RuntimeError("dns probe produced no result")

    def _dispatch_connectivity_preflight(self, lane: str, env, run_id: str) -> None:
        """维护车道派发前连通预检（仅挂派发前，不影响在飞 run）。

        - 探测失败（DNS 解析失败/超时）→ 写含 reason 的跳过日志并抛
          RuntimeError 顺延本轮派发（不 Popen、不产生秒死 run 与升级告警
          噪音），由各车道既有重触发节奏自然接续；
        - 探测自身异常 / 无可判定探测目标（未配 ANTHROPIC_BASE_URL）→ 记
          日志后照常派发（fail-open），绝不阻断主派发路径。
        """
        host = ""
        defer_reason = ""
        try:
            host = self._api_probe_host(env)
            if not host:
                return
            ok, reason, infra = self._probe_dns_host(host)
            if infra is not None:
                self.logger.warning(
                    "agent_runner",
                    f"派发前连通预检自身异常，按 fail-open 照常派发"
                    f"（lane={lane}; run_id={run_id}; error={infra!r}）",
                )
                return
            if ok:
                return
            defer_reason = reason
            self.logger.warning(
                "agent_runner",
                f"派发前连通预检失败，本轮派发顺延（reason=dns_probe_failed; "
                f"lane={lane}; run_id={run_id}; host={host}; "
                f"detail={defer_reason}）",
            )
        except Exception as exc:  # noqa: BLE001 — fail-open：探测故障不阻断派发
            self.logger.warning(
                "agent_runner",
                f"派发前连通预检异常，按 fail-open 照常派发"
                f"（lane={lane}; run_id={run_id}; error={exc!r}）",
            )
            return
        raise RuntimeError(
            f"{CONNECTIVITY_PREFLIGHT_DEFERRED_PREFIX} "
            f"(reason=dns_probe_failed, lane={lane}, host={host}, "
            f"detail={defer_reason})"
        )

    # ── attempt 在飞子进程清场信号单点（code-review item 0c4d156555a2）──
    # 轮询环各终止/兜底通道（冻结/取消/停滞判停/超时/轮次上限/轮询环崩溃/
    # 线程装配失败）统一经本助手投递终止信号：start_new_session=True 下子
    # 进程独立成组（pgid==pid），经 guard_killpg 组长 pid 直传（resolve=
    # False）整组投递——bash/node 等工具孙进程随组接收信号，不再在组长被
    # 杀后残留为孤儿（占端口/持 git index.lock/改写 worktree，与 attempt
    # 层 sleep(10) 后复用同一 worktree 的下一 attempt 并行读写）；对齐
    # ADR-291「新增清场点必须走守卫」及 liveness/maintenance_runs.
    # _kill_ocr_process_group 既有先例。
    # start_new_session=False 时保持直杀直接子进程语义（无独立组，整组投
    # 递会误伤调用者所在组）。守卫拒绝或组已不存在（返回 False）按
    # guard_killpg 契约静默收口、不降级单 pid 直杀；宽限窗口与组长收尸
    # wait 仍由各调用点按既有口径持有（SIGTERM→宽限→SIGKILL 序列不变）。
    # 组长身份在投递前运行期核实（os.getpgid(pid)==pid）：start_new_session
    # 旗标只是 spawn 侧契约，若实际未成组（setsid 失败、测试替身 spawn 未
    # 透传该旗标），killpg 以 pid 直传会打向不存在的组（ESRCH 静默无效果，
    # 清场整体空转、轮询环挂在宽限 wait 上）——此时回退 proc.send_signal
    # 直杀直接子进程，保证组长本身至少收到信号（回归修复：0c4d156555a2
    # 首版盲信旗标导致 cancel/freeze/停滞收尾用例超时）。
    def _signal_attempt_child(
        self,
        proc: subprocess.Popen,
        start_new_session: bool,
        sig: int,
        *,
        caller: str,
    ) -> None:
        if pal.IS_WINDOWS:
            # W9 Windows 分层终止：os.getpgid 在 Windows 不存在、
            # send_signal(SIGKILL) 是 ValueError（win32 后端 docstring 三大
            # 陷阱之二三），POSIX 进程组语义由 Job Object / CTRL_BREAK /
            # Toolhelp 树杀承接——pid 合法即整棵委托 pal.kill_tree（自保护
            # 守卫、stdin EOF 预步、分层击杀、树杀兜底全在 pal 单点）；
            # pid 无效＝进程从未成活，静默返回与 Linux「组已不存在」同向。
            pid = getattr(proc, "pid", None)
            if isinstance(pid, int) and pid > 0:
                pal.kill_tree(pid, sig, caller=caller, resolve=False)
            return
        if not start_new_session:
            proc.send_signal(sig)
            return
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            try:
                pgid = os.getpgid(pid)
            except (ProcessLookupError, OSError):
                return  # 组已不存在：既有静默语义，逐位保持
            if pgid == pid:
                guard_killpg(pid, sig, caller=caller, resolve=False)
                return
        proc.send_signal(sig)

    def _run_agent(self, prompt: str, cwd: Path, run_id: str,
                    model_override: str | None = None,
                    env_overrides: Dict[str, str] | None = None,
                    resume_session_id: str | None = None,
                    max_turns: int | None = None,
                    spec_name: str | None = None,
                    agent_type: str | None = None,
                    task_progress_snapshot: dict | None = None) -> tuple:
        """
        Execute claude CLI with the given prompt, streaming events to disk.

        与旧版 `--output-format json` + subprocess.run 的差异（见 D1 / agent-run-artifacts）：
        - 改用 `subprocess.Popen` + `--output-format stream-json`，将运行期间逐行
          JSON 事件（system/assistant/user/tool_use/tool_result/result）原样追加写入
          `.fenix/runs/<run_id>.jsonl`，供 Web Dashboard 实时轮询。
        - stdout/stderr 各由一条守护线程逐行读取；非 JSON 行（stderr 噪声）以
          `{"type":"stderr","line":...}` 兜底写入，保证产物文件始终可逐行解析。
        - 结束时从流中最后一个 `result` 事件还原 `output`（result 文本）与 `turns`
          （num_turns），与旧版解析结果等价。
        - 超时/kill/非零退出时向产物文件追加 `{"type":"error",...}` 终态行，并仍按
          现状语义抛出 RuntimeError。

        fix-fenix-token-waste：
        - `thinking_tokens` 遥测事件不再落盘（占旧转录 ~75% 的纯噪音）
        - `max_turns` 由本方法强制：统计流中 assistant 事件数，达到上限即 kill，
          按失败路径触发重试（claude CLI 无 --max-turns flag，故在 daemon 侧强制）
        - `resume_session_id` 传入时追加 `--resume`，从失败处续跑而非全量重跑

        Args:
            prompt: The instruction prompt for the agent.
            cwd: Worktree directory the agent operates in.
            run_id: 本次运行唯一 id（如 `impl-<spec>-<ts>-a<attempt>`），决定产物文件名。
            model_override: Pass `--model <value>` explicitly. 这是**实际发给网关的模型名**
                （claude CLI 的 --model 覆盖 ANTHROPIC_MODEL，见 fenixd-sdk-model-routing）。
                已分配 provider 的 agent 传该 agent 的 `model`（网关模型名，如
                deepseek-v4-flash）；未分配（含 Administrator）传 DEFAULT_GATEWAY_MODEL
                （默认网关 cc-switch 的官方模型名）。
            env_overrides: 额外注入到子进程的环境变量（每线程独立 env 副本，不串扰）。
                用于按 agent_type 注入不同 Provider 的 baseurl/apikey/model。
            resume_session_id: 非 None 时以 `--resume <id>` 续跑该 session。
            max_turns: 单次运行轮次上限；达到即 kill（None 表示不限制）。
            task_progress_snapshot: run 启动点任务进度快照（kill_early 进度
                基线，evo-add-impl-run-budget-sizing 3.1；``_impl_turn_budget``
                在 1.2 同一读点顺带产出）。None（评审/裁决车道或无数字任务）
                时守卫侧视为无基线不判不济。
            spawn 装配的 adapter 取值（code-review item bb55449a1a7b）：本方法
                不设 adapter 形参（测试替身按既有签名替换本方法）——派发家族从
                _execute_agent 预登记的 _run_resolved_adapter[base_run_id] 取
                派发点解析实例，保证 spawn/build_spawn_spec 与本 run 的 provider
                候选链/健康检查同源；直调一次性车道无登记，回退
                get_current_adapter()，行为与引入前一致。

        Returns: (output, turns_used, session_id, usage_info, stall_latency)。
            usage_info 为终态 result 事件提取的 usage/成本（add-cost-observability
            D1，经 _extract_usage_info）；强杀等无 result 终态事件的路径四数值键
            全 0 且置 unobserved=True（观测兜底而非确认为零，语义见
            _extract_usage_info）。stall_latency 为 run 末延迟摘要 stats
            （evo-api-stall-signal-grading 1.3：与延迟摘要同一 stats 结果、禁止
            二次采样；延迟摘要计算失败时为零样本回退 dict），供成功调用点传
            _finalize_success → _log_run_metrics。
            失败/异常路径直接抛 RuntimeError，不返回。

        结构注记（code-review item e843f8818ea2；add-harness-adapter-layer 3.1
        解除原「有意单体」注记）：命令构造与 env 路由已平移至
        core/agent_runner/harness/claude_adapter.py（build_spawn_spec，字节级
        等价由 tests/test_harness_claude_snapshot.py 以平移前金样本锁定），本
        方法保留段二「通用 Popen + 归一化事件写盘」。子进程生命周期、五路监
        督收口（超时/轮次上限/取消/冻结/判停）与多路观测旁路仍共享大量终态
        局部状态，任何一处旁路调整都需通读全文确认终态行次序等隐含契约——
        run_metrics 行与终态行的次序由权威测试
        test_run_claude_poll_loop_crash_writes_error_terminal 锁定（快照测试
        只护 argv/env/stdin、不护事件行序）；改动前先跑对应权威测试确认行序
        契约，勿在本方法内做顺带重构。
        code-review item 0306af7e1ac7：读线程事件处理段（usage/工具直方图/
        延迟采样/停滞明细旁路与读线程死亡快速失败）已等价搬移至
        _read_stream_events 方法（attempt 级共享态经同名形参显式传入，本方法
        内仅保留读线程装配与转发闭包）；上述行序契约涉及的轮询监督收口与
        finally 终态落盘段仍留在本方法内，行序不变。
        """
        # ── 共享 spawn 前置闸一：回落角色首派发冻结 ────────────────────
        # （provider-fallback-dispatch-gate 1.2/2.2）：挂本方法开头——
        # arbiter/repair 直调车道不经 _execute_agent，只有此处能覆盖事故
        # 车道；拦截点先于 runs_dir 创建与产物落盘（拦截 run 零进程零产物
        # ，不产生秒挂 run）。拒派文案经 RuntimeError 走本方法既有失败
        # 语义（调用方 catch 记失败，0 rounds、不烧 API 配额）。
        _fallback_reject = self._provider_fallback_dispatch_gate(agent_type)
        if _fallback_reject:
            raise RuntimeError(_fallback_reject)
        # per-agent-timeout-override 3.2：run 生效超时按 agent_type 覆盖值查询
        #（override → 全局 run_timeout_seconds → 3600 回退）。
        timeout = self._effective_run_timeout(agent_type)
        # fix-stuck-threshold-unify D5：supervision 的 absolute_max 兜底下限实际
        # 由 LivenessSupervisor._supervision_deadline_action 的 floor 派生承担
        #（保证 absolute_max ≥ run_timeout + 7200，见 liveness.py 1108-1131），
        # 此处不再冗余校验（原读取-日志分支只打日志、从不覆盖，系死分支，已删，
        # code-review item eedfeec65a57）。

        # 主树 verify-progress 目录预创建：harness 装配只把该目录拼进
        # --add-dir（claude_adapter.build_spawn_spec 不代建目录），verifier
        # 增量进度写入依赖目录先在；此处仅为预建副作用，无局部消费点
        #（code-review item f1c817a401f7：原 progress_dir 局部变量在命令
        # 构造平移至 harness 后已无消费点，内联消除死变量）。
        (self.project_root / ".fenix" / "verify-progress").mkdir(
            parents=True, exist_ok=True)

        # 运行产物目录（.fenix/runs/），加入模板 gitignore，不入版本控制
        runs_dir = self.project_root / ".fenix" / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_file = runs_dir / f"{run_id}.jsonl"

        # ── 段一：SpawnRequest → SpawnSpec（add-harness-adapter-layer 3.1）──
        # 命令构造与 env 路由平移自本方法原 5675-5746 内联段（env 三注入、
        # AUTH_TOKEN 清除、argv 全参数、stdin 传输形态与车道化 --add-dir 注入
        # 等原注释随迁 harness/claude_adapter.py 与 protocol.py）；车道词表
        # （_NO_MAIN_TREE_VERIFY_PROGRESS_LANES）留 runner 侧——design D8：
        # harness 包不感知车道。
        # code-review item bb55449a1a7b：spawn 装配统一用派发点解析的 adapter
        # （_execute_agent 已按同一实例完成 provider 候选链与前置健康检查，
        # 登记于 _run_resolved_adapter[base_run_id]）——不在 spawn 读点读进程
        # 级全局：set_current_adapter 与本捕获之间隔着 worktree 创建/锁退避
        # （自适应预算最长约 1200s），窗口内并发 dispatch 因配置热更新写入
        # 不同 adapter 时，读全局会让本 run 用对方实例 spawn、与本 run 自行
        # 解析的候选链不一致。取值不走形参（本方法是测试替身替换面，加参会
        # 破替身签名），按 run_id 查 run 级登记；直调一次性车道
        # （maintenance/admin/dispute-judge/spec-review）无登记，保持
        # get_current_adapter() 缺省取值不变。
        _resolved_adapter_here = getattr(self, "_run_resolved_adapter", {}).get(
            self._normalize_run_id(run_id))
        adapter = (_resolved_adapter_here if _resolved_adapter_here is not None
                   else get_current_adapter())
        # ── 共享 spawn 前置闸二：版本白名单全车道（provider-fallback-
        # dispatch-gate 2.1）：检查逻辑复用 adapter.check_health（不新写）
        # ，结论 adapter 级 TTL 缓存复用（不逐 spawn 起子进程）。直调车道
        # （spec-review/dispute-judge 等）此前不受 _execute_agent 前置段
        # 版本拦截保护（同一版本漂移对不同车道两种命运——11-09 三条 run
        # 死于 bundle 插件不兼容），自此处起与 dispatch 族一致拦截。
        _health_reject = self._shared_adapter_health_gate(adapter)
        if _health_reject:
            raise RuntimeError(f"[harness-health-gate] {_health_reject}")
        # add-harness-brand-projection 2.1：一次性车道同口径登记（maintenance
        # 三车道 / admin 车道等直调 _run_agent、不经 _execute_agent 派发装配；
        # dispatch 家族的条目由 _execute_agent 先行登记、终态外口统一摘除）。
        # code-review item 08445ba7aaac：登记键归一化到基础 run_id——本方法
        # 收到的是 attempt/sub_run_id（-a<n>/-r<n> 后缀），原样登记会另成一
        # 键、登记并非 no-op，而全部摘除点（_execute_agent finally、dispute-
        # judge/spec-review 各自 finally、_log_lane_run_metrics 收尾）均按
        # 基础 id 或车道 id 摘，子 id 条目随每次 attempt/原地重试在长驻
        # daemon 中无界滞留。归一化后 dispatch 家族回到「已登记即 no-op」；
        # 一次性车道 id 无该后缀形态，归一化幂等，登记键与各收尾摘除键一致
        # （本方法不摘——摘早了车道收尾的 run_metrics 行就取不到值）。
        self._register_run_harness(self._normalize_run_id(run_id), adapter)
        # 回落归因登记（add-harness-default-key-fallback 2.2）：SpawnRequest
        # 无 provider 链（env_overrides 链键缺席，与 adapter 内判定同源）即
        # 回落形态，登记供 _log_run_metrics 收尾消费；spawn 前登记（WARN 钩
        # 子经 SpawnRequest agent_role 透传角色名，adapter 层无其他角色上下文）。
        self._register_run_provider_source(run_id, env_overrides)
        spawn_spec = adapter.build_spawn_spec(SpawnRequest(
            prompt=prompt,
            cwd=str(cwd),
            output_format="stream-json",
            model=model_override,
            agent_role=agent_type,
            resume_session_id=resume_session_id,
            permission_mode="bypassPermissions",
            env_overrides=dict(env_overrides or {}),
            env_mode=ENV_MODE_AGENT_RUN,
            project_root=str(self.project_root),
            add_dir_cwd=True,
            add_main_tree_verify_progress=(
                agent_type not in _NO_MAIN_TREE_VERIFY_PROGRESS_LANES),
            max_turns=max_turns,
        ))
        env = spawn_spec.env
        cmd = spawn_spec.argv

        # ── 派发前连通预检（evo-night-window-guard-coverage-closure 3.1/3.2）──
        # 仅维护车道白名单（evolution/code-review/code-fix/administrator/
        # self-review）做探测：失败顺延本轮派发（不 Popen、无秒死 run）、
        # 探测自身异常 fail-open 照常派发。dispatch 族（spec/impl/dispute-
        # judge/spec-review）、regression 与交互式 run 不经此路径（proposal
        # Out of Scope）；仅挂派发前，在飞 run 不受影响。
        _probe_lane = self._dispatch_probe_lane(agent_type, spec_name)
        if _probe_lane:
            self._dispatch_connectivity_preflight(_probe_lane, env, run_id)

        # adapter 中性文案（code-review item d6dd41270ee9）：命令构造已平移至
        # adapter.build_spawn_spec（claude/dsh argv 形态不同），日志不再硬编码
        # claude -p 形态——只摘要 adapter 名与 argv[0]，防 dsh 车道排障误判
        # 执行通道。
        self.logger.debug(
            "agent_runner",
            f"Running agent via {adapter.name} adapter"
            f" (argv[0]={cmd[0] if cmd else 'n/a'}, cwd={cwd})"
            + (" (resume)" if resume_session_id else ""),
            {"run_id": run_id, "run_file": str(run_file)},
        )

        # ── add-run-prompt-viewer 1.1：注入提示词落盘为 run 自有事件行 ─────
        # spawn 前向产物追加一行 {"type":"prompt","text":...,"timestamp":...}
        # （提案 Why：提示词经 stdin 喂给 CLI 全程不落盘，事后无法取证「这一棒
        # 的输入到底是什么」）。写点在 Popen 之前，保证 prompt 行位于流头部、
        # 任何 CLI 事件之前；权威测试锁定的 run_metrics/终态行序区间不受影响。
        # 与 provider_marker/throttled-wait 同为 daemon 自有事件行，消费方按
        # type 字段分发（前端 SILENT_KINDS 静默、不依赖「物理首行」位置）。
        # 无车道白名单：所有经 _run_agent 的车道（dispatch 家族/maintenance/
        # admin/dispute-judge/spec-review/交互式）全覆盖。容错口径与
        # throttled-wait 写点一致：OSError 只放弃落盘、不阻断派发。
        try:
            append_run_line(run_file, {
                "type": "prompt",
                "text": prompt,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        except OSError:
            pass

        # spawn 经本模块 subprocess 缝名（见模块头 shadow 绑定注）：单源转发
        # pal.spawn_detached，测试 patch 本名字时替身直接接管（测试零修改）。
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=spawn_spec.text,
            # 显式 UTF-8 + replace（code-review item a3a9c83e189e：管道解码
            # 不随 daemon locale 漂移；容错口径与读侧尾部窗口 decode 对齐）
            # ——契约收编进 SpawnSpec.encoding/errors（protocol.py 注释）。
            encoding=spawn_spec.encoding,
            errors=spawn_spec.errors,
            bufsize=1,  # 行缓冲，保证实时可读
            env=env,
            cwd=spawn_spec.cwd,
            # 独立进程组启动（code-review item 28640d6b8b35：工具孙进程随组；
            # item 0c4d156555a2——停机清场与 runner 轮询环各终止/兜底通道均经
            # guard_killpg 守卫整组收割，_signal_attempt_child 单点收口）。
            # 主树 Popen 形态词面保持（start_new_session 键经 shadow 转发
            # _popen_via_pal 翻译为 pal.spawn_detached 单源 new_session——
            # golden 快照与 Popen 形态桩看到的键集逐位不变）。
            start_new_session=spawn_spec.start_new_session,
        )
        self._running_agents[run_id] = proc

        # spawn 后写工具面预检（evo-review-empty-product-redispatch 4.1）：
        # agent_runner 全仓此前无 allowedTools 预检（2026-10-30 人工核查 grep
        # 零命中）——agent 凭「检索不到工具」放弃审查（code-review-1792771331
        # 空转 16 轮零产物）的事后取证只能靠人工翻转录。spawn 装配点后做一次
        # 工具面预检并留痕：登记结果供失败面摘要（maintenance_runs gate_err
        # 分支）与 run_metrics 收尾（_log_run_metrics）消费。预检失败（显式
        # allowedTools 排除基础工具）记 WARNING——属装配面缺陷，run 大概率
        # 重演「工具缺失放弃」形态，提前留痕。
        try:
            self._probe_spawn_toolface(run_id, cmd)
        except Exception as e:  # noqa: BLE001 — 预检失败不影响 spawn 主路径
            self.logger.warning(
                "agent_runner",
                f"工具面预检失败（run {run_id}，按无显式 allowedTools 兜底）: {e}",
            )

        # 提示词写 stdin 后立即关闭写端（CLI 读到 EOF 才开始跑；不走 argv——
        # argv 全文驻留 /proc/<pid>/cmdline 且受 ARG_MAX 约束，code-review
        # 75589537fb72，传输形态契约见 protocol.py）。独立守护线程写入：prompt
        # 超过管道缓冲时同步写会阻塞主线程；CLI 提前退出（或强杀路径关闭管道）
        # 时写端 BrokenPipe/OSError 静默吞掉——退出码与错误文本仍由下方既有轮
        # 询环按原语义兜底，本线程不改变终态判定。
        def _feed_stdin() -> None:
            # stdin_payload 为 None（prompt_transport 非 stdin 形态——runner 侧
            # SpawnRequest 未设该字段缺省 stdin，见 protocol.py；切 ARGV 形态时
            # claude adapter 置 stdin_payload=None）时无 payload 可写：直接关闭
            # 写端返回，保住「写端必关闭」不变量——否则 write(None) 抛 TypeError
            # 逃出下方捕获面，守护线程带栈死亡且写端泄漏，CLI 等 EOF 永久阻塞，
            # run 挂满 supervision 超时被误归因为 timeout 而非传输契约错误
            #（code-review item 1f7d8fa5fc7f）。
            if spawn_spec.stdin_payload is None:
                proc.stdin.close()
                return
            try:
                proc.stdin.write(spawn_spec.stdin_payload)
                proc.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

        try:
            threading.Thread(
                target=_feed_stdin, name=f"stdin-feed-{run_id}", daemon=True
            ).start()
        except BaseException:
            # code-review item 648cf3d8ecca：Popen 已成功、_running_agents 已
            # 登记，而轮询环的 try/finally 尚未进入——线程装配失败（如进程线
            # 程数耗尽 RuntimeError）裸抛会让子进程无人 kill、stdout 无人排水
            #（管道写满后子进程永久阻塞），登记与进程组成为孤儿。先杀子进程
            # 并摘登记，再按原语义向上抛。
            try:
                # 整组收割（item 0c4d156555a2）：装配失败兜底同样经守卫对
                # 进程组投递，工具孙进程不残留。
                self._signal_attempt_child(
                    proc, spawn_spec.start_new_session, pal.SIGKILL,
                    caller="runner._run_agent.stdin_thread_assembly_failure")
            except Exception:
                pass
            self._running_agents.pop(run_id, None)
            raise

        # 两条守护线程分别读 stdout / stderr，避免单线程 readline 卡死。
        # 共享状态由主线程在 join 之后读取，天然构成 happens-before。
        last_result: Dict[str, Any] = {}
        turn_count = [0]  # 被读线程递增；主线程轮询读取（GIL 保证可见性）
        # 注意：stdout 行只逐条解析并落盘，不再累积全量转录（曾以 stdout_lines
        # 无界滞留流式转录内存，code-review item 85d9e72b64b3）。
        # stderr 同治理（code-review item 0cbb6c8176cd）：环形缓冲只留近期行，
        # 供 _denoise_stderr 拼装 error 文本与瞬断分类使用；终态经 list(...) 快照
        # 后挂异常，消费侧列表语义不变。
        stderr_lines: deque = deque(maxlen=_STDERR_TAIL_MAX_LINES)

        # ── evo-add-run-stop-loss 2.1：base_run_id 前移 ─────────────────
        # 归一化键（含 epoch）在子线程启动前就绪：读线程的停滞预算采样旁挂
        # 与轮询环判停共用（原赋值点在 t_out.start() 之后，读线程先启动即
        # 存在 UnboundLocalError 竞态，故整体前移到线程定义之前）。
        base_run_id = self._normalize_run_id(run_id)
        # 停滞预算配置一次读取（run 内静态；缺省关闭 → None，轮询环零开销
        # 短路）。关闭态同样不建态、不采样：reader 采样旁挂以 stall_cfg 门控
        #（code-review item a7892369a712），不为每次往返持锁建态/累加。
        stall_cfg = self._stall_budget_config()

        # ── impl 任务进度停滞观测（evo-add-impl-env-blocker-stop-loss 2.1）──
        # 「自最近 run 内任务完成起的轮数」观测态：仅 impl 车道
        # （IMPL_LANE_AGENT_TYPES）+ 配置开启（缺省开启、可关闭）时建态，
        # 其余 None 零开销短路。纯观测面——超阈 WARNING + finally run_metrics
        # 注记，不参与续期/击杀判定；流内解析复用 run_task_track 单点
        # （TaskCompletionWatcher 增量位点缓存 + read_init_tools 能力探测），
        # 不做第二套 TaskUpdate 解析。
        _task_stall_cfg = None
        _task_stall_state = None
        if agent_type in IMPL_LANE_AGENT_TYPES:
            try:
                from core.config import ConfigLoader as _CLTsCfg
                _ts_cfg = _CLTsCfg.get_task_stall_warn_config(self.config)
            except Exception:
                _ts_cfg = None
            if _ts_cfg and _ts_cfg.get("enabled"):
                from core.run_task_track import TaskCompletionWatcher
                _task_stall_cfg = _ts_cfg
                _task_stall_state = {
                    "watch": TaskCompletionWatcher(run_file),
                    # 能力判定（惰性一次）：init 事件 tools 含 TaskUpdate
                    # 才继续观测——无 Task 工具的 harness「无完成」不是停滞
                    "cap_ready": False,
                    "cap_ok": False,
                    # 最近观测到的完成任务数与停滞锚点（完成时的轮数）
                    "last_count": 0,
                    "anchor_turn": 0,
                    # 本停滞 episode 是否已 WARNING（新完成即重置可再预警）
                    "warned": False,
                }

        # ── run 级 API 延迟统计（add-planner-efficiency：run-latency-observability）──
        # 纯读侧采集：`tool_result → 下一个 assistant` 间隔样本（API 往返等待）。
        # sample_state 被 _read_stream 子线程 append，主线程在 join 后读取，
        # 同线程追加+join 后读取无竞态（类 turn_count 同模式）。
        latency_state: dict = {
            "last_tool_result_ts": None,
            "samples": [],
            # evo-api-stall-signal-grading 1.2：分级计数（run 结束汇总行
            # warning=N info=M 的数据源；warning 桶含 warning-escalated）。
            "grade_counts": {"warning": 0, "info": 0},
            # evo-add-dsh-events-latency-timestamps 1.2：失明形态判定计数
            # （读线程单写、join 后主线程读，同 samples 无竞态模式）——
            # run 末区分「缺时间戳 / 无 tool_result 锚点 / 有锚点仍未配对」
            # 三种失明形态，作为（harness,事件形态）去重键的形态半边。
            "tool_result_seen": 0,
            "assistant_seen": 0,
            "assistant_missing_ts": 0,
            # evo-add-api-stall-request-detail 1.3：逐停滞明细（读线程单写、
            # join 后主线程读，同 samples 无竞态模式）。
            "stall_details": [],
        }
        # evo-add-api-stall-disposition-closeout 3.1：api_round_stall 留痕的
        # provider 字段取数缓存——provider_marker 行由派发/车道侧在本 attempt
        # 派发前写入 run jsonl（进程派发前，failover-dispatch「产物可追溯」），
        # 首个停滞事件时惰性读一次即缓存（停滞事件稀有，读放大量可忽略）；
        # 无 marker（默认网关/写失败/in-place 重试新文件不带 marker）时保持
        # None，按「provider 未知」如实留痕。holder dict 形态：停滞块运行在
        # _read_stream 读线程作用域，闭包内**赋值**裸局部名会触发
        # UnboundLocalError（该线程函数无 nonlocal 绑定），dict 条目变更无此
        # 问题（同 latency_state 先例）；写者仅读线程自身，GIL 下条目赋值原子。
        _stall_provider_state = {"provider": None, "read": False}
        # evo-add-api-stall-request-detail 1.2：request_bytes 累计器——
        # 「截至该轮请求发出前，本 attempt 已写入 run 转录的累计 JSON 行字节
        # 估算」（prompt 体积代理；不取 stdout 响应字节）。读线程逐行落盘处
        # 累加 len(_line)，样本完成时快照当前值。holder dict 形态同
        # _stall_provider_state（闭包内赋值裸局部名会 UnboundLocalError）；
        # 写者仅 stdout 读线程自身，GIL 下条目赋值原子。异常降级为 None
        # （快照/事件/明细 request_bytes 置 null，不因体积缺失丢弃）。
        _req_bytes_state = {"total": 0.0}

        # ── fix-agent-lane-efficiency D3：run 级上下文经济性指标（纯读侧旁路）──
        # 累计 input_tokens / cache_read_input_tokens / context_peak_estimate，
        # run 终结时落盘到 transcript + 日志（_log_run_metrics），超阈值打 WARNING。
        # 转录事件来源：assistant 事件的 message.usage；不用 CLI result.modelUsage（D3
        # 记账段已证实 modelUsage 与 result.usage 矛盾）。指标来源以本 run 转录事件
        # 为准，MUST NOT 取 CLI result.modelUsage。
        context_metrics: dict = {
            "total_input_tokens": 0,
            "total_cache_read_tokens": 0,
            "context_peak_tokens": 0,
            "peak_input_so_far": 0,
        }

        # ── evo-add-codefix-digest-cost-metrics 1.1/1.2：run 工具构成统计 ──
        # 纯读侧旁路：assistant 事件逐条累计 tool_use content block 按工具名
        # 计数（tool_uses 直方图）与无 tool_use 的 assistant 文本行数
        # （text_turns）。作用域与 turn_count/context_metrics 同为本函数局部
        # （每次 _run_agent 调用重建），跨 run/跨 attempt 天然不串数；累计
        # 口径与 latency.py 的 rounds/stall 一致——按转录事件逐条累计，不改
        # 变事件处理时序。
        tool_metrics: dict = {"tool_uses": {}, "text_turns": 0}

        # add-dsh-adapter-integration 2.1/2.2：投影管线装配（duck-typing——
        # adapter 暴露 event_projector 即走有状态投影管线，原始行 dump 旁路 +
        # 逐级计数 + 坏事件分类；claude 恒等路径零改动：normalize_event 直呼、
        # 无 dump、无计数、metrics 行不增键）。dump 旁路与 run 文件同目录，
        # 按 attempt run 文件名对齐（<sub_run_id>.dsh-events.jsonl）。
        _projector_factory = getattr(adapter, "event_projector", None)
        event_projector = (
            _projector_factory(Path(run_file).stem, str(Path(run_file).parent))
            if _projector_factory is not None
            else None
        )

        # 读线程事件处理主体已等价搬移为 _read_stream_events 方法（code-review
        # item 0306af7e1ac7）：本闭包仅保留原线程目标形态，显式转发 attempt
        # 级共享态容器与 spawn 上下文（同名形参，`_task_stall_observe` 传参
        # 先例）；语句次序与语义逐字不变，读线程死亡快速失败（reader_death）
        # 等契约随主体原样迁移。
        def _read_stream(stream, is_stderr: bool) -> None:
            self._read_stream_events(
                run_id, run_file, stderr_lines, event_projector, adapter,
                turn_count, last_result, context_metrics, tool_metrics,
                latency_state, stall_cfg, base_run_id, _stall_provider_state,
                _req_bytes_state, proc, spawn_spec, stream, is_stderr)

        t_out = threading.Thread(target=_read_stream, args=(proc.stdout, False), daemon=True)
        t_err = threading.Thread(target=_read_stream, args=(proc.stderr, True), daemon=True)
        try:
            t_out.start()
            t_err.start()
        except BaseException:
            # code-review item 648cf3d8ecca：转录线程装配失败同样先杀子进程并
            # 摘登记再向上抛（已启动的读线程随管道 EOF 自然退出，_read_stream
            # 自吞异常；stdin 喂入线程经 BrokenPipeError 静默收口），保证任一
            # 线程装配失败都不遗留活子进程。
            try:
                # 整组收割（item 0c4d156555a2 / af37e1571b36）：转录线程装配
                # 失败与 stdin 喂入线程装配失败兜底（7439-7458）同口径，经守
                # 卫对进程组投递，工具孙进程不残留。
                self._signal_attempt_child(
                    proc, spawn_spec.start_new_session, pal.SIGKILL,
                    caller="runner._run_agent.reader_thread_assembly_failure")
            except Exception:
                pass
            self._running_agents.pop(run_id, None)
            raise

        # 轮询等待：同时支持超时与 max_turns 强制（claude CLI 无 --max-turns flag）
        returncode = None
        timeout_error = None
        turn_limit_error = None
        started_at = time.time()
        deadline = started_at + timeout
        extensions_used = 0  # 本 run 已续期次数（D3 封闭矩阵）
        # ── impl 车道墙钟预算 sizing（evo-add-impl-wallclock-budget-sizing 1.2）──
        # run 启动点一次解析总规模（estimate_spec_scale 单点），同 run 全部
        # deadline 判定复用同一入参——档位推导幂等，MUST NOT 以 remaining_tasks
        # 回算（剩余数随 tasks.md 推进递减，逐 deadline 重算会回撤已抬档位，
        # 触发伪 extension budget exhausted 击杀）。非实现车道恒 None（liveness
        # 不抬升，行为与引入前逐位一致）。
        _wallclock_scale = self._impl_wallclock_scale(spec_name, agent_type)
        # add-turn-limit-anchor-c（design D2/D3）：轮次续期独立计数与当前上限。
        # current_turn_cap 初始 = max_turns，extend 后累加步长；两套续期计数
        # （extensions_used / turn_extensions_used）各自封顶、互不读写。
        turn_extensions_used = 0
        current_turn_cap = max_turns
        # add-run-cancel D1/D3：轮询环每轮检查取消旗标，命中则
        # terminate→grace→kill→写 cancelled 终态行→抛 RunCancelledError
        #（base_run_id 已前移到读线程启动前，见上）
        cancel_error: RunCancelledError | None = None
        # add-freeze-stop-inflight-agents D1：冻结终止独立异常（与取消并列、
        # 不复用取消语义）。轮询环命中 spec frozen 时置位，finally 段并列
        # cancel_error 落 frozen-terminated 终态行后抛出。
        frozen_error: FrozenTerminatedError | None = None
        # evo-add-run-stop-loss 2.1：停滞判停独立异常（与取消/冻结并列）。
        # 轮询环复合判据命中时置位，finally 段并列落 stall-budget-terminated
        # 终态行后抛出；attempt 循环侧据此置 stall_budget_flag 终止整个重试链。
        stall_error: RunStallBudgetExceededError | None = None
        # add-planner-efficiency（run-latency-observability）：run 末延迟摘要文本。
        # 在 finally（读线程 join 后）计算并打日志；失败/取消路径把摘要拼入
        # error 上下文（卡死 vs 慢可判）。
        latency_summary_text = ""
        # add-fast-track-scale-precheck D3：extension 末位自动保全幂等标记。
        # 每个 run 至多触发一次（已获超时续期后的末位窗口内），防止
        # remaining < 窗口的每轮轮询重复触发。
        extension_tail_triggered = False
        try:
            while True:
                # ── 自然收工探测（code-review item 68d36b0b6942）──────────
                # poll() 先于冻结/取消检查：子进程在上轮 poll 之后、本轮冻结
                # 检查之前自然退出，且 admin 恰在该 ≤1s 窗口置位 frozen 时，
                # 先做冻结检查会把已退出进程按冻结终止收口（returncode 伪造
                # 成 -15、写 frozen-terminated 终态行，跳过成功收口/copyback/
                # 产物硬门与 salvage）。已退出（rc 非 None）即按自然收工收口，
                # 不再进入冻结/取消/判停检查。
                rc = proc.poll()
                if rc is not None:
                    returncode = rc
                    break

                # ── 冻结检查（add-freeze-stop-inflight-agents D1）──
                # 放在取消旗标检查之前：冻结是 spec 级、取消是 run 级，
                # spec 级优先级更高。轮询环每 1 秒直接读 STATE 结构化 frozen
                # 字段（_spec_is_frozen fail-open：读取异常不终止）。
                # 自然收工探测（上方 poll）先于本检查：已退出进程按自然收工
                # 处理，不误判为冻结终止（code-review item 68d36b0b6942）。
                # arbiter 车道豁免（2026-11-01）：冻结 spec 的在案调查者就是
                # Arbiter 本身——回扫派发的 arbiter run 曾被本环 0 轮击杀
                # （run frozen-terminated，死人开关白烧计数）。arbiter 调查
                # 冻结现场属设计内动作，不受冻结终止约束。
                if agent_type != "arbiter" and self._spec_is_frozen(spec_name):
                    self.logger.info(
                        "agent_runner",
                        f"spec '{spec_name}' frozen — 终止在飞 agent 子进程"
                        f"（attempt {run_id}，base {base_run_id}）",
                    )
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGTERM,
                        caller="runner._run_agent.freeze")
                    try:
                        proc.wait(timeout=AGENT_TERMINATE_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        self.logger.warning(
                            "agent_runner",
                            f"run '{base_run_id}' frozen grace 窗口内未退出，SIGKILL",
                        )
                        self._signal_attempt_child(
                            proc, spawn_spec.start_new_session,
                            pal.SIGKILL,
                            caller="runner._run_agent.freeze")
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                    # 冻结收口前的 WIP 保全（锚点 freeze-hold）：时序对齐
                    # cancel/stall/timeout/turn-limit 四强杀锚点（code-review
                    # item c162e63ba9b2）——SIGTERM→grace→SIGKILL 序列完成、
                    # agent 可证明不再写盘后再提交。冻结即停、不再有下一
                    # attempt 的退避窗口补交机会，kill 前提交恰与本锚点保护
                    # 目标相悖：可能与在飞 agent 的 git 操作撞 index.lock 使
                    # 保全失败（仅 WARNING 降级、无补交窗口），或把半写文件
                    # 纳入 checkpoint 污染后续 resume/salvage 现场。经
                    # forced_kill 助手执行（自带 exclude_main_tree=True）：
                    # 无 worktree 载体/主树车道自动跳过；失败仅 WARNING
                    # 降级、不阻断冻结收口。
                    self._wip_checkpoint_on_forced_kill(
                        spec_name, cwd, anchor=ANCHOR_FREEZE_HOLD)
                    frozen_error = FrozenTerminatedError(
                        reason=f"spec '{spec_name}' frozen", by="admin")
                    # 冻结命中清理残留 cancel 旗标（spec 级 > run 级）：防止
                    # 解冻后续做时被残留旗标立即再终止。
                    self._cancel_clear(base_run_id)
                    break

                # ── 取消旗标检查（add-run-cancel D1/D3）──
                # 放在超时检查之前：人工取消优先级高于自动超时，管理员
                # 想终止就不必等超时到点。
                if self._cancel_is_requested(base_run_id):
                    meta = self._cancel_meta.get(base_run_id, {})
                    reason = meta.get("reason", "")
                    by = meta.get("by", "admin")
                    self.logger.info(
                        "agent_runner",
                        f"run '{base_run_id}' 取消旗标命中，"
                        f"terminate 子进程（attempt {run_id}）",
                    )
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGTERM,
                        caller="runner._run_agent.cancel")
                    try:
                        proc.wait(timeout=AGENT_TERMINATE_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        self.logger.warning(
                            "agent_runner",
                            f"run '{base_run_id}' grace 窗口内未退出，SIGKILL",
                        )
                        self._signal_attempt_child(
                            proc, spawn_spec.start_new_session,
                            pal.SIGKILL,
                            caller="runner._run_agent.cancel")
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                    # 取消收口前的 WIP 保全（锚点 cancel，add-run-cancel-
                    # wip-checkpoint 1.2）：时序对齐 turn-limit 强杀语义——
                    # terminate/grace/kill 序列完成、agent 可证明不再写盘后再
                    # 提交。经 forced_kill 助手执行（自带 exclude_main_tree=
                    # True）：无 worktree 载体（attempt 间隙）与主树车道自动
                    # 跳过；失败仅 WARNING 降级、绝不阻断取消收口。
                    self._wip_checkpoint_on_forced_kill(
                        spec_name, cwd, anchor=ANCHOR_CANCEL)
                    cancel_error = RunCancelledError(reason=reason, by=by)
                    break

                # ── run 停滞预算复合判停（evo-add-run-stop-loss 2.1）─────
                # 缺省关闭（stall_cfg=None 零开销短路）。启用后每轮评估：
                # 判据一连续 N 次 ≥120s 往返（reader 旁挂采样累积）/ 判据二
                # stall 占比 ≥1/2 且超过 M 分钟无产物（run 转录）mtime 进展。
                # 统计 run 级累积（键=base_run_id，不随 attempt 重置）；命中
                # 强杀在飞 attempt 并置独立异常——终止整个重试链（不再触发
                # 瞬态重试或 in-place retry 重派），不新增 admin 告警。
                if stall_cfg is not None:
                    _sb = self._stall_budget_state_for(base_run_id)
                    try:
                        _sb_mtime = os.path.getmtime(run_file)
                    except OSError:
                        _sb_mtime = None
                    if _sb_mtime is not None and _sb_mtime > _sb["last_mtime"]:
                        # 产物进展（转录文件增长）：推进无进展窗锚点
                        _sb["last_mtime"] = _sb_mtime
                        _sb["last_progress_ts"] = time.time()
                    _sb_criterion = self._stall_budget_hit_criterion(
                        _sb, stall_cfg, now=time.time())
                    if _sb_criterion:
                        _sb_stats = (
                            f"samples_total={_sb['samples_total']}, "
                            f"stalls_total={_sb['stalls_total']}, "
                            f"consecutive_stalls={_sb['consecutive_stalls']}, "
                            f"no_progress_seconds="
                            f"{int(time.time() - _sb['last_progress_ts'])}")
                        self.logger.warning(
                            "agent_runner",
                            f"run '{base_run_id}' 命中停滞预算判据 "
                            f"{_sb_criterion}，强杀在飞 attempt {run_id}"
                            f"并终止重试链（{_sb_stats}）",
                            {
                                "run_id": run_id,
                                "event": "run_stall_budget_hit",
                                "criterion": _sb_criterion,
                            },
                        )
                        # 强杀在即，WIP 保全挪到 kill 与读线程 join 之后的收尾段
                        # （code-review item c162e63ba9b2：对齐超时/turn-limit
                        # 锚点时序——kill 前提交可能纳入半写文件或撞 index.lock）。
                        # 到点即杀、不给宽限（item 44dd57fb43f8 显式登记）：
                        # 停滞预算判停属止损强杀、判据命中即终止整条重试链，
                        # 不再给 SIGTERM 宽限预算——与超时/轮次上限同口径；
                        # 信号投递经 _signal_attempt_child 整组收割
                        #（item 0c4d156555a2）。
                        self._signal_attempt_child(
                            proc, spawn_spec.start_new_session,
                            pal.SIGKILL,
                            caller="runner._run_agent.stall_budget")
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                        stall_error = RunStallBudgetExceededError(
                            criterion=_sb_criterion, detail=_sb_stats)
                        break

                # ── impl 任务进度停滞观测（evo-add-impl-env-blocker-stop-loss
                # 2.1）：每轮增量消费 run 流，观测新任务完成/超阈 WARNING。
                # 纯观测，不改变下方超时/轮次上限任何续期与击杀判定输入。
                if _task_stall_state is not None:
                    self._task_stall_observe(
                        _task_stall_state, _task_stall_cfg, run_file, run_id,
                        turn_count[0])

                remaining = deadline - time.time()
                # ── extension 末位窗口自动保全（add-fast-track-scale-precheck D3）──
                # 剩余时间进入末位窗口（< EXTENSION_TAIL_WINDOW_SECONDS 且 >0）
                # 且该 run 尚未触发过保全时，先执行一次 WIP checkpoint
                #（fenix(wip): checkpoint extension-tail <spec>），保全已完成
                # 轮次工作；随后继续轮询——超时到点仍走既有 _supervision
                # deadline_action 收口。幂等：extension_tail_triggered 标记保证
                # 每 run 至多一次。仅在有超时续期后（extensions_used > 0）触发
                #（code-review item 694feaa7c632）：一次性保全落在续期窗口的
                # 收尾段，不再于基础超时窗过半即提前消耗标记（生效超时 >
                # EXTENSION_TAIL_WINDOW_SECONDS 的常见配置下原条件会提前成立）。
                # fast-track 专有行为（非 fast-track 零影响）。
                if (not extension_tail_triggered
                        and agent_type == "fast-track"
                        and extensions_used > 0
                        and 0 < remaining < EXTENSION_TAIL_WINDOW_SECONDS):
                    extension_tail_triggered = True
                    self._wip_checkpoint_on_extension_tail(spec_name, cwd)
                if remaining <= 0:
                    # 超时活性监督（improve-run-lifecycle-governance D3）：到点不
                    # 立即杀——按封闭决策矩阵判定（硬上限 → 次数上限 → 活性）。
                    # evo-add-impl-wallclock-budget-sizing 2.1：剩余任务数同源
                    # 取数（parse_tasks_md，与 finally run_metrics 一致）传入，
                    # extend/kill evidence 与 timeout_extension 事件携带；
                    # impl_scale 为 run 启动点总规模（档位幂等入参）。
                    action = self._supervision_deadline_action(
                        run_file, spec_name, run_id, started_at, extensions_used,
                        agent_type=agent_type,
                        remaining_tasks=self._remaining_tasks_now(spec_name),
                        impl_scale=_wallclock_scale,
                        # 收尾宽限折算入参（evo-add-admin-run-wrapup-contract
                        # 1.2）：assistant 轮次计数（读线程递增，GIL 可见），
                        # 供「宽限轮数 × 近期平均每轮墙钟」折算。
                        turn_count=turn_count[0])
                    if action["action"] == "extend":
                        extensions_used = int(action["extension_index"])
                        deadline += float(action["extension_seconds"])
                        # 留痕写失败不改变延期决策（对齐 449ab5cb953f 既有
                        # 守卫口径：except OSError + WARNING，不阻断）
                        try:
                            append_run_line(run_file, {
                                "type": "timeout_extension",
                                "extension": extensions_used,
                                "extension_seconds": action["extension_seconds"],
                                "evidence": str(action.get("evidence") or "")[:400],
                                "new_deadline": deadline,
                                # 剩余工作量观测（evo-add-impl-wallclock-budget-
                                # sizing 2.1）：与 turn_extension 事件同型的附加
                                # 键（新增键不替换，既有字段与读侧零改动）。
                                "remaining_tasks": action.get("remaining_tasks"),
                            })
                        except OSError as e:
                            self.logger.warning(
                                "agent_runner",
                                f"timeout_extension 留痕写入失败（不阻断延期决策）: {e}",
                            )
                        if spec_name:
                            self.note_run_extension(
                                spec_name, run_id, extensions_used, deadline)
                        continue
                    timeout_error = (
                        f"Timeout after {int(time.time() - started_at)}s — "
                        f"{action['reason']}"
                    )
                    # 结构化死亡归因标记透传（code-review item 44703a4ffce6）：
                    # kill 决策携带的 death_kind 转成稳定机器标记随终态错误文本
                    # 下发（异常 → 产物 error 行 → 车道 run_reason），预算豁免
                    # 判定（budget._is_exemptable_reason）优先读该标记——监督
                    # 文案换词不再静默翻转豁免口径；缺省（无标记，如 turn-limit
                    # 轮数路径）不追加，维持既有文本形态。
                    if action.get("death_kind"):
                        timeout_error += (
                            f" {death_kind_marker(str(action['death_kind']))}"
                        )
                    if action.get("evidence"):
                        timeout_error += f" | evidence: {action['evidence']}"
                    # 到点即杀、不给宽限（item 44dd57fb43f8 显式登记）：
                    # deadline 已到点且决策矩阵已判定终止（extend 分支已优先
                    # 消费），不再给 SIGTERM 宽限预算——与轮次上限/停滞判停
                    # 同口径；信号投递经 _signal_attempt_child 整组收割
                    #（item 0c4d156555a2）。
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGKILL,
                        caller="runner._run_agent.timeout")
                    break
                if max_turns and turn_count[0] >= current_turn_cap:
                    # 轮次上限活性监督（add-turn-limit-anchor-c D2/D3）：触达当前
                    # 上限不立即杀——按封闭决策矩阵（封顶 → 分支提交活性 →
                    # tool_result 流量活性）判定续期或终止，与超时路径同构。
                    action = self._turn_limit_action(
                        run_file, spec_name, run_id, turn_extensions_used,
                        cwd, agent_type=agent_type, max_turns=max_turns,
                        bookkeeping_share=_bookkeeping_tool_share(tool_metrics),
                        task_progress_snapshot=task_progress_snapshot)
                    if action["action"] == "extend":
                        turn_extensions_used = int(action["extension_index"])
                        current_turn_cap = int(action["new_turn_cap"])
                        # 留痕写失败不改变续期决策（对齐 449ab5cb953f 既有
                        # 守卫口径：except OSError + WARNING，不阻断）
                        try:
                            append_run_line(run_file, {
                                "type": "turn_extension",
                                "extension": turn_extensions_used,
                                "turn_step": int(action.get("turn_step") or 0),
                                "evidence": str(action.get("evidence") or "")[:400],
                                "new_turn_cap": current_turn_cap,
                                # 剩余工作量观测（evo-add-impl-run-budget-sizing
                                # 2.1）：新增键为附加不替换，既有字段与读侧零改动
                                "remaining_tasks": action.get("remaining_tasks"),
                            })
                        except OSError as e:
                            self.logger.warning(
                                "agent_runner",
                                f"turn_extension 留痕写入失败（不阻断续期决策）: {e}",
                            )
                        self.logger.info(
                            "agent_runner",
                            f"Turn limit extended for '{spec_name}' "
                            f"({turn_extensions_used}/{TURN_EXTENSION_MAX}): "
                            f"step={int(action.get('turn_step') or 0)}, "
                            f"new_cap={current_turn_cap}, "
                            f"evidence={action.get('evidence')}",
                            {"run_id": run_id},
                        )
                        continue
                    turn_limit_error = (
                        f"Max turns ({current_turn_cap}) reached — "
                        f"{action['evidence']}"
                    )
                    # 到点即杀、不给宽限（item 44dd57fb43f8 显式登记）：轮次
                    # 上限已触达且决策矩阵已判定终止（extend 分支已优先消费），
                    # 不再给 SIGTERM 宽限预算——与超时/停滞判停同口径；信号
                    # 投递经 _signal_attempt_child 整组收割
                    #（item 0c4d156555a2）。
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGKILL,
                        caller="runner._run_agent.turn_limit")
                    break
                time.sleep(1)
            if timeout_error or turn_limit_error:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                returncode = -9
        except Exception as e:
            # add-runtime-run-sweeper D4（源头修复）：轮询环未预期异常即刻落显式
            # error 终态（含 repr 归因），不再依赖运行期清扫器 30 分钟后兜底——
            # 线程级死亡与进程级死亡（清扫器负责）分层收口。except 先于 finally
            # 执行，崩溃场景 last_result/cancel_error 等终态均为空，error 行是
            # 本路径唯一的终态行（finally 内无 result/cancelled 可写；finally
            # 仍会追加的 run_metrics 行落在 error 行之后——该次序是权威测试
            # test_run_claude_poll_loop_crash_writes_error_terminal 锁定的契约
            # 形态，MUST NOT 跳过或前移，理由见下方 run_metrics 落盘处标记）。
            # 原样 re-raise 保持 attempt 循环既有失败处理（预算计数/STATE
            # 转换/异常通道）语义不变。
            # 崩溃 error 终态行落盘统一包 OSError 防护（code-review item
            # 22b2113dc290，对齐 finally 段 2750494abc4c「下同」守卫口径）：
            # append_run_line 内部 open("a")/os.write 不捕获 OSError，落盘写
            # 失败（磁盘满/权限变更/句柄耗尽）时二次异常会顶替原始崩溃异常 e
            # 传入 attempt 层，并整体跳过其后的子进程收口块（adbf13a82678 的
            # 孤儿 kill 唯一兜底）与 error 终态行外的收口语义。写失败仅
            # WARNING 不阻断，原始异常仍由末尾 re-raise 上抛。
            try:
                append_run_error(run_file, f"run thread crashed: {e!r}", returncode)
            except OSError as we:
                self.logger.warning(
                    "agent_runner",
                    f"run {run_id}: 崩溃 error 终态行落盘失败（不阻断收口）: {we}",
                )
            # code-review item adbf13a82678：轮询环崩溃即收口存活子进程（与
            # stdout 读线程异常的 proc.kill() 快速失败治理对齐）——否则 claude
            # 孤儿继续消耗 API token，attempt 层 sleep(10) 重派下一 attempt 复用
            # 同一 worktree 时还将与其并行读写；worktree_manager.kill_strays
            # 显式豁免 claude，此处是唯一兜底点。对齐取消/冻结路径既有的
            # terminate→grace→kill 收口顺序。整体异常保护：收口自身失败
            # （如崩溃源正是 proc 方法）不顶替原始异常，原样 re-raise 语义不变。
            try:
                if proc.poll() is None:
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGTERM,
                        caller="runner._run_agent.poll_crash")
                    try:
                        proc.wait(timeout=AGENT_TERMINATE_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        self.logger.warning(
                            "agent_runner",
                            f"run {run_id}: 轮询环崩溃后 grace 窗口内未退出，"
                            f"SIGKILL",
                        )
                        self._signal_attempt_child(
                            proc, spawn_spec.start_new_session,
                            pal.SIGKILL,
                            caller="runner._run_agent.poll_crash")
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
            except Exception:  # noqa: BLE001 — 收口失败不遮蔽原始崩溃异常
                pass
            raise
        finally:
            # 等待读线程把残留行刷完，再决定终态，保证 error 终态行是文件最后一行
            t_out.join(timeout=5)
            t_err.join(timeout=5)
            # code-review item 48b02c8e1746：join 超时不等价于读线程已退出——
            # stdout 读线程若因 os.write 落盘阻塞（如磁盘满）仍存活，「join 后
            # 读取天然 happens-before」的前提不成立，主线程继续读共享
            # last_result 会与其 clear+update 非原子序列并发，读到清空后的
            # 中间态（空 output/turns 或误按「无 result」归因）。仍存活时按
            # 「终态不可靠」口径收口：后续跳过 last_result 消费（unobserved，
            # 产物硬门对结果缺失有兜底）。
            reader_stuck = t_out.is_alive()
            if reader_stuck:
                self.logger.warning(
                    "agent_runner",
                    f"run {run_id}: stdout 读线程 join 5s 超时仍存活——终态观测"
                    f"不可靠，跳过 last_result 消费（unobserved）",
                )
            # code-review item 8e5399221795：stderr 读线程同口径判活——join 超时
            # 仍存活（如单行落盘阻塞）时，「join 后读取天然 happens-before」的
            # 前提对 stderr_lines deque 同样不成立，主线程的迭代（_denoise_stderr
            # 过滤 / list() 快照）与其 append 交错会抛 deque mutated during
            # iteration，顶替 rc!=0 的真实死因且丢失异常上的结构化归因属性。
            # 置位后 rc!=0 收口按「stderr 不可观测」跳过 deque 迭代。
            stderr_reader_stuck = t_err.is_alive()
            if stderr_reader_stuck:
                self.logger.warning(
                    "agent_runner",
                    f"run {run_id}: stderr 读线程 join 5s 超时仍存活——跳过 "
                    f"stderr_lines deque 迭代（stderr 不可观测）",
                )
            # add-dsh-adapter-integration 2.2：投影管线可观测性三件套落
            # run_metrics 同通道结构化日志（metric_type=run_metrics + projection
            # 载荷：逐级计数/坏事件分类/dump 旁路路径，可与投影后 run jsonl 与
            # dump 文件对账）。claude 无投影器不落（日志行零变化）；落盘失败
            # 不阻断收尾（与 _log_run_metrics 同契约）。
            if event_projector is not None:
                try:
                    event_projector.close()
                    self.logger.info(
                        "agent_runner",
                        f"projection pipeline metrics: {agent_type} '{spec_name}'",
                        {
                            "metric_type": "run_metrics",
                            "run_id": run_id,
                            "projection": event_projector.metrics(),
                        },
                    )
                except Exception as e:  # 观测落盘失败不阻断 run 收尾
                    try:
                        self.logger.warning(
                            "agent_runner",
                            f"projection metrics 落盘失败 '{spec_name}' "
                            f"({run_id}): {e}",
                        )
                    except Exception:
                        pass
            # code-review item 183ded7b526a：pop 持 _run_finalize_lock，与
            # wait_for_running_agents 停机写 interrupted 标记的「成员复核 +
            # 末行复核 + 追加」临界区互斥（其后同线程的 result 等终态落盘
            # 严格后序于本 pop，锁排他即保证标记不会插到 result 之后成为
            # 文件末行、把成功 run 判成 interrupted）。
            with self._run_finalize_lock:
                self._running_agents.pop(run_id, None)
            # add-planner-efficiency（run-latency-observability）：run 末延迟摘要
            # 日志——统一覆盖成功/失败/取消全部退出路径（component=agent_runner，
            # 含 run_id）。纯读侧统计，不改变事件处理时序。
            # ── evo-add-api-stall-observability 1.3：停滞指标随 run_metrics
            # 入账的单一真源——直接引用下方延迟摘要已计算的同一 stats 结果
            # （禁止二次采样）；延迟摘要计算失败时按零样本回退（0/0/None），
            # 写入失败不阻断 run 收尾（下方既有 try 兜底覆盖）。
            stall_latency: dict = {"rounds": 0, "stalls": 0, "max": None}
            # code-review item bbf4bb83b780：与 stall_latency 的零样本回退对称
            # 预置空串——摘要计算一旦在 try 内抛异常，except 分支仅 debug 留痕
            # 不回填，未预置会让下方终态 raise 的 f-string 条件表达式读到
            # UnboundLocalError 顶替真实终态异常（stderr_lines/api_error_status
            # 等结构化归因属性随之丢失）。预置后异常路径自然落空串分支，追加
            # 短路为零，兜底契约（不阻断 run 收尾）成立。
            latency_summary_text = ""
            # evo-add-api-stall-request-detail 1.3/1.4：逐停滞明细组装产物
            # 预置零样本回退（与 stall_latency 同型——stats 计算抛异常时
            # except 分支仅 debug 留痕不回填，下方 run_metrics 两落点取
            # 预置值，读侧按无明细/0 处理）。
            _stall_details_out: list = []
            _stall_bytes_total: float = 0.0
            try:
                stats = latency_stats(latency_state["samples"])
                stall_latency = stats
                # evo-add-api-stall-request-detail 1.3/1.4：逐停滞明细组装
                # 与停滞轮请求体积合计，附着到同一 stats 字典（latency_stats
                # 签名与既有键零改动——self_review.py:1746/:1915 调用点行为
                # 不变）。offset_s = ts - started_at 在读线程 join 后的本收尾
                # 块计算（读线程内引用 started_at 存在 UnboundLocalError
                # 窗口，见采集点注释）；ts 非数值（理论不可达——样本配对
                # 要求 e_ts 非 None）时置 null，明细不丢弃。
                _stall_details_out = []
                _stall_bytes_total = 0.0
                for _sd in latency_state.get("stall_details") or []:
                    _row = dict(_sd)
                    _sd_ts = _row.get("ts")
                    if isinstance(_sd_ts, (int, float)) and not isinstance(
                            _sd_ts, bool):
                        _row["offset_s"] = _sd_ts - started_at
                    else:
                        _row["offset_s"] = None
                    _stall_details_out.append(_row)
                    _rb = _row.get("request_bytes")
                    if (isinstance(_rb, (int, float))
                            and not isinstance(_rb, bool) and _rb >= 0):
                        _stall_bytes_total += float(_rb)
                stats["stall_details"] = _stall_details_out
                stats["latency_stall_bytes_total"] = _stall_bytes_total
                # evo-add-run-stall-budget-warning 1.3：分级计数随同一 stats
                # 字典单源透传（transcript/log 两侧 run_metrics 行与汇总行
                # 共用本 dict，保证 run_metrics 与汇总行两面孔口径一致）；
                # 取副本防下游改写穿透 latency_state，缺省零样本回退 0/0
                # （提前终态路径无分级上下文即全零）。
                stats["latency_grade_counts"] = dict(
                    latency_state.get("grade_counts")
                    or {"warning": 0, "info": 0})
                # evo-add-api-stall-blindzone-closeout-signal 1.2：单 run
                # 累计停滞占墙钟比附着进同一 stats 字典（format_latency_
                # summary 键在场才追加、缺键回退历史形态的 append-only 契约
                # 消费本键）。终态时长与 run_metrics 行 duration_s 同源——
                # 轮询起点 started_at 起算至收尾时刻的差（读线程 join 后的
                # 本收尾块引用 started_at 与上方 offset_s 补算同款安全性）；
                # 墙钟不可得（≤0）时键不附着，汇总行回退既有形态。
                # bin/analyze_run_latency.py 等无终态上下文的调用方不经此
                # 附着点，行形态零变化。
                _stall_wall_seconds = max(0.0, time.time() - started_at)
                _stall_wall_total = stats.get("latency_stall_total_seconds")
                if (_stall_wall_seconds > 0
                        and isinstance(_stall_wall_total, (int, float))
                        and not isinstance(_stall_wall_total, bool)):
                    stats["latency_stall_wall_ratio"] = (
                        float(_stall_wall_total) / _stall_wall_seconds)
                # evo-api-stall-signal-grading 1.2：汇总行行尾追加分级计数
                # warning=N info=M（既有 stalls>60s 口径不变）。
                latency_summary_text = format_latency_summary(
                    run_id, stats, latency_state.get("grade_counts"))
                self.logger.info(
                    "agent_runner",
                    latency_summary_text,
                    {"run_id": run_id, "latency_rounds": stats["rounds"],
                     "latency_stalls": stats["stalls"],
                     "latency_p90": stats.get("p90"),
                     "latency_max": stats.get("max"),
                     # evo-add-run-stall-budget-warning 1.3：结构化侧与
                     # 行文案同源同值（汇总行 warning=N info=M 的键形态）。
                     "latency_grade_counts": stats["latency_grade_counts"]},
                )
                # 延迟观测自检（fix-run-latency-toolresult-parser design D4）：
                # latency_rounds==0 但 turn_count>0 = 解析器失明的确定信号
                # （有 assistant 轮次却配对不出任何样本），显式 WARNING 使盲区
                # 不再静默。仅日志，不写 admin_alerts（「延迟数据不触发独立
                # 人工告警」铁律约束的是本运行中路径，约束不变；
                # evo-add-api-stall-disposition-closeout 5：升级信号由 run
                # 收尾后 AdminMonitor 检测面按终态 run_metrics 行的 latency_max
                # 写 api_round_stall_escalated，不新增运行中打断）。
                # evo-add-dsh-events-latency-timestamps 1.2：按（harness,
                # 事件形态）实例级一次性去重——同键后续 run 不再重复告警
                # （14 天累计 178 条刷屏根因即逐 run 无条件触发）。文案如实
                # 归因：根因是事件流缺时间戳/无法配对，删「请检查 tool_result
                # 事件识别」误归因；保留「失明」标记与 extra 键
                # latency_rounds/turn_count/run_id 测试锚点（tests/
                # test_run_latency_stats.py:354-405 两用例按子串+extra 过滤，
                # 锚点不丢则断言零改动）。rounds==0 且 turn_count==0（真空跑）
                # 不告警。
                if stats["rounds"] == 0 and turn_count[0] > 0:
                    if latency_state["assistant_missing_ts"] > 0:
                        _blind_shape = "missing_timestamp"
                    elif latency_state["tool_result_seen"] == 0:
                        _blind_shape = "no_tool_result"
                    else:
                        _blind_shape = "unpaired_with_timestamps"
                    _blind_harness = str(getattr(adapter, "name", "") or "unknown")
                    _blind_key = (_blind_harness, _blind_shape)
                    # 惰性回退（对齐 _turn_branch_state 的 __new__ 兜底惯例）：
                    # 测试以 AgentRunner.__new__ 绕过 __init__ 的实例在此
                    # 原子补建，不让去重登记缺失冲出 finally。
                    _blind_warned = getattr(
                        self, "_latency_blind_warned_keys", None)
                    if _blind_warned is None:
                        _blind_warned = set()
                        self._latency_blind_warned_keys = _blind_warned
                    if _blind_key not in _blind_warned:
                        _blind_warned.add(_blind_key)
                        self.logger.warning(
                            "agent_runner",
                            f"run {run_id}: 延迟观测疑似失明（latency_rounds=0 但 "
                            f"assistant 轮次={turn_count[0]}）——事件流缺时间戳/"
                            f"无法配对出 API 往返样本（harness={_blind_harness}, "
                            f"形态={_blind_shape}）；同 harness 同形态本实例内"
                            f"不重复告警",
                            {"run_id": run_id, "latency_rounds": 0,
                             "turn_count": turn_count[0]},
                        )
            except Exception as e:
                self.logger.debug(
                    "agent_runner",
                    f"延迟摘要计算失败（不阻断 run 终态）: {e}",
                )
            # ── fix-agent-lane-efficiency D3：上下文经济性指标落盘 ──
            # 纯读侧统计（assistant 事件的 message.usage 累计），写入 transcript
            # 的 run_metrics 行（终态行之前追加：result/cancelled/frozen-terminated
            # 终态行在本块之后才落盘，保证文件末行恒为终态——classify_run 读末行
            # 判状态；MUST NOT 把本块调到终态行之后）+ 日志；超阈值
            # 打 WARNING（不阻断 run、不触发独立人工告警）。最小样本门槛：turns
            # < 5 或 usage 缺失/零轮空跑只落指标不打告警（零轮空跑噪声抑制）。
            try:
                _turns = turn_count[0]
                _inp = context_metrics["total_input_tokens"]
                _cr = context_metrics["total_cache_read_tokens"]
                _peak = context_metrics["context_peak_tokens"]
                _per_turn = (_inp // _turns) if _turns > 0 else 0
                # evo-text-turn-inflation-response 1.1：网关逐消息零用量的
                # 终局回填（纯读侧旁路）。部分网关逐消息不回传 usage
                # （assistant 事件 message.usage 恒零，上方累计即全零），
                # 真实用量仅在 result 终态事件（last_result.usage，含
                # input/cache_read/output）。触发判定=逐消息累计载体全零
                # （total_input_tokens 与 total_cache_read_tokens 均 0——
                # 累计侧无 output 载体）：
                #   - 全零且 last_result 带非零 usage → 回填下方既有计量键
                #     input_tokens / cache_read_input_tokens，派生键
                #     per_turn_input_tokens 由回填后 input 重算（同一整除
                #     口径）；context_peak_tokens 为逐轮峰值，run 末聚合
                #     不可回填，保持原值不臆造；转录行与日志侧行均落
                #     usage_source 来源标注（消费侧按标注区分回填行与正常
                #     逐消息累计行，单 run 内不混源）。
                #   - 逐消息累计非零 → 不覆盖（正常路径行为不变）。
                #   - last_result 无 usage / usage 畸形 → 字段保持零不异常
                #     （字段级防御与上方 usage 累计同粒度；与击杀路径的
                #     usage_missing 注记自然互斥——无 result 时回填 no-op、
                #     注记照落）。
                # reader_stuck（读线程残留存活）不消费共享 last_result，
                # 与 result 终态行落盘/observed_result 收口同一纪律。
                _usage_source = None
                if _inp == 0 and _cr == 0 and not reader_stuck:
                    _ru = (last_result.get("usage")
                           if isinstance(last_result.get("usage"), dict)
                           else {})
                    try:
                        _rb_inp = int(_ru.get("input_tokens") or 0)
                        _rb_cr = int(
                            _ru.get("cache_read_input_tokens") or 0)
                    except (TypeError, ValueError):
                        _rb_inp = _rb_cr = 0
                    if _rb_inp > 0 or _rb_cr > 0:
                        _inp = _rb_inp
                        _cr = _rb_cr
                        _per_turn = (_inp // _turns) if _turns > 0 else 0
                        _usage_source = "final_result_backfill"
                # 工具构成（evo-add-codefix-digest-cost-metrics 1.1）：直方图
                # 按名排序稳定输出（同输入必同输出，diff/断言友好），总数为
                # 直方图求和（单一真源，不另记计数器防漂移）。
                # code-review item 090e6cc2a76d：先快照再排序迭代（对齐
                # _bookkeeping_tool_share 的 item 7923d95ae87d 惯例）——
                # reader_stuck 时 stdout 读线程仍存活、可继续向该直方图插新
                # 工具名键，边迭代边被插键会抛 RuntimeError(dictionary
                # changed size during iteration)，中断 finally 段后续
                # run_metrics 计算与终态行落盘；单次 dict 拷贝由 GIL 保证原子。
                _tool_hist = dict(sorted(
                    dict(tool_metrics["tool_uses"]).items()))
                _text_turns = tool_metrics["text_turns"]
                _tools_total = sum(_tool_hist.values())
                # 剩余工作量观测（evo-add-impl-run-budget-sizing 2.2）：run
                # 收尾时点快照（main 树 parse_tasks_md 口径，与判定时点同源）；
                # 解析失败记 None——观测字段不阻断 run 终态落盘。
                _remaining_tasks = None
                if spec_name:
                    try:
                        from core.run_task_track import parse_tasks_md as _ptm
                        _tm_all, _tm_checked = _ptm(self.project_root, spec_name)
                        if _tm_all:
                            _remaining_tasks = len(_tm_all) - len(_tm_checked)
                    except Exception:
                        _remaining_tasks = None
                # ── 用量缺失注记（evo-add-impl-wallclock-budget-sizing 2.2）──
                # 击杀类终止（超时/轮次上限/判停 SIGKILL；code-review
                # 6ee64b4a3619 起扩至取消/冻结终止——同样 terminate/kill、
                # 同样无 CLI result，用量黑洞口径一致）且无 CLI result 时，
                # 聚合 usage 随 result 事件落盘的通道同时失联（provider 逐轮
                # usage 恒零、terminate/kill 无 result），token/cost 从此无从
                # 回溯——显式注记消除静默黑洞：原因（source= 区分终止来源）
                # + transcript 字节数/轮数粗估维度，不臆造 cost 数值。成功路径
                #（result 在场）不落本注记，行为不变。
                _usage_missing_note = None
                # 五类终止互斥置位（轮询环命中即 break），if/elif 链取唯一来源
                _kill_source = (
                    "timeout" if timeout_error is not None
                    else "turn_limit" if turn_limit_error is not None
                    else "stall" if stall_error is not None
                    else "cancel" if cancel_error is not None
                    else "frozen" if frozen_error is not None
                    else None)
                if (_kill_source is not None
                        and (not last_result or reader_stuck)):
                    _txb = None
                    try:
                        _txb = run_file.stat().st_size
                    except OSError:
                        _txb = None
                    _usage_missing_note = {
                        "reason": (
                            f"killed_without_cli_result(source={_kill_source}"
                            "): 聚合 usage 仅随 CLI "
                            "result 事件落盘，击杀后不可得；provider 逐轮 "
                            "usage 未上报，token/cost 无从回溯（粗估维度见 "
                            "transcript_bytes/turns）"),
                        "transcript_bytes": _txb,
                        "turns": turn_count[0],
                    }
                # ── impl 任务进度停滞观测注记（evo-add-impl-env-blocker-stop-loss
                # 2.1）：观测态在场且能力判定通过时随 run_metrics 入账（warned
                # 标记本 run 是否发生过超阈 WARNING）；未观测/能力缺失落 None，
                # 与 remaining_tasks 缺失语义同型（观测字段不阻断终态落盘）。
                _task_stall_note = None
                if _task_stall_state is not None and _task_stall_state["cap_ok"]:
                    _task_stall_note = {
                        "stall_turns": max(
                            0, turn_count[0] - _task_stall_state["anchor_turn"]),
                        "threshold": int(_task_stall_cfg["turns"]),
                        "completed_tasks": _task_stall_state["last_count"],
                        "warned": bool(_task_stall_state["warned"]),
                    }
                # 指标行落盘（正常路径先于终态行，type 为 run_metrics）。
                # [fenix-ignore:4782bd380bdd] 崩溃路径 run_metrics 行落在
                # except 先写的 error 行之后是权威测试锁定的契约形态
                # （test_run_claude_poll_loop_crash_writes_error_terminal，
                # b03dadc6 起即断言「恰好一条 run_metrics 行且在 error 行
                # 之后、不再要求 error 行是文件末行」），本条目两项建议修法
                # （crash 时跳过追加 / 写点提到 except 前）都违反该测试；
                # 尾行非终态的读侧风险有界——liveness 存活判定带 mtime 冷却
                # 门、运行期清扫器按全文件终态口径（error 行在场即不补写
                # interrupted）——故按误报处置，维持照写。
                # evo-add-night-window-inflight-guard 1.2：run 墙钟时长入账
                # （轮询起点 :7592 started_at → 收尾时刻；code-fix 夜间静默窗
                # 「预计跨窗」估计的数据源）。与下方日志侧行同源共用一值，
                # 历史行缺该字段由读取侧按缺样跳过（fail-open）。
                _duration_s = max(0.0, time.time() - started_at)
                # 指标键组装单源（code-review item 648281e0f172）：转录行与
                # 日志行共用的键集合收敛为本 dict（同名键同值同语义），两个
                # 消费点各自只补行类型键与条件键——新增指标键只改此处，不再
                # 双处手工镜像（本文件历史多次发生双写点漂移）。
                _metrics_ctx = {
                    "run_id": run_id,
                    # evo-add-run-metrics-lane-baseline 1.3：兜底行补车道归属
                    # （缺 agent_type 的行在离群初筛侧整体折进混合组）。None
                    # 时读侧按 run_id 前缀推断兜底。
                    "agent_type": agent_type,
                    # evo-refine-midflight-outlier-dims 2.1：实际发给网关的
                    # 模型标识（--model 值）原样记录不归一，供轮次通胀与模型
                    # 版本对照。
                    "model": model_override,
                    "duration_s": _duration_s,
                    "turns": _turns,
                    "input_tokens": _inp,
                    "cache_read_input_tokens": _cr,
                    "context_peak_tokens": _peak,
                    "per_turn_input_tokens": _per_turn,
                    "text_turns": _text_turns,
                    "tool_uses_total": _tools_total,
                    "tool_uses": _tool_hist,
                    "remaining_tasks": _remaining_tasks,
                    # evo-add-api-stall-observability 1.3①：停滞指标入账
                    # （复用延迟摘要同一 stats，零样本回退 0/0/None）。
                    "latency_rounds": stall_latency["rounds"],
                    "latency_stalls": stall_latency["stalls"],
                    "latency_max": stall_latency["max"],
                    # evo-add-lane-stall-daily-budget-accounting 1.2：停滞总秒
                    # 键随终态行入账（同一 stats 单点求和）——admin_monitor
                    # 车道×日累计计数器读本转录行（_read_terminal_run_metrics）
                    # 按该键求和；缺键的存量行读侧按 0 计。
                    "latency_stall_total_seconds": float(
                        stall_latency.get("latency_stall_total_seconds") or 0.0),
                    # evo-add-run-stall-budget-warning 1.3：分级计数键恒落
                    # （与汇总行 warning=N info=M 同源同值，读侧零回退口径
                    # 与 stalls 总秒键一致）。
                    "latency_grade_counts": dict(
                        stall_latency.get("latency_grade_counts")
                        or {"warning": 0, "info": 0}),
                    # evo-add-api-stall-request-detail 1.4：逐停滞明细数组与
                    # 停滞轮请求体积合计（同 stats 附着产物；既有聚合字段
                    # 名称与语义不变，读侧缺键按无明细/0 处理）。
                    "stall_details": _stall_details_out,
                    "latency_stall_bytes_total": float(_stall_bytes_total),
                    # evo-add-impl-env-blocker-stop-loss 2.1：任务进度停滞
                    # 注记（未观测/能力缺失为 None——与 remaining_tasks 同型）
                    "task_stall": _task_stall_note,
                }
                # evo-text-turn-inflation-response 1.1：终局回填来源标注
                # （仅回填行携带；正常逐消息累计行不落该键——消费侧以键
                # 在场区分，非零逐消息累计路径行为不变）。
                if _usage_source is not None:
                    _metrics_ctx["usage_source"] = _usage_source
                _metrics_line = {"type": "run_metrics", **_metrics_ctx}
                if _usage_missing_note is not None:
                    _metrics_line["usage_missing"] = _usage_missing_note
                append_run_line(run_file, _metrics_line)
                if _usage_missing_note is not None:
                    self.logger.warning(
                        "agent_runner",
                        f"run {run_id}: 击杀且无 CLI result——token/cost 用量"
                        f"缺失（transcript_bytes="
                        f"{_usage_missing_note['transcript_bytes']}, "
                        f"turns={_usage_missing_note['turns']}），详见 run_"
                        f"metrics 行 usage_missing 注记",
                        {"run_id": run_id, "usage_missing": _usage_missing_note},
                    )
                # 日志侧也落一份（与既有的 _log_run_metrics 同源，
                # dashboard 读侧按 metric_type==run_metrics 增量索引）
                self.logger.info(
                    "agent_runner",
                    f"context metrics: turns={_turns} inp={_inp} "
                    f"peak={_peak} per_turn={_per_turn} cr={_cr} "
                    f"tools={_tools_total} text_turns={_text_turns}",
                    # 键集合与转录行同源（_metrics_ctx 单点组装，code-review
                    # item 648281e0f172）：本消费点只补 metric_type 行类型键
                    # （dashboard 读侧按 metric_type==run_metrics 增量索引）。
                    {"metric_type": "run_metrics", **_metrics_ctx},
                )
                # 超阈值诊断 WARNING（告警降噪：turns < 5 空跑跳过）
                if _turns >= 5 and _per_turn > 0:
                    from core.config import ConfigLoader as _CLT
                    # 缺省经 ConfigLoader 单点读取器取（code-review item
                    # 431081458861，与 dashboard 缺省回显视图同源）——勿再内联
                    # 字面量 200000 构成双源镜像
                    _threshold = _CLT.get_context_cost_per_turn_threshold(self.config)
                    if isinstance(_threshold, (int, float)) and _per_turn > _threshold:
                        self.logger.warning(
                            "agent_runner",
                            f"context cost per turn={_per_turn} exceeds "
                            f"threshold={_threshold} for run '{run_id}' "
                            f"—— O(N²) context structure detected",
                            {
                                "run_id": run_id,
                                "per_turn_input_tokens": _per_turn,
                                "threshold": _threshold,
                                "turns": _turns,
                            },
                        )
            except Exception as e:
                self.logger.debug(
                    "agent_runner",
                    f"context metrics落盘失败（不阻断 run 终态）: {e}",
                )
            # result 终态事件最后落盘（读线程里跳过内联写），保证是文件最后一行。
            # 读线程残留存活时不落（dict(last_result) 快照同样可能采到
            # clear+update 中间态，code-review item 48b02c8e1746）。
            if last_result and not reader_stuck:
                # code-review item 2750494abc4c：终态行落盘统一包 OSError 防护
                # （下同）——finally 段写失败会以 OSError 替换在飞的取消/冻结/
                # 判停异常，attempt 循环的专用 except 接不住，终止整个重试链的
                # 收口语义退化为普通失败。留痕写失败仅 WARNING 不阻断。
                try:
                    append_run_line(run_file, dict(last_result))
                except OSError as e:
                    self.logger.warning(
                        "agent_runner",
                        f"result 终态行落盘失败（不阻断 run 终态）: {e}",
                    )
            # add-run-cancel D2：cancelled 终态行在 join 之后落盘（result 行后），
            # 保证 cancelled 行是文件最后一行（终态后置既有次序）。
            if cancel_error is not None:
                try:
                    append_run_line(run_file, {
                        "type": "cancelled",
                        "reason": cancel_error.reason,
                        "by": cancel_error.by,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError as e:
                    self.logger.warning(
                        "agent_runner",
                        f"cancelled 终态行落盘失败（不阻断取消收口）: {e}",
                    )
                # 取消已在轮询环内消费：run 收尾清理旗标防泄漏（幂等；
                # _execute_agent 层的 _cancel_clear 亦会兜底）。
                self._cancel_clear(base_run_id)
            # add-freeze-stop-inflight-agents D1：frozen-terminated 终态行与
            # cancelled 行同位置（finally 内、join 之后、result 行后）——保证
            # 为文件末行级终态（run_metrics 行在终态行之前追加是既有常态、
            # 不属于终态事件，不影响 classify_run 的末行判定；MUST NOT 把
            # run_metrics 调到终态行之后，否则文件末行不再是终态）。
            if frozen_error is not None:
                try:
                    append_run_line(run_file, {
                        "type": "frozen-terminated",
                        "reason": frozen_error.reason,
                        "by": frozen_error.by,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError as e:
                    self.logger.warning(
                        "agent_runner",
                        f"frozen-terminated 终态行落盘失败（不阻断冻结收口）: {e}",
                    )
            # evo-add-run-stop-loss 2.1：stall-budget-terminated 终态行与
            # cancelled / frozen-terminated 同位置（join 后、result 行后），
            # 保证为文件末行级终态；命中判据与统计快照入行可审计（判停
            # 不新增 admin 告警，run 转录即唯一落点）。
            if stall_error is not None:
                # 锚点 C（add-turn-limit-anchor-c D1）：停滞判停强杀收口前的
                # WIP 保全（code-review item c162e63ba9b2）：此刻子进程已 kill
                # （轮询环 stall 分支）、读线程已 join（finally 语义保证
                # worktree 静默可证明），对齐超时/turn-limit 两锚点的调用时序
                # （kill 前提交可能纳入半写文件/撞 index.lock）；anchor 用独立
                # 的 ANCHOR_STALL_BUDGET 使提交消息可归因真实诱因（不再误标
                # turn-limit）。失败降级不阻断判停收口。
                self._wip_checkpoint_on_forced_kill(
                    spec_name, cwd, anchor=ANCHOR_STALL_BUDGET)
                try:
                    append_run_line(run_file, {
                        "type": "stall-budget-terminated",
                        "criterion": stall_error.criterion,
                        "detail": stall_error.detail,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })
                except OSError as e:
                    self.logger.warning(
                        "agent_runner",
                        f"stall-budget-terminated 终态行落盘失败（不阻断判停收口）: {e}",
                    )
            # dsh 会话归档登记（add-dsh-session-title-archive 3.3）：终态
            # session_id 逐 attempt 登记进 base run_id 键下的列表
            #（_register_dsh_session_id；fix-dsh-tidy-attempt-sessions：多次
            # attempt 各 spawn 独立 dsh 会话，列表追加不覆盖）。置于 finally
            # 内收尾（code-review item 1930eb601d4a）：原五条强杀 raise 之前
            # 的函数体登记点覆盖不到轮询环 except 分支末尾的原样 re-raise——
            # 异常在 finally 执行完毕后直接向外传播，控制流不再到达函数体
            # 登记段，被崩溃终止的 run 已 spawn 的 dsh 会话漏归档（终态收尾
            # _dsh_session_tidy_on_terminal 按「登记无键=从未 spawn」静默零
            # 动作）。finally 对全部退出路径生效：cancel/frozen/stall/timeout/
            # turn-limit 五条强杀收口与轮询环崩溃路径统一覆盖，且仍处五条
            # raise 传播必经之路（item 184d64b6c0a6「上移到强杀 raise 之前」
            # 的意图不回退）。reader_stuck 同口径守护（对齐下方
            # observed_result）：读线程残留存活时不消费共享 last_result，
            # None 占位走「键在值 None」WARN 面。None 一并登记（消费侧据此
            # 留痕，区别于键不在=从未 spawn 的零动作）。登记幂等（同 id
            # 去重）且纯观测（纯内存 dict 操作无 I/O），MUST NOT 影响任何
            # 终态语义。
            _kill_session_id = (
                last_result.get("session_id")
                if last_result and not reader_stuck else None)
            self._register_dsh_session_id(run_id, _kill_session_id)
            # 产物文件可能因崩溃等遗留为"活动但不再增长"，清理时按时间淘汰即可

        if cancel_error is not None:
            raise cancel_error

        if frozen_error is not None:
            # add-freeze-stop-inflight-agents D1：冻结终止独立异常通道——
            # 不重试、不计秒挂、不触发 provider 切换（与 RunCancelledError
            # 并列的收口语义），dispatch 侧据此写 _frozen_hold 而非
            # _cancelled_hold。
            raise frozen_error

        if stall_error is not None:
            # evo-add-run-stop-loss 2.1：停滞判停独立异常通道——不重试、不计
            # 秒挂、不触发 provider 切换、不触发 in-place retry 重派（与
            # RunCancelledError / FrozenTerminatedError 并列的收口语义），
            # attempt 循环侧据此置 stall_budget_flag 终止整个重试链。
            raise stall_error

        if timeout_error is not None:
            # 锚点 C（add-turn-limit-anchor-c D1）：超时强杀收口前的 WIP 保全。
            # 此刻子进程已 kill、读线程已 join（finally 语义保证 worktree 静默可
            # 证明），先保全未提交现场再 append_run_error——失败降级不阻断收口；
            # anchor 用独立的 ANCHOR_TIMEOUT 使提交消息可归因真实诱因（不再误标
            # turn-limit，code-review item 3a3430b79c63）。
            self._wip_checkpoint_on_forced_kill(
                spec_name, cwd, anchor=ANCHOR_TIMEOUT)
            try:
                append_run_error(run_file, timeout_error, returncode)
            except OSError as e:
                self.logger.warning(
                    "agent_runner",
                    f"timeout 终态错误行落盘失败（不阻断收口）: {e}",
                )
            _fw_exc = RuntimeError(
                f"claude CLI {timeout_error}"
                + (f" | latency: {latency_summary_text}" if latency_summary_text else ""))
            # 结构化框架终止标记（code-review item eab683eabeec）：
            # _record_signal_kill_or_label 据此先行短路，不再依赖错误文案子串。
            _fw_exc.framework_terminate = True
            raise _fw_exc

        if turn_limit_error is not None:
            # 锚点 C（add-turn-limit-anchor-c D1）：turn-limit 强杀收口前的 WIP
            # 保全——零提交型 run（builtin a1 84min 未提交工作滞留 worktree）的
            # 现场保全点，后续 attempt resume 或降级重建从该提交恢复。
            self._wip_checkpoint_on_forced_kill(spec_name, cwd)
            try:
                append_run_error(run_file, turn_limit_error, returncode)
            except OSError as e:
                self.logger.warning(
                    "agent_runner",
                    f"turn-limit 终态错误行落盘失败（不阻断收口）: {e}",
                )
            _fw_exc = RuntimeError(
                f"claude CLI {turn_limit_error}"
                + (f" | latency: {latency_summary_text}" if latency_summary_text else ""))
            # 结构化框架终止标记（code-review item eab683eabeec）：
            # _record_signal_kill_or_label 据此先行短路，不再依赖错误文案子串。
            _fw_exc.framework_terminate = True
            raise _fw_exc

        # code-review item 48b02c8e1746：读线程残留存活时统一以 unobserved
        # 口径收口——不消费共享 last_result（None 占位，与「无 result 事件」
        # 路径同形）。
        observed_result = None if reader_stuck else last_result
        output = observed_result.get("result", "") if observed_result else ""
        # code-review item 36b4f158ce71：reader_stuck（observed_result=None）时
        # turns 同样按 unobserved 口径取 0，防 AttributeError 冒泡出 _run_agent
        # 把 rc==0 的 run 误判失败 / 丢失 rc!=0 异常上的归因属性。
        turns = observed_result.get("num_turns", 0) if observed_result else 0
        session_id = observed_result.get("session_id") if observed_result else None
        # dsh 会话登记已上移到五条强杀 raise 之前的 kill-guard 段（code-review
        # item 184d64b6c0a6，覆盖被击杀 run 的归档投递；登记同 id 幂等去重），
        # 本常规路径不再重复登记；此处提取仅供返回元组（run_session_id）与
        # 续跑提取消费。

        if returncode != 0:
            # error-attribution-denoise（D5）：拼装 error 前过滤 CLI stderr 诊断
            # 噪音行（v2.1.233+ 每请求写入 `[claude-code:...]`、与死因无关），避免
            # 死因被系统性误标。过滤后无剩余内容 → 回退 `Exit code: {returncode}`。
            # run 产物 jsonl 的 stderr 原始事件保持不过滤（取证现场完整）。
            if stderr_reader_stuck:
                # code-review item 8e5399221795：stderr 读线程未退出时不迭代共享
                # deque（与上方 last_result 的 reader_stuck 同口径）——按空 stderr
                # 收口并在文本注明读线程未退出，防 deque mutated during iteration
                # 顶替真实 rc!=0 死因。空列表对齐超时/强杀路径「不携带 stderr」
                # 的既有形态。
                effective_lines = []
                error_msg = (
                    f"Exit code: {returncode} "
                    f"(stderr reader thread did not exit; stderr unobservable)"
                )
            else:
                effective_lines, error_msg = self._denoise_stderr(
                    stderr_lines, returncode)
            try:
                append_run_error(run_file, error_msg, returncode)
            except OSError as e:
                self.logger.warning(
                    "agent_runner",
                    f"CLI 失败错误行落盘失败（不阻断收口）: {e}",
                )
            exc = RuntimeError(
                f"claude CLI failed: {error_msg}"
                + (f" | latency: {latency_summary_text}" if latency_summary_text else ""))
            # fix-provider-transient-backoff（D2）：异常携带**原始** stderr 信号与
            # result 事件存在性，供 attempt 循环瞬断判定——判定不得读降噪后的
            # error 文本反推（unrecognized_model 已被过滤），必须用原始信号。
            # 超时/强杀路径（timeout_error/turn_limit_error）不携带（空列表），
            # 保证超时卡死不被误判为瞬断。
            exc.stderr_lines = (
                [] if stderr_reader_stuck else list(stderr_lines))
            exc.has_result = bool(observed_result)
            exc.exit_code = returncode
            # evo-code-fix-api-timeout-salvage 1.1：api_timeout 布尔标记挂异常
            # （判别在 runner 层一次完成，车道层只读标记，design D1）；
            # 不改变既有异常消息文本。
            exc.api_timeout = is_api_timeout_signature(observed_result)
            # evo-add-code-review-ratelimit-resume 1.1：429 归因双源（design
            # 归因双源）——result 事件的限流信号随异常下发（对齐 exc.api_timeout
            # 先例：归因素材在 runner 层一次挂载，车道层只读不重复解析）。
            # stderr 经 _denoise_stderr 降噪后只剩 "Exit code: 1"（429 文案在
            # result 事件的 api_error_status/result 字段），车道层文本分类恒
            # False——意图登记以此双字段回退判 429。last_result 缺失（崩溃/
            # 强杀路径无 result 事件）None/"" 占位，回退判定自然不命中。
            exc.api_error_status = (
                observed_result.get("api_error_status")
                if observed_result else None
            )
            exc.result_text = (
                str(observed_result.get("result") or "")
                if observed_result else ""
            )
            # evo-add-codefix-conn-error-cooldown 1.2：连接类 api_error 布尔挂
            # 异常（对齐 exc.api_timeout 先例：判别在 runner 层一次完成，车道
            # 层只读标记不重复解析，design D1）。判据三条件 =
            # terminal_reason=='api_error' + exit_code!=0 + result_text 命中
            # code-fix 车道本地连接类词表（MUST NOT 扩充共享
            # SWITCH_ERROR_CONN_PATTERNS——扩充即改变 spec/impl 车道切换行为）；
            # 不读 stderr（unrecognized_model 是每 run 定噪行，裸匹配等价
            # 「exit 1 即命中」）。与 api_timeout 可同时为真（api_error 是其
            # 宽判分支），互不掣肘（design D2）。
            exc.conn_error = is_code_fix_conn_error(observed_result, returncode)
            raise exc

        # D5: 终态语义校验前置 —— rc==0 但 last_result 标记为 error 时仍判失败
        # （Claude CLI 可能把 API 错误包装成 result/success 终止事件且 exit 0）
        if observed_result:
            result_is_error = observed_result.get("is_error", False)
            result_subtype = observed_result.get("subtype", "success")
            if result_is_error or result_subtype in ("error", "error_during_execution"):
                err_text = observed_result.get("result", "") or f"is_error={result_is_error}, subtype={result_subtype}"
                try:
                    append_run_error(
                        run_file,
                        f"API error disguised as success: {err_text}",
                        returncode,
                    )
                except OSError as e:
                    self.logger.warning(
                        "agent_runner",
                        f"伪装成功错误行落盘失败（不阻断收口）: {e}",
                    )
                raise RuntimeError(
                    f"claude CLI rc==0 but result indicates error: {err_text}"
                    + (f" | latency: {latency_summary_text}" if latency_summary_text else ""))

        # add-cost-observability（D1）：从 stream-json 终态 result 事件提取 usage 与
        # 成本字段；失败/异常路径上 _run_agent 已抛错，此处仅成功终态能拿到 usage。
        usage_info = self._extract_usage_info(observed_result)
        if event_projector is not None and isinstance(observed_result, dict):
            # add-dsh-adapter-integration 4.2：投影管线的 result 事件携带
            # usage_source（available=step_end 求和 / unavailable=降级）→
            # 随 usage_info 流转供 _log_run_metrics 落 usage_source 指标；
            # claude 恒等路径无投影器、result 无该键，零改动。
            if observed_result.get("usage_source") is not None:
                usage_info["usage_source"] = observed_result["usage_source"]
        # evo-api-stall-signal-grading 1.3：stats 随返回 tuple 携带（stall_latency
        # 为 run 末延迟摘要同一 stats 结果——禁止二次采样；延迟摘要计算失败时
        # 为零样本回退 dict），供成功调用点传 _finalize_success → _log_run_metrics，
        # 消除成功终态日志行 0/0/None 回退。
        return output, turns, session_id, usage_info, stall_latency

    def _read_stream_events(
            self, run_id, run_file, stderr_lines, event_projector,
            adapter, turn_count, last_result, context_metrics,
            tool_metrics, latency_state, stall_cfg, base_run_id,
            _stall_provider_state, _req_bytes_state, proc, spawn_spec,
            stream, is_stderr: bool) -> None:
        """stdout/stderr 读线程事件处理段（原 `_run_agent` 内联闭包等价搬移）。

        code-review item 0306af7e1ac7：闭包自由变量（attempt 级共享可变态
        容器与 spawn 上下文）经同名形参显式传入（`_task_stall_observe` 传参
        先例），语句次序、求值顺序、短路求值与异常传播路径逐字保持——转录
        事件行落盘次序、usage/工具直方图/延迟采样/停滞明细各旁路与读线程
        死亡快速失败（reader_death）契约均不改变；共享态全部经容器传引用，
        无 nonlocal 重绑定，MUST NOT 提升为 self 实例属性（跨 run 泄漏）。
        run_metrics 行与终态行的行序契约（权威测试
        test_run_claude_poll_loop_crash_writes_error_terminal）不在本段——
        本段只写转录事件行，行序由单读线程内语句次序决定，逐字保持。
        """

        try:
            for line in iter(stream.readline, ""):
                line = line.rstrip("\n")
                if not line.strip():
                    continue
                if is_stderr:
                    # stderr 噪声：不保证是 JSON，一律按 stderr 兜底写入
                    stderr_lines.append(line)
                    # [fenix-ignore:5b11d43a8406] append_run_line 已按行字节长分路（run_files.py item 29df176ff441）：>4KiB 行走单次 os.write(O_APPEND)，≤4KiB 行不超 TextIOWrapper 缓冲恒单次 raw write，超长 stderr 行不再被拆分撕裂
                    append_run_line(run_file, {"type": "stderr", "line": line})
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    # 投影管线下解析失败由 ingest 计坏事件（json_parse_failed，
                    # 原始行已入 dump 旁路）；claude 恒等路径维持原 stderr
                    # 兜底事件形态。
                    entry = None
                if event_projector is not None:
                    # add-dsh-adapter-integration 2.1：有状态投影管线——
                    # 1 行 → 0/1 投影事件（投影契约，fixtures 测试锁定）；
                    # 空列表 = 全忽略（等价 claude 路径的 continue）。
                    _projected = event_projector.ingest(line, entry)
                    if not _projected:
                        continue
                    entry = _projected[-1]
                    # 投影产物判型兜底（code-review item ad45fa036eac）：
                    # adapter 契约下投影器恒产 dict 事件，但契约回归时单个
                    # 非 dict 投影事件会穿过本分支直达转录写盘块，
                    # entry.get("type") 抛 AttributeError 命中外层 except、
                    # 按 e63cd8072306 契约 SIGKILL 整个在飞 run——防御粒度
                    # 与下方 claude 恒等路径（item e1675875b20b「单事件异常
                    # 不得终止读线程」）对齐：非 dict 归一为 stderr 兜底事件。
                    if not isinstance(entry, dict):
                        entry = {"type": "stderr", "line": line}
                else:
                    # 行级判型兜底（code-review item e1675875b20b）：合法
                    # JSON 但非 dict 非 None 的行（123/true/"str"/[...]）
                    # 与解析失败 None 同样归一为 stderr 兜底事件——否则
                    # 直达下方转录写盘块后 entry.get("type") 抛
                    # AttributeError 命中外层 except，单行即令 stdout 读
                    # 线程死亡并按 e63cd8072306 契约 kill 整个 run。与
                    # message/usage/content 字段级防御同粒度：单事件异常
                    # 不得终止读线程。
                    if not isinstance(entry, dict):
                        entry = {"type": "stderr", "line": line}
                if isinstance(entry, dict):
                    # add-harness-adapter-layer 3.1：落盘前经 adapter 归一
                    # （claude 为恒等映射；thinking_tokens 遥测噪音返回空
                    # 列表不落盘——fix-fenix-token-waste 原地 continue 平移。
                    # 投影管线下的 entry 已是投影产物，不再过恒等归一）
                    if event_projector is None and not adapter.normalize_event(entry):
                        continue
                    if entry.get("type") == "assistant":
                        # turn_count 不在此递增：后移到本事件转录行落盘
                        # 之后（下方 os.write 返回处）——停滞观测
                        # （_task_stall_observe）以转录文件为增量源
                        # （TaskCompletionWatcher 逐位点读盘），先计数后
                        # 落盘留出「turn_count 已计入完成轮、完成行尚未
                        # 写盘」窗口，主循环在该窗口观测会以 last_count=0
                        # 提前预警（高负载 GIL 切换放大窗口，全量回归
                        # 可复现），随后消费完成重置锚点再警一次，破坏
                        # episode 内恰一次。落盘后递增保证「轮次 N 可见
                        # ⇒ 事件 N 已在盘上」，观测面先 poll 必先消费。
                        # fix-agent-lane-efficiency D3：逐轮累计 usage
                        # 指标（纯读侧旁路）。来源：assistant 事件的
                        # message.usage（与转录同源），不用 CLI
                        # result.modelUsage（D3 记账段证实矛盾）。
                        # message 本体判型（code-review item 8497e815fa1d）：
                        # 载体为字符串/列表等 truthy 非 dict 值时 _msg.get
                        # 抛 AttributeError 命中外层 except——stdout 读线程
                        # 死亡并误杀整个 run。与 usage/content 的单事件
                        # 防御同粒度：单事件异常不得终止读线程。
                        _msg = (entry.get("message")
                                if isinstance(entry.get("message"), dict)
                                else {})
                        # usage 载体判型（code-review item 75cccc229407）：
                        # 载体为字符串/列表/数值等 truthy 非 dict 值时
                        # _usage.get 抛 AttributeError 命中外层 except——
                        # stdout 读线程死亡并误杀整个 run。与 message/
                        # content 载体判型同粒度：非 dict 一律按空 usage
                        # 处理（计 0），防御承诺覆盖载体形态。
                        _usage = (_msg.get("usage")
                                  if isinstance(_msg.get("usage"), dict)
                                  else {})
                        # usage 字段级防御（code-review item 3a3c7edfa67b）：
                        # 畸形值（非数值字符串/嵌套 dict）令 int() 抛
                        # ValueError/TypeError 会命中外层 except 终止整个读
                        # 线程——此后该 run 全部 stdout 事件（含 result 终态）
                        # 不再落盘，且 stdout 管道无人排水。单事件按 0 计 +
                        # DEBUG 留痕，与逐行 JSONDecodeError 防护同粒度。
                        try:
                            _inp = int(_usage.get("input_tokens") or 0)
                            _cr = int(
                                _usage.get("cache_read_input_tokens") or 0
                            )
                        except (TypeError, ValueError):
                            _inp = _cr = 0
                            self.logger.debug(
                                "agent_runner",
                                f"malformed usage fields, metrics"
                                f" skipped: {_usage!r}",
                                {
                                    "run_id": run_id,
                                    "event": "usage_field_malformed",
                                },
                            )
                        context_metrics["total_input_tokens"] += _inp
                        context_metrics["total_cache_read_tokens"] += _cr
                        if _inp > context_metrics["peak_input_so_far"]:
                            context_metrics["peak_input_so_far"] = _inp
                        context_metrics["context_peak_tokens"] = (
                            context_metrics["peak_input_so_far"]
                        )
                        # evo-add-codefix-digest-cost-metrics 1.1：工具
                        # 构成逐事件累计（纯读侧旁路）。content 畸形/
                        # 缺失按「无工具文本行」计（防御与 usage 同粒度
                        # ——单事件异常不得终止读线程）。
                        _content = _msg.get("content")
                        _has_tool_use = False
                        if isinstance(_content, list):
                            for _blk in _content:
                                if (isinstance(_blk, dict)
                                        and _blk.get("type") == "tool_use"):
                                    _has_tool_use = True
                                    _tname = str(_blk.get("name") or "unknown")
                                    tool_metrics["tool_uses"][_tname] = (
                                        tool_metrics["tool_uses"].get(_tname, 0) + 1
                                    )
                        if not _has_tool_use:
                            tool_metrics["text_turns"] += 1
                    if entry.get("type") == "result":
                        # 记录最后一个 result 事件（含 num_turns / result 文本 / session_id）；
                        # 落盘推迟到读线程 join 后，保证 result 终态是文件最后一行
                        # （并发 stderr 噪声不会落在其后，Dashboard 状态分类不受干扰）
                        last_result.clear()
                        last_result.update(entry)
                        continue
                    # fix-agent-lane-efficiency D1：子代理启动失败可见化。
                    # 子代理（Explore/general-purpose/Plan）以 model_not_found /
                    # 认证失败 / 启动期错误终止时，claude CLI 在流中落
                    # task_notification 事件（summary 含子代理类型与错误类别）。
                    # 纯读侧捕获：落显式 WARNING（含 run_id、子代理类型、错误
                    # 原文摘要），MUST NOT 改变本 run 终态判定、MUST NOT 改变
                    # 事件处理时序（与 D3 指标同模式——只读日志旁路）。
                    if entry.get("type") == "task_notification":
                        _tsum = str(entry.get("summary") or "")
                        if _tsum and any(
                            _sig in _tsum
                            for _sig in (
                                "model_not_found",
                                "HTTP 404",
                                "authentication",
                                "auth_error",
                                "startup",
                                "启动",
                                "not exist",
                                "may not have access",
                            )
                        ):
                            self.logger.warning(
                                "agent_runner",
                                f"subagent startup failure detected: {_tsum[:400]}",
                                {
                                    "run_id": run_id,
                                    "event": "subagent_startup_failure",
                                    "summary": _tsum[:400],
                                },
                            )
                    # 延迟样本采集：tool_result → assistant = 一次 API 往返
                    # （tool_result 按 _entry_is_tool_result 统一识别：真实
                    # stream-json 转录以 user 事件包裹 tool_result block
                    # 承载，兼容顶层 tool_result 事件）
                    e_ts = AgentRunner._parse_event_timestamp(entry)
                    if AgentRunner._entry_is_tool_result(entry):
                        latency_state["tool_result_seen"] += 1
                        if e_ts is not None:
                            latency_state["last_tool_result_ts"] = e_ts
                    elif entry.get("type") == "assistant":
                        latency_state["assistant_seen"] += 1
                        if e_ts is None:
                            latency_state["assistant_missing_ts"] += 1
                        if (e_ts is not None
                                and latency_state["last_tool_result_ts"] is not None):
                            _sb_sample = (
                                e_ts - latency_state["last_tool_result_ts"])
                            latency_state["samples"].append(_sb_sample)
                            latency_state["last_tool_result_ts"] = None
                            # evo-add-run-stop-loss 2.1：停滞预算样本旁挂
                            # 采集（run 级累积、不随 attempt 重置；reader
                            # 单写者，内部异常仅 WARNING 不阻断读流）。
                            # 关闭态门控（code-review item a7892369a712）：
                            # stall_cfg=None 时不建态、不采样、零锁开销，
                            # 兑现 stall_cfg 读取处注释的零开销承诺。
                            if stall_cfg is not None:
                                self._stall_budget_record_sample(
                                    base_run_id, _sb_sample)
                            # evo-add-api-stall-request-detail 1.1：停滞
                            # token 可用性判定（取本 assistant 事件已解出
                            # 的 _inp/_cr，与累计旁路同源——复核确认
                            # _stall_ctx 填充路径无缺陷，恒 0 根因是网关
                            # 逐消息不回传 usage）。至少一个非零 → 保留
                            # 真实值 + usage_source="assistant_usage"；
                            # 缺失或逐消息全零 → 字段置 null +
                            # usage_source="unavailable"。MUST NOT 用 0
                            # 冒充真实用量（「无数据」与「真实值为 0」
                            # 必须可区分）。
                            if _inp > 0 or _cr > 0:
                                _stall_inp = _inp
                                _stall_cr = _cr
                                _stall_src = "assistant_usage"
                            else:
                                _stall_inp = None
                                _stall_cr = None
                                _stall_src = "unavailable"
                            # evo-add-api-stall-request-detail 1.2：请求
                            # 体积快照（读线程逐行落盘处累计；本迭代样本
                            # 完成早于本行写盘，故当前值=截至该轮请求发出
                            # 前已落盘的累计字节）。累计器不可用（None）
                            # 时快照 None。
                            _req_bytes = _req_bytes_state["total"]
                            # evo-add-api-stall-request-detail 1.3：逐停滞
                            # 明细采集——独立于下方 >120s 告警分支，覆盖
                            # 全部 >60s 停滞轮（含 (60,120] 不产事件的
                            # 区间），与 latency_stalls 计数同口径。round
                            # 取有效样本数；ts 存绝对 epoch 秒；offset_s
                            # 由读线程 join 后的收尾块用 ts - started_at
                            # 补算（started_at 于读线程启动后才赋值，读
                            # 线程内直接引用存在 UnboundLocalError 窗口，
                            # MUST NOT 在此计算）。
                            if _sb_sample > LATENCY_STALL_SECONDS:
                                latency_state["stall_details"].append({
                                    "round": len(
                                        latency_state["samples"]),
                                    "ts": e_ts,
                                    "duration_s": _sb_sample,
                                    "request_bytes": _req_bytes,
                                    "input_tokens": _stall_inp,
                                    "cache_read_input_tokens": _stall_cr,
                                    "usage_source": _stall_src,
                                })
                            # evo-add-api-stall-observability 1.2：单次
                            # API 往返停滞的期内时点 WARNING（纯读侧旁
                            # 路）。阈值 STALL_ROUND_WARN_SECONDS（120s，
                            # 期内告警线）与统计口径 LATENCY_STALL_SECONDS、
                            # 判停计入线 RUN_STALL_ROUND_SECONDS 同值不
                            # 同义，严禁合并复用。超线样本在完成时点即时
                            # 留痕（补足「只有聚合数、无逐次现场」）；
                            # 不 kill、不重派、不触发人工告警（运行中
                            # 约束不变，evo-add-api-stall-disposition-
                            # closeout 5：升级信号由 run 收尾后
                            # AdminMonitor 检测面按终态 run_metrics 行的
                            # latency_max 写 api_round_stall_escalated，
                            # 不新增运行中打断），样本与 stats 结果与
                            # 不加告警时逐字段一致。
                            if _sb_sample > STALL_ROUND_WARN_SECONDS:
                                # evo-api-stall-signal-grading 1.2：先分级
                                # 再落日志。streak 口径（design 补约定）：
                                # latency_state["samples"] 尾部连续
                                # >STALL_ROUND_WARN_SECONDS 样本数（遇
                                # ≤120s 样本重置计数，含当前轮）；
                                # classify_round_stall 保持纯函数，规则
                                # 单轮 >300s → warning-escalated、连续
                                # ≥2 轮 → warning、其余孤立单轮 → info
                                # （INFO 只计数、不打 WARNING）。事件名
                                # 仍 api_round_stall，context 增 grade。
                                _stall_streak = 0
                                for _s in reversed(latency_state["samples"]):
                                    if _s > STALL_ROUND_WARN_SECONDS:
                                        _stall_streak += 1
                                    else:
                                        break
                                _stall_grade = classify_round_stall(
                                    _stall_streak, _sb_sample)
                                # evo-add-api-stall-disposition-closeout
                                # 3.1：context 补归因证据字段——当轮上下文
                                # 规模（本 assistant 事件 message.usage 的
                                # input_tokens / cache_read_input_tokens，
                                # 同 iteration 已由 usage 旁路解出）与
                                # provider（provider_marker 惰性读缓存）。
                                # 纯留痕扩展：不改分级判定与计数。
                                if not _stall_provider_state["read"]:
                                    _stall_provider_state["provider"] = (
                                        self._run_provider_marker_name(
                                            run_file))
                                    _stall_provider_state["read"] = True
                                _stall_ctx = {
                                    "run_id": run_id,
                                    "event": "api_round_stall",
                                    "latency_round": len(
                                        latency_state["samples"]),
                                    "latency_max": _sb_sample,
                                    "grade": _stall_grade,
                                    # evo-add-api-stall-request-detail
                                    # 1.1：语义修正——可得填真实值，
                                    # 不可得置 null 并标注来源（替代原
                                    # 静默写 0 的形态）。
                                    "input_tokens": _stall_inp,
                                    "cache_read_input_tokens": _stall_cr,
                                    "usage_source": _stall_src,
                                    # evo-add-api-stall-request-detail
                                    # 1.2：该轮请求体积（prompt 体积代理；
                                    # 不可得为 null，事件不因缺失丢弃）。
                                    "request_bytes": _req_bytes,
                                    "provider": _stall_provider_state[
                                        "provider"],
                                }
                                if _stall_grade == "info":
                                    latency_state["grade_counts"]["info"] += 1
                                    self.logger.info(
                                        "agent_runner",
                                        f"run {run_id}: API round-trip stall: "
                                        f"{_sb_sample:.1f}s (round #"
                                        f"{len(latency_state['samples'])} > "
                                        f"{STALL_ROUND_WARN_SECONDS:.0f}s)",
                                        _stall_ctx,
                                    )
                                else:
                                    latency_state["grade_counts"]["warning"] += 1
                                    self.logger.warning(
                                        "agent_runner",
                                        f"run {run_id}: API round-trip stall: "
                                        f"{_sb_sample:.1f}s (round #"
                                        f"{len(latency_state['samples'])} > "
                                        f"{STALL_ROUND_WARN_SECONDS:.0f}s)",
                                        _stall_ctx,
                                    )
                            elif in_round_stall_info_band(_sb_sample):
                                # evo-add-run-stall-budget-warning 1.2：
                                # 60~120 秒轮旁路计数——仅累加
                                # grade_counts["info"]，保持无逐轮事件行、
                                # 不进 classify_round_stall（既有 streak/
                                # 分级口径零改动，防 60~120s 连续样本把
                                # 「孤立 120~300s 轮」的 streak 续成既有
                                # 语义外逐轮 warning 行，见
                                # in_round_stall_info_band 区间注记）。
                                # 区间判定走 latency.py 单源函数。
                                latency_state["grade_counts"]["info"] += 1
                # code-review item c6a2b45a214d：转录事件透传改单次
                # os.write(O_APPEND) 落盘。assistant/tool_result 事件常超
                # append_run_line 的 TextIOWrapper 内部缓冲（约 8KiB）——
                # 超缓冲行被分发为多次 raw write，与 stderr 读线程及轮询环
                # 事件（timeout_extension/turn_extension/run_metrics）交错
                # 产生半行 JSON，被交错的转录事件（含 result/终态素材）静默
                # 丢失。单 syscall 写入由内核 inode 锁对并发写者串行化，整行
                # 原子落盘；不做截断——salvage 依赖转录末轮完整 fenced JSON，
                # 截断会破坏结果捞回（_GATE_ERROR_TRUNCATE 口径仅适用门禁
                # 事件文案）。OSError 与 append_run_line 同契约向上抛给
                # 外层读线程兜底 except（记 WARNING + 快速收口）。
                _line = (json.dumps(entry, ensure_ascii=False)
                         + "\n").encode("utf-8")
                # evo-add-api-stall-request-detail 1.2：转录行字节累计
                # （request_bytes 采集源）。仅 stdout 转录行经此处——
                # stderr 噪声行在上方 continue 分流，不计入。累计异常按
                # None 降级（此后累计恒 None），事件/明细不因体积缺失
                # 丢弃；单条目赋值，不影响下方写盘路径。
                try:
                    _req_bytes_state["total"] += len(_line)
                except Exception:
                    _req_bytes_state["total"] = None
                _fd = os.open(run_file,
                              os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
                try:
                    while _line:
                        _line = _line[os.write(_fd, _line):]
                finally:
                    os.close(_fd)
                if entry.get("type") == "assistant":
                    turn_count[0] += 1
        except Exception as e:
            # 读取线程异常不应导致主流程崩溃；半成品产物仍可被 Dashboard 读取。
            # 但不零痕迹（code-review item 2fffcc8e3be1）：与模块内「失败记
            # warning 不阻断」惯例一致，留一条含 run_id 的可审计日志，避免
            # 排查时只能靠 run 文件提前停止增长反推夭折原因。
            self.logger.warning(
                "agent_runner",
                f"read stream thread aborted: {e!r}",
                {
                    "run_id": run_id,
                    "is_stderr": is_stderr,
                    "event": "read_stream_thread_error",
                },
            )
            # code-review item e63cd8072306：stdout 读线程死亡后该 run 的
            # stdout 管道无人排水，claude 子进程在管道缓冲写满后阻塞，轮询
            # 环只看 poll() 与超时——run 将一直挂到 supervision deadline
            #（还可被 timeout extension 再延长）才被强杀，整轮算超时失败。
            # 此处立即 kill 把「读流异常」降级为快速失败：轮询环下一轮
            # poll() 观察到 rc 即按自然失败收口（含 salvage/指标/终态行）。
            # stderr 读线程死亡不 kill：stdout 仍在排水，子进程通常可照常
            # 收工，保留原「仅留痕」语义。
            if not is_stderr:
                try:
                    # 整组收割（item 0c4d156555a2 / af37e1571b36）：读线程
                    # 死亡快速失败与 stdin 喂入线程装配失败兜底同口径，经
                    # 守卫对进程组投递（工具孙进程不残留）；直杀产生的裸
                    # -9 也不再误入 _record_signal_kill_or_label 的信号死法
                    # 归因与 spec 维度信号冷却。
                    self._signal_attempt_child(
                        proc, spawn_spec.start_new_session, pal.SIGKILL,
                        caller="runner._run_agent.reader_death")
                except Exception:
                    pass


    @staticmethod
    def _denoise_stderr(stderr_lines: list, returncode: int) -> tuple:
        """error 拼装前过滤 CLI stderr 诊断噪音行（error-attribution-denoise D5）。

        v2.1.233+ 每请求向 stderr 写入 `[claude-code:...]` 诊断行，与死因无关；
        按 `^[claude-code:` 前缀过滤后再取末 5 行拼接。过滤后无剩余内容 →
        回退 `Exit code: {returncode}` 形态。jsonl 中 stderr 原始事件行保持
        不过滤（取证现场完整，降噪只影响 error 文本）。

        Returns: (effective_lines, error_msg)——effective_lines 为过滤后的有效行，
        供需要原始信号的调用方复用（避免重复过滤）。
        """
        effective_lines = [
            l for l in stderr_lines if not re.match(r"^\[claude-code:", l)
        ]
        error_msg = ("\n".join(effective_lines[-5:])[:500] if effective_lines
                     else f"Exit code: {returncode}")
        return effective_lines, error_msg

    @staticmethod
    def _parse_transient_backoff_schedule(raw: str) -> list:
        """解析原地退避序列为正整数列表（fix-provider-transient-backoff D1）。

        配置键 `agents.transient_backoff_schedule`，逗号分隔的秒序列，
        如 "30,60,120" → [30, 60, 120]。非法元素静默跳过，全非法回退
        缺省 [30,60,120]。序列长度即原地重试预算上限。
        """
        DEFAULT_SCHEDULE = [30, 60, 120]
        if not raw or not isinstance(raw, str):
            return DEFAULT_SCHEDULE
        result = []
        for part in raw.split(","):
            part = part.strip()
            try:
                val = int(part)
                if val > 0:
                    result.append(val)
            except (ValueError, TypeError):
                continue
        return result if result else DEFAULT_SCHEDULE


    # attempt 存活探测 / 超时续期基准 / 超时活性监督（improve-run-lifecycle-
    # governance）实现已迁 LivenessSupervisor 组件（core/agent_runner/liveness.py）；
    # 本文件仅保留下方事件时间戳解析等本地助手。

    @staticmethod
    def _parse_event_timestamp(entry: dict) -> float | None:
        """解析 run 事件的 timestamp（ISO 字符串或 epoch 数值）；缺失返回 None。"""
        raw = entry.get("timestamp")
        if raw is None:
            return None
        # bool 是 int 子类，显式排除以免 True/False 直通成 epoch 1.0/0.0 秒
        # 假样本（与 latency._default_ts_parser 数值分支一致，契约测试样本
        # 已含 bool 用例锁定该等价性）。
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        try:
            # ISO 解析内核收拢至 timelib.parse_ts（add-timelib-consolidation-
            # layer 4.2；结尾 "Z" 归一在 parse_ts 内部处理）。naive（无时区）
            # **按本地时区解读**（timelib 唯一 naive 策略，定调 2026-09-30）
            # ——**推翻**本助手旧实现的显式 naive→UTC（fc528d7216ed 注释）：
            # 事件写侧恒为 now(timezone.utc).isoformat()（aware），naive 仅
            # 可能来自人工修补/外部工具且多为本地墙钟。
            dt = parse_ts(str(raw))
        except (ValueError, TypeError):
            return None
        return dt.timestamp() if dt is not None else None


    def _check_daily_limit(self):
        """Check and reset daily run counter."""
        today = datetime.now(timezone.utc).date()
        # 日期比较、清零、写回新日期整体同一临界区（code-review item
        # 2c8a98240097，对齐 _finalize_success 自增互斥 item 152ca97a293a）：
        # 原先「锁外判翻转 → 锁内清零 → 锁外写日期」三段式存在残余竞态——
        # 线程 A 判定翻转后、清零前，线程 B 可刚在 _finalize_success 完成一次
        # 自增，A 的清零把 B 的计数一并抹掉；A 锁外写日期的窗口还允许第三个
        # 线程再次清零。锁内二次确认日期仍为旧值再清零，与自增互斥后不再交错。
        limit = self._get_config("agents.daily_run_limit", 50)
        # 类型钳制（code-review item 6d450d30e77c）：对齐 max_retries 的既有
        # 钳制写法——配置误写成字符串/列表等类型时 ``limit > 0`` 抛 TypeError，
        # 异常沿 attempt 循环顶裸冒泡，run 收口为与真实死因（配置非法）无关的
        # 错误形态。非法值统一回落缺省 50。钳制只读静态 config（无共享可变
        # 状态），留在锁外以收窄临界区。
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        # 清零与「读取 _daily_run_count + >= limit 判定」整体同一临界区（code-
        # review item b027503bc8d2，对齐自增侧 152ca97a293a 及秒挂「判定+写入
        # 入临界区」先例 53c98a62022b）：判定留在锁外时与 _finalize_success 的
        # 锁内自增不互斥，并发收工/派发下派发线程可都读到自增前旧值而同时
        # 通过判定，daily_run_limit 软护栏被小幅越过。挪入同锁后判定与自增
        # 串行，读到的不再是自增窗口内的中间值。临界区内无阻塞操作（日期
        # 比较/清零/计数读+比较），limit 已在锁外钳制为 int、判定不抛
        # TypeError，raise 沿 with 正常释放锁。
        with self._daily_count_lock:
            if today != self._daily_reset_date:
                self._daily_run_count = 0
                # D5：AgentRunner 不另行持有第二份（转发 setter 已删）。写侧经
                # ProviderCircuit 自持锁的 set_daily_reset_date（code-review
                # item 6d95c3d83fe1）：与 _record_daily_provider_attempt 的跨天
                # 重置读改写同锁互斥，不再在 _daily_count_lock 临界区内直写其
                # 私有属性绕过封装（两锁之间本不互斥）。
                self._provider_circuit.set_daily_reset_date(today)
            if limit > 0 and self._daily_run_count >= limit:
                raise RuntimeError(f"Daily agent run limit ({limit}) reached")

    def _get_agent_model_assignment(self, agent_type: str):
        """Return (provider_dict, model_name) for agent_type, or None if unassigned.

        Wraps ConfigLoader.get_agent_model_assignment. 每次调用都从 config 重新解析，
        避免缓存状态不一致；同时保证每线程拿到独立的 env 覆盖字典。
        """
        from core.config import ConfigLoader
        return ConfigLoader.get_agent_model_assignment(self.config, agent_type)

    def provider_chain_assignment(self, agent_type: str):
        """候选链分配公开门面（code-review item 6a442ce3f62c）。

        queue 配额冻结闸门等外部消费点经本门面单跳取链（对齐
        provider_chain_freeze_report 的公开委托形态，「不穿透私有链」既有
        原则）：私有实现 _get_agent_model_assignment 重命名/调整签名时，
        本门面是唯一须同步的耦合点。
        """
        return self._get_agent_model_assignment(agent_type)

    def _maybe_supersede_model_chain_alerts(self) -> None:
        """model-chain supersede 观测点（add-provider-validation-alert-governance
        4.2，design D5）。

        触发判据两半（观测点不全不触发）：
        - 「派发成功」实测证据——本方法仅由 ``_finalize_success`` 成功终态路径
          可达（不以「配置加载成功」单条件触发，防误失效）；
        - 「校验干净加载」——当前 config 无未注册 provider 引用（公共校验单源
          collect_unregistered_provider_refs 现查，与加载路径同一实现）。

        两半齐备时对 cause=model-chain 的全部未处理告警单事务批量标记
        superseded（失效时间 + 触发观测点记录进 resolve_note），未处理计数与
        升级链引用随之扣除；无目标记录时零写回（mtime 不变，幂等可重入）。
        harness-cli 根因观测点（SPEC ① 自检态对接）按 design D5 暂不启用，
        harness-cli 根因告警留人工处置，SPEC ① 落地后自然接入。
        """
        from core.admin_store import SUPERSEDED_BY, AdminStore
        from core.config import ConfigLoader

        report = ConfigLoader.collect_unregistered_provider_refs(self.config)
        if report:
            return  # 校验不干净：观测点未全通过，不失效（修复未生效不 supersede）
        note = (
            "模型链修复生效（观测点 model-chain：provider 引用校验干净加载 + "
            "派发成功实测）——同根因未处理告警批量失效"
            f"（handled_by={SUPERSEDED_BY}，可经面板人工撤销恢复未处理）"
        )
        superseded = AdminStore(self.project_root, self.logger).supersede_by_cause(
            "model-chain", note
        )
        if superseded:
            self.logger.info(
                "agent_runner",
                f"model-chain supersede 触发：{superseded} 条同根因未处理告警批量失效"
                "（provider 校验干净加载 + 派发成功）",
            )

    def _get_agent_chain_resolution(self, agent_type: str) -> dict:
        """每角色链解析结果（add-provider-validation-alert-governance D3 判定单源）。

        Wraps ConfigLoader.get_agent_chain_resolution——「无分配 / 分配失效 /
        有效链」三态判定与加载侧同一实现，派发侧禁另立口径（design D3）。
        每次调用都从 config 重新解析（与 _get_agent_model_assignment 同款，
        避免缓存状态不一致）。
        """
        from core.config import ConfigLoader
        return ConfigLoader.get_agent_chain_resolution(self.config, agent_type)

    def _get_config(self, key: str, default=None):
        """Get a nested config value."""
        from core.config import ConfigLoader
        return ConfigLoader.get(self.config, key, default)

    def _effective_run_timeout(self, agent_type: str | None = None) -> float:
        """agent run 生效超时（per-agent-timeout-override 3.2）。

        ``agents.timeout_overrides.<agent_type>`` 存在且合法时取覆盖值，否则回退
        ``agents.run_timeout_seconds`` 全局默认；全局缺失回退 3600。
        """
        from core.config import ConfigLoader
        timeout = ConfigLoader.effective_run_timeout_seconds(self.config, agent_type)
        # add-arbiter-lane 2.1/4.1：arbiter 车道墙钟预算封顶（budget_wallclock_s，
        # 缺省 1800）——覆盖链取值后取 min，调查 run 绝不越过车道预算
        # （spec「预算耗尽升级」：超墙钟预算 → run 终止 → 半成品包升级）。
        if agent_type == "arbiter":
            try:
                budget = float(
                    ConfigLoader.get_arbiter_config(self.config).get(
                        "budget_wallclock_s")
                    or 0
                )
                if budget > 0:
                    timeout = min(timeout, budget)
            except Exception:
                pass  # 配置链故障回退覆盖链原值（fail-open）
        return timeout

    # ── impl run 轮数预算 sizing（evo-add-impl-run-budget-sizing 1.2）──────

    def _read_positive_int_override(
        self, spec_name: str, field_const: str, label: str,
    ) -> Optional[int]:
        """STATE per-spec 正整数覆写字段读取（两个覆写方法收敛单点，code-review
        item 53485e5839d3）。

        state_machine 缺失/读取异常/字段非法（bool、非正整数、非数字字符串）
        一律等价 override=None——覆写不可用不放大为 run/监督故障（spec「缺失
        STATE 访问或字段非法时等价 override=None」）。字段常量由调用方就地
        导入传入，日志前缀经 label 区分，容错规则单点维护。
        """
        try:
            if self.state_machine is None:
                return None
            entry = self.state_machine.read_one(spec_name) or {}
            raw = entry.get(field_const)
            if isinstance(raw, bool):
                return None
            if isinstance(raw, str) and raw.strip().isdigit():
                raw = int(raw.strip())
            if isinstance(raw, int) and raw > 0:
                return raw
            return None
        except Exception as e:
            self.logger.debug(
                "agent_runner",
                f"{label} 读取失败（等价 override=None）: {e}",
            )
            return None

    def _impl_turn_cap_override(self, spec_name: str) -> Optional[int]:
        """STATE per-spec 轮数上限覆写（正整数；沿 impl_run_budget_override 先例）。"""
        from core.state_machine import IMPL_TURN_CAP_OVERRIDE_FIELD
        return self._read_positive_int_override(
            spec_name, IMPL_TURN_CAP_OVERRIDE_FIELD, "impl_turn_cap_override")

    def _impl_wallclock_extension_override(self, spec_name: str) -> Optional[int]:
        """STATE per-spec 墙钟续期预算覆写（正整数；沿 impl_turn_cap_override 先例）。"""
        from core.state_machine import IMPL_WALLCLOCK_EXTENSION_OVERRIDE_FIELD
        return self._read_positive_int_override(
            spec_name, IMPL_WALLCLOCK_EXTENSION_OVERRIDE_FIELD,
            "impl_wallclock_extension_override")

    def _impl_wallclock_scale(
        self, spec_name: str | None, agent_type: str | None,
    ) -> Optional[int]:
        """实现车道 run 启动点总规模分（墙钟 sizing 档位入参，单点同源）。

        ``estimate_spec_scale`` 与轮数 sizing 同文件单点（禁止第二套
        tasks.md/交付物解析）；传入 runner Logger 实例使 WARNING 落本项目
        fenix-harness.log。仅 implementer 车道取数（fast-track 车道既有 higher 档
        加成不动，不叠加 sizing 抬升）；非实现车道/解析异常回退 None——
        None 等价「不抬升」（liveness 消费侧对 None 短路），行为与引入前
        逐位一致。

        幂等契约（design「档位幂等」）：本方法只在 run 启动点调用一次，
        返回值供同 run 全部 deadline 判定复用——禁止逐 deadline 以
        remaining_tasks 回算档位。
        """
        if agent_type != "implementer" or not spec_name:
            return None
        try:
            from core.fast_track_result import estimate_spec_scale
            return int(estimate_spec_scale(
                Path(self.project_root) / "spec" / "changes" / spec_name,
                logger=self.logger,
            ))
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"impl wallclock sizing 规模解析异常，回退不抬升: {e}",
                {"spec": spec_name},
            )
            return None

    def _remaining_tasks_now(self, spec_name: str | None) -> Optional[int]:
        """剩余未勾选任务数（parse_tasks_md 单点，与 finally run_metrics 同源）。

        design 风险条目：kill 收口路径的取数时点可能与 context metrics 略有
        偏差——以 finally 块同一取数源（``parse_tasks_md`` 经
        ``_task_progress_snapshot``）为准，保证 evidence 与 run_metrics 一致。
        tasks.md 缺失/无数字任务/读取异常 → None（观测面故障不改变判定）。
        """
        if not spec_name:
            return None
        snap = self._task_progress_snapshot(spec_name)
        return snap["unchecked"] if snap else None

    def _task_progress_snapshot(self, spec_name: str) -> Optional[dict]:
        """run 启动点任务进度快照（kill_early 进度基线，3.1；main 树口径 D4）。

        ``core.run_task_track.parse_tasks_md`` 单点正则（与 result_gate 硬门、
        ``_task_completion_blocker`` 同源——禁止第二套解析）；worktree 内
        tasks.md 未合回会滞后，main 树口径与完成度门禁判据一致。

        Returns:
            ``{"checked_ids": frozenset, "unchecked": int}``；tasks.md 无数字
            任务/读取异常时 None（guard 侧视为无基线不判不济）。
        """
        try:
            from core.run_task_track import parse_tasks_md
            all_ids, checked = parse_tasks_md(self.project_root, spec_name)
            if not all_ids:
                return None
            return {
                "checked_ids": frozenset(checked),
                "unchecked": len(all_ids) - len(checked),
            }
        except Exception:
            return None

    def _clamped_max_turns(self, default: int = 300) -> int:
        """读取 ``agents.max_turns`` 并做类型钳制（全部读点单点，DRY）。

        类型钳制（code-review item 63835b81527f）：对齐 max_retries/daily_run_limit
        的既有钳制写法——ConfigLoader.get 不做类型归一化，配置误写成字符串
        （如 max_turns: "300"）传进 _run_agent 后，轮询环 ``turn_count[0] >=
        current_turn_cap`` 在 int 与 str 之间比较抛 TypeError，run 收口为与
        真实死因（配置非法）无关的错误形态。非法值统一回落缺省 300；非正
        整数（0/负数）同为非法回落，对齐 instant_fail 系列读点的
        max(1, v) 下限钳制惯例。

        消费方 run_dispute_judge / run_spec_review / _impl_turn_budget——钳制
        块此前三处逐字复制，收敛为单点防后续单独改动产生行为漂移（code-review
        item b52339ebef51）。钳制核心为 maintenance_runs.clamp_turn_cap 纯
        函数（维护车道调用点同源；本方法保留门面形态，供不经 maintenance
        调用点的消费方与实例属性打桩使用）。
        """
        return clamp_turn_cap(self._get_config("agents.max_turns", default), default)

    def _impl_turn_budget(self, spec_name: Optional[str],
                          agent_type: Optional[str]) -> tuple:
        """实现车道 run 启动点轮数上限 sizing（1.2）+ 任务进度快照（3.1 基线）。

        生效序（design D3）：STATE ``impl_turn_cap_override``（正整数）> 规模
        推算（``suggested_turn_cap_for_scale``，enabled 且规模分严格大于
        ``full_scale_threshold`` 时抬到 max(base, suggested)）> base。推算输入
        ``estimate_spec_scale``（与 fast-track 规模预检同文件单点，禁止再造
        第二套 tasks.md/交付物解析）；传入 runner Logger 实例使 WARNING 落
        **本项目** fenix-harness.log（core/logger.py 项目归属约定）。解析异常
        WARNING 回退 base 不阻断派发。

        推算与快照仅限实现车道（``IMPL_LANE_AGENT_TYPES``）：dispute-judge /
        spec-review 等评审与裁决车道轮数维持 base、不参与推算（spec 明示，
        runner 其余 ``agents.max_turns`` 读点零改动）。启动日志记录
        base/override/effective 三元组。

        Returns:
            ``(effective_turn_cap, task_progress_snapshot)``；非实现车道返回
            ``(base, None)``（快照亦不取——守卫不消费，省一次文件读）。
        """
        base = self._clamped_max_turns()
        if agent_type not in IMPL_LANE_AGENT_TYPES or not spec_name:
            return base, None

        from core.fast_track_result import (
            get_turn_budget_sizing_config,
            suggested_turn_cap_for_scale,
        )
        cfg = get_turn_budget_sizing_config(self.config)
        override = self._impl_turn_cap_override(spec_name)

        effective: int
        if override is not None:
            effective = override
        else:
            try:
                from core.fast_track_result import estimate_spec_scale
                scale = estimate_spec_scale(
                    Path(self.project_root) / "spec" / "changes" / spec_name,
                    logger=self.logger,
                )
                effective = suggested_turn_cap_for_scale(base, scale, cfg)
            except Exception as e:
                # 规模解析异常保守回退 base，不阻断派发（spec 明示）
                self.logger.warning(
                    "agent_runner",
                    f"impl turn budget sizing 推算异常，回退 base={base}: {e}",
                    {"spec": spec_name},
                )
                effective = base

        self.logger.info(
            "agent_runner",
            f"impl turn budget sizing for '{spec_name}': "
            f"base={base} override={override} effective={effective}",
            {"spec": spec_name, "base_turn_cap": base,
             "turn_cap_override": override, "effective_turn_cap": effective},
        )
        return effective, self._task_progress_snapshot(spec_name)

    def _spec_is_frozen(self, spec_name: str) -> bool:
        """spec 是否处于人工冻结态（结构化 frozen 字段，lifecycle-hygiene 4.1）。

        state_machine 缺失/读取异常时 fail-open（返回 False）——判定故障不放大为
        run 故障，未冻结行为零变化。
        """
        try:
            if self.state_machine is None:
                return False
            entry = self.state_machine.read_one(spec_name) or {}
            return bool(entry.get("frozen"))
        except Exception:
            return False

    # ── 并行出题标记让位判据（evo-add-run-stop-loss 1.2）──────────────────

    def _parallel_plan_marker_discarded(self, spec_name: str,
                                        agent_type: str) -> bool:
        """in-place retry 重派前的让位判据（B）：planner-plan 增查并行出题标记。

        标记由 pm_engine 并行出题车道全程落盘（.fenix/verify-progress/<spec>/
        parallel_plan.json，实际枚举 dispatched/failed/discarded/completed）；
        消费侧的产物隔离（_quarantine_parallel_product → .parallel-discarded）
        与转串行收尾伴生写入 discarded——单值即覆盖「已隔离」与「已转串行」
        两类终态。命中即放弃重派：重派只会与已转道的串行出题竞跑（2026-09-25
        planner-plan 事故 -r1 复活 36 分钟形态）。

        仅 planner-plan 参与；读取回调由装配侧注入（_parallel_plan_marker_reader，
        PMEngine.__init__ 沿 result_gate 注入约定回引字段先例），本类 MUST NOT
        依赖 pm_engine 模块。未注入（缺省 None）/ 读取异常 / 标记缺失一律按
        无标记处理（fail-open，不阻断正常重试）。
        """
        if agent_type != "planner-plan":
            return False
        reader = getattr(self, "_parallel_plan_marker_reader", None)
        if reader is None:
            return False
        try:
            marker = reader(spec_name) or {}
        except Exception as e:  # noqa: BLE001 — 读取失败按无标记处理
            self.logger.warning(
                "agent_runner",
                f"并行出题标记读取失败（按无标记处理，不阻断重试）: "
                f"'{spec_name}': {e}",
            )
            return False
        return (marker if isinstance(marker, dict) else {}).get("status") \
            == "discarded"

    def _should_give_up_before_retry(self, spec_name: str, agent_type: str,
                                     check_lock: bool = True) -> bool:
        """attempt 重试前的放弃判定（fix-restart-dual-dispatch S3/S4）。

        2026-09-03 事故：双派发场景下 create 撞同名分支 fatal，attempt 循环
        sleep(5) 后换新时间戳重试成功 → 与第一梯队形成并行 run。重试前检查：
        - 锁活跃：另一个 run 已持 spec 锁，继续重试只会造出第二个并行 run
          （仅 attempt 层 create 前的既有调用点启用；check_lock=False 时跳过）；
        - 人工冻结：spec 被人为冻结（结构化 frozen 字段），自动重试必须让位；
        - **重派前状态复查（fix-verdict-dedup-resynthesis D4）**：spec 当前
          status 已迁出该 agent 的预期态（judge=testing、implementer=
          implementing，见 EXPECTED_SPEC_STATUS_BY_AGENT），或 _cancelled_hold
          取消保持态 → 人工已接管，放弃重试让位（退避结束后重派前的复查）。

        check_lock=False 供原地重试子循环的退避后复查使用——锁语义专属于
        attempt 层 create 前的双派发守卫，退避重派只判「人工接管」态。

        检查自身异常时 fail-open（返回 False）——判定故障不放大为 run 故障，
        既有重试语义保持可用。
        """
        try:
            if check_lock and self.worktree_manager is not None \
                    and self.worktree_manager.has_active_lock(spec_name, agent_type):
                self.logger.warning(
                    "agent_runner",
                    f"Giving up retry for '{spec_name}' ({agent_type}): "
                    f"spec lock held by another live run — retrying would "
                    f"create a parallel run (dual-dispatch guard)",
                )
                return True
            entry = self.state_machine.read_one(spec_name) or {}
            if entry.get("frozen"):
                self.logger.warning(
                    "agent_runner",
                    f"Giving up retry for '{spec_name}': manually frozen "
                    f"(frozen field set) — auto-retry yields to human decision",
                )
                return True
            # 取消保持态（fix-cancel-holdstate-recovery）：run 被人工取消后的
            # 有意等待态，自动重派不得复活它。
            if entry.get("_cancelled_hold"):
                self.logger.warning(
                    "agent_runner",
                    f"Giving up retry for '{spec_name}' ({agent_type}): "
                    f"spec in cancelled-hold state — auto-retry must not "
                    f"resurrect a deliberately held spec",
                )
                return True
            # 预期态判定（fix-verdict-dedup-resynthesis D4）：status 迁出预期态
            # = 人工/其它链路已接管，重派会与接管竞跑（admin SIGKILL 后 30s 内
            # 改 blocked → 退避结束照派一轮白烧 token）。
            expected = EXPECTED_SPEC_STATUS_BY_AGENT.get(agent_type)
            if expected:
                status = entry.get("status") or ""
                if status and status != expected:
                    self.logger.warning(
                        "agent_runner",
                        f"Giving up retry for '{spec_name}' ({agent_type}): "
                        f"spec status '{status}' no longer expected "
                        f"'{expected}' — retry would race human takeover "
                        f"(retry-yields guard)",
                    )
                    return True
        except Exception:
            return False
        return False

    # ── impl 任务进度停滞观测（evo-add-impl-env-blocker-stop-loss 2.1）──

    def _task_stall_observe(self, st: dict, cfg: dict, run_file, run_id: str,
                            turns: int) -> None:
        """轮询环单步观测：新任务完成重置停滞锚点；超阈 WARNING 一次。

        纯观测面：只读写 st 观测态与打日志，MUST NOT 触碰续期/击杀判定的
        任何输入（run_metrics 注记在 finally 统一消费 st）。步骤：

        1. 能力判定（惰性一次，``read_init_tools`` 单点）：run 流 init 事件
           tools 含 TaskUpdate 才继续观测——harness 无 Task 工具时「无完成」
           不是停滞证据，fail-open 不观测（init 恒不可读 → 永不预警）。
        2. 增量消费 run 流新增字节（``TaskCompletionWatcher``，单轮 IO =
           O(新增字节)）：completed_count 增长即把停滞锚点重置到当前轮数，
           并解除本 episode 的已预警标记（下个 episode 可再预警）。
        3. 「当前轮数 − 锚点」≥ 阈值且本 episode 未预警 → WARNING 一次
           （同 episode 不重复刷屏；不写 admin_alerts——观测面不触发
           独立人工告警铁律）。
        """
        if not st.get("cap_ready"):
            from core.run_task_track import read_init_tools
            tools = read_init_tools(run_file)
            if tools is None:
                return  # init 未落盘/不可读：保持 unknown，下轮再试
            st["cap_ready"] = True
            st["cap_ok"] = "TaskUpdate" in tools
        if not st["cap_ok"]:
            # 无 TaskUpdate 能力（含 gate 判定后的每一轮）：永久静默——
            # 「无完成」不是停滞证据，不得据此预警。
            return
        count = st["watch"].poll()
        if count > st["last_count"]:
            # 刚观测到新任务完成：锚点重置到当前轮数，本 episode 收敛
            st["last_count"] = count
            st["anchor_turn"] = turns
            st["warned"] = False
            return
        if st["warned"]:
            return
        threshold = int(cfg.get("turns") or 0)
        stall_turns = turns - int(st["anchor_turn"])
        if stall_turns < threshold:
            return
        st["warned"] = True
        self.logger.warning(
            "agent_runner",
            f"run {run_id}: 任务进度停滞预警：自最近 run 内任务完成起已 "
            f"{stall_turns} 轮无任何任务完成（阈值 {threshold}，已完成 "
            f"{st['last_count']} 个）——纯观测注记，不参与续期/击杀判定；"
            f"若在深挖环境依赖，见提示词环境阻塞止损规则",
            {"run_id": run_id, "event": "task_stall_warn",
             "stall_turns": stall_turns, "threshold": threshold,
             "completed_tasks": st["last_count"]},
        )

    # ── run 停滞预算复合判停（evo-add-run-stop-loss 2.1，缺省关闭）──────
    # 判停统计与评估：reader 线程旁挂采样（单写者）+ 轮询环 mtime 进展
    # 跟踪（单写者）+ 纯函数判据评估。状态键为归一化 base_run_id（含
    # epoch），随 run 生命周期累积、不随 attempt 重置；终态外口幂等摘除。

    def _stall_budget_config(self):
        """读取停滞预算配置；缺省关闭（或读取失败）返回 None。

        单点经 ConfigLoader.get_run_stall_budget_config（2.2 归一化，消费与
        展示同源）；读取异常 fail-open 为关闭——配置读失败不构成杀 run 的
        理由（与 _spec_is_frozen fail-open 同惯例）。
        """
        try:
            from core.config import ConfigLoader as _CLSbCfg
            cfg = _CLSbCfg.get_run_stall_budget_config(self.config)
        except Exception:
            return None
        if not cfg or not cfg.get("enabled"):
            return None
        return cfg

    def _stall_budget_state_for(self, base_run_id: str) -> dict:
        """取/建 run 级判停状态（键=归一化 base_run_id，含 epoch）。

        建态时顺带淘汰 created_ts 超 24h 的陈旧条目：兜底非派发链路
        （_run_agent 被直调、不经 _execute_agent 终态外口 forget）的状态
        泄漏（对齐 _cancel_requested 无需清理的键含 epoch 语义 + 卫生性
        淘汰）。

        「查-建-清理迭代」整体持 _stall_budget_lock 临界区（code-review
        item 54ee68cac30b）：reader 线程与各 run 轮询环线程并发进出，无锁
        时清理迭代撞并发建键会抛 RuntimeError 把在飞 run 误判失败、并发
        首建互顶丢样本计数。临界区内仅纯内存 dict 操作，无阻塞调用/回调/
        重入；返回后调用方对 st 内层字段的读写不触及状态表结构。
        """
        with self._stall_budget_lock:
            states = self._stall_budget_states
            key = self._normalize_run_id(base_run_id)
            st = states.get(key)
            if st is None:
                now = time.time()
                # 活跃豁免（code-review item 03a5aa8024e2，对齐
                # _cancel_flags_gc 先例）：键仍被在飞 run 消费（base 键经
                # ``-`` 边界命中 attempt 派生键）时跳过摘除——超长 run 的
                # samples_total/consecutive_stalls/last_progress_ts 不被他
                # 线程清理迭代归零重建（判据一「连续」计数不重累计）。
                _inflight = list((getattr(self, "_running_agents", None)
                                  or {}).keys())
                for k in [k for k, v in states.items()
                          if now - float(v.get("created_ts") or now) > 86400.0
                          and not any(aid == k or aid.startswith(k + "-")
                                      for aid in _inflight)]:
                    states.pop(k, None)
                st = {
                    "created_ts": now,
                    # reader 线程单写者维护的往返样本计数
                    "samples_total": 0,
                    "stalls_total": 0,
                    "consecutive_stalls": 0,
                    # 轮询环单写者维护的产物（run 转录）mtime 进展锚点
                    "last_mtime": 0.0,
                    "last_progress_ts": now,
                }
                states[key] = st
            return st

    def _stall_budget_forget(self, run_id: str) -> None:
        """run 终态外口摘除判停状态（_execute_agent finally 幂等清理）。

        摘除持 _stall_budget_lock：与 _stall_budget_state_for 的建态/清理
        迭代互斥（code-review item 54ee68cac30b），防摘除撞迭代。
        """
        try:
            with self._stall_budget_lock:
                self._stall_budget_states.pop(
                    self._normalize_run_id(run_id), None)
        except Exception:
            pass

    def _stall_budget_record_sample(self, base_run_id: str,
                                    sample_seconds) -> None:
        """reader 线程单写者：累积 run 级 stall 样本计数（纯读侧旁路）。

        ≥RUN_STALL_ROUND_SECONDS 的往返计入 stalls_total 并推进连续计数；
        健康往返清零连续计数（判据一的「连续」语义）。MUST NOT 影响读线程
        事件处理时序——内部异常仅 WARNING 不上抛。
        """
        try:
            st = self._stall_budget_state_for(base_run_id)
            st["samples_total"] += 1
            if (sample_seconds is not None
                    and float(sample_seconds) >= RUN_STALL_ROUND_SECONDS):
                st["stalls_total"] += 1
                st["consecutive_stalls"] += 1
            else:
                st["consecutive_stalls"] = 0
        except Exception as e:
            self.logger.warning(
                "agent_runner",
                f"stall budget sample record failed（不阻断）: {e}",
                {"run_id": base_run_id, "event": "run_stall_budget_sample_error"},
            )

    @staticmethod
    def _stall_budget_hit_criterion(st: dict, cfg: dict,
                                    now: float | None = None) -> str:
        """纯函数评估复合判停判据（evo-add-run-stop-loss 2.1）。

        - 判据一 consecutive_slow_rounds：run 内连续 ≥stalls 次达到
          RUN_STALL_ROUND_SECONDS 的 API 往返；
        - 判据二 stall_ratio_no_progress：完成样本 ≥RUN_STALL_RATIO_MIN_SAMPLES
          且 stall 占比 ≥RUN_STALL_RATIO_TRIGGER，且超过 window_seconds 无产物
          mtime 进展（mtime 锚点由轮询环调用侧更新，本函数只读）。

        命中返回判据名，未命中返回空串。now 参数供测试注入时钟。
        """
        if now is None:
            now = time.time()
        stalls = max(1, int(cfg.get("stalls") or 1))
        window_seconds = float(cfg.get("window_seconds") or 600.0)
        if int(st.get("consecutive_stalls") or 0) >= stalls:
            return "consecutive_slow_rounds"
        total = int(st.get("samples_total") or 0)
        if (total >= RUN_STALL_RATIO_MIN_SAMPLES
                and total > 0
                and (int(st.get("stalls_total") or 0) / total)
                >= RUN_STALL_RATIO_TRIGGER
                and now - float(st.get("last_progress_ts") or now) > window_seconds):
            return "stall_ratio_no_progress"
        return ""

    # ── 秒挂退避熔断（cli-retry-backoff）─────────────────────────────
    # 同一 spec 的连接 CLI run 在「进程存活时长」低于阈值即死亡（如 Exit 143 秒挂）
    # 连续达阈值 → 该 spec 进入冷却，期间 implementer/fast-track/repair 派发被
    # 跳过（不耗预算、不起进程）；冷却到期自动恢复且计数清零。

    def _instant_fail_threshold(self) -> int:
        """秒挂判定阈值（agents.instant_fail_threshold_seconds，缺省 60）。"""
        try:
            v = int(self._get_config("agents.instant_fail_threshold_seconds", 60) or 60)
        except (TypeError, ValueError):
            v = 60
        return max(1, v)

    def _instant_fail_cooldown_after(self) -> int:
        """连续秒挂触发冷却的次数（agents.instant_fail_cooldown_after，缺省 3）。"""
        try:
            v = int(self._get_config("agents.instant_fail_cooldown_after", 3) or 3)
        except (TypeError, ValueError):
            v = 3
        return max(1, v)

    def _instant_fail_cooldown_seconds(self) -> int:
        """冷却时长（agents.instant_fail_cooldown_seconds，缺省 300）。"""
        try:
            v = int(self._get_config("agents.instant_fail_cooldown_seconds", 300) or 300)
        except (TypeError, ValueError):
            v = 300
        return max(1, v)

    @staticmethod
    def _run_was_interrupted(run_file) -> bool:
        """run 产物是否含 interrupted 标记（框架主动 SIGTERM，liveness/shutdown
        路径写入）。秒挂退避不计入被框架主动终止的 run（design D2）。"""
        if run_file is None:
            return False
        # code-review item a12ad94170c2：与 _ratelimit_terminal_hit /
        # _turn_traffic_active / _extract_session_id 同口径——只读尾部 64KiB
        # 窗口。interrupted 标记由框架 SIGTERM 前追加、恒在文件尾部附近，其后
        # 仅少量收尾行，窗口内判定语义等价；本函数位于秒挂/失败判定路径、按
        # attempt 反复调用，免去长 run 转录（数 MB）全量逐行 JSON 解析。
        try:
            path = Path(run_file)
            size = path.stat().st_size
            with path.open("rb") as f:
                if size > 65536:
                    f.seek(size - 65536)
                raw = f.read().decode("utf-8", "replace")
        except OSError:
            return False
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict) and entry.get("type") == "interrupted":
                return True
        return False

    # ── 信号死法来源判定（evo-sigterm-source-tracking-cooldown）──────────
    # 闭集按序短路（先排除框架自身终止，否则框架自己强杀的 run 会被误标外部
    # 信号）：cancel 旗标（RunCancelledError 独立异常通道）→ supervision 超时/
    # 轮次上限强杀（returncode=-9 且错误文本 Timeout after/Max turns）→ daemon
    # 关停（shutting_down/产物 interrupted，既有 [shutdown-interrupted] 守卫先行
    # 短路）→ 其余 143/负信号 → [signal-kill: …] 标签 + 信号冷却计数。
    # 来源归属 MUST 只由可实测的三源闭集推导；无判别力时标 unknown 并如实带
    # returncode，MUST NOT 以猜测声称 external-kill。

    @staticmethod
    def _signal_kill_label(exit_code) -> Optional[str]:
        """returncode → 信号死法标签；非信号死法返回 None（W14 平台化薄委托）。

        闭集判定单源 pal.exit_code_signal_name（W8 退出码映射平台化）：
        Linux 后端＝负信号 -<N> 与 128+N 正数形态（129..159，shell 中转/
        其他 harness 适配器上报形态，code-review item f609e4595090）映射
        SIGHUP/SIGINT/SIGKILL/SIGTERM、无法映射的信号号标 unknown；Windows
        后端＝CTRL_BREAK（STATUS_CONTROL_C_EXIT）与 SIGKILL（0xFFFFFFFF）
        两态，143/128+N 数字形态在 Windows 是程序自选退出码、非信号死法。
        本方法仅保留 ``[signal-kill: …]`` 标签格式化与既有调用面——
        provider_circuit 冷却链经 ``[signal-kill:`` 前缀消费，格式不变。
        """
        name = pal.exit_code_signal_name(exit_code)
        if name is None:
            return None
        return f"[signal-kill: {name}/{exit_code}]"

    def _record_signal_kill_or_label(self, spec_name: str, error: str,
                                     exit_code,
                                     framework_terminate: bool = False) -> str:
        """信号死法来源判定（闭集）+ spec 维度信号冷却计数。

        调用点 MUST 在 shutdown-interrupted 守卫之后（shutting_down/产物
        interrupted 已先行短路为 [shutdown-interrupted]）；cancel 旗标走
        RunCancelledError 独立异常通道，不达本方法。框架自身终止（supervision
        超时/轮次上限强杀）MUST NOT 打信号标签、MUST NOT 计信号计数——框架
        自己强杀不得冷却链路。判定以结构化标记 framework_terminate（构造方
        在异常上挂载，见 _run_agent timeout/turn_limit raise 处）先行；错误
        文本 Timeout after/Max turns 匹配降级为历史兼容回退（code-review
        item eab683eabeec：文本子串契约脆弱，可能被外部错误文本误命中）。

        Returns: 可能被注入 ``[signal-kill: …]`` 前缀的 error。
        """
        if not spec_name or not error:
            return error
        # 框架自身终止排除。结构化标记先行（code-review item eab683eabeec）：
        # supervision 超时/轮次上限强杀路径的异常由构造方挂 framework_terminate
        # 显式声明，不再依赖错误文案子串。
        if framework_terminate:
            return error
        # 历史兼容回退：无标记路径（未透传异常标记的调用方）维持错误文本
        # `Timeout after …` / `Max turns …` 匹配（构造点见 _run_agent 内
        # timeout_error / turn_limit_error 赋值处收口），DEBUG 留痕备审计。
        # 真实超时/强杀路径异常不带 exit_code（timeout/turn_limit raise 无属性），
        # 排除对有无 exit_code 一视同仁——统一先行短路。
        if "Timeout after" in error or "Max turns" in error:
            self.logger.debug(
                "agent_runner",
                f"'{spec_name}' 框架自身终止经文本回退识别（异常无结构化标记）"
                f"— 跳过 signal-kill 标签与冷却计数",
            )
            return error
        if exit_code is None:
            # 无 exit_code 且非框架自身终止文本 → 判别力不足，不归类不计数。
            return error
        label = self._signal_kill_label(exit_code)
        if label is None:
            # 非信号死法（普通非零退出）：连续信号死法链被打断，重置计数。
            self._provider_circuit.reset_signal_kill(spec_name)
            return error
        if "[signal-kill:" not in error:
            error = f"{label} {error}"
        # 计入信号冷却通道（spec 维度；与秒挂冷却并存，同事件双记仅累加）。
        try:
            self._provider_circuit.record_signal_kill(spec_name)
        except Exception as _sig_err:
            self.logger.debug(
                "agent_runner",
                f"signal-kill 计数记账失败（不阻断）: {_sig_err}",
            )
        self.logger.warning(
            "agent_runner",
            f"'{spec_name}' 子进程信号死法 exit_code={exit_code} — {label} "
            f"（source=unknown：非框架终止/非 daemon 关停，信号发出者不可考）",
        )
        return error

    def _instant_fail_fingerprint(self, error: str) -> str:
        """秒挂失败归一化故障指纹（evo-add-instant-fail-cooldown-full-lane-gate 2.1）。

        对 error 原文做路径/端口/run id 归一化（ISO 时间戳/UUID/hex/小数+单位/
        独立数字 → 占位符，复用 daemon_errors 指纹通道的
        ``admin_monitor._error_fingerprint`` 保守归一集，延迟导入防模块环）后
        sha1。error 为空或归一化异常返回空串——翻倍判定以「窗内有无新失败」
        为准（design D），指纹仅用于续冷却留痕与未来复诵扩展，缺失不阻塞恢复。
        """
        if not error:
            return ""
        try:
            from core.admin_monitor import _error_fingerprint

            return _error_fingerprint("agent_runner", str(error))
        except Exception:
            return ""

    # 秒挂死亡取证快照拼接上限（evo-instant-fail-storm-alert-closeout 2.2）：
    # 有界留存（design：不落大对象）——stderr 尾部 ≤200 字符、worktree 快照
    # ≤300 字符，总拼接再截一道。
    _INSTANT_FAIL_FORENSICS_MAX_CHARS = 600

    def _worktree_state_snapshot(self, worktree_path) -> str:
        """worktree 状态快照（有界）：git 是否可用 + HEAD 一行 + 脏文件概况。

        evo-instant-fail-storm-alert-closeout 2.2：0 秒死亡根因取证素材——
        死亡时 worktree 停在什么状态（有无半成品写入）。全程容错降级（路径
        缺失/非 git 目录/命令失败/超时 → 占位文本），MUST NOT 抛出——调用方
        在失败计数路径上，取证不得阻断计数与冷却判定。输出截断至 300 字符。
        """
        if not worktree_path:
            return ""
        try:
            wt = Path(worktree_path)
            if not wt.is_dir():
                return f"{wt.name} (worktree missing)"
            if not (wt / ".git").exists():
                return f"{wt.name} (not a git worktree)"
            head = subprocess.run(
                ["git", "-C", str(wt), "log", "-1", "--format=%h %s"],
                capture_output=True, text=True, errors="replace", timeout=5,
            )
            status = subprocess.run(
                ["git", "-C", str(wt), "status", "--porcelain"],
                capture_output=True, text=True, errors="replace", timeout=5,
            )
            head_line = ""
            for ln in (head.stdout or "").splitlines():
                if ln.strip():
                    head_line = ln.strip()
                    break
            dirty = [ln for ln in (status.stdout or "").splitlines() if ln.strip()]
            parts = [f"HEAD={head_line or 'unknown'}", f"dirty={len(dirty)}"]
            if dirty:
                parts.append(
                    "files=" + ",".join(ln.strip()[:60] for ln in dirty[:3])
                )
            return " ".join(parts)[:300]
        except Exception:
            return "worktree snapshot unavailable"

    def _instant_fail_forensics(self, stderr_tail: str, worktree_path) -> str:
        """秒挂死亡取证快照拼接（有界）：启动 stderr 尾部 + worktree 状态。

        evo-instant-fail-storm-alert-closeout 2.2。两段各自容错降级；空素材
        返回空串（调用方按无取证处理，不写占位噪音）。本函数在任何输入形态
        下都不抛出——失败计数路径不得被取证阻断。
        """
        try:
            parts = []
            tail = str(stderr_tail or "").strip()
            if tail:
                parts.append(f"stderr_tail={tail[:200]}")
            snap = self._worktree_state_snapshot(worktree_path)
            if snap:
                parts.append(f"worktree[{snap}]")
            return " ".join(parts)[: self._INSTANT_FAIL_FORENSICS_MAX_CHARS]
        except Exception:
            return ""

    def _record_instant_fail(self, spec_name: str, duration_seconds: float,
                             run_file=None, error: str = "",
                             stderr_tail: str = "",
                             worktree_path=None) -> None:
        """attempt 失败时按进程存活时长判定秒挂并累计 spec 维度连续计数。

        - 框架主动 SIGTERM 的 run（产物含 interrupted 标记）不计入；
        - 存活 ≥ 阈值（或无法判定时长异常）的失败视为非秒挂 → 重置计数；
        - 秒挂连续达 cooldown_after → 进入冷却并触发首次 major 告警
          （同 spec 同信号 15 分钟内 throttle 去重）；
        - evo-add-instant-fail-cooldown-full-lane-gate 2.1：每次秒挂增记
          归一化故障指纹与末次失败时刻；进入冷却时同步记冷却起点、当前冷却
          时长与翻倍次数（独立于连击 count）——到期复诵算术的状态基底。
          冷却已活跃期间的既有续写行为不变（仅重写截止，不动起点/时长/翻倍
          次数——翻倍算术的基准不被失败续写重置）。
        - evo-instant-fail-storm-alert-closeout 2.2：秒挂死亡路径留存子进程
          启动 stderr 尾部（``stderr_tail``，调用方取异常挂载的降噪前原文
          尾行摘要）与 worktree 状态快照（``worktree_path``）——0 秒死亡
          根因可取证。取证素材有界拼接，随秒挂日志与风暴告警 evidence 落账；
          取证计算在计数临界区之外、全程容错，失败不阻断计数与冷却判定。
        """
        if not spec_name:
            return
        if self._run_was_interrupted(run_file):
            self.logger.debug(
                "agent_runner",
                f"'{spec_name}' run 被框架终止，不计入秒挂退避计数",
            )
            return
        if error and HARNESS_CLI_UNAVAILABLE_MARKER in error:
            # add-dispatch-precheck-true-fallback 2.3：harness binary 缺失是
            # 确定性环境缺陷（与 [model-chain-unavailable] 同款豁免面，归因
            # 不同升级路径不同）——不计入秒挂退避计数，同因重派只会复现同一
            # 环境缺陷；处置走 [harness-cli-unavailable] 告警与 PATH 自愈链。
            self.logger.debug(
                "agent_runner",
                f"'{spec_name}' run 因 harness binary 缺失失败，不计入秒挂计数",
            )
            return
        threshold = self._instant_fail_threshold()
        if duration_seconds >= threshold:
            # 存活超阈值失败 = 正常失败，不是秒挂：重置连续计数（design D2）
            self._reset_instant_fail(spec_name)
            return

        fingerprint = self._instant_fail_fingerprint(error)
        # 取证计算在计数临界区之外（git 子进程调用不得阻塞派发侧锁竞争者）；
        # 全程容错（_instant_fail_forensics 不抛出），失败路径不阻断计数。
        forensics = self._instant_fail_forensics(stderr_tail, worktree_path)
        # setdefault+自增持锁（code-review item 557ef1ce8559）：与成功重置
        #（_reset_instant_fail）及派发侧到期复诵/清零并发时，无锁读改写互相
        # 丢失更新（对齐 _daily_run_count 先例）。
        # code-review item 53c98a62022b：达阈值判定 + cooldown_until 写入一并
        # 纳入临界区（对齐 _daily_count_lock 对自增+判定的整体覆盖）——两者留在
        # 锁外时与 _reset_instant_fail 的锁内 pop 并发（同 spec 并发一败一成），
        # 冷却会写进已被摘除的孤儿 dict 而静默丢失。日志/告警的文件 IO 留在锁外。
        with self._instant_fail_lock:
            st = self._instant_fail.setdefault(
                spec_name, {
                    "count": 0,
                    "cooldown_until": 0.0,
                    "last_fail_at": 0.0,
                    "fingerprint": "",
                    "cooldown_started_at": 0.0,
                    "cooldown_seconds": 0.0,
                    "doublings": 0,
                })
            now = self._now()
            st["count"] = st.get("count", 0) + 1
            # 锁内快照 count（code-review item 8e6dd656f288）：下方 WARNING/
            # ERROR 日志与告警入参在锁外引用计数值，与 _reset_instant_fail 的
            # 锁内 pop 并发时 st 引用的 dict 可能已被摘除（局部引用仍存活，
            # 不抛错不崩，仅日志值与实际冷却状态错位）——快照到局部变量消除
            # 该时间窗，出锁日志恒用本次临界区判定所用的计数值。
            fail_count = st["count"]
            st["last_fail_at"] = now
            if fingerprint:
                st["fingerprint"] = fingerprint
            if forensics:
                # 有界取证素材随状态留存（末次死亡覆盖写），供风暴告警 evidence
                # 与排障回查；无素材（空 stderr 且 worktree 不可考）不写占位。
                st["last_forensics"] = forensics
            cooldown_after = self._instant_fail_cooldown_after()
            cooldown_seconds = self._instant_fail_cooldown_seconds()
            reached_cooldown = st["count"] >= cooldown_after
            if reached_cooldown:
                already_active = float(st.get("cooldown_until") or 0.0) > now
                st["cooldown_until"] = now + cooldown_seconds
                if not already_active:
                    # 冷却起点 = 进入冷却的写入时刻（引发本次冷却的失败批次与
                    # 起点同刻——复诵判定要求末次失败**严格晚于**起点，见
                    # _instant_fail_consume_expired_locked）。
                    st["cooldown_started_at"] = now
                    st["cooldown_seconds"] = float(cooldown_seconds)
                    st["doublings"] = 0

        if not reached_cooldown:
            self.logger.warning(
                "agent_runner",
                f"'{spec_name}' 秒挂 {fail_count}/{cooldown_after} "
                f"（存活 {duration_seconds:.0f}s < {threshold}s 阈值）"
                + (f" — {forensics}" if forensics else ""),
            )
            return

        # 达阈值：进入冷却（cooldown_until 已在锁内写入，此处仅日志与告警）
        self.logger.error(
            "agent_runner",
            f"'{spec_name}' 连续 {fail_count} 次秒挂（阈值 {cooldown_after}）— "
            f"进入 {cooldown_seconds}s 冷却，期间 implementer/fast-track/repair/"
            f"planner-plan/verifier 派发与该 spec 的管理员处置唤起被跳过；到期"
            f"自动恢复（evo-add-instant-fail-cooldown-full-lane-gate）"
            + (f" — {forensics}" if forensics else ""),
        )
        self._alert_instant_fail_storm(
            spec_name, fail_count, cooldown_seconds, forensics=forensics)

    def _alert_instant_fail_storm(self, spec_name: str, count: int,
                                  cooldown_seconds: int,
                                  forensics: str = "") -> None:
        """首次冷却触发发 major 告警（signal_type=instant_fail_storm）。

        重复冷却由既有 15 分钟 throttle 抑制：AdminStore.latest_signal 按
        (spec, signal_type) 在窗口内查重，窗口内已有同信号则不发第二条。
        evo-instant-fail-storm-alert-closeout 1.2/2.2：写入点对 entry 调
        attach_trigger 埋点（signal_type 已登记 _SIGNAL_CONDITIONS → 携带
        spec_delivered_adjudicated 终态收口条件，新告警可走自动收口盘点）；
        秒挂死亡取证快照（启动 stderr 尾部 + worktree 状态，有界）并入
        evidence 字段留痕，0 秒死亡根因可回查。
        """
        try:
            from core.admin_store import AdminStore, ESCALATION
            from core.alert_lifecycle import attach_trigger

            store = AdminStore(self.project_root, self.logger)
            if store.latest_signal(spec_name, "instant_fail_storm", 15) is not None:
                self.logger.debug(
                    "agent_runner",
                    f"instant_fail_storm 告警已 throttle（15 分钟内已有）: '{spec_name}'",
                )
                return
            evidence = (
                f"spec={spec_name}; instant_fail_count={count}; "
                f"cooldown_seconds={cooldown_seconds}"
            )
            if forensics:
                evidence += f"; {forensics}"
            entry = {
                "kind": ESCALATION,
                "signal_type": "instant_fail_storm",
                "spec": spec_name,
                "severity": "major",
                "description": (
                    f"spec '{spec_name}' 连续 {count} 次秒挂（进程存活低于阈值即死亡）"
                    f"— 已进入 {cooldown_seconds}s 冷却，期间 implementer/fast-track/"
                    f"repair/planner-plan/verifier 派发与该 spec 的管理员处置唤起被"
                    f"跳过；冷却到期先复诵判定再恢复（窗内有新失败则翻倍续冷却）"
                ),
                "evidence": evidence,
                "recommended_action": (
                    "检查 CLI/网关瞬时死亡根因（模型不兼容、token/额度不足、会话丢失等）；"
                    "冷却自动到期后恢复，无需人工干预"
                ),
            }
            # 写入时埋点（evo-instant-fail-storm-alert-closeout 1.2）：trigger
            # 按 signal_type 注册表推导；未登记类型原样返回不写 trigger，此处
            # 已登记 → 携带终态收口条件。
            attach_trigger(entry)
            store.append(entry)
        except Exception as e:
            self.logger.error(
                "agent_runner",
                f"instant_fail_storm 告警写入失败 '{spec_name}': {e}",
            )

    def _reset_instant_fail(self, spec_name: str) -> None:
        """成功 / 存活超阈值失败：清除该 spec 的秒挂连续计数与冷却态。"""
        # 持锁 pop（code-review item 557ef1ce8559）：与 _record_instant_fail
        # 的 setdefault+自增临界区互斥，防计数读改写进行中条目被摘丢更新。
        with self._instant_fail_lock:
            self._instant_fail.pop(spec_name, None)

    def _instant_fail_counts(self, spec_name: str) -> int:
        """当前连续秒挂次数（测试/观测辅助）。

        仅观测、禁止作为判定输入（code-review item c397520d5e74）：本方法
        无锁读表，读到写临界区中间态属预期；判定 MUST 走持锁的
        ``is_instant_fail_cooldown``，禁止在此无锁读点上叠加判定逻辑。
        """
        st = self._instant_fail.get(spec_name)
        return int(st.get("count", 0)) if st else 0

    def _instant_fail_consume_expired_locked(self, spec_name: str, st: dict,
                                             now: float):
        """冷却到期后的「先复诵后消费」。MUST 在 ``_instant_fail_lock`` 临界区内调用。

        evo-add-instant-fail-cooldown-full-lane-gate 2.2：

        - 窗内零新失败（``last_fail_at <= cooldown_started_at``；引发本次冷却的
          失败批次与起点同刻，不触发复诵）→ pop 条目清零，返回 ``(None, …)``
          （恢复派发，到期后从 0 重新累计）；
        - 窗内有新失败（末次失败时刻**严格晚于**冷却起点，含非门控车道喂入）→
          不清零：翻倍次数 +1（上限 ``_INSTANT_FAIL_MAX_DOUBLINGS``，独立于
          秒挂连击 count）、冷却时长 ``min(当前×2, _INSTANT_FAIL_COOLDOWN_CAP_
          SECONDS)``，续写 ``cooldown_until`` 并把冷却起点重置为本次续写时刻，
          返回 ``(新截止, 翻倍次数, 指纹)`` 供锁外 INFO 留痕；恢复定时器由
          派发闸门随后的排程调用按新截止重排（backoff 判重放宽为「截止时刻
          变化即重排」）。

        指纹字段不参与翻倍判定（design D：指纹归一化误差不得阻塞恢复）。
        """
        last_fail_at = float(st.get("last_fail_at") or 0.0)
        started_at = float(st.get("cooldown_started_at") or 0.0)
        if last_fail_at <= started_at:
            self._instant_fail.pop(spec_name, None)
            return None, 0, ""
        doublings = int(st.get("doublings") or 0)
        current_seconds = float(
            st.get("cooldown_seconds") or self._instant_fail_cooldown_seconds()
        )
        if doublings < _INSTANT_FAIL_MAX_DOUBLINGS:
            doublings += 1
            new_seconds = min(
                current_seconds * 2.0, _INSTANT_FAIL_COOLDOWN_CAP_SECONDS
            )
        else:
            # 翻倍有上限（spec Scenario「翻倍有上限」）：达 3 次或已达封顶后
            # 不再递增，按封顶/当前时长继续冷却，到期后按复诵语义重判。
            new_seconds = min(current_seconds, _INSTANT_FAIL_COOLDOWN_CAP_SECONDS)
        st["doublings"] = doublings
        st["cooldown_seconds"] = new_seconds
        st["cooldown_started_at"] = now
        st["cooldown_until"] = now + new_seconds
        return st["cooldown_until"], doublings, str(st.get("fingerprint") or "")

    def is_instant_fail_cooldown(self, spec_name: str, now: float | None = None) -> bool:
        """判断 spec 是否处于秒挂冷却期（dispatch 派发前闸门调用）。

        冷却到期先复诵后消费（evo-add-instant-fail-cooldown-full-lane-gate
        2.2）：窗内该 spec 仍有新秒挂记录（末次失败时刻晚于冷却起点）则不清零，
        翻倍续冷却并留 INFO 续冷却留痕；窗内零新失败才清零恢复（design D2：
        到期后从 0 重新累计）。复诵的查询侧读改写（+1/×2/续写/清零）全程持
        ``_instant_fail_lock`` 临界区（对齐 _record_instant_fail 丢更新修复
        先例——原查询侧为无锁读）。无条目 / 未进入冷却返回 False。
        """
        if not spec_name:
            return False
        now = self._now() if now is None else now
        with self._instant_fail_lock:
            st = self._instant_fail.get(spec_name)
            if not st:
                return False
            until = st.get("cooldown_until") or 0.0
            if until <= 0:
                return False
            if now < until:
                return True
            renewed_until, doublings, fingerprint = (
                self._instant_fail_consume_expired_locked(spec_name, st, now)
            )
        if renewed_until is not None:
            remaining = max(0, int(round(renewed_until - now)))
            self.logger.info(
                "agent_runner",
                f"'{spec_name}' 秒挂冷却到期复诵：窗内仍有新秒挂记录，续冷却剩 "
                f"{remaining}s（翻倍 {doublings}/{_INSTANT_FAIL_MAX_DOUBLINGS} 次"
                f"，指纹 {fingerprint or '~'}；"
                f"evo-add-instant-fail-cooldown-full-lane-gate）",
            )
            return True
        return False

    def instant_fail_cooldown_until(self, spec_name: str) -> float:
        """该 spec 秒挂冷却到期单调秒（未冷却/无条目返回 0；派发恢复排程用）。

        仅观测、禁止作为判定输入（code-review item c397520d5e74）：本方法
        无锁读表，可能读到过期值；唤醒路径 MUST 经持锁的
        ``is_instant_fail_cooldown`` 复核（现有做法），禁止在此无锁读点上
        直接叠加判定逻辑。
        """
        st = self._instant_fail.get(spec_name)
        if not st:
            return 0.0
        try:
            return float(st.get("cooldown_until") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _read_verify_progress(self, spec_name: str) -> dict | None:
        """读取 verifier 断点进度文件（verifier-checkpoint-resume spec）。

        返回解析后的 dict（含 total/done/current），用于构造续跑提示词；以下情况
        返回 None（视作无断点、全新开始）：
        - 文件不存在
        - 内容不是合法 JSON
        - 缺少 done / total 字段，或 done 非整数
        文件损坏时移除该文件，避免污染后续 attempt（设计 D1 / 安全降级）。
        """
        progress_path = (self.project_root / ".fenix" / "verify-progress"
                         / f"{self._safe_spec_component(spec_name)}.json")

        def _drop_corrupt_progress() -> None:
            # 坏文件不留痕（三处失败分支收敛单点，code-review item
            # a737f4d8b1dc）：移除以免后续 attempt 反复解析失败，移除失败不阻断。
            try:
                if progress_path.exists():
                    progress_path.unlink()
            except OSError:
                pass

        try:
            data = json.loads(progress_path.read_text(encoding="utf-8"))
        # UnicodeDecodeError（ValueError 另一支，与 json.JSONDecodeError 互不
        # 隶属）同样纳入捕获面（code-review item 7bc57245333f）：截断在多字节
        # UTF-8 序列中间的坏文件按同一「移除坏文件 + 返回 None」降级路径收口，
        # 不再令续跑提示词构建中断、坏文件也不再留存反复触发。
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            # 损坏文件：移除以免后续 attempt 读到半截内容
            _drop_corrupt_progress()
            return None
        if not isinstance(data, dict):
            _drop_corrupt_progress()
            return None
        done = data.get("done")
        total = data.get("total")
        # bool 是 int 子类，isinstance(total, int) 会放行 true/false（code-review
        # item 66c994e144e9）——显式排除布尔，否则进度以 1/0 流入续跑提示词。
        total_is_int = isinstance(total, int) and not isinstance(total, bool)
        done_is_int = isinstance(done, int) and not isinstance(done, bool)
        if not total_is_int or not done_is_int:
            # schema 非法与 JSON 损坏同语义（code-review item 680bbf7cde75）：
            # 坏文件不留痕——移除以免后续 attempt 反复解析失败、拿不到干净基线。
            _drop_corrupt_progress()
            return None
        return data

    def read_verify_progress(self, spec_name: str) -> dict | None:
        """读取 verifier 断点进度文件的公开入口（code-review item 859466d60dcf）。

        跨组件（prompt_builder 断点续跑段）经门面公开方法访问，不再触碰私有
        _read_verify_progress（下划线私有方法被门面侧重命名/收编时 AttributeError
        会中止派发提示词构建）；语义与 _read_verify_progress 完全一致（薄委托）。
        """
        return self._read_verify_progress(spec_name)

    @property
    def _prompt_builder(self) -> PromptBuilder:
        """组合组件（refactor-core-packages 阶段 1）：提示词构建器。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_prompt_builder_instance")
        if inst is None:
            inst = PromptBuilder(self)
            self.__dict__["_prompt_builder_instance"] = inst
        return inst


    # ── 组合组件委托（refactor-core-packages 阶段 1：PromptBuilder）──────
    # 测试引用方法（runner._build_prompt 等）保持调用路径可用（design D3 规则 4）。

    # 结果文件顶层 status 白名单（P0 / spec「结果产物硬门」）：success=全部任务完成；
    # partial=诚实申报未完成；error=失败不施加完成度判据。白名单外取值判失败（防
    # fail-open 事故形态）；判据实现在 result_gate.py（D2b 规则 1 经 runner 注入）。
    _IMPL_RESULT_STATUSES = ("success", "error", "partial")

    def _append_crosscheck_skipped(self, spec_name: str, run_file,
                                   reason: str) -> None:
        _append_crosscheck_skipped(self, spec_name, run_file, reason)

    # ── 组合组件（refactor-core-packages 阶段 2）────────────────────────

    @property
    def _provider_circuit(self) -> ProviderCircuit:
        """组合组件（refactor-core-packages 阶段 2）：ProviderCircuit。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_provider_circuit_instance")
        if inst is None:
            inst = ProviderCircuit(self)
            self.__dict__["_provider_circuit_instance"] = inst
        return inst

    @property
    def _token_accountant(self) -> TokenAccountant:
        """组合组件（refactor-core-packages 阶段 2）：TokenAccountant。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_token_accountant_instance")
        if inst is None:
            inst = TokenAccountant(self)
            self.__dict__["_token_accountant_instance"] = inst
        return inst

    @property
    def _v2_server(self) -> V2ServerManager:
        """组合组件（refactor-core-packages 阶段 2）：V2ServerManager。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_v2_server_instance")
        if inst is None:
            inst = V2ServerManager(self)
            self.__dict__["_v2_server_instance"] = inst
        return inst


    # ── 组合组件委托（阶段 2：状态/方法已迁组件，门面保持调用路径）──────
    # 全局瞬断熔断转导（fix-provider-transient-backoff）与信号死法冷却
    # （evo-sigterm-source-tracking-cooldown）的实现见 ProviderCircuit 组件
    # （core/agent_runner/provider_circuit.py）；本节仅保留门面转导委托。

    def _reset_signal_kill(self, spec_name: str) -> None:
        """成功：清除该 spec 的信号死法连续计数与冷却态（连续链被打断）。"""
        self._provider_circuit.reset_signal_kill(spec_name)

    def _v2_harvest_used_worktrees(self, used_wts: set, handed_off: set) -> None:
        """终态收割（verify-process-lifecycle D1/D2）：对未交接 worktree 回收。

        对 ``used_wts - handed_off`` 的每个 worktree：停止其 dev-server 注册
        条目（幂等——条目已不存在/进程已死时安全空转）并扫杀 worktree 游离
        进程（claude 豁免，不误伤在跑 attempt）。一处 closing 覆盖 frozen 早退、
        chain_exhausted、熔断拦截、日限 raise、取消、任意异常的漏网终态；
        与 dispatch 层 worker 兜底双调无害。
        """
        targets = sorted(set(used_wts) - set(handed_off))
        for wt in targets:
            if not wt:
                continue
            try:
                self._v2_stop_for_worktree(Path(wt))
            except Exception as e:
                self.logger.warning(
                    "agent_runner", f"终态收割 V2 stop 失败 {wt}: {e}")
            try:
                self.worktree_manager.kill_strays(Path(wt).name)
            except Exception as e:
                self.logger.warning(
                    "agent_runner", f"终态收割 strays 清扫失败 {wt}: {e}")

    @property
    def provider_circuits(self):
        return self._provider_circuit.provider_circuits

    @property
    def _daily_provider_attempts(self):
        return self._provider_circuit._daily_provider_attempts

    @property
    def _daily_provider_warned(self):
        return self._provider_circuit._daily_provider_warned

    @property
    def _daily_reset_date(self):
        return self._provider_circuit._daily_reset_date

    @property
    def _v2_servers(self):
        return self._v2_server._v2_servers

    @property
    def _v2_used_ports(self):
        return self._v2_server._v2_used_ports

    @property
    def _v2_run_seq(self):
        return self._v2_server._v2_run_seq

    # ── 组合组件（refactor-core-packages 阶段 3）────────────────────────

    @property
    def _liveness(self) -> LivenessSupervisor:
        """组合组件（refactor-core-packages 阶段 3）：LivenessSupervisor。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_liveness_instance")
        if inst is None:
            inst = LivenessSupervisor(self)
            self.__dict__["_liveness_instance"] = inst
        return inst

    @property
    def _session(self) -> SessionTracker:
        """组合组件（refactor-core-packages 阶段 3）：SessionTracker。

        惰性构造：测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例也安全。
        """
        inst = self.__dict__.get("_session_instance")
        if inst is None:
            inst = SessionTracker(self)
            self.__dict__["_session_instance"] = inst
        return inst


    # ── 组合组件委托（阶段 3：存活/监督/session 已迁组件）────────────────

    def running_run_ids(self) -> list:
        """当前在册在跑 run 的 run_id 列表（存活判定：进程仍在或快照内未收割）。

        供 shutdown 排水模式枚举等待对象；以进程表为真相（poll() 为 None = 存活），
        完成终态后自然移出。
        """
        # 惰性回退对齐 is_run_alive / _cancel_flags_gc / _run_id_in_flight 口径
        # （code-review item 2389bde1182f）：``AgentRunner.__new__`` 绕过
        # __init__ 的测试直构实例上本方法不 AttributeError——drain_wait 与
        # broadcast_restart_checkpoint 消费本方法，直读会在排水/广播路径逸出。
        registry = getattr(self, "_running_agents", None) or {}
        return [
            rid for rid, proc in list(registry.items())
            if proc.poll() is None
        ]

    # ── per-run 终态回调表（add-mergeback-wip-active-coordination D2）──────
    # 现状无通用 per-run 订阅 API（core/event_bus.py 是 STATE.md 文件监视器，
    # 非 pub-sub；_lane_registry 的 done_event 明示车道键非 run_id、不含实现
    # 车道）——本表为新增：挂在 _execute_agent 终态收口处（实现/code-fix run
    # 落终态都经此），做 base_run_id → {subscriber → callback}。defer 批合回
    # 消费者据此注册持有者 run 监听，终态到达即触发事件驱动重试（替代固定
    # 长间隔轮询作为主要唤醒手段；轮询降级为兜底）。

    @property
    def _run_terminal_callbacks_lock(self) -> threading.Lock:
        """终态回调表互斥锁（code-review item 9e299b7026fc）：注册侧
        「setdefault+写入回调」与收口侧「整键 pop」的互斥点。两段各自原子
        后 pop 只可能落在写入前（键不在表，注册侧终态复核兜底补触发）或
        写入后（pop 到回调正常触发），不存在「键在表、回调未写入」的中间
        态，孤儿 dict 丢失窗口消除。锁内仅内存表操作；终态复核（查在飞表
        与 run 文件）与回调本体执行留在锁外——回调可能重入 runner 其他加锁
        路径，持锁调用有锁序风险。惰性 property（测试 ``__new__`` 绕过
        ``__init__``，对齐 _run_finalize_lock 模式）。
        """
        inst = self.__dict__.get("_run_terminal_callbacks_lock_state")
        if inst is None:
            inst = threading.Lock()
            self.__dict__["_run_terminal_callbacks_lock_state"] = inst
        return inst

    @_run_terminal_callbacks_lock.setter
    def _run_terminal_callbacks_lock(self, value):
        self.__dict__["_run_terminal_callbacks_lock_state"] = value

    def _run_terminal_callback_table(self) -> dict:
        """终态回调表（base_run_id → {subscriber → callback}）。

        生产路径 ``__init__`` 已建态；惰性回退仅对齐 _lane_registry 先例，让
        测试以 ``AgentRunner.__new__`` 绕过 ``__init__`` 的实例同样安全。
        """
        tbl = self.__dict__.get("_run_terminal_callbacks")
        if tbl is None:
            tbl = {}
            self.__dict__["_run_terminal_callbacks"] = tbl
        return tbl

    def register_run_terminal_callback(self, run_id: str, callback,
                                       subscriber: str = "default") -> None:
        """注册 per-run 终态回调（D2）：该 run 落终态即触发 callback。

        注册时先查该 run 是否已终态（run 文件终态行，复用
        ``liveness._file_has_terminal_event`` 同口径；且不在在飞进程表），
        是则立即触发——不依赖后续事件，防「终态后才注册」的监听泄漏（设计
        Risks 第 3 条）。注册与立即触发双轨：即便「已终态」判定漏判（旧
        attempt 文件残留终态行等），真正的终态收口仍会触发本回调——回调
        消费方幂等（重复触发 = 一次空转重试），漏触发才不可接受。

        Args:
            run_id: run id（任意 attempt 形态，内部按 base_run_id 归一化）。
            callback: 无参可调用对象；在终态收口线程/注册线程**同步执行**，
                消费方 MUST 自兜异常且快速返回（fire 侧有 try/except 兜底，
                单回调异常不阻断其余回调与 run 收尾）。
            subscriber: 订阅方键（同 run 同订阅方重复注册覆盖，不累积）。
        """
        base = self._normalize_run_id(str(run_id or ""))
        if not base:
            return
        # setdefault+写入纳入同一临界区（对收口侧整键 pop 互斥）：pop 不得
        # 插入两步之间把键摘走，否则回调写进孤儿 dict 被静默丢失
        # （code-review item 9e299b7026fc）。终态复核与立即触发在锁外——
        # 收口侧 pop 若先于此发生（run 已终态），本侧终态复核照常兜底补触发。
        with self._run_terminal_callbacks_lock:
            subs = self._run_terminal_callback_table().setdefault(base, {})
            subs[str(subscriber or "default")] = callback
        if not self._run_id_in_flight(base) and self._run_files_terminal(base):
            self._fire_run_terminal_callbacks(base)

    def _run_id_in_flight(self, base_run_id: str) -> bool:
        """base_run_id 的任一 attempt 是否仍在在飞进程表（注册表键为 attempt id）。"""
        running = getattr(self, "_running_agents", None) or {}
        return any(
            rid == base_run_id or str(rid).startswith(base_run_id + "-")
            for rid in list(running.keys())
        )

    def _run_files_terminal(self, base_run_id: str) -> bool:
        """该 base run 的任一 run 文件已出现终态事件（_file_has_terminal_event 同口径）。

        匹配 ``<base>.jsonl`` 与 ``<base>-*.jsonl``（attempt/瞬态重试文件）；
        带 ``-`` 边界防止 base id 前缀撞上其他 run（``impl-x-123`` 不得命中
        ``impl-x-1234-a1.jsonl``）。
        """
        runs_dir = self.project_root / ".fenix" / "runs"
        try:
            files: list = []
            for pat in (f"{base_run_id}.jsonl", f"{base_run_id}-*.jsonl"):
                files.extend(runs_dir.glob(pat))
        except OSError:
            return False
        return any(_file_has_terminal_event(f) for f in files)

    def _fire_run_terminal_callbacks(self, run_id: str) -> None:
        """触发并消费该 run 的全部终态回调（整键 pop，单键原子）。

        供 ``_execute_agent`` 终态收口调用；单回调异常 warning 兜底，不阻断
        其余回调与 run 收尾。pop 与注册侧写入经同一把表锁互斥
        （code-review item 9e299b7026fc）；遍历触发在锁外执行——回调可能
        重入 runner 其他加锁路径，持锁调用有锁序风险。
        """
        base = self._normalize_run_id(str(run_id or ""))
        if not base:
            return
        with self._run_terminal_callbacks_lock:
            subs = self._run_terminal_callback_table().pop(base, None)
        if not subs:
            return
        for name, cb in list(subs.items()):
            try:
                cb()
            except Exception as e:  # noqa: BLE001 — 单回调异常不阻断收尾
                self.logger.warning(
                    "agent_runner",
                    f"run 终态回调执行异常（run={base}, subscriber={name}）: {e}",
                )

    # ── 车道级在飞登记（planned-restart-drain B/D2）───────────────────────
    # 非 agent_runner 派生的车道进程（run_impl_ocr 的 ocr 子进程等）不在
    # _running_agents 注册表——排水集合对其是盲区，重启即丢工作且载体被当
    # 无主回收。登记制（design D2）：车道以 Popen 句柄自觉注册，execvp 改名
    # 天然覆盖（同 PID）；刻意独立于 _running_agents——车道键不是 run_id，
    # 混入会令 checkpoint 广播 / interrupted 标记 / run 保全误作用在车道上。

    def _lane_registry(self) -> dict:
        """车道登记表（key → (Popen, done_event|None)）。

        生产路径 ``__init__`` 已建态，不会触达下方建态分支；惰性回退仅对齐
        _cancel_requested 先例，让测试以 ``AgentRunner.__new__`` 绕过
        ``__init__`` 的实例同样安全（该场景单线程，无并发建态竞态）。
        """
        reg = self.__dict__.get("_lane_processes")
        if reg is None:
            reg = {}
            self.__dict__["_lane_processes"] = reg
        return reg

    def register_lane_process(self, key: str, proc, done_event=None) -> None:
        """车道进程在飞登记：进入排水集合，规划性重启排水等待其收尾。

        Args:
            key: 车道实例键（如 ocr 车道 run_id）；同键重复登记以后者覆盖。
            proc: ``subprocess.Popen`` 句柄（存活判定 poll() is None）。
            done_event: 可选 ``threading.Event``，车道线程落终态后 set——
                shutdown 收口据此 bounded 等待车道收尾，避免进程先于终态退出。
        """
        self._lane_registry()[key] = (proc, done_event)
        self.logger.info(
            "agent_runner",
            f"lane process registered: {key} (pid={getattr(proc, 'pid', '?')})",
        )

    def unregister_lane_process(self, key: str) -> None:
        """车道进程注销（收尾/异常路径均须调用；幂等）。"""
        self._lane_registry().pop(key, None)

    def running_lane_ids(self) -> list:
        """当前在飞车道键列表（poll() 为 None = 存活）——排水集合车道段。"""
        return [
            key for key, (proc, _ev) in list(self._lane_registry().items())
            if proc.poll() is None
        ]

    def terminate_lane_processes(
        self, grace: float = AGENT_TERMINATE_GRACE_SECONDS
    ) -> list:
        """登记车道进程的有序终止收口：SIGTERM → grace 宽限 → SIGKILL。

        planned-restart-drain D3：对齐 liveness.wait_for_running_agents 语义——
        先 SIGTERM 让车道子进程收尾，grace 秒内未退出者 SIGKILL 兜底；随后对
        提供 done_event 的车道 bounded 等待其线程落终态（产物/终态事件/worktree
        清理），避免 daemon 进程先于车道终态退出。返回被终止的车道键列表；
        登记表为空时零开销返回空。
        """
        # 方法入口一次快照、下方两循环共用同一份：车道线程在 communicate()
        # 返回后即自行注销（常早于 SIGTERM 循环的 wait(grace) 返回），若
        # done-event 循环重读活登记表，条目多已被弹出、ev.wait() 被静默跳过
        # ——bounded 终态等待保证落空（planned-restart-drain D3）。
        reg_items = list(self._lane_registry().items())
        terminated: list = []
        for key, (proc, _ev) in reg_items:
            try:
                if proc.poll() is not None:
                    continue
                # 整组投递（code-review item 95b8ec2f2e77，对齐 attempt 清场
                # 单点 _signal_attempt_child / ADR-291「新增清场点必须走守
                # 卫」）：车道子进程 start_new_session=True 独立成组（ocr 车
                # 道先例，bin/ocr_review.py 并发拉起 scan 孙进程），只杀组长
                # 会让组内孙进程持管道写端残留——车道线程 communicate 读不
                # 到 EOF、正常兜底清场要等满 lane_timeout，daemon 先退出时
                # 孙进程以孤儿形态继续消耗 API 配额。登记表不记录 spawn 旗
                # 标，传 True 仅表整组意图：helper 投递前运行期核实 pgid==
                # pid，非组长车道（pgid!=pid）自动回退 send_signal 直杀直接
                # 子进程，既有非组车道语义逐位不变；守卫拒绝/组已不存在按
                # guard_killpg 契约静默收口。SIGTERM→grace 宽限→SIGKILL 序列
                # 与原日志语义不变。
                self._signal_attempt_child(
                    proc, True, pal.SIGTERM,
                    caller="runner.terminate_lane_processes")
                try:
                    proc.wait(timeout=max(grace, 0.0))
                except subprocess.TimeoutExpired:
                    self.logger.warning(
                        "agent_runner",
                        f"lane process did not exit within {grace}s, SIGKILL: {key}",
                    )
                    try:
                        self._signal_attempt_child(
                            proc, True, pal.SIGKILL,
                            caller="runner.terminate_lane_processes")
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    except ProcessLookupError:
                        pass
                terminated.append(key)
            except ProcessLookupError:
                pass  # 已退出（竞态）
            except Exception as e:  # noqa: BLE001 — 单车道失败不阻塞其余收口
                self.logger.warning(
                    "agent_runner", f"lane process terminate failed: {key}: {e}"
                )
        # 车道线程落终态 bounded 等待（SIGTERM 后 communicate 返回 → 车道线程
        # finally 写产物/终态事件并 set done_event）
        for key, (_proc, ev) in reg_items:
            if ev is not None:
                try:
                    ev.wait(timeout=max(grace, 0.0))
                except Exception:  # noqa: BLE001
                    pass
        return terminated

    def broadcast_restart_checkpoint(self, reason: str = "planned restart") -> list:
        """restart 排水前向每个在飞 run 广播一次 checkpoint 信号（写即返回）。

        add-pipeline-throughput-governance D3 / graceful-restart-drain：daemon 收到
        restart_request、停止新派发后调用。对每个在飞 run 原子写 run 控制旗标
        ``.fenix/runs/<run_id>.checkpoint.json``（含 created/reason），促使实现侧
        有响应语义的 run 尽快落盘进度声明收尾；无响应语义的 run 不读该文件、
        best-effort 忽略——处理路径与未广播时完全一致（无新增失败终态、无打回，
        超窗强杀与恢复续做行为不变）。

        写后即返回，MUST NOT 阻塞排水等待；单 run 写入失败只记 warning
        （逐 run best-effort，不影响其余 run 与排水流程）。

        Returns: 成功写入旗标的 run_id 列表（供调用方留痕于排水日志）。
        """
        dispatched: list = []
        # code-review item 777a56554bdf：广播前顺带回收陈旧旗标。旗标是排水期
        # 一次性单向信号，只对在飞 run 有意义；消费链路核实结论：全仓检索无
        # 读取方（core/ 仅此写点，tests/ 仅断言写侧语义），「有响应语义的
        # run」的读取链路在仓内不可见。清理点选在旗标唯一写者处而非
        # _execute_agent 终态 finally：_running_agents 的登记点在 _run_agent
        # 内，dispute-judge / spec-review 等维护车道直调 _run_agent、不经
        # _execute_agent 收口，终态清理会漏掉这批旗标；archive_spec_runs 只
        # 扫 *.jsonl（SPEC 生命周期口径）也不覆盖。此处按「run 已不在在飞
        # 注册表（或进程已退出）即删」回收，覆盖任意车道与跨 daemon 残留，
        # 不再随派发量线性累积；单文件失败 best-effort 忽略，不影响广播与
        # 排水流程。
        try:
            _live_ids = set(self.running_run_ids())
            for _stale in (self.project_root / ".fenix" / "runs").glob(
                    f"*{RESTART_CHECKPOINT_FLAG_SUFFIX}"):
                if _stale.name.removesuffix(RESTART_CHECKPOINT_FLAG_SUFFIX) in _live_ids:
                    continue
                try:
                    _stale.unlink()
                except OSError as e:
                    self.logger.debug(
                        "agent_runner",
                        f"restart checkpoint 陈旧旗标回收失败（忽略）: "
                        f"{_stale.name}: {e}",
                    )
        except OSError:
            pass  # runs 目录不可枚举：回收失败不影响广播主流程
        for rid in self.running_run_ids():
            try:
                runs_dir = self.project_root / ".fenix" / "runs"
                runs_dir.mkdir(parents=True, exist_ok=True)
                # 旗标路径单源（evo-drain-inflight-run-protection 2.2）：
                # 广播与读取侧共用 run_files.restart_checkpoint_flag_path，
                # 不再各自手写 `<run_id>.checkpoint.json` 字面。
                flag = restart_checkpoint_flag_path(self.project_root, rid)
                payload = {
                    "run_id": rid,
                    "action": "checkpoint",
                    "reason": reason,
                    "created": datetime.now(timezone.utc).isoformat(),
                }
                fd, tmp_name = tempfile.mkstemp(
                    dir=str(runs_dir), prefix=f".{rid}.checkpoint.", suffix=".tmp"
                )
                # code-review item 3db27e866e4d：对齐 _write_atomic 手法——
                # json.dump / os.replace 抛错时 finally 兜底 unlink 临时文件，
                # 避免 .fenix/runs 留 .tmp 尸体随逐 run best-effort 重试持续累积。
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(payload, f, ensure_ascii=False, indent=2)
                    os.replace(tmp_path, flag)
                finally:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass
                dispatched.append(rid)
                self.logger.info(
                    "agent_runner",
                    f"restart checkpoint broadcast: '{rid}' 旗标已写"
                    f"（reason={reason}；无响应语义的 run best-effort 忽略）",
                )
            except Exception as e:
                self.logger.warning(
                    "agent_runner",
                    f"restart checkpoint broadcast: '{rid}' 写旗标失败"
                    f"（best-effort 忽略，不影响排水）: {e}",
                )
        return dispatched

    def drain_wait(self, timeout: float) -> list:
        """规划性重启排水：等在跑 run 自然终态，不再对其发 terminate。

        interrupt-recovery-preserve D1/D4：daemon 收到 SIGTERM 且 restart_request
        在册时进入排水模式——禁新派发已由 shutting_down 保证，此处只等在册 run
        收工（run 自身 timeout 兜底），到期仍残留的 run_id 列表原样返回，由
        shutdown 流程据侧车保全后走现行 terminate 收口。

        planned-restart-drain B：排水集合扩展覆盖登记车道进程
        （running_lane_ids）——run 与车道全部安静才提前返回；返回值契约不变
        （仅 run_id，车道不进 run 保全/terminate 链），车道超窗残留由
        ``terminate_lane_processes`` 在 shutdown 收口有序终止。

        Args:
            timeout: 排水窗口秒数（agents.run_drain_max_seconds 生效值）。

        Returns: 窗口到期仍未终态的在跑 run_id 列表（空 = 全部自然收工）。
        """
        deadline = time.time() + max(0.0, timeout)
        remaining = self.running_run_ids()
        if not remaining and not self.running_lane_ids():
            return []
        while time.time() < deadline:
            remaining = self.running_run_ids()
            if not remaining and not self.running_lane_ids():
                return []
            time.sleep(0.5)
        return self.running_run_ids()

    # ── run 终止指标落盘（fix-observability-gaps 1.x） ─────────────────────────
    # 每次 run 进入终态时写一条结构化指标（复用既有日志设施，不新建 metrics
    # 目录/消费者；design D1）。字段与 spec「run 终止指标结构化落盘」对齐：
    # run_id / spec / agent_type / duration_seconds / turns / usage 四分项 /
    # cost_usd / terminal / provider。usage/cost 直接取自 _extract_usage_info
    # 的既有产出（add-cost-observability D1），不重复计算（任务 1.2）；
    # cost_usd 只做事件留痕，页面成本口径维持 dashboard 既有计价表
    # （任务 1.6，不叠加、不双源）。

    def _run_provider_marker_name(self, run_file) -> "str | None":
        """读 run jsonl 头部 provider_marker 行的 provider 名（stall 留痕用）。

        evo-add-api-stall-disposition-closeout 3.1：provider_marker 由派发/
        车道侧在 attempt 进程派发**前**写入（failover-dispatch「产物可追溯」），
        故 marker 恒在本文件头部窗口内——头部 64KiB 读取足够（与尾部窗口读取
        的 ratelimit 幂等检查同量级）。读取/解析失败与 marker 缺失一律返回
        None（provider 未知如实留痕），MUST NOT 抛异常打断延迟采样旁路。
        """
        try:
            with open(run_file, "rb") as f:
                head = f.read(65536).decode("utf-8", "replace")
        except OSError:
            return None
        for line in head.splitlines():
            if '"type": "provider_marker"' not in line:
                continue
            # 子串预筛命中后复核 JSON type（防嵌入代码/回显的伪命中行）
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "provider_marker":
                name = ev.get("provider")
                return str(name) if name else None
        return None

    def _register_run_harness(self, run_id: str, adapter) -> None:
        """把该 run 的 adapter.name 记入 run 级品牌登记（add-harness-brand-projection 2.1）。

        派发/spawn 装配时刻调用（此刻读到的 adapter 即本 run 进程的实际驱动
        者，读进程级全局无收尾串号问题）；登记值供 _log_run_metrics 收尾取用。
        同 run_id 重复登记为 no-op（dispatch 装配先行、_run_agent spawn 装配
        no-op 跟进，保持先登记者的终态外口摘除权）。

        摘除责任：dispatch 家族（_execute_agent 装配）条目由其 finally 统一
        摘除；直调 _run_agent 的一次性车道条目由 _log_lane_run_metrics 收尾
        消费后摘除。

        惰性回退（``__dict__.setdefault``）：以 ``AgentRunner.__new__`` 绕过
        __init__ 的测试替身仍可用，对齐 _turn_branch_state 的惰性回退惯例。
        """
        registry = self.__dict__.setdefault("_run_harness", {})
        # 登记键单点归一（code-review item 9b092e63a0a1）：与同族
        # _register_run_provider_source / _probe_spawn_toolface 对齐——键空间
        # 恒为归一化 base run_id，不再依赖调用方先归一（_run_agent 7419 侧
        # 已归一、_execute_agent 侧原样传入）。归一幂等，base 形态输入零
        # 变化；未来若有 attempt 形态 id 直调也不再与 _log_run_metrics 的
        # 归一化取键错位（静默回落 claude 兜底）。
        key = self._normalize_run_id(run_id)
        if key not in registry:
            registry[key] = getattr(adapter, "name", "") or "claude"

    def _register_run_provider_source(
        self, run_id: str, env_overrides: Dict[str, str] | None,
    ) -> None:
        """回落形态判定与归因登记（add-harness-default-key-fallback 2.2）。

        SpawnRequest 原料无 provider 链（env_overrides 无 ANTHROPIC_BASE_URL/
        ANTHROPIC_API_KEY，与 adapter 内链键缺席判定同源）即回落形态——登记
        ``_run_provider_source[base_run_id] = "harness-default"``，供
        _log_run_metrics 收尾消费（消费即摘除，对齐 _run_toolface 口径）写入
        run_metrics 行 ``provider_source`` 键；显式链 run 不登记、metrics 行
        无该键（读侧缺省=显式链，不重载既有 provider/model 键语义）。全车道
        必经 _run_agent，判定单点覆盖 dispatch 家族与直调一次性车道。
        """
        _eo = env_overrides or {}
        if ((_eo.get("ANTHROPIC_BASE_URL") or "").strip()
                or (_eo.get("ANTHROPIC_API_KEY") or "").strip()):
            return
        registry = self.__dict__.setdefault("_run_provider_source", {})
        registry[self._normalize_run_id(run_id)] = "harness-default"

    # spawn 面基础工具名单（evo-review-empty-product-redispatch 4.1）：预检
    # 判定「显式 allowedTools 是否覆盖基础工具」的基准集——agent 审查/实现
    # 依赖这六件的可用性（2026-10-23 事故：agent 对基础工具做 ToolSearch 回
    # No matches 即推断缺失放弃，若装配面真排除了它们则放弃是正确行为，预检
    # 必须能区分「装配面真缺」与「agent 误判」）。
    TOOLFACE_BASIC_TOOLS = ("Bash", "Read", "Write", "Edit", "Grep", "Glob")

    def _probe_spawn_toolface(self, run_id: str, argv: list) -> dict:
        """spawn 装配后的工具面预检（evo-review-empty-product-redispatch 4.1）。

        检什么：spawn argv 的 ``--allowedTools`` 面（claude CLI 工具白名单）。
        agent_runner 全仓此前无任何 allowedTools 预检——装配面若显式收窄到
        排除基础工具，agent 「工具缺失放弃」就是正确行为而非模型方差，事后
        取证必须能区分两者。预检结果登记进 ``_run_toolface``（键 base run_id，
        收尾 _log_run_metrics 消费即摘除），并返回给调用点留痕。

        probe 四值：
        - ``toolface-unrestricted``：argv 无 --allowedTools（现状默认，全工具面）；
        - ``toolface-declared``：显式白名单且覆盖至少一个基础工具；
        - ``toolface-missing-basic-tools``：显式白名单但基础工具全被排除
          （装配面缺陷，记 WARNING——run 大概率重演工具缺失放弃形态）；
        - ``toolface-no-argv``：argv 非法（非 list/空），按未知面登记。
        """
        declared = False
        tools: list = []
        if isinstance(argv, list) and argv:
            i = 0
            while i < len(argv):
                arg = argv[i]
                if arg == "--allowedTools" and i + 1 < len(argv):
                    declared = True
                    raw = argv[i + 1]
                    i += 2
                elif isinstance(arg, str) and arg.startswith("--allowedTools="):
                    declared = True
                    raw = arg.split("=", 1)[1]
                    i += 1
                else:
                    i += 1
                    continue
                # CLI 白名单形态兼容：逗号/空白分隔（--allowedTools "Bash Read"）
                # 与多值重复出现（后者由 while 循环自然累加）。
                for tok in str(raw).replace(",", " ").split():
                    if tok and tok not in tools:
                        tools.append(tok)
        else:
            entry = {"declared": False, "tools": [], "probe": "toolface-no-argv"}
            self.__dict__.setdefault("_run_toolface", {})[
                self._normalize_run_id(run_id)] = entry
            return entry
        if not declared:
            probe = "toolface-unrestricted"
        elif tools and not (set(tools) & set(self.TOOLFACE_BASIC_TOOLS)):
            probe = "toolface-missing-basic-tools"
        else:
            probe = "toolface-declared"
        entry = {"declared": declared, "tools": tools, "probe": probe}
        if probe == "toolface-missing-basic-tools":
            self.logger.warning(
                "agent_runner",
                f"工具面预检：run {run_id} 显式 allowedTools 排除全部基础工具"
                f"（{', '.join(self.TOOLFACE_BASIC_TOOLS)}）——装配面缺陷，"
                f"agent 将无法读/写/执行，预期以 TOOLFACE-MISSING 形态失败",
            )
        self.__dict__.setdefault("_run_toolface", {})[
            self._normalize_run_id(run_id)] = entry
        return entry

    def _log_run_metrics(
        self,
        *,
        run_id: str,
        spec_name: str,
        agent_type: str,
        duration_seconds: float,
        turns: int,
        usage_info: dict,
        terminal: str,
        provider: str | None = None,
        model: str | None = None,
        latency: dict | None = None,
        toolface: dict | None = None,
        admission: dict | None = None,
        early_exit: dict | None = None,
    ) -> None:
        """写一条 run 收尾结构化指标（成功/失败/取消/中断等终态各一条）。

        复用 ``self.logger.info(component, message, context)`` 落盘（JSON 行，
        context 为结构化字段）；落盘失败仅记 warning，绝不阻断 run 收尾。

        ``latency``（evo-add-api-stall-observability 1.3③）：可选承接 run 末
        延迟摘要的同一 ``latency_stats`` 结果（单一真源，禁止二次采样）。本
        方法既有调用点（run_planner/_prepare_worktree/_attempt_top_guards/
        _finalize_success/_resolve_provider_candidate/_exhausted_result 等提
        前终态路径）均在 ``_run_agent`` 之外、无样本上下文，不传参时按零样
        本回退（latency_rounds=0 / latency_stalls=0 / latency_max=None）。

        ``toolface``（evo-review-empty-product-redispatch 6.1）：可选承接工具
        面留痕——spawn 预检结果（_probe_spawn_toolface 登记）与 TOOLFACE-
        MISSING 分类。不传参时回退取 ``_run_toolface`` 登记并**消费即摘除**
        （对齐 _run_harness 收尾摘除口径，防长驻 daemon 无界增长）；调用方
        显式传参（如车道侧从终局文本补出 TOOLFACE-MISSING 分类）时以传参为
        准并同样摘除登记，防重复消费。

        工具面字段**恒落键**（验证修复 BUG-05）：``toolface_probe`` /
        ``toolface_declared`` / ``toolface_tools`` / ``toolface_missing`` 四键
        每行都写，两来源皆缺（提前终态路径 run 未 spawn、登记未及建立、或
        最小装配替身无登记）时以未观测值 None 占位——省略键的
        形态会让「预检未跑」与「预检通过」在指标行上不可区分，事后取证盲区
        （验证场景断言收尾行必含工具面键）。
        取登记键经 ``_normalize_run_id`` 归一，但该方法对最小替身可能不存在
        （AgentRunner.__new__ 直构的轻量上下文/独立 ``_log_run_metrics`` 调用
        形态）——经 getattr 回退原样 run_id，登记缺失只意味着无预检数据，
        MUST NOT 因此击穿整条指标落盘（此前 ``self._normalize_run_id`` 裸访问
        在替身上 AttributeError → except 分支吞成一条 warning，metric 行整体
        丢失）。

        ``admission``（narrow-review-fix-loop）：可选台账准入留痕（
        ``{"admission_skipped": n}``）——行携带 ``admission_skipped`` 键；
        不传时行不带该字段（与 ``toolface`` 双端参数先例同款向后兼容，
        零丢弃轮次以缺键表达）。

        ``early_exit``（add-review-early-exit-takeover 1.2）：可选审查早退
        留痕（``{"early_exit": True, "undispatched_batches": <n>}``）——行
        携带 ``early_exit=true`` 与 ``undispatched_batches=<n>`` 键；不传时
        行不带该字段（与 ``admission`` 同款条件落键，非早退行零变化）。
        """
        usage = usage_info or {}
        latency = latency or {}
        # logger 未装配（最小装配替身/降级态）时整体跳过：指标落盘是纯观测，
        # 且 except 分支再调 self.logger.warning 会对 None 二次抛 AttributeError
        # 穿透 run 收尾——违背本方法「绝不阻断 run 收尾」契约。取值走
        # getattr：经门面 __getattr__ 的裸访问在未装配名上抛 AttributeError
        # 而非得 None，恰好击穿本处「未装配即跳过」前提（AgentRunner.__new__
        # 替身即此形态，见 _register_run_harness 惰性回退注释）
        logger = getattr(self, "logger", None)
        if logger is None:
            return
        try:
            # add-harness-brand-projection 2.1：harness 键（品牌投影真相源）——
            # 收尾从 run 自身上下文取派发/spawn 装配时登记的 adapter.name；
            # adapter 未装配的提前终态路径（登记缺失，如排队期取消）省略该键，
            # 读侧缺省 claude 兜底。MUST NOT 在此读进程级 get_current_adapter()
            # （并发 run 收尾串号，见 _run_harness 声明处注释）。
            metric_ctx = {
                "metric_type": "run_metrics",
                "run_id": run_id,
                "spec": spec_name,
                "agent_type": agent_type,
                "duration_seconds": round(float(duration_seconds or 0), 3),
                "turns": int(turns or 0),
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cache_creation_input_tokens": int(
                    usage.get("cache_creation_input_tokens") or 0),
                "cache_read_input_tokens": int(
                    usage.get("cache_read_input_tokens") or 0),
                "cost_usd": usage.get("cost_usd"),
                "terminal": terminal,
                "provider": provider,
                # evo-refine-midflight-outlier-dims 2.1：接通休眠形参 model——
                # run 实际使用的模型标识原样记录（未观测为 None），不做跨
                # provider/harness 归一，仅供轮次通胀与模型版本对照。
                "model": model,
                # evo-add-api-stall-observability 1.3③：停滞指标（零样本
                # 回退 0/0/None）。
                "latency_rounds": int(latency.get("rounds") or 0),
                "latency_stalls": int(latency.get("stalls") or 0),
                "latency_max": latency.get("max"),
                # evo-add-lane-stall-daily-budget-accounting 1.2：停滞总秒键
                # （latency_stats 单点求和，design D1 下游全复用；零样本回退
                # 0）。_metrics_latency 与成功路径两条终态链都汇于本 metric_ctx
                # 组装，单点透传即同覆盖。
                "latency_stall_total_seconds": float(
                    latency.get("latency_stall_total_seconds") or 0.0),
                # evo-add-run-stall-budget-warning 1.3：分级计数键恒落（与
                # 汇总行 warning=N info=M / 转录行同源；无分级上下文的提前
                # 终态路径零样本回退 0/0，与工具面恒落键同理由——省略键会让
                # 「未分级」与「全零」在指标行上不可区分）。
                "latency_grade_counts": dict(
                    latency.get("latency_grade_counts")
                    or {"warning": 0, "info": 0}),
            }
            # 取键经 _normalize_run_id 归一（code-review item 70a75377ee1c）：
            # 登记侧 _register_run_harness 按归一化 base 键写入，取键不归一
            # 会在未来以 attempt/sub_run_id 形态调用本方法时静默取空、读侧
            # 回落 claude 兜底造成品牌投影失真；getattr 回退对齐下方
            # provider_source/toolface 两表取键写法（最小替身无该方法）。
            _h_norm = getattr(self, "_normalize_run_id", None)
            _h_key = _h_norm(run_id) if callable(_h_norm) else str(run_id)
            harness = getattr(self, "_run_harness", {}).get(_h_key)
            if harness:
                metric_ctx["harness"] = harness
            # 回落归因标记（add-harness-default-key-fallback 2.2）：回落 run
            # （spawn 装配时无 provider 链）写 provider_source=harness-default；
            # 显式链 run 不登记、行无该键（读侧缺省=显式链）。消费即摘除
            # （对齐 _run_toolface 口径——同 base run_id 的重试 attempt 每次
            # spawn 重新登记，metrics 行与行不串）。
            _ps_registry = self.__dict__.setdefault("_run_provider_source", {})
            _ps_norm = getattr(self, "_normalize_run_id", None)
            _ps_key = _ps_norm(run_id) if callable(_ps_norm) else str(run_id)
            _ps = _ps_registry.pop(_ps_key, None)
            if _ps:
                metric_ctx["provider_source"] = _ps
            # 工具面留痕（evo-review-empty-product-redispatch 6.1）：预检结果
            # （spawn 装配登记）为底、调用方显式传参覆盖合流（如车道侧从终局
            # 文本补出 TOOLFACE-MISSING 分类）；消费即摘除（对齐 _run_harness
            # 收尾摘除口径，防长驻 daemon 无界增长）。分类字段 toolface_missing：
            # TOOLFACE-MISSING fail-fast 标记的观测；两来源都不含分类、预检亦
            # 未判装配面缺基础工具时为 None（未观测）。四键恒落（未观测 None
            # 占位，验证修复 BUG-05——省略键使「未跑预检」与「预检通过」不可
            # 区分）。登记键归一经 getattr 回退（最小替身无 _normalize_run_id，
            # 裸访问 AttributeError 会击穿整条指标落盘）。
            tf_registry = self.__dict__.setdefault("_run_toolface", {})
            _norm = getattr(self, "_normalize_run_id", None)
            _tf_key = _norm(run_id) if callable(_norm) else str(run_id)
            _tf_base = tf_registry.get(_tf_key)
            tf = dict(_tf_base) if isinstance(_tf_base, dict) else {}
            if isinstance(toolface, dict):
                tf.update(toolface)
            tf_registry.pop(_tf_key, None)
            _tf_missing = tf.get("missing")
            if _tf_missing is None:
                _tf_missing = (
                    tf.get("probe") == "toolface-missing-basic-tools"
                ) if tf else None
            metric_ctx["toolface_probe"] = tf.get("probe")
            metric_ctx["toolface_declared"] = (
                bool(tf.get("declared")) if tf else None)
            metric_ctx["toolface_tools"] = (
                list(tf.get("tools") or []) if tf else None)
            metric_ctx["toolface_missing"] = _tf_missing
            # 台账准入留痕（narrow-review-fix-loop）：条件落键（不传时行不带
            # 该字段，与 latency 零样本回退的恒落键不同——丢弃计数只在有
            # 丢弃轮次有信息量，恒落 0 会让「漂移回升」信号淹没在基线里）。
            if isinstance(admission, dict):
                _adm = admission.get("admission_skipped")
                if _adm is None:
                    _adm = admission.get("skipped_admission")
                try:
                    metric_ctx["admission_skipped"] = int(_adm or 0)
                except (TypeError, ValueError):
                    metric_ctx["admission_skipped"] = 0
            # 审查早退留痕（add-review-early-exit-takeover 1.2）：条件落键
            # （不传时行不带该字段）——早退行才携带分类，非早退行零变化。
            if isinstance(early_exit, dict) and early_exit.get("early_exit"):
                metric_ctx["early_exit"] = True
                try:
                    metric_ctx["undispatched_batches"] = int(
                        early_exit.get("undispatched_batches") or 0)
                except (TypeError, ValueError):
                    metric_ctx["undispatched_batches"] = 0
            logger.info(
                "agent_runner",
                f"run metrics: {agent_type} {terminal} '{spec_name}'",
                metric_ctx,
            )
            # add-dsh-adapter-integration 4.2/4.3：usage 降级标记随 run_metrics
            # 入账（dsh 通道 usage_source=available/unavailable/unobserved；
            # claude usage_info 无该键不落，指标行零变化）。
            if usage.get("usage_source") is not None:
                logger.info(
                    "agent_runner",
                    f"run metrics usage source: {agent_type} '{spec_name}' "
                    f"usage_source={usage.get('usage_source')}",
                    {
                        "metric_type": "run_metrics",
                        "run_id": run_id,
                        "usage_source": usage.get("usage_source"),
                    },
                )
        except Exception as e:  # 指标落盘失败不得阻断 run 收尾
            try:
                logger.warning(
                    "agent_runner",
                    f"run metrics 落盘失败 '{spec_name}' ({run_id}): {e}",
                )
            except Exception:
                pass  # warning 通道同样失效时放弃留痕，收尾契约优先

    @property
    def _extension_baselines(self):
        return self._liveness._extension_baselines

