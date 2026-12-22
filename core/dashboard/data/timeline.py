"""core.dashboard.data.timeline — SPEC 生命周期时间轴（timeline 组）。

refactor-dashboard-data-module D3 分组：本模块承载时间轴重建职责域。
"""

import json
import re
from pathlib import Path

from core import timelib

# 生命周期序表（本模块私有副本，canonical 状态机在 core/state_machine.py 的
# SpecStatus/VALID_TRANSITIONS；单源上移属跨组改动，此处锚定同步纪律）：
# **state_machine 新增/更名生命周期状态必须同步此表（对齐 core/state_machine.py）**。
# 当前覆盖 SpecStatus.ALL 全集（含 0.5/2.5 半步与侧挂 blocked）。未登记状态由
# _lifecycle_backward 显式按前向处理，不依赖 .get(s, 9) 哨兵默认值的隐式语义
# ——否则新状态从其出发到已知状态的前向转移会因 frm=9 恒大于 to 被误判为
# 回退、时间轴误发「状态回退」文案（code-review item 91cde8241935）。
_LIFECYCLE_ORDER = {
    "drafted": 0,
    "reviewing": 0.5,
    "ready": 1,
    "implementing": 2,
    "bug-found": 2.5,
    "implemented": 3,
    "testing": 4,
    "verified": 5,
    # integrating（add-integration-verify D1）：verified 之后的集成验证阶段
    # （轮 passed 放行 done / 轮 failed 落 bug-found）——序位夹在 verified(5)
    # 与 done(6) 之间，verified→integrating 前向、integrating→done/bug-found
    # 方向判定正确
    "integrating": 5.5,
    "done": 6,
    "pushed": 7,
    # 侧挂暂停态（非链上生命周期步）：显式排全链之后（>pushed 7），逐转移位
    # 固化既有哨兵 9 语义——进入侧挂恒前向、侧挂退出到任一链上状态按回退
    # 呈现（tests/test_spec_timeline_name_isolation.py::
    # test_blocked_to_ready_still_backward 锁定的存量行为）
    "blocked": 8,
}


def _lifecycle_backward(frm: str, to: str) -> bool:
    """frm→to 是否为生命周期回退；frm/to 任一未登记状态显式按前向处理。

    废弃 .get(s, 9) 哨兵默认值的隐式判定：未登记状态不参与序比较、直接按
    前向返回 False——序表滞后于 state_machine 时方向不再误判（见
    _LIFECYCLE_ORDER 锚定注释）。
    """
    if frm not in _LIFECYCLE_ORDER or to not in _LIFECYCLE_ORDER:
        return False
    return _LIFECYCLE_ORDER[to] < _LIFECYCLE_ORDER[frm]


def _backtrack_reason(frm: str, to: str) -> str:
    """状态回退的规则兜底原因（Agent 记录的 error 优先，见 get_spec_timeline）。"""
    if to == "bug-found":
        return "验证发现 bug，退回修复"
    if frm == "testing" and to in ("implementing", "ready"):
        return "验证失败/中断，回退实现"
    if frm == "implemented" and to in ("implementing", "ready"):
        return "实现未通过，回退重做"
    # 不可达分支（防御保留）：仅有的两个调用点（get_spec_timeline 的 Transition
    # 路径与打回重建路径）均在 backward 守卫内，而 backward 按生命周期序严格
    # 小于判定，frm == to 时恒为 False——ready→ready 在时间轴数据流中到不了
    # 这里（该转移会被当作前向节点折叠、本文案不下发）。保留仅因本函数经
    # 门面公开导出、可被直接调用（特征测试锁定此返回值），非时间轴下发路径。
    if frm == "ready" and to == "ready":
        return "实现失败，重试"
    return "状态回退"


def _load_billing_config(project_root) -> dict:
    """从 llm.providers[i].billing 收集 per-provider 计价表（improve-provider-billing-config）。

    返回 {provider_name: {"enabled": bool, "prices": [...]}}——仅登记声明了 billing
    子对象且卡片开关开启的 provider（enabled 关闭的卡片不收集：表非空即等价于
    design D2 的「有任一开启卡片才进入计价分支」闸门，未开启卡片由匹配函数
    直接无表项 → None，计费关闭不下发 cost 字段）。读失败/旧形态（顶层
    llm.billing）/异常一律容错返回空表（fail-open 不计价不崩溃）。
    """
    try:
        # 跨组引用（config_admin 组的 read_effective_config）经门面延迟解析（D4）
        import core.dashboard.data as _facade

        _llm = _facade.read_effective_config(project_root).get("llm") or {}
        providers = _llm.get("providers") or []
    except Exception:
        return {}
    table: dict = {}
    for p in providers:
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        billing = p.get("billing")
        if not isinstance(name, str) or not name or not isinstance(billing, dict):
            continue
        # 形态异常（enabled 非布尔等）容错：跳过该卡片，不计价不崩溃
        if (
            "enabled" in billing
            and billing["enabled"] is not None
            and not isinstance(billing["enabled"], bool)
        ):
            continue
        if not billing.get("enabled"):
            continue
        prices = billing.get("prices")
        table[name] = {
            "enabled": True,
            "prices": prices if isinstance(prices, list) else [],
        }
    return table


def _iv_events_for_spec(project_root, spec_name: str) -> list:
    """集成验证轮次 → kind="integration-verify" 时间轴节点（add-integration-verify 3.2）。

    数据源：``.fenix/iv/<spec>/<轮次>.json`` 轮次台账 + round-<n>.progress.jsonl
    实时判词流（merged_round_view 读侧合并，运行中轮进度不依赖终态回写）。
    每轮独立节点，多轮并列按时间排序（_timeline_sort_key 精确时间第三键）。

    - 输出节点字段（对齐 admin 节点字段模式）：time=started_at、
      kind="integration-verify"、round、endpoint、trigger、flavor、elapsed、
      progress={done,total}、status、gate、scenario_source、reason；进行中轮另带
      current_scenario（当前执行中的场景名，见 _iv_current_scenario，无则不下发），
      另带 run_id / harness（轮次会话的 run 记录，运行记录控件复用面）。
    - 仅读轮次台账，不写不清理（台账生命周期归车道管）；读取异常 fail-open
      返回空列表，时间轴照常渲染既有节点（spec「integrating 状态 SPEC 在既有
      数据面读取不报错」）。
    - 台账损坏容错：read_rounds/merged_round_view 已逐条跳过损坏条目，这里
      不再叠加额外解析防线。
    """
    try:
        from core import integration_verify as iv_mod

        rounds = iv_mod.read_rounds(project_root, spec_name)
    except Exception:  # noqa: BLE001 — 台账联查失败不阻断时间轴
        return []
    if not rounds:
        return []
    nodes: list = []
    for r in rounds:
        try:
            view = iv_mod.merged_round_view(project_root, spec_name, r["round"]) or r
        except Exception:  # noqa: BLE001 — 单轮合并失败退化为台账原值
            view = r
        node = {
            "time": str(view.get("started_at") or ""),
            "kind": "integration-verify",
            "round": view.get("round"),
            "endpoint": str(view.get("endpoint") or view.get("expected_endpoint") or ""),
            "trigger": str(view.get("trigger") or ""),
            # 工位形态（add-iv-workstation-flavors）：旧台账缺字段按 windows
            "flavor": str(view.get("flavor") or "windows"),
            "elapsed": view.get("duration_seconds"),
            "progress": view.get("progress")
            if isinstance(view.get("progress"), dict)
            else {"done": 0, "total": 0},
            "status": str(view.get("status") or ""),
            "phase": str(view.get("phase") or ""),
            "gate": bool(view.get("gate")),
            "scenario_source": str(view.get("scenario_source") or ""),
            "reason": str(view.get("reason") or ""),
            # 轮次会话的 run 记录（用户指令 2026-12-14「用『查看运行记录』控件显示
            # agent 过程」）：run_id 交给前端复用运行记录控件；harness 同步下发
            # （品牌投影 HarnessBrandProvider 与普通 run 节点同口径）
            "run_id": iv_mod.round_run_id(str(spec_name), int(view.get("round") or 0)),
            "harness": "claude",
        }
        # 失败于场景 N 注记（spec「多轮并列」失败节点形态）：首个 fail 判词
        # 的场景序号；无判词（infra 失败等）省略字段
        # verdicts 与 progress 同款类型守卫：台账手改/部分写入成标量时按空
        # 判词处理，保持本函数 fail-open 口径一致（迭代标量会抛 TypeError
        # 穿透 get_spec_timeline 成 500）
        verdicts = view.get("verdicts")
        if not isinstance(verdicts, list):
            verdicts = []
        fail_no = None
        for v in verdicts:
            if isinstance(v, dict) and v.get("status") == "fail":
                try:
                    fail_no = int(v.get("scenario") or 0) or None
                except (TypeError, ValueError):
                    fail_no = None
                if fail_no:
                    break
        if fail_no:
            node["failed_at_scenario"] = fail_no
        # 当前执行事项（进行中轮）：首个尚无判词的场景名，无则不下发
        current = _iv_current_scenario(
            view, (iv_mod.ROUND_QUEUED, iv_mod.ROUND_RUNNING))
        if current:
            node["current_scenario"] = current
        nodes.append(node)
    return nodes


