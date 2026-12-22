"""core.dashboard.data.summary — 聚合视图/摘要（summary 组）。

refactor-dashboard-data-module D3 分组：本模块承载聚合视图职责域。
daemon/托管态检测、项目与 SPEC 摘要、摘要索引、概览。
"""

import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

# infra 轮次/失败计数常量子段（spec_summary/spec_detail 补推断口）
from core.state_machine import (
    INFRA_FAILURE_COUNT_FIELD,
    VERIFY_INFRA_ROUNDS_FIELD,
    # 2.1a 条目指纹的预算覆盖字段（budget.py 同源常量，经 state_machine 顶层
    # 导入可避开 pm_engine 包循环：pm_engine/__init__ → engine → dashboard.data）
    IMPL_RUN_BUDGET_OVERRIDE_FIELD,
)
# 取消保持标记归一读值单点（add-cancelled-spec-resume-action D1；叶子模块，无环）
from core.timelib import now_local, parse_ts
from .state import normalize_bool_flag
# blocked 处置相位判定（add-blocked-repairing-display 1.1）的两个既有单源：
# agent 前缀真源表（runs.py 已模块级导入同模块，无新环）与 run 终态映射公开名
# （core.code_review 跨包消费先例——公开名与私有定义单源绑定）
from core.agent_runner.run_files import RUN_ID_AGENT_PREFIXES
from .runs import RUN_TERMINAL_STATUS_MAP

# 服务端日志留痕出口（overview 降级摘要等；客户端只收固定文案，不外泄裸异常）
logger = logging.getLogger("fenixd.dashboard.summary")

# ── daemon 健康检测（D4：TTL memo 避免高频轮询重复 spawn tmux） ──────

_DAEMON_HEALTH_TTL = 5.0  # 秒；结果在 TTL 内复用
_DAEMON_HEALTH_CACHE: dict = {}  # key=规范化项目根, value=(状态, 时间戳)


def daemon_health(project_root) -> str:
    """项目 Fenix Harness daemon 是否在运行，返回 "running"/"stopped"。

    判定复用 core.fenix_session.is_running（进程检测为主：项目根下的
    fenixd.py / fenixd_supervisor.py 进程；/proc 不可用时回退 tmux session）。
    tmux 不可用、subprocess 异常或均未命中一律 "stopped"，
    不抛异常。带短 TTL memo，避免 overview 每 2s 轮询重复 spawn 子进程。
    """
    key = str(Path(project_root).expanduser().resolve())
    now = time.monotonic()
    cached = _DAEMON_HEALTH_CACHE.get(key)
    if cached is not None and now - cached[1] < _DAEMON_HEALTH_TTL:
        return cached[0]
    try:
        # D8：经门面延迟解析（_facade 替换时 patch("core.dashboard.data._is_running") 生效）
        import core.dashboard.data as _facade

        # [fenix-ignore:5d821006cf18] _is_running 是门面 D8 登记且被表征测试锁定的 patch 缝名（底层 core.fenix_session.is_running 本就公开），改公开名会使全部既有 patch 目标静默失效
        status = "running" if _facade._is_running(key) else "stopped"
    except Exception:
        status = "stopped"
    # [fenix-ignore:1c2a47e633fa] GIL 下 len/clear/单键写各自原子，最坏仅 TTL 内重复检测或丢一条缓存项，无数据损坏，暂不加锁
    if len(_DAEMON_HEALTH_CACHE) > 256:
        _DAEMON_HEALTH_CACHE.clear()
    _DAEMON_HEALTH_CACHE[key] = (status, now)
    return status


# ── 托管态检测（fix-supervisor-hosting-chain D3：managed/unmanaged/stopped）──

_HOSTING_STATE_TTL = 5.0  # 秒；结果在 TTL 内复用（与 daemon_health 同窗口）
_HOSTING_STATE_CACHE: dict = {}  # key=规范化项目根, value=(状态, 时间戳)


def hosting_state(project_root) -> str:
    """项目 daemon 托管态：managed / unmanaged / stopped。

    fix-supervisor-hosting-chain D3/D5：复用 core.fenix_session.hosting_state
    （supervisor 在跑 = managed；有 daemon 进程但无 supervisor = unmanaged；
    两者皆无 = stopped）。检测异常时以 "stopped" 兜底，不使请求 500。
    带短 TTL memo，避免 overview 高频轮询重复扫描 /proc。
    """
    key = str(Path(project_root).expanduser().resolve())
    now = time.monotonic()
    cached = _HOSTING_STATE_CACHE.get(key)
    if cached is not None and now - cached[1] < _HOSTING_STATE_TTL:
        return cached[0]
    try:
        # D8：经门面延迟解析（code-review item eb79f93c3752，与 daemon_health
        # 同打桩口径：patch("core.dashboard.data._fs_hosting_state") 生效）。
        # 不能复用门面的 hosting_state 名——门面该名已 re-export 本函数自身，
        # 经门面访问会自引用递归，故绑定别名 _fs_hosting_state。
        import core.dashboard.data as _facade

        state = _facade._fs_hosting_state(key)
    except Exception:
        state = "stopped"
    # [fenix-ignore:1c2a47e633fa] 同 daemon_health：GIL 下各 dict 操作原子，最坏仅 TTL 内重复扫描或丢一条缓存项，无数据损坏，暂不加锁
    if len(_HOSTING_STATE_CACHE) > 256:
        _HOSTING_STATE_CACHE.clear()
    _HOSTING_STATE_CACHE[key] = (state, now)
    return state


# ── project_summary 场景计数 memo（code-review item 20237ed45281）────────────
# project_summary（/api/overview、/api/projects 共用）的 scenario_count 对每
# spec 走 count_scenarios：resolve_spec_dir + 逐 capability 读 spec.md 全文并
# 逐行正则计数。该路径不经 SummaryIndex（后者仅以签名缓存服务 /api/specs），
# 是本文件读侧唯一未 memo 化的重复 IO 面。/api/overview 端点虽有结果级
# TTL∨签名缓存（project_routes._OVERVIEW_CACHE），但其签名含 runs 产物——
# 活跃 run 期间 jsonl 持续追加使签名高频翻转，冷算仍按 run 写入频率反复全文
# 计数；/api/projects 更是无结果缓存直连本聚合。取舍登记：场景计数是纯展示
# fail-open 信号、只在 planner 出题/修订 specs/ 目录时变化，仿
# _ARCHIVE_TREE_CACHE 的「目录签名 + 短 TTL」memo——specs/ 直接子项增删翻
# 目录签名即时失效；深层文件原地改写不翻目录签名，由 5s TTL 兜底陈旧上界
# （与 daemon_health/_ARCHIVE_TREE_CACHE 同窗口，同款理论角取舍）。键含规范
# 化项目根与 spec_dir 解析结果（多项目聚合安全，活跃/归档解析互不串键）；
# 目录 stat 失败不读写缓存、退化为现算，与 _arch_tree_sigs 同口径。
_SCENARIO_COUNT_TTL = 5.0  # 秒；与 daemon_health/_ARCHIVE_TREE_CACHE 同窗口
_SCENARIO_COUNT_CACHE: dict = {}  # (proot_key, spec_dir, dir_sig) -> (计数, monotonic)
_SCENARIO_COUNT_CACHE_MAX = 4096
_SCENARIO_COUNT_LOCK = threading.Lock()


def _cached_scenario_count(proot: Path, spec_name) -> int:
    """project_summary 的场景计数读侧（specs/ 目录签名 + 短 TTL memo）。

    与 spec_summary 的同名输出不同（后者由 SummaryIndex 的 _spec_dep_sigs
    签名缓存面覆盖，服务 /api/specs），本计数无上层失效键可复用，只能自建
    memo；count_scenarios 语义（fail-open 0、活跃优先/归档回退）经门面原样
    保留，本函数只做缓存层，不复制其解析口径。
    """
    import core.dashboard.data as _facade

    spec_dir = _facade.resolve_spec_dir(proot, spec_name)
    if spec_dir is None:
        # 无命中（含非法 spec 名）→ 0，与 count_scenarios 同口径
        return 0
    try:
        st = spec_dir.stat()
        dir_sig = (st.st_mtime_ns, st.st_size, st.st_nlink)
    except OSError:
        dir_sig = None
    key = (str(proot.resolve()), str(spec_dir), dir_sig)
    now = time.monotonic()
    if dir_sig is not None:
        with _SCENARIO_COUNT_LOCK:
            hit = _SCENARIO_COUNT_CACHE.get(key)
            if hit is not None and now - hit[1] < _SCENARIO_COUNT_TTL:
                return hit[0]
    count = _facade.count_scenarios(proot, spec_name)
    if dir_sig is not None:
        with _SCENARIO_COUNT_LOCK:
            if len(_SCENARIO_COUNT_CACHE) > _SCENARIO_COUNT_CACHE_MAX:
                _SCENARIO_COUNT_CACHE.clear()
            _SCENARIO_COUNT_CACHE[key] = (count, now)
    return count


def project_summary(name: str, path: str, specs=None) -> dict:
    """单个项目的聚合摘要（/api/projects、/api/overview 共用）。

    specs：可选的 parse_state 快照（{spec_name: entry}）。调用方已持有同
    一项目的解析结果时透传，避免 STATE.md 在同一次请求内被重复解析
    （overview 单次解析供摘要与统计两处消费）；省略时内部自行解析，
    行为与原先一致。
    """
    proot = Path(path)
    # D8：parse_state 经门面解析（tests patch 门面同名，与 overview 内 parse_state 一致）
    import core.dashboard.data as _facade

    if specs is None:
        specs = _facade.parse_state(proot)
    # 2026-11-28 批注 round 2（uidebug dashboard 会话 #2）：台账「SPEC 数」改显
    # 总数（活跃 + 归档）。parse_state 只覆盖 STATE.md 活跃清单；归档 SPEC 登记
    # 在 STATE.archive.md（parse_archived_state，缺失=空为常态分支，不报错）。
    # 仅并入计数——status_counts/task 等其余统计维持活跃口径不变。
    archived_specs = _facade.parse_archived_state(proot)
    status_counts = {}
    for e in specs.values():
        st = e.get("status", "?") or "?"
        status_counts[st] = status_counts.get(st, 0) + 1

    grand_done = grand_total = 0
    problems = 0
    # D2：runs 目录（含 archive）预扫一次按 spec 分组，task_progress 复用该
    # 文件集，不再每 spec 各自 glob（目录 glob 次数为常数；overview 每 2s
    # 轮询、/api/projects 共用本聚合，spec 数大时放大最明显）。
    runs_sigs = _runs_by_spec_sigs(proot)
    for sname in specs:
        entry = specs[sname]
        d, t = _facade.task_progress(
            proot, sname, entry.get("status", ""), files=[Path(p) for p in (runs_sigs.get(sname) or {})]
        )
        grand_done += d
        grand_total += t
        if entry.get("error") and entry.get("status") not in ("done", "pushed"):
            problems += 1

    # D2（code-review item 23710380b93f）：run 读取复用上方 _runs_by_spec_sigs
    # 预扫文件集展开，不再对 runs 目录做第二次全量 glob。归档副本随集传入，
    # 由 get_runs 按父目录名过滤（include_archive=False 语义），与原 glob
    # 路径同集。
    runs = _facade.get_runs(
        proot, files=[Path(p) for paths in runs_sigs.values() for p in paths]
    )
    active = sum(1 for r in runs if r["status"] in ("running", "empty"))
    active_by_type = {}
    for r in runs:
        if r["status"] in ("running", "empty"):
            active_by_type[r["agent_type"]] = active_by_type.get(r["agent_type"], 0) + 1

    # 获取项目描述（中英两键独立下发，project-description-bilingual：摘要索引
    # 缓存跨客户端共享，语言选择在展示侧按界面语言档做——后端不按请求
    # Accept-Language 改写，避免同缓存对不同客户端串语言）
    effective_config = _facade.read_effective_config(proot)
    description = effective_config.get("description", "")
    description_en = effective_config.get("description_en", "")

    # STATE.md mtime 单次容错读：先 exists 再 stat 的两次系统调用之间存在
    # TOCTOU 竞态（文件在间隙被删除——项目被移除/STATE.md 被迁移——则 stat
    # 抛 FileNotFoundError 使整个摘要失败），且同路径 exists+stat 属重复 IO。
    # 改为一次 stat + OSError 兜底；缺失时保持既有取值 0。
    try:
        state_st = (Path(path) / ".fenix" / "STATE.md").stat()
    except OSError:
        state_st = None

    # D8：daemon_health/hosting_state 经门面解析（tests patch 门面同名）
    return {
        "name": name,
        "path": str(path),
        "daemon": _facade.daemon_health(proot),
        "hosting": _facade.hosting_state(proot),
        # evict_spec「先清单、后活跃」两步的崩溃窗口内同名条目两侧并存
        # （读侧活跃优先、存量回填收敛），按名去重计数与 SummaryIndex 的
        # 活跃∪清单合并口径一致，避免窗口内计数虚高
        "spec_count": len(set(specs) | set(archived_specs)),
        "status_counts": status_counts,
        "task_done": grand_done,
        "task_total": grand_total,
        "problems": problems,
        "active_runs": active,
        "active_runs_by_type": active_by_type,
        # 场景计数走目录签名+短 TTL memo（item 20237ed45281，取舍登记见
        # _SCENARIO_COUNT_CACHE 处），不再每次冷算全文读盘计数
        "scenario_count": sum(_cached_scenario_count(proot, s) for s in specs),
        "updated": state_st.st_mtime if state_st else 0,
        "description": description,
        "description_en": description_en,
    }


