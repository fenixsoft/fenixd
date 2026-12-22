"""core.dashboard.data.admin_actions — Administrator/SPEC 写操作（admin_actions 组）。

refactor-dashboard-data-module D3 分组：本模块承载 admin 写操作职责域。
请求信号（admin invoke / run cancel / scheduling kick / approve push）、
冻结/解冻、晋升/回拨/重新评审、定时拾取、预算覆盖。

主树散件根治族（evo-stray 系列的主树 git 写执行器）已拆出 admin_stray_wip.py
（code-review item 2b295d77482e，D3 分组惯例），本模块顶部 re-export 全部
迁出符号兼容旧导入路径。
"""

import json
import logging
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

# 冻结前缀与「原状态 X」解析单点（add-spec-scheduling-controls D4）。
# env 豁免字段与纯函数顶层单点导入（grant_env_exemption 写路径与
# _env_exemption_candidates / _write_env_exemptions_state 共用；函数内不再
# 局部重复导入，消除双点漂移面——code-review item 0146da4fe51e。零使用的
# scenario_definition_hash 不再导入）。
from core.state_machine import (
    FREEZE_ERROR_PREFIX,
    parse_orig_status,
    parse_utc,
    START_AFTER_MANUAL,
    BUDGET_MANUAL_RESET_BASELINE_FIELD,
    JUDGE_CAP_EXEMPT_USED_FIELD,
    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD,
    JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD,
    SCENARIO_REVISION_COUNT_FIELD,
    SCENARIO_REVISION_MAX_COUNT,
    SCENARIO_REVISION_PENDING_FIELD,
    ENV_EXEMPTIONS_FIELD,
    ENV_EXEMPTION_MAX_ENTRIES,
    parse_env_exemptions,
    serialize_env_exemptions,
    scenario_fail_signature_body,
)

# 跨组引用（D4：叶子→中枢，直接导入无环）
from .state import normalize_bool_flag, parse_state

# 标准 logging → Fenix ``(tag, msg)`` 双参口径适配单源（code-review item
# fa5e403e58d1：原 _AdminStoreTagLogger 内联与 admin_stray_wip._StashGuardTagLogger
# 同形态，收敛至数据组共享日志基建）。
from ._logutil import TagLoggerAdapter

# run 归属全等匹配（add-freeze-stop-inflight-agents 4.4：running_run_ids_for_spec
# 与 daemon 消费方共用——run_spec_part 已剥 agent 前缀与 -a<n>/-r<n>/时间戳）
from core.agent_runner.run_files import run_spec_part

# 托管态判定（add-freeze-stop-inflight-agents 4.3/5.1：request_spec_delete 前置
# 校验 daemon 未托管时信号无人消费——模块顶层导入使单测可 patch 该绑定）
from core.fenix_session import hosting_state as _hosting_state

# env 归因证据门单源下沉中性模块 core.verdict_check（code-review item
# 2f6a1abab82a）：纯判定函数无状态无 IO，验证引擎核心（pm_engine
# escalation）与 dashboard 处置层共用；依赖方向改为 dashboard → 中性模块，
# 解除原先验证引擎核心反向依赖本层的层次倒置。此处 re-export 兼容既有
# 导入路径（tests 等）。
from core.verdict_check import (  # noqa: F401
    ENV_ATTR_DECODE_MARKERS,
    ENV_ATTR_FRAME_FEED_MARKERS,
    ENV_ATTR_MEDIA_VOCAB,
    env_attribution_evidence_gate,
)

# fix-deferred-findings CYC-1：request_admin_invoke 与 ADMIN_INVOKE_REQUEST
# 已迁入中性模块 core.signals（pm_engine 侧消费点不再反向 import
# dashboard.data），此处 re-export 保住既有门面导入路径。
# fix-scheduling-kick-single-slot：write_scheduling_kick 亦在 core.signals，
# admin_actions 委托它写目录形态的唤醒信号；validate_scheduling_kick_spec
# 复用为 reset_verification 删除路径的 spec 形态白名单（code-review item
# a1e09f8181cd，与 kick 写入路径同防线）。
from core.signals import (  # noqa: F401
    ADMIN_INVOKE_REQUEST,
    SCHEDULING_KICK_DIR,
    request_admin_invoke,
    validate_scheduling_kick_spec,
    write_scheduling_kick,
)

CANCEL_RUN_REQUEST = ".fenix/cancel_run_request.json"

# 裁决动词的失败留痕通道（code-review item 7e377b667b7b）：旧的
# `except Exception: pass` 把调度唤醒信号/幂等标记复位失败静默吞掉——
# 丢 kick 会让 deferred start_after 滞留无迹，丢标记复位会让预算告警被
# token_budget 幂等门永久静默。统一 WARNING 留痕 + 步骤后缀如实回显。
logger = logging.getLogger("fenixd.dashboard.admin_actions")