def _iv_scenario_key(item: dict) -> "str | None":
    """场景序号归一键（"2"/2.0 → "2"，畸形值 None）。

    单源复用 integration_verify._receipt_key：声明场景 ``id`` 与判词
    ``scenario`` 在这里必须按同一口径比较，本地另写一份归一会漂移。
    """
    from core import integration_verify as iv_mod

    return iv_mod._receipt_key(item)


def _iv_current_scenario(view: dict, active_statuses: tuple) -> "str | None":
    """进行中轮的当前执行事项：agent 阶段按声明序取首个尚无判词的场景名。

    时间轴节点只带进度计数，场景名不随节点下发——前端要显示「当前正在
    执行哪个场景」（2026-12-14 用户指令）须由本函数从 merged_round_view 的
    scenarios + verdicts 推出。场景序号与判词 ``scenario`` 的归一同
    integration_verify._receipt_key（"2"/2.0 同型，畸形值不参与匹配）。

    以下情形返回 None（节点不下发字段）：轮次非活跃（终态轮不回放历史）、
    尚未进入 agent 阶段（排队/容器创建中没有场景在跑）、无声明场景、
    全部场景均已出判词（收尾中，前端按进度 done==total 显示收尾态）。
    """
    if str(view.get("status") or "") not in active_statuses:
        return None
    if str(view.get("phase") or "") != "agent":
        return None
    scenarios = view.get("scenarios")
    if not isinstance(scenarios, list):
        return None
    verdicts = view.get("verdicts")
    judged = set()
    for v in verdicts if isinstance(verdicts, list) else []:
        if isinstance(v, dict):
            key = _iv_scenario_key(v)
            if key is not None:
                judged.add(key)
    for s in scenarios:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        key = _iv_scenario_key({"scenario": s.get("id")})
        if name and key is not None and key not in judged:
            return name
    return None


def _admin_events_for_spec(project_root, spec_name: str) -> list:
    """过滤当前 SPEC 关联的 admin 运维事件，输出 kind="admin" 时间轴节点。

    数据源复用 AdminStore.read_all()（既有带锁、容错读，缺失/损坏返回 []）：
    - 过滤：kind in {escalation, disposition} 且 spec 精确匹配目标 SPEC；
      缺 spec 字段（历史脏数据）跳过，不误挂到当前 SPEC。
    - 归并：同 admin_run_id 的 disposition 组内存在非 pending 最终处置时
      （result/status 非 pending），仅保留最新最终处置，避免时间轴出现
      「永久处置中」；无最终处置保留 pending；无 admin_run_id 的记录独立成节点
      （与运维记录页 best_by_run 归并语义一致，不引入置顶/_pin 页面概念）。
    - 输出节点字段：time=created、kind="admin"、record_kind、signal_type、
      severity、description；状态字段 escalation 取 handled、disposition 取 result。
    - 读取异常 fail-open 返回空列表，时间轴照常渲染 state/run 两类节点。
    """
    from core.admin_store import AdminStore, DISPOSITION, ESCALATION

    try:
        records = AdminStore(project_root).read_all()
    except Exception:
        return []
    if not records:
        return []
    spec_records = [
        r
        for r in records
        # [fenix-ignore:1eec7a303cfc] 误报：AdminStore._read_unlocked 读侧已逐条过滤非 dict 元素（core/admin_store.py 元素级脏数据防护），read_all 不可能返回非 dict 条目，r.get 无 AttributeError 面；与台账消费点的防护差异仅口径非崩溃面
        if r.get("kind") in (ESCALATION, DISPOSITION) and r.get("spec") == spec_name
    ]
    if not spec_records:
        return []

    # 按 admin_run_id 归并 disposition：委托共享 merge_dispositions_by_run
    # （与运维记录页 get_admin_activities 同源单点；非 pending 优先于
    # pending、同态取 created 最新、无 admin_run_id 独立成组）。
    import core.dashboard.data as _facade

    best_by_run = _facade.merge_dispositions_by_run(spec_records)

    nodes: list[dict] = []
    for rec in spec_records:
        if rec.get("kind") == DISPOSITION:
            # 归并键与 merge_dispositions_by_run 同源单点（键形态漂移会令
            # 下方身份比对恒假、无 admin_run_id 处置记录从时间轴静默消失，
            # code-review item f4edc776acb8）
            rid = _facade.disposition_run_key(rec)
            if best_by_run.get(rid, (False, None))[1] is not rec:
                continue  # 该 pending 已被最终处置替代
        node = {
            "time": rec.get("created") or "",
            "kind": "admin",
            "record_kind": rec.get("kind"),
            "signal_type": rec.get("signal_type"),
            "severity": rec.get("severity"),
            "description": rec.get("description") or "",
        }
        if rec.get("kind") == ESCALATION:
            node["handled"] = bool(rec.get("handled"))
        else:
            node["result"] = rec.get("result") or rec.get("status")
        nodes.append(node)
    return nodes


# 头扫单行字节上限（code-review item 2096b09e8874）：逐行 readline 无上限时，
# 无换行的超长行（损坏产物把全文件写成一行）会把整行（可达文件全量）读入内存。
# 对齐 runs.py 同款防护 _FIRST_EVENT_LINE_BYTE_CAP 同值口径（该常量为 runs.py
# 模块私有，跨模块复用会引入新依赖，故在本文件定义同值常量）；限长读入后截断行
# JSON 解析失败自然跳过，不影响 start 事件命中语义。
_OCR_SUMMARY_LINE_BYTE_CAP = 1024 * 1024


def _ocr_lane_summary(project_root, run_id: str) -> str:
    """ocr 车道 run 转录 start 事件的 message（审查对象摘要，车道可见性 1.1）。

    start 是车道 jsonl 首事件（maintenance_runs._write_impl_ocr_run_events：
    ``ocr 车道启动: <branch> <from8>..<to8>``），头扫前 20 行命中即停（与
    _first_run_event_ts 同模式——run 通用尾读口 _read_run_lines 读不到头部）。
    转录缺失/无 start/message 为空返回 ""（调用方静默省字段，不报错）。
    """
    try:
        import core.dashboard.data as _facade

        path = _facade.resolve_run_file(project_root, run_id)
        with path.open("rb") as f:
            for _ in range(20):
                raw = f.readline(_OCR_SUMMARY_LINE_BYTE_CAP)
                if not raw:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(ev, dict) and ev.get("type") == "start":
                    return str(ev.get("message") or "").strip()
    except OSError:
        pass
    return ""


def _load_arbiter_entries(project_root) -> list:
    """arbiter 台账单点装载（get_spec_timeline 同一次构建共用一份 entries，
    code-review item 164ea4e84cc4：原先 _arbiter_ledger_index 与
    _chain_events_for_spec 各自独立读同一台账文件，台账增大后时间轴详情页
    IO 翻倍——现收敛到此处读入一次、参数下发两处联查）。

    读侧复用 ``core.pm_engine.arbiter.load_arbiter_ledger`` 单源，自带文件
    缺失/损坏行 fail-open，防双实现漂移；任何异常 fail-open 返回空列表
    （下游索引归并/链事件过滤对空 entries 零命中，与缺文件同口径）。
    """
    try:
        from core.pm_engine.arbiter import load_arbiter_ledger

        return load_arbiter_ledger(project_root)
    except Exception:  # noqa: BLE001 —— 台账联查失败不阻断时间轴
        return []