def _spec_total_duration(entry: dict, runs: list) -> int:
    """SPEC 累计耗时（add-spec-detail-duration：列表 spec_summary / 详情 spec_detail
    共用同一口径，保证两页数值严格一致）。done/pushed 优先读 STATE.md 固化的
    total_duration（done 时刻快照，不随 run 产物清理归零）；其余状态或脏值回退
    实时求和（运行中的 SPEC 耗时应持续增长，固化值仅对终态有意义）。"""
    persisted = None
    if entry.get("status") in ("done", "pushed"):
        raw = entry.get("total_duration")
        if raw is not None:
            try:
                persisted = int(raw)
            except (TypeError, ValueError, OverflowError):
                # OverflowError：非有限浮点（STATE.md 为 YAML 方言、字段被手写成
                # .inf 时解析为 float inf），同 _judge_stat_or_none/_int_or_zero 口径。
                persisted = None
    if persisted is None:
        # 耗时 = 该 spec 全部运行记录（implementer/verifier/planner/tester 等）的
        # duration_seconds 求和；无任何运行记录时为 0。
        return sum(int(r.get("duration_seconds") or 0) for r in runs)
    return persisted


# ── 全局 impl_run_budget 缓存（add-spec-status-modal-budget D3）──────────────
# budget_effective 需读全局 config agents.impl_run_budget 做 fallback，每次
# spec_summary 调用都 resolve_config 是浪费（O(N) YAML 解析）；以 config 文件
# 签名键缓存一次解析结果，签名不变直返缓存。与 _EFFECTIVE_CONFIG_CACHE 同模式。
_GLOBAL_BUDGET_CACHE: dict = {}
_GLOBAL_BUDGET_CACHE_MAX = 64


