"""code_review.py — Dashboard 读取器（add-code-review-agent-and-quality-tab）。

纯读侧封装：把 ``core.code_review`` 的台账读函数与进度函数转导为
Dashboard 端点友好形态（状态过滤 + severity 排序）。写路径（items/status、
generate-spec）由 routes 层直接调 ``core.code_review``（与 evolution
items 的 accept/reject 端点同构），本模块不承载写逻辑。
"""

import json
from pathlib import Path

from core.code_review import (
    normalize_severity,
    read_items,
    read_progress,
    read_request_result,
)

_SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}
_STATUS_ORDER = {"open": 0, "in_spec": 1, "resolved": 2, "ignored": 3}
# 排序字段/方向白名单（2026-09-24 台账 server-side 分页配套，quality 页两列
# 排序下沉后端）：外部 query 输入只能落到这两张枚举表——MUST NOT 把 query 值
# 直接当排序键消费。权重表即前端受控排序的档位次序。
_SORT_FIELDS = {"severity": _SEVERITY_ORDER, "status": _STATUS_ORDER}
_SORT_DIRECTIONS = {"asc": 1, "desc": -1}


def _line_key(value) -> int:
    """排序用 line 键的容错转换（code-review item 742aaa115975 / 8ee57272c6be）。

    台账中 line 若非数字（历史/手写/未来写入方），裸 int() 会抛异常使整个列表
    端点 500——违背 read_items「列表端点依赖容错」的契约。提取首个整数段，失败
    回退 1（行号仅用于稳定排序，非事实字段）。与 core.code_review._coerce_line
    同口径但本模块不反向依赖其私有函数。
    """
    if isinstance(value, bool) or value is None:
        return 1
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError：非有限浮点（int(float('inf'))）。json.loads 默认接受
        # Infinity/-Infinity 字面量，LLM 产出台账行 line: Infinity 时会走到这里
        # ——不捕获会穿透本函数使列表端点 500（code-review item 7ff80c561c99）。
        import re

        m = re.search(r"\d+", str(value))
        return int(m.group(0)) if m else 1