def _arbiter_ledger_index(project_root, entries=None) -> dict:
    """arbiter 处置台账联查索引（add-arbiter-quality-display 任务 2.2）。

    整台账读入**一次**（读侧复用 ``core.pm_engine.arbiter.load_arbiter_ledger``
    单源，自带文件缺失/损坏行 fail-open，防双实现漂移；MUST NOT 逐 run 重读
    文件——调用方在 run 循环外取一次索引、循环内内存匹配），归并出
    ``run_id → 条目``：
    - kind 限 disposition（自主处置）/ escalation（升级人工）——dead-man/
      failed/spec-proposed 等其余 kind 不挂节点；
    - run_id 全等匹配且非空（spec-proposed 条目 run_id 为空天然不命中）；
    - 同 run_id 多条取 created 最新（防御重放/修补条目翻倍渲染；created
      解析失败的条目按原串比较兜底，仅求可判定先后）。

    读侧任何异常 fail-open 返回空索引（时间轴零新增字段，对齐 lane_summary
    模式）。

    ``entries`` 缺省时退化经 _load_arbiter_entries 自读（fail-open 不变）；
    get_spec_timeline 传入已装载的一份 entries 以免同一次构建重复读文件
    （code-review item 164ea4e84cc4）。
    """
    if entries is None:
        entries = _load_arbiter_entries(project_root)
    best: dict = {}
    for e in entries:
        if not isinstance(e, dict) or e.get("kind") not in ("disposition", "escalation"):
            continue
        rid = e.get("run_id")
        if not rid:
            continue
        cur = best.get(rid)
        if cur is None or _ledger_created_key(e) > _ledger_created_key(cur):
            best[rid] = e
    return best


def _ledger_created_key(entry: dict):
    """台账条目 created 排序键（解析成功 → (1, aware dt)；失败 → (0, 原串)）。

    首元 int 使两类元组互比时只在 int 层决出（ISO 合法性优先于原串），
    同类内 dt/dt 与 str/str 各自可比较。
    """
    created = str(entry.get("created") or "")
    dt = _parse_iso_ts(created)
    if dt is None:
        return (0, created)
    return (1, dt)


# 处置链事件 kinds（add-escalation-chain-admin-arbiter 5.1）：链事件台账
# 与 Arbiter 处置台账同文件（escalation_chain._write_chain_event 落），
# 时间轴按 spec 归并派生独立链节点（链叙事：派发→转单/拍板/复现→闭环/上升）。
_CHAIN_EVENT_KINDS = frozenset(
    {
        "chain-dispatch",
        "chain-handoff",
        "chain-closed",
        "chain-escalated",
        "chain-recurrence",
        # fix-escalation-chain-ledger-closure 2.2：链上 choice 执行失败留痕
        # （fail-closed 不伪造闭环——执行错误注入链事件，该件按链既有失败
        # 语义处理）
        "chain-choice-failed",
    }
)


def _chain_events_for_spec(project_root, spec_name: str, entries=None) -> list:
    """处置链事件联查（add-escalation-chain-admin-arbiter 5.1）。

    台账单源 ``load_arbiter_ledger`` 读入一次（自带文件缺失/损坏行
    fail-open），过滤 chain-* kinds ∧ spec 全等，created 升序（链叙事顺序）。
    读侧任何异常 fail-open 返回空列表（时间轴零新增节点）。

    ``entries`` 缺省时退化经 _load_arbiter_entries 自读（fail-open 不变）；
    get_spec_timeline 传入已装载的一份 entries 以免同一次构建重复读文件
    （code-review item 164ea4e84cc4）。
    """
    if entries is None:
        entries = _load_arbiter_entries(project_root)
    out = [
        e
        for e in entries
        if isinstance(e, dict)
        and e.get("kind") in _CHAIN_EVENT_KINDS
        and str(e.get("spec") or "") == str(spec_name)
    ]
    out.sort(key=_ledger_created_key)
    return out


# 台账长文本下发截断（design D3：防巨型行破锚定窗前科）
_ARBITER_FIELD_TRUNCATE = 200

# 立项原话（origin_request）下发上限（code-review item 85ed168d60ae）：
# request.md 为用户立项原话，正常体量小，但被外部工具/人工写入超大文件时
# 会随 /api/specs/<spec> 详情响应整体下发放大响应体——与 _ARBITER_FIELD_TRUNCATE
# 同风格限量，但取 KB 量级（8K 字符）而非台账字段的 200 字符（立项原话是
# 给用户完整阅读的叙事文本）。超限截断时尾部附注记指回 spec 目录 request.md
# 原文（对齐「原话始终可从 spec 目录直接追溯」的降级口径，不丢数据）。
_ORIGIN_REQUEST_MAX_CHARS = 8192


def _arbiter_node_payload(entry: dict) -> dict:
    """命中条目 → run 节点 ``arbiter`` 附加字段（截断 200 字符下发）。"""
    return {
        "kind": str(entry.get("kind") or ""),
        "root_cause": str(entry.get("root_cause") or "")[:_ARBITER_FIELD_TRUNCATE],
        "action_or_upgrade": str(entry.get("action_or_upgrade") or "")[
            :_ARBITER_FIELD_TRUNCATE
        ],
        "signal_type": entry.get("signal_type"),
    }


_DAEMON_LOG_RE = re.compile(r"(?:fenix-harness|fenixd).*\.log(?:\.(\d+))?")
# 日期命名历史产物（fenix-harnessYYYY-MM-DD.log，旧版 logger 非轮转命名）：
# 统一排到最旧端——code-review item 691c672d8ad5
_DATE_NAMED_LOG_RE = re.compile(r"fenix-harness\d{4}-\d{2}-\d{2}\.log$")
# 日期命名序位哨兵：轮转序号 |N| 有界（backupCount=5），取远小于其下界的
# 常量即恒排任何轮转备份之前；组内 (seq, name) 的 name 含 YYYY-MM-DD，
# 字典序即时间 旧→新。
_DATE_NAMED_SEQ = -(10**9)


def _rotated_log_files(logs_dir: Path) -> list:
    """按时间序（旧→新）枚举 daemon 日志文件（含轮转备份）。

    core/logger.py 用 FlockRotatingFileHandler（maxBytes=10MB、backupCount=5）
    轮转，产物命名 fenix-harness.log（最新）、fenix-harness.log.1（次新）… fenix-harness.log.N
    （最旧）——序号越大越旧。原 glob "fenix-harness*.log" 要求以 .log 结尾，轮转备份
    fenix-harness.log.1/.2 不命中：created 锚点早于最近一次轮转时刻的 spec，其创建至
    轮转点之间的 Transition/打回日志全部留在备份里不被读取，时间轴开段静默
    缺失。故按正则枚举全部轮转产物并按 旧→新 排序——跨文件拼接窗口保持时间
    单调，且「开始验证」行靠遍历序取最后一轮（verify_start_ts），旧→新遍历下
    最后赋值恰为时间最新。正则同时保留原 glob 的日期命名全集
    （fenix-harnessYYYY-MM-DD.log 等非轮转历史产物，旧版 logger 命名），不使历史日志
    脱离枚举；其序位统一排最旧端（比任何轮转备份更旧，组内按文件名内日期
    旧→新）——旧实现与基底同序位（seq=0）时按文件名排序（'.'<'2'）排在基底
    之后，遍历序里被当「最新」文件，其中的陈旧「开始验证」行会按末次赋值
    覆盖 verify_start_ts（item 691c672d8ad5）。非日志命名（fenix-harness.log.lock
    等伴随文件）不命中正则，跳过。
    """
    out: list[tuple[int, str, Path]] = []
    for lf in logs_dir.iterdir():
        m = _DAEMON_LOG_RE.fullmatch(lf.name)
        if m is None:
            continue
        # 基底序 0（最新）；备份序号 N 越大越旧 → 取 -N 使升序即 旧→新；
        # 日期命名历史产物统一排最旧端（组内文件名日期字典序 旧→新）
        if m.group(1):
            seq = -int(m.group(1))
        elif _DATE_NAMED_LOG_RE.fullmatch(lf.name):
            seq = _DATE_NAMED_SEQ
        else:
            seq = 0
        out.append((seq, lf.name, lf))
    out.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in out]