def _atomic_write_request(req_path: Path, payload: dict, tmp_prefix: str) -> tuple:
    """原子写请求信号文件并回读校验写入归属（code-review item 2e9c8ab94e5d）。

    调用方先 ``req_path.exists()`` 判冲突、再 mkstemp+os.replace 写入，两步
    之间无锁；dashboard HTTP 服务多线程下，并发双请求可同时通过存在性
    检查，后写者 os.replace 静默覆盖先写者且两侧均返回 ok，先写请求丢失
    无迹。本辅助给 payload 附加唯一 ``write_id``（uuid4 hex；created 为
    isoformat 微秒级但同进程双请求理论上仍可能重复，不用作归属判据），
    replace 后立即回读文件比对：write_id ≠ 本次值即被并发后写者覆盖。

    消费方（Fenix Harness ``_consume_request_file`` 及各 ``_check_*``）按宽松
    ``payload.get`` 解析，新增字段无害。单请求路径行为完全不变：回读即
    本次值（或回读失败无法证伪归属时按本次胜出，不因回读抖动引入假冲突）。

    Args:
        req_path: 信号文件目标路径
        payload: 待写入的 JSON payload（原地追加 write_id；须预置 created
            isoformat 键，缺省时按当前 UTC 时间回填兜底）
        tmp_prefix: 临时文件前缀（保持各调用点既有命名）

    Returns:
        (won, created) — won=True 本次写入胜出；created 为回读到的文件
        当前 created（胜出时即本次值，败给并发后写者时为对方值，供冲突
        返回对齐既有「读既有 created」语义）。
    """
    req_path.parent.mkdir(parents=True, exist_ok=True)
    # created 容错回填（code-review item eaab696c2481）：契约上调用方须预置
    # created（三个 request_* 调用方均构造）；漏设时在此兜底，避免下方回读
    # 胜出分支与 _request_signal_with_guards 成功返回按 payload["created"]
    # 直取时 KeyError 穿透为 500。
    payload.setdefault(
        "created", datetime.now(timezone.utc).isoformat()
    )
    payload["write_id"] = uuid.uuid4().hex
    fd, tmp_path = tempfile.mkstemp(dir=str(req_path.parent), prefix=tmp_prefix, suffix=".tmp")
    try:
        # fdopen 失败路径显式接管（对齐 core/signals.py write_scheduling_kick /
        # serving_registry._write_unlocked / regression._atomic_write 先例
        # cbb57806fbfd）：with 的 close 只在 fdopen 成功后才生效，fdopen 自身
        # 抛错时裸 fd 无人关闭、下方 except 分支只清临时文件不关 fd——f 为
        # None 时兜底 os.close 接管（吞 OSError）。
        f = None
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
            json.dump(payload, f, ensure_ascii=False, indent=2)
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
        os.replace(tmp_path, req_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    try:
        current = json.loads(req_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        # 回读失败（如信号已被 daemon 瞬时消费 / 瞬时 IO 错误）：无法证伪
        # 归属，按本次写入胜出处理
        return True, payload["created"]
    if not (isinstance(current, dict) and current.get("write_id") == payload["write_id"]):
        return False, current.get("created") if isinstance(current, dict) else None
    return True, payload["created"]


def _request_signal_with_guards(
    proot: Path,
    req_path: Path,
    payload: dict,
    tmp_prefix: str,
    extra_fields: dict,
    unmanaged_error: str,
    conflict_error: str,
) -> dict:
    """request_* 信号函数共用的托管态校验 + 冲突检查 + 原子写 + 返回形状。

    抽取 request_run_cancel / request_spec_delete / request_spec_approve_push
    三处逐字重复段（code-review item 75cb80eb1783）：_hosting_state
    try/except → unmanaged/daemon_down 两组拒绝形状 → ``req_path.exists()``
    冲突检查（读既有 created）→ _atomic_write_request → won=False 冲突返回
    → 成功返回。三函数差异只剩文案（unmanaged_error/conflict_error）与差异
    字段（extra_fields：run_cancel 的 missing_run_id、approve_push 的
    found+terminal，spec_delete 无），新增字段或调整形状只改本处
    （历史上 2e9c8ab94e5d 即需三处各修一遍的教训）。
    """
    # 消费方判据：信号唯一消费方是 daemon 主循环，unmanaged（进程在跑但无
    # supervisor）或 stopped 时信号无人消费——静默滞留既让用户误以为请求
    # 已受理，又让后续请求持续 409，前置拦截不写信号。
    # _hosting_state 已在模块顶层导入（测试可 patch 该绑定）
    try:
        state = _hosting_state(proot)
    except Exception:
        state = "stopped"
    if state == "unmanaged":
        return {**extra_fields, "ok": False, "conflict": False,
                "unmanaged": True, "daemon_down": False,
                "file": None, "created": None, "error": unmanaged_error}
    if state != "managed":
        return {**extra_fields, "ok": False, "conflict": False,
                "unmanaged": False, "daemon_down": True,
                "file": None, "created": None,
                "error": "daemon 未运行，请先启动 daemon"}

    # 已有未消费请求 → 冲突（409），读既有 created 供返回
    if req_path.exists():
        try:
            existing = json.loads(req_path.read_text(encoding="utf-8"))
            existing_created = (
                existing.get("created") if isinstance(existing, dict) else None
            )
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            existing_created = None
        return {**extra_fields, "ok": False, "conflict": True,
                "unmanaged": False, "daemon_down": False,
                "file": str(req_path), "created": existing_created,
                "error": conflict_error}

    won, current_created = _atomic_write_request(
        req_path, payload, tmp_prefix=tmp_prefix
    )
    if not won:
        # 并发后写者覆盖了本次信号（TOCTOU 回读校验，item 2e9c8ab94e5d）：
        # 先写请求将丢失无迹，按既有冲突语义返回
        return {**extra_fields, "ok": False, "conflict": True,
                "unmanaged": False, "daemon_down": False,
                "file": str(req_path), "created": current_created,
                "error": conflict_error}
    return {**extra_fields, "ok": True, "conflict": False,
            "unmanaged": False, "daemon_down": False,
            "file": str(req_path), "created": payload["created"],
            "error": None}


def request_run_cancel(project_root, run_id: str, reason: str = "") -> dict:
    """写入 run 取消的文件信号（.fenix/cancel_run_request.json）。

    原子写（tmp+rename），与 request_admin_invoke 同构：
    - daemon 未受 supervisor 托管（hosting_state != "managed"）→ 信号无人
      消费会静默滞留并锁死后续取消请求，前置拦截（对齐
      request_spec_delete / request_spec_approve_push 契约）；
    - 已存在未消费的请求文件 → 返回冲突（409），不覆盖；
    - run_id 为空 → 返回 {ok: False, missing_run_id: True}；
    - 成功写入 → 返回 {ok: True, created}。

    文件信号模式（D5）：daemon 主循环下一轮（≤2s）扫描拾取并调用
    agent_runner.cancel_run。server 进程不直接调用 cancel_run。

    Returns:
        {"ok": bool, "conflict": bool, "missing_run_id": bool,
         "unmanaged": bool, "daemon_down": bool,
         "file": str|null, "created": str|null, "error": str|null}
    """
    # run_id 类型守卫（code-review item d93da6a1ae26，对齐同模块
    # reclassify_infra_rounds/set_spec_budget 的参数守卫口径）：非 str
    # （如程序化直调传 int）会让下方 .strip() 抛 AttributeError 穿透为
    # 500——程序化直调/路由透传外部输入时不依赖调用方保证。标识符无
    # 中性归一值，非 str 一并按 missing_run_id 拒绝。
    if not isinstance(run_id, str) or not run_id.strip():
        return {
            "ok": False,
            "conflict": False,
            "missing_run_id": True,
            "unmanaged": False,
            "daemon_down": False,
            "file": None,
            "created": None,
            "error": "run_id is required",
        }

    proot = Path(project_root)
    created = datetime.now(timezone.utc).isoformat()
    payload = {
        "run_id": run_id.strip(),
        "reason": reason or "",
        "source": "dashboard",
        "created": created,
    }
    # 托管态校验 + 冲突检查 + 原子写 + 返回形状统一走
    # _request_signal_with_guards（与 request_spec_delete /
    # request_spec_approve_push 同一实现点，差异仅文案与差异字段）
    return _request_signal_with_guards(
        proot,
        proot / CANCEL_RUN_REQUEST,
        payload,
        tmp_prefix=".cancel_run_request.",
        extra_fields={"missing_run_id": False},
        unmanaged_error=(
            "本项目 daemon 未受 supervisor 托管，取消信号不会被消费。"
            "经 Dashboard 项目页「安装托管」或 /fenix-setup 恢复"
            "supervisor 托管后重试"
        ),
        conflict_error="已有进行中的取消请求",
    )


def is_spec_frozen(entry: dict) -> bool:
    """判定 SPEC 是否处于冻结态。

    结构化 ``frozen`` 字段优先（state_machine 侧已声明「结构化字段替代 error
    文本契约」），且为**独立判据**——任意 status 下 ``frozen=True`` 即冻结。
    验证 BUG-01（add-human-adjudication-choices）：原实现首行
    ``status != 'blocked'`` 提前返回，reviewing+frozen 的评审器失败冻结
    （SPEC 语义形态：冻结起源态 reviewing 经「原状态 reviewing」内嵌保留）
    被误判为未冻结，skip_review_gate 在 CLI/API/Web 三条消费通道全被拒。
    文本前缀仅作存量兼容回退。自动冻结（内容完整性闸门 / 预算闸门 / env
    阻塞）一律写自有文案而非「用户指令冻结：」，只认文本会让它们在
    dashboard 里既不显示冻结态也走不了解冻入口。
    """
    if entry.get("frozen") is True:
        return True
    if entry.get("status") != "blocked":
        return False
    return (entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX)


SPEC_DELETE_REQUEST = ".fenix/spec_delete_request.json"
# 删除先停后删的等待总上限（task 5.3：daemon 消费侧与数据层共用常量；
# 每 run 宽限沿用 liveness.AGENT_TERMINATE_GRACE_SECONDS=10s，总窗口
# 足够覆盖该 spec 全部在跑 run 的 terminate→grace→kill 序列）
SPEC_DELETE_STOP_WAIT_TOTAL_SECONDS = 60
# runs 目录扫描中断哨兵（code-review item fc159f86ab16）：glob 迭代中途
# OSError（权限抖动/瞬时 IO）时无法区分「扫过且无在跑」与「扫描失败」，
# running_run_ids_for_spec 返回本哨兵单元素列表——truthy 形态让删除闸门类
# 消费方（soft_delete_spec 的在跑闸门 / _exec_abandon）按「未知即有在跑」
# fail-closed 处置（宁可保守不删），纯展示类消费方（freeze_spec 的
# stopped_agents 计数 / spec-delete 端点的 stopping 计数）按 1 个保守计数。
# 哨兵 stem 不对应任何真实 run 产物（kebab-case spec 名不含下划线，无碰撞
# 面），仅供 truthy 判定与展示，不得作为终止目标消费。
RUN_SCAN_INTERRUPTED_SENTINEL = "__runs_scan_interrupted__"


def running_run_ids_for_spec(project_root, spec: str) -> list:
    """枚举某 spec 名下仍在跑的 run_id 列表（add-freeze-stop-inflight-agents 4.4）。

    扫描 ``.fenix/runs/*.jsonl`` 顶层（活跃目录）——``_resolve_run_file`` 的
    archive 回读口径不适用于「在跑」判定（已归档 run 不可能在跑）。归属用
    ``run_spec_part(p.stem) == spec`` 全等（复用 run_files 已剥前后缀）；
    在跑判定 = 末行**非**终态，末行经 ``liveness.file_tail_event_type`` 的
    字节窗口尾读取得（单一尾读实现 ``_last_nonempty_line``：窗口 seek 起点
    行边界修正，窗口内无完整行/末行跨窗回退全量读），不再全文逐行扫描取
    末行（spec 产物达 MB 级时本函数在 dashboard 请求路径上是 O(全文) 解析）。
    本函数语义是「末行非终态即在跑」，与 ``liveness._file_has_terminal_event``
    的「全文件是否出现过终态」（必须全文扫）语义不同、不可互相替换
    （liveness 模块文档已声明，勿再引其为同口径）。终态口径 MUST 用写侧
    权威集合并集：``liveness.RUN_TERMINAL_EVENT_TYPES``（result/interrupted/
    error/cancelled/frozen-terminated/gate-blocked，以常量为准）——MUST NOT
    复用 ``classify_run``：
    其读侧映射含 ``superseded``，而 superseded 不在终态集合内（原地重试
    弃置事件，其后还有新 attempt 在跑），复用会把活跃 run 误判为已终态、
    让删除在 run 仍可能写盘时移走 spec 目录（违反「等待超时不删除」硬约束）。

    失败方向固定保守「在跑」：文件不可读（OSError）/ 空文件 / 末行损坏
    不可解析 / type 非 str，``file_tail_event_type`` 一律返回 None → 计入
    running，宁可保守不删。

    Returns: 仍在跑的 run 产物 stem 列表（含 -a<n>/-r<n> 后缀，供调用方
    精确终止/展示）。runs 目录入口探测失败或 glob 迭代中途 OSError（扫描
    中断，无法证明「扫过且无在跑」）时返回 ``RUN_SCAN_INTERRUPTED_SENTINEL``
    单元素保守哨兵列表（item fc159f86ab16 / 2dca639c8754）：删除闸门类
    消费方按「未知即有在跑」fail-closed 处置，不返回残缺清单放行删除。
    """
    from core.agent_runner.liveness import (
        RUN_TERMINAL_EVENT_TYPES,
        file_tail_event_type,
    )

    runs_dir = Path(project_root) / ".fenix" / "runs"
    running: list = []
    # 入口探测 OSError 容错（code-review item 2dca639c8754，与 runs.get_runs
    # 入口探测同款防护）：is_dir() 仅吞 ENOENT/ENOTDIR 等存在性 errno，
    # EACCES/EIO（权限收紧、挂载抖动）会直接上抛——原裸探测沿调用链穿透
    # freeze_spec（dashboard 冻结请求 500）与 soft_delete_spec（其调用点
    # 无 try 包裹，破坏「以返回 dict 报错、不裸抛异常」契约）。降级方向与
    # 下方 glob 迭代分支哨兵口径对齐：无法证明「扫过且无在跑」时返回保守
    # 哨兵——删除闸门仍按「未知即有在跑」fail-closed（不因探测失败改判
    # 空目录放行删除），展示类消费方按 1 个保守计数。
    try:
        if not runs_dir.is_dir():
            return running
    except OSError:
        return [RUN_SCAN_INTERRUPTED_SENTINEL]
    try:
        for p in runs_dir.glob("*.jsonl"):
            if run_spec_part(p.stem) != spec:
                continue
            # 末行终态判定（复用 liveness 单一尾读实现 file_tail_event_type，
            # 与 _file_tail_is_terminal 同一「末行」语义一脉；损坏行/不可读
            # 按 None fail-open 保守「在跑」，宁可保守不删）
            if file_tail_event_type(p) not in RUN_TERMINAL_EVENT_TYPES:
                running.append(p.stem)
    except OSError:
        # 迭代中途目录读失败：已收集的部分清单与「扫过且无在跑」不可区分，
        # 原样返回会让删除闸门 fail-open（残缺/空清单放行 soft_delete_spec
        # 在仍有 run 可能写盘时移走目录）。返回保守哨兵（单元素 truthy）；
        # 单文件尾读失败的保守「在跑」语义由 file_tail_event_type 内部吞
        # OSError 返回 None 计入 running 承担，不走本分支。
        return [RUN_SCAN_INTERRUPTED_SENTINEL]
    return running


def request_spec_delete(project_root, spec: str, stopping: int = 0) -> dict:
    """写入 SPEC 删除请求的文件信号（.fenix/spec_delete_request.json）。

    异步受理契约（add-freeze-stop-inflight-agents D5/4.3）：该 spec 有在跑
    agent 时，dashboard 侧不阻塞等待终止——写信号立即返回受理结果，由
    daemon 主循环消费（停 agent → 有界等待终态 → soft_delete_spec）。原子写
    tmp+rename+fsync（与 request_run_cancel 同构）。

    前置校验（对齐 request_spec_approve_push 契约）：
    - spec 名不合法（validate_scheduling_kick_spec 白名单：非 kebab-case/
      路径分隔符/超长/非字符串）→ 直接拒绝不落信号（对齐 reset_verification
      同防线，code-review item 2891c4bbf55a）；
    - daemon 未受 supervisor 托管（hosting_state != "managed"）→ 信号无人
      消费，返回 unmanaged/daemon_down 拒绝；
    - 已存在未消费信号 → conflict 409（对齐 request_run_cancel 语义）。

    Args:
        stopping: 待停止的在跑 agent 计数（API 侧经 running_run_ids_for_spec
            预先计数，写进信号供 daemon 日志/审计）。非 int（含 bool）/不可
            解析值归零并 WARNING 留痕，不影响受理语义。

    Returns:
        {"ok", "conflict", "unmanaged", "daemon_down", "file", "created",
         "error"}
    """
    proot = Path(project_root)
    # spec 形态白名单前置（code-review item 2891c4bbf55a，对齐同模块
    # request_run_cancel 的 run_id 守卫与 reset_verification 的
    # validate_scheduling_kick_spec 前置门）：畸形名（路径分隔符/「..」/
    # 非 kebab-case/非字符串）原样落信号会被 daemon 消费侧
    # _reject_invalid_spec_name 纵深拦截，但已白白消耗一轮信号消费并留
    # WARNING——写侧直接拒绝，不落信号。
    spec_shape_error = validate_scheduling_kick_spec(spec)
    if spec_shape_error:
        return {"ok": False, "conflict": False, "unmanaged": False,
                "daemon_down": False, "file": None, "created": None,
                "error": spec_shape_error}
    # stopping 类型守卫（code-review item 206652e81943，对齐 set_spec_budget/
    # reclassify_infra_rounds 的数值参数口径）：bool 是 int 子类须先排除；
    # 非数值（如 "abc"）会令下方 int() 抛未捕获 ValueError 穿透为 500——
    # 程序化直调/路由透传外部输入时不依赖调用方保证。该计数仅进信号 payload
    # 供 daemon 日志/审计，非法值归零（保守中性值）。
    if isinstance(stopping, bool) or not isinstance(stopping, int):
        logger.warning(
            "request_spec_delete 非法 stopping（%r），归零处理", stopping,
        )
        stopping = 0
    created = datetime.now(timezone.utc).isoformat()
    payload = {
        "spec": spec,
        "source": "dashboard",
        "created": created,
        "stopping": int(stopping or 0),
    }
    # 托管态校验 + 冲突检查 + 原子写 + 返回形状统一走
    # _request_signal_with_guards（同 request_run_cancel /
    # request_spec_approve_push 实现点）
    return _request_signal_with_guards(
        proot,
        proot / SPEC_DELETE_REQUEST,
        payload,
        tmp_prefix=".spec_delete_request.",
        extra_fields={},
        unmanaged_error=(
            "本项目 daemon 未受 supervisor 托管，删除信号不会被消费。"
            "经 Dashboard 项目页「安装托管」或 /fenix-setup 恢复"
            "supervisor 托管后重试"
        ),
        conflict_error="已有进行中的删除请求",
    )


def freeze_spec(project_root, spec_name: str, reason: str = "") -> dict:
    """人工冻结 SPEC：status→blocked，error 以「用户指令冻结：」开头并记录原状态。

    - done/pushed 终态不可冻结（冻结终态破坏语义），返回 ok=True + frozen=False
    - 写回委托 StateMachine.freeze_spec（add-spec-scheduling-controls D4 收编）：
      结构化 frozen: True 标记 + 原状态并入 reason（``用户指令冻结：原状态 X
      [ · reason]``），daemon 经 STATE.md watcher 感知后停止调度。此前直写
      update_spec 只写 {status, error} 不写 frozen 标记，与 StateMachine 冻结
      双轨并行时产生「解冻后 status 被冻结保护剥离」的半死态，本版本消除。

    add-freeze-stop-inflight-agents 6.x 验证修复（BUG-01）：冻结成功时统计
    并返回 ``stopped_agents``（冻结时刻在跑 agent 计数），供前端展示
    「已停止 N 个在跑 agent，进度已留存，解冻后可续做」。冻结写入本身为
    非阻塞 STATE 更新，计数基于冻结写入前的 run 文件快照；在冻结写入与
    runner 轮询环感知之间的短暂窗口内，仍有 run 文件非终态但已不可见
    对新 freeze_spec 调用的影响极小（daemon 下一轮 watcher 触发）。
    已冻结的幂等成功分支同样返回该计数（ok:true 响应键集与执行分支一致）。
    """
    specs = parse_state(project_root)
    if spec_name not in specs:
        return {
            "ok": False,
            "found": False,
            "frozen": False,
            "error": f"spec not found: {spec_name}",
        }
    entry = specs[spec_name]
    if is_spec_frozen(entry):
        # 幂等成功分支与真正执行分支响应键集一致（code-review item
        # efbe048eb155）：路由 _api_spec_freeze docstring 契约「成功 →
        # {ok: true, frozen: true, stopped_agents: N}」对已冻结 spec 重复
        # 冻结同样成立，缺键会让前端「已停止 N 个在跑 agent」提示静默缺席。
        # 计数口径同下方执行分支：冻结时刻在跑 run 文件快照。
        running = running_run_ids_for_spec(project_root, spec_name)
        # already_frozen 幂等标记（code-review item 32037dfcfccb）：路由侧
        # freeze_stop_loss 据此区分「本次新冻结」与「早已冻结（幂等确认）」
        # 两种 steps 留痕文案；纯新增键，既有消费方键集读取不受影响。
        return {"ok": True, "found": True, "frozen": True, "error": None,
                "already_frozen": True, "stopped_agents": len(running)}
    if entry.get("status") in ("done", "pushed"):
        return {
            "ok": True,
            "found": True,
            "frozen": False,
            "error": f"终态 spec（{entry.get('status')}）不可冻结",
        }
    orig = entry.get("status") or "ready"
    note = f"原状态 {orig}" + (f" · {reason}" if reason else "")
    # 冻结前统计在跑 agent 数（proposal Impact「freeze_spec 返回值扩展
    # （stopped_agents 计数）」；验证 BUG-01 修复点）——冻结 STATE 写入
    # 后 runner 轮询环感知到 frozen 终止，计数为终止窗口前的快照值。
    running = running_run_ids_for_spec(project_root, spec_name)

    sm = _sm(project_root)
    if not sm.freeze_spec(spec_name, reason=note):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时冻结未落盘，WARNING 留痕并如实返回失败形状。
        logger.warning(
            "freeze_spec 冻结失败：spec 已并发删除或写入被拒，冻结未落盘（spec=%s）",
            spec_name,
        )
        return {"ok": False, "found": True, "frozen": False,
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    return {"ok": True, "found": True, "frozen": True, "error": None, "stopped_agents": len(running)}


def unfreeze_spec(project_root, spec_name: str) -> dict:
    """解冻 SPEC：从冻结 error 中恢复原状态并清空 error；未冻结则为 no-op。

    委托 StateMachine.unfreeze_spec（D4 收编）：status 传解析出的原状态，
    恢复为冻结前状态并清 error/frozen_until。此前直写 update_spec 对带
    frozen 标记的结构化冻结 spec 会被冻结保护剥离 status，残留半死态。

    add-freeze-stop-inflight-agents 2.6：传入 project_root 与就地构造的
    WorktreeManager（dashboard 独立进程，此前零处 import）；构造失败或
    工作目录异常时降级为 None（跳过续做判定，与脚本/测试场景同语义）——
    MUST NOT 因构造失败使解冻本身失败。
    """
    specs = parse_state(project_root)
    if spec_name not in specs:
        return {
            "ok": False,
            "found": False,
            "frozen": False,
            "error": f"spec not found: {spec_name}",
        }
    entry = specs[spec_name]
    if not is_spec_frozen(entry):
        return {"ok": True, "found": True, "frozen": False, "error": None}
    orig = parse_orig_status(entry.get("error"))
    sm = _sm(project_root)
    _wt_mgr = None
    try:
        from core.config import ConfigLoader
        from core.worktree_manager import WorktreeManager

        # worktree 基目录与 daemon 同源（code-review item c191dc5dd4ce）：按
        # worktree.base_dir 配置拼项目根（与 fenixd.py 同参），缺省
        # .claude/worktrees；此前恒取 .fenix 会把续做 worktree 建进运行时
        # 状态目录、脱离 daemon 按基目录枚举的清扫管理面。配置解析失败由
        # 外层 except 降级（跳过续做判定，既有语义）。
        _wt_base = Path(project_root) / ConfigLoader.get(
            ConfigLoader.resolve_config(project_root),
            "worktree.base_dir",
            ".claude/worktrees",
        )
        _wt_mgr = WorktreeManager(
            base_dir=_wt_base,
            project_root=Path(project_root),
            logger=None,
        )
    except Exception as e:
        # 降级跳过续做判定是 docstring 声明的有意语义（MUST NOT 使解冻失败），
        # 但失败必须留痕（code-review item 060bd9e6568d）：dashboard 是独立
        # 进程，零日志会让「解冻后为什么没有续做 worktree」无从排查——与本
        # 模块头部 7e377b667b7b 对静默吞异常统一 WARNING 留痕的口径一致。
        logger.warning(
            "unfreeze_spec WorktreeManager 构造失败，跳过续做判定（spec=%s）: %s: %s",
            spec_name, type(e).__name__, e,
        )
    if not sm.unfreeze_spec(spec_name, status=orig,
                            project_root=Path(project_root),
                            worktree_manager=_wt_mgr):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时解冻未落盘，WARNING 留痕并如实返回失败形状。
        logger.warning(
            "unfreeze_spec 解冻失败：spec 已并发删除或写入被拒，解冻未落盘（spec=%s）",
            spec_name,
        )
        return {"ok": False, "found": True, "frozen": True,
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    return {"ok": True, "found": True, "frozen": False, "error": None}


def reclassify_infra_rounds(
    project_root, spec_name: str, n: int, audit_reason: str, actor: str = "dashboard"
) -> dict:
    """admin/dashboard 手动回拨 infra 误计入轮次（_verify_fail_rounds 减回 + 解冻）。

    委托 verification.reclassify_infra_rounds 核心实现（原子改写
    ``_verify_fail_rounds = max(0, current - n)`` + 解冻 + admin_store
    DISPOSITION 审计留痕，按 reclassify_key 幂等去重——重复回拨不二次扣减）。

    Args:
        project_root: 主树根目录。
        spec_name: 目标 spec。
        n: 减回轮次（>0）。数值入参口径为有意设计（item 0641c7b8b5b0）：
            拒 bool/float、接纳可 int() 消费的字符串（如 "2"）——本动作调用
            面是 admin/dashboard 人工通道（admin_monitor/pm_engine 委托），
            字符串宽容留给人工表单/CLI 输入；与 set_spec_budget（严格
            int-only，预算直作闸门硬上限）的差异为跨函数 docstring 交叉
            声明的有意分歧，勿当漂移「统一」。
        audit_reason: 人工审核原因文本（审计留痕必须携带）。
        actor: 发起者标识（dashboard / cli）。

    Returns:
        dict：{ok, fail_rounds, status, applied, error?}。
        spec 不存在 → {ok: False, found: False, error}.
    """
    from core.pm_engine.verification import reclassify_infra_rounds as _recl

    specs = parse_state(project_root)
    if spec_name not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec_name}"}
    if not str(audit_reason or "").strip():
        return {"ok": False, "found": True, "error": "audit_reason 必填（审计留痕要求）"}
    sm = _sm(project_root)
    if isinstance(n, (bool, float)):
        # 布尔是 int 子类、浮点会被 int() 静默截断，均须显式排除（与
        # set_spec_budget 的 isinstance(budget, bool) 拒绝同口径）：否则 JSON body
        # 传 n=true 会被静默当 1 轮回拨，n=1.5 也会被静默截断为 1 执行（实际生效
        # 轮次与用户请求不一致且无任何提示）。
        return {"ok": False, "found": True, "error": "invalid n（回拨轮次参数无效）"}
    try:
        n_val = int(n)
    except (TypeError, ValueError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：客户端收固定
        # 文案，异常细节经服务端日志留痕（对齐 run_routes/spec_routes 脱敏）
        logger.warning(
            "reclassify_infra_rounds invalid n（n=%r）: %s: %s",
            n, type(e).__name__, e,
        )
        return {"ok": False, "found": True, "error": "invalid n（回拨轮次参数无效）"}
    try:
        result = _recl(
            project_root,
            sm,
            None,
            spec_name,
            n_val,
            str(audit_reason),
            actor=actor,
        )
    except (TypeError, ValueError) as e:
        # 同上（code-review item e584a2ede367）：固定文案 + 服务端日志留痕
        logger.warning(
            "reclassify_infra_rounds 内部失败（非 n 参数问题，spec=%s）: %s: %s",
            spec_name, type(e).__name__, e,
        )
        return {
            "ok": False,
            "found": True,
            "error": "reclassify_infra_rounds 内部失败（非 n 参数问题）",
        }
    return {
        "ok": result.get("ok", False),
        "found": True,
        "fail_rounds": result.get("fail_rounds", 0),
        "status": result.get("status", ""),
        "applied": result.get("applied", 0),
        "error": result.get("reason"),
    }


def promote_spec(project_root, spec_name: str) -> dict:
    """人工晋升 drafted SPEC：调用共享晋升函数（软化+lint+判定）。

    - spec 不存在 → {ok: False, found: False, error: ...}
    - spec 非 drafted → {ok: False, found: True, reason: ...}
    - lint 违规 → {ok: False, found: True, violations: [...], error: ...}
    - 转移被拒（promote_drafted 后 spec 被并发改写/软删除/转移非法）→
      {ok: False, found: True, error: ...}（spec 实际停留 drafted）
    - 成功 → {ok: True, found: True, violations: []}
    """
    specs = parse_state(project_root)
    if spec_name not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec_name}"}
    from core.pm_engine.promotion import promote_drafted
    from core.logger import Logger
    from core.config import ConfigLoader

    proot = Path(project_root)
    sm = _sm(proot)
    # audit_logger 专名与模块级 std logging logger 区分（code-review item
    # 4e77fe1344f6）：同名遮蔽会让后续 logger.warning(...) 误用 Logger 实例
    audit_logger = Logger(proot)
    # 解析项目有效配置传给 promote_drafted，使评审分流判定与 daemon 同源
    # （add-spec-review-gate 3.4/3.5：不传 config 无法评估跳过白名单，恒直通 ready）
    config = ConfigLoader.resolve_config(proot)
    result = promote_drafted(proot, spec_name, state_machine=sm, logger=audit_logger, config=config)
    if result["ok"]:
        # 依分流结论转移：命中跳过白名单 → ready；否则 → reviewing 待方案评审。
        # 与 _on_spec_drafted 收尾语义一致，MUST NOT 硬编码 ready（全通道覆盖）。
        next_status = result.get("next_status", "ready")
        # fix-observability-gaps 2.2：dashboard 人工晋升来源（channel=manual）
        # 转移结果如实回报（与 reset_verification 同口径）：promote_drafted 与
        # transition 之间存在并发窗口（STATE 被并发改写/软删除/转移非法），
        # 转移未落盘时 spec 实际停留在 drafted，不得向调用方宣称晋升成功。
        if not sm.transition(
            spec_name, next_status,
            trigger_run_id=None, agent_type=None, channel="manual",
        ):
            logger.warning(
                "promote_spec 转移未生效：→%s 转换被拒或未落盘，"
                "spec 仍滞留 drafted（spec=%s）",
                next_status, spec_name,
            )
            return {"ok": False, "found": True, "violations": [],
                    "next_status": next_status,
                    "error": (f"转移未生效：→{next_status} 转换被拒或未落盘，"
                              "spec 仍滞留 drafted")}
        return {"ok": True, "found": True, "violations": [], "next_status": next_status}
    # 失败
    if "reason" in result:
        # 非 drafted 或不存在
        return {"ok": False, "found": True, "reason": result["reason"], "error": result["reason"]}
    # lint 违规：STATE error 通常已由 promote_drafted 写入（error_written=True）；
    # 但 spec 已冻结时 promote_drafted 放弃 error 直写（error_written=False，
    # 冻结现场保留待人工解冻）——此处 violations 呈现不受影响，但 MUST NOT
    # 据本分支形态推断 STATE error 已更新
    return {
        "ok": False,
        "found": True,
        "violations": result["violations"],
        "error": f"晋升 lint 未通过：{'; '.join(result['violations'])}",
    }


def reflow_spec(project_root, spec_name: str) -> dict:
    """task-gap 滞留 verified SPEC 的人工回炉（fix-impl-tasks-completion-gate P1′/D8）。

    判定与执行收敛到 core/pm_engine/task_reflow.reflow_spec 单一实现点——
    本包装只做 StateMachine/Logger 装配与结果归一化（与 promote_spec 同型，
    Dashboard 路由与 CLI reflow 子命令共用，MUST NOT 在两侧复写判定逻辑）。

    - spec 不存在 → {ok: False, found: False, reason: ...}
    - 不满足开放条件（非 verified / error 非 task-gap 前缀 / 冻结态 / 幂等重复）
      → {ok: False, found: True, reason: <明确拒绝原因>}
    - 成功 → {ok: True, found: True, spec, status: "ready"}
    """
    specs = parse_state(project_root)
    if spec_name not in specs:
        return {"ok": False, "found": False, "reason": f"spec not found: {spec_name}"}
    from core.pm_engine.task_reflow import reflow_spec as _reflow
    from core.logger import Logger

    proot = Path(project_root)
    sm = _sm(proot)
    audit_logger = Logger(proot)
    result = _reflow(proot, spec_name, state_machine=sm, logger=audit_logger, source="api")
    result.setdefault("found", True)
    return result


def re_review_spec(project_root, spec_name: str) -> dict:
    """重新评审 blocked SPEC：复核开放条件后执行 blocked → reviewing 并派发新评审。

    条件校验复用 core/pm_engine/spec_review.py:SpecReviewManager.re_review
    （状态 MUST 为 blocked、error MUST 为 spec-review-* 前缀、MUST NOT 冻结）；
    不符合条件 STATE 零变更。
    - spec 不存在 → {"ok": False, "found": False, "error": ...}（路由 → 404）
    - 不符合开放条件 / 转移失败 / 派发失败 → {"ok": False, "found": True,
      "error": 明确原因}（路由非 200）
    - 成功 → {"ok": True, "found": True, "error": None}
    """
    specs = parse_state(project_root)
    if spec_name not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec_name}"}
    from core.pm_engine.spec_review import SpecReviewManager
    from core.logger import Logger

    proot = Path(project_root)
    sm = _sm(proot)
    audit_logger = Logger(proot)
    # agent_runner=None：跳过同步派发，由 daemon 全扫 recovery 的 reviewing
    # 分支拾取派发（与 CLI cmd_review 同构）；Dashboard 侧请求发往常驻 daemon
    # 管理的进程，状态先落盘、派发由既有调度链接力。
    review_manager = SpecReviewManager(proot, sm, None, None, {}, audit_logger)
    ok, msg = review_manager.re_review(spec_name)
    if ok:
        return {"ok": True, "found": True, "error": None}
    return {"ok": False, "found": True, "error": msg}


SCHEDULING_KICK_REQUEST = ".fenix/scheduling_kick_request.json"


def _write_scheduling_kick_signal(project_root, spec: str) -> dict:
    """写入清空 start_after 后的即时派发唤醒信号（每 SPEC 一文件目录形态）。

    fix-scheduling-kick-single-slot：委托 core.signals.write_scheduling_kick，
    载体由单文件单槽位演进为每 SPEC 一个文件
    （.fenix/scheduling_kick/<spec>.json）。多槽位下不存在跨 SPEC 冲突，
    conflict 恒为 False；写入失败如实上报。

    保留与旧调用方兼容的 {"ok", "conflict", "file", "error"} 返回形状
    （error 字段供 D3 诚实回报链路透传写入失败原因）。
    """
    kick_result = write_scheduling_kick(project_root, spec)
    return {
        "ok": kick_result["ok"],
        "conflict": False,  # 多槽位下不再存在跨 SPEC 冲突
        "file": kick_result["file"],
        "error": kick_result.get("error"),
    }


def _kick_step_suffix(project_root, spec: str) -> str:
    """裁决动词写调度唤醒信号并返回步骤后缀（code-review item 7e377b667b7b）。

    失败不再静默（新动词旧实现 `except Exception: pass`）：丢 kick 会让
    spec 的 deferred ``start_after`` 滞留不清且无迹可查。WARNING 留痕 + 步骤
    后缀如实报告（经 alert-resolve/处置回显透出），供人工补清 start_after。
    """
    try:
        kick = _write_scheduling_kick_signal(project_root, spec)
        if kick.get("ok"):
            return "，已写调度唤醒信号"
        reason = kick.get("error") or "写入被拒"
        logger.warning("scheduling kick 写入失败 spec=%s: %s", spec, reason)
        return f"（调度唤醒信号写入失败：{reason}；如带 start_after 延迟将不会被清除）"
    except Exception as e:
        logger.warning("scheduling kick 写入异常 spec=%s: %s", spec, e)
        return "（调度唤醒信号写入异常；如带 start_after 延迟将不会被清除）"


def activate_spec(project_root, spec: str) -> dict:
    """激活待激活 SPEC：把 start_after 从 manual 置为 null 并即时唤醒派发。

    复用既有 ``_write_scheduling_kick_signal``（action='clear-start-after'），
    daemon 主循环 1s 粒度消费信号并唤起 ``_on_spec_ready``——激活动作与定时清空
    共享同一条唤醒通路（add-spec-manual-activation D4）。

    幂等语义：
    - spec 不在 STATE.md → ``{ok: False, found: False, error: ...}``
    - 终态（done/pushed）→ ``{ok: False, found: True, terminal: True, error: ...}``
    - 当前 start_after 非 manual → ``{ok: False, found: True,
      reason: "该 SPEC 并非待激活态（start_after 非 manual）"}``
      （STATE 零变更——幂等拒绝，不误清定时值）
    - 命中 → update_spec 清 start_after + 写 kick 信号
      → ``{ok: True, found: True, spec, start_after: None}``
    - 写入失败（前置校验后 spec 被并发软删除/写入被拒）→
      ``{ok: False, found: True, reason/error: ...}``（WARNING 留痕，STATE 零变更）
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    status = entry.get("status")
    if status in ("done", "pushed"):
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "error": f"终态 spec（{status}）不可激活",
        }
    # 校验当前 start_after 是否为哨兵 manual（大小写不敏感 + strip 容错）
    raw_sa = entry.get("start_after") if isinstance(entry, dict) else None
    if not (isinstance(raw_sa, str) and raw_sa.strip().lower() == START_AFTER_MANUAL):
        return {
            "ok": False,
            "found": True,
            "reason": "该 SPEC 并非待激活态（start_after 非 manual）",
        }
    # 命中 → 清 start_after + 唤醒信号；写入结果如实回报（D3），
    # CLI 与 Dashboard 依 ok 分支文案，不再无条件宣称「立即恢复调度」
    sm = _sm(proot)
    if not sm.update_spec(spec, {"start_after": None}):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时变更未落盘，WARNING 留痕并如实返回失败形状，不再
        # 无条件宣称「已激活」（路由/CLI 均按 ok 分流，reason 供拒绝文案位复用）。
        logger.warning(
            "activate_spec 激活失败：spec 已并发删除或写入被拒，变更未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True,
                "reason": "spec 已并发删除或写入被拒，激活未落盘",
                "error": "spec 已并发删除或写入被拒，激活未落盘"}
    kick_result = _write_scheduling_kick_signal(proot, spec)
    return {
        "ok": True,
        "found": True,
        "spec": spec,
        "start_after": None,
        "scheduling_kick": {"ok": kick_result["ok"], "error": kick_result.get("error")},
    }


def _hold_state_true(v) -> bool:
    """取消保持标记归一化读值（add-cancelled-spec-resume-action D1）。

    单点委托 core.dashboard.data.state.normalize_bool_flag（与 parse_state
    对 frozen/_cancelled_hold 归一化口径逐字一致）。
    """
    return normalize_bool_flag(v)


def resume_cancelled_spec(project_root, spec: str) -> dict:
    """恢复取消保持态 SPEC：复位 ready 并按保留分支续做（add-cancelled-spec-resume-action）。

    取消保持态（``_cancelled_hold: true``，fix-cancel-holdstate-recovery）是
    「有意等待」：全部自动恢复链路对其显式跳过，唯一出路是显式复位。本动作
    是该状态的界面出口，语义与冻结终止的「解冻续做」（unfreeze_spec +
    ``_frozen_hold``）对齐：

    - 命中：调 ``StateMachine._resolve_preserved_branch``（context=
      "Cancel-hold resume"）解析保留分支，通过则单次原子写续做集
      （收口字段集与 ``state_machine.py`` ``_recovery_preserve_spec`` 续做
      先例同集），携带 status 即由 update_spec 自动清 ``_cancelled_hold``
      （既有 D4 语义），后写 scheduling_kick 即时唤醒派发；锚点在续做
      判定后被并发改写时放弃锚点回写、续做集照常落盘（branch 是 git 解析
      值不能锁内复原），冲突经 ``anchor_conflict: true`` + ``warning``
      显式透传，不再只留服务端 WARNING（item e1e47cdf3e3e）；
    - 降级：共享判定**真正运行过**且不通过（三层锚点均不可得 / 分支零提交 /
      载体不可用）→ WARNING 留痕 + 原子写降级集（branch/implementer_run
      清空、不置 ``_recovery_resume``），返回 ``degraded: true`` + 原因；
      锚点清空经 ``_mutate_locked`` 锁内复核（与命中分支 dbc51407f377 同
      口径）：保留判定运行期间锚点被并发改写则整体放弃本次降级（STATE 零
      变更），如实返回失败；
    - fail-closed：WorktreeManager 构造失败（保留判定根本未运行）MUST 拒绝
      且 STATE 零变更——该情形下「无可保留分支」没有依据，降级清锚点会把
      仍可续做的保留分支从 STATE 脱钩（正是本动作要消除的事故面）。

    拒绝语义（对齐 freeze-config 家族幂等拒绝）：
    - spec 不存在 → ``{ok: False, found: False, error}``
    - 终态（done/pushed）→ ``{ok: False, terminal: True, error}``（路由 403）
    - 冻结态（结构化 frozen 或文本前缀）→ ``{ok: False, reason}``（须先解冻，
      禁止绕过）
    - ``_cancelled_hold`` 非 true → ``{ok: False, reason}``（幂等拒绝，
      STATE 零变更）
    - 命中但写入失败（前置校验后 spec 被并发软删除/写入被拒）→
      ``{ok: False, found: True, error}``（WARNING 留痕，不写 kick）
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    status = entry.get("status")
    if status in ("done", "pushed"):
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "error": f"终态 spec（{status}）不可恢复",
        }
    if is_spec_frozen(entry):
        return {
            "ok": False,
            "found": True,
            "reason": "冻结 SPEC 须先解冻，禁止绕过冻结直接恢复（unfreeze_spec 后再恢复）",
        }
    if not _hold_state_true(entry.get("_cancelled_hold")):
        return {
            "ok": False,
            "found": True,
            "reason": f"该 SPEC 并非取消保持态（_cancelled_hold 非 true，status={status}）",
        }
    # 就地构造 WorktreeManager（dashboard 独立进程，与 unfreeze_spec 先例同型）。
    # 构造失败 → fail-closed 拒绝（保留判定未运行，禁止降级清锚点）。
    try:
        from core.config import ConfigLoader
        from core.worktree_manager import WorktreeManager

        # worktree 基目录与 daemon 同源（code-review item c191dc5dd4ce）：按
        # worktree.base_dir 配置拼项目根（与 fenixd.py 同参），缺省
        # .claude/worktrees（同 unfreeze_spec 先例，不再恒取 .fenix）。
        wm = WorktreeManager(
            base_dir=proot / ConfigLoader.get(
                ConfigLoader.resolve_config(proot),
                "worktree.base_dir",
                ".claude/worktrees",
            ),
            project_root=proot,
            logger=None,
        )
    except Exception as e:
        # fail-closed 拒绝是 docstring 声明的有意语义（保留判定未运行），
        # 但失败必须留痕（对齐同模块 unfreeze_spec 先例，code-review item
        # 060bd9e6568d）：dashboard 是独立进程，零日志会让「为什么没有
        # 续做 worktree」无从排查——与本模块头部 7e377b667b7b 对静默吞
        # 异常统一 WARNING 留痕的口径一致。
        logger.warning(
            "resume_cancelled_spec WorktreeManager 构造失败，保留判定不可用（spec=%s）: %s: %s",
            spec, type(e).__name__, e,
        )
        wm = None
    if wm is None:
        return {
            "ok": False,
            "found": True,
            "reason": "worktree 管理器不可用，无法判定保留分支",
        }
    sm = _sm(proot)
    resolved_branch, _wt = sm._resolve_preserved_branch(
        spec, entry, proot, wm, context="Cancel-hold resume")
    if resolved_branch is not None:
        # 命中 → 保留分支续做（收口字段集与 state_machine _recovery_preserve_spec
        # 续做先例同集：tester_run 清空防误读为在飞验证锚点，_merge_*/重派
        # 计数归零防陈旧计数触发误熔断/误告警）。
        updates = {
            "status": "ready",
            "error": f"Recovered from cancelled hold (resume preserved branch)：原状态 {status}",
            "_recovery_resume": True,
            "tester_run": None,
            "_retry_count": 0,
            "_merge_fp": None,
            "_merge_streak": 0,
            "_redispatch_same_cause_streak": 0,
            "_redispatch_cause_fp": None,
        }
        # 锚点不进 updates（fenix-fix dbc51407f377，与 unfreeze_spec 的
        # f5a17d596717 同一口径）：上方 parse_state 快照与落盘之间隔着
        # _resolve_preserved_branch 的 git 子进程（窗口可达秒级），期间并发
        # 写者若已改写/清空锚点，锁外旧值会在本写中复活，派发侧据此误判
        # 在飞实现锚点。branch 载荷是 git 解析值（快照 branch 缺失时来自
        # 命名空间枚举），不能改写成锁内最新值，故收进 _mutate_locked 的
        # 锁内回调：以最新条目复核快照锚点未变才并入（unfreeze_spec 同款
        # 展开：单条目写语义复用 _apply_updates_entry，无第二份实现），
        # git 子进程保持在锁外。
        resume_anchors = {
            "branch": resolved_branch,
            "implementer_run": entry.get("implementer_run"),
        }
        applied: dict = {}
        anchor_recheck: dict = {}

        def _mutate(specs):
            if specs.get(spec) is None:
                # 保留判定运行期间 spec 被并发软删除（与降级分支 item
                # 2f792326f706 同口径的显式缺席早退）：锁内 fresh 为空 dict 会使
                # 锚点比对失配、误入下方 anchor_recheck 分支；并发软删除的最终
                # 失败形状由 _apply_updates_entry 的 found=False 兜底、锁外既有
                # 「spec 已并发删除，恢复未落盘」文案如实返回（失败 return 先于
                # anchor_recheck 消费，早退不改变现行行为）。
                return False, False
            fresh = specs.get(spec) or {}
            if (
                fresh.get("branch") == entry.get("branch")
                and fresh.get("implementer_run") == entry.get("implementer_run")
            ):
                updates.update(resume_anchors)
            else:
                anchor_recheck["snapshot"] = entry
                anchor_recheck["fresh"] = fresh
            found = sm._apply_updates_entry(specs, spec, updates, applied)
            return found, found

        if not sm._mutate_locked(_mutate):
            # 写入必留痕 + 如实返回失败形状（对齐本函数降级分支与
            # activate_spec/reset_verification 同口径）：spec 在前置校验后
            # 被并发软删除/写入被拒时恢复未落盘，不再沿用旧 update_spec 盲写
            # 契约宣称成功——不写 kick、不置 degraded。
            sm.logger.warning("state_machine", f"SPEC not found: {spec}")
            logger.warning(
                "resume_cancelled_spec 恢复失败：spec 已并发删除或写入被拒，"
                "恢复未落盘（spec=%s）",
                spec,
            )
            return {
                "ok": False,
                "found": True,
                "error": "spec 已并发删除或写入被拒，恢复未落盘",
            }
        sm._log_update_applied(spec, applied)
        if anchor_recheck:
            _snap = anchor_recheck["snapshot"]
            _fresh = anchor_recheck["fresh"]
            sm.logger.warning(
                "state_machine",
                f"Cancel-hold anchor recheck: spec '{spec}' 的 branch/"
                f"implementer_run 锚点在续做判定后被并发改写（快照 branch="
                f"{_snap.get('branch')!r}/implementer_run="
                f"{_snap.get('implementer_run')!r} → 最新 branch="
                f"{_fresh.get('branch')!r}/implementer_run="
                f"{_fresh.get('implementer_run')!r}）——放弃锚点回写，"
                f"防陈旧锚点复活",
            )
        result = {"ok": True, "found": True, "spec": spec, "degraded": False}
        if anchor_recheck:
            # 冲突显式透传（code-review item e1e47cdf3e3e，与降级分支的
            # 整体放弃口径对齐为「调用方可见」）：命中分支锚点冲突时续做集
            # 已照常落盘，整体放弃须回滚已写状态、代价更高故不取；冲突不再
            # 只留服务端 WARNING——返回 dict 携带 anchor_conflict/warning
            # 键，路由侧原样透传，前端据此提示刷新核对 SPEC 状态。
            result["anchor_conflict"] = True
            result["warning"] = (
                "branch/implementer_run 锚点在续做判定后被并发改写，"
                "本次续做已放弃锚点回写（status=ready 已落盘）；"
                "请刷新后核对 SPEC 状态"
            )
    else:
        # 降级：共享判定已实际运行且给出「不可保留」结论 → 普通全新重派。
        # _resolve_preserved_branch 各失败层内已有 WARNING 留痕；此处写降级集
        # （不置 _recovery_resume），携带 status 即自动清保持标记。
        updates = {
            "status": "ready",
            "error": "Recovered from cancelled hold (no preserved branch — fresh dispatch)"
                     f"：原状态 {status}",
            # tester_run 清空与命中分支及 state_machine 续做先例同集
            # （code-review item 62e28ab806ab）：降级同为全新重派，spec 取消前
            # 若处于验证链，残留 tester_run 是已终止 verify run 的陈旧锚点，
            # 防后续新增消费判据误读为在飞验证锚点。
            "tester_run": None,
            # 降级同为人工裁决出口，陈旧计数无条件清零（与 unfreeze_spec 命中/
            # 降级两路径同款，state_machine.py 人工处置清零先例）：取消收尾刻意
            # 保留的 _retry_count/_merge_*/重派计数若残留，全新重派首几轮即可
            # 误触发同因熔断/合并告警——正是命中分支注释点名的同一事故面。
            "_retry_count": 0,
            "_merge_fp": None,
            "_merge_streak": 0,
            "_redispatch_same_cause_streak": 0,
            "_redispatch_cause_fp": None,
        }
        # 锚点清空收进 _mutate_locked 锁内回调（code-review item f73d71d2185c，
        # 与命中分支 fenix-fix dbc51407f377 同一口径）：parse_state 快照与落盘
        # 之间隔着 _resolve_preserved_branch 的 git 子进程（窗口可达秒级），
        # 期间并发写者若已改写 branch/implementer_run，锁外盲写清空会把新锚点
        # 覆盖为 None、work 链接脱离 STATE。以最新条目复核快照锚点未变才并入
        # 清空集；被并发改写时整体放弃本次降级（回调返回 (False, False)，
        # STATE 零变更、_cancelled_hold 保持原态可重试），如实返回失败。
        degraded_anchors = {"branch": None, "implementer_run": None}
        applied: dict = {}
        anchor_conflict: dict = {}

        def _mutate(specs):
            if specs.get(spec) is None:
                # 保留判定运行期间 spec 被并发软删除（code-review item
                # 2f792326f706）：锁内 fresh 为空 dict 会使锚点比对必然失配、
                # 误入下方 anchor_conflict 分支返回「请刷新后重试」——对已
                # 删除 spec 是误导指引。先判缺席直接放弃本次写入，交由锁外
                # 既有「spec 已并发删除，恢复未落盘」文案如实返回。
                return False, False
            fresh = specs.get(spec) or {}
            if not (
                fresh.get("branch") == entry.get("branch")
                and fresh.get("implementer_run") == entry.get("implementer_run")
            ):
                anchor_conflict["snapshot"] = entry
                anchor_conflict["fresh"] = fresh
                return False, False  # 放弃本次降级：零写入
            updates.update(degraded_anchors)
            found = sm._apply_updates_entry(specs, spec, updates, applied)
            return found, found

        if not sm._mutate_locked(_mutate):
            if anchor_conflict:
                _snap = anchor_conflict["snapshot"]
                _fresh = anchor_conflict["fresh"]
                sm.logger.warning(
                    "state_machine",
                    f"Cancel-hold degraded anchor recheck: spec '{spec}' 的 "
                    f"branch/implementer_run 锚点在保留判定后被并发改写"
                    f"（快照 branch={_snap.get('branch')!r}/implementer_run="
                    f"{_snap.get('implementer_run')!r} → 最新 branch="
                    f"{_fresh.get('branch')!r}/implementer_run="
                    f"{_fresh.get('implementer_run')!r}）——放弃降级清锚点，"
                    f"防并发新锚点被覆盖为 None",
                )
                logger.warning(
                    "resume_cancelled_spec 降级放弃：branch/implementer_run "
                    "锚点在保留判定后被并发改写，降级未落盘（spec=%s）",
                    spec,
                )
                return {
                    "ok": False,
                    "found": True,
                    "error": ("branch/implementer_run 锚点已被并发改写，"
                              "降级未落盘（请刷新后重试）"),
                }
            # 与 activate_spec 同口径（写入必留痕）：parse_state 快照与落盘之间
            # spec 被并发软删除/写入被拒时恢复未落盘，WARNING 留痕并如实返回
            # 失败形状（对齐命中分支，不再宣称 degraded 成功）。
            sm.logger.warning("state_machine", f"SPEC not found: {spec}")
            logger.warning(
                "resume_cancelled_spec 恢复失败：spec 已并发删除或写入被拒，"
                "恢复未落盘（spec=%s）",
                spec,
            )
            return {
                "ok": False,
                "found": True,
                "error": "spec 已并发删除或写入被拒，恢复未落盘",
            }
        sm._log_update_applied(spec, applied)
        result = {
            "ok": True,
            "found": True,
            "spec": spec,
            "degraded": True,
            "reason": "无可保留分支（STATE.branch 缺失 / 分支相对 main 零提交 / 载体不可用），降级全新重派",
        }
    # 即时唤醒派发（与 activate_spec 同一通路）；写入失败如实回传 warning，
    # STATE 已变更不回滚（语义对齐 spec-activate 的 D3 诚实回报）。
    kick_result = _write_scheduling_kick_signal(proot, spec)
    if not kick_result["ok"]:
        # 追加而非覆盖（code-review item e807886d2487）：命中分支锚点被并发
        # 改写时 warning 已携带 anchor_conflict 提示（刷新核对 SPEC 状态指引），
        # kick 失败须拼接保留两段提示，防并发窗口组合场景下前者被覆盖丢失。
        kick_warning = (
            "已复位 ready，但即时唤醒信号写入失败，将由下次扫描"
            "（缺省 ≤30 分钟，即 schedule.poll_interval_minutes）派发"
        )
        if result.get("warning"):
            result["warning"] += "；" + kick_warning
        else:
            result["warning"] = kick_warning
    return result


def get_spec_start_after(entry: dict) -> str | None:
    """读取 entry 的 start_after 规范值（ISO8601 UTC 字符串 / 哨兵 "manual" / None）。

    纯读函数：非法格式/缺失按「无限制」处理（返回 None），供列表倒计时
    展示与前端状态推导用。时间换算/校验单点在后端（design D6）。
    - 哨兵 ``"manual"``（手工激活，add-spec-manual-activation D1）原样返回
      （在 parse_utc 之前判定——哨兵不是时间，parse_utc 会返回 None 被折叠）；
      大小写不敏感 + strip 容错人工手改 STATE.md。
    """
    raw = entry.get("start_after") if isinstance(entry, dict) else None
    if raw is None:
        return None
    # 哨兵优先判定：合法值且语义特殊（手工激活），MUST NOT 折叠回 None
    if isinstance(raw, str) and raw.strip().lower() == START_AFTER_MANUAL:
        return START_AFTER_MANUAL
    dt = parse_utc(raw)
    return dt.isoformat() if dt is not None else None


def get_frozen_until(entry: dict) -> str | None:
    """读取 entry 的 frozen_until 规范值（ISO8601 UTC 字符串或 None）。

    与 get_spec_start_after 同构：非法格式视为无定时解冻目标（返回 None）。
    """
    raw = entry.get("frozen_until") if isinstance(entry, dict) else None
    if raw is None:
        return None
    dt = parse_utc(raw)
    return dt.isoformat() if dt is not None else None


def set_spec_start_after(project_root, spec: str, value) -> dict:
    """设置/清除 SPEC 的 start_after（定时拾取时间 / 手工激活哨兵）。

    取值三态（add-spec-manual-activation D4/D5）：
    - value 为 None/空串 → 清除定时（start_after 置 null，立即恢复调度）
    - value（字符串）``strip().lower() == "manual"`` → 设为待激活
      （写哨兵字符串，跳过 parse_utc 校验；**不**写 kick 信号——这是「设为
      等待」而非「恢复调度」，激活动作见 ``activate_spec``）
    - value 为合法 ISO8601 → 定时（原语义）
    - value 非法 → {invalid: True}（拒绝写入，STATE.md 不变）
    - 终态（done/pushed）→ {terminal: True}（拒绝，定时不影响终态语义）
    - 成功 → {ok: True, start_after: <ISO8601 UTC 或 None 或 "manual">}
    - 写入失败（前置校验后 spec 被并发软删除/写入被拒）→
      {ok: False, found: True, error: ...}（WARNING 留痕，STATE 零变更）
    写入经 StateMachine.update_spec（flock + 原子 rename，与 daemon 并发写安全）。
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if entry.get("status") in ("done", "pushed"):
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "error": f"终态 spec（{entry.get('status')}）不可设置定时拾取",
        }
    if value is None or (isinstance(value, str) and not value.strip()):
        normalized = None
    elif isinstance(value, str) and value.strip().lower() == START_AFTER_MANUAL:
        # 哨兵分支：大小写不敏感 + strip 容错；跳过 parse_utc（哨兵不是时间）。
        # 不写 kick 信号——设为待激活是「暂停调度」，不是「恢复调度」。
        normalized = START_AFTER_MANUAL
    else:
        dt = parse_utc(value)
        if dt is None:
            return {
                "ok": False,
                "found": True,
                "invalid": True,
                "error": f"start_after 非法 ISO8601: {value!r}",
            }
        normalized = dt.isoformat()
    sm = _sm(proot)
    if not sm.update_spec(spec, {"start_after": normalized}):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时变更未落盘，WARNING 留痕并如实返回失败形状，不再
        # 无条件宣称「已设置」（路由侧按 ok 分流 409）。
        logger.warning(
            "set_spec_start_after 写入失败：spec 已并发删除或写入被拒，"
            "变更未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True,
                "error": "spec 已并发删除或写入被拒，变更未落盘"}
    # 清空即唤醒（2026-09-08 fix-run-cancel-retry-flag-miss 事故路径）：status 恒为
    # ready，event_bus watcher 只盯 status 不发事件、check_scheduling_deadlines 只管
    # 「时间流逝到期」，此前清空后要等 30min 一轮 recovery full_scan 才被捞起。
    # 写文件信号（与 cancel_run_request 同构），daemon 主循环 1s 粒度拾取即派发。
    # 信号写入结果如实回报（fix-scheduling-kick-single-slot D3）：成功时前端宣称
    # 「立即恢复调度」，失败时告知将由下次扫描派发。
    scheduling_kick = None
    if normalized is None:
        kick_result = _write_scheduling_kick_signal(proot, spec)
        scheduling_kick = {"ok": kick_result["ok"], "error": kick_result.get("error")}
    return {"ok": True, "found": True, "start_after": normalized, "scheduling_kick": scheduling_kick}


def set_spec_budget(project_root, spec: str, budget) -> dict:
    """设置/清除 SPEC 的实现尝试预算覆盖（impl_run_budget_override）。

    budget 取值：
    - None：清除覆盖（属性置 null，恢复跟随全局 agents.impl_run_budget）；
    - 1 至 agents.impl_run_budget_max（缺省 100）的整数：写入 per-spec 覆盖值；
    - 其余：{invalid: True}（拒绝写入，STATE.md 不变）。

    数值入参口径为有意设计（item 0641c7b8b5b0）：budget 严格要求 int
    （bool/float/字符串一律 invalid）——该值直接作为实现尝试预算硬上限参与
    闸门比较，从严不给静默截断/误输入面；与 set_spec_priority /
    reclassify_infra_rounds 的「拒 bool/float、接纳可 int() 字符串」人工通道
    宽容口径的差异，为三函数 docstring 交叉声明的有意分歧，非口径漂移。

    校验：
    - spec 不在 STATE.md → {found: False}
    - 终态（done/pushed）→ {terminal: True}（终态修改预算无意义）
    - 非法值 → {invalid: True}
    - 成功 → {ok: True, budget: <整数或 None>}
    - 写入失败（前置校验后 spec 被并发软删除/写入被拒）→
      {ok: False, found: True, error: ...}（WARNING 留痕，STATE 零变更）
    写入经 StateMachine.update_spec（flock + 原子 rename，与 daemon 并发写安全）。

    边界（add-spec-status-modal-budget D3）：本函数只写覆盖属性
    ``impl_run_budget_override``，MUST NOT 触碰 ``_impl_run_budget_used``
    已用计数——已用次数归对账组件 _reconcile_impl_budget 管辖，本能力只改预算上限。
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "budget": None, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if entry.get("status") in ("done", "pushed"):
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "budget": None,
            "error": f"终态 spec（{entry.get('status')}）不可设置预算覆盖",
        }
    # null 清除
    if budget is None:
        sm = _sm(proot)
        if not sm.update_spec(spec, {"impl_run_budget_override": None}):
            # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被
            # 并发软删除/写入被拒时清除未落盘，WARNING 留痕并如实返回失败形状
            # （路由侧按 ok 分流 409）。
            logger.warning(
                "set_spec_budget 清除失败：spec 已并发删除或写入被拒，"
                "变更未落盘（spec=%s）",
                spec,
            )
            return {"ok": False, "found": True, "budget": None,
                    "error": "spec 已并发删除或写入被拒，变更未落盘"}
        return {"ok": True, "found": True, "budget": None}
    # 非法值校验（int，非 bool，[1, 有效上限]）
    # open-impl-budget-ceiling：上限 = agents.impl_run_budget_max（缺省 100），
    # 与闸门/Dashboard 摘要同源解析，保证「界面可设范围」与「闸门夹紧范围」一致。
    from core.pm_engine.budget import (
        resolve_impl_run_budget_max,
        IMPL_RUN_BUDGET_MAX_KEY,
        IMPL_RUN_BUDGET_MAX_DEFAULT,
    )
    from core.config import ConfigLoader

    budget_max = resolve_impl_run_budget_max(
        ConfigLoader.get(
            ConfigLoader.resolve_config(proot), IMPL_RUN_BUDGET_MAX_KEY, IMPL_RUN_BUDGET_MAX_DEFAULT
        )
    )
    if isinstance(budget, bool) or not isinstance(budget, int):
        return {
            "ok": False,
            "found": True,
            "budget": None,
            "invalid": True,
            "error": f"budget must be an integer between 1 and {budget_max} (or null to clear)",
        }
    if budget < 1 or budget > budget_max:
        return {
            "ok": False,
            "found": True,
            "budget": None,
            "invalid": True,
            "error": f"budget must be an integer between 1 and {budget_max} (or null to clear)",
        }
    sm = _sm(proot)
    if not sm.update_spec(spec, {"impl_run_budget_override": budget}):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时写入未落盘，WARNING 留痕并如实返回失败形状
        # （路由侧按 ok 分流 409）。
        logger.warning(
            "set_spec_budget 写入失败：spec 已并发删除或写入被拒，变更未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True, "budget": None,
                "error": "spec 已并发删除或写入被拒，变更未落盘"}
    return {"ok": True, "found": True, "budget": budget}


