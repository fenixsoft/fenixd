"""core.dashboard.data.command_center — 指挥中心跨项目聚合（add-command-center）。

面向管理层演示的第三块大屏数据层（data 模块 + routes mixin + server.py
注册 mixin 的同构形态沿袭自既有 topology/collab_graph 先例）。跨项目聚合五类只读数据：

- ``aggregate_kpi``       KPI 四指标（7×24h UTC 滚动窗，口径见 specs
                          command-center-aggregation「KPI 四指标派生」）；
- ``aggregate_org``       组织网格（部门分区车道卡 + 静态汇报线）；
- ``aggregate_pipeline``  交付流水线（SPEC 状态五列看板）；
- ``aggregate_ledger``    执行台账（跨项目最近 50 条 run）；
- ``aggregate_inbox``     裁决收件箱（admin_alerts 未决带 choices 快照条目
                          的只读装配，执行复用既有 POST /api/alert-resolve）；
- ``aggregate_spec_runs`` spec 视图轮次聚合（add-command-center-spec-view：
                          单项目单 spec 轮次两步收集——全史定序 + 窗内出列）。

约定（design D1–D6）：

- 全部入口签名沿用 ``aggregate_*(registry_projects, project=None)`` 注入
  模式——数据层不持有 registry 引用；``project`` 收窄到单项目。
- 部门分区（:data:`ROSTER`）与汇报线（:data:`EDGES`）为模块级静态常量，
  MUST NOT 做成用户配置项（design D2）；花名册外观测 lane 落「其他」分区。
- 窗口指标全部即时聚合（design D3）：run 文件按 mtime 粗筛入窗后再读
  （窗口外文件不读内容），run 元数据复用 ``get_runs`` 既有 memo 缓存。
- ``gateway_health`` 为网关**配置态**只读派生（复用
  ``read_effective_config`` 既有项目配置读取路径）；``llm_health`` 是按需
  主动探测工具、无缓存结果，MUST NOT 调用（本模块零网络探测）。

本模块纯只读：不写任何运行时状态、不新增 POST 端点。
"""

import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import timelib
from core.dashboard.data.admin_alerts import SEVERITY_RANK

# fenixd. 层级字面量（tests/test_logger_no_bypass.py：core/ 禁 __name__ 旁路）
logger = logging.getLogger("fenixd.dashboard.data.command_center")

# ── 静态常量（design D2：模块级、冻结、非配置项） ─────────────────────────

# 部门分区花名册：zone →（编制内 lane 全集，固定序）。零 run 的编制内车道
# 也 MUST 出卡（specs「花名册卡与观测数据合并」Requirement：编制内岗位可见）。
# 2026-10-28 用户定稿重划五线：设计线（场景生成/验证）、self-review→质量线、
# evolution→运营线；**testing（tester）与 scan 取消出卡**（Fenix Harness 测试在实现/
# 修复 run 内部执行、扫描由代码评审承担，两车道从未派发）；ocr 未划线
# （观测到才落「其他」）。
ZONE_DEMAND = "需求线"
ZONE_DESIGN = "设计线"
ZONE_DELIVERY = "交付线"
ZONE_QUALITY = "质量线"
ZONE_OPS = "运营线"
# 花名册外观测 lane 的兜底分区
OTHER_ZONE = "其他"

ROSTER = {
    ZONE_DEMAND: ("planner", "spec-review"),
    ZONE_DESIGN: ("planner-plan", "planner-judge"),
    ZONE_DELIVERY: ("implementer", "code-fix", "verifier"),
    ZONE_QUALITY: ("judge", "code-review", "self-review"),
    # 2026-11-01（add-distill-run-artifacts 3.1）收编 knowledge-distiller：
    # 蒸馏产出 spec/knowledge/ 知识资产页，归运营线（知识资产运营，非质量
    # 裁决——design D4）。数据源=本轮新增的蒸馏批 run 产物（写侧
    # core/knowledge.py 批生命周期合成产物 + run_id 前缀真源收录），经既有
    # aggregate_org 聚合自动出卡，零聚合代码改动。
    ZONE_OPS: ("administrator", "evolution", "knowledge-distiller"),
}

# lane → zone 反查表（花名册派生，勿手工维护第二份）
LANE_ZONE = {lane: zone for zone, lanes in ROSTER.items() for lane in lanes}

# 观测 lane → 编制内 lane 归并（2026-10-28 用户定稿）：dispute-judge 计入
# 质量裁决（judge）、repair 计入修复（code-fix）。
# 2026-11-01（add-arbiter-quality-display）新增 arbiter→judge：arbiter 是
# 「质量裁决」编制的执行面（与 dispute-judge→judge 同族），run 计数/成本/
# 在飞归属并入 judge 卡统一显示「质量裁决」，不再单独出「其他」卡。
# 消费面边界：组织网格聚合、spec 视图轮次、交付流水线在飞标记与执行
# 台账（aggregate_org/aggregate_spec_runs/aggregate_pipeline/
# aggregate_ledger 四处消费点）消费本表；时间线/拓扑屏保持原生
# agent_type（各有角色映射单源）的定稿口径不变。
LANE_ALIASES = {
    "dispute-judge": "judge",
    "repair": "code-fix",
    "arbiter": "judge",
}

# 时间窗（2026-10-28 时间下拉「今日/7 日/全量」）：today=UTC 日界起；
# 7d=近 7 天；all=未归档全部（仅活跃产物，无时间下界）。窗口同时约束
# 车道卡三格（run 计数/成功率/成本）与产品团队汇总；需求数量（活跃 SPEC）
# 与 14 日 sparkline 不随窗变。
WINDOW_TODAY = "today"
WINDOW_7D = "7d"
WINDOW_ALL = "all"
ORG_WINDOWS = (WINDOW_TODAY, WINDOW_7D, WINDOW_ALL)

# 静态汇报线（冻结结构）：planner→implementer、implementer→code-review、
# code-review→judge、code-fix→code-review。响应经 ``_edges_snapshot``
# 逐次深拷贝下发——外部改写响应只作用于拷贝，不污染常量（两次请求恒等）。
EDGES = (
    {"from": "planner", "to": "implementer"},
    {"from": "implementer", "to": "code-review"},
    {"from": "code-review", "to": "judge"},
    {"from": "code-fix", "to": "code-review"},
)


def edges_snapshot() -> list:
    """:data:`EDGES` 常量的逐条拷贝（响应下发单点；保持常量冻结）。"""
    return [dict(e) for e in EDGES]


# ── 交付流水线五列桶映射（specs「交付流水线派生」Requirement） ─────────────
# 桶映射 MUST 覆盖 core.state_machine.SpecStatus 全量（含侧挂 blocked）：
# drafted←{drafted, reviewing}（单证评审属需求阶段）；ready←{ready}；
# implementing←{implementing, bug-found, blocked}（侧挂暂停归在制列）；
# verifying←{implemented, testing, verified}；pushed←{done, pushed}
# （终态未归档仍为活跃 SPEC）。
PIPELINE_COLUMNS = (
    ("drafted", ("drafted", "reviewing")),
    ("ready", ("ready",)),
    ("implementing", ("implementing", "bug-found", "blocked")),
    ("verifying", ("implemented", "testing", "verified")),
    ("pushed", ("done", "pushed")),
)

_STATUS_TO_COLUMN = {
    status: col for col, statuses in PIPELINE_COLUMNS for status in statuses
}

# 台账行数上限（specs「执行台账派生」Requirement：最近 50 条）
LEDGER_CAP = 50

# 在飞 run 状态（与 collab_graph.IN_FLIGHT_STATUSES 同口径：classify_run 的
# 非终态读侧枚举——running=末行非终态事件、empty=零事件产物；get_runs 的
# stale 转换已把停更尸体剔除，不进本枚举）
IN_FLIGHT_STATUSES = ("running", "empty")