def _spec_transition_patterns(spec_name: str):
    """SPEC 状态转移正则对 ``(Transition 前缀, Gate transition 前缀)``。

    timeline.get_spec_timeline 与 topology._scan_spec_log_events 的同源单点
    （code-review item 6b53202b854e）：两视图状态转移口径（前缀集 + from/to
    捕获组序）必须逐字一致，收敛于此防任一侧调整（如新增日志前缀）另一侧
    漏改。正则只依赖循环不变的 spec_name，调用方在文件循环外编译一次。
    """
    esc = re.escape(spec_name)
    pat = re.compile(r"Transition: " + esc + r"\s+([\w-]+)\s*→\s*([\w-]+)")
    # fix-observability-gaps 3.1：Gate transition（小写 t，state_machine
    # transition_gate 前缀）旧正则 `Transition: ` 不命中（`pat.search
    # ('Gate transition: fix-foo verified → testing')` → False）；结构化
    # 写侧两条前缀同判，正则兜底只覆盖 `Transition: `（旧格式无 Gate 行）。
    gate_pat = re.compile(r"Gate transition: " + esc + r"\s+([\w-]+)\s*→\s*([\w-]+)")
    return pat, gate_pat


def _parse_daemon_log_line(line: str):
    """daemon 日志 JSON 行 → ``(msg, ts, ctx)``；守卫梯队判跳过的行返回 None。

    timeline.get_spec_timeline 与 topology._scan_spec_log_events 共同的逐行
    防护梯队（同源单点，code-review item 6b53202b854e）：
    - JSON 解析失败 → None；合法 JSON 但非对象（裸字符串/数组等）的行取
      不到字段 → None，避免 AttributeError 令整个接口失败；
    - message 非字符串（数字/数组等异常 JSON 行）→ None（下游 pat.search
      会抛 TypeError）；
    - timestamp 非字符串归一为空串：节点 time 字段与下游排序键入参恒为
      字符串（空串走解析失败排末尾/解析失败的既定分支）；
    - context 非 dict 归一为 {}（下方 ctx.get 的防护口径）。

    内部事件字典命名 ``ev``（行级局部名）：MUST NOT 命名 ``entry``——
    get_spec_timeline 的函数参 entry 是 STATE 条目（注记块同参透传判据），
    遮蔽会让「不透传 entry」的调用点误附 ocr_gate。
    """
    try:
        ev = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(ev, dict):
        return None
    msg = ev.get("message", "")
    if not isinstance(msg, str):
        return None
    ts = ev.get("timestamp", "")
    if not isinstance(ts, str):
        ts = ""
    ctx = ev.get("context") or {}
    if not isinstance(ctx, dict):
        ctx = {}
    return msg, ts, ctx


# run 尾读 insights memo（code-review item ddf14aa79147）：详情页 run 循环对
# 含归档在内的全部 run 逐个 run_tail_insights（尾窗 + marker 回扫），run 数多
# 的 spec 每次请求重复支付；按 (path, mtime_ns, size) 键 memo（同 runs 模块
# _RUN_META_CACHE 模式：容量上限 + 插入序淘汰；并发双算无害——尾读幂等纯读，
# 消费方只读字段不变异）。计价配置读侧不再另行缓存：_load_billing_config 经
# read_effective_config，其上游已有 (项目根, 用户级签名, 项目级签名) 键的解析
# 缓存（config_admin D4），签名未变即命中，无每次 YAML 全量解析的重复支付。
_RUN_INSIGHTS_CACHE: dict = {}
_RUN_INSIGHTS_CACHE_MAX = 2048
# code-review item 0cc980f80f8b：未命中哨兵——命中判定与取值必须单次原子
# get（in + [] 两步会被并发淘汰 pop 切开致 KeyError），哨兵判别不依赖值
# truthiness（缓存值恒为 dict，见上注记）。
_RUN_INSIGHTS_CACHE_MISS = object()