def _cached_config_value(project_root, cache: dict, cache_max: int, parse):
    """config 读侧签名缓存公共流程单点（config 读侧各入口共用）。

    统一「（用户级 + 项目级）config.yaml 签名键 → 命中直返 → resolve_config
    → parse(cfg) → 写缓存 → 超 cache_max 清空」样板，各入口只保留自己的
    解析语义（parse 闭包）与缓存表，避免再增配置读侧时复制一半流程、漏掉
    双签名修正。parse 在 cache miss 时才调用（其内部导入不落在命中热路径）。
    """
    import core.dashboard.data as _facade
    from core.config import ConfigLoader

    proot = Path(project_root)
    # fcdd13be884c：resolve_config 是用户级 + 项目级深合并，cache_key 须并入
    # 用户级 config.yaml 签名，否则用户只改用户级 agents.impl_run_budget(_max)
    # 时缓存不失效、持续吐旧值。文件缺失时 _config_file_sig 恒返回 None，稳定。
    cache_key = (
        str(proot.resolve()),
        _facade.config_file_sig(_facade.USER_CONFIG_PATH),
        _facade.config_file_sig(proot / ".fenix" / "config.yaml"),
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    # [fenix-ignore:5a82c9ea1361] 签名变化瞬间的并发 miss 各自重复 resolve_config 结果一致，仅浪费 CPU/IO 无行为错误，与 daemon_health 免锁取舍同风格，暂不加锁
    cfg = ConfigLoader.resolve_config(proot)
    value = parse(cfg)
    if len(cache) > cache_max:
        cache.clear()
    cache[cache_key] = value
    return value


# 公开访问面（code-review item 20ad589a3bc4）：quality_gates.py 跨组引用改用
# 公开名（不跨组消费下划线私有名），与 _cached_config_value 同一函数对象单源绑定。
cached_config_value = _cached_config_value


def _resolve_global_impl_run_budget(project_root) -> int:
    """读取全局 agents.impl_run_budget 有效值，fallback DEFAULT_IMPL_RUN_BUDGET。

    结果按（用户级 + 项目级）config.yaml 签名键缓存（config 变化自动失效，
    公共流程见 _cached_config_value），与闸门口径一致：ConfigLoader.get 读
    合并配置 → 按有效上限夹紧 → fallback DEFAULT。
    """

    def _parse(cfg):
        # budget 为 pm_engine 叶子模块：函数内导入避开 pm_engine 包循环
        from core.pm_engine.budget import (
            clamp_impl_run_budget,
            DEFAULT_IMPL_RUN_BUDGET,
            resolve_impl_run_budget_max,
            IMPL_RUN_BUDGET_MAX_KEY,
            IMPL_RUN_BUDGET_MAX_DEFAULT,
        )
        from core.config import ConfigLoader

        max_value = resolve_impl_run_budget_max(
            ConfigLoader.get(cfg, IMPL_RUN_BUDGET_MAX_KEY, IMPL_RUN_BUDGET_MAX_DEFAULT)
        )
        raw = ConfigLoader.get(cfg, "agents.impl_run_budget")
        return clamp_impl_run_budget(raw, max_value) or DEFAULT_IMPL_RUN_BUDGET

    return _cached_config_value(
        project_root, _GLOBAL_BUDGET_CACHE, _GLOBAL_BUDGET_CACHE_MAX, _parse
    )


# ── per-spec 预算上限缓存（fix-dashboard-read-path-performance D1）───────────
# _impl_budget_max 每 spec_summary 调用都 resolve_config（O(YAML) × N spec，
# 实测冷重建 5.6s/220 spec），以（用户级 + 项目级）config.yaml 签名键缓存一次
# 解析结果。
# 与 _GLOBAL_BUDGET_CACHE/_EFFECTIVE_CONFIG_CACHE 同模式；.fenix/config.yaml
# 已入 _spec_dep_sigs，config 变化会触发摘要重算并自然刷新本缓存。
_IMPL_BUDGET_MAX_CACHE: dict = {}
_IMPL_BUDGET_MAX_CACHE_MAX = 64


def _impl_budget_max(project_root) -> int:
    """读取有效预算上限 ``agents.impl_run_budget_max``（缺省 100）。

    供 spec_summary 夹紧 override 与 API 校验共用（与闸门 ImplBudget._impl_budget_max
    同源：同一 resolve_impl_run_budget_max 纯函数 + 同一配置键）。
    结果按（用户级 + 项目级）config.yaml 签名缓存（配置变化自动失效，公共流程
    见 _cached_config_value），避免每 spec 重复 resolve_config
    （fix-dashboard-read-path-performance：读路径冷重建最大单项成本）。
    """

    def _parse(cfg):
        # budget 为 pm_engine 叶子模块：函数内导入避开 pm_engine 包循环
        from core.pm_engine.budget import (
            resolve_impl_run_budget_max,
            IMPL_RUN_BUDGET_MAX_KEY,
            IMPL_RUN_BUDGET_MAX_DEFAULT,
        )
        from core.config import ConfigLoader

        raw = ConfigLoader.get(cfg, IMPL_RUN_BUDGET_MAX_KEY, IMPL_RUN_BUDGET_MAX_DEFAULT)
        return resolve_impl_run_budget_max(raw)

    return _cached_config_value(
        project_root, _IMPL_BUDGET_MAX_CACHE, _IMPL_BUDGET_MAX_CACHE_MAX, _parse
    )


def normalize_depends_on(raw) -> str | None:
    """规范化 depends_on 取值（add-spec-manual-activation D12）。

    公开接口（code-review item b4b0573cd357）：bin/fenix_process.py 等 TUI
    脚本只依赖本公开名；旧私有名经函数体后的别名保持兼容。

    depends_on **未**登记在 `StateParser._parse_content` 的 null→None 归一化
    键表里，而 serialize 对空值恒写 ``- depends_on: null``——STATE.md 里
    无依赖 SPEC 的该字段解析回来后是**字面量字符串 "null"**（本仓库实测
    227/244 条）而非 None。若原样透出，前端裸真值判定会让所有无依赖 SPEC
    被误标「前置依赖」。取值口径与调度器 `_dependencies_satisfied` 的
    ``deps == "null"`` 守卫对齐：
    - 缺失 / None / 空串 / 全空白 / 字面量 "null"（大小写不敏感）→ None
    - 其余 → ``str(raw).strip()`` 原样返回（逗号分隔直接透传）
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.lower() == "null":
        return None
    return text


# 兼容别名：旧私有名继续可用（tests/test_dashboard_data.py 等既有调用方零改动）
_normalize_depends_on = normalize_depends_on


# ── blocked SPEC 处置相位判定（add-blocked-repairing-display 1.1）────────────

# 在飞处置 run 的 agent 归属集合：RUN_ID_AGENT_PREFIXES（run_files 唯一真源表）
# 按 admin-/arbiter- 前缀过滤派生——不手写前缀→归属副本。get_runs 条目的
# agent_type 即经该表推断，本集合与其口径同源。
_BLOCKED_DISPOSITION_AGENT_TYPES = frozenset(
    agent for prefix, agent in RUN_ID_AGENT_PREFIXES if prefix in ("admin-", "arbiter-")
)
if _BLOCKED_DISPOSITION_AGENT_TYPES != frozenset({"administrator", "arbiter"}):
    # 真源表改名/删条目时启动即报错，而非相位判定静默退化为恒 None（仿同表
    # 加载期顺序自检纪律）
    raise RuntimeError(
        "RUN_ID_AGENT_PREFIXES 丢失 admin-/arbiter- 条目：blocked 处置相位"
        "在飞 run 判定失去真源依据（add-blocked-repairing-display）"
    )


def _blocked_persistent_snapshot(project_root) -> dict:
    """链状态 + 告警挂起件的每轮单次读取快照（d44d4317c45c）。

    SummaryIndex 重建期对每个 blocked spec 的相位判定原本各自独立全量读链
    状态与 admin_alerts.json：批量冻结事件使 N 个 spec 同时 blocked 即退化为
    O(N) 次重复文件读，且全部发生在项目槽锁临界区内，拉长 /api/specs 与
    watcher 共用锁的互斥窗口。本函数把三处读取（ChainQuotaStore.stale_in_
    flight / load_chain_state / AdminStore.read_all）收拢为每轮一次，经
    spec_summary 逐 spec 透传消费——与 state_entries / archive_dirs 同透传
    模式（索引路径每轮构建一次透传、非索引路径缺省自读，行为不变）。读取
    层 fail-open 语义不变：读层缺失/损坏自身回空；未预期异常由重建侧构建
    点兜底后回退逐 spec 自读路径（判定行为与原先一致），本函数不吞异常。

    返回 dict，键 stale_ids / in_flight / admin_records 与
    _blocked_phase_from_persistent_state 的三个读取位一一对应。
    """
    from core.pm_engine.escalation_chain import ChainQuotaStore, load_chain_state
    from core.admin_store import AdminStore

    return {
        "stale_ids": {
            str(x.get("chain_id") or "")
            for x in ChainQuotaStore(project_root).stale_in_flight()
        },
        "in_flight": load_chain_state(project_root)["in_flight"],
        "admin_records": AdminStore(project_root).read_all(),
    }


def _blocked_disposition_phase(
    project_root, spec_name: str, runs, snapshot: "dict | None" = None,
) -> "str | None":
    """blocked SPEC 处置相位单点判定（add-blocked-repairing-display 1.1）。

    取值 ``repairing`` / ``queued`` / None（口径 = capability spec
    blocked-disposition-display，与既有 frozen 字段同模式：后端单点判定，
    前端只消费不重复判定）：

    - repairing：在飞处置 agent——``admin-``/``arbiter-`` 前缀 run 非终态非
      stale（复用 get_runs 既有元数据 memo，清单路径增量成本近似零），或链
      状态文件 in_flight 区 admin/arbiter 相、未超 stale 超时口径（与
      reap_stale_inflight 同源 stale_in_flight started_at 判据）的条目指向
      该 spec；
    - queued：无在飞处置 run，但自愈队列挂起待处置件——admin_alerts.json 该
      spec 的 pending disposition（经 merge_dispositions_by_run 归并单点：
      有唤起标记而无 final、待看护重派）或链 in_flight 区 deferred 让行条目
      （deferred 与在办件同受 stale_in_flight 超时 reap 约束，同样排除残留）。
      链派发队列是进程内 queue.Queue 无持久落盘，MUST NOT 作为判定源；
    - None：以上皆无（人工升级件、冻结转人工等待面）——升级 kind 告警是
      「等人」信号，MUST NOT 计入 queued（否则掩护真正需人工介入的件）。

    fail-open：告警/链文件缺失、损坏（读层自身回空）乃至任何未预期异常一律
    降级（在飞 run 证据仍可用时按其判定，否则 None），绝不沿 /api/specs
    链路抛 500。纯显示层判定：对 STATE.md、调度、筛选与计数零写入零影响。

    snapshot: 调用方预读的链状态+告警快照（_blocked_persistent_snapshot 产物，
        d44d4317c45c）——索引重建路径每轮读取一次后逐 blocked spec 透传，
        消除槽锁临界区内 per-spec 重复 IO；缺省 None 时
        _blocked_phase_from_persistent_state 自行读取（详情页等非索引路径，
        行为不变）。
    """
    # ① 在飞处置 run（runs 由调用方传入——spec_summary/spec_detail 已算好）
    terminal = frozenset(RUN_TERMINAL_STATUS_MAP.values()) | {"stale"}
    for run in runs or []:
        if (
            isinstance(run, dict)
            and run.get("agent_type") in _BLOCKED_DISPOSITION_AGENT_TYPES
            and run.get("status") not in terminal
        ):
            return "repairing"
    # ② 链在办 / ③ 挂起待处置（读层缺失/损坏自身回空骨架/空表，外层再兜
    # 未预期异常——双层 fail-open）
    try:
        return _blocked_phase_from_persistent_state(
            project_root, spec_name, snapshot=snapshot
        )
    except Exception:
        logger.warning(
            "blocked 处置相位判定数据源读取异常（fail-open 降级 null）: spec=%s",
            spec_name,
            exc_info=True,
        )
        return None


def _blocked_phase_from_persistent_state(
    project_root, spec_name, snapshot: "dict | None" = None,
) -> "str | None":
    """相位判定的持久载体半边：链在办/让行条目 + 告警挂起件。

    仅 blocked spec 进入本路径（spec_summary/spec_detail 调用点守卫），
    其余状态零读放大。

    snapshot: 调用方预读的链状态+告警快照（_blocked_persistent_snapshot 产物，
        d44d4317c45c，透传模式对齐 state_entries/archive_dirs 先例）；缺省
        None 时自行读取——三个读取位与快照键一一对应，非索引路径行为不变。
    """
    import core.dashboard.data as _facade
    from core.pm_engine.escalation_chain import (
        ChainQuotaStore,
        entry_phase,
        load_chain_state,
    )
    from core.admin_store import AdminStore

    if snapshot is None:
        # 链在办/让行条目（load_chain_state fail-open：缺失/损坏/版本不识别回空
        # 骨架）。stale 残留排除复用 ChainQuotaStore.stale_in_flight 公开判定——
        # 与 admin_monitor 兜底看护 _reap_chain_inflight 消费同一函数，started_at
        # 判据天然同源（缺 started_at/不可解析视为残留一并排除）。
        stale_ids = {
            str(x.get("chain_id") or "")
            for x in ChainQuotaStore(project_root).stale_in_flight()
        }
        in_flight = load_chain_state(project_root)["in_flight"]
        admin_records = AdminStore(project_root).read_all()
    else:
        # 索引路径：消费调用方每轮单次读取的共享快照（键与上方三个读取位
        # 一一对应），零重复文件读。
        stale_ids = snapshot["stale_ids"]
        in_flight = snapshot["in_flight"]
        admin_records = snapshot["admin_records"]
    active = queued = False
    for x in in_flight:
        if x.get("spec") != spec_name or str(x.get("chain_id") or "") in stale_ids:
            continue
        phase = entry_phase(x)
        if phase in ("admin", "arbiter"):
            active = True
        elif phase == "deferred":
            queued = True
    if active:
        return "repairing"
    if queued:
        return "queued"
    # admin_alerts.json 挂起待处置件（AdminStore 读层缺失/损坏返回 []；归并
    # 单点与处置链视图同源——pending 让位于非 pending，同 run 有 final 即不再
    # 计挂起）。spec 先过滤后归并（与 timeline._admin_events_for_spec 同序）。
    records = [
        r for r in admin_records if r.get("spec") == spec_name
    ]
    best_by_run = _facade.merge_dispositions_by_run(records)
    if any(is_pending for is_pending, _rec in best_by_run.values()):
        return "queued"
    return None


# 门禁 total 缺省值（code-review item 601bafb84a2c）：门禁不可见时 progress_phase
# 收尾窗口判定与 gates_total 展示字段两处引用同一常量，门禁数量契约变化单点改。
_DEFAULT_GATES_TOTAL = 6


def _common_spec_view_fields(
    project_root, spec_name: str, entry: dict, *, runs: list, vp: dict, title,
    title_en=None, blocked_snapshot=None,
) -> dict:
    """spec_summary（列表摘要）与 spec_detail（详情）共享字段的单点构造
    （code-review item 31f83446ae2a）。

    只收敛两处逐字段核对完全同口径的字段，列表/详情各自只追加特有字段；
    新增共享字段时在此单点添加，不再双写。字段级口径：

    - title / title_en 由调用方传入后透传（两处读取口径不同：列表索引路径带
      archive_dirs 预扫映射查表，详情非索引路径走 resolve_spec_dir 归档回退；
      add-locale-driven-artifacts-and-titles 3.2 起两字段同批读出）；
    - locale 在本单点内直读（add-spec-level-locale-override 2.2，与 mode 同
      read_spec_mode/read_spec_locale 同路径口径，列表与详情零双写）；
    - runs / vp 为各自函数已解析的 run 清单与验证进度，blocked_phase/
      generation/total_duration 消费与调用方其余字段同源的实例（不重复解析）；
    - blocked_snapshot 仅列表索引路径透传（d44d4317c45c 预读快照）；详情
      缺省 None，与原先省略该参的调用逐字等价（snapshot 形参缺省即 None）。
    """
    import core.dashboard.data as _facade
    from core.spec_mode import read_spec_mode, read_spec_locale

    return {
        "name": spec_name,
        "status": entry.get("status"),
        # add-blocked-repairing-display 1.1：blocked SPEC 处置相位（repairing/
        # queued/null）。后端单点判定（与 frozen 同模式，前端只消费不重复判定）；
        # 仅 blocked 态进入告警/链文件判定路径，其余状态恒 None。显示层 only：
        # 对状态机/调度/筛选/计数零影响（真实状态恒 blocked）。
        "blocked_phase": (
            _blocked_disposition_phase(
                project_root, spec_name, runs, snapshot=blocked_snapshot
            )
            if entry.get("status") == "blocked"
            else None
        ),
        # add-spec-chinese-title D4：主标题透传（string 或 null；读侧容错
        # 不做长度校验，前端缺失不渲染副标题行）
        "title": title,
        # add-locale-driven-artifacts-and-titles 3.2：英文标题透传（string 或
        # null，键不缺位；读侧容错，前端按界面语言选择并回退）
        "title_en": title_en,
        # add-fast-track-mode（task 7.1）：执行模式（读 .spec.yaml，缺省 full）
        "mode": read_spec_mode(project_root, spec_name),
        # add-spec-level-locale-override 2.2：SPEC 级产物语言透传（string 或
        # null，键不缺位；取 .spec.yaml 可选 locale 字段，缺失/非法为 null，
        # None 原样透传不转缺省——回退链是 core.i18n.spec_locale 的职责，
        # 展示层不重复判定）。与 mode 同路径读取（活跃目录直读，签名缓存），
        # 前端只透传类型不加展示元素（design D5）。
        "locale": read_spec_locale(project_root, spec_name),
        "priority": entry.get("priority"),
        "created": entry.get("created"),
        "updated": entry.get("updated"),
        "error": entry.get("error"),
        # 取消保持态（add-cancelled-spec-resume-action D4）：归一化布尔——
        # _cancelled_hold 已登记进 state.py parse_state 归一化表（与 frozen
        # 同口径），文本 False 不再以真值字符串漏出；此处不写
        # bool(entry.get(...))，保持防回归口径。
        "cancelled_hold": normalize_bool_flag(entry.get("_cancelled_hold")),
        # add-spec-manual-activation D12：depends_on 规范化值（「前置依赖」
        # tag 的数据源）。MUST NOT 直接透传 entry.get("depends_on")——该字段未
        # 登记在 StateParser._parse_content 的 null→None 归一化键表，serialize 对
        # 空值恒写 `depends_on: null`，透传会让无依赖 SPEC 拿到字面量
        # "null" 而被误标（见 normalize_depends_on docstring）。
        "depends_on": normalize_depends_on(entry.get("depends_on")),
        # verification-phase-progress：出题进度（生成阶段 verify_total=0 时有值）
        "generation": _facade.spec_generation_progress(project_root, spec_name, entry, vp=vp),
        # add-spec-detail-duration：耗时（runs 已含归档，见 _spec_total_duration；
        # 列表页「耗时」列与详情页「耗时」同源同口径）
        "total_duration": _spec_total_duration(entry, runs),
    }


def spec_summary(
    project_root, spec_name: str, entry: dict, runs_files: list | None = None,
    state_entries: dict | None = None, archived_entries: dict | None = None,
    archive_dirs: dict | None = None, blocked_snapshot: "dict | None" = None,
) -> dict:
    """单个 SPEC 的摘要（/api/specs 列表项）。

    runs_files: 调用方预扫描的本 spec run 产物路径集（SummaryIndex 每轮经
        _runs_by_spec_sigs 预扫一次后传入）；提供时 get_runs/任务进度/存活
        心跳全部复用该文件集，不再各自 glob 整个 runs 目录（D2：目录 glob
        次数为常数）。缺省 None 时内部自行 glob（详情页等非索引路径）。
    state_entries / archived_entries: 调用方已解析的活跃 STATE.md / 归档清单
        快照（与 project_summary(specs=...) 同模式），仅供 is_spec_archived
        判定复用——SummaryIndex 重建链逐 spec 透传，避免对每个已归档 spec
        全量重解析双 STATE 文件（code-review item c5e751f5a595）。缺省 None
        时 is_spec_archived 内部自行解析，行为与原先一致。
    archive_dirs: 调用方预建的归档 spec 名→目录映射（add-spec-chinese-title
        D3，archive_dir_map 每轮单次扫描产物），仅供归档条目 title 读取查表
        ——MUST NOT per-spec 逐个归档解析。缺省 None 时 title 读取内部走
        resolve_spec_dir（详情页等非索引路径，行为不变）。
    blocked_snapshot: 调用方预读的链状态+告警挂起件快照（d44d4317c45c，
        _blocked_persistent_snapshot 每轮单次读取产物），仅供 blocked 相位
        判定复用——SummaryIndex 重建链逐 spec 透传，避免对每个 blocked spec
        重复全量读链状态与 admin_alerts.json（槽锁临界区内 O(N) 放大）。
        缺省 None 时判定路径内部自行读取，行为与原先一致。
    """
    # 入口单点归一（code-review item c028b72cc8ef）：SummaryIndex 调用链本就
    # 保证 entry 非 None（entry = entry or {}），此处兜底同款归一，函数内
    # 裸取与散落的 `if entry else` 守卫口径统一（守卫已按恒取前支化简，
    # None entry 不再有 AttributeError 分叉）。
    entry = entry or {}
    import core.dashboard.data as _facade

    done, total = _facade.task_progress(
        project_root, spec_name, entry.get("status", ""), files=runs_files
    )
    vp = _facade.parse_verify_progress(project_root, spec_name)
    # 含归档：run 产物被清理后列表页耗时统计不缩水
    runs = _facade.get_runs(project_root, spec_name, include_archive=True, files=runs_files)
    # add-quality-gates-visibility：质量门禁读侧合成（fail-open，详情页同源；
    # D8：经门面解析供测试打桩）
    gates = _facade.parse_quality_gates(project_root, spec_name, entry=entry, runs=runs)
    # ocr 车道在飞（gates 阶段第二支判据）
    lane_running = any(
        isinstance(it, dict) and it.get("id") == "code-review" and it.get("status") == "running"
        for it in gates.get("items", [])
    )
    # add-task-progress-verify-phase + add-quality-gates-visibility 修订：阶段
    # 判定单点在后端（前端只消费不重复判定）。窗口两支——
    #   ① implementing ∧ 任务全勾 ∧ 门禁可见 ∧ 未全了结 → gates（收尾门禁进行中）
    #   ② testing ∧ ocr 车道 running → gates（并行审查进行中，优先于 verify）
    # 其余一切状态按 impl；fast-track 瞬时连转不停留 testing，天然恒 impl。
    if entry.get("status") == "testing":
        phase = "gates" if lane_running else "verify"
    elif (
        entry.get("status") == "implementing"
        and total > 0
        and done == total
        and gates.get("exists")
        and gates.get("done", 0) < gates.get("total", _DEFAULT_GATES_TOTAL)
    ):
        phase = "gates"
    else:
        phase = "impl"
    # add-spec-chinese-title D2/D4：双语标题（display name，纯展示；英文名 =
    # id 的一切寻址与匹配不变，仅名称搜索这一处消费）。活跃条目直读活跃目录
    # .spec.yaml（stat + 签名缓存命中零 glob）；已归档条目经调用方单次扫描
    # 映射查表（archive_dirs），非索引路径缺省走 resolve_spec_dir 回退。
    # add-locale-driven-artifacts-and-titles 3.2：title / title_en 同批读出。
    titles = _facade.read_spec_titles(project_root, spec_name, archive_dirs=archive_dirs)
    title, title_en = titles["title"], titles["title_en"]
    # add-spec-status-modal-budget D3：per-spec 预算字段
    # 三字段读取与预算闸门同源（clamp_impl_run_budget 单点），前端不重复实现解析。
    # open-impl-budget-ceiling：夹紧上限改由可配置键解析，前端界面范围与此同源。
    from core.pm_engine.budget import (
        clamp_impl_run_budget,
        IMPL_RUN_BUDGET_OVERRIDE_FIELD,
        DEFAULT_IMPL_RUN_BUDGET,
    )

    budget_max = _impl_budget_max(project_root)
    budget_override_raw = entry.get(IMPL_RUN_BUDGET_OVERRIDE_FIELD)
    budget_override = clamp_impl_run_budget(budget_override_raw, budget_max)
    # 容错读复用同文件单点 _int_or_zero（code-review item 15d0082f5c0f）：
    # STATE.md 为 YAML 方言、字段被手写成 .inf 时 int() 抛 OverflowError，
    # 仅捕 (TypeError, ValueError) 会沿 /api/specs 调用链穿透 500。
    budget_used = _int_or_zero(entry.get("_impl_run_budget_used"))
    if budget_override is not None:
        budget_effective = budget_override
    else:
        budget_effective = _resolve_global_impl_run_budget(project_root)
    return {
        # 列表/详情共享字段（name/status/blocked_phase/title/mode/locale/
        # priority/created/updated/error/cancelled_hold/depends_on/generation/
        # total_duration）单点构造（code-review item 31f83446ae2a），见
        # _common_spec_view_fields；此处只追加列表特有字段。
        **_common_spec_view_fields(
            project_root, spec_name, entry,
            runs=runs, vp=vp, title=title, title_en=title_en,
            blocked_snapshot=blocked_snapshot,
        ),
        # 快照透传（c5e751f5a595）：SummaryIndex 调用链复用本轮已解析的活跃/
        # 清单快照，非索引路径（缺省 None）内部自解析，行为不变。
        "archived": _facade.is_spec_archived(
            project_root, spec_name,
            state_entries=state_entries, archived_entries=archived_entries,
        ),
        # add-archive-state-migration D4：迁出溯源字段透传（清单条目自带，
        # 活跃条目无该键 → None）。条目来自合并快照（SummaryIndex 活跃 ∪ 清单），
        # 迁出条目的字段即清单小节原值。
        "archived_at": entry.get("archived_at"),
        "archived_by": entry.get("archived_by"),
        # add-spec-review-gate D10：评审 run 引用（reviewing 态必有值，
        # 前端据此展示在飞评审 run_id）
        "reviewer_run": entry.get("reviewer_run"),
        # add-spec-scheduling-controls D6：定时拾取（start_after）与定时解冻
        # （frozen_until）规范值（ISO8601 UTC 或 null），前端列表据此渲染
        # 定时 Tag/倒计时与冻结模式。
        "start_after": _facade.get_spec_start_after(entry),
        "frozen_until": _facade.get_frozen_until(entry),
        # 冻结态（结构化字段优先，回退文本前缀）：前端据此渲染解冻入口。
        # 自动冻结（内容完整性闸门 / 预算闸门 / env 阻塞）只认文本会漏判。
        "frozen": _facade.is_spec_frozen(entry),
        # add-task-progress-verify-phase + add-quality-gates-visibility：阶段
        # 判定单点在后端（见上方窗口两支注释），前端只消费该字段不重复判定。
        "progress_phase": phase,
        "verify_current": vp.get("current", ""),
        # add-quality-gates-visibility：门禁完成度与当前进展文案（列表 gates
        # 阶段渲染数据源；门禁不可见时 done=0/total=6/current 空串）
        "gates_done": gates.get("done", 0),
        "gates_total": gates.get("total", _DEFAULT_GATES_TOTAL),
        "gates_current": gates.get("current", ""),
        "task_done": done,
        "task_total": total,
        # run 层实时进度（fix-implementer-task-progress D3）：tasks.md 快照失效
        # （subject 无编号 / agent 不勾 tasks.md）时仍能看到 run 推进。
        "run_progress": _facade.run_task_progress(project_root, spec_name, files=runs_files),
        # 存活心跳（2026-09-15 原地补充）：run_progress 依赖 TaskCreate/TaskUpdate，
        # 该工具族虽经 CLAUDE_CODE_ENABLE_TODO_TOOLS=1 恢复，实现期间 agent 未必
        # 立刻建 Task、历史 run 也可能无事件。run_activity 以「产物是否
        # 仍在写」提供不依赖任务工具的存活线索，前端据此在进度单元显示「进行中」。
        "run_activity": _facade.run_activity(project_root, spec_name, files=runs_files),
        "verify_done": vp.get("done", 0),
        "verify_total": vp.get("total", 0),
        "verify_error": vp.get("error"),
        "scenario_count": _facade.count_scenarios(project_root, spec_name),
        "latest_run": runs[0]["run_id"] if runs else None,
        "latest_run_status": runs[0]["status"] if runs else None,
        # add-spec-status-modal-budget D3：per-spec 预算覆盖三字段
        # （used 容错读；override 非法视为 null；effective 与闸门同源解析）
        "budget_used": budget_used,
        "budget_override": budget_override,
        "budget_effective": budget_effective,
        # open-impl-budget-ceiling：有效上限（前端覆盖输入框 max 与此同源）
        "budget_max": budget_max,
        # evo-infra-failure-budget-exempt R3：infra 与 product 失败构成分离——
        # _verify_infra_rounds 为本轮验证周期 infra 轮次（纯观测，不参与
        # MAX_VERIFY_FAIL_ROUNDS 冻结；验证 PASS 归零）；_infra_failure_count
        # 为生命周期累计观测值（不归零，同 _budget_exempt_runs 范式）。
        "verify_infra_rounds": _int_or_zero(entry.get("_verify_infra_rounds")),
        "infra_failure_count": _int_or_zero(entry.get("_infra_failure_count")),
        # add-verify-lane-throughput 3.3：judge 治理读侧观测（design 决策 5）——
        # fast-track 复用命中与真实派发的生命周期累计，fast-track 命中率 =
        # hits / (hits + dispatches) 由消费方计算；历史 spec 无记录 → None
        # （缺失容错，与 0 区分「未启用期」）。
        "judge_fasttrack_hits": _judge_stat_or_none(entry.get("_judge_fasttrack_hits")),
        "judge_real_dispatches": _judge_stat_or_none(entry.get("_judge_real_dispatches")),
    }


# ── spec 摘要索引（dashboard-spec-summary-index D1） ─────────────


def _judge_stat_or_none(value):
    """judge 治理统计字段容错读（add-verify-lane-throughput 3.3）。

    合法整数（含数字串）→ int；缺失/None/非法 → None（fail-open，历史
    spec 无该字段时读侧不炸、不为 0）。
    """
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError：非有限浮点（int(float('inf'))）。STATE.md 为 YAML 方言，
        # 字段被写成 .inf 时解析为 float inf，与 code_review._line_key 同口径。
        return None


def _stat_sig(path: Path):
    """文件签名 (mtime_ns, size)；缺失/不可 stat 返回 None。"""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _dir_stat_sig(path: Path):
    """目录失效签名 (mtime_ns, size, nlink)；缺失/不可 stat 返回 None。

    与 spec_docs._stat_sig 同款三元口径（不跨组引用下划线私有名，本地同形
    复制）：nlink 覆盖「直接子项增删 + mtime/size 同刻碰撞」的二元盲区——
    Linux 目录时间戳为 jiffy 级粗时钟，活跃 spec 目录在两次摘要重建之间的
    同刻子项增删（归档搬动/重建等）下 (mtime_ns, size) 可能双双不翻，二元
    签名不翻即陈旧摘要持续到下一次变化；子目录增删必变 nlink（目录 nlink
    = 2 + 直接子目录数，stat 免费拿到），与 spec_docs 归档根已论证的碰撞
    防护对齐（code-review item e062af452e61）。仅供目录条目使用；文件条目
    无子项语义，仍走二元 _stat_sig（nlink 对普通文件是无效位）。
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_nlink)