# 在飞验证新鲜窗（add-command-center-verify-stats）：verify-progress 进度
# 摘要 mtime 判在飞的独立常量，对齐 admin_monitor 孤儿判定阈值
# （DEFAULT_ORPHANED_STATE_THRESHOLD_MINUTES=15）——单场景长批间隔实测
# 4-5 分钟（verify-activity-signal 既有实证），15 分钟防假阴性。在飞是
# 「当下」状态，与窗口参数无关。
VERIFY_INFLIGHT_FRESHNESS = timedelta(minutes=15)

# spec/archive/ 目录名日期前缀：``YYYY-MM-DD-<name>``（archive_spec 的落位
# 形态）；<name> 允许含连字符（首个日期段后全为 SPEC 名）
_ARCHIVE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)$")

# usage 四分项键（tokens 合计口径，与 compute_run_cost 的四分项一致）
_USAGE_TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


# ── 窗口工具（7×24h UTC 滚动窗，锚定当前时刻） ───────────────────────────


def _now_utc(now=None) -> datetime:
    """测试可注入的当前时刻归一（aware UTC）。

    ``now`` 缺省 → 真实当前时刻；float/int 按 epoch 秒；datetime 原样
    （naive 按 UTC 钉住）。与 run_activity 的 ``now`` 注入参数同动机。
    """
    if now is None:
        return timelib.now_utc()
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return timelib.from_epoch(float(now))


def _parse_ts(value) -> "datetime | None":
    """ISO 串 → aware UTC；缺失/解析失败返回 None（排序键按失败垫底处理）。"""
    if not value:
        return None
    return timelib.parse_ts(str(value))


# 排序垫底键共享表达：解析失败/缺失的时间戳统一垫到 datetime.min UTC（早于
# 一切真实时刻）。pipeline 在飞归属/ledger 台账倒序/inbox created 倒序同一
# 常量（code-review item 45f9386e1347：原先 pipeline 在 spec 循环体内逐迭代
# 重建 _start_key 闭包，垫底键三处各写一遍）。
_DT_SORT_FLOOR_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _run_started_dt(r) -> datetime:
    """run 开始时间排序键：_parse_ts 解析失败/缺失垫底（:data:
    `_DT_SORT_FLOOR_UTC`）。aggregate_pipeline 在飞归属取最新（max）与
    aggregate_ledger 开始时间倒序共用同一排序语义。"""
    return _parse_ts(r.get("started")) or _DT_SORT_FLOOR_UTC


def _run_files_since(proot: Path, since_epoch: float) -> list:
    """mtime 粗筛入窗 run 产物（design D3：窗口外文件不读内容）。

    产物 mtime = run 终止/最后写入时刻 ≥ 启动时刻——mtime 早于窗口起点的
    run 必然已在窗内结束，其内容无需参与窗口聚合。含活跃目录与 archive/
    归档副本；``<run_id>.dsh-events.jsonl`` 旁路 dump 不是 run 产物，按
    get_runs 同款 stem 后缀排除。
    """
    runs_dir = Path(proot) / ".fenix" / "runs"
    kept: list = []
    for d in (runs_dir, runs_dir / "archive"):
        try:
            entries = list(d.glob("*.jsonl"))
        except OSError:
            continue
        for p in entries:
            if p.stem.endswith(".dsh-events"):
                continue
            try:
                if p.stat().st_mtime >= since_epoch:
                    kept.append(p)
            except OSError:
                continue
    return kept


def _probe_is_dir(path: Path) -> bool:
    """``Path.is_dir()`` 的 OSError 容错探测（code-review item 746deda55483）。

    pathlib 的 ``is_dir()`` 只吞 ENOENT/ENOTDIR/EBADF/ELOOP，EACCES/EIO 会
    上抛：目录可读但缺执行权限（如 mode 0400）时 ``iterdir()`` 可成功而
    逐条 stat 抛 PermissionError，沿 aggregate_org/aggregate_kpi 穿透成
    500，违背本模块「脏产物不冒异常、不中断聚合」口径。与
    ``_run_files_since`` 的 glob/stat 降级同款：探测失败按 False 处理
    （该条目跳过），使 iterdir 列表构建、逐条目录探测与 report.json
    stat 三处降级口径一致。
    """
    try:
        return path.is_dir()
    except OSError:
        return False


def _window_runs(proot: Path, since_epoch: float, include_archive: bool = True) -> list:
    """入窗 run 行（get_runs 既有元数据口径：status/started/duration/
    agent_type/spec；live+archive 同 stem 活跃副本优先去重）。本模块消费方
    均传 include_archive=True（终态 run 移入 runs/archive/ 后仍须入窗，
    归档扫描恒开）；include_archive=False 仅收紧为活跃产物，「全量=未
    归档」窗的未归档语义由调用方按 archived_names 剔除实现（见
    aggregate_org），而非关闭归档扫描。"""
    files = _run_files_since(proot, since_epoch)
    if not files:
        return []
    import core.dashboard.data as _facade

    return _facade.get_runs(proot, None, include_archive=include_archive, files=files)


# ── 成本口径（复用 timeline 既有成本单点） ───────────────────────

# 已留痕过的脏 usage 值形态（str 截断为键；防逐 run/逐端点 debug 刷屏）。
# 容量封顶（code-review item 4eb66851fc94）：长驻 daemon 下互不相同脏值
# 形态只增不减构成慢性内存增长，超限后放弃后续留痕（不整体清空——防刷屏
# 语义不因反复重置被打穿；条目本身无消费方，仅 debug 去重）。
_COERCE_INT_LOGGED: set = set()
_COERCE_INT_LOGGED_CAP = 256


def _coerce_int(value) -> int:
    """usage 分项容错整数转换（读侧 MUST NOT 500 契约，code-review item
    7160f2bb14fe）：None/空按 0；非数值形态（LLM 产物手改/脏写如
    "12,345"、"nan"）按 0 计，同一值形态仅 debug 留痕一次（留痕集合容量
    封顶见 :data:`_COERCE_INT_LOGGED_CAP`）。"""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if value is None or value == "":
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError：非有限浮点（json.loads 默认接受 Infinity 字面量），
        # 与 code_review._line_key 同款容错口径
        key = str(value)[:64]
        if (
            key not in _COERCE_INT_LOGGED
            and len(_COERCE_INT_LOGGED) < _COERCE_INT_LOGGED_CAP
        ):
            _COERCE_INT_LOGGED.add(key)
            logger.debug(
                "command_center: non-numeric usage value %r coerced to 0", value
            )
        return 0


# 尾窗洞察派生量 memo（code-review item a29aeedd44e2）：run_tail_insights 的
# (llm marker, usage) 按 (path, mtime_ns, size) 缓存——KPI/组织网格/台账三处
# 聚合对窗内每条 run 逐条尾读（64KB 起、marker 回扫上限 4MB），终态产物键
# 永不变化可长缓存，在飞产物追加即换键重读（无需终态判定）。缓存只存文件
# 派生量，计价表 billing 不入键——compute_run_cost 每次按当请求计价表现算，
# 计费配置变更即时生效不被缓存钉死。容量封顶 FIFO 同 runs._RUN_META_CACHE
# 口径（GIL 保护下并发双算无害）。
_RUN_TAIL_MEMO: dict = {}
_RUN_TAIL_MEMO_MAX = 8192