def get_spec_timeline(
    project_root, spec_name: str, created: str = "", entry: "dict | None" = None
) -> list:
    """构建 SPEC 生命周期时间轴（按时间排序）。

    数据源：
    - 事件日志（fenix-harness.log 及轮转备份 fenix-harness.log.N）中的
      `Transition: <spec> from → to` → 状态节点
    - `.fenix/runs/` 运行产物 → 运行节点（可点击展开 LLM 对话）

    日志读取窗口按 created 锚定（_read_log_window_from）且覆盖轮转备份
    （_rotated_log_files 按 旧→新 逐文件拼接，序号越大越旧）：长周期 spec 的
    早期事件不再被尾部 1MB 尾窗或轮转边界静默截断；created 缺失（存量/归档
    条目）退化为全文件读取。单文件内时间戳单调，锚定在各文件内部同样成立；
    锚点早于某备份首行时该备份全文件读取（早期事件可回看所必需，量受
    backupCount 上界约束，仅低频 REST 详情页触达），锚点晚于备份全部内容时
    只读其尾块，冗余行由 spec 名过滤兜底。

    每条:
    - 状态: {time, kind:"state", from, to, reason}  （回退节点带 reason）
    - 运行: {time, kind:"run", run_id, agent_type, status}

    可选 ``entry``（STATE 条目，调用方 spec_detail 透传）：提供时最新的
    「→ testing」状态节点附 ``ocr_gate: {status, detail}``——ocr 门当前状态，
    经 quality_gates.parse_quality_gates 公开入口与门禁 Card 同参合成（同源
    硬约束：MUST NOT 复制第二套三态判定）；缺省时任何节点不附该字段。
    """
    # 阶段结构总览（code-review item 98a0b6b709a2，登记非拆分）：本函数九阶段
    # 内联——①日志窗口扫描 ②run 节点构造（含计价与 ocr 转录） ③链事件
    # ④验证节点 ⑤打回重建推演 ⑥排序折叠 ⑦origin_request 注记 ⑧ocr 注记附着
    # ⑨error 就近覆盖；阶段间靠局部变量（verify_start_ts/errors_at/status_updates）
    # 耦合。拆分方向：按「日志解析/run 节点/验证节点/打回重建/后处理注记」抽
    # 阶段助手、共享状态收敛为小上下文对象；拆分前须核对既有 code-review 修复
    # （多落在函数内深处）的回归面，保持节点形态与排序语义不变。
    # 跨组引用（log_index 组 / runs 组 / quality_gates 组）经门面延迟解析（D4）：
    # 函数体开头统一 import 一次，循环体内与后段复用 _facade 局部名
    import core.dashboard.data as _facade

    logs_dir = Path(project_root) / ".fenix" / "logs"
    events: list[dict] = []
    errors_at: list[tuple] = []  # (timestamp, error) —— Agent 记录的 error，作为回退原因
    # (timestamp, new_status, err) —— update_spec 直写的 status 变更（打回路径，
    # 无 Transition 行；add-agent-prompt-files 事故：时间轴上看不到打回与原因）
    status_updates: list[tuple] = []
    verify_start_ts = ""  # 最近一轮 verify_engine「开始验证」日志时刻（报告只有完成时刻）

    # 入口探测容错（code-review item f10e4064d54d）：is_dir() 仅吞 ENOENT/
    # ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）会直接上抛
    # OSError——本函数对 _rotated_log_files（紧邻 except OSError）与逐文件
    # 读取（except OSError continue）均有防护，唯独入口探测裸奔；本函数经
    # summary.spec_detail 在 /api/specs/<spec> 链路上被无 try 调用，探测失败
    # 会把本应 fail-open 的时间轴构建放大成整接口 500。按 runs.get_runs 同款
    # 口径（item 9fde9916c324）：探测失败按 False 处理，跳过日志扫描。
    try:
        logs_dir_exists = logs_dir.is_dir()
    except OSError:
        logs_dir_exists = False
    if logs_dir_exists:
        try:
            # 旧→新 枚举（含轮转备份 fenix-harness.log.N，_rotated_log_files 内注释
            # 说明 glob "fenix-harness*.log" 漏掉轮转产物导致开段缺失的根因）
            log_files = _rotated_log_files(logs_dir)
        except OSError:
            log_files = []
        # 状态转移正则对单源委托 _spec_transition_patterns（与
        # topology._scan_spec_log_events 同参同源，code-review item
        # 6b53202b854e）；正则只依赖循环不变的 spec_name，提到文件循环外
        # 只编译一次
        pat, gate_pat = _spec_transition_patterns(spec_name)
        for lf in log_files:
            try:
                # created 锚定窗口（原尾部 1MB 尾窗对早期事件静默截断）；
                # 锚点早于文件首行 → 整文件，锚点晚于文件尾 → 仅尾块，量均有限
                content = _facade.read_log_window_from(Path(project_root), lf, created).decode(
                    "utf-8", errors="replace"
                )
            except OSError:
                continue
            for line in content.split("\n"):
                if spec_name not in line:
                    continue
                # 逐行守卫梯队（JSON 解析→非 dict 跳过→message/timestamp 类型
                # 归一→ctx 归一）单源委托 _parse_daemon_log_line（与
                # topology._scan_spec_log_events 同参同源，code-review item
                # 6b53202b854e）；None 即守卫梯队判跳过的行
                parsed = _parse_daemon_log_line(line)
                if parsed is None:
                    continue
                msg, ts, ctx = parsed
                # ── 结构化优先（fix-observability-gaps 3.1）──
                # 写侧（state_machine.transition / transition_gate）已带
                # 结构化 context（channel 键 = 写侧升级标记）。同一条日志行
                # 有 context 走结构化解（含 Gate transition 前缀）、无 context
                # 走正则兜底（历史日志），逐行互斥——同一行不产出两个状态节点。
                m = pat.search(msg) or gate_pat.search(msg)
                if m:
                    frm, to = m.group(1), m.group(2)
                    # 方向单源：backward 按生命周期序判定（与打回重建路径
                    # 同式），Transition 回退判定复用为该字段来源；frm/to
                    # 任一未登记状态显式按前向处理（_lifecycle_backward）
                    backward = _lifecycle_backward(frm, to)
                    reason = _backtrack_reason(frm, to) if backward else ""
                    node = {
                        "time": ts,
                        "kind": "state",
                        "from": frm,
                        "to": to,
                        "reason": reason,
                        "backward": backward,
                    }
                    if ctx.get("channel") is not None:
                        # 结构化 context 落入节点（channel/trigger_run_id/
                        # agent_type），供前端展示转换来源
                        node["channel"] = ctx.get("channel")
                        node["trigger_run_id"] = ctx.get("trigger_run_id")
                        node["agent_type"] = ctx.get("agent_type")
                    events.append(node)
                    continue  # 本行已消费为状态节点，不再进入 Updated SPEC 分支
                # 带引号全匹配（写点唯一于 state_machine.update_spec 的
                # f"Updated SPEC '{spec_name}'"）：子串匹配会让前缀名 spec
                # （如 add-foo）吸收姊妹 spec（add-foo-ui）的状态更新
                if "Updated SPEC" in msg and f"'{spec_name}'" in msg:
                    # 复用上方已 isinstance 归一化的 ctx 取 updates（非 dict 视为缺失）
                    updates = ctx.get("updates", {}) or {}
                    # updates 为非 dict 真值（日志行被手改/部分写入/旧版本结构
                    # 漂移）时按缺失处理，对齐同函数 ctx 与 report.summary 的
                    # 防护口径：否则下方 updates.get 抛 AttributeError 沿时间轴
                    # 接口穿透 500
                    if not isinstance(updates, dict):
                        updates = {}
                    err = updates.get("error")
                    if err:
                        errors_at.append((ts, str(err)))
                    new_status = updates.get("status")
                    if new_status:
                        status_updates.append((ts, str(new_status), str(err) if err else ""))
                if "开始验证" in msg and f"'{spec_name}'" in msg:
                    # verify_engine 每轮开跑的唯一一行（多轮验证取最后一轮，
                    # 与每轮覆盖的 report.json 配对）
                    verify_start_ts = ts

    # 运行节点（含归档：SPEC 归档后运行节点随产物清理消失，归档前全程可回看
    # ——fix-run-cleanup-attach-spec-archive D5）。
    # improve-provider-billing-config（D2）：计价表非空（有任一声明 billing 的
    # 卡片）时进入计价分支，逐 run 按「实际网关卡片开关 + 行 model 匹配」现算
    # cost_usd（None 不下发）；表空时整条时间轴无成本字段（前端不渲染）。
    billing_table = _load_billing_config(project_root)
    runs = _facade.get_runs(project_root, spec_name, include_archive=True)
    # arbiter 处置台账联查（add-arbiter-quality-display 任务 2.2）：仅存在
    # arbiter run 时整台账读入一次（run 循环外、内存匹配——MUST NOT 逐 run
    # 重读文件）；无 arbiter run 的 spec 零台账读。命中节点附 ``arbiter``
    # 结构化字段，未命中/缺文件/损坏行 fail-open 静默省略（零新增字段）。
    has_arbiter_run = any(r.get("agent_type") == "arbiter" for r in runs)
    # 台账单点装载一次（code-review item 164ea4e84cc4）：同一次构建内
    # arbiter 索引（_arbiter_ledger_index）与处置链事件
    # （_chain_events_for_spec）共用一份 entries，台账文件只完整读取一遍
    # ——原先两处各自 fail-open 各读一遍，台账增大后详情页 IO 翻倍。装载
    # 条件取两个消费方触发条件的并集（has_arbiter_run 或 spec_name），
    # 与原先各自条件读的 IO 逐输入等价（仅去重）；「整台账读入一次」的
    # 承诺自此跨两函数成立（单点在 _load_arbiter_entries）。
    arbiter_entries = (
        _load_arbiter_entries(project_root) if (has_arbiter_run or spec_name) else []
    )
    arbiter_index: dict = {}
    if has_arbiter_run:
        arbiter_index = _arbiter_ledger_index(project_root, arbiter_entries)
    for r in runs:
        # 尾读走 (path, mtime_ns, size) memo（见 _RUN_INSIGHTS_CACHE 注记）：
        # 运行中产物键随写入翻新不取陈值，归档 run 键冻结命中省重复尾读
        _rf = _facade.resolve_run_file(project_root, r["run_id"])
        _ik = None
        try:
            _st = _rf.stat()
            _ik = (str(_rf), _st.st_mtime_ns, _st.st_size)
        except OSError:
            _ik = None
        # code-review item 0cc980f80f8b：命中判定与取值并为单次原子 get——
        # 原 in + [] 两步之间，并发详情请求缓存满时按插入序淘汰（pop）可
        # 恰好删掉本键，KeyError 从时间轴构建穿透成 500；miss 后重算回填
        # 与并发淘汰竞态退化为无害双算（幂等纯读，见 _RUN_INSIGHTS_CACHE 注记）
        insights = (
            _RUN_INSIGHTS_CACHE.get(_ik, _RUN_INSIGHTS_CACHE_MISS)
            if _ik is not None
            else _RUN_INSIGHTS_CACHE_MISS
        )
        if insights is _RUN_INSIGHTS_CACHE_MISS:
            insights = _facade.run_tail_insights(_rf)
            if _ik is not None:
                if len(_RUN_INSIGHTS_CACHE) >= _RUN_INSIGHTS_CACHE_MAX:
                    # code-review item 2a1e3b20ba94：next(iter(...)) 是对共享
                    # 模块级 dict 的活迭代，与 ThreadingHTTPServer 并发请求线程
                    # 同刻插入新键（触发扩容）相撞时可抛 RuntimeError——无捕获
                    # 会沿时间轴构建穿透成 500。冲突时跳过本轮逐出（缓存暂超
                    # 上限一条、下轮收敛），与 runs.py _RUN_META_CACHE
                    # （item 7d0982cad611）同款防护。
                    try:
                        _RUN_INSIGHTS_CACHE.pop(next(iter(_RUN_INSIGHTS_CACHE)), None)
                    except RuntimeError:
                        pass
                _RUN_INSIGHTS_CACHE[_ik] = insights
        node = {
            "time": r["started"],
            "kind": "run",
            "run_id": r["run_id"],
            "agent_type": r["agent_type"],
            "status": r["status"],
            "spec": r.get("spec"),
            "duration_seconds": r.get("duration_seconds"),
            # add-harness-brand-projection 3.1：harness 随 runs 列表行透出到
            # 时间轴 run 节点——detail 页「查看运行记录」弹窗/内嵌 pane 的
            # 品牌投影数据源（缺省 claude 已在 get_runs 兜底）
            "harness": r.get("harness"),
            "summary": insights["summary"],
            "llm": insights["llm"],
            "reason": insights["reason"],
        }
        if r.get("agent_type") == "impl-ocr":
            # 车道可见性 1.1：审查对象摘要（转录 start 事件 message），缺失静默省字段
            lane_summary = _ocr_lane_summary(project_root, r["run_id"])
            if lane_summary:
                node["lane_summary"] = lane_summary
        if r.get("agent_type") == "arbiter":
            hit = arbiter_index.get(r["run_id"])
            if hit:
                node["arbiter"] = _arbiter_node_payload(hit)
        if billing_table:
            model, provider = _facade.split_llm_marker(insights["llm"])
            cost = _facade.compute_run_cost(insights["usage"], model, provider, billing_table)
            if cost is not None:
                node["cost_usd"] = cost
        events.append(node)

    # 处置链全链节点（add-escalation-chain-admin-arbiter 5.1）：链事件台账
    # 联查（chain-* kinds ∧ spec 全等），逐条派生独立链节点——Admin 尝试
    # （chain-dispatch）/转单（chain-handoff，handoff_reason 摘要随
    # action_or_upgrade 下发）/Arbiter 拍板与复现计数（chain-closed/
    # chain-recurrence）/上升件（chain-escalated）。台账缺失/损坏行 fail-open
    # 静默省略（对齐 arbiter 台账联查模式）；global 信号不落 spec 时间轴
    # （spec_name 为空零联查）。
    if spec_name:
        for ev in _chain_events_for_spec(project_root, spec_name, arbiter_entries):
            events.append(
                {
                    "time": str(ev.get("created") or ""),
                    "kind": "chain",
                    "chain_kind": str(ev.get("kind") or ""),
                    "chain_id": str(ev.get("chain_id") or ""),
                    "signature": str(ev.get("signature") or ""),
                    "signal_type": ev.get("signal_type"),
                    "summary": str(ev.get("action_or_upgrade") or "")[
                        :_ARBITER_FIELD_TRUNCATE
                    ],
                }
            )

    # ── 验证执行节点：verify_engine 是确定性引擎而非 agent run（不产生
    # runs/*.jsonl），时间轴原本不可见——full 模式 testing→verified 之间无节点
    # 打断折叠，观感是「实现完直接连跳已推送」（fix-provider-transient-backoff
    # 误读事故）。report.json 仅引擎验证写入（fast-track 的 agent 自验不产生），
    # 时间取日志「开始验证」行（引擎开始时刻，报告只有完成时刻）；日志行缺失
    # 退化用报告完成时刻（与 verified 转换同秒，靠 _timeline_sort_key 第三键
    # 精确时间排在 verified 之前）。多轮验证 report 每轮覆盖 → 只留最后一轮。
    report = _facade.parse_report(project_root, spec_name)
    if report.get("exists") and not report.get("error"):
        # summary 为非 dict 真值（report.json 被手改/部分写入）时按空处理，
        # 对齐 summary.py spec_detail 对 scenarios 的防护口径：否则下方
        # summary.get 抛 AttributeError 沿时间轴接口穿透 500。
        summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
        rep_ts = str(report.get("timestamp", "") or "")
        # 时间优先取日志「开始验证」行（引擎开始时刻）；缺失退化报告完成时刻。
        # rep_ts < verify_start_ts 是多轮验证进行中的正常时序（report.json 每轮
        # 覆盖写、新一轮开始时旧报告仍在盘上）：此时报告属于上一轮，节点时间
        # 保留报告自身完成时刻，不用本轮开始时刻覆盖；仅 rep_ts >= verify_start_ts
        # （报告与该轮开始配对，或日志行缺失无法判属）时才取引擎开始时刻
        v_time = (
            verify_start_ts
            if verify_start_ts and (not rep_ts or rep_ts >= verify_start_ts)
            else rep_ts
        )
        if v_time:
            v_node: dict = {
                "time": v_time,
                "kind": "verify",
                "total": summary.get("total"),
                "passed": summary.get("passed"),
                "failed": summary.get("failed"),
                "warnings": summary.get("warnings"),
                "errors": summary.get("errors"),
            }
            if verify_start_ts and rep_ts:
                # 带符号差值：报告完成时刻早于「开始验证」时刻为验证进行中的
                # 正常时序（该报告属上一轮，节点时间已保留为报告完成时刻），
                # 时长为负，非负守卫真正生效——丢弃而不下发
                d = _ts_delta(rep_ts, verify_start_ts, signed=True)
                if d is not None and d >= 0:
                    v_node["duration_seconds"] = int(d)
            if report.get("env_error"):
                v_node["env_error"] = str(report["env_error"])[:200]
            events.append(v_node)

    # ── 打回节点重建：update_spec 直写 status 的变更（无 Transition 行）补建状态节点 ──
    # transition() 成对写的 Updated SPEC 行（与 Transition 节点 Δt<2s 且目标相同）去重跳过；
    # 未匹配的按时间与 Transition 节点合流推演 current status 得 from（窗口截断推不出 → "?"），
    # reason 取同行 error（精确）；无 error 时回退 _backtrack_reason 兜底（允许 errors_at 就近覆盖）。
    trans_states = [e for e in events if e.get("kind") == "state"]
    unmatched: list[tuple] = []
    for ts, new_status, err in status_updates:
        # [fenix-ignore:b10628549731] transition() 成对两行毫秒级间隔，仅时钟步进/回拨恰好跨写入瞬间才破 2s 去重窗（低概率边界，未证实部署环境存在步进时钟），维持现状不做结构化配对
        paired = any(
            (d := _ts_delta(t2["time"], ts)) is not None and d < 2 and t2["to"] == new_status
            for t2 in trans_states
        )
        if not paired:
            unmatched.append((ts, new_status, err))
    if unmatched:
        merged = sorted(
            [(e["time"], 0, "t", e["to"], "") for e in trans_states]
            + [(ts, 1, "u", ns, err) for ts, ns, err in unmatched],
            key=lambda x: (str(x[0]), x[1]),
        )
        current: "str | None" = None
        for ts, _, tag, to, err in merged:
            if tag == "t":
                current = to
                continue
            frm = current if current is not None else "?"
            # 方向按生命周期序判定（与 Transition 路径同式）。前向节点不落
            # 「状态回退」兜底文案：无同行 err 时 reason 置空（可被折叠链
            # 合并，与 Transition 前向节点行为一致）——从结构上消除前向节点
            # 被 errors_at 就近覆写传染的通道；有同行 err 时 reason=err
            # （_precise_reason 保护不被覆写）。回退节点维持现状。
            # frm 推演不出（"?"，窗口截断）时不做序比较："?" 未登记进
            # _LIFECYCLE_ORDER，_lifecycle_backward 显式按前向/未知处理，
            # 不会把前向直写（如 update_spec 直达 implemented/done）误渲染
            # 成「状态回退」（reason 同前向节点：同行 err 优先，无 err 置空
            # 可被折叠链合并；起始状态未知不落「状态回退」兜底文案）。
            backward = frm != "?" and _lifecycle_backward(frm, to)
            if backward:
                reason = err[:120] if err else _backtrack_reason(frm, to)
            else:
                reason = err[:120] if err else ""
            events.append(
                {
                    "time": ts,
                    "kind": "state",
                    "from": frm,
                    "to": to,
                    "reason": reason,
                    "backward": backward,
                    "_precise_reason": bool(err),
                }
            )
            current = to

    # admin 运维事件节点（escalation + disposition）：与 state/run 节点统一
    # 按事件时间排序（admin 在 _timeline_sort_key 中 rank=1，夹在 state/run 间）。
    # 折叠逻辑零改动：admin 节点非 state，天然打断连续前向状态折叠。
    events.extend(_admin_events_for_spec(project_root, spec_name))

    # 集成验证轮次节点（add-integration-verify 3.2）：每轮独立节点多轮并列，
    # started_at 与 admin created 同为微秒级精确时刻，排序靠精确时间第三键；
    # 非折叠 kind（打断连续前向状态折叠链，与 admin/verify 同语义）。
    events.extend(_iv_events_for_spec(project_root, spec_name))

    # 排序：解析时间戳 + 同秒内 state 先于 run（_timeline_sort_key 内注释说明根因）
    events.sort(key=_timeline_sort_key)

    # 连续的前向状态转换折叠为一次（回退/运行节点打断）
    events = _collapse_timeline(events)

    # ── 立项原话附着（add-timeline-origin-request 任务 2.1）──
    # 排序+折叠完成后，经门面 resolve_spec_dir 解析 spec 目录（活跃/归档通吃）
    # 读取 request.md（用户 /fenix-new 立项原话，写侧唯一入口 fenix-new SKILL
    # §3.1.3），非空时把原文附到首个 state 节点的 origin_request 字段（含折叠
    # 链节点），其余节点不携带。
    # fail-open 对齐 lane_summary 模式（design D2）：文件缺失、spec 目录解析
    # 不出、读取异常、内容 strip 后为空、时间轴无任何 state 节点均静默省字段
    # ——state 节点唯一来源是日志窗口（轮转 5×10MB 有界留存），超窗/归档清理
    # 后可为空，此况 MUST NOT 退化挂到 run/verify/admin 等其它 kind 节点；
    # request.md 本体随 spec 目录入库与归档迁移，原话始终可从 spec 目录直接
    # 追溯，展示层降级不丢数据。
    first_state = next((e for e in events if e.get("kind") == "state"), None)
    if first_state is not None:
        try:
            spec_dir = _facade.resolve_spec_dir(project_root, spec_name)
            origin = ""
            truncated = False
            if spec_dir:
                # 有界读取（code-review item 85ed168d60ae）：只读前
                # _ORIGIN_REQUEST_MAX_CHARS 字符、再探 1 字符判定截断——
                # 超大 request.md 不再整篇随详情响应下发；非 UTF-8 内容
                # 解码失败沿 except 按缺失同口径静默省字段（与 read_text 同）。
                with spec_dir.joinpath("request.md").open("r", encoding="utf-8") as fh:
                    origin = fh.read(_ORIGIN_REQUEST_MAX_CHARS)
                    truncated = bool(fh.read(1))
            if origin.strip():
                if truncated:
                    origin += "\n…（已截断，完整立项原话见 spec 目录 request.md）"
                first_state["origin_request"] = origin
        except Exception:  # noqa: BLE001 —— 读取异常按缺失同口径静默省字段
            pass

    # ── testing 停等注记（add-timeline-ocr-lane-visibility 任务 1.2）──
    # 最新状态转移节点 to == "testing" 时附 ocr 门**当前**状态（表达进行时语义，
    # 非历史转移时刻状态）。同源硬约束：经 quality_gates.parse_quality_gates
    # 公开入口（MUST NOT import 私有 _code_review_status 绕过 entry/runs 解析），
    # entry/runs 与门禁 Card 同参透传——worktree 候选与指纹校验逐字同源，两处
    # 口径永不漂移。仅最新一个节点可携带（历史节点天然无注记）；entry 缺省
    # （既有调用点）与非 testing 节点不附字段；合成异常 fail-open 不影响时间轴。
    if entry is not None:
        latest_state = next((e for e in reversed(events) if e.get("kind") == "state"), None)
        if latest_state is not None and latest_state.get("to") == "testing":
            try:
                gates = _facade.parse_quality_gates(
                    project_root, spec_name, entry=entry, runs=runs
                )
                ocr = next(
                    (it for it in gates.get("items", []) if it.get("id") == "code-review"),
                    None,
                )
                if isinstance(ocr, dict):
                    latest_state["ocr_gate"] = {
                        "status": str(ocr.get("status") or ""),
                        "detail": str(ocr.get("detail") or ""),
                        # 框架模板文案的 i18n 结构（quality-gates-i18n）：前端按
                        # 界面语言渲染注记括注；自由文本不携键（前端透传 detail）
                        "detail_i18n": ocr.get("detail_i18n"),
                    }
            except Exception:  # noqa: BLE001 —— 注记缺失不影响时间轴渲染
                pass

    # 回退节点补充 Agent 记录的 error 作为原因（取时间最近的一条，10 分钟内）；
    # 打回重建节点（_precise_reason）reason 已是同行精确 error，不覆盖
    if errors_at:
        for e in events:
            if e.get("kind") != "state" or not e.get("reason") or e.get("_precise_reason"):
                continue
            deltas = [
                (d, err) for (ts, err) in errors_at if (d := _ts_delta(ts, e["time"])) is not None
            ]
            if deltas:
                d, err = min(deltas, key=lambda x: x[0])
                if d < 600:  # 10 分钟内匹配到 Agent 记录的 error
                    e["reason"] = err[:120]
    for e in events:
        e.pop("_precise_reason", None)  # 内部标记不外泄
    return events