# 归档清单缺失空态的稳定哨兵（code-review item 03cbe54d9d34）：文件不存在
# 是稳定且语义明确的空态（parse_archived_state 以「缺失 = 空」为常态分支），
# 用固定哨兵参与 combine 聚合——与 data_signature 的缺失源哨兵同款纪律
# （出现/消失即翻签名）；哨兵为 str 形态，与 (mtime_ns, size) 元组的 repr
# 不会碰撞。仅真 stat 失败（非 ENOENT 的 OSError）才返回 None 保持降级。
_ARCH_SIG_MISSING = "missing"


def _arch_manifest_sig(path: Path):
    """归档清单签名：缺失（ENOENT，稳定空态）返回哨兵参与聚合；真 stat
    失败（PermissionError 等非 ENOENT 的 OSError，暂时不可得）返回 None
    保持保守降级。"""
    try:
        st = path.stat()
    except FileNotFoundError:
        return _ARCH_SIG_MISSING
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _runs_by_spec_sigs(proot: Path) -> dict:
    """扫描 .fenix/runs（含 archive）一次，按 spec 分组各 run 文件签名。

    返回 {spec_name: {run_path_str: (mtime_ns, size)}}。全目录只 glob 一次，
    避免每 spec 各自 glob 的 O(N²) 放大（add-dashboard-incremental-data D1）。
    """
    from core.agent_runner.run_files import run_spec_part

    runs_dir = proot / ".fenix" / "runs"
    # is_dir() 仅吞 ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、
    # 挂载抖动）会直接上抛 OSError——get_runs 入口同款缺口（item
    # 7872b23e2dcb 先例）：探测失败沿 spec_summary / SummaryIndex 链穿透成
    # /api/specs 500。按「目录缺失」落空签名返回，与下方 glob 容错同口径
    # 保持读侧 fail-open。（code-review item 6395deb33daa）
    try:
        if not runs_dir.is_dir():
            return {}
    except OSError:
        return {}
    out: dict = {}
    try:
        paths = list(runs_dir.glob("*.jsonl"))
    except OSError:
        return out
    # archive 目录探测与 glob 单独容错（code-review item 1099eaeec4cf、
    # 6395deb33daa）：主目录 glob 已成功时，archive 探测/glob 抛 OSError 不再
    # 整批丢弃已收集的主 runs 签名（否则下游把所有 run 判为消失 → 摘要全量
    # 失效、短暂显示零活跃 run），降级为仅缺归档侧签名继续分组。
    arc = runs_dir / "archive"
    try:
        if arc.is_dir():
            paths.extend(arc.glob("*.jsonl"))
    except OSError:
        pass
    for p in paths:
        # dsh 原始事件 dump 旁路（<run_id>.dsh-events.jsonl）非 run 产物，不入
        # spec 分组（与 get_runs 读侧排除同口径，code-review item c8be48d57864）。
        if p.stem.endswith(".dsh-events"):
            continue
        sig = _stat_sig(p)
        if sig is None:
            continue
        spec_part = run_spec_part(p.stem)
        if not spec_part:
            continue
        out.setdefault(spec_part, {})[str(p)] = sig
    return out


# 公开访问面（code-review item c0c4df6ac475）：project_routes.py 跨组引用改用
# 公开名（不跨组消费下划线私有名），与 _runs_by_spec_sigs 同一函数对象单源绑定。
runs_by_spec_sigs = _runs_by_spec_sigs


# ── 2.1a：STATE 条目指纹（fix-dashboard-read-path-performance D1） ──────────
# spec_summary 输出大量直接由 STATE 条目字段决定（status/priority/created/
# updated/error/reviewer_run/start_after/frozen_until/frozen/预算覆盖/_ 前缀
# 计数，以及经 status 派生的 progress_phase/出题进度/任务进度）。只比依赖文件
# 签名会让「条目字段变化但依赖文件未变」的 spec 永远返回陈旧摘要（spec 被预算/
# env 闸门置 blocked、或自动冻结时，tasks.md/.spec.yaml/specs/run 产物均未变；
# 现状由 state_changed → idx={} 全量重建掩盖）。宁多勿漏：与 spec_summary
# 实际读 entry 的字段一一对应。
_ENTRY_SIG_KEYS = (
    "status",
    # code-review item 88dfea51db70：branch 经 parse_quality_gates →
    # _code_review_status → _load_lane_product → current_lane_fingerprint
    # 读侧消费（ocr 车道产物可采信性按 branch 比对），仅 branch 变化时也须失效
    "branch",
    "priority",
    "created",
    "updated",
    "error",
    "reviewer_run",
    "start_after",
    "frozen_until",
    "frozen",
    # add-cancelled-spec-resume-action 2.4：摘要新增读取取消保持字段，
    # 缓存指纹白名单同步登记（宁多勿漏契约：仅保持标记变化时也要失效缓存）
    "_cancelled_hold",
    "depends_on",
    IMPL_RUN_BUDGET_OVERRIDE_FIELD,
    "_impl_run_budget_used",
    "_verify_infra_rounds",
    "_infra_failure_count",
    # add-verify-lane-throughput 3.3：judge 治理观测字段（spec_summary 读侧），
    # fast-track 命中不产生签名集内任何文件变化，须靠字段指纹失效缓存
    "_judge_fasttrack_hits",
    "_judge_real_dispatches",
    # done/pushed 态经 _spec_total_duration 读取的固化耗时（state_machine
    # done→done 幂等覆盖时会重算），与迁出溯源透传字段 archived_at/archived_by
    # （evict_spec 写入清单条目）：仅这些字段变化时也须失效缓存
    "total_duration",
    "archived_at",
    "archived_by",
    # 已知盲区：current_lane_fingerprint 的 head_commit/merge_base 随分支尖端
    # 移动（commit/push/merge-back）变化，不经条目字段触发；由其短 TTL memo
    # 兜底，纳入 __entry__ 指纹成本高，暂不处理
)


def _entry_fingerprint(entry: dict) -> str:
    """把 spec 的 STATE 条目关键字段序列化为稳定指纹（并入 _spec_dep_sigs）。

    仅收集 _ENTRY_SIG_KEYS 白名单字段（非整个 entry：_tokens_in 等高频变化但
    不影响 spec_summary 输出的字段不参与，避免无谓重算）。None 与缺失同义；
    值统一经 json.dumps(default=str) 归一，保证跨类型稳定比较。
    """
    if not entry:
        return ""
    return json.dumps(
        {k: entry.get(k) for k in _ENTRY_SIG_KEYS},
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )


# 归档副本树签名 memo（code-review item 67356f2fde4f）：_spec_dep_sigs 对
# 活跃目录缺失的 spec（即全部已归档 spec）逐请求深扫归档树，随归档规模线性
# 放大 /api/specs（约 2s 轮询）的每请求成本。失效语义与 spec_docs 归档清单
# memo 同款：键 = arc_dir 自身 (mtime_ns, size, nlink)（子项增删必翻
# mtime/nlink）+ 短 TTL 兜底深层原地改写（归档树一次写入不可变的前提下仅剩
# 理论角）。命中路径每 spec 只剩一次根目录 stat。键以归档 spec 目录数为界
# （与归档量同阶，条目为定长元组，内存 MB 级），超限整体清空重建。
_ARCHIVE_TREE_TTL = 5.0  # 秒；与 daemon_health/hosting_state 同窗口
_ARCHIVE_TREE_CACHE: dict = {}  # arc_dir 路径串 -> (目录签名, tree_sigs 元组, 构建时刻 monotonic)
_ARCHIVE_TREE_LOCK = threading.Lock()


def _arch_tree_sigs(arc_dir: Path) -> tuple:
    """归档副本树签名集（目录签名粗判 + TTL memo，避免逐请求全树深扫）。

    返回元组为共享缓存对象，调用方只读遍历、不得修改（与
    spec_docs._archive_dir_entries 同约定）。根目录 stat 失败（竞态消失等）
    不读写缓存，本调用退化为现扫，与无缓存行为一致。
    """
    key = str(arc_dir)
    now = time.monotonic()
    try:
        st = arc_dir.stat()
        dir_sig = (st.st_mtime_ns, st.st_size, st.st_nlink)
    except OSError:
        dir_sig = None
    if dir_sig is not None:
        with _ARCHIVE_TREE_LOCK:
            hit = _ARCHIVE_TREE_CACHE.get(key)
            if (
                hit is not None
                and hit[0] == dir_sig
                and now - hit[2] < _ARCHIVE_TREE_TTL
            ):
                return hit[1]
    # 延迟导入（summary ↔ signature 互引，与 invalidation_signature 同款）
    from .signature import tree_sigs

    out = tree_sigs(arc_dir)
    if dir_sig is not None:
        with _ARCHIVE_TREE_LOCK:
            if len(_ARCHIVE_TREE_CACHE) > 4096:
                _ARCHIVE_TREE_CACHE.clear()
            _ARCHIVE_TREE_CACHE[key] = (dir_sig, out, now)
    return out


def _spec_dep_sigs(proot: Path, spec_name: str, entry: dict, runs_sigs: dict) -> dict:
    """单个 spec 摘要的依赖签名集合（对齐 spec_summary 实际读路径）。

    覆盖 tasks.md（implementing 时含实现 worktree 副本）/ specs/ 目录整体 /
    .spec.yaml / verification-report.md / verify-progress 相关文件 /
    该 spec 的 run 产物（由调用方预扫描 runs_sigs 传入）以及 STATE 条目指纹
    （2.1a：条目字段变化但依赖文件未变时也必须失效）。宁多勿漏：把 specs/
    目录整体入签名，依赖文件集合单向全覆盖。
    """
    sigs: dict = {}
    # 防穿越（code-review item 7f2962b002b8）：spec_name 来自可手工编辑的
    # STATE.md 小节名，拼进 spec/changes/<spec_name>、.fenix/verify-progress/
    # <spec_name> 等路径做 stat/rglob 前先过 kebab-case 白名单——含 ``..``/
    # 路径分隔符（或绝对路径）的小节名会使拼接落到项目目录之外。非法名只返回
    # 条目指纹（与读侧 resolve_spec_dir / parse_quality_gates / 写侧
    # validated_spec_name 同源防线的 fail-open 形态一致，不抛异常）。
    import core.dashboard.data as _facade

    if _facade.validated_spec_name(spec_name) is None:
        return {"__entry__": _entry_fingerprint(entry)}
    changes = proot / "spec" / "changes" / spec_name

    def add(p: Path):
        sig = _stat_sig(p)
        if sig is not None:
            sigs[str(p)] = sig

    def add_dir(p: Path):
        # 目录条目走带 nlink 的三元签名（口径对齐 spec_docs._stat_sig，见
        # _dir_stat_sig docstring）；文件条目仍走上方二元 add，其余调用点
        # 行为不变。
        sig = _dir_stat_sig(p)
        if sig is not None:
            sigs[str(p)] = sig

    # add-archive-state-migration BUG-01：活跃目录存在性本身入签名。archived
    # 标记以活跃目录存在性为可见性单源之一（is_spec_archived），而目录可能仅含
    # 不入签名的文件（如 proposal.md）——目录在首建索引后重建/删除时其余签名
    # 零变化，陈旧 archived 标记永不重算。目录 sig（mtime_ns, size, nlink）同时
    # 覆盖直接子项增删，宁多勿漏；nlink 位兜住子项增删与 mtime/size 同刻碰撞
    # （jiffy 级目录时钟）的二元盲区，与 spec_docs 归档根同款口径（item
    # e062af452e61）。
    add_dir(changes)
    add(changes / "tasks.md")
    add(changes / ".spec.yaml")
    add(changes / "verification-report.md")
    specs_dir = changes / "specs"
    # 探测与 rglob 同一容错块（code-review item 6395deb33daa）：is_dir() 对
    # EACCES/EIO 会直接上抛，失败降级为跳过 specs/ 整体签名项，与 runs 预扫
    # glob 容错同口径保持读侧 fail-open。
    try:
        if specs_dir.is_dir():
            for sf in specs_dir.rglob("*.md"):
                add(sf)
    except OSError:
        pass
    # 归档回退副本树（code-review item e12df74cd57f/f089eea36163）：活跃目录
    # 缺失时 tasks.md/场景计数/模式等经 resolve_spec_dir 回退读
    # spec/archive/<date>-<spec>/（与 signature.spec_detail_signature 的归档
    # 分支同读取口径），副本树被改而 STATE 条目与清单未变时也须失效摘要。
    # 前提取舍：归档目录常规视为一次写入不可变，故扫描仅落在活跃目录缺失的
    # spec 上（活跃态零额外开销）；已归档 spec 自身的逐请求重复深扫经
    # _arch_tree_sigs（目录签名粗判 + TTL memo，67356f2fde4f）降为低频操作。
    # 探测失败（EACCES/EIO 等非存在性 OSError）按「活跃目录在」跳过归档回退
    # （code-review item 6395deb33daa）：回退分支 resolve_spec_dir 对同一活跃
    # 路径的 is_dir 会再次上抛同款 errno，只降级为漏归档副本树签名项，保持
    # 读侧 fail-open 不 500。
    try:
        changes_present = changes.is_dir()
    except OSError:
        changes_present = True
    if not changes_present:
        arc_dir = _facade.resolve_spec_dir(proot, spec_name)
        if arc_dir is not None:
            for rel, mtime_ns, size in _arch_tree_sigs(arc_dir):
                sigs[str(arc_dir / rel)] = (mtime_ns, size)
    add(proot / ".fenix" / "verify-progress" / f"{spec_name}.json")
    vp_dir = proot / ".fenix" / "verify-progress" / spec_name
    add(vp_dir / "report.json")
    add(vp_dir / "test_scenarios.json")
    # add-quality-gates-visibility：门禁落盘与 ocr 车道产物入摘要失效签名
    # （渐进落盘期间列表 gates 阶段须实时刷新）
    add(vp_dir / "quality-gates.json")
    add(vp_dir / "code-review.json")
    # full-suite 门的框架侧产物源（parse_quality_gates _full_suite_product_status
    # 经 read_result 消费，按分支指纹匹配可见）：回归快照单独落盘而本 spec
    # 其余依赖未变时也须失效摘要（宁多勿漏，与 spec_detail_signature 同源对齐）
    add(proot / ".fenix" / "regression" / "last-run.json")
    # run-result 两路候选（parse_verify_progress 缺失时回退链
    # parse_run_result_scenarios 消费的专属副本与共享根文件）同入签名
    # （宁多勿漏）：与 spec_detail_signature 的源集对齐，否则 run-result
    # 重写后签名比对判未变，回退链上的 verify_done/total/current 持续陈旧。
    add(vp_dir / ".fenix-run-result.json")
    add(proot / ".fenix" / ".fenix-run-result.json")
    # implementing 态 worktree 产物统一在此登记（含 worktree tasks.md，
    # 对应上方项目级 tasks.md；勿再另起重复 implementing 分支）
    # [fenix-ignore:72c95cb763b2] 现行代码已是单个 implementing 分支（一次 find_implementer_worktree 后统一 add tasks.md 与 quality-gates.json/code-review.json），无重复解析与重复 add
    if entry and entry.get("status") == "implementing":
        wt = _facade.find_implementer_worktree(proot, spec_name)
        if wt is not None:
            add(wt / "spec" / "changes" / spec_name / "tasks.md")
            add(wt / ".fenix" / "verify-progress" / spec_name / "quality-gates.json")
            add(wt / ".fenix" / "verify-progress" / spec_name / "code-review.json")
    # add-blocked-repairing-display 1.1：blocked 相位判定的两个持久数据源入
    # 失效签名（仅 blocked 态——判定路径只对 blocked spec 展开，其余状态该
    # 字段恒 None 与两文件无关；宁多勿漏：缺失不入集，出现/消失即翻签名）。
    if entry and entry.get("status") == "blocked":
        add(proot / ".fenix" / "admin_alerts.json")
        add(proot / ".fenix" / "escalation_chain_state.json")
    # [fenix-ignore:01fa63282f46] 与 fcdd13be884c 重复：缓存键与 _spec_dep_sigs 均已并入用户级 config.yaml 签名，问题已修不成立
    # add-spec-status-modal-budget D3：budget_effective 依赖全局 config
    # （agents.impl_run_budget 覆盖优先解析的兜底来源），项目级与用户级
    # config.yaml 变化须触发摘要失效（宁多勿漏原则）。
    add(_facade.USER_CONFIG_PATH)
    add(proot / ".fenix" / "config.yaml")
    for p, sig in (runs_sigs.get(spec_name) or {}).items():
        sigs[p] = sig
    # 2.1a：STATE 条目字段并入失效签名（键带哨兵前缀避免与路径键冲突）
    sigs["__entry__"] = _entry_fingerprint(entry)
    return sigs