def _run_cost_and_tokens(proot: Path, run_id: str, billing: dict) -> tuple:
    """单 run (cost, tokens)：run_tail_insights → compute_run_cost 既有口径。

    cost：按计价表现算，不可计价（无 usage/卡片关闭/无匹配价格行）为 None；
    tokens：result 事件 usage 四分项合计（分项经 :func:`_coerce_int` 容错，
    脏值不拖垮聚合端点），usage 缺失为 None。尾读派生量（llm marker/usage）
    按 (path, mtime_ns, size) memo（:data:`_RUN_TAIL_MEMO`），同产物未变即
    零尾读；cost 仍按当请求 billing 现算。
    """
    import core.dashboard.data as _facade

    run_file = _facade.resolve_run_file(proot, run_id)
    stat_key = None
    try:
        st = run_file.stat()
        stat_key = (str(run_file), st.st_mtime_ns, st.st_size)
        derived = _RUN_TAIL_MEMO.get(stat_key)
    except OSError:
        derived = None
    if derived is None:
        insights = _facade.run_tail_insights(run_file)
        derived = (insights.get("llm") or "", insights.get("usage"))
        if stat_key is not None:
            if len(_RUN_TAIL_MEMO) >= _RUN_TAIL_MEMO_MAX:
                # code-review item f221ef83e739：next(iter(...)) 是对共享模块级
                # dict 的活迭代，并发请求线程同刻插入新键（触发扩容）可抛
                # RuntimeError，沿 _run_cost_and_tokens 穿透聚合端点整体 500。
                # 冲突时跳过本轮逐出（暂超上限一条，下轮收敛），对齐
                # quality_gates.py 同款防护（item da411411c317）。
                try:
                    _RUN_TAIL_MEMO.pop(next(iter(_RUN_TAIL_MEMO)), None)
                except RuntimeError:
                    pass
            _RUN_TAIL_MEMO[stat_key] = derived
    llm_marker, usage = derived
    model, provider = _facade.split_llm_marker(llm_marker)
    cost = _facade.compute_run_cost(usage, model, provider, billing)
    tokens = None
    if isinstance(usage, dict):
        tokens = sum(_coerce_int(usage.get(k)) for k in _USAGE_TOKEN_KEYS)
    return cost, tokens


def _gateway_health(proot: Path) -> dict:
    """网关配置态只读派生（单项目）：configured 布尔 + 已配置 provider 数。

    复用 read_effective_config 既有项目配置只读读取路径；「已配置」按
    provider 卡片声明齐备（name/baseurl/apikey/model 四要素非空）判定。
    MUST NOT 调用 core.dashboard.llm_health（按需主动探测工具，本模块
    零网络探测）。
    """
    import core.dashboard.data as _facade

    try:
        providers = (_facade.read_effective_config(proot).get("llm") or {}).get(
            "providers"
        ) or []
    except Exception:  # noqa: BLE001 —— 配置读失败按未配置容错（fail-open）
        return {"configured": False, "providers": 0}
    n = 0
    for p in providers:
        if (
            isinstance(p, dict)
            and p.get("name")
            and p.get("baseurl")
            and p.get("apikey")
            and p.get("model")
        ):
            n += 1
    return {"configured": n > 0, "providers": n}


def _scoped_projects(registry_projects, project=None) -> list:
    """聚合数据范围项目清单：project 显式指定时仅保留同名项目（fixture 也
    照常聚合）；缺省滤掉 exists=False 的未就绪项目。"""
    out = []
    for p in registry_projects or []:
        name = p.get("name")
        if not name:
            continue
        if project is not None and name != project:
            continue
        if project is None and not p.get("exists"):
            continue
        out.append(p)
    return out


def _echo_projects(registry_projects) -> list:
    """响应 ``projects`` 回显全集（筛选收窄前的聚合范围内项目名序）。

    与 collab-graph 注入模式同源；流水线屏的项目筛选下拉以它为数据源
    （specs「交付流水线派生」Scenario：筛选后 projects 仍为全集）。""" 
    return [p.get("name") for p in (registry_projects or []) if p.get("name")]


# ── KPI 四指标（GET /api/command-center/kpi 数据源） ──────────────────────


def aggregate_kpi(registry_projects, project=None, *, now=None) -> dict:
    """跨项目 KPI 四指标 + 网关配置态（specs「KPI 四指标派生」Requirement）。

    四项口径（7×24h UTC 滚动窗，锚定当前时刻；MUST NOT 引入其他口径）：

    1. ``delivered_specs_7d``：spec/archive/ 目录名日期前缀落窗的归档 SPEC
       数 + 活跃 STATE.md status=pushed 条目数，按 SPEC 名跨两源去重
       （项目内去重；「历史 pushed 无终态时间戳」混入口径为 design 风险节
       明示接受项，不做时间戳猜测）；
    2. ``human_intervention_rate_7d``：窗内 handled_at 落窗的人工处置
       escalation 数 ÷ 窗内终态 run 数（人工路径=alert-resolve 与「标记已
       处理」，auto-self-heal 收口的 SIGNAL 不计——AdminStore.read_all
       全量读后按 _resolved_records 同源口径过滤，不走展示切片）；分母
       0 → null；
    3. ``run_success_rate_7d``：窗内终态 success（classify_run=done）数 ÷
       窗内终态（done + error）数；分母 0 → null；
    4. ``cost_per_spec_7d``：窗内 run 成本合计（run_tail_insights →
       compute_run_cost 既有成本口径，不可计价 run 不贡献）÷
       delivered_specs_7d；分母 0 → null；窗内无任一 run 可计价 → null
       （对齐 aggregate_org 的全未计价 → None 红线口径）。

    ``now`` 仅测试注入（冻结当前时刻）。
    """
    import core.dashboard.data as _facade

    now_dt = _now_utc(now)
    win_start = now_dt - timedelta(days=7)
    win_start_epoch = win_start.timestamp()
    now_epoch = now_dt.timestamp()

    delivered_total = 0
    terminal_7d = 0
    success_7d = 0
    failed_7d = 0
    cost_total = 0.0
    cost_priced = False  # 窗内是否有任一 run 计价（对齐 lane 卡 cost_priced 门）
    human_interventions = 0
    gateway = {"configured": False, "providers": 0}
    projects_out = _echo_projects(registry_projects)

    for p in _scoped_projects(registry_projects, project):
        name = p["name"]
        proot = Path(p["path"])

        # ① delivered：窗内归档目录名日期前缀 + 活跃 pushed，按 SPEC 名去重
        delivered = _delivered_spec_names(proot, win_start, now_dt)
        for spec_name, entry in _facade.parse_state(proot).items():
            if entry.get("status") == "pushed":
                delivered.add(spec_name)
        delivered_total += len(delivered)

        # ② 终态 run 计数（窗内）
        rows = _window_runs(proot, win_start_epoch)
        for r in rows:
            st = r.get("status")
            if st in ("running", "empty", "stale"):
                continue  # 非终态（stale 为读侧兜底枚举，不计终态）
            terminal_7d += 1
            if st == "done":
                success_7d += 1
            elif st == "error":
                failed_7d += 1

        # ④ 窗内成本合计（复用既有成本口径；不可计价 run 不贡献）
        billing = _facade.load_billing_config(proot)
        if billing:
            for r in rows:
                cost, _tok = _run_cost_and_tokens(proot, r["run_id"], billing)
                if cost is not None:
                    cost_total += cost
                    cost_priced = True

        # ② 人工处置 escalation（handled 且 kind=escalation；auto-self-heal
        # 收口的 SIGNAL、auto-exec 机器闭环的 handled_by=auto-policy 均不计，
        # 与 _merge_auto_exec_fields「executed 徽标与人工闭环不混同」对齐）。
        # 分子统计不走 get_resolved_alerts 展示切片
        # （先过滤后 [:limit]，已解决记录积累超限时窗内条目被静默低估）：
        # 直接 AdminStore.read_all 全量读后按 _resolved_records 同源口径
        # 过滤，再按 handled_at 落窗计数（code-review item bdb78a42b473）。
        try:
            from core.admin_auto_exec import AUTO_POLICY_ACTOR
            from core.admin_store import AdminStore, ESCALATION

            for rec in AdminStore(proot).read_all():
                if not rec.get("handled") or rec.get("kind") != ESCALATION:
                    continue  # 未处理条目与自愈收口 SIGNAL 不计人工介入
                if str(rec.get("handled_by") or "") == AUTO_POLICY_ACTOR:
                    continue  # auto-exec 机器闭环（grace 窗自动执行）非人工介入
                handled_at = _parse_ts(rec.get("handled_at"))
                if handled_at is not None and win_start <= handled_at <= now_dt:
                    human_interventions += 1
        except Exception:  # noqa: BLE001 —— 告警读失败不拖垮 KPI 聚合
            logger.exception("command_center kpi: resolved alerts read failed: %s", name)

        # 网关配置态（跨项目累计 provider 数；任一项目已配置即 configured）
        gh = _gateway_health(proot)
        gateway["providers"] += gh["providers"]
        gateway["configured"] = gateway["configured"] or gh["configured"]

    denom_rate = terminal_7d
    denom_success = success_7d + failed_7d
    return {
        "project": project,
        "projects": projects_out,
        "delivered_specs_7d": delivered_total,
        "human_intervention_rate_7d": (
            round(human_interventions / denom_rate, 6) if denom_rate else None
        ),
        "run_success_rate_7d": (
            round(success_7d / denom_success, 6) if denom_success else None
        ),
        # 全未计价（计价表未配置/窗内 run 全不可计价）→ None，杜绝「$0.00/spec」
        # 假零，与 aggregate_org 的全未计价红线口径对齐（code-review item 982f3a108e92）
        # [fenix-ignore:937217517372] cost_priced 标志 + 未计价返回 None 已在此落地，本条重报不成立
        "cost_per_spec_7d": (
            round(cost_total / delivered_total, 6)
            if delivered_total and cost_priced
            else None
        ),
        "gateway_health": gateway,
    }