def _collapse_timeline(events: list) -> list:
    """把连续的前向状态转换折叠为一次（from[首] → to[尾]）。

    规则：
    - 连续出现的「前向状态节点」（无 reason）合并为一个节点，展示整体跨度；
      如 drafted→ready / ready→implementing / … → 折叠为 drafted → implementing。
      折叠时携带 chain（完整状态序列，首尾与 from/to 一致）：前端展开渲染
      全部中间状态不省略（fast-track 连跳 implemented→testing→verified→
      done→pushed 若只显示一头一尾，会掩盖 testing/verified 等真实途经状态）。
    - 回退节点（带 reason，如 testing→bug-found）与运行节点保持独立，并打断合并。
    """
    out: list[dict] = []
    buf: list[dict] = []  # 待合并的前向状态节点缓冲

    def _flush() -> dict:
        # 折叠缓冲按构造只收前向节点（回退节点带 reason 天然打断），backward=false
        node = {
            "time": buf[0]["time"],
            "kind": "state",
            "from": buf[0]["from"],
            "to": buf[-1]["to"],
            "reason": "",
            "backward": False,
        }
        if len(buf) > 1:
            node["chain"] = [buf[0]["from"]] + [b["to"] for b in buf]
        # fix-observability-gaps 3.1：结构化 context（channel/trigger_run_id/
        # agent_type）随折叠链保留——取链上第一个非 None 的组成节点值
        # （混合窗口下链首可能是旧格式无 context 行，溯源到新格式行即保留）。
        for _ctx_key in ("channel", "trigger_run_id", "agent_type"):
            for _b in buf:
                if _b.get(_ctx_key) is not None:
                    node[_ctx_key] = _b[_ctx_key]
                    break
        return node

    for e in events:
        if e.get("kind") == "state" and not e.get("reason"):
            buf.append(e)
            continue
        # 遇到回退状态 / 运行节点 / 其它 → 先冲刷缓冲，再追加当前事件
        if buf:
            out.append(_flush())
            buf = []
        out.append(e)
    if buf:
        out.append(_flush())
    return out