def configure_spec_freeze(project_root, spec: str, mode: str, until=None) -> dict:
    """冻结管理配置：永久冻结 ↔ 定时解冻 ↔ 立即解冻。

    - mode=permanent：清 frozen_until（保持冻结态，永久人工解冻）
    - mode=scheduled：写 frozen_until（ISO8601 校验；已过去 → 立即解冻，
      等价到期，不残留字段）
    - mode=unfreeze：立即解冻（复用官方解冻，status 传解析出的原状态）
    - spec 必须处于冻结态（is_spec_frozen），否则拒绝——保证 frozen_until
      只存在于冻结态 spec 上（spec scheduled-spec-unfreeze 字段契约）。
    - 非 scheduled 的 until 参数忽略；非法 mode → {invalid: True}。
    - 写入失败（前置校验后 spec 被并发软删除/写入被拒）→
      {ok: False, found: True, error: ...}（WARNING 留痕，STATE 零变更）。

    写入经 StateMachine（flock + 原子 rename）：frozen_until 更新不带 status
    键，不触发冻结保护剥离；带 status 的解冻一律走 unfreeze_spec 官方通道。
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if not is_spec_frozen(entry):
        return {
            "ok": False,
            "found": True,
            "error": "spec 未处于冻结态（冻结管理仅对冻结 spec 生效）",
        }
    sm = _sm(proot)
    if mode == "unfreeze":
        orig = parse_orig_status(entry.get("error"))
        # 与 unfreeze_spec 同口径（写入必留痕）：spec 在前置校验后被并发软删除/
        # 写入被拒时解冻未落盘，WARNING 留痕并如实返回失败形状（路由按 ok 分流）。
        if not sm.unfreeze_spec(spec, status=orig):
            logger.warning(
                "configure_spec_freeze 解冻失败：spec 已并发删除或写入被拒，"
                "解冻未落盘（spec=%s）",
                spec,
            )
            return {"ok": False, "found": True,
                    "error": "spec 已并发删除或写入被拒，裁决未落盘"}
        return {
            "ok": True,
            "found": True,
            "mode": "unfreeze",
            "unfrozen": True,
            "frozen_until": None,
        }
    if mode == "permanent":
        # 同上（写入必留痕）：写入被拒时如实返回失败形状。
        if not sm.update_spec(spec, {"frozen_until": None}):
            logger.warning(
                "configure_spec_freeze 写入失败：spec 已并发删除或写入被拒，"
                "变更未落盘（spec=%s）",
                spec,
            )
            return {"ok": False, "found": True,
                    "error": "spec 已并发删除或写入被拒，变更未落盘"}
        return {"ok": True, "found": True, "mode": "permanent", "frozen_until": None}
    if mode == "scheduled":
        dt = parse_utc(until)
        if dt is None:
            return {
                "ok": False,
                "found": True,
                "invalid": True,
                "error": f"frozen_until 非法 ISO8601: {until!r}",
            }
        normalized = dt.isoformat()
        if dt <= datetime.now(timezone.utc):
            # 已过去 → 立即解冻（等价到期，不留待下一轮 tick/扫描）
            orig = parse_orig_status(entry.get("error"))
            # 与 unfreeze_spec 同口径（写入必留痕）：并发软删除/写入被拒时
            # 解冻未落盘，WARNING 留痕并如实返回失败形状（路由按 ok 分流）。
            if not sm.unfreeze_spec(spec, status=orig):
                logger.warning(
                    "configure_spec_freeze 解冻失败：spec 已并发删除或写入被拒，"
                    "解冻未落盘（spec=%s）",
                    spec,
                )
                return {"ok": False, "found": True,
                        "error": "spec 已并发删除或写入被拒，裁决未落盘"}
            return {
                "ok": True,
                "found": True,
                "mode": "scheduled",
                "unfrozen": True,
                "frozen_until": normalized,
            }
        if not sm.update_spec(spec, {"frozen_until": normalized}):
            # 同上（写入必留痕）：写入被拒时如实返回失败形状。
            logger.warning(
                "configure_spec_freeze 写入失败：spec 已并发删除或写入被拒，"
                "变更未落盘（spec=%s）",
                spec,
            )
            return {"ok": False, "found": True,
                    "error": "spec 已并发删除或写入被拒，变更未落盘"}
        return {"ok": True, "found": True, "mode": "scheduled", "frozen_until": normalized}
    return {"ok": False, "found": True, "invalid": True, "error": f"未知冻结模式: {mode!r}"}


APPROVE_PUSH_REQUEST = ".fenix/approve_push_request.json"


def request_spec_approve_push(project_root, spec: str) -> dict:
    """写入 SPEC 审批推送的文件信号（.fenix/approve_push_request.json）。

    校验链（全部通过才写信号）：
    - spec 不在项目 STATE.md → {ok: False, found: False}
    - status 非 done → {ok: False, terminal: True}（error 区分 pushed 幂等
      文案与其它非 done 状态文案）
    - daemon 未受 supervisor 托管（`core.fenix_session.hosting_state(proot)`
      非 "managed"）→ {ok: False, daemon_down: True}（stopped）或
      {ok: False, unmanaged: True}（进程在跑但无 supervisor）——信号无人
      消费会静默滞留，比明确报错更糟（design D2 + fix-supervisor-hosting-chain
      D8），前置拦截
    - 已存在未消费信号 → {ok: False, conflict: True}（对齐 request_run_cancel
      冲突语义，读既有 created 供返回）
    通过校验后原子写（tmp+rename + fsync，与 request_admin_invoke 同构）
    {"spec": spec, "source": "dashboard", "created": <ISO8601 UTC>}。

    消费方判据（fix-supervisor-hosting-chain D8）：从「daemon 进程存活」
    升级为「受 supervisor 托管的活跃 daemon」（hosting_state == "managed"）
    ——进程在跑但无 supervisor（unmanaged）时文件信号无人消费，会永久滞留
    并锁死该项目后续全部审批推送；此时 MUST NOT 写信号，返回带
    unmanaged: True 的失败结果。

    本函数只写信号、不触碰 STATE.md——状态推进（done → pushed）由 daemon
    侧 `pm_engine.approve_push` 的 `transition(pushed)` 完成；退避/失败由
    既有 `_handle_push_failure` 链路接管（推送失败写回退避标记或升级
    push_failed 信号），本函数不新增任何推送语义。

    Returns:
        {"ok": bool, "found": bool, "terminal": bool, "daemon_down": bool,
         "unmanaged": bool, "conflict": bool, "file": str|null,
         "created": str|null, "error": str|null}
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {
            "ok": False,
            "found": False,
            "terminal": False,
            "daemon_down": False,
            "unmanaged": False,
            "conflict": False,
            "file": None,
            "created": None,
            "error": f"spec not found: {spec}",
        }

    entry = specs[spec]
    status = entry.get("status")
    if status != "done":
        if status == "pushed":
            # 幂等拒绝：已推送终态，无需审批（与 approve_push 幂等跳过同语义）
            msg = "SPEC 已推送（pushed），无需审批"
        else:
            msg = f"仅 done 状态可审批推送（当前 {status}）"
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "daemon_down": False,
            "unmanaged": False,
            "conflict": False,
            "file": None,
            "created": None,
            "error": msg,
        }

    # 消费方判据（D8）：托管态为准——unmanaged 拒绝（信号无人消费）、
    # stopped 维持既有 daemon_down 文案、managed 放行。托管态校验 + 冲突
    # 检查 + 原子写 + 返回形状统一走 _request_signal_with_guards（同
    # request_run_cancel / request_spec_delete 实现点）；found/terminal 已
    # 定值随 extra_fields 透传。
    created = datetime.now(timezone.utc).isoformat()
    payload = {"spec": spec, "source": "dashboard", "created": created}
    return _request_signal_with_guards(
        proot,
        proot / APPROVE_PUSH_REQUEST,
        payload,
        tmp_prefix=".approve_push_request.",
        extra_fields={"found": True, "terminal": False},
        unmanaged_error=(
            "本项目 daemon 未受 supervisor 托管，审批推送信号"
            "不会被消费。经 Dashboard 项目页「安装托管」或 "
            "/fenix-setup 恢复 supervisor 托管后重试"
        ),
        conflict_error="已有进行中的审批推送请求",
    )