def _delivered_spec_names(proot: Path, win_start: datetime, now_dt: datetime) -> set:
    """spec/archive/ 下日期前缀落窗的归档 SPEC 名集合（day 粒度入窗）。

    口径取舍（code-review item 7de6ddfee1ed，明示接受）：归档目录名日期
    前缀沿用 archive_spec 落位的 time.strftime 本地日期惯例，而窗口边界
    （win_start/now_dt）为 UTC 派生——日界附近本地与 UTC 日期可差一天，
    窗口边界 8 小时内的归档存在一天级入窗偏差。既有口径即「本地日期前缀
    按自然日入窗」：7 天窗按天粒度入窗，影响仅限边界日；不做归档目录
    mtime 与窗口边界的二次比对校验。
    """
    names: set = set()
    archive_root = proot / "spec" / "archive"
    try:
        entries = list(archive_root.iterdir())
    except OSError:
        return names
    for d in entries:
        m = _ARCHIVE_PREFIX_RE.match(d.name)
        if not m:
            continue
        if not _probe_is_dir(d):
            # 归档落位形态是整目录 rename；带日期前缀的散落文件（人工备份/
            # 压缩包等）不算已交付 SPEC（code-review item 0e9c1f83f31e）
            continue
        try:
            day = datetime.strptime(m.group(1), "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            continue
        if win_start.date() <= day.date() <= now_dt.date():
            names.add(m.group(2))
    return names


# ── 组织网格（GET /api/command-center/org 数据源） ────────────────────────


# 终态轮 report.json 解析 memo（code-review item 17259c0588e8）：解析结果按
# (path, mtime_ns, size) 缓存——window=all（win_start is None）无 mtime 粗筛，
# org 请求每次全量重读正文（现场 448 份 report.json 合计约 20MB）构成重复
# IO。report.json 为原子覆盖写（fs_ops.atomic_write_json），每轮落盘即换键，
# 无需失效钩子；确定性跳过结果（脏 JSON/缺 timestamp/summary 形态不符）按
# 同键缓存 None（原子替换保证读者不见半截内容，解析失败对该文件版本是终
# 局），读失败（OSError，可能瞬时）不缓存保持现读。容量封顶 FIFO 同
# runs._RUN_META_CACHE 口径。
_VP_REPORT_MEMO: dict = {}
_VP_REPORT_MEMO_MAX = 4096
# 哨兵：区分「未缓存」与「已缓存为确定性跳过」（None 表跳过）
_VP_MEMO_MISS = object()


def _verify_progress_stats(proot, archived_names, win_start, now_dt) -> dict:
    """verify-progress 读侧聚合（add-command-center-verify-stats 1.1，纯函数）。

    新版三段验证流水线（planner-plan 出题 → VerifyEngine 进程内执行 →
    planner-judge 判定）全程不产 ``verify-`` 前缀 run 文件，验证活动只能
    从 ``<proot>/.fenix/verify-progress/`` 读侧聚合。只认两类产物形态：

    - ``<spec>/report.json``——终态验证轮（shape ``{spec, timestamp,
      summary: {total, passed, warnings, failed, errors}}``，每轮
      ``fs_ops.atomic_write_json`` 原子覆盖、无轮次历史，同 SPEC 多轮仅
      代表最新轮）；
    - 同名 ``<spec>.json``——进度摘要（shape ``{total, done, current}``，
      验证执行期逐场景高频重写的在飞信号）。

    返回 ``{"terminal": [(ts_dt, errors)], "inflight": [(mtime_dt, spec)]}``：

    - ``terminal``：每有效终态轮一条（timestamp→aware UTC、summary.errors
      计数）；窗口过滤（runs/success 折算）与活动落桶由调用方按 run 同款
      语义折算，本函数只负责产物判定；
    - ``inflight``：进度摘要 ``done < total`` 且 mtime 落
      :data:`VERIFY_INFLIGHT_FRESHNESS` 新鲜窗的在飞条目（排序值取 mtime）。

    已归档 SPEC（``archived_names``）两类产物全窗剔除（归档 SPEC 是完结
    历史，与 run 剔除口径一致）。report.json 先 stat mtime 粗筛再读正文
    （同 ``_window_runs`` 口径：today/7d 窗 mtime 早于 14 日界不读正文，
    window=all 不限——现场 448 份 report.json 合计约 20MB，逐请求全量重读
    不可接受，故终态轮解析另按 (path, mtime_ns, size) memo 化，见
    :data:`_VP_REPORT_MEMO`）；进度摘要单行小文件、mtime
    即在飞信号，恒读。目录内其余产物（spec 目录内 ``parallel_plan.json``/
    ``impl-result.json``/``screenshots/``、顶层杂项 ``.yml`` 等）忽略；
    脏 JSON/缺 timestamp/summary 跳过该 SPEC，不冒异常、不中断聚合。
    """
    out: dict = {"terminal": [], "inflight": []}
    vp_dir = Path(proot) / ".fenix" / "verify-progress"
    try:
        entries = list(vp_dir.iterdir())
    except OSError:
        return out
    # mtime 粗筛下界：today/7d 窗=14 日界（sparkline 口径上限，与
    # aggregate_org 的 scan_epoch 同值）；window=all（win_start is None）不限
    scan_epoch = 0 if win_start is None else (now_dt - timedelta(days=14)).timestamp()
    fresh_deadline = now_dt - VERIFY_INFLIGHT_FRESHNESS
    for entry in entries:
        name = entry.name
        if name.startswith("."):  # 原子写 tmp 残留等隐藏文件
            continue
        if _probe_is_dir(entry):
            # 终态轮：`<spec>/report.json`（spec 目录内其余产物忽略）
            spec = name
            if archived_names and spec in archived_names:
                continue
            report_path = entry / "report.json"
            try:
                st = report_path.stat()
            except OSError:
                continue
            if scan_epoch and st.st_mtime < scan_epoch:
                continue
            memo_key = (str(report_path), st.st_mtime_ns, st.st_size)
            parsed = _VP_REPORT_MEMO.get(memo_key, _VP_MEMO_MISS)
            if parsed is _VP_MEMO_MISS:
                try:
                    body = json.loads(report_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError):
                    continue  # 读失败不缓存（可能瞬时），下轮现读
                except (json.JSONDecodeError, RecursionError):
                    # 脏 JSON 属确定性损坏（code-review item 054c24fe1de2）：与
                    # 模块头注释口径对齐按 memo_key 缓存 None，免持续损坏文件
                    # 逐请求重读整文件正文。RecursionError（超深嵌套，非
                    # JSONDecodeError 子类）同属确定性损坏，一并归入缓存 None
                    # 分支（item f64a4d18f5cc）
                    body = None
                parsed = None
                if isinstance(body, dict) and isinstance(body.get("summary"), dict):
                    ts_dt = _parse_ts(body.get("timestamp"))
                    if ts_dt is not None:
                        parsed = (ts_dt, _coerce_int(body["summary"].get("errors")))
                if len(_VP_REPORT_MEMO) >= _VP_REPORT_MEMO_MAX:
                    # code-review item 1c551aa14bb5：同 _RUN_TAIL_MEMO 逐出段
                    # 缺 RuntimeError 防护，异常沿 _verify_progress_stats 穿透
                    # aggregate_org 使组织网格整体 500 而非单 SPEC 跳过。
                    # 冲突时跳过本轮逐出（暂超上限一条，下轮收敛）。
                    try:
                        _VP_REPORT_MEMO.pop(next(iter(_VP_REPORT_MEMO)), None)
                    except RuntimeError:
                        pass
                _VP_REPORT_MEMO[memo_key] = parsed
            if parsed is None:
                continue  # 确定性跳过（脏 JSON/缺 timestamp），缓存命中同跳
            out["terminal"].append(parsed)
        elif name.endswith(".json"):
            # 在飞信号：同名进度摘要（单行小文件恒读；非 .json 顶层杂项忽略）
            spec = name[: -len(".json")]
            if not spec or (archived_names and spec in archived_names):
                continue
            try:
                st = entry.stat()
                body = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError, RecursionError):
                # RecursionError：超深嵌套摘要（item f64a4d18f5cc），随损坏跳过
                continue
            if not isinstance(body, dict):
                continue
            mtime_dt = timelib.from_epoch(st.st_mtime)
            if (
                _coerce_int(body.get("done")) < _coerce_int(body.get("total"))
                and mtime_dt >= fresh_deadline
            ):
                out["inflight"].append((mtime_dt, spec))
    return out