class SummaryIndex:
    """每项目 spec 摘要内存索引（dashboard-spec-summary-index D1）。

    结构：{proot_key: {spec_name: {"summary": dict, "sigs": {path: (mtime_ns, size)}}}}
    （sigs 值仅活跃 spec 目录条目为 (mtime_ns, size, nlink) 三元，见 _dir_stat_sig）

    - 惰性构建：首次 get() 触发；watcher 与 server 共享同一实例（单写者 watcher
      线程，读者 HTTP 线程，经 RLock 保护——读多写少场景足够）。
    - 失效策略：每 spec 先比对依赖签名（文件签名 + STATE 条目指纹），未变直返
      缓存；变化只重算该 spec。
    - STATE.md 签名变化 → 重新解析 STATE.md 快照，但保留既有 idx：新增 spec
      自然不在 idx 中（重算）、删除 spec 由清理步骤剔除、其余 spec 逐条比对
      签名（fix-dashboard-read-path-performance D1：增量失效，不再全量重建）。
    - 有界性：摘要 dict 常驻内存（10000 spec ≈ 数十 MB，可接受）；签名只对存在
      路径记录，删除的 spec 目录从索引剔除。
    - 锁粒度（code-review item 8b43aa321467 登记 → fix-specs-api-latency D2
      分槽翻案）：当时的实例级单锁取舍——「按项目分槽收益不抵复杂度」——
      基于项目数少 + HTTP 并发轮询有限的判断；现状 7 项目、实测锁排队
      ~0.3s、冷构建 1.875s 长尾，任一项目的冷/增量重建（全项目 runs 签名
      扫描 + 逐 spec 签名比对 + 未命中 spec 的完整摘要重算，含
      parse_quality_gates/count_scenarios/runs 读取等 IO）期间其余项目的读
      请求被串行化阻塞，翻案有据。现状：get()/state_snapshot()/
      invalidation_signature() 各自持有**本项目的槽锁**——同项目内三方法
      仍互斥（保持既有写读正确性，RLock 可重入语义不变），跨项目读写互不
      阻塞。
    """

    def __init__(self):
        # 分槽锁表（fix-specs-api-latency D2）：key=项目根规范串 → 该项目专用
        # RLock。槽锁数量随项目数线性（7 项目 = 7 把 RLock，量级可忽略）；
        # 项目删除后槽锁残留（dict 无清理机制）量级同样可忽略，不做清理。
        self._locks: dict = {}
        self._idx: dict = {}
        self._state_sigs: dict = {}
        self._state_snapshot: dict = {}
        # 归档清单快照（add-archive-state-migration D4）：签名变化才重新解析
        self._arch_sigs: dict = {}
        self._arch_snapshot: dict = {}
        # /api/specs 温读响应级复用槽（fix-dashboard-page-load-performance D1）：
        # key=项目根规范串 → {"sig": 聚合签名, "body": 序列化响应字节}。单槽
        # 足够（签名翻变即整体替换，无多版本共存需求，与 overview 单槽同款
        # 论证）；缺省 page 形态一项目至多 ~700KB × 项目数，内存量级可接受。
        self._warm_resp: dict = {}
        # /api/overview 签名组件槽（fix-dashboard-page-load-performance D2）：
        # key=项目根规范串 → {"sig": 槽内聚合签名, "probe": project_signature
        # 探针基线}。探针未变直接复用聚合签名，免每请求重付 per-spec 聚合。
        self._ov_sig: dict = {}

    def _lock_for(self, key: str) -> threading.RLock:
        """按项目 key 取槽锁（fix-specs-api-latency D2）。

        ``dict.setdefault`` 在 CPython 下由 GIL 保证原子：同 key 并发取槽
        要么都拿到已创建的那把锁、要么恰好一把新建成功并被双方取到，不会
        产生双锁或丢锁，无需元锁。共享 dict（_idx/_state_sigs 等）各 key
        仅被自己的槽读写，GIL 下 dict 条目级并发安全。
        """
        return self._locks.setdefault(key, threading.RLock())

    def get(self, proot, specs: dict | None = None, state_sig=None) -> list:
        """返回该项目的全部 spec_summary 列表。

        get_with_signature 的薄包装（fix-specs-api-latency D1）：仅取签名
        聚合元组的列表位，行为与签名/取数分体前的 get() 逐字段一致——
        watcher SSE 广播等既有消费方调用形态零变化。
        """
        return self.get_with_signature(proot, specs, state_sig)[0]

    def get_with_signature(self, proot, specs: dict | None = None, state_sig=None) -> tuple:
        """取数同趟产出失效签名聚合（fix-specs-api-latency D1）。

        返回 ``(摘要列表, 失效签名 | None)``。签名与响应体出自同一次扫描
        （同趟原子）：取数完成时直接复用本轮已驻留内存的 per-spec sigs
        （缓存命中条目取 ``idx[name]["sigs"]`` 存量、重算条目取新算 sigs）
        + 本轮 state/arch/runs 签名，按 ``invalidation_signature`` 完全同构
        的 combine 结构聚合——聚合本身零额外 stat（仅排序与哈希）。生产
        ETag 通道（/api/specs）消费该签名，不再独立预扫描全 spec。

        state/arch 签名组件不可得（stat 失败等，含 STATE.md 消失窗口）时
        返回 ``(列表, None)``，消费方降级为无条件 200 路径（宁缺 304 不假
        304，design D4，与 _route_etag 降级纪律同构）。

        Args:
            proot: 项目根路径
            specs: parse_state 快照 {spec_name: entry}；省略时复用索引内缓存快照
                （STATE.md 签名未变则直接复用，避免每请求全量解析 STATE.md）。
            state_sig: STATE.md 的 (mtime_ns, size) 签名；变化时重新解析
                STATE.md 快照并按 spec 增量失效（保留未变 spec 的缓存摘要）。
        """
        from . import signature as _sigmod

        # 入口类型归一（code-review item bbcdba8851b9，对齐 invalidation_signature
        # 同款口径）：后续 proot / ".fenix" 拼接不因字符串实参抛 TypeError
        proot = Path(proot)
        key = str(proot.resolve())
        # 跨组引用经门面延迟解析（D4/D8）
        import core.dashboard.data as _facade

        with self._lock_for(key):
            if state_sig is None:
                state_sig = _stat_sig(proot / ".fenix" / "STATE.md")

            # STATE.md 签名变化 → 重新解析快照（新增/删除 spec 只有 parse_state
            # 才能发现；idx 保留，仅增量重算签名变化的 spec——见下方循环）。
            # STATE.md 整体消失（sig None）但索引曾记录过该 key 签名 → 同样视为
            # 变化：parse_state 的空结果刷新快照、已删 spec 经下方清理剔除，否则
            # 陈旧摘要持续吐出直至重启；初始化窗口（key 从未入 _state_sigs，该表
            # 仅在 sig 非 None 时记录）sig 为 None 不算变更，维持既有行为。
            state_changed = (
                state_sig is not None and self._state_sigs.get(key) != state_sig
            ) or (state_sig is None and key in self._state_sigs)
            if state_sig is None and key in self._state_sigs:
                # 消失即落 None 哨兵（code-review item 7f8be2113505）：只刷空快照
                # 不记签名时，STATE.md 被原样放回（mv 回原文件，mtime_ns/size 与
                # 消失前一致）会判「未变化」而持续复用消失窗口内的空快照；记哨兵
                # 后任意非 None 签名的恢复都判为变更，强制重解析即自愈。
                self._state_sigs[key] = None
            if specs is None:
                if not state_changed:
                    specs = self._state_snapshot.get(key)
                if specs is None:
                    specs = _facade.parse_state(proot)
                    self._state_snapshot[key] = specs

            idx = self._idx.get(key)
            # state_changed 时保留既有 idx（增量失效：只对新增/删除/签名
            # 变化的 spec 重算）；全量重建仅用于首次构建（idx is None）或
            # 索引损坏（entry cache 中 summary/sigs 缺失，由 per-spec sig
            # 比对自然触发重建）。
            if idx is None:
                idx = {}

            # 合并归档清单条目（add-archive-state-migration D4）：活跃 ∪ 清单，
            # 同名单活跃侧优先。合并单点在本索引——/api/specs 与 watcher SSE
            # 推送同源消费，迁出条目在两侧都保持可见（watcher 的 diff 基线
            # 不再把迁出误判为删除行）。快照仅存活跃侧（下方回写
            # active_specs），清单文件删除/清空时不会经快照泄漏幽灵条目。
            active_specs = specs
            # 清单惰性创建（首次归档迁移才落盘）：缺失是多数项目的常态稳态，
            # 用缺失哨兵参与聚合而非判签名不可得——否则 ETag 永不生成、
            # 304 短路对这类项目整体失效（item 03cbe54d9d34）。仅真 stat
            # 失败返回 None 走下方降级。
            arch_sig = _arch_manifest_sig(proot / ".fenix" / "STATE.archive.md")
            if arch_sig != self._arch_sigs.get(key) or key not in self._arch_snapshot:
                self._arch_snapshot[key] = _facade.parse_archived_state(proot)
                self._arch_sigs[key] = arch_sig
            archived_entries = self._arch_snapshot.get(key) or {}
            if archived_entries:
                merged = dict(archived_entries)
                merged.update(specs or {})
                specs = merged

            runs_sigs = _runs_by_spec_sigs(proot)
            # add-spec-chinese-title D3：归档 title 读取的单次扫描映射——每轮
            # 重建/增量重算期构建一次（目录清单走 spec_docs 的签名+TTL memo），
            # 逐 spec 透传给 spec_summary 查表，MUST NOT per-spec 归档解析。
            archive_dirs = _facade.archive_dir_map(proot)
            # d44d4317c45c：blocked 相位判定的链状态+告警共享快照——本轮首个
            # 待重算的 blocked spec 惰性触发读取一次，其余 blocked spec 复用
            # （原先每个 blocked spec 各自全量读链状态与 admin_alerts.json，
            # 批量冻结即 O(N) 次重复文件读且全在槽锁临界区内）。零 blocked
            # spec（常态稳态）或 blocked 条目全签名命中（复用缓存摘要）时
            # 零额外读取。构建失败保持 None：该 spec 及后续 blocked spec 回退
            # 逐 spec 自读路径，异常由 _blocked_disposition_phase 既有 fail-open
            # 兜底（判定行为与原先一致）。
            # blocked 相位判定的两份持久源路径（与 _spec_dep_sigs 的签名位
            # 同路径，item 75787c45cbb5 的同刻签名与回填复用）
            blocked_srcs = (
                proot / ".fenix" / "admin_alerts.json",
                proot / ".fenix" / "escalation_chain_state.json",
            )
            blocked_snapshot: dict | None = None
            # item 75787c45cbb5：快照读取时刻的两份源文件签名（缺失不入集，
            # 与 _spec_dep_sigs 同口径）——供本轮回填，使缓存条目的签名与
            # 摘要内容出自同一数据版本。
            blocked_snapshot_sigs: dict | None = None
            out = []
            # 同趟聚合收集（fix-specs-api-latency D1）：本轮每个 spec 的签名
            # （命中条目为存量 sigs——命中条件即 sigs == 本轮现算结果，两值
            # 恒等；重算条目为新算 sigs），零额外 stat。
            per_spec = []
            for spec_name, entry in specs.items():
                entry = entry or {}
                cached = idx.get(spec_name)
                sigs = _spec_dep_sigs(proot, spec_name, entry, runs_sigs)
                if cached is not None and cached.get("sigs") == sigs:
                    out.append(cached["summary"])
                    per_spec.append((spec_name, sorted(cached["sigs"].items())))
                    continue
                # D8：经门面延迟解析（tests 以 dash_data.spec_summary=... 替换）
                # D2：复用本轮预扫描的 runs_sigs 分组结果，spec_summary 不再
                # 自行 glob runs/archive 目录（目录 glob 次数为常数）。
                spec_files = [Path(p) for p in (runs_sigs.get(spec_name) or {})]
                if entry.get("status") == "blocked" and blocked_snapshot is None:
                    # 惰性单次读取（d44d4317c45c）：首个待重算的 blocked spec
                    # 触发，后续 blocked spec 复用同一快照。
                    try:
                        blocked_snapshot = _blocked_persistent_snapshot(proot)
                        # item 75787c45cbb5：同刻记录源文件签名——本轮后续
                        # blocked spec 的签名计算晚于快照读取，文件在两者之间
                        # 被改写时须以快照时刻版本回填（见下方缓存写入点）。
                        blocked_snapshot_sigs = {}
                        for src in blocked_srcs:
                            s = _stat_sig(src)
                            if s is not None:
                                blocked_snapshot_sigs[str(src)] = s
                    except Exception:
                        pass
                # c5e751f5a595：透传本轮已解析的活跃（active_specs）与归档清单
                # （archived_entries）快照，is_spec_archived 不再对每个已归档
                # spec 全量重解析双 STATE 文件（重建期 O(N) 放大）。
                summary = _facade.spec_summary(
                    proot, spec_name, entry, runs_files=spec_files,
                    state_entries=active_specs, archived_entries=archived_entries,
                    archive_dirs=archive_dirs, blocked_snapshot=blocked_snapshot,
                )
                # item 75787c45cbb5：以快照读取时刻的源文件签名回填本条 sigs
                # （快照之后发生的文件改写不再以新签名配旧快照内容入缓存，
                # 否则下一轮签名比对命中、陈旧 blocked_phase 持续吐出到文件
                # 再变才自愈）；快照时刻缺失的文件按同版本删键，对齐缺失不入
                # 集口径。仅触及 blocked 重算路径，缓存命中与其他 spec 不变。
                if (
                    entry.get("status") == "blocked"
                    and blocked_snapshot_sigs is not None
                ):
                    for src in blocked_srcs:
                        s = blocked_snapshot_sigs.get(str(src))
                        if s is not None:
                            sigs[str(src)] = s
                        else:
                            sigs.pop(str(src), None)
                idx[spec_name] = {"summary": summary, "sigs": sigs}
                out.append(summary)
                per_spec.append((spec_name, sorted(sigs.items())))

            # 清理已删除 spec 的签名条目
            for stale in [s for s in idx if s not in specs]:
                del idx[stale]

            self._idx[key] = idx
            if state_sig is not None:
                self._state_sigs[key] = state_sig
                # 快照只回写活跃侧（合并前的 specs）：清单快照独立维护（见上
                # _arch_sigs/_arch_snapshot），两侧失效互不牵连
                if active_specs is not None:
                    self._state_snapshot[key] = active_specs

            # 同趟聚合（fix-specs-api-latency D1/D3）：与 invalidation_signature
            # 完全同构的 combine 结构（state/arch/runs/逐 spec 依赖签名）。
            # 一致性由结构同源保证，漂移由守卫测试锚定（tests/test_dashboard_
            # index.py 的 get_with_signature 与 invalidation_signature 逐字节
            # 等值断言——后者退役后的唯一消费方）。
            if state_sig is None or arch_sig is None:
                # 签名组件不可得（STATE.md 消失窗口/失败，或清单真 stat 失败
                # 的暂时不可得）：宁缺 304 不假 304，消费方降级无条件 200
                # 路径（design D4）。清单缺失空态已由哨兵参与聚合，不落此处。
                return out, None
            per_spec.sort()
            all_runs = sorted(
                (str(p), s[0], s[1])
                for d in runs_sigs.values()
                for p, s in d.items()
            )
            sig = _sigmod.combine(
                [("state", state_sig), ("arch", arch_sig), ("runs", all_runs), ("specs", per_spec)]
            )
            return out, sig

    def state_snapshot(self, proot) -> dict:
        """复用索引的 STATE.md 解析快照（签名未变免重解析，变化即刷新）。

        ETag 签名函数（如 /api/specs/<spec> 的条目存在性判定）廉价消费：
        与 get() 同一失效键（STATE.md 签名）与同一快照缓存，不引入第二套
        解析。返回活跃侧 {spec_name: entry}（与 _state_snapshot 同源）。
        """
        import core.dashboard.data as _facade

        # 入口类型归一（code-review item bbcdba8851b9，对齐 invalidation_signature
        # 同款口径）：后续 proot / ".fenix" 拼接不因字符串实参抛 TypeError
        proot = Path(proot)
        key = str(proot.resolve())
        with self._lock_for(key):
            state_sig = _stat_sig(proot / ".fenix" / "STATE.md")
            state_changed = (
                state_sig is not None and self._state_sigs.get(key) != state_sig
            ) or (state_sig is None and key in self._state_sigs)
            if state_sig is None and key in self._state_sigs:
                # 同 get() 的消失哨兵（item 7f8be2113505）：防原样放回后复用空快照
                self._state_sigs[key] = None
            specs = self._state_snapshot.get(key)
            if state_changed or specs is None:
                specs = _facade.parse_state(proot)
                self._state_snapshot[key] = specs
                if state_sig is not None:
                    self._state_sigs[key] = state_sig
            return specs

    def invalidation_signature(self, proot) -> "str | None":
        """摘要失效键组合哈希（原 /api/specs ETag 单源，add-dashboard-paging-and-etag 1.3）。

        **生产路径已退役**（fix-specs-api-latency D1）：/api/specs 的 ETag
        供给改由 ``get_with_signature()`` 同趟聚合承担（签名与取数一趟完
        成），本方法不再被任何生产端点消费，唯一消费方为一致性守卫测试
        （同磁盘状态下与 get_with_signature 聚合签名逐字节等值的防漂移
        锚定，design D3）。签名组件不可得（STATE.md 消失窗口/清单真 stat
        失败）时返回 None，与 ``get_with_signature()`` 的降级分支对齐
        （宁缺不假，code-review item d534e82dae88）。与 get() 逐 spec 失效键**完全同源**
        （_spec_dep_sigs + STATE/归档/runs 签名）：响应中任一摘要将被重算
        ⇔ 此哈希翻转——签名完整性由复用同一失效键集保证，不另建第二套
        扫描。复用 state/arch 解析快照（签名未变不重解析），只 stat 不读
        内容；成本 ≈ get() 每请求本就支付的失效键计算（per-spec sig 本就
        每次现算比对）。
        """
        from . import signature as _sigmod

        # 经门面延迟解析（D8：tests 以 dash_data.parse_archived_state=… 替换生效）
        import core.dashboard.data as _facade

        proot = Path(proot)
        key = str(proot.resolve())
        with self._lock_for(key):
            state_sig = _stat_sig(proot / ".fenix" / "STATE.md")
            # RLock 可重入：state_snapshot 复用同一把槽锁与同一失效键
            # （fix-specs-api-latency D2：同槽重入，不死锁）
            specs = self.state_snapshot(proot)
            # 清单签名与 get_with_signature 同源（ba0ab737a591）：缺失（ENOENT，
            # 多数项目的常态稳态）以哨兵 "missing" 参与聚合、仅真 stat 失败返回
            # None——旧 _stat_sig 在缺失态返回 None，与本方法 docstring 承诺的
            # 聚合签名逐字节等值相悖。
            arch_sig = _arch_manifest_sig(proot / ".fenix" / "STATE.archive.md")
            if arch_sig != self._arch_sigs.get(key) or key not in self._arch_snapshot:
                self._arch_snapshot[key] = _facade.parse_archived_state(proot)
                self._arch_sigs[key] = arch_sig
            runs_sigs = _runs_by_spec_sigs(proot)
            # 与 get() 同款合并快照（活跃 ∪ 归档清单，同名单活跃侧优先；复用
            # 上方已刷新的 _arch_snapshot，不另建第二套清单读取）：归档 spec 的
            # per-spec 签名（含归档目录树扫描）也参与 ETag——否则归档树文件被
            # 改动时 get() 会重算其摘要而本哈希不翻转，/api/specs 客户端拿到
            # 304 继续用陈旧列表（code-review item ec844aa82459）。
            merged = dict(self._arch_snapshot.get(key) or {})
            merged.update(specs or {})
            per_spec = []
            for spec_name, entry in merged.items():
                sigs = _spec_dep_sigs(proot, spec_name, entry or {}, runs_sigs)
                # 值含 (mtime_ns, size) 元组与 __entry__ 指纹串；键唯一，
                # 排序只比键不比值（跨类型值不参与比较）
                per_spec.append((spec_name, sorted((k, v) for k, v in sigs.items())))
            per_spec.sort()
            all_runs = sorted(
                (str(p), s[0], s[1])
                for d in runs_sigs.values()
                for p, s in d.items()
            )
            # 与 get_with_signature 的降级分支对齐（code-review item
            # d534e82dae88）：组件含 None 仍 combine 会产出稳定哈希，使守卫
            # 测试锚定的「同磁盘状态逐字节等值」不变量在该窗口与返回
            # (列表, None) 的聚合侧失配。
            if state_sig is None or arch_sig is None:
                return None
            return _sigmod.combine(
                [("state", state_sig), ("arch", arch_sig), ("runs", all_runs), ("specs", per_spec)]
            )

    def warm_specs_response(self, proot) -> tuple:
        """温读复用探针：签名未变 → 复用槽内缓存响应字节（D1 响应级复用）。

        槽锁内原子完成「同键集探针 + 缓存比对」：``invalidation_signature()``
        与缓存条目的聚合签名同键同构（RLock 可重入，同槽重入不死锁），探针
        未变 ⇒ 上轮响应产物仍精确对应当前磁盘状态（失效键集完整性由摘要
        缓存同一契约保证），直接复用免重算/免重序列化。返回三元组：

        - ``(sig, body, True)``——探针未变且缓存命中，消费方直发 body；
        - ``(sig, None, False)``——签名可得但无缓存/已翻变，消费方走既有
          ``get_with_signature()`` 全趟并 ``warm_put`` 回填；
        - ``(None, None, False)``——签名不可得（STATE/清单 stat 失败窗口），
          消费方降级无条件 200 路径（宁缺不假）。
        """
        proot = Path(proot)
        key = str(proot.resolve())
        with self._lock_for(key):
            sig = self.invalidation_signature(proot)
            if sig is None:
                return None, None, False
            entry = self._warm_resp.get(key)
            if entry is not None and entry["sig"] == sig:
                return sig, entry["body"], True
            return sig, None, False

    def warm_put(self, proot, sig, body) -> None:
        """回填温读响应槽（消费方全趟重建后调用；以本次聚合签名为键，幂等）。

        并发回填最坏后写覆盖前写（两线程同 sig 重复写同一内容 / 更新数据
        后写覆盖），无正确性面。槽内单条目：翻变即整体替换。
        """
        proot = Path(proot)
        key = str(proot.resolve())
        with self._lock_for(key):
            self._warm_resp[key] = {"sig": sig, "body": body}

    def overview_slot_signature(self, proot) -> "str | None":
        """/api/overview 签名组件复用：探针未变直接复用槽内聚合签名（D2）。

        探针基线 = ``project_signature``（STATE/归档清单/spec/changes 树/
        runs 树/项目级与用户级 config 的整树扫描签名）——覆盖 project_summary
        （overview 响应取数源：STATE 条目 + runs 元数据 + 场景计数 + config
        预算）的全部文件来源；探针未变 ⇒ overview 响应数据源未变 ⇒ 缓存聚合
        签名仍精确（聚合签名键集是探针源集的**超集**——verify-progress/
        regression 等也参与聚合，宁多勿漏方向，无假 304）。探针翻变或无缓存
        → ``get_with_signature()`` 重算并回填（增量失效语义保留）。

        返回 None = 签名不可得（消费方降级不协商，宁缺 304 不假 304）。
        """
        from .signature import project_signature

        proot = Path(proot)
        key = str(proot.resolve())
        with self._lock_for(key):
            probe = project_signature(proot)
            entry = self._ov_sig.get(key)
            if entry is not None and entry["probe"] == probe:
                return entry["sig"]
            _, sig = self.get_with_signature(proot)
            if sig is None:
                return None
            self._ov_sig[key] = {"sig": sig, "probe": probe}
            return sig

