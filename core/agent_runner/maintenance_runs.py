"""
maintenance_runs.py — 维护型 run（refactor-agent-runner-module D3）。

从 runner.py 拆出的 Administrator / 每日自省 / 框架自进化三类运维 run 及其配套
（_clear/_delete/_read_admin_disposition、_clear/_delete/_read_self_review_out、
_accumulate_self_review_tokens、_delete_evolution_out、_accumulate_evolution_tokens、
_get_admin_model）。纯结构搬移，零行为变化。

本模块 MUST NOT `import runner`（D2b 规则 1）：门面依赖（_build_prompt /
_run_agent / _get_config / _get_agent_model_assignment / _ensure_agent_config_dir /
_write_provider_marker / _extract_usage_info / logger / project_root）一律以显式
`runner`（AgentRunner 实例）参数注入；兄弟函数间调用一律 `runner.<方法名>`
（D2b 规则 2，实例属性打桩不被绕过）。

车道入口的 run_id 申领有两种并存形态（code-review item 9e7b245dd337 分工记载）：
code-review 车道经门面属性 ``runner._unique_code_review_run_id()``——该 helper
经 runner.py 转发表注册，实例属性打桩缝隙被车道单测广泛依赖（直调模块函数会
静默绕过打桩，见转发表注册处注释）；其余五车道（admin / self-review / evolution
/ regression / code-fix）直调模块级函数并显式传 runner。两种形态生产路径殊途
同归、行为一致。

DEFAULT_GATEWAY_MODEL 随 `_get_admin_model` 同迁本模块（D2b 规则 3），
`admin_disposition_path` / ADMIN_DISPOSITION_* 随 `run_administrator` 同迁；
均由 runner.py re-export（D2b 规则 4）。
"""

import dataclasses
import hashlib
import json
import math
import os
import re
import shlex
from core.platform import api as pal
from core.fs_utils import flock_exclusive, flock_release
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from core.agent_runner.result_gate import (
    AdminDisposition,
    CodeFixResult,
    CodeReviewResult,
    EvolutionResult,
    RegressionResult,
    SelfReviewResult,
    # 私有名跨模块复用（code-review item f6581e73f967）：产物硬门实现留在
    # result_gate，此处并入同源单条 import，增删导出只改这一处。gate 消费
    # 走详细版 _repo_code_review_gate_face（失败面摘要，evo-review-empty-
    # product-redispatch 1.2）；str|None 薄封装版保留给 runner.py re-export
    # 与 tests 直取（runner.py:53 import 面）。
    _repo_code_review_gate_face,
)
from core.code_review import (
    clear_pending_writeoff,
    resolve_snapshot,
    save_code_review_state,
    upsert_findings,
)
from core.agent_runner.run_files import (
    append_run_line,
    read_restart_checkpoint_flag,
    restart_checkpoint_flag_path,
)
# evo-add-api-stall-disposition-closeout 2.3：stall 意图升级判据与分级纯函数
# 单源（stats["max"] > STALL_ROUND_ESCALATE_SECONDS 等价 warning-escalated 档）。
from core.agent_runner.latency import STALL_ROUND_ESCALATE_SECONDS
from core.proc_utils import guard_killpg
from core.self_review import REVIEW_OUT_PREFIX as _SELF_REVIEW_OUT_PREFIX
from core.timelib import from_epoch, now_local

# 无 provider 分配的 agent（含 Administrator）走默认网关（cc-switch）时 --model 用的
# 官方模型名。provider 已分配的 agent，其 --model 直接取该 agent 分配的网关模型名
# （model 字段，如 deepseek-v4-flash）——见 fenixd-sdk-model-routing：--model 即实际
# 发给网关的模型名，ANTHROPIC_MODEL 被 --model 覆盖不生效。本常量只作 fallback。
# 随消费者（_get_admin_model）同迁本模块，runner.py re-export。
DEFAULT_GATEWAY_MODEL = "claude-sonnet-5"

# ── Administrator 处置状态实例文件（fix-admin-run-blocks-mainloop D3）─────
# 处置状态文件按 run 实例分离：每个 admin run 使用独立文件
# .fenix/admin_disposition-<run_id>.json，并行实例互不覆盖。
# 旧全局路径 .fenix/admin_disposition.json 不再读写（残留文件由拾取侧清扫）。
ADMIN_DISPOSITION_PREFIX = "admin_disposition-"
ADMIN_DISPOSITION_GLOB = "admin_disposition-*.json"

# admin 处置记录 result 合法枚举（run_administrator 产物硬门第二道门的取值
# 口径；agents/administrator.md 指令枚举 resolved | partially-resolved |
# escalated，admin_monitor 终态消费另认 failed；pending 是框架唤起前自身的
# 占位值、interrupted 是 monitor 孤儿接管自写值，均非管理员终态取值）。
# 缺省/非法值一律 fail-closed 折算失败（词表单源对齐 ARBITER_REPORT_OUTCOMES
# 先例，code-review item 2c3f123935fe）。
ADMIN_DISPOSITION_RESULTS = ("resolved", "partially-resolved", "escalated", "failed")

# ── 失败取证参数（orphaned-state-probe-calibration 1.5） ─────────────
# run_administrator 非零退出失败证据的取值上限：原始 stderr 取末 N 行、
# 整体截断 4KB；run 产物取末 3 条带 timestamp 事件。
_ADMIN_FAILURE_STDERR_TAIL_LINES = 10
_ADMIN_FAILURE_STDERR_MAX_CHARS = 4 * 1024
_ADMIN_FAILURE_TS_EVENTS = 3


def _admin_failure_evidence(runner, run_id: str, exc: Exception) -> dict:
    """维护车道（administrator/arbiter）run 非零退出的可定位失败证据（orphaned-state-probe-calibration 1.5）。

    四项，全部来自异常本身（`_run_agent` 抛出的 RuntimeError 携带原始信号，
    runner.py:2983-2985）与 run 产物：
    - ``stderr_tail``：``getattr(exc, "stderr_lines", [])`` 末 N 行原始 stderr，
      拼接后截断 4KB（不止 error-attribution-denoise 过滤后的 5 行——原始
      现场逐条保留，unrecognized_model 类死因在此可定位）；
    - ``exit_code``：``getattr(exc, "exit_code", None)``；
    - ``provider_model``：run 产物内 ``provider_marker`` 事件的
      provider/model（所在车道实际驱动的模型@网关，定位「模型不被网关
      接受」类失败的关键证据）；
    - ``recent_event_timestamps``：run 产物末 3 条**带 timestamp** 事件的
      时间戳——MUST 跳过无 timestamp 的 error/stderr/result/provider_marker/
      system 事件（这些终态/旁路事件不落时间戳，否则恒为空）。

    原始 stderr 只进独立证据字段（返回 dict），**不得**回填 ``error`` 归因
    文本——error-attribution-denoise D5 的全局降噪语义保持不变。任何读取
    异常降级为空 dict（只影响可定位性，不阻断所在车道主流程）。

    车道中立助手（code-review item 8e91e3bfdef5）：非 administrator 终态
    专用——run_arbiter 的失败 except 分支同样复用本函数生成 arbiter run
    的 failure_evidence（经 _lane_run_failure_epilogue 并入 WARNING extra），
    后续调整签名/字段语义时须一并评估 arbiter 消费面。
    """
    evidence: dict = {
        "exit_code": getattr(exc, "exit_code", None),
        "stderr_tail": "",
        "provider_model": None,
        "recent_event_timestamps": [],
    }
    stderr_lines = getattr(exc, "stderr_lines", None)
    if isinstance(stderr_lines, list) and stderr_lines:
        tail = "\n".join(
            str(line) for line in stderr_lines[-_ADMIN_FAILURE_STDERR_TAIL_LINES:]
        )
        evidence["stderr_tail"] = tail[:_ADMIN_FAILURE_STDERR_MAX_CHARS]
    run_file = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    if run_file.is_file():
        # 逐行流式读取（code-review item ff75971a42b2）：本函数挂在失败收尾
        # 路径（非零退出），整文件 read_text 会把含全部工具输出、可达数百 MB
        # 的转录一次性驻留内存；逐行判定 + 定长尾窗（deque(maxlen=3) 恒存
        # 末 N 条）与原实现返回内容逐点等价，峰值内存 O(1)。
        provider_marker = None
        timestamped = deque(maxlen=_ADMIN_FAILURE_TS_EVENTS)
        try:
            with run_file.open("r", encoding="utf-8", errors="replace") as run_f:
                for line in run_f:
                    try:
                        entry = json.loads(line)
                    except (json.JSONDecodeError, RecursionError):
                        # RecursionError 口径（code-review item 00653c99e30e，
                        # 对齐 _read_arbiter_report/_read_admin_disposition/
                        # _read_terminal_message 既有防御）：超深嵌套转录行
                        # 令 json.loads 抛 RecursionError（RuntimeError 系，
                        # JSONDecodeError 拦不住）——本函数挂在失败收尾路径，
                        # 不吞会顶替 AdminDisposition/失败信封返回；按
                        # docstring「只影响可定位性」降级跳过该行。
                        continue
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("type") == "provider_marker":
                        provider_marker = entry
                    ts = entry.get("timestamp")
                    if isinstance(ts, str) and ts:
                        timestamped.append(ts)
        except OSError:
            pass
        if provider_marker is not None:
            evidence["provider_model"] = {
                "provider": provider_marker.get("provider"),
                "model": provider_marker.get("model"),
                "agent_type": provider_marker.get("agent_type"),
            }
        evidence["recent_event_timestamps"] = list(timestamped)
    return evidence


def admin_disposition_path(project_root: Path, run_id: str) -> Path:
    """某次 admin run 的处置状态实例文件路径。"""
    return Path(project_root) / ".fenix" / f"{ADMIN_DISPOSITION_PREFIX}{run_id}.json"


def _apply_provider_env(
    env_overrides: Dict[str, str], provider: dict, model_override: str, runner
) -> None:
    """取链首选 provider 的 env_overrides 注入口径（五个维护型 run 共用）。

    code-review item 8303928771e4 去重：run_administrator / run_self_review /
    run_evolution / run_code_review / run_code_fix 此前各自复制同一段组装
    （ANTHROPIC_BASE_URL/API_KEY/ANTHROPIC_MODEL/CLAUDE_CONFIG_DIR +
    provider.env 合并），注入口径任何变化（新增默认 env 键、CLAUDE_CONFIG_DIR
    生成规则调整等）都须同步改五处，漏一处即车道间行为漂移（同
    _write_signal_exclusive 去重先例 422ae03395de 的动机）。各车道的
    assignment 回退链顺序不同属设计差异，留在调用侧。
    """
    env_overrides["ANTHROPIC_BASE_URL"] = provider["baseurl"]
    env_overrides["ANTHROPIC_API_KEY"] = provider["apikey"]
    env_overrides["ANTHROPIC_MODEL"] = model_override
    env_overrides["CLAUDE_CONFIG_DIR"] = str(runner._ensure_agent_config_dir(provider["name"], model_override))
    for k, v in (provider.get("env") or {}).items():
        env_overrides[k] = v


def _write_lane_provider_marker(
    runner, run_id: str, spec_name: str, agent_type: str, assignment,
    chain_index: int = 0, chain_len: int = 1, attempt: int | None = None,
) -> None:
    """维护型车道 assignment 命中时写 provider_marker（code-review item
    faea95e2d494）。

    五条维护车道（administrator/self-review/evolution/code-review/code-fix）
    都不经 _execute_agent_inner 的 attempt 环（runner.py 的自动写点），此前
    除 run_administrator 手动写点外，其余四条车道的 run jsonl 无任何
    provider/model 痕迹；而 _admin_failure_evidence 定位「模型不被网关接受」
    类失败正依赖 provider_marker。本助手在各车道 assignment 命中分支统一
    接入，观测口径一致。未命中（回退 _get_admin_model 的默认网关形态）
    不写。写点是观测增强：替身 runner 缺写点或写入失败均不阻断维护 run
    主流程。

    add-maintenance-lane-provider-failover 2.2：链下标/链长/尝试序号参数化
    （缺省 ``0/1/None`` 保持既有单发直连调用点的写点形态不变）——车道接
    入候选环后真实 ``chain_index``/``chain_len``/``attempt`` 由
    runner._run_agent_with_chain_failover 直写 ``runner._write_provider_marker``
    （链上逐候选各写一条），本助手仅在替身 runner 缺候选环的单发回退路径
    使用（此时仍取链首选，0/1 口径如旧）。``attempt`` 非 None 时才追加为
    第 8 个位置参数透传——替身写点若只按既有 7 形参定义（缺 attempt 缺省
    形参），多余位置实参与 keyword 多参同样 TypeError 进 except 降级为
    WARNING（不阻断），但不传可让旧替身照常收到写点。注意（code-review
    item 743d256a5ee4）：全仓唯一调用点（_run_lane_agent_with_failover 的
    替身单发回退路径）不传 attempt，非 None 分支当前无调用方触达，保留作
    车道重试路径接入本助手时的预留形参（届时在调用点透传尝试序号）。
    """
    if not assignment:
        return
    provider, model_override = assignment[0]
    marker_fn = getattr(runner, "_write_provider_marker", None)
    if not callable(marker_fn):
        # 替身/精简 runner 未提供写点（观测通道缺失）→ 跳过，不阻断车道
        return
    try:
        if attempt is None:
            marker_fn(
                run_id,
                spec_name,
                agent_type,
                provider.get("name"),
                model_override,
                chain_index,
                chain_len,
            )
        else:
            # 预留分支（code-review item 743d256a5ee4）：当前全仓唯一调用点
            # 不传 attempt，供车道重试路径接入后按第 8 个位置参数透传。
            marker_fn(
                run_id,
                spec_name,
                agent_type,
                provider.get("name"),
                model_override,
                chain_index,
                chain_len,
                attempt,
            )
    except Exception as e:  # noqa: BLE001 — 观测增强，写失败不阻断维护 run
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"provider_marker 写入失败 {run_id}（不阻断维护 run）: {e}",
            )


def clamp_turn_cap(value, default: int = 300) -> int:
    """``agents.max_turns`` 值的类型钳制核心（全部读点单点，DRY）。

    ConfigLoader.get 不做类型归一化，配置误写成字符串（如 max_turns: "300"）
    传进 _run_agent 后，轮询环 ``turn_count[0] >= current_turn_cap`` 在 int
    与 str 之间比较抛 TypeError，run 收口为与真实死因（配置非法）无关的
    错误形态（code-review item 63835b81527f）。非法值统一回落缺省；非正
    整数（0/负数）同为非法回落，对齐 instant_fail 系列读点 max(1, v) 下限
    钳制惯例。

    放本模块（runner import 本模块、反向禁 import，D2b 规则 1）：维护车道
    调用点写 ``clamp_turn_cap(runner._get_config("agents.max_turns", 300))``
    而非 ``runner._clamped_max_turns()``——精简 duck-typed 测试替身只提供
    ``_get_config`` 门面、不提供 ``_clamped_max_turns`` 方法（重试轮回归
    教训：直调方法令替身路径在调用点求值即 AttributeError，run 未发起即
    崩）；门面方法 ``AgentRunner._clamped_max_turns`` 经本纯函数收敛同一
    钳制语义，消费方（dispute-judge / spec-review / _impl_turn_budget）
    不经本模块调用点、保持方法形态不变。
    """
    try:
        if isinstance(value, bool):
            # bool 是 int 子类，int(True)=1 会把轮次上限静默降为 1，拒绝回落缺省。
            return default
        turns = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    # 非正整数（0/负数）同为非法：cap<=0 时轮询环首轮即触轮数上限、
    # 扩容步长恒 0 空转——回落缺省。
    return turns if turns > 0 else default


def _run_lane_agent_with_failover(
    runner, run_id: str, roles, prompt: str, cwd, fallback_model,
    spec_name: str, agent_type=None,
    marker_spec_name: str | None = None,
    marker_agent_type: str | None = None,
    post_provider_env: Dict[str, str] | None = None,
    max_turns: int | None = None,
) -> tuple:
    """维护车道模型路由 + 候选环薄封装（add-maintenance-lane-provider-failover 2.2）。

    收敛六条维护车道此前各自手写的「解析 assignment（角色回退顺序）→ 取
    链首选 → 组装 provider env → 写 marker → 调一次 ``_run_agent``」重复块
    （同因先例：_apply_provider_env 去重 item 8303928771e4、marker 写点抽取
    item faea95e2d494）：候选环本体单源在 runner
    （``_run_agent_with_chain_failover``，design D1——环需要 circuit/冷却/
    记账门面，放本模块会迫使 runner 反向 import 或复制一份），本助手只
    承接车道差异参数。

    Args:
        runner: AgentRunner 实例（门面依赖注入）。
        run_id: run 标识（run jsonl 落点）。
        roles: 角色回退顺序（按序 ``_get_agent_model_assignment`` 首个命中，
            与各车道既有 ``a or b or c`` 回退链逐字等价，如 code-fix 为
            ``["code-fix", "code-review", "self-review", "administrator"]``）。
        prompt / cwd: 透传 ``_run_agent``（code-fix 车道 cwd 为 worktree）。
        fallback_model: 链为空时的既有回退模型（administrator/arbiter 之外
            的车道为 ``_get_admin_model()`` 默认网关形态）。
        spec_name / agent_type: ``_run_agent`` 形参——个别车道不传 agent_type
            （self-review/evolution：超时覆盖查询面保持现状不扩面）。
        marker_spec_name / marker_agent_type: provider_marker 专用字段（缺省
            与 spec_name/agent_type 同值；self-review/evolution 的 marker 仍
            写车道名而 ``_run_agent`` agent_type 缺省不传）。
        post_provider_env: 每候选 provider env 组装（``_apply_provider_env``）
            之后合并的车道专属 env（D7：evolution 的
            ``CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="0"`` 顺序不变量、code-fix
            的 per-agent env 注入）。
        max_turns: 透传（code-review/code-fix 为 None 不设限）。

    Returns:
        5 元组（与 ``_run_agent`` 同形）+ provider_name（实际候选/回退路径
        None）+ model_override（实际模型名），共 7 元。

    替身 runner 缺候选环（精简 duck-typed 测试替身）→ 回退既有单发直连
    路径（取链首选、marker 0/1 口径、不换候选），与改造前行为逐字段一致
    （R7 fail-open）。
    """
    assignment = None
    for role in roles:
        assignment = runner._get_agent_model_assignment(role)
        if assignment:
            break
    loop_fn = getattr(runner, "_run_agent_with_chain_failover", None)
    if callable(loop_fn):
        return loop_fn(
            run_id=run_id,
            spec_name=spec_name,
            agent_type=agent_type,
            assignment=assignment,
            prompt=prompt,
            cwd=cwd,
            fallback_model=fallback_model,
            post_provider_env=post_provider_env,
            max_turns=max_turns,
            marker_spec_name=marker_spec_name,
            marker_agent_type=marker_agent_type,
        )
    # 替身/精简 runner 未提供候选环 → 既有单发直连路径（fail-open）
    env_overrides: Dict[str, str] = {}
    provider_name = None
    if assignment:
        provider, model_override = assignment[0]
        provider_name = provider.get("name")
        _apply_provider_env(env_overrides, provider, model_override, runner)
        _write_lane_provider_marker(
            runner, run_id,
            marker_spec_name if marker_spec_name is not None else spec_name,
            marker_agent_type if marker_agent_type is not None else agent_type,
            assignment,
        )
    else:
        model_override = fallback_model
    if post_provider_env:
        env_overrides.update(post_provider_env)
    try:
        result5 = runner._run_agent(
            prompt, cwd, run_id, model_override, env_overrides,
            max_turns=max_turns, spec_name=spec_name, agent_type=agent_type,
        )
    except Exception as e:
        # 失败归因上下文挂载（与 runner 候选环同口径的 additive 挂载）：替身
        # 回退路径上抛的异常也要可供车道 except 回填 provider 维度。
        try:
            if getattr(e, "provider_name", None) is None:
                e.provider_name = provider_name
            if getattr(e, "model_override", None) is None:
                e.model_override = model_override
            e.chain_index = 0
            e.chain_len = 1
            e.failed_candidates = []
        except Exception:  # noqa: BLE001 — 挂载失败不改变上抛语义
            pass
        raise
    return (*result5, provider_name, model_override)


def _unique_admin_run_id(runner, spec: str) -> str:
    """生成不冲突的 ``admin-<spec>-<epoch>`` run_id（code-review item d543e3aaf129）。

    秒级时间戳在「同 spec 并行多实例」（如 manual-intervention 与 blocked_stuck
    各一）下可能撞名：admin_disposition-<run_id>.json 实例文件与
    runs/admin-<run_id>.jsonl 会互相覆盖，与 fix-admin-run-blocks-mainloop D3
    声称的「并行实例互不覆盖」相悖。候选的处置实例文件或在飞 run 日志任一
    已存在，即追加 ``-<n>`` 退避（n 从 1 起递增）。

    申领机制收敛于 _claim_run_path（code-review item b15e0a4af66c /
    c0c5a2c7e318，与其余五条维护车道共用同段实现）：仅对
    runs/<candidate>.jsonl 以 ``O_CREAT|O_EXCL`` 原子申领（申领即创建，
    item 6e65b3298af8）、空占位形态，输者退避下一候选——该文件本就由
    _run_agent 经 append_run_line 追加创建（O_APPEND 语义对空占位透明），
    提前落空占位不改变其生命周期。探针只覆盖处置实例文件：它由管理员按
    prompt 注入的路径写入、读取即清理，维持只探测不申领（抢先落占位会
    改变该文件的写入时序与生命周期，item d543e3aaf129 记载的取舍保持不变）。
    """
    runs_dir = runner.project_root / ".fenix" / "runs"
    return _claim_run_path(
        runner,
        f"admin-{spec}-{int(time.time())}",
        runs_dir,
        "{}.jsonl",
        probe=lambda candidate: admin_disposition_path(
            runner.project_root, candidate
        ).exists(),
        placeholder=None,
    )


def _release_admin_dispatch_claim(runner, spec, token) -> None:
    """按令牌匹配释放 admin 派发认领键（evo-admin-awaken-inflight-claim-guard 1.3）。

    惰导入接线（先例：runner.py:9526 惰导入 core.admin_monitor._error_
    fingerprint、本文件 pending 落库 :493 惰导入 AdminStore）：认领集合单源
    在 core.admin_monitor 模块级，admin_monitor → agent_runner 为既有依赖
    向，反向**模块级**导入成环，MUST 惰导入。释放失败（模块缺失/装配损坏/
    锁异常）按 no-op 降级不外冒——认领集合为进程内存态、泄漏面以进程生命
    周期为界（design 存活界），且本钩子位于终态 finally，次生异常 MUST NOT
    顶替 run 原始终态。
    """
    try:
        from core.admin_monitor import _admin_dispatch_release_claim
    except Exception:
        return
    try:
        released = _admin_dispatch_release_claim(spec, token)
        _log = getattr(runner, "logger", None)
        if released and _log is not None:
            _log.debug(
                "agent_runner",
                f"admin 派发认领已释放（evo-admin-awaken-inflight-claim-guard）"
                f"spec='{spec}'",
            )
    except Exception:
        pass  # 释放失败不吞不冒：不顶替终态，泄漏面以进程生命周期为界


def _label_signal_death(
    runner, spec_key: str, error: str, run_id: str, exit_code
) -> str:
    """run 失败的信号死法来源判定与标签回填（六条维护车道共用，item d9689e27932d）。

    闭集语义（与 _execute_agent_inner 同款）：daemon 关停（shutting_down /
    run_file 产物 interrupted）→ ``[shutdown-interrupted]`` 前缀；框架自身终止
    （supervision 超时/轮次上限强杀）由 _record_signal_kill_or_label 内部排除；
    其余 143/负信号 → ``[signal-kill: …]`` 标签 + spec 维度信号冷却计数。
    两个门面方法经 getattr 判空（车道单测打桩 runner 未必提供），归类属辅助
    留痕——方法内部次生异常 MUST NOT 顶替原始失败归因，静默保留 error 原文
    （两门面统一纳入同一 try/except 兑现，item a74a5cc31d2e）。
    标注协议演进只改本助手，车道间终态归因口径不漂移。

    车道覆盖面：administrator/arbiter/self-review/evolution 四条车道首批接入；
    code-review/code-fix 两车道后补接入（item 5e04c6ed0aeb，代码与 SPEC 中均
    无有意收窄记载，按遗漏处置）——spec 键分别取 "code-review"/
    "code-review-fix"，与各自 _run_agent spec_name 同名空间。
    """
    run_file = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    _interrupted = getattr(runner, "_run_was_interrupted", None)
    _label = getattr(runner, "_record_signal_kill_or_label", None)
    # 两个门面方法统一纳入同一 try/except（item a74a5cc31d2e）：此前仅
    # _record_signal_kill_or_label 有防护，_interrupted(run_file) 裸调会让
    # 替身/第三方 runner 的实现抛次生异常顶替原始失败归因穿透
    # _lane_run_failure_epilogue 收尾段——docstring 自述不变量对两者一致成立。
    try:
        if getattr(runner, "shutting_down", False) or (
                callable(_interrupted) and _interrupted(run_file)):
            return f"[shutdown-interrupted] {error}"
        if callable(_label):
            return _label(spec_key, error, exit_code)
    except Exception:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.debug(
                "agent_runner",
                f"信号死法归类门面方法次生异常，保留原 error 不顶替归因"
                f"（item a74a5cc31d2e）spec='{spec_key}'",
            )
    return error


def _lane_run_failure_epilogue(
    runner, run_id: str, spec_key: str, exc: Exception, error: str,
    provider_name,
    warn_component: str | None = None,
    warn_prefix: str | None = None,
    warn_extra: dict | None = None,
) -> tuple:
    """维护车道 _run_agent 失败 except 收尾四段式样板单源（item 46483f496847）。

    六条维护车道（administrator/arbiter/self-review/evolution/code-review/
    code-fix）的失败 except 块此前各自逐字复制同一段「provider_name 回填 +
    usage_info={} 零值条目 + 信号死法标签 + WARNING 留痕」样板，归因口径演进
    须逐处同步（WARNING 组件名漂移先后经 item f6467cc88393、68479d13c92b 两
    处单独修复，正是漏改一处即车道间分裂的实证）。本助手与
    _run_lane_agent_with_failover 同一收敛路线（同因先例：_apply_provider_env
    去重 item 8303928771e4），承接与车道无关的机械四段：

    - provider 回填：链耗尽/非切换失败异常携带最后尝试候选（runner 候选环
      additive 挂载）——失败终态归因 provider 维度取最后尝试候选而非链首
      （R5；链首直连失败时挂载值与链首一致，行为不变）。
    - 信号死法闭集标签：统一经 _label_signal_death（item d9689e27932d，闭集
      语义与 getattr 防御口径单源见其 docstring）。
    - usage 置空：失败路径无 usage 可归账 → 空 dict 字面量（item
      643baad3dab7）——_token_usage_fields 对空 dict 的产出（input/output 0、
      cost_usd None）与 _extract_usage_info(None) 的归账形态逐字段相同；不走
      该 facade/静态方法——打桩 runner（车道单测）未必提供，裸调会在 except
      内抛 AttributeError 顶替原始失败归因穿透。
    - WARNING 留痕：logger 判空（item b1d40b9afa56——except 中 logger 缺失/
      为 None 会抛 AttributeError 把真正失败归因整体吞掉），消息形如
      ``"{warn_prefix} run {run_id} failed: {error}"``（error 为标签回填后
      文本），context 恒携 run_id，warn_extra 并入车道差异字段（admin/arbiter
      的 failure_evidence）。code-review/code-fix 的失败留痕走各自收尾
      metrics/重派意图通道、except 内不落 WARNING——不传 warn_component 即
      跳过该段，保持既有行为。

    Returns:
        ``(error, provider_name, usage_info)`` 三元——error 为信号死法标签
        回填后的文本；usage_info 恒为空 dict（成功路径不经过本助手）。
    """
    provider_name = getattr(exc, "provider_name", None) or provider_name
    error = _label_signal_death(
        runner, spec_key, error, run_id, getattr(exc, "exit_code", None))
    usage_info: dict = {}
    if warn_component is not None:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            context = {"run_id": run_id, "error": error}
            if warn_extra:
                context.update(warn_extra)
            # 日志调用纳入 try（code-review item c4a674fe8dd4）：打桩或第三方
            # runner 的 logger 签名不匹配/内部抛错时，异常不得从 except 收尾段
            # 穿透顶替原始失败归因——与 _log_review_warning 及本文件其它留痕
            # 点「日志失败不影响收尾」防御口径对齐。
            try:
                _log.warning(
                    warn_component,
                    f"{warn_prefix} run {run_id} failed: {error}",
                    context,
                )
            except Exception:  # noqa: BLE001 — 日志失败不影响收尾
                pass
    return error, provider_name, usage_info


def run_administrator(runner, admin_signal: dict) -> AdminDisposition:
    """唤起 Administrator Agent 处置困境信号（administrator-agent spec）。

    evo-admin-awaken-inflight-claim-guard 1.3：自动唤起通道在 admin_monitor
    提交点登记的属主令牌随 signal（派发上下文）携带进本函数，任何终态
    （成功/失败/异常三路统一，本 finally 包裹全部实现体）按令牌匹配释放
    认领键——「在飞标记」已前移到提交点认领，排队中的 run 对后续同 spec
    唤起可见，worker 终止即回收。人工通道（invoke_manual）与同步回退的
    run 未登记认领、signal 无令牌，释放零动作；令牌不匹配（他属认领）按键
    释放为 no-op，MUST NOT 误删（design 属主令牌强制约定）。取令牌用 pop：
    剥离派发上下文携带的内部键，不透传进提示词 detail。
    """
    _claim_token = admin_signal.pop("_admin_claim_token", None)
    try:
        return _run_administrator_impl(runner, admin_signal)
    finally:
        if _claim_token:
            _release_admin_dispatch_claim(
                runner, admin_signal.get("spec"), _claim_token
            )


def _run_administrator_impl(runner, admin_signal: dict) -> AdminDisposition:
    """run_administrator 实现体（认领释放门内层，签名与行为不变）。

    与 implementer/verifier 不同：Administrator 是运维角色，直接在 main 树
    （project_root）操作框架，不创建 worktree（design D4）。产物写入
    .fenix/runs/admin-<spec>-<ts>.jsonl；处置结果从管理员按 prompt 写入的
    实例文件 .fenix/admin_disposition-<run_id>.json 读取，由 daemon 落盘到
    admin_alerts.json。

    fix-admin-run-blocks-mainloop D3：处置状态文件按 run 实例分离——并行
    多实例（worker 池）各自 clear/write/read 自己的文件，互不覆盖。

    Args:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1）。
        admin_signal: admin_monitor 检测到的困境信号 dict
            （signal_type/spec/severity/description/evidence/recommended_action）。
    """
    spec = admin_signal.get("spec") or "global"
    # ── spec 名路径分量校验（code-review item 29985b608a34，对齐 run_impl_ocr
    # 8eb9572741c4 / serving 2c579adb670f 同款守卫，判定单点复用
    # _spec_name_path_error，先例 run_impl_ocr 的惰性导入形态）── spec 直接内插
    # run_id（admin-<spec>-<epoch>）并拼进 runs/<run_id>.jsonl 事件流与
    # .fenix/admin_disposition-<run_id>.json 实例文件（该路径还经 prompt 交
    # 管理员写入、框架读回），含路径分隔符或 ``..`` 分量的名字会把申领占位/
    # 处置文件与事件流引到 .fenix 之外。上游 add_spec 无字符集约束且存在
    # spec/changes 目录名等旁路，故在任何路径拼点/申领之前按分量拒绝：
    # 不派生 run_id、不落占位、不唤起 run，按既有降级语义折算失败信封返回
    # （success=False + result="failed"，与下方产物硬门 fail-closed 折算
    # 同口径，run_id 留空由调用方既有缺省分支兜底）。
    # code-review item 57466f94f597：入口惰性 import 纳入 try 保护——对齐
    # run_arbiter 2631620c91b8 / run_impl_ocr 5c991d3db365 同款守卫先例，
    # verification.serving 模块缺失/装配成环时 ImportError 不再穿透
    # run_administrator（调用方 admin_monitor 拿到 AdminDisposition 失败信封
    # 而非裸异常）；此刻尚未申领 run_id，提前返回无占位残留。
    try:
        from core.pm_engine.verification.serving import _spec_name_path_error
    except Exception as e:
        error = (
            "admin 车道入口模块 import 失败（verification.serving）: "
            f"{type(e).__name__}: {e}"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "agent_runner", f"admin 车道入口 import 失败，折算失败信封返回: {error}"
            )
        return AdminDisposition(
            run_id="",
            spec=spec,
            success=False,
            problem=admin_signal.get("description", ""),
            result="failed",
            recommended_action=admin_signal.get("recommended_action") or "",
            error=error,
        )

    unsafe = _spec_name_path_error(spec)
    if unsafe:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning("agent_runner", f"admin 车道拒绝非法 spec 名: {unsafe}")
        return AdminDisposition(
            run_id="",
            spec=spec,
            success=False,
            problem=admin_signal.get("description", ""),
            result="failed",
            recommended_action=admin_signal.get("recommended_action") or "",
            error=unsafe,
        )
    run_id = _unique_admin_run_id(runner, spec)
    # 申领占位收尾清理（对齐 run_code_review/run_regression/run_code_fix 三车道
    # item e6a103d93b91 确立的 finally 形态）：_unique_admin_run_id 以
    # O_CREAT|O_EXCL 先落 runs/<run_id>.jsonl 空占位，本 run 真正进入执行链
    # （_run_agent）前的任何早退/异常路径（_build_prompt 失败、模型链 provider
    # 配置缺键 KeyError 等原不在任何 try 保护内）都必须清掉空占位后再上抛，
    # 否则零事件 run 永久残留 .fenix/runs/。组装完成置位后 finally 不再触碰
    # （占位自 _run_agent 起即为本 run 的合法事件流载体）；missing_ok 容忍
    # 本就未落盘的失败路径（runs 目录建不出时 _unique_admin_run_id 退回探测
    # 语义、未落占位）。
    claim_placeholder = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    _claim_settled = False
    try:
        # 实例路径注入提示词（prompt_builder 把写入指令指向该文件）
        disp_path = admin_disposition_path(runner.project_root, run_id)
        prompt_detail = dict(admin_signal)
        prompt_detail["disposition_path"] = str(disp_path)
        prompt = runner._build_prompt(spec, "administrator", detail=prompt_detail)

        # improve-config-ui-tabs：Administrator 运行时解析链（design D4）
        #   1. agents.models.administrator assignment → 用分配 model 并注入 provider env
        #   2. 无 assignment → 沿用旧逻辑 _get_admin_model()（admin.agent_model → 默认网关）
        # add-maintenance-lane-provider-failover 3.1：模型路由 + env + marker +
        # 单次 _run_agent 段收敛进 _run_lane_agent_with_failover 薄封装——链非空
        # 时经 runner 候选环逐候选执行（切换类失败自动换下一候选，429 命中
        # 300s 限流冷却），链空回退 _get_admin_model 单发（与现状一致）；
        # provider_name/model_override 预置 None，实际值由封装返回值回填
        # （终态指标 provider 维度取最终候选，R5）。
        provider_name = None
        model_override = None

        # fix-admin-self-heal：唤起前先落 pending disposition，保证即使 admin 被
        # kill（如 daemon 重启/崩溃）也有记录可回溯；monitor 会检测无最终结果的
        # pending 并升级人工，避免「admin 死了但没有任何告警」。
        try:
            from core.admin_store import AdminStore, DISPOSITION

            AdminStore(runner.project_root, getattr(runner, "logger", None)).append(
                {
                    "kind": DISPOSITION,
                    "status": "pending",
                    "signal_type": admin_signal.get("signal_type"),
                    "spec": spec,
                    "admin_run_id": run_id,
                    "description": (
                        f"Administrator 处置中（run {run_id}），尚未完成；"
                        f"若长时间无最终结果，AdminMonitor 会自动升级人工"
                    ),
                    "result": "pending",
                    "recommended_action": admin_signal.get("recommended_action"),
                }
            )
        except Exception as e:
            # fix-admin-self-heal 守卫降级不可静默：若 AdminStore import/append
            # 持续失败（权限/schema/磁盘），pending 记录从不写入但 run 照常——
            # 整个 self-heal 告警路径静默失效（被 kill 的 admin 不留任何可升级
            # 的痕迹）。至少 WARNING 留痕（code-review item 8353a3138b0f）；
            # logger 判空与本文件其它调用点统一走 getattr。
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "agent_runner",
                    f"Administrator pending disposition write failed (run {run_id}): "
                    f"{type(e).__name__}: {e}",
                    {"run_id": run_id, "spec": spec, "error": str(e)},
                )

        runner._clear_admin_disposition(disp_path)
        failure_evidence: dict = {}
        # 收尾富指标取数基线（对齐 run_evolution 等三车道）：_started 量测派发→
        # 返回窗口；turns/usage_info 预置 0/空——_run_agent 抛出路径不产生
        # turns（evo-add-run-metrics-lane-baseline 1.3 同款先例）；usage 由弃置
        # 改捕获（原 _usage），供指标行成本维度取数。
        _started = time.monotonic()
        turns = 0
        usage_info: dict = {}
        # evo-add-api-stall-disposition-closeout 1.1：_run_agent 抛出路径无
        # stall stats，按零样本语义预置 None（与同段 turns=0/usage_info={}
        # 预置同款，防 except 收尾路径 NameError）。
        _stall_latency = None
        _claim_settled = True
    finally:
        if not _claim_settled:
            try:
                claim_placeholder.unlink(missing_ok=True)
            except OSError:
                pass  # 清理失败不吞组装期原始异常（对齐 run_code_review 降级语义）

    try:
        # 模型路由 + 候选环单源入口（add-maintenance-lane-provider-failover 3.1）：
        # 返回 5 元组（宽度契约由 tests/test_run_agent_call_site_arity.py 钉死，
        # 此调用点曾两度漏改解包宽度）+ 实际 provider/model 两项回填终态归因。
        output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
            runner,
            run_id=run_id,
            roles=["administrator"],
            prompt=prompt,
            cwd=runner.project_root,
            fallback_model=runner._get_admin_model(),
            spec_name=spec,
            agent_type="administrator",
            max_turns=clamp_turn_cap(runner._get_config("agents.max_turns", 300)),
        )
        success = True
        error = ""
    except Exception as e:
        output = ""
        success = False
        error = str(e)
        # orphaned-state-probe-calibration 1.5：失败证据四件套（原始 stderr
        # 摘录 / 退出码 / provider·model / 带时间戳事件时间线）——只进独立
        # 证据字段（AdminDisposition.failure_evidence 与 logger context），
        # 不回填 error 归因文本（error-attribution-denoise D5 语义不变）。
        failure_evidence = _admin_failure_evidence(runner, run_id, e)
        # 失败收尾四段式样板（provider 回填/信号死法标签/usage 置空/WARNING
        # 留痕）收编进共用助手 _lane_run_failure_epilogue（item 46483f496847；
        # 信号死法判定 evo-sigterm-source-tracking-cooldown 收窄单源
        # _label_signal_death，item d9689e27932d）；spec 键用本车道 spec 变量
        # （admin 处置 run 路由覆盖，不再无限瞬态重试）。WARNING 保留
        # fix-admin-disposition-empty-shell 口径：携带 run_id 与异常文本，
        # 保证 `grep "Administrator run"` 可一次检索全部失败。
        error, provider_name, usage_info = _lane_run_failure_epilogue(
            runner, run_id, spec, e, error, provider_name,
            warn_component="agent_runner",
            warn_prefix="Administrator",
            warn_extra={"failure_evidence": failure_evidence},
        )
    finally:
        # dsh 会话归档投递（add-dsh-session-title-archive 3.3 挂接补全 /
        # fix-dsh-tidy-maintenance-lanes）：admin 直调车道不经 _execute_agent
        # 终态外口，此前漏挂——本车道 dsh 会话终态后永漏归档、堆积 web
        # 未分组（2026-11-09 实证 admin ×4）。对齐 dispute-judge/spec-review
        # 直调 finally 先例：成功/异常终态全覆盖；登记无键时内部静默零
        # 动作，异常内部 fail-open 不外冒。getattr 判空（本文件 logger 判空
        # 同款先例）：测试替身 runner 无此方法时静默跳过，生产 facade 恒有。
        _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
        if _tidy is not None:
            _tidy(run_id)

    disp = runner._read_admin_disposition(disp_path)
    # ── 产物硬门（对齐 code-review/code-fix 车道的 fail-closed 先例：
    # _check_repo_code_review_artifact / _check_code_fix_artifact）──────────
    # _run_agent 正常退出（success=True）但管理员从未按 prompt 写入处置文件
    # （文件缺失/不可解析 → _read_admin_disposition 返回空 dict）时，下方
    # result 兜底会把空跑折算成 "resolved"——消费侧 admin_monitor 对非 pending
    # 且非 escalate 的 result 直接 mark_signal_handled，resolved 还会触发自动
    # 复位，困境信号被零动作误闭环。按 fail-closed 折算为失败，错误信息点名
    # 「admin 未写处置文件」。
    if success and not disp:
        success = False
        error = (
            f"admin 未写处置文件: run 正常退出但 {disp_path.name} 缺失或不可解析，"
            "Administrator 零产物，判失败（fail-closed）"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Administrator run {run_id} 产物硬门拦截: {error}",
                {"run_id": run_id, "spec": spec},
            )
    # code-review item 4da16a7b2928：残缺产物同门——文件可解析但缺 result 字段
    # （如只写 summary/actions_taken）时，下方 result 兜底同样会把残缺产物折算
    # 成 "resolved"，与上一道门要消灭的「空跑被零动作误闭环」同方向。合法取值
    # 以消费侧实际认可为准，不发明词表：agents/administrator.md 指令枚举
    # resolved | partially-resolved | escalated，admin_monitor 终态消费另认
    # failed（处置未成功的保守保留值）；pending 是框架唤起前自身的占位值、
    # interrupted 是 monitor 孤儿接管自写值，均非管理员终态取值。一并按
    # fail-closed 折算为失败（escalate 位不受影响，升级通道照常）。
    # code-review item 2c3f123935fe：比对前按 run_arbiter 同款口径归一
    # （str(...).strip().lower()）——管理员（LLM）误写 "Resolved" 或带尾随
    # 空格/大小写漂移的合法处置不再被误折算失败（方向本就 fail-closed，误拦
    # 只会多一轮误告警与重派浪费）；词表收敛 ADMIN_DISPOSITION_RESULTS 常量
    # 单源，消除与 arbiter 车道 outcome 硬门的同族口径漂移。
    if success and str(disp.get("result") or "").strip().lower() not in (
        ADMIN_DISPOSITION_RESULTS
    ):
        _raw_result = disp.get("result")
        success = False
        # code-review item 14ce3542d2b9：硬门折算必须同时落到 result 通道——
        # 仅折算 success 位时，下方返回值 result=disp.get("result") or ...
        # 会把非空非法值（如管理员误写 "done"/"resolve"）原样透传。消费侧
        # admin_monitor 已按同 item 给终态回写门补上 success 前置条件
        # （success=False 不再 mark_signal_handled），此处折算 result 通道
        # 属双保险：兼容替身/旧消费方，以及 latest_resolved_disposition 等
        # 只看 result 的查询路径。此处置合法保留值 "failed" 折算返回值，
        # 原始非法值保留在下方 error 文案中取证。
        disp["result"] = "failed"
        error = (
            f"admin 处置记录 result 非法: {disp_path.name} 可解析但 result "
            "缺失或不在合法枚举（resolved/partially-resolved/escalated/failed，"
            f"实际值 {_raw_result!r}），残缺产物判失败（fail-closed）"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Administrator run {run_id} 产物硬门拦截: {error}",
                {"run_id": run_id, "spec": spec},
            )
    # fix-admin-choice-payload-and-scenario-pairing 3.1：缺载荷 fail-closed
    # 第三道门——处置 choice_id 指向注册表 requires_payload 选项而处置记录
    # 缺 choice_payload 时，下方 result 兜底会把该处置折算成 "resolved"，
    # 而 _apply_choice_execution 空打执行器必失败（载荷型选项执行器契约强制
    # JSON 载荷）——「resolved 但执行必败」的假收口在落 final 前拦下，按既有
    # 两道门同型折算失败；关联升级信号按既有失败语义保持未处理（可重试裁决）。
    # 载荷要求收敛注册表单源（choice_requires_payload），消费侧不硬编码选项
    # 名单。choice_payload 存在时不做内容校验——非法载荷由执行器既有解析失败
    # 路径拒绝，不设第二道内容门（design Non-Goals）。
    if success and str(disp.get("choice_id") or "").strip():
        # code-review item 0c17103bd9cb：注册表 import 纳入 try 保护——本处位于
        # 收尾段（处置文件清理/车道指标收尾/信封返回之前）且原不在任何 try 内，
        # dashboard 数据层 import 失败（装配损坏/成环）会直接穿透
        # run_administrator：_delete_admin_disposition 清理、_log_lane_run_metrics
        # 收尾与 AdminDisposition 信封返回全部被跳过（处置实例文件残留 .fenix、
        # _run_harness 登记随 daemon 无界增长、调用方拿到异常而非失败信封）。
        # 对齐同函数 AdminStore.append 的 try/except + WARNING 降级先例：
        # 注册表不可达时无法判别是否 requires_payload，按「宁锁勿白洗」折算
        # 失败（error 注明 payload 注册表不可达、跳过第三道门），收尾段照常执行。
        _gate_cid = str(disp.get("choice_id")).strip()
        try:
            from core.dashboard.data.adjudication_choices import (
                choice_requires_payload,
            )
        except Exception as e:
            success = False
            # 与既有两道门同款：折算同时落到 result 通道，防 resolved 经
            # 返回值透传消费侧（code-review item 14ce3542d2b9 双保险口径）
            disp["result"] = "failed"
            error = (
                "payload 注册表不可达，缺载荷第三道门跳过（fail-closed）: "
                f"{type(e).__name__}: {e}"
            )
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "agent_runner",
                    f"Administrator run {run_id} 产物硬门拦截: {error}",
                    {"run_id": run_id, "spec": spec},
                )
        else:
            if choice_requires_payload(
                _gate_cid, str(admin_signal.get("signal_type") or "")
            ) and not str(disp.get("choice_payload") or "").strip():
                success = False
                # 与上一道门同款：折算必须同时落到 result 通道，防 resolved
                # 经返回值透传消费侧（code-review item 14ce3542d2b9 双保险口径）
                disp["result"] = "failed"
                error = (
                    f"admin 处置记录缺 choice_payload 载荷: {disp_path.name} "
                    f"choice_id={_gate_cid!r} 为 requires_payload 选项，该选项"
                    "需要 choice_payload JSON 载荷"
                    '（{"scenarios": [...], "reason": "...", '
                    '"fixture_files": [...]}），缺载荷执行必失败，'
                    "判失败（fail-closed）"
                )
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "agent_runner",
                        f"Administrator run {run_id} 产物硬门拦截: {error}",
                        {"run_id": run_id, "spec": spec},
                    )
    # 读取即清理自身实例文件：内容已捕获进 AdminDisposition 返回给调用方落
    # final 记录，文件不再有读者；不清理会随并行实例累积成垃圾。
    # evo-add-run-terminal-artifact-salvage：判死终态且处置文件可解析非空时，
    # 先改名 <disp>.failed 留档再删原路径——评估结论是「admin 处置内容已由
    # 返回信封承载、删除不构成自省同型成品丢失」，故此处只做取证性原始文件
    # 留档：`.failed` 后缀不匹配 ADMIN_DISPOSITION_GLOB 拾取面（不会被
    # admin_monitor 当新处置拾取），salvage_path 随返回信封交展示面，不新增
    # admin 专用告警通道。
    salvage_path = ""
    if not success and disp:
        salvage_path = (
            _archive_failed_artifact(disp_path, getattr(runner, "logger", None))
            or ""
        )
    runner._delete_admin_disposition(disp_path)
    # 收尾富指标行（对齐三车道 _log_lane_run_metrics 收尾咽喉口径）：admin
    # 车道此前从不写带 agent_type/harness 的终态富指标行——run_metrics 索引
    # 里只有 projection/context 两条注记行，品牌投影读侧取不到 harness（admin
    # dsh run 在运维记录恒回退 Claude 品牌），且 _run_agent spawn 装配写入的
    # _run_harness 登记无收尾消费、随 daemon 无界增长（登记声明处「直调车道
    # 条目由 _log_lane_run_metrics 收尾消费后摘除」约定的收尾咽喉在本车道
    # 缺席）。本调用同时闭合两缺口；run_ok 取硬门折算后的最终判定，终态与
    # 判定一致；落盘失败由 _log_run_metrics 内部吞掉不阻断收尾。
    _log_lane_run_metrics(
        runner,
        run_id=run_id,
        spec_name=spec,
        agent_type="administrator",
        started_monotonic=_started,
        turns=turns,
        usage_info=usage_info,
        run_ok=success,
        provider_name=provider_name,
        latency=_stall_latency,
    )
    # code-review item e3a860c68d6a：escalate/family_waiver 布尔位走类型
    # 归一助手（与 result 硬门同思路）——LLM 误写成字符串 "false" 时
    # bool() 非空串恒 True，升级与豁免位语义反转。
    _log = getattr(runner, "logger", None)
    escalate = _coerce_admin_disposition_bool(
        disp.get("escalate", False), "escalate", _log,
        f"Administrator run {run_id} 处置记录 {disp_path.name}",
    )
    family_waiver = _coerce_admin_disposition_bool(
        disp.get("family_waiver", False), "family_waiver", _log,
        f"Administrator run {run_id} 处置记录 {disp_path.name}",
    )
    # code-review item fa18d46225ee：异常失败路径按 success 归一 result 通道
    # ——三道产物硬门的 result 双保险折算（item 14ce3542d2b9）只挂在
    # success=True 分支；_run_agent 抛出（如管理员按「处置记录先行」契约写
    # 完终稿后进程被监督击杀/非零退出）时 success=False，管理员已写的合法
    # 取值（如 "resolved"）经下方 or-兜底原样透传进 AdminDisposition。消费
    # 侧 append_admin_final 按 getattr(disp, "result", ...) 落 final 记录，
    # latest_resolved_disposition 只按 result∈{resolved, partially-resolved}
    # 过滤（记录本身无 success 字段），失败 run 被当「成功处置」、同信号
    # 静默窗被错误打开——正是上方 736-737 行注释自认要防的查询路径，硬门
    # 路径已防、异常路径漏防。此处补齐同一口径：失败一律折算 "failed"
    # （success=True 分支的 or-兜底取值不变）；硬门已折算的路径此处幂等
    # 重写、原始值已在其 error 文案中取证，不重复追加。管理员原始取值折进
    # error 尾注随 final 记录落盘供取证。
    _raw_disp_result = disp.get("result")
    if not success:
        disp["result"] = "failed"
        if _raw_disp_result and str(_raw_disp_result).strip().lower() != "failed":
            _note = (
                f"管理员已写处置 result={_raw_disp_result!r}，因 run 失败按 "
                "fail-closed 折算为 failed（防 latest_resolved_disposition "
                "静默窗被失败 run 击穿）"
            )
            error = f"{error}；{_note}" if error else _note
    return AdminDisposition(
        run_id=run_id,
        spec=disp.get("spec") or spec,
        success=success,
        problem=disp.get("problem") or admin_signal.get("description", ""),
        actions_taken=disp.get("actions_taken") or "",
        result=disp.get("result") or ("resolved" if success else "failed"),
        escalate=escalate,
        recommended_action=disp.get("recommended_action") or "",
        summary=disp.get("summary") or "",
        error=error,
        output=output,
        family_waiver=family_waiver,
        failure_evidence=failure_evidence,
        # add-human-adjudication-choices 4.2：处置记录结构化裁决字段透传
        # （缺省空串兼容无键的存量处置记录）
        choice_id=str(disp.get("choice_id") or ""),
        suggested_choice=str(disp.get("suggested_choice") or ""),
        # fix-admin-choice-payload-and-scenario-pairing 2.1：结构化动作载荷
        # 透传（缺键缺省空串，存量记录零迁移；随 AdminDisposition 进 final
        # 记录落盘，载荷型选项经 _apply_choice_execution 原文直传执行器）
        choice_payload=str(disp.get("choice_payload") or ""),
        # add-escalation-chain-admin-arbiter 2.2：链上处置结构化转单字段透传
        # （handoff/handoff_reason 独立于 result=escalate 通道；status_after
        # 显式解冻目标，链侧按 SpecStatus.ALL 校验）。缺键缺省空串，存量
        # 处置记录零迁移。
        handoff=str(disp.get("handoff") or ""),
        handoff_reason=str(disp.get("handoff_reason") or ""),
        status_after=str(disp.get("status_after") or ""),
        # evo-add-run-terminal-artifact-salvage：判死终态原始处置文件的
        # `.failed` 留档副本路径（未触发/改名失败为空串）。经 to_dict 进
        # final 记录，交 admin_monitor 展示面呈现；不自动采纳。
        salvage_path=salvage_path,
    )


def _clear_admin_disposition(disp_path: Path):
    """清空本次 run 的处置状态文件（若残留），避免读到陈旧数据。

    fix-admin-run-blocks-mainloop D3：路径按 run 实例传入，不再使用全局
    固定文件名——并行实例只清理自己的文件。

    code-review item 3137aba97214：与 _delete_admin_disposition 语义等价
    （原 exists()+unlink 形态还多一次 TOCTOU 窗口），收敛为单实现
    unlink(missing_ok=True)，本名保留为语义别名供组装前清理点引用
    （runner.py 门面 re-export 同名方法，改签名即破坏文件外引用）。
    """
    _delete_admin_disposition(disp_path)


def _delete_admin_disposition(disp_path: Path):
    """run 结束后删除自己的处置状态实例文件（内容已在内存中/已落 final）。"""
    try:
        disp_path.unlink(missing_ok=True)
    except OSError:
        pass


# 退避候选数上限（code-review item 098e6d9815d7，对齐 _CLAIM_RUN_PATH_MAX_
# ATTEMPTS 先例取 1000 保守值）：候选名与同目录 ``.failed*`` 历史残留量线性
# 相关，上限仅为防御性护栏而非可达路径的容量规划（残留=失败 run 数，极低频）。
_ARCHIVE_FAILED_ARTIFACT_MAX_ATTEMPTS = 1000


def _archive_failed_artifact(out_path: Path, logger=None) -> str | None:
    """判死 run 的成品保全：原路径改名为 ``<out>.failed`` 同目录留档。

    evo-add-run-terminal-artifact-salvage：maintenance 直调车道（self-review /
    admin）以 error 终态收场时，产物已写盘且含有效内容就不得随终态清理一并
    销毁——改名留档供人工/处置通道捞回（框架不自动采纳）。留档形态复用
    evolution 车道 ``_archive_failed_evolution_out`` 先例（同目录、run 实例名
    命名）；区别在于副本已存在时本助手追加 ``-<n>`` 计数，防同日重跑覆盖
    既有留档（``_unique_*_run_id`` 只探测原 out 与 runs jsonl，管不到
    ``.failed`` 副本）。留档策略同 evolution 先例：框架无自动清理与保留期，
    由外部运维按需清理；量级=失败 run 数，极低频。

    Returns:
        留档后的路径字符串；源文件缺失、改名失败（OSError）或副本命名退避
        触顶放弃留档时返回 None——留档尽力而为非正确性依赖，不阻塞终态清理。
    """
    try:
        if not out_path.exists():
            return None
        failed_path = Path(f"{out_path}.failed")
        counter = 1
        while failed_path.exists():
            # 退避护栏（code-review item 098e6d9815d7，对齐 _claim_run_path
            # 既有先例）：循环次数与同目录 ``.failed*`` 残留量线性相关且此前
            # 无界无留痕。触顶记 WARNING 后返回 None 放弃留档——留档本就是
            # 尽力而为语义（与 OSError 降级口径一致），终态清理照常执行。
            if counter >= _ARCHIVE_FAILED_ARTIFACT_MAX_ATTEMPTS:
                if logger is not None:
                    logger.warning(
                        "agent_runner",
                        f"失败产物留档退避触顶（out={out_path}，counter={counter}"
                        f" 仍冲突），放弃留档——终态清理照常执行",
                    )
                return None
            failed_path = Path(f"{out_path}.failed-{counter}")
            counter += 1
        out_path.rename(failed_path)
        return str(failed_path)
    except OSError:
        return None


def _self_review_has_content(data: dict, resolved: list) -> bool:
    """自省回顾产物是否含有效内容（零产物硬门与判死留档共用单源谓词）。

    与 run_self_review 既有零产物硬门同一判据：summary 去空白非空，或
    waste/mistakes/improvements/resolved 至少一项非空。「JSON 可解析」不足
    以判为成品——空壳 JSON 既不该被 success 采纳，也不该被保全成「已产出
    未采纳」；两处共用本谓词，杜绝留档侧自造弱于硬门的第二套口径。
    """
    return bool(
        (data.get("summary") or "").strip()
        or data.get("waste")
        or data.get("mistakes")
        or data.get("improvements")
        or resolved
    )


# ── Arbiter 调查车道（add-arbiter-lane 2.1/4.1）─────────────────────────

# 调查报告 outcome 合法枚举（硬门第二道门的取值口径；agents/arbiter.md
# 报告契约段同词表）：resolved=处置成功（框架侧解冻/清计数收尾）；escalate=
# 产裁决包升级人工。缺省/非法值一律 fail-closed 折算失败（死人开关计数）。
ARBITER_REPORT_OUTCOMES = ("resolved", "escalate")


def run_arbiter(runner, trigger: dict) -> dict:
    """全局决策者（Arbiter）调查 run（add-arbiter-lane 4.1 主流程的 run 段）。

    触发消费 → 调查 run 启动（dsh 车道， ArbiterLane 单飞队列串行调用本函数）
    → 报告读回 + 双道产物硬门 → 车道终态指标行。返回信封 dict（非
    AdminDisposition——消费方是 ArbiterLane 结果分类，不是 admin 终态回写）：
    ``{"ok", "run_id", "report", "error", "usage_info", "elapsed_s",
    "rounds"}``。``rounds``（harden-arbiter-lane-resilience 2.1）：内部
    turns 计数透传（``_run_agent`` 5 元组第 2 位）——失败分级按
    ``rounds <= 0`` 判「无 API 往返样本」（0 rounds 秒挂→infra 通道），
    信封携带真值，MUST NOT 从 error 文案反解；早退路径（import 失败/
    spec 名不安全/申领失败）零派发 rounds=0。

    与 run_administrator 同款骨架（claim→组装→_run_agent→硬门→指标收尾），
    差异点：
    - run 命名 ``arbiter-<spec>-<ts>``（O_EXCL 申领同 _unique_admin_run_id）；
    - model 链：``agents.models.arbiter`` assignment → 钉死 glm-5.3-flash
      （不回落 DEFAULT_GATEWAY_MODEL——10-09 narrative 车道 [1M] 别名前科）；
    - 墙钟预算在 ``_effective_run_timeout`` 对 arbiter 取 min 封顶（2.1）；
    - 不落 admin DISPOSITION pending 记录（处置台账独立 arbiter_ledger.jsonl，
      在飞状态由 ArbiterLane._active 集合自治——互斥守卫核查点①~③口径）；
    - 硬门双道：报告文件缺失/不可解析、outcome 非法，均折算失败（fail-closed，
      死人开关计数口径），MUST NOT 把空跑折算成处置成功。
    """
    spec = str((trigger or {}).get("spec") or "global")
    empty = {"ok": False, "run_id": "", "report": {}, "error": "", "usage_info": {}, "elapsed_s": 0.0, "rounds": 0}
    _log = getattr(runner, "logger", None)
    # code-review item 2631620c91b8：入口两处惰性 import 纳入 try 保护——原
    # 位于任何 try 之外，模块损坏/装配成环时 ImportError 直接穿透 run_arbiter，
    # 调用方 ArbiterLane 拿到异常而非 docstring 承诺的失败信封。对齐同文件
    # admin 收尾段先例（run_administrator 产物硬门注册表 import 的
    # try/except + WARNING 降级）：import 失败折算 empty 信封返回（error 注明
    # import 失败），此刻尚未申领 run 路径，提前返回无占位残留。
    try:
        # spec 名路径校验（同 run_administrator 先例：spec 直接内插 run_id/路径）
        from core.pm_engine.verification.serving import _spec_name_path_error
    except Exception as e:
        error = (
            "arbiter 入口模块 import 失败（verification.serving）: "
            f"{type(e).__name__}: {e}"
        )
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Arbiter run 入口 import 失败，折算失败信封返回: {error}",
                {"run_id": "", "spec": spec},
            )
        return {**empty, "error": error}

    unsafe = _spec_name_path_error(spec)
    if unsafe:
        return {**empty, "error": unsafe}

    try:
        from core.pm_engine.arbiter import ARBITER_PINNED_MODEL, arbiter_report_path
    except Exception as e:
        error = (
            "arbiter 入口模块 import 失败（pm_engine.arbiter）: "
            f"{type(e).__name__}: {e}"
        )
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Arbiter run 入口 import 失败，折算失败信封返回: {error}",
                {"run_id": "", "spec": spec},
            )
        return {**empty, "error": error}

    runs_dir = runner.project_root / ".fenix" / "runs"
    run_id_base = f"arbiter-{spec}-{int(time.time())}"
    run_id = _claim_run_path(
        runner, run_id_base, runs_dir, "{}.jsonl", probe=None, placeholder=None
    )
    claim_placeholder = runs_dir / f"{run_id}.jsonl"
    _claim_settled = False
    try:
        report_path = arbiter_report_path(runner.project_root, run_id)
        prompt_detail = dict(trigger or {})
        prompt_detail["run_id"] = run_id
        prompt_detail["report_path"] = str(report_path)
        # add-arbiter-blacklist-disposition 4.2：处置哲学模式段（黑名单禁项/
        # 救回工具箱，回滚态为合入前升级偏向文案）与红线 2 可写面注记注入
        # ——文案与谓词单源（arbiter_blacklist 渲染函数），注入失败由
        # prompt_builder 侧自渲染兜底（双通道同源）。
        try:
            from core.pm_engine.arbiter_blacklist import render_mode_sections

            _mode_sections = render_mode_sections(runner.project_root)
            prompt_detail["disposition_mode_section"] = _mode_sections.get(
                "mode_section", "")
            prompt_detail["writable_surface_note"] = _mode_sections.get(
                "writable_surface_note", "")
        except Exception:  # noqa: BLE001 — 注入失败走 builder 兜底
            pass
        prompt = runner._build_prompt(spec, "arbiter", detail=prompt_detail)
        # model 解析链（Administrator 同构）：assignment → 钉死模型
        # add-maintenance-lane-provider-failover 3.2：路由 + env + marker +
        # 单次 _run_agent 段收敛进候选环薄封装（链非空逐候选执行，切换类
        # 失败换下一候选；链空回退 ARBITER_PINNED_MODEL 单发）。
        provider_name = None
        model_override = None
        _started = time.monotonic()
        turns = 0
        usage_info: dict = {}
        _stall_latency = None
        _claim_settled = True
    finally:
        if not _claim_settled:
            try:
                claim_placeholder.unlink(missing_ok=True)
            except OSError:
                pass

    try:
        # 候选环单源入口（add-maintenance-lane-provider-failover 3.2）：返回
        # 5 元组 + 实际 provider/model 回填终态归因。
        output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
            runner,
            run_id=run_id,
            roles=["arbiter"],
            prompt=prompt,
            cwd=runner.project_root,
            fallback_model=ARBITER_PINNED_MODEL,
            spec_name=spec,
            agent_type="arbiter",
            max_turns=clamp_turn_cap(runner._get_config("agents.max_turns", 300)),
        )
        success = True
        error = ""
    except Exception as e:
        output = ""
        success = False
        error = str(e)
        failure_evidence = _admin_failure_evidence(runner, run_id, e)
        # 失败收尾四段式样板收编进共用助手 _lane_run_failure_epilogue
        # （item 46483f496847）；信号死法来源判定（闭集）与 run_administrator
        # 同款——单源 _label_signal_death（item d9689e27932d），spec 键用本
        # 车道 spec 变量。
        error, provider_name, usage_info = _lane_run_failure_epilogue(
            runner, run_id, spec, e, error, provider_name,
            warn_component="agent_runner",
            warn_prefix="Arbiter",
            warn_extra={"failure_evidence": failure_evidence},
        )
    finally:
        # dsh 会话归档投递（add-dsh-session-title-archive 3.3 挂接补全 /
        # fix-dsh-tidy-maintenance-lanes）：arbiter 直调车道不经 _execute_agent
        # 终态外口，此前漏挂——本车道 dsh 会话终态后永漏归档、堆积 web
        # 未分组（2026-11-09 实证 arbiter ×2）。对齐 dispute-judge/spec-review
        # 直调 finally 先例：成功/异常终态全覆盖；登记无键时内部静默零
        # 动作，异常内部 fail-open 不外冒。getattr 判空（本文件 logger 判空
        # 同款先例）：测试替身 runner 无此方法时静默跳过，生产 facade 恒有。
        _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
        if _tidy is not None:
            _tidy(run_id)

    # ── 产物硬门（fail-closed，同 admin 车道先例）────────────────────
    report = _read_arbiter_report(report_path)
    if success and not report:
        success = False
        error = (
            f"arbiter 未写调查报告: run 正常退出但 {report_path.name} 缺失或"
            "不可解析，零产物判失败（fail-closed，死人开关计数）"
        )
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Arbiter run {run_id} 产物硬门拦截: {error}",
                {"run_id": run_id, "spec": spec},
            )
    if success and str(report.get("outcome") or "").strip().lower() not in (
        ARBITER_REPORT_OUTCOMES
    ):
        _raw = report.get("outcome")
        success = False
        error = (
            f"arbiter 调查报告 outcome 非法: {report_path.name} 可解析但 outcome "
            f"缺失或不在合法枚举（resolved/escalate，实际值 {_raw!r}），"
            "残缺产物判失败（fail-closed）"
        )
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"Arbiter run {run_id} 产物硬门拦截: {error}",
                {"run_id": run_id, "spec": spec},
            )
    # 读取即清理自身实例文件（内容已捕获进返回信封；admin 车道同范式）
    _delete_admin_disposition(report_path)
    # 收尾富指标行（车道终态指标行验收口径：_log_lane_run_metrics 收尾咽喉）
    elapsed = time.monotonic() - _started
    _log_lane_run_metrics(
        runner,
        run_id=run_id,
        spec_name=spec,
        agent_type="arbiter",
        started_monotonic=_started,
        turns=turns,
        usage_info=usage_info,
        run_ok=success,
        provider_name=provider_name,
        latency=_stall_latency,
    )
    return {
        "ok": success,
        "run_id": run_id,
        "report": report,
        "error": error,
        "usage_info": usage_info or {},
        "elapsed_s": round(elapsed, 3),
        "rounds": turns,
    }


def _read_arbiter_report(report_path: Path) -> dict:
    """读取 Arbiter 按 prompt 写入的调查报告（实例文件，路径按 run 注入）。

    文件缺失/损坏/非 dict 返回空 dict（调用方硬门折算失败）。
    """
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # RecursionError（code-review item 0e512ab170c5）：超深嵌套产物会让
        # run_arbiter 收尾（任何 try 保护之外）整体穿透，跳过硬门折算——
        # 对齐 _read_terminal_message 既有口径，返回空 dict 走 fail-closed。
        return {}
    return data if isinstance(data, dict) else {}


def _read_admin_disposition(disp_path: Path) -> dict:
    """读取管理员按 prompt 写入的处置记录（实例文件，路径按 run 注入）。


    文件缺失/损坏返回空 dict（调用方用信号详情兜底）。
    """
    try:
        data = json.loads(disp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # RecursionError 口径（code-review item 0e512ab170c5）：超深嵌套产物
        # 对齐 _read_terminal_message 既有先例，防 run_administrator 收尾穿透。
        # ValueError 口径（code-review item b1501667b176）：UnicodeDecodeError
        # 属 ValueError 系——产物在多字节字符中间被截断时 read_text 直接抛出，
        # 本函数位于 run_administrator 收尾（任何 try 保护之外），不吞会让已
        # 完成的处置 run 在读取时崩溃、被消费侧折算成 dispatch-failure 升级。
        # 对齐 _salvage_evolution_out/_read_ocr_cursor 的既有防御口径。
        return {}
    if not isinstance(data, dict):
        return {}
    at = data.get("actions_taken")
    if isinstance(at, list):
        # 列表型动作以换行符连接，每条动作独立一行（design D5）
        data["actions_taken"] = "\n".join(str(x) for x in at if x)
    elif at is None:
        data["actions_taken"] = ""
    elif not isinstance(at, str):
        data["actions_taken"] = str(at)
    sm = data.get("summary")
    if isinstance(sm, list):
        # 列表型叙述以换行符连接，每段独立一行
        data["summary"] = "\n".join(str(x) for x in sm if x)
    elif sm is None:
        data["summary"] = ""
    elif not isinstance(sm, str):
        data["summary"] = str(sm)
    # problem/recommended_action 同口径归一（code-review item 581c13c9a8f2）：
    # 与 summary 同为 LLM 按提示词自由书写的叙述性 str 字段，误写成列表/对象
    # 时非 str 值直达 AdminDisposition（字段声明 str）随终态记录落
    # admin_alerts.json 进 dashboard 展示。口径与 summary 一致：list 逐元素
    # str 换行合并、None 归一空串（构造点 ``or`` 兜底语义不变）、其余非 str
    # 兜底 str()——全部 LLM 产出字段在读取层收敛为 str。
    pb = data.get("problem")
    if isinstance(pb, list):
        data["problem"] = "\n".join(str(x) for x in pb if x)
    elif pb is None:
        data["problem"] = ""
    elif not isinstance(pb, str):
        data["problem"] = str(pb)
    ra = data.get("recommended_action")
    if isinstance(ra, list):
        data["recommended_action"] = "\n".join(str(x) for x in ra if x)
    elif ra is None:
        data["recommended_action"] = ""
    elif not isinstance(ra, str):
        data["recommended_action"] = str(ra)
    # fix-admin-choice-payload-and-scenario-pairing 2.1：结构化载荷归一——
    # 契约为「内容是 JSON 的字符串」，LLM 误写成结构化对象/列表时序列化回
    # JSON 字符串（语义等价，执行器按 JSON 解析），不因载体形态差异折损
    # 载荷；缺键缺省空串，存量记录零迁移。
    cp = data.get("choice_payload")
    if isinstance(cp, (dict, list)):
        data["choice_payload"] = json.dumps(cp, ensure_ascii=False)
    elif cp is None:
        data["choice_payload"] = ""
    elif not isinstance(cp, str):
        data["choice_payload"] = str(cp)
    # handoff/handoff_reason/status_after/suggested_choice/choice_id 同族归一
    # （code-review item 77985587a794）：后续新增的 LLM 自由字段补齐
    # 581c13c9a8f2「全部 LLM 产出字段在读取层收敛为 str」契约——管理员误把
    # handoff 写成列表/对象时构造点 str(...) 曾产生 Python repr 形态（如
    # "['arbiter']"），result_gate 的 strip().lower() 精确比对落空、转单通道
    # 静默失效；status_after 同理在 escalation_chain 的 SpecStatus 精确匹配
    # 落空、解冻不执行。口径与 problem/recommended_action 一致：list 逐元素
    # str 换行合并、None 归一空串（构造点 ``or`` 兜底语义不变）、其余非 str
    # 兜底 str()。
    # spec 同清单补齐（code-review item 96cef5c33625）：消费点
    # ``disp.get("spec") or spec``（同 handoff 等字段、无 str() 包裹）——
    # 管理员误把 spec 写成列表/对象时非 str 值原样直达 AdminDisposition.spec
    # （声明 str|None）随 final 记录落盘，与同族字段已修缺陷同型。
    for _fld in (
        "spec", "handoff", "handoff_reason", "status_after",
        "suggested_choice", "choice_id",
    ):
        _v = data.get(_fld)
        if isinstance(_v, list):
            data[_fld] = "\n".join(str(x) for x in _v if x)
        elif _v is None:
            data[_fld] = ""
        elif not isinstance(_v, str):
            data[_fld] = str(_v)
    return data


def _coerce_admin_disposition_bool(value, field: str, log=None, ctx: str = "") -> bool:
    """admin 处置记录布尔字段类型归一（code-review item e3a860c68d6a）。

    处置文件由 LLM 按 prompt 写入，escalate/family_waiver 误写成字符串时
    ``bool("false")`` 非空串恒为 True，升级与豁免位语义反转（family_waiver
    消费侧据此给父 SPEC 开派生豁免口，方向 fail-open）。归一口径：仅接受
    Python 布尔；字符串去空白小写后为 "true"/"false" 时显式归一；其余非
    布尔值记 WARNING 按 False 处理（fail-closed）。两个布尔位共用本助手。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    if log is not None:
        log.warning(
            "agent_runner",
            f"{ctx} {field} 非布尔（{value!r}），按 False 处理",
            {"field": field, "raw_value": repr(value)},
        )
    return False


# ── 每日自省 run（add-daily-self-review spec，design D2） ──────────


def _unique_self_review_run_id(runner, date_str: str) -> str:
    """生成不冲突的 ``review-<date>`` run_id（code-review item 61ab4fea1b86）。

    固定 ``review-<date>`` 在同日重跑（手动补跑 + 周期触发）下撞名：新旧
    两轮共用 runs/review-<date>.jsonl 事件流与台账归属。候选的在飞 out 文
    件已存在，或 runs/<candidate>.jsonl 已被并发实例申领，即追加 ``-<n>``
    退避（n 从 1 起递增）。

    申领即创建（code-review item be4de163aa74，对齐 _unique_admin_run_id /
    item 6e65b3298af8 的现行 ``O_CREAT|O_EXCL`` 形态）：旧版「先探测后返回」
    与 admin 车道已修缺陷同型——同日重跑（手动补跑 + 周期触发）或同秒双
    触发的两个实例可同时通过探测、取得同一 run_id，runs 事件流互相追加、
    out 文件互相读取/删除。现仅对 runs/<candidate>.jsonl 原子申领、输者退
    避下一候选——该文件本就由 _run_agent 经 append_run_line 追加创建
    （O_APPEND 语义对空占位透明，空占位即申领凭据）；out 产物文件维持探测
    不申领：它由 agent 按 prompt 注入的路径写入且 run 结束即清理
    （_delete_self_review_out），抢先落占位会改变其生命周期。申领机制收敛
    于 _claim_run_path（item b15e0a4af66c，runs 事件流申领走空占位形态）。
    """
    runs_dir = runner.project_root / ".fenix" / "runs"
    return _claim_run_path(
        runner,
        f"review-{date_str}",
        runs_dir,
        "{}.jsonl",
        probe=lambda candidate: (
            runner.project_root / ".fenix" / f"{_SELF_REVIEW_OUT_PREFIX}{candidate}.json"
        ).exists(),
        placeholder=None,
    )


def run_self_review(
    runner,
    date_str: str,
    daily_summary: str,
    todo_md: str | None = None,
    todo_entries: str | None = None,
) -> SelfReviewResult:
    """唤起每日自省 run（Administrator 通道，design D2 复用语义）。

    与 implementer/verifier 不同：自省是运维角色，直接在 main 树
    （project_root）操作，不创建 worktree。特性：
    - run_id 前缀 ``review-<date>``（同日重跑追加 ``-<n>`` 退避防撞名，
      见 _unique_self_review_run_id）：独立前缀，不占 spec 维度预算、
      不计入每日 agent run 计数（不走 _execute_agent）；
    - token 归账到 cost-observability 独立类目
      （.fenix/cost/self_review_tokens.json，design D2 二选一），不写
      STATE（自省链路禁止注册 STATE 条目）；
    - 超时走 agents.run_timeout_seconds 全局默认（_run_agent 内生效，
      不设 override）。
    - 模型解析链：agents.models.self-review 分配优先；未配置回退
      agents.models.administrator（向后兼容，自省源自运维通道）；
      再回退 admin.agent_model → 默认网关。

    Agent 按 prompt 把回顾写入实例文件
    ``.fenix/self_review_out-<run_id>.json``（JSON：
    date/waste/mistakes/improvements/resolved/summary），run 结束读取
    并清理。失败（异常/超时/rc!=0，或产物硬门判定零产物——out 缺失/
    不可解析/summary 与四类清单全空，fail-closed）返回 success=False
    （调度器记告警、24h 内不重试）。

    Args:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1）。
        date_str: 自省归属执行日 YYYY-MM-DD（即 run_id 内嵌日期）。
        daily_summary: 框架聚合的近 24 小时数据摘要（五源），注入 prompt。
        todo_md: read_todo=true 时的既有 todo.md 全文；None 不注入。
        todo_entries: read_todo=true 时 ID 标注的近 3 日条目清单
            （闭环判定对象）；read_todo=false 时为显式未收集陈述；None
            （历史调用方）归一空串，落 prompt_builder 意外空值兜底。
    """
    # ── date_str 路径分量校验（code-review item 6c903363da20，对齐
    # run_administrator 29985b608a34 / run_arbiter 2631620c91b8 / run_impl_ocr
    # 8eb9572741c4 三车道入口同款守卫，判定单点复用 _spec_name_path_error）──
    # date_str 直接内插 run_id（review-<date>[-n]）并拼进 runs/<run_id>.jsonl
    # 事件流与 .fenix/self_review_out-<run_id>.json 产物文件（该路径还经
    # prompt 交 agent 写入、框架读回），含路径分隔符或 ``..`` 分量的名字会把
    # 申领占位/产物文件引到 .fenix 之外。当前上游 core/self_review.py 的
    # today 为框架内部生成的日期串、无用户输入旁路，本守卫属纵深防御一致性
    # 而非已知可利用面；在任何路径拼点/申领之前按分量拒绝：不派生 run_id、
    # 不落占位、不唤起 run，按既有降级语义折算失败信封返回（success=False，
    # run_id 留空由调度器既有缺省分支兜底）。入口惰性 import 纳入 try 保护
    # （对齐 57466f94f597 / 2631620c91b8 / 5c991d3db365 同款守卫先例：
    # verification.serving 模块损坏/装配成环时不穿透本车道）。
    try:
        from core.pm_engine.verification.serving import _spec_name_path_error
    except Exception as e:
        error = (
            "self-review 车道入口模块 import 失败（verification.serving）: "
            f"{type(e).__name__}: {e}"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "self-review",
                f"每日自省入口 import 失败，折算失败信封返回: {error}",
                {"run_id": "", "date": date_str},
            )
        return SelfReviewResult(run_id="", date=date_str, success=False, error=error)
    unsafe = _spec_name_path_error(date_str)
    if unsafe:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "self-review",
                f"每日自省拒绝非法 date_str: {unsafe}",
                {"run_id": "", "date": date_str},
            )
        return SelfReviewResult(run_id="", date=date_str, success=False, error=unsafe)
    run_id = _unique_self_review_run_id(runner, date_str)
    # 申领占位收尾清理（对齐 run_administrator item e6a103d93b91 确立的
    # _claim_settled finally 形态，code-review item 3f06f3fdec69）：
    # _unique_self_review_run_id 以 O_CREAT|O_EXCL 先落 runs/<run_id>.jsonl
    # 空占位，本 run 真正进入执行链（_run_agent）前的任何早退/异常路径
    # （_build_prompt 失败、模型链 provider 配置缺键 KeyError 等原不在任何
    # try 保护内）都必须清掉空占位后再上抛，否则零事件 run 永久残留
    # .fenix/runs/。组装完成置位后 finally 不再触碰（占位自 _run_agent 起
    # 即为本 run 的合法事件流载体）；missing_ok 容忍本就未落盘的失败路径
    # （runs 目录建不出时 _claim_run_path 退回探测语义、未落占位）。
    claim_placeholder = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    _claim_settled = False
    try:
        out_path = (
            runner.project_root / ".fenix" / f"{_SELF_REVIEW_OUT_PREFIX}{run_id}.json"
        )
        prompt = runner._build_prompt(
            date_str,
            "self-review",
            detail={
                "review_date": date_str,
                "daily_summary": daily_summary or "",
                "todo_md": todo_md or "",
                # 显式未收集陈述（read_todo=false，evo-add-self-review-todo-
                # fallback-honesty）为非空串，or-归一原样透传不吞；None 仍归一空串。
                "todo_entries": todo_entries or "",
                "out_path": str(out_path),
            },
        )

        # 模型解析链：agents.models.self-review > 回退 agents.models.administrator
        # （向后兼容：自省未单独配置时继承运维通道分配）> admin.agent_model → 默认网关
        # 同构车道评估（add-evolution-subagent-wait-ceiling 1.2，2026-10-05）：
        # 本车道**不注入** CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS。证据：模板
        # agents/self-review.md 全文无 Task 子代理派发（「亲自回顾聚合数据」单
        # 进程形态），不存在「派子代理-结束回合-后台被 600 秒上限击杀」暴露面。
        # 默认不改变未发生问题的车道行为（D2）。
        # add-maintenance-lane-provider-failover 3.3：路由 + env + marker +
        # 单次 _run_agent 段收敛进候选环薄封装（链非空逐候选执行；链空回退
        # _get_admin_model 单发）。_run_agent 的 agent_type 形参保持不传
        # （超时覆盖查询面维持现状），marker_agent_type 显式写车道名。
        provider_name = None
        model_override = None

        # 既有产物清理移入组装保护块、_claim_settled 置位之前（code-review
        # item 3b376b8ff5c5，对齐 run_administrator 的 _clear_admin_disposition
        # 置位前先例）：替身 runner 缺该方法抛 AttributeError 时 finally 仍会
        # 清掉 O_CREAT|O_EXCL 申领的空占位再上抛，不留零事件 run 残留。
        runner._clear_self_review_out(out_path)

        # 收尾富指标取数基线（对齐 run_administrator 361-368 同款先例）：
        # _started 量测派发→返回窗口；turns 预置 0——_run_agent 抛出路径不
        # 产生 turns（evo-add-run-metrics-lane-baseline 1.3 同款先例）。
        # _stall_latency 同款预置 None（closeout 1.1：抛出路径零样本语义）。
        _started = time.monotonic()
        turns = 0
        _stall_latency = None
        _claim_settled = True
    finally:
        if not _claim_settled:
            try:
                claim_placeholder.unlink(missing_ok=True)
            except OSError:
                pass  # 清理失败不吞组装期原始异常（对齐 run_code_review 降级语义）

    try:
        # 候选环单源入口（add-maintenance-lane-provider-failover 3.3）
        output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
            runner,
            run_id=run_id,
            roles=["self-review", "administrator"],
            prompt=prompt,
            cwd=runner.project_root,
            fallback_model=runner._get_admin_model(),
            spec_name="self-review",
            marker_spec_name="self-review",
            marker_agent_type="self-review",
            max_turns=clamp_turn_cap(runner._get_config("agents.max_turns", 300)),
        )
        success = True
        error = ""
    except Exception as e:
        output = ""
        success = False
        error = str(e)
        # 失败收尾四段式样板（provider 回填/信号死法标签/usage 置空/WARNING
        # 留痕）收编进共用助手 _lane_run_failure_epilogue（item 46483f496847；
        # 信号死法判定 item 1275aa3ebcde 收窄单源 _label_signal_death，item
        # d9689e27932d）。spec 键用本车道保留名 "self-review"，与 _run_agent
        # spec_name 同名空间。WARNING 组件名与同函数其余留痕点对齐（item
        # f6467cc88393：入口 import 失败、非法 date_str 拒绝、产物硬门拦截
        # 三处均以 "self-review" 落日志），携 run_id 保证车道层失败可一次
        # 检索、跨车道终态归因口径不漂移。
        error, provider_name, usage_info = _lane_run_failure_epilogue(
            runner, run_id, "self-review", e, error, provider_name,
            warn_component="self-review", warn_prefix="Self-review")
    finally:
        # dsh 会话归档投递（fix-dsh-tidy-maintenance-lane-hooks 知识结论：
        # 终态投递类挂接必须枚举全部执行面——本直调车道不经 _execute_agent
        # 终态外口，此前漏挂，dsh harness 下 run 终态后登记永不消费、会话
        # 永漏归档。对齐 run_administrator/run_arbiter 主 run try finally
        # 先例：getattr 判空防测试替身缺方法；登记无键时内部静默零动作，
        # 异常内部 fail-open 不外冒，不影响终态收尾）。
        _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
        if _tidy is not None:
            _tidy(run_id)

    # token 归账到独立类目（不写 STATE，硬约束）
    runner._accumulate_self_review_tokens(date_str, usage_info)

    data = runner._read_self_review_out(out_path)
    # resolved 闭环判定清单归一化：非 dict / 缺 id / 空 id / 非 str id 过滤。
    # evo-add-run-terminal-artifact-salvage 将本次归一上移到删除/留档分流
    # 之前：有效内容谓词与判死留档都需要归一后的 resolved，且留档必须在
    # 「读→删」之间的同一判断窗口内完成。
    resolved = []
    for item in data.get("resolved") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            resolved.append(
                {
                    "id": item["id"],
                    "reason": str(item.get("reason") or ""),
                }
            )
    has_content = _self_review_has_content(data, resolved)
    # ── 判死终态成品保全（evo-add-run-terminal-artifact-salvage）──────────
    # run 以 error 终态收场（success=False）且产物已写盘、含有效内容时，
    # 在终态删除前先把 out 文件改名 <out>.failed 同目录留档，salvage_path
    # 随返回结果交调度器写进失败告警。保全不自动采纳（不写 todo、不推进
    # 锚点）；零产物（has_content=False）不触发留档，维持零产物硬门口径。
    salvage_path = ""
    if not success and has_content:
        salvage_path = (
            _archive_failed_artifact(out_path, getattr(runner, "logger", None))
            or ""
        )
    runner._delete_self_review_out(out_path)
    # ── 产物硬门（code-review item 791f1caf55b2，对齐同族 fail-closed 先例）──
    # 同族车道均已补产物门（run_administrator 处置硬门 / _check_repo_code_
    # review_artifact / _check_code_fix_artifact），唯独本车道没有：_run_agent
    # 正常退出但 agent 从未写 out 文件时，_read_self_review_out 返回空 dict、
    # success 仍为 True，调度器（core/self_review.py）记「每日自省完成」并把
    # 空回顾追加进 todo.md，无任何失败告警与重试信号——与本文件多处记载的
    # 「run exit 0 但零产物空跑被当成功」事故同类。判据：产物缺失/不可解析
    # 或无任何有效内容（summary 与 waste/mistakes/improvements/resolved 全空）
    # → 折算失败，error 点名零产物（fail-closed）。与上方留档共用
    # _self_review_has_content 单源谓词。
    if success and not has_content:
        success = False
        error = (
            f"自省零产物（fail-closed）: run 正常退出但 {out_path.name} 缺失、"
            "不可解析或无任何有效内容（summary/waste/mistakes/improvements/"
            "resolved 全空），判失败"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "self-review",
                f"每日自省 {run_id} 产物硬门拦截: {error}",
                {"run_id": run_id, "date": date_str},
            )
    # 收尾富指标行（对齐 run_administrator 等四条直调车道收尾咽喉口径，
    # code-review item 9813aa2b9f3c）：自省车道此前从不写带 agent_type 的
    # 终态富指标行，且 _run_agent spawn 装配写入的 _run_harness 登记无收尾
    # 消费、随 daemon 无界增长（登记声明处「直调 _run_agent 的一次性车道
    # 条目由 _log_lane_run_metrics 收尾消费后摘除」约定的收尾咽喉在本车道
    # 缺席）。本调用同时闭合两缺口；run_ok 取产物硬门折算后的最终判定，
    # 终态与判定一致；落盘失败由 _log_run_metrics 内部吞掉不阻断收尾。
    _log_lane_run_metrics(
        runner,
        run_id=run_id,
        spec_name="self-review",
        agent_type="self-review",
        started_monotonic=_started,
        turns=turns,
        usage_info=usage_info,
        run_ok=success,
        provider_name=provider_name,
        latency=_stall_latency,
    )
    return SelfReviewResult(
        run_id=run_id,
        date=date_str,
        success=success,
        waste=data.get("waste") or [],
        mistakes=data.get("mistakes") or [],
        improvements=data.get("improvements") or [],
        summary=data.get("summary") or "",
        resolved=resolved,
        error=error,
        output=output,
        # evo-add-run-terminal-artifact-salvage：判死终态留档副本路径
        # （未触发/改名失败为空串），调度器据此写失败告警的捞回指引。
        salvage_path=salvage_path,
    )


def _clear_self_review_out(out_path: Path):
    """清空本次自省 run 的输出文件（若残留），避免读到陈旧数据。

    code-review item 3137aba97214：与 _delete_self_review_out 语义等价，
    收敛为单实现 unlink(missing_ok=True)，本名保留为语义别名供组装前
    清理点引用（runner.py 门面 re-export 同名方法，改签名即破坏文件外
    引用）。
    """
    _delete_self_review_out(out_path)


def _delete_self_review_out(out_path: Path):
    """run 结束后删除自己的 self_review 输出实例文件。"""
    try:
        out_path.unlink(missing_ok=True)
    except OSError:
        pass


def _read_self_review_out(out_path: Path) -> dict:
    """读取自省 run 的回顾 JSON；缺失/损坏返回空 dict（调用方兜底）。"""
    try:
        data = json.loads(out_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # RecursionError 口径（code-review item 0e512ab170c5）：超深嵌套产物
        # 对齐 _read_terminal_message 既有先例，防 run_self_review 收尾穿透。
        # ValueError 口径（code-review item b1501667b176）：UnicodeDecodeError
        # 属 ValueError 系，半写/截断的产物文件会让整轮自省在收尾读取时崩溃；
        # 对齐 _salvage_evolution_out/_read_ocr_cursor 的既有防御口径。
        return {}
    if not isinstance(data, dict):
        return {}
    for field in ("waste", "mistakes", "improvements"):
        val = data.get(field)
        if not isinstance(val, list):
            data[field] = []
        else:
            # 结构化条目（dict，{impact, evidence, analysis?, suggestion}）
            # 保持原形直达渲染层，仅非 dict/str 标量兜底 str——无差别
            # str() 会把合规 dict 打成 dict-repr 字符串，渲染层四行格式
            # 失效退化为机器形态（09-08 事故）。
            data[field] = [x if isinstance(x, (dict, str)) else str(x) for x in val if x]
    rs = data.get("resolved")
    if not isinstance(rs, list):
        # 非可迭代标量（LLM 误把条数写进 resolved，如 3）若直达收尾 for
        # 会抛 TypeError——彼时 out 文件已删、当日回顾不可恢复（code-review
        # item 17d132f9a1cf）。对齐上方同族字段归一口径置 []：空 resolved
        # 连同其余全空字段走产物硬门失败路径而非收尾崩溃；条目级
        # dict+非空 str id 过滤仍由 run_self_review 既有归一承担。
        data["resolved"] = []
    sm = data.get("summary")
    if isinstance(sm, list):
        # 列表型 summary 逐元素 str 后换行合并（code-review item 0232c4dd078f，
        # 对齐 _read_admin_disposition 同名字段的 D5 归一口径）：str() 兜底会把
        # "['a', 'b']" 机器形态落进 todo.md，repr 形态不可读。
        data["summary"] = "\n".join(str(x) for x in sm if x)
    elif sm is None:
        data["summary"] = ""
    elif not isinstance(sm, str):
        data["summary"] = str(sm)
    return data


def _write_claim_placeholder(fd: int, content: str = "{}\n", sync: bool = False) -> None:
    """fdopen 写申领占位内容并接管 fdopen 自身的失败路径（item cbb57806fbfd）。

    ``os.fdopen`` 自身抛错（fd 非法/MemoryError 等）时裸 fd 未被包装也无人
    关闭（with 的 close 只在 fdopen 成功后才生效）——daemon 长生命周期内的
    描述符泄漏。对齐 routes 侧 _write_signal_exclusive 的显式接管形态
    （item 71d502440d3b，先例 regression_routes item 655c860e2e6e）：f 为
    None（fdopen 未成功）时兜底 os.close；成功后统一经 finally close
    （等价 with 语义）。申领机制收敛于 _claim_run_path（item b15e0a4af66c），
    六条维护车道共用（admin/self-review/evolution 走空占位分支，不经本助手）。

    ``sync=True`` 时写后附加 flush+fsync（原子替换盘的持久性诉求）：token
    归账 _append_token_run 的 mkstemp 写盘段原为内联同构复制
    （item 727d123be095），fd 接管口径（编码策略、失败分级、fsync 开关）
    收敛本单点演进，杜绝「漏改一处即 fd 泄漏修复回潮」的缺陷模式。
    """
    f = None
    try:
        f = os.fdopen(fd, "w", encoding="utf-8")
        f.write(content)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    finally:
        if f is not None:
            f.close()
        else:
            try:
                os.close(fd)
            except OSError:
                pass


# 退避候选数上限（code-review item 2bcb7911392c）：取 1000（保守值，远超
# 秒级时间戳撞名退避的常态量级），仅为防御性护栏而非可达路径的容量规划。
_CLAIM_RUN_PATH_MAX_ATTEMPTS = 1000


def _claim_run_path(
    runner,
    base: str,
    target_dir: Path,
    claim_name: str,
    probe=None,
    placeholder: str | None = "{}\n",
) -> str:
    """探测退避 + ``O_CREAT|O_EXCL`` 原子申领不冲突 run_id 的公共收敛
    （code-review item b15e0a4af66c）。

    _unique_code_review_run_id / _unique_regression_run_id /
    _unique_code_fix_run_id 三者的目录解析、探测退避、O_EXCL 申领、占位写
    失败 unlink 退痕后上抛的整段逻辑此前逐字同构（各约 60 行），本模块
    _apply_provider_env（item 8303928771e4）确立的惯例正是「同段组装提取
    共用助手，防多处复制单边演进」；item 96ce97853f55（占位写失败退痕）这
    类修复就须三处同步落同一段代码，漏一处即车道行为分裂。本助手收敛为一
    处，self-review/evolution 两车道亦对齐 _unique_admin_run_id 的现行申领
    形态接入（item be4de163aa74），admin 车道自身亦于 item c0c5a2c7e318
    收敛接入（_unique_admin_run_id 现为本助手的一次调用，空占位形态），共
    六条维护车道；调用点只保留 base 命名、目录、申领文件名模板与探针差异。

    流程（与各车道原实现逐点等价）：
    - ``probe(candidate)``：申领前的额外冲突探测（在飞产物/在飞集/exclude/
      不申领的产物文件），命中即退避下一候选；None 表示无额外探针。申领
      文件自身的占用无需探测——``O_CREAT|O_EXCL`` 申领即裁决；
    - 目录建不出（权限等 OSError）：退回既有探测语义返回候选，落盘失败由
      调用方执行路径统一报错；
    - ``FileExistsError``（已被并发实例申领）→ 退避下一候选（n=0 起始、
      冲突分支先自增再拼候选 → 首个退避候选为 ``base-1``，n 从 1 起递增）；
    - 其他 OSError → 返回候选；
    - 申领成功后落占位：``placeholder`` 非 None 走 _write_claim_placeholder
      （fd 生命周期由其 finally 接管）；None 为空占位仅关 fd——runs 事件流
      文件本就由 _run_agent 经 append_run_line 追加创建（O_APPEND 语义对空
      占位透明），_unique_admin_run_id 同型。占位写失败（磁盘满等，item
      96ce97853f55）时 O_CREAT|O_EXCL 已创建的申领文件就此残留半写占位，
      而调用点的 try/finally 占位清理区起于本函数返回之后、够不着这条路径
      ——此处 unlink 退痕后原样上抛（「申领即落好占位」或「无痕上抛」二者
      其一，对齐 item e6a103d93b91 的占位收尾清理约定）。不退避下一候选：
      占位写失败多为 ENOSPC 类持续故障，逐候选退避会无界空转。
    """
    candidate = base
    n = 0
    while True:
        # 退避护栏（code-review item 2bcb7911392c）：候选名彼此唯一且探针按
        # 候选名探测具体文件时必然收敛，此前无界；上限仅防未来探针形态演进
        # （目录级/前缀级恒真探测）或目录内海量历史残留使循环次数与残留量
        # 线性相关且无任何护栏日志。触顶留 WARNING 后返回当前候选（对齐目录
        # 建不出/其他 OSError 的「返回候选、落盘失败由调用方执行路径统一报
        # 错」既有降级口径，不改变调用点契约）。
        if n >= _CLAIM_RUN_PATH_MAX_ATTEMPTS:
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "agent_runner",
                    f"run_id 申领退避触顶（base={base}，n={n} 仍冲突），返回"
                    f"当前候选 {candidate}——落盘冲突由调用方执行路径统一报错",
                )
            return candidate
        if probe is not None and probe(candidate):
            n += 1
            candidate = f"{base}-{n}"
            continue
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return candidate
        claim_path = target_dir / claim_name.format(candidate)
        try:
            fd = os.open(
                claim_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o644,
            )
        except FileExistsError:
            # 已被并发实例申领 → 退避下一候选（申领即裁决，无再撞窗口）
            n += 1
            candidate = f"{base}-{n}"
            continue
        except OSError:
            return candidate
        if placeholder is None:
            # 空 jsonl 占位即申领完成（无 manifest 类读者解析内容，事件流由
            # _run_agent 追加），fd 即关（_unique_admin_run_id 同型）
            os.close(fd)
            return candidate
        try:
            _write_claim_placeholder(fd, placeholder)
        except BaseException:
            # 占位写失败退痕后原样上抛（见 docstring；fd 生命周期由
            # _write_claim_placeholder 的 finally 接管，此处不重复 close）
            try:
                os.unlink(claim_path)
            except OSError:
                pass
            raise
        return candidate


# token 归账 runs 数组的条数上限（code-review item f597c1e03461）：归账文件
# 每次追加都全量读-改-写，runs 无界增长使单次写放大随历史线性增长（累计
# O(n²) I/O），成本对账读取方也随之变慢。上限取 4000 条（保守值）：归账写方
# 合计约百条/日量级（code-review 周期审查 + 每 spec 收尾一条的 impl-ocr +
# self-review/evolution），4000 条 ≈ 月级滚动窗口，覆盖成本对账的常用口径，
# 同时把单文件体积控制在 MB 量级。超出丢最旧（append 序即时间序，各调用方
# entry 均带 timestamp/date），并在文件内留痕最近一次裁剪。
_TOKEN_RUNS_MAX_ENTRIES = 4000


def _append_token_run(tokens_json: Path, entry: dict) -> None:
    """向 token 归账文件的 ``runs`` 数组追加一条记录（flock + 原子替换）。

    三个归账函数（self-review / evolution / code-review）共用同一段读-改-写
    逻辑，且各自无锁重写——两个运维 run 并发收尾（daemon 检查点在 worker 线程
    投递）时后写者会覆盖前者的 ``runs`` 追加，token 记录静默丢失
    （code-review item d1836827425e）。此处提取为公共助手：以
    ``.<name>.lock`` 做 fcntl.flock 互斥、以 tempfile + fsync + os.replace
    原子落盘（同 core/code_review._with_lock/_atomic_write 手法），彻底消除
    并发覆盖与半写。写失败静默降级（观测增强，不阻断主流程）。
    """
    try:
        tokens_json.parent.mkdir(parents=True, exist_ok=True)
        lock_path = tokens_json.parent / f".{tokens_json.name}.lock"
        with open(lock_path, "w") as lock_f:
            flock_exclusive(lock_f)
            try:
                data = {}
                if tokens_json.is_file():
                    try:
                        loaded = json.loads(tokens_json.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError, RecursionError):
                        # RecursionError 口径（code-review item cdddf9305c50）：
                        # 超深嵌套的归账文件内容抛 RuntimeError 系
                        # RecursionError，不并入会顶穿「不炸收尾」承诺——置
                        # 空走「本轮记录重写、只丢旧观测」降级。
                        loaded = {}
                    if isinstance(loaded, dict):
                        data = loaded
                runs = data.get("runs")
                if not isinstance(runs, list):
                    runs = []
                runs.append(entry)
                if len(runs) > _TOKEN_RUNS_MAX_ENTRIES:
                    # 条数上限熔断（item f597c1e03461）：丢最旧记录并在文件内
                    # 留痕最近一次裁剪（读取方可感知历史被截断，非静默丢弃）。
                    dropped = len(runs) - _TOKEN_RUNS_MAX_ENTRIES
                    runs = runs[-_TOKEN_RUNS_MAX_ENTRIES:]
                    data["runs_trimmed"] = {
                        "at": datetime.now(timezone.utc).isoformat(),
                        "dropped": dropped,
                    }
                data["runs"] = runs
                content = json.dumps(data, ensure_ascii=False, indent=2)
                # 原子替换：进程唯一临时名 + fsync + os.replace
                fd, tmp_str = tempfile.mkstemp(
                    prefix=f".{tokens_json.name}.", suffix=".tmp",
                    dir=str(tokens_json.parent),
                )
                try:
                    # 写盘与 fd 生命周期接管收敛于 _write_claim_placeholder
                    # （item 727d123be095；接管形态由 item cbb57806fbfd /
                    # routes 先例 71d502440d3b 确立）：sync=True 附带
                    # flush+fsync，fdopen 自身抛错时 f=None 兜底 os.close
                    # 的口径单点维护，不再内联手写同构块。
                    _write_claim_placeholder(fd, content, sync=True)
                    os.replace(tmp_str, str(tokens_json))
                finally:
                    tmp_path = Path(tmp_str)
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass
            finally:
                flock_release(lock_f)
    except (OSError, ValueError, TypeError, RecursionError):
        # item 37eebaf5faae：json.dumps 遇不可序列化值抛 TypeError（此前不在
        # 收口内，归账可在 agent 工作完成后的收尾记账处崩溃）；ValueError 已
        # 覆盖其子类 JSONDecodeError。RecursionError（code-review item
        # cdddf9305c50）：超深嵌套内容让 json.loads/json.dumps 抛 RuntimeError
        # 系递归爆栈，原两类收口均拦不住——读取段已就地降级置空，此处兜
        # dumps 侧与残余读点。写失败静默降级承诺闭合——只丢观测、不炸收尾。
        pass


def _safe_int(value) -> int:
    """防御性整数转换（code-review item dc8f109b8b60）：非法值回落 0。

    token 记账是观测增强，写失败须静默降级、不阻断维护 run 主流程；agent/网关
    JSON 里解析出的非数值（带引号的 ``"12.5"``、``true``、嵌套结构等）此前让
    裸 ``int()`` 抛 ValueError/TypeError 穿透三个归账调用点——agent 工作已完成
    之后在收尾记账处崩溃，与「静默降级」契约相悖。
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _normalize_cost_usd(value):
    """cost_usd 类型归一（code-review item d0423bd766df / 69611e5b9ef8）。

    仅放行 int/float（bool 剔除——非成本语义），其余转 None（与 session.py
    「网关未回传 → None」缺省一致），不可序列化异型不再直达 json.dumps 抛
    TypeError。float 侧非有限值（NaN/Infinity）同样钳为 None（code-review
    item 537a697a218b）：json.loads 本身接受这些字面量、json.dumps 缺省
    allow_nan=True 会原样写进归账文件（非 RFC JSON，严格解析器读侧失败或
    NaN 传染成本聚合），对齐 _extract_transcript_total_cost 本地兜底与
    SessionTracker.extract_usage_info 的「bool/NaN/溢出钳制」既立口径。
    isfinite 只作用于 float 分支——int 恒有限，巨 int 走 math 转换反抛
    OverflowError，不设该门。_token_usage_fields 与 _accumulate_impl_ocr_tokens
    两车道共用（input_tokens 口径两车道有差异，留在各自调用点），归一口径
    演进（如接受 Decimal）只改此处。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _token_usage_fields(usage_info: dict) -> dict:
    """把 usage_info 归整为归账记录的 token 字段（input 含三类 cache）。

    字段值经 ``_safe_int`` 防御转换（code-review item dc8f109b8b60）：非数值
    回落 0，不让畸形 usage 打挂维护 run 收尾。cost_usd 同口径类型归一
    （item 37eebaf5faae）：仅放行 int/float（bool 剔除——非成本语义），其余
    转 None（与 session.py「网关未回传 → None」缺省一致），不可序列化异型
    不再直达 json.dumps 抛 TypeError。
    """
    if not isinstance(usage_info, dict):
        usage_info = {}
    return {
        "input_tokens": _safe_int(usage_info.get("input_tokens", 0) or 0)
        + _safe_int(usage_info.get("cache_creation_input_tokens", 0) or 0)
        + _safe_int(usage_info.get("cache_read_input_tokens", 0) or 0),
        "output_tokens": _safe_int(usage_info.get("output_tokens", 0) or 0),
        "cost_usd": _normalize_cost_usd(usage_info.get("cost_usd")),
    }


def _accumulate_self_review_tokens(runner, date_str: str, usage_info: dict) -> None:
    """add-daily-self-review：自省 token 归账到 cost-observability 独立类目。

    design D2 二选一（独立 self-review 类目）：追加到
    ``.fenix/cost/self_review_tokens.json`` 的 runs 数组（与
    verify-progress tokens.json 同结构），供成本对账口径一致；不写
    STATE（禁止注册 STATE 条目硬约束）。写失败静默降级（观测增强，
    不阻断自省主流程）。写路径走 _append_token_run（flock + 原子替换）。
    """
    tokens_json = runner.project_root / ".fenix" / "cost" / "self_review_tokens.json"
    entry = {
        "agent_type": "self-review",
        "date": date_str,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **_token_usage_fields(usage_info),
    }
    _append_token_run(tokens_json, entry)


# ── 框架自进化 run（add-framework-self-evolution spec，design D2） ──


def _unique_evolution_run_id(runner) -> str:
    """生成不冲突的 ``evo-<epoch>`` run_id（code-review item c52b09b4d42d）。

    秒级时间戳在「手动触发 + 定时触发同秒到达（或快速连续两次调用）」下
    撞名：runs/evo-<run_id>.jsonl 事件流与 out-<run_id>.json 契约产物会互相
    覆盖。候选的在飞 out 契约产物已存在，或 runs/<candidate>.jsonl 已被并
    发实例申领，即追加 ``-<n>`` 退避（n 从 1 起递增）。

    申领即创建（code-review item be4de163aa74，对齐 _unique_admin_run_id /
    item 6e65b3298af8 的现行 ``O_CREAT|O_EXCL`` 形态）：旧版「先探测后返回」
    与 admin 车道已修缺陷同型——同秒双触发的两个实例可同时通过探测、取得
    同一 run_id，runs 事件流互相追加、契约产物互相覆盖。现仅对
    runs/<candidate>.jsonl 原子申领、输者退避下一候选——该文件本就由
    _run_agent 经 append_run_line 追加创建（O_APPEND 语义对空占位透明，空
    占位即申领凭据）；out 契约产物维持探测不申领：它由 agent 按 prompt 注
    入的路径写入且 run 结束即清理（_delete_evolution_out），抢先落占位会改
    变该文件生命周期并可能被 read_contract 误读为合法契约。申领机制收敛于
    _claim_run_path（item b15e0a4af66c，runs 事件流申领走空占位形态）。
    """
    runs_dir = runner.project_root / ".fenix" / "runs"
    return _claim_run_path(
        runner,
        f"evo-{int(time.time())}",
        runs_dir,
        "{}.jsonl",
        probe=lambda candidate: (
            runner.project_root / ".fenix" / "evolution" / f"out-{candidate}.json"
        ).exists(),
        placeholder=None,
    )


def _log_lane_run_metrics(
    runner,
    *,
    run_id: str,
    spec_name: str,
    agent_type: str,
    started_monotonic: float,
    turns: int,
    usage_info: dict,
    run_ok: bool,
    provider_name: str | None,
    toolface: dict | None = None,
    latency: dict | None = None,
    terminal: str | None = None,
    admission: dict | None = None,
    early_exit: dict | None = None,
) -> None:
    """maintenance 车道收尾富指标行（evo-add-run-metrics-lane-baseline 1.3）。

    三车道（run_evolution/run_code_review/run_code_fix）此前从不写带
    agent_type 的终态富指标行（_log_run_metrics 仅覆盖 _execute_agent 家族
    路径），离群初筛把它们整体折进 unknown 混合组、成本维度 0 样本失明
    （turns 2114 / cost 85.68 美元的全仓扫描从未被成本维度看见）。本 helper
    在车道 run 真正终态（_run_agent 返回/抛出后）的收尾点统一补写：字段与
    runner._log_run_metrics 同源（含 agent_type/cost_usd），bundled 实现落盘
    失败由其内部吞掉；替身/第三方 runner 的该方法抛错也由本 helper 以
    WARNING 降级吞掉不阻断收尾（与 run_impl_ocr 调用点「指标行不阻断收尾」
    同口径），六处直调车道收尾段无需逐点包裹。组装期早退（run 未派发、
    _run_agent 从未进入）不落本行——零 turns/零时长行只污染指标索引，对
    初筛零贡献。打桩 runner 缺该方法时静默跳过（车道单测免随行打桩，与
    getattr(runner, "logger", None) 同防御口径）。

    ``toolface``（evo-review-empty-product-redispatch 6.1）：可选工具面留痕
    （TOOLFACE-MISSING 分类等），原样转发给 _log_run_metrics 与 spawn 预检
    登记合流；不传时该车道行不带工具面分类字段（预检登记仍由 _log_run_metrics
    正常消费）。

    ``latency``（evo-add-api-stall-disposition-closeout 1.1）：可选承接
    _run_agent 返回 5 元组第 5 元素（run 末延迟摘要同一 stats）；缺省 None
    向后兼容既有调用与车道单测打桩，_run_agent 抛出路径按零样本语义传
    None——终态 run_metrics 行 latency_* 由 runner._log_run_metrics 既有
    零样本回退（0/0/None）兜底，五条车道收尾点不再丢失停滞过程指标。

    ``terminal``（evo-code-review-writeoff-coverage-enforcement 1.1）：可选
    覆写终态字面（覆盖缺口降格传 ``"partial"``）；缺省 None 沿用
    ``"success" if run_ok else "error"``，其余车道调用零改动。

    ``admission``（narrow-review-fix-loop）：可选台账准入留痕（
    ``{"admission_skipped": n}``），原样转发给 ``_log_run_metrics`` 落
    ``admission_skipped`` 键；不传时该行不带该字段（与 ``toolface`` 参数
    同款向后兼容，既有车道调用零改动）。

    ``early_exit``（add-review-early-exit-takeover 1.2）：可选审查早退
    留痕（``{"early_exit": True, "undispatched_batches": <n>}``），原样
    转发给 ``_log_run_metrics`` 落 ``early_exit=true`` 与
    ``undispatched_batches=<n>`` 键；不传或未命中时该行不带该字段（与
    ``admission`` 同款条件传参，非早退行零变化）。
    """
    log_metrics = getattr(runner, "_log_run_metrics", None)
    if log_metrics is None:
        return
    # add-harness-brand-projection 2.1：本车道 run 的品牌登记由 _run_agent
    # spawn 装配时写入（一次性车道同口径）；收尾消费（随 log_metrics 落入
    # run_metrics 行 harness 键）后即摘除——直调车道没有 _execute_agent
    # 终态外口，本函数是其唯一收尾咽喉，不摘则登记随 daemon 无界增长。
    try:
        _metric_kwargs = dict(
            run_id=run_id,
            spec_name=spec_name,
            agent_type=agent_type,
            duration_seconds=max(0.0, time.monotonic() - started_monotonic),
            turns=int(turns or 0),
            usage_info=usage_info or {},
            terminal=terminal or ("success" if run_ok else "error"),
            provider=provider_name,
            toolface=toolface,
            latency=latency,
        )
        # admission 条件传参（narrow-review-fix-loop）：None 时不进 kwargs，
        # 打桩/替身 runner 的既有签名零触碰（向后兼容严格于 toolface——该行
        # 字段本就只在有丢弃时才有信息量）。
        if admission is not None:
            _metric_kwargs["admission"] = admission
        # early_exit 条件传参（add-review-early-exit-takeover 1.2）：None
        # 时不进 kwargs，替身/既有 _log_run_metrics 签名零触碰；命中时经
        # _log_run_metrics 落 early_exit=true 与 undispatched_batches=<n>。
        if early_exit is not None:
            _metric_kwargs["early_exit"] = early_exit
        log_metrics(**_metric_kwargs)
    except Exception as e:  # noqa: BLE001 — 指标行不阻断收尾（run_impl_ocr 同口径）
        # code-review item 704d23e25fdd：bundled _log_run_metrics 内部吞掉落盘
        # 失败只是本 helper 的前提而非保证——替身/第三方 runner 的该方法抛错
        # 时原实现从 finally 前穿透进各直调车道收尾段，AdminDisposition/
        # SelfReviewResult/CodeReviewResult 信封不返回、code-review 的
        # ratelimit/stall 重派意图丢失。对齐 run_impl_ocr 调用点「指标行落盘
        # 失败只 WARNING 不顶替终态收尾」防御口径在本 helper 内部收口。
        _metrics_logger = getattr(runner, "logger", None)
        if _metrics_logger is not None:
            try:
                _metrics_logger.warning(
                    "agent_runner",
                    f"车道收尾指标行落盘失败（run {run_id}）: "
                    f"{type(e).__name__}: {e}",
                )
            except Exception:  # noqa: BLE001 — 留痕失败不影响收尾
                pass
    finally:
        # code-review item f60e64e6c6c7：getattr 缺省值仅在属性缺失时生效——
        # 打桩 runner 把 _run_harness 设为 None（或属性存在但非 dict）时
        # .pop 抛 AttributeError，本行位于 finally 内会顶替 log_metrics 的
        # 异常并中断车道收尾指标行。取值后判 dict 再操作（对齐本 helper 对
        # log_metrics 的 None 判定与 _write_lane_provider_marker 对 marker_fn
        # 的 callable 判定口径）；run_code_review 硬门分支同型 getattr 取值
        # 已同步改判。
        harness = getattr(runner, "_run_harness", None)
        if isinstance(harness, dict):
            # code-review item 5059dcc5bc96：登记侧 _register_run_harness 单点按
            # _normalize_run_id 归一写入（base 键），pop 键须同款归一——调用方
            # 注入带 -a<n>/-r<n> 后缀 id 时原样 pop 摘不到（长驻 daemon 下登记
            # 无界增长）。getattr 回退形态对齐 run_code_review 工具面登记取值
            # 点，替身 runner 无该方法时不炸。code-review item 704d23e25fdd：
            # getattr 缺省仅覆盖属性缺失形态——属性存在但非 callable（打桩为
            # 哨兵值等）或调用抛错/签名不匹配时仍会从 finally 穿透顶替收尾，
            # 取值后判 callable 再调用、异常回落恒等 run_id（与 run_code_review
            # 硬门分支 _normalize_run_id 取值防御同口径），摘除退化为原样 pop
            # 的 no-op 而非中断收尾。
            _normalize = getattr(runner, "_normalize_run_id", None)
            _harness_key = run_id
            if callable(_normalize):
                try:
                    _harness_key = _normalize(run_id)
                except Exception:  # noqa: BLE001 — 键回落恒等，摘除退化 no-op
                    _harness_key = run_id
            harness.pop(_harness_key, None)


# 指标透传（evo-self-review-phantom-failure-dual-source-veto 2.1）：档案
# result 事件尾读窗口字节数——产物 50KB 级（evo-1792692791 实测 50248 字节）
# 整覆盖，MB 级转录也不整读。
_SALVAGE_METRIC_TAIL_BYTES = 65536


def _parse_context_metrics_turns(project_root, run_id: str) -> "int | None":
    """定向解析 daemon 日志 context metrics 行取该 run 真实 turns（2.1）。

    context metrics 行是 _run_agent 收尾在 daemon 日志落的结构化行
    （message 前缀 ``context metrics: turns=N inp=…``，context 含
    metric_type=run_metrics / run_id / turns，evo-1792692791 实测 turns=197
    ——result 事件 num_turns=21 仅为 text 轮口径，非本条目标轮次）。

    MUST NOT 经 core.dashboard.data.runs.load_run_metric 合并索引取 turns：
    索引对同 run_id 多条 metric 行按同名字段后行刷新合并（runs.py 合并
    语义），lane 终态行（后写，_run_agent 异常路径 turns=0）会覆盖先写的
    context metrics 行（turns=197），合并索引读到的恒是 0。故按读该行日志
    的约定（主日志 → .fenix-harness.log.1 轮转回退，同 load_run_metric）定向取
    该 run_id 的行；同一文件内同 run_id 多条行取最后一条（failover 候选环
    同一 run_id 下多次 _run_agent 收尾各落一条，后写为最新收尾，code-review
    item 1d06e7cb2710），主日志优先于轮转 .1，查无/解析失败返回
    None（调用侧保持记 0 并 DEBUG 留痕）。
    """
    logs_dir = Path(project_root) / ".fenix" / "logs"
    for name in ("fenix-harness.log", "fenix-harness.log.1"):
        try:
            # 不命中即 return：扫到文件尾，取最后一次匹配值后返回（同
            # run_id 多条行时按行序后写为最新收尾——命中即 return 会取到
            # 最早候选的 turns，与本函数「最新收尾优先」口径相悖）。
            last_turns: "int | None" = None
            with (logs_dir / name).open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "context metrics: turns=" not in line:
                        continue
                    try:
                        entry = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if not isinstance(entry, dict):
                        continue
                    ctx = entry.get("context")
                    if not isinstance(ctx, dict) or ctx.get("run_id") != run_id:
                        continue
                    m = re.search(
                        r"context metrics: turns=(\d+)",
                        str(entry.get("message") or ""),
                    )
                    if m:
                        last_turns = int(m.group(1))
            if last_turns is not None:
                return last_turns
        except OSError:
            continue
    return None


def _read_jsonl_tail_lines(
    run_file: Path,
    window: int = 65536,
    *,
    size: "int | None" = None,
) -> "tuple[int, int, list[str]] | None":
    """run jsonl 尾窗逐行读取的单源助手（item e317a4dffc17 三处同构段收敛）。

    收敛三处各自手写的「seek 尾窗 + decode + splitlines」同构段（
    _register_stall_redispatch_intent 的幂等预读、_extract_transcript_total_
    cost 的指标读取、_read_terminal_message 的终局事件扫描）：只读打开
    ``run_file`` 的尾部 ``window`` 字节，返回 ``(文件字节数, 本轮窗口, 行
    列表)``。文件缺失/读失败（OSError）返回 None，由调用方按各自兜底口径
    处置（登记侧按未登记继续、指标侧返回 None、终局消息侧返回空串）。
    残首行与扩窗语义三处本就不一，残首行由各调用点自处置，防借收敛单边
    统一改变既有行为（code-review item 0f875e445ff7：原 ``skip_cut_head``
    参数全仓无任何调用方置 True、分支为不可达死代码，删除；三处现状均为
    不跳——登记侧子串预筛 + JSON type 复核对残段天然免疫，指标侧半行
    JSON 在解析循环按解析失败自然跳过并驱动扩窗重扫，终局消息侧要拿残
    首行做扩窗判据）：

    - ``size``：调用方已持有时直接复用（终局消息侧扩窗重扫不重 stat，
      窗口逐轮递增期间 size 恒定）；None 时先 stat 取得。
    - 扩窗重扫（终局消息侧 4 倍递增、16MiB 封顶）由调用方按返回值自驱动
      下一轮更大 ``window`` 再调本助手，扩窗判据（残首行解析失败）留在
      调用点。
    """
    try:
        if size is None:
            size = run_file.stat().st_size
        with run_file.open("rb") as f:
            if size > window:
                f.seek(size - window)
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    return size, window, tail.splitlines()


# ── 扇出 429 节流（evo-add-code-review-429-fanout-throttle）───────────
# 子代理在飞上限是纯提示词契约（框架无派发强制点），本段只在两处做框架侧
# 兜底：① run 启动注入时按「上一轮同车道归档 run 是否存在 429 终态子代理
# 死亡」把上限折减至 1（跨 run 记忆）；② run 收尾扫描本 run 转录，连续
# 429 死亡 ≥3 经 AdminStore 直写单条升级告警（替代静默重试）。

#: 429 死亡扫描的尾部窗口（字节）。与 _salvage_terminal_conclusion_rows /
#: _read_terminal_message 的 64KiB 尾部读法同口径（run 转录可达数十 MB，
#: 整读无谓）。窗口外的死亡记录按设计允许低估——宁可少报不误报，不做全量
#: 扫描以控制收尾开销。
_RATELIMIT_DEATH_TAIL_WINDOW = 65536

#: 子代理派发工具名（claude harness 的 Task；兼容 Agent 形态命名）
_SUBAGENT_TOOL_NAMES = frozenset({"Task", "Agent"})

#: 子代理分片路径在 Task 入参里的形态：out-<run_id>-b<N>.jsonl
_SUBAGENT_SHARD_PATTERN = re.compile(r"out-[^\s\"'`]*?-b(\d+)\.jsonl")

#: 连续 429 子代理死亡升级告警的 signal_type（design 4）
_REVIEW_SUBAGENT_RATELIMIT_SIGNAL = "review_subagent_ratelimit"

#: 连续 429 死亡告警阈值（spec：≥3 条才发，少于 3 条不发）
_REVIEW_SUBAGENT_RATELIMIT_ALERT_THRESHOLD = 3


def _iter_jsonl_entries(lines):
    """逐行解析 jsonl 行，跳过空行/损坏行/非 dict（转录容错口径）。"""
    for raw in lines:
        line = str(raw).strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entry, dict):
            yield entry


def _entry_content_blocks(entry: dict) -> list:
    """取事件的内容块列表（assistant/user 包一层 message.content；顶层
    tool_use/tool_result 兼容形态直接作为单块返回）。"""
    if entry.get("type") in ("tool_use", "tool_result"):
        return [entry]
    msg = entry.get("message")
    if not isinstance(msg, dict):
        return []
    content = msg.get("content")
    if not isinstance(content, list):
        return []
    return [c for c in content if isinstance(c, dict)]


def _tool_result_text(block: dict) -> str:
    """tool_result 内容归一为文本（字符串原样；block 列表取 text/content）。"""
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _is_ratelimit_error_text(text: str) -> bool:
    """429 终态签名判定：复用 provider_circuit 分类器（HTTP 429 / [1302] /
    rate_limit 三签名单源，含 dsh 错误文本归一）。惰性导入失败按「非限流」
    处理——扫描侧 fail-open 语义是「宁可不折减/不告警，不误报」。"""
    if not text:
        return False
    try:
        from core.agent_runner.provider_circuit import ProviderCircuit

        return bool(ProviderCircuit.classify_ratelimit_error(text))
    except Exception:  # noqa: BLE001 — 分类器不可用按非限流处理（fail-open）
        return False


def _looks_like_api_error(text: str) -> bool:
    """配对缺失（tool_use 落在尾窗之外）时的保守兜底判据：文本须带 LLM
    API 错误标记才计入死亡，避免把命令行工具的普通错误输出误判为限流。"""
    # 不含裸 "HTTP 429"：命令行工具输出里可能出现该字面（如本仓库自身代码
    # 片段），只认 harness 真实的 API 错误载体形态（宁可少报不误报）。
    return bool(
        re.search(
            r"API Error|Request rejected|rate_limit|\[1302\]|速率限制",
            text,
            re.IGNORECASE,
        )
    )


def _extract_subagent_shard(tool_input) -> "str | None":
    """从子代理 Task 入参提取分片名（b<N>）；提取不到返回 None。"""
    try:
        text = json.dumps(tool_input, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(tool_input)
    match = _SUBAGENT_SHARD_PATTERN.search(text)
    return f"b{match.group(1)}" if match else None


def _collect_ratelimit_subagent_deaths(lines) -> list:
    """统计 jsonl 行里的「429 终态子代理死亡」记录。

    记录形态（claude stream-json 转录）：
    - 派发：assistant 事件 content 内的 ``{"type": "tool_use", "name":
      "Task"|"Agent", "id": ...}``，其 input 携带分片路径
      ``out-<run_id>-b<N>.jsonl``；
    - 死亡：user 事件（或顶层兼容形态）content 内的 ``{"type":
      "tool_result", "tool_use_id": ..., "is_error": true}``，内容文本命中
      限流签名。

    分片名经 tool_use_id 与派发记录配对取得；尾部窗口截断导致配对缺失时，
    仍按「is_error + 限流签名 + API 错误标记」计入死亡（分片名 None），
    以免跨 run 记忆因窗口截断对子代理死亡完全失明。按 tool_use_id 去重
    （同一 id 重复行只计一次），保持首次出现顺序；同分片的重派再次死亡
    （b2 首死 + b2 重派再死）各计一次——与 11-24 事故「共 3 条」口径一致。
    """
    blocks = []
    for entry in _iter_jsonl_entries(lines):
        blocks.extend(_entry_content_blocks(entry))

    subagent_shards: dict = {}
    for block in blocks:
        if block.get("type") != "tool_use":
            continue
        if str(block.get("name") or "") not in _SUBAGENT_TOOL_NAMES:
            continue
        tool_id = block.get("id")
        if not isinstance(tool_id, str) or not tool_id:
            continue
        subagent_shards[tool_id] = _extract_subagent_shard(block.get("input"))

    deaths = []
    seen: set = set()
    for block in blocks:
        if block.get("type") != "tool_result" or not block.get("is_error"):
            continue
        text = _tool_result_text(block)
        if not _is_ratelimit_error_text(text):
            continue
        tool_id = block.get("tool_use_id")
        if not isinstance(tool_id, str) or not tool_id or tool_id in seen:
            continue
        if tool_id in subagent_shards or _looks_like_api_error(text):
            seen.add(tool_id)
            deaths.append(
                {
                    "tool_use_id": tool_id,
                    "shard": subagent_shards.get(tool_id),
                    "text": text[:400],
                }
            )
    return deaths


def _prior_code_review_ratelimit_deaths(
    project_root, current_run_id: str | None = None
) -> list:
    """上一轮同车道（code-review）归档 run 的 429 终态子代理死亡列表。

    仅取 ``.fenix/runs/archive`` 下按 mtime 最新的 ``code-review-*.jsonl``
    （「最近一份同车道 run」单轮记忆，不回溯更早轮次），尾部窗口扫描
    （_RATELIMIT_DEATH_TAIL_WINDOW）。目录缺失 / 无归档 / 读取异常一律返回
    空列表（fail-open：按原配置值放行，不阻塞派发）。
    """
    archive_dir = Path(project_root) / ".fenix" / "runs" / "archive"

    def _mtime(path: Path) -> float:
        # 列举与 stat 之间归档副本可能被 runs 保留清理并发删除（对齐
        # _code_review_archive_duration_max 的逐文件守卫口径）：失败记 0.0
        # 沉底，不令整轮取样异常。
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    try:
        candidates = sorted(
            archive_dir.glob("code-review-*.jsonl"), key=_mtime, reverse=True
        )
    except Exception:  # noqa: BLE001 — 取样本失败按无记忆放行（fail-open）
        return []
    for path in candidates:
        if current_run_id and path.stem == current_run_id:
            continue
        try:
            read = _read_jsonl_tail_lines(path, window=_RATELIMIT_DEATH_TAIL_WINDOW)
        except Exception:  # noqa: BLE001 — 扫描异常按无记忆放行（fail-open）
            return []
        if read is None:
            return []
        return _collect_ratelimit_subagent_deaths(read[2])
    return []


def _scan_review_subagent_ratelimit_deaths(project_root, run_id: str) -> list:
    """扫描本 run jsonl 尾部窗口，返回 429 终态子代理死亡记录列表。

    文件缺失/读取异常返回空列表（告警侧 fail-open：宁可不发，不阻断收尾）。
    """
    try:
        read = _read_jsonl_tail_lines(
            Path(project_root) / ".fenix" / "runs" / f"{run_id}.jsonl",
            window=_RATELIMIT_DEATH_TAIL_WINDOW,
        )
    except Exception:  # noqa: BLE001 — 扫描异常按无死亡处理（fail-open）
        return []
    if read is None:
        return []
    return _collect_ratelimit_subagent_deaths(read[2])


def _ensure_review_subagent_ratelimit_alert(runner, run_id: str, deaths: list):
    """连续 429 子代理死亡升级告警（≥3 条，同 run 至多一条）。

    经 ``AdminStore.append_if_absent`` 直写（不入处置链防自环，先例
    lane_preflight.ensure_lane_env_alert）：dedup_key 含 run id，同 run 在案
    未处理条目存在即零写；内容含 run id、死亡分片名与计数。少于阈值零动作。
    AdminStore/写盘异常只记 WARNING（fail-open，不改变 run 终态）。
    """
    if len(deaths) < _REVIEW_SUBAGENT_RATELIMIT_ALERT_THRESHOLD:
        return None
    shards: list = []
    for death in deaths:
        shard = death.get("shard")
        if isinstance(shard, str) and shard and shard not in shards:
            shards.append(shard)
    shard_note = "、".join(shards) if shards else "（分片名不可判，见 run 转录）"
    dedup_key = f"{_REVIEW_SUBAGENT_RATELIMIT_SIGNAL}:{run_id}"
    try:
        from core.admin_store import ESCALATION, AdminStore

        store = AdminStore(Path(runner.project_root), getattr(runner, "logger", None))
        record = store.append_if_absent(
            {
                "kind": ESCALATION,
                "signal_type": _REVIEW_SUBAGENT_RATELIMIT_SIGNAL,
                "dedup_key": dedup_key,
                "spec": None,
                "severity": "major",
                "description": (
                    f"全仓审查 run {run_id} 出现 {len(deaths)} 个子代理 429 终态"
                    f"死亡（分片：{shard_note}）——扇出并发已连续打爆 provider "
                    "账号限流，纯文本契约下的静默重试会继续消耗额度；需核查"
                    "限流配额与并发配置"
                ),
                "evidence": (
                    f"run_id={run_id}; ratelimit_subagent_deaths={len(deaths)}; "
                    f"shards={','.join(shards) if shards else 'unknown'}; "
                    f"dedup_key={dedup_key}"
                ),
                "action_taken": (
                    "run 内 429 记忆条款已要求后续波次在飞上限不回升、重派前"
                    "等待 ≥60s（同 run 第二次 429 后 ≥180s）"
                ),
                "recommended_action": (
                    "检查 provider 账号限流配额与 verify.repo_code_review_"
                    "concurrency 配置；连续复发可显式下调并发或错峰调度，"
                    "必要时更换可用 provider"
                ),
            },
            lambda rec: (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type") == _REVIEW_SUBAGENT_RATELIMIT_SIGNAL
                and rec.get("dedup_key") == dedup_key
                and not rec.get("handled")
            ),
        )
        return record
    except Exception as e:  # noqa: BLE001 — 告警 fail-open，不改变 run 终态
        logger = getattr(runner, "logger", None)
        if logger is not None:
            try:
                logger.warning(
                    "code-review",
                    f"连续 429 死亡升级告警写入失败（run {run_id}）: {e}",
                )
            except Exception:  # noqa: BLE001 — 日志失败不影响收尾
                pass
        return None


def _extract_transcript_total_cost(project_root, run_id: str) -> "float | None":
    """读档案 run 产物 result 事件顶层 total_cost_usd（2.1 分源回填）。

    run 产物（.fenix/runs/<run_id>.jsonl）的 result 终态事件最后落盘
    （runner 读线程收尾写，保证是文件最后一行），顶层 total_cost_usd 为
    网关回传累计成本（evo-1792692791 实测 6.756237）；旧版键名回退
    cost_usd。只读尾部有界窗口（_SALVAGE_METRIC_TAIL_BYTES）防 MB 级转录
    整读；解析复用 SessionTracker.extract_usage_info 归一（bool/NaN/溢出
    钳制口径单源），延迟导入失败回退本地 float+isfinite 同口径防护。查无/
    解析失败返回 None（调用侧保持 cost=None 并 DEBUG 留痕）。
    """
    run_file = Path(project_root) / ".fenix" / "runs" / f"{run_id}.jsonl"
    try:
        size = run_file.stat().st_size
    except OSError:
        return None
    # 尾窗读取经单源助手（item e317a4dffc17 三处同构段收敛）+ 截断扩窗重扫
    # （code-review item 8078a7a5a697，对齐 _read_terminal_message 同型缺口
    # 修复 item 294026170e16 的「4 倍递增、16MiB 封顶」形态）：超大单行
    # result 事件超 _SALVAGE_METRIC_TAIL_BYTES 时固定窗必切出半行 JSON、
    # 整行解析恒失败 → cost 回填恒空。size 复用首次 stat（扩窗重扫不重
    # stat）；残首行改由调用点自处置（对齐终局消息侧形态）：半行 JSON 在
    # 下方解析循环按解析失败自然跳过，扩窗判据（首行半行探测）留在本函数。
    window = _SALVAGE_METRIC_TAIL_BYTES
    result_event = None
    while True:
        read = _read_jsonl_tail_lines(run_file, window=window, size=size)
        if read is None:
            return None
        size, window, lines = read
        result_event = None
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                event = json.loads(raw)
            except (json.JSONDecodeError, ValueError, RecursionError):
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                result_event = event
        if result_event is not None:
            break
        # 扩窗判据（对齐 _read_terminal_message）：窗口首行半行探测——
        # 完整行必然可解析；首行解析失败且确有窗外字节时说明 seek 切在行
        # 中部，被切的恰可能是超大单行 result 事件。窗内已有 result 事件、
        # 整文件已入窗（size <= window）或达 16MiB 封顶时不再扩窗。
        head = lines[0].strip() if lines else ""
        head_cut = False
        try:
            json.loads(head)
        except (json.JSONDecodeError, RecursionError):
            head_cut = size > window
        if not head_cut or size <= window or window >= 16777216:
            break
        window = min(window * 4, size, 16777216)
    if result_event is None:
        return None
    try:
        from core.agent_runner.session import SessionTracker  # noqa: PLC0415

        return SessionTracker.extract_usage_info(result_event).get("cost_usd")
    except Exception:
        # 与 _extract_usage_info 同口径的本地兜底（bool/非有限值钳制）
        cost = result_event.get("total_cost_usd")
        if cost is None:
            cost = result_event.get("cost_usd")
        if cost is None or type(cost) is bool:
            return None
        try:
            cost_val = float(cost)
        except (TypeError, ValueError, OverflowError):
            return None
        return cost_val if math.isfinite(cost_val) else None


def _backfill_salvage_run_metrics(
    runner, run_id: str, turns: int, usage_info: dict
) -> tuple:
    """抢救/产物直读按成功落地路径的指标透传（2.1）。

    该路径走 _run_agent 异常分支：turns 保持初始 0、usage_info 为空 dict，
    lane 收尾指标行 turns=0/cost=null 与档案侧真实值双账分裂（evo-1792692791
    实拍：context metrics 行 turns=197、档案 result 事件
    total_cost_usd=6.756237，lane 行 0/null）。分源回填：turns ← daemon
    日志 context metrics 行（_parse_context_metrics_turns）；total_cost_usd
    ← 档案 result 事件顶层字段（_extract_transcript_total_cost）。任一源
    查无/解析失败保持现状（turns=0/cost=None）并 DEBUG 留痕，不阻塞落地
    主链。正常收尾 run（turns>0 且 cost 已归）不触发任何读盘。
    """
    usage = usage_info if isinstance(usage_info, dict) else {}
    logger = getattr(runner, "logger", None)
    # DEBUG 留痕取 getattr 防御（口径同 _log_lane_run_metrics 的打桩宽容）：
    # 车道单测的日志替身未必装配 debug，透传留痕是纯观测，替身缺方法时
    # 静默跳过，MUST NOT 因留痕失败阻塞落地主链。
    log_debug = getattr(logger, "debug", None) if logger is not None else None
    if not turns:
        parsed_turns = _parse_context_metrics_turns(runner.project_root, run_id)
        if parsed_turns:
            turns = parsed_turns
        elif log_debug is not None:
            log_debug(
                "self-evolution",
                f"run {run_id}: 指标透传 turns 源（context metrics 行）"
                "查无/解析失败，保持记 0",
            )
    if usage.get("cost_usd") is None:
        cost = _extract_transcript_total_cost(runner.project_root, run_id)
        if cost is not None:
            usage = {**usage, "cost_usd": cost}
        elif log_debug is not None:
            log_debug(
                "self-evolution",
                f"run {run_id}: 指标透传 total_cost_usd 源（档案 result "
                "事件）查无/解析失败，保持记空",
            )
    return turns, usage


# ── API 停滞升级的受控重派意图（evo-add-api-stall-disposition-closeout 2.3）──
# stall 意图冷却时长（秒）：登记即写进意图 dict 供消费侧（admin_monitor）算
# Timer 延迟——provider 长尾延迟窗内立即重派大概率重演停滞（design D6），
# 上限 1 次 + 冷却即止损边界。独立常量不并入限流冷却（PROVIDER_RATELIMIT_
# COOLDOWN_SECONDS）：一个是 429 配额恢复窗、一个是长尾退避窗，语义互不相干。
STALL_REDISPATCH_COOLDOWN_SECONDS = 600.0
# stall 重派上限（次/monitor 生命周期）：与 RATELIMIT_REDISPATCH_MAX 同款
# 防风暴语义，消费侧（admin_monitor._schedule_stall_redispatch）守卫执行。
STALL_REDISPATCH_MAX = 1


def _register_stall_redispatch_intent(
    runner, *, run_id: str, provider_name: str | None, latency_max: float
) -> "dict | None":
    """登记 ``stall_redispatch`` 重派意图（evo-add-api-stall-disposition-closeout 2.3）。

    与 ``_ratelimit_redispatch_on_terminal`` 同骨架的车道侧意图登记：run jsonl
    幂等标注（type=stall_redispatch，同 run 只登记一次——防重复登记刷屏）+
    意图 dict 返回值经结果信封（CodeReviewResult.stall_redispatch）上交消费侧
    （run_code_review 唯一生产调用方 admin_monitor._worker），由其在冷却到期后
    延迟重投递；重派上限（STALL_REDISPATCH_MAX=1）与单飞守卫由消费侧执行。
    所有留痕写失败仅丢留痕不阻断收尾（与 ratelimit 登记同契约）。

    Returns: 意图 dict（reason/provider/run_id/latency_max_seconds/cooldown_
    until/cooldown_until_epoch/max_redispatches）；同 run 已登记过 → None。
    """
    run_file = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    # 幂等：同 run 已登记过即不再登记（重派后的 run 是新 run_id，消费侧
    # 上限守卫兜底——这里防的是同 run 重复登记）。尾部 64KiB 窗口读取
    #（意图行恒在文件尾部，与 _ratelimit_redispatch_on_terminal 同口径）；
    # 读盘同构段经单源助手（item e317a4dffc17），读失败返回 None 按未登记
    # 处置（原 try/except OSError 同义）。子串预筛命中后复核 JSON type，
    # 防嵌入代码/回显的伪命中行误判「已登记」；不跳残首行——预筛+复核对
    # 被切残段天然免疫（不含完整标记子串或解析失败即跳过）。
    read = _read_jsonl_tail_lines(run_file)
    if read is not None:
        _size, _window, lines = read
        for line in lines:
            # 双形态子串防御（code-review item 4162b13ef649）：与
            # _read_terminal_message 对同一写入端（append_run_line 的缺省
            # json.dumps 分隔符）的双形态口径一致——写入端分隔符收紧成
            # compact 形态时本预筛不静默失效；命中后仍有下方 JSON type
            # 复核兜伪命中，多匹配一种形态只多花一次子串扫描。
            if ('"type": "stall_redispatch"' not in line
                    and '"type":"stall_redispatch"' not in line):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "stall_redispatch":
                return None
    cooldown_until = time.time() + STALL_REDISPATCH_COOLDOWN_SECONDS
    intent = {
        "reason": "api stall escalated",
        "provider": provider_name,
        "run_id": run_id,
        "latency_max_seconds": latency_max,
        "cooldown_until": from_epoch(cooldown_until).isoformat(),
        "cooldown_until_epoch": cooldown_until,
        "max_redispatches": STALL_REDISPATCH_MAX,
    }
    try:
        append_run_line(
            run_file,
            {
                "type": "stall_redispatch",
                "run_id": run_id,
                "spec": "code-review",
                "provider": provider_name,
                "reason": "api stall escalated",
                "latency_max_seconds": latency_max,
                "cooldown_until": intent["cooldown_until"],
                "cooldown_until_epoch": cooldown_until,
                "max_redispatches": STALL_REDISPATCH_MAX,
            },
        )
    except OSError:
        pass  # 留痕写失败不阻断意图上交（对齐 ratelimit 登记口径）
    _log = getattr(runner, "logger", None)
    if _log is not None:
        _log.info(
            "code-review",
            f"Stall redispatch intent registered (evo-add-api-stall-"
            f"disposition-closeout) — run={run_id} latency_max={latency_max:.1f}s "
            f"provider={provider_name!r} cooldown_until={intent['cooldown_until']}",
        )
    return intent


def run_evolution(
    runner, ready_projects: list, pending_entries: list | None = None
) -> EvolutionResult:
    """唤起框架自进化分析 run（Administrator 通道语义，design D2 复用）。

    与 implementer/verifier 不同：自进化是运维角色，直接在 main 树
    （project_root）操作，**不创建 worktree**（与 run_self_review 同形态）。
    特性：
    - run_id 前缀 ``evo-<epoch>``（同秒重入追加 ``-<n>`` 退避防撞名，见
      _unique_evolution_run_id）：独立前缀，不占 spec 维度预算、
      不计入每日 agent run 计数（不走 _execute_agent）；
    - token 归账沿用 _accumulate_self_review_tokens 的既有类目（cost
      独立类目，不写 STATE）；
    - 超时走 agents.run_timeout_seconds 全局默认（_run_agent 内生效）；
    - 模型解析链：agents.models.self-review 分配优先；未配置回退
      agents.models.administrator；再回退 _get_admin_model → 默认网关
      （MUST NOT 引入新的 agents.models.* 配置键）。
    - max_turns / 超时 / 预算 / 告警 / provider 熔断全部走既有
      _run_agent（spec「分析 run 的角色、模型链与执行形态」）。

    产物路径 ``.fenix/evolution/out-<run_id>.json``（契约 JSON：
    items[] 含 verdict/analysis_md/spec），run 结束**先抢救再清理**
    （evo-add-evolution-product-salvage：run_ok=False 也先读产物，产物
    缺失或不可解析且 ``<out>.parts`` 有分片时按合并配方恢复；完整契约
    按成功落地并落 INFO，部分恢复按失败落地且不推进水位——水位由
    调用方按 success 决定）。
    产物缺失或解析失败返回 success=False 并带原因，MUST NOT 抛异常
    穿透到调用方。落地（ingest_item）由本方法执行，自动接受是
    5.3 检查点的职责（本方法不触碰配置开关）。

    Args:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1）。
        ready_projects: 就绪项目 [{name, path, todo_md}]（scan_ready_projects
            的返回，同一 run 拿到多份 todo.md）。
        pending_entries: 待分析条目（含 id），None 由调用方传入。
    """
    run_id = _unique_evolution_run_id(runner)
    # 申领占位收尾清理（对齐 run_administrator item e6a103d93b91 确立的
    # _claim_settled finally 形态，code-review item b7646f2e7237）：
    # _unique_evolution_run_id 以 O_CREAT|O_EXCL 先落 runs/<run_id>.jsonl
    # 空占位，本 run 真正进入执行链（_run_agent）前的任何早退/异常路径
    # （_build_prompt 失败、_apply_provider_env provider 配置缺键 KeyError
    # 等原不在任何 try 保护内）都必须清掉空占位后再上抛，否则零事件 run
    # 永久残留 .fenix/runs/。组装完成置位后 finally 不再触碰——占位自
    # _run_agent 起即为本 run 的合法事件流载体，MUST NOT 挂进下方收尾
    # finally（该处清的是 out 产物与 .parts 残片，运行期申领占位承载事件
    # 流，删除会丢事件流）；missing_ok 容忍本就未落盘的失败路径。
    claim_placeholder = runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
    _claim_settled = False
    try:
        # 富指标行墙钟计时起点（evo-add-run-metrics-lane-baseline 1.3，与
        # runner.py run_metrics 行同口径：monotonic 差值，不受系统对钟影响）
        _started = time.monotonic()
        out_path = runner.project_root / ".fenix" / "evolution" / f"out-{run_id}.json"
        prompt = runner._build_prompt(
            run_id,
            "evolution",
            detail={
                "ready_projects": ready_projects or [],
                "pending_entries": pending_entries or [],
                "out_path": str(out_path),
            },
        )

        # 模型解析链：agents.models.self-review > 回退 agents.models.administrator
        # > _get_admin_model（与自省 agent 完全同源，spec「模型链与自省同源」）。
        # add-maintenance-lane-provider-failover 3.3：路由 + env + marker +
        # 单次 _run_agent 段收敛进候选环薄封装；车道专属 env
        # （CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS="0"）经 post_provider_env 在
        # 每候选 _apply_provider_env 之后注入（顺序不变量 item 4a65f8620c29）。
        provider_name = None
        model_override = None
        _claim_settled = True
    finally:
        if not _claim_settled:
            try:
                claim_placeholder.unlink(missing_ok=True)
            except OSError:
                pass  # 清理失败不吞组装期原始异常（对齐 run_code_review 降级语义）

    turns = 0  # _run_agent 抛出路径无 turns（evo-add-run-metrics-lane-baseline 1.3）
    # evo-add-api-stall-disposition-closeout 1.1：抛出路径 stall stats 零样本
    # 语义预置（与上方 turns=0 同款，防 except 收尾路径 NameError）。
    _stall_latency = None
    try:
        # 候选环单源入口（add-maintenance-lane-provider-failover 3.3）；
        # 后台子代理等待上限归零（add-evolution-subagent-wait-ceiling 1.1）：
        # 本车道强制「逐条子代理」核查（agents/evolution.md 执行模式），Claude
        # Code CLI 对未显式指定的 Task 子代理默认转后台，主 run 结束回合后 CLI
        # 至多再等 600 秒（CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS，缺省
        # 600000ms）即强杀仍在跑的子代理——evo-1791048570 实证：主 run 以中期
        # 文案充当终局（CLI 侧 completed、退出码 0），产物 json 与 .parts 分片
        # 零落盘，_salvage_evolution_out 无从合并，整任务重跑双倍消耗。置 "0" =
        # 无限等待后台任务。只注入本车道（D1）：其他维护车道若残留后台任务，
        # 等待上限归零会让 run 永不主动退出、烧满 run_timeout，故不放 runner.py
        # 全局 env 构造位（CLAUDE_CODE_ENABLE_TODO_TOOLS 所在）。
        # code-review item 4a65f8620c29：写入必须位于每候选 _apply_provider_env
        # 之后（provider.env 在其中最后合并、同键后写者胜）——车道不变量优先，
        # post_provider_env 在候选环内该点位合并，不被 provider.env 静默覆盖
        # 复活 evo-1791048570 事故形态。
        output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
            runner,
            run_id=run_id,
            roles=["self-review", "administrator"],
            prompt=prompt,
            cwd=runner.project_root,
            fallback_model=runner._get_admin_model(),
            spec_name="evolution",
            marker_spec_name="evolution",
            marker_agent_type="evolution",
            post_provider_env={"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"},
            max_turns=clamp_turn_cap(runner._get_config("agents.max_turns", 300)),
        )
        run_ok = True
        error = ""
    except Exception as e:
        output = ""
        run_ok = False
        error = str(e)
        # 失败收尾四段式样板（provider 回填/信号死法标签/usage 置空/WARNING
        # 留痕）收编进共用助手 _lane_run_failure_epilogue（item 46483f496847；
        # 信号死法判定 item 1275aa3ebcde 收窄单源 _label_signal_death，item
        # d9689e27932d）。spec 键用本车道保留名 "evolution"，与 _run_agent
        # spec_name 同名空间。WARNING 组件名与同函数其余留痕点对齐（item
        # 68479d13c92b：指标透传 DEBUG、条目落地异常、todo 批量提交异常、
        # CLI 退出异常但产物完整四处均以 "self-evolution" 落日志），携 run_id
        # 保证车道层失败可一次检索、跨车道终态归因口径不漂移。
        error, provider_name, usage_info = _lane_run_failure_epilogue(
            runner, run_id, "evolution", e, error, provider_name,
            warn_component="self-evolution", warn_prefix="Evolution")
    finally:
        # dsh 会话归档投递（fix-dsh-tidy-maintenance-lane-hooks 知识结论：
        # 终态投递类挂接必须枚举全部执行面——本直调车道不经 _execute_agent
        # 终态外口，此前漏挂，dsh harness 下 run 终态后登记永不消费、会话
        # 永漏归档。对齐 run_administrator/run_arbiter 主 run try finally
        # 先例：getattr 判空防测试替身缺方法；登记无键时内部静默零动作，
        # 异常内部 fail-open 不外冒，不影响终态收尾）。
        _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
        if _tidy is not None:
            _tidy(run_id)

    # token 归账到独立类目（不写 STATE，与自省同一约束）
    runner._accumulate_evolution_tokens(run_id, usage_info)

    # 读取契约产物并落地（4.4：产物缺失/解析失败 → success=False 带原因）
    # 收尾段重排为「先抢救再清理」（evo-add-evolution-product-salvage）：
    # 无论 run_ok 先做抢救（产物缺失或 JSON 不可解析且 .parts 有分片 →
    # 合并恢复）再 read_contract；恢复出完整契约（条目数与待分析条目一致
    # 或未知）而 CLI 非零退出时按成功落地并落 INFO；部分恢复（条目不足）
    # 按失败落地——success=False、缺失数入 error，MUST NOT 触发水位推进
    # （Fenix Harness worker 仅在 success 时对全部 ready_projects
    # advance_watermark(snapshot_at)，部分成功推进会永久跳过未分析条目；
    # 已落地条目由 ingest_item 幂等去重由下轮检查点补齐）。确无产物可救
    # 才在 finally 清理，范围含 .parts 残片目录。
    degraded = None
    items_ingested = 0
    drafts = 0
    try:
        try:
            from core.evolution import (
                ContractError,
                commit_todo_marker,
                read_contract,
                ingest_item,
            )

            # 先抢救：_run_agent 非零退出/产物半写时按分片合并配方恢复
            salvaged = _salvage_evolution_out(out_path)

            contract = None
            item_errors: list = []
            try:
                # 宽口径（evo-add-evolution-contract-partial-accept 1.2）：
                # 单条目契约错误收集跳过、合法条目照常返回，不再整份拒绝；
                # 本 except 分支仅剩文件级错误与「全部条目非法」（D3）。
                contract = read_contract(out_path, lenient=True)
            except ContractError as e:
                # 失败归因分级（任务 1.2）：「产物文件未写出」与「产物
                # JSON 不可解析」可判别；CLI 自身异常原因附注保留归因。
                prev_error = error
                run_ok = False
                error = str(e)
                if prev_error and prev_error != str(e):
                    error = f"{error}（CLI 退出异常: {prev_error}）"
                # 600 秒上限击杀归因（add-evolution-subagent-wait-ceiling
                # 3.1）：CLI 侧退出码 0（terminal_reason=completed）时失败
                # 走本分支，转录 stderr 命中「Background tasks still running
                # after 600s」签名即子代理被后台等待上限强杀——把上限归因
                # 写进 reason（经 _evolution_warn/ERROR 日志路径直出），下轮
                # 诊断零成本。转录不可读时嗅探静默跳过，不影响原失败路径。
                if _evolution_bg_wait_ceiling_hit(runner, run_id):
                    error += (
                        "（CLI 后台等待 600 秒上限击杀"
                        "（CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS），"
                        "子代理半成品随 run 作废）"
                    )
                contract = None

            if contract is not None:
                items = contract.get("items") or []
                item_errors = contract.get("errors") or []
                expected = len(pending_entries) if pending_entries else None
                # 校验拒绝的部分接受与「条目不足」同判 partial（
                # evo-add-evolution-contract-partial-accept 1.2）：有逐条
                # 契约错误即按失败落地，与 expected 是否已知无关。
                partial = bool(item_errors) or (
                    expected is not None and len(items) < expected
                )
                degraded = contract.get("degraded")
                marker_projects = set()
                for item in items:
                    try:
                        status = ingest_item(item, runner.project_root)
                    except Exception as e:
                        # 单条落地失败不使整轮失败（幂等去重保证下轮重试）
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "self-evolution",
                                f"条目落地异常（跳过）: " f"{item.get('title')}: {e}",
                            )
                        continue
                    items_ingested += 1
                    if isinstance(item, dict) and item.get("project"):
                        marker_projects.add(str(item["project"]))
                    if status == "pending":
                        drafts += 1
                # 批末按项目合并提交（evo-add-todo-marker-commit-on-write 1.3）：
                # ingest_item 的标记回写传 commit=False 不逐条 commit（避免提交
                # 风暴），一轮 ingest 循环结束后对本轮涉及的项目集合按项目各触发
                # 一次。write_todo_marker 按条目 project 名经 registry 解析目标
                # 项目，一轮可涉及多个项目，不存在跨项目单提交；提交失败在
                # commit_todo_marker 内降级日志，不影响本轮结果。
                for proj_name in sorted(marker_projects):
                    try:
                        commit_todo_marker(project_name=proj_name)
                    except Exception as e:
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "self-evolution",
                                f"todo.md 批量提交异常（跳过）: {proj_name}: {e}",
                            )
                if partial:
                    # 部分恢复按失败落地：缺失数入 error、不触发水位推进
                    # （见上方收尾段说明；已落地条目由下轮幂等去重补齐）。
                    # 先取 prev_error 再拼装（code-review item 7518cf52de53）：
                    # CLI 非零退出的归因文本不丢，口径与上方 contract 为
                    # None 分支一致。
                    run_ok = False
                    prev_error = error
                    if item_errors:
                        # 校验拒绝的部分接受（evo-add-evolution-contract-
                        # partial-accept 1.2）：与「条目不足」同一 partial
                        # 语义（合法条目已落库、run_ok=False、水位不推进，
                        # 下检查点幂等补齐）；错误文案附逐条原因与失败现场
                        # 留档路径（design D4）供归因。
                        failed_path = _archive_failed_evolution_out(out_path)
                        error = (
                            f"产物部分接受: 跳过 {len(item_errors)} 条"
                            f"契约非法条目（"
                            f"{'；'.join(err['message'] for err in item_errors)}），"
                            f"合法 {len(items)} 条已落库"
                            f"（水位不推进，下检查点幂等补齐）"
                        )
                        if failed_path:
                            error += f"，失败现场留档: {failed_path}"
                    else:
                        error = (
                            f"产物部分恢复: 仅 {len(items)}/{expected} 条，"
                            f"缺失 {expected - len(items)} 条"
                            f"（水位不推进，已落地条目由下轮幂等去重补齐）"
                        )
                    if prev_error:
                        error = f"{error}（CLI 退出异常: {prev_error}）"
                elif not run_ok:
                    # CLI 非零退出但契约产物完整（直读或抢救合并恢复）。
                    # 空条目不翻转：无从证明恢复出完整契约，按失败落地。
                    if items:
                        run_ok = True
                        # 归因保留（code-review item 3412b861fff2，口径与上方
                        # ContractError / partial / 空条目及外层落地异常分支
                        # 一致）：先取 prev_error 再置空——success 语义不翻转
                        # （error 仍空串与 run_ok=True 配对），CLI 非零退出的
                        # 死因（429 限流、信号击杀等）并入 INFO 观测留痕行，
                        # 事后按 run 档案排查「上轮 CLI 挂了但算成功」有归因
                        # 材料可查。
                        prev_error = error
                        error = ""
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            how = (
                                f"抢救合并恢复 {salvaged} 条分片"
                                if salvaged is not None
                                else "产物直读"
                            )
                            why = (
                                f"（CLI 退出异常: {prev_error}）"
                                if prev_error
                                else ""
                            )
                            _log.info(
                                "self-evolution",
                                f"CLI 退出异常但契约产物完整（{how}），"
                                f"按成功落地{why}",
                            )
                    else:
                        run_ok = False
                        # 先取 prev_error 再拼装（code-review item 55a3ba7777ff，
                        # 口径与上方 ContractError / partial 及外层落地异常分支
                        # 一致）：CLI 非零退出的归因文本（429 限流、信号击杀
                        # 等死因）不被固定文案覆盖丢失。
                        prev_error = error
                        error = "CLI 退出异常且契约产物无条目"
                        if prev_error:
                            error = f"{error}（CLI 退出异常: {prev_error}）"
        except Exception as e:
            # 落地异常不应穿透（检查点统一捕获）；整轮视为失败带原因。
            # 先取 prev_error 再拼装（code-review item 350af222efd8，口径与
            # 上方 ContractError / partial 两分支一致）：CLI 非零退出的归因
            # 文本（429/信号死法等）不因落地侧异常整体覆盖而丢失。
            run_ok = False
            prev_error = error
            error = f"分析落地异常: {e}"
            if prev_error and prev_error != error:
                error = f"{error}（CLI 退出异常: {prev_error}）"
            contract = None
    finally:
        # 清理放外层 finally 且后移到「先抢救」之后（code-review item
        # b77dad6f5ea5；早前 f1ef92e5ca50 把 finally 从内层读写 try 上移，
        # 本轮 evo-add-evolution-product-salvage 再把删除动作从「无条件
        # 先删」改为「先抢救再清理」）：无论 run/import/读写成败都清理
        # 本 run 的产物文件，范围扩到 .parts 残片目录（止住已观测的残片
        # 目录垃圾）。_delete_evolution_out / _delete_evolution_parts_dir
        # 缺失即跳过，run 失败且从未写出时幂等安全。
        runner._delete_evolution_out(out_path)
        _delete_evolution_parts_dir(out_path)

    # 收尾富指标行（evo-add-run-metrics-lane-baseline 1.3）：含 agent_type/
    # cost_usd，离群初筛按车道分组与成本维度自此可见。收尾段重排/抢救已定
    # 型 run_ok 后才落行，终态与判定一致。
    # 指标透传（evo-self-review-phantom-failure-dual-source-veto 2.1）：
    # 抢救/产物直读按成功落地走 _run_agent 异常分支——turns 保持初始 0、
    # usage_info 空 dict，lane 行 turns=0/cost=null 与档案侧双账分裂
    # （evo-1792692791 实拍：context metrics 行 turns=197、档案 result 事件
    # total_cost_usd=6.756237，lane 行 0/null）。落地主链定型后、lane 行
    # 写入前分源回填；任一源查无/解析失败保持记 0 并 DEBUG 留痕，不阻塞
    # 落地主链。
    if run_ok:
        turns, usage_info = _backfill_salvage_run_metrics(
            runner, run_id, turns, usage_info
        )
    _log_lane_run_metrics(
        runner,
        run_id=run_id,
        spec_name="evolution",
        agent_type="evolution",
        started_monotonic=_started,
        turns=turns,
        usage_info=usage_info,
        run_ok=run_ok,
        provider_name=provider_name,
        latency=_stall_latency,
    )

    return EvolutionResult(
        run_id=run_id,
        success=run_ok,
        items_ingested=items_ingested,
        drafts=drafts,
        degraded=degraded,
        error=error,
        output=output,
    )


def _delete_evolution_out(out_path: Path):
    """run 结束后删除自己的 evolution 输出实例文件（与 self_review 同处理）。"""
    try:
        out_path.unlink(missing_ok=True)
    except OSError:
        pass


def _delete_evolution_parts_dir(out_path: Path):
    """删除本 run 的 ``<out>.parts`` 分片残片目录（幂等安全）。

    分片目录是 agents/evolution.md 纯提示词契约的中间产物，正常收尾由
    agent 自行 rm -rf；抢救路径兜底清理（确无产物可救 / 已合并完成后）
    ，止住已观测的残片目录垃圾。
    """
    try:
        shutil.rmtree(Path(f"{out_path}.parts"), ignore_errors=True)
    except OSError:
        pass


def _archive_failed_evolution_out(out_path: Path) -> str | None:
    """失败现场产物文件留档（evo-add-evolution-contract-partial-accept D4）。

    仅「有合法条目的部分接受」路径在 finally 清理前调用：产物文件改名为
    ``<原路径>.failed`` 同目录保留供逐条归因回查（run_id 每轮递增不碰撞）；
    改名后 ``_delete_evolution_out`` 对原路径 missing_ok 幂等安全。改名失败
    （OSError）返回 None——留档尽力而为非正确性依赖，不阻塞部分接受收尾。

    留档策略（code-review item be38b1552d12）：框架侧对 ``.failed`` 留档
    无自动清理与保留期，每次部分接受永久新增一个文件、随时间累积——留由
    外部运维按需清理（``_TOKEN_RUNS_MAX_ENTRIES`` 滚动窗口仅覆盖 token
    归账文件，不及于此）。

    Returns:
        留档后的路径字符串；改名失败返回 None。
    """
    try:
        failed_path = Path(f"{out_path}.failed")
        out_path.rename(failed_path)
        return str(failed_path)
    except OSError:
        return None


def _salvage_evolution_out(out_path: Path) -> int | None:
    """产物缺失或 JSON 不可解析且 ``<out>.parts`` 分片非空时合并恢复。

    agents/evolution.md 的分片写入契约是纯提示词约定，框架零参与：CLI
    非零退出 / 覆盖写瞬间的截断半写窗口（增量合并按分片反复重写 out，
    恰在 out 已存在时）都可能留下「已写分片未合并」或「产物半写」现场
    （evo-1790079811 实证留有 3 个可解析分片）。分片为每文件单条目自
    包含 JSON，按 sorted(glob) 拼接 items 即既有合并配方，框架侧复刻
    无障碍（产物仅保留 items，run_id 从文件名复算，degraded 置 None
    ——read_contract 对三者均不做存在性强制）。

    Returns:
        恢复写回的分片条目数；无需/无法抢救（产物完整可解析、无分片、
        写回失败）时返回 None——调用方据 None 与数值区分「直读」与「抢救」。
    """
    try:
        part_files = sorted(Path(f"{out_path}.parts").glob("*.json"))
    except OSError:
        return None
    if not part_files:
        return None
    # 产物已存在且 JSON 完整可解析时不覆盖：契约字段级问题（缺字段/
    # 枚举非法）不属抢救范畴，交给 read_contract 的分级报错。
    try:
        json.loads(out_path.read_text(encoding="utf-8"))
        return None
    except (OSError, ValueError, RecursionError):
        # RecursionError 口径（code-review item 507b5e37c967，对齐
        # _read_admin_disposition 既有口径）：超深嵌套产物属「不可解析」而非
        # 「完整可解析」，不扩口会让 RecursionError 穿透 run_evolution 被折算
        # 成「分析落地异常」、绕过抢救分级归因，且 finally 随即删 .parts 丢
        # 恢复现场。
        pass
    items = []
    for p in part_files:
        try:
            item = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue  # 单片损坏（含超深嵌套）跳过，不阻塞其余分片
        if isinstance(item, dict):
            items.append(item)
    # 与 agents/evolution.md 合并配方同形：out-<run_id>.json → run_id
    run_id = out_path.stem[len("out-"):] if out_path.stem.startswith("out-") else None
    payload = {"run_id": run_id, "degraded": None, "items": items}
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # 原子替换写回（code-review item 9ce2a000b229，对齐 _append_token_run
        # / _write_ocr_cursor / impl-ocr 产物落盘的「临时名 + fsync +
        # os.replace」持久写范式）：裸 write_text 的覆盖写半写窗口内进程被
        # 杀会留 corrupt out——改走 mkstemp 进程唯一临时名（写盘与 fd 生命
        # 周期接管收敛于 _write_claim_placeholder(sync=True)）后 os.replace
        # 原子发布，消除合并写回的半写窗口。
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        fd, tmp_str = tempfile.mkstemp(
            prefix=f".{out_path.name}.", suffix=".tmp",
            dir=str(out_path.parent),
        )
        try:
            _write_claim_placeholder(fd, content, sync=True)
            os.replace(tmp_str, str(out_path))
        finally:
            tmp_path = Path(tmp_str)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    except (OSError, ValueError, TypeError):
        # ValueError/TypeError 口径（code-review item 89123e39fab5）：分片经
        # json.loads 还原出的 \udXXX 孤代理使 dumps(ensure_ascii=False) 的
        # 结果在 _write_claim_placeholder 的 utf-8 写入抛 UnicodeEncodeError
        # （ValueError 系、非 OSError）；dumps 对不可序列化异型抛 TypeError。
        # 只捕 OSError 会绕过「写回失败返回 None」契约上穿 run_evolution 落地
        # 兜底（归因混叠成「分析落地异常」、contract=None、finally 随即删
        # .parts 丢恢复现场）——对齐本函数读取段（3266/3272）与 impl-ocr
        # 产物落盘的既有防御口径。
        return None
    return len(items)


# 「后台任务 600 秒等待上限击杀」stderr 签名（小写形态；匹配时对转录行
# 同样 lower 后做子串比对，大小写不敏感——CLI 文案漂移时退回现状文案，
# 无副作用）。evo-1791048570 实测签名出现在 CLI 收尾 stderr 行。
_BG_WAIT_CEILING_SIGNATURE = "background tasks still running after 600s"


def _evolution_bg_wait_ceiling_hit(runner, run_id: str) -> bool:
    """嗅探本 run 转录 stderr 行中的「后台任务 600 秒上限击杀」签名。

    add-evolution-subagent-wait-ceiling 3.1：CLI 侧退出码 0（terminal_
    reason=completed）时，产物缺失走 read_contract 的 ContractError 路径
    （run_evolution 收尾段置 success=False），而非 _run_agent 异常路径——
    归因嗅探只能挂在收尾段。命中签名说明子代理是被 CLI 的后台等待上限
    （CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS）强杀的，把该上限写进失败
    reason 后下轮诊断零成本。

    只扫 ``type: stderr`` 行、MUST NOT 全文件 grep：签名文本会以引用形态
    大量出现在 assistant/user 记录里（evo-1791134863 复核含 600s 条目的
    todo 时实测 19 处引用 vs 真 stderr 行 1 条），全文件 grep 会把引用
    误判为击杀。stderr 行格式 ``{"type": "stderr", "line": ...}``（与
    runner 落盘格式一致），整 run 稀疏，全扫成本可忽略。

    转录不可读/无该行时返回 False，静默跳过，不影响原失败路径。实现为
    模块级辅助函数（与 _salvage_evolution_out 同型），供单测不经完整
    run_evolution 装配直接调用。
    """
    # 逐行流式读取（code-review item ff75971a42b2）：evolution 车道轮次不设
    # 限（run_code_review 注释记载曾有 turns=2114 的 run），转录含全部工具
    # 输出时可达数百 MB，整文件 read_text 在失败收尾路径（产物缺失恰是
    # daemon 已承压的时刻）上会造成内存尖峰；命中即 return，逐行判定与原
    # 实现逐点等价，峰值内存 O(1)。
    try:
        run_file = (
            runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl"
        )
        with run_file.open("r", encoding="utf-8", errors="replace") as run_f:
            for raw_line in run_f:
                line = raw_line.strip()
                # 前滤只做廉价子串判断，行类型以解析后的 type 字段为准（对
                # json.dumps 分隔符变体健壮），确保只扫 stderr 行不误判引用。
                if "stderr" not in line or '"type"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict) or ev.get("type") != "stderr":
                    continue
                if _BG_WAIT_CEILING_SIGNATURE in str(ev.get("line") or "").lower():
                    return True
    except OSError:
        return False
    return False


def _accumulate_evolution_tokens(runner, run_id: str, usage_info: dict) -> None:
    """自进化 token 归账（沿用 self_review 的独立类目文件与结构）。

    design D2 二选一：追加到 ``.fenix/cost/self_review_tokens.json`` 的
    runs 数组（与 verify-progress tokens.json 同结构），agent_type 标注
    ``evolution`` 以便成本对账区分。写路径走 _append_token_run（flock +
    原子替换），与 self-review/code-review 共用，消除并发覆盖。
    """
    tokens_json = runner.project_root / ".fenix" / "cost" / "self_review_tokens.json"
    now = datetime.now(timezone.utc)
    # date 统一为日期语义（item f6ba9c4dccef）：此前写 run_id（evo-<epoch>），
    # 与 self-review 的 YYYY-MM-DD 同键不同义，按日聚合的成本视图会把本类目
    # 整体错组；run_id 另立字段承载。
    entry = {
        "agent_type": "evolution",
        "date": now.date().isoformat(),
        "run_id": run_id,
        "timestamp": now.isoformat(),
        **_token_usage_fields(usage_info),
    }
    _append_token_run(tokens_json, entry)


def _get_admin_model(runner) -> str:
    """Administrator 模型名：admin.agent_model > 默认网关 fallback 常量。"""
    admin_model = runner._get_config("admin.agent_model", None)
    if admin_model:
        return admin_model
    return DEFAULT_GATEWAY_MODEL


def _writeoff_coverage_guard(
    origin_files: set,
    covered_files: set,
    logger,
    run_id: str,
    *,
    empty_detail: str,
    locked_detail_tmpl: str,
    unlock_detail_tmpl: str,
) -> tuple[bool, str]:
    """全仓快照核销覆盖完整性守卫的公共判定（item a5262dd130c0）。

    重派 run 与普通 manual_full run 两分支除 origin_files/covered 的数据
    来源外判定结构逐行同构（空集锁死、issubset 解锁、解锁 info 日志），
    收敛于此防两分支单边演进造成核销行为分裂；来源组装与分支差异文案由
    调用方负责（try/except 宁锁勿白洗也留在调用侧，因其须覆盖来源组装
    本身）。返回 (locked, locked_detail)，解锁时 detail 为空串；锁定/
    解锁文案由调用方以 {cov}/{total} 占位模板提供，保证日志逐字不变。
    """
    if not origin_files:
        return True, empty_detail
    if not origin_files.issubset(covered_files):
        return True, locked_detail_tmpl.format(
            cov=len(origin_files & covered_files),
            total=len(origin_files),
        )
    if logger is not None:
        logger.info(
            "code-review",
            f"全仓快照核销解锁（run {run_id}）："
            + unlock_detail_tmpl.format(total=len(origin_files)),
        )
    return False, ""


# ── 覆盖缺口执行层（evo-code-review-writeoff-coverage-enforcement 1.1/1.2）──
# 全仓核销分支的覆盖缺口阈值：固定模块常量（非配置项——本仓约定新增配置项
# 须带 Dashboard 界面，不在本 SPEC 范围）。严格大于才降格；等于阈值（如
# 100 文件缺 2）按现行为 success。
CODE_REVIEW_COVERAGE_GAP_THRESHOLD = 0.02
# coverage_gap 锚的最大续审轮次：重派 run 收尾仍超阈值时在原锚上递增
# attempts，达到本上限即清锚并升级告警，停止自动续审。写入侧收口，消费侧
# 零改动——锚被清除后 core.admin_monitor 的锚续审扫描自然空转，下一个常规
# 周期由每日调度兜底。error/restart 锚不带 attempts、不设上限。
# 计数口径（code-review item cac9cd942045）：attempts 从 0 起计，语义为
# 「已执行的续审轮数」——非重派初轮 run 只是观察到缺口、不是续审，首写
# 锚 attempts=0；此后每个续审 run 收尾仍超阈值时 +1。MAX_RESUME=2 即
# 至多 2 轮自动续审，升级告警文案「连续 {attempts} 轮续审未收敛」与实际
# 执行轮数一致（此前首写 1 把初轮计入，首次续审即触顶、告警宣称轮数
# 比事实多一）。
CODE_REVIEW_COVERAGE_GAP_MAX_RESUME = 2
# 覆盖缺口告警的 signal_type（同项目同类型未处置去重，避免同一缺口逐轮刷
# 信号）；续审未收敛的升级告警另用独立类型，便于 Dashboard 分档呈现。
CODE_REVIEW_COVERAGE_GAP_SIGNAL = "code_review_coverage_gap"
CODE_REVIEW_COVERAGE_GAP_UNRESOLVED_SIGNAL = "code_review_coverage_gap_unresolved"


def _log_review_warning(logger, message: str) -> None:
    """code-review 车道 WARNING 留痕（logger 缺失/打桩异常一律吞掉）。"""
    if logger is None:
        return
    try:
        logger.warning("code-review", message)
    except Exception:  # noqa: BLE001 — 日志失败不影响收尾
        pass


def _review_signal_inflight(store, kind: str, signal_type: str,
                            project_name: str) -> bool:
    """同项目同类型、未处置的在途告警已存在 → 不重复写（对齐 code_fix._signal_inflight）。"""
    from core.admin_store import evidence_project

    for rec in store.read_all():
        if rec.get("kind") != kind or rec.get("signal_type") != signal_type:
            continue
        if rec.get("handled") or rec.get("escalated"):
            continue
        # 项目名按字段全等比较而非裸子串：``项目名=web`` 不得命中
        # ``项目名=webapp``（对齐 code_fix._signal_inflight）。
        if evidence_project(str(rec.get("evidence") or "")) == project_name:
            return True
    return False


def _emit_review_coverage_gap_alert(
    runner, *, run_id: str, uncovered: list, total: int, ratio: float,
    plan_missing_batches: "list[str] | None" = None,
) -> "dict | None":
    """落 ``code_review_coverage_gap`` 告警（同项目同类型未处置去重）。

    evidence 恒为 ``项目名=<name>; ...`` 形态（evidence_project 全等解析的
    唯一入口），正文含未覆盖数/总数/比例、前若干未覆盖文件示例与「计划缺批」
    清单（批次计划对账结果，evo-code-review-writeoff-coverage-enforcement
    1.3）。AdminStore/写盘异常只记 WARNING（fail-open，不改变 run 终态）。
    """
    root = Path(runner.project_root)
    project_name = root.name
    missing = [str(b) for b in (plan_missing_batches or []) if str(b)]
    examples = ", ".join(str(f) for f in uncovered[:5])
    plan_note = ",".join(missing) if missing else "none"
    description = (
        f"全仓代码审查覆盖缺口 {ratio * 100:.1f}%：未覆盖 {len(uncovered)}/"
        f"{total} 文件（run {run_id} 干净收尾但核销锁定，缺口不会自动可见）"
    )
    if missing:
        description += f"；批次计划缺批: {plan_note}"
    evidence = (
        f"项目名={project_name}; run_id={run_id}; uncovered={len(uncovered)}; "
        f"total={total}; gap_ratio={ratio:.4f}; examples={examples}; "
        f"plan_missing_batches={plan_note}"
    )
    try:
        from core.admin_store import AdminStore, SIGNAL

        store = AdminStore(root, getattr(runner, "logger", None))
        if _review_signal_inflight(
            store, SIGNAL, CODE_REVIEW_COVERAGE_GAP_SIGNAL, project_name
        ):
            return None
        return store.append(
            {
                "kind": SIGNAL,
                "signal_type": CODE_REVIEW_COVERAGE_GAP_SIGNAL,
                "spec": None,
                "severity": "major",
                "description": description,
                "evidence": evidence,
                "source": "code-review-lane",
                "action_taken": (
                    "run 终态降格 partial，已落 pending-writeoff 锚"
                    "（reason=coverage_gap）武装锚续审"
                ),
                "recommended_action": (
                    "核查未覆盖文件成因（分批计划偏短/子代理未落分片/静默少审），"
                    "续审未收敛时人工补齐剩余清单"
                ),
            }
        )
    except Exception as e:  # noqa: BLE001 — 告警 fail-open，不改变 run 终态
        _log_review_warning(
            getattr(runner, "logger", None),
            f"覆盖缺口告警写入失败（run {run_id}）: {e}",
        )
        return None


def _emit_review_coverage_gap_unresolved_alert(
    runner, *, anchor_run: str, attempts: int
) -> "dict | None":
    """落「连续 N 轮续审未收敛」升级告警（ESCALATION，同锚去重）。

    清锚是停止自动续审的写侧收口；本告警把「需要人工兜底」的终局外露。
    AdminStore/写盘异常只记 WARNING（fail-open）。
    """
    root = Path(runner.project_root)
    project_name = root.name
    dedup_key = f"{CODE_REVIEW_COVERAGE_GAP_UNRESOLVED_SIGNAL}:{anchor_run}"
    try:
        from core.admin_store import AdminStore, ESCALATION

        store = AdminStore(root, getattr(runner, "logger", None))
        return store.append_if_absent(
            {
                "kind": ESCALATION,
                "signal_type": CODE_REVIEW_COVERAGE_GAP_UNRESOLVED_SIGNAL,
                "dedup_key": dedup_key,
                "spec": None,
                "severity": "critical",
                "description": (
                    f"覆盖缺口连续 {attempts} 轮续审未收敛（锚 run {anchor_run}）"
                    "——已停止自动续审，等待下一个常规审查周期或人工补齐"
                ),
                "evidence": (
                    f"项目名={project_name}; run_id={anchor_run}; "
                    f"attempts={attempts}; dedup_key={dedup_key}"
                ),
                "action_taken": (
                    "清除 coverage_gap pending-writeoff 锚，锚续审扫描自然空转"
                    "（写入侧收口，消费侧零改动）"
                ),
                "recommended_action": (
                    "人工核对未覆盖清单成因并决定是否手动触发全仓审查；"
                    "排查分批计划/子代理落盘是否持续漏批"
                ),
            },
            lambda rec: (
                rec.get("kind") == ESCALATION
                and rec.get("signal_type")
                == CODE_REVIEW_COVERAGE_GAP_UNRESOLVED_SIGNAL
                and rec.get("dedup_key") == dedup_key
                and not rec.get("handled")
            ),
        )
    except Exception as e:  # noqa: BLE001 — 告警 fail-open，不改变收尾
        _log_review_warning(
            getattr(runner, "logger", None),
            f"覆盖缺口续审未收敛告警写入失败（锚 run {anchor_run}）: {e}",
        )
        return None


def _maintain_coverage_gap_anchor(
    runner, *, run_id: str, redispatch_of: "str | None", gap: dict,
    gap_kind: str = "other", undispatched_batches: "list | None" = None,
) -> None:
    """coverage_gap 锚写入 / 重派递增 / 达上限清锚（design 1.c/1.d/1.f）。

    - 非重派 run：新写锚 ``{run_id, reason: coverage_gap, attempts: 0, at,
      gap, gap_kind, undispatched_batches}``（code-review item cac9cd942045
      计数口径：初轮 run 观察到缺口但不是续审，attempts 从 0 起计＝已执行
      续审轮数）；
    - 重派 run：**MUST NOT 改指锚**（链根不变量）；仅当锚 ``run_id`` 等于
      ``redispatch_of`` 且 ``reason == coverage_gap`` 时在原锚上递增 attempts；
      达 ``CODE_REVIEW_COVERAGE_GAP_MAX_RESUME`` 时清锚并升级告警；
    - ``gap_kind``（add-review-early-exit-takeover 1.2）：缺口分类——早退
      ``"early_exit"``、429 风暴 ``"review_429_storm"``、其余 ``"other"``；
      ``undispatched_batches`` 为计划缺批清单（早退时非空）。消费侧据此区分
      即时接管与 tick 回退通道。
    - 与本收尾的重启旗标锚互斥由调用方保证（旗标锚优先，已写则不再调用本
      函数）；写锚失败只留痕，不改变降格/告警。
    """
    from core.code_review import (
        clear_pending_writeoff,
        read_pending_writeoff,
        write_pending_writeoff,
    )

    root = runner.project_root
    try:
        if redispatch_of is None:
            write_pending_writeoff(
                root,
                {
                    "run_id": run_id,
                    "reason": "coverage_gap",
                    # code-review item cac9cd942045：初轮 run 不是续审，
                    # attempts 从 0 起计（＝已执行续审轮数），MAX_RESUME
                    # 「最大续审轮次」名实一致、告警文案与事实对齐。
                    "attempts": 0,
                    "at": datetime.now(timezone.utc).isoformat(),
                    "gap": gap,
                    # 缺口分类与未派发批清单（add-review-early-exit-takeover
                    # 1.2）：早退为 early_exit，其余沿调用方归类（429 风暴/
                    # other）；write_pending_writeoff 对 payload 原样透传。
                    "gap_kind": gap_kind,
                    "undispatched_batches": list(undispatched_batches or []),
                },
            )
            return
        anchor = read_pending_writeoff(root) or {}
        if (
            str(anchor.get("run_id") or "") != str(redispatch_of)
            or anchor.get("reason") != "coverage_gap"
        ):
            # 异 run 陈旧锚 / 非 coverage_gap 锚：不得抑制本轮降格（幂等只按
            # 同 run id 判定），也不得改指锚（链根不变量）。
            return
        try:
            # 缺省/坏值兜底对齐首写口径 0（进入本分支的锚由首写保证带
            # attempts，防御默认仅对历史残锚/损坏锚生效）。
            attempts = int(anchor.get("attempts", 0))
        except (TypeError, ValueError):
            attempts = 0
        attempts += 1
        if attempts >= CODE_REVIEW_COVERAGE_GAP_MAX_RESUME:
            clear_pending_writeoff(root)
            _emit_review_coverage_gap_unresolved_alert(
                runner, anchor_run=str(redispatch_of), attempts=attempts
            )
            _log_review_warning(
                getattr(runner, "logger", None),
                f"覆盖缺口连续 {attempts} 轮续审未收敛，已清锚停止自动续审"
                f"（锚 run {redispatch_of}）",
            )
            return
        anchor["attempts"] = attempts
        anchor["at"] = datetime.now(timezone.utc).isoformat()
        anchor["gap"] = gap
        # 缺口分类与未派发批清单随续审轮收尾刷新（本链最新判定为准）；
        # 旧锚缺键时补写，既有键不动。
        anchor["gap_kind"] = gap_kind
        anchor["undispatched_batches"] = list(undispatched_batches or [])
        write_pending_writeoff(root, anchor)
    except Exception as e:  # noqa: BLE001 — 写锚失败不改变降格/告警
        _log_review_warning(
            getattr(runner, "logger", None),
            f"coverage_gap 锚维护失败（run {run_id}）: {e}",
        )


def _reconcile_review_batch_plan(project_root, run_id: str, logger) -> "list[str]":
    """收尾读取批次计划并与「分片+主产物」实际覆盖对账（task 1.3）。

    计划文件 ``.fenix/code-review/plan-<run_id>.json`` 为数组
    ``[{batch: "b<N>", files: [...]}, ...]``（agent 派发批次前声明）。某批的
    文件在聚合产物覆盖集合中**零命中** → 记「计划缺批」，落 WARNING 并返回
    清单（调用方并入覆盖缺口告警正文）。计划缺失/损坏只留痕「无计划可对账」，
    不阻塞收尾；本对账 MUST NOT 改变既有 success/partial 终态判定。
    """
    from core.code_review import code_review_dir, covered_files as _cr_covered

    path = code_review_dir(project_root) / f"plan-{run_id}.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _log_review_warning(
            logger, f"批次计划缺失（run {run_id}）：无计划可对账（不阻塞收尾）"
        )
        return []
    except (OSError, ValueError) as e:
        # ValueError 口径（code-review item dfbac522bb7d，对齐
        # _read_admin_disposition 的 b1501667b176 先例）：UnicodeDecodeError 属
        # ValueError 系——计划文件由审查 agent 写入、编码不可约束，含无效
        # UTF-8 字节时 read_text 直接抛出，不扩口会顶穿「计划损坏只留痕、
        # 不阻塞收尾」承诺（两处调用点均无 try 保护）。
        _log_review_warning(
            logger,
            f"批次计划读取失败（run {run_id}）：无计划可对账（不阻塞收尾）: {e}",
        )
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError) as e:
        # UnicodeDecodeError 死分支已删（code-review item dfbac522bb7d）：raw
        # 此时已是 str，json.loads 不可能抛它；编码损坏已在上方 read_text 的
        # (OSError, ValueError) 收口处拦截。RecursionError 口径（code-review
        # item 430e09ae7421，对齐 _read_arbiter_report 既有口径）：JSONDecode
        # Error 拦不住 RuntimeError 系的超深嵌套穿透，计划文件由审查 agent 写
        # 入、嵌套深度不可约束，两处调用点均无 try 保护，不扩口会顶穿「计划
        # 损坏只留痕、不阻塞收尾」承诺。
        _log_review_warning(
            logger,
            f"批次计划损坏（run {run_id}）：无计划可对账（不阻塞收尾）: {e}",
        )
        return []
    if not isinstance(data, list):
        _log_review_warning(
            logger, f"批次计划形态非法（run {run_id}）：无计划可对账（不阻塞收尾）"
        )
        return []
    try:
        covered = _cr_covered(project_root, run_id)
    except Exception as e:  # noqa: BLE001 — 覆盖读取失败放弃对账（只留痕）
        _log_review_warning(
            logger, f"批次计划对账覆盖读取失败（run {run_id}）: {e}"
        )
        # code-review item 7ce4119355e8：覆盖集合读不出时不得以空集继续
        # 对账——空集会让每个声明了文件清单的批次都命中「缺批」，把与事实
        # 不符的「零结果行」断言写进 WARNING 与覆盖缺口告警正文，误导排查
        # 方向。与「计划缺失/损坏只留痕、不阻塞收尾」同款降级：WARNING 已
        # 留痕，直接放弃本轮对账返回空清单（调用方对空清单不拼缺批文案）。
        return []
    missing: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        batch = str(item.get("batch") or "").strip()
        files_raw = item.get("files")
        if not batch or not isinstance(files_raw, list):
            continue
        files = {str(f) for f in files_raw if isinstance(f, str) and f}
        if not files:
            continue
        # 「实际零结果行」以批内文件在聚合覆盖集合的命中为判据：分片与主产物
        # 合计对该批零结果才记缺批；全自审批次写主产物同样算已覆盖。
        if not (files & covered):
            missing.append(batch)
    if missing:
        _log_review_warning(
            logger,
            f"批次计划对账：计划缺批 {', '.join(missing)}（run {run_id}）"
            f"——这些批次在分片+主产物中零结果行",
        )
    return missing


def _cleanup_recent_titles(runner, run_id: str, titles_file) -> None:
    """删除已报标题对照文件（narrow-review-fix-loop 收尾清理，失败只留痕）。

    success 与 error 任一终态收尾均须删除（对照文件是 run 专属临时件，
    残留只累积垃圾）；删除失败只 WARNING，不改 run 终态。``titles_file``
    为 None（未生成/生成降级）时零动作。
    """
    if titles_file is None:
        return
    try:
        Path(str(titles_file)).unlink(missing_ok=True)
    except OSError as e:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            try:
                _log.warning(
                    "code-review",
                    f"已报标题对照文件删除失败（run {run_id}）: {e}",
                )
            except Exception:  # noqa: BLE001 — 留痕失败不影响收尾
                pass


def _salvage_upsert_and_writeoff_anchor(
    runner,
    *,
    run_id: str,
    review_kind: str,
    findings: list,
    anchor_reason: str,
    anchor_fail_label: str,
) -> "tuple[int, int]":
    """抢救落账共用核心：重试落账 + 部分覆盖时按 reason 写 pending-writeoff 锚。

    run_code_review 三处抢救段（读取失败折算 read_failure_salvage、落账异常
    重试 upsert_failure_salvage、error 收场 error_salvage）的「upsert → 按
    reason 写锚 → 写锚失败 WARNING 留痕」结构逐段同构，收敛于此防锚 payload
    字段三处单边漂移（同文件 _writeoff_coverage_guard 收敛先例，code-review
    item 02db3f352fbb）；reason 经 ``anchor_reason`` 透传区分落锚来源，写锚
    失败文案前缀经 ``anchor_fail_label`` 透传（日志逐字不变）。

    锚只承载「有部分覆盖待核销」观测事实（供完成日志标注与核销清除联动、
    外部排查「上次抢救了多少」），不参与核销解锁判定（解锁由全仓收尾的覆盖
    完整性守卫把关）。红线与既有抢救一致：本助手不核销、不激活 code-fix
    检查点、不触碰 run_ok。落账异常原样上抛由调用方既有 except 收口（不改
    变失败终态）；写锚失败只 WARNING 留痕。返回 (inserted, updated,
    skipped_admission, merged_similar, recurrence_opened)——前三者透传自
    narrow-review-fix-loop（抢救落账与主路径同一准入门，丢弃/相似合并计数
    随抢救路径出账，供 ingest-stats 与 run_metrics 汇总）；末位
    recurrence_opened 透传自 fix-review-writeoff-chain-and-terminal-dedup
    2.2（终态相似命中新建的复发条目数，inserted 的子集，随 ingest-stats
    出账）。
    """
    stats = upsert_findings(
        runner.project_root,
        findings,
        review_id=run_id,
        review_kind=review_kind,
    )
    inserted = stats.get("inserted", 0)
    updated = stats.get("updated", 0)
    skipped_admission = stats.get("skipped_admission", 0)
    merged_similar = stats.get("merged_similar", 0)
    recurrence_opened = stats.get("recurrence_opened", 0)
    try:
        from core.code_review import write_ingest_stats, ledger_admission_config

        write_ingest_stats(
            runner.project_root,
            {
                "run_id": run_id,
                "at": datetime.now(timezone.utc).isoformat(),
                "policy": ledger_admission_config(runner.project_root),
                "inserted": inserted,
                "updated": updated,
                "merged_similar": merged_similar,
                "skipped_admission": skipped_admission,
                "recurrence_opened": recurrence_opened,
            },
        )
    except Exception as _stats_e:  # noqa: BLE001 — 统计落盘失败只留痕
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "code-review",
                f"抢救落账 ingest-stats 写入失败（run {run_id}）: {_stats_e}",
            )
    if inserted or updated:
        try:
            from core.code_review import write_pending_writeoff

            write_pending_writeoff(
                runner.project_root,
                {
                    "run_id": run_id,
                    "inserted": inserted,
                    "updated": updated,
                    "at": datetime.now(timezone.utc).isoformat(),
                    "reason": anchor_reason,
                },
            )
        except Exception as _anchor_e:  # noqa: BLE001 — 写锚失败不改变失败终态
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "code-review",
                    f"{anchor_fail_label}（run {run_id}）: {_anchor_e}",
                )
    return inserted, updated, skipped_admission, merged_similar, recurrence_opened


def _chain_ancestor_findings(runner, *, run_id: str, chain_root: str) -> list:
    """核销观测集的祖先产物发现并集（fix-review-writeoff-chain-and-terminal-dedup 1.2）。

    以链根为入参展开 ``redispatch_chain_run_ids``（自入参 run 向后代展开、
    先根后链；``redispatch_of`` 恒指向链根，与覆盖门
    ``cumulative_covered_files`` 同款入参——以续审 run 自身 id 入参在扁平链
    下只返回本 run、取不到祖先），祖先集 = 链上除本 run 外全部 run（含链根
    与同链兄弟重派 run）。对每个祖先 run 经 ``read_review_out_rows`` 取结果
    行的 ``findings`` 逐条展开（行内 findings 非列表跳过；finding 层
    ``file`` 缺省取行级 file 兜底，与聚合读侧 ``_read_code_review_out`` 同
    口径）。产物缺失 / 损坏（含读取失败与零有效行）按空集并入并 WARNING
    留痕——观测集少一并集只是核销变保守（少核销由下一轮全仓 run 兜底），
    不 BLOCK 收尾。返回发现 dict 列表（与调用方本 run findings 同形态，
    供下游同一指纹现算与 1:1 去重消费）。
    """
    from core.code_review import read_review_out_rows, redispatch_chain_run_ids

    _log = getattr(runner, "logger", None)

    def _on_error(src, exc) -> None:
        if _log is not None:
            _log.warning(
                "code-review",
                f"核销观测集祖先产物读取失败按空集并入（run {run_id}）: "
                f"{src.name} ({exc})",
            )

    merged: list = []
    for rid in redispatch_chain_run_ids(runner.project_root, chain_root):
        if rid == run_id:
            # 本 run 的产物行由调用方 findings 直接入观测集，此处只收祖先
            continue
        rows = read_review_out_rows(runner.project_root, rid, on_error=_on_error)
        if not rows:
            # 缺失（run 早夭零分片）/损坏（行均不可解析）按空集并入观测集
            # 并留痕：12-19 事故的双保险之一（观测集跨链累计）在产物缺失时
            # 会失真，保护带兜底（design D1），但失真本身必须可见可排查。
            if _log is not None:
                _log.warning(
                    "code-review",
                    f"核销观测集祖先 run {rid} 产物行缺失或损坏，按空集并入"
                    f"（run {run_id}）——保护带兜底本链新入账条目",
                )
            continue
        for row in rows:
            findings_rows = row.get("findings")
            if not isinstance(findings_rows, list):
                # 单文件无结果行：不贡献观测（与聚合读侧同口径，不计错）
                continue
            row_file = str(row.get("file") or "")
            for finding in findings_rows:
                if not isinstance(finding, dict):
                    continue
                item = dict(finding)
                item.setdefault("file", row_file)
                if item.get("file"):
                    merged.append(item)
    return merged


def _chain_root_protect_after(runner, *, run_id: str, chain_root: str):
    """链内新入账保护带锚：链根 run manifest 的 ``requested_at``（1.3）。

    ``redispatch_of`` 恒指向链根，直接读链根 manifest 元数据（与覆盖门同
    源的审计载体）；``requested_at`` 是确定性锚，语义即「本链开始之后入账
    的条目」（design D2，不引入宽度时间窗）。manifest 缺失 / 损坏 / 无
    ``requested_at`` 字段（旧版本 manifest / 空占位）时返回 None 并 WARNING
    留痕——不传保护带，核销退化为仅观测集跨链累计（另一保险仍在位）。
    """
    from core.code_review import read_manifest_meta

    _log = getattr(runner, "logger", None)
    meta = read_manifest_meta(runner.project_root, chain_root)
    requested_at = meta.get("requested_at")
    if not isinstance(requested_at, str) or not requested_at:
        if _log is not None:
            _log.warning(
                "code-review",
                f"链根 run {chain_root} manifest 缺失或无 requested_at，"
                f"本续审 run {run_id} 不设链内新入账保护带（核销仅按观测集"
                f"跨链累计把关）",
            )
        return None
    return requested_at


# ── 周期性代码审查 run（add-code-review-agent-and-quality-tab）──────


# 风暴标记解析（evo-code-review-subagent-429-throttle 2.1）：完成统计行末
# `[review_429_storm=true; failed_shards=<n>]` 的唯一识别形态。标记由
# code-review.md 429 处置条款定义为 run 主体唯一的额外输出通道，格式固定；
# 正则容忍分号/等号邻侧空白漂移（LLM 手写文本），不放宽 storm 值字面量
# （契约只定义 `true`——出现其它值视为未标记，缺省口径优先，不产生假阳性）。
_REVIEW_429_STORM_MARKER_RE = re.compile(
    r"review_429_storm\s*=\s*true\s*;\s*failed_shards\s*=\s*(\d+)",
)


def _parse_review_429_storm_marker(text: str) -> "tuple[bool, int]":
    """解析终态 result 文本中完成统计行末的风暴标记（task 2.1）。

    返回 ``(review_429_storm, failed_shards)``：命中标记 → ``(True, n)``
    （n 为死亡分片数，负值不可能由 ``\\d+`` 产出）；无标记/空文本/解析
    失败 → ``(False, 0)`` 缺省——run 主体漏报时保持缺省，降级为「无风暴
    告警」，不产生假阳性（design 决策 2）。
    """
    if not text:
        return False, 0
    match = _REVIEW_429_STORM_MARKER_RE.search(text)
    if match is None:
        return False, 0
    try:
        return True, max(0, int(match.group(1)))
    except ValueError:  # noqa: BLE001 — \d+ 不可能失败，防御性兜底保持缺省
        return False, 0


def run_code_review(
    runner,
    manifest: list,
    review_kind: str,
    window_start: datetime | None = None,
    scope: str = "window",
    redispatch_of: str | None = None,
    redispatch_reason: str | None = None,
    resume_run_id: str | None = None,
    takeover_plan_path: str | None = None,
) -> CodeReviewResult:
    """唤起代码审查 run（code-review agent，design D1/D4）。

    与 self_review/evolution 同形态：运维角色，直接在 main 树（project_root）
    操作，**不创建 worktree**。特性：
    - run_id 前缀 ``code-review-<epoch>``：独立前缀，不占 spec 维度预算、
      不计入每日 agent run 计数（不走 _execute_agent）；
    - 派发前框架侧把 manifest（待审文件清单，进度 total 权威来源）落盘为
      ``.fenix/code-review/manifest-<run_id>.json``，并注入 prompt；
    - agent 逐文件审查、每审完一个文件向 ``.fenix/code-review/out-<run_id>
      .jsonl`` 追加一行（增量落盘，进度 done 来源）；
    - run 结束读增量产物并 ``upsert_findings`` 入台账；全仓收集（
      ``manual_full``，或 evo-add-review-night-defer-snapshot-writeoff 3.2
      放宽的全仓 scheduled＝window_start None）收尾再 ``resolve_snapshot``
      全仓核销（D5 只增不核销的例外；解锁仍由覆盖完整性守卫把关）；error
      收场抢救落账则写 pending-writeoff 锚（部分覆盖待核销现场）；
    - token 归账到独立类目 ``.fenix/cost/code_review_tokens.json``
      （MUST NOT 走 _accumulate_token_usage——审查 run 无 spec 维度）；
    - 模型解析链：agents.models.code-review 分配优先 → 回退
      agents.models.self-review → 回退 agents.models.administrator →
      再回退 _get_admin_model → 默认网关。
    - 超时走 agents.run_timeout_seconds 全局默认（_run_agent 内生效）；
    - 429 打死 run 的自动重派（add-code-review-concurrency-and-429-resilience
      D4）：终态归因为 429 限流时经 ``_ratelimit_redispatch_on_terminal``
      登记 ``ratelimit_redispatch`` 意图（provider 限流冷却 + run jsonl 标注），
      意图随结果信封上交消费侧（admin_monitor._worker）延迟重投递；重派时
      消费侧以原 manifest 复调本函数（``redispatch_of`` 标注原 run），
      幂等保障既有：聚合读侧按 file 去重 + 提示词「不重审」纪律。

    Args:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1）。
        manifest: 待审文件清单（相对路径列表，框架侧先行算出）。
        review_kind: scheduled / manual_full / manual_window。
        window_start: 审查窗口起点（scheduled/manual_window 注入；
            manual_full 为 None=全仓）。
        scope: full / window（写进 manifest 供审计）。
        redispatch_of: 非 None 表示本 run 是重派（值为原 run_id）——429 限流
            重派、writeoff 锚续审、stall 升级重派共用该形参（收尾覆盖守卫按
            链式累计覆盖判定），manifest JSON 与 run jsonl 均标注重派缘由
            （取证可见）。
        redispatch_reason: run jsonl 重派注记的 reason 字面（evo-drain-
            inflight-run-protection 3.2）。缺省 None → "429 ratelimit"（既有
            429/stall/empty 重派路径行为不变，真实原因为 429 的车道自身登记
            runner.py:5230/5253 不在改动面）；writeoff 锚驱动的续审调用方
            （admin_monitor 每日锚路径与周期锚扫描）传 "writeoff_resume"，
            与续审检索对账键一致。
        resume_run_id: 预申领的 run id（add-review-early-exit-takeover 3.2）。
            即时接管派发前 admin_monitor 先申领 id 并据此预写接管计划
            ``plan-<resume_run_id>.json``，本 run 复用该 id（缺省 None 走
            既有 ``_unique_code_review_run_id`` 申领；占位 manifest 由申领
            落盘、下方完整 manifest 原地覆盖，申领语义不变）。
        takeover_plan_path: 早退接管的预写计划路径（绝对路径，3.2/3.3）。
            非 None 时随 run jsonl 重派注记落 ``takeover_plan_path`` 字段
            （取证可见），并经 prompt detail 注入 ``{takeover_plan_path}``
            驱动「续审接管」条款渲染；缺省 None 注记不带该字段、条款不渲染
            （prompt 与改动前逐字节一致）。
    """
    run_id = resume_run_id or runner._unique_code_review_run_id()
    # 富指标行墙钟计时起点（evo-add-run-metrics-lane-baseline 1.3）
    _started = time.monotonic()
    mpath = runner.project_root / ".fenix" / "code-review" / f"manifest-{run_id}.json"
    opath = runner.project_root / ".fenix" / "code-review" / f"out-{run_id}.jsonl"
    # 申领占位收尾清理（对齐 run_regression item e6a103d93b91 的 finally 形态）：
    # _unique_code_review_run_id 以 O_CREAT|O_EXCL 先落 ``{}`` 空占位，本 run
    # 真正进入执行链（_run_agent）前的任何早退/异常路径（manifest 落盘失败、
    # _build_prompt 失败、模型链 provider 配置缺键 KeyError 等原不在任何 try
    # 保护内）都必须清掉占位后再上抛/折算失败信封，否则空占位永久残留
    # .fenix/code-review/ 累积垃圾。组装完成置位后 finally 不再触碰（占位已被
    # 完整 manifest 覆盖，成为本 run 的合法审计载体）；missing_ok 容忍本就未
    # 落盘的失败路径。
    _manifest_settled = False
    # 已报标题对照文件（narrow-review-fix-loop）：占位 None——早退路径的
    # finally 清理须可判定「未生成即零动作」，与 manifest 占位清理同款纪律。
    _titles_file = None
    try:
        try:
            mpath.parent.mkdir(parents=True, exist_ok=True)
            mpath.write_text(
                json.dumps(
                    {
                        "run_id": run_id,
                        "scope": scope,
                        "review_kind": review_kind,
                        "window_start": window_start.isoformat() if window_start else None,
                        # 429 限流重派标注（add-code-review-concurrency-and-429-
                        # resilience D4）：非 None 时本 run 是原 run 的重派，取证可见
                        "redispatch_of": redispatch_of,
                        "files": [str(f) for f in manifest],
                        "requested_at": datetime.now(timezone.utc).isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError as e:
            return CodeReviewResult(run_id=run_id, success=False, error=f"manifest 落盘失败: {e}")

        # 重派缘由运行留痕（task 5.2「运行记录可见重派缘由字段」）：重派 run 启动
        # 即向自身 jsonl 标注 redispatch_of（写失败仅丢留痕不阻断）。reason 按
        # redispatch_reason 传入字面（缺省 429 ratelimit；writeoff 锚续审为
        # writeoff_resume，evo-drain-inflight-run-protection 3.2）。
        if redispatch_of:
            try:
                _redispatch_note = {
                    "type": "ratelimit_redispatch",
                    "run_id": run_id,
                    "spec": "code-review",
                    "redispatch_of": redispatch_of,
                    "reason": redispatch_reason or "429 ratelimit",
                }
                # 早退接管计划路径随注记落盘（add-review-early-exit-takeover
                # 3.2）：绝对路径，供夜间复盘对账「续审是否接管了主 run 计划」。
                if takeover_plan_path:
                    _redispatch_note["takeover_plan_path"] = str(
                        takeover_plan_path)
                append_run_line(
                    runner.project_root / ".fenix" / "runs" / f"{run_id}.jsonl",
                    _redispatch_note,
                )
            except OSError:
                pass

        # 兜底文案按 review_kind 区分（item f3c1479e76a6）：evo-add-review-
        # night-defer-snapshot-writeoff 3.2 放宽后 scheduled+window_start=None
        # 全仓档是合法组合（下方核销资格门同口径），不再一律标 manual_full，
        # 与 manifest 记录的 review_kind 保持一致。
        review_window = (
            f"[{window_start.isoformat()}, now]" if window_start else f"（全仓，{review_kind}）"
        )
        # 全仓审查并发（add-code-review-concurrency-and-429-resilience）：双通道
        # 注入①提示词侧子代理扇出上限（{repo_concurrency}），②scan 命令
        # --concurrency 由提示词模板同键承载。
        # 入口守卫（code-review item 8e4f8ceecd15，对齐同文件五车道先例
        # run_administrator 57466f94f597 / run_arbiter 2631620c91b8 /
        # run_self_review / run_regression 836da131fb71 / run_impl_ocr）：
        # 本组装段 try 只有 finally 无 except，core.config 模块损坏/装配成环
        # 时 ImportError 若不在此折算会穿透 run_code_review，调用方
        # admin_monitor._worker 拿到裸异常而非 CodeReviewResult 失败信封，
        # 车道终态富指标行与重派意图上交路径被整体跳过。失败折算失败信封
        # 返回；此刻 _manifest_settled 尚未置位，既有 finally 统一清理占位。
        try:
            from core.config import ConfigLoader as _CLRepoConc

            _repo_concurrency = _CLRepoConc.get_repo_code_review_concurrency(
                getattr(runner, "config", {}) or {}
            )
        except Exception as e:
            error = (
                "code-review 车道组装段模块 import/并发配置读取失败"
                f"（core.config）: {type(e).__name__}: {e}"
            )
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "code-review",
                    f"code-review 组装段 import 失败，折算失败信封返回: {error}",
                )
            return CodeReviewResult(run_id=run_id, success=False, error=error)
        # 跨 run 429 记忆折减（evo-add-code-review-429-fanout-throttle 2.1）：
        # 上一轮同车道归档 run 存在 429 终态子代理死亡时，本轮注入上限折减至
        # 1。扫描缺失/异常按原配置值放行（fail-open，不阻塞派发）。
        try:
            _prior_ratelimit_deaths = _prior_code_review_ratelimit_deaths(
                runner.project_root, run_id
            )
        except Exception:  # noqa: BLE001 — 记忆扫描失败按无记录放行
            _prior_ratelimit_deaths = []
        if _prior_ratelimit_deaths:
            _repo_concurrency = 1
            _log = getattr(runner, "logger", None)
            if _log is not None:
                try:
                    _log.warning(
                        "code-review",
                        f"429 记忆折减: run={run_id} 上一轮归档 run 存在 "
                        f"{len(_prior_ratelimit_deaths)} 条 429 终态子代理死亡，"
                        f"本次扇出上限折减至 1",
                    )
                except Exception:  # noqa: BLE001 — 日志失败不影响派发
                    pass

        # 已报标题对照文件（narrow-review-fix-loop）：派发前从台账生成
        # `.fenix/code-review/recent-titles-{run_id}.json`（每文件近 30 天
        # 最多 20 条已入账标题，含 alias_titles），主 prompt 只引路径并要求
        # 上报前按文件查（design D4：全量内联可达数百 KB，改走独立文件）。
        # 生成失败降级为空对照文件并 WARNING、不阻断派发。
        try:
            from core.code_review import build_recent_titles as _cr_build_titles

            _recent_titles = _cr_build_titles(runner.project_root)
        except Exception as _titles_e:  # noqa: BLE001 — 生成失败降级空文件
            _recent_titles = {}
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "code-review",
                    f"已报标题对照生成失败，降级空文件（run {run_id}）: {_titles_e}",
                )
        try:
            from core.code_review import recent_titles_path as _cr_titles_path

            _titles_file = _cr_titles_path(runner.project_root, run_id)
            _titles_file.parent.mkdir(parents=True, exist_ok=True)
            _tmp_titles = _titles_file.with_name(f".{_titles_file.name}.tmp")
            _tmp_titles.write_text(
                json.dumps(_recent_titles, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(str(_tmp_titles), str(_titles_file))
        except OSError as _titles_e:
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "code-review",
                    f"已报标题对照文件写入失败，降级空对照（run {run_id}）: {_titles_e}",
                )
            _titles_file = None

        prompt = runner._build_prompt(
            run_id,
            "code-review",
            detail={
                "manifest": [str(f) for f in manifest],
                "review_window": review_window,
                "out_path": str(opath),
                "repo_concurrency": _repo_concurrency,
                # 已报标题对照路径（narrow-review-fix-loop）：prompt_builder
                # 单趟填充 {recent_titles_path}；生成失败时为 None（占位符
                # 回退缺省路径，派发不阻断）。
                "recent_titles_path": (
                    str(_titles_file) if _titles_file is not None else None
                ),
                # 重启排水批边界自检（evo-drain-inflight-run-protection 2.1）：
                # 旗标路径经单源 helper 传入，prompt_builder 据此注入批边界
                # 自检段（旗标置位判定在 agent 侧每批边界执行；本派发时点
                # 旗标恒不存在，注入与否以 detail 键为准）。
                "checkpoint_flag_path": str(
                    restart_checkpoint_flag_path(runner.project_root, run_id)
                ),
                # 早退接管计划路径（add-review-early-exit-takeover 3.3）：
                # prompt_builder 单趟填充 {takeover_plan_path}，非空时渲染
                # 「续审接管」条款；None 时按空串处理（整段不渲染）。
                "takeover_plan_path": takeover_plan_path,
            },
        )

        # 模型解析链：agents.models.code-review > self-review > administrator >
        # _get_admin_model → 默认网关（design D1 模型链回退）
        # 同构车道评估（add-evolution-subagent-wait-ceiling 1.2，2026-10-05）：
        # 本车道**不注入** CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS。证据：模板
        # agents/code-review.md 审查路径明确「manifest 大时可派子代理并行审查」，
        # 属「派子代理等汇总」型，但已有两道兜底把暴露面挡住——①「禁 async 等
        # 待收工」守卫（违反 = run 判失败）要求派发后轮询分片文件推进、
        # MUST NOT 以等待通知为由结束 turn，turn 不结束则 CLI 的 600 秒后台
        # 等待上限不会被触达；②「谁审谁写、审完即写」分片直写纪律保证子代理
        # 半成品也已落盘可消费。若守卫失效，注入等待上限归零反而会让 run 永不
        # 主动退出、烧满 run_timeout（D1 权衡），故维持现状不改行为（D2）。
        # add-maintenance-lane-provider-failover 3.4：路由 + env + marker +
        # 单次 _run_agent 段收敛进候选环薄封装（role 链全量解析，切换类失败
        # 换下一候选；helper 重抛异常保留 api_error_status/result_text/
        # stderr_lines 属性供 429 重派归因）。
        provider_name = None
        model_override = None
        _manifest_settled = True
    finally:
        if not _manifest_settled:
            try:
                mpath.unlink(missing_ok=True)
            except OSError:
                pass  # 清理失败不吞组装期原始异常（对齐 run_regression/run_code_fix 降级语义）
            # 已报标题对照清理（narrow-review-fix-loop）：组装段早退（prompt
            # 组装失败等）时一并删除，删除失败只留痕。
            _cleanup_recent_titles(runner, run_id, _titles_file)

    claude_error = ""  # CLI 原始错误文本（429 终态归因以它为准，见 catch 处）
    # evo-add-code-review-ratelimit-resume 1.2：result 事件富归因（api_error_status
    # /result 文本，runner 非零退出分支挂异常）随原始错误留存——except 块结束
    # 异常绑定即删，后续意图登记只能读这里存的值。
    claude_api_error_status = None
    claude_result_text = ""
    # 候选环链信息（add-maintenance-lane-provider-failover R6：429 终局重派
    # 意图携带链长与失败候选；环未介入（空链单发）时 None → 意图省略该键）
    claude_chain_len = None
    claude_failed_candidates = None
    turns = 0  # _run_agent 抛出路径无 turns（evo-add-run-metrics-lane-baseline 1.3）
    # evo-add-api-stall-disposition-closeout 1.1：抛出路径 stall stats 零样本
    # 语义预置（与上方 turns=0 同款，防 except 收尾路径 NameError）。
    _stall_latency = None
    try:
        # 候选环单源入口（add-maintenance-lane-provider-failover 3.4）
        output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
            runner,
            run_id=run_id,
            roles=["code-review", "self-review", "administrator"],
            prompt=prompt,
            cwd=runner.project_root,
            fallback_model=runner._get_admin_model(),
            spec_name="code-review",
            agent_type="code-review",
            # 轮次不设限（用户 2026-09-23）：全库审查 manifest 大（240 文件级）、
            # 子代理编排轮次消耗快，800+扩展(2×25%)=1200 实测不够用且死前
            # inserted=0（09-23 manual_full 事故）。_run_agent 对 None 跳过
            # 强制块（`if max_turns and ...`），失控兜底由超时+liveness 承担。
            max_turns=None,
        )
        run_ok = True
        error = ""
    except Exception as e:
        output = ""
        run_ok = False
        error = str(e)
        # 失败收尾样板（provider 回填/信号死法标签/usage 置空）收编进共用
        # 助手 _lane_run_failure_epilogue（item 46483f496847），并补接信号
        # 死法闭集标签（item 5e04c6ed0aeb，对齐其余维护车道——daemon 关停/
        # 信号击杀时失败 error 同带闭集标签并计入 spec 维度信号冷却）；spec
        # 键与 _run_agent spec_name 同名空间。provider 回填同时供 429 重派
        # 意图取最后尝试候选（R5/R6）。本车道失败留痕走收尾 metrics/重派
        # 意图通道，except 内不落 WARNING（与既有行为一致）。
        error, provider_name, usage_info = _lane_run_failure_epilogue(
            runner, run_id, "code-review", e, error, provider_name)
        # 429 终态归因原文本单独留存（后续产物硬门/抢救可能改写 error 文案，
        # 限流分类 MUST 以 CLI 原始错误为准，add-code-review-concurrency-and-
        # 429-resilience D4）
        claude_error = str(e)
        # evo-add-code-review-ratelimit-resume 1.2：result 事件富归因一并留存
        # （文本分类未命中时意图登记以此回退判 429，对齐 exc.api_timeout 先例）。
        claude_api_error_status = getattr(e, "api_error_status", None)
        claude_result_text = getattr(e, "result_text", "")
        # 链耗尽聚合异常 / 非切换原样上抛异常均挂链信息（候选环 additive）
        claude_chain_len = getattr(e, "chain_len", None)
        claude_failed_candidates = getattr(e, "failed_candidates", None)
    finally:
        # dsh 会话归档投递（fix-dsh-tidy-maintenance-lane-hooks 知识结论：
        # 终态投递类挂接必须枚举全部执行面——本直调车道不经 _execute_agent
        # 终态外口，此前漏挂，dsh harness 下 run 终态后登记永不消费、会话
        # 永漏归档。对齐 run_administrator/run_arbiter 主 run try finally
        # 先例：getattr 判空防测试替身缺方法；登记无键时内部静默零动作，
        # 异常内部 fail-open 不外冒，不影响终态收尾）。
        _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
        if _tidy is not None:
            _tidy(run_id)
        # 已报标题对照文件收尾清理（narrow-review-fix-loop）：success 与
        # error 任一终态均删除，删除失败只 WARNING（helper 内部吞并）。
        _cleanup_recent_titles(runner, run_id, _titles_file)

    # ── 重启 checkpoint 旗标响应检测（evo-drain-inflight-run-protection 2.1）──
    # run 在飞期间 broadcast_restart_checkpoint 落位的旗标在本收尾时点仍在盘上
    # （广播侧陈旧回收只在下一次广播时清理非在飞 run 的旗标，本 run 收尾时
    # 尚在注册表，读到的即本 run 在飞期间的置位现场）。置位 = 排水窗已开、
    # agent 被指令单批收尾退出（prompt 注入批边界自检；软约束——agent 不读
    # 旗标跑满清单时旗标同样在册，此时覆盖完整、下方锁定分支不可达，无副作用）。
    # 旗标在册 + success 收场 + 覆盖守卫锁定（部分覆盖）+ 非重派 → 下方收尾段
    # 显式写 writeoff-pending 锚，剩余清单进入锚即时续审链路（design §2 锚
    # 衔接约定：success 收场不落锚则剩余清单退回次日调度节拍）。error 收场的
    # 锚由既有抢救落账路径写（inserted/updated>0 时），不在此重复。
    _checkpoint_flag_present = bool(
        read_restart_checkpoint_flag(runner.project_root, run_id)
    )

    # ── 风暴标记解析回填（evo-code-review-subagent-429-throttle 2.1）──────
    # run 主体按 429 止损契约转自审时，完成统计行末携带
    # `[review_429_storm=true; failed_shards=<n>]` 标记（code-review.md
    # 429 处置条款唯一额外输出通道）。终态 result 文本取 claude_result_text
    # or output 并取（code-review item c44f05d8b37c）：_run_agent 异常路径
    # output 恒空、取 claude_result_text（与 ratelimit 归因的 result_text
    # 同源）；产物硬门拦截与读取失败折算两类失败 CLI 正常退出，output 持
    # 真实终态文本而 claude_result_text 恒为空串，单取 claude_result_text
    # 会把标记恒判缺省、信封与完成行丢失本轮风暴信号。
    # 软契约：漏报/解析失败一律保持缺省 False/0。
    # 解析时点前移至收尾对账之前（add-review-early-exit-takeover 1.2）：
    # 早退判定（计划缺批 ∧ 成功终态，排除 429 止损与排水旗标收场）在覆盖
    # 缺口锚写入点就要消费该标记，不能再等 result 构造前才解析——纯函数
    # 读取的两个输入（claude_result_text / output）此刻均已定型，前移不改
    # 任何判定结果。
    review_429_storm, failed_shards = _parse_review_429_storm_marker(
        claude_result_text or output
    )

    # token 归账到独立类目（不写 STATE，与自省同一约束）。经门面调用
    # （对齐 run_administrator/run_self_review 的 runner.<method> 形态）：
    # 直接调模块函数会绕过 __getattr__，实例属性打桩被静默忽略。
    runner._accumulate_code_review_tokens(run_id, usage_info)

    # ── 产物硬门（2026-09-19 原地修复：此前该车道**全链无任何产物门**）────
    # 事故取证：run exit 0（subtype=success）但 agent 从未写过 out-<run_id>.jsonl
    # （只写了自己切批的 batch_N.json），_read_code_review_out 对缺失文件 return []，
    # 落账走完 inserted=0/updated=0 后仍返回 success=True——空跑被当成功，
    # 用户看到的进度条闪一下就消失。对照同族的 spec-review 车道：
    # SpecReviewManager.dispatch_review 有 _check_agent_result_artifact 硬门。
    # 判据与归因文案见 core/agent_runner/result_gate.py 的同名门函数。
    gate_fail_face: dict | None = None
    if run_ok:
        # 详细版取 (文案, 失败面)（evo-review-empty-product-redispatch 1.2）：
        # 拦截面摘要（run id、manifest 计数、变体）进完成行与升级告警；工具面
        # 预检结果（runner._run_toolface 登记，.get 只读——收尾 metrics 消费时
        # 才摘除）一并并入，供止损判定区分「装配面真缺工具」与「agent 误判」。
        gate_err, gate_fail_face = _repo_code_review_gate_face(
            manifest, runner.project_root, run_id)
        if gate_err is not None:
            run_ok = False
            error = gate_err
            face = dict(gate_fail_face or {
                "run_id": run_id, "manifest_count": len(manifest),
                "variant": "unknown",
            })
            # code-review item f60e64e6c6c7 同型：getattr 缺省值仅在属性缺失
            # 时生效，_run_toolface 被打桩为 None 时 .get 抛 AttributeError；
            # 取值后判 dict 再读（与 _log_lane_run_metrics 收尾摘除同口径）。
            _toolface_reg = getattr(runner, "_run_toolface", None)
            tf = None
            if isinstance(_toolface_reg, dict):
                # 打桩 _normalize_run_id 抛错/签名不匹配不得从收尾段穿透
                # （code-review item 64f3f88b295e）：异常会顶掉失败信封，
                # 调用方 admin_monitor._worker 拿到异常而非 CodeReviewResult
                # 失败信封，丢失终态指标行与重派意图上交——登记键取值失败
                # 回落恒等 run_id（同分支 _run_toolface 取值后判型防御口径）。
                try:
                    _reg_key = getattr(
                        runner, "_normalize_run_id", lambda r: r)(run_id)
                except Exception:  # noqa: BLE001 — 键回落恒等，不改硬门失败终态
                    _reg_key = run_id
                tf = _toolface_reg.get(_reg_key)
            if isinstance(tf, dict):
                face["toolface"] = tf
            gate_fail_face = face
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.error(
                    "code-review",
                    f"产物硬门拦截: run={run_id} manifest={len(manifest)} — {gate_err}"
                    f"（失败面: variant={face.get('variant')}, "
                    f"sources_present={face.get('sources_present')}, "
                    f"shards={face.get('shards')}"
                    + (f", toolface={face['toolface'].get('probe')}"
                       if isinstance(face.get("toolface"), dict) else "")
                    + "）",
                )

    # 读取增量产物并落账（聚合口径：分片 + 主产物，add-code-review-sharded-out
    # 2.1；产物全缺失/解析失败 → success=False 带原因）
    inserted = updated = resolved = 0
    # 核销两计数分列（evo-code-review-snapshot-writeoff-integrity R3）：
    # snapshot_closed=快照核销（本轮未再观测，非修复成果）、fixed=合回修复
    # 核销（本车道恒 0 占位——合回核销计数由 code-fix 链按 mark_resolved
    # 真实命中自行累积）。resolved 保留为 snapshot_closed 的兼容别名。
    snapshot_closed = 0
    fixed = 0
    shards = 0
    # 台账准入门与相似合并计数（narrow-review-fix-loop）：随主路径或任一
    # 抢救路径落账取得，收尾写入 ingest-stats.json 与 run_metrics 行
    # （admission_skipped）。
    skipped_admission = 0
    merged_similar = 0
    # 复发新建计数（fix-review-writeoff-chain-and-terminal-dedup 2.2）：
    # 终态相似命中新建条目数，随主路径或任一抢救路径落账取得
    recurrence_opened = 0
    # 覆盖缺口执行层状态（evo-code-review-writeoff-coverage-enforcement 1.1）：
    # coverage_demoted 是独立标志，MUST NOT 就地改写 run_ok（run_ok 仍驱动
    # error 抢救分支、ratelimit/stall 重派意图登记与 code-fix 激活门）。收尾
    # 构造 result 时才降格 success，并挂 coverage_partial/coverage_gap。
    coverage_demoted = False
    coverage_gap = None
    plan_missing_batches: list = []
    # 审查早退判定（add-review-early-exit-takeover 1.2）：计划缺批 ∧ 执行
    # 成功终态（run_ok、无 429 止损标记、非排水旗标收场——error/超时收场
    # 本就折算 run_ok=False）。缺省 False，主链对账点（_reconcile_review_
    # batch_plan 之后）命中才置位；读取失败折算与 error 收场两条路径的
    # 对账不参与判定（run_ok 已为 False）。
    early_exit = False
    _flag_anchor_written = False
    if run_ok:
        try:
            from core.code_review import shard_paths as _cr_shard_paths

            shards = len(_cr_shard_paths(runner.project_root, run_id))
            findings = runner._read_code_review_out(runner.project_root, run_id)
        except Exception as e:
            # 宽口径与同函数落账段/抢救段对齐：产物读取链的非 OSError 异常
            # （聚合读侧行级处理等）同样折算失败信封，不向调用方穿透
            # （code-review item 6c04e4e5fbc9）。
            run_ok = False
            error = f"读取审查产物失败: {e}"
            findings = []
            # 本失败路径发生在 if run_ok 体内，下方的 error 收场抢救 else
            # 分支已不可达（code-review item 698a4d014ce4）——「中途死亡不
            # 等于零产出」的抢救意图对本路径同样适用，不补抢救则分片与终局
            # 消息中尚存的审查结论被整体放弃。先补终局消息结论行进主产物，
            # 再尽力重试一次聚合读侧落账（仍失败只留痕，不改失败终态；红线
            # 与既有抢救一致：不核销、不激活 code-fix 检查点，run_ok 仍 False）。
            try:
                _salvage_terminal_conclusion_rows(runner, run_id)
                findings = runner._read_code_review_out(runner.project_root, run_id)
                if findings:
                    # pending-writeoff 锚随共用抢救助手落（item d7b1c49a1e52
                    # 锚语义与「不核销/不激活检查点」红线收口于助手 docstring；
                    # reason=read_failure_salvage 区分落锚来源）。
                    (inserted, updated, skipped_admission, merged_similar,
                     recurrence_opened
                     ) = _salvage_upsert_and_writeoff_anchor(
                        runner,
                        run_id=run_id,
                        review_kind=review_kind,
                        findings=findings,
                        anchor_reason="read_failure_salvage",
                        anchor_fail_label="读取失败抢救 pending-writeoff 锚写入失败",
                    )
                    error = (
                        f"{error}；读取失败后抢救落账 inserted={inserted} "
                        f"updated={updated}（部分覆盖，未做全仓快照核销）"
                    )
            except Exception as _salv_e:  # noqa: BLE001 — 抢救失败不改原失败终态
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-review",
                        f"读取失败折算后抢救失败（run {run_id}）: {_salv_e}",
                    )
            # 批次计划收尾对账（code-review item 2457291c5053，补齐 1.3 对账
            # 执行面）：本「读取产物失败」折算路径发生在 if run_ok 体内，折算
            # 后既到不了下方 run_ok 主链的对账点、也不进外层 error 收场 else
            # 分支，「计划缺批/无计划可对账」观测在该失败形态下曾静默丢失。
            # 对账只留痕不改失败终态（helper 契约：MUST NOT 改变既有
            # success/partial 终态判定），实参与既有两处对账调用点逐字同形。
            plan_missing_batches = _reconcile_review_batch_plan(
                runner.project_root, run_id, getattr(runner, "logger", None)
            )
        # `_read_code_review_out` 所有返回路径都是 list（缺失文件返回 []），
        # 旧写法 `findings is not None` 是恒真判断（code-review item d315670fb35f），
        # 会误导读者以为存在 None 返回路径。直接判 run_ok。
        if run_ok:
            try:
                stats = upsert_findings(
                    runner.project_root,
                    findings,
                    review_id=run_id,
                    review_kind=review_kind,
                )
                inserted = stats.get("inserted", 0)
                updated = stats.get("updated", 0)
                # 准入/相似合并计数（narrow-review-fix-loop）：随落账取得，
                # 收尾统一写 ingest-stats.json 与 run_metrics 行。
                skipped_admission = stats.get("skipped_admission", 0)
                merged_similar = stats.get("merged_similar", 0)
                # 复发新建计数（fix-review-writeoff-chain-and-terminal-dedup
                # 2.2）：随落账取得，收尾统一写 ingest-stats.json。
                recurrence_opened = stats.get("recurrence_opened", 0)
                # 入账统计落盘（narrow-review-fix-loop）：覆盖写最近一轮现场
                # （flock 原子），读侧 read_progress.ingest_stats 透出。写失败
                # 只留痕，不改变落账结果。
                try:
                    from core.code_review import (
                        ledger_admission_config as _cr_admission_cfg,
                        write_ingest_stats as _cr_write_stats,
                    )

                    _cr_write_stats(
                        runner.project_root,
                        {
                            "run_id": run_id,
                            "at": datetime.now(timezone.utc).isoformat(),
                            "policy": _cr_admission_cfg(runner.project_root),
                            "inserted": inserted,
                            "updated": updated,
                            "merged_similar": merged_similar,
                            "skipped_admission": skipped_admission,
                            "recurrence_opened": recurrence_opened,
                        },
                    )
                except Exception as _stats_e:  # noqa: BLE001 — 统计落盘失败只留痕
                    _log = getattr(runner, "logger", None)
                    if _log is not None:
                        _log.warning(
                            "code-review",
                            f"ingest-stats 写入失败（run {run_id}）: {_stats_e}",
                        )
            except Exception as e:
                # 落账异常不应穿透；整轮视为失败带原因
                run_ok = False
                error = f"审查落账异常: {e}"
                # 落账异常路径抢救（code-review item ea213319b834，对齐上方
                # 读取失败折算路径 / error 收场抢救的「中途死亡不等于零产出」
                # 取向）：此刻 findings 已完整读入内存，框架侧落账断链不等于
                # 零产出——best-effort 重试一次落账（upsert_findings 按指纹
                # 去重，首跑半写行重试折为 updated，不产生重复行；仍失败只
                # 留痕不改失败终态），部分落账成功时按同形写 pending-writeoff
                # 锚（reason 区分落锚来源）。红线与既有抢救一致：不核销、不
                # 激活 code-fix 检查点（快照核销分支与检查点门均以 run_ok 为
                # 门，run_ok 仍 False）。批次计划对账无须另补——本 except 返回
                # 后控制流继续落入同块内下方 _reconcile_review_batch_plan 调用
                # （不受 upsert 成败影响），与「error 收场同样留痕计划缺批」
                # 口径一致。
                if findings:
                    try:
                        # pending-writeoff 锚随共用抢救助手落（reason=
                        # upsert_failure_salvage 区分落锚来源）；重试失败只
                        # 留痕不改原失败终态（findings 为空时无可落账行，
                        # 不进本 try、零动作）。
                        (inserted, updated, skipped_admission, merged_similar,
                         recurrence_opened
                         ) = _salvage_upsert_and_writeoff_anchor(
                            runner,
                            run_id=run_id,
                            review_kind=review_kind,
                            findings=findings,
                            anchor_reason="upsert_failure_salvage",
                            anchor_fail_label="落账异常抢救 pending-writeoff 锚写入失败",
                        )
                        error = (
                            f"{error}；落账异常后重试落账 inserted={inserted} "
                            f"updated={updated}（部分覆盖，未做全仓快照核销）"
                        )
                    except Exception as _retry_e:  # noqa: BLE001 — 重试失败不改原失败终态
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "code-review",
                                f"落账异常后重试落账失败（run {run_id}）: {_retry_e}",
                            )
            # ── 批次计划声明收尾对账（evo-code-review-writeoff-coverage-
            # enforcement 1.3）────────────────────────────────────────
            # agent 派发批次前落 plan-<run_id>.json；收尾与「分片+主产物」
            # 实际覆盖对账，计划中存在但零结果行的批记「计划缺批」并并入
            # 覆盖缺口告警正文。计划缺失/损坏只留痕「无计划可对账」，不阻塞
            # 收尾；本对账 MUST NOT 改变既有 success/partial 终态判定。
            plan_missing_batches = _reconcile_review_batch_plan(
                runner.project_root, run_id, getattr(runner, "logger", None)
            )
            # ── 审查早退判定（add-review-early-exit-takeover 1.2）────────
            # 「计划缺批 ∧ 执行成功终态」的纯机械 conjunction（D1：不读
            # agent 回复文本，计划缺批是框架自算的确定性事实）。收场排除
            # 项：429 止损标记（风暴转自审，缺批归因限流而非主动收工）与
            # 排水旗标收场（单批收尾退出是框架指令，非 agent 早退）；error/
            # 超时收场已在 run_ok=False 中排除。命中只追加分类（result 字段
            # /锚 gap_kind/run_metrics 行），不改变既有 success/partial 终态
            # 判定；消费侧（admin_monitor worker）据此同迭代即时接管。
            early_exit = (
                bool(plan_missing_batches)
                and run_ok
                and not review_429_storm
                and not _checkpoint_flag_present
            )
            # ── 全仓快照核销资格门（evo-add-review-night-defer-snapshot-
            # writeoff 3.2 放宽）────────────────────────────────────────
            # 从「仅 manual_full」放宽为「manual_full 或全仓收集的 scheduled
            # （window_start=None）」：周期审查 scope=full 档同样全仓收集，
            # 核销资格却恒被 review_kind="scheduled" 挡住（admin_monitor 恒传
            # scheduled），过期 open 条目只能等人工 manual_full 逐条核销——
            # 近四轮成功完成行 resolved 全为 0 实证。放宽后解锁仍由既有
            # _writeoff_coverage_guard（累计覆盖 ⊇ 完整 manifest，下方两分支
            # 原样生效）+ observed 非空门把关，agent 静默少审（09-19 事故
            # 形态）同样被锁，不白洗。
            # 绝不核销红线（不变量，注释固定）：①窗口档 scheduled
            # （window_start 非 None，含 manual_window）只增不核销——窗口
            # 审查只见窗口内文件，部分覆盖下核销必白洗（模块头声明的
            # 「窗口审查只增不核销」不变量，core/code_review.py）；②一切
            # error 收场绝不核销（下方 else 抢救分支只 upsert + 写
            # pending-writeoff 锚，resolve_snapshot 不在该路径可达）。
            if run_ok and (
                review_kind == "manual_full"
                or (review_kind == "scheduled" and window_start is None)
            ):
                # 全仓快照核销：本轮未再观测到的 open 项置 resolved（D5）。
                # 空集保护（code-review item 69166b2235fd）：旧实现以 `if findings:`
                # 为门，但 `observed` 取的 `fingerprint` 字段 agent 从不产出（指纹由
                # upsert_findings 内部按 sha1(file|category|normalize_title) 现算），
                # 故常态是 findings 非空而 observed 为空集 → resolve_snapshot(root, set())
                # 会把台账**全部 open 置 resolved**（正是注释声明 MUST 避免的空集核销
                # 白洗）。改为在框架侧按**同一指纹口径**补算 observed，并以「observed
                # 非空」为最终门：既修复常态白洗，也保住「一条条目都没审出」时跳过核销。
                #
                # ── 覆盖完整性守卫（evo-add-code-review-ratelimit-resume 3.3）──
                # 剃余重派 run（redispatch_of 非空）以**剩余** manifest 跑，若
                # 原样按全仓收尾且 findings 非空，未覆盖文件的存量条目
                # 会被误置 resolved（部分覆盖白洗——与下方 error 收场抢救
                # 红线段同族事故）；普通全仓 run（manual_full 或全仓 scheduled）同理——
                # 存在性产物门只查「任一来源有一行有效行」，agent 静默只审
                # manifest 子集（自行切批少审漏审）时同样部分覆盖白洗。解锁
                # 门：「本轮累计覆盖（原 run 及其重派链产物 file 字段并集）
                # ⊇ 完整原 manifest」才核销，否则维持抢救红线。守卫唯一实现
                # 点在本收尾段（重派/普通两分支同语义；design 核销门挂点二选
                # 一：此处按覆盖判定，消费侧 admin_monitor 不重复核销解锁）。
                # 原 manifest 缺失/损坏或守卫异常一律按未覆盖处理（宁锁勿白洗）。
                writeoff_locked = False
                locked_detail = ""
                # 覆盖缺口口径的输入（两分支共用；未赋值/判定异常时保持空集 +
                # 异常标志，缺口执行层据此 MUST NOT 按比例降格）。
                origin_files: set = set()
                covered: set = set()
                _coverage_judge_error = False
                if redispatch_of:
                    try:
                        from core.code_review import (
                            cumulative_covered_files as _cr_cum_covered,
                            read_manifest_files as _cr_manifest_files,
                        )

                        origin_files = set(
                            _cr_manifest_files(runner.project_root, redispatch_of))
                        covered = _cr_cum_covered(runner.project_root, redispatch_of)
                        writeoff_locked, locked_detail = _writeoff_coverage_guard(
                            origin_files, covered,
                            getattr(runner, "logger", None), run_id,
                            empty_detail="原 manifest 缺失/损坏，完整性不可判",
                            locked_detail_tmpl=(
                                f"累计覆盖 {{cov}}/{{total}} 文件"
                                f"（redispatch_of={redispatch_of}），"
                                f"本轮 manifest {len(manifest)} 文件"),
                            unlock_detail_tmpl=(
                                f"累计覆盖完整（{{total}}/{{total}} 文件，"
                                f"redispatch_of={redispatch_of}）"),
                        )
                    except Exception as e:  # noqa: BLE001 — 判定失败按未覆盖处理
                        writeoff_locked = True
                        locked_detail = f"覆盖完整性判定异常（宁锁勿白洗）: {e}"
                        _coverage_judge_error = True
                else:
                    # 普通全仓 run（manual_full 或全仓 scheduled，非重派）同
                    # 语义守卫（item 0372755b5bb3）：
                    # 存在性产物门只查「任一来源有一行有效行」，agent 静默只审
                    # manifest 子集（自行切批少审漏审，09-19 事故的 agent 不听话
                    # 形态）时 run_ok=True 且 observed 非空，未审文件的存量条目
                    # 同样会被白洗。解锁门同口径：本轮累计覆盖（本 run 产物 file
                    # 字段并集，链长 1 时即 cumulative_covered_files 同口径）
                    # ⊇ 本轮 manifest 才核销；manifest 以派发参数为准（同内容
                    # 已落盘 manifest-<run_id>.json）。宁锁勿白洗。
                    try:
                        from core.code_review import (
                            cumulative_covered_files as _cr_cum_covered,
                        )

                        origin_files = {str(f) for f in manifest if str(f)}
                        covered = _cr_cum_covered(runner.project_root, run_id)
                        writeoff_locked, locked_detail = _writeoff_coverage_guard(
                            origin_files, covered,
                            getattr(runner, "logger", None), run_id,
                            empty_detail="manifest 清单为空，完整性不可判",
                            locked_detail_tmpl=(
                                f"本轮覆盖 {{cov}}/{{total}} 文件，manifest "
                                f"{len(manifest)} 文件"),
                            unlock_detail_tmpl="覆盖完整（{total}/{total} 文件）",
                        )
                    except Exception as e:  # noqa: BLE001 — 判定失败按未覆盖处理
                        writeoff_locked = True
                        locked_detail = f"覆盖完整性判定异常（宁锁勿白洗）: {e}"
                        _coverage_judge_error = True
                if writeoff_locked:
                    _log = getattr(runner, "logger", None)
                    if _log is not None:
                        _log.warning(
                            "code-review",
                            f"全仓快照核销锁定（run {run_id}）：{locked_detail}"
                            "——维持抢救红线，不核销（等剩余文件重派补齐后解锁）",
                        )
                    # 旗标响应退出路径落锚（evo-drain-inflight-run-protection
                    # 2.1）：排水广播置位 + success 收场 + 部分覆盖（锁定）+
                    # 非重派（redispatch_of=None——重派 run 的锚已指向链根原
                    # run 且收尾守卫按链式累计覆盖判定，覆盖写会把锚改指到
                    # 链尾、下一轮剃余按链尾向前展开丢根覆盖并弱化核销门，
                    # 故 MUST NOT 覆写）。payload 与 error 抢救锚同形，额外
                    # reason 字段供取证区分落锚来源。写锚失败只留痕不改终态。
                    if _checkpoint_flag_present and not redispatch_of:
                        try:
                            from core.code_review import write_pending_writeoff

                            write_pending_writeoff(
                                runner.project_root,
                                {
                                    "run_id": run_id,
                                    "inserted": inserted,
                                    "updated": updated,
                                    "at": datetime.now(timezone.utc).isoformat(),
                                    "reason": "restart_checkpoint",
                                },
                            )
                            _flag_anchor_written = True
                            if _log is not None:
                                _log.info(
                                    "code-review",
                                    f"重启旗标响应退出落锚: run={run_id} "
                                    f"（部分覆盖，剩余清单进入锚即时续审链路）",
                                )
                        except Exception as e:  # noqa: BLE001 — 写锚失败不改变收尾
                            if _log is not None:
                                _log.warning(
                                    "code-review",
                                    f"重启旗标响应退出锚写入失败（run {run_id}）: {e}",
                                )
                    # ── 覆盖缺口执行层（evo-code-review-writeoff-coverage-
                    # enforcement 1.1/1.2）──────────────────────────────
                    # 守卫锁定（origin 非空且未全覆盖）后统一计算缺口比例；
                    # origin 可判且严格超过阈值才降格，429 风暴止损收场
                    # （review_429_storm ∧ 计划缺批）例外：按覆盖缺口处理
                    # 而非成功（fix-review-429-storm-and-run-at-default 2.1），
                    # 缺口再小也不允许 success 放行——止损收场必有未审批次，
                    # 阈值豁免会把「行齐而深度空」放行成完整覆盖。
                    # origin 为空、manifest 缺失/损坏或判定异常 MUST NOT 按
                    # 比例降格（维持既有 WARNING/锁定，不新写锚、不发覆盖
                    # 缺口信号）。
                    if origin_files and not _coverage_judge_error:
                        _uncovered = sorted(origin_files - covered)
                        _gap_ratio = len(_uncovered) / len(origin_files)
                        _storm_gap = bool(
                            review_429_storm and plan_missing_batches
                        )
                        if (_gap_ratio > CODE_REVIEW_COVERAGE_GAP_THRESHOLD
                                or _storm_gap):
                            coverage_demoted = True
                            coverage_gap = {
                                "uncovered": len(_uncovered),
                                "total": len(origin_files),
                                "ratio": round(_gap_ratio, 6),
                                "files": _uncovered[:5],
                            }
                            _emit_review_coverage_gap_alert(
                                runner,
                                run_id=run_id,
                                uncovered=_uncovered,
                                total=len(origin_files),
                                ratio=_gap_ratio,
                                plan_missing_batches=plan_missing_batches,
                            )
                            # 同一收尾至多写一次锚：旗标锚已写则跳过覆盖缺口
                            # 写锚与 attempts 维护（仅保留降格/告警）。
                            if not _flag_anchor_written:
                                # 缺口分类（add-review-early-exit-takeover
                                # 1.2）：早退 early_exit；429 风暴收场归因
                                # review_429_storm；其余缺口 other。排水旗标
                                # 收场走旗标锚（本函数不被调用），不在枚举内。
                                _gap_kind = (
                                    "early_exit" if early_exit
                                    else (
                                        "review_429_storm"
                                        if review_429_storm
                                        else "other"
                                    )
                                )
                                _maintain_coverage_gap_anchor(
                                    runner,
                                    run_id=run_id,
                                    redispatch_of=redispatch_of,
                                    gap=coverage_gap,
                                    gap_kind=_gap_kind,
                                    undispatched_batches=(
                                        list(plan_missing_batches)
                                        if plan_missing_batches
                                        else None
                                    ),
                                )
                elif findings:
                    try:
                        from core.code_review import fingerprint as _cr_fingerprint

                        # ── 观测记录集现算（evo-code-review-snapshot-
                        # writeoff-integrity R2）：入参由指纹集合扩展为观测
                        # 记录集（file/category/title/新指纹），供核销前
                        # 同 file+category 归一化标题相似度对账（措辞漂移
                        # 兜底）。findings 即观测记录：指纹缺省按同一指纹
                        # 口径现算（与 upsert_findings 一致），同指纹重复
                        # 观测去重（观测侧 1:1 领用唯一性）；findings 为空
                        # 或无可归一指纹时列表为空，「observed 非空」门语义
                        # 不变（拒绝空集核销以免误置全部 open 为 resolved）。
                        #
                        # ── 观测集跨链累计（fix-review-writeoff-chain-and-
                        # terminal-dedup 1.2）：续审 / 重派 run（redispatch_of
                        # 非空）只审剩余文件，观测集若只含本 run 发现，主 run
                        # 刚入账、尚未进修复链的条目会满足「本轮未再观测」被
                        # 整体核销（12-19 事故形态，28 条 snapshot_closed）。
                        # 故 redispatch_of 非空时观测集 = 本 run findings ∪
                        # 链上其余 run 产物行发现（以链根为入参展开
                        # redispatch_chain_run_ids，与覆盖门
                        # cumulative_covered_files 同一链集与入参口径），与
                        # 覆盖完整性门的链累计口径对齐；普通全仓 run 行为
                        # 不变。同指纹观测在下方 seen_obs_fp 去重（先见者
                        # 保留本 run 行，其展示字段最新）。
                        _obs_findings = list(findings)
                        _protect_after = None
                        if redispatch_of:
                            _obs_findings.extend(
                                _chain_ancestor_findings(
                                    runner, run_id=run_id, chain_root=redispatch_of
                                )
                            )
                            # ── 链内新入账保护带（1.3）：链根 requested_at
                            # 为界，first_seen_at 晚于该时刻的 open 条目由
                            # resolve_snapshot 按已观测处理——观测集累计因
                            # 祖先产物缺失失真时（抢救路径、分片损坏），
                            # 本链自己入账的条目仍不会被本链核销（design D1
                            # 双保险）；manifest 缺失/无 requested_at 时
                            # 不传并留痕。
                            _protect_after = _chain_root_protect_after(
                                runner, run_id=run_id, chain_root=redispatch_of
                            )
                        observations = []
                        seen_obs_fp = set()
                        for _f in _obs_findings:
                            if not isinstance(_f, dict):
                                continue
                            _file = str(_f.get("file") or "")
                            _cat = str(_f.get("category") or "")
                            _title = str(_f.get("title") or "")
                            _fp = _f.get("fingerprint")
                            if not isinstance(_fp, str) or not _fp:
                                if not (_file and _title):
                                    continue
                                _fp = _cr_fingerprint(_file, _cat, _title)
                            if not _fp or _fp in seen_obs_fp:
                                continue
                            seen_obs_fp.add(_fp)
                            _obs = dict(_f)
                            _obs["fingerprint"] = _fp
                            observations.append(_obs)
                        if observations:
                            writeoff = resolve_snapshot(
                                runner.project_root,
                                observations,
                                protect_first_seen_after=_protect_after,
                            )
                            snapshot_closed = int(writeoff.get("snapshot_closed", 0))
                            fixed = int(writeoff.get("fixed", 0))
                            # 保护带保全计数（1.1 返回值新键）：留痕于完成
                            # 日志，供排查「观测集累计 + 保护带」双保险各自
                            # 拦下的核销量。
                            snapshot_protected = int(writeoff.get("protected", 0))
                            if snapshot_protected and redispatch_of:
                                _log = getattr(runner, "logger", None)
                                if _log is not None:
                                    _log.info(
                                        "code-review",
                                        f"链内新入账保护带保全 {snapshot_protected} 条"
                                        f"（run {run_id}，first_seen_at 晚于链根 "
                                        f"{redispatch_of} requested_at，不核销）",
                                    )
                            resolved = snapshot_closed  # 兼容别名（R3 分列前口径）
                        else:
                            _log = getattr(runner, "logger", None)
                            if _log is not None:
                                _log.warning(
                                    "code-review",
                                    f"全仓快照核销跳过（run {run_id}）：本轮无可归一的"
                                    f"指纹（{len(findings)} 条 finding 缺 file/title），"
                                    f"拒绝空集核销以免误置全部 open 为 resolved",
                                )
                    except Exception as e:  # noqa: BLE001 — 核销失败记 WARNING 不使整轮失败
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "code-review",
                                f"全仓快照核销失败（run {run_id}）: {type(e).__name__}: {e}",
                            )
                if not writeoff_locked:
                    # ── 全仓兜底水位推进（add-review-full-cadence 2.2）──
                    # 覆盖完整性守卫解锁（累计覆盖 ⊇ 完整 manifest）＝全仓
                    # 档「覆盖完整收尾」的唯一判定点：manual_full 主 run、
                    # scheduled 全仓档主 run（window_start=None）、锚续审链
                    # 与 429/stall/零产物重派链的链式累计完整收尾（链守卫
                    # 解锁即写）在此单源写 last_full_run_at——下游
                    # full_cadence_due 据此判兜底周期到期；覆盖不完整
                    # （锁定）/error 收场/窗口档 run（window_start 非 None
                    # 只增不核销）不经过本解锁分支，自然不写。MUST NOT 在
                    # 消费侧（admin_monitor / Fenix Harness 的 manual worker）重复
                    # 判定——覆盖解锁判定唯一实现点在本收尾段（既有架构
                    # 约定「消费侧 admin_monitor 不重复核销解锁」）。
                    # resume_of 语义是「本 run 续审自谁」的回链（锚续审链
                    # 尾 run 恒非空），MUST NOT 用作链尾识别或写水位条件。
                    # 合并写不复位既有 last_run_date/last_run_at；失败只
                    # 留痕，不改变收尾终态。
                    try:
                        _full_at = now_local().isoformat()
                        save_code_review_state(
                            runner.project_root, None, last_full_at=_full_at)
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.info(
                                "code-review",
                                f"全仓兜底水位推进（run {run_id}）: "
                                f"last_full_run_at={_full_at}"
                                f"（覆盖完整收尾，兜底周期自此起算）",
                            )
                    except Exception as e:  # noqa: BLE001 — 写水位失败不改收尾
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "code-review",
                                f"全仓兜底水位写入失败（run {run_id}）: {e}",
                            )
                    # pending-writeoff 锚清除（evo-add-review-night-defer-
                    # snapshot-writeoff 3.2）：覆盖完整成功收尾（核销解锁分支
                    # 走完）即清除——锚标记的「部分覆盖待核销」现场已由本轮
                    # 全仓覆盖接手；resolved>0 的核销执行同在此清除口径内
                    # （核销只是完整覆盖收尾的加强结果，不单列分支）。锁定
                    # 分支（部分覆盖）保持锚在位，等剩余文件重派补齐。清除
                    # 失败只留痕，不使整轮失败。
                    try:
                        clear_pending_writeoff(runner.project_root)
                    except Exception as e:  # noqa: BLE001 — 清锚失败不改变收尾
                        _log = getattr(runner, "logger", None)
                        if _log is not None:
                            _log.warning(
                                "code-review",
                                f"pending-writeoff 锚清除失败（run {run_id}）: {e}",
                            )
    else:
        # ── error 收场抢救（2026-09-24 429 事故）────────────────────────────
        # run 中途死亡（网关 429 / 超时 / 强杀）≠ 零产出：分片直写模式下死前
        # 已落盘的分片与主产物行是真实审查结论，run_ok 门曾把整条消费链跳过
        # （173 条发现滞留分片零落账）。此处仅抢救数据：聚合读 → upsert。
        # 两条红线：MUST NOT 触发 manual_full 全仓快照核销（部分覆盖下会把
        # 未审文件的存量条目误置 resolved，与空集核销白洗同族）；MUST NOT
        # 触发 code-fix 检查点（残跑产物不激活修复链，与下方 run_ok 门一致）。
        try:
            from core.code_review import shard_paths as _cr_shard_paths

            # 终局消息结论行抢救（evo-review-empty-product-redispatch 5.1）：
            # 本段此前只读 shard_paths/主产物文件，agent 终局消息（run jsonl
            # 末个 type=result 事件的 result 文本）里的逐文件结论行丢失——
            # 零产物事故（code-review-1792771331 空转 16 轮）的同类形态即
            # agent 把审查结论留在终局消息而从未落产物文件。抢救把结论行
            # **补写进主产物**后走下方既有聚合抢救读侧（分片优先去重口径
            # 不变，agent 已落盘行不被终局消息行顶替）。红线与既有抢救一致：
            # 只补产物文件行，不核销、不激活 code-fix 检查点（run_ok 仍 False）。
            _terminal_salvaged = _salvage_terminal_conclusion_rows(runner, run_id)
            if _terminal_salvaged:
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-review",
                        f"终局消息结论行抢救: run={run_id} 补写 "
                        f"{len(_terminal_salvaged)} 行进主产物"
                        f"（{', '.join(str(r.get('file')) for r in _terminal_salvaged[:5])}"
                        f"{'…' if len(_terminal_salvaged) > 5 else ''}）",
                    )

            shards = len(_cr_shard_paths(runner.project_root, run_id))
            findings = runner._read_code_review_out(runner.project_root, run_id)
            if findings:
                # pending-writeoff 锚随共用抢救助手落（evo-add-review-night-
                # defer-snapshot-writeoff 3.2 锚语义收口于助手 docstring；
                # reason=error_salvage 区分落锚来源，与 read_failure_salvage /
                # restart_checkpoint 同构取证）。
                (inserted, updated, skipped_admission, merged_similar,
                 recurrence_opened
                 ) = _salvage_upsert_and_writeoff_anchor(
                    runner,
                    run_id=run_id,
                    review_kind=review_kind,
                    findings=findings,
                    anchor_reason="error_salvage",
                    anchor_fail_label="pending-writeoff 锚写入失败",
                )
                if inserted or updated:
                    error = (
                        f"{error}；error 收场抢救落账 inserted={inserted} "
                        f"updated={updated}（部分覆盖，未做全仓快照核销）"
                    )
                    _log = getattr(runner, "logger", None)
                    if _log is not None:
                        _log.warning(
                            "code-review",
                            f"error 收场抢救落账: run={run_id} shards={shards} "
                            f"inserted={inserted} updated={updated}",
                        )
        except Exception as e:  # noqa: BLE001 — 抢救失败不改变 run 原失败判定
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning("code-review", f"error 收场抢救失败（run {run_id}）: {e}")

        # 批次计划收尾对账（evo-code-review-writeoff-coverage-enforcement 1.3）：
        # error 收场同样留痕「计划缺批/无计划可对账」，不改变既有失败终态。
        plan_missing_batches = _reconcile_review_batch_plan(
            runner.project_root, run_id, getattr(runner, "logger", None)
        )

    # ── 自动修复激活（task 7.1 / design D4 路径一）────────────────────────
    # 成功落账且本轮 inserted > 0（产生了新 open 条目）→ 触发一次编排检查点。
    # 经可选的 runner._code_fix_orchestrator（未装配时静默跳过）；异常记
    # WARNING 不使审查 run 失败（评审车道异常不得影响审查既有判定）。
    if run_ok and inserted > 0:
        _orch = getattr(runner, "_code_fix_orchestrator", None)
        if _orch is not None:
            try:
                _orch.checkpoint()
            except Exception as e:  # noqa: BLE001 — 激活失败不影响审查 run
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-review", f"code-fix 检查点触发失败（已忽略）: {e}"
                    )

    # ── 429 打死 run 的自动重派：runner 侧终态归因与意图登记（D4，task 5.1）──
    # 仅以 CLI 原始错误分类（产物硬门/抢救文案不参与）；意图经结果信封上交
    # 消费侧（admin_monitor._worker），冷却到期后延迟重投递。
    ratelimit_intent = None
    if not run_ok and claude_error:
        _ratelimit = getattr(runner, "_ratelimit_redispatch_on_terminal", None)
        if _ratelimit is not None:
            try:
                ratelimit_intent = _ratelimit(
                    run_id=run_id,
                    error=claude_error,
                    provider_name=provider_name,
                    spec_name="code-review",
                    # evo-add-code-review-ratelimit-resume 1.2：富归因透传——
                    # 文本分类恒 False（stderr 降噪后只剩 Exit code: 1）时，
                    # 登记侧以 result 事件回退判 429，意图照常登记并标注 run。
                    api_error_status=claude_api_error_status,
                    result_text=claude_result_text,
                    # R6：意图与日志携带链长/失败候选；复跑消费经候选环按当时
                    # 冷却重新解析链（不固定复用首跑链首）。
                    chain_len=claude_chain_len,
                    failed_candidates=claude_failed_candidates,
                )
            except Exception as e:  # noqa: BLE001 — 意图登记失败不改变失败终态
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-review",
                        f"ratelimit_redispatch 意图登记失败（run {run_id}）: {e}",
                    )

    # ── API 停滞升级的受控重派意图（evo-add-api-stall-disposition-closeout 2.3）──
    # 触发条件收窄（design D3）：仅「warning-escalated 且 run 收尾 error（含
    # 硬门拒绝）」——停滞本质是 provider 长尾延迟，最终成功的 run 重试是纯
    # 浪费，停滞致败才值得救。升级判据按 stats["max"] > STALL_ROUND_ESCALATE_
    # SECONDS 推导并与分级纯函数单源（5 元组 stats 无 grade 键、grade_counts
    # 两级合桶且不入信封）。与 ratelimit 意图互斥（同 run 双条件 ratelimit
    # 优先——429 有明确 provider 归因，停滞归因仍是假设）；先抢救后重派的
    # 顺序由既有收尾结构保证（产物硬门 → error 收场抢救落账 → 意图登记），
    # 无需新增机制。上限 1 次/monitor 生命周期由消费侧守卫。
    stall_intent = None
    if not run_ok and ratelimit_intent is None:
        _stall_stats = _stall_latency if isinstance(_stall_latency, dict) else None
        _stall_max = _stall_stats.get("max") if _stall_stats else None
        if (isinstance(_stall_max, (int, float))
                and not isinstance(_stall_max, bool)
                and _stall_max > STALL_ROUND_ESCALATE_SECONDS):
            try:
                stall_intent = _register_stall_redispatch_intent(
                    runner,
                    run_id=run_id,
                    provider_name=provider_name,
                    latency_max=float(_stall_max),
                )
            except Exception as e:  # noqa: BLE001 — 意图登记失败不改变失败终态
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-review",
                        f"stall_redispatch 意图登记失败（run {run_id}）: {e}",
                    )

    # ── 连续 429 子代理死亡升级告警（evo-add-code-review-429-fanout-throttle 3.1）──
    # 收尾扫描本 run jsonl（尾部窗口）统计 429 终态子代理死亡数：≥3 经
    # AdminStore.append_if_absent 直写单条告警（dedup_key 含 run id，同 run
    # 至多一条），替代静默重试。扫描/写盘异常均 fail-open，不改变 run 终态。
    try:
        _ratelimit_deaths = _scan_review_subagent_ratelimit_deaths(
            runner.project_root, run_id
        )
        if _ratelimit_deaths:
            _log = getattr(runner, "logger", None)
            if _log is not None:
                try:
                    _log.warning(
                        "code-review",
                        f"本 run 429 终态子代理死亡 {len(_ratelimit_deaths)} 条"
                        f"（run={run_id}，阈值 "
                        f"{_REVIEW_SUBAGENT_RATELIMIT_ALERT_THRESHOLD}）",
                    )
                except Exception:  # noqa: BLE001 — 日志失败不影响收尾
                    pass
            _ensure_review_subagent_ratelimit_alert(
                runner, run_id, _ratelimit_deaths
            )
    except Exception as e:  # noqa: BLE001 — 告警扫描失败不改变 run 终态
        _log = getattr(runner, "logger", None)
        if _log is not None:
            try:
                _log.warning(
                    "code-review",
                    f"429 子代理死亡收尾扫描失败（run {run_id}）: {e}",
                )
            except Exception:  # noqa: BLE001 — 日志失败不影响收尾
                pass

    # 自审占比留痕（fix-review-429-storm-and-run-at-default 2.1）：止损
    # 收场（review_429_storm=true）必留一行——主产物行是编排者自审的文件
    # 行、分片行是子代理审的文件行，两者之比让「行齐而深度空」的止损转
    # 自审形态可见。其他收场不留（无观测价值的日志不做）。统计失败按 0/0
    # 留痕，不影响收尾终态。
    if review_429_storm:
        try:
            _self_rows, _shard_rows = _review_out_rows_by_source(
                runner.project_root, run_id)
        except Exception:  # noqa: BLE001 — 留痕失败不改变收尾
            _self_rows, _shard_rows = 0, 0
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.info(
                "code-review",
                f"429 风暴止损收场（run {run_id}）: "
                f"self_reviewed_rows={_self_rows} shard_rows={_shard_rows}",
            )

    # 收尾富指标行（evo-add-run-metrics-lane-baseline 1.3）：含 agent_type/
    # cost_usd，离群初筛按车道分组与成本维度自此可见（全仓扫描的大 turns/
    # 大成本 run 不再失明）。产物硬门/抢救/重派意图已定型 run_ok 后才落行。
    # 工具面留痕（evo-review-empty-product-redispatch 6.1）：TOOLFACE-MISSING
    # 分类从终态文本补出（agent 按提示词纪律 fail-fast 时的标记，出现在
    # output/error 即命中）；spawn 预检结果由 _log_run_metrics 从登记合流
    # （本处只补文本观测分类）。
    _toolface_note = {
        "missing": "TOOLFACE-MISSING" in (output or "")
        or "TOOLFACE-MISSING" in (error or ""),
    }
    _log_lane_run_metrics(
        runner,
        run_id=run_id,
        spec_name="code-review",
        agent_type="code-review",
        started_monotonic=_started,
        turns=turns,
        usage_info=usage_info,
        run_ok=run_ok,
        provider_name=provider_name,
        toolface=_toolface_note,
        latency=_stall_latency,
        terminal="partial" if coverage_demoted else None,
        # 台账准入留痕（narrow-review-fix-loop）：有丢弃才携带（行不带字段
        # ＝零丢弃的向后兼容形态）。
        admission=(
            {"admission_skipped": int(skipped_admission)}
            if skipped_admission
            else None
        ),
        # 审查早退留痕（add-review-early-exit-takeover 1.2）：命中时行带
        # early_exit=true 与 undispatched_batches=<n>；未命中不带字段。
        early_exit=(
            {
                "early_exit": True,
                "undispatched_batches": len(plan_missing_batches),
            }
            if early_exit
            else None
        ),
    )

    # 风暴标记解析已前移至收尾对账之前（_checkpoint_flag_present 检测点后，
    # add-review-early-exit-takeover 1.2）：早退判定与覆盖缺口锚写入在收尾
    # 对账处就要消费该标记；变量此处直接复用，判定口径不变。

    # 覆盖缺口降格摘要（evo-code-review-writeoff-coverage-enforcement 1.1）：
    # run_ok 保持在原值（驱动 error 抢救/重派意图/code-fix 激活门的既有语义
    # 不变），仅收尾终态 success 降格并在 error 追加缺口摘要。`.fenix/runs`
    # 的 result→done 分类不变（执行干净结束，降格是质量终态）。
    if coverage_demoted and coverage_gap is not None:
        _gap_note = (
            f"覆盖缺口降格 partial：未覆盖 "
            f"{coverage_gap['uncovered']}/{coverage_gap['total']}"
            f"（{coverage_gap['ratio'] * 100:.1f}%）"
        )
        error = f"{error}；{_gap_note}" if error else _gap_note

    result = CodeReviewResult(
        run_id=run_id,
        success=run_ok and not coverage_demoted,
        inserted=inserted,
        updated=updated,
        resolved=resolved,
        # 两计数分列（evo-code-review-snapshot-writeoff-integrity R3）：
        # snapshot_closed=快照核销、fixed=合回修复核销，完成行按此分列输出
        snapshot_closed=snapshot_closed,
        fixed=fixed,
        error=error,
        output=output,
        shards=shards,
        # 风暴标记回填（task 2.1）：run 主体漏报时恒为缺省 False/0
        review_429_storm=review_429_storm,
        failed_shards=failed_shards,
        # 审查早退回填（add-review-early-exit-takeover 1.2）：命中时带
        # early_exit=True 与未派发批清单（按计划顺序）；未命中恒缺省。
        early_exit=early_exit,
        undispatched_batches=(
            list(plan_missing_batches) if early_exit else None
        ),
    )
    # 意图随结果信封上交（result_gate.CodeReviewResult.ratelimit_redispatch，
    # 缺省 None——非 429 失败路径恒为 None，消费侧零感知）
    result.ratelimit_redispatch = ratelimit_intent
    # 硬门拦截失败面摘要随结果信封上交（evo-review-empty-product-redispatch
    # 1.2，缺省 None——成功/其他失败路径恒 None，消费侧零感知）。消费侧
    # （admin_monitor）组装进完成行并驱动零产物止损（限次重派/升级）。
    result.fail_face = gate_fail_face
    # stall 意图同款上交（evo-add-api-stall-disposition-closeout 2.3，
    # result_gate.CodeReviewResult.stall_redispatch 缺省 None——非「停滞致败」
    # 路径恒为 None，消费侧零感知；与 ratelimit 意图互斥由上方登记条件保证）
    result.stall_redispatch = stall_intent
    # 覆盖缺口降格随结果信封上交（evo-code-review-writeoff-coverage-
    # enforcement 1.1，与 fail_face/ratelimit_redispatch/stall_redispatch 同
    # 形态的动态属性，不改 result_gate.CodeReviewResult 构造签名）。仅降格
    # 路径挂载；非降格路径属性缺失，消费侧按 getattr(..., False/None) 读取。
    if coverage_demoted and coverage_gap is not None:
        result.coverage_partial = True
        result.coverage_gap = coverage_gap
    return result


def _read_terminal_message(project_root, run_id: str) -> str:
    """读 run 终局消息：run jsonl 末个 ``type=result`` 事件的 result 文本。

    evo-review-empty-product-redispatch 5.1（终局消息结论行抢救的取数单源）。
    事件由轮询环原样落盘（runner `_run_agent` result 段），取「末个」以最终
    终态为准；读侧与 runner 既有 429 归因兜底同型：尾部 64KiB 窗口读取（
    result 事件恒落文件末行附近，长 run 转录全量读入属无谓内存/IO 尖峰）、
    `'"type": "result"'` 子串预筛 + 解析后复核 type 字段（转录伪命中行不复核
    会顶替真实事件）。文件缺失/读失败/无 result 事件返回空串（无终局消息可
    抢救，回退不伪造）。

    截断扩窗（code-review item 294026170e16）：终局事件由 append_run_line
    单行 JSON 落盘，单行超 64KiB（大 manifest 全仓审查把整段结论连同大对象
    写进一行）时尾部窗口必然截出半行 JSON——其尾部片段甚至不含 type 标记
    子串，预筛直接放过，解析侧无从失败，抢救与留痕整体落空。故在「窗口
    首行是解析失败的半行 JSON（seek 切在行中部）」时逐级扩窗重扫（64KiB
    起 4 倍递增、16MiB 封顶/全文件）；扩窗穷尽仍无可解析事件、但存在截断/
    畸形嫌疑行时，返回该原始截断片段（封顶 1MiB，防畸形巨行灌爆留痕文件）
    ——经 ``_persist_terminal_message_trace`` 落第二留痕供人工排查；下游行
    提取判据不变（片段非结论行形态不会被抢救落账）。

    assistant 回退（验证修复 BUG-04）：error 收场转录的 result 事件可能**无
    result 文本**（``{"type":"result","subtype":"error_during_execution"}``，
    agent 中途死亡未生成终局摘要），但末轮 assistant 消息已携带结论内容——
    result 文本为空时回退取末个 ``type=assistant`` 事件的文本块（content 为
    block 列表取末个 ``{"type":"text"}`` 的 text，content 为字符串原样取）。
    回退只放宽取数源，不改变下游行提取判据（非结论行形态仍不会被抢救落账）。
    """
    run_file = Path(project_root) / ".fenix" / "runs" / f"{run_id}.jsonl"
    try:
        size = run_file.stat().st_size
    except OSError:
        return ""
    # code-review item 294026170e16：尾部窗口截断扩窗重扫 + 原始截断片段
    # 兜底留痕（详见上方 docstring「截断扩窗」段）。window 4 倍递增、16MiB
    # 封顶；窗口首行能完整解析说明 seek 切在行界、窗内各行皆完整，确无
    # result 事件时扩窗无益（维持 64KiB 窗口径，不做无谓的全量读入）。
    last_text = ""
    last_assistant = ""
    fragment = ""  # 命中预筛却解析失败的嫌疑行（截断半行/畸形），兜底留痕
    window = 65536
    while True:
        # 尾窗读取经单源助手（item e317a4dffc17，与指标侧/登记侧同构段收敛）：
        # size 复用首次 stat 结果（扩窗重扫不重 stat），OSError → "" 口径不变；
        # 扩窗判据（残首行探测）留在下方调用点——残首行口径三处各异，不借
        # 收敛统一。
        read = _read_jsonl_tail_lines(run_file, window=window, size=size)
        if read is None:
            return ""
        size, window, lines = read
        last_text = ""
        last_assistant = ""
        fragment = ""
        for raw_line in lines:
            line = raw_line.strip()
            if ('"type": "result"' not in line
                    and '"type": "assistant"' not in line
                    and '"type":"result"' not in line
                    and '"type":"assistant"' not in line):
                continue
            try:
                ev = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                # 截断半行/畸形 JSON：记最大片段，扩窗穷尽仍无可解析事件时
                # 兜底返回（经调用方 _persist_terminal_message_trace 留痕）
                if len(line) > len(fragment):
                    fragment = line
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "result":
                last_text = str(ev.get("result") or "")
            elif ev.get("type") == "assistant":
                msg = ev.get("message")
                blocks = msg.get("content") if isinstance(msg, dict) else msg
                texts: list[str] = []
                if isinstance(blocks, str):
                    texts.append(blocks)
                elif isinstance(blocks, list):
                    for block in blocks:
                        if (isinstance(block, dict)
                                and block.get("type") == "text"
                                and isinstance(block.get("text"), str)):
                            texts.append(block["text"])
                if texts:
                    last_assistant = texts[-1]
        if last_text:
            break
        # 窗口首行半行探测：seek 切在行中部时首行是半行 JSON（整行 JSON
        # 必然解析失败），被切的恰可能是超大单行终局事件——其尾部片段不含
        # type 标记子串、预筛命中不了记不进 fragment，故单独记下该半行供
        # 穷尽后兜底留痕。
        head = lines[0].strip() if lines else ""
        head_cut = False
        try:
            json.loads(head)
        except (json.JSONDecodeError, RecursionError):
            head_cut = size > window
            if head_cut and len(head) > len(fragment):
                fragment = head
        if not head_cut or size <= window or window >= 16777216:
            break
        window = min(window * 4, size, 16777216)
    return last_text or last_assistant or fragment[:1048576]  # 封顶 1MiB


def _extract_terminal_review_rows(text: str) -> list:
    """从终局消息文本提取审查结论行（``{"file": 非空 str, "findings": list}``）。

    evo-review-empty-product-redispatch 5.1：形态判据与产物硬门「有效行」
    同口径（dict + file 非空字符串 + findings 为列表），逐行尝试解析；整体
    为 JSON 数组/单对象时同样解析（agent 把整段 JSON 贴进终局消息的形态）。
    按 ``file`` 去重保留先见行（与聚合读侧去重方向一致）。解析失败/形态不
    合的行静默跳过——抢救只取确定是结论行的内容，MUST NOT 把叙述文本误收
    进产物。
    """
    if not text:
        return []
    rows: list = []
    seen: set = set()

    def _accept(cand) -> None:
        if not isinstance(cand, dict):
            return
        file_v = cand.get("file")
        if not isinstance(file_v, str) or not file_v.strip():
            return
        if not isinstance(cand.get("findings"), list):
            return
        # 去重键以空白归一后的值比对（与上方形态校验的 file_v.strip() 口径
        # 对齐）：原始 file_v 作键时同路径的空白变体会双双入列，抢救补写
        # 产物出现同文件重复行。保留先见行原值不动（keep-first 契约）。
        key = file_v.strip()
        if key in seen:
            return
        seen.add(key)
        rows.append(cand)

    # ① 整体即 JSON（数组或单对象）的形态
    stripped = text.strip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            whole = json.loads(stripped)
            if isinstance(whole, list):
                for cand in whole:
                    _accept(cand)
            else:
                _accept(whole)
        except (json.JSONDecodeError, RecursionError, ValueError):
            pass
    if rows:
        return rows
    # ② 逐行 JSON 的形态（含 markdown 代码栅栏内的行——先剥 ``` 围栏行）
    for line in stripped.splitlines():
        line = line.strip()
        if not line or line.startswith("```"):
            continue
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            _accept(json.loads(line))
        except (json.JSONDecodeError, RecursionError):
            continue
    return rows


def _persist_terminal_message_trace(runner, run_id: str, message: str) -> str:
    """终局消息原文留痕（evo-review-empty-product-redispatch 5.1 抢救补强）。

    结论行可结构化补写进产物，叙述性结论（「已审 N/M」「core/x 无缺陷」等
    结论行标记）无法结构化——原文落 ``.fenix/code-review/terminal-salvage-
    <run_id>.txt``（转录本体之外的第二留痕，供人工取证与验证场景 rg 命中）
    并记 WARNING 携节选。写失败返回空串、只记 WARNING，不改变 run 失败判定
    （对齐既有抢救口径）；message 为空（无终局消息可留痕）返回空串零动作。

    留档策略（code-review item d77b681b3127）：框架侧对本留痕无自动清理
    与保留期，每个 error 收场且终局消息非空的 run 永久新增一个
    ``terminal-salvage-<run_id>.txt``、随失败 run 次数线性累积——留由外部
    运维按需清理（对齐 ``_archive_failed_evolution_out`` 的 ``.failed``
    留档取舍口径）。写入封顶 1MiB（item fcedd2dd0aa3，对齐 _read_terminal_
    message 截断片段路径的口径）：正常取到的 result 文本不再无上限整写，
    超限截断并在文件头注明截断事实与原文总大小。
    """
    text = str(message or "")
    if not text.strip():
        return ""
    # 写入封顶 1MiB（item fcedd2dd0aa3，对齐 _read_terminal_message 截断
    # 片段路径 fragment[:1048576] 口径）：正常取到的 result 文本（last_text
    # 路径）此前无上限原样整写，agent 把超大对象贴进终局消息时每个 error
    # 收场落一个可达数 MB 的留痕文件、随失败 run 永久累积（本留档无自动
    # 清理与保留期）。超限截断并在文件头注明截断事实与原文总大小，人工
    # 取证可判别「留痕非全文」；截断只影响留痕文件，结论行提取走全量
    # message 不受影响。
    truncate_note = ""
    if len(text) > 1048576:
        truncate_note = (
            f"[terminal-salvage 截断] 原文共 {len(text)} 字符，超出 1MiB 上限，"
            "以下仅保留前 1048576 字符（封顶防畸形巨行灌爆留痕文件，留由"
            "外部运维清理）。\n\n"
        )
        text = text[:1048576]
    try:
        tdir = Path(runner.project_root) / ".fenix" / "code-review"
        tdir.mkdir(parents=True, exist_ok=True)
        tpath = tdir / f"terminal-salvage-{run_id}.txt"
        tpath.write_text(truncate_note + text, encoding="utf-8")
    # ValueError/TypeError 口径对齐 impl-ocr 产物落盘同族防御（本文件 5874
    # 同款先例）：终局消息含 JSON 转义还原的 \udXXX 孤代理时，write_text 编码
    # utf-8 抛 UnicodeEncodeError（ValueError 系、非 OSError）——只捕 OSError
    # 会让该异常上穿调用方 _salvage_terminal_conclusion_rows 的 except 兜底，
    # 整轮抢救（含结论行提取与补写落账）被一并放弃，且归因混叠成「抢救失败」
    # 而非「留痕编码截断」，误导排查。留痕失败在本函数内单独留痕后返回空串。
    except (OSError, ValueError, TypeError) as e:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "code-review",
                f"终局消息原文留痕失败（run {run_id}）: {e}",
            )
        return ""
    excerpt = text.strip().replace("\n", " ")[:500]
    _log = getattr(runner, "logger", None)
    if _log is not None:
        _log.warning(
            "code-review",
            f"终局消息结论行抢救留痕: run={run_id} 原文已落 "
            f".fenix/code-review/terminal-salvage-{run_id}.txt（节选）: {excerpt}",
        )
    return str(tpath)


def _salvage_terminal_conclusion_rows(runner, run_id: str) -> list:
    """终局消息结论行抢救（evo-review-empty-product-redispatch 5.1）。

    提取终局消息中的审查结论行并**补写进主产物** ``out-<run_id>.jsonl``，
    返回实际补写的行（供日志留痕）。写失败只记 WARNING、不改变 run 失败
    判定（抢救失败不改变原终态，对齐既有 error 收场抢救口径）；无终局
    消息/无可识别结论行返回空 list（零动作）。调用方（run_code_review
    error 收场段）随后走既有聚合读侧 upsert——分片优先去重保证 agent 已
    落盘行不被本抢救补写的行顶替。

    原文留痕（验证修复 BUG-04）：终局消息非空即先经
    ``_persist_terminal_message_trace`` 落第二留痕（叙述性结论不可结构化，
    结论行标记只存在于原文时，补写产物路径取不到内容）——留痕本身不触发
    核销、不激活 code-fix 检查点（红线与既有抢救一致，run_ok 仍 False）。
    """
    try:
        message = _read_terminal_message(runner.project_root, run_id)
        _persist_terminal_message_trace(runner, run_id, message)
        rows = _extract_terminal_review_rows(message)
        if not rows:
            return []
        from core.code_review import out_path as cr_out_path

        opath = cr_out_path(runner.project_root, run_id)
        opath.parent.mkdir(parents=True, exist_ok=True)
        written: list = []
        with opath.open("a", encoding="utf-8") as f:
            for row in rows:
                try:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                except (ValueError, TypeError) as e:
                    # 单行坏数据跳过续写（code-review item 0310ae15f6c3，
                    # ValueError/TypeError 口径对齐 _persist_terminal_message_
                    # trace 与 impl-ocr 产物落盘同族防御）：结论行含 JSON
                    # 转义还原的 \udXXX 孤代理时，json.dumps(ensure_ascii=
                    # False) 结果在 utf-8 写入抛 UnicodeEncodeError（ValueError
                    # 系）——不单行隔离会被外层 except 把整段已提取结论行
                    # 抢救整体判失败返回 []，此前写入的行还因文件关闭部分残留。
                    _log = getattr(runner, "logger", None)
                    if _log is not None:
                        _log.warning(
                            "code-review",
                            f"终局消息结论行单行补写失败已跳过（run {run_id}）: {e}",
                        )
                    continue
                written.append(row)
        return written
    except Exception as e:  # noqa: BLE001 — 抢救失败不改变 run 原失败判定
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "code-review",
                f"终局消息结论行抢救失败（run {run_id}）: {e}",
            )
        return []


def _unique_code_review_run_id(runner) -> str:
    """生成并**原子申领**不冲突的 ``code-review-<epoch>`` run_id（task 3.7）。

    秒级时间戳在「手动触发 + 同秒周期触发」下可能撞名（manifest/out 文件
    会被互相覆盖）。目标文件已存在时追加 ``-<n>`` 退避（n 从 1 起递增）。

    申领即创建（code-review item e61828a54fda）：旧实现只探测 manifest/out
    是否存在后返回候选，探测-然后-行动窗口内两个同秒触发会同时通过探测、
    随后各自 write_text manifest 并驱动 agent 写同一 out 文件——恰好是该辅助
    声称要防的碰撞。现以 ``O_CREAT|O_EXCL`` 抢占 ``manifest-<candidate>.json``
    本身（原子），输者退避下一候选；占位内容为合法空 JSON ``{}``（
    read_progress 等读者对未完成 manifest 按 ``{}`` 兜底，不会解析失败），
    随后 run_code_review 的 write_text 以完整 manifest 原地覆盖。

    申领机制收敛于 _claim_run_path（item b15e0a4af66c），本函数只保留
    base 命名、目录、申领文件名与在飞产物探针差异。
    """
    cr_dir = runner.project_root / ".fenix" / "code-review"
    return _claim_run_path(
        runner,
        f"code-review-{int(time.time())}",
        cr_dir,
        "manifest-{}.json",
        probe=lambda candidate: (cr_dir / f"out-{candidate}.jsonl").exists(),
    )


def _read_code_review_out(runner, project_root, run_id: str) -> list:
    """读取审查增量产物（聚合口径：分片 + 主产物，add-code-review-sharded-out 2.1）。

    迭代顺序与去重统一经 ``code_review.read_review_out_rows``：分片
    （``shard_paths`` N 升序）→ 主产物 ``out-<run_id>.jsonl``，按 ``file``
    去重保留先见行；空行/不可解析行/非 dict 行过滤。单分片读取失败跳过
    该分片（经 logger WARNING 注明，不中断整轮——收尾 ingest 不得因单个
    分片损坏丢掉其余分片数据）；文件缺失返回空列表（run 失败路径已由
    success=False 兜底）。

    每行为一个文件的审查结果 JSON（file/findings[]），展开为逐 finding 的
    归一 dict（file 取文件行 + finding 层可覆盖）。

    ``runner`` 首参为门面注册表契约（self 首参模块函数）预留：本函数体
    只读 project_root/run_id，但经 ``runner._read_code_review_out(...)`` 转发时
    partial 会注入 runner 首参（code-review item 0c9577c146d9）。
    """
    from core.code_review import read_review_out_rows

    _log = getattr(runner, "logger", None)

    def _on_error(src: Path, exc: Exception) -> None:
        if _log is not None:
            _log.warning(
                "code-review",
                f"审查产物来源读取失败跳过（run {run_id}）: {src.name} ({exc})",
            )

    out: list = []
    for rec in read_review_out_rows(project_root, run_id, on_error=_on_error):
        file_ = str(rec.get("file") or "")
        findings = rec.get("findings")
        if not isinstance(findings, list):
            # 单文件无结果行：跳过（不计入台账，也不报错）
            continue
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            # 审查契约字段归一（file 取文件行 + finding 层可覆盖）
            base = dict(finding)
            base.setdefault("file", file_)
            base.setdefault("spec", "")
            base.setdefault("line", 1)
            if base.get("file"):
                out.append(base)
    return out


def _review_out_rows_by_source(project_root, run_id: str) -> "tuple[int, int]":
    """按来源统计审查产物行数，返回 ``(主产物行数, 分片行数)``。

    429 风暴止损收场的「自审占比」留痕输入
    （fix-review-429-storm-and-run-at-default 2.1）：主产物行是编排者自审
    的文件行，分片行是子代理审的文件行，两者之比暴露「止损转自审」形态
    的深度空心。来源集合与 ``read_review_out_rows`` 同一发现口径（分片经
    ``shard_paths`` 唯一入口 + 主产物 ``out-<run_id>.jsonl``）；行有效性
    取宽松口径（非空且可解析为 dict 即计，不要求 ``file``/``findings``
    字段——留痕是观测面不是消费面，宁可见行不可少计）。文件缺失计 0，
    读取异常按 0 留痕（fail-open，统计失败不影响收尾）。
    """
    from core.code_review import out_path as _cr_out_path
    from core.code_review import shard_paths as _cr_shard_paths

    def _count(path) -> int:
        try:
            n = 0
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        if isinstance(json.loads(line), dict):
                            n += 1
                    except Exception:  # noqa: BLE001 — 坏行不计入
                        continue
            return n
        except OSError:
            return 0

    shard_rows = sum(_count(p) for p in _cr_shard_paths(project_root, run_id))
    main_rows = _count(_cr_out_path(project_root, run_id))
    return main_rows, shard_rows


def agent_process_cpu_seconds(proc) -> float | None:
    """run 子进程进程树的累计 CPU 时间（秒），不可解析返回 None。

    decouple-codefix-review-lanes 看门狗判据 2（design D2）：网络僵死的 run
    表现为「进程活着但 CPU 停止增长」（09-24 事故：2h20m 仅 49s CPU），单
    mtime 判据会被这种形态欺骗，故看门狗以 mtime + CPU 双判据同时无进展
    才判定停滞。读 /proc/<pid>/stat 的 utime+stime（含其后代进程树——审查
    run 的 scan 子进程经 execvp 后以 node/ocr 形态挂在 CLI 子进程下，只看
    顶层 pid 会漏掉真实负载）；任一环节不可解析（进程已退出 / 非 Linux /
    权限不足）返回 None，调用方按 fail-open 不触发（看门狗宁可漏杀不可误杀，
    且无进程句柄时 cancel_run 也无从终止）。

    add-platform-abstraction 4.1：实现单源 pal.process_tree_cpu_seconds
    （2.1 自本函数逐字平移：task/<tid>/children 进程树汇总 + SC_CLK_TCK
    缺省 100.0 俱在），本函数为薄委托；既有测试经模块属性整体替换本名，
    转发不触碰缝。
    """
    return pal.process_tree_cpu_seconds(proc)


def _accumulate_code_review_tokens(runner, run_id: str, usage_info: dict) -> None:
    """code-review token 归账到 cost-observability 独立类目（task 3.6）。

    追加到 ``.fenix/cost/code_review_tokens.json`` 的 runs 数组（与
    self_review_tokens.json 同结构），供成本对账口径一致；不写 STATE
    （审查 run 无 spec 维度）。写路径走 _append_token_run（flock + 原子替换）。
    """
    tokens_json = runner.project_root / ".fenix" / "cost" / "code_review_tokens.json"
    now = datetime.now(timezone.utc)
    # date 统一为日期语义（item f6ba9c4dccef）：此前写 run_id
    # （code-review-<epoch>），run_id 另立字段承载（对齐 self-review 的
    # YYYY-MM-DD 口径，按日聚合不再错组）。
    entry = {
        "agent_type": "code-review",
        "date": now.date().isoformat(),
        "run_id": run_id,
        "timestamp": now.isoformat(),
        **_token_usage_fields(usage_info),
    }
    _append_token_run(tokens_json, entry)


def _accumulate_code_fix_tokens(runner, run_id: str, usage_info: dict) -> None:
    """code-fix token 归账到 cost-observability 独立类目（item 4aaad812aa8a）。

    追加到 ``.fenix/cost/code_fix_tokens.json`` 的 runs 数组（与
    code_review_tokens.json 同结构，字段形态逐字对齐 _accumulate_code_review_tokens，
    agent_type=code-fix），供成本对账口径一致——code-fix 同为不经
    _execute_agent 的运维车道且整批修复 run 消耗可观，不归账会让成本视图
    系统性低估该车道。不写 STATE（code-fix run 无 spec 维度）。写路径走
    _append_token_run（flock + 原子替换，写失败静默降级）。
    """
    tokens_json = runner.project_root / ".fenix" / "cost" / "code_fix_tokens.json"
    now = datetime.now(timezone.utc)
    entry = {
        "agent_type": "code-fix",
        "date": now.date().isoformat(),
        "run_id": run_id,
        "timestamp": now.isoformat(),
        **_token_usage_fields(usage_info),
    }
    _append_token_run(tokens_json, entry)


# ── 全量回归执行（add-test-regression-tab，task 3.1）────────────────────


def _unique_regression_run_id(runner) -> str:
    """生成并**原子申领**不冲突的 ``regression-<epoch>`` run_id（task 3.1）。

    秒级时间戳在「手动触发 + 同秒周期触发」下可能撞名（对齐
    _unique_code_review_run_id 的退避形态）。信号文件/日志按 run 实例留痕。

    申领即创建（对齐 _unique_code_review_run_id / item e61828a54fda）：
    以 ``O_CREAT|O_EXCL`` 抢占 ``run-<candidate>.json``（原子），输者退避
    下一候选；占位内容为合法空 JSON ``{}``（无读者按 run 文件聚合，占位
    不破坏任何消费方）。占位仅作申领凭据，不回填真实 run 记录——由
    run_regression 收尾 finally 清理（item e6a103d93b91），不留空占位。

    申领机制收敛于 _claim_run_path（item b15e0a4af66c），本函数只保留
    base 命名、目录、申领文件名与残留文件探针差异（探针与申领同一文件，
    O_EXCL 申领即裁决，保留探针不改变行为）。
    """
    reg_dir = runner.project_root / ".fenix" / "regression"
    return _claim_run_path(
        runner,
        f"regression-{int(time.time())}",
        reg_dir,
        "run-{}.json",
        probe=lambda candidate: (reg_dir / f"run-{candidate}.json").exists(),
    )


# pytest 中需要独立参数值（空格分隔形态）的选项（add-codefix-targeted-retry 2.1）：
# 收集目标判定时这些选项的**值**不是收集目标。``--opt=value`` 等号形态天然是
# 单 token 且以 ``-`` 开头，不进此判定。排除类选项（值形似收集目标的
# nodeid/路径/glob）MUST 收录：漏收会把值误判为收集目标，首个「目标」（实为
# 选项值）被替换成失败 nodeids、真实收集目标被删除，K=1 时命令变成
# ``pytest --deselect <失败用例>`` 反向排除失败用例 → 回归假通过（code-review
# item a6e2fcc99c8a）。此为已知局限而非已兜底：未收录选项的空格形态值同样会
# 被误判，映射侧没有命令形态 fail-closed（mapped 只看
# _map_junit_failures_to_nodeids 的 nodeid 重构成败，core/code_fix.py），
# 仅当误判值非法时由 pytest 参数解析失败兜住——值形似收集目标的带值选项
# 一律收录进本清单。附着形态重定向 token（``2>&1``/``2>/dev/null``/``&>file``
# 等，附着在数字/文件名上）不属本清单职责：shlex 切分后是不以 ``-`` 开头的
# 单 token、会被收集目标判定误收，由 _apply_pytest_subset 的「token 含
# ``>``/``<`` 字符即 fail-closed」检查拦截（code-review item 5f9b00a4802c），
# 不在本局限范围内。
# -k/-m 的值可含空格（布尔表达式形态）：未加引号的多词值（如
# ``pytest -k slow and not fast tests/``）首词被当作选项值消费后，其余词
# （and/not/fast）会被误判为收集目标——首个误判位置被替换成失败 nodeids、
# 其余被静默删除，命令残留 ``-k slow`` 过滤器叠加在 nodeids 子集上，目标
# 用例不匹配即被 deselect（XML 零用例且无失败仍落 passed，回归假通过，与
# item a6e2fcc99c8a 同形态）。该缺口已由 _apply_pytest_subset 的连接词
# 记号探测 fail-closed 拦截（放弃子集替换回退全量，code-review item
# 554c123ac884），不再静默改写；verify.yaml cmd 作者对多词值 MUST 加
# 引号——引号值经 shlex 后是含空格的单 token，子集替换语义保持精确。
_PYTEST_VALUE_OPTIONS = frozenset({
    "-c", "--config", "-o", "--override-ini", "-k", "-m", "-p", "-r", "-W",
    "--junit-xml", "--junit-prefix", "--result-log", "--basetemp",
    "--rootdir", "--durations", "--maxfail", "--html", "--css", "--tb",
    "--deselect", "--ignore", "--ignore-glob",
    # 常用带值插件选项（code-review item 0ea92b4a27b4）：pytest-timeout /
    # pytest-xdist / last-failed-no-failures 等的空格形态值（数字/枚举/
    # 路径 glob）漏收会被误判为收集目标——首个「目标」（实为选项值）被
    # 替换成失败 nodeids、真实收集目标被删除（``pytest --timeout 300
    # tests/`` → ``pytest --timeout <nodeid>`` 坏命令），定向子集回归对
    # 该命令形态必然改写失败。这些选项恒带值、其值不是收集目标，收录进
    # 本清单（--cov 例外：值可选，``pytest --cov tests/`` 无值形态下
    # tests/ 是真收集目标，收录反而改坏合法命令）。pytest-cov 的
    # --cov-report/--cov-config 同理收录（code-review item 326a2f1a3d1a）：
    # ``pytest --cov=app --cov-report xml tests/`` 不收录时 xml（裸词形似
    # 收集目标）被当作首个收集目标替换成失败 nodeids、tests/ 被删，改写出
    # 坏命令；``--cov=`` 等号形态值附着在选项 token 上，不在本清单职责内。
    "--timeout", "--timeout-method", "-n", "--numprocesses", "--dist",
    "--maxprocesses", "--max-worker-restart", "--tx", "--rsyncdir",
    "--rsyncignore", "--lfnf", "--last-failed-no-failures",
    "--cov-report", "--cov-config",
    # 路径/glob 形态核心选项（code-review item f6859806aa80）：值形似收集
    # 目标，按上方收录规则 MUST 收录——``pytest --doctest-glob '*.md'
    # tests/`` 不收录时 '*.md' 被误判为首个收集目标、替换成失败 nodeids 后
    # tests/ 被删（命令被静默改写）；--log-file 的值是日志路径，被替换后
    # 同样改写出坏命令且日志落点失效。对照仓库实际安装的 pytest 插件盘点
    # （pytest / pytest-timeout / pytest-cov）：--timeout 家族与 --cov 家族
    # 带值选项均已收录，其余带值选项（--log-level/--import-mode 等枚举值
    # 形态）的值不形似收集目标，不在收录规则射程内。
    "--doctest-glob", "--log-file",
})

# -k/-m 的值为布尔表达式（值可含空格），未加引号的多词形态会被带值消费
# 机制切碎（首词当值、连接词及其余词被误判为收集目标），由
# _apply_pytest_subset 按连接词记号 fail-closed（code-review item
# 554c123ac884）。连接词按 token 精确匹配：合法多词表达式要么以 ``not``
# 开头（值 token 本身是连接词）、要么首个标识符后紧跟连接词。
_PYTEST_EXPRESSION_VALUE_OPTIONS = frozenset({"-k", "-m"})
_PYTEST_EXPR_CONNECTIVES = frozenset({"and", "not", "or"})

# shell 控制操作符：命令 token 化后含任一即视为复杂 shell 形态，
# fail-closed 不做子集替换（token 级替换在含管道/重定向/命令串的命令上
# 语义不可靠）。
_SHELL_OPERATORS = frozenset({"|", "||", "&&", ";", ">", "<", ">>", "&", "$(", "`"})


def _is_pytest_invocation(token: str) -> bool:
    """token 是否为 pytest 可执行名（含绝对/相对路径形态）。"""
    base = token.rsplit("/", 1)[-1]
    return base in ("pytest", "py.test")


def _apply_pytest_subset(cmd, subset_nodeids):
    """把 pytest 命令的既有收集位置参数替换为失败用例 nodeids（2.1，D2）。

    两态命令均支持（str=shell 经 shlex token 化、list=argv 原样）。替换规则：

    - 命令 MUST 为 pytest 形态（token 序列含 pytest/py.test 可执行名，
      ``python -m pytest`` 形态天然命中）——否则返回 None（回退全量）。
    - 收集目标 = pytest 之后、非旗标、且不紧跟在带值选项后的 token；
      含 shell 控制操作符（含附着重定向/命令替换记号）、或不存在任何收集
      目标 → 返回 None（fail-closed）。
    - 未加引号的多词 ``-k``/``-m`` 表达式（值 token 本身或其紧随 token 为
      and/not/or 连接词）→ 返回 None（fail-closed，code-review item
      554c123ac884）：该形态下表达式其余词会被误判为收集目标，替换后残留
      选项过滤器叠加在 nodeids 子集上（目标用例被 deselect → 回归假通过）。
      加引号的多词值是含空格的单 token，不受影响。
    - 替换：首个收集目标位置放全部 nodeids，其余收集目标删除（保持
      「收集目标并集」语义下的精确子集）；旗标（``-q``/``--junit-xml`` 等）
      逐字保留。
    - 重组形态与输入一致：shell 命令经 shlex.quote 重组，argv 原样列表。

    返回新命令（同形态）；不可替换时返回 None（调用方回退全量）。
    """
    if not subset_nodeids:
        return None
    is_shell = isinstance(cmd, str)
    try:
        tokens = shlex.split(cmd) if is_shell else [str(t) for t in cmd]
    except ValueError:  # noqa: PERF203 — shell 引号非法：不可安全 token 化
        return None

    pytest_idx = None
    for i, t in enumerate(tokens):
        if _is_pytest_invocation(t):
            pytest_idx = i
            break
    if pytest_idx is None:
        return None
    if any(t in _SHELL_OPERATORS for t in tokens):
        return None
    # 命令替换形态（item cccf30d0fcbb）：shlex 不解析命令替换，'$('/反引号
    # 会附着进相邻 token（``pytest $(ls tests/)`` → ['pytest', '$(ls',
    # 'tests/)']，反引号形态同理），上面的 token 精确匹配拦不住；任一 token
    # 含替换记号即按复杂 shell 形态 fail-closed（回退全量）。
    if any("$(" in t or "`" in t for t in tokens):
        return None
    # 附着形态重定向记号（item 5f9b00a4802c）：``2>&1``/``2>/dev/null``/
    # ``&>file`` 等重定向附着在数字/文件名 token 上，shlex 切分后既不命中
    # _SHELL_OPERATORS 的独立 token 精确匹配、也不含替换记号，且不以 ``-``
    # 开头会被下方收集目标判定误收——替换时或被删（静默丢重定向语义），或
    # 挤掉真实收集目标。任一 token 含 ``>``/``<`` 字符即按复杂 shell 形态
    # fail-closed（回退全量）。
    if any(">" in t or "<" in t for t in tokens):
        return None
    # 附着形态控制操作符（code-review item fa2b3b5eab6e）：shlex 不拆分无
    # 空格附着的控制操作符（``pytest tests/; ./check.sh`` → ['pytest',
    # 'tests/;', './check.sh']），``tests/;``/``tests/&&echo``/``tests/|tee``
    # 等既不命中上面的独立 token 精确匹配、也不含上方替换/重定向记号，会被
    # 下方收集目标判定误收——首个误判位置被替换成 nodeids、其余收集目标与
    # 链式检查步骤（mypy 等强制校验）被静默删除 → 定向回归假通过。任一
    # token 含 ``;``/``|``/``&`` 字面即按复杂 shell 形态 fail-closed（回退
    # 全量；``&&``/``||`` 由单字符包含覆盖）。
    if any(op in t for t in tokens for op in (";", "|", "&")):
        return None

    target_indexes = []
    pending_value_opt = None
    for i in range(pytest_idx + 1, len(tokens)):
        t = tokens[i]
        if t.startswith("-") and len(t) > 1:
            pending_value_opt = t if t in _PYTEST_VALUE_OPTIONS else None
            continue
        if pending_value_opt is not None:
            # 带值选项的值（如 ``--junit-xml path`` 的 path）不是收集目标。
            # 未加引号的多词 -k/-m 表达式（item 554c123ac884）：首词被当作
            # 值消费后，其余词会被误判为收集目标——首个误判位置被替换成
            # nodeids、其余被静默删除，命令残留 ``-k slow`` 过滤器叠加在
            # nodeids 子集上（目标用例不匹配即被 deselect，XML 零用例且无
            # 失败仍落 passed → 回归假通过）。合法多词表达式要么以 ``not``
            # 开头（值 token 本身是连接词，按小写精确匹配：大写 ``AND``
            # 等是合法的 -k 关键字过滤器，不误判）、要么值 token 之后紧跟
            # 连接词（大小写不敏感：连接词记号不会是合法收集目标），命中
            # 任一即 fail-closed 回退全量——坏命令在 pytest 层响亮失败，
            # 好过被静默改写成假通过。加引号的多词值经 shlex 后是含空格的
            # 单 token，不命中本判定，子集替换语义保持精确。
            if pending_value_opt in _PYTEST_EXPRESSION_VALUE_OPTIONS and (
                t in _PYTEST_EXPR_CONNECTIVES
                or (
                    i + 1 < len(tokens)
                    and tokens[i + 1].lower() in _PYTEST_EXPR_CONNECTIVES
                )
            ):
                return None
            pending_value_opt = None
            continue
        target_indexes.append(i)

    if not target_indexes:
        # 无既有收集位置参数可「取代」——无法以取代语义精确注入
        #（MUST NOT 尾部追加：并集语义会退化全量），回退全量。
        return None

    first = target_indexes[0]
    shift = len(subset_nodeids) - 1
    out = tokens[:first] + [str(n) for n in subset_nodeids] + tokens[first + 1:]
    for i in reversed(target_indexes[1:]):
        # 插入 nodeids 后，原索引 i 的元素右移 shift 位
        del out[i + shift]
    if is_shell:
        return " ".join(shlex.quote(t) for t in out)
    return out


def run_regression(
    runner, spec, reason: str = "manual", project_root=None, lock_root=None,
    subset_nodeids=None,
) -> RegressionResult:
    """执行一次全量回归（task 3.1，对齐 run_code_review 形态）。

    与 run_code_review 不同：**不经 LLM**——直接按 verify.yaml regression.cmd
    在项目根执行、解析 JUnit XML 并写 `.fenix/regression/last-run.json` 快照
    （core/regression.run_and_write_regression 封装）。本函数是 runner 门面
    转发表中的执行函数：run_id 前缀 ``regression-<epoch>``、结果写完后返回
    RegressionResult 信封。

    参数:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1；仅用
            project_root/logger）。
        spec: 已解析的 RegressionSpec（verify.yaml regression 段）。
        reason: manual / scheduled（写进结果快照供审计，缺省 manual）。
        project_root: 执行根（add-code-review-auto-fix D10）。缺省 None
            回落 ``runner.project_root``（既有调用点零迁移）。code-fix 批
            worker 传 worktree 根——回归命令 cwd 与快照均落 worktree
            （快照不指望出现在主树「测试回归」分面）。
        lock_root: 主机级锁锚定根（D10）。缺省 None。code-fix 批 worker
            传主树根，使 worktree 内回归与主树/其它 worktree 共用同一把
            ``.fenix/full-suite.lock``。
        subset_nodeids: 失败用例子集（add-codefix-targeted-retry 2.1，可选
            nodeid 序列）。仅当项目命令为 pytest 形态且子集非空时生效——以
            失败 nodeids **取代**命令中的既有收集位置参数（如 ``tests/``
            目录），保留 ``-q``/``--junit-xml`` 等非收集旗标；MUST NOT 尾部
            追加（pytest 多位置参数为收集目标并集，追加会静默退化全量）。
            子集为空或命令非 pytest 形态（或无法安全改写）时忽略子集跑
            全量（fail-closed 到现状语义）。锁根/执行根透传语义逐字不变；
            子集替换只发生在门面层（D2：不扩散到 core.regression 原语）。
            子集生效时经 ``run_scope="issues"`` 让快照落定向子集标记
            （add-regression-issues-rerun 2.1，full-suite 门据此不采信），
            回退全量的运行不落标记。

    返回:
        RegressionResult(status=快照状态, snapshot=完整快照)。
    """
    # code-review item 836da131fb71：入口惰性 import 纳入 try 保护——对齐同
    # 文件四条车道守卫先例（run_administrator 57466f94f597 / run_arbiter
    # 2631620c91b8 / run_self_review / run_impl_ocr 5c991d3db365）：
    # core.regression 模块损坏/装配成环时 ImportError 不穿透本车道（调用方
    # code-fix 批循环的调用点均无就近 try），整批救回/重试流程在本车道以
    # 失败 RegressionResult 收口而非异常中断；此刻尚未申领 run_id，run_id
    # 留空、无占位残留。
    try:
        from core.regression import run_and_write_regression
    except Exception as e:
        error = (
            "regression 车道入口模块 import 失败（core.regression）: "
            f"{type(e).__name__}: {e}"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "regression",
                f"regression 入口 import 失败，折算失败信封返回: {error}",
            )
        return RegressionResult(
            run_id="",
            success=False,
            status="import_error",
            error=error,
            snapshot={"status": "import_error", "reason": error},
        )

    run_id = _unique_regression_run_id(runner)
    log = getattr(runner, "logger", None)
    exec_root = project_root if project_root is not None else runner.project_root

    # 申领占位收尾清理（item e6a103d93b91）：_unique_regression_run_id 以
    # O_CREAT|O_EXCL 抢占 run-<run_id>.json 仅作原子申领，`{}` 占位此后
    # 无人回填也无人读（执行链 run_and_write_regression 只写 last-run.json
    # /state.json/.running）——不清理则每次执行永久泄漏一个空占位。此处按
    # 申领处同构拼路径（reg_dir 取 runner.project_root，与 project_root
    # 参数无关），成功/失败/skipped/异常各路径 finally 统一清理；missing_ok
    # 容忍 OSError 回退路径本就未落盘的情况。
    claim_placeholder = (
        runner.project_root / ".fenix" / "regression" / f"run-{run_id}.json"
    )
    try:
        # run_scope（add-regression-issues-rerun 2.1）：仅子集改写实际生效时
        # stamp "issues"——回退全量的运行是真全量，不落标记（门禁可正常采信）
        run_scope = None
        subset = list(subset_nodeids) if subset_nodeids else []
        if subset:
            subset_cmd = _apply_pytest_subset(spec.cmd, subset)
            if subset_cmd is not None:
                spec = dataclasses.replace(spec, cmd=subset_cmd)
                run_scope = "issues"
                if log is not None:
                    log.info(
                        "regression",
                        f"定向子集回归（{len(subset)} 例，取代既有收集目标）",
                    )
            else:
                # 非 pytest 形态 / 无法安全改写 → 忽略子集跑全量（fail-closed）
                if log is not None:
                    log.warning(
                        "regression",
                        "定向子集不可用（非 pytest 形态或无法安全改写收集目标），回退全量回归",
                    )

        try:
            snapshot = run_and_write_regression(
                exec_root,
                spec,
                logger=log,
                lock_root=lock_root,
                run_scope=run_scope,
            )
        except Exception as e:  # noqa: BLE001 — 执行异常兜底为失败快照
            snapshot = {
                "status": "parse_error",
                "cmd": str(getattr(spec, "cmd", "")),
                "output": str(getattr(spec, "output", "")),
                "reason": f"回归执行异常: {e}",
            }
            if log is not None:
                log.error("regression", f"回归执行异常（run {run_id}）: {e}")

        # 语义收窄（code-review b955b21cf40e）：success 仅当回归通过
        # （status == "passed"）为真——failed/timeout 是执行有结果而非回归
        # 通过，旧实现把二者计入 ok 使信封 success=True 与字段字面义相反，
        # 新消费方按 success 判「回归通过」会把失败回归当成功。计数/终态取
        # snapshot 与 status，不依赖 success。
        ok = snapshot.get("status") == "passed"
        status = snapshot.get("status", "parse_error")
        if status == "skipped":
            # 主机级锁未获取等：非成功也非失败（本次未执行）
            return RegressionResult(
                run_id=run_id,
                success=False,
                status=status,
                error=snapshot.get("reason", "skipped"),
                snapshot=snapshot,
            )
        return RegressionResult(
            run_id=run_id,
            success=ok,
            status=status,
            error=snapshot.get("reason", "") if not ok else "",
            snapshot=snapshot,
        )
    finally:
        try:
            claim_placeholder.unlink(missing_ok=True)
        except OSError:
            pass  # 清理失败不吞回归结果（对齐 _delete_admin_disposition 等降级语义）


# ── 自动修复执行（add-code-review-auto-fix，task 6.1-6.3）────────────────
# 结果信封 CodeFixResult 同址 core/agent_runner/result_gate.py（与同族维护型
# run 结果信封收敛，item 08e3c8a68262）；本模块经头部 import 引入，既有导入
# 路径 `from ...maintenance_runs import CodeFixResult` 不变。


def _stderr_tail_summary(stderr_lines, max_lines: int = 3, max_chars: int = 200) -> str:
    """stderr 尾行摘要（evo-code-fix-api-timeout-salvage 1.2，追溯用非判别用）。

    取末尾至多 ``max_lines`` 条非空行、总长截断 ``max_chars``——判别一律读
    ``api_timeout`` 布尔标记（runner 层单源），摘要只进日志/失败记录。
    """
    lines = [str(ln).strip() for ln in (stderr_lines or []) if str(ln).strip()]
    if not lines:
        return ""
    return " | ".join(lines[-max_lines:])[:max_chars]


def _unique_code_fix_run_id(runner, exclude=()) -> str:
    """生成并**原子申领**不冲突的 ``code-fix-<epoch>`` run_id（task 6.2）。

    撞名判据（对齐 _unique_code_review_run_id 的退避形态）：runner 侧在飞
    run_id + 主树 ``.fenix/code-review/fix-out-<candidate>.jsonl`` 残留
    （run 的产物文件落在 worktree，此处以主树残留近似兜底并发窗口）+
    ``exclude`` 额外禁用集（编排器预生成重试轮 run_id 时传入本批已 issued
    的 run_id——重试产物落**同一 worktree**，主树残留判据覆盖不到，同秒
    撞名会让重试轮复用首轮 out 文件、破坏「重试独立文件并集」口径，
    add-code-fix-item-level-progress 2.2）。
    目标已占时追加 ``-<n>`` 退避（n 从 1 起递增）。

    申领即创建（对齐 _unique_code_review_run_id / item e61828a54fda）：
    旧实现只对在飞快照、exclude 集与主树残留做「检查-然后-返回」探测，
    check-then-act 窗口内两个同秒触发的独立入口会同时通过探测、拿到同一
    candidate。现在飞集/exclude 预检通过后，以 ``O_CREAT|O_EXCL`` 抢占主树
    ``fix-out-<candidate>.jsonl``（原子），输者退避下一候选；占位内容为
    合法空 JSON ``{}``（主树 fix-out 无读者按文件聚合，占位不破坏任何消费
    方；真实产物落 worktree 同名路径，不会与占位同文件）。占位仅作申领
    凭据，不回填真实产物——由 run_code_fix 收尾 finally 清理（对齐
    run_regression / item e6a103d93b91），不留空占位。

    申领机制收敛于 _claim_run_path（item b15e0a4af66c），本函数只保留
    base 命名、目录、申领文件名与在飞集/exclude/主树残留探针差异（探针
    含申领文件自身，O_EXCL 申领即裁决，保留探针不改变行为）。
    """
    cr_dir = runner.project_root / ".fenix" / "code-review"
    running = getattr(runner, "_running_agents", None) or {}
    return _claim_run_path(
        runner,
        f"code-fix-{int(time.time())}",
        cr_dir,
        "fix-out-{}.jsonl",
        probe=lambda candidate: (
            candidate in running
            or candidate in exclude
            or (cr_dir / f"fix-out-{candidate}.jsonl").exists()
        ),
    )


def _check_code_fix_artifact(items, out_path: Path) -> str | None:
    """code-fix run 的产物硬门（task 6.2，对齐 _check_repo_code_review_artifact）。

    判据（fail-closed）：
    - ``items`` 为空 → None（调用方前置跳过场景，不重复判定）；
    - ``out_path`` 不存在，或读取抛 OSError，或存在但**零有效行** → 返回失败原因。

    「有效行」与编排侧 ``read_fix_out`` 同口径：非空、可解析为 dict、含
    非空 ``item_id`` 且 ``status ∈ {fixed, skipped}``——「该条处置完了」的
    登记形态。run exit 0 但无产物即判失败，空跑不得当成功。
    """
    if not items:
        return None
    if not out_path.is_file():
        return (
            f"code-fix 产物缺失: 注入清单 {len(items)} 条但 out 文件不存在"
            f"（{out_path}）——run 正常退出但零产物，判失败（fail-closed）"
        )
    valid = 0
    try:
        text = out_path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        # 判存与读取之间权限收紧等读取异常不得穿透 run_code_fix 的
        # 「异常折算为失败信封」收尾，按硬门失败语义折算为失败原因（fail-closed）。
        return (
            f"code-fix 产物读取失败: 注入清单 {len(items)} 条但 {out_path} "
            f"读取异常（{e}），判失败（fail-closed）"
        )
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            # RecursionError 口径（code-review item 2366657aff6a，对齐
            # _extract_terminal_review_rows 既有口径）：fix-out 行由 code-fix
            # agent 自由写出、嵌套深度不可约束，超深嵌套行抛 RuntimeError 系
            # RecursionError，不并入会穿透 run_code_fix「异常折算失败信封」
            # 收尾；损坏/深嵌套行按既有跳过续写语义丢弃，全部不可解析仍落
            # 「零有效行」fail-closed 失败信封，计数口径不变。
            continue
        if (
            isinstance(rec, dict)
            and rec.get("item_id")
            and rec.get("status") in ("fixed", "skipped")
        ):
            valid += 1
    if valid == 0:
        return (
            f"code-fix 产物零有效行: 注入清单 {len(items)} 条但 {out_path} "
            "无一条可解析的 {item_id, status} 行，判失败（fail-closed）"
        )
    return None


def run_code_fix(
    runner,
    worktree_root,
    items: list,
    run_id: str | None = None,
    failure_summary: str = "",
) -> CodeFixResult:
    """执行一次 code-fix（自动修复）run（task 6.1，对齐 run_code_review 形态）。

    与 run_code_review 的差异：**在 worktree 内执行**（cwd=worktree_root，
    agent 可改码）；产物为逐条处置结果 ``fix-out-<run_id>.jsonl``（每行
    ``{item_id, status: fixed|skipped, file}``）；不经台账（核销由编排器在
    合回成功后经 ``core.code_review.mark_resolved`` 驱动）。

    - run_id 前缀 ``code-fix-<epoch>``：运维车道，不占 spec 维度预算、
      不计入每日 agent run 计数（不走 _execute_agent）；
    - 模型解析链（design D1）：agents.models.code-fix 分配优先 → 回退
      agents.models.code-review → 回退 self-review → 回退 administrator →
      再回退 _get_admin_model → 默认网关（缺省即与 code-review 同源）；
    - 产物硬门：注入清单非空而 out 缺失/零有效行 → success=False；
    - ``failure_summary`` 非空时注入 prompt（回归失败重试轮，task 5.6）。

    Args:
        runner: AgentRunner 实例（门面依赖注入，D2b 规则 1）。
        worktree_root: 本批 worktree 根（agent 工作目录）。
        items: 本批台账条目 record 列表（select_batch 产物）。
        run_id: 缺省自动生成（code-fix-<epoch>）。
        failure_summary: 重试轮注入的失败用例摘要（首轮为空）。
    """
    run_id = run_id or _unique_code_fix_run_id(runner)
    # 富指标行墙钟计时起点（evo-add-run-metrics-lane-baseline 1.3）
    _started = time.monotonic()
    wt = Path(worktree_root)
    out_path = wt / ".fenix" / "code-review" / f"fix-out-{run_id}.jsonl"

    # 申领占位收尾清理（item e6a103d93b91，对齐 run_regression 同构形态）：
    # _unique_code_fix_run_id 以 O_CREAT|O_EXCL 抢占主树 fix-out-<run_id>.jsonl
    # 仅作原子申领，`{}` 占位此后无人回填也无人读（真实产物落 worktree 同名
    # 路径，主树占位无消费方）——不清理则每次执行永久泄漏一个空占位。此处按
    # 申领处同构拼路径（cr_dir 取 runner.project_root，与 worktree_root 无关），
    # 成功/失败/异常各路径 finally 统一清理；missing_ok 容忍 OSError 回退路径
    # 本就未落盘的情况。
    claim_placeholder = (
        runner.project_root / ".fenix" / "code-review" / f"fix-out-{run_id}.jsonl"
    )
    try:
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return CodeFixResult(
                run_id=run_id, success=False, error=f"out 目录创建失败: {e}"
            )

        prompt = runner._build_prompt(
            run_id,
            "code-fix",
            detail={
                "items": items,
                "out_path": str(out_path),
                "worktree": str(wt),
                "failure_summary": failure_summary,
            },
        )

        # 模型解析链（D1）：code-fix > code-review > self-review > administrator
        # > _get_admin_model → 默认网关（缺省与 code-review 同源）
        # add-maintenance-lane-provider-failover 3.5：路由 + env + marker +
        # 单次 _run_agent 段收敛进候选环薄封装（role 链全量解析，切换类失败
        # 换下一候选；cwd 仍为本车道 worktree，agent_env 注入改为
        # post_provider_env 后置合并，每候选组装顺序不变量保持）。
        provider_name = None
        model_override = None
        post_provider_env: Dict[str, str] = {}

        # add-agent-env-overrides（2026-09-24 MAX_THINKING_TOKENS 实验）：配置键
        # ``agents.agent_env.code-fix`` 的 per-agent 环境变量注入——本函数只 spawn
        # code-fix run（env 随进程继承给其 Task 子代理），天然不波及其他车道。
        # 背景：glm-5.3-flash thinking 生成是回合耗时大头（09-24 批实测 117/357
        # 消息带 thinking、均 1614 字符、工具执行≈0）。实验定案后若保留须补
        # Dashboard 设置项（fenix-new-config-needs-dashboard-ui）。
        # code-review item 83f9e745e19e：config→agents→agent_env 链逐段
        # isinstance(dict) 校验——中间段被 yaml 误写成真值标量/列表（缩进错误
        # 的常见形态）时，链式 .get 对 str/list 裸调 .get 在最内层 isinstance
        # 兜底之前就抛 AttributeError；外层 try 只有 finally 无 except，异常
        # 穿透 run_code_fix 使整批 code-fix 启动失败。非 dict 段记 WARNING
        # 按空映射继续，使「不阻断维护 run 主流程」的降级口径完整（键缺失/
        # None 仍静默按空映射，同原 ``or {}`` 口径）。
        _cfg = getattr(runner, "config", {}) or {}
        _agents_cfg = _cfg.get("agents") if isinstance(_cfg, dict) else None
        _env_cfg = (
            _agents_cfg.get("agent_env") if isinstance(_agents_cfg, dict) else None
        )
        agent_env = (
            _env_cfg.get("code-fix") if isinstance(_env_cfg, dict) else None
        ) or {}
        for _name, _seg in (
            ("config", _cfg),
            ("config.agents", _agents_cfg),
            ("config.agents.agent_env", _env_cfg),
        ):
            if _seg is not None and not isinstance(_seg, dict):
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.warning(
                        "code-fix",
                        f"{_name} 配置段类型错误（期望 dict，实际 "
                        f"{type(_seg).__name__}），忽略 agent_env 注入",
                    )
        if not isinstance(agent_env, dict):
            # code-review item 21e3783270a2：``or {}`` 只兜住键缺失/None，yaml 误写为
            # 字符串/数字/列表时裸调 .items() 抛 AttributeError，且本处位于任何 try
            # 保护之外（:1995 的 try 只包 _run_agent），整批 code-fix 启动即崩。
            # 对齐 _safe_int（item dc8f109b8b60）的防御降级口径：记 WARNING 按空
            # 映射继续（零注入），不阻断维护 run 主流程。
            _log = getattr(runner, "logger", None)
            if _log is not None:
                _log.warning(
                    "code-fix",
                    f"agents.agent_env.code-fix 配置类型错误（期望 dict，实际 "
                    f"{type(agent_env).__name__}），忽略 agent_env 注入",
                )
            agent_env = {}
        for _k, _v in agent_env.items():
            # code-review item a7505e92d33e：yaml 解析值裸 str() 直转会把布尔
            # 落成 "True"/"False"、浮点落成 "1.0"，与 shell 环境变量惯用形态
            # （小写 true / 整数）不一致——下游工具按字面匹配（期望 "true"/"1"）
            # 会静默不生效。归一口径：bool → "1"/"0"（环境变量最通用真值
            # 形态）；float 可无损整归一时转 int（1.0 → "1"）；int 与字符串
            # 原样透传。
            if isinstance(_v, bool):
                _sv = "1" if _v else "0"
            elif isinstance(_v, float) and _v.is_integer():
                _sv = str(int(_v))
            else:
                _sv = str(_v)
            post_provider_env[str(_k)] = _sv
        if agent_env:
            _log = getattr(runner, "logger", None)
            if _log is not None:
                # 键序列化后再排序（code-review item 8c04020f2ede）：yaml 键类型
                # 混排（如 int 与 str 并存）时裸 sorted 跨类型比较抛 TypeError
                # 穿透组装段，使整批 code-fix 启动失败——留痕观测点不应强于
                # 注入主链容错（下方 str(_k) 同口径），降级为留痕键转 str。
                _log.info(
                    "code-fix",
                    f"agent_env 注入: {sorted(str(k) for k in agent_env)}",
                )

        # 结构化失败签名（evo-code-fix-api-timeout-salvage 1.2）：先于 try 初始化——
        # run_ok 也可能被产物硬门/计数读取置 False（此时 except 未执行），三值须有定义。
        api_timeout = False
        exit_code = None
        stderr_summary = ""
        # _run_agent 抛出路径无 turns（evo-add-run-metrics-lane-baseline 1.3）
        turns = 0
        # evo-add-api-stall-disposition-closeout 1.1：抛出路径 stall stats
        # 零样本语义预置（与上方 turns=0 同款，防 except 收尾路径 NameError）。
        _stall_latency = None
        # evo-add-codefix-conn-error-cooldown 1.3：连接类签名同纪律（非
        # _run_agent 失败异常恒 False/空，硬门/计数失败路径不携带）。
        conn_error = False
        result_text = ""
        # evo-codefix-zero-artifact-stop-loss 1.1：结构化失败类别同纪律——
        # 仅产物硬门零产物失败置 "artifact_missing"（下方硬门块），其余
        # 失败路径（api_error/异常/计数读取失败）保持缺省空串不添噪。
        failure_category = ""
        try:
            # 候选环单源入口（add-maintenance-lane-provider-failover 3.5）
            output, turns, _session_id, usage_info, _stall_latency, provider_name, model_override = _run_lane_agent_with_failover(
                runner,
                run_id=run_id,
                roles=["code-fix", "code-review", "self-review", "administrator"],
                prompt=prompt,
                cwd=wt,
                fallback_model=runner._get_admin_model(),
                spec_name="code-review-fix",
                agent_type="code-fix",
                # 轮次不设限（用户 2026-09-23）：批内条目数大时 800+扩展不够用，
                # 撞上限=整批作废。_run_agent 对 None 跳过强制块；失控兜底由
                # 超时覆盖（timeout_overrides）+ liveness 承担。
                max_turns=None,
                post_provider_env=post_provider_env,
            )
            run_ok = True
            error = ""
        except Exception as e:  # noqa: BLE001 — run 异常兜底为失败信封
            output = ""
            run_ok = False
            error = str(e)
            # 失败收尾样板（provider 回填/信号死法标签/usage 置空）收编进共用
            # 助手 _lane_run_failure_epilogue（item 46483f496847），并补接信号
            # 死法闭集标签（item 5e04c6ed0aeb，对齐其余维护车道——daemon 关停
            # /信号击杀时失败 error 同带闭集标签并计入 spec 维度信号冷却）；
            # spec 键与 _run_agent spec_name 同名空间（"code-review-fix"）。
            error, provider_name, usage_info = _lane_run_failure_epilogue(
                runner, run_id, "code-review-fix", e, error, provider_name)
            # evo-code-fix-api-timeout-salvage 1.2：结构化签名透出——失败记录与
            # 日志携带 api_timeout / exit_code / stderr 摘要，替代仅 str(e) 压扁。
            # api_timeout 判别在 runner 层完成（design D1），此处只读异常布尔标记；
            # 三元全空（非 _run_agent 失败异常）时 error 保持原文不添噪。
            api_timeout = bool(getattr(e, "api_timeout", False))
            exit_code = getattr(e, "exit_code", None)
            stderr_summary = _stderr_tail_summary(getattr(e, "stderr_lines", None))
            # evo-add-codefix-conn-error-cooldown 1.3：conn_error 判别在 runner
            # 层完成（is_code_fix_conn_error 三判据），此处只读异常布尔标记；
            # result_text 原样透传（末次 result 事件文本，供告警 evidence 与
            # 单测）。api_timeout/salvage 判定不读本布尔（design D2 分工）。
            conn_error = bool(getattr(e, "conn_error", False))
            result_text = str(getattr(e, "result_text", "") or "")
            if api_timeout or exit_code is not None or stderr_summary:
                error = (
                    f"{error} [api_timeout={api_timeout} exit_code={exit_code}"
                    + (f" stderr_tail: {stderr_summary}" if stderr_summary else "")
                    + "]"
                )
        finally:
            # dsh 会话归档投递（fix-dsh-tidy-maintenance-lane-hooks 知识结论：
            # 终态投递类挂接必须枚举全部执行面——本直调车道不经 _execute_agent
            # 终态外口，此前漏挂，dsh harness 下每个批条目 run 终态后登记永不
            # 消费、会话永漏归档。对齐 run_administrator/run_arbiter 主 run
            # try finally 先例：getattr 判空防测试替身缺方法；登记无键时内部
            # 静默零动作，异常内部 fail-open 不外冒，不影响终态收尾）。
            _tidy = getattr(runner, "_dsh_session_tidy_on_terminal", None)
            if _tidy is not None:
                _tidy(run_id)

        # token 归账到独立类目（item 4aaad812aa8a，落点/字段形态对齐
        # run_code_review 的收尾段）：成功/失败路径统一落
        # .fenix/cost/code_fix_tokens.json（agent_type=code-fix）。经门面调用
        # （code-review item 4f76ed361dfb，对齐 run_code_review 的
        # _accumulate_code_review_tokens 形态，D2b 规则 2）：直接调模块函数
        # 会绕过 __getattr__，实例属性打桩被静默忽略。
        runner._accumulate_code_fix_tokens(run_id, usage_info)

        # ── 产物硬门（task 6.2）：run exit 0 但 out 缺失/零有效行 → 判失败 ──
        if run_ok:
            gate_err = _check_code_fix_artifact(items, out_path)
            if gate_err is not None:
                run_ok = False
                error = gate_err
                # evo-codefix-zero-artifact-stop-loss 1.1：零产物失败透出结构化
                # 类别（链编排器同指纹止损的计数判别单源）；conn_error 既有
                # 语义不变（本路径恒 False 的现状逐位保持）。
                failure_category = "artifact_missing"
                _log = getattr(runner, "logger", None)
                if _log is not None:
                    _log.error(
                        "code-fix",
                        f"产物硬门拦截: run={run_id} items={len(items)} — {gate_err}",
                    )

        # out 解析（fixed/skipped 计数；skipped 条目由编排器保持 open）
        fixed = skipped = 0
        if run_ok:
            try:
                rows = _read_fix_out_rows(out_path)
            except OSError as e:
                # 硬门判存/读取成功后、计数读取前产物被删/权限收紧等读取异常
                # 不得穿透本函数收尾。此处成功但零计数会与硬门「至少一条有效
                # 行」的保证矛盾（掩盖读取故障），故对齐硬门 fail-closed 语义
                # 折算为失败信封。
                run_ok = False
                error = f"code-fix 产物计数读取失败: {out_path} 读取异常（{e}）"
                rows = []
            # 计数对齐编排侧读口径（code-review item 97e4b7c682d5）：
            # read_fix_out/_split_fix_rows 对同条目多行按「后行覆盖、fixed
            # 优先于 skipped」去重，非 str item_id 行按损坏行丢弃；此处此前
            # 逐行累加，agent 同 run 内对同一条目补写多行（先 skipped 后
            # fixed 的合法更新形态）会重复计数（完成行与指标虚高），非 str
            # item_id 行也被计入而编排侧实际丢弃。fixed 计 distinct 命中行
            # 的条目数（不随末行回退降级），skipped 计末行为 skipped 且不在
            # fixed 集的条目数——与 _split_fix_rows 的 fixed_ids/skip_reasons
            # 分区逐点同义。
            _fix_fixed_ids: set = set()
            _fix_last: dict = {}
            for rec in rows:
                _iid = rec.get("item_id")
                if not isinstance(_iid, str):
                    continue
                if rec.get("status") == "fixed":
                    _fix_fixed_ids.add(_iid)
                _fix_last[_iid] = rec
            fixed = len(_fix_fixed_ids)
            skipped = sum(
                1
                for _iid, rec in _fix_last.items()
                if rec.get("status") == "skipped" and _iid not in _fix_fixed_ids
            )

        # 收尾富指标行（evo-add-run-metrics-lane-baseline 1.3）：含 agent_type/
        # cost_usd，离群初筛按车道分组与成本维度自此可见。产物硬门/计数读取
        # 已定型 run_ok 后才落行，终态与判定一致。
        _log_lane_run_metrics(
            runner,
            run_id=run_id,
            spec_name="code-review-fix",
            agent_type="code-fix",
            started_monotonic=_started,
            turns=turns,
            usage_info=usage_info,
            run_ok=run_ok,
            provider_name=provider_name,
            latency=_stall_latency,
        )

        return CodeFixResult(
            run_id=run_id,
            success=run_ok,
            fixed=fixed,
            skipped=skipped,
            error=error,
            output=output,
            api_timeout=api_timeout if not run_ok else False,
            exit_code=exit_code if not run_ok else None,
            stderr_summary=stderr_summary if not run_ok else "",
            conn_error=conn_error if not run_ok else False,
            result_text=result_text if not run_ok else "",
            failure_category=failure_category if not run_ok else "",
        )
    finally:
        try:
            claim_placeholder.unlink(missing_ok=True)
        except OSError:
            pass  # 清理失败不吞 code-fix 结果（对齐 run_regression 降级语义）


def _read_fix_out_rows(out_path: Path) -> list:
    """读取 out 产物行（dict 列表；损坏行跳过、缺文件返回空）。"""
    rows: list = []
    if not out_path.is_file():
        return rows
    for line in out_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            # RecursionError 口径（code-review item 2366657aff6a）：超深嵌套
            # 行按损坏行同款跳过续写，不穿透读取侧调用点。
            continue
        if isinstance(rec, dict) and rec.get("item_id"):
            rows.append(rec)
    return rows


# ── impl ocr 异步审查车道（add-impl-ocr-parallel-lane，任务 3.1-3.4）──────
#
# 车道 = 维护型 run（对齐 run_code_review/run_regression 形态）：不经
# _execute_agent、不占 spec 预算、不创建 worktree 语义由「自建 detached
# 检出」替代——审的是已 merge-back 的实现分支 head（merge-back 不改分支
# ref，head_commit 即分支最新形态）。与 tester 验证并行启动，join 于
# testing 出口（裁决在 core/pm_engine/dispatch/queue.py 的 join 评估）。

# ocr 可执行文件的默认裸名（包装器 bin/ocr_review.py 以 os.execvp 解析 PATH，
# 裸名可用；随车道消费点迁入本模块，runner.py re-export——D2b 规则 3 先例
# 同 DEFAULT_GATEWAY_MODEL）。
DEFAULT_OCR_BIN = "ocr"


def _impl_ocr_paths(project_root: Path, spec_name: str) -> tuple:
    """车道产物的主树路径三元组 ``(artifact, raw, cursor)``。"""
    vp = Path(project_root) / ".fenix" / "verify-progress" / spec_name
    return (
        vp / "code-review.json",
        vp / "code-review-raw.json",
        vp / "ocr-cursor.json",
    )


def _unique_impl_ocr_run_id(runner, spec_name: str) -> str:
    """车道 run_id：``impl-ocr-<spec>-<epoch>``（前缀登记见 run_files 3.5）。

    code-review item f3ab1cec901b：接入 _claim_run_path（item b15e0a4af66c）
    runs/<candidate>.jsonl 空占位形态（placeholder=None，与 admin/arbiter
    车道同型）——O_CREAT|O_EXCL 申领即裁决，同秒双实例输者退避 ``-<n>``，
    两轮 run 的事件流（start/progress/result + 心跳线程转录）不再交错混排
    同一 jsonl。原「同 spec 车道单飞 + 秒级撞名窗口可忽略；产物写侧原子
    替换后写者覆盖亦无害」的取舍只覆盖产物文件（code-review.json 原子替换），
    覆盖不到 runs 事件流共享。run_id 退避后缀不改变产物写侧行为——产物
    路径由 _impl_ocr_paths 按 spec 派生、与 run_id 解耦。无额外探针：申领
    文件自身占用由 O_EXCL 裁决，历史轮 run 文件落不同 epoch 候选不构成
    冲突（admin/arbiter 同型；不探 verify-progress 产物存在——该产物是
    run 结束写、join 读侧长期比对的持久文件，存在性探针会让后续每一轮
    无界退避）。占位即本 run 事件流载体：claim 后 _write_impl_ocr_run_events
    经 append_run_line 追加（O_APPEND 语义对空占位透明），claim 到首条
    start 事件之间无可抛路径（纯构造 + 写事件内部 fail-open），零事件
    残留窗口与 admin 车道同级。
    """
    runs_dir = Path(runner.project_root) / ".fenix" / "runs"
    return _claim_run_path(
        runner,
        f"impl-ocr-{spec_name}-{int(time.time())}",
        runs_dir,
        "{}.jsonl",
        probe=None,
        placeholder=None,
    )


def _unavailable_artifact(
    spec_name: str,
    branch: str,
    base_commit: str,
    head_commit: str,
    run_id: str = "",
    reason: str = "",
) -> dict:
    """impl-ocr 车道 unavailable 产物缺省构造（code-review item 82141c18e5fe）。

    入口 import 失败 / 非法 spec 名两个早退分支与主流程缺省 ``artifact``
    此前各自内联字段完全相同的字典字面量（共三份），新增产物字段须三处
    同步（漏一处即早退路径产物缺字段、join 读侧比对口径分裂）；收敛为一
    处。早退分支以 ``run_id=""`` 调用（尚未派生 run_id、盘面零写入，由
    调用方既有缺省分支兜底）；主流程缺省 artifact ``reason`` 留空，由各
    失败点显式改写。
    """
    return {
        "status": "unavailable",
        "spec": spec_name,
        "run_id": run_id,
        "kind": "impl-ocr-lane",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fingerprint": {
            "branch": branch,
            "merge_base": base_commit,
            "head_commit": head_commit,
        },
        "review_range": {},
        "llm": {},
        "findings": [],
        "reason": reason,
    }


def _ocr_finding_fingerprint(finding: dict) -> str:
    """finding 指纹：``sha1(path|category|content[:200])``（车道写侧与 join
    读侧共用同一口径，杜绝双实现漂移；对齐 code-review 台账指纹思想）。"""
    path = str(finding.get("path") or finding.get("file") or "")
    category = str(finding.get("category") or "")
    content = str(finding.get("content") or finding.get("description") or "")[:200]
    return hashlib.sha1(f"{path}|{category}|{content}".encode("utf-8")).hexdigest()


def _read_ocr_exclude_patterns(project_root, logger=None) -> list:
    """读项目级 ocr 审查排除域 ``<project_root>/.fenix/ocr-exclude.txt``。

    逐行一条 gitignore 风格 pattern；空行与 `#` 注释行跳过。文件缺失/读失败
    → 空列表（调用方零注入，ocr 命令与无此文件时逐字节一致）。

    含逗号的行拒绝注入（code-review item d28a00f2dac3）：patterns 经
    ",".join 拼成单值下发给 ocr ``--exclude``，ocr 侧按逗号再切分——本身含
    逗号的 gitignore 风格 pattern（如字符类 ``[a,b]``）会被拆成多条错误
    pattern，排除域静默失真且无告警。该文件由部署方编辑、无法约束其不含
    逗号，故读取侧拒绝此类行并 WARNING 留痕（logger 缺省时仅拒绝不告警）。
    """
    try:
        text = (Path(project_root) / ".fenix" / "ocr-exclude.txt").read_text(
            encoding="utf-8"
        )
    except OSError:
        return []
    except ValueError as e:
        # ValueError 口径（code-review item d637cca4c571，对齐
        # _read_admin_disposition/_reconcile_review_batch_plan 的既有防御）：
        # UnicodeDecodeError 属 ValueError 系——排除域文件由部署方编辑、
        # 编码不可约束，含非法 UTF-8 字节时 read_text 直接抛出；不吞会穿透
        # run_impl_ocr 主 try 兜底，把本可「忽略排除域继续审查」的车道整体
        # 折算为 unavailable。编码损坏按 docstring「读失败 → 空列表零注入」
        # 继续，WARNING 留痕（logger 缺省时仅降级不告警）。
        if logger is not None:
            logger.warning(
                "impl-ocr",
                f"ocr-exclude.txt 编码损坏，按空排除域继续（零注入）: {e}",
            )
        return []
    patterns: list = []
    for ln in text.splitlines():
        pat = ln.strip()
        if not pat or pat.startswith("#"):
            continue
        if "," in pat:
            if logger is not None:
                logger.warning(
                    "impl-ocr",
                    "ocr-exclude.txt 含逗号的 pattern 拒绝注入"
                    f"（--exclude 逗号拼接会被 ocr 二次切分）: {pat}",
                )
            continue
        patterns.append(pat)
    return patterns


# ocr 审查背景注入（09-23 忽略标记方案）：代码中 `[fenix-ignore:<item_id>]`
# 注释 = 先前审查已裁决「误报/不值得修」的位置。经 ocr --background 通道告知
# 审查 LLM 该约定（ocr 提示词属外部工具不可改）；无标记时本段对审查无作用。
# 写侧（code-fix agent 打标记）见 agents/code-fix.md「忽略标记」节。
OCR_IGNORE_MARKER_BACKGROUND = (
    "忽略标记约定：代码中形如 `[fenix-ignore:<item_id>] <理由>` 的注释表示该"
    "问题已被先前审查裁决为「误报/不值得修」并说明了理由。你复核某处代码时，"
    "若拟上报的问题与就近标记注释的理由一致，MUST NOT 再上报该问题；仅当代码"
    "演进已使标记理由失效（前提不再成立）时才正常上报。"
)


def _normalize_impl_ocr_findings(comments) -> tuple:
    """ocr 原始报告 comments → 车道产物 findings（宽松解析，design D7）。

    「具体键名以现场跑出的原始报告为准」教训延续：path/file、
    start_line/line、content/description/message 逐级回退；缺 path 的行
    丢弃（无锚点的 finding 对修复轮不可定位）。MUST NOT 抛异常。
    返回 ``(findings, dropped_rows)``：丢弃行数一并返回（code-review
    item 4522528efd80）——行级键漂移（path/file 双双不命中，该工具确有
    漂移前科）若静默全量丢弃，调用点会以 completed+findings=[] 收尾并
    推进游标，与合法真零发现不可区分；调用点据此折算 unavailable。
    """
    out: list = []
    dropped = 0
    if not isinstance(comments, list):
        return out, dropped
    for c in comments:
        if not isinstance(c, dict):
            dropped += 1
            continue
        path = str(c.get("path") or c.get("file") or "").strip()
        if not path:
            dropped += 1
            continue
        try:
            start_line = int(c.get("start_line", c.get("line", 0)) or 0)
        except (TypeError, ValueError):
            start_line = 0
        out.append(
            {
                "path": path,
                "start_line": start_line,
                "category": str(c.get("category") or "general"),
                "severity": str(c.get("severity") or "info"),
                "content": str(
                    c.get("content") or c.get("description") or c.get("message") or ""
                ).strip(),
            }
        )
    return out, dropped


def _carry_forward_ocr_findings(prev_findings, new_findings: list) -> list:
    """上一产物中未裁决 findings 携带进新产物（增量审查防丢失）。

    增量审查只覆盖 cursor 以来的提交，上一轮报告的 findings 不会重现；
    实现者已在 worktree 处置文件上标注 disposition 并经拷回通道覆盖主树
    产物时，disposition ∈ {fixed, rejected} 的视为已裁决不携带；其余
    （未处置/deferred/处置文件缺失）按指纹去重后并入新 findings。已在本轮
    重现的 finding 以新版本为准（不叠加旧注释字段）。
    """
    # 非 dict 元素跳过：与下方 prev_findings 侧 isinstance 防御同口径
    # （对齐 _normalize_impl_ocr_findings 的宽松解析承诺，MUST NOT 抛异常）
    new_fps = {_ocr_finding_fingerprint(f) for f in new_findings if isinstance(f, dict)}
    out: list = []
    if not isinstance(prev_findings, list):
        return out
    for f in prev_findings:
        if not isinstance(f, dict):
            continue
        if f.get("disposition") in ("fixed", "rejected"):
            continue
        if _ocr_finding_fingerprint(f) in new_fps:
            continue
        out.append(dict(f))
    return out


def _read_ocr_cursor(cursor_path: Path) -> str | None:
    """读增量游标 ``last_reviewed_commit``；缺失/损坏/非字符串 → None。"""
    try:
        data = json.loads(cursor_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # RecursionError 口径（code-review item 0e512ab170c5 系列，对齐
        # _read_admin_disposition/_read_arbiter_report）：超深嵌套游标不吞会
        # 在 run_impl_ocr 主 try 内穿透，整条 ocr 车道被折算 unavailable——
        # 返回 None 走既有「游标读不出→回退全量重审」降级。
        return None
    if not isinstance(data, dict):
        return None
    commit = data.get("last_reviewed_commit")
    return commit if isinstance(commit, str) and commit else None


def _write_ocr_cursor(
    cursor_path: Path, commit: str, run_id: str = "", logger=None
) -> None:
    """审查成功后推进游标（原子替换；失败静默——下次回退全量，不影响正确性）。"""
    # 临时名嵌入 run_id（code-review item 272527a1542c）：固定名下双实例
    # 并发 write_text 可交错半写、被对方 os.replace 原子发布。
    tmp = cursor_path.with_name(f".ocr-cursor-{run_id}.json.tmp")
    try:
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            json.dumps(
                {
                    "last_reviewed_commit": commit,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, cursor_path)
    except OSError as e:
        # code-review item edd9ba48cb03：静默语义只覆盖正确性（不推进则下轮
        # 回退全量重审），不覆盖可观测性——持续写失败（权限/磁盘故障）会让
        # 增量审查静默劣化为每轮全量重审且零信号。对齐 _write_lane_provider_
        # marker 写失败 WARNING 留痕先例；logger 缺省 None 时保持原静默。
        if logger is not None:
            logger.warning(
                "agent_runner",
                f"ocr 游标写入失败 {cursor_path}（不影响正确性，下次回退"
                f"全量重审）: {type(e).__name__}: {e}",
            )
    finally:
        # 失败路径退痕（code-review item 9e49b026b1a4，对齐 _append_token_run
        # 的清理形态）：write_text 半写或 replace 失败都不残留 tmp 垃圾文件；
        # 成功发布后 tmp 已不存在，missing_ok 下为 no-op。
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _git_is_ancestor(project_root: Path, ancestor: str, descendant: str) -> bool:
    """``git merge-base --is-ancestor`` 包装（超时/异常一律按非祖先处理）。"""
    try:
        r = subprocess.run(
            ["git", "-C", str(project_root), "merge-base", "--is-ancestor",
             ancestor, descendant],
            capture_output=True, text=True, timeout=15,
        )
        return r.returncode == 0
    except Exception:  # noqa: BLE001 — 游标可用性判定，失败回退全量
        return False


def _remove_impl_ocr_worktree(project_root: Path, wt) -> None:
    """车道 detached 检出清理（remove --force + prune，对齐 serving 手法）。"""
    if wt is None:
        return
    try:
        subprocess.run(
            ["git", "-C", str(project_root), "worktree", "remove", "--force", str(wt)],
            capture_output=True, text=True, timeout=30,
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        # [fenix-ignore:e395a59767e4] prune 已带 "-C", str(project_root) 钉主树仓库（8b4f76fdc 初版即有、此后零改动），审查所指「漏 -C 随线程 cwd 漂移」与现码不符
        subprocess.run(
            ["git", "-C", str(project_root), "worktree", "prune"],
            capture_output=True, timeout=15,
        )
    except Exception:  # noqa: BLE001
        pass


def _accumulate_impl_ocr_tokens(runner, run_id: str, summary) -> None:
    """车道 token 记账（对齐 _accumulate_code_review_tokens 形态，任务 3.1）。

    追加到 ``.fenix/cost/code_review_tokens.json``，agent_type 标注
    ``impl-ocr``。ocr 原始 summary 的 input_tokens **已含** cache_read
    （实测 total_tokens = input + output 闭合），MUST NOT 再叠加
    cache_read_tokens 重复计费。写失败静默降级（观测增强，不阻断车道）。
    """
    try:
        if not isinstance(summary, dict):
            summary = {}
        tokens_json = runner.project_root / ".fenix" / "cost" / "code_review_tokens.json"
        now = datetime.now(timezone.utc)
        # date 统一为日期语义（item f6ba9c4dccef）：此前写 run_id
        # （impl-ocr-<spec>-<epoch>），run_id 另立字段承载（对齐其余归账
        # 函数的 YYYY-MM-DD 口径，按日聚合不再错组）。
        # cost_usd 同 _token_usage_fields 归一口径（code-review item
        # d0423bd766df，共用 _normalize_cost_usd）：畸形值不再直达
        # _append_token_run 的 json.dumps 抛 TypeError、被其 except 收口后
        # 连 token 计数一并丢掉整条记录。
        cost = _normalize_cost_usd(summary.get("cost_usd"))
        entry = {
            "agent_type": "impl-ocr",
            "date": now.date().isoformat(),
            "run_id": run_id,
            "timestamp": now.isoformat(),
            # 经 _safe_int 防御转换（对齐 _token_usage_fields / item
            # dc8f109b8b60）：ocr summary 畸形值回落 0，保住整条记账记录
            "input_tokens": _safe_int(summary.get("input_tokens", 0) or 0),
            "output_tokens": _safe_int(summary.get("output_tokens", 0) or 0),
            "cost_usd": cost,
        }
        _append_token_run(tokens_json, entry)
    except Exception:  # noqa: BLE001 — 记账失败不影响车道结论
        pass


def _write_impl_ocr_run_events(project_root: Path, run_id: str, spec_name: str,
                               events: list) -> None:
    """车道 run jsonl 最小生命周期（时间线可见，不经 _run_agent）。

    events 为 (type, extra_dict) 序列；末行为终态语义由调用方保证
    （result/error 二选一）。写失败静默（观测通道，不阻断车道）。
    """
    try:
        run_file = Path(project_root) / ".fenix" / "runs" / f"{run_id}.jsonl"
        run_file.parent.mkdir(parents=True, exist_ok=True)
        for ev_type, extra in events:
            append_run_line(
                run_file,
                {
                    "type": ev_type,
                    "spec": spec_name,
                    "agent_type": "impl-ocr",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    **(extra or {}),
                },
            )
    except Exception:  # noqa: BLE001
        pass


# ── ocr 车道运行中心跳（fix-ocr-lane-orphaned-state-misfire D1/D2）──────────
# 间隔 MUST 小于 ORPHANED_RUN_GRACE_SECONDS=120s（core/admin_monitor.py，无驱动
# 探针条件①的 run mtime 宽限窗）：45s 留出线程调度与写盘抖动余量——心跳持续
# 刷新 run 转录 mtime → 条件①持续为假 → 车道在跑不再被误判「无驱动」。模块级
# 常量（读在 _start_impl_ocr_heartbeat 调用时而非缺省参数绑定）：测试经
# monkeypatch 缩至亚秒级，套件时长不被真实间隔放大。不引入配置键（D4）。
IMPL_OCR_HEARTBEAT_INTERVAL_SECONDS = 45.0

# 停跳 join 上限（秒）：Event 置位后循环至多再写一条 progress 即退出，正常
# 亚秒返回；上限仅防极端写阻塞拖住车道收尾（观测通道不值得久等）。
IMPL_OCR_HEARTBEAT_JOIN_TIMEOUT_SECONDS = 5.0


def _start_impl_ocr_heartbeat(project_root: Path, run_id: str, spec_name: str,
                              from_commit: str, head_commit: str
                              ) -> tuple[threading.Event, threading.Thread]:
    """启动车道运行中心跳线程，返回 ``(stop_event, thread)``。

    审查子进程运行期间按 ``IMPL_OCR_HEARTBEAT_INTERVAL_SECONDS`` 间隔经既有
    ``_write_impl_ocr_run_events`` 向车道 run 转录追加 ``progress`` 事件
    （review 区间 from/to + 自启动起 ``time.monotonic`` 已用时秒数）。消费
    orphaned_state 无驱动探针条件①（run mtime 宽限窗）：``_has_recent_spec_run``
    因心跳持续为真 → ``spec_is_undriven`` 为假，大 diff 长审查不再误报孤儿；
    探针判定函数本体零改动。daemon 重启心跳自然停止 → 宽限+阈值过后真孤儿
    仍被正常上报（不加任何 ``_ocr_join_wait`` 有意等待豁免，不遮蔽自愈链）。

    调用方收尾 MUST 先 ``stop_event.set()`` + ``thread.join(有上限)`` 停跳、
    再写终态事件（``result``/``error`` 末行后置不变量，D2 顺序；该不变量是
    尽力而为语义——join 超时后仍可能落下迟到的 progress 行，见
    ``_stop_impl_ocr_heartbeat``）。心跳写失败静默
    （``_write_impl_ocr_run_events`` 既有语义，观测通道不阻断车道）。
    daemon=True + try/finally 全覆盖兜底：任何路径漏 set 停跳位也不阻塞进程
    退出（线程泄漏风险的最后防线，见 SPEC Risks）。
    """
    interval = IMPL_OCR_HEARTBEAT_INTERVAL_SECONDS
    started = time.monotonic()
    stop_event = threading.Event()

    def _loop() -> None:
        # Event.wait(interval) 可中断等待：置位即退出（含正在等待的余程），
        # 超时返回 False 才发一条心跳——停跳延迟至多一个间隔。
        while not stop_event.wait(interval):
            _write_impl_ocr_run_events(
                project_root,
                run_id,
                spec_name,
                [(
                    "progress",
                    {
                        "message": "ocr 审查进行中（运行中心跳）",
                        "review_range": {"from": from_commit, "to": head_commit},
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                    },
                )],
            )

    thread = threading.Thread(
        target=_loop, name=f"impl-ocr-heartbeat-{run_id}", daemon=True
    )
    thread.start()
    return stop_event, thread


def _stop_impl_ocr_heartbeat(stop_event: threading.Event | None,
                             thread: threading.Thread | None) -> None:
    """停跳（D2 顺序约束）：置位 + 有上限 join，先于终态事件写入。

    幂等（Event.set 可重入、join 已死线程立即返回），供子进程收尾 finally
    与车道整体 finally 双重调用（意外异常路径同样停跳）。正常路径返回后
    心跳线程不再追加任何 ``progress`` 行，主线程独占写——终态事件保持文件
    末行，归档/worktree 清理也不会被迟到的心跳复活旧文件。

    残余竞窗（尽力而为语义，code-review item 60aa2441f347）：若心跳线程恰
    阻塞在 ``_write_impl_ocr_run_events`` 内超过 join 上限，join 超时返回后
    仍可能落下一条迟到的 progress 行。影响有界：``append_run_line`` 的
    O_APPEND 原子追加保证短行不交错，终态行仍是完整行（只是其后多一行
    progress）；终态末行不变量在该路径下按尽力而为理解。
    """
    if stop_event is not None:
        stop_event.set()
    if thread is not None and thread.is_alive():
        thread.join(timeout=IMPL_OCR_HEARTBEAT_JOIN_TIMEOUT_SECONDS)


def _kill_ocr_process_group(proc: subprocess.Popen) -> None:
    """ocr 审查子进程清场：对独立进程组 SIGTERM→宽限→SIGKILL 杀整棵树。

    code-review item 12df9da4bb5a：spawn 侧 start_new_session=True 独立成组
    （pgid==pid）——bin/ocr_review.py 经 execvp 改名（同 PID）后自身还会并发
    拉起 scan 孙进程（--concurrency），只对组长 kill/SIGTERM 会留下被收养继续
    运行的孙进程孤儿（可能占住 detached worktree 的 git 状态，削弱
    _remove_impl_ocr_worktree 的 --force 清理语义）。对齐仓库既有惯例
    （core/knowledge_backfill.py _kill_process_group、core/regression.py D8、
    core/v2_dev_server.py design D2、core/adjudication_narrative.py，均注明
    「只杀直接子进程会让孙进程存活」）。killpg 失败（进程组已退出）按现状
    静默降级；组长收尸与管道排空仍由调用方的 communicate 负责。

    组长先行退出而孙进程仍持组籍/管道写端时补一刀 SIGKILL：进程组仍有成员
    则 killpg 命中残余孙进程，组已空则 ESRCH 静默——否则调用方 communicate
    会因孙进程未关尽的管道写端读不到 EOF。
    """
    if proc is None:
        return
    # 击杀最后一跳经自保护守卫（add-killpg-self-guard）：start_new_session 下
    # pgid==pid，组长 pid 直传（resolve=False）；守卫拒绝（自身组/非正 pgid）
    # 与组已不存在同样静默，组长收尸与管道排空仍由调用方的 communicate 负责。
    if not guard_killpg(
        proc.pid,
        pal.SIGTERM,
        caller="maintenance_runs._kill_ocr_process_group",
        resolve=False,
    ):
        return  # 组已不存在（组长已自行退出）/守卫拒绝，交还调用方 communicate 收尸
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        guard_killpg(
            proc.pid,
            pal.SIGKILL,
            caller="maintenance_runs._kill_ocr_process_group",
            resolve=False,
        )
    guard_killpg(
        proc.pid,
        pal.SIGKILL,
        caller="maintenance_runs._kill_ocr_process_group",
        resolve=False,
    )


def run_impl_ocr(
    runner,
    spec_name: str,
    branch: str,
    base_commit: str,
    head_commit: str,
) -> dict:
    """实现分支收尾 ocr 审查车道（add-impl-ocr-parallel-lane，任务 3.1-3.4）。

    在 ``head_commit`` 的 detached 检出内跑
    ``bin/ocr_review.py review --from <base> --to <head>``（--concurrency/
    --effort 取配置注入；provider 注入复用 implementer 分配 +
    ``_write_run_ocr_config`` 同源机制，任务 3.2）。产物由框架直写主树
    ``.fenix/verify-progress/<spec>/code-review.json``：

    - ``status`` 白名单 ``completed | unavailable``；unavailable MUST 附
      非空 ``reason``（超时/非零退出/provider 不可达/非 git 仓库/解析失败）；
    - ``fingerprint`` = ``(branch, merge_base, head_commit)``——join 读侧
      fail-closed 的比对键（4.3），MUST 为触发时捕获的指纹而非增量游标；
    - 原始报告副本落同目录 ``code-review-raw.json``（供审计/重解析）。

    增量游标（任务 3.4）：``ocr-cursor.json`` 记 ``last_reviewed_commit``；
    重跑优先 ``--from <cursor>``，cursor 缺失/非 head 祖先回退全量；成功后
    推进游标。fingerprint 不随游标走（join 比对的仍是触发指纹）。

    本函数 **MUST NOT 抛未捕获异常**（任务 3.3）：任何意外异常都折算为
    ``unavailable`` 产物收尾；detached 检出在 finally 中清理。

    运行中心跳（fix-ocr-lane-orphaned-state-misfire 1.1）：审查子进程运行
    期间由后台定时线程（daemon=True + ``threading.Event`` 停跳位，循环
    ``Event.wait`` 可中断）按 ``IMPL_OCR_HEARTBEAT_INTERVAL_SECONDS``（45s，
    小于 orphaned_state 探针条件①的 ``ORPHANED_RUN_GRACE_SECONDS``=120s 宽限，
    留调度抖动余量）经 ``_write_impl_ocr_run_events`` 向车道 run 转录追加
    ``progress`` 事件（review 区间 + 已用时），持续刷新 run 文件 mtime——
    消费 ``spec_is_undriven`` 条件①，车道在跑（无论审查多久）不再被判
    「无驱动」，探针判定函数本体零改动。子进程返回（完成/非零退出/车道
    硬超时）先 ``stop_event.set()`` + ``join(有上限)`` 停跳、再写终态事件
    （``result``/``error`` 末行后置不变量）；try/finally 覆盖一切退出路径，
    停跳后不再有任何 ``progress`` 追加；心跳写失败静默不影响收尾。daemon
    重启心跳自然停止 → 宽限+阈值过后真孤儿仍被正常上报（不加任何
    ``_ocr_join_wait`` 有意等待豁免——该字段无 boot 恢复，重启场景恰恰依赖
    orphaned_state 兜底）。
    """
    # code-review item 5c991d3db365：入口两处惰性 import 纳入 try 保护——
    # 原位于任何 try 之外，模块缺失/装配成环时 ImportError 直接穿透本函数，
    # 违反 docstring「MUST NOT 抛未捕获异常（任务 3.3）」契约。对齐同文件
    # run_arbiter 先例（入口 import 显式 try/except + WARNING 降级，失败
    # 折算信封返回）：此刻尚未派生 run_id、写 run 事件、建检出，提前返回
    # unavailable 产物无占位残留（run_id 留空由调用方既有缺省分支兜底，
    # 同下方非法 spec 名分支口径）。
    _import_target = "core.config"
    try:
        from core.config import ConfigLoader

        # ── spec 名路径分量校验（code-review item 8eb9572741c4，对齐 serving
        # 2c579adb670f 同款守卫，判定单点复用 _spec_name_path_error，先例
        # run_task_track/verdict_evidence 的惰性导入形态）── spec_name 直接内插
        # verify-progress 子目录、runs 事件流文件名（经 run_id）与 verify-serving
        # worktree 目录名，含路径分隔符或 ``..`` 分量的名字会把车道产物与
        # detached 检出引到目标目录之外。上游 add_spec 无字符集约束且存在
        # spec/changes 目录名等旁路，故在任何路径拼点/盘面落点之前按分量拒绝：
        # 不派生 run_id、不写 run 事件、不建检出，折算 unavailable 产物直接
        # 返回（盘面零写入，run_id 留空由调用方既有缺省分支兜底）。
        _import_target = "core.pm_engine.verification.serving"
        from core.pm_engine.verification.serving import _spec_name_path_error
    except Exception as e:
        reason = (
            f"impl-ocr 入口模块 import 失败（{_import_target}）: "
            f"{type(e).__name__}: {e}"
        )
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning(
                "agent_runner",
                f"impl-ocr 车道入口 import 失败，折算 unavailable 产物返回: {reason}",
            )
        return _unavailable_artifact(
            spec_name, branch, base_commit, head_commit, run_id="", reason=reason
        )

    unsafe = _spec_name_path_error(spec_name)
    if unsafe:
        _log = getattr(runner, "logger", None)
        if _log is not None:
            _log.warning("agent_runner", f"impl-ocr 车道拒绝非法 spec 名: {unsafe}")
        return _unavailable_artifact(
            spec_name, branch, base_commit, head_commit, run_id="", reason=unsafe
        )

    run_id = _unique_impl_ocr_run_id(runner, spec_name)
    log = getattr(runner, "logger", None)
    artifact_path, raw_path, cursor_path = _impl_ocr_paths(
        runner.project_root, spec_name
    )
    # 收尾富指标行原料（code-review item a63a9edfa04b）：计时起点自 run_id
    # 派生起计——组装期早退（上方 import 失败/非法 spec 名折算路径，run_id
    # 尚未派生）不落指标行，与 _log_lane_run_metrics「run 未派发不落零贡献
    # 行」口径一致；usage 由成功路径回填 raw summary tokens，失败/超时路径
    # 保持 None → usage 空 dict（零样本语义与既有车道抛出路径一致）。
    _started_monotonic = time.monotonic()
    _ocr_usage = None
    # 缺省失败态（成功路径显式改写）；构造收敛走 _unavailable_artifact
    # （code-review item 82141c18e5fe，与两处早退信封同源）
    artifact: dict = _unavailable_artifact(
        spec_name, branch, base_commit, head_commit, run_id=run_id, reason=""
    )

    # 启动事件 message 先归一再求值（code-review item fc27c4e22a36）：切片
    # 的 base_commit/head_commit 若为 None/非字符串，TypeError 在本函数主
    # try 之前、调用方帧内就抛出，_write_impl_ocr_run_events 的内部兜底
    # try 够不着——直接穿透违反 docstring「MUST NOT 抛未捕获异常（任务
    # 3.3）」契约，既不落 unavailable 产物也不清理现场。str(x or "") 归一
    # 后任何入参形态都只走既有折算收尾（f-string 内插 branch 对 None 本就
    # 不抛，归一只针对切片点）。
    _start_message = (
        f"ocr 车道启动: {branch} "
        f"{str(base_commit or '')[:8]}..{str(head_commit or '')[:8]}"
    )
    _write_impl_ocr_run_events(
        runner.project_root,
        run_id,
        spec_name,
        [("start", {"message": _start_message})],
    )

    wt = None
    heartbeat = None  # (stop_event, thread)；审查子进程运行期非 None
    lane_done = None  # threading.Event；登记进排水集合后由本线程收尾时 set
    cursor_advance_pending = False  # 成功路径置位；尾段主产物落盘成功后才推进游标
    try:
        # ── provider 注入（任务 3.2）：复用 implementer 分配 + 同源 _write_run_ocr_config ──
        env_overrides: Dict[str, str] = {"FENIX_OCR_BIN": DEFAULT_OCR_BIN}
        assignment = runner._get_agent_model_assignment("implementer")
        if assignment:
            provider, model_override = assignment[0]
            ocr_home = runner._write_run_ocr_config(provider, model_override)
            if ocr_home is not None:
                env_overrides["FENIX_OCR_HOME"] = str(ocr_home)
            artifact["llm"] = {
                "provider": provider.get("name"),
                "model": model_override,
            }

        # ── detached 检出（审的是分支 head；非 git 仓库在此折算 unavailable）──
        serving_root = runner.project_root / ".fenix" / "verify-serving"
        serving_root.mkdir(parents=True, exist_ok=True)
        # [fenix-ignore:4744b99d2ffd] serving_reclaim 已核实不构成误回收：判据③活进程扫 /proc cwd/argv，审查子进程 Popen cwd 即本检出、存活期覆盖整个审查窗口，spawn 前窗口由判据④600s mtime 宽限覆盖，判定异常一律 fail-safe 保留。
        wt = serving_root / f"ocr-{run_id}"
        r = subprocess.run(
            ["git", "-C", str(runner.project_root), "worktree", "add", "--detach",
             str(wt), head_commit],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            artifact["reason"] = (
                f"车道 detached 检出失败（head={head_commit[:8]}）: "
                f"{(r.stderr or r.stdout).strip()[-300:]}"
            )
        else:
            # ── 增量游标（任务 3.4）：cursor 缺失/非祖先回退全量 ──
            from_commit = base_commit
            incremental = False
            cursor = _read_ocr_cursor(cursor_path)
            if (
                cursor
                and cursor != head_commit
                and _git_is_ancestor(runner.project_root, cursor, head_commit)
            ):
                from_commit = cursor
                incremental = True
            artifact["review_range"] = {
                "from": from_commit,
                "to": head_commit,
                "incremental": incremental,
            }

            # ── 上一产物 findings 预读（carry-forward 供成功路径合并）──
            prev_findings: list = []
            try:
                prev = json.loads(artifact_path.read_text(encoding="utf-8"))
                if isinstance(prev, dict) and isinstance(prev.get("findings"), list):
                    prev_findings = prev["findings"]
            except (OSError, ValueError, RecursionError):
                # RecursionError 口径（code-review item 0e512ab170c5 系列）：超深
                # 嵌套产物不吞会穿透主 try 把整车道折算 unavailable——置空走
                # 既有「上一产物读不出→空 carry-forward 继续」降级。
                prev_findings = []

            # ── 跑 ocr（硬超时 = 车道级 impl_code_review_lane_timeout_sec，任务 3.3）──
            # GIT_DIR/GIT_WORK_TREE 钉住 detached worktree：ocr 的仓库发现在
            # linked worktree（.git 为文件）里会漂移到主检出（实测：实现者
            # 收尾审查在 worktree 直跑时 --from 被归一成与主树 HEAD 的
            # merge-base，审查区间整体漂到 main 侧），显式 env 钉住后 git
            # 子命令一律解析回本 wt。
            env_overrides["GIT_DIR"] = str(wt / ".git")
            env_overrides["GIT_WORK_TREE"] = str(wt)
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                # 绝对路径钉主树 wrapper（code-review item 8739f31ce7e1）：cwd 已
                # 切到 detached worktree，相对路径会依赖被审分支恰好携带该脚本，
                # 分支基线落后/路径调整即 rc=2 can't open file 且归因失真。
                sys.executable,
                str(runner.project_root / "bin" / "ocr_review.py"), "review",
                "--from", from_commit,
                "--to", head_commit,
                "--concurrency",
                str(ConfigLoader.get_impl_code_review_concurrency(runner.config)),
                "--effort", ConfigLoader.get_impl_code_review_effort(runner.config),
                "--format", "json",
                "--output", str(raw_path),
            ]
            # 项目级排除域（09-23 误报治理）：`.fenix/ocr-exclude.txt` 存在且
            # 含有效行（非空、非 `#` 注释）时逐行拼成逗号分隔串，经 ocr
            # `--exclude`（gitignore 风格，与 rule.json excludes 合并）下发；
            # 文件缺失/空 → 零注入（命令与现状逐字节一致）。
            exclude_patterns = _read_ocr_exclude_patterns(
                runner.project_root, getattr(runner, "logger", None)
            )
            if exclude_patterns:
                cmd += ["--exclude", ",".join(exclude_patterns)]
            # 忽略标记约定（09-23）：常驻注入，告知审查 LLM [fenix-ignore:*]
            # 注释的语义——先前裁决过的位置不再重报。
            cmd += ["--background", OCR_IGNORE_MARKER_BACKGROUND]
            # ── 运行中心跳（fix-ocr-lane-orphaned-state-misfire 1.1）：子进程
            # 运行期唯一启跳（elapsed 自子进程启动起计）；返回/超时先停跳再
            # 走分类收尾，终态事件保持末行后置（1.2 顺序约束）。──
            heartbeat = _start_impl_ocr_heartbeat(
                runner.project_root, run_id, spec_name, from_commit, head_commit
            )
            # planned-restart-drain B：审查子进程 Popen 化 + 在飞登记进排水
            # 集合——按 Popen 句柄跟踪（wrapper execvp 改名不受影响，同 PID），
            # 规划性重启排水等待本车道完成或超窗有序终止，不再被当无主回收。
            # lane_done 由本线程在全函数收尾（产物+终态事件落盘）后 set，供
            # shutdown 收口 bounded 等待车道落终态，daemon 不至先于终态退出；
            # 排水登记随 set 一同在函数尾段 finally 注销（终态落盘前车道保持
            # 对 running_lane_ids/排水收口可见）。
            # 登记 API 为 planned-restart-drain 2.1 新增：旧测试替身/第三方
            # runner 缺该方法时按未登记处理（行为同现状）。
            lane_done = threading.Event()
            proc = pal.spawn_detached(
                cmd,
                cwd=str(wt),
                env={**os.environ, **env_overrides},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # code-review item 12df9da4bb5a：独立进程组（pgid==pid）——
                # bin/ocr_review.py 自身会并发拉起 scan 孙进程（--concurrency），
                # 硬超时/异常/排水清场用 _kill_ocr_process_group 杀整棵树，杜绝
                # 「只杀直接子进程会让孙进程存活」（仓库惯例：regression D8、
                # v2_dev_server design D2、knowledge_backfill 等）。
                new_session=True,
            )
            _register_lane = getattr(runner, "register_lane_process", None)
            if callable(_register_lane):
                try:
                    _register_lane(run_id, proc, lane_done)
                except BaseException:
                    # 注册失败同理收尸：进程已启动，不 kill 会以孤儿形态继续
                    # 运行占用资源——进程组清场+reap 后上抛（外层折算
                    # unavailable）。
                    _kill_ocr_process_group(proc)
                    try:
                        proc.communicate(timeout=10)
                    except Exception:
                        pass
                    raise
            try:
                try:
                    # code-review item 1c7c7ca67dc1：硬超时阈值一次读取入局部
                    # 变量，communicate 与超时文案共用同一值——runner.config
                    # 可被 Dashboard 运行时改写，超时命中后二次重读会让
                    # unavailable 产物报告的阈值与实际执行的窗口不一致，误导归因。
                    lane_timeout = ConfigLoader.get_impl_code_review_lane_timeout_sec(
                        runner.config
                    )
                    _proc_out, _proc_err = proc.communicate(timeout=lane_timeout)
                    timed_out = False
                except subprocess.TimeoutExpired:
                    # 车道硬超时：对齐 subprocess.run 语义（进程组清场+reap 后
                    # 不再使用 stdout/stderr，reason 走硬超时文案）
                    _kill_ocr_process_group(proc)
                    try:
                        proc.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    proc = None
                    timed_out = True
                except BaseException:
                    # 意外异常（如 MemoryError）中断 communicate：进程仍存活，
                    # 先进程组清场+reap 收尸再上抛（外层折算 unavailable）——
                    # 否则审查子进程以孤儿形态继续运行占用资源。
                    _kill_ocr_process_group(proc)
                    try:
                        proc.communicate(timeout=10)
                    except Exception:
                        pass
                    raise
            finally:
                # 完成/非零退出/硬超时/意外异常四路同收口：停跳后本线程独占
                # 写（幂等，车道整体 finally 二次调用无害）。排水登记不在此
                # 注销——此刻终态（产物+事件）尚未落盘，提前注销会让 shutdown
                # 落在持久化窗口内时不再等待车道收尾；注销随 lane_done.set()
                # 一同延迟到函数尾段 finally。
                _stop_impl_ocr_heartbeat(*heartbeat)

            if timed_out:
                # code-review item 1c7c7ca67dc1：复用 communicate 处一次读取的
                # lane_timeout，不再二次重读配置（保证产物记录与实际执行一致）。
                artifact["reason"] = (
                    f"车道硬超时（>{lane_timeout}s，verify."
                    f"impl_code_review_lane_timeout_sec）"
                )
            elif proc.returncode < 0:
                # planned-restart-drain D3：负返回码 = 被信号终止（重启排水超窗
                # SIGTERM / SIGKILL 收口）——落 unavailable 终态并写明信号语义，
                # 重启后归档与无主回收逻辑不再误判。
                artifact["reason"] = (
                    f"车道进程被信号终止（signal={-proc.returncode}，"
                    f"重启排水超窗/关停收口）"
                )
            elif proc.returncode != 0:
                artifact["reason"] = (
                    f"ocr 非零退出（rc={proc.returncode}）: "
                    f"{(_proc_err or _proc_out or '').strip()[-400:]}"
                )
            else:
                raw = None
                try:
                    raw = json.loads(raw_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, RecursionError):
                    # RecursionError 口径（code-review item e381f455f600，对齐
                    # 上方上一产物读点与 _read_ocr_cursor）：ocr 工具写出的
                    # 报告嵌套深度不可约束，超深嵌套不并入会穿透主 try，归因
                    # 混叠成「车道内部异常」——置 None 走既有「原始报告缺失
                    # 或不可解析」分支，终态判定与游标安全不变。
                    raw = None
                if not isinstance(raw, dict):
                    artifact["reason"] = (
                        "ocr 原始报告缺失或不可解析（exit 0 但无有效 JSON）"
                    )
                else:
                    # code-review item 344865ecda82：顶层键 comments 无回退也无
                    # 缺失告警（对照 finding 级键名 path/file、start_line/line、
                    # content/description/message 的多级回退；_normalize 的注释
                    # 自述「具体键名以现场跑出的原始报告为准」，外部 ocr 工具
                    # 格式确有漂移前科）——comments 缺失/漂移时 raw.get 返回
                    # None、_normalize 返回空列表，artifact 会以 completed+
                    # findings=[] 收尾并推进游标，本轮审查区间被记「零发现」，
                    # 漂移期间真实缺陷永久漏审。合法 comments 列表（含空的
                    # []，零发现本属合法结果）不在拦截面；否则按「报告不可
                    # 解析」同门折算 unavailable（reason 注明缺 comments 键），
                    # 游标不置位，下轮回退全量重审本区间。
                    if not isinstance(raw.get("comments"), list):
                        artifact["reason"] = (
                            "ocr 报告不可解析（exit 0 但无合法 comments 列表"
                            "——顶层键缺失或漂移），本区间留待重审"
                        )
                    else:
                        # ── 成功路径：规范化 findings + carry-forward + 记账 ──
                        # 游标推进不在此处就地执行（code-review item 9201a12579c2）：
                        # 先推游标后落盘时，主产物落盘失败会留下「游标已越过本区间、
                        # code-review.json 仍是上一轮陈旧内容」的盘面，本区间发现
                        # 永久漏审；改为置位延迟到尾段，主产物 durable 后才推进，
                        # 保证「游标前移 ⇒ 本轮结果已 durable」。
                        findings, dropped_rows = _normalize_impl_ocr_findings(
                            raw.get("comments")
                        )
                        if not findings and dropped_rows:
                            # code-review item 4522528efd80：comments 是非空
                            # 列表但行级键漂移（path/file 双双不命中）或行非
                            # 对象，全部行被丢弃——照旧 completed+findings=[]
                            # 收尾并推进游标会把本区间永久记「零发现」、真实
                            # 缺陷漏审。与上方顶层键漂移（item 344865ecda82）
                            # 同门折算 unavailable（reason 注明行级键不可解
                            # 析），游标不置位，下轮回退全量重审本区间；合法
                            # 真零发现（comments=[] → dropped_rows=0）不受影响。
                            artifact["reason"] = (
                                f"ocr 报告不可解析（comments {dropped_rows} 行均"
                                "缺可定位 path/file 键或非对象行——行级键漂移），"
                                "本区间留待重审"
                            )
                        else:
                            if dropped_rows and log is not None:
                                # 部分行漂移丢弃：报告整体仍可解析，不折算
                                # unavailable（避免过宽作废可定位发现），仅
                                # WARNING 留痕供观测漂移前科工具的格式变化。
                                log.warning(
                                    "agent_runner",
                                    f"impl-ocr 报告 {dropped_rows} 行缺可定位"
                                    f"path/file 键被丢弃（run {run_id}）",
                                )
                            findings.extend(
                                _carry_forward_ocr_findings(prev_findings, findings)
                            )
                            artifact["status"] = "completed"
                            artifact["findings"] = findings
                            artifact["reason"] = ""
                            _ocr_usage = raw.get("summary")
                            _accumulate_impl_ocr_tokens(runner, run_id, _ocr_usage)
                            cursor_advance_pending = True
    except Exception as e:  # noqa: BLE001 — 车道内部异常折算 unavailable（任务 3.3）
        artifact["status"] = "unavailable"
        artifact["reason"] = f"车道内部异常: {type(e).__name__}: {e}"
        if log is not None:
            try:
                log.warning(
                    "agent_runner",
                    f"impl-ocr 车道内部异常（run {run_id}）: "
                    f"{type(e).__name__}: {e}",
                )
            except Exception:  # noqa: BLE001 — logger 抛错不顶替折算信封（任务 3.3）
                pass
    except BaseException as e:  # noqa: BLE001 — BaseException 穿透同样折算收尾（code-review item 67a6a431c7d8）
        # KeyboardInterrupt/SystemExit 等 BaseException（如 register_lane_process
        # 失败分支显式 raise、线程内 sys.exit）原会越过 except 与尾段：artifact
        # 不落盘（join 读侧读旧产物）、lane_done 永不 set（重启排水收口退化为
        # 盲等超窗）、unregister_lane_process 不执行（登记泄漏）。折算状态后
        # 重抛，产物落盘与 lane_done 注销由 finally 保证执行（兑现 docstring
        # 「任何意外异常都折算为 unavailable 产物收尾」的承诺）。
        artifact["status"] = "unavailable"
        artifact["reason"] = f"车道内部异常: {type(e).__name__}: {e}"
        if log is not None:
            try:
                log.warning(
                    "agent_runner",
                    f"impl-ocr 车道 BaseException 穿透（run {run_id}）: "
                    f"{type(e).__name__}: {e}",
                )
            except Exception:  # noqa: BLE001 — logger 抛错不顶替折算信封（任务 3.3）
                pass
        raise
    finally:
        # 停跳兜底（1.2 全路径覆盖）：心跳启动后任何未预期异常路径（含降级
        # unavailable 各分支）都先停跳，再清理 worktree——归档/清理不会被
        # 迟到的 progress 复活旧文件。心跳未启动（前置分支失败）时为 no-op。
        if heartbeat is not None:
            _stop_impl_ocr_heartbeat(*heartbeat)
        _remove_impl_ocr_worktree(runner.project_root, wt)

        # ── 尾段自原函数尾位置移入 finally（code-review item 67a6a431c7d8）：
        # BaseException 穿透主 try 时原位置尾段整体被跳过——产物不落盘、
        # lane_done 永不 set、排水登记泄漏；移入后全退出路径都执行收尾。
        # ── 产物原子落盘（unavailable/completed 两条路径都写，join 读侧以文件为准）──
        # planned-restart-drain B：落盘→终态事件→收尾日志整段包 try/finally——
        # 尾段任何退出路径（含收尾日志等调用抛错）都保证 set lane_done 并注销
        # 排水登记：set 使 terminate_lane_processes 的 bounded 等待不盲等，注销
        # 放在同一 finally 让登记与「终态已 durable」同生命周期（此前在
        # communicate 返回即注销，持久化窗口内车道对排水收口不可见）。finally
        # 只做收尾不吞异常，既有错误传播行为不变。
        try:
            artifact_persisted = True
            # 临时名嵌入 run_id（code-review item 272527a1542c）：固定名下
            # 双实例并发 write_text 可交错半写、被对方 os.replace 原子发布。
            tmp = artifact_path.with_name(f".code-review-{run_id}.json.tmp")
            try:
                artifact_path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(
                    json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                os.replace(tmp, artifact_path)
            except (OSError, ValueError, TypeError) as e:
                # ValueError/TypeError 口径（code-review item 6ba363221d7c，
                # 对齐 _read_admin_disposition 的 ValueError 防御先例）：
                # findings 原样保留 ocr 报告文本，报告 JSON 的 \udXXX 孤代理
                # 经 json.loads 还原后，dumps(ensure_ascii=False) 的结果在
                # write_text 编码 utf-8 时抛 UnicodeEncodeError（ValueError 系，
                # 非 OSError）；dumps 对不可序列化异型抛 TypeError。任一命中
                # 按落盘失败收尾（artifact_persisted=False），终态事件与日志
                # 照常写、不向调用方上抛，兑现函数头「MUST NOT 抛未捕获异常」
                # 契约（任务 3.3）。
                artifact_persisted = False
                if log is not None:
                    log.warning(
                        "agent_runner", f"impl-ocr 产物落盘失败（run {run_id}）: {e}"
                    )
            finally:
                # 失败路径退痕（对齐 _write_ocr_cursor/_append_token_run 的清理
                # 形态）：write_text 半写或 replace 失败都不残留 tmp 垃圾文件；
                # 成功发布后 tmp 已不存在，missing_ok 下为 no-op。
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

            _write_impl_ocr_run_events(
                runner.project_root,
                run_id,
                spec_name,
                [
                    (
                        "result",
                        {
                            "status": artifact["status"],
                            "findings": len(artifact["findings"]),
                            "reason": artifact["reason"],
                            # 落盘失败时 status 取内存值，可能与磁盘实况（旧内容
                            # 或缺失）不一致（code-review item 74189e02c2fa）：
                            # 补布尔标记供时间线读者判别，不改变既有 status 语义。
                            "artifact_persisted": artifact_persisted,
                        },
                    )
                ],
            )
            # 游标推进（code-review item 9201a12579c2）：仅在主产物成功落盘后执行
            # ——落盘失败（artifact_persisted=False）不推进，下轮回退全量重审本
            # 区间，保持 _write_ocr_cursor「失败不影响正确性」的单向安全语义。
            if cursor_advance_pending and artifact_persisted:
                _write_ocr_cursor(cursor_path, head_commit, run_id, logger=log)
            if log is not None:
                try:
                    log.info(
                        "agent_runner",
                        f"impl-ocr 车道完成（run {run_id}）: "
                        f"status={artifact['status']} "
                        f"findings={len(artifact['findings'])}",
                    )
                except Exception:  # noqa: BLE001 — 收尾日志失败不穿透（任务 3.3）
                    pass
            # 收尾富指标行（code-review item a63a9edfa04b，车道终态指标行验收
            # 口径：_log_lane_run_metrics 收尾咽喉）——impl-ocr 车道此前经
            # LLM 消耗（_accumulate_impl_ocr_tokens 有 token 归账）却从不写
            # 带 agent_type 的终态富指标行，离群初筛按车道分组与终态维度对本
            # 车道持续失明。终态（产物落盘+result 事件）定型后才落行，终态与
            # 判定一致；usage 取 raw summary 的 tokens——ocr 口径 input_tokens
            # 已含 cache_read（_accumulate_impl_ocr_tokens 同判），原样透传
            # 不再叠加 cache 键防重复计费；turns 本车道无轮次概念（单次审查
            # 子进程）恒 0。调用包防护：本车道承诺「MUST NOT 抛未捕获异常」，
            # 指标行落盘失败只 WARNING 不顶替终态收尾。
            try:
                _log_lane_run_metrics(
                    runner,
                    run_id=run_id,
                    spec_name=spec_name,
                    agent_type="impl-ocr",
                    started_monotonic=_started_monotonic,
                    turns=0,
                    usage_info=_ocr_usage if isinstance(_ocr_usage, dict) else {},
                    run_ok=artifact["status"] == "completed",
                    provider_name=(artifact.get("llm") or {}).get("provider"),
                )
            except Exception as _metrics_e:  # noqa: BLE001 — 指标行不阻断收尾
                if log is not None:
                    log.warning(
                        "agent_runner",
                        f"impl-ocr 车道收尾指标行落盘失败（run {run_id}）: "
                        f"{type(_metrics_e).__name__}: {_metrics_e}",
                    )
        finally:
            # 产物+终态事件均已落盘（或尾段异常退出），通知 shutdown 收口本车道
            # 终态就绪并注销登记（terminate_lane_processes 据此 bounded 等待，
            # 不再盲等；注销幂等）。
            if lane_done is not None:
                lane_done.set()
            _unregister_lane = getattr(runner, "unregister_lane_process", None)
            if callable(_unregister_lane):
                # 注销包防护（code-review item 54412e36346b）：此刻产物与终态
                # 事件均已落盘，注销若抛错会从 finally 穿透顶替在飞异常逃逸
                # 到 join 评估侧，违反 docstring「MUST NOT 抛未捕获异常」契约
                #（任务 3.3）——bundled 实现（runner.py unregister_lane_process
                # 为 dict.pop）不抛，但替身/第三方 runner 的该回调无此保证；
                # 对齐上方 register 失败分支的防护口径只记 WARNING，不影响
                # 已落盘的终态。
                try:
                    _unregister_lane(run_id)
                except Exception as e:
                    if log is not None:
                        log.warning(
                            "agent_runner",
                            f"impl-ocr 车道注销排水登记失败（run {run_id}）: "
                            f"{type(e).__name__}: {e}",
                        )

    return artifact