def clear_spec_error(project_root, spec: str) -> dict:
    """清除 SPEC 的 error 字段（置空并原子写回 STATE.md）。

    校验 spec 须存在于项目 STATE.md（不存在返回 {found: False}），再实例化
    StateMachine 调用 update_spec(spec, {"error": None})——复用其 flock + 原子
    rename 写回，与 daemon 并发写安全。不影响 status/priority 等其它字段；
    error 已为 null 时仍为成功（幂等）。

    冻结态守卫（code-review item babdab6b010b）：is_spec_frozen 对存量 spec
    保留「status=blocked 且 error 以冻结前缀开头」的文本回退判据，对这类
    spec 无条件清 error 会把冻结原因一并抹掉——冻结状态静默消失并被正常
    调度捞起。故冻结态一律拒绝（不抛异常），解冻须走 unfreeze_spec 官方
    通道（对齐 configure_spec_freeze「冻结管理仅对冻结 spec 生效」的反向
    守卫与 {ok: False, error: 原因} 拒绝形状）。

    豁免标记守卫（code-review item 582624e4c92a）：admin_monitor 的
    blocked_stuck 豁免对存量文本标记的判据是 error 前缀 ``frozen:`` 与
    显式冻结/暂停短语（人工写入的历史文案，词形漂移不一；item
    d5143302506e 已由裸「用户指令」子串收窄为 _INTENTIONAL_PAUSE_MARKERS
    三短语——裸子串会误命中恰好提及「用户指令」的普通错误文案，把已被
    admin_monitor 正常告警的 blocked spec 卡死在本侧无法经官方通道清除）。
    blocked 态清空 error 会连带抹掉这些标记、使豁免失效——有意等待态 spec
    满冷却阈值即被反复误报唤起 admin（真实事故：清除错误整段抹掉 error
    连带冻结标记 → 15 分钟循环误报；清除 error ≠ 要求重派）。故 blocked 态
    error 命中任一标记时同样拒绝；标记清单单源复用
    admin_monitor._INTENTIONAL_PAUSE_MARKERS（code-review item
    d7ff45774696），与 _is_intentionally_paused 的文本判据同源，本侧不再
    单独持有裸子串副本（frozen 字段半边由上方 is_spec_frozen 守卫先行
    覆盖）。

    退避标记摘取（code-review item bbba88d8e6af）：done 态 spec 的 error
    携带 push 退避/重试计数的机器可读标记（``[push_backoff next_retry_at=…]``
    与 ``[push_attempts=N]``）。整段清空会把退避期与连续重试计数一并归零
    （engine 自动 push 从零重新起算）。故清空前先摘取这两个标记回写专用
    字段（``_push_backoff_next_retry_at`` / ``_push_attempts``，读侧字段
    优先的过渡期承接）；error 无标记时不写键，不影响普通错误清除。

    Args:
        project_root: 项目根目录
        spec: SPEC 名称（须 kebab-case，且已在 STATE.md 注册）

    Returns:
        {"ok": True, "found": True}  — 已清除（含本就为空）
        {"found": False}             — spec 不存在
        {"ok": False, "found": True, "frozen": True, "error": 原因}
                                     — 冻结态/豁免标记拒绝
        {"ok": False, "found": True, "error": 原因}
                                     — 写入失败（前置校验后并发软删除/写入被拒，
                                       WARNING 留痕，STATE 零变更）
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"found": False}
    if is_spec_frozen(specs[spec]):
        return {
            "ok": False,
            "found": True,
            "frozen": True,
            "error": "SPEC 处于冻结态，清除错误会连带解除冻结；请先经解冻（unfreeze）官方通道恢复",
        }
    entry = specs[spec]
    err_text = str(entry.get("error") or "")
    # 单源豁免标记清单（code-review item d7ff45774696）：admin_monitor 已由
    # 裸「用户指令」子串收窄为 _INTENTIONAL_PAUSE_MARKERS 显式短语，此处复用
    # 同一清单，与 _is_intentionally_paused 的文本判据（frozen: 前缀 + 三
    # 短语）同源——本侧若仍按裸子串判定，会把 admin_monitor 已不认其为豁免、
    # 正常告警的普通错误文案 spec 卡死在本侧无法经官方通道清除。frozen 字段
    # 半边由上方 is_spec_frozen 守卫覆盖。``frozen:`` 前缀与 _INTENTIONAL_
    # PAUSE_MARKERS 同批导入（code-review item 4798938c822d）：admin_monitor
    # 已将前缀提为模块级 FROZEN_TEXT_ERROR_PREFIX 并在 _is_intentionally_
    # paused 同源消费，本侧复用消除最后一个双点裸字面量——前缀口径演进时
    # 「清除错误的拒绝面」与「巡检 blocked_stuck 豁免面」不再漂移。函数内
    # 延迟导入：admin_monitor 侧对本模块同为函数级懒导入，顶层互引无必要。
    from core.admin_monitor import (
        _INTENTIONAL_PAUSE_MARKERS,
        FROZEN_TEXT_ERROR_PREFIX,
    )
    if entry.get("status") == "blocked" and (
        err_text.startswith(FROZEN_TEXT_ERROR_PREFIX)
        or any(m in err_text for m in _INTENTIONAL_PAUSE_MARKERS)
    ):
        return {
            "ok": False,
            "found": True,
            "frozen": True,
            "error": "SPEC 的 error 携带冻结/用户指令标记（admin 巡检 blocked_stuck 豁免的依据），清除会使豁免失效并引发循环误报；请先经官方通道处置或人工修正 STATE.md",
        }
    from core.pm_engine.reporting import (
        extract_push_attempts_marker,
        extract_push_backoff_marker,
    )
    from core.state_machine import (
        PUSH_ATTEMPTS_FIELD,
        PUSH_BACKOFF_NEXT_RETRY_AT_FIELD,
    )

    # 退避标记摘取回写（code-review item bbba88d8e6af）：机器可读标记寄居
    # error 文本，整段清空会把 push 退避期与连续重试计数一并归零。清空前
    # 先摘取文本标记回写专用字段；标记不在时不写键——保留字段既有值，
    # 普通错误清除不误伤退避状态。
    updates = {"error": None}
    backoff_until = extract_push_backoff_marker(err_text)
    if backoff_until is not None:
        updates[PUSH_BACKOFF_NEXT_RETRY_AT_FIELD] = backoff_until
    push_attempts = extract_push_attempts_marker(err_text)
    if push_attempts is not None:
        updates[PUSH_ATTEMPTS_FIELD] = push_attempts

    sm = _sm(proot)
    if not sm.update_spec(spec, updates):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时清除未落盘，WARNING 留痕并如实返回失败形状
        # （路由侧按 ok 分流 409），不再无条件宣称「已清除」。
        logger.warning(
            "clear_spec_error 清除失败：spec 已并发删除或写入被拒，清除未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True,
                "error": "spec 已并发删除或写入被拒，清除未落盘"}
    # 清错留痕（evo-promotion-lint-wakeup 3.1）：dashboard 是独立进程，本侧
    # std logging 只进 dashboard.log（已停滞），daemon 侧 fenix-harness.log 看不到
    # 清空动作（实证：fix-windows-review-longtail 15:53:52Z 的无日志清空即此
    # 缺口）。成功清空时向与 daemon 同源的共享 sink（项目 .fenix/logs/
    # fenix-harness.log，经 project_state_logger 按项目根缓存复用）显式写一行留痕：
    # spec 名、清空来源、被清 error 摘要。不改 STATE 写语义（update_spec 已
    # 落盘，本行纯观测）；audit_logger 专名与模块级 std logging logger 区分
    # （同 4e77fe1344f6 惯例）。
    from core.state_machine import project_state_logger

    audit_logger = project_state_logger(proot)
    audit_logger.info(
        "dashboard",
        f"clear_spec_error: SPEC '{spec}' 的 STATE error 已清空"
        f"（清空来源=dashboard，原 error 摘要: "
        f"{err_text[:120] if err_text else '原本为空，幂等清除'}）",
    )
    return {"ok": True, "found": True}


# set_spec_priority 的校验异常（code-review item 3b904e164982：唯一 raise 点
# 在本模块，异常定义随抛出者走，不再寄居 spec_docs；routes 侧仍经门面
# dashboard_data.InvalidPriority 捕获映射 400，导入路径不变）
class InvalidPriority(ValueError):
    """优先级非法（非 1-9 整数）。"""


def set_spec_priority(project_root, spec: str, priority) -> dict:
    """设置 SPEC 的 priority 字段（1-9，P1 最高）并原子写回 STATE.md。

    校验优先级须为 1-9 整数（含可转 int 的 str，如 "2"）；校验失败抛
    InvalidPriority。数值入参口径为有意设计（item 0641c7b8b5b0）：priority
    是纯排序展示值，路由层显式保留 str 面（spec_routes「str 保留（数据层
    兼容可转 int 的 str）」），从严统一会破现网可用输入；与 set_spec_budget
    （严格 int-only，预算直作闸门硬上限）/ reclassify_infra_rounds（人工
    回拨通道，同为字符串宽容）的差异为三函数 docstring 交叉声明的有意分歧，
    非口径漂移。终态守卫（done/pushed → {terminal: True} 拒绝，item
    4293bdf42cad）与 set_spec_budget/set_spec_start_after 同型对齐——同族
    字段 setter 对终态一律只读，终态列表排序展示不构成终态可写豁免。
    spec 须存在于项目 STATE.md，不存在返回 {found: False}。
    成功后复用 StateMachine.update_spec（flock + 原子 rename 写回），
    同时刷新 updated 时间戳，并返回写入后的 priority。

    Returns:
        {"found": True, "ok": True, "priority": int}  — 写入成功（ok 与失败
        分支对称，路由侧以 ok 分流，缺键会把成功恒判 409，b8d68056999e）
        {"found": False}                  — spec 不在 STATE.md
        终态（done/pushed）→ {ok: False, found: True, terminal: True,
        priority: None, error: ...}（对齐 set_spec_budget/set_spec_start_after
        终态守卫口径；路由侧无 terminal 分流，经 not ok 分流 409 如实拒绝）
        写入失败（前置校验后并发软删除/写入被拒）→
        {"found": True, "ok": False, "priority": None, "error": ...}
        （WARNING 留痕，STATE 零变更；路由侧按 ok 分流 409）
    Raises:
        InvalidPriority: priority 不在 1-9 或不可转为整数
    """
    # 1-9 整数校验（兼容可被 int() 消费的字符串）；bool/浮点直接拒绝，
    # 对齐 set_spec_budget 的校验口径——bool 是 int 子类、int() 会静默截断浮点
    if isinstance(priority, bool) or not isinstance(priority, (int, str)):
        raise InvalidPriority(priority)
    try:
        p = int(priority)
    except (TypeError, ValueError):
        raise InvalidPriority(priority)
    if p < 1 or p > 9:
        raise InvalidPriority(priority)

    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"found": False}
    # 终态守卫（code-review item 4293bdf42cad）：与 set_spec_budget（终态修改
    # 预算无意义）/ set_spec_start_after（terminal:True 拒绝）同型——done/pushed
    # 终态 spec 不再接受 priority 写入。priority 是纯排序展示值、写终态无调度
    # 副作用，但同族字段 setter 一律把终态视为只读且无任何「终态可改」消费方，
    # 缺此守卫属同族守卫面漂移而非有意豁免。
    entry = specs[spec]
    if entry.get("status") in ("done", "pushed"):
        return {
            "ok": False,
            "found": True,
            "terminal": True,
            "priority": None,
            "error": f"终态 spec（{entry.get('status')}）不可设置优先级",
        }

    sm = _sm(proot)
    if not sm.update_spec(spec, {"priority": p}):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时写入未落盘，WARNING 留痕并如实返回失败形状
        # （路由侧按 ok 分流 409），不再无条件宣称已写入。
        logger.warning(
            "set_spec_priority 写入失败：spec 已并发删除或写入被拒，写入未落盘（spec=%s）",
            spec,
        )
        return {"found": True, "ok": False, "priority": None,
                "error": "spec 已并发删除或写入被拒，写入未落盘"}
    # ok 与失败分支对称（b8d68056999e）：路由 /api/spec-priority 以
    # result.get("ok") 分流 409，成功返回缺 ok 键会被恒判写入失败
    return {"found": True, "ok": True, "priority": p}


# ── 裁决动词（add-human-adjudication-choices 3.x）────────────────────────
# 语义：人工对桶 2 冻结信号的裁决收敛为注册表选择题（D1），本节提供选项
# ``action`` 映射的后端动词；alert-resolve 端点与 Administrator 处置消费
# 共用 :func:`execute_adjudication_choice` 单一映射执行器。

# 验证链信号（reset_verification 适用域）：signal_type 显式传入时按此精确
# 判别；无 signal_type 上下文（直接动词调用）时回退 error 文本关键词判别。
VERIFY_CHAIN_SIGNAL_TYPES = frozenset({
    "impl_budget_exhausted",
    "judge_rerun_cap",
    "verify_fail_escalation",
    "redispatch_loop_detected",
    # fix-env-exemption-exit-reachability 4.5：env 豁免握手/inconclusive 升级
    # 停车族的一键处置可达性硬前提——grant_env_exemption / manual_fixed_
    # reverify 经 alert-resolve 以 signal_type=inconclusive_loop 调本动词，
    # 不放行则在前置校验即被拒，选项集接线形同虚设。
    "inconclusive_loop",
    # evo-env-fix-reverify-linkage 1.4：注册桶同源补全——blocked_stuck（本
    # SPEC 1.3 新注册桶：manual_fixed_reverify → reset_verification 的前置
    # 硬门，缺位则桶内放行后在动词白名单被拒）与 verify_env_blocked（既有
    # 注册桶，proposal 缺口三列举的另一未收录信号）。admin 链提示词的选项
    # 词表按注册桶生成（choices_for_admin_chain 单源），未注册信号空集、
    # 不下发 spec 作用域词表——白名单与桶同源，不新增第二份名单。
    "blocked_stuck",
    "verify_env_blocked",
    # evo-add-adjudication-choice-coverage-and-stale-nudge 1.2：env 处置回执
    # 校验失败信号同源补全——该桶含 env_fix_reenv_reverify →
    # reset_verification（仅冻结/blocked 宿主放行），缺位则 alert-resolve
    # 桶内放行后在本白名单被拒、选项接线形同虚设（同上方 blocked_stuck 1.4
    # 先例：白名单与注册桶同源，不新增第二份名单）。
    "env_fix_receipt_unverified",
    # add-chain-signal-buckets 1.1/2.2：链终点信号两注册桶同源补全（同
    # blocked_stuck 1.4 先例——两桶均含 manual_fixed_reverify →
    # reset_verification，缺位则 alert-resolve 桶内放行后在本白名单被拒，
    # 桶接线形同虚设；读侧回退后存量滞留件「人工已修复重置重跑」主出口
    # 即依赖此门放行）。
    "verify_repeat_failure",
    "scenario_defect_reroute_exhausted",
})
_VERIFY_CHAIN_ERROR_MARKERS = (
    "judge", "验证", "重派", "预算", "verify", "inconclusive", "env",
)

# 非验证链冻结 reason 排除表（code-review item 0d6dd05975ba）：token_budget 的
# freeze_stop_loss 裁决写「用户指令冻结：token 预算止损（人工裁决）」，reason
# 含「预算」——上面的单 marker 子串判别会把它误划进验证链，对验证链之外的
# spec 删验证进度文件并清零计数。命中 marker 前先按本表显式排除（逐案补充
# 已知非验证链用户指令 reason；排除优先于命中）。
_NON_VERIFY_CHAIN_FREEZE_REASONS = ("token 预算止损",)

# 冻结场景与验证进度运行时文件（reset_verification 删除清单：按 spec 名
# 精确拼路径，禁通配；tokens.json 为生命周期成本审计侧车，保留不清）。
_VERIFY_PROGRESS_RUNTIME_FILES = (
    "test_scenarios.json",
    "_scenarios_full.json",
    "report.json",
    ".fenix-run-result.json",
    "degrade_context.json",
)

# 重置/继续修复时清零的重试计数器（unfreeze_spec 自动清零集的超集补充：
# judge/verify 失败轮不在其清零面；机器冻结来源标记与 _wip_gate_deferred 的
# 解冻清理亦并入本集，见字典内注——code-review item db6a4b169716）。
# 布尔标记清 False（_judge_cap_frozen 等
# 在 parse 布尔归一清单内，读回真 False）。_verify_parallel_override 清
# None——其契约是 int|None（降档并行度 int 写点 escalation、复位点一律
# None，unfreeze_spec 先例亦写 None），布尔归一清单不含该字段：写 False
# 会 STATE.md 往返字符串化、读端 int() 解析失败降档告警
# （evo-fix-verify-parallel-override-type 1.1 纠偏；state_machine 写侧另有
# 单字段形状守卫拒绝布尔/字符串写入）。生命周期累计字段
# （_tokens_*、_cost_usd）与实现预算 _impl_run_budget_used 不在此——后者仅
# continue_auto_fix 语义清零，reset_verification 不重发实现预算。
_RETRY_COUNTER_RESETS = {
    "_judge_rerun_count": 0,
    "_judge_cap_frozen": False,
    # evo-judge-rerun-cap-repair-exempt 1.5：修复推进豁免旗标与消费计数随
    # admin 手动清零成对清零/清除（与 _judge_rerun_count 同族清零点三处之
    # 一）——复位是全新 episode 起点，豁免额度从零起算。旗标不接人工置位
    # 通道（置位点唯一 = 修复申报受理记账），此处仅清零方向。
    JUDGE_CAP_REPAIR_EXEMPT_AVAIL_FIELD: False,
    JUDGE_CAP_EXEMPT_USED_FIELD: 0,
    "_verify_fail_rounds": 0,
    "_verify_redo_count": 0,
    "_verify_parallel_override": None,
    "_inconclusive_attempts": 0,
    "_env_block_rounds": 0,
    "_redispatch_same_cause_streak": 0,
    "_redispatch_cause_fp": None,
    # fix-env-exemption-exit-reachability 3.4：inconclusive 重验预算隔离双
    # 字段（独立计数器 + 旗标，design D3）与 _judge_rerun_count 同生命周期，
    # 人工复位一并清零/清除（防旗标滞留使复位后正常轮 judge 派发持续分流）。
    "_judge_inconclusive_dispatches": 0,
    "_in_inconclusive_reverify": False,
    # 同 spec 2.2：级一签名比较基准——跨 episode 过期基准会把重置后的首轮
    # 误判「环境未变」提前升级，复位必须清（首轮按基准未知保守走计数上限）。
    "_last_inconclusive_signature": None,
    # 同 spec 1.1：级二停车退避窗——清 error 后残留会拖延重置后首派
    # （spec_is_undriven 条件③ 在退避窗内恒真，探测器静默）。
    "_dispatch_backoff_until": None,
    # 同字段 3.3：独立计数器到顶升级告警的去重标记——复位后新 episode
    # 再到顶应能再次告警。
    JUDGE_INCONCLUSIVE_CAP_ESCALATED_FIELD: False,
    # evo-fix-env-exemption-gate-conflict-… 2.2：场景修订待重验旗标——复位
    # 视为验证链输入整体重置，滞留旗标会让复位后首次升级被误判为修订
    # re-entry 追加重验轮。修订次数计数（_scenario_revision_count）**不清**：
    # 生命周期累计语义（修订上限跨复位保持，防借复位刷修订预算）。
    SCENARIO_REVISION_PENDING_FIELD: False,
    # fix-worktree-lock-release-degrade-gate D4：legacy 连续降级熔断计数随
    # admin 处置复位清零（三个清零点之一；另两处=验证轮成功推进
    # VERIFIED_RESET_FIELDS / 人工解冻 unfreeze_spec 清零集）——人工裁决
    # 后重新获得「首次失败降级 → 第二次熔断」的完整体验。
    "_legacy_degrade_streak": 0,
    "_legacy_degrade_last_reason": None,
    # unfreeze-retry-counter-reset 1.2：调度重试计数随管理复位清零（对齐
    # :926/:1021 全新重派集同键复位先例）——复位是全新 episode 起点，
    # 旧计数残留会使复位后首轮失败即按 N+1/max 越限再冻结。
    "_retry_count": 0,
    # unfreeze 清理集对齐（code-review item db6a4b169716）：机器冻结来源标记
    # 随复位清 None（unfreeze_spec:3574-3575 同款）——裁决动词解冻不清这两键
    # 时，用户经 freeze_spec 人工重冻结（freeze_spec 只写 status/frozen/error
    # 不写这两键）会残留旧值，arbiter 回扫按 _frozen_source=='machine' 且
    # _frozen_signal_type 非空把人工冻结误判为机器冻结、重投 arbiter/escalation
    # 链。_wip_gate_deferred 同批复位 False（unfreeze_spec:3525 同款）——冻结
    # 期间 status=blocked 使 implementing→ready 中央清除不触发，BLOCKED→READY
    # 复位落 ready 时陈旧等待标志触发过早 merge-only 重试。写 None/False 与
    # unfreeze_spec 清理值同型（_verify_parallel_override 清 None 先例同款）。
    "_frozen_source": None,
    "_frozen_signal_type": None,
    "_wip_gate_deferred": False,
}

# force_advance 允许的目标状态（design D4：校验目标可达性，不开放任意跳转）
_FORCE_ADVANCE_TARGETS = ("done", "verified")


def _sm(project_root):
    """本模块动作函数共用的 StateMachine 构造（flock + 原子写，与 daemon 并发安全）。

    原 _adjudication_sm 只收编裁决动词，构造口径（路径/日志器）改动时仍须
    逐点扫齐其余动作函数的内联构造，故扩展为通用助手并更名；旧名保留作
    兼容别名。
    """
    from core.state_machine import StateMachine, project_state_logger

    return StateMachine(
        Path(project_root) / ".fenix" / "STATE.md",
        project_state_logger(project_root),
    )


# 兼容别名：既有裁决动词调用点与外部引用仍可用旧名
_adjudication_sm = _sm


def _is_inconclusive_parking_form(entry: dict) -> bool:
    """spec 条目是否为 env 豁免握手 inconclusive 升级停车形态（4.5 前置门扩展）。

    停车形态（fix-env-exemption-exit-reachability D5）：status=implemented +
    ``_inconclusive_attempts``>0 + error 命中 inconclusive 停车文案特征
    （与 escalation 写侧共用同一常量防漂移）。三条件缺一不可——裸
    implemented 不放行（重置验证不适用于任意实现中 spec），计数为 0 说明
    不在 inconclusive episode 内。
    """
    from core.pm_engine.verification.escalation import (
        INCONCLUSIVE_PARKING_ERROR_MARKER,
    )

    if str(entry.get("status") or "") != "implemented":
        return False
    try:
        if int(entry.get("_inconclusive_attempts", 0) or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    return INCONCLUSIVE_PARKING_ERROR_MARKER in str(entry.get("error") or "")


def reset_verification(project_root, spec: str, note: str = "", signal_type: str = "") -> dict:
    """裁决动词：人工裁定验证链输入已失真，重置验证重跑（add-human-adjudication-choices 3.1）。

    执行序列：前置校验（spec 形态白名单/冻结/blocked 且属验证链信号；
    用户指令冻结一律前置拒绝，含显式 signal_type 路径，code-review item
    79ec9db0acb6）→ 清
    judge 重跑与验证失败轮计数并剥冻结清 error（保持 blocked）→ 删该 spec
    的场景与验证进度运行时文件（精确 spec 名拼路径，禁通配）并失效 spec 戳
    匹配的项目根共享 run-result → 按 ``resolve_env_blocked_reset_path`` 推进
    （分支已合并走 BLOCKED→TESTING 门禁直通道重验，否则 BLOCKED→READY 回
    实现并写调度唤醒信号）→ 返回执行步骤明细。删除置于 STATE 写入成功之后
    （code-review item bda4dafbe520）：update_spec 被拒/瞬时 IO 失败时进度
    文件原样保留，不出现「文件已毁、状态未重置」的不可逆半途态。生命周期
    累计字段（tokens/cost 审计）不清零。

    Returns:
        {"ok": bool, "found": bool, "steps": [str], "target_status": str|null,
         "error": str|null}；删除失败半途态额外携带 ``leftover_files``
        [str]（相对项目根的残留文件清单，error 同步标注「STATE 已重置但
        文件残留」，code-review item 280d3f26aae7；向后兼容新增字段）。
    """
    proot = Path(project_root)
    # 形态白名单前置（code-review item a1e09f8181cd）：spec 名直接拼
    # verify-progress 删除路径，仅靠「须在 STATE.md 注册」一道门禁不足——
    # 手改塞入含路径分隔符/「..」的名字可越出目录。复用 kebab-case 权威
    # 正则白名单（与 kick 写入路径 validate_scheduling_kick_spec 同防线），
    # 不合规形态直接拒绝；合规律名字不可能注册进 STATE.md，故按既有
    # not-found 形状返回。
    spec_shape_error = validate_scheduling_kick_spec(spec)
    if spec_shape_error:
        return {"ok": False, "found": False, "steps": [], "target_status": None,
                "error": spec_shape_error}
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "steps": [], "target_status": None,
                "error": f"spec not found: {spec}"}
    entry = specs[spec]
    parking_form = _is_inconclusive_parking_form(entry)
    if not (is_spec_frozen(entry) or entry.get("status") == "blocked" or parking_form):
        return {
            "ok": False, "found": True, "steps": [], "target_status": None,
            "error": (f"spec 未处于冻结/blocked 态（当前 {entry.get('status')}），"
                      "重置验证仅对验证链冻结/blocked 开放"),
        }
    if signal_type:
        if signal_type not in VERIFY_CHAIN_SIGNAL_TYPES:
            return {
                "ok": False, "found": True, "steps": [], "target_status": None,
                "error": (f"signal_type '{signal_type}' 不属验证链信号，"
                          "重置验证被拒绝"),
            }
        # 用户指令冻结前置拒绝（code-review item 79ec9db0acb6，与下方启发式
        # 分支及姊妹动词 skip_review_gate/_exec_review_unfreeze/
        # _exec_revise_scenario_reverify 的 FREEZE_ERROR_PREFIX 前置门同口径）：
        # 原守卫只写在无 signal_type 的启发式分支内，alert-resolve 端点恒显式
        # 传告警的 signal_type（blocked_stuck/impl_budget_exhausted/
        # verify_fail_escalation 等桶均映射到 reset_verification），用户指令
        # 冻结 spec 的在册验证链告警即整体跳过守卫、被静默解冻清 error 并删
        # 验证进度——前缀冻结一律按人工冻结口径拒绝（先解冻再处置）。机器
        # 冻结走 freeze_for_human 单一入口、error 为各站点自有文案不强制该
        # 前缀，既有 signal_type 成功路径夹具（judge_rerun_cap 等站点文案）
        # 均不携带前缀，合法验证链复位不受影响。
        if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
            return {
                "ok": False, "found": True, "steps": [], "target_status": None,
                "error": "用户指令冻结不属验证链信号（人工冻结走解冻/裁决处置），重置验证被拒绝",
            }
    else:
        error_text = str(entry.get("error") or "")
        # 显式排除先行（code-review item 0d6dd05975ba）：成本止损类用户指令
        # 冻结的 reason 含「预算」，不排除会被 marker 子串误放行
        if any(r in error_text for r in _NON_VERIFY_CHAIN_FREEZE_REASONS):
            return {
                "ok": False, "found": True, "steps": [], "target_status": None,
                "error": "冻结原因属用户指令成本止损（非验证链信号），重置验证被拒绝",
            }
        # 用户指令冻结默认拒绝（code-review item 659874157d55）：freeze_spec
        # 把人工 reason 并入冻结 error（「用户指令冻结：原状态 X · <reason>」），
        # 自定义 reason 含「重派/验证/预算/env」等通用词即命中下方 marker 子串
        # 判别，人工冻结被静默解除并删验证进度。人工冻结走 unfreeze/裁决动词
        # 处置；自动冻结（闸门/env 阻塞/judge·verify 链）写自有文案不携带本
        # 前缀（见 is_spec_frozen 注），合法验证链冻结不受影响——结构化
        # signal_type 路径由分支内同款前置门把关（code-review item
        # 79ec9db0acb6）。
        if error_text.startswith(FREEZE_ERROR_PREFIX):
            return {
                "ok": False, "found": True, "steps": [], "target_status": None,
                "error": "用户指令冻结不属验证链信号（人工冻结走解冻/裁决处置），重置验证被拒绝",
            }
        if not any(m in error_text for m in _VERIFY_CHAIN_ERROR_MARKERS):
            return {
                "ok": False, "found": True, "steps": [], "target_status": None,
                "error": "冻结原因不属验证链信号（error 文本无验证链特征），重置验证被拒绝",
            }

    steps: list = []
    # 2. 清计数 + 剥冻结 + 清 error（自带 frozen 键走 update_spec 显式豁免，
    # status 保持 blocked 供复位路径判定）。先于文件删除（code-review item
    # bda4dafbe520）：update_spec 已取证不读 verify-progress 文件（纯
    # STATE.md 锁内读改写），而删除不可逆——写入被拒/瞬时 IO 失败时进度
    # 文件必须原样保留，避免「文件已毁、状态未重置」的半途态。
    sm = _sm(proot)
    updates = {"frozen": False, "error": None, "frozen_until": None}
    updates.update(_RETRY_COUNTER_RESETS)
    if not sm.update_spec(spec, updates):
        # 与 resume_cancelled_spec 同口径（写入必留痕）：spec 在前置校验后被
        # 并发软删除/写入被拒时计数清理未落盘，steps 如实陈述并提前返回失败
        # 形状，不再走后续 transition（对缺失 spec 行为未定义）。此时验证
        # 进度文件尚未删除（删除已后移到本分支之后），无数据丢失。
        logger.warning(
            "reset_verification 清计数失败：spec 已并发删除，计数清理未落盘（spec=%s）",
            spec,
        )
        steps.append("spec 已并发删除，计数清理未落盘")
        return {"ok": False, "found": True, "steps": steps,
                "target_status": None,
                "error": "spec 已并发删除，计数清理未落盘"}
    # 步骤文案按清零后实际 status 回显（code-review item 029ab9a75deb）：
    # 前置门除 blocked 外还放行 frozen reviewing 与 inconclusive 停车形态
    # （status=reviewing/implemented），清零 updates 不带 status 键、状态
    # 保持原值——固定写「保持 blocked」与盘面不符，从清零后最新 entry 取值。
    kept_status = str(
        (parse_state(proot).get(spec) or {}).get("status")
        or entry.get("status") or ""
    )
    steps.append(f"已清零 judge 重跑/验证失败轮等重试计数并解除冻结"
                 f"（保持 {kept_status}）")

    # 3. 删该 spec 自己的场景/进度文件（路径按 spec 名精确构造，无 glob）
    vp_dir = proot / ".fenix" / "verify-progress" / spec
    deleted_any = False
    # 残留清单（code-review item 280d3f26aae7）：删除已置于 STATE 重置之后，
    # unlink 失败时 STATE 已不可逆变更（计数清零/冻结剥除/error 清空），
    # 不存在「失败即无损」的回退——改为逐文件尝试（各带一次重试）后把残留
    # 清单带回失败体，显式标注半途态，避免调用方误判为可安全重放旧验证结果。
    leftover_files: list = []
    for fname in _VERIFY_PROGRESS_RUNTIME_FILES:
        fpath = vp_dir / fname
        if fpath.is_file():
            try:
                fpath.unlink()
                deleted_any = True
                steps.append(f"已删除 {fpath.relative_to(proot)}")
            except OSError as e:
                # 不外泄裸异常文本（code-review item e584a2ede367）：OSError
                # 可携带内部路径/errno，细节降级经服务端日志留痕；先一次重试
                # （瞬时 IO 失败可自愈），重试仍失败才计入残留清单
                try:
                    fpath.unlink()
                except OSError:
                    logger.warning(
                        "reset_verification 删除验证进度文件失败（重试后仍失败，"
                        "spec=%s file=%s）: %s: %s",
                        spec, fname, type(e).__name__, e,
                    )
                    leftover_files.append(str(fpath.relative_to(proot)))
                else:
                    deleted_any = True
                    steps.append(f"已删除 {fpath.relative_to(proot)}（重试成功）")
    if leftover_files:
        # 半途态如实上报（code-review item 280d3f26aae7）：陈旧场景/报告仍
        # 在盘会被读侧兜底链（_load_run_result/parse_verdict/parse_bugs）采纳
        # 而复活旧裁决，与步骤 3b 失效共享 run-result 的意图相悖。失败体携带
        # 残留清单（新字段向后兼容，现有调用方只读 ok/steps/error 不受影响）
        # 供前端/人工定向清理；STATE 更新幂等、删除可重试且前置门仍放行
        # blocked，调用方重试本动作即可自愈。
        steps.append(f"{len(leftover_files)} 个验证进度文件删除失败残留，"
                     "STATE 已重置（计数清零/冻结已剥除/error 已清空）")
        return {"ok": False, "found": True, "steps": steps,
                "target_status": None,
                "error": ("删除验证进度文件失败：STATE 已重置但以下文件残留，"
                          "旧验证结果可能被兜底链复活，可重试本操作或人工定向清理："
                          + "、".join(leftover_files)),
                "leftover_files": list(leftover_files)}

    # 3b. 失效共享 run-result（code-review item 13304b99fea3）：读侧
    # _load_run_result（artifacts.py）的第二候选是项目根共享
    # .fenix/.fenix-run-result.json，spec 戳匹配即采纳——专属副本删除后，
    # 上一轮残留的共享结果仍会经 parse_verdict/parse_bugs/
    # parse_run_result_scenarios 兜底通道复活旧裁决/场景/bug 清单。仅当共享
    # 文件显式携带本 spec 戳才删除；损坏/缺失/他 spec 残留一律不动（不误伤
    # 其它 spec，待下一个任意 spec 的 run 覆盖或其自身 reset 处置）。
    shared_run_result = proot / ".fenix" / ".fenix-run-result.json"
    if shared_run_result.is_file():
        try:
            shared_data = json.loads(shared_run_result.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            shared_data = None
        if isinstance(shared_data, dict) and shared_data.get("spec") == spec:
            try:
                shared_run_result.unlink()
                deleted_any = True
                steps.append(f"已删除 {shared_run_result.relative_to(proot)}")
            except OSError as e:
                # 同上：OSError 细节降级，经服务端日志留痕；一次重试后再失败
                # 才按半途态上报（code-review item 280d3f26aae7，同步骤 3 口径）
                try:
                    shared_run_result.unlink()
                except OSError:
                    logger.warning(
                        "reset_verification 删除共享 run-result 失败（重试后仍失败，"
                        "spec=%s）: %s: %s",
                        spec, type(e).__name__, e,
                    )
                    steps.append("共享 run-result 删除失败（重试后仍失败），"
                                 "STATE 已重置，旧共享裁决仍可能被兜底链采纳")
                    return {"ok": False, "found": True, "steps": steps,
                            "target_status": None,
                            "error": ("删除共享 run-result 文件失败：STATE 已重置"
                                      "但文件残留，旧验证结果可能被兜底链复活，"
                                      "可重试本操作或人工定向清理："
                                      + str(shared_run_result.relative_to(proot))),
                            "leftover_files": [
                                str(shared_run_result.relative_to(proot))]}
                else:
                    deleted_any = True
                    steps.append(
                        f"已删除 {shared_run_result.relative_to(proot)}（重试成功）")
    if not deleted_any:
        steps.append("无场景/进度文件可删（verify-progress 目录不存在或已清）")

    # 4b. 复位路径判定（基于清除后的干净 entry）
    from core.pm_engine.verification.branch_guard import resolve_env_blocked_reset_path

    entry2 = parse_state(proot).get(spec) or {}
    # 并发软删除前置判断（code-review item e2e0257e7687）：步骤2 update_spec
    # 成功与本次重读之间存在软删除窗口，entry2 为空即 spec 已不在 STATE——
    # 若照走下方「无需复位转换」分支会以成功形状收口且步骤文案把 None 当
    # 状态名回显，调用方无法区分「复位完成」与「spec 已消失」。与步骤2 及
    # 同模块动作函数（freeze_spec/activate_spec/force_advance）的并发删除
    # 口径对齐：WARNING 留痕并返回失败形状。计数清理与进度文件删除已先行
    # 落盘，步骤如实陈述该既成事实。
    if not entry2:
        logger.warning(
            "reset_verification 复位判定失败：spec 已并发删除，复位转换未执行（spec=%s）",
            spec,
        )
        steps.append("spec 已并发删除，复位转换未执行"
                     "（计数清理与进度文件删除已先行落盘）")
        return {"ok": False, "found": True, "steps": steps,
                "target_status": None,
                "error": "spec 已并发删除，复位转换未执行"}
    reset_error = None
    if entry2.get("status") != "blocked":
        steps.append(f"spec 已不在 blocked（当前 {entry2.get('status')}），无需复位转换")
        if parking_form:
            # 如实注明重派窗口（code-review item da6daa174e46）：停车形态复位
            # 后 status 保持 implemented、无状态转换，写调度唤醒信号在此无效
            # ——kick 消费经 _on_spec_ready 唤起的是 implementer 车道，
            # _queue_entry_ready 状态守卫对 implemented 条目拒绝派发，唤不起
            # verifier。重验由事件总线周期全扫重派（implemented 分支判据
            # tester_run 置空 + _inconclusive_attempts=0，复位侧均已满足），
            # 步骤明示等待窗口，不让操作者误以为已即时重派。
            steps.append("重验将由事件总线周期扫描重派"
                         "（最长约一个扫描周期，poll_interval_minutes 缺省"
                         " 30 分钟）")
        target = entry2.get("status")
    else:
        path = resolve_env_blocked_reset_path(entry2, proot)
        if path == "testing":
            # 复位转换结果如实回报（code-review item 5f650e3b6404）：快照与
            # transition 之间 spec 被并发改写或门禁拒绝时返回 False，此时 error
            # 已被上一步清空、spec 仍滞留 blocked——不得宣称已复位到 testing。
            if not sm.transition_gate(spec, "testing", channel="manual"):
                reset_error = "复位转换未生效：BLOCKED→TESTING 门禁转换被拒或未落盘"
            else:
                target = "testing"
                steps.append("实现分支已合并：BLOCKED→TESTING 门禁直通道重验")
        else:
            if not sm.transition(spec, "ready", channel="manual"):
                reset_error = "复位转换未生效：BLOCKED→READY 转换被拒或未落盘"
            else:
                target = "ready"
                kicked = _kick_step_suffix(proot, spec)
                steps.append("实现分支未合并或缺 branch：BLOCKED→READY 回实现通道" + kicked)
    if reset_error:
        # 与上方 update_spec 同口径（写入必留痕）：WARNING 留痕 + 失败形状，
        # target_status 如实报 None（spec 实际仍滞留 blocked 且 error 已清空）。
        logger.warning(
            "reset_verification %s，spec 仍滞留 blocked（spec=%s）", reset_error, spec,
        )
        steps.append(reset_error + "，spec 仍滞留 blocked")
    if note:
        steps.append(f"裁决依据：{note}")
    if reset_error:
        return {"ok": False, "found": True, "steps": steps,
                "target_status": None, "error": reset_error}
    return {"ok": True, "found": True, "steps": steps, "target_status": target, "error": None}


def force_advance(project_root, spec: str, target_status: str = "done", note: str = "") -> dict:
    """裁决动词：人工裁定接受现状，豁免剩余缺口推进（add-human-adjudication-choices 3.2）。

    前置校验（冻结/blocked；用户指令冻结前置拒绝，须先解冻再裁决）→ 经
    ``update_spec`` 显式豁免通道（updates 同时
    携 ``frozen=False`` 与 ``status``，冻结剥离守卫对自带 frozen 键的更新原样
    放行）推进到 target_status 并清 error。``blocked→done`` 不在
    VALID_TRANSITIONS，不走 transition；MUST NOT 直写 STATE.md。留痕以
    channel=manual 的 Transition 日志标注「人工豁免推进」与 note 原文，
    可追溯「人工豁免而非自然达成」。不触碰实现分支内容或主树工作区文件。

    Returns:
        {"ok": bool, "found": bool, "steps": [str], "from_status": str|null,
         "status": str|null, "error": str|null}
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "steps": [], "from_status": None,
                "status": None, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if not (is_spec_frozen(entry) or entry.get("status") == "blocked"):
        return {
            "ok": False, "found": True, "steps": [], "from_status": None,
            "status": None,
            "error": (f"spec 未处于冻结/blocked 态（当前 {entry.get('status')}），"
                      "人工豁免推进仅对冻结/blocked 开放"),
        }
    # 用户指令冻结前置拒绝（code-review item 6053e6e3931e，与同模块
    # reset_verification/skip_review_gate/_exec_review_unfreeze/
    # _exec_continue_auto_fix/_exec_grant_env_exemption/
    # _exec_revise_scenario_reverify 的 FREEZE_ERROR_PREFIX 前置门同口径）：
    # 本动词同样经下方 updates 写 frozen=False 并清 error，冻结 spec 产生
    # verify_fail_escalation 等桶在册告警（选项集含本动词）时人工选「接受
    # 现状推进」即静默解除人工冻结直推终态——须先解冻再处置（对齐
    # resume_cancelled_spec 文案「须先解冻，禁止绕过」）。机器冻结走
    # freeze_for_human 单一入口、error 为各站点自有文案不携带本前缀，
    # 既有机器冻结推进路径（impl_budget_exhausted 等站点文案）不受影响。
    if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
        return {
            "ok": False, "found": True, "steps": [], "from_status": None,
            "status": None,
            "error": ("用户指令冻结 SPEC 须先解冻，禁止绕过冻结直接人工豁免推进"
                      "（unfreeze_spec 后再处置）"),
        }
    if target_status not in _FORCE_ADVANCE_TARGETS:
        return {
            "ok": False, "found": True, "steps": [], "from_status": None,
            "status": None,
            "error": (f"不支持的目标状态 '{target_status}'"
                      f"（允许：{'/'.join(_FORCE_ADVANCE_TARGETS)}）"),
        }
    old_status = entry.get("status")
    sm = _sm(proot)
    # 解冻清理集对齐（code-review item db6a4b169716）：机器冻结来源标记随解冻
    # 同批清 None（unfreeze_spec:3574-3575 同款）——残留旧值会在用户经
    # freeze_spec 人工重冻结（freeze_spec 不写这两键）后被 arbiter 回扫按
    # _frozen_source=='machine' 误判为机器冻结、重投 arbiter/escalation 链。
    if not sm.update_spec(
        spec,
        {"frozen": False, "status": target_status, "error": None,
         "_frozen_source": None, "_frozen_signal_type": None},
    ):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时推进未落盘，WARNING 留痕并如实返回失败，
        # 不再拼「Transition」步骤伪装成功（对缺失 spec 行为未定义）。
        logger.warning(
            "force_advance 推进失败：spec 已并发删除或写入被拒，裁决未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True, "steps": [], "from_status": None,
                "status": None,
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    basis = "人工豁免推进" + (f"：{note}" if note else "")
    sm.logger.info(
        "state_machine",
        f"Transition: {spec} {old_status} → {target_status}",
        {"channel": "manual", "note": basis},
    )
    steps = [
        f"冻结解除 + error 清空（显式豁免通道：{old_status} → {target_status}，"
        "不走 VALID_TRANSITIONS）",
        f"留痕：{basis}",
    ]
    return {"ok": True, "found": True, "steps": steps, "from_status": old_status,
            "status": target_status, "error": None}


def skip_review_gate(project_root, spec: str, note: str = "") -> dict:
    """裁决动词：评审器持续基础设施失败时人工授权跳过评审门（3.3）。

    前置校验仅对 ``spec-review-incomplete``（评审器自身失败）冻结开放；
    评审否决（``spec-review-rejected``，方向不成立）类冻结 MUST 拒绝——
    方向不成立时「跳过评审」语义不成立。执行：显式豁免通道解除冻结并从
    blocked 直推 ready（reviewing→ready 本属合法边），清评审器重试计数，
    写调度唤醒信号；留痕标注「人工授权跳过评审」与 note。

    Returns:
        {"ok": bool, "found": bool, "steps": [str], "status": str|null,
         "error": str|null}
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "found": False, "steps": [], "status": None,
                "error": f"spec not found: {spec}"}
    entry = specs[spec]
    error_text = str(entry.get("error") or "")
    if not is_spec_frozen(entry):
        return {
            "ok": False, "found": True, "steps": [], "status": None,
            "error": (f"spec 未处于冻结态（当前 {entry.get('status')}），"
                      "跳过评审门仅对评审器失败冻结开放"),
        }
    # 用户指令冻结前置拒绝（code-review item 9ddc604fb072，与
    # reset_verification 同口径）：freeze_spec 把人工 reason 并入冻结
    # error，reason 恰含「spec-review-incomplete」等标记词时会命中下方
    # marker 子串判别、被误判为评审器失败冻结而静默解冻清计数——须先于
    # marker 判别拒绝，人工冻结走解冻/裁决动词处置。
    if error_text.startswith(FREEZE_ERROR_PREFIX):
        return {
            "ok": False, "found": True, "steps": [], "status": None,
            "error": "用户指令冻结不属评审器失败冻结（人工冻结走解冻/裁决处置），跳过评审门被拒绝",
        }
    if "spec-review-rejected" in error_text:
        return {
            "ok": False, "found": True, "steps": [], "status": None,
            "error": ("评审否决（方向不成立）类冻结不支持跳过评审门，"
                      "处置请走 revise_reproposal / force_advance / abandon"),
        }
    if "spec-review-incomplete" not in error_text:
        return {
            "ok": False, "found": True, "steps": [], "status": None,
            "error": "非评审器失败冻结（error 无 spec-review-incomplete 特征），跳过评审门被拒绝",
        }
    sm = _sm(proot)
    # 解冻清理集对齐（code-review item db6a4b169716）：机器冻结来源标记随解冻
    # 清 None（unfreeze_spec:3574-3575 同款，防人工重冻结被回扫误判为机器
    # 冻结）；本动词 blocked→ready 直推落 ready，不命中 _apply_updates_entry
    # 的 implementing→ready 中央清除，_wip_gate_deferred 须同批复位 False
    # （unfreeze_spec:3525 同款，防陈旧等待标志触发过早 merge-only 重试）。
    if not sm.update_spec(spec, {
        "frozen": False, "status": "ready", "error": None,
        "reviewer_run": None, "_review_attempts": 0,
        "_frozen_source": None, "_frozen_signal_type": None,
        "_wip_gate_deferred": False,
    }):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时跳过评审未落盘，WARNING 留痕并如实返回失败，
        # 不再拼「Transition」步骤伪装成功（对缺失 spec 行为未定义）。
        logger.warning(
            "skip_review_gate 跳过评审门失败：spec 已并发删除或写入被拒，"
            "裁决未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "found": True, "steps": [], "status": None,
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    basis = "人工授权跳过评审" + (f"：{note}" if note else "")
    sm.logger.info(
        "state_machine",
        f"Transition: {spec} blocked → ready",
        {"channel": "manual", "note": basis},
    )
    kicked = _kick_step_suffix(proot, spec)
    steps = [
        "冻结解除 + 评审器重试计数清零（reviewer_run/_review_attempts）",
        "blocked → ready 直推（跳过评审门），进入正常实现调度" + kicked,
        f"留痕：{basis}",
    ]
    return {"ok": True, "found": True, "steps": steps, "status": "ready", "error": None}


# ── choice_id → 动作映射执行器（alert-resolve 端点与 Administrator 消费共用）──

def _exec_review_unfreeze(project_root, spec: str, note: str, marker: str, label: str) -> dict:
    """评审族共用解冻回 reviewing：revise_reproposal / retry_review 的公共体。"""
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "steps": [], "error": f"spec not found: {spec}"}
    entry = specs[spec]
    # 状态前置（code-review item 3628279ba8e6）：与 reset_verification /
    # force_advance / _exec_continue_auto_fix（frozen/blocked）和
    # skip_review_gate（frozen）同门——非冻结/blocked 态一律拒绝，防只改了
    # status、error 残留评审族标记的在途 spec 被陈旧/重放裁决拽回 reviewing
    # 并清零其评审计数、丢弃当前在途状态
    if not (is_spec_frozen(entry) or entry.get("status") == "blocked"):
        return {"ok": False, "steps": [],
                "error": (f"spec 未处于冻结/blocked 态（当前 {entry.get('status')}），"
                          f"{label}被拒绝")}
    # 用户指令冻结前置拒绝（code-review item 9ddc604fb072，与
    # reset_verification 同口径）：freeze_spec 把人工 reason 并入冻结
    # error，reason 恰含「spec-review-incomplete/spec-review-rejected」
    # 标记词时会命中下方 marker 子串判别、被误判为评审冻结而静默解冻清
    # 计数——须先于 marker 判别拒绝，人工冻结走 unfreeze/裁决动词处置。
    if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
        return {"ok": False, "steps": [],
                "error": ("用户指令冻结不属评审冻结（人工冻结走解冻/裁决处置），"
                          f"{label}被拒绝")}
    if marker not in str(entry.get("error") or ""):
        return {"ok": False, "steps": [],
                "error": f"该冻结非 {marker} 类，{label}被拒绝"}
    sm = _sm(proot)
    # 解冻清理集对齐（code-review item db6a4b169716）：机器冻结来源标记随解冻
    # 清 None（unfreeze_spec:3574-3575 同款）——残留旧值会在用户经 freeze_spec
    # 人工重冻结（freeze_spec 不写这两键）后被 arbiter 回扫误判为机器冻结。
    if not sm.update_spec(spec, {
        "frozen": False, "status": "reviewing", "error": None,
        "reviewer_run": None, "_review_attempts": 0,
        "_frozen_source": None, "_frozen_signal_type": None,
    }):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时解冻未落盘，WARNING 留痕并如实返回失败，
        # 不再拼「Transition」步骤伪装成功（对缺失 spec 行为未定义）。
        logger.warning(
            "_exec_review_unfreeze 解冻失败：spec 已并发删除或写入被拒，"
            "裁决未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "steps": [],
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    sm.logger.info(
        "state_machine",
        f"Transition: {spec} blocked → reviewing",
        {"channel": "manual", "note": f"{label}（人工裁决）"},
    )
    kicked = _kick_step_suffix(proot, spec)
    steps = [
        f"冻结解除 + 评审计数清零，回 reviewing {label}" + kicked,
    ]
    if note:
        steps.append(f"裁决依据：{note}")
    return {"ok": True, "steps": steps, "status": "reviewing", "error": None}


def _exec_abandon(project_root, spec: str, note: str = "") -> dict:
    """abandon：软删除归档（撤销并丢弃该 spec 的工作，留处置痕）。

    add-spec-softdelete-alert-linkage 2.1：对 ``found=False``（活跃 STATE 与
    归档清单均无该 spec）判幂等成功——目标态「spec 已不存在」已达成，丢弃
    的意图已满足，不再产生 ``spec not found`` 失败结果，存量悬空告警方可经
    丢弃路径正常收口；告警端点对该成功结果按既有成功路径标记 handled（已被
    联动先行闭环时幂等跳过，disposition 留痕与 SSE 广播照常）。
    ``found=True`` 与 ``running``/一般 error 分支行为不变。
    """
    from .spec_archive import soft_delete_spec

    r = soft_delete_spec(project_root, spec)
    if r.get("found") and not r.get("running") and not r.get("error"):
        steps = ["STATE.md 条目已移除"
                 + (f"，spec 目录归档至 {r.get('archive_path')}" if r.get("archived")
                    else "（spec 目录不存在，仅清状态）")]
        if note:
            steps.append(f"裁决依据：{note}")
        return {"ok": True, "steps": steps, "archived": r.get("archived"),
                "archive_path": r.get("archive_path"), "error": None}
    if not r.get("found"):
        # found=False 幂等成功（add-spec-softdelete-alert-linkage 2.1）：
        # soft_delete_spec 对 STATE 与归档清单双查后均无记录，此时维持失败会让
        # 悬空告警永久无法经丢弃收口；无任何目录/STATE 动作发生过，如实按
        # 「目标态已达成」回报，不伪造 archived 记账。
        steps = ["spec 已不存在（STATE 与归档清单均无记录），视为已丢弃"]
        if note:
            steps.append(f"裁决依据：{note}")
        return {"ok": True, "steps": steps, "archived": False,
                "archive_path": None, "error": None}
    if r.get("running"):
        return {"ok": False, "steps": [],
                "error": (f"spec 仍有在跑 agent（pending: {r.get('pending')}），"
                          "撤销丢弃被拒绝；请先停止在跑 agent")}
    # 分支不变式：到达此处 found 恒为 True（found=False 已被幂等成功分支拦截）、
    # error 恒为真值（found=True 且无 running 无 error 已被成功分支拦截、
    # running 已被拒绝分支拦截），故直接取 soft_delete_spec 的 error。
    return {"ok": False, "steps": [],
            "error": r.get("error") or "软删除失败"}


def _exec_continue_auto_fix(project_root, spec: str, note: str = "") -> dict:
    """continue_auto_fix：解冻 + 清全部重试计数（含实现预算）→ ready 继续自动修复。

    对各验证链信号按注册表语义是「重置对应预算/轮次」，此处统一清全部
    重试计数器——超集无害（均为可重试预算类字段），避免 per-signal 分支漂移。
    用户指令冻结前置拒绝（须先解冻，禁止绕过冻结语义）。
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "steps": [], "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if not (is_spec_frozen(entry) or entry.get("status") == "blocked"):
        return {"ok": False, "steps": [],
                "error": (f"spec 未处于冻结/blocked 态（当前 {entry.get('status')}），"
                          "继续自动修复被拒绝")}
    # 用户指令冻结前置拒绝（code-review item 79ec9db0acb6，与同模块
    # reset_verification/skip_review_gate/_exec_review_unfreeze/
    # _exec_revise_scenario_reverify 的 FREEZE_ERROR_PREFIX 前置门同口径）：
    # 状态门只要求 is_spec_frozen/blocked——冻结反而满足前置，冻结 spec 产生
    # impl_budget_exhausted 等桶在册告警时人工（或自动执行通道）选「继续自动
    # 修复」即经下方 updates 直接写 frozen=False 并清 error 绕过冻结语义拽回
    # ready——须先解冻再处置（对齐 resume_cancelled_spec 文案「须先解冻，
    # 禁止绕过」）。机器冻结走 freeze_for_human 单一入口、error 为各站点自有
    # 文案不携带本前缀，自动执行通道的正常复位不受影响。
    if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
        return {"ok": False, "steps": [],
                "error": ("用户指令冻结 SPEC 须先解冻，禁止绕过冻结直接继续自动修复"
                          "（unfreeze_spec 后再处置）")}
    sm = _sm(proot)
    updates = {"frozen": False, "error": None, "frozen_until": None}
    updates.update(_RETRY_COUNTER_RESETS)
    # 人工重置基线（code-review item 043e9fdd3ac7）：只清零不写可被对账识别
    # 的锚点时，对账组件 _reconcile_impl_budget 的不变量（used == runs 正常
    # 收工 run 数）会在下一轮实现 run 收工对账时把 used 改写回历史 run 数——
    # 人工重置在一个周期内被静默回滚，预算闸门随即再次冻结，本动作承诺的
    # 「重新获得完整自动修复预算」不成立（预算耗尽的常见成因是多次正常收工
    # 失败，此类 spec 无任何豁免标记、对账必然自动改数）。清零前取当前 used
    # 作基线同批落盘，对账口径变为 max(0, run 数 − 基线)：历史 run 数不再
    # 回滚清零，重置后新产生的 run 消耗照常累计，闸门再次耗尽仍生效
    # （多次人工重置后基线与 completed 全量计数的口径错位，由对账组件
    # _reconcile_impl_budget 的重锚自愈兜底，见 budget.py）。
    try:
        prev_used = int(entry.get("_impl_run_budget_used", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        prev_used = 0
    updates[BUDGET_MANUAL_RESET_BASELINE_FIELD] = max(0, prev_used)
    updates["_impl_run_budget_used"] = 0
    if not sm.update_spec(spec, updates):
        # 与 reset_verification 同口径（写入必留痕）：spec 在前置校验后被并发
        # 软删除/写入被拒时清计数未落盘，WARNING 留痕并如实返回失败，
        # 不再继续 transition（对缺失 spec 行为未定义）伪装成功。
        logger.warning(
            "continue_auto_fix 清计数失败：spec 已并发删除或写入被拒，"
            "裁决未落盘（spec=%s）",
            spec,
        )
        return {"ok": False, "steps": [],
                "error": "spec 已并发删除或写入被拒，裁决未落盘"}
    if not sm.transition(spec, "ready", channel="manual"):
        # 复位转换结果如实回报（code-review item 5f650e3b6404）：快照与
        # transition 之间 spec 被并发改写或转换被拒时未生效，error 已被上一步
        # 清空、spec 仍滞留 blocked——不得宣称「BLOCKED→READY 回实现通道」。
        logger.warning(
            "continue_auto_fix 复位转换未生效：BLOCKED→READY 被拒或未落盘，"
            "spec 仍滞留 blocked（spec=%s）",
            spec,
        )
        return {"ok": False, "steps": [],
                "error": "复位转换未生效：BLOCKED→READY 转换被拒或未落盘"}
    kicked = _kick_step_suffix(proot, spec)
    steps = [
        "解冻并清零实现预算与验证链重试计数（重新获得完整自动修复预算）",
        "BLOCKED→READY 回实现通道" + kicked,
    ]
    if note:
        steps.append(f"裁决依据：{note}")
    return {"ok": True, "steps": steps, "status": "ready", "error": None}


def _exec_raise_budget(project_root, spec: str) -> dict:
    """raise_budget：agents.token_budget_millions 翻倍 + 复位告警幂等标记。"""
    from .config_admin import write_config

    proot = Path(project_root)
    current_val = 50.0
    try:
        # 翻倍基数取**生效**预算（code-review item 3de34b86c99e）：项目级
        # read_config 回显只对真 int 生效（_echo_agents_int_keys 过滤）且不含
        # 用户级继承——预算只配在用户级（如生效 80M）或项目级为 float（如 0.5）
        # 时读到 None 会误回缺省 50，「翻倍」语义失真且项目级显式值从此覆盖
        # 用户级。改经 ConfigLoader.resolve_config 取用户级+项目级深合并后的
        # 原始值（int/float 均参与运算，bool 排除），与预算检查器
        # （token_budget._get_config 生效值口径）一致。
        from core.config import ConfigLoader

        effective = ConfigLoader.resolve_config(proot)
        raw = (effective.get("agents") or {}).get("token_budget_millions")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            current_val = float(raw)
    except Exception:  # noqa: BLE001 — 读侧任何异常按缺省 50 兜底（宁缺毋 500）
        pass
    if current_val <= 0:
        # 0=关闭语义无法翻倍，回缺省基线翻倍（与 _check_token_budget 缺省一致）
        current_val = 50.0
    new_val = current_val * 2
    new_val_i = int(new_val) if float(new_val).is_integer() else new_val
    r = write_config(proot, {"agents": {"token_budget_millions": new_val_i}}, scope="project")
    if not r.get("ok"):
        return {"ok": False, "steps": [], "error": f"写入预算配置失败: {r.get('error')}"}
    steps = [f"agents.token_budget_millions {current_val:g}M → {new_val:g}M"
             "（写入 .fenix/config.yaml）"]
    # 幂等标记复位失败不再静默成功（code-review item 7e377b667b7b）：update_spec
    # False（spec 不在 STATE.md/写入被拒）或异常曾被 `except: pass` 吞掉且仍追加
    # 成功步骤——token_budget.py 的幂等门（`ratio >= 1.0 and not alert_flag`）会让
    # 下次预算耗尽不再告警，裁决看似闭环、spec 实则静音。预算翻倍此时已生效且
    # 不可安全回退（回退会让重试再翻倍），故保持 ok:True，但 WARNING 留痕 +
    # 步骤警告如实透出，提示人工核查。
    try:
        sm = _sm(proot)
        # add-token-budget-escalation-tiers 1.2：复位集合改为遍历预算告警幂等
        # 标志常量集（单源 core.agent_runner.token_budget.TOKEN_BUDGET_ALERT_FLAGS，
        # 含 95% major 档 _token_major_95）——消除「加档忘复位」重复隐患（若
        # 95% 档先于翻倍存在而复位清单漏项，预算翻倍后 major 档即永久静默）。
        from core.agent_runner.token_budget import TOKEN_BUDGET_ALERT_FLAGS

        reset = {flag: False for flag in TOKEN_BUDGET_ALERT_FLAGS}
        if sm.update_spec(spec, reset):
            steps.append("已复位 " + "/".join(TOKEN_BUDGET_ALERT_FLAGS)
                         + " 告警幂等标记")
        else:
            logger.warning(
                "raise_budget 告警幂等标记复位失败 spec=%s（update_spec False）", spec
            )
            steps.append("警告：告警幂等标记复位失败（spec 未找到或写入被拒），"
                         "预算告警可能保持静默，请人工核查")
    except Exception as e:
        logger.warning("raise_budget 告警幂等标记复位异常 spec=%s: %s", spec, e)
        # 文案不逐档枚举（code-review item 09dfddc0e0ad）：异常可能发生在
        # TOKEN_BUDGET_ALERT_FLAGS import 之前，except 内不可安全引用该常量，
        # 且硬编码「80%/100%」在加档演进后会漏档（已漏 95% major）——改写
        # 「全部预算告警档位」与复位集合覆盖面同源语义。
        steps.append("警告：告警幂等标记复位异常，全部预算告警档位可能保持静默，"
                     "请人工核查")
    return {"ok": True, "steps": steps, "error": None}


def _exec_declare_no_artifacts(project_root, spec: str, note: str = "") -> dict:
    """declare_no_artifacts：原子写 worktree.has_build_artifacts=false 结案。

    写路径复用 write_config 受管通道（受管合并、mkstemp 唯一临时文件、
    文件头与错误口径统一），与 _exec_raise_budget 同范式。
    """
    from .config_admin import write_config

    proot = Path(project_root)
    r = write_config(proot, {"worktree": {"has_build_artifacts": False}}, scope="project")
    if not r.get("ok"):
        return {"ok": False, "steps": [], "error": f"写配置失败: {r.get('error')}"}
    steps = ["worktree.has_build_artifacts=false 已写入 .fenix/config.yaml"
             "（原子写，声明本项目无构建产物，结案）"]
    if note:
        steps.append(f"裁决依据：{note}")
    return {"ok": True, "steps": steps, "error": None}


# env 归因证据门（ENV_ATTR_* / env_attribution_evidence_gate）已下沉中性模块
# core.verdict_check 并在模块顶部 re-export（code-review item 2f6a1abab82a），
# 解除验证引擎核心反向依赖本层的层次倒置。


def _env_exemption_candidates(project_root, spec: str, disposition_id) -> list:
    """从验证报告非 pass 场景构建豁免候选清单（evo-fix-… 1.1）。

    每条豁免键 = 场景 id + 归一化失败签名（``scenario_fail_signature_body``
    与升级/门禁同口径）+ 场景定义 hash（``load_frozen_scenario_hashes`` 当前
    冻结定义，单源在 state_machine）+ 时效锚点 granted_at。disposition 落
    审计镜像（disposition_id 回链）。

    report.json 缺位/无场景时返回 []（不臆造豁免对象——下游双门读空清单
    fail-closed，放行退回 disposition 存量通道，行为与历史版本一致）。
    """
    from core.state_machine import load_frozen_scenario_hashes
    from core.verdict_check import load_report

    report = load_report(project_root, spec) or {}
    scenarios = report.get("scenarios") or []
    if not scenarios:
        return []
    hashes = load_frozen_scenario_hashes(project_root, spec)
    granted_at = datetime.now(timezone.utc).isoformat()
    out: list = []
    for sc in scenarios:
        if not isinstance(sc, dict):
            continue
        # pass/passed 之外全部入豁免候选：含 fail/error/warning 与 blocked-env
        # （judge 裁决「全部失败归 env」时 blocked-env 场景从未执行、无失败
        # 断言，签名退化为 blocked-env——同样是豁免对象；NON_PASS_STATUSES
        # 不含 blocked-env，不能用之作过滤，会整类漏授）。
        if sc.get("status") in ("pass", "passed"):
            continue
        # sid 口径对齐 state_machine.scenario_fail_signature（code-review
        # item 10c490de9daa）：仅 scenario_id is None 才回退 id——数字 id
        # 0/False 属合法 falsy 值，or 链会把它吞掉，写入的豁免键与校验键
        # id 粒度漂移、匹配恒落空。
        raw_sid = sc.get("scenario_id")
        if raw_sid is None:
            raw_sid = sc.get("id")
        sid = (str(raw_sid) if raw_sid is not None else "").strip()
        if not sid:
            continue
        out.append({
            "scenario_id": sid,
            "failure_signature": scenario_fail_signature_body(sc),
            "scenario_hash": hashes.get(sid, ""),
            "granted_at": granted_at,
            "disposition_id": str(disposition_id or ""),
            "source": "grant_env_exemption",
        })
    return out


def _write_env_exemptions_state(project_root, spec: str, disposition_id) -> str:
    """把豁免清单写入 spec 级 STATE 字段（evo-fix-… 1.1 豁免生效主源）。

    与既有 STATE 豁免按（场景 id, 失败签名）合并——同键刷新 granted_at/hash/
    disposition_id（重授予即续期），异键追加；总量超 ``ENV_EXEMPTION_MAX_
    ENTRIES`` 按 granted_at 保新截旧。读-合并-写整体收进 ``_mutate_locked``
    锁内回调（code-review item 1cf6a07fa28d，同模块 resume_cancelled_spec
    先例：合并基线取锁内最新条目，消除 read_one→update_spec 跨调用窗口在
    dashboard 与 daemon/admin 通道并发授予时后写者按陈旧快照覆盖先写者
    条目的丢更新面），返回空串=成功、非空=错误文本（调用方 fail-closed
    不执行重置）。
    """
    try:
        # 候选构建（报告/冻结定义读取）保持在锁外（resume_cancelled_spec 同款
        # 口径：锁内只做纯内存合并与落盘）。
        additions = _env_exemption_candidates(project_root, spec, disposition_id)
        sm = _sm(project_root)
        applied: dict = {}

        def _mutate(specs):
            fresh = specs.get(spec)
            if fresh is None:
                return False, False
            merged: dict = {}
            for item in parse_env_exemptions(fresh):
                key = (str(item.get("scenario_id") or ""),
                       str(item.get("failure_signature") or ""))
                merged[key] = item
            for item in additions:
                key = (str(item.get("scenario_id") or ""),
                       str(item.get("failure_signature") or ""))
                merged[key] = item  # 同键刷新（重授予=续期），异键追加
            exemptions = sorted(
                merged.values(),
                key=lambda it: str(it.get("granted_at") or ""),
            )
            if len(exemptions) > ENV_EXEMPTION_MAX_ENTRIES:
                exemptions = exemptions[-ENV_EXEMPTION_MAX_ENTRIES:]
            found = sm._apply_updates_entry(
                specs, spec,
                {ENV_EXEMPTIONS_FIELD: serialize_env_exemptions(exemptions)},
                applied,
            )
            return found, found

        if not sm._mutate_locked(_mutate):
            return f"spec '{spec}' 不存在，无法写 STATE 豁免字段（fail-closed）"
        sm._log_update_applied(spec, applied)
        return ""
    except Exception as e:
        logger.warning(
            "grant_env_exemption 写 STATE 豁免字段失败（spec=%s）: %s: %s",
            spec, type(e).__name__, e,
        )
        return "STATE 豁免字段写入失败（fail-closed，不执行重置）"


def _exec_grant_env_exemption(project_root, spec: str, note: str = "") -> dict:
    """grant_env_exemption：人工授予 env 豁免（fix-env-exemption-exit-reachability 4.2）。

    执行序列（fail-closed）：
      0. parse_state 前置校验：spec 存在且处于冻结/blocked/inconclusive 停车
         形态（与 reset_verification 状态门同判据，code-review item
         adb82402cfb6）——不满足零写失败拒绝，STATE/DISPOSITION 两笔持久
         写 MUST NOT 先于状态门落盘（否则重置被拒而豁免面半生效）；用户
         指令冻结同段零写失败拒绝（code-review item 79ec9db0acb6，须先解冻）；
      1. 写 spec 级 STATE 豁免字段（evo-fix-env-exemption-gate-conflict-… 1.1，
         场景 id+归一化失败签名+定义 hash+时效锚点）——豁免**生效主源**，
         升级握手与 verified 洗白门禁同源消费；条目 disposition_id 回链用
         预生成的放行记录 id（AdminStore 对已带 id 的 entry setdefault 保形）；
      2. 经 AdminStore 写 kind=DISPOSITION 放行记录（signal_type=inconclusive_loop、
         result 显式 env 豁免放行语义、note 落人工审计文本）——审计镜像，
         幂等锚点对齐既有 disposition 形态（``latest_resolved_disposition`` 按
         spec+signal_type+result∈{resolved, partially-resolved} 取最近一条，
         存量放行查询通道保留作回退）；
      3. 调 ``reset_verification`` 复用既有清计数/清验证进度路径（signal_type
         显式传入走 VERIFY_CHAIN_SIGNAL_TYPES 精确判别）。

    写入顺序有意「生效主源在前、审计镜像在后」（code-review item
    0c593cd9517a）：两笔持久写之间进程崩溃/镜像写失败时，半途滞留面收敛为
    「STATE 豁免在场而审计镜像缺页」——豁免本就是人工显式授予、生效面以
    STATE 为准（场景 hash+TTL 双锚可失效），且此时不含 result=resolved 放行
    锚点，不存在可被 ``latest_resolved_disposition`` 回退通道静默复用的陈旧
    放行；原「镜像在前」顺序的对应半途态是「放行锚点已落库而豁免面未生效」，
    后续同名 spec 重入验证链且经其它通道完成重置时，旧失败组合可经回退锚点
    被静默豁免（审计「先镜像后生效」无既有约定钉死，知识页
    verdict-env-exemption-handshake 只钉 fail-closed 不执行重置不变式）。

    DISPOSITION 或 STATE 写失败**不执行重置**（fail-closed）：握手/门禁查不
    到有效豁免会把重验后的全 env 轮再次拦截回升级停车——「重置了却没放行」
    正是 2026-10-03 死循环与 2026-10-05 双门矛盾的复发形态。放行 → 重置 →
    重验 → STATE 豁免命中放行 → 合法 verified（报告带回链）。

    Returns:
        {"ok": bool, "steps": [str], "target_status": str|null, "error": str|null,
         "disposition_id": str|null}
    """
    from core.admin_store import AdminStore, DISPOSITION

    proot = Path(project_root)
    # spec 存在性与可复位形态前置（code-review item adb82402cfb6）：本动词此前
    # 是全模块唯一不做 parse_state 前置校验的 spec 作用域裁决动词——DISPOSITION
    # （result=resolved 放行锚点）与 STATE 豁免字段（豁免生效主源）两笔持久写
    # 先于 reset_verification 内部状态门执行；告警与裁决之间 spec 并发流转到
    # 不可复位形态（done/pushed/ready/reviewing）或已不存在（陈旧/重放裁决，
    # 同模块 3628279ba8e6 为评审族修补过的同一事故面）时，重置被拒而放行记录
    # 与豁免字段已滞留生效，后续同名 spec 重入验证链即可被旧失败组合静默豁免。
    # 与 reset_verification 状态门同判据先拒（frozen/blocked/停车形态），不满足
    # 即零写失败——豁免面不得先于「可复位」前置落盘。
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "steps": [], "target_status": None,
                "disposition_id": None, "error": f"spec not found: {spec}"}
    entry = specs[spec]
    if not (is_spec_frozen(entry) or entry.get("status") == "blocked"
            or _is_inconclusive_parking_form(entry)):
        return {"ok": False, "steps": [], "target_status": None,
                "disposition_id": None,
                "error": (f"spec 未处于冻结/blocked/inconclusive 停车形态"
                          f"（当前 {entry.get('status')}），env 豁免重置被拒绝"
                          "（未写任何放行记录与豁免字段）")}
    # 用户指令冻结前置拒绝（code-review item 79ec9db0acb6，与同模块
    # reset_verification/skip_review_gate/_exec_review_unfreeze/
    # _exec_revise_scenario_reverify 的 FREEZE_ERROR_PREFIX 前置门同口径）：
    # 本动词复位段经 reset_verification（signal_type=inconclusive_loop）剥
    # 冻结清 error，用户指令冻结 spec 的在册 inconclusive 告警上选本选项即
    # 静默解除人工冻结——零写失败拒绝（同上方状态门 fail-closed 口径：放行
    # 记录与豁免字段 MUST NOT 先于前置落盘），人工冻结先解冻再处置。
    if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
        return {"ok": False, "steps": [], "target_status": None,
                "disposition_id": None,
                "error": ("用户指令冻结 SPEC 须先解冻，禁止绕过冻结直接授予"
                          " env 豁免（unfreeze_spec 后再处置；未写任何放行"
                          "记录与豁免字段）")}
    # AdminStore ``(tag, msg)`` 双参口径适配单源（原内联 _AdminStoreTagLogger
    # 已收敛至 _logutil.TagLoggerAdapter，code-review item fa5e403e58d1）。
    store = AdminStore(proot, TagLoggerAdapter(logger))
    audit_note = note or "人工授予 env 豁免：失败确属环境且不可修复，放行重验"
    steps: list = []
    # 放行记录 id 预生成（code-review item 0c593cd9517a）：顺序对调后 STATE
    # 豁免条目的 disposition_id 回链先于 DISPOSITION 落库就需要该 id；
    # AdminStore._normalize_entry 对已带 id 的 entry setdefault 保形
    # （uuid4().hex[:12] 同款形态，append 原样落盘不二次生成）。
    disposition_id = uuid.uuid4().hex[:12]
    # ── 步骤 1：STATE 豁免字段写入（生效主源在前，item 0c593cd9517a）──
    # 场景 id+失败签名+定义 hash+时效，升级握手与 verified 洗白门禁同源消费
    # ——disposition 降为审计镜像。STATE 写失败不落 DISPOSITION、不执行重置
    # （fail-closed）：「重置了却没豁免」会让重验后的全 env 轮被门禁重新
    # 拦截，正是本 SPEC 要消除的矛盾形态；且此分支不再像旧顺序那样滞留已
    # 落库的 result=resolved 放行锚点（零半途滞留）。
    state_err = _write_env_exemptions_state(
        project_root, spec, disposition_id=disposition_id,
    )
    if state_err:
        return {"ok": False, "steps": [], "target_status": None,
                "disposition_id": None, "error": state_err}
    steps.append("已写 spec 级 STATE 豁免字段（场景 id+失败签名+定义 hash+时效，"
                 "握手与洗白门禁同源消费）")
    # ── 步骤 2：DISPOSITION 放行记录（审计镜像）──
    try:
        rec = store.append({
            "id": disposition_id,
            "kind": DISPOSITION,
            "signal_type": "inconclusive_loop",
            "spec": spec,
            "severity": "major",
            "description": (
                f"人工授予 env 豁免（'{spec}' judge 已裁决全部失败归 env、"
                f"豁免握手拦截 verified）"
            ),
            "action_taken": "grant_env_exemption",
            # result 显式 env 豁免放行语义：resolved 进 latest_resolved_
            # disposition 放行查询锚点（非 resolved 不构成放行，握手不认）。
            "result": "resolved",
            "note": audit_note,
        })
    except Exception as e:
        # 不外泄裸异常文本（code-review item e584a2ede367 同口径）。半途态
        # 已收敛为「STATE 豁免在场、审计镜像缺页」（见 docstring 写入顺序
        # 段）：无 result=resolved 放行锚点滞留、生效面以 STATE 为准，如实
        # 留痕不执行重置。
        logger.warning(
            "grant_env_exemption 写放行审计镜像失败（spec=%s）: %s: %s",
            spec, type(e).__name__, e,
        )
        return {"ok": False, "steps": steps, "target_status": None,
                "disposition_id": None,
                "error": ("env 豁免放行审计镜像写入失败（fail-closed，不执行重置；"
                          "STATE 豁免字段已落，生效面以 STATE 为准）")}
    if rec is None:
        # store 拒写（文件损坏留底被下限保护等，append 契约返回 None）：
        # 镜像记录未落盘，按 fail-closed 处置（item 2570ca39177a 先例）；
        # 半途态同上为「STATE 豁免在场、审计镜像缺页」，无放行锚点滞留。
        return {"ok": False, "steps": steps, "target_status": None,
                "disposition_id": None,
                "error": ("env 豁免放行审计镜像未落盘（store 拒写，fail-closed "
                          "不执行重置；STATE 豁免字段已落，生效面以 STATE 为准）")}
    steps.append(f"已落 env 豁免放行审计镜像（id={rec.get('id')}，result=resolved，"
                 f"存量放行查询通道保留作回退，豁免下轮 verified 合法生效带回链）")
    r = reset_verification(
        project_root, spec,
        note=f"授予 env 豁免后重置重验：{audit_note}" if note else "授予 env 豁免后重置重验",
        signal_type="inconclusive_loop",
    )
    steps.extend(r.get("steps") or [])
    merged = {
        "ok": bool(r.get("ok")),
        "steps": steps,
        "target_status": r.get("target_status"),
        "disposition_id": rec.get("id"),
        "error": r.get("error"),
    }
    if not r.get("ok") and not merged["error"]:
        merged["error"] = "放行记录已落库，但验证重置未成功"
    return merged


# [fenix-ignore:f4e35dd61657] 结构性拆分属后续演进项（suggestion 自述「后续演进时」），不在缺陷修复批内做，拆分回归风险大于收益
def _exec_revise_scenario_reverify(project_root, spec: str, note: str = "") -> dict:
    """revise_scenario_reverify：场景修订重验出口（evo-fix-… 2.1）。

    场景不可行/夹具缺供给时的人工修订通道：改写场景定义与夹具供给层文件
    （仅白名单路径）后重置重验。执行序列（任一步失败即停，不留半改状态）：

      1. 解析载荷：note 为 JSON
         ``{"scenarios": [...], "reason": "...",
            "fixture_files": [{"path": "...", "content": "..."}]}``，
         scenarios 必填（修订后的完整场景集，整体替换而非增量）；
      2. 修订预算前置：``_scenario_revision_count >= SCENARIO_REVISION_MAX_
         COUNT``（默认 2）→ 拒绝执行并 ``freeze_spec`` 转人工冻结——修订
         出口耗尽，继续修订只是把「场景设计不可行」往预算里藏；
      3. 夹具路径白名单（``validate_scenario_revision_paths``）：绝对路径/
         穿越/产品代码路径拒绝；
      4. 场景结构预校验（``validate_scenario_dicts``）：非法场景不入盘；
      5. 落盘：夹具文件按 project_root 锚定写入；场景集经
         ``prepare_scenarios_for_write`` 盖版本戳后**成对同覆盖**
         ``test_scenarios.json`` 与 ``_scenarios_full.json``（防对账回填旧
         定义，fix-frozen-scenario-shell-truncation 同款成对纪律）。
         逐文件写前快照，任一步失败按快照回滚本轮已写文件（不留半改状态
         与成对撕裂对，code-review item 97da350709f7）；回滚只还原文件
         本体，本轮 ``mkdir`` 新建的空父目录不回收——对 git 无 untracked
         散件面，仅留目录残留（item f390ce821d9b 注明的既有残留语义）；
      6. STATE：修订计数 +1、置 ``_scenario_revision_reverify_pending``
         （修订 re-entry 先于升级——下轮再失败时升级停车入口见旗标追加
         一次重验而非直接升级）、清 env 阻塞/inconclusive 停车字段
         （_RETRY_COUNTER_RESETS，含 ``_env_block_rounds`` 与退避窗）；
      7. 解冻 + implemented→testing 门禁转换 + 写调度唤醒信号重派 verifier。

    Returns:
        {"ok": bool, "steps": [str], "error": str|null, "frozen_manual": bool}
    """
    from .adjudication_choices import validate_scenario_revision_paths
    from core.pm_engine.verification.scenario_gate import atomic_write_text
    from core.verify_engine.scenarios import (
        prepare_scenarios_for_write,
        validate_scenario_dicts,
    )

    proot = Path(project_root)
    steps: list = []
    # spec 形态白名单前置（code-review item 9aadf4f53148）：步骤 5b 以裸
    # spec 拼 verify-progress 写路径并 mkdir 后原子写成对定义文件，仅靠
    # 「须在 STATE.md 注册」一道门禁不足——手改塞入含路径分隔符/「..」的
    # 名字可越出 verify-progress 甚至项目根。复用 kebab-case 权威正则白名单
    # （与 reset_verification 删除路径同防线，item a1e09f8181cd）；合规律
    # 名字不可能注册进 STATE.md，故按既有 not-found 形状拒绝。
    spec_shape_error = validate_scheduling_kick_spec(spec)
    if spec_shape_error:
        return {"ok": False, "steps": [], "error": spec_shape_error,
                "frozen_manual": False}
    # 1. 载荷解析（note 传 JSON；裸文本视为缺载荷拒绝——修订 MUST 以结构化
    # 场景集为输入，凭一句「改一下」执行会让修订内容无据可查）
    payload = None
    try:
        payload = json.loads(note) if note and note.strip() else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = None
    if not isinstance(payload, dict):
        return {"ok": False, "steps": [], "error": (
            "revise_scenario_reverify 需要 JSON 载荷：{\"scenarios\": [...], "
            "\"reason\": \"...\", \"fixture_files\": [{\"path\", \"content\"}]}"
        ), "frozen_manual": False}
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        return {"ok": False, "steps": [],
                "error": "载荷 scenarios 缺失或为空（修订须给出完整场景集）",
                "frozen_manual": False}
    fixture_files = payload.get("fixture_files") or []
    if not isinstance(fixture_files, list):
        return {"ok": False, "steps": [], "error": "载荷 fixture_files 须为数组",
                "frozen_manual": False}
    # 非 dict 项须整体拒绝：夹具白名单步骤会静默跳过非 dict 项，而写盘循环对
    # 所有 item 调 .get——非 dict 项混入时会在前面的夹具已落盘后才抛
    # AttributeError，留下半改状态（违背「任一步失败即停，不留半改状态」）。
    if not all(isinstance(f, dict) for f in fixture_files):
        return {"ok": False, "steps": [],
                "error": "载荷 fixture_files 每项须为对象（{\"path\", \"content\"}）",
                "frozen_manual": False}
    # 非 str content 须在任何写盘前整体拒绝：str(content or "") 会把对象/
    # 数组/数字转成 Python repr 文本静默落盘，与调用方意图内容完全不同且无
    # 报错——违背「任一步失败即停，不留半改状态」契约。
    for f in fixture_files:
        content = f.get("content")
        if content is not None and not isinstance(content, str):
            return {"ok": False, "steps": [],
                    "error": ("载荷 fixture_files[].content 须为字符串"
                              f"（path={f.get('path') or ''}）"),
                    "frozen_manual": False}

    # 2. 修订预算前置（超限转人工冻结）
    specs = parse_state(proot)
    if spec not in specs:
        return {"ok": False, "steps": [], "error": f"spec not found: {spec}",
                "frozen_manual": False}
    entry = specs[spec]
    # 终态守卫（code-review item 71a8f2aca2ee）：done/pushed 终态不可逆，
    # 陈旧告警误选修订重验或注册表调整后，不得经下方 else 豁免通道把终态
    # spec 强拽回 testing。与同模块 activate_spec/resume_cancelled_spec/
    # set_spec_start_after/set_spec_budget 的终态拒绝口径对齐。
    if entry.get("status") in ("done", "pushed"):
        return {"ok": False, "steps": [],
                "error": (f"spec 已是终态（{entry.get('status')}），"
                          "不可修订重验（终态不可逆）"),
                "frozen_manual": False, "terminal": True}
    # 用户指令冻结前置拒绝（code-review item 4ac2caacab89，与同模块
    # reset_verification/skip_review_gate/_exec_review_unfreeze 的
    # FREEZE_ERROR_PREFIX 前置门同口径）：manual-intervention 桶选项集中
    # 本动作缺此门会让冻结 spec 产生该信号时人工选择即经步骤 6 直接写
    # frozen=False 并清 error 绕过冻结语义拽回 testing——须先解冻再处置
    # （对齐 resume_cancelled_spec 文案「须先解冻，禁止绕过」）。自动冻结
    # （场景争议/env 阻塞/预算闸门）写自有文案不携带该前缀，修订重验正是
    # 其设计出口（步骤 7 显式解冻），不受本门影响。
    if str(entry.get("error") or "").startswith(FREEZE_ERROR_PREFIX):
        return {"ok": False, "steps": [],
                "error": ("用户指令冻结 SPEC 须先解冻，禁止绕过冻结直接修订重验"
                          "（unfreeze_spec 后再处置）"),
                "frozen_manual": False}
    # 状态形态前置门（code-review item 1047f82f4911，与同模块
    # reset_verification / _exec_grant_env_exemption 状态门同判据）：本动词
    # 此前仅有终态拒绝与用户指令冻结前缀两道守卫，ready/reviewing/drafted/
    # verified 等非验证链形态一律放行——在册告警悬置期间 spec 经其它人工
    # 通道流转后，陈旧/重放裁决即经下方步骤 7 else 显式豁免通道直写
    # status=testing 绕过实现派发，且此刻修订计数已先行 +1、场景/夹具文件
    # 已改写。与 reset_verification 同判据先拒：不满足放行形态即零写失败
    # 拒绝（STATE 零变更、不写任何场景/夹具文件；门须置于修订预算冻结与
    # 步骤 5 落盘之前，防对不可复位形态先行写冻结/改文件）。
    if not (is_spec_frozen(entry)
            or entry.get("status") in ("blocked", "testing", "implemented")
            or _is_inconclusive_parking_form(entry)):
        return {"ok": False, "steps": [],
                "error": (f"spec 未处于冻结/blocked/inconclusive 停车形态"
                          f"（当前 {entry.get('status')}），修订重验被拒绝"),
                "frozen_manual": False}
    try:
        revision_count = int(entry.get(SCENARIO_REVISION_COUNT_FIELD) or 0)
    except (TypeError, ValueError):
        revision_count = 0
    if revision_count >= SCENARIO_REVISION_MAX_COUNT:
        fr = freeze_spec(
            proot, spec,
            reason=(f"场景修订次数达上限（{SCENARIO_REVISION_MAX_COUNT}）："
                    "修订出口耗尽转人工——场景设计不可行须人工重审验证方案"),
        )
        steps.append(
            f"修订次数已达上限（{revision_count}/{SCENARIO_REVISION_MAX_COUNT}），"
            f"拒绝修订并冻结转人工（frozen={fr.get('frozen')}）"
        )
        return {"ok": False, "steps": steps,
                "error": (f"场景修订次数达上限（{SCENARIO_REVISION_MAX_COUNT}），"
                          "已冻结转人工"), "frozen_manual": True}

    # 3. 夹具路径白名单（先校验全部路径再动盘——任一非法即整体拒绝）
    fixture_paths = [str(f.get("path") or "") for f in fixture_files
                     if isinstance(f, dict)]
    whitelist_error = validate_scenario_revision_paths(proot, fixture_paths)
    if whitelist_error:
        return {"ok": False, "steps": steps, "error": whitelist_error,
                "frozen_manual": False}

    # 4. 场景结构预校验（validate_scenario_dicts 返回逐条错误清单）
    errors = validate_scenario_dicts(scenarios)
    if errors:
        return {"ok": False, "steps": steps,
                "error": "场景定义校验失败：" + "；".join(errors[:3]),
                "frozen_manual": False}

    # 5. 落盘公共骨架（写前快照 + 失败回滚，item 97da350709f7）：docstring
    # 承诺「任一步失败即停，不留半改状态」——夹具与场景成对文件写入前逐
    # 文件快照，任一步失败按快照回滚本轮已写文件（仿 _exec_untrack_stray_wip
    # 的 gi_backup/_abort 骨架），不留半改夹具与「新一个旧一个」成对撕裂对。
    written: list = []  # 本轮已落盘 (Path, 写前 bytes|None)，失败按此回滚

    def _rollback_written() -> int:
        n = len(written)
        for path, snap in reversed(written):
            try:
                if snap is None:
                    path.unlink(missing_ok=True)
                else:
                    # 原子还原（code-review item 9caae0d42f0d）：与正向写入
                    # 同口径（唯一临时名 + fsync + os.replace），防回滚中途
                    # 崩溃/掉电在目标路径留半截恢复文件——复用模块内
                    # _atomic_write_bytes（同 _exec_untrack_stray_wip 还原
                    # 路径），失败仍经下方 except OSError 留痕不掩盖原失败。
                    _atomic_write_bytes(path, snap)
            except OSError as e:
                # 回滚尽力而为：失败仅留痕，不掩盖原始失败原因
                logger.warning(
                    "revise_scenario_reverify 回滚 %s 失败: %s: %s",
                    path, type(e).__name__, e,
                )
        written.clear()
        return n

    # 5a. 夹具文件落盘（project_root 锚定；路径已过白名单）
    for item in fixture_files:
        rel = str(item.get("path") or "").strip()
        target = proot / rel
        try:
            snap = target.read_bytes() if target.exists() else None
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, str(item.get("content") or ""))
            written.append((target, snap))
            steps.append(f"已写夹具文件 {rel}")
        # 与 5b 同口径捕 (OSError, TypeError, ValueError)（code-review item
        # b2a461a084ef）：content 过「须为字符串」校验后仍可携带 \udXXX 未配
        # 对代理字符，atomic_write_text 文本模式写盘抛 UnicodeEncodeError
        # （ValueError 子类、非 OSError）——仅捕 OSError 会让该异常穿透
        # _rollback_written，本轮已写盘夹具残留半改状态。
        except (OSError, TypeError, ValueError) as e:
            logger.warning(
                "revise_scenario_reverify 写夹具文件失败（spec=%s path=%s）: %s: %s",
                spec, rel, type(e).__name__, e,
            )
            rolled = _rollback_written()
            if rolled:
                steps.append(f"夹具写入失败，已回滚本轮已写文件（{rolled} 个）")
            return {"ok": False, "steps": steps,
                    "error": f"夹具文件写入失败：{rel}", "frozen_manual": False}

    # 5b. 场景集成对落盘（同覆盖 test_scenarios.json 与 _scenarios_full.json）。
    # 两次独立原子写按「先 _scenarios_full 后 test_scenarios」固定顺序（对账
    # 回填以 test_scenarios.json 为权威源，后写使中断撕裂对收敛回旧一致态而
    # 非触发既有回填缺陷）；第二次写失败时按快照回滚成对两文件。
    versioned = prepare_scenarios_for_write(scenarios)
    vp_dir = proot / ".fenix" / "verify-progress" / spec
    try:
        vp_dir.mkdir(parents=True, exist_ok=True)
        body = json.dumps(versioned, ensure_ascii=False, indent=2)
        for pair_path in (vp_dir / "_scenarios_full.json",
                          vp_dir / "test_scenarios.json"):
            snap = pair_path.read_bytes() if pair_path.exists() else None
            atomic_write_text(pair_path, body)
            written.append((pair_path, snap))
    except (OSError, TypeError, ValueError) as e:
        logger.warning(
            "revise_scenario_reverify 场景落盘失败（spec=%s）: %s: %s",
            spec, type(e).__name__, e,
        )
        rolled = _rollback_written()
        if rolled:
            steps.append(f"场景落盘失败，已回滚本轮已写文件（{rolled} 个，"
                         "含成对定义文件，不留撕裂对）")
        return {"ok": False, "steps": steps,
                "error": "修订场景集落盘失败（成对定义文件写入异常）",
                "frozen_manual": False}
    steps.append(f"已修订场景集（{len(versioned)} 条，成对覆盖 "
                 "test_scenarios.json 与 _scenarios_full.json）")

    # 6+7. STATE：计数 +1、置 re-entry 旗标、清停车字段、解冻、testing、唤醒
    sm = _sm(proot)
    # 簿记写收进 _mutate_locked 锁内回调（code-review item 964beb3d201b，
    # 同模块 resume_cancelled_spec / _write_env_exemptions_state 锁内范式）：
    # 夹具与场景成对写盘（步骤 5）夹在步骤 2 的 parse_state 快照与本写之间、
    # 窗口可达秒级，期间并发写者可能已改写修订计数/冻结态/error/重试计数器
    # ——原实现按锁外快照盲写（计数 +1 基于快照值、补偿还原按快照旧值），
    # 会把并发新值覆写回陈旧值。锁内口径：
    #   - 增量基线取锁内最新修订计数（_bump_counter 原子读改写同范式）并
    #     复核修订预算上限（步骤 2 快照判定后预算被并发修订耗尽时不借陈旧
    #     计数绕过硬门）；合并进写的内容不再含任何锁外快照值，无陈旧值可被
    #     复活——比「快照锚点比对弃写」更强；
    #   - 清零前的重试计数器/冻结态/error 原值在锁内捕获（cleared，即实际
    #     被本写清掉/推进的值，非步骤 2 快照），供步骤 7 失败分支的补偿写
    #     条件还原（c66bef46e771 + 6e0a8b6533a9 语义不变）；
    #   - 锁内只做纯内存合并与落盘（_apply_updates_entry，resume_cancelled_
    #     spec 同款），不调 update_spec——同进程二次 flock 自阻塞
    #     （_mutate_locked docstring 红线），无重入死锁面。
    applied_bookkeeping: dict = {}
    cleared: dict = {}       # 锁内捕获的步骤 6 清零/推进前值（补偿还原锚）
    apply_reject: dict = {}  # 锁内拒绝原因（并发删除/预算耗尽），带出锁外留痕

    def _mutate_revision_bookkeeping(specs):
        fresh = specs.get(spec)
        if fresh is None:
            # 前置校验后 spec 被并发软删除（resume_cancelled_spec 同款显式
            # 缺席早退）：失败形状由锁外失败分支如实返回
            apply_reject["reason"] = "spec 已并发软删除"
            return False, False
        try:
            fresh_count = int(fresh.get(SCENARIO_REVISION_COUNT_FIELD) or 0)
        except (TypeError, ValueError):
            fresh_count = 0
        if fresh_count >= SCENARIO_REVISION_MAX_COUNT:
            apply_reject["reason"] = (
                f"修订次数已被并发修订推进至上限"
                f"（{fresh_count}/{SCENARIO_REVISION_MAX_COUNT}）"
            )
            return False, False
        for k in _RETRY_COUNTER_RESETS:
            cleared[k] = fresh.get(k)
        cleared[SCENARIO_REVISION_COUNT_FIELD] = fresh_count
        cleared["frozen"] = fresh.get("frozen")
        cleared["error"] = fresh.get("error")
        updates = dict(_RETRY_COUNTER_RESETS)
        updates.update({
            SCENARIO_REVISION_COUNT_FIELD: fresh_count + 1,
            # 旗标在 _RETRY_COUNTER_RESETS 里被清 False，此处覆盖置位——顺序敏感
            SCENARIO_REVISION_PENDING_FIELD: True,
            "frozen": False,
            "error": None,
        })
        found = sm._apply_updates_entry(specs, spec, updates, applied_bookkeeping)
        return found, found

    def _compensate_revision_bookkeeping():
        # 修订簿记补偿还原共用块（code-review item b8fd732614cd 提取；
        # 964beb3d201b 锁内条件化）：按锁内捕获的清零前值（cleared，即实际
        # 被步骤 6 清掉/推进的值）还原修订计数/重验旗标与被清零的重试计数器
        # （失败轮/退避窗/judge 预算等，防调度退避与失败轮预算被静默抹除，
        # c66bef46e771 + 6e0a8b6533a9）；冻结态与 error 同批还原，防冻结
        # 静默解除、调度据此捞起该 spec（4ac2caacab89）。补偿写同样收进
        # _mutate_locked 锁内且逐字段条件还原——仅当最新值仍等于步骤 6 写入
        # 值（仍是本动作残留）才还原：并发写者已再次改动的字段（计数再推进/
        # 重新冻结/error 新文案）不回写陈旧值。按值等价判「仍是残留」是
        # 启发式（并发写者写同值时不可区分），方向保守：宁少还原不覆写并发
        # 新值。补偿写再失败经 steps 如实留痕供人工核对。仅限步骤 6 落盘后
        # 的失败分支调用。
        step6_count = cleared.get(SCENARIO_REVISION_COUNT_FIELD, 0) + 1
        applied_comp: dict = {}

        def _mutate(specs):
            fresh = specs.get(spec)
            if fresh is None:
                return False, False
            restore: dict = {}
            if fresh.get(SCENARIO_REVISION_COUNT_FIELD) == step6_count:
                restore[SCENARIO_REVISION_COUNT_FIELD] = cleared[
                    SCENARIO_REVISION_COUNT_FIELD]
            for k in _RETRY_COUNTER_RESETS:
                if k == SCENARIO_REVISION_PENDING_FIELD:
                    # 修订重验旗标单独判残留（code-review item a24da2f2c5bd）：
                    # 步骤 6 在 _RETRY_COUNTER_RESETS 清 False 基础上覆盖置
                    # True（_mutate_revision_bookkeeping 顺序敏感覆盖），残留
                    # 判据须按步骤 6 实际写入值 True 匹配——沿用复位默认值
                    # False 判等，True != False 恒不匹配，旗标滞留 True 不还
                    # 原（下次升级被误判修订 re-entry 追加重验轮）；并发写者
                    # 已清旗标（False）时反被误判残留覆写回 cleared 陈旧值。
                    if fresh.get(k) is True:
                        restore[k] = cleared[k]
                    continue
                if fresh.get(k) == _RETRY_COUNTER_RESETS[k]:
                    restore[k] = cleared[k]
            if fresh.get("frozen") is False:
                restore["frozen"] = cleared.get("frozen")
            if fresh.get("error") is None:
                restore["error"] = cleared.get("error")
            if not restore:
                # 最新条目已无本动作残留可还原（相关字段全被并发改写）：
                # 零写落盘（changed=False），不空刷 updated 时间戳
                return True, False
            return sm._apply_updates_entry(specs, spec, restore, applied_comp), True

        if sm._mutate_locked(_mutate):
            steps.append("已补偿还原 STATE 修订簿记"
                         "（修订计数/重验旗标/重试计数器/冻结态与 error，"
                         "锁内按最新值条件还原）")
            if applied_comp:
                sm._log_update_applied(spec, applied_comp)
        else:
            steps.append("STATE 修订簿记补偿还原未生效"
                         "（修订计数/旗标/重试计数器/冻结态待人工核对）")

    if not sm._mutate_locked(_mutate_revision_bookkeeping):
        # STATE 写失败也须回滚（code-review item a4702f0e5a65）：场景集与
        # 夹具已落盘而修订计数/重验旗标未落，是修订内容与 STATE 脱钩的
        # 半改态——按快照还原本轮已写文件，守住「不留半改状态」承诺。
        rolled = _rollback_written()
        if rolled:
            steps.append(f"STATE 写入失败，已回滚本轮已写场景/夹具文件（{rolled} 个）")
        reject = apply_reject.get("reason")
        return {"ok": False, "steps": steps,
                "error": ("修订 STATE 写入未生效（update_spec 拒绝"
                          + (f"：{reject}" if reject else "") + "）"),
                "frozen_manual": False}
    sm._log_update_applied(spec, applied_bookkeeping)
    steps.append(f"已记修订次数（{cleared[SCENARIO_REVISION_COUNT_FIELD] + 1}"
                 f"/{SCENARIO_REVISION_MAX_COUNT}）并置修订重验旗标")
    old_status = entry.get("status")
    if old_status == "testing":
        steps.append("spec 已在 testing，无需状态转换")
    elif old_status == "implemented":
        if not sm.transition(spec, "testing", channel="manual"):
            # 转换失败同样回滚（code-review item a4702f0e5a65）：场景文件
            # 已是新集而状态滞留 implemented，回滚文件使 STATE 与盘面一致。
            rolled = _rollback_written()
            if rolled:
                steps.append(f"状态转换失败，已回滚本轮已写场景/夹具文件（{rolled} 个）")
            # 补偿还原步骤 6 已落盘的修订簿记与被清零的重试计数器
            # （code-review item c66bef46e771 + 6e0a8b6533a9）：防白耗修订
            # 预算与「STATE 已记修订待重验、盘面仍旧场景集」半改态；冻结态
            # 与 error 同批按快照还原（code-review item 4ac2caacab89），防
            # 冻结静默解除、调度据此捞起该 spec——块体与直改失败分支共用
            # （code-review item b8fd732614cd 提取）。
            _compensate_revision_bookkeeping()
            return {"ok": False, "steps": steps,
                    "error": ("修订后状态转换未生效（IMPLEMENTED→TESTING 被拒；"
                              "场景文件与 STATE 修订簿记（含重试计数器）均已还原）"),
                    "frozen_manual": False}
        steps.append("IMPLEMENTED→TESTING 门禁转换（channel=manual）")
    else:
        # 冻结/blocked 等形态经显式豁免通道直改（force_advance 同款：updates
        # 自带 frozen 键过冻结剥离守卫——步骤 6 与本写之间被并发重新冻结时
        # status 亦不被剥离，code-review item d767e4ae2f67），留 Transition 痕。
        # 直改收进 _mutate_locked 锁内回调（code-review item 663ed83469aa，与
        # 同模块 resume_cancelled_spec 锚点锁内复核 dbc51407f377 同口径）：
        # implemented 分支经 sm.transition 在锁内基于最新条目原子复核，本分支
        # 原按步骤 2 快照盲写（update_spec 不做 VALID_TRANSITIONS 校验）——
        # 快照与本写之间隔着夹具/场景成对写盘（步骤 5，窗口可达秒级），期间
        # spec 若被并发流转到 ready/done 等其它形态，陈旧裁决直写会把它拽回
        # testing（终态守卫同样只看快照）。锁内以最新条目复核 status 仍等于
        # 步骤 2 快照形态（步骤 6 簿记写不动 status，本写前 status 是唯一
        # 未被本动作改写的形态锚点；冻结已被步骤 6 解除，frozen 不能作锚）
        # 才并入写；失配或并发软删除时放弃本写（STATE 零变更），走既有
        # 回滚+补偿路径如实返回失败，与 implemented 分支的写入时复核口径对齐。
        status_reject: dict = {}  # 锁内拒绝原因（并发删除/状态流转），带出锁外留痕
        applied_status: dict = {}

        def _mutate_status(specs):
            fresh = specs.get(spec)
            if fresh is None:
                # 步骤 6 簿记写后 spec 被并发软删除（resume_cancelled_spec
                # 降级分支同款显式缺席早退）：失败形状由锁外失败分支如实返回
                status_reject["reason"] = "spec 已并发软删除"
                return False, False
            fresh_status = fresh.get("status")
            if fresh_status != old_status:
                status_reject["reason"] = (
                    f"status 已被并发流转（快照 {old_status} → 最新 {fresh_status}），"
                    "放弃陈旧裁决直写"
                )
                return False, False  # 放弃本次直改：STATE 零变更
            # 解冻写面清机器冻结来源标记（code-review item db6a4b169716）：
            # 步骤 6 已随 _RETRY_COUNTER_RESETS 清过，本写重申同批清理——
            # 步骤 6 与本写之间被并发机器冻结（freeze_for_human 重写两键）时，
            # 本写解冻不清则残留标记在用户后续人工重冻结时被回扫误判。
            found = sm._apply_updates_entry(
                specs, spec,
                {"frozen": False, "status": "testing",
                 "_frozen_source": None, "_frozen_signal_type": None},
                applied_status)
            return found, found

        if not sm._mutate_locked(_mutate_status):
            # 直改失败同样回滚（code-review item a4702f0e5a65）：同属 STATE
            # 写失败分支，回滚文件避免「盘上新场景、STATE 未动」半改态。
            rolled = _rollback_written()
            if rolled:
                steps.append(f"状态直改失败，已回滚本轮已写场景/夹具文件（{rolled} 个）")
            # 直改失败同属步骤 6 之后的 STATE 写后段失败，补偿还原口径与
            # 转换失败分支一致（c66bef46e771 + 6e0a8b6533a9 + 4ac2caacab89）
            # ——共用同一补偿块（code-review item b8fd732614cd 提取）。
            _compensate_revision_bookkeeping()
            reject = status_reject.get("reason")
            return {"ok": False, "steps": steps,
                    "error": (f"状态 {old_status} → testing 直改未生效"
                              "（场景文件与 STATE 修订簿记（含重试计数器）均已还原）"
                              + (f"；{reject}" if reject else "")),
                    "frozen_manual": False}
        sm._log_update_applied(spec, applied_status)
        sm.logger.info(
            "state_machine",
            f"Transition: {spec} {old_status} → testing",
            {"channel": "manual", "note": "场景修订重验出口（revise_scenario_reverify）"},
        )
        steps.append(f"{old_status} → testing 显式豁免通道（修订重验）")
    steps.append("重派 verifier 重验" + _kick_step_suffix(proot, spec))
    if payload.get("reason"):
        steps.append(f"修订依据：{payload.get('reason')}")
    return {"ok": True, "steps": steps, "error": None, "frozen_manual": False}


# ── 主树散件根治族拆分（code-review item 2b295d77482e，D3 分组惯例）──
# evo-stray 系列主树 git 散件根治执行器已整体拆出 admin_stray_wip.py；
# 此处显式 re-export 全部迁出符号，旧导入路径（tests 与
# core.worktree_manager.stray_wip 经 admin_actions 导入
# parse_stray_wip_manifest / _exec_*）与 execute_adjudication_choice 的
# 映射分支、_exec_revise_scenario_reverify 的 _atomic_write_bytes 回滚
# 调用均经本模块命名空间解析，行为不变（机械搬移零逻辑改动）。
from .admin_stray_wip import (  # noqa: F401
    COMMIT_STRAY_WIP_SIGNAL_TYPE,
    UNTRACK_STRAY_WIP_SIGNAL_TYPE,
    UNTRACKED_CLAIM_SIGNAL_TYPES,
    UNTRACKED_STRAY_ARCHIVE_DIR,
    parse_stray_wip_manifest,
    _stray_manifest_comma_fragments,
    _git_out,
    _git_status_paths,
    _latest_stray_wip_manifest,
    _exec_commit_stray_wip,
    _path_already_ignored,
    _atomic_write_bytes,
    _gitignore_escape_entry,
    _append_gitignore_entries,
    _exec_untrack_stray_wip,
    _claim_untracked_manifest,
    _append_gitignore_and_commit,
    _stray_manifest_path_escapes,
    _exec_archive_untracked_stray,
    _exec_ignore_untracked_stray,
    _exec_delete_untracked_stray,
    _exec_claim_register_untracked_stray,
)


# ── 回归提醒车道裁决执行器（evo-add-adjudication-choice-coverage-and-stale-
# nudge 1.2）──────────────────────────────────────────────────────────────
# verify_regression_missing（全局 SIGNAL，不入告警区）三选的执行面：
# disable_regression_lane / waive_regression_missing 写项目级 marker 文件
# .fenix/regression_lane.json（code_fix 回归契约守卫在发射前读取——disabled
# 只跳过信号发射、waived 视同 regression 段已满足；删除文件即恢复）；
# draft_minimal_regression 清最新一条未 handled 记录的 escalated 标记重投
# （下一轮 _detect_family_explosion 摄取重投一次，走既有「仅补 regression
# 段」补段流程；MUST NOT 批量清历史记录，防重投风暴）。三项均为回归根治件
# 落地前的过渡 shim（注册表 desc 同源注明），根治件归档后随注册一并摘除。
# marker 属项目配置写（无 git 写副作用），沿 declare_no_artifacts 先例不做
# signal_type 绑定守卫。

REGRESSION_LANE_MARKER_RELPATH = os.path.join(".fenix", "regression_lane.json")


def _write_regression_lane_marker(project_root, mode: str, note: str) -> dict:
    """写回归提醒车道 marker（原子落盘，mkstemp+os.replace 单点）。

    ``mode`` 仅接受 "disabled" / "waived"（fail-closed：脏值拒绝，不留痕
    半态文件）。content 形态对齐 design：``{"mode", "reason", "created"}``；
    删除该文件即恢复默认行为（code_fix 读侧缺失/损坏 fail-open）。
    """
    from core.fs_utils import atomic_write_text  # noqa: PLC0415

    if mode not in ("disabled", "waived"):
        return {"ok": False, "steps": [],
                "error": f"非法 mode {mode!r}（仅 disabled/waived）"}
    proot = Path(project_root)
    marker = proot / REGRESSION_LANE_MARKER_RELPATH
    payload = {
        "mode": mode,
        "reason": (note or "").strip() or f"人工裁决：回归提醒车道 {mode}",
        "created": datetime.now(timezone.utc).isoformat(),
    }
    try:
        atomic_write_text(marker, json.dumps(payload, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 — 写盘失败不中断裁决流，告警由调用方保持未处理
        # 不外泄裸异常文本（code-review item e584a2ede367）：OSError 可携带
        # errno 等内部细节，客户端（alert-resolve 端点）收固定文案，细节经
        # 服务端日志留痕
        logger.warning(
            "regression_lane marker 写入失败（marker=%s）: %s: %s",
            marker, type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "marker 写入失败，详见服务端日志"}
    effect = ("code-fix 回归契约守卫不再发 verify_regression_missing 信号"
              "（批次 fail-closed 阻断行为不变）"
              if mode == "disabled"
              else "缺失 regression 段视同已豁免（不再发信号、不再阻断批次）")
    return {
        "ok": True,
        "steps": [
            f"已写 {REGRESSION_LANE_MARKER_RELPATH} mode={mode}（删除该文件即恢复）",
            f"生效语义：{effect}",
        ],
        "error": None,
        "marker_path": str(marker),
        "mode": mode,
    }


def _exec_draft_minimal_regression(project_root, note: str = "") -> dict:
    """清最新一条未 handled 的 verify_regression_missing 记录 escalated 标记。

    按 evidence「项目名=」（core.admin_store.evidence_project 解析单源）与
    project_root 名全等匹配、取 created 最新一条未 handled 记录，经
    ``store.update_records`` 单锁内只清该一条的 escalated（MUST NOT 批量清
    历史记录，防重投风暴）——下一轮 _detect_family_explosion 摄取重投
    Administrator，走既有 SIGNAL_RECOMMENDATION「仅补 regression 段」补段
    流程（补段成功由前置探测自动闭环；补段失败回归既有信号节流）。
    """
    from core.admin_store import SIGNAL, AdminStore, evidence_project  # noqa: PLC0415

    proot = Path(project_root)
    project_name = proot.name
    store = AdminStore(proot, logger=None)
    candidates = [
        r for r in store.read_all()
        if isinstance(r, dict)
        and r.get("kind") == SIGNAL
        and r.get("signal_type") == "verify_regression_missing"
        and not r.get("handled")
        and evidence_project(str(r.get("evidence") or "")) == project_name
    ]
    if not candidates:
        return {"ok": False, "steps": [],
                "error": (f"未找到项目 '{project_name}' 未 handled 的 "
                          "verify_regression_missing 记录（可能已收口或"
                          "evidence 缺「项目名=」字段）")}
    candidates.sort(key=lambda r: str(r.get("created") or ""), reverse=True)
    target = candidates[0]
    target_id = target.get("id")

    was_escalated = False

    def _clear_one(records):
        nonlocal was_escalated
        for r in records:
            if isinstance(r, dict) and r.get("id") == target_id:
                # 取锁内新读快照的真实前置值（而非 read_all 旧快照），
                # 读-写两次锁获取之间 escalated 可能已被其他写者改动
                was_escalated = bool(r.get("escalated"))
                r["escalated"] = False
                return True
        return False

    written = store.update_records(_clear_one)
    if written is None:
        return {"ok": False, "steps": [],
                "error": "告警存储拒写（corrupt 下限保护），escalated 未清除"}
    if not written:
        # read_all 快照与单锁改写之间的并发窗口：目标记录已被其他写者
        # 整体重写/裁剪出活跃记录集，_clear_one 未命中（写回无变更）——
        # 如实回报失败，调用方按 not-ok 保持告警未处理，不误标 handled
        return {"ok": False, "steps": [],
                "error": (f"目标记录 {target_id} 已变化（并发收口或被裁剪出"
                          "活跃记录集），escalated 未清除，请刷新后重试")}
    steps = [
        f"已清记录 {target_id} 的 escalated 标记（仅此一条，未批量清历史）",
        "下一轮巡检摄取重投 Administrator，走既有「仅补 regression 段」补段流程"
        "（补段成功由前置探测自动闭环）",
    ]
    if not was_escalated:
        steps.append("目标记录本就未标记 escalated（幂等确认，重投语义不变）")
    return {"ok": True, "steps": steps, "error": None,
            "record_id": target_id, "escalated_cleared": was_escalated}


def execute_adjudication_choice(project_root, spec: str, choice_id: str,
                                note: str = "", signal_type: str = "") -> dict:
    """choice_id → 后端动作统一映射执行器（add-human-adjudication-choices 4.1/4.2）。

    alert-resolve 端点与 Administrator 处置记录消费共用本执行器：同一动作
    映射、同一留痕格式，自动处置与人工下拉处置收敛为同一裁决空间（D1）。
    action 判定：signal_type 注册表内精确匹配优先；缺 signal_type 上下文时
    按 choice_id 全表反查（同一 id 在各信号下 action 语义一致；spec_scoped
    动作不再兜底放行，fix-global-signal-choice-execution 1.1）。
    作用域守卫（fix-global-signal-choice-execution 1.2）：spec 为空或占位
    'global' 的全局信号拒绝执行 spec_scoped choice；非作用域 choice 不受限。

    本函数只执行动作，不做告警 handled 标记与 disposition 留痕——由调用方
    （端点 / admin 消费路径）按各自通道收口。

    Returns:
        {"ok": bool, "choice_id": str, "action": str, "steps": [str],
         "error": str|null, ...动作附加字段}
    """
    from .adjudication_choices import _norm_signal_type, is_global_spec, resolve_choice

    if not choice_id or not str(choice_id).strip():
        return {"ok": False, "choice_id": choice_id or "", "action": None,
                "steps": [], "error": "choice_id is required"}
    choice_id = str(choice_id).strip()
    # 入口归一（code-review item 9cb854efb10b）：与 resolve_choice 注册表
    # 解析同口径（_norm_signal_type 单源）——否则带首尾空白的信号名在解析
    # 层判已注册放行，透传 reset_verification 却在 VERIFY_CHAIN_SIGNAL_TYPES
    # 精确判别处被拒（解析/执行口径漂移）；后续动词透传（reset_verification
    # 与 stray 执行器绑定守卫）统一用归一值。
    sig = _norm_signal_type(signal_type)
    # choice 解析收敛注册表单源（fix-global-signal-choice-execution 1.1）：
    # 桶内精确匹配 / 未注册信号全表反查（spec_scoped 动作不再兜底放行）同序
    # 同源，执行器与消费端守卫共用一套解析（resolve_choice）。
    choice, reason = resolve_choice(choice_id, sig)
    if choice is None:
        if reason == "not-in-bucket":
            # signal_type 已注册：choice 必须落在该信号选项集内（alert-resolve
            # 契约「按 alert 的 signal_type 校验 choice_id 合法」），不做跨信号放行
            return {"ok": False, "choice_id": choice_id, "action": None,
                    "steps": [],
                    "error": (f"非法 choice_id '{choice_id}'"
                              f"（不在信号 '{sig}' 的选项集内）")}
        if reason == "scoped-no-reverse":
            # 未注册 signal_type × spec 作用域动作：不再经全表反查兜底放行
            # （1.1 收紧）——历史上放行会在执行期才于 parse_state 处报错
            return {"ok": False, "choice_id": choice_id, "action": None,
                    "steps": [],
                    "error": (f"choice_id '{choice_id}' 为 spec 作用域动作，"
                              f"信号 '{sig}' 未注册裁决选项集，"
                              f"不经跨信号全表反查兜底放行")}
        return {"ok": False, "choice_id": choice_id, "action": None, "steps": [],
                "error": f"非法 choice_id '{choice_id}'（注册表无此选项）"}
    action = choice.get("action")
    # 全局信号作用域守卫（fix-global-signal-choice-execution 1.2）：spec 为空
    # 或占位 'global' 的信号无具体 spec 可操作，MUST NOT 执行 spec 作用域动作
    # （2026-10-02 ce27a93f9dca：全局指纹告警选 retry_review，执行器 parse_state
    # 报 spec not found 且同秒信号已被误记 handled）。非作用域 choice 不受影响。
    if choice.get("spec_scoped", True) and is_global_spec(spec):
        return {"ok": False, "choice_id": choice_id, "action": action,
                "steps": [],
                "error": (f"全局信号（spec={spec!r}）不可执行 spec 作用域动作 "
                          f"'{action}'（无 spec 可操作，信号保留待重审）")}

    try:
        if action == "reset_verification":
            r = reset_verification(project_root, spec, note=note, signal_type=sig)
        elif action == "grant_env_exemption":
            # fix-env-exemption-exit-reachability 4.2：授予 env 豁免（DISPOSITION
            # 放行 + 重置重验）
            r = _exec_grant_env_exemption(project_root, spec, note)
        elif action == "revise_scenario_reverify":
            # evo-fix-env-exemption-gate-conflict-… 2.1：场景修订重验出口
            # （白名单路径修订场景定义/夹具供给层 + 置 re-entry 旗标重验）
            r = _exec_revise_scenario_reverify(project_root, spec, note)
        elif action == "force_advance":
            r = force_advance(project_root, spec, target_status="done", note=note)
        elif action == "skip_review_gate":
            r = skip_review_gate(project_root, spec, note=note)
        elif action == "abandon":
            r = _exec_abandon(project_root, spec, note)
        elif action == "continue_auto_fix":
            r = _exec_continue_auto_fix(project_root, spec, note)
        elif action == "revise_reproposal":
            r = _exec_review_unfreeze(project_root, spec, note,
                                      "spec-review-rejected", "修订重评")
        elif action == "retry_review":
            r = _exec_review_unfreeze(project_root, spec, note,
                                      "spec-review-incomplete", "重派评审")
        elif action == "freeze_stop_loss":
            r = freeze_spec(project_root, spec, reason=note or "token 预算止损（人工裁决）")
            if r.get("ok") and not r.get("frozen") and r.get("error"):
                r = {"ok": False, "steps": [], "error": r.get("error")}
            elif r.get("ok") and r.get("frozen"):
                # 成功分支补 steps 留痕（code-review item c7f66c04f327）：与其余
                # 裁决动作响应口径对齐——alert-resolve 端点把 steps 回显给操作
                # 者，止损冻结不应缺席成功留痕；原状态已并入冻结 error，不重复。
                reason_txt = note or "token 预算止损（人工裁决）"
                if r.get("already_frozen"):
                    # 幂等重复执行（code-review item 32037dfcfccb）：spec 早已
                    # 冻结，本次无 →blocked 转换、STATE 记录的冻结原因仍是
                    # 最初 reason——steps 须如实陈述已处冻结态，不得宣称
                    # 本次发生转换；在跑计数是当前快照非本次停止数。
                    r["steps"] = [
                        "spec 已处于冻结态（幂等确认，本次未重复执行冻结）"
                        f" · 本次裁决原因：{reason_txt}"
                        f" · 当前在跑 agent {r.get('stopped_agents', 0)} 个",
                    ]
                else:
                    r["steps"] = [
                        f"已冻结 spec（status → blocked）· 原因：{reason_txt}"
                        f" · 停止 {r.get('stopped_agents', 0)} 个在跑 agent",
                    ]
        elif action == "raise_budget":
            r = _exec_raise_budget(project_root, spec)
        elif action == "declare_no_artifacts":
            r = _exec_declare_no_artifacts(project_root, spec, note)
        elif action == "ignore":
            r = {"ok": True, "steps": ["知情确认：仅关闭本条告警，不改动 spec 状态"],
                 "error": None}
        elif action == "ack_self_heal":
            # fix-global-signal-choice-execution 1.3：全局信号的非作用域收口
            # （确认自愈/继续观察）——仅留痕关断，不触碰任何 spec 状态机
            r = {"ok": True,
                 "steps": ["确认自愈/继续观察：仅留痕并关闭本条信号，不改动"
                           "任何 spec 状态"],
                 "error": None}
        elif action == "open_config":
            r = {"ok": True,
                 "steps": ["确认信号：请到 Dashboard 配置表单填写 "
                           "worktree.has_build_artifacts / build_artifact_paths"
                           "（本动作仅确认，不代填配置）"],
                 "error": None}
        elif action == "commit_stray_wip":
            # evo-add-commit-stray-wip-choice 2.1：提交主树散件 WIP（全局信号
            # 唯一 git 写动作；signal_type 绑定守卫在执行器内 fail-closed，
            # design D4——resolve_choice 非作用域全表反查通道对未注册信号
            # 可达本动作，执行器收口后任意其它 signal_type 零 git 写）。
            r = _exec_commit_stray_wip(project_root, note, sig)
        elif action == "untrack_stray_wip":
            # evo-recurring-stray-remediation 1.2：复发型主树散件当场根治
            # （第二个主树 git 写动作；signal_type 绑定守卫同款在执行器内
            # fail-closed，design D4 收口逻辑一致）。
            r = _exec_untrack_stray_wip(project_root, note, sig)
        elif action == "archive_untracked_stray":
            # evo-stray-untracked-escalation 3.1：untracked 散件显式归档
            # （主树文件移动 + 登记目录 ignore；signal_type 绑定白名单在
            # 执行器内 fail-closed，design D4 收口逻辑一致——tracked 桶与
            # info 信号零 git 写零文件触碰）。
            r = _exec_archive_untracked_stray(project_root, note, sig)
        elif action == "ignore_untracked_stray":
            # evo-stray-untracked-escalation 3.1：untracked 路径追加 .gitignore
            # （去重 + pathspec 独立提交；绑定白名单同款收口）。
            r = _exec_ignore_untracked_stray(project_root, note, sig)
        elif action == "delete_untracked_stray":
            # evo-stray-untracked-escalation 3.1：untracked 散件文件删除
            # （destructive，仅普通文件；绑定白名单同款收口，零 git 写）。
            r = _exec_delete_untracked_stray(project_root, note, sig)
        elif action == "claim_register_untracked_stray":
            # evo-untracked-stray-content-claim 1.3：untracked 散件认领·登记
            # 白名单（registry claimed_dirs 分区；零 git 写、零 .gitignore
            # 追加、不触碰文件本体；绑定白名单同款收口，resolve_note 回填
            # registry 变更详情）。
            r = _exec_claim_register_untracked_stray(project_root, note, sig)
        elif action == "disable_regression_lane":
            # evo-add-adjudication-choice-coverage-and-stale-nudge 1.2：停用
            # 回归提醒车道（写 marker mode=disabled；守卫 fail-closed 语义
            # 不变，仅不再发信号）。失败返回 ok=False——调用方按 not-ok
            # 保持告警未处理，不误关。
            r = _write_regression_lane_marker(project_root, "disabled", note)
        elif action == "waive_regression_missing":
            # 同上 1.2：框架豁免回归段（marker mode=waived，契约守卫把缺失
            # regression 段视同已满足，不发射、不阻断批次）。
            r = _write_regression_lane_marker(project_root, "waived", note)
        elif action == "draft_minimal_regression":
            # 同上 1.2：清最新一条未 handled 记录 escalated 重投补段（仅此
            # 一条，不批量清历史防重投风暴）。
            r = _exec_draft_minimal_regression(project_root, note)
        else:
            r = {"ok": False, "steps": [],
                 "error": f"注册表 action '{action}' 无执行器映射"}
    except Exception as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：执行器异常细节
        # 经服务端日志留痕，客户端（alert-resolve 端点）收固定文案
        logger.warning(
            "裁决动作执行异常（choice_id=%s action=%s spec=%s）: %s: %s",
            choice_id, action, spec, type(e).__name__, e,
        )
        return {"ok": False, "choice_id": choice_id, "action": action,
                "steps": [], "error": "动作执行异常"}
    if not isinstance(r, dict):
        r = {"ok": False, "steps": [], "error": "执行器返回非结构化结果"}
    r = dict(r)
    r.setdefault("steps", [])
    r["choice_id"] = choice_id
    r["action"] = action
    if not r.get("ok") and not r.get("error"):
        r["error"] = "动作未成功执行"
    return r