# 生命周期序与回退判定以 timeline._LIFECYCLE_ORDER 为唯一权威源（含 blocked=8
# 侧挂态与未登记状态按前向处理），本文件不重复登记序表；时间轴数据经门面
# _facade.get_spec_timeline 获取（见下方 spec_detail）。


def _iv_declared(project_root, spec_name: str) -> bool:
    """integration_verify 立项声明读取（fail-open：异常按未声明）。"""
    try:
        from core.integration_verify import spec_declares_integration_verify

        return bool(spec_declares_integration_verify(project_root, spec_name))
    except Exception:  # noqa: BLE001 — 声明读取失败按未声明，不影响详情
        return False


def spec_detail(project_root, spec_name: str, entry: dict) -> dict:
    """单个 SPEC 的完整详情（/api/specs/<spec>）。"""
    import core.dashboard.data as _facade

    # 入口单点归一（code-review item 17624b9c3b9c，对齐 spec_summary 同款口径）：
    # 函数内十余处 entry.get 裸取在 entry 为 None 时本就先抛 AttributeError，
    # 末尾 cancelled_hold 的 `if entry else` 守卫不可达——入口归一后删除死守卫。
    entry = entry or {}

    report = _facade.parse_report(project_root, spec_name)
    bugs = _facade.parse_bugs(project_root, spec_name)
    scenarios = (
        report.get("scenarios", []) if report.get("exists") and not report.get("error") else []
    )
    # scenarios 为非列表标量（report.json 被手改/部分写入）时按空处理，
    # 对齐 artifacts.parse_bugs 防护口径：否则迭代得到字符/键名，垃圾条目
    # 原样进入响应；置空后由下方 run-result 兜底接管（fail-closed 同语义）。
    if not isinstance(scenarios, list):
        scenarios = []
    # 场景内截图同样归一化为文件名（report.json 存的是服务器本地绝对路径）
    scenarios = [
        {
            **sc,
            # screenshots 非列表（字符串等，report.json 被手改/部分写入）
            # 时按空处理：for 逐字符迭代会产出单字符垃圾文件名原样进入
            # 响应，与上方 scenarios 的 fail-closed 口径对齐（code-review
            # item d4abe4a693fd）。
            "screenshots": [
                os.path.basename(s)
                for s in (
                    sc.get("screenshots")
                    if isinstance(sc.get("screenshots"), list)
                    else []
                )
                if isinstance(s, str) and s.strip()
            ],
        }
        # 条目非对象（字符串等垃圾项，report.json 被手改/部分写入）时直接
        # 过滤、不透传进响应：与顶层非列表、screenshots 非列表的 fail-closed
        # 口径对齐（code-review item ddc3f5715c99）；全垃圾置空后由下方
        # run-result 兜底接管。
        for sc in scenarios
        if isinstance(sc, dict)
    ]
    # 合成报告（report.json 缺失/无 scenarios）时，从 .fenix-run-result.json 兜底取
    # 逐场景明细，使 Dashboard「场景结果」页签即便在无 report.json 的合成产物下也能
    # 渲染逐场景节点（fix-add-verify-report-gate Bug 2 根因）。
    if not scenarios:
        scenarios = _facade.parse_run_result_scenarios(project_root, spec_name)
    screenshots = _facade.list_screenshots(project_root, spec_name)
    # 含归档：spec 详情「运行历史」可回看已归档的旧 run
    runs = _facade.get_runs(project_root, spec_name, include_archive=True)
    verdict = _facade.parse_verdict(project_root, spec_name)
    spec_status = entry.get("status", "")
    # 时间轴（含运行节点 cost_usd；计费开关关闭时 get_spec_timeline 不下发）；
    # created 锚定读取窗口：STATE 条目的 created 使早期事件不被日志尾窗截断
    # 跨组引用（timeline 组的 get_spec_timeline/timeline_with_retry）经门面延迟解析（D4）
    timeline = _facade.timeline_with_retry(
        # entry 透传（add-timeline-ocr-lane-visibility 任务 1.2）：最新「→ testing」
        # 节点附 ocr 门状态，与下方 quality_gates Card 同参同源合成
        _facade.get_spec_timeline(project_root, spec_name, entry.get("created") or "", entry=entry),
        project_root,
        entry,
    )
    # improve-provider-billing-config（D2）：SPEC 级成本合计——计价表非空
    # （有任一声明 billing 的卡片）时进入计价分支；单 run 计价由匹配函数自行
    # 判定未开启卡片 → None（未开启卡片 run 不计入 priced_runs）。
    cost_summary = None
    billing_table = _facade.load_billing_config(project_root)
    if billing_table:
        cost_summary = _facade.cost_summary_from_timeline(timeline)
    # tasks 与 tasks_note 共享一次解析（code-review item 6d2eca146f3c）：
    # tasks_note 传 groups 免去对 tasks.md 的第二次完整 parse_tasks
    tasks = _facade.parse_tasks(project_root, spec_name, spec_status)
    # verify_progress 与 generation 共享一次解析（code-review item 8234973ddaac）：
    # generation 传 vp 免去对 verify-progress 的第二次完整 parse_verify_progress
    vp = _facade.parse_verify_progress(project_root, spec_name)
    detail_titles = _facade.read_spec_titles(project_root, spec_name)
    return {
        # 列表/详情共享字段（name/status/blocked_phase/title/title_en/mode/
        # locale/priority/created/updated/error/cancelled_hold/depends_on/
        # generation/total_duration）单点构造（code-review item 31f83446ae2a），
        # 见 _common_spec_view_fields；标题走非索引路径（read_spec_titles 内部经
        # resolve_spec_dir 归档回退，低频调用不值得加映射参数）。此处只追加
        # 详情特有字段。
        **_common_spec_view_fields(
            project_root, spec_name, entry,
            runs=runs, vp=vp,
            title=detail_titles["title"], title_en=detail_titles["title_en"],
        ),
        "branch": entry.get("branch"),
        "implementer_run": entry.get("implementer_run"),
        "tester_run": entry.get("tester_run"),
        "tasks": tasks,
        "tasks_note": _facade.tasks_note(project_root, spec_name, spec_status, groups=tasks),
        "run_progress": _facade.run_task_progress(project_root, spec_name),
        "run_activity": _facade.run_activity(project_root, spec_name),
        "verify_progress": vp,
        # add-quality-gates-visibility：详情页「质量门禁」Card 数据源
        # （{exists, done, total, current, items}；SSE 全量 detail 推送自动携带）
        "quality_gates": _facade.parse_quality_gates(
            project_root, spec_name, entry=entry, runs=runs
        ),
        "report": {
            "exists": report.get("exists", False),
            "error": report.get("error"),
            "timestamp": report.get("timestamp"),
            "summary": report.get("summary"),
            # add-planready-artifact-gate D4：降级标注（框架合成报告时从
            # degrade_context.json 注入 report.json 顶层 degrade_annotation），
            # 前端报告区据此条件渲染「⚠️ 降级说明」一行提示；无降级时缺省。
            "degrade_annotation": report.get("degrade_annotation"),
        },
        "scenarios": scenarios,
        "bugs": bugs,
        # fix-verify-verdict-visibility：被分类过滤（非 product-bug）的失败/错误场景摘要，
        # 与 bugs 互补互斥；旧格式 report.json（无 classification）不产生条目
        "filtered_failures": _facade.parse_filtered_failures(project_root, spec_name),
        "screenshots": screenshots,
        "runs": runs,
        "verdict": verdict,
        "timeline": timeline,
        # add-integration-verify（任务 4.3 数据源）：立项声明徽标显示与 done
        # SPEC 触发按钮语境（声明读取 fail-open——.spec.yaml 缺失/损坏按未
        # 声明，零行为变化）
        "integration_verify_declared": _iv_declared(project_root, spec_name),
        # add-model-billing-cost-display：SPEC 级成本合计（计费关闭时缺省 None）
        "cost_summary": cost_summary,
        # add-cost-observability（D2）：治理区展示的累计 token 与成本可用性标记。
        # _cost_usd 仅在网关真实回传时存在（不伪造金额，spec「金额展示不伪造」）。
        "token_usage": _token_usage_view(entry),
        # evo-infra-failure-budget-exempt R3：infra 与 product 失败构成分离——
        # verify_infra_rounds 本轮验证周期 infra 轮次（观测，不参与冻结）；
        # infra_failure_count 生命周期累计（不归零）；fail_rounds product 轮次。
        # dashboard 据此渲染「infra vs product」失败构成。
        "failure_composition": {
            "verify_infra_rounds": _int_or_zero(entry.get(VERIFY_INFRA_ROUNDS_FIELD)),
            "infra_failure_count": _int_or_zero(entry.get(INFRA_FAILURE_COUNT_FIELD)),
            "verify_fail_rounds": _int_or_zero(entry.get("_verify_fail_rounds")),
        },
    }