def _new_lane_stat(lane: str, zone: str) -> dict:
    """车道卡统计骨架（编制内零 run 车道同款出卡）。计数器为窗口中性命名
    （runs/success/success_denom/cost），窗口语义由 aggregate_org 统一注入。"""
    return {
        "lane": lane,
        "zone": zone,
        "status": "idle",
        "runs": 0,
        "success": 0,
        "success_denom": 0,
        "cost": 0.0,
        "cost_priced": False,
        "duration": 0.0,  # 窗口内 run 时长合计（秒；get_runs duration_seconds 口径）
        "activity_14d": [0] * 14,
        "last_activity_dt": None,
        "inflight": [],  # [(started_dt, project, spec, run_id)]，归属取最新
    }


def aggregate_org(registry_projects, project=None, *, now=None, window=WINDOW_TODAY) -> dict:
    """组织网格数据（specs「组织网格数据派生」Requirement）。

    车道卡 = 花名册全量（零 run 也出卡）∪ 观测 lane（花名册外落「其他」
    分区）。卡片字段：lane/zone/status（working=存在在飞 run，复用 runs.py
    在飞判定口径）/runs（窗内计数，窗口见下）/success_rate（分母对齐
    aggregate_kpi ``run_success_rate_7d`` 同款口径 done/(done+error)）/
    cost/activity_14d（长度 14 按日计数恒 14 日口径，旧→新；mtime 粗筛入窗
    文件后按 started 落桶）/last_activity_ts/attributable（最近在飞 run 归属
    {project, spec} 或 null）/attributables（2026-10-29 多 spec 并行：在飞
    归属列表 [{project, spec, run_id}]，started 降序、同 (project, spec) 去
    重取最新；run_id 供点击 spec 名打开运行记录弹窗；空 run_id=在飞
    验证归属（verify-progress 读侧聚合，add-command-center-verify-stats：
    新版三段验证流水线不产 verify- run 文件，verifier 卡统计折入
    ``.fenix/verify-progress/`` 终态轮（runs 计 SPEC 数/errors 轮级执行
    口径）与在飞进度信号，显名不可点）。

    窗口 ``window``（2026-10-28 时间下拉）：today=UTC 日界起（默认）；
    7d=近 7 天；all=未归档全部（不限时间扫 live+归档 run 产物，剔除已归档
    SPEC 名下 run）。窗口同时约束 run 计数/成功率/成本、需求数量（按 SPEC
    created）与产品团队汇总；非法值防御性回落 today。

    响应携带 ``edges``（:data:`EDGES` 常量快照）、``projects`` 回显（与
    collab-graph 同一注入与筛选模式）、``summary``（产品团队汇总卡：需求数量
    =窗口内创建的活跃 SPEC 数；``specs``=同窗活跃 SPEC 名单
    ``[{project, spec}]``（add-command-center-spec-view 1.1，与 spec_count
    同循环同窗口径派生，created 新→旧、缺失垫底）；runs_total/duration_total/
    cost_total=窗口内全车道合计，时长为秒（run_metrics 指标口径，回退 mtime
    推算），全未计价 → None）与 ``window`` 回显。
    """
    import core.dashboard.data as _facade

    now_dt = _now_utc(now)
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    win7_start = now_dt - timedelta(days=7)
    win14_start = now_dt - timedelta(days=14)
    win14_epoch = win14_start.timestamp()
    if window not in ORG_WINDOWS:
        window = WINDOW_TODAY
    win_start = {
        WINDOW_TODAY: day_start,
        WINDOW_7D: win7_start,
        WINDOW_ALL: None,
    }[window]
    # 「全量=未归档」：不限时间扫全部 run 产物（终态 run 会移入 runs/archive/，
    # 故必须并入归档产物），并剔除已归档 SPEC（STATE.archive.md 清单）名下
    # 的 run；today/7d 仍扫 14 日文件（sparkline 口径上限，同时覆盖两窗起点）
    scan_epoch = 0 if window == WINDOW_ALL else win14_epoch

    stats: dict = {lane: _new_lane_stat(lane, zone) for lane, zone in LANE_ZONE.items()}
    projects_out = _echo_projects(registry_projects)

    for p in _scoped_projects(registry_projects, project):
        name = p["name"]
        proot = Path(p["path"])

        # verify-progress 折入先于 run 早退判定（add-command-center-verify-stats
        # 1.2）：run 产物为零或全部超 14 日粗筛外的项目仍须聚合验证活动——
        # `if not rows: continue` 早退不得短路 verify 折入。
        archived_names = set(_facade.parse_archived_state(proot))
        vstats = _verify_progress_stats(proot, archived_names, win_start, now_dt)
        vst = stats["verifier"]
        for ts_dt, errors in vstats["terminal"]:
            # runs 计「窗内有终态验证产物的 SPEC 数」（report.json 每轮原子
            # 覆盖、无轮次历史，同 SPEC 天然至多 1 条——读侧不造历史轮次）；
            # 成功率轮级执行口径：errors==0→done、errors>0→error 进既有分母，
            # 场景级 failed 是验证发现的产品缺陷（验证的产出而非执行的失败），
            # 不计入执行成功率分母
            if win_start is None or ts_dt >= win_start:
                vst["runs"] += 1
                vst["success_denom"] += 1
                if errors == 0:
                    vst["success"] += 1
            # 活动桶/last_activity 与 run 语义同口径（不随窗收窄，桶守卫 14 日）
            idx = 13 - (now_dt.date() - ts_dt.date()).days
            if 0 <= idx <= 13:
                vst["activity_14d"][idx] += 1
            if vst["last_activity_dt"] is None or ts_dt > vst["last_activity_dt"]:
                vst["last_activity_dt"] = ts_dt
        for mtime_dt, spec in vstats["inflight"]:
            # 在飞验证归属：空 run_id 形态（在飞验证无 run 文件，点击 spec 名
            # 不可开运行记录弹窗——前端 OrgGrid 空 run_id 禁点兜底既有先例）；
            # 排序值取进度文件 mtime；在飞条目不计入 runs/success_rate/活动桶
            # （终态产物才计）
            vst["inflight"].append((mtime_dt, name, spec, ""))
        rows = _window_runs(proot, scan_epoch, include_archive=True)
        if not rows:
            continue
        billing = _facade.load_billing_config(proot)
        for r in rows:
            # fix-distill-observation-gaps 1.1：豁免判定须在剔除检查点取 raw
            # agent_type（现行代码剔除在前、LANE_ALIASES 归一在后，不得因
            # 重排序引入行为变化——归档名 run 原本进不了 lane 统计，挪后会让
            # 蒸馏外的未知归档名 lane 冒出「其他」卡）。取出的 raw_lane 供
            # 下方归一复用（消除重复取值）。
            raw_lane = r.get("agent_type") or "agent"
            # 已归档 SPEC（STATE.archive.md 清单）名下的 run 全窗剔除——归档
            # SPEC 是完结历史，不进现役车道统计（含「全量=未归档」窗）。
            # fix-distill-observation-gaps 1.1：knowledge-distiller lane 豁免——
            # 蒸馏 run 的 spec 段由派发名直出（push 触发时代以原始 SPEC 名
            # 派发，剥段结果与清单键全等），SPEC 归档后剔除会把蒸馏 run 在
            # 全部窗口静默吞掉（蒸馏是现役知识运营活动，非归档 SPEC 的完结
            # 实现过程）；豁免按 raw lane 判定、与 spec 段名形态无关。
            if (
                archived_names
                and raw_lane != "knowledge-distiller"
                and str(r.get("spec") or "") in archived_names
            ):
                continue
            lane = LANE_ALIASES.get(raw_lane, raw_lane)
            st = stats.get(lane)
            if st is None:
                # 花名册外观测 lane：落「其他」分区（花名册外车道不丢）
                st = stats[lane] = _new_lane_stat(lane, OTHER_ZONE)
            started = _parse_ts(r.get("started"))
            if started is not None:
                if win_start is None or started >= win_start:
                    st["runs"] += 1
                    st7 = r.get("status")
                    # 成功率分母对齐 aggregate_kpi run_success_rate_7d 同款
                    # 口径：done/(done+error)；cancelled/interrupted 等其他
                    # 终态不计入分母，避免同名指标双口径
                    if st7 == "done":
                        st["success"] += 1
                        st["success_denom"] += 1
                    elif st7 == "error":
                        st["success_denom"] += 1
                    # run 时长（秒；优先 run_metrics 指标日志，回退 mtime 推算）。
                    # 读侧容错对齐 usage（MUST NOT 500 契约，code-review item
                    # d3beea393747）：裸 float() 遇脏值会把 ValueError 拖到 org
                    # 端点，按 0 计并 debug 留痕；不走 _coerce_int——时长为秒
                    # 浮点（_logged_run_duration 产型 float），整型转换截亚秒
                    try:
                        dur = float(r.get("duration_seconds") or 0)
                    except (TypeError, ValueError, OverflowError):
                        dur = 0.0
                        logger.debug(
                            "command_center: non-numeric duration value %r"
                            " coerced to 0",
                            r.get("duration_seconds"),
                        )
                    # 非有限浮点（"nan"/"1e999" 串与 JSON Infinity 字面量均
                    # 不抛异常直通）按 0 计，对齐 _coerce_int 的非有限防护
                    # 口径，防脏值累加污染 duration_total 下发非法 JSON
                    if math.isfinite(dur):
                        st["duration"] += dur
                    else:
                        logger.debug(
                            "command_center: non-finite duration value %r"
                            " coerced to 0",
                            r.get("duration_seconds"),
                        )
                    # 成本（窗内 run；计价表存在才读产物尾窗，未计价不贡献）
                    if billing:
                        cost, _tok = _run_cost_and_tokens(proot, r["run_id"], billing)
                        if cost is not None:
                            st["cost"] += cost
                            st["cost_priced"] = True
                # 14 日活动桶：旧→新，index 13 = 今天（UTC 日界）
                idx = 13 - (now_dt.date() - started.date()).days
                if 0 <= idx <= 13:
                    st["activity_14d"][idx] += 1
                if st["last_activity_dt"] is None or started > st["last_activity_dt"]:
                    st["last_activity_dt"] = started
            if r.get("status") in IN_FLIGHT_STATUSES:
                st["inflight"].append(
                    (started, name, str(r.get("spec") or ""), str(r.get("run_id") or ""))
                )

    # 需求规划（planner）派生口径（2026-10-28 用户定稿）：每个需求固定计 1 次
    # 需求规划派发，代表 /fenix-new 时 AI 与人类讨论的过程——不消费真实
    # planner- run 产物（Fenix Harness 需求人工提，该车道零真实派发）。窗口口径与
    # 需求数量一致（按 SPEC created）。
    spec_count = 0
    specs_list: list = []
    for p in _scoped_projects(registry_projects, project):
        pname = p["name"]
        for spec_name, entry in _facade.parse_state(Path(p["path"])).items():
            created = _parse_ts((entry or {}).get("created"))
            if win_start is None or (created is not None and created >= win_start):
                spec_count += 1
                specs_list.append(
                    {"project": pname, "spec": spec_name, "_created": created}
                )
    # created 新→旧（缺失垫底）；stable 排序保持同刻项目遍历序。
    # add-command-center-spec-view 1.1：spec_count 统计循环同循环派生名单
    # （不另扫盘），窗口过滤与 created 缺失/脏值规则与 spec_count 完全同口径。
    specs_list.sort(
        key=lambda s: s["_created"] or _DT_SORT_FLOOR_UTC,
        reverse=True,
    )
    if "planner" in stats:
        stats["planner"]["runs"] = spec_count
        # 成功率固定 100%、成本固定 $0（2026-10-28 用户定稿）：规划为人机
        # 讨论派生计数，无失败语义、不计价。spec_count=0 时 denom=0 →
        # 成功率按红线显示「—」；cost_priced 置 True 使 0 成本按「$0.00」
        # 真实零显示（非「—」）。
        stats["planner"]["success"] = spec_count
        stats["planner"]["success_denom"] = spec_count
        stats["planner"]["cost_priced"] = True
        stats["planner"]["cost"] = 0.0
        # 时长随派生计数复位（观测循环累加的真实 planner run 时长不混入），
        # 避免「runs=派生计数、duration=真实观测」混口径卡片，并使
        # summary.duration_total 与派生计数对应；activity_14d/last_activity/
        # inflight/status 保留真实观测口径属有意行为——在飞与活动动向反映
        # 车道真实状态，不随人工派生计数抹除（code-review item 58c5d2886806）。
        stats["planner"]["duration"] = 0.0

    cards: list = []
    # 花名册序优先（zone 序 + 区内 lane 序），花名册外观测 lane 按名排序殿后
    roster_lanes = [lane for lanes in ROSTER.values() for lane in lanes]
    ordered = roster_lanes + sorted(
        (lane for lane in stats if lane not in LANE_ZONE)
    )
    for lane in ordered:
        st = stats[lane]
        inflight = st["inflight"]
        # 在飞归属列表（2026-10-29 多 spec 并行滚动显示）：spec/started 齐备
        # 才收（spec 段为空——admin/evo 等无 SPEC 车道——不可得）；run_id 可
        # 空（add-command-center-verify-stats 1.2：在飞验证无 run 文件，空
        # run_id 条目渲染为显名不可点；run 侧条目恒带 run_id 不受影响）；同
        # (project, spec) 去重取最新（瞬态重试多 run 同 spec），started 降序
        # （最新在前）。attributable 兼容字段保留旧形态（最新一条，无 run_id）。
        latest: dict = {}
        for started_dt, pname, spec, run_id in inflight:
            if not spec or started_dt is None:
                continue
            key = (pname, spec)
            prev = latest.get(key)
            if prev is None or started_dt > prev[0]:
                latest[key] = (started_dt, pname, spec, run_id)
        attributables = [
            {"project": pname, "spec": spec, "run_id": run_id}
            for _, pname, spec, run_id in sorted(
                latest.values(), key=lambda t: t[0], reverse=True
            )
        ]
        attributable = (
            {"project": attributables[0]["project"], "spec": attributables[0]["spec"]}
            if attributables
            else None
        )
        cards.append(
            {
                "lane": lane,
                "zone": st["zone"],
                "status": "working" if inflight else "idle",
                "runs": st["runs"],
                "success_rate": (
                    round(st["success"] / st["success_denom"], 6)
                    if st["success_denom"]
                    else None
                ),
                "cost": round(st["cost"], 6) if st["cost_priced"] else None,
                "activity_14d": st["activity_14d"],
                "last_activity_ts": (
                    st["last_activity_dt"].isoformat() if st["last_activity_dt"] else None
                ),
                "attributable": attributable,
                "attributables": attributables,
            }
        )

    # 分区输出保持 ROSTER 固定序，「其他」仅在有观测 lane 时出现
    zones: list = []
    for zone in (*ROSTER.keys(), OTHER_ZONE):
        zone_cards = [c for c in cards if c["zone"] == zone]
        if zone_cards:
            zones.append({"zone": zone, "cards": zone_cards})

    # 产品团队汇总（2026-10-28 用户追加「产品团队」卡数据源）：需求数量=
    # 窗口内创建的活跃 SPEC 数（parse_state created 时间过滤；created 缺失/
    # 脏值仅在全量窗计入）；运行总数/总成本=窗口内全车道合计（含 planner
    # 派生计数与派生 $0。code-review item 2246f2571d89 裁决定稿：planner 属
    # 花名册常驻卡（LANE_ZONE 预播种）且被上方派生口径强制 cost_priced=True/
    # cost=0.0，故 costs 恒非空、cost_total 永不为 None——这是有意口径：
    # 汇总卡恒显数值（真实车道全未计价时显 $0.00 而非「—」，与下游钉死的
    # 测试契约一致），「未计价 → None → 读侧红线」语义仅作用于车道卡自身）。
    runs_total = sum(c["runs"] for c in cards)
    costs = [c["cost"] for c in cards if c["cost"] is not None]
    duration_total = round(sum(st["duration"] for st in stats.values()), 1)

    return {
        "project": project,
        "projects": projects_out,
        "window": window,
        "summary": {
            "spec_count": spec_count,
            # add-command-center-spec-view 1.1：活跃 SPEC 名单（当前项目筛选
            # × 时间窗，与 spec_count 同窗同循环派生）；纯增量键，既有消费
            # 零影响。仅 {project, spec} 条目形态下发（_created 内部排序键
            # 不出网）。
            "specs": [
                {"project": s["project"], "spec": s["spec"]} for s in specs_list
            ],
            "runs_total": runs_total,
            "duration_total": duration_total,
            "cost_total": round(sum(costs), 6) if costs else None,
        },
        "zones": zones,
        "edges": edges_snapshot(),
    }