def read_code_review_items(project_root, statuses=None, sort_by=None, sort_order=None):
    """读台账并按状态过滤（默认仅 open），按 severity 排序返回列表。

    statuses: None → 仅 ``open``（默认视图）；显式传入列表（含空列表）→ 严格
    按该集合过滤——空列表返回空结果而非回退 open（code-review item
    6eec934d7fc9：路由把 ``?status=,,`` 解析为 [] 时不应意外返回全部 open）。
    脏形态容错（20316258dd45）：statuses 本身不可迭代 → 回退缺省视图；含非
    str 元素 → 剔除相应元素（非 str 元素本就不参与命中），均不抛异常。裸
    str 同为可迭代标量 → 同口径回退缺省视图，不按单字符拆分（51c24183bb21）。
    sort_by/sort_order: server-side 排序（2026-09-24 台账分页配套）——
    ``severity``|``status`` × ``asc``|``desc``；白名单外值回退默认排序
    （severity 升序，即 sort_by/sort_order 均缺省的历史行为）。同键条目沿用
    (file, line) 稳定次序，desc 反转主键权重（次级键保持升序，未知档位在
    asc/desc 两向恒排末尾）。
    """
    items = read_items(project_root)
    if statuses is None:
        wanted = {"open"}
    else:
        # wanted 构造守卫（code-review item 20316258dd45）：statuses 为程序化
        # 直调传入的不可迭代标量时裸 set() 抛 TypeError；含 list/dict 等不可
        # 哈希元素（json.loads 可合法产出）时 set() 同样抛 TypeError——穿透
        # 使整个列表端点 500。比照下方 sort_by 的白名单守卫口径逐元素
        # isinstance(str) 过滤（非 str 元素在 wanted 中本就永不命中 status
        # 过滤读取键 str() 归一后的形态，剔除不改变过滤结果）；statuses 本身不可迭代
        # 则回退缺省视图 {"open"}——与 sort_by/sort_order 脏形态回退缺省行为
        # 同口径。空列表语义不变：仍严格按空集过滤返回空结果（6eec934d7fc9）。
        if isinstance(statuses, str):
            # str 排除（code-review item 51c24183bb21）：str 是可迭代标量，
            # 可迭代且可哈希，set 推导会按单字符拆分（如 "open" →
            # {'o','p','e','n'}），与任何真实 status 都不命中 → 静默返回空
            # 结果而非回退缺省视图。与不可迭代标量同口径回退缺省视图
            # {"open"}。
            wanted = {"open"}
        else:
            try:
                wanted = {s for s in statuses if isinstance(s, str)}
            except TypeError:
                wanted = {"open"}
    # rows 为完整台账记录 dict（evo-code-review-snapshot-writeoff-integrity
    # 2.3/R4 契约确认）：resolution 字段随行自动透传给 routes→前端，前端据此
    # 展示核销来源徽标（code-fix-auto=已修复 / snapshot_closed=快照关闭 /
    # 缺失按快照关闭口径解读）。本读侧不做 resolution 归一/回填——存量
    # resolution=None 的历史 resolved 条目按原样透出，由前端按快照关闭口径
    # 解读（存量不回填改写，design 决策 3）。
    # 复发链字段随行透传（fix-review-writeoff-chain-and-terminal-dedup 3.1）：
    # ``recurrence_of``（终态相似命中新建条目指向的既有 item_id）与
    # ``recurrence_count``（终态条目复发计数）同 resolution 口径——rows 即
    # 台账原始 dict，两键自动随行；本读侧无归一、缺省不补（缺字段的存量
    # 条目前端不渲染「复发自」标签，零迁移）。
    # status 过滤键 str() 归一（code-review item d891ab8e2c3d）：台账行
    # status 若为不可哈希脏形态（历史/手写行的 list/dict，json.loads 可合法
    # 产出），裸 ``in`` set 成员测试抛 TypeError 使整个列表端点 500——与
    # _line_key / severity 归一 / 排序键 str() 同口径的读侧容错。wanted
    # 元素由上方构造守卫保证恒为 str，归一只需对读取键做。
    rows = [
        rec
        for rec in items.values()
        if str(rec.get("status") or "") in wanted
    ]
    # severity 读侧归一（2026-09-23）：写侧 normalize_severity 只能治愈新写入/
    # upsert 刷新的条目，台账存量漂移行（ocr 透传的 high/medium/low）在本处
    # 统一映射，使排序与前端过滤/色系按四档生效——零数据迁移，漂移行随下次
    # 被审查 upsert 在盘上自然刷新。rec 为本函数私有加载产物，就地改写安全。
    for rec in rows:
        rec["severity"] = normalize_severity(rec.get("severity"))
    # sort_by 白名单命中判定先做 isinstance(str) 守卫（code-review item
    # 24841f3fd7e5）：_SORT_FIELDS 是 dict，裸 ``in`` 对 list/dict 等不可哈希
    # 脏形态（程序化直调/路由透传）抛 TypeError 使整个列表端点 500——与 81 行
    # status 过滤键、90 行 sort_order 的读侧容错同口径。用 isinstance 守卫而
    # 非 str() 归一：str() 会把任意对象的 __str__ 产物当排序键消费，isinstance
    # 对非 str 一律 fail-closed 回退默认排序（severity 升序）；str 命中前
    # .lower() 大小写归一与下方 sort_order 同口径（ba8e2e0deb84：路由层只
    # strip 不 lower，两键归一口径不一会让混合大小写直调「方向命中、字段回退」
    # 静默错序——如 sort_by="STATUS"+sort_order="DESC" 实际返回 severity 降序）。
    field = (
        sort_by.lower()
        if isinstance(sort_by, str) and sort_by.lower() in _SORT_FIELDS
        else "severity"
    )
    # 方向键与上方 sort_by 同款 isinstance fail-closed + .lower() 大小写归一
    # （code-review item 71c6383012d6）：str() 归一会把任意对象的 __str__ 产物
    # 当方向键消费，isinstance 对非 str（含 None）一律回默认升序；两键同为
    # 「str 命中 + lower 归一」口径，白名单语义两键统一（ba8e2e0deb84）。
    sign = (
        _SORT_DIRECTIONS.get(sort_order.lower(), 1)
        if isinstance(sort_order, str)
        else 1
    )
    rows.sort(
        key=lambda r: (
            # 未知档位缺省权重按 sign 翻转（sign*9）：有效键恒为 sign*(sign*9)=9，
            # 大于任一方向下全部已知档位的有效权重（asc 最大 3 / desc 最大 0），
            # 使「未知档位恒排末尾」在 asc/desc 两向都成立（code-review item
            # c3e99570788b）；已知档位查表命中，权重不受影响。
            sign * _SORT_FIELDS[field].get(str(r.get(field)), sign * 9),
            str(r.get("file") or ""),
            _line_key(r.get("line")),
        )
    )
    return rows