def _int_or_zero(value):
    """STATE 数值字段容错读（与 _judge_stat_or_none 同风格，补齐同文件防护）。

    合法整数（含数字串）→ int；缺失/None/非法文本 → 0。STATE.md 持久字段
    为字符串，被手工改坏为非数值文本时直转抛 ValueError 会沿摘要接口穿透 500。
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError：非有限浮点（int(float('inf'))），同 _judge_stat_or_none 口径。
        return 0


def _token_usage_view(entry: dict) -> dict:
    """把 STATE 内部 token 字段规整为治理区展示结构（add-cost-observability D2）。

    返回固定结构：
        {
          "tokens_in": int, "tokens_out": int,
          "cache_creation_input_tokens": int | None,  # 分项自 add-cache-hit-display 起累计；历史 spec 无字段→None
          "cache_read_input_tokens": int | None,
          "cost_usd": float | None,    # None = 网关未回传，界面展示「成本不可用」
          "cost_available": bool,       # 成本字段是否可展示
        }
    STATE 持久累计 _tokens_in/_tokens_out/_cost_usd 及缓存分项 _cache_read_tokens/
    _cache_creation_tokens（分项 cache 入 input）；分项为 None 表示该 spec 未记录过
    分项数据（历史条目或字段非法），前端不显示缓存括号。
    """
    if not isinstance(entry, dict):
        entry = {}
    tokens_in = _int_or_zero(entry.get("_tokens_in"))
    tokens_out = _int_or_zero(entry.get("_tokens_out"))
    # 分项字段：缺失（历史 spec）或非法文本均按 None（未记录）处理（STATE 读出为
    # 字符串），复用 _judge_stat_or_none 的 fail-open 口径——前端不显示缓存括号
    cache_read_val = _judge_stat_or_none(entry.get("_cache_read_tokens"))
    cache_creation_val = _judge_stat_or_none(entry.get("_cache_creation_tokens"))
    cost = entry.get("_cost_usd")
    if cost is None:
        cost_val = None
        cost_available = False
    else:
        try:
            cost_val = float(cost)
            # code-review item 9b4dfa399776：STATE.md 为 YAML 方言，字段被手改为
            # .inf/.nan 时解析为非有限 float，float() 会成功放行——api 层
            # json.dumps 默认 allow_nan 输出 Infinity/NaN 字面量，浏览器
            # JSON.parse 整份响应失败，详情/列表接口不可用。非有限值按
            # None/cost_available=False 处理，与 _judge_stat_or_none 的
            # fail-open 口径对齐。
            if not math.isfinite(cost_val):
                raise ValueError("non-finite cost")
            cost_available = True
        except (TypeError, ValueError, OverflowError):
            # OverflowError：STATE.md 为 YAML 方言、_cost_usd 被手写成超大整数字面量
            # 时 float(巨大 int) 抛溢出（非 ValueError），同 _int_or_zero 口径。
            cost_val = None
            cost_available = False
    return {
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_creation_input_tokens": cache_creation_val,
        "cache_read_input_tokens": cache_read_val,
        "cost_usd": cost_val,
        "cost_available": cost_available,
    }


def _parse_spec_ts(raw) -> "datetime | None":
    """解析 STATE 条目的 updated 时间戳；缺失/非法返回 None。naive 视为本地时间。"""
    if not raw:
        return None
    # SPEC-B 批④：解析收拢 parse_ts（唯一入口；naive 视作本地——与原
    # astimezone() 收尾同语义，失败返回 None 同路）。
    return parse_ts(str(raw))


def _updated_spec_counts(entries: dict, today_start: datetime, week_start: datetime) -> tuple:
    """统计 updated 落在今日（本地自然日）/ 近7天（滚动窗口）的 spec 数。"""
    today = week = 0
    for entry in entries.values():
        ts = _parse_spec_ts(entry.get("updated"))
        if ts is None:
            continue
        # [fenix-ignore:f4d67a643bdc] parse_ts 出口恒 aware——core/timelib.py:138-141 对 naive 解析结果（含无偏移串/纯日期串）astimezone() 归一本地时区，naive 与 aware 边界直接比较的 TypeError 崩溃面不存在
        if ts >= week_start:
            week += 1
        if ts >= today_start:
            today += 1
    return today, week


def _token_recent_entries(entries: dict, project_name: str) -> list:
    """收集各 spec 的累计 token 消耗（_tokens_in/_tokens_out 为 STATE 持久累计值）。

    跳过无消耗数值（tokens==0）的 spec——消费方展示「最近 20 个有数值的 spec」。
    """
    out = []
    for name, entry in entries.items():
        tokens = _int_or_zero(entry.get("_tokens_in")) + _int_or_zero(entry.get("_tokens_out"))
        if tokens <= 0:
            continue
        out.append(
            {
                "project": project_name,
                "spec": name,
                "tokens": tokens,
                "updated": entry.get("updated") or "",
                "_ts": _parse_spec_ts(entry.get("updated")),
            }
        )
    return out


def _degraded_project(p: dict, error: str, exists: bool = True) -> dict:
    """聚合阶段失败项目的降级摘要（复用既有 error 键 schema）。

    `exists` 默认 True：路径本身可解析（发现层 is_dir 已通过）即
    exists=True，失败原因只体现在 `error` 字段——避免 UI 把「不可读」误
    渲染成「项目不存在」（设计 D4）；路径确实不存在（overview 的
    exists=False 分支，code-review item b95e817617c2）时由调用方显式传
    exists=False，两条降级路径共用本构造单点，防字段漂移。
    """
    # code-review item 1c0038d981ae：与 overview exists 假值分支同款防御归一，
    # 降级路径自身不得再抛 KeyError/TypeError 穿透容错契约。
    path = p.get("path")
    if not isinstance(path, (str, os.PathLike)):
        path = ""
    return {
        "name": p.get("name") or (Path(path).name or path),
        "path": path,
        "discovered": p.get("discovered", False),
        "exists": exists,
        "daemon": "stopped",
        "hosting": "stopped",
        "error": error,
    }


# 公开访问面（code-review item 850b89f106d6）：project_routes.py 跨组引用改用
# 公开名（不跨组消费下划线私有名），与 _degraded_project 同一函数对象单源绑定。
degraded_project = _degraded_project


def overview(registry_projects: list) -> dict:
    """跨项目概览（/api/overview）。registry_projects 为 registry.discover() 结果。

    逐项目异常隔离：单个项目的摘要计算或状态解析抛出任何异常时，只影响该
    项目——该项目摘要携带 `error` 字段、不向 `totals` 累加任何计数，其余
    项目摘要与 `totals` 照常返回，函数不得抛出（dashboard-server 容错契约）。
    """
    now = now_local()  # SPEC-B 批④收拢（与原 now().astimezone() 等价）
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)
    projects = []
    totals = {
        "spec_count": 0,
        "task_done": 0,
        "task_total": 0,
        "problems": 0,
        "active_runs": 0,
        "spec_updated_today": 0,
        "spec_updated_week": 0,
        "active_runs_by_type": {},
    }
    status_counts = {}
    token_entries = []
    for p in registry_projects:
        if not p.get("exists"):
            # code-review item 166b049de1f7：registry 条目缺 name/path 键或
            # path 非 Path 可接受类型时，本项目降级为 error 摘要，不穿透
            # 「函数不得抛出」容错契约成整页 500。
            # code-review item b95e817617c2：防御归一收拢进 _degraded_project，
            # 本分支与异常分支共用同一构造单点，防两处字段漂移。
            projects.append(_degraded_project(p, "项目路径不存在", exists=False))
            continue
        try:
            # D8：parse_state / project_summary 经门面解析（tests monkeypatch 门面同名）
            import core.dashboard.data as _facade

            # 单次解析 STATE.md：同份快照供 project_summary（免其内部重复 IO）
            # 与下方 spec_updated/token 统计消费
            entries = _facade.parse_state(p["path"])
            s = _facade.project_summary(p["name"], p["path"], entries)
            s["discovered"] = p.get("discovered", False)
            s["exists"] = True
            projects.append(s)
            totals["spec_count"] += s["spec_count"]
            totals["task_done"] += s["task_done"]
            totals["task_total"] += s["task_total"]
            totals["problems"] += s["problems"]
            totals["active_runs"] += s["active_runs"]
            for at, n in (s.get("active_runs_by_type") or {}).items():
                totals["active_runs_by_type"][at] = totals["active_runs_by_type"].get(at, 0) + n
            t_today, t_week = _updated_spec_counts(entries, today_start, week_start)
            totals["spec_updated_today"] += t_today
            totals["spec_updated_week"] += t_week
            token_entries.extend(_token_recent_entries(entries, p["name"]))
            for st, n in s["status_counts"].items():
                status_counts[st] = status_counts.get(st, 0) + n
        except Exception as exc:  # noqa: BLE001 —— 单项目失败降级，不得使整页失败
            # 不外泄裸异常文本（与 run_routes 取消端点异常脱敏口径一致）：str(exc)
            # 可能携带服务器内部路径/errno 细节，随 /api/overview 下发浏览器；
            # 细节经服务端日志留痕，客户端收固定文案。
            # code-review item 1c0038d981ae：异常处理器内同样不裸下标 p["path"]，
            # 缺 path 键/非路径类型时降级路径自身不得二次抛异常。
            path = p.get("path")
            if not isinstance(path, (str, os.PathLike)):
                path = ""
            logger.warning(
                "项目摘要计算失败（project=%s path=%s）: %s: %s",
                p.get("name"),
                path,
                type(exc).__name__,
                exc,
            )
            projects.append(_degraded_project(p, "摘要计算失败，详见服务端日志"))
    totals["status_counts"] = status_counts
    # code-review item 42ed97b6027f：排序键区分 None 与实值——None 恒 (0, 0.0)、
    # 实值 (1, ts)，降序下实值恒在 None 前，缺失时间戳条目稳定沉底，不再与
    # 1970 哨兵 0.0 混排（畸形负时间戳条目在场时次序不可预期）。
    token_entries.sort(
        key=lambda e: (0, 0.0) if e["_ts"] is None else (1, e["_ts"].timestamp()),
        reverse=True,
    )
    for e in token_entries:
        e.pop("_ts", None)
    return {"projects": projects, "totals": totals, "token_usage": {"recent": token_entries[:20]}}