# ── spec 视图轮次（GET /api/command-center/spec-runs 数据源） ─────────────


def aggregate_spec_runs(
    registry_projects, project, spec, *, now=None, window=WINDOW_TODAY
) -> dict:
    """spec 视图轮次聚合（add-command-center-spec-view 2.1，只读数据源）。

    ``project`` 必填（spec 所属项目，单项目寻址——路由层保证非空且已存在，
    本层按名收窄到唯一项目）、``spec`` 必填（SPEC 名，get_runs 的
    run_spec_part 全等精确归属既有口径）。``window`` today/7d/all，缺省
    today，非法值防御性回落 today（与 org 同规则）。

    轮次收集两步（全史编号 2026-10-30 用户定稿）：

    1. **全史定序**——不限窗收集该（LANE_ALIASES 归并后）车道 × 该 spec 的
       全部 run（扫 live+archive 全量产物，不套 org 的 14 日 mtime 粗筛；
       archived_names 剔除与 org 同口径，含 knowledge-distiller 豁免），按
       started 升序编 ``seq``（1=全史最早）；started 解析失败的行跳过
       （无排序键不硬造轮次、不占 seq，其余轮 seq 连续）。
    2. **窗内出列**——仅 started ≥ win_start（today=UTC 日界/7d）或全史
       （all）的轮进入响应，输出按 started 降序（最新在前）。

    每轮条目 ``{seq, run_id, started_ts, inflight}``；``inflight`` 为 run
    status ∈ :data:`IN_FLIGHT_STATUSES` 的读侧判定（编号口径与在飞判定
    单点在后端，前端零推导）。``lanes`` 花名册全量出列（零 run 车道也带
    ``rounds: []``，与 org 卡集合同序同全集：ROSTER 序 + 花名册外观测
    lane 殿后）。

    ``now`` 仅测试注入（冻结当前时刻，供 today/7d 窗口锚定）。
    """
    import core.dashboard.data as _facade

    if window not in ORG_WINDOWS:
        window = WINDOW_TODAY
    now_dt = _now_utc(now)
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    win_start = {
        WINDOW_TODAY: day_start,
        WINDOW_7D: now_dt - timedelta(days=7),
        WINDOW_ALL: None,
    }[window]

    scoped = _scoped_projects(registry_projects, project)
    proot = Path(scoped[0]["path"]) if scoped else None

    # ① 全史定序：单项目单 spec（get_runs spec 全等过滤 + 既有 memo 元数据），
    # archived_names 剔除同 org 口径（含 knowledge-distiller 豁免；选中的是
    # 活跃 SPEC 时天然无影响）。
    rounds_by_lane: dict = {}
    if proot is not None and spec:
        archived_names = set(_facade.parse_archived_state(proot))
        collected: list = []
        for r in _facade.get_runs(proot, spec, include_archive=True):
            raw_lane = r.get("agent_type") or "agent"
            # 已归档 SPEC 名下 run 剔除（与 aggregate_org 同款口径，code-review
            # item 80769c9cb17e 补齐同款豁免）：knowledge-distiller 豁免——蒸
            # 馏 run 的 spec 段由派发名直出，选中名已归档时无豁免会把该名下蒸
            # 馏轮次全部静默吞掉；spec 视图 spec 名经深链 URL 直达/API 可携带
            # 已归档名（前端隐式退出校验要等 org 数据到达后才触发，剔除发生
            # 在数据层），豁免按 raw lane 判定、与 spec 段名形态无关。
            if (
                archived_names
                and raw_lane != "knowledge-distiller"
                and str(r.get("spec") or "") in archived_names
            ):
                continue
            started = _parse_ts(r.get("started"))
            if started is None:
                continue  # 解析失败行跳过：不硬造轮次、不占 seq
            lane = LANE_ALIASES.get(raw_lane, raw_lane)
            collected.append((started, lane, r))
        collected.sort(key=lambda t: t[0])
        for seq, (started, lane, r) in enumerate(collected, start=1):
            rounds_by_lane.setdefault(lane, []).append(
                {
                    "seq": seq,
                    "run_id": str(r.get("run_id") or ""),
                    "started_dt": started,
                    "started_ts": r.get("started"),
                    "inflight": r.get("status") in IN_FLIGHT_STATUSES,
                }
            )

    # ② 花名册全量出列（ROSTER 序 + 观测 lane 殿后，org 卡集合同序同全集）
    # + 窗内出列（started 降序最新在前）。
    roster_lanes = [lane for lanes in ROSTER.values() for lane in lanes]
    ordered = roster_lanes + sorted(
        lane for lane in rounds_by_lane if lane not in LANE_ZONE
    )
    lanes_out: list = []
    for lane in ordered:
        in_win = [
            r
            for r in rounds_by_lane.get(lane, [])
            if win_start is None or r["started_dt"] >= win_start
        ]
        in_win.sort(key=lambda r: r["started_dt"], reverse=True)
        rounds = [
            {
                "seq": r["seq"],
                "run_id": r["run_id"],
                "started_ts": r["started_ts"],
                "inflight": r["inflight"],
            }
            for r in in_win
        ]
        lanes_out.append(
            {
                "lane": lane,
                "zone": LANE_ZONE.get(lane, OTHER_ZONE),
                "rounds": rounds,
            }
        )

    return {
        "project": project,
        "spec": spec,
        "window": window,
        "lanes": lanes_out,
    }