def _parse_iso_ts(ts: str):
    """解析 ISO 时间戳（兼容 Z 后缀与 +00:00），失败返回 None。

    add-timelib-consolidation-layer 3.2：解析收拢至 timelib.parse_ts，**推翻**
    fix-deferred-findings D2 的「naive 补 tzinfo=utc」——naive 统一按本地
    解读（timelib 唯一策略，design D1）。该域写手验读
    （tests/test_timelib_readside.py）：admin_store/runner/verify_engine/
    logger 写手全部 aware（``Z`` 或 ``+00:00``），naive 串仅历史/外部人工数据
    （实测多为本地 now()，含 code_review 剥时区链产出的 naive 本地）——naive
    在解析入口即统一补本地时区返回 aware（timelib.parse_ts 出口恒 aware，
    code-review item f5e8f3498412 复核），故下游排序/差值全程同质 aware，
    不存在 naive/aware 混合比较面；收拢初期该类时间戳的展示时刻平移一个
    时区偏移（修正而非回归）。
    """
    return timelib.parse_ts(ts)


def _timeline_sort_key(e: dict):
    """时间轴排序键：(秒截断时间, kind 次序, 精确时间)。

    不能直接对原始字符串排序：日志时间为微秒+Z（…31.212625Z），运行 started
    为秒级+00:00（…31+00:00），同一秒内 '+' < '.' 会把运行节点排到状态转移前。
    也不能只按解析后时间排序：run started 取自 run_id 的 int(time.time()) 秒
    截断，真实启动在该秒内、且必然晚于同秒发生的状态转移（先 transition 后
    spawn，见 pm_engine/dispatch.py），故同秒内 state 恒先于 run。
    admin 运维节点（add-timeline-admin-events）夹在中间：同秒内的真实时序是
    「状态转移（testing→bug-found）→ admin 处置完成 → 触发重派的 run 启动」，
    kind 次序显式映射为 state=0、admin=1、run=2（state/run 相对次序不变）。
    chain 链事件节点（add-escalation-chain-admin-arbiter 5.1）与 admin 同
    rank=1：链事件是处置里程碑台账留痕（派发/转单/拍板/复现/闭环/上升），
    created 与 admin 记录同为微秒级精确时刻，同秒先后由第三键还原真实写入
    序；且链事件必先于由它触发的下一棒 run 派发（转单/复现 → 立即派发，
    run started 是秒截断，须靠 rank 压住才不反超链事件），故不得落 run 的
    默认 rank。
    verify（验证执行节点）与 state 同 rank：退化场景（日志「开始验证」行缺失）
    节点取报告完成时刻、与 verified 转换同秒且真实次序在前（报告先落盘），
    须靠第三键精确时间排在 verified 之前；正常场景（引擎开始时刻）独占一秒，
    rank 不参与。
    解析失败的事件按原字符串排在末尾，保持稳定（fix-deferred-findings P0：
    `datetime.max` 的 tzinfo 参数必须是实例，无效时间戳事件不再抛 TypeError）。
    """
    dt = _parse_iso_ts(e.get("time", ""))
    if dt is None:
        from datetime import datetime as _dt, timezone as _tz

        return (_dt.max.replace(tzinfo=_tz.utc), 2, str(e.get("time", "")))
    # chain=1 依据：链事件（台账 created 精确时刻）叙事上先于由它触发的
    # 同秒 run 派发（见 docstring），与 admin 同级、靠第三键与 admin 分先后。
    # integration-verify=2（add-integration-verify 3.2）：轮 started_at 是
    # 车道建轮精确时刻，同秒真实次序为「verified 状态转移 → 建轮」，与 run
    # 同 rank=2 压在 state 之后（同秒内先后由第三键精确时间还原）。
    kind_rank = {
        "state": 0, "verify": 0, "admin": 1, "chain": 1,
        "run": 2, "integration-verify": 2,
    }.get(e.get("kind"), 2)
    # [fenix-ignore:f5e8f3498412] 误报：timelib.parse_ts 出口恒 aware（naive 入口即补本地时区），本函数与 _ledger_created_key/_ts_delta 的元组互比/减法全程同质 aware，无混合比较 TypeError 面
    return (dt.replace(microsecond=0), kind_rank, dt)