def read_code_review_progress(project_root) -> dict:
    """转导 ``core.code_review.read_progress``（进度结构保持一致）。

    narrow-review-fix-loop：``ingest_stats``（最近一轮入账统计，缺失/
    损坏为 null）随 core 层返回值原样透传，本函数不增不改字段。
    """
    return read_progress(project_root)


def read_code_review_fix_progress(project_root) -> dict:
    """转导 ``core.code_fix.read_progress``（自动修复进度，task 8.1）。

    缺失/损坏由 core 层兜底返回缺省态（``running=false, phase="idle",
    total=0, done=0``），不抛异常——读侧 MUST NOT 500。

    条级字段（add-code-fix-item-level-progress 4.1）：``item_done`` /
    ``current_item`` / ``batch_total`` 原样透传——全键在场由
    ``core.code_fix.read_progress`` 白名单合并保证，本函数只剔内部
    索引键；``worktree``/``run_id`` 是读侧定位 out 产物的内部
    索引，MUST NOT 外泄给前端。

    narrow-review-fix-loop：``chain_rollup.hygiene_*`` 三键（写入卫生
    指标）随 ``chain_rollup`` dict 原样透传，本函数不增不改字段。
    """
    from core.code_fix import read_progress as _fix_read_progress

    data = _fix_read_progress(project_root)
    out = dict(data)
    # item_done/current_item/batch_total 无需补键：read_progress 白名单合并
    # 保证 FIX_PROGRESS_DEFAULT 全键在场，_synthesize_item_progress 又无条件
    # 重算前两者——dict(data) 拷贝的值即最终值（code-review item 3193447da0ae）。
    out.pop("worktree", None)
    out.pop("run_id", None)
    return out


def read_code_review_request_result(project_root) -> dict:
    """读手动触发 code-review 的受理判定结果（add-code-review-trigger-ack 2.1）。

    只读透传 daemon 消费端写回的 ``.fenix/code_review_request_result.json``
    （``{requested_at, status, reason, message, finished_at}``，``status``
    为 started/dropped/failed 三值）。文件缺失/损坏/非 dict → 缺省态全
    null 形态（``core.code_review.read_request_result`` 兜底，读侧 MUST
    NOT 500，形态对齐 read_code_fix_request_result 的只读透传口径）。
    前端以 ``requested_at`` 与本次触发返回的 ``requested_at`` 一致回链判定
    是否本次结果，陈旧残留 MUST NOT 被当作本次反馈。
    """
    return read_request_result(project_root)


# 缺省态（文件缺失/损坏/非 dict）：全键在场且值为 null——与同族
# core.code_review.read_request_result（read_code_review_request_result 透传）
# 的缺省形态一致，前端对两侧端点按同一「键全在但为 null」缺省判空回链
# （code-review item 351a32cc7049）。
_REQUEST_RESULT_DEFAULT = {
    "request_created": None,
    "triggered": None,
    "reason": None,
    "message": None,
    "finished_at": None,
}


def read_code_fix_request_result(project_root) -> dict:
    """读手动「立即自动修复」触发判定结果（add-code-fix-manual-trigger 2.2）。

    只读透传 daemon 消费端写回的 ``.fenix/code_fix_request_result.json``
    （``{request_created, triggered, reason, message, finished_at}``）；
    文件缺失/损坏/非 dict → 缺省态全 null 键形态（读侧 MUST NOT 500，与
    read_code_review_request_result 的缺省形态对齐）。前端以本结果文件的
    ``request_created`` 与触发受理响应返回的受理时刻比对回链判定是否
    本次结果（响应键名沿同族叫 ``requested_at``，取值即信号 ``created``；
    落入本结果文件时键名为 ``request_created``——本文件无 ``requested_at``
    键），null 缺省恒不匹配。
    """
    path = Path(project_root) / ".fenix" / "code_fix_request_result.json"
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
        # RecursionError：超深嵌套 JSON 非 JSONDecodeError 子类（对齐单源
        # core.code_review.read_request_result 四元组口径，code-review dfd880a5fb27）
        return dict(_REQUEST_RESULT_DEFAULT)
    return data if isinstance(data, dict) else dict(_REQUEST_RESULT_DEFAULT)