# ── 交付流水线（GET /api/command-center/pipeline 数据源） ─────────────────


def aggregate_pipeline(registry_projects, project=None, *, now=None) -> dict:
    """交付流水线五列看板（specs「交付流水线派生」Requirement）。

    跨项目收集活跃 SPEC（parse_state 既有读取路径），按 :data:
    `PIPELINE_COLUMNS` 桶映射归五列（覆盖 SpecStatus 全量）；卡片携带原生
    status，implementing 列卡存在在飞 run 时附 ``running``（lane + 开始
    时间，复用 get_runs 在飞判定口径）。未登记状态防御性跳过（debug 留痕）。
    """
    del now  # 预留：流水线无窗口口径（在飞判定用真实时刻）
    import core.dashboard.data as _facade

    columns = [{"key": key, "cards": []} for key, _statuses in PIPELINE_COLUMNS]
    col_by_key = {c["key"]: c for c in columns}
    projects_out = _echo_projects(registry_projects)

    for p in _scoped_projects(registry_projects, project):
        name = p["name"]
        proot = Path(p["path"])

        # 在飞 run 按 SPEC 归组（活跃目录产物即可：在飞 run 不可能已归档）
        inflight_by_spec: dict = {}
        for r in _facade.get_runs(proot):
            if r.get("status") not in IN_FLIGHT_STATUSES:
                continue
            inflight_by_spec.setdefault(str(r.get("spec") or ""), []).append(r)

        for spec_name, entry in _facade.parse_state(proot).items():
            status = entry.get("status")
            col_key = _STATUS_TO_COLUMN.get(status)
            if col_key is None:
                # 桶映射外状态（STATE 脏形态/state_machine 演进代差）：防御
                # 跳过不硬归列，debug 留痕
                logger.debug(
                    "command_center pipeline: unbucketed status %r (spec=%s)",
                    status,
                    spec_name,
                )
                continue
            card = {"project": name, "spec": spec_name, "status": status}
            if col_key == "implementing":
                runs = inflight_by_spec.get(spec_name) or []
                if runs:
                    latest = max(runs, key=_run_started_dt)
                    # 在飞 lane 经 LANE_ALIASES 归并（code-review item
                    # 3df182cc9d24）：与组织网格/spec 视图同口径，避免同一
                    # 指挥中心内车道命名跨卡漂移（repair vs code-fix 等）。
                    raw_lane = latest.get("agent_type") or "agent"
                    card["running"] = {
                        "lane": LANE_ALIASES.get(raw_lane, raw_lane),
                        "started_at": latest.get("started"),
                    }
            col_by_key[col_key]["cards"].append(card)

    return {
        "project": project,
        "projects": projects_out,
        "columns": columns,
    }