def _ts_delta(a: str, b: str, signed: bool = False):
    """两个 ISO 时间戳的秒级差值（解析失败返回 None）。

    默认取绝对值（邻近度匹配/时长兜底场景）；signed=True 返回带符号差值
    a - b，供需区分先后方向的调用点（如验证节点时长：报告时刻早于开始
    时刻属异常时序，负值应丢弃而非被 abs 翻正下发）。
    """
    ta = _parse_iso_ts(a)
    tb = _parse_iso_ts(b)
    if ta is None or tb is None:
        return None
    delta = (ta - tb).total_seconds()
    return delta if signed else abs(delta)


def _timeline_with_retry(timeline: list, project_root, entry: dict) -> list:
    """把 spec 当前实现重试轮次附到时间轴最后一个 impl run 节点（retry-display）。

    重派计数是 spec 级状态（STATE.md `_retry_count`），run 产物无逐节点历史
    快照——只在最新 run 节点呈现当前值（>0 时），历史节点不伪造。分母取
    有效配置 `agents.max_retries`（ConfigLoader.resolve_config 用户级+项目级
    深合并，与派发侧 runner._get_config 同口径；缺失/异常回退 3，与 dispatch
    取值默认一致；read_effective_config 是受管键白名单视图，不含 max_retries）。
    取值后按派发侧同构规则钳制（runner._execute_agent_inner：0/负数被
    max(1, ...) 收口到 1），展示口径与真实 attempt 循环一致。
    """
    try:
        count = int(entry.get("_retry_count") or 0)
    # OverflowError 同捕（STATE.md 为 YAML 方言、字段被手写成 .inf 时解析为
    # float inf，int() 抛溢出——与 summary._judge_stat_or_none/_int_or_zero
    # 同口径，code-review item 53612ac26ee4）
    except (TypeError, ValueError, OverflowError):
        count = 0
    if count <= 0 or not timeline:
        return timeline
    max_r = 3
    try:
        from core.config import ConfigLoader
        from core.pm_engine.dispatch.queue import normalized_int_value

        cfg = ConfigLoader.resolve_config(Path(project_root))
        # 归一走派发侧共享值级单源 normalized_int_value（queue 公开别名，
        # item 04d8b1d43451）：
        # 展示分母与派发侧 repair_lane._max_retries 同一归一落点——布尔显式
        # 拒绝回缺省 3、非整值浮点拒绝，不再被裸 int() 静默折成 1/2 造成
        # 展示与派发口径漂移。
        # 下限钳制与派发侧 runner._execute_agent_inner 同构：0/负数会被
        # max(1, ...) 收口到 1。不写 `or 3`——那会把合法配置的 0 静默
        # 吞成 3、负数原样透传，展示与真实派发行为脱节。
        max_r = max(1, normalized_int_value(
            ConfigLoader.get(cfg, "agents.max_retries", 3),
            "agents.max_retries", 3,
        ))
    # ImportError/AttributeError 同捕（code-review item 0e177e433bc3）：try
    # 块内两行跨组 import（core.config / queue 公开别名）及后续属性引用在
    # 模块重构/搬移窗口会抛 ImportError 或 AttributeError——本函数经
    # summary.spec_detail 在 /api/specs/<spec> 链路上被无 try 调用（同文件
    # get_spec_timeline 日志目录探测注释同款定性），不捕会把「展示信号不阻断
    # 时间轴」的 fail-open 兜底放大成整接口 500。
    # 与 arbiter.py 的 except (ImportError, AttributeError) fail-open 同口径。
    except (TypeError, ValueError, OverflowError, ImportError, AttributeError):
        # resolve_config 自兜底（文件缺失/解析失败降级空 dict），此处仅防
        # max_retries 配出非数值——回退默认 3，展示信号不阻断时间轴
        pass
    for e in reversed(timeline):
        # 只附挂 implementer 车道 run 节点（code-review item 50e056cadb70）：
        # _retry_count 是 spec 级实现重试计数（dispatch 侧 impl attempt 循环），
        # reversed 命中的最后一个 run 可以是 verifier/tester/administrator/
        # arbiter/impl-ocr 等任意车道，而前端 SpecTimeline 对任何
        # retry_count>0 的 run 节点渲染重试 Tag（无 agent_type 过滤）——
        # 无车道校验时计数会语义错挂到非 impl 节点。时间轴无 impl run
        # 节点时不附挂（非 impl 节点保持不带 retry 字段）。
        if e.get("kind") == "run" and e.get("agent_type") == "implementer":
            e["retry_count"] = count
            e["retry_max"] = max_r
            break
    return timeline


def _cost_summary_from_timeline(timeline: list) -> dict:
    """汇总时间轴内可计价 run 的成本（add-model-billing-cost-display D4）。

    Returns: {"computed_usd": float|None, "priced_runs": int, "unpriced_runs": int}
    可计价 run 的成本求和；至少一个可计价 run 时 computed_usd 非 None（否则为
    None = 全部不可计价，界面展示「成本不可用」）。
    """
    total = 0.0
    priced = 0
    unpriced = 0
    for e in timeline:
        if e.get("kind") != "run":
            continue
        cost = e.get("cost_usd")
        if cost is None:
            unpriced += 1
        else:
            priced += 1
            total += cost
    return {
        "computed_usd": total if priced else None,
        "priced_runs": priced,
        "unpriced_runs": unpriced,
    }


# 公开访问面（code-review item 329a77d10a7e）：summary.py 跨组引用改用公开名
# （不跨组消费下划线私有名），与各私有实现同一函数对象单源绑定。
timeline_with_retry = _timeline_with_retry
load_billing_config = _load_billing_config
cost_summary_from_timeline = _cost_summary_from_timeline
# 公开访问面（code-review item 19f8899fac87）：runs.py 跨组消费改用公开名，
# 与 _parse_iso_ts 同一函数对象单源绑定。
parse_iso_ts = _parse_iso_ts