# ── 执行台账（GET /api/command-center/ledger 数据源） ─────────────────────


def aggregate_ledger(registry_projects, project=None, *, now=None) -> dict:
    """跨项目最近 50 条 run 台账（specs「执行台账派生」Requirement）。

    行字段：project/spec/lane/outcome（classify_run 口径，get_runs status
    同源）/duration/tokens/cost/started_at/trigger（调度/派发记录既有数据
    缺口——design 风险节明示口径允许 null，不硬造默认值）。tokens/cost 仅
    对入选的最近 LEDGER_CAP 条读产物尾窗（成本/tokens 既有口径），全量行
    只取 memo 化元数据。
    """
    del now  # 台账无窗口口径
    import core.dashboard.data as _facade

    merged: list = []
    billings: dict = {}
    proots: dict = {}
    projects_out = _echo_projects(registry_projects)
    for p in _scoped_projects(registry_projects, project):
        name = p["name"]
        proot = Path(p["path"])
        proots[name] = proot
        billings[name] = _facade.load_billing_config(proot)
        for r in _facade.get_runs(proot, None, include_archive=True):
            # lane 与组织网格/spec 视图/流水线同口径：or "agent" 兜底 +
            # LANE_ALIASES 归并（code-review item c5f4a151e0aa）——避免同
            # 一指挥中心内车道命名跨卡漂移（repair vs code-fix 等）。
            raw_lane = r.get("agent_type") or "agent"
            merged.append(
                {
                    "project": name,
                    "spec": str(r.get("spec") or ""),
                    "lane": LANE_ALIASES.get(raw_lane, raw_lane),
                    "outcome": r.get("status"),
                    "duration": r.get("duration_seconds"),
                    "started_at": r.get("started"),
                    "_started_dt": _parse_ts(r.get("started")),
                    "_run_id": r.get("run_id"),
                }
            )

    # 开始时间倒序（解析失败垫底），截最近 LEDGER_CAP 条
    merged.sort(
        key=lambda row: row["_started_dt"] or _DT_SORT_FLOOR_UTC,
        reverse=True,
    )
    merged = merged[:LEDGER_CAP]

    rows: list = []
    for row in merged:
        billing = billings.get(row["project"]) or {}
        cost = tokens = None
        if row["_run_id"]:
            # tokens 与计费开关无关（result 事件 usage 四分项，_run_cost_and_tokens
            # 内独立于计价匹配）：不得被 billing 卡片连带钳制；billing 为空时
            # compute_run_cost 直接判不可计价，cost 仍为 None（52d52862e75a）
            cost, tokens = _run_cost_and_tokens(
                proots[row["project"]], row["_run_id"], billing
            )
        rows.append(
            {
                "project": row["project"],
                "spec": row["spec"],
                "lane": row["lane"],
                "outcome": row["outcome"],
                "duration": row["duration"],
                "tokens": tokens,
                "cost": round(cost, 6) if cost is not None else None,
                "started_at": row["started_at"],
                # 调度/派发记录既有数据缺口：口径允许 null，不硬造默认值
                "trigger": None,
            }
        )

    return {
        "project": project,
        "projects": projects_out,
        "rows": rows,
    }


# ── 裁决收件箱（GET /api/command-center/inbox 数据源） ────────────────────


def aggregate_inbox(registry_projects, project=None, *, now=None) -> dict:
    """裁决收件箱只读装配（specs「裁决收件箱装配」Requirement）。

    收集未终态（get_unhandled_alerts 既有读取口径）且告警记录携带 choices
    快照的 admin_alerts 条目；``choices`` 只读告警记录内快照（MUST NOT 回
    读注册表演进态——add-human-adjudication-choices D2「历史告警不回写」语
    义）；``narrative`` 仅当告警已合并 narrative 槽位内容时携带（历史侧车
    报告或 arbiter 车道报告——consolidate-alerts-to-ops-page 3.2：调查叙事
    生成链退役，响应不携带 narrative_pending 字段，无槽位内容的卡不带该
    键）。按严重度降序、created_at 降序排列。纯装配：不新增裁决执行端点，
    执行复用既有 POST /api/alert-resolve。
    """
    del now  # 收件箱无窗口口径
    import core.dashboard.data as _facade

    projects_out = _echo_projects(registry_projects)
    cards: list = []
    for p in _scoped_projects(registry_projects, project):
        name = p["name"]
        proot = Path(p["path"])
        try:
            records = _facade.get_unhandled_alerts(proot)
        except Exception:  # noqa: BLE001 —— 单项目告警读失败不拖垮装配
            logger.exception("command_center inbox: alerts read failed: %s", name)
            continue
        for rec in records:
            choices = rec.get("choices")
            if not choices:
                continue  # 无 choices 快照的知情类告警不进收件箱
            card = {
                "id": rec.get("id"),
                "project": name,
                "spec": rec.get("spec"),
                "run_id": rec.get("run_id"),
                "kind": rec.get("kind"),
                "signal_type": rec.get("signal_type"),
                "severity": rec.get("severity"),
                # 快照逐字段透传（MUST NOT 回读注册表演进态）
                "choices": choices,
                "created_at": rec.get("created"),
            }
            # narrative 仅在历史侧车/arbiter 报告已合并时携带（无生成中语义）
            narrative = rec.get("narrative")
            if narrative:
                card["narrative"] = narrative
            cards.append(card)

    # 严重度降序 + created_at 降序：两次稳定排序（created 降序先排，严重度
    # 降序后排——同严重度内保持 created 降序）。created_at 解析为 datetime
    # 作排序键（code-review item 40ceb5838b90）：字典序仅在全部记录为同构
    # ISO 串时等价时序，'Z'/'+00:00'/naive 混存会同刻附近漂移；解析失败/
    # 缺失垫底，与 aggregate_ledger 的 _started_dt 排序口径对齐。
    cards.sort(
        key=lambda c: _parse_ts(c.get("created_at")) or _DT_SORT_FLOOR_UTC,
        reverse=True,
    )
    cards.sort(
        key=lambda c: SEVERITY_RANK.get(str(c.get("severity") or ""), 0), reverse=True
    )

    return {
        "project": project,
        "projects": projects_out,
        "cards": cards,
    }